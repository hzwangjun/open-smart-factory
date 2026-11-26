"""Versioned BOM explosion and FIFO, date-aware netting of production materials.

This is a purchasing plan, not a warehouse reservation. Every confirmation
recalculates against current stock; WMS remains the only inventory writer.
"""
from collections import defaultdict
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from common.models import NoSequence, current_user, next_no
from mdm.models import Bom, BomHeader, BomStatus, Product
from mes.models import WorkOrder, DispatchList
from wms.models import Inventory, StockMovement, WarehouseTask, OPEN_TASK_STATUSES
from .material_models import MaterialPlan, MaterialPlanLine
from .purchase_models import PurchaseDemand, PurchaseLine

ZERO = Decimal(0)
STEP = Decimal('.001')
UNITS = {
    '个': (1, 'piece'), 'piece': (1, 'piece'), '万个': (10000, 'piece'), 'wan_piece': (10000, 'piece'),
    '千个': (1000, 'piece'), '米': (1, 'meter'), 'm': (1, 'meter'), 'meter': (1, 'meter'),
    '万米': (10000, 'meter'), 'wan_meter': (10000, 'meter'),
    'kg': (1, 'kg'), '公斤': (1, 'kg'), '千克': (1, 'kg'), 'g': (Decimal('.001'), 'kg'),
    '克': (Decimal('.001'), 'kg'), '吨': (1000, 'kg'), 'ton': (1000, 'kg'), 't': (1000, 'kg'),
    '卷': (1, 'roll'), 'roll': (1, 'roll'), '台': (1, 'machine'),
}


def convert(qty, source, target):
    if not source or not target or source == 'unknown' or target == 'unknown':
        raise ValueError('物料单位未设置，请先完善单位')
    a, x = UNITS.get(source, (1, source))
    b, y = UNITS.get(target, (1, target))
    if x != y:
        raise ValueError(f'单位「{source}」无法换算为「{target}」，请核对BOM和库存单位')
    return Decimal(qty) * Decimal(a) / Decimal(b)


def planning_lock():
    """One real write serializes planners on both SQLite and PostgreSQL."""
    row, _ = NoSequence.objects.get_or_create(prefix='MRP', day='00000000', defaults={'seq': 0})
    NoSequence.objects.filter(pk=row.pk).update(seq=F('seq') + 1)


def due(wo):
    value = wo.plan_start
    if isinstance(value, str):
        from django.utils.dateparse import parse_datetime
        value = parse_datetime(value)
    date = timezone.localdate(value) if value and timezone.is_aware(value) else (value.date() if value else timezone.localdate())
    return max(date, timezone.localdate())


