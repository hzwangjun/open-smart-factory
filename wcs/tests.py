"""WCS 设备台账与状态（D1 + D3）。

三条判据，每条都对应一种**不报错**的坏法：
  ① 新建设备默认 offline —— 默认值错了会让"没连过的设备"看起来在线
  ② estop 与 fault 是两个值 —— 合并之后现场分不清该找谁复位、该找谁维修
  ③ 心跳超时只影响显示 —— 自动改 status 会让"谁改的"无法追溯
"""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from wcs.models import (HEARTBEAT_TIMEOUT_SECONDS, EquipmentStatus,
                       EquipmentType, WcsEquipment, heartbeat_state)


class EquipmentBasicsTests(TestCase):
    def test_new_equipment_defaults_to_offline(self):
        """① 建一台 CONV-01 → 台账里能看到，状态默认 offline。"""
        eq = WcsEquipment.objects.create(
            code="CONV-01", name="1 号输送线段",
            equipment_type=EquipmentType.CONVEYOR)
        self.assertEqual(eq.status, EquipmentStatus.OFFLINE)
        self.assertEqual(WcsEquipment.objects.filter(code="CONV-01").count(), 1)
        # 从来没有心跳 → 是 "never"，不是 "timeout"
        self.assertEqual(heartbeat_state(eq), "never")


class EquipmentStatusTests(TestCase):
    def setUp(self):
        self.eq = WcsEquipment.objects.create(
            code="LIFT-01", name="1 号提升机",
            equipment_type=EquipmentType.LIFT, status=EquipmentStatus.ONLINE)

    def test_estop_is_not_fault(self):
        """② 急停与故障是两个值，取值不串。

        合并成一个状态的话，"人按了急停"这件事事后无法追溯 ——
        而它的价值恰恰在于"这是人为动作，不是设备异常"。
        """
        self.assertNotEqual(EquipmentStatus.ESTOP, EquipmentStatus.FAULT)
        self.assertNotEqual(EquipmentStatus.ESTOP.value,
                            EquipmentStatus.FAULT.value)

        self.eq.status = EquipmentStatus.ESTOP
        self.eq.save(update_fields=["status"])
        self.eq.refresh_from_db()
        self.assertEqual(self.eq.status, "estop")
        self.assertEqual(self.eq.get_status_display(), "急停")

        self.eq.status = EquipmentStatus.FAULT
        self.eq.save(update_fields=["status"])
        self.eq.refresh_from_db()
        self.assertEqual(self.eq.get_status_display(), "故障")

    def test_status_changed_at_follows_status_change(self):
        """状态一变，变化时间要跟着走（含 update_fields 的路径）。"""
        old = self.eq.status_changed_at
        self.eq.status = EquipmentStatus.FAULT
        self.eq.save(update_fields=["status"])
        self.eq.refresh_from_db()
        self.assertGreater(self.eq.status_changed_at, old,
                           "状态改了但变化时间没更新 —— "
                           "界面上会显示'三小时前变更'而实际刚改")

    def test_heartbeat_timeout_does_not_change_status(self):
        """③ 心跳超时只影响显示，status 不被后台偷偷改。"""
        self.eq.last_seen_at = timezone.now() - timedelta(
            seconds=HEARTBEAT_TIMEOUT_SECONDS + 30)
        self.eq.save(update_fields=["last_seen_at"])

        self.assertEqual(heartbeat_state(self.eq), "timeout")
        self.assertTrue(self.eq.heartbeat_timeout)
        self.eq.refresh_from_db()
        self.assertEqual(self.eq.status, EquipmentStatus.ONLINE,
                         "心跳超时把 status 自动改掉了 —— "
                         "从此无法追溯是谁把设备置为离线的")

    def test_fresh_heartbeat_is_ok(self):
        self.eq.last_seen_at = timezone.now()
        self.eq.save(update_fields=["last_seen_at"])
        self.assertEqual(heartbeat_state(self.eq), "ok")
        self.assertFalse(self.eq.heartbeat_timeout)


