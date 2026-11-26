from django.test import TestCase

from wms.models import Location, StockMovement, Warehouse, WarehouseTask
from wms.services import _asrs_blocked_reasons


class AsrsTaskGuardTests(TestCase):
    def test_both_task_endpoints_are_reported_with_warehouse_scope(self):
        warehouse = Warehouse.objects.create(code='QA-GUARD', name='Guard')
        other = Warehouse.objects.create(code='QA-OTHER', name='Other')
        origin = Location.objects.create(warehouse=warehouse, code='A-01')
        dest = Location.objects.create(warehouse=warehouse, code='A-02')
        unrelated = Location.objects.create(warehouse=other, code='A-03')
        WarehouseTask.objects.create(task_no='QA-GUARD-1', from_location=origin,
                                     to_location=dest, quantity=1, material_code='M')
        WarehouseTask.objects.create(task_no='QA-GUARD-2', from_location=unrelated,
                                     quantity=1, material_code='M')
        result = _asrs_blocked_reasons(warehouse, ['A-01', 'A-02', 'A-03'])
        self.assertEqual(set(result), {'A-01', 'A-02'})
        self.assertIn('任务', result['A-01'])

    def test_history_reference_is_reported_before_applying(self):
        warehouse = Warehouse.objects.create(code='QA-HISTORY', name='History')
        location = Location.objects.create(warehouse=warehouse, code='A-04')
        StockMovement.objects.create(movement_no='QA-MOVE', mtype='inbound',
                                     material_code='M', location=location, quantity=1)
        result = _asrs_blocked_reasons(warehouse, ['A-04'])
        self.assertIn('流水', result['A-04'])

    def test_large_candidate_list_still_finds_later_references(self):
        warehouse = Warehouse.objects.create(code='QA-BATCH', name='Batch')
        location = Location.objects.create(warehouse=warehouse, code='QA-900')
        WarehouseTask.objects.create(task_no='QA-BATCH-1', from_location=location,
                                     quantity=1, material_code='M')
        codes = [f'QA-{i}' for i in range(901)]
        self.assertIn('QA-900', _asrs_blocked_reasons(warehouse, codes))
