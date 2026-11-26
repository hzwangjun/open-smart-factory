"""图表数据 API —— 给前端 ECharts 直接用的聚合数据。

为什么单独一个 charts.py
------------------------
仪表盘原本只有 /api/v1/dashboard/summary（一张卡片式的总览）。
图表和卡片是两种完全不同的取数形态：
  - 卡片：只要几个聚合总数，关心"当前值"
  - 图表：要**时间序列 / 分组序列**，关心"趋势与对比"
如果混在一起，summary 会被迫带上 14 天的明细，前端一次请求就能把
不需要的数据全拉下来；分开后前端按需请求，也让 summary 保持轻量。

返回格式约定（重要：前端不要做整形）
------------------------------------
统一返回：
    {
      "x": ["2026-10-01", "2026-10-02", ...],      ← X 轴：类目
      "series": [
        {"name": "报工量", "data": [120, 80, ...]}, ← 每个系列一条
        ...
      ]
    }
这正是 ECharts 的 option 片段形态，前端写
    option = { xAxis: {data: res.x}, series: res.series }
即可，不需要遍历字典、不需要判断字段名、不需要排序。

空数据为什么返回空数组而不是报错
--------------------------------
车间主任刚被授权、车间里一张单都没有时，图表页应该显示"暂无数据"，
而不是弹一个 500 让用户以为系统坏了。零行数据 -> x=[]、series=[],
ECharts 会正常渲染空坐标系，天然就是"没有数据"的视觉表现。

关于时区分组（最容易踩的坑）
--------------------------
settings 里 USE_TZ=True、TIME_ZONE='Asia/Shanghai'，数据库里存的是 UTC。
如果直接用 __date 截断，SQLite 会按 UTC 切分，
一条北京时间 08:00 的报工（UTC 00:00 之前那天）会被算到**前一天**，
表现为"每天的产量莫名其妙错位一天"。
所以这里一律用 TruncDate(..., tzinfo=当前时区)，让数据库按东八区切分。

关于车间过滤
------------
四个接口全部走 common.scope.scoped()，与列表页、/admin/ 首页同一口径。
车间主任调 /charts/production-trend 只会看到自己车间的产量曲线，
不会因为"看个图表"就把全厂数据泄露出去。
"""

import datetime
from collections import defaultdict
from decimal import Decimal

from django.db.models import Count, DecimalField, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.enums import Workshop as WorkshopEnum
from common.api import DenyReadonlyRoleWrites
from mes.scoping import visible_work_orders, workshop_map, scope_by_work_order
from common.scope import scoped
from mes.models import ReportRecord, WoStatus, WorkOrder
from om.models import OrderStatus, SalesOrder


# ==================== 公共工具 ====================
def _int_days(request, default=14, lo=1, hi=365):
    """解析 ?days= 参数并夹到安全区间。

    为什么要夹区间：days 是用户可控的查询参数，
    不限制的话 ?days=999999 会让数据库去截取一个巨大的日期区间，
    既拖慢服务也可能撑爆内存（SQLite 会逐行生成）。限制在 1~365 是业务上够用。
    """
    try:
        n = int(request.query_params.get("days", default))
    except (TypeError, ValueError):
        n = default          # 传了 "abc" 也不能 500，回退默认值
    return max(lo, min(hi, n))


def _date_range(days):
    """返回最近 N 天的日期列表（含今天），升序。"""
    today = timezone.localdate()
    start = today - datetime.timedelta(days=days - 1)
    return [start + datetime.timedelta(days=i) for i in range(days)]


def _fmt(d):
    """日期 -> "2026-10-17"（ECharts 类目轴直接可用）"""
    return d.strftime("%Y-%m-%d")


def _num(v):
    """Decimal/None -> float。None 与空串统一成 0，避免前端拿到 null。"""
    return float(v or 0)


def _dec_sum(field="total"):
    """Sum 的 output_field：显式给 Decimal 保住精度。

    不指定的话 SQLite 会用 float 累加 DecimalField，
    累加到几万件时会出现 10000.000000001 这种尾巴，前端图表上直接看出来。
    """
    return DecimalField(max_digits=18, decimal_places=4)


