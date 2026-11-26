"""A05 · 机台平面坐标的**保存校验** —— 全项目只有这一份判据。

为什么单独一个模块，而不是写在后台表单里
----------------------------------------
后台表单（`dashboard/admin.py::MachineAdmin`）与将来的批量导入命令（A07）
必须用**同一份**判据。两份判据一定会漂移，而漂移**不会报错**：
后台拦住了、导入放过去了，于是库里出现一批"表单上根本不可能提交出来的值"，
等到图上画到墙外面才有人发现——而那时已经没人记得是哪次导入放进来的。

因此本模块刻意**不 import Django 表单、不 import messages**：
它只返回 `(field, reason, severity)` 三元组，"怎么显示"完全交给调用方——

| 调用方 | blocking 怎么显示 | warning 怎么显示 |
|---|---|---|
| 后台表单 | 归到字段的红色错误（能归字段必须归字段） | `messages.warning` 逐条，保存照常成功 |
| 导入命令（A07） | 拒绝该行、报行号+机台编码 | 写进输出，仍然写库 |

好处是它可以用"一个有六个属性的假对象"直接单测，既不用登录后台、
也不用造出 130 台机台。

阻断 4 条 / 警告 5 条 —— 级别不许改，理由写在这里
-------------------------------------------------
判据只有一句：**这条数据一旦存进库，会不会让"图上画错了"这件事再也发现不了？**

阻断（存进去就等于撒谎，且事后无从核对）：
  1. 有坐标却没归属区域 —— 坐标没有参照系。`x=12000` 可能是 A 车间的 12000，
     也可能是 B 车间的；这类行在图上要么画错、要么被静默跳过。
  2. 半个坐标（只有 X 没有 Y）—— 渲染层只能把缺的那个当 0 或干脆不画，
     补出来的位置是编的，而它长得和真坐标一模一样（都是整数）。
  5. 负坐标 —— 原点在区域左上角，负值必然在区域外，一定是录入错误。
  6. 区域尺寸 <= 0 —— 参照系本身是坏的，此时"越界/不越界"算不出来。
  9. 朝向不在 0/90/180/270 —— 组态图只支持四向；其他角度要么被忽略、
     要么画成和 CAD 对不上的斜块，而且**不会报错**。

警告（存进去，但留痕给下一个看的人）：
  3. 越界   4. 同区重叠   7. 占地为 0/空   8. 坐标改了但来源仍标"图纸/实测"

**为什么越界和重叠只是警告**——这是本模块最重要的一个取舍：
现场真实存在"车间扩过、图纸尺寸没同步"（机台确实伸出去半米）、
"两台设备的占地格心挨太近"（本项目 125 台坐标就是按网格生成的）。
一旦设成阻断，现场唯一的出路就是**把 X 改成一个"图上好看"的假值**，
而假值比越界值难发现一百倍：越界还能被肉眼在图上看见，假值看起来完全正常。
同理，占地为 0 是"还没量深度"，比随便编一个 800×800 更诚实。

一句话记法：**阻断只给"没法判断"的情形；能判断但可能不准的，一律存下来 + 警告 + 留痕。**

规则 8 为什么**不自动**把 pos_src 降级
-------------------------------------
`pos_src` 回答的是"这条坐标可不可信"。人可能只是修个笔误（12000 → 1200），
自动把它从 `field` 降成 `none`，等于让"实测"这个属性**悄悄消失**，
而且事后没有任何痕迹能证明它曾经是实测值。所以只警告、由人决定改不改：
主动改 `pos_src` 是人的决策，程序替他改是数据损坏。
"""

from __future__ import annotations

#: 级别字符串：**不要**在别处另写 `"blocking"` 字面量，拼错了不报错。
BLOCKING = "blocking"
WARNING = "warning"

#: 组态图支持的四个朝向（和 `Machine.pos_rot` 的 choices 一致）。
ALLOWED_ROTATIONS = (0, 90, 180, 270)

