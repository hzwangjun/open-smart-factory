"""回填无批次的库存行与领料流水（2026-11-18）。

    python manage.py backfill_issue_batch --dry-run
    python manage.py backfill_issue_batch

## 为什么需要
`WmsService.outbound` 按"每条库存行的批次"各记一条流水；库存行批次为空时，
流水批次也为空。这样的领料在谱系（成品→原料批次）里是个断点：
查不到用了哪家供应商的哪批料，食品接触合规追溯就断在这里。

## 回填策略（推断，不是实测）
按"同物料最近一次有批次的入库流水"的批次回填，并在 `remark` 写清
**「批次推断回填」+ 日期**。为什么不回填成看起来像实测的值：
以后排查的人必须能一眼分出"这批次是系统记的"还是"人猜的" ——
两者混淆比留空更危险（留空至少诚实）。

## 找不到参照怎么办
保持为空并打印清单，由仓储人工确认。**不编批次号**。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from wms.models import Inventory, MovementType, StockMovement

MARK = "批次推断回填（2026-11-18，按同物料最近入库批次）"


class Command(BaseCommand):
    help = "回填无批次的库存行与领料流水（推断值带 remark 标记）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        invs = list(Inventory.objects.filter(batch_no=""))
        flows = list(StockMovement.objects.filter(ref_type="material_issue",
                                                 batch_no=""))
        self.stdout.write(f"无批次库存行 {len(invs)} / 无批次领料流水 {len(flows)}")
        if dry:
            for i in invs[:10]:
                self.stdout.write(f"  [库存] {i.material_code} @ {i.location.code} "
                                  f"qty={i.quantity}")
            for f in flows[:10]:
                self.stdout.write(f"  [流水] {f.movement_no} {f.material_code}")
            self.stdout.write("dry-run：未写库")
            return

        def latest_batch(material_code):
            row = (StockMovement.objects
                   .filter(material_code=material_code, mtype=MovementType.INBOUND)
                   .exclude(batch_no="").order_by("-created_at", "-id").first())
            return row.batch_no if row else ""

        filled_inv = filled_flow = 0
        missing = []
        with transaction.atomic():
            for inv in invs:
                b = latest_batch(inv.material_code)
                if not b:
                    missing.append(f"库存 {inv.material_code}@{inv.location.code}")
                    continue
                inv.batch_no = b
                inv.save(update_fields=["batch_no"])
                filled_inv += 1
            for f in flows:
                b = latest_batch(f.material_code)
                if not b:
                    missing.append(f"流水 {f.movement_no}/{f.material_code}")
                    continue
                f.batch_no = b
                f.remark = (f.remark + " " if f.remark else "") + MARK
                f.save(update_fields=["batch_no", "remark"])
                filled_flow += 1

        self.stdout.write(self.style.SUCCESS(
            f"回填：库存行 {filled_inv} / 领料流水 {filled_flow} / "
            f"无参照 {len(missing)}"))
        if missing:
            self.stdout.write(self.style.WARNING(
                "以下没有同物料入库批次可参照，需仓储人工确认（未编造批次号）："))
            for x in missing[:20]:
                self.stdout.write("  - " + x)
