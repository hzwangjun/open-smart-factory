"""TOC M2a 按单生产缓冲（PB，S-DBR）—— 纯计算内核 + 只读 API。

接口
====
    GET /api/v1/dashboard/toc-buffer            （规范路径，与 production-screen 同风格）
    GET /api/v1/dashboard/toc-buffer/           （同一 handler 的尾斜杠别名）
    可选查询参数：``workshop=<车间码>`` —— 与生产大屏同一套可见性校验：
    传了不可见车间返回 403 ``workshop_not_visible``（不能返回空：空集和
    「这个车间真没单」长得一样，却该由不同的人处理）。

依据
====
`docs/toc_product_roadmap.md` §3 M2a / §9.2 / §9.7；
`docs/toc_metrics_framework.md` §0（不知道就是不知道、不编数）。

为什么「单」= 派工单（DispatchList），不是销售订单、也不是工单
==============================================================
1. **放行时刻只落在派工单上**：规划 §9.7 要求「放行时刻」必须是独立事件
   （确认派工：待派工→已派工），本次数据前置已把它落在 `DispatchList.released_at`；
   `created_at` / `actual_start` / 首次报工都是代理值，**禁止使用**。
2. **完工状态与作业级进度也在派工单上**：规划 §3 M2a 写明「完工状态：派工单
   status / done_qty / actual_end」；§1.1 明确「缓冲穿透必须落在作业级进度上，
   工单级太粗」。工单（WorkOrder）没有车间/机台，同一工单可拆多张派工单
   （每道工序一张），它们的放行时刻与进度各不相同。
3. **优先序列的写回落点是派工单**：规划 §3 M2a 指出「派工单没有优先级/排序
   字段」，缓冲驱动排序最终要改的是派工单的顺序；本接口输出的
   `priority_rank` 就是这张优先序列。

承诺交期来自派工单所属工单的销售订单：
``DispatchList.work_order → WorkOrder.sales_order → SalesOrder.delivery_date``。
一张派工单一行；同一工单的多道工序各按自己「确认派工」的时刻起算 PB。
（若将来业务裁定 PB 要按整张销售订单/工单聚合，`evaluate()` 是纯函数，
只需改取数层先聚合，不改这里的口径。）

公式与单位（照抄 §9.2，不另造）
==============================
- 承诺交期是 ``DateField``：按交付日期**当日结束**折算为时刻（次日 00:00，
  当前时区）。交付日期 = 「这一天结束前交付」，不是当天 00:00 —— 否则交付
  当天一整天都会被判成超期黑单。
- ``PB（小时） = 承诺交期时刻 − 放行时刻``；自然小时（1 天 = 24 小时），
  **未按工作日历扣除非工作时间**（本期口径；响应 `meta.time_basis` 明示）。
- ``距交期剩余（小时） = 承诺交期时刻 − 当前时刻``；为负即已超期。
- ``穿透比 =（PB − 距交期剩余）÷ PB``。PB ≤ 0（放行时不早于交期）时分母
  非正，穿透比不可算 —— 返回 ``null`` 并标黑，**不编一个数**。
- 三区 **1/3 等分**：绿 < 1/3、黄 1/3 ~ 2/3（含两端）、红 > 2/3、黑 ≥ 100%
  （已到期 / 已超期）。
- ``is_red = color ∈ {red, black}``：黑单已经超期，必须计入「红单占比」，
  否则超期单反而从占比里漏掉。
- 红单占比目标 **3% ~ 10%，目标值 ≈ 5%**（响应以 0~1 小数给出，`red_ratio`）。
  ``counted == 0`` 时 ``red_ratio = null``（未知，不是 0），并给
  ``red_ratio_status = "no_data"``。
- **排序：穿透比高的先做**（规划 §M2a「优先规则」）。穿透比不可算的
  PB ≤ 0 黑单排最前；同为黑单按超期越多越靠前；并列时按交期早、放行早、
  派工单号稳定排序。`priority_rank` 从 1 起。

剔除口径（只对「已放行且未完工」计算）
======================================
互斥分组，按下列**先后顺序**判定（一张单只进一组，守恒：counted + 各组之和 = total）：
  1. ``completed``  ：派工单 status == done（已完工不再看缓冲；历史完工单
     released_at 为空也不会被误报成「未放行」）；
  2. ``no_due_date``：缺承诺交期（防御性分组：当前 `SalesOrder.delivery_date`
     非空，正常恒为 0；但「某单缺交期 → 不计入并报缺」这条不能靠模型约束兜底）；
  3. ``no_release`` ：尚未确认放行（`released_at IS NULL`）。老数据不回填代理值
     （§9.7「静默失真」口径），不回填、不参与计算。

红单原因码：当前没有原因码字段 → 只报占比，不报原因
（``summary.red_reason_available = False``）；等业务确认枚举后再补。
"""

