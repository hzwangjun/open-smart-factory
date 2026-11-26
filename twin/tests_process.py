"""`document['process']`（组态图）的存储校验与"不进 GLB"的守卫。

两个主题，对应两条**必须成立**的不变量：

1. **存得进去**：白名单漏了 `process`，前端第一次保存就 400，而报错是
   "画布工程格式无效" —— 那句话指不出是哪个键，等于把排查成本全推给前端。
   所以这里既测"能存"，也测"每个非法输入都被**指得出原因**地拒绝"。
2. **绝不进 GLB**：组态图是 2D 示意（像素坐标、无米制尺度）。
   它一旦被当成几何参与构建，一张 200 像素宽的方框会变成 3D 场景里 200 米宽的板子。
   守它的方式不是靠注释，而是**比三角面数**：带 process 与不带 process
   生成的 GLB 面数必须完全相等（见 `ProcessGlbTests`）。
"""

import copy
import json
import tempfile
from pathlib import Path

import trimesh
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import TwinModelAsset, TwinSceneDraft
from .process import MAX_EDGES, MAX_NODES
from .scene_editor_geometry import TEMPLATES
from .scene_editor_views import build_glb
from .tests_base import TwinWorldMixin


def sample_process(diagram_id="RT-BAG-01"):
    """一份**与生成接口同形**的 process（前端存进去的就是这个样子）。"""
    return {
        "layers": [],
        "elements": {
            "nodes": [
                {"id": "s11", "type": "step", "label": "制布", "x": 0, "y": 0,
                 "w": 200, "h": 64, "src": "from_route", "diagram_id": diagram_id,
                 "binding": {"kind": "step", "id": 11}, "workshop": "fabric",
                 "seq": 1, "qc_required": False, "incomplete": False},
                {"id": "pool:fabric", "type": "machine_pool",
                 "label": "制布车间 2 台可用", "x": 0, "y": 96, "w": 200, "h": 48,
                 "src": "derived", "diagram_id": diagram_id, "machine_count": 2,
                 "workshop": "fabric", "machines": ["QA-F1", "QA-F2"]},
                {"id": "s12", "type": "step", "label": "制袋", "x": 258, "y": 140,
                 "w": 200, "h": 64, "src": "from_route", "diagram_id": diagram_id,
                 "binding": {"kind": "step", "id": 12}, "workshop": "bag",
                 "seq": 2, "qc_required": True, "incomplete": True},
            ],
            "edges": [
                {"id": "e-s11-s12", "type": "material", "source": "s11",
                 "target": "s12", "src": "from_route", "diagram_id": diagram_id},
            ],
        },
    }


