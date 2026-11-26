"""造两个「锁定库位」样本（幂等），让前端"锁定"那一档斜纹真的能被看见。

## 为什么要造这两行，而"为了消项造数据"为什么不该造

大屏色板里有一档是"锁定库位"的斜纹叠加，它**从来没在屏幕上出现过** ——
全库 `status='locked'` 实测 0 条（2026-10-21）。于是这一档的观感没法验证，
QA 那 8 类未覆盖里只有这一项是能清零的。

区别要分清：
  ❌ 往 dev 库里**手插一行** → 污染环境，之后所有人看到的 `locked` 都不是
     真实业务状态，而且没人说得清这行是怎么来的；
  ✅ 加一条**声明式 seed 命令** → 输入写在代码里、人人可见、可重跑、可回滚。

而且它有一个产品理由：锁定库位是这个系统的**真实业务状态**（盘点中 / 待检 /
故障隔离）。库里 0 条，等于这个功能只是写在那儿、没人见过。造这两行不是让
测试好看，是让这个视觉分支真的能被看见。

## 为什么是两个，且一个有一个没有

"锁定"与"占用"是**正交的两个维度**（`Location.status` 是人为标记，库存才是
占用事实）。两种组合在屏幕上是两套颜色：

| # | 库位 | 库存 | 期望 | 斜纹压在哪种底色上 |
|---|---|---|---|---|
| 1 | `locked` | 200 kg | 占用 + 锁定 | 占用档底色 |
| 2 | `locked` | 0      | 空闲 + 锁定 | 空闲档底色 |

**两个都必须有**，否则只验了一半 —— 而"锁定 + 空闲"恰恰是最容易被错误实现成
"锁定就算占用"的那一半。

## 为什么先入库再改 status

`wms_service.inbound()` 里有一句 `location.status = "used"`（现有行为，不改）。
所以顺序必须是"先入库、后置 locked"，反过来会被入库那一步覆盖回 used，
而**它不会报错**，只表现为"跑完 seed 之后 locked 还是 0"。

## 幂等

按 `code` 判存在。重复执行不新增行、不重复入库、不报错。
入库那一步还要单独判一次"这个批次在这个库位有没有库存行" —— 只看库位存在
是不够的：库位建成功了但入库那一步失败（比如中途 Ctrl-C），第二次跑不该
既补行又补货。
"""

from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from wms.models import Inventory, Location, Warehouse
from wms.services import wms_service, workshop_of_location

WAREHOUSE_CODE = "WH-ASRS-01"

# 物料取库里**真实存在**的一条（M-PE-02 在立库 A-01-01-02-01 上本来就有
# 两个批次）。不新编物料编码：编一个不存在的物料，等于让这两行在物料梳理
# 与库存对账里都变成孤儿。
MATERIAL = {"code": "M-PE-02", "name": "PE 粒子（吹膜级）", "unit": "kg"}
BATCH_NO = "SEED-LOCK"

# remark 里带上命令名，和 `seed_assign_tasks` 的
# "派工验收样本（seed_assign_tasks）"同一套做法：
# 半年后有人问"这两个锁定库位哪来的"，看 remark 就知道是造的还是业务产生的。
REMARK = "锁定库位样本（seed_locked_locations）"

# 坐标取 (4,1,1,1) 与 (4,1,2,1)：在 A 库范围（rows≤4 / cols≤13 / levels≤17 /
# depths≤2）内合法，且与已建的 5 个库位 (1,1,1,1)(1,1,2,1)(1,2,1,1)(2,1,1,1)
# (2,1,1,2) 都不撞 —— 撞了会被唯一约束拒，而那条报错是一句 SQL 译文。
SAMPLES = [
    # (排, 列, 层, 深, 巷道, 入库数量)
    (4, 1, 1, 1, "A", Decimal("200")),
    (4, 1, 2, 1, "A", Decimal("0")),
]


class Command(BaseCommand):
    help = "造两个锁定库位样本（一个有货、一个零库存），幂等"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        wh = Warehouse.objects.filter(code=WAREHOUSE_CODE).first()
        if wh is None:
            # 不在这里顺手建仓：仓的类型/车间归属是主数据，seed 命令替它决定
            # 会让"这座仓该不该生成搬运任务"凭空变一套逻辑。
            raise CommandError(
                f"仓库 {WAREHOUSE_CODE} 不存在，请先跑 `manage.py seed_asrs`")

        created_loc = created_stock = 0
        lines = []
        with transaction.atomic():
            for row, col, layer, depth, aisle, qty in SAMPLES:
                code = f"{aisle}-{row:02d}-{col:02d}-{layer:02d}-{depth:02d}"
                loc, was_new = Location.objects.get_or_create(
                    warehouse=wh, code=code,
                    defaults={"row": row, "col": col, "layer": layer,
                              "depth": depth, "zone": aisle,
                              "remark": REMARK})
                if was_new:
                    created_loc += 1

                if qty > 0 and not Inventory.objects.filter(
                        material_code=MATERIAL["code"], batch_no=BATCH_NO,
                        location=loc).exists():
                    # 走服务层，不直接写 Inventory：库存只有一个写入点
                    # （`InventorySingleWritePointTests` 在扫这件事）。
                    wms_service.inbound(
                        MATERIAL["code"], loc, qty, batch_no=BATCH_NO,
                        material_name=MATERIAL["name"], unit=MATERIAL["unit"],
                        workshop=workshop_of_location(loc),
                        ref_type="seed", ref_no="SEED-LOCK",
                        operator="seed", remark=REMARK)
                    created_stock += 1

                # ⚠ 必须在入库**之后**置 locked：inbound 会把 status 改成 used
                # （现有行为），反过来做会被静默覆盖回 used，只表现为"locked 还是 0"。
                if loc.status != "locked":
                    loc.status = "locked"
                    loc.save(update_fields=["status"])

                stock = sum((i.quantity for i in Inventory.objects.filter(
                    location=loc)), Decimal("0"))
                lines.append((code, loc.status, stock))

            if dry:
                transaction.set_rollback(True)

        prefix = "[dry-run] " if dry else ""
        for code, status, stock in lines:
            self.stdout.write(f"  {prefix}{wh.code}/{code}  status={status}  "
                              f"库存合计={stock}")
        self.stdout.write(
            f"{prefix}新增库位 {created_loc} 个、新增入库 {created_stock} 笔；"
            f"锁定库位合计 {Location.objects.filter(status='locked').count()} 个")
