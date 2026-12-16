"""TOC 绳 A1 · 交期锚放行（`mes/toc_rope.py` + `DispatchList.assign()`）守卫。

锁住规划 `docs/toc_product_roadmap.md` §3 M3 / §9.5 / §9.6 与首版「只提示不硬拦」：

1. 放行日 = 承诺交期（交付日期当日结束）− PB；早于放行日才提示（差 1 秒也算早）；
2. 晚于 / 等于放行日不提示；
3. PB 来源优先级：路线参数 → 全局默认 → 无；**无 PB 参数时 pb_missing，
   不提示也不拦，不编阈值**；
4. 首版提示不硬拦：assign 仍写 `released_at`、仍返回 200、状态仍变 assigned；
5. assign() 现有调用者（报工自动补齐等）不受影响：assign() 返回仍为 None、不抛新异常；
6. 响应字段 `rope_a1` 与只读预检端点共用同一份计算；非 assign 动作不带该键；
7. 与 `dashboard.toc_buffer.due_at_for` 的承诺交期口径对拍（两处实现必须一致）；
8. 表约束：全局默认至多一条、PB 必须为正、路线/全局标志与 route 一致。
"""

from decimal import Decimal
from types import SimpleNamespace
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from common.tests import FLEXO, WorldMixin, make_user, make_work_order
from mes import toc_rope
from mes.models import (DispatchList, DispatchStatus, TocPbParameter,
                        TocPbSource, TocRopeWarning)
from mdm.models import ProcessRoute