class ProcessValidationTests(TwinWorldMixin, TestCase):
    """存取路径（HTTP PUT/GET）与逐条拒绝理由。"""

    def setUp(self):
        self.world = self.make_world()
        self.user = get_user_model().objects.create_superuser(
            'process-admin', password='test')
        self.client = APIClient()
        self.client.force_login(self.user)
        self.document = {'schema': 1, 'name': '组态图场景',
                         'nodes': [self.node('rack')]}

    def node(self, kind, ident='a' * 32):
        spec = TEMPLATES[kind]
        return {'id': ident, 'name': spec['name'], 'kind': kind,
                'position': [2, 0, 3], 'rotation': 30, 'color': spec['color'],
                'params': {k: v[0] for k, v in spec['params'].items()},
                'binding': None}

    def create(self, document):
        response = self.client.post('/api/v1/twin/editor/drafts/',
                                    {'document': document}, format='json')
        return response

    def put(self, asset_id, revision, document):
        return self.client.put(f'/api/v1/twin/assets/{asset_id}/editor/',
                               {'revision': revision, 'document': document},
                               format='json')

    def assert_rejected(self, document, expected):
        """400，且错误信息能指到 `process` 上（不是笼统的"文档结构不合法"）。

        本项目的全局异常处理器（`common/api.py::exception_handler`）会把
        `{"process": ["..."]}` 压成一句 `message`，形如
        `"process: 组态图节点包含未知字段 ['left']"` ——
        前置的 `process:` 就是"错在哪个键"的定位依据，前端可以照它高亮那块 UI。
        """
        response = self.create(document)
        self.assertEqual(response.status_code, 400, response.content[:400])
        body = response.json()
        self.assertTrue(body['message'].startswith('process:'),
                        f'错误信息应指向 process，实际是 {body!r}')
        self.assertIn(expected, body['message'])

    # ---------- 存得进去 ----------
    def test_document_with_process_saves_and_reloads(self):
        self.document['process'] = sample_process()
        response = self.create(self.document)
        self.assertEqual(response.status_code, 201, response.content[:400])
        # 空 layers 被补成默认层：元素必须有地方挂，否则按图层过滤会全被滤掉
        self.assertEqual(response.data['document']['process']['layers'],
                         [{"id": "default", "name": "默认", "visible": True,
                           "locked": False, "audience": True, "opacity": 1}])
        self.assertEqual(len(response.data['document']['process']
                             ['elements']['nodes']), 3)

        # PUT 再存一次（前端"改完位置点保存"的路径）
        updated = copy.deepcopy(self.document)
        updated['process']['elements']['nodes'][0]['x'] = 516
        response = self.put(response.data['asset_id'], response.data['revision'],
                            updated)
        self.assertEqual(response.status_code, 200, response.content[:400])
        reloaded = self.client.get(
            f"/api/v1/twin/assets/{response.data['asset_id']}/editor/").data
        self.assertEqual(
            reloaded['document']['process']['elements']['nodes'][0]['x'], 516)

    def test_document_without_process_is_untouched(self):
        """老文档没有 process → 不补空键（"有没有画过组态图"要能区分）。"""
        response = self.create(self.document)
        self.assertEqual(response.status_code, 201, response.content[:400])
        self.assertNotIn('process', response.data['document'])
        self.assertFalse(TwinSceneDraft.objects.filter(
            document__has_key='process').exists())

    def test_unknown_key_inside_process_is_named(self):
        process = sample_process()
        process['elements']['nodes'][0]['left'] = 40     # 前端字段改名
        self.document['process'] = process
        self.assert_rejected(self.document, 'left')

    def test_unknown_top_level_key_inside_process_is_named(self):
        process = sample_process()
        process['viewport'] = {'zoom': 2}
        self.document['process'] = process
        self.assert_rejected(self.document, 'viewport')

    def test_missing_diagram_id_is_reported_with_actionable_message(self):
        process = sample_process()
        del process['elements']['nodes'][0]['diagram_id']
        self.document['process'] = process
        self.assert_rejected(self.document, '组态元素缺少 diagram_id（应为路线编码）')

        edge_process = sample_process()
        del edge_process['elements']['edges'][0]['diagram_id']
        self.document['process'] = edge_process
        self.assert_rejected(self.document, '组态元素缺少 diagram_id（应为路线编码）')

    def test_layer_id_must_exist(self):
        process = sample_process()
        process['elements']['nodes'][0]['layer_id'] = 'no-such-layer'
        self.document['process'] = process
        self.assert_rejected(self.document, 'no-such-layer')

        # 图层存在 → 通过
        process['layers'] = [{"id": "no-such-layer", "name": "生产区"}]
        self.document['process'] = process
        self.assertEqual(self.create(self.document).status_code, 201)

    def test_node_and_edge_limits_are_independent_from_canvas_quota(self):
        """组态图的 200/400 与画布的 256 是**两份独立配额**。

        怎么证明"独立"而不是只看数字：把组态图顶到自己的上限（200 节点 /
        400 边）时文档必须能存下；而它再超一点就 400，报的是**它自己的**上限
        （200 / 400），不是画布那句"一个画布最多 256 个元素"。
        如果两份配额被接成同一个计数器，第一种情况就会因为 200+1 > 256 而失败。
        """
        document = {'schema': 1, 'name': '双配额',
                    'nodes': [self.node('rack')]}
        process = {'layers': [], 'elements': {
            'nodes': [{"id": f"s{i}", "type": "step", "x": i * 10, "y": 0,
                       "diagram_id": "RT-1"} for i in range(1, MAX_NODES + 1)],
            'edges': [{"id": f"e{i}", "type": "material", "source": "s1",
                       "target": "s2", "diagram_id": "RT-1"}
                      for i in range(1, MAX_EDGES + 1)]}}
        document['process'] = process
        response = self.create(document)
        self.assertEqual(response.status_code, 201, response.content[:400])
        self.assertEqual(
            len(response.data['document']['process']['elements']['edges']),
            MAX_EDGES)

        too_many_nodes = copy.deepcopy(process)
        too_many_nodes['elements']['nodes'].append(
            {"id": "s-extra", "type": "step", "diagram_id": "RT-1"})
        document['process'] = too_many_nodes
        self.assert_rejected(document, f"节点数 {MAX_NODES + 1} 超过上限 {MAX_NODES}")

        too_many_edges = copy.deepcopy(process)
        too_many_edges['elements']['edges'].append(
            {"id": "e-extra", "type": "material", "source": "s1",
             "target": "s2", "diagram_id": "RT-1"})
        document['process'] = too_many_edges
        self.assert_rejected(document, f"连线数 {MAX_EDGES + 1} 超过上限 {MAX_EDGES}")

    def test_edge_limit(self):
        process = {'layers': [], 'elements': {
            'nodes': [{"id": "s1", "type": "step", "diagram_id": "RT-1"}],
            'edges': [{"id": f"e{i}", "type": "material", "source": "s1",
                       "target": "s1", "diagram_id": "RT-1"}
                      for i in range(MAX_EDGES + 1)]}}
        self.document['process'] = process
        self.assert_rejected(self.document, str(MAX_EDGES))

    def test_bad_coordinates_and_workshop_are_rejected(self):
        for mutate, expected in (
                (lambda n: n.update(w=0), 'w'),
                (lambda n: n.update(workshop='nope'), 'nope'),
                (lambda n: n.update(id=''), 'id'),
                (lambda n: n.update(binding={'kind': 'device', 'id': 1}), 'binding.kind'),
        ):
            with self.subTest(expected=expected):
                process = sample_process()
                mutate(process['elements']['nodes'][0])
                self.document['process'] = process
                self.assert_rejected(self.document, expected)

    def test_non_finite_coordinate_is_rejected(self):
        """`inf` / `NaN` 直接进校验函数（走 HTTP 会被 DRF 的 JSON 编码器先挡掉）。"""
        from rest_framework.exceptions import ValidationError

        from .process import validate_process

        process = sample_process()
        process['elements']['nodes'][0]['x'] = float('inf')
        with self.assertRaises(ValidationError) as caught:
            validate_process(process)
        self.assertIn('x', json.dumps(caught.exception.detail, ensure_ascii=False))


