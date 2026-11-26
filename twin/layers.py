"""图层（layer）契约的**唯一**入口 —— GIS 底图与组态图（process）共用这一份。

为什么要把两套图层校验收成一份
============================
``twin/gis.py`` 与 ``twin/process.py`` 原来各写了一套图层校验，两套规则**本来是同
一回事**：一个图层就是「显隐（visible）/ 锁定（locked）/ 观众可见（audience）」
三个开关加一个不透明度（opacity）。而它们已经分叉过一次 ——

  · ``process`` 的白名单收了 ``audience``（观众模式下图层的可见性）；
  · ``gis`` 的白名单只有 ``{'id','name','visible','locked','opacity'}``，**不收** ``audience``。

后果不是"少一个字段"，而是：**同一份 ``layers`` 数组过两个校验器，一个过、一个 400**。
前端把画布上的图层数组复用到组态图上（或反过来），保存时随机失败。
更糟的是旧 GIS 那句错误信息把"多了个键"和"id 不合法"压成同一句话
（``图层标识须为唯一UUID``）：报错指着 id，而真正的原因是某个键 ——
用户照着提示去改 id，改多少次都不会过。分叉过的规则一定会继续分叉，所以收成一份。

为什么**不**把 ``gis.py`` 与 ``process.py`` 整个合并成一个模块
------------------------------------------------------------
两者的**坐标单位差着数量级**，这是硬事实，不是风格问题：

  · GIS 是本地米制（LOCAL_METERS）：坐标限 ±10000 米（``gis.py::number`` 默认限值）；
  · 组态图是像素（``unit: px``）：一张图的宽度就能到 ±100000 像素（``process.COORD_LIMIT``）。

如果把两套校验塞进同一个函数，改一个坐标限值会**顺手**把另一个也改掉 ——
而它们之间没有任何共同约束（米制的"1 米"和像素的"1 px"不是同一个东西，
换算比例取决于底图校准矩阵，不是常数）。所以：

  · **共用**的部分（图层三开关，纯枚举/布尔/0~1 数字，与单位无关）→ 本模块；
  · **分开**的部分（坐标、节点、边、校准矩阵，全都带单位）→ 各留各的。

一句话：**共用的是"没有单位的东西"，不共用的是"带单位的东西"。**

共用与不共用的**第二刀**：id 形状与默认层 id
============================================
上面那条判据说的是坐标单位。图层里还有一处**必须分开**的东西，写在这里免得下次
又有人想"既然都共用了，就把 id 规则也统一吧"：

* **共用**的是三开关**语义**与**额度**：``visible``/``locked``/``audience`` 的含义、
  严格 bool、``audience`` 缺省跟随 ``visible``、最多 32 层、至少一层未锁、0~1 不透明度；
* **不共用**的是 **id 的形状**与**空列表时补哪一层**：
  · GIS 的图层 id 还要当"底图校准（basemap calibration）的键"用，
    ``document['gis']['basemaps'][i]['layer_id']`` 指向它；而且前端
    （``static/js/scene_gis_shared.js``）里写死了默认层 id
    ``00000000000000000000000000000001``，``layerFor(doc, id)`` 用它给空 ``layer_id`` 兜底。
    所以 GIS 的 id 必须是 32 位十六进制串，且**空列表必须补 id 为
    ``00000000000000000000000000000001`` 的那一层**；
  · 组态图的图层 id 只是"元素挂靠的分组名"，可以是人给的可读 id
    （``default`` / ``layer:annot``），空列表补的是 id 为 ``default`` 的层。

⚠ 这里有一条**踩过就会很难查**的坑：如果两边都补同一个 id（比如都给 ``default``），
那么前端拿到的图层列表里叫 ``default``，而前端自己兜底用的常量是
``00000000000000000000000000000001`` —— **后端说的默认层和前端说的默认层是两个 id，
两边各自都对、合起来对不上**，表现是"节点明明在，按图层查却查不到它"。
所以这两个差异不是"历史遗留"，是**接口契约的一部分**，由调用方通过
``default_layer`` / ``ident_re`` 两个参数显式声明。

返回值约定
==========
``validate_layers`` 返回**规范化后的新 list**（不是原对象）：
  · 键顺序固定为 ``LAYER_FIELDS`` 的顺序（前端按对象序列化后做 diff 时不会因键序抖动）；
  · 缺省值补齐（``visible`` / ``locked`` / ``audience`` / ``opacity``）；
  · 因为返回的是新对象，调用方"就地改返回值"不会污染入参 —— 两份校验器原来都靠
    ``copy.deepcopy`` 保证这件事，这里统一在一次拷贝里完成。

失败一律抛 ``ValidationError({where: [中文原因]})``：``where`` 是调用方给的定位键
（``"process"`` / ``"gis"``）。全局异常处理器（``common/api.py::exception_handler``）
会把它压成一句 ``"process: 图层数 33 超过上限 32"`` —— 前置的键名让前端知道该高亮
哪块 UI，而不是笼统弹一句"文档结构不合法"。

⚠ 本模块**不**做任何与坐标/单位相关的事，也**不**碰 ``document`` 的其它部分。
"""

