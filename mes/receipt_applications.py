"""生产入库申请（开发中）：工单与派工单按同一产出额度分配。"""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Case, DecimalField, F, Q, Sum, When
from common.dicts import label_of
from mes.models import (DispatchList, DispatchStatus, ProductionReceiptClaim,
                        ProductionReceiptRequest, ProductionTurnoverLabel, ReportRecord, WorkOrder, WoStatus)
from mes.quality_batches import batch_totals
from mes.services import _last_step_id, counts_for_wo_output
from mes.route_signature import execution_step
from mes.handlers import resolve_receipt_location, resolve_warehouse_location
from wms.models import InboundOrder, StockMovement, TransferOrder, Inventory, WarehouseTask, TaskStatus
from wms.services import create_inbound_order, confirm_inbound_order


class CancelledReceiptError(ValueError):
    pass


def validate_legacy_output(wo):
    refs = [wo.wo_no] + list(wo.dispatches.values_list('dispatch_no', flat=True))
    if not ProductionReceiptRequest.objects.filter(work_order=wo).exists() and (InboundOrder.objects.filter(biz_type='production', source_no__in=refs,
            production_request__isnull=True).exclude(status='cancelled').exists()
        or StockMovement.objects.filter(ref_type__in=['work_order', 'dispatch_step'], ref_no__in=refs, mtype='inbound').exists()):
        raise ValueError('该工单存在历史产出或入库记录，请先核对后申请。')


def receipt_cancellation_blocker(order, label):
    """取消只覆盖未接管、未收货的整张标签申请。"""
    from wms.models import InboundStatus
    if order.status != InboundStatus.CONFIRMED:
        return '申请状态已变化，请先核对。'
    lines = list(order.lines.all())
    if len(lines) != 1 or getattr(getattr(lines[0], 'production_claim', None), 'turnover_label_id', None) != label.pk:
        return '申请明细不一致，请先核对。'
    line = lines[0]
    if line.received_qty or line.putaway_qty:
        return '申请已有收货或上架记录，请先核对。'
    tasks = list(line.tasks.all())
    if not tasks or any(t.source_type != 'production_request' or t.status != TaskStatus.PENDING or t.executor for t in tasks):
        return '搬运任务已分配或状态已变化，请先核对。'
    return ''


@transaction.atomic
def cancel_label_receipt(label, actor, order_no):
    from wms.models import InboundStatus
    WorkOrder.objects.filter(pk=label.work_order_id).update(updated_at=F('updated_at'))
    WorkOrder.objects.select_for_update().get(pk=label.work_order_id)
    claim = (label.receipt_claims.filter(inbound_line__order__order_no=order_no)
             .select_related('inbound_line__order').order_by('-pk').first())
    if not claim:
        raise ValueError('该标签没有可取消的入库申请。')
    order = InboundOrder.objects.select_for_update().get(pk=claim.inbound_line.order_id)
    if order.status == InboundStatus.CANCELLED:
        return order, True
    list(WarehouseTask.objects.select_for_update().filter(inbound_line__order=order))
    blocker = receipt_cancellation_blocker(order, label)
    if blocker:
        raise ValueError(blocker)
    tasks = WarehouseTask.objects.filter(inbound_line__order=order)
    changed = tasks.filter(status=TaskStatus.PENDING, executor='', source_type='production_request').update(
        status=TaskStatus.CANCELLED, remark=('生产申请取消：' + actor)[:256])
    if changed != tasks.count():
        raise ValueError('搬运任务状态已变化，请刷新后核对。')
    order.move_to(InboundStatus.CANCELLED, actor)
    return order, False


def _qty(value):
    try:
        q = Decimal(str(value))
        if not q.is_finite() or q <= 0 or q != q.quantize(Decimal('0.01')):
            raise ValueError
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError('申请数量须大于零，最多两位小数。')
    return q


def _eligible_reports(wo, dispatch=None):
    reports = ReportRecord.objects.filter(work_order=wo, reversed_at__isnull=True, good_qty__gt=0)
    if dispatch:
        return reports.filter(dispatch=dispatch)
    last_step = _last_step_id(wo)
    from django.db.models import Q
    scope = Q(dispatch__isnull=True) | Q(dispatch__step__isnull=True)
    if last_step is not None:
        scope |= Q(dispatch__step_id=last_step)
    return reports.filter(scope)