def _fill(dates, rows, key, value_fn):
    """把稀疏的分组结果补齐成"每一天都有一项"。

    为什么必须补齐：数据库 GROUP BY 只返回**有数据的那些天**，
    如果直接返回 {"x": ["10-01","10-03"], "data":[10, 30]}，
    ECharts 会把这两根柱子并排画在左边 —— 10-02 的 0 完全不显示，
    用户会以为 10-02 没生产而不是"产量为 0"，折线图更会直接连错点。
    """
    lookup = {r[key]: value_fn(r) for r in rows}
    return [lookup.get(d, 0) for d in dates]


def _fill_by_date(dates, rows, date_field="delivery_date", value_field="n"):
    """按 delivery_date 分组的结果补齐成"每一天都有一项"。

    _fill 的姊妹版本：_fill 用于 datetime 的 TruncDate 结果（已经是 date 对象），
    这里用于原生 DateField（delivery_date），键的形态不同但"补零"道理完全一样。
    先转成 dict 再逐天取值，而不是 next(...) 线性扫 —— 后者是 O(天数×行数)，
    365 天时会跑十几万次比较。
    """
    lookup = {r[date_field]: r[value_field] for r in rows}
    return [lookup.get(d, 0) for d in dates]


# ==================== 1. 生产趋势（近 N 天） ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def production_trend(request):
    """近 N 天：报工量 / 良品量 / 良品率 / 完工工单数（按天）

    报工与良品取自 ReportRecord（明细表，逐次报工累加），
    完工工单数取自 WorkOrder.actual_end（**按完工时刻**而非创建时刻）。
    """
    days = _int_days(request, default=14)
    dates = _date_range(days)
    start_dt = timezone.make_aware(datetime.datetime.combine(
        dates[0], datetime.time.min))
    tz = timezone.get_current_timezone()

    # ---- 报工量 / 良品量：按报工日分组 ----
    #
    # ⚠ 2026-10-19 修：这里原来是 `Sum(ReportRecord.qty)` —— **全工序累加**。
    # 它和本项目"工单产出只认末道工序"的口径直接冲突，而且**不报错**：
    # 自动派工给每道工序都派了整批（制布 100、凹印 100、…、质检 100），
    # 一张 100 件的工单走完 6 道，图上那天就变成 600 件 —— 6 倍。
    # 之前没暴露，只是因为库里报工流水少、且大多是单工序工单；
    # 工艺跑满之后这条曲线会立刻变形，而页面看起来一切正常。
    #
    # 现在的做法：逐条报工用**服务层同一个判定函数** `counts_for_wo_output`
    # 决定要不要计入。这就是"不要在两处各算一遍"——判定只有一份实现，
    # 图表和服务层都调它。
    #
    # 为什么改成 Python 侧累加（而不是 SQL GROUP BY）：
    # 判定需要"这张工单的末道工序是哪一道"，那是**跨表**信息
    # （工单 → 路线 → 工序），在 SQL 里表达要么写子查询（容易和 service 的
    # 判定漂移），要么先把候选行拉回来再筛。单据量是"14 天内的报工"，
    # 千级以内，Python 累加完全够用；真到十万级再换成"宽表预聚合"
    # （触发条件：单次查询报工行数 > 5 万）。
    from mes.services import counts_for_wo_output, last_step_ids

    raw_reports = list(
        scope_by_work_order(ReportRecord)
        .filter(reported_at__gte=start_dt)
        .select_related("dispatch")
        .only("id", "qty", "good_qty", "reported_at", "work_order_id",
              "dispatch_id", "dispatch__step_id"))
    # 末道工序一次查完（2 条 SQL），避免每张工单各查一次
    last_steps = last_step_ids({r.work_order_id for r in raw_reports})

    from collections import defaultdict
    from decimal import Decimal

    buckets = defaultdict(lambda: [Decimal("0"), Decimal("0")])
    for rec in raw_reports:
        counted = counts_for_wo_output(
            last_step_id=last_steps.get(rec.work_order_id),
            dispatch_step_id=(rec.dispatch.step_id if rec.dispatch_id else None),
            has_dispatch=bool(rec.dispatch_id))
        if not counted:
            # 中间工序的报工不计入产量（实物还在产线上，没有成品产出）
            continue
        day = timezone.localtime(rec.reported_at).date()
        buckets[day][0] += rec.qty or Decimal("0")
        buckets[day][1] += rec.good_qty or Decimal("0")

    rows = [{"day": d, "total": v[0], "good": v[1]}
            for d, v in sorted(buckets.items())]

    reported = _fill(dates, rows, "day", lambda r: _num(r["total"]))
    good = _fill(dates, rows, "day", lambda r: _num(r["good"]))

    # ---- 完工工单数：按实际完工时刻分组 ----
    # 用 actual_end 而不是 created_at：工单是几天前下的，
    # 按创建时间统计会把"完工量"画到几天前，凭空造出假的波峰波谷。
    done_rows = (visible_work_orders()
                 .filter(status=WoStatus.DONE, actual_end__gte=start_dt)
                 .annotate(day=TruncDate("actual_end", tzinfo=tz))
                 .values("day").annotate(n=Count("id")).order_by("day"))
    finished = _fill(dates, done_rows, "day", lambda r: r["n"])

    # 良品率按天算（不是"总良品/总报工"）：两种算法在产量波动大时差异明显，
    # 前者能反映"哪天质量变差了"，后者会被大产量那天稀释掉。
    yield_rate = [round(g / t * 100, 2) if t else 0
                  for g, t in zip(good, reported)]

    return Response({
        "x": [_fmt(d) for d in dates],
        "series": [
            {"name": "报工量", "data": reported, "type": "bar"},
            {"name": "良品量", "data": good, "type": "bar"},
            {"name": "良品率(%)", "data": yield_rate, "type": "line",
             "yAxisIndex": 1},
            {"name": "完工工单数", "data": finished, "type": "line"},
        ],
        "meta": {
            "days": days,
            "unit": "件",
            # 良品率与数量量级差了几个数量级，必须双 Y 轴，
            # 否则良品率会被压成贴着 0 的一条直线，看不出波动。
            "y_axis": [
                {"name": "数量", "type": "value"},
                {"name": "良品率(%)", "type": "value", "max": 100},
            ],
        },
    })


