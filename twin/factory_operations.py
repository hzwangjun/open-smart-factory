"""Read-only production snapshot for the machines visible on a twin screen."""
from collections import defaultdict

from django.db.models import F, Q
from django.utils import timezone

from common.scope import scoped
from mes.models import (DispatchList, DispatchStatus, TocConstraint, TocConstraintStatus,
                        TocConstraintType, TocObjectType, WoStatus)
from mes.scoping import visible_work_orders


def _summary(orders, bottleneck):
    parts = ["主瓶颈"] if bottleneck else []
    if not orders:
        return " · ".join(parts + ["暂无可见的在执行或暂停派工"])
    row = orders[0]
    parts.append(f"工单 {row['wo_no']}")
    if row["step_name"]:
        parts.append(row["step_name"])
    parts.append(row["status_label"])
    progress = row["progress_pct"]
    if progress is None:
        parts.append(f"已完成 {row['done_qty']}，未设有效计划量")
    else:
        parts.append(f"派工完成 {row['done_qty']}/{row['plan_qty']}（{progress:g}%）")
    if len(orders) > 1:
        parts.append(f"共 {len(orders)} 张派工单")
    return " · ".join(parts)


def machine_operations(machines, now):
    """Two bulk reads after the caller has scoped the machine objects."""
    if not machines:
        return {}
    active = (scoped(DispatchList, "workshop", shared=False)
              .filter(machine_id__in=machines, workshop=F("machine__workshop"),
                      work_order__in=visible_work_orders().exclude(status=WoStatus.DONE),
                      status__in=[DispatchStatus.RUNNING, DispatchStatus.PAUSED])
              .select_related("work_order", "step")
              .only("machine_id", "status", "dispatch_no", "done_qty", "plan_qty",
                    "work_order__wo_no", "step__name").order_by("pk"))
    running, paused = defaultdict(list), defaultdict(list)
    for dispatch in active:
        bucket = running if dispatch.status == DispatchStatus.RUNNING else paused
        bucket[dispatch.machine_id].append({
            "wo_no": dispatch.work_order.wo_no, "dispatch_no": dispatch.dispatch_no,
            "step_name": dispatch.step.name if dispatch.step_id else None,
            "status_label": dispatch.get_status_display(),
            "done_qty": str(dispatch.done_qty), "plan_qty": str(dispatch.plan_qty),
            "progress_pct": dispatch.progress_pct if dispatch.plan_qty > 0 else None,
        })

    # An observation such as a long queue never creates or promotes a constraint.
    today = timezone.localdate(now)
    primary = (scoped(TocConstraint, "workshop", shared=False)
               .filter(Q(activated_on__isnull=True) | Q(activated_on__lte=today),
                       is_primary=True, status=TocConstraintStatus.ACTIVE,
                       constraint_type=TocConstraintType.CAPACITY, object_type=TocObjectType.MACHINE,
                       confirmed_at__lte=now, review_on__gte=today)
               .values_list("workshop", "object_ref").first())
    result = {}
    for pk, machine in machines.items():
        orders = running[pk] + paused[pk]
        bottleneck = True if primary == (machine.workshop, machine.code) else None
        result[pk] = {"orders": orders, "bottleneck": bottleneck,
                      "summary": _summary(orders, bottleneck)}
    return result
