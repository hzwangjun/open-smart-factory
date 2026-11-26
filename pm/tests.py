"""PM 模块回归测试。

这一组测试盯的是**六个"不会报错但会被看错"的地方**：
  ① 双 FK（工单 / 订单）同时非空 —— 任务在两张单下各显示一半；
  ② 里程碑跨天 —— 甘特上多出一条背景后没人做过事的横条；
  ③ 派生进度被手改 —— "工单 80% / 任务 30%" 两个事实打架；
  ④ ``plan_qty=0`` 被当成 0% —— 假的"看起来正常"；
  ⑤ 非法状态转移被放过 —— 前端按钮藏起来了，但 URL 没藏；
  ⑥ 工单越权可见 —— 车间主任通过项目页看到别车间的在产型号。

另有一条**并发**断言：拖拽改期的乐观锁（409）以及它的坑
（DRF 输出的 ``updated_at`` 不带微秒，直接比会永远冲突）。

跑法::

    .venv/Scripts/python.exe manage.py test pm
"""

import json
from datetime import date, datetime, time
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from common.tests import BAG, FLEXO, make_customer, make_user, make_work_order
from pm import services
from pm.models import (COMMENT_MAX_LENGTH, DependencyType, ItemStatus,
                       MemberRole, PmComment, PmDependency, PmLabel, PmProject,
                       PmProjectMember, PmRaci, PmWorkItem, Priority,
                       ProjectStatus, RaciRole, WorkItemKind)

TODAY = timezone.localdate()


def aware(y, m, d, hh=0, mm=0):
    """构造 aware datetime（USE_TZ=True，存 naive 会被隐式转换并告警）"""
    return timezone.make_aware(datetime.combine(date(y, m, d), time(hh, mm)))


class PmFixture(TestCase):
    """一套最小可用的 PM 数据：一个项目 + 三个账号 + 两张订单 + 一张工单。

    账号的差异是刻意设计的（三者的**权限来源不同**）：
      · owner    有「生产主管」角色 → workshops=None，**任何车间的工单都可见**；
      · member   普通账号（无角色）→ 没有任何车间授权，但**是项目成员**；
      · ws_bag   普通账号 + 只授权 BAG 车间 → 能看项目，但看**不到** FLEXO 的工单；
      · outsider 完全不在项目里 → 连项目都看不到。
    """

    @classmethod
    def setUpTestData(cls):
        from mdm.models import Product
        from om.models import SalesOrder

        cls.product = Product.objects.create(
            code="QA-PM-P1", name="QA PM 测试产品", workshop=FLEXO,
            category="composite")
        cls.customer = make_customer("QA PM 客户")
        # 两张订单、两个交期：用来验"生成 2 条里程碑"与幂等
        cls.so1 = SalesOrder.objects.create(
            order_no="QA-PM-SO-1", customer=cls.customer, product=cls.product,
            total_qty=Decimal("100"), delivery_date="2026-03-20")
        cls.so2 = SalesOrder.objects.create(
            order_no="QA-PM-SO-2", customer=cls.customer, product=cls.product,
            total_qty=Decimal("200"), delivery_date="2026-04-10")

        cls.owner = make_user("qa_pm_owner", role="生产主管")
        cls.member = make_user("qa_pm_member")
        cls.ws_bag = make_user("qa_pm_bag", workshops=[BAG])
        cls.outsider = make_user("qa_pm_out", workshops=[BAG])

        cls.project = PmProject.objects.create(
            code="QA-PM-1", name="QA 无纺布袋项目", customer=cls.customer,
            owner=cls.owner,
            plan_start=date(2026, 3, 1), plan_finish=date(2026, 3, 31))
        for user, role in ((cls.owner, MemberRole.OWNER),
                           (cls.member, MemberRole.MEMBER),
                           (cls.ws_bag, MemberRole.MEMBER)):
            PmProjectMember.objects.create(project=cls.project, user=user,
                                           role=role.value)

        # FLEXO 车间的工单：ws_bag 看不到它（授权只有 BAG）
        cls.wo = make_work_order(
            cls.so1, FLEXO, plan_qty="100", wo_no="QA-PM-WO-1",
            finished_qty=Decimal("60"),
            plan_start=aware(2026, 4, 1, 8), plan_end=aware(2026, 4, 5, 17))

    # ---------- 小工具 ----------
    def api(self, method, path, payload=None):
        fn = getattr(self.client, method)
        if payload is None:
            return fn(path)
        return fn(path, data=json.dumps(payload),
                  content_type="application/json")

    def body(self, resp):
        return resp.json()

    def make_item(self, **kwargs):
        """直接建工作项（不经 API），给"服务层断言"用。"""
        data = {
            "project": self.project,
            "kind": WorkItemKind.TASK,
            "title": "QA 任务",
        }
        data.update(kwargs)
        return PmWorkItem.objects.create(**data)


# ============================================================
# 1. 工单点：双 FK 互斥 + 弱引用
# ============================================================
class AnchorTests(PmFixture):
    """检验工单点的两条硬约束。"""

    def test_both_fk_rejected(self):
        """工单 + 订单同时非空 → 拒绝（模型层与 API 层各拦一次）。

        反例（不拦会怎样）：任务在订单页显示"属于 SO-1"、在工单页显示
        "属于 WO-1（SO-2 的单）"，两边都不报错。
        """
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError) as ctx:
            self.make_item(work_order=self.wo, sales_order=self.so1)
        self.assertIn("工单点", "".join(ctx.exception.messages or []) +
                      str(ctx.exception.message_dict))

    def test_step_seq_requires_work_order(self):
        """有工序序号必须有工单（否则是一个对不上任何工序的孤儿任务）。"""
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            self.make_item(step_seq=3)

    def test_api_rejects_both_fk_with_chinese(self):
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/items/", {
            "project": self.project.pk, "kind": "task", "title": "QA 双挂",
            "work_order": self.wo.pk, "sales_order": self.so1.pk,
        })
        self.assertEqual(r.status_code, 400)
        self.assertIn("工单点", self.body(r)["message"])


# ============================================================
# 2. 里程碑：不跨天 + 不计入进度
# ============================================================
class MilestoneTests(PmFixture):
    def test_milestone_cross_day_rejected(self):
        """里程碑起止不同 → 400「里程碑不能跨天」。"""
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/items/", {
            "project": self.project.pk, "kind": "milestone",
            "title": "QA 里程碑", "sales_order": self.so1.pk,
            "plan_start": "2026-03-20", "plan_finish": "2026-03-23",
        })
        self.assertEqual(r.status_code, 400)
        self.assertIn("里程碑不能跨天", self.body(r)["message"])

    def test_milestone_not_counted_in_progress(self):
        """里程碑**不计入**项目进度（终裁第 4 条）。

        一个未完成的里程碑会把项目进度永远卡在 99%，而它本质是"某天要交付"，
        不是工作量。
        """
        stage = self.make_item(kind=WorkItemKind.STAGE, title="QA 阶段")
        self.make_item(parent=stage, title="QA 任务 A", progress=100,
                       status=ItemStatus.DONE)
        self.make_item(kind=WorkItemKind.MILESTONE, title="QA 里程碑",
                       sales_order=self.so1, plan_start=date(2026, 3, 20),
                       plan_finish=date(2026, 3, 20))
        stats = services.project_stats(PmProject.objects.get(pk=self.project.pk))
        self.assertEqual(stats["task_count"], 1)     # 里程碑不算任务
        self.assertEqual(stats["progress"], 100)     # 不被未完成里程碑拖低

    def test_sync_milestones_idempotent(self):
        """sync-milestones 跑两次：第二次 ``created=0``，总数不变。

        幂等键是 (project, sales_order, kind=milestone) —— 不做"先删后建"，
        因为删了再建会换主键，前端手里还拿着旧 id，点一下就是 404。
        """
        self.project.sales_orders.set([self.so1, self.so2])
        self.client.force_login(self.owner)

        r1 = self.api("post",
                      f"/api/pm/projects/{self.project.pk}/sync-milestones/")
        self.assertEqual(r1.status_code, 200)
        first = self.body(r1)["data"]
        self.assertEqual(first["created"], 2)
        self.assertEqual(first["updated"], 0)
        self.assertEqual(
            sorted(m["plan_start"] for m in first["milestones"]),
            ["2026-03-20", "2026-04-10"])

        r2 = self.api("post",
                      f"/api/pm/projects/{self.project.pk}/sync-milestones/")
        second = self.body(r2)["data"]
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["updated"], 0)
        self.assertEqual(PmWorkItem.objects.filter(
            project=self.project, kind=WorkItemKind.MILESTONE).count(), 2)


