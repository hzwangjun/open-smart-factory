"""OM API：销售订单。

业务主线（教程第 2 章"一张工单的完整旅程"）在这一层收口：
    销售订单 --convert--> 生产工单 --报工--> 完工 --入库--> 成品库存 --ship--> 已交付
三个动作 convert / shippable / ship 都只是"把参数交给 SalesOrderService"，
真正的规则与事务在 om/services.py 里，视图里不写业务。
"""

from django.db.models import Count, DecimalField, OuterRef, Subquery, Sum
from decimal import Decimal

from rest_framework import permissions, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.models import today
from common.scope import scoped
from common.search import apply_search
from mes.models import WorkOrder
from om.models import Customer, OrderStatus, SalesOrder, Supplier
from om.serializers import (CustomerSerializer, SalesOrderSerializer,
                            SupplierSerializer)
from om.services import SalesOrderService
from wms.models import StockMovement
from wms.services import StockShortage


def _scoped_orders():
    """销售订单自身没有 workshop 字段，按「产品的主产车间」过滤。

    统一走 common.scope.scoped()：车间过滤只有一个入口，禁止在这里手写 filter
    （早期版本曾在这里写 `workshop__in=list(shops) or ["__none__"]`，
      用一个不存在的车间码表达"空集合"，是反模式，已删除）。

    select_related 把 customer / supplier 一起 JOIN 出来：
    列表页要显示客户名和指定供应商，不 JOIN 就是每行一次查询（N+1）。
    """
    return (scoped(SalesOrder, "product__workshop")
            .select_related("product", "customer", "supplier"))


def _released_qty_subquery():
    """"已转工单的 plan_qty 合计"子查询，供 SalesOrderSerializer 免 N+1 读取。

    OuterRef 让子查询引用外层的 order.id，
    数据库会在**同一条 SQL** 里对每一行算一次，而不是回 Python 逐条查。
    output_field 必须显式给 DecimalField，否则 SQLite 用 float 求和出现精度漂移。
    """
    return (Subquery(
        WorkOrder.objects.filter(sales_order=OuterRef("pk"))
        .values("sales_order")
        .annotate(total=Sum("plan_qty"))
        .values("total")[:1],
        output_field=DecimalField(max_digits=12, decimal_places=2)))


def _num(v):
    """Decimal → float，方便直接放进 JSON 返回给前端"""
    return float(v or 0)


# 本页可搜字段：用户输入关键词时，后端就去这几个列里找（模糊 OR；`=` 开头为精确）。
# 形状：key（前端高级筛选可回传的 kw_field）→ (ORM 路径, 中文名)。
# ⚠ 只放文本列或 FK 的 __name/__code；金额/数量这类 DecimalField **不放**
#   （icontains 在数字列上要么报错、要么把 "50" 匹配到 "500"）。
# ⚠ 2026-10-25 从 3 个（订单号/客户名/客户编码）扩到 5 个，新增产品名称与产品编码。
# ⚠ 2026-10-26 回收 2 个（客户编码/产品编码）：**列表上根本没有这两列**
#   （「客户」列渲染 customer_name、「产品」列渲染 product_name）。
#   用户搜「006」时，某张订单因为产品编码 `P-LJ-006` 命中，
#   而页面上找不到任何 006 —— 结果不可解释，他只能判定"搜索坏了"。
#   判据见 common/search.py 模块头：**白名单里每一列都要在列表上看得见**。
#   要按编码搜：先把编码做成一列（那是另一个决定），而不是偷偷让它参与匹配。
SO_ORDER_SEARCH_FIELDS = {
    "order_no": ("order_no", "订单号"),
    "customer": ("customer__name", "客户名称"),
    "product": ("product__name", "产品名称"),
}

# 客户 / 供应商档案的搜索字段（两页原本就是同一套：编码/名称/联系人/电话）
CUSTOMER_SEARCH_FIELDS = {
    "code": ("code", "编码"),
    "name": ("name", "名称"),
    "contact": ("contact", "联系人"),
    "phone": ("phone", "电话"),
}
SUPPLIER_SEARCH_FIELDS = dict(CUSTOMER_SEARCH_FIELDS)


class RequireSalesOrderMenuForWrites(permissions.BasePermission):
    """订单写操作按当前角色菜单授权；读取维持既有范围规则。"""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        from dashboard.roles import role_config
        try:
            configs = [role_config(name) for name in user.groups.values_list("name", flat=True)]
            return (any(cfg and "orders" in cfg["menus"] for cfg in configs)
                    and not any(cfg and cfg["readonly"] for cfg in configs))
        except Exception:
            return False


