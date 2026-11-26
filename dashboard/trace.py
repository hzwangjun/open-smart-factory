"""单据全生命周期追溯：点一个单号，看到它从头到尾发生了什么。

为什么要单独做
------------
用户原话："产品/物料、销售订单、生成订单、派工单、仓储都是有关系的字段，
系统上都没有体现出来，也没有链接跳转查看一个业务单据的状态进展和完整生命周期。"

现状的问题不是"数据没有"——数据都在，只是散在 5 张表里，用户要自己脑内拼：
    订单 SO-0011 → 有几张工单？→ 报了多少？→ 质检有没有？→ 入库了吗？→ 发了多少？
本模块把这条链一次性查出来，返回**按阶段分组的 stages**，前端只要照着渲染时间轴即可。

三个入口
--------
    sales_order → 订单 + 它派生的工单 + 每张工单的报工/质检/入库 + 发货出库
    work_order  → 上游订单（反查）+ 报工 + 质检 + 入库 + 关联发货
    product     → BOM + 各库位库存 + 近期出入库流水 + 关联订单

权限
----
本模块是**最容易越权**的地方（一张订单会牵出别的车间的数据），所以：
所有查询一律走 common.scope.scoped()，不写裸 filter。
车间主任点开别人的单号，只会看到"不可见"，不会看到数据。
"""

from common.dicts import dict_labels, label_of

from decimal import Decimal

from django.db.models import F, Prefetch, Q
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.enums import workshop_label
from common.scope import scoped, is_all_workshops
from mes.models import QualityRecord, ReportRecord, WoStatus, WorkOrder
from mdm.models import Bom, Product
from om.models import SalesOrder
from wms.models import Inventory, StockMovement

# 物料、产品、成品是同一种编码体系，所以产品视图里能直接用 material_code 查库存
DOC_TYPES = ("sales_order", "work_order", "product")


def _n(v):
    """Decimal/None → float（JSON 友好）"""
    return float(v) if isinstance(v, (Decimal,)) else (float(v) if v is not None else 0)


def _dt(v):
    if not v:
        return ""
    if timezone.is_aware(v):
        v = timezone.localtime(v)
    return v.strftime("%Y-%m-%d %H:%M:%S")


# ==================== 各阶段的数据组装 ====================
def _visible_machines(wos):
    from mes.models import DispatchList
    from mdm.models import Machine
    result = {}
    rows = scoped(DispatchList, "workshop", shared=False).filter(
        work_order_id__in=[w.pk for w in wos], machine_id__in=scoped(Machine, "workshop", shared=False).values("pk")
    ).values_list("work_order_id", "machine__name")
    for wo_id, name in rows:
        result.setdefault(wo_id, set()).add(name)
    return result


