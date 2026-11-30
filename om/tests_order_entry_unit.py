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

    def test_error_message_does_not_send_user_to_impossible_uom_config(self):
        """报错文案必须可执行（约束37）：米 vs 万个不同维度，不能让用户去配换算。"""
        # 本测试产品基本单位是 meter；配一个不同维度的 ton（kg 维度）触发报错。
        s = self._save(entry_unit="ton")
        self.assertFalse(s.is_valid())
        msg = str(s.errors["entry_unit"])
        self.assertNotIn("配置单位换算", msg, "不能让用户去做配不出来的换算")
        self.assertIn("不同维度", msg)
        self.assertIn("米", msg, "要说出该产品的基本单位")

    def test_choices_publish_product_available_units(self):
        """/mdm/choices 必须把每个产品的可用单位下发，前端才能联动下单单位。"""
        from rest_framework.test import APIClient
        from django.contrib.auth.models import User
        from mdm.models import Product, MaterialUom

        # /mdm/choices 默认只下发成品；setUp 的产品是 packaging，这里另造一个成品。
        fin = Product.objects.create(code="M-UOM-FIN", name="成品单位测试", unit="meter",
                                     product_type="finished", category="ziplock")
        MaterialUom.objects.create(product=fin, unit="roll", factor=Decimal("1000"))
        u = User.objects.create_user("uom_choices_user")
        c = APIClient(); c.force_authenticate(u)
        rows = c.get("/api/v1/mdm/choices").json()["products"]
        hit = next(r for r in rows if r["code"] == fin.code)
        # 基本单位 + 已配的 roll；没有 ton。
        self.assertEqual(set(hit["available_units"]), {"meter", "roll"})

    def test_max_deliverable_uses_base_unit(self):
        """关键判据：折成基本单位后，超交上限与工单计划量同口径可比。"""
        s = self._save(entry_unit="roll")
        s.is_valid()
        order = s.save()
        # 2 卷 = 2000 米；超交率 0 → 上限 2000（不是 2）
        self.assertEqual(order.max_deliverable_qty, Decimal("2000"))
