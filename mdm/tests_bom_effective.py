"""BOM 有效期区间守卫（2026-11-24 P0 / G5）。

锁四件事，都是 SAP 那条经验指出的"不报错但多算料"：
1. 空区间 = 不限（存量 18 张 BOM 行为不变）；
2. 按 `as_of` 过滤，区间外的版本不被选中；
3. 两版都没填止 → 同一天命中多个 → 报错不猜（不静默挑一个）；
4. 起 > 止 被拒（否则是一个永远不生效的区间）。
"""
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase

from common.tests import FLEXO, WorldMixin, make_work_order
from mdm.bom_lifecycle import production_header
from mdm.models import BomHeader, BomStatus


class BomEffectiveRangeTests(WorldMixin, TestCase):
    def setUp(self):
        super().setUp()
        from mdm.models import Product
        self.product = Product.objects.create(
            code="P-EFF-001", name="有效期测试袋", product_type="finished",
            category="sterilization")
        self.old = BomHeader.objects.create(
            product=self.product, code="BOM-EFF-OLD", version="V1.0",
            status=BomStatus.AUDITED, is_default=False,
            effective_from=date(2026, 10, 1), effective_to=date(2026, 11, 30))
        self.new = BomHeader.objects.create(
            product=self.product, code="BOM-EFF-NEW", version="V2.0",
            status=BomStatus.AUDITED, is_default=False,
            effective_from=date(2026, 12, 1))

    def test_picks_old_version_in_november(self):
        header = production_header(self.product, as_of=date(2026, 11, 15))
        self.assertEqual(header.pk, self.old.pk)

    def test_picks_new_version_in_december(self):
        header = production_header(self.product, as_of=date(2026, 12, 15))
        self.assertEqual(header.pk, self.new.pk)

    def test_no_version_outside_range_raises(self):
        # 2027 年：旧版已截止（11-30），新版无截止（永久）→ 仍应命中新版
        header = production_header(self.product, as_of=date(2027, 6, 1))
        self.assertEqual(header.pk, self.new.pk)
        # 反过来：旧版还没生效的日子（2026-09-01）→ 只有新版"无起始限制"？新版从12-01起
        # 两版都不生效 → 必须报错，不能随便给一张
        with self.assertRaises(ValueError):
            production_header(self.product, as_of=date(2026, 9, 1))

    def test_null_range_means_unlimited(self):
        """存量数据（两字段都空）不受影响 —— 这是"改造不破坏历史"的判据。"""
        from mdm.models import Product
        p = Product.objects.create(code="P-EFF-002", name="无区间袋",
                                   product_type="finished", category="sterilization")
        only = BomHeader.objects.create(product=p, code="BOM-EFF-ONLY", version="V1.0",
                                        status=BomStatus.AUDITED, is_default=True)
        for d in (date(2020, 1, 1), date(2026, 11, 24), date(2030, 12, 31)):
            self.assertEqual(production_header(p, as_of=d).pk, only.pk)

    def test_overlapping_ranges_without_default_raises(self):
        """两版都没填止、都覆盖当天 → 命中多个 → 报错不猜（防双算）。"""
        from mdm.models import Product
        p = Product.objects.create(code="P-EFF-003", name="重叠袋",
                                   product_type="finished", category="sterilization")
        BomHeader.objects.create(product=p, code="BOM-OV-1", version="V1.0",
                                 status=BomStatus.AUDITED, is_default=False)
        BomHeader.objects.create(product=p, code="BOM-OV-2", version="V2.0",
                                 status=BomStatus.AUDITED, is_default=False)
        with self.assertRaises(ValueError) as cm:
            production_header(p, as_of=date(2026, 11, 24))
        self.assertIn("没有唯一的已审核 BOM", str(cm.exception))

    def test_end_before_start_rejected(self):
        bad = BomHeader(product=self.product, code="BOM-BAD", version="V9.0",
                        effective_from=date(2026, 12, 1),
                        effective_to=date(2026, 11, 1))
        with self.assertRaises(ValidationError) as cm:
            bad.clean()
        self.assertIn("effective_to", cm.exception.message_dict)

    def test_workorder_uses_plan_start_date(self):
        """工单按**计划开始日**取版本，不是按"今天"（今天与开工日可能跨月）。"""
        from django.utils import timezone
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                             with_dispatch=False, route=None)
        wo.plan_start = timezone.make_aware(
            timezone.datetime(2026, 12, 20, 8, 0))
        wo.save(update_fields=["plan_start"])
        # 换成本产品的工单不方便，这里直接验日期推导函数
        from mdm.bom_lifecycle import _as_of_from
        self.assertEqual(_as_of_from(wo), date(2026, 12, 20))

    def test_frozen_workorder_ignores_range(self):
        """已冻结工单不受有效期影响（与"改版不重算历史"同一条原则）。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                             with_dispatch=False, route=None)
        # 冻结一张"区间外"的 BOM（用旧版模拟），仍应原样返回
        type(wo).objects.filter(pk=wo.pk).update(bom_header=self.old)
        wo.refresh_from_db()
        header = production_header(self.product, wo, as_of=date(2027, 1, 1))
        self.assertEqual(header.pk, self.old.pk)
