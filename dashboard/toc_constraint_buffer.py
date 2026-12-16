"""TOC M2b · 约束前时间缓冲（经典 DBR）—— 只读计算接口（P1）。

依据
====
`docs/toc_product_roadmap.md` §3 M2b（约束前时间缓冲，P1）/ §9.1（数据前提对照）/
§9.6（三支柱对齐）；`docs/toc_metrics_framework.md` §2.2（约束前缓冲消耗）/
§3.4（约束前等待）/ §0（不知道就是不知道，不编数）。

端点
====
    GET /api/v1/dashboard/toc-constraint-buffer[?workshop=<车间码>]
    GET /api/v1/dashboard/toc-constraint-buffer/
    （尾斜杠别名；与 production-screen / toc-buffer 同一套只读权限与车间可见性：
      传了不可见车间 → 403 workshop_not_visible；未登录 → 401/403；只读角色可读。）

语义（与 M2a 按单 PB 是两条路，共用颜色口径，不共用数据源）
============================================================
- **只针对主约束**（`TocConstraint.is_primary=True`，DB 保证至多一条且只能是生效档案）。
  没有主约束 → `available=false` + reason，**不拿全厂在制、队列最长或任何代理顶替**。
  **非产能约束**（`constraint_type != capacity`，即投料/政策/市场）→ 同样
  `available=false` + reason（不适用），仍回 `constraint` 档案信息，但不给 rows/数字；
  「在制工时 ÷ 缓冲工时」是产能口径，不套用也不留「算出来了但可能有偏差」的 caveat。
- 主约束对象（`object_type` / `object_ref`）→ 找相关派工单：
    · machine：`object_ref == Machine.code`，再取该车间派给这台机台的派工单；
      `Machine.code` 找不到 → 对象未解析，计数一律 null（不是 0）。
    · team：按 `DispatchList.team == object_ref` 文本匹配（本车间）。
    · workstation / policy：派工单没有工位/规则字段，也没有映射 → 对象未解析，
      计数一律 null 并写 data_gaps（**不猜、不按同车间派工单凑**）。
- 约束前在制（`phase="waiting"`）：**挂在约束对象上但尚未开工**（`actual_start is null`
  且未完工）的派工单；`actual_start` 已有值 = 已在约束上加工（`running`，不计入约束前在制）；
  `status=done` = 已完工（`completed`，不计入）。这三类互斥，守恒：三类之和 == related_total。
- 标准工时：`剩余量（plan_qty − done_qty）÷ 工序 std_rate`（单位小时）。
  缺工序或 `std_rate <= 0` → 该行 `remaining_std_hours=null` 并写明原因，
  **不按 0 计**；只要约束前在制里有一张算不出，整单 `pre_constraint_wip_hours` 与
  `buffer_consumed` 就为 null（不拿部分合计冒充总量）。
- 缓冲消耗（metrics §2.2）：`buffer_consumed = 约束前在制标准工时 ÷ 缓冲标准工时`；
  缓冲标准工时取 M1 主约束档案的 `buffer_hours`（初值 1.5 班次=12h，下限 1 班次=8h）。
- 颜色：**不另建阈值**，直接复用 `dashboard/toc_buffer.py` 的 1/3 等分常量与
  `classify_color`（绿 <1/3、黄 1/3~2/3、红 >2/3、黑 ≥100%）。
- 约束前等待时长（metrics §3.4）：需要「下发/到达约束」的独立时间戳与首条报工时刻；
  当前 `DispatchList.released_at` 为空，**禁止用 created_at / actual_start 代理**
  （规划 §9.7 静默失真口径），所以 `wait_median_hours` 恒为 null 并写 data_gaps。
- 时间缓冲穿透比 `(预算时间 − 剩余时间) ÷ 预算时间`（规划 §3 M2b）：依赖稳定的排产
  时间基准（`ScheduleRun.result` 或冻结区），当前未建立 → 不计算，写入 data_gaps。

为什么现在就这么多空态
======================
- 库里 `TocConstraint` count=0 → 必然 `available=false`（本接口是最直接的体现）；
- 未建工序→机台映射（`ProcessStep.default_machine` 0/32），经典 DBR 的三重门槛
  （约束认定 / 排程基准 / 节拍到工序）只有「人确认了主约束 + 工序 std_rate 部分有值」，
  所以即使有主约束，也可能只剩「对象匹配到的派工单计数」是真数，其余如实 null。
"""

