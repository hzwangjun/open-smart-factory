from django.contrib.auth.models import Permission, User
from django.test import TestCase
from common.enums import Workshop
from common.workshop_scope import resolve_user_workshops
from mdm.models import Employee, OrgKind, OrgUnit, Position


class OrgWritePermissionsTests(TestCase):
    def setUp(self):
        self.group = OrgUnit.objects.create(code='G-SEC', name='集团', kind=OrgKind.GROUP)
        self.site = OrgUnit.objects.create(code='S-SEC', name='厂区', kind=OrgKind.SITE, parent=self.group)
        self.dept = OrgUnit.objects.create(code='D-SEC', name='部门', kind=OrgKind.DEPT, parent=self.site)
        self.team = OrgUnit.objects.create(code='T-SEC', name='车间', kind=OrgKind.TEAM, parent=self.dept, workshop=Workshop.BAG)
        self.other = OrgUnit.objects.create(code='T-ALT', name='另车间', kind=OrgKind.TEAM, parent=self.dept, workshop=Workshop.FABRIC)
        self.position = Position.objects.create(org_unit=self.team, name='操作员')
        self.user = User.objects.create_user('scope-ordinary', password='test-pass')
        self.employee = Employee.objects.create(employee_no='SEC-001', name='人员', org_unit=self.team, user=self.user)
        self.client.force_login(self.user)

    def test_employee_change_forbidden_and_scope_unchanged(self):
        before = resolve_user_workshops(self.user)
        r = self.client.patch(f'/api/v1/mdm/employees/{self.employee.pk}/', {'org_unit': self.other.pk}, content_type='application/json')
        self.assertEqual(r.status_code, 403)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.org_unit_id, self.team.pk)
        self.assertEqual(resolve_user_workshops(self.user), before)

    def test_org_change_forbidden(self):
        r = self.client.patch(f'/api/v1/mdm/org-units/{self.team.pk}/', {'name': '非法修改'}, content_type='application/json')
        self.assertEqual(r.status_code, 403)
        self.team.refresh_from_db()
        self.assertEqual(self.team.name, '车间')

    def test_position_change_forbidden(self):
        r = self.client.patch(f'/api/v1/mdm/positions/{self.position.pk}/', {'name': '非法修改'}, content_type='application/json')
        self.assertEqual(r.status_code, 403)
        self.position.refresh_from_db()
        self.assertEqual(self.position.name, '操作员')

    def test_unprivileged_create_and_delete_forbidden(self):
        for path in ('org-units', 'positions', 'employees'):
            self.assertEqual(self.client.post(f'/api/v1/mdm/{path}/', {}, content_type='application/json').status_code, 403)
        for path, obj in (('org-units', self.other), ('positions', self.position), ('employees', self.employee)):
            self.assertEqual(self.client.delete(f'/api/v1/mdm/{path}/{obj.pk}/').status_code, 403)

    def test_reads_remain_available(self):
        for path in ('org-units', 'positions', 'employees'):
            self.assertEqual(self.client.get(f'/api/v1/mdm/{path}/').status_code, 200)

    def test_authorized_writes(self):
        self.user.user_permissions.add(Permission.objects.get(content_type__app_label='auth', codename='change_group'))
        for path, obj in (('org-units', self.team), ('positions', self.position), ('employees', self.employee)):
            r = self.client.patch(f'/api/v1/mdm/{path}/{obj.pk}/', {'name': '授权修改'}, content_type='application/json')
            self.assertEqual(r.status_code, 200, r.content[:300])

    def test_readonly_role_still_blocks_authorized_write(self):
        from django.contrib.auth.models import Group
        self.user.groups.add(Group.objects.create(name='只读访客'))
        self.user.user_permissions.add(Permission.objects.get(content_type__app_label='auth', codename='change_group'))
        self.assertEqual(self.client.patch(f'/api/v1/mdm/employees/{self.employee.pk}/', {'name':'禁止'}, content_type='application/json').status_code, 403)
