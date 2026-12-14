"""厂区空间树 / 楼栋指标 —— 数字孪生大屏三级下钻的两个只读端点。

契约：``report/twin_space_api_contract.md``（任务 #2 定稿，本文件是它的实现）
口径：``report/twin_metrics_spec.md``（任务 #3 定稿）

    GET /api/v1/mdm/site/tree/      几何 + 层级 + 权限 + 形态，ETag/304，10 分钟
    GET /api/v1/mdm/site/metrics/   在制/超期工单 + 区级今日报工，no-store，30 秒

## 四条不可动摇的不变式

1. **权限只在 tree 下发一次（``access``）；metrics 永不下发任何权限信息。**
   tree 说"谁能看"，metrics 说"能看的是多少"。这样"接口挂了"永远不会被画成
   "你没权限" —— 这两件事的责任方完全不同（IT vs 权限管理员），画成一样
   会让用户去申请一个他本来就有的权限。

2. **``machine_count`` / ``display_mode`` 不按权限过滤；``access`` /
   ``hidden_zone_count`` / ``visible_machine_count`` 按权限过滤。** 这个不对称
   是刻意的：``display_mode`` 是"这栋楼该按哪种形态画"的结构事实，若它随用户变，
   只授权 bag 的用户看 8# 会得到 0 台机台 → 被判成"机台未录入"，而那栋楼有 33 台。
   **但分母必须过滤** —— ``/mdm/machines/all/`` 自己就是 scoped 的，所以前端
   数出来的台数天然是"可见台数"。只给全量 ``machine_count`` 会让 8# 卡片
   渲染出"运行 0/0"却挂着 ``display_mode:"production"``（除零 + 自相矛盾）。
   于是两个字段并存：``machine_count`` 只喂判定式，``visible_machine_count``
   喂分母，两者相等时前端才能相信卡片。

3. **工单归属锚在 ``Machine.space_zone``，不是 ``SpaceZone.workshop``。**
   一个车间可以声明在多个区（实测 bag 6 个、flexo 3 个、fabric 2 个），
   按声明归并会把同一批工单算到多栋楼 —— 而界面上看起来完全正常。

4. **每一个数只有一个去处。** 工单要么归到某个区、要么进 ``unattributed``；
   报工要么归到某个区、要么进 ``report_today.unattributed_by_unit``、
   要么进 ``report_today.hidden_by_unit``（落在你没权限的区里）。
   这不是洁癖：``Σ各楼栋 == 全厂`` 是唯一能证明"聚合没丢数"的检查，
   少一个去处，两边数字就会开始打脸而且**没人知道差在哪**。

## 为什么不复用 dashboard_summary 的写法

它是「Python 循环 × 每个车间一条 aggregate」（7 个车间 = 7 条 SQL）。
本模块用一条条件聚合，共 5 条 SQL。但**口径没有照抄**：它那个
``Σgood_qty / Σplan_qty`` 跨 4 种计量单位（万个/个/米/卷）求和，实测 1.7%，
物理上无意义。任务 #3 已判定 L1 不出产量类指标，所以这里只出计数。
"""

import hashlib
import json
import logging
from common.dicts import label_of
from common.units import normalize_unit, uom_labels

from collections import Counter, defaultdict

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.models import today
from common.scope import scoped, visible_workshops
from mdm.models import (Building, FloorLevel, Machine, SpaceZone, Uom,
                        ZoneKind)
from mes.models import ReportRecord, WoStatus, WorkOrder

# ``display_mode`` 的三值（任务 #3 §5：判定结果由一个枚举决定，
# 不能散在渲染层做 if —— 它错了不报错，只会让 4# 那栋楼被标成"仓库"）
# 结构变更留痕：服务端无状态，记不了 revision_old → revision_new，
# 所以每次请求打一行，运维对同一 scope 的相邻两行做 diff 即可。
# 起因：有人把机台从一栋改到另一栋，全程没有事件，而大屏数字变了没人能解释。
logger = logging.getLogger(__name__)

MODE_PRODUCTION = "production"
MODE_MACHINE_MISSING = "machine_missing"
MODE_NON_PRODUCTION = "non_production"

ATTRIB_MACHINE = "machine"            # 按机台实测位置归属
ATTRIB_DECLARATION = "declaration"    # 按区域声明归属（该车间在这栋楼无设备）
ATTRIB_NONE = "none"                  # 不归属，进 unattributed 桶


# ==================== 取数（4 条 SQL） ====================
def _load_space():
    """一次拉齐三张空间表 + 机台分组（4 条 SQL，无 N+1）。

    返回 dict：

    * ``per_zone``      —— ``{zone_pk: 机台数}``（**全量**，含无权车间）
    * ``per_zone_shop`` —— ``{zone_pk: {workshop: 台数}}``，只用于 revision
    * ``holding``       —— ``{workshop: {zone_pk, ...}}``，**归属的唯一判据**
    * ``no_zone``       —— 没挂区的机台数（它们不属于任何楼栋，前端也数不到）

    ``holding`` 按**机台的** ``workshop`` 分组，不是 ``SpaceZone.workshop``：
    两者今天 0 处冲突，但语义不同（"机器实际在哪" vs "这个区声明给谁"）。
    """
    buildings = list(Building.objects.all())
    floors = list(FloorLevel.objects.all())
    zones = list(SpaceZone.objects.all())

    per_zone = defaultdict(int)
    per_zone_shop = defaultdict(Counter)
    holding = defaultdict(set)
    no_zone = 0
    for row in (Machine.objects.values("workshop", "space_zone_id")
                .annotate(n=Count("id"))):
        zid = row["space_zone_id"]
        if zid is None:
            no_zone += row["n"]
            continue
        per_zone[zid] += row["n"]
        per_zone_shop[zid][row["workshop"]] += row["n"]
        holding[row["workshop"]].add(zid)
    return {
        "buildings": buildings,
        "floors": floors,
        "zones": zones,
        "per_zone": dict(per_zone),
        "per_zone_shop": {k: dict(v) for k, v in per_zone_shop.items()},
        "holding": holding,
        "no_zone": no_zone,
    }


