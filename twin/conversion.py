"""Python-only mesh/CAD adapter. Runs in a bounded child process of the worker."""
import argparse
import importlib.util
import io
import json
import re
import tempfile
from pathlib import Path


#: 组件数上限。超了**不报错**，改为合并成一个网格 —— 见 convert() 里的说明。
MAX_COMPONENTS = 10000

#: 识别"trimesh 分裂出来的节点名"：`<base>_<6位小写十六进制>`。
#:
#: 这个形状不是源文件里的名字，而是 trimesh 读 glTF 时自己造的：一个 glTF 节点
#: 若挂多个 primitive（多材质模型极常见），它会把每个 primitive 拆成子节点，
#: 子节点名 = `父名 + '_' + util.unique_id(length=6)`，而 `unique_id` 是
#: `uuid.uuid4()` 的前 6 位 —— **每次载入都不一样**。
#:
#: 为什么必须在算 path 之前消灭它：组件锚点 `comp_id = sha1(asset_id + '/' + path)`，
#: 而 `twin/models.py` 对 `comp_id` 的约定是"**跨版本稳定**的锚点，外部系统只准引用它"。
#: 拿一个"每次转换都变"的输入去算"稳定锚点"，等于把契约当场作废：
#: 同一份文件重转一次，锚点全变，用户做过的组件级数据绑定无处可挂，且**不报任何错**。
#: 实测 `twin_library` 49 个文件中有 11 个踩中（building-a/b/d/f/i/n/r/t、
#: shipping-container-b、solar-panel-flat、machine-window）。
RANDOM_NODE_SUFFIX = re.compile(r'^(.*)_[0-9a-f]{6}$')

#: 转换口径版本号。**几何口径一变就必须 +1**（例如原点归一到基座中心，2026-10-28 从 1 → 2）。
#:
#: 为什么要有这个号：转换产物是会被**复用**的（同一份源文件、同样的参数，
#: 不再重跑那几分钟的减面，直接拿上次的 GLB）。而复用的判断依据如果只是
#: "源文件哈希 + 参数"，那就会出现：旧代码跑出来的模型原点在几何中心、
#: 新代码跑出来的原点在底面中心，两者**源文件和参数完全一样**，
#: 于是新产物永远命中旧的缓存 —— 结果是"改完了却看不到任何变化"，
#: 而且不报错、没有任何日志能提示你。版本号就是那把钥匙：
#: 复用逻辑必须把它拼进判断里，口径一变，旧产物自然失效、重新转换。
#:
#: 版本 3 保留画布米制坐标，外部模型仍按基座中心归一；复用口径须同步。
CONVERTER_VERSION = 3


def capabilities():
    mesh = importlib.util.find_spec('trimesh') is not None
    # SketchUp 直读（2026-10-27）：`openskp` 是纯 Python 的 .skp 解析/写出库
    # （MIT，逆向了 VFF 2021+ 与旧 MFC 2013–2020 两种容器），带 GLB 导出。
    # **不需要** SketchUp 客户端，也不需要 Trimble SDK。
    # 用它之后，.skp 从"人工导出 GLB/FBX 再上传"变成"上传即转换"。
    skp = importlib.util.find_spec('openskp') is not None
    try:
        from OCP.STEPControl import STEPControl_Reader
        cad = True
    except (ImportError, OSError):
        cad = False
    formats = (['glb', 'stl', 'obj', 'ply'] if mesh else []) + (['skp'] if skp else [])
    return {'formats': formats,
            'cad_formats': ['step', 'stp', 'iges', 'igs'] if mesh and cad else [],
            'simplification': importlib.util.find_spec('fast_simplification') is not None,
            'unsupported': ['dwg', 'rvt', 'fbx'],
            'skp_ready': skp,
            'cad_note': 'STEP/IGES 自动三角化；DWG/RVT 请先用原软件导出 STEP 或 GLB',
            # 这句是给界面直接显示的：缺 openskp 时要能说清"装什么、怎么装"，
            # 而不是让人看到"格式暂不可用"然后去猜。
            'skp_note': ('SketchUp .skp 由服务器直接转换（openskp，纯 Python，无需 SketchUp）'
                         if skp else
                         'SketchUp .skp 转换需要 openskp 组件：pip install openskp')}



