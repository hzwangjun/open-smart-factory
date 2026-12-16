"""TOC M2a 按单生产缓冲（PB，S-DBR）—— 纯计算内核 + 只读 API + 优先序写回。

接口
====
    GET  /api/v1/dashboard/toc-buffer            （规范路径，与 production-screen 同风格）
    GET  /api/v1/dashboard/toc-buffer/           （同一 handler 的尾斜杠别名）
    POST /api/v1/dashboard/toc-buffer/apply      （把 priority_rank 写回派工排序）
    POST /api/v1/dashboard/toc-buffer/apply/     （同一 handler 的尾斜杠别名）
    GET 可选查询参数：``workshop=<车间码>`` —— 与生产大屏同一套可见性校验：
    传了不可见车间返回 403 ``workshop_not_visible``（不能返回空：空集和
    「这个车间真没单」长得一样，却该由不同的人处理）。
    POST apply 的范围参数：JSON body ``{"workshop": "<车间码>"}`` 或查询参数
    ``?workshop=``（body 优先）；不传 = 当前账号可见的全部车间。

写回（M2a 落点，2026-12-16）
============================
规划 §3 M2a 指出「派工单没有排序字段」，`priority_rank` 如果只出现在响应里
就只是屏幕上的建议列表。写回落点 = `DispatchList.toc_priority`（整型，1 = 最先做，
越小越先；与 `WorkOrder.priority` 越大越优先方向相反，语义见 mes/models.py 该字段注释），
外加 `DispatchList.toc_priority_applied_at`（最近一次由 apply 写入的时刻）：

  · **只写本次「被计入」的单**（`rows` = counted 的那些），写入值 = 该单本次算出的
    `priority_rank`。方向与排序一致：穿透比高的先做 → toc_priority 更小。
  · **未计入（excluded：已完工 / 未放行 / 缺交期）的单一律不动**，保留旧值：
    - 它们恰恰是「PB 判不了」的单（没放行时刻就没起点、缺交期就没终点）；
      不清空是因为"判不了"不等于"原来的排序作废" —— 未放行的单在待派工期间
      仍要能被看见原来排第几，已完工单的清零也只会制造排序空洞；
    - 误清旧值不可逆（旧序位无法从别处还原），而保留旧值最多是"显示一条旧建议"，
      且读回带 `toc_priority_matches_rank=false` 一眼能看出它已不是当前序位。
  · **幂等**：重复 apply 时已有值等于当前 rank 的行跳过不写（`written=0`），
    返回 `unchanged` 计数；序位真的变了（新数据/时间推移）才重写。
  · **人工手调 / 清空**：走现有派工单编辑入口 PATCH /api/v1/mes/dispatches/{id}/
    传 `toc_priority`（≥1 整数）或 `null`；序列化器会把 `toc_priority_applied_at`
    清零，表示"这个值不再是 TOC 写回值"（读回时 applied_at 为空即可区分）。
  · **权限**：apply 是写操作。`DenyReadonlyRoleWrites` 先拦只读角色；端点内
    再要求超管或持有 `mes.change_dispatchlist`（与 mes 派工/报工写入口同一把钥匙），
    不满足 → 403 `apply_forbidden`。写回范围仍按车间可见性收窄：车间主任只能
    写回自己车间的派工单（与 `scoped()` 同一口径）。
  · **范围与序位**：带 `?workshop=` 时只算该车间、序位从 1 起排并只写该车间，
    其他车间的旧值不动；全量 apply 的序位是当前可见范围（全厂）内的排名。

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

红单原因码（TOC M2a 红单归因，2026-12-16 补齐）
==========================================
`DispatchList` 现有 `red_reason`（六选一：缺料 / 故障 / 换型 / 待料 / 无单 /
计划停机，枚举 `mes.models.DispatchRedReason`）+ `red_reason_note`（可选说明）+
`red_reason_by/red_reason_at`（谁填何时，由 PATCH 派工单时服务端自动写）。
- 任何派工单都可以填（填了但当前不红也不拦），但**红单原因分布 / 填写率
  只统计红单（is_red：红 + 黑）**，非红单的原因不混入红单归因；
- 每行带 `red_reason`（码或 None）+ `red_reason_display`（中文或 None）+
  `red_reason_note` / `red_reason_by_name` / `red_reason_at`；
- `summary.red_reason_available = True`；`summary.red_reason_counts` 按六类
  原因计数（无红单时六个键全为 0，**不编原因**）；
  `summary.red_reason_filled` / `red_reason_fill_rate`（红单填写率，无红单时
  None）+ `red_reason_note` 说明填写率与目标（规划 §9.4：≥ 90%）。
"""

