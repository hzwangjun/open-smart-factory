from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase

from mdm.models import Building, Machine, SpaceZone


class DemoSiteTests(TestCase):
    def test_only_unassigned_demo_machines_are_linked(self):
        real = Machine.objects.create(code='M-REAL', name='业务机台', workshop='bag')
        demo = Machine.objects.create(code='DEMO-BAG-01', name='演示机台', workshop='bag')
        call_command('seed_site', stdout=StringIO())
        real.refresh_from_db()
        demo.refresh_from_db()
        self.assertIsNone(real.space_zone_id)
        self.assertEqual(demo.space_zone.floor.building.code, 'DEMO-PROD')
        before = (Building.objects.count(), SpaceZone.objects.count(), demo.space_zone_id)
        call_command('seed_site', stdout=StringIO())
        demo.refresh_from_db()
        self.assertEqual(before, (Building.objects.count(), SpaceZone.objects.count(), demo.space_zone_id))

    def test_existing_collision_is_not_overwritten(self):
        Building.objects.create(code='DEMO-PROD', name='既有楼栋', batch='现场')
        with self.assertRaises(CommandError):
            call_command('seed_site', stdout=StringIO())
        self.assertEqual(Building.objects.get(code='DEMO-PROD').name, '既有楼栋')
        self.assertEqual(Building.objects.count(), 1)

    def test_demo_layout_does_not_position_real_machines(self):
        real = Machine.objects.create(code='M-REAL', name='业务机台', workshop='bag')
        call_command('seed_layout', stdout=StringIO())
        real.refresh_from_db()
        self.assertIsNone(real.pos_x)
        self.assertEqual(Machine.objects.filter(code__startswith='DEMO-').count(), 12)
        self.assertEqual(Machine.objects.filter(code__startswith='DEMO-', pos_x__isnull=False).count(), 12)
        call_command('seed_site', stdout=StringIO())
        self.assertEqual(Machine.objects.filter(code__startswith='DEMO-', space_zone__isnull=False).count(), 12)