def snapshot(wo):
    headers = []
    budget = [0]
    illustrative = [False]
    plan_snapshot = getattr(wo, 'production_plan_snapshot', None) or {}
    frozen_boms = {item['product_id']: item for item in plan_snapshot.get('boms', [])}
    if getattr(wo, 'production_plan_id', None) and not frozen_boms:
        raise ValueError('工单缺少生产方案的完整 BOM 记录，请联系管理员核查')
    def product_tree(product, chain=(), work_order=None):
        if product.pk in chain or len(chain) >= 32:
            raise ValueError(f'{product.code} 的BOM存在循环引用或层级过深，请修正')
        if frozen_boms:
            from mdm.bom_workbench import snapshot as bom_snapshot
            selected = frozen_boms.get(product.pk)
            if not selected:
                raise ValueError('工单缺少子件 BOM 版本，请联系管理员核查')
            header = BomHeader.objects.filter(pk=selected['bom_id'], product=product,
                                              status=BomStatus.AUDITED).first()
            if not header or bom_snapshot(header)[1] != selected['fingerprint']:
                raise ValueError('工单固定的 BOM 已变化，请联系管理员核查')
        elif work_order and getattr(work_order, 'bom_header_id', None):
            from mdm.bom_lifecycle import production_header
            header = production_header(product, work_order)
        else:
            configured = BomHeader.objects.filter(product=product, is_default=True).first()
            if configured and configured.status != BomStatus.AUDITED:
                raise ValueError(f'{product.code} 的默认BOM尚未审核，请先审核')
            hs = BomHeader.objects.filter(product=product, status=BomStatus.AUDITED)
            header = hs.filter(is_default=True).first()
            if header is None:
                choices = list(hs[:2])
                if len(choices) != 1:
                    raise ValueError(f'{product.code} 没有唯一的已审核BOM，请审核并设为默认')
                header = choices[0]
        headers.append({'id': header.pk, 'code': header.code, 'version': header.version})
        rows = list(header.lines.select_related('material'))
        illustrative[0] = illustrative[0] or any(r.is_illustrative for r in rows)
        row_ids = {r.pk for r in rows}
        children = defaultdict(list)
        roots = []
        for row in rows:
            if row.product_id != product.pk or (row.parent_id and row.parent_id not in row_ids):
                raise ValueError(f'{header.code} 有跨产品或跨版本的行，请修正')
            (roots if row.parent_id is None else children[row.parent_id]).append(row)
        if len(roots) != 1 or roots[0].material_id or roots[0].material_code or roots[0].quantity <= 0:
            raise ValueError(f'{header.code} 需要一个有效的产品基准根节点')
        root = roots[0]
        visited = set()
        def row_tree(row, ancestors=()):
            budget[0] += 1
            if budget[0] > 5000 or row.pk in ancestors or len(ancestors) > 32:
                raise ValueError('BOM结构异常或过大，请拆分并核对')
            visited.add(row.pk)
            if row.quantity <= 0 or row.loss_rate < 0:
                raise ValueError(f'{header.code} 有非正用量或负损耗，请修正')
            nested = children.get(row.pk, [])
            node = {'quantity': str(row.net_quantity()), 'unit': row.unit}
            if row.material_id:
                if nested:
                    raise ValueError(f'{header.code} 的子件同时挂了明细与独立BOM，请只保留一处')
                subtree = product_tree(row.material, chain + (product.pk,))
                node.update(code=row.material.code, name=row.material.name, tree=subtree)
                convert(1, row.unit, subtree['unit'])
            elif nested:
                if row.material_code:
                    raise ValueError(f'{header.code} 的采购物料下还有子件，请修正结构')
                node['children'] = [row_tree(c, ancestors + (row.pk,)) for c in nested]
            else:
                if not row.material_code:
                    raise ValueError(f'{header.code} 有未填写物料编码的行')
                material = Product.objects.filter(code=row.material_code).first()
                # Raw materials keep the string identity used by WMS.
                if material and material.product_type in ('semi', 'finished'):
                    raise ValueError(f'{row.material_code} 是可生产子件，请在BOM中关联子件而非填写采购料编码')
                unit = material.unit if material else row.unit
                node.update(code=row.material_code, name=row.material_name or (material.name if material else row.material_code), raw=True, output_unit=unit)
                convert(1, row.unit, unit)
            return node
        tree = {'code': product.code, 'name': product.name, 'unit': root.unit, 'workshop': product.workshop,
                'base': str(root.quantity), 'children': [row_tree(c) for c in children.get(root.pk, [])]}
        if not tree['children'] or len(visited) != len(rows) - 1:
            raise ValueError(f'{header.code} 没有完整有效的物料明细')
        convert(1, product.unit, root.unit)
        return tree
    tree = product_tree(wo.product, work_order=wo)
    if hasattr(wo, 'bom_header_id'):
        from mdm.bom_lifecycle import production_header
        frozen = production_header(wo.product, wo)
        if frozen.pk != headers[0]['id']:
            raise ValueError('BOM默认版本已变化，请重新核算')
    return {'tree': tree, 'headers': headers, 'product_unit': wo.product.unit, 'illustrative': illustrative[0]}


def ensure_plan(wo):
    plan, _ = MaterialPlan.objects.get_or_create(work_order=wo, defaults={
        'workshop': wo.product.workshop, 'needed_on': due(wo), 'quantity': wo.plan_qty,
        'created_by': current_user.get(),
    })
    if not plan.bom:
        try:
            plan.bom = snapshot(wo)
            plan.messages = []
            plan.calculation_errors = []
            plan.status = 'confirmed' if plan.confirmed_at else 'pending'
        except ValueError as e:
            plan.messages = [str(e)]
            plan.calculation_errors = [str(e)]
            plan.status = 'confirmed' if plan.confirmed_at else 'blocked'
        plan.save()
    return plan


