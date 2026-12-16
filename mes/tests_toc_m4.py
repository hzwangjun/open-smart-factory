"""TOC M4 约束排程与冻结（`mes/scheduling.py`）守卫。

锁规划 `docs/toc_product_roadmap.md` §3 M4 的三样东西：

1. **冻结区**：已有派工/计划在「近 2 个班次（或已开始的）」内的任务，
   开始/机台/顺序被锁住；同一机台上新任务排到冻结区之后；冻结区长度取
   `settings.WORK_CALENDAR["hours_per_shift"]` × 2（班制变更须复核）。
2. **约束优先是权重不是第 6 个目标**：只有「主约束 + 产能类」给现有目标里
   约束相关工单的项乘权重；无主约束 / 非产能主约束时结果与改前一致；
   `ScheduleObjective` 仍是 5 个。
3. **结果约束段写成缓冲时间基准**：`ScheduleRun.toc_basis`（约束段 start/end
   + 绝对时刻；冻结区锁定留痕），无主约束时 available=False 不编段。
"""

from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from common.tests import FLEXO, WorldMixin, make_customer, make_work_order
from mes import scheduling
from mes.models import (DispatchList, DispatchStatus, ScheduleObjective,
                        SchedulingPolicy, TocConstraint,
                        TocConstraintStatus, TocConstraintType,
                        TocObjectType)