#: **人工权威来源**：图纸解析 / 现场实测。这两个值是"这条坐标可以当真值用"。
#:
#: 刻意写成字面量而不是 `from mdm.models import PosSource`：
#:   · 本模块要能被"没有 app registry"的纯单测导入（`import` 模型会连带初始化 ORM）；
#:   · 更重要：判据不该依赖一个"别人正在改"的枚举，枚举增删值不该改变校验语义。
#: 代价是它与 `PosSource.trusted()` 是两份字面量 —— 所以
#: `mdm/tests_pos_validation.py::test_trusted_sources_match_model` 会断言两边相等，
#: 一旦哪天有人改了 `trusted()`，那条测试立刻红，不会静默分叉。
TRUSTED_SOURCES = frozenset({"cad", "field"})

#: 字段名 → 操作员看得懂的中文标签。后台把它拼进消息，
#: 因为 `pos_x` 这种名字对车间的人是噪音（"平面X"才对得上他眼前的表格）。
FIELD_LABELS = {
    "space_zone": "所属区域",
    "pos_x": "平面X",
    "pos_y": "平面Y",
    "pos_w": "占地宽",
    "pos_h": "占地深",
    "pos_rot": "朝向",
    "pos_src": "坐标来源",
    "": "机台坐标",
}

#: 参与"坐标是否变过"比较的字段（规则 8）。`pos_src` 不在这里：
#: 它变没变是**判据的另一半**，不是被比较的坐标。
GEOMETRY_FIELDS = ("pos_x", "pos_y", "pos_w", "pos_h", "pos_rot")


class PosProblem(tuple):
    """一条问题：`(field, reason, severity)`。

    为什么不用 dataclass / NamedTuple 而用 tuple 子类：
    调用方（表单、命令、将来的接口）可以直接 `for field, reason, sev in problems`
    解包，不需要改任何一行；同时 `.field / .reason / .severity` 也能读，
    读代码的人不必记住三元组的顺序（顺序记错了不会报错，只会把级别和原因对调）。
    """

    __slots__ = ()

    def __new__(cls, field: str, reason: str, severity: str):
        return super().__new__(cls, (field, reason, severity))

    @property
    def field(self) -> str:
        return self[0]

    @property
    def reason(self) -> str:
        return self[1]

    @property
    def severity(self) -> str:
        return self[2]

    @property
    def is_blocking(self) -> bool:
        return self[2] == BLOCKING