class Supply:
    def __init__(self):
        self.items = defaultdict(list)
        self.bad_units = defaultdict(set)
        self.external = False
        for inv in Inventory.objects.filter(quantity__gt=0, location__warehouse__stock_owner='local').exclude(location__warehouse__wtype__in=['finished', 'scrap']).exclude(location__status='locked').select_related('location__warehouse'):
            self.add(inv.material_code, inv.unit, inv.quantity, 'stock', inv.location.warehouse.workshop,
                     location_id=inv.location_id, batch_no=inv.batch_no)
        # Warehouse outbound/move tasks still own stock until execution.
        tasks = (WarehouseTask.objects.filter(status__in=OPEN_TASK_STATUSES,
                  from_location__isnull=False, from_location__warehouse__stock_owner='local')
                  .exclude(from_location__status='locked')
                  .exclude(from_location__warehouse__wtype__in=['finished', 'scrap'])
                  .select_related('from_location__warehouse'))
        # 指定批次的任务选择范围更窄，先分配才能避免被不限批次的任务占走。
        for t in sorted(tasks, key=lambda t: (not bool(t.batch_no), t.pk)):
            self.take(t.material_code, t.unit, t.quantity, t.from_location.warehouse.workshop,
                      timezone.localdate(), categories=('stock',), location_id=t.from_location_id,
                      batch_no=t.batch_no or None)
        for demand in PurchaseDemand.objects.exclude(status='cancelled').select_related('purchase_line__order__warehouse', 'purchase_line__inbound_line'):
            try:
                line = demand.purchase_line
            except PurchaseLine.DoesNotExist:
                line = None
            if line and line.order.status == 'cancelled':
                continue
            qty = demand.quantity
            # A plan's workshop is its visibility owner, not the consuming
            # child component's workshop. Until a warehouse is assigned the
            # requisition is site-level planned supply.
            category, workshop, available = 'requested', ('' if demand.material_plan_id else demand.workshop), demand.needed_on
            if line:
                workshop, available = line.order.warehouse.workshop, line.order.delivery_date
                if line.order.warehouse.stock_owner != 'local' or line.order.warehouse.wtype in ('finished', 'scrap'):
                    continue
                if line.order.status == 'issued':
                    category = 'incoming'
                    qty -= line.inbound_line.putaway_qty if line.inbound_line else ZERO
            if qty > 0:
                self.add(demand.material_code, demand.unit, qty, category, workshop, available)
        from wms.models import Warehouse
        self.external = Warehouse.objects.filter(stock_owner='external').exclude(wtype__in=['finished', 'scrap']).exists()

    def add(self, code, unit, quantity, category, workshop='', date=None, location_id=None, batch_no=None, source_no=None):
        self.items[code].append({'unit': unit, 'qty': Decimal(quantity), 'category': category, 'workshop': workshop, 'date': date, 'location_id': location_id, 'batch_no': batch_no, 'source_no': source_no})

    def take(self, code, unit, quantity, workshop, date, categories=('stock', 'incoming', 'requested'), location_id=None, batch_no=None, source_no=None):
        left = Decimal(quantity)
        used = defaultdict(lambda: ZERO)
        workshops = {workshop} if isinstance(workshop, str) else set(workshop)
        for category in categories:
            if left <= ZERO:
                break
            # Preserve shared supplies where the workshop has dedicated stock.
            for item in sorted(self.items[code], key=lambda x: (not bool(x['workshop']), x['date'] or timezone.localdate())):
                if item['qty'] <= 0 or item['category'] != category or (item['workshop'] and item['workshop'] not in workshops) or (item['date'] and item['date'] > date):
                    continue
                if source_no is not None and item.get('source_no') != source_no:
                    continue
                if location_id is not None and item['location_id'] != location_id:
                    continue
                if batch_no is not None and item['batch_no'] != batch_no:
                    continue
                try:
                    available = convert(item['qty'], item['unit'], unit)
                except ValueError:
                    self.bad_units[code].add(item['unit'])
                    continue
                take = min(left, available)
                item['qty'] -= convert(take, unit, item['unit'])
                used[category] += take
                left -= take
                if left <= 0:
                    break
        return used


