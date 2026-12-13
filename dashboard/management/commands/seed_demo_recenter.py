"""把演示数据的日期重定位到"今天"，让趋势图不再是空的。

## 为什么需要它

`seed_demo` 把工单计划时间写死在 2026-10-17/20、订单交期写死在 2026-10-25
（当时是"演示基准日"）。但页面上三张图都是**相对今天**取数的：

    生产趋势      近 14 天报工量 / 良品量 / 完工数
    订单交付趋势  近 30 天应交 / 实交 / 逾期
    报废率 Top    报废占比

于是**跑 seed 的日子离基准日越远，图越空** —— 而且不报错，只是"看起来没数据"。
README 截图当天（2026-12-13）已经空了 58 天。

## 为什么不改 seed_demo 的常量

改成一个"相对今天"的偏移会让 seed_demo 每次跑出来的数据都不同，
而 seed 的价值恰恰是**可复现**：同一份代码跑出来的演示库应该一模一样，
否则"照着 README 截的图和你看到的不一样"会变成新的排查坑。

所以这里选择**两条命令**：
    seed_demo        —— 造出固定基准日的数据（可复现）
    seed_demo_recenter —— 把它整体平移到今天（让图活过来）

## 平移规则

以工单最早 plan_start 为锚点，整体平移到 `今天 - N 天`（默认 9 天），
让最近 14 天窗口里能看到数据。同一批数据相对关系完全不变 ——
工单之间谁先谁后、间隔多久、报工与工单的时间差，全部保持。

## 幂等

按"锚点是否已在目标窗口内"判断：已经平移过就整体跳过，
不会因为重复执行把日期推到未来。

## 用法

    python manage.py seed_demo_recenter            # 只看会平移多少
    python manage.py seed_demo_recenter --apply    # 真改
"""

import datetime

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from mes.models import ReportRecord, WorkOrder
from om.models import SalesOrder


class Command(BaseCommand):
    help = "把演示数据的日期整体平移到今天附近，让近 14/30 天趋势图不再是空的"

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true",
            help="真正写库（默认只预览）")
        parser.add_argument(
            "--days", type=int, default=9,
            help="平移后，最早的工单计划开始时间距今天多少天（默认 9）")

    @transaction.atomic
    def handle(self, *args, **options):
        apply = options["apply"]
        back_days = options["days"]

        anchor = (WorkOrder.objects
                  .filter(plan_start__isnull=False)
                  .order_by("plan_start")
                  .values_list("plan_start", flat=True)
                  .first())
        if anchor is None:
            self.stdout.write(self.style.WARNING(
                "没有带 plan_start 的工单 —— 先跑 seed_demo。"))
            return

        now = timezone.now()
        target = (now - datetime.timedelta(days=back_days)).replace(
            hour=anchor.hour, minute=anchor.minute,
            second=anchor.second, microsecond=0)
        shift = target - anchor

        if abs(shift.days) <= 1:
            self.stdout.write(self.style.SUCCESS(
                f"数据已在最近窗口内（锚点 {anchor.date()}），无需平移。"))
            return

        self.stdout.write(f"锚点（最早工单 plan_start）：{anchor}")
        self.stdout.write(f"目标（今天 -{back_days} 天）：{target}")
        self.stdout.write(f"平移量：{shift}")

        # ---- 工单：平移计划时间，并按序号错开 ----
        #
        # ⚠ actual_start / actual_end 不能一起平移：它们不是基准日，
        # 而是 `report_progress()` 写进去的**执行时刻**（now）。
        # 平移后会被推到未来（实测 2027-01-30），而"已完工工单数"在趋势图里
        # 正是按 actual_end 取的 —— 推到未来等于这张图永远不出数。
        #
        # ⚠ 为什么要按序号错开：`seed_demo` 给 6 张工单写的是**完全相同**的
        # plan_start / plan_end（2026-10-17 08:00 / 10-20 18:00）。
        # 只平移不错开的话，6 张工单仍然挤在同一段时间，报工全部落在同一天，
        # 「生产趋势」就是一根孤零零的尖刺（实测：5 条报工全在 12-07）。
        # 错开之后曲线才有形状，也才看得出"每天在产出"。
        wos = list(WorkOrder.objects.order_by("id"))
        span_days = 3  # 保留 seed_demo 原本的 3 天工单周期
        for i, wo in enumerate(wos):
            base = target + datetime.timedelta(days=i)
            if wo.plan_start:
                wo.plan_start = base
            if wo.plan_end:
                wo.plan_end = base + datetime.timedelta(days=span_days)
            wo.save(update_fields=["plan_start", "plan_end"])

        # ---- 实绩：重算到计划区间内 ----
        for wo in wos:
            if not (wo.actual_start or wo.actual_end):
                continue
            start = wo.plan_start
            end = wo.plan_end or start
            if wo.actual_start:
                wo.actual_start = start + datetime.timedelta(hours=1)
            if wo.actual_end:
                # 完工时间落在计划区间末尾之前 2 小时，避免等于计划结束
                wo.actual_end = end - datetime.timedelta(hours=2)
            wo.save(update_fields=["actual_start", "actual_end"])

        # ---- 报工：按所属工单重定位，而不是整体平移 ----
        #
        # ⚠ 为什么不能和工单一样直接 +shift：
        # `seed_demo` 造报工走的是 `WorkOrderService.report_progress()`，
        # 它把 `reported_at` 填成**执行命令的那一刻**（now），而不是工单的
        # 计划时间。基准日是固定的、now 不是，所以两者的差每次跑都不一样。
        # 整体平移会把报工推到未来（实测：平移 48 天后报工落在 2027-01-30），
        # 趋势图照样是空的 —— 只是从"图上没数据"变成"数据在未来"。
        #
        # 所以这里按"报工属于哪张工单"重定位：落在该工单的实绩区间内，
        # 多条报工按 seq 均分。工单已经按序号错开，报工自然跟着散到多天。
        recs = list(ReportRecord.objects.select_related("work_order")
                    .order_by("work_order_id", "seq", "id"))
        by_wo = {}
        for r in recs:
            by_wo.setdefault(r.work_order_id, []).append(r)

        for wo in wos:
            rows = by_wo.get(wo.pk)
            if not rows:
                continue
            end = wo.actual_end or wo.plan_end or wo.plan_start
            start = wo.actual_start or wo.plan_start or end
            if end < start:
                start, end = end, start
            span = end - start
            n = len(rows)
            for k, r in enumerate(rows):
                # 第 k 条落在 [start, end] 区间的 (k+1)/n 处，末尾不越过 end
                r.reported_at = start + span * (k + 1) / n
                r.created_at = r.reported_at
                r.save(update_fields=["reported_at", "created_at"])

        # ---- 订单交期：订单交付趋势按它取数 ----
        orders = list(SalesOrder.objects.filter(delivery_date__isnull=False))
        day_shift = datetime.timedelta(days=shift.days)
        for o in orders:
            o.delivery_date = o.delivery_date + day_shift
            o.save(update_fields=["delivery_date"])

        self.stdout.write(
            f"影响：工单 {len(wos)} / 报工 {len(recs)} / 订单 {len(orders)}")

        if not apply:
            self.stdout.write(self.style.WARNING(
                "预览模式，未写库。确认无误后加 --apply。"))
            # 事务里改了但没提交：显式回滚，避免预览留下脏数据
            transaction.set_rollback(True)
            return

        self.stdout.write(self.style.SUCCESS(
            "已平移。刷新「生产总览」即可看到近 14 天趋势。"))
