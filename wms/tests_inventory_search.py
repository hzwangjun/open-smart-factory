from django.test import TestCase
from common.tests import WorldMixin, FLEXO, make_user
from wms.models import Inventory

class InventorySearchTests(WorldMixin, TestCase):
    def setUp(self):
        self.user = make_user('inventory_search', superuser=True)
        self.client.force_login(self.user)
        self.first = Inventory.objects.create(material_code='S-INK-001', material_name='绿色油墨', batch_no='LOT-ABC', location=self.loc_flexo, quantity=5, unit='kg')
        self.second = Inventory.objects.create(material_code='S-FILM-002', material_name='透明薄膜', batch_no='LOT-XYZ', location=self.loc_bag, quantity=3, unit='kg')

    def test_keyword_matches_visible_columns_and_excludes_other_inventory(self):
        for keyword in ('INK-001', '绿色油墨', 'LOT-ABC', self.loc_flexo.code):
            with self.subTest(keyword=keyword):
                response = self.client.get('/api/v1/wms/inventories/', {'kw': keyword})
                self.assertEqual(response.status_code, 200)
                ids = {row['id'] for row in response.json()['results']}
                self.assertIn(self.first.id, ids)
                self.assertNotIn(self.second.id, ids)

    def test_empty_keyword_and_existing_material_filter(self):
        response = self.client.get('/api/v1/wms/inventories/', {'kw': '', 'material_code': 'S-FILM'})
        self.assertEqual([x['id'] for x in response.json()['results']], [self.second.id])

    def test_keyword_keeps_workshop_scope(self):
        user = make_user('search_director', role='车间主任', workshops=(FLEXO,))
        self.client.force_login(user)
        response = self.client.get('/api/v1/wms/inventories/', {'kw': 'LOT-'})
        ids = {row['id'] for row in response.json()['results']}
        self.assertIn(self.first.id, ids)
        self.assertNotIn(self.second.id, ids)
