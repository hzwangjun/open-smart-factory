"""TOC M5 改善闭环 + M6 约束转移 守卫。

锁住规划 `docs/toc_product_roadmap.md` §3 M5 / §3 M6 与
`docs/toc_metrics_framework.md` 首期规则 44 的硬口径：

M5：
1. 改善单必须挂到某条约束档案（无 constraint 400；不存在的约束 400；
   已关闭的约束 400；不可见车间的约束 403）；
2. 新建默认 open；建/改/关全流程；只读角色写 403；
3. 验收看「约束是否变化」（规则 44）：「效率提升 X%」写法被 400 拒绝，
   「约束工序排队天数下降」类可验证读数通过；
4. 关闭必填 conclusion（API 400 + DB CHECK 兜底）；关闭后不可再改/不可重复关；
   已关闭不可改挂；创建后不可改挂别的约束（不同约束不能串）；
5. 逾期未验收：未关闭且过复查日 review_overdue=true（含 ?overdue=1 筛选）；
6. 车间隔离：看不到/改不到别车间的改善单（404），?constraint= 不可见 → 404。

M6：
1. transfer 事务：关旧档（写 close_reason、清主标记）→ 开新档（默认 active 并设主）
   → 旧档下 open 改善单改挂新档（done/closed 留旧档做历史）；
2. close_reason 必填；缺失/空白 400；旧档已 closed 不能再 transfer；
   新旧完全相同 → 400 same_constraint 且无副作用；
3. 主约束全厂唯一：旧档非主且另有主时转移 → 旧主被降级（demoted_primary_ids），
   仍只有一条主；事务异常整体回滚（旧档仍生效、无新档、改善单不动）；
4. 只有管理层可转移：车间主任/别车间/只读角色 403 transfer_forbidden（或只读拦截），
   管理层（不限车间角色）200；
5. 新档 status=draft 参数：只开草稿不设主、旧主已清、pending_primary 可见；
   buffer_hours 缺省按初值 1.5 班次重设、显式值可用、<1 班次 400；
6. transfer-hint 只读：当前无按天快照 → available=false、candidates=[]，
   即使库里有约束/改善单也绝不编造候选（不自动生效）。
"""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from common.enums import Workshop
from common.tests import BAG, FLEXO, WorldMixin, make_user
from dashboard.roles import sync_roles
from mes import toc_constraint_api
from mes.models import (TocConstraint, TocConstraintStatus, TocImprovement,
                        TocImprovementStatus)

C_URL = "/api/v1/mes/toc-constraints/"
I_URL = "/api/v1/mes/toc-improvements/"


