import json
import tempfile
from pathlib import Path
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from .conversion import convert
from .import_service import upload_model, process_job, publish_version
from .models import TwinModelAsset
from django.core.files import File


def assembly_fixture(path):
    from OCP.TDocStd import TDocStd_Document
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.XCAFDoc import XCAFDoc_DocumentTool
    from OCP.TDataStd import TDataStd_Name
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.TopLoc import TopLoc_Location
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.STEPControl import STEPControl_AsIs
    document = TDocStd_Document(TCollection_ExtendedString('BinXCAF'))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    root, floor = tool.NewShape(), tool.NewShape()
    TDataStd_Name.Set_s(root, TCollection_ExtendedString('Warehouse'))
    TDataStd_Name.Set_s(floor, TCollection_ExtendedString('Floor_1'))
    part = tool.AddShape(BRepPrimAPI_MakeBox(100,200,300).Shape(),False)
    TDataStd_Name.Set_s(part, TCollection_ExtendedString('Rack'))
    XCAFDoc_DocumentTool.LayerTool_s(document.Main()).SetLayer(part,TCollection_ExtendedString('Equipment'))
    for x in (0,500):
        transform=gp_Trsf(); transform.SetTranslation(gp_Vec(x,0,0))
        tool.AddComponent(floor,part,TopLoc_Location(transform))
    tool.AddComponent(root,floor,TopLoc_Location())
    tool.UpdateAssemblies()
    writer=STEPCAFControl_Writer();writer.SetNameMode(True)
    writer.Transfer(document,STEPControl_AsIs);writer.Write(str(path))


class SceneRuntimeTests(TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory();self.addCleanup(self.folder.cleanup)
        override=override_settings(MEDIA_ROOT=self.folder.name);override.enable();self.addCleanup(override.disable)
        self.user=get_user_model().objects.create_superuser('scene-admin',password='test')
        self.client=APIClient();self.client.force_login(self.user)

    def test_step_assembly_preserves_names_hierarchy_and_instance_placements(self):
        source=Path(self.folder.name)/'warehouse.step';assembly_fixture(source)
        asset=TwinModelAsset.objects.create(code='SCENE',name='整体仓库',asset_type='building')
        with source.open('rb') as stream:
            version,job=upload_model(asset,File(stream,name=source.name),'v1',self.user,{})
        self.assertTrue(process_job(job.id))
        version.refresh_from_db();job.refresh_from_db()
        names=list(version.components.values_list('name',flat=True))
        self.assertIn('Warehouse',names);self.assertIn('Floor_1',names)
        self.assertEqual(names.count('Rack'),2)
        self.assertTrue(all('Equipment' in c['layers'] for c in job.params['report']['components'] if c['name']=='Rack'))
        self.assertEqual(version.components.filter(parent__isnull=False).count(),3)
        self.assertEqual((version.bbox_x,version.bbox_y,version.bbox_z),(600,200,300))
        self.assertEqual(self.client.post('/api/v1/twin/screens/warehouse/',{'version_id':version.id}).status_code,404)
        publish_version(version,self.user)
        response=self.client.post('/api/v1/twin/screens/warehouse/',{'version_id':version.id})
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(response.data['version']['id'],version.id)
        self.assertEqual(len(response.data['version']['components']),4)
        self.client.delete('/api/v1/twin/screens/warehouse/')
        self.assertIsNone(self.client.get('/api/v1/twin/screens/warehouse/').data['version'])

    def test_glb_groups_and_duplicate_component_names_are_retained(self):
        import trimesh
        scene=trimesh.Scene()
        scene.graph.update(frame_to='Floor_1',frame_from='world')
        scene.graph.update(frame_to='Floor_2',frame_from='world')
        scene.add_geometry(trimesh.creation.box(),node_name='Rack_A',parent_node_name='Floor_1')
        scene.add_geometry(trimesh.creation.box(),node_name='Rack_B',parent_node_name='Floor_2')
        source=Path(self.folder.name)/'scene.glb';source.write_bytes(scene.export(file_type='glb'))
        report=convert(source,source.with_name('out.glb'))
        by_name={row['name']:row for row in report['components']}
        self.assertEqual(by_name['Rack_A']['parent_index'],by_name['Floor_1']['node_index'])
        self.assertEqual(by_name['Rack_B']['parent_index'],by_name['Floor_2']['node_index'])

    def test_screen_write_requires_admin_and_read_is_scoped(self):
        user=get_user_model().objects.create_user('scene-reader',password='test')
        self.client.force_login(user)
        self.assertEqual(self.client.post('/api/v1/twin/screens/warehouse/',{}).status_code,403)
        self.assertEqual(self.client.delete('/api/v1/twin/screens/warehouse/').status_code,403)
        self.assertIsNone(self.client.get('/api/v1/twin/screens/warehouse/').data['version'])

    def test_whole_scene_accepts_more_faces_without_relaxing_device_budget(self):
        import trimesh
        from django.core.files.uploadedfile import SimpleUploadedFile
        asset=TwinModelAsset.objects.create(code='DENSE-SCENE',name='大场景')
        raw=trimesh.creation.icosphere(subdivisions=6).export(file_type='stl')
        path=f'/api/v1/twin/assets/{asset.id}/versions/'
        rejected=self.client.post(path,{'file':SimpleUploadedFile('dense.stl',raw),'version_no':'v1','target_triangles':200000},format='multipart')
        self.assertEqual(rejected.status_code,400)
        accepted=self.client.post(path,{'file':SimpleUploadedFile('dense.stl',raw),'version_no':'v1','target_triangles':200000,'model_scope':'scene'},format='multipart')
        self.assertEqual(accepted.status_code,201,accepted.data)
        self.assertTrue(process_job(accepted.data['job']['id']))
        self.assertEqual(asset.versions.get().triangle_count,81920)
