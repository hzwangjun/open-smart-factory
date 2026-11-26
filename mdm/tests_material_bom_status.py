from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from mdm.models import Bom, BomHeader, Product


class MaterialBomStatusTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_login(get_user_model().objects.create_superuser('bom-status-admin', '', 'test'))
        self.missing = Product.objects.create(code='STATUS-MISSING', name='演示成品', category='vest')
        self.empty = Product.objects.create(code='STATUS-EMPTY', name='演示半成品', product_type='semi')
        self.present = Product.objects.create(code='STATUS-PRESENT', name='演示多版本成品', category='vest')
        self.raw = Product.objects.create(code='STATUS-RAW', name='演示原料', product_type='raw')
        BomHeader.objects.create(product=self.empty, code='STATUS-E', version='V1')
        BomHeader.objects.create(product=self.present, code='STATUS-P1', version='V1')
        header = BomHeader.objects.create(product=self.present, code='STATUS-P2', version='V2')
        root = Bom.objects.create(header=header, product=self.present, quantity=1, unit='piece')
        Bom.objects.create(header=header, product=self.present, parent=root, quantity=1, unit='kg',
                           material_code=self.raw.code, material_name=self.raw.name)

    def test_list_distinguishes_missing_empty_present_and_not_applicable(self):
        response = self.client.get('/api/v1/mdm/products/', {'type': 'all', 'kw': 'STATUS-'})
        self.assertEqual(response.status_code, 200, response.content)
        rows = {row['code']: row for row in response.json()['results']}
        for product, code, label in (
            (self.missing, 'missing', '未建立 BOM'),
            (self.empty, 'empty', 'BOM 待补明细'),
            (self.present, 'present', '已建立 BOM'),
            (self.raw, 'not_applicable', '不适用'),
        ):
            self.assertEqual((rows[product.code]['bom_status'], rows[product.code]['bom_status_display']),
                             (code, label))

    def test_product_detail_and_serializer_fallback_agree(self):
        from mdm.serializers import ProductSerializer
        response = self.client.get(f'/api/v1/mdm/products/{self.empty.pk}/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['bom_status'], 'empty')
        self.assertEqual(ProductSerializer(self.empty).data['bom_status'], 'empty')