def mesh_shape(shape, tolerance):
    import numpy as np
    import trimesh
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopLoc import TopLoc_Location
    BRepMesh_IncrementalMesh(shape, tolerance, False, 0.3, True).Perform()
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    vertices, faces = [], []
    while explorer.More():
        face_cast = getattr(TopoDS, 'Face_s', None) or TopoDS.Face
        face = face_cast(explorer.Current())
        loc = TopLoc_Location()
        triangulate = getattr(BRep_Tool, 'Triangulation_s', None) or BRep_Tool.Triangulation
        poly = triangulate(face, loc)
        if poly is not None:
            start = len(vertices)
            transform = loc.Transformation()
            for i in range(1, poly.NbNodes() + 1):
                p = poly.Node(i).Transformed(transform)
                vertices.append([p.X(), p.Y(), p.Z()])
            for i in range(1, poly.NbTriangles() + 1):
                a, b, c = poly.Triangle(i).Get()
                if face.Orientation() == TopAbs_REVERSED:
                    b, c = c, b
                faces.append([start + a - 1, start + b - 1, start + c - 1])
        explorer.Next()
    if not faces:
        raise ValueError('CAD 中没有可三角化的实体或曲面')
    # OCCT import uses millimetres; rendering uses metres.
    return trimesh.Trimesh(vertices=np.asarray(vertices) * .001, faces=faces, process=True)


def load_cad(source, tolerance):
    """Read names, assemblies, instance locations and CAD layers through XCAF."""
    import numpy as np
    import trimesh
    from OCP.TDocStd import TDocStd_Document
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDF import TDF_Label
    try:
        from OCP.TDF import TDF_LabelSequence
    except ImportError:
        from OCP.collections import Sequence_TDF_Label as TDF_LabelSequence
    from OCP.TDataStd import TDataStd_Name
    from OCP.XCAFDoc import XCAFDoc_DocumentTool
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.IGESCAFControl import IGESCAFControl_Reader
    from OCP.IFSelect import IFSelect_RetDone
    document = TDocStd_Document(TCollection_ExtendedString('BinXCAF'))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    layers = XCAFDoc_DocumentTool.LayerTool_s(document.Main())
    reader = STEPCAFControl_Reader() if source.suffix.lower() in ('.step', '.stp') else IGESCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetLayerMode(True)
    if reader.ReadFile(str(source)) != IFSelect_RetDone or not reader.Transfer(document):
        raise ValueError('CAD 文件解析失败')
    scene = trimesh.Scene()
    roots = TDF_LabelSequence()
    tool.GetFreeShapes(roots)
    def name(label):
        attribute = TDataStd_Name()
        return str(attribute.Get().ToExtString()) if label.FindAttribute(TDataStd_Name.GetID_s(), attribute) else ''
    count = 0
    def walk(label, parent, depth=0):
        nonlocal count
        count += 1
        if count > 10000 or depth > 64:
            raise ValueError('CAD 装配节点过多或层级超过64层，请拆分模型')
        definition = label
        transform = np.eye(4)
        if tool.IsReference_s(label):
            definition = TDF_Label()
            tool.GetReferredShape_s(label, definition)
            location = tool.GetLocation_s(label).Transformation()
            for i in range(3):
                for j in range(4):
                    transform[i,j] = location.Value(i+1,j+1) * (.001 if j == 3 else 1)
        title = name(label)
        if not title or title.startswith('=>'):
            title = name(definition) or '组件'
        node = f'{title[:90]}__{count}'
        layer_names = []
        for layer_label in (definition, label):
            assigned = layers.GetLayers(layer_label)
            layer_names.extend(str(assigned.Value(i).ToExtString()) for i in range(1, assigned.Length()+1))
        metadata = {'cad_name': title, 'cad_layers': sorted(set(layer_names))}
        children = TDF_LabelSequence()
        tool.GetComponents_s(definition, children)
        if children.Length():
            scene.graph.update(frame_to=node, frame_from=parent, matrix=transform, metadata=metadata)
            for i in range(1, children.Length()+1):
                walk(children.Value(i), node, depth+1)
        else:
            shape = tool.GetShape_s(definition)
            if shape.IsNull():
                return
            scene.add_geometry(mesh_shape(shape,tolerance), node_name=node, geom_name=node, parent_node_name=parent, transform=transform, metadata=metadata)
    for i in range(1, roots.Length()+1):
        walk(roots.Value(i), scene.graph.base_frame)
    return scene


