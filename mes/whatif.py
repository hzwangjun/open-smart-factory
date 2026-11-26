"""负荷推演（what-if）—— 只给**相对差异**，不给绝对完工日期。

## 这一层回答的问题

    插 3 张急单 / 每个工作日加一个班 / 某车间再加 2 台机 —— 会多要多少机时，
    折合多少个工作日，瓶颈会不会换车间？

**不回答**"最晚哪天的几号能完"。理由不是保守：
节拍只有 1 条真实样本、班次日历还是演示口径，任何绝对日期都只是把假设
包装得更可信；而带日期的数字一定会被拿去回客户（readiness 那边已有字段级禁令）。

## 为什么是"负荷推演"而不是"重跑 CP-SAT"

重跑排产给的是**具体机台分配**，而那个分配目前由 `code` 序任意但稳定地决定
（`machine_assignment_basis = arbitrary_stable`）——拿任意结果算"某台机负荷"是不可用的。
池化推演**不需要机台分配**，因此天然绕开这个坑，而且计算量小到可以在请求里跑完。

代价（要认）：
· 算不出"先后顺序"与"排队等待"，只算总量够不够；
· 因此它回答"这批活干得完吗、要几天"，不回答"哪一单排在第几位"。

## 三条口径

1. **工时只算一份**：单道工序时长一律走 `mes.scheduling.op_minutes`（与排产同一函数）。
   另写一份就会出现"排产说 3 天、推演说 5 天"，而且两个都看起来合理。
2. **缺工时的工单不计入需求，单独列出**——不能按 0 计（0 会让"活变少了"）。
3. **供给按日历算**：`mdm/workcal.py` 是唯一入口；加班通过"每天加 n 班"表达，
   不走改日历数据（推演不该留下数据痕迹）。
"""

import datetime
from collections import defaultdict

from django.db.models import Count

from mdm import workcal
from mdm.models import Machine
from mes.models import WoStatus, WorkOrder
from mes.scheduling import op_minutes


def _dec(v):
    return float(v or 0)


def routable_routes():
    """可插单的路线清单 + 每条是否"算得出时长"。

    为什么要有 `routable`：含缺节拍工序的路线，插单后需求量会有一部分算不出来
    （进 excluded），拿它推演会**低估**影响。这个坑必须让选的人当场看见。
    实现只这一份 —— readiness 页面和 whatif 接口都从这里取，避免两边判断不一致。
    """
    from mdm.models import ProcessRoute
    from mes.scheduling import op_minutes

    rows = []
    for rt in (ProcessRoute.objects.filter(is_active=True)
               .prefetch_related("steps").order_by("code")):
        steps = list(rt.steps.all())
        missing = [st.name for st in steps if op_minutes(st, 1000) <= 0]
        rows.append({"code": rt.code, "name": rt.name, "steps": len(steps),
                     "routable": bool(steps) and not missing,
                     "missing_steps": list(dict.fromkeys(missing))})
    return rows


def demand_by_workshop(workorders, extra=None):
    """待排工单的工序需求工时（小时），按车间汇总。

    `extra` = [(route, qty)]：推演"插单"用，把新单的工序工时并进同一口径。

    返回 `(hours_by_ws, excluded)`；`excluded` 里每条都是缺工时的工单，
    **不计入需求**（按 0 计会让"活变少"，方向就反了）。
    """
    hours = defaultdict(float)
    excluded = []

    def _add_route(route, qty, tag):
        if route is None:
            excluded.append({"tag": tag, "reason_code": "no_route",
                             "reason": "没有工艺路线"})
            return
        steps = list(route.steps.order_by("seq"))
        if not steps:
            excluded.append({"tag": tag, "reason_code": "no_route",
                             "reason": "路线没有工序"})
            return
        missing = []
        for st in steps:
            m = op_minutes(st, qty)
            if m <= 0:
                missing.append(st.name)
                continue
            hours[st.workshop] += m / 60.0
        if missing:
            excluded.append({"tag": tag, "reason_code": "missing_std_time",
                             "reason": "缺标准工时：" + "、".join(dict.fromkeys(missing))})

    for wo in workorders:
        _add_route(wo.route, wo.plan_qty, wo.wo_no)
    for route, qty in (extra or []):
        _add_route(route, qty, "插单")
    return {ws: round(h, 1) for ws, h in hours.items()}, excluded


def supply_by_workshop(days, extra_shifts=0, extra_machines=None):
    """给定日期区间的可用机时（小时），按车间汇总。

    · 日历工时来自 `workcal.month_rows`（默认规则 + 例外日）；
    · `extra_shifts`：每个**工作日**额外加几班（加班推演），不走改日历数据；
    · `extra_machines` = {车间: 台数}：推演"加设备"。
    """
    rows = workcal.month_rows(days[0], days[-1])
    base_hours = sum(r["hours"] for r in rows)
    # 加班只加在工作日上：停产日加班的假设不成立（没人、也没排班）
    workday_count = sum(1 for r in rows if r["hours"] > 0)
    hours_per_shift = _dec(workcal.describe()["default_hours_per_shift"])
    extra_hours = workday_count * extra_shifts * hours_per_shift

    per_machine = base_hours + extra_hours
    extra_machines = extra_machines or {}
    out = {}
    for ws, cnt in (Machine.objects.filter(status__in=["running", "standby"])
                    .values_list("workshop").annotate(n=Count("id"))):
        total_machines = cnt + int(extra_machines.get(ws, 0))
        out[ws] = {"machines": cnt, "extra_machines": int(extra_machines.get(ws, 0)),
                   "hours_per_machine": round(per_machine, 1),
                   "supply_hours": round(per_machine * total_machines, 1),
                   "machines_included": total_machines}
    return out, {"workdays": workday_count, "hours_per_machine": round(base_hours, 1),
                 "extra_hours_per_machine": round(extra_hours, 1)}


