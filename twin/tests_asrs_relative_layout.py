from django.test import TestCase
from rest_framework.exceptions import ValidationError
from wms.models import AsrsRackConfig
from twin.scene_editor_geometry import TEMPLATES
from twin.scene_editor_views import validate_document

class RackRelativeLayoutTests(TestCase):
    def setUp(self):
        rack=AsrsRackConfig.objects.get(library='stacker_a')
        spec=TEMPLATES['asrs']
        self.node={'id':'f'*32,'kind':'asrs','name':'立库','position':[0,0,0],'rotation':0,'color':spec['color'],'binding':None,'params':{key:value[0] for key,value in spec['params'].items()},'asrs_rack_id':rack.pk,'asrs_revision':rack.revision,'asrs_layout':{'column_reverse':True,'row_reverse':False,'depth_reverse':True,'offsets':{'1,1,1,1':[0.1,0,0]}}}
    def document(self):return {'schema':1,'name':'测试','nodes':[self.node]}
    def test_layout_survives_validation(self):
        out=validate_document(self.document())['nodes'][0]['asrs_layout']
        self.assertEqual(out['offsets']['1,1,1,1'],[0.1,0,0])
        self.assertTrue(out['column_reverse'])
    def test_outside_and_invalid_offset_rejected(self):
        self.node['asrs_layout']['offsets']={'999,1,1,1':[0,0,0]}
        with self.assertRaises(ValidationError):validate_document(self.document())
        self.node['asrs_layout']['offsets']={'1,1,1,1':[11,0,0]}
        with self.assertRaises(ValidationError):validate_document(self.document())
    def test_offsets_require_rack(self):
        self.node.pop('asrs_rack_id');self.node.pop('asrs_revision')
        with self.assertRaises(ValidationError):validate_document(self.document())
