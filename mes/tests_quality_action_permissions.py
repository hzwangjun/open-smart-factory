from django.contrib.auth.models import Permission
from django.test import TestCase
from common.tests import WorldMixin, make_user, make_work_order, FLEXO, BAG
from dashboard.roles import sync_roles
from mes.models import QualityRecord


class QualityActionPermissionsTests(WorldMixin, TestCase):
    def setUp(self):
        sync_roles()
        self.user = make_user('qc_action_test', workshops=[FLEXO])
        self.client.force_login(self.user)
        self.own = make_work_order(self.order_flexo, FLEXO, plan_qty='100', wo_no='QA-ACTION-OWN')
        self.other = make_work_order(self.order_bag, BAG, plan_qty='100', wo_no='QA-ACTION-OTHER')
        self.record = QualityRecord.objects.create(work_order=self.own, qc_type='ipqc', result='pass', qty_checked=10, inspector='原检验员')
        self.hidden = QualityRecord.objects.create(work_order=self.other, qc_type='ipqc', result='pass', qty_checked=10)

    def grant(self, *codes):
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='mes', codename__in=codes))
        self.user = type(self.user).objects.get(pk=self.user.pk)
        self.client.force_login(self.user)

    def post_record(self, wo):
        return self.client.post('/api/v1/mes/quality-records/', {'work_order': wo.pk, 'qc_type':'ipqc', 'result':'pass', 'qty_checked':'1'}, content_type='application/json')

    def test_unprivileged_create_denied(self):
        r = self.post_record(self.own)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(QualityRecord.objects.filter(work_order=self.own).count(), 1)

    def test_unprivileged_modify_denied(self):
        r = self.client.patch(f'/api/v1/mes/quality-records/{self.record.pk}/', {'inspector':'无权用户'}, content_type='application/json')
        self.assertEqual(r.status_code, 403)
        self.record.refresh_from_db()
        self.assertEqual(self.record.inspector, '原检验员')

    def test_unprivileged_delete_denied(self):
        r = self.client.delete(f'/api/v1/mes/quality-records/{self.record.pk}/')
        self.assertEqual(r.status_code, 403)
        self.assertTrue(QualityRecord.objects.filter(pk=self.record.pk).exists())

    def test_authorized_actions_on_own_workshop(self):
        self.grant('add_qualityrecord', 'change_qualityrecord', 'delete_qualityrecord')
        self.assertEqual(self.post_record(self.own).status_code, 201)
        self.assertEqual(self.client.patch(f'/api/v1/mes/quality-records/{self.record.pk}/', {'inspector':'授权人员'}, content_type='application/json').status_code, 200)
        self.assertEqual(self.client.delete(f'/api/v1/mes/quality-records/{self.record.pk}/').status_code, 204)

    def test_authorized_cross_workshop_rejected(self):
        self.grant('add_qualityrecord', 'change_qualityrecord', 'delete_qualityrecord')
        self.assertIn(self.post_record(self.other).status_code, (400, 403, 404))
        self.assertEqual(self.client.patch(f'/api/v1/mes/quality-records/{self.hidden.pk}/', {'inspector':'越权人员'}, content_type='application/json').status_code, 404)
        self.assertEqual(self.client.delete(f'/api/v1/mes/quality-records/{self.hidden.pk}/').status_code, 404)
        self.hidden.refresh_from_db()
        self.assertNotEqual(self.hidden.inspector, '越权人员')