import copy
import math

from rest_framework.exceptions import ValidationError

#: 图层对象允许的字段 —— **白名单**，顺序即规范化后的键顺序。
#:
#: 为什么用白名单而不是"黑名单逐个封堵"（这是本项目的硬约定）：
#: 黑名单的语义是"默认开放"，每加一个字段就自动多开一个洞，而且**不报错**，
#: 表现是"提交成功但值没变" —— 静默丢弃是最坏的失败方式。
#: 白名单默认拒绝，前端真要加字段时必须同时改这里（只有一处要动，就不会再分叉）。
LAYER_FIELDS = ("id", "name", "visible", "locked", "audience", "opacity")

#: 每个文档最多多少个图层。
#: 32 不是随手取的：图层是"给一个画面分组"的少量维度（建筑/basemap/设备/标注…），
#: 真实项目个位到十几个；32 足够宽松，同时挡住"每加一个元素就 new 一个图层"
#: 这种把图层当元素用的写法 —— 那会让图层列表本身变成不可读的长列表。
MAX_LAYERS = 32

#: ``layers`` 缺省（空数组 / 键缺失）时补的默认层 —— **组态图用的那一份**（id=``default``）。
#:
#: 为什么要补而不是报错：前端在"还没做图层 UI"的阶段保存的 ``layers`` 一定是空数组。
#: 如果"空图层"直接 400，第一次保存就失败，而且报的是一个和它实际做的事（存一张图）
#: 无关的错。补一个 ``default`` 层之后，元素有地方挂、按图层过滤也不会把它们全滤掉。
#:
#: ⚠ 这是**组态图**的默认层，不是 GIS 的：GIS 的默认层 id 必须是
#: ``00000000000000000000000000000001``（与前端 ``scene_gis_shared.js`` 的常量对齐），
#: 定义在 ``twin/gis.py::GIS_DEFAULT_LAYER``，调用时用 ``default_layer=`` 传进来。
#: 两边为什么不能共用一个 id —— 见模块头「id 形状与默认层 id」那一段。
DEFAULT_LAYER = {"id": "default", "name": "默认", "visible": True,
                 "locked": False, "audience": True, "opacity": 1}

#: 图层 id 最大长度。与 ``process.ID_MAX`` / GIS 的 32 位十六进制 UUID 同一量级。
ID_MAX = 64
#: 图层名称最大长度（会显示在图层列表里，太长会把面板撑开）。
NAME_MAX = 64