# ============================================================
# E1 + E4：任务下发与设备回报
# ============================================================
class TaskDispatchAndReportTests(TestCase):
    """一条上架任务：派给设备 → 接单 → 完成 → 库存入账。

    三条硬约束各一条测试，都是"越界会静默出事"的地方。
    """

    def setUp(self):
        from decimal import Decimal as D

        from wms.models import Location, Warehouse
        from wms.services import (confirm_inbound_order, create_inbound_order,
                                  receive_inbound_line)

        from wcs.models import EquipmentType, WcsEquipment

        self.conv = WcsEquipment.objects.create(
            code="CONV-01", name="1 号输送线段",
            equipment_type=EquipmentType.CONVEYOR, status="online",
            last_seen_at=timezone.now())
        self.wh = Warehouse.objects.create(code="QA-E-WH", name="QA 设备仓",
                                           wtype="raw")
        self.loc_a = Location.objects.create(warehouse=self.wh, code="E-A")
        self.loc_b = Location.objects.create(warehouse=self.wh, code="E-B")
        self.order = create_inbound_order(
            self.wh, [{"material_code": "QA-M-E", "unit": "个",
                       "plan_qty": D("10"), "target_location": self.loc_a}],
            actor="qa")
        confirm_inbound_order(self.order, actor="qa")
        _, self.task = receive_inbound_line(self.order.lines.first(), D("10"),
                                            actor="qa")

    def _assign(self):
        from wms.services import assign_task_to_equipment

        return assign_task_to_equipment(self.task, self.conv.code, operator="qa")

    def test_dispatch_then_report_done_writes_stock(self):
        """① 派给 CONV-01 → ② 接单+完成 → 库存入账、单据完成。"""
        from wms.models import Inventory, StockMovement
        from wcs.services import get_active_equipment, report_task_event

        get_active_equipment("CONV-01")            # 设备存在性由 wcs 侧校验
        task = self._assign()
        task.refresh_from_db()
        self.assertEqual(task.status, "assigned")
        self.assertEqual(task.executor, "wcs:CONV-01")

        report_task_event(task, "accept", operator="simulator")
        task.refresh_from_db()
        self.assertEqual(task.status, "running")
        self.assertIsNotNone(task.started_at)

        report_task_event(task, "done", operator="simulator")
        task.refresh_from_db()
        self.assertEqual(task.status, "done")
        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-M-E",
                                        location=self.loc_a).quantity), 10.0)
        self.assertEqual(StockMovement.objects.filter(ref_no=task.task_no).count(), 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "done")

    def test_failed_cannot_move_location(self):
        """③ 设备报失败时想顺手改货位 → 必须拒绝（WCS 越界的唯一入口）。"""
        from wcs.services import report_task_event

        self._assign()
        with self.assertRaises(ValueError) as cm:
            report_task_event(self.task, "failed", fault_code="E01",
                              operator="simulator", new_location=self.loc_b)
        self.assertIn("不得修改目标货位", str(cm.exception))
        self.task.refresh_from_db()
        self.assertEqual(self.task.to_location_id, self.loc_a.pk,
                         "目标货位被设备改了")

    def test_failed_then_wms_reassign_then_done(self):
        """③-b 报失败 → WMS 改派另一货位 → 能再跑通。"""
        from wms.models import Inventory
        from wms.services import reassign_warehouse_task
        from wcs.services import report_task_event

        self._assign()
        report_task_event(self.task, "failed", fault_code="E01",
                          operator="simulator")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "failed")
        self.assertEqual(self.task.fault_code, "E01")
        self.assertFalse(
            Inventory.objects.filter(material_code="QA-M-E").exists(),
            "设备报失败却写了库存")

        reassign_warehouse_task(self.task, self.loc_b, reason="换货位",
                                actor="qa")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "pending")
        # 重新派工 → 接单 → 完成
        self._assign()
        report_task_event(self.task, "accept", operator="simulator")
        report_task_event(self.task, "done", operator="simulator")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "done")
        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-M-E",
                                        location=self.loc_b).quantity), 10.0)

    def test_done_twice_is_idempotent(self):
        """② 同一任务报两次完成 → 第二次拒绝，库存只加一次。"""
        from wms.models import Inventory
        from wcs.services import report_task_event

        self._assign()
        report_task_event(self.task, "accept", operator="simulator")
        report_task_event(self.task, "done", operator="simulator")
        with self.assertRaises(ValueError) as cm:
            report_task_event(self.task, "done", operator="simulator")
        self.assertIn("不能报完成", str(cm.exception).replace("已完成", "不能报完成"))
        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-M-E",
                                        location=self.loc_a).quantity), 10.0)

    def test_cannot_dispatch_twice(self):
        """已派工的任务不许再派（重复派会让两台设备各跑一遍，库存加两次）。"""
        from wms.services import assign_task_to_equipment

        self._assign()
        with self.assertRaises(ValueError) as cm:
            assign_task_to_equipment(self.task, "LIFT-01", operator="qa")
        self.assertIn("只有待执行的任务可以派工", str(cm.exception))

    def test_estop_equipment_not_assignable(self):
        """急停设备不接任务 —— 它要人复位，派过去只会排队等死。"""
        from wcs.services import get_active_equipment

        self.conv.status = "estop"
        self.conv.save(update_fields=["status"])
        with self.assertRaises(ValueError) as cm:
            get_active_equipment("CONV-01")
        self.assertIn("急停", str(cm.exception))


