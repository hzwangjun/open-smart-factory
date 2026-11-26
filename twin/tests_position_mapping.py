from copy import deepcopy
import json
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.exceptions import ValidationError
from wcs.models import WcsEquipment
from twin.models import TwinSceneDraft
from twin.scene_editor_geometry import TEMPLATES
from twin.scene_editor_views import validate_document


class PositionMappingTests(TestCase):
    def setUp(self):
        self.equipment=WcsEquipment.objects.create(code='TEST-POSITION',name='test',equipment_type='agv')
        spec=TEMPLATES['device']
        self.node={'id':'d'*32,'kind':'device','name':'test','position':[0,0,0],'rotation':0,'color':spec['color'],'params':{k:v[0] for k,v in spec['params'].items()},'binding':{'kind':'equipment','id':self.equipment.pk},'position_mapping':{'enabled':True,'source':'sim','offset':[1,2,3]}}
    def doc(self): return {'schema':1,'name':'test','nodes':[deepcopy(self.node)]}
    def test_valid_and_absent(self):
        doc=validate_document(self.doc());self.assertEqual(doc['nodes'][0]['position_mapping']['source'],'sim')
        self.node.pop('position_mapping');self.assertNotIn('position_mapping',validate_document(self.doc())['nodes'][0])
    def test_invalid_rejected(self):
        for field,value in [('enabled',False),('source',''),('source','sim\n'),('source','a'*65),('offset',[1,2,10001]),('offset',[True,0,0])]:
            with self.subTest(field=field,value=value):
                d=self.doc();d['nodes'][0]['position_mapping'][field]=value
                with self.assertRaises(ValidationError):validate_document(d)
        d=self.doc();d['nodes'][0]['binding']=None
        with self.assertRaises(ValidationError):validate_document(d)
    def test_template_clears_mapping_and_binding(self):
        user=get_user_model().objects.create_superuser(username='position_mapping_test',password='test-pass');self.client.force_login(user)
        response=self.client.post('/api/v1/twin/editor/scene-templates/',json.dumps({'document': self.doc()}),content_type='application/json')
        self.assertEqual(response.status_code,201,response.content)
        node=TwinSceneDraft.objects.get(pk=response.json()['id']).document['nodes'][0]
        self.assertIsNone(node['binding']);self.assertNotIn('position_mapping',node)
