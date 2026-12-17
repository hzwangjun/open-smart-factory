r"""生产大屏聚合：`GET /api/v1/dashboard/production-screen`。

## 这个模块的唯一依据
`docs/kpi_api_contract.md`（字段名已冻结）。本文件里的每个
字段名、每个判定阈值都照契约抄，**不自行发挥**；契约没写的字段一律不出。

## 为什么是"一个端点 + 一次算完"
首屏 4 张卡 + 明细区共 9 个指标块，它们的 `as_of` 必须**是同一刻** ——
K9 是比值（首道 24h 完工量 ÷ 瓶颈 24h 产出），分子分母来自两次请求就会算出
一个**根本不存在的比值**。所以：一个端点、一次取数、一个 `as_of`。

## SQL 预算：≤ 10 条（契约 §5）
本模块的取数分成 8 条 SQL（详见 `_load` 的编号注释），其余全部在内存里算
（median / argmax / 比值）。**禁止按行查库** —— 30 秒轮询下 N+1 会把数据库打满。

## 不落快照表（本期），但把切换阈值写在这里
契约 §5 给了三条**写死**的切换条件，任意一条成立就必须改成 5 分钟粒度快照表：
  ① `ReportRecord` 行数 > 5 万；或
  ② 本端点 P95 > 300ms；或
  ③ 同时在线看板 > 50 会话。
现在不做的理由：报工 10 条 / 派工 126 张，现查比维护快照便宜得多。
"""
import hashlib
import json
import time
from collections import Counter
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from common.dicts import dict_labels
from common.enums import Workshop
from common.models import MetricSnapshot
from common.scope import visible_workshops
# 屏 A 不再复用 ops_analytics._data_mode：它只看快照，而屏 A 的关键四个数来自
# 工单·派工·报工表（无 origin 列）。理由见下方 `_data_mode_ops` 的注释。
from mes.models import WorkOrder
from mdm.site_api import _etag_hit, _scope_tag

# ---- 契约里"写死"的参数（§4.3）----
WINDOW_HOURS = 24
CONFIG_VERSION = "exp-2026-10-19"
STALE_THRESHOLD_MINUTES = 60
# 业务规则 3：**连续 4 小时没有任何报工 = 中断**。这个数原本只存在于业务文档里，
# 接口从不曾下发，于是屏 A 那格只能在前端硬编码 240（违反 AC-X4"前端无魔法数字"）。
# 注意它与 STALE_THRESHOLD_MINUTES=60 是**两个不同用途**的门槛，不是笔误：
#   60  = 接口层/监控看的"这数据有点旧了"（freshness.stale）；
#   240 = 业务层判定"报工中断"（规格 §5.3 明确：界面只认 240，stale 不进 UI 判断）。
INTERRUPT_THRESHOLD_MINUTES = 240
K5_MEDIAN_MULTIPLE = 2.5
K9_TARGET_MAX = 1.2
K1_SAMPLE_MIN_REPORTS = 20
K3_SAMPLE_MIN_DISPATCH = 20
K5_SAMPLE_MIN_PROCESSES = 3
K9_SAMPLE_MIN_REPORTS = 10
K10_SAMPLE_MIN_REPORTS = 10
BLOCK_TIMEOUT_MS = 800

# K2 出参 `by_status` 的三个键（契约 CHG-01）。与 mes.models.WoStatus 的非 done 三态
# 一一对应 —— `tests_production_screen.K2StatusBucketTests` 会拿 WoStatus 校验它，
# 将来加状态忘了改这里会红，而不是让前端收到一个缺键的对象。
K2_OPEN_STATUSES = ("not_started", "running", "paused")

# 未完成的派工单（WIP 的口径）：契约 §3.3 K8 原文
OPEN_DISPATCH_STATUSES = ("assigned", "running", "paused")

# ==================== TOC 段（首期降级口径）====================
# 依据：`docs/toc_metrics_framework.md` §8/§9/§10（业务侧裁定，**不可推翻**）。
# 首期不上负荷率：工序→机台映射 0/31 全空，且即使补齐、分母若仍取
# 「机台池台数×制度小时」实测只有个位数（§8.1「量级不成立」）。
# 所以这一段只出**队列视图**与**主数据缺口清单**，不出任何约束判定。
TOC_DECLARATION = ("当前队列视图仅供观察队列分布、"
                   "不可作为约束判定或加班决策依据。")
TOC_SUBTITLE = "队列与交付观察 · 瓶颈识别待负荷率口径补齐"
TOC_SUBTITLE_LONG_TERM = "约束理论 · 瓶颈与流动"
# A2/A3（§8.2）：口径标注与切换条件、禁用声明。三条缺一条该格不上屏。
TOC_METRIC_NOTE = "排队天数，非负荷率"
TOC_SWITCH_NOTE = "负荷率口径待工序→机台映射补齐后切换"
TOC_USAGE_NOTE = "不可作为改善立项或加班决策依据"

# W1a：近 7 日该工序报工中带机台归属的条数占比 ≥ 80%（§10.1）
TOC_W1_COVERAGE_MIN = 0.8
# W2：近 7 日报工 ≥ 5 条（§9.1，与 §1.1 样本门槛一致）
TOC_W2_MIN_REPORTS = 5
# 样本量分级（§10.4）：≥10 正常 / 5~9 样本偏少 / <5 不出排名
TOC_RANK_MIN = 10
TOC_FEW_MIN = 5

# 人工工位（规则 46 白名单的反面）：**剔除出排名表、单独成区**，
# 禁止用角标代替剔除 —— 排名位置本身就是结论（§8.3）。
# 判据取主数据而不是工序名（本项目已明令禁止按名字判断）：
#   · `ProcessStep.operation` 指向工序类型 `QC`（质检入库）；或
#   · `ProcessStep.work_center` 指向包装台类工作中心（机台池里一台都没有）。
# ⚠ 2026-12-16 前 `operation` 0/31 全空，实际生效的是 work_center 这一条；
#   `mdm/0053_nonwoven_demo_routes` 之后 32/32 都已挂上 operation（QC），
#   两条并集自动生效 —— 保留 work_center 这条兼容未挂 operation 的路线/旧数据。
TOC_MANUAL_OPERATION_CODES = ("QC",)
TOC_MANUAL_WORK_CENTER_CODES = ("PACK", "WC-卷筒包装台")

# 规则 47（非独立产能单元不得单独排位，§9.1）：原排除名单为「提手(HANDLE)」。
# 2026-12-16 业务裁定：提手是制布产出的半成品经一道**独立的分切工序**得到的
# 卷料，提手在制袋工序使用 —— 分切是独立产能单元，不属于「原位流转、不占
# 独立产能」，故移除该排除名单与对应未纳入分组（原主数据见
# `mdm/migrations/0052_operation_handle_to_split.py`）。

# 状态机 → 前端标签（规则 51：标签随内容状态切换，不与版位绑定）
TOC_STATE_LABELS = {
    "ranked": "排队最长",
    "few_samples": "排队最长·样本偏少",
    "insufficient": "队列视图·样本不足",
    "interrupted": "队列视图·数据中断",
}

# 未纳入清单的分组定义（§10.2 S1/S2：按原因分组 + 责任人）。
# `reason` 是给人看的文案（会上屏），`owner` 是行动对象 —— 这格的产出是行动不是观察。
TOC_EXCLUDED_GROUPS = (
    ("no_real_route", "首期无真实路线数据", "工艺"),
    ("no_std_rate", "缺节拍", "工艺"),
    ("few_reports", "样本不足", "计划"),
    ("no_machine", "缺机台归属", "设备"),
)
# 数据中断时（§10.5）：W2 失败**不能**报「样本不足·计划」——
# 全厂没报工时所有工序都不满足 W2，报「样本不足」会把「没人录入」
# 误报成「工序没配好」，把工艺和设备叫去补一堆不需要补的主数据。
TOC_INTERRUPTED_FEW_REPORTS = ("样本不足·全厂报工中断", "生产部")



# ==================== 小工具 ====================
def _dec(v):
    return v if v is not None else Decimal("0")


def _q(v):
    """数量一律 string（契约 §3 通用约定：Decimal 不走 float，避免 0.1+0.2）。"""
    return f"{Decimal(str(v)):.3f}"


def _pct(num, den):
    """百分比：float 0–100；分母 0 → None（**不是 0**，也不是 inf）。"""
    if not den:
        return None
    return round(float(num) / float(den) * 100, 2)


def _median(values):
    """中位数（不是均值）。

    契约 §3.2 K5 坑③：均值会被单日冲量（比如某天补报 3 天的量）抬高，
    结果是**瓶颈被平滑掉** —— 屏幕显示"没有瓶颈"，而车间确实堵着。
    """
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    n = len(values)
    mid = n // 2
    if n % 2:
        return float(values[mid])
    return float((values[mid - 1] + values[mid]) / 2)


