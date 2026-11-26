"""把单号序列表（NoSequence）对齐到**实际单据里的最大单号**。

## 为什么需要这个命令（2026-10-19 真实故障）

用户新增销售订单报「数据已存在或正在被使用，请刷新后重试」（HTTP 409）。
真实异常被 `common/api.py` 统一映射成那句话，原样是：

    UNIQUE constraint failed: om_salesorder.order_no

实测：
    NoSequence:  SO / 20261019 / seq=3
    实际单号：   SO-20261019-0030（今天已经建到 30 号）
    next_no() 会返回 SO-20261019-0004 —— **这个号早就用过了**

根因：`NoSequence` 是**后加的表**（原来靠"查最大单号 +1"，有并发竞态）。
迁移时只建了空表，**没有把存量单号的最大值回填进去**。
于是序号从 1 重新数起，而库里 0001~0030 都已存在 → 每建一张单必撞唯一约束。

## 这个命令做什么

扫描每张带业务单号的表，按 (前缀, 日期) 取实际最大序号，
若大于序列表里的 `seq`，就把序列表推到那个值。**只增不减** ——
序列表领先于实际单号是正常状态（单号可能被删、事务回滚过），
退回去反而会让下次建单撞上仍存在的旧号。

## 用法

    python manage.py sync_no_sequence            # 只报告差异，不写库
    python manage.py sync_no_sequence --apply    # 真的对齐

为什么默认是 dry-run：这是**改数据**的命令。默认只读，看清楚了再 --apply，
与 `seed_dicts --verify` 是同一条纪律（"声称只读却写库"是最坏的一种）。
"""
import re

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction

from common.models import NoSequence

# (前缀, app.Model, 单号字段)
# 与代码里 next_no("XX") 的调用点一一对应 —— 加新前缀时这里也要补，
# 漏了不会报错，只会让那个前缀继续"从 1 数起"（就是本次故障的形态）。
SPECS = [
    ("SO", "om.SalesOrder", "order_no"),
    ("WO", "mes.WorkOrder", "wo_no"),
    ("IN", "wms.InboundOrder", "order_no"),
    ("OUT", "wms.OutboundOrder", "order_no"),
    ("TR", "wms.TransferOrder", "order_no"),
    ("MV", "wms.StockMovement", "movement_no"),
    ("WT", "wms.WarehouseTask", "task_no"),
    ("CK", "wms.StockCount", "count_no"),
    ("MD", "mds.MaterialDispatch", "dispatch_no"),
    # 模型名是 EquipmentAlarm 不是 Alarm（wcs 里 AlarmLevel/AlarmStatus 是枚举，
    # 真正的表叫 EquipmentAlarm）—— 写错会被 try/except 跳过，
    # 于是 AL 前缀永远不对齐，而且**不报错**，正是本命令要消灭的那类静默问题。
    ("AL", "wcs.EquipmentAlarm", "alarm_no"),
]

# 单号形状：PREFIX-YYYYMMDD-NNNN（NNNN 至少 4 位，但存量可能有更多位）
NO_RE = re.compile(r"^(?P<prefix>[A-Z]+)-(?P<day>\d{8})-(?P<seq>\d+)$")


class Command(BaseCommand):
    help = "把单号序列表对齐到实际最大单号（修 409 唯一约束冲突）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true",
            help="真的写库（默认只报告差异，不改任何数据）")

    def handle(self, *args, **options):
        apply = options["apply"]
        diffs = []      # (prefix, day, db_seq, real_max, table, field)
        scanned = 0

        for prefix, label, field in SPECS:
            try:
                model = apps.get_model(label)
            except LookupError:
                self.stdout.write(self.style.WARNING(
                    f"  跳过 {prefix}: 找不到模型 {label}"))
                continue
            if model is None or not hasattr(model, field):
                self.stdout.write(self.style.WARNING(
                    f"  跳过 {prefix}: {label} 没有字段 {field}"))
                continue

            # 只取该前缀的单号：不加这个过滤会扫全表（几万行也还好，
            # 但 values_list 全量拉回内存没必要）
            rows = (model.objects
                    .filter(**{f"{field}__startswith": prefix + "-"})
                    .values_list(field, flat=True))
            max_by_day = {}
            for no in rows:
                if not no:
                    continue
                scanned += 1
                m = NO_RE.match(str(no))
                if not m or m.group("prefix") != prefix:
                    # 形状不符的单号不参与对齐：宁可少对齐一个，
                    # 也不要按猜出来的数字把序号推错（推错会生成更离谱的号）
                    continue
                day = m.group("day")
                seq = int(m.group("seq"))
                if seq > max_by_day.get(day, 0):
                    max_by_day[day] = seq

            for day, real_max in sorted(max_by_day.items()):
                obj = NoSequence.objects.filter(prefix=prefix, day=day).first()
                db_seq = obj.seq if obj else 0
                if db_seq < real_max:
                    diffs.append((prefix, day, db_seq, real_max, label, field))

        if not diffs:
            self.stdout.write(self.style.SUCCESS(
                f"序号表已全部对齐（扫了 {scanned} 条单号，无差异）"))
            return

        self.stdout.write(self.style.WARNING(
            f"发现 {len(diffs)} 处序号表落后于实际单号："))
        for prefix, day, db_seq, real_max, label, field in diffs:
            self.stdout.write(
                f"  {prefix} {day}: 序列表 seq={db_seq}  "
                f"实际最大={real_max}  → 差 {real_max - db_seq}"
                f"  （{label}.{field}）")

        if not apply:
            self.stdout.write(self.style.WARNING(
                "以上为**只读报告**，未改动任何数据。"
                "确认无误后加 --apply 执行对齐。"))
            return

        with transaction.atomic():
            for prefix, day, db_seq, real_max, _label, _field in diffs:
                obj, created = NoSequence.objects.get_or_create(
                    prefix=prefix, day=day, defaults={"seq": real_max})
                if not created:
                    # 只增不减：序列表领先是正常状态（单号可能被删/回滚过）
                    obj.seq = real_max
                    obj.save(update_fields=["seq"])
                self.stdout.write(self.style.SUCCESS(
                    f"  ✓ {prefix} {day}: seq {db_seq} → {real_max}"))
        self.stdout.write(self.style.SUCCESS(
            f"已对齐 {len(diffs)} 处（扫了 {scanned} 条单号）"))
