"""库存单位治理 + 移库配对键（2026-10-22）。

背景（实测缺陷，不是假设）：

* `Inventory` 的唯一键**不含 `unit`**，入库用 `get_or_create(material_code,
  batch_no, location)` 查找 + `quantity = F("quantity") + qty` 相加 ——
  于是 `50000 个` 被加进了 `50000 万个` 的那一行，账面 100000 而实物 50000，
  全程只有一句 `if inv.unit in (None, "", "个")` 把中文量词当"未设置"。
* 移库写两行流水，但出侧 `ref_type/ref_no` 是空的、入侧 `ref_no` 填的是
  **物料编码** —— 任何"按 ref_no 配对"的实现都会配错，而且不报错。

这些测试守的是"**改不回去**"，所以每条都断言"库存实际是多少"，
而不只是"抛没抛异常"。
"""

from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from io import StringIO

from wms.models import (UNIT_UNKNOWN, Inventory, Location, StockMovement,
                        Warehouse, unit_or_unknown)
from wms.services import wms_service


def _setup_wh(code="QA-UOM-WH", loc_codes=("UOM-A", "UOM-B")):
    wh = Warehouse.objects.create(code=code, name=f"{code} 单位治理仓",
                                  wtype="raw")
    return wh, [Location.objects.create(warehouse=wh, code=c) for c in loc_codes]


def _net_by_unit(movements):
    """按单位分组的流水净额（inbound + / outbound - / adjust 自带符号）。"""
    net = {}
    for m in movements:
        qty = Decimal(str(m.quantity))
        if m.mtype == "outbound":
            qty = -qty
        unit = unit_or_unknown(m.unit)
        net[unit] = net.get(unit, Decimal("0")) + qty
    return net


class UnitSentinelTests(TestCase):
    """`unit_or_unknown` 的判定边界：只回答"算不算没给"，**不做写法归一**。

    写法归一（`万个` → `wan_piece`）是 `common.units.normalize_unit` 的职责，
    全系统只有那一处实现（守它是 `wms/tests_wip.SharedUnitNormalizationTests`）。
    这两个函数名字必须能一眼分开 —— 合并成长得一样的那一刻，
    就有第二个实现，而它不会报错，只会长出第二套语义。
    """

    def test_blank_becomes_unknown_and_others_kept_verbatim(self):
        self.assertEqual(unit_or_unknown(None), UNIT_UNKNOWN)
        self.assertEqual(unit_or_unknown(""), UNIT_UNKNOWN)
        self.assertEqual(unit_or_unknown("   "), UNIT_UNKNOWN)
        # 「个」是**业务给的单位**，不是"未设置" —— 这条是本次缺陷的核心
        self.assertEqual(unit_or_unknown("个"), "个")
        # 不做量纲归一：万个 / wan_piece 是两个值，是否等价是业务判定
        self.assertEqual(unit_or_unknown("万个"), "万个")
        self.assertEqual(unit_or_unknown("wan_piece"), "wan_piece")


# ============================================================
# ① 同库位不同单位 → 拒绝合并（不许静默相加）
# ============================================================
class InboundUnitConflictTests(TestCase):

    def setUp(self):
        self.wh, (self.loc, self.other) = _setup_wh()

    def test_second_unit_is_rejected_and_stock_unchanged(self):
        """不同单位入库必须整笔拒绝，且库存**一点都不变**。

        对应现网缺陷：`50000 个` 被加进 `50000 万个` 那一行，账面翻倍。
        """
        wms_service.inbound("P-BX-002", self.loc, Decimal("50000"),
                            batch_no="WO-1", unit="wan_piece")

        with self.assertRaises(ValueError) as cm:
            wms_service.inbound("P-BX-002", self.loc, Decimal("50000"),
                                batch_no="WO-1", unit="个")
        msg = str(cm.exception)
        # 消息要能直接贴给仓管：物料 / 库位 / 已有多少+单位 / 本次单位 / 怎么办
        self.assertIn("P-BX-002", msg)
        self.assertIn(self.loc.code, msg)
        self.assertIn("50000", msg)
        self.assertIn("wan_piece", msg)
        self.assertIn("个", msg)
        self.assertIn("同一库位不允许混单位", msg)

        # 库存没有任何变化：一行、100000 里的 50000、单位仍是 wan_piece
        rows = Inventory.objects.filter(material_code="P-BX-002")
        self.assertEqual(rows.count(), 1, "拒绝之后不许留下第二种单位的库存行")
        self.assertEqual(rows.first().quantity, Decimal("50000"))
        self.assertEqual(rows.first().unit, "wan_piece")
        # 也没有多记一条流水（拒绝必须是整笔，不能"库存没加、流水记了"）
        self.assertEqual(
            StockMovement.objects.filter(material_code="P-BX-002").count(), 1,
            "被拒绝的入库不许留下流水 —— 否则流水与库存从此不同源")

    def test_rejection_only_applies_within_same_batch(self):
        """不同批次可以各是各的单位（本轮的约束粒度是 物料+批次+库位）。

        这一条不是在说"混放没问题"，而是在锁定**约束边界**：
        批次不同 = 两次独立的到货，系统无权替业务判定它们该用同一单位。
        （同一库位上跨批次混单位会被 `reconcile_stock` 的 ③ 列出来。）
        """
        wms_service.inbound("M-1", self.loc, Decimal("10"),
                            batch_no="B1", unit="kg")
        wms_service.inbound("M-1", self.loc, Decimal("3"),
                            batch_no="B2", unit="万个")
        self.assertEqual(Inventory.objects.filter(material_code="M-1").count(), 2)