def _visible_machine_counts():
    """``({zone_pk: 可见台数}, 未挂区的可见台数)`` —— **走 ``scoped()``**。

    为什么不自己按 ``workshop in shops`` 过滤：``/mdm/machines/all/`` 用的是
    ``scoped(Machine, "workshop")``，前端的分母由它算出来。**必须调同一个函数**，
    否则 R0（``workshop=''``）与"空授权集合"这两条边界迟早各写一遍、各错一次 ——
    而错了只会表现为"卡片分母比机台图少 3 台"，没人会怀疑到权限上。
    """
    per_zone = defaultdict(int)
    no_zone = 0
    for row in (scoped(Machine, "workshop").values("space_zone_id")
                .annotate(n=Count("id"))):
        zid = row["space_zone_id"]
        if zid is None:
            no_zone += row["n"]
            continue
        per_zone[zid] += row["n"]
    return dict(per_zone), no_zone


#: 空间自检告警的**元数据**（唯一来源：级别 + 中文短名）。
#:
#: 为什么 severity 必须由产出方定（不是"多一个字段"）
#: ------------------------------------------------
#: 今天 ``declared_without_equipment`` 命中 **10 条**，全部是"机台区声明了车间、
#: 设备还没投产"（``seed_site`` 建了 16 个机台区，``seed_layout`` 只给 6 个车间
#: 布了机）。若它与"区画到楼外"同档：
#:   ① 离线体检命令每天 SystemExit(1) —— **永远红的命令等于没人看的命令**；
#:   ② 墙上给客户看"10 个数据问题" —— 客户参观第一眼就是这句话，而系统没错。
#:
#: 为什么连 ``label`` 也放这里（而不让前端自己写 code→中文）
#: ------------------------------------------------------
#: 前端若自建映射表，就是**第二张表**；新增 code 忘登记时客户屏上会出现
#: 裸英文 ``storage_zone_with_machine``。``label`` 是**标识**不是文案
#: （不写"请联系管理员"这种句子——那种才需要 action/message 和第二个消费方）。
#:
#: 调用方规矩：命令/页面一律 ``from ... import SITE_WARNING_META``，
#: **不许自己写 ``if code in ("zone_overflow", ...)``** —— 那又是一份。
class SiteWarningCodeError(ValueError):
    """code 未登记，或命令专属 code 想从接口下发。

    **为什么不用 ``assert``**：``python -O`` / ``PYTHONOPTIMIZE=1`` 下
    ``assert`` 会被整条剥掉 —— 闸门静默失效、没有日志、没有异常。
    运行时闸门（保护生产行为）必须用显式 ``raise``；
    ``assert`` 只留给测试内部（保护测试自己，而测试不在 ``-O`` 下跑）。
    """


SITE_WARNING_META = {
    # —— error：数据错到会画错/归错，必须修 ——
    "zone_overflow": {"severity": "error", "label": "区域越界", "in_api": True},
    "floor_count_mismatch": {"severity": "error", "label": "层数不符", "in_api": True},
    "storage_zone_with_machine": {"severity": "error", "label": "库区有设备", "in_api": True},
    "workshop_split": {"severity": "error", "label": "车间跨多区", "in_api": True},
    # —— info：规划/施工进度，不是错误 ——
    "declared_without_equipment": {"severity": "info", "label": "已规划未装机", "in_api": True},
    "machine_zone_without_machine": {"severity": "info", "label": "未配车间", "in_api": True},
    # —— 仅离线体检命令产出（``in_api=False``，不进接口）——
    # 名字以 team-lead 的 v1.2 文档为准（`zone_workshop_mismatch` /
    # `asrs_zone_without_params`）：code 是**被断言的字符串**，两处不一致时
    # 反向断言会查一个不存在的名字 —— 全绿，而真码照样漏出去。
    "zone_workshop_mismatch": {"severity": "error", "label": "车间归属不一致", "in_api": False},
    "asrs_zone_without_params": {"severity": "info", "label": "库区缺参数", "in_api": False},
}

#: 全部 code（接口 + 命令）。**唯一真源是 ``SITE_WARNING_META``**。
ALL_WARNING_CODES = frozenset(SITE_WARNING_META)

#: 契约里的"全部 code"（= 8）。保留这个名字给契约/文档引用。
CONTRACT_CODES = ALL_WARNING_CODES

#: ``zone_issues()`` 能产出的 code（区级 4 条）。
ZONE_ISSUE_CODES = frozenset({
    "zone_overflow",
    "declared_without_equipment",
    "machine_zone_without_machine",
    "storage_zone_with_machine",
})

#: 楼栋级（``site_tree`` 在楼栋循环里产出，不由 ``zone_issues`` 产出）。
#: **硬编码列举**，不许用"全集减其他组"算 —— 减法会自动吸收新 code，等式恒真。
BUILDING_ISSUE_CODES = frozenset({
    "floor_count_mismatch",
    "workshop_split",
})

#: 仅离线体检命令产出、**刻意不进接口**的两条。同样硬编码。
COMMAND_ONLY_CODES = frozenset({
    "zone_workshop_mismatch",    # 按 scope 过滤后会静默漏判
    "asrs_zone_without_params",  # 要读 wcs，会让 site_api 反向依赖
})

#: 接口（``site_tree``）能下发的 6 条 = 区级 ∪ 楼栋级。
API_WARNING_CODES = ZONE_ISSUE_CODES | BUILDING_ISSUE_CODES

#: **派生视图，不是第二份真源** —— 唯一真源是 ``SITE_WARNING_META``。
SITE_WARNING_SEVERITY = {c: m["severity"] for c, m in SITE_WARNING_META.items()}

# 分区不变式（由 tests 断言，不靠注释）：
#   CONTRACT_CODES(8) == ZONE ∪ BUILDING ∪ COMMAND_ONLY  且两两不相交
#   API_WARNING_CODES(6) == CONTRACT_CODES - COMMAND_ONLY == {c|in_api}
# 只做并集 → 两组放同一个 code 也能过；只做交集 → 漏一个也能过。


