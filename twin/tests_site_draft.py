from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from .models import TwinModelAsset
from .tests_base import TwinWorldMixin


class SiteDraftTests(TwinWorldMixin, TestCase):
    def setUp(self):
        self.world=self.make_world()
        self.user=get_user_model().objects.create_superuser('site-draft-admin',password='test')
        self.client=APIClient();self.client.force_login(self.user)

    def test_template_drops_real_space_references(self):
        document=self.client.get('/api/v1/twin/editor/site-draft/',{'floor_id':self.world.floor.pk}).data['document']
        self.assertTrue(any(n.get('zone_ref') for n in document['nodes']))
        result=self.client.post('/api/v1/twin/editor/scene-templates/',{'document':document},format='json')
        self.assertEqual(result.status_code,201,result.data)
        from twin.models import TwinSceneDraft
        nodes=TwinSceneDraft.objects.get(pk=result.data['id']).document['nodes']
        self.assertTrue(all(not any(k in n for k in ('zone_ref','floor_ref','building_ref')) and not n.get('binding') for n in nodes))

    def test_assign_rejects_machine_from_other_workshop(self):
        response=self.client.post('/api/v1/mdm/zones/%s/machines/' % self.world.zone_a.pk,{'machine_ids':[self.world.machine_b.pk]},format='json')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['data']['moved'],0)
        self.assertTrue(response.json()['data']['skipped'])
        self.world.machine_b.refresh_from_db()
        self.assertEqual(self.world.machine_b.space_zone_id,self.world.zone_b.pk)

    def test_zone_detail_exposes_selectable_business_labels(self):
        response=self.client.get('/api/v1/mdm/zones/%s/' % self.world.zone_a.pk)
        self.assertEqual(response.status_code,200,response.content)
        data=response.json()['data']
        self.assertTrue(any(x['value']==self.world.zone_a.kind and x['label'] for x in data['kind_options']))
        self.assertTrue(any(x['value']=='fabric' and x['label'] for x in data['workshop_options']))

    def test_generates_editable_document_without_changing_master_data(self):
        machine=self.world.machine_a
        machine.pos_x=1000;machine.pos_y=2000;machine.pos_w=3000;machine.pos_h=4000;machine.save()
        response=self.client.get('/api/v1/twin/editor/site-draft/',{'floor_id':self.world.floor.pk})
        self.assertEqual(response.status_code,200,response.data)
        nodes=response.data['document']['nodes'];node=next(n for n in nodes if n.get('binding')=={'kind':'machine','id':machine.pk})
        self.assertTrue(any(n.get('zone_ref')==self.world.zone_a.pk for n in nodes))
        self.assertTrue(any(n.get('floor_ref')==self.world.floor.pk for n in nodes))
        self.assertEqual(node['position'],[2.5,.2,4.0]);self.assertFalse(TwinModelAsset.objects.exists())
        created=self.client.post('/api/v1/twin/editor/drafts/',{'document':response.data['document']},format='json')
        self.assertEqual(created.status_code,201,created.data)
        from twin.models import TwinSceneDraft
        self.assertTrue(any(n.get('zone_ref')==self.world.zone_a.pk for n in TwinSceneDraft.objects.get(asset_id=created.data['asset_id']).document['nodes']))
        self.assertEqual(self.client.delete('/api/v1/mdm/zones/%s/' % self.world.zone_a.pk).status_code,409)
        machine.refresh_from_db();self.assertEqual(machine.pos_x,1000)

    def test_requires_visible_floor_and_rejects_excessive_nodes(self):
        from mdm.models import Machine
        self.assertEqual(self.client.get('/api/v1/twin/editor/site-draft/',{'floor_id':99999}).status_code,400)
        Machine.objects.bulk_create([Machine(code='LIMIT-%03d'%i,name='设备',workshop='fabric',space_zone=self.world.zone_a) for i in range(254)])
        self.assertEqual(self.client.get('/api/v1/twin/editor/site-draft/',{'floor_id':self.world.floor.pk}).status_code,400)

    def test_scoped_user_does_not_receive_other_workshop(self):
        from common.tests import make_user
        user=make_user('site-fabric',role='车间主任',workshops=['fabric'])
        self.client.force_login(user)
        response=self.client.get('/api/v1/twin/editor/site-draft/',{'floor_id':self.world.floor.pk})
        self.assertEqual(response.status_code,200,response.data)
        nodes=response.data['document']['nodes'];names=[n['name'] for n in nodes]
        self.assertIn('A车间',names);self.assertNotIn('B车间',names)
        self.assertNotIn(self.world.machine_b.pk,[n['binding']['id'] for n in nodes if n.get('binding')])

    def test_factory_draft_includes_hierarchy_and_leaves_master_data(self):
        response=self.client.get('/api/v1/twin/editor/site-draft/',{'factory':'1'})
        self.assertEqual(response.status_code,200,response.data)
        nodes=response.data['document']['nodes']
        self.assertTrue({'site','building','floor','workshop','device'}.issubset({n['navigation']['role'] for n in nodes}))
        self.assertFalse(TwinModelAsset.objects.exists())
        created=self.client.post('/api/v1/twin/editor/drafts/',{'document':response.data['document']},format='json')
        self.assertEqual(created.status_code,201,created.data)

    def test_factory_preserves_rotation_and_floor_height(self):
        from mdm.models import FloorLevel, SpaceZone
        b=self.world.floor.building; b.rotation=90; b.save()
        floor=FloorLevel.objects.create(building=b,level=1,name='2F',height=8000)
        SpaceZone.objects.create(floor=floor,code='UP',name='二层',workshop='fabric',ox=1000,oy=2000,w=4000,h=3000)
        response=self.client.get('/api/v1/twin/editor/site-draft/',{'factory':'1'})
        self.assertEqual(response.status_code,200,response.data)
        nodes=response.data['document']['nodes']; upper=next(n for n in nodes if n['name']=='二层')
        self.assertEqual(upper['rotation'],90);self.assertEqual(upper['position'][1],8.1)
        building=next(n for n in nodes if n['navigation']['role']=='building')
        self.assertAlmostEqual(upper['position'][0]-building['position'][0], b.depth/2000-3.5)
        self.assertAlmostEqual(upper['position'][2]-building['position'][2], 3-b.width/2000)

    def test_large_factory_scales_site_ground_without_moving_nodes(self):
        b=self.world.floor.building; b.cx=300000; b.save()
        from mdm.models import Building, FloorLevel, SpaceZone
        other=Building.objects.create(code='T9',name='远端楼',cx=-300000)
        floor=FloorLevel.objects.create(building=other,level=0,name='1F')
        SpaceZone.objects.create(floor=floor,code='FAR',name='远端区域',workshop='fabric')
        r=self.client.get('/api/v1/twin/editor/site-draft/',{'factory':'1'})
        self.assertEqual(r.status_code,200,r.data)
        root=r.data['document']['nodes'][0]
        self.assertGreater(root['scale'][0],1)
        self.assertGreater(root['params']['width']*root['scale'][0],600)

    def test_empty_floor_can_generate_and_save_for_all_scope_only(self):
        from mdm.models import FloorLevel
        from common.tests import make_user
        floor=FloorLevel.objects.create(building=self.world.floor.building,level=7,name='空楼层')
        url='/api/v1/twin/editor/site-draft/'
        response=self.client.get(url,{'floor_id':floor.pk})
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(response.data['document']['nodes'][0]['floor_ref'],floor.pk)
        created=self.client.post('/api/v1/twin/editor/drafts/',{'document':response.data['document']},format='json')
        self.assertEqual(created.status_code,201,created.data)
        self.client.force_login(make_user('empty-floor-limited',role='车间主任',workshops=['fabric']))
        self.assertEqual(self.client.get(url,{'floor_id':floor.pk}).status_code,400)
        denied=self.client.post('/api/v1/twin/editor/drafts/',{'document':response.data['document']},format='json')
        self.assertEqual(denied.status_code,400)

    def test_detached_machine_reference_is_scoped_and_dropped_from_templates(self):
        document=self.client.get('/api/v1/twin/editor/site-draft/',{'floor_id':self.world.floor.pk}).data['document']
        node=next(n for n in document['nodes'] if n.get('binding')=={'kind':'machine','id':self.world.machine_a.pk})
        node['binding']=None
        node['detached_machine_id']=self.world.machine_a.pk
        created=self.client.post('/api/v1/twin/editor/drafts/',{'document':document},format='json')
        self.assertEqual(created.status_code,201,created.data)
        template=self.client.post('/api/v1/twin/editor/scene-templates/',{'document':document},format='json')
        self.assertEqual(template.status_code,201,template.data)
        from twin.models import TwinSceneDraft
        self.assertTrue(all('detached_machine_id' not in n for n in TwinSceneDraft.objects.get(pk=template.data['id']).document['nodes']))
        node['binding']={'kind':'machine','id':self.world.machine_a.pk}
        self.assertEqual(self.client.post('/api/v1/twin/editor/drafts/',{'document':document},format='json').status_code,400)

    def test_detached_reference_cannot_expose_another_workshop_machine(self):
        from common.tests import make_user
        self.client.force_login(make_user('detached-scoped',role='车间主任',workshops=['fabric']))
        document=self.client.get('/api/v1/twin/editor/site-draft/',{'floor_id':self.world.floor.pk}).data['document']
        node=next(n for n in document['nodes'] if n.get('binding')=={'kind':'machine','id':self.world.machine_a.pk})
        node['binding']=None
        node['detached_machine_id']=self.world.machine_b.pk
        self.assertEqual(self.client.post('/api/v1/twin/editor/drafts/',{'document':document},format='json').status_code,400)
