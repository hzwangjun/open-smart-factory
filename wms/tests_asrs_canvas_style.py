from django.contrib.auth import get_user_model
from django.test import TestCase
from wms.models import AsrsRackConfig
from twin.asrs_component import rack_snapshot
from twin.models import TwinModelAsset, TwinAssetVersion, TwinLightweightJob, TwinScreenScene


class AsrsCanvasStyleApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(username='asrs_style_test', password='test-pass')
        self.client.force_login(self.user)
        self.rack = AsrsRackConfig.objects.get(library='stacker_a')
        self.asset = TwinModelAsset.objects.create(code='STYLE-API-TEST', name='test')
        self.version = TwinAssetVersion.objects.create(asset=self.asset, version_no='v1', status='published', import_confirmed=True)
        node = {'id': 'a'*32, 'kind': 'asrs', 'color': '#123456', 'params': {k:getattr(self.rack,k) for k in ('cols','rows','levels')}, 'asrs_style': {'beam_color':'#abcdef', 'beam_thickness':.12}}
        TwinLightweightJob.objects.create(asset_version=self.version, status='succeeded', params={'asrs_snapshots':{node['id']:rack_snapshot(self.rack)}, 'editor_document':{'nodes':[node]}})
        TwinScreenScene.objects.create(target='warehouse',version=self.version)

    def test_contract_grid_and_lightweight_endpoint_match(self):
        style=self.client.get('/api/v1/wms/asrs/canvas-style/?library=stacker_a')
        grid=self.client.get('/api/v1/wms/asrs/grid/?library=stacker_a&all=1')
        self.assertEqual(style.status_code,200)
        self.assertEqual(grid.status_code,200)
        value=style.json()['canvas_style']
        self.assertEqual(value,grid.json()['library']['canvas_style'])
        self.assertEqual(style.json()['rack_revision'], self.rack.revision)
        self.assertEqual(grid.json()['library']['rack_revision'], self.rack.revision)
        self.assertEqual(value['color'],'#123456')
        self.assertFalse(value['structure_mismatch'])
        contract=open('docs/asrs_component.md',encoding='utf-8').read()
        for field in ('canvas_style','rack_revision','version_id','version_no','node_id','color','beam_color','beam_thickness','structure_mismatch','ambiguous'):
            self.assertTrue(field in contract, f'立库展示契约缺少 {field}')

    def test_unauthenticated_and_unknown_library(self):
        self.assertEqual(self.client.get('/api/v1/wms/asrs/canvas-style/?library=no-such-rack').status_code,404)
        self.client.logout()
        self.assertIn(self.client.get('/api/v1/wms/asrs/canvas-style/?library=stacker_a').status_code,(401,403))
