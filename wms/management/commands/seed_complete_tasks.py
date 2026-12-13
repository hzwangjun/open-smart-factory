"""把 `seed_assign_tasks` 造的待执行上架任务推到 done，让立库有占用货位。

## 为什么需要它

`seed_assign_tasks` 造的是 **pending** 上架任务 —— 这是刻意的：
它要演示"收货生成任务 → 任务待执行"这条链，所以任务必须停在待执行。

但代价是：**立库永远是空的**。840 个货位全部 free，
「库位网格」和「立库 3D 视图」是一片灰，「仓库大屏」的库位占用率全是 0%。
README 的截图里这两页看不出任何能力。

所以拆成两条命令：造任务 / 完成其中一部分。

## 为什么只完成一部分，不全部完成

全做完就没有"待执行任务"可看了；一条都不做立库就是空的。
留 1 条 pending、2 条 done，两种状态在页面上同时存在。

## 幂等

按任务号对齐：已经是 done 的跳过。重复执行不会把剩下的也做完。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from wms.models import WarehouseTask
from wms.services import complete_warehouse_task


class Command(BaseCommand):
    help = "完成部分上架任务，让立库货位有占用（幂等）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--keep-pending", type=int, default=1,
            help="保留几条待执行任务不完成（默认 1）")

    @transaction.atomic
    def handle(self, *args, **options):
        keep = options["keep_pending"]

        pending = list(WarehouseTask.objects
                       .filter(status__in=["pending", "assigned"])
                       .order_by("task_no"))
        if not pending:
            self.stdout.write(self.style.SUCCESS("没有待执行任务，无需处理。"))
            return

        targets = pending[:max(len(pending) - keep, 0)]
        if not targets:
            self.stdout.write(self.style.WARNING(
                f"待执行任务只有 {len(pending)} 条，全部保留。"))
            return

        done = 0
        for t in targets:
            try:
                complete_warehouse_task(t)
                done += 1
                self.stdout.write(f"  完成 {t.task_no}")
            except Exception as e:  # noqa: BLE001
                # 单条失败不该中断整批：其余任务照常完成，
                # 失败原因打出来由人判断（多半是货位已被占用）。
                self.stdout.write(self.style.WARNING(
                    f"  跳过 {t.task_no}：{str(e)[:120]}"))

        from wms.models import Location
        used = Location.objects.filter(status="used").count()
        self.stdout.write(self.style.SUCCESS(
            f"本次完成 {done} 条；立库占用货位 {used} 个。"))
