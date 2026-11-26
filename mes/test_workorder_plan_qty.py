from decimal import Decimal
from django.test import TestCase
from common.tests import WorldMixin, make_user, make_work_order, FLEXO

class WorkOrderPlanQuantityTests(WorldMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_user('plan_qty_admin', superuser=True))

    def patch(self, wo, qty):
        return self.client.patch(f'/api/v1/mes/work-orders/{wo.pk}/', {'plan_qty': qty}, content_type='application/json')

    def test_unstarted_without_dispatch_can_change_plan(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False)
        response = self.patch(wo, '12')
        self.assertEqual(response.status_code, 200, response.content)
        wo.refresh_from_db()
        self.assertEqual(wo.plan_qty, Decimal('12'))

    def test_dispatched_unstarted_still_rejects_without_mutation(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10')
        response = self.patch(wo, '12')
        self.assertEqual(response.status_code, 400)
        self.assertIn('已派工', response.content.decode())
        wo.refresh_from_db()
        self.assertEqual(wo.plan_qty, Decimal('10'))

    def test_started_and_done_reject_even_without_dispatch(self):
        for status in ('running', 'paused', 'done'):
            with self.subTest(status=status):
                wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', status=status, with_dispatch=False)
                response = self.patch(wo, '12')
                self.assertEqual(response.status_code, 400)
                wo.refresh_from_db()
                self.assertEqual(wo.plan_qty, Decimal('10'))

    def test_unchanged_plan_remains_accepted_after_dispatch(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10')
        response = self.patch(wo, '10')
        self.assertEqual(response.status_code, 200, response.content)

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch
from django.db import OperationalError, close_old_connections, connection
from django.test import TransactionTestCase
from unittest import skipUnless
from mdm.models import Product, Machine
from mes.models import WorkOrder, DispatchList
from mes.serializers import WorkOrderSerializer
from om.models import Customer, SalesOrder

@skipUnless(connection.vendor == 'sqlite', 'SQLite contention test')
class WorkOrderPlanSQLiteContentionTests(TransactionTestCase):
    def test_simultaneous_plan_update_and_dispatch_insert_cannot_bypass_check(self):
        user = make_user('plan_qty_concurrent_admin', superuser=True)
        self.client.force_login(user)
        product = Product.objects.create(code='PLAN-CONCURRENT-P', name='test', category='test')
        customer = Customer.objects.create(code='PLAN-CONCURRENT-C', name='test')
        order = SalesOrder.objects.create(order_no='PLAN-CONCURRENT-SO', customer=customer, product=product, total_qty=100, delivery_date='2030-01-01')
        wo = WorkOrder.objects.create(wo_no='PLAN-CONCURRENT-WO', sales_order=order, product=product, plan_qty=10, status='not_started')
        machine = Machine.objects.create(code='PLAN-CONCURRENT-M', name='test', workshop=FLEXO)
        ready, inserted = Event(), Event()
        original = WorkOrderSerializer.validate_plan_qty
        result = {}
        def validate(serializer, value):
            ready.set()
            if not inserted.wait(10):
                raise AssertionError('dispatch thread did not complete')
            return original(serializer, value)
        def writer():
            close_old_connections()
            if not ready.wait(10):
                raise AssertionError('update did not reach validation')
            try:
                DispatchList.objects.create(dispatch_no='PLAN-CONCURRENT-DP', work_order_id=wo.pk, workshop=FLEXO, machine_id=machine.pk, plan_qty=1, status='assigned')
                result['insert'] = 'committed'
            except OperationalError:
                result['insert'] = 'busy'
            finally:
                inserted.set()
                close_old_connections()
        with patch.object(WorkOrderSerializer, 'validate_plan_qty', validate), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(writer)
            response = self.client.patch(f'/api/v1/mes/work-orders/{wo.pk}/', {'plan_qty':'12'}, content_type='application/json')
            future.result(timeout=15)
        wo.refresh_from_db()
        if result['insert'] == 'committed':
            self.assertEqual(response.status_code, 400)
            self.assertEqual(wo.plan_qty, Decimal('10'))
        else:
            self.assertEqual(result['insert'], 'busy')
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(wo.plan_qty, Decimal('12'))

class ParentWorkOrderStateFreshnessTests(WorldMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_user('state_freshness_admin', superuser=True))

    def test_parent_state_actions_reload_after_lock_before_saving(self):
        from unittest.mock import patch
        from mes.models import WorkOrder
        from mes.views import WorkOrderViewSet
        original = WorkOrderViewSet.get_object
        for action, status, expected in (('start','not_started','running'), ('pause','running','paused'), ('resume','paused','running'), ('finish','running','done')):
            with self.subTest(action=action):
                wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', status=status, with_dispatch=False)
                reads = []
                def get_object(view):
                    instance = original(view)
                    reads.append(instance.plan_qty)
                    if len(reads) == 1:
                        WorkOrder.objects.filter(pk=instance.pk).update(plan_qty=Decimal('12'))
                    return instance
                with patch.object(WorkOrderViewSet, 'get_object', autospec=True, side_effect=get_object):
                    response = self.client.post(f'/api/v1/mes/work-orders/{wo.pk}/{action}/', data={}, content_type='application/json')
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(reads, [Decimal('10'), Decimal('12')])
                wo.refresh_from_db()
                self.assertEqual(wo.plan_qty, Decimal('12'))
                self.assertEqual(wo.status, expected)