def _fail(where, message):
    """统一把失败包成 ``{where: [原因]}`` 抛出。

    注意原因放在**列表**里而不是裸字符串：DRF 把 ``{"process": "…"}`` 渲染成
    ``{"process": "…"}``、把 ``{"process": ["…"]}`` 渲染成 ``{"process": ["…"]}``，
    两种形状前端都要写分支去兜。这里固定用列表，路径只有一条。
    """
    raise ValidationError({where: [message]})


def _is_number(value, limit):
    """严格的有限数字判断（``bool`` 不算数字）。

    为什么专门排除 ``bool``：``True`` 是 ``int`` 的子类，``type(True) in (int, float)``
    为假（``type`` 是精确判断），所以这里的写法天然把 ``True`` 挡掉了 ——
    但反过来，如果有人把它改成 ``isinstance``，``"opacity": true`` 就会被当成 1。
    ``isfinite`` 挡的是 ``NaN`` / ``Infinity``：它们过得了 JSON 编码器，
    进了库之后会让前端任何一次 ``toFixed`` / 布局计算变成 ``NaN``，整块 UI 塌掉。
    """
    return type(value) in (int, float) and math.isfinite(value) and abs(value) <= limit


def _text(value, field, position, where, *, low, high, hint=""):
    """字符串字段校验（去首尾空白），返回规范化后的值。"""
    if not isinstance(value, str):
        _fail(where, f"第 {position} 个图层的 {field} 须为字符串，"
                     f"收到 {value!r}（{type(value).__name__}）")
    value = value.strip()
    if not low <= len(value) <= high:
        _fail(where, f"第 {position} 个图层的 {field} 长度须为 {low}～{high} 字，"
                     f"当前 {len(value)} 字{hint}")
    return value


def _ident(value, position, where, ident_re=None):
    """图层 id：必填、≤64 字、不含空白与引号等会破坏选择器的字符。

    允许 ``:`` 与 ``.``：图层 id 可能是 UUID 十六进制串，也可能是人给的可读 id
    （``"default"`` / ``"layer:basemap"``）。不允许空白与 ``"'<>&``：
    前端会按 id 拼 DOM selector（``#layer-<id>``）与 class，
    带引号/尖括号的 id 会让它要么拼出一个非法选择器、要么拼出一个注入点。

    ``ident_re``（可选，编译好的正则）：调用方**额外**要求的 id 形状。
    GIS 会传 ``^[a-f0-9]{32}$`` —— 它的图层 id 还要当底图校准的键用，
    形状不对的 id 会让"按图层找底图"静默失配，所以必须在这里挡住。
    组态图不传（``None``），它的 id 只是分组名，可读性优先。

    ⚠ 这一层失败必须**指着 id 说**，不能并到"包含未知字段"那句话里：
    旧 GIS 把"多了个键"和"id 不合法"压成一句 ``图层标识须为唯一UUID``，
    于是用户看着提示去改 id，改多少次都不会过（真正的原因是某个键）。
    """
    value = _text(value, "id", position, where, low=1, high=ID_MAX,
                  hint="（id 是元素挂靠图层的依据，不能为空）")
    if any(ch.isspace() or ch in "\"'<>&" for ch in value):
        _fail(where, f"第 {position} 个图层的 id 不能包含空白或引号等特殊字符"
                     f"（收到 {value!r}）")
    # 形状约定（调用方给的）：报错里带上正则原文，用户一眼能看出"该长什么样"
    if ident_re is not None and not ident_re.fullmatch(value):
        _fail(where, f"第 {position} 个图层的 id 不符合约定格式 "
                     f"{ident_re.pattern}（收到 {value!r}）")
    return value


def _bool_field(raw, key, position, where, default):
    """布尔字段：**只认真正的 bool**。

    为什么 ``1`` / ``0`` / ``"true"`` 都不算：JSON 里它们都是合法值，
    但语义上是不确定的（``"false"`` 是非空字符串，在很多语言里为真）。
    一旦允许隐式转换，前端把 ``visible`` 写成 ``"false"`` 时图层会**照样显示** ——
    这个 bug 的表现是"开关按钮点了没反应"，排查成本极高。
    所以这里用 ``type(...) is not bool``（精确类型），把整数与字符串全部挡掉。
    """
    value = raw.get(key, default)
    if type(value) is not bool:
        _fail(where, f"第 {position} 个图层的 {key} 须为布尔值 true/false，"
                     f"收到 {value!r}（{type(value).__name__}）")
    return value


