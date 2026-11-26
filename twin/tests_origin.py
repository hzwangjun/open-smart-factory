"""原点归一（基座中心）的测试 —— 2026-10-28，`CONVERTER_VERSION` 1 → 2。

守的是这一件事：**导出后的 GLB，原点必须落在包围盒的底面中心**。
也就是归一后满足三条：`min.y == 0`、`(min.x+max.x)/2 == 0`、`(min.z+max.z)/2 == 0`。

为什么单独一个文件：这个改动最坏的结果不是"转换失败"（那会被立刻发现），
而是"**转换成功、模型看着也在、但摆位系统性地偏**"——设备半埋进地面、
或者整体偏半个身位，用户只会觉得"这系统摆位不准"，没人会想到是原点。
所以每一条防御都要有自己的断言，不能只测 happy path。

⚠ 这里**不**起子进程跑整条流水线（那要跑几十秒到几分钟）。归一逻辑抽成了
  `conversion.normalize_origin(scene)`，模块级、纯函数式（返回平移量），
  测试直接调它；只有"report 字段"和"节点层级不变"这两类必须走 `convert()`
  的，才用一次很小的 GLB 真跑一遍。
"""

import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from twin import conversion


def _box(extents, at=(0, 0, 0), name='box', metadata=None):
    """造一个轴对齐立方体，并把它整体挪到 `at`（米）。"""
    import trimesh
    mesh = trimesh.creation.box(extents=extents)
    return mesh, trimesh.transformations.translation_matrix(at), name, metadata


def _scene(*boxes):
    """把若干 (mesh, matrix, name, metadata) 组装成 Scene（每个 box 一个独立节点）。"""
    import trimesh
    scene = trimesh.Scene()
    for mesh, matrix, name, metadata in boxes:
        scene.add_geometry(mesh, node_name=name, geom_name=name,
                           parent_node_name=scene.graph.base_frame, transform=matrix,
                           metadata=metadata)
    return scene


def _factory():
    """带 metadata 的三层夹具：一个**纯分组节点**（无几何）+ 两个实体节点。

    分组节点是关键：CAD/STEP 导入时"楼栋→楼层→设备"的中间层就是这种节点，
    它没有几何、只有名字和图层。归一如果把它弄丢或改名，界面上的层级树就废了。
    """
    import numpy as np
    import trimesh
    scene = trimesh.Scene()
    scene.graph.update(frame_to='组-仓库', frame_from=scene.graph.base_frame,
                       matrix=np.eye(4), metadata={'cad_name': '仓库', 'cad_layers': ['Building']})
    scene.add_geometry(trimesh.creation.box(extents=(2, 4, 6)), node_name='base',
                       geom_name='base', parent_node_name=scene.graph.base_frame,
                       transform=trimesh.transformations.translation_matrix((5, 3, -2)),
                       metadata={'cad_name': '主设备', 'cad_layers': ['Equipment']})
    scene.add_geometry(trimesh.creation.box(extents=(1, 1, 1)), node_name='arm',
                       geom_name='arm', parent_node_name='组-仓库',
                       transform=trimesh.transformations.translation_matrix((4, 1, -3)),
                       metadata={'cad_name': '机械臂', 'cad_layers': ['Equipment', 'L1']})
    return scene


def _write_glb(scene, folder, filename='in.glb'):
    """把 Scene 导成 GLB 落盘，给 convert() 当输入用。"""
    path = Path(folder) / filename
    path.write_bytes(scene.export(file_type='glb'))
    return path


