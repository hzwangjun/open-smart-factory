import copy
import tempfile
from pathlib import Path
from datetime import timedelta
from unittest.mock import patch
from django.test import TestCase, SimpleTestCase
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.exceptions import ValidationError
from .models import ThingModel, ThingProperty, Device, IotSource, IotCollectJob, NorthboundSystem, DataPoint
from .iot_service import enqueue, process_job, validate_source
from .telemetry import ingest
from .simulation_devices import bag_definition, DeviceStore, validate

class CollectionTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser('iot-admin',password='test')
        self.client=APIClient();self.client.force_login(self.user)
        self.model=ThingModel.objects.create(code='MODEL',name='设备')
        ThingProperty.objects.create(thing_model=self.model,identifier='temperature',name='温度',data_type='float',max_value=300)
        self.device=Device.objects.create(code='D',name='设备',thing_model=self.model)
        self.source=IotSource.objects.create(code='PLC',name='PLC',kind='modbus_tcp',device=self.device,thing_model=self.model,enabled=True,config={'host':'127.0.0.1','port':15020},mappings={'temperature':'holding:0:float32'},created_by=self.user)
    def readings(self,value=150):
        return [{'external_id':'A1','name':'制袋机','values':{'temperature':value},'collected_at':timezone.now().isoformat()}]
    def run_job(self,operation='collect',value=150):
        job=enqueue(self.source,self.user,operation)
        with patch('openplatform.iot_service.read_source',return_value=self.readings(value)):process_job(job.pk)
        job.refresh_from_db();return job
    def test_preview_has_no_write_collect_tracks_provenance(self):
        self.assertEqual(self.run_job('preview').status,'succeeded');self.assertFalse(DataPoint.objects.exists())
        self.assertEqual(self.run_job().status,'succeeded')
        self.assertEqual(DataPoint.objects.get().source_id,self.source.pk)
        self.device.refresh_from_db();self.assertEqual(self.device.status,'online')
    def test_invalid_value_does_not_partially_ingest(self):
        self.assertEqual(self.run_job(value=999).status,'failed');self.assertFalse(DataPoint.objects.exists())
    def test_changed_endpoint_rejects_queued_job(self):
        job=enqueue(self.source,self.user)
        self.source.config['port']=15021;self.source.save()
        with patch('openplatform.iot_service.read_source') as reader:process_job(job.pk)
        reader.assert_not_called();job.refresh_from_db();self.assertEqual(job.status,'failed')
    def test_disabled_inflight_source_does_not_ingest(self):
        job=enqueue(self.source,self.user)
        def read(source):
            IotSource.objects.filter(pk=source.pk).update(enabled=False)
            return self.readings()
        with patch('openplatform.iot_service.read_source',side_effect=read):process_job(job.pk)
        job.refresh_from_db();self.assertEqual(job.status,'failed');self.assertFalse(DataPoint.objects.exists())
    def test_unique_source_ownership_and_stale_delivery(self):
        other=IotSource(code='OTHER',name='Other',kind='modbus_tcp',device=self.device,thing_model=self.model,enabled=True,config=self.source.config,mappings=self.source.mappings)
        with self.assertRaises(ValidationError):validate_source(other)
        with self.assertRaises(ValidationError):ingest(self.device,{'message_id':'http','values':{'temperature':5},'collected_at':timezone.now().isoformat()})
        ingest(self.device,{'message_id':'stale','values':{'temperature':5},'collected_at':(timezone.now()-timedelta(hours=1)).isoformat()},source=self.source)
        self.device.refresh_from_db();self.assertNotEqual(self.device.status,'online')
    def test_api_directory_preview_sync_and_repeat_are_stable(self):
        system=NorthboundSystem.objects.create(code='WCS',name='WCS',base_url='http://127.0.0.1:8930')
        self.source.device=None;self.source.kind='api';self.source.system=system;self.source.config={'path':'/api/devices','items_path':'items','id_path':'code'};self.source.mappings={'temperature':'values.temperature'};self.source.save()
        self.assertEqual(self.run_job('preview').result['created'],0)
        self.assertEqual(self.run_job('sync').result['created'],1)
        imported=Device.objects.get(external_source=self.source);identity=imported.pk
        self.assertEqual(self.run_job('sync').result['created'],0)
        self.assertEqual(Device.objects.get(external_source=self.source).pk,identity)
    def test_bad_directory_batch_rolls_back_catalog(self):
        system=NorthboundSystem.objects.create(code='WCS',name='WCS',base_url='http://127.0.0.1:8930')
        self.source.device=None;self.source.kind='api';self.source.system=system;self.source.config={'path':'/api/devices','id_path':'code'};self.source.mappings={'temperature':'temperature'};self.source.save()
        job=enqueue(self.source,self.user,'sync');rows=self.readings()+[{**self.readings(999)[0],'external_id':'A2'}]
        with patch('openplatform.iot_service.read_source',return_value=rows):process_job(job.pk)
        self.assertFalse(Device.objects.filter(external_source=self.source).exists())
    def test_embedded_console_uses_authenticated_fixed_proxy(self):
        response=self.client.get('/api/v1/open/iot/simulator/console/')
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'/api/v1/open/iot/simulator/console/simulator_ui.js')
        self.assertEqual(response['X-Frame-Options'],'SAMEORIGIN')
        js=self.client.get('/api/v1/open/iot/simulator/console/simulator_ui.js')
        self.assertContains(js,'X-CSRFToken')
        self.assertContains(js,'/api/v1/open/iot/simulator/console/api/definitions')
        with patch('openplatform.http_client.request_json',return_value=(200,{'revision':1})) as request:
            response=self.client.post('/api/v1/open/iot/simulator/console/api/definitions',{'revision':0,'action':'save'},format='json')
        self.assertEqual(response.status_code,200)
        self.assertEqual(request.call_args.args[0],'http://127.0.0.1:8930/api/definitions')
        self.assertEqual(self.client.get('/api/v1/open/iot/simulator/console/api/other').status_code,400)

    def test_admin_boundary_and_config_validation(self):
        self.user.is_staff=False;self.user.save()
        self.assertEqual(self.client.get('/api/v1/open/iot/sources/').status_code,403)
        self.source.config={'host':'0.0.0.0'}
        with self.assertRaises(ValidationError):validate_source(self.source)

class SimulatorConfigTests(SimpleTestCase):
    def test_custom_device_persists_and_revision_guards_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            store=DeviceStore(Path(directory)/'devices.json')
            device=bag_definition();device.update(code='MY-CNC',name='我的加工中心',category='CNC',unit_id=2,topic='factory/CNC')
            store.update({'revision':0,'device':device})
            restored=DeviceStore(store.path)
            self.assertEqual(len(restored.machines),2);self.assertEqual(restored.machines[1].code,'MY-CNC')
            with self.assertRaises(ValueError):store.update({'revision':0,'device':device})
    def test_conflicting_addresses_and_topics_rejected(self):
        d=bag_definition();d['properties'][2]['address']='holding:1:float32'
        with self.assertRaises(Exception):validate([d])
        a=bag_definition();b=copy.deepcopy(a);b['code']='SECOND';b['unit_id']=2
        with self.assertRaises(ValueError):validate([a,b])
    def test_offline_does_not_forge_fresh_timestamps(self):
        from .simulation_devices import SimulatedDevice
        device=SimulatedDevice(bag_definition());device.control({'scenario':'offline'})
        before=device.collected_at;device.tick();self.assertEqual(device.collected_at,before)
        device.control({'scenario':'run'});device.tick();self.assertNotEqual(device.collected_at,before)
