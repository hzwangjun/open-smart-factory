"""Common API：数据字典的维护与只读查询。

接口清单
--------
GET/POST   /api/v1/common/dict-types/          字典类型维护（ModelViewSet）
GET/PUT    /api/v1/common/dict-types/{id}/     单个字典类型
GET/POST   /api/v1/common/dict-items/          字典项维护（ModelViewSet）
GET        /api/v1/common/dict/{code}/         只读：前端下拉框取数（无分页）

为什么最后这个只读接口要单独做一个形状
------------------------------------
维护接口返回的是"给管理员看"的完整结构（带 remark、is_system、分页）；
前端下拉框要的是极简的 {code,label,value,sort_no} 数组。
如果前端去复用维护接口，就得先发一次请求拿到 20 条分页数据再自己挑，
还要过滤 is_active、自己补 value 回退（value 空时用 code）。
这些规则散到每个前端页面就是 N 份重复代码，后端一次收好。

value 的回退放在后端（item.real_value），前端就永远拿得到有效值。
"""

import math

from django.http import (FileResponse, HttpResponse, HttpResponseNotModified,
                         HttpResponseRedirect)
from django.shortcuts import get_object_or_404

from common.api import DenyReadonlyRoleWrites
from common.branding import logo_content_type, logo_etag
from common.search import apply_search, search_fields_payload

from rest_framework import viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import BasePermission, IsAuthenticated, SAFE_METHODS
from rest_framework.response import Response

from .models import DictItem, DictType, MenuLayout, SiteConfig, UserTablePref
from .serializers import (DictItemSerializer, DictTypeSerializer)

# ==================== 本模块几个列表的可搜字段 ====================
# 形状：key（前端高级筛选可回传的 kw_field）→ (ORM 路径, 中文名)。
# 2026-10-25 起界面只有一个输入框，这份白名单决定"输入内容时去哪几列找"。
# ⚠ 字典类型页只有"编码/名称"两个**可见的文本列**（remark 在列表上看不见），
#   所以这里就两项 —— 不为了让数字好看塞一个用户永远搜不到的东西进去。
DICT_TYPE_SEARCH_FIELDS = {
    "code": ("code", "字典编码"),
    "name": ("name", "字典名称"),
}
# 字典项页：列表显示 编码 / 名称 / 状态；value（存储值）是第三个文本列，
# 排查"存进去的值到底是什么"时最常搜它，所以收进来。
DICT_ITEM_SEARCH_FIELDS = {
    "label": ("label", "名称"),
    "code": ("code", "编码"),
    "value": ("value", "存储值"),
}

# 允许的 view 取值字符：字母/数字/下划线/连字符。
# 为什么必须限死（而不是"长度够了就行"）：
#   view 会被前端当 key 用（`PAGES[view]`、`this.colOrder[this.view]`）。
#   一旦存进 "work orders" 或 "products/1" 这种带空格/斜杠的值，
#   前端查表查不到 → 列顺序**静默失效**（页面上没有任何报错，
#   用户只会觉得"我拖了但没保存"）。脏数据的来源往往是拼错的 URL 参数，
#   而这些在本接口里本来就没有任何正当用途 —— 默认拒绝，不放行。
_VIEW_ALLOWED_CHARS = set(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789_-")

VIEW_MAX_LEN = 32      # 与 UserTablePref.view 的 max_length 保持一致
PROP_MAX_LEN = 64      # 单个列 prop 的长度上限（前端 prop 都是英文短标识）

# 列宽的合法区间（px）。
# 下限 1：0 或负数的列在 CSS 里要么不显示、要么被浏览器当成"无效值"忽略，
#   存进库里的结果是"用户拖了个宽度，打开却不是那个宽度"—— 静默失效。
# 上限 2000：一列 3000px 会把整张表撑出屏幕，其他列全被挤到横向滚动条外面，
#   用户会以为"我调完宽度，别的列不见了"。这不是限制用户自由，是挡住误操作。
WIDTH_MIN_PX = 1
WIDTH_MAX_PX = 2000


def _guard_system_delete(obj, what):
    """内置字典禁止删除。

    返回 (是否允许, 错误信息)。做成返回值而不是直接抛异常，
    是因为"字典项是否系统内置"要连带查它的父字典，
    判断逻辑在两个 ViewSet 里都要用，抽出来避免重复。
    """
    return (False, f"{what}「{obj}」是系统内置字典，不允许删除，"
                   f"只能修改其显示名与排序")


class DictionaryWritePermission(BasePermission):
    """字典读取共享；维护按动作检查模型权限。"""
    message = "没有执行此字典维护操作的权限。"

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        action = {"create": "add", "update": "change", "partial_update": "change", "destroy": "delete"}.get(view.action)
        if not action:
            return False
        model = view.serializer_class.Meta.model._meta.model_name
        return request.user.has_perm(f"common.{action}_{model}")


class DictTypeViewSet(viewsets.ModelViewSet):
    """字典类型维护"""

    serializer_class = DictTypeSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites, DictionaryWritePermission]
    queryset = DictType.objects.all()
    search_fields = ["code", "name"]

    def get_queryset(self):
        qs = DictType.objects.all()
        # 关键词 / 指定字段 / 主键 ID 搜索统一走 common.search（规则见那个模块头）。
        # 原来手写的 Q(code__icontains=kw) | Q(name__icontains=kw) 已搬进
        # DICT_TYPE_SEARCH_FIELDS —— 用 dict 表达字段表，比两处各写一遍 Q 更难写歪。
        qs, _ = apply_search(qs, self.request, DICT_TYPE_SEARCH_FIELDS)
        return qs.order_by("code")

    def perform_destroy(self, instance):
        """内置字典（is_system=True）禁止删除，只能改值。

        业务代码里的 choices、下拉框都依赖这些内置字典：
        车间字典被删，前端车间选择框直接空白，且**无法从后台恢复**。
        """
        if instance.is_system:
            allowed, msg = _guard_system_delete(
                instance.code, "字典类型")
            if not allowed:
                from rest_framework.exceptions import ValidationError
                raise ValidationError({"detail": msg})
        instance.delete()


