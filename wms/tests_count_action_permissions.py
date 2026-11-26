from django.contrib.auth.models import Permission
from django.test import TestCase
from common.tests import WorldMixin, FLEXO, make_user
from wms.models import Inventory, StockCount, StockMovement
from wms.services import create_stock_count, start_stock_count, record_count_line, finish_stock_count


class CountActionPermissionTests(WorldMixin, TestCase):
    def setUp(self):
        Inventory.objects.create(location=self.loc_flexo, material_code='QA-PERM', quantity=5, unit='kg')
        self.count = create_stock_count(self.wh_flexo)
        self.line = self.count.lines.get()
        self.user = make_user('qa-count-action', workshops=[FLEXO])
        self.client.force_login(self.user)
        self.base = f'/api/v1/wms/stock-counts/{self.count.pk}/'

    def grant(self, *codes):
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='wms', codename__in=codes))
        self.user = type(self.user).objects.get(pk=self.user.pk)
        self.client.force_login(self.user)

    def test_create_requires_add(self):
        before = StockCount.objects.count()
        url = '/api/v1/wms/stock-counts/'
        self.assertEqual(self.client.post(url, {'warehouse': self.wh_flexo.pk}).status_code, 403)
        self.assertEqual(StockCount.objects.count(), before)
        self.grant('add_stockcount')
        self.assertEqual(self.client.post(url, {'warehouse': self.wh_flexo.pk}).status_code, 201)

    def test_start_finish_and_line_require_change(self):
        self.assertEqual(self.client.patch(self.base, {'remark': 'test'}, content_type='application/json').status_code, 403)
        self.assertEqual(self.client.post(self.base + 'start/').status_code, 403)
        url = f'/api/v1/wms/stock-count-lines/{self.line.pk}/'
        self.assertEqual(self.client.patch(url, {'counted_qty': 3}, content_type='application/json').status_code, 403)
        self.assertEqual(self.client.post(self.base + 'finish/').status_code, 403)
        self.count.refresh_from_db(); self.line.refresh_from_db()
        self.assertEqual(self.count.status, 'draft'); self.assertIsNone(self.line.counted_qty)
        self.grant('change_stockcount')
        self.assertEqual(self.client.patch(self.base, {'remark': 'test'}, content_type='application/json').status_code, 200)
        self.assertEqual(self.client.post(self.base + 'start/').status_code, 200)
        self.assertEqual(self.client.patch(url, {'counted_qty': 3}, content_type='application/json').status_code, 200)
        self.assertEqual(self.client.post(self.base + 'finish/').status_code, 200)

    def test_post_requires_both_permissions(self):
        start_stock_count(self.count)
        record_count_line(self.line, 3)
        finish_stock_count(self.count)
        before = StockMovement.objects.count()
        self.grant('add_stockmovement')
        self.assertEqual(self.client.post(self.base + 'post/').status_code, 403)
        self.user.user_permissions.clear()
        self.user = type(self.user).objects.get(pk=self.user.pk)
        self.client.force_login(self.user)
        self.grant('change_stockcount')
        self.assertEqual(self.client.post(self.base + 'post/').status_code, 403)
        self.count.refresh_from_db()
        self.assertEqual(self.count.status, 'review')
        self.assertEqual(StockMovement.objects.count(), before)
        self.assertEqual(Inventory.objects.get(location=self.loc_flexo, material_code='QA-PERM').quantity, 5)
        self.grant('add_stockmovement')
        response = self.client.post(self.base + 'post/')
        self.assertEqual(response.status_code, 200, response.content[:400])
        self.assertEqual(Inventory.objects.get(location=self.loc_flexo, material_code='QA-PERM').quantity, 3)
        self.assertEqual(StockMovement.objects.count(), before + 1)

    def test_action_hints_follow_state_and_permissions(self):
        def actions():
            return self.client.get(self.base).json()["actions"]
        self.assertEqual(actions(), {"start": False, "finish": False, "post": False, "edit_lines": False})
        self.grant("change_stockcount")
        self.assertEqual(actions(), {"start": True, "finish": False, "post": False, "edit_lines": True})
        start_stock_count(self.count)
        self.count.refresh_from_db()
        self.assertFalse(actions()["finish"])
        record_count_line(self.line, 3)
        self.assertTrue(actions()["finish"])
        finish_stock_count(self.count)
        self.assertFalse(actions()["post"])
        self.grant("add_stockmovement")
        self.assertTrue(actions()["post"])
        self.assertEqual(self.client.post(self.base + "post/").status_code, 200)
        self.assertEqual(actions(), {"start": False, "finish": False, "post": False, "edit_lines": False})
