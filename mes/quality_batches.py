"""批次检验账本：只记录检验和处置事实，不直接修改库存或放行。"""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Sum
from django.db.models import Q

from mes.models import DispatchList, QualityBatch, QualityBatchEvent, QualityBatchSource, WorkOrder


def terminal_batches(work_order):
    """Only inspections of output-producing dispatches count toward finished goods."""
    from mes.services import _last_step_id
    terminal = _last_step_id(work_order)
    scope = Q(dispatch__step__isnull=True)
    if terminal is not None:
        scope |= Q(dispatch__step_id=terminal)
    return QualityBatch.objects.filter(work_order=work_order).filter(scope)


def terminal_unbatched_reports(work_order):
    from mes.services import _last_step_id
    terminal = _last_step_id(work_order)
    scope = Q(dispatch__isnull=True) | Q(dispatch__step__isnull=True)
    if terminal is not None:
        scope |= Q(dispatch__step_id=terminal)
    return work_order.reports.filter(scope, reversed_at__isnull=True, quality_batch__isnull=True)


def _quantity(value, label, *, allow_zero=False):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0 or (not allow_zero and number == 0):
            raise ValueError
        if number > Decimal("9999999999.99") or number != number.quantize(Decimal("0.01")):
            raise ValueError
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{label}必须是有效数量，最多两位小数")
    return number


def create_batch(work_order, dispatch, batch_no, quantity, unit):
    number = str(batch_no or "").strip()
    unit = str(unit or "").strip()
    if not number or len(number) > 64 or not unit or len(unit) > 16:
        raise ValueError("请填写批次号和单位")
    quantity = _quantity(quantity, "批次数量")
    with transaction.atomic():
        wo = WorkOrder.objects.select_for_update().get(pk=work_order.pk)
        dispatch = DispatchList.objects.select_for_update().get(pk=dispatch.pk)
        if dispatch.work_order_id != wo.pk:
            raise ValueError("派工单不属于当前工单")
        if QualityBatch.objects.filter(dispatch=dispatch, batch_no=number).exists():
            raise ValueError("该派工单的批次号已存在")
        if dispatch.reports.filter(reversed_at__isnull=True, quality_batch__isnull=True).exists():
            raise ValueError("该派工单已有未关联批次的报工，不能直接新增批次，请先核对历史报工。")
        from mes.services import _last_step_id, counts_for_wo_output
        terminal = _last_step_id(wo)
        if counts_for_wo_output(terminal, dispatch.step_id, True):
            from common.dicts import label_of
            expected_unit = label_of("uom", wo.product.unit)
            if unit != expected_unit:
                raise ValueError(f"成品批次单位须与产品单位一致（{expected_unit}）。")
            if terminal_unbatched_reports(wo).exists():
                raise ValueError("该工单已有未关联批次的成品报工，请先核对历史报工。")
        allocated = QualityBatch.objects.filter(dispatch=dispatch).aggregate(s=Sum("quantity"))["s"] or Decimal(0)
        if allocated + quantity > dispatch.plan_qty:
            raise ValueError("批次数量合计不能超过派工计划量")
        return QualityBatch.objects.create(work_order=wo, dispatch=dispatch,
                                           batch_no=number, quantity=quantity, unit=unit)


def record_event(batch, *, kind, quantity, good_qty=0, parent=None, actor="", remark="", request_key):
    quantity = _quantity(quantity, "处理数量")
    good_qty = _quantity(good_qty, "合格数量", allow_zero=True)
    key = str(request_key or "").strip()
    remark = str(remark or "").strip()
    if len(remark) > 256:
        raise ValueError("处理说明不能超过 256 字")
    if not key or len(key) > 64:
        raise ValueError("缺少有效的请求标识")
    if kind not in (QualityBatchEvent.INSPECT, QualityBatchEvent.REWORK, QualityBatchEvent.REINSPECT, QualityBatchEvent.SCRAP):
        raise ValueError("处理类型不正确")
    if good_qty > quantity:
        raise ValueError("合格数量不能大于处理数量")
    if kind == QualityBatchEvent.REWORK and good_qty:
        raise ValueError("返工完成时不能填写合格数量，请在复检时登记合格数量")
    if kind == QualityBatchEvent.SCRAP and good_qty:
        raise ValueError("报废不能包含合格品")
    parent_id = parent.pk if parent is not None else None
    with transaction.atomic():
        batch = QualityBatch.objects.select_for_update().get(pk=batch.pk)
        previous = batch.events.filter(request_key=key).first()
        if previous:
            if (previous.kind, previous.quantity, previous.good_qty, previous.parent_id, previous.remark) != (kind, quantity, good_qty, parent_id, remark):
                raise ValueError("请求标识已用于其他处理，请刷新后重试")
            return previous, False
        if kind == QualityBatchEvent.INSPECT:
            if parent_id is not None:
                raise ValueError("首次检验不能选择来源记录")
            inspected = batch.events.filter(kind=QualityBatchEvent.INSPECT).aggregate(s=Sum("quantity"))["s"] or Decimal(0)
            if inspected + quantity > batch.quantity:
                raise ValueError("首次检验数量超过批次尚未检验的数量")
        else:
            parent_kinds = ([QualityBatchEvent.REWORK] if kind == QualityBatchEvent.REINSPECT else
                            [QualityBatchEvent.INSPECT, QualityBatchEvent.REINSPECT] if kind == QualityBatchEvent.REWORK else
                            [QualityBatchEvent.INSPECT, QualityBatchEvent.REINSPECT, QualityBatchEvent.REWORK])
            original = batch.events.filter(pk=parent_id, kind__in=parent_kinds).first()
            if original is None:
                raise ValueError("请选择本批次有效的来源记录；复检需先登记返工完成。")
            disposed = original.dispositions.aggregate(s=Sum("quantity"))["s"] or Decimal(0)
            if disposed + quantity > original.quantity - original.good_qty:
                raise ValueError("处置数量超过该检验记录未处理的不良数量")
        event = QualityBatchEvent.objects.create(batch=batch, kind=kind, parent_id=parent_id,
                     quantity=quantity, good_qty=good_qty, actor=str(actor or "")[:128], remark=remark, request_key=key)
        return event, True