# ============================================================
# ② 同单位重复入库 → 正常累加
# ============================================================
class InboundSameUnitAccumulatesTests(TestCase):

    def setUp(self):
        self.wh, (self.loc, _) = _setup_wh(code="QA-UOM-WH2")

    def test_same_unit_accumulates(self):
        wms_service.inbound("M-ACC", self.loc, Decimal("100"),
                            batch_no="B1", unit="kg")
        inv = wms_service.inbound("M-ACC", self.loc, Decimal("50.5"),
                                  batch_no="B1", unit="kg")
        self.assertEqual(inv.quantity, Decimal("150.5"))
        self.assertEqual(Inventory.objects.filter(material_code="M-ACC").count(), 1)
        self.assertEqual(
            _net_by_unit(StockMovement.objects.filter(
                material_code="M-ACC", location=self.loc)),
            {"kg": Decimal("150.5")})

    def test_unknown_unit_matches_unknown_unit(self):
        """没给单位 → unknown；再没给一次 → 仍累加在同一行（不新建第二行）。"""
        wms_service.inbound("M-NOU", self.loc, Decimal("5"), batch_no="B1")
        wms_service.inbound("M-NOU", self.loc, Decimal("7"), batch_no="B1")
        rows = Inventory.objects.filter(material_code="M-NOU")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().quantity, Decimal("12"))


# ============================================================
# ③ 空单位落 unknown（不是「个」、不是「piece」）
# ============================================================
class EmptyUnitBecomesUnknownTests(TestCase):

    def setUp(self):
        self.wh, (self.loc, _) = _setup_wh(code="QA-UOM-WH3")

    def test_missing_unit_lands_unknown_not_piece(self):
        wms_service.inbound("M-U", self.loc, Decimal("8"), batch_no="B1")
        inv = Inventory.objects.get(material_code="M-U")
        self.assertEqual(inv.unit, UNIT_UNKNOWN)
        self.assertNotIn(inv.unit, ("个", "piece"),
                         "不许替业务选单位：没填就是 unknown")
        mv = StockMovement.objects.get(material_code="M-U")
        self.assertEqual(mv.unit, UNIT_UNKNOWN,
                         "流水也不许把「个」当未设置")

    def test_legacy_blank_row_is_reused_not_duplicated(self):
        """存量空单位行（现网 loc49/S-BU-101 的形态）不会被当成「个」，
        也不会因为"单位不同"被拒，更不会多出一行。

        这条守的是"空单位行永久留空、无法自愈"那个缺陷：
        归一之后 '' 与 unknown 是同一个单位，下一次入库复用该行并把它写成 unknown。
        """
        legacy = Inventory.objects.create(
            material_code="S-BU-101", location=self.loc,
            quantity=Decimal("50000"), batch_no="WO-1", unit="")
        self.assertEqual(legacy.unit, "unknown",
                         "模型保存时就要把空单位归一（否则唯一键上是两个值）")

        inv = wms_service.inbound("S-BU-101", self.loc, Decimal("2"),
                                  batch_no="WO-1", unit=UNIT_UNKNOWN)
        self.assertEqual(inv.pk, legacy.pk, "复用了同一行，没有新建第二行")
        self.assertEqual(inv.quantity, Decimal("50002"))
        self.assertEqual(Inventory.objects.filter(material_code="S-BU-101").count(), 1)

    def test_unique_constraint_includes_unit(self):
        """唯一键含 unit：同单位重复被拒、不同单位可并存（约束只管各记各的账）。"""
        from django.db import IntegrityError, transaction

        Inventory.objects.create(material_code="M-UNIQ", location=self.loc,
                                 batch_no="B1", quantity=Decimal("1"), unit="kg")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Inventory.objects.create(material_code="M-UNIQ", location=self.loc,
                                         batch_no="B1", quantity=Decimal("2"),
                                         unit="kg")
        # 不同单位在**数据库层**是合法的（防混放是服务层的事，不是约束的事）
        Inventory.objects.create(material_code="M-UNIQ", location=self.loc,
                                 batch_no="B1", quantity=Decimal("3"), unit="万个")


