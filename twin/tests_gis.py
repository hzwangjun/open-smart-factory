import copy
import io
import json
from pathlib import Path

import numpy as np
from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from .tests_base import TwinWorldMixin
from . import tests_scene_editor as editor_tests
from .models import TwinMapImage,TwinSceneDraft,TwinAssetVersion


class GisTests(TwinWorldMixin,TestCase):
    setUp=editor_tests.SceneEditorTests.setUp
    node=editor_tests.SceneEditorTests.node
    create=editor_tests.SceneEditorTests.create
    compile=editor_tests.SceneEditorTests.compile

    def upload(self,draft):
        output=io.BytesIO();Image.new('RGB',(800,400),'#aaccdd').save(output,format='PNG')
        response=self.client.post('/api/v1/twin/editor/map-images/',{'asset_id':draft['asset_id'],'file':SimpleUploadedFile('plan.png',output.getvalue(),content_type='image/png')},format='multipart')
        self.assertEqual(response.status_code,201,response.data);return response.data

    def gis_document(self,draft,resource):
        document=copy.deepcopy(self.document);layer='1'*32
        document['gis']={'crs':'LOCAL_METERS','layers':[{'id':layer,'name':'生产区域','visible':True,'locked':False,'opacity':.6}],
                         'basemaps':[{'id':'2'*32,'image_id':resource['id'],'layer_id':layer,'parent_id':None,'transform':[.05,0,0,.05,100,200],'elevation':0}]}
        document['nodes'][0]['layer_id']=layer
        vector=self.node('map_feature','3'*32);vector.update(position=[110,.1,205],rotation=0,layer_id=layer,geometry={'type':'Polygon','coordinates':[[[0,0],[4,0],[4,3],[0,3],[0,0]]]},binding={'kind':'machine','id':self.world.machine_a.pk})
        document['nodes'].append(vector)
        return document

    def test_upload_validates_bytes_size_and_scope(self):
        draft=self.create();resource=self.upload(draft);self.assertEqual(resource['width'],800)
        file=self.client.get(resource['url']);self.assertEqual(file.status_code,200);self.assertEqual(file['Content-Type'],'image/png');file.close()
        invalid=self.client.post('/api/v1/twin/editor/map-images/',{'asset_id':draft['asset_id'],'file':SimpleUploadedFile('x.png',b'<svg/>')},format='multipart');self.assertEqual(invalid.status_code,400)
        from django.contrib.auth import get_user_model
        other=get_user_model().objects.create_user('gis-other',password='test')
        self.client.force_login(other)
        self.assertEqual(self.client.get(resource['url']).status_code,404)

    def test_calibration_similarity_affine_and_degenerate_points(self):
        response=self.client.post('/api/v1/twin/editor/calibrate/',{'method':'distance','points':[{'pixel':[0,0],'world':[10,20]},{'pixel':[100,0],'world':[20,20]}]},format='json')
        self.assertEqual(response.status_code,200,response.data);np.testing.assert_allclose(response.data['transform'],[.1,0,0,.1,10,20])
        points=[{'pixel':[0,0],'world':[5,10]},{'pixel':[100,0],'world':[25,20]},{'pixel':[0,100],'world':[15,40]},{'pixel':[100,100],'world':[35,50]}]
        response=self.client.post('/api/v1/twin/editor/calibrate/',{'method':'affine','points':points},format='json');self.assertEqual(response.status_code,200);self.assertLess(response.data['calibration']['residual_m'],1e-8)
        points[-1]=points[0];points[2]=points[0]
        self.assertEqual(self.client.post('/api/v1/twin/editor/calibrate/',{'method':'affine','points':points},format='json').status_code,400)

    def test_gis_snapshot_preserves_coordinates_textures_layers_and_binding(self):
        from .import_service import process_job
        draft=self.create();image=self.upload(draft);self.document=self.gis_document(draft,image)
        response=self.client.put(f"/api/v1/twin/assets/{draft['asset_id']}/editor/",{'revision':draft['revision'],'document':self.document},format='json');self.assertEqual(response.status_code,200,response.data);draft=response.data
        result=self.compile(draft);self.assertTrue(process_job(result['job']['id']))
        version=TwinAssetVersion.objects.get(pk=result['version']['id']);job=version.jobs.get(status='succeeded')
        self.assertEqual(job.params['report']['origin_shift_mm'],[0,0,0])
        self.assertEqual(version.map_images.count(),1)
        preview=self.client.get(f'/api/v1/twin/versions/{version.pk}/editor-snapshot/')
        self.assertEqual(preview.status_code,200)
        self.assertEqual(len(preview.data['version']['map_images']),1)
        self.assertIsNotNone(preview.data['version']['scene_document'])
        self.assertEqual(self.client.get(f'/api/v1/twin/versions/{version.pk}/scene/').status_code,404)
        self.assertEqual(self.client.post(f'/api/v1/twin/versions/{version.pk}/confirm-import/',{},format='json').status_code,200)
        self.assertEqual(self.client.post(f'/api/v1/twin/versions/{version.pk}/publish/',{},format='json').status_code,200)
        for target in ['warehouse','twin']:
            self.client.post(f'/api/v1/twin/screens/{target}/',{'version_id':version.pk},format='json')
            snapshot=self.client.get(f'/api/v1/twin/screens/{target}/').data['version'];self.assertEqual(snapshot['scene_document']['gis']['basemaps'][0]['transform'],[.05,0,0,.05,100,200]);self.assertNotIn('binding',snapshot['scene_document']['nodes'][1]);self.assertEqual(len(snapshot['map_images']),1)
            states=self.client.get(f'/api/v1/twin/screens/{target}/runtime/').data['components'];self.assertTrue(any(c['business'] and c['business']['id']==self.world.machine_a.pk for c in states))
        # Editing draft layers and calibration does not change the published snapshot.
        self.document['gis']['layers'][0]['visible']=False
        response=self.client.put(f"/api/v1/twin/assets/{draft['asset_id']}/editor/",{'revision':draft['revision'],'document':self.document},format='json');self.assertEqual(response.status_code,200)
        self.assertTrue(self.client.get('/api/v1/twin/screens/twin/').data['version']['scene_document']['gis']['layers'][0]['visible'])

    def test_invalid_geometry_layer_and_image_transforms_are_rejected(self):
        draft=self.create();image=self.upload(draft);document=self.gis_document(draft,image)
        for invalid in ['self-intersection','missing-layer','singular','missing-image']:
            data=copy.deepcopy(document)
            if invalid=='self-intersection':data['nodes'][1]['geometry']['coordinates']=[[[0,0],[4,4],[0,4],[4,0],[0,0]]]
            if invalid=='missing-layer':data['nodes'][1]['layer_id']='f'*32
            if invalid=='singular':data['gis']['basemaps'][0]['transform']=[0,0,0,0,0,0]
            if invalid=='missing-image':data['gis']['basemaps'][0]['image_id']=99999
            response=self.client.put(f"/api/v1/twin/assets/{draft['asset_id']}/editor/",{'revision':draft['revision'],'document':data},format='json');self.assertEqual(response.status_code,400,response.data)
