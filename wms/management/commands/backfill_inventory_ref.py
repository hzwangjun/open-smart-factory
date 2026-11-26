"""把库存行的「来源单据」快照按流水回填一遍。

## 为什么需要这个命令

`Inventory.ref_type/ref_no/ref_name` 是**最后一次入账来源的快照**（见
`wms.models.Inventory` 上那三个字段的注释）。快照有两个特性：

1. **只在入库路径上写**。所以本次上线之前就已经进库的货，快照是空的 ——
   不是数据错了，是那时候还没有这三个字段。
2. **可以随时重建**。权威是 `StockMovement`（历史事实、不可变），
   快照只是为了"库位网格"这类高频读场景不必按 (物料,批次,库位) 反查流水。

这个命令就是把 (2) 做成可执行的：每行库存去流水里找**最近一条入账**，
把它的 `ref_type/ref_no` 抄回库存行。

## 口径（写死，不许各算各的）

- 只认 `mtype=inbound`（含移库的入侧、工单完工入库）：出库不该改写"这格货从哪来"。
- 同一 (物料, 批次, 库位) 有多条入库流水时，取 **created_at 最大**的那条。
- 边界：流水里根本没有 `ref_no` 的行（例如手工入库）**保持原样**，
  不写空、也不清空已有值 —— 这个命令只补不删。

## 用法

    python manage.py backfill_inventory_ref            # 只看会改哪些（默认 dry-run）
    python manage.py backfill_inventory_ref --apply    # 真写
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from wms.models import Inventory, MovementType, StockMovement


class Command(BaseCommand):
    help = "按流水回填库存行的来源单据快照（默认 dry-run）"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="真的写库；不加只打印计划")
        parser.add_argument("--limit", type=int, default=0,
                            help="最多处理多少行（0=不限，调试用）")

    def handle(self, *args, **opts):
        apply_it = bool(opts["apply"])
        limit = int(opts["limit"] or 0)

        rows = Inventory.objects.select_related("location").order_by("id")
        if limit:
            rows = rows[:limit]

        planned = []
        for inv in rows:
            # 已经填过的不动：快照由入库路径维护，这里只补历史空值。
            if inv.ref_no:
                continue
            mv = (StockMovement.objects
                  .filter(mtype=MovementType.INBOUND,
                          material_code=inv.material_code,
                          batch_no=inv.batch_no,
                          location=inv.location,
                          ref_no__gt="")
                  .order_by("-created_at", "-id")
                  .first())
            if mv is None:
                continue
            planned.append((inv, mv))

        if not planned:
            self.stdout.write("没有需要回填的库存行（全部已有来源单号）。")
            return

        for inv, mv in planned:
            self.stdout.write(
                f"{inv.location.code:16s} {inv.material_code:14s}"
                f" 批次 {inv.batch_no or '-':12s}"
                f" ← {mv.ref_type or '?'}:{mv.ref_no}"
                f"（流水 {mv.movement_no}）")

        if not apply_it:
            self.stdout.write(self.style.WARNING(
                f"将回填 {len(planned)} 行（dry-run，未写库）。"
                f"确认无误后加 --apply 执行。"))
            return

        with transaction.atomic():
            for inv, mv in planned:
                inv.ref_type = mv.ref_type or ""
                inv.ref_no = mv.ref_no or ""
                # 名称流水里没有，只有类型与单号（历史数据的局限），留空不编造。
                inv.save(update_fields=["ref_type", "ref_no", "updated_at"])
        self.stdout.write(self.style.SUCCESS(
            f"已回填 {len(planned)} 行库存来源单据。"))