# ==================== 对外入口 ====================
def validate_pos(machine_like, zone=None, old=None, others=None):
    """校验一台机台的平面坐标，返回 `[PosProblem, ...]`，空列表 = 通过。

    :param machine_like: `Machine` 实例，或任何有
        `pos_x/pos_y/pos_w/pos_h/pos_rot/pos_src/space_zone` 属性的对象。
        允许传假对象是刻意的：纯单测不该为了测一条判据去建库。
    :param zone: 本次**将要**保存到的 `SpaceZone`（`None` 表示没有归属）。
        不传时回落到 `machine_like.space_zone`（懒外键，会查一次库）。
        为什么要有显式参数：后台表单里"选中的区域"还在 `cleaned_data` 里，
        此时 `instance` 上还是**旧**区域——拿旧区域算越界会算出错误的警告。
    :param old: 改动**前**的对象（后台表单传 `self.instance` 的数据库原值）。
        只有规则 8 需要它；`None` = 新增，此时"坐标变了"无从谈起，规则 8 不判。
    :param others: 同区其他机台（规则 4 用）。不传则按 `zone` 查库。
        传参是为了让规则 4 也能用假对象测——否则一测重叠就得先建三张表。
    :return: 列表顺序固定：**阻断在前、警告在后**，同一级别内按规则编号升序。
        排序不是为了好看：后台把阻断渲染成字段红框、把警告变成消息条，
        两类混在一起时，操作员会以为"红框那格改完就没事了"，而警告被吞掉。
    """
    problems = []

    # `zone` 传 None 时回落到对象自己的外键：这样"命令里忘了传 zone"不会
    # 变成"区域相关的三条规则静默失效"——那是最坏的失败方式（看起来校验过了）。
    if zone is None:
        zone = getattr(machine_like, "space_zone", None)

    x = getattr(machine_like, "pos_x", None)
    y = getattr(machine_like, "pos_y", None)
    w = getattr(machine_like, "pos_w", None)
    h = getattr(machine_like, "pos_h", None)
    rot = getattr(machine_like, "pos_rot", None)
    src = getattr(machine_like, "pos_src", None)
    has_zone = zone is not None
    # "有没有被布点"：X/Y 任一非空。注意它**不等于**"坐标合法"（半个坐标也算布点了，
    # 规则 2 会拦住），这里只用来决定"要不要判占地退化"这类与图元有关的规则。
    placed = x is not None or y is not None

    # ---------- 规则 1：有坐标但没有归属区域（阻断） ----------
    if x is not None and not has_zone:
        problems.append(PosProblem(
            "space_zone",
            "填了平面X 却没有归属区域：坐标没有参照系，"
            "同一个 12000 在不同车间指的是不同位置。请先选「所属区域」。",
            BLOCKING))

    # ---------- 规则 2：半个坐标（阻断） ----------
    # field 指向**缺的那个**：操作员看到红框正好在空格子上，不用回头找。
    if x is None and y is not None:
        problems.append(PosProblem(
            "pos_x",
            f"只填了平面Y（{y}）、没填平面X：这是半个坐标，"
            "画图时只能把 X 当 0 —— 那个位置是编出来的，不是量出来的。",
            BLOCKING))
    if y is None and x is not None:
        problems.append(PosProblem(
            "pos_y",
            f"只填了平面X（{x}）、没填平面Y：这是半个坐标，"
            "画图时只能把 Y 当 0 —— 那个位置是编出来的，不是量出来的。",
            BLOCKING))

    # ---------- 规则 5：负坐标（阻断） ----------
    if x is not None and x < 0:
        problems.append(PosProblem(
            "pos_x",
            f"平面X 是负数（{x}）：原点是区域的左上角，向右为正，"
            "负值画出来一定在区域外面，属于录入错误（是不是漏了负号/多敲了负号？）。",
            BLOCKING))
    if y is not None and y < 0:
        problems.append(PosProblem(
            "pos_y",
            f"平面Y 是负数（{y}）：原点是区域的左上角，向下为正，"
            "负值画出来一定在区域外面，属于录入错误。",
            BLOCKING))

    # ---------- 规则 6：区域尺寸异常（阻断） ----------
    # 放在越界判断**之前**：宽 0 时 `x + w > 0` 恒真，会一次性刷出两条无意义的越界警告，
    # 把真正的问题（区域尺寸坏了）淹掉。
    if has_zone and (zone.w is None or zone.h is None
                     or zone.w <= 0 or zone.h <= 0):
        problems.append(PosProblem(
            "space_zone",
            f"区域「{_zone_label(zone)}」的尺寸异常：宽 {zone.w}、深 {zone.h}。"
            "区域尺寸是所有机台坐标的参照系，参照系坏了就无从判断任何坐标对不对；"
            "请先修区域的宽/深，再布点。",
            BLOCKING))

    # ---------- 规则 9：朝向不在四向里（阻断） ----------
    # `None` 放过：`Machine.pos_rot` 是非空字段（默认 0），None 只可能来自
    # 调用方往假对象里漏填了一个属性 —— 为此拦下会变成误报。
    if rot is not None and rot not in ALLOWED_ROTATIONS:
        problems.append(PosProblem(
            "pos_rot",
            f"朝向 {rot}° 不是 0/90/180/270 之一：组态图只支持四向，"
            "其他角度要么被忽略、要么画成和图纸对不上的斜块，而且不会报错。",
            BLOCKING))

    # ---------- 规则 3：越出区域（警告） ----------
    # 只在"区域尺寸正常"时判：否则 `x + w > 0` 恒真，警告全是噪音。
    zone_ok = has_zone and zone.w is not None and zone.h is not None \
        and zone.w > 0 and zone.h > 0
    if zone_ok and x is not None and w is not None and x + w > zone.w:
        problems.append(PosProblem(
            "pos_x",
            f"右边界越出区域：X {x} + 占地宽 {w} = {x + w} > 区域宽 {zone.w}"
            f"（超出 {x + w - zone.w}mm）。已保存，但请核对是图纸/区域尺寸没同步，"
            "还是 X 填错了。",
            WARNING))
    if zone_ok and y is not None and h is not None and y + h > zone.h:
        problems.append(PosProblem(
            "pos_y",
            f"下边界越出区域：Y {y} + 占地深 {h} = {y + h} > 区域深 {zone.h}"
            f"（超出 {y + h - zone.h}mm）。已保存，但请核对是图纸/区域尺寸没同步，"
            "还是 Y 填错了。",
            WARNING))

    # ---------- 规则 4：同区机台占地重叠（警告） ----------
    # 需要**完整**的矩形才能判：缺任一项时重叠算不出来，此时不报（规则 7 已经在报缺项了）。
    # 贴边不算重叠（`<` 不是 `<=`）：机台挨着摆、共用一条边是常态，
    # 若算重叠，网格布点出来的 125 台会刷出几百条"重叠"，警告立刻被无视。
    me = _footprint(x, y, w, h)
    if zone_ok and me is not None:
        if others is None:
            others = _machines_in_zone(zone, exclude_pk=getattr(machine_like, "pk", None))
        my_pk = getattr(machine_like, "pk", None)
        for other in others:
            # **自己不算跟自己重叠**。查库分支已经用 `exclude(pk=...)` 排掉了自己，
            # 这里是给"调用方直接把整个 queryset 传进来"兜底 ——
            # 忘掉一次 exclude，症状是**每台机台都报一条重叠**，
            # 而那条警告看起来完全正常（坐标确实一样），没人会想到是"自己跟自己"。
            other_pk = getattr(other, "pk", None)
            if my_pk and other_pk and my_pk == other_pk:
                continue
            box = _footprint(getattr(other, "pos_x", None), getattr(other, "pos_y", None),
                             getattr(other, "pos_w", None), getattr(other, "pos_h", None))
            if box is None or not _overlaps(me, box):
                continue
            # 必须**点名**冲突机台编码：只说"有重叠"没有用，
            # 人得知道跟谁重了才能去现场挪哪一台。
            problems.append(PosProblem(
                "pos_x",
                f"与同区机台 [{getattr(other, 'code', '?')}] {getattr(other, 'name', '')} "
                f"占地重叠：本台 ({x},{y}) {w}×{h}，对方 "
                f"({getattr(other, 'pos_x', None)},{getattr(other, 'pos_y', None)}) "
                f"{getattr(other, 'pos_w', None)}×{getattr(other, 'pos_h', None)}。"
                "已保存；若两台都确实在那里，请核对尺寸是否漏了一位。",
                WARNING))

    # ---------- 规则 7：占地为 0 / 空（警告） ----------
    # 负宽高也归到这一条：它不是一个"更小的图元"，而是一个反向矩形（x 比右边还靠右），
    # 渲染出来要么看不见、要么画到隔壁去。仍然只警告 —— 现场确实有人用 -1 表示"还没量"，
    # 阻断等于逼他编一个 800。
    if placed:
        if w is None or w <= 0:
            problems.append(PosProblem(
                "pos_w",
                f"占地宽是 {show_value(w)}：图元会退化成一个点（或反向矩形），"
                "图上看起来像没布点。不知道宽就先留着，但也别指望图上能看见它。",
                WARNING))
        if h is None or h <= 0:
            problems.append(PosProblem(
                "pos_h",
                f"占地深是 {show_value(h)}：同上，图元会退化成一个点。",
                WARNING))

    # ---------- 规则 8：坐标改了，来源仍标"图纸/实测"（警告） ----------
    # `old is None` = 新增，"改了坐标"这件事不存在，不判。
    if old is not None:
        old_src = getattr(old, "pos_src", None)
        if old_src in TRUSTED_SOURCES and src == old_src:
            diff = _geometry_diff(old, machine_like)
            if diff:
                problems.append(PosProblem(
                    "pos_src",
                    f"坐标改了（{diff}），但来源仍标为{_src_label(old_src)}。"
                    "来源说的是这条坐标可不可信：手改过的坐标再标成图纸/实测，"
                    "将来 CAD 导入会把它当权威值保护起来、永远不再覆盖。"
                    "是改笔误就保持现状，是重新量的就请一并更新来源。",
                    WARNING))

    return problems