def _validate_one(raw, position, seen, where, ident_re=None):
    """校验单个图层，返回规范化后的新 dict（键顺序 = ``LAYER_FIELDS``）。"""
    if not isinstance(raw, dict):
        _fail(where, f"第 {position} 个图层须为对象（{{}}），"
                     f"收到 {raw!r}（{type(raw).__name__}）")

    # 白名单：多一个键就报，**并且把那个键名报出来**。
    # 只报"包含未知字段"而不报是哪个，用户就得自己数 JSON 里的键
    # （组态图的图层还会被前端整体存一份，肉眼比对两个对象非常容易看漏）。
    unknown = sorted(set(raw) - set(LAYER_FIELDS))
    if unknown:
        _fail(where, f"第 {position} 个图层包含未知字段 {unknown}；"
                     f"图层只支持 {list(LAYER_FIELDS)}")

    layer = {}
    layer["id"] = _ident(raw.get("id"), position, where, ident_re)
    if layer["id"] in seen:
        _fail(where, f"图层 id 重复：{layer['id']!r}"
                     f"（元素按 id 挂靠图层，重复 id 会让元素随机落到其中一个上）")
    seen.add(layer["id"])

    layer["name"] = _text(raw.get("name", ""), "name", position, where,
                          low=1, high=NAME_MAX,
                          hint="（图层名会显示在图层列表里，不允许为空）")
    layer["visible"] = _bool_field(raw, "visible", position, where, True)
    layer["locked"] = _bool_field(raw, "locked", position, where, False)

    # audience（观众可见）的缺省值**跟随 visible**，而不是恒 True。
    #
    # 为什么不是恒 True：本轮之前存下来的老数据都没有这个键。如果缺省恒 True，
    # 升级后"编辑态隐藏了的图层"会**凭空出现在观众大屏上**，而没有任何人改过它 ——
    # 用户看到的现象是"我在编辑端明明关掉了，大屏上还在"，于是去点那个本来就是关的开关。
    # 反过来，"没写 audience 的图层，编辑态看得见 → 观众也该看得见"是唯一说得通的默认：
    # 一个没人动过的图层，编辑端与观众端应该长得一样。
    # 注意显式给了 ``audience`` 就**照它**，不跟随 visible —— 那是用户的明确选择
    # （典型场景：给调试用的标注层，"我能看见、观众别看见"）。
    if "audience" in raw:
        layer["audience"] = _bool_field(raw, "audience", position, where, True)
    else:
        layer["audience"] = layer["visible"]

    # opacity（不透明度）：0~1 的有限数字，缺省 1（完全不透明）。
    # 不做百分比换算（不认 0~100）：两套刻度并存时，前端传 100 会变成"1 万% 不透明"，
    # 而界面上看起来只是"没生效"。
    opacity = raw.get("opacity", 1)
    if not _is_number(opacity, 1) or opacity < 0:
        _fail(where, f"第 {position} 个图层的 opacity 须为 0～1 之间的数字"
                     f"（1 = 不透明），收到 {opacity!r}")
    layer["opacity"] = opacity
    return layer