class ProcessGlbTests(TwinWorldMixin, TestCase):
    """组态图**绝不进 GLB** —— 用三角面数直接量，不靠注释。"""

    def setUp(self):
        self.world = self.make_world()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        settings_override = override_settings(MEDIA_ROOT=self.folder.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        spec = TEMPLATES['rack']
        self.document = {'schema': 1, 'name': 'GLB 守卫', 'nodes': [{
            'id': 'a' * 32, 'name': spec['name'], 'kind': 'rack',
            'position': [0, 0, 0], 'rotation': 0, 'color': spec['color'],
            'params': {k: v[0] for k, v in spec['params'].items()},
            'binding': None}]}

    def build(self, name, document):
        path = Path(self.folder.name) / name
        return build_glb(document, path), path

    def test_triangle_count_is_identical_with_and_without_process(self):
        plain_faces, plain_path = self.build('plain.glb', self.document)
        with_process = copy.deepcopy(self.document)
        with_process['process'] = sample_process()
        faces, path = self.build('with-process.glb', with_process)

        self.assertEqual(faces, plain_faces,
                         '带上组态图后三角面数变了 —— process 泄进了几何')
        plain_scene = trimesh.load_scene(plain_path, process=False)
        scene = trimesh.load_scene(path, process=False)
        self.assertEqual(len(scene.geometry), len(plain_scene.geometry))
        self.assertEqual(len(scene.graph.nodes), len(plain_scene.graph.nodes))

        # 组态节点的 id 不能出现在 GLB 的任何帧/几何里
        body = path.read_bytes()
        for marker in (b'pool:fabric', b'e-s11-s12', b'RT-BAG-01'):
            self.assertNotIn(marker, body,
                             f'GLB 里出现了组态图内容 {marker!r}')