from datetime import datetime, time, timedelta

from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.enums import workshop_label
from common.scope import scoped, visible_workshops
from mes.models import DispatchList, DispatchStatus

# ---- 三色边界：1/3 等分（规划 §9.2 / §9.3）----
GREEN_BELOW = 1.0 / 3.0        # < 1/3 绿
RED_ABOVE = 2.0 / 3.0          # > 2/3 红；1/3 ~ 2/3（含）黄
BLACK_FROM = 1.0               # ≥ 100% 黑（已到期 / 超期）

# ---- 红单占比目标（规划 §9.2）----
RED_RATIO_MIN = 0.03           # < 3%：缓冲可能偏松
RED_RATIO_TARGET = 0.05        # 目标值 ≈ 5%
RED_RATIO_MAX = 0.10           # > 10%：先查原因，不是加催办

COLORS = ("green", "yellow", "red", "black")

EXCLUDED_REASONS = {
    "completed": "已完工",
    "no_due_date": "缺承诺交期",
    "no_release": "尚未确认放行（无放行时刻）",
}
# 判定优先级即此顺序（见文件头「剔除口径」）。
EXCLUDED_ORDER = ("completed", "no_due_date", "no_release")

_STATUS_LABELS = dict(DispatchStatus.choices)


def _iso(dt):
    """本地时区 ISO 字符串（与 production_screen._iso 同形）。"""
    return timezone.localtime(dt).isoformat(timespec="seconds") if dt else None


def due_at_for(due_date):
    """承诺交期截止时刻 = 交付日期当日结束（次日 00:00，当前时区）。"""
    tz = timezone.get_current_timezone()
    naive = datetime.combine(due_date + timedelta(days=1), time.min)
    return timezone.make_aware(naive, tz)


def classify_color(penetration, remaining_hours=None):
    """按 1/3 等分判色（规划 §9.2）。

    - 穿透比 >= 100% 或剩余 <= 0 → 黑（已到期 / 超期）；
    - > 2/3 → 红；>= 1/3 → 黄（两端 1/3、2/3 都归黄）；其余 → 绿；
    - penetration is None（PB ≤ 0，分母非正）→ 黑（穿透比不可算，但已过期）。
    """
    if penetration is None:
        return "black"
    if penetration >= BLACK_FROM:
        return "black"
    if remaining_hours is not None and remaining_hours <= 0:
        return "black"
    if penetration > RED_ABOVE:
        return "red"
    if penetration >= GREEN_BELOW:
        return "yellow"
    return "green"


def _red_ratio_state(red_count, counted):
    """红单占比与状态（0~1 小数；counted=0 → None，不是 0）。"""
    if counted == 0:
        return None, "no_data", "暂无可计算的单，红单占比未知（不是 0）"
    ratio = round(red_count / counted, 4)
    if ratio > RED_RATIO_MAX:
        return (ratio, "above_target",
                "红单占比高于 10% 上限：先查红色集中在哪些单/路线，不要先加催办")
    if ratio < RED_RATIO_MIN:
        return (ratio, "below_target",
                "红单占比低于 3% 下限：缓冲可能偏松；连续 4 周 0 红可考虑 PB 缩 1/3")
    return (ratio, "in_target", "红单占比在 3%~10% 目标区间内（目标值约 5%）")


