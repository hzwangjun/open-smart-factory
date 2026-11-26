"""组态图（``document['process']``）的结构校验 —— 与 ``gis`` 同级、随场景一起发布。

为什么单独一个模块，而不是塞进 ``gis.py``
--------------------------------------
``gis.py`` 管的是**地理/平面底图**：本地米制坐标、底图校准矩阵、图层显隐。
组态图管的是**工艺路线派生图**：工序/机台节点、连线，长度单位是像素（``unit: px``），
没有米制、没有校准矩阵、没有底图。

两者的"合法值"差着数量级（米制坐标限 ±10000 米，画布坐标可以到 ±100000 像素），
混在一个模块里，改一个的限值会顺手影响另一个 —— 而它们之间**没有任何共同约束**。
所以分成两个模块各自守自己那份白名单，``scene_editor_views`` 里各调一次。

**唯一的例外是图层（layers）**：那一部分**没有单位**（显隐 / 锁定 / 观众可见 / 不透明度），
两边说的是同一件事，已经收进 ``twin/layers.py`` 共用一份 —— 曾经各写一份的结果是
同一份 ``layers`` 数组过两个校验器一个过、一个 400（详见那个模块的头部注释）。
判据：**共用"没有单位的东西"，不共用"带单位的东西"。**

为什么必须有这份校验（不校验会怎样）
--------------------------------
``document`` 是 JSONField（``twin/models.py`` 的 ``TwinSceneDraft.document``），
写进去是什么就是什么，数据库不拦。没有校验时：
  · 前端一次字段改名（``x`` 写成 ``left``）会**静默存进库**，读的时候全是 0，
    界面上一张图挤在原点，而没有任何地方报错；
  · 200 个节点的上限管不住 5000 个，单行 JSON 涨到几十 MB，
    列表页 ``select_related`` 直接拖垮；
  · 元素挂着一个不存在的 ``layer_id``，按图层过滤时它**从所有图层里消失** ——
    "东西存进去了但看不见"，是最难排查的一类。
所以这里逐字段卡住，超限返回 400 + 中文原因，而不是存进去等下一步炸。

⚠ 与 ``document['nodes']``（3D 画布元素）**完全独立计数**
------------------------------------------------------
画布元素 256 个配额、组态图节点 200 个、边 400 条，各算各的。
共用一份配额的话，"给场景加了一张工艺图"会莫名其妙让 3D 元素存不进去 ——
而那两件事在业务上毫无关系。

⚠ ``process`` **绝不进 GLB**
--------------------------
GLB 由 ``twin/scene_editor_geometry.recipe()`` + ``build_glb()`` 生成，
两者都只遍历 ``document['nodes']``。组态图是 2D 示意图（像素坐标），
没有任何三维几何含义，也**没有米制尺度**：一旦被当成几何参与构建，
一张 200 像素宽的方框会在 3D 场景里变成 200 米宽的板子。
所以这里只做"存得进去、读得出来"的校验，不产出任何几何 —— 相关断言见
``twin/tests_process.py::ProcessGlbTests``。
"""

import copy

from rest_framework.exceptions import ValidationError

from common.enums import valid_workshop

from .gis import number
# 图层（layer）的规则**不在这里**：它已经搬到 ``twin/layers.py``，与 GIS 共用同一份。
#
# 为什么搬走：图层是"显隐 / 锁定 / 观众可见"三个与**单位无关**的开关，
# 而 ``gis.py`` 与 ``process.py`` 的图层校验曾经各写了一遍，并且已经分叉过一次
# （process 收 ``audience``、gis 不收）—— 于是同一份 ``layers`` 数组
# 过两个校验器一个过、一个 400。规则放在一处，就不存在"只改了一边"这种事。
# 带坐标/单位的那部分（节点、边、±100000 像素）仍然留在这里，理由见模块头。
# 传 ``default_layer`` 是"显式声明"，不是多余：两边的默认层 **id 不同**
# （组态图 ``default`` / GIS ``0000…0001``，后者要与前端兜底常量对齐），
# 显式写在这里，改的人一眼能看出"这一份补的是哪个 id"。
from .layers import DEFAULT_LAYER, validate_layers