def _wo_items(wos, ws_of):
    """生产工单阶段。

    ``ws_of`` = ``{工单 id: 唯一车间码 或 None}``，由调用方用
    ``mes.scoping.workshop_map()`` 一次算好传进来 —— 工单自己没有车间字段了。
    为什么不在函数内部算：这个函数是"纯展示"，算归属要查库；
    放在调用方（那里本来就已取过 wos）可以复用它已经有的 queryset。
    """
    wos = list(wos)
    machines = _visible_machines(wos)
    dispatch_map = _finished_receipt_dispatch_map(wos)
    received = {dispatch_map[ref_no] if kind == 'dispatch_step' else ref_no for kind, ref_no in
                _finished_receipt_movements(wos, dispatch_map).values_list('ref_type', 'ref_no')}
    from mes.serializers import receipt_qty_subquery, receipt_scope_complete_expression
    receipt_rows = WorkOrder.objects.filter(pk__in=[w.pk for w in wos]).annotate(
        trace_received_qty=receipt_qty_subquery(), trace_scope_complete=receipt_scope_complete_expression()
    ).values_list('pk', 'good_qty', 'trace_received_qty', 'trace_scope_complete')
    statuses = {}
    for pk, good, qty, complete in receipt_rows:
        if not complete:
            statuses[pk] = None
        else:
            good, qty = Decimal(str(good or 0)), Decimal(str(qty or 0))
            statuses[pk] = ('partial' if qty > 0 else 'none') if good > qty else 'full'
    return [{
        "doc_type": "work_order", "id": w.pk, "doc_no": w.wo_no,
        "status": w.status, "status_display": w.get_status_display(),
        "progress_pct": w.progress_pct, "good_rate": w.good_rate,
        # 车间与机台都从派工单来（工单没有这两个字段了）。
        # 跨车间时显示"多车间"，不挑一个 —— 挑就是替业务猜。
        "workshop_display": (workshop_label(ws_of.get(w.pk))
                             if ws_of.get(w.pk) else "未派工/多车间"),
        "machine_name": "、".join(sorted(machines.get(w.pk, set()))),
        "team": w.team,
        "plan_qty": _n(w.plan_qty), "finished_qty": _n(w.finished_qty),
        "good_qty": _n(w.good_qty), "scrap_qty": _n(w.scrap_qty),
        "plan_start": _dt(w.plan_start),
        "received": True if w.wo_no in received else (False if is_all_workshops() else None),
        "receipt_status": statuses.get(w.pk),
    } for w in wos]


def _report_items(qs):
    return [{
        "doc_type": "report", "id": r.pk, "wo_no": r.work_order.wo_no,
        "quality_batch_no": r.quality_batch.batch_no if r.quality_batch_id else "",
        "qty": _n(r.qty), "good_qty": _n(r.good_qty),
        "scrap_qty": _n(r.scrap_qty), "operator": r.operator,
        "step_name": r.step_name, "remark": r.remark,
        "unit": label_of("uom", r.effective_unit) if r.effective_unit else "",
        "status_display": "已冲销" if r.is_reversed else "有效",
        "reverse_reason": r.reverse_reason if r.is_reversed else "",
        "reported_at": _dt(r.reported_at),
    } for r in qs]


def _qc_items(qs):
    return [{
        "doc_type": "qc", "id": q.pk, "wo_no": q.work_order.wo_no,
        "qc_type_display": q.get_qc_type_display(),
        "result_display": q.get_result_display(),
        "defect_desc": q.defect_desc,
        "qty_checked": _n(q.qty_checked), "qty_defect": _n(q.qty_defect),
        "inspector": q.inspector, "inspected_at": _dt(q.inspected_at),
    } for q in qs]


def _batch_qc_items(work_orders):
    from mes.models import DispatchList, QualityBatch
    from mes.quality_batches import batch_totals
    ids = [wo.pk for wo in work_orders]
    if not ids:
        return []
    batches = (QualityBatch.objects.filter(work_order_id__in=ids,
                    dispatch__in=scoped(DispatchList, "workshop", shared=False))
               .select_related("work_order", "dispatch").prefetch_related("events").order_by("id"))
    result = []
    for batch in batches:
        totals = batch_totals(batch)
        result.append({"wo_no": batch.work_order.wo_no, "dispatch_no": batch.dispatch.dispatch_no,
                       "batch_no": batch.batch_no, "unit": batch.unit,
                       "quantity": _n(totals["quantity"]), "uninspected": _n(totals["uninspected"]),
                       "good": _n(totals["good"]), "pending_defect": _n(totals["pending_defect"]),
                       "scrapped": _n(totals["scrapped"])})
    return result