# ============================================================
# 3. 进度唯一来源
# ============================================================
class ProgressTests(PmFixture):
    def test_derived_progress_is_readonly(self):
        """挂了工单 → 进度派生只读；手改 → 400 并点名工单号。"""
        item = self.make_item(title="QA 挂工单", work_order=self.wo)
        self.client.force_login(self.owner)

        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/?flat=1")
        row = [x for x in self.body(r)["data"] if x["id"] == item.pk][0]
        self.assertEqual(row["progress"], 60)          # 60/100
        self.assertEqual(row["progress_source"], "work_order")
        self.assertFalse(row["progress_editable"])
        self.assertIn("派生", row["progress_hint"])
        self.assertEqual(row["work_order_no"], "QA-PM-WO-1")

        r = self.api("patch", f"/api/pm/items/{item.pk}/", {"progress": 80})
        self.assertEqual(r.status_code, 400)
        self.assertIn("QA-PM-WO-1", self.body(r)["message"])
        self.assertEqual(PmWorkItem.objects.get(pk=item.pk).progress, 0)

    def test_plan_qty_zero_returns_none(self):
        """``plan_qty=0`` → 进度 **None**（不可算），不是 0%。

        0 做分母算出来的 0 是"看起来正常的假数"，没人会去核对分母。
        """
        wo_zero = make_work_order(self.so2, FLEXO, plan_qty="0",
                                  wo_no="QA-PM-WO-ZERO")
        item = self.make_item(title="QA 计划量未填", work_order=wo_zero)
        self.client.force_login(self.owner)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/?flat=1")
        row = [x for x in self.body(r)["data"] if x["id"] == item.pk][0]
        self.assertIsNone(row["progress"])
        self.assertIn("计划量未填", row["progress_hint"])

    def test_manual_progress_writable(self):
        """未挂工单的任务可以手工填进度。"""
        item = self.make_item(title="QA 纯管理任务")
        self.client.force_login(self.owner)
        r = self.api("patch", f"/api/pm/items/{item.pk}/", {"progress": 80})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.body(r)["data"]["progress"], 80)
        self.assertEqual(PmWorkItem.objects.get(pk=item.pk).progress, 80)

    def test_stage_progress_is_average_of_children(self):
        """阶段下 3 条任务（2 done / 1 doing）→ 阶段 67%，项目 67%。

        按**条数**平均而不是按工期加权：工期多数是空的，按工期加权会在
        工期缺失时算出 0 或 100 的跳变。
        """
        stage = self.make_item(kind=WorkItemKind.STAGE, title="QA 阶段")
        for i, (st, prog) in enumerate([(ItemStatus.DONE, 100),
                                        (ItemStatus.DONE, 100),
                                        (ItemStatus.DOING, 0)]):
            self.make_item(parent=stage, title=f"QA 任务{i}", status=st,
                           progress=prog)
        prog = services.item_progress(PmWorkItem.objects.get(pk=stage.pk))
        self.assertEqual(prog.value, 67)
        self.assertEqual(prog.source, "stage")
        self.assertFalse(prog.editable)

        stats = services.project_stats(PmProject.objects.get(pk=self.project.pk))
        self.assertEqual(stats["task_count"], 3)
        self.assertEqual(stats["done_count"], 2)
        self.assertEqual(stats["progress"], 67)

    def test_stage_progress_readonly(self):
        """阶段进度不能手改（它由子项平均）。"""
        stage = self.make_item(kind=WorkItemKind.STAGE, title="QA 阶段")
        self.client.force_login(self.owner)
        r = self.api("patch", f"/api/pm/items/{stage.pk}/", {"progress": 50})
        self.assertEqual(r.status_code, 400)
        self.assertIn("阶段", self.body(r)["message"])

    def test_inconsistent_flagged(self):
        """已完成但进度 60% → 标记不一致，**不自动修正**。"""
        item = self.make_item(title="QA 半成品", status=ItemStatus.DONE,
                              progress=60)
        self.client.force_login(self.owner)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/?flat=1")
        row = [x for x in self.body(r)["data"] if x["id"] == item.pk][0]
        self.assertTrue(row["inconsistent"])
        self.assertEqual(row["progress"], 60)


