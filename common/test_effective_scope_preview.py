from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from rest_framework.test import APIClient
from common.models import UserWorkshop
from mdm.models import Employee, OrgUnit

class EffectiveScopePreviewTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('scope_admin', password='test-password')
        self.user = User.objects.create_user('scope_target', password='test-password')
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.url = f'/api/v1/common/users/{self.user.pk}/'
        self.unit = OrgUnit.objects.create(code='scope-unit', name='演示车间', kind='team', workshop='flexo')
        Employee.objects.create(employee_no='scope-emp', name='演示员工', org_unit=self.unit, user=self.user)

    def detail(self):
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_derived_and_explicit_scope_are_distinct(self):
        data = self.detail()
        self.assertEqual(data['scope_source_label'], '所属组织')
        self.assertIn('柔', data['effective_scope_label'])
        self.assertEqual(data['workshops'], [])
        UserWorkshop.objects.create(user=self.user, workshop='bag')
        data = self.detail()
        self.assertEqual(data['scope_source_label'], '个人显式授权')
        self.assertEqual(data['workshops'], ['bag'])
        self.assertIn('制袋', data['effective_scope_label'])

    def test_superuser_and_unrestricted_role(self):
        self.client.force_authenticate(self.admin)
        data = self.client.get(f'/api/v1/common/users/{self.admin.pk}/').json()
        self.assertEqual(data['effective_scope_label'], '不限车间')
        self.assertEqual(data['scope_source_label'], '超级管理员')
        self.user.groups.add(Group.objects.create(name='生产主管'))
        data = self.detail()
        self.assertEqual(data['effective_scope_label'], '不限车间')
        self.assertEqual(data['scope_source_label'], '角色不限车间')

    def test_no_scope_readonly_and_inactive(self):
        self.user.employee.delete()
        data = self.detail()
        self.assertEqual(data['effective_scope_label'], '无车间范围')
        self.assertEqual(data['scope_source_label'], '未配置范围')
        self.user.groups.add(Group.objects.create(name='只读访客'), Group.objects.create(name='仓管员'))
        data = self.detail()
        self.assertIn('只读限制生效', data['readonly_role_label'])
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        self.assertIn('账号已停用', self.detail()['effective_scope_label'])

    def test_plain_user_cannot_read_preview(self):
        plain = User.objects.create_user('scope_plain', password='test-password')
        self.client.force_authenticate(plain)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get('/api/v1/common/users/').status_code, 403)

    def test_edit_does_not_persist_derived_scope(self):
        data = self.detail()
        self.assertEqual(data['workshops'], [])
        r = self.client.patch(self.url, {'display_name': '调整姓名'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertFalse(UserWorkshop.objects.filter(user=self.user).exists())
        self.assertEqual(self.detail()['scope_source_label'], '所属组织')

    def test_directory_reader_sees_list_preview(self):
        reader = User.objects.create_user('scope_reader', password='test-password')
        reader.user_permissions.add(Permission.objects.get(content_type__app_label='auth', codename='view_user'))
        self.client.force_authenticate(reader)
        r = self.client.get('/api/v1/common/users/')
        self.assertEqual(r.status_code, 200)
        row = next(row for row in r.json()['results'] if row['id'] == self.user.pk)
        self.assertEqual(row['scope_source_label'], '所属组织')
        self.assertIn('柔印', row['effective_scope_label'])

    def test_superuser_bypasses_readonly_role(self):
        self.admin.groups.add(Group.objects.create(name='只读访客'))
        r = self.client.get(f'/api/v1/common/users/{self.admin.pk}/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('不受只读角色限制', r.json()['readonly_role_label'])