class DictItemViewSet(viewsets.ModelViewSet):
    """字典项维护"""

    serializer_class = DictItemSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites, DictionaryWritePermission]

    def get_queryset(self):
        qs = DictItem.objects.select_related("dict_type")
        # 支持按字典过滤：/dict-items/?dict_type=3 或 ?dict_type_code=workshop
        # 前端管理页一次只编辑一个字典的类型过滤，几乎都要带
        dt = self.request.query_params.get("dict_type", "")
        code = self.request.query_params.get("dict_type_code", "")
        if dt:
            qs = qs.filter(dict_type_id=dt)
        if code:
            qs = qs.filter(dict_type__code=code)
        qs, _ = apply_search(qs, self.request, DICT_ITEM_SEARCH_FIELDS)
        return qs.order_by("dict_type__code", "sort_no", "id")

    def perform_create(self, serializer):
        """内置字典（is_system=True）**允许新增项，但不允许删除已有项**。

        为什么允许新增：字典的价值就在于业务方能自助加值 ——
        客户新要求一个单位、内勤加一个车间备注分类，都得靠这个。
        删掉保护（perform_destroy）就够了，新增不必也拦死，
        否则内置字典就完全变成只读，功能名存实亡。

        真正要防的是"删"：车间字典被删，前端下拉框直接空白且无法恢复。
        """
        serializer.save()

    # 「业务可维护」的字典：它们不标 is_system（允许增删），
    # 但**被引用时不许删** —— 删掉一个正在被产品使用的分类，
    # 那批产品的 category 会变成字典里查不到的孤儿码：
    # 界面显示裸码、下拉里选不回来，而列表和统计照常跑，不报任何错。
    USAGE_CHECKS = {
        # 字典编码 -> (被谁引用, 用于文案的字段名, 过滤参数)
        "product_category": ("mdm", "Product", "category", "产品"),
        "uom": ("mdm", "Product", "unit", "产品"),
    }

    def perform_destroy(self, instance):
        """内置字典下的字典项同样禁止删除；业务字典则按**引用检查**。"""
        code = instance.dict_type.code
        check = self.USAGE_CHECKS.get(code)
        if check is not None:
            app_label, model_name, field, what = check
            from django.apps import apps
            from rest_framework.exceptions import ValidationError

            model = apps.get_model(app_label, model_name)
            users = model.objects.filter(**{field: instance.code})
            count = users.count()
            if count:
                # 文案要点名"谁在用、多少个" —— 只说"正在使用"，
                # 用户还得自己去搜哪几个产品挂了它。
                samples = list(users.values_list("code", "name")[:3])
                shown = "、".join(f"{c} {n}" for c, n in samples)
                more = "…" if count > len(samples) else ""
                raise ValidationError({"detail": (
                    f"「{instance.label}」还有 {count} 个{what}在用（{shown}{more}），"
                    f"不能删除。请先把这些{what}改成别的分类/单位，"
                    f"或改成「停用」——停用后不会出现在下拉里，但历史数据仍能显示名称。")})
            instance.delete()
            return

        if instance.dict_type.is_system:
            from rest_framework.exceptions import ValidationError
            _, msg = _guard_system_delete(instance.code, "字典项")
            raise ValidationError({"detail": msg})
        instance.delete()


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def dict_lookup(request, code):
    """只读：按字典编码取全部启用项，供前端下拉框使用。

    返回形状（前端已按此约定开发，不要改字段名）：
        {
          "code": "workshop",
          "name": "车间",
          "items": [{"code": "flexo", "label": "柔印车间",
                     "value": "flexo", "sort_no": 1}, ...]
        }

    查不到时返回 404 —— 前端能明确区分"这个字典不存在"（配置漏了）
    和"字典存在但没有启用项"（items 为空数组）这两种完全不同的情况。
    """
    dt = get_object_or_404(DictType, code=code)
    # 只取启用项，且按 sort_no 排序 —— 前端可以**原样**按数组顺序渲染，
    # 不需要自己再排一次（很多前端框架的 select 组件支持这个）。
    items = dt.active_items().order_by("sort_no", "id")
    return Response({
        "code": dt.code,
        "name": dt.name,
        "items": [
            {"code": i.code, "label": i.label,
             "value": i.real_value, "sort_no": i.sort_no}
            for i in items
        ],
    })