class NormalizeOriginUnitTests(SimpleTestCase):
    """直接测 normalize_origin()：快，而且失败点一眼能定位。"""

    def test_offset_box_is_rebased_on_bottom_center(self):
        """① 一个偏在 (5, 3, -2) 的立方体 → 归一后底面贴地、XZ 居中。

        这是本改动的核心断言。容差 1e-6 是因为坐标是 float64 算出来的，
        平移会引入舍入误差，但 1e-6 米 = 1 微米，对毫米级的制造业场景足够。
        """
        scene = _scene(_box((2, 4, 6), at=(5, 3, -2)))
        shift, note = conversion.normalize_origin(scene)
        self.assertTrue(note, '报告里必须带一句人话说明做了什么')
        bounds = scene.bounds
        self.assertAlmostEqual(float(bounds[0][1]), 0.0, delta=1e-6,
                              msg='底面必须落在地面 y=0 上（否则设备埋进地里）')
        self.assertAlmostEqual(float(bounds[0][0] + bounds[1][0]) / 2, 0.0, delta=1e-6,
                              msg='X 方向必须居中（否则按库位摆放会偏半个身位）')
        self.assertAlmostEqual(float(bounds[0][2] + bounds[1][2]) / 2, 0.0, delta=1e-6,
                              msg='Z 方向必须居中')
        # 平移不能改变尺寸：归一前后三个方向的长度必须一模一样。
        size = bounds[1] - bounds[0]
        self.assertAlmostEqual(float(size[0]), 2.0, delta=1e-6)
        self.assertAlmostEqual(float(size[1]), 4.0, delta=1e-6)
        self.assertAlmostEqual(float(size[2]), 6.0, delta=1e-6)

    def test_empty_scene_is_skipped_without_error(self):
        """③ 空场景 / 退化包围盒：跳过平移、不报错，并把原因写在 note 里。

        为什么要专门守这条：空模型是**既有合法情况**（上游已经用
        "文件必须包含三角形网格"挡过一轮，这里只是兜底）。如果新增的归一
        在这一步抛异常，就把"能转换"变成了"转换失败"——那是拿新功能砸旧功能。
        """
        import trimesh
        empty = trimesh.Scene()
        shift, note = conversion.normalize_origin(empty)
        self.assertEqual(shift, [0.0, 0.0, 0.0], '没几何可平移，平移量必须是 0')
        self.assertIn('空场景', note)

        # 退化成一个点：三个方向尺寸之和为 0，"底面中心"和"几何中心"本来就是同一点。
        point = trimesh.Trimesh(vertices=[[1.0, 1.0, 1.0]] * 3, faces=[[0, 1, 2]], process=False)
        scene = trimesh.Scene()
        scene.add_geometry(point, node_name='p', geom_name='p')
        shift, note = conversion.normalize_origin(scene)
        self.assertEqual(shift, [0.0, 0.0, 0.0], '退化包围盒不该被平移')
        self.assertIn('退化', note)

    def test_already_centered_model_gets_zero_shift(self):
        """④ 源头就已经是底面居中的模型 → shift 约等于 0，且不报错。

        为什么不做特判（比如"小于 1mm 就不平移"）：阈值取多少是猜的，
        而乘 0 是无害的。少一个分支就少一处以后会出错的判断。
        """
        scene = _scene(_box((2, 4, 6), at=(0, 2, 0)))
        shift, note = conversion.normalize_origin(scene)
        for value in shift:
            self.assertAlmostEqual(value, 0.0, delta=1e-9)
        bounds = scene.bounds
        self.assertAlmostEqual(float(bounds[0][1]), 0.0, delta=1e-9)
        self.assertTrue(note)


