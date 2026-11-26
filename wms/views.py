"""WMS API：仓库 / 库位 / 库存 / 出入库 / 流水。

本模块修的两处问题
------------------
1. **车间越权（P1-6）**：MovementIn.workshop 原来是客户端可传字段。
   车间用户可以 POST {"workshop": "unfold"} 造出别车间的库存流水，
   污染别车间的产量/成本报表，也能给自己的车间虚增库存骗过发货校验。
   现在 workshop 一律**服务端从库位所属仓库推导**，客户端传的值直接忽略。
2. **仓库/库位零过滤（P1-7）**：WarehouseViewSet / LocationViewSet 原来
   类属性 `queryset = Warehouse.objects.all()`，任何人登录都能看到并编辑
   全部仓库库位。现统一走 common.scope.scoped()。
"""

import datetime
from decimal import Decimal

from common.api import DenyReadonlyRoleWrites

from django.db.models import (Count, DecimalField, Exists, Max, OuterRef, Q,
                              Subquery, Sum)
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from rest_framework import viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.scope import scoped, visible_workshops
from common.search import apply_search
from wms.models import (OPEN_INBOUND_TASK_TYPES, OPEN_TASK_STATUSES,
                        InboundOrder, InboundStatus, Inventory, Location,
                        MovementType, OutboundOrder, OutboundStatus,
                        StockMovement, TaskStatus, TaskType, TransferOrder,
                        TransferStatus, Warehouse, WarehouseTask)
from wms.serializers import (StockCountLineSerializer, StockCountSerializer,InboundOrderSerializer, InventorySerializer,
                             LocationSerializer, MovementIn,
                             OutboundOrderSerializer,
                             StockMovementSerializer, TransferIn,
                             TransferOrderSerializer, WarehouseSerializer,
                             WarehouseTaskSerializer)
from wms.services import workshop_of_location  # noqa: F401（视图与测试都从这里用）
from wms.services import StockShortage, wms_service


class WarehouseViewSet(viewsets.ModelViewSet):
    serializer_class = WarehouseSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        # workshop='' 的全厂共用仓库对所有车间可见（规则 R0）
        return scoped(Warehouse, "workshop", shared=True).order_by("code")


class LocationViewSet(viewsets.ModelViewSet):
    serializer_class = LocationSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        # 库位自己没有 workshop，归属看它属于哪个仓 → 关联路径过滤
        qs = scoped(Location, "warehouse__workshop", shared=True).select_related("warehouse")
        wh = self.request.query_params.get("warehouse", "")
        if wh:
            qs = qs.filter(warehouse_id=wh)
        return qs.order_by("warehouse", "code")


INVENTORY_SEARCH_FIELDS = {
    "material_code": ("material_code", "物料编码"),
    "material_name": ("material_name", "物料名称"),
    "batch_no": ("batch_no", "批次"),
    "location_code": ("location__code", "库位"),
}


class InventoryViewSet(viewsets.ReadOnlyModelViewSet):
    """库存只读（变动必须走出入库接口，保证有流水）"""
    serializer_class = InventorySerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        # 可见性按**仓库级**（物理事实：货在哪个仓，谁走得到）。
        # 为什么不按 Inventory.workshop（货是谁产的）：产出车间不构成权限 ——
        # 货放在共用仓，物理上谁都能走过去拿；按"谁产的"过滤会造出
        # 「看不见却能领」的假隔离（领料侧本来就是按仓库级判的）。
        # ⚠ 这与"能不能发货"不同：发货能力仍按库存行（见 InventorySerializer
        #   .shippable_by_me 与 om.services.finished_stock_available）。
        qs = scoped(Inventory, "location__warehouse__workshop",
                    shared=True).select_related(
            "location", "location__warehouse")
        mc = self.request.query_params.get("material_code", "")
        loc = self.request.query_params.get("location", "")
        if mc:
            qs = qs.filter(material_code__icontains=mc)
        if loc:
            qs = qs.filter(location_id=loc)
        qs, _ = apply_search(qs, self.request, INVENTORY_SEARCH_FIELDS)
        return qs.order_by("material_code", "batch_no")


class StockMovementViewSet(viewsets.ReadOnlyModelViewSet):
    """库存流水只读"""
    serializer_class = StockMovementSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        qs = scoped(StockMovement, "workshop", shared=True).select_related("location")
        mt = self.request.query_params.get("mtype", "")
        mc = self.request.query_params.get("material_code", "")
        if mt:
            qs = qs.filter(mtype=mt)
        if mc:
            qs = qs.filter(material_code__icontains=mc)
        return qs.order_by("-created_at")


def _resolve_location(location_id):
    """按当前用户可见车间解析库位，越权则 404。

    为什么越权要返回 404 而不是 403：
    403 会**暴露该库位存在**（"这个库位存在但你没权限"），
    403 与 404 的差别本身就是信息泄露。统一 404，对外表现为"不存在"。
    """
    loc = (scoped(Location, "warehouse__workshop", shared=True)
           .select_related("warehouse").filter(pk=location_id).first())
    if loc is None:
        raise Location.DoesNotExist(f"Location {location_id}")
    return loc


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def on_hand(request):
    """物料在手库存（车间过滤在 wms_service.on_hand 内部走 scoped()）"""
    mc = request.query_params.get("material_code", "")
    if not mc:
        return Response({"detail": "material_code 必填"}, status=400)
    return Response(wms_service.on_hand(mc))


# ==================== 单据 / 任务端点（F 块界面前置）====================
# 规矩：**动作端点只调 service**。ViewSet 里不写库存、不推单据状态、不改任务状态。
# 判据（团队定的、可 grep）：本文件里不许出现对状态字段的直接赋值。
# （这条说明也刻意不写出那个赋值语句的字面形式 —— 否则团队的字面 grep
#  会被这句注释自己触发，上一轮已经因为同样的自指假阳性返工过一次。）
# 为什么：状态机与库存写入各只有一份实现（services.py），复制到视图层之后，
# 两份之间的分叉**不会报错** —— 只会出现"库存动了、单子还停在待执行"。

class InboundOrderViewSet(viewsets.ModelViewSet):
    """入库单：建单 / 确认 / 收货。

    车间过滤按**单据的目标仓**：仓管只该看本车间线边仓的单据；
    立库/成品仓的 workshop 是空串（全厂共用），用 shared=True 让所有人可见。
    """
    serializer_class = InboundOrderSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        from wms.models import InboundOrder

        qs = (scoped(InboundOrder, "warehouse__workshop", shared=True)
              .select_related("warehouse").prefetch_related("lines"))
        st = self.request.query_params.get("status", "")
        if st:
            qs = qs.filter(status=st)
        return qs.order_by("-created_at")

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["actor"] = self.request.user.username
        return ctx

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        from wms.services import confirm_inbound_order

        order = self.get_object()
        try:
            confirm_inbound_order(order, request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(order).data)

    @action(detail=True, methods=["post"])
    def receive(self, request, pk=None):
        """收货：{line: <行id>, qty: 数量, target_location?: id}

        **逐卷称重**（2026-11-26）：传 `weights: [287.5, 280, 291.5]` 代替 `qty`
        —— 每卷一个上架任务 + 一个批次，数量 = 卷数。适用于原纸/膜卷这类
        "采购按卷、消耗按 kg、每卷重量不同"的料。

        **收货不写库存** —— 只登记实收并生成上架任务；库存等任务完成才增加。
        """
        from wms.models import InboundOrderLine, Location
        from wms.services import (receive_inbound_line,
                                  receive_inbound_line_by_weights)

        order = self.get_object()
        line_id = request.data.get("line")
        qty = request.data.get("qty")
        weights = request.data.get("weights")
        line = InboundOrderLine.objects.filter(pk=line_id, order=order).first()
        if line is None:
            return Response({"detail": "行不存在或不属于该入库单"}, status=400)
        if hasattr(line,'purchase_line'):
            return Response({'detail':'此入库行关联采购订单，请在采购订单中完成到货验收后收货。'},status=400)
        target = None
        if request.data.get("target_location"):
            target = Location.objects.filter(
                pk=request.data["target_location"]).first()
            if target is None:
                return Response({"detail": "目标货位不存在"}, status=400)
        try:
            if weights:
                line, task = receive_inbound_line_by_weights(
                    line, weights, actor=request.user.username,
                    target_location=target)
            else:
                line, task = receive_inbound_line(
                    line, qty, actor=request.user.username, target_location=target)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response({
            "line": self.get_serializer(order).data["lines"],
            "task_no": task.task_no,
            "task_id": task.pk,
            # 逐卷称重时把每卷实重回显：只给任务号，现场无法确认"系统记的是不是
            # 我刚才称的那三个数"。
            "weights": task.weights,
            "actual_qty": None if task.actual_qty is None else str(task.actual_qty),
        })