def load_skp(source):
    """SketchUp `.skp` → trimesh.Scene（经 openskp 导出的 GLB 中转）。

    为什么不自己解析 skp：那是私有二进制（VFF 2021+ / MFC 2013–2020），
    openskp 已经把几何、组件层级、图层、材质、坐标轴（y-up）与单位（mm）
    全部处理好了；自己再写一遍等于重造它的出口，而且一定会在某些版本上漏。

    中转 GLB 还有第二个好处：转完就走**同一条**轻量化管线（面数预算、
    非法坐标检查、组件表提取），行为与直接上传 GLB 完全一致 ——
    否则"skp 上传的模型"和"同一模型导出的 glb"会得到两套结果，
    而没有人能解释为什么。
    """
    try:
        from openskp import SkpFile
        from openskp.export.glb import export as skp_glb_export
    except ImportError:
        raise ValueError('服务器未安装 openskp（pip install openskp），暂不能转换 .skp；'
                         '也可在 SketchUp 里导出 GLB 后上传')
    import trimesh
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / 'from_skp.glb'
        try:
            # ⚠ `SkpFile.open()` 只打开容器、**不解析**；不调 parse() 直接导出会抛
            # "SkpFile must be parsed before exporting"（实测）。
            skp = SkpFile.open(str(source))
            skp.parse()
            # units='mm'：**SketchUp 文件内部长度单位是英寸**（界面显示 mm，存的不是），
            # 这一步负责换算成毫米；export 之后与 STEP/OBJ 的入参单位同一口径，
            # 下面统一缩到米。不写 units='mm' 会得到"模型大了 25.4 倍"——
            # 报错不会有，只是场景里所有东西都放不下。2026-10-27 实测过。
            skp_glb_export(skp, str(target), units='mm')
        except Exception as error:      # openskp 的异常类型不止一种，统一转成人话
            raise ValueError('SketchUp 文件解析失败（版本过新/文件损坏）：'
                             + str(error)[:200])
        raw = target.read_bytes()
    scene = trimesh.load_scene(io.BytesIO(raw), file_type='glb',
                               resolver={}, process=False)
    scene.apply_scale(.001)
    return scene


def _translate_scene(scene, shift):
    """把整个场景平移 `shift`（米），**逐条保留节点上的附加数据**。

    为什么不能直接用 `scene.apply_translation()`（2026-10-28 实测踩过）：
        它内部走 `apply_transform()`，实现是
            `graph.update(frame_from=base, frame_to=child, matrix=combined)`
        —— 注意这里**没有**把 `metadata=` 传回去。而 trimesh 的
        `SceneGraph.add_edge()` 是把 `kwargs` 整个当作边数据覆盖写的
        （`self.edge_data[(u, v)] = kwargs`），不传就等于把原来的
        `metadata` 冲成空。后果不是报错，而是：
        节点的 `extras.cad_name`（CAD 里的中文名）和 `extras.cad_layers`
        （图层）全没了 → 组件名退化成 `Warehouse__1` 这种内部编号、
        图层判空。`twin/tests_scene_runtime` 的 STEP 装配用例当场抓住了它
        （断言 `'Warehouse' in names` 失败，实测拿到的是 `['Warehouse__1', ...]`）。

        那为什么不用"直接把每个 geometry 的顶点减同一个向量"这种更省事的写法：
        几何体可能是**被多个节点实例化**的（STEP 装配里同一个零件摆 10 次很常见），
        而且实例的变换里带旋转。在几何体的局部坐标里减 `shift`，经过旋转后
        在世界坐标里就不是 `shift` 了 —— 一挪就散架。平移必须作用在
        "基座帧的顶层节点"这一层（世界坐标），再往下才是各实例自己的变换。

    所以这里自己走一遍：只把矩阵换成"左乘平移"，**其余键（geometry/metadata）原样写回**。
    """
    import numpy as np
    base = scene.graph.base_frame
    matrix = np.eye(4)
    matrix[:3, 3] = shift
    transforms = scene.graph.transforms
    for child in list(transforms.children.get(base, {})):
        # 取原始边数据的**副本**：matrix 换成叠加平移后的，metadata / geometry 原封不动带回。
        edge = dict(transforms.edge_data.get((base, child), {}))
        edge['matrix'] = np.dot(matrix, edge.pop('matrix', np.eye(4)))
        scene.graph.update(frame_from=base, frame_to=child, **edge)


