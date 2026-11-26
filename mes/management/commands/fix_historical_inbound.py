"""把「切换前已完工、但还没收货」的生产入库单补刷成已入库（2026-10-26）。

## 为什么需要它

2026-10-26 起，完工入库从「自动收货」改成「只建单、等仓库确认」
（见 `mes/handlers.py::_receive_via_inbound_document`）。
于是库里可能存在一批**切换前就该入库、但卡在待收货**的单
（历史数据、测试遗留、或切换瞬间正在跑的单）。

用户口径（原话）：**「没扫码已经入库的完工品属于历史数据，把数据刷成已入库」**。

## ⚠ 必须给时间边界，否则会**抢掉扫码这一步**

如果无脑把所有 `confirmed` 单都刷成 done，那么**切换后**新建、正等着仓管
扫码的单也会被刷掉 —— 扫码入库这个流程就等于没上线，而且**不会报错**。

所以：
  · `--before <时间>`：只刷这个时刻**之前创建**的单（切换时点）；
  · `--all`：显式表示"我就是要刷全部"，不看时间；
  · 两个都不给 → **直接拒绝并说清原因**，不猜。

## 为什么不能只改 status

`done` 是结果不是原因：库存要在 `complete_warehouse_task` 里写、流水要落一条。
只把 status 改成 done，账面就变成"单据已入完、库存没动" —— 比不修更糟，
因为看单据说"入了"，看库存说"没有"，两边都像对的。
所以这里走的是和**扫码/人工入库同一条** service（`receive_all_and_putaway`）。

## 用法

    python manage.py fix_historical_inbound --before "2026-10-26 21:00"          # 只看
    python manage.py fix_historical_inbound --before "2026-10-26 21:00" --apply  # 真刷
"""
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from wms.models import InboundOrder


class Command(BaseCommand):
    help = "把历史（切换前）已完工未收货的生产入库单补刷成已入库"

    def add_arguments(self, parser):
        parser.add_argument("--before", help="只处理这个时间点之前创建的单"
                                            "（格式 2026-10-26 21:00 或 ISO）")
        parser.add_argument("--all", action="store_true",
                            help="不按时间过滤，处理全部待收货的生产入库单")
        parser.add_argument("--apply", action="store_true",
                            help="真的写库；不加只打印候选")

    def handle(self, *args, **opts):
        if not opts["before"] and not opts["all"]:
            raise CommandError(
                "必须给 --before <切换时间> 或 --all。\n"
                "原因：不加边界会把**切换后新建、正等仓管扫码**的单也刷掉，"
                "扫码入库这个流程等于没上线，而且不会报错。\n"
                "真正要刷全部时请显式写 --all。")

        qs = (InboundOrder.objects
              .filter(biz_type="production",
                      status__in=("draft", "confirmed", "receiving"))
              .select_related("warehouse")
              .prefetch_related("lines")
              .order_by("created_at"))

        cutoff = None
        if opts["before"]:
            cutoff = self._parse(opts["before"])
            qs = qs.filter(created_at__lt=cutoff)

        rows = list(qs)
        tag = "" if opts["apply"] else "[只看] "
        self.stdout.write(
            f"{tag}待补刷的生产入库单：{len(rows)} 张"
            + (f"（创建时间早于 {timezone.localtime(cutoff):%Y-%m-%d %H:%M}）"
               if cutoff else "（未按时间过滤 --all）"))

        if not rows:
            self.stdout.write(self.style.SUCCESS("没有需要补刷的单据。"))
            return

        if not opts["apply"]:
            for o in rows:
                plan = sum(self._dec(l.plan_qty) for l in o.lines.all())
                recv = sum(self._dec(l.received_qty) for l in o.lines.all())
                self.stdout.write(
                    f"  {o.order_no:18s} {o.get_status_display():8s} "
                    f"来源 {o.source_no or '-':20s} 应收 {plan} 已收 {recv}")
            self.stdout.write("\n以上为预览。确认无误后加 --apply 真正写库。")
            return

        from wms.services import receive_all_and_putaway

        done, skipped, failed = 0, 0, []
        for o in rows:
            try:
                # 与扫码/人工入库**同一条实现**：收货 + 上架 + 写库存 + 落流水
                o2, got = receive_all_and_putaway(
                    o, actor="fix_historical_inbound", executor="历史补刷",
                    ref_type="dispatch_step" if o.source_no else "inbound_order",
                    ref_no=o.source_no or o.order_no)
            except Exception as exc:                  # noqa: BLE001 - 一张坏单不该中断整批
                failed.append(f"{o.order_no}: {exc}")
                continue
            if got:
                done += 1
                self.stdout.write(f"  ✓ {o.order_no} → {o2.get_status_display()}")
            else:
                skipped += 1
                self.stdout.write(f"  · {o.order_no} 没有待收的行，跳过")

        self.stdout.write(self.style.SUCCESS(
            f"补刷完成：{done} 张已入库，{skipped} 张跳过，{len(failed)} 张失败"))
        for msg in failed:
            self.stdout.write(self.style.ERROR("  ✗ " + msg))
        if failed:
            raise SystemExit(1)

    @staticmethod
    def _dec(value):
        from decimal import Decimal

        return Decimal(str(value or 0))

    @staticmethod
    def _parse(text):
        """兼容 `2026-10-26 21:00` 与 ISO。**本地时间**，转成 aware 再比较。"""
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                naive = datetime.strptime(text, fmt)
                return timezone.make_aware(naive)
            except ValueError:
                continue
        raise CommandError(f"看不懂的时间：{text}（用 2026-10-26 21:00 这种格式）")
