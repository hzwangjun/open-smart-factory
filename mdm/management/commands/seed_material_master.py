"""物料主数据（W1.7 + W1.8）：12 条缺失物料档案 + `S-PE-401` 并入 `M-FILM-01`。

**幂等 seed 命令**（不是迁移）：业务会变，命令要能反复跑。

## 做了什么

① 给 12 个"BOM/库存里引用了、但 `Product` 里不存在"的编码建档案
   （`ProductType.RAW` / `PACKAGING`）。名称取自 `Bom.material_name`，
   单位取自 `Bom.unit`（`M-FILM-01` 没有 BOM 行，按库存单位 kg）。

② 按裁决 A 合并：`S-PE-401`（自制半成品「PE 薄膜」）→ `M-FILM-01`
   （采购件）。删之前先把引用清单打出来，删的顺序是**从叶子往树根**：
     · `S-CP-301` 的 BOM 行（原来 `material=S-PE-401`）改成叶子
       `material_code='M-FILM-01'`（**不是**挂 FK，见下"为什么不挂 FK"）
     · `S-PE-401` 自己的 BOM 行（根行 + 「PE 粒子→PE 膜」那条）删掉
     · `S-PE-401` 的路线（含工序）删掉
     · 最后删 `S-PE-401` 这条 Product

## 为什么不把 `S-CP-301` 那一行改挂 `M-FILM-01` 外键

`M-FILM-01` 是 `raw`（物料档案），身份是 `material_code` 字符串；`Bom.material`
指向它就是"一份料两个身份"（契约 §9 R1）。`Bom.save()` 已经会 raise 拦住它。
所以那一行变成**叶子**：`material=NULL, material_code='M-FILM-01'` ——
和库存里 `Inventory.material_code='M-FILM-01'` 是同一个身份，账才能对上。

## 幂等怎么保证

* 12 条档案 `get_or_create(code=...)`，字段按 spec 覆盖写（同名多次写 = 同一结果）；
* 合并段先查 `S-PE-401` 是否还在：不在就整段跳过（第二次跑走这条）；
* 删除都带"引用检查"，被别处引用时**不删、报告**，不静默留一半数据。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.models import (Bom, ProcessRoute, Product, ProductType, Uom)
from mes.models import DispatchList
from wms.models import Inventory, StockMovement

# 编码 → (类型, 名称, 单位)。名称/单位与已存在的 BOM 行、库存单位对齐。
MATERIALS = [
    # —— 原料 ——
    ("M-AID-01", ProductType.RAW, "抗静电/爽滑母粒", Uom.KG),
    ("M-FILM-01", ProductType.RAW, "PE 薄膜（采购件）", Uom.KG),
    ("M-GLUE-03", ProductType.RAW, "复合胶水", Uom.KG),
    ("M-INK-01", ProductType.RAW, "柔印水性油墨", Uom.KG),
    ("M-INK-02", ProductType.RAW, "凹版油墨", Uom.KG),
    ("M-MB-01", ProductType.RAW, "色母粒（藏青）", Uom.KG),
    ("M-PE-01", ProductType.RAW, "LDPE 淋膜料（挤出淋膜级）", Uom.KG),
    ("M-PE-02", ProductType.RAW, "PE 粒子（吹膜级）", Uom.KG),
    ("M-PP-01", ProductType.RAW, "PP 粒子（纺粘级）", Uom.KG),
    # —— 包材 ——
    ("M-CTN-001", ProductType.PACKAGING, "纸箱", Uom.PIECE),
    ("M-STRAP-001", ProductType.PACKAGING, "PP 打包带", Uom.METER),
    ("M-WEB-01", ProductType.PACKAGING, "提手用 PP 织带（25mm）", Uom.METER),
]

MERGED_CODE = "S-PE-401"        # 自制半成品「PE 薄膜」，并入 ↓
TARGET_CODE = "M-FILM-01"       # 采购件


class Command(BaseCommand):
    help = "物料主数据（幂等）：12 条物料档案 + S-PE-401 并入 M-FILM-01"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印引用清单与将发生的改动，不写库")

    def handle(self, *args, **opts):
        self.dry = opts["dry_run"]
        self.changes = []
        self.warnings = []
        with transaction.atomic():
            self._materials()
            self._merge_pe_film()
            if self.dry:
                transaction.set_rollback(True)
        prefix = "[dry-run] " if self.dry else ""
        self.stdout.write(f"{prefix}物料主数据：{len(self.changes)} 处改动")
        for c in self.changes:
            self.stdout.write(f"  {c}")
        for w in self.warnings:
            self.stdout.write(f"  ⚠ {w}")
        self._reconcile()

    # ---------- ① 12 条物料档案 ----------
    def _materials(self):
        for code, ptype, name, unit in MATERIALS:
            obj, created = Product.objects.get_or_create(
                code=code, defaults={"name": name, "product_type": ptype,
                                     "unit": unit})
            if created:
                self.changes.append(f"新建档案 {code} {name}（{ptype}）")
                continue
            # 已存在：只在**值不同**时改，且不改类型（类型是政策，不是描述）
            dirty = []
            if obj.name != name:
                dirty.append(f"名称 {obj.name} → {name}")
                obj.name = name
            if obj.unit != unit:
                dirty.append(f"单位 {obj.unit} → {unit}")
                obj.unit = unit
            if dirty:
                self.changes.append(f"更新档案 {code}：" + "；".join(dirty))
                if not self.dry:
                    obj.save(update_fields=["name", "unit"])
            if obj.product_type != ptype:
                self.warnings.append(
                    f"{code} 已存在但类型是 {obj.product_type}（期望 {ptype}）"
                    f" —— **未改动**，请人工确认")

    # ---------- ② S-PE-401 并入 M-FILM-01 ----------
    def _merge_pe_film(self):
        src = Product.objects.filter(code=MERGED_CODE).first()
        if src is None:
            self.stdout.write(f"  （{MERGED_CODE} 已不存在，合并段跳过）")
            return
        target = Product.objects.filter(code=TARGET_CODE).first()
        if target is None:
            self.warnings.append(f"{TARGET_CODE} 档案不存在，合并中止（不删任何东西）")
            return

        # 引用清单先打出来 —— 删之前必须能回答"它还连着谁"
        as_material = list(Bom.objects.filter(material=src))
        own_rows = list(Bom.objects.filter(product=src))
        routes = list(ProcessRoute.objects.filter(product=src))
        inv = Inventory.objects.filter(material_code=MERGED_CODE).count()
        moves = StockMovement.objects.filter(material_code=MERGED_CODE).count()
        self.stdout.write(
            f"  {MERGED_CODE} 引用清单：被引用 {len(as_material)} 行 / "
            f"自身 BOM {len(own_rows)} 行 / 路线 {len(routes)} 条 / "
            f"库存 {inv} 条 / 流水 {moves} 条")

        # ① 被引用行改回"叶子"，身份用字符串（与库存同一个身份）
        for row in as_material:
            if self.dry:
                self.changes.append(
                    f"BOM#{row.pk}（{row.product.code}）：material→NULL，"
                    f"material_code='{TARGET_CODE}'")
                continue
            row.material = None
            row.material_code = TARGET_CODE
            row.material_name = target.name
            row.save()
            self.changes.append(
                f"BOM#{row.pk}（{row.product.code}）改为叶子 {TARGET_CODE}")

        # ② 自身 BOM 行：先删子行再删根行（parent 是 PROTECT/CASCADE 都不赌）
        for row in sorted(own_rows, key=lambda r: -(r.level or 0)):
            # pk 要在 delete **之前**取：Django 删完会把 instance.pk 置 None，
            # 于是日志里出现"删除 BOM 行 #None" —— 一条看不出删了哪行的日志，
            # 和没有日志一样。
            pk = row.pk
            if not self.dry:
                row.delete()
            self.changes.append(f"删除 {MERGED_CODE} 的 BOM 行 #{pk}")

        # ③ 路线：工序被派工单引用时不能删，必须报告
        step_ids = [s.pk for r in routes for s in r.steps.all()]
        refs = set(DispatchList.objects.filter(step_id__in=step_ids)
                   .values_list("step_id", flat=True))
        if refs:
            self.warnings.append(
                f"{MERGED_CODE} 的工序被 {len(refs)} 张生产派工单引用，"
                f"路线与产品**均未删除**，请人工迁移派工单后再跑一次")
            return
        for route in routes:
            if self.dry:
                self.changes.append(f"删除路线 {route.code}（含工序）")
                continue
            route.steps.all().delete()
            route.delete()
            self.changes.append(f"删除路线 {route.code}（含工序）")

        if inv or moves:
            self.warnings.append(
                f"{MERGED_CODE} 还有库存 {inv} 条 / 流水 {moves} 条，"
                f"**产品未删**：先把它们转到 {TARGET_CODE} 再跑")
            return
        if not self.dry:
            src.delete()
        self.changes.append(f"删除半成品 {MERGED_CODE}（已并入 {TARGET_CODE}）")

    # ---------- 对账 ----------
    def _reconcile(self):
        if self.dry:
            self.stdout.write("  （dry-run：以下对账是**改动前**的现状）")
        missing = [c for c, *_ in MATERIALS
                   if not Product.objects.filter(code=c).exists()]
        self.stdout.write(f"  对账：物料档案 12 条，缺失 {len(missing)} 条"
                          + (f" {missing}" if missing else ""))
        self.stdout.write(
            f"  对账：S-PE-401 存在={Product.objects.filter(code=MERGED_CODE).exists()}"
            f"，仍指向它的 BOM 行="
            f"{Bom.objects.filter(material__code=MERGED_CODE).count()}")
        # B2 的反向核：叶子编码里有几个**有档案**（这是好事，不是错）
        from collections import Counter

        codes = {c for c, *_ in MATERIALS}
        leaves = Counter(Bom.objects.filter(material__isnull=True)
                         .exclude(material_code="")
                         .values_list("material_code", flat=True))
        hit = {k: v for k, v in leaves.items() if k in codes}
        self.stdout.write(f"  对账：叶子行里有档案的编码 {len(hit)} 个 {hit}")