def _iso(dt):
    return timezone.localtime(dt).isoformat(timespec="seconds") if dt else None


def _unit_of(report_row):
    """报工单位，空串回落产品单位（契约 §3.2 K1 坑③）。

    不回落会怎样：`rr.unit=''` 会变成一行"空串单位"，
    界面上出现一个没有名字的单位行，而所有数量还都对 —— 没人会怀疑。
    """
    return report_row["unit"] or report_row["work_order__product__unit"] or ""


# ==================== 取数（8 条 SQL） ====================
def _load(now, start, day7_start, workshop_filter):
    """一次把所有需要的数据取回来，之后全在内存里算。

    返回 dict，键就是各块要用的原始行。**这里每多一条查询都要在契约的
    10 条预算里记账**，所以下面每个注释都标了序号。
    """
    from mes.models import DispatchList, QualityRecord, ReportRecord, WorkOrder
    from django.db.models import Exists, OuterRef
    from mdm.models import ProcessRoute, ProcessStep
    from common.scope import scoped

    from mes.scoping import scope_by_work_order, visible_work_orders

    # ① 工序表（id → 名称/车间/路线/序号）—— 同时用来推"每张路线的末道工序"
    #    TOC 段要的 std_rate / operation / work_center / route.code **顺带取**：
    #    values() 里多写几个字段不增加 SQL 条数（契约 §5 的 10 条预算按条数计）。
    #    ⚠ 不在这里做"operation 为空就回填"之类的事 —— 迁移不猜，补数是独立任务。
    # 既有工单可能引用停用路线，保留统计所需步骤，只限制可选路线。
    selectable = scoped(ProcessRoute, "product__workshop").filter(
        pk=OuterRef("route_id"), is_active=True)
    steps = list(ProcessStep.objects.annotate(selectable=Exists(selectable)).values(
        "id", "route_id", "route__code", "seq", "name", "workshop",
        "selectable", "route__name", "route__version",
        "route__product__code", "route__product__name",
        "std_rate", "operation_id", "operation__code", "operation__name",
        "work_center_id", "work_center__code", "work_center__name"))
    step_map = {s["id"]: s for s in steps}
    last_step_by_route = {}
    for s in sorted(steps, key=lambda x: (x["route_id"], -x["seq"])):
        last_step_by_route.setdefault(s["route_id"], s["id"])

    # ② 工单（K2/K3/K4 + 末道工序查找 + 产品单位回落）
    wo_qs = visible_work_orders().values(
        "id", "wo_no", "status", "plan_end", "route_id",
        "product__code", "product__unit")
    if workshop_filter:
        # 工单没有 workshop 字段（车间在派工单上）→ 用"它有这个车间的派工"来筛
        wo_qs = wo_qs.filter(dispatches__workshop=workshop_filter).distinct()
    wos = list(wo_qs)
    wo_map = {w["id"]: w for w in wos}
    last_step_of_wo = {w["id"]: last_step_by_route.get(w["route_id"])
                       for w in wos}

    # ③ 派工单 WIP 聚合（K8）：按 (工序, 车间, 单位) 分组
    #    用 F() 在数据库里算 plan_qty - done_qty，不把行拉回来逐条减。
    from django.db.models import Count, F, Sum

    wip_qs = (scoped(DispatchList, "workshop")
              .filter(status__in=OPEN_DISPATCH_STATUSES))
    if workshop_filter:
        wip_qs = wip_qs.filter(workshop=workshop_filter)
    # work_order_id 必须取出来：K4 的"工单归属哪个车间"要靠它去重，
    # 而且它在**同一条 SQL** 里，不会增加预算。
    wip_rows = list(wip_qs.values("step_id", "workshop", "work_order_id",
                                 "work_order__product__unit")
                    .annotate(wip=Sum(F("plan_qty") - F("done_qty")),
                              n=Count("id")))

    # ④ 窗口内报工（K1/K9/K10/K12 分子 + K3 判"24h 有没有报"）
    rep_qs = (scope_by_work_order(ReportRecord)
              .filter(reported_at__gte=start))
    if workshop_filter:
        rep_qs = rep_qs.filter(dispatch__workshop=workshop_filter)
    reports = list(rep_qs.values(
        "work_order_id", "dispatch_id", "dispatch__step_id", "unit",
        "qty", "good_qty", "scrap_qty", "reported_at",
        "work_order__product__unit", "work_order__product__code"))

    # ⑤ 近 7 日按 (工序 × 日) 的良品量（K5 的 RATE）
    rep7_qs = (scope_by_work_order(ReportRecord)
               .filter(reported_at__gte=day7_start,
                       dispatch__step_id__isnull=False))
    if workshop_filter:
        rep7_qs = rep7_qs.filter(dispatch__workshop=workshop_filter)
    from django.db.models.functions import TruncDate

    tz = timezone.get_current_timezone()
    # ⚠ 必须带 unit：K5 裁决为「按 (工序 × unit) 各自算排队天数」，
    # 跨单位相加等于把"万个"和"个"加在一起 —— D6 明令禁止的那种假数。
    rep7_rows = list(rep7_qs.annotate(day=TruncDate("reported_at", tzinfo=tz))
                     .values("dispatch__step_id", "day", "unit",
                             "work_order__product__unit")
                     .annotate(good=Sum("good_qty")))

    # ⑥ 质检（K12 分子）
    qc_qs = QualityRecord.objects.filter(inspected_at__gte=start)
    if workshop_filter:
        qc_qs = qc_qs.filter(dispatch__workshop=workshop_filter)
    qc_rows = list(qc_qs.values("work_order__product__code")
                   .annotate(checked=Sum("qty_checked")))

    # ⑦ 派工单总数 / 有机器数（meta.sample）
    disp_all = DispatchList.objects.all()
    if workshop_filter:
        disp_all = disp_all.filter(workshop=workshop_filter)
    disp_stats = disp_all.aggregate(
        total=Count("id"), with_machine=Count("machine_id"))

    # ⑧ 全库最近一次报工（freshness；**不限窗口**，否则窗口内没数据就变 null）
    from django.db.models import Max

    last_report_at = (scope_by_work_order(ReportRecord)
                      .aggregate(m=Max("reported_at"))["m"])

    # ⑨ TOC 白名单判据用：近 7 日**按工序**的报工条数 / 带机台归属条数 / 涉及机台数。
    #    W1a（归属覆盖率）、W1b（机台数 ≥1）、W2（样本 ≥5）三个判据全从这一条取，
    #    **不按行查库**（30 秒轮询下 N+1 会把库打满）。
    #    机台归属来自 `ReportRecord.dispatch.machine_id`（报工行本身没有机台列），
    #    所以"带机台归属"= 该报工的派工单挂到了机台。
    toc7_qs = (scope_by_work_order(ReportRecord)
               .filter(reported_at__gte=day7_start,
                       dispatch__step_id__isnull=False))
    if workshop_filter:
        toc7_qs = toc7_qs.filter(dispatch__workshop=workshop_filter)
    toc7_rows = list(toc7_qs.values("dispatch__step_id")
                     .annotate(n=Count("id"),
                               with_machine=Count("dispatch__machine_id"),
                               machines=Count("dispatch__machine_id",
                                              distinct=True)))

    return {
        "step_map": step_map,
        "wos": wos,
        "wo_map": wo_map,
        "last_step_of_wo": last_step_of_wo,
        "wip_rows": wip_rows,
        "reports": reports,
        "rep7_rows": rep7_rows,
        "qc_rows": qc_rows,
        "disp_stats": disp_stats,
        "last_report_at": last_report_at,
        "toc7_rows": toc7_rows,
    }


# ==================== 各指标块 ====================
def _counts_for_wo(rec, last_step_of_wo):
    """计入工单产出的判定 —— **直接调服务层同一个函数**（K1 与 K12 分母）。

    这是契约 §6 第 1 条：K1 / K12 都必须用 `counts_for_wo` 的口径，不新写一套。
    ⚠ 尤其 `dispatch.step_id IS NULL`（实测 36/126 = 28.6%）必须算入 ——
    写成"按 seq == max 过滤"会漏掉这三分之一，而且**越旧的数据越可能 step 空**，
    曲线上会显示"最近产量突然上升"，被解释成效率提高。
    """
    from mes.services import counts_for_wo_output

    return counts_for_wo_output(
        last_step_id=last_step_of_wo.get(rec["work_order_id"]),
        dispatch_step_id=rec["dispatch__step_id"],
        has_dispatch=bool(rec["dispatch_id"]))