def _unlabelled_claimed(wo, dispatch_id, batch_id):
    return ProductionReceiptClaim.objects.filter(work_order=wo, dispatch_id=dispatch_id,
        quality_batch_id=batch_id, turnover_label__isnull=True).aggregate(s=Sum(Case(
            When(transfer_line__isnull=False, then=F('transfer_line__plan_qty')),
            When(inbound_line__order__status='cancelled', then=F('inbound_line__received_qty')),
            default=F('inbound_line__plan_qty'), output_field=DecimalField(max_digits=14, decimal_places=3))))['s'] or Decimal(0)


def _pools(wo, dispatch, product):
    # 全检成品的无批次历史报工也须按当前检验结果复核，不能只依赖报工时的门禁。
    terminal = dispatch is None or counts_for_wo_output(_last_step_id(wo), dispatch.step_id, True)
    if wo.inspection_mode == 'full' and terminal:
        from mes.quality_batches import terminal_batches, terminal_unbatched_reports
        unbatched = terminal_unbatched_reports(wo).aggregate(s=Sum('good_qty'))['s'] or Decimal(0)
        if unbatched:
            if terminal_batches(wo).exists():
                raise ValueError('成品质检批次与未关联批次的报工并存，请先核对。')
            checked, _ = wo._full_inspection_totals(wo._qc_passed('full'))
            if unbatched > checked:
                raise ValueError('成品报工合格数量超过当前检验合格数量，请先核对。')
    reports = _eligible_reports(wo, dispatch).select_related('quality_batch', 'dispatch')
    expected = label_of('uom', product.unit)
    grouped = {}
    for report in reports:
        unit = label_of('uom', report.unit or wo.product.unit)
        if unit != expected:
            raise ValueError('报工单位与入库物料单位不一致，请先核对。')
        batch = report.quality_batch
        if batch and (batch.work_order_id != wo.pk or batch.dispatch_id != report.dispatch_id or batch.unit != expected):
            raise ValueError('报工批次归属或单位不一致，请先核对。')
        key = (report.dispatch_id, report.quality_batch_id)
        pool = grouped.setdefault(key, {'dispatch': report.dispatch, 'batch': batch, 'total': Decimal(0)})
        pool['total'] += report.good_qty
    for (dispatch_id, batch_id), pool in grouped.items():
        if pool['batch'] and pool['total'] > batch_totals(pool['batch'])['good']:
            raise ValueError('报工合格数量超过已检验合格数量，请先核对。')
        used = ProductionReceiptClaim.objects.filter(work_order=wo, dispatch_id=dispatch_id,
            quality_batch_id=batch_id).aggregate(s=Sum(Case(
                When(transfer_line__isnull=False, then=F('transfer_line__plan_qty')),
                When(inbound_line__order__status='cancelled', then=F('inbound_line__received_qty')),
                default=F('inbound_line__plan_qty'), output_field=DecimalField(max_digits=14, decimal_places=3))))['s'] or Decimal(0)
        pool['available'] = pool['total'] - used
        if pool['available'] < 0:
            raise ValueError('已有申请数量超过有效报工数量，请先核对。')
    return list(grouped.values())


def _dispatch_output(wo, dispatch):
    """末道派工未配置入库产出时，仍可申请工单成品。"""
    if dispatch.status != DispatchStatus.DONE:
        raise ValueError('派工单尚未完工，不能申请入库。')
    step = execution_step(dispatch)
    terminal = counts_for_wo_output(_last_step_id(wo), dispatch.step_id, True)
    if step and step.output_mode in ('inbound', 'transfer') and step.output_product:
        if terminal and step.output_product_id != wo.product_id:
            raise ValueError('末道工序产出与工单成品不一致，请先核对工艺配置。')
        return step.output_product, resolve_warehouse_location(step.output_warehouse)
    if terminal and (step is None or step.output_mode == 'none'):
        return wo.product, resolve_receipt_location('')
    raise ValueError('该工序未配置入库产出物，请先核对工艺。')


