from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from openplatform.models import ThingModel, Device, DataPoint
from twin.models import TwinPointBinding
from twin.tests_base import TwinWorldMixin
from unittest.mock import patch

class MachinePointTests(TwinWorldMixin, TestCase):
    def setUp(self):
        self.world=self.make_world(); self.user=get_user_model().objects.create_superuser('point-admin',password='test')
        self.client=APIClient(); self.client.force_login(self.user)
        model=ThingModel.objects.create(code='machine-point-model',name='点位模型')
        self.device=Device.objects.create(code='machine-point-device',name='设备',thing_model=model)
        DataPoint.objects.create(device=self.device,identifier='speed',value='1',num_value=1,collected_at=timezone.now())
        self.url=f'/api/v1/twin/config/machines/{self.world.machine_a.pk}/point/'
    def test_single_machine_does_not_replace_other_bindings(self):
        other=TwinPointBinding.objects.create(machine=self.world.machine_b,device=self.device,point='speed',prop='value')
        response=self.client.put(self.url,{'device':self.device.pk,'point':'speed','prop':'num_value'},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(TwinPointBinding.objects.count(),2)
        self.assertEqual(self.client.delete(self.url).status_code,200)
        self.assertTrue(TwinPointBinding.objects.filter(pk=other.pk).exists())
    def test_hidden_source_cannot_be_changed_or_deleted(self):
        binding=TwinPointBinding.objects.create(machine=self.world.machine_a,device=self.device,point='speed',prop='value')
        with patch('openplatform.views.scoped_devices',return_value=Device.objects.none()):
            self.assertEqual(self.client.delete(self.url).status_code,403)
            self.assertEqual(self.client.put(self.url,{'device':self.device.pk,'point':'speed'},format='json').status_code,403)
        self.assertTrue(TwinPointBinding.objects.filter(pk=binding.pk).exists())
    def test_invalid_input_does_not_write(self):
        self.assertEqual(self.client.put(self.url,{'device':None,'point':'speed'},format='json').status_code,400)
        self.assertEqual(self.client.put(self.url,{'device':self.device.pk,'point':'missing'},format='json').status_code,400)
        self.assertFalse(TwinPointBinding.objects.exists())
    def test_omitted_prop_preserves_existing_value(self):
        binding=TwinPointBinding.objects.create(machine=self.world.machine_a,device=self.device,point='speed',prop='status')
        response=self.client.put(self.url,{'device':self.device.pk,'point':'speed'},format='json')
        self.assertEqual(response.status_code,200,response.data)
        binding.refresh_from_db();self.assertEqual(binding.prop,'status')
