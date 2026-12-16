"""TOC 绳 A2 · 负荷锚（S-DBR 三支柱之 LM）—— 如实空态占位接口（P2）。

依据
====
`docs/toc_product_roadmap.md` §3 绳 A2「负荷锚」/ §9.6（三支柱对齐：A1 今日可做，
A2 与 M1/PL 同批 P2）/ §9.7；`docs/toc_metrics_framework.md` §0（不知道就是不知道，
不编数）。首期裁定：「定义先于数据补齐」「口径不成立不硬上」。

公式（照抄规划 §3 绳 A2，**不另造**）
====================================
    a = 1/2（S-DBR 规范固定约定：CCR 居中，放行 −½PB、交期 +½PB；a 不是依赖点）
    投料日     = PL 末端日 − a × PB
    承诺交期   = PL 末端日 + (1 − a) × PB
    PL         = 所有已承诺订单在 CCR（产能约束资源）上的工时之和
    PL 超限（触及 CCR 可用产能，扣保留产能）→ **只把新单承诺交期往后报，不加投料**
    投料闭环：放行时刻按「投料日」比较；承诺交期按「PL 末端日 +（1−a）×PB」报。

为什么当前算不了（不是代码没写，是前提数据不成立）
==================================================
1. **CCR 识别（M1）**：`TocConstraint.is_primary=True` 当前 count=0 —— 没有由人确认的
   主约束，不知道 CCR 是谁。CCR 识别本身允许四类对象（机台/工位/班组/规则），
   但后面两项对「非排产资源」仍算不出工时。
2. **每单 CCR 工时**：需要「工序 → 是否经过 CCR、在 CCR 上耗多少工时」的映射。
   当前 `ProcessStep.default_machine` 0/32（工序→机台映射未建），工作中心也
   没有到主约束对象的机台外键；即使 `std_rate` 大多有值，也算不出「每张单在
   CCR 上占多少小时」，自然累不出 PL（所有已承诺订单在 CCR 上的工时之和）。
3. **CCR 日历**：`WorkCalendar` 表只存例外（当前 0 条，默认班制在
   `settings.WORK_CALENDAR`），没有「CCR 可用产能日历」（扣除保留产能、检修/换型
   损失后的逐日可用小时），即使拿到 PL 工时也算不出「PL 末端日」。

⚠ 明确不做的事
--------------
- **不**用主约束的 `operation` / 同车间派工单 / 标准节拍去近似 CCR 工时或 PL 末端日；
  规划明确「文献里没有不依赖 CCR 的 A2 简化写法」，近似得到的数字会被当成交期承诺。
- **不**在 `available=false` 时给任何计算值（PL 末端日 / 投料日 / 承诺交期一律
  `result=null`）；有主约束时只把已确认的档案参数与公式吐出来。
- 将来接数据时：按上面公式实现 `pl_end_date` → `release_date` / `promised_due_date`，
  并同步补 `docs/toc_product_roadmap.md` 与测试；本接口的 `required` 三项全
  `present=true` 前 `available` 必须保持 false。
"""

from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.scope import scoped, visible_workshops
from dashboard.toc_constraint_buffer import constraint_snapshot
from mdm.models import ProcessStep, WorkCalendar
from mes.models import TocConstraint

#: S-DBR 规范固定约定：CCR 居中，a = 1/2（规划 §3 绳 A2）
A_DEFAULT = 0.5

FORMULA = (
    "投料日 = PL 末端日 − a×PB；承诺交期 = PL 末端日 + (1−a)×PB；"
    "a 默认 1/2（规范固定约定，CCR 居中）；"
    "PL = 所有已承诺订单在 CCR 上的工时之和（按 CCR 日历推到末端日）；"
    "PL 超限只改交期承诺（把新单承诺交期往后报），不加投料"
)


def _iso(dt):
    return timezone.localtime(dt).isoformat(timespec="seconds") if dt else None


def _upstream_counts():
    """动态探测当前前提数据现状（只用于如实说明缺什么，不参与任何计算）。"""
    steps = ProcessStep.objects.all()
    total_steps = steps.count()
    return {
        "steps_total": total_steps,
        "steps_default_machine": steps.filter(default_machine__isnull=False).count(),
        "steps_operation": steps.filter(operation__isnull=False).count(),
        "calendar_exceptions": WorkCalendar.objects.count(),
    }


