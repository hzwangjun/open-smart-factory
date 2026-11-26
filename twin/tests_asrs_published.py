from django.test import TestCase

from wms.models import AsrsRackConfig
from .asrs_component import rack_snapshot
from .asrs_published import published_rack_style
from .models import TwinModelAsset, TwinAssetVersion, TwinLightweightJob, TwinScreenScene


class PublishedRackStyleTests(TestCase):
    def setUp(self):
        self.rack = AsrsRackConfig.objects.get(library='stacker_a')
        self.asset = TwinModelAsset.objects.create(code='TEST-PUBLISHED-RACK', name='测试')
        self.version = TwinAssetVersion.objects.create(asset=self.asset, version_no='v1', status='published')
        self.node = {'id': 'a'*32, 'kind': 'asrs', 'color': '#123456',
                     'params': {k: getattr(self.rack, k) for k in ('cols', 'rows', 'levels')},
                     'asrs_style': {'beam_color': '#abcdef', 'beam_thickness': .12}}
        self.job = TwinLightweightJob.objects.create(asset_version=self.version, status='succeeded', params={
            'asrs_snapshots': {self.node['id']: rack_snapshot(self.rack)},
            'editor_document': {'nodes': [self.node]},
        })
        TwinScreenScene.objects.create(target='warehouse', version=self.version)

    def read(self):
        return published_rack_style(self.rack, TwinModelAsset.objects.all())

    def test_published_snapshot_and_mismatch(self):
        result = self.read()
        self.assertEqual(result['beam_color'], '#abcdef')
        self.assertFalse(result['structure_mismatch'])
        self.rack.cols += 1
        self.assertTrue(self.read()['structure_mismatch'])

    def test_gap_change_marks_published_style_stale(self):
        from django.test import override_settings
        from wms.models import AsrsRackSlotLayout
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            self.assertFalse(self.read()['structure_mismatch'])
            AsrsRackSlotLayout.objects.create(rack=self.rack, excluded_slots=[[1,1,1,1]])
            self.assertTrue(self.read()['structure_mismatch'])

    def test_published_layout_defaults_and_invalid_offsets_fail_closed(self):
        self.assertEqual(self.read()['asrs_layout'], {'column_reverse': False, 'row_reverse': False, 'depth_reverse': False, 'offsets': {}})
        params = self.job.params
        layout = {'column_reverse': True, 'row_reverse': False, 'depth_reverse': True, 'offsets': {'1,1,1,1': [0.2, 0.3, -0.4]}}
        params['editor_document']['nodes'][0]['asrs_layout'] = layout
        self.job.save(update_fields=['params'])
        self.assertEqual(self.read()['asrs_layout'], layout)
        layout['offsets']['1,1,1,1'] = [11, 0, 0]
        self.job.save(update_fields=['params'])
        self.assertTrue(self.read()['structure_mismatch'])
        self.assertIsNone(self.read()['asrs_layout'])

    def test_scope_and_status(self):
        self.assertIsNone(published_rack_style(self.rack, TwinModelAsset.objects.none()))
        self.version.status = 'draft'
        self.version.save(update_fields=['status'])
        self.assertIsNone(self.read())

    def test_canvas_geometry_changed_without_changing_wms(self):
        params = self.job.params
        params['editor_document']['nodes'][0]['params']['cols'] += 1
        self.job.save(update_fields=['params'])
        self.assertTrue(self.read()['structure_mismatch'])
        self.rack.refresh_from_db()
        self.assertNotEqual(self.rack.cols, params['editor_document']['nodes'][0]['params']['cols'])

    def test_invalid_or_ambiguous_snapshot_is_not_published(self):
        params = self.job.params
        params['editor_document']['nodes'].append(dict(self.node))
        self.job.save(update_fields=['params'])
        self.assertTrue(self.read()['ambiguous'])
        params['editor_document']['nodes'] = [dict(self.node, color='red')]
        self.job.save(update_fields=['params'])
        self.assertIsNone(self.read())
