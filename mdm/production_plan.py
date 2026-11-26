"""Confirmation fingerprints and the future work-order selection guard."""

import hashlib
import json

from .bom_workbench import snapshot
from .bom_lifecycle import production_header
from .models import BomStatus, ProductionPlan
from common.scope import scoped
from mes.route_signature import route_signature


def plan_fingerprints(plan):
    revision, product, bom, route = plan.revision, plan.revision.product, plan.bom, plan.route
    _, bom_hash = snapshot(bom)
    steps = list(route.steps.order_by("seq", "pk"))
    identity = [revision.pk, revision.version, revision.specification, revision.remark,
                product.pk, product.code, product.name, product.spec, product.unit, product.category,
                bom.pk, bom.product_id, bom.code, bom.version,
                route.pk, route.product_id, route.code, route.name, route.version, route.category,
                plan.code, plan.name, plan.remark]
    revision_hash = hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    return revision_hash, bom_hash, route_signature(steps), bool(steps)


def collect_plan_boms(plan, frozen=None):
    """Resolve each manufactured subcomponent to an audited, explicit BOM."""
    selected = {}
    row_budget = [0]

    def walk(product, header, chain):
        if product.pk in chain or len(chain) >= 32:
            raise ValueError("BOM 存在循环或层级过深，请先核对。")
        if product.pk in selected:
            if selected[product.pk][0].pk != header.pk:
                raise ValueError("同一物料引用了不同的 BOM，请先核对。")
            return
        if not scoped(type(product)).filter(pk=product.pk).exists():
            raise ValueError("部分子件不在当前可见范围内，无法确认方案。")
        if header.product_id != product.pk or header.status != BomStatus.AUDITED:
            raise ValueError("BOM 与物料不一致或尚未审核，请先核对。")
        rows, fingerprint = snapshot(header)
        row_budget[0] += len(rows)
        if row_budget[0] > 5000:
            raise ValueError("BOM 结构过大，请拆分并核对。")
        ids = {row.pk for row in rows}
        roots = [row for row in rows if row.parent_id is None]
        if (len(roots) != 1 or len(rows) < 2 or roots[0].material_id or roots[0].material_code):
            raise ValueError("BOM 需要一个基准节点和至少一条用料明细，请先核对。")
        children = {}
        for row in rows:
            if row.product_id != product.pk or (row.parent_id and row.parent_id not in ids):
                raise ValueError("BOM 有跨版本或断链的明细，请先核对。")
            if row.quantity <= 0 or row.loss_rate < 0 or row.loss_rate > 100:
                raise ValueError("BOM 用量或损耗率无效，请先核对。")
            children.setdefault(row.parent_id, []).append(row)
        visited, pending = set(), [roots[0]]
        while pending:
            row = pending.pop()
            if row.pk in visited:
                raise ValueError("BOM 存在循环，请先核对。")
            visited.add(row.pk)
            nested = children.get(row.pk, [])
            if row.parent_id and ((row.material_id or row.material_code) and nested):
                raise ValueError("BOM 子件不能同时包含独立子件和下级明细。")
            if row.parent_id and not nested and not row.material_id and not row.material_code:
                raise ValueError("BOM 明细缺少物料，请先核对。")
            pending.extend(nested)
        if len(visited) != len(rows):
            raise ValueError("BOM 存在断链或循环，请先核对。")
        selected[product.pk] = (header, fingerprint)
        for row in rows:
            if not row.material_id:
                continue
            child = row.material
            if not scoped(type(child)).filter(pk=child.pk).exists():
                raise ValueError("部分子件不在当前可见范围内，无法确认方案。")
            if frozen is None:
                child_header = production_header(child)
            else:
                child_selection = frozen.get(child.pk)
                if child_selection is None:
                    raise ValueError("生产方案缺少子件 BOM 记录，请重新建立并确认。")
                child_header = child_selection.bom
            walk(child, child_header, chain + (product.pk,))

    walk(plan.revision.product, plan.bom, ())
    return selected


def require_usable_plan(plan_id, product_id):
    """Re-read the confirmed plan; reject stale references before an order uses it."""
    plan = ProductionPlan.objects.select_related("revision__product", "bom", "route").get(pk=plan_id)
    if plan.state != "confirmed":
        raise ValueError("请选择已确认的生产方案。")
    if plan.revision.product_id != product_id or plan.bom.product_id != product_id or plan.route.product_id != product_id:
        raise ValueError("生产方案与工单物料不一致。")
    if plan.bom.status != BomStatus.AUDITED or not plan.route.is_active:
        raise ValueError("生产方案的 BOM 或工艺路线已不可用，请重新核对。")
    rev_hash, bom_hash, route_hash, has_steps = plan_fingerprints(plan)
    if (not has_steps or not plan.revision_fingerprint or plan.revision_fingerprint != rev_hash or
            plan.bom_fingerprint != bom_hash or plan.route_fingerprint != route_hash):
        raise ValueError("生产方案确认后的版本内容已变化，请新建并确认方案。")
    frozen = {item.product_id: item for item in plan.bom_selections.select_related("product", "bom")}
    if not frozen or plan.revision.product_id not in frozen or frozen[plan.revision.product_id].bom_id != plan.bom_id:
        raise ValueError("生产方案缺少完整 BOM 记录，请重新建立并确认。")
    current = collect_plan_boms(plan, frozen)
    if set(current) != set(frozen) or any(frozen[product_id].fingerprint != value[1] for product_id, value in current.items()):
        raise ValueError("生产方案的 BOM 内容已变化，请新建并确认方案。")
    return plan


def freeze_for_work_order(work_order, plan_id):
    """Attach a validated production plan inside the work-order transaction."""
    from mes.models import DispatchList
    try:
        plan = require_usable_plan(plan_id, work_order.product_id)
    except ProductionPlan.DoesNotExist:
        raise ValueError("所选生产方案不存在，请重新选择。")
    selections = list(plan.bom_selections.select_related("bom").order_by("product_id"))
    work_order.production_plan = plan
    work_order.bom_header = plan.bom
    work_order.route = plan.route
    work_order.production_plan_snapshot = {
        "plan_id": plan.pk, "plan_code": plan.code, "plan_name": plan.name,
        "revision_id": plan.revision_id, "revision_version": plan.revision.version,
        "revision_fingerprint": plan.revision_fingerprint,
        "route_id": plan.route_id, "route_fingerprint": plan.route_fingerprint,
        "boms": [{"product_id": item.product_id, "bom_id": item.bom_id,
                  "code": item.bom.code, "version": item.bom.version,
                  "fingerprint": item.fingerprint} for item in selections],
    }
    work_order.save(update_fields=["production_plan", "bom_header", "route", "production_plan_snapshot"])
    DispatchList.freeze_terminal_for_first_dispatch(work_order)