# ==================== 2. 各车间达成率 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def workshop_achievement(request):
    """各车间：计划量 / 良品量 / 达成率（横向柱状图）"""
    # 车间维度聚合：工单已无 workshop 字段，车间从派工单来。
    # 必须在 Python 里按（工单 → 唯一车间）归并再求和：
    #   ① `values("dispatches__workshop")` 是 join，一张多派工的工单会被重复计入
    #      （3 张派工单 = 计划量算 3 遍），而且**不报错**；
    #   ② 跨车间工单的车间是 None —— 它不该被算进任何一个车间（不摊派）。
    ws_of = workshop_map(visible_work_orders())
    plan_by = defaultdict(lambda: Decimal("0"))
    good_by = defaultdict(lambda: Decimal("0"))
    for row in (visible_work_orders()
                .values("id", "plan_qty", "good_qty")):
        ws = ws_of.get(row["id"])
        if ws is None:
            continue          # 归属不唯一 / 未派工：不进任何车间
        plan_by[ws] += row["plan_qty"] or Decimal("0")
        good_by[ws] += row["good_qty"] or Decimal("0")
    rows = [{"workshop": ws, "plan": plan_by[ws], "good": good_by[ws]}
            for ws in sorted(plan_by)]

    labels = dict(WorkshopEnum.choices)
    # workshop='' 的工单按规则 R0（全厂共用）也会被 scoped() 放进来，
    # 但空串在 Workshop 枚举里没有对应 label，直接 labels.get('') 会得到 ''，
    # 于是图表上多出一根**没有名字**的柱子 —— 用户会以为渲染坏了。
    # 这里显式给它一个名字（全厂共用），与规则 R0 的语义保持一致。
    labels = {"": "全厂共用", **labels}

    # 按枚举顺序输出，而不是按字典序：
    # 前端横向柱状图从上往下渲染，按字典序会是"复合/吹膜/制袋…制布"，
    # 与组织顺序（制布→淋膜→柔印→制袋→吹膜→印刷→复合）完全对不上。
    order = {c.value: i for i, c in enumerate(WorkshopEnum)}
    order[""] = 99          # 全厂共用排在最后
    rows = sorted(rows, key=lambda r: order.get(r["workshop"], 99))

    plan = [_num(r["plan"]) for r in rows]
    good = [_num(r["good"]) for r in rows]
    rate = [round(g / p * 100, 2) if p else 0 for g, p in zip(good, plan)]

    return Response({
        # 横向柱状图的类目轴放车间中文名，否则图上是 7 个英文 code
        "x": [labels.get(r["workshop"], r["workshop"]) for r in rows],
        # ⚠ 2026-10-19 修：这里原来返回**三个** series（计划量 / 良品量 / 达成率），
        # 而前端 `barHOption` 只读 `series[0]`（计划量），标签却写死 `%` ——
        # 实际渲染出来是「制布车间 1405%」（计划量 1405 被当成百分比）。
        # 更早还因为量级差 3 个数量级，折线图上达成率被压成贴底线。
        # 现在只给**达成率**一个系列：这张图的语义就是"车间达成率排行"，
        # 计划量与良品量是 tooltip 的补充信息，不该抢主系列的位置。
        "series": [{"name": "达成率(%)", "data": rate, "type": "bar"}],
        # opt / pct 是**前端实际读的字段**（见 app.js::chartOption 的
        # `if (d.opt === "barH")`）。原来后端只给了 meta.orientation，
        # 前端拿不到就一路走折线分支 —— 契约两边各说一套，图上看着"有图"
        # 但根本不是想要的那种图。这类"字段名对不上"不会报错，只会安静地画错。
        "opt": "barH",
        "pct": True,
        "meta": {
            # 前端要画横向柱状图（yAxis.type='category'），
            # 这个提示省掉前端自己猜
            "orientation": "horizontal",
            "unit": "件",
            "y_axis": [
                {"name": "数量", "type": "value"},
                {"name": "达成率(%)", "type": "value", "max": 100},
            ],
            # 原样带上 code，前端 tooltip 里可以显示英文编码
            "workshop_codes": [r["workshop"] for r in rows],
            # 明细留给 tooltip / 表格用（不进 series，原因见上面那段注释）
            "detail": {"plan": plan, "good": good},
        },
    })