# ---------------------------------------------------------------- 上限
# 为什么是这两个数（不是随手取的）
# ------------------------------
# 200 / 400 与 ``mdm/views.py::MAX_LAYOUT_NODES``（老的工序流程画布 200）
# 同一个量级：一条真实路线的工序数是个位到十几个，200 已经"足够宽松"，
# 同时天然限制单行 JSON 的体量。边比点多一倍是给"分派边 + 物料边"留的余量。
#
# ⚠ **图层**的上限（``MAX_LAYERS``）不在这里，已搬到 ``twin/layers.py``。
MAX_NODES = 200
MAX_EDGES = 400

# ---------------------------------------------------------------- 白名单
# 用**白名单**而不是"黑名单逐个封堵"：
# 黑名单的语义是"默认开放" —— 每加一个字段就自动多开一个洞，而且不报错，
# 表现是"提交成功但值没变"。白名单默认拒绝，前端真要加字段时，
# 必须同时改这里（有一处要动，就不会悄无声息地分叉）。
#
# 图层的白名单（``LAYER_FIELDS``）同样在 ``twin/layers.py``；
# 下面这两份是组态图**独有**的（节点/边带像素坐标，GIS 那边没有对应的东西）。
NODE_KEYS = {"id", "type", "label", "x", "y", "w", "h", "src", "diagram_id",
             "binding", "workshop", "seq", "qc_required", "incomplete",
             "machine_count", "machines", "layer_id", "rank"}
EDGE_KEYS = {"id", "type", "source", "target", "src", "diagram_id", "layer_id"}

#: 节点 ``type`` 允许的取值：工序 / 机台池 / 单台机台。
NODE_TYPES = {"step", "machine_pool", "machine"}
#: 边的 ``type``：物料流（工序之间）与分派（工序 → 机台）。
EDGE_TYPES = {"material", "assign"}
#: ``src`` = 这个元素从哪来。前端手工加的元素用 ``manual``：
#: "派生"和"人画的"混成一个值的话，重新生成时**分不清哪些该保留、哪些该重算**。
SRC_VALUES = {"from_route", "derived", "manual"}

#: 坐标范围（像素）。±100000 足够画一条几百道工序的长链，同时又挡住
#: 前端把 NaN/Infinity/1e30 之类的值写进来 —— 那种值会让 SVG/DOM 布局整个塌掉。
COORD_LIMIT = 100000
#: 单个节点的宽高范围（像素）：0 宽高会让节点在界面上"存在但看不见"。
SIZE_LIMIT = 10000

ID_MAX = 64
LABEL_MAX = 128


def _fail(message):
    """统一把校验失败包成 ``{"process": [...]}``。

    为什么包成字典而不是直接抛字符串：
    DRF 会把 ``ValidationError("...")`` 渲染成 ``["..."]``，前端只知道"有个错"；
    包上 ``process`` 这个键之后，响应体是 ``{"process": ["组态图…"]}``，
    前端可以直接把这条错误标在组态图那块 UI 上，而不是笼统弹一句
    "文档结构不合法" —— 后者会让人去查 3D 画布，方向完全错了。
    """
    raise ValidationError({"process": message})


def _is_int(value):
    """严格的整数判断：``True`` 是 ``bool``（``int`` 的子类）但**不是**整数。

    不排除 bool 的话，前端传 ``"visible": true`` 能被当成 1 塞进 ``seq``。
    """
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value, low, high, label):
    """非空字符串校验（去首尾空白），返回规范化后的值。"""
    if not isinstance(value, str):
        _fail(f"组态图中{label}须为字符串")
    value = value.strip()
    if not low <= len(value) <= high:
        _fail(f"组态图中{label}长度须为 {low}～{high} 字，当前 {len(value)} 字")
    return value


