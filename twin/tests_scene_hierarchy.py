import copy
from pathlib import Path

import numpy as np
import trimesh
from django.test import TestCase

from .models import TwinModelAsset, TwinAssetVersion
from .scene_editor_views import build_glb
from . import tests_scene_editor as editor_tests
from .tests_base import TwinWorldMixin


class SceneHierarchyTests(TwinWorldMixin,TestCase):
    setUp=editor_tests.SceneEditorTests.setUp
    node=editor_tests.SceneEditorTests.node
    create=editor_tests.SceneEditorTests.create
    compile=editor_tests.SceneEditorTests.compile

    def hierarchy(self):
        site=self.node('floor','1'*32);site.update(name='测试工厂',navigation={'role':'site'},position=[0,0,0])
        building=self.node('building','2'*32);building.update(name='生产楼',parent_id=site['id'],navigation={'role':'building'})
        workshop=self.node('floor','3'*32);workshop.update(name='制袋车间',parent_id=building['id'],navigation={'role':'workshop'},position=[5,.1,3])
        device=self.node('bag_machine','4'*32);device.update(name='制袋机',parent_id=workshop['id'],navigation={'role':'device'},position=[7,.2,4],binding={'kind':'machine','id':self.world.machine_a.pk})
        self.document={'schema':1,'name':'分层工厂','nodes':[site,building,workshop,device]}
        return self.document

    def test_preview_and_save_preserve_hierarchy_and_reject_cycles_or_missing_parent(self):
        self.hierarchy();draft=self.create()
        self.assertEqual(draft['document']['nodes'][3]['parent_id'],'3'*32)
        for change in ['cycle','missing','invalid-role','nonuniform-parent']:
            document=copy.deepcopy(self.document)
            if change=='cycle':document['nodes'][0]['parent_id']='4'*32
            if change=='missing':document['nodes'][1]['parent_id']='f'*32
            if change=='invalid-role':document['nodes'][0]['navigation']={'role':'not-a-role'}
            if change=='nonuniform-parent':document['nodes'][0]['scale']=[2,1,1]
            response=self.client.put(f"/api/v1/twin/assets/{draft['asset_id']}/editor/",{'revision':draft['revision'],'document':document},format='json')
            self.assertEqual(response.status_code,400,response.data)

    def test_hierarchy_export_preserves_world_positions_rotations_and_scale(self):
        self.hierarchy();self.document['nodes'][1]['scale']=[1.2,1.2,1.2]
        # Deliberately place the child before its parent in the document.
        self.document['nodes'].reverse()
        path=Path(self.folder.name)/'hierarchy.glb';build_glb(self.document,path)
        scene=trimesh.load_scene(path,process=False)
        for node in self.document['nodes']:
            anchor='canvas_'+node['id'];world=scene.graph.get(anchor)[0]
            expected=trimesh.transformations.rotation_matrix(np.radians(node['rotation']),[0,1,0]);expected[:3,3]=node['position'];expected[:3,:3]=expected[:3,:3]@np.diag(node.get('scale',[1,1,1]))
            np.testing.assert_allclose(world,expected,atol=1e-6)
            if node.get('parent_id'):self.assertEqual(scene.graph.transforms.parents[anchor],'canvas_'+node['parent_id'])

    def test_published_hierarchy_and_machine_state_reach_both_screens(self):
        from .import_service import process_job
        self.hierarchy();draft=self.create();result=self.compile(draft);pk=result['version']['id']
        self.assertTrue(process_job(result['job']['id']))
        response=self.client.post(f'/api/v1/twin/versions/{pk}/confirm-import/',{},format='json')
        self.assertEqual(response.status_code,200,response.data)
        response=self.client.post(f'/api/v1/twin/versions/{pk}/publish/',{},format='json');self.assertEqual(response.status_code,200,response.data)
        for target in ['twin','warehouse']:
            self.assertEqual(self.client.post(f'/api/v1/twin/screens/{target}/',{'version_id':pk},format='json').status_code,200)
            data=self.client.get(f'/api/v1/twin/screens/{target}/').data['version']
            components={c['navigation'].get('role'):c for c in data['components'] if c['navigation']}
            self.assertEqual(set(components),{'site','building','workshop','device'})
            self.assertEqual(components['device']['parent_id'],components['workshop']['id'])
            state=self.client.get(f'/api/v1/twin/screens/{target}/runtime/').data
            machine=next(c for c in state['components'] if c['navigation'].get('role')=='device')
            self.assertEqual(machine['business']['id'],self.world.machine_a.pk)
        # Renaming an imported canvas updates both the picker and asset list.
        self.document['name']='分层工厂 · 新名称'
        response=self.client.put(f"/api/v1/twin/assets/{draft['asset_id']}/editor/",{'revision':draft['revision'],'document':self.document},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(TwinModelAsset.objects.get(pk=draft['asset_id']).name,self.document['name'])
        self.assertEqual(TwinAssetVersion.objects.get(pk=pk).status,'published')