# ==================== 3. 订单交付趋势 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def order_delivery(request):
    """近 N 天：应交 / 实交 / 逾期单数（按交期分组）"""
    days = _int_days(request, default=30)
    dates = _date_range(days)
    start_date = dates[0]

    # 销售订单没有 workshop 字段，按产品主产车间过滤（与其他接口同一口径）
    qs = scoped(SalesOrder, "product__workshop")

    # ---- 应交：交期落在当天的订单数 ----
    due_rows = (qs.filter(delivery_date__gte=start_date)
                .values("delivery_date").annotate(n=Count("id")).order_by("delivery_date"))
    due = _fill_by_date(dates, due_rows)

    # ---- 实交：已交数量 > 0 的订单数 ----
    # 用 delivered_qty>0 而不是 status=='done'：
    # 分批发货的订单（先发 60%、尾款再发 40%）状态还是"生产中"，
    # 但它确实已经交了货，按状态统计会漏掉这部分真实交付。
    delivered_rows = (qs.filter(delivery_date__gte=start_date,
                                delivered_qty__gt=0)
                      .values("delivery_date").annotate(n=Count("id"))
                      .order_by("delivery_date"))
    delivered = _fill_by_date(dates, delivered_rows)

    # ---- 逾期：交期已过但仍未完成 ----
    # 必须排除已取消的订单：客户撤单不是"逾期"，算进去会让交付及时率无意义地变差
    overdue_rows = (qs.filter(delivery_date__gte=start_date,
                              delivery_date__lt=timezone.localdate())
                    .exclude(status=OrderStatus.DONE)
                    .exclude(status=OrderStatus.CANCELLED)
                    .values("delivery_date").annotate(n=Count("id"))
                    .order_by("delivery_date"))
    overdue = _fill_by_date(dates, overdue_rows)

    return Response({
        "x": [_fmt(d) for d in dates],
        # ⚠ 2026-10-19 修双轴拆错对象（`axis` 是新增的显式契约）。
        # 原来前端按 **index** 决定谁走右轴：`yAxisIndex: (d.dual && i === 1) ? 1 : 0`
        # —— 恰好把「实交」拆到右轴，于是「应交」和「实交」不在同一把尺子上，
        # **"欠交多少"这个这张图唯一的核心信息直接看不见了**；
        # 而真正量级小的「逾期」被留在左轴，被压成贴底线的一条。
        # 现在由后端显式声明每根线用哪个轴（axis: 0 左 / 1 右），
        # 前端不再猜 index —— 这类"按位置猜语义"的约定只要顺序一变就静默出错。
        "series": [
            # 应交 vs 实交必须同轴：它们的差就是"欠交"，
            # 拆到两个轴后两条线永远能凑成"看起来差不多"。
            {"name": "应交单数", "data": due, "type": "bar", "axis": 0},
            {"name": "实交单数", "data": delivered, "type": "bar", "axis": 0},
            # 逾期量级比应/实交小一个数量级，单独一条右轴才看得出波动
            {"name": "逾期单数", "data": overdue, "type": "line", "axis": 1},
        ],
        "meta": {
            "days": days,
            "unit": "单",
            "y_axis": [{"name": "单数", "type": "value"}],
        },
    })


