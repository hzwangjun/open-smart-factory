"""质检的"生效边界"—— 上下线判据的唯一一份实现。

## 背景（用户 2026-10-31 的决定）

质检方案是后上线的，历史单据不可能事后补录质检。所以必须有"生效边界"。
用户拍板：

  1. **上线日 = 2026-10-31**；
  2. 判据按**工单开工日**：开工日 ≥ 上线日的单才做质检；
  3. 上线前开工的历史单**打上「豁免质检」标记**（落库，不是每次现算）；
  4. 配置存 `common.SystemSetting`（键值表），入口在质量管理页面上。

## 为什么"打标记"而不是"每次按日期现算"

现算的话，判据散落在门禁、待检清单、完工、报表四处 —— 每处漏一处就是
一次"历史单又被要求补质检"（本项目的经典病：两处各算一遍必走偏）。
落库成一个布尔位之后：

  · 门禁只看 `WorkOrder.qc_exempt`（一次判断，四处同源）；
  · 这个位**可审计**：谁在什么时候因为什么被豁免，行上有字段可查；
  · 用户要"取消豁免"（比如某张历史单其实还要检），改一个字段即可，
    不需要去改日期再祈祷所有路径都重新算对。

## 为什么开工日的回落顺序是 actual_start → plan_start → created_at

实测 88 张工单：`actual_start` 只有 32 张有值（78% 的派工单没开工时间），
`plan_start` 有 80 张。所以不能只认 actual_start —— 那会把一半历史单
判成"没开工"从而**永远不参与质检**（比误豁免更难发现）。
三级回落每一级都有明确含义：

  · actual_start —— 真开工（最准）；
  · plan_start   —— 计划开工（没填实际时，它代表"这活安排在什么时候"）；
  · created_at   —— 建单时间（兜底：单都建了，不可能比这更晚开工）。
"""

from datetime import date, datetime

from django.utils import timezone

from common.models import get_setting, set_setting
from mes.models import WorkOrder

# 配置键：必须带模块前缀（见 common/models.py::SystemSetting 的注释）
GO_LIVE_KEY = "mes.qc_go_live_date"
GO_LIVE_LABEL = "质检执行上线日"
GO_LIVE_REMARK = "该日之前开工的工单视为历史单，不参与质检门禁（不追溯）"

# 打标记时写进 `qc_exempt_reason` 的原因（同一句话，便于日后审计筛选）
EXEMPT_REASON_TPL = "质检上线（{go_live}）前开工，历史单不追溯"


def parse_date(raw):
    """把 ``"2026-10-31"``（或 date）解析成 date；解析不了抛 ValueError。

    ⚠ 不静默返回 None：前端传了错格式却"看起来保存成功"，
    会让上线日变成"没配"→ 判据退回默认 → 历史单又被要求质检。
    """
    if raw in (None, ""):
        return None
    if isinstance(raw, datetime):
        return timezone.localtime(raw).date() if timezone.is_aware(raw) else raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"日期格式必须是 YYYY-MM-DD，收到：{text}")


def go_live_date():
    """当前配置的上线日；没配返回 ``None``（= 不启用边界，行为同上线前）。"""
    raw = get_setting(GO_LIVE_KEY)
    return parse_date(raw) if raw else None


def set_go_live_date(value, user=None):
    """写上线日。传 ``None``/空串 = 取消配置（不建议，但允许）。"""
    d = parse_date(value)
    return set_setting(GO_LIVE_KEY,
                       d.isoformat() if d else "",
                       user=user,
                       label=GO_LIVE_LABEL,
                       remark=GO_LIVE_REMARK)


def wo_start_date(wo):
    """工单的"开工日"（本地日期）。三级回落，见模块头注释。

    一律返回 date（不是 datetime）：判据是"哪一天开工"，带上时分秒会让
    "上线日当天上午开工"和"上线日当天下午开工"出现两种结论，
    而现场理解不了这种差别。
    """
    for value in (wo.actual_start, wo.plan_start, wo.created_at):
        if not value:
            continue
        if isinstance(value, datetime) and timezone.is_aware(value):
            return timezone.localtime(value).date()
        return value.date() if isinstance(value, datetime) else value
    return None


def history_qs(go_live=None):
    """上线前开工的工单（= 应该被豁免的那批）。

    只有 ``go_live`` 有值才有意义：没配上线日时返回空集
    （不能"没配就全都豁免"，那会让质检永远不生效）。
    """
    go_live = go_live or go_live_date()
    if not go_live:
        return WorkOrder.objects.none()
    ids = [wo.pk for wo in WorkOrder.objects.only(
        "pk", "actual_start", "plan_start", "created_at")
        if (wo_start_date(wo) or date.min) < go_live]
    return WorkOrder.objects.filter(pk__in=ids)


def preview(go_live=None, limit=20):
    """只读预演：会豁免多少张、其中多少已经标过、抽样名单。

    为什么要预览：这是**批量改数据**（一次可能几十张单）。没有预览的
    批量操作，用户只能"点完再看结果"，而结果错了已经没有撤销按钮。
    """
    go_live = go_live or go_live_date()
    qs = history_qs(go_live)
    total = qs.count()
    already = qs.filter(qc_exempt=True).count()
    rows = [{"id": wo.pk, "wo_no": wo.wo_no,
             "status": wo.status,
             # 中文状态一起给：前端直接显示，不用自己维护一份 code→中文 的映射
             # （那份表一定会和后端漂移，本项目为此在别处留过"状态显示成 running"的坑）。
             "status_display": wo.get_status_display(),
             "start": (wo_start_date(wo) or date.min).isoformat(),
             "qc_exempt": wo.qc_exempt}
            for wo in qs.order_by("id")[:limit]]
    return {
        "go_live": go_live.isoformat() if go_live else None,
        "total": total,                 # 上线前开工的单总数
        "already": already,             # 其中已标过豁免
        "would_change": total - already,
        "sample": rows,
    }


def apply(go_live=None, user=None, reason=""):
    """执行：给上线前开工的单打「豁免质检」标记（**幂等**）。

    幂等很重要：这个按钮会被反复点（改完上线日再点一次、补录了几张历史单
    再点一次）。第二次执行必须是 0 条变更，而不是把已经有原因的行
    再覆盖一遍（覆盖会丢掉人工写的原因）。
    """
    go_live = go_live or go_live_date()
    if not go_live:
        raise ValueError("还没有配置质检上线日，无法判断哪些是历史单")
    qs = history_qs(go_live).filter(qc_exempt=False)
    text = reason or EXEMPT_REASON_TPL.format(go_live=go_live.isoformat())
    changed = 0
    for wo in qs:
        wo.qc_exempt = True
        wo.qc_exempt_reason = text[:120]
        if user is not None and getattr(user, "pk", None):
            wo.updated_by = user
        wo.save(update_fields=["qc_exempt", "qc_exempt_reason",
                               "updated_by", "updated_at"])
        changed += 1
    return {"go_live": go_live.isoformat(), "exempted": changed,
            "reason": text}


def clear_exempt():
    """取消全部豁免标记（回滚用）。

    为什么不给"按单取消"的接口：单张取消走后台/工单编辑即可（字段就在行上）。
    这个函数只服务"整批重来"这种运维场景。
    """
    qs = WorkOrder.objects.filter(qc_exempt=True)
    n = qs.count()
    qs.update(qc_exempt=False, qc_exempt_reason="")
    return n
