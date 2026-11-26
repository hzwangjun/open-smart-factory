"""选版特性守卫（P0 / G1，2026-11-24）。

锁四件事：
1. `source` 路径解析正确（含 dict 下钻：product.attributes.grammage）；
2. 新增一个特性 → 上下文多一个键 → 规则能命中（**这就是"0 代码加维度"的验收**）；
3. `source` 根不在白名单 → 被拒（防"把执行权放进数据库"）；
4. 特性表为空 → 回落 legacy 三条（保证迁移窗口内行为不变）。
"""
from datetime import date
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from mdm.bom_selection import (ROOT_RESOLVERS, _normalize, build_context,
                               resolve_source)
from mdm.models import Characteristic


class _Obj:
    """轻量桩：模拟工单→订单→客户、产品→属性。"""
    def __init__(self, **kw):
        self.__dict__.update(kw)


class ResolveSourceTests(SimpleTestCase):
    def test_dict_down_drill(self):
        product = _Obj(attributes={"grammage": "80", "thickness": "0.03"})
        self.assertEqual(resolve_source("product.attributes.grammage",
                                        product=product), "80")
        self.assertEqual(resolve_source("product.attributes.thickness",
                                        product=product), "0.03")

    def test_order_customer_code(self):
        wo = _Obj(sales_order=_Obj(customer=_Obj(code="C-001")))
        self.assertEqual(resolve_source("order.customer.code", work_order=wo), "C-001")

    def test_missing_path_returns_none_not_raise(self):
        """取不到是常态（没选方案就没有工厂），不能抛异常让选版崩掉。"""
        wo = _Obj(sales_order=None, production_plan=None)
        self.assertIsNone(resolve_source("plan.plant.code", work_order=wo))
        self.assertIsNone(resolve_source("order.customer.code", work_order=wo))
        self.assertIsNone(resolve_source("nope.x", work_order=wo))

    def test_bad_root_returns_none(self):
        self.assertIsNone(resolve_source("eval.__class__", work_order=_Obj()))

    def test_normalize(self):
        self.assertIsNone(_normalize(None))
        self.assertIsNone(_normalize(""))
        self.assertEqual(_normalize(80), "80")
        self.assertEqual(_normalize(True), "true")
        self.assertEqual(_normalize(date(2026, 12, 1)), "2026-12-01")


class CharacteristicModelTests(TestCase):
    def test_bad_source_root_rejected(self):
        """根不在白名单 → clean() 拒绝。白名单是安全边界，不是配置项。"""
        bad = Characteristic(code="x1", name="坏路径", source="os.system")
        with self.assertRaises(ValidationError) as cm:
            bad.clean()
        self.assertIn("source", cm.exception.message_dict)

    def test_good_source_accepted(self):
        ok = Characteristic(code="thickness", name="厚度",
                            source="product.attributes.thickness")
        ok.clean()  # 不抛

    def test_select_requires_options(self):
        bad = Characteristic(code="x2", name="枚举", data_type="select",
                             source="product.attributes.x")
        with self.assertRaises(ValidationError) as cm:
            bad.clean()
        self.assertIn("options", cm.exception.message_dict)


class BuildContextByCharacteristicTests(TestCase):
    """核心验收：加一条特性 = 多一个维度，不改代码。"""

    def test_seed_characteristics_present(self):
        """迁移种入的四条必须在（存量规则键 customer/grammage/plant 不能改名）。"""
        codes = set(Characteristic.objects.values_list("code", flat=True))
        for c in ("customer", "grammage", "plant", "order_date"):
            self.assertIn(c, codes, f"迁移未种入 {c}，存量规则会静默失配")

    def test_new_dimension_works_without_code_change(self):
        """新增厚度维度 → 只加一行数据 → 上下文自动多出 thickness。"""
        Characteristic.objects.update_or_create(
            code="thickness", defaults={
                "name": "厚度", "data_type": "number",
                "source": "product.attributes.thickness", "is_active": True})
        product = _Obj(attributes={"thickness": "0.03"})
        ctx = build_context(work_order=None, product=product)
        self.assertEqual(ctx.get("thickness"), "0.03")

    def test_inactive_characteristic_ignored(self):
        Characteristic.objects.update_or_create(
            code="thickness", defaults={
                "name": "厚度", "source": "product.attributes.thickness",
                "is_active": False})
        product = _Obj(attributes={"thickness": "0.03"})
        ctx = build_context(work_order=None, product=product)
        self.assertNotIn("thickness", ctx)

    def test_empty_table_falls_back_to_legacy(self):
        """特性表为空（全新库）→ 回落旧三条，行为不变。"""
        wo = _Obj(sales_order=_Obj(customer=_Obj(code="C-9")),
                  production_plan=_Obj(plant=_Obj(code="S-A")),
                  product=_Obj(attributes={"grammage": "70"}))
        with patch("mdm.models.Characteristic.objects") as mgr:
            mgr.filter.return_value = []
            ctx = build_context(work_order=wo)
        self.assertEqual(ctx.get("customer"), "C-9")
        self.assertEqual(ctx.get("plant"), "S-A")
        self.assertEqual(ctx.get("grammage"), "70")
