"""登记工作日历的**例外日**（停产 / 加班 / 半天 / 调休上班）。

## 为什么要有这个命令

`mdm.WorkCalendar` 只存"与默认不同的日子"，默认规则在 `settings.WORK_CALENDAR`
（两班 8 小时、周六日休息）。没有例外数据时，系统仍能算可用工时——**但那只是默认',
不是现场确认过的**。这个命令把已知的停产/加班日先落进去，让产能分具有"现场口径"。

## 造的是什么（都要能对得上现场）

· 国庆停产：2026-10-01 ~ 10-07（法定假期，产线停）
· 周末加班：2026-10-10 / 10-17 / 10-24（周六各加一班，赶年底订单）
· 设备大修：2026-10-15（停产一天，堆垛机年检）
· 半天：2026-10-09（下午全员安全培训，只上一班）

⚠ 这些都是**演示口径**，不是甲方确认的生产日历。落地时用甲方给的
   《厂休与节假日安排》替换，并用 `--reset` 重来。命令会打印这句话提醒。

用法：
    python manage.py seed_work_calendar            # 有数据则跳过
    python manage.py seed_work_calendar --reset    # 先清空例外再写
"""

import datetime
from decimal import Decimal

from django.core.management.base import BaseCommand

from mdm.models import WorkCalendar

# (日期, 班次, 每班工时, 说明)
EXCEPTIONS = [
    # 国庆停产：shifts=0 表示停产。这里刻意**不删**这几天，
    # 因为"停产"是一个事实（0 小时产能），和"日历没录"（None）不是一回事。
    *[(datetime.date(2026, 10, d), 0, Decimal("8.0"), "国庆停产") for d in range(1, 8)],
    (datetime.date(2026, 10, 9), 1, Decimal("8.0"), "下午安全培训，只上一班"),
    (datetime.date(2026, 10, 10), 1, Decimal("8.0"), "周六加班（赶年底订单）"),
    (datetime.date(2026, 10, 15), 0, Decimal("8.0"), "堆垛机年检，停产一天"),
    (datetime.date(2026, 10, 17), 1, Decimal("8.0"), "周六加班"),
    (datetime.date(2026, 10, 24), 1, Decimal("8.0"), "周六加班"),
]


class Command(BaseCommand):
    help = "登记工作日历例外日（停产/加班/半天），默认规则见 settings.WORK_CALENDAR"

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true",
                            help="先清空所有例外再写入")

    def handle(self, *args, **opts):
        if opts["reset"]:
            n = WorkCalendar.objects.count()
            WorkCalendar.objects.all().delete()
            self.stdout.write(f"已清空 {n} 条例外")

        created = skipped = 0
        for d, shifts, hps, note in EXCEPTIONS:
            _, made = WorkCalendar.objects.get_or_create(
                date=d, defaults={"shifts": shifts, "hours_per_shift": hps, "note": note})
            if made:
                created += 1
            else:
                skipped += 1

        self.stdout.write(self.style.SUCCESS(
            f"例外日：新增 {created} 条，已存在跳过 {skipped} 条（共 {WorkCalendar.objects.count()} 条）"))
        self.stdout.write(self.style.WARNING(
            "⚠ 这批是**演示口径**，落地时请用甲方的《厂休与节假日安排》替换："
            "python manage.py seed_work_calendar --reset"))