def evaluate(records, now):
    """纯计算：records（dict 列表）→ rows / excluded_groups / summary。

    每条 record 需要的键：
      dispatch_no, work_order_no, sales_order_no, workshop,
      status, released_at, due_date
    **不使用 created_at / actual_start / 首次报工 作为放行时刻**（§9.7）。
    """
    excluded = {code: [] for code in EXCLUDED_ORDER}
    computed = []          # [(row, penetration_or_None, remaining_hours, due_at, released_at)]
    color_counts = {c: 0 for c in COLORS}
    red_count = 0

    for rec in records:
        due_date = rec.get("due_date")
        released_at = rec.get("released_at")
        status = rec.get("status")
        base = {
            "dispatch_no": rec.get("dispatch_no"),
            "work_order_no": rec.get("work_order_no"),
            "sales_order_no": rec.get("sales_order_no"),
            "workshop": rec.get("workshop"),
            "workshop_display": workshop_label(rec.get("workshop") or ""),
            "status": status,
            "status_display": _STATUS_LABELS.get(status, status),
        }
        ref = {
            "dispatch_no": rec.get("dispatch_no"),
            "work_order_no": rec.get("work_order_no"),
        }

        # 判定顺序不可调：完工 → 缺交期 → 未放行（为什么见文件头）。
        if status == DispatchStatus.DONE:
            excluded["completed"].append(ref)
            continue
        if due_date is None:
            excluded["no_due_date"].append(ref)
            continue
        if released_at is None:
            excluded["no_release"].append(ref)
            continue

        due_at = due_at_for(due_date)
        pb_hours = (due_at - released_at).total_seconds() / 3600.0
        remaining_hours = (due_at - now).total_seconds() / 3600.0
        note = None
        if pb_hours > 0:
            penetration = (pb_hours - remaining_hours) / pb_hours
        else:
            # 分母非正：穿透比不可算，不编数；按已过期黑单处置。
            penetration = None
            note = "放行时刻不早于承诺交期，PB ≤ 0，穿透比不可算"
        color = classify_color(penetration, remaining_hours)

        row = dict(base)
        row.update({
            "due_date": due_date.isoformat(),
            "due_at": _iso(due_at),
            "released_at": _iso(released_at),
            "pb_hours": round(pb_hours, 2),
            "remaining_hours": round(remaining_hours, 2),
            "penetration": (None if penetration is None
                            else round(penetration, 4)),
            "color": color,
            # 黑单已超期，计入红单占比（否则超期单会从占比里漏掉）
            "is_red": color in ("red", "black"),
            "priority_rank": None,
            "note": note,
        })
        color_counts[color] += 1
        if row["is_red"]:
            red_count += 1
        computed.append((row, penetration, remaining_hours, due_at, released_at))

    def _sort_key(item):
        _row, penetration, remaining_hours, due_at, released_at = item
        if penetration is None:
            # PB≤0 的黑单穿透比不可算 → 排最前；同组超期越多（剩余越小）越前
            return (0, remaining_hours, due_at, released_at, _row["dispatch_no"])
        # 穿透比高的先做
        return (1, -penetration, due_at, released_at, _row["dispatch_no"])

    computed.sort(key=_sort_key)
    rows = []
    for rank, item in enumerate(computed, start=1):
        row = item[0]
        row["priority_rank"] = rank
        rows.append(row)

    groups = [{
        "code": code,
        "reason": EXCLUDED_REASONS[code],
        "count": len(excluded[code]),
        "items": excluded[code],
    } for code in EXCLUDED_ORDER]
    by_code = {g["code"]: g["count"] for g in groups}

    total = len(records)
    counted = len(rows)
    excluded_total = sum(g["count"] for g in groups)
    red_ratio, red_status, red_note = _red_ratio_state(red_count, counted)

    gaps = []
    if total == 0:
        gaps.append("尚无派工单数据")
    elif counted == 0:
        gaps.append("没有同时满足「已确认放行」且「未完工」的派工单，按单缓冲暂无可用单")
    if by_code["no_release"]:
        gaps.append(f"{by_code['no_release']} 张派工单尚未确认放行（无放行时刻），不计入缓冲")
    if by_code["no_due_date"]:
        gaps.append(f"{by_code['no_due_date']} 张派工单缺承诺交期，不计入缓冲")

    return {
        "rows": rows,
        "excluded_groups": groups,
        "summary": {
            "total": total,
            "counted": counted,
            "excluded_total": excluded_total,
            "has_data": counted > 0,
            "color_counts": color_counts,
            "red_count": red_count,
            "red_ratio": red_ratio,
            "red_ratio_status": red_status,
            "red_ratio_note": red_note,
            "red_reason_available": False,
            "red_reason_note": "红单原因码尚未建模，当前只报占比、不报原因",
            "excluded_groups": groups,
            "data_gaps": gaps,
        },
    }


