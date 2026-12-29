"""WCS API：设备台账 + 任务派工。

**为什么不把派工放进 wms**：派工要校验设备（存在/启用/急停），
而 `wms` 不许依赖 `wcs`。所以"读任务"在 wms（`/wms/tasks/`），
"派给哪台设备"在 wcs（`/wcs/tasks/{id}/assign/`）。
"""

from django.db.models import Case, Count, IntegerField, Q, Value, When
from rest_framework import viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.scope import scoped, visible_workshops
from wcs.models import ControlAccess, WcsEquipment, heartbeat_state
from wcs.serializers import EquipmentAlarmSerializer, EquipmentSerializer
from wcs.services import get_active_equipment, push_task_to_device


class EquipmentPagination(PageNumberPagination):
    """设备台账专用分页：一页 200 条。

    为什么不用全局的 20：示例台账有 170 条，20/页要翻 9 次，
    而"看看四向车有幾台、分布在哪"是这块页面的主要用法 ——
    翻页会把这种"扫一眼"的动作打断。200 足够装下全量，又留了增长余量。
    """

    page_size = 200


class EquipmentViewSet(viewsets.ModelViewSet):
    """设备台账。车间过滤按**设备所属仓**；不属于任何仓的设备（车间输送线）
    对所有人可见 —— 与仓库/库位的 shared 规则一致。"""

    serializer_class = EquipmentSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]
    pagination_class = EquipmentPagination

    def get_queryset(self):
        # annotate 而不是逐行 count：列表页"南向接入"这一列要显示每台设备
        # 挂了几个 Device。逐行 `.count()` 是 N+1，20 行就是 20 条 SQL ——
        # 它不会报错，只是越用越慢，所以在这里一次算完。
        qs = WcsEquipment.objects.select_related("warehouse").annotate(
            iot_device_n=Count("iot_devices"))
        shops = visible_workshops()
        if shops is not None:
            qs = qs.filter(warehouse__workshop__in=list(shops) + [""])

        # ---- 筛选（2026-10-21，配合「仓储设备」页）----
        # 台账有 170 条、跨 3 个库区 11 种类型，没有筛选等于只能靠肉眼翻。
        # 参数名与前端 PAGES.storage_equipments.filters 的 key 一一对应。
        p = self.request.query_params
        # ---- 口径收敛（2026-11-12）：列表默认只给"要接控制的设备" ----
        # 台账里有 170 行，其中货架、显示屏、触摸屏、称重模块、KBK 行吊
        # 不联网也不受控。这一页要回答的是"哪些设备我接得进来、控得住"，
        # 把资产卡片混进来会让一半的行看着像设备、实际没有通讯口。
        #
        # 只在 list 上过滤，**不动 retrieve**：详情页按 pk/code 取单条，
        # 被过滤就会 404，而"点开货架看规格"是完全正常的操作。
        # access 的三种取值：connected（默认）/ all / none。
        if self.action == "list":
            acc = (p.get("access") or "connected").strip()
            if acc == "connected":
                qs = qs.filter(control_access__in=[ControlAccess.WCS,
                                                   ControlAccess.IOT])
            elif acc == "none":
                qs = qs.filter(control_access=ControlAccess.NONE)
            # acc == "all"：不过滤，用于"资产台账全量"导出与核对
        tp = (p.get("equipment_type") or "").strip()
        if tp:
            qs = qs.filter(equipment_type=tp)
        # 作业环节筛选（2026-11-12）：入库 / 库内 / 出库 / 通用。
        # 允许逗号分隔多选（入库口的人常常同时关心入库段和通用段）。
        stg = (p.get("stage") or "").strip()
        if stg:
            qs = qs.filter(stage__in=[s for s in stg.split(",") if s])
        lib = (p.get("library") or "").strip()
        if lib:
            qs = qs.filter(library=lib)
        st = (p.get("status") or "").strip()
        if st:
            qs = qs.filter(status=st)
        kw = (p.get("kw") or "").strip()
        if kw:
            # 搜编号/名称/品牌/型号：现场找人问"那台 A 品牌的提升机"时，
            # 四个字段里任意一个都能命中，不用记编号。
            qs = qs.filter(
                Q(code__icontains=kw) | Q(name__icontains=kw)
                | Q(brand__icontains=kw) | Q(model_no__icontains=kw)
                | Q(location_desc__icontains=kw))
        # 排序：库区 → 类型 → 编号（2026-10-21）。
        # 为什么不用 code 字母序：附件（ATT-xx）会排到最前面，
        # 而用户打开台账最想先看到"堆垛机/四向车/提升机"这些主力设备。
        # 按业务视角排：先分库区（堆垛机库→多穿库→车间），再按执行设备的
        # 重要度排，附件垫底。
        lib_case = Case(
            When(library="stacker", then=Value(0)),
            When(library="multi", then=Value(1)),
            default=Value(2), output_field=IntegerField())
        type_case = Case(
            When(equipment_type="stacker", then=Value(0)),
            When(equipment_type="shuttle", then=Value(1)),
            When(equipment_type="lift", then=Value(2)),
            When(equipment_type="rgv", then=Value(3)),
            When(equipment_type="conveyor", then=Value(4)),
            When(equipment_type="hoist", then=Value(5)),
            When(equipment_type="lifter", then=Value(6)),
            When(equipment_type="agv", then=Value(7)),
            When(equipment_type="depalletizer", then=Value(8)),
            When(equipment_type="rack", then=Value(9)),
            default=Value(10), output_field=IntegerField())
        return qs.annotate(_lib=lib_case, _tp=type_case).order_by(
            "_lib", "_tp", "code")

    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        """把一条**任务**派给这台设备。路径参数是设备 id，body 传 task。

        为什么参数放 body 而不是路径：一条任务只能派给一台设备，
        而"哪台设备"要经过 `get_active_equipment` 的校验（存在/启用/急停），
        校验属于这里；任务本身的状态校验属于 `wms.assign_task_to_equipment`。
        """
        from wms.views import manual_move_authorized, scoped_tasks
        from wms.services import assign_task_to_equipment

        if not manual_move_authorized(request.user):
            return Response({"detail": "没有仓储任务操作权限"}, status=403)
        equipment = self.get_object()
        task_id = request.data.get("task")
        task = scoped_tasks().filter(pk=task_id).first()
        if task is None:
            return Response({"detail": "任务不存在或不可见"}, status=404)
        try:
            get_active_equipment(equipment.code)       # 设备侧校验
            assign_task_to_equipment(task, equipment.code,
                                     operator=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        task.refresh_from_db()
        # 记账完成后再下发（2026-11-12）。下发结果单独返回、**不回滚派工**：
        # 数据库里"已派给某台"是事实，设备收没收到是另一件事；
        # 回滚会把"派了但没动"变成"根本没派"，而现场东西可能已经动了。
        dispatch = push_task_to_device(task, equipment)
        return Response({"task_no": task.task_no, "status": task.status,
                         "executor": task.executor, "dispatch": dispatch})


# ==================== 任务池（WMS 任务 → WCS 设备） ====================
# ⚠ 这个视图放在 **wcs** 而不是 wms，原因是一条架构判据：
# `wcs/tests.py::test_wms_does_not_import_wcs` 禁止 `wms/` 反向依赖 `wcs`
# （设备层将来可能独立部署）。而任务池要 join 两边的数据 —— 依赖方向只能是
# wcs → wms，所以视图落在 wcs，路由在 config/urls.py 给它挂 /api/v1/wms/ 前缀
# 的别名（用户契约要求那个 URL）。
TASK_POOL_STATUSES = ("pending", "assigned", "running", "failed")


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def task_pool(request):
    """任务池：在办任务 + 设备状态，一条链看全。

    ## `exception` 用的是现成的 `failed`
    `TaskStatus` 里有 `failed`（失败）/`cancelled`（已取消）。
    只有 `failed` 算"异常待处理"：`cancelled` 是人主动作废的正常终态，
    把它算成异常会让异常计数永远清不掉（作废的单不会自己消失）。
    所以 counts 的 `exception` = `failed`，**没有新增枚举值**。

    ## 为什么 tasks 不含 done / cancelled
    任务池是"现在要干什么"，不是历史台账。历史查询走 `/wms/tasks/?status=`。
    """
    from wms.models import TaskStatus, WarehouseTask
    from wms.views import _fmt_qty, scoped_tasks, can_complete_manual_move, manual_move_authorized
    from wms.services import can_assign_task_to_equipment
    from common.scope import scoped
    from wms.models import Location

    base = scoped_tasks()   # 与 /wms/tasks/ 共用同一份可见性实现
    counts = {}
    for key, st in (("pending", TaskStatus.PENDING),
                    ("assigned", TaskStatus.ASSIGNED),
                    ("running", TaskStatus.RUNNING),
                    ("exception", TaskStatus.FAILED)):
        counts[key] = base.filter(status=st).count()

    tasks_qs = (base.filter(status__in=TASK_POOL_STATUSES)
                .select_related("from_location__warehouse", "to_location__warehouse", "transfer_line__order", "inbound_line__order", "inbound_line__production_claim__turnover_label")
                .order_by("-created_at")[:200])
    tasks_qs = list(tasks_qs)
    location_ids = {pk for t in tasks_qs for pk in (t.from_location_id, t.to_location_id) if pk}
    visible_locations = set(scoped(Location, "warehouse__workshop", shared=True).filter(
        pk__in=location_ids).values_list("pk", flat=True))
    manual_authorized = manual_move_authorized(request.user)
    def production_label(task):
        line = task.inbound_line if task.inbound_line_id else task.transfer_line if task.transfer_line_id else None
        claim = getattr(line, 'production_claim', None) if line else None
        return claim.turnover_label.label_no if claim and claim.turnover_label_id else ''
    tasks = [{
        "id": t.pk, "task_no": t.task_no,
        "task_type": t.task_type,
        "task_type_display": t.get_task_type_display(),
        "status": t.status, "status_display": t.get_status_display(),
        # 这张表**没有** priority 字段，所以给 null 而不是编一个 0：
        # 前端把 null 显示成"未设"，编 0 会让人以为"优先级最低"。
        "priority": None,
        "from_location": (t.from_location.code if t.from_location else ""),
        "to_location": (t.to_location.code if t.to_location else ""),
        "material_code": t.material_code,
        "material_name": getattr(t, "material_name", "") or "",
        "qty": _fmt_qty(t.quantity),
        # executor 形如 `wcs:CONV-01` / `human:3` / 空
        "executor": t.executor,
        "equipment_code": (t.executor.split(":", 1)[1]
                           if t.executor.startswith("wcs:") else ""),
        "created_at": t.created_at,
        "fault_code": t.fault_code,
        "can_manual_complete": can_complete_manual_move(t, manual_authorized, visible_locations),
        "can_assign_equipment": bool(manual_authorized and can_assign_task_to_equipment(t)),
        "can_prepare_production": bool(manual_authorized and t.source_type == 'production_request' and t.status == TaskStatus.PENDING and not t.executor),
        "production_warehouse": t.inbound_line.order.warehouse_id if t.source_type == 'production_request' and t.inbound_line_id else None,
        "production_label": production_label(t),
        "production_transfer": bool(t.transfer_line_id and hasattr(t.transfer_line.order, 'production_request')),

    } for t in tasks_qs]

    # 每台设备"正在跑什么"：一次查询建映射，避免每台设备一条 SQL
    running_by_equipment = {}
    for t in (WarehouseTask.objects
              .filter(status=TaskStatus.RUNNING,
                      executor__startswith="wcs:")
              .only("task_no", "executor")):
        running_by_equipment.setdefault(t.executor.split(":", 1)[1], t.task_no)

    equipment = []
    # 任务池只给"能被派工的设备"。原来取全量 170 条，货架/显示屏/称重模块
    # 也在列表里 —— 它们永远不会出现在 running_by_equipment 里，
    # 于是页面上多出几十行"永远空闲"的假设备。
    for eq in WcsEquipment.objects.filter(
            control_access__in=[ControlAccess.WCS, ControlAccess.IOT]
    ).order_by("code"):
        hb = heartbeat_state(eq)
        equipment.append({
            "code": eq.code, "name": eq.name,
            "type": eq.equipment_type,
            "type_display": eq.get_equipment_type_display(),
            "status": eq.status,
            "status_display": eq.get_status_display(),
            "current_task_no": running_by_equipment.get(eq.code, ""),
            "last_heartbeat": eq.last_seen_at,
            # online 只表示"心跳正常"，与 status 是**两件事**：
            # fault 的设备心跳可能还在（坏了但没断线），online 的设备也可能心跳超时。
            "online": hb == "ok",
            "heartbeat": hb,
            "is_active": eq.is_active,
        })

    return Response({"counts": counts, "tasks": tasks, "equipment": equipment})


# ==================== 设备报警 ====================
class EquipmentAlarmViewSet(viewsets.ReadOnlyModelViewSet):
    """报警列表（只读）。写入口只有两个动作 + 上报接口。

    为什么不给 PATCH：报警是**事实记录**。允许改等级就能把"严重"降成"提示"，
    而那种改动不留下任何痕迹 —— 事后追"这条为什么没处理"会查不到。
    """
    serializer_class = EquipmentAlarmSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        from wcs.models import EquipmentAlarm

        qs = EquipmentAlarm.objects.select_related("equipment")
        level = self.request.query_params.get("level", "")
        status = self.request.query_params.get("status", "")
        eq = self.request.query_params.get("equipment", "")
        if level:
            qs = qs.filter(level=level)
        if status:
            qs = qs.filter(status=status)
        if eq:
            qs = qs.filter(equipment_id=eq)
        return qs.order_by("-occurred_at", "-id")

    def _action(self, request, pk, fn, **kwargs):
        from wcs.models import IllegalTransition

        alarm = self.get_object()
        try:
            fn(alarm, **kwargs)
        except IllegalTransition as e:
            return Response({"detail": str(e)}, status=400)
        alarm.refresh_from_db()
        return Response(self.get_serializer(alarm).data)

    @action(detail=True, methods=["post"])
    def ack(self, request, pk=None):
        from wcs.services import ack_alarm

        return self._action(request, pk, ack_alarm,
                            by=request.user.get_full_name()
                            or request.user.username)

    @action(detail=True, methods=["post"])
    def clear(self, request, pk=None):
        from wcs.services import clear_alarm

        return self._action(request, pk, clear_alarm,
                            by=request.user.get_full_name()
                            or request.user.username)


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def alarm_report(request):
    """设备/网关上报报警：{equipment_code, alarm_code, level?, message, occurred_at?}

    与心跳同一风格：**按设备编号定位**，不让网关持有内部 id
    （id 会随重建库变化，而设备编号不会）。
    幂等策略见 `wcs.services.report_alarm`：同一设备同一报警码的未清除记录会被更新，
    不会把列表刷满。
    """
    from wcs.services import report_alarm

    equipment_code = (request.data.get("equipment_code") or "").strip()
    alarm_code = (request.data.get("alarm_code") or "").strip()
    message = (request.data.get("message") or "").strip()
    if not equipment_code or not alarm_code:
        return Response({"detail": "equipment_code 与 alarm_code 都必须提供"},
                        status=400)
    if not message:
        return Response({"detail": "报警内容（message）不能为空 —— "
                                   "只说「有报警」等于没说"},
                        status=400)
    try:
        alarm = report_alarm(
            equipment_code, alarm_code, message,
            level=request.data.get("level") or "warning",
            occurred_at=request.data.get("occurred_at") or None,
            actor=request.user.username)
    except ValueError as e:
        return Response({"detail": str(e)}, status=400)
    return Response(EquipmentAlarmSerializer(alarm).data, status=201)


# ============================================================
# 设备实时位置（2026-10-31，P2）
# ============================================================
def _position_equipment():
    """Workshop visibility plus shared conveyor lines that have no warehouse."""
    qs = scoped(WcsEquipment, "warehouse__workshop")
    if visible_workshops():
        qs = qs | WcsEquipment.objects.filter(warehouse__isnull=True)
    return qs


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def equipment_position(request, code):
    """设备位置上报 —— **一个契约，不关心来源**。

    AGV 走 IoT 平台（机器人调度系统 RCS 的实时位置接口）；
    立库里的四向车 / RGV 走 WCS + 室内定位（WiFi+RFID）。它们都调这一个端点：

        POST /api/v1/wcs/equipments/<code>/position/
        {"x": 12.4, "y": 3.8, "z": 0, "source": "agv_rcs"}

    响应里回显"已记录 + 服务端时间"，让采集端能对时；采集端本地时钟跑偏时，
    前端看到的车会**一直提前或滞后**，而这种偏差不报错、只是"看着别扭"。

    位置为最新值，默认 TTL 120 秒（见 `wcs/positions.py`）；数据库模式供多进程共享。
    """
    from django.utils import timezone as _tz
    from wcs import positions

    if not _position_equipment().filter(code=code).exists():
        return Response({"detail": "设备不存在或不可见"}, status=404)
    if not isinstance(request.data, dict):
        return Response({"detail": "请提供设备位置及来源"}, status=400)
    try:
        source = positions.normalize_source(request.data.get("source", ""))
        if source.casefold() == "iot":
            raise ValueError("物联采集来源仅允许通过设备采集通道上报")
        entry = positions.put(code, request.data.get("x"), request.data.get("y"),
                              request.data.get("z", 0), source=source)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)
    return Response({
        "code": code,
        "x": entry["x"], "y": entry["y"], "z": entry["z"],
        "source": entry["source"],
        "server_time": _tz.now().isoformat(),
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def equipment_positions(request):
    """当前所有"还没过期"的设备位置（前端轮询用）。

    过期的**不返回**（掉线的车会从画面上消失，而不是永远停在最后一格）。
    带 ``age_seconds`` 让前端能自己决定"多旧的数据需要淡出"。
    """
    from wcs import positions

    rows = positions.snapshot()
    if rows:
        allowed = set(_position_equipment().filter(
            code__in=[row["code"] for row in rows]).values_list("code", flat=True))
        rows = [row for row in rows if row["code"] in allowed]
    return Response({"count": len(rows), "data": rows,
                     "ttl_seconds": positions.TTL_SECONDS})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def equipment_trajectory(request, code):
    """Replay a single source within an explicit historical window."""
    from django.utils.dateparse import parse_datetime
    from django.utils.timezone import is_naive
    from wcs import positions

    equipment = _position_equipment().filter(code=code).first()
    if equipment is None:
        return Response({"detail": "设备不存在或不可见"}, status=404)
    if not positions._database_enabled():
        return Response({"detail": "当前未启用轨迹存储，请联系管理员"}, status=503)

    params = request.query_params
    try:
        source = positions.normalize_source(params.get("source", ""))
        if not source:
            raise ValueError("请选择位置来源")
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)
    try:
        seconds = int(params.get("seconds", "3600"))
        horizon = int(params.get("horizon", "5"))
        if not (1 <= seconds <= 86400 and 1 <= horizon <= 10):
            raise ValueError
    except ValueError:
        return Response({"detail": "查询时长须为 1 至 86400 秒，预测时长须为 1 至 10 秒的整数"},
                        status=400)

    end = None
    if "end" in params:
        try:
            parsed = parse_datetime(params["end"])
            if parsed is None or is_naive(parsed):
                raise ValueError
            end = parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            return Response({"detail": "请选择包含时区的结束时间"}, status=400)
    return Response({"data": positions.trajectory(equipment, source, seconds, end, horizon)})