class TocBase(WorldMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        sync_roles()

    def setUp(self):
        self.admin = make_user("qa_m56_su", superuser=True)
        self.flexo_user = make_user("qa_m56_flexo", role="车间主任",
                                    workshops=(FLEXO,))
        self.bag_user = make_user("qa_m56_bag", role="车间主任",
                                  workshops=(BAG,))
        self.guest = make_user("qa_m56_guest", role="只读访客")
        self.client.force_login(self.admin)

    # ---- HTTP helpers ----
    def _post(self, url, data, expect=None):
        r = self.client.post(url, data, content_type="application/json")
        if expect is not None:
            self.assertEqual(r.status_code, expect, r.content[:600])
        return r

    def _patch(self, url, data, expect=None):
        r = self.client.patch(url, data, content_type="application/json")
        if expect is not None:
            self.assertEqual(r.status_code, expect, r.content[:600])
        return r

    # ---- Constraint fixtures ----
    def _constraint_payload(self, **overrides):
        data = {
            "workshop": FLEXO,
            "object_type": "machine",
            "object_ref": "QA-M-F1",
            "constraint_type": "capacity",
            "rationale": "负荷读数：凹印-1 未来 7 日负荷率 104%（人工复核）",
            "review_on": (timezone.localdate() + timedelta(days=7)).isoformat(),
        }
        data.update(overrides)
        return data

    def _mk_constraint(self, status_value="active", **overrides):
        payload = self._constraint_payload(**overrides)
        if status_value is not None:
            payload["status"] = status_value
        r = self._post(C_URL, payload, expect=201)
        return r.json()

    def _mk_primary(self, **overrides):
        row = self._mk_constraint(status_value="active", **overrides)
        r = self._post(f"{C_URL}{row['id']}/primary/", {}, expect=200)
        return r.json()

    # ---- Improvement fixtures ----
    def _imp_payload(self, constraint_id, **overrides):
        data = {
            "constraint": constraint_id,
            "title": "凹印-1 前排队天数持续 4 天",
            "problem": "现场观察：凹印前待加工批次堆积",
            "hypothesis": "换型时间占约束时间 40%，批量规则偏小",
            "dilemma": "合并批量会增库存，拆小批量会吞约束产能",
            "action": "把凹印换型标准化并设最小批量 500",
            "acceptance_metric": "约束工序排队天数下降（约束前在制从 6 批降到 3 批）",
            "owner": "张工",
            "review_on": (timezone.localdate() + timedelta(days=14)).isoformat(),
        }
        data.update(overrides)
        return data

    def _mk_imp(self, constraint_id, expect=201, **overrides):
        r = self._post(I_URL, self._imp_payload(constraint_id, **overrides),
                       expect=expect)
        return r.json()

    def _direct_imp(self, constraint, **overrides):
        data = {
            "constraint_id": constraint.pk if hasattr(constraint, "pk") else constraint,
            "title": "直接写库夹具",
            "hypothesis": "假设",
            "action": "动作",
            "acceptance_metric": "约束工序排队天数下降",
            "owner": "李工",
            "review_on": timezone.localdate() + timedelta(days=7),
        }
        data.update(overrides)
        return TocImprovement.objects.create(**data)


# ============================================================
# M5 改善闭环
# ============================================================
class ImprovementCreateTests(TocBase):
    def test_constraint_is_mandatory_and_must_exist(self):
        old = self._mk_constraint()
        payload = self._imp_payload(old["id"])
        payload.pop("constraint")
        r = self._post(I_URL, payload, expect=400)
        self.assertIn("constraint", r.json()["message"])
        self.assertIsNone(r.json()["data"])

        r = self._post(I_URL, self._imp_payload(999999), expect=400)
        self.assertIn("约束档案不存在", r.json()["message"])

        r = self._post(I_URL, self._imp_payload("abc"), expect=400)
        self.assertIn("constraint", r.json()["message"])
        self.assertEqual(TocImprovement.objects.count(), 0)

    def test_required_fields_missing_are_400_with_field_names(self):
        c = self._mk_constraint()
        for field in ("title", "hypothesis", "action",
                      "acceptance_metric", "owner", "review_on"):
            payload = self._imp_payload(c["id"])
            payload.pop(field)
            r = self._post(I_URL, payload, expect=400)
            self.assertIn(field, r.json()["message"], f"{field}: {r.content[:300]}")
        for field in ("title", "hypothesis", "action",
                      "acceptance_metric", "owner"):
            r = self._post(I_URL, self._imp_payload(c["id"], **{field: "   "}),
                           expect=400)
            self.assertIn(field, r.json()["message"])
        r = self._post(I_URL, self._imp_payload(c["id"], review_on="2027/01/01"),
                       expect=400)
        self.assertIn("review_on", r.json()["message"])
        self.assertEqual(TocImprovement.objects.count(), 0)

    def test_create_defaults_open_and_echoes_constraint(self):
        c = self._mk_constraint(object_ref="QA-M-F9",
                                constraint_type="feeding")
        r = self._post(I_URL, self._imp_payload(c["id"]), expect=201)
        body = r.json()
        self.assertEqual(body["status"], "open")
        self.assertEqual(body["status_display"], "进行中")
        self.assertEqual(body["constraint"], c["id"])
        self.assertEqual(body["workshop"], FLEXO)
        self.assertEqual(body["created_by_name"], "qa_m56_su")
        self.assertEqual(body["hypothesis"], "换型时间占约束时间 40%，批量规则偏小")
        self.assertEqual(body["dilemma"], "合并批量会增库存，拆小批量会吞约束产能")
        self.assertEqual(body["constraint_summary"]["id"], c["id"])
        self.assertEqual(body["constraint_summary"]["object_ref"], "QA-M-F9")
        self.assertEqual(body["constraint_summary"]["constraint_type"], "feeding")
        self.assertIn("QA-M-F9", body["constraint_display"])
        self.assertEqual(body["conclusion"], "")
        self.assertIsNone(body["closed_at"])
        self.assertFalse(body["review_overdue"])

    def test_dilemma_problem_optional(self):
        c = self._mk_constraint()
        payload = self._imp_payload(c["id"])
        payload.pop("dilemma")
        payload.pop("problem")
        r = self._post(I_URL, payload, expect=201)
        self.assertEqual(r.json()["dilemma"], "")
        self.assertEqual(r.json()["problem"], "")

    def test_rule44_rejects_efficiency_percent_metric(self):
        """规则 44：验收看约束是否变化，禁止「效率提升 X%」作为验收指标。"""
        c = self._mk_constraint()
        for bad in ("效率提升 20%", "效率提高X%", "产能利用率提升 15％",
                    "OEE 提高 8%"):
            r = self._post(I_URL, self._imp_payload(c["id"],
                                                    acceptance_metric=bad),
                           expect=400)
            msg = r.json()["message"]
            self.assertIn("acceptance_metric", msg, f"{bad}: {msg}")
            self.assertIn("规则 44", msg)
        self.assertEqual(TocImprovement.objects.count(), 0)
        for good in ("约束工序排队天数下降",
                     "约束负荷率从 104% 降到 90% 以下",
                     "约束前在制中位数下降、超期占比下降"):
            self._mk_imp(c["id"], acceptance_metric=good)

    def test_closed_constraint_rejects_new_improvement(self):
        c = self._mk_constraint()
        self.assertEqual(
            self._post(f"{C_URL}{c['id']}/close/",
                       {"close_reason": "被打破"}).status_code, 200)
        r = self._post(I_URL, self._imp_payload(c["id"]), expect=400)
        self.assertIn("已关闭", r.json()["message"])
        self.assertEqual(TocImprovement.objects.count(), 0)

    def test_db_constraints_guard_direct_writes(self):
        c = self._mk_constraint()
        bad_cases = [
            {"title": ""},
            {"hypothesis": ""},
            {"action": ""},
            {"acceptance_metric": ""},
            {"owner": ""},
            {"status": "running"},
            {"status": TocImprovementStatus.CLOSED, "conclusion": ""},
            {"status": TocImprovementStatus.CLOSED, "conclusion": "有效",
             "closed_at": None},
        ]
        for extra in bad_cases:
            with self.subTest(extra=extra):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        self._direct_imp(c["id"], **extra)
        self.assertEqual(TocImprovement.objects.count(), 0)
        # 约束档案被改善单引用时不可删（PROTECT）
        imp = self._direct_imp(c["id"])
        with self.assertRaises(ProtectedError):
            with transaction.atomic():
                TocConstraint.objects.get(pk=c["id"]).delete()
        self.assertTrue(TocImprovement.objects.filter(pk=imp.pk).exists())


class ImprovementUpdateCloseTests(TocBase):
    def test_update_fields_and_open_done_transition(self):
        c = self._mk_constraint()
        imp = self._mk_imp(c["id"])
        r = self._patch(f"{I_URL}{imp['id']}/", {
            "owner": "王工",
            "action": "把凹印换型标准化并设最小批量 500（已排 3/1 起执行）",
            "status": "done",
        }, expect=200)
        body = r.json()
        self.assertEqual(body["owner"], "王工")
        self.assertEqual(body["status"], "done")
        self.assertEqual(body["status_display"], "待复查")
        self.assertIn("3/1", body["action"])
        self.assertEqual(body["title"], imp["title"], "未传字段保持不变")
        # done → open 允许（继续改善）
        r = self._patch(f"{I_URL}{imp['id']}/", {"status": "open"}, expect=200)
        self.assertEqual(r.json()["status"], "open")

    def test_patch_to_closed_rejected_must_use_close(self):
        c = self._mk_constraint()
        imp = self._mk_imp(c["id"])
        r = self._patch(f"{I_URL}{imp['id']}/", {"status": "closed"}, expect=400)
        self.assertIn("status", r.json()["message"])
        self.assertIn("close", r.json()["message"])
        self.assertEqual(TocImprovement.objects.get(pk=imp["id"]).status, "open")

    def test_update_cannot_reattach_to_another_constraint(self):
        """不同约束不能串：改善单创建后不得改挂到别的约束档案。"""
        c1 = self._mk_constraint(object_ref="QA-M-F1")
        c2 = self._mk_constraint(object_ref="QA-M-F2")
        imp = self._mk_imp(c1["id"])
        r = self._patch(f"{I_URL}{imp['id']}/", {"constraint": c2["id"]},
                        expect=400)
        self.assertIn("constraint", r.json()["message"])
        self.assertIn("不能改挂", r.json()["message"])
        self.assertEqual(TocImprovement.objects.get(pk=imp["id"]).constraint_id,
                         c1["id"])
        # 传相同的 constraint 幂等通过
        self._patch(f"{I_URL}{imp['id']}/", {"constraint": c1["id"]}, expect=200)

    def test_update_rule44_applies_too(self):
        c = self._mk_constraint()
        imp = self._mk_imp(c["id"])
        r = self._patch(f"{I_URL}{imp['id']}/",
                        {"acceptance_metric": "效率提升 30%"}, expect=400)
        self.assertIn("规则 44", r.json()["message"])

    def test_close_requires_conclusion_api_and_db(self):
        c = self._mk_constraint()
        imp = self._mk_imp(c["id"])
        for bad in ({}, {"conclusion": ""}, {"conclusion": "   "},
                    {"conclusion": None}):
            r = self._post(f"{I_URL}{imp['id']}/close/", bad, expect=400)
            self.assertIn("conclusion", r.json()["message"])
        obj = TocImprovement.objects.get(pk=imp["id"])
        self.assertEqual(obj.status, TocImprovementStatus.OPEN)
        self.assertEqual(obj.conclusion, "")
        self.assertIsNone(obj.closed_at)

        r = self._post(f"{I_URL}{imp['id']}/close/", {
            "conclusion": "有效：约束排队天数由 6 天降到 2 天，约束负荷率跌破 90%",
        }, expect=200)
        body = r.json()
        self.assertEqual(body["status"], "closed")
        self.assertEqual(body["status_display"], "已关闭")
        self.assertIn("约束排队天数", body["conclusion"])
        self.assertEqual(body["closed_by_name"], "qa_m56_su")
        self.assertIsNotNone(body["closed_at"])
        self.assertFalse(body["review_overdue"])

        # 重复关闭 / 关闭后修改 → 400
        r = self._post(f"{I_URL}{imp['id']}/close/",
                       {"conclusion": "再关一次"}, expect=400)
        self.assertEqual(r.json()["code"], "improvement_already_closed")
        r = self._patch(f"{I_URL}{imp['id']}/", {"owner": "改不动"},
                        expect=400)
        self.assertEqual(r.json()["code"], "improvement_closed")

        # DB 兜底：closed 且 conclusion 为空 / closed_at 为空写不进去
        for extra in ({"conclusion": "", "closed_at": timezone.now()},
                      {"conclusion": "有效", "closed_at": None}):
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    self._direct_imp(c["id"], status=TocImprovementStatus.CLOSED,
                                     **extra)

    def test_review_overdue_and_filter(self):
        c = self._mk_constraint()
        today = timezone.localdate()
        overdue = self._mk_imp(c["id"],
                               review_on=(today - timedelta(days=1)).isoformat())
        due_today = self._mk_imp(c["id"], review_on=today.isoformat())
        done_overdue = self._mk_imp(
            c["id"], review_on=(today - timedelta(days=2)).isoformat())
        self._patch(f"{I_URL}{done_overdue['id']}/", {"status": "done"},
                    expect=200)
        closed_overdue = self._mk_imp(
            c["id"], review_on=(today - timedelta(days=3)).isoformat())
        self._post(f"{I_URL}{closed_overdue['id']}/close/",
                   {"conclusion": "无效：约束未变化"}, expect=200)

        def ids(params):
            r = self.client.get(I_URL, params)
            self.assertEqual(r.status_code, 200, r.content[:300])
            return [x["id"] for x in r.json()["results"]]

        rows = {x["id"]: x for x in self.client.get(I_URL).json()["results"]}
        self.assertTrue(rows[overdue["id"]]["review_overdue"])
        self.assertTrue(rows[done_overdue["id"]]["review_overdue"])
        self.assertFalse(rows[due_today["id"]]["review_overdue"])
        self.assertFalse(rows[closed_overdue["id"]]["review_overdue"])
        self.assertEqual(ids({"overdue": "1"}),
                         [done_overdue["id"], overdue["id"]])
        self.assertEqual(ids({"status": "done"}), [done_overdue["id"]])

    def test_list_filters_by_constraint_and_does_not_mix_constraints(self):
        """不同约束不能串：?constraint= 只返回该约束下的改善单，summary 同步收窄。"""
        c1 = self._mk_constraint(object_ref="QA-M-F1")
        c2 = self._mk_constraint(object_ref="QA-M-F2")
        a = self._mk_imp(c1["id"], title="属于 C1")
        b = self._mk_imp(c2["id"], title="属于 C2")
        r = self.client.get(I_URL, {"constraint": c1["id"]})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["results"][0]["id"], a["id"])
        self.assertEqual(body["summary"]["total"], 1)
        self.assertEqual(body["summary"]["open"], 1)
        # 非数字 constraint → 400；不存在 → 404
        r = self.client.get(I_URL, {"constraint": "abc"})
        self.assertEqual(r.status_code, 400)
        r = self.client.get(I_URL, {"constraint": 999999})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["code"], "constraint_not_found")

        # summary 按状态计数（不过滤状态时全量）
        self._patch(f"{I_URL}{b['id']}/", {"status": "done"}, expect=200)
        self._post(f"{I_URL}{a['id']}/close/", {"conclusion": "有效"}, expect=200)
        s = self.client.get(I_URL).json()["summary"]
        self.assertEqual(s, {"total": 2, "open": 0, "done": 1, "closed": 1,
                             "overdue": 0})


