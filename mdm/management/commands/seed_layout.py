"""为虚构演示机台生成示意网格坐标，不修改现场机台。"""

from django.core.management.base import BaseCommand
from django.db import transaction

from common.enums import Workshop
from mdm.models import Machine, PosSource

# 每个演示车间最多两台；编码与演示采集设备一致。
PLAN = [
    (Workshop.FABRIC, "DEMO-FABRIC", 2, 2),
    (Workshop.PRINT, "DEMO-PRINT", 2, 2),
    (Workshop.COATING, "DEMO-COATING", 2, 2),
    (Workshop.BAG, "DEMO-BAG", 2, 2),
    (Workshop.FLEXO, "DEMO-FLEXO", 2, 2),
    (Workshop.BLOWN, "DEMO-BLOWN", 2, 2),
]

# 单个设备的占位尺寸与间距（mm）
CELL_W, CELL_H = 2400, 2000
GAP_X, GAP_Y = 1400, 1800
AISLE_EVERY_COLS = 5      # 每 5 列一条纵向主通道
AISLE_W = 3000
AISLE_EVERY_ROWS = 3      # 每 3 排一条横向主通道
AISLE_H = 2800

TYPE_NAME = {
    Workshop.FABRIC: "制布机",
    Workshop.PRINT: "凹印机",
    Workshop.COATING: "淋膜机",
    Workshop.BAG: "制袋机",
}


def grid_positions(n, cols):
    """把 n 台设备摆成 cols 列的网格，返回 [(x, y, w, h), ...]。

    为什么要留主通道（AISLE_*）：
    不留通道的话，图上就是一整片密不透风的方块，看不出"这是车间"。
    真实车间里通道占的面积往往和设备的面积相当，留出来更像真实布局。
    """
    out = []
    for i in range(n):
        row, col = divmod(i, cols)
        x = col * (CELL_W + GAP_X) + (col // AISLE_EVERY_COLS) * AISLE_W
        y = row * (CELL_H + GAP_Y) + (row // AISLE_EVERY_ROWS) * AISLE_H
        out.append((x, y, CELL_W, CELL_H))
    return out


class Command(BaseCommand):
    help = "按车间给设备补齐平面坐标（demo 示意值，可反复执行）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印将要做什么，不写库")

    @transaction.atomic
    def handle(self, *args, **options):
        dry = options["dry_run"]
        total_new = total_pos = 0

        for ws, prefix, target, cols in PLAN:
            existing = list(Machine.objects.filter(workshop=ws, code__startswith=prefix + "-").order_by("code"))
            created = []

            # 1) 数量补齐：已有设备保留（它们是真正有工单的那批），不够才新建
            seq = 1
            while len(existing) < target:
                code = f"{prefix}-{seq:02d}"
                seq += 1
                if Machine.objects.filter(code=code).exists():
                    continue
                m = Machine(
                    code=code,
                    name=f"[模拟] 演示机台 {len(existing) + 1:02d}",
                    workshop=ws,
                    machine_type=TYPE_NAME.get(ws, ""),
                    rated_speed=0,
                )
                if not dry:
                    m.save()
                existing.append(m)
                created.append(code)

            # 2) 布点：按编码顺序映射到网格位。已布点的**不覆盖** ——
            #    真实 CAD 坐标进来之后，重跑这个命令不能把真数据冲掉。
            #
            #    A06：布点的同时把来源标成 grid。**只标注自己摆的那几台**，
            #    已经是 cad/field 的机台连碰都不碰（上面的 has_position 已经挡住了
            #    "有坐标就不再摆"，这里再标注就成了假报告）。
            #    为什么要标：将来 CAD 导入要回答"哪些坐标是网格编的、可以覆盖"，
            #    这个信息只能由产生坐标的这一行代码写下来。
            slots = grid_positions(target, cols)
            placed = 0
            for m, (x, y, w, h) in zip(existing[:target], slots):
                if m.has_position:
                    continue
                placed += 1
                if not dry:
                    m.pos_x, m.pos_y, m.pos_w, m.pos_h = x, y, w, h
                    m.pos_src = PosSource.GRID
                    m.save(update_fields=["pos_x", "pos_y", "pos_w", "pos_h",
                                          "pos_src", "updated_at"])

            total_new += len(created)
            total_pos += placed
            self.stdout.write(
                f"{ws.value:8} 目标 {target:3} 台 | 已有 {len(existing) - len(created):3} 台"
                f" | 新建 {len(created):3} 台 | 布点 {placed:3} 台")

        # 不在计划里的车间（如吹膜/柔印的演示设备）保持原样，只是没坐标
        unplaced = Machine.objects.filter(code__startswith="DEMO-", pos_x__isnull=True).count()
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"{'[dry-run] ' if dry else ''}合计：新建 {total_new} 台，布点 {total_pos} 台"))
        if unplaced:
            self.stdout.write(
                f"仍有 {unplaced} 台设备没有坐标（不在本次布置计划内），"
                f"数字孪生页会把它们放进「未布点」清单。")