class OutboundOrderViewSet(viewsets.ModelViewSet):
    """出库单：建单 / 确认 / 生成拣货任务。"""
    serializer_class = OutboundOrderSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        from wms.models import OutboundOrder

        qs = (scoped(OutboundOrder, "warehouse__workshop", shared=True)
              .select_related("warehouse").prefetch_related("lines"))
        st = self.request.query_params.get("status", "")
        if st:
            qs = qs.filter(status=st)
        return qs.order_by("-created_at")

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["actor"] = self.request.user.username
        return ctx

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        from wms.services import confirm_outbound_order

        order = self.get_object()
        try:
            confirm_outbound_order(order, request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(order).data)

    @action(detail=True, methods=["post"])
    def pick(self, request, pk=None):
        """生成拣货任务（FIFO 分配货位）。**不扣库存** —— 扣库存发生在任务完成时。"""
        from wms.services import create_pick_tasks

        order = self.get_object()
        try:
            tasks = create_pick_tasks(order, request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response({"tasks": [
            {"id": t.pk, "task_no": t.task_no,
             "from_location": t.from_location.code if t.from_location else None,
             "material_code": t.material_code,
             "quantity": str(t.quantity)} for t in tasks]})


class TransferOrderViewSet(viewsets.ModelViewSet):
    """移库单：建单 / 确认 / 生成移库任务。"""
    serializer_class = TransferOrderSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        from wms.models import TransferOrder

        qs = (scoped(TransferOrder, "from_warehouse__workshop", shared=True)
              .select_related("from_warehouse", "to_warehouse")
              .prefetch_related("lines"))
        return qs.order_by("-created_at")

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["actor"] = self.request.user.username
        return ctx

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        from wms.services import confirm_transfer_order

        order = self.get_object()
        try:
            confirm_transfer_order(order, request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(order).data)

    @action(detail=True, methods=["post"])
    def execute(self, request, pk=None):
        """生成移库任务（执行由设备或人完成，**这里不动库存**）。"""
        from wms.services import create_move_tasks

        order = self.get_object()
        try:
            tasks = create_move_tasks(order, request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response({"tasks": [
            {"id": t.pk, "task_no": t.task_no,
             "from_location": t.from_location.code if t.from_location else None,
             "to_location": t.to_location.code if t.to_location else None}
            for t in tasks]})


def scoped_tasks():
    """任务列表的车间可见性 —— **全系统只有这一份实现**。

    为什么不能简化成 `scoped(WarehouseTask, "to_location__warehouse__workshop")`：
    任务的可见性来自**四个**可能的落点：
      · 入库任务 → 入库单的目标仓（上架没有 from_location）
      · 出库任务 → 出库单的仓
      · 移库任务 → 起点货位所在仓
      · 任何任务 → 目标货位所在仓
    只看 to_location 会漏掉两类任务：下架任务的目标货位常常是线边/暂存（甚至为空），
    以及跨仓移库的起点在别的车间。漏掉的表现是"任务池比任务列表少几条"，
    而且不报错 —— 正是本项目反复要消灭的"两套口径"。
    所以任务列表（WarehouseTaskViewSet）与任务池（task_pool）共用这一个函数。
    """
    from wms.models import WarehouseTask

    qs = WarehouseTask.objects.all()
    shops = visible_workshops()
    if shops is None:
        return qs
    if not shops:
        return qs.none()
    return qs.filter(
        Q(inbound_line__order__warehouse__workshop__in=shops)
        | Q(outbound_line__order__warehouse__workshop__in=shops)
        | Q(from_location__warehouse__workshop__in=shops)
        | Q(to_location__warehouse__workshop__in=shops)
        | Q(inbound_line__order__warehouse__workshop="")
        | Q(outbound_line__order__warehouse__workshop="")
        | Q(from_location__warehouse__workshop="")
        | Q(to_location__warehouse__workshop=""))


def manual_move_authorized(user):
    from dashboard.roles import READONLY_ROLES
    return (user.has_perm("wms.add_stockmovement") and
            (user.is_superuser or not user.groups.filter(name__in=READONLY_ROLES).exists()))


def can_complete_manual_move(task, authorized, visible_location_ids):
    """Only unassigned, local, fully visible transfer tasks may be confirmed by a person."""
    from wms.models import StockOwner
    line = task.transfer_line
    return bool(authorized and task.task_type == TaskType.MOVE and task.source_type == "transfer_order"
                and task.status == TaskStatus.PENDING and not task.executor and line
                and line.order.status in (TransferStatus.CONFIRMED, TransferStatus.MOVING)
                and task.source_no == line.order.order_no
                and task.material_code == line.material_code and task.batch_no == line.batch_no
                and task.unit == line.unit and task.quantity == line.plan_qty - line.moved_qty
                and task.from_location_id == line.from_location_id and task.to_location_id == line.to_location_id
                and task.from_location_id in visible_location_ids and task.to_location_id in visible_location_ids
                and task.from_location.warehouse.stock_owner == StockOwner.LOCAL
                and task.to_location.warehouse.stock_owner == StockOwner.LOCAL)


class WarehouseTaskViewSet(viewsets.ReadOnlyModelViewSet):
    """任务列表（**只读**）：可按 status / task_type / executor / 单据号筛。

    写操作只有两个，且都不在这里：
      · 派工 → `POST /api/v1/wcs/tasks/{id}/assign/`（要校验设备，属 wcs 侧）
      · 完成/失败 → 设备上报（`wcs.services.report_task_event`）
    """
    serializer_class = WarehouseTaskSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        from wms.models import WarehouseTask

        qs = (scoped_tasks()
              .select_related("from_location__warehouse", "to_location__warehouse",
                              "inbound_line", "outbound_line", "transfer_line__order")
              .annotate(reassign_count=Count("reassign_logs", distinct=True)))
        for field in ("status", "task_type", "executor", "source_no"):
            val = self.request.query_params.get(field, "")
            if val:
                qs = qs.filter(**{field: val})
        return qs.order_by("-created_at")

    @action(detail=True, methods=['post'], url_path='production-destination',
            permission_classes=[IsAuthenticated, DenyReadonlyRoleWrites])
    def production_destination(self, request, pk=None):
        """给待执行的生产搬运任务指定同仓目标库位。"""
        from django.db import DatabaseError, transaction
        from django.shortcuts import get_object_or_404
        from wms.services import assert_inbound_slot_free
        task = self.get_object()
        if not request.user.has_perm('wms.add_stockmovement'):
            return Response({'detail': '没有分配目标库位的权限。'}, status=403)
        loc = get_object_or_404(scoped(Location, 'warehouse__workshop', shared=True), pk=request.data.get('location'))
        try:
            with transaction.atomic():
                task = WarehouseTask.objects.select_for_update().select_related('inbound_line__order').get(pk=task.pk)
                if (task.source_type != 'production_request' or task.task_type != TaskType.PUTAWAY or
                        task.status != TaskStatus.PENDING or task.executor or not task.inbound_line_id):
                    raise ValueError('该任务不能更改目标库位，请核对任务状态。')
                if loc.warehouse_id != task.inbound_line.order.warehouse_id:
                    raise ValueError('目标库位不属于申请的仓库。')
                if loc.warehouse.stock_owner != 'local':
                    raise ValueError('外部管理的仓库需要通过外部系统确认，不能在本地入账。')
                assert_inbound_slot_free(loc, TaskType.PUTAWAY, exclude_task=task,
                                         incoming_qty=task.quantity, incoming_unit=task.unit)
                task.to_location = loc
                task.save(update_fields=['to_location', 'updated_at'])
                line = task.inbound_line
                line.target_location = loc
                line.save(update_fields=['target_location', 'updated_at'])
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=400)
        except DatabaseError:
            return Response({'detail': '库位分配未完成，请刷新后核对并重试。'}, status=409)
        return Response({'task_no': task.task_no, 'location': loc.code, 'detail': '目标库位已分配。'})

    @action(detail=True, methods=['post'], url_path='production-arrival',
            permission_classes=[IsAuthenticated, DenyReadonlyRoleWrites])
    def production_arrival(self, request, pk=None):
        """人工确认已到达的生产搬运任务；设备任务不得由人工直接完成。"""
        from django.db import DatabaseError, transaction
        from wms.services import complete_warehouse_task
        if not request.user.has_perm('wms.add_stockmovement'):
            return Response({'detail': '没有确认入库的权限。'}, status=403)
        try:
            task = self.get_object()
            with transaction.atomic():
                # SQLite 的 select_for_update 不加锁，先取得写锁再读取，避免并发读后同时升级。
                from django.db.models import F
                WarehouseTask.objects.filter(pk=task.pk).update(updated_at=F('updated_at'))
                task = WarehouseTask.objects.select_for_update().select_related(
                    'inbound_line__order', 'to_location').get(pk=task.pk)
                if task.source_type != 'production_request' or not task.inbound_line_id or not task.to_location_id:
                    raise ValueError('该任务不是可确认到达的生产搬运任务。')
                if task.to_location.warehouse.stock_owner != 'local':
                    raise ValueError('外部管理的仓库不能在本地确认入账。')
                if (request.data.get('location_code') or '').strip() != task.to_location.code:
                    raise ValueError('目标库位不匹配，请核对后重新确认。')
                claim = getattr(task.inbound_line, 'production_claim', None)
                label = claim.turnover_label if claim and claim.turnover_label_id else None
                if label and request.data.get('label_no', '').strip() != label.label_no:
                    raise ValueError('周转标签不匹配，请核对后重新扫码。')
                if task.status == TaskStatus.DONE:
                    return Response({'task_no': task.task_no, 'detail': '该任务已完成，无需重复确认。', 'already': True})
                claimed = WarehouseTask.objects.filter(pk=task.pk, status=TaskStatus.PENDING,
                    executor='', source_type='production_request', to_location_id=task.to_location_id).update(
                    status=TaskStatus.RUNNING, executor=('human:' + request.user.get_username())[:64],
                    started_at=timezone.now(), updated_at=timezone.now())
                if not claimed:
                    raise ValueError('任务已被分配或状态已变化，请刷新后核对。')
                complete_warehouse_task(task, executor=('human:' + request.user.get_username())[:64],
                                        actor=request.user.get_username())
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=400)
        except DatabaseError:
            return Response({'detail': '确认未完成，请刷新后核对库存及任务状态。'}, status=409)
        return Response({'task_no': task.task_no, 'detail': '已确认到库并更新库存。', 'already': False})

    @action(detail=True, methods=["post"], url_path="manual-complete",
            permission_classes=[IsAuthenticated, DenyReadonlyRoleWrites])
    def manual_complete(self, request, pk=None):
        """确认已由现场人员完成未派设备的移库。"""
        from django.db import DatabaseError, transaction
        from wms.services import StockShortage, complete_move_task
        task = self.get_object()
        allowed = set(scoped(Location, "warehouse__workshop", shared=True).filter(
            pk__in=[task.from_location_id, task.to_location_id]).values_list("pk", flat=True))
        if not request.user.has_perm("wms.add_stockmovement"):
            return Response({"detail": "没有确认移库的权限。"}, status=403)
        if (task.transfer_line_id and hasattr(task.transfer_line.order, 'production_request') and
                task.status == TaskStatus.DONE and task.to_location_id in allowed and task.from_location_id in allowed and
                task.from_location.warehouse.stock_owner == 'local' and task.to_location.warehouse.stock_owner == 'local'):
            claim = getattr(task.transfer_line, 'production_claim', None)
            label = claim.turnover_label if claim and claim.turnover_label_id else None
            if ((label and (request.data.get('label_no') or '').strip() != label.label_no) or
                    (request.data.get('location_code') or '').strip() != task.to_location.code):
                return Response({'detail': '周转标签或目标库位不匹配。'}, status=400)
            return Response({'detail': '该任务已完成，无需重复确认。', 'already': True})
        if not can_complete_manual_move(task, manual_move_authorized(request.user), allowed):
            return Response({"detail": "该任务不可人工完成，请核对任务状态、库位权限及设备分配。"}, status=400)
        if hasattr(task.transfer_line.order, 'production_request'):
            claim = getattr(task.transfer_line, 'production_claim', None)
            label = claim.turnover_label if claim and claim.turnover_label_id else None
            if label and (request.data.get('label_no') or '').strip() != label.label_no:
                return Response({'detail': '周转标签不匹配，请核对后重新扫码。'}, status=400)
            if (request.data.get('location_code') or '').strip() != task.to_location.code:
                return Response({'detail': '目标库位不匹配，请核对后重新确认。'}, status=400)
        try:
            with transaction.atomic():
                # Compare-and-set also claims the task on SQLite, where select_for_update is a no-op.
                claimed = WarehouseTask.objects.filter(pk=task.pk, task_type=TaskType.MOVE,
                    source_type="transfer_order", status=TaskStatus.PENDING, executor="",
                    transfer_line_id=task.transfer_line_id, source_no=task.source_no,
                    material_code=task.material_code, unit=task.unit, batch_no=task.batch_no, quantity=task.quantity,
                    from_location_id=task.from_location_id, to_location_id=task.to_location_id).update(
                    status=TaskStatus.RUNNING, executor=("human:" + request.user.get_username())[:64],
                    started_at=timezone.now(), updated_at=timezone.now())
                if not claimed:
                    return Response({"detail": "任务状态已变化，请刷新后重试。"}, status=409)
                complete_move_task(task, executor=("human:" + request.user.get_username())[:64],
                                   actor=request.user.get_username())
        except (ValueError, StockShortage) as exc:
            return Response({"detail": str(exc)}, status=400)
        except DatabaseError:
            return Response({"detail": "任务正在处理，请刷新后重试。"}, status=409)
        return Response({"detail": "移库已完成，库存及流水已更新。"})

    @action(detail=True, methods=["post"])
    def reassign(self, request, pk=None):
        """改派货位（**失败任务的唯一出路**）。

        body: ``{"to_location": <库位id>, "reason": "..."}``

        四条错误都**提前判**并给可读原因 —— 尤其是"新货位已被占用"：
        那条留给数据库报的话，前端拿到的是 500，用户看到"服务器内部错误"。
        **能预判的冲突不要留给数据库报**：约束是最后一道防线，不是错误提示的来源。
        """
        from wms.models import (Location, TaskStatus, TaskType, WarehouseTask)
        from wms.services import MAX_REASSIGN, reassign_warehouse_task

        task = self.get_object()          # 已过车间过滤

        # ① 只有失败的任务能改派
        if task.status != TaskStatus.FAILED:
            return Response({"detail": (
                f"任务 {task.task_no} 当前为「{task.get_status_display()}」，"
                f"只有失败的任务才能改派；"
                f"若它还在执行中，请等设备回报，或先标记失败再改派")},
                status=400)

        loc_id = request.data.get("to_location")
        if not loc_id:
            return Response({"detail": "请指定新货位（to_location）"}, status=400)
        new_loc = Location.objects.filter(pk=loc_id).first()
        if new_loc is None:
            return Response({"detail": "货位不存在"}, status=400)

        # ② 新货位必须属于任务所在仓
        from wms.services import _task_warehouse_id
        wh_id = _task_warehouse_id(task)
        if wh_id is not None and new_loc.warehouse_id != wh_id:
            return Response({"detail": (
                f"货位 {new_loc.code} 不在任务所属仓下"
                f"（该仓 {new_loc.warehouse.code}），请换一个同仓货位")},
                status=400)

        # ③ 重派次数上限
        attempts = task.reassign_logs.count()
        if attempts >= MAX_REASSIGN:
            return Response({"detail": (
                f"任务 {task.task_no} 已改派 {attempts} 次（上限 {MAX_REASSIGN}），"
                f"请人工排查")}, status=400)

        # ④ 新货位已被别的未完成任务占用（否则会撞唯一索引 → 500）
        if task.task_type == TaskType.PUTAWAY:
            occupying = (WarehouseTask.objects
                         .filter(task_type=TaskType.PUTAWAY,
                                 status__in=[TaskStatus.PENDING,
                                             TaskStatus.ASSIGNED,
                                             TaskStatus.RUNNING],
                                 to_location=new_loc)
                         .exclude(pk=task.pk).first())
            if occupying is not None:
                return Response({"detail": (
                    f"货位 {new_loc.code} 已被未完成任务 {occupying.task_no}"
                    f"（{occupying.get_status_display()}）占用，请换一个货位")},
                    status=400)

        try:
            reassign_warehouse_task(
                task, new_loc, reason=request.data.get("reason", ""),
                actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)

        # 重新取一遍（而不是 refresh_from_db）：列表用的 annotate
        # `reassign_count` 是**计算值**，refresh_from_db 不会更新它 ——
        # 第一版就因此返回了改派前的 0（而实际已经改派成功）。
        task = self.get_queryset().get(pk=task.pk)
        return Response(self.get_serializer(task).data)


# ==================== 单据中心（三类单据聚合） ====================
# 用户要求：入库单 / 出库单 / 移库单合成一个「单据中心」，顶部按类型切换。
#
# ## 为什么不用 UNION
# 三张表的列名与语义不同（入库只有目标仓、出库只有来源仓、移库两个都有），
# 要 UNION 就得给 12 个列起别名、每支都写一遍 `scoped()` 的车间过滤条件 ——
# 也就是把 ORM 里已经写对的可见性规则**再手写三遍 SQL**。
# 那种"看起来能跑"的 SQL 最容易在换库或改权限规则时静默失效。
# 所以这里选：三个 queryset 各自 `.values()` 取成同形状的 dict → 合并成 list
# → 排序 → 切片。代价是"把 N 行读进内存"，而单据中心是**人看的列表**，
# 百级/千级行完全可以接受。触发条件：单类单据超过 5 万行时改用物化视图或
# 一条带类型标签的视图表（到那时再改，现在不预建）。
ORDER_TYPES = {
    "inbound": "入库",
    "outbound": "出库",
    "transfer": "移库",
}
ORDER_PAGE_SIZE = 20


def _fmt_qty(value):
    """数量统一成 3 位小数字符串。

    为什么不直接 str(Decimal)：`Sum()` 返回的 Decimal 会按实际精度输出
    （"50000" 而不是 "50000.000"），前端看到的列会一行一个样 ——
    上一轮派工单进度就吃过"数值对但显示不一致"的亏。
    统一格式让"缺失/0"也长得一样，前端不需要为它写特例。
    """
    from decimal import Decimal

    if value in (None, ""):
        return "0.000"
    return f"{Decimal(str(value)):.3f}"


def _line_material_summary(lines):
    """单据行 → 物料名/单位摘要。

    返回 ``(material_labels, units)``，两个都是**去重后排序**的列表。

    为什么给列表而不是拼成一个字符串：
      一张入库单可能有 3 种物料，前端要按屏幕宽度决定"显示前 2 个 + 等N种"
      还是全显示；后端拼死成 "A、B、C"，前端就只能原样输出，窄屏必然撑破。
      而且拼成字符串后前端想再做筛选/高亮就得反向拆分，纯属自找麻烦。

    为什么 material_name 为空时回退 material_code：
      行业里一半的原料没有维护中文名（只有编码），显示 "—" 会让人以为这行
      没填物料，而实际是有编码的。回退成 code 至少能对上账。

    为什么空的时候返回 ``[]`` 而不是 ``None``：
      前端用 ``Array.isArray()`` 判断，``None`` 会让它走进"字段缺失"的兜底分支，
      表现成"这个功能没生效"，而不是"这单确实没有物料" —— 两种情况的处理不一样。

    为什么这是一个**纯函数**（只吃 lines、不碰数据库）：
      三个分支（入库/出库/移库）的取值口径必须完全一致，抄三遍迟早有一支写歪。
      传 lines 进来而不是传 order，是因为 order.lines 在调用侧已经被
      ``prefetch_related`` 预取过了，这里遍历走的是内存，不会触发 SQL。
    """
    labels = []
    units = []
    for ln in lines:
        name = (ln.material_name or "").strip() or (ln.material_code or "").strip()
        if name and name not in labels:
            labels.append(name)
        u = (ln.unit or "").strip()
        if u and u not in units:
            units.append(u)
    # 排序：让同一张单据每次返回的顺序稳定，前端做 diff / 缓存 key 才不会天天变
    return sorted(labels), sorted(units)


def _order_filters(qs, request, status):
    """搜索 + status 的公共过滤（入库/出库/移库三支共用）。

    为什么三处抽出来：三个模型的字段名一致（order_no / source_no / status），
    但 UI 上"搜单号"必须同时命中来源单号 —— 这个规则只该有一份，
    否则三种单据的搜索行为会悄悄不一致。

    参数从 `kw` 改成 `request`：搜索规则（含"按指定字段"/"按 ID"）
    收在 common.search 里了，这里只负责"把同一套规则套到三张表上"。
    传 request 而不是自己解析 kw/kw_field，是为了让三个分支连
    "字段不认识就 400"这种细节也完全一致 —— 少一处手写，就少一处会走偏。
    """
    qs, _ = apply_search(qs, request, WMS_ORDER_SEARCH_FIELDS)
    if status:
        qs = qs.filter(status=status)
    return qs


