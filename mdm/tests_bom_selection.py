"""BOM 选版规则守卫（P2-1，2026-11-20）。

锁四件事（都是"配错会扣错料，但不会报错"的类型）：
1. 规则命中 → 选对 BOM；
2. 无规则命中 → 回落默认逻辑（不改变既有行为）；
3. 同优先级命中多条不同 BOM → 报错不猜；
4. 工单已冻结 → 规则不再改变它（冻结优先）。
"""
from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase

from common.tests import FLEXO, WorldMixin, make_work_order
from mdm.bom_lifecycle import production_header
from mdm.bom_selection import build_context, resolve_bom_header
from mdm.models import BomHeader, BomStatus, BomSelectionRule, Product


class BomSelectionTests(WorldMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.product = Product.objects.create(
            code="P-SEL-001", name="选版测试袋", product_type="finished",
            category="sterilization")
        # 两张已审核 BOM：A 为默认，B 供规则选
        self.a = BomHeader.objects.create(
            product=self.product, code="BOM-SEL-A", version="V1.0",
            status=BomStatus.AUDITED, is_default=True)
        self.b = BomHeader.objects.create(
            product=self.product, code="BOM-SEL-B", version="V2.0",
            status=BomStatus.AUDITED, is_default=False)

    def test_rule_hit_selects_target(self):
        BomSelectionRule.objects.create(
            product=self.product, header=self.b,
            conditions={"customer": "C-SEL"}, priority=10)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                             with_dispatch=False, route=None)
        # 直接构造上下文，绕开订单客户字段（测试只验引擎）
        header = resolve_bom_header(self.product, {"customer": "C-SEL"})
        self.assertEqual(header.pk, self.b.pk)

    def test_no_rule_falls_back_to_default(self):
        self.assertIsNone(resolve_bom_header(self.product, {"customer": "NOPE"}))
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                             with_dispatch=False, route=None)
        self.assertEqual(production_header(self.product, wo).pk, self.a.pk)

    def test_same_priority_conflict_raises(self):
        BomSelectionRule.objects.create(
            product=self.product, header=self.a,
            conditions={"customer": "C-X"}, priority=10)
        BomSelectionRule.objects.create(
            product=self.product, header=self.b,
            conditions={"customer": "C-X"}, priority=10)
        with self.assertRaises(ValueError):
            resolve_bom_header(self.product, {"customer": "C-X"})

    def test_lower_priority_wins(self):
        BomSelectionRule.objects.create(
            product=self.product, header=self.a,
            conditions={"customer": "C-Y"}, priority=50)
        BomSelectionRule.objects.create(
            product=self.product, header=self.b,
            conditions={"customer": "C-Y"}, priority=10)
        self.assertEqual(resolve_bom_header(self.product, {"customer": "C-Y"}).pk,
                         self.b.pk)

    def test_missing_dimension_does_not_match(self):
        """规则要求 grammage，但上下文没有该维度 → 不匹配（不是通配）。"""
        BomSelectionRule.objects.create(
            product=self.product, header=self.b,
            conditions={"grammage": "80"}, priority=10)
        self.assertIsNone(resolve_bom_header(self.product, {"customer": "C-Z"}))

    def test_effective_period_filter(self):
        yesterday = date.today() - timedelta(days=1)
        rule = BomSelectionRule.objects.create(
            product=self.product, header=self.b,
            conditions={"customer": "C-P"}, priority=10,
            effective_from=date.today() + timedelta(days=1))
        # 未来才生效 → 今天不匹配
        self.assertIsNone(resolve_bom_header(self.product, {"customer": "C-P"}))

    def test_inactive_rule_ignored(self):
        BomSelectionRule.objects.create(
            product=self.product, header=self.b,
            conditions={"customer": "C-I"}, priority=10, is_active=False)
        self.assertIsNone(resolve_bom_header(self.product, {"customer": "C-I"}))

    def test_frozen_workorder_wins_over_rule(self):
        """工单已冻结 A，即使有规则指向 B，也不改变它。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                             with_dispatch=False, route=None)
        # 先按默认冻住 A
        frozen = production_header(self.product, wo)
        self.assertEqual(frozen.pk, self.a.pk)
        # 再加一条指向 B 的规则
        BomSelectionRule.objects.create(
            product=self.product, header=self.b,
            conditions={"customer": "C-F"}, priority=1)
        wo.refresh_from_db()
        again = production_header(self.product, wo)
        self.assertEqual(again.pk, self.a.pk, "冻结优先，规则不该改已冻结工单")