def _k1(reports, last_step_of_wo, reports_in_window, unit_labels):
    by_unit = {}
    for rec in reports:
        if not _counts_for_wo(rec, last_step_of_wo):
            continue
        u = _unit_of(rec)
        row = by_unit.setdefault(u, {"unit": u, "good": Decimal("0"),
                                     "wos": set()})
        row["good"] += _dec(rec["good_qty"])
        row["wos"].add(rec["work_order_id"])

    rows = [{"unit": u, "unit_display": unit_labels.get(u, u),
             "good_qty": _q(v["good"]), "orders": len(v["wos"])}
            for u, v in sorted(by_unit.items())]
    sample_ok = reports_in_window >= K1_SAMPLE_MIN_REPORTS
    return {
        "kpi": "K1",
        "by_unit": rows,
        "has_data": bool(rows),
        "sample_ok": sample_ok,
        "reason": None if sample_ok else f"近 {WINDOW_HOURS}h 仅 {reports_in_window} 条报工，样本不足",
    }


def _k2(wos, now):
    """未完工却已过计划结束时间的工单（K2）。

    ## 为什么要按状态计数，而不只留一个总数（CHG-01）
    屏 A 红牌区要的是三个数：超期 37 / 其中**未开工** 15 / 在制 35。
    上一版拿 `status` 只做了"跳过 done"的过滤，然后就把它**丢掉**了 ——
    出参只有 `value=37`，那 15 张在接口里根本不存在，那一格只能显示「算不出」。
    现在用 `Counter` 按状态计数：明细列表和计数**同源累加**，
    所以 `value == sum(by_status.values())` 恒成立（守恒）。两处各自累加迟早会漂。

    ## 为什么 `by_status` 的三个键恒存在（0 也要下发）
    缺键会逼前端写 `by_status.running || 0` —— 那正是 C-004 禁止的
    "前端把后端算过的结论再算一遍"；而且 0 与"没有这个维度"在屏上长得一模一样。
    """
    overdue, no_plan_end = [], 0
    by_status = Counter()
    for w in wos:
        if w["status"] == "done":
            continue
        if not w["plan_end"]:
            # 没有承诺日期 ≠ 没延期，是"无法判断"（契约 §3.2 K2 坑）
            no_plan_end += 1
            continue
        if w["plan_end"] < now:
            # 计数与明细在**同一处**累加：这是"守恒"的实现位置，别拆成两个循环
            by_status[w["status"]] += 1
            overdue.append({
                "wo_no": w["wo_no"],
                "product_code": w["product__code"],
                "plan_end": _iso(w["plan_end"]),
                "overdue_hours": round(
                    (now - w["plan_end"]).total_seconds() / 3600, 2),
            })
    overdue.sort(key=lambda r: r["overdue_hours"], reverse=True)

    buckets = {s: by_status.get(s, 0) for s in K2_OPEN_STATUSES}
    # 兜底：将来 WoStatus 加了新态，宁可多出一个键，也不要让 sum(by_status) 悄悄少计
    for st, n in by_status.items():
        buckets.setdefault(st, n)

    return {
        "kpi": "K2",
        "value": len(overdue),
        "orders": overdue[:5],
        "orders_truncated": len(overdue) > 5,
        # 屏 A 红牌区"未开工且已超期"那一格；从同一个 Counter 取，不另算一遍
        "not_started_overdue": buckets["not_started"],
        "by_status": buckets,
        "excluded_no_plan_end": no_plan_end,
        "has_data": True,
        "sample_ok": True,
        "reason": None,
    }


def _k3(wos, reports, now, dispatch_total):
    """卡单：running 且近 24h 无报工。

    用**工单状态** running 而不是派工单状态（契约 §3.2 K3）：派工单 assigned
    也常有一堆，按它算会虚高。
    """
    reported_wo = {r["work_order_id"] for r in reports}
    stuck = [w for w in wos
             if w["status"] == "running" and w["id"] not in reported_wo]
    rows = [{"wo_no": w["wo_no"], "product_code": w["product__code"],
             # 从未报工 = null（契约：0 是"刚刚报过"，null 是"没开始"）
             "workshop": w.get("workshop"),
             "hours_since_last_report": None} for w in stuck]
    return {
        "kpi": "K3",
        "value": len(stuck),
        "orders": rows[:5],
        "orders_truncated": len(stuck) > 5,
        "has_data": True,
        "sample_ok": dispatch_total >= K3_SAMPLE_MIN_DISPATCH,
        "reason": None if dispatch_total >= K3_SAMPLE_MIN_DISPATCH
                  else f"派工单仅 {dispatch_total} 张，样本不足",
    }


def _k5(wip_rows, rep7_rows, step_map, unit_labels, now):
    """瓶颈：**按 (工序 × 单位) 分组**各自算排队天数。

    ## 为什么要按单位拆（2026-10-19 契约裁决）
    `WIP ÷ RATE` 里的两个数**都带物理单位**。把"万个"和"个"加在一起得到的
    RATE 是一个**物理上不存在的数**（D6 明令禁止），而算出来的 queue_days
    看起来完全正常 —— 这种错不会有任何症状。
    同一道工序出现两行（不同单位）不是脏数据：在 TOC 里它们本来就是
    两条不同的产能约束，各自会堵。

    ## 契约 §4.0 的一句话判据
    先问这个数有没有单位：**有单位按单位分组**，没单位才能合并。
    所以 K10（FPY，率）和 K12（覆盖率，率）不按单位拆；K1/K8/K9 必须拆。

    ## 四个坑（继续成立）
    ① 按**工序名**归并（不是车间）—— 按车间会把 bag 的热切/冲孔/质检混成一条；
    ② **RATE=0 直接排除**，不当 ∞（JSON 里没有 ∞，且它会霸占瓶颈榜第一）；
    ③ 用**中位数**不是均值 —— 单日补报会把均值抬起来，瓶颈被平滑掉；
    ④ 必须过"近 7 日产出 > 0"的门槛 —— 新开工序有 WIP 没产出，会被误判成瓶颈。
    """
    # (工序名, 单位) → {日: 良品量}
    daily = {}
    for row in rep7_rows:
        step = step_map.get(row["dispatch__step_id"])
        if not step:
            continue
        unit = row["unit"] or row["work_order__product__unit"] or ""
        key = (step["name"], unit)
        daily.setdefault(key, {}).setdefault(row["day"], Decimal("0"))
        daily[key][row["day"]] += _dec(row["good"])

    # (工序名, 单位) → WIP（跨车间合并：同一道工序在两个车间都有设备时，
    # 那仍然是同一条产能约束的两台机器，合计才是排队量）
    wip_by_key = {}
    for row in wip_rows:
        if row["step_id"] is None:
            continue      # 无工序的派工单进 K8 的 unclassified 行，不参与瓶颈比较
        step = step_map.get(row["step_id"])
        if not step:
            continue
        key = (step["name"], row["work_order__product__unit"] or "")
        wip_by_key[key] = wip_by_key.get(key, Decimal("0")) + _dec(row["wip"])

    candidates = []
    for (name, unit), per_day in daily.items():
        rate = _median(list(per_day.values()))
        if not rate:      # ② 零产出不进候选（也不进中位数样本）
            continue
        wip = wip_by_key.get((name, unit), Decimal("0"))
        candidates.append({
            "process_name": name,
            "unit": unit,
            "unit_display": unit_labels.get(unit, unit),
            # 数量用 string（契约 §3 通用约定：Decimal 不走 float），
            # 与 K8 的 wip_qty 保持同一种形态 —— 同一份响应里两种类型最容易被前端漏掉
            "wip_qty": _q(wip),
            "rate_7d": _q(rate),
            "queue_days": round(float(wip) / float(rate), 2),
            "is_bottleneck": False,
            "_rate": rate,
        })

    if not candidates:
        return {
            "kpi": "K5", "verdict": "no_output",
            "candidates": [], "bottleneck": None,
            "median_queue_days": None, "has_data": False, "sample_ok": False,
            "reason": "近 7 日所有（工序×单位）组合产出均为 0（不是瓶颈，是没开工）",
        }

    # 瓶颈 = **所有候选里** queue_days 最大者（不是"先按工序选、再按单位选"）
    candidates.sort(key=lambda c: c["queue_days"], reverse=True)
    median_q = _median([c["queue_days"] for c in candidates])
    candidates[0]["is_bottleneck"] = True
    winner = candidates[0]

    # ③ 中位数为 0 → ratio 必须 null（不能 inf）
    ratio = (round(winner["queue_days"] / median_q, 2) if median_q else None)
    if len(candidates) < K5_SAMPLE_MIN_PROCESSES:
        verdict = "insufficient_sample"
    elif ratio is not None and ratio > K5_MEDIAN_MULTIPLE:
        verdict = "bottleneck"
    else:
        verdict = "none_exceeds"

    public = [{k: v for k, v in c.items() if not k.startswith("_")}
              for c in candidates[:20]]
    return {
        "kpi": "K5",
        "verdict": verdict,
        "candidates": public,
        "bottleneck": {"process_name": winner["process_name"],
                       "unit": winner["unit"],
                       "unit_display": winner["unit_display"],
                       "queue_days": winner["queue_days"]},
        "median_queue_days": round(median_q, 2) if median_q is not None else None,
        "ratio_to_median": ratio,
        "has_data": True,
        "sample_ok": len(candidates) >= K5_SAMPLE_MIN_PROCESSES,
        "reason": None if len(candidates) >= K5_SAMPLE_MIN_PROCESSES
                  else f"近 7 日有产出的（工序×单位）组合仅 {len(candidates)} 个，"
                       f"无法与中位数比较",
    }