def _ident(value, label):
    """标识类字段（id / layer_id）：非空、≤64 字、不含空白。

    允许 ``:`` 与 ``.``：池节点 id 是 ``"pool:fabric"``，图层 id 是 UUID 或
    ``"default"``。不允许空白与引号，因为它们会破坏前端按 id 拼的 selector。
    """
    value = _text(value, 1, ID_MAX, label)
    if any(ch.isspace() or ch in "\"'<>&" for ch in value):
        _fail(f"组态图中{label}不能包含空白或引号等特殊字符（收到 {value!r}）")
    return value


def validate_process(value):
    """校验 ``document['process']`` 并返回规范化后的副本。

    期望的形状（与生成接口 ``mdm/views.py::route_config_graph`` 的返回对应）::

        {"layers":   [{"id": "default", "name": "默认", "visible": true,
                       "locked": false, "audience": true, "opacity": 1}],
         "elements": {"nodes": [{"id": "s11", "type": "step", "x": 0, "y": 0,
                                 "diagram_id": "RT-BAG-01", ...}],
                      "edges": [{"id": "e-s11-s12", "type": "material",
                                 "source": "s11", "target": "s12",
                                 "diagram_id": "RT-BAG-01"}]}}

    返回的是 ``copy.deepcopy`` 之后的规范化副本，**不是原对象**：
    ``validate_document`` 会把返回值直接写进 ``draft.document``，
    如果和入参共享引用，后续任何一处就地修改都会污染调用方手里的那份
    （GIS 那边的 ``validate_gis`` 也是同样的做法，保持一致）。
    """
    if not isinstance(value, dict):
        _fail("组态图配置须为对象（{}）")
    unknown = set(value) - {"layers", "elements"}
    if unknown:
        _fail(f"组态图配置包含未知字段 {sorted(unknown)}；只支持 layers / elements")

    # 图层规则在 ``twin/layers.py``（与 GIS 共用）：这里只负责告诉它
    # "出错时挂在 process 这个键上"（前端据此高亮组态图那块 UI），
    # 以及"空 layers 补哪一层"（组态图补 id=``default``，GIS 补的是另一个 id）。
    # ``ident_re`` 不给：组态图的图层 id 只是元素挂靠的分组名，可读 id 就够，
    # 不要求 32 位十六进制串（GIS 那边要求，因为它的 id 还要当底图校准的键）。
    layers = validate_layers(value.get("layers"), where="process",
                             default_layer=DEFAULT_LAYER)
    layer_ids = {layer["id"] for layer in layers}

    elements = value.get("elements")
    if elements is None:
        elements = {}
    if not isinstance(elements, dict):
        _fail("组态图的 elements 须为对象（含 nodes / edges）")
    unknown = set(elements) - {"nodes", "edges"}
    if unknown:
        _fail(f"组态图 elements 包含未知字段 {sorted(unknown)}；只支持 nodes / edges")

    nodes = _validate_nodes(elements.get("nodes"), layer_ids)
    edges = _validate_edges(elements.get("edges"), layer_ids)
    return {"layers": layers, "elements": {"nodes": nodes, "edges": edges}}


# ---------------------------------------------------------------- 图层
def _require_diagram_id(element):
    """每个元素必须带非空 ``diagram_id``（≤64 字），且是**路线编码**。

    为什么是"逐元素必填"而不是"文档级记一个"：
    一个场景里可以并存多张组态图（多条路线的骨架拼在同一个画面）。
    前端按 ``diagram_id`` 做"只看这条路线 / 只重算这条路线"。
    元素上没有它，就只能靠猜 id 前缀 —— 而 id 形如 ``s11`` / ``m3``，
    里面**没有任何路线信息**，于是"重新生成路线 A"会把路线 B 的节点当孤儿删掉。

    报错文案里直接写"应为路线编码"：写作的人看到这句话就知道该填什么，
    而不是去猜一个自增主键或 UUID。
    """
    value = element.get("diagram_id")
    if not isinstance(value, str) or not value.strip():
        _fail("组态元素缺少 diagram_id（应为路线编码）")
    element["diagram_id"] = _text(value, 1, ID_MAX, "diagram_id")


