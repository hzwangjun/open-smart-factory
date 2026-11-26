"""造一批「生产仿真」演示数据：让报工时长/节拍样本/近 30 天趋势有真数据可看。

## 为什么要造数据，而不是等真数据

仿真页现在九项缺口里有三项是 0（真实节拍样本、班次日历、技能矩阵），
页面上只剩表、没有曲线 —— 用户原话：「体现不出来生产变化的动态效果」。

但**不能靠改数字让它好看**：那会把"没数据"伪装成"数据很好"，
而这一页的全部价值恰恰是"缺口看得见"。所以这里造的是**真实形状的流水**：
   · 完结工单（带工序派工单 + 报工记录 + 起止时间）
   · 每道工序的加工时长按**产量 ÷ 理论节拍**推算，不是随机数
   · 报工时间散布在最近 30 天，形成可用来看趋势的序列

⚠️ 这批数据的 `wo_no` 统一前缀 `WO-SIM-`，**可一键清理**（`--reset`）。
   仿真页的口径说明里必须写明"含演示数据"，否则演示数会被当真实产能。

## 业务约束（照这些来，别乱造）

1. 一道工序一张派工单，车间取自工序主数据（不手工编）；
2. 派工单 `actual_start/actual_end` 必填且**时长 ≥ 60 秒** —— 否则会被
   "有效样本"门槛判掉（库里已有的 7~9 微秒造数就是这么被排除的）；
3. 良品率 96%~99.5%，报废量 = 计划量 - 良品量（不出现负数）；
4. 工单完工后 `finished_qty = Σ良品`，状态 `done`（状态只由事实派生）；
5. 时间顺序：工序按 `seq` 串行，后道开工晚于前道完工。

用法：
    python manage.py seed_sim_demo            # 造 24 张，已有则跳过
    python manage.py seed_sim_demo --reset    # 先删掉 WO-SIM-* 再重造
    python manage.py seed_sim_demo --count 40
"""

import random
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from mdm.models import Machine, ProcessRoute, ProcessStep, Product
from mes.models import DispatchList, DispatchStatus, ReportRecord, WoStatus, WorkOrder
from om.models import SalesOrder

SIM_PREFIX = "WO-SIM-"

# 每道工序的"理论单件节拍"（秒/件）。
# 为什么写成表而不是随机：仿真的全部意义是"时长由工艺决定"。
# 一旦按随机数生成，趋势图上的波动就是噪声，看不出任何生产变化。
STEP_PACE_SEC = {
    "制布": 6.0,
    "淋膜": 3.5,
    "柔印": 2.0,
    "凹印": 2.4,
    "制袋": 1.2,
    "复合": 3.0,
}
DEFAULT_PACE_SEC = 3.0