def issued_supply(wo):
    """Issue notes and backflush can describe the same issue; count once."""
    from mds.models import BizType, MaterialDispatch, MaterialIssueLine, SourceType
    credit = Supply.__new__(Supply)
    credit.items = defaultdict(list)
    credit.bad_units = defaultdict(set)
    credit.ambiguous = set()
    notes = MaterialIssueLine.objects.filter(issue__work_order_no=wo.wo_no, issued_qty__gt=0).select_related('issue')
    issued_pairs = set()
    for line in notes:
        credit.add(line.material_code, line.unit, line.issued_qty, 'stock', source_no=line.issue.dispatch_no)
        issued_pairs.add((line.issue.dispatch_no, line.material_code))
    dispatches = list(DispatchList.objects.filter(work_order=wo).values_list('dispatch_no', flat=True))
    moves = StockMovement.objects.filter(mtype='outbound').filter(Q(ref_type='dispatch_step', ref_no__in=dispatches) | Q(ref_type='work_order', ref_no=wo.wo_no))
    for move in moves:
        if move.ref_type == 'dispatch_step' and (move.ref_no, move.material_code) in issued_pairs:
            credit.ambiguous.add((move.ref_no, move.material_code))
            continue
        credit.add(move.material_code, move.unit, move.quantity, 'stock', source_no=move.ref_no)
    # 只在同一派工、同一物料之间去重，其他物料仍按其实际来源计入。
    backflushed = set(moves.filter(ref_type='dispatch_step').values_list('ref_no', 'material_code'))
    for item in MaterialDispatch.objects.filter(
            source_type=SourceType.DISPATCH, source_no__in=dispatches,
            biz_type=BizType.ISSUE, executed_qty__gt=0):
        if (item.source_no, item.material_code) in issued_pairs | backflushed:
            credit.ambiguous.add((item.source_no, item.material_code))
            continue
        credit.add(item.material_code, item.unit, item.executed_qty, 'stock', source_no=item.source_no)
    work_order_issues = MaterialDispatch.objects.filter(
        source_type=SourceType.WORK_ORDER, source_no=wo.wo_no,
        biz_type=BizType.ISSUE, executed_qty__gt=0)
    work_order_moves = set(moves.filter(ref_type="work_order").values_list("material_code", flat=True))
    for item in work_order_issues:
        if item.material_code in work_order_moves:
            credit.ambiguous.add((wo.wo_no, item.material_code))
            continue
        credit.add(item.material_code, item.unit, item.executed_qty, 'stock', source_no=wo.wo_no)
    credit.return_errors = [f"派工 {item.source_no} 的物料 {item.material_code} 退料正在执行，请确认仓库回执后重新核算"
                            for item in MaterialDispatch.objects.filter(
                                source_type=SourceType.DISPATCH, source_no__in=dispatches,
                                biz_type=BizType.RETURN, status__in=["submitted", "executing"]) ]
    returns = MaterialDispatch.objects.filter(source_type=SourceType.DISPATCH, source_no__in=dispatches,
                                              biz_type=BizType.RETURN, executed_qty__gt=0)
    work_order_returns = MaterialDispatch.objects.filter(source_type=SourceType.WORK_ORDER,
        source_no=wo.wo_no, biz_type=BizType.RETURN)
    for item in work_order_returns.filter(status__in=["submitted", "executing"]):
        credit.return_errors.append(f"工单 {wo.wo_no} 的物料 {item.material_code} 退料正在执行，请确认仓库回执后重新核算")
    returns = list(returns) + list(work_order_returns.filter(executed_qty__gt=0))
    for item in returns:
        deducted = sum(credit.take(item.material_code, item.unit, item.executed_qty, '', timezone.localdate(),
                                   ('stock',), source_no=item.source_no).values(), ZERO)
        if deducted < item.executed_qty:
            credit.return_errors.append(f'派工 {item.source_no} 的物料 {item.material_code} 退料无法与已领量核对，请检查退料和领料记录')
    return credit