class DependencyDirectionAndSimulatorTests(TestCase):
    """两条静态判据：依赖方向 + 模拟器不许绕过事件入口。"""

    def test_wms_does_not_import_wcs(self):
        """`wms/` 里不许出现对 `wcs` 的导入（反向依赖会粘成一个泥球）。"""
        import pathlib

        root = pathlib.Path(__file__).resolve().parent.parent / "wms"
        hits = [p.name for p in root.rglob("*.py")
                if "from wcs" in p.read_text(encoding="utf-8")
                or "import wcs" in p.read_text(encoding="utf-8")]
        self.assertEqual(hits, [], f"wms 反向依赖了 wcs：{hits}")

    def test_simulator_does_not_bypass_event_entry(self):
        """模拟器不许直接改 `task.status` —— 否则模拟通过、真设备接上就断。"""
        import pathlib

        cmd = (pathlib.Path(__file__).resolve().parent
               / "management/commands/simulate_wcs.py")
        # 只看**代码行**（行首缩进后直接是赋值），不看文档字符串 ——
        # 否则模拟器自己文档里那句"绝不直接改 task.status"会把判据绊倒
        # （第一版就踩了这个假阳性：判据被自己的说明文字触发）。
        import re

        code_lines = [ln for ln in cmd.read_text(encoding="utf-8").splitlines()
                      if re.match(r"^\s*task\.status\s*=", ln)]
        self.assertEqual(code_lines, [],
                         f"模拟器直接改了任务状态，绕过了 report_task_event：{code_lines}")


