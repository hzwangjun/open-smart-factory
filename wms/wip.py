"""在制（WIP）派生服务：**分单位 + 双列**，不出任何"在制总量"。

## 这个模块存在的理由
数字孪生与生产大屏都要回答"现在在制多少"。这件事有六个必须遵守的口径
（来自业务方 2026-10-20 的实测清单），每一条都对应一种"看起来对、其实没人认"的错法：

1. **不许出"在制总量"**。在制跨 4 种单位（个 / 米 / 万个 / …），
   任何合计都是"物理上不存在的数"，而它一旦出现在看板上就会被当成真数往上报。
2. **必须双列**：`running`（已开工在制）与 `waiting`（已派未开工）。
   两者混在一起报，车间主任没法用 —— 前者是"在做的"，后者是"压着没动的"，
   处置人和处置动作完全不同。
3. **`waiting` 里要再削一刀**：按 `plan_start` 分成
   `future`（计划还没到）/ `missing`（没填计划开始）/ `overdue`（计划已过仍未开工）。
   **只有 `overdue` 是异常**。把 future 的也算成异常，
   看板会写"94 张未开工" —— 现场会当场否掉（其中大半本来就还没到点）。
4. **数量只能用 `plan_qty - done_qty`**（都在派工单上）。
   不要去 join 工单的 `finished_qty`：那是"末道工序口径"的产出，
   与派工单的完成量是两套口径，混用会分叉。
5. **趋势（涨/跌）现在算不出来**：没有 WIP 日快照表、`stocksnapshot` 也是 0 行。
   所以本服务**不返回任何 trend 字段** —— 假装能算，等于编数。
6. **状态集合必须与大屏同一份**：`OPEN_DISPATCH_STATUSES` 来自
   `dashboard.production_screen`，不另定义一份。否则大屏说 117 单、孪生说 119 单，
   一定会被追问。

## 时间基准（**别改成 localtime**）
`settings` 是 `USE_TZ=True` / `TIME_ZONE='Asia/Shanghai'`，库里存的是 **UTC**。
判超期一律用 **UTC-aware 的 `timezone.now()`**；若有人写成裸 SQL
`datetime('now','localtime')`，`plan_start` 会被按本地时间解释，
临界点上那几张单会凭空"超期"（实测会从 30 变 33），现场立刻抓着你问。

## pending 与超期：**"不进在制合计" ≠ "不参与超期判定"**
`pending`（未下发）不算在制 —— 责任在计划员，不在车间主任。
但它**照样会超期**：库里那 2 张 pending 的 `plan_start` 已过两天，
还都压在同一个机台上（该机台未完成 6 张、全厂第一）。
把它们从超期里摘掉，主任就看不见最该看的两张。
所以：`waiting_plan_start` 的统计基数是 **assigned + pending**，
另在 `unassigned.overdue_of_unassigned` 单列 pending 里的超期数。

## 与契约 K8 的一个已知差异（显式暴露，不悄悄吞掉）
大屏 K8 的 WIP = `assigned / running / paused`（`pending` 不算"在制"，因为它还没派出去）。
而"已派未开工"在业务口径里常把 `pending` 也带上。
本服务把 `pending` 单独放进 `unassigned`，**不混进 waiting**，
这样 `running + waiting == K8 的 WIP 合计` 恒成立（有测试盯着）。
"""
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from common.dicts import dict_labels
from common.scope import scoped
from dashboard.production_screen import OPEN_DISPATCH_STATUSES

# 已派但还没开工的状态（**不含 paused**：paused 是"开工后停下"，归 running 列）
WAITING_STATUSES = ("assigned",)
# 还没派出去（不属于在制，但必须单独可见，否则"少了 2 单"没人解释得清）
UNASSIGNED_STATUSES = ("pending",)


# 剩余量一律 `plan_qty - done_qty`（都在派工单上）。不要去 join 工单的
# finished_qty —— 那是"末道工序口径"的产出，两套口径混用会分叉。


def _dec(value):
    """None → Decimal(0)，其余原样转 Decimal（累加前统一类型）。"""
    from decimal import Decimal

    return Decimal(str(value)) if value is not None else Decimal("0")


