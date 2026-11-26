"""按《工序产出物与入库仓配置.md》给工序填三列配置（幂等）。

这份表是**唯一输入**：改配置只改这里（或者直接在后台改工序），
**不要在代码里写 `if step.name == "凹印"`** —— 名字一改代码就静默走错分支，
而上一轮"柔印并入凹印"正是这么发生的。

配置（业务侧已定稿，本命令只是把它落库）：

| 工序 | 产出物 | 入库仓 | 模式 |
|---|---|---|---|
| 制布 | S-BU-101 | WH-LS-FABR | inbound |
| 凹印 | —— | —— | none（印的还是那张外购膜，不建库存账）|
| 淋膜 | S-LM-201 | WH-LS-COAT | inbound |
| 复合 | S-CP-301 | WH-LS-COAT | inbound（备用行）|
| 制袋 | 该路线的成品 | WH-LS-BAG | inbound（线边仓 = 待检区）|
| 质检入库 | 该路线的成品 | WH-FIN | transfer（线边 → 成品仓）|

`复 合`在现有 7 条真实路线里不存在（工艺重配后复合并入淋膜），
这里仍然登记它的配置：将来某产品确认走胶复合时，**照表填好就能用**，
不用改代码。若一条路线里没有这道工序，命令会如实报出来，不是静默跳过。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.models import ProcessStep, Product, StepOutputMode
from wms.models import Warehouse

# 工序名 → (产出物编码 或 None, 仓库编码 或 "SELF"=该路线的产品, 模式)
# "SELF" 用字符串而不是额外打标记：它表达的是"产出物 = 走这条路线的那个产品"。
CONFIG = {
    "制布": ("S-BU-101", "WH-LS-FABR", StepOutputMode.INBOUND),
    "凹印": (None, None, StepOutputMode.NONE),
    "淋膜": ("S-LM-201", "WH-LS-COAT", StepOutputMode.INBOUND),
    "复合": ("S-CP-301", "WH-LS-COAT", StepOutputMode.INBOUND),
    "制袋": ("SELF", "WH-LS-BAG", StepOutputMode.INBOUND),
    "质检入库": ("SELF", "WH-FIN", StepOutputMode.TRANSFER),
}


class Command(BaseCommand):
    help = "按配置表给工序填 产出物/入库仓/模式 三列（幂等）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只报告将发生的改动，不写库")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        changes, warns = [], []
        missing_wh = []

        def wh(code):
            if code is None:
                return None
            w = Warehouse.objects.filter(code=code).first()
            if w is None and code not in missing_wh:
                missing_wh.append(code)
            return w

        with transaction.atomic():
            for step in ProcessStep.objects.select_related("route__product"):
                conf = CONFIG.get(step.name)
                if conf is None:
                    warns.append(f"{step.route.product.code} 的工序「{step.name}」"
                                 f"不在配置表里，保持原样（不猜）")
                    continue
                prod_code, wh_code, mode = conf
                if prod_code == "SELF":
                    product = step.route.product
                elif prod_code is None:
                    product = None
                else:
                    product = Product.objects.filter(code=prod_code).first()
                    if product is None:
                        warns.append(f"工序「{step.name}」的产出物 {prod_code} 不存在")
                warehouse = wh(wh_code)

                if (step.output_product_id != (product.pk if product else None)
                        or step.output_warehouse_id != (warehouse.pk if warehouse else None)
                        or step.output_mode != mode):
                    if not dry:
                        step.output_product = product
                        step.output_warehouse = warehouse
                        step.output_mode = mode
                        step.save(update_fields=["output_product",
                                                 "output_warehouse",
                                                 "output_mode"])
                    changes.append(
                        (step.route.product.code, step.name,
                         f"{prod_code or '—'} / {wh_code or '—'} / {mode}"))
            if dry:
                transaction.set_rollback(True)

        prefix = "[dry-run] " if dry else ""
        self.stdout.write(f"{prefix}配置工序产出 {len(changes)} 道")
        for pcode, sname, detail in changes[:8]:
            self.stdout.write(f"  {pcode:10s} {sname:6s} {detail}")
        if len(changes) > 8:
            self.stdout.write(f"  …共 {len(changes)} 道")
        for w in warns:
            self.stdout.write(f"  ⚠ {w}")
        if missing_wh:
            self.stdout.write(f"  ⚠ 缺仓台账 {missing_wh} —— 相关工序入库会失败")
        self._reconcile()

    def _reconcile(self):
        """对账：按工序名统计配置分布，任何人一眼能看出"哪道没配"。"""
        from collections import Counter

        rows = Counter(
            (s.name, s.output_mode) for s in ProcessStep.objects.all())
        self.stdout.write("  对账（工序名 / 模式 → 道数）：")
        for (name, mode), n in sorted(rows.items()):
            self.stdout.write(f"    {name:6s} {mode:8s} {n}")
        unset = ProcessStep.objects.filter(output_warehouse__isnull=True) \
            .exclude(output_mode=StepOutputMode.NONE).count()
        self.stdout.write(f"  入库仓为空且模式不是 none 的工序：{unset} 道"
                          f"（这些工序完工时不会入库）")
