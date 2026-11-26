"""孪生只读接口（P0-a 的 4 条）。

为什么全部只读
------------
P0-a 的交付目标是"300 台设备先有孪生身份、模型文件有地方放"，
**维护入口是 `/admin/twin/`**，不是这些接口。这里只做"把已经有的东西列出来"：
一旦接口能写，就得先有整套校验/状态机/权限，而那是 P0-b 的事。

四条端点
--------
GET /api/v1/twin/assets/            资产列表（q / status / page / page_size）
GET /api/v1/twin/assets/<id>/       资产详情（含版本列表 + 组件数）
GET /api/v1/twin/nodes/             节点列表（q / node_type / zone / missing_model）
GET /api/v1/twin/semantic-types/    组件语义字典（9 行）

三条纪律（每条都对应一个坑）
--------------------------
1. **分页，绝不一次吐 300 行**：默认 50、上限 200。参数不合法就 400 ——
   静默改成 50 会让调用方以为"我传的 page_size 生效了"，然后在"为什么只有 50 条"上耗半小时。
2. **车间收口走 `common.scope.scoped()`**，不手写 filter：手写必然漏，
   漏的那一处就是跨车间数据泄露。
3. **端点里不做业务判断**（不折算、不推送、不写库）：业务一旦进了视图，
   改界面就等于改业务；同一套判断在 admin 里还得再写一遍，两份必然漂移。

响应形状统一为 `{"total": n, "items": [...]}`（+ 节点列表多一个 `counts`）。

  ⚠ 字段名必须是 **items**，不是 DRF 习惯的 results。
    本项目 SPA 的通用列表渲染器只认 `items`（见 static/js/app.js 的取数分支），
    写成 results 的表现是：**右上"共 340 条"是对的，表格里却是空的**
    —— 2026-10-22 三个孪生页就是这么"看起来做完了、其实一条没显示"的。
    这种错最贵的地方在于它不报错：总数有、分页有，只有行没了。
`total` 是**筛选后**的总数，`counts` 是**筛选前**的覆盖率 —— 这两个数含义不同，
所以名字必须不同（DDL §12.4 的"字段名纪律"）。
"""

from django.db.models import Count, Prefetch, Q
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.fields import DateTimeField as _DRFDateTimeField
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.scope import scoped
from twin.constants import DEVICE_NODE_VALUES, NodeType
from twin.models import (TwinAssetComponent, TwinAssetNode, TwinAssetVersion,
                         TwinLightweightJob, TwinModelAsset, TwinScene,
                         TwinSceneRelease, TwinSemanticType)
from twin.serializers import (TwinModelAssetDetailSerializer,
                              TwinModelAssetListSerializer)
from twin.services import node_coverage

PAGE_SIZE_DEFAULT = 50
#: 上限 200：300 台设备按 200/页也要 2 页 —— 这是刻意的，
#: "一次拿全量"的需求应该走"导出"，而不是把分页上限调到 10000。
PAGE_SIZE_MAX = 200

#: 时间格式化的唯一出口（见 `_node_row` 的注释）。
_DT_FIELD = _DRFDateTimeField()