def calculate(plan, wo, pool):
    rows = {}
    credit = issued_supply(wo)
    notes = []
    missing_materials = set()
    checked_materials = {}
    if plan.bom.get('illustrative'):
        notes.append('BOM含示意用量或损耗，请核对实际用量后再确认采购')
    def expand(tree, qty, unit):
        ratio = convert(qty, unit, tree['unit']) / Decimal(tree['base'])
        for node in tree['children']:
            visit(node, ratio, tree.get('workshop', plan.workshop))
    def visit(node, ratio, workshop):
        need = Decimal(node['quantity']) * ratio
        if 'children' in node:
            for child in node['children']:
                visit(child, need, workshop)
            return
        code = node['code']
        if node.get('raw'):
            if code not in checked_materials:
                checked_materials[code] = Product.objects.filter(code=code).exists()
            if not checked_materials[code]:
                missing_materials.add(code)
        unit = node.get('output_unit', node['unit'])
        need = convert(need, node['unit'], unit)
        issued = sum(credit.take(code, unit, need, '', plan.needed_on, ('stock',)).values(), ZERO)
        eligible = {workshop, node['tree'].get('workshop', workshop)} if 'tree' in node else {workshop}
        used = pool.take(code, unit, max(ZERO, need - issued), eligible, plan.needed_on)
        left = max(ZERO, need - issued - sum(used.values(), ZERO))
        if 'tree' in node:
            if need > left:
                notes.append(f"子件 {node['name']}：库存或已领料抵扣及已有采购抵扣 {need-left:f} {unit}")
            expand(node['tree'], left, unit)
            return
        key = (code, unit)
        row = rows.setdefault(key, {'material_code': code, 'material_name': node['name'], 'unit': unit,
                                   **{x: ZERO for x in ('gross', 'issued', 'stock', 'incoming', 'requested', 'shortage')}})
        row['gross'] += need
        row['issued'] += issued
        for category in ('stock', 'incoming', 'requested'):
            row[category] += used[category]
        row['shortage'] += left
    expand(plan.bom['tree'], wo.plan_qty, plan.bom['product_unit'])
    errors = [f'物料 {code} 缺少物料档案，请补建后重新核算' for code in sorted(missing_materials)]
    errors += list(credit.return_errors) + [f"派工 {dispatch} 的物料 {code} 存在多种领料记录，请核对实际领用后重新核算"
              for dispatch, code in sorted(credit.ambiguous)]
    for code, unit in rows:
        if pool.bad_units.get(code) or credit.bad_units.get(code):
            errors.append(f'{code} 有无法换算的库存或已领料单位，请更正后重新计算')
    if pool.external:
        errors.append('存在外部WMS管理的原料仓，尚未计入其库存，请同步库存或人工核实后采购')
    for row in rows.values():
        for k in ('gross', 'shortage'):
            row[k] = row[k].quantize(STEP, rounding=ROUND_CEILING)
        for k in ('issued', 'stock', 'incoming', 'requested'):
            row[k] = row[k].quantize(STEP, rounding=ROUND_FLOOR)
        # Round supplies down and buy the exact displayed net balance up.
        row['shortage'] = max(ZERO, row['gross'] - sum((row[k] for k in ('issued','stock','incoming','requested')), ZERO))
        if any(row[k] >= Decimal('100000000000') for k in ('gross', 'shortage')):
            errors.append(f"{row['material_code']} 计算数量超出允许范围，请核对BOM用量")
    return list(rows.values()), notes, errors


@transaction.atomic
def recalculate():
    planning_lock()
    pool = Supply()
    unknown = 0
    for wo in WorkOrder.objects.exclude(status__in=['done', 'cancelled']).select_related('product').order_by('id'):
        plan = ensure_plan(wo)
        messages = []
        if not plan.bom:
            unknown += 1
            continue
        if plan.bom['tree']['code'] != wo.product.code:
            plan.status = 'confirmed' if plan.confirmed_at else 'blocked'
            plan.messages = ['工单产品已变更，与冻结用料不一致，请核对工单与已有采购需求']
            plan.calculation_errors = list(plan.messages)
            plan.revision += 1
            plan.save()
            unknown += 1
            continue
        old_date = plan.needed_on
        plan.needed_on = due(wo)
        if plan.confirmed_at and wo.plan_qty != plan.quantity:
            messages.append('工单数量已调整，已推送的采购需求需人工核对，不能再次自动推送')
        try:
            rows, notes, errors = calculate(plan, wo, pool)
        except (ValueError, ArithmeticError) as e:
            rows, notes, errors = [], [], [str(e)]
        has_own_errors = bool(errors)
        if unknown:
            errors.append(f'前序有 {unknown} 张在制工单的用料无法确认，无法核实共用库存分配，请先处理前序工单的问题')
        if has_own_errors:
            unknown += 1
        messages += errors + notes
        new_status = 'confirmed' if plan.confirmed_at else ('blocked' if errors else 'pending')
        old_rows = list(plan.lines.values('material_code', 'material_name', 'unit', 'gross','issued','stock','incoming','requested','shortage').order_by('material_code', 'unit'))
        rows.sort(key=lambda r: (r['material_code'], r['unit']))
        changed = old_rows != rows or plan.messages != messages or plan.calculation_errors != errors or plan.status != new_status or plan.quantity != wo.plan_qty or old_date != plan.needed_on
        if changed:
            plan.lines.all().delete()
            if not any('超出允许范围' in e for e in errors):
                MaterialPlanLine.objects.bulk_create([MaterialPlanLine(plan=plan, **r) for r in rows])
            plan.messages, plan.calculation_errors, plan.status, plan.quantity = messages, errors, new_status, wo.plan_qty
            plan.revision += 1
        plan.save()
    MaterialPlan.objects.filter(work_order__status__in=['done', 'cancelled']).exclude(status='closed').update(status='closed', revision=F('revision')+1)


