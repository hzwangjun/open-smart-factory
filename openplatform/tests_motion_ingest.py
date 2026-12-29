from datetime import timedelta
from pathlib import Path

from django.contrib.auth.hashers import make_password
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from openplatform.models import Device, ThingModel, ThingProperty
from wcs.models import WcsEquipment, EquipmentLatestPosition, EquipmentPositionSample


class MotionIngestTests(TestCase):
    def setUp(self):
        self.eq = WcsEquipment.objects.create(code='R1', name='示例转运车', equipment_type='agv')
        self.model = ThingModel.objects.create(code='TEST-CART', name='示例转运车')
        for axis in 'xyz':
            ThingProperty.objects.create(thing_model=self.model, identifier='position_' + axis,
                                         name=axis, unit='mm' if axis == 'x' else 'm', data_type='float',
                                         scale=.5 if axis == 'z' else 1)
        self.device = Device.objects.create(thing_model=self.model, equipment=self.eq, code='CART',
                                            name='示例采集器', ingest_token_hash=make_password('test-key'))
        self.client = APIClient()
        self.time = timezone.now() - timedelta(seconds=10)
        self.frame = {'position_x': 1200, 'position_y': .3, 'position_z': -4}

    def send(self, key='1', values=None, seconds=0, token='test-key'):
        return self.client.post('/api/v1/open/ingest/' + self.device.code + '/',
                                {'message_id': key, 'values': values or self.frame,
                                 'collected_at': (self.time + timedelta(seconds=seconds)).isoformat()},
                                format='json', HTTP_AUTHORIZATION='Bearer ' + token)

    def test_token_scale_time_order_and_duplicate(self):
        self.assertEqual(self.send(token='wrong').status_code, 401)
        self.assertFalse(EquipmentPositionSample.objects.exists())
        self.assertEqual(self.send().status_code, 200)
        self.assertTrue(self.send().data['duplicate'])
        self.assertEqual(self.send('2', dict(self.frame, position_x=0), -2).status_code, 200)
        row = EquipmentLatestPosition.objects.get(code='R1')
        self.assertEqual((row.x, row.y, row.z, row.source), (1.2, .3, -2, 'iot'))
        self.assertAlmostEqual(row.timestamp, self.time.timestamp(), places=5)
        self.assertEqual(EquipmentPositionSample.objects.count(), 2)

    def test_partial_or_unusable_frame_is_not_a_position(self):
        for i, data in enumerate([{'position_x': 3}, {'position_y': 5, 'position_z': 6},
                                  dict(self.frame, position_y=11000)]):
            self.assertEqual(self.send(str(i), data).status_code, 200)
        self.assertEqual(self.send('future', seconds=60).status_code, 200)
        ThingProperty.objects.filter(thing_model=self.model, identifier='position_y').update(unit='ft')
        self.assertEqual(self.send('bad-unit').status_code, 200)
        self.assertFalse(EquipmentPositionSample.objects.exists())
        self.assertFalse(EquipmentLatestPosition.objects.exists())

    def test_simulator_and_two_axes(self):
        self.device.code = 'SIM-CART'
        self.device.save()
        ThingProperty.objects.filter(thing_model=self.model, identifier='position_z').delete()
        self.assertEqual(self.send(values={'position_x': 100, 'position_y': 1}).status_code, 200)
        row = EquipmentLatestPosition.objects.get()
        self.assertEqual((row.source, row.z), ('sim', 0))

    def test_motion_contract(self):
        doc = (Path(__file__).resolve().parents[1] / 'docs/iot_motion.md').read_text('utf-8-sig')
        for token in ['v1.1', '/api/v1/open/ingest/<code>/', 'iot', 'sim', *self.frame]:
            self.assertTrue(token in doc, '采集契约遗漏 ' + token)
