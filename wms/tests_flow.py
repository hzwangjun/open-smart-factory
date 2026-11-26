"""物料流的守卫（`GET /api/v1/wms/flow/`）。

## 这一组盯的是什么

`wms/flow_views.py` 的模块头写了四条硬判据，这里逐条钉死 ——
因为它们的失效方式**全都不报错**：

1. **`null ≠ 0`**：存储环节的 `today` 是 `null`（没这个概念），收货环节的
   `today` 是 `0`（今天真没单）。写成同一个值时屏上完全正常，只是没人能
   判断该去找仓管还是找开发。所以这里**两个都断言**，并且断言
   `today_applicable` 把它们分开。
2. **每个数字能对账**：`basis` 必须非空，且今天/昨天的边界要真的卡在
   00:00:00（造一条 23:59:59 的单和一条 00:00:00 的单）。
3. **不许 N+1**：`assertNumQueries` 钉住次数，再加一条"加 20 行数据后
   查询数不变" —— 后者才是真正防 N+1 的那条（前者只能证明今天没多查）。
4. **权限降级一致**：查不到 / 不可见 / 非整数三种输入，三种明确结果
   （404 / 404 / 400），没有一种是 500。

## 另外三条容易被人"顺手改坏"的口径

- **单位**：跨单位合计不存在。单单位给数、多单位给 `null` + `by_unit`，
  而且 `万个` 与 `wan_piece` 必须合并成同一桶（不合并会分成两桶、
  每桶数值偏小，屏上看起来完全正常）。
- **库位占用**：`used` 只认 `SUM(Inventory.quantity) > 0`，**不认**
  `Location.status`（那个只增不减，2026-10-18 已被裁定推翻）。
- **任务 pending**：复用 `OPEN_TASK_STATUSES`，不自己写一份。
"""
import datetime
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from common.tests import make_user
from mdm.models import Building, BuildingKind, FloorLevel, SpaceZone, ZoneKind
from wms.flow_views import (INBOUND_PENDING_STATUSES, INBOUND_TERMINAL_STATUSES,
                            OUTBOUND_PENDING_STATUSES, OUTBOUND_TERMINAL_STATUSES,
                            STAGE_ORDER, ZONE_STAGE)
from wms.models import (Inventory, InboundOrder, InboundStatus, Location,
                        OutboundOrder, OutboundStatus, TaskStatus, TaskType,
                        Warehouse, WarehouseTask)
from wms.views import _day_start

URL = "/api/v1/wms/flow/"


def url(zone=None):
    return URL if zone is None else f"{URL}?zone={zone}"