from decimal import Decimal

from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.enums import workshop_label
from common.scope import scoped, visible_workshops
from dashboard.toc_buffer import (BLACK_FROM, GREEN_BELOW, RED_ABOVE,
                                  classify_color)
from mdm.models import Machine
from mes.models import (TOC_SHIFT_HOURS, DispatchList, DispatchStatus,
                        TocConstraint, TocConstraintStatus, TocConstraintType,
                        TocObjectType)

_STATUS_LABELS = dict(DispatchStatus.choices)
_PHASE_LABELS = {
    "waiting": "约束前排队（未开工）",
    "running": "已在约束对象上加工",
    "completed": "已完工（不计入约束前在制）",
}

M2B_FORMULA = (
    "缓冲消耗 = 约束前在制标准工时 ÷ 缓冲标准工时（M1 主约束 buffer_hours）；"
    "约束前在制标准工时 = Σ 待开工派工单剩余量（plan_qty − done_qty）÷ 工序 std_rate；"
    "颜色复用 M2a 三区 1/3 等分"
    "（绿 <1/3、黄 1/3~2/3、红 >2/3、黑 ≥100%）"
)


def _iso(dt):
    """本地时区 ISO 字符串（与 toc_buffer._iso 同形）。"""
    return timezone.localtime(dt).isoformat(timespec="seconds") if dt else None


def constraint_snapshot(constraint, now=None):
    """主约束档案摘要（M2b 与绳 A2 共用，不泄漏创建人等无关字段）。"""
    now = now or timezone.now()
    buffer_hours = float(constraint.buffer_hours)
    review_overdue = (
        constraint.status == TocConstraintStatus.ACTIVE
        and constraint.review_on < timezone.localdate(now))
    return {
        "id": constraint.id,
        "workshop": constraint.workshop,
        "workshop_display": workshop_label(constraint.workshop or ""),
        "object_type": constraint.object_type,
        "object_type_display": constraint.get_object_type_display(),
        "object_ref": constraint.object_ref,
        "constraint_type": constraint.constraint_type,
        "constraint_type_display": constraint.get_constraint_type_display(),
        "status": constraint.status,
        "status_display": constraint.get_status_display(),
        "is_primary": True,
        "buffer_hours": round(buffer_hours, 2),
        "buffer_shifts": round(buffer_hours / float(TOC_SHIFT_HOURS), 2),
        "review_on": constraint.review_on.isoformat() if constraint.review_on else None,
        "review_overdue": review_overdue,
        "rationale": constraint.rationale,
    }