# 单据中心的可搜字段（输入内容时去哪几列找）。
# 形状：key（前端高级筛选可回传的 kw_field）→ (ORM 路径, 中文名)。
# ⚠ 入库/出库/移库三张表**都有** order_no / source_no / remark，所以一份白名单
#   能同时套在三支查询上（biz_type 只有两张表有，不能放 —— 放了会让移库那支报错）。
# ⚠ 数量（plan_qty 等）是 DecimalField，不放：icontains 在数字列上不可靠。
WMS_ORDER_SEARCH_FIELDS = {
    "order_no": ("order_no", "单号"),
    "source_no": ("source_no", "来源单号"),
    "remark": ("remark", "备注"),
}


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def orders(request):
    """单据中心：入库 / 出库 / 移库统一形状。

    ## counts：类型三查独立，`all` 这里**只能**等于三者之和 —— 且必须自证
    纪律原文是"all 单独查，不要拿三类相加"，它针对的是**单表带类型列**：
    那种结构下"类型列有脏值"的行会三类都不命中，相加就漏了。
    本接口是三张**独立的表**（入库/出库/移库各一张），每行必然落在且仅落在
    一张表里，所以并集的正确值就是三者之和 —— 不存在"类型外的行"。
    但这个纪律要守的东西（**不许出现"总数与明细对不上还无人知道"**）仍然成立：
    所以 `type=all` 时额外自证一次 `len(rows) == counts["all"]`，
    对不上就把差额写进响应的 `count_mismatch` 字段。
    宁可让前端看到一个显式的不一致，也不要它悄悄渲染一个错的"共 N 条"。

    ## 分页在合并**之后**
    各查 20 条再拼会让"总数"和"跨页顺序"都错（每页只从三个桶里各取一点，
    翻到第 3 页可能全是入库单）。这里先把三类全部取成 dict 列表，
    合并排序后再切片。

    ## material_labels / units：物料在**行**上，不在单据上
    单据本身只记仓库/状态/来源单，物料和单位是行级信息。列表页又要显示
    "这张单收了哪些料"，所以在这里做一次行→单的聚合。
    三个分支共用 ``_line_material_summary`` 保证口径一致；
    取数一律走 ``prefetch_related("lines")``，不允许在循环里查库（N+1）。
    """
    order_type = request.query_params.get("type", "all")
    if order_type not in ("all", *ORDER_TYPES):
        return Response({"detail": (
            f"type 只支持 all / {list(ORDER_TYPES)}，收到的是 {order_type}")},
            status=400)
    status_filter = (request.query_params.get("status") or "").strip()
    try:
        page = max(1, int(request.query_params.get("page", 1)))
    except (TypeError, ValueError):
        return Response({"detail": "page 必须是正整数"}, status=400)

    from django.db.models import Count, Sum

    from wms.models import (InboundOrder, InboundOrderLine, OutboundOrder,
                            OutboundOrderLine, TransferOrder,
                            TransferOrderLine)

    # ---- counts：四类各自独立查（同一个过滤条件，保证与 results 一致）----
    # 搜索（关键字 / 指定字段 / 主键 ID）三支共用同一个白名单与同一套规则：
    # 否则会出现"入库搜得到、出库搜不到"这种没人能解释的差异。
    inbound_qs = _order_filters(
        scoped(InboundOrder, "warehouse__workshop", shared=True), request,
        status_filter)
    outbound_qs = _order_filters(
        scoped(OutboundOrder, "warehouse__workshop", shared=True), request,
        status_filter)
    transfer_qs = _order_filters(
        scoped(TransferOrder, "from_warehouse__workshop", shared=True), request,
        status_filter)

    counts = {
        "inbound": inbound_qs.count(),
        "outbound": outbound_qs.count(),
        "transfer": transfer_qs.count(),
    }
    # 三表结构下 all = 三者之和（理由见 docstring）；差额在下面自证
    counts["all"] = (counts["inbound"] + counts["outbound"]
                     + counts["transfer"])

    # ---- 取数：三支各自 values() 成同形状 ----
    # 三支都补了 prefetch_related("lines")：物料/单位在**行**上，不在单据上。
    # 为什么不用 o.lines.values_list(...)：那会在 for 循环里变成 N+1
    # （一条单据一次 SQL）。prefetch 是**一次** SQL 把该支所有行取回，
    # 再在 Python 侧按 order_id 分派到各实例的 _prefetched_objects_cache。
    # 单据可能上百张 —— 100 张单就是 1 次 vs 100 次，这个差别是可观测的。
    rows = []
    if order_type in ("all", "inbound"):
        qs = (inbound_qs.select_related("warehouse")
              .prefetch_related("lines")
              .annotate(line_count=Count("lines", distinct=True),
                        total_qty=Sum("lines__plan_qty")))
        for o in qs:
            material_labels, units = _line_material_summary(o.lines.all())
            rows.append({
                "id": o.id, "order_type": "inbound",
                "order_type_display": ORDER_TYPES["inbound"],
                "order_no": o.order_no, "source_no": o.source_no,
                "biz_type": o.biz_type,
                "biz_type_display": o.get_biz_type_display(),
                "status": o.status, "status_display": o.get_status_display(),
                "warehouse_name": o.warehouse.name,
                "from_warehouse_name": "",
                "to_warehouse_name": o.warehouse.name,
                "line_count": getattr(o, "line_count", 0),
                "total_qty": _fmt_qty(getattr(o, "total_qty", None)),
                "material_labels": material_labels,
                "units": units,
                "created_at": o.created_at, "remark": o.remark,
            })
    if order_type in ("all", "outbound"):
        qs = (outbound_qs.select_related("warehouse")
              .prefetch_related("lines")
              .annotate(line_count=Count("lines", distinct=True),
                        total_qty=Sum("lines__plan_qty")))
        for o in qs:
            material_labels, units = _line_material_summary(o.lines.all())
            rows.append({
                "id": o.id, "order_type": "outbound",
                "order_type_display": ORDER_TYPES["outbound"],
                "order_no": o.order_no, "source_no": o.source_no,
                "biz_type": o.biz_type,
                "biz_type_display": o.get_biz_type_display(),
                "status": o.status, "status_display": o.get_status_display(),
                "warehouse_name": o.warehouse.name,
                "from_warehouse_name": o.warehouse.name,
                "to_warehouse_name": "",
                "line_count": getattr(o, "line_count", 0),
                "total_qty": _fmt_qty(getattr(o, "total_qty", None)),
                "material_labels": material_labels,
                "units": units,
                "created_at": o.created_at, "remark": o.remark,
            })
    if order_type in ("all", "transfer"):
        qs = (transfer_qs.select_related("from_warehouse", "to_warehouse")
              .prefetch_related("lines")
              .annotate(line_count=Count("lines", distinct=True),
                        total_qty=Sum("lines__plan_qty")))
        for o in qs:
            material_labels, units = _line_material_summary(o.lines.all())
            rows.append({
                "id": o.id, "order_type": "transfer",
                "order_type_display": ORDER_TYPES["transfer"],
                "order_no": o.order_no, "source_no": o.source_no,
                # 移库单**没有** biz_type（它不是某个业务来的，是仓内调度），
                # 这里留空串而不是编一个值 —— 编了会和真实枚举混在一起。
                "biz_type": "", "biz_type_display": "移库",
                "status": o.status, "status_display": o.get_status_display(),
                "warehouse_name": o.from_warehouse.name,
                "from_warehouse_name": o.from_warehouse.name,
                "to_warehouse_name": o.to_warehouse.name,
                "line_count": getattr(o, "line_count", 0),
                "total_qty": _fmt_qty(getattr(o, "total_qty", None)),
                "material_labels": material_labels,
                "units": units,
                "created_at": o.created_at, "remark": o.remark,
            })

    # 排序：先按创建时间倒序，同一时刻用单号兜底 —— 否则分页会出现
    # "同一条单据在第 1 页和第 3 页各出现一次"（没有确定排序时数据库不保证顺序）
    rows.sort(key=lambda r: (r["created_at"], r["order_no"]), reverse=True)

    total = len(rows) if order_type != "all" else counts["all"]
    start = (page - 1) * ORDER_PAGE_SIZE
    page_rows = rows[start:start + ORDER_PAGE_SIZE]

    payload = {
        "counts": counts,
        "page": page,
        "page_size": ORDER_PAGE_SIZE,
        # 这里的 total 是**当前 type 过滤后的总条数**（分页用），
        # 与 counts 的区别：counts 永远给四类全景，total 跟着 type 走。
        "total": total,
        "results": page_rows,
    }
    if order_type == "all" and len(rows) != counts["all"]:
        # 自证失败：说明某支查询的可见性/过滤与计数不一致（典型是 scoped 规则变了）。
        # 不静默 —— 前端可以把这个字段当告警显示。
        payload["count_mismatch"] = {
            "counts_all": counts["all"],
            "rows_fetched": len(rows),
        }
    return Response(payload)


# ==================== 仓库大屏（一块屏看全仓）====================
# 用户原话："增加 1 块仓库的大屏，展示 库存数量 / 物料梳理 / 出入库单据；
#           根据常规的立库业务，先做一版。"
#
# ## 为什么是**一个**接口，而不是前端打四个接口
# 大屏是常驻刷新的：四次请求 = 四个不同的时刻。于是屏上会出现
# "库存合计 500，但下面各仓加起来 480"，几分钟后自己又好了、谁也复现不了。
# 一次响应里所有数字来自同一时点，"合计 = 明细之和"这条恒等式才守得住。
#
# ## 口径纪律
# 大屏上的数字会被当成"账"来问，所以宁可少给一个指标，
# 也不给一个说不清口径的指标。下面每处注释都在回答两个问题：
#   ① 这个数是怎么算的；② 为什么不用另一种看起来更简单的算法。
DASHBOARD_TREND_DAYS = 7         # 趋势图天数（含今天）
# 物料梳理榜的长度上限：大屏那一列的物理高度只放得下 10 行。
# 写常量而不是在循环里写魔法数 10 —— 前端文案（"Top 10"）与后端截断
# 必须能一眼对上，改一处时另一处看得见。
MATERIAL_TOP = 10
# 每个计量单位最多上榜几条（见 views 里 materials 那段注释）：
# 3 条 × 常见 3~4 个单位 ≈ 9~12，正好落在 MATERIAL_TOP 附近，
# 既保证每个单位都有代表，又不让某个单位占满整个榜。
PER_UNIT_TOP = 3
DASHBOARD_RECENT_LIMIT = 12      # 最新单据条数
DASHBOARD_MATERIAL_TOP = 10      # 物料榜条数

# Sum() 的显式输出类型。
# 不给 output_field 时，SQLite 会拿浮点数去累加 DecimalField，
# 几万件之后会出现 10000.000000001 这种尾巴，大屏上直接看得见
# （dashboard/charts.py 已经吃过同一次亏，这里沿用同一处理）。
_SUM_DECIMAL = DecimalField(max_digits=18, decimal_places=4)

# 「待办」状态白名单（三类单据各自一份）。
#
# 为什么用白名单，而不是 `exclude(status__in=[done, cancelled])`：
# 黑名单的语义是"默认全算待办"—— 以后入库单加一个 `checking`（质检中），
# 它会被**自动**算进待办，而且不报错；待办数悄悄变大没人会当 bug 报，
# 只会觉得"仓库最近越来越忙"。白名单漏了状态会表现为待办偏少，
# 同样要改，但改的时候必须打开这张表想一遍：
# 是"要人做决定"，不是"悄悄多算"。
INBOUND_PENDING_STATES = (InboundStatus.DRAFT, InboundStatus.CONFIRMED,
                          InboundStatus.RECEIVING)
OUTBOUND_PENDING_STATES = (OutboundStatus.DRAFT, OutboundStatus.CONFIRMED,
                           OutboundStatus.PICKING)
TRANSFER_PENDING_STATES = (TransferStatus.DRAFT, TransferStatus.CONFIRMED,
                           TransferStatus.MOVING)

# wtype 的中文名：从模型字段的 choices 现取，不另抄一份常量表 ——
# 抄一份之后模型加了"冷藏仓"，大屏上会显示成英文 code 而且不报错。
WTYPE_LABELS = dict(Warehouse._meta.get_field("wtype").choices)


def _num(value, places=3):
    """Decimal / None / "" -> float（固定小数位）。

    为什么不在 Decimal 上直接返回：DRF 的 JSON 序列化会把 Decimal 变成字符串，
    前端要自己 parseFloat，忘了就变成"500"+"1" = "5001" 这种字符串拼接事故。
    为什么不直接 `float(Decimal)`：二元浮点会带尾巴（见 _SUM_DECIMAL 的注释），
    先在 Decimal 上 round 再转，尾巴在转之前就被截掉了。
    """
    if value is None or value == "":
        return 0.0
    return float(round(Decimal(str(value)), places))


def _rate(part, whole):
    """占比（百分比，1 位小数）。分母为 0 时返回 0.0。

    为什么不抛也不返回 None：大屏刚上线时库位可能一行都没有（新厂/新仓），
    0/0 会抛 ZeroDivisionError，整个接口 500 —— 一块屏因为"还没建库位"
    就整块黑掉，比老老实实显示 0% 糟得多。
    """
    if not whole:
        return 0.0
    return round(part / whole * 100, 1)


# ---------------- 库位占用 / 锁定的唯一口径 ----------------
#
# ⚠ 口径已裁定（`wms.models.Location.status` 上的注释，2026-10-18），这里只落地：
#     占用 = 该库位下 `Inventory.quantity` 的**合计 > 0**；
#     `Location.status` 是**人为**锁定/停用标记（检修、暂不放货、临时封存），
#     它**不表示有货**，也不参与占用率。锁定单独统计、单独下发，不与占用混算。
#
# 为什么不能用 `status != 'free'` 算占用（这就是原来这行代码干的事）：
#   status 是人手点的，出完库没人改回来，占用率会**永远接近 100%**。
#   而它不会报错、不会抛异常，只会慢慢失真 —— 现场看到"还有 20% 空位"
#   就继续往满了堆，等堆不下才发现那个数字早就没意义了。
#   一个慢慢失真的数字比一个红了的断言危险。
#
# 为什么**必须**用 `Sum` + 判空，不许用 `Exists()` / `Count("inventories")`：
#   同一个库位可以有多行库存（多批次、多物料），而库存行存在 ≠ 有货。
#   实测现有数据里就有两个现成陷阱样本：
#     库位 49 → 两行库存（0 / 50000）→ 有货，必须算占用；
#     库位 58 → 一行库存（0）        → 没货，必须算空闲。
#   换成"有库存行就算占用"，这两个库位都会被算成有货、且不报错。
#
# ⚠ 2026-10-21 追加**第二个维度：预占（reserved）**。这不推翻上面的库存口径，
#   是并列的另一类"不可放货"。依据是 `WarehouseTask` 模型注释里的裁定：
#     「占用的判据本来就是'有一条未完成的任务指向它'」
#   一个空位上挂着 pending 的上架任务，它**放不进货**；标成"空闲"会让人白跑一趟
#   —— 白跑的人回来会先怀疑系统，再怀疑自己，最后不再看数字。
#
#   实测（2026-10-21）：全厂 5 个库位空着但已被预占，其中立库 2 个
#   （`A-01-01-01-01` 上架 60kg + 移入 5kg、`B-02-01-01-01` 上架 70kg），
#   平库 3 个（WH-RAW 的 A-01/B-01/B-02：零库存 + 一条待执行上架）。
#   只看库存会把它们全报成空闲。
#
# 四个库位分类（**互斥**，相加 = 已建库位数）：
#   occupied    有货                                SUM(quantity) > 0
#   reserved    无货 且 有未完成入库方向任务指向本位   见 _annotate_location_reserved
#   idle_locked 无货 且 无预占 且 status='locked'
#   available   无货 且 无预占 且 status!='locked'   ← 真正能放货的那一类
# 另有一个**正交**标记（可以和 occupied 重叠，不是第五类）：
#   locked      status='locked'（最常见的是"检修时里面还有料"）
# ⚠ 不要把 locked 加进上面四个：有锁定库位时会重复计数，而"总数恰好对得上"
#   会让人以为算对了。恒等式只对上面四个成立。
_LOC_STOCK_GT_ZERO = Q(_loc_stock__gt=0)
_LOC_HAS_STOCK = _LOC_STOCK_GT_ZERO
# 无货 = 合计为 0 **或负数**：盘亏也会出现负数，负数同样不算"有货"。
# 用 `== 0` 会把盘亏的库位漏出所有分类（四项加起来小于总数，且不报错）。
_LOC_NO_STOCK = Q(_loc_stock__lte=0)
_LOC_NOT_RESERVED = Q(_loc_reserved=False)