def normalize_origin(scene):
    """把场景原点挪到**包围盒底面中心**，返回 `(shift_m, note)`。

    为什么必须做这一步（不报错但一定错的那种坏法）：
        模型自带原点就摆在导出软件里那台机器的位置，可能是几何中心、可能是某个
        墙角、可能就是随手点的一个点。场景编辑器是**按库位坐标**摆模型的，
        它只能连同模型自带原点一起摆。于是同一画布里并排摆两台不同来源的设备：
        一台坐在地上、另一台半埋进地面，或者左右各偏半个身位 —— 而且**没有任何报错**，
        没人会想到是"原点"的问题，只会觉得"这系统摆位不准"。

    为什么是底面中心（而不是几何中心）：
        两条业务要求各管一个轴，正好拼成"底面中心"：
        ① 设备要**坐在**地面上 → y 轴的地面是 0，所以要求 `min.y = 0`（底面贴地）；
        ② 按库位坐标摆放时不能整体偏半个身位 → 俯视平面的两个轴要居中，
           即 `(min.x+max.x)/2 = 0`、`(min.z+max.z)/2 = 0`。
        如果取几何中心，y 方向就会把模型往地面里塞半个高度 —— 模型越高塞得越深。

    单位：进来的时候 scene 的坐标**已经是米**（STEP 在 mesh_shape 里乘了 .001，
    SKP 在 load_skp 里 apply_scale(.001)，OBJ/STL/PLY 按上传时的 units 缩放，
    GLB 按 glTF 规范本身就是米）。平移量用米算，报出去时再 ×1000 变毫米。

    ⚠ 平移只改节点的变换矩阵，**不动节点的层级和顺序** —— 组件绑定的锚点是
      `sha1(asset_id + '/' + path)`，path 由节点名拼出来；一旦节点树变形，
      用户已绑定的组件级数据会静默全丢。`_translate_scene()` 只更新"基座帧的
      现有顶层节点"的矩阵、不新增帧，而且**保留节点 extras**（CAD 名称/图层），
      tests_origin 里有逐项比对守着这两点。
    """
    import numpy as np
    bounds = scene.bounds
    # 防御①：空场景 / 拿不到包围盒。
    # 空模型是**既有合法情况**（上游已经用"文件必须包含三角形网格"挡过一轮，
    # 这里只是兜底），不能因为我新增了一步归一就让它从"能转换"变成"转换失败"。
    if not scene.geometry or bounds is None:
        return [0.0, 0.0, 0.0], '空场景，未归一：没有可平移的几何'
    size = bounds[1] - bounds[0]
    # 防御①续：包围盒退化成一个点（三个方向的尺寸之和为 0）。
    # 这时"底面中心"和"几何中心"是同一个点，平移没有意义；
    # 而且退化尺寸往往意味着上游数据本身有问题，此处不该替它下结论，只如实报告。
    # 注意判的是**和**为 0（一个点），不是"某个方向为 0"：平放的板子 y 尺寸为 0 是正常的，
    # 它照样需要 XZ 居中、照样需要 min.y=0。
    if float(np.abs(size).sum()) <= 0:
        return [0.0, 0.0, 0.0], '包围盒退化（单点），未归一'
    # 防御②：源文件本来就已归一过（上游导出时已经底面居中）。
    # 这时算出来的 shift 约等于 0，**不做特判**：乘 0 比分支更省心，
    # 也避免了"判断阈值取多少"这种迟早会出错的猜法。平移 0 是无害的。
    shift = [-(bounds[0][0] + bounds[1][0]) / 2.0,   # X：让 x 方向居中
             -bounds[0][1],                          # Y：让底面落到 y=0（地面）
             -(bounds[0][2] + bounds[1][2]) / 2.0]   # Z：让 z 方向居中
    _translate_scene(scene, shift)
    return [float(v) for v in shift], '已归一：原点 = 包围盒底面中心（min.y=0，XZ 居中）'


