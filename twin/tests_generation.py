import copy
import json
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from openplatform.models import AiProvider
from openplatform.http_client import IntegrationError
from openplatform.model_generation import submit, poll, validate_config
from .models import TwinModelAsset, TwinGenerationJob, TwinLightweightJob, TwinScreenScene
from .generation_service import process_generation, reap_generation_jobs
from .modeling_skill import build_model, parse_recipe
from .import_service import process_job
from .generation_download import download_model

RECIPE = {'nodes':[
    {'id':'rack','name':'货架','shape':'group'},
    {'id':'shelf','name':'层板','parent':'rack','shape':'box','size':[2,.1,1],'position':[0,1,0],'color':'#82a9cf'},
    {'id':'post','name':'立柱','parent':'rack','shape':'cylinder','size':[.1,2,.1],'position':[.9,1,.4]},
]}


class GenerationTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        override=override_settings(MEDIA_ROOT=self.temp.name);override.enable();self.addCleanup(override.disable)
        self.user=get_user_model().objects.create_superuser('generator',password='test')
        self.client=APIClient();self.client.force_login(self.user)
        self.asset=TwinModelAsset.objects.create(code='AI',name='AI模型')
        self.provider=AiProvider.objects.create(name='AI',kind='custom',base_url='https://example.com/v1',model_name='qwen',api_key='never-echo-this',model_generation='skill')

    def create(self, **extra):
        body={'provider_id':self.provider.id,'prompt':'两层货架','request_id':str(uuid.uuid4()),'version_no':'v1',**extra}
        return self.client.post(f'/api/v1/twin/assets/{self.asset.id}/generations/',body,format='json')

    @patch('twin.generation_service.call_ai',return_value=(200,{'text':json.dumps(RECIPE)}))
    def test_skill_to_glb_to_existing_import_and_review_flow(self, call):
        response=self.create();self.assertEqual(response.status_code,202,response.data)
        job=TwinGenerationJob.objects.get(pk=response.data['id'])
        self.assertTrue(process_generation(job.id))
        job.refresh_from_db();self.assertEqual(job.status,'succeeded',job.error_message)
        self.assertEqual(job.recipe,RECIPE)
        self.assertIsNotNone(job.version_id)
        conversion=job.version.jobs.get();self.assertEqual(conversion.status,'queued')
        self.assertTrue(process_job(conversion.id))
        job.version.refresh_from_db();self.assertEqual(job.version.status,'pending_review')
        self.assertTrue(job.version.components.filter(parent__isnull=False).exists())
        self.assertIn('层板',list(job.version.components.values_list('name',flat=True)))
        self.assertIn('货架',list(job.version.components.values_list('name',flat=True)))
        self.assertFalse(TwinScreenScene.objects.exists())
        data=self.client.get(f'/api/v1/twin/assets/{self.asset.id}/generations/').data
        self.assertNotIn('never-echo-this',json.dumps(data))
        self.assertNotIn('prompt',data['items'][0])
        call.assert_called_once()

    def test_request_id_is_idempotent_but_rejects_changed_content(self):
        ident=str(uuid.uuid4())
        a=self.create(request_id=ident);b=self.create(request_id=ident)
        self.assertEqual(a.data['id'],b.data['id']);self.assertEqual(TwinGenerationJob.objects.count(),1)
        self.assertEqual(self.create(request_id=ident,prompt='不同的模型').status_code,409)
        self.assertEqual(self.create().status_code,400)  # same reserved version

    @patch('twin.generation_service.call_ai')
    def test_cancel_during_generation_never_imports_result(self, call):
        job=TwinGenerationJob.objects.get(pk=self.create().data['id'])
        def cancel(*args,**kwargs):
            TwinGenerationJob.objects.filter(pk=job.id).update(status='cancelled')
            return 200,{'text':json.dumps(RECIPE)}
        call.side_effect=cancel
        process_generation(job.id);job.refresh_from_db()
        self.assertEqual(job.status,'cancelled');self.assertFalse(self.asset.versions.exists())

    @patch('twin.generation_service.call_ai',return_value=(200,{'text':'import os; os.system("echo unsafe")'}))
    def test_invalid_ai_output_fails_without_creating_version(self, call):
        job=TwinGenerationJob.objects.get(pk=self.create().data['id'])
        self.assertFalse(process_generation(job.id));job.refresh_from_db()
        self.assertEqual(job.status,'failed');self.assertIn('JSON',job.error_message)
        self.assertFalse(self.asset.versions.exists())

    @patch('twin.generation_service.submit',return_value='remote-123')
    @patch('twin.generation_service.poll',return_value=(100,'https://assets.meshy.ai/result.glb'))
    @patch('twin.generation_service.download_model')
    def test_direct_service_submits_once_polls_then_imports(self, download, poll_mock, submit_mock):
        self.provider.model_generation='meshy';self.provider.save()
        download.side_effect=lambda url,hosts,path,limit:build_model(RECIPE,path)
        job=TwinGenerationJob.objects.get(pk=self.create().data['id'])
        self.assertTrue(process_generation(job.id));job.refresh_from_db();self.assertEqual(job.remote_task_id,'remote-123')
        TwinGenerationJob.objects.filter(pk=job.id).update(next_poll_at=timezone.now()-timedelta(seconds=1))
        self.assertTrue(process_generation(job.id));job.refresh_from_db()
        self.assertEqual(job.status,'succeeded',job.error_message)
        self.assertEqual(submit_mock.call_count,1);self.assertEqual(poll_mock.call_count,1)
        self.assertIn('assets.meshy.ai',download.call_args.args[1])

    @patch('twin.generation_service.submit',side_effect=IntegrationError('连接超时'))
    def test_uncertain_remote_submission_is_not_automatically_repeated(self, submit_mock):
        self.provider.model_generation='meshy';self.provider.save()
        job=TwinGenerationJob.objects.get(pk=self.create().data['id'])
        self.assertFalse(process_generation(job.id));self.assertFalse(process_generation(job.id))
        self.assertEqual(submit_mock.call_count,1)
        self.assertEqual(self.client.post(f'/api/v1/twin/generation/jobs/{job.id}/retry/').status_code,400)

    def test_expired_remote_poll_can_resume_without_new_submission(self):
        self.provider.model_generation='meshy';self.provider.save()
        job=TwinGenerationJob.objects.get(pk=self.create().data['id'])
        TwinGenerationJob.objects.filter(pk=job.id).update(status='failed',remote_task_id='known-task')
        response=self.client.post(f'/api/v1/twin/generation/jobs/{job.id}/retry/')
        self.assertEqual(response.status_code,200);self.assertEqual(response.data['status'],'remote')

    def test_generation_options_permissions_and_provider_validation(self):
        options=self.client.get('/api/v1/twin/generation/providers/').data
        self.assertEqual(options['items'][0]['modes'],['3d','2.5d'])
        self.assertNotIn('api_key',json.dumps(options));self.assertNotIn('base_url',json.dumps(options))
        self.assertEqual(self.create(provider_id='invalid').status_code,400)
        self.provider.enabled=False;self.provider.save()
        self.assertEqual(self.create().status_code,400)
        reader=get_user_model().objects.create_user('reader')
        self.client.force_login(reader)
        self.assertFalse(self.client.get('/api/v1/twin/generation/providers/').data['can_generate'])
        self.assertIn(self.create().status_code,(403,404))

    def test_provider_configuration_masks_key_and_rejects_unsafe_paths(self):
        data={'name':'Native','model_generation':'custom','api_key':'secret-new','generation_config':{'submit_path':'/generate','status_path':'/tasks/{task_id}','download_hosts':['assets.example.com']}}
        result=self.client.post('/api/v1/open/ai-providers/',data,format='json')
        self.assertEqual(result.status_code,201,result.data)
        self.assertNotIn('secret-new',json.dumps(result.data))
        bad=self.client.patch(f'/api/v1/open/ai-providers/{self.provider.id}/',{'model_generation':'custom','generation_config':{'submit_path':'https://evil.com'}},format='json')
        self.assertEqual(bad.status_code,400)
        self.provider.refresh_from_db();self.assertEqual(self.provider.model_generation,'skill')

    def test_stuck_worker_is_failed_without_resubmission(self):
        job=TwinGenerationJob.objects.get(pk=self.create().data['id'])
        TwinGenerationJob.objects.filter(pk=job.id).update(status='submitting',updated_at=timezone.now()-timedelta(minutes=6))
        reap_generation_jobs();job.refresh_from_db();self.assertEqual(job.status,'failed')

    @patch('twin.generation_service.call_ai')
    def test_revoked_user_permission_prevents_queued_generation(self, call):
        job=TwinGenerationJob.objects.get(pk=self.create().data['id'])
        self.user.is_staff=False;self.user.save()
        self.assertFalse(process_generation(job.id));call.assert_not_called()

    @patch('twin.generation_service.call_ai')
    def test_provider_change_does_not_send_queued_prompt_to_new_server(self, call):
        job=TwinGenerationJob.objects.get(pk=self.create().data['id'])
        self.provider.base_url='https://changed.example.com';self.provider.save()
        self.assertFalse(process_generation(job.id));call.assert_not_called()