def _batch_source_items(work_orders):
    from mes.models import DispatchList, QualityBatchSource
    visible = scoped(DispatchList, "workshop", shared=False)
    links = (QualityBatchSource.objects.filter(target__work_order_id__in=[wo.pk for wo in work_orders],
                 source__dispatch__in=visible, target__dispatch__in=visible)
             .select_related("source", "target", "source__dispatch", "target__dispatch").order_by("id"))
    return [{"source_dispatch": x.source.dispatch.dispatch_no, "source_batch": x.source.batch_no,
             "target_dispatch": x.target.dispatch.dispatch_no, "target_batch": x.target.batch_no,
             "quantity": _n(x.quantity), "unit": x.source.unit,
             "status_display": "已撤销" if x.revoked_at else "有效",
             "revoke_reason": x.revoke_reason, "revoked_by": x.revoked_by,
             "revoked_at": _dt(x.revoked_at)} for x in links]


def _batch_qc_event_items(work_orders):
    from mes.models import DispatchList, QualityBatchEvent
    visible = scoped(DispatchList, "workshop", shared=False)
    events = (QualityBatchEvent.objects.filter(batch__work_order_id__in=[wo.pk for wo in work_orders],
                                                batch__dispatch__in=visible)
              .select_related("batch", "batch__dispatch", "batch__work_order").order_by("id"))
    return [{"wo_no": e.batch.work_order.wo_no, "dispatch_no": e.batch.dispatch.dispatch_no,
             "batch_no": e.batch.batch_no, "record_no": e.pk, "source_no": e.parent_id,
             "kind_display": e.get_kind_display(), "quantity": _n(e.quantity),
             "good_qty": None if e.kind in (e.REWORK, e.SCRAP) else _n(e.good_qty),
             "unit": e.batch.unit, "remark": e.remark, "actor": e.actor,
             "created_at": _dt(e.created_at)} for e in events]


def _unit_labels():
    from mdm.models import Uom
    return {**dict(Uom.choices), **dict_labels("uom", active_only=False)}


def _mv_items(qs):
    labels = _unit_labels()
    return [{
        "doc_type": "movement", "id": m.pk, "movement_no": m.movement_no,
        "mtype": m.mtype, "mtype_display": m.get_mtype_display(),
        "material_code": m.material_code, "material_name": m.material_name,
        "batch_no": m.batch_no, "quantity": _n(m.quantity), "unit": m.unit,
        "unit_display": labels.get(m.unit, m.unit or ""),
        "location_code": m.location.code if m.location_id else "",
        "ref_type": m.ref_type, "ref_no": m.ref_no,
        "operator": m.operator, "created_at": _dt(m.created_at),
    } for m in qs]


def _order_items(qs):
    return [{
        "doc_type": "sales_order", "id": o.pk, "doc_no": o.order_no,
        "customer": o.customer.name if o.customer_id else "",
        "product_name": o.product.name if o.product_id else "",
        "status": o.status, "status_display": o.get_status_display(),
        "total_qty": _n(o.total_qty), "delivered_qty": _n(o.delivered_qty),
        "remaining_qty": _n(o.remaining_qty), "progress_pct": o.progress_pct,
        "delivery_date": o.delivery_date.isoformat() if o.delivery_date else "",
        "is_overdue": o.is_overdue,
    } for o in qs]


# ==================== 三个入口 ====================
def _visible_trace_records(model):
    """工单级记录随可见工单，派工级记录同时受派工车间约束。"""
    from mes.models import DispatchList
    from mes.scoping import scope_by_work_order
    qs = scope_by_work_order(model).select_related("work_order__product")
    if model is ReportRecord:
        qs = qs.select_related("quality_batch")
    return qs.filter(Q(dispatch__isnull=True) | Q(dispatch__in=scoped(DispatchList, "workshop", shared=False)))