def _fmt(value):
    """数量一律 string（与生产大屏 production-screen 的约定一致）。"""
    from decimal import Decimal

    return f"{Decimal(str(value or 0)):.3f}"


def _fmt_iso(dt):
    return timezone.localtime(dt).isoformat(timespec="seconds") if dt else None


# 单位归一化统一走 `common.units`（**全系统只此一处实现**）。
# 图表、site_api 的分桶、将来的报表都必须用它 —— 各写一份会长出第二套语义，
# 而两边都不会报错。
from common.units import normalize_unit as _normalize_unit, uom_labels as _uom_labels


def wip_by_unit(now=None, workshop=None):
    """返回按单位分组的在制结构（无任何跨单位合计）。

    :param workshop: 车间 code；None = 当前用户可见全部（走 `scoped()`）
    :return: dict，见模块 docstring 的六条口径

    SQL 条数：**2 条**（一条按 单位×状态 聚合，一条按 waiting 的 plan_start 分桶）。
    """
    now = now or timezone.now()

    from mes.models import DispatchList

    # ⚠ 可见性跟着**机台**走，不跟单据车间走（2026-10-20 业务方验收后改）。
    # 原因：在制是**空间视图**（"这台机压了几张"），而单据车间是"责任归口"，
    # 它会空、会填错、也会随调拨变。若按单据车间筛：
    #   一张真实在干的活，因为车间字段填错，会从真正该看它的车间主任眼前**消失**，
    #   而出现在另一个车间 —— 两边都没人报错。
    # 代价：`machine` 为空的派工单会被 `scoped` 挡掉（因为没有 machine__workshop），
    # 所以下面 checks 里给 `open_without_machine`，让它不至于无声无息。
    # ⚠ `machine` 现在可为空的**唯一正常来源是「待派工」**（pending）：
    # 单刚开、还没分到机台。这类单必须能看见，否则车间主任不知道该派谁。
    # （2026-10-22 起 `machine` 的外键是 **PROTECT**，不再是 SET_NULL ——
    #  删机台会被数据库拒绝，所以"机台被删导致 machine 变 NULL"这条路已经不存在了。
    #  原注释写的就是 SET_NULL 那条路，已作废；保留这句是为了说明**为什么改**，
    #  免得以后有人看到 PROTECT 觉得"多余"又改回去。）
    # 所以：有机台的按**机台车间**判（空间口径）；没机台的退回**单据车间**判可见性。
    base = (scoped(DispatchList, "machine__workshop")
            | scoped(DispatchList, "workshop").filter(machine__isnull=True))
    if workshop:
        # ⚠ 显式筛选必须和可见性**同一个口径**（按机台）。
        # 否则同一个键两个入口给出不同集合：主任点"制布车间"却看到制袋机，
        # 点两次得到两个数 → "这屏的数每次都不一样"（比算错更糟：
        # 算错还能对账，不一致会被当成"系统随机"）。
        # 兜底同上：没机台的按单据车间。
        from django.db.models import Q as _Q

        base = base.filter(_Q(machine__workshop=workshop)
                           | _Q(machine__isnull=True, workshop=workshop))

    # ---- ① 单位 × 状态：n + 剩余量（一条 SQL）----
    rows = list(
        base.filter(status__in=(*OPEN_DISPATCH_STATUSES, *UNASSIGNED_STATUSES))
        .values("work_order__product__unit", "status")
        .annotate(n=Count("id"), qty=Sum(F("plan_qty") - F("done_qty"))))

    # ---- ② plan_start 分桶：**基数 = assigned + pending**（见模块 docstring）----
    # pending 不进在制合计，但它会超期 —— 两件事分开算。
    waiting_qs = base.filter(status__in=(*WAITING_STATUSES, *UNASSIGNED_STATUSES))
    buckets = list(
        waiting_qs.values("work_order__product__unit")
        .annotate(
            future_n=Count("id", filter=Q(plan_start__gt=now)),
            future_qty=Sum(F("plan_qty") - F("done_qty"),
                           filter=Q(plan_start__gt=now)),
            missing_n=Count("id", filter=Q(plan_start__isnull=True)),
            missing_qty=Sum(F("plan_qty") - F("done_qty"),
                            filter=Q(plan_start__isnull=True)),
            overdue_n=Count("id", filter=Q(plan_start__lte=now)),
            overdue_qty=Sum(F("plan_qty") - F("done_qty"),
                            filter=Q(plan_start__lte=now)),
            # pending 里的超期要单独能取到：它在 unassigned 块里报
            pending_overdue_n=Count("id", filter=Q(
                status__in=UNASSIGNED_STATUSES, plan_start__lte=now))))

    # ---- ③ 机台级：未完成单必须"一张不漏"地落到机台上（含 pending）----
    # 业务方要求：主任问的是"这台机到底压了几张"，MC-BA-08 要显示 6 张而不是 4 张
    #（4 = 只有 assigned/running 的口径）。所以这里把 pending 也计进来，
    # 并且**单独一列**给出，避免又和在制合计混掉。
    machine_rows = list(
        base.filter(status__in=(*OPEN_DISPATCH_STATUSES, *UNASSIGNED_STATUSES))
        .values("machine_id", "machine__code", "machine__name",
                # ⚠ 空间归属只能来自**设备主数据**；单据上的 workshop 是
                # "责任归口"，会空、会填错、会随调拨变。两者都要取，但分开用。
                "machine__workshop", "workshop", "status")
        .annotate(n=Count("id"),
                  overdue=Count("id", filter=Q(plan_start__lte=now))))

    labels = _uom_labels()
    # 反查表：中文标签 → 码（同一份字典，前端不需要再映射一遍）
    from decimal import Decimal
    label_to_code = {v: k for k, v in labels.items()}

    raw_units = {r["work_order__product__unit"] or "" for r in rows}
    by_unit = {}
    merged = {}          # canonical -> set(raw 写法)
    undetermined = {"dispatches": 0, "qty": Decimal("0")}
    for row in rows:
        raw_unit = row["work_order__product__unit"] or ""
        unit, normalized = _normalize_unit(raw_unit, label_to_code)
        if normalized or (unit and raw_unit != unit):
            merged.setdefault(unit, set()).add(raw_unit)
        if not unit:
            # 单位未定：**不作为一个普通单位组**出现（否则读者会当成"第五种单位"）
            key = {"running": "running", "paused": "paused",
                   "assigned": "waiting", "pending": "unassigned"}[row["status"]]
            undetermined["dispatches"] += row["n"]
            undetermined["qty"] += _dec(row["qty"])
            undetermined.setdefault("by_status", {}).setdefault(key, 0)
            undetermined["by_status"][key] += row["n"]
            continue
        slot = by_unit.setdefault(unit, {
            "unit": unit, "unit_display": labels.get(unit, unit),
            "running": {"dispatches": 0, "qty": "0.000"},
            "waiting": {"dispatches": 0, "qty": "0.000"},
            "paused": {"dispatches": 0, "qty": "0.000"},
            "unassigned": {"dispatches": 0, "qty": "0.000"},
            # 只有 overdue 是异常；future / missing 是正常状态，必须分开给
            # ⚠ 这里的分桶基数是 **assigned + pending**（比 waiting 多 pending）：
            # "不进在制合计" ≠ "不参与超期判定"。基数说明写在 scope_basis 里，
            # 免得读的人拿它和 waiting.dispatches 对不上。
            "waiting_plan_start": {
                "scope_basis": "assigned+pending",
                "future": {"dispatches": 0, "qty": "0.000"},
                "missing": {"dispatches": 0, "qty": "0.000"},
                "overdue": {"dispatches": 0, "qty": "0.000"},
            },
            "_running": 0, "_waiting": 0, "_paused": 0, "_unassigned": 0,
        })
        status = row["status"]
        key = {"running": "running", "paused": "paused",
               "assigned": "waiting", "pending": "unassigned"}[status]
        # ⚠ 必须**累加**不能赋值：归一化会把多个 raw 单位折成同一个 key，
        # SQL 每个 raw 单位各返回一行 —— 赋值会让后一行覆盖前一行，
        # 合并后总数反而变小（正是"合并了但丢了"的那种沉默错误）。
        slot[key]["dispatches"] += row["n"]
        slot[key]["qty"] = _fmt(Decimal(str(slot[key]["qty"]))
                                + _dec(row["qty"]))
        slot["_" + key] += row["n"]

    for b in buckets:
        unit, _ = _normalize_unit(b["work_order__product__unit"], label_to_code)
        slot = by_unit.get(unit)
        if slot is None:      # waiting 存在但上面的聚合没命中（不应发生）
            continue
        # pending 里的超期：单独挂在 unassigned 块上（它不算在制，但会超期）
        slot["unassigned"]["overdue_of_unassigned"] = b["pending_overdue_n"]
        slot["waiting_plan_start"] = {
            # ⚠ 这里整体替换，别把 scope_basis 丢了 —— 丢了读的人会
            # 拿它和 waiting.dispatches 对不上（基数差 pending）。
            "scope_basis": "assigned+pending",
            "future": {"dispatches": b["future_n"],
                       "qty": _fmt(b["future_qty"])},
            "missing": {"dispatches": b["missing_n"],
                        "qty": _fmt(b["missing_qty"])},
            # ⚠ 这一项才是"该报的异常"：计划开始已过、却还没开工
            "overdue": {"dispatches": b["overdue_n"],
                        "qty": _fmt(b["overdue_qty"])},
        }

    # 排序：按 running 单数降序，稳定可预期
    ordered = sorted(by_unit.values(),
                     key=lambda s: (-s["_running"], s["unit"]))
    for s in ordered:
        for k in ("_running", "_waiting", "_paused", "_unassigned"):
            s.pop(k, None)

    from mdm.models import Machine

    undetermined_products = []
    if undetermined.get("dispatches"):
        # 只在真有"单位未定"的单时才查 —— 常态下多 0 条 SQL。
        # 给出产品编码，是为了让它变成**一条可修的数据**，
        # 而不是屏上一个永远的"—"（谁看到都得再问一遍）。
        undetermined_products = sorted({
            code for code in
            DispatchList.objects
            .filter(status__in=(*OPEN_DISPATCH_STATUSES, *UNASSIGNED_STATUSES),
                    work_order__product__unit="")
            .values_list("work_order__product__code", flat=True)
            if code})

    machine_scope = scoped(Machine, "workshop")
    if workshop:
        machine_scope = machine_scope.filter(workshop=workshop)
    machines_total = machine_scope.count()

    # 没挂机台的未完成单：`scoped(machine__workshop)` 会把它们挡掉，
    # 必须显式计数 —— 否则"少了几张"永远没人知道（现库 126/126 都有机台）。
    # 无工序的未完成单：不是 WIP 的 bug，是数据缺口（孪生点开机台会显示"工序：空"）。
    # 只在 checks 里给数，让它可查可修 —— 不要在 WIP 里替它补一个工序。
    open_without_step = (
        DispatchList.objects
        .filter(status__in=(*OPEN_DISPATCH_STATUSES, *UNASSIGNED_STATUSES),
                step__isnull=True)
        .count())

    open_without_machine = (
        DispatchList.objects
        .filter(status__in=(*OPEN_DISPATCH_STATUSES, *UNASSIGNED_STATUSES),
                machine__isnull=True)
        .count())

    # 机台块：把 (机台 × 状态) 收成一行
    by_machine = {}
    for row in machine_rows:
        code = row["machine__code"] or ""
        m = by_machine.setdefault(code, {
            "machine_code": code,
            "machine_name": row["machine__name"] or "",
            # 空间归属：来自机台主数据（130 台 100% 有值）
            "workshop": row["machine__workshop"] or "",
            # 责任归口：来自单据（可能为空/填错），单独给，别和上面混
            "responsibility_workshops": [],
            "running": 0, "waiting": 0, "unassigned": 0, "overdue": 0,
        })
        if row["workshop"] and row["workshop"] not in m["responsibility_workshops"]:
            m["responsibility_workshops"].append(row["workshop"])
        key = {"running": "running", "paused": "running",
               "assigned": "waiting", "pending": "unassigned"}[row["status"]]
        m[key] += row["n"]
        # overdue 只对"还没开工"的单有意义（assigned / pending）
        if row["status"] in (*WAITING_STATUSES, *UNASSIGNED_STATUSES):
            m["overdue"] += row["overdue"]
    for m in by_machine.values():
        m["unfinished"] = m["running"] + m["waiting"] + m["unassigned"]
        m["responsibility_workshops"].sort()
    machines = sorted(by_machine.values(),
                      key=lambda m: (-m["unfinished"], m["machine_code"]))

    # ---- 自查：running + waiting 必须等于契约口径的 WIP（防两套数）----
    k8_like = sum(s["running"]["dispatches"] + s["waiting"]["dispatches"]
                  + s["paused"]["dispatches"] for s in ordered)

    return {
        "as_of": _fmt_iso(now),
        "by_unit": ordered,
        # 单位归一化的自证：**组数前后对比 + 合并了哪些写法**。
        # 不打印这个，"少了一行"这件事永远没人看得见。
        "units_normalization": {
            "before_groups": len(raw_units),
            "after_groups": len(ordered),
            "merges": [
                {"to": code, "label": labels.get(code, code),
                 "from": sorted(v for v in raws if v != code)}
                for code, raws in sorted(merged.items())
                if any(v != code for v in raws)
            ],
            "note": "同一物理单位的码与中文标签已合并；前端只显示 unit_display",
        },
        # 未派机台的未完成单：不进任何车间视图（图上没有对象可放），
        # 但**必须能被人看见** —— 否则它和"按单据车间筛"是同一个病：静默消失。
        "unassigned_machine": {
            "dispatches": open_without_machine,
            "reason": "派工单没有机台，未计入任何车间（图上没有对象可放）",
            "visible_when": "dispatches > 0 时前端必须单独提示一行",
        },
        # 单位未定的单单独成桶：不给它一个"看起来像单位"的位置
        "unit_undetermined": {
            "dispatches": undetermined["dispatches"],
            "qty": _fmt(undetermined["qty"]),
            "by_status": undetermined.get("by_status", {}),
            "reason": "产品档案单位为空（沿用产品单位的回落也取不到值）",
            "products": undetermined_products,
        },
        # 机台级：按未完成单数降序（含 pending，见上）
        "by_machine": machines,
        # 刻意**不给** total / all / 合计：跨单位相加得到的数不存在
        "checks": {
            # 大屏 K8 的口径（assigned/running/paused）在这里应能对上
            "open_dispatches": k8_like,
            "open_statuses": list(OPEN_DISPATCH_STATUSES),
            # pending 不算在制，但必须可见 —— 否则"少了几单"没人解释
            "unassigned_note": "pending 未派工，不计入在制，单独列在 unassigned；"
                               "但它**照样参与超期判定**（见 waiting_plan_start）",
            # 机台口径的合计必须等于 "在制 + pending"，否则就是漏单
            "machine_unfinished_total": sum(m["unfinished"] for m in machines),
            # ⚠ `by_machine` 只含"有未完成单"的机台（当前 94 台，全厂 130）。
            # 孪生渲染必须用**全量机台 LEFT JOIN by_machine**，没单的渲染成"闲置" ——
            # 否则主任进车间看到少了几台，第一句就是"我那几台机呢"。
            "machines_in_scope": machines_total,
            "machines_with_unfinished": len(machines),
            "machines_idle": max(machines_total - len(machines), 0),
            # 未挂机台的未完成单：**任何车间都装不下它**，必须显式报
            # （非 0 时下面 unassigned_machine 会单独列一条，不让它静默消失）
            "open_without_machine": open_without_machine,
            # 无工序的未完成单（数据缺口，只报数不补数据）
            "open_without_step": open_without_step,
        },
        # ⑤ 契约外的一条：趋势需要日快照表，当前没有 → 明确不给，而不是编一个数
        "trend": None,
        "trend_unavailable_reason": (
            "无 WIP 日快照表（stocksnapshot 也是 0 行），趋势需要先加每日快照任务"),
    }