class NormalizeOriginReportTests(SimpleTestCase):
    """走一次真 convert()：report 里必须带出平移量、原点、口径版本。"""

    def test_report_carries_origin_fields_and_file_is_really_moved(self):
        """② `origin_shift_mm` 与手工算出的期望值一致，并且产物文件真的被挪了。

        期望值是这样手算的（单位：米）：包围盒 [[4,1,-5],[6,5,1]]
            shift.x = -(4+6)/2 = -5
            shift.y = -1            （把底面 1 拉到 0）
            shift.z = -(-5+1)/2 = 2
        再 ×1000 取整 → [-5000, -1000, 2000] 毫米。

        只看 report 是不够的 —— report 是"我自己说挪了"，要证明"真的挪了"，
        必须把产物 GLB 重新读回来量包围盒。
        """
        with tempfile.TemporaryDirectory() as folder:
            source = _write_glb(_scene(_box((2, 4, 6), at=(5, 3, -2))), folder)
            out = Path(folder) / 'render.glb'
            report = conversion.convert(source, out, target=30000, units='mm')

            self.assertEqual(report['origin_shift_mm'], [-5000, -1000, 2000])
            # 归一成功后最小角应当就是 [-宽/2, 0, -深/2]，用来给人核对。
            self.assertEqual(report['origin_mm'], [-1000, 0, -3000])
            # 尺寸和平移无关，三个方向的毫米数必须和原来的 2×4×6 米一致。
            self.assertEqual(report['bbox_mm'], [2000, 4000, 6000])
            self.assertEqual(report['converter_version'], conversion.CONVERTER_VERSION)
            self.assertEqual(report['converter_version'], 3)
            self.assertIn('已归一', report['origin_note'])

            # 产物文件重新量一遍：这是"真的生效了"的唯一证据。
            import trimesh
            produced = trimesh.load_scene(str(out), file_type='glb', resolver={}, process=False)
            bounds = produced.bounds
            self.assertAlmostEqual(float(bounds[0][1]), 0.0, delta=1e-6,
                                   msg='产物 GLB 的 min.y 必须是 0')
            self.assertAlmostEqual(float(bounds[0][0] + bounds[1][0]) / 2, 0.0, delta=1e-6)
            self.assertAlmostEqual(float(bounds[0][2] + bounds[1][2]) / 2, 0.0, delta=1e-6)


class ComponentsUnchangedTests(SimpleTestCase):
    """⑤（回归重点）平移不许改变导出的节点层级。

    为什么这不是"洁癖"：组件绑定的锚点是 `sha1(asset_id + '/' + path)`，
    而 `path` 是由**节点名**一路拼出来的。节点层级一旦变形（多一层、少一层、
    顺序调换），锚点就全部漂移 —— 用户在组件上绑的数据会**静默全丢**：
    界面不报错，只是"绑定不见了"。

    为什么用"同一个 scene 对象"比较，而不是"同一个文件跑两次 convert()"：
        trimesh 的 glTF **读取**端有个本来就有的行为 —— 一个 glTF 节点若含多个
        primitive，它会给拆出来的子节点起一个 `名字_6位随机十六进制` 的帧名
        （`util.unique_id(length=6)`，uuid4）。也就是说**同一份文件读两次，
        节点名本来就不一样**（与本次改动无关，见汇报）。
        要证明的是"平移没改变结构"，所以必须把变量控制到只剩平移这一个：
        同一个对象 → 导出 → 平移 → 再导出 → 逐项比。
    """

    def test_component_four_fields_identical_before_and_after(self):
        scene = _factory()
        before_raw = scene.export(file_type='glb')
        before = conversion.glb_components(before_raw)

        conversion.normalize_origin(scene)

        after_raw = scene.export(file_type='glb')
        after = conversion.glb_components(after_raw)

        self.assertEqual(len(before), 3, '夹具应是 3 个组件（1 分组 + 2 实体）')
        self.assertEqual(len(before), len(after), '组件数量变了 = 节点层级变了')
        keys = ('name', 'path', 'node_index', 'mesh_index')
        for index, (a, b) in enumerate(zip(before, after)):
            self.assertEqual({k: a[k] for k in keys}, {k: b[k] for k in keys},
                             msg=f'第 {index} 个组件的 {keys} 有一项变了，锚点会漂移')

        # 再退一步看最原始的证据：glTF 的 nodes 数组长度与顺序也必须一致。
        # （组件表是从这份 nodes 数组推出来的，数组不变则组件表必然不变。）
        import json
        import struct
        def node_shape(raw):
            doc = json.loads(raw[20:20 + struct.unpack_from('<I', raw, 12)[0]])
            return [(node.get('name'), node.get('mesh'), node.get('children')) for node in doc['nodes']]
        self.assertEqual(node_shape(before_raw), node_shape(after_raw))

    def test_node_extras_cad_name_and_layers_survive(self):
        """节点 extras（CAD 名称 / 图层）必须原样保留 —— 这条是踩过坑补的。

        第一版实现用了 trimesh 自带的 `Scene.apply_translation()`，它内部
        `graph.update(..., matrix=...)` **没有把 metadata 传回去**，而
        `add_edge()` 是把 kwargs 整个覆盖写进边数据的，于是节点 extras 被冲成空：
        组件名退化成 `组-仓库` 这种内部编号、图层判空。不报错，但界面上的
        CAD 中文名和图层分类全丢。`twin/tests_scene_runtime` 的 STEP 用例当场抓到
        （`'Warehouse' in names` 失败，实际拿到 `['Warehouse__1', ...]`）。
        """
        scene = _factory()
        before = conversion.glb_components(scene.export(file_type='glb'))
        conversion.normalize_origin(scene)
        after = conversion.glb_components(scene.export(file_type='glb'))

        self.assertEqual([c['layers'] for c in before], [c['layers'] for c in after],
                         '图层（exports 到 glTF extras.cad_layers）被归一弄丢了')
        self.assertEqual([c['name'] for c in before], [c['name'] for c in after])
        self.assertIn('仓库', [c['name'] for c in after], '分组节点的 CAD 名称必须还在')
        self.assertIn(['Equipment'], [c['layers'] for c in after])


