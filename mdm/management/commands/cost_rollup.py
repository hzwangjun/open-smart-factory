"""半成品成本卷积：算一遍、可选落地、可选切换单价来源（幂等）。

    python manage.py cost_rollup                  # 只算并打印差异（不写库）
    python manage.py cost_rollup --write           # 把卷积值写进 Product.unit_price
    python manage.py cost_rollup --set-mode rollup # 把有默认 BOM 的半成品切成"卷积"

## 口径（同 `mdm/costing.py`，不要在这里另算一遍）

    半成品单价 = Σ(子行净用量 × 子件单价) ÷ 根行基准量

**只算材料成本，不含加工费**（人工/能耗/折旧）。所以切换成卷积之后，
半成品的价通常**低于**原来人工填的"标准成本"—— 后者含加工费。
这不是算错了，是口径不同；两个数要分清楚，不许混着讲。

## 为什么要 `--write`

`price_mode=rollup` 时生效价是**实时算**的，`unit_price` 只是"上次落地值"。
落地有两个用处：
  · 给不看界面的地方（导出、对接财务、历史快照）一个稳定数字；
  · 让"价格变了多少"可以按月对比（实时算永远只有一个当前值）。
""" 
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.costing import resolve
from mdm.models import BomHeader, PriceMode, Product, ProductType

REASON_TEXT = {
    "no_default_bom": "没有默认 BOM（去 BOM 维护设一套默认）",
    "cycle": "BOM 有环（自己的子件绕回自己，修数据）",
    "unpriced": "子件一个价都没有（去物料档案补单价）",
    "no_archive": "物料档案不存在",
    "depth": "层级超过上限（可能是环或层级过深）",
    "unit_mismatch": "根行基准量单位与档案单位量纲不一致（数据错，先核单位）",
    "unit_missing": "档案单位或根行单位为空/认不出（去物料档案填 kg/吨/个/万个）",
}


class Command(BaseCommand):
    help = "按 BOM 卷积半成品的材料成本（默认只算不写；--write 落地；--set-mode 切换来源）"

    def add_arguments(self, parser):
        parser.add_argument("--write", action="store_true",
                            help="把卷积结果写进 Product.unit_price")
        parser.add_argument("--set-mode", choices=[PriceMode.MANUAL, PriceMode.ROLLUP],
                            help="把有默认 BOM 的半成品单价来源切成 manual / rollup")

    def handle(self, *args, **opts):
        write = opts["write"]
        set_mode = opts["set_mode"]

        if set_mode:
            # 只切"半成品且确实有默认 BOM"的：原料/包材没有 BOM，切成 rollup
            # 只会让它们显示"算不出来"，而它们本来就该是人工采购价。
            targets = (Product.objects
                       .filter(product_type=ProductType.SEMI,
                               bom_headers__is_default=True)
                       .distinct())
            changed = 0
            with transaction.atomic():
                for product in targets:
                    if product.price_mode != set_mode:
                        Product.objects.filter(pk=product.pk).update(price_mode=set_mode)
                        changed += 1
                        self.stdout.write("  %-12s %s → %s"
                                          % (product.code, product.price_mode, set_mode))
            self.stdout.write("单价来源切换为 %s：%d 条（有默认 BOM 的半成品）"
                              % (set_mode, changed))

        rollup_products = list(Product.objects
                               .filter(price_mode=PriceMode.ROLLUP)
                               .order_by("code"))
        if not rollup_products:
            self.stdout.write("没有 price_mode=rollup 的物料，"
                              "可先跑 --set-mode rollup")
            return

        cache = {}
        rows, failed = [], []
        with transaction.atomic():
            for product in rollup_products:
                cost = resolve(product.code, cache=cache)
                rows.append((product, cost))
                if cost["value"] is not None and write:
                    Product.objects.filter(pk=product.pk).update(
                        unit_price=cost["value"])

        self.stdout.write("")
        self.stdout.write("卷积结果（%d 条%s）："
                          % (len(rows), "，已写入 unit_price" if write else "，未写库"))
        for product, cost in rows:
            old = product.unit_price
            if cost["value"] is None:
                failed.append(product.code)
                self.stdout.write(
                    "  %-12s 算不出来：%s"
                    % (product.code,
                       REASON_TEXT.get(cost["reason"], cost["reason"])))
                continue
            delta = ""
            if old is not None:
                diff = cost["value"] - old
                if diff:
                    pct = (diff / old * 100) if old else Decimal("0")
                    delta = "  （原人工价 %s，差 %s / %+.1f%%）" % (
                        old, diff.quantize(Decimal("0.0001")), pct)
            partial = ""
            if cost["partial_rows"]:
                partial = "  ⚠ %d 行子件缺价，未计入" % cost["partial_rows"]
            self.stdout.write("  %-12s %10s 元%s%s"
                              % (product.code, cost["value"], delta, partial))

        if failed:
            self.stdout.write("\n⚠ %d 条算不出来：%s" % (len(failed), "、".join(failed)))
        if not write:
            self.stdout.write("\n（未写库；要落地加 --write）")
