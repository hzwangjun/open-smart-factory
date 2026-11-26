"""演示数据自洽检查。

为什么单独一个命令，不进常规测试套件
----------------------------------
1. **测试库是空的**：这类断言在空库上一上来必红 → 会被注释掉或跳过，
   于是"检查存在"变成"检查被跳过"。
2. **演示库的数据在变**：必须在任意时刻独立跑一次都有意义 ——
   不能依赖"刚 seed 完"这个前提。
3. **每条"必须为 0"的断言都要配一条"存在"断言**。
   `assert not Model.objects.filter(BAD).exists()` 是 ∀x ¬P(x)，
   **在空集上永远为真**：派工表为空时，"没有派工丢工序归属"自动通过。
   它从不失败，也就从不证明任何事 ——
   "从不失败的断言"和"坏掉的断言"在 CI 输出上完全一样。

三档断言（输出顺序 = 整改顺序）
------------------------------
  第一档 存在（防空转）：被测对象必须真的存在，否则后面都是空转
  第二档 为 0（防损害）：不允许的形态一条都不能有
  第三档 自洽（防矛盾）：不同表 / 不同层的数字必须对得上

为什么"一次报全部违规"而不是遇到第一条就退出
----------------------------------------
否则整改会变成"改一条 → 跑一次 → 发现下一条"，一天跑不完一轮。
报错信息本身是产品，它决定整改要几轮。

用法
----
    python manage.py check_seed
    python manage.py check_seed --demo        # 演示库（同默认）
退出码 0 = 全绿；1 = 有违规。
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import F, Sum

from mes.models import DispatchList, ReportRecord, WorkOrder
from om.models import SalesOrder
from wms.models import StockMovement


class Command(BaseCommand):
    help = "检查演示数据是否自洽（存在 / 为0 / 自洽 三档）"

    def add_arguments(self, parser):
        parser.add_argument("--demo", action="store_true",
                            help="检查演示库（默认行为，保留此开关以便扩展）")

    def handle(self, *args, **options):
        violations = []          # [(档位, 说明)]

        # ============ 第一档：存在（否则后面的断言全是空转） ============
        exist_checks = [
            ("工单", WorkOrder.objects.count()),
            ("订单", SalesOrder.objects.count()),
            ("派工单", DispatchList.objects.count()),
            ("报工记录", ReportRecord.objects.count()),
            ("入库流水",
             StockMovement.objects.filter(mtype="inbound").count()),
            # 这一条同样是"存在"断言：没有它，第三档的
            # "Σ已交付 == Σ销售出库" 会在 0 == 0 上空转成立 ——
            # 恒等是对的，但"一次都没发过货"这件事被它掩盖了。
            ("销售出库流水",
             StockMovement.objects.filter(ref_type="sales_order").count()),
        ]
        for name, n in exist_checks:
            if n == 0:
                violations.append(
                    ("存在", f"{name} 为 0 —— 后续'必须为 0'的断言都将是"
                             f"空集恒真（空转的真），先补种子数据"))

        # ============ 第二档：为 0（不允许的形态） ============
        zero_checks = [
            ("有产量却未开工",
             WorkOrder.objects.filter(status="not_started",
                                      finished_qty__gt=0).count()),
            ("达标却未完工",
             WorkOrder.objects.filter(finished_qty__gte=F("plan_qty"))
             .exclude(status="done").count()),
            ("未达标却已完工",
             WorkOrder.objects.filter(status="done",
                                      finished_qty__lt=F("plan_qty")).count()),
            ("报工未挂派工",
             ReportRecord.objects.filter(dispatch__isnull=True).count()),
            ("派工丢工序归属",
             DispatchList.objects.filter(step__isnull=True).count()),
        ]
        # 反向断言：正向抓"漏做"，反向抓"抢跑"，两者不对称
        for wo in WorkOrder.objects.exclude(status="done"):
            if StockMovement.objects.filter(
                    ref_type="work_order", ref_no=wo.wo_no,
                    mtype="inbound").exists():
                violations.append(
                    ("为0", f"{wo.wo_no} 未完工却有入库（抢跑）"))
        for wo in WorkOrder.objects.filter(status="done"):
            if not StockMovement.objects.filter(
                    ref_type="work_order", ref_no=wo.wo_no,
                    mtype="inbound").exists():
                violations.append(
                    ("为0", f"{wo.wo_no} 已完工却无入库（漏做）"))

        for name, n in zero_checks:
            if n:
                violations.append(("为0", f"{name}：{n} 条"))

        # ============ 第三档：自洽（跨表 / 跨层数字对得上） ============
        delivered = SalesOrder.objects.aggregate(
            s=Sum("delivered_qty"))["s"] or Decimal("0")
        outbound = StockMovement.objects.filter(
            ref_type="sales_order").aggregate(s=Sum("quantity"))["s"] \
            or Decimal("0")
        inbound = StockMovement.objects.filter(
            mtype="inbound").aggregate(s=Sum("quantity"))["s"] \
            or Decimal("0")

        # 层1 单据 ↔ 流水：恒等，不需要任何假设
        if Decimal(delivered) != Decimal(outbound):
            violations.append(
                ("自洽", f"层1 单据↔流水：Σ已交付={delivered} "
                         f"≠ Σ销售出库={outbound}（账实不符）"))
        # 层2 流水守衡
        if Decimal(outbound) > Decimal(inbound):
            violations.append(
                ("自洽", f"层2 守衡：Σ出库={outbound} > Σ入库={inbound}"))

        # ============ 输出（按档分组，一次报全） ============
        self.stdout.write("")
        self.stdout.write("基础量：" + "  ".join(
            f"{n}={c}" for n, c in exist_checks))
        self.stdout.write(
            f"层1 Σ已交付={delivered}  Σ销售出库={outbound}")
        self.stdout.write(f"层2 Σ入库={inbound}")
        self.stdout.write("")

        if not violations:
            self.stdout.write(self.style.SUCCESS(
                "全绿：三档断言全部通过"))
            return

        self.stdout.write(self.style.ERROR(
            f"发现 {len(violations)} 项违规（按整改顺序输出）："))
        for tier in ("存在", "为0", "自洽"):
            items = [msg for t, msg in violations if t == tier]
            if not items:
                continue
            self.stdout.write(f"\n  [{tier}]")
            for msg in items:
                self.stdout.write(f"    - {msg}")

        raise SystemExit(1)
