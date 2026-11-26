"""负荷推演（what-if）的测试。

## 守什么

1. **不出绝对日期**：这是硬禁令的延伸 —— 推演可以给"多几个工作日"，
   但不能给"哪天能完"。有断言遍历所有键。
2. **缺工时的工单不计入需求**，而是进 `excluded`。按 0 计会让"活变少"，方向就反了。
3. **加班只加在工作日**：停产日加班的假设不成立。
4. **推演不落任何数据**：跑完前后，工单/派工单数量不变。
"""

import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from common.tests import BAG, WorldMixin
from mdm.models import Machine, ProcessRoute, ProcessStep, WorkCalendar
from mes.models import WorkOrder, WoStatus
from mes.whatif import demand_by_workshop, simulate, supply_by_workshop

FORBIDDEN = {"predicted_completion_date", "predicted_finish_date",
             "forecast_date", "completion_date", "finish_date"}


def _all_keys(obj, acc=None):
    acc = set() if acc is None else acc
    if isinstance(obj, dict):
        for k, v in obj.items():
            acc.add(str(k))
            _all_keys(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _all_keys(v, acc)
    return acc


class DemandTests(WorldMixin, TestCase):
    """WorldMixin 造的路线**没有工序**，所以这里自己补两道：
    一道有标准工时（算得出时长），一道没有（用来验"缺工时不算需求"）。
    """

    def setUp(self):
        from om.models import SalesOrder
        self.route = ProcessRoute.objects.filter(is_active=True).first()
        self.so = SalesOrder.objects.first()
        self.assertIsNotNone(self.route)
        self.assertIsNotNone(self.so)
        self.st_ok = ProcessStep.objects.create(
            route=self.route, seq=91, name="测试制布", workshop="fabric",
            std_rate=Decimal("600"), std_hours=Decimal("0.5"))
        self.st_no = ProcessStep.objects.create(
            route=self.route, seq=92, name="测试制袋", workshop=BAG,
            std_rate=Decimal("0"), std_hours=Decimal("0"))

    def test_demand_uses_same_op_minutes_as_scheduling(self):
        """需求工时必须由 `op_minutes` 算 —— 与排产同一函数，不许另写一份。"""
        from mes.scheduling import op_minutes

        wo = WorkOrder.objects.create(wo_no="WO-WI-1", sales_order=self.so,
                                      product=self.route.product, route=self.route,
                                      plan_qty=1000, status=WoStatus.NOT_STARTED)
        hours, excl = demand_by_workshop([wo])
        expect = sum(op_minutes(st, 1000) for st in self.route.steps.all()) / 60.0
        self.assertAlmostEqual(sum(hours.values()), round(expect, 1), places=1)
        # 路线上有一道缺工时的工序，所以这张单**会**进 excluded（这是对的），
        # 但它有工时的那道工序仍然贡献需求 —— 两者不互斥。
        self.assertEqual(excl[0]["reason_code"], "missing_std_time")
        self.assertGreater(sum(hours.values()), 0)

    def test_missing_std_time_is_excluded_not_zero(self):
        """缺标准工时的工序 → 该工单进 excluded，**不计入需求**（按 0 计会让活变少）。"""
        # 两道都清零 → 整单一点需求都算不出来，必须整单进 excluded
        for st in self.route.steps.all():
            st.std_rate = Decimal("0")
            st.std_hours = Decimal("0")
            st.save(update_fields=["std_rate", "std_hours"])
        wo = WorkOrder.objects.create(wo_no="WO-WI-2", sales_order=self.so,
                                      product=self.route.product, route=self.route,
                                      plan_qty=1000, status=WoStatus.NOT_STARTED)
        hours, excl = demand_by_workshop([wo])
        self.assertEqual(hours, {}, "缺工时的工单不该产生需求工时")
        self.assertEqual(len(excl), 1)
        self.assertEqual(excl[0]["reason_code"], "missing_std_time")


class SupplyTests(WorldMixin, TestCase):
    def test_overtime_only_counts_workdays(self):
        """加班只加在工作日：停产日 +1 班不该凭空多出供给。"""
        today = datetime.date.today()
        window = [today + datetime.timedelta(days=i) for i in range(7)]
        # 把窗口内第一天设成停产（0 小时）
        WorkCalendar.objects.update_or_create(
            date=window[0], defaults={"shifts": 0, "hours_per_shift": Decimal("8.0")})
        base, meta = supply_by_workshop(window)
        with_ot, meta2 = supply_by_workshop(window, extra_shifts=1)
        ws = next(iter(base))
        delta = with_ot[ws]["supply_hours"] - base[ws]["supply_hours"]
        expect = meta2["workdays"] * 8.0 * base[ws]["machines"]
        self.assertAlmostEqual(delta, round(expect, 1), places=1)

    def test_extra_machines_increase_supply(self):
        today = datetime.date.today()
        window = [today + datetime.timedelta(days=i) for i in range(7)]
        base, _ = supply_by_workshop(window)
        ws = next(iter(base))
        more, _ = supply_by_workshop(window, extra_machines={ws: 2})
        self.assertGreater(more[ws]["supply_hours"], base[ws]["supply_hours"])
        self.assertEqual(more[ws]["machines_included"], base[ws]["machines"] + 2)


class SimulateContractTests(WorldMixin, TestCase):
    def test_no_absolute_date_anywhere(self):
        """硬禁令：推演响应里不许出现任何"完工日期"类字段。"""
        data = simulate(days=7)
        hit = _all_keys(data) & FORBIDDEN
        self.assertEqual(hit, set(), f"推演结果里出现了日期类字段：{hit}")
        # 也要确认它给的是"时长"而不是日期
        for k in ("days_needed_before", "days_needed_after"):
            v = data["delta"].get(k)
            self.assertTrue(v is None or isinstance(v, (int, float)),
                            f"{k} 应是数字（工作日），不是日期对象")

    def test_delta_arithmetic_is_consistent(self):
        data = simulate(days=7, extra_shifts=1)
        d = data["delta"]
        self.assertAlmostEqual(
            d["demand_hours"],
            round(data["scenario"]["total_demand_hours"]
                  - data["baseline"]["total_demand_hours"], 1), places=1)
        self.assertAlmostEqual(
            d["supply_hours"],
            round(data["scenario"]["total_supply_hours"]
                  - data["baseline"]["total_supply_hours"], 1), places=1)

    def test_rush_order_increases_demand(self):
        route = ProcessRoute.objects.filter(is_active=True).first()
        # 路线上必须有带标准工时的工序，否则插单算不出需求（那不是 bug）
        ProcessStep.objects.update_or_create(
            route=route, seq=93,
            defaults={"name": "测试制布", "workshop": "fabric",
                      "std_rate": Decimal("600"), "std_hours": Decimal("0.5")})
        base = simulate(days=7)
        with_rush = simulate(days=7, extra_orders=[(route, 5000)])
        self.assertGreater(with_rush["delta"]["demand_hours"], 0,
                           "插单没有增加需求量，说明参数没接上")

    def test_simulation_writes_nothing(self):
        """推演不许落库：跑前跑后工单/派工单数量必须一致。"""
        from mes.models import DispatchList

        before = (WorkOrder.objects.count(), DispatchList.objects.count())
        simulate(days=7, extra_shifts=1, extra_machines={"bag": 2})
        after = (WorkOrder.objects.count(), DispatchList.objects.count())
        self.assertEqual(before, after, "推演留下了数据痕迹")
