"""多单位换算守卫（2026-11-26）。

锁六件事：
1. 全局倍数（万个↔个、吨↔kg）仍走原逻辑 —— 存量行为不变；
2. 物料级换算率（1 卷=1000 米）生效；
3. **先查物料表、再查全局倍数**（顺序反了会少扣 999 米）；
4. 缺换算率 → 报错，不当 1 处理；
5. `MaterialUom.clean()` 四条校验（含"不能与基本单位同维度"）；
6. `display()` 只用于展示，不影响计算。
"""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from common.uom import (available_units, base_of, convert, display,
                        from_base, to_base)
from mdm.models import MaterialUom, Product


class _P:
    """产品替身：换算服务只用到 unit / pk / code。"""
    def __init__(self, unit, pk=1, code="P-T"):
        self.unit = unit
        self.pk = pk
        self.code = code


class GlobalMultipleTests(SimpleTestCase):
    """倍数换算：不碰数据库（存量行为，`_UNIT_BASE` 那份表）。"""

    def test_wan_piece_to_piece(self):
        p = _P("piece", pk=None)      # pk=None → 不查物料表
        self.assertEqual(to_base("1.5", "wan_piece", p), Decimal("15000"))

    def test_piece_to_wan_piece(self):
        p = _P("wan_piece", pk=None)
        self.assertEqual(to_base("15000", "piece", p), Decimal("1.5"))

    def test_ton_to_kg(self):
        p = _P("kg", pk=None)
        self.assertEqual(to_base("2", "ton", p), Decimal("2000"))

    def test_same_unit_passthrough(self):
        p = _P("kg", pk=None)
        self.assertEqual(to_base("7", "kg", p), Decimal("7"))
        self.assertEqual(to_base("7", "", p), Decimal("7"))

    def test_unknown_cross_dimension_raises(self):
        """卷 → 米 没有换算关系时必须报错，不能当 1 处理。"""
        p = _P("meter", pk=None)
        with self.assertRaises(ValueError) as cm:
            to_base("2", "roll", p)
        self.assertIn("换算关系", str(cm.exception))

    def test_base_of(self):
        self.assertEqual(base_of("wan_piece"), "个")
        self.assertEqual(base_of("piece"), "个")
        self.assertEqual(base_of("roll"), "卷")
        self.assertNotEqual(base_of("roll"), base_of("meter"))


class MaterialUomTests(TestCase):
    def setUp(self):
        self.strap = Product.objects.create(
            code="M-STRAP-T", name="打包带", product_type="packaging", unit="meter")

    def _row(self, unit="roll", factor="1000"):
        return MaterialUom(product=self.strap, unit=unit, factor=Decimal(factor))

    def test_clean_accepts_cross_dimension(self):
        self._row().clean()          # 卷 → 米：不同维度，允许

    def test_clean_rejects_zero_factor(self):
        with self.assertRaises(ValidationError) as cm:
            self._row(factor="0").clean()
        self.assertIn("factor", cm.exception.message_dict)

    def test_clean_rejects_same_unit(self):
        with self.assertRaises(ValidationError) as cm:
            self._row(unit="meter").clean()
        self.assertIn("unit", cm.exception.message_dict)

    def test_clean_rejects_same_dimension(self):
        """base=piece 时配 wan_piece 会被拒 —— 那是全局倍数，不该配换算率。

        这条是本设计的关键守卫：防止同一换算有两条路径（改一处漏一处）。
        """
        p = Product.objects.create(code="P-PC-T", name="袋子", product_type="finished",
                                   category="sterilization", unit="piece")
        bad = MaterialUom(product=p, unit="wan_piece", factor=Decimal("10000"))
        with self.assertRaises(ValidationError) as cm:
            bad.clean()
        self.assertIn("同一维度", str(cm.exception.message_dict["unit"]))

    def test_to_base_uses_material_factor(self):
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"))
        self.assertEqual(to_base("2", "roll", self.strap), Decimal("2000"))

    def test_material_factor_wins_over_global(self):
        """物料表优先：卷→米 若被全局的 roll(factor1) 抢先，会算成 2 而不是 2000。"""
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"))
        self.assertEqual(to_base("2", "roll", self.strap), Decimal("2000"))
        self.assertEqual(from_base(Decimal("2000"), self.strap, "roll"), Decimal("2"))

    def test_inactive_row_ignored(self):
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"), is_active=False)
        with self.assertRaises(ValueError):
            to_base("2", "roll", self.strap)

    def test_available_units_lists_base_first(self):
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"))
        units = available_units(self.strap)
        self.assertEqual(units[0], "meter")
        self.assertIn("roll", units)

    def test_convert_between_two_alternatives(self):
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"))
        MaterialUom.objects.create(product=self.strap, unit="ton",
                                   factor=Decimal("500000"))
        # 1 吨 = 500000 米 = 500 卷
        self.assertEqual(convert("1", "ton", "roll", self.strap), Decimal("500"))

    def test_display_appends_alternative(self):
        MaterialUom.objects.create(product=self.strap, unit="roll",
                                   factor=Decimal("1000"))
        text = display(Decimal("1500"), self.strap)
        self.assertIn("米", text)
        self.assertIn("卷", text, "有替代单位时应附在后面，方便现场核对")
