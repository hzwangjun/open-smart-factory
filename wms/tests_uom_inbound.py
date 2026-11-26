"""入库换算与双单位显示守卫（2026-11-26 多单位 P1）。

锁四件事：
1. 按替代单位收货 → 库存按**基本单位**落库（否则账面差 1000 倍）；
2. 单位相同 → 原样（绝大多数情况，零开销）；
3. 无物料档案（原料身份是字符串）→ 原样，不强行换算；
4. 单位不同且**没配换算率** → 报错，不当 1 处理。
"""
from decimal import Decimal

from django.test import TestCase

from common.uom import display
from mdm.models import MaterialUom, Product
from wms.services import _inventory_qty


class InventoryQtyTests(TestCase):
    def setUp(self):
        self.strap = Product.objects.create(
            code="M-STRAP-INV", name="打包带", product_type="packaging", unit="meter")

    def test_same_unit_passthrough(self):
        qty, unit = _inventory_qty("M-STRAP-INV", Decimal("300"), "meter")
        self.assertEqual((qty, unit), (Decimal("300"), "meter"))

    def test_alternative_unit_converted_to_base(self):
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"))
        qty, unit = _inventory_qty("M-STRAP-INV", Decimal("2"), "roll")
        self.assertEqual(qty, Decimal("2000"))
        self.assertEqual(unit, "meter", "库存必须落在基本单位上")

    def test_no_product_keeps_original(self):
        """原料身份是 material_code 字符串、没有档案 → 原样，不换算。"""
        qty, unit = _inventory_qty("NO-SUCH-MATERIAL", Decimal("5"), "roll")
        self.assertEqual((qty, unit), (Decimal("5"), "roll"))

    def test_unconvertible_raises(self):
        with self.assertRaises(ValueError) as cm:
            _inventory_qty("M-STRAP-INV", Decimal("2"), "roll")
        self.assertIn("换算关系", str(cm.exception))


class DisplayTests(TestCase):
    def setUp(self):
        self.strap = Product.objects.create(
            code="M-STRAP-DSP", name="打包带", product_type="packaging", unit="meter")

    def test_display_without_alternative(self):
        text = display(Decimal("1015.05"), self.strap)
        self.assertIn("米", text)
        self.assertNotIn("（", text, "没有替代单位时不该出现括号")

    def test_display_with_alternative(self):
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"))
        text = display(Decimal("2000"), self.strap)
        self.assertIn("2,000", text)
        self.assertIn("2 卷", text)

    def test_display_trims_trailing_zeros(self):
        """不能显示 "3090.600" —— 现场会以为是精度声明。"""
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"))
        text = display(Decimal("3090.600"), self.strap)
        self.assertIn("3090.6", text)
        self.assertNotIn("3090.600", text)

    def test_small_alternative_not_shown(self):
        """换算后 <1 的替代单位不展示（"0.02 卷"是干扰噪声）。"""
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("100000"))
        text = display(Decimal("2000"), self.strap)
        self.assertNotIn("卷", text)