from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.enums import Workshop, workshop_label
from common.scope import scoped, visible_workshops
from mes.models import DispatchList, DispatchRedReason, DispatchStatus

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
# 红单原因码中文标签（六类顺序取枚举声明顺序；summary.red_reason_counts 全键 0 起步）
_RED_REASON_LABELS = dict(DispatchRedReason.choices)
_RED_REASON_CODES = [code for code, _ in DispatchRedReason.choices]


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
            # 已写回的派工排序（读回）：NULL = 尚未写回或已被人为清空。
            # 纯计算测试的 record 没有这两个键 → 默认 None，不影响口径。
            "toc_priority": rec.get("toc_priority"),
            "toc_priority_applied_at": _iso(rec.get("toc_priority_applied_at")),
            # 红单原因（读回）：码 / 中文标签 / 说明 / 填写人 / 填写时间。
            # 纯计算测试的 record 没带这几个键 → 默认 None / 空串，口径不变。
            "red_reason": rec.get("red_reason") or None,
            "red_reason_display": (_RED_REASON_LABELS.get(rec.get("red_reason"))
                                   if rec.get("red_reason") else None),
            "red_reason_note": rec.get("red_reason_note") or "",
            "red_reason_by_name": rec.get("red_reason_by_name"),
            "red_reason_at": _iso(rec.get("red_reason_at")),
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

    # ---- 红单原因分布 / 填写率（只统计红单 is_red：红 + 黑）----
    # 空态（红单 0 张）时六个原因键全为 0、填写率 None，不编原因也不显示 0%。
    red_reason_counts = {code: 0 for code in _RED_REASON_CODES}
    red_reason_filled = 0
    for row in rows:
        if not row["is_red"]:
            continue
        code = row.get("red_reason")
        if code:
            red_reason_filled += 1
            if code in red_reason_counts:
                red_reason_counts[code] += 1
    red_reason_fill_rate = (
        round(red_reason_filled / red_count, 4) if red_count else None)
    if red_count == 0:
        red_reason_summary = (
            "当前范围内没有红单（含黑单），红单原因暂无填写数据；"
            "原因码字段已就绪，红单出现后可由派工单填写。")
    elif red_reason_filled == 0:
        red_reason_summary = (
            f"红单（含黑单）{red_count} 张，尚未填写原因"
            f"（0 / {red_count}，填写率 0.0%）；目标填写率 ≥ 90%。")
    else:
        pct = red_reason_fill_rate * 100
        missing = red_count - red_reason_filled
        red_reason_summary = (
            f"红单（含黑单）{red_count} 张，已填原因 {red_reason_filled} 张"
            f"（{red_reason_filled} / {red_count}，填写率 {pct:.1f}%）；"
            f"目标填写率 ≥ 90%"
            + (f"；还有 {missing} 张未填。" if missing else "。"))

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
            "red_reason_available": True,
            "red_reason_note": red_reason_summary,
            "red_reason_counts": red_reason_counts,
            "red_reason_filled": red_reason_filled,
            "red_reason_fill_rate": red_reason_fill_rate,
            "excluded_groups": groups,
            "data_gaps": gaps,
        },
    }


