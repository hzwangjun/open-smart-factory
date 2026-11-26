from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient
from common.models import UserWorkshop
from mdm.models import Employee, OrgUnit


class UserEmployeeUpdateTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('emp-admin', password='test-pass')
        self.user = User.objects.create_user('emp-user', password='test-pass')
        self.unit = OrgUnit.objects.create(code='D-UPDATE', name='演示部门', kind='dept')
        self.emp = Employee.objects.create(employee_no='E-OLD', name='演示人员', org_unit=self.unit, user=self.user)
        self.group = Group.objects.create(name='演示岗位')
        self.user.groups.add(self.group)
        UserWorkshop.objects.create(user=self.user, workshop='bag')
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.url = f'/api/v1/common/users/{self.user.pk}/'

    def test_employee_number_only_preserves_association_and_authorizations(self):
        r = self.client.patch(self.url, {'employee_no': 'E-NEW'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.emp.refresh_from_db()
        self.assertEqual((self.emp.employee_no, self.emp.org_unit_id, self.emp.user_id), ('E-NEW', self.unit.pk, self.user.pk))
        self.assertTrue(self.user.groups.filter(pk=self.group.pk).exists())
        self.assertEqual(list(UserWorkshop.objects.filter(user=self.user).values_list('workshop', flat=True)), ['bag'])

    def test_explicit_null_department_unbinds(self):
        r = self.client.patch(self.url, {'department_id': None}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.emp.refresh_from_db()
        self.assertIsNone(self.emp.user_id)

    def test_number_without_employee_rejected(self):
        self.emp.user = None
        self.emp.save(update_fields=['user'])
        r = self.client.patch(self.url, {'employee_no': 'E-NEW'}, format='json')
        self.assertEqual(r.status_code, 400, r.data)
        self.assertFalse(Employee.objects.filter(user=self.user).exists())

    def test_empty_number_without_department_preserves_association(self):
        r = self.client.patch(self.url, {'employee_no': ''}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.emp.refresh_from_db()
        self.assertEqual((self.emp.employee_no, self.emp.user_id), ('E-OLD', self.user.pk))
