import json
from unittest.mock import patch
from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient
from common.models import PermissionAuditEvent


class PasswordAuditTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_superuser('pwd_audit_admin', password='initial-pass')
        self.user = User.objects.create_user('pwd_audit_user', password='initial-pass')
        self.client.force_authenticate(self.admin)
        self.url = f'/api/v1/common/users/{self.user.pk}/'

    def assert_no_secrets(self, event, *secrets):
        payload = json.dumps({'before': event.before, 'after': event.after}, ensure_ascii=False)
        for secret in secrets:
            self.assertNotIn(secret, payload)
        self.assertNotIn('password', payload)

    def test_reset_password_only_is_audited_without_secret(self):
        old_hash = self.user.password
        response = self.client.patch(self.url, {'password': 'second-pass-123'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('second-pass-123'))
        events = PermissionAuditEvent.objects.filter(target_type='user', target_id=str(self.user.pk), action='update')
        self.assertEqual(events.count(), 1, '密码重置应产生单条审计记录')
        event = events.get()
        self.assertIs(event.after.get('credential_reset'), True)
        self.assert_no_secrets(event, old_hash, self.user.password, 'second-pass-123')

    def test_reset_with_role_change_records_both(self):
        role = Group.objects.create(name='test-role')
        old_hash = self.user.password
        response = self.client.patch(self.url, {'password': 'second-pass-123', 'role_ids': [role.pk]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        event = PermissionAuditEvent.objects.get()
        self.assertEqual(event.after['roles'], ['test-role'])
        self.assertIs(event.after.get('credential_reset'), True, '角色和密码同时变更时应保留密码重置事实')
        self.assert_no_secrets(event, old_hash, self.user.password, 'second-pass-123')

    def test_empty_password_produces_no_change_or_audit(self):
        old_hash = self.user.password
        response = self.client.patch(self.url, {'password': ''}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.password, old_hash)
        self.assertFalse(PermissionAuditEvent.objects.exists())

    def test_audit_failure_rolls_back_reset(self):
        old_hash = self.user.password
        with patch('common.sysviews._write_permission_audit', side_effect=RuntimeError('audit failure')):
            response = self.client.patch(self.url, {'password': 'second-pass-123'}, format='json')
        self.assertEqual(response.status_code, 500)
        self.user.refresh_from_db()
        self.assertEqual(self.user.password, old_hash)
        self.assertTrue(self.user.check_password('initial-pass'))
        self.assertFalse(PermissionAuditEvent.objects.exists())