def _warn(code, **ctx):
    """组装一条告警：**级别与中文名都从表里查，不在调用点写**。

    未登记 → ``KeyError``（尽早炸）；``in_api=False`` 的 code 从接口漏出 →
    ``SiteWarningCodeError``。两道闸门都是 ``raise``，不用 ``assert`` ——
    ``-O`` 下 ``assert`` 会被剥掉，闸门会静默变宽。
    """
    meta = SITE_WARNING_META[code]
    if not meta["in_api"]:
        raise SiteWarningCodeError(f"{code} 是命令专属，不许从接口下发")
    return {"code": code, "severity": meta["severity"],
            "label": meta["label"], **ctx}


def zone_issues(zone, machine_count, bounds):
    """**单个区**的数据自检 —— 纯函数：不看权限、不看请求、不查库。

    为什么必须抽出来（A12 体检命令要复用同一份判据）
    ----------------------------------------------
    接口与离线命令各写一遍 if，就是"两套口径"：改了数据后页面说没问题、
    命令说有问题，而**两边都不报错**。所以判据只有这一份，两个出口：

        接口：传 scoped 后的可见区（用户体验：只报你看得见的）
        命令：传 --all 的全部区（运维视角：全都要报）

    **函数内不许知道 scope**：只要它自己判断"这个区该不该看"，就又分叉了。
    调用方负责两件事：① 决定哪些区进来；② 补上下文（building/level/zone）。

    :param zone: SpaceZone 实例（只读 ox/oy/w/h/kind/workshop）
    :param machine_count: 该区机台数（台账数，**不按权限过滤**）
    :param bounds: ``(楼栋 width, 楼栋 depth)``；``None`` = 不判越界
    :return: ``[{"code": ...}, ...]``，**不带上下文**，由调用方补
    """
    out = []
    if bounds is not None:
        max_w, max_d = bounds
        # 区超出楼栋范围：L2 会画到墙外，看起来像渲染 bug，实际是数据错
        if zone.ox + zone.w > max_w or zone.oy + zone.h > max_d:
            out.append({"code": "zone_overflow"})
    # 声明了车间却一台机都没有：可能是没录机台，也可能是车间名填错
    if zone.workshop and machine_count == 0:
        out.append({"code": "declared_without_equipment"})
    # 机台区**没声明车间**（workshop 空）且 0 台机：上面那条管不到它
    # （上面要求 workshop 非空），所以单独补一条 —— **边界必须互斥**：
    # 实测量过："kind=machine 且 0 台"的区今天 10 个，**全部 workshop 非空**
    # → 若这里不加 `not zone.workshop`，同一个区会被报两次（10 条重复），
    # 而墙上"数据问题 N 条"会有一半是重影，用户第二步就不看了。
    if zone.kind == ZoneKind.MACHINE and machine_count == 0 and not zone.workshop:
        out.append({"code": "machine_zone_without_machine"})
    # 非机台区却装了机台（库区/立库区里出现设备）：L3 的图形会与 kind 矛盾
    if zone.kind in (ZoneKind.STORAGE, ZoneKind.ASRS) and machine_count > 0:
        out.append({"code": "storage_zone_with_machine"})
    # 运行时自检：函数里写的 code 必须在 CONTRACT_CODES 里（打错字立刻炸，
    # 而不是悄悄产出一个没人认识、也没人测过的 code）。
    for _i in out:
        if _i["code"] not in CONTRACT_CODES:
            raise SiteWarningCodeError(
                f"zone_issues 产出了未登记的 code：{_i['code']}（请登记到 SITE_WARNING_META）")
    return out


def _revision(space):
    """结构版本 = 空间数据 + 机台分区计数的内容哈希（16 位）。

    为什么不用 ``max(updated_at)``：``FloorLevel`` / ``SpaceZone`` **都没有
    ``updated_at``**（只有 Building 有），改层高、改区域偏移时间戳一点不动；
    加字段是 schema 变更，本轮不允许。内容哈希是无状态方案 —— 任何 worker
    算出来都一样、重启不失效、不需要"改数据时记得清缓存"这种一定会漏的钩子。

    六条约束，每条都对应一种"哈希永远不变"的静默失败：
      1. 显式按 pk 排序 —— 否则"什么都没改但 ETag 天天变"，304 永远打不中；
      2. ``sort_keys`` —— JSONField 取回来是 dict，键序变了哈希就变；
      3. ``default=str`` —— ``rotation`` 是 Decimal，``json.dumps`` 会抛
         ``TypeError``（→ 500）；
      4. 必须含机台分区计数 —— 机台换区不改 B/F/Z 三张表，但会改
         ``machine_count`` 与"谁是 holding zone"；
      5. 必须含机台的**车间**（``per_zone_shop``）—— 只哈希台数的话，
         "把一台机从 flexo 改成 bag" 不改任何计数，但改了两个车间的
         可见台数与归属，受限用户的 304 会永远命中旧树。
    """
    def dump(*values):
        return json.dumps(values, sort_keys=True, default=str,
                          ensure_ascii=False)

    parts = []
    for b in space["buildings"]:
        parts.append("B" + dump(b.pk, b.code, b.name, b.kind, b.batch,
                                b.floor_count, b.cx, b.cy, b.width, b.depth,
                                b.rotation, b.props))
    for f in space["floors"]:
        parts.append("F" + dump(f.pk, f.building_id, f.level, f.name,
                                f.height, f.plan_image))
    for z in space["zones"]:
        # 6. 必须含 ``SpaceZone.props``：立库参数（asrs）现在按区下发，
        #    改了它不改任何一处计数，但会改变前端渲染 —— 不进哈希的话，
        #    改完参数前端一直 304 用旧值，**而且不报错**。
        parts.append("Z" + dump(z.pk, z.floor_id, z.code, z.name, z.kind,
                                z.workshop, z.ox, z.oy, z.w, z.h, z.props))
    for zid in sorted(space["per_zone_shop"]):
        for ws in sorted(space["per_zone_shop"][zid]):
            parts.append("M" + dump(zid, ws, space["per_zone_shop"][zid][ws]))
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _scope_tag():
    """权限域指纹。ETag 必须含它 —— tree 的响应体按人不同。"""
    shops = visible_workshops()
    if shops is None:
        return "all"
    return hashlib.sha1(",".join(sorted(shops)).encode("utf-8")).hexdigest()[:8]