def _load_dispatches(workshop_filter=None):
    """一次查询取回所有派工单（及其工单/销售订单交期），之后全在内存里算。"""
    qs = scoped(DispatchList, "workshop").values(
        "dispatch_no", "status", "released_at", "workshop",
        "toc_priority", "toc_priority_applied_at",
        "red_reason", "red_reason_note", "red_reason_at",
        "red_reason_by__first_name", "red_reason_by__last_name",
        "red_reason_by__username",
        "work_order__wo_no",
        "work_order__sales_order__order_no",
        "work_order__sales_order__delivery_date",
    )
    if workshop_filter:
        qs = qs.filter(workshop=workshop_filter)
    rows = []
    for r in qs.order_by("dispatch_no"):
        first = r["red_reason_by__first_name"] or ""
        last = r["red_reason_by__last_name"] or ""
        by_name = (first + last).strip() or r["red_reason_by__username"]
        rows.append({
            "dispatch_no": r["dispatch_no"],
            "status": r["status"],
            "released_at": r["released_at"],
            "workshop": r["workshop"],
            "toc_priority": r["toc_priority"],
            "toc_priority_applied_at": r["toc_priority_applied_at"],
            "red_reason": r["red_reason"],
            "red_reason_note": r["red_reason_note"],
            "red_reason_by_name": by_name,
            "red_reason_at": r["red_reason_at"],
            "work_order_no": r["work_order__wo_no"],
            "sales_order_no": r["work_order__sales_order__order_no"],
            "due_date": r["work_order__sales_order__delivery_date"],
        })
    return rows


def build_payload(workshop_filter=None, now=None):
    """组装响应体（now 可注入，供测试固定时刻）。"""
    now = now or timezone.now()
    records = _load_dispatches(workshop_filter)
    result = evaluate(records, now)
    # 读回：当前已写回的 toc_priority 是否等于本次算出的 priority_rank。
    # 不一致（NULL / 人工手调 / 序位随新数据漂移）如实标 False，不替用户"算成一致"。
    for row in result["rows"]:
        row["toc_priority_matches_rank"] = (
            row["toc_priority"] is not None
            and row["toc_priority"] == row["priority_rank"])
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


def _fail(message, code="bad_request", status_code=400):
    """业务错误统一信封（与 mes/toc_constraint_api.py 的 _fail 同形）。"""
    return Response({"code": code, "message": message, "data": None,
                     "detail": message}, status=status_code)


def _can_apply(user):
    """能否写回派工排序：沿用项目现有写权限判据。

    · 超管直通；
    · 其余要求 `mes.change_dispatchlist` —— 与 mes 派工单写入口
      （receipt_views / 报工/补扣动作）同一把钥匙，不另造角色名单；
    · 只读角色即使被错授了这个权限，也会先被 DenyReadonlyRoleWrites 在权限层拦下。
    写回只作用于当前账号可见车间内的派工单（scoped 收口），所以车间主任
    只能改自己车间的排序，不会越权改别车间。
    """
    if not (user and getattr(user, "is_authenticated", False)):
        return False
    if user.is_superuser:
        return True
    if user.has_perm("mes.change_dispatchlist"):
        return True
    # 兜底：角色声明里带 change_dispatchlist（dashboard/roles.py 的 ROLES）也算有资格。
    # 为什么不只认 has_perm：新环境/测试里若还没跑 sync_roles，Group 存在但权限行
    # 尚未同步，has_perm 会把「车间主任/计划员」误判成无权；而 ROLES 是角色权限的
    # 代码声明源，与 sync_roles 写入的是同一份清单（不会放过只读角色：
    # 它们既没有 change_dispatchlist，也先被 DenyReadonlyRoleWrites 拦掉）。
    from dashboard.roles import ROLES

    for name in user.groups.values_list("name", flat=True):
        cfg = ROLES.get(name) or {}
        if "change_dispatchlist" in (cfg.get("perms") or []):
            return True
    return False


