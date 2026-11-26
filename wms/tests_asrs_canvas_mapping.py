from django.contrib.auth import get_user_model
from django.test import TestCase
from wms.models import AsrsRackConfig, Location, Warehouse


class CanvasMappingApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(username='slot_mapping_test', password='test-pass')
        self.client.force_login(self.user)
        self.rack=AsrsRackConfig.objects.get(library='stacker_a')
        self.rack.cols=2; self.rack.rows=1; self.rack.depths=1; self.rack.levels=1; self.rack.save()
        self.wh,_=Warehouse.objects.get_or_create(code='WH-ASRS-01',defaults={'name':'立库'})
        self.loc=Location.objects.create(warehouse=self.wh,library=self.rack.library,zone=self.rack.zone,code='ACTUAL-CODE',row=1,col=1,layer=1,depth=1)

    def test_mapping_and_grid_use_actual_location(self):
        path='/api/v1/wms/asrs/canvas-mapping/?library=stacker_a'
        response=self.client.get(path); self.assertEqual(response.status_code,200)
        value=response.json(); self.assertEqual((value['expected'],value['matched'],value['missing'],value['code_mismatch']),(2,1,1,1))
        grid=self.client.get('/api/v1/wms/asrs/grid/?library=stacker_a&all=1').json()
        cells=grid['layers'][0]['cells']
        self.assertEqual((cells[0]['location_id'],cells[0]['code']),(self.loc.id,'ACTUAL-CODE'))
        self.assertIsNone(cells[1]['location_id'])
        contract=open('docs/asrs_component.md',encoding='utf-8').read()
        for name in ('canvas-mapping','expected','matched','missing','duplicates','outside','code_mismatch','examples','example_limit'):
            self.assertTrue(name in contract, f'立库映射契约缺少 {name}')

    def test_auth_and_bad_library(self):
        self.assertEqual(self.client.get('/api/v1/wms/asrs/canvas-mapping/?library=missing').status_code,404)
        self.client.logout()
        self.assertIn(self.client.get('/api/v1/wms/asrs/canvas-mapping/?library=stacker_a').status_code,(401,403))
