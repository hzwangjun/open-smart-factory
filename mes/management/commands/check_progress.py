"""进度巡检：找出"状态与数量脱钩"的单据。

## 为什么需要它

用户报的现象是"进度不跟着数据走"、"已完工的单据显示 0%"。这类数据的共同点是：
**状态、数量、流水三者各自都合法，只有它们之间的关系不成立** ——
所以任何单点校验都不会报错，只有把三者放一起比才看得出来。

## 三类矛盾

1. **派工单**：`done` 但 `done_qty=0`；`done_qty > plan_qty`（超产）；
   `progress_pct` 与 `done_qty/plan_qty` 不符
2. **销售订单**：`done` 但 `delivered_qty < total_qty`
3. **生产工单**：`finished_qty` ≠ **末道工序**的报工合计；`done` 但 `finished_qty < plan_qty`
   （工序级派工下每道都按整批报工，全算会得出 N 倍，见 `_work_order_issues` 的说明）

## 退出码

有矛盾 = 1、干净 = 0 —— 这样它能直接进 CI，也能在修数据前后各跑一次做对照。
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import Sum

from mes.models import DispatchStatus, ReportRecord, WoStatus, WorkOrder
from om.models import OrderStatus, SalesOrder


class Command(BaseCommand):
    help = "巡检进度矛盾（状态与数量脱钩），有矛盾返回退出码 1"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20,
                            help="每类最多打印几条明细（默认 20）")

    def handle(self, *args, **opts):
        limit = opts["limit"]
        sections = [
            ("派工单：已完工但 0 产量 / 超产 / 进度不符", self._dispatch_issues()),
            ("销售订单：已完工但发货量不足", self._order_issues()),
            ("生产工单：完工量 ≠ 末道报工合计 / 已完工但未达标", self._work_order_issues()),
            # 2026-10-20 加：派工单的车间归口与"工序/机台"不一致
            # 起因：WO-20261019-0003-03 的派工单 workshop='fabric'，
            # 但工序是"制袋"(bag)、机台也是制袋机(bag) —— 孪生上会显示
            # "制袋机上挂一张制布单"，现场一定问。这类单不会报错，只能靠巡检。
            ("派工单：车间归口与工序/机台不一致", self._dispatch_workshop_issues()),
        ]

        total = 0
        for title, rows in sections:
            total += len(rows)
            self.stdout.write("")
            self.stdout.write(self.style.MIGRATE_HEADING(f"【{title}】{len(rows)} 条"))
            for line in rows[:limit]:
                self.stdout.write(f"  {line}")
            if len(rows) > limit:
                self.stdout.write(f"  …另有 {len(rows) - limit} 条未打印")

        self.stdout.write("")
        if total:
            self.stdout.write(self.style.ERROR(f"共 {total} 条矛盾"))
            # 退出码让它可以进 CI：有矛盾就不能算"通过"
            raise SystemExit(1)
        self.stdout.write(self.style.SUCCESS("共 0 条矛盾"))

    # ---------- 0. 派工单的车间归口 ----------
    def _dispatch_workshop_issues(self):
        """派工单的 workshop 应当落在 {工序车间, 机台车间} 里。

        ## 为什么这条值得进巡检
        空间归属只能来自**设备主数据**（`Machine.workshop`），而单据上的车间是
        "责任归口"，它可以为空、可以填错、也会随调拨变。
        两者不一致时**任何接口都不会报错**，但孪生上会出现
        "制袋机上挂一张制布单" —— 用户看到只会说"这系统数不对"，而没人能解释。

        判据刻意宽松：只要等于**工序车间或机台车间之一**就算过。
        两个都为空时不判（那是"没维护"，不是"填错"，另一条巡检管）。
        """
        from mes.models import DispatchList

        out = []
        qs = (DispatchList.objects
              .select_related("step", "machine")
              .exclude(status="cancelled"))
        for d in qs:
            step_ws = getattr(d.step, "workshop", "") or ""
            machine_ws = getattr(d.machine, "workshop", "") or ""
            allowed = {w for w in (step_ws, machine_ws) if w}
            if not allowed:
                continue        # 两边都没维护 → 不在这里判
            if not (d.workshop or "").strip():
                # 单据车间**空**是"没填责任归口"，不是"填错" —— 两件事分开。
                # 空车间在孪生上不影响空间归属（那用 machine.workshop），
                # 所以不算矛盾；要治"没填"另立一条（另议）。
                continue
            if d.workshop not in allowed:
                out.append(
                    f"[车间归口不一致] {d.dispatch_no} 单据车间={d.workshop or '(空)'}"
                    f" 工序车间={step_ws or '(空)'} 机台车间={machine_ws or '(空)'}")
        return out

    # ---------- 1. 派工单 ----------
    @staticmethod
    def _dispatch_issues():
        from mes.models import DispatchList

        out = []
        done_zero = DispatchList.objects.filter(
            status=DispatchStatus.DONE, done_qty__lte=0)
        for d in done_zero[:200]:
            out.append(f"[done/0产量] {d.dispatch_no} 已完工但 done_qty=0"
                       f"（计划 {d.plan_qty}）")

        # 超产与进度不符：一次遍历比两个数。
        # 用纯 Python 比而不用 extra/annotate —— 换库时 SQL 片段最容易静默失效，
        # 而这条命令的用途就是"我信它才跑它"。
        for d in DispatchList.objects.filter(plan_qty__gt=0).only(
                "dispatch_no", "done_qty", "plan_qty").iterator():
            done = Decimal(str(d.done_qty or 0))
            plan = Decimal(str(d.plan_qty or 0))
            if done > plan:
                out.append(f"[超产] {d.dispatch_no} 完成 {done} > 计划 {plan}")
            # progress_pct 是 property（不是字段），拿不到就现场算一遍比对
            expected = round(float(done) / float(plan) * 100, 1)
            if abs(float(d.progress_pct) - expected) > 0.05:
                out.append(f"[进度不符] {d.dispatch_no} progress_pct="
                           f"{d.progress_pct} 但 done/plan={expected}")
        return out

    # ---------- 2. 销售订单 ----------
    @staticmethod
    def _order_issues():
        out = []
        for so in SalesOrder.objects.filter(status=OrderStatus.DONE).only(
                "order_no", "total_qty", "delivered_qty"):
            if Decimal(str(so.delivered_qty or 0)) < Decimal(str(so.total_qty or 0)):
                out.append(f"[done/未发满] {so.order_no} 已完工但发货 "
                           f"{so.delivered_qty}/{so.total_qty}")
        return out

    # ---------- 3. 生产工单 ----------
    @staticmethod
    def _work_order_issues():
        """工单完工量 = **末道工序的报工合计**，不是全部报工之和。

        为什么：工序级派工下，一张工单的每道工序都按整批报工（制布 50000、
        凹印 50000、制袋 50000、质检 50000），四道全算就是 200000 —— 而工单
        只产出 50000。`report_progress` 里本来就有"只有末道工序算工单产出"的
        规则（`counts_for_wo`），巡检必须用同一把尺，否则会把正确数据报成矛盾。

        （第一版就是按"全部报工之和"比的，结果把刚重放好的
          WO-20261018-0002 报成矛盾：工单 50000 vs 报工合计 200000。）
        """
        out = []
        for wo in WorkOrder.objects.select_related("route").only(
                "wo_no", "finished_qty", "plan_qty", "status", "route_id"):
            last_step_id = None
            if wo.route_id:
                last_step_id = (wo.route.steps.order_by("-seq")
                                .values_list("pk", flat=True).first())
            reports = ReportRecord.objects.filter(work_order=wo)
            # 历史整批报工（2026-10-19 补）：
            # 报工挂在"没挂工序"的派工单上（或干脆没有派工单），
            # 就**无法判定它属于哪道工序** —— 这类单是工序级派工之前的合法形态。
            # 硬按末道口径比会永远对不上：实测 WO-20261019-0012 工单记 200、
            # 末道合计 0，但报工流水合计正好 200（正是用户说的"按报工流水"的口径）。
            # 判据：存在这种报工 → 退化为"全部报工合计"。
            # ⚠ 这不是放宽判据：它只对"根本没有工序归属"的报工生效；
            # 一旦派工单挂了工序，就回到末道口径（那是更严格的尺）。
            from django.db.models import Q as _Q
            has_batch = reports.filter(
                _Q(dispatch__isnull=True) | _Q(dispatch__step__isnull=True)
            ).exists()
            if last_step_id is None or has_batch:
                total = reports.aggregate(t=Sum("qty"))["t"] or Decimal("0")
            else:
                total = (reports.filter(dispatch__step_id=last_step_id)
                         .aggregate(t=Sum("qty"))["t"] or Decimal("0"))
            if Decimal(str(wo.finished_qty or 0)) != Decimal(str(total)):
                out.append(f"[完工量≠末道报工合计] {wo.wo_no} 工单记 "
                           f"{wo.finished_qty}，末道报工合计 {total}")
            if (wo.status == WoStatus.DONE
                    and Decimal(str(wo.finished_qty or 0)) < Decimal(str(wo.plan_qty or 0))):
                out.append(f"[done/未达标] {wo.wo_no} 已完工但 "
                           f"{wo.finished_qty}/{wo.plan_qty}")
        return out