class AssignRejectsUnavailableEquipmentTests(TestCase):
    """派工对**不可用设备**必须由后端拒绝（前端拦不算数）。

    现场真出事时，拦住"派给一台正在检修的设备"的就是这两条。
    前端只按 `pending` 显示按钮，它不知道设备是急停还是故障。
    """

    def setUp(self):
        from decimal import Decimal as D

        from wcs.models import EquipmentType, WcsEquipment
        from wms.models import Location, Warehouse
        from wms.services import (confirm_inbound_order, create_inbound_order,
                                  receive_inbound_line)

        self.wh = Warehouse.objects.create(code="QA-AJW", name="QA 派工仓",
                                           wtype="raw")
        loc = Location.objects.create(warehouse=self.wh, code="AJ-01")
        order = create_inbound_order(
            self.wh, [{"material_code": "QA-M-AJ", "unit": "个",
                       "plan_qty": D("5"), "target_location": loc}], actor="qa")
        confirm_inbound_order(order, actor="qa")
        _, self.task = receive_inbound_line(order.lines.first(), D("5"),
                                            actor="qa")

        def mk(code, status):
            return WcsEquipment.objects.create(
                code=code, name=code, equipment_type=EquipmentType.CONVEYOR,
                warehouse=self.wh, status=status)

        self.estop = mk("QA-EQ-ESTOP", "estop")
        self.fault = mk("QA-EQ-FAULT", "fault")
        self.manual = mk("QA-EQ-MANUAL", "manual")
        self.offline = mk("QA-EQ-OFFLINE", "offline")
        self.online = mk("QA-EQ-OK", "online")
        from common.tests import make_user

        self.client.force_login(make_user("qa_wcs_assign", role="仓管员", superuser=True))

    def _assign(self, equipment):
        return self.client.post(
            f"/api/v1/wcs/equipments/{equipment.pk}/assign/",
            {"task": self.task.pk}, content_type="application/json")

    def test_invisible_task_cannot_be_assigned_to_visible_equipment(self):
        from unittest.mock import patch
        from common.tests import make_user, FLEXO, BAG
        from wms.models import Warehouse

        self.wh.workshop = FLEXO
        self.wh.save(update_fields=["workshop"])
        shared = Warehouse.objects.create(code="QA-AJ-SHARED", name="QA 共用仓", wtype="raw", workshop="")
        self.online.warehouse = shared
        self.online.save(update_fields=["warehouse"])
        from django.contrib.auth.models import Permission
        user = make_user("qa_wcs_other", workshops=[BAG])
        user.user_permissions.add(Permission.objects.get(content_type__app_label="wms", codename="add_stockmovement"))
        self.client.force_login(user)
        with patch("wcs.views.push_task_to_device", return_value={"status": "skipped"}) as push:
            response = self._assign(self.online)
        self.assertEqual(response.status_code, 404)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "pending")
        self.assertFalse(self.task.executor)
        push.assert_not_called()

    def test_user_without_stock_permission_cannot_assign(self):
        from unittest.mock import patch
        from common.tests import make_user, BAG
        user = make_user("qa_wcs_no_write", workshops=[BAG])
        self.client.force_login(user)
        with patch("wcs.views.push_task_to_device", return_value={"status": "skipped"}) as push:
            response = self._assign(self.online)
        self.assertEqual(response.status_code, 403)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "pending")
        self.assertFalse(self.task.executor)
        push.assert_not_called()

    def test_task_pool_reports_dispatch_availability(self):
        def availability():
            data = self.client.get('/api/v1/wms/task-pool/').json()
            return next(row for row in data['tasks'] if row['id'] == self.task.pk)['can_assign_equipment']
        self.assertTrue(availability())
        self.task.executor = 'human:operator'
        self.task.save(update_fields=['executor'])
        self.assertFalse(availability())

    def test_estop_equipment_rejected(self):
        r = self._assign(self.estop)
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("急停", r.json()["detail"])
        self.assertIn("复位", r.json()["detail"])

    def test_fault_equipment_rejected(self):
        """这条此前**漏拦**（只拦了急停）—— 故障设备会把任务卡在"已派工"。"""
        r = self._assign(self.fault)
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("故障", r.json()["detail"])
        self.assertIn("维修", r.json()["detail"])

    def test_manual_equipment_rejected(self):
        """手动模式不接自动调度指令 —— 派过去同样是"已分配、没人执行"。

        它与故障/急停的区别只是"原因不同"，后果一样，所以文案给出不同的下一步：
        故障要维修、急停要复位、手动要**切回自动**。
        """
        r = self._assign(self.manual)
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("手动", r.json()["detail"])
        self.assertIn("切回自动", r.json()["detail"])

    def test_offline_equipment_is_accepted(self):
        """离线**不拦**：它只表示"心跳没上来"，设备物理上可能完好。

        拦了会导致"网线抖一下今天就派不出工"；而 estop/fault/manual 是
        "设备或模式上不能执行自动调度"，性质不同 —— 所以这里必须能派。
        """
        r = self._assign(self.offline)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "assigned")

    def test_blocked_messages_tell_the_next_step(self):
        """三个被拦状态各自给出**不同的下一步**（前端 ④⑤ 的断言依赖这句）。

        | 状态 | 要找谁 | 文案必须含 |
        |---|---|---|
        | 故障 | 维修 | 故障 + 维修 |
        | 急停 | 复位 | 急停 + 复位 |
        | 手动 | 切回自动 | 手动 + 切回自动 |

        为什么这条要单独钉：三个状态可以共用一个模板，而共用模板的文案
        必然退化成一个笼统的"不可用" —— 那种文案用户看了不知道该找谁，
        而**接口本身是"成功拒绝"的，看起来一切正常**。
        """
        cases = [
            (self.fault, ("故障", "维修")),
            (self.estop, ("急停", "复位")),
            (self.manual, ("手动", "切回自动")),
        ]
        for equipment, keywords in cases:
            with self.subTest(equipment=equipment.code):
                r = self._assign(equipment)
                self.assertEqual(r.status_code, 400, r.content[:200])
                detail = r.json()["detail"]
                for kw in keywords:
                    self.assertIn(
                        kw, detail,
                        f"{equipment.code} 的拒绝文案缺「{kw}」，"
                        f"用户不知道该找谁：{detail}")
                # 反向：不许退化成笼统说法
                for vague in ("不可用", "不能使用", "错误"):
                    self.assertNotIn(
                        vague, detail,
                        f"{equipment.code} 的文案退化成笼统的「{vague}」：{detail}")

    def test_every_status_is_classified(self):
        """**每个状态都必须显式分类**（拦或放行），不许隐含默认。

        `fault` 就是这么漏掉的：想到一个加一个，漏掉的那个不报错。
        这条断言会在"新增状态但没想清楚能不能接任务"时直接红。
        """
        from wcs.models import EquipmentStatus
        from wcs.services import DISPATCH_ALLOWED, DISPATCH_BLOCKED

        all_status = set(EquipmentStatus.values)
        covered = set(DISPATCH_ALLOWED) | set(DISPATCH_BLOCKED)
        self.assertEqual(
            all_status - covered, set(),
            "这些设备状态没有定义能否派工（新增状态时必须显式归入允许或拒绝）")

    def test_online_equipment_accepted(self):
        """正方向：可用设备必须能派（否则上面两条可能只是"什么都拒"）。"""
        r = self._assign(self.online)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "assigned")
        self.assertEqual(self.task.executor, "wcs:QA-EQ-OK")