class TocM4Base(WorldMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.policy = SchedulingPolicy.objects.create(
            name="QA M4 策略", objective=ScheduleObjective.TOTAL_TARDINESS,
            is_default=True, time_limit_sec=10)

    def setUp(self):
        from mdm.models import ProcessRoute, ProcessStep

        self.route = ProcessRoute.objects.create(
            code="QA-M4-RT-01", name="QA M4 路线", product=self.p_flexo)
        self.fixed_now = timezone.make_aware(datetime(2026, 12, 16, 8, 0, 0))

    def _step(self, name, std_hours="1", std_rate="0", workshop=FLEXO,
              route=None, seq=1):
        from mdm.models import ProcessStep

        route = route or self.route
        return ProcessStep.objects.create(
            route=route, seq=seq, name=name, workshop=workshop,
            std_hours=Decimal(str(std_hours)),
            std_rate=Decimal(str(std_rate)))

    def _route(self, code, product=None):
        from mdm.models import ProcessRoute

        return ProcessRoute.objects.create(
            code=code, name=code, product=product or self.p_flexo)

    def _order(self, code, delivery_date):
        from om.models import SalesOrder

        return SalesOrder.objects.create(
            order_no=code, customer=make_customer("QA M4 客户"),
            product=self.p_flexo, total_qty=Decimal("1000"),
            delivery_date=delivery_date)

    def _wo(self, order, route, wo_no, plan_qty="1000"):
        return make_work_order(
            order, FLEXO, plan_qty=plan_qty, route=route, wo_no=wo_no,
            with_dispatch=False)

    def _solve(self, workorders, objective=None, **kwargs):
        policy = self.policy
        if objective is not None:
            policy, _ = SchedulingPolicy.objects.get_or_create(
                name=f"QA M4 策略 {objective}",
                defaults={"objective": objective, "time_limit_sec": 10})
        return scheduling.solve_schedule(
            policy=policy, workorders=workorders,
            machines_by_workshop={FLEXO: [self.m_flexo]},
            now=self.fixed_now, **kwargs)

    def _capacity_constraint(self, *, object_type=TocObjectType.WORKSTATION,
                             object_ref="QA 约束工序",
                             constraint_type=TocConstraintType.CAPACITY):
        now = timezone.now()
        return TocConstraint.objects.create(
            workshop=FLEXO, object_type=object_type, object_ref=object_ref,
            constraint_type=constraint_type,
            status=TocConstraintStatus.ACTIVE, is_primary=True,
            rationale="QA：负荷/队列读数人工复核",
            review_on=timezone.localdate() + timedelta(days=7),
            confirmed_at=now, activated_on=timezone.localdate())


class FrozenZoneTests(TocM4Base):
    def _dispatch(self, wo, step, no, *, start, end, status=DispatchStatus.ASSIGNED):
        return DispatchList.objects.create(
            dispatch_no=no, work_order=wo, workshop=FLEXO,
            machine=self.m_flexo, step=step, plan_qty=Decimal("100"),
            status=status, plan_start=start, plan_end=end)

    def test_constants_use_work_calendar_two_shifts(self):
        self.assertEqual(scheduling.TOC_FREEZE_SHIFTS, 2)
        expected_shift = int(round(
            float(settings.WORK_CALENDAR["hours_per_shift"]) * 60))
        self.assertEqual(scheduling.TOC_SHIFT_MINUTES, expected_shift)
        self.assertEqual(scheduling.TOC_FREEZE_MINUTES, 2 * expected_shift)
        self.assertEqual(scheduling.TOC_FREEZE_MINUTES, 2 * 8 * 60)

    def test_existing_tasks_in_freeze_zone_are_locked_and_new_goes_after(self):
        order = self._order("QA-SO-M4-FZ", date(2030, 1, 1))
        step = self._step("QA M4 冻结工序", std_hours="1")   # 60 分钟
        wo_a = self._wo(order, self.route, "QA-WO-M4-FZ-A")
        wo_b = self._wo(order, self.route, "QA-WO-M4-FZ-B")
        wo_c = self._wo(order, self.route, "QA-WO-M4-FZ-C")

        self._dispatch(wo_a, step, "QA-DP-M4-A",
                       start=self.fixed_now + timedelta(minutes=30),
                       end=self.fixed_now + timedelta(minutes=90))
        self._dispatch(wo_b, step, "QA-DP-M4-B",
                       start=self.fixed_now + timedelta(minutes=120),
                       end=self.fixed_now + timedelta(minutes=210))

        res = self._solve([wo_a, wo_b, wo_c],
                          objective=ScheduleObjective.MAKESPAN)
        by_wo = {row["wo_id"]: row for row in res["rows"]}
        self.assertEqual(by_wo[wo_a.id]["start"], 30,
                         "冻结区内已有任务 A 的开始时刻必须锁定为原计划 30")
        self.assertEqual(by_wo[wo_b.id]["start"], 120,
                         "冻结区内已有任务 B 的开始时刻必须锁定为原计划 120")
        self.assertEqual(by_wo[wo_a.id]["machine_id"], self.m_flexo.id)
        self.assertEqual(by_wo[wo_b.id]["machine_id"], self.m_flexo.id)
        self.assertGreaterEqual(by_wo[wo_c.id]["start"], 210,
                                "冻结期新任务必须排到该机台冻结任务之后，不得插队")
        # 顺序：A(30) → B(120) → C(>=210)
        self.assertLess(by_wo[wo_a.id]["start"], by_wo[wo_b.id]["start"])
        self.assertLess(by_wo[wo_b.id]["start"], by_wo[wo_c.id]["start"])

        freeze = res["toc_basis"]["freeze"]
        self.assertEqual(freeze["shifts"], 2)
        self.assertEqual(freeze["freeze_minutes"], 960)
        self.assertEqual(freeze["locked_count"], 2)
        self.assertEqual({x["dispatch_no"] for x in freeze["locked"]},
                         {"QA-DP-M4-A", "QA-DP-M4-B"})
        self.assertEqual(freeze["locked"][0]["planned_start_offset"], 30)

    def test_plan_outside_two_shifts_is_not_locked(self):
        order = self._order("QA-SO-M4-OUT", date(2030, 1, 1))
        step = self._step("QA M4 区外工序", std_hours="1")
        wo = self._wo(order, self.route, "QA-WO-M4-OUT")
        start = self.fixed_now + timedelta(
            minutes=scheduling.TOC_FREEZE_MINUTES + 60)
        self._dispatch(wo, step, "QA-DP-M4-OUT", start=start,
                       end=start + timedelta(minutes=60))

        res = self._solve([wo], objective=ScheduleObjective.MAKESPAN)
        self.assertEqual(res["toc_basis"]["freeze"]["locked_count"], 0)
        self.assertEqual(res["rows"][0]["start"], 0,
                         "冻结区外的旧计划不锁开始时刻")

    def test_already_started_task_blocks_new_order_in_freeze_zone(self):
        order = self._order("QA-SO-M4-RUN", date(2030, 1, 1))
        step = self._step("QA M4 已开工序", std_hours="1")
        wo_running = self._wo(order, self.route, "QA-WO-M4-RUN")
        wo_new = self._wo(order, self.route, "QA-WO-M4-NEW")
        self._dispatch(
            wo_running, step, "QA-DP-M4-RUN",
            start=self.fixed_now - timedelta(minutes=30),
            end=self.fixed_now + timedelta(minutes=30),
            status=DispatchStatus.RUNNING)

        res = self._solve([wo_new], objective=ScheduleObjective.MAKESPAN)
        self.assertGreaterEqual(res["rows"][0]["start"], 30,
                                "已开始的既有任务占用到 +30 分钟，新单必须排在其后")
        freeze = res["toc_basis"]["freeze"]
        self.assertEqual(freeze["locked_count"], 0,
                         "已开始的任务不在本次候选工序里，不算锁定行")
        self.assertIn(str(self.m_flexo.id), freeze["machine_blocked_until"])

    def test_freeze_boundary_is_strictly_within_two_shifts(self):
        order = self._order("QA-SO-M4-BND", date(2030, 1, 1))
        step = self._step("QA M4 边界工序", std_hours="1")
        wo_in = self._wo(order, self.route, "QA-WO-M4-IN")
        wo_edge = self._wo(order, self.route, "QA-WO-M4-EDGE")
        base = self.fixed_now
        self._dispatch(wo_in, step, "QA-DP-M4-IN",
                       start=base + timedelta(
                           minutes=scheduling.TOC_FREEZE_MINUTES - 1),
                       end=base + timedelta(
                           minutes=scheduling.TOC_FREEZE_MINUTES + 59))
        self._dispatch(wo_edge, step, "QA-DP-M4-EDGE",
                       start=base + timedelta(
                           minutes=scheduling.TOC_FREEZE_MINUTES),
                       end=base + timedelta(
                           minutes=scheduling.TOC_FREEZE_MINUTES + 60))

        plan = scheduling.collect_freeze_plan([], now=base)
        nos = {x["dispatch_no"] for x in plan["dispatches"]}
        self.assertIn("QA-DP-M4-IN", nos)
        self.assertNotIn("QA-DP-M4-EDGE", nos,
                         "恰好 2 个班次整（960 分钟）已不在冻结区内")


class ConstraintPriorityTests(TocM4Base):
    def _two_jobs(self):
        # 两张单同一机台竞争：WO1 走约束工序 200 分钟，WO2 普通工序 100 分钟；
        # 交期都已过（due_min=0）→ 无权重时 SPT 先排 WO2，有权重时先排 WO1。
        order = self._order("QA-SO-M4-PRI", date(2026, 12, 15))
        route_c = self._route("QA-M4-RT-C")
        step_c = self._step("QA 约束工序", std_hours="0", std_rate="300",
                            route=route_c)
        route_n = self._route("QA-M4-RT-N")
        self._step("QA 普通工序", std_hours="0", std_rate="600",
                   route=route_n)
        wo_c = self._wo(order, route_c, "QA-WO-M4-C")
        wo_n = self._wo(order, route_n, "QA-WO-M4-N")
        return wo_c, wo_n

    def test_no_primary_constraint_keeps_objective_and_result(self):
        wo_c, wo_n = self._two_jobs()
        res = self._solve([wo_n, wo_c])
        by_wo = {r["wo_id"]: r["start"] for r in res["rows"]}
        self.assertEqual(by_wo[wo_n.id], 0)
        self.assertEqual(by_wo[wo_c.id], 100)
        self.assertEqual(res["value"], 400.0)
        self.assertFalse(res["toc_basis"]["available"])
        self.assertEqual(res["toc_basis"]["reason"],
                         "no_primary_capacity_constraint")
        self.assertEqual(res["toc_basis"]["segment"], [])

    def test_non_capacity_primary_constraint_does_not_weight(self):
        wo_c, wo_n = self._two_jobs()
        baseline = self._solve([wo_n, wo_c])
        self._capacity_constraint(object_ref="QA 约束工序",
                                  constraint_type=TocConstraintType.FEEDING)

        weighted = self._solve([wo_n, wo_c])
        self.assertEqual(weighted["rows"], baseline["rows"],
                         "非产能主约束不得改变排产结果")
        self.assertEqual(weighted["value"], baseline["value"],
                         "非产能主约束不得加权目标值")
        self.assertEqual(len(ScheduleObjective.choices), 5)

    def test_all_five_objectives_supported_and_unchanged_for_non_capacity(self):
        wo_c, wo_n = self._two_jobs()
        baseline = {}
        for objective in ScheduleObjective.values:
            baseline[objective] = self._solve([wo_n, wo_c], objective=objective)
        self._capacity_constraint(object_ref="QA 约束工序",
                                  constraint_type=TocConstraintType.POLICY)
        for objective in ScheduleObjective.values:
            res = self._solve([wo_n, wo_c], objective=objective)
            self.assertEqual(res["objective"], objective)
            self.assertIn(res["status"], ("OPTIMAL", "FEASIBLE"))
            self.assertEqual(res["rows"], baseline[objective]["rows"],
                             f"{objective}: 非产能主约束不该改变方案")
            self.assertEqual(res["value"], baseline[objective]["value"],
                             f"{objective}: 非产能主约束不该改变目标值")
            self.assertFalse(res["toc_basis"]["available"])

    def test_all_five_objectives_accept_capacity_weight(self):
        wo_c, wo_n = self._two_jobs()
        constraint = self._capacity_constraint(object_ref="QA 约束工序")
        for objective in ScheduleObjective.values:
            res = self._solve([wo_n, wo_c], objective=objective)
            self.assertEqual(res["objective"], objective)
            self.assertIn(res["status"], ("OPTIMAL", "FEASIBLE"))
            self.assertEqual(len(ScheduleObjective.choices), 5)
            basis = res["toc_basis"]
            self.assertTrue(basis["available"], objective)
            self.assertEqual(basis["constraint"]["id"], constraint.id)
            self.assertEqual(basis["segment_count"], 1)

    def test_primary_capacity_constraint_weights_existing_objective(self):
        wo_c, wo_n = self._two_jobs()
        baseline = self._solve([wo_n, wo_c])
        constraint = self._capacity_constraint(object_ref="QA 约束工序")

        weighted = self._solve([wo_n, wo_c])
        by_wo = {r["wo_id"]: r["start"] for r in weighted["rows"]}
        self.assertEqual(weighted["objective"], "total_tardiness",
                         "仍是现有 5 个目标之一，不是新增第 6 个目标")
        self.assertEqual(ScheduleObjective.choices and len(ScheduleObjective.choices), 5)
        self.assertEqual(by_wo[wo_c.id], 0,
                         "主约束（产能）加权后约束工序所在工单先排")
        self.assertEqual(by_wo[wo_n.id], 200)
        self.assertEqual(baseline["value"], 400.0)
        self.assertEqual(weighted["value"], 900.0,
                         "目标值 = 3×200（约束单加权）+ 300（普通单）= 900")
        self.assertGreater(weighted["value"], baseline["value"])

        basis = weighted["toc_basis"]
        self.assertTrue(basis["available"])
        self.assertEqual(basis["constraint"]["id"], constraint.id)
        self.assertEqual(basis["segment_count"], 1)
        seg = basis["segment"][0]
        self.assertEqual(seg["wo_id"], wo_c.id)
        self.assertEqual((seg["start"], seg["end"]), (0, 200))
        self.assertTrue(seg["start_at"].startswith("2026-12-16T08:00:00"))
        self.assertTrue(seg["end_at"].startswith("2026-12-16T11:20:00"))

    def test_run_preview_persists_toc_basis_snapshot(self):
        wo_c, wo_n = self._two_jobs()
        self._capacity_constraint(object_ref="QA 约束工序")
        run, res = scheduling.run_preview(
            policy=self.policy, workorders=[wo_n, wo_c],
            machines_by_workshop={FLEXO: [self.m_flexo]})
        run.refresh_from_db()
        self.assertTrue(run.toc_basis["available"])
        self.assertEqual(run.toc_basis["segment_count"], 1)
        self.assertEqual(run.toc_basis["constraint"]["object_ref"], "QA 约束工序")
        self.assertIn("freeze", run.toc_basis)
        self.assertEqual(res["toc_basis"]["segment_count"], 1)