def _trace_sales_order(no):
    order = (scoped(SalesOrder, "product__workshop")
             .select_related("product").filter(order_no=no).first())
    if order is None:
        return None

    from mes.scoping import (scope_by_work_order, visible_work_orders,
                         workshop_map)

    wo_qs = visible_work_orders().select_related("sales_order") \
        .filter(sales_order=order).order_by("id")
    wos = list(wo_qs)
    ws_of = workshop_map(wo_qs)
    wo_ids = [w.pk for w in wos]

    reports = _visible_trace_records(ReportRecord) \
        .filter(work_order_id__in=wo_ids).order_by("-reported_at") if wo_ids else []
    qcs = _visible_trace_records(QualityRecord) \
        .filter(work_order_id__in=wo_ids).order_by("-inspected_at") if wo_ids else []
    stock_in = _finished_receipt_movements(wos)
    ship = scoped(StockMovement, shared=True).filter(
        mtype="outbound", ref_type="sales_order", ref_no=order.order_no).order_by("id")

    issues, outputs = _sales_order_work_order_trace(wos)

    return {
        "doc_type": "sales_order", "doc_no": order.order_no,
        "title": f"销售订单 {order.order_no}",
        "status": order.status, "status_display": order.get_status_display(),
        "progress_pct": order.progress_pct,
        "summary": {
            "客户": order.customer.name if order.customer_id else "",
            "产品": order.product.name if order.product_id else "",
            "订单数量": _n(order.total_qty),
            "已交付": _n(order.delivered_qty),
            "交期": order.delivery_date.isoformat() if order.delivery_date else "",
            "超交率(%)": _n(order.over_delivery_rate),
            "工单数": len(wos),
        },
        "stages": [
            {"key": "order", "title": "销售订单", "items": _order_items([order])},
            {"key": "work_order", "title": "生产工单",
             "items": _wo_items(wos, ws_of)},
            {"key": "material_issue", "title": "实际领料流水", "items": issues},
            {"key": "material_return", "title": "实际退料流水", "items": _material_return_trace(wos)},
            {"key": "step_output", "title": "工序产出单据", "items": outputs},
            {"key": "report", "title": "报工记录", "items": _report_items(reports)},
            {"key": "batch_qc", "title": "批次检验与处置", "items": _batch_qc_items(wos)},
            {"key": "batch_qc_event", "title": "批次检验处置记录", "items": _batch_qc_event_items(wos)},
            {"key": "batch_source", "title": "工序批次来源", "items": _batch_source_items(wos)},
            {"key": "qc", "title": "质检记录", "items": _qc_items(qcs)},
            {"key": "stock_in", "title": "完工入库", "items": _mv_items(stock_in)},
            {"key": "ship", "title": "发货出库", "items": _mv_items(ship)},
        ],
    }


def _work_order_issue_movements(wo):
    """实际出库流水；外部仓无本地流水时不推测批次。"""
    from mds.models import MaterialDispatch, MaterialIssue
    from mes.models import DispatchList
    dispatch_numbers = list(scoped(DispatchList, "workshop", shared=False).filter(work_order=wo).values_list("dispatch_no", flat=True))
    issues = MaterialIssue.objects.filter(work_order_no=wo.wo_no)
    if not is_all_workshops():
        issues = issues.filter(dispatch_no__in=dispatch_numbers)
    issue_numbers = issues.values_list("issue_no", flat=True)
    material_dispatch_numbers = scoped(MaterialDispatch, "workshop", shared=False).filter(
        Q(source_type="dispatch", source_no__in=dispatch_numbers) |
        Q(source_type="work_order", source_no=wo.wo_no), biz_type="issue"
    ).values_list("dispatch_no", flat=True)
    return (scoped(StockMovement, shared=True).filter(mtype="outbound").filter(
        Q(ref_type="work_order", ref_no=wo.wo_no, pk__in=scoped(StockMovement, shared=False).values("pk")) |
        Q(ref_type="dispatch_step", ref_no__in=dispatch_numbers) |
        Q(ref_type="material_issue", ref_no__in=issue_numbers) |
        Q(ref_type="material_dispatch", ref_no__in=material_dispatch_numbers)
    ).select_related("location").order_by("id"))


