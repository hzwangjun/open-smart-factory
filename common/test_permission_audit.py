from unittest.mock import patch
from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient
from common.models import PermissionAuditEvent


class PermissionAuditTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('audit_admin', password='valid-pass')
        self.user = User.objects.create_user('audit_target', password='valid-pass')
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_user_change_records_whitelist_and_noop_does_not(self):
        role = Group.objects.create(name='audit-role')
        response = self.client.patch(f'/api/v1/common/users/{self.user.pk}/',
                                     {'role_ids': [role.pk], 'password': 'new-secret-99'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        event = PermissionAuditEvent.objects.get()
        self.assertEqual(event.before['roles'], [])
        self.assertEqual(event.after['roles'], ['audit-role'])
        self.assertNotIn('new-secret-99', str(event.after))
        self.assertNotIn('password', str(event.after))
        response = self.client.patch(f'/api/v1/common/users/{self.user.pk}/', {'email': 'private@example.com'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PermissionAuditEvent.objects.count(), 1)

    def test_failed_audit_rolls_back_user_change(self):
        with patch('common.sysviews._write_permission_audit', side_effect=RuntimeError('audit failed')):
            response = self.client.patch(f'/api/v1/common/users/{self.user.pk}/', {'is_active': False}, format='json')
            self.assertEqual(response.status_code, 500)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertEqual(PermissionAuditEvent.objects.count(), 0)

    def test_role_create_update_delete_and_contract(self):
        response = self.client.post('/api/v1/common/roles/', {'name': 'audit-new', 'menus': [], 'workshops': [], 'perms': []}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        pk = response.data['id']
        response = self.client.patch(f'/api/v1/common/roles/{pk}/', {'menus': ['home']}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        response = self.client.delete(f'/api/v1/common/roles/{pk}/')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(list(PermissionAuditEvent.objects.order_by('id').values_list('action', flat=True)), ['create', 'update', 'delete'])
        response = self.client.get('/api/v1/common/permission-audit/')
        self.assertEqual(response.status_code, 200)
        fields = {'id', 'actor', 'action', 'target_type', 'target_id', 'target_name', 'before', 'after', 'created_at'}
        self.assertEqual(set(response.data[0]), fields)
        self.assertEqual(self.client.post('/api/v1/common/permission-audit/', {}, format='json').status_code, 405)
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.get('/api/v1/common/permission-audit/').status_code, 403)

    def test_department_template_create_update_delete(self):
        from mdm.models import OrgUnit
        OrgUnit.objects.create(code='D-AUDIT', name='审计演示部', kind='dept')
        Group.objects.create(name='audit-role')
        url = '/api/v1/common/dept-templates/D-AUDIT/'
        self.assertEqual(self.client.put(url, {'roles': ['audit-role']}, format='json').status_code, 200)
        self.assertEqual(self.client.put(url, {'roles': []}, format='json').status_code, 200)
        self.assertEqual(self.client.delete(url).status_code, 200)
        self.assertEqual(list(PermissionAuditEvent.objects.order_by('id').values_list('action', flat=True)), ['create', 'update', 'delete'])

    def test_user_create_and_delete(self):
        response = self.client.post('/api/v1/common/users/', {'username': 'created-audit', 'password': 'example-password'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        pk = response.data['id']
        self.assertEqual(self.client.delete(f'/api/v1/common/users/{pk}/').status_code, 204)
        events = list(PermissionAuditEvent.objects.order_by('id'))
        self.assertEqual([e.action for e in events], ['create', 'delete'])
        self.assertNotIn('example-password', str(events[0].after))

    def test_contract_fields_and_route(self):
        from pathlib import Path
        from django.urls import resolve
        contract = (Path(__file__).resolve().parent.parent / 'docs' / 'role_permissions.md').read_text(encoding='utf-8')
        import re
        version = re.match(r'# 角色与权限契约 v(\d+)\.(\d+)', contract)
        self.assertIsNotNone(version, '授权契约首行必须包含可解析版本号')
        self.assertGreaterEqual(tuple(map(int, version.groups())), (1, 6), '授权契约不得低于 v1.6')
        self.assertTrue('/api/v1/common/permission-audit/' in contract, '契约应声明审计端点')
        self.assertEqual(resolve('/api/v1/common/permission-audit/').url_name, 'permission-audit')
        for name in ('id', 'actor', 'action', 'target_type', 'target_id', 'target_name', 'before', 'after', 'created_at'):
            self.assertTrue(f'`{name}`' in contract, f'契约缺少审计字段 {name}')

    def test_filtered_update_can_disable_user(self):
        response = self.client.patch(f'/api/v1/common/users/{self.user.pk}/?is_active=true', {'is_active': False}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertFalse(PermissionAuditEvent.objects.get().after['is_active'])

    def test_list_does_not_silently_truncate(self):
        PermissionAuditEvent.objects.bulk_create([PermissionAuditEvent(actor='a', action='update', target_type='user', target_id=str(i), target_name='x', before={}, after={}) for i in range(205)])
        response = self.client.get('/api/v1/common/permission-audit/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 205)
