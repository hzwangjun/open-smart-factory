"""TOC 绳 A1 · 交期锚放行（S-DBR 的「不得提前放行」）—— 纯计算 + 只读检查。

依据
====
`docs/toc_product_roadmap.md` §3 M3「绳 A1 · 交期锚」/ §9.5 / §9.6（CM 投放纪律）；
`docs/toc_metrics_framework.md` §0（不知道就是不知道、不编数）。

口径
====
- **放行日（最早可放行时刻） = 承诺交期 − PB**。
  承诺交期取 `DispatchList.work_order → WorkOrder.sales_order →
  SalesOrder.delivery_date`，按交付日期**当日结束**折算为时刻（次日 00:00，
  当前时区）—— 与 `dashboard/toc_buffer.py::due_at_for` 同一口径。
  （M2a 的 PB 是「交期 − 放行时刻」的事后实际值；绳 A1 是放行**前**的阈值，
  不能复用那一个数，所以阈值单独存在 `mes.models.TocPbParameter`。）
- PB 来源优先级：**工单路线有参数 → 用它；无 → 全局默认；两者都无 → 没配**。
  `pb_missing` 时**不提示也不拦**（不能假装有阈值）。
- 首版**只提示不硬拦**：`DispatchList.assign()` 照常写 `released_at` 并成功返回；
  提前量超过阈值时只附一条 `warning`（给人看的话，不含字段名），不拦派工。
- 提示阈（规划 §3 M3）：**提前量 > PB 的 20%** 才提示（严格 `>`）。
  `early` / `early_hours` 仍如实标（早于放行日就是 early），
  但 20% 以内的提前量是正常波动、`warning` 为 null（`note` 写明提示阈）。
- 不持久化：warning 只随 assign 响应返回，不落库不记表（等主管红黄单看板再做）。
"""

from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

#: 提示阈：提前量 > PB 的 20% 才提示（规划 §3 M3；严格大于，恰好 20% 不提示）
EARLY_WARNING_RATIO = 0.2


def _coerce_due_date(value):
    """把交付日期归一成 ``date``（None / 不可解析 → None）。

    库里是 DateField，正常读出来就是 date；但测试夹具与部分写路径会把
    ISO 字符串直接赋在内存对象上（未回库刷新），不归一就会在 assign()
    里抛 AttributeError —— 那会破坏「assign 不被绳 A1 搞坏」的承诺。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def due_at_for(due_date):
    """承诺交期截止时刻 = 交付日期当日结束（次日 00:00，当前时区）。

    与 `dashboard/toc_buffer.py::due_at_for` 同一口径（两处各自实现是因为
    mes 是业务层、不应反向依赖 dashboard；tests_rope_a1 有一条对拍测试）。
    """
    tz = timezone.get_current_timezone()
    naive = datetime.combine(due_date + timedelta(days=1), time.min)
    return timezone.make_aware(naive, tz)


def _iso(dt):
    """本地时区 ISO 字符串（与 toc_buffer._iso 同形）。"""
    if dt is None:
        return None
    return timezone.localtime(dt).isoformat(timespec="seconds")


def resolve_pb(route_id):
    """取 PB 参数：路线优先 → 全局默认 → (None, None)。

    返回 ``(param, source)``，source ∈ {"route", "global", None}。
    **查不到就返回 None，绝不补一个默认值**（没有数据 = 绳 A1 未生效）。
    """
    from mes.models import TocPbParameter

    if not route_id:
        cond = Q(is_global=True)
    else:
        cond = Q(is_global=True) | Q(route_id=route_id)
    params = list(TocPbParameter.objects.filter(cond))
    route_param = next(
        (p for p in params if p.route_id and p.route_id == route_id), None)
    if route_param is not None:
        return route_param, "route"
    global_param = next((p for p in params if p.is_global), None)
    if global_param is not None:
        return global_param, "global"
    return None, None


def evaluate_dispatch(dispatch, release_at=None):
    """给一张派工单算绳 A1 检查结果（只读、不写库、不抛业务异常）。

    :param release_at: 用来比较的"放行时刻"。默认取 ``dispatch.released_at``；
        还没放行的单传当前时刻 = "如果现在就确认派工"的试算。
        已放行的单由 ``assign()`` 传入刚写入的 ``released_at``，保证与落库同刻。

    返回 dict（一律包含全部键，缺数据用 None，不编 0）：
      policy / enforced / status / warning / note /
      released_at / due_date / due_at / earliest_release_at /
      pb_hours / pb_source / early / early_hours / early_ratio_of_pb /
      warning_threshold_ratio
    """
    if release_at is None:
        release_at = dispatch.released_at

    work_order = dispatch.work_order
    route_id = getattr(work_order, "route_id", None)
    param, pb_source = resolve_pb(route_id)
    due_date = _coerce_due_date(getattr(work_order.sales_order, "delivery_date", None))

    result = {
        "policy": "warn_only",
        "enforced": False,
        "status": None,
        "warning": None,
        "note": None,
        "released_at": _iso(release_at),
        "due_date": due_date.isoformat() if due_date else None,
        "due_at": None,
        "earliest_release_at": None,
        "pb_hours": round(float(param.pb_hours), 2) if param else None,
        "pb_source": pb_source,
        "early": False,
        "early_hours": None,
        "early_ratio_of_pb": None,
        "warning_threshold_ratio": EARLY_WARNING_RATIO,
    }

    if release_at is None:
        # 没有任何比较基准（既没放行过、调用方也没给试算时刻）：不判断。
        result["status"] = "no_release_time"
        result["note"] = "没有放行时刻，无法判断是否提前放行。"
        return result

    if due_date is None:
        result["status"] = "no_due_date"
        result["note"] = "所属销售订单缺承诺交期，算不出放行日（不提示、不拦截）。"
        return result

    due_at = due_at_for(due_date)
    result["due_at"] = _iso(due_at)

    if param is None:
        result["status"] = "pb_missing"
        result["note"] = "该路线与全局均未配置 PB 参数，绳 A1 未生效（不提示、不拦截）。"
        return result

    pb_hours = float(param.pb_hours)
    earliest = due_at - timedelta(hours=pb_hours)
    early_seconds = (earliest - release_at).total_seconds()
    result["earliest_release_at"] = _iso(earliest)
    threshold_text = "提示阈：提前量 > PB 的 20%。"

    if early_seconds > 0:
        early_hours = early_seconds / 3600.0
        ratio = early_hours / pb_hours
        result["status"] = "early_release"
        result["early"] = True
        result["early_hours"] = round(early_hours, 2)
        result["early_ratio_of_pb"] = round(ratio, 4)
        if ratio > EARLY_WARNING_RATIO:
            earliest_text = timezone.localtime(earliest).strftime("%Y-%m-%d %H:%M")
            result["warning"] = (
                f"本次确认派工比交期锚放行日早 {early_hours:.1f} 小时"
                f"（最早可放行时刻 {earliest_text}）。"
                f"提前放行会把缓冲变成在制。")
            result["note"] = threshold_text
        else:
            # 20% 以内的提前量是正常波动，不提示；early 仍如实标 True。
            result["note"] = (
                "早于放行日，但提前量未超过 PB 的 20%，不提示。" + threshold_text)
    else:
        result["status"] = "not_early"
        result["note"] = "未早于放行日。" + threshold_text
    return result
