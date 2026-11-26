import tempfile
import uuid
from unittest.mock import patch
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.cache import cache
from rest_framework.test import APIClient
from .models import TwinModelAsset,TwinAssetVersion,TwinLightweightJob,TwinAssetNode
from .import_service import process_job,publish_version


class ConfirmImportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        override=override_settings(MEDIA_ROOT=self.temp.name);override.enable();self.addCleanup(override.disable)
        self.user=get_user_model().objects.create_superuser('importer',password='test')
        self.client=APIClient();self.client.force_login(self.user)

    def prepare(self):
        import trimesh
        raw=trimesh.creation.box().export(file_type='glb')
        response=self.client.post('/api/v1/twin/imports/prepare/',{'file':SimpleUploadedFile('warehouse.glb',raw),'version_no':'v1','units':'m'},format='multipart')
        self.assertEqual(response.status_code,201,response.data)
        return response.data

    def test_prepare_convert_confirm_publish_has_one_asset_source(self):
        data=self.prepare();version=TwinAssetVersion.objects.get(pk=data['version']['id'])
        self.assertTrue(version.asset.is_staging);self.assertFalse(version.import_confirmed)
        self.assertEqual(self.client.get('/api/v1/twin/assets/').data['total'],0)
        self.assertEqual(self.client.get('/api/v1/twin/model-nodes/').data['total'],0)
        self.assertEqual(self.client.post(f'/api/v1/twin/versions/{version.id}/confirm-import/',{},format='json').status_code,400)
        self.assertTrue(process_job(data['job']['id']))
        self.assertEqual(self.client.post(f'/api/v1/twin/versions/{version.id}/publish/').status_code,400)
        self.assertEqual(self.client.get('/api/v1/twin/model-nodes/').data['total'],0)
        result=self.client.post(f'/api/v1/twin/versions/{version.id}/confirm-import/',{'name':'整体仓库'},format='json')
        self.assertEqual(result.status_code,200,result.data)
        self.assertTrue(result.data['import_confirmed'])
        self.assertEqual(self.client.get('/api/v1/twin/assets/').data['total'],1)
        nodes=self.client.get('/api/v1/twin/model-nodes/').data
        self.assertGreater(nodes['total'],0);self.assertEqual(nodes['items'][0]['asset_name'],'整体仓库')
        self.assertEqual(self.client.get('/api/v1/twin/model-nodes/?kw=不存在的模型').data['total'],0)
        self.assertEqual(self.client.post(f'/api/v1/twin/versions/{version.id}/publish/').status_code,200)
        releases=self.client.get('/api/v1/twin/model-releases/').data
        self.assertEqual(releases['total'],1);self.assertEqual(releases['items'][0]['asset_id'],version.asset_id)
        self.assertEqual(self.client.get('/api/v1/twin/model-releases/?kw=不存在的模型').data['total'],0)
        # Confirmation is idempotent; repeating does not create another asset.
        self.assertEqual(self.client.post(f'/api/v1/twin/versions/{version.id}/confirm-import/').status_code,200)
        self.assertEqual(TwinModelAsset.objects.count(),1)

    def test_bad_format_does_not_leave_empty_asset(self):
        response=self.client.post('/api/v1/twin/imports/prepare/',{'file':SimpleUploadedFile('test.dwg',b'dwg'),'version_no':'v1'},format='multipart')
        self.assertEqual(response.status_code,400)
        self.assertFalse(TwinModelAsset.objects.exists())

    def test_latest_confirmed_version_drives_nodes_not_unconfirmed_upload(self):
        import trimesh
        data=self.prepare();self.assertTrue(process_job(data['job']['id']))
        version=TwinAssetVersion.objects.get(pk=data['version']['id'])
        self.client.post(f'/api/v1/twin/versions/{version.id}/confirm-import/')
        original=self.client.get('/api/v1/twin/model-nodes/').data
        upload=self.client.post(f'/api/v1/twin/assets/{version.asset_id}/versions/',{'file':SimpleUploadedFile('sphere.glb',trimesh.creation.icosphere().export(file_type='glb')),'version_no':'v2','defer_import':'1','units':'m'},format='multipart')
        self.assertEqual(upload.status_code,201,upload.data)
        self.assertTrue(process_job(upload.data['job']['id']))
        self.assertEqual(self.client.get('/api/v1/twin/model-nodes/').data['items'][0]['version_no'],'v1')
        self.client.post(f"/api/v1/twin/versions/{upload.data['version']['id']}/confirm-import/")
        self.assertEqual(self.client.get('/api/v1/twin/model-nodes/').data['items'][0]['version_no'],'v2')

    def test_ai_can_prepare_without_precreating_asset(self):
        from openplatform.models import AiProvider
        provider=AiProvider.objects.create(name='Generator',kind='custom',base_url='https://example.com/v1',model_name='model',api_key='key',model_generation='skill')
        body={'provider_id':provider.id,'prompt':'一个货架','version_no':'v1','request_id':str(uuid.uuid4())}
        result=self.client.post('/api/v1/twin/generation/prepare/',body,format='json')
        self.assertEqual(result.status_code,202,result.data)
        duplicate=self.client.post('/api/v1/twin/generation/prepare/',body,format='json')
        self.assertEqual(duplicate.data['id'],result.data['id']);self.assertEqual(TwinModelAsset.objects.count(),1)
        self.assertEqual(self.client.get('/api/v1/twin/assets/').data['total'],0)
