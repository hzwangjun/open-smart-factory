from copy import deepcopy
from django.test import TestCase
from rest_framework.exceptions import ValidationError
from twin.scene_editor_geometry import TEMPLATES
from twin.scene_editor_views import validate_document
from wms.models import AsrsRackConfig


class AsrsSlotDraftTests(TestCase):
    def test_draft_preserves_valid_gaps_and_rejects_invalid(self):
        rack = AsrsRackConfig.objects.get(library='stacker_a')
        node = {'id': 'e'*32, 'kind': 'asrs', 'name': '立库', 'position': [0,0,0],
                'rotation': 0, 'scale': [1,1,1], 'params': {key: value[0] for key, value in TEMPLATES['asrs']['params'].items()},
                'color': '#ffffff', 'binding': None, 'asrs_rack_id': rack.pk,
                'asrs_revision': rack.revision, 'excluded_slots': [[1,1,1,1]]}
        doc = {'schema': 1, 'name': 'test', 'nodes': [node]}
        self.assertEqual(validate_document(doc)['nodes'][0]['excluded_slots'], [[1,1,1,1]])
        node['excluded_slots'] = [[rack.rows+1,1,1,1]]
        with self.assertRaises(ValidationError):
            validate_document(doc)