# ============================================================
# ④ 移库：两行共用配对键、按单位净额为 0
# ============================================================
class TransferPairingTests(TestCase):

    def setUp(self):
        self.wh, (self.src, self.dst) = _setup_wh(code="QA-UOM-WH4",
                                                  loc_codes=("TR-A", "TR-B"))
        wms_service.inbound("M-TR", self.src, Decimal("100"),
                            batch_no="B1", unit="万个", operator="qa")

    def test_two_lines_share_ref_no_and_net_to_zero(self):
        wms_service.transfer("M-TR", self.src, self.dst, Decimal("40"),
                             batch_no="B1", operator="qa")

        pair = list(StockMovement.objects.filter(
            material_code="M-TR", ref_type="transfer").order_by("created_at", "id"))
        self.assertEqual(len(pair), 2, "一次移库必须正好两行流水（出 + 入）")

        out, inn = pair
        self.assertEqual(out.mtype, "outbound")
        self.assertEqual(inn.mtype, "inbound")
        # 配对键：**同一个移库单号**，不是物料编码
        self.assertEqual(out.ref_no, inn.ref_no, "两行必须共用同一个移库单号")
        self.assertRegex(out.ref_no, r"^MT-\d{8}-\d{4}$",
                         f"移库单号形状不对：{out.ref_no!r}")
        self.assertNotEqual(out.ref_no, "M-TR", "ref_no 不许填物料编码")
        self.assertEqual(out.ref_type, "transfer")
        self.assertEqual(inn.ref_type, "transfer")

        # 单位一致（修复前出侧 万个、入侧 个）
        self.assertEqual(out.unit, inn.unit, "同一笔移库两行的单位必须一致")
        self.assertEqual(out.unit, "万个")

        # 两侧库存：源 60、目标 40
        self.assertEqual(Inventory.objects.get(
            material_code="M-TR", location=self.src).quantity, Decimal("60"))
        self.assertEqual(Inventory.objects.get(
            material_code="M-TR", location=self.dst).quantity, Decimal("40"))

        # 按单位分组：**这两行**的净额必须是 0（货只是换了地方，账不该变多）
        net = _net_by_unit(pair)
        self.assertEqual(net, {"万个": Decimal("0")},
                         f"移库那一对的净额应该按单位归零，实际 {net}")

    def test_transfer_refuses_when_batch_unspecified_and_units_mixed(self):
        """移出货位混了两种单位（跨批次）且没指定批次 → 拒绝。

        为什么不猜一个：FIFO 会把两种单位的数量加在一起扣，
        而"入侧记一个单位"这句话本身就不成立了。拒绝比猜一个更安全。
        """
        wms_service.inbound("M-TR", self.src, Decimal("7"),
                            batch_no="B2", unit="kg")
        with self.assertRaises(ValueError) as cm:
            wms_service.transfer("M-TR", self.src, self.dst, Decimal("1"),
                                 operator="qa")
        self.assertIn("多个单位", str(cm.exception))
        self.assertIn("万个", str(cm.exception))
        self.assertIn("kg", str(cm.exception))