def _etag_hit(request, etag):
    """判断 ``If-None-Match`` 是否命中。必须剥引号与 ``W/`` 前缀。

    直接拿原串比较是最常见的"ETag 从来没命中过" —— 浏览器发的是带引号的。
    """
    raw = request.headers.get("If-None-Match", "") or ""
    if not raw:
        return False
    want = etag.strip('"')
    for part in raw.split(","):
        token = part.strip()
        if token.startswith("W/"):
            token = token[2:]
        if token.strip('"') == want:
            return True
    return False


# ==================== 权限与形态 ====================
def _zone_visible(zone, shops):
    """区级可见性。

    ``workshop == ''`` → 对**有授权的**人可见（``common/scope.py`` 的规则 R0：
    "全厂共用资源"）。库区/收货区/办公区都是这种 —— 否则车间主任打开 L2
    会看到一片空白。

    **空集合是例外**：``scoped()`` 对"未授权任何车间"返回 ``qs.none()``，
    并明确写了"shops 为空集合时不能加 R0"。这里必须同口径，否则一个
    没有任何授权的账号反而能看到全部共享库区 —— 与列表页自相矛盾。
    """
    if shops is None:
        return True
    if not shops:
        return False
    return zone.workshop == "" or zone.workshop in shops


def _display_mode(machine_count, has_machine_zone):
    """三值形态判定（任务 #3 §5 的唯一判定式）。

    **不看 ``Building.kind``**：4# 的 kind 是 asrs（立体库），但 2F 装了
    80 台制袋机，是全厂机台最多的一栋。按 kind 判会把最大的楼标成"仓库"。
    """
    if machine_count > 0:
        return MODE_PRODUCTION
    if has_machine_zone:
        return MODE_MACHINE_MISSING
    return MODE_NON_PRODUCTION


def _resolve_attribution(workshop, holding, declared):
    """工单归属：返回 ``(zone_pk 或 None, attribution)``。

    优先级（契约 §8.3 = 任务 #3 规则 R2/R3）：

      R1 机台恰好落在 1 个区        → 该区，``machine``
      R2 机台落在 N>1 个区          → 不归属，``none``（**不摊派**）
      R3 0 台机且恰好 1 个区声明它   → 该区，``declaration``
      R4 其余                       → 不归属，``none``

    R2 为什么不按台数分摊：摊到两栋楼 = 两栋楼的数都错，而且看不出来。
    漏计有一个显式的未归属角标，能被发现、能被修 —— 漏计比错计好。

    R1 必须在 R3 之前：``fabric`` 声明在 8#1F 和 10#1F 两个区，先看声明会双算。
    """
    if not workshop:
        return None, ATTRIB_NONE
    zones = holding.get(workshop) or ()
    if len(zones) == 1:
        return next(iter(zones)), ATTRIB_MACHINE
    if len(zones) > 1:
        return None, ATTRIB_NONE
    decl = declared.get(workshop) or ()
    if len(decl) == 1:
        return decl[0], ATTRIB_DECLARATION
    return None, ATTRIB_NONE


def _declared_zones(zones):
    """``{workshop: [zone_pk, ...]}`` —— 按区域声明分组（R3 的输入）。"""
    declared = defaultdict(list)
    for z in zones:
        if z.workshop:
            declared[z.workshop].append(z.pk)
    return declared