def glb_components(raw, *, stable_paths=True):
    """从导出的 GLB 字节里读组件表。

    `stable_paths=True`（生产默认）会把 trimesh 造的随机节点名规范化成确定性名字
    （见 `RANDOM_NODE_SUFFIX` 的说明）；测试里传 `False` 可以拿到"未规范化"的原始表，
    用来证明"只改了名字、索引一个没动"。

    为什么单独拎成函数：原点归一必须证明"节点层级没变"，而证明的办法是
    **用生产同一份代码**解析归一前/归一后两个 GLB 再逐项比对。
    如果在测试里另写一份遍历，两份实现会各自漂移，比对的结论就不可信了。

    为什么在**这里**改名、而不是去改 trimesh 的图（Scene 的 graph）：
        `path` / `name` 的唯一消费方是 DB 里的 components 行；前端拾取靠的是
        `node_index`（`twin_workbench.js` 里 `parser.associations` → nodes 索引），
        不按名字找网格。改图则要动边的 `frame_from` / `frame_to` 键 —— 上一个
        这么干的实现（`Scene.apply_translation()`）已经把节点的
        `extras.cad_name` / `cad_layers` 静默冲空过一次（见 `_translate_scene` 的说明），
        同样的坑不踩第二遍。所以：**只在这里换名字，图一个字节都不碰。**
    """
    import struct
    document = json.loads(raw[20:20+struct.unpack_from('<I', raw, 12)[0]])
    # 本文档里所有真实出现过的节点名。用来做两件事：
    # ① 判断"去掉后缀后的 base 是不是真的是某个节点的名字"（防误伤，见下）；
    # ② 生成 `base#N` 时避开已经存在的名字。
    real_names = {str(node['name']) for node in document['nodes'] if node.get('name')}
    counters = {}   # base -> 下一个可用序号。**必须跨父节点共享**，见 collect 里的说明
    taken = set(real_names)
    components = []

    def stable_name(node_name):
        """把一个可能的"随机后缀名"换成确定性名字；其余名字原样返回。

        规则（漏一条都会引入新的不稳定）：
        ① 只动形如 `<base>_<6位十六进制>` 的名字；
        ② 且只有当 `<base>` 确实也是本文档里某个节点的名字时才动。
           这条是防误伤：真实零件名可能正好以 6 位十六进制结尾（例如
           `part_deadbe`），没有这个前提就会被误改，而且改完谁也看不出来
           ——"名字看着还挺合理"，正是最难查的那种错。
        ③ 序号用 `base#N` 而不是 `base_N`：`#` 让"这是合成出来的"一眼可辨，
           也避免和真实名再次撞形（也就不会出现第二次规范化）。
        """
        match = RANDOM_NODE_SUFFIX.match(node_name)
        if not match or match.group(1) not in real_names:
            return node_name
        base = match.group(1)
        number = counters.get(base, 0)
        candidate = f'{base}#{number}'
        # 万一文档里真有个叫 `base#0` 的节点，就往后跳一个 —— 否则同一个父节点下
        # 会出现两条同名子节点，拼出的 path 相同，撞 `uniq_path_per_version` 唯一约束。
        while candidate in taken:
            number += 1
            candidate = f'{base}#{number}'
        counters[base] = number + 1
        taken.add(candidate)
        return candidate

    def collect(index, parent=None, prefix='', ancestors=()):
        if index in ancestors or len(ancestors) > 64 or len(components) >= 10000:
            raise ValueError('模型组件层级无效或超过限制')
        node = document['nodes'][index]
        cad_name = node.get('extras', {}).get('cad_name')
        raw_name = node.get('name')
        if raw_name:
            node_name = stable_name(str(raw_name)) if stable_paths else str(raw_name)
            # `extras.cad_name` 优先的规则**不变**：那是人在 CAD 里起的名字，本来就稳定；
            # 只有在回退到节点名时，才用规范化后的名字。
            name = str(cad_name or node_name)[:128]
        else:
            node_name = str(index)
            name = str(cad_name or f'组件{index}')[:128]
        # 计数器（counters）在整次遍历里共享，**不按子树重置**：两个不同父节点下
        # 各有一个同名 base 的子节点时，重置会让它们都变成 `#0`，拼出的 path 一样。
        path = prefix + '/' + node_name
        if len(path) > 480:
            import hashlib
            path = path[:450] + '_' + hashlib.sha1(path.encode()).hexdigest()[:16]
        components.append({'name': name, 'path': path, 'node_index': index, 'parent_index': parent,
                           'is_mesh': 'mesh' in node, 'mesh_index': node.get('mesh'),
                           'layers': node.get('extras', {}).get('cad_layers', [])})
        for child in node.get('children', []):
            collect(child, index, path, ancestors+(index,))
    for root in document.get('scenes', [{}])[document.get('scene', 0)].get('nodes', []):
        collect(root)
    return components


