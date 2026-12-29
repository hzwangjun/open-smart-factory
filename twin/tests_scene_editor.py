import copy
import tempfile
from pathlib import Path

import trimesh
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import TwinSceneDraft, TwinModelAsset, TwinAssetVersion, TwinLightweightJob, TwinComponentBinding
from .scene_editor_geometry import TEMPLATES
from .scene_editor_views import build_glb
from .tests_base import TwinWorldMixin


class SceneEditorTests(TwinWorldMixin, TestCase):
    def setUp(self):
        self.world=self.make_world()
        self.user=get_user_model().objects.create_superuser('editor-admin',password='test')
        self.client=APIClient();self.client.force_login(self.user)
        self.folder=tempfile.TemporaryDirectory();self.addCleanup(self.folder.cleanup)
        self.settings_override=override_settings(MEDIA_ROOT=self.folder.name)
        self.settings_override.enable();self.addCleanup(self.settings_override.disable)
        self.document={'schema':1,'name':'立库画布','nodes':[self.node('rack')]}

    def node(self,kind,ident='a'*32):
        spec=TEMPLATES[kind]
        return {'id':ident,'name':spec['name'],'kind':kind,'position':[2,0,3],
                'rotation':30,'color':spec['color'],'params':{k:v[0] for k,v in spec['params'].items()},'binding':None}

    def create(self):
        response=self.client.post('/api/v1/twin/editor/drafts/',{'document':self.document},format='json')
        self.assertEqual(response.status_code,201,response.data)
        return response.data

    def test_asrs_snapshot_is_versioned_and_stale_config_is_rejected(self):
        from wms.models import AsrsRackConfig
        rack=AsrsRackConfig.objects.get(library='stacker_a')
        node=self.node('asrs');node.update(asrs_rack_id=rack.pk,asrs_revision=rack.revision)
        self.document['nodes']=[node]
        draft=self.create()
        result=self.compile(draft)
        job=TwinLightweightJob.objects.get(pk=result['job']['id'])
        snapshot=job.params['asrs_snapshots'][node['id']]
        from .runtime_views import version_row
        job.status='succeeded';job.save(update_fields=['status'])
        self.assertEqual(version_row(job.asset_version)['asrs_snapshots'][node['id']],snapshot)
        self.assertEqual(snapshot['library'],rack.library)
        self.assertEqual(snapshot['revision'],rack.revision)
        rack.revision+=1;rack.save(update_fields=['revision'])
        response=self.client.post(f"/api/v1/twin/assets/{draft['asset_id']}/editor/compile/",{'revision':draft['revision']},format='json')
        self.assertEqual(response.status_code,409)
        self.assertEqual(job.params['asrs_snapshots'][node['id']]['revision'],snapshot['revision'])

    def test_machine_point_binding_shared_in_preview_and_component_state(self):
        from django.utils import timezone
        from openplatform.models import ThingModel, Device, DataPoint
        from .models import TwinPointBinding, TwinAssetComponent
        from .component_views import state
        model=ThingModel.objects.create(code='point-model',name='点位模型')
        device=Device.objects.create(code='point-device',name='点位设备',thing_model=model)
        DataPoint.objects.create(device=device,identifier='speed',value='12',num_value=12,collected_at=timezone.now())
        TwinPointBinding.objects.create(machine=self.world.machine_a,device=device,point='speed')
        self.document['nodes'][0]['binding']={'kind':'machine','id':self.world.machine_a.pk}
        response=self.client.post('/api/v1/twin/editor/preview-values/',{'document':self.document},format='json')
        self.assertEqual(response.status_code,200,response.data)
        point=response.data['nodes'][0]['values']['iot.speed']
        self.assertEqual(point['value'],12)
        self.assertIn('quality',point)
        asset=self.make_asset(self.world,code='point-asset')
        component=TwinAssetComponent.objects.create(asset_version=asset.versions.first(),comp_id='point-component',name='设备')
        binding=TwinComponentBinding.objects.create(component=component,machine=self.world.machine_a)
        result=state(component,binding)
        self.assertEqual(result['values']['iot.speed']['value'],12)
        self.assertEqual(result['values']['iot.speed']['quality'],point['quality'])
        from unittest.mock import patch
        with patch('twin.component_sources.scoped_devices',return_value=Device.objects.none()):
            self.assertNotIn('iot.speed',state(component,binding)['values'])
        from datetime import timedelta
        DataPoint.objects.filter(device=device).update(collected_at=timezone.now()-timedelta(days=1))
        self.assertTrue(state(component,binding)['values']['iot.speed']['stale'])
        DataPoint.objects.filter(device=device).delete()
        self.assertNotIn('iot.speed',state(component,binding)['values'])

    def compile(self,draft):
        response=self.client.post(f"/api/v1/twin/assets/{draft['asset_id']}/editor/compile/",{'revision':draft['revision']},format='json')
        self.assertIn(response.status_code,(200,201),response.data)
        return response.data

    def test_templates_and_preview_share_geometry_budget_and_units(self):
        response=self.client.get('/api/v1/twin/editor/templates/')
        self.assertEqual(response.status_code,200)
        self.assertEqual(set(response.data['templates']),set(TEMPLATES))
        response=self.client.post('/api/v1/twin/editor/preview/',{'document':self.document},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual((response.data['units'],response.data['up_axis']),('m','Y'))
        self.assertEqual(response.data['nodes'][0]['id'],'a'*32)
        self.assertGreater(len(response.data['nodes'][0]['parts']),20)

    def test_save_reload_and_optimistic_conflict(self):
        draft=self.create();url=f"/api/v1/twin/assets/{draft['asset_id']}/editor/"
        self.document['nodes'][0]['position'][0]=6
        response=self.client.put(url,{'revision':1,'document':self.document},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(response.data['revision'],2)
        self.assertEqual(self.client.get(url).data['document'],self.document)
        self.assertEqual(self.client.put(url,{'revision':1,'document':self.document},format='json').status_code,409)
        self.assertEqual(TwinSceneDraft.objects.get().revision,2)

    def test_reject_invalid_inputs_without_creating_assets(self):
        invalid=[]
        for field,value in [('position',[float('inf'),0,0]),('id','not-a-uuid'),('color','red'),('kind','script')]:
            doc=copy.deepcopy(self.document);doc['nodes'][0][field]=value;invalid.append(doc)
        doc=copy.deepcopy(self.document);doc['nodes'][0]['params']['layers']=999;invalid.append(doc)
        doc=copy.deepcopy(self.document);doc['nodes']*=2;invalid.append(doc)
        doc=copy.deepcopy(self.document);doc['nodes'][0]['binding']={'kind':'device','id':999999};invalid.append(doc)
        for doc in invalid:
            with self.subTest(doc=doc):
                if doc['nodes'][0]['position'][0]==float('inf'):
                    # DRF's strict JSON encoder rejects infinity before the request.
                    from rest_framework.exceptions import ValidationError
                    from .scene_editor_views import validate_document
                    with self.assertRaises(ValidationError):validate_document(doc)
                else:self.assertEqual(self.client.post('/api/v1/twin/editor/drafts/',{'document':doc},format='json').status_code,400)
        self.assertFalse(TwinModelAsset.objects.exists())
        self.assertEqual(self.client.post('/api/v1/twin/editor/preview/',{'asset_id':'bad','document':self.document},format='json').status_code,400)
        self.assertEqual(self.client.post('/api/v1/twin/editor/preview/',{'asset_id':99999,'document':self.document},format='json').status_code,404)

    def test_actual_glb_preserves_anchor_and_shared_meshes(self):
        self.document['nodes'].append(self.node('rack','b'*32))
        path=Path(self.folder.name)/'canvas.glb';faces=build_glb(self.document,path)
        scene=trimesh.load_scene(path,process=False)
        self.assertIn('canvas_'+'a'*32,scene.graph.nodes)
        self.assertIn('canvas_'+'b'*32,scene.graph.nodes)
        self.assertLess(len(scene.geometry),len(scene.graph.nodes_geometry)/2)
        self.assertGreater(faces,100)
        self.assertLess(path.stat().st_size,200000)

    def test_transform_scale_is_validated_and_exported(self):
        self.document['nodes']=[self.node('device')]
        self.document['nodes'][0].update(rotation=0,scale=[2,3,4])
        draft=self.create();self.assertEqual(draft['document']['nodes'][0]['scale'],[2,3,4])
        path=Path(self.folder.name)/'scaled.glb';build_glb(draft['document'],path)
        scene=trimesh.load_scene(path,process=False)
        matrix,_=scene.graph.get('canvas_'+'a'*32)
        self.assertEqual(list(matrix.diagonal()[:3]),[2,3,4])
        self.document['nodes'][0]['scale']=[0,3,4]
        response=self.client.post('/api/v1/twin/editor/preview/',{'document':self.document},format='json')
        self.assertEqual(response.status_code,400)

    def test_unchanged_draft_rebuilds_after_geometry_upgrade(self):
        from unittest.mock import patch
        from .scene_editor_views import build_glb
        draft = self.create()
        first = self.compile(draft)
        with patch('twin.scene_editor_views.build_glb', wraps=build_glb) as rebuild:
            self.compile(draft)
            rebuild.assert_not_called()
            with patch('twin.scene_editor_views.GEOMETRY_VERSION', 3):
                again = self.compile(draft)
                rebuild.assert_called_once()
                self.assertEqual(again['version']['id'], first['version']['id'])

    def test_compile_is_idempotent_and_binding_changes_create_new_version(self):
        draft=self.create();first=self.compile(draft);second=self.compile(draft)
        self.assertEqual(first['version']['id'],second['version']['id'])
        url=f"/api/v1/twin/assets/{draft['asset_id']}/editor/"
        self.document['nodes'][0]['binding']={'kind':'machine','id':self.world.machine_a.pk}
        updated=self.client.put(url,{'revision':1,'document':self.document},format='json').data
        third=self.compile(updated)
        self.assertNotEqual(first['version']['id'],third['version']['id'])
        self.document['nodes'][0]['binding']=None
        reverted=self.client.put(url,{'revision':2,'document':self.document},format='json').data
        self.assertEqual(self.compile(reverted)['version']['id'],first['version']['id'])
        self.assertEqual(TwinAssetVersion.objects.count(),2)

    def test_end_to_end_conversion_import_binding_publication_and_both_screens(self):
        from .import_service import process_job
        from .models import TwinPointBinding
        from openplatform.models import ThingModel, Device, DataPoint
        from django.utils import timezone
        model=ThingModel.objects.create(code='chain-model',name='点位模型')
        device=Device.objects.create(code='chain-device',name='点位设备',thing_model=model)
        DataPoint.objects.create(device=device,identifier='speed',value='12',num_value=12,collected_at=timezone.now())
        TwinPointBinding.objects.create(machine=self.world.machine_a,device=device,point='speed')
        self.document['nodes'][0]['binding']={'kind':'machine','id':self.world.machine_a.pk}
        preview=self.client.post('/api/v1/twin/editor/preview-values/',{'document':self.document},format='json')
        self.assertEqual(preview.status_code,200,preview.data)
        self.assertEqual(preview.data['nodes'][0]['values']['iot.speed']['value'],12)
        draft=self.create();result=self.compile(draft)
        job=TwinLightweightJob.objects.get(pk=result['job']['id'])
        self.assertTrue(process_job(job.pk),TwinLightweightJob.objects.get(pk=job.pk).error_message)
        version=TwinAssetVersion.objects.get(pk=result['version']['id'])
        self.assertFalse(version.import_confirmed)
        response=self.client.post(f'/api/v1/twin/versions/{version.pk}/confirm-import/',{},format='json')
        self.assertEqual(response.status_code,200,response.data)
        binding=TwinComponentBinding.objects.get(component__asset_version=version)
        self.assertEqual(binding.machine_id,self.world.machine_a.pk)
        self.assertTrue(binding.component.path.endswith('canvas_'+'a'*32))
        response=self.client.post(f'/api/v1/twin/versions/{version.pk}/publish/',{},format='json')
        self.assertEqual(response.status_code,200,response.data)
        for target in ('warehouse','twin'):
            response=self.client.post(f'/api/v1/twin/screens/{target}/',{'version_id':version.pk},format='json')
            self.assertEqual(response.status_code,200,response.data)
            response=self.client.get(f'/api/v1/twin/screens/{target}/runtime/')
            self.assertEqual(response.status_code,200,response.data)
            self.assertTrue(any(c['business'] and c['business']['id']==self.world.machine_a.pk for c in response.data['components']))
            component=next(c for c in response.data['components'] if c['business'] and c['business']['id']==self.world.machine_a.pk)
            self.assertEqual(component['values']['iot.speed']['value'],12)
            self.assertEqual(component['values']['iot.speed']['quality'],preview.data['nodes'][0]['values']['iot.speed']['quality'])

    def test_empty_draft_saves_but_does_not_compile(self):
        self.document['nodes']=[];draft=self.create()
        response=self.client.post(f"/api/v1/twin/assets/{draft['asset_id']}/editor/compile/",{'revision':1},format='json')
        self.assertEqual(response.status_code,400)
        self.assertFalse(TwinAssetVersion.objects.exists())

    def test_draft_model_reference_protects_source_and_preserves_imported_hierarchy(self):
        from . import storage
        source=self.make_asset(self.world)
        version=source.versions.get()
        scene=trimesh.Scene();scene.graph.update(frame_to='equipment_group',frame_from='world')
        scene.add_geometry(trimesh.creation.box(),node_name='motor',parent_node_name='equipment_group')
        path=Path(self.folder.name)/'source.glb';scene.export(path)
        key=storage.object_key_for(storage.sha256_of(path),'.glb');storage.save_file(path,key)
        TwinLightweightJob.objects.create(asset_version=version,status='succeeded',output_object_key=key)
        node=self.node('model');node['model_version_id']=version.pk;self.document['nodes']=[node]
        draft=self.create()
        response=self.client.delete(f'/api/v1/twin/assets/{source.pk}/')
        self.assertEqual(response.status_code,409,response.data)
        result=self.compile(draft)
        scene=trimesh.load_scene(storage.abs_path(TwinAssetVersion.objects.get(pk=result['version']['id']).object_key),process=False)
        self.assertGreaterEqual(len(scene.graph.nodes),5)
        self.assertEqual(self.client.delete(f"/api/v1/twin/assets/{draft['asset_id']}/").status_code,204)
        self.assertEqual(self.client.delete(f'/api/v1/twin/assets/{source.pk}/').status_code,204)

    def test_unauthenticated_cannot_access_editor(self):
        self.client.logout()
        self.assertIn(self.client.get('/api/v1/twin/editor/templates/').status_code,(401,403))

    def test_readonly_can_preview_but_cannot_save(self):
        user=get_user_model().objects.create_user('editor-reader',password='test')
        group,_=Group.objects.get_or_create(name='只读访客');user.groups.add(group)
        self.client.force_login(user)
        self.assertEqual(self.client.get('/api/v1/twin/editor/templates/').status_code,200)
        self.assertEqual(self.client.post('/api/v1/twin/editor/preview/',{'document':self.document},format='json').status_code,200)
        self.assertEqual(self.client.post('/api/v1/twin/editor/drafts/',{'document':self.document},format='json').status_code,403)
        self.assertFalse(TwinSceneDraft.objects.exists())

    def test_existing_import_opens_as_fork_without_mutating_original(self):
        source=self.make_asset(self.world);version=source.versions.get()
        TwinLightweightJob.objects.create(asset_version=version,status='succeeded',output_object_key='test.glb')
        response=self.client.get(f'/api/v1/twin/assets/{source.pk}/editor/')
        self.assertEqual(response.status_code,200,response.data)
        self.assertTrue(response.data['forked']);self.assertIsNone(response.data['asset_id'])
        self.assertEqual(response.data['document']['nodes'][0]['model_version_id'],version.pk)
        self.assertFalse(TwinSceneDraft.objects.exists())

    def test_unpublished_confirmed_import_can_be_inserted_into_canvas(self):
        source=self.make_asset(self.world,status='pending_review');version=source.versions.get()
        TwinLightweightJob.objects.create(asset_version=version,status='succeeded',output_object_key='test.glb')
        self.assertTrue(self.client.get(f'/api/v1/twin/assets/{source.pk}/editor/').data['forked'])
        options=self.client.get('/api/v1/twin/editor/model-options/').data['items']
        self.assertTrue(any(row['id']==version.pk for row in options))
        node=self.node('model');node['model_version_id']=version.pk;self.document['nodes']=[node]
        self.create()

    def test_template_save_list_copy_edit_and_delete_are_independent(self):
        self.document['nodes'][0]['binding']={'kind':'machine','id':self.world.machine_a.pk}
        original=self.create()
        result=self.client.post('/api/v1/twin/editor/scene-templates/',{'document':self.document},format='json')
        self.assertEqual(result.status_code,201,result.data);template_id=result.data['id']
        template=TwinSceneDraft.objects.get(pk=template_id)
        self.assertTrue(template.is_template);self.assertIsNone(template.document['nodes'][0]['binding'])
        items=self.client.get('/api/v1/twin/editor/scene-templates/').data['items']
        self.assertEqual(items[0]['id'],template_id);self.assertNotIn('document',items[0])
        projects=self.client.get('/api/v1/twin/editor/projects/').data['items']
        self.assertNotIn(template.asset_id,[p['id'] for p in projects])
        fork=self.client.get(f'/api/v1/twin/assets/{template.asset_id}/editor/').data
        self.assertTrue(fork['forked']);self.assertIsNone(fork['asset_id'])
        doc=self.client.get(f'/api/v1/twin/editor/scene-templates/{template_id}/').data['document']
        doc=copy.deepcopy(doc);doc['name']='模板副本';doc['nodes'][0]['params']['layers']=8
        created=self.client.post('/api/v1/twin/editor/drafts/',{'document':doc},format='json')
        self.assertEqual(created.status_code,201,created.data)
        template.refresh_from_db();self.assertEqual(template.document['nodes'][0]['params']['layers'],5)
        self.assertEqual(self.client.delete(f'/api/v1/twin/editor/scene-templates/{template_id}/').status_code,204)
        self.assertTrue(TwinSceneDraft.objects.filter(asset_id=original['asset_id']).exists())
        self.assertTrue(TwinSceneDraft.objects.filter(asset_id=created.data['asset_id']).exists())

    def test_empty_template_is_rejected(self):
        self.document['nodes']=[]
        self.assertEqual(self.client.post('/api/v1/twin/editor/scene-templates/',{'document':self.document},format='json').status_code,400)
        self.assertFalse(TwinSceneDraft.objects.exists())


class IndustrialIterationTests(TwinWorldMixin, TestCase):
    setUp=SceneEditorTests.setUp
    node=SceneEditorTests.node
    # Keep independent verification focused on newly introduced geometry and live data.
    def test_workshop_templates_export_and_reload(self):
        from twin.management.commands.twin_install_workshop_templates import documents
        for code,name,nodes in documents():
            from .scene_editor_views import validate_document
            document=validate_document({'schema':1,'name':name,'nodes':nodes})
            path=Path(self.folder.name)/(code+'.glb');faces=build_glb(document,path)
            scene=trimesh.load_scene(path,process=False)
            self.assertGreater(faces,0);self.assertLess(faces,500000)
            for n in nodes:self.assertIn('canvas_'+n['id'],scene.graph.nodes)
    def test_unsaved_configuration_preview_uses_business_data(self):
        self.document['nodes'][0]['binding']={'kind':'machine','id':self.world.machine_a.pk}
        self.document['nodes'][0]['behaviors']=[{'kind':'highlight','property':'fault','operator':'gte','threshold':1,'color':'#ef4444'}]
        response=self.client.post('/api/v1/twin/editor/preview-values/',{'document':self.document},format='json')
        self.assertEqual(response.status_code,200,response.data)
        self.assertFalse(response.data['nodes'][0]['values']['fault']['value'])
        self.world.machine_a.status='fault';self.world.machine_a.save()
        response=self.client.post('/api/v1/twin/editor/preview-values/',{'document':self.document},format='json')
        self.assertTrue(response.data['nodes'][0]['values']['fault']['value'])
        self.assertFalse(TwinSceneDraft.objects.exists())

    create=SceneEditorTests.create
    compile=SceneEditorTests.compile
    def test_configuration_survives_conversion_and_publish(self):
        self.document['nodes'][0]['behaviors']=[{'kind':'highlight','property':'fault','operator':'gte','threshold':1,'color':'#ef4444'}]
        SceneEditorTests.test_end_to_end_conversion_import_binding_publication_and_both_screens(self)
        self.assertEqual(TwinComponentBinding.objects.get().behaviors,self.document['nodes'][0]['behaviors'])

    def test_asrs_canvas_publish_is_discoverable_and_selectable_on_screen(self):
        from twin.management.commands.twin_install_workshop_templates import documents
        from .import_service import process_job
        _,name,nodes=next(item for item in documents() if item[0]=='ASRS')
        self.document={'schema':1,'name':name,'nodes':nodes}
        draft=self.create();result=self.compile(draft);pk=result['version']['id']
        self.assertEqual(self.client.get('/api/v1/twin/screens/warehouse/options/').data['items'],[])
        self.assertTrue(process_job(result['job']['id']))
        self.assertEqual(self.client.post(f'/api/v1/twin/versions/{pk}/confirm-import/',{},format='json').status_code,200)
        self.assertEqual(self.client.get('/api/v1/twin/screens/warehouse/options/').data['items'],[])
        self.assertEqual(self.client.post(f'/api/v1/twin/versions/{pk}/publish/',{},format='json').status_code,200)
        options=self.client.get('/api/v1/twin/screens/warehouse/options/').data
        self.assertTrue(options['can_manage']);self.assertEqual(options['items'][0]['id'],pk)
        self.assertEqual(self.client.post('/api/v1/twin/screens/warehouse/',{'version_id':pk},format='json').status_code,200)
        self.assertEqual(self.client.get('/api/v1/twin/screens/warehouse/').data['version']['id'],pk)
        self.assertEqual(self.client.get('/api/v1/twin/screens/warehouse/runtime/').data['version']['id'],pk)
        rendered=self.client.get(f'/api/v1/twin/versions/{pk}/render/');self.assertEqual(rendered.status_code,200);rendered.close()
        TwinAssetVersion.objects.filter(pk=pk).update(import_confirmed=False)
        self.assertEqual(self.client.get('/api/v1/twin/screens/warehouse/options/').data['items'],[])
        self.assertEqual(self.client.post('/api/v1/twin/screens/warehouse/',{'version_id':pk},format='json').status_code,404)