# ==================== 树 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def site_tree(request):
    """厂区空间树：几何 + 层级 + 权限标记 + 形态标记。

    刻意**不含任何 30 秒级变化的字段**（机台状态、工单数）：那会把结构接口
    的 ETag 拖成每 30 秒失效一次，两个端点分开的全部收益当场归零。
    """
    space = _load_space()
    buildings = space["buildings"]
    floors = space["floors"]
    zones = space["zones"]
    per_zone = space["per_zone"]

    revision = _revision(space)
    etag = '"%s.%s"' % (revision, _scope_tag())

    headers = {
        "ETag": etag,
        # 必须 no-cache（不能 no-store）：no-store 会让浏览器不存响应，
        # If-None-Match 就永远不会发出，304 一次都不会发生
        "Cache-Control": "private, no-cache",
        # 鉴权靠 session cookie，响应体又按人不同；少了这个头，
        # 中间层会把 A 的 access 发给 B
        "Vary": "Cookie",
    }
    logger.info("site_tree revision=%s scope=%s user=%s",
                revision, _scope_tag(),
                getattr(request.user, "username", "") or "-")
    if _etag_hit(request, etag):
        # 先算哈希再决定要不要构造 body：304 的价值就是不序列化、不传 15 KB
        return Response(status=304, headers=headers)

    shops = visible_workshops()
    vis_zone, vis_no_zone = _visible_machine_counts()

    floors_of = defaultdict(list)
    for f in floors:
        floors_of[f.building_id].append(f)
    zones_of = defaultdict(list)
    for z in zones:
        zones_of[z.floor_id].append(z)

    warnings = []
    out_buildings = []

    for b in buildings:
        b_floors = sorted(floors_of.get(b.pk, []), key=lambda f: f.level)

        # 这两个是结构事实，**不按权限过滤**（见文件头不变式 2）
        b_machine_count = 0
        b_has_machine_zone = False
        # 授权内的台数：前端 /machines/all/ 数出来的分母
        b_visible_count = 0
        # 授权范围只统计"有业务形态"的区（无此业务的楼栋不算"被藏起来"）
        in_scope = out_scope = 0
        out_floors = []

        for f in b_floors:
            out_zones = []
            for z in sorted(zones_of.get(f.pk, []), key=lambda x: x.ox):
                n_machine = per_zone.get(z.pk, 0)
                has_mz = z.kind == ZoneKind.MACHINE
                mode = _display_mode(n_machine, has_mz)
                visible = _zone_visible(z, shops)
                n_visible = vis_zone.get(z.pk, 0)

                b_machine_count += n_machine
                b_visible_count += n_visible
                b_has_machine_zone = b_has_machine_zone or has_mz
                if mode != MODE_NON_PRODUCTION:
                    if visible:
                        in_scope += 1
                    else:
                        out_scope += 1

                # ---- 数据自检（正常时为空）----
                # 只报**你看得见的**区：告警里带区码/车间名，不受限地全量下发
                # 等于绕开 access 把组织结构和数据缺口讲给无权的人听。
                if visible:
                    for issue in zone_issues(z, n_machine, (b.width, b.depth)):
                        warnings.append(_warn(**issue, building=b.code,
                                              level=f.level, zone=z.code))

                if visible:
                    zone_payload = {
                        # ---- 主键 id ----
                        # **当初为什么没给**：渲染真的不需要。大屏拿 ``display``
                        # 当标签、L3 拿 ``code`` 做字符串匹配进区，pk 一次没用上；
                        # 少给一个字段就少一份"前端偷偷依赖了它"的可能。
                        #
                        # **现在为什么必须给**：``SpaceZone.Meta.unique_together``
                        # 是 ``[("floor", "code")]`` —— ``code`` **只在同一层内唯一，
                        # 跨楼层可以重名**。所以 ``code`` 在**约束层面**就不是主键，
                        # 而写接口只认 pk：
                        #   · ``PATCH/DELETE /api/v1/mdm/zones/<pk>/`` 收的是 pk，
                        #     且**没有**"按 code 定位"的备用入口；
                        #   · ``POST /api/v1/mdm/zones/`` 的必填字段 ``floor`` 是
                        #     **楼层 pk**，同样只有 id 才给得出来。
                        #
                        # 注意口径差别（这也正是不能靠 code 的原因）：``zone_create``
                        # 在**接口层**额外拦了"code 全局不许重名"（比数据库约束更严），
                        # 所以重码只可能来自 seed / admin / 导入 / 直接 ORM —— 也就是
                        # 恰恰是不经过那个校验的几条路。**今天 40 个区实测跨层重码 0 组**，
                        # 但那是数据现状、不是约束保证；等真出现一组再改契约，
                        # 前端已经在拿 code 当键了，症状会是"两个区合并成一个"。
                        #
                        # 缺 id 时前端只能反查（扫 ``/twin/nodes/`` 找
                        # ``space_zone:{id,code}``，实测 340 节点 / 2 页 / 114KB），
                        # 而楼层那条兜底——"取同层任一已知区的 pk 再 GET 一次拿
                        # floor"——在**该层一个区都没有**时直接无解。
                        #
                        # 给 id 不增加任何信息面：一个自增整数，不含名字、车间、
                        # 台数。它比同一条 payload 里的 ``ox/oy/w/h`` 弱得多。
                        "id": z.pk,
                        "code": z.code,
                        "name": z.name,
                        # ``display`` 只用于**显示**（与 Zone.__str__ 同源）：
                        # 键仍然是 ``code`` —— 它"看起来唯一"，但模型上只有
                        # ``(floor, code)`` 唯一约束，**没有** ``(floor, name)``；
                        # 同栋同层出现两条同名区时拿它当 key 会静默合并。
                        "display": f"{b.code}{f.level + 1}F · {z.name}",
                        "workshop": z.workshop,
                        "machine_count": n_machine,
                        "visible_machine_count": n_visible,
                        # 立库几何参数**按区下发**（前端 twin_zone.js 读
                        # ``zone.props.asrs`` 覆盖 asrs_params.js 的全局默认值）。
                        # **只白名单 asrs 一个键**：整个 props 下发会把与几何
                        # 无关的内容一起给出去，而且会让 ETag 依赖一堆本不该
                        # 影响缓存的东西（见 _revision 的第 6 条）。
                        "props": {"asrs": (z.props or {}).get("asrs")},
                    }
                else:
                    # 无权看的区：**几何与结构给全，组织信息一概不给**。
                    # 不给几何 → L2 的等分网格出现洞，"残缺的图会被立刻读成
                    # bug"（前端方案 §6.2）；给名字 → "制布车间"四个字本身就是
                    # 组织信息。台数也是组织信息（"这个区有 20 台机"），
                    # 所以置 null，不是 0 —— 0 是业务值。
                    zone_payload = {
                        # ---- 不可见的区**也给 id** ----
                        # 这里最容易被当成泄露，所以逐条论证（不是"大概安全"）：
                        #   1. **id 比几何弱**：同一条 payload 里 ``ox/oy/w/h`` 照给
                        #      （理由见本节开头：不给几何，L2 的等分网格就出洞），
                        #      而几何能反推面积、相邻关系、产线布局；id 只是个自增整数。
                        #      给了几何却不给 id，是把强的给了、弱的藏着。
                        #   2. **给了也改不了**：``mdm/zone_views.py::_get_zone()``
                        #      先 ``scoped(SpaceZone, "workshop")`` 过滤，看不见的区
                        #      直接 404 —— **不是 403**。403 等于回答"这个 pk 存在，
                        #      只是你不能动"，那才是泄露存在性。所以 id 到手也只能
                        #      换一个和瞎猜 pk 完全一样的 404。
                        #      这一点由 ``test_hidden_zone_id_cannot_be_patched``
                        #      真跑 PATCH 断言，不靠这段注释自称。
                        #   3. **不给会让形状分叉**：同一个 ``zones[]`` 数组里，
                        #      可见区有 ``id``、不可见区没有，前端就得写
                        #      ``if ("id" in z)`` 的分支；而区的可见性对同一个人
                        #      会随车间授权变化，同一块地会时而带 id 时而不带。
                        #      键集合一致才是"只是某些值被抹掉"的简单契约。
                        "id": z.pk,
                        "code": z.code,
                        "name": "",
                        # 只给"楼栋+层"：区名是组织信息。**不留尾随的 " · "**
                        # —— ``"8#1F · "`` 这种半截串会被当成渲染 bug 去查。
                        "display": f"{b.code}{f.level + 1}F",
                        "workshop": "",
                        "machine_count": None,
                        "visible_machine_count": None,
                        # 键**必须存在、值为 null**：缺键会让前端区分不了
                        # "没有这个参数"与"没有权限看"。asrs 参数属几何，
                        # 但既然这个区整体不可见，就不给——不给自己留解释成本。
                        "props": {"asrs": None},
                    }
                zone_payload.update({
                    "kind": z.kind,
                    "kind_display": z.get_kind_display(),
                    "ox": z.ox, "oy": z.oy, "w": z.w, "h": z.h,
                    "access": "full" if visible else "none",
                    "display_mode": mode,
                })
                out_zones.append(zone_payload)

            out_floors.append({
                # ---- 楼层主键 id ----
                # **当初为什么没给**：L2/L3 定位楼层靠 ``(building.code, level)``，
                # 渲染、下钻、面包屑都够用，pk 在响应里一次没被读过。
                # **现在为什么必须给**：``POST /api/v1/mdm/zones/`` 的必填字段
                # ``floor`` 收的就是**楼层 pk**（``zone_views.zone_create`` 里
                # ``FloorLevel.objects.get(pk=data["floor"])``）。原来的兜底是
                # "取该层任一已知区的 pk，GET 一次拿它的 ``floor`` 字段"并缓存 ——
                # **某一层一个区都没有时这条路无解**，而那正好是"我要在这层建
                # 第一个区"的场景，等于在最该能用的地方不可用。
                "id": f.pk,
                "level": f.level,
                "name": f.name or f"{f.level + 1}F",
                "height": f.height,
                "zones": out_zones,
            })

        if out_scope == 0:
            b_access = "full"      # 没有区被藏起来（含"本栋没有任何生产业务"）
        elif in_scope == 0:
            b_access = "none"
        else:
            b_access = "partial"

        if b.floor_count != len(b_floors):
            # 表字段与实际行数不一致时，渲染器画的是 floors —— 输出表字段会
            # 出现"在 1 层体块上写 2F"这种静默视觉错误
            warnings.append(_warn("floor_count_mismatch",
                                  building=b.code,
                                  floor_count=b.floor_count,
                                  actual=len(b_floors)))

        props = b.props or {}
        out_buildings.append({
            "code": b.code,
            "name": b.name,
            "kind": b.kind,
            "kind_display": b.get_kind_display(),
            "floor_count": len(b_floors),
            "cx": b.cx, "cy": b.cy,
            "width": b.width, "depth": b.depth,
            # 必须是 number：DecimalField 走 ModelSerializer 会输出 "0.00"，
            # 前端写 rotation.toFixed(2) 就是 TypeError
            "rotation": float(b.rotation),
            "precision": {
                # 来源 seed_site.py 文件头：点位来自截图像素标定(±5%)、
                # 长宽是假设值、朝向未还原、层内区域是等分网格
                "position": "assumed", "footprint": "assumed",
                "rotation": "unverified", "layout": "synthetic",
            },
            "links": [{"to": t, "kind": props.get("link_kind", "连廊")}
                      for t in (props.get("linked_to") or [])],
            "access": b_access,
            "display_mode": _display_mode(b_machine_count, b_has_machine_zone),
            # 全量 / 可见：判定式吃前者，分母吃后者。见文件头不变式 2
            "machine_count": b_machine_count,
            "visible_machine_count": b_visible_count,
            "hidden_zone_count": out_scope,
            "floors": out_floors,
        })

    # 某车间的机台分布在 >1 个区 → 该车间的工单无法归属，会掉进 unattributed。
    # 同样只报你有权看的车间（否则是在告诉受限用户别人怎么排产）。
    for ws in sorted(space["holding"]):
        if len(space["holding"][ws]) > 1 and (shops is None or ws in shops):
            warnings.append(_warn("workshop_split", workshop=ws,
                                  zone_count=len(space["holding"][ws])))

    total_all = sum(per_zone.values()) + space["no_zone"]
    total_visible = sum(vis_zone.values()) + vis_no_zone

    payload = {
        "unit": "mm",
        # 厂区西南角，X 东 Y 北；楼层以下的 oy/pos_y 是 Y 向南，
        # 这层翻转只在渲染层做一次
        "origin": "site_sw",
        "axes": {"x": "east", "y": "north", "y_screen": "down"},
        "revision": revision,
        "bounds": {
            "min_x": min([b["cx"] - b["width"] // 2
                          for b in out_buildings] or [0]),
            "min_y": min([b["cy"] - b["depth"] // 2
                          for b in out_buildings] or [0]),
            "max_x": max([b["cx"] + b["width"] // 2
                          for b in out_buildings] or [0]),
            "max_y": max([b["cy"] + b["depth"] // 2
                          for b in out_buildings] or [0]),
        },
        # 前端用它核对"分母对不对"：machines/all 的条数必须等于 visible；
        # Σ buildings[].visible_machine_count 必须等于 visible - unplaced.visible
        "machines": {
            "all": total_all,
            "visible": total_visible,
            "unplaced": {"all": space["no_zone"], "visible": vis_no_zone},
        },
        "buildings": out_buildings,
        "warnings": warnings,
    }
    return Response(payload, headers=headers)