class ImprovementScopePermissionTests(TocBase):
    def test_workshop_isolation_read_write(self):
        flexo_c = self._mk_constraint(workshop=FLEXO, object_ref="QA-M-F1")
        bag_c = self._mk_constraint(workshop=BAG, object_ref="QA-M-B1")
        f_imp = self._mk_imp(flexo_c["id"])
        b_imp = self._mk_imp(bag_c["id"])

        self.client.force_login(self.bag_user)
        r = self.client.get(I_URL)
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["id"] for x in r.json()["results"]], [b_imp["id"]])
        self.assertEqual(r.json()["summary"]["total"], 1)

        # 别车间详情/更新/关闭 → 404
        self.assertEqual(self.client.get(f"{I_URL}{f_imp['id']}/").status_code, 404)
        self.assertEqual(self._patch(f"{I_URL}{f_imp['id']}/",
                                     {"owner": "越权"}).status_code, 404)
        self.assertEqual(self._post(f"{I_URL}{f_imp['id']}/close/",
                                    {"conclusion": "越权"}).status_code, 404)
        # ?constraint= 别车间约束 → 404 constraint_not_found
        r = self.client.get(I_URL, {"constraint": flexo_c["id"]})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["code"], "constraint_not_found")
        # 显式 ?workshop= 不可见 → 403
        r = self.client.get(I_URL, {"workshop": FLEXO})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "workshop_not_visible")

        # 给别车间约束新建改善单 → 403，不产生数据
        r = self._post(I_URL, self._imp_payload(flexo_c["id"]), expect=403)
        self.assertIn("车间", r.json()["message"])
        # 给本车间约束新建 → 201
        r = self._post(I_URL, self._imp_payload(bag_c["id"]), expect=201)
        self.assertEqual(r.json()["constraint"], bag_c["id"])
        self.assertEqual(TocImprovement.objects.filter(
            constraint=flexo_c["id"]).count(), 1)
        # 原数据未被动过
        f = TocImprovement.objects.get(pk=f_imp["id"])
        self.assertEqual(f.status, TocImprovementStatus.OPEN)
        self.assertEqual(f.owner, "张工")

    def test_readonly_role_can_read_but_not_write(self):
        c = self._mk_constraint()
        imp = self._mk_imp(c["id"])
        self.client.force_login(self.guest)
        r = self.client.get(I_URL)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 1)
        self.assertEqual(self.client.get(f"{I_URL}{imp['id']}/").status_code, 200)
        self._post(I_URL, self._imp_payload(c["id"]), expect=403)
        self._patch(f"{I_URL}{imp['id']}/", {"owner": "只读"}, expect=403)
        self._post(f"{I_URL}{imp['id']}/close/", {"conclusion": "只读"},
                   expect=403)
        obj = TocImprovement.objects.get(pk=imp["id"])
        self.assertEqual(obj.status, TocImprovementStatus.OPEN)
        self.assertEqual(obj.owner, "张工")
        self.assertEqual(TocImprovement.objects.count(), 1)

    def test_no_delete_endpoint(self):
        c = self._mk_constraint()
        imp = self._mk_imp(c["id"])
        r = self.client.delete(f"{I_URL}{imp['id']}/")
        self.assertEqual(r.status_code, 405, r.content[:300])
        self.assertTrue(TocImprovement.objects.filter(pk=imp["id"]).exists())

    def test_anonymous_gets_403(self):
        self.client.logout()
        r = self.client.get(I_URL)
        self.assertIn(r.status_code, (401, 403))


