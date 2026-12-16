"""TOC M2b 约束前缓冲（`dashboard/toc_constraint_buffer.py`）+
绳 A2 负荷锚占位接口（`dashboard/toc_rope_a2.py`）守卫。

锁住的是「不知道就是不知道，不编数」：
1. 空库（TocConstraint count=0）→ M2b `available=false` + reason，计数/消耗/颜色全 null；
   A2 `available=false`、`source="none"`、`a_default=0.5`、`result=null`；
2. 有主约束但对象未解析（机台编号找不到 / 工位 / 规则）→ 计数 null 而不是 0；
   对象已解析但没有派工单 → 计数 0（真实 0），消耗比/颜色 null 而不是 0；
3. 约束前在制只算「未开工的排队派工单」；running / completed 单列且不计入消耗；
4. 标准工时 = 剩余量 ÷ 工序 std_rate；缺工序/零节拍 → null 并写 data_gaps，
   不按 0 计；只要有一张不可算，合计与缓冲消耗不下结论（不拿部分合计冒充总量）；
5. 缓冲消耗分母取 M1 主约束 `buffer_hours`；颜色复用 `dashboard/toc_buffer.py`
   的 1/3 等分（`classify_color`），不另建阈值；
6. 等待时长与时间穿透比不可算 → null + data_gaps（不用 created_at / actual_start 代理）；
7. 权限/车间可见性沿 toc-buffer：只读角色可读、不可见车间 403 workshop_not_visible、
   别车间的主约束不可见（不泄漏对象）；
8. 绳 A2 永远 available=false：有主约束也只输出公式/已确认档案参数，不产出
   PL 末端日 / 投料日 / 承诺交期，也不用主约束 operation/派工单近似。
"""

from datetime import timedelta
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from common.tests import BAG, FLEXO, WorldMixin, make_user
from dashboard import toc_buffer as tb
from dashboard import toc_constraint_buffer as tcb
from dashboard import toc_rope_a2 as tra2
from dashboard.roles import sync_roles
from mdm.models import ProcessStep
from mes.models import (DispatchList, DispatchStatus, TocConstraint,
                        TocConstraintStatus, TocConstraintType, TocObjectType,
                        WoStatus, WorkOrder)

M2B_URL = "/api/v1/dashboard/toc-constraint-buffer/"
M2B_URL_NOSLASH = "/api/v1/dashboard/toc-constraint-buffer"
A2_URL = "/api/v1/dashboard/toc-rope-a2/"
A2_URL_NOSLASH = "/api/v1/dashboard/toc-rope-a2"

_NULL_COUNT_KEYS = (
    "related_resolved", "related_total", "pre_constraint_wip_count",
    "running_count", "completed_count", "computable_wip_count",
    "uncomputable_wip_count", "computable_wip_hours",
    "pre_constraint_wip_hours", "buffer_consumed", "color",
    "wait_median_hours",
)