# ==================== 菜单布局 ====================
@api_view(["GET", "PUT"])
@permission_classes([IsAuthenticated])
def menu_layout(request):
    """全局菜单的隐藏与排序配置。

    ## 为什么 GET 要把"可见菜单清单"一起返回

    前端渲染左侧栏需要两样东西：**我能看到哪些菜单**（权限 + 结构）
    和**其中哪些被隐藏/该怎么排**（配置）。分两个接口取的话，
    首屏要多一次往返，而且两份数据可能来自不同时刻（配置刚改、清单还是旧的），
    会出现"隐藏了一个已经不在清单里的菜单"这种对不上的状态。

    ## ⚠ `menus` 返回的是"**可配置**清单"，不是"最终要渲染的清单"

    被 hidden 的菜单**仍然留在 menus 里**（只是 id 出现在 hidden 中）。
    这是刻意设计：如果隐藏后连清单里都没有了，用户就**再也找不到它**——
    菜单配置页会把"已隐藏"的项渲染成"可从清单里恢复"的候选。
    前端渲染侧边栏时应过滤 `id in hidden`；渲染配置页时**不要**过滤。

    ## 写权限：只允许超级管理员

    这是**全厂一份**的配置：一个车间主任改隐藏项，会让所有人的侧边栏都变。
    所以不按"有没有写权限"判，直接要求 is_superuser ——
    宁可让管理员多做一步，也不让一个角色的日常编辑顺手改掉所有人的界面。
    """
    from dashboard import roles as role_defs

    profile = role_defs.user_profile(request.user)
    visible = profile["menus"]                       # [{id,title,group,icon,...}]
    visible_ids = [m["id"] for m in visible]

    if request.method == "GET":
        cfg = MenuLayout.load()
        # 配置里可能残留"当前用户看不到了"的 key（角色被改过、菜单被下线）。
        # 这里**过一遍滤**再返回：前端拿到的每一把 key 都能在 menus 里找到对应项，
        # 否则它会渲染出一个点不动的幽灵菜单项。
        # 分组清单（**原名**，去重、按首次出现顺序）—— 前端画"一级组改名 + 拖动排序"要用。
        # 只给**当前用户看得见**的组：给全部会让配置页出现"你改了也看不到效果"的组。
        #
        # ⚠ 必须用 group_key（原名）而不是 group：
        #   group 里可能已经是**改过的名字**，而 titles 的键（"group:原名"）与
        #   group_order 的元素都是原名。用 group 收集会得到
        #   ['01 数据看板', ...]，随后按"原名"过滤 titles/group_order 时全都对不上
        #   → **改过的组名与顺序在配置页里凭空消失**（刷新一次更明显）。
        #   这个 bug 2026-10-22 浏览器验收时抓到：改完刷新，组名变回去、顺序也乱了。
        groups = []
        for m in visible:
            gkey = m.get("group_key") or m["group"]
            if gkey not in groups:
                groups.append(gkey)

        return Response({
            "hidden": [k for k in cfg.hidden if k in visible_ids],
            # 只剔除"当前用户已看不到"的 key（角色改过 / 菜单下线）。
            # **不做补全**：新增菜单不进 order，由前端排到分组末尾 ——
            # 这是用户 2026-10-21 拍板的规则："新增菜单默认放到末尾，
            # 要调整顺序的去【菜单配置】里调"。
            # 所以这里补全反而会违背预期（新功能会插到中间，用户以为顺序乱了）。
            "order": [k for k in cfg.order if k in visible_ids],
            # 改名覆盖：只回**当前用户看得见**的键，道理同 hidden/order ——
            # 否则配置页会出现一堆点了没反应的幽灵改名项。
            "titles": {k: v for k, v in (cfg.titles or {}).items()
                       if k in visible_ids or k[len("group:"):] in groups},
            # 分组顺序：只保留仍然存在的组（组被下线后残留的顺序项不返回）
            "group_order": [g for g in (cfg.group_order or []) if g in groups],
            "groups": groups,
            "menus": visible,
        })

    # ---- PUT ----
    if not request.user.is_superuser:
        return Response(
            {"detail": "菜单配置是全厂一份的全局设置，只有超级管理员能修改。"},
            status=403)

    # ---- 恢复默认（2026-10-22）----
    # 一次清空四样：隐藏、组内顺序、改名、分组顺序。
    # 为什么做成一个开关而不是让前端发四个空数组：
    #   前端只要漏发一个字段（比如忘了 group_order），"恢复默认"就会留下半套配置，
    #   而界面上看起来已经重置了 —— 这种"看起来完成"比不做更糟。
    if request.data.get("reset"):
        cfg = MenuLayout.load()
        cfg.hidden = []
        cfg.order = []
        cfg.titles = {}
        cfg.group_order = []
        cfg.updated_by = request.user
        cfg.save()
        profile = role_defs.user_profile(request.user)
        groups = []
        for m in profile["menus"]:
            if m["group"] not in groups:
                groups.append(m["group"])
        return Response({"hidden": [], "order": [], "titles": {}, "group_order": [],
                         "groups": groups, "menus": profile["menus"],
                         "reset": True})

    hidden = request.data.get("hidden", [])
    order = request.data.get("order", [])
    for name, value in (("hidden", hidden), ("order", order)):
        if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
            return Response({"detail": f"{name} 必须是菜单 id 的字符串数组"},
                            status=400)
        bad = [k for k in value if k not in visible_ids]
        if bad:
            # 这些 key 属于"看不见/不存在的菜单"。放行会有两种坏结果：
            # 塞垃圾 key 让配置越来越脏；或借此探测别人的菜单（越权信息泄露）。
            return Response({"detail": (
                f"{name} 里有你不可见的菜单 id：{bad}。"
                f"只能配置自己菜单里有的项。")}, status=400)

    cfg = MenuLayout.load()
    cfg.hidden = hidden
    # order 不要求列全：没列到的菜单由前端按原有分组顺序追加在后面。
    # 所以这里**不**做"必须包含全部"的校验 —— 那样每加一个新菜单，
    # 所有人都得先来改一次配置才能恢复显示。
    # 原样保存前端发来的顺序。前端提交的就是"当前渲染顺序"，
    # 用户点了保存 = 认可这个顺序，不存在"残缺"问题。
    cfg.order = order

    # ---- 改名（一级组名 + 二级菜单名）----
    # 入参：{"open_ai": "AI 接入配置", "group:开放平台": "开放能力"}
    # 校验规则：键必须是"看得见的菜单 id"或"group:<看得见的组名>"；值为空串 = 删除该覆盖。
    titles = request.data.get("titles", {})
    if not isinstance(titles, dict):
        return Response({"detail": "titles 必须是 {名称键: 新名字} 的对象"}, status=400)
    groups_now = []
    for m in visible:
        gkey = m.get("group_key") or m["group"]
        if gkey not in groups_now:
            groups_now.append(gkey)
    clean_titles = {}
    for k, v in titles.items():
        if not isinstance(k, str):
            return Response({"detail": "titles 的键必须是字符串"}, status=400)
        if k.startswith("group:"):
            gname = k[len("group:"):]
            if gname not in groups_now:
                return Response({"detail": f"titles 里有你不可见的分组：{gname}"}, status=400)
        elif k not in visible_ids:
            return Response({"detail": f"titles 里有你不可见的菜单 id：{k}"}, status=400)
        if not isinstance(v, str):
            return Response({"detail": f"titles[{k}] 必须是字符串"}, status=400)
        name = v.strip()
        if not name:
            continue                      # 空串 = 恢复原名（不存键）
        if len(name) > 24:
            return Response({"detail": f"名称太长（最多 24 个字）：{name}"}, status=400)
        clean_titles[k] = name
    cfg.titles = clean_titles

    # ---- 一级分组顺序 ----
    # 存的是**分组原名**。必须是当前可见组的子集；不要求列全
    # （没列到的按代码原始顺序排在后面，与"组内顺序"同一套语义）。
    group_order = request.data.get("group_order", [])
    if not isinstance(group_order, list) or any(not isinstance(x, str) for x in group_order):
        return Response({"detail": "group_order 必须是分组名的字符串数组"}, status=400)
    bad_g = [g for g in group_order if g not in groups_now]
    if bad_g:
        return Response({"detail": f"group_order 里有你不可见的分组：{bad_g}"}, status=400)
    # 去重但保留首次出现的位置（重复项会让排序变成未定义行为）
    seen, dedup = set(), []
    for g in group_order:
        if g not in seen:
            seen.add(g); dedup.append(g)
    cfg.group_order = dedup

    cfg.updated_by = request.user
    cfg.save()

    profile = role_defs.user_profile(request.user)
    return Response({
        "hidden": cfg.hidden,
        "order": cfg.order,
        "titles": cfg.titles,
        "group_order": cfg.group_order,
        "groups": groups_now,
        "menus": profile["menus"],
    })