def validate_layers(raw, *, where, default_layer=None, ident_re=None):
    """校验图层列表并返回**规范化后的新 list**。

    参数
    ----
    raw : 前端传来的 ``layers`` 值（``list`` / ``None`` / 别的什么）
    where : 出错时挂在哪个键上（``"process"`` / ``"gis"``）。
        **必须显式传**（关键字参数），因为默认值只能有一个，
        而"这条错误该高亮画布还是组态图"是调用方才知道的事。
    default_layer : 空列表 / 键缺失时补的那一层，缺省用模块级 ``DEFAULT_LAYER``
        （组态图用的 id=``default``）。**GIS 必须显式传自己的那一份**
        （``twin/gis.py::GIS_DEFAULT_LAYER``，id 为 32 位十六进制串）——
        两边默认层 id 不同是契约的一部分，理由见模块头
        「id 形状与默认层 id」。
        传进来的这一层会**走与用户数据完全相同的校验**（含 ``ident_re``），
        所以"默认层自己不合规"不会变成"存一次成功、第二次 400"。
    ident_re : 可选的 id 形状约定（编译好的正则，用 ``fullmatch`` 匹配）。
        ``None`` = 只禁空白/引号等危险字符；GIS 传 ``^[a-f0-9]{32}$``。

    规则（顺序即报错优先级，先报的更容易被用户看懂）
    ------------------------------------------------
    a. 不是 list → 失败；长度 > ``MAX_LAYERS`` → 失败（文案带实际数与上限）
    b. 每层必须是 dict；键 ⊆ ``LAYER_FIELDS``（多一个键就报，并报出键名）
    c. ``id`` 必填、字符串、≤64、层内唯一、满足 ``ident_re``（若给）
    d. ``visible`` / ``locked`` 必须是真 bool（``1``、``"true"`` 都不算）
    e. ``audience`` 必须是真 bool，**缺省跟随 ``visible``**（理由见 ``_validate_one``）
    f. ``opacity`` 是 0~1 的有限数字，缺省 1
    g. 空 list / 键缺失 → 补 ``[default_layer]``
    h. 至少要有一层 ``locked=false``
    """
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        _fail(where, f"图层配置须为数组（[{{}}, …]），收到 {raw!r}"
                     f"（{type(raw).__name__}）")
    if len(raw) > MAX_LAYERS:
        _fail(where, f"图层数 {len(raw)} 超过上限 {MAX_LAYERS}")

    layers, seen = [], set()
    for position, raw_layer in enumerate(raw, start=1):
        layers.append(_validate_one(raw_layer, position, seen, where, ident_re))

    # 规则 g：空数组补默认层（理由见 DEFAULT_LAYER 的注释）。
    #
    # 补进来的这一层**也要过一遍校验**（同一个 _validate_one）：
    # 默认层是程序给的常量，但它同样会被写进库、下次再被读回来校验。
    # 如果常量本身不合规（比如 id 与 ident_re 不符），症状是"第一次保存成功、
    # 之后每次保存都 400，而用户什么都没改" —— 那种 bug 极难定位，
    # 所以在这里就让程序自己先撞一次墙，而不是留给用户。
    if not layers:
        default_layer = DEFAULT_LAYER if default_layer is None else default_layer
        layers = [_validate_one(copy.deepcopy(default_layer), 1, set(),
                               where, ident_re)]

    # 规则 h：至少留一个**未锁定**的图层。
    #
    # 为什么这条必须是硬错误，而不是"就让用户自己解开"：
    # 图层一旦全部 locked，编辑端所有元素都不可选、不可拖、不可删 ——
    # 界面看起来完全正常（元素都在），只是"点了没反应"。
    # 用户没有任何提示可循，只能去猜"是不是权限问题 / 是不是浏览器卡了"。
    # 在保存这一道拦下来，错误信息直接说清"解锁一个图层再存"，成本最低。
    # 注意这项检查**不针对某一层的单条数据**，而是整组数据的状态，
    # 所以它放在循环之外 —— 放在循环里就只能报"第 N 层锁了"，而那并不是错。
    if not any(not layer["locked"] for layer in layers):
        _fail(where, f"图层全部处于锁定（locked=true）状态（共 {len(layers)} 个）："
                     f"整张图将没有任何图层可以编辑；请至少保留一个未锁定的图层")
    return layers