# ---------------------------------------------------------------- 图层
# ⚠ 图层的校验**不在这里**，在 ``twin/layers.py::validate_layers``（与 GIS 共用一份）。
#
# 为什么在这里留这段注释而不是留一个空函数：改字段的人第一反应是来 process.py
# 找图层规则，找不到时最容易发生的动作是"在这里再写一份"—— 那就又分叉了。
# 共用的是"没有单位"的东西（显隐 / 锁定 / 观众可见 / 不透明度）；
# **不**把 gis 与 process 整个合并，是因为坐标单位差着数量级
# （米制 ±10000 米 vs 像素 ±100000），混在一起改一个限值会顺手影响另一个。
# ---------------------------------------------------------------- 节点
def _validate_nodes(raw, layer_ids):
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        _fail("组态图 elements.nodes 须为数组")
    if len(raw) > MAX_NODES:
        _fail(f"组态图节点数 {len(raw)} 超过上限 {MAX_NODES}"
              f"（与 3D 画布的 256 配额独立计数）")
    nodes, seen = [], set()
    for raw_node in raw:
        node = _validate_node(raw_node, layer_ids)
        if node["id"] in seen:
            _fail(f"组态图节点 id 重复：{node['id']}"
                  f"（id 是前端保存位置时的对应依据，不允许重复）")
        seen.add(node["id"])
        nodes.append(node)
    return nodes


def _validate_node(raw, layer_ids):
    if not isinstance(raw, dict):
        _fail("组态图节点须为对象")
    unknown = set(raw) - NODE_KEYS
    if unknown:
        _fail(f"组态图节点包含未知字段 {sorted(unknown)}")
    node = copy.deepcopy(raw)
    node["id"] = _ident(node.get("id"), "节点 id")

    # diagram_id：这张元素属于**哪条路线**的组态图（必填，理由见 _require_diagram_id）。
    _require_diagram_id(node)

    for key in ("type", "src"):
        if key in node and node[key] is not None:
            allowed = NODE_TYPES if key == "type" else SRC_VALUES
            if node[key] not in allowed:
                _fail(f"组态图节点的 {key} 取值 {node[key]!r} 不支持"
                      f"（可用：{sorted(allowed)}）")

    if "label" in node:
        node["label"] = _text(node["label"], 0, LABEL_MAX, "节点名称")

    for key in ("x", "y"):
        if key in node and not number(node[key], COORD_LIMIT):
            _fail(f"组态图节点的 {key} 须为 ±{COORD_LIMIT} 内的有限数字（单位像素）")
    for key in ("w", "h"):
        if key in node:
            if not number(node[key], SIZE_LIMIT) or node[key] <= 0:
                _fail(f"组态图节点的 {key} 须为 0～{SIZE_LIMIT} 内的正数（单位像素）")

    if "seq" in node and node["seq"] is not None:
        if not _is_int(node["seq"]) or node["seq"] < 0:
            _fail("组态图节点的 seq 须为非负整数")
    # rank = 该工序在**整条路线**上的 0-based 序号（也就是它所在的列号）。
    #
    # 为什么它必须进白名单：生成接口（``mdm/views.py::route_config_graph``）
    # 现在会给每个工序节点带上 ``rank``，而用户拖动位置后**整份节点会原样存回来**
    # （前端按 id 对回节点、只改 x/y）。白名单里没有 rank 的话，
    # 第一次"生成 → 拖动 → 保存"就直接 400，报"未知字段 ['rank']" ——
    # 而前端什么事都没做错。
    #
    # 为什么**不**强制必填：手画的节点、以及升级前存下来的老图里都没有 rank，
    # 它们同样必须能存。有就给成非负整数（列号不可能是负的，也不可能是 1.5）。
    if "rank" in node and node["rank"] is not None:
        if not _is_int(node["rank"]) or node["rank"] < 0:
            _fail("组态图节点的 rank 须为非负整数（该工序在路线上的第几列）")
    for key in ("qc_required", "incomplete"):
        if key in node and node[key] is not None and type(node[key]) is not bool:
            _fail(f"组态图节点的 {key} 须为布尔值")
    if "machine_count" in node and node["machine_count"] is not None:
        if not _is_int(node["machine_count"]) or node["machine_count"] < 0:
            _fail("组态图节点的 machine_count 须为非负整数")
    if "machines" in node and node["machines"] is not None:
        machines = node["machines"]
        if not isinstance(machines, list) or len(machines) > 512:
            _fail("组态图节点的 machines 须为数组，最多 512 个机台编码")
        node["machines"] = [_text(code, 1, ID_MAX, "机台编码") for code in machines]

    if "workshop" in node and node["workshop"] is not None:
        workshop = node["workshop"]
        # 空串是合法值（"未分车间"泳道），非法码则挡掉：
        # 一个不存在的车间码在界面上无处显示，只能变成一个空白泳道。
        if not isinstance(workshop, str) or (workshop and not valid_workshop(workshop)):
            _fail(f"组态图节点的 workshop {workshop!r} 不是合法车间码")

    binding = node.get("binding")
    if binding is not None:
        if not isinstance(binding, dict) or set(binding) != {"kind", "id"}:
            _fail("组态图节点的 binding 须为 {kind, id} 对象")
        if binding["kind"] not in {"step", "machine"}:
            _fail("组态图节点的 binding.kind 只支持 step / machine")
        if not _is_int(binding["id"]):
            _fail("组态图节点的 binding.id 须为整数主键")

    if "layer_id" in node and node["layer_id"] is not None:
        layer_id = _ident(node["layer_id"], "节点图层 id")
        if layer_id not in layer_ids:
            # 指向不存在的图层 = 元素"存进去了但从所有图层里消失"
            _fail(f"组态图节点的 layer_id {layer_id!r} 不存在于 process.layers"
                  f"（当前有 {sorted(layer_ids)}）")
        node["layer_id"] = layer_id
    return node


