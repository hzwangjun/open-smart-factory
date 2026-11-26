"""按**行业区间**给物料档案填标准单价（幂等，可反复执行）。

用户要求 BOM 明细加「材料单价 / 材料成本」两列，而库里 51 条物料档案
**一条价格都没有**（`Product.unit_price` 是新增字段，全为 null）。
没有价，那两列只能显示空白或 0 —— 0 是谎话（"这颗料不要钱"），
空白又看不出"是没数据还是没维护"。所以必须先把演示价填上。

## 单价挂哪儿、为什么不挂 BOM 行

挂在**物料档案**（`Product.unit_price`）：一个料一个价。
同一颗粒子会出现在多棵树、多张 BOM 单里，行上各存一份就是"同一个料 N 个价"，
改价漏改一处 → 成本合计静默错，而两个数都"看起来正常"。

## 这些数字是怎么来的（重要，别当成甲方实价）

**全部是行业区间中值，不是甲方采购价。** 每条都在下面的表里写了区间与依据。
判据同 `Bom.is_illustrative`：没有证据证明是实测，就不能默认成实测。

半成品的价是**标准成本**（它自己的 BOM 卷积 + 加工费），不是采购价：

    无纺布标准成本 = 粒子单价 × 耗用系数(1.02) + 色母粒占比 × 单价 + 纺粘加工费(≈3.0 元/kg)
    淋膜布        = 布占比 × 布价 + PE 占比 × PE 价 + 淋膜加工费(≈1.2 元/kg)
    复合布        = 布占比 × 布价 + PE 占比 × PE 价 + 胶占比 × 胶价 + 复合加工费(≈1.5 元/kg)

加工费取的是"能耗 + 直接人工 + 设备折旧"的行业经验值，**不含管理与销售费用**。

## 用法

    python manage.py set_material_prices            # 只填空值（不动已有价）
    python manage.py set_material_prices --force    # 全部按本表重写
    python manage.py set_material_prices --dry-run  # 只打印将要做的改动

跑完会打印两段：改了什么、以及"BOM 里出现但档案没有价"的清单 ——
后者不许静默：漏一个料的价，合计就少一块钱，而且界面上看不出来。
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.models import Bom, Product


# 编码 → (标准单价, 行业区间, 依据)
# ⚠ 区间是 2026 年华东市场行情口径，只用于演示。接甲方采购价时应当
#   **整表替换**，不要"在演示价上微调" —— 那样两边都不可信。
PRICES = {
    # ---------- 原料（采购件）----------
    "M-PP-01": ("8.6000", "8.0–9.5 元/kg", "PP 纺粘级粒子，华东现货"),
    "M-PE-01": ("10.4000", "9.5–11.5 元/kg", "LDPE 淋膜料（挤出淋膜级）"),
    "M-MB-01": ("22.0000", "18–26 元/kg", "色母粒（藏青）"),
    "M-AID-01": ("25.0000", "20–30 元/kg", "抗静电/爽滑母粒"),
    "M-INK-02": ("26.0000", "22–32 元/kg", "凹版油墨（表印/里印综合）"),
    "M-GLUE-03": ("18.5000", "16–22 元/kg", "复合胶水（聚氨酯）"),
    "M-FILM-01": ("11.6000", "10.5–12.5 元/kg", "PE 薄膜（采购件）"),
    # 按米计价的两种料：先用市面 kg 价折每米克重，再换成米价
    "M-STRAP-001": ("0.1800", "0.17–0.20 元/米", "PP 打包带 25mm（≈13 元/kg × 14 g/米）"),
    "M-WEB-01": ("0.4200", "0.35–0.50 元/米", "PP 织带 25mm（提手料）"),
    "M-CTN-001": ("3.4000", "3.0–4.0 元/个", "五层瓦楞纸箱（中号）"),
    # ---------- 半成品（标准成本，见文件头的三个公式）----------
    "S-BU-101": ("11.8000", "11.0–12.5 元/kg", "无纺布-本白 100g：粒子 8.6×1.02 + 加工 3.0"),
    "S-BU-102": ("12.4000", "11.5–13.0 元/kg", "无纺布-有色 60g：粒子 + 色母粒 3% + 加工"),
    "S-LM-201": ("12.8000", "12.0–13.5 元/kg", "单淋膜 100g+PE20g：布 0.833 + PE 0.167 + 淋膜加工"),
    "S-CP-301": ("13.3000", "12.5–14.0 元/kg", "复合 100g+PE15g+胶3g：布+PE+胶 + 复合加工"),
}


class Command(BaseCommand):
    help = "按行业区间给物料档案填标准单价（幂等；默认只填空值）"

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true",
                            help="覆盖已有单价（默认只填 null 的）")
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印将要做的改动，不写库")

    def handle(self, *args, **opts):
        force = opts["force"]
        dry = opts["dry_run"]

        changed, skipped, missing = [], [], []

        with transaction.atomic():
            for code, (price, band, basis) in PRICES.items():
                rows = list(Product.objects.filter(code=code))
                if not rows:
                    missing.append((code, "档案不存在"))
                    continue
                for p in rows:
                    if p.unit_price is not None and not force:
                        skipped.append((code, p.unit_price, price))
                        continue
                    changed.append((code, p.unit_price, price, band, basis))
                    if not dry:
                        # 用 update 而不是 save：Product.save() 有派生逻辑
                        # （分类校验等），而这里只改一个价格字段 ——
                        # 走 save 会把无关字段也写一遍，且可能触发不该触发的校验。
                        Product.objects.filter(pk=p.pk).update(
                            unit_price=Decimal(price))

        self.stdout.write("")
        if changed:
            self.stdout.write("将/已写入 %d 条单价：" % len(changed))
            for code, old, new, band, basis in changed:
                self.stdout.write("  %-14s %10s → %-10s  区间 %-18s  %s"
                                  % (code, "未维护" if old is None else old,
                                     new, band, basis))
        else:
            self.stdout.write("没有需要写入的单价（全部已维护）。"
                              "要重写请加 --force")

        if skipped:
            self.stdout.write("\n跳过 %d 条（已有价，未加 --force）：" % len(skipped))
            for code, old, new in skipped:
                self.stdout.write("  %-14s 现价 %s（本表 %s）" % (code, old, new))

        # ---- 反向核对：BOM 里有、但档案没价的 ----
        # 这一段是**必须报**的：漏一个料，合计就少一块钱，
        # 而界面上只表现为"材料成本比预期低"，看不出来是缺价。
        used = set()
        for b in Bom.objects.all():
            code = b.material.code if b.material_id else (b.material_code or "")
            if code:
                used.add(code)
        unpriced = sorted(
            Product.objects.filter(code__in=used, unit_price__isnull=True)
            .values_list("code", flat=True))
        if missing:
            self.stdout.write("\n本表里有、库里查不到档案的编码：")
            for code, why in missing:
                self.stdout.write("  %-14s %s" % (code, why))
        self.stdout.write("\nBOM 里在用、但**仍无单价**的料：%d 个%s"
                          % (len(unpriced),
                             "" if not unpriced else "  → " + "、".join(unpriced)))
        if dry:
            self.stdout.write("\n（--dry-run：以上均未写库）")