# ==================== 指标 ====================
def _bump(bucket, unit, qty, good, n=0, label_to_code=None):
    """往 ``{单位码: {qty, good_qty, n}}`` 里累加。**永不跨单位合并**。

    分组键先过 ``common.units.normalize_unit``（它的第二参是**标签→码**，
    不是 ``uom_labels()`` 的**码→标签**；传反了 ``wan_piece`` 会被当成标签）：同一个物理单位在本库有两种写法
    （码 ``wan_piece`` / 中文 ``万个``），不归一会拆成两个桶 —— 而**屏幕上完全正常**，
    只是某个单位的数偏小。

    ``n`` 是**笔数**（``ReportRecord`` 行数），单独累加：分组键用的是**产品单位**，
    现场若按工序习惯单位报工，数量会被并进产品单位桶（名字与口径对不上），
    而笔数不依赖任何单位假设。

    ⚠ **合并只能累加，不能赋值**：归一化会把多个 raw 写法折叠到同一个码，
    赋值会让后一行覆盖前一行 —— 合并后总数反而变小（wms 那边踩过）。
    """
    code, _ = normalize_unit(unit, label_to_code)
    row = bucket.setdefault(code, {"qty": 0.0, "good_qty": 0.0, "n": 0})
    row["qty"] += qty          # ← 累加，不是 =
    row["good_qty"] += good
    row["n"] += n