def split_by_severity(problems):
    """把问题拆成 `(阻断列表, 警告列表)`。

    为什么要有这个函数：调用方**总是**要拆（阻断决定能不能保存、警告决定提示几条）。
    让每个调用方各写一次 `[p for p in ps if p[2] == "blocking"]`，
    迟早有人写成 `p[2] = BLOCKING`（赋值）或漏掉一边，而这类手写筛选不会报错。
    """
    blocking = [p for p in problems if p.severity == BLOCKING]
    warnings = [p for p in problems if p.severity == WARNING]
    return blocking, warnings


def format_problem(problem):
    """一条问题 → 一行给人看的中文（`平面X：……`）。

    后台把它拼成 `messages.warning`，A07 导入命令把它拼成输出行 —— 两边同一份格式，
    操作员在后台看到的措辞和导入报告里看到的措辞一致，问问题时不至于各说一套。
    """
    return f"{FIELD_LABELS.get(problem.field, problem.field)}：{problem.reason}"


def show_value(value):
    """字段值 → 给人看的写法（`None` 写成「空」）。

    公开导出是因为后台的"坐标变更日志"（`MachineAdmin.save_model`）也要用它：
    `平面Y 空 → 2000` 好读，`平面Y None → 2000` 会被当成字符串"None"。
    None 的显示方式只能有一处定义，否则日志和警告会出现两种写法。
    """
    return "空" if value is None else value


