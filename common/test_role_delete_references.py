from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient
from common.models import DeptRoleTemplate, PermissionAuditEvent, RoleProfile


class RoleDeleteReferenceTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('role-admin', password='example')
        self.role = Group.objects.create(name='需要保护的岗位')
        self.profile = RoleProfile.objects.create(name=self.role.name, menus=[], workshops=[], readonly=False)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.url = f'/api/v1/common/roles/{self.role.pk}/'

    def check_intact(self, r):
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn('先', str(r.data))
        self.assertTrue(Group.objects.filter(pk=self.role.pk).exists())
        self.assertTrue(RoleProfile.objects.filter(pk=self.profile.pk).exists())
        self.assertFalse(PermissionAuditEvent.objects.exists())

    def test_active_member_blocks(self):
        u = User.objects.create_user('active-member')
        u.groups.add(self.role)
        self.check_intact(self.client.delete(self.url))
        self.assertTrue(u.groups.filter(pk=self.role.pk).exists())

    def test_inactive_member_blocks(self):
        u = User.objects.create_user('inactive-member', is_active=False)
        u.groups.add(self.role)
        self.check_intact(self.client.delete(self.url))
        self.assertTrue(u.groups.filter(pk=self.role.pk).exists())

    def test_saved_department_template_blocks(self):
        t = DeptRoleTemplate.objects.create(org_code='D-TEST', roles=[self.role.name])
        self.check_intact(self.client.delete(self.url))
        t.refresh_from_db()
        self.assertEqual(t.roles, [self.role.name])

    def test_template_matching_is_exact_and_delete_audited(self):
        DeptRoleTemplate.objects.create(org_code='D-OTHER', roles=[self.role.name + '扩展'])
        r = self.client.delete(self.url)
        self.assertEqual(r.status_code, 204)
        self.assertFalse(Group.objects.filter(pk=self.role.pk).exists())
        event = PermissionAuditEvent.objects.get()
        self.assertEqual((event.action, event.target_type), ('delete', 'role'))

    def test_unauthorized_delete_rejected(self):
        self.client.force_authenticate(User.objects.create_user('no-role-admin'))
        self.assertEqual(self.client.delete(self.url).status_code, 403)
        self.assertTrue(Group.objects.filter(pk=self.role.pk).exists())
        self.assertFalse(PermissionAuditEvent.objects.exists())

    def test_readonly_with_admin_permission_rejected(self):
        from django.contrib.auth.models import Permission
        u = User.objects.create_user('readonly-admin')
        u.groups.add(Group.objects.create(name='只读访客'))
        u.user_permissions.add(Permission.objects.get(content_type__app_label='auth', codename='change_group'))
        self.client.force_authenticate(u)
        self.assertEqual(self.client.delete(self.url).status_code, 403)
        self.assertTrue(Group.objects.filter(pk=self.role.pk).exists())
        self.assertFalse(PermissionAuditEvent.objects.exists())