class FlowTestBase(TestCase):
    """一套最小可用的厂区 + 一个仓 + 一个库位。业务数据各用例自己造。"""

    @classmethod
    def setUpTestData(cls):
        cls.building = Building.objects.create(
            code="T8#", name="测试楼", kind=BuildingKind.WAREHOUSE)
        cls.floor = FloorLevel.objects.create(building=cls.building, level=0)
        cls.warehouse = Warehouse.objects.create(
            code="WH-FLOW", name="物料流测试仓", wtype="raw")
        cls.loc = Location.objects.create(warehouse=cls.warehouse, code="FL-01")
        cls.loc2 = Location.objects.create(warehouse=cls.warehouse, code="FL-02")

        cls.su = make_user("flow_su", superuser=True)
        # 「只读访客」在 dashboard.roles.READONLY_ROLES 里，且 workshops=None
        # （不限车间）—— 用它验证"读接口不被 DenyReadonlyRoleWrites 拦"。
        cls.guest = make_user("flow_guest", role="只读访客")

    def setUp(self):
        self.client.force_login(self.su)

    # ---------- 造数小工具 ----------
    def zone(self, code, kind, workshop=""):
        return SpaceZone.objects.create(
            floor=self.floor, code=code, name=f"区-{code}", kind=kind,
            workshop=workshop)

    def inbound(self, no, status=InboundStatus.DRAFT, created=None):
        o = InboundOrder.objects.create(
            order_no=no, warehouse=self.warehouse, status=status)
        if created is not None:
            InboundOrder.objects.filter(pk=o.pk).update(created_at=created)
        return o

    def outbound(self, no, status=OutboundStatus.DRAFT, created=None, updated=None):
        o = OutboundOrder.objects.create(
            order_no=no, warehouse=self.warehouse, status=status)
        # `created_at` 是 auto_now_add、`updated_at` 是 auto_now：
        # 两者都只能靠 queryset.update() 回拨（save() 会被自动覆盖）。
        patch = {}
        if created is not None:
            patch["created_at"] = created
        if updated is not None:
            patch["updated_at"] = updated
        if patch:
            OutboundOrder.objects.filter(pk=o.pk).update(**patch)
        return o

    def task(self, no, task_type=TaskType.PUTAWAY,
             status=TaskStatus.PENDING, created=None):
        t = WarehouseTask.objects.create(
            task_no=no, task_type=task_type, material_code="MAT-1",
            quantity=Decimal("1"), status=status)
        if created is not None:
            WarehouseTask.objects.filter(pk=t.pk).update(created_at=created)
        return t

    def stock(self, location, qty, unit="kg", material="MAT-1", batch=""):
        return Inventory.objects.create(
            location=location, material_code=material, batch_no=batch,
            quantity=Decimal(str(qty)), unit=unit)

    def flow(self, zone_pk=None, expect=200):
        resp = self.client.get(url(zone_pk))
        self.assertEqual(resp.status_code, expect,
                         f"GET {url(zone_pk)} 期望 {expect}，实际 "
                         f"{resp.status_code}：{resp.content[:300]}")
        return resp

    def data(self, zone_pk=None):
        return self.flow(zone_pk).json()["data"]

    def stage(self, key, zone_pk=None):
        found = [s for s in self.data(zone_pk)["stages"] if s["key"] == key]
        self.assertEqual(len(found), 1, f"环节 {key} 应恰好出现一次")
        return found[0]


