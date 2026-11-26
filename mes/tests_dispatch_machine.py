"""派工单「已派工必须有设备」的回归测试（2026-10-22 口径变更）。

## 这条约束为什么值得单独一个测试文件
用户报的 BUG：派工单 WO-20261021-0001-01 没有指定机台，状态却是「已派工」。
业务口径是 **生产工单按工序分配到设备才能成功生成派工单**。
根因是两处代码口径打架：
  · `DispatchList.machine` 允许 NULL；
  · 批量建单**无条件**写 `status=ASSIGNED`。
两个都"按自己的说法没错"，合起来就产生了非法行，而且谁都不报错。

所以这里的测试**必须覆盖三层**，少一层就还留着后门：
  ① 数据库约束（IntegrityError）—— 拦住所有写入口，包括 .update() / 导入脚本；
  ② 模型守卫（IllegalTransition）—— 给用户一句人话，而不是 IntegrityError；
  ③ 批量建单的状态推导（有设备 → assigned，没设备 → pending）—— 从源头不产生非法行。
④ 修正命令（dry-run / apply / 幂等）—— 存量数据能被动清理，且不猜机台。
"""

from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from common.tests import FLEXO, WorldMixin, make_work_order
from mes.models import DispatchList, DispatchStatus, IllegalTransition

# ⚠ 这份状态清单在测试里**独立写一份**，故意不 import 命令里的
# `VIOLATING_STATUSES`：用同一个常量等于"自己验自己"，某天有人从常量里
# 悄悄删掉 'done'，测试照样绿，而库里会留下一批"已完工却没机台"的行。
VIOLATING = ["assigned", "running", "paused", "done"]


def violations():
    """当前库里「状态已越过 pending 但机台为空」的行。"""
    return DispatchList.objects.filter(machine__isnull=True, status__in=VIOLATING)