class RopeA1TestBase(WorldMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # WorldMixin 用字符串建订单；从库里刷新一次拿到真正的 date，
        # 否则内存里的 sales_order.delivery_date 还是 str（真实请求都从库里读）。
        cls.order_flexo.refresh_from_db()
        cls.order_bag.refresh_from_db()
        cls.order_shared.refresh_from_db()
        cls.wo = make_work_order(cls.order_flexo, FLEXO, plan_qty="100",
                                 with_dispatch=False, route=cls.route)
        cls.wo_no_route = make_work_order(
            cls.order_flexo, FLEXO, plan_qty="100", with_dispatch=False,
            wo_no="QA-WO-ROPE-NOROUTE", route=None)

    def _route_param(self, pb_hours="12", route=None):
        return TocPbParameter.objects.create(
            route=route or self.route, pb_hours=Decimal(str(pb_hours)),
            source=TocPbSource.MANUAL, remark="QA 绳 A1 路线参数")

    def _global_param(self, pb_hours="48"):
        return TocPbParameter.objects.create(
            is_global=True, pb_hours=Decimal(str(pb_hours)),
            source=TocPbSource.GLOBAL_DEFAULT, remark="QA 绳 A1 全局参数")

    def _dispatch(self, no, work_order=None, status=DispatchStatus.PENDING,
                  released_at=None):
        return DispatchList.objects.create(
            dispatch_no=no, work_order=work_order or self.wo,
            workshop=FLEXO, machine=self.m_flexo, plan_qty=Decimal("10"),
            status=status, released_at=released_at)

    def _earliest(self, pb_hours, work_order=None):
        order = (work_order or self.wo).sales_order
        return (toc_rope.due_at_for(order.delivery_date)
                - timedelta(hours=float(pb_hours)))

    def _login(self, name="qa_rope_assigner"):
        from dashboard.roles import sync_roles

        sync_roles()
        user = make_user(name, role="车间主任", workshops=(FLEXO,))
        self.client.force_login(user)
        return user


class RopeA1EvaluateTests(RopeA1TestBase):
    def test_one_second_early_is_early_but_not_warned(self):
        """差 1 秒（≈0% PB）仍是 early，但 20% 阈值内不提示。"""
        self._route_param("12")
        d = self._dispatch("QA-ROPE-EARLY1S")
        earliest = self._earliest("12")
        out = toc_rope.evaluate_dispatch(d, release_at=earliest - timedelta(seconds=1))
        self.assertEqual(out["status"], "early_release")
        self.assertTrue(out["early"])
        self.assertIsNone(out["warning"], "20% 以内不提示")
        self.assertEqual(out["note"],
                         "早于放行日，但提前量未超过 PB 的 20%，不提示。"
                         "提示阈：提前量 > PB 的 20%。")
        self.assertEqual(out["pb_source"], "route")
        self.assertEqual(out["pb_hours"], 12.0)
        self.assertEqual(out["earliest_release_at"], toc_rope._iso(earliest))
        self.assertFalse(out["enforced"])
        self.assertEqual(out["policy"], "warn_only")
        self.assertEqual(out["warning_threshold_ratio"], 0.2)

    def _at_ratio(self, ratio, no):
        self._route_param("12")
        d = self._dispatch(no)
        earliest = self._earliest("12")
        early = timedelta(hours=12 * ratio)
        out = toc_rope.evaluate_dispatch(d, release_at=earliest - early)
        return out

    def test_19_9_percent_early_not_warned(self):
        out = self._at_ratio(0.199, "QA-ROPE-19P9")
        self.assertTrue(out["early"])
        self.assertEqual(out["status"], "early_release")
        self.assertAlmostEqual(out["early_ratio_of_pb"], 0.199, places=4)
        self.assertIsNone(out["warning"])
        self.assertIn("提示阈：提前量 > PB 的 20%", out["note"])

    def test_exact_20_percent_early_not_warned(self):
        """阈值是严格 > 20%：恰好 20% 不提示。"""
        out = self._at_ratio(0.2, "QA-ROPE-20P0")
        self.assertTrue(out["early"])
        self.assertAlmostEqual(out["early_ratio_of_pb"], 0.2, places=4)
        self.assertIsNone(out["warning"])

    def test_20_1_percent_early_warns(self):
        out = self._at_ratio(0.201, "QA-ROPE-20P1")
        self.assertTrue(out["early"])
        self.assertAlmostEqual(out["early_ratio_of_pb"], 0.201, places=4)
        self.assertTrue(out["warning"], "超过 PB 的 20% 必须提示")
        self.assertIn("提前放行会把缓冲变成在制", out["warning"])
        self.assertIn("提示阈：提前量 > PB 的 20%", out["note"])

    def test_exact_release_time_not_early(self):
        self._route_param("12")
        d = self._dispatch("QA-ROPE-EQ")
        earliest = self._earliest("12")
        out = toc_rope.evaluate_dispatch(d, release_at=earliest)
        self.assertEqual(out["status"], "not_early")
        self.assertFalse(out["early"])
        self.assertIsNone(out["warning"])
        self.assertIn("提示阈：提前量 > PB 的 20%", out["note"])

    def test_one_second_late_not_early(self):
        self._route_param("12")
        d = self._dispatch("QA-ROPE-LATE1S")
        earliest = self._earliest("12")
        out = toc_rope.evaluate_dispatch(d, release_at=earliest + timedelta(seconds=1))
        self.assertEqual(out["status"], "not_early")
        self.assertIsNone(out["warning"])

    def test_no_pb_is_pb_missing_and_silent(self):
        """表里没数据 = 没配 PB：不提示、不拦、不编阈值。"""
        d = self._dispatch("QA-ROPE-NOPB")
        out = toc_rope.evaluate_dispatch(d, release_at=timezone.now())
        self.assertEqual(out["status"], "pb_missing")
        self.assertFalse(out["early"])
        self.assertIsNone(out["warning"])
        self.assertIsNone(out["pb_hours"])
        self.assertIsNone(out["pb_source"])
        self.assertIsNone(out["earliest_release_at"])
        self.assertFalse(out["enforced"])
        self.assertTrue(out["note"])

    def test_global_fallback_when_route_has_no_param(self):
        self._global_param("48")
        earliest = self._earliest("48")
        for no, wo in (("QA-ROPE-GLOBAL-ROUTE", self.wo),
                       ("QA-ROPE-GLOBAL-NOROUTE", self.wo_no_route)):
            d = self._dispatch(no, work_order=wo)
            out = toc_rope.evaluate_dispatch(d, release_at=earliest - timedelta(minutes=1))
            self.assertEqual(out["pb_source"], "global", no)
            self.assertEqual(out["pb_hours"], 48.0, no)
            self.assertEqual(out["status"], "early_release", no)

    def test_route_param_overrides_global(self):
        self._route_param("12")
        self._global_param("48")
        d = self._dispatch("QA-ROPE-ROUTE-WINS")
        earliest = self._earliest("12")
        out = toc_rope.evaluate_dispatch(d, release_at=earliest - timedelta(seconds=1))
        self.assertEqual(out["pb_source"], "route")
        self.assertEqual(out["pb_hours"], 12.0)
        self.assertEqual(out["earliest_release_at"], toc_rope._iso(earliest))

    def test_other_route_does_not_use_this_routes_param(self):
        other = ProcessRoute.objects.create(
            code="QA-R-ROPE-OTHER", name="QA 另一路线", product=self.p_bag)
        self._route_param("12", route=other)
        d = self._dispatch("QA-ROPE-OTHER-ROUTE")
        out = toc_rope.evaluate_dispatch(d, release_at=timezone.now())
        self.assertEqual(out["status"], "pb_missing")
        self.assertIsNone(out["warning"])

    def test_missing_due_date_is_no_due_date(self):
        self._route_param("12")
        fake = SimpleNamespace(
            released_at=None,
            work_order=SimpleNamespace(
                route_id=None,
                sales_order=SimpleNamespace(delivery_date=None)))
        out = toc_rope.evaluate_dispatch(fake, release_at=timezone.now())
        self.assertEqual(out["status"], "no_due_date")
        self.assertIsNone(out["warning"])

    def test_iso_string_due_date_is_tolerated(self):
        """内存里未回库的订单可能是 ISO 字符串（测试夹具/部分写路径）——
        归一成日期，不能在 assign() 里抛 AttributeError。"""
        self._route_param("12")
        fake = SimpleNamespace(
            released_at=None,
            work_order=SimpleNamespace(
                route_id=self.route.pk,
                sales_order=SimpleNamespace(delivery_date="2030-01-01")))
        due_date = toc_rope._coerce_due_date("2030-01-01")
        out = toc_rope.evaluate_dispatch(
            fake, release_at=toc_rope.due_at_for(due_date))
        self.assertEqual(out["status"], "not_early")
        self.assertEqual(out["due_date"], due_date.isoformat())

    def test_due_at_parity_with_toc_buffer(self):
        from dashboard.toc_buffer import due_at_for as buffer_due_at

        for due in (self.order_flexo.delivery_date,
                    timezone.localdate() + timedelta(days=3)):
            self.assertEqual(toc_rope.due_at_for(due), buffer_due_at(due))

    def test_constraints_guard_global_and_positive_pb(self):
        self._global_param("48")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TocPbParameter.objects.create(
                    is_global=True, pb_hours=Decimal("24"))
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TocPbParameter.objects.create(
                    is_global=True, pb_hours=Decimal("48"),
                    route=None)
        # pb<=0 被数据库约束拒绝
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TocPbParameter.objects.create(
                    route=self.route, pb_hours=Decimal("0"))
        # is_global=True 却挂路线 → 拒绝
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TocPbParameter.objects.create(
                    is_global=True, route=self.route, pb_hours=Decimal("10"))


class RopeA1AssignApiTests(RopeA1TestBase):
    def test_assign_early_warns_but_does_not_block(self):
        self._route_param("24")
        d = self._dispatch("QA-ROPE-API-EARLY")
        self._login("qa_rope_early")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/assign/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertIsNotNone(body["released_at"], "提示不硬拦：放行时刻照常写")
        self.assertEqual(body["status"], DispatchStatus.ASSIGNED)
        rope = body["rope_a1"]
        self.assertEqual(rope["status"], "early_release")
        self.assertTrue(rope["warning"])
        self.assertFalse(rope["enforced"])
        self.assertEqual(rope["policy"], "warn_only")
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.ASSIGNED)
        self.assertIsNotNone(d.released_at)

    def test_assign_no_pb_is_silent_and_still_succeeds(self):
        d = self._dispatch("QA-ROPE-API-NOPB")
        self._login("qa_rope_nopb")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/assign/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertIsNotNone(body["released_at"])
        rope = body["rope_a1"]
        self.assertEqual(rope["status"], "pb_missing")
        self.assertIsNone(rope["warning"])
        self.assertIsNone(rope["pb_hours"])
        self.assertFalse(rope["early"])

    def test_assign_not_early_via_global_fallback(self):
        self._global_param("100000")
        d = self._dispatch("QA-ROPE-API-NOTEARY")
        self._login("qa_rope_noteary")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/assign/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        rope = r.json()["rope_a1"]
        self.assertEqual(rope["status"], "not_early")
        self.assertEqual(rope["pb_source"], "global")
        self.assertIsNone(rope["warning"])

    def test_preview_endpoint_reads_same_calculation_and_writes_nothing(self):
        self._route_param("24")
        d = self._dispatch("QA-ROPE-API-PREVIEW")
        self._login("qa_rope_preview")
        r = self.client.get(f"/api/v1/mes/dispatches/{d.pk}/rope-a1/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(body["status"], "early_release")
        self.assertTrue(body["warning"])
        self.assertEqual(body["evaluated_on"], "current_time_preview")
        d.refresh_from_db()
        self.assertIsNone(d.released_at, "预检只读，不得写放行时刻")
        self.assertEqual(d.status, DispatchStatus.PENDING)

    def test_assign_model_still_returns_none_and_report_autofill_works(self):
        self._route_param("24")
        d = self._dispatch("QA-ROPE-MODEL-REPORT")
        self.assertIs(d.report(1), d, "报工返回语义不变")
        self.assertEqual(d.status, DispatchStatus.RUNNING)
        self.assertIsNotNone(d.released_at, "报工自动补齐同样写入放行时刻")
        self.assertEqual(d.done_qty, 1)

        d2 = self._dispatch("QA-ROPE-MODEL-ASSIGN")
        self.assertIsNone(d2.assign(), "assign() 返回仍为 None（现有调用者兼容）")
        self.assertIsNotNone(d2.released_at)

    def test_non_assign_transition_has_no_rope_key(self):
        self._route_param("24")
        d = self._dispatch("QA-ROPE-API-CLAIM")
        d.assign()
        d.save()
        self._login("qa_rope_claim")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/claim/",
                             {"operator_name": "QA 操作工"})
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertNotIn("rope_a1", r.json())


