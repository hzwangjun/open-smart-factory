from unittest.mock import patch
from django.contrib.auth.models import Permission
from django.test import TestCase
from common.tests import WorldMixin, FLEXO, make_user, make_work_order
from mes.models import ReportRecord, WoStatus
from mes.receipt_applications import create_receipt_application, create_turnover_label
from wms.models import Inventory, StockMovement


class SharedWarehouseTaskScopeTests(WorldMixin, TestCase):
    def setUp(self):
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False)
        self.wo.status = WoStatus.DONE
        self.wo.good_qty = 4
        self.wo.save(update_fields=['status', 'good_qty'])
        ReportRecord.objects.create(work_order=self.wo, qty=4, good_qty=4, scrap_qty=0)
        self.label = create_turnover_label(self.wo.pk, quantity=4)
        with patch('mes.receipt_applications.resolve_receipt_location', return_value=self.loc_finished):
            order = create_receipt_application(self.wo.pk, turnover_label_id=self.label.pk, quantity=4, request_key='scope-test')
        line = order.lines.get()
        self.task = line.tasks.get()
        self.task.to_location = self.loc_finished
        self.task.save(update_fields=['to_location'])
        self.user = make_user('scope-test-user')
        self.user.user_permissions.add(Permission.objects.get(content_type__app_label='wms', codename='add_stockmovement'))
        self.client.force_login(self.user)
        self.url = f'/api/v1/wms/tasks/{self.task.pk}/production-arrival/'
        self.payload = {'label_no': self.label.label_no, 'location_code': self.loc_finished.code}

    def test_empty_scope_hides_shared_task(self):
        response = self.client.get('/api/v1/wms/tasks/')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.task.pk, [row['id'] for row in response.json()['results']])

    def test_empty_scope_cannot_confirm_shared_task(self):
        response = self.client.post(self.url, self.payload)
        self.assertEqual(response.status_code, 404)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'pending')
        self.assertFalse(Inventory.objects.filter(material_code=self.wo.product.code, batch_no=self.wo.wo_no).exists())
        self.assertFalse(StockMovement.objects.filter(material_code=self.wo.product.code, mtype='inbound').exists())

    def test_authorized_workshop_can_confirm_shared_task(self):
        from common.models import UserWorkshop
        UserWorkshop.objects.create(user=self.user, workshop=FLEXO)
        response = self.client.get('/api/v1/wms/tasks/')
        self.assertIn(self.task.pk, [row['id'] for row in response.json()['results']])
        response = self.client.post(self.url, self.payload)
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'done')
        self.assertEqual(Inventory.objects.get(material_code=self.wo.product.code, batch_no=self.wo.wo_no).quantity, 4)
