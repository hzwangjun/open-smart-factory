from django.test import SimpleTestCase

from .asrs_slot_exclusions import validate_exclusions
from .services import asrs_planned_codes
from .services import sync_asrs_locations


class ExclusionValidationTests(SimpleTestCase):
    def test_sorted_coordinates_and_empty_grid(self):
        self.assertEqual(validate_exclusions([], 2, 3, 2, 1), [])
        self.assertEqual(validate_exclusions([[2, 3, 1, 1], [1, 1, 2, 1]], 2, 3, 2, 1),
                         [[1, 1, 2, 1], [2, 3, 1, 1]])

    def test_invalid_duplicate_and_boolean(self):
        for value in ([[1, 1, 1, 2]], [[1, 1, 1, 1]] * 2, [[True, 1, 1, 1]], ['1,1,1,1']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_exclusions(value, 2, 3, 2, 1)

    def test_generation_skips_physical_gaps_without_renumbering(self):
        rack = {'zone': 'A', 'rows': 1, 'cols': 3, 'levels': 1, 'depths': 1,
                'excluded_slots': [[1, 2, 1, 1]]}
        self.assertEqual(asrs_planned_codes(rack), {
            'A-01-01-01-01': (1, 1, 1, 1), 'A-01-03-01-01': (1, 3, 1, 1)})


from django.test import TestCase


class ExclusionPreviewTests(TestCase):
    def test_readonly_cannot_apply_and_no_data_changes(self):
        import json
        from django.test import override_settings
        from common.tests import make_user
        from .models import AsrsRackConfig, AsrsRackSlotLayout, Location
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        self.client.force_login(make_user('qa_slot_guest', role='只读访客'))
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            url = f'/api/v1/wms/asrs/racks/{rack.pk}/slot-layout/'
            response = self.client.post(url, data=json.dumps({'revision': rack.revision,
                'excluded_slots': [[1,1,1,1]], 'action': 'apply'}), content_type='application/json')
        self.assertIn(response.status_code, (401, 403))
        self.assertFalse(AsrsRackSlotLayout.objects.filter(rack=rack).exists())
        self.assertFalse(Location.objects.filter(library=rack.library).exists())

    def test_rack_counts_exclude_applied_physical_gaps(self):
        from django.test import override_settings
        from common.tests import make_user
        from .asrs_slot_exclusions import preview_or_apply
        from .models import AsrsRackConfig
        self.client.force_login(make_user('qa_rack_counts', superuser=True))
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            preview_or_apply(rack.pk, rack.revision, [[1,1,1,1]], apply=True)
            response = self.client.get(f'/api/v1/wms/asrs/racks/{rack.pk}/')
            row = response.json().get('data', response.json())
            self.assertEqual(row['grid_slot_count'], rack.slot_count)
            self.assertEqual(row['slot_count'], rack.slot_count - 1)
            self.assertEqual(row['absent_count'], 1)
            self.assertEqual(row['diff'], 0)

    def test_reducing_dimensions_rejects_out_of_bounds_applied_gap(self):
        import json
        from django.test import override_settings
        from common.tests import make_user
        from .models import AsrsRackConfig, AsrsRackSlotLayout
        self.client.force_login(make_user('qa_gap_resize', superuser=True))
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        AsrsRackSlotLayout.objects.create(rack=rack, excluded_slots=[[1,rack.cols,1,1]])
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            response = self.client.patch(f'/api/v1/wms/asrs/racks/{rack.pk}/',
                data=json.dumps({'revision': rack.revision, 'cols': rack.cols-1}),
                content_type='application/json')
        self.assertEqual(response.status_code, 400)
        rack.refresh_from_db()
        self.assertEqual(rack.cols, 13)

    def test_mapping_excludes_gaps_and_flags_existing_gap_as_outside(self):
        from django.test import override_settings
        from twin.asrs_slot_mapping import summarize_rack_slots, resolve_rack_slot
        from .models import AsrsRackConfig, AsrsRackSlotLayout, Location, Warehouse
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        AsrsRackSlotLayout.objects.create(rack=rack, excluded_slots=[[1,1,1,1]])
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            result = summarize_rack_slots(rack)
            self.assertEqual(result['expected'], rack.slot_count - 1)
            self.assertEqual(result['missing'], rack.slot_count - 1)
            self.assertEqual(resolve_rack_slot(rack, 1, 1, 1, 1)['status'], 'absent')
            wh = Warehouse.objects.create(code='WH-ASRS-01', name='QA')
            Location.objects.create(warehouse=wh, library=rack.library, zone=rack.zone,
                                    code='A-01-01-01-01', row=1, col=1, layer=1, depth=1)
            self.assertEqual(summarize_rack_slots(rack)['outside'], 1)
            self.assertEqual(resolve_rack_slot(rack, 1, 1, 1, 1)['status'], 'conflict')

    def test_grid_distinguishes_absent_and_unregistered_and_conflict(self):
        from django.test import override_settings
        from common.tests import make_user
        from .models import AsrsRackConfig, AsrsRackSlotLayout, Location, Warehouse
        self.client.force_login(make_user('qa_grid_gap', superuser=True))
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        AsrsRackSlotLayout.objects.create(rack=rack, excluded_slots=[[1,1,1,1]])
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            response = self.client.get('/api/v1/wms/asrs/grid/', {'library': rack.library, 'layer': 1})
            cells = {(c['row'], c['col'], c['depth']): c for c in response.json()['cells']}
            self.assertEqual(cells[(1,1,1)]['state'], 'absent')
            self.assertEqual(cells[(1,2,1)]['state'], 'unregistered')
            wh = Warehouse.objects.create(code='WH-ASRS-01', name='QA')
            Location.objects.create(warehouse=wh, library=rack.library, zone=rack.zone,
                                    code='A-01-01-01-01', row=1, col=1, layer=1, depth=1)
            response = self.client.get('/api/v1/wms/asrs/grid/', {'library': rack.library, 'layer': 1})
            cell = next(c for c in response.json()['cells'] if (c['row'], c['col'], c['depth']) == (1,1,1))
            self.assertEqual(cell['state'], 'free')
            self.assertTrue(cell['layout_conflict'])

    def test_preview_counts_only_existing_physical_positions(self):
        rack = {'zone': 'Z', 'library': 'qa_gap', 'rows': 1, 'cols': 3,
                'levels': 1, 'depths': 1, '_warehouse': 'QA-GAPS',
                '_warehouse_name': 'Gap QA', 'excluded_slots': [[1, 2, 1, 1]]}
        report = sync_asrs_locations([rack], apply=False, delete_removed=True)
        self.assertEqual(report['total_plan'], 2)
        self.assertEqual(report['racks'][0]['add'], 2)

    def test_apply_persists_gaps_and_rejects_stale_revision(self):
        from .asrs_slot_exclusions import preview_or_apply
        from .models import AsrsRackConfig, AsrsRackSlotLayout, Location
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        gap = [[1, 1, 1, 1]]
        preview = preview_or_apply(rack.pk, rack.revision, gap)
        self.assertEqual(preview['total_plan'], rack.slot_count - 1)
        self.assertFalse(AsrsRackSlotLayout.objects.filter(rack=rack).exists())
        preview_or_apply(rack.pk, rack.revision, gap, apply=True)
        self.assertEqual(AsrsRackSlotLayout.objects.get(rack=rack).excluded_slots, gap)
        self.assertFalse(Location.objects.filter(library=rack.library, code='A-01-01-01-01').exists())
        with self.assertRaises(ValueError):
            preview_or_apply(rack.pk, rack.revision, [], apply=True)

    def test_occupied_gap_is_reported_and_apply_rolls_back(self):
        from .asrs_slot_exclusions import preview_or_apply
        from .asrs_spec import rack_from_config
        from .models import AsrsRackConfig, AsrsRackSlotLayout, Inventory, Location
        from .services import AsrsLocationsInUse
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        sync_asrs_locations([rack_from_config(rack)], apply=True)
        location = Location.objects.get(library=rack.library, code='A-01-01-01-01')
        Inventory.objects.create(location=location, material_code='QA-GAP', quantity=2)
        gap = [[1, 1, 1, 1]]
        preview = preview_or_apply(rack.pk, rack.revision, gap)
        self.assertIn(location.code, preview['racks'][0]['blocked_codes'])
        before = Location.objects.filter(library=rack.library).count()
        with self.assertRaises(AsrsLocationsInUse):
            preview_or_apply(rack.pk, rack.revision, gap, apply=True)
        self.assertEqual(Location.objects.filter(library=rack.library).count(), before)
        self.assertFalse(AsrsRackSlotLayout.objects.filter(rack=rack).exists())
        rack.refresh_from_db()
        self.assertEqual(rack.revision, 1)

    def test_ordinary_rebuild_respects_applied_gaps_when_enabled(self):
        from django.test import override_settings
        from .asrs_slot_exclusions import preview_or_apply
        from .asrs_spec import rack_from_config
        from .models import AsrsRackConfig, Location
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        gap = [[1, 1, 1, 1]]
        preview_or_apply(rack.pk, rack.revision, gap, apply=True)
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            spec = rack_from_config(rack)
            self.assertEqual(spec['excluded_slots'], gap)
            sync_asrs_locations([spec], apply=True)
        self.assertFalse(Location.objects.filter(library=rack.library, code='A-01-01-01-01').exists())

    def test_api_preview_and_apply(self):
        import json
        from django.test import override_settings
        from common.tests import make_user
        from .models import AsrsRackConfig, AsrsRackSlotLayout
        self.client.force_login(make_user('qa_slot_admin', superuser=True))
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        url = f'/api/v1/wms/asrs/racks/{rack.pk}/slot-layout/'
        body = {'revision': rack.revision, 'excluded_slots': [[1, 1, 1, 1]], 'action': 'preview'}
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            response = self.client.post(url, data=json.dumps(body), content_type='application/json')
            self.assertEqual(response.status_code, 200)
            self.assertFalse(AsrsRackSlotLayout.objects.filter(rack=rack).exists())
            body['action'] = 'apply'
            response = self.client.post(url, data=json.dumps(body), content_type='application/json')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(AsrsRackSlotLayout.objects.get(rack=rack).excluded_slots, body['excluded_slots'])
            self.assertEqual(self.client.post(url, data=json.dumps(body), content_type='application/json').status_code, 400)
