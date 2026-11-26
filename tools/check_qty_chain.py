#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数量链条核查：销售订单 → 生产工单 → 派工单 → 报工 → 入库。

## 为什么要写这个脚本

用户 2026-10-19 的原话：「销售订单、生产订单、派工单、报工 的数量逻辑要联动，check 一下」。

"check 一下"这件事不能靠看代码：
  · 代码里每一段单看都是对的（报工累加+、达标自动完工、防超派……）；
  · 出问题的是**跨表**的一致性 —— 工单说 322、派工单加起来 300、
    报工加起来 340，三段各自都能自圆其说。
只有把库里的数并排摆出来，矛盾才会露头。

## 五条链（每条都是"上游必须等于/不小于下游"）

  ① 工单.finished_qty  == 该工单**计入产出**的报工 qty 之和
  ② 工单.finished_qty  == 该工单**计入产出**的派工单 done_qty 之和
  ③ 派工单.done_qty    == 该派工单报工 qty 之和
  ④ 工单.plan_qty      >= **计入产出**的派工单 plan_qty 之和（超出=超派）
  ⑤ 销售订单.total_qty  >= 该订单下工单 plan_qty 之和（超出=超转）

### 什么叫「计入产出」

多工序工单会自动给**每道工序各派一整批**（制布 322 / 凹印 322 / 制袋 322）。
如果把这些派工单全部求和，一张 322 的工单会得到"已派 966"，
于是每张多工序工单都显示成超派 —— 这个指标就废了。

系统里"工单产出"本来就有唯一口径（见 WorkOrderService.report_progress
的 counts_for_wo）：**只有最后一道工序的数量算工单产出**，
外加"没挂工序的历史派工"（工艺重配前建的，step 为空）。

派工 / 报工 / 完工三处必须用同一个口径，否则同一行上会出现
"已派 966 / 完工 322" 这种自相矛盾。

另外两条只报告不判错（它们是"允许不等，但要看得见"的）：
  ⑥ 工单.finished_qty      vs  入库量（完工未入库是正常业务状态）
  ⑦ 工单.finished_qty      vs  good_qty + scrap_qty（差额 = 未分类数量）

## 怎么用

    .venv/Scripts/python.exe manage.py shell < tools/check_qty_chain.py
    .venv/Scripts/python.exe manage.py shell < tools/check_qty_chain.py -- --limit 20

退出码：有矛盾 -> 1（可直接进 CI）；全一致 -> 0。

## 口径约定

· 所有比较都用 Decimal 转 float 后 round(2)：SQLite 里存的是字符串/浮点，
  直接 != 比较会把 0.30000000000000004 当成矛盾。
· 只比较**有下游数据**的工单：一张刚建好、还没派工也没报工的工单，
  finished_qty=0 / 报工合计=0，本来就没矛盾。
· "历史遗留"不做豁免：如果一条数据就是不对，它会一直出现在清单里 ——
  这正是我们要的，豁免等于把问题藏起来。