# ==================== 4. 报废率 Top 产品 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def scrap_rate(request):
    """报废率最高的若干产品（默认 Top 10）

    报废率 = 报废量 / 完工量。分母用 finished_qty（完工量，含报废）：
    报废率本来的定义就是"完工的里面有多少是坏的"，
    用 good_qty 当分母会算出"良品中有多少是坏的"，正好把语义反了。
    """
    try:
        top = int(request.query_params.get("top", 10))
    except (TypeError, ValueError):
        top = 10
    top = max(1, min(50, top))

    rows = (visible_work_orders()
            .filter(finished_qty__gt=0)
            .values("product_id", "product__code", "product__name")
            .annotate(total=Sum("finished_qty", output_field=_dec_sum()),
                      scrap=Sum("scrap_qty", output_field=_dec_sum()),
                      good=Sum("good_qty", output_field=_dec_sum()))
            .order_by()          # 清掉 Meta.ordering（按 code 排），否则排序不生效
            [:top * 3])          # 多取一些，后面要过滤掉报废率为 0 的

    scored = []
    for r in rows:
        total = _num(r["total"])
        if total <= 0:
            continue
        rate = round(_num(r["scrap"]) / total * 100, 2)
        if rate <= 0:
            # 报废率为 0 的产品不占图表位置：饼图/柱状图放 10 根柱子时，
            # 一半是 0 反而看不清谁在恶化。只在完全没有任何报废时才返回空。
            continue
        scored.append({
            "code": r["product__code"],
            "name": r["product__name"],
            "scrap_rate": rate,
            "scrap_qty": round(_num(r["scrap"]), 2),
            "total_qty": round(total, 2),
        })

    scored.sort(key=lambda x: x["scrap_rate"], reverse=True)
    scored = scored[:top]

    return Response({
        "x": [f'{s["name"]}' for s in scored],
        "series": [
            {"name": "报废率(%)", "data": [s["scrap_rate"] for s in scored],
             "type": "bar"},
        ],
        "meta": {
            "unit": "%",
            "top": top,
            # 饼图与柱状图的数据形状不同：柱状图要 x+data，
            # 饼图要 name/value 的数组。两份都给，前端不用自己转。
            "pie": [{"name": s["name"], "value": s["scrap_rate"]}
                    for s in scored],
            "codes": [s["code"] for s in scored],
            "detail": scored,
        },
    })