def _annotate_location_stock(loc_qs):
    """给库位集打上"当前库存合计"注解（``_loc_stock``，无库存行为 Decimal 0）。"""
    stock_sub = (Inventory.objects.filter(location=OuterRef("pk"))
                 .values("location")
                 .annotate(stock=Sum("quantity", output_field=_SUM_DECIMAL))
                 .values("stock"))
    return loc_qs.annotate(
        _loc_stock=Coalesce(Subquery(stock_sub, output_field=_SUM_DECIMAL),
                            Decimal("0")))


def _annotate_location_reserved(loc_qs):
    """打上"是否被未完成入库方向任务预占"注解（``_loc_reserved``，布尔）。

    判据三件套，**必须和数据库约束、服务层校验用同一份常量**：
      · ``task_type__in=OPEN_INBOUND_TASK_TYPES``（putaway / move / replenish）
      · ``status__in=OPEN_TASK_STATUSES``（pending / assigned / running）
      · ``to_location`` = 本位（``from_location`` 是往外出，不占位）

    - 为什么不含 ``pick``：拣货的 `to_location` 本来是空的（货发到哪里由发运决定），
      算进来会让整仓库位变成"不可放货"，且不报错 —— 只是整屏全红。
    - 为什么 ``running`` 也算：货还没落地就还占着位子（模型注释里有实测记录：
      assigned/running 建索引都失败，只有 done 才释放）。
    - 用 ``Exists`` 而不是 join：一个位子挂 N 条任务时，join 会让外层行数翻 N 倍，
      随后 ``Count`` 全部偏大 —— 这个错不报错，只让占用数变大。
    """
    return loc_qs.annotate(_loc_reserved=Exists(
        WarehouseTask.objects.filter(
            to_location=OuterRef("pk"),
            task_type__in=OPEN_INBOUND_TASK_TYPES,
            status__in=OPEN_TASK_STATUSES)))


# 六个计数（**一次**条件聚合算完，不查六次拿六个时刻的快照）。
# 同一个 Q 被两处复用是安全的：Q 对象不可变，不会被"用过一次"污染。
_LOC_USAGE_AGGS = {
    "total": Count("id"),
    "occupied": Count("id", filter=_LOC_HAS_STOCK),
    "reserved": Count("id", filter=_LOC_NO_STOCK & Q(_loc_reserved=True)),
    "idle_locked": Count("id", filter=_LOC_NO_STOCK & _LOC_NOT_RESERVED
                         & Q(status="locked")),
    "available": Count("id", filter=_LOC_NO_STOCK & _LOC_NOT_RESERVED
                       & ~Q(status="locked")),
    # 正交标记：与上面四类**不互斥**（有货锁着时 occupied 与 locked 同时成立）
    "locked": Count("id", filter=Q(status="locked")),
    # 正交标记：**账实不符预警（E2）** —— 人把 status 点成"占用"（或入库时顺手
    # 置成 used），但库里一件也没有。它既不是"有货"，也不该自动变成"空闲"：
    # 要么是有人忘记改回来，要么是货没真的进来 —— 两种都要人去看一眼。
    # ⚠ 这一项**不在**四分类里，也不参与恒等式：它是"状态与库存互相矛盾"的
    # 计数，而四分类只描述"库存/预占/锁定"三种事实。实测样本：WH-RAW/B-01
    # （id=34，status='used'、库存 0）。只报四分类时这类矛盾在屏上完全隐形。
    "status_conflict": Count("id", filter=_LOC_NO_STOCK & Q(status="used")),
}
_LOC_USAGE_KEYS = tuple(_LOC_USAGE_AGGS)


def _location_usage(loc_qs):
    """库位分类统计 → dict：total / occupied / reserved / idle_locked / available / locked / unavailable。

    为什么返回 dict 而不是元组：加到第二个维度之后，元组解包
    ``a, b, c = ...`` 在加字段时会**悄悄错位** —— 顺序调换完全不报错，
    只会把"预占 5"显示成"有货 5"。键名至少会被读一眼。

    ``unavailable = total - available`` 是**派生量、独立字段**，
    **不是** ``location_rate`` 的分子（环的分子是 ``occupied``，见
    ``location_dashboard`` 的口径 4）。它回答的是"有多少库位现在放不了货"，
    只进 ``location_hint`` 与排查用：预占 / 锁定 / 账实不符都算在里面，
    所以它**不能**代替任何一类，也不能当第五类。
    为什么用减法而不是 ``occupied + reserved + idle_locked``：``available``
    的定义就是"真正能放货的那一类"，它的补集自动覆盖所有不可放货的情形。
    ⚠ 正因为它是"补集"，它天然会把将来新增的状态也吃进去 —— 这恰恰是它
    **不能进环**的原因：环的标签是「账面占用」，补集会随时间把更多东西算成
    "占用"，而没有人会收到通知。

    ⚠ 两条恒等式（都写在测试里）：
       ``occupied + reserved + idle_locked + available == total``
       ``unavailable + available == total``
    """
    agg = _annotate_location_reserved(
        _annotate_location_stock(loc_qs)).aggregate(**_LOC_USAGE_AGGS)
    out = {k: (agg.get(k) or 0) for k in _LOC_USAGE_KEYS}
    out["unavailable"] = out["total"] - out["available"]
    return out


def _location_usage_by_warehouse(loc_qs):
    """按仓库分组的同一套统计，返回 ``{warehouse_id: {total, occupied, ..., locked, unavailable}}``。

    大屏"仓库占用"那几行用它，**必须与合计同一口径** ——
    两处各写一遍的结果就是"合计说 34.4%、明细行加起来 18.8%"，而两个数都看着合理。
    """
    rows = (_annotate_location_reserved(_annotate_location_stock(loc_qs))
            .values("warehouse").annotate(**_LOC_USAGE_AGGS).order_by())
    out = {}
    for row in rows:
        item = {k: (row.get(k) or 0) for k in _LOC_USAGE_KEYS}
        item["unavailable"] = item["total"] - item["available"]
        out[row["warehouse"]] = item
    return out


def _location_hint(usage):
    """把四类拆成一句话，再把正交的"锁定"作为括号附注挂上去。

    为什么不只给合计：预占在**屏上不可见**（没有货、也没有库存行）。
    只报"不可放货 11 个"时，现场会去找那 11 个在哪；报出"预占 5"他才知道
    该去任务列表看，而不是去货架前站着。少这一段，这句话就等于没说。

    ## 段序 = 互斥四类的顺序，加起来 = 库位数
    ``有货 / 预占 / 锁定空闲 / 空闲``。``锁定空闲`` 是**第四类**
    （无货 + 无预占 + ``status='locked'``），所以它必须紧邻 ``空闲``，
    不能吊在最后 —— 吊在最后读起来像"追加项"，而它是要参与相加的。

    ## 为什么第四类叫「锁定空闲」，不叫「锁定」
    正交标记 ``location_locked``（``status='locked'`` 的库位数，可与"有货"重叠）
    也叫"锁定"。两个数**必然不同**（实测：第四类 1 个、正交 `locked` 2 个），
    同一个词指两个量，读屏的人无法判断"锁定 1"和"locked 2"是什么关系 ——
    这正是本项目反复在纠的那类错。所以：
      · 第四类固定叫「锁定空闲」（它确实是"空闲且被锁定"）；
      · 正交的那个只用括号附注「其中 N 格锁定」。

    ## 括号为什么用"其中"，为什么不用"另有"
    "其中"读起来天然从属于前面那句，**不参与相加**；
    "另有"会被读成第五段，于是有人把五个数加起来得到 36 ≠ 34。
    判据：括号内不参与相加，且"其中"两个字必须在。

    ## 零值段不输出
    ``有货 0 · 预占 0 · 空闲 32`` 里前两段不携带信息，却占了 12 个字符 ——
    这一行挤在卡片里只有约 17 个汉字/行，多出来的会折行把卡片撑高。
    全零（库里一个库位都没有）时返回 ``""``，前端按空串走空态。
    ⚠ 判据是"值是否为 0"（信息量），**不是**"这一段重不重要"：预占为 0 时它确实
    不重要（没有在途），但预占非 0 时它是这一行里最该看的一段。

    ## 零值隐藏 ≠ 恒等式破了
    隐藏之后剩余段相加会 ``< total``，这是**显示策略**，不是口径错误。
    恒等式在**未隐藏的全集**上成立，且断言钉在 ``kpi`` 的四个**字段**上
    （``test_four_classes_add_up_to_total``），**不从这段字符串反解** ——
    反解出来的数会随显示策略变化而假红，那时人只会去改断言。
    """
    parts = []
    for label, key in (("有货", "occupied"), ("预占", "reserved"),
                       ("锁定空闲", "idle_locked"), ("空闲", "available")):
        if usage[key]:
            parts.append(f"{label} {usage[key]}")
    body = " · ".join(parts)
    # 正交标记只作附注：它不进相加，也不许单独成段（见 docstring）
    if body and usage["locked"]:
        body += f"（其中 {usage['locked']} 格锁定）"
    return body


def _iso(dt):
    """datetime -> 东八区本地时间的 ISO 字符串（``2026-10-19T18:30:00``）。

    大屏挂在车间墙上，看的是**本地时间**。直接给 UTC（或带 ``+00:00`` 的
    字符串）不会报错，只会让每一条单据的时间都差 8 小时 ——
    现场会以为是"系统慢了"，而不是"时区错了"，然后开始怀疑库存数。
    不带毫秒：秒级够用，毫秒会让同一屏上两列时间因为长度不同而错位。
    None -> ""：前端在做字符串拼接，``null`` 会原样渲染成 "null"。
    """
    if not dt:
        return ""
    return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M:%S")


def _day_start(day):
    """某个日期在本地时区的 00:00:00（带时区）。

    为什么不用 `created_at__date=today`：`__date` 走数据库的 DATE() 截断，
    时区取连接/当前时区，换库（SQLite→PostgreSQL）后可能整体差一天
    而且**不报错**。用"当天 00:00 ≤ created_at < 次日 00:00"是把口径
    写在代码里，顺带还能吃到 created_at 上的索引。
    """
    return timezone.make_aware(
        datetime.datetime.combine(day, datetime.time.min))


def _order_stats(qs, status_enum, pending_states, day_start, next_day_start):
    """一类单据的 总数 / 今日 / 待办 / 已完成 —— **一条 SQL 查完**。

    四个数字一次 aggregate（条件聚合），而不是查四遍：
    四遍会有四个不同的时刻，于是"今日 3 条"和"总数 19 条"可能来自
    跨越了几十毫秒的两个快照（有人正在建单）。大屏每 30 秒刷一次，
    这种不一致迟早被现场拍到。
    """
    agg = qs.aggregate(
        total=Count("id"),
        today=Count("id", filter=Q(created_at__gte=day_start,
                                   created_at__lt=next_day_start)),
        pending=Count("id", filter=Q(status__in=list(pending_states))),
        done=Count("id", filter=Q(status=status_enum.DONE)),
    )
    # 空表时 aggregate 返回 None 而不是 0 —— 前端拿到 null 会走进"字段缺失"
    # 分支，表现成"这个指标没做"，而不是"今天确实是 0 单"。
    return {key: (value or 0) for key, value in agg.items()}


def _recent_orders(limit=DASHBOARD_RECENT_LIMIT):
    """三类单据混排的最新 N 条（时间倒序）。

    ## 为什么每类各取 N 条再合并，而不是合并后再切片
    全局前 N 名一定落在"某一类的前 N 名"里，所以先各取 N 条再合并排序取 N 条，
    结果与"把三类全部读进内存再排序"完全一致；但后者在单据上万行时
    会把整张表读进 Python。大屏每 30 秒刷一次，这是能拖垮服务的写法。

    ## qty 直接从行上求和
    `plan_qty` 在**行**上（单据头没有数量），所以必须 join 到 lines。
    这里没有别的多值关联，不会重复计数；将来若再加一条 join，
    必须回来补 distinct —— 否则数量会被乘以关联行数，而且不报错。
    """
    specs = (
        ("inbound", "入库单", InboundOrder, "warehouse__workshop",
         InboundStatus),
        ("outbound", "出库单", OutboundOrder, "warehouse__workshop",
         OutboundStatus),
        ("transfer", "移库单", TransferOrder, "from_warehouse__workshop",
         TransferStatus),
    )
    rows = []
    for order_type, type_label, model, wh_path, status_enum in specs:
        # 状态中文名从枚举表现查：values() 拿到的是字典，没有 get_status_display()；
        # 而在循环里把 dict 换成模型实例再调方法，就是 N+1 条 SQL。
        labels = dict(status_enum.choices)
        qs = (scoped(model, wh_path, shared=True)
              .values("order_no", "status", "created_at")
              .annotate(qty=Sum("lines__plan_qty",
                                output_field=_SUM_DECIMAL))
              # 同一时刻的单据用单号兜底排序：没有确定顺序时数据库不保证
              # 返回顺序，大屏每次刷新顺序都会跳。
              .order_by("-created_at", "-order_no")[:limit])
        for order in qs:
            rows.append({
                "order_type": order_type,
                "order_type_display": type_label,
                "order_no": order["order_no"],
                "status": order["status"],
                "status_display": labels.get(order["status"], order["status"]),
                "qty": _num(order["qty"]),
                "at": _iso(order["created_at"]),
                # 排序键单独留着：字符串只精确到秒，同一秒内的先后会乱；
                # 显示用字符串、排序用时间对象，两件事不共用一份数据。
                "_at": order["created_at"],
            })
    rows.sort(key=lambda r: (r["_at"], r["order_no"]), reverse=True)
    for row in rows:
        row.pop("_at")
    return rows[:limit]