class SalesOrderViewSet(viewsets.ModelViewSet):
    """销售订单 CRUD + 转工单 + 发货"""
    serializer_class = SalesOrderSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites, RequireSalesOrderMenuForWrites]

    def get_queryset(self):
        qs = _scoped_orders()
        st = self.request.query_params.get("status", "")
        overdue = self.request.query_params.get("overdue", "")
        # 搜索统一走 common.search（规则见那个模块头）：
        #   · 不传 kw_field → 白名单五个字段 OR 模糊搜 + 主键精确命中（纯数字时）
        #   · kw 以 `=` 开头 → 同一组字段改成"完全相等"匹配
        #   · kw_field=id / 某字段 → 后端合约保留（界面没用它，留给高级筛选）
        # 原来手写的 Q 已搬进 SO_ORDER_SEARCH_FIELDS。helper 内部同样是
        # **一次 Q 过滤**，不会写成 qs.filter(A) | qs.filter(B) 那种产生 JOIN、
        # 让同一条订单出现两行的写法。
        qs, _ = apply_search(qs, self.request, SO_ORDER_SEARCH_FIELDS)
        if st:
            qs = qs.filter(status=st)
        if overdue == "1":
            qs = qs.exclude(status=OrderStatus.DONE).filter(
                delivery_date__lt=today())
        # annotate 出 released_qty：列表页要显示"已转 / 还可转"，字段一多就容易写成
        # 在序列化器里逐条 .aggregate()，那就是 N+1（20 条订单 = 21 次查库）。
        # 放这里 annotate 后，整页数据一次查询搞定。
        return qs.annotate(released_qty=_released_qty_subquery()).order_by("-created_at")

    def perform_create(self, serializer):
        from common.scope import can_see_workshop
        from rest_framework.exceptions import PermissionDenied
        # 与 _scoped_orders 使用同一车间范围，包括空车间和空集合。
        if not can_see_workshop(serializer.validated_data["product"].workshop or ""):
            raise PermissionDenied("无权为该产品所属车间创建销售订单。")
        # 单号由后端生成，防止前端伪造/重复
        serializer.save(order_no=SalesOrder.next_no(),
                        created_by=self.request.user,
                        **({} if serializer.validated_data.get('sales_owner') else {'sales_owner':self.request.user}),
                        **({} if serializer.validated_data.get('business_date') else {'business_date':today()}))

    # ==================== 销售订单 → 生产工单 ====================
    @action(detail=True, methods=["post"])
    def convert(self, request, pk=None):
        """排产：把订单转成**一张**生产工单（一批），并自动生成派工单。

        一张订单 ↔ 多张工单：可以**多次调用**，每次排一批（先 600、再 400）。
        累计排产量不得超过订单可排上限（`max_deliverable_qty`，含超交允收率），
        超了 400 且说明已排/本次各多少；已排满时直接说"已全部排产完毕"。

        入参两种形态都收，但**只会用到一条计划**：
            {"plan_qty": 60, "plan_start": ..., "plan_end": ...}
            {"plans": [{"plan_qty": 60, ...}]}
        传多条计划 = 想一次排多批，现在直接 400（提示分多次提交），
        不静默取第一条。

        ⚠ 只认 `plan_qty` / `plan_start` / `plan_end` 三个键（service 层白名单）：
        单条形态下这里会把**整个 `request.data`** 当成一条 plan，所以任何多余键
        （`workshop` / `machine_id` / `team` / 别的）都会 400，而不是被这层吞掉。
        车间与机台由「派工单」承担 —— 转单成功后会按工艺路线的工序逐道生成，
        车间取工序上写明的车间，机台留空等车间主任指派。
        """
        order = self.get_object()          # 已经过车间数据范围过滤
        data = request.data or {}
        plans = data.get("plans")
        if not plans:                       # 单条形态 → 归一化成列表
            plans = [data] if data.get("plan_qty") else []
        # 过滤掉前端可能带的空行
        plans = [p for p in plans if p and p.get("plan_qty")]

        try:
            wo, dispatches = SalesOrderService.convert_to_work_orders(
                order.pk, plans, actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)

        from .material_planning import plan_row
        order.refresh_from_db()
        return Response({
            "material_plan": plan_row(wo.material_plan),
            "order_id": order.pk,
            "order_no": order.order_no,
            "order_status": order.status,
            "order_status_display": order.get_status_display(),
            # 工单没有车间/机台了（派工才指定），所以这里也不下发这两个字段。
            # 前端建单成功后只需知道"建了哪几张单、多少量"，车间到派工页再选。
            # 一次调用只建一张工单，仍按数组下发：前端已在按数组渲染，
            # 把形状从数组改成对象会让它读到 undefined 而**不报错**。
            "converted": [{
                "id": wo.pk,
                "wo_no": wo.wo_no,
                "plan_qty": _num(wo.plan_qty),
                "team": wo.team,
                "dispatches": len(dispatches),
            }],
            # 一转单就派好工：把派了哪几道工序直接告诉前端，
            # 用户点完"转工单"就能看到"已生成 5 张派工单（制布→凹印→…）"。
            "dispatch_count": len(dispatches),
            "route_step_count": len({s.pk for s in (wo.route.steps.all() if wo.route else [])}),
            "dispatches": [{
                "id": d.pk,
                "dispatch_no": d.dispatch_no,
                "step": d.step.name if d.step else "",
                "workshop": d.workshop,
                "workshop_display": d.get_workshop_display(),
                "plan_qty": _num(d.plan_qty),
            } for d in dispatches],
        })

    # ==================== 可发货量 ====================
    @action(detail=True, methods=["get"])
    def shippable(self, request, pk=None):
        """本次最多能发多少 —— 发货弹窗打开时先问它。

        两个上限：
            stock_available      成品仓可用库存（没入库就是 0 → 自动拦住"未入库先发货"）
            order_remaining_qty  订单剩余可交量（含超交允收率）
        limit_by 告诉前端是被哪一个卡住的，UI 才能显示"受成品库存限制"。
        """
        order = self.get_object()
        try:
            info = SalesOrderService.shippable_info(order.pk)
        except SalesOrder.DoesNotExist:
            return Response({"detail": "订单不存在"}, status=404)

        ceiling = order.max_deliverable_qty
        order_remaining = ceiling - order.delivered_qty
        if order_remaining < 0:
            order_remaining = Decimal("0")
        stock = Decimal(str(info["stock_available"] or 0))
        shippable = Decimal(str(info["shippable_qty"] or 0))

        if shippable <= 0:
            limit_by = "none"
        elif stock <= order_remaining:
            limit_by = "stock"
        else:
            limit_by = "order"

        return Response({
            "order_id": order.pk,
            "order_no": order.order_no,
            "total_qty": _num(order.total_qty),
            "delivered_qty": _num(order.delivered_qty),
            "remaining_qty": _num(order.remaining_qty),
            "order_remaining_qty": _num(order_remaining),
            "over_delivery_rate": _num(order.over_delivery_rate),
            "stock_available": _num(stock),
            "shippable_qty": _num(shippable),
            "limit_by": limit_by,
            "product_code": info["product_code"],
            "product_name": info["product_name"],
        })

    # ==================== 发货 ====================
    @action(detail=True, methods=["post"])
    def ship(self, request, pk=None):
        """发货：扣成品库存 + 记出库流水 + 回写订单已交付数量。

        入参：{"qty": 30, "location_id": 7, "batch_no": ""}
        location_id 必填 —— 仓管要明确知道从哪个库位出货。
        """
        order = self.get_object()
        data = request.data or {}
        try:
            qty = Decimal(str(data.get("qty") or 0))
        except Exception:
            return Response({"detail": "发货数量格式不正确"}, status=400)
        location_id = data.get("location_id") or data.get("location")
        if not location_id:
            return Response({"detail": "请选择发货库位"}, status=400)

        before = StockMovement.objects.filter(
            ref_type="sales_order", ref_no=order.order_no).count()
        try:
            SalesOrderService.ship(
                order.pk, qty, location_id,
                batch_no=data.get("batch_no") or "",
                actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        except StockShortage as e:
            return Response({"detail": str(e)}, status=400)

        order.refresh_from_db()
        # 这次发货产生的流水（可能跨批次 → 多条），如实返回让用户能对账
        from wms.serializers import StockMovementSerializer
        mvs = list(StockMovement.objects
                   .filter(ref_type="sales_order", ref_no=order.order_no)
                   .order_by("id")[before:])
        return Response({
            "shipped": True,
            "shipped_qty": _num(qty),
            "batches": len(mvs),
            "movements": StockMovementSerializer(mvs, many=True).data,
            "delivered_qty": _num(order.delivered_qty),
            "remaining_qty": _num(order.remaining_qty),
            "order_status": order.status,
            "order_status_display": order.get_status_display(),
            "message": f"发货成功：本次发货 {_num(qty)}"
                       + (f"，扣减 {len(mvs)} 个批次" if len(mvs) > 1 else ""),
        })


# ==================== 客户 / 供应商主数据 ====================
class CustomerViewSet(viewsets.ModelViewSet):
    """客户档案 CRUD。

    不按车间做数据范围过滤：客户是全厂共用的主数据，销售部一个人维护。
    如果按车间过滤，会出现"制袋车间的订单查不到柔印车间的客户"这种荒唐结果。
    """
    serializer_class = CustomerSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        qs = Customer.objects.all()
        # 一次 Q 过滤（不写成 filter(A) | filter(B)：那样会 JOIN 出重复行）。
        # 具体搜哪几个字段见 CUSTOMER_SEARCH_FIELDS —— 下拉里能选的就是它们。
        qs, _ = apply_search(qs, self.request, CUSTOMER_SEARCH_FIELDS)
        active = self.request.query_params.get("active", "")
        if active == "1":
            qs = qs.filter(is_active=True)
        # orders.count 做 annotate 而不是在序列化器里逐条 count（N+1）
        return qs.annotate(order_count=Count("orders")).order_by("code")

    def perform_create(self, serializer):
        from .crm_models import CRMProfile
        from django.db import transaction
        with transaction.atomic():
            customer=serializer.save(created_by=self.request.user)
            CRMProfile.objects.create(customer=customer,owner=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    def perform_destroy(self, instance):
        # 客户被订单引用时，外键是 PROTECT —— 直接 delete() 会抛 ProtectedError，
        # 而 DRF 不认这个异常，结果是 **500**，前端只能看到"服务器错误"。
        # 转成 400 + 可读提示，用户才知道"不是系统坏了，是这个客户不能删"。
        from django.db.models import ProtectedError
        from rest_framework.exceptions import ValidationError

        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError(
                "该客户已被订单引用，不能删除。如需停用，请把「启用」改为否。")


class SupplierViewSet(viewsets.ModelViewSet):
    """供应商档案 CRUD。口径与客户一致。"""
    serializer_class = SupplierSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        qs = Supplier.objects.all()
        qs, _ = apply_search(qs, self.request, SUPPLIER_SEARCH_FIELDS)
        st = self.request.query_params.get("supply_type", "")
        if st:
            qs = qs.filter(supply_type=st)
        active = self.request.query_params.get("active", "")
        if active == "1":
            qs = qs.filter(is_active=True)
        return qs.annotate(order_count=Count("orders")).order_by("code")

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    def perform_destroy(self, instance):
        from django.db.models import ProtectedError
        from rest_framework.exceptions import ValidationError

        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError(
                "该供应商已被订单引用，不能删除。如需停用，请把「启用」改为否。")


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def om_choices(request):
    """建单用的下拉选项：客户、供应商。

    为什么 label 里要带编码：
    车间里"华南零食集团"经常有两家分公司，只显示名字必然选错；
    带编码（C0001 华南零食集团）才能真正区分。

    为什么额外返回 address/contact/phone：
    前端选中客户后要**立刻自动带出收货信息**。让它再发一次详情请求也能做，
    但那是"选一次客户发两次请求"，而且中间会有一次空地址的跳变。
    这些是**只读的展示数据**，前端拿去填表，落库由后端 create() 兜底
    （两边用 SalesOrder.ship_to_defaults_from 同一个口径）。
    """
    customers = [{
        "value": str(c.id), "label": f"{c.code} {c.name}", "name": c.name,
        "address": c.address or "", "contact": c.contact or "",
        "phone": c.phone or "", "payment_days": c.payment_days,
    } for c in Customer.objects.filter(is_active=True).order_by("code")]

    suppliers = [{
        "value": str(s.id), "label": f"{s.code} {s.name}", "name": s.name,
        "supply_type": s.supply_type,
        "supply_type_display": s.get_supply_type_display(),
    } for s in Supplier.objects.filter(is_active=True).order_by("code")]

    # 供应类别枚举：放在这里而不是 mdm/choices —— 它是 Supplier 的字段，
    # 让 mdm 去 import om 的枚举会把模块方向搞反（mdm 是被依赖方）。
    supply_types = [{"value": v, "label": n}
                    for v, n in Supplier.SupplyType.choices]

    from django.contrib.auth import get_user_model
    from .crm_api import manager
    users=get_user_model().objects.filter(is_active=True)
    if not manager(request.user):users=users.filter(pk=request.user.pk)
    return Response({"customers": customers, "suppliers": suppliers,
                     "sales_owners":[{'value':str(u.pk),'label':u.get_full_name() or u.username} for u in users.order_by('username')[:500]],
                     "supply_types": supply_types})


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def order_stats(request):
    """订单看板小统计"""
    rows = (_scoped_orders().values("status")
            .annotate(n=Count("id"), qty=Sum("total_qty")))
    by = {r["status"]: {"count": r["n"], "qty": _num(r["qty"])} for r in rows}
    return Response({
        "total": _scoped_orders().count(),
        "by_status": by,
        "overdue": _scoped_orders().exclude(
            status=OrderStatus.DONE).filter(
            delivery_date__lt=today()).count(),
    })