# ============================================================
# ⑤ 对账命令：干净库上"无差异"；--apply 幂等且不动库存数量
# ============================================================
class ReconcileStockCommandTests(TestCase):

    def setUp(self):
        self.wh, (self.loc, self.dst) = _setup_wh(code="QA-UOM-WH5",
                                                  loc_codes=("RC-A", "RC-B"))

    def _run(self, *args):
        out = StringIO()
        call_command("reconcile_stock", *args, stdout=out)
        return out.getvalue()

    def test_clean_inventory_reports_no_difference(self):
        wms_service.inbound("M-RC", self.loc, Decimal("10"),
                            batch_no="B1", unit="kg", operator="qa")
        text = self._run()
        self.assertIn("无差异", text, text)
        self.assertIn("无（没有可自动判定的单位错误）", text, text)
        self.assertIn("只读报告", text, "默认必须 dry-run")

    def test_dry_run_writes_nothing(self):
        """缺陷形态数据：库存行 kg、流水记成「个」 → 报告出来但不写库。"""
        inv = Inventory.objects.create(material_code="M-BAD", location=self.loc,
                                       batch_no="B1", quantity=Decimal("20"),
                                       unit="kg")
        StockMovement.objects.create(
            movement_no="MV-20260101-9001", mtype="inbound",
            material_code="M-BAD", location=self.loc, quantity=Decimal("20"),
            unit="个", batch_no="B1")
        before = StockMovement.objects.count()
        text = self._run()
        self.assertIn("单位录错", text, text)
        self.assertIn("本方案会改动的行", text, text)
        self.assertEqual(StockMovement.objects.count(), before,
                         "dry-run 不许写库")
        inv.refresh_from_db()
        self.assertEqual(inv.quantity, Decimal("20"))

    def test_apply_adds_correction_pair_and_is_idempotent(self):
        """--apply：补一对 adjust（净 0），库存数量一动不动；重复执行不重复补。"""
        inv = Inventory.objects.create(material_code="M-BAD2", location=self.loc,
                                       batch_no="B1", quantity=Decimal("20"),
                                       unit="kg")
        origin = StockMovement.objects.create(
            movement_no="MV-20260101-9002", mtype="inbound",
            material_code="M-BAD2", location=self.loc, quantity=Decimal("20"),
            unit="个", batch_no="B1", remark="历史入库")

        self._run("--apply")
        corr = list(StockMovement.objects.filter(
            ref_type="unit_correction").order_by("id"))
        self.assertEqual(len(corr), 2, "应补一对（冲销 + 记入）")
        self.assertEqual({c.unit for c in corr}, {"个", "kg"})
        self.assertEqual(sum(Decimal(str(c.quantity)) for c in corr), Decimal("0"),
                         "更正对净额必须为 0 —— 不许改动库存数量")
        self.assertTrue(all(c.mtype == "adjust" for c in corr))
        self.assertTrue(all(c.ref_no == "MV-20260101-9002" for c in corr),
                        "更正流水要指回原流水单号（幂等键 + 可追溯）")

        # 原行：数值不变、备注追加更正标记
        origin.refresh_from_db()
        self.assertEqual(origin.quantity, Decimal("20"))
        self.assertEqual(origin.unit, "个")
        self.assertIn("已更正", origin.remark)
        self.assertIn(corr[0].movement_no, origin.remark)

        # 库存数量与单位都没被改
        inv.refresh_from_db()
        self.assertEqual((inv.quantity, inv.unit), (Decimal("20"), "kg"))

        # 按单位分组求和：个 → 0、kg → 20 = 库存 ✓
        self.assertEqual(
            _net_by_unit(StockMovement.objects.filter(
                material_code="M-BAD2", location=self.loc)),
            {"个": Decimal("0"), "kg": Decimal("20")})

        # 复跑：无差异、不再补第二组
        text = self._run("--apply")
        self.assertEqual(StockMovement.objects.filter(
            ref_type="unit_correction").count(), 2, "重复执行不许补第二遍")
        self.assertIn("无差异", text, text)

    def test_whitelisted_movement_is_not_touched(self):
        """MV-20261017-0049 形态（造数遗留）进白名单：列出来，但不进更正计划。"""
        loc = Location.objects.create(warehouse=self.wh, code="RC-SEED")
        mv = StockMovement.objects.create(
            movement_no="MV-20261017-0049", mtype="inbound",
            material_code="P-LT-001", location=loc, quantity=Decimal("300"),
            unit="wan_piece", batch_no="B20261004", operator="seed",
            remark="初始化库存")
        text = self._run()
        self.assertIn("对账白名单", text, text)
        self.assertIn(mv.movement_no, text)
        self.assertIn("无（没有可自动判定的单位错误）", text, text)
        self._run("--apply")
        mv.refresh_from_db()
        self.assertNotIn("已更正", mv.remark, "白名单里的流水不许被改动")
