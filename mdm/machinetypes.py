"""车间可用机型的**唯一读取口**。

## 为什么不能继续"按众数猜"

排产候选池原来这么判：某车间机器最多的机型就是"主体机型"，只留它。
这在两种情况下必错：

· **并列**（blown 吹膜机 1 : 柔印机 1）→ 谁是主体没有定义，只能按中文码点裁决；
· **台账脏**（flexo 有台机 `machine_type` 是空串）→ 众数被缺失值带偏。

而"这个车间能做哪些机型"是**业务事实**，该由人配置（`mdm.WorkshopMachineType`），
不该由统计推断。所以这里的规则是：

    configured(ws) 存在 → 用它（可多机型）
    否则               → 返回 None，调用方回退众数并**如实标注** filter_source=majority

## 一个必须守住的区分

**空集合 ≠ 未配置**：
· 空集合 = "这个车间一台都不许用"（会把候选池清空 → 工单报"没有可用机台"）；
· 未配置 = "还没定，先按老办法"（回退众数）。
所以 `allowed_types()` 返回 `None` 表示未配置，返回 `set()` 才表示"明确为空"——
虽然目前不该有人配出空集合，但语义必须分开，否则一个误删操作会把车间静默停掉。
"""

from .models import Machine, WorkshopMachineType


def allowed_map():
    """{车间: set(机型)} —— 只含**已配置**的车间。"""
    out = {}
    for ws, mtype in WorkshopMachineType.objects.values_list("workshop", "machine_type"):
        out.setdefault(ws, set()).add((mtype or "").strip())
    # 只保留非空机型名，避免把"空串"当成一个合法机型
    return {ws: {t for t in types if t} for ws, types in out.items() if types}


def allowed_types(workshop, cache=None):
    """某车间的可用机型集合；**未配置返回 None**（不是空集）。"""
    m = cache if cache is not None else allowed_map()
    return m.get(workshop)


def ledger_types(workshop):
    """台账里该车间实际出现过的机型（去空）。用于发现"台账与配置不一致"。"""
    return {(t or "").strip() for t in
            Machine.objects.filter(workshop=workshop).values_list("machine_type", flat=True)
            if (t or "").strip()}


def report():
    """逐车间对照：配置机型 / 台账机型 / 台账里不在配置内的（需要清理的）。"""
    cfg = allowed_map()
    rows = []
    for ws in sorted({*cfg.keys(),
                      *Machine.objects.values_list("workshop", flat=True)}):
        if not ws:
            continue
        allowed = cfg.get(ws)
        ledger = ledger_types(ws)
        rows.append({
            "workshop": ws,
            "configured": sorted(allowed) if allowed else [],
            "ledger": sorted(ledger),
            "extra_in_ledger": sorted(ledger - allowed) if allowed else [],
            "filter_source": "config" if allowed else "majority",
        })
    return rows


def describe():
    total = WorkshopMachineType.objects.count()
    ws_count = len(allowed_map())
    return {
        "configured_rows": total,
        "configured_workshops": ws_count,
        "policy": "已配置车间按配置过滤（可多机型）；未配置车间回退众数机型并标注 filter_source=majority。"
                  "空集合与未配置语义不同：未配置返回 None，不是空集。",
    }