def _row_for_dispatch(dispatch):
    """一张派工单 → 约束前缓冲行（纯映射，不猜缺失值）。"""
    plan_qty = dispatch.plan_qty if dispatch.plan_qty is not None else Decimal("0")
    done_qty = dispatch.done_qty if dispatch.done_qty is not None else Decimal("0")
    remaining_qty = plan_qty - done_qty
    if remaining_qty < 0:
        remaining_qty = Decimal("0")

    step = dispatch.step
    step_name = step.name if step is not None else None
    std_rate = None
    if step is not None and step.std_rate is not None and step.std_rate > 0:
        std_rate = Decimal(step.std_rate)

    if dispatch.status == DispatchStatus.DONE:
        phase = "completed"
    elif dispatch.actual_start is not None:
        phase = "running"
    else:
        phase = "waiting"

    remaining_std_hours = None
    note = None
    if phase == "completed":
        note = "已完工，不计入约束前在制"
    elif step is None:
        note = "派工单缺工序（step 为空），算不出标准工时（不按 0 计）"
    elif std_rate is None:
        note = (f"工序「{step_name}」标准节拍 std_rate 为 0/空，"
                "算不出标准工时（不按 0 计）")
    else:
        remaining_std_hours = round(float(remaining_qty) / float(std_rate), 4)

    return {
        "dispatch_no": dispatch.dispatch_no,
        "work_order_no": dispatch.work_order.wo_no,
        "sales_order_no": dispatch.work_order.sales_order.order_no,
        "workshop": dispatch.workshop,
        "workshop_display": workshop_label(dispatch.workshop or ""),
        "status": dispatch.status,
        "status_display": _STATUS_LABELS.get(dispatch.status, dispatch.status),
        "machine_code": dispatch.machine.code if dispatch.machine_id else None,
        "team": dispatch.team or None,
        "step_name": step_name,
        "plan_qty": float(plan_qty),
        "done_qty": float(done_qty),
        "remaining_qty": float(remaining_qty),
        "std_rate": float(std_rate) if std_rate is not None else None,
        "remaining_std_hours": remaining_std_hours,
        "plan_start": _iso(dispatch.plan_start),
        "plan_end": _iso(dispatch.plan_end),
        "actual_start": _iso(dispatch.actual_start),
        "actual_end": _iso(dispatch.actual_end),
        "released_at": _iso(dispatch.released_at),
        "phase": phase,
        "phase_display": _PHASE_LABELS[phase],
        "in_pre_constraint_wip": phase == "waiting",
        "included_in_consumption": (phase == "waiting"
                                    and remaining_std_hours is not None),
        # 等待时长需独立到达/下发时刻；当前无数据，不编数（见文件头）
        "wait_hours": None,
        "note": note,
    }


def _summary_skeleton(buffer_hours=None):
    """所有口径键齐备；未知一律 None（不是 0）。"""
    return {
        "has_data": False,
        "related_resolved": None,
        "related_total": None,
        "pre_constraint_wip_count": None,
        "running_count": None,
        "completed_count": None,
        "computable_wip_count": None,
        "uncomputable_wip_count": None,
        "computable_wip_hours": None,
        "pre_constraint_wip_hours": None,
        "buffer_hours": buffer_hours,
        "buffer_consumed": None,
        "color": None,
        "color_basis": None,
        "wait_median_hours": None,
        "data_gaps": [],
    }


def _load_related(constraint):
    """主约束对象 → (rows, resolved, mapping_text_or_gap)。"""
    ot = constraint.object_type
    ref = constraint.object_ref
    if ot == TocObjectType.MACHINE:
        if not Machine.objects.filter(code=ref).exists():
            return ([], False,
                    f"主约束机台编号「{ref}」在机台主数据（Machine.code）中找不到，"
                    "无法定位约束对象前的在制/排队")
        qs = (scoped(DispatchList, "workshop")
              .filter(workshop=constraint.workshop, machine__code=ref))
        label = f"机台 {ref}"
    elif ot == TocObjectType.TEAM:
        qs = (scoped(DispatchList, "workshop")
              .filter(workshop=constraint.workshop, team=ref))
        label = f"班组 {ref}（按 DispatchList.team 文本匹配）"
    elif ot == TocObjectType.WORKSTATION:
        return ([], False,
                "主约束对象类型为工位（人工）：派工单没有工位字段/工位→派工单映射"
                "（DispatchList 只有 machine/team），无法定位约束前在制与排队")
    else:  # POLICY
        return ([], False,
                "主约束对象类型为规则（政策）：没有与派工单/在制的对应关系，"
                "约束前时间缓冲无对象可算")

    qs = (qs.select_related("work_order__sales_order", "step", "machine")
            .order_by("dispatch_no"))
    rows = [_row_for_dispatch(d) for d in qs]
    return rows, True, label


