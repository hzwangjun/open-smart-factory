import tempfile
from pathlib import Path
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient
from .tests_base import TwinWorldMixin
from .models import TwinAssetNode, TwinModelAsset, TwinLightweightJob
from .import_service import process_job, reap_stuck_jobs


class ImportRuntimeTests(TwinWorldMixin, TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.override = override_settings(MEDIA_ROOT=self.temp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.world = self.make_world()
        self.user = get_user_model().objects.create_superuser('runtime', password='test')
        self.client = APIClient()
        self.client.force_login(self.user)
        self.asset = TwinModelAsset.objects.create(code='IMPORT', name='导入测试', space_zone=self.world.zone_a)

    def upload(self, name='mesh.stl', content=None):
        import trimesh
        content = content if content is not None else trimesh.creation.box().export(file_type='stl')
        return self.client.post(f'/api/v1/twin/assets/{self.asset.id}/versions/',
            {'file': SimpleUploadedFile(name, content), 'version_no': 'v1'}, format='multipart')

    def test_upload_convert_publish_bind_and_protected_download(self):
        response = self.upload()
        self.assertEqual(response.status_code, 201, response.data)
        data = response.data
        self.assertTrue(process_job(data['job']['id']))
        version = self.asset.versions.get()
        self.assertEqual(version.status, 'pending_review')
        self.assertEqual(version.triangle_count, 12)
        self.assertTrue(version.components.exists())
        published = self.client.post(f'/api/v1/twin/versions/{version.id}/publish/', {}, format='json')
        self.assertEqual(published.status_code, 200, published.data)
        node = TwinAssetNode.objects.create(code='NODE-A', node_type='machine', machine=self.world.machine_a, space_zone=self.world.zone_a)
        result = self.client.post(f'/api/v1/twin/nodes/{node.id}/model/', {'version_id': version.id}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        response = self.client.get(f'/api/v1/twin/versions/{version.id}/render/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b''.join(response.streaming_content).startswith(b'glTF'))
        self.client.logout()
        self.assertIn(self.client.get(f'/api/v1/twin/versions/{version.id}/render/').status_code, (401,403))

    def test_bad_file_fails_job_with_reason_and_retries(self):
        result = self.upload(content=b'invalid STL')
        self.assertEqual(result.status_code, 201)
        job_id = result.data['job']['id']
        self.assertFalse(process_job(job_id))
        job = TwinLightweightJob.objects.get(pk=job_id)
        self.assertEqual(job.status, 'failed')
        self.assertTrue(job.error_message)
        result = self.client.post(f'/api/v1/twin/jobs/{job_id}/retry/', {}, format='json')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['attempt_count'], 2)

    def test_duplicate_rejected_and_unreviewed_cannot_publish(self):
        result = self.upload()
        self.assertEqual(self.upload().status_code, 400)
        self.assertEqual(self.client.post(f"/api/v1/twin/versions/{result.data['version']['id']}/publish/", {}, format='json').status_code, 400)

    @override_settings(TWIN_MAX_UPLOAD_MB=1)
    def test_upload_limit_matches_capabilities_and_checks_actual_stream_size(self):
        from rest_framework.exceptions import ValidationError
        from .import_service import upload_model
        self.assertEqual(self.client.get('/api/v1/twin/capabilities/').data['max_upload_mb'], 1)
        # Reject declared oversize before storing anything.
        rejected = self.upload(content=b'x' * (1024 * 1024 + 1))
        self.assertEqual(rejected.status_code, 400)
        self.assertIn('1MB', str(rejected.data))
        # A lying size declaration must not bypass the streamed-byte guard.
        uploaded = SimpleUploadedFile('large.stl', b'x' * (1024 * 1024 + 1))
        uploaded.size = 1
        with self.assertRaisesMessage(ValidationError, '1MB'):
            upload_model(self.asset, uploaded, 'v1', self.user, {})
        self.assertFalse(self.asset.versions.exists())
        self.assertFalse(TwinLightweightJob.objects.exists())

    @override_settings(TWIN_MAX_UPLOAD_MB=500)
    def test_source_larger_than_100mb_can_be_stored_and_queued_from_disk(self):
        from django.core.files import File
        from .import_service import upload_model, SCENE_RENDER_MAX_BYTES
        size = 100 * 1024 * 1024 + 1
        # 为什么要自己建文件、而不是用 TemporaryUploadedFile：
        #   在 Django 6.1 + 当前 Python 组合下，TemporaryUploadedFile / 临时文件
        #   在 close() 时会走 `self.unlink(self.name)`，而本机的 _safe_remove()
        #   只接受一个参数 —— 传两个直接 TypeError。这是框架侧的兼容问题，
        #   不是本项目代码的 bug，所以**不能靠跳过测试躲过去**。
        #   这条测试真正要证明的是"超过 100MB 的源文件也能落盘并入队"，
        #   跟"用哪个 UploadedFile 子类"无关：我们只依赖 upload_model 用到的那
        #   三个接口 —— name / size / chunks()，Django 的 File 全都提供。
        #
        # 为什么要 truncate：truncate 只修改文件的**逻辑长度**，不真的往磁盘写
        # 100MB 的 0 字节（稀疏文件），所以这条测试不会吃掉 100MB 磁盘。
        # 生命周期的删除义务也从框架手里拿回来了 —— 自己开的文件自己关、
        # 自己在 finally 里删，不依赖任何 close 钩子的实现细节。
        handle = tempfile.NamedTemporaryFile(suffix='.stl', delete=False)
        path = Path(handle.name)
        try:
            handle.truncate(size)
            handle.seek(0)
            uploaded = File(handle, name='large.stl')
            version, job = upload_model(
                self.asset, uploaded, 'large', self.user, {'model_scope': 'scene'})
        finally:
            handle.close()
            path.unlink(missing_ok=True)
        self.assertEqual(version.file_size_bytes, size)
        self.assertEqual(job.status, 'queued')
        self.assertEqual(SCENE_RENDER_MAX_BYTES, 100 * 1024 * 1024)

    def test_declarative_behavior_validation(self):
        url = f'/api/v1/twin/assets/{self.asset.id}/profile/'
        response = self.client.patch(url, {'properties': {'serial': '123'}, 'behaviors': [
            {'kind':'highlight', 'property':'temperature', 'threshold':80, 'color':'#ff0000'}]}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.patch(url, {'behaviors':[{'kind':'exec', 'property':'x'}]}, format='json').status_code, 400)

    def test_cross_workshop_asset_and_files_are_hidden(self):
        from common.models import UserWorkshop
        result = self.upload()
        other = get_user_model().objects.create_user('other')
        UserWorkshop.objects.create(user=other, workshop='bag')
        self.client.force_login(other)
        items = self.client.get('/api/v1/twin/assets/').data['items']
        self.assertNotIn(self.asset.id, [row['id'] for row in items])
        self.assertEqual(self.client.get(f'/api/v1/twin/assets/{self.asset.id}/versions/').status_code,404)
        self.assertEqual(self.client.get(f"/api/v1/twin/versions/{result.data['version']['id']}/source/").status_code,404)

    def test_worker_recovers_abandoned_job(self):
        from django.utils import timezone
        from datetime import timedelta
        job_id = self.upload().data['job']['id']
        TwinLightweightJob.objects.filter(pk=job_id).update(status='running', claimed_by='dead', started_at=timezone.now()-timedelta(hours=1))
        self.assertEqual(reap_stuck_jobs(),1)
        self.assertEqual(TwinLightweightJob.objects.get(pk=job_id).error_code,'timeout')

    def test_step_real_tessellation(self):
        from .conversion import capabilities
        if not capabilities()['cad_formats']:
            self.skipTest('CAD optional dependency is not installed')
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
        source = Path(self.temp.name)/'box.step'
        writer = STEPControl_Writer()
        writer.Transfer(BRepPrimAPI_MakeBox(100,200,300).Shape(), STEPControl_AsIs)
        writer.Write(str(source))
        result = self.upload('box.step',source.read_bytes())
        self.assertEqual(result.status_code,201,result.data)
        success = process_job(result.data['job']['id'])
        job = TwinLightweightJob.objects.get(pk=result.data['job']['id'])
        self.assertTrue(success, job.error_message)
        v=self.asset.versions.get()
        self.assertEqual((v.bbox_x,v.bbox_y,v.bbox_z),(100,200,300))

    def test_high_face_count_is_reduced_and_glb_reopens_without_scipy(self):
        import trimesh
        from .conversion import convert
        source = Path(self.temp.name) / 'dense.stl'
        output = Path(self.temp.name) / 'dense.glb'
        mesh = trimesh.creation.icosphere(subdivisions=6)
        source.write_bytes(mesh.export(file_type='stl'))
        report = convert(source, output, target=2000)
        self.assertEqual(report['in_triangles'], 81920)
        self.assertEqual(report['out_triangles'], 2000)
        reopened = trimesh.load_scene(output)
        self.assertEqual(sum(len(m.faces) for m in reopened.geometry.values()), 2000)