def _k4(wos, wip_rows):
    """在制工单数（K4）。

    ## `by_workshop` 与 `value` **不守恒**，这是刻意的（契约新增约束）
    工单本身没有车间字段（车间在派工单上），一张工单跨 3 个车间就会在
    3 个车间里各被计一次 —— 所以 `Σ by_workshop >= value`，
    而**不是**"把 value 拆开正好加回 value"。
    为了让它们相等去调整口径，就是把"跨车间"这件真实情况抹掉。

    因此必须显式给 `by_workshop_complete: false`：
    前端看到这个字段才知道"各车间之和 > 总数"不是 bug。
    没有派工单的工单进 `{"workshop": None, "unassigned": true}` —— 它们
    不属于任何车间，但仍然是在制工单，不能消失。
    """
    wip_wos = [w for w in wos if w["status"] in ("running", "paused")]
    wip_ids = {w["id"] for w in wip_wos}

    # 工单 → 它出现在哪些车间（同一工单多张派工单只计一次/车间）
    ws_of_wo = {}
    for row in wip_rows:
        wo_id = row["work_order_id"]
        if wo_id in wip_ids:
            ws_of_wo.setdefault(wo_id, set()).add(row["workshop"])

    by_ws, unassigned = {}, 0
    for wo_id in wip_ids:
        shops = ws_of_wo.get(wo_id)
        if not shops:
            unassigned += 1
            continue
        for ws in shops:
            by_ws[ws] = by_ws.get(ws, 0) + 1

    rows = [{"workshop": ws, "value": n}
            for ws, n in sorted(by_ws.items(), key=lambda kv: -kv[1])]
    if unassigned:
        rows.append({"workshop": None, "value": unassigned, "unassigned": True})
    return {
        "kpi": "K4",
        "value": len(wip_wos),
        "by_workshop": rows,
        # Σ by_workshop >= value：跨车间工单会重复计数
        "by_workshop_complete": False,
        "has_data": bool(wip_wos),
        "sample_ok": True,
        "reason": None,
    }


def _k8(wip_rows, step_map, unit_labels):
    rows, has_unclassified = [], False
    for row in wip_rows:
        step = step_map.get(row["step_id"]) if row["step_id"] else None
        if step is None:
            has_unclassified = True
        unit = row["work_order__product__unit"] or ""
        rows.append({
            "process_name": step["name"] if step else None,
            "workshop": row["workshop"],
            "unit": unit,
            "unit_display": unit_labels.get(unit, unit),
            "wip_qty": _q(row["wip"]),
            "dispatch_count": row["n"],
            # step 为 NULL 的派工单（28.6%）**不许丢弃**：丢了 WIP 少近三成，
            # 而屏幕上看起来完全正常（契约 §3.3 K8 坑）
            "unclassified": step is None,
        })
    rows.sort(key=lambda r: float(r["wip_qty"]), reverse=True)
    return {
        "kpi": "K8", "rows": rows[:50], "has_data": bool(rows),
        "sample_ok": True, "reason": None,
        "_has_unclassified": has_unclassified,
    }


def _k9(reports, step_map, k5, unit_labels):
    """投料 vs 瓶颈（绳）：首道 24h 完工量 ÷ **同单位**的瓶颈工序 24h 产出。

    ## K5 改成按 (工序 × 单位) 出瓶颈后，这条的分母"没有着落"是常态
    某些单位可能压根没有候选（该单位近 7 日零产出 / 没有工序）。
    契约给的规则：
      · **只对"有瓶颈"的 unit 出行**；
      · 某 unit 无瓶颈 → **不出行**，并在 warnings 里给 `bottleneck_missing`；
      · 分子分母**必须同 unit**。
    ⚠ 绝不"分母没有就填 0/null 继续出行"：那会在屏上画出一条**不存在的绳比**，
    而它看起来和真的一条完全一样。

    首道工序 = 路线 `seq` 最小的那道（不是名字叫"制布"——名字会随字典变）。
    """
    first_of_route = {}
    for st in sorted(step_map.values(), key=lambda x: (x["route_id"], x["seq"])):
        first_of_route.setdefault(st["route_id"], st["id"])

    # (工序id, unit) → 窗口内 qty（分子/分母都从这里来，保证同口径）
    by_step_unit = {}
    counts = {}          # (工序id, unit) → 报工条数（K9 的样本量判据）
    for rec in reports:
        sid = rec["dispatch__step_id"]
        if not sid:
            continue
        u = _unit_of(rec)
        by_step_unit[(sid, u)] = (by_step_unit.get((sid, u), Decimal("0"))
                                  + _dec(rec["qty"]))
        counts[(sid, u)] = counts.get((sid, u), 0) + 1

    first_out = {}
    first_counts = {}
    for (sid, u), q in by_step_unit.items():
        st = step_map[sid]
        if first_of_route.get(st["route_id"]) == sid:
            first_out[u] = first_out.get(u, Decimal("0")) + q
            first_counts[u] = first_counts.get(u, 0) + counts[(sid, u)]

    # 瓶颈（按 K5 的裁决）：unit → 该 unit 的瓶颈工序名
    bottleneck = k5.get("bottleneck") or {}
    bn_name, bn_unit = bottleneck.get("process_name"), bottleneck.get("unit")

    rows, missing_units, no_input_units = [], [], []
    units_seen = set(first_out) | {bn_unit} if bn_unit else set(first_out)
    for u in sorted(x for x in units_seen if x):
        if u != bn_unit:
            # 这个 unit 没有瓶颈候选 → 出行就是编一个分母
            missing_units.append(u)
            continue
        # 瓶颈工序在该 unit 的窗口产出（按工序名匹配，与 K5 同口径）
        bn_qty, bn_cnt = Decimal("0"), 0
        for (sid, uu), q in by_step_unit.items():
            if uu == u and step_map[sid]["name"] == bn_name:
                bn_qty += q
                bn_cnt += counts[(sid, uu)]
        if not bn_qty:
            missing_units.append(u)
            continue
        num = first_out.get(u, Decimal("0"))
        if not num:
            # 分子为 0 ≠ "绳比是 0"。分子为 0 的真实含义是"首道这个单位
            # 窗口内没报工"，此时算出来的 ratio=0 会被读成"投料远远不够"，
            # 而那是一个**由缺数造成的结论**。所以不出行，交给
            # `bottleneck_unit_no_input` 说明原因。
            no_input_units.append(u)
            continue
        ratio = round(float(num) / float(bn_qty), 2)
        if ratio <= 1.0:
            verdict = "ok"
        elif ratio <= K9_TARGET_MAX:
            verdict = "watch"
        else:
            verdict = "over"
        sample_ok = (first_counts.get(u, 0) >= K9_SAMPLE_MIN_REPORTS
                     and bn_cnt >= K9_SAMPLE_MIN_REPORTS)
        rows.append({
            "unit": u, "unit_display": unit_labels.get(u, u),
            "input_24h": _q(num), "bottleneck_24h": _q(bn_qty),
            "ratio": ratio, "verdict": verdict,
            "target_max": K9_TARGET_MAX,
            "sample_ok": sample_ok,
        })
    return {
        "kpi": "K9", "by_unit": rows, "has_data": bool(rows),
        "sample_ok": all(r["sample_ok"] for r in rows) if rows else False,
        "reason": None if rows else "没有可用的瓶颈分母，不出绳比（见 warnings）",
        "_missing_units": missing_units,
        "_no_input_units": no_input_units,
    }


