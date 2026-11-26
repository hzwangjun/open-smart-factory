from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient

from common.models import RoleProfile
from mdm.models import Product
from om.models import Customer, SalesOrder


class SalesOrderAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.customer = Customer.objects.create(code='ACL-C', name='隔离客户')
        cls.inside = Product.objects.create(code='ACL-BAG', name='范围内', workshop='bag', product_type='raw')
        cls.outside = Product.objects.create(code='ACL-PRINT', name='范围外', workshop='print', product_type='raw')
        cls.blank = Product.objects.create(code='ACL-BLANK', name='未归属', workshop='', product_type='raw')
        cls.inside_order = SalesOrder.objects.create(order_no='ACL-IN', customer=cls.customer, product=cls.inside, total_qty=1, delivery_date=date(2026, 12, 31))
        cls.outside_order = SalesOrder.objects.create(order_no='ACL-OUT', customer=cls.customer, product=cls.outside, total_qty=1, delivery_date=date(2026, 12, 31))

    def user(self, name, menus, readonly=False, workshops=('bag',)):
        group = Group.objects.create(name=name)
        RoleProfile.objects.create(name=name, menus=menus, readonly=readonly,
                                   workshops=None if workshops is None else list(workshops))
        user = User.objects.create_user(username=name, password='unused')
        user.groups.add(group)
        return user

    def client_for(self, user):
        client = APIClient()
        client.force_login(user)
        return client

    def payload(self, product):
        return {'customer': self.customer.pk, 'product': product.pk,
                'total_qty': '1', 'delivery_date': '2026-12-31'}

    def test_missing_menu_denies_all_writes_but_preserves_scoped_reads(self):
        client = self.client_for(self.user('acl_no_menu', []))
        listing = client.get('/api/v1/om/orders/?kw=ACL-')
        self.assertEqual(listing.status_code, 200)
        self.assertEqual([item['order_no'] for item in listing.data['results']], ['ACL-IN'])
        before = SalesOrder.objects.count()
        checks = [client.post('/api/v1/om/orders/', self.payload(self.inside), format='json'),
                  client.patch(f'/api/v1/om/orders/{self.inside_order.pk}/', {'remark': 'x'}, format='json'),
                  client.delete(f'/api/v1/om/orders/{self.inside_order.pk}/'),
                  client.post(f'/api/v1/om/orders/{self.inside_order.pk}/convert/', {'plan_qty': 0}, format='json'),
                  client.post(f'/api/v1/om/orders/{self.inside_order.pk}/ship/', {}, format='json')]
        self.assertEqual([response.status_code for response in checks], [403] * 5)
        self.assertEqual(SalesOrder.objects.count(), before)
        self.inside_order.refresh_from_db()
        self.assertEqual(self.inside_order.remark, '')

    def test_menu_revocation_and_any_readonly_role_take_effect_in_same_session(self):
        user = self.user('acl_writer', ['orders'])
        client = self.client_for(user)
        url = f'/api/v1/om/orders/{self.inside_order.pk}/'
        self.assertEqual(client.patch(url, {'remark': 'before'}, format='json').status_code, 200)
        profile = RoleProfile.objects.get(name='acl_writer')
        profile.menus = []
        profile.save(update_fields=['menus'])
        self.assertEqual(client.patch(url, {'remark': 'after'}, format='json').status_code, 403)
        profile.menus = ['orders']
        profile.save(update_fields=['menus'])
        read_group = Group.objects.create(name='acl_readonly')
        RoleProfile.objects.create(name=read_group.name, menus=['orders'], readonly=True, workshops=['bag'])
        user.groups.add(read_group)
        self.assertEqual(client.patch(url, {'remark': 'after'}, format='json').status_code, 403)

    def test_create_requires_matching_scope_even_for_blank_workshop(self):
        client = self.client_for(self.user('acl_scoped', ['orders']))
        self.assertEqual(client.post('/api/v1/om/orders/', self.payload(self.inside), format='json').status_code, 201)
        self.assertEqual(client.post('/api/v1/om/orders/', self.payload(self.outside), format='json').status_code, 403)
        self.assertEqual(client.post('/api/v1/om/orders/', self.payload(self.blank), format='json').status_code, 403)
        self.assertEqual(client.patch(f'/api/v1/om/orders/{self.outside_order.pk}/', {'remark': 'x'}, format='json').status_code, 404)
        empty = self.client_for(self.user('acl_empty', ['orders'], workshops=()))
        self.assertEqual(empty.post('/api/v1/om/orders/', self.payload(self.inside), format='json').status_code, 403)
        self.assertEqual(empty.post('/api/v1/om/orders/', self.payload(self.blank), format='json').status_code, 403)

    def test_unrestricted_and_superuser_can_create_blank_workshop(self):
        client = self.client_for(self.user('acl_all', ['orders'], workshops=None))
        self.assertEqual(client.post('/api/v1/om/orders/', self.payload(self.blank), format='json').status_code, 201)
        admin = User.objects.create_superuser(username='acl_admin', password='unused')
        self.assertEqual(self.client_for(admin).post('/api/v1/om/orders/', self.payload(self.outside), format='json').status_code, 201)

    def test_unknown_role_and_lookup_failure_fail_closed(self):
        user = User.objects.create_user(username='acl_no_role', password='unused')
        client = self.client_for(user)
        self.assertEqual(client.post('/api/v1/om/orders/', self.payload(self.inside), format='json').status_code, 403)
        user = self.user('acl_failure', ['orders'])
        client = self.client_for(user)
        # Isolate the menu permission itself; middleware also resolves role config.
        from om.views import RequireSalesOrderMenuForWrites
        from rest_framework.test import APIRequestFactory, force_authenticate
        request = APIRequestFactory().post('/unused')
        request.user = user
        with patch('dashboard.roles.role_config', side_effect=RuntimeError('unavailable')):
            self.assertFalse(RequireSalesOrderMenuForWrites().has_permission(request, None))
