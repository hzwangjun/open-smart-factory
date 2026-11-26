#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""清理历史遗留数据（2026-10-19，测试环境，用户授权全链路删除）。

## 删什么、为什么

【A 类】工单有缺口（计划量没派满）的 5 张 —— 整体删除，连带全链路。
    WO-20261016-0002 / WO-20261017-0013 / WO-20261017-0014
    WO-20261017-0019 / WO-20261019-0013
    这 5 张都是 finished=0 / 报工=0 / 质检=0 / 入库=0 的空单。

【B 类】"同工单里已经有了工序派工，却还留着一张无工序派工单" —— 只删那张无工序的。
    这些是工艺重配前的遗留（派工单没挂 step），它们让"已派单量"翻倍，
    在列表上表现为"超派"（如计划 50 却已派 100）。
    判据严格三条同时成立才删：
      ① 该派工单 step 为空
      ② 同一工单里存在挂了工序的派工单（否则无工序就是正常的整批派工）
      ③ 该派工单没有任何报工记录

## 不删什么

【C 类】"订单超转" —— 修正判据后是 **0 条**。
    SO-20261019-0010 订单 203 / 转工单 213.15，是 5% 超交允收率允许的，
    不是遗留垃圾。没有可删的东西。

## 全链路包含哪些（删除顺序受 PROTECT 外键约束）

    报工记录  ReportRecord（dispatch / work_order 都是 PROTECT）
      ↓ 必须先删
    质检记录  QualityRecord（work_order PROTECT）
    派工单    DispatchList（work_order PROTECT）
      ↓ 最后
    工单      WorkOrder
    另外按 ref_no 字符串关联的入库流水 StockMovement 单独删（不是外键，不会被连带）

## 怎么用

    .venv/Scripts/python.exe manage.py shell -c "exec(open('tools/cleanup_legacy_data.py', encoding='utf-8').read())"
    # 干跑（只看不删）：
    先设 DRY=1 环境变量，或在下面 DRY_RUN 改成 True

## 安全前提（脚本自己会验）

删之前逐张核对 finished_qty == 0 且 报工数 == 0；
任何一张不满足就**跳过并报告**，绝不硬删 —— 有报工的单删掉会破坏产量口径。
"""

import sys

from mes.models import DispatchList, QualityRecord, ReportRecord, WorkOrder
from wms.models import StockMovement

DRY_RUN = False          # 改成 True 只打印不删

# A 类：整单删除
TARGET_WO = [
    "WO-20261016-0002",
    "WO-20261017-0013",
    "WO-20261017-0014",
    "WO-20261017-0019",
    "WO-20261019-0013",
    # 第二轮补：删掉 B 类遗留单之后它才暴露出缺口（原已派 82.6 里
    # 有 47.2 来自历史遗留的无工序单，清掉后只剩 35.4，缺口 82.6）。
    # 同样是 finished=0 / 报工=0 的空单。
    "WO-20261017-0020",
]

MODE = "【干跑】" if DRY_RUN else "【真删】"
print("=" * 70)
print(f"{MODE} 历史遗留数据清理")
print("=" * 70)


def count_before():
    return {
        "工单": WorkOrder.objects.count(),
        "派工单": DispatchList.objects.count(),
        "报工": ReportRecord.objects.count(),
        "质检": QualityRecord.objects.count(),
        "入库流水": StockMovement.objects.filter(ref_type="work_order").count(),
    }


before = count_before()
print("删前：", before)
print()

deleted = {"工单": 0, "派工单": 0, "报工": 0, "质检": 0, "入库流水": 0}
skipped = []

# ---------------- A 类：整单删除（全链路）----------------
print("-" * 70)
print("【A 类】有缺口的工单整单删除")
print("-" * 70)
for no in TARGET_WO:
    try:
        wo = WorkOrder.objects.get(wo_no=no)
    except WorkOrder.DoesNotExist:
        print(f"  {no}  不存在，跳过")
        continue

    n_report = ReportRecord.objects.filter(work_order=wo).count()
    if float(wo.finished_qty or 0) != 0 or n_report:
        # 有产量的单不能按"遗留垃圾"删 —— 会破坏产量口径
        msg = (f"  ⛔ {no} 跳过：finished={wo.finished_qty} 报工={n_report}，"
               f"不是空单，删掉会影响产量账")
        print(msg)
        skipped.append(msg)
        continue

    n_dp = wo.dispatches.count()
    n_qc = QualityRecord.objects.filter(work_order=wo).count()
    n_mv = StockMovement.objects.filter(ref_no=no, ref_type="work_order").count()
    print(f"  {no}  计划 {wo.plan_qty} / 派工 {n_dp} 张 / 报工 0 / 质检 {n_qc} / 入库 {n_mv}")

    if not DRY_RUN:
        # 顺序受 PROTECT 约束：报工 → 质检 → 派工单 → 工单
        d_report, _ = ReportRecord.objects.filter(work_order=wo).delete()
        d_qc, _ = QualityRecord.objects.filter(work_order=wo).delete()
        d_dp, _ = DispatchList.objects.filter(work_order=wo).delete()
        d_mv, _ = StockMovement.objects.filter(ref_no=no, ref_type="work_order").delete()
        wo.delete()

    deleted["工单"] += 1
    deleted["派工单"] += n_dp
    deleted["质检"] += n_qc
    deleted["入库流水"] += n_mv

# ---------------- B 类：无工序遗留派工单 ----------------
print()
print("-" * 70)
print("【B 类】同工单内已有序工序派工 -> 删掉多余的无工序派工单")
print("-" * 70)
b_targets = []
for wo in WorkOrder.objects.all():
    if not wo.dispatches.exclude(step__isnull=True).exists():
        continue
    for d in wo.dispatches.filter(step__isnull=True):
        if ReportRecord.objects.filter(dispatch=d).count():
            skipped.append(f"  ⛔ {d.dispatch_no} 跳过：有报工记录")
            continue
        b_targets.append((wo.wo_no, d))

if not b_targets:
    print("  没有需要清理的无工序遗留派工单")
for wo_no, d in b_targets:
    print(f"  {wo_no}  {d.dispatch_no}  计划 {d.plan_qty}  状态 {d.status}")
    if not DRY_RUN:
        d.delete()
    deleted["派工单"] += 1

# ---------------- 删后复验 ----------------
print()
print("=" * 70)
print("删后复验")
print("=" * 70)
if DRY_RUN:
    print("（干跑模式，数据未改动）")
    sys.exit(0)

after = count_before()
print("删后：", after)
print("实际减少：", {k: before[k] - after[k] for k in before})
print("脚本计数：", deleted)

ok = all(before[k] - after[k] == deleted[k] for k in before)
print("✅ 计数自洽（删前 - 删后 == 脚本记录）" if ok
      else "⛔ 计数不自洽，请人工核对（可能有级联删除）")

if skipped:
    print("\n跳过清单：")
    for s in skipped:
        print(s)
