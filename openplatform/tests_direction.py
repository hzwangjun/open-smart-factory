from django.test import TestCase
from django.contrib.auth import get_user_model
from django.apps import apps
from importlib import import_module
from openplatform.models import NorthboundSystem, NorthboundApi
from openplatform.connection_models import IotSource

class IntegrationDirectionTests(TestCase):
    def setUp(self):
        self.admin=get_user_model().objects.create_superuser('direction-admin','d@example.test','test')
        self.user=get_user_model().objects.create_user('direction-user',password='test')
        self.n=NorthboundSystem.objects.create(code='ERP',name='上游',business_direction='north')
        self.s=NorthboundSystem.objects.create(code='WCS',name='下游',business_direction='south')
        self.u=NorthboundSystem.objects.create(code='UNKNOWN',name='待处理',business_direction='unclassified')
        self.na=NorthboundApi.objects.create(system=self.n,code='A',name='上游接口',direction='in',path='/a')
        self.sa=NorthboundApi.objects.create(system=self.s,code='B',name='下游接口',direction='out',path='/b')
        self.client.force_login(self.admin)

    def test_direction_filters_and_reclassification_preserve_api(self):
        def rows(path):
            r=self.client.get(path);self.assertEqual(r.status_code,200,r.content)
            d=r.json();return d.get('results',d.get('items',d)) if isinstance(d,dict) else d
        self.assertEqual({x['code'] for x in rows('/api/v1/open/northbound/systems/?business_direction=unclassified')},{'UNKNOWN'})
        self.assertEqual({x['code'] for x in rows('/api/v1/open/northbound/apis/?business_direction=north')},{'A'})
        self.assertEqual({x['code'] for x in rows('/api/v1/open/northbound/apis/?business_direction=south')},{'B'})
        r=self.client.patch(f'/api/v1/open/northbound/systems/{self.u.pk}/',{'business_direction':'south'},content_type='application/json')
        self.assertEqual(r.status_code,200,r.content)
        self.assertEqual({x['code'] for x in rows('/api/v1/open/northbound/systems/?business_direction=south')},{'WCS','UNKNOWN'})
        self.assertEqual(self.sa.system_id,self.s.pk)
        self.assertEqual(self.client.get('/api/v1/open/northbound/apis/?business_direction=unknown').status_code,400)

    def test_iot_metadata_and_source_reject_north_system(self):
        from openplatform.iot_views import SourceSerializer
        r = self.client.get('/api/v1/open/iot/metadata/')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual({x['code'] for x in r.json()['systems']}, {'WCS'})
        serializer = SourceSerializer(data={'code':'TEST', 'name':'测试', 'kind':'api', 'system':self.n.pk})
        self.assertFalse(serializer.is_valid())
        self.assertIn('南向系统', str(serializer.errors))

    def test_system_write_rejects_unclassified_without_deleting_existing_records(self):
        r = self.client.post('/api/v1/open/northbound/systems/',
                             {'code':'NEW', 'name':'新系统', 'business_direction':'unclassified'},
                             content_type='application/json')
        self.assertEqual(r.status_code, 400, r.content)
        r = self.client.patch(f'/api/v1/open/northbound/systems/{self.n.pk}/',
                              {'business_direction':'unclassified'}, content_type='application/json')
        self.assertEqual(r.status_code, 400, r.content)
        self.u.refresh_from_db()
        self.assertEqual(self.u.business_direction, 'unclassified')

    def test_linked_south_system_cannot_be_moved_north(self):
        IotSource.objects.create(code='SRC-LINK', name='采集', kind='api', system=self.s)
        r = self.client.patch(f'/api/v1/open/northbound/systems/{self.s.pk}/',
                              {'business_direction':'north'}, content_type='application/json')
        self.assertEqual(r.status_code,400,r.content)
        self.s.refresh_from_db()
        self.assertEqual(self.s.business_direction,'south')

    def test_existing_iot_systems_become_south_others_unclassified(self):
        IotSource.objects.create(code='SRC',name='采集',kind='api',system=self.s)
        import_module('openplatform.migrations.0013_classify_integration_systems').classify_existing(apps,None)
        for x in (self.n,self.s,self.u):x.refresh_from_db()
        self.assertEqual(self.s.business_direction,'south')
        self.assertEqual(self.n.business_direction,'unclassified')
        self.assertEqual(self.u.business_direction,'unclassified')