# ============================================================
# M6 约束转移
# ============================================================
class TransferBase(TocBase):
    def _transfer_payload(self, **overrides):
        data = {
            "new_object_type": "workstation",
            "new_object_ref": "制袋-质检包装台",
            "new_constraint_type": "feeding",
            "rationale": "负荷读数：质检包装台待料队列 7 批（人工复核）",
            "review_on": (timezone.localdate() + timedelta(days=10)).isoformat(),
            "close_reason": "被打破：凹印换型压缩后不再是约束",
        }
        data.update(overrides)
        return data

    def _seed_old(self):
        """旧约束（生效+主）+ 4 张改善单：open×2 / done / closed。"""
        old = self._mk_primary(object_ref="QA-M-F1",
                               constraint_type="capacity")
        o1 = self._mk_imp(old["id"], title="open-1")
        o2 = self._mk_imp(old["id"], title="open-2")
        d1 = self._mk_imp(old["id"], title="done-1")
        self._patch(f"{I_URL}{d1['id']}/", {"status": "done"}, expect=200)
        c1 = self._mk_imp(old["id"], title="closed-1")
        self._post(f"{I_URL}{c1['id']}/close/",
                   {"conclusion": "无效：约束未变化"}, expect=200)
        return old, o1, o2, d1, c1