def _material_return_trace(wos):
    """关联实际退料入库流水；无本地流水时不推断批次或库存。"""
    from mes.models import DispatchList
    from mds.models import MaterialDispatch
    if not wos:
        return []
    wo_by_id = {wo.pk: wo.wo_no for wo in wos}
    dispatch_map = dict(scoped(DispatchList, "workshop", shared=False)
                        .filter(work_order_id__in=wo_by_id)
                        .values_list("dispatch_no", "work_order_id"))
    returns = scoped(MaterialDispatch, "workshop", shared=False).filter(
        Q(source_type="dispatch", source_no__in=dispatch_map) |
        Q(source_type="work_order", source_no__in=wo_by_id.values()), biz_type="return")
    mapping = {number: wo_by_id[dispatch_map[source]] if kind == "dispatch" else source
               for number, kind, source in returns.values_list("dispatch_no", "source_type", "source_no")}
    movements = scoped(StockMovement, shared=True).filter(
        mtype="inbound", ref_type="material_dispatch", ref_no__in=mapping
    ).select_related("location").order_by("id")
    return [{**row, "wo_no": mapping[row["ref_no"]]} for row in _mv_items(movements)]


def _finished_receipt_dispatch_map(wos):
    from mes.models import DispatchList
    from mes.services import last_step_ids, counts_for_wo_output
    if not wos:
        return {}
    ids = [wo.pk for wo in wos]
    last = last_step_ids(ids)
    dispatches = scoped(DispatchList, 'workshop', shared=False).filter(work_order_id__in=ids)
    wo_numbers = {wo.pk: wo.wo_no for wo in wos}
    return {number: wo_numbers[wo_id] for number, wo_id, step in dispatches.values_list('dispatch_no', 'work_order_id', 'step_id')
            if counts_for_wo_output(last.get(wo_id), step, True)}


def _finished_receipt_movements(wos, dispatch_map=None):
    """工单直接入库及有权限查看的末道派工入库，不混入中间工序。"""
    if not wos:
        return StockMovement.objects.none()
    numbers = dispatch_map if dispatch_map is not None else _finished_receipt_dispatch_map(wos)
    return scoped(StockMovement, shared=True).filter(mtype='inbound').filter(
        Q(ref_type='work_order', ref_no__in=[wo.wo_no for wo in wos]) |
        Q(ref_type='dispatch_step', ref_no__in=numbers)).order_by('id')


def _work_order_output_orders(wo):
    """展示工序生成的入库和移库单，分别保留实收、上架和移库数量。"""
    from wms.models import InboundOrder, TransferOrder
    from mes.models import DispatchList
    numbers = list(scoped(DispatchList, "workshop", shared=False).filter(work_order=wo).values_list("dispatch_no", flat=True))
    inbound = _production_inbound_orders(numbers, [wo.wo_no])
    transfers = scoped(TransferOrder, "to_warehouse__workshop", shared=True).filter(
        source_no__in=numbers).prefetch_related("lines")
    return _output_rows(inbound, transfers)


def _production_inbound_orders(dispatch_numbers, work_order_numbers):
    """工单直申的明细按实际派工范围过滤，避免共享仓泄露其他车间。"""
    from wms.models import InboundOrder, InboundOrderLine

    direct = Q(production_request__work_order__wo_no__in=work_order_numbers,
               source_no=F('production_request__work_order__wo_no'))
    orders = scoped(InboundOrder, 'warehouse__workshop', shared=True).filter(
        Q(source_no__in=dispatch_numbers) | direct, biz_type='production')
    lines = InboundOrderLine.objects.all()
    if not is_all_workshops():
        lines = lines.filter(Q(order__source_no__in=dispatch_numbers) |
                             Q(production_claim__dispatch__dispatch_no__in=dispatch_numbers))
    return orders.prefetch_related(Prefetch('lines', queryset=lines))