@transaction.atomic
def generate_for_work_order(wo):
    planning_lock()
    ensure_plan(wo)
    recalculate()
    plan = MaterialPlan.objects.get(work_order=wo)
    wo.material_plan = plan
    return plan


def plan_row(plan):
    lines = list(plan.lines.all())
    ready = plan.calculation_errors is not None and not plan.calculation_errors and plan.status != 'blocked'
    status = (plan.get_status_display() if plan.status == 'closed' else
              (('已推送 · 待核对' if plan.confirmed_at else '待核对') if not ready else plan.get_status_display()))
    can_confirm = ready and plan.status == 'pending' and any(r.shortage > 0 for r in lines)
    if ready and plan.status == 'pending' and not can_confirm:
        status = '无需新增采购'
    messages = list(plan.messages or [])
    if plan.calculation_errors is None:
        messages.insert(0, '历史结果尚未重新核算。' if plan.status == 'closed' else '历史结果尚未重新核算，请点击重新核算。')
    return {'id': plan.pk, 'work_order': plan.work_order_id, 'wo_no': plan.work_order.wo_no,
            'sales_order': plan.work_order.sales_order_id, 'source_no': plan.work_order.sales_order.order_no,
            'product': plan.work_order.product.name, 'quantity': str(plan.quantity), 'needed_on': plan.needed_on,
            'status': plan.status, 'status_label': status, 'revision': plan.revision,
            'calculated_at': plan.updated_at,
            'can_confirm': can_confirm, 'can_recalculate': plan.status != 'closed', 'calculation_ready': ready,
            'messages': messages, 'bom_versions': (plan.bom or {}).get('headers', []),
            'shortage_count': sum(r.shortage > 0 for r in lines) if ready else None,
            'demands': list(plan.demands.values('id','demand_no','material_code','quantity','unit','status')),
            'lines': [{**{k: str(getattr(l,k)) for k in ('gross','issued','stock','incoming','requested','shortage')},
                       'material_code': l.material_code, 'material_name': l.material_name, 'unit': l.unit} for l in lines]}


@transaction.atomic
def confirm_plan(plan_id, revision, user):
    planning_lock()
    plan = MaterialPlan.objects.get(pk=plan_id)
    if plan.confirmed_at:
        return plan, False
    recalculate()
    plan.refresh_from_db()
    if plan.revision != revision:
        return plan, True
    if plan.status != 'pending' or not plan.lines.filter(shortage__gt=0).exists():
        raise ValueError('当前没有可推送的缺料，请查看计算结果或完善BOM')
    for line in plan.lines.filter(shortage__gt=0):
        PurchaseDemand.objects.create(demand_no=next_no('PR'), material_plan=plan,
            sales_order=plan.work_order.sales_order, workshop=plan.workshop,
            material_code=line.material_code, material_name=line.material_name, unit=line.unit,
            quantity=line.shortage, needed_on=max(plan.needed_on, timezone.localdate()),
            remark=f'工单 {plan.work_order.wo_no} 的BOM净需求，人工确认推送', created_by=user)
    plan.status, plan.confirmed_at, plan.updated_by = 'confirmed', timezone.now(), user
    plan.revision += 1
    plan.save()
    return plan, False