def evaluate_related(rows, resolved, buffer_hours, mapping_text, extra_gaps=None):
    """纯计算：根据已解析的派工单行算约束前在制计数 / 标准工时 / 缓冲消耗 / 颜色。"""
    summary = _summary_skeleton(buffer_hours=buffer_hours)
    gaps = list(extra_gaps or [])

    if not resolved:
        summary["related_resolved"] = False
        gaps.append(mapping_text)
        gaps.append("约束对象未能定位：约束前在制量、等待、缓冲消耗、颜色均为 null"
                    "（不按全厂在制或同车间派工单顶替，不编数）")
        summary["data_gaps"] = gaps
        return summary

    waiting = [r for r in rows if r["phase"] == "waiting"]
    running = [r for r in rows if r["phase"] == "running"]
    completed = [r for r in rows if r["phase"] == "completed"]
    total = len(rows)
    computable = [r for r in waiting if r["remaining_std_hours"] is not None]
    uncomputable = len(waiting) - len(computable)

    summary.update({
        "related_resolved": True,
        "related_total": total,
        "pre_constraint_wip_count": len(waiting),
        "running_count": len(running),
        "completed_count": len(completed),
        "computable_wip_count": len(computable),
        "uncomputable_wip_count": uncomputable,
    })

    if total == 0:
        # 对象已解析但没有任何相关派工单：计数 0 是真实计数；消耗比未知不编 0。
        gaps.append(f"主约束对象（{mapping_text}）当前没有关联派工单："
                    "约束前在制计数为 0，但没有记录可用于缓冲消耗计算")
        summary["data_gaps"] = gaps
        return summary

    summary["has_data"] = True

    if not waiting:
        # 相关单都在加工或已完工：约束前排队为 0（真实 0 小时）。
        summary["pre_constraint_wip_hours"] = 0.0
        summary["computable_wip_hours"] = 0.0
        summary["buffer_consumed"] = 0.0
        summary["color"] = classify_color(0.0)
        summary["color_basis"] = "buffer_consumed = 0（约束前无排队在制）"
    elif uncomputable > 0:
        # 只要有一张算不出标准工时，就不拿部分合计冒充总量（不按 0 计）。
        summary["computable_wip_hours"] = (
            round(sum(r["remaining_std_hours"] for r in computable), 4)
            if computable else 0.0)
        summary["pre_constraint_wip_hours"] = None
        summary["buffer_consumed"] = None
        summary["color"] = None
        gaps.append(
            f"约束前在制 {len(waiting)} 张，其中 {uncomputable} 张缺工序/标准节拍 → "
            "标准工时不可算（不按 0 计），约束前在制标准工时合计与缓冲消耗不下结论")
    else:
        wip_hours = round(sum(r["remaining_std_hours"] for r in waiting), 4)
        summary["pre_constraint_wip_hours"] = wip_hours
        summary["computable_wip_hours"] = wip_hours
        if buffer_hours is not None and buffer_hours > 0:
            # 颜色按未舍入的比值判（避免 1/3、2/3 边界被四位小数舍入翻转），
            # 展示值才四舍五入；阈值函数复用 M2a，不另建。
            ratio = wip_hours / buffer_hours
            summary["buffer_consumed"] = round(ratio, 4)
            summary["color"] = classify_color(ratio)
            summary["color_basis"] = (
                "复用 toc_buffer.classify_color 的 1/3 等分阈值")
        else:
            gaps.append("主约束缓冲标准工时（buffer_hours）非正，缓冲消耗不可算")

    if waiting:
        gaps.append(
            "约束前等待时长不可算：相关派工单缺独立「确认放行/到达约束」时间戳"
            "（released_at 为空；不得用 created_at / actual_start 代理，规划 §9.7）")
    gaps.append(
        "时间缓冲穿透比 (预算时间 − 剩余时间) ÷ 预算时间 未计算："
        "无稳定排程时间基准（尚无约束排产结果与冻结区），"
        "本接口只给「约束前在制标准工时 ÷ 缓冲标准工时」的缓冲消耗")
    summary["data_gaps"] = gaps
    return summary