def validate_claim_before_arrival(claim, material_code):
    """在库存事务内复核当前报工、检验与全部已占额度。"""
    WorkOrder.objects.filter(pk=claim.work_order_id).update(updated_at=F('updated_at'))
    wo = WorkOrder.objects.select_for_update().select_related('product', 'route').get(pk=claim.work_order_id)
    dispatch = (DispatchList.objects.select_for_update().get(pk=claim.dispatch_id)
                if claim.dispatch_id else None)
    product = _dispatch_output(wo, dispatch)[0] if dispatch else wo.product
    if product.code != material_code:
        raise ValueError('申请物料与当前产出不一致，请先核对。')
    pools = _pools(wo, dispatch, product)
    if not any((p['dispatch'].pk if p['dispatch'] else None) == claim.dispatch_id
               and (p['batch'].pk if p['batch'] else None) == claim.quality_batch_id for p in pools):
        raise ValueError('申请对应的有效合格报工不存在，请先核对后再确认到达。')


@transaction.atomic
def create_receipt_application(wo_id, *, dispatch_id=None, turnover_label_id=None, quantity, request_key, actor='', source_station=''):
    """创建申请；暂未接入界面，最终产出在两个入口共享同一派工及批次额度。"""
    qty = _qty(quantity)
    key = str(request_key or '').strip()
    source_station = str(source_station or '').strip()
    if len(source_station) > 128:
        raise ValueError('取货点名称过长。')
    if not key or len(key) > 64:
        raise ValueError('缺少有效的请求标识。')
    # SQLite 不支持 SELECT FOR UPDATE；事务内先写再读，避免两个读事务同时升级导致双方失败。
    WorkOrder.objects.filter(pk=wo_id).update(updated_at=F('updated_at'))
    wo = WorkOrder.objects.select_for_update().select_related('product', 'route').get(pk=wo_id)
    existing = ProductionReceiptRequest.objects.filter(request_key=key).select_related('inbound_order').first()
    if existing:
        expected_source = (DispatchList.objects.filter(pk=dispatch_id, work_order=wo).values_list('dispatch_no', flat=True).first() if dispatch_id else wo.wo_no)
        order = existing.inbound_order or existing.transfer_order
        original_qty = order.lines.aggregate(s=Sum('plan_qty'))['s'] or Decimal(0)
        existing_labels = set(order.lines.values_list('production_claim__turnover_label_id', flat=True))
        if existing.work_order_id != wo.pk or order.source_no != expected_source or original_qty != qty or existing_labels != {turnover_label_id} or existing.source_station != source_station:
            raise ValueError('请求标识已用于不同的申请，请刷新后重试。')
        if existing.inbound_order_id and order.status == 'cancelled':
            raise CancelledReceiptError('原入库申请已取消，请重新申请。')
        return order
    dispatch = None
    if dispatch_id:
        dispatch = DispatchList.objects.select_for_update().get(pk=dispatch_id, work_order=wo)
        product, location = _dispatch_output(wo, dispatch)
    else:
        if wo.status != WoStatus.DONE:
            raise ValueError('工单尚未完工，不能申请入库。')
        product = wo.product
        location = resolve_receipt_location('')
    if location is None:
        raise ValueError('未找到目标仓库库位，请先核对仓库配置。')
    # 旧产出来源无法精确关联批次时，不推测余额。
    validate_legacy_output(wo)
    pools = _pools(wo, dispatch, product)
    label = None
    if turnover_label_id is not None:
        label = ProductionTurnoverLabel.objects.select_for_update().get(pk=turnover_label_id, work_order=wo)
        if label.dispatch_id != dispatch_id or label.material_code != product.code or qty != label.quantity:
            raise ValueError('申请来源或数量与周转标签不一致。')
        if label.receipt_claims.filter(transfer_line__isnull=False, transfer_line__order__status='cancelled').exists():
            raise ValueError('该标签曾用于已取消的转库申请，已搬运及未完成数量需先人工核对，暂不能重新申请。')
        if label.receipt_claims.filter(
                Q(transfer_line__isnull=False) | (~Q(inbound_line__order__status='cancelled') & Q(inbound_line__isnull=False)) | Q(inbound_line__received_qty__gt=0)).exists():
            raise ValueError('该标签已有有效入库申请。')
        pools = [p for p in pools if (p['dispatch'].pk if p['dispatch'] else None) == label.dispatch_id
                 and (p['batch'].pk if p['batch'] else None) == label.quality_batch_id]
    elif ProductionTurnoverLabel.objects.filter(work_order=wo).exists():
        raise ValueError('该工单已制周转标签，请选择标签申请入库。')
    if sum((p['available'] for p in pools), Decimal(0)) < qty:
        raise ValueError('申请数量超过可申请的合格数量。')
    selected, left = [], qty
    for pool in pools:
        amount = min(pool['available'], left)
        if amount > 0:
            selected.append((pool, amount))
            left -= amount
        if left == 0:
            break
    if dispatch and execution_step(dispatch) and execution_step(dispatch).output_mode == 'transfer':
        from mes.handlers import _upstream_line_side
        from wms.services import create_transfer_order, confirm_transfer_order, create_move_tasks
        if len(selected) != 1:
            raise ValueError('转库请按单个批次和周转标签分别申请。')
        pool, amount = selected[0]
        step = execution_step(dispatch)
        upstream = _upstream_line_side(step, wo.route_snapshot)
        if upstream is None:
            raise ValueError('未找到有效的转库来源仓库，请核对工艺配置。')
        if location.status == 'locked':
            raise ValueError(f'目标库位 {location.code} 已锁定，请解锁后再申请转库。')
        batch = pool['batch'].batch_no if pool['batch'] else wo.wo_no
        invs = Inventory.objects.select_for_update().filter(
            location__warehouse=upstream, material_code=product.code, batch_no=batch, quantity__gt=0)
        # SQLite 通过写入锁定候选库存；一个标签对应一个来源库位。
        invs.update(quantity=F('quantity'))
        candidates = {}
        for item in invs.select_related('location__warehouse').order_by('location__code', 'location_id', 'pk'):
            entry = candidates.setdefault(item.location_id, {'location': item.location, 'items': []})
            entry['items'].append(item)
        source, problem = None, None
        for entry in candidates.values():
            candidate, items = entry['location'], entry['items']
            if candidate.pk == location.pk:
                continue
            if candidate.status == 'locked':
                problem = problem or f'来源库位 {candidate.code} 已锁定，请解锁后再申请转库。'
                continue
            if any(label_of('uom', item.unit) != label_of('uom', product.unit) for item in items):
                problem = problem or '来源库存单位不一致，请先核对。'
                continue
            reservations = WarehouseTask.objects.filter(
                task_type__in=['pick', 'move', 'replenish'], from_location=candidate,
                material_code=product.code, status__in=[TaskStatus.PENDING, TaskStatus.ASSIGNED, TaskStatus.RUNNING]
            ).filter(Q(batch_no=batch) | Q(batch_no=''))
            if any(label_of('uom', task.unit) != label_of('uom', product.unit) for task in reservations):
                problem = problem or '来源库存的占用任务单位不一致，请先核对。'
                continue
            current = sum((item.quantity for item in items), Decimal(0))
            pending = sum((task.quantity for task in reservations), Decimal(0))
            if current - pending >= amount:
                source = candidate
                break
        if source is None:
            raise ValueError(problem or '来源批次库存不足或已被待搬运任务占用，请先核对；单张标签需从同一库位搬运。')
        order = create_transfer_order(source.warehouse, location.warehouse, [{
            'material_code': product.code, 'material_name': product.name,
            'unit': label_of('uom', product.unit), 'plan_qty': amount,
            'batch_no': batch, 'from_location': source, 'to_location': location}],
            source_no=dispatch.dispatch_no, remark='生产转库申请，待人工搬运', actor=actor)
        ProductionReceiptRequest.objects.create(request_key=key, work_order=wo, transfer_order=order, source_station=source_station)
        ProductionReceiptClaim.objects.create(work_order=wo, dispatch=pool['dispatch'], quality_batch=pool['batch'],
                                              transfer_line=order.lines.get(), turnover_label=label)
        confirm_transfer_order(order, actor=actor)
        create_move_tasks(order, actor=actor)
        return order
    order = create_inbound_order(location.warehouse, [
        {'material_code': product.code, 'material_name': product.name,
         'unit': label_of('uom', product.unit), 'plan_qty': amount,
         'batch_no': pool['batch'].batch_no if pool['batch'] else wo.wo_no,
         'target_location': location} for pool, amount in selected],
        biz_type='production', source_no=dispatch.dispatch_no if dispatch else wo.wo_no,
        remark='生产入库申请，待仓管收货', actor=actor)
    ProductionReceiptRequest.objects.create(request_key=key, work_order=wo, inbound_order=order, source_station=source_station)
    for line, (pool, _) in zip(order.lines.order_by('id'), selected):
        ProductionReceiptClaim.objects.create(work_order=wo, dispatch=pool['dispatch'],
                                               quality_batch=pool['batch'], inbound_line=line, turnover_label=label)
    confirm_inbound_order(order, actor=actor)
    # 申请时创建待分配搬运任务；目的库位由 WMS 分配，不能假装已收货。
    from common.models import next_no
    from wms.models import TaskType
    for line in order.lines.order_by('id'):
        WarehouseTask.objects.create(task_no=next_no('WT'), task_type=TaskType.PUTAWAY,
            source_type='production_request', source_no=order.order_no, inbound_line=line,
            material_code=line.material_code, quantity=line.plan_qty, unit=line.unit,
            batch_no=line.batch_no, remark='生产入库搬运待分配')
    return order


