"""⛔ 已失效的一次性命令（2026-12-16 停用）：**不要运行**，`handle()` 直接抛 CommandError。

原 `rewire_routes` 是「塑料薄膜袋 → 无纺布袋」的**早期手工重配**脚本（吹膜已下线、
制布/凹印/淋膜/制袋 一套别名映射），那时还没建 `Operation`、也还没有 0053/0054：

  · 目标只有 3 步版 BQ-003（制布→制袋→质检入库），**不挂 Operation**；
  · 不认 0052 之后新增的工序类型「分切 SPLIT」；
  · 不认 0053 之后 BQ-003 的 分切/凹印 两步、LT-001 的「冲孔」并入制袋、工序改挂 Operation；
  · 也不认 0054 之后的机组改名（制布机组 / 凹印机组N# / 淋膜机组N# / 制袋机组N#）。

现在再跑会把已修好的路线**回退/改坏**（BQ-003 会丢掉凹印、分切）。

现状（唯一事实源）：
  · 路线迁移 `mdm/migrations/0053_nonwoven_demo_routes.py`（可逆、幂等）——
    7 条 demo 路线已改到无纺布袋真实工艺并挂上 Operation；
  · 机组改名 `mdm/migrations/0054_nonwoven_workcenter_names.py`（可逆、幂等）；
  · 灌演示数据用 `manage.py seed_demo`（`ROUTE_SPECS` 已同步无纺布袋工艺与机组名）。

为什么不直接删文件：`tools/progress_table.py` 仍按文件名读取它（特征表里那一行）。
保留为墓碑 + `handle()` 报错，既不破坏该工具，也不会有人误跑。
"""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "（已失效并停用）原塑料薄膜袋→无纺布袋早期重配命令；已由 mdm/0053、0054 取代"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="（已失效，无任何效果）")

    def handle(self, *args, **opts):
        raise CommandError(
            "rewire_routes 已失效并停用：它不写 Operation、会回退 0053/0054 的结果"
            "（BQ-003 会丢掉分切、凹印）。"
            "路线迁移见 mdm/migrations/0053_nonwoven_demo_routes.py，"
            "机组改名见 mdm/migrations/0054_nonwoven_workcenter_names.py，"
            "演示数据用 manage.py seed_demo。"
        )
