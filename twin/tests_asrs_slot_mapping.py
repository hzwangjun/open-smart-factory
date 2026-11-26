from django.test import TestCase
from wms.models import AsrsRackConfig, Location, Warehouse
from .asrs_slot_mapping import summarize_rack_slots, resolve_rack_slot


class RackSlotMappingTests(TestCase):
    def setUp(self):
        self.rack = AsrsRackConfig.objects.get(library='stacker_a')
        self.rack.cols=2; self.rack.rows=1; self.rack.levels=1; self.rack.depths=1
        self.rack.save()
        self.wh,_=Warehouse.objects.get_or_create(code='WH-ASRS-01',defaults={'name':'立库'})
        self.first=Location.objects.create(warehouse=self.wh, library=self.rack.library, zone=self.rack.zone, code=f'{self.rack.zone}-01-01-01-01',row=1,col=1,layer=1,depth=1)

    def test_identity_and_missing_are_distinct(self):
        summary=summarize_rack_slots(self.rack)
        self.assertEqual((summary['expected'],summary['matched'],summary['missing']),(2,1,1))
        self.assertEqual(resolve_rack_slot(self.rack,1,1,1,1)['location_id'],self.first.pk)
        self.assertIsNone(resolve_rack_slot(self.rack,1,2,1,1)['location_id'])

    def test_wrong_library_is_not_inferred_from_code(self):
        Location.objects.create(warehouse=self.wh,library='other',code=f'{self.rack.zone}-01-02-01-01',row=1,col=2,layer=1,depth=1)
        self.assertEqual(summarize_rack_slots(self.rack)['missing'],1)

    def test_nonstandard_code_and_outside_are_reported(self):
        self.first.code='NONSTANDARD';self.first.save()
        Location.objects.create(warehouse=self.wh,library=self.rack.library,code='OUTSIDE',row=1,col=3,layer=1,depth=1)
        result=summarize_rack_slots(self.rack)
        self.assertEqual((result['code_mismatch'],result['outside']),(1,1))
        self.assertTrue(resolve_rack_slot(self.rack,1,1,1,1)['code_mismatch'])

    def test_large_snapshot_rejected(self):
        snapshot={'rows':4,'cols':1000,'levels':10,'depths':1,'zone':self.rack.zone}
        with self.assertRaises(ValueError):summarize_rack_slots(self.rack,snapshot=snapshot)
