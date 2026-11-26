from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from .tests_base import TwinWorldMixin
from .models import TwinAssetComponent,TwinComponentBinding,TwinLightweightJob
from common.models import UserWorkshop
from wms.models import Warehouse
from wcs.models import WcsEquipment
from django.utils import timezone
from datetime import timedelta


class NavigationTests(TwinWorldMixin,TestCase):
    def setUp(self):
        self.world=self.make_world();self.asset=self.make_asset(self.world);self.version=self.asset.versions.get()
        self.detail=self.make_asset(self.world,code='DETAIL').versions.get()
        for version in (self.version,self.detail):
            TwinLightweightJob.objects.create(asset_version=version,status='succeeded',output_object_key='model.glb')
        self.user=get_user_model().objects.create_superuser('navigation-admin',password='test')
        self.client=APIClient();self.client.force_login(self.user)
        self.component=TwinAssetComponent.objects.create(asset_version=self.version,name='CNC',path='/site/building/floor/workshop/line/CNC',path_hash='a'*16,comp_id='CNC',node_index=7)
        self.detail_component=TwinAssetComponent.objects.create(asset_version=self.detail,name='Spindle',path='/CNC/Spindle',path_hash='b'*16,comp_id='Spindle',node_index=1)
        self.url=f'/api/v1/twin/components/{self.component.pk}/binding/'
        self.config={'navigation':{'role':'device','label':'CNC加工中心'},'detail_version_id':self.detail.pk}

    def test_manifest_and_runtime_share_navigation_and_published_lazy_detail(self):
        self.assertEqual(self.client.put(self.url,self.config,format='json').status_code,200)
        scene=self.client.get(f'/api/v1/twin/versions/{self.version.pk}/scene/')
        self.assertEqual(scene.status_code,200)
        c=scene.data['version']['components'][0]
        self.assertEqual(c['navigation'],self.config['navigation'])
        self.assertEqual(c['detail_version_id'],self.detail.pk)
        detail=self.client.get(f'/api/v1/twin/versions/{c["detail_version_id"]}/scene/')
        self.assertEqual(detail.data['version']['components'][0]['name'],'Spindle')
        state=self.client.get(f'/api/v1/twin/versions/{self.version.pk}/runtime/').data['components'][0]
        self.assertEqual(state['navigation'],c['navigation'])
        self.assertEqual(state['detail_version_id'],self.detail.pk)

    def test_direct_and_indirect_detail_reference_cycles_are_rejected(self):
        self.assertEqual(self.client.put(self.url,{'detail_version_id':self.version.pk},format='json').status_code,400)
        self.assertEqual(self.client.put(self.url,self.config,format='json').status_code,200)
        response=self.client.put(f'/api/v1/twin/components/{self.detail_component.pk}/binding/',{'detail_version_id':self.version.pk},format='json')
        self.assertEqual(response.status_code,400)
        self.assertFalse(TwinComponentBinding.objects.filter(component=self.detail_component).exists())

    def test_draft_detail_invalid_navigation_and_wrong_screen_entry_are_rejected(self):
        for patch in [{'navigation':{'role':'guess'}},{'navigation':{'label':'a'*129}},{'navigation':{'script':'exec'}},{'detail_version_id':'bad'}]:
            self.assertEqual(self.client.put(self.url,patch,format='json').status_code,400)
        self.detail.status='pending_review';self.detail.save()
        self.assertEqual(self.client.put(self.url,self.config,format='json').status_code,400)
        self.assertEqual(self.client.get(f'/api/v1/twin/versions/{self.detail.pk}/scene/').status_code,404)
        # 2026-10-31：入口组件不属于该版本 → **400**（原断言 404）。
        # 改动原因：与 `/screens/<t>/publish/` 统一——同一个错误不该一个 404（Django 英文原文）
        # 一个 400（中文）。判据抽成 `_root_component_or_error` 一处，两个入口共用。
        self.assertEqual(self.client.post('/api/v1/twin/screens/warehouse/',{'version_id':self.version.pk,'root_component_id':self.detail_component.pk},format='json').status_code,400)

    def test_screen_entry_is_persisted_independently_for_each_screen(self):
        for target,entry in [('warehouse',self.component.pk),('twin',None)]:
            response=self.client.post(f'/api/v1/twin/screens/{target}/',{'version_id':self.version.pk,'root_component_id':entry},format='json')
            self.assertEqual(response.status_code,200,response.data)
            self.assertEqual(response.data['root_component_id'],entry)
            self.assertEqual(self.client.get(f'/api/v1/twin/screens/{target}/runtime/').data['root_component_id'],entry)

    def test_revoked_detail_scope_hides_reference_and_endpoint(self):
        self.client.put(self.url,self.config,format='json')
        self.detail.asset.space_zone=self.world.zone_b;self.detail.asset.save()
        user=get_user_model().objects.create_user('navigation-fabric');UserWorkshop.objects.create(user=user,workshop='fabric')
        self.client.force_login(user)
        self.assertIsNone(self.client.get(self.url).data['detail_version_id'])
        scene=self.client.get(f'/api/v1/twin/versions/{self.version.pk}/scene/')
        self.assertIsNone(scene.data['version']['components'][0]['detail_version_id'])
        self.assertEqual(self.client.get(f'/api/v1/twin/versions/{self.detail.pk}/scene/').status_code,404)

    def test_wcs_heartbeat_timeout_is_observation_not_status_mutation(self):
        wh=Warehouse.objects.create(code='WCS-WH',name='立库')
        equipment=WcsEquipment.objects.create(code='STACKER',name='堆垛机',equipment_type='stacker',warehouse=wh,status='online',last_seen_at=timezone.now()-timedelta(minutes=5))
        response=self.client.put(self.url,{'business':{'kind':'equipment','id':equipment.pk},'mappings':{'online':'business.online','status':'business.status'}},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertFalse(response.data['values']['online']['value'])
        self.assertEqual(response.data['values']['status']['value'],'online')
        equipment.refresh_from_db();self.assertEqual(equipment.status,'online')
