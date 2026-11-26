from django.test import TestCase
from rest_framework.test import APIClient

from common.tests import FLEXO, WorldMixin, make_user
from mdm.models import Bom, BomHeader, ProcessStep, Product, ProductRevision, ProductionPlan
from mes.models import WorkOrder
from om.material_planning import snapshot


class ProductionPlanWorkOrderTests(WorldMixin, TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_login(make_user('plan-wo-admin', superuser=True))
        self.p_flexo.unit = 'piece'
        self.p_flexo.save()
        self.child = Product.objects.create(code='TEST-PLAN-SEMI', name='演示半成品',
                                             product_type='semi', unit='piece')
        self.root_bom = BomHeader.objects.create(product=self.p_flexo, code='TEST-PLAN-ROOT', version='V1')
        root = Bom.objects.create(product=self.p_flexo, header=self.root_bom, quantity=1, unit='piece')
        Bom.objects.create(product=self.p_flexo, header=self.root_bom, parent=root,
                           material=self.child, quantity=1, unit='piece')
        self.root_bom.audit('test')
        self.child_bom = self.make_child_bom('V1', 'TEST-RAW-OLD')
        self.child_bom.set_default()
        self.step = ProcessStep.objects.create(route=self.route, seq=1, name='演示工序', workshop=FLEXO)
        revision = ProductRevision.objects.create(product=self.p_flexo, version='V1')
        self.plan = ProductionPlan.objects.create(revision=revision, code='TEST-PLAN', name='演示方案',
                                                  bom=self.root_bom, route=self.route)
        response = self.client.post(f'/api/v1/mdm/production-plans/{self.plan.pk}/confirm/', {}, format='json')
        self.assertEqual(response.status_code, 200, response.content)

    def make_child_bom(self, version, material_code):
        header = BomHeader.objects.create(product=self.child, code='TEST-CHILD-' + version, version=version)
        root = Bom.objects.create(product=self.child, header=header, quantity=1, unit='piece')
        Bom.objects.create(product=self.child, header=header, parent=root, material_code=material_code,
                           material_name='演示原料', quantity=1, unit='kg')
        header.audit('test')
        return header

    def assert_frozen(self, wo):
        self.assertEqual(wo.production_plan_id, self.plan.pk)
        self.assertEqual(wo.bom_header_id, self.root_bom.pk)
        self.assertEqual(wo.route_snapshot['steps'][0]['id'], self.step.pk)
        self.assertEqual(wo.production_plan_snapshot['revision_version'], 'V1')
        newer = self.make_child_bom('V2', 'TEST-RAW-NEW')
        newer.set_default()
        tree = snapshot(wo)
        self.assertIn(self.child_bom.pk, [item['id'] for item in tree['headers']])
        self.assertNotIn(newer.pk, [item['id'] for item in tree['headers']])

    def test_manual_work_order_freezes_plan_and_component_versions(self):
        response = self.client.post('/api/v1/mes/work-orders/', {
            'product': self.p_flexo.pk, 'sales_order': self.order_flexo.pk,
            'plan_qty': '5', 'production_plan': self.plan.pk,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['production_plan_display'], 'V1 · 演示方案')
        self.assert_frozen(WorkOrder.objects.get(pk=response.json()['id']))

    def test_sales_conversion_freezes_plan_and_component_versions(self):
        response = self.client.post(f'/api/v1/om/orders/{self.order_flexo.pk}/convert/', {
            'plan_qty': '5', 'production_plan': self.plan.pk,
        }, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_frozen(WorkOrder.objects.get(sales_order=self.order_flexo))

    def test_draft_plan_is_rejected_without_creating_work_order(self):
        ProductionPlan.objects.filter(pk=self.plan.pk).update(state='draft')
        response = self.client.post('/api/v1/mes/work-orders/', {
            'product': self.p_flexo.pk, 'sales_order': self.order_flexo.pk,
            'plan_qty': '5', 'production_plan': self.plan.pk,
        }, format='json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(WorkOrder.objects.filter(sales_order=self.order_flexo).exists())

    def test_modified_confirmed_bom_is_rejected_by_sales_conversion(self):
        root = self.child_bom.lines.get(parent__isnull=True)
        Bom.objects.filter(pk=root.pk).update(quantity=2)
        response = self.client.post(f'/api/v1/om/orders/{self.order_flexo.pk}/convert/', {
            'plan_qty': '5', 'production_plan': self.plan.pk,
        }, format='json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(WorkOrder.objects.filter(sales_order=self.order_flexo).exists())

    def test_plan_for_another_product_is_rejected(self):
        response = self.client.post('/api/v1/mes/work-orders/', {
            'product': self.p_bag.pk, 'sales_order': self.order_bag.pk,
            'plan_qty': '5', 'production_plan': self.plan.pk,
        }, format='json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(WorkOrder.objects.filter(sales_order=self.order_bag).exists())

    def test_plan_list_filters_by_product_and_state(self):
        url = '/api/v1/mdm/production-plans/'
        for query, expected in (({'product': self.p_flexo.pk, 'state': 'confirmed'}, 1),
                                ({'product': self.p_bag.pk, 'state': 'confirmed'}, 0),
                                ({'product': self.p_flexo.pk, 'state': 'draft'}, 0)):
            response = self.client.get(url, query)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()['count'], expected)