def _k10(reports, step_map):
    """工序一次合格率 FPY —— **必须显式给 `has_scrap_record`**。

    契约 §3.3 K10 的核心坑：`scrap_qty` 全 0 时 FPY 恒 100%。
    那个 100% 会被读成"质量完美"，而真相往往是"没人填报废"。
    `has_scrap_record=false` 就是把这个假信号显式标出来。
    """
    agg = {}
    for rec in reports:
        sid = rec["dispatch__step_id"]
        name = step_map[sid]["name"] if sid in step_map else None
        row = agg.setdefault(name, {"good": Decimal("0"),
                                    "scrap": Decimal("0"), "qty": Decimal("0"),
                                    "n": 0,
                                    "workshop": step_map[sid]["workshop"]
                                    if sid in step_map else None})
        row["good"] += _dec(rec["good_qty"])
        row["scrap"] += _dec(rec["scrap_qty"])
        row["qty"] += _dec(rec["qty"])
        row["n"] += 1

    rows, any_scrap = [], False
    for name, v in sorted(agg.items(), key=lambda kv: str(kv[0])):
        has_scrap = v["scrap"] > 0
        any_scrap = any_scrap or has_scrap
        fpy = _pct(v["good"], v["good"] + v["scrap"])
        ok = v["n"] >= K10_SAMPLE_MIN_REPORTS
        rows.append({
            "process_name": name, "workshop": v["workshop"],
            "good_qty": _q(v["good"]), "scrap_qty": _q(v["scrap"]),
            "reported_qty": _q(v["qty"]),
            "fpy": fpy if fpy is not None else 100.0,
            "has_scrap_record": has_scrap,
            "sample_ok": ok,
            "reason": None if has_scrap else
                      "窗口内无报废记录，FPY=100% 不代表质量好，可能只是没人填报废",
        })
    return {
        "kpi": "K10", "rows": rows, "has_data": bool(rows),
        "sample_ok": all(r["sample_ok"] for r in rows) if rows else False,
        "reason": None, "_any_scrap": any_scrap,
    }


def _k12(reports, qc_rows, last_step_of_wo):
    """质检覆盖率：分子 = 窗口内质检数，分母 = 窗口内**末道口径**良品量。

    坑（契约 §3.3 K12）：分母若用全工序良品量，覆盖率会被稀释成很小的数，
    看起来像"质检严重缺失" —— 那是一个由口径造成的结论。
    """
    good_by_product = {}
    for rec in reports:
        if not _counts_for_wo(rec, last_step_of_wo):
            continue
        code = rec["work_order__product__code"]
        good_by_product[code] = (good_by_product.get(code, Decimal("0"))
                                 + _dec(rec["good_qty"]))
    qc_by_product = {r["work_order__product__code"]: _dec(r["checked"])
                     for r in qc_rows}

    rows = []
    for code in sorted(set(good_by_product) | set(qc_by_product)):
        good = good_by_product.get(code, Decimal("0"))
        checked = qc_by_product.get(code, Decimal("0"))
        rows.append({
            "product_code": code,
            "qc_qty": _q(checked), "good_qty": _q(good),
            "coverage": _pct(checked, good),
            "sample_ok": good > 0,
        })
    total_good = sum(good_by_product.values(), Decimal("0"))
    total_qc = sum(qc_by_product.values(), Decimal("0"))
    overall = _pct(total_qc, total_good)
    return {
        "kpi": "K12", "by_product": rows, "overall": overall,
        "has_data": bool(rows), "sample_ok": bool(rows), "reason": None,
    }