def build_payload(workshop_filter=None, now=None):
    """组装响应体：`available` 恒为 false（前提不成立时不产出任何数字）。"""
    now = now or timezone.now()
    shops = visible_workshops()
    qc = scoped(TocConstraint, "workshop", shared=False)
    if workshop_filter:
        qc = qc.filter(workshop=workshop_filter)
    primary = qc.filter(is_primary=True).order_by("pk").first()
    primary_snapshot = constraint_snapshot(primary, now) if primary is not None else None

    counts = _upstream_counts()
    steps_total = counts["steps_total"]
    mapped = counts["steps_default_machine"]
    cal = counts["calendar_exceptions"]

    missing = []
    if primary is None:
        missing.append("CCR 识别（尚无主约束档案）")
    missing.append(
        f"每单 CCR 工时（ProcessStep.default_machine 映射 {mapped}/{steps_total}，"
        "无主约束对象↔工序映射）")
    missing.append(
        f"CCR 日历（WorkCalendar 例外 {cal} 条，未建 CCR 可用产能日历）")

    required = [
        {
            "key": "ccr_identification",
            "label": "CCR 识别（M1 主约束 / 约束工序）",
            "present": primary is not None,
            "note": (
                f"已有主约束档案 #{primary.id}：{primary.object_type}:{primary.object_ref}"
                f"（{primary.workshop}）" if primary is not None else
                "尚无主约束档案（TocConstraint.is_primary=True 为空）：CCR 未认定，"
                "不知道以哪个资源为负荷锚的基准"),
        },
        {
            "key": "ccr_hours_per_order",
            "label": "每单 CCR 工时（工序→CCR 映射 + 节拍）",
            "present": False,
            "note": (
                f"ProcessStep 共 {steps_total} 条：default_machine 已填 {mapped} 条、"
                f"operation 已填 {counts['steps_operation']} 条；没有「主约束对象 ↔ 工序」"
                "的映射，算不出每单在 CCR 上的工时（不用 operation 或同车间派工单近似）"),
        },
        {
            "key": "ccr_calendar",
            "label": "CCR 日历（扣除保留产能后的 CCR 可用产能日历）",
            "present": False,
            "note": (
                f"WorkCalendar 例外记录 {cal} 条；默认班制（settings.WORK_CALENDAR）"
                "不是 CCR 可用产能日历（未扣保留产能与约束损失），算不出 PL 末端日"),
        },
    ]

    if primary is None:
        reason = ("依赖 CCR 识别 + 每单 CCR 工时 + CCR 日历；当前缺："
                  + "、".join(missing) + "；不计算 PL 末端日 / 投料日 / 承诺交期，不编数")
    else:
        reason = ("依赖 CCR 识别 + 每单 CCR 工时 + CCR 日历；当前缺："
                  + "、".join(missing)
                  + "；a=1/2 不是依赖点，缺的是 PL 末端日；"
                    "不计算 PL 末端日 / 投料日 / 承诺交期，不编数")

    return {
        "as_of": _iso(now),
        "available": False,
        "reason": reason,
        "required": required,
        "a_default": A_DEFAULT,
        "formula": FORMULA,
        "source": "none",
        # 有主约束时只吐已确认的档案参数（不推导任何日期/工时）
        "primary_constraint": primary_snapshot,
        "parameters": {
            "a": A_DEFAULT,
            "a_basis": (
                "S-DBR 规范固定约定：CCR 居中取 a=1/2（投料 −½PB、承诺交期 +½PB）；"
                "a 不是依赖点，不需要知道 CCR 实际位置"),
            "pb_basis": (
                "按单 PB 沿用 M2a / TocPbParameter 口径；绳 A2 自身不另造 PB 参数，"
                "当前不输出 PB 值"),
        },
        "result": None,
        "result_note": (
            "available=false：不产出 PL 末端日 / 投料日 / 承诺交期（不拿主约束的 "
            "operation 或其他代理近似，口径不成立不硬上）"),
        "scope": {
            "workshop": workshop_filter,
            "scope_full": shops is None,
            "is_filtered": workshop_filter is not None,
        },
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def toc_rope_a2(request):
    """GET /api/v1/dashboard/toc-rope-a2[?workshop=...]（只读，恒 available=false）。"""
    shop = request.query_params.get("workshop") or None
    shops = visible_workshops()
    if shop and shops is not None and shop not in set(shops):
        return Response(
            {"code": "workshop_not_visible",
             "detail": f"你看不到车间 {shop} 的数据"}, status=403)
    return Response(build_payload(workshop_filter=shop))