class M2bBase(WorldMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        sync_roles()
        cls.step = ProcessStep.objects.create(
            route=cls.route, seq=1, name="QA-M2B-正常工序", workshop=FLEXO,
            std_hours=Decimal("1"), std_rate=Decimal("10"))
        cls.step_zero = ProcessStep.objects.create(
            route=cls.route, seq=2, name="QA-M2B-零节拍工序", workshop=FLEXO,
            std_hours=Decimal("0"), std_rate=Decimal("0"))

    def setUp(self):
        self.admin = make_user("qa_m2b_admin", superuser=True)
        self.flexo_user = make_user("qa_m2b_flexo", role="车间主任",
                                    workshops=(FLEXO,))
        self.bag_user = make_user("qa_m2b_bag", role="车间主任",
                                  workshops=(BAG,))
        self.guest = make_user("qa_m2b_guest", role="只读访客",
                               workshops=(FLEXO,))
        self.client.force_login(self.admin)
        self._wo_cache = {}

    # ---- 夹具 ----
    def _primary(self, **overrides):
        data = {
            "workshop": FLEXO,
            "object_type": TocObjectType.MACHINE,
            "object_ref": "QA-M-F1",
            "constraint_type": TocConstraintType.CAPACITY,
            "rationale": "QA M2b 判定依据：人工确认",
            "review_on": timezone.localdate() + timedelta(days=7),
            "buffer_hours": Decimal("12"),
            "status": TocConstraintStatus.ACTIVE,
            "is_primary": True,
            "confirmed_at": timezone.now(),
            "confirmed_by": self.admin,
            "activated_on": timezone.localdate(),
        }
        data.update(overrides)
        return TocConstraint.objects.create(**data)

    def _wo(self, workshop=FLEXO, no=None):
        key = workshop if no is None else no
        if key not in self._wo_cache:
            order = self.order_flexo if workshop == FLEXO else self.order_bag
            product = self.p_flexo if workshop == FLEXO else self.p_bag
            self._wo_cache[key] = WorkOrder.objects.create(
                wo_no=no or f"QA-M2B-WO-{workshop}",
                sales_order=order, product=product, route=self.route,
                plan_qty=Decimal("1000"), status=WoStatus.RUNNING)
        return self._wo_cache[key]

    def _dispatch(self, no, *, step="default", machine="default",
                  workshop=FLEXO, status=DispatchStatus.ASSIGNED,
                  plan_qty="100", done_qty="0", actual_start=None,
                  actual_end=None, team="", released_at=None):
        if step == "default":
            step = self.step
        if machine == "default":
            machine = self.m_flexo if workshop == FLEXO else self.m_bag
        if machine == "none":
            machine = None
        return DispatchList.objects.create(
            dispatch_no=no, work_order=self._wo(workshop=workshop), step=step,
            workshop=workshop, machine=machine, team=team,
            plan_qty=Decimal(str(plan_qty)), done_qty=Decimal(str(done_qty)),
            status=status, actual_start=actual_start, actual_end=actual_end,
            released_at=released_at)

    def _get(self, url=M2B_URL, expect=200):
        r = self.client.get(url)
        self.assertEqual(r.status_code, expect, r.content[:500])
        return r.json()

    def _get_a2(self, url=A2_URL, expect=200):
        return self._get(url, expect=expect)


class M2bEmptyStateTests(M2bBase):
    def test_no_primary_is_available_false_and_all_unknown_are_null(self):
        for url in (M2B_URL, M2B_URL_NOSLASH):
            body = self._get(url)
            self.assertIs(body["available"], False)
            self.assertIn("主约束", body["reason"])
            self.assertIsNone(body["constraint"])
            self.assertEqual(body["rows"], [])
            summary = body["summary"]
            self.assertIs(summary["has_data"], False)
            for key in _NULL_COUNT_KEYS:
                self.assertIsNone(summary.get(key),
                                  f"空态 {key} 必须是 null（不是 0）")
            self.assertIsNone(summary["buffer_hours"])
            self.assertTrue(summary["data_gaps"])
            self.assertIn("主约束", summary["data_gaps"][0])
            # 颜色阈值复用 M2a，不另建
            self.assertEqual(body["meta"]["thresholds"]["green_below"],
                             tb.GREEN_BELOW)
            self.assertEqual(body["meta"]["thresholds"]["red_above"],
                             tb.RED_ABOVE)
            self.assertEqual(body["meta"]["thresholds"]["black_from"],
                             tb.BLACK_FROM)
            self.assertIn("约束前", body["meta"]["semantics"])
            self.assertTrue(body["as_of"])

    def test_both_url_forms_route_to_same_payload(self):
        a = self._get(M2B_URL)
        b = self._get(M2B_URL_NOSLASH)
        self.assertEqual(a["summary"], b["summary"])
        self.assertEqual(a["available"], b["available"])

    def test_real_db_has_zero_constraints(self):
        """当前库现状（测试库）没有种子约束档案 → 空态是唯一诚实答案。"""
        self.assertEqual(TocConstraint.objects.count(), 0)


class M2bResolutionTests(M2bBase):
    def test_machine_primary_with_no_dispatches_is_real_zero_but_no_ratio(self):
        self._primary()
        body = self._get()
        self.assertIs(body["available"], True)
        self.assertIsNone(body["reason"])
        self.assertEqual(body["constraint"]["object_ref"], "QA-M-F1")
        self.assertEqual(body["constraint"]["buffer_hours"], 12.0)
        self.assertEqual(body["constraint"]["buffer_shifts"], 1.5)
        s = body["summary"]
        self.assertIs(s["related_resolved"], True)
        self.assertEqual(s["related_total"], 0)
        self.assertEqual(s["pre_constraint_wip_count"], 0)
        self.assertEqual(s["running_count"], 0)
        self.assertEqual(s["completed_count"], 0)
        self.assertIs(s["has_data"], False)
        # 没有记录 → 消耗比/颜色未知，不是 0/绿
        self.assertIsNone(s["pre_constraint_wip_hours"])
        self.assertIsNone(s["buffer_consumed"])
        self.assertIsNone(s["color"])
        self.assertTrue(any("没有关联派工单" in g for g in s["data_gaps"]))
        self.assertEqual(body["rows"], [])

    def test_unknown_machine_ref_is_unresolved_and_counts_are_null(self):
        self._primary(object_ref="QA-M2B-NOT-EXIST")
        body = self._get()
        self.assertIs(body["available"], True)
        s = body["summary"]
        self.assertIs(s["related_resolved"], False)
        for key in ("related_total", "pre_constraint_wip_count",
                    "running_count", "completed_count",
                    "pre_constraint_wip_hours", "buffer_consumed", "color"):
            self.assertIsNone(s[key], f"{key} 未解析时必须是 null，不是 0")
        self.assertIs(s["has_data"], False)
        self.assertTrue(any("找不到" in g for g in s["data_gaps"]))
        self.assertEqual(body["rows"], [])

    def test_workstation_and_policy_objects_are_unresolved_never_zero(self):
        for i, ot in enumerate((TocObjectType.WORKSTATION, TocObjectType.POLICY)):
            with self.subTest(object_type=ot):
                TocConstraint.objects.filter(is_primary=True).update(
                    is_primary=False)
                self._primary(object_type=ot, object_ref=f"QA-M2B-{i}")
                body = self._get()
                s = body["summary"]
                self.assertIs(s["related_resolved"], False)
                self.assertIsNone(s["pre_constraint_wip_count"])
                self.assertIsNone(s["buffer_consumed"])
                self.assertIsNone(s["color"])
                self.assertIs(s["has_data"], False)
                self.assertTrue(body["rows"] == [])
                self.assertTrue(any("工位" in g or "规则" in g
                                    for g in s["data_gaps"]))

    def test_team_constraint_matches_dispatch_team_text_only(self):
        self._primary(object_type=TocObjectType.TEAM, object_ref="QA班组")
        self._dispatch("QA-M2B-T1", team="QA班组", plan_qty="100", done_qty="0")
        self._dispatch("QA-M2B-T2", team="别的班组", plan_qty="100", done_qty="0")
        body = self._get()
        s = body["summary"]
        self.assertIs(s["related_resolved"], True)
        self.assertEqual(s["related_total"], 1)
        self.assertEqual([r["dispatch_no"] for r in body["rows"]],
                         ["QA-M2B-T1"])
        self.assertEqual(s["pre_constraint_wip_count"], 1)
        self.assertEqual(s["pre_constraint_wip_hours"], 10.0)
        self.assertAlmostEqual(s["buffer_consumed"], round(10.0 / 12.0, 4))

    def test_machine_primary_computes_wip_hours_from_remaining_qty_and_std_rate(self):
        self._primary()
        self._dispatch("QA-M2B-W1", plan_qty="24", done_qty="0")
        body = self._get()
        s = body["summary"]
        self.assertIs(s["has_data"], True)
        self.assertIs(s["related_resolved"], True)
        self.assertEqual(s["related_total"], 1)
        self.assertEqual(s["pre_constraint_wip_count"], 1)
        self.assertEqual(s["computable_wip_count"], 1)
        self.assertEqual(s["uncomputable_wip_count"], 0)
        # 24 件 ÷ 10 件/h = 2.4h；÷ 12h 缓冲 = 0.2 → 绿
        self.assertEqual(s["pre_constraint_wip_hours"], 2.4)
        self.assertEqual(s["buffer_consumed"], 0.2)
        self.assertEqual(s["color"], "green")
        self.assertEqual(s["color"], tb.classify_color(0.2))
        row = body["rows"][0]
        self.assertEqual(row["phase"], "waiting")
        self.assertIs(row["in_pre_constraint_wip"], True)
        self.assertIs(row["included_in_consumption"], True)
        self.assertEqual(row["remaining_std_hours"], 2.4)
        self.assertIsNone(row["wait_hours"])
        self.assertIsNone(row["released_at"])

    def test_buffer_hours_comes_from_primary_constraint(self):
        self._primary(buffer_hours=Decimal("8"))
        self._dispatch("QA-M2B-B8", plan_qty="40", done_qty="0")  # 4h
        body = self._get()
        self.assertEqual(body["constraint"]["buffer_hours"], 8.0)
        self.assertEqual(body["constraint"]["buffer_shifts"], 1.0)
        s = body["summary"]
        self.assertEqual(s["pre_constraint_wip_hours"], 4.0)
        self.assertEqual(s["buffer_consumed"], 0.5)
        self.assertEqual(s["color"], "yellow")  # 1/3 ~ 2/3 黄

    def test_running_and_completed_are_excluded_from_pre_constraint_wip(self):
        self._primary()
        now = timezone.now()
        self._dispatch("QA-M2B-W", plan_qty="20", done_qty="0")
        self._dispatch("QA-M2B-R", status=DispatchStatus.RUNNING,
                       actual_start=now, plan_qty="100", done_qty="0")
        self._dispatch("QA-M2B-D", status=DispatchStatus.DONE,
                       actual_start=now - timedelta(hours=2), actual_end=now,
                       plan_qty="50", done_qty="50")
        body = self._get()
        s = body["summary"]
        self.assertEqual(s["related_total"], 3)
        self.assertEqual(s["pre_constraint_wip_count"], 1)
        self.assertEqual(s["running_count"], 1)
        self.assertEqual(s["completed_count"], 1)
        self.assertEqual(
            s["pre_constraint_wip_count"] + s["running_count"]
            + s["completed_count"], s["related_total"])
        # 只有排队那张 20/10=2h 计入；running 100 件 / done 50 件不混入
        self.assertEqual(s["pre_constraint_wip_hours"], 2.0)
        self.assertAlmostEqual(s["buffer_consumed"], round(2.0 / 12.0, 4))
        phases = {r["dispatch_no"]: r["phase"] for r in body["rows"]}
        self.assertEqual(phases, {"QA-M2B-W": "waiting",
                                  "QA-M2B-R": "running",
                                  "QA-M2B-D": "completed"})
        for r in body["rows"]:
            if r["phase"] == "completed":
                self.assertIs(r["in_pre_constraint_wip"], False)
                self.assertIs(r["included_in_consumption"], False)

    def test_uncomputable_wip_nullifies_total_and_consumption(self):
        self._primary()
        self._dispatch("QA-M2B-OK", plan_qty="10", done_qty="0")   # 1h
        self._dispatch("QA-M2B-ZERO", step=self.step_zero,
                       plan_qty="100", done_qty="0")
        body = self._get()
        s = body["summary"]
        self.assertEqual(s["pre_constraint_wip_count"], 2)
        self.assertEqual(s["computable_wip_count"], 1)
        self.assertEqual(s["uncomputable_wip_count"], 1)
        self.assertEqual(s["computable_wip_hours"], 1.0)
        self.assertIsNone(s["pre_constraint_wip_hours"],
                          "有不可算行时不得拿部分合计冒充总量")
        self.assertIsNone(s["buffer_consumed"])
        self.assertIsNone(s["color"])
        self.assertTrue(any("不按 0 计" in g for g in s["data_gaps"]))
        bad = next(r for r in body["rows"] if r["dispatch_no"] == "QA-M2B-ZERO")
        self.assertIsNone(bad["remaining_std_hours"])
        self.assertIsNone(bad["std_rate"])
        self.assertIs(bad["included_in_consumption"], False)
        self.assertIn("std_rate", bad["note"])

    def test_missing_step_is_uncomputable_not_zero(self):
        self._primary()
        self._dispatch("QA-M2B-NOSTEP", step=None, plan_qty="100", done_qty="0")
        body = self._get()
        s = body["summary"]
        self.assertEqual(s["uncomputable_wip_count"], 1)
        self.assertIsNone(s["pre_constraint_wip_hours"])
        self.assertIsNone(s["buffer_consumed"])
        self.assertIsNone(s["color"])
        row = body["rows"][0]
        self.assertIsNone(row["remaining_std_hours"])
        self.assertIn("缺工序", row["note"])

    def test_wait_duration_and_time_penetration_stay_null_with_gaps(self):
        self._primary()
        now = timezone.now()
        self._dispatch("QA-M2B-WAIT", plan_qty="24", done_qty="0",
                       actual_start=now, released_at=None)
        # 上面这张 actual_start 非空 → running；再造一张等待单
        self._dispatch("QA-M2B-WAIT2", plan_qty="24", done_qty="0")
        body = self._get()
        s = body["summary"]
        self.assertIsNone(s["wait_median_hours"])
        self.assertTrue(any("等待时长不可算" in g for g in s["data_gaps"]))
        self.assertTrue(any("时间缓冲穿透比" in g for g in s["data_gaps"]))
        for row in body["rows"]:
            self.assertIsNone(row["wait_hours"])

    def test_non_capacity_constraint_types_are_not_applicable_no_numbers(self):
        """feeding / policy / market：约束前缓冲是产能口径 → 直接不适用，无 rows/数字。"""
        cases = (
            (TocConstraintType.FEEDING, "投料"),
            (TocConstraintType.POLICY, "政策"),
            (TocConstraintType.MARKET, "市场"),
        )
        for i, (ctype, label) in enumerate(cases):
            with self.subTest(constraint_type=ctype):
                TocConstraint.objects.filter(is_primary=True).update(
                    is_primary=False)
                c = self._primary(constraint_type=ctype)
                # 即使挂着真实待开工派工单，也绝不计算/返回数字
                self._dispatch(f"QA-M2B-NC-{i}", plan_qty="24", done_qty="0")
                body = self._get()
                self.assertIs(body["available"], False)
                self.assertIn("非产能约束", body["reason"])
                self.assertIn("不适用", body["reason"])
                self.assertIn(label, body["reason"])
                # 仍回主约束档案信息（字段名 constraint，含 constraint_type）
                self.assertIsNotNone(body["constraint"])
                self.assertEqual(body["constraint"]["id"], c.id)
                self.assertEqual(body["constraint"]["constraint_type"], ctype)
                # 不回 rows / 任何计算数字
                self.assertEqual(body["rows"], [])
                s = body["summary"]
                self.assertIs(s["has_data"], False)
                for key in _NULL_COUNT_KEYS:
                    self.assertIsNone(s.get(key),
                                      f"非产能约束 {key} 必须是 null")
                self.assertIsNone(s["buffer_hours"])
                self.assertIsNone(s["computable_wip_hours"])
                self.assertTrue(any("不适用" in g for g in s["data_gaps"]))


class EvaluateRelatedBoundaryTests(SimpleTestCase):
    """纯函数：颜色复用 M2a 1/3 等分；守恒；null 语义。"""

    def _rows(self, wait_hours, uncomputable_hours=(), running=0, completed=0):
        rows = [{"phase": "waiting", "remaining_std_hours": h}
                for h in wait_hours]
        rows += [{"phase": "waiting", "remaining_std_hours": None}
                 for _ in uncomputable_hours]
        rows += [{"phase": "running", "remaining_std_hours": 99.0}
                 for _ in range(running)]
        rows += [{"phase": "completed", "remaining_std_hours": 99.0}
                 for _ in range(completed)]
        return rows

    def test_colors_equal_toc_buffer_classify_color(self):
        cases = (
            ([2.4], 12.0, 0.2, "green"),
            ([4.0], 12.0, 0.3333, "yellow"),   # 恰好 1/3 归黄
            ([8.0], 12.0, 0.6667, "yellow"),   # 2/3 以内黄
            ([8.4], 12.0, 0.7, "red"),
            ([12.0], 12.0, 1.0, "black"),
        )
        for hours, buffer_h, expected_consumed, expected_color in cases:
            with self.subTest(hours=hours, expected=expected_color):
                s = tcb.evaluate_related(
                    self._rows(hours), True, buffer_h,
                    "QA 测试对象", extra_gaps=None)
                self.assertEqual(s["buffer_consumed"], expected_consumed)
                self.assertEqual(s["color"], expected_color)
                self.assertEqual(
                    s["color"],
                    tb.classify_color(sum(hours) / buffer_h),
                    "颜色必须按未舍入比值复用 toc_buffer.classify_color")

    def test_no_waiting_is_a_real_zero_consumption_green(self):
        s = tcb.evaluate_related(self._rows([], running=2, completed=1),
                                 True, 12.0, "QA 测试对象")
        self.assertIs(s["has_data"], True)
        self.assertEqual(s["pre_constraint_wip_count"], 0)
        self.assertEqual(s["pre_constraint_wip_hours"], 0.0)
        self.assertEqual(s["buffer_consumed"], 0.0)
        self.assertEqual(s["color"], "green")
        self.assertEqual(s["running_count"], 2)
        self.assertEqual(s["completed_count"], 1)

    def test_unresolved_is_all_null_not_zero(self):
        s = tcb.evaluate_related([], False, 12.0, "QA 无法解析原因")
        self.assertIs(s["related_resolved"], False)
        self.assertIs(s["has_data"], False)
        for key in ("related_total", "pre_constraint_wip_count",
                    "running_count", "completed_count",
                    "pre_constraint_wip_hours", "buffer_consumed", "color"):
            self.assertIsNone(s[key])
        self.assertIn("QA 无法解析原因", s["data_gaps"])

    def test_no_rows_has_zero_counts_but_null_consumption(self):
        s = tcb.evaluate_related([], True, 12.0, "机台 QA-M")
        self.assertIs(s["has_data"], False)
        self.assertEqual(s["related_total"], 0)
        self.assertEqual(s["pre_constraint_wip_count"], 0)
        self.assertIsNone(s["pre_constraint_wip_hours"])
        self.assertIsNone(s["buffer_consumed"])
        self.assertIsNone(s["color"])

    def test_partial_uncomputable_never_uses_partial_total(self):
        s = tcb.evaluate_related(
            self._rows([1.0], uncomputable_hours=[None]), True, 12.0, "机台 X")
        self.assertEqual(s["pre_constraint_wip_count"], 2)
        self.assertEqual(s["computable_wip_count"], 1)
        self.assertEqual(s["uncomputable_wip_count"], 1)
        self.assertEqual(s["computable_wip_hours"], 1.0)
        self.assertIsNone(s["pre_constraint_wip_hours"])
        self.assertIsNone(s["buffer_consumed"])
        self.assertIsNone(s["color"])
        self.assertEqual(s["computable_wip_count"]
                         + s["uncomputable_wip_count"],
                         s["pre_constraint_wip_count"])


class RopeA2PlaceholderTests(M2bBase):
    def test_empty_state_placeholder_shape_and_no_numbers(self):
        for url in (A2_URL, A2_URL_NOSLASH):
            body = self._get_a2(url)
            self.assertIs(body["available"], False)
            self.assertIn("依赖 CCR 识别 + 每单 CCR 工时 + CCR 日历",
                          body["reason"])
            self.assertEqual(body["source"], "none")
            self.assertEqual(body["a_default"], 0.5)
            self.assertIsNone(body["result"])
            self.assertIn("PL 末端日", body["formula"])
            self.assertIn("投料日", body["formula"])
            self.assertIn("a×PB", body["formula"])
            keys = [item["key"] for item in body["required"]]
            self.assertEqual(keys, ["ccr_identification",
                                    "ccr_hours_per_order", "ccr_calendar"])
            self.assertTrue(all(item["present"] is False
                                for item in body["required"]))
            self.assertTrue(all(item["note"] for item in body["required"]))
            self.assertIsNone(body["primary_constraint"])
            # 不给任何结果日期字段
            for bad_key in ("pl_end_date", "release_date",
                            "promised_due_date", "due_date", "values"):
                self.assertNotIn(bad_key, body)
            self.assertTrue(body["as_of"])

    def test_required_notes_reflect_real_db_counts(self):
        body = self._get_a2()
        total = ProcessStep.objects.count()
        dm = ProcessStep.objects.filter(default_machine__isnull=False).count()
        note = body["required"][1]["note"]
        self.assertIn(f"ProcessStep 共 {total} 条", note)
        self.assertIn(f"default_machine 已填 {dm} 条", note)
        self.assertIn("不用 operation 或同车间派工单近似", note)

    def test_with_primary_still_unavailable_but_outputs_archived_params(self):
        c = self._primary(buffer_hours=Decimal("12"))
        body = self._get_a2()
        self.assertIs(body["available"], False)
        self.assertEqual(body["source"], "none")
        self.assertIsNone(body["result"])
        self.assertIsNotNone(body["primary_constraint"])
        self.assertEqual(body["primary_constraint"]["id"], c.id)
        self.assertEqual(body["primary_constraint"]["object_ref"], "QA-M-F1")
        self.assertEqual(body["primary_constraint"]["buffer_hours"], 12.0)
        self.assertEqual(body["parameters"]["a"], 0.5)
        self.assertIn("a 不是依赖点", body["parameters"]["a_basis"])
        req = {item["key"]: item for item in body["required"]}
        self.assertIs(req["ccr_identification"]["present"], True)
        self.assertIs(req["ccr_hours_per_order"]["present"], False)
        self.assertIs(req["ccr_calendar"]["present"], False)
        self.assertIn("依赖 CCR 识别 + 每单 CCR 工时 + CCR 日历", body["reason"])
        for bad_key in ("pl_end_date", "release_date", "promised_due_date"):
            self.assertNotIn(bad_key, body)

    def test_does_not_approximate_from_primary_constraint_operation_or_dispatches(self):
        self._primary()
        self._dispatch("QA-A2-D1", plan_qty="60", done_qty="0")
        body = self._get_a2()
        self.assertIs(body["available"], False)
        self.assertIsNone(body["result"])
        req = {item["key"]: item for item in body["required"]}
        self.assertIs(req["ccr_identification"]["present"], True)
        self.assertIs(req["ccr_hours_per_order"]["present"], False)
        self.assertIs(req["ccr_calendar"]["present"], False)
        # 不产出任何 PL/日期数值；required 里只有 count 类现状统计文本
        self.assertEqual(body["source"], "none")


class M2bScopeAndPermissionTests(M2bBase):
    def test_anonymous_denied_on_both_endpoints(self):
        self.client.logout()
        for url in (M2B_URL, A2_URL):
            r = self.client.get(url)
            self.assertIn(r.status_code, (401, 403), f"{url}: {r.status_code}")

    def test_readonly_role_can_read_both(self):
        self.client.force_login(self.guest)
        body = self._get(M2B_URL)
        self.assertIs(body["available"], False)
        self.assertIs(self._get_a2(A2_URL)["available"], False)

    def test_workshop_visibility_hides_other_workshops_primary(self):
        self._primary(workshop=BAG, object_ref="QA-M-B1")
        # flexo 用户看不到 bag 的主约束：available=false，不泄漏对象
        self.client.force_login(self.flexo_user)
        body = self._get()
        self.assertIs(body["available"], False)
        self.assertIsNone(body["constraint"])
        self.assertNotIn("QA-M-B1", str(body))
        a2 = self._get_a2()
        self.assertIs(a2["available"], False)
        self.assertIsNone(a2["primary_constraint"])
        self.assertNotIn("QA-M-B1", str(a2))
        # bag 用户能看到自己的主约束
        self.client.force_login(self.bag_user)
        body = self._get()
        self.assertIs(body["available"], True)
        self.assertEqual(body["constraint"]["workshop"], BAG)
        self.assertEqual(body["constraint"]["object_ref"], "QA-M-B1")
        a2 = self._get_a2()
        self.assertIs(a2["available"], False)
        self.assertEqual(a2["primary_constraint"]["workshop"], BAG)

    def test_explicit_invisible_workshop_returns_403_same_as_toc_buffer(self):
        self.client.force_login(self.flexo_user)
        for url in (M2B_URL, A2_URL):
            r = self.client.get(url + "?workshop=" + BAG)
            self.assertEqual(r.status_code, 403, r.content[:300])
            self.assertEqual(r.json()["code"], "workshop_not_visible")

    def test_explicit_workshop_filter_without_primary_there_is_available_false(self):
        self._primary(workshop=FLEXO, object_ref="QA-M-F1")
        body = self._get(M2B_URL + "?workshop=" + BAG)
        self.assertIs(body["available"], False)
        self.assertIn(BAG, body["reason"])
        self.assertIsNone(body["constraint"])
        a2 = self._get_a2(A2_URL + "?workshop=" + BAG)
        self.assertIs(a2["available"], False)
        self.assertIsNone(a2["primary_constraint"])
        self.assertIn("尚无主约束档案", " ".join(
            item["note"] for item in a2["required"]))

    def test_primary_constraint_not_mutated_by_read_endpoints(self):
        c = self._primary()
        before = TocConstraint.objects.filter(pk=c.pk).values().get()
        self._get(M2B_URL)
        self._get_a2(A2_URL)
        after = TocConstraint.objects.filter(pk=c.pk).values().get()
        self.assertEqual(before, after)

    def test_other_workshop_filter_for_visible_primary(self):
        self._primary(workshop=FLEXO, object_ref="QA-M-F1")
        # admin 可见全部；显式筛 flexo 能拿到主约束
        body = self._get(M2B_URL + "?workshop=" + FLEXO)
        self.assertIs(body["available"], True)
        self.assertEqual(body["meta"]["scope"]["workshop"], FLEXO)
        self.assertIs(body["meta"]["scope"]["is_filtered"], True)
        a2 = self._get_a2(A2_URL + "?workshop=" + FLEXO)
        self.assertIs(a2["available"], False)
        self.assertIsNotNone(a2["primary_constraint"])


class TocRopeA2ModuleTests(SimpleTestCase):
    """常量/公式锁：a=1/2 是固定约定，公式不得被改写成别的东西。"""

    def test_a_default_is_half_and_formula_mentions_overflow_rule(self):
        self.assertEqual(tra2.A_DEFAULT, 0.5)
        self.assertIn("PL 超限只改交期承诺", tra2.FORMULA)
        self.assertIn("(1−a)×PB", tra2.FORMULA)
        self.assertIn("PL 末端日 − a×PB", tra2.FORMULA)

    def test_m2b_formula_semantics_reused_not_pb(self):
        self.assertIn("约束前在制标准工时", tcb.M2B_FORMULA)
        self.assertIn("buffer_hours", tcb.M2B_FORMULA)
        self.assertIn("M2a", tcb.M2B_FORMULA)