def _toc(data, now, unit_labels, data_mode_ops):
    r"""TOC 段：队列视图 + 主数据缺口清单（首期降级口径）。

    ## 这一段**不出**什么
    不出负荷率、不出约束工序、不出任何"瓶颈"判定 —— 工序→机台映射 0/31 全空，
    且即使补齐、分母若仍取「机台池台数×制度小时」实测只有个位数（§8.1 量级不成立）。
    所以这里只有两样东西有业务价值：**队列分布**与**该找谁补主数据**。

    ## 判据顺序不可调（§10.1 W1c）
    **W2（样本 ≥5）必须先于 W1（归属覆盖率）判定** —— 报工只有 2 条时算出来的
    「覆盖率 100%」没有任何意义，W1 的比例门槛在样本不足时不成立。

    ## 状态机先判中断（§10.5）
    数据中断时所有工序都不满足 W2。若此时报 `insufficient`，会把「没人录入」
    误报成「工序没配好」，把工艺和设备叫去补一堆其实不需要补的主数据。
    """
    step_map = data["step_map"]
    steps = sorted(step_map.values(), key=lambda s: (s["route_id"], s["seq"]))
    used_routes = {w["route_id"] for w in data["wos"]}
    report_stats = {r["dispatch__step_id"]: r for r in data["toc7_rows"]}

    # ---- 队列天数：按 (工序 × 单位) 各自算（跨单位相加是物理上不存在的数）----
    daily = {}
    for row in data["rep7_rows"]:
        sid = row["dispatch__step_id"]
        if sid not in step_map:
            continue
        unit = row["unit"] or row["work_order__product__unit"] or ""
        per_day = daily.setdefault((sid, unit), {})
        per_day[row["day"]] = per_day.get(row["day"], Decimal("0")) + _dec(row["good"])

    wip_by_step, dispatch_by_step = {}, {}
    for row in data["wip_rows"]:
        sid = row["step_id"]
        if not sid or sid not in step_map:
            continue
        unit = row["work_order__product__unit"] or ""
        units = wip_by_step.setdefault(sid, {})
        units[unit] = units.get(unit, Decimal("0")) + _dec(row["wip"])
        dispatch_by_step[sid] = dispatch_by_step.get(sid, 0) + (row["n"] or 0)

    candidates = {}
    for (sid, unit), per_day in daily.items():
        rate = _median(list(per_day.values()))
        if not rate:      # 零产出不当 ∞（JSON 里没有 ∞，且它会霸占榜首）
            continue
        wip = wip_by_step.get(sid, {}).get(unit, Decimal("0"))
        candidates.setdefault(sid, []).append({
            "unit": unit,
            "unit_display": unit_labels.get(unit, unit),
            "queue_days": round(float(wip) / float(rate), 2),
        })

    def _step_code(step):
        return f"{step['route__code']}#{step['seq']}"

    def _step_wip(step):
        """该工序的在制量（未完工派工 plan-done 合计），**跨单位不合并**——
        单位不同就只取各自的值；这里返回 {unit: Decimal}，由调用方决定怎么用。

        为什么不能从 `candidates` 里取 WIP：`candidates` 要求近 7 日有产出，
        而**在制与产出是两件事** —— 一道工序可以堆着 500 件在制、一条报工都没有。
        从 candidates 取 WIP 会让"没产出"的工序在流程条上显示成 0 件，
        而真相是它堆着东西（那恰恰是排队最长的那种）。
        """
        return wip_by_step.get(step["id"], {})

    def _unit_rows(units):
        return [{"unit": u, "unit_display": unit_labels.get(u, u), "wip_qty": _q(q)}
                for u, q in sorted(units.items())]

    def _wip_str(step):
        """工序级 WIP 展示值。

        无在制 → "0.000"（真没在制）；单单位 → 合计；
        **多单位 → null**（跨单位相加是物理上不存在的数，而它看起来完全正常）。
        """
        units = _step_wip(step)
        if len(units) > 1:
            return None
        if not units:
            return _q(Decimal("0"))
        return _q(next(iter(units.values())))

    def _queue_of(step):
        """该工序的排队天数（多单位取中位数）。无近 7 日产出 → None（不是 0）。"""
        cands = candidates.get(step["id"]) or []
        if not cands:
            return None
        return _median([c["queue_days"] for c in cands])

    def _is_manual(step):
        return (step["operation__code"] in TOC_MANUAL_OPERATION_CODES
                or step["work_center__code"] in TOC_MANUAL_WORK_CENTER_CODES)

    # ---- 逐工序过白名单，收集排名行 / 未纳入原因 ----
    rows, manual_rows = [], []
    routes = {}
    excluded = {key: [] for key, _, _ in TOC_EXCLUDED_GROUPS}
    for step in steps:
        code, name = _step_code(step), step["name"]
        q_days = _queue_of(step)
        wip_qty = _wip_str(step)
        # docs/toc_flow_contract.md：在按工序类型汇总前保留原路线和每一步独立读数。
        if step["selectable"]:
            route = routes.setdefault(step["route_id"], {
                "id": step["route_id"], "code": step["route__code"],
                "name": step["route__name"], "version": step["route__version"],
                "product_code": step["route__product__code"],
                "product_name": step["route__product__name"], "steps": [],
            })
            route["steps"].append({
                "id": step["id"], "code": code, "seq": step["seq"], "name": name,
                "operation_name": step["operation__name"] or "",
                "queue_days_median": q_days, "wip_qty": wip_qty,
                "wip_by_unit": _unit_rows(_step_wip(step)),
                "dispatch_count": dispatch_by_step.get(step["id"], 0),
                "is_manual": _is_manual(step),
            })
        stat = report_stats.get(step["id"]) or {}
        n_reports = stat.get("n") or 0
        with_machine = stat.get("with_machine") or 0
        machines = stat.get("machines") or 0

        if _is_manual(step):
            # 规则 46：人工工位**剔除出排名表**，单独成区。
            # 队列数值照出，但不参与任何排序（§8.3 三条口径）。
            manual_rows.append({
                "code": code, "name": name,
                "queue_days_median": q_days, "wip_qty": wip_qty,
                "note": "人工工位·不在机台池｜队列不可与机台工序类比",
            })
            continue
        if step["route_id"] not in used_routes:
            excluded["no_real_route"].append({"code": code, "name": name})
            continue
        if not _dec(step["std_rate"]):
            excluded["no_std_rate"].append({"code": code, "name": name})
            continue
        # W2 先于 W1（§10.1 W1c）—— 样本不足时覆盖率门槛不成立
        if n_reports < TOC_W2_MIN_REPORTS:
            excluded["few_reports"].append({"code": code, "name": name})
            continue
        if machines < 1 or (with_machine / n_reports) < TOC_W1_COVERAGE_MIN:
            excluded["no_machine"].append({"code": code, "name": name})
            continue

        row = {"code": code, "name": name,
               "queue_days_median": q_days, "wip_qty": wip_qty,
               # 机台数 = 1 只标注、**禁止自动剔除**（会误杀真实专机，而专机往往就是约束）
               "single_machine": machines == 1}
        if machines == 1:
            row["single_machine_note"] = "单机关联·待现场确认是否专机"
        rows.append(row)

    # ---- 状态机：先判中断，再判样本量（§10.5 / §10.4）----
    last_report_at = data["last_report_at"]
    gap_minutes = (None if last_report_at is None
                   else int((now - last_report_at).total_seconds() // 60))
    interrupted = (gap_minutes is None
                   or gap_minutes > INTERRUPT_THRESHOLD_MINUTES)
    ranked_count = len({r["code"] for r in rows})
    if interrupted:
        state = "interrupted"
    elif ranked_count >= TOC_RANK_MIN:
        state = "ranked"
    elif ranked_count >= TOC_FEW_MIN:
        state = "few_samples"
    else:
        state = "insufficient"

    rows.sort(key=lambda r: (r["queue_days_median"] is None,
                             -(r["queue_days_median"] or 0), r["code"]))
    if state in ("insufficient", "interrupted"):
        # 不可排序态**必须清空 rows**：state 说不能排序、rows 却有 1~4 行数据，
        # 前端任何一处漏判 state（如直接遍历 rows）就会渲染出不该有的排名 ——
        # 而"不可作为加班决策依据"是首期最硬的那条约束（§8.2 A3）。
        # 判据：**数据与声明不一致时，读者信数据**。
        #
        # 工序信息不会丢：把这几道移进「样本不足」组，excluded_groups 仍装着全部工序。
        # 守恒不变（未纳入 + 人工 + rows == 工序总数），由
        # `tests_toc.ConservationTests` 守着。
        for r in rows:
            excluded["few_reports"].append({"code": r["code"], "name": r["name"]})
        rows = []

    groups = []
    for key, reason, owner in TOC_EXCLUDED_GROUPS:
        items = excluded[key]
        if key == "few_reports" and interrupted:
            # §10.5：中断时这一组的责任人是**生产部**（查录入），不是计划（补主数据）
            reason, owner = TOC_INTERRUPTED_FEW_REPORTS
        groups.append({"reason": reason, "count": len(items),
                       "owner": owner, "items": items})

    # ---- 流程条：优先按 operation，全空时降级按 workshop（迁移不猜）----
    basis = ("operation"
             if steps and all(s["operation_id"] for s in steps)
             else "workshop")

    def _node_of(step):
        if basis == "operation":
            return step["operation__code"] or "", step["operation__name"] or ""
        key = step["workshop"] or ""
        return key, dict(Workshop.choices).get(key, key)

    # ---- 流程条顺序：按路线工序先后（B3），不是按排队天数降序 ----
    # 为什么：flow 是「机台工序流程条」，读的是工艺先后；按排队天数降序排，
    # 同一节点每天随数据换位置，流程条就不再是流程。
    # 多路线聚合口径（同一节点出现在多条路线的不同 seq）：
    #   · 每条路线内按 seq 取该节点的**首次出现**，去重得到路线工序序列；
    #   · 节点在该路线的归一化位置 = 下标 / (序列长度 - 1)
    #     （0 = 首道、1 = 末道；单节点路线记 0）；
    #   · 跨路线取该节点归一化位置的**平均**，升序；均值相同按 code 升序；
    #   · 从未在路线出现的节点（正常不会有：node 全来自 ProcessStep）
    #     兜底排最后（key=2.0）、按 code 升序。
    # （2026-12-16 `mdm/0053_nonwoven_demo_routes` 起 demo 路线已改为无纺布袋工艺并挂上
    #   Operation；这里仍只按 seq 排序，不改路线数据。原注释的"塑料薄膜袋 demo"已过期。）
    route_order = {}
    for step in steps:          # steps 已按 (route_id, seq) 排好
        key, _label = _node_of(step)
        seq_keys = route_order.setdefault(step["route_id"], [])
        if key not in seq_keys:
            seq_keys.append(key)

    pos_sum, pos_cnt = {}, {}
    for seq_keys in route_order.values():
        denom = len(seq_keys) - 1
        for idx, key in enumerate(seq_keys):
            pos_sum[key] = pos_sum.get(key, 0.0) + (idx / denom if denom else 0.0)
            pos_cnt[key] = pos_cnt.get(key, 0) + 1
    flow_order = {k: (pos_sum[k] / pos_cnt[k], k) for k in pos_sum}

    node_acc = {}
    for step in steps:
        key, label = _node_of(step)
        node = node_acc.setdefault(key, {
            "code": key, "name": label, "queue_days": [],
            "wip": {}, "dispatch_count": 0, "is_manual": False,
            "has_manual": False,
        })
        q_days = _queue_of(step)
        if q_days is not None:
            node["queue_days"].append(q_days)
        # 节点 WIP 按单位分桶累加，**不跨单位相加**（D6：把"万个"和"个"加在一起
        # 得到的数物理上不存在，而它看起来完全正常）。
        for unit, qty in _step_wip(step).items():
            node["wip"][unit] = node["wip"].get(unit, Decimal("0")) + qty
        node["dispatch_count"] += dispatch_by_step.get(step["id"], 0)
        if _is_manual(step):
            node["has_manual"] = True

    nodes = []
    for node in node_acc.values():
        units = node["wip"]
        nodes.append({
            "code": node["code"], "name": node["name"],
            "seq": 0,     # 流程位置 1..N，排序后按下标回填
            "queue_days_median": _median(node["queue_days"]),
            # 多单位 → null（不是把两种单位加起来）；单单位给合计；无在制给 "0.000"
            "wip_qty": (_q(next(iter(units.values()))) if len(units) == 1
                        else (None if len(units) > 1 else _q(Decimal("0")))),
            # `wip_qty` 为 null 时前端靠这一行知道"不是没在制，是单位不可合并"
            "wip_by_unit": _unit_rows(units),
            "dispatch_count": node["dispatch_count"],
            "is_top": False,
            "is_manual": node["has_manual"],
        })
    # 排序键是路线工序先后（`flow_order`），不是排队天数；`seq` 回填为 1..N。
    nodes.sort(key=lambda n: flow_order.get(n["code"], (2.0, n["code"])))
    for idx, n in enumerate(nodes, start=1):
        n["seq"] = idx
    # is_top 只在**允许出排名**的态下给 —— 样本不足/中断时标"最长"等于给结论。
    # 它仍表示「排队最长」那一个，**不能**取流程条首节点（首道工序会永远被标成最长）。
    if state in ("ranked", "few_samples"):
        cands = [n for n in nodes
                 if n["queue_days_median"] is not None and not n["is_manual"]]
        if cands:
            min(cands, key=lambda n: (-(n["queue_days_median"] or 0),
                                      n["code"]))["is_top"] = True

    if data_mode_ops != "live":
        toc_mode = "unverified"
    elif gap_minutes is None or gap_minutes > STALE_THRESHOLD_MINUTES:
        toc_mode = "stale"
    else:
        toc_mode = "live"

    return {
        "basis": basis,
        "data_mode": toc_mode,
        "report_gap_minutes": gap_minutes,
        "subtitle": TOC_SUBTITLE,
        "subtitle_long_term": TOC_SUBTITLE_LONG_TERM,
        "declaration": TOC_DECLARATION,
        "metric_note": TOC_METRIC_NOTE,
        "switch_note": TOC_SWITCH_NOTE,
        "usage_note": TOC_USAGE_NOTE,
        "flow": {"nodes": nodes, "manual_stations": manual_rows,
                 "routes": sorted(routes.values(), key=lambda r: (r["product_code"], r["code"]))},
        "queue_rank": {
            "state": state,
            "label": TOC_STATE_LABELS[state],
            "rows": rows,
            "excluded_groups": groups,
        },
        # 全仓 grep improvement/kaizen/改善措施 命中 0 —— 没有数据模型就不编数
        "improvements": {
            "available": False,
            "reason": "需先建改善措施数据模型",
        },
    }


def _freshness(last_report_at, now, stuck_count):
    minutes = (None if last_report_at is None
               else int((now - last_report_at).total_seconds() // 60))
    return {
        "last_report_at": _iso(last_report_at),
        "minutes_since_last_report": minutes,
        "running_orders_without_report_24h": stuck_count,
        # 从未报工时 minutes 是 null → 不能拿它比阈值（null > 60 在 Python 里会 TypeError）
        "stale": (minutes is not None
                  and minutes > STALE_THRESHOLD_MINUTES),
        "stale_threshold_minutes": STALE_THRESHOLD_MINUTES,
    }


# ==================== 数据来源态（屏 A 专用，比屏 B 更严）====================
# ## 为什么屏 A 不能直接复用 ops_analytics._data_mode()
# `_data_mode()` 只看 `MetricSnapshot.origin`。但屏 A 红牌区那四个数
# （超期 / 其中未开工 / 在制 / 中断）来自 `WorkOrder` / `DispatchList` / `ReportRecord`，
# 这三张表**一个 origin 类字段都没有**（实测 `_meta.get_fields()` 里 origin/source/
# is_demo 全是空集）。所以只按快照判，一旦 `REAL_DATA_SINCE` 被配置，屏 A 就会返回
# demo/live，而那四个数**从来没有被任何东西校准过** —— 屏幕看起来被校准了，最关键
# 的数却没有。这正是本项目一路在防的"看起来对、没人会发现"。
#
# ## 为什么不能靠 wo_no 前缀猜（这条我实测过，别再试）
#   · `seed_demo.py` 建单走 `gen_no()` → `WO-YYYYMMDD-NNNN`，
#     与**人工建单完全同一套格式**，格式上无法区分真假；
#   · 实测库里 107 张工单：`WO-2026MMDD-NNNN` 71 张（全是演示单）、
#     `WO-SIM-*` 24 张、`DEMO-*` 12 张；
#   · 也**不能**用 `created_by is not null`：库里有 5 张 admin 建的单号
#     （`WO-20261105-0001` 等），是人工点界面造出来的演示单，会被误判成真实。
# 按前缀/按人排除都是**黑名单**：默认"是真的"，每多一个演示脚本就多漏一批，
# 而且不报错。MetricSnapshot 上犯过这个错（0018），不要在工单表上重犯。
#
# ## 所以判定是"没有事实就拒绝"
# 工单类源没有 origin 之前，屏 A 永远不宣布 demo/live —— 只给 unverified。
# 这是**可见的降级**（横幅说"来源未确认"），而不是**静默的污染**（把演示数当真实数）。
# 代价明确：配了 REAL_DATA_SINCE 之后屏 A 也不会自动变 live，要等工单表补 origin。
WO_DEMO_PREFIXES = ("WO-SIM-", "DEMO-")   # 仅用于告警提示，不参与判定（见上）


def _wo_origin_ready():
    """工单类源是否已经带上 `origin` 列（= 来源可判定）。当前返回 False。

    ⚠ 这里刻意用**能力探测**而不是常量开关 `False`：等 `WorkOrder` 加了 `origin`
    （迁移形状照抄 `common/0018_metricsnapshot_origin.py`，含 `unknown` 兜底）之后，
    本函数自动变 True，下面的判定随即生效 —— 不需要有人回来记得改这一行。
    用常量开关的话，加列那天必然有人忘了同步，于是判定永久停在 unverified，
    而"停在 unverified"看起来和"还没配启用日"一模一样，谁也不会发现。

    加列之后还要做的事（否则上面的自动生效也救不了）：所有建单入口
    （`WorkOrderService.create` / 各 seed 命令 / 导入脚本）必须显式传
    `origin`，漏传会落 `unknown` → 仍然是 unverified。这个兜底方向是对的。
    """
    return hasattr(WorkOrder, "origin")


def _wo_origins():
    """工单类源的 origin 集合。仅在 `_wo_origin_ready()` 为 True 时有意义。"""
    return set(WorkOrder.objects.values_list("origin", flat=True).distinct())


def _data_mode_ops():
    """屏 A 的态：demo / unverified / live / mixed。

    判定顺序（不可调整）：
    1. `REAL_DATA_SINCE` 未配置 → unverified（甲方未签字，一律不可用于决策）
    2. 工单类源没有 origin 列 → unverified（**这是屏 A 独有的那一道**，见上文）
    3. 工单 origin 里有 unknown/seed → unverified（有源未校准）
    4. 工单 origin 全是 collect 且快照也全是 collect → live
    5. 工单 origin 全是 collect 且快照全是 seed    → demo（快照是演示、工单是真实，
       两者并存，取更保守的 unverified 会掩盖"快照还没接"这件事 → 见下）
    6. 其余（seed+collect 并存等）→ mixed

    ## 第 5 条为什么是 demo 而不是 live
    demo 的定义是"**已知的**假"，不是"全部是假"。快照全是 seed 意味着图上那条趋势线
    是造出来的 —— 那正是屏 A 最显眼的东西。此时把整屏标成 live 会让看的人以为趋势
    可信。标 demo 保住的是"这屏有演示成分"这个**已知事实**。
    """
    if getattr(settings, "REAL_DATA_SINCE", None) is None:
        return "unverified"

    # 第 2 条：屏 A 独有的那道闸。工单类源没有 origin → 无法断言
    if not _wo_origin_ready():
        return "unverified"

    wo_origins = _wo_origins()
    if not wo_origins or wo_origins - {"collect"}:
        # 没有工单，或工单里有 seed/unknown/manual → 来源不可用于决策
        return "unverified"

    snap_origins = set(
        MetricSnapshot.objects.values_list("origin", flat=True).distinct())
    if not snap_origins or "unknown" in snap_origins:
        return "unverified"
    if snap_origins == {"seed"}:
        return "demo"
    if snap_origins == {"collect"}:
        return "live"
    return "mixed"


# ==================== 组装 ====================
def build_payload(request, workshop_filter=None):
    """算整屏（**不含 as_of**：ETag 的哈希要排除它）。"""
    now = timezone.now()
    start = now - timedelta(hours=WINDOW_HOURS)
    day7_start = now - timedelta(days=7)

    data = _load(now, start, day7_start, workshop_filter)
    # 字典**一次查完**：`label_of` 是"每次调用查一次库"的写法，
    # 放在循环里就是 N+1（K8 有几十行 → 几十条 SQL）。
    # 这里预取成 map，各块按 key 取。
    unit_labels = dict_labels("uom", active_only=False)
    reports = data["reports"]
    wos = data["wos"]
    last_step_of_wo = data["last_step_of_wo"]

    k1 = _k1(reports, last_step_of_wo, len(reports), unit_labels)
    k2 = _k2(wos, now)
    k3 = _k3(wos, reports, now, data["disp_stats"]["total"] or 0)
    k5 = _k5(data["wip_rows"], data["rep7_rows"], data["step_map"],
             unit_labels, now)
    k4 = _k4(wos, data["wip_rows"])
    k8 = _k8(data["wip_rows"], data["step_map"], unit_labels)
    k9 = _k9(reports, data["step_map"], k5, unit_labels)
    k10 = _k10(reports, data["step_map"])
    k12 = _k12(reports, data["qc_rows"], last_step_of_wo)

    finished = sum(1 for w in wos if w["status"] == "done")
    fresh = _freshness(data["last_report_at"], now, k3["value"])
    data_mode = _data_mode_ops()
    toc = _toc(data, now, unit_labels, data_mode)

    # ---- warnings（封闭集，契约 §3.4）----
    warnings = []
    if not k1["sample_ok"] or not k9["sample_ok"]:
        warnings.append({
            "code": "sample_insufficient", "severity": "warn",
            "category": "diagnostic",
            "action": "请核对报工记录，样本充足后再评估末道产出和投料节奏。",
            "message": f"近 {WINDOW_HOURS} 小时报工 {len(reports)} 条，样本不足",
        })
    if k2["excluded_no_plan_end"]:
        warnings.append({
            "code": "orders_without_plan_end", "severity": "warn",
            "category": "missing_data",
            "action": "给这些工单补计划结束时间",
            "message": f"{k2['excluded_no_plan_end']} 张工单缺少计划结束时间，暂未计入超期统计",
        })
    if k8.pop("_has_unclassified", False):
        warnings.append({
            "code": "wip_unclassified", "severity": "warn",
            "category": "missing_data",
            "action": "给这些派工单补上对应工序",
            "message": "部分派工单未关联工序，在制数量无法归类",
        })
    missing_units = k9.pop("_missing_units", [])
    no_input_units = k9.pop("_no_input_units", [])

    # K5 有瓶颈、K9 却一行都没有 —— 两个卡片并排会像"互相矛盾"。
    # 真实原因通常是：瓶颈单位在窗口内**首道工序没报工**（首道停线/没开工），
    # 于是"首道 24h 完工量"这个分子是 0，绳比根本算不出来。
    # 留给人解释的问题等于没解决 —— 所以这里必须把话说出来，而且**前端要显示**。
    # 判据刻意收窄：只有「K9 无行 且 K5 有 bottleneck」才出，否则就是噪音。
    if (not k9["by_unit"]) and (k5.get("bottleneck")):
        bn = k5["bottleneck"]
        warnings.append({
            "code": "bottleneck_unit_no_input",
            "severity": "info",
            "category": "diagnostic",
            "message": (f"「{bn['process_name']}（{bn['unit_display']}）」缺少同单位的"
                        f"首道工序近 {WINDOW_HOURS}h 产出，暂不能比较投料节奏"),
            "action": "请确认首道工序是否停线或漏报。",
        })

    if missing_units:
        warnings.append({
            "code": "bottleneck_missing", "severity": "warn",
            "category": "diagnostic",
            "action": "请核对各工序的报工记录和计量单位。",
            "message": "以下单位缺少可比较的工序产出：" + "、".join(
                unit_labels.get(unit, unit) for unit in missing_units),
        })
    if not k10.pop("_any_scrap", True):
        warnings.append({
            "code": "scrap_never_recorded", "severity": "warn",
            "category": "missing_data",
            "action": "请核实报工中的报废数量，无报废时填写 0。",
            "message": "近 24 小时未见报废数量，一次合格率需核实",
        })

    return {
        # 数据来源态：demo / unverified / live / mixed。枚举与屏 B 一致（前端一套渲染），
        # 但**判据不同** —— 屏 A 额外要求工单类源也带 origin，否则永不宣布 demo/live。
        # 理由见 `_data_mode_ops`：本屏红牌区四个数来自无 origin 列的工单/派工/报工表。
        # 位置与 ops_analytics.build_payload 一致（顶层，不进 meta）：两屏 payload 形状
        # 不同，前端只能指望"键在顶层"，放进 meta 就得写两条取值分支。
        "data_mode": data_mode,
        "meta": {
            "window": {"kind": "rolling", "hours": WINDOW_HOURS,
                       "start": _iso(start), "end": _iso(now)},
            "scope": {
                "workshop": workshop_filter,
                # 可见集为 None（不限/超管）时回填"数据里实际出现的车间"，
                # 并**必须**配 scope_full=true —— 否则同一个字段会有两种语义：
                # 一种是"这是全厂的车间"，一种是"这是我这个角色能看的车间"。
                "workshops": (sorted(visible_workshops())
                              if visible_workshops() is not None else
                              sorted({r["workshop"] for r in data["wip_rows"]})),
                # [待确认] 仓管员当前 ROLES["仓管员"]["workshops"]=None（不限车间），
                # 所以它的 scope_full 也是 true。若业务上要求"仓管只看本仓"，
                # 那是 roles.py 的角色配置问题，不是本接口的 bug —— 记在这里，
                # 免得将来有人问"为什么仓管能看到全厂"时无从回答。
                "scope_full": visible_workshops() is None,
                "is_filtered": workshop_filter is not None,
            },
            "thresholds_source": "configuration",
            # 阈值**下发**（CHG-16）：前端一行都不许自带数字（AC-X4）。
            # 上一版只有 `freshness.stale_threshold_minutes: 60`，业务判定用的 240 min
            # 在接口里根本不存在 —— 于是屏 A 只能硬编码 240，那条验收项永远不可能过。
            # 这里把**代码里真实生效**的那几个常量原样提出来（不是在接口里再抄一遍数），
            # 所以接口值和判定值不会漂：改常量即改下发。
            "thresholds": {
                # 业务规则 3：连续 4h 无报工 = 中断（界面判据，规格 §5.3）
                "interrupt_min": INTERRUPT_THRESHOLD_MINUTES,
                # 接口层"这数据有点旧"的阈值。**不是**界面判据 —— 规格明确：
                # 界面只认 interrupt_min，stale 保留给接口层监控。
                # 两个数并存是为了不让监控口径去污染业务口径，不是为了二选一。
                "stale_min": STALE_THRESHOLD_MINUTES,
                # 样本门槛：k1_last_good.sample_ok 用的就是它（20 条）。
                # ⚠ 规格文本写的是 10，实际门禁是 K1_SAMPLE_MIN_REPORTS=20；
                # 这里下发**真实生效的那个**（K9/K10 的 10 见下面两项）。
                "sample_min_reports": K1_SAMPLE_MIN_REPORTS,
                "k5_median_multiple": K5_MEDIAN_MULTIPLE,
                # 其余门槛一并下发：只要前端还需要"自己知道某个数"，
                # 迟早会有人把 20 或 2.5 写进 JS（AC-X4 就是这么破的）。
                "dispatch_min": K3_SAMPLE_MIN_DISPATCH,
                "k5_sample_min_processes": K5_SAMPLE_MIN_PROCESSES,
                "k9_sample_min_reports": K9_SAMPLE_MIN_REPORTS,
                "k10_sample_min_reports": K10_SAMPLE_MIN_REPORTS,
                "k9_target_max": K9_TARGET_MAX,
            },
            "config_version": CONFIG_VERSION,
            "sample": {
                "reports_in_window": len(reports),
                "finished_work_orders": finished,
                "dispatch_total": data["disp_stats"]["total"] or 0,
                # ⚠ 这个数会"跟着数据掉"：机台被清空时它会先变。
                # 本轮实测 126/126（回填后全覆盖），契约 §3.1 原文也是这么写的。
                "dispatch_with_machine": data["disp_stats"]["with_machine"] or 0,
            },
        },
        "cards": {"k1_last_good": k1, "k2_overdue": k2,
                  "k3_stuck": k3, "k5_bottleneck": k5},
        "details": {"k4_wip_orders": k4, "k8_wip": k8, "k9_rope": k9,
                    "k10_fpy": k10, "k12_qc_coverage": k12,
                    "freshness": fresh},
        "warnings": warnings,
        # TOC 段（首期降级口径）。**不改** k1~k12 任何字段 —— 前端仍在用。
        "toc": toc,
        "partial": False,
    }


def _toc_hashable(toc):
    """ETag 用的 TOC 摘要：去掉由 `now` 推出的两个字段。

    为什么不能整段进 hash：`report_gap_minutes` 每分钟都在长，`data_mode`
    跟着它翻（stale/live）。它们进 hash → ETag 每次都不同 → 一次 304 都打不中，
    缓存等于没做（与 `as_of` / `meta.window` 被排除是同一个理由）。
    随数据变的部分（state / label / rows / excluded_groups / flow）全部保留。
    """
    if not isinstance(toc, dict):
        return toc
    return {k: v for k, v in toc.items()
            if k not in ("report_gap_minutes", "data_mode")}


def etag_of(payload):
    """ETag = sha1(规范化 JSON（只覆盖**数据部分**))[:16] + scope_tag。

    ## 什么进 hash、什么不进（KP-T11）
    进：`cards` / `details` 的取值、`config_version`、`scope`。
    不进：**`as_of`**，以及 **`meta.window.start` / `end`**。
    理由：窗口端点是由 `now` 推出来的，每 30 秒必变。它们进了 hash，
    ETag 每次都不同 → **一次 304 都不会命中**，缓存等于没做，
    而监控上只会看到"请求量正常"。
    """
    hashed = {
        "cards": payload.get("cards"),
        "details": payload.get("details"),
        "warnings": payload.get("warnings"),
        # TOC 段也必须进 hash：否则队列/未纳入清单变了而 ETag 没变，
        # 前端会拿到 304 并继续显示上一版的主数据缺口清单（那正是这块唯一的产出）。
        # ⚠ 但 `report_gap_minutes` / `data_mode` 是**由 now 推出来的**，每分钟必变 ——
        #   它们进 hash 就等于 ETag 每次都不同、一次 304 都打不中（与 as_of 同理）。
        #   真正随数据变的 `state`/`label`/`rows`/`excluded_groups` 仍然进 hash。
        "toc": _toc_hashable(payload.get("toc")),
        "config_version": (payload.get("meta") or {}).get("config_version"),
        "scope": (payload.get("meta") or {}).get("scope"),
    }
    body = json.dumps(hashed, sort_keys=True, ensure_ascii=False,
                      default=str)
    return hashlib.sha1(body.encode("utf-8")).hexdigest()[:16] + "." + _scope_tag()