class DispatchMachineRequiredTests(WorldMixin, TestCase):
    def setUp(self):
        from mdm.models import Machine

        # with_dispatch=False：夹具**不**自动补那张"表示车间归属"的派工单，
        # 否则它会参与下面每一次 count / 断言。
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  with_dispatch=False)
        self.machine = Machine.objects.create(
            code="QA-DM-M1", name="柔印 1 号机", workshop=FLEXO)

    # ---------- 工具 ----------
    def _mk(self, no, *, machine=None, status=DispatchStatus.PENDING,
            qty="10"):
        """直接建派工单（绕开 HTTP）。

        默认状态是 pending —— 这是"没有机台"唯一合法的落点，
        所以默认参数能同时建"合法的无机台单"。
        """
        return DispatchList.objects.create(
            dispatch_no=no, work_order=self.wo, workshop=FLEXO,
            machine=machine, plan_qty=Decimal(qty), status=status)

    # ============================================================
    # ① 数据库约束：已派工及之后 + 无机台 → IntegrityError
    # ============================================================
    def test_assigned_without_machine_rejected_by_database(self):
        """无机台 + assigned 必须被**数据库**拒绝。

        为什么断言 IntegrityError 而不是 full_clean 的 ValidationError：
        本项目 `save()` 不调 `clean()`，`bulk_create` 连 save() 都不走，
        所以校验只有落在数据库上才拦得住所有写入口。
        """
        with self.assertRaises(IntegrityError) as cm:
            # atomic 必须包在 assertRaises **里面**：
            # 在 TestCase 的事务里抛 IntegrityError 会让连接处于"事务已中止"
            # 状态，后面的断言全部报 TransactionManagementError。
            # 包一层 savepoint，异常时回滚它，测试继续跑。
            with transaction.atomic():
                self._mk("QA-DM-BAD-ASSIGNED", machine=None,
                         status=DispatchStatus.ASSIGNED)
        # 顺手钉住"是哪条约束拦的"：库里约束有好几条，
        # 只断言"抛了 IntegrityError"没法区分是不是撞了唯一键。
        self.assertIn("dispatch_machine_required_after_assigned",
                      str(cm.exception))
        self.assertEqual(
            DispatchList.objects.filter(dispatch_no="QA-DM-BAD-ASSIGNED").count(),
            0, "被拒的行不该留下半条记录")

    def test_running_paused_done_without_machine_also_rejected(self):
        """运行中 / 暂停 / 已完工 同样不能无机台（约束是"已派工**及之后**"）。

        漏掉这三个的话，"无机台的单先落 pending，再点开工就绕过约束" ——
        那等于只堵了前门。
        """
        for st in (DispatchStatus.RUNNING, DispatchStatus.PAUSED,
                   DispatchStatus.DONE):
            with self.subTest(status=st.value):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        self._mk(f"QA-DM-BAD-{st.value}", machine=None,
                                 status=st)

    def test_update_cannot_bypass_constraint(self):
        """`.update()` 也必须被拦住 —— 这条正是"只加 clean() 不够"的证明。

        `.update()` 不发 post_save 信号、不调 save()、不調 clean()，
        是数据修复脚本最爱用的写法。约束在数据库上，它才拦得住。
        """
        d = self._mk("QA-DM-UPD", machine=None, status=DispatchStatus.PENDING)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DispatchList.objects.filter(pk=d.pk).update(
                    status=DispatchStatus.ASSIGNED)
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.PENDING)

    # ============================================================
    # ② 合法组合：不能只顾加约束把正常路径堵了
    # ============================================================
    def test_pending_without_machine_allowed(self):
        """无机台 + pending 必须通过 —— 这就是"还没落实到机台"的正常落点。"""
        d = self._mk("QA-DM-OK-PENDING", machine=None,
                     status=DispatchStatus.PENDING)
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.PENDING)
        self.assertIsNone(d.machine_id)

    def test_assigned_with_machine_allowed(self):
        """有机台 + assigned 必须通过（正常业务路径）。"""
        d = self._mk("QA-DM-OK-ASSIGNED", machine=self.machine,
                     status=DispatchStatus.ASSIGNED)
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.ASSIGNED)
        self.assertEqual(d.machine_id, self.machine.pk)

    def test_assign_model_guard_gives_human_message(self):
        """模型层守卫：`assign()` 无机台要抛**业务异常**，不是 IntegrityError。

        数据库约束是最后一道防线，但用户不该看到它 —— 报错文案要指向
        "下一步该做什么"（选机台 / 停在待派工）。
        """
        d = self._mk("QA-DM-ASSIGN-GUARD", machine=None,
                     status=DispatchStatus.PENDING)
        with self.assertRaises(IllegalTransition) as cm:
            d.assign()
        msg = str(cm.exception)
        self.assertIn("没有指定机台", msg)
        self.assertIn("待派工", msg)
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.PENDING, "被拒之后状态不该变")

    def test_assign_with_machine_still_works(self):
        """正方向：有机台时 assign() 照常工作（别把正常路径一起堵了）。"""
        d = self._mk("QA-DM-ASSIGN-OK", machine=self.machine,
                     status=DispatchStatus.PENDING)
        d.assign()
        d.save()
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.ASSIGNED)

    # ============================================================
    # ③ 批量建单：状态随设备而定
    # ============================================================
    def test_bulk_create_status_follows_machine(self):
        """批量建单：有 machine_id → assigned；没有 → pending。

        ⚠ 断言的是**两个状态**，不是只数条数。原来的 BUG 就是
        "两条都建出来了、条数对、状态全错"，只数条数的测试照样绿。
        """
        rows = DispatchList.dispatch_from_work_order(
            self.wo,
            [{"workshop": FLEXO, "plan_qty": "10",
              "machine_id": self.machine.pk},
             {"workshop": FLEXO, "plan_qty": "10"}],   # 没给 machine_id
            actor="")
        self.assertEqual(len(rows), 2)

        with_machine, without_machine = rows
        self.assertEqual(with_machine.status, DispatchStatus.ASSIGNED,
                         "有设备的单应直接落「已派工」")
        self.assertEqual(with_machine.machine_id, self.machine.pk)

        self.assertEqual(without_machine.status, DispatchStatus.PENDING,
                         "没设备的单不许落「已派工」，必须留「待派工」")
        self.assertIsNone(without_machine.machine_id)

        # 落库后再从数据库确认一遍（bulk_create 返回的对象是内存里的，
        # 而"库里到底是什么"才是用户看到的东西）
        db_status = dict(DispatchList.objects.filter(
            pk__in=[r.pk for r in rows]).values_list("id", "status"))
        self.assertEqual(db_status[with_machine.pk], DispatchStatus.ASSIGNED)
        self.assertEqual(db_status[without_machine.pk], DispatchStatus.PENDING)

    def test_bulk_create_never_leaves_violation(self):
        """批量建单之后，违规行必须是 0（从源头不产生非法数据的直接断言）。"""
        DispatchList.dispatch_from_work_order(
            self.wo,
            [{"workshop": FLEXO, "plan_qty": "10"},
             {"workshop": FLEXO, "plan_qty": "10",
              "machine_id": self.machine.pk}],
            actor="")
        self.assertEqual(violations().count(), 0)


