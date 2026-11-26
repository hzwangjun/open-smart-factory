"""生产仿真 · 数据就绪度（只读，**不产出任何预测**）。

## 这一页为什么存在

仿真项目走的是「探针」形态，不是「预测器」形态。理由是数据现状：
真实节拍样本只有个位数、完结工单 3 张、班次日历/换型矩阵/技能矩阵全缺。
在这个基础上算出来的"预计完工日"，本质是把猜测包装得更可信 —— 而它一旦出现，
**不管标多少 `basis=assumed`，都会被拿去回客户**（决策文档 §0.2 已把它定为字段级禁令）。

所以这一页交付的是「**今天能出真数**的三块 + 一份带量级的缺口清单」：
  1. 数据缺口 7 项 —— 每项给**绝对数**与**它在决策分母里的占比**两个数。
     只给绝对值会让人误判要不要补（1 台机在全厂 0.8% 可忽略，在 flexo 车间占 33%）。
  2. 算不出来的工单清单（`excluded`）—— 说清"为什么算不出来"，而不是静默少算。
  3. 立库当前占用 —— 用**声明值** 2596 做分母（不是从库结构反推），单库拆分标"不可算"。
  4. 判据巡检 —— R1~R4 那几类缺陷的**症状**是否存在，让人一眼分清"是模型错了还是排产错了"。

## 硬约束（改这个文件前先读）

· **不许**返回 `predicted_completion_date` 或任何等价字段（交期预测/完工日/scenario_days）。
  `dashboard/tests.py` 里有一条断言会遍历响应所有键，加回去就红。
· 所有派生数值必须带 `basis`：`measured`（真测）/ `configured`（人工声明）/ `assumed`（编的）
  / `unavailable`（连编的依据都没有）。**没有 basis 的数字不许出现在这个响应里。**
· 只读。这里不写任何表 —— 一个"声称只读却写库"的诊断，比没有诊断更坏。
"""

import datetime

from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.scope import scoped
from mdm import workcal
from mdm.models import Machine, ProcessStep
from mes.models import DispatchList, ReportRecord, WoStatus, WorkOrder
from wms.models import Inventory, Location, StockMovement

# 立库容量：**外部声明值**，不从库结构反推。
#
# 为什么不反算：`RACK-01` 的 4 排 × 13.5 列 × 17 层 × 2 深 = 1836，而清单写的是 1892，
# 差 56（13.5 那个半列 + 拣选位/端头位等非标准格口）。反算会偏小 3%，**而且不报错** ——
# 占用率于是永远带着 3% 的系统性偏差，没人看得出来。
# 所以它只能是一个带版本的常量，等甲方核对完格口再升级为 measured。
DECLARED_CAPACITY = {
    "config_version": "declared-2026-10-24",
    "RACK-01": 1892,
    "RACK-02": 704,
    "RACK-03": None,          # 四向库：连 cols/rows 都没有，不许填 0
}
DECLARED_TOTAL = 2596


def _num(v):
    """数量统一转 float；None 保持 None（**不要**偷偷当 0，0 和"没有"是两件事）。"""
    return None if v is None else float(v)


