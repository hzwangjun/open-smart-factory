import uuid
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models.deletion import ProtectedError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from common.models import UserWorkshop
from openplatform.models import Device, ThingModel
from .models import (
    TwinModelAsset, TwinAssetVersion, TwinAssetComponent, TwinLightweightJob,
    TwinScreenScene, TwinComponentBinding, TwinSceneComposition, TwinDevicePlacement,
    TwinGenerationJob, TwinAssetNode, TwinScene, TwinSceneRelease, TwinSceneReleaseVersion,
)
from .tests_base import TwinWorldMixin


class AssetDeletionTests(TwinWorldMixin, TestCase):
    def setUp(self):
        self.world = self.make_world()
        self.asset = self.make_asset(self.world, versions=('v1', 'v2'))
        self.versions = list(self.asset.versions.order_by('id'))
        self.user = get_user_model().objects.create_superuser('delete-admin', password='test')
        self.client = APIClient(); self.client.force_login(self.user)
        self.url = f'/api/v1/twin/assets/{self.asset.pk}/'
        self.component = TwinAssetComponent.objects.create(asset_version=self.versions[0], name='设备',
            path='/设备', path_hash='a'*16, comp_id='device', node_index=0)
        self.job = TwinLightweightJob.objects.create(asset_version=self.versions[0], status='succeeded', output_object_key='shared.glb')

    def other_asset(self):
        return self.make_asset(self.world, code='OTHER').versions.get()

    def composition(self, version=None):
        return TwinSceneComposition.objects.create(version=version or self.versions[0])

    def device(self):
        model = ThingModel.objects.create(code='M', name='物模型')
        return Device.objects.create(code='D', name='真实设备', thing_model=model)

    def test_delete_imported_published_asset_cascades_owned_records(self):
        TwinComponentBinding.objects.create(component=self.component, detail_version=self.versions[1])
        device = self.device()
        composition = self.composition()
        TwinDevicePlacement.objects.create(composition=composition, parent_component=self.component,
            device=device, model_version=self.versions[1], name='设备实例')
        queued = TwinLightweightJob.objects.create(asset_version=self.versions[1], status='queued')
        generation = TwinGenerationJob.objects.create(asset=self.asset, version=self.versions[1],
            request_id=uuid.uuid4(), prompt='设备', version_no='v2', status='succeeded')
        result = self.client.delete(self.url)
        self.assertEqual(result.status_code, 204, result.data)
        for model in (TwinModelAsset, TwinAssetVersion, TwinAssetComponent, TwinLightweightJob,
                      TwinComponentBinding, TwinDevicePlacement, TwinSceneComposition, TwinGenerationJob):
            self.assertFalse(model.objects.exists(), model.__name__)
        self.assertTrue(Device.objects.filter(pk=device.pk).exists())
        self.assertTrue(ThingModel.objects.exists())
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get('/api/v1/twin/model-nodes/').data['total'], 0)
        self.assertEqual(self.client.get('/api/v1/twin/model-releases/').data['total'], 0)

    def test_delete_draft_and_empty_asset(self):
        self.asset.versions.update(status='pending_review')
        self.assertEqual(self.client.delete(self.url).status_code, 204)
        empty = TwinModelAsset.objects.create(code='EMPTY', name='空模型')
        self.assertEqual(self.client.delete(f'/api/v1/twin/assets/{empty.pk}/').status_code, 204)

    def test_shared_model_file_remains_available_to_another_asset(self):
        from . import storage
        other = self.other_asset()
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            source = Path(folder) / 'model.glb'; source.write_bytes(b'GLB test content')
            key = storage.object_key_for(storage.sha256_of(source), '.glb')
            storage.save_file(source, key)
            self.job.output_object_key = key; self.job.save()
            TwinLightweightJob.objects.create(asset_version=other, status='succeeded', output_object_key=key)
            self.assertEqual(self.client.delete(self.url).status_code, 204)
            self.assertTrue(storage.exists(key))
            response = self.client.get(f'/api/v1/twin/versions/{other.pk}/render/')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b''.join(response.streaming_content), b'GLB test content')

    def test_screens_explain_where_to_unlink(self):
        for target in ('warehouse', 'twin'):
            TwinScreenScene.objects.create(target=target, version=self.versions[0])
        result = self.client.delete(self.url)
        self.assertEqual(result.status_code, 409)
        self.assertIn('仓库大屏', str(result.data)); self.assertIn('数字孪生界面', str(result.data))
        self.assertTrue(TwinLightweightJob.objects.filter(pk=self.job.pk).exists())

    def test_running_conversion_is_protected_but_queued_can_be_deleted(self):
        self.job.status = 'running'; self.job.save()
        self.assertEqual(self.client.delete(self.url).status_code, 409)
        self.job.status = 'queued'; self.job.save()
        self.assertEqual(self.client.delete(self.url).status_code, 204)

    def test_active_generation_is_protected(self):
        TwinGenerationJob.objects.create(asset=self.asset, request_id=uuid.uuid4(), prompt='x', version_no='v3', status='remote')
        result = self.client.delete(self.url)
        self.assertEqual(result.status_code, 409); self.assertIn('AI', str(result.data))

    def test_external_detail_model_reference_blocks_without_changing_either_model(self):
        other = self.other_asset()
        component = TwinAssetComponent.objects.create(asset_version=other, name='详情', path='/详情', path_hash='b'*16, comp_id='detail')
        TwinComponentBinding.objects.create(component=component, detail_version=self.versions[0])
        result = self.client.delete(self.url)
        self.assertEqual(result.status_code, 409); self.assertIn('详情', str(result.data))
        self.assertEqual(TwinAssetVersion.objects.count(), 3)

    def test_external_device_layout_blocks_and_deleted_draft_no_longer_blocks(self):
        other = self.other_asset(); device = self.device()
        composition = self.composition(other)
        placement = TwinDevicePlacement.objects.create(composition=composition, device=device,
            model_version=self.versions[0], name='外部实例')
        self.assertEqual(self.client.delete(self.url).status_code, 409)
        placement.is_deleted = True; placement.save()
        self.assertEqual(self.client.delete(self.url).status_code, 204)
        placement.refresh_from_db(); self.assertIsNone(placement.model_version_id)
        self.assertTrue(TwinModelAsset.objects.filter(pk=other.asset_id).exists())

    def test_published_layout_snapshot_blocks_even_after_draft_unlinks(self):
        other = self.other_asset()
        composition = self.composition(other)
        composition.published_items = [{'model_version_id': self.versions[0].pk}]
        composition.save()
        result = self.client.delete(self.url)
        self.assertEqual(result.status_code, 409); self.assertIn('已发布设备布局', str(result.data))

    def test_legacy_node_and_scene_release_references_are_protected(self):
        node = TwinAssetNode.objects.create(code='MODEL', node_type='model', asset_version=self.versions[0])
        self.assertEqual(self.client.delete(self.url).status_code, 409)
        node.delete()
        scene = TwinScene.objects.create(code='S', name='场景')
        release = TwinSceneRelease.objects.create(scene=scene, release_no='S-1')
        TwinSceneReleaseVersion.objects.create(release=release, asset_version=self.versions[0])
        self.assertEqual(self.client.delete(self.url).status_code, 409)

    def test_unexpected_protection_rolls_back_owned_cleanup(self):
        with patch.object(TwinModelAsset, 'delete', side_effect=ProtectedError('reference', [])):
            self.assertEqual(self.client.delete(self.url).status_code, 409)
        self.assertTrue(TwinLightweightJob.objects.filter(pk=self.job.pk).exists())
        self.assertTrue(TwinAssetComponent.objects.filter(pk=self.component.pk).exists())

    def test_scope_and_readonly_role_still_apply(self):
        user = get_user_model().objects.create_user('bag-user', password='test')
        UserWorkshop.objects.create(user=user, workshop='bag')
        self.client.force_login(user)
        self.assertEqual(self.client.delete(self.url).status_code, 404)
        from django.contrib.auth.models import Group
        user.groups.add(Group.objects.get_or_create(name='只读访客')[0])
        self.assertEqual(self.client.delete(self.url).status_code, 403)
        self.assertTrue(TwinModelAsset.objects.filter(pk=self.asset.pk).exists())
