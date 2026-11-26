"""按 BOM 需求给原料仓补演示库存（2026-10-27）。

## 为什么需要它

投料单做出来之后，演示时点「领料」**全部短缺** —— 实测原料仓只有 12 行库存，
而 BOM 要的布、纸箱、打包带根本没有库存行。功能是对的，是数据不够：
一张投料单要 35,668 的量，仓里只有 85 kg 油墨。

## 备多少：按**在制派工单的真实需求**算，不拍脑袋

对每个产品：
    ratio = Σ(未完工派工单的 plan_qty) / BOM 根行数量      ← 单位先折算
    每个 BOM 叶子料的需求 = 净用量 × ratio × 1.2（安全系数）

- 「未完工派工单」= 状态不是 done 的那些，它们的料还没被领走，必须备得够。
- 该产品**一张派工单都没有**时，回落到「3 个根行批量」
  （根行就是"每 1 万个/每 1 吨"那个基准，3 批够演示用）。
- 1.2 的安全系数：留 20% 余量，避免演示时刚好卡在"差一点点"。

## 幂等：只补差额，不清零

`have >= need` 就跳过；不足才补，补的差额走 `wms_service.inbound`
（写库存 + 落一条流水，ref_type='seed'）。

为什么**不**用"设成目标量"：那样会把真实领料后的库存又刷回去 ——
演示时先领了料、再跑一次补数据，库存凭空变多，而且没人会怀疑补数据这一步。

## 用法

    python manage.py seed_material_stock            # 只看
    python manage.py seed_material_stock --apply    # 真写
"""
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from mdm.models import Bom
from wms.models import Inventory, Location, Warehouse

#: 没有在制派工单时，按"几个根行批量"备货
FALLBACK_BATCHES = Decimal("3")
#: 安全系数：留 20% 余量
SAFETY = Decimal("1.2")


class Command(BaseCommand):
    help = "按 BOM 需求给原料仓补演示库存（幂等，只补差额）"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="真的写库；不加只打印计划")

    def handle(self, *args, **opts):
        from mds.services import _uom_factor

        raw = (Warehouse.objects.filter(wtype="raw").order_by("code").first())
        if raw is None:
            raise CommandError("没有原料仓（wtype='raw'），无法备料")
        loc = Location.objects.filter(warehouse=raw).order_by("code").first()
        if loc is None:
            raise CommandError(f"原料仓 {raw.code} 没有库位，无法备料")

        # ---- 需求主口径：**已生成的投料单**（2026-10-27 第二次修订）----
        #
        # 第一版按"在制派工单计划量 ÷ 根行数量"算批次，实测炸了：
        # 演示库的 `plan_qty` 单位口径不一致（有的按「个」、有的按「万个」），
        # 直接相乘得到 13,984,571 kg 的单淋膜布、376 万米打包带 —— 1900 万的量。
        #
        # 现在改成以**投料单**为准：它是 `build_issue_lines` 已经折算过单位、
        # 按工序算出来的应投量，也是演示时真正要点「领料」的那张单。
        # 满足它就够了，不去猜"在制还需要多少"。
        from mds.models import IssueStatus, MaterialIssue
        from mds.services import _uom_factor

        need, unit_of, why = {}, {}, {}
        open_lines = (MaterialIssue.objects
                      .exclude(status__in=[IssueStatus.ISSUED, IssueStatus.CLOSED])
                      .prefetch_related("lines"))
        for issue in open_lines:
            for line in issue.lines.all():
                gap = line.pending_qty
                if gap <= 0:
                    continue
                code = line.material_code
                need[code] = need.get(code, Decimal("0")) + gap * SAFETY
                unit_of.setdefault(code, line.unit or "")
                why.setdefault(code, f"投料单 {issue.issue_no}（待领 {gap}）")

        # ---- 兜底：BOM 用到但投料单没覆盖的料，按 3 个根行批量 ----
        roots = {}
        for b in Bom.objects.filter(parent__isnull=True).select_related("product"):
            roots.setdefault(b.product_id, b)
        products = (Bom.objects.exclude(parent__isnull=True)
                    .values_list("product_id", flat=True).distinct())
        for pid in products:
            root = roots.get(pid)
            if root is None or not root.quantity:
                continue
            product = root.product
            fact, base = _uom_factor(product.unit)
            rfact, rbase = _uom_factor(root.unit or product.unit)
            if base != rbase:
                continue                      # 单位不可折算：跳过
            ratio = (FALLBACK_BATCHES * Decimal(fact) / Decimal(rfact)
                     / Decimal(str(root.quantity)))
            for b in (Bom.objects.filter(product_id=pid)
                      .exclude(parent__isnull=True).select_related("material")):
                code = b.material.code if b.material_id else (b.material_code or "").strip()
                if not code or code in need:
                    continue                  # 已被投料单覆盖，不重复加
                qty = (Decimal(str(b.net_quantity())) * ratio * SAFETY
                       ).quantize(Decimal("0.001"))
                if qty <= 0:
                    continue
                need[code] = qty
                unit_of.setdefault(code, b.unit or "")
                why.setdefault(code, f"{product.code}: 无投料单 → 按 {FALLBACK_BATCHES} 批")

        if not need:
            self.stdout.write(self.style.WARNING("没有需要备的料（无投料单且 BOM 为空）"))
            return

        # 现有库存（同一料可能散在多个库位，按料汇总）
        have = {}
        for inv in Inventory.objects.filter(material_code__in=list(need)):
            have[inv.material_code] = have.get(inv.material_code, Decimal("0")) + Decimal(
                str(inv.quantity or 0))

        tag = "" if opts["apply"] else "[只看] "
        self.stdout.write(f"{tag}原料仓 {raw.code} / 库位 {loc.code}")
        self.stdout.write(f"{tag}待备物料 {len(need)} 种")

        rows, total = [], Decimal("0")
        # 容差 0.01：库存字段是 3 位小数，来回折算会产生 0.002 这种"差额"。
        # 不为它写一次库 —— 否则每次复跑都显示"已补 1 种"，日志就没人信了。
        tol = Decimal("0.01")
        for code in sorted(need):
            gap = need[code] - have.get(code, Decimal("0"))
            if gap <= tol:
                rows.append((code, need[code], have.get(code, Decimal("0")), Decimal("0")))
                continue
            rows.append((code, need[code], have.get(code, Decimal("0")), gap))
            total += gap

        for code, n, h, gap in rows:
            mark = "补" if gap > 0 else "足"
            self.stdout.write(f"  [{mark}] {code:14s} 目标 {n:>12} 现有 {h:>10} 补 {gap:>12}")
            if gap > 0 and not opts["apply"]:
                # `why` 是"物料 → 一句话"，不是列表 —— 写成 `[0]` 只会打出第一个字
                self.stdout.write(f"       依据：{why.get(code, '')}")

        if not opts["apply"]:
            self.stdout.write(f"\n合计需补 {total}。确认无误后加 --apply 真正写库。")
            return

        from wms.services import wms_service

        done = 0
        for code, n, h, gap in rows:
            if gap <= 0:
                continue
            wms_service.inbound(
                material_code=code,
                location=loc,
                quantity=gap,
                unit=unit_of.get(code, ""),
                ref_type="seed",
                ref_no="seed_material_stock",
                operator="seed_material_stock",
                remark="演示数据：按 BOM 需求补原料库存",
            )
            done += 1
        self.stdout.write(self.style.SUCCESS(
            f"已补 {done} 种物料，合计 {total}"))