"""

import sys
from decimal import Decimal

from django.db.models import Sum

from mes.models import DispatchList, ReportRecord, WorkOrder
from om.models import SalesOrder
from wms.models import MovementType, StockMovement


def d(v):
    """统一成 2 位小数的 Decimal；None -> 0。"""
    if v is None:
        return Decimal("0.00")
    return Decimal(str(v)).quantize(Decimal("0.01"))


def limit_arg():
    argv = sys.argv
    if "--limit" in argv:
        try:
            return int(argv[argv.index("--limit") + 1])
        except (IndexError, ValueError):
            return 10
    return 10


LIMIT = limit_arg()
rows_out = []
problems = []


def head(title):
    print("\n" + "=" * 66)
    print(title)
    print("=" * 66)


def report(label, bad, total, unit="条"):
    tag = "✅" if not bad else "⛔"
    print(f"{tag} {label}: 矛盾 {len(bad)} / 共 {total} {unit}")
    for line in bad[:LIMIT]:
        print("     " + line)
    if len(bad) > LIMIT:
        print(f"     …还有 {len(bad) - LIMIT} 条（用 --limit N 看更多）")
    if bad:
        problems.append((label, len(bad)))


head("数量链条核查（销售订单 → 生产工单 → 派工单 → 报工 → 入库）")

wos = list(WorkOrder.objects.all().order_by("wo_no"))
print(f"工单 {len(wos)} 张 / 派工单 {DispatchList.objects.count()} 张 / "
      f"报工 {ReportRecord.objects.count()} 条")

# ---------- 预取三张聚合表（一次查完，别在循环里查库）----------
from mdm.models import ProcessStep

# 每条工艺路线的最后一道工序（seq 最大）：1 次查询，后面按 route_id 查表
last_step_by_route = {}
for r in ProcessStep.objects.values("route_id", "seq", "pk").order_by("route_id", "seq"):
    last_step_by_route[r["route_id"]] = r["pk"]      # 后出现的 seq 更大，覆盖即最大


def counted_for_wo(wo, step_id):
    """这道工序的数算不算工单产出？

    与 WorkOrderService.report_progress 的 counts_for_wo 一致：
      没挂工序（step 为空）-> 算（工艺重配前的历史派工 / 未派工序的整批报工）
      step == 该工单路线的最后一道 -> 算
      其它（中间工序）-> 不算
    """
    if step_id is None:
        return True
    last = last_step_by_route.get(wo.route_id)
    return last is not None and step_id == last


report_by_dp = {
    r["dispatch_id"]: d(r["s"])
    for r in ReportRecord.objects.exclude(dispatch__isnull=True)
    .values("dispatch_id").annotate(s=Sum("qty"))
}

# 派工单：先按工单分组，再用 counted_for_wo 分桶（一张单只属于一道工序）
dp_by_wo = {}
dp_plan_by_wo = {}
for dp in DispatchList.objects.values("work_order_id", "step_id", "done_qty", "plan_qty"):
    wo_id = dp["work_order_id"]
    dp_by_wo.setdefault(wo_id, {"counted": Decimal("0.00"), "all": Decimal("0.00")})
    dp_plan_by_wo.setdefault(wo_id, {"counted": Decimal("0.00"), "all": Decimal("0.00")})
    dp_by_wo[wo_id]["all"] += d(dp["done_qty"])
    dp_plan_by_wo[wo_id]["all"] += d(dp["plan_qty"])
    dp_by_wo[wo_id]["_steps"] = dp_by_wo[wo_id].get("_steps", [])
    dp_by_wo[wo_id]["_steps"].append((dp["step_id"], d(dp["done_qty"]), d(dp["plan_qty"])))

wo_plan_by_order = {
    r["sales_order_id"]: d(r["s"])
    for r in WorkOrder.objects.exclude(sales_order__isnull=True)
    .values("sales_order_id").annotate(s=Sum("plan_qty"))
}
inbound_by_wo = {
    r["ref_no"]: d(r["s"])
    for r in StockMovement.objects
    .filter(mtype=MovementType.INBOUND, ref_type="work_order")
    .exclude(ref_no="")
    .values("ref_no").annotate(s=Sum("quantity"))
}


def counted_dp(wo, bucket):
    """该工单里计入产出的派工 done / plan 合计"""
    rec = dp_by_wo.get(wo.pk) or {}
    if not rec:
        return Decimal("0.00")
    return sum((done if bucket == "done" else plan)
               for (step_id, done, plan) in rec.get("_steps", [])
               if counted_for_wo(wo, step_id))


def counted_report(wo):
    """该工单里计入产出的报工合计"""
    tot = Decimal("0.00")
    for r in (ReportRecord.objects.filter(work_order=wo)
              .values("dispatch__step_id").annotate(s=Sum("qty"))):
        if counted_for_wo(wo, r["dispatch__step_id"]):
            tot += d(r["s"])
    return tot

# ---------- ① 工单.finished_qty vs 计入产出的报工合计 ----------
b1 = []
for wo in wos:
    got = counted_report(wo)
    if d(wo.finished_qty) != got:
        b1.append(f"{wo.wo_no:24s} 工单 {d(wo.finished_qty):>10} / 计价报工 {got:>10}"
                  f"  差 {d(wo.finished_qty) - got:>+8}")
report("① 工单.finished_qty == 计入产出的报工 qty 之和", b1, len(wos))

# ---------- ② 工单.finished_qty vs 计入产出的派工 done 合计 ----------
b2 = []
for wo in wos:
    got = counted_dp(wo, "done")
    if d(wo.finished_qty) != got:
        b2.append(f"{wo.wo_no:24s} 工单 {d(wo.finished_qty):>10} / 计价派工 {got:>10}"
                  f"  差 {d(wo.finished_qty) - got:>+8}")
report("② 工单.finished_qty == 计入产出的派工 done_qty 之和", b2, len(wos))

# ---------- ③ 派工单.done_qty vs 报工合计 ----------
dps = list(DispatchList.objects.all().order_by("dispatch_no"))
b3 = []
for dp in dps:
    got = report_by_dp.get(dp.pk, Decimal("0.00"))
    if d(dp.done_qty) != got:
        b3.append(f"{dp.dispatch_no:28s} 派工 {d(dp.done_qty):>10} / 报工合计 {got:>10}")
report("③ 派工单.done_qty == 该派工单报工 qty 之和", b3, len(dps))

# ---------- ④ 工单.plan_qty vs 计入产出的派工 plan 合计（缺口=未派完，负数=超派）----------
b4_gap, b4_over = [], []
for wo in wos:
    allocated = counted_dp(wo, "plan")
    if not allocated:
        continue                      # 完全没派工：这是「待派工」，不是矛盾
    diff = d(wo.plan_qty) - allocated
    if diff > 0:
        b4_gap.append(f"{wo.wo_no:24s} 计划产量 {d(wo.plan_qty):>8} / 已派 {allocated:>8}"
                      f"  剩 {diff:>8} 未派（要决定：再派这 {diff}，还是改计划产量）")
    elif diff < 0:
        b4_over.append(f"{wo.wo_no:24s} 计划产量 {d(wo.plan_qty):>8} / 已派 {allocated:>8}"
                       f"  超 {-diff:>8}")
print("\n【④ 计划产量 vs 计入产出的已派总量】")
print(f"   有缺口（部分派工）: {len(b4_gap)} 张")
for line in b4_gap[:LIMIT]:
    print("     " + line)
if len(b4_gap) > LIMIT:
    print(f"     …还有 {len(b4_gap) - LIMIT} 张")
report("④a 超派（已派 > 计划产量）", b4_over, len(wos))
if b4_gap:
    problems.append(("④ 有工单存在未派缺口", len(b4_gap)))

# ---------- ⑤ 销售订单.total_qty vs 工单 plan 合计 ----------
# 判据要带**超交允收率**：订单 203 + 5% 超交 = 上限 213.15，
# 转 213.15 是设计允许的（effective_over_delivery_rate 由订单/产品继承）。
# 拿 total_qty 直接比会把这条正常业务判成"超转"。
orders = list(SalesOrder.objects.all().order_by("order_no"))
b5 = []
for so in orders:
    planned = wo_plan_by_order.get(so.pk, Decimal("0.00"))
    if not planned:
        continue
    rate = Decimal(str(so.effective_over_delivery_rate or 0))
    ceiling = d(d(so.total_qty) * (Decimal("1") + rate / Decimal("100")))
    if planned > ceiling:
        b5.append(f"{so.order_no:24s} 订单 {d(so.total_qty):>10}（超交 {rate}% -> 上限 {ceiling}）"
                  f" / 已转工单 {planned:>10}  超 {planned - ceiling:>8}")
report("⑤ 销售订单.total_qty（含超交率）>= 工单 plan_qty 之和", b5, len(orders))

# ---------- ⑥ 入库量 vs finished_qty（只报告，不判错）----------
head("⑥⑦ 完工 vs 入库 / 良品+报废（只报告，允许不等）")
not_in = []
for wo in wos:
    got = inbound_by_wo.get(wo.wo_no, Decimal("0.00"))
    if d(wo.finished_qty) > 0 and got < d(wo.finished_qty):
        not_in.append(f"{wo.wo_no:24s} 完工 {d(wo.finished_qty):>8} / 已入库 {got:>8}"
                      f"  未入库 {d(wo.finished_qty) - got:>8}")
print(f"   完工未入库（或部分入库）: {len(not_in)} 张")
for line in not_in[:LIMIT]:
    print("     " + line)

unclassified = []
for wo in wos:
    s = d(wo.good_qty) + d(wo.scrap_qty)
    if d(wo.finished_qty) != s:
        unclassified.append(f"{wo.wo_no:24s} 完工 {d(wo.finished_qty):>8} / "
                            f"良品+报废 {s:>8}  未分类 {d(wo.finished_qty) - s:>+8}")
print(f"   良品+报废 ≠ 完工（未分类数量）: {len(unclassified)} 张")
for line in unclassified[:LIMIT]:
    print("     " + line)

# ---------- 汇总 ----------
head("汇总")
if not problems:
    print("✅ 五条链全部一致，没有发现矛盾")
else:
    for label, n in problems:
        print(f"⛔ {label}: {n} 条")
    print("\n注意：④ 的'未派缺口'不一定是缺陷 —— 部分派工是正常业务状态。")
    print("      它的意思是「有 N 张工单的计划量还没派完，需要决定是再派、还是改计划产量」。")

sys.exit(1 if problems else 0)
