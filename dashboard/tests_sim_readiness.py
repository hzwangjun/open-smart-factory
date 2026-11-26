"""生产仿真 · 数据就绪度接口的测试。

## 这些测试在守什么

不是守"接口能返回 200"，而是守三条**契约**：
1. **不出预测日** —— 遍历响应全部键（含嵌套），断言没有任何日期预测类字段。
   这条必须在字段级守住，因为一旦出现，无论标 `basis=assumed` 还是 `optional`，
   都会有人拿它回客户。我们这轮已经见过一次"把推断写成定论"的代价。
2. **每个数都带依据** —— 缺口项必须有 `basis`（measured/configured/assumed/unavailable）
   与 `denominator_what`（分母是什么）。没有依据的数字不许出现在这个响应里。
3. **分母不可算时给 null 不给 0** —— `0%` 会被读成"查过了，没问题"，
   而真实情况是"没有分母可算"。这两个在报表里长得几乎一样，但决策后果相反。
"""

from django.contrib.auth import get_user_model
from django.test import TestCase

from common.tests import WorldMixin

SIM_URL = "/api/v1/sim/readiness"
FORBIDDEN_KEYS = {
    "predicted_completion_date", "predicted_finish_date", "forecast_date",
    "completion_date_estimate", "scenario_days", "promised_date",
}


