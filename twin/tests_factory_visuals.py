"""Keep parametric visuals aligned with 2D footprints and the renderer budget."""
from pathlib import Path
from tempfile import TemporaryDirectory

import trimesh
from django.test import SimpleTestCase

from .scene_editor_geometry import TEMPLATES, parts, recipe
from .scene_editor_views import build_glb


def model(kind, role=None, **overrides):
    params = {key: spec[0] for key, spec in TEMPLATES[kind]['params'].items()}
    return {'kind': kind, 'params': {**params, **overrides}, 'id': 'a'*32,
            'position': [0, 0, 0], 'rotation': 0, 'name': kind, 'color': '#854c65',
            'navigation': {'role': role}}


class FactoryVisualTests(SimpleTestCase):
    def test_exported_model_keeps_plan_extents_and_distinct_parts(self):
        # x, z, centre x, centre z in metres, shared with scene_gis_shared.FOOTPRINTS.
        footprints = {
            'building': (12.2, 8.2, 0, 0), 'device': (2, 1.65, 0, .075),
            'cnc': (3, 1.62, 0, .06), 'pallet': (1.2, 1, 0, 0),
            'stacker': (2, 2.1, 0, .3), 'forklift': (3.05, 1.5, -.4625, 0),
            'rack': (9.78, 1.38, 0, 0), 'conveyor': (6, 1.06, 0, 0),
            'asrs': (81.67, 9.37, 0, 0), 'asrs_gate': (2, .3, 0, 0),
        }
        with TemporaryDirectory() as folder:
            for kind, footprint in footprints.items():
                with self.subTest(kind=kind):
                    item = model(kind)
                    doc = {'nodes': [item]}
                    geometry = parts(item)
                    self.assertEqual(len({p['id'] for p in geometry}), len(geometry))
                    self.assertIn(item['color'], {p['color'] for p in geometry})
                    path = Path(folder) / (kind + '.glb')
                    self.assertEqual(build_glb(doc, path), recipe(doc)['triangles'])
                    scene = trimesh.load_scene(path, process=False)
                    self.assertEqual(len(scene.graph.nodes_geometry), len(geometry))
                    x, _, z = scene.extents
                    cx, _, cz = scene.bounds.mean(axis=0)
                    for measured, expected in zip((x, z, cx, cz), footprint):
                        self.assertAlmostEqual(measured, expected, places=4)

    def test_entry_is_open_and_workshop_has_pedestrian_path(self):
        gate = parts(model('asrs_gate'))
        # The default conveyor is 1.06 m wide incl. the guides.
        for item in gate:
            x, y, _ = item['position']
            w, h, _ = item['size']
            if y-h/2 < 1.8:
                self.assertGreater(abs(x)-w/2, .53)
        walk = parts(model('floor', 'workshop', width=24, depth=13))
        self.assertIn('walkway', {p['id'] for p in walk})
        self.assertNotIn('walkway', {p['id'] for p in parts(model('floor', 'floor'))})

    def test_large_factory_and_four_way_warehouse_fit_together(self):
        # 12 buildings, 48 workshops, 144 local racks and all twelve ASRS ports.
        nodes = [model('floor', 'site', width=200, depth=200)]
        nodes += [model('building', width=56, depth=48, height=10)]*12
        nodes += [model('floor', 'floor')]*12
        nodes += [model('floor', 'workshop', width=24, depth=20)]*48
        nodes += [model('rack', bays=2, layers=4)]*144
        nodes += [model('asrs'), model('forklift')]
        nodes += [model('asrs_gate'), model('conveyor', length=20)]*12
        self.assertLessEqual(len(nodes), 256)
        preview = recipe({'nodes': [dict(node, id=f'{i:032x}') for i, node in enumerate(nodes)]})
        self.assertLessEqual(sum(len(n['parts']) + 1 for n in preview['nodes']), 7500)
        self.assertLessEqual(preview['triangles'], 450000)