def _load_dispatches(workshop_filter=None):
    """一次查询取回所有派工单（及其工单/销售订单交期），之后全在内存里算。"""
    qs = scoped(DispatchList, "workshop").values(
        "dispatch_no", "status", "released_at", "workshop",
        "work_order__wo_no",
        "work_order__sales_order__order_no",
        "work_order__sales_order__delivery_date",
    )
    if workshop_filter:
        qs = qs.filter(workshop=workshop_filter)
    return [{
        "dispatch_no": r["dispatch_no"],
        "status": r["status"],
        "released_at": r["released_at"],
        "workshop": r["workshop"],
        "work_order_no": r["work_order__wo_no"],
        "sales_order_no": r["work_order__sales_order__order_no"],
        "due_date": r["work_order__sales_order__delivery_date"],
    } for r in qs.order_by("dispatch_no")]


def build_payload(workshop_filter=None, now=None):
    """组装响应体（now 可注入，供测试固定时刻）。"""
    now = now or timezone.now()
    records = _load_dispatches(workshop_filter)
    result = evaluate(records, now)
    shops = visible_workshops()
    scope_workshops = (sorted(shops) if shops is not None
                       else sorted({r["workshop"] for r in records if r["workshop"]}))
    return {
        "as_of": _iso(now),
        "meta": {
            "unit": "dispatch",
            "unit_note": ("以派工单为「单」：放行时刻与完工状态都落在派工单上，"
                          "承诺交期取所属工单的销售订单交期；一张派工单一行。"),
            "basis": ("DispatchList.released_at / DispatchList.status / "
                      "WorkOrder.sales_order → SalesOrder.delivery_date"),
            "formula": ("PB = 承诺交期 − 放行时刻；穿透比 = (PB − 距交期剩余) ÷ PB；"
                        "PB 与剩余的单位为小时（自然小时，1 天 = 24 小时）"),
            "time_basis": "calendar_hours",
            "time_basis_note": ("自然小时，未按工作日历扣除非工作时间；"
                                "承诺交期按交付日期当日结束（次日 00:00，当前时区）计"),
            "scope": {
                "workshop": workshop_filter,
                "workshops": scope_workshops,
                "scope_full": shops is None,
                "is_filtered": workshop_filter is not None,
            },
            "thresholds": {
                "green_below": GREEN_BELOW,
                "yellow_from": GREEN_BELOW,
                "red_above": RED_ABOVE,
                "black_from": BLACK_FROM,
                "red_ratio_min": RED_RATIO_MIN,
                "red_ratio_target": RED_RATIO_TARGET,
                "red_ratio_max": RED_RATIO_MAX,
            },
        },
        "summary": result["summary"],
        "rows": result["rows"],
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def toc_buffer(request):
    """GET /api/v1/dashboard/toc-buffer[?workshop=...]（只读）。"""
    shop = request.query_params.get("workshop") or None
    shops = visible_workshops()
    if shop and shops is not None and shop not in set(shops):
        return Response(
            {"code": "workshop_not_visible",
             "detail": f"你看不到车间 {shop} 的数据"}, status=403)
    return Response(build_payload(workshop_filter=shop))