# ---------------------------------------------------------------- 边
def _validate_edges(raw, layer_ids):
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        _fail("组态图 elements.edges 须为数组")
    if len(raw) > MAX_EDGES:
        _fail(f"组态图连线数 {len(raw)} 超过上限 {MAX_EDGES}")
    edges, seen = [], set()
    for raw_edge in raw:
        edge = _validate_edge(raw_edge, layer_ids)
        if edge["id"] in seen:
            _fail(f"组态图连线 id 重复：{edge['id']}")
        seen.add(edge["id"])
        edges.append(edge)
    return edges


def _validate_edge(raw, layer_ids):
    """校验一条边。

    ⚠ 这里**只校验结构**，不校验 source/target 是否真的存在于 nodes 里。
    为什么不校验：一条边指向不存在的节点，只可能是"前端删了节点却留着边"，
    那本身是前端 bug；而在后端硬拦会让"用户删掉一半节点、先存一下再继续改"
    直接 400，用户看不到一句能照着做的话。渲染层对悬空边有兜底（不画），
    这里的职责是保证 JSON 结构、长度、图层引用是对的。
    """
    if not isinstance(raw, dict):
        _fail("组态图连线须为对象")
    unknown = set(raw) - EDGE_KEYS
    if unknown:
        _fail(f"组态图连线包含未知字段 {sorted(unknown)}")
    edge = copy.deepcopy(raw)
    edge["id"] = _ident(edge.get("id"), "连线 id")
    _require_diagram_id(edge)
    for key in ("source", "target"):
        edge[key] = _ident(edge.get(key), f"连线的 {key}")
    if "type" in edge and edge["type"] is not None and edge["type"] not in EDGE_TYPES:
        _fail(f"组态图连线的 type 取值 {edge['type']!r} 不支持"
              f"（可用：{sorted(EDGE_TYPES)}）")
    if "src" in edge and edge["src"] is not None and edge["src"] not in SRC_VALUES:
        _fail(f"组态图连线的 src 取值 {edge['src']!r} 不支持"
              f"（可用：{sorted(SRC_VALUES)}）")
    if "layer_id" in edge and edge["layer_id"] is not None:
        layer_id = _ident(edge["layer_id"], "连线图层 id")
        if layer_id not in layer_ids:
            _fail(f"组态图连线的 layer_id {layer_id!r} 不存在于 process.layers"
                  f"（当前有 {sorted(layer_ids)}）")
        edge["layer_id"] = layer_id
    return edge