class ModelingTests(SimpleTestCase):
    def test_25d_is_low_relief_and_preserves_groups(self):
        import trimesh
        with tempfile.TemporaryDirectory() as folder:
            full,shallow=Path(folder)/'full.glb',Path(folder)/'shallow.glb'
            build_model(RECIPE,full);build_model(RECIPE,shallow,'2.5d')
            a,b=trimesh.load_scene(full),trimesh.load_scene(shallow)
            self.assertAlmostEqual(b.extents[1],a.extents[1]*.15,places=5)
            self.assertEqual(set(a.graph.nodes),set(b.graph.nodes))

    def test_invalid_spec_does_not_execute_code_or_accept_nonfinite_geometry(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'output.glb'
            for recipe in ({'code':'print(1)'},{'nodes':[{'id':'a','shape':'script'}]}, {'nodes':[{'id':'a','shape':'box','size':[1,float('nan'),1]}]}, {'nodes':[{'id':'a','shape':'group','parent':'a'}]}):
                with self.subTest(recipe=recipe), self.assertRaises(ValueError):
                    build_model(recipe,path)
            self.assertFalse(path.exists())
        self.assertEqual(parse_recipe('```json\n'+json.dumps(RECIPE)+'\n```'),RECIPE)

    @patch('openplatform.model_generation.request_json')
    def test_meshy_and_tripo_official_contracts(self, http):
        from types import SimpleNamespace
        provider=SimpleNamespace(enabled=True,model_generation='meshy',base_url='https://api.meshy.ai',model_name='latest',api_key='secret',generation_config={})
        job=SimpleNamespace(prompt='rack',mode='3d',request_id=uuid.uuid4())
        http.return_value=(202,{'result':'task-1'})
        self.assertEqual(submit(provider,job),'task-1');self.assertEqual(http.call_args.kwargs['payload']['mode'],'preview')
        http.return_value=(200,{'status':'SUCCEEDED','progress':100,'model_urls':{'glb':'https://assets.meshy.ai/a.glb'}})
        self.assertEqual(poll(provider,'task-1')[1],'https://assets.meshy.ai/a.glb')
        provider.model_generation='tripo';provider.base_url='https://openapi.tripo3d.ai/v3';provider.model_name='v3.1-20260211'
        http.return_value=(200,{'code':0,'data':{'task_id':'task-2'}})
        self.assertEqual(submit(provider,job),'task-2');self.assertTrue(http.call_args.kwargs['payload']['generate_parts'])
        http.return_value=(200,{'code':0,'data':{'status':'success','output':{'model_url':'https://cdn.tripo3d.ai/a.glb'}}})
        self.assertEqual(poll(provider,'task-2')[1],'https://cdn.tripo3d.ai/a.glb')

    @patch('twin.generation_download.socket.getaddrinfo',return_value=[(2,1,6,'',('127.0.0.1',443))])
    def test_remote_model_cannot_download_local_files_or_internal_hosts(self, dns):
        with tempfile.TemporaryDirectory() as folder:
            for url,hosts in [('file:///etc/passwd',[]),('https://evil.test/a.glb',['assets.example.com']),('https://assets.example.com/a.glb',['assets.example.com'])]:
                with self.subTest(url=url),self.assertRaises(IntegrationError):
                    download_model(url,hosts,Path(folder)/'result.glb',1000)

    @patch('twin.generation_download.socket.getaddrinfo',return_value=[(2,1,6,'',('8.8.8.8',443))])
    @patch('twin.generation_download.PinnedHTTPS')
    def test_download_checks_stream_size_and_sends_no_service_credentials(self, conn, dns):
        response=conn.return_value.__enter__.return_value.getresponse.return_value
        response.status=200;response.getheader.side_effect=lambda key:None
        response.read.side_effect=[b'glTF'+b'x'*100,b'']
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(IntegrationError):
            download_model('https://assets.example.com/model.glb?signature=private',['assets.example.com'],Path(folder)/'model.glb',50)
        sent=conn.return_value.__enter__.return_value.request.call_args.kwargs['headers']
        self.assertNotIn('Authorization',sent)