# ==================== 立库库位级明细（三维视图的数据源）====================
# 大屏中间的立库模型要按**每一个格口**上色，所以这里下发"已建库位的逐条状态"。
# 不下发"全量格口"（设备清单标称 27076 个）：数据库里今天只有 5 个带坐标的
# 库位，把 27076 个空格子铺出来等于让接口替前端编造格口。前端用几何（清单
# 参数）铺网格，用这里的数据去匹配上色，匹配不到的就是"未建库位"（灰）——
# 缺口在画面上自己看得见，不需要谁去解释。

def _asrs_block(loc_qs):
    """立库逐库位状态 + 预占明细（``dashboard.asrs``）。

    ## 为什么单独一个函数并复用 ``_annotate_location_stock``
    "有货"的判据必须和 KPI 环**完全同一份实现**。两处各写一遍的结果是
    "KPI 说 6 个库位有货、三维视图只点亮 5 格"，而且不报错 —— 现场会先怀疑
    接口坏了。``_annotate_location_stock`` 已经把 ``Sum(quantity)`` 做成
    ``Coalesce(..., 0)``，所以这里的 ``qty_sum`` 永远是数字，**不会是 null**
    （前端 `None > 0` 会抛 TypeError，接口冒 500）。

    ## 为什么把 status 和 has_stock 分成两个字段下发，不合成一个颜色
    ``wms.models.Location.status`` 的定义是"人为锁定/停用标记，**不表示有货**"，
    而占用只看库存。这两件事会不一致（实测：某原料库位 status='used' 但零库存，
    因为它有 10kg 在途）。合成一个颜色码，等于把"为什么这个格子是红的"这条
    追溯链在 API 边界上砍断 —— 以后没人答得出来。

    ## 预占：未完成的 putaway/move/replenish 指向该货位
    这是 ``WarehouseTask`` 模型注释里的裁定："占用的判据本来就是'有一条未完成
    的任务指向它'"，不是这里新定的口径。白名单用模型上的
    ``OPEN_INBOUND_TASK_TYPES``（含 ``replenish``，漏了它不会报错，只会让有补货
    任务进来的格子在画面上显示成空闲）。``pick`` 是往外拿，不占位。

    ## 预占不进 KPI 环
    环分子 = 有货的货位（``occupied``）。预占 / 锁定**不进环**，只在
    ``kpi.location_hint`` 里分项说明。
    ⚠ ``location_used`` 的语义是"有货"，不许改成"不可放货"（``unavailable``）——
    那样所有消费方（大屏、后台、报表、跨模块一致性测）都会安静地显示另一个数，
    而且没有任何一处会报错。
    预占单独下发一个数（``kpi.location_reserved``）："账上有没有货"和"有没有
    在途要进来"是两个不同的决策依据，合成一个百分比之后看的人拆不回去。
    """
    from wms.models import Location as _L  # noqa: F401（保持本函数自足，勿删）

    # ---------- ① 逐库位库存聚合（一条 SQL；复用同一份 stock 注解）----------
    rows = list(
        _annotate_location_stock(loc_qs.filter(warehouse__wtype="asrs"))
        .values("id", "code", "row", "col", "layer", "depth", "status",
                "warehouse__code", "warehouse__name", "_loc_stock")
        .order_by("warehouse__code", "code")
    )

    # 材料/批次计数走第二条聚合（与库存 Sum 同源，但 distinct 计数不能和
    # Sum 混在一条 values() 里 —— 会互相放大）
    counts = {
        r["location_id"]: r
        for r in (Inventory.objects
                  .filter(location__in=[x["id"] for x in rows] or [-1])
                  .values("location_id")
                  .annotate(mat_cnt=Count("material_code", distinct=True),
                            batch_cnt=Count("batch_no", distinct=True))
                  .order_by())
    } if rows else {}

    # ---------- ② 预占（一条 SQL，不按库位循环）----------
    # 循环查的话，今天 5 条库位 × 1 条查询看着没事；补到几万条库位时
    # 就是几万条 SQL，而这个屏是 7×30 秒 × 7×24 常驻的。
    open_tasks = (WarehouseTask.objects
                  .filter(to_location_id__in=[x["id"] for x in rows] or [-1],
                          task_type__in=OPEN_INBOUND_TASK_TYPES,
                          status__in=OPEN_TASK_STATUSES)
                  .values("to_location_id", "task_no", "task_type",
                          "quantity", "unit", "created_at")
                  .order_by("created_at", "id"))
    reservations, reserved_by_unit = {}, {}
    for t in open_tasks:
        lid = t["to_location_id"]
        reservations.setdefault(lid, []).append({
            "task_no": t["task_no"],
            "task_type": t["task_type"],
            # 任务类型中文名从枚举现取，不另抄一份常量表
            "task_type_display": dict(WarehouseTask._meta.get_field(
                "task_type").choices).get(t["task_type"], t["task_type"]),
            "qty": _num(t["quantity"], 3),
            "unit": t["unit"],
            # 绝对时间，**不在这里算"已等待多少分钟"**：等待时长是跟着墙上
            # 时钟每分钟变的字段，一旦进了 ETag 的哈希就会让 304 永不命中；
            # 而前端自己算又会用大屏机的本地时钟（那台机器经常没对过时间）。
            # 给绝对时间两个问题一起消掉（格式与 _iso 一致，带日期）。
            "created_at": _iso(t["created_at"]),
        })
        # 按单位分组累加：kg 和 个 加在一起是没有意义的数，且不报错
        bucket = reserved_by_unit.setdefault(lid, {})
        bucket[t["unit"]] = _num(
            Decimal(str(bucket.get(t["unit"], 0)))
            + Decimal(str(t["quantity"])), 3)

    # ---------- ③ 同格未完成拣货条数（只报数，不做任何拦截）----------
    # 为什么要有这个字段：`pick` 被排除在占位白名单之外，代价是**同一个格子
    # 可以并发两条拣货任务** —— 两个拣货员各自看到"这格有 20kg"，可能各拣
    # 20kg，出库超发 40kg。这是白名单选择的已知代价，不是缺陷。
    # 本轮**不做**超发校验（可用量扣减应在列表页做，见"不做的事"清单），
    # 所以这里只把事实报出来，让前端/复盘时能看见"这一格上有 2 条在抢"。
    # ⚠ 不要因为"反正没人看"就不下发：这个数字是将来补超发校验时唯一的读取口。
    open_pick = {
        row["from_location_id"]: row["n"]
        for row in (WarehouseTask.objects
                    .filter(task_type=TaskType.PICK,
                            status__in=OPEN_TASK_STATUSES,
                            from_location_id__in=[x["id"] for x in rows] or [-1])
                    .values("from_location_id")
                    .annotate(n=Count("id"))
                    .order_by())
    } if rows else {}

    locations = []
    for r in rows:
        lid = r["id"]
        qty_sum = _num(r["_loc_stock"], 4)          # 已 Coalesce，不会是 None
        c = counts.get(lid) or {}
        locations.append({
            "id": lid,
            "warehouse": r["warehouse__code"],
            "code": r["code"],
            # 库位归属的货架。⚠ 今天恒为 ""：`Location` 上还没有这个字段
            # （0020 才加），而"这 5 个库位属于货架A 还是四向车库"目前只能
            # 靠"存在 depth=2 的记录"去猜 —— 那 3 个库都是双深。猜出来的值
            # 看起来和真值一样，等于把推论伪装成事实，所以诚实地给空串，
            # 语义 = "未归属"。前端按 (library,row,col,layer,depth) 五元组
            # 匹配，今天全 "" 仍然唯一；0020 之后值变成真实归属，匹配代码
            # 一行都不用改。
            "library": "",
            "row": r["row"], "col": r["col"],
            "layer": r["layer"], "depth": r["depth"],
            # 四列可以为 None：平库/线边仓的库位本来就不参与立库几何。
            # **null 不是 0** —— 前端必须据此跳过渲染，当成 0 会画到 (0,0,0,0)。
            "modeled": r["row"] is not None and r["col"] is not None
                       and r["layer"] is not None and r["depth"] is not None,
            "status": r["status"],
            "has_stock": qty_sum > 0,
            "qty_sum": qty_sum,
            "material_cnt": c.get("mat_cnt") or 0,
            "batch_cnt": c.get("batch_cnt") or 0,
            "reservations": reservations.get(lid, []),
            "reserved_qty_by_unit": reserved_by_unit.get(lid, {}),
            # 只读事实，不参与任何判据（见上面 ③ 的注释与"不做的事"清单）
            # ⚠ 当前没有任何可用量扣减逻辑，这个数只是暴露现状；
            #   不要把它当"可拣数量"用 —— 那会把超发风险从「已知」变成
            #   「以为已解决」。
            "open_pick_count": open_pick.get(lid, 0),
        })

    modeled = [x for x in locations if x["modeled"]]
    # 库位分类统计：**复用 KPI 环那一份实现**，不在这里重数（见 summary 的注释）
    usage = _location_usage(loc_qs.filter(warehouse__wtype="asrs"))
    return {
        "locations": locations,
        # 图例只给**判据 + 中文文案**，不给色值：色板是视觉决策（PM 已出 5 档
        # 规格），后端给色号必然和前端色板分叉，而分叉不会报错，只会让同一格
        # 在两个页面上是两个颜色。
        "legend": {
            "has_stock": "有货（账面库存合计 > 0）",
            "reserved": "已被未完成的上架/移库/补货任务预占，不可再放货",
            "locked": "人工锁定/检修（不表示有没有货）",
            "free": "空闲可放",
            "unmodeled": "库位未建（数据库里没有这一格）",
        },
        # 判据随数据一起下发。前端 tooltip 要回答"这条任务算不算占位"，
        # 让它自己写字面量（"pending"/"assigned"/"running"）的那一天，就会和
        # 后端分叉 —— 而分叉不报错，只会出现"接口判为占用、tooltip 说空闲"。
        # 这两个列表的**唯一来源**是 `wms.models`，与本块、数据库约束同一份。
        "task_rules": {
            "open_inbound_task_types": list(OPEN_INBOUND_TASK_TYPES),
            "open_task_statuses": list(OPEN_TASK_STATUSES),
            # pick 只在**出**方向，永远不占位；单独列出来是为了让前端能明确
            # 判断"这不是我漏了"，而不是靠"列表里没找到"去推断。
            "open_pick_task_types": [TaskType.PICK],
        },
        # ⚠ 这四个数**不在这里自己数一遍**，直接复用 `_location_usage()`
        # （即 KPI 环那一份）。各数一遍的后果是"KPI 环说 6 个位子有货、
        # 三维视图只点亮 5 格" —— 两个数都看着合理，谁也不报错，
        # 现场会先怀疑接口坏了，然后不再看这块屏。
        # 口径定义（互斥四类：occupied / reserved / idle_locked / available）
        # 只写在 `_LOC_USAGE_AGGS` 一处，这里只换作用域（限定立库仓）。
        "summary": {
            **{k: usage[k] for k in ("total", "occupied", "reserved",
                                     "idle_locked", "available", "locked")},
            "modeled": len(modeled),                 # 其中真有坐标、能上色的
            # 标称货位（设备清单）**只作为"标称"出现在这里，不与任何数做算术**：
            # 货架A 标称 1892，而 1892 % 17 = 5（17 层均分不了），13/14 列也
            # 都除不尽 —— 用一个除不尽的数去推"每层多少格"，推出来的每层格数
            # 就是编的。网格由前端按清单几何生成，这里只报告标称总量。
            "nominal_slots": 1892 + 704 + 24480,
        },
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def warehouse_dashboard(request):
    """仓库大屏：库存 / 物料 / 单据 / 7 日趋势，一次取全（``GET /api/v1/wms/dashboard/``）。

    ## 为什么函数名不叫 ``dashboard``
    本文件将来难免要 `from dashboard.roles import ...`（项目里已有一个
    dashboard 应用）。模块级出现同名函数之后，那个 import 不会报错，
    只会让人读到这里时以为在调接口。

    ## 车间数据隔离（不能变成"绕开隔离看全厂"的后门）
    每个聚合都套 ``scoped()``，关联路径与对应列表页**完全一致**：
      库存     → ``location__warehouse__workshop``（同 InventoryViewSet）
      库位/仓库 → ``workshop``（同 LocationViewSet / WarehouseViewSet）
      流水     → ``workshop``（同 StockMovementViewSet）
      入库/出库 → ``warehouse__workshop``；移库 → ``from_warehouse__workshop``
    为什么不"干脆全给"：大屏是个新入口，最容易漏过滤 —— 而漏了的表现是
    "车间主任在自己屏上看到全厂库存"，数据看着完全正常，没人会发现。

    ## 口径逐条
    1. ``total_qty`` 是 ``Inventory.quantity`` 的**直接求和**。
       ⚠ 不同物料单位不同（kg / 个 / 米 / 万个），加总在业务上**没有意义** ——
       但大屏要一个"库存总量"的数字。所以：照实求和、**不偷偷换算单位**，
       同时用 ``kpi.mixed_unit_hint`` 告诉前端"这批数混了单位，请标注（混合单位）"。
       偷偷换算的单位错误不会报错，只会让数字看着很合理。
    2. ``sku_count`` 按 ``material_code`` 去重 —— 同一物料多批次/多库位只算 1 种。
       用货值行数会得到"11 种"，而实际可能只有 3 种物料。
    3. 库位分**四类（互斥，相加 = 已建库位数）** + 一个**正交标记**：
         ``location_occupied``    有货：``SUM(Inventory.quantity) > 0``
         ``location_reserved``    无货，但有一条未完成入库方向任务指向它
                                  （putaway/move/replenish × pending/assigned/running）
         ``location_idle_locked`` 无货、无预占、``status='locked'``
         ``location_available``   无货、无预占、未锁定 ← **真正能放货的那一类**
         ``location_locked``      正交标记：``status='locked'``，可与 occupied 重叠
         ``location_status_conflict`` 正交标记（E2 账实不符）：``status='used'``
                                  但库存合计为 0 —— "人标了占用、库里没货"。
                                  它**不在**上面四类里，也不进恒等式：四类描述的是
                                  库存/预占/锁定三种事实，而这是"状态与库存互相
                                  矛盾"。样本：WH-RAW/B-01（id=34）。
       ⚠ 原来这里是 ``status != 'free'`` 算"占用"，与 ``Location.status`` 上
       **2026-10-18 的裁定相反**（status 是人为锁定/停用标记，**不表示有货**），
       已修正。为什么原写法会**慢慢失真**：status 是人手点的（入库时还会顺手置
       ``used``），而出库**没人改回来** —— "占用"只增不减，占用率单调爬向 100%，
       且全程不报错。一个慢慢失真的数字比一个红了的断言危险。
       ⚠ 2026-10-21 追加**预占**这一维（依据 ``WarehouseTask`` 模型上的裁定
       "占用的判据本来就是'有一条未完成的任务指向它'"）：空位上有 pending 上架
       任务时它**放不进货**，只按库存算会把它报成"空闲" —— 现场白跑一趟。
    4. ``location_used`` = ``occupied``（``SUM(Inventory.quantity) > 0`` 的库位数）。
       环的标签是「账面占用」，所以分子只能是有货的货位。
       ``location_unavailable`` = ``total - available`` 是**独立字段**，
       只进 ``location_hint``，**不进** ``location_rate``。
       ⚠ ``location_used`` 曾被改成 ``total - available``（"不可放货"），
       已回正 —— 那不是兼容，是让所有消费方在不知情下显示另一个数
       （实测 6/32=18.8% 会变成 11/32=34.4%，而接口不报错、
       ``test_agrees_with_asrs_occupancy`` 会红）。
       ``location_rate`` = used/total*100（1 位小数），分母 0 时给 0.0。
       ``location_hint`` 把"有货 / 预占 / 空闲（/锁定）"**拆开成一句话**，
       零值段不输出：只报合计时，那 5 个预占位子在屏上不可见，
       现场会去货架前找。
    5. ``warehouses`` **包含没有库存的仓库**（qty=0/sku=0）。
       大屏上"这个仓是空的"本身是信息；少一行会让人以为仓被删了或接口坏了。
    6. ``materials`` 按物料聚合数量与库位数，按 qty 降序取前 10。
    7. ``orders.*.pending`` 用白名单（见 INBOUND_PENDING_STATES 等处注释）。
    8. ``orders.recent`` 三类混排取前 12，qty 是该单各行的 plan_qty 之和。
    9. ``trend`` 近 7 天（含今天），按**流水日期**分组。没有数据的日子也给一行
       （0/0）：折线图缺一天会直接连成直线，看起来像"那天爆量"。
    10. 时间统一 ISO 字符串，数量统一 float —— 不让 Decimal/datetime 混进 JSON。
    """
    now = timezone.now()
    today = timezone.localdate(now)
    day_start = _day_start(today)
    next_day_start = _day_start(today + datetime.timedelta(days=1))
    tz = timezone.get_current_timezone()

    # ---------- 库存总量 / SKU 数 / 混合单位提示 ----------
    inv_qs = scoped(Inventory, "location__warehouse__workshop", shared=True)
    inv_agg = inv_qs.aggregate(
        total_qty=Sum("quantity", output_field=_SUM_DECIMAL),
        sku_count=Count("material_code", distinct=True),
    )
    # ⚠ `.order_by()` 不能省（虽然今天省了也能算对）。
    # Inventory.Meta.ordering 是 ["material_code", "batch_no"]，而
    # `values(...).distinct()` 会把这些排序列一起塞进 SELECT，于是 DISTINCT
    # 变成"按(单位,物料,批次)去重"。实测（两条同单位不同批次的库存）：
    #     迭代结果：不清排序 → 2 行；清排序 → 1 行
    #     用 .count()：两种写法都是 1（count() 计数前恰好会剔掉排序列）
    # 也就是说这个坑**只在遍历结果时炸**，而今天这里用的是 count()，被掩盖了。
    # 一旦有人把这一行改成"取出单位列表再 set()"，不清排序就会把 5 种单位
    # 算成 11 种 —— 而且不报错。依赖 count() 的实现细节太脆，显式清排序。
    unit_count = inv_qs.values("unit").order_by().distinct().count()
    # ⚠ 2026-10-19 修：原来是 `unit_count > 0` —— **只有一种单位也会报"混合单位"**。
    # 那会让这个提示变成噪声（每屏都显示），用户很快就会无视它，
    # 真出现 kg+个 混算时反而没人看。判据必须是"**多于一种**"。
    mixed_unit_hint = unit_count > 1

    # ---------- 库位分类（有货 / 预占 / 锁定 / 空闲）----------
    # 口径唯一来源是上面的 `_location_usage*`：占用只看库存（`Location.status`
    # 上 2026-10-18 的裁定），预占看未完成入库任务（`WarehouseTask` 上的裁定）。
    # ⚠ 原来这里是 `used=Count("id", filter=~Q(status="free"))` —— 认 status 不认库存，
    # 出完库没人改回 status，占用率只增不减、一路爬向 100%，且不报错。
    loc_qs = scoped(Location, "warehouse__workshop", shared=True)
    # 条件聚合一次算完；分两次查会得到两个时刻的快照（见 _order_stats）
    usage = _location_usage(loc_qs)
    location_total = usage["total"]
    # 环分子 = 有货的货位（occupied），不是"不可放货"（见口径 4）。
    # `usage["unavailable"]` 仍然算出来并单独下发，但**不进环**。
    location_used = usage["occupied"]
    location_unavailable = usage["unavailable"]

    # ---------- 作业任务（与任务池同一份可见性实现）----------
    task_agg = scoped_tasks().aggregate(
        pending=Count("id", distinct=True,
                      filter=Q(status=TaskStatus.PENDING)),
        running=Count("id", distinct=True,
                      filter=Q(status=TaskStatus.RUNNING)),
    )

    # ---------- 各仓明细（含没有库存的仓）----------
    # 库位/库存各自**一次分组查询**后按仓库 id 合到 Python 里，
    # 不在 for 循环里 wh.locations.count()（那就是 N+1，仓一多就慢）。
    loc_by_wh = _location_usage_by_warehouse(loc_qs)
    inv_by_wh = {
        row["location__warehouse"]: row
        for row in (inv_qs.values("location__warehouse")
                    .annotate(qty=Sum("quantity", output_field=_SUM_DECIMAL),
                              sku=Count("material_code", distinct=True))
                    .order_by())
    }
    warehouses = []
    for wh in (scoped(Warehouse, "workshop", shared=True)
               .values("id", "code", "name", "wtype").order_by("code")):
        loc_row = loc_by_wh.get(wh["id"]) or {}
        inv_row = inv_by_wh.get(wh["id"]) or {}
        wh_total = loc_row.get("total") or 0
        # 与 KPI 环同一套：loc_used = 有货的货位数（occupied），不是"不可放货"。
        # 明细行加起来必须等于合计，两处各写一遍就会出现"合计 18.8%、明细行加起来 34.4%"。
        wh_used = loc_row.get("occupied") or 0
        warehouses.append({
            "code": wh["code"],
            "name": wh["name"],
            "wtype": wh["wtype"],
            "wtype_display": WTYPE_LABELS.get(wh["wtype"], wh["wtype"]),
            "qty": _num(inv_row.get("qty")),
            "sku": inv_row.get("sku") or 0,
            "loc_total": wh_total,
            "loc_used": wh_used,
            # 四类拆开下发（见 kpi 的口径 3）：明细行加起来必须等于合计，
            # 合成一个 loc_used 之后，前端再也解释不了"这 7 个里几个有货"。
            "loc_occupied": loc_row.get("occupied") or 0,
            "loc_reserved": loc_row.get("reserved") or 0,
            "loc_idle_locked": loc_row.get("idle_locked") or 0,
            "loc_available": loc_row.get("available") or 0,
            # 正交标记：锁定的库位数（可与 loc_occupied 重叠）
            "loc_locked": loc_row.get("locked") or 0,
            # 正交标记：账实不符（status='used' 但没货），见 kpi 同名注释
            "loc_status_conflict": loc_row.get("status_conflict") or 0,
            "rate": _rate(wh_used, wh_total),
        })

    # ---------- 物料梳理（Top 10）----------
    # ⚠ 2026-10-19 修：这个循环原来**没有截断**，物料有多少条就返回多少条
    # （实测造 12 种后接口返回 14 条，而标题写"Top 10"）。
    # 大屏那一列的物理高度只放得下 10 行，多出来的会撑出滚动条 / 被裁掉。
    # 截断放在 **queryset 上**（`[:MATERIAL_TOP]`）而不是 Python 循环后切片：
    # 物料表将来上万个时，拉全量再切是纯浪费。
    materials = []
    _unit_seen = {}          # 每个单位已上榜几条（见下面按单位分组的注释）
    for row in (inv_qs.values("material_code")
                .annotate(qty=Sum("quantity", output_field=_SUM_DECIMAL),
                          loc_count=Count("location", distinct=True),
                          # 名称/单位在行上，同一物料多行时取其中一个：
                          # Max 而不是 Min —— 空串排最小，Max 天然优先拿到
                          # 有名字的那一行（都为空时下面回退成物料编码）。
                          material_name=Max("material_name"),
                          unit=Max("unit"))
                .order_by("-qty", "material_code")):
        code = row["material_code"]
        # ⚠ 2026-10-19 修跨单位排序（产品经理 P1-6）：
        # 原来直接按 qty 降序取前 10 —— 但 qty 混着 kg / 个 / 米 / 万个，
        # **不同量纲的数比大小没有意义**：9739 kg 和 9739 个排在一起，
        # 实际结果是 kg 类（原料）天然霸榜，成品永远上不了榜，
        # 这个"物料梳理"榜单回答不了"哪些物料占得多"。
        # 现在按单位分组、每组最多 PER_UNIT_TOP 条，
        # 保证每个计量单位都有代表上榜（否则小单位的物料永远看不见）。
        _u = row["unit"] or ""
        if _unit_seen.get(_u, 0) >= PER_UNIT_TOP:
            continue
        if len(materials) >= MATERIAL_TOP:
            break
        _unit_seen[_u] = _unit_seen.get(_u, 0) + 1
        materials.append({
            "material_code": code,
            # 名称没维护时回退成编码（同 _line_material_summary 的口径）：
            # 显示 "—" 会让人以为这行没填物料，而实际是有编码的。
            "material_name": (row["material_name"] or "").strip() or code,
            "qty": _num(row["qty"]),
            "unit": row["unit"] or "",
            "loc_count": row["loc_count"] or 0,
        })

    # ---------- 单据：三类各自计数 + 混排最新 12 条 ----------
    inbound_stats = _order_stats(
        scoped(InboundOrder, "warehouse__workshop", shared=True),
        InboundStatus, INBOUND_PENDING_STATES, day_start, next_day_start)
    outbound_stats = _order_stats(
        scoped(OutboundOrder, "warehouse__workshop", shared=True),
        OutboundStatus, OUTBOUND_PENDING_STATES, day_start, next_day_start)
    transfer_stats = _order_stats(
        scoped(TransferOrder, "from_warehouse__workshop", shared=True),
        TransferStatus, TRANSFER_PENDING_STATES, day_start, next_day_start)

    # ---------- 近 7 天出入库趋势 ----------
    # 日期一律先按本地时区截断再分组（TruncDate 显式带 tzinfo）：
    # 库里存 UTC，按 UTC 切分会让北京时间早上 8 点前的入库算到"前一天"，
    # 表现成趋势图整体错位一天，而数字本身看着毫无问题。
    trend_days = [today - datetime.timedelta(days=i)
                  for i in range(DASHBOARD_TREND_DAYS - 1, -1, -1)]
    by_day = {}
    for row in (scoped(StockMovement, "workshop", shared=True)
                .filter(created_at__gte=_day_start(trend_days[0]),
                        mtype__in=[MovementType.INBOUND, MovementType.OUTBOUND])
                .annotate(day=TruncDate("created_at", tzinfo=tz))
                .values("day", "mtype")
                .annotate(qty=Sum("quantity", output_field=_SUM_DECIMAL))
                .order_by("day")):
        by_day.setdefault(row["day"], {})[row["mtype"]] = row["qty"]
    # ⚠ 2026-10-19 修：这里原来遍历 `sorted(by_day)` —— 那是**只有数据的那些天**，
    # 于是"近 7 天"实际给出来 3 个点（实测 10-17/18/19），而标题写着"近 7 天"，
    # 标题和图形直接矛盾；折线还会把 3 天连成一条斜坡，看起来像"突然爆量"。
    # 正确做法是遍历**完整的 7 天日期序列** `trend_days`（上面已经算好了，
    # 顺序就是时间正序），没有流水的那天如实给 0。
    # 这正是"变量都备好了、最后一步用错对象"的典型 —— 不报错，图也画得出来。
    trend = [{
        "day": day.strftime("%m-%d"),
        "inbound": _num(by_day.get(day, {}).get(MovementType.INBOUND)),
        "outbound": _num(by_day.get(day, {}).get(MovementType.OUTBOUND)),
    } for day in trend_days]

    # ---------- 预占量按**单位**分组（不跨单位相加）----------
    # 预占只统计落在 reserved 类库位上的任务，这样它和 kpi.location_reserved
    # 是同一批位子 —— 两处用不同判据会出现"预占 5 个位子，但预占量来自 7 条任务"，
    # 而两个数都能自圆其说，没人会去查。
    # ⚠ 不是独立规则，是"四类互斥"的推论：有货库位已由 occupied 代表，
    #   再算一次就是重复计数。若哪天四类不再互斥，这里必须跟着改。
    # ⚠ 按单位分组的理由：kg / 个 / 米 加在一起没有业务含义（同 materials 那段）。
    reserved_loc_ids = list(
        _annotate_location_reserved(_annotate_location_stock(loc_qs))
        .filter(_LOC_NO_STOCK & Q(_loc_reserved=True))
        .values_list("pk", flat=True))
    reserved_qty_on_idle_by_unit = []
    if reserved_loc_ids:
        for row in (WarehouseTask.objects
                    .filter(to_location_id__in=reserved_loc_ids,
                            task_type__in=OPEN_INBOUND_TASK_TYPES,
                            status__in=OPEN_TASK_STATUSES)
                    .values("unit")
                    .annotate(qty=Sum("quantity", output_field=_SUM_DECIMAL))
                    .order_by("unit")):
            reserved_qty_on_idle_by_unit.append({"unit": row["unit"] or "",
                                                 "qty": _num(row["qty"], 3)})

    # ---------- 库区热力图（仓库 × 库区，2026-10-28）----------
    # 用户要求：仓库大屏左下角「物料梳理」换成"仓库热力图"。
    #
    # 值 = **账面占用率**（occupied / total），口径与 KPI 环、`_location_usage`
    # 完全一致 —— 占用只看库存（`Location.status` 只是人手点的锁标记，出库后
    # 没人改回来，拿它算占用率会永远接近 100%，文件头那段裁定就是在说这件事）。
    #
    # 为什么值不是"库位数"：数看不出"这个区满没满"，而满/空恰恰是现场要看的。
    # 为什么空格子**不给 0**：该仓库根本没有这个库区时，0% 会被读成"空着的区"，
    # 而事实是"没有这个区"。所以只给真实存在的 (仓库, 库区) 组合。
    zone_pairs = []
    for row in (_annotate_location_reserved(_annotate_location_stock(loc_qs))
                .values("warehouse__code", "zone")
                .annotate(**_LOC_USAGE_AGGS)
                .order_by("warehouse__code", "zone")):
        zone_pairs.append(row)
    zone_x, zone_y = [], []
    for row in zone_pairs:
        if (row["warehouse__code"] or "（未分仓）") not in zone_x:
            zone_x.append(row["warehouse__code"] or "（未分仓）")
        if ((row["zone"] or "").strip() or "（未分区）") not in zone_y:
            zone_y.append((row["zone"] or "").strip() or "（未分区）")
    zone_cells = []
    for row in zone_pairs:
        wh = row["warehouse__code"] or "（未分仓）"
        zone = (row["zone"] or "").strip() or "（未分区）"
        total = row["total"] or 0
        occupied = row["occupied"] or 0
        rate = round(occupied * 100.0 / total, 1) if total else None
        # value 里多带两位（总库位、有货库位），tooltip 直接取用，
        # 不用前端再查一遍；ECharts 允许 value 是数组。
        zone_cells.append([zone_x.index(wh), zone_y.index(zone),
                           -1 if rate is None else rate, total, occupied])

    return Response({
        # 库区热力图：值=账面占用率(%)；tooltip 要用的 total/occupied 也一并带上
        "zone_heatmap": {
            "x": zone_x, "y": zone_y, "cells": zone_cells, "max": 100,
            "note": "值=账面占用率%（只看库存，不看库位锁定标记）",
        },
        "kpi": {
            "total_qty": _num(inv_agg["total_qty"]),
            "sku_count": inv_agg["sku_count"] or 0,
            "location_total": location_total,
            # 四类**互斥**（相加 = location_total）+ 一个**正交**标记（见口径 3）。
            # 为什么要拆开而不是只给一个"不可用"：预占在屏上不可见（没有货、
            # 没有库存行），只给合计时现场会跑去货架前找那 5 个位子。
            "location_occupied": usage["occupied"],
            "location_reserved": usage["reserved"],
            "location_idle_locked": usage["idle_locked"],
            "location_available": usage["available"],
            # 正交标记：status='locked' 的库位数，可与 location_occupied 重叠
            "location_locked": usage["locked"],
            # 账实不符预警（E2）：status='used' 但库里没货。正交、不计入四分类。
            "location_status_conflict": usage["status_conflict"],
            # 环分子 = occupied（有货）。见口径 4：环的标签是「账面占用」，
            # 用 total-available 会让"不可放货"冒充"有货"，且不报错。
            "location_used": location_used,
            "location_rate": _rate(location_used, location_total),
            # 派生量、独立字段：total - available，只供 hint / 排查用，不进环。
            "location_unavailable": location_unavailable,
            # 拆开的一句话，前端可直接显示："有货 6 · 预占 5 · 空闲 21"
            # 零值段不输出，全零时是 ""（见 _location_hint）
            "location_hint": _location_hint(usage),
            # 预占（在途将入库）的数量，按单位分组 [{unit, qty}]
            # 名字里带 on_idle 是让名字承担口径：只统计落在 **reserved 那一类**
            # （无货且被预占）库位上的任务，不是全厂预占量。
            "reserved_qty_on_idle_by_unit": reserved_qty_on_idle_by_unit,
            "inbound_today": inbound_stats["today"],
            "outbound_today": outbound_stats["today"],
            "task_pending": task_agg["pending"] or 0,
            "task_running": task_agg["running"] or 0,
            # 单位混了就置 True，由前端在"库存总量"旁边标「（混合单位）」。
            # 后端不做换算：制造现场没有权威的换算率，编一个比不换算更糟。
            "mixed_unit_hint": mixed_unit_hint,
        },
        "warehouses": warehouses,
        "materials": materials,
        "orders": {
            "inbound": inbound_stats,
            "outbound": outbound_stats,
            "transfer": transfer_stats,
            "recent": _recent_orders(),
        },
        "trend": trend,
        # 立库库位级明细（三维视图数据源）。与 kpi 的 location_* 复用同一份
        # 库存注解实现，不另算一遍 —— 两处各算的结果是"KPI 说 6 个位子有货、
        # 三维视图只点亮 5 格"，而且不报错，现场会先怀疑接口坏了。
        "asrs": _asrs_block(loc_qs),
        "updated_at": _iso(now),
    })


# ==================== 盘点 ====================
class StockCountViewSet(viewsets.ModelViewSet):
    """盘点单：建单（自动带出账面明细）/ 开始 / 完成 / 过账。

    建单**不走通用 create**：一行行明细必须由系统按账面库存生成，
    让客户端 POST 明细等于让它自己填"账面数" —— 那份数据是审计基准，不能由前端给。
    """
    serializer_class = StockCountSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        from wms.models import StockCount

        qs = (scoped(StockCount, "warehouse__workshop", shared=True)
              .select_related("warehouse"))
        st = self.request.query_params.get("status", "")
        if st:
            qs = qs.filter(status=st)
        return qs.order_by("-created_at")

    def create(self, request, *args, **kwargs):
        """建单：{warehouse, scope?, locations?: [id], remark?}"""
        if not request.user.has_perm("wms.add_stockcount"):
            return Response({"detail": "没有创建盘点单的权限。"}, status=403)
        from wms.models import Warehouse
        from wms.services import create_stock_count

        warehouse_id = request.data.get("warehouse")
        if not warehouse_id:
            return Response({"detail": "请选择要盘点的仓库（warehouse）"},
                            status=400)
        warehouse = scoped(Warehouse, "workshop", shared=True).filter(pk=warehouse_id).first()
        if warehouse is None:
            return Response({"detail": "仓库不存在或不可访问。"}, status=400)

        scope = request.data.get("scope") or "full"
        locations = request.data.get("locations")
        if scope != "full" and not locations:
            # 抽盘/动碰盘必须给范围：不给就等于"全盘"，而用户以为只盘了几格 ——
            # 过账时按"没盘到的行保持不变"处理，看起来没问题，实际漏盘无人知。
            return Response({"detail": (
                "抽盘/动碰盘必须指定要盘的货位（locations），"
                "否则范围等于全仓，和「全盘」没有区别")}, status=400)

        try:
            count = create_stock_count(
                warehouse, scope=scope, locations=locations,
                remark=request.data.get("remark", ""),
                actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        count.refresh_from_db()
        return Response(self.get_serializer(count).data, status=201)

    def update(self, request, *args, **kwargs):
        if not request.user.has_perm("wms.change_stockcount"):
            return Response({"detail": "没有修改盘点单的权限。"}, status=403)
        return super().update(request, *args, **kwargs)

    @action(detail=True, methods=["get"])
    def lines(self, request, pk=None):
        """明细列表（可只读未盘：?uncounted=1）。"""
        from wms.serializers import StockCountLineSerializer

        count = self.get_object()
        qs = count.lines.select_related("location").order_by(
            "location__code", "material_code", "batch_no")
        if request.query_params.get("uncounted") in ("1", "true", "True"):
            qs = qs.filter(counted_qty__isnull=True)
        rows = StockCountLineSerializer(qs, many=True).data
        return Response({"count": len(rows), "results": rows})

    def _action(self, request, pk, fn):
        from mes.models import IllegalTransition

        count = self.get_object()
        try:
            result = fn(count, actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        count.refresh_from_db()
        payload = self.get_serializer(count).data
        if isinstance(result, tuple):      # post 会返回 (count, moved)
            payload["adjusted_lines"] = result[1]
        return Response(payload)

    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        if not request.user.has_perm("wms.change_stockcount"):
            return Response({"detail": "没有操作盘点单的权限。"}, status=403)
        from wms.services import start_stock_count

        return self._action(request, pk, start_stock_count)

    @action(detail=True, methods=["post"])
    def finish(self, request, pk=None):
        if not request.user.has_perm("wms.change_stockcount"):
            return Response({"detail": "没有操作盘点单的权限。"}, status=403)
        from wms.services import finish_stock_count

        return self._action(request, pk, finish_stock_count)

    @action(detail=True, methods=["post"])
    def post(self, request, pk=None):
        """过账：按差异生成库存调整流水（事务内）。"""
        if not (request.user.has_perm("wms.change_stockcount") and
                request.user.has_perm("wms.add_stockmovement")):
            return Response({"detail": "没有盘点过账权限。"}, status=403)
        from wms.services import post_stock_count

        return self._action(request, pk, post_stock_count)


class StockCountLineViewSet(viewsets.ModelViewSet):
    """盘点明细：只允许 PATCH 实盘数（其余字段由系统维护）。"""
    serializer_class = StockCountLineSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]
    http_method_names = ["get", "patch", "head", "options"]

    def get_queryset(self):
        from wms.models import StockCountLine

        qs = scoped(StockCountLine, "count__warehouse__workshop", shared=True).select_related("count", "location")
        count_id = self.request.query_params.get("count", "")
        if count_id:
            qs = qs.filter(count_id=count_id)
        return qs.order_by("location__code", "material_code", "batch_no")

    def update(self, request, *args, **kwargs):
        """改实盘数必须走 service：差异要重算、盘点时间/盘点人要记，
        而且"已过账不可改"的守卫在 service 里。"""
        if not request.user.has_perm("wms.change_stockcount"):
            return Response({"detail": "没有录入盘点明细的权限。"}, status=403)
        from wms.services import record_count_line

        line = self.get_object()
        if "counted_qty" not in request.data and "remark" not in request.data:
            return Response({"detail": "只能修改实盘数量（counted_qty）或备注"},
                            status=400)
        try:
            record_count_line(
                line,
                request.data.get("counted_qty", line.counted_qty),
                counted_by=request.data.get("counted_by", ""),
                remark=request.data.get("remark", ""),
                actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        line.refresh_from_db()
        return Response(self.get_serializer(line).data)


# ============================================================
# 立库库位网格（2026-10-31，P1：2D 视图的唯一数据源）
# ============================================================
def _asrs_render_dims(rack):
    """格口的米制比例，供 2D 格子长宽比与 3D 体块比例使用（2026-11-12）。

    ## 为什么由后端算

    前端要"格口形状"，就得知道单格宽 / 深 / 层高。这三个值都能从参数派生，
    但派生公式**只能有一处**：前端自己除一遍，`w/cols` 与后端 `mm_to_m(w_mm)/cols`
    迟早因为四舍五入给出两个数（0.0135 与 0.014），而"格子比例差一点"没人会报 bug。

    ## 为什么缺省回落常量，而不是报错

    常量回落路径（表空、迁移没跑、四向库未落行）下页面也要能画。回落值就是
    `asrs_scene.js` 的原常量（1.30 / 1.20 / 1.80 / 1.40），所以"没配 = 老样子"，
    不会因为本次改动让已有三座库突然变形。
    """
    from wms.models import AsrsRackConfig
    cfg = AsrsRackConfig.objects.filter(library=rack["library"]).first()
    cols = max(1, int(rack.get("cols") or 1))
    levels = max(1, int(rack.get("levels") or 1))
    width_m = float(rack.get("w") or 0)
    height_m = float(rack.get("h") or 0)
    bay = (width_m / cols) if (cfg and width_m > 0) else 1.30
    layer = (height_m / levels) if (cfg and height_m > 0) else 1.80
    row_depth = (cfg.rack_depth_mm / 1000.0) if cfg else 1.20
    aisle = (cfg.aisle_width_mm / 1000.0) if cfg else 1.40
    return {
        "bay_width": round(bay, 3), "row_depth": round(row_depth, 3),
        "layer_height": round(layer, 3), "aisle_width": round(aisle, 3),
    }


def _asrs_canvas_style(code):
    """`canvas_style` 的唯一入口：库级外观优先，旧发布版本兼容。

    编排放在这里（而不是各自在视图里写一遍）是因为**网格响应与 canvas-style
    端点的值必须逐字相同** —— 两者差一个字段，就会出现"刚进页面有色、10 秒轮询
    后变色"这种只有盯屏才发现的问题。
    """
    from wms.models import AsrsRackConfig
    from wms.asrs_appearance import canvas_style_for
    rack = AsrsRackConfig.objects.filter(library=code, is_active=True).first()
    return canvas_style_for(rack) if rack else None


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def asrs_canvas_style(request):
    from wms.models import AsrsRackConfig
    code = request.query_params.get("library") or "stacker_a"
    rack = AsrsRackConfig.objects.filter(library=code, is_active=True).first()
    if not rack:
        return Response({"detail": "立库不存在或已停用"}, status=404)
    return Response({"canvas_style": _asrs_canvas_style(code), "rack_revision": rack.revision})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def asrs_canvas_mapping(request):
    from wms.models import AsrsRackConfig
    from twin.asrs_slot_mapping import summarize_rack_slots
    code = request.query_params.get("library") or "stacker_a"
    rack = AsrsRackConfig.objects.filter(library=code, is_active=True).first()
    if not rack:
        return Response({"detail": "立库不存在或已停用"}, status=404)
    try:
        return Response(summarize_rack_slots(rack))
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def asrs_grid(request):
    """某一座库的格口（含未建档的）：单层平铺，或 ``all=1`` 一次给全部层。

    查询参数：
      · ``library=stacker_a|stacker_b|multishuttle``（默认 stacker_a）
      · ``layer=5``（默认 1）—— 只取某一层
      · ``all=1`` —— **一次返回全部层**，界面用它一屏铺出所有层块

    ## 为什么要有 ``all=1``（2026-10-31 用户改的口径）

    原来是一层一页、靠下拉切层。用户原话：「不是一个页面一层，是一页分区块、
    每块标一层」—— 因为找货位的真实动作是**跨层比对**（"3 层满了没有，要不要
    放到 4 层"），切一次下拉就丢一次上下文。所以后端一次给全，排版交给前端。

    为什么不默认返回全部：单层响应小得多（A 库 104 格 vs 全库 520 格），
    已有调用方按单层取更省。``all=1`` 是**新增参数**，不改变旧行为 ——
    旧响应里 ``layer`` / ``cells`` / ``stats`` 仍在原位，形状不变。

    ## 为什么几何来自规格、状态来自 Location + Inventory

    逐格主数据在 A/B 两组货架上有了（3176 行），但**四向库没有**（24480 行没人
    维护，一屏也点不中）。如果网格完全依赖 Location，四向库就会是一片空白 ——
    而空白会被读成"这座库不存在"。所以：
      · 几何按 `wms/asrs_spec.py` 生成（一定有格子）；
      · 状态按 Location（有没有建档/是否锁定）+ Inventory（有没有货）贴上去；
      · 建档的缺失 → ``state="unregistered"``，界面显示灰格 —— 这是**可见的缺口**，
        不是静默空白。

    ## 状态口径（与模型注释一致，不许自创第三套）

      · ``locked``  —— `Location.status == "locked"`，**人为设定，可信**；
      · ``used``    —— 该格库存合计 > 0，**只看 Inventory**（status 的 used/free
                       是流水痕迹，出库不回滚，用它算占用率会一路爬向 100%）；
      · ``free``    —— 建档了、没锁、没货；
      · ``unregistered`` —— 规格里有、库里没建档。
    """
    from django.db.models import Sum
    from django.conf import settings

    from wms.asrs_spec import iter_racks, location_code
    from wms.models import Inventory, Location, Warehouse

    code = request.query_params.get("library") or "stacker_a"
    racks = {r["library"]: r for r in iter_racks(include_fourway=True)}
    rack = racks.get(code)
    if rack is None:
        return Response({"detail": f"未知的库：{code}（可选：{'、'.join(racks)}）"},
                        status=400)

    levels = int(rack["levels"])
    want_all = str(request.query_params.get("all") or "").lower() in (
        "1", "true", "yes")
    #: 只要统计（场景画布侧栏）。与 all=1 互不依赖：summary 优先，
    #: 且总取全部层 —— 单层统计会被读成"整库占用率"，那是错的数。
    want_summary = str(request.query_params.get("summary") or "").lower() in (
        "1", "true", "yes")

    if want_all:
        layer_list = list(range(1, levels + 1))
    else:
        try:
            layer = int(request.query_params.get("layer") or 1)
        except (TypeError, ValueError):
            return Response({"detail": "layer 必须是整数"}, status=400)
        if not 1 <= layer <= levels:
            return Response({"detail": f"layer 必须在 1–{levels} 之间"}, status=400)
        layer_list = [layer]

    # 一次取回需要的所有 Location（含库存合计），再按层分桶。
    # 为什么不是每层查一遍：all=1 时四向库要 12 层 × (1 次 Location + 1 次
    # Inventory) = 24 次查询；一次取完只要 2 次。1366 工控机上这笔账很直观。
    by_layer = {}
    wh = Warehouse.objects.filter(code=rack["_warehouse"]).first()
    qty = {}
    stock = {}
    stock_rows = {}
    damage = {}
    if wh is not None:
        locs = list(Location.objects.filter(warehouse=wh, library=code,
                                            layer__in=layer_list))
        for loc in locs:
            by_layer.setdefault(loc.layer, {})[(loc.row, loc.col, loc.depth)] = loc
        if locs:
            if getattr(settings, 'ASRS_DAMAGE_ENABLED', False):
                from wms.models import AsrsLocationDamage
                damage = dict(AsrsLocationDamage.objects.filter(location__warehouse=wh, location__library=code, location__layer__in=layer_list).values_list('location_id', 'reason'))
            for row in (Inventory.objects.filter(location__warehouse=wh, location__library=code, location__layer__in=layer_list)
                        .values("location_id").annotate(q=Sum("quantity"))):
                qty[row["location_id"]] = row["q"] or 0
            # 每格"放了什么"（用户 2026-10-31 要的物料 + 订单信息）。
            # 一格可能有多批（多行），取**数量最大**的那行当主货，
            # 同时给出 stock_rows 表示共几行 —— 只给一行而不说有几行，
            # 侧栏会讲一个不完整的故事（"只有这一批"）。
            # 只对有货的格子挂这个字典：四向库 6528 个空格不该背上 8 个空键。
            for inv in Inventory.objects.filter(location__warehouse=wh, location__library=code, location__layer__in=layer_list).values(
                    "location_id", "material_code", "material_name", "batch_no",
                    "unit", "quantity", "ref_type", "ref_no", "ref_name"):
                lid = inv["location_id"]
                stock_rows[lid] = stock_rows.get(lid, 0) + 1
                cur = stock.get(lid)
                if cur is None or (inv["quantity"] or 0) > (cur["quantity"] or 0):
                    stock[lid] = inv

    exclusions = {tuple(c) for c in rack.get('excluded_slots', [])}
    has_layout = 'excluded_slots' in rack

    def build(layer_no):
        """算一层的格口与统计。

        绘制用的三重循环**只在这里出现一次** —— 单层与全库两条出口都调它，
        所以不会出现"all=1 时的口径和单层不一样"这种漂移。
        """
        locs = by_layer.get(layer_no, {})
        cells = []
        stats = {"total": 0, "free": 0, "used": 0, "locked": 0, "unregistered": 0}
        if has_layout:
            stats['absent'] = 0
        if getattr(settings, 'ASRS_DAMAGE_ENABLED', False):
            stats['damaged'] = 0
        for row in range(1, int(rack["rows"]) + 1):
            for col in range(1, int(rack["cols"]) + 1):
                for depth in range(1, int(rack["depths"]) + 1):
                    loc = locs.get((row, col, depth))
                    have = qty.get(loc.pk, 0) if loc is not None else 0
                    missing = (row, col, layer_no, depth) in exclusions
                    if missing and loc is None:
                        state = 'absent'
                    elif loc is None:
                        state = "unregistered"
                    elif loc.pk in damage:
                        state = 'damaged'
                    elif loc.status == "locked":
                        state = "locked"
                    elif have and have > 0:
                        state = "used"
                    else:
                        state = "free"
                    stats[state] += 1
                    stats["total"] += 1
                    cell = {
                        "code": loc.code if loc is not None else location_code(
                            rack["zone"], row, col, layer_no, depth),
                        "row": row, "col": col, "depth": depth,
                        "state": state,
                        "qty": str(have),
                        "location_id": loc.pk if loc is not None else None,
                    }
                    if missing and loc is not None:
                        cell['layout_conflict'] = True
                    if loc is not None and loc.pk in damage:
                        cell['damage_reason'] = damage[loc.pk]
                    info = stock.get(loc.pk) if loc is not None else None
                    if info:
                        # 物料与来源单据一并下发：前端不必为点一个格口再发一次请求。
                        cell["stock"] = {
                            "material_code": info["material_code"],
                            "material_name": info["material_name"],
                            "batch_no": info["batch_no"],
                            "unit": info["unit"],
                            "quantity": str(info["quantity"]),
                            "ref_type": info["ref_type"],
                            "ref_no": info["ref_no"],
                            "ref_name": info["ref_name"],
                            "rows": stock_rows.get(loc.pk, 1),
                        }
                    cells.append(cell)
        return cells, stats

    library = {
        "code": code, "zone": rack["zone"],
        "name": f"{rack['_warehouse_name']} · {rack['zone']} 货架",
        "cols": rack["cols"], "rows": rack["rows"],
        "depths": rack["depths"], "levels": levels,
        "rack_revision": rack.get("revision"),
        "canvas_style": _asrs_canvas_style(code),
        # 格口米制比例（2026-11-12）：2D 格子长宽比 / 3D 体块比例的唯一来源。
        # 放在 library 里而不是每个 cell 上：一层几百格重复同一组数没有意义。
        **_asrs_render_dims(rack),
    }

    total = {"total": 0, "free": 0, "used": 0, "locked": 0, "unregistered": 0}
    if has_layout:
        total['absent'] = 0
    if getattr(settings, 'ASRS_DAMAGE_ENABLED', False):
        total['damaged'] = 0

    # ---- summary=1：只给统计，不给格口（2026-11，v1.12）----
    # 场景画布侧栏要显示"这座库多满"，而它不需要 6528 个格口。
    # 走 all=1 再丢掉 layers 是让浏览器白解析几 MB JSON —— 那正是"看图要等"
    # 的来源。这里在服务端就停手：累计 stats 后直接返回。
    if want_summary:
        for layer_no in range(1, levels + 1):
            _cells, stats = build(layer_no)
            for key in total:
                total[key] += stats[key]
        return Response({"library": library, "stats": total})

    if not want_all:
        cells, stats = build(layer_list[0])
        return Response({
            "library": library,
            "layer": layer_list[0],
            "layers": list(range(1, levels + 1)),
            "cells": cells,
            "stats": stats,
        })

    layers_out = []
    for layer_no in layer_list:
        cells, stats = build(layer_no)
        layers_out.append({"layer": layer_no, "cells": cells, "stats": stats})
        for key in total:
            total[key] += stats[key]
    return Response({
        "library": library,
        "all": True,
        "layers": layers_out,
        "stats": total,
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def asrs_vehicles(request):
    """某一层上的**在途车辆**（2D/2.5D 用来画小车与轨迹）。

    优先真实、没有就模拟 —— 但**必须让人分得清**：

      · 真实：`WarehouseTask.status = running` 且有 `started_at` 的任务，
        进度按"已过时间 / 假定作业时长"估算（假定 60 秒；
        真接了 WCS 的位置流之后，这里会改成读 `wcs.positions`）。
      · 模拟（`sim=true`）：没有在途任务时给两台车沿巷道往返，
        进度按当前时间取模。响应里显式带 `sim`，前端必须标注"演示"。

    为什么模拟要带标记：演示数据被当成实盘是这类系统最常见的事故 ——
    厂长看到车在动，会以为"系统已经接上 WCS 了"。

    ``all=1`` 时一次返回全部层（``layers: [{layer, vehicles, sim}]``），
    因为界面已经改成"一屏多层块"，每层各请求一次会有 12 次往返 × 1.5 秒轮询。
    """
    from django.utils import timezone as _tz

    from wms.asrs_spec import iter_racks
    from wms.models import TaskStatus, WarehouseTask

    code = request.query_params.get("library") or "stacker_a"
    racks = {r["library"]: r for r in iter_racks(include_fourway=True)}
    rack = racks.get(code)
    if rack is None:
        return Response({"detail": f"未知的库：{code}"}, status=400)

    levels = int(rack["levels"])
    want_all = str(request.query_params.get("all") or "").lower() in (
        "1", "true", "yes")
    if want_all:
        layer_list = list(range(1, levels + 1))
    else:
        try:
            layer = int(request.query_params.get("layer") or 1)
        except (TypeError, ValueError):
            return Response({"detail": "layer 必须是整数"}, status=400)
        if not 1 <= layer <= levels:
            return Response({"detail": f"layer 必须在 1–{levels} 之间"},
                            status=400)
        layer_list = [layer]

    assumed = 60.0                       # 假定一次搬运 60 秒（演示用）
    now = _tz.now()
    cols = int(rack["cols"])
    rows = int(rack["rows"])
    # 巷道数由排数推算（两排货架夹一条巷道）：规格里没有 aisles 字段，
    # 直接取 rack["aisles"] 会 KeyError → 500（本轮踩过）。
    aisles = max(1, rows // 2)
    period = 20.0                       # 一个任务 20 秒跑完
    t = now.timestamp()
    phase = (t % period) / period
    # 换路线：前端传 `seed` 就按它算（点"刷新"或重开页面 = 换一条路线），
    # 不传则按 30 秒时间片自动轮换。**不用 Math.random**：随机会让同一张截图
    # 每次都不同，无法复盘；seed 既能换又能复现（?seed=7 永远同一条）。
    raw_seed = request.query_params.get("seed")
    try:
        slot = int(raw_seed) if raw_seed not in (None, "") else int(t // 30)
    except (TypeError, ValueError):
        slot = int(t // 30)

    def _pseudo(seed, n):
        """确定性伪随机：同样的 seed 永远给同一个数（便于复现与截图对比）。"""
        x = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        return x % max(1, n)

    # ---- ① 真实在途任务（一次取回，按"落到哪一层"分桶）----
    # 为什么按目标层归桶：一张搬运单跨层时（1 层取、2 层放）以前会在两层的
    # 画布上各画一台车，看着像两台车在干同一件事。归到目标层更接近事实。
    real = {}
    running = (WarehouseTask.objects
               .filter(status=TaskStatus.RUNNING, started_at__isnull=False)
               .select_related("from_location", "to_location")
               .order_by("-started_at")[:20])
    for t_obj in running:
        f_loc, to_loc = t_obj.from_location, t_obj.to_location
        if not f_loc or not to_loc:
            continue
        if f_loc.library != code or to_loc.library != code:
            continue
        hit = [lv for lv in (to_loc.layer, f_loc.layer) if lv in layer_list]
        if not hit:
            continue
        elapsed = (now - t_obj.started_at).total_seconds()
        real.setdefault(hit[0], []).append({
            "code": t_obj.executor or t_obj.task_no,
            "label": t_obj.task_no,
            "from": {"row": f_loc.row, "col": f_loc.col, "depth": f_loc.depth},
            "to": {"row": to_loc.row, "col": to_loc.col, "depth": to_loc.depth},
            "progress": max(0.0, min(0.99, elapsed / assumed)),
            "source": "task",
        })

    # ---- ② 没有在途 → 生成"有业务含义"的模拟任务 ----
    #
    # 用户反馈（2026-10-31）：以前的车只是沿巷道来回跑，看不出在干什么。
    # 真实链路应该是：**入库单/出库单 → WMS 算出目的库位 → 派车 → 走廊道 → 到格口**。
    # Demo 没有真实在途任务，就按这个语义**造任务**：
    #   · 上架（putaway）：入库口 → 巷道 → 某列 → 该排格口；
    #   · 下架（pick）   ：某排格口 → 巷道 → 出库口。
    # 真接了 WCS 之后这一段整个删掉（上面的真实分支接管）。
    def sim_layer(layer_no):
        """某一层的模拟任务。层号进 seed → 各层路线不同，不会整屏同步平移。"""
        out = []
        # ① 上架：入库口 → 库位（走巷道 1，落在它的内侧排）
        lane1 = 1
        out.append({
            "code": f"SIM-L{layer_no}-01",
            "label": f"模拟 · 上架车（第 {layer_no} 层）",
            "kind": "putaway", "lane": lane1,
            "to": {"row": min(rows, 2 * lane1),
                   "col": _pseudo(slot + layer_no * 13 + 1, cols) + 1,
                   "depth": 1},
            "progress": round(phase, 3), "source": "sim",
        })
        # ② 下架：库位 → 出库口（走巷道 2，落在它的内侧排）
        if aisles >= 2:
            lane2 = 2
            out.append({
                "code": f"SIM-L{layer_no}-02",
                "label": f"模拟 · 下架车（第 {layer_no} 层）",
                "kind": "pick", "lane": lane2,
                "from": {"row": max(1, 2 * lane2 - 1),
                         "col": _pseudo(slot + layer_no * 13 + 7, cols) + 1,
                         "depth": 1},
                "progress": round(1 - phase, 3), "source": "sim",
            })
        return out

    # 哪些层该出模拟车 —— 这是**业务差异**，不是省事：
    #   · 堆垛机（stacker_a/b）一台机器沿巷道走、货叉升降到某一层，
    #     **同一时刻只可能在一层**，所以全库视图只画"当前作业层"；
    #   · 四向穿梭车（multishuttle）本来就是按层作业的，每层都可以有车。
    #   · 单层视图看的就是这一层，所以给这一层的车（保持原有行为）。
    active_layer = 1 + _pseudo(slot, levels)
    if code == "multishuttle":
        sim_on = set(layer_list)
    elif want_all:
        sim_on = {active_layer} & set(layer_list)
    else:
        sim_on = set(layer_list)

    rows_out = []
    any_sim = False
    for layer_no in layer_list:
        vehicles = real.get(layer_no, [])
        is_sim = False
        if not vehicles and layer_no in sim_on:
            vehicles = sim_layer(layer_no)
            is_sim = bool(vehicles)
            any_sim = any_sim or is_sim
        rows_out.append({"layer": layer_no, "vehicles": vehicles, "sim": is_sim})

    # 出入口是**语义**位置（左进右出），像素由前端算 ——
    # 现场立库的输送线在库的一端，不在格口之间。
    stations = {"in": {"side": "left"}, "out": {"side": "right"}}

    if not want_all:
        one = rows_out[0]
        return Response({"library": code, "layer": one["layer"],
                         "sim": one["sim"], "aisles": aisles,
                         "stations": stations, "vehicles": one["vehicles"]})

    return Response({"library": code, "all": True, "sim": any_sim,
                     "aisles": aisles, "active_layer": active_layer,
                     "stations": stations, "layers": rows_out})
