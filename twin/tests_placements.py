from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from .tests_base import TwinWorldMixin
from .models import TwinAssetComponent, TwinSceneComposition
from openplatform.models import Device,ThingModel,ThingProperty

class PlacementTests(TwinWorldMixin,TestCase):
    def setUp(self):
        self.world=self.make_world();self.version=self.make_asset(self.world).versions.get()
        user=get_user_model().objects.create_superuser('layout-admin',password='test')
        self.client=APIClient();self.client.force_login(user)
        model=ThingModel.objects.create(code='MODEL',name='设备');ThingProperty.objects.create(thing_model=model,identifier='running',name='运行',data_type='bool')
        self.device=Device.objects.create(code='D',name='设备',thing_model=model)
        self.url=f'/api/v1/twin/versions/{self.version.pk}/placements/'
    def add(self,**extra):
        return self.client.post(self.url,{'revision':0,'device_id':self.device.pk,'appearance':'cnc',**extra},format='json')
    def test_draft_publish_delete_snapshot_and_runtime(self):
        response=self.add();self.assertEqual(response.status_code,201,response.data)
        item=response.data['items'][0];self.assertEqual(item['appearance'],'cnc')
        self.assertEqual(self.client.get(f'/api/v1/twin/versions/{self.version.pk}/runtime/').data['components'],[])
        result=self.client.post(self.url+'publish/',{'revision':1},format='json');self.assertEqual(result.status_code,200,result.data)
        state=self.client.get(f'/api/v1/twin/versions/{self.version.pk}/runtime/').data['components'][0]
        self.assertEqual(state['id'],'placement:'+item['id']);self.assertEqual(state['instance_key'],item['id'])
        self.assertTrue(state['values']['running']['stale'])
        deleted=self.client.delete(self.url+item['id']+'/',{'revision':1},format='json');self.assertEqual(deleted.status_code,200)
        self.assertEqual(len(self.client.get(f'/api/v1/twin/versions/{self.version.pk}/runtime/').data['components']),1)
        self.client.post(self.url+'publish/',{'revision':2},format='json')
        self.assertEqual(self.client.get(f'/api/v1/twin/versions/{self.version.pk}/runtime/').data['components'],[])
    def test_invalid_transform_and_foreign_parent_rejected(self):
        for data in ({'device_id':'bad'},{'transform':{'position':[0,0,0],'rotation':[0,0,0],'scale':[0,1,1]}},{'appearance':'bad'},{'mappings':{'run':'unknown'}}):
            self.assertEqual(self.add(**data).status_code,400)
        other=self.make_asset(self.world,code='OTHER').versions.get()
        component=TwinAssetComponent.objects.create(asset_version=other,name='other',path='/other',path_hash='a'*64,comp_id='x',node_index=0)
        self.assertEqual(self.add(parent_component_id=component.pk).status_code,404)
    def test_stale_revision_and_unpublished_base_rejected(self):
        self.assertEqual(self.add().status_code,201)
        self.assertEqual(self.add().status_code,400)
        self.version.status='pending_review';self.version.save()
        self.assertEqual(self.client.post(self.url+'publish/',{'revision':1},format='json').status_code,400)