# ==================== 列表列顺序 / 列宽（个人偏好，跟着账号走） ====================
def _clean_view(raw):
    """校验并规范化 view 参数，返回 (view, 错误信息)。

    为什么用"返回错误"而不是抛异常：调用方（GET / PUT 两条路径）都要用，
    返回元组让两条分支的文案完全一致 —— 同一种错，用户看到的提示必须一样，
    否则会被当成两个不同的问题来报障。
    """
    if not isinstance(raw, str):
        return None, "view 必填"
    view = raw.strip()
    if not view:
        return None, "view 必填"
    if len(view) > VIEW_MAX_LEN:
        return None, f"view 太长（最多 {VIEW_MAX_LEN} 个字符）"
    bad = sorted({ch for ch in view if ch not in _VIEW_ALLOWED_CHARS})
    if bad:
        # 把非法字符**列出来**，不要只说"格式不对"：
        # 用户（和排查的人）看到 "work orders" 里有空格，一眼就懂，
        # 而"格式错误"会让人反复试。
        return None, (f"view 只能包含字母、数字、下划线、连字符；"
                      f"发现非法字符：{bad}")
    return view, None


def _clean_col_order(raw):
    """校验列顺序数组，返回 (清理后的数组, 错误信息)。

    规则（默认拒绝，要开就显式列）：
      · 必须是 list —— 传字符串 "abc" 时 Python 会按字符遍历，得到 ['a','b','c']，
        那是最坏的一种"看起来成功了"：库里有值、顺序全错。
      · 每个元素必须是 str 且非空 —— 空串永远匹配不到真实列，
        放进库里等于存了一条永远不会生效的垃圾。
      · 单个 prop ≤64 字符 —— 与前端 prop 的实际情况对齐，
        超长的基本是攻击/误填（列名是代码常量，不会那么长）。

    **去重**放在这里，而且只去重、不报错：
    重复的 prop 不会带来任何新信息（同一列不可能渲染两次），
    去重后的语义与用户操作意图**完全一致**，所以这里可以"悄悄修正"。
    反过来，如果为了"看起来严格"而直接 400，用户在拖拽时偶尔
    （前端抖动/双击）多提交一个重复项就保存失败，体验更差。
    ⚠ 注意区分：去重是无损的；而"丢弃一个代码里没有的列"是有损的 ——
    那种情况必须留下让前端能解释（本接口不做这件事，见下方 PUT 注释）。
    """
    if not isinstance(raw, list):
        return None, "col_order 必须是列 prop 的字符串数组"
    out, seen = [], set()
    for i, item in enumerate(raw):
        if not isinstance(item, str):
            return None, f"col_order 第 {i + 1} 项不是字符串：{item!r}"
        prop = item.strip()
        if not prop:
            return None, f"col_order 第 {i + 1} 项是空字符串"
        if len(prop) > PROP_MAX_LEN:
            return None, (f"col_order 第 {i + 1} 项太长"
                          f"（最多 {PROP_MAX_LEN} 个字符）：{prop[:20]}…")
        if prop in seen:
            continue          # 重复列：静默去重（无损，见 docstring）
        seen.add(prop)
        out.append(prop)
    return out, None


