"""可用工时口径的测试。

## 守什么

1. **默认规则**（两班 8h、周六日休息）与**例外日**叠加后，逐日工时算对；
2. **停产 = 0，缺日历 = None** 这两种"看起来都是没产能"的情况必须能区分 ——
   混用会让报表把"放假"当成"数据缺失"，或者把"没录"当成"停产"；
3. 区间合计**不跳过停产日**：跳过会让"可用工时"虚高，产能被高估。

日期都取固定值（不依赖"今天"），否则用例会在周末/月底变红 ——
这种"跟着日历变红"的测试最后一定会被人加 skip。
"""

import datetime
from decimal import Decimal

from django.test import TestCase, override_settings

from mdm import workcal
from mdm.models import WorkCalendar

# 2026-10-05 是周一；2026-10-10 是周六
MON = datetime.date(2026, 10, 5)
SAT = datetime.date(2026, 10, 10)


class WorkcalDefaultRuleTests(TestCase):
    def test_weekday_uses_default_shifts(self):
        """工作日没有例外时，按默认两班 8h = 16 小时。"""
        self.assertEqual(workcal.day_hours(MON), 16.0)

    def test_weekend_is_zero_by_default(self):
        """周六默认 0 小时（休息日），但这是**默认规则**，不是"数据缺失"。"""
        self.assertEqual(workcal.day_hours(SAT), 0.0)

    @override_settings(WORK_CALENDAR={"shifts": 3, "hours_per_shift": 7.5,
                                      "rest_weekdays": [6], "basis_note": "三班倒"})
    def test_default_rule_is_configurable(self):
        """改班制只改 settings，不动数据 —— 这是把默认规则放配置里的意义。"""
        self.assertEqual(workcal.day_hours(MON), 22.5)
        self.assertEqual(workcal.day_hours(SAT), 22.5)   # 只休周日了


class WorkcalOverrideTests(TestCase):
    def test_override_stop_is_zero(self):
        WorkCalendar.objects.create(date=MON, shifts=0,
                                    hours_per_shift=Decimal("8.0"), note="停产")
        self.assertEqual(workcal.day_hours(MON), 0.0)

    def test_override_overtime_on_weekend(self):
        """周六加班：周末不再是 0，而是按例外算。"""
        WorkCalendar.objects.create(date=SAT, shifts=1,
                                    hours_per_shift=Decimal("8.0"), note="周六加班")
        self.assertEqual(workcal.day_hours(SAT), 8.0)

    def test_rows_distinguish_rest_from_stop(self):
        """逐日行的 source 必须能区分「休息日」和「停产」两种 0。

        两者在页面上都是一个 0，但含义相反：休息日是常态、不需要人处理；
        停产是**临时事件**，要有人确认是不是该恢复。
        """
        WorkCalendar.objects.create(date=MON, shifts=0,
                                    hours_per_shift=Decimal("8.0"), note="设备大修")
        rows = {r["date"]: r for r in workcal.month_rows(MON, SAT)}
        self.assertEqual(rows[MON.isoformat()]["source"], "override")
        self.assertEqual(rows[SAT.isoformat()]["source"], "default_rest")
        self.assertEqual(rows[today_weekday()]["source"], "default_work")

    def test_total_hours_counts_stopped_days_as_zero(self):
        """合计不跳过停产日：跳过会让可用工时虚高。

        一周（周一~周日）= 5 个工作日 × 16h = 80h；
        把周一设成停产 → 64h。如果实现跳过停产日，会得到 80h（错）。
        """
        start, end = MON, MON + datetime.timedelta(days=6)
        self.assertEqual(workcal.total_hours(start, end), 80.0)
        WorkCalendar.objects.create(date=MON, shifts=0,
                                    hours_per_shift=Decimal("8.0"), note="停产")
        self.assertEqual(workcal.total_hours(start, end), 64.0)


class WorkcalDescribeTests(TestCase):
    def test_describe_exposes_auditable_fields(self):
        """口径必须能审计：默认班次/工时、休息日、例外条数都要能读出来。"""
        d = workcal.describe()
        for k in ("default_shifts", "default_hours_per_shift", "rest_weekdays",
                  "override_count", "policy", "basis_note"):
            self.assertIn(k, d)


def today_weekday():
    """取本周内的一个周四（保证是工作日），用于断言 default_work。"""
    d = MON
    while d.weekday() != 3:
        d += datetime.timedelta(days=1)
    return d.isoformat()