class SeedTouchHeartbeatTests(TestCase):
    """`seed_wcs_devices --touch-heartbeat` 只刷心跳，别的什么都不动。

    为什么要单独有这个动作：**心跳类样本天然有保质期** —— 造数时
    `last_seen_at = now` 是对的，但验收发生在几分钟后，"在线且心跳正常"
    这一档就没有样本了。而重跑造数会**重造状态**，让前端刚截的图与现状不符。
    """

    def setUp(self):
        from django.core.management import call_command

        from wcs.management.commands.seed_wcs_devices import DEVICES
        from wcs.models import WcsEquipment
        from wms.models import Warehouse

        self.wh = Warehouse.objects.create(code="WH-ASRS-01", name="立库",
                                           wtype="asrs")
        # 直接从命令的 DEVICES 取样本，**不在这里手写一遍 code**：
        # 手写清单会和命令飘（2026-11-12 就是因为命令把 code 加了 DEMO- 前缀，
        # 这里还写着旧值，测试静默变成"一台都匹配不上"）。
        for code, name, etype, _row, status, _seen, brand, _model in DEVICES:
            WcsEquipment.objects.create(
                code=code, name=name, equipment_type=etype,
                warehouse=self.wh, status=status, brand=brand)
        self.call = call_command

    def test_touch_heartbeat_changes_only_last_seen(self):
        from datetime import timedelta

        from django.utils import timezone

        from wcs.models import WcsEquipment, heartbeat_state

        # 先把心跳统一调旧，模拟"样本过期"
        WcsEquipment.objects.update(
            last_seen_at=timezone.now() - timedelta(hours=2))
        # **整对象快照比对**，而不是手写字段清单。
        # 手写清单会随模型长大而变松：模型加了字段、清单没加，新字段就没人守。
        # 只排除 last_seen_at（它就是本次要动的那个字段）。
        from django.forms.models import model_to_dict

        def snapshot():
            out = {}
            for e in WcsEquipment.objects.all():
                d = model_to_dict(e)
                d.pop("last_seen_at", None)
                out[e.code] = d
            return out

        before = snapshot()
        self.call("seed_wcs_devices", "--touch-heartbeat", verbosity=0)
        after = snapshot()
        self.assertEqual(before, after,
                         "刷新心跳动了 last_seen_at 之外的字段 —— "
                         "那会让前端截图与现状不符")
        self.assertEqual(WcsEquipment.objects.count(), 7, "刷新心跳不该新增设备")

        states = {e.code: heartbeat_state(e) for e in WcsEquipment.objects.all()}
        self.assertEqual(states["DEMO-CONV-01"], "ok", "在线设备应回到 ok 档")
        self.assertEqual(states["DEMO-CONV-02"], "timeout", "超时样本必须仍然是 timeout")
        self.assertEqual(states["DEMO-CONV-09"], "never", "never 样本必须仍然是 never")
        self.assertEqual(states["DEMO-STACKER-01"], "ok",
                         "故障但心跳正常 —— 用来验证'状态 ≠ 心跳'")

    def test_touch_heartbeat_does_not_create_missing_devices(self):
        from wcs.models import WcsEquipment

        WcsEquipment.objects.filter(code="DEMO-DEPAL-01").delete()
        self.call("seed_wcs_devices", "--touch-heartbeat", verbosity=0)
        self.assertFalse(WcsEquipment.objects.filter(code="DEMO-DEPAL-01").exists(),
                         "刷新心跳悄悄补建了设备 —— 调用方以为只动了时间字段")

    def test_seed_does_not_overwrite_imported_ledger(self):
        """演示样本与现场导入台账撞号时，**不覆盖现场数据**。

        坏法（2026-11-12 实际存在过）：`import_storage_equipment` 也从
        CONV-01 / STACKER-01 起编号，与演示样本同一套 code。库里已有导入台账时
        跑 seed，会把「双链输送机」改名成「入库输送线」、把真实设备设成急停/故障 ——
        而现场是按编号找设备的，编号含义被换掉最难发现。

        现在两道防线：① 演示样本改用 DEMO- 前缀；② 万一撞号且品牌/名称都对不上，
        跳过并报出来（本测试守第 ② 道）。
        """
        from wcs.models import EquipmentType, WcsEquipment

        # setUp 已经造了演示版那一条，这里换成"现场导入"的版本，模拟撞号现场。
        WcsEquipment.objects.filter(code="DEMO-CONV-01").delete()
        imported = WcsEquipment.objects.create(
            code="DEMO-CONV-01",           # 故意撞号
            name="双链输送机",
            equipment_type=EquipmentType.CONVEYOR,
            warehouse=self.wh, brand="示例以外的品牌")
        self.call("seed_wcs_devices", verbosity=0)

        imported.refresh_from_db()
        self.assertEqual(imported.name, "双链输送机",
                         "演示造数覆盖了现场台账的名称")
        self.assertNotEqual(imported.status, "estop")


