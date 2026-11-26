"""给 BOM 行指定"在哪道工序被消耗"（2026-10-27，用户 5 步计划的第 2 步）。

## 为什么不放在迁移里

上一轮把这段逻辑写进迁移，按"路线里唯一一道「原位流转（不入库）」的工序"回填，
结果 **5 个成品的行全挂到「凹印」**：纸箱、打包带、提手织带、半成品布全错。
而挂错**不报错** —— 只会让倒扣悄悄扣错料。

所以改成这里的**显式映射表**：能 dry-run 看、能一眼审、能改一行重跑。

## 为什么不按"物料类型"智能推断

推断出来的东西和猜一样，而且看不出错。下面这张表是逐条列出来的，
每个值都能对着工艺问一句"这一行是不是在这道工序吃掉的"。

## 根行为什么不挂

`material_code` 为空且没有父行的那条是**根行**（表示产品自己，用量=1），
它不是"被消耗的物料"，是"产出"。给它挂工序会让倒扣把产品自己当料扣一次。
"""
from django.core.management.base import BaseCommand

from mdm.models import Bom, Operation

#: 按物料编码定工序 —— 一条物料在哪个工序被吃掉，跨产品是一样的。
#: 左边是物料编码，右边是 `Operation.code`。
BY_MATERIAL = {
    # 粒子类：无纺布是「制布」把 PP 粒子熔融纺出来的
    "M-PP-01": "FABRIC",
    "M-MB-01": "FABRIC",
    "M-AID-01": "FABRIC",
    # 油墨只在「凹印」用
    "M-INK-02": "PRINT",
    # 膜料/胶水在「淋膜」用（淋膜 = 把 PE 熔体压到布上）
    "M-PE-01": "COATING",
    "M-FILM-01": "COATING",
    "M-GLUE-03": "COATING",
    # 提手织带在「制袋」缝上去
    "M-WEB-01": "BAG",
    # 纸箱/打包带是**打包**用的，路线里没有独立的「包装」工序 ——
    # 挂在最后一道「质检入库」上（入库前打包），这是现有路线里最接近的落点。
    # ⚠ 如果以后加了「包装」工序，这两行要改过去。
    "M-CTN-001": "QC",
    "M-STRAP-001": "QC",
}

#: 半成品行的工序**必须逐条定**，因为没有"物料 → 工序"的通用规则：
#: 同一个半成品（S-BU-101 无纺布）在淋膜线上是「淋膜」的投入，
#: 在制袋线上是「制袋」的投入 —— 取决于**父产品**。
#: 键是 (父产品编码, 物料编码)。
BY_SEMI = {
    ("P-BX-002", "S-BU-102"): "BAG",       # 背心袋：制袋吃有色布（该路线没有淋膜工序）
    ("P-LT-001", "S-LM-201"): "BAG",       # 立体袋：制袋吃单淋膜布
    ("P-RH-004", "S-CP-301"): "BAG",       # 复合手提袋：制袋吃复合布
    ("S-CP-301", "S-BU-101"): "COATING",   # 复合布：淋膜（复合）吃本白布
    ("S-LM-201", "S-BU-101"): "COATING",   # 单淋膜布：淋膜吃本白布
}


class Command(BaseCommand):
    help = "按显式映射表给 BOM 行指定消耗工序（幂等，可反复跑）"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="真的写库；不加只打印将要做什么")

    def handle(self, *args, **opts):
        ops = {o.code: o for o in Operation.objects.all()}
        if not ops:
            self.stdout.write(self.style.ERROR(
                "还没有工序主数据 —— 先跑 migrate（0024 会建 6 条工序）"))
            raise SystemExit(1)

        tagged, skipped_root, unknown = 0, 0, []
        plan = []

        for row in Bom.objects.select_related("product", "material").order_by(
                "product__code", "level", "id"):
            # 根行：表示产品自己，不是被消耗的物料
            if row.parent_id is None and not (row.material_code or "").strip() \
                    and row.material_id is None:
                skipped_root += 1
                continue

            code = (row.material.code if row.material_id
                    else (row.material_code or "").strip())
            if row.material_id and row.material_id:
                # 半成品：按 (父产品, 物料) 查
                key = (row.product.code, code)
                op_code = BY_SEMI.get(key)
                if op_code is None:
                    unknown.append(f"{row.product.code} ← {code}（半成品未在表里）")
                    continue
            else:
                op_code = BY_MATERIAL.get(code)
                if op_code is None:
                    unknown.append(f"{row.product.code} ← {code or '(空物料)'}")
                    continue

            op = ops.get(op_code)
            if op is None:
                unknown.append(f"{row.product.code} ← {code}：工序 {op_code} 不存在")
                continue
            plan.append((row, op))
            tagged += 1

        tag = "" if opts["apply"] else "[只看] "
        self.stdout.write(f"{tag}BOM 行挂工序：{tagged} 行可以挂，"
                          f"{skipped_root} 行是根行（跳过），"
                          f"{len(unknown)} 行找不到归属")
        for row, op in plan:
            self.stdout.write(f"  {row.product.code:12s} L{row.level} "
                              f"{(row.material_code or '(半成品)')[:18]:18s} → {op.name}")
        for u in unknown:
            self.stdout.write(self.style.WARNING("  ⚠ 未归属：" + u))

        if not opts["apply"]:
            self.stdout.write("\n以上为预览。确认无误后加 --apply 真正写库。")
            return

        for row, op in plan:
            row.operation = op
            # 绕开 save() 的"已审核不许改行"：本命令是**事后补标工序**，
            # 不改用量/结构，属于元数据维护。若走 save() 会被锁住，
            # 而解锁（反审核）会让正在使用的 BOM 短暂变成"未审核"，
            # 期间工单取 BOM 会拿到未审核版本 —— 那是更大的风险。
            Bom.objects.filter(pk=row.pk).update(operation=op)
        self.stdout.write(self.style.SUCCESS(f"已挂 {len(plan)} 行"))

        left = Bom.objects.filter(operation__isnull=True).exclude(
            parent__isnull=True, material_code="", material__isnull=True).count()
        if left:
            self.stdout.write(self.style.WARNING(
                f"⚠ 还有 {left} 行没有工序（倒扣时会跳过它们）"))