def _coerce_px(value):
    """把前端传来的一个宽度值转成整数像素；转不了返回 None。

    为什么允许"看起来的宽容"（数字字符串、带小数的浮点都要收）：
    前端拿到的宽度不一定就是干净的 int ——
    `getBoundingClientRect().width` 是浮点（212.00000001），
    `localStorage` 里读回来可能是字符串（"212"），
    而用户手拖出来的值本来就是"212 像素"这个整数意图。
    这些都不改变用户的意图，转换成 int 是无损表达 —— 所以接受。
    ⚠ 但**只有这几种**接受：真正的垃圾（"abc"、"212px"、NaN）一律返回 None，
    由调用方报 400，绝不当成 0 或默认值混过去。
    """
    # bool 必须挡在 int 前面：Python 里 `isinstance(True, int)` 是 True，
    # True 会被当成 1px、False 当成 0px 存进去 ——
    # 用户传 {"wo_no": true}（前端写错/占位符）时，库里的宽度就静默变成 1px。
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        # NaN / inf 会让 round() 直接抛 ValueError/OverflowError（变成 500），
        # 所以先判有限，再转换。
        if not math.isfinite(value):
            return None
        return int(round(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            pass
        try:
            num = float(text)
        except ValueError:
            return None
        if not math.isfinite(num):
            return None
        return int(round(num))
    return None


def _clean_col_width(raw):
    """校验列宽映射，返回 (规范化后的 {prop: px}, 错误信息)。风格同 _clean_col_order。

    规则（同样是**默认拒绝，要开就显式列**）：
      · 必须是 dict —— 传数组 [212, 126] 时每列宽度靠下标对齐，
        代码里增删一列就整体错位、宽度串到别的列上，且不会报错。
      · key 必须是 str、非空、≤64 字符（与 col_order 的 prop 规则一致，
        因为两边说的是同一批列；规则不一致会让"同一个列名在两个字段里
        一个合法一个非法"这种鬼故事出现）。
      · value 必须是 1~2000 的正整数像素（见 WIDTH_MIN_PX / WIDTH_MAX_PX 的注释）。

    为什么这里**不做**"key 必须出现在 col_order 里"的校验：
    用户可能只调了宽度、根本没存过顺序（col_order 为空，用代码默认顺序）。
    强制要求先有顺序，等于"想调宽度就得先拖一次列"，纯属给用户添堵。
    """
    if not isinstance(raw, dict):
        return None, "col_width 必须是 {列prop: 像素宽度} 的对象"

    out = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            return None, f"col_width 的键必须是字符串：{key!r}"
        prop = key.strip()
        if not prop:
            # 空串永远匹配不到真实列，存进去就是一条永远不会生效的垃圾
            # （还会让"配置了几列宽度"这类统计失真）。
            return None, "col_width 里有空字符串作为列名"
        if len(prop) > PROP_MAX_LEN:
            return None, (f"col_width 的列名太长"
                          f"（最多 {PROP_MAX_LEN} 个字符）：{prop[:20]}…")

        px = _coerce_px(value)
        if px is None:
            return None, f"col_width 里列 {prop} 的宽度不是整数像素：{value!r}"
        if not WIDTH_MIN_PX <= px <= WIDTH_MAX_PX:
            return None, (f"col_width 里列 {prop} 的宽度必须在 "
                          f"{WIDTH_MIN_PX}~{WIDTH_MAX_PX} px 之间：{px}")
        out[prop] = px
    return out, None


def _upsert_pref(user, view, **values):
    """写入（或更新）某用户在某页面上的偏好，**只写传进来的字段**。

    调用形状：
        _upsert_pref(user, view, col_order=[...])            # 只改顺序
        _upsert_pref(user, view, col_width={"wo_no": 212})   # 只改宽度
        _upsert_pref(user, view, col_order=[...], col_width={...})   # 两个都改

    ## 为什么是 `**values` 而不是两个位置参数

    这是本模块"部分更新"的关键实现点。`queryset.update(**values)` 生成的 SQL 是
    `UPDATE ... SET col_order=?` —— **没传的列压根不出现在 SQL 里**，
    值保持库里原样。

    如果改成"先读出来、合并成完整对象、再整体写回"，
    就正好把要避免的 bug 重新引入了：两个标签页一个拖顺序、一个调宽度，
    各自读到的另一半是**旧值**，后保存的会把先保存的覆掉，
    表现为"我刚调好的宽度自己变回去了"。少写一个字段，比少改写一次 SQL 安全得多。

    新行（INSERT）用模型默认值补齐没传的字段（col_order=[] / col_width={}），
    语义与"没调过"一致，不需要在这里手写默认值。

    ## 为什么"先 UPDATE，影响行数 0 再 INSERT"，而不是 get_or_create

    这是典型的 check-then-act —— 用户开着两个标签页各拖一次列，
    两个请求都可能判到"还没有这一行"然后各自 INSERT，
    第二个撞唯一约束，用户看到 409/500 而其实什么都没坏。
    `select_for_update()` 在这里**帮不上忙**：要锁的那一行根本不存在，
    没有行就没有锁（SQLite 上更是连间隙锁都没有）——
    这条在 NoSequence 的注释里已经踩过一次，不要重复踩。

    所以路径是：
      1. UPDATE ... WHERE user=? AND view=?  → 影响行数 1 说明已有行，完事；
      2. 影响行数 0 → INSERT；万一并发撞了唯一约束，
         说明对方已经建好了，退回第 1 步再做一次即可。

    唯一约束在这里是**最后一道防线**，不是"应用层判断的补充"：
    应用层的判断只能降低概率，真正保证"一人一页只有一行"的是库上的
    unique_together。就算这段逻辑被以后改错，也不会出现两行配置
    （两行时的症状是"顺序随机生效"，几乎无法排查）。
    """
    from django.db import IntegrityError, transaction
    from django.utils import timezone

    with transaction.atomic():
        # auto_now 只在 model.save() 时生效，queryset.update() 不触发，
        # 所以这里必须手动写 updated_at —— 漏了的话"最近修改时间"永远不动，
        # 排查"是谁什么时候改的"时完全没用。
        now = timezone.now()
        updated = UserTablePref.objects.filter(
            user=user, view=view).update(updated_at=now, **values)
        if updated:
            return
        try:
            # 嵌套 atomic 建一个 savepoint：唯一约束冲突时只回滚这一小段，
            # 外层事务还能继续用（否则整个事务被标记为损坏，后续查询报错）。
            with transaction.atomic():
                UserTablePref.objects.create(user=user, view=view, **values)
        except IntegrityError:
            # 并发下对方刚插进去了 —— 本次请求的意图（把这些字段变成 values）
            # 依旧成立，覆盖成自己的值就行。这不是"掩盖错误"：
            # 最后一次保存生效，与单人反复拖动的语义一致。
            UserTablePref.objects.filter(
                user=user, view=view).update(updated_at=now, **values)


def _safe_order(row):
    """读出该行的列顺序，形状不对时退回空数组。

    为什么要这一层：库里可能有历史上的手改数据（Admin 里手动改过 JSON）。
    把 `{"a": 1}` 直接返回给前端，前端 `.map` 会抛异常 → 整个表格不渲染，
    而用户看到的只是"这页白了"，没有任何线索指向一条偏好数据。
    """
    if row is None or not isinstance(row.col_order, list):
        return []
    return row.col_order


def _safe_width(row):
    """读出该行的列宽，形状不对时退回空对象（理由同 _safe_order）。"""
    if row is None or not isinstance(row.col_width, dict):
        return {}
    return row.col_width


def _pref_payload(view, row):
    """组装接口返回体：GET 和 PUT 共用，保证两条路径的字段**完全一致**。

    共用是刻意的：如果 GET 返回三个字段、PUT 只返回两个，
    前端 PUT 后用返回值覆盖本地缓存时就会把第三个字段抹成 undefined，
    表现为"存完列宽，列顺序丢了"。
    """
    return {"view": view, "col_order": _safe_order(row),
            "col_width": _safe_width(row)}


@api_view(["GET", "PUT"])
@permission_classes([IsAuthenticated])
def table_pref(request):
    """列表页的**列顺序 + 列宽**（个人偏好，跟着账号走）。

    接口形状（前端已按此开发，字段名不要改）：
        GET /api/v1/common/table-pref/?view=workorders
            -> 200 {"view": "workorders",
                    "col_order": ["wo_no", "product", ...],
                    "col_width": {"wo_no": 212, "product": 126}}
        PUT /api/v1/common/table-pref/
            body {"view": "workorders", "col_order": [...]}
            body {"view": "workorders", "col_width": {...}}
            body {"view": "workorders", "col_order": [...], "col_width": {...}}
            -> 200 上述三个字段（写入后的**最终状态**，服务端说了算）

    ## 没存过时返回 200 + 空值，**不是 404**

    "没存过"是一种正常的初始状态，不是错误。返回 404 会带来两个麻烦：
    浏览器控制台一片红（用户以为系统坏了）、前端的 catch 分支被当成异常路径，
    而它实际要说的话只是"用代码里的默认顺序/默认宽度"。
    用 200 + `col_order: []` / `col_width: {}` 表达，前端一行
    `if (!order.length) 用默认` 就够了。

    ## 只读自己的，绝不接受 user 参数

    这是个人偏好，任何登录用户都能改**自己的**，也只该看到自己的。
    所以查询条件里**写死** `user=request.user`，完全不从请求里取用户标识 ——
    一旦支持 `?user=5`，就等于开了个"读别人偏好"的水平越权口子
    （危害不大，但这种口子会被照抄到别的接口上，那才是真问题）。
    也**不加超管限制**：这是个人设置，不是系统配置（对比 menu_layout 那种
    改一次影响所有人的全局配置才需要 is_superuser）。

    ## PUT 是**部分更新**（本接口最关键的一条）

    | 请求体                        | 行为                              |
    |-------------------------------|-----------------------------------|
    | {view, col_order}             | 只写 col_order，col_width 原样不动 |
    | {view, col_width}             | 只写 col_width，col_order 原样不动 |
    | {view, col_order, col_width}  | 两个都写                          |
    | {view}                        | 400（没说改什么，不能瞎猜）        |

    为什么必须这样：前端拖列顺序时只发 col_order、拖列宽时只发 col_width。
    如果沿用"没给就当空值"的全量覆盖语义，用户改顺序就会把辛苦调好的列宽**清空**，
    而且**没有任何报错** —— 下次打开发现宽度全变了，用户只会觉得"这系统时好时坏"。
    这是"接口返回 200 但数据没按预期落库"这一类最坏的失败方式，测试里专门钉住了。

    判定"没给这个字段"和"给了空值"的方式很简单也很难写错：
        `"col_order" in request.data`
    —— 用**键是否存在**判断有没有提到这个字段，再看值是不是空。
    绝不能写成 `if request.data.get("col_order"):`：那样
    "给了空数组"（用户点"恢复默认"）会和"根本没给"混成同一条路径，
    两种意图完全不同的操作被当成同一件事处理。

    ## 空值 = 清除**该项**（不是删整行）

    · `col_order: []` 且没提 col_width → 只把 col_order 置空（保留 col_width）
    · `col_width: {}` 且没提 col_order → 只把 col_width 置空（保留 col_order）
    · 两个都空（两个都给空，或给空 + 库里另一个本来就是空）
      → 删行，与原来的"空数组 = 删行"一致：空行只会攒垃圾，
        `updated_at` 还会不断刷新让人误判"最近有人改过"。

    只清一项时**不删行**：删行会把另一项一起丢掉 ——
    用户点"恢复默认列顺序"，结果列宽也没了，这是明显的 bug。
    """
    if request.method == "GET":
        view, err = _clean_view(request.query_params.get("view"))
        if err:
            return Response({"detail": err}, status=400)
        row = UserTablePref.objects.filter(
            user=request.user, view=view).first()
        # 两个字段各做一次防御性再过滤：理论上写入口已经保证了形状，
        # 但库里可能有历史上的手改数据。用 isinstance 兜一下，
        # 避免把脏数据直接丢给前端导致 JS 报错
        # （`.map is not a function` / `Object.entries(null)`）。
        return Response(_pref_payload(view, row))

    # ---- PUT ----
    # 请求体不是对象时（比如直接把一个 JSON 数组当 body 发过来），
    # request.data 会是 list，后面 `.get("view")` 直接 AttributeError → 500。
    # 这只多三行，但把"客户端发错了"从 500 拉回 400：
    # 500 的信号是"服务端有 bug"，用户/运维会去翻服务器日志，
    # 而真相是请求格式不对 —— 错误码必须指向真正的问题所在。
    if not hasattr(request.data, "get"):
        return Response({"detail": "请求体必须是 JSON 对象"}, status=400)

    view, err = _clean_view(request.data.get("view"))
    if err:
        return Response({"detail": err}, status=400)

    # 键存在 = 这次请求提到了这个字段（可以为空值）；键不存在 = 这次不动它。
    # 见 docstring"部分更新"一节：这个判断是本接口的核心。
    has_order = "col_order" in request.data
    has_width = "col_width" in request.data
    if not has_order and not has_width:
        return Response(
            {"detail": "col_order 或 col_width 至少给一个"}, status=400)

    values = {}          # 这次真正要写的列（只放请求里提到的）
    if has_order:
        col_order, err = _clean_col_order(request.data.get("col_order"))
        if err:
            return Response({"detail": err}, status=400)
        values["col_order"] = col_order
    if has_width:
        col_width, err = _clean_col_width(request.data.get("col_width"))
        if err:
            return Response({"detail": err}, status=400)
        values["col_width"] = col_width

    # ---- 决定"删行"还是"写"-- 需要知道另一项当前是什么 ----
    # 注意：这里读出来的值**只用来判断"清空后这行还有没有意义"**，
    # 绝不参与写回 —— 写回只用上面的 values（只含请求里提到的字段）。
    # 如果拿它拼成完整对象整体写回，就把"两个标签页互相覆盖"的 bug 又装回去了。
    existing = UserTablePref.objects.filter(
        user=request.user, view=view).first()
    final_order = values["col_order"] if has_order else _safe_order(existing)
    final_width = values["col_width"] if has_width else _safe_width(existing)

    if not final_order and not final_width:
        # 两项都空 = 这行没有任何信息量 → 删掉（见 docstring）。
        UserTablePref.objects.filter(user=request.user, view=view).delete()
        return Response({"view": view, "col_order": [], "col_width": {}})

    _upsert_pref(request.user, view, **values)
    # 返回 PUT 后的最终状态（而不是 {"ok": true}）：前端可以直接用这个
    # 结果覆盖本地缓存。省一次 GET，也避免"本地改了但服务端没存上"时
    # 两边不一致 —— 返回最终状态等于让服务端说了算。
    # 重新查一次库而不是拼内存里的值：部分更新时"另一项"的真实值只有库知道，
    # 自己拼容易拼错，而拼错了前端就会拿这个错值覆盖自己的缓存。
    row = UserTablePref.objects.filter(user=request.user, view=view).first()
    return Response(_pref_payload(view, row))


# ==================== 搜索字段清单（前端下拉的选项） ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def search_fields(request):
    """GET /api/v1/common/search-fields/?view=<PAGES 里的页面 key>

    返回：
        {"view": "workorders",
         "fields": [{"key": "id", "label": "ID", "kind": "id"},
                    {"key": "wo_no", "label": "工单号", "kind": "text"}]}

    ## 为什么字段名要由后端给，而不是写在前端

    字段名是**后端的事实**（`customer__name` 这种 ORM 路径前端根本不该知道）。
    写在前端就有两个必然的坏结果：
      · 后端改了字段/改名，前端漏改 → 下拉里选得到、搜了却是 400 或空结果，
        而页面上没有任何报错能指向"这份清单过期了"；
      · 前端为了"搜得到"只能把 ORM 字段名硬编码在 JS 里，等于把表结构
        抄了一份到浏览器上 —— 以后想改字段必须先发前端版本。

    所以清单只有一个来源：各 app 的 `XXX_SEARCH_FIELDS`，
    再在 `common/search.py::_load_registry` 里登记 view key。

    ## 未登记的 view → 400

    400 而不是 200 + 空数组：前端据此"静默退化为只有全部字段"（不弹错），
    而排查的人从状态码就能分清"这页没做字段搜索"和"这页字段一个都没有"。
    `id` 恒定在第一位，`kind` 让前端知道该换成"ID 只能是数字"的提示 ——
    这些判断属于后端（哪种字段怎么输入），不该散到前端去猜。
    """
    view, err = _clean_view(request.query_params.get("view"))
    if err:
        return Response({"detail": err}, status=400)
    return Response(search_fields_payload(view))


# ==================== 品牌 logo（公开只读端点） ====================
def brand_logo(request):
    """GET /brand/logo/ —— 返回当前生效的 logo 图片字节。

    ## 为什么 logo 要单独开一个端点，而不是配 MEDIA_URL

    `config/settings.py` 里**故意**没配 `MEDIA_URL`、也没在 urls.py 里加
    `static(settings.MEDIA_URL, ...)`。原因是 media 目录里还躺着孪生场景用的
    .glb 模型文件 —— 把整个 media 挂成静态目录，等于任何人（不登录）都能
    按文件名把模型拖走。这个决定没变，现在也不变。

    但 logo 不一样：**它是公开素材**。登录页在"未登录"状态下就要显示它，
    所以它不能走"带权限校验的接口"。于是这里只给 brand/ 这一张图开一扇小门：

        · 只服务 SiteConfig.logo 指向的那一个文件（不接受任何路径参数，
          所以没有目录穿越的可能 —— 路径完全来自数据库，不来自 URL）；
        · 只放行图片扩展名（LOGO_TYPES），并按扩展名写死 Content-Type
          + `X-Content-Type-Options: nosniff`；
        · 加 `Cache-Control: public, max-age=86400`（logo 是静态素材，
          一天一次请求足够）+ ETag（文件变了才重新下载）。

    ## ⚠ 这是刻意的：**不是**"media 开门了"

    其它 media 文件（孪生模型、将来的附件）仍然不许裸露。要下载它们，
    应该照这个端点的样子单独开一个**带鉴权**的接口，而不是回到 MEDIA_URL。
    这条注释是写给下一个人的：看到"这里能公开取文件"时，
    千万不要顺手把 MEDIA_URL 打开来"统一一下"。

    ## 三种响应

    - 有上传文件 → 200 + 文件字节 + ETag；`If-None-Match` 命中 → 304（省流量）
    - 没上传文件 → 302 到内置 static 图（调用方通常不会走到这里，
      因为模板里 `logo_url` 直接给的就是 static 地址）
    - 文件被删了/扩展名不在白名单 → 404（**不**静默退回内置图：
      静默退回会让人以为"上传成功了"，而实际上后台里放着一个永远不会生效的文件）
    """
    cfg = SiteConfig.load()

    # 没上传 → 302 到内置静态图
    if not cfg.logo:
        return HttpResponseRedirect(
            cfg.logo_static or "/static/img/logo-mes.svg")

    ctype = logo_content_type(cfg.logo.name)
    if not ctype:
        # 扩展名不在白名单：宁可 404 也不把未知文件当网页吐出去
        return HttpResponse(
            "logo 文件格式不在白名单内（支持 svg/png/jpg/jpeg/webp/gif）",
            status=404, content_type="text/plain; charset=utf-8")

    etag = logo_etag(cfg)
    cache_control = "public, max-age=86400"

    # ---- 协商缓存：浏览器带着上次的 ETag 来问"变了吗" ----
    if etag and _etag_matches(request.headers.get("If-None-Match"), etag):
        resp = HttpResponseNotModified()
        resp["ETag"] = etag
        resp["Cache-Control"] = cache_control
        return resp

    try:
        fh = open(cfg.logo.path, "rb")
    except OSError:
        # 数据库里有记录、磁盘上没有文件（换机器只拷了库/误删）。
        # 明确报 404，不 500 —— 一个 logo 缺失不该让整页崩掉。
        return HttpResponse("logo 文件不存在，请在后台重新上传",
                            status=404, content_type="text/plain; charset=utf-8")

    resp = FileResponse(fh, content_type=ctype)
    if etag:
        resp["ETag"] = etag
    resp["Cache-Control"] = cache_control
    # 按扩展名写死的 Content-Type 已经足够可信，再补一条 nosniff 防止
    # 老浏览器"猜"成别的类型（尤其 SVG 里可以内嵌脚本）
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


def _etag_matches(if_none_match, etag):
    """If-None-Match 的匹配规则（够用就好，但几个坑要避）。

    · `*` 表示"只要资源存在就算命中"；
    · 浏览器可能发一串（逗号分隔），命中任意一个即可；
    · 弱校验前缀 `W/` 要去掉再比 —— ETag 是按文件 mtime 算的强校验，
      但我们不该因为对方加了 W/ 就判"不匹配"而白白重传一张图。
    """
    if not if_none_match:
        return False
    if if_none_match.strip() == "*":
        return True
    for part in if_none_match.split(","):
        candidate = part.strip()
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == etag:
            return True
    return False