# ============================================================
# 1. 形状与顺序
# ============================================================
class ShapeTests(FlowTestBase):
    def test_envelope(self):
        body = self.flow().json()
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["message"], "ok")
        self.assertIn("data", body)

    def test_stage_order_is_fixed(self):
        """顺序是**字面量硬钉**的：改 `STAGE_ORDER` 就会红。

        为什么不写成 `只断言 tuple(...) == STAGE_ORDER`：那样把
        `STAGE_ORDER` 改成别的顺序，测试跟着一起变、永远绿 ——
        而前端按下标画链路，顺序一变整条链就错位了（界面看起来仍有条链）。
        """
        keys = [s["key"] for s in self.data()["stages"]]
        self.assertEqual(
            keys, ["receiving", "putaway", "storage", "picking", "shipping"])

    def test_every_stage_has_same_common_keys(self):
        common = {"key", "label", "today", "today_applicable", "pending",
                  "pending_applicable", "unit", "basis"}
        for s in self.data()["stages"]:
            self.assertTrue(common <= set(s), f"{s['key']} 少了字段：{common - set(s)}")
            self.assertTrue(s["basis"], f"{s['key']}.basis 不许为空（判据 2）")
            self.assertIn(s["label"], ("收货", "上架", "存储", "拣选", "发货"))

    def test_as_of_is_local_iso_with_offset(self):
        """`as_of` 必须带时区偏移 —— 不带偏移的字符串会被前端按本地解释。"""
        as_of = self.data()["as_of"]
        self.assertRegex(as_of, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")

    def test_scope_note_says_numbers_are_not_this_zone(self):
        note = self.data()["scope_note"]
        self.assertIn("高亮的是所选区域所处的环节", note)
        # 数字口径这句话必须出现，否则用户会以为数字是这个区的
        self.assertIn("全厂口径", note)


# ============================================================
# 2. stage 映射（逐个 kind + 脏值）
# ============================================================
class StageMappingTests(FlowTestBase):
    def test_mapping_table_covers_every_zone_kind(self):
        """枚举里每加一个 kind，都必须**显式决定**它参不参与链路。

        覆盖面守卫：不在 `ZONE_STAGE` 里的 kind 必须出现在下面的
        `NON_LINK_KINDS` 里。加一个新 kind 而两处都没写 → 本测试红，
        而不是"新区域在屏上悄悄没有高亮"。
        """
        NON_LINK_KINDS = {"machine", "office", "utility"}
        all_kinds = {value for value, _label in ZoneKind.choices}
        self.assertEqual(set(ZONE_STAGE) | NON_LINK_KINDS, all_kinds,
                         "ZoneKind 有变化：请显式决定新类型进 ZONE_STAGE 还是 NON_LINK_KINDS")
        self.assertEqual(set(ZONE_STAGE) & NON_LINK_KINDS, set())

    def test_each_kind_maps_to_expected_stage(self):
        expected = {
            ZoneKind.RECEIVING: "receiving",
            ZoneKind.ASRS: "storage",
            ZoneKind.STORAGE: "storage",
            ZoneKind.MACHINE: None,
            ZoneKind.OFFICE: None,
            ZoneKind.UTILITY: None,
        }
        self.assertEqual(set(expected), {v for v, _ in ZoneKind.choices})
        for kind, want in expected.items():
            z = self.zone(code=f"z-{kind}", kind=kind)
            got = self.data(z.pk)["stage"]
            self.assertEqual(got, want, f"kind={kind} 应映射到 {want}，实际 {got}")

    def test_dirty_kind_returns_null_not_error(self):
        """历史脏值（不在枚举里）→ `stage` 为 null 且**不 500、不 400**。

        真实风险：库里已有 kind 被手工改过/枚举改过名的行。若实现写成
        `ZoneKind(zone.kind)`（会抛 ValueError）或 `[zone.kind]`（KeyError），
        用户点到一个老区域就整块面板 500，而原因肉眼看不出来 ——
        所以这里要求 **200 + null + 原值照常显示**。
        """
        z = self.zone(code="z-dirty", kind="machine")
        SpaceZone.objects.filter(pk=z.pk).update(kind="legacy-kinds-v0")
        body = self.data(z.pk)
        self.assertIsNone(body["stage"])
        self.assertEqual(body["zone"]["kind"], "legacy-kinds-v0")
        # 脏值下 kind_display 回退成原值，不抛
        self.assertEqual(body["zone"]["kind_display"], "legacy-kinds-v0")

    def test_no_zone_param_gives_null_stage(self):
        """不带 `zone`：允许"只看链路"，`stage` 为 null，不报错。"""
        body = self.data(None)
        self.assertIsNone(body["stage"])
        self.assertIsNone(body["zone"])
        self.assertEqual(len(body["stages"]), 5)

    def test_zone_block_fields(self):
        z = self.zone(code="z-block", kind=ZoneKind.ASRS)
        block = self.data(z.pk)["zone"]
        self.assertEqual(block["id"], z.pk)
        self.assertEqual(block["code"], "z-block")
        self.assertEqual(block["kind"], "asrs")
        self.assertEqual(block["kind_display"], "立体库区")
        self.assertEqual(block["building"], "T8#")
        self.assertEqual(block["floor"], "1F")     # level=0 → 1F
        self.assertEqual(block["floor_id"], self.floor.pk)


# ============================================================
# 3. null ≠ 0
# ============================================================
class NullVsZeroTests(FlowTestBase):
    def test_empty_world_gives_zero_not_null_for_order_and_task_stages(self):
        """全新空库：四个"有日增量概念"的环节必须是 **0**，不是 null。

        口径（钉死在这里，见 flow_views 判据 1）：
          · 有这个概念、今天确实是 0  → 返回 0
          · 没有这个概念              → 返回 null
        "今天一单没来"是业务事实，把它变成 null 会让屏上分不清
        "仓库闲着"和"字段没实现"。
        """
        d = self.data()
        for key in ("receiving", "putaway", "picking", "shipping"):
            s = [x for x in d["stages"] if x["key"] == key][0]
            self.assertEqual(s["today"], 0, f"{key}.today 应是 0 而不是 {s['today']}")
            self.assertEqual(s["pending"], 0)
            self.assertIsNotNone(s["today"], f"{key}.today 不许是 null")
            self.assertTrue(s["today_applicable"])
            self.assertTrue(s["pending_applicable"])

    def test_storage_today_and_pending_are_null_with_applicable_false(self):
        """存储是存量概念：`today` / `pending` 必须是 **null**，不是 0。"""
        s = self.stage("storage")
        self.assertIsNone(s["today"])
        self.assertIsNone(s["pending"])
        self.assertFalse(s["today_applicable"])
        self.assertFalse(s["pending_applicable"])
        # null 的原因要说出来，不能让人去读代码
        self.assertIn("today", s["null_reason"])
        self.assertIn("pending", s["null_reason"])

    def test_storage_current_is_zero_when_no_inventory(self):
        """一行库存都没有 → `current` 是 **0.0**（仓库确实是空的），不是 null。

        与上一条的区别正是本组要钉的：`today` 是"没这个概念"（null），
        `current` 是"这个概念有、值真的是 0"（0.0）。
        """
        s = self.stage("storage")
        self.assertEqual(s["current"], 0.0)
        self.assertIsNotNone(s["current"])
        self.assertFalse(s["mixed_unit"])
        self.assertEqual(s["by_unit"], [])
        # 没有行就没有单位：不编一个"件"
        self.assertIsNone(s["unit"])

    def test_null_and_zero_are_distinguishable_in_one_response(self):
        """同一次响应里同时拿到 null 和 0 —— 前端不必靠猜。"""
        d = self.data()
        stages = {s["key"]: s for s in d["stages"]}
        self.assertIsNone(stages["storage"]["today"])
        self.assertEqual(stages["receiving"]["today"], 0)


# ============================================================
# 4. 今日边界
# ============================================================
class TodayBoundaryTests(FlowTestBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.day_start = _day_start(self.today)

    def test_yesterday_is_not_counted(self):
        """造一条**昨天**的单：`today` 不计入，`pending` 照样计入。

        两个数走两个口径（时间 vs 状态），这正是要钉的点：改成一个
        `filter(created_at__date=today)` 之类的写法时，pending 会被连带影响。
        """
        yesterday = self.day_start - datetime.timedelta(hours=1)   # 昨日 23:00
        self.inbound("IN-Y", created=yesterday)
        s = self.stage("receiving")
        self.assertEqual(s["today"], 0, "昨天的单不该算进今日")
        self.assertEqual(s["pending"], 1, "昨天建的单**仍然**是待收货的")

    def test_boundary_at_midnight(self):
        """00:00:00 计入、23:59:59（前一天）不计入 —— 半开区间两侧各一条。"""
        self.inbound("IN-AT", created=self.day_start)               # 今日 00:00:00
        self.inbound("IN-BEFORE",
                     created=self.day_start - datetime.timedelta(seconds=1))
        self.assertEqual(self.stage("receiving")["today"], 1)

    def test_tomorrow_is_not_counted(self):
        """明天 00:00 的单也不计入（上界是开区间）。"""
        tomorrow = _day_start(self.today + datetime.timedelta(days=1))
        self.inbound("IN-T", created=tomorrow)
        self.assertEqual(self.stage("receiving")["today"], 0)

    def test_task_today_uses_created_at(self):
        self.task("WT-T", created=self.day_start)
        self.task("WT-Y", created=self.day_start - datetime.timedelta(hours=2))
        s = self.stage("putaway")
        self.assertEqual(s["today"], 1)
        self.assertEqual(s["pending"], 2)       # 两条都还是待执行


# ============================================================
# 5. pending 不含终态
# ============================================================
class PendingTests(FlowTestBase):
    def test_inbound_pending_excludes_done_and_cancelled(self):
        self.inbound("IN-D", status=InboundStatus.DRAFT)
        self.inbound("IN-C", status=InboundStatus.CONFIRMED)
        self.inbound("IN-R", status=InboundStatus.RECEIVING)
        self.inbound("IN-OK", status=InboundStatus.DONE)
        self.inbound("IN-X", status=InboundStatus.CANCELLED)
        s = self.stage("receiving")
        self.assertEqual(s["pending"], 3)
        self.assertEqual(s["today"], 5, "今日创建数不筛状态（今天建的单就是今天的活）")

    def test_task_pending_excludes_terminal_states(self):
        for st in (TaskStatus.PENDING, TaskStatus.ASSIGNED, TaskStatus.RUNNING):
            self.task(f"WT-{st}", status=st)
        for st in (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED):
            self.task(f"WT-{st}", status=st)
        self.assertEqual(self.stage("putaway")["pending"], 3)

    def test_outbound_pending_excludes_done_and_cancelled(self):
        self.outbound("OUT-D", status=OutboundStatus.DRAFT)
        self.outbound("OUT-C", status=OutboundStatus.CONFIRMED)
        self.outbound("OUT-P", status=OutboundStatus.PICKING)
        self.outbound("OUT-OK", status=OutboundStatus.DONE)
        self.outbound("OUT-X", status=OutboundStatus.CANCELLED)
        self.assertEqual(self.stage("shipping")["pending"], 3)

    def test_task_type_isolation(self):
        """上架与拣选各查各的类型，互不串数。"""
        self.task("WT-P1", task_type=TaskType.PUTAWAY)
        self.task("WT-P2", task_type=TaskType.PUTAWAY)
        self.task("WT-K1", task_type=TaskType.PICK)
        self.task("WT-M1", task_type=TaskType.MOVE)      # 移库两边都不算
        self.assertEqual(self.stage("putaway")["pending"], 2)
        self.assertEqual(self.stage("picking")["pending"], 1)


# ============================================================
# 6. 白名单守卫（枚举改了必须回来改常量）
# ============================================================
class PendingWhitelistTests(TestCase):
    """白名单 + 终态 必须恰好覆盖枚举全集。

    加一个新状态而没动白名单时，它既不在 pending、也不在终态 ——
    于是"未完成"少算一条，**不报任何错**。这条测试就是那声警报。
    """

    def test_inbound(self):
        all_values = {v for v, _ in InboundStatus.choices}
        pending = {str(v) for v in INBOUND_PENDING_STATUSES}
        terminal = {str(v) for v in INBOUND_TERMINAL_STATUSES}
        self.assertEqual(pending | terminal, all_values)
        self.assertEqual(pending & terminal, set())

    def test_outbound(self):
        all_values = {v for v, _ in OutboundStatus.choices}
        pending = {str(v) for v in OUTBOUND_PENDING_STATUSES}
        terminal = {str(v) for v in OUTBOUND_TERMINAL_STATUSES}
        self.assertEqual(pending | terminal, all_values)
        self.assertEqual(pending & terminal, set())

    def test_task_pending_comes_from_model_constant(self):
        """任务 pending 直接复用模型常量，补集必须恰好是三个终态。"""
        from wms.flow_views import TASK_PENDING_STATUSES
        from wms.models import OPEN_TASK_STATUSES
        self.assertEqual(tuple(TASK_PENDING_STATUSES), tuple(OPEN_TASK_STATUSES))
        all_values = {v for v, _ in TaskStatus.choices}
        terminal = {"done", "failed", "cancelled"}
        self.assertEqual(set(TASK_PENDING_STATUSES) | terminal, all_values)
        self.assertEqual(set(TASK_PENDING_STATUSES) & terminal, set())


# ============================================================
# 7. 发货的"今日已发货"（updated_at 近似，已知限制）
# ============================================================
class ShippingTodayTests(FlowTestBase):
    def setUp(self):
        super().setUp()
        self.day_start = _day_start(timezone.localdate())

    def test_done_today_counts(self):
        self.outbound("OUT-1", status=OutboundStatus.DONE,
                      updated=self.day_start + datetime.timedelta(hours=1))
        self.assertEqual(self.stage("shipping")["today"], 1)

    def test_done_yesterday_does_not_count(self):
        self.outbound("OUT-2", status=OutboundStatus.DONE,
                      updated=self.day_start - datetime.timedelta(hours=1))
        self.assertEqual(self.stage("shipping")["today"], 0)

    def test_created_today_but_not_done_does_not_count(self):
        """今天建但还没发货的单**不算**今日已发货（否则草稿也算发了）。"""
        self.outbound("OUT-3", status=OutboundStatus.PICKING,
                      created=self.day_start + datetime.timedelta(hours=1),
                      updated=self.day_start + datetime.timedelta(hours=1))
        s = self.stage("shipping")
        self.assertEqual(s["today"], 0)
        self.assertEqual(s["pending"], 1)

    def test_basis_discloses_the_updated_at_approximation(self):
        """已知近似必须写在 `basis` 里（判据 2：数字要能对账）。"""
        self.assertIn("updated_at", self.stage("shipping")["basis"])
        self.assertIn("shipped_at", self.stage("shipping")["basis"])


# ============================================================
# 8. 存储：单位与占用率
# ============================================================
class StorageUnitTests(FlowTestBase):
    def test_single_unit_gives_a_number(self):
        self.stock(self.loc, "10", unit="kg", material="A")
        self.stock(self.loc2, "5.5", unit="kg", material="B")
        s = self.stage("storage")
        self.assertFalse(s["mixed_unit"])
        self.assertEqual(s["current"], 15.5)
        self.assertEqual(s["unit"], "千克")
        self.assertEqual(s["by_unit"],
                         [{"unit": "kg", "quantity": 15.5, "unit_display": "千克"}])

    def test_mixed_units_give_null_plus_breakdown(self):
        """两种单位 → `current` 是 **null**（跨单位合计不存在），不是和。"""
        self.stock(self.loc, "10", unit="kg", material="A")
        self.stock(self.loc2, "7", unit="piece", material="B")
        s = self.stage("storage")
        self.assertIsNone(s["current"], "跨单位合计不许给一个数")
        self.assertIsNone(s["unit"])
        self.assertTrue(s["mixed_unit"])
        self.assertEqual(len(s["by_unit"]), 2)
        self.assertIn("current", s["null_reason"])
        # 明细本身必须可对账
        by = {g["unit"]: g["quantity"] for g in s["by_unit"]}
        self.assertEqual(by, {"kg": 10.0, "piece": 7.0})

    def test_same_unit_two_spellings_are_merged_not_split(self):
        """`万个` 与 `wan_piece` 是同一个物理单位，必须合并成一桶。

        不合并的后果：分成两桶、"只有一种单位"的判定失效 → `current` 变 null；
        或者反过来，两桶各自的数量看起来都合理，但合计对不上实物。
        实现上这是"必须累加、不能赋值"那类 bug 的守卫
        （SQL 每个写法各返回一行，赋值会让后一行覆盖前一行）。
        """
        self.stock(self.loc, "2", unit="万个", material="A")
        self.stock(self.loc2, "3", unit="wan_piece", material="B")
        s = self.stage("storage")
        self.assertFalse(s["mixed_unit"], "同一单位的两种写法不该算混合单位")
        self.assertEqual(s["current"], 5.0, "合并后必须**求和**，不是取最后一个")
        self.assertEqual(s["unit"], "万个")

    def test_occupancy_ignores_location_status(self):
        """占用只认库存，**不认** `Location.status`。

        口径来源：`wms/models.py::Location.status` 的注释（2026-10-18 裁定）
        与 `wms/views.py::_location_usage`。用 status 算占用的后果是
        "出库没人改回来 → 占用率只增不减 → 一路爬向 100% 且不报错"。
        """
        # 两个库位：一个有货但 status=free，一个没货但 status=used
        self.stock(self.loc, "1", unit="kg")
        Location.objects.filter(pk=self.loc2.pk).update(status="used")
        s = self.stage("storage")
        self.assertEqual(s["slots"], {"used": 1, "total": 2})
        self.assertEqual(s["occupancy"], 0.5)

    def test_occupancy_with_zero_locations_is_zero_not_null(self):
        """一个库位都没建 → `occupancy` 0.0（不是 null），`slots.total` 0。

        与 `views._rate` 同口径：一块屏因为"还没建库位"整块黑掉，
        比老实显示 0% 糟得多。
        """
        Location.objects.all().delete()
        s = self.stage("storage")
        self.assertEqual(s["slots"], {"used": 0, "total": 0})
        self.assertEqual(s["occupancy"], 0.0)
        self.assertIsNotNone(s["occupancy"])

    def test_zero_qty_rows_do_not_count_as_occupied(self):
        """有库存行但数量为 0 → **不算占用**（库位 58 那个真实样本）。"""
        self.stock(self.loc, "0", unit="kg")
        s = self.stage("storage")
        self.assertEqual(s["slots"]["used"], 0)
        self.assertEqual(s["current"], 0.0)


# ============================================================
# 8B. 给人看的文案 vs 给机器看的 key（两类字符串不许混）
# ============================================================
class ProseLeakTests(FlowTestBase):
    """`null_reason` 之类**会原样上屏**的文案里不许出现字段名。

    事故背书（前端 `a3b381a` 实测提出）：第一版写的是
    「明细见 **by_unit**」「在途量看上一环（上架）的 **pending**」。前端纪律是
    "后端文案原样上屏"（不自己改写，见 `twin_config.js` 的失败文案约定），
    于是这两句会**逐字显示在 290px 的右栏里** —— 现场读到一个 JS 字段名。
    同款事故在 `common/api.py::exception_handler` 记过一次：仓管在屏上看到
    「detail: 发布到大屏需要「发布场景」权限」。

    判据：**`null_reason` / `label` / `scope_note` 是话，`basis` 是对账串。**
    前者的读者是现场，后者的读者是来对账的人（要能照着它去库里数），
    所以 `basis` **必须**保留模型名与字段名 —— 见下面第二条测试。
    """

    #: 这些是给机器的 key（响应里**有**这些键，只是不许出现在文案里）
    MACHINE_TOKENS = ("by_unit", "mixed_unit", "null_reason", "today",
                      "pending", "current", "applicable", "occupancy", "slots")

    def test_null_reason_values_are_prose(self):
        # 先造出混合单位，让 `current` 那条 null_reason 也出现（空库时它不出现）
        self.stock(self.loc, "10", unit="kg", material="A")
        self.stock(self.loc2, "7", unit="piece", material="B")
        reasons = self.stage("storage")["null_reason"]
        self.assertEqual(set(reasons), {"today", "pending", "current"})
        for key, text in reasons.items():
            for token in self.MACHINE_TOKENS:
                self.assertNotIn(
                    token, text,
                    f"null_reason[{key}] 漏出了字段名「{token}」：{text}")

    def test_scope_note_and_labels_are_prose(self):
        note = self.data()["scope_note"]
        for token in self.MACHINE_TOKENS:
            self.assertNotIn(token, note, f"scope_note 里漏了字段名「{token}」：{note}")
        for s in self.data()["stages"]:
            self.assertNotIn("_", s["label"], f"{s['key']}.label 不该是 key 形态")

    def test_basis_stays_reconcilable(self):
        """`basis` 反过来**必须**带模型名/字段名 —— 它是"这个数怎么来的"的唯一凭据。

        与上一条相反方向的守卫：如果有人为了"文案干净"把 `basis` 也洗成
        "今日收到的单数"，那用户问"12 是怎么来的"时就没人能指着它答了
        （判据 2 直接失效，而且不会有任何报错）。
        """
        by_key = {s["key"]: s["basis"] for s in self.data()["stages"]}
        self.assertIn("wms.InboundOrder", by_key["receiving"])
        self.assertIn("created_at", by_key["receiving"])
        self.assertIn("OPEN_TASK_STATUSES", by_key["putaway"])
        self.assertIn("wms.Inventory", by_key["storage"])
        self.assertIn("SUM(Inventory.quantity)", by_key["storage"])
        self.assertIn("wms.OutboundOrder", by_key["shipping"])


# ============================================================
# 9. zone 的四种输入（404 / 404 / 400 / 200）
# ============================================================class ZoneAccessTests(FlowTestBase):
    def test_missing_zone_is_404(self):
        resp = self.flow(zone_pk=999999, expect=404)
        self.assertEqual(resp.json()["code"], 40400)
        self.assertIn("不存在", resp.json()["message"])

    def test_non_integer_zone_is_400_not_500(self):
        """`?zone=abc` → 400。若直接 `filter(pk="abc")` 会抛 ValueError → 500，
        用户看到"服务器内部错误"，完全猜不到是自己传错了。"""
        resp = self.flow(zone_pk="abc", expect=400)
        self.assertEqual(resp.json()["code"], 40000)

    def test_invisible_zone_is_404_not_403(self):
        """别的车间的区 → 404（与"不存在"同一个响应，不泄露存在性）。"""
        other = self.zone(code="z-other", kind=ZoneKind.ASRS, workshop="bag")
        # 造一个只有 fabric 车间范围的账号
        user = make_user("flow_fabric", workshops=("fabric",))
        self.client.force_login(user)
        resp = self.client.get(url(other.pk))
        self.assertEqual(resp.status_code, 404,
                         "看不见的区必须是 404；403 等于告诉对方「它存在」")
        self.assertIn("不存在或无权访问", resp.json()["message"])

    def test_same_workshop_zone_is_visible(self):
        """同一个车间范围内的区 → 200（防止把 404 写成"谁都看不见"）。"""
        mine = self.zone(code="z-mine", kind=ZoneKind.STORAGE, workshop="fabric")
        user = make_user("flow_fabric2", workshops=("fabric",))
        self.client.force_login(user)
        resp = self.client.get(url(mine.pk))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["data"]["stage"], "storage")

    def test_readonly_role_can_read(self):
        """只读角色能 GET —— 读接口不该被 `DenyReadonlyRoleWrites` 挡住。

        这条是在钉"接口是纯只读"：如果以后有人顺手挂上那个权限类，
        或者把它改成 POST，本测试立刻红。
        """
        self.client.force_login(self.guest)
        resp = self.client.get(URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["code"], 0)
        self.assertEqual(len(resp.json()["data"]["stages"]), 5)

    def test_anonymous_is_rejected(self):
        self.client.logout()
        self.assertEqual(self.client.get(URL).status_code, 403)


# ============================================================
# 10. 查询数守卫
# ============================================================
class QueryBudgetTests(FlowTestBase):
    """固定 8 条视图 SQL（不带 zone 时 7 条），加上登录态 2 条。

    用超管登录：`resolve_workshops()` 对超管**不查库**（先判 is_superuser），
    所以这里的数字是稳定的；换成车间账号会多 2 条（groups + UserWorkshop），
    那是权限本身的成本，不是 N+1。
    """

    #: 实测值（超管 + force_login）。改这个数必须同时改 `flow_views` 模块头
    #: 的查询表 —— 两处一起改，才叫"知道自己在加一次查询"。
    QUERIES_WITH_ZONE = 10      # 2 登录态 + 8 视图
    QUERIES_WITHOUT_ZONE = 9    # 2 登录态 + 7 视图

    def test_query_count_with_zone(self):
        z = self.zone(code="z-q", kind=ZoneKind.ASRS)
        with self.assertNumQueries(self.QUERIES_WITH_ZONE):
            self.client.get(url(z.pk))

    def test_query_count_without_zone(self):
        with self.assertNumQueries(self.QUERIES_WITHOUT_ZONE):
            self.client.get(URL)

    def test_query_count_does_not_grow_with_rows(self):
        """加 20 行库存 / 20 张单 / 20 条任务，查询数**一条都不许多**。

        这条才是真正防 N+1 的守卫：`assertNumQueries(10)` 只证明"今天没多查"，
        而这条证明"将来也不会随数据量增长"。
        """
        for i in range(20):
            self.stock(self.loc, str(i + 1), material=f"M{i}")
            self.inbound(f"IN-G{i}")
            self.task(f"WT-G{i}")
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            len(ctx.captured_queries), self.QUERIES_WITHOUT_ZONE,
            "查询数随数据量增长了 = 有 N+1：\n"
            + "\n".join(q["sql"][:110] for q in ctx.captured_queries))