class TransferTests(TransferBase):
    def test_transfer_closes_old_opens_new_sets_primary_and_moves_open(self):
        old, o1, o2, d1, c1 = self._seed_old()
        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload())
        self.assertEqual(r.status_code, 200, r.content[:600])
        body = r.json()
        self.assertEqual(body["moved_improvements"], 2)
        self.assertTrue(body["old_was_primary"])
        self.assertTrue(body["new_is_primary"])
        self.assertEqual(body["demoted_primary_ids"], [])
        self.assertIsNone(body["warning"])

        old_d, new_d = body["old"], body["new"]
        self.assertEqual(old_d["id"], old["id"])
        self.assertEqual(old_d["status"], "closed")
        self.assertEqual(old_d["close_reason"],
                         "被打破：凹印换型压缩后不再是约束")
        self.assertEqual(old_d["closed_by_name"], "qa_m56_su")
        self.assertIsNotNone(old_d["closed_at"])
        self.assertFalse(old_d["is_primary"])

        self.assertEqual(new_d["workshop"], FLEXO, "新档沿用旧档车间")
        self.assertEqual(new_d["object_type"], "workstation")
        self.assertEqual(new_d["object_ref"], "制袋-质检包装台")
        self.assertEqual(new_d["constraint_type"], "feeding")
        self.assertEqual(new_d["status"], "active")
        self.assertTrue(new_d["is_primary"])
        self.assertEqual(new_d["confirmed_by_name"], "qa_m56_su")
        self.assertIsNotNone(new_d["confirmed_at"])
        self.assertEqual(new_d["activated_on"],
                         timezone.localdate().isoformat())
        self.assertEqual(Decimal(new_d["buffer_hours"]), Decimal("12.00"),
                         "缓冲重设：缺省按初值 1.5 班次")
        self.assertEqual(new_d["created_by_name"], "qa_m56_su")
        self.assertNotEqual(new_d["id"], old["id"])

        # DB 状态：旧档仍在、新档唯一主、open 重挂 / done+closed 留旧档
        old_db = TocConstraint.objects.get(pk=old["id"])
        new_db = TocConstraint.objects.get(pk=new_d["id"])
        self.assertEqual(old_db.status, TocConstraintStatus.CLOSED)
        self.assertEqual(new_db.status, TocConstraintStatus.ACTIVE)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1)
        self.assertTrue(new_db.is_primary)
        self.assertEqual(TocImprovement.objects.get(pk=o1["id"]).constraint_id,
                         new_db.id)
        self.assertEqual(TocImprovement.objects.get(pk=o2["id"]).constraint_id,
                         new_db.id)
        self.assertEqual(TocImprovement.objects.get(pk=d1["id"]).constraint_id,
                         old["id"], "done 单留在旧档做历史")
        self.assertEqual(TocImprovement.objects.get(pk=c1["id"]).constraint_id,
                         old["id"], "closed 单留在旧档做历史")
        # 旧档仍可查（档案事件流保留），新档出现在列表
        r = self.client.get(f"{C_URL}{old['id']}/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["close_reason"],
                         "被打破：凹印换型压缩后不再是约束")

    def test_close_reason_required_for_transfer(self):
        old, *_ = self._seed_old()
        for bad in ({}, {"close_reason": ""}, {"close_reason": "   "},
                    {"close_reason": None}):
            payload = self._transfer_payload()
            payload.pop("close_reason", None)
            payload.update(bad)
            r = self._post(f"{C_URL}{old['id']}/transfer/", payload, expect=400)
            self.assertIn("close_reason", r.json()["message"])
        self.assertEqual(TocConstraint.objects.count(), 1)
        self.assertEqual(TocConstraint.objects.get(pk=old["id"]).status,
                         TocConstraintStatus.ACTIVE)
        self.assertTrue(TocConstraint.objects.get(pk=old["id"]).is_primary)
        self.assertEqual(TocImprovement.objects.filter(
            constraint_id=old["id"]).count(), 4)

    def test_each_new_constraint_field_missing_is_400_with_no_side_effects(self):
        old, *_ = self._seed_old()
        for field in ("new_object_type", "new_object_ref",
                      "new_constraint_type", "rationale", "review_on"):
            payload = self._transfer_payload()
            payload.pop(field)
            r = self._post(f"{C_URL}{old['id']}/transfer/", payload, expect=400)
            self.assertIn(field, r.json()["message"],
                          f"{field}: {r.content[:300]}")
        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload(new_constraint_type="bottleneck"),
                       expect=400)
        self.assertIn("new_constraint_type", r.json()["message"])
        obj = TocConstraint.objects.get(pk=old["id"])
        self.assertEqual(obj.status, TocConstraintStatus.ACTIVE)
        self.assertTrue(obj.is_primary)
        self.assertEqual(TocConstraint.objects.count(), 1)

    def test_already_closed_cannot_transfer_again(self):
        old, *_ = self._seed_old()
        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload(), expect=200)
        new_id = r.json()["new"]["id"]
        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload(new_object_ref="另一工位"),
                       expect=400)
        self.assertEqual(r.json()["code"], "constraint_closed")
        self.assertEqual(TocConstraint.objects.count(), 2)
        self.assertTrue(TocConstraint.objects.get(pk=new_id).is_primary)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1)

    def test_same_object_is_rejected_without_side_effects(self):
        old, *_ = self._seed_old()
        r = self._post(f"{C_URL}{old['id']}/transfer/", self._transfer_payload(
            new_object_type=old["object_type"],
            new_object_ref=old["object_ref"],
            new_constraint_type=old["constraint_type"]), expect=400)
        self.assertEqual(r.json()["code"], "same_constraint")
        obj = TocConstraint.objects.get(pk=old["id"])
        self.assertEqual(obj.status, TocConstraintStatus.ACTIVE)
        self.assertTrue(obj.is_primary)
        self.assertEqual(TocConstraint.objects.count(), 1)

    def test_transfer_old_not_primary_demotes_existing_primary(self):
        """旧档不是主、另有主时：新档设主，旧主降级，全表仍只有一条主约束。"""
        old = self._mk_constraint(object_ref="QA-M-F1")       # active 非主
        imp = self._mk_imp(old["id"])
        other = self._mk_primary(object_ref="QA-M-F2")
        self.assertTrue(TocConstraint.objects.get(pk=other["id"]).is_primary)

        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload(), expect=200)
        body = r.json()
        self.assertFalse(body["old_was_primary"])
        self.assertEqual(body["demoted_primary_ids"], [other["id"]])
        self.assertTrue(body["new_is_primary"])
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1)
        self.assertFalse(TocConstraint.objects.get(pk=other["id"]).is_primary)
        self.assertTrue(TocConstraint.objects.get(pk=body["new"]["id"]).is_primary)
        self.assertEqual(TocImprovement.objects.get(pk=imp["id"]).constraint_id,
                         body["new"]["id"])

    def test_draft_target_param_does_not_set_primary(self):
        old, o1, *_ = self._seed_old()
        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload(status="draft"), expect=200)
        body = r.json()
        self.assertEqual(body["new"]["status"], "draft")
        self.assertFalse(body["new"]["is_primary"])
        self.assertFalse(body["new_is_primary"])
        self.assertIsNone(body["new"]["confirmed_at"])
        self.assertIn("草稿", body["warning"])
        self.assertEqual(body["moved_improvements"], 2)
        # 旧主随旧档关闭清掉；新档仍是草稿，summary 如实显示无主、不自动提拔
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 0)
        summary = self.client.get(C_URL).json()["summary"]
        self.assertFalse(summary["primary_present"])
        self.assertIsNone(summary["primary"])
        self.assertEqual(summary["active_count"], 0)
        self.assertFalse(summary["pending_primary"])
        self.assertEqual(TocImprovement.objects.get(pk=o1["id"]).constraint_id,
                         body["new"]["id"])

    def test_buffer_hours_reset_and_floor(self):
        old, *_ = self._seed_old()
        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload(buffer_hours="16"),
                       expect=200)
        self.assertEqual(Decimal(r.json()["new"]["buffer_hours"]),
                         Decimal("16.00"))
        # 低于 1 个班次 → 400，旧档无副作用
        old2, *_ = self._seed_old()
        r = self._post(f"{C_URL}{old2['id']}/transfer/",
                       self._transfer_payload(buffer_hours="7.99"), expect=400)
        self.assertIn("buffer_hours", r.json()["message"])
        self.assertIn("1 个班次", r.json()["message"])
        obj = TocConstraint.objects.get(pk=old2["id"])
        self.assertEqual(obj.status, TocConstraintStatus.ACTIVE)
        self.assertTrue(obj.is_primary)

    def test_transfer_rolls_back_entirely_when_database_fails(self):
        """事务原子性：中途异常（如撞唯一索引）→ 旧档不关、新档不建、改善单不动。"""
        old, o1, *_ = self._seed_old()
        with mock.patch.object(toc_constraint_api, "TocImprovement") as mocked:
            mocked.objects.filter.return_value.update.side_effect = \
                IntegrityError("boom")
            r = self._post(f"{C_URL}{old['id']}/transfer/",
                           self._transfer_payload(), expect=409)
        self.assertEqual(r.json()["code"], "primary_conflict")
        old_db = TocConstraint.objects.get(pk=old["id"])
        self.assertEqual(old_db.status, TocConstraintStatus.ACTIVE)
        self.assertTrue(old_db.is_primary)
        self.assertEqual(old_db.close_reason, "")
        self.assertIsNone(old_db.closed_at)
        self.assertEqual(TocConstraint.objects.count(), 1, "新档必须随事务回滚")
        self.assertEqual(TocImprovement.objects.get(pk=o1["id"]).constraint_id,
                         old["id"])


