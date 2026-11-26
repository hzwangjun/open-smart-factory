from django.test import TestCase
from wms.asrs_damage import set_location_damage
from wms.models import AsrsLocationDamage, Inventory, Location, Warehouse
from wms.services import WmsService


class AsrsDamageTests(TestCase):
    def test_lock_requires_damage_cleared_before_unlocking(self):
        from wms.asrs_damage import set_location_lock
        wh = Warehouse.objects.create(code='QA-LK', name='QA')
        loc = Location.objects.create(warehouse=wh, code='QA-LK-01', library='qa_rack')
        set_location_lock(loc.pk, True, library='qa_rack')
        set_location_damage(loc.pk, True, '故障', library='qa_rack')
        with self.assertRaisesMessage(ValueError, '先清除损坏'):
            set_location_lock(loc.pk, False, library='qa_rack')
        set_location_damage(loc.pk, False, library='qa_rack')
        set_location_lock(loc.pk, False, library='qa_rack')
        loc.refresh_from_db()
        self.assertEqual(loc.status, 'free')
    def test_api_requires_permission_and_rejects_unregistered(self):
        import json
        from django.test import override_settings
        from common.tests import make_user
        from wms.models import AsrsRackConfig
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        url = f'/api/v1/wms/asrs/racks/{rack.pk}/slot-damage/'
        body = {'row': 1, 'col': 1, 'layer': 1, 'depth': 1, 'damaged': True}
        with override_settings(ASRS_DAMAGE_ENABLED=True):
            self.client.force_login(make_user('qa_damage_guest', role='只读访客'))
            self.assertEqual(self.client.post(url, data=json.dumps(body), content_type='application/json').status_code, 403)
            self.client.force_login(make_user('qa_damage_admin', superuser=True))
            self.assertEqual(self.client.post(url, data=json.dumps(body), content_type='application/json').status_code, 409)
        self.assertFalse(AsrsLocationDamage.objects.exists())

    def test_api_marks_matching_location_as_damaged(self):
        import json
        from django.test import override_settings
        from common.tests import make_user
        from wms.asrs_spec import rack_from_config
        from wms.models import AsrsRackConfig
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        wh = Warehouse.objects.create(code=rack_from_config(rack)['_warehouse'], name='QA')
        loc = Location.objects.create(warehouse=wh, library=rack.library, zone=rack.zone,
                                      code='A-01-01-01-01', row=1, col=1, layer=1, depth=1)
        self.client.force_login(make_user('qa_damage_admin2', superuser=True))
        body = {'row': 1, 'col': 1, 'layer': 1, 'depth': 1, 'damaged': True, 'reason': '横梁损坏'}
        with override_settings(ASRS_DAMAGE_ENABLED=True, ASRS_SLOT_LAYOUT_ENABLED=True):
            response = self.client.post(f'/api/v1/wms/asrs/racks/{rack.pk}/slot-damage/',
                                        data=json.dumps(body), content_type='application/json')
        self.assertEqual(response.status_code, 200)
        loc.refresh_from_db()
        self.assertEqual(loc.status, 'locked')
        self.assertEqual(AsrsLocationDamage.objects.get(location=loc).reason, '横梁损坏')
        Inventory.objects.create(location=loc, material_code='QA-M', quantity=2)
        with override_settings(ASRS_DAMAGE_ENABLED=True, ASRS_SLOT_LAYOUT_ENABLED=True):
            grid = self.client.get('/api/v1/wms/asrs/grid/', {'library': rack.library, 'layer': 1}).json()
        cell = next(c for c in grid['cells'] if (c['row'],c['col'],c['depth']) == (1,1,1))
        self.assertEqual(cell['state'], 'damaged')
        self.assertEqual(cell['damage_reason'], '横梁损坏')
        self.assertEqual(cell['qty'], '2')
        self.assertEqual(grid['stats']['damaged'], 1)
    def test_damage_cannot_be_bypassed_by_clearing_lock(self):
        from django.test import override_settings
        from wms.serializers import LocationSerializer
        wh = Warehouse.objects.create(code='QA-DAMAGE-2', name='QA')
        loc = Location.objects.create(warehouse=wh, code='QA-02', library='qa_rack')
        set_location_damage(loc.pk, True, '损坏')
        loc.refresh_from_db()
        with override_settings(ASRS_DAMAGE_ENABLED=True):
            serializer = LocationSerializer(loc, data={'status': 'free'}, partial=True)
            self.assertFalse(serializer.is_valid())
            # Even an out-of-band status write must not permit stock intake.
            Location.objects.filter(pk=loc.pk).update(status='free')
            with self.assertRaisesMessage(ValueError, '损坏'):
                WmsService().inbound('QA-M', loc, 1)
    def test_damage_retains_stock_and_locks_until_explicitly_unlocked(self):
        wh = Warehouse.objects.create(code='QA-DAMAGE', name='QA')
        loc = Location.objects.create(warehouse=wh, code='QA-01', library='qa_rack')
        Inventory.objects.create(location=loc, material_code='QA-M', quantity=2)
        set_location_damage(loc.pk, True, '横梁损坏')
        loc.refresh_from_db()
        self.assertEqual(loc.status, 'locked')
        self.assertEqual(Inventory.objects.get(location=loc).quantity, 2)
        self.assertEqual(AsrsLocationDamage.objects.get(location=loc).reason, '横梁损坏')
        with self.assertRaises(ValueError):
            WmsService().inbound('QA-M', loc, 1)
        set_location_damage(loc.pk, False)
        loc.refresh_from_db()
        self.assertEqual(loc.status, 'locked')
        self.assertFalse(AsrsLocationDamage.objects.filter(location=loc).exists())
