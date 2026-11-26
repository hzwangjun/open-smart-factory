"""建立库仓 `WH-ASRS-01` + 几个样例货位（幂等）。

**只建样例货位，不批量生成**：整库货位要按"排数 × 列数 × 层数 × 深数"算，
而甲方还没给立库规格（几排几列几层）。这一轮建 5 个，用来验证
① 四列能存；② 同坐标不能重复；③ 占用率算得对。

批量生成留到拿到规格之后，届时按几何算，**不要手写 96 条 code** ——
手写的 code 和四列会分叉（改了 code 忘了改列），而分叉不报错。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from wms.models import Location, Warehouse

WAREHOUSE = {"code": "WH-ASRS-01", "name": "立库", "wtype": "asrs"}
# (排, 列, 层, 深, 巷道)
#
# 排是**整数**（字段类型定的 PositiveIntegerField）：巷道字母不进排，
# 落在 `Location.zone`（它本来就是"仓库内巷道/分区"）。
# 硬把 "A" 塞进排，等于把"巷道"和"第几排"两个维度压成一个值 ——
# 等到一个巷道里有多排（四向车常见）就没法表达了。
SLOTS = [
    (1, 1, 1, 1, "A"), (1, 1, 2, 1, "A"), (1, 2, 1, 1, "A"),
    (2, 1, 1, 1, "B"), (2, 1, 1, 2, "B"),
]


class Command(BaseCommand):
    help = "建立库仓 WH-ASRS-01 与 5 个样例货位（幂等）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        created_wh = created_loc = 0
        with transaction.atomic():
            wh, was_created = Warehouse.objects.get_or_create(
                code=WAREHOUSE["code"],
                defaults={"name": WAREHOUSE["name"], "wtype": WAREHOUSE["wtype"]})
            if was_created:
                created_wh = 1
            elif wh.wtype != "asrs":
                # 已存在但类型不对：**不改**，报出来让人确认 ——
                # 改类型会让"这座仓里的货该不该生成搬运任务"瞬间变一套逻辑。
                self.stdout.write(f"  ⚠ {wh.code} 已存在但类型是 {wh.wtype}，未改动")
            for row, col, layer, depth, aisle in SLOTS:
                # code 是人读的标签；**四列才是定位**。两者由这条命令一次写死，
                # 之后改 code 不影响定位、改四列要连着看 code 是否还讲得通。
                code = f"{aisle}-{row:02d}-{col:02d}-{layer:02d}-{depth:02d}"
                obj, was_new = Location.objects.get_or_create(
                    warehouse=wh, row=row, col=col, layer=layer, depth=depth,
                    defaults={"code": code, "zone": aisle})
                if was_new:
                    created_loc += 1
                    self.stdout.write(
                        f"  建货位 {wh.code}/{code}"
                        f"（巷道{aisle} 排{row} 列{col} 层{layer} 深{depth}）")
            if dry:
                transaction.set_rollback(True)

        prefix = "[dry-run] " if dry else ""
        self.stdout.write(
            f"{prefix}立库仓：{WAREHOUSE['code']}"
            f"{'（新建）' if created_wh else '（已存在）'}；新增货位 {created_loc} 个")

        from wms.services import asrs_occupancy

        stat = asrs_occupancy()
        self.stdout.write(f"  占用率：{stat['total']}")
        for row_stat in stat["by_row"]:
            self.stdout.write(f"    排 {row_stat['row']}："
                              f"{row_stat['occupied']}/{row_stat['locations']} → "
                              f"{row_stat['rate']}%")
