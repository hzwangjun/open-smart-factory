"""One acquisition clock for direct, machine-linked and placed devices."""
from datetime import timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from openplatform.connection_models import IotSource
from openplatform.models import ConnStatus, DataPoint, Device, Gateway, ThingModel, ThingProperty
from openplatform.quality import point_payload

from .component_views import runtime_payload, state
from .models import TwinAssetComponent, TwinComponentBinding, TwinPointBinding
from .placement_views import placement_states
from .tests_base import TwinWorldMixin


class ComponentQualityTests(TwinWorldMixin, TestCase):
    def setUp(self):
        world = self.make_world()
        self.version = self.make_asset(world).versions.get()
        self.gateway = Gateway.objects.create(code='test', name='测试网关', host='127.0.0.1',
                                              port=1, status=ConnStatus.ONLINE, last_seen_at=timezone.now())
        self.model = ThingModel.objects.create(code='motor', name='测试电机')
        ThingProperty.objects.create(thing_model=self.model, identifier='speed', name='转速', unit='rpm')
        self.device, self.point, self.node = self.bind(1)
        TwinPointBinding.objects.create(machine=world.machine_a, device=self.device, point='speed')
        self.machine = self.component(0)
        TwinComponentBinding.objects.create(component=self.machine, machine=world.machine_a)
        self.layout = {'placements': [dict(device_id=self.device.pk, mappings={'rpm': 'speed'},
                                          id='test', name='测试', parent_component_id=None,
                                          model_version_id=None, properties={}, behaviors=[])]}

    def component(self, index):
        return TwinAssetComponent.objects.create(asset_version=self.version, name='测试',
            path_hash=f'{index:064x}', comp_id=f'node-{index}', node_index=index)

    def bind(self, index):
        device = Device.objects.create(code=f'd-{index}', name='测试电机',
                                       thing_model=self.model, gateway=self.gateway)
        source = IotSource.objects.create(code=f's-{index}', name='测试采集', kind='api', device=device,
                                          enabled=True, interval_seconds=10)
        point = DataPoint.objects.create(device=device, source=source, identifier='speed', value='12',
                                         num_value=12, collected_at=timezone.now() - timedelta(seconds=60))
        node = self.component(index)
        TwinComponentBinding.objects.create(component=node, device=device, mappings={'rpm': 'speed'})
        return device, point, node

    def readings(self):
        rows = {row['id']: row['values'] for row in runtime_payload(self.version)['components']}
        return (state(self.node)['values']['rpm'], rows[self.node.id]['rpm'],
                rows[self.machine.id]['iot.speed'],
                placement_states(self.version, self.layout)[0]['values']['rpm'])

    def test_stale_point_is_not_revived_by_fresh_sibling(self):
        DataPoint.objects.create(device=self.device, identifier='current', value='8', collected_at=timezone.now())
        reference = point_payload(self.device, self.point)
        self.assertEqual(reference['quality'], 'STALE')
        for point in self.readings():
            self.assertEqual(point['quality'], reference['quality'])
            self.assertIn('30 秒', point['quality_reason'])
            self.assertTrue(point['stale'])
            self.assertEqual(point['collected_at'], self.point.collected_at.isoformat())
            self.assertGreaterEqual(point['age_sec'], 60)
            self.assertEqual(point['label'], '转速')
            self.assertEqual(point['unit'], 'rpm')
            self.assertEqual(point['source_id'], self.point.source_id)

    def test_slow_source_then_offline_and_recovery(self):
        self.device.connections.update(interval_seconds=60)
        for point in self.readings():
            self.assertEqual(point['quality'], 'GOOD')
            self.assertFalse(point['stale'])
        Gateway.objects.update(status=ConnStatus.OFFLINE)
        for point in self.readings():
            self.assertEqual(point['quality'], 'BAD')
            self.assertIn('网关', point['quality_reason'])
            self.assertTrue(point['stale'])
        Gateway.objects.update(status=ConnStatus.ONLINE)
        for point in self.readings():
            self.assertEqual(point['quality'], 'GOOD')

    def test_unseen_point_has_no_time_or_value(self):
        self.point.delete()
        for point in (state(self.node)['values']['rpm'],
                      placement_states(self.version, self.layout)[0]['values']['rpm']):
            self.assertEqual(point['quality'], 'UNCERTAIN')
            self.assertIsNone(point['value'])
            self.assertIsNone(point['collected_at'])
            self.assertTrue(point['stale'])

    def test_runtime_query_count_is_independent_of_component_count(self):
        with CaptureQueriesContext(connection) as first:
            runtime_payload(self.version)
        for index in range(2, 7):
            self.bind(index)
        with CaptureQueriesContext(connection) as many:
            result = runtime_payload(self.version)
        self.assertEqual(len(result['components']), 7)
        self.assertEqual(len(first), len(many))