class Command(BaseCommand):
    help = "造「生产仿真」演示数据（完结工单 + 派工单 + 报工流水，最近 30 天）"

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=24,
                            help="造多少张完结工单（默认 24）")
        parser.add_argument("--days", type=int, default=30,
                            help="数据散布在最近多少天（默认 30）")
        parser.add_argument("--reset", action="store_true",
                            help="先删除已有的 WO-SIM-* 工单及其派工/报工再重造")

    def handle(self, *args, **opts):
        count = opts["count"]
        days = opts["days"]

        if opts["reset"]:
            self._reset()

        existing = WorkOrder.objects.filter(wo_no__startswith=SIM_PREFIX).count()
        if existing:
            self.stdout.write(self.style.WARNING(
                f"已有 {existing} 张演示工单，跳过。要重造请加 --reset"))
            return

        route = self._pick_route()
        if route is None:
            self.stderr.write(self.style.ERROR(
                "找不到带工序的工艺路线，先跑基础 seed（seed_master / seed_demo）"))
            return

        so = SalesOrder.objects.order_by("id").first()
        # 产品的取法：优先用被选中路线自带的产品 —— 工单的产品与路线必须能对上，
        # 随便挑一个产品会导致"工单产品 ≠ 路线产品"，后道工时推算就没有依据。
        product = route.product
        if so is None or product is None:
            self.stderr.write(self.style.ERROR("缺少销售订单或产品，先跑基础 seed"))
            return

        rnd = random.Random(20261024)      # 固定种子：同样输入生成同样数据，可重放
        now = timezone.now()
        created_wo = created_dp = created_rep = 0

        with transaction.atomic():
            for i in range(1, count + 1):
                plan_qty = Decimal(rnd.choice([2000, 3000, 4000, 5000, 6000, 8000]))
                # 完工日期均匀落在最近 N 天，越靠后越新 —— 且留出串行工序需要的时间
                finish_day = now - timedelta(days=rnd.uniform(0.5, days - 1))
                cursor = finish_day - timedelta(days=2)      # 从 2 天前开始推

                wo = WorkOrder.objects.create(
                    wo_no=f"{SIM_PREFIX}{i:04d}",
                    sales_order=so, product=product, route=route,
                    plan_qty=plan_qty, finished_qty=Decimal("0"),
                    good_qty=Decimal("0"), scrap_qty=Decimal("0"),
                    plan_start=cursor, plan_end=finish_day,
                    status=WoStatus.RUNNING,
                    remark="演示数据（seed_sim_demo，可用于趋势与节拍样本）",
                )

                total_good = Decimal("0")
                total_scrap = Decimal("0")
                steps = list(route.steps.order_by("seq"))
                for step in steps:
                    pace = STEP_PACE_SEC.get(step.name, DEFAULT_PACE_SEC)
                    # 单道工序耗时 = 件数 × 节拍（分钟）；下限 15 分钟，避免"秒完工"
                    minutes = max(15.0, float(plan_qty) * pace / 60.0)
                    minutes *= rnd.uniform(0.92, 1.18)        # 现场波动 ±18%
                    start = cursor + timedelta(hours=rnd.uniform(0.5, 3))
                    end = start + timedelta(minutes=minutes)

                    machine = (Machine.objects
                               .filter(workshop=step.workshop,
                                       status__in=["running", "standby"])
                               .order_by("code").first())

                    dp = DispatchList.objects.create(
                        dispatch_no=f"DP-{wo.wo_no}-{step.seq:02d}",
                        work_order=wo, step=step,
                        workshop=step.workshop, machine=machine,
                        plan_qty=plan_qty, done_qty=plan_qty,
                        # 计划起止必须填：readiness 的"对照基准"是把派工单计划量
                        # 均摊到自然日；缺了它，计划线只覆盖少数几天，
                        # 达成率会算出 314% 这种荒谬值（真跑过，见提交说明）。
                        plan_start=start - timedelta(minutes=15),
                        plan_end=end,
                        actual_start=start, actual_end=end,
                        status=DispatchStatus.DONE,
                    )
                    created_dp += 1

                    good_rate = Decimal(str(round(rnd.uniform(0.96, 0.995), 4)))
                    good = (plan_qty * good_rate).quantize(Decimal("1"))
                    scrap = plan_qty - good

                    ReportRecord.objects.create(
                        work_order=wo, dispatch=dp, seq=step.seq,
                        step_name=step.name, qty=plan_qty, good_qty=good,
                        scrap_qty=scrap, unit="piece",
                        operator="演示",
                        reported_at=end,
                        remark="演示数据",
                    )
                    created_rep += 1
                    total_good += good
                    total_scrap += scrap
                    cursor = end

                wo.finished_qty = total_good
                wo.good_qty = total_good
                wo.scrap_qty = total_scrap
                wo.actual_start = wo.dispatches.order_by("actual_start").first().actual_start
                wo.actual_end = wo.dispatches.order_by("-actual_end").first().actual_end
                wo.status = WoStatus.DONE
                wo.save(update_fields=["finished_qty", "good_qty", "scrap_qty",
                                       "actual_start", "actual_end", "status"])
                created_wo += 1

        self.stdout.write(self.style.SUCCESS(
            f"演示数据已生成：工单 {created_wo} / 派工单 {created_dp} / 报工 {created_rep}"
            f"（路线 {route.code}，产品 {product.code}）"))
        self.stdout.write("提示：这批数据带前缀 "
                          f"{SIM_PREFIX}，仿真页口径里应标注「含演示数据」。")

    # ---------------- 内部 ----------------
    def _reset(self):
        qs = WorkOrder.objects.filter(wo_no__startswith=SIM_PREFIX)
        n = qs.count()
        if not n:
            return
        ReportRecord.objects.filter(work_order__in=qs).delete()
        DispatchList.objects.filter(work_order__in=qs).delete()
        qs.delete()
        self.stdout.write(f"已删除 {n} 张演示工单及其派工/报工")

    def _pick_route(self):
        """选一条工序最多、且每道工序对应车间都有可用机台的路线。

        为什么挑工序最多的：工序越多，趋势图上的时间序列越有层次；
        而**必须有可用机台**是为了避免生成"有派工单但没有机台"的行 ——
        那种行会让"机台等价性"统计出现 null，看起来像缺陷。
        """
        best = None  # ProcessRoute
        for route in ProcessRoute.objects.filter(is_active=True).prefetch_related("steps"):
            steps = list(route.steps.all())
            if not steps:
                continue
            ok = all(Machine.objects.filter(
                workshop=s.workshop, status__in=["running", "standby"]).exists()
                for s in steps)
            if not ok:
                continue
            if best is None or len(steps) > len(best.steps.all()):
                best = route
        return best