def batch_totals(batch):
    events = list(batch.events.all())
    initial = sum((e.quantity for e in events if e.kind == QualityBatchEvent.INSPECT), Decimal(0))
    good = sum((e.good_qty for e in events if e.kind != QualityBatchEvent.SCRAP), Decimal(0))
    scrapped = sum((e.quantity for e in events if e.kind == QualityBatchEvent.SCRAP), Decimal(0))
    return {"quantity": batch.quantity, "uninspected": batch.quantity - initial,
            "good": good, "scrapped": scrapped,
            "pending_defect": batch.quantity - (batch.quantity - initial) - good - scrapped}


def report_batch_balance(batch, qty, good, scrap):
    """Shared by the read-only preview and the transactional submission."""
    totals = batch_totals(batch)
    used = batch.reports.filter(reversed_at__isnull=True).aggregate(g=Sum("good_qty"), s=Sum("scrap_qty"))
    remaining_good = totals["good"] - (used["g"] or 0)
    remaining_scrap = totals["scrapped"] - (used["s"] or 0)
    message = None
    if good + scrap != qty:
        message = "按质检批次报工时，良品和报废数量之和必须等于报工数量。"
    elif good > remaining_good:
        message = "本批次可报工合格数量不足，请先完成检验或返工复检。"
    elif scrap > remaining_scrap:
        message = "本批次已登记报废数量不足，请先登记报废处置。"
    return {"message": message, "batch_remaining_good": remaining_good,
            "batch_remaining_scrap": remaining_scrap, "batch_unit": batch.unit}


def is_upstream_batch(wo, source, target):
    if source.work_order_id != wo.pk or target.work_order_id != wo.pk:
        return False
    if not source.dispatch.step_id or not target.dispatch.step_id:
        return False
    if wo.route_snapshot:
        sequence = {item.get("id"): item.get("seq") for item in wo.route_snapshot.get("steps", [])}
        source_seq, target_seq = sequence.get(source.dispatch.step_id), sequence.get(target.dispatch.step_id)
    else:
        first, last = source.dispatch.step, target.dispatch.step
        if not wo.route_id or first.route_id != wo.route_id or last.route_id != wo.route_id:
            return False
        source_seq, target_seq = first.seq, last.seq
    return source_seq is not None and target_seq is not None and source_seq < target_seq


def link_batch_source(target, source, quantity, actor=""):
    """记录实际投料，投入量以来源批次的单位计，不推算目标产量。"""
    quantity = _quantity(quantity, "来源投入数量")
    with transaction.atomic():
        wo = WorkOrder.objects.select_for_update().get(pk=target.work_order_id)
        batches = {b.pk: b for b in QualityBatch.objects.select_for_update()
                   .filter(pk__in=[target.pk, source.pk]).select_related("dispatch__step")}
        target, source = batches.get(target.pk), batches.get(source.pk)
        if not target or not source or source.work_order_id != wo.pk or target.work_order_id != wo.pk:
            raise ValueError("来源和目标批次必须属于同一工单。")
        if not is_upstream_batch(wo, source, target):
            raise ValueError("来源批次必须来自工单路线中的上道工序。")
        reported = source.reports.filter(reversed_at__isnull=True).aggregate(s=Sum("good_qty"))["s"] or Decimal(0)
        allocated = source.downstream_links.filter(revoked_at__isnull=True).aggregate(s=Sum("quantity"))["s"] or Decimal(0)
        if allocated + quantity > reported:
            raise ValueError("来源投入数量超过上道批次已报工的剩余合格数量。")
        if QualityBatchSource.objects.filter(source=source, target=target, revoked_at__isnull=True).exists():
            raise ValueError("该来源批次已关联，请勿重复登记。")
        return QualityBatchSource.objects.create(source=source, target=target, quantity=quantity, actor=str(actor or "")[:128])


def revoke_batch_source(link, actor, reason):
    from django.utils import timezone
    reason = str(reason or "").strip()
    if not reason or len(reason) > 256:
        raise ValueError("请填写撤销原因，最多 256 字。")
    with transaction.atomic():
        WorkOrder.objects.select_for_update().get(pk=link.target.work_order_id)
        link = QualityBatchSource.objects.select_for_update().select_related("target").get(pk=link.pk)
        if link.revoked_at:
            return link, False
        if link.target.reports.filter(reversed_at__isnull=True).exists():
            raise ValueError("目标批次已有有效报工，不能直接撤销来源，请先核对报工。")
        link.revoked_at = timezone.now()
        link.revoked_by = str(actor or "")[:128]
        link.revoke_reason = reason
        link.save(update_fields=["revoked_at", "revoked_by", "revoke_reason", "updated_at"])
        return link, True