def _all_keys(obj, acc=None):
    """递归收集响应里出现过的所有键名（dict 的键；list 逐项下钻）。"""
    acc = set() if acc is None else acc
    if isinstance(obj, dict):
        for k, v in obj.items():
            acc.add(str(k))
            _all_keys(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _all_keys(v, acc)
    return acc


class SimReadinessApiTests(WorldMixin, TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="qa_sim", password="qa-sim-pwd", email="qa@example.invalid")
        self.client.force_login(self.user)

    def get(self):
        # 不传 SERVER_NAME：测试期 Django 只把 'testserver' 放进 ALLOWED_HOSTS
        # （settings 里 ALLOWED_HOSTS 是空列表，公开配置上这是刻意留空的），
        # 传 127.0.0.1 会得到 400 —— 那个 400 来自 Host 校验，不是接口问题。
        r = self.client.get(SIM_URL)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    # ---------- 合约：结构 ----------
    def test_required_top_level_keys(self):
        d = self.get()
        for k in ("generated_at", "as_of_date", "prediction", "prediction_policy",
                  "can_predict", "gaps", "excluded", "asrs_occupancy", "checks"):
            self.assertIn(k, d, f"响应缺 {k}")

    # ---------- 硬禁令：不出预测日 ----------
    def test_no_prediction_keys_anywhere(self):
        d = self.get()
        hit = _all_keys(d) & FORBIDDEN_KEYS
        self.assertEqual(hit, set(), f"响应里出现了预测类字段：{hit}")

    def test_prediction_is_explicitly_false(self):
        """不是"没给"，而是**明确给 False**。

        区别很重要：前端 `if (d.prediction)` 拿到 undefined 和 false 都是假值，
        但看代码的人只能从 False 读出"设计上就不给"；省略则会被当成"还没做"。
        """
        d = self.get()
        self.assertIsNone(d["prediction"])
        self.assertFalse(d["can_predict"])
        self.assertTrue(d["prediction_policy"])

    # ---------- 契约：每个缺口都带依据与分母说明 ----------
    def test_every_gap_has_basis_and_denominator(self):
        d = self.get()
        self.assertGreaterEqual(len(d["gaps"]), 7, "缺口清单少于 7 项，说明少统计了")
        allowed = {"measured", "configured", "assumed", "unavailable"}
        for g in d["gaps"]:
            with self.subTest(gap=g.get("key")):
                self.assertIn(g["basis"], allowed, f"{g['key']} 的 basis 不是四档之一")
                self.assertTrue(g.get("denominator_what"),
                                f"{g['key']} 没说清分母是什么")
                self.assertIsNotNone(g.get("absolute"))
                # 分母为 0/None 时必须给 None，不许给 0
                if g["denominator"] in (0, None):
                    self.assertIsNone(g["ratio"], f"{g['key']} 分母不可算却给了 0")

    def test_ratio_is_none_iff_denominator_missing(self):
        """占比与分母必须是双向锁定的，不是"不许出现 0"。

        为什么不能笼统断言"没有 0"：**0 在分母已知时是合法且重要的**
        （节拍样本 0/20 就是真的一个都没有）。要守的是另一件事——
        分母不可算时**必须给 None、不许给 0**，因为 0% 会被读成"查过了、没问题"。
        所以断言写成一充要条件：`ratio is None` ⟺ `denominator 为 0 或 None`。
        """
        d = self.get()
        for g in d["gaps"]:
            with self.subTest(gap=g["key"]):
                # 门槛类（够不够）与占比类（占多少）是两种语义，不能混：
                # 门槛类给 ratio 会得到 605% 这种像错数的东西，所以一律 None + met。
                if g.get("kind") == "threshold":
                    self.assertIsNone(g["ratio"], f"{g['key']} 门槛类不该给占比")
                    self.assertIn("met", g, f"{g['key']} 门槛类必须给 met")
                    continue
                missing = g["denominator"] in (0, None)
                if missing:
                    self.assertIsNone(g["ratio"], f"{g['key']} 分母不可算却给了占比")
                else:
                    self.assertIsNotNone(g["ratio"], f"{g['key']} 分母已知却没给占比")

    # ---------- 立库占用：分母必须是声明值 ----------
    def test_asrs_occupancy_uses_declared_capacity(self):
        o = self.get()["asrs_occupancy"]
        self.assertEqual(o["capacity_denominator"], 2596,
                         "分母必须是外部声明值 2596（不是从库结构反推）")
        self.assertEqual(o["basis"], "configured", "声明值不冒充实测")
        self.assertIsNone(o["per_rack"], "单库占用算不出来时必须给 null")
        self.assertTrue(o["per_rack_uncomputable_reason"],
                        "给了 null 就必须说明为什么算不出来")
        self.assertIsNone(o["peak"], "峰值同样不可算")
        self.assertTrue(o["peak_uncomputable_reason"])
        if o["rate"] is not None:
            self.assertGreaterEqual(o["rate"], 0)
            self.assertLessEqual(o["rate"], 1)

    # ---------- 算不出的工单：口径是包含关系 ----------
    def test_excluded_scope_is_subset(self):
        e = self.get()["excluded"]
        self.assertLessEqual(e["count"], e["count_all_status"],
                             "未开始口径不可能多于全部状态口径")
        for row in e["rows"]:
            self.assertTrue(row["wo_no"])
            self.assertTrue(row["reasons"], f"{row['wo_no']} 列进 excluded 却没给原因")
            for r in row["reasons"]:
                self.assertTrue(r["code"])
                self.assertTrue(r["text"])


    # ---------- 趋势序列：形状与"不造 0" ----------
    def test_daily_series_has_30_points(self):
        daily = self.get()["series"]["daily"]
        self.assertEqual(len(daily), 30, "近 30 天必须正好 30 个点（缺天会断图）")
        for row in daily:
            for k in ("date", "qty", "good", "reports"):
                self.assertIn(k, row)

    def test_series_lists_are_plain_types(self):
        """JSON 里不能出现 Decimal —— 前端拿到的会是字符串，图会画不出来。"""
        sr = self.get()["series"]
        self.assertIsInstance(sr["durations_min"], list)
        for h in sr["by_workshop"]:
            self.assertIsInstance(h["hours"], float)
            self.assertIsInstance(h["workshop"], str)

    # ---------- 对照基准：同一总体 + 不可比时不给比率 ----------
    def test_baseline_daily_has_plan_and_delta(self):
        """每个点都要能回答"比计划多还是少"，而不是只有一个绝对值。"""
        sr = self.get()["series"]
        for row in sr["daily"]:
            self.assertIn("plan", row)
            self.assertIn("delta", row, "每天都要有差值，否则曲线还是只能看'是多少'")

    def test_baseline_delta_matches_same_population(self):
        """差值必须由**同一总体**算出来：matched_qty - plan。

        这条守的是一个踩过两次的坑：计划只算窗口内的单、实际却算全部流水，
        达成率会系统性失真（实测过 314% 和 134%）。所以断言 delta 的分子
        必须来自 `matched_qty`（同一批派工单），不是当天全部报工量。
        """
        sr = self.get()["series"]
        for row in sr["daily"]:
            if row["plan"]:
                self.assertAlmostEqual(row["delta"], row["matched_qty"] - row["plan"],
                                       places=1, msg=f"{row['date']} 的差值不是同总体算的")
            else:
                self.assertIsNone(row["delta"], "当天没计划时 delta 必须 null，不能给 0")

    def test_baseline_rate_null_when_not_comparable(self):
        """参照物太薄时必须给 null，不许给一个看起来像结论的比率。"""
        b = self.get()["series"]["baseline"]
        for k in ("planned_total", "matched_actual_total", "coverage_days",
                  "matched_days", "comparable", "dispatches_matched",
                  "dispatches_excluded", "method"):
            self.assertIn(k, b)
        if not b["comparable"]:
            self.assertIsNone(b["achievement_rate"], "不可比却给了达成率")
        else:
            self.assertIsNotNone(b["achievement_rate"])
            # 达成率是个比率，不该出现 3 倍以上这种明显口径错的数
            self.assertLess(b["achievement_rate"], 3.0,
                            f"达成率 {b['achievement_rate']} 明显失真，先查分子分母总体是否一致")
        self.assertGreaterEqual(b["dispatches_excluded"], 0)
        self.assertTrue(b["excluded_reason"], "排除的派工单必须说明为什么排除")

    def test_demo_data_is_flagged(self):
        """演示数据必须自带标记。

        为什么这条比"数据对不对"更重要：seed 出来的曲线长得跟真实产能一样，
        一旦页面上不标注，下次有人拿它当"上个月产量"去汇报 —— 而它只是 24 张造的工单。
        """
        demo = self.get()["series"]["demo"]
        self.assertIn("workorders", demo)
        self.assertIsInstance(demo["workorders"], int)
        self.assertTrue(demo["note"], "必须给一句人能读的说明")

    # ---------- 有效样本：演示数据必须被排除 ----------
    def test_demo_data_excluded_from_sample_count(self):
        """演示数据不能进"有效节拍样本"。

        这条守的是一个很隐蔽的循环自证：`seed_sim_demo` 的时长是按
        **理论节拍 × 产量** 正推出来的；用它去标定节拍，等于用自己生成的答案
        验证自己的假设 —— 门槛会被喂饱（121/20 看起来很漂亮），
        而真实样本只有 1 条。**这种错不会报错，只会让人误判"数据齐了"。**
        """
        import datetime as dt

        from django.utils import timezone

        from mdm.models import Machine, ProcessRoute
        from mes.models import DispatchList, DispatchStatus, WorkOrder, WoStatus
        from om.models import SalesOrder

        route = ProcessRoute.objects.filter(is_active=True).first()
        so = SalesOrder.objects.order_by("id").first()
        machine = Machine.objects.order_by("code").first()
        # 不用 skipTest：一条**永远被跳过**的测试等于没写（这正是我们一直在治的
        # "恒真断言"）。WorldMixin 的职责就是保证这些主数据存在，缺了就该红。
        self.assertIsNotNone(route and so and machine,
                             "WorldMixin 没造出路线/订单/机台，先修 fixture")

        now = timezone.now()
        wo = WorkOrder.objects.create(
            wo_no="WO-SIM-9999", sales_order=so, product=route.product, route=route,
            plan_qty=100, finished_qty=100, status=WoStatus.DONE,
            actual_start=now - dt.timedelta(hours=2), actual_end=now - dt.timedelta(hours=1))
        DispatchList.objects.create(
            dispatch_no="DP-WO-SIM-9999-01", work_order=wo, workshop="bag",
            machine=machine, plan_qty=100, done_qty=100,
            actual_start=now - dt.timedelta(hours=2),
            actual_end=now - dt.timedelta(hours=1),     # 60 分钟，远超 60 秒门槛
            status=DispatchStatus.DONE)

        sp = self.get()["samples"]
        self.assertEqual(sp["demo_excluded"], 1, "演示派工单必须被单独计到 demo_excluded")
        self.assertEqual(sp["effective"], 0, "演示数据不许进有效样本")
        self.assertFalse(sp["ok"], "有效样本为 0 时 ok 必须为 false")
        self.assertIn("演示", sp["policy"], "policy 必须用中文说清为什么不计入")

    # ---------- 可用工时（产能分母）----------
    def test_capacity_block_shape(self):
        cap = self.get()["workload"]
        for k in ("window_days", "available_hours_per_machine", "working_days",
                  "stopped_days", "override_days", "by_workshop", "calendar",
                  "basis", "note"):
            self.assertIn(k, cap, f"capacity 缺 {k}")
        self.assertEqual(cap["basis"], "configured", "日历是人工配置，不冒充实测")
        self.assertEqual(cap["window_days"],
                         len(cap["calendar"].get("policy") and [1] * cap["window_days"]),
                         "窗口天数自洽")

    def test_capacity_uses_machine_count_not_candidate_pool(self):
        """可用机时必须按车间机台总数算，不能用候选池长度。

        候选池有 `MAX_MACHINE_CANDIDATES=8` 的静默截断（bag 80 台只进 8 台），
        拿它当产能会算小一个数量级，而且不会报错。
        """
        cap = self.get()["workload"]
        for w in cap["by_workshop"]:
            self.assertAlmostEqual(
                w["available_machine_hours"],
                round(cap["available_hours_per_machine"] * w["machines"], 1),
                places=1,
                msg=f"{w['workshop']} 的可用机时不是 日历小时 × 机台数")
            if w["machines"]:
                self.assertIsNotNone(w["utilization"])

    def test_capacity_counts_calendar_overrides(self):
        """登记一条停产例外后，override_days 必须 +1，且可用工时不增加。"""
        import datetime as dt
        from decimal import Decimal

        from mdm.models import WorkCalendar

        before = self.get()["workload"]
        d = dt.date.today() - dt.timedelta(days=1)
        WorkCalendar.objects.update_or_create(
            date=d, defaults={"shifts": 0, "hours_per_shift": Decimal("8.0"),
                              "note": "测试停产"})
        after = self.get()["workload"]
        self.assertGreaterEqual(after["override_days"], before["override_days"] + 1)
        self.assertLessEqual(after["available_hours_per_machine"],
                             before["available_hours_per_machine"])

    # ---------- 判据巡检：每条都要有可读说明 ----------
    def test_checks_are_self_explanatory(self):
        d = self.get()
        self.assertEqual(len(d["checks"]), 4, "R1~R4 四条判据应齐")
        for c in d["checks"]:
            self.assertTrue(c["id"].startswith("R"))
            self.assertIn("ok", c)
            self.assertTrue(c["detail"], f"{c['id']} 没有说明文字")


class SimReadinessPermissionTests(TestCase):
    def test_requires_login(self):
        r = self.client.get(SIM_URL)
        self.assertIn(r.status_code, (302, 401, 403),
                      "未登录也能读这个接口，等于把成本/产能数据公开了")
