from django.test import TestCase
from common.tests import WorldMixin, FLEXO, BAG, make_user
from mdm.models import ProcessRoute, ProcessStep

class RouteCopyVersionTests(WorldMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_user('route_copy_admin', superuser=True))
        self.route = ProcessRoute.objects.create(code='QA-COPY-ROUTE', name='测试路线', product=self.p_flexo, version='v1.0')
        self.first = ProcessStep.objects.create(route=self.route, seq=1, name='印刷', workshop=FLEXO, std_rate=25)
        self.last = ProcessStep.objects.create(route=self.route, seq=2, name='制袋', workshop=FLEXO, std_hours=3)
        self.route.layout = {'nodes': [{'id':str(self.first.pk),'x':10,'y':20},{'id':str(self.last.pk),'x':200,'y':20}], 'edges':[{'source':str(self.first.pk),'target':str(self.last.pk)}]}
        self.route.save(update_fields=['layout'])

    def test_copy_is_independent_and_layout_references_new_steps(self):
        r=self.client.post(f'/api/v1/mdm/routes/{self.route.pk}/copy-version/', {}, content_type='application/json')
        self.assertEqual(r.status_code,201,r.content)
        new=ProcessRoute.objects.get(pk=r.json()['id'])
        self.assertEqual(new.product_id,self.route.product_id)
        self.assertNotEqual(new.version,self.route.version)
        steps=list(new.steps.order_by('seq'))
        self.assertEqual([(x.name,x.std_rate,x.std_hours) for x in steps], [('印刷',25,0),('制袋',0,3)])
        self.assertEqual([n['id'] for n in new.layout['nodes']], [str(x.pk) for x in steps])
        self.assertEqual(new.layout['edges'][0]['source'],str(steps[0].pk))
        steps[0].name='新工序'; steps[0].save()
        self.first.refresh_from_db(); self.assertEqual(self.first.name,'印刷')
        r2=self.client.post(f'/api/v1/mdm/routes/{self.route.pk}/copy-version/', {}, content_type='application/json')
        self.assertEqual(r2.status_code,201,r2.content)
        self.assertNotEqual(r2.json()['version'],new.version)

    def test_obsolete_layout_is_reported_and_rebuilt(self):
        self.route.layout = {'nodes': [{'id':'999999','x':1,'y':2}], 'edges':[]}
        self.route.save(update_fields=['layout'])
        r=self.client.post(f'/api/v1/mdm/routes/{self.route.pk}/copy-version/', {}, content_type='application/json')
        self.assertEqual(r.status_code,201,r.content)
        self.assertTrue(r.json()['layout_reset'])
        self.assertIsNone(ProcessRoute.objects.get(pk=r.json()['id']).layout)

    def test_used_route_rejects_edit_paths_but_copy_remains_editable(self):
        from common.tests import make_work_order
        from mes.models import DispatchList
        wo=make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        DispatchList.dispatch_from_work_order(wo, [{'step_id': self.first.pk, 'workshop': FLEXO, 'plan_qty': 5}])
        endpoint=f'/api/v1/mdm/routes/{self.route.pk}'
        checks = [
            ('patch',f'{endpoint}/', {'name':'更改路线'}),
            ('patch',f'/api/v1/mdm/steps/{self.first.pk}/', {'name':'更改工序'}),
            ('post',f'{endpoint}/steps/', {'name':'新增工序','workshop':FLEXO}),
            ('post','/api/v1/mdm/steps/', {'route':self.route.pk,'seq':3,'name':'直接新增','workshop':FLEXO}),
            ('post',f'{endpoint}/steps/reorder/', {'ordered_ids':[self.last.pk,self.first.pk]}),
            ('put',f'{endpoint}/layout/', {**self.route.layout, 'names':{str(self.first.pk):'画布修改'}}),
        ]
        for method,url,data in checks:
            with self.subTest(url=url):
                r=getattr(self.client,method)(url,data,content_type='application/json')
                self.assertEqual(r.status_code,400,r.content)
                self.assertIn('复制新版本',str(r.json()))
        # 只调整布局不改工艺仍可保存。
        r=self.client.put(f'{endpoint}/layout/',self.route.layout,content_type='application/json')
        self.assertEqual(r.status_code,200,r.content)
        r=self.client.post(f'{endpoint}/copy-version/',{},content_type='application/json')
        self.assertEqual(r.status_code,201,r.content)
        new_step=ProcessRoute.objects.get(pk=r.json()['id']).steps.get(seq=1)
        r=self.client.patch(f'/api/v1/mdm/steps/{new_step.pk}/', {'name':'新版本工序'}, content_type='application/json')
        self.assertEqual(r.status_code,200,r.content)
        self.first.refresh_from_db(); self.assertEqual(self.first.name,'印刷')

    def test_readonly_and_other_workshop_cannot_copy(self):
        self.client.force_login(make_user('copy_readonly',role='只读访客'))
        self.assertEqual(self.client.post(f'/api/v1/mdm/routes/{self.route.pk}/copy-version/',{},content_type='application/json').status_code,403)
        self.client.force_login(make_user('copy_other',role='车间主任',workshops=(BAG,)))
        self.assertEqual(self.client.post(f'/api/v1/mdm/routes/{self.route.pk}/copy-version/',{},content_type='application/json').status_code,404)
