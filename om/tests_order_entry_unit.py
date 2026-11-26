"""销售订单录入单位守卫（2026-11-26 多单位）。

锁四件事：
1. 客户按替代单位（卷）下单 → `total_qty` 折成**基本单位**存储（否则与工单
   计划量比较时一边卷一边米，2 卷"超过"2000 米，转单永远被拦）；
2. `entry_unit` 记下客户选的单位（只影响显示）；
3. 不传 entry_unit → 原样，存量行为不变；
4. 传了未配置的替代单位 → 报错（不能静默当基本单位存）。
"""
from decimal import Decimal

from django.test import TestCase

from mdm.models import MaterialUom, Product
from om.models import Customer, SalesOrder
from om.serializers import SalesOrderSerializer


class SalesOrderEntryUnitTests(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(code="C-UOM", name="单位测试客户")
        self.product = Product.objects.create(
            code="M-STRAP-SO", name="打包带", product_type="packaging", unit="meter")
        MaterialUom.objects.create(product=self.product, unit="roll",
                                   factor=Decimal("1000"))

    def _payload(self, **kw):
        base = {"customer": self.customer.pk, "product": self.product.pk,
                "total_qty": Decimal("2"), "delivery_date": "2026-12-31"}
        base.update(kw)
        return base

    def _save(self, **kw):
        s = SalesOrderSerializer(data=self._payload(**kw))
        s.is_valid(raise_exception=False)
        return s

    def test_alternative_unit_converted_to_base(self):
        s = self._save(entry_unit="roll")
        self.assertTrue(s.is_valid(), s.errors)
        order = s.save()
        self.assertEqual(order.total_qty, Decimal("2000"),
                         "2 卷必须折成 2000 米存储")
        self.assertEqual(order.unit, "meter", "订单单位恒为基本单位")
        self.assertEqual(order.entry_unit, "roll", "录入单位要记下来供显示")

    def test_without_entry_unit_keeps_raw(self):
        """不传 entry_unit：原样，存量调用方零影响。"""
        s = self._save()
        self.assertTrue(s.is_valid(), s.errors)
        order = s.save()
        self.assertEqual(order.total_qty, Decimal("2"))

    def test_base_unit_as_entry_unit_is_noop(self):
        s = self._save(entry_unit="meter")
        self.assertTrue(s.is_valid(), s.errors)
        order = s.save()
        self.assertEqual(order.total_qty, Decimal("2"))

    def test_unknown_entry_unit_rejected(self):
        """没配换算率的单位必须报错 —— 静默按基本单位存会让数量凭空错。"""
        s = self._save(entry_unit="ton")
        self.assertFalse(s.is_valid())
        self.assertIn("entry_unit", s.errors)
        self.assertIn("可用单位", str(s.errors["entry_unit"]))

    def test_max_deliverable_uses_base_unit(self):
        """关键判据：折成基本单位后，超交上限与工单计划量同口径可比。"""
        s = self._save(entry_unit="roll")
        s.is_valid()
        order = s.save()
        # 2 卷 = 2000 米；超交率 0 → 上限 2000（不是 2）
        self.assertEqual(order.max_deliverable_qty, Decimal("2000"))
