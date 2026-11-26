"""造 3 条**待执行的上架任务**供派工验收（幂等）。

## 为什么不直接 create `WarehouseTask`
直接造任务会绕过"收货才生成任务"这条约束 —— 等于给自己留一个后门，
而验收时它恰好会掩盖"收货没生成任务"这类真问题。
所以这三条一律走 `create_inbound_order → confirm → receive_inbound_line`
（和界面完全同一条路），任务由收货自动生成。

## 为什么每行必须给 `target_location`，而且要**分到不同货位**
1. 不给货位：`complete_warehouse_task` 会拒绝（"还没有目标货位"），
   模拟执行到 done 时失败 —— 现象是"任务完成了但库存没变"，看起来像 bug。
2. 三条都指同一个货位：会撞上「同货位未完成上架任务唯一索引」，
   第二条任务直接建不出来，而报错是唯一约束 —— 也像 bug。
   分三个货位两个问题一起解决。

## 幂等
按 `source_no = seed-assign-1/2/3` 对齐：已完整（已收货 + 有任务）的跳过，
缺的补齐。连跑两次：单据数、任务数都不变。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from wms.models import InboundOrder, Location, Warehouse
from wms.services import (confirm_inbound_order, create_inbound_order,
                          receive_inbound_line)

WAREHOUSE_CODE = "WH-ASRS-01"
MATERIAL = ("M-PE-02", "PE 粒子（吹膜级）")
PLAN = [(1, 50), (2, 60), (3, 70)]      # (序号, 数量) → source_no = seed-assign-<序号>


class Command(BaseCommand):
    help = "造 3 条待执行的上架任务（走建单→确认→收货，幂等）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        wh = Warehouse.objects.filter(code=WAREHOUSE_CODE).first()
        if wh is None:
            self.stderr.write(f"缺 {WAREHOUSE_CODE}，先跑 seed_asrs")
            return

        # ① 先算出**还差哪几条**（已经收货且有任务的跳过）。
        #    顺序很重要：第一版先挑货位再判断跳过，结果第二次跑时三个货位
        #    都被"自己上次造的任务"占着，报"货位不够"—— 那不是真不够。
        todo = []
        for idx, qty in PLAN:
            order = InboundOrder.objects.filter(
                source_no=f"seed-assign-{idx}").first()
            line = order.lines.first() if order else None
            done = (line is not None and float(line.received_qty) > 0
                    and line.tasks.exists())
            if not done:
                todo.append((idx, qty))
        skipped = len(PLAN) - len(todo)

        # ② 挑货位：排除**别人**占着的（自家 seed-assign 的任务不算冲突）
        from wms.models import WarehouseTask

        busy = set(WarehouseTask.objects
                   .filter(task_type="putaway",
                           status__in=["pending", "assigned", "running"],
                           to_location__isnull=False)
                   .exclude(inbound_line__order__source_no__startswith="seed-assign-")
                   .values_list("to_location_id", flat=True))
        slots = [loc for loc in
                 Location.objects.filter(warehouse=wh, row__isnull=False)
                 .order_by("code") if loc.pk not in busy]
        if len(slots) < len(todo):
            self.stderr.write(
                f"{WAREHOUSE_CODE} 空余货位 {len(slots)} 个，不够分 {len(todo)} 条"
                f"（已被别人占用的 {len(busy)} 个；先跑 seed_asrs 或清掉旧任务）")
            return

        created = 0
        with transaction.atomic():
            for (idx, qty), slot in zip(todo, slots):
                source_no = f"seed-assign-{idx}"
                order = InboundOrder.objects.filter(source_no=source_no).first()
                if order is None:
                    order = create_inbound_order(
                        wh, [{"material_code": MATERIAL[0],
                              "material_name": MATERIAL[1], "unit": "kg",
                              "plan_qty": qty, "target_location": slot,
                              "batch_no": f"SEED-A{idx}"}],
                        biz_type="purchase", source_no=source_no,
                        remark="派工验收样本（seed_assign_tasks）", actor="seed")
                if order.status == "draft":
                    confirm_inbound_order(order, actor="seed")
                if order.status == "confirmed":
                    receive_inbound_line(order.lines.first(), qty, actor="seed")
                created += 1

            self._report(created, skipped, dry)
            if dry:
                transaction.set_rollback(True)

    def _report(self, created, skipped, dry):
        from wms.models import WarehouseTask

        prefix = "[dry-run 预计] " if dry else ""
        # 任务的 `source_no` 是**入库单号**（IN-…），不是 seed-assign-*；
        # 要按单据的来源单号反查，否则报告恒为空（第一版就是这么报的 0 条）。
        tasks = list(WarehouseTask.objects
                     .filter(inbound_line__order__source_no__startswith="seed-assign-")
                     .select_related("to_location")
                     .order_by("source_no"))
        pending = [t for t in tasks if t.status == "pending"]
        self.stdout.write(f"{prefix}选用货位：" +
                          " / ".join(t.to_location.code for t in tasks
                                     if t.to_location))
        self.stdout.write(
            f"{prefix}pending 上架任务 {len(pending)} 条"
            f"（共 {len(tasks)} 条来自 seed-assign-*）：")
        for t in tasks:
            self.stdout.write(
                f"  {t.source_no:15s} {t.task_no}  "
                f"{t.material_code} {t.quantity}{t.unit}  "
                f"→ {t.to_location.code if t.to_location else '(无货位)'}  "
                f"[{t.get_status_display()}]")
        self.stdout.write(
            f"本次：新建/补齐 {created} 条、已存在跳过 {skipped} 条")