def _output_rows(inbound, transfers):
    items = []
    labels = _unit_labels()
    for order in inbound:
        for line in order.lines.all():
            items.append({"order_no": order.order_no, "source_no": order.source_no,
                "kind": "生产入库", "status_display": order.get_status_display(),
                "material_code": line.material_code, "batch_no": line.batch_no, "unit": line.unit,
                "unit_display": labels.get(line.unit, line.unit or ""),
                "plan_qty": _n(line.plan_qty), "received_qty": _n(line.received_qty),
                "putaway_qty": _n(line.putaway_qty), "moved_qty": None})
    for order in transfers:
        for line in order.lines.all():
            items.append({"order_no": order.order_no, "source_no": order.source_no,
                "kind": "工序转库", "status_display": order.get_status_display(),
                "material_code": line.material_code, "batch_no": line.batch_no, "unit": line.unit,
                "unit_display": labels.get(line.unit, line.unit or ""),
                "plan_qty": _n(line.plan_qty), "received_qty": None, "putaway_qty": None,
                "moved_qty": _n(line.moved_qty)})
    return items


def _sales_order_work_order_trace(wos):
    """按可见工单批量读取领料及产出，查询数不随工单数线性增长。"""
    from mes.models import DispatchList
    from mds.models import MaterialDispatch, MaterialIssue
    from wms.models import InboundOrder, TransferOrder
    if not wos:
        return [], []
    wo_by_id = {w.pk: w.wo_no for w in wos}
    dispatch_map = {number: wo_by_id[wo_id] for number, wo_id in
                    scoped(DispatchList, "workshop", shared=False).filter(work_order_id__in=wo_by_id).values_list("dispatch_no", "work_order_id")}
    issue_qs = MaterialIssue.objects.filter(work_order_no__in=wo_by_id.values())
    if not is_all_workshops():
        issue_qs = issue_qs.filter(dispatch_no__in=dispatch_map)
    issue_map = dict(issue_qs.values_list("issue_no", "work_order_no"))
    issue_dispatches = scoped(MaterialDispatch, "workshop", shared=False).filter(
        Q(source_type="dispatch", source_no__in=dispatch_map) |
        Q(source_type="work_order", source_no__in=wo_by_id.values()), biz_type="issue")
    dispatch_issue_map = {
        number: dispatch_map[source] if source_type == "dispatch" else source
        for number, source_type, source in issue_dispatches.values_list("dispatch_no", "source_type", "source_no")
    }
    maps = {"work_order": {no: no for no in wo_by_id.values()}, "dispatch_step": dispatch_map,
            "material_issue": issue_map, "material_dispatch": dispatch_issue_map}
    clauses = Q()
    for kind, mapping in maps.items():
        clause = Q(ref_type=kind, ref_no__in=mapping)
        if kind == "work_order":
            clause &= Q(pk__in=scoped(StockMovement, shared=False).values("pk"))
        clauses |= clause
    movements = scoped(StockMovement, shared=True).filter(mtype="outbound").filter(clauses).select_related("location").order_by("id")
    issues = [{**row, "wo_no": maps[row["ref_type"]][row["ref_no"]]} for row in _mv_items(movements)]
    inbound = _production_inbound_orders(dispatch_map, wo_by_id.values())
    transfers = scoped(TransferOrder, "to_warehouse__workshop", shared=True).filter(
        source_no__in=dispatch_map).prefetch_related("lines")
    outputs = [{**row, "wo_no": dispatch_map.get(row["source_no"], row["source_no"])}
               for row in _output_rows(inbound, transfers)]
    return issues, outputs