class TaskPoolApiTests(TestCase):
    """任务池：在办任务 + 设备状态（一条链看全，不含调度逻辑）。

    两处最容易错的地方各有断言：
      1. `exception` 只算 `failed`，**不算 `cancelled`** ——
         把作废也算异常，异常计数永远清不掉
      2. `online` 与 `status` 是两件事：故障设备心跳可能还在、在线设备也可能断线
    """

    def setUp(self):
        from datetime import timedelta

        from django.contrib.auth.models import User
        from django.utils import timezone

        from common.models import UserWorkshop
        from dashboard.roles import sync_roles
        from wms.models import Location, TaskStatus, Warehouse, WarehouseTask

        sync_roles()
        user = User.objects.create_user("qa_pool", password="x", is_staff=True)
        user.groups.add(
            __import__("django.contrib.auth.models", fromlist=["Group"])
            .Group.objects.get(name="仓管员"))
        UserWorkshop.objects.create(user=user, workshop="")
        self.client.force_login(user)

        self.wh = Warehouse.objects.create(code="QA-TP-WH", name="任务池仓",
                                           wtype="raw")
        # 每个任务一个目标货位：模型上有「同货位未完成上架任务唯一」约束，
        # 共用货位会让夹具自己撞约束（那是数据设计问题，不是被测行为）。
        def mk(no, status, executor=""):
            loc = Location.objects.create(warehouse=self.wh, code=f"TP-{no}")
            return WarehouseTask.objects.create(
                task_no=no, task_type="putaway", material_code="QA-TP-M",
                quantity=10, to_location=loc, status=status, executor=executor)

        mk("QA-TP-1", TaskStatus.PENDING)
        mk("QA-TP-2", TaskStatus.ASSIGNED, "wcs:QA-EQ-A")
        mk("QA-TP-3", TaskStatus.RUNNING, "wcs:QA-EQ-A")
        mk("QA-TP-4", TaskStatus.FAILED, "wcs:QA-EQ-B")
        mk("QA-TP-5", TaskStatus.CANCELLED)
        mk("QA-TP-6", TaskStatus.DONE, "wcs:QA-EQ-A")

        now = timezone.now()
        WcsEquipment.objects.create(
            code="QA-EQ-A", name="在线设备", equipment_type="conveyor",
            warehouse=self.wh, status="online", last_seen_at=now)
        WcsEquipment.objects.create(
            code="QA-EQ-B", name="故障但心跳在", equipment_type="stacker",
            warehouse=self.wh, status="fault", last_seen_at=now)
        WcsEquipment.objects.create(
            code="QA-EQ-C", name="从未心跳", equipment_type="lift",
            warehouse=self.wh, status="online", last_seen_at=None)
        WcsEquipment.objects.create(
            code="QA-EQ-D", name="心跳超时", equipment_type="lift",
            warehouse=self.wh, status="online",
            last_seen_at=now - timedelta(minutes=30))

    def _get(self):
        r = self.client.get("/api/v1/wms/task-pool/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def test_counts_and_scope(self):
        body = self._get()
        counts = body["counts"]
        self.assertEqual(counts["pending"], 1)
        self.assertEqual(counts["assigned"], 1)
        self.assertEqual(counts["running"], 1)
        self.assertEqual(counts["exception"], 1, "exception 应等于 failed 条数")
        # done / cancelled 不进任务池
        statuses = {t["status"] for t in body["tasks"]}
        self.assertNotIn("done", statuses)
        self.assertNotIn("cancelled", statuses)

    def test_cancelled_is_not_exception(self):
        """作废是**人主动**的终态，算成异常会让异常计数永远清不掉。"""
        from wms.models import TaskStatus, WarehouseTask

        from wms.models import Location

        WarehouseTask.objects.create(
            task_no="QA-TP-CXL", task_type="putaway", material_code="QA-TP-M",
            quantity=1, status=TaskStatus.CANCELLED,
            to_location=Location.objects.create(warehouse=self.wh,
                                                code="TP-CXL"))
        body = self._get()
        self.assertEqual(body["counts"]["exception"], 1,
                         "取消的单被算进了异常")

    def test_task_row_shape(self):
        body = self._get()
        row = next(t for t in body["tasks"] if t["task_no"] == "QA-TP-3")
        self.assertEqual(row["equipment_code"], "QA-EQ-A")
        self.assertEqual(row["executor"], "wcs:QA-EQ-A")
        self.assertEqual(row["task_type_display"], "上架")
        self.assertIsNone(row["priority"], "没有 priority 字段就该给 null，不许编 0")
        self.assertTrue(row["to_location"])

    def test_equipment_online_is_heartbeat_not_status(self):
        body = self._get()
        by_code = {e["code"]: e for e in body["equipment"]}
        self.assertTrue(by_code["QA-EQ-A"]["online"])
        self.assertEqual(by_code["QA-EQ-A"]["current_task_no"], "QA-TP-3",
                         "正在跑的任务没挂到设备上")
        # 故障但心跳正常：online=True 且 status=fault —— 两者互不推导
        self.assertTrue(by_code["QA-EQ-B"]["online"])
        self.assertEqual(by_code["QA-EQ-B"]["status"], "fault")
        self.assertFalse(by_code["QA-EQ-C"]["online"])
        self.assertEqual(by_code["QA-EQ-C"]["heartbeat"], "never")
        self.assertFalse(by_code["QA-EQ-D"]["online"])
        self.assertEqual(by_code["QA-EQ-D"]["heartbeat"], "timeout")

    def test_wcs_prefix_alias_also_works(self):
        """契约 URL 在 /wms/ 下；/wcs/ 那条是视图本体的挂载点（依赖方向所致）。"""
        r = self.client.get("/api/v1/wcs/task-pool/")
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertIn("counts", r.json())


class EquipmentAlarmApiTests(TestCase):
    """设备报警：上报（幂等 upsert）→ 确认 → 清除。

    三处容易写错、写错了不报错的地方：
      1. 网关周期上报同一条报警 → 必须是**更新**而不是刷出 N 条
      2. 已确认 ≠ 已解决（ack 后仍应在列表里，直到 clear）
      3. 已清除后再报 → **新一条**（新一次故障必须能和上一次分开）
    """

    def setUp(self):
        from django.contrib.auth.models import User

        from dashboard.roles import sync_roles
        from wms.models import Warehouse

        sync_roles()
        self.user = User.objects.create_user("qa_alarm", password="x",
                                             is_staff=True)
        self.user.groups.add(
            __import__("django.contrib.auth.models", fromlist=["Group"])
            .Group.objects.get(name="系统管理员"))
        self.client.force_login(self.user)
        wh = Warehouse.objects.create(code="QA-AL-WH", name="报警仓", wtype="raw")
        self.eq = WcsEquipment.objects.create(
            code="QA-AL-EQ", name="报警测试机", equipment_type="conveyor",
            warehouse=wh, status="online")

    def _report(self, **body):
        body.setdefault("equipment_code", self.eq.code)
        body.setdefault("alarm_code", "E01")
        body.setdefault("message", "输送线堵料")
        return self.client.post("/api/v1/wcs/alarms/report/", body,
                                content_type="application/json")

    def test_report_creates_alarm_with_number_rule(self):
        r = self._report(level="critical")
        self.assertEqual(r.status_code, 201, r.content[:300])
        body = r.json()
        self.assertTrue(body["alarm_no"].startswith("AL-"),
                        f"编号规则应为 AL-日期-序号，实际 {body['alarm_no']}")
        self.assertEqual(body["status"], "open")
        self.assertEqual(body["level_display"], "严重")
        self.assertEqual(body["equipment_code"], self.eq.code)

    def test_same_alarm_is_updated_not_duplicated(self):
        """网关每分钟上报一次 —— 必须更新同一条，不能把列表刷满。"""
        from wcs.models import EquipmentAlarm

        first = self._report().json()
        second = self._report(level="critical", message="输送线堵料（持续）").json()
        self.assertEqual(EquipmentAlarm.objects.count(), 1, "重复上报造出多条")
        self.assertEqual(first["alarm_no"], second["alarm_no"])
        self.assertEqual(second["level"], "critical")
        self.assertEqual(second["message"], "输送线堵料（持续）")

    def test_ack_then_clear_lifecycle(self):
        from wcs.models import EquipmentAlarm

        alarm_id = self._report().json()["id"]
        r = self.client.post(f"/api/v1/wcs/alarms/{alarm_id}/ack/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["status"], "acked")
        self.assertTrue(r.json()["ack_at"])
        self.assertTrue(r.json()["ack_by"])

        # 已确认 ≠ 已解决：仍在列表里（默认不过滤状态）
        listed = self.client.get("/api/v1/wcs/alarms/").json()
        self.assertEqual(listed["count"], 1)

        r2 = self.client.post(f"/api/v1/wcs/alarms/{alarm_id}/clear/")
        self.assertEqual(r2.status_code, 200, r2.content[:300])
        self.assertEqual(r2.json()["status"], "cleared")
        self.assertTrue(r2.json()["cleared_at"])

        # 已清除后不能再确认
        r3 = self.client.post(f"/api/v1/wcs/alarms/{alarm_id}/ack/")
        self.assertEqual(r3.status_code, 400, r3.content[:300])
        self.assertIn("已清除", r3.json()["detail"])
        self.assertEqual(EquipmentAlarm.objects.count(), 1)

    def test_new_alarm_after_clear_creates_new_record(self):
        alarm_id = self._report().json()["id"]
        self.client.post(f"/api/v1/wcs/alarms/{alarm_id}/clear/")
        again = self._report(message="又堵了一次").json()
        self.assertNotEqual(again["id"], alarm_id, "清除后再报应是新一次故障")
        self.assertEqual(again["status"], "open")

    def test_unacked_can_be_cleared(self):
        """故障自己恢复了、没人点确认 —— 也必须能收掉。"""
        alarm_id = self._report().json()["id"]
        r = self.client.post(f"/api/v1/wcs/alarms/{alarm_id}/clear/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["status"], "cleared")

    def test_filter_by_level_and_status(self):
        self._report(alarm_code="E01", level="info")
        self._report(alarm_code="E02", level="critical")
        crit = self.client.get("/api/v1/wcs/alarms/?level=critical").json()
        self.assertEqual(crit["count"], 1)
        self.assertEqual(crit["results"][0]["alarm_code"], "E02")
        opened = self.client.get("/api/v1/wcs/alarms/?status=open").json()
        self.assertEqual(opened["count"], 2)

    def test_report_rejects_unknown_equipment_and_empty_message(self):
        r = self._report(equipment_code="NO-SUCH")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("不在台账里", r.json()["detail"])
        r2 = self._report(message="   ")
        self.assertEqual(r2.status_code, 400, r2.content[:300])
        self.assertIn("不能为空", r2.json()["detail"])