# ==================== 内部工具 ====================
def _src_label(src):
    """来源值的**业务说法**。不叫 `cad`/`field`：操作员不认识这两个词，
    但他认识"图纸解析"和"现场实测"——而这条警告的全部作用就是让他做决定。"""
    return {"cad": "「图纸解析」", "field": "「现场实测」"}.get(src, f"「{src}」")


def _zone_label(zone):
    """区域的可读名字。

    真模型走 `__str__`（`1#1F · 制袋车间`，一眼知道是哪一层）；
    假对象（纯单测传的 SimpleNamespace）退化到 code ——
    否则消息里会出现 `namespace(code='zero', w=0, h=8000)`，人看不懂。
    """
    if hasattr(zone, "_meta"):          # 真 Django 模型
        return str(zone)
    return getattr(zone, "code", None) or getattr(zone, "name", None) or str(zone)


def _footprint(x, y, w, h):
    """占地矩形 `(x1, y1, x2, y2)`；缺任一必需值（或宽高非正）时返回 `None`。

    这里**不**处理 `pos_rot`（90°/270° 会把宽深对调）。理由：
    规则 3（越界）用的是同一个"宽=X 方向、深=Y 方向"的约定，
    两处必须一致，否则会出现"越界算过了、重叠算不过"的自相矛盾。
    ⚠ 如果将来 CAD 导入把 `pos_w/pos_h` 定义成**旋转前**的尺寸，
    规则 3 和这里必须**一起**改——改一处就会得到一套互相矛盾的判据。
    """
    if None in (x, y, w, h) or w <= 0 or h <= 0:
        return None
    return (x, y, x + w, y + h)


def _overlaps(a, b):
    """两个矩形是否**真正**相交（贴边不算）。

    数学写法就是"两个轴上的投影都重叠"。注意是严格小于：
    左边界的 X 恰好等于对方右边界 → 两台机台共用一条边 → 不算重叠。
    """
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _geometry_diff(old, new):
    """把"哪些坐标字段变了"写成 `平面X 12000→1200、占地宽 800→900`。

    为什么要逐个字段列：只说"坐标变了"没用，人得知道**自己刚才改的是不是笔误**。
    """
    parts = []
    for name in GEOMETRY_FIELDS:
        before = getattr(old, name, None)
        after = getattr(new, name, None)
        if before != after:
            parts.append(f"{FIELD_LABELS.get(name, name)} {show_value(before)}→{show_value(after)}")
    return "、".join(parts)


def _machines_in_zone(zone, exclude_pk=None):
    """同区其他机台（含未布点的，`_footprint` 会自动跳过它们）。

    延迟 `import` 到函数内：
      1. 模块级 import 模型会在 app registry 就绪前触发 ORM 初始化；
      2. 本模块要被"不建库的纯单测"导入，那条路径不该碰模型。
    只查 130 行量级，不做索引优化（见 `mdm/models.py` 里 pos_src 的同款说明）。
    """
    from mdm.models import Machine

    qs = Machine.objects.filter(space_zone=zone)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    return list(qs)