def _trace_work_order(no):
    from mes.scoping import (scope_by_work_order, visible_work_orders,
                         workshop_map)

    wo_qs = (visible_work_orders()
             .select_related("product", "route", "sales_order")
             .filter(wo_no=no))
    wo = wo_qs.first()
    if wo is None:
        return None
    # 追溯面板要显示"这张单在哪个车间做的"：工单没有车间了，从派工单推。
    # 单张工单也要走同一个封装，避免这里另写一套 join。
    ws_of = workshop_map(wo_qs)

    order_qs = (scoped(SalesOrder, "product__workshop")
                .filter(pk=wo.sales_order_id)) if wo.sales_order_id else []

    reports = _visible_trace_records(ReportRecord) \
        .filter(work_order=wo).order_by("-reported_at")
    qcs = _visible_trace_records(QualityRecord) \
        .filter(work_order=wo).order_by("-inspected_at")
    stock_in = _finished_receipt_movements([wo])
    ship = (scoped(StockMovement, shared=True).filter(
                mtype="outbound", ref_type="sales_order", ref_no=wo.sales_order.order_no)
            .order_by("id")) if wo.sales_order_id else []

    # 工艺路线的工序也算生命周期的一环（这个工单按什么工艺做出来的）
    steps = []
    if wo.route_snapshot:
        steps = [{"seq": s.get("seq"), "name": s.get("name", ""),
                  "workshop_display": workshop_label(s.get("workshop")) if s.get("workshop") else "",
                  "work_center": s.get("work_center", ""),
                  "std_hours": _n(s.get("std_hours")),
                  "qc_required": s.get("qc_required", False)}
                 for s in wo.route_snapshot.get("steps", [])]
    elif wo.route_id:
        steps = [{"seq": s.seq, "name": s.name,
                  "workshop_display": s.get_workshop_display(),
                  # work_center 2026-11-20 起是 FK；快照分支存的是名字字符串，
                  # 这里也要输出名字，两个分支同构（追溯面板直接显示）。
                  "work_center": s.work_center.name if s.work_center_id else "",
                  "std_hours": _n(s.std_hours),
                  "qc_required": s.qc_required}
                 for s in wo.route.steps.all()]

    return {
        "doc_type": "work_order", "doc_no": wo.wo_no,
        "title": f"生产工单 {wo.wo_no}",
        "status": wo.status, "status_display": wo.get_status_display(),
        "progress_pct": wo.progress_pct,
        "summary": {
            "产品": wo.product.name if wo.product_id else "",
            "车间": workshop_label(ws_of.get(wo.pk)) if ws_of.get(wo.pk) else "未派工/多车间",
            "机台": "、".join(sorted(_visible_machines([wo]).get(wo.pk, set()))),
            "班组": wo.team,
            "工艺路线": wo.route_snapshot.get("code", "") if wo.route_snapshot else (wo.route.code if wo.route_id else ""),
            "计划数量": _n(wo.plan_qty),
            "已完工": _n(wo.finished_qty),
            "良品": _n(wo.good_qty), "报废": _n(wo.scrap_qty),
        },
        "stages": [
            {"key": "sales_order", "title": "来源销售订单",
             "items": _order_items(order_qs)},
            {"key": "work_order", "title": "生产工单",
             "items": _wo_items([wo], ws_of)},
            {"key": "route_step", "title": "派工时工艺" if wo.route_snapshot else "当前工艺（未固定）", "items": steps},
            {"key": "material_issue", "title": "实际领料流水", "items": _mv_items(_work_order_issue_movements(wo))},
            {"key": "material_return", "title": "实际退料流水", "items": _material_return_trace([wo])},
            {"key": "report", "title": "报工记录", "items": _report_items(reports)},
            {"key": "batch_qc", "title": "批次检验与处置", "items": _batch_qc_items([wo])},
            {"key": "batch_qc_event", "title": "批次检验处置记录", "items": _batch_qc_event_items([wo])},
            {"key": "batch_source", "title": "工序批次来源", "items": _batch_source_items([wo])},
            {"key": "qc", "title": "质检记录", "items": _qc_items(qcs)},
            {"key": "step_output", "title": "工序产出单据", "items": _work_order_output_orders(wo)},
            {"key": "stock_in", "title": "完工入库", "items": _mv_items(stock_in)},
            {"key": "ship", "title": "关联销售订单发货（订单合计）", "items": _mv_items(ship)},
        ],
    }


