from django.test import TestCase
from wms.models import Inventory, Location, Warehouse
from wms.services import WmsService


class LocationLockTests(TestCase):
    def setUp(self):
        warehouse = Warehouse.objects.create(code='QA-LOCK', name='QA')
        self.location = Location.objects.create(warehouse=warehouse, code='QA-LOCK-01', status='locked')

    def test_locked_location_rejects_inbound_without_stock(self):
        with self.assertRaisesMessage(ValueError, '已锁定'):
            WmsService().inbound('QA-M', self.location, 1)
        self.assertFalse(Inventory.objects.filter(location=self.location).exists())
        self.location.refresh_from_db()
        self.assertEqual(self.location.status, 'locked')

    def test_outbound_requires_unlock_and_preserves_stock(self):
        Inventory.objects.create(location=self.location, material_code='QA-M', quantity=1)
        with self.assertRaisesMessage(ValueError, '已锁定'):
            WmsService().outbound('QA-M', self.location, 1)
        self.assertEqual(Inventory.objects.get(location=self.location).quantity, 1)
        self.location.refresh_from_db()
        self.assertEqual(self.location.status, 'locked')
        self.location.status = 'used'
        self.location.save(update_fields=['status'])
        WmsService().outbound('QA-M', self.location, 1)
        self.assertEqual(Inventory.objects.get(location=self.location).quantity, 0)

    def test_transfer_rejects_locked_source(self):
        target = Location.objects.create(warehouse=self.location.warehouse, code='QA-LOCK-02')
        Inventory.objects.create(location=self.location, material_code='QA-M', quantity=2, unit='kg')
        with self.assertRaisesMessage(ValueError, '已锁定'):
            WmsService().transfer('QA-M', self.location, target, 1)
        self.assertEqual(Inventory.objects.get(location=self.location).quantity, 2)
        self.assertFalse(Inventory.objects.filter(location=target).exists())

    def test_transfer_to_locked_location_rolls_back_and_succeeds_after_unlock(self):
        from wms.models import StockMovement
        source = Location.objects.create(warehouse=self.location.warehouse, code='QA-SOURCE', status='used')
        Inventory.objects.create(location=source, material_code='QA-M', quantity=2, unit='kg')
        with self.assertRaisesMessage(ValueError, '已锁定'):
            WmsService().transfer('QA-M', source, self.location, 1)
        self.assertEqual(Inventory.objects.get(location=source).quantity, 2)
        self.assertFalse(Inventory.objects.filter(location=self.location).exists())
        self.assertFalse(StockMovement.objects.filter(ref_type='transfer').exists())
        self.location.status = 'free'
        self.location.save(update_fields=['status'])
        WmsService().transfer('QA-M', source, self.location, 1)
        self.assertEqual(Inventory.objects.get(location=source).quantity, 1)
        self.assertEqual(Inventory.objects.get(location=self.location).quantity, 1)
        self.assertEqual(StockMovement.objects.filter(ref_type='transfer').count(), 2)
