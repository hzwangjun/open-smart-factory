from datetime import timedelta
from unittest.mock import patch
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.test import TestCase, SimpleTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from .models import (Device, ThingModel, ThingProperty, DataPoint, TelemetryMessage,
    AiProvider, NorthboundSystem, NorthboundApi, FieldMapping, IntegrationCall)
from .telemetry import ingest
from .http_client import request_json, IntegrationError


class RuntimeTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser('runtime',password='test')
        self.client=APIClient();self.client.force_login(self.user)
        self.model=ThingModel.objects.create(code='TM',name='测试')
        ThingProperty.objects.create(thing_model=self.model,identifier='temperature',name='温度',data_type='float',scale=.1,min_value=0,max_value=100)
        ThingProperty.objects.create(thing_model=self.model,identifier='running',name='运行',data_type='bool')
        self.device=Device.objects.create(code='DEV',name='设备',thing_model=self.model,ingest_token_hash=make_password('gateway-token'))

    def report(self, **override):
        return {'message_id':'m1','collected_at':timezone.now().isoformat(),'values':{'temperature':250,'running':True},**override}

    def test_real_token_ingress_and_no_session_fallback(self):
        url='/api/v1/open/ingest/DEV/'
        self.assertEqual(self.client.post(url,self.report(),format='json').status_code,401)
        result=self.client.post(url,self.report(),format='json',HTTP_AUTHORIZATION='Bearer gateway-token')
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(DataPoint.objects.get(identifier='temperature').num_value,25)
        self.device.refresh_from_db();self.assertEqual(self.device.status,'online')

    def test_duplicate_and_late_delivery_do_not_overwrite_current(self):
        first=self.report()
        self.assertFalse(ingest(self.device,first)['duplicate'])
        self.assertTrue(ingest(self.device,first)['duplicate'])
        self.assertEqual(TelemetryMessage.objects.count(),1)
        late=self.report(message_id='late',collected_at=(timezone.now()-timedelta(hours=1)).isoformat(),values={'temperature':100})
        self.assertEqual(ingest(self.device,late)['updated'],0)
        self.assertEqual(DataPoint.objects.get(identifier='temperature').num_value,25)

    def test_invalid_batch_is_atomic(self):
        from rest_framework.exceptions import ValidationError
        for values in ({'temperature':'nan'},{'unknown':1},{'temperature':2000},{'running':'true'}):
            with self.assertRaises(ValidationError):ingest(self.device,self.report(values=values))
        self.assertEqual(DataPoint.objects.count(),0)
        self.assertEqual(TelemetryMessage.objects.count(),0)

    def test_rotation_invalidates_old_key(self):
        result=self.client.post(f'/api/v1/open/devices/{self.device.id}/ingest-token/',{},format='json')
        self.assertEqual(result.status_code,200)
        self.assertNotIn('ingest_token_hash',self.client.get('/api/v1/open/devices/').content.decode())
        self.assertEqual(self.client.post('/api/v1/open/ingest/DEV/',self.report(),format='json',HTTP_AUTHORIZATION='Bearer gateway-token').status_code,401)
        self.assertEqual(self.client.post('/api/v1/open/ingest/DEV/',self.report(),format='json',HTTP_AUTHORIZATION='Bearer '+result.data['token_plain_once']).status_code,200)

    def make_api(self,direction='out'):
        system=NorthboundSystem.objects.create(code='ERP',name='ERP',base_url='http://127.0.0.1:9001',inbound_token_hash=make_password('erp-token'))
        api=NorthboundApi.objects.create(system=system,code='ORDER',name='订单',path='/orders',direction=direction)
        FieldMapping.objects.create(api=api,source_field='no',target_field='orderNo',is_required=True)
        return api

    @patch('openplatform.adapters.request_json',return_value=(200,{'accepted':True}))
    def test_outbound_actual_mapping_and_idempotency(self,send):
        api=self.make_api();url=f'/api/v1/open/northbound/apis/{api.id}/execute/'
        payload={'payload':{'no':'WO-1'},'request_id':'unique'}
        self.assertEqual(self.client.post(url,payload,format='json').status_code,200)
        self.assertEqual(send.call_args.kwargs['payload'],{'orderNo':'WO-1'})
        self.assertEqual(self.client.post(url,payload,format='json').status_code,409)
        self.assertEqual(send.call_count,1)
        self.assertNotIn('WO-1',str(list(IntegrationCall.objects.values())))

    @patch('openplatform.adapters.request_json',side_effect=IntegrationError('连接失败'))
    def test_ai_error_persisted_without_prompt_or_key(self,send):
        provider=AiProvider.objects.create(name='LLM',base_url='http://127.0.0.1:1234/v1',model_name='model',api_key='secret-key')
        response=self.client.post(f'/api/v1/open/ai-providers/{provider.id}/invoke/',{'prompt':'private-prompt','request_id':'ai-1'},format='json')
        self.assertEqual(response.status_code,502)
        call=IntegrationCall.objects.get();self.assertEqual(call.status,'failed')
        self.assertNotIn('private-prompt',str(list(IntegrationCall.objects.values())))
        self.assertNotIn('secret-key',response.content.decode())

    @patch('openplatform.adapters.request_json',return_value=(200,{'message':{'content':'connected'}}))
    def test_ollama_protocol(self,send):
        provider=AiProvider.objects.create(name='Local',kind='ollama',base_url='http://127.0.0.1:11434',model_name='test')
        response=self.client.post(f'/api/v1/open/ai-providers/{provider.id}/invoke/',{'prompt':'ping','request_id':'ollama-1'},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(response.data['result']['text'],'connected')
        self.assertTrue(send.call_args.args[0].endswith('/api/chat'))

    def test_inbound_token_and_mapping_receipt(self):
        api=self.make_api('in');url='/api/v1/open/receive/ERP/ORDER/'
        self.assertEqual(self.client.post(url,{'no':'WO-2'},format='json').status_code,401)
        headers={'HTTP_AUTHORIZATION':'Bearer erp-token','HTTP_IDEMPOTENCY_KEY':'erp-1'}
        result=self.client.post(url,{'no':'WO-2'},format='json',**headers)
        self.assertEqual(result.status_code,202,result.data)
        receipt=IntegrationCall.objects.get(kind='inbound');self.assertEqual(receipt.result,{'orderNo':'WO-2'})
        self.assertTrue(self.client.post(url,{'no':'WO-2'},format='json',**headers).data['duplicate'])
        self.assertEqual(self.client.post(url,{'no':'different'},format='json',**headers).status_code,409)

    def test_mcp_env_never_read_back(self):
        result=self.client.post('/api/v1/open/mcp-servers/',{'name':'Remote','transport':'http','url':'http://localhost:9000','env_json':'{"TOKEN":"super-secret"}'},format='json')
        self.assertEqual(result.status_code,201,result.data)
        self.assertNotIn('super-secret',result.content.decode())
        self.assertNotIn('super-secret',self.client.get('/api/v1/open/mcp-servers/').content.decode())

    def test_non_admin_cannot_trigger_external_calls(self):
        self.client.force_login(get_user_model().objects.create_user('limited'))
        self.assertEqual(self.client.post('/api/v1/open/ai-providers/1/invoke/',{},format='json').status_code,403)

    def test_runtime_audit_admin_records_are_read_only(self):
        from django.contrib import admin
        from .models import TelemetrySample
        from django.test import RequestFactory
        request = RequestFactory().get('/admin/')
        request.user = self.user
        for model in (TelemetryMessage, TelemetrySample, IntegrationCall):
            registration = admin.site._registry[model]
            self.assertTrue(registration.has_view_permission(request))
            self.assertFalse(registration.has_add_permission(request))
            self.assertFalse(registration.has_change_permission(request))
            self.assertFalse(registration.has_delete_permission(request))


class HttpTransportTests(SimpleTestCase):
    def test_bounded_transport_reaches_real_local_http_server(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
                self.wfile.write(json.dumps({'echo':data}).encode())
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            code,data=request_json(f'http://127.0.0.1:{server.server_port}/',payload={'hello':'world'})
            self.assertEqual(code,200);self.assertEqual(data,{'echo':{'hello':'world'}})
        finally:server.shutdown();server.server_close();thread.join()

    def test_metadata_and_credential_urls_blocked(self):
        for url in ('file:///etc/passwd','http://user:secret@localhost/','http://169.254.169.254/latest/'):
            with self.assertRaises(IntegrationError):request_json(url)
