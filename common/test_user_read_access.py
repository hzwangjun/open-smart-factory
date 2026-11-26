from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from rest_framework.test import APIClient


class UserReadAccessTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.target = User.objects.create_user('access_target', password='test-password')
        self.plain = User.objects.create_user('access_plain', password='test-password')
        self.plain.groups.add(Group.objects.create(name='仓管员'))
        self.reader = User.objects.create_user('access_reader', password='test-password')
        self.manager = User.objects.create_user('access_manager', password='test-password')
        self.superuser = User.objects.create_superuser('access_super', password='test-password')
        self.reader.user_permissions.add(Permission.objects.get(content_type__app_label='auth', codename='view_user'))
        self.manager.user_permissions.add(Permission.objects.get(content_type__app_label='auth', codename='change_group'))
        self.readonly = User.objects.create_user('access_readonly', password='test-password')
        self.readonly.groups.add(Group.objects.create(name='只读访客'))
        self.readonly.user_permissions.add(Permission.objects.get(content_type__app_label='auth', codename='view_user'))
        self.list_url = '/api/v1/common/users/'
        self.detail_url = f'{self.list_url}{self.target.pk}/'

    def test_plain_account_cannot_read_list_or_detail_or_head(self):
        self.client.force_authenticate(self.plain)
        for url in (self.list_url, self.detail_url):
            for method in (self.client.get, self.client.head):
                with self.subTest(url=url, method=method.__name__):
                    self.assertEqual(method(url).status_code, 403)

    def test_authorized_accounts_can_read_list_and_detail(self):
        for user in (self.reader, self.manager, self.superuser, self.readonly):
            self.client.force_authenticate(user)
            for url in (self.list_url, self.detail_url):
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 200)

    def test_read_only_permission_never_authorizes_write(self):
        self.client.force_authenticate(self.readonly)
        self.assertEqual(self.client.patch(self.detail_url, {'is_active': False}, format='json').status_code, 403)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_active)

    def test_anonymous_is_denied(self):
        for url in (self.list_url, self.detail_url):
            with self.subTest(url=url):
                self.assertIn(self.client.get(url).status_code, (401, 403))

    def test_read_permission_does_not_allow_write(self):
        self.client.force_authenticate(self.reader)
        self.assertEqual(self.client.patch(self.detail_url, {'is_active': False}, format='json').status_code, 403)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_active)

    def test_manager_can_choose_and_set_org_manager(self):
        from mdm.models import OrgUnit, OrgUnitManager
        unit = OrgUnit.objects.create(code='D-USERREAD', name='演示部门', kind='dept')
        self.client.force_authenticate(self.manager)
        response = self.client.get(self.list_url + '?page_size=200')
        self.assertEqual(response.status_code, 200)
        response = self.client.put(f'/api/v1/mdm/org-units/{unit.pk}/managers/',
                                   {'users': [{'user_id': self.target.pk, 'is_primary': True}]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(OrgUnitManager.objects.filter(org_unit=unit, user=self.target, is_primary=True).exists())

    def test_contract_documents_user_read_rule(self):
        from pathlib import Path
        from django.urls import resolve
        import re
        contract = (Path(__file__).resolve().parent.parent / 'docs' / 'role_permissions.md').read_text(encoding='utf8')
        version = re.match(r'# 角色与权限契约 v(\d+)\.(\d+)', contract)
        self.assertIsNotNone(version, '角色契约缺少可解析版本')
        self.assertGreaterEqual(tuple(map(int, version.groups())), (1, 8), '账号读取契约版本不得低于 v1.8')
        for token in ('/api/v1/common/users/', 'auth.view_user', 'auth.change_group'):
            self.assertTrue(token in contract, f'账号读取契约缺少 {token}')
        self.assertIsNotNone(resolve('/api/v1/common/users/'))