def apply_priority(workshop_filter=None, now=None):
    """把当前范围内算出的 priority_rank 写回 DispatchList.toc_priority。

    只更新「被计入」的行（payload['rows']）；未计入（已完工 / 未放行 / 缺交期）
    的行不读不写不改（原因见文件头「写回」）。幂等：值已等于本次 rank 的行
    不重写、不计入 written。全部写在同一个事务里，并锁住目标行（select_for_update）。
    返回响应体 dict（含 counted / written / unchanged / excluded_untouched / rows）。
    """
    now = now or timezone.now()
    payload = build_payload(workshop_filter=workshop_filter, now=now)
    rows = payload["rows"]
    results = []
    written = 0
    unchanged = 0
    missing = 0

    with transaction.atomic():
        existing = {
            d.dispatch_no: d
            for d in (DispatchList.objects.select_for_update()
                      .filter(dispatch_no__in=[r["dispatch_no"] for r in rows]))
        }
        to_update = []
        for row in rows:
            rank = row["priority_rank"]
            obj = existing.get(row["dispatch_no"])
            if obj is None:
                # 评估与写回之间被并发删掉：不建行、不报错，如实记 missing。
                missing += 1
                results.append({
                    "dispatch_no": row["dispatch_no"],
                    "priority_rank": rank,
                    "previous_toc_priority": None,
                    "toc_priority": None,
                    "changed": False,
                    "missing": True,
                })
                continue
            previous = obj.toc_priority
            changed = previous != rank
            if changed:
                obj.toc_priority = rank
                obj.toc_priority_applied_at = now
                to_update.append(obj)
                written += 1
            else:
                # 值已一致：不重写（也不刷新 applied_at，保持"上次真正写入"的时刻）
                unchanged += 1
            results.append({
                "dispatch_no": row["dispatch_no"],
                "priority_rank": rank,
                "previous_toc_priority": previous,
                "toc_priority": rank,
                "changed": changed,
            })
        if to_update:
            DispatchList.objects.bulk_update(
                to_update, ["toc_priority", "toc_priority_applied_at"])

    excluded_untouched = payload["summary"]["excluded_total"]
    message = (
        f"本次计入 {len(rows)} 张派工单：写入 {written} 张，"
        f"已是该序位无需改动 {unchanged} 张；"
        f"另有 {excluded_untouched} 张未计入，保留原排序不动")
    return {
        "as_of": _iso(now),
        "applied_at": _iso(now),
        "scope": payload["meta"]["scope"],
        "counted": len(rows),
        "written": written,
        "unchanged": unchanged,
        "missing": missing,
        "excluded_untouched": excluded_untouched,
        "message": message,
        "rows": results,
    }


def _apply_workshop(request):
    """apply 的范围参数：JSON body 的 workshop 优先，其次 ?workshop=。"""
    body = request.data if isinstance(request.data, dict) else {}
    raw = body.get("workshop")
    if raw in (None, ""):
        raw = request.query_params.get("workshop")
    if raw is None:
        return None
    shop = str(raw).strip()
    return shop or None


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


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def toc_buffer_apply(request):
    """POST /api/v1/dashboard/toc-buffer/apply[/] —— 优先序写回派工排序。

    权限：DenyReadonlyRoleWrites 先拦只读角色；再要求超管或
    `mes.change_dispatchlist`，否则 403 `apply_forbidden`（不写任何行）。
    范围：body/query 的 workshop 必须是当前账号可见车间，否则 403
    `workshop_not_visible`；未知车间码 → 400 `unknown_workshop`。
    语义与幂等见文件头「写回」；返回里 `written` 是本次真正改动的条数。
    """
    if not _can_apply(request.user):
        return _fail(
            "当前账号没有写回派工排序的权限（需要派工单写权限），只读角色不能执行写操作",
            code="apply_forbidden", status_code=403)
    shop = _apply_workshop(request)
    if shop and shop not in dict(Workshop.choices):
        return _fail(f"未知车间：{shop}", code="unknown_workshop", status_code=400)
    shops = visible_workshops()
    if shop and shops is not None and shop not in set(shops):
        return _fail(f"你看不到车间 {shop} 的数据",
                     code="workshop_not_visible", status_code=403)
    return Response(apply_priority(workshop_filter=shop))
