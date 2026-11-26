from datetime import timedelta
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.utils import timezone
from rest_framework.test import APIClient
from common.models import UserWorkshop
from openplatform.models import ThingModel,ThingProperty,Device,DataPoint
from openplatform.telemetry import ingest
from .tests_base import TwinWorldMixin
from .models import TwinAssetComponent,TwinScreenScene,TwinComponentBinding


class ComponentBindingTests(TwinWorldMixin,TestCase):
    def setUp(self):
        world=self.make_world();self.asset=self.make_asset(world)
        self.version=self.asset.versions.get()
        self.component=TwinAssetComponent.objects.create(asset_version=self.version,name='Rack',path='/Warehouse/Floor/Rack',path_hash='1111111111111111',comp_id='c_rack',node_index=2)
        self.user=get_user_model().objects.create_superuser('component-admin',password='test')
        self.client=APIClient();self.client.force_login(self.user)
        model=ThingModel.objects.create(code='TM-COMP',name='温度设备')
        ThingProperty.objects.create(thing_model=model,identifier='temperature',name='温度',data_type='float')
        self.device=Device.objects.create(code='DEV-COMP',name='温度传感器',thing_model=model)
        self.url=f'/api/v1/twin/components/{self.component.id}/binding/'
        self.config={'device_code':self.device.code,'mappings':{'temperature':'temperature'},'properties':{'zone':'A'},'behaviors':[{'kind':'highlight','property':'temperature','threshold':50,'color':'#ff0000'}]}

    def test_saved_mapping_immediately_exposes_published_component_and_scene_api(self):
        response=self.client.put(self.url,self.config,format='json')
        self.assertEqual(response.status_code,200,response.data)
        ingest(self.device,{'message_id':'first','collected_at':timezone.now().isoformat(),'values':{'temperature':72}})
        state=self.client.get(response.data['api_url'])
        self.assertEqual(state.status_code,200,state.data)
        self.assertEqual(state.data['values']['temperature']['value'],72)
        self.assertFalse(state.data['values']['temperature']['stale'])
        self.assertEqual(state.data['node_index'],2)
        TwinScreenScene.objects.create(version=self.version)
        scene=self.client.get('/api/v1/twin/screens/warehouse/runtime/')
        self.assertEqual(scene.data['components'][0]['values']['temperature']['value'],72)
        DataPoint.objects.filter(device=self.device).update(collected_at=timezone.now()-timedelta(minutes=3))
        self.assertTrue(self.client.get(response.data['api_url']).data['values']['temperature']['stale'])

    def test_unknown_point_and_invalid_behavior_are_rejected_without_overwriting(self):
        self.assertEqual(self.client.put(self.url,self.config,format='json').status_code,200)
        bad={**self.config,'mappings':{'temperature':'missing'}}
        self.assertEqual(self.client.put(self.url,bad,format='json').status_code,400)
        bad={**self.config,'behaviors':[{'kind':'exec','property':'temperature'}]}
        self.assertEqual(self.client.put(self.url,bad,format='json').status_code,400)
        self.assertEqual(TwinComponentBinding.objects.get().mappings,{'temperature':'temperature'})

    def test_boolean_point_preserves_json_boolean_type(self):
        ThingProperty.objects.create(thing_model=self.device.thing_model,identifier='running',name='运行',data_type='bool')
        response=self.client.put(self.url,{**self.config,'mappings':{'running':'running'}},format='json')
        self.assertEqual(response.status_code,200)
        ingest(self.device,{'message_id':'running','collected_at':timezone.now().isoformat(),'values':{'running':True}})
        response=self.client.get(f'/api/v1/twin/components/{self.component.id}/state/')
        self.assertIs(response.data['values']['running']['value'],True)
        self.assertIn('no-store',response.headers['Cache-Control'])

    def test_draft_runtime_hidden_and_binding_delete_removes_runtime_values(self):
        self.client.put(self.url,self.config,format='json')
        self.version.status='pending_review';self.version.save(update_fields=['status'])
        self.assertEqual(self.client.get(f'/api/v1/twin/components/{self.component.id}/state/').status_code,400)
        self.version.status='published';self.version.save(update_fields=['status'])
        self.assertEqual(self.client.delete(self.url).status_code,200)
        self.assertEqual(self.client.get(f'/api/v1/twin/components/{self.component.id}/state/').data['values'],{})

    def test_other_workshop_and_readonly_cannot_write(self):
        other=get_user_model().objects.create_user('other-component')
        UserWorkshop.objects.create(user=other,workshop='bag')
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.url).status_code,404)
        self.assertEqual(self.client.put(self.url,self.config,format='json').status_code,404)
        self.client.force_login(self.user)
        group=Group.objects.create(name='只读访客');self.user.groups.add(group)
        # Superusers bypass role restrictions by design; use a granted regular account.
        reader=get_user_model().objects.create_user('readonly-component')
        reader.groups.add(group);UserWorkshop.objects.create(user=reader,workshop='fabric')
        self.client.force_login(reader)
        self.assertEqual(self.client.put(self.url,self.config,format='json').status_code,403)
