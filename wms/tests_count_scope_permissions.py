from django.test import TestCase
from common.tests import WorldMixin, FLEXO, make_user
from wms.models import Inventory, StockCount
from wms.services import create_stock_count


class CountScopePermissionsTests(WorldMixin, TestCase):
    def setUp(self):
        for loc in (self.loc_flexo, self.loc_bag, self.loc_finished):
            Inventory.objects.create(location=loc, material_code='QA-SCOPE', quantity=5, unit='kg')
        self.own = create_stock_count(self.wh_flexo)
        self.other = create_stock_count(self.wh_bag)
        self.shared = create_stock_count(self.wh_finished)
        self.own_line = self.own.lines.get()
        self.other_line = self.other.lines.get()
        self.shared_line = self.shared.lines.get()
        self.user = make_user('qa-count-scope', workshops=[FLEXO])
        from django.contrib.auth.models import Permission
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="wms", codename__in=["add_stockcount", "change_stockcount"]))
        self.client.force_login(self.user)

    def _no_scope_user(self, username):
        from django.contrib.auth.models import Permission
        user = make_user(username)
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label='wms',
            codename__in=['add_stockcount', 'change_stockcount']))
        return user

    def test_other_workshop_line_list_and_detail_hidden(self):
        response = self.client.get('/api/v1/wms/stock-count-lines/')
        self.assertEqual(response.status_code, 200)
        ids = [row['id'] for row in response.json()['results']]
        self.assertIn(self.own_line.pk, ids)
        self.assertIn(self.shared_line.pk, ids)
        self.assertNotIn(self.other_line.pk, ids)

    def test_other_workshop_line_detail_hidden(self):
        self.assertEqual(self.client.get(f'/api/v1/wms/stock-count-lines/{self.other_line.pk}/').status_code, 404)

    def test_other_workshop_line_patch_rejected(self):
        response = self.client.patch(f'/api/v1/wms/stock-count-lines/{self.other_line.pk}/', {'counted_qty': '2'}, content_type='application/json')
        self.assertEqual(response.status_code, 404)
        self.other_line.refresh_from_db()
        self.assertIsNone(self.other_line.counted_qty)

    def test_other_workshop_create_rejected(self):
        before = StockCount.objects.count()
        response = self.client.post('/api/v1/wms/stock-counts/', {'warehouse': self.wh_bag.pk}, content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('仓库', response.json()['detail'])
        self.assertEqual(StockCount.objects.count(), before)

    def test_no_scope_shared_line_read_and_patch_rejected(self):
        self.client.force_login(make_user('qa-count-no-scope'))
        response = self.client.get('/api/v1/wms/stock-count-lines/')
        self.assertNotIn(self.shared_line.pk, [row['id'] for row in response.json()['results']])

    def test_no_scope_shared_detail_rejected(self):
        self.client.force_login(make_user('qa-no-scope-detail'))
        self.assertEqual(self.client.get(f'/api/v1/wms/stock-count-lines/{self.shared_line.pk}/').status_code, 404)

    def test_no_scope_shared_patch_rejected(self):
        self.client.force_login(self._no_scope_user('qa-no-scope-patch'))
        response = self.client.patch(f'/api/v1/wms/stock-count-lines/{self.shared_line.pk}/', {'counted_qty': '2'}, content_type='application/json')
        self.assertEqual(response.status_code, 404)
        self.shared_line.refresh_from_db()
        self.assertIsNone(self.shared_line.counted_qty)

    def test_no_scope_shared_create_rejected(self):
        self.client.force_login(self._no_scope_user('qa-no-scope-create'))
        before = StockCount.objects.count()
        response = self.client.post('/api/v1/wms/stock-counts/', {'warehouse': self.wh_finished.pk}, content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('仓库', response.json()['detail'])
        self.assertEqual(StockCount.objects.count(), before)

    def test_authorized_own_and_shared_lines_and_creation(self):
        for line in (self.own_line, self.shared_line):
            self.assertEqual(self.client.get(f'/api/v1/wms/stock-count-lines/{line.pk}/').status_code, 200)
            response = self.client.patch(f'/api/v1/wms/stock-count-lines/{line.pk}/', {'counted_qty': '3'}, content_type='application/json')
            self.assertEqual(response.status_code, 200, response.content[:300])
        for warehouse in (self.wh_flexo, self.wh_finished):
            response = self.client.post('/api/v1/wms/stock-counts/', {'warehouse': warehouse.pk}, content_type='application/json')
            self.assertEqual(response.status_code, 201, response.content[:300])
