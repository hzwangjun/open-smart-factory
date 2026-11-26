from django.test import TestCase
from django.contrib.auth import get_user_model
from openplatform.models import NorthboundSystem
from wms.models import StockMovement

class TransportSimulationApiTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('sim-admin', 'a@example.test', 'test')
        self.user = get_user_model().objects.create_user('sim-viewer', password='test')
        self.system = NorthboundSystem.objects.create(code='SIM-WCS', name='模拟调度', business_direction='south')
        self.client.force_login(self.admin)

    def test_generic_simulation_is_isolated_and_ordered(self):
        data={'system':self.system.pk,'protocol':'generic','mapping':{'task':'job.id','robot':'job.robot','event':'job.state','station':'job.site'},'states':{'start':'started','move':'in_transit','end':'arrived'}}
        r=self.client.post('/api/v1/open/transport/profiles/',data,content_type='application/json')
        self.assertEqual(r.status_code,200,r.content)
        profile=r.json()['id']
        data={'profile':profile,'task_no':'T-001','robot':'R-01','source':'A','destination':'B'}
        r=self.client.post('/api/v1/open/transport/simulations/',data,content_type='application/json')
        self.assertEqual(r.status_code,200,r.content)
        task=r.json()['task']['id']
        self.assertEqual(self.client.post(f'/api/v1/open/transport/simulations/{task}/event/',{'event':'end'},content_type='application/json').status_code,400)
        for event in ('start','outbin','end'):
            r=self.client.post(f'/api/v1/open/transport/simulations/{task}/event/',{'event':event},content_type='application/json')
            self.assertEqual(r.status_code,200,r.content)
        self.assertEqual(r.json()['normalized']['phase'],'arrived')
        self.assertEqual(StockMovement.objects.count(),0)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/api/v1/open/transport/profiles/').status_code,403)