def _trace_product(code):
    p = (scoped(Product).prefetch_related("bom_lines")
         .filter(code=code).first())
    if p is None:
        return None

    bom = [{"id": b.pk, "material_code": b.material_code,
            "material_name": b.material_name, "quantity": _n(b.quantity),
            "loss_rate": _n(b.loss_rate), "unit": b.unit, "level": b.level,
            "net_quantity": _n(b.net_quantity())}
           for b in p.bom_lines.all()]

    # 追溯面板的库存：可见性按仓库级（与库存列表同一口径，
    # 否则"库存页看得到、追溯页看不到"又是两套）
    inv = scoped(Inventory, "location__warehouse__workshop",
                 shared=True).filter(material_code=p.code) \
        .select_related("location", "location__warehouse").order_by("batch_no")
    unit_labels = _unit_labels()
    inv_rows = [{
        "doc_type": "inventory", "id": i.pk,
        "batch_no": i.batch_no, "quantity": _n(i.quantity), "unit": i.unit,
        "unit_display": unit_labels.get(i.unit, i.unit or ""),
        "location_code": i.location.code if i.location_id else "",
        "warehouse_name": i.location.warehouse.name if i.location_id else "",
        "updated_at": _dt(i.updated_at),
    } for i in inv]

    mvs = scoped(StockMovement, shared=True).filter(material_code=p.code) \
        .select_related("location").order_by("-created_at")[:50]

    orders = (scoped(SalesOrder, "product__workshop")
              .filter(product=p).order_by("-created_at")[:20])

    return {
        "doc_type": "product", "doc_no": p.code,
        # 2026-10-27：改名「物料信息」——这张表里也有原料/包材，不是"产品"
        "title": f"物料信息 {p.code} · {p.name}",
        "status": "", "status_display": label_of("product_category",
                                                  p.category),
        "progress_pct": 0,
        "summary": {
            "产品名称": p.name, "类别": label_of("product_category", p.category),
            "规格": p.spec, "主产车间": p.get_workshop_display(),
            "单位": label_of("uom", p.unit),
            "超交率(%)": _n(getattr(p, "over_delivery_rate", 0)),
            "库存合计": _n(sum(x["quantity"] for x in inv_rows)),
        },
        "stages": [
            {"key": "bom", "title": "BOM 明细", "items": bom},
            {"key": "inventory", "title": "各库位库存", "items": inv_rows},
            {"key": "movement", "title": "近期出入库流水（最近50条）",
             "items": _mv_items(mvs)},
            {"key": "order", "title": "关联销售订单", "items": _order_items(orders)},
        ],
    }


# ==================== 路由 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def trace(request, doc_type, doc_no):
    """GET /api/v1/trace/{doc_type}/{doc_no}/

    返回结构固定为 {doc_type, doc_no, title, status, status_display,
                   progress_pct, summary, stages[]}，
    stages 里每个 stage 是 {key, title, items[]}，items 为空时前端显示"暂无"。
    """
    if doc_type not in DOC_TYPES:
        return Response({
            "detail": f"不支持的单据类型：{doc_type}，"
                      f"可用：{'、'.join(DOC_TYPES)}"}, status=400)

    if doc_type == "sales_order":
        data = _trace_sales_order(doc_no)
    elif doc_type == "work_order":
        data = _trace_work_order(doc_no)
    else:
        data = _trace_product(doc_no)

    if data is None:
        # 查不到有三种原因：不存在 / 不在你的车间范围内。统一回 404，
        # 不区分是哪种 —— 分开提示等于告诉别人"这个单号在别的车间存在"。
        return Response({"detail": f"单据不存在，或不在你的数据范围内：{doc_no}"},
                        status=404)
    return Response(data)