def build_payload(workshop_filter=None, now=None):
    """组装响应体（now 可注入，供测试固定时刻）。"""
    now = now or timezone.now()
    shops = visible_workshops()
    qc = scoped(TocConstraint, "workshop", shared=False)
    if workshop_filter:
        qc = qc.filter(workshop=workshop_filter)
    primary = qc.filter(is_primary=True).order_by("pk").first()
    scope_workshops = (sorted(shops) if shops is not None
                       else sorted(set(TocConstraint.objects.values_list(
                           "workshop", flat=True))))
    meta = {
        "unit": "dispatch",
        "semantics": (
            "约束前（经典 DBR · M2b）：只看主约束对象前的在制/排队，"
            "不是全厂在制，也不是 M2a 按单生产缓冲 PB"),
        "formula": M2B_FORMULA,
        "time_basis": "calendar_hours",
        "time_basis_note": (
            "标准工时与缓冲标准工时单位为小时（与 M2a / M1 一致）；"
            "未按工作日历逐日扣减非工作时间"),
        "thresholds": {
            "green_below": GREEN_BELOW,
            "yellow_from": GREEN_BELOW,
            "red_above": RED_ABOVE,
            "black_from": BLACK_FROM,
        },
        "thresholds_source": "复用 dashboard/toc_buffer.py 的 1/3 等分常量，不另建阈值",
        "scope": {
            "workshop": workshop_filter,
            "workshops": scope_workshops,
            "scope_full": shops is None,
            "is_filtered": workshop_filter is not None,
        },
    }

    if primary is None:
        if workshop_filter:
            reason = (f"车间 {workshop_filter} 内没有主约束（TocConstraint.is_primary=True "
                      "为空）；约束前缓冲只针对主约束，不编数。")
        else:
            reason = ("当前可见范围内没有主约束（TocConstraint.is_primary=True 为空）；"
                      "约束前缓冲只针对主约束，不按全厂在制或队列最长顶替，不编数。")
        summary = _summary_skeleton()
        summary["data_gaps"] = [
            reason,
            "主约束档案尚未建立/未设主（M1 约束档案为空）：无法确定约束对象，"
            "约束前在制量、等待、缓冲消耗均为 null",
        ]
        return {
            "as_of": _iso(now),
            "available": False,
            "reason": reason,
            "constraint": None,
            "meta": meta,
            "summary": summary,
            "rows": [],
        }

    cinfo = constraint_snapshot(primary, now)
    if primary.constraint_type != TocConstraintType.CAPACITY:
        # 非产能约束（投料/政策/市场）：约束前缓冲的「在制标准工时 ÷ 缓冲标准工时」
        # 是产能口径，套用属用错口径 → 直接不适用，不返回任何 rows / 计算数字，
        # 也不留「算出来了但可能有偏差」的 caveat（那会被误读成已算）。
        reason = (
            f"约束类型为「{primary.get_constraint_type_display()}」"
            f"（{primary.constraint_type}，非产能约束）；"
            "约束前缓冲（在制标准工时 ÷ 缓冲标准工时）是产能口径，不适用，"
            "不计算、不编数。")
        summary = _summary_skeleton()
        summary["data_gaps"] = [
            reason,
            "非产能约束不做约束前在制/缓冲消耗计算；如需负荷类口径请另按"
            "投料/政策/市场约束的规划实现",
        ]
        return {
            "as_of": _iso(now),
            "available": False,
            "reason": reason,
            "constraint": cinfo,
            "meta": meta,
            "summary": summary,
            "rows": [],
        }

    buffer_hours = float(primary.buffer_hours)
    rows, resolved, mapping_text = _load_related(primary)
    summary = evaluate_related(rows, resolved, buffer_hours, mapping_text)
    return {
        "as_of": _iso(now),
        "available": True,
        "reason": None,
        "constraint": cinfo,
        "meta": meta,
        "summary": summary,
        "rows": rows if resolved else [],
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def toc_constraint_buffer(request):
    """GET /api/v1/dashboard/toc-constraint-buffer[?workshop=...]（只读）。"""
    shop = request.query_params.get("workshop") or None
    shops = visible_workshops()
    if shop and shops is not None and shop not in set(shops):
        return Response(
            {"code": "workshop_not_visible",
             "detail": f"你看不到车间 {shop} 的数据"}, status=403)
    return Response(build_payload(workshop_filter=shop))