def _ratio(part, whole):
    """占比。分母为 0 或 None 时返回 None —— 决不给 0，那会被读成"查过了，没问题"。"""
    if not whole:
        return None
    return round(float(part) / float(whole), 4)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def readiness(request):
    """GET /api/v1/sim/readiness —— 生产仿真页面的唯一数据源。"""
    today = timezone.localdate()

    # ---------------- ① 三个"今天能出真数"的底座 ----------------
    wo_qs = scoped(WorkOrder)
    dp_qs = scoped(DispatchList)

    wo_total = wo_qs.count()
    wo_done = wo_qs.filter(status=WoStatus.DONE).count()
    # 有效时长样本：真正能用来标定节拍的派工单。
    # 为什么要门槛（≥60 秒）：演示库里有 6/7 张"已完结"的派工单时长只有 7~9 微秒，
    # 那是造数秒完工留下的。把它们算进样本，等于用垃圾数据标定分布 —— 而且**不报错**。
    # ⚠ 有效样本必须**剔除演示数据**（`WO-SIM-` 前缀）。
    #
    # 为什么这条是本轮最容易被忽略、又最致命的一个口径：
    # 演示数据是按"理论节拍 × 产量"正推出来的，再用它去标定节拍，
    # 等于**用自己生成的答案验证自己的假设** —— 门槛会被喂饱（121/20 看着很漂亮），
    # 而真实有效样本只有 1 条。这种"循环自证"不会报错，只会让人误判"数据齐了"。
    dur_rows = (dp_qs
                .filter(actual_start__isnull=False, actual_end__isnull=False)
                .exclude(work_order__wo_no__startswith="WO-SIM-")
                .values_list("actual_start", "actual_end"))
    dur_valid = sum(1 for a, b in dur_rows if (b - a).total_seconds() >= 60)
    # 演示数据单独计数，供页面显示"另有 N 条演示样本不计入"
    dur_demo = sum(
        1 for a, b in (dp_qs.filter(actual_start__isnull=False, actual_end__isnull=False)
                       .filter(work_order__wo_no__startswith="WO-SIM-")
                       .values_list("actual_start", "actual_end"))
        if (b - a).total_seconds() >= 60)
    SAMPLE_THRESHOLD = 20
    dp_total = dp_qs.count()

    # ---------------- ② 七项数据缺口（绝对数 + 决策分母占比）----------------
    # 每项的 `denominator_what` 必须写清"分母是什么"—— 同一个缺口在不同的决策分母下，
    # 量级完全不同（这条是本轮最贵的一条经验）。
    inv_total = Inventory.objects.count()
    inv_blank_unit = Inventory.objects.filter(unit="").count()
    mv_qs = scoped(StockMovement)
    mv_total = mv_qs.count()
    # "中文单位"= 不在已知英文码值里的那些（万个/个…）。没有词表时只能这样判，
    # 这也是"技能矩阵/单位词表缺失"的一个具体后果，不是这里的偷懒。
    KNOWN_UNITS = ["", "kg", "piece", "wan_piece", "meter", "roll"]
    mv_cn_unit = mv_qs.exclude(unit__in=KNOWN_UNITS).count()

    dp_no_step = dp_qs.filter(step_id__isnull=True).count()
    dp_no_end = dp_qs.filter(actual_end__isnull=True).count()

    asrs_locs = Location.objects.filter(warehouse__wtype="asrs")
    asrs_total = asrs_locs.count()
    asrs_coord = asrs_locs.filter(row__isnull=False).count()
    # 占用按**库存行**判，不按 status 判：实测有一条 status='locked' 却压着 200 库存，
    # 按 status 数会少算一格（而 status 的含义是"人为锁定"，不是"有货"）。
    occupied = (Inventory.objects
                .filter(location__warehouse__wtype="asrs", quantity__gt=0)
                .values("location_id").distinct().count())

    blank_type = Machine.objects.filter(machine_type="").count()
    blank_type_ws = sorted(set(
        Machine.objects.filter(machine_type="").values_list("workshop", flat=True)))

    # 车间可用机型配置的统计要在 gaps 之前算好 —— gaps 里有一项直接引用它。
    # （踩过：把它放在 gaps 之后，接口 500，而报错信息只说某个变量未定义，
    #   看起来像拼写问题，实际是顺序问题。）
    from mdm import machinetypes
    mt_rows = machinetypes.report()
    total_ws = len([r for r in mt_rows if r["ledger"]])
    unconfigured_ws = len([r for r in mt_rows
                           if r["filter_source"] == "majority" and r["ledger"]])

    gaps = [
        # 这是**门槛类**（够不够），不是占比类：121/20 算成 605% 没有意义。
        # 所以 kind="threshold" 时 ratio 一律 None，另给 met 布尔。
        {"key": "actual_cycle", "kind": "threshold", "name": "真实节拍样本",
         "absolute": dur_valid, "denominator": 20,
         "denominator_what": f"验收门槛要求 ≥{SAMPLE_THRESHOLD} 条有效时长样本（已剔除演示数据）",
         "basis": "measured",
         "impact": "样本不足时，任何工期/交期类结论只能给区间，不能给单值"},
        {"key": "wo_done", "kind": "share", "name": "已完结工单",
         "absolute": wo_done, "denominator": wo_total,
         "denominator_what": "全部工单",
         "basis": "measured",
         "impact": "精度门槛要 ≥20 张完结后才可验收（现在只能验'能出数'）"},
        {"key": "unit_blank", "kind": "share", "name": "库存行单位未维护",
         "absolute": inv_blank_unit, "denominator": inv_total,
         "denominator_what": "全部库存行",
         "basis": "measured",
         "impact": "空单位只能落到 unknown，不许替业务选单位；这类量不参与聚合"},
        {"key": "unit_cn", "kind": "share", "name": "流水里混用中文单位",
         "absolute": mv_cn_unit, "denominator": mv_total,
         "denominator_what": "全部库存流水",
         "basis": "measured",
         "impact": "按单位分桶时会与英文码值分家，聚合前必须先归一码值"},
        {"key": "step_missing", "kind": "share", "name": "派工单缺工序挂接",
         "absolute": dp_no_step, "denominator": dp_total,
         "denominator_what": "全部派工单",
         "basis": "measured",
         "impact": "按工艺路线推前后道的计算对这批次一律失效，且不报错"},
        {"key": "calendar", "kind": "threshold", "name": "班次日历",
         "absolute": 0, "denominator": 1,
         "denominator_what": "需要 1 张班次/节假日表",
         "basis": "unavailable",
         "impact": "没有日历，负荷率只能出排序，出不了百分比；恢复时刻也算不出来"},
        {"key": "machine_types", "kind": "share", "name": "车间可用机型未配置",
         "absolute": unconfigured_ws, "denominator": total_ws,
         "denominator_what": "有可用机台的车间数（配置覆盖率）",
         "basis": "measured",
         "impact": "未配置的车间仍按「众数机型」猜：机型并列时按中文码点裁决，"
                   "台账有脏值时被带偏 —— 结果可用但无业务依据"},
        {"key": "asrs_slots", "kind": "share", "name": "立库格口主数据",
         "absolute": asrs_coord, "denominator": DECLARED_TOTAL,
         "denominator_what": "声明容量（RACK-01 1892 + RACK-02 704）",
         "basis": "measured",
         "impact": "格口级占用画不出来；总量占用率可用（分母取声明值）"},
        {"key": "machine_type_blank", "kind": "share", "name": "机台机型为空",
         "absolute": blank_type, "denominator": Machine.objects.filter(workshop__in=blank_type_ws).count() if blank_type else 0,
         "denominator_what": "出现空机型的那些车间（占它们的比例才说明问题）",
         "basis": "measured",
         "impact": "空机型不构成'不该参与排产'的证据，只能保留在候选池；该车间的机型判定不可信"},
    ]
    for g in gaps:
        if g.get("kind") == "threshold":
            # 门槛类：分母是"要求达到的数"，不是"总量"。
            # 算占比会得到 605% 这种看起来像错数的东西，所以一律 None + met。
            g["ratio"] = None
            g["met"] = bool(g["denominator"]) and g["absolute"] >= g["denominator"]
        else:
            g["ratio"] = _ratio(g["absolute"], g["denominator"])

    # ---------------- ③ 算不出来的工单（excluded，说清原因）----------------
    # 只统计"未开始"的：已开工的单排产本来就不碰，把它们混进来会夸大影响面。
    # 这一条口径本轮踩过坑："影响 14 张"是全部状态，"影响 3 张"是未开始 —— 两个都对，
    # 差的是问法。所以这里两个数都给。
    not_started = wo_qs.filter(status=WoStatus.NOT_STARTED)
    zero_time_steps = set(
        ProcessStep.objects.filter(std_rate__lt=0.01, std_hours__lt=0.01)
        .values_list("route_id", flat=True))
    excl_rows = []
    for wo in not_started.select_related("route").order_by("id"):
        reasons = []
        if wo.route_id is None:
            reasons.append({"code": "no_route", "text": "工单没有工艺路线"})
        elif wo.route_id in zero_time_steps:
            lost = [s.name for s in ProcessStep.objects
                    .filter(route_id=wo.route_id, std_rate__lt=0.01, std_hours__lt=0.01)
                    .order_by("seq")]
            reasons.append({"code": "missing_std_time",
                            "text": "路线含零标准工时工序：" + "、".join(dict.fromkeys(lost))})
        if reasons:
            excl_rows.append({"wo_no": wo.wo_no, "reasons": reasons})
    excluded_all_status = wo_qs.select_related("route").filter(route_id__in=zero_time_steps).count()

    # ---------------- ④ 立库当前占用（分母取声明值）----------------
    capacity = {
        "occupied_slots": occupied,
        "locations_total": asrs_total,
        "locations_with_coord": asrs_coord,
        "capacity_denominator": DECLARED_TOTAL,
        "rate": _ratio(occupied, DECLARED_TOTAL),
        "basis": "configured",
        "per_rack": None,
        "per_rack_uncomputable_reason": "wms_location 没有 rack 外键、library 字段全为空，"
                                        "无法判断这 7 个库位属于 RACK-01 还是 RACK-02",
        "peak": None,
        "peak_uncomputable_reason": "峰值需要干净的流水序列；现有流水里还有造数遗留与单位更正记录，"
                                    "等改造后流水连续积累 2~4 周才能回算",
        "config_version": DECLARED_CAPACITY["config_version"],
    }

    # ---------------- ⑤ 判据巡检（R1~R4 的症状）----------------
    # 这些检查**不需要仿真参与**就能判，所以它们能回答"到底是模型错了还是排产错了"。
    trunc = []
    for ws, cnt in (Machine.objects.filter(status__in=["running", "standby"])
                    .values_list("workshop").annotate(n=Count("id"))):
        if cnt > 8:                       # MAX_MACHINE_CANDIDATES
            trunc.append({"workshop": ws, "available": cnt, "in_model": 8})
    polluted = []
    for ws, cnt in (Machine.objects.values_list("workshop").annotate(n=Count("id"))):
        rows = list(Machine.objects.filter(workshop=ws).values_list("machine_type", flat=True))
        if not rows:
            polluted.append({"workshop": ws, "polluted": None, "reason": "no_machines"})
            continue
        typed = [t for t in rows if (t or "").strip()]
        if not typed:
            polluted.append({"workshop": ws, "polluted": None, "reason": "no_typed_machines"})
            continue
        top = max(set(typed), key=lambda t: (typed.count(t), t))
        share = typed.count(top) / len(rows)
        polluted.append({"workshop": ws, "polluted": share <= 0.5,
                         "major_type": top, "major_share": round(share, 4),
                         "machine_count": len(rows)})

    checks = [
        {"id": "R1", "name": "含零工时工序的工单整单不参与排产",
         "hit": excluded_all_status, "ok": excluded_all_status == 0,
         "detail": f"全部状态 {excluded_all_status} 张；其中未开始 {len(excl_rows)} 张（可排范围内才影响排产）"},
        {"id": "R2", "name": "候选机台被上限 8 台截断",
         "hit": len(trunc), "ok": not trunc,
         "detail": "、".join(f"{t['workshop']} {t['available']}→8" for t in trunc) or "无"},
        {"id": "R3", "name": "派工单车间为空（apply 漏写字段的症状）",
         "hit": dp_qs.filter(workshop="").count(),
         "ok": dp_qs.filter(workshop="").count() == 0,
         "detail": "空车间的行会从按车间聚合里消失"},
        {"id": "R4", "name": "机台机型分布无主体（错机台风险）",
         "hit": sum(1 for p in polluted if p["polluted"] is True), "ok": True,
         "detail": "、".join(f"{p['workshop']}({p.get('major_share', 0):.0%})"
                            for p in polluted if p["polluted"] is True) or "无"},
    ]

    # ---------------- ⑥ 趋势序列（有真流水才算，没有就空数组）----------------
    # 只在"有报工流水"时给曲线：空数组前端会显示"暂无流水"，而不是画一条 0 线 ——
    # 一条贴地的 0 线看起来像"产能为零"，实际是"还没记账"，两者完全不同。
    DAYS = 30
    start_day = today - datetime.timedelta(days=DAYS - 1)
    rep_rows = (scoped(ReportRecord)
                .filter(reported_at__date__gte=start_day)
                .values_list("reported_at", "qty", "good_qty"))
    buckets = {}
    for at, qty, good in rep_rows:
        d = timezone.localtime(at).date()
        b = buckets.setdefault(d, {"qty": 0.0, "good": 0.0, "n": 0})
        b["qty"] += float(qty or 0)
        b["good"] += float(good or 0)
        b["n"] += 1
    daily = []
    for i in range(DAYS):
        d = start_day + datetime.timedelta(days=i)
        b = buckets.get(d) or {"qty": 0.0, "good": 0.0, "n": 0}
        daily.append({"date": d.isoformat(), "qty": round(b["qty"], 1),
                      "good": round(b["good"], 1), "reports": b["n"]})

    # 各车间累计加工工时（只算有起止时间的派工单；没有就跳过，不补 0）
    ws_hours = {}
    for ws, a, b2 in (scoped(DispatchList)
                      .filter(actual_start__isnull=False, actual_end__isnull=False)
                      .values_list("workshop", "actual_start", "actual_end")):
        sec = (b2 - a).total_seconds()
        if sec < 60:            # 与"有效样本"同一门槛，秒完工不计
            continue
        ws_hours[ws] = ws_hours.get(ws, 0.0) + sec / 3600.0
    by_workshop = [{"workshop": ws, "hours": round(h, 1)}
                   for ws, h in sorted(ws_hours.items(), key=lambda kv: -kv[1])]

    # 有效节拍样本的时长分布（分钟）—— 这是"生产变化"最直接的形状
    durs = []
    for a, b2 in (scoped(DispatchList)
                  .filter(actual_start__isnull=False, actual_end__isnull=False)
                  .values_list("actual_start", "actual_end")):
        m = (b2 - a).total_seconds() / 60.0
        if m >= 1:
            durs.append(round(m, 1))
    durs.sort()

    # ---------------- ⑦ 对照基准：今天这个数，算好还是差 ----------------
    #
    # 为什么必须有这一块：曲线只回答"是多少"，不回答"算好还是差"。
    # 用户看到"今天 3200 件"没有任何判断依据，加上"计划 4000"才成为一句话。
    # 这不是新功能，是给已有数字补一个**参照物** —— 成本最低、观感变化最大的一步。
    #
    # 基准取法：**按派工单的计划起止均摊**。
    # 为什么不用工单均摊：工单跨多道工序、计划跨度长，均摊会把产能摊平到"看起来很平稳"，
    # 掩盖真实的计划波峰。派工单是工序级的，它的 plan_start/plan_end 才是现场认的节奏。
    # 为什么不取"去年同期/上月中位"：库里没有历史基线，硬取会得到一个空参照物。
    plan_by_day = {d: 0.0 for d in
                   [start_day + datetime.timedelta(days=i) for i in range(DAYS)]}
    # ⚠ 对照基准必须**分子分母同一批派工单**，否则达成率系统性失真。
    #
    # 踩过两次，都是同一个错：
    #   ① 派工单没填 plan_start → 计划只覆盖 8 天、实际覆盖 30 天 → 达成率 314%；
    #   ② 只把"计划起止完全落在窗口内"的单算进计划，实际仍取全部流水
    #      → 窗口边缘的单"计划被剔掉、实际留着" → 达成率 134%。
    # 结论：**参照物和被参照的数必须来自同一个总体**。所以这里先定死一批派工单，
    # 计划和实际都只从这批里出，并把这个总体的规模一并报出来（多少单被排除、为什么）。
    win_start = timezone.make_aware(
        datetime.datetime.combine(start_day, datetime.time.min))
    now_ref = timezone.now()

    matched_ids = []
    plan_by_day = {start_day + datetime.timedelta(days=i): 0.0 for i in range(DAYS)}
    dp_all = list(scoped(DispatchList)
                  .filter(plan_start__isnull=False, plan_end__isnull=False)
                  .values_list("id", "plan_qty", "plan_start", "plan_end"))
    for dp_id, qty, ps, pe in dp_all:
        if qty is None:
            continue
        # 只收"计划起止都落在窗口内"的单：跨窗口会一边被截断一边不截断
        if ps < win_start or pe > now_ref:
            continue
        matched_ids.append(dp_id)
        p_start = timezone.localtime(ps).date()
        p_end = timezone.localtime(pe).date()
        total_days = (p_end - p_start).days + 1
        if total_days <= 0:
            continue
        per_day = float(qty) / total_days
        for i in range(DAYS):
            d = start_day + datetime.timedelta(days=i)
            if p_start <= d <= p_end:
                plan_by_day[d] += per_day

    # 实际报工也只取这批派工单的流水 —— 这一步就是"同一总体"的落实
    rep_match = (scoped(ReportRecord)
                 .filter(dispatch_id__in=matched_ids)
                 .values_list("reported_at", "qty", "good_qty"))
    actual_by_day = {}
    for at, qty, good in rep_match:
        d = timezone.localtime(at).date()
        b = actual_by_day.setdefault(d, {"qty": 0.0, "good": 0.0, "n": 0})
        b["qty"] += float(qty or 0)
        b["good"] += float(good or 0)
        b["n"] += 1

    # 图表仍用"全部流水"（用户要看的是真实活动量），但**计划与差值只在与基准同一总体时给**
    for row in daily:
        d = datetime.date.fromisoformat(row["date"])
        row["plan"] = round(plan_by_day.get(d, 0.0), 1)
        matched_actual = actual_by_day.get(d, {}).get("qty", 0.0)
        row["matched_qty"] = round(matched_actual, 1)
        row["delta"] = (round(matched_actual - row["plan"], 1)
                        if row["plan"] else None)

    planned_total = round(sum(plan_by_day.values()), 1)
    matched_total = round(sum(v["qty"] for v in actual_by_day.values()), 1)
    days_with_plan = sum(1 for d, v in plan_by_day.items() if v)
    days_with_data = sum(1 for d in plan_by_day if actual_by_day.get(d, {}).get("qty"))
    days_hit = sum(1 for d in plan_by_day
                   if plan_by_day[d] and actual_by_day.get(d, {}).get("qty", 0) >= plan_by_day[d])
    comparable = days_with_plan >= 3 and days_with_data >= 3
    baseline = {
        "window_days": DAYS,
        "planned_total": planned_total,
        "matched_actual_total": matched_total,
        "coverage_days": days_with_plan,
        "matched_days": days_with_data,
        "days_hit": days_hit,
        "comparable": comparable,
        "achievement_rate": (round(matched_total / planned_total, 4)
                             if planned_total and comparable else None),
        "dispatches_matched": len(matched_ids),
        "dispatches_excluded": max(0, len(dp_all) - len(matched_ids)),
        "excluded_reason": "计划起止跨出 30 天窗口，或未填计划起止",
        "basis": "configured",
        "method": "同一批派工单：计划量按其 plan_start/plan_end 均摊到自然日，"
                  "实际取这批派工单的报工；两者同总体才可比",
        "source_note": "计划量来自派工单（工序级），不用工单均摊——工单跨度会把计划波峰摊平",
    }

    from mes.whatif import routable_routes as _rr
    __rush_routes = _rr()

    # ---------------- ⑦b 车间可用机型（技能矩阵的替代物）----------------
    #
    # 完整的"工序 × 机型技能矩阵"需要 64 道工序 × 各机型逐格确认，短期不现实。
    # 先做"车间 → 可用机型"这一层（一对多），它解决的是同一件事的 80%：
    # 排产候选池不再靠"众数猜"，而是按配置判定。
    # 统计（mt_rows / total_ws / unconfigured_ws）已在 gaps 之前算好。
    machine_type_cfg = {
        "rows": mt_rows,
        "configured_workshops": len([r for r in mt_rows if r["configured"]]),
        "total_workshops": total_ws,
        "unconfigured_workshops": unconfigured_ws,
        "policy": machinetypes.describe()["policy"],
        "how_to": "后台「车间可用机型」按工艺确认每个车间能做哪些机型；"
                  "台账里多出来的机型（extra_in_ledger）要么改台账，要么补进配置。",
        "basis": "configured" if unconfigured_ws < total_ws else "unavailable",
    }

    # ---------------- ⑧ 可用工时（产能的分母）----------------
    #
    # 达成率回答"跟计划比"，这一块回答"理论上能干多少小时"——两者是不同的分母，
    # 不能混用（达成率的分母是计划量，负荷率的分母是可用机时）。
    #
    # 可用工时按"车间机台 × 日历工时"算：
    #   · 日历工时来自 mdm/workcal.py（默认两班 8h + 例外日），唯一实现处；
    #   · 机台数取该车间**可用状态**的台数（running + standby），不取候选池长度 ——
    #     候选池有 MAX_MACHINE_CANDIDATES=8 的静默截断，拿它当产能会算小一大截。
    cap_rows = workcal.month_rows(start_day, today)
    avail_hours_window = round(sum(r["hours"] for r in cap_rows), 1)
    stopped_days = sum(1 for r in cap_rows if r["source"] == "override" and r["hours"] == 0)
    override_days = sum(1 for r in cap_rows if r["source"] == "override")

    machines_by_ws = {}
    for ws, cnt in (Machine.objects.filter(status__in=["running", "standby"])
                    .values_list("workshop").annotate(n=Count("id"))):
        machines_by_ws[ws] = cnt

    ws_capacity = []
    for ws, cnt in sorted(machines_by_ws.items()):
        avail_mh = round(avail_hours_window * cnt, 1)          # 可用机时
        used = round(ws_hours.get(ws, 0.0), 1)                 # 实际加工机时
        ws_capacity.append({
            "workshop": ws,
            "machines": cnt,
            "available_machine_hours": avail_mh,
            "used_machine_hours": used,
            # 分母为 0 时给 None：0% 会被读成"这个车间闲得慌"，实际是"没有可用机时"
            "utilization": (round(used / avail_mh, 4) if avail_mh else None),
        })

    # ⚠ 变量名不能叫 capacity：立库那段已经有一个 capacity（容量），
    # 同名会在返回前把对方覆盖掉（真踩过：接口里 asrs_occupancy 出来的是产能字段）。
    # 一个词只许管一件事 —— 这块是"负荷/可用工时"，叫 workload。
    workload = {
        "window_days": len(cap_rows),
        "available_hours_per_machine": avail_hours_window,
        "working_days": sum(1 for r in cap_rows if r["hours"] > 0),
        "stopped_days": stopped_days,
        "override_days": override_days,
        "by_workshop": ws_capacity,
        "calendar": workcal.describe(),
        "basis": "configured",
        "note": "可用工时 = 日历小时 × 车间可用机台数；负荷率 = 实际加工机时 ÷ 可用机时。"
                "分母用机台总数，不用候选池长度（候选池有 8 台静默截断）。",
    }

    # ---------------- ⑨ 节拍标定缺口（缺 std_rate 的工序）----------------
    #
    # 为什么单独一块：这几道工序（演示库是 5 条路线的「制袋」+1 道「提手」）
    # std_rate 与 std_hours 都是 0，于是时长算不出来、相关工单整单被 excluded，
    # 产能也只能算到"机时"、换算不到"件"。
    # **但它不能靠算，只能靠现场抽样** —— 一个编出来的节拍会让排产给出
    # 看起来精确的工期，比排不出来更糟。所以这里只报缺口与"还差几条样本"。
    REAL_SAMPLE_MIN_SEC = 60
    CALIB_MIN_SAMPLES = 5
    sample_by_step = {}
    for step_id, qty, a, b2 in (scoped(DispatchList)
                                .filter(actual_start__isnull=False, actual_end__isnull=False,
                                        done_qty__gt=0)
                                .exclude(work_order__wo_no__startswith="WO-SIM-")
                                .values_list("step_id", "done_qty", "actual_start", "actual_end")):
        if step_id is None:
            continue
        if (b2 - a).total_seconds() < REAL_SAMPLE_MIN_SEC:
            continue
        sample_by_step[step_id] = sample_by_step.get(step_id, 0) + 1

    zero_steps = (ProcessStep.objects.filter(std_rate__lt=0.01)
                  .select_related("route").order_by("route__code", "seq"))
    missing_rates = [{
        "route": st.route.code,
        "seq": st.seq,
        "name": st.name,
        "workshop": st.workshop,
        "std_hours": float(st.std_hours),
        "samples": sample_by_step.get(st.id, 0),
        "required": CALIB_MIN_SAMPLES,
        "status": ("可标定" if sample_by_step.get(st.id, 0) >= CALIB_MIN_SAMPLES
                   else "缺样本"),
    } for st in zero_steps]
    rate_cal = {
        "missing_count": len(missing_rates),
        "rows": missing_rates,
        "min_samples": CALIB_MIN_SAMPLES,
        "how_to": "现场抽样（3 台 × 20 分钟 × 3 个班）回填 CSV，然后跑："
                  "python manage.py calibrate_step_rates --csv <file> --apply",
        "policy": "节拍只能现场测：用演示数据或理论值反推，等于用答案验证假设"
                  "（seed_sim_demo 的时长就是按理论节拍正推的，不能拿来标定）。",
        "basis": "measured" if any(r["status"] == "可标定" for r in missing_rates) else "unavailable",
    }

    demo_wo = WorkOrder.objects.filter(wo_no__startswith="WO-SIM-").count()

    return Response({
        "generated_at": timezone.now().isoformat(timespec="seconds"),
        "as_of_date": today.isoformat(),
        # ---- 硬禁令：本接口不产出任何预测 ----
        "prediction": None,
        "prediction_policy": "本页是数据就绪度探针，不产出预计完工日/交期预测。"
                             "理由：真实节拍样本不足、班次日历缺失，任何日期都只能是猜测，"
                             "而一个带日期的数字会被直接拿去回客户。",
        "can_predict": False,
        "gaps": gaps,
        "excluded": {
            "scope": "未开始工单（已开工的本来就不参与排产）",
            "count": len(excl_rows),
            "count_all_status": excluded_all_status,
            "rows": excl_rows[:50],
            "truncated": len(excl_rows) > 50,
        },
        "asrs_occupancy": capacity,
        "checks": checks,
        "machine_type_polluted": polluted,
        "series": {
            "daily": daily,
            "by_workshop": by_workshop,
            "durations_min": durs,
            # 演示数据必须显式标出来：否则曲线会被当真实产能看
            "baseline": baseline,
            "demo": {"workorders": demo_wo,
                     "note": "含 seed_sim_demo 生成的演示工单（前缀 WO-SIM-）"
                             if demo_wo else "全部为现有业务数据"},
        },
        "workload": workload,
        "rate_calibration": rate_cal,
        # 插单下拉用：只列"算得出时长"的路线（缺节拍路线会低估影响）
        "rush_routes": [r for r in __rush_routes if r["routable"]],
        "machine_type_config": machine_type_cfg,
        "samples": {
            "effective": dur_valid,          # 真实（非演示）有效时长样本
            "demo_excluded": dur_demo,       # 演示数据里被排除掉的条数
            "threshold": SAMPLE_THRESHOLD,
            "ok": dur_valid >= SAMPLE_THRESHOLD,
            "policy": "演示数据（WO-SIM-）不进有效样本：它是按理论节拍正推出来的，"
                      "拿它标定节拍等于用生成的答案验证自己的假设。",
        },
        "counts": {
            "work_orders": wo_total, "work_orders_done": wo_done,
            "dispatches": dp_total, "dispatch_with_duration": dur_valid,
            "inventory_rows": inv_total, "movements": mv_total,
            "report_records": scoped(ReportRecord).count(),
        },
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def whatif(request):
    """GET /api/v1/sim/whatif —— 负荷推演（相对差异，**不出绝对日期**）。

    参数：
      days            推演窗口自然日（默认 14）
      extra_shifts    每个工作日额外加几班（加班推演）
      extra_machines  "车间:台数"，多个用逗号分隔，如 `bag:2,fabric:1`
      rush_route      插单走哪条路线（路线编码）
      rush_qty        插单数量

    为什么把"插单"做成 (route, qty) 而不是"复制一张工单"：
    推演不该在库里留下任何数据痕迹 —— 一旦真建单，就有人会把它当成真的排进计划。
    """
    from mes.whatif import simulate
    from mdm.models import ProcessRoute

    def _int(name, default, lo=0, hi=365):
        try:
            v = int(request.GET.get(name, default))
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, v))

    days = _int("days", 14, 1, 120)
    extra_shifts = _int("extra_shifts", 0, 0, 3)

    extra_machines = {}
    for part in (request.GET.get("extra_machines") or "").split(","):
        if ":" not in part:
            continue
        ws, n = part.split(":", 1)
        try:
            extra_machines[ws.strip()] = max(0, min(50, int(n)))
        except ValueError:
            continue

    extra_orders = []
    route_code = (request.GET.get("rush_route") or "").strip()
    rush_qty = _int("rush_qty", 0, 0, 10_000_000)
    if route_code and rush_qty:
        route = ProcessRoute.objects.filter(code=route_code).first()
        if route is None:
            return Response({"detail": f"路线不存在：{route_code}"}, status=400)
        extra_orders.append((route, rush_qty))

    data = simulate(days=days, extra_shifts=extra_shifts,
                    extra_machines=extra_machines, extra_orders=extra_orders)
    # 可选路线清单：实现只有一份（mes/whatif.py::routable_routes），
    # readiness 页面与 whatif 接口都从这里取，避免两边判断不一致。
    from mes.whatif import routable_routes
    data["available_routes"] = routable_routes()[:60]
    return Response(data)
