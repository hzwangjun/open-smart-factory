"""把「凹印」产品的油墨料统一到凹版油墨 `M-INK-02`（幂等数据修正）。

依据（team-lead 2026-10-18 裁决，落的是"柔印并入凹印"这条）：
产品走凹印，消耗的就该是**凹版油墨**；网上挂着柔印水性油墨的产品，
BOM 与工艺不一致 —— 而凹印完工按 BOM 倒扣时扣的是那张错的料。

## 三类现状，三种处置

| 现状 | 处置 |
|---|---|
| 已挂 `M-INK-02` | 不动（P-RH-004 是唯一对的） |
| 挂的是 `M-INK-01` 柔印水性油墨 | 改成 `M-INK-02`，**用量原样保留**（不是重算） |
| 一条油墨都没有 | 补一条 `M-INK-02`，用量标"推算" |

## 为什么"补"的那两条必须在 remark 里写明是推的

`P-DD-005` / `P-ZF-007` 这两条产品**整张 BOM 都是空的**（一行都没有）。
只补一条油墨，会让"未配 BOM"这个已知状态变成"已配 BOM" —— 而它其实只有油墨、
没有主料。**这种"看起来配好了"比空着更麻烦**，所以：

  * 补出来的行 remark 写「【推算】沿用 P-RH-004 用量，待甲方确认」；
  * 新建的根行 remark 写「【不完整】仅登记凹印油墨，主料未配」；
  * 命令结束时把"这类产品还有几条"报出来，别让它悄悄变完整。
"""

from common.dicts import label_of

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.models import Bom, ProcessRoute, Product

PRINT_STEP_NAME = "凹印"
GOOD_INK = ("M-INK-02", "凹版油墨")
WRONG_INK = ("M-INK-01", "柔印水性油墨")
INFERRED_QTY = Decimal("2.9")     # 沿用 P-RH-004 的用量（唯一一条"对的"数据）
INFERRED_REMARK = "【推算】沿用 P-RH-004 用量，待甲方确认"
ROOT_REMARK = "【不完整】仅登记凹印油墨，主料未配"


class Command(BaseCommand):
    help = "把凹印产品的油墨料统一为 M-INK-02（幂等）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        ok, fixed, added, warned = [], [], [], []

        with transaction.atomic():
            for route in ProcessRoute.objects.filter(
                    steps__name=PRINT_STEP_NAME).select_related("product").distinct():
                product = route.product
                rows = list(Bom.objects.filter(product=product))
                inks = [r for r in rows if (r.material_code or "").startswith("M-INK")]

                if any(r.material_code == GOOD_INK[0] for r in inks):
                    ok.append(product.code)
                    continue

                wrong = [r for r in inks if r.material_code == WRONG_INK[0]]
                if wrong:
                    for row in wrong:
                        if not dry:
                            row.material_code = GOOD_INK[0]
                            row.material_name = GOOD_INK[1]
                            row.remark = (row.remark + "；" if row.remark else "") + \
                                "柔印并入凹印，改用凹版油墨（用量未变）"
                            row.save()
                        fixed.append((product.code, str(row.quantity), row.pk))
                    continue

                # 一条油墨都没有 → 补（必要时先补根行）
                root = next((r for r in rows if r.parent_id is None), None)
                if root is None:
                    if not dry:
                        root = Bom.objects.create(
                            product=product, quantity=1,
                            unit=label_of("uom", product.unit) or "万个",
                            remark=ROOT_REMARK)
                    added.append((product.code, "补根行 + 补油墨 " + str(INFERRED_QTY)))
                    warned.append(f"{product.code}：原来整张 BOM 是空的，"
                                  f"现在只有一条油墨，主料仍未配")
                else:
                    added.append((product.code, "补油墨 " + str(INFERRED_QTY)))
                if not dry:
                    Bom.objects.create(
                        product=product, parent=root,
                        material_code=GOOD_INK[0], material_name=GOOD_INK[1],
                        quantity=INFERRED_QTY, unit="kg",
                        remark=INFERRED_REMARK)
            if dry:
                transaction.set_rollback(True)

        prefix = "[dry-run] " if dry else ""
        self.stdout.write(f"{prefix}已是凹版油墨 {len(ok)} 个：{'、'.join(ok) or '—'}")
        for code, qty, pk in fixed:
            self.stdout.write(f"  改  {code}：M-INK-01 → M-INK-02（用量 {qty} 不变，行 #{pk}）")
        for code, what in added:
            self.stdout.write(f"  补  {code}：{what}")
        for w in warned:
            self.stdout.write(f"  ⚠ {w}")
        self._reconcile()

    def _reconcile(self):
        """对账：所有含凹印工序的产品，是否都有凹版油墨。"""
        missing = []
        for route in ProcessRoute.objects.filter(
                steps__name=PRINT_STEP_NAME).select_related("product").distinct():
            codes = set(Bom.objects.filter(product=route.product)
                        .values_list("material_code", flat=True))
            if GOOD_INK[0] not in codes:
                missing.append(route.product.code)
        self.stdout.write(f"  对账：含凹印工序的产品 {ProcessRoute.objects.filter(steps__name=PRINT_STEP_NAME).values('product').distinct().count()} 个，"
                          f"缺 {GOOD_INK[0]} 的 {len(missing)} 个 {missing or ''}")
