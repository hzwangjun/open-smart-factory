from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from rest_framework.test import APIClient
from common.models import UserWorkshop
from mdm.models import Machine
from wms.models import Warehouse, Location, Inventory
from .models import TwinAssetComponent, TwinComponentBinding, TwinScreenScene, TwinLightweightJob
from .tests_base import TwinWorldMixin


class BatchBindingTests(TwinWorldMixin,TestCase):
    def setUp(self):
        self.world=self.make_world();self.asset=self.make_asset(self.world);self.version=self.asset.versions.get()
        self.user=get_user_model().objects.create_superuser('batch-admin',password='test')
        self.client=APIClient();self.client.force_login(self.user)
        self.a=self.component('CAD_MC-A1',1);self.b=self.component('CAD_MC-B1',2)
        self.url=f'/api/v1/twin/versions/{self.version.pk}/batch-bind/'

    def component(self,name,index):
        return TwinAssetComponent.objects.create(asset_version=self.version,name=name,path='/'+name,
            path_hash=str(index).zfill(16),comp_id='c_'+str(index),node_index=index)

    def plan(self,**kwargs):
        return {'operation':'match','component_ids':[self.a.pk,self.b.pk],'kind':'machine','prefix':'CAD_',**kwargs}

    def apply(self,payload):
        preview=self.client.post(self.url,{**payload,'preview':True},format='json')
        self.assertEqual(preview.status_code,200,preview.data)
        applied=self.client.post(self.url,{**payload,'preview':False,'plan_token':preview.data['plan_token']},format='json')
        self.assertEqual(applied.status_code,200,applied.data)
        return applied

    def test_preview_does_not_write_and_apply_matches_individual_identities(self):
        preview=self.client.post(self.url,self.plan(),format='json')
        self.assertEqual(preview.data['ready'],2)
        self.assertFalse(TwinComponentBinding.objects.exists())
        response=self.apply(self.plan())
        self.assertEqual(response.data['applied'],2)
        self.assertEqual(TwinComponentBinding.objects.get(component=self.a).machine,self.world.machine_a)
        self.assertEqual(TwinComponentBinding.objects.get(component=self.b).machine,self.world.machine_b)
        TwinScreenScene.objects.create(target='warehouse',version=self.version)
        TwinScreenScene.objects.create(target='twin',version=self.version)
        Machine.objects.filter(pk=self.world.machine_a.pk).update(status='fault')
        warehouse=self.client.get('/api/v1/twin/screens/warehouse/runtime/').data
        twin=self.client.get('/api/v1/twin/screens/twin/runtime/').data
        self.assertEqual(warehouse['components'][0]['values']['fault']['value'],True)
        # Observation times may differ; both screens resolve the same source and value.
        self.assertEqual(twin['components'][0]['business'],warehouse['components'][0]['business'])
        self.assertEqual(twin['components'][0]['values']['status']['value'],'fault')

    def test_existing_config_is_kept_and_preview_token_prevents_silent_changes(self):
        self.apply(self.plan())
        response=self.client.post(self.url,self.plan(),format='json')
        self.assertEqual(response.data['ready'],0)
        payload=self.plan(overwrite=True)
        preview=self.client.post(self.url,payload,format='json')
        TwinComponentBinding.objects.filter(component=self.a).update(properties={'manual':'changed'})
        response=self.client.post(self.url,{**payload,'preview':False,'plan_token':preview.data['plan_token']},format='json')
        self.assertEqual(response.status_code,400)
        self.assertEqual(TwinComponentBinding.objects.get(component=self.a).properties,{'manual':'changed'})

    def test_copy_uses_template_but_preserves_each_target_business_object(self):
        self.apply(self.plan())
        source=TwinComponentBinding.objects.get(component=self.a)
        source.properties={'type':'conveyor'};source.behaviors=[{'kind':'highlight','property':'fault','threshold':1,'color':'#ff0000'}];source.save()
        self.apply(self.plan(operation='copy',source_component_id=self.a.pk,overwrite=True))
        target=TwinComponentBinding.objects.get(component=self.b)
        self.assertEqual(target.machine,self.world.machine_b)
        self.assertEqual(target.properties,{'type':'conveyor'})
        self.assertEqual(target.behaviors,source.behaviors)

    def test_ambiguous_location_codes_never_match_automatically(self):
        for n in (1,2):
            wh=Warehouse.objects.create(code='WH'+str(n),name='仓库'+str(n))
            Location.objects.create(warehouse=wh,code='A1')
        c=self.component('A1',3)
        response=self.apply(self.plan(component_ids=[c.pk],kind='location',prefix=''))
        self.assertEqual(response.data['applied'],0)
        self.assertIn('重复',response.data['items'][0]['reason'])

    def test_location_occupancy_reads_inventory_not_used_flag_and_does_not_mix_units(self):
        wh=Warehouse.objects.create(code='W1',name='仓库')
        loc=Location.objects.create(warehouse=wh,code='L1',status='used')
        url=f'/api/v1/twin/components/{self.a.pk}/binding/'
        config={'business':{'kind':'location','id':loc.pk},'mappings':{'occupied':'business.occupied','available':'business.available'}}
        response=self.client.put(url,config,format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertFalse(response.data['values']['occupied']['value'])
        Inventory.objects.create(location=loc,material_code='M',quantity=10)
        response=self.client.get(f'/api/v1/twin/components/{self.a.pk}/state/')
        self.assertTrue(response.data['values']['occupied']['value'])
        self.assertFalse(response.data['values']['available']['value'])
        self.assertNotIn('quantity',response.data['values'])
        loc.status='locked';loc.save();Inventory.objects.all().delete()
        self.assertFalse(self.client.get(f'/api/v1/twin/components/{self.a.pk}/state/').data['values']['available']['value'])

    def test_cross_scope_business_sources_are_hidden_and_readonly_cannot_batch_write(self):
        self.apply(self.plan())
        user=get_user_model().objects.create_user('fabric-batch')
        UserWorkshop.objects.create(user=user,workshop='fabric');self.client.force_login(user)
        options=self.client.get('/api/v1/twin/binding-options/?kind=machine').data
        self.assertEqual([o['id'] for o in options['items']],[self.world.machine_a.pk])
        url=f'/api/v1/twin/components/{self.b.pk}/binding/'
        self.assertIsNone(self.client.get(url).data['business'])
        response=self.client.put(url,{'business':{'kind':'machine','id':self.world.machine_b.pk}},format='json')
        self.assertEqual(response.status_code,400)
        user.groups.add(Group.objects.create(name='只读访客'))
        self.assertEqual(self.client.post(self.url,self.plan(),format='json').status_code,403)

    def test_other_version_pending_import_invalid_input_and_missing_token_are_rejected(self):
        other=self.make_asset(self.world,code='OTHER').versions.get()
        c=TwinAssetComponent.objects.create(asset_version=other,name='other',path='/other',path_hash='f'*16,comp_id='other')
        for patch in [{'component_ids':[c.pk]},{'component_ids':[self.a.pk,self.a.pk]}, {'source_component_id':'bad'}, {'preview':False}, {'kind':'arbitrary'}]:
            self.assertIn(self.client.post(self.url,self.plan(**patch),format='json').status_code,(400,404))
        self.version.import_confirmed=False;self.version.save()
        self.assertEqual(self.client.post(self.url,self.plan(),format='json').status_code,404)

    def test_twin_and_warehouse_choose_versions_independently(self):
        TwinLightweightJob.objects.create(asset_version=self.version,status='succeeded',output_object_key='test.glb')
        response=self.client.post('/api/v1/twin/screens/twin/',{'version_id':self.version.pk})
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(response.data['version']['id'],self.version.pk)
        self.assertIsNone(self.client.get('/api/v1/twin/screens/warehouse/').data['version'])
        self.assertEqual(self.client.get('/api/v1/twin/screens/twin/').data['version']['id'],self.version.pk)