def _fake_glb(nodes, roots):
    """手工拼一个"只有 JSON 块"的 GLB 字节串（不含 buffer，仅供 glb_components 解析）。

    为什么不用 trimesh 造夹具：这里要验的正是"名字长得像 `<base>_<6位十六进制>`"
    这种形态，而 trimesh 生成的后缀是 `uuid4` 随机的 —— 造不出**指定**的后缀，
    更造不出"刚好碰巧叫 part_deadbe 的真实零件"。所以直接控制 JSON 最准。
    `glb_components()` 只读 `raw[20:20+chunk_length]` 里的 JSON，不看 buffer，
    所以这样一个 GLB 足够它工作。
    """
    import json
    import struct
    document = {'asset': {'version': '2.0'}, 'nodes': nodes,
                'scenes': [{'nodes': roots}], 'scene': 0}
    payload = json.dumps(document).encode()
    return (b'glTF' + struct.pack('<II', 2, 12 + 8 + len(payload))
            + struct.pack('<II', len(payload), 0x4e4f534a) + payload)


class StableComponentPathTests(SimpleTestCase):
    """组件 path 必须**可重放** —— 这是 `comp_id` 契约能否成立的前提。

    `twin/models.py` 的原话：`comp_id` 是**跨版本稳定**的锚点，外部系统只准引用它。
    而 `comp_id = 'c_' + sha1(str(asset_id) + '/' + path)[:12]`，path 又由节点名拼成。
    trimesh 读"一个节点挂多个 primitive"的 glTF 时，会给拆出来的子节点起
    `父名_<uuid4前6位>` 的随机名 —— 于是同一份文件每转一次，path 全变、锚点全变，
    用户的组件级绑定无处可挂，**且不报任何错**。
    实测 `twin_library` 49 个文件里 11 个踩中。

    修法不在 trimesh 的图上动手（动边就会丢 node extras，`_translate_scene` 那次
    已经踩过），而是在**生成 path 的那一处**把名字规范化成 `base#N`。
    """

    #: 真实样本：building-a.glb 就是 1 个节点挂 2 个 primitive 的形态。
    SAMPLE = 'city-kit-industrial/building-a.glb'

    def _sample(self):
        from django.conf import settings
        path = Path(settings.BASE_DIR) / 'twin_library' / self.SAMPLE
        if not path.exists():
            self.skipTest(f'样本缺失：{path}')
        return path

    def test_three_conversions_produce_identical_paths_and_comp_ids(self):
        """①（核心）同一文件连跑 3 次 convert()：path 与 comp_id 三次完全相同。

        为什么不"只断言有 `#`"：`#` 出现只说明改了名字，不说明改成了**确定**的名字。
        要证明契约成立，必须真的跑三遍、真的比三元组的全等 ——
        因为随机后缀是 uuid4，跑一遍碰巧一样的概率不为零，跑三遍才有说服力。
        `comp_id` 这里现算（`sha1(asset_id + '/' + path)`），不入库，
        这样这条测试只依赖 conversion.py，不受 import 流程变动影响。
        """
        import hashlib
        source = self._sample()
        asset_id = 424242
        runs = []
        with tempfile.TemporaryDirectory() as folder:
            for index in range(3):
                out = Path(folder) / f'run{index}.glb'
                report = conversion.convert(source, out, target=30000, units='mm')
                paths = [c['path'] for c in report['components']]
                ids = ['c_' + hashlib.sha1((str(asset_id) + '/' + p).encode()).hexdigest()[:12]
                       for p in paths]
                runs.append((paths, ids))
        for index, (paths, ids) in enumerate(runs, start=1):
            self.assertTrue(all(paths), f'第 {index} 次没有产出组件')
            self.assertNotRegex(' '.join(paths),
                                r'_[0-9a-f]{6}(/|$)',
                                'path 里还留着 6 位十六进制随机后缀')
        self.assertEqual(runs[0][0], runs[1][0], f'第 1/2 次 path 不同：{runs[0][0]} vs {runs[1][0]}')
        self.assertEqual(runs[0][0], runs[2][0], f'第 1/3 次 path 不同：{runs[0][0]} vs {runs[2][0]}')
        self.assertEqual(runs[0][1], runs[1][1], 'comp_id 三次不一致 = 锚点会漂移')
        self.assertEqual(runs[0][1], runs[2][1], 'comp_id 三次不一致 = 锚点会漂移')

    def test_sample_paths_use_hash_numbered_children(self):
        """② 真实样本的路径形状：两条子节点 = `/building-a/building-a#0`、`#1`。"""
        source = self._sample()
        with tempfile.TemporaryDirectory() as folder:
            report = conversion.convert(source, Path(folder) / 'out.glb', target=30000, units='mm')
        paths = [c['path'] for c in report['components']]
        self.assertIn('/building-a/building-a#0', paths)
        self.assertIn('/building-a/building-a#1', paths)
        self.assertEqual(len([p for p in paths if '#' in p]), 2,
                         f'带 # 的只该是那两条分裂出来的子节点，实际：{paths}')

    def test_real_name_ending_with_hex_is_not_rewritten(self):
        """③ 不误伤：名字本身就以 6 位十六进制结尾、但 base 不是文档里的节点 → 不改。

        没有这条前提就会把 `part_deadbe` 改成 `part#0`，而"改完名字看着还挺合理"
        正是最难查的那种错。所以构造两组对照：
          甲组：`group` 下有 `item_4a79d0`，且文档里**有** `item` 节点 → 该改；
          乙组：`group` 下有 `part_deadbe`，文档里**没有** `part` 节点 → 不该改。
        """
        rewritten = conversion.glb_components(_fake_glb([
            {'name': 'group', 'children': [1]},
            {'name': 'item_4a79d0', 'mesh': 0},
            {'name': 'item', 'mesh': 1},
        ], roots=[0, 2]))
        self.assertEqual([c['path'] for c in rewritten], ['/group', '/group/item#0', '/item'])

        untouched = conversion.glb_components(_fake_glb([
            {'name': 'group', 'children': [1]},
            {'name': 'part_deadbe', 'mesh': 0},
        ], roots=[0]))
        self.assertEqual([c['path'] for c in untouched], ['/group', '/group/part_deadbe'],
                         'base 不是文档里的节点名时不该改写 —— 会误伤真实零件名')

    def test_indices_are_untouched_by_normalization(self):
        """④ 回归：只改名字，`node_index / mesh_index / parent_index / is_mesh` 一个不动。

        前端拾取靠 `node_index` 匹配 `parser.associations` 里的 nodes 索引
        （`twin_workbench.js`），索引一动，点一个组件亮的是另一个。
        """
        raw = _fake_glb([
            {'name': 'root', 'children': [1, 2]},
            {'name': 'pa', 'children': [3]},
            {'name': 'pb', 'children': [4]},
            {'name': 'child_aaaaaa', 'mesh': 0},
            {'name': 'child_bbbbbb', 'mesh': 1},
            {'name': 'child', 'mesh': 2},
        ], roots=[0, 5])
        raw_rows = conversion.glb_components(raw, stable_paths=False)
        stable_rows = conversion.glb_components(raw)
        keys = ('node_index', 'mesh_index', 'parent_index', 'is_mesh', 'layers')
        self.assertEqual([{k: r[k] for k in keys} for r in raw_rows],
                         [{k: r[k] for k in keys} for r in stable_rows])
        self.assertEqual(raw_rows[2]['path'], '/root/pa/child_aaaaaa', '规范化前的原貌应保留')
        self.assertEqual(stable_rows[2]['path'], '/root/pa/child#0')

    def test_cad_name_still_wins_over_normalized_node_name(self):
        """⑤ `extras.cad_name` 优先的规则不变：有 CAD 中文名时 name 取它。

        `name` 是给人看的（界面显示），`path` 是给锚点算的。两者各管一边：
        规范化只碰 path 那一侧，人给的名字本来稳定，不该被合成名顶掉。
        """
        rows = conversion.glb_components(_fake_glb([
            {'name': 'root', 'children': [1]},
            {'name': 'item_abcdef', 'mesh': 0,
             'extras': {'cad_name': '一号门', 'cad_layers': ['L1']}},
            {'name': 'item', 'mesh': 1},
        ], roots=[0, 2]))
        self.assertEqual(rows[1]['name'], '一号门')
        self.assertEqual(rows[1]['path'], '/root/item#0', 'name 保留 CAD 名，但 path 仍要规范化')
        self.assertEqual(rows[1]['layers'], ['L1'])

    def test_counter_is_shared_across_different_parents(self):
        """⑥ 计数器跨父节点共享：两个父节点下各一个同名 base 的子节点 → `#0` / `#1`。

        如果按子树重置计数器，两条子节点的 path 会各自算成 `child#0`；
        虽然这里的父节点不同、path 仍不同，但**同一个父节点下**有两个时就会撞成
        完全一样的 path，直接撞 `uniq_path_per_version` 唯一约束。
        所以计数器必须是整次遍历共享的一个 dict。
        """
        rows = conversion.glb_components(_fake_glb([
            {'name': 'root', 'children': [1, 2]},
            {'name': 'pa', 'children': [3]},
            {'name': 'pb', 'children': [4]},
            {'name': 'child_aaaaaa', 'mesh': 0},
            {'name': 'child_bbbbbb', 'mesh': 1},
            {'name': 'child', 'mesh': 2},
        ], roots=[0, 5]))
        paths = [c['path'] for c in rows]
        self.assertIn('/root/pa/child#0', paths)
        self.assertIn('/root/pb/child#1', paths, '计数器若按子树重置，这里会变成 child#0')
        self.assertEqual(len(paths), len(set(paths)), 'path 必须互不相同（唯一约束）')