# ============================================================
# 4. 两个状态机
# ============================================================
class StateMachineTests(PmFixture):
    def test_project_planning_cannot_close_directly(self):
        """planning → closed 必须 400（验收标准第 1 条）。"""
        self.client.force_login(self.owner)
        r = self.api("patch", f"/api/pm/projects/{self.project.pk}/",
                     {"status": "closed"})
        self.assertEqual(r.status_code, 400)
        msg = self.body(r)["message"]
        self.assertIn("规划中", msg)
        self.assertIn("已关闭", msg)
        self.assertEqual(PmProject.objects.get(pk=self.project.pk).status,
                         ProjectStatus.PLANNING)

    def test_project_active_cannot_close_directly(self):
        """active → closed 必须 400（要先 closing，验收标准第 2 条）。"""
        self.client.force_login(self.owner)
        self.api("patch", f"/api/pm/projects/{self.project.pk}/",
                 {"status": "active"})
        r = self.api("patch", f"/api/pm/projects/{self.project.pk}/",
                     {"status": "closed"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("收尾中", self.body(r)["message"])

    def test_project_closed_is_terminal(self):
        """closed 是终态，回不到 active；需要复工请新建项目。"""
        self.client.force_login(self.owner)
        for target in ("active", "closing", "closed"):
            self.api("patch", f"/api/pm/projects/{self.project.pk}/",
                     {"status": target})
        r = self.api("patch", f"/api/pm/projects/{self.project.pk}/",
                     {"status": "active"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("终态", self.body(r)["message"])

    def test_item_todo_cannot_jump_to_done(self):
        """todo → done 非法（必须经过 doing）。"""
        item = self.make_item(title="QA 任务")
        self.client.force_login(self.owner)
        r = self.api("post", f"/api/pm/items/{item.pk}/transition/",
                     {"to": "done"})
        self.assertEqual(r.status_code, 400)
        msg = self.body(r)["message"]
        self.assertIn("待开始", msg)
        self.assertIn("已完成", msg)
        self.assertEqual(PmWorkItem.objects.get(pk=item.pk).status,
                         ItemStatus.TODO)

    def test_blocked_requires_reason(self):
        """标记阻塞不给原因 → 400（没有原因的阻塞在周会上解释不清）。"""
        item = self.make_item(title="QA 任务", status=ItemStatus.DOING)
        self.client.force_login(self.owner)
        r = self.api("post", f"/api/pm/items/{item.pk}/transition/",
                     {"to": "blocked"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("阻塞原因", self.body(r)["message"])

        r = self.api("post", f"/api/pm/items/{item.pk}/transition/",
                     {"to": "blocked", "block_reason": "缺 PE 膜"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.body(r)["data"]["status"], "blocked")
        self.assertEqual(PmWorkItem.objects.get(pk=item.pk).block_reason,
                         "缺 PE 膜")

    def test_done_can_return_to_doing(self):
        """已完成 → 进行中（返工）允许，并清掉关闭时间。"""
        item = self.make_item(title="QA 任务", status=ItemStatus.DOING)
        self.client.force_login(self.owner)
        self.api("post", f"/api/pm/items/{item.pk}/transition/", {"to": "done"})
        self.assertIsNotNone(PmWorkItem.objects.get(pk=item.pk).closed_at)
        r = self.api("post", f"/api/pm/items/{item.pk}/transition/",
                     {"to": "doing"})
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(PmWorkItem.objects.get(pk=item.pk).closed_at)

    def test_status_cannot_be_written_by_patch_silently(self):
        """PATCH 带未知/只读字段 → 400，**不许静默丢弃**。

        反例（不拦会怎样）：``PATCH {"stauts": "done"}``（拼错）返回 200，
        库里什么都没变，用户以为存上了。
        """
        item = self.make_item(title="QA 任务")
        self.client.force_login(self.owner)
        r = self.api("patch", f"/api/pm/items/{item.pk}/", {"stauts": "done"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("stauts", self.body(r)["message"])


# ============================================================
# 5. 层级不变式
# ============================================================
class HierarchyTests(PmFixture):
    def test_stage_cannot_have_parent(self):
        stage = self.make_item(kind=WorkItemKind.STAGE, title="QA 阶段")
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/items/", {
            "project": self.project.pk, "kind": "stage", "title": "QA 子阶段",
            "parent": stage.pk,
        })
        self.assertEqual(r.status_code, 400)
        self.assertIn("阶段", self.body(r)["message"])

    def test_parent_must_be_same_project(self):
        other = PmProject.objects.create(code="QA-PM-2", name="QA 另一个项目")
        stage = PmWorkItem.objects.create(project=other,
                                          kind=WorkItemKind.STAGE,
                                          title="QA 别的项目的阶段")
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/items/", {
            "project": self.project.pk, "kind": "task", "title": "QA 跨项目任务",
            "parent": stage.pk,
        })
        self.assertEqual(r.status_code, 400)
        self.assertIn("同一个项目", self.body(r)["message"])


# ============================================================
# 6. 权限：项目成员制 + 工单可见性
# ============================================================
class PermissionTests(PmFixture):
    def test_non_member_gets_403(self):
        """非成员看项目详情 → 403，且列表里不出现这个项目。"""
        self.client.force_login(self.outsider)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/")
        self.assertEqual(r.status_code, 403)
        self.assertIn("不是该项目成员", self.body(r)["message"])

        r = self.api("get", "/api/pm/projects/")
        self.assertEqual(self.body(r)["count"], 0)

    def test_member_cannot_edit_project(self):
        """member 只能改自己负责的任务；改项目本身要 owner。"""
        self.client.force_login(self.member)
        r = self.api("patch", f"/api/pm/projects/{self.project.pk}/",
                     {"name": "QA 改名"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("负责人", self.body(r)["message"])

    def test_viewer_is_readonly(self):
        PmProjectMember.objects.filter(project=self.project,
                                       user=self.member) \
            .update(role=MemberRole.VIEWER.value)
        item = self.make_item(title="QA 任务")
        self.client.force_login(self.member)
        r = self.api("patch", f"/api/pm/items/{item.pk}/", {"title": "QA 改名"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("只读", self.body(r)["message"])

    def test_work_order_masked_when_not_visible(self):
        """工单对我不可见 → 工单号与产品名一律 null（不许泄露）。

        这个是**不会报错**的越权：车间主任打开项目详情，
        看到别的车间正在做的型号与数量。
        """
        item = self.make_item(title="QA 挂工单", work_order=self.wo)
        self.client.force_login(self.ws_bag)      # 只授权 BAG 车间
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/?flat=1")
        row = [x for x in self.body(r)["data"] if x["id"] == item.pk][0]
        self.assertIs(row["work_order_visible"], False)
        self.assertIsNone(row["work_order_no"])
        self.assertIsNone(row["work_order_product"])
        self.assertIsNone(row["work_order_status"])

        # 详情页的 linked_work_orders 里也不该出现这张单（连条数都不露）
        detail = self.body(self.api(
            "get", f"/api/pm/projects/{self.project.pk}/"))["data"]
        self.assertEqual(detail["linked_work_orders"], [])

    def test_work_order_visible_for_owner(self):
        """有「生产主管」角色（不限车间）→ 工单信息正常返回。"""
        item = self.make_item(title="QA 挂工单", work_order=self.wo)
        self.client.force_login(self.owner)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/?flat=1")
        row = [x for x in self.body(r)["data"] if x["id"] == item.pk][0]
        self.assertIs(row["work_order_visible"], True)
        self.assertEqual(row["work_order_no"], "QA-PM-WO-1")

    def test_work_order_picker_respects_scope(self):
        """工单选择器只返回可见工单。

        反例：自己写 ``filter(workshop=...)`` 会让"能选到但打不开"的工单
        出现在下拉里 —— 选完甘特空白，而界面不报错。
        """
        self.client.force_login(self.ws_bag)
        r = self.api("get", "/api/pm/work-orders/")
        self.assertEqual(self.body(r)["count"], 0)

        self.client.force_login(self.owner)
        r = self.api("get", "/api/pm/work-orders/?kw=QA-PM-WO-1")
        self.assertEqual(self.body(r)["count"], 1)
        self.assertEqual(self.body(r)["data"][0]["wo_no"], "QA-PM-WO-1")


# ============================================================
# 7. 拖拽改期（乐观锁）
# ============================================================
class RescheduleTests(PmFixture):
    def test_get_single_item(self):
        """单条 GET 必须存在（只挂 PATCH 时前端会拿到 405）。"""
        item = self.make_item(title="QA 任务")
        self.client.force_login(self.owner)
        r = self.api("get", f"/api/pm/items/{item.pk}/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.body(r)["data"]["id"], item.pk)

        self.client.force_login(self.outsider)
        r = self.api("get", f"/api/pm/items/{item.pk}/")
        self.assertEqual(r.status_code, 403)
    def test_reschedule_conflict_returns_409(self):
        """``expected_updated_at`` 与行不一致 → **409** 中文文案。"""
        item = self.make_item(title="QA 任务", plan_start=date(2026, 3, 10),
                              plan_finish=date(2026, 3, 12))
        self.client.force_login(self.owner)
        r = self.api("post", f"/api/pm/items/{item.pk}/reschedule/", {
            "start": "2026-03-11", "end": "2026-03-13",
            "expected_updated_at": "2020-01-01 00:00:00",
        })
        self.assertEqual(r.status_code, 409)
        self.assertIn("刚被别人改过", self.body(r)["detail"])
        self.assertEqual(PmWorkItem.objects.get(pk=item.pk).plan_start,
                         date(2026, 3, 10))

    def test_reschedule_ok_and_roundtrip(self):
        """带上响应里的 ``updated_at`` 再拖一次必须成功。

        这里同时钉住那个坑：DRF 输出的时间**不带微秒**，
        所以比较前必须两边都截到秒 —— 否则每次拖拽都 409，
        整个功能看起来"就是坏的"。
        """
        item = self.make_item(title="QA 任务", plan_start=date(2026, 3, 10),
                              plan_finish=date(2026, 3, 12))
        self.client.force_login(self.owner)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/?flat=1")
        row = [x for x in self.body(r)["data"] if x["id"] == item.pk][0]

        r = self.api("post", f"/api/pm/items/{item.pk}/reschedule/", {
            "start": "2026-03-11", "end": "2026-03-13",
            "expected_updated_at": row["updated_at"],
        })
        self.assertEqual(r.status_code, 200)
        data = self.body(r)["data"]
        fresh = PmWorkItem.objects.get(pk=item.pk)
        self.assertEqual(fresh.plan_start, date(2026, 3, 11))
        self.assertEqual(fresh.plan_finish, date(2026, 3, 13))
        self.assertIn("expected_updated_at", data)

        # 用新值再拖一次（证明第二次不会因为"手里还是旧值"而 409）
        r2 = self.api("post", f"/api/pm/items/{item.pk}/reschedule/", {
            "start": "2026-03-12", "end": "2026-03-14",
            "expected_updated_at": data["expected_updated_at"],
        })
        self.assertEqual(r2.status_code, 200)

    def test_reschedule_milestone_cross_day_rejected(self):
        item = self.make_item(kind=WorkItemKind.MILESTONE, title="QA 里程碑",
                              sales_order=self.so1,
                              plan_start=date(2026, 3, 20),
                              plan_finish=date(2026, 3, 20))
        self.client.force_login(self.owner)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/?flat=1")
        row = [x for x in self.body(r)["data"] if x["id"] == item.pk][0]
        r = self.api("post", f"/api/pm/items/{item.pk}/reschedule/", {
            "start": "2026-03-20", "end": "2026-03-22",
            "expected_updated_at": row["updated_at"],
        })
        self.assertEqual(r.status_code, 400)
        self.assertIn("里程碑不能跨天", self.body(r)["message"])


# ============================================================
# 8. 甘特：时间域取并集
# ============================================================
class GanttTests(PmFixture):
    def test_domain_is_union_of_intent_and_work_order(self):
        """时间域 = PM 意图日期 ∪ 工单计划时间（换算成本地日期）。

        反例（只用 PM 日期撑域）：工单那一层画到画布外，**裁掉且不报错**，
        用户只会觉得"这个任务怎么没画出来"。
        """
        self.make_item(title="QA 三月任务", plan_start=date(2026, 3, 10),
                       plan_finish=date(2026, 3, 20))
        self.make_item(title="QA 挂工单任务", work_order=self.wo)
        self.client.force_login(self.owner)
        r = self.api("get", "/api/pm/gantt/?from=2026-03-01&to=2026-03-31")
        self.assertEqual(r.status_code, 200)
        data = self.body(r)["data"]
        # 工单计划到 2026-04-05，时间域必须覆盖它（否则被裁掉）
        self.assertEqual(data["axis"]["from"], "2026-03-01")
        self.assertGreaterEqual(data["axis"]["to"], "2026-04-05")
        self.assertEqual(data["axis"]["unit"], "day")
        self.assertEqual(data["domain"]["end"], data["axis"]["to"])

    def test_lanes_two_levels(self):
        """``group=stage`` 时泳道有 project 与 stage 两层，bars 挂在正确行上。"""
        stage = self.make_item(kind=WorkItemKind.STAGE, title="QA 试产",
                               plan_start=date(2026, 3, 5),
                               plan_finish=date(2026, 3, 25))
        task = self.make_item(parent=stage, title="QA 试模",
                              plan_start=date(2026, 3, 18),
                              plan_finish=date(2026, 3, 22))
        self.client.force_login(self.owner)
        r = self.api("get", "/api/pm/gantt/?group=stage")
        data = self.body(r)["data"]
        kinds = {lane["kind"] for lane in data["lanes"]}
        self.assertEqual(kinds, {"project", "stage"})

        by_id = {b["item_id"]: b for b in data["bars"]}
        stage_lane = f"p{self.project.pk}-s{stage.pk}"
        self.assertEqual(by_id[task.pk]["lane_id"], stage_lane)
        # 阶段条画在项目行上（占满行），不在自己的 stage 行
        self.assertEqual(by_id[stage.pk]["lane_id"], f"p{self.project.pk}")

    def test_milestone_bar_kind(self):
        self.make_item(kind=WorkItemKind.MILESTONE, title="QA 交付",
                       sales_order=self.so1, plan_start=date(2026, 3, 20),
                       plan_finish=date(2026, 3, 20))
        self.client.force_login(self.owner)
        data = self.body(self.api("get", "/api/pm/gantt/"))["data"]
        bar = data["bars"][0]
        self.assertEqual(bar["kind"], "milestone")
        self.assertEqual(bar["start"], bar["end"])   # 零工期 → 画菱形

    def test_bar_carries_version_for_drag(self):
        """每条 bar 必须自带 ``expected_updated_at``，且拿它拖拽能成功。

        这条钉的是前端实测撞到的缺口：甘特不返回版本号 → 前端只能为每个项目
        再拉一次平表去凑；那次请求一失败，拖拽就只能拒绝并让用户"刷新"。
        """
        item = self.make_item(title="QA 任务", plan_start=date(2026, 3, 10),
                              plan_finish=date(2026, 3, 12))
        self.client.force_login(self.owner)
        data = self.body(self.api("get", "/api/pm/gantt/"))["data"]
        bar = [b for b in data["bars"] if b["item_id"] == item.pk][0]
        self.assertTrue(bar.get("expected_updated_at"))

        r = self.api("post", f"/api/pm/items/{item.pk}/reschedule/", {
            "start": "2026-03-11", "end": "2026-03-13",
            "expected_updated_at": bar["expected_updated_at"],
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(PmWorkItem.objects.get(pk=item.pk).plan_start,
                         date(2026, 3, 11))

    def test_bad_group_rejected(self):
        self.client.force_login(self.owner)
        r = self.api("get", "/api/pm/gantt/?group=workshop")
        self.assertEqual(r.status_code, 400)

    def test_empty_project_still_returns_axis(self):
        """没有带日期的任务时也要给坐标轴（空轴在页面上像加载失败）。"""
        self.client.force_login(self.owner)
        data = self.body(self.api("get", "/api/pm/gantt/"))["data"]
        self.assertEqual(data["bars"], [])
        self.assertIsNotNone(data["axis"]["from"])


# ============================================================
# 9. 我的任务
# ============================================================
class MyItemsTests(PmFixture):
    def test_my_items_only_mine(self):
        mine = self.make_item(title="QA 我的任务", assignee=self.member)
        self.make_item(title="QA 别人的任务", assignee=self.owner)
        self.client.force_login(self.member)
        r = self.api("get", "/api/pm/my/")
        data = self.body(r)["data"]
        self.assertEqual([x["id"] for x in data], [mine.pk])
        self.assertEqual(data[0]["project_code"], "QA-PM-1")

    def test_overdue_filter(self):
        """``?overdue=1`` 只留超期的（按自然日，且排除已完成/已取消）。"""
        overdue = self.make_item(title="QA 超期", assignee=self.member,
                                 plan_finish=TODAY.replace(year=TODAY.year - 1))
        self.make_item(title="QA 未超期", assignee=self.member,
                       plan_finish=TODAY.replace(year=TODAY.year + 1))
        self.make_item(title="QA 超期但已完成", assignee=self.member,
                       status=ItemStatus.DONE,
                       plan_finish=TODAY.replace(year=TODAY.year - 1))
        self.client.force_login(self.member)
        data = self.body(self.api("get", "/api/pm/my/?overdue=1"))["data"]
        self.assertEqual([x["id"] for x in data], [overdue.pk])


# ============================================================
# 10. 项目列表聚合字段
# ============================================================
class ProjectListTests(PmFixture):
    def test_list_fields(self):
        stage = self.make_item(kind=WorkItemKind.STAGE, title="QA 阶段")
        self.make_item(parent=stage, title="QA 任务 A", progress=100,
                       status=ItemStatus.DONE)
        self.make_item(parent=stage, title="QA 任务 B", progress=0,
                       status=ItemStatus.DOING)
        self.client.force_login(self.owner)
        row = self.body(self.api("get", "/api/pm/projects/"))["data"][0]
        self.assertEqual(row["task_count"], 2)
        self.assertEqual(row["done_count"], 1)
        self.assertEqual(row["progress"], 50)
        # 计划完成 2026-03-31 已过 → 按自然日算延误
        self.assertEqual(row["delay_days"], (TODAY - date(2026, 3, 31)).days)
        self.assertEqual(row["customer_name"], "QA PM 客户")

    def test_create_project_adds_owner_as_member(self):
        """新建项目后，负责人自动进成员表（否则列表里看不到自己建的项目）。"""
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/projects/", {
            "code": "QA-PM-NEW", "name": "QA 新项目", "owner": self.owner.pk,
            "plan_start": "2026-05-01", "plan_finish": "2026-05-31",
        })
        self.assertEqual(r.status_code, 201)
        new = PmProject.objects.get(code="QA-PM-NEW")
        self.assertTrue(PmProjectMember.objects.filter(
            project=new, user=self.owner,
            role=MemberRole.OWNER.value).exists())
        codes = [x["code"] for x in
                 self.body(self.api("get", "/api/pm/projects/"))["data"]]
        self.assertIn("QA-PM-NEW", codes)

    def test_create_project_status_must_be_planning(self):
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/projects/", {
            "code": "QA-PM-NEW2", "name": "QA 新项目", "status": "active",
        })
        self.assertEqual(r.status_code, 400)
        self.assertIn("规划中", self.body(r)["message"])

    def test_duplicate_code_rejected(self):
        """项目编码唯一（人要拿它口头沟通）。"""
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/projects/", {
            "code": "QA-PM-1", "name": "QA 重名项目"})
        self.assertEqual(r.status_code, 400)


# ============================================================
# 11. 详情页结构（前端按这个形状取数）
# ============================================================
class ProjectDetailShapeTests(PmFixture):
    def test_detail_shape(self):
        """详情必须同时给：items 树 / milestones / 关联订单 / 关联工单。"""
        self.project.sales_orders.set([self.so1])
        stage = self.make_item(kind=WorkItemKind.STAGE, title="QA 阶段")
        child = self.make_item(parent=stage, title="QA 任务",
                               work_order=self.wo)
        self.make_item(kind=WorkItemKind.MILESTONE, title="QA 交付",
                       sales_order=self.so1, plan_start=date(2026, 3, 20),
                       plan_finish=date(2026, 3, 20))

        self.client.force_login(self.owner)
        data = self.body(self.api(
            "get", f"/api/pm/projects/{self.project.pk}/"))["data"]

        # 树的一级条目包含阶段 **和** 直接挂在项目下的里程碑
        # （里程碑可以挂在阶段下，也可以直接挂项目下 —— 后者是默认生成的交付里程碑）
        roots = {r["id"]: r for r in data["items"]}
        self.assertIn(stage.pk, roots)
        self.assertEqual([c["id"] for c in roots[stage.pk]["children"]],
                         [child.pk])
        self.assertEqual(len(data["milestones"]), 1)
        self.assertEqual(data["linked_sales_orders"][0]["order_no"],
                         "QA-PM-SO-1")
        self.assertEqual([w["wo_no"] for w in data["linked_work_orders"]],
                         ["QA-PM-WO-1"])
        self.assertEqual(data["task_count"], 1)
        self.assertIn("customer_name", data)


# ============================================================
# 12. 与 MES 的边界：只读，绝不回写
# ============================================================
class TimelineIsolationTests(PmFixture):
    """``report/pm_workorder_anchor_contract.md`` 的 PM-T1 / PM-T2。

    这两条是"PM 与 MES 不互相踩"的全部技术保证，值得各占一条断言：
    · PM-T1 保存任务后，工单与派工单的 plan_* 逐字节不变；
    · PM-T2 删除工单时若被人引用 → ProtectedError（不留悬空引用）。
    """

    def test_pm_save_never_touches_mes_plan(self):
        from mes.models import DispatchList, WorkOrder

        before_wo = WorkOrder.objects.filter(pk=self.wo.pk).values(
            "plan_start", "plan_end").first()
        before_dp = list(DispatchList.objects
                         .filter(work_order_id=self.wo.pk)
                         .values("plan_start", "plan_end"))

        self.make_item(title="QA 任务", work_order=self.wo,
                       plan_start=date(2026, 5, 1),
                       plan_finish=date(2026, 5, 9))

        self.assertEqual(
            WorkOrder.objects.filter(pk=self.wo.pk).values(
                "plan_start", "plan_end").first(), before_wo)
        self.assertEqual(
            list(DispatchList.objects.filter(work_order_id=self.wo.pk)
                 .values("plan_start", "plan_end")), before_dp)

    def test_delete_work_order_is_protected(self):
        from django.db.models import ProtectedError

        self.make_item(title="QA 任务", work_order=self.wo)
        with self.assertRaises(ProtectedError):
            self.wo.delete()


# ============================================================
# 12. P0 协作层夹具：多一个只读成员 + 第二个项目
# ============================================================
class CollabFixture(PmFixture):
    """在 ``PmFixture`` 上补三样东西（协作层的每条规则都要用到其中之一）：

      · ``viewer``        —— 只读成员。"只读"必须真的只读，**包括不能评论**：
        否则"只读"两个字不成立，而界面上看不出他怎么就把话说出去了；
      · ``other_project`` —— 第二个项目。依赖 D2（不跨项目）与 RACI
        "跨项目成员不能分工"这两条规则，没有第二个项目就**测不出来**；
      · ``other_item``    —— 第二个项目里的一条任务（上面两条规则的落点）。
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.viewer = make_user("qa_pm_viewer")
        PmProjectMember.objects.create(project=cls.project, user=cls.viewer,
                                       role=MemberRole.VIEWER.value)

        cls.other_project = PmProject.objects.create(
            code="QA-PM-2", name="QA 第二个项目", customer=cls.customer,
            owner=cls.owner,
            plan_start=date(2026, 5, 1), plan_finish=date(2026, 5, 31))
        PmProjectMember.objects.create(project=cls.other_project,
                                       user=cls.owner,
                                       role=MemberRole.OWNER.value)
        cls.other_item = PmWorkItem.objects.create(
            project=cls.other_project, kind=WorkItemKind.TASK,
            title="QA 外项目任务")


# ============================================================
# 13. 评论（规则 C1–C3）
# ============================================================
class CommentTests(CollabFixture):
    def comment_url(self, item):
        return f"/api/pm/items/{item.pk}/comments/"

    def test_comment_empty_body_rejected(self):
        """**关键守卫**：空正文 → 400，文案「评论内容不能为空」。

        三种"看起来像有内容"的空都要拦：空串、纯空格、纯换行。
        只拦空串的话，用户在输入框敲了个空格就能发出一条空白评论 ——
        列表上多一行什么都没有，点进去也没有，而且不报错。
        """
        item = self.make_item(title="QA 评论空正文")
        self.client.force_login(self.member)
        for payload in ("", "   ", "\n\t"):
            r = self.api("post", self.comment_url(item), {"body": payload})
            self.assertEqual(r.status_code, 400, f"body={payload!r} 应该被拒")
            self.assertIn("评论内容不能为空", self.body(r)["message"])
        self.assertEqual(PmComment.objects.filter(item=item).count(), 0)

    def test_comment_create_returns_author_and_can_edit(self):
        """发成功 → 201，作者与 can_edit 都由**后端**算（不是前端比对）。"""
        item = self.make_item(title="QA 发评论")
        self.client.force_login(self.member)
        r = self.api("post", self.comment_url(item), {"body": "堆垛机到货了吗？"})
        self.assertEqual(r.status_code, 201)
        row = self.body(r)["data"]
        self.assertEqual(row["author"], self.member.pk)
        self.assertTrue(row["author_name"])
        self.assertIs(row["can_edit"], True)
        self.assertEqual(row["body"], "堆垛机到货了吗？")

    def test_comment_can_edit_is_false_for_other_member(self):
        """别人看同一批评论 → ``can_edit`` 必须是 False（按钮不该出现）。"""
        item = self.make_item(title="QA 看评论")
        PmComment.objects.create(item=item, author=self.member, body="我发的")

        self.client.force_login(self.owner)
        r = self.api("get", self.comment_url(item))
        self.assertEqual(r.status_code, 200)
        rows = self.body(r)["data"]
        self.assertEqual(len(rows), 1)
        self.assertIs(rows[0]["can_edit"], False)

        self.client.force_login(self.member)
        rows = self.body(self.api("get", self.comment_url(item)))["data"]
        self.assertIs(rows[0]["can_edit"], True)

    def test_comment_list_is_ascending(self):
        """列表**严格按时间升序**（讨论是线性的，倒序要考古）。"""
        item = self.make_item(title="QA 评论顺序")
        late = PmComment.objects.create(item=item, author=self.member, body="后")
        early = PmComment.objects.create(item=item, author=self.owner, body="先")
        mid = PmComment.objects.create(item=item, author=self.member, body="中")
        PmComment.objects.filter(pk=early.pk).update(created_at=aware(2026, 10, 28, 9, 0))
        PmComment.objects.filter(pk=mid.pk).update(created_at=aware(2026, 10, 28, 12, 0))
        PmComment.objects.filter(pk=late.pk).update(created_at=aware(2026, 10, 28, 18, 0))

        self.client.force_login(self.member)
        rows = self.body(self.api("get", self.comment_url(item)))["data"]
        self.assertEqual([r["body"] for r in rows], ["先", "中", "后"])

    def test_comment_patch_by_author_ok(self):
        item = self.make_item(title="QA 改评论")
        c = PmComment.objects.create(item=item, author=self.member, body="旧")
        self.client.force_login(self.member)
        r = self.api("patch", f"/api/pm/comments/{c.pk}/", {"body": "新"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.body(r)["data"]["body"], "新")

    def test_comment_patch_by_non_author_403(self):
        """不是作者 → 403（不是 404：他知道这条评论存在，只是不能改）。"""
        item = self.make_item(title="QA 改别人评论")
        c = PmComment.objects.create(item=item, author=self.member, body="旧")
        self.client.force_login(self.owner)
        r = self.api("patch", f"/api/pm/comments/{c.pk}/", {"body": "被改了"})
        self.assertEqual(r.status_code, 403)
        c.refresh_from_db()
        self.assertEqual(c.body, "旧")

    def test_comment_delete_by_author_204(self):
        item = self.make_item(title="QA 删评论")
        c = PmComment.objects.create(item=item, author=self.member, body="删我")
        self.client.force_login(self.member)
        r = self.api("delete", f"/api/pm/comments/{c.pk}/")
        self.assertEqual(r.status_code, 204)
        self.assertFalse(PmComment.objects.filter(pk=c.pk).exists())

    def test_comment_delete_by_non_author_403(self):
        item = self.make_item(title="QA 删别人评论")
        c = PmComment.objects.create(item=item, author=self.member, body="别删")
        self.client.force_login(self.owner)
        r = self.api("delete", f"/api/pm/comments/{c.pk}/")
        self.assertEqual(r.status_code, 403)
        self.assertTrue(PmComment.objects.filter(pk=c.pk).exists())

    def test_comment_too_long_rejected(self):
        """C3 长度上限：超一个字符也要拦，文案带具体字数。"""
        item = self.make_item(title="QA 长评论")
        self.client.force_login(self.member)
        r = self.api("post", self.comment_url(item),
                     {"body": "字" * (COMMENT_MAX_LENGTH + 1)})
        self.assertEqual(r.status_code, 400)
        self.assertIn(f"不能超过 {COMMENT_MAX_LENGTH} 字", self.body(r)["message"])

    def test_comment_max_length_boundary_ok(self):
        """边界值本身是合法的（5000 字要能发出去，否则上限写错了也看不出来）。"""
        item = self.make_item(title="QA 边界评论")
        self.client.force_login(self.member)
        r = self.api("post", self.comment_url(item),
                     {"body": "字" * COMMENT_MAX_LENGTH})
        self.assertEqual(r.status_code, 201)

    def test_comment_author_cannot_be_forged(self):
        """客户端传 ``author`` → 400，而不是"静默按我传的人写"。

        这是最坏的一类静默失败：请求 201、评论挂在了别人名下，
        而页面上看起来只是"他说了句话"。所以宁可直接拒。
        """
        item = self.make_item(title="QA 伪造作者")
        self.client.force_login(self.member)
        r = self.api("post", self.comment_url(item),
                     {"body": "冒充", "author": self.owner.pk})
        self.assertEqual(r.status_code, 400)
        self.assertIn("author", self.body(r)["message"])
        self.assertEqual(PmComment.objects.filter(item=item).count(), 0)

    def test_viewer_cannot_comment(self):
        """只读成员不能发评论（403，且库里不留痕）。"""
        item = self.make_item(title="QA 只读评论")
        self.client.force_login(self.viewer)
        r = self.api("post", self.comment_url(item), {"body": "我能说话吗"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("只读", self.body(r)["message"])
        self.assertEqual(PmComment.objects.filter(item=item).count(), 0)

    def test_viewer_can_read_comments(self):
        """但**能看**：只读的意思是"不能改"，不是"看不见"。"""
        item = self.make_item(title="QA 只读看评论")
        PmComment.objects.create(item=item, author=self.member, body="看得到")
        self.client.force_login(self.viewer)
        r = self.api("get", self.comment_url(item))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.body(r)["data"]), 1)

    def test_outsider_gets_404_not_403(self):
        """非成员 → **404**（不泄露"这条工作项存在"）。

        与项目详情回 403 的做法不同：协作资源是按数字 id 定位的，
        回 403 等于告诉探测者"这个 id 有东西，只是你不该看"。
        """
        item = self.make_item(title="QA 外人评论")
        self.client.force_login(self.outsider)
        self.assertEqual(self.api("get", self.comment_url(item)).status_code, 404)
        r = self.api("post", self.comment_url(item), {"body": "外人"})
        self.assertEqual(r.status_code, 404)


# ============================================================
# 14. 分工 RACI（规则 R1–R3）
# ============================================================
class RaciTests(CollabFixture):
    def raci_url(self, item):
        return f"/api/pm/items/{item.pk}/raci/"

    def test_raci_exactly_one_accountable(self):
        """**关键守卫**：0 个 A 与 2 个 A 都要 400，且两句文案不同。

        为什么两句要分开写：0 个 A 是"还没指定"，2 个 A 是"指定重了"，
        用户要做的动作完全不同（一个是补人选，一个是去掉一个）。
        一句"RACI 不合法"会让人不知道该改哪里。
        """
        item = self.make_item(title="QA 分工")
        self.client.force_login(self.owner)

        r = self.api("put", self.raci_url(item),
                     {"raci": [{"user": self.member.pk, "role": "r"}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("这条任务还没有指定责任人（只能有 1 个 A）",
                      self.body(r)["message"])

        r = self.api("put", self.raci_url(item), {"raci": [
            {"user": self.member.pk, "role": "a"},
            {"user": self.ws_bag.pk, "role": "a"},
        ]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("一条工作项只能有 1 个责任人", self.body(r)["message"])

        self.assertEqual(PmRaci.objects.filter(item=item).count(), 0)

    def test_raci_empty_is_allowed(self):
        """RACI **全空允许**（"还没分工"是常态，强制会让人建不了任务）。"""
        item = self.make_item(title="QA 空分工")
        self.client.force_login(self.owner)
        r = self.api("put", self.raci_url(item), {"raci": []})
        self.assertEqual(r.status_code, 200)
        data = self.body(r)["data"]
        self.assertEqual([len(data[k]) for k in ("r", "a", "c", "i")],
                         [0, 0, 0, 0])

    def test_raci_put_replaces_not_appends(self):
        """**关键守卫**：PUT 是整体覆盖，第二次提交会把第一次的整组替换掉。"""
        item = self.make_item(title="QA 覆盖分工")
        self.client.force_login(self.owner)
        self.api("put", self.raci_url(item), {"raci": [
            {"user": self.member.pk, "role": "r"},
            {"user": self.owner.pk, "role": "a"},
            {"user": self.ws_bag.pk, "role": "c"},
        ]})
        self.assertEqual(PmRaci.objects.filter(item=item).count(), 3)

        r = self.api("put", self.raci_url(item), {"raci": [
            {"user": self.ws_bag.pk, "role": "a"},
        ]})
        self.assertEqual(r.status_code, 200)
        rows = list(PmRaci.objects.filter(item=item)
                    .values_list("user_id", "role"))
        self.assertEqual(rows, [(self.ws_bag.pk, "a")])
        self.assertEqual(len(self.body(r)["data"]["a"]), 1)

    def test_raci_same_user_two_roles_rejected(self):
        """R3：同一人同一条工作项只能一个角色（否则问责时说不清身份）。"""
        item = self.make_item(title="QA 一人两角")
        self.client.force_login(self.owner)
        r = self.api("put", self.raci_url(item), {"raci": [
            {"user": self.member.pk, "role": "r"},
            {"user": self.member.pk, "role": "c"},
            {"user": self.owner.pk, "role": "a"},
        ]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("只能有一个角色", self.body(r)["message"])
        self.assertEqual(PmRaci.objects.filter(item=item).count(), 0)

    def test_raci_cross_project_member_rejected(self):
        """跨项目成员不能分工（他看不到这条任务，等于挂了个假责任人）。"""
        outsider_of_project_but_member_elsewhere = make_user("qa_pm_other_owner")
        PmProjectMember.objects.create(project=self.other_project,
                                       user=outsider_of_project_but_member_elsewhere,
                                       role=MemberRole.MEMBER.value)
        item = self.make_item(title="QA 跨项目分工")
        self.client.force_login(self.owner)
        r = self.api("put", self.raci_url(item), {"raci": [
            {"user": outsider_of_project_but_member_elsewhere.pk, "role": "a"},
        ]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("不是本项目的成员", self.body(r)["message"])

    def test_raci_unknown_user_rejected(self):
        item = self.make_item(title="QA 不存在的人")
        self.client.force_login(self.owner)
        r = self.api("put", self.raci_url(item),
                     {"raci": [{"user": 999999, "role": "a"}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("成员不存在", self.body(r)["message"])

    def test_raci_invalid_role_rejected(self):
        """R1：角色只能是 R/A/C/I（四种之外一律 400，不静默当成 R）。"""
        item = self.make_item(title="QA 非法角色")
        self.client.force_login(self.owner)
        r = self.api("put", self.raci_url(item),
                     {"raci": [{"user": self.member.pk, "role": "x"}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("角色只能是", self.body(r)["message"])

    def test_raci_missing_field_400(self):
        item = self.make_item(title="QA 缺字段")
        self.client.force_login(self.owner)
        r = self.api("put", self.raci_url(item), {})
        self.assertEqual(r.status_code, 400)
        self.assertIn("缺少 raci 字段", self.body(r)["message"])

    def test_raci_not_list_400(self):
        item = self.make_item(title="QA 非数组")
        self.client.force_login(self.owner)
        r = self.api("put", self.raci_url(item), {"raci": "member"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("raci 必须是数组", self.body(r)["message"])

    def test_raci_get_groups_shape(self):
        """GET 的形状就是校验：``a`` 恒为长度 0 或 1 的数组。"""
        item = self.make_item(title="QA 分工形状")
        PmRaci.objects.create(item=item, user=self.member, role="r")
        PmRaci.objects.create(item=item, user=self.owner, role="a")
        self.client.force_login(self.member)
        r = self.api("get", self.raci_url(item))
        self.assertEqual(r.status_code, 200)
        data = self.body(r)["data"]
        self.assertEqual(sorted(data.keys()), ["a", "c", "i", "r"])
        self.assertEqual(len(data["a"]), 1)
        self.assertEqual(data["a"][0]["user"], self.owner.pk)
        self.assertIn("role_display", data["a"][0])

    def test_raci_rows_order_is_r_a_c_i(self):
        """服务层排序：R→A→C→I（不是字典序 a→c→i→r），同角色按人名。"""
        item = self.make_item(title="QA 分工排序")
        PmRaci.objects.create(item=item, user=self.viewer, role="i")
        PmRaci.objects.create(item=item, user=self.ws_bag, role="c")
        PmRaci.objects.create(item=item, user=self.owner, role="a")
        PmRaci.objects.create(item=item, user=self.member, role="r")
        self.assertEqual([r.role for r in services.raci_rows(item)],
                         ["r", "a", "c", "i"])

    def test_raci_db_rejects_second_accountable(self):
        """DB 层的"最多一个 A"（部分唯一索引）—— 服务层漏判时最后一道。

        为什么必须落在数据库：两个并发请求各插一个 A 时，
        服务层的"先查再插"会双双通过，结果出现两个 A（= 没有责任人）。
        """
        from django.db import IntegrityError, transaction

        item = self.make_item(title="QA 两个负责人")
        PmRaci.objects.create(item=item, user=self.owner, role="a")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PmRaci.objects.create(item=item, user=self.member, role="a")

    def test_raci_db_rejects_duplicate_triple(self):
        """``unique(item, user, role)``：同一人同一角色不能有两条。"""
        from django.db import IntegrityError, transaction

        item = self.make_item(title="QA 重复分工")
        PmRaci.objects.create(item=item, user=self.member, role="r")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PmRaci.objects.create(item=item, user=self.member, role="r")

    def test_raci_put_is_atomic(self):
        """整组校验不通过时**一条都不写**（原来那组必须完好）。

        反例：边校验边删，第 2 条不合法时第 1 条已经删了 ——
        用户看到"保存失败"，但分工其实已经少了一半。
        """
        item = self.make_item(title="QA 分工原子性")
        PmRaci.objects.create(item=item, user=self.owner, role="a")
        self.client.force_login(self.owner)
        r = self.api("put", self.raci_url(item), {"raci": [
            {"user": self.member.pk, "role": "r"},
            {"user": 999999, "role": "a"},
        ]})
        self.assertEqual(r.status_code, 400)
        rows = list(PmRaci.objects.filter(item=item)
                    .values_list("user_id", "role"))
        self.assertEqual(rows, [(self.owner.pk, "a")])

    def test_raci_viewer_cannot_put(self):
        item = self.make_item(title="QA 只读分工")
        self.client.force_login(self.viewer)
        r = self.api("put", self.raci_url(item),
                     {"raci": [{"user": self.member.pk, "role": "a"}]})
        self.assertEqual(r.status_code, 403)
        self.assertIn("只读", self.body(r)["message"])

    def test_raci_outsider_gets_404(self):
        item = self.make_item(title="QA 外人分工")
        self.client.force_login(self.outsider)
        self.assertEqual(self.api("get", self.raci_url(item)).status_code, 404)
        self.assertEqual(
            self.api("put", self.raci_url(item), {"raci": []}).status_code, 404)

    def test_raci_requires_login(self):
        item = self.make_item(title="QA 未登录分工")
        r = self.api("get", self.raci_url(item))
        self.assertIn(r.status_code, (302, 403))


# ============================================================
# 15. 依赖（规则 D1–D4 + 日期约束只读提示）
# ============================================================
class DependencyTests(CollabFixture):
    def dep_url(self, item):
        return f"/api/pm/items/{item.pk}/dependencies/"

    def add_dep(self, from_item, to_item, dep_type="fs"):
        return self.api("post", self.dep_url(from_item),
                        {"to_item": to_item.pk, "dep_type": dep_type})

    def test_dependency_self_rejected(self):
        """**关键守卫**：不能依赖自己（自环是最短的环）。"""
        item = self.make_item(title="QA 自依赖")
        self.client.force_login(self.member)
        r = self.add_dep(item, item)
        self.assertEqual(r.status_code, 400)
        self.assertIn("不能依赖自己", self.body(r)["message"])
        self.assertEqual(PmDependency.objects.count(), 0)

    def test_dependency_cycle_rejected(self):
        """**关键守卫**：A→B→C→A 必须 400，且文案里要有「循环」两个字。

        为什么文案必须含"循环"：只说"依赖不合法"时，用户会以为是重复、
        是跨项目、是类型不对 —— 他会在别的地方改半天。
        """
        a = self.make_item(title="QA 环 A")
        b = self.make_item(title="QA 环 B")
        c = self.make_item(title="QA 环 C")
        self.client.force_login(self.member)
        self.assertEqual(self.add_dep(a, b).status_code, 201)
        self.assertEqual(self.add_dep(b, c).status_code, 201)

        r = self.add_dep(c, a)
        self.assertEqual(r.status_code, 400)
        self.assertIn("循环", self.body(r)["message"])
        self.assertEqual(PmDependency.objects.count(), 2)

    def test_dependency_cycle_rejected_by_service(self):
        """同一条规则在服务层也要成立（前端绕过视图后的最后一道）。"""
        from rest_framework.exceptions import ValidationError

        a = self.make_item(title="QA 环服务 A")
        b = self.make_item(title="QA 环服务 B")
        services.add_dependency(a, b.pk, "fs")
        with self.assertRaises(ValidationError) as ctx:
            services.add_dependency(b, a.pk, "fs")
        self.assertIn("循环", str(ctx.exception.detail))

    def test_dependency_cross_project_rejected(self):
        """D2：依赖只能在同一个项目内（跨项目依赖没有共同的甘特时间轴）。"""
        item = self.make_item(title="QA 跨项目依赖")
        self.client.force_login(self.owner)
        r = self.add_dep(item, self.other_item)
        self.assertEqual(r.status_code, 400)
        self.assertIn("依赖只能在同一个项目内", self.body(r)["message"])

    def test_dependency_duplicate_rejected(self):
        """D4：同 (from, to, type) 重复 → 400（不是 409、不是静默成功）。"""
        a = self.make_item(title="QA 重复 A")
        b = self.make_item(title="QA 重复 B")
        self.client.force_login(self.member)
        self.assertEqual(self.add_dep(a, b).status_code, 201)
        r = self.add_dep(a, b)
        self.assertEqual(r.status_code, 400)
        self.assertIn("这条依赖已经存在", self.body(r)["message"])
        self.assertEqual(PmDependency.objects.count(), 1)

    def test_dependency_invalid_type_rejected(self):
        """只做 FS/SS/FF；``sf`` 明确不支持（无真实用例 + 抬高环检测复杂度）。"""
        a = self.make_item(title="QA 类型 A")
        b = self.make_item(title="QA 类型 B")
        self.client.force_login(self.member)
        r = self.add_dep(a, b, "sf")
        self.assertEqual(r.status_code, 400)
        self.assertIn("依赖类型只能是", self.body(r)["message"])

    def test_dependency_target_not_exist(self):
        a = self.make_item(title="QA 目标不存在")
        self.client.force_login(self.member)
        r = self.api("post", self.dep_url(a),
                     {"to_item": 999999, "dep_type": "fs"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("后置工作项不存在", self.body(r)["message"])

    def test_dependency_violation_fs(self):
        """FS：``to.plan_start >= from.plan_finish``，违反时给中文说明。"""
        a = self.make_item(title="QA FS 前置", plan_finish=date(2026, 6, 10))
        b = self.make_item(title="QA FS 后置", plan_start=date(2026, 6, 5))
        PmDependency.objects.create(from_item=a, to_item=b,
                                    dep_type=DependencyType.FS.value)
        self.client.force_login(self.member)
        rows = self.body(self.api("get", self.dep_url(b)))["data"]
        self.assertEqual(len(rows), 1)
        self.assertIn("早于前置完成日期", rows[0]["violation"])

    def test_dependency_violation_fs_ok(self):
        a = self.make_item(title="QA FS 前置 ok", plan_finish=date(2026, 6, 10))
        b = self.make_item(title="QA FS 后置 ok", plan_start=date(2026, 6, 10))
        PmDependency.objects.create(from_item=a, to_item=b,
                                    dep_type=DependencyType.FS.value)
        self.client.force_login(self.member)
        rows = self.body(self.api("get", self.dep_url(b)))["data"]
        self.assertIsNone(rows[0]["violation"])

    def test_dependency_violation_ss(self):
        """SS：``to.plan_start >= from.plan_start``。"""
        a = self.make_item(title="QA SS 前置", plan_start=date(2026, 7, 10))
        b = self.make_item(title="QA SS 后置", plan_start=date(2026, 7, 1))
        PmDependency.objects.create(from_item=a, to_item=b,
                                    dep_type=DependencyType.SS.value)
        self.client.force_login(self.member)
        rows = self.body(self.api("get", self.dep_url(b)))["data"]
        self.assertIn("早于前置开始日期", rows[0]["violation"])

    def test_dependency_violation_ff(self):
        """FF：``to.plan_finish >= from.plan_finish``。"""
        a = self.make_item(title="QA FF 前置", plan_finish=date(2026, 8, 10))
        b = self.make_item(title="QA FF 后置", plan_finish=date(2026, 8, 1))
        PmDependency.objects.create(from_item=a, to_item=b,
                                    dep_type=DependencyType.FF.value)
        self.client.force_login(self.member)
        rows = self.body(self.api("get", self.dep_url(b)))["data"]
        self.assertIn("早于前置完成日期", rows[0]["violation"])

    def test_dependency_violation_null_when_dates_missing(self):
        """缺日期 → ``None``（不报违规）。

        没有日期就无从比较，报一条"违反"是**假事实**——
        而假事实比不报更贵：用户会去改一个本来没错的日期。
        """
        a = self.make_item(title="QA 无日期前置")
        b = self.make_item(title="QA 无日期后置")
        dep = PmDependency.objects.create(from_item=a, to_item=b,
                                          dep_type=DependencyType.FS.value)
        self.assertIsNone(services.dependency_violation(dep))

    def test_dependency_direction_out_and_in(self):
        """方向语义：from 那边是 ``out``，to 那边是 ``in``，两边都能看到。"""
        a = self.make_item(title="QA 方向前置")
        b = self.make_item(title="QA 方向后置")
        PmDependency.objects.create(from_item=a, to_item=b,
                                    dep_type=DependencyType.FS.value)
        self.client.force_login(self.member)

        out_rows = self.body(self.api("get", self.dep_url(a)))["data"]
        self.assertEqual(out_rows[0]["direction"], "out")
        self.assertEqual(out_rows[0]["other_item"]["id"], b.pk)

        in_rows = self.body(self.api("get", self.dep_url(b)))["data"]
        self.assertEqual(in_rows[0]["direction"], "in")
        self.assertEqual(in_rows[0]["other_item"]["id"], a.pk)

    def test_dependency_rows_returns_both_directions(self):
        """服务层：入向 + 出向合并返回（缺一边用户会漏掉约束）。"""
        a = self.make_item(title="QA 合并 A")
        b = self.make_item(title="QA 合并 B")
        c = self.make_item(title="QA 合并 C")
        PmDependency.objects.create(from_item=a, to_item=b)
        PmDependency.objects.create(from_item=c, to_item=b)
        self.assertEqual(len(services.dependency_rows(b)), 2)

    def test_dependency_delete(self):
        a = self.make_item(title="QA 删依赖 A")
        b = self.make_item(title="QA 删依赖 B")
        dep = PmDependency.objects.create(from_item=a, to_item=b)
        self.client.force_login(self.member)
        r = self.api("delete", f"/api/pm/dependencies/{dep.pk}/")
        self.assertEqual(r.status_code, 204)
        self.assertFalse(PmDependency.objects.filter(pk=dep.pk).exists())

    def test_dependency_delete_by_outsider_404(self):
        a = self.make_item(title="QA 外人删 A")
        b = self.make_item(title="QA 外人删 B")
        dep = PmDependency.objects.create(from_item=a, to_item=b)
        self.client.force_login(self.outsider)
        r = self.api("delete", f"/api/pm/dependencies/{dep.pk}/")
        self.assertEqual(r.status_code, 404)
        self.assertTrue(PmDependency.objects.filter(pk=dep.pk).exists())

    def test_dependency_viewer_cannot_add(self):
        a = self.make_item(title="QA 只读加 A")
        b = self.make_item(title="QA 只读加 B")
        self.client.force_login(self.viewer)
        r = self.add_dep(a, b)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(PmDependency.objects.count(), 0)

    def test_dependency_never_reschedules(self):
        """**只读铁律**：加依赖/看违规都**不许改任何日期**。

        PM 的日期是"意图"。自动改期的后果是"我拖了一下甘特，
        另一条任务被系统偷偷挪了"—— 本项目反复要避免的静默改数据。
        """
        a = self.make_item(title="QA 不改期 A", plan_start=date(2026, 9, 1),
                           plan_finish=date(2026, 9, 10))
        b = self.make_item(title="QA 不改期 B", plan_start=date(2026, 9, 5),
                           plan_finish=date(2026, 9, 20))
        self.client.force_login(self.member)
        self.assertEqual(self.add_dep(a, b).status_code, 201)
        # 读一次（此时 violation 非空），日期仍必须原样
        self.api("get", self.dep_url(b))
        for item, ps, pf in ((a, date(2026, 9, 1), date(2026, 9, 10)),
                             (b, date(2026, 9, 5), date(2026, 9, 20))):
            item.refresh_from_db()
            self.assertEqual((item.plan_start, item.plan_finish), (ps, pf))

    def test_dependency_delete_item_cascades(self):
        """工作项删了，依赖跟着走（悬空引用不会报错，只会让甘特少一根线）。"""
        a = self.make_item(title="QA 级联 A")
        b = self.make_item(title="QA 级联 B")
        PmDependency.objects.create(from_item=a, to_item=b)
        a.delete()
        self.assertEqual(PmDependency.objects.count(), 0)


# ============================================================
# 16. 标签（全局 + 颜色白名单 + 删除连带清 M2M）
# ============================================================
class LabelTests(CollabFixture):
    def test_label_create_and_item_count(self):
        item = self.make_item(title="QA 标签统计")
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/labels/", {"name": "外协", "color": "orange"})
        self.assertEqual(r.status_code, 201)
        label = self.body(r)["data"]
        self.assertEqual(label["item_count"], 0)

        item.labels.add(label["id"])
        rows = self.body(self.api("get", "/api/pm/labels/"))["data"]
        row = [x for x in rows if x["id"] == label["id"]][0]
        self.assertEqual(row["item_count"], 1)

    def test_label_name_unique_rejected(self):
        """重名 → 400（不是 409），文案带标签名，用户知道是哪一个重了。"""
        self.client.force_login(self.owner)
        self.assertEqual(self.api("post", "/api/pm/labels/",
                                  {"name": "返工"}).status_code, 201)
        r = self.api("post", "/api/pm/labels/", {"name": "返工"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("已经存在", self.body(r)["message"])

    def test_label_color_whitelist_rejected(self):
        """颜色白名单：自由字符串会被拼进 style（XSS / 样式注入）。"""
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/labels/",
                     {"name": "危险", "color": "red; background:url(x)"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("颜色只能是", self.body(r)["message"])

    def test_label_default_color(self):
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/labels/", {"name": "默认色"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.body(r)["data"]["color"], "blue")

    def test_label_empty_name_rejected(self):
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/labels/", {"name": "   "})
        self.assertEqual(r.status_code, 400)
        self.assertIn("标签名不能为空", self.body(r)["message"])

    def test_label_item_count_not_writable(self):
        """``item_count`` 是派生值，传了要报错而不是静默丢弃。"""
        self.client.force_login(self.owner)
        r = self.api("post", "/api/pm/labels/",
                     {"name": "派生值", "item_count": 99})
        self.assertEqual(r.status_code, 400)
        self.assertIn("item_count", self.body(r)["message"])

    def test_label_delete_clears_m2m(self):
        """删标签连带从工作项上摘掉（标签是分类，不是业务数据）。"""
        label = PmLabel.objects.create(name="临时", color="gray")
        item = self.make_item(title="QA 标签清理")
        item.labels.add(label)
        self.client.force_login(self.owner)
        r = self.api("delete", f"/api/pm/labels/{label.pk}/")
        self.assertEqual(r.status_code, 204)
        item.refresh_from_db()
        self.assertEqual(item.labels.count(), 0)

    def test_label_list_sorted_by_name(self):
        PmLabel.objects.create(name="B 类")
        PmLabel.objects.create(name="A 类")
        self.client.force_login(self.member)
        names = [x["name"] for x in
                 self.body(self.api("get", "/api/pm/labels/"))["data"]]
        self.assertEqual(names, sorted(names))

    def test_label_viewer_cannot_create(self):
        self.client.force_login(self.viewer)
        r = self.api("post", "/api/pm/labels/", {"name": "只读建的"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("不能维护标签", self.body(r)["message"])

    def test_label_outsider_cannot_create(self):
        """没有任何项目的人建标签 = 往全局词汇表里塞垃圾。"""
        self.client.force_login(self.outsider)
        r = self.api("post", "/api/pm/labels/", {"name": "外人建的"})
        self.assertEqual(r.status_code, 403)

    def test_label_delete_by_outsider_403(self):
        label = PmLabel.objects.create(name="全局标签")
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.api("delete", f"/api/pm/labels/{label.pk}/").status_code, 403)
        self.assertTrue(PmLabel.objects.filter(pk=label.pk).exists())


# ============================================================
# 17. 优先级 + 读写通道分离
# ============================================================
class PriorityTests(CollabFixture):
    def test_priority_default_is_none(self):
        """默认 ``none``（"没填"），不是 medium —— 替人做决定会让"高"变常态。"""
        item = self.make_item(title="QA 默认优先级")
        item.refresh_from_db()
        self.assertEqual(item.priority, Priority.NONE.value)

    def test_priority_display(self):
        item = self.make_item(title="QA 优先级显示", priority=Priority.URGENT)
        self.client.force_login(self.member)
        row = self.body(self.api("get", f"/api/pm/items/{item.pk}/"))["data"]
        self.assertEqual(row["priority"], "urgent")
        self.assertEqual(row["priority_display"], "紧急")

    def test_priority_invalid_rejected(self):
        item = self.make_item(title="QA 非法优先级")
        self.client.force_login(self.member)
        r = self.api("patch", f"/api/pm/items/{item.pk}/", {"priority": "p0"})
        self.assertEqual(r.status_code, 400)

    def test_priority_filter_is_or(self):
        self.make_item(title="QA 紧急", priority=Priority.URGENT,
                       assignee=self.member)
        self.make_item(title="QA 高", priority=Priority.HIGH,
                       assignee=self.member)
        self.make_item(title="QA 低", priority=Priority.LOW,
                       assignee=self.member)
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            "?flat=1&priority=urgent,high")
        titles = [x["title"] for x in self.body(r)["data"]]
        self.assertCountEqual(titles, ["QA 紧急", "QA 高"])

    def test_priority_filter_unknown_rejected(self):
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            "?flat=1&priority=p0")
        self.assertEqual(r.status_code, 400)
        self.assertIn("未知的优先级", self.body(r)["message"])

    def test_priority_and_labels_are_separate_write_read_channels(self):
        """**关键守卫**：``labels`` 只读（对象数组）、``label_ids`` 只写（id 数组）。

        两个名字刻意不同：前端把拿到的 ``labels`` 原样传回去必须 **400**。
        否则前端会"看起来保存成功"（200），实际什么都没改 ——
        而 DRF 的静默忽略正是本项目最忌讳的那类失败。
        """
        label = PmLabel.objects.create(name="外协", color="red")
        item = self.make_item(title="QA 双通道", priority=Priority.HIGH)
        item.labels.add(label)

        self.client.force_login(self.member)
        row = self.body(self.api("get", f"/api/pm/items/{item.pk}/"))["data"]
        self.assertEqual([x["id"] for x in row["labels"]], [label.pk])
        self.assertIn("name", row["labels"][0])
        # 写入口是 write_only 的：响应里**根本不该出现** label_ids。
        # 这条断言本身就是"两个通道"的证据 —— 读出口给对象，写入口不给回读。
        self.assertNotIn("label_ids", row)

        r = self.api("patch", f"/api/pm/items/{item.pk}/", {"labels": row["labels"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("labels", self.body(r)["message"])

        r = self.api("patch", f"/api/pm/items/{item.pk}/", {"label_ids": []})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.body(r)["data"]["labels"], [])

    def test_label_ids_write_channel(self):
        a = PmLabel.objects.create(name="A 标")
        b = PmLabel.objects.create(name="B 标")
        item = self.make_item(title="QA 写标签")
        self.client.force_login(self.member)
        r = self.api("patch", f"/api/pm/items/{item.pk}/",
                     {"label_ids": [a.pk, b.pk]})
        self.assertEqual(r.status_code, 200)
        # 写入口不回显，用读出口验证：labels 是对象数组
        row = self.body(self.api("get", f"/api/pm/items/{item.pk}/"))["data"]
        self.assertCountEqual([x["id"] for x in row["labels"]], [a.pk, b.pk])

    def test_my_items_ordering_priority(self):
        """``?ordering=priority``：紧急在前，同优先级按计划完成升序。"""
        self.make_item(title="QA 无优先级", assignee=self.member)
        self.make_item(title="QA 紧急后", assignee=self.member,
                       priority=Priority.URGENT,
                       plan_finish=date(2026, 12, 1))
        self.make_item(title="QA 紧急先", assignee=self.member,
                       priority=Priority.URGENT,
                       plan_finish=date(2026, 11, 1))
        self.client.force_login(self.member)
        r = self.api("get", "/api/pm/my/?ordering=priority")
        titles = [x["title"] for x in self.body(r)["data"]]
        self.assertEqual(titles, ["QA 紧急先", "QA 紧急后", "QA 无优先级"])

    def test_my_items_default_order_unchanged(self):
        """默认排序仍是"计划完成升序"（不传 ordering 时行为不许悄悄变）。"""
        self.make_item(title="QA 晚", assignee=self.member,
                       plan_finish=date(2026, 12, 1), priority=Priority.URGENT)
        self.make_item(title="QA 早", assignee=self.member,
                       plan_finish=date(2026, 11, 1))
        self.client.force_login(self.member)
        titles = [x["title"] for x in
                  self.body(self.api("get", "/api/pm/my/"))["data"]]
        self.assertEqual(titles, ["QA 早", "QA 晚"])


# ============================================================
# 18. 筛选扩展（AND / OR / 筛先于建树）+ 迁移守卫
# ============================================================
class FilterExtensionTests(CollabFixture):
    def test_filter_labels_is_and(self):
        """标签筛选是 **AND**：``labels=1,2`` 要求同时含两个标签。

        实现方式是"连着 filter 两次"（每次一次独立 join）。
        写成 ``labels__in=[1,2]`` 会变成 OR —— 那是**另一个功能**，
        而且界面上看不出来（都返回"有结果"）。
        """
        l1 = PmLabel.objects.create(name="AND-1")
        l2 = PmLabel.objects.create(name="AND-2")
        both = self.make_item(title="QA 两个标签")
        both.labels.add(l1, l2)
        one = self.make_item(title="QA 一个标签")
        one.labels.add(l1)

        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            f"?flat=1&labels={l1.pk},{l2.pk}")
        titles = [x["title"] for x in self.body(r)["data"]]
        self.assertEqual(titles, ["QA 两个标签"])

    def test_filter_labels_bad_id_rejected(self):
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            "?flat=1&labels=abc")
        self.assertEqual(r.status_code, 400)
        self.assertIn("标签 id 必须是数字", self.body(r)["message"])

    def test_filter_assignee(self):
        mine = self.make_item(title="QA 我的", assignee=self.member)
        self.make_item(title="QA 别人的", assignee=self.owner)
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            f"?flat=1&assignee={self.member.pk}")
        self.assertEqual([x["id"] for x in self.body(r)["data"]], [mine.pk])

    def test_filter_status_is_or(self):
        doing = self.make_item(title="QA 进行中", status=ItemStatus.DOING)
        blocked = self.make_item(title="QA 阻塞", status=ItemStatus.BLOCKED)
        self.make_item(title="QA 待开始", status=ItemStatus.TODO)
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            "?flat=1&status=doing,blocked")
        self.assertCountEqual([x["id"] for x in self.body(r)["data"]],
                              [doing.pk, blocked.pk])

    def test_filter_status_unknown_rejected(self):
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            "?flat=1&status=open")
        self.assertEqual(r.status_code, 400)
        self.assertIn("未知的状态", self.body(r)["message"])

    def test_filter_runs_before_tree(self):
        """筛先于建树：父阶段被筛掉时，子项不许"挂在空气里"。

        反例：先建树再筛，子项留在树里但父项没了 ——
        界面上是一批没有归属的任务，而且不报错。
        """
        stage = self.make_item(kind=WorkItemKind.STAGE, title="QA 阶段",
                               priority=Priority.LOW)
        self.make_item(title="QA 子任务", parent=stage,
                       priority=Priority.URGENT)
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            "?priority=urgent")
        data = self.body(r)["data"]
        self.assertEqual(data["count"], 1)
        self.assertEqual([x["title"] for x in data["items"]], ["QA 子任务"])

    def test_filter_combined(self):
        l1 = PmLabel.objects.create(name="组合")
        hit = self.make_item(title="QA 组合命中", priority=Priority.URGENT,
                             status=ItemStatus.DOING, assignee=self.member)
        hit.labels.add(l1)
        self.make_item(title="QA 组合差一个条件", priority=Priority.LOW,
                       status=ItemStatus.DOING, assignee=self.member)
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/projects/{self.project.pk}/items/"
                            f"?flat=1&priority=urgent&status=doing"
                            f"&assignee={self.member.pk}&labels={l1.pk}")
        self.assertEqual([x["id"] for x in self.body(r)["data"]], [hit.pk])

    def test_my_items_labels_filter(self):
        l1 = PmLabel.objects.create(name="我的标签")
        hit = self.make_item(title="QA 我的带标签", assignee=self.member)
        hit.labels.add(l1)
        self.make_item(title="QA 我的无标签", assignee=self.member)
        self.client.force_login(self.member)
        r = self.api("get", f"/api/pm/my/?labels={l1.pk}")
        self.assertEqual([x["id"] for x in self.body(r)["data"]], [hit.pk])

    def test_my_items_priority_filter(self):
        urgent = self.make_item(title="QA 我的紧急", assignee=self.member,
                                priority=Priority.URGENT)
        self.make_item(title="QA 我的普通", assignee=self.member)
        self.client.force_login(self.member)
        r = self.api("get", "/api/pm/my/?priority=urgent")
        self.assertEqual([x["id"] for x in self.body(r)["data"]], [urgent.pk])


class MigrationGuardTests(PmFixture):
    """迁移不破坏老数据（spec §5.3）。

    新加的是 ``priority``（默认 none）与 ``labels``（M2M，可空）。
    判据：**不显式传这两个字段**建出来的行，必须落在"没填"这一档 ——
    若默认值写成 medium 或给个默认标签，老任务会被凭空升级/归类，
    而这种变化在界面上看不出来（只是排序变了）。
    """

    def test_new_fields_default_for_existing_rows(self):
        item = PmWorkItem.objects.create(
            project=self.project, kind=WorkItemKind.TASK, title="QA 迁移守卫")
        item.refresh_from_db()
        self.assertEqual(item.priority, "none")
        self.assertEqual(item.labels.count(), 0)

    def test_priority_has_db_index(self):
        """``priority`` 必须有索引："我的任务"按优先级排序是高频查询。"""
        field = PmWorkItem._meta.get_field("priority")
        self.assertTrue(field.db_index)