# ==================== 绳 A1 提前放行记录落库（TocRopeWarning） ====================
class RopeWarningPersistenceTests(RopeA1TestBase):
    """锁规划 §3 M3「提前量 > PB 的 20% 时提示」的留痕口径：

    1. 确认派工（assign）超过 20% 且 warning 非空 → 落一条 TocRopeWarning，
       字段与当次响应 rope_a1 对齐，created_by = 操作人；
    2. ≤ 20%、未提前、pb_missing 都不落库（不提示就不记，不编数据）；
    3. 不拦派工：有 warning 也照常 200 + 状态 assigned + released_at 非空；
    4. 同一次 assign 只记一条；重复 assign（已派工 → 400）不记；
       非 assign 动作（claim）不记；
    5. 只读列表 GET /api/v1/mes/toc-rope-warnings/：按车间范围过滤，
       ?workshop= 不可见 → 403 workshop_not_visible；空态 0 条。
    """

    URL = "/api/v1/mes/toc-rope-warnings/"

    def _assign_via_api(self, d, user=None):
        if user is not None:
            self.client.force_login(user)
        return self.client.post(f"/api/v1/mes/dispatches/{d.pk}/assign/")

    def test_over_20pct_assign_persists_one_warning_matching_response(self):
        from django.utils.dateparse import parse_datetime

        self._route_param("24")
        d = self._dispatch("QA-RW-OVER20")
        user = self._login("qa_rw_over20")
        r = self._assign_via_api(d)
        self.assertEqual(r.status_code, 200, r.content[:400])
        rope = r.json()["rope_a1"]
        self.assertEqual(rope["status"], "early_release")
        self.assertTrue(rope["warning"])

        self.assertEqual(TocRopeWarning.objects.count(), 1, "同一次 assign 只记一条")
        w = TocRopeWarning.objects.get()
        d.refresh_from_db()
        self.assertEqual(w.dispatch_id, d.pk)
        self.assertEqual(w.event_type, "assign")
        self.assertEqual(w.released_at, d.released_at)
        self.assertEqual(w.earliest_release_at,
                         parse_datetime(rope["earliest_release_at"]))
        self.assertEqual(float(w.pb_hours), rope["pb_hours"])
        self.assertEqual(float(w.early_hours), rope["early_hours"])
        self.assertEqual(float(w.early_ratio_of_pb), rope["early_ratio_of_pb"])
        self.assertGreater(float(w.early_ratio_of_pb), 0.2)
        self.assertEqual(w.warning_text, rope["warning"])
        self.assertIn("提前放行会把缓冲变成在制", w.warning_text)
        self.assertEqual(w.created_by_id, user.pk)
        self.assertIsNotNone(w.created_at)
        # 只记录，不拦派工
        self.assertEqual(d.status, DispatchStatus.ASSIGNED)
        self.assertIsNotNone(d.released_at)

    def test_within_20pct_early_is_not_persisted(self):
        """早于放行日但提前量 ≤ PB 的 20%：状态仍 early_release，但不记。"""
        due_at = toc_rope.due_at_for(self.order_flexo.delivery_date)
        now = timezone.now()
        # ratio = (due_at - now)/PB - 1 = 0.10 → PB = (due_at - now) / 1.10
        pb = (due_at - now).total_seconds() / 3600.0 / 1.10
        self._route_param(f"{pb:.2f}")
        d = self._dispatch("QA-RW-WITHIN20")
        self._login("qa_rw_within20")
        preview = toc_rope.evaluate_dispatch(d, release_at=timezone.now())
        self.assertEqual(preview["status"], "early_release")
        self.assertIsNone(preview["warning"], "10% 提前量不应触发提示")

        r = self._assign_via_api(d)
        self.assertEqual(r.status_code, 200, r.content[:400])
        rope = r.json()["rope_a1"]
        self.assertEqual(rope["status"], "early_release")
        self.assertIsNone(rope["warning"])
        self.assertEqual(TocRopeWarning.objects.count(), 0)

    def test_not_early_and_pb_missing_are_not_persisted(self):
        # 未提前：PB 大到放行日早于当前时刻
        due_at = toc_rope.due_at_for(self.order_flexo.delivery_date)
        pb = (due_at - timezone.now()).total_seconds() / 3600.0 + 100
        self._route_param(f"{pb:.2f}")
        d = self._dispatch("QA-RW-NOTEARY")
        self._login("qa_rw_noteary")
        r = self._assign_via_api(d)
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(r.json()["rope_a1"]["status"], "not_early")
        self.assertIsNone(r.json()["rope_a1"]["warning"])
        self.assertEqual(TocRopeWarning.objects.count(), 0)

        # pb_missing：另一张新派工单（无 PB 参数 —— 删掉上一条参数模拟未配置）
        TocPbParameter.objects.all().delete()
        d2 = self._dispatch("QA-RW-NOPB")
        r2 = self._assign_via_api(d2)
        self.assertEqual(r2.status_code, 200, r2.content[:400])
        self.assertEqual(r2.json()["rope_a1"]["status"], "pb_missing")
        self.assertEqual(TocRopeWarning.objects.count(), 0)

    def test_repeat_assign_failure_and_other_transition_record_nothing_extra(self):
        self._route_param("24")
        user = self._login("qa_rw_repeat")
        d = self._dispatch("QA-RW-REPEAT")
        first = self._assign_via_api(d)
        self.assertEqual(first.status_code, 200, first.content[:400])
        self.assertEqual(TocRopeWarning.objects.count(), 1)

        # 重复 assign（已派工 → 400）：失败分支不记第二条
        second = self._assign_via_api(d)
        self.assertEqual(second.status_code, 400, second.content[:300])
        self.assertEqual(TocRopeWarning.objects.count(), 1)

        # 非 assign 动作（claim）不产生记录（直接模型 assign 的另一张单）
        d2 = self._dispatch("QA-RW-CLAIM")
        d2.assign()
        d2.save()
        self.client.force_login(user)
        r = self.client.post(f"/api/v1/mes/dispatches/{d2.pk}/claim/",
                             {"operator_name": "QA 操作工"})
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(TocRopeWarning.objects.count(), 1,
                         "claim 不是放行事件，不新增提前放行记录")

    def test_list_endpoint_scoped_by_workshop_and_empty_state(self):
        from common.tests import make_user, make_work_order
        from dashboard.roles import sync_roles

        sync_roles()
        self._route_param("24")
        # 空态：还没人提前放行 → 0 条，不是编造
        flexo_user = make_user("qa_rw_flexo_view", role="车间主任",
                               workshops=(FLEXO,))
        self.client.force_login(flexo_user)
        empty = self.client.get(self.URL)
        self.assertEqual(empty.status_code, 200, empty.content[:300])
        self.assertEqual(empty.json()["count"], 0)
        self.assertEqual(empty.json()["results"], [])

        # 造两条提前放行记录：FLEXO 一条 + BAG 一条
        d_flexo = self._dispatch("QA-RW-LIST-FLEXO")
        self.assertEqual(self._assign_via_api(d_flexo).status_code, 200)
        bag_wo = make_work_order(
            self.order_bag, "bag", plan_qty="100", with_dispatch=False,
            wo_no="QA-WO-ROPE-RW-BAG2", route=self.route)
        d_bag = DispatchList.objects.create(
            dispatch_no="QA-RW-LIST-BAG", work_order=bag_wo, workshop="bag",
            machine=self.m_bag, plan_qty=Decimal("10"),
            status=DispatchStatus.PENDING)
        admin = make_user("qa_rw_admin_op", superuser=True)
        self.assertEqual(self._assign_via_api(d_bag, admin).status_code, 200)
        self.assertEqual(TocRopeWarning.objects.count(), 2)

        # 车间主任只看到本车间（FLEXO），看不到 BAG
        self.client.force_login(flexo_user)
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["count"], 1)
        row = body["results"][0]
        self.assertEqual(row["dispatch_no"], "QA-RW-LIST-FLEXO")
        self.assertEqual(row["workshop"], FLEXO)
        self.assertEqual(row["event_type"], "assign")
        self.assertEqual(row["event_type_display"], "确认派工")
        self.assertIn("提前放行", row["warning_text"])
        self.assertEqual(row["created_by_name"], flexo_user.username)
        self.assertIsNotNone(row["earliest_release_at"])
        # 显式过滤自己车间 → 200 同一结果
        r_own = self.client.get(self.URL, {"workshop": FLEXO})
        self.assertEqual(r_own.status_code, 200)
        self.assertEqual(r_own.json()["count"], 1)
        # 过滤不可见车间 → 403（不是空集）
        forbidden = self.client.get(self.URL, {"workshop": "bag"})
        self.assertEqual(forbidden.status_code, 403, forbidden.content[:300])
        self.assertEqual(forbidden.json()["code"], "workshop_not_visible")

        # 管理层（超管）看到全量；可按车间过滤
        self.client.force_login(admin)
        all_rows = self.client.get(self.URL).json()
        self.assertEqual(all_rows["count"], 2)
        self.assertEqual({x["workshop"] for x in all_rows["results"]},
                         {FLEXO, "bag"})
        only_bag = self.client.get(self.URL, {"workshop": "bag"}).json()
        self.assertEqual(only_bag["count"], 1)
        self.assertEqual(only_bag["results"][0]["dispatch_no"],
                         "QA-RW-LIST-BAG")

        # 只读角色可读（沿用现有读权限；DenyReadonlyRoleWrites 只拦写）
        guest = make_user("qa_rw_guest", role="只读访客")
        self.client.force_login(guest)
        self.assertEqual(self.client.get(self.URL).status_code, 200)