def convert(source, output, *, target=30000, units='mm', tolerance=0.5,
            draco=False):
    import numpy as np
    import trimesh
    source, output = Path(source), Path(output)
    ext = source.suffix.lower()
    if ext in ('.step', '.stp', '.iges', '.igs'):
        scene = load_cad(source, tolerance)
    elif ext == '.skp':
        # SketchUp：内部已按 mm→m 缩放过，**不要**再进下面的 units 缩放
        scene = load_skp(source)
    else:
        if ext == '.glb':
            import struct
            raw = source.read_bytes()
            if len(raw) < 20 or raw[:4] != b'glTF' or struct.unpack_from('<II', raw, 4) != (2, len(raw)):
                raise ValueError('仅支持完整 GLB 2.0 文件')
            length, chunk_type = struct.unpack_from('<II', raw, 12)
            if chunk_type != 0x4e4f534a:
                raise ValueError('GLB 缺少 JSON 块')
            document = json.loads(raw[20:20+length])
            if document.get('animations') or document.get('skins'):
                raise ValueError('当前轻量化面向静态工业模型，请先导出静态版本；骨骼/动画文件需专用适配器')
            if any(item.get('uri') and not str(item['uri']).startswith('data:')
                   for section in ('buffers', 'images') for item in document.get(section, [])):
                raise ValueError('GLB 不允许引用外部缓冲或贴图，请内嵌所有资源后导出')
        # Never resolve external OBJ/GLTF resources from the server filesystem/network.
        with source.open('rb') as stream:
            scene = trimesh.load_scene(stream, file_type=ext[1:], resolver={}, process=False)
        if ext != '.glb':
            scene.apply_scale({'mm': .001, 'cm': .01, 'm': 1.0}[units])
    if not scene.geometry or any(not isinstance(g, trimesh.Trimesh) for g in scene.geometry.values()):
        raise ValueError('文件必须包含三角形网格')
    before = sum(len(g.faces) for g in scene.geometry.values())
    if not before:
        raise ValueError('模型无有效三角形')
    # 组件数超限（2026-10-27 改）：原来直接报错"请拆分模型"——
    # 实测一份 15MB 的立库 .skp 就被这条挡住（组件上万，SketchUp 里每根栏杆
    # 一个 group 很常见），而用户**没法在系统里拆**，只能回 SketchUp 手工处理。
    # 现在改为**合并成一个网格**继续走：渲染照样能看，代价是组件级绑定失效，
    # 所以必须把 merged_components 报出去（界面要明说）。
    merged_components = 0
    # 合并条件（2026-10-27 实测后定）：**组件太多** 或 **面数远超预算**。
    # 第二条是关键：实测一个厂区场景 19,439 个网格 / 492 万面 / 717 万顶点，
    # 逐网格清理+减面要跑 9 分钟（每个网格各调一次 quadratic decimation）；
    # 而减面率 160:1 时组件结构本来也保不住 —— 先合并成 1 个网格、只减一次面，
    # 才跑得动。代价是组件级绑定失效，所以 merged_components 必须报出去。
    if len(scene.geometry) > MAX_COMPONENTS or before > target * 4:
        merged_components = len(scene.geometry)
        # ⚠ 两种写法返回的都是 **Trimesh，不是 Scene**（trimesh 的行为）。
        # 直接接着用会炸在 `len(scene.geometry)` 上，报错是
        # "'Trimesh' object has no attribute 'geometry'" —— 2026-10-27 实测踩过，
        # job 因此在合并这一步失败。所以必须包回 Scene。
        # 新版 trimesh 已弃用 dump(concatenate=True) → 优先 to_geometry()。
        to_geometry = getattr(scene, 'to_geometry', None)
        merged = to_geometry() if callable(to_geometry) else scene.dump(concatenate=True)
        scene = merged if hasattr(merged, 'geometry') else trimesh.Scene(merged)
    for name, mesh in list(scene.geometry.items()):
        if not np.isfinite(mesh.vertices).all():
            raise ValueError('模型包含非有限坐标')
        mesh.merge_vertices()
        mesh.update_faces(mesh.unique_faces())
        mesh.update_faces(mesh.nondegenerate_faces())
        mesh.remove_unreferenced_vertices()
        budget = max(4, int(target * len(mesh.faces) / before))
        if len(mesh.faces) > budget:
            reduced = mesh.simplify_quadric_decimation(face_count=budget)
            # Decimation changes UV topology. Explicitly use a neutral material.
            reduced.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
                baseColorFactor=[130, 160, 190, 255], metallicFactor=0.0, roughnessFactor=0.8))
            scene.geometry[name] = reduced
    after = sum(len(g.faces) for g in scene.geometry.values())
    # 二遍减面（2026-10-27）：`simplify_quadric_decimation` 是**近似**算法，
    # 一遍不一定压到目标。实测：一个厂区场景文件一遍压完仍 30 万面以上，
    # 于是直接报"请拆分模型"——而用户在系统里没法拆。
    # 二遍按 95% 再压一次（留余量，避免压不到 target 又白跑一轮），
    # 仍超才报错，并且**必须把实际面数说出来**，否则用户不知道该调多大。
    if after > target:
        for name, mesh in list(scene.geometry.items()):
            if len(mesh.faces) <= 4:
                continue
            want = max(4, int(len(mesh.faces) * target * 0.95 / after))
            if len(mesh.faces) > want:
                reduced = mesh.simplify_quadric_decimation(face_count=want)
                reduced.visual = trimesh.visual.TextureVisuals(
                    material=trimesh.visual.material.PBRMaterial(
                        baseColorFactor=[130, 160, 190, 255],
                        metallicFactor=0.0, roughnessFactor=0.8))
                scene.geometry[name] = reduced
        after = sum(len(g.faces) for g in scene.geometry.values())
    if after > target:
        raise ValueError(
            '模型约 %d 面，超出面数预算 %d。请二选一：'
            '① 把「面数预算」调到 %d 以上；'
            '② 把「模型用途」改为**场景**（场景预算 50 万面）。'
            '若两者都不合适，需在 SketchUp 里先清理重复构件。'
            % (after, target, max(after, target * 2)))
    # Draco 压缩（2026-10-28，**可选**，默认关）：实测一份 47.5 万面的立库模型
    # 9.37MB → 4.38MB（省 53.3%），没到"值得改默认"的程度，所以做成上传时的开关。
    # ⚠ 开了它前端必须有 DRACOLoader 才能解码 —— 解码器已放在
    #   `static/vendor/three/addons/libs/draco/`，**不要再引 CDN**（厂区可能离线）。

    # 原点归一（2026-10-28 新增，CONVERTER_VERSION 1 → 2）：
    # 放在**减面之后、导出之前**。原因有两条：
    # ① 必须在导出之前 —— 平移要写进 GLB 里，导出之后再改只能改字节，等于重写解析器；
    # ② 必须在减面之后 —— 减面会重建顶点，包围盒可能有细微变化，
    #    先归一后减面会让"报出去的 origin_mm"和"文件里实际的原点"对不上。
    # 单位在这个位置统一是米（见 normalize_origin 的说明），不需要再换算。
    # Authored scenes already use calibrated metre coordinates. Recentering would
    # separate the exported model from its basemap, vectors and sensor positions.
    authored=scene.metadata.get('editor_document_sha256','')
    if ext=='.glb':authored=document.get('extras',{}).get('editor_document_sha256','')
    if isinstance(authored,str) and re.fullmatch(r'[0-9a-f]{64}',authored):
        origin_shift,origin_note=np.zeros(3),'保留画布米制坐标'
    else:
        origin_shift, origin_note = normalize_origin(scene)
    # 平移后**重新取** bounds：report 里的 bbox_mm / origin_mm 都以归一后为准。
    # `Scene.bounds` 是带缓存的属性，但改图会清掉图上的哈希标记（`add_edge` 里
    # `_hash = None`），Scene 的缓存是按这个哈希做键的，于是下一次取值会真的重算 ——
    # 实测平移前后的 bounds 确实不同，不是拿到旧值。
    bounds = scene.bounds
    if draco:
        from trimesh.exchange.gltf import export_glb as _export_glb
        try:
            raw = _export_glb(scene, extension_draco=True)
        except ImportError as error:
            # 缺 DracoPy 时说清装什么，而不是抛一个看不出所以然的 ImportError
            raise ValueError('Draco 压缩需要 DracoPy（pip install DracoPy）：'
                             + str(error)[:120])
    else:
        raw = scene.export(file_type='glb')
    output.write_bytes(raw)
    # 组件表：节点索引/父子关系/网格索引，都从**导出后的** GLB 里读，
    # 而不是从内存里的 scene 推 —— 导出的节点编号才是前端和三方工具真正看到的编号。
    components = glb_components(raw)
    return {'in_triangles': before, 'out_triangles': after,
            'source_format': ext[1:],
            # >0 表示"因为组件太多被合并成一个网格"：界面必须提示
            # 「组件级绑定不可用」，否则用户会以为绑定功能坏了。
            'merged_components': merged_components,
            'vertices': sum(len(g.vertices) for g in scene.geometry.values()),
            # bbox_mm 是**归一后**的尺寸。平移不改变尺寸，所以数值与归一前相同，
            # 但必须以重新算的为准 —— 万一下游把归一换成了别的变换（比如按最大边缩放），
            # 这里才不会报出一个"看起来对"的旧值。
            'meshes': len(scene.geometry),
            'bbox_mm': [int(round(v * 1000)) for v in (bounds[1] - bounds[0])] if bounds is not None else [0, 0, 0],
            # 实际应用的平移量（米 → 毫米取整）。前端据此可以反推"模型被挪了多少"，
            # 排查"明明导好了却还是偏"的时候，第一眼看的就是这个数。
            'origin_shift_mm': [int(round(v * 1000)) for v in origin_shift],
            # 归一后包围盒的**最小角**（毫米）。归一成功时约等于 [-宽/2, 0, -深/2]，
            # 是给人核对"原点真的到底面中心了吗"的直读数字，不参与业务计算。
            'origin_mm': [int(round(v * 1000)) for v in bounds[0]] if bounds is not None else [0, 0, 0],
            'origin_note': origin_note,
            # 转换口径版本号：复用判断必须带上它（见文件顶部 CONVERTER_VERSION 的说明）。
            'converter_version': CONVERTER_VERSION,
            'components': components,
            'material_note': '减面组件使用统一材质；保留文件提供的装配/分组层级，楼层和设备业务语义需人工映射'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source')
    parser.add_argument('output')
    parser.add_argument('report')
    parser.add_argument('--target', type=int, default=30000)
    parser.add_argument('--units', choices=['mm', 'cm', 'm'], default='mm')
    parser.add_argument('--tolerance', type=float, default=.5)
    parser.add_argument('--draco', action='store_true',
                        help='用 Draco 压缩网格（体积约 -50%%，需前端 DRACOLoader）')
    args = parser.parse_args()
    try:
        result = convert(args.source, args.output, target=args.target, units=args.units,
                             tolerance=args.tolerance, draco=args.draco)
        Path(args.report).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    except Exception as error:
        Path(args.report).write_text(json.dumps({'error': str(error)[:400]}, ensure_ascii=False), encoding='utf-8')
        raise SystemExit(1)
