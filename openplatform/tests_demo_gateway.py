from io import StringIO
from tempfile import TemporaryDirectory
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase

from mdm.models import Machine
from openplatform.models import Device, Gateway, IotSource


class DemoGatewayTests(TestCase):
    def setUp(self):
        get_user_model().objects.create_superuser('demo-admin', password='test')
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = str(Path(self.temp.name) / 'simulator.json')

    def seed(self):
        call_command('demo_gateway', user='demo-admin', config=self.config, port=25020, stdout=StringIO())

    def test_repeat_keeps_twelve_associated_sources(self):
        self.seed()
        self.seed()
        devices = Device.objects.filter(code__startswith='DEMO-IOT-')
        self.assertEqual(devices.count(), 12)
        self.assertEqual(devices.filter(machine__isnull=False, gateway__code='DEMO-GW-LOCAL').count(), 12)
        self.assertEqual(IotSource.objects.filter(device__in=devices, enabled=True).count(), 12)
        self.assertEqual(Machine.objects.filter(code__startswith='DEMO-').count(), 12)

    def test_collision_does_not_overwrite_existing_data(self):
        Machine.objects.create(code='DEMO-FABRIC-01', name='existing', workshop='fabric')
        with self.assertRaises(CommandError):
            self.seed()
        self.assertEqual(Machine.objects.get(code='DEMO-FABRIC-01').name, 'existing')
        self.assertFalse(Gateway.objects.filter(code='DEMO-GW-LOCAL').exists())