# ==================== 分页与参数 ====================
def _int_param(request, name, default):
    """取整数查询参数；不合法就 400。

    为什么不用"取不到就回落默认值"：
        前端把 `page_size=2OO`（字母 O）写错时，回落会安静地给 50 条，
        前端以为拿到了 200 条 —— 于是"少了一半数据"这种 bug 只能靠肉眼发现。
    """
    raw = (request.query_params.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValidationError({name: f"必须是整数，收到 {raw!r}"})


def _paging(request):
    page = _int_param(request, "page", 1)
    size = _int_param(request, "page_size", PAGE_SIZE_DEFAULT)
    if page < 1:
        raise ValidationError({"page": "从 1 开始"})
    if not 1 <= size <= PAGE_SIZE_MAX:
        raise ValidationError({"page_size": f"取值范围 1~{PAGE_SIZE_MAX}，收到 {size}"})
    return page, size


def _paginate(qs, page, size):
    """返回 (总数, 本页对象列表)。

    先 `count()` 再切片的顺序不能反：反了以后 `total` 会变成"本页条数"，
    而前端用它算总页数 —— 于是永远只有 1 页，且**看起来正常**。
    """
    total = qs.count()
    start = (page - 1) * size
    return total, list(qs[start:start + size])


# ==================== 资产 ====================
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def asset_list(request):
    """资产列表（GET）/ 建档（POST）

    ⚠ 为什么写操作挂在**列表路径**上，而不是 /assets/create/：
      项目的通用表单弹窗按 REST 约定 POST 到 `cfg.endpoint`、PATCH 到
      `endpoint + id + "/"`。另开一条 create 路径，前端就得为这一页写专属提交逻辑 ——
      那就是"每个页面各自发明一套"的开始。
    """
    if request.method == "POST":
        return _asset_create(request)
    """资产列表：`?q=`（编码/名称模糊）、`?status=`（版本状态）、`?page=`、`?page_size=`。"""
    page, size = _paging(request)
    p = request.query_params

    from .runtime_views import assets_in_scope
    qs = assets_in_scope()
    if p.get('include_pending') != '1':
        qs = qs.filter(is_staging=False)
    qs = qs.prefetch_related(
        # 只预取一次版本，序列化时不再逐行查库
        Prefetch("versions", queryset=TwinAssetVersion.objects.filter(import_confirmed=True).order_by("id")),
    ).order_by("code")

    keyword = (p.get("q") or p.get("kw") or "").strip()
    if keyword:
        qs = qs.filter(Q(code__icontains=keyword) | Q(name__icontains=keyword))

    status = (p.get("status") or "").strip()
    if status:
        # 状态在**版本**表上，不在资产表上（DDL §12.5 明确点名这个坑）。
        # `distinct()` 必须加：一个资产有多版同状态时，join 会把它重复成多行 ——
        # 于是"总数"虚高、同一行出现两次，而列表页看起来只是"数据有点怪"。
        qs = qs.filter(versions__status=status).distinct()

    total, rows = _paginate(qs, page, size)
    return Response({"total": total,
                     "items": TwinModelAssetListSerializer(rows, many=True).data})


@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def asset_detail(request, pk):
    if request.method in ("PATCH", "DELETE"):
        return _asset_update(request, pk)
    """资产详情：版本列表 + 组件数 + 被发布锁定的版本数。"""
    # 用 scoped() 而不是裸 get_object_or_404：车间用户不该能靠猜 id 读到别车间的资产。
    # 查不到时给 404（不给 403）：403 等于告诉对方"这个 id 存在，只是不是你的"。
    from .runtime_views import assets_in_scope
    asset = assets_in_scope().filter(pk=pk).first()
    if asset is None:
        raise NotFound(f"资产 {pk} 不存在或无权查看")

    # 版本表按 (asset, id) 有索引，一个资产十几版到头，不做分页
    component_count = TwinAssetComponent.objects.filter(
        asset_version__asset=asset).count()
    # 被发布锁定的版本数：`release_links` 是 TwinSceneReleaseVersion 的反向关联名。
    # 这个数回答的是"这版能不能删" —— 被发布锁住的版本，DB 会 PROTECT 拒绝删除。
    ref_count = TwinAssetVersion.objects.filter(
        asset=asset, release_links__isnull=False).distinct().count()

    return Response(TwinModelAssetDetailSerializer(
        asset,
        context={"component_count": component_count, "ref_count": ref_count},
    ).data)


# ==================== 节点 ====================
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def node_list(request):
    if request.method == "POST":
        # 节点是**派生**的（空间树 + 设备台账算出），手工新建 = 第二份真值。
        # 明确拒绝并说清正解，别让它建出幽灵节点。
        return Response({"detail": "孪生节点是派生的，不能手工新建；"
                                  "请用「同步节点」从空间树与设备台账生成。"},
                        status=400)
    """节点列表：`?q=`、`?node_type=`、`?zone=`、`?missing_model=true|false`、分页。

    `counts` 是**筛选前**的覆盖率三个数（`node_total` / `model_ready_total` /
    `model_missing_total`）；`total` 是**筛选后**的总数。
    两个数不同名不是为了好看 —— 混成一个的话，运维看到 `total=300` 会以为
    "有 300 台已经有模型了"。
    """
    page, size = _paging(request)
    p = request.query_params

    base = scoped(TwinAssetNode, "space_zone__workshop").select_related(
        "machine", "wcs_equipment", "space_zone", "asset_version")
    # ⚠ counts 必须在应用 q / node_type / zone 之前算：它是"全厂覆盖率"，
    #   不是一个筛选结果的条数。先算后筛 —— 顺序反了，筛选一次覆盖率就"变好"。
    counts = node_coverage(base)

    qs = base
    keyword = (p.get("q") or "").strip()
    if keyword:
        qs = qs.filter(
            Q(code__icontains=keyword)
            | Q(machine__code__icontains=keyword)
            | Q(machine__name__icontains=keyword)
            | Q(wcs_equipment__code__icontains=keyword)
            | Q(wcs_equipment__name__icontains=keyword)
            | Q(space_zone__code__icontains=keyword)
            | Q(space_zone__name__icontains=keyword))

    node_type = (p.get("node_type") or "").strip()
    if node_type:
        if node_type not in NodeType.values:
            # 显式 400：传错类型时如果"静默返回空列表"，前端会以为"这个类型没有数据"，
            # 而不是"我传错了"。
            raise ValidationError({"node_type": f"未知类型 {node_type!r}，"
                                               f"可选 {NodeType.values}"})
        qs = qs.filter(node_type=node_type)

    zone = (p.get("zone") or "").strip()
    if zone:
        # ⚠ 同时接受两种口径：区域 id（数字）与车间码（fabric/bag/...）。
        #   原来只认 id，而页面上的"区域"下拉给的是**车间码** →
        #   选任何一个区域都返回空列表（0 条），且不报错 —— 看起来像"这个区域没有节点"。
        #   现在两种都认：数字按 id 查（分类树点子类走这条），非数字按车间码查（下拉走这条）。
        if zone.isdigit():
            qs = qs.filter(space_zone_id=int(zone))
        else:
            qs = qs.filter(space_zone__workshop=zone)

    missing = (p.get("missing_model") or "").strip().lower()
    if missing in ("1", "true", "yes"):
        qs = qs.filter(node_type__in=DEVICE_NODE_VALUES, asset_version__isnull=True)
    elif missing in ("0", "false", "no"):
        qs = qs.filter(node_type__in=DEVICE_NODE_VALUES, asset_version__isnull=False)

    total, rows = _paginate(qs.order_by("code"), page, size)
    # IoT 设备名：一次批量反查（每行查一次就是 N+1）
    from openplatform.models import Device
    codes = {n.dp_device_code for n in rows if n.dp_device_code}
    dev_map = {d.code: d.name for d in Device.objects.filter(code__in=codes)} if codes else {}
    return Response({"total": total, "counts": counts,
                     "items": [_node_row(n, dev_map) for n in rows]})


def _node_row(node, dev_map=None):
    """节点行 —— **白名单**逐字段拼。为什么不用 ModelSerializer：`meta` / `biz_*` /
    `dp_*` 这些内部配置不该出现在列表里（列表是给人扫的，不是导出配置）。

    `name` 是**派生的**（节点表没有 name 列）：机台名 / 设备名 / 区名，都没有就退编码。
    `is_bindable` = 有没有绑定配置（`binding_kind` 非空）——
    ⚠ 它不是一列，只是 `binding_kind` 的布尔投影，所以不存在"两份真值"。
    """
    dev_map = dev_map or {}
    if node.machine_id:
        name = f"{node.machine.code} {node.machine.name}"
        machine_code, equipment_code = node.machine.code, ""
    elif node.wcs_equipment_id:
        name = f"{node.wcs_equipment.code} {node.wcs_equipment.name}"
        machine_code, equipment_code = "", node.wcs_equipment.code
    elif node.space_zone_id:
        name, machine_code, equipment_code = node.space_zone.name, "", ""
    else:
        name, machine_code, equipment_code = node.code, "", ""

    zone = node.space_zone
    return {
        "id": node.pk,
        "code": node.code,
        "name": name,
        "node_type": node.node_type,
        "node_type_label": node.get_node_type_display(),
        "space_zone": ({"id": zone.pk, "code": zone.code, "name": zone.name}
                       if zone else None),
        "machine_code": machine_code,
        "equipment_code": equipment_code,
        "has_model": node.renderable,
        "is_bindable": node.binding_kind is not None,
        # IoT 设备（弱对齐的结果）：dp_device_code 是**已有的**数据点设备字段，
        # 这里只是把它读出来给人看 —— 不新增列，避免"两份真值"。
        "iot_device_code": node.dp_device_code,
        "iot_device_name": dev_map.get(node.dp_device_code, ""),
        # 点位级：节点上挂的是设备的**哪一个测点**
        "iot_point": node.dp_identifier,
        # 用 DRF 的字段做格式化，而不是手写 strftime：
        #   时间格式的唯一来源是 settings.REST_FRAMEWORK["DATETIME_FORMAT"]，
        #   手写一份 strftime 就等于多一份会漂移的格式定义
        #   （而"某个接口的时间少了个 T"在前端只会表现为排序错乱）。
        "updated_at": _DT_FIELD.to_representation(node.updated_at),
    }


# ==================== 语义字典 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def semantic_type_list(request):
    """组件语义字典（9 行）。

    为什么不做分页：9 行、总大小 <1KB，且前端是拿它做下拉选项的 ——
    给下拉做分页等于让用户翻页选类型。
    """
    rows = TwinSemanticType.objects.order_by("sort_order", "code")
    results = [{
        # ⚠ 必须带 `id`：通用列表用 `row.id` 做 x-for 的 key。
        #   少了它 → 9 行的 key 全是 undefined → **只渲染出 1 行**，
        #   而右上角"共 9 条"仍然正确。2026-10-22 就是这样：数字对、表格只有一行。
        #   这类错不报错、不空白，最难发现。
        "id": t.id,
        "code": t.code,
        "name": t.name,
        "is_bindable_default": t.is_bindable_default,
        "description": t.remark,
        "is_active": t.is_active,
    } for t in rows]
    return Response({"total": len(results), "items": results})


# ==================== 写操作：同步节点（2026-10-22）====================
# 为什么先只做这一个写接口：
#   孪生节点是**从空间树 + 设备台账派生**的，不是手录的。
#   主数据一变（新增机台、调整区域归属），节点必须跟着重算 ——
#   在那之前只能由工程师在服务器上跑 `manage.py twin_rebuild_nodes`，
#   而"打开页面看到 340 个节点"和"这些节点是不是最新的"是两件事。
#
#   这一个按钮解决的是：**看完能刷新**，且刷完知道动了多少（created/updated/skipped）。
from twin import services as _twin_services


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def node_rebuild(request):
    """由空间树重新生成/更新孪生节点（幂等）。返回本次的新增/更新/跳过数。

    ⚠ 幂等：跑两次第二遍应该 created=0。
      所以前端拿到 created>0 才能说"同步了 N 台新设备"，
      created=0 且 updated>0 只能说"已是最新（只刷新了归属/名称）"。
      —— 这两种情况对用户的含义完全不同，不能统一说"同步成功"。
    """
    dry = bool(request.data.get("dry_run")) if hasattr(request, "data") else False
    try:
        stat = _twin_services.rebuild_nodes(dry_run=dry)
    except Exception as exc:                       # noqa: BLE001 —— 要说清是哪一步失败
        return Response({"detail": f"同步失败：{exc}"}, status=500)
    if isinstance(stat, dict):
        stat = dict(stat)
        stat["dry_run"] = dry
    return Response(stat or {})


# ==================== 场景 / 发布 / 轻量化任务（2026-10-22）====================
# 三条都是**只读列表**：它们的写入口在各自的地方（场景在后台 / 发布是动作 /
# 任务是上传时自动入队）。这里只解决"看得见"，
# 因为在此之前这三个页根本没有接口 —— 菜单挂着、点进去空白。

def _dt(v):
    """时间统一格式：本地时区。UTC 直出会早 8 小时，而它看起来完全正常。"""
    if not v:
        return ""
    try:
        return timezone.localtime(v).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return v.strftime("%Y-%m-%d %H:%M")


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def scene_list(request):
    """场景列表（GET）/ 建档（POST）。写挂列表路径的理由同 asset_list。"""
    if request.method == "POST":
        return _scene_create(request)
    """场景列表。附带每个场景的**节点数**与最新发布单号 ——
    这两个数是判断"这个场景配没配、发没发"的唯一依据，
    让用户点进详情才知道，等于每次都要多点两下。"""
    page, size = _paging(request)
    qs = TwinScene.objects.select_related("building", "floor_level").order_by("-id")

    kw = (request.query_params.get("q") or "").strip()
    if kw:
        qs = qs.filter(Q(code__icontains=kw) | Q(name__icontains=kw))
    level = (request.query_params.get("precision_level") or "").strip()
    if level:
        qs = qs.filter(precision_level=level)
    active = (request.query_params.get("is_active") or "").strip()
    if active in ("true", "false"):
        qs = qs.filter(is_active=(active == "true"))

    total, rows = _paginate(qs, page, size)

    # 一次查出本页每个场景的节点数（避免 N+1）
    ids = [s.id for s in rows]
    counts = dict(TwinAssetNode.objects.filter(scene_id__in=ids)
                  .values_list("scene_id").annotate(n=Count("id")))
    rels = {r.id: r.release_no for r in TwinSceneRelease.objects.filter(
        id__in=[s.latest_release_id for s in rows if s.latest_release_id])}

    items = [{
        "id": s.id,
        "code": s.code,
        "name": s.name,
        "precision_level": s.precision_level,
        "precision_display": s.get_precision_level_display(),
        "building": getattr(s.building, "name", "") or "",
        "floor": getattr(s.floor_level, "name", "") or "",
        "node_count": counts.get(s.id, 0),
        "latest_release": rels.get(s.latest_release_id, "") if s.latest_release_id else "",
        "is_active": s.is_active,
        "updated_at": _dt(s.updated_at),
    } for s in rows]
    return Response({"total": total, "items": items})


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def scene_detail(request, pk):
    return _scene_update(request, pk)


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def release_list(request):
    """发布记录（**只读**：发布/撤销都是动作，不在这里改）"""
    page, size = _paging(request)
    qs = TwinSceneRelease.objects.select_related("scene", "published_by").order_by("-id")

    kw = (request.query_params.get("q") or "").strip()
    if kw:
        qs = qs.filter(Q(release_no__icontains=kw) | Q(scene__code__icontains=kw))
    status_v = (request.query_params.get("status") or "").strip()
    if status_v:
        qs = qs.filter(status=status_v)

    total, rows = _paginate(qs, page, size)
    items = [{
        "id": r.id,
        "release_no": r.release_no,
        "scene_code": getattr(r.scene, "code", ""),
        "scene_name": getattr(r.scene, "name", ""),
        "status": r.status,
        "status_display": r.get_status_display(),
        "node_count": r.node_count,
        "triangle_total": r.triangle_total,
        "binding_count": r.binding_count,
        "published_at": _dt(r.published_at),
        "published_by": getattr(r.published_by, "username", "") or "",
        "revoked_at": _dt(r.revoked_at),
    } for r in rows]
    return Response({"total": total, "items": items})


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def job_list(request):
    """轻量化任务列表。

    ⚠ 这个页最重要的用途是**发现卡死**：`status=running` 且 `started_at`
      明显早于"现在"的那条，就是 DDL §14.1 说的死锁面。
      所以 `queued_at` / `finished_at` 必须照实给，不许只给 status。
    """
    page, size = _paging(request)
    from .runtime_views import assets_in_scope
    qs = TwinLightweightJob.objects.filter(asset_version__asset__in=assets_in_scope()).select_related(
        "asset_version", "asset_version__asset").order_by("-id")

    status_v = (request.query_params.get("status") or "").strip()
    if status_v:
        qs = qs.filter(status=status_v)
    mode = (request.query_params.get("mode") or "").strip()
    if mode:
        qs = qs.filter(mode=mode)

    total, rows = _paginate(qs, page, size)
    items = [{
        "id": j.id,
        "asset_code": getattr(getattr(j.asset_version, "asset", None), "code", ""),
        "version_no": getattr(j.asset_version, "version_no", ""),
        "mode": j.mode,
        "mode_display": j.get_mode_display(),
        "status": j.status,
        "status_display": j.get_status_display(),
        "triggered_by": j.triggered_by,
        "triggered_by_display": j.get_triggered_by_display(),
        "attempt_count": j.attempt_count,
        "timeout_sec": j.timeout_sec,
        "queued_at": _dt(j.queued_at),
        "finished_at": _dt(j.finished_at),
        # 键必须叫 `error`：前端列配置（static/js/app.js::twin_jobs.cols）
        # 的 prop 就是这个名，改名等于那一列静默空掉。
        # 但取值只能来自模型真有的字段 —— `TwinLightweightJob` 上**没有** `error`
        # （只有 error_code / error_message），以前这里写成 `j.error`，
        # 结果是 `GET /api/v1/twin/jobs/` **只要有任意一行任务就 500**。
        # 为什么长期没被发现：那条覆盖这页的测试在夹具缺版本时 `skipTest` 掉了，
        # 空集分支又是绿的 —— 于是"有数据就 500"整整躲过一次又一次全量。
        # error_code 兜底：只有机读码没有摘要时，至少让运维看见一个码。
        "error": (j.error_message or j.error_code or "")[:120],
    } for j in rows]
    return Response({"total": total, "items": items})


# ==================== 写操作：资产 / 场景（2026-10-22）====================
# 为什么要加：这两页原来的"新建"直接跳 /admin/ —— 用户明确要求"功能就放在当前页面"。
# 只做**建档与改基本信息**；文件上传、精度级联动校验等仍在后台/服务层。

#: 可写字段白名单。用白名单而不是黑名单：模型的字段会越长越多，
#: 黑名单的做法是"新加一列就自动可写"——那是最容易出事的方向。
ASSET_WRITABLE = {"code", "name", "asset_type", "source_format",
                  "is_active", "remark"}
SCENE_WRITABLE = {"code", "name", "precision_level", "building",
                  "floor_level", "is_active", "remark"}


def _clean(data, allowed):
    """只取白名单里出现的键；空字符串保持空（不要自作聪明转 None）。"""
    return {k: v for k, v in (data or {}).items() if k in allowed}


def _asset_create(request):
    from twin.models import TwinModelAsset
    data = _clean(request.data, ASSET_WRITABLE)
    code = (data.get("code") or "").strip()
    name = (data.get("name") or "").strip()
    if not code:
        return Response({"detail": "资产编码不能为空"}, status=400)
    if not name:
        return Response({"detail": "资产名称不能为空"}, status=400)
    if TwinModelAsset.objects.filter(code=code).exists():
        return Response({"detail": f"资产编码已存在：{code}"}, status=400)
    obj = TwinModelAsset.objects.create(
        code=code, name=name,
        asset_type=data.get("asset_type") or "equipment",
        source_format=data.get("source_format") or "glb",
        is_active=bool(data.get("is_active", True)),
        remark=(data.get("remark") or "")[:256],
        created_by=request.user,
    )
    return Response({"id": obj.id, "code": obj.code, "name": obj.name},
                    status=201)


def _asset_update(request, pk):
    from twin.models import TwinModelAsset
    from .runtime_views import assets_in_scope
    try:
        obj = assets_in_scope().get(pk=pk)
    except TwinModelAsset.DoesNotExist:
        return Response({"detail": "资产不存在"}, status=404)
    if request.method == "DELETE":
        from .deletion import delete_asset
        delete_asset(obj)
        return Response(status=204)

    data = _clean(request.data, ASSET_WRITABLE)
    if "code" in data:
        code = (data["code"] or "").strip()
        if not code:
            return Response({"detail": "资产编码不能为空"}, status=400)
        if TwinModelAsset.objects.exclude(pk=obj.pk).filter(code=code).exists():
            return Response({"detail": f"资产编码已存在：{code}"}, status=400)
        if code != obj.code:
            return Response({'detail': '资产编码建档后不可修改'}, status=400)
    if "name" in data:
        obj.name = (data["name"] or "").strip() or obj.name
    for f in ("asset_type", "source_format"):
        if f in data and data[f]:
            setattr(obj, f, data[f])
    if "is_active" in data:
        obj.is_active = bool(data["is_active"])
    if "remark" in data:
        obj.remark = (data["remark"] or "")[:256]
    obj.updated_by = request.user
    obj.save()
    return Response({"id": obj.id, "code": obj.code, "name": obj.name})


def _scene_create(request):
    from twin.models import TwinScene
    data = _clean(request.data, SCENE_WRITABLE)
    code = (data.get("code") or "").strip()
    name = (data.get("name") or "").strip()
    if not code:
        return Response({"detail": "场景编码不能为空"}, status=400)
    if not name:
        return Response({"detail": "场景名称不能为空"}, status=400)
    if TwinScene.objects.filter(code=code).exists():
        return Response({"detail": f"场景编码已存在：{code}"}, status=400)
    level = data.get("precision_level") or "L3"
    obj = TwinScene.objects.create(
        code=code, name=name, precision_level=level,
        building_id=data.get("building") or None,
        floor_level_id=data.get("floor_level") or None,
        is_active=bool(data.get("is_active", True)),
        remark=(data.get("remark") or "")[:256],
        created_by=request.user,
    )
    return Response({"id": obj.id, "code": obj.code, "name": obj.name},
                    status=201)


def _scene_update(request, pk):
    from twin.models import TwinScene
    try:
        obj = TwinScene.objects.get(pk=pk)
    except TwinScene.DoesNotExist:
        return Response({"detail": "场景不存在"}, status=404)
    if request.method == "DELETE":
        if obj.releases.exists():
            return Response(
                {"detail": "该场景已有发布记录，不能删除；请改为停用。"}, status=400)
        obj.delete()
        return Response(status=204)

    data = _clean(request.data, SCENE_WRITABLE)
    if "code" in data:
        code = (data["code"] or "").strip()
        if not code:
            return Response({"detail": "场景编码不能为空"}, status=400)
        if TwinScene.objects.exclude(pk=obj.pk).filter(code=code).exists():
            return Response({"detail": f"场景编码已存在：{code}"}, status=400)
        obj.code = code
    if "name" in data:
        obj.name = (data["name"] or "").strip() or obj.name
    if data.get("precision_level"):
        obj.precision_level = data["precision_level"]
    if "building" in data:
        obj.building_id = data["building"] or None
    if "floor_level" in data:
        obj.floor_level_id = data["floor_level"] or None
    if "is_active" in data:
        obj.is_active = bool(data["is_active"])
    if "remark" in data:
        obj.remark = (data["remark"] or "")[:256]
    obj.updated_by = request.user
    obj.save()
    return Response({"id": obj.id, "code": obj.code, "name": obj.name})


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def node_tree(request):
    """孪生节点的**分类树**（大类 → 子类），供节点页折叠展示。

    为什么分两层而不是直接给筛选项：
      节点有 340 个、五种类型、分布在 8 个车间。给两个下拉（类型 / 区域），
      用户要先想"它是设备还是机台"、再想"在哪个区"；
      而树把这两层摆出来，点一下就到位。
    大类 = 节点类型（区域轮廓 / 生产机台 / 仓储设备 / 参数化格口 / 纯模型）
    子类 = 所属区域（没挂区域的归「未归属」）

    ⚠ 计数基于**全厂**（与列表同一 scope），不是当前筛选结果 ——
      否则每点一次子树，其他子树的数就变，越看越乱。
    """
    base = scoped(TwinAssetNode, "space_zone__workshop").select_related("space_zone")
    from twin.constants import equipment_category
    buckets = {}
    for n in base:
        top = n.get_node_type_display() if hasattr(n, "get_node_type_display") else n.node_type
        # 子类：**按设备主类型分**（用户 2026-10-22 要求）。
        #   仓储设备 → 主类型（调度与搬运 / 输送系统 / 存取与提升 …）
        #   生产机台 → 所属车间（机台没有"设备主类型"，车间是最接近的一层）
        #   区域类   → 区域名
        if n.wcs_equipment_id:
            sub = equipment_category(n.wcs_equipment.equipment_type)[1]
        elif n.machine_id:
            sub = n.machine.get_workshop_display() or n.machine.workshop
        else:
            sub = getattr(n.space_zone, "name", "") or "未归属"
        d = buckets.setdefault(n.node_type, {"label": top, "count": 0, "children": {}})
        d["count"] += 1
        c = d["children"].setdefault(sub, {"label": sub, "count": 0, "zone_id": n.space_zone_id})
        c["count"] += 1
        # 设备主类型这一层没法用 zone 筛（同一主类型散在多个区），
        # 所以给它一个"可筛键"：主类型 key + equipment_type 列表。
        if n.wcs_equipment_id:
            c["cat_key"] = equipment_category(n.wcs_equipment.equipment_type)[0]

    tree = []
    for key, d in buckets.items():
        tree.append({
            "key": key,
            "label": d["label"],
            "count": d["count"],
            "children": sorted(d["children"].values(), key=lambda x: (-x["count"], x["label"])),
        })
    tree.sort(key=lambda x: (-x["count"], x["label"]))
    return Response({"tree": tree, "total": base.count()})


@api_view(["PATCH"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def node_detail(request, pk):
    """改节点的 **IoT 设备映射**（只这一件事）。

    为什么只开放这一个字段：节点其余部分都是**派生**的（由空间树与设备台账算出），
    让人手改派生字段 = 两份真值，必然漂。所以 PATCH 的白名单只有映射字段。

    两条校验（弱对齐也要有约束，否则会攒出一堆错映射）：
      ① 编码必须真实存在（IoT 平台里没有这个设备）→ 400，并把可选项提示出来
      ② 一个 IoT 设备只能被一个节点占用 → 400（否则图上会出现两个"同一台"）
    """
    from openplatform.models import Device
    try:
        node = scoped(TwinAssetNode, 'space_zone__workshop').get(pk=pk)
    except TwinAssetNode.DoesNotExist:
        return Response({"detail": "节点不存在"}, status=404)

    data = request.data or {}
    if "dp_device_code" not in data and "dp_identifier" not in data:
        return Response({"detail": "只支持改 IoT 映射（设备 / 点位）"}, status=400)

    code = (data.get("dp_device_code") or "").strip() if "dp_device_code" in data \
        else node.dp_device_code
    identifier = (data.get("dp_identifier") or "").strip() if "dp_identifier" in data \
        else node.dp_identifier

    if not code:
        node.dp_device_code = ""
        node.dp_identifier = ""
        node.save(update_fields=["dp_device_code", "dp_identifier"])
        return Response({"id": node.id, "dp_device_code": "", "dp_identifier": ""})

    from openplatform.views import scoped_devices
    dev = scoped_devices().filter(code=code).first()
    if not dev:
        return Response({"detail": f"IoT 平台里没有设备 {code}"}, status=400)
    dup = TwinAssetNode.objects.exclude(pk=node.pk).filter(dp_device_code=code)
    if dup.exists():
        return Response(
            {"detail": f"设备 {code} 已经映射给节点 {dup.first().code}"}, status=400)

    # 点位级：必须真实存在（设备 + 点位标识）
    if identifier:
        from openplatform.models import DataPoint
        ok_dp = DataPoint.objects.filter(device=dev,
                                        identifier=identifier).exists()
        if not ok_dp:
            avail = list(DataPoint.objects.filter(device=dev)
                         .values_list("identifier", flat=True)[:20])
            return Response({"detail": (
                f"设备 {code} 上没有点位 {identifier}。"
                + (("可用点位：" + "、".join(avail)) if avail else "该设备还没有任何点位"))},
                status=400)

    node.dp_device_code = code
    node.dp_identifier = identifier
    node.save(update_fields=["dp_device_code", "dp_identifier"])
    return Response({"id": node.id, "dp_device_code": code,
                     "dp_identifier": identifier})


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def node_iot_options(request):
    """映射时的候选：现有 IoT 设备 + 按编码规律**推测**的候选。

    为什么要推测：实测三套编码零交集（机台 MC-BA-01 / 仓储设备 CONV-01 /
    IoT 设备 DEV-BA-01），但**车间段与序号是同构的**（BA + 01），
    所以 `MC-BA-01 → DEV-BA-01` 是一条可用的线索。
    推测只作**建议**，不自动写 —— 自动写等于替人做决定，而写错不会报错。
    """
    from openplatform.models import Device
    from openplatform.views import scoped_devices
    devs = list(scoped_devices().order_by("code").values("code", "name"))
    known = {d["code"] for d in devs}
    # 从当前节点反推：MC-BA-01 → DEV-BA-01
    node_code = (request.query_params.get("node") or "").strip()
    guess = ""
    if node_code:
        parts = node_code.split("-")
        if len(parts) >= 2:
            cand = "DEV-" + "-".join(parts[1:])
            if cand in known:
                guess = cand
    mapped = set(TwinAssetNode.objects.exclude(dp_device_code="")
                 .values_list("dp_device_code", flat=True))
    from openplatform.models import DataPoint
    dp_map = {}
    for code_, ident in DataPoint.objects.filter(device__in=scoped_devices()).values_list("device__code", "identifier"):
        dp_map.setdefault(code_, []).append(ident)
    return Response({
        "items": [{"code": d["code"], "name": d["name"],
                    "used": d["code"] in mapped,
                    "points": sorted(dp_map.get(d["code"], []))} for d in devs],
        "guessed": guess,
        "unmapped_nodes": TwinAssetNode.objects.filter(
            node_type__in=DEVICE_NODE_VALUES, dp_device_code="").count(),
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def asset_inspect(request):
    """**上传前的文件体检**（2026-10-22）。

    为什么放在"上传前"而不是"渲染时"：
      · 渲染时才报错 = 客户看到白屏 + 控制台英文报错，再来找我们
      · 超面数 = 现场机器卡死，排查成本极高
    所以这三条（超面数 / KTX2 贴图 / 文件过大）必须在这一步拦住，
    并用**可执行的中文**说清怎么改（判据 V34）。

    用法：multipart 上传，字段名 `file`。
    返回 200 + 体检结论；不合格返回 400 + 同样的 issues（前端据此提示）。
    """
    from twin.glb_inspect import inspect_glb
    f = request.FILES.get("file")
    if f is None:
        return Response({"detail": "请用 multipart 上传文件（字段名 file）"},
                        status=400)
    data = f.read()
    rep = inspect_glb(data)
    rep["filename"] = f.name
    return Response(rep, status=200 if rep["ok"] else 400)