def _evaluate(demand, supply):
    """把需求与供给摊到车间层面，给出缺口与"折合工作日"。"""
    rows = []
    for ws in sorted({*demand.keys(), *supply.keys()}):
        d = round(demand.get(ws, 0.0), 1)
        s = supply.get(ws, {})
        cap = s.get("supply_hours", 0.0)
        # 该车间的日供给 = 每小时/台 × 台数 ÷ 工作日数；无法算时给 None
        rows.append({
            "workshop": ws,
            "demand_hours": d,
            "supply_hours": cap,
            "gap_hours": round(d - cap, 1),
            # 分母为 0 → None：0% 会被读成"这车间闲着"
            "load_rate": (round(d / cap, 4) if cap else None),
            "machines": s.get("machines_included"),
        })
    # 瓶颈 = 缺口最大的车间；缺口都 ≤0 时没有瓶颈
    worst = max(rows, key=lambda r: r["gap_hours"]) if rows else None
    total_demand = round(sum(r["demand_hours"] for r in rows), 1)
    total_supply = round(sum(r["supply_hours"] for r in rows), 1)
    return {
        "rows": rows,
        "total_demand_hours": total_demand,
        "total_supply_hours": total_supply,
        "total_gap_hours": round(total_demand - total_supply, 1),
        "bottleneck_workshop": (worst["workshop"] if worst and worst["gap_hours"] > 0 else None),
        "bottleneck_gap_hours": (round(worst["gap_hours"], 1)
                                 if worst and worst["gap_hours"] > 0 else 0.0),
    }


def simulate(*, days=14, extra_shifts=0, extra_machines=None, extra_orders=None):
    """基线 vs 场景。返回**相对差异**，不含任何绝对日期。

    `days` 是推演窗口的自然日天数（从今天起算），用来把"缺口工时"折算成工作日。
    """
    today = datetime.date.today()
    window = [today + datetime.timedelta(days=i) for i in range(int(days))]
    wos = (WorkOrder.objects.filter(status=WoStatus.NOT_STARTED)
           .select_related("route", "product").order_by("id"))

    base_demand, base_excl = demand_by_workshop(wos)
    base_supply, base_meta = supply_by_workshop(window)
    base = _evaluate(base_demand, base_supply)

    sc_demand, sc_excl = demand_by_workshop(
        WorkOrder.objects.none(), extra=extra_orders or [])
    merged = dict(base_demand)
    for ws, h in sc_demand.items():
        merged[ws] = round(merged.get(ws, 0.0) + h, 1)
    sc_supply, sc_meta = supply_by_workshop(window, extra_shifts=extra_shifts,
                                            extra_machines=extra_machines)
    scene = _evaluate(merged, sc_supply)

    # 折合工作日：缺口 ÷ 该车间"日供给工时"。这是**时长**不是日期，
    # 所以不违反"不出预测完工日"。分母为 0 时给 None（不是 0）。
    def _days_needed(ev):
        worst = ev["bottleneck_workshop"]
        if not worst:
            return 0.0
        row = [r for r in ev["rows"] if r["workshop"] == worst][0]
        per_day = row["supply_hours"] / max(1, base_meta["workdays"])
        return round(row["gap_hours"] / per_day, 2) if per_day else None

    base["days_needed"] = _days_needed(base)
    scene["days_needed"] = _days_needed(scene)

    return {
        "window_days": int(days),
        "workdays": base_meta["workdays"],
        "baseline": base,
        "scenario": scene,
        "delta": {
            "demand_hours": round(scene["total_demand_hours"] - base["total_demand_hours"], 1),
            "supply_hours": round(scene["total_supply_hours"] - base["total_supply_hours"], 1),
            "gap_hours": round(scene["total_gap_hours"] - base["total_gap_hours"], 1),
            # 棘手的口径：两个 bottleneck 可能不同，就直接给两边，不做"差值"
            "bottleneck_before": base["bottleneck_workshop"],
            "bottleneck_after": scene["bottleneck_workshop"],
            "days_needed_before": base["days_needed"],
            "days_needed_after": scene["days_needed"],
            "days_needed_delta": (
                None if (base["days_needed"] is None or scene["days_needed"] is None)
                else round(scene["days_needed"] - base["days_needed"], 2)),
        },
        "params": {"extra_shifts": extra_shifts,
                   "extra_machines": extra_machines or {},
                   "extra_orders": len(extra_orders or [])},
        "excluded": {"baseline": base_excl, "scenario": sc_excl},
        "policy": "只给相对差异与折合工作日，**不给绝对完工日期**。"
                  "原因：真实节拍样本不足、班次为演示口径，任何日期都只是把假设包装得更可信。",
        "basis": "configured",
    }
