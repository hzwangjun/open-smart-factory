"""BOM 用途守卫（P1 / G5b，2026-11-24）。

锁三件事：
1. 默认用途 production —— 存量 18 张 BOM 行为不变；
2. 选版只认生产用途：成本/工程 BOM 不参与投料（混进来会悄悄影响扣料）；
3. 同产品同版本可以各有一张（唯一键含 usage），否则用途字段没法用。
"""
from datetime import date

from django.db import IntegrityError, transaction
from django.test import TestCase

from common.tests import WorldMixin
from mdm.bom_lifecycle import production_header
from mdm.models import BomHeader, BomStatus, BomUsage, Product


class BomUsageTests(WorldMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.product = Product.objects.create(
            code="P-USE-001", name="用途测试袋", product_type="finished",
            category="sterilization")

    def test_default_usage_is_production(self):
        h = BomHeader.objects.create(product=self.product, code="BOM-USE-1",
                                     version="V1.0", status=BomStatus.AUDITED)
        self.assertEqual(h.usage, BomUsage.PRODUCTION)

    def test_same_version_different_usage_allowed(self):
        """唯一键含 usage：生产 V1.0 与成本 V1.0 可以共存。"""
        BomHeader.objects.create(product=self.product, code="BOM-USE-P",
                                 version="V1.0", status=BomStatus.AUDITED,
                                 usage=BomUsage.PRODUCTION)
        BomHeader.objects.create(product=self.product, code="BOM-USE-C",
                                 version="V1.0", status=BomStatus.AUDITED,
                                 usage=BomUsage.COSTING)
        self.assertEqual(BomHeader.objects.filter(product=self.product).count(), 2)

    def test_same_version_same_usage_rejected(self):
        BomHeader.objects.create(product=self.product, code="BOM-DUP-1",
                                 version="V1.0", status=BomStatus.AUDITED)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BomHeader.objects.create(product=self.product, code="BOM-DUP-2",
                                     version="V1.0", status=BomStatus.AUDITED)

    def test_costing_bom_not_used_for_production(self):
        """只有成本 BOM 时，选版必须报错 —— 绝不能拿成本口径去扣料。"""
        BomHeader.objects.create(product=self.product, code="BOM-COST-ONLY",
                                 version="V1.0", status=BomStatus.AUDITED,
                                 usage=BomUsage.COSTING, is_default=False)
        with self.assertRaises(ValueError):
            production_header(self.product, as_of=date(2026, 11, 24))

    def test_production_bom_preferred_over_costing(self):
        BomHeader.objects.create(product=self.product, code="BOM-PROD",
                                 version="V1.0", status=BomStatus.AUDITED,
                                 usage=BomUsage.PRODUCTION)
        BomHeader.objects.create(product=self.product, code="BOM-ENG",
                                 version="V1.0", status=BomStatus.AUDITED,
                                 usage=BomUsage.ENGINEERING)
        header = production_header(self.product, as_of=date(2026, 11, 24))
        self.assertEqual(header.usage, BomUsage.PRODUCTION)
