"""批次级浮动换算守卫（2026-11-26，"每卷都要称重"）。

锁三件事：
1. `actual_factor` = 实重 ÷ 卷数 —— 每卷各自不同是**正常**，不是数据错；
2. 没录卷数 → None（不能编一个值出来）；
3. 一卷一批是"逐卷称重"的落地形态：3 卷不同重 = 3 个批次。
"""
from decimal import Decimal

from django.test import TestCase

from mdm.models import MaterialLot


class LotActualFactorTests(TestCase):
    def _lot(self, qty, uom_qty=None, uom_unit=""):
        return MaterialLot(lot_no="L-T", material_code="M-STRAP-T",
                           qty=Decimal(qty), unit="meter",
                           uom_qty=Decimal(uom_qty) if uom_qty else None,
                           uom_unit=uom_unit)

    def test_actual_factor_from_weighing(self):
        """1 卷实称 287.5 kg（米）→ 实际换算率 287.5，而不是主数据的 1000。"""
        lot = self._lot("287.5", "1", "roll")
        self.assertEqual(lot.actual_factor, Decimal("287.5"))

    def test_no_uom_qty_returns_none(self):
        lot = self._lot("287.5")
        self.assertIsNone(lot.actual_factor, "没录卷数就不能编一个换算率")

    def test_multi_roll_lot(self):
        lot = self._lot("862.5", "3", "roll")
        self.assertEqual(lot.actual_factor, Decimal("287.5"))

    def test_each_roll_can_differ(self):
        """逐卷称重：同一物料 3 卷的实重各不相同，各自是独立批次。"""
        lots = [self._lot("280", "1", "roll"),
                self._lot("291.5", "1", "roll"),
                self._lot("287", "1", "roll")]
        factors = [x.actual_factor for x in lots]
        self.assertEqual(factors, [Decimal("280"), Decimal("291.5"), Decimal("287")])
        self.assertEqual(len(set(factors)), 3, "三卷三个不同的实际换算率是正常的")