class TransferPermissionTests(TransferBase):
    def test_only_management_can_transfer(self):
        old, o1, *_ = self._seed_old()
        for user in (self.flexo_user, self.bag_user):
            self.client.force_login(user)
            r = self._post(f"{C_URL}{old['id']}/transfer/",
                           self._transfer_payload())
            self.assertEqual(r.status_code, 403, r.content[:300])
            body = r.json()
            self.assertEqual(body["code"], "transfer_forbidden")
            self.assertIn("管理层", body["message"])
            self.assertIsNone(body["data"])
        old_db = TocConstraint.objects.get(pk=old["id"])
        self.assertEqual(old_db.status, TocConstraintStatus.ACTIVE)
        self.assertTrue(old_db.is_primary)
        self.assertEqual(TocConstraint.objects.count(), 1)
        self.assertEqual(TocImprovement.objects.get(pk=o1["id"]).constraint_id,
                         old["id"])

        # 只读访客（即使不限车间）也被写权限拦截
        self.client.force_login(self.guest)
        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload())
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(TocConstraint.objects.count(), 1)

        # 非超管的管理层角色（不限车间，生产主管）可以转移
        manager = make_user("qa_m56_manager", role="生产主管")
        self.client.force_login(manager)
        r = self._post(f"{C_URL}{old['id']}/transfer/",
                       self._transfer_payload(), expect=200)
        self.assertEqual(r.json()["new"]["confirmed_by_name"], "qa_m56_manager")
        self.assertTrue(r.json()["new"]["is_primary"])

    def test_transfer_missing_old_is_404_after_permission(self):
        self._post(f"{C_URL}999999/transfer/", self._transfer_payload(),
                   expect=404)


class TransferHintTests(TransferBase):
    def test_hint_is_honest_empty_state_and_never_invents_candidates(self):
        old, *_ = self._seed_old()   # 即使已有约束档案与改善单
        r = self.client.get(f"{C_URL}transfer-hint/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertIs(body["available"], False)
        self.assertEqual(body["candidates"], [])
        self.assertEqual(body["required_days"], 3)
        self.assertIn("P2", body["reason"])
        self.assertIn("不编造", body["reason"])
        self.assertIn("不自动生效", body["note"])
        self.assertIn("transfer", body["rule"])
        # 只读接口：只读角色可读，不能借它触发任何转移
        self.client.force_login(self.guest)
        r = self.client.get(f"{C_URL}transfer-hint/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["candidates"], [])
        self.assertEqual(TocConstraint.objects.get(pk=old["id"]).status,
                         TocConstraintStatus.ACTIVE)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1)
        # 该路径不被当作 {pk} 详情（确实命中 transfer-hint，不是 404 pk）
        self.assertNotIn("id", body)

    def test_hint_anonymous_blocked(self):
        self.client.logout()
        r = self.client.get(f"{C_URL}transfer-hint/")
        self.assertIn(r.status_code, (401, 403))