@transaction.atomic
def create_turnover_label(wo_id, *, dispatch_id=None, batch_id=None, quantity, actor="", request_key=None):
    """为单一派工、单一批次创建可打印的实体标签。"""
    from common.models import next_no
    qty = _qty(quantity)
    WorkOrder.objects.filter(pk=wo_id).update(updated_at=F("updated_at"))
    wo = WorkOrder.objects.select_for_update().select_related("product", "route").get(pk=wo_id)
    key = str(request_key or '').strip() or None
    if key and len(key) > 64:
        raise ValueError('制签请求标识无效。')
    if key:
        existing = ProductionTurnoverLabel.objects.filter(request_key=key).first()
        if existing:
            if (existing.work_order_id, existing.dispatch_id, existing.quality_batch_id, existing.quantity) != (wo.pk, dispatch_id, batch_id, qty):
                raise ValueError('制签请求标识已用于不同内容，请刷新后重试。')
            return existing
    dispatch = None
    product = wo.product
    if dispatch_id is not None:
        dispatch = DispatchList.objects.select_for_update().get(pk=dispatch_id, work_order=wo)
        product, _ = _dispatch_output(wo, dispatch)
    elif wo.status != WoStatus.DONE:
        raise ValueError("工单尚未完工。")
    validate_legacy_output(wo)
    pools = _pools(wo, dispatch, product)
    candidates = [p for p in pools if (p['dispatch'].pk if p['dispatch'] else None) == dispatch_id
                  and (p['batch'].pk if p['batch'] else None) == batch_id]
    if len(candidates) != 1:
        raise ValueError("请确认标签对应的派工与质检批次。")
    pool = candidates[0]
    labelled = ProductionTurnoverLabel.objects.filter(work_order=wo, dispatch_id=dispatch_id,
        quality_batch_id=batch_id).aggregate(s=Sum('quantity'))['s'] or Decimal(0)
    unlabelled = _unlabelled_claimed(wo, dispatch_id, batch_id)
    if qty > pool['total'] - labelled - unlabelled:
        raise ValueError("标签数量超过尚未制签的合格产出数量。")
    return ProductionTurnoverLabel.objects.create(label_no=next_no('TLB'), work_order=wo,
        dispatch=dispatch, quality_batch=pool['batch'], request_key=key, created_by=actor[:64], material_code=product.code,
        material_name=product.name, unit=label_of('uom', product.unit), quantity=qty)