class DispatchMachineClearViaPatchTests(WorldMixin, TestCase):
    """把已派工单的机台**清空**：必须是 400 + 中文，不是 500。

    `machine` 在序列化器白名单里（改机台是正当操作），所以
    `PATCH {"machine": null}` 打得穿到数据库。没有序列化器这一层的话，
    用户看到的是"系统错误 500"，而真实原因是"已派工不能没有机台"。
    约束负责不允许发生，序列化器负责说清楚为什么。
    """

    def setUp(self):
        from django.contrib.auth.models import Group, User

        from common.models import UserWorkshop
        from dashboard.roles import sync_roles
        from mdm.models import Machine

        sync_roles()
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  with_dispatch=False)
        self.machine = Machine.objects.create(
            code="QA-DM-PATCH-M1", name="柔印 1 号机", workshop=FLEXO)
        user = User.objects.create_user("qa_dm_patch", password="x",
                                        is_staff=True)
        # 派工单走 scoped(workshop)：没有本车间授权会 404（看不到这张单）
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        user.groups.add(Group.objects.get(name="车间主任"))
        self.client.force_login(user)

    def _patch(self, d, machine):
        return self.client.patch(f"/api/v1/mes/dispatches/{d.pk}/",
                                 {"machine": machine},
                                 content_type="application/json")

    def test_clearing_machine_on_assigned_returns_400(self):
        d = DispatchList.objects.create(
            dispatch_no="QA-DM-PATCH-1", work_order=self.wo, workshop=FLEXO,
            machine=self.machine, plan_qty=Decimal("10"),
            status=DispatchStatus.ASSIGNED)

        r = self._patch(d, None)
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("不能清空机台", str(r.json()))
        d.refresh_from_db()
        self.assertEqual(d.machine_id, self.machine.pk, "被拒之后机台不该被清空")
        self.assertEqual(d.status, DispatchStatus.ASSIGNED)

    def test_clearing_machine_on_pending_is_allowed(self):
        """反向：待派工单本来就没有机台，清空它是无意义但也无害的操作，不许误拦。"""
        d = DispatchList.objects.create(
            dispatch_no="QA-DM-PATCH-2", work_order=self.wo, workshop=FLEXO,
            machine=None, plan_qty=Decimal("10"),
            status=DispatchStatus.PENDING)
        r = self._patch(d, None)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIsNone(r.json()["machine"])


class DispatchAssignActionTests(WorldMixin, TestCase):
    """`POST /dispatches/{id}/assign/`：把「待派工」推到「已派工」的唯一入口。

    没有它，新口径下的 pending 单就是死路：改单能填机台，但没有接口推状态，
    「开工」又只认 assigned —— 业务把活派到设备之后这张单再也走不动。
    """

    def setUp(self):
        from django.contrib.auth.models import Group, User

        from common.models import UserWorkshop
        from dashboard.roles import sync_roles
        from mdm.models import Machine

        sync_roles()
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  with_dispatch=False)
        self.machine = Machine.objects.create(
            code="QA-DM-ASG-M1", name="柔印 1 号机", workshop=FLEXO)
        user = User.objects.create_user("qa_dm_asg", password="x", is_staff=True)
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        user.groups.add(Group.objects.get(name="车间主任"))
        self.client.force_login(user)

    def _mk(self, no, machine=None):
        return DispatchList.objects.create(
            dispatch_no=no, work_order=self.wo, workshop=FLEXO,
            machine=machine, plan_qty=Decimal("10"),
            status=DispatchStatus.PENDING)

    def test_assign_pending_with_machine(self):
        """待派工 + 有机台 → 200，状态变已派工，接着能开工。"""
        d = self._mk("QA-DM-ASG-1", machine=self.machine)
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/assign/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["status"], "assigned")
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.ASSIGNED)
        # 派工之后整条链路是通的（这正是加这个端点的目的）
        d.claim("张三")
        self.assertEqual(d.status, DispatchStatus.RUNNING)

    def test_assign_without_machine_returns_400(self):
        """待派工 + 无机台 → 400 + 中文（不是 500 IntegrityError）。"""
        d = self._mk("QA-DM-ASG-2", machine=None)
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/assign/")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("没有指定机台", r.json()["detail"])
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.PENDING)


