"""首页类指标的**唯一**口径来源。

## 为什么要有这个文件（不是过度设计）

同一个数字被两处各算一遍，就一定会长出两个值。本项目已经付过两次学费：
产量指标因前端重算出现过 6 倍错误；车间达成率则在"应用首页"和"后台首页"
两处各算一次，跨 4 种计量单位相加后都得出 30.8% —— 看着一致，其实一致地错。

所以规则定死：**凡两个入口都要显示的指标，算法只有这一份。**

    /api/v1/dashboard/summary   →  dashboard.views.dashboard_summary
    /admin/ 首页（unfold）      →  dashboard.admin.dashboard_callback

两者都必须调本模块，不许各写一遍。哪天只改了一处，两边的数字会立刻不一致，
`dashboard/tests.py::KpiConsistencyTests` 会立刻报红。
"""

from django.db.models import Count, Sum


def achievement_by_unit(wo_qs):
    """按**计量单位**分组统计计划量 / 良品量 / 达成率。

    参数
    ----
    wo_qs : QuerySet[mes.WorkOrder]
        **已经做过车间过滤**的工单集。本函数不做权限过滤 ——
        谁可见由调用方用 common.scope / mes.scoping 决定，
        这里只管算法。混进来的话，"首页口径"和"列表页口径"就分家了。

    返回 ``(rows, rate, units)``
    ---------------------------
    rows  : list[dict]
        每个计量单位一行：``unit / workorders / plan / good / rate``。
        ``rate`` 在**该单位的计划量为 0** 时为 None（0 做分母不是 0%，是不可算）。
    rate  : float | None
        达成率百分比。**只有单位唯一时才给**；跨单位一律 None。
    units : int
        出现了几种计量单位（= 分组数，见下方"为什么按组数算"）。

    ## 为什么跨单位必须给 None，而不是硬算一个数

    2026-10-21 实测全厂工单跨 4 种单位：

        meter 270.0 + piece 3779.2 + roll 661.0 + wan_piece 158499.0

    相加得 163209.15，再相除得 30.8%。这个百分比**没有业务含义** ——
    它等于"把米、卷、万个当成同一种东西"。而它曾经就挂在两处首屏上
    叫作"车间达成率"，读的人会据此判断车间干得好不好。

    所以：跨单位 → None（前端显示「—」并写明原因）；单位唯一 → 真实百分比。

    为什么不干脆永远不给百分比：单位唯一时它是**有意义**的，
    一刀切砍掉会让用户觉得"这系统什么都不敢说"。

    ## 为什么按 product__unit 分组

    ``WorkOrder`` 自己没有 unit 字段，计量单位在产品主数据上，
    与 ``wms/wip.py`` 同口径。不要在这里"顺手"补第二个来源。

    ## 为什么 units 用分组数而不是"非空单位的个数"

    分组里可能出现一个 ``unit=""`` 的组（产品单位没维护）。若只数非空的，
    就会出现"unit='' + unit='piece' 两组、却因为非空只有 1 个而被判成单一单位、
    于是又把两种单位加起来相除"—— 正好绕过了本函数要挡的那个错误。
    分组数才是"到底混了几种东西"的真实答案。
    """
    rows = []
    for r in (wo_qs.values("product__unit")
              .annotate(n=Count("id"), plan=Sum("plan_qty"), good=Sum("good_qty"))
              .order_by("product__unit")):
        plan = float(r["plan"] or 0)
        good = float(r["good"] or 0)
        rows.append({
            "unit": r["product__unit"] or "",
            "workorders": r["n"],
            "plan": round(plan, 3),
            "good": round(good, 3),
            # 单个单位内部不再跨单位，这时百分比是有意义的
            "rate": round(good / plan * 100, 1) if plan else None,
        })

    units = len(rows)
    rate = rows[0]["rate"] if (units == 1) else None
    return rows, rate, units