def _bucket_out(bucket, labels=None):
    """把单位桶转成按 ``unit`` 升序的数组（顺序可断言，dict 键序不可依赖）。

    ## ⚠ 2026-10-21 更正：这里曾经写着"``ReportRecord`` 没有 ``unit`` 字段"

    **那句话是错的，而且已经误导了两个人**（产品与后端各自据此做了错判断）。
    事实：``ReportRecord`` **有** ``unit`` · 由 ``mes/migrations/0006`` 加入 ·
    字段清单里就在 ``qty`` 与 ``good_qty`` 之间。语义是：

    · 有值 → 这条报工按这个单位；
    · 留空 → **沿用产品单位**（``Product.unit``），不是"无单位"。

    ## 但旧结论在实践中仍然成立，只是理由不同

    本函数的上游分组键是 ``work_order__product__unit``（**产品单位**），
    并不读 ``ReportRecord.unit``。所以"现场按工序习惯单位报工"这种情况，
    数量还是会被并进产品单位的桶里 —— 数字本身没错，**名字和口径对不上**。

    → 所以每行仍带 ``n``（笔数）：**笔数不依赖任何单位假设**，它是数量的兜底证据。
    数量看起来异常时，先看笔数是否符合预期。

    ## 给后来者的提醒

    **一个错误的依据可以导出一个正确的结论** —— 然后结论活着、依据烂掉，
    下一个人读到烂依据，就会导出**另一个**错误结论（这正是已经发生过的事）。
    所以发现依据错了，即使结论不用改，也必须把依据改对。
    """
    if labels is None:
        labels = uom_labels()
    if not labels:
        # **字典没 seed 时归一化会静默退化**（反查表空 → 中文名又自成一户），
        # 界面上只表现为"没翻译"。所以这里必须出声，而不是安静地降级。
        logger.warning("uom 字典为空 —— 单位归一化已退化（中文写法会被当成独立单位）")

    rows = []
    for u in sorted(bucket):
        undetermined = (u == "")
        rows.append({
            # 空单位**单列**，不并进任何码：混进去就会多出一个"第五种单位"
            "unit": None if undetermined else u,
            "unit_display": "单位未定" if undetermined else (labels.get(u) or u),
            "unit_determined": not undetermined,
            "qty": round(bucket[u]["qty"], 3),
            "good_qty": round(bucket[u]["good_qty"], 3),
            "n": bucket[u]["n"],
        })
    return rows


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def site_metrics(request):
    """楼栋/区域的未完工与超期工单（+ 今日报工，按单位分组）。

    **只出计数，不出任何百分比**：任务 #3 已判定产量类指标跨 4 种计量单位
    （万个/个/米/卷）求和无物理意义，L1 四指标改为纯计数。出了数就一定有人
    拿它考核，而一个分母不可靠的百分数不该出现在墙上。
    """
    now = timezone.now()

    # 三条读放进同一个事务，让它们共享一个快照。
    # 回滚日志模式（当前 journal_mode=delete）下，三条 SQL 之间可以插进一次
    # 写，于是出现"12 栋之和 29、全厂数 30" —— 比 500 更难发现。
    with transaction.atomic():
        space = _load_space()
        # 工单已无 workshop 字段：车间从派工单推（见 mes/scoping.py）。
        #
        # ⚠ 这里**不能**写 `values("dispatches__workshop").annotate(Count("id"))`：
        # 那是 join，一张有 3 张派工单的工单会被数 3 次 —— L1 的"在制"直接变 3 倍，
        # 而界面上完全看不出来（每栋楼的数字都"看起来挺合理"）。
        # 所以只取原始行，在 Python 里按工单去重并确定唯一车间。
        from mes.scoping import visible_work_orders, workshop_map, scope_by_work_order

        wo_qs = visible_work_orders()
        ws_of = workshop_map(wo_qs)
        bucket = {}
        for row in wo_qs.values("id", "status", "plan_end"):
            ws = ws_of.get(row["id"])
            # ws 为 None（未派工 / 跨车间）→ 进 None 桶，随后由
            # _resolve_attribution 判成 "不归属"，进 unattributed。
            b = bucket.setdefault(ws, {"open_wo": 0, "overdue": 0})
            if row["status"] != WoStatus.DONE:
                b["open_wo"] += 1
                if row["plan_end"] and row["plan_end"] < now:
                    b["overdue"] += 1
        wo_rows = [{"workshop": ws, "open_wo": v["open_wo"],
                    "overdue": v["overdue"]} for ws, v in bucket.items()]
        # 报工 → 空间：ReportRecord → dispatch → machine → space_zone。
        # 这是唯一一条走得通的链路（WorkOrder.machine 只有 6/40，且其中 5 条
        # 机台的 workshop 与工单不一致，用它会把制袋的活算到制布区）。
        rep_rows = list(scope_by_work_order(ReportRecord)
                        .filter(reported_at__date=today())
                        .values("dispatch__machine__space_zone_id",
                                "work_order__product__unit")
                        .annotate(qty=Sum("qty"), good=Sum("good_qty"),
                                  n=Count("id")))      # n = 笔数（行数）

    buildings = space["buildings"]
    floors = space["floors"]
    zones = space["zones"]
    per_zone = space["per_zone"]

    declared = _declared_zones(zones)
    zone_by_pk = {z.pk: z for z in zones}
    floor_by_pk = {f.pk: f for f in floors}
    building_by_pk = {b.pk: b for b in buildings}

    shops = visible_workshops()
    visible_by_zone = {z.pk: _zone_visible(z, shops) for z in zones}
    mode_by_zone = {z.pk: _display_mode(per_zone.get(z.pk, 0),
                                        z.kind == ZoneKind.MACHINE)
                    for z in zones}

    # ---- 逐车间归属到区（区级是唯一有明确"权限所有者"的粒度）----
    zone_open = defaultdict(int)
    zone_overdue = defaultdict(int)
    un_attr = {"open_wo": 0, "overdue_wo": 0}
    un_works = {}

    for row in wo_rows:
        ws = row["workshop"]
        zone_pk, _kind = _resolve_attribution(ws, space["holding"], declared)
        if zone_pk is None:
            un_attr["open_wo"] += row["open_wo"]
            un_attr["overdue_wo"] += row["overdue"]
            if row["open_wo"] or row["overdue"]:
                un_works[ws] = {"workshop": ws, "open_wo": row["open_wo"],
                                "overdue_wo": row["overdue"]}
        else:
            zone_open[zone_pk] += row["open_wo"]
            zone_overdue[zone_pk] += row["overdue"]

    # ---- 今日报工：三个去处，一个都不能少（文件头不变式 4）----
    #   zone_bucket   → 落在你看得见、且有业务形态的区里
    #   lost_bucket   → 归不到区：派工单没填机台 / 机台没挂区 / 区已被删
    #                   / 区是库区（没有工单口径）
    #   hidden_bucket → 落在你没权限的区里（不是"没归属"，是"看不到"）
    zone_bucket = defaultdict(dict)
    total_bucket = {}
    lost_bucket = {}
    hidden_bucket = {}
    labels = uom_labels()          # 码 → 中文（显示名用）
    label_to_code = {v: k for k, v in labels.items()}   # 中文 → 码（归一用）
    for row in rep_rows:
        zid = row["dispatch__machine__space_zone_id"]
        unit = row["work_order__product__unit"] or ""
        qty = float(row["qty"] or 0)
        good = float(row["good"] or 0)
        n = row["n"] or 0
        _bump(total_bucket, unit, qty, good, n, label_to_code)
        if (zid is None or zid not in zone_by_pk
                or mode_by_zone[zid] == MODE_NON_PRODUCTION):
            # 68/74 张派工单没填机台 —— 它们一旦报工就落不进任何区域。
            # 不进这个桶就是**静默少报**：各区之和小于全厂，且没人看得出来。
            _bump(lost_bucket, unit, qty, good, n, label_to_code)
        elif not visible_by_zone[zid]:
            _bump(hidden_bucket, unit, qty, good, n, label_to_code)
        else:
            _bump(zone_bucket[zid], unit, qty, good, n, label_to_code)

    # ---- 区级输出：只含"有业务形态"且可见的区（契约 §4.4 的成员规则）----
    zone_rows = []
    building_open = defaultdict(int)
    building_overdue = defaultdict(int)
    building_kinds = defaultdict(set)
    # 楼栋的授权范围：只统计"有业务形态"的区（无此业务的楼栋不算被藏起来）
    in_scope = defaultdict(int)
    out_scope = defaultdict(int)

    for z in zones:
        floor = floor_by_pk[z.floor_id]
        b = building_by_pk[floor.building_id]
        if mode_by_zone[z.pk] == MODE_NON_PRODUCTION:
            continue

        if not visible_by_zone[z.pk]:
            out_scope[b.pk] += 1
            continue        # 不是你的区：不出现在 zones 数组里（§4.4）
        in_scope[b.pk] += 1

        zone_pk, kind = _resolve_attribution(z.workshop, space["holding"],
                                             declared)
        attributed = zone_pk == z.pk

        if attributed:
            open_wo = zone_open.get(z.pk, 0)
            overdue = zone_overdue.get(z.pk, 0)
            building_open[b.pk] += open_wo
            building_overdue[b.pk] += overdue
            building_kinds[b.pk].add(kind)
        else:
            # 归属不唯一 → 给 null，不摊派（摊到两栋楼 = 两栋都错）
            open_wo = None
            overdue = None

        zone_rows.append({
            "building": b.code,
            "level": floor.level,
            "code": z.code,
            "open_wo": open_wo,
            "overdue_wo": overdue,
            "reported_today": _bucket_out(zone_bucket.get(z.pk, {}), labels),
            # 笔数：与单位无关，永远是对的（数量可能混单位，见 _bucket_out）
            "reported_today_n": sum(r["n"] for r in
                                    zone_bucket.get(z.pk, {}).values()),
            "attribution": kind if attributed else ATTRIB_NONE,
        })

    out_buildings = []
    for b in buildings:
        kinds = building_kinds.get(b.pk) or set()
        if not kinds:
            attr = ATTRIB_NONE
        elif len(kinds) == 1:
            attr = next(iter(kinds))
        else:
            # 同一栋楼里既有按机台实测归属的、也有按区域声明归属的
            # （9# = print(machine) + composite(declaration)）
            attr = "mixed"

        # 本栋有生产业务、但全部不在你的授权范围 → 数字给 null，不给 0。
        # 0 是业务值（"真是 0 张在制"），null 才是"看不到"；混同会让
        # 前端判定表失效（§8.5 第 1 行本应命中却走到第 4 行）。
        hidden = out_scope.get(b.pk, 0)
        if hidden and not in_scope.get(b.pk, 0):
            open_wo = overdue = None
        else:
            open_wo = building_open.get(b.pk, 0)
            overdue = building_overdue.get(b.pk, 0)

        out_buildings.append({
            "code": b.code,
            "open_wo": open_wo,
            "overdue_wo": overdue,
            "attribution": attr,
        })

    return Response({
        # 名字用 as_of 而不是 generated_at：语义是"这批数字代表哪一刻"，
        # 一张楼栋卡的 4 个数来自两个不同请求，前端要按它同帧替换
        "as_of": timezone.localtime(now).isoformat(timespec="seconds"),
        "buildings": out_buildings,
        "zones": zone_rows,
        "unattributed": {
            "open_wo": un_attr["open_wo"],
            "overdue_wo": un_attr["overdue_wo"],
            "works": [un_works[k] for k in sorted(un_works, key=lambda code: (code is None, code))],
        },
        # 报工的三个去处。今天全空（今日 0 条报工），但**断言现在就要能写**：
        # Σ zones[].reported_today + unattributed_by_unit + hidden_by_unit
        #   == total_by_unit（逐单位、逐列）
        "report_today": {
            "total_by_unit": _bucket_out(total_bucket, labels),
            # 这两行也要传 labels：不传的话 `_bucket_out` 会各自再查一次 uom 字典
            # （2 次多余查询），且字典为空时会重复打 3 条同样的告警 ——
            # 同一个函数的 4 个调用点必须同一套入参，否则"某个桶的显示名口径"迟早分叉。
            "unattributed_by_unit": _bucket_out(lost_bucket, labels),
            "hidden_by_unit": _bucket_out(hidden_bucket, labels),
            # 笔数守恒：Σ zones.reported_today_n + unattributed_n + hidden_n == total_n
            # 与数量守恒**互相独立** —— 数量对得上不代表笔数对得上（反之亦然）
            "total_n": sum(r["n"] for r in total_bucket.values()),
            "unattributed_n": sum(r["n"] for r in lost_bucket.values()),
            "hidden_n": sum(r["n"] for r in hidden_bucket.values()),
        },
        "warnings": [],
    }, headers={"Cache-Control": "no-store"})