class FixDispatchWithoutMachineCommandTests(WorldMixin, TestCase):
    """修正命令：把「已派工及之后 + 无机台」退回「待派工」，且**不猜机台**。"""

    def setUp(self):
        from mdm.models import Machine

        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  with_dispatch=False)
        self.machine = Machine.objects.create(
            code="QA-DM-CMD-M1", name="柔印 1 号机", workshop=FLEXO)

    # ---------- 工具 ----------
    def _make_legacy_violation(self, no="QA-DM-LEGACY", status="assigned"):
        """造一条"约束本该拦住"的历史行（模拟约束上线前就在库里的脏数据）。

        为什么必须绕过约束：约束建成之后，任何写入口（create / bulk_create /
        .update()）都写不进"已派工 + 无机台"，而这条命令的测试恰恰需要这种行。
        做法是 SQLite 的 `PRAGMA ignore_check_constraints`（连接级开关，
        不动表结构）；另一种办法是 remove_constraint 重建整张表，代价大得多，
        而且会把测试变成"自己在改 schema"。
        """
        with connection.cursor() as cur:
            cur.execute("PRAGMA ignore_check_constraints = ON")
        try:
            return DispatchList.objects.create(
                dispatch_no=no, work_order=self.wo, workshop=FLEXO,
                machine=None, plan_qty=Decimal("498.75"), status=status)
        finally:
            with connection.cursor() as cur:
                cur.execute("PRAGMA ignore_check_constraints = OFF")

    def _run(self, *args):
        out = StringIO()
        call_command("fix_dispatch_without_machine", *args, stdout=out)
        return out.getvalue()

    # ============================================================
    # ⑤ 修正命令：dry-run 不写 / apply 才写 / 再跑幂等
    # ============================================================
    def test_dry_run_does_not_write(self):
        """`--dry-run`：打印 id / 单号 / 原状态 → 新状态，但**库一个字不动**。"""
        d = self._make_legacy_violation()
        out = self._run("--dry-run")

        self.assertIn(f"id={d.pk}", out)
        self.assertIn(d.dispatch_no, out)
        # 原状态 → 新状态都要出现（中文，不是 assigned/pending 这种码）
        self.assertIn("已派工", out)
        self.assertIn("待派工", out)
        self.assertIn("影响 1 条", out)

        d.refresh_from_db()
        self.assertEqual(d.status, "assigned", "dry-run 不许写库")
        self.assertEqual(violations().count(), 1)

    def test_default_is_dry_run(self):
        """不给参数 = dry-run。数据修复命令不能"手滑回车就改一批单据"。"""
        d = self._make_legacy_violation()
        out = self._run()
        self.assertIn("DRY-RUN", out)
        d.refresh_from_db()
        self.assertEqual(d.status, "assigned")

    def test_apply_sends_back_to_pending_and_keeps_facts(self):
        """`--apply`：退回 pending，但**机台仍然为空、计划量不变、行不删**。

        这就是"代码不许猜机台"的可执行表达：
        修的是**状态**（它已经不成立了），不是**事实**（机台还没有，等人工给）。
        """
        d = self._make_legacy_violation()
        out = self._run("--apply")
        self.assertIn("影响 1 条", out)

        d.refresh_from_db()
        self.assertEqual(d.status, "pending")
        self.assertIsNone(d.machine_id, "不许替业务猜一台机台")
        self.assertEqual(d.plan_qty, Decimal("498.75"), "计划量是事实，不许改")
        self.assertEqual(violations().count(), 0)
        # 复查行必须真出现（不是"跑完就结束"）：apply 之后要能证明 0
        self.assertIn("= 0", out)

    def test_apply_is_idempotent(self):
        """再跑一次 `--apply`：影响 0 条，且不报错。"""
        d = self._make_legacy_violation()
        self._run("--apply")
        out = self._run("--apply")
        self.assertIn("影响 0 条", out)
        d.refresh_from_db()
        self.assertEqual(d.status, "pending", "第二次跑不许把它改成别的")

    def test_apply_covers_all_violating_statuses(self):
        """running / paused / done 的违规行也要退回 pending（不只是 assigned）。"""
        ids = [self._make_legacy_violation(f"QA-DM-LEG-{st}", st).pk
               for st in ("running", "paused", "done")]
        out = self._run("--apply")
        self.assertIn("影响 3 条", out)
        self.assertEqual(
            DispatchList.objects.filter(pk__in=ids).exclude(status="pending").count(),
            0)
        self.assertEqual(violations().count(), 0)

    def test_no_violation_says_zero(self):
        """没有违规行时也要有明确输出（"影响 0 条"），而不是静默退出。"""
        out = self._run("--apply")
        self.assertIn("影响 0 条", out)

    def test_dry_run_and_apply_conflict(self):
        """两个参数一起给 → 报错，不许"猜用户想哪个"。"""
        with self.assertRaises(CommandError):
            self._run("--dry-run", "--apply")
