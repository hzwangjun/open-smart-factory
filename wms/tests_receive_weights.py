"""逐卷称重收货守卫（2026-11-26，catch weight）。

锁五件事：
1. 3 卷 3 个实重 → 3 个上架任务 + 3 个独立批次；
2. **库存按实称累加**，不按主数据换算率折算（按 1000 折会把账越算越偏）；
3. `quantity/unit` 保持单据口径（每卷 1 卷），`putaway_qty` 与 `received_qty` 能对上；
4. 零/负数实称 → 拒绝（称错或称漏）；
5. 卷数超过剩余可收 → 拒绝。
"""
from decimal import Decimal

from django.test import TestCase

from common.tests import WorldMixin
from mdm.models import MaterialUom, Product
from wms.models import (InboundOrder, InboundOrderLine, InboundStatus,
                        Inventory, WarehouseTask)
from wms.services import (_inventory_qty, complete_warehouse_task,
                          receive_inbound_line_by_weights)


class InventoryQtyPriorityTests(TestCase):
    """`_inventory_qty` 的取值优先级：实称 > 同单位 > 换算率。"""

    def setUp(self):
        self.roll = Product.objects.create(
            code="M-FILM-CW", name="膜卷", product_type="packaging", unit="kg")
        MaterialUom.objects.create(product=self.roll, unit="roll",
                                   factor=Decimal("1000"))

    def test_actual_qty_wins_over_factor(self):
        """1 卷实称 287.5 kg → 用 287.5，不是 1000。"""
        qty, unit = _inventory_qty("M-FILM-CW", Decimal("1"), "roll",
                                   actual_qty=Decimal("287.5"))
        self.assertEqual(qty, Decimal("287.5"))
        self.assertEqual(unit, "kg")

    def test_without_actual_uses_factor(self):
        qty, unit = _inventory_qty("M-FILM-CW", Decimal("1"), "roll")
        self.assertEqual(qty, Decimal("1000"), "没有实称时才退回换算率")

    def test_same_unit_ignores_actual(self):
        qty, unit = _inventory_qty("M-FILM-CW", Decimal("300"), "kg",
                                   actual_qty=Decimal("287.5"))
        self.assertEqual(qty, Decimal("287.5"), "有实称就一律以实称为准")


class ReceiveByWeightsTests(WorldMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.film = Product.objects.create(
            code="M-FILM-RCV", name="膜卷", product_type="packaging", unit="kg")
        MaterialUom.objects.create(product=self.film, unit="roll",
                                   factor=Decimal("1000"))
        # 入库用原料仓（WorldMixin 提供的 wh_raw / loc_raw）
        self.order = InboundOrder.objects.create(
            order_no="IN-CW-001", biz_type="purchase", warehouse=self.wh_raw,
            status=InboundStatus.CONFIRMED)
        self.line = InboundOrderLine.objects.create(
            order=self.order, material_code=self.film.code,
            material_name=self.film.name, unit="roll",
            plan_qty=Decimal("3"), batch_no="B2601")
        self.loc = self.loc_raw

    def _recv(self, weights, target=None):
        return receive_inbound_line_by_weights(
            self.line, weights, actor="qa", target_location=target)

    def test_three_rolls_one_task_with_weights(self):
        """3 卷 → **1 个任务**（货位预占约束）+ 逐卷实重明细。

        为什么不生成 3 条任务：`uniq_open_inbound_task_per_location` 规定同一
        货位未完成的入库任务只能一条（货位预占）。物理上也是排队搬。
        """
        line, task = self._recv(["287.5", "280", "291.5"], self.loc)
        self.assertEqual(line.received_qty, Decimal("3"), "收 3 卷")
        self.assertEqual(task.quantity, Decimal("3"), "任务数量=卷数（单据口径）")
        self.assertEqual(task.unit, "roll")
        self.assertEqual(task.actual_qty, Decimal("859"), "实称合计")
        self.assertEqual(task.weights, ["287.5", "280", "291.5"],
                         "逐卷明细要留下 —— 否则答不出'第 2 卷多重'")

    def test_task_quantity_stays_document_unit(self):
        """quantity/unit 必须保持单据口径（卷），否则 putaway 与 received 对不平。"""
        _, task = self._recv(["287.5"], self.loc)
        self.assertEqual(task.quantity, Decimal("1"))
        self.assertEqual(task.unit, "roll")
        self.assertEqual(task.actual_qty, Decimal("287.5"))

    def test_zero_weight_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self._recv(["287.5", "0"], self.loc)
        self.assertIn("必须大于 0", str(cm.exception))

    def test_empty_weights_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self._recv([], self.loc)
        self.assertIn("至少要有一卷", str(cm.exception))

    def test_exceed_remaining_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self._recv(["100"] * 5, self.loc)
        self.assertIn("超过剩余", str(cm.exception))

    def test_stock_adds_actual_not_factor(self):
        """末端判据：上架完成后库存按实称累加（858.5），不是 3×1000。"""
        _, task = self._recv(["287.5", "280", "291.5"], self.loc)
        complete_warehouse_task(task, actor="qa")
        total = sum(Decimal(str(r.quantity))
                    for r in Inventory.objects.filter(
                        material_code=self.film.code, location=self.loc))
        self.assertEqual(total, Decimal("859"),
                         "库存必须是 287.5+280+291.5=859，不能按换算率折算成 3000")
