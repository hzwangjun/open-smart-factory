from django.test import TestCase
from wms.models import AsrsRackConfig
from .asrs_component import rack_snapshot


class RackSnapshotTests(TestCase):
    def test_snapshot_rejects_unapplied_gaps_and_copies_legacy_state(self):
        from django.test import override_settings
        from wms.models import AsrsRackSlotLayout
        from .asrs_component import snapshot_for_node
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        AsrsRackSlotLayout.objects.create(rack=rack, excluded_slots=[[1,1,1,1]])
        with override_settings(ASRS_SLOT_LAYOUT_ENABLED=True):
            legacy = {}
            snapshot = snapshot_for_node(rack, legacy)
            self.assertEqual(snapshot['excluded_slots'], [[1,1,1,1]])
            self.assertEqual(legacy['excluded_slots'], [[1,1,1,1]])
            with self.assertRaises(ValueError):
                snapshot_for_node(rack, {'excluded_slots': []})
    def test_snapshot_preserves_revision_and_geometry_after_config_changes(self):
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        old = rack_snapshot(rack)
        original = old['cols']
        rack.cols += 1
        rack.revision += 1
        rack.save()
        new = rack_snapshot(rack)
        self.assertEqual(old['cols'], original)
        self.assertEqual(new['cols'], original + 1)
        self.assertEqual(new['revision'], old['revision'] + 1)
        self.assertEqual(old['library'], 'stacker_a')
        self.assertNotIn('inventory', old)

    def test_large_rack_is_one_canvas_object_with_bounded_geometry(self):
        from .scene_editor_geometry import TEMPLATES, recipe
        from .scene_editor_views import validate_document
        spec=TEMPLATES['asrs']
        node={'id':'a'*32,'name':'立库','kind':'asrs','position':[0,0,0],'rotation':0,'color':spec['color'],'params':{k:v[0] for k,v in spec['params'].items()},'binding':None}
        document=validate_document({'schema':1,'name':'立库','nodes':[node]})
        geometry=recipe(document)
        self.assertEqual(len(geometry['nodes']),1)
        self.assertEqual(geometry['nodes'][0]['params']['cols'],68)
        self.assertLess(len(geometry['nodes'][0]['parts']),1000)

    def test_beam_style_changes_geometry_and_invalid_style_is_rejected(self):
        from rest_framework.exceptions import ValidationError
        from .scene_editor_geometry import TEMPLATES, recipe
        from .scene_editor_views import validate_document
        spec=TEMPLATES['asrs']
        node={'id':'b'*32,'name':'立库','kind':'asrs','position':[0,0,0],'rotation':0,'color':spec['color'],'params':{k:v[0] for k,v in spec['params'].items()},'binding':None,'asrs_style':{'beam_color':'#123456','beam_thickness':0.2}}
        doc=validate_document({'schema':1,'name':'立库','nodes':[node]})
        beam=next(p for p in recipe(doc)['nodes'][0]['parts'] if p['id'].startswith('beam_'))
        self.assertEqual(beam['color'],'#123456')
        self.assertEqual(beam['size'][1],0.2)
        node['asrs_style']['beam_thickness']=999
        with self.assertRaises(ValidationError):validate_document({'schema':1,'name':'立库','nodes':[node]})
