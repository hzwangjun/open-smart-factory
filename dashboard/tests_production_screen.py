"""生产大屏接口（`production-screen`）的口径回归。

四条用例对应契约里**最容易安静出错**的四处：
  1. KP-T1：末道判定必须与 `counts_for_wo` 一致，且 `step IS NULL` 的派工单要算入
  2. KP-T5/T6：`RATE=0` 的工序**不能**成瓶颈（分母为 0 要排除，不是排第一）
  3. KP-T7：中位数为 0 时 `ratio_to_median` 必须是 `null`，且 JSON 能序列化
  4. KP-T10 / T11 / T12：越权 403、ETag 304、SQL ≤ 10（含认证共 11）

数据用**真实服务层**造（`WorkOrderService.report_progress`），
这样口径来自生产代码而不是测试自己复述一遍。
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from common.enums import Workshop
from common.models import UserWorkshop
from mdm.models import (ProcessRoute, ProcessStep, Product, ProductCategory,
                        ProductType)
from mes.models import DispatchList, WorkOrder, WoStatus
from mes.services import WorkOrderService
from om.models import Customer, SalesOrder


class ScreenFixture(TestCase):
    """一套最小可用数据：一个成品、一条多工序路线、若干派工单。"""

    def setUp(self):
        from mdm.models import Machine

        self.user = User.objects.create_superuser("qa_screen", password="x")
        self.client.force_login(self.user)

        self.product = Product.objects.create(
            code="QA-SCR-P1", name="大屏测试成品", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit="个",
            workshop=Workshop.BAG)
        self.customer = Customer.objects.create(code="QA-SCR-C1", name="大屏客户")
        self.order = SalesOrder.objects.create(
            order_no="QA-SCR-SO1", customer=self.customer, product=self.product,
            total_qty=Decimal("100"), unit="个",
            delivery_date=timezone.localdate())
        self.route = ProcessRoute.objects.create(
            code="QA-SCR-R1", name="大屏六道工序", product=self.product)
        self.steps = [
            ProcessStep.objects.create(route=self.route, seq=i + 1,
                                       name=f"大屏工序{i + 1}",
                                       workshop=Workshop.BAG)
            for i in range(6)
        ]
        self.machine, _ = Machine.objects.get_or_create(
            code="QA-SCR-M1",
            defaults={"name": "大屏机台", "workshop": Workshop.BAG})

    def _wo(self, plan="100", wo_no=None):
        return WorkOrder.objects.create(
            wo_no=wo_no or f"QA-SCR-WO-{WorkOrder.objects.count() + 1}",
            sales_order=self.order, product=self.product, route=self.route,
            plan_qty=Decimal(plan), status=WoStatus.NOT_STARTED)

    def _dispatch(self, wo, step, plan="100", status="assigned"):
        return DispatchList.objects.create(
            dispatch_no=f"QA-SCR-DP-{wo.pk}-{DispatchList.objects.count() + 1}",
            work_order=wo, step=step, workshop=Workshop.BAG,
            machine=self.machine, plan_qty=Decimal(plan), status=status)

    def _screen(self, **params):
        r = self.client.get("/api/v1/dashboard/production-screen", params)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()


class K1LastStepScopeTests(ScreenFixture):
    """KP-T1：`step IS NULL` 计入；6 道工序不得放大 6 倍。"""

    def test_six_step_reports_count_once_in_k1(self):
        wo = self._wo()
        for step in self.steps:
            d = self._dispatch(wo, step)
            WorkOrderService.report_progress(
                wo.pk, qty=Decimal("100"), good=Decimal("100"),
                dispatch_id=d.pk, operator="qa", actor="qa")

        # 夹具自证：确实是 6 条报工、流水合计 600
        self.assertEqual(wo.reports.count(), 6)
        self.assertEqual(sum(r.qty for r in wo.reports.all()), Decimal("600"))

        body = self._screen()
        rows = body["cards"]["k1_last_good"]["by_unit"]
        self.assertEqual(len(rows), 1, "跨单位不该合并，这里只有一种单位")
        self.assertEqual(float(rows[0]["good_qty"]), 100.0,
                         "多工序报工被按工序数累加了（应为 100，不是 600）")

    def test_step_null_dispatch_report_is_counted(self):
        """派工单没挂工序（实测 28.6%）→ 它的报工必须计入 K1。

        用"按 seq == max 过滤"实现末道判定会把它整条漏掉，产量偏低且不报错。
        """
        wo = self._wo()
        d = self._dispatch(wo, step=None)
        WorkOrderService.report_progress(
            wo.pk, qty=Decimal("100"), good=Decimal("100"),
            dispatch_id=d.pk, operator="qa", actor="qa")

        body = self._screen()
        rows = body["cards"]["k1_last_good"]["by_unit"]
        self.assertTrue(rows, "step 为空的派工单报工被丢掉了")
        self.assertEqual(float(rows[0]["good_qty"]), 100.0)


class K5BottleneckTests(ScreenFixture):
    """KP-T5/T6/T7：零产出工序排除、中位数 <3 判样本不足、ratio 不许 inf。"""

    def test_zero_output_process_is_not_bottleneck(self):
        """有 WIP 但近 7 日零产出的工序，**不能**进候选（更不许排第一）。"""
        # 工序1/2：有产出（近 7 日）
        for step in self.steps[:2]:
            wo = self._wo()
            d = self._dispatch(wo, step)
            WorkOrderService.report_progress(
                wo.pk, qty=Decimal("10"), good=Decimal("10"),
                dispatch_id=d.pk, operator="qa", actor="qa")
        # 工序3：只有 WIP（assigned、未报工）→ RATE=0
        wo3 = self._wo()
        self._dispatch(wo3, self.steps[2], plan="9999")

        body = self._screen()
        k5 = body["cards"]["k5_bottleneck"]
        names = [c["process_name"] for c in k5["candidates"]]
        self.assertNotIn("大屏工序3", names,
                         "零产出工序进了候选 —— 它会永远占据瓶颈榜第一，把真瓶颈挤掉")
        # 它也不该出现在 bottleneck 里
        self.assertNotEqual((k5.get("bottleneck") or {}).get("process_name"),
                            "大屏工序3")

    def test_ratio_is_null_when_median_zero_not_infinity(self):
        """中位数为 0 → `ratio_to_median` 必须是 null；整个 JSON 必须能序列化。"""
        # 三道工序都有产出（rate>0），且**报满计划量**让派工单完工 ——
        # 否则未满的派工单自己也会带 WIP，三道工序就都有 queue_days，
        # 中位数不再是 0（第一版夹具就栽在这里：ratio 得到 1.0 而不是 null）
        for step in self.steps[:3]:
            wo = self._wo()
            d = self._dispatch(wo, step)
            WorkOrderService.report_progress(
                wo.pk, qty=Decimal("100"), good=Decimal("100"),
                dispatch_id=d.pk, operator="qa", actor="qa")
        # 只给第一道加 WIP
        wo_wip = self._wo()
        self._dispatch(wo_wip, self.steps[0], plan="500")

        body = self._screen()      # 能走到这里就说明序列化没崩
        k5 = body["cards"]["k5_bottleneck"]
        # 夹具自证：中位数必须是 0（两道 q=0、一道 q>0）
        self.assertEqual(k5["median_queue_days"], 0.0,
                         f"夹具没造出'中位数为 0'的场景：{k5['median_queue_days']}")
        self.assertIsNone(k5["ratio_to_median"],
                          "中位数为 0 时 ratio 必须是 null（不能是 Infinity）")
        # 无论如何不许出现 Infinity / NaN 字符串
        import json
        raw = json.dumps(body, allow_nan=False)   # 有 inf/nan 会在这里抛
        self.assertNotIn("Infinity", raw)


class ScreenContractTests(ScreenFixture):
    """KP-T10 / T11 / T12 + 参数校验。"""

    def test_warnings_use_shop_floor_language(self):
        self._wo()
        warnings = self._screen()["warnings"]
        self.assertIn("orders_without_plan_end", {w["code"] for w in warnings})
        for warning in warnings:
            self.assertNotRegex(warning["message"] + warning["action"],
                                r"\b(?:K\d+|FPY|WIP|plan_end)\b|周窗口")

    def test_display_has_same_menu_scope_as_workspace(self):
        page = self.client.get("/app/production-screen/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page["Cache-Control"])
        self.assertEqual(page.context["me"]["menus"], self.client.get("/app/").context["me"]["menus"])

    def test_workshop_not_visible_returns_403(self):
        """传了看不见的车间 → 403（**不能返回空**：空和"没数据"长得一样）。"""
        user = User.objects.create_user("qa_screen_worker", password="x")
        UserWorkshop.objects.create(user=user, workshop=Workshop.BAG)
        self.client.force_login(user)
        r = self.client.get("/api/v1/dashboard/production-screen",
                            {"workshop": Workshop.FLEXO})
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(r.json()["code"], "workshop_not_visible")

    def test_unsupported_window_returns_400(self):
        r = self.client.get("/api/v1/dashboard/production-screen",
                            {"window": "7d"})
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertEqual(r.json()["code"], "unsupported_window")

    def test_etag_304_on_second_request(self):
        """KP-T11：数据没变时第二次请求必须 304，且 ETag 不含 as_of。"""
        first = self.client.get("/api/v1/dashboard/production-screen")
        self.assertEqual(first.status_code, 200)
        etag = first.headers["ETag"]
        self.assertTrue(etag, "没有下发 ETag")

        second = self.client.get("/api/v1/dashboard/production-screen",
                                 HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(second.status_code, 304,
                         "If-None-Match 没命中 —— as_of 可能被算进哈希了")
        self.assertEqual(second.content, b"", "304 不该带 body")

    def test_sql_budget(self):
        """KP-T12：数据查询 ≤ 10 条（含 session/auth 共 11 条）。

        两条是 DRF 认证（session 表 + user 表），与业务无关；
        业务查询在 `production_screen._load` 里共 9 条，注释里逐条编号。
        超过 10 条即视为设计错误（契约 §5）。
        """
        with CaptureQueriesContext(connection) as ctx:
            self.client.get("/api/v1/dashboard/production-screen")
        auth = 2
        business = len(ctx) - auth
        self.assertLessEqual(
            business, 10,
            f"业务 SQL {business} 条，超出契约预算：\n"
            + "\n".join(q["sql"][:80] for q in ctx.captured_queries))


class K5PerUnitTests(ScreenFixture):
    """裁决一：K5 按 (工序 × 单位) 分组，同一工序允许两行。"""

    def test_same_process_two_units_produce_two_candidates(self):
        """同一道工序用两个单位各报工 → 候选里出现**两行**，且各自算 queue_days。"""
        step = self.steps[0]
        # 单位 A：报 100 个（rate 高）
        wo_a = self._wo()
        d_a = self._dispatch(wo_a, step, plan="100")
        WorkOrderService.report_progress(
            wo_a.pk, qty=Decimal("100"), good=Decimal("100"),
            dispatch_id=d_a.pk, operator="qa", actor="qa", unit="个")
        # 单位 B：报 1 万个（rate 低）→ 同样的 WIP 会算出大得多的排队天数
        wo_b = self._wo()
        d_b = self._dispatch(wo_b, step, plan="1")
        WorkOrderService.report_progress(
            wo_b.pk, qty=Decimal("1"), good=Decimal("1"),
            dispatch_id=d_b.pk, operator="qa", actor="qa", unit="万个")
        # 给单位 B 再加一张未完工的大单（WIP 拉高）
        wo_wip = self._wo()
        self._dispatch(wo_wip, step, plan="10")

        body = self._screen()
        k5 = body["cards"]["k5_bottleneck"]
        units = [c["unit"] for c in k5["candidates"]
                 if c["process_name"] == "大屏工序1"]
        self.assertIn("个", units, "单位 A 没进候选")
        self.assertIn("万个", units, "单位 B 没进候选")
        self.assertEqual(len(units), 2,
                         "同一工序的两个单位应各占一行（不是合成一行）")
        # 每行必须有 unit_display、wip_qty、rate_7d、queue_days、is_bottleneck
        for c in k5["candidates"]:
            for key in ("process_name", "unit", "unit_display", "wip_qty",
                        "rate_7d", "queue_days", "is_bottleneck"):
                self.assertIn(key, c, f"K5 候选缺字段 {key}")
        # 恰好一个 bottleneck
        self.assertEqual(sum(1 for c in k5["candidates"]
                             if c["is_bottleneck"]), 1)
        self.assertIn("bottleneck", k5)
        self.assertNotIn("rate_7d_by_unit", k5,
                         "占位字段必须删掉（空壳会被读成'只有一个单位'）")


class K9DenominatorTests(ScreenFixture):
    """裁决二：某 unit 没有瓶颈 → K9 不出行 + warning ``bottleneck_missing``。"""

    def test_unit_without_bottleneck_has_no_row(self):
        # 只造"个"的产出，不造任何其他单位 → 只有"个"可能有瓶颈
        step = self.steps[0]
        wo = self._wo()
        d = self._dispatch(wo, step, plan="100")
        WorkOrderService.report_progress(
            wo.pk, qty=Decimal("100"), good=Decimal("100"),
            dispatch_id=d.pk, operator="qa", actor="qa", unit="个")

        body = self._screen()
        k9 = body["details"]["k9_rope"]
        units = [r["unit"] for r in k9["by_unit"]]
        self.assertEqual(units, ["个"], "不应出现没有分母的单位行")
        codes = [w["code"] for w in body["warnings"]]
        # 有瓶颈时不该报 bottleneck_missing；反过来，没有任何候选时必须有
        if not body["cards"]["k5_bottleneck"]["candidates"]:
            self.assertIn("bottleneck_missing", codes)
            self.assertEqual(k9["by_unit"], [])


class K4ConservationTests(ScreenFixture):
    """裁决三：K4 的 by_workshop 与 value **不守恒**，且必须显式声明。"""

    def test_by_workshop_complete_is_false_and_sum_ge_value(self):
        from mdm.models import Machine

        wo = self._wo()
        # 同一张工单派到两个车间 → 两个车间各计一次
        DispatchList.objects.create(
            dispatch_no="QA-SCR-MULTI-1", work_order=wo,
            step=self.steps[0], workshop=Workshop.BAG,
            machine=self.machine, plan_qty=Decimal("10"), status="assigned")
        m2, _ = Machine.objects.get_or_create(
            code="QA-SCR-M2", defaults={"name": "二车间机台",
                                        "workshop": Workshop.FLEXO})
        DispatchList.objects.create(
            dispatch_no="QA-SCR-MULTI-2", work_order=wo,
            step=self.steps[1], workshop=Workshop.FLEXO,
            machine=m2, plan_qty=Decimal("10"), status="assigned")
        wo.status = WoStatus.RUNNING
        wo.save(update_fields=["status"])

        body = self._screen()
        k4 = body["details"]["k4_wip_orders"]
        self.assertIs(k4["by_workshop_complete"], False,
                      "必须显式声明'不守恒'，否则 Σ>value 会被当成 bug")
        total = sum(r["value"] for r in k4["by_workshop"])
        self.assertGreaterEqual(total, k4["value"],
                                "Σ by_workshop 必须 >= value（跨车间重复计数）")


class EtagStabilityTests(ScreenFixture):
    """裁决五：`as_of` 与 window 端点不进 hash —— 同数据不同时刻也必须 304。"""

    def test_etag_same_when_only_time_moves(self):
        from unittest import mock

        from dashboard import production_screen as ps

        now = timezone.now()
        with mock.patch.object(ps.timezone, "now", return_value=now):
            first = self.client.get("/api/v1/dashboard/production-screen")
        etag = first.headers["ETag"]

        # 30 秒后（窗口端点会变，as_of 也会变）→ ETag 必须不变
        with mock.patch.object(ps.timezone, "now",
                               return_value=now + timezone.timedelta(seconds=30)):
            second = self.client.get("/api/v1/dashboard/production-screen")
        self.assertEqual(second.headers["ETag"], etag,
                         "window.start/end 进了 hash —— 30s 轮询永远打不中 304")

        third = self.client.get("/api/v1/dashboard/production-screen",
                                HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(third.status_code, 304, third.content[:300])


class QuantityTypeTests(ScreenFixture):
    """裁决：**所有"量"类字段统一 string**（契约 §3 通用约定 + 保精度）。

    为什么单独立一条而不是散在各用例里断言：这条规则是"全局风格"，
    最容易在某一块新加字段时被破坏（写了个 float 进去，肉眼完全看不出）。
    所以这里**遍历整份响应**，按字段名找"量"，再断言类型。
    """

    # 字段名里带这些词的都算"量"（qty / amount / quantity / wip / rate_7d）
    QTY_KEYS = ("qty", "quantity", "amount", "rate_7d")

    def _walk(self, node, path="$"):
        if isinstance(node, dict):
            for k, v in node.items():
                yield from self._walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                yield from self._walk(v, f"{path}[{i}]")
        else:
            yield path, node

    def test_all_quantity_fields_are_strings(self):
        # 造点数据，确保各块都有内容（空响应里断言不到任何东西）
        step = self.steps[0]
        wo = self._wo()
        d = self._dispatch(wo, step, plan="100")
        WorkOrderService.report_progress(
            wo.pk, qty=Decimal("100"), good=Decimal("100"),
            dispatch_id=d.pk, operator="qa", actor="qa", unit="个")

        body = self._screen()
        bad = []
        for path, value in self._walk(body):
            leaf = path.rsplit(".", 1)[-1].split("[")[0]
            if any(key in leaf for key in self.QTY_KEYS) and value is not None:
                if not isinstance(value, str):
                    bad.append(f"{path} = {value!r}（{type(value).__name__}）")
        self.assertEqual(bad, [],
                         "这些'量'类字段不是 string（前端 parseFloat 会拿不到精度）："
                         + "；".join(bad))


class BottleneckNoInputWarningTests(ScreenFixture):
    """裁决三：K5 有瓶颈 + K9 空 → 必须出具体文案的 warning。

    为什么这条非有不可：两个卡片并排，一个说"瓶颈在质检入库"、另一个空白，
    厂长一定会问。**留给人解释的问题等于没解决**，所以要把原因写在响应里
    （前端负责显示），并且用测试钉住 —— 否则将来有人删掉这条 warning，
    测试全绿而屏上又只剩空白。
    """

    def test_warning_when_bottleneck_exists_but_k9_empty(self):
        # 造法：只有"末道"有报工（rate>0、有 WIP），首道**一条报工都没有**。
        # K5 会因末道的近 7 日产出而给出 bottleneck；K9 需要"首道同单位产量"
        # 作分子 → 分子为 0 → 不出行。
        last = self.steps[-1]
        wo = self._wo()
        d = self._dispatch(wo, last, plan="100")
        WorkOrderService.report_progress(
            wo.pk, qty=Decimal("100"), good=Decimal("100"),
            dispatch_id=d.pk, operator="qa", actor="qa", unit="个")
        # 再挂一张未完工的新单，给末道制造 WIP
        wo2 = self._wo()
        self._dispatch(wo2, last, plan="50")

        body = self._screen()
        k5 = body["cards"]["k5_bottleneck"]
        k9 = body["details"]["k9_rope"]
        self.assertTrue(k5["bottleneck"], "夹具没造出瓶颈，断言不到这条 warning")
        self.assertEqual(k9["by_unit"], [], "夹具里 K9 竟然有行，场景不成立")

        by_code = {w["code"]: w for w in body["warnings"]}
        self.assertIn("bottleneck_unit_no_input", by_code,
                      "K5 有瓶颈但 K9 空 —— 必须给出具体原因，不能只留空白")
        w = by_code["bottleneck_unit_no_input"]
        msg = w["message"]
        # 三个信息不能少：哪个工序、哪个单位、为什么算不出
        self.assertIn(k5["bottleneck"]["process_name"], msg)
        self.assertIn("首道", msg)
        self.assertIn("24h", msg)
        self.assertEqual(w["severity"], "info")

    def test_no_warning_when_k9_has_rows(self):
        """K9 能算出时**不许**出这条（否则就是噪音）。"""
        for step in (self.steps[0], self.steps[-1]):
            wo = self._wo()
            d = self._dispatch(wo, step, plan="100")
            WorkOrderService.report_progress(
                wo.pk, qty=Decimal("100"), good=Decimal("100"),
                dispatch_id=d.pk, operator="qa", actor="qa", unit="个")

        body = self._screen()
        codes = [w["code"] for w in body["warnings"]]
        if body["details"]["k9_rope"]["by_unit"]:
            self.assertNotIn("bottleneck_unit_no_input", codes)


class K2StatusBucketTests(ScreenFixture):
    """CHG-01：超期工单要**按状态拆开**，不能只给一个总数。

    上一版 `_k2` 拿 `status` 只做了"跳过 done"的过滤，之后就把它丢掉了 ——
    屏 A 红牌区的"未开工且已超期 15 张"在接口里根本不存在，那格只能显示「算不出」。
    这里盯三件不报错但会让版式填不满/让前端自己去凑的事：
      1. 三个状态各自计数正确；
      2. `value == sum(by_status.values())`（计数与明细同源累加，不许两处各算一遍）；
      3. 零超期时三个键**仍然存在**且为 0 —— 缺键会逼前端写 `|| 0`（C-004）。
    """

    def _overdue(self, status, wo_no):
        wo = self._wo(wo_no=wo_no)
        wo.status = status
        wo.plan_end = timezone.now() - timedelta(hours=5)
        wo.save(update_fields=["status", "plan_end"])
        return wo

    def test_by_status_splits_overdue_orders(self):
        self._overdue(WoStatus.NOT_STARTED, "QA-K2-NS")
        self._overdue(WoStatus.RUNNING, "QA-K2-RUN")
        self._overdue(WoStatus.PAUSED, "QA-K2-PAUSE")

        k2 = self._screen()["cards"]["k2_overdue"]
        self.assertEqual(k2["value"], 3)
        self.assertEqual(k2["not_started_overdue"], 1)
        self.assertEqual(k2["by_status"],
                         {"not_started": 1, "running": 1, "paused": 1})
        self.assertEqual(sum(k2["by_status"].values()), k2["value"],
                         "by_status 之和不等于 value —— 计数与明细被算了两遍")

    def test_done_orders_are_not_counted(self):
        """已完工的工单哪怕过了计划时间也不算超期（K2 口径）。"""
        wo = self._overdue(WoStatus.DONE, "QA-K2-DONE")
        k2 = self._screen()["cards"]["k2_overdue"]
        self.assertEqual(k2["value"], 0, "done 的单被算成超期")
        self.assertEqual(k2["not_started_overdue"], 0)
        self.assertIsNotNone(wo.pk)

    def test_by_status_keys_present_when_zero(self):
        k2 = self._screen()["cards"]["k2_overdue"]
        self.assertEqual(k2["value"], 0)
        for key in ("not_started", "running", "paused"):
            self.assertIn(key, k2["by_status"],
                          f"by_status 缺 {key}：前端只能写 `|| 0`，0 与「无此维度」就分不清了")
            self.assertEqual(k2["by_status"][key], 0)

    def test_open_statuses_cover_wostatus(self):
        """`K2_OPEN_STATUSES` 必须等于 WoStatus 的非 done 三态 —— 防词表漂移。"""
        from dashboard.production_screen import K2_OPEN_STATUSES
        expect = {s.value for s in WoStatus if s.value != "done"}
        self.assertEqual(set(K2_OPEN_STATUSES), expect,
                         "WoStatus 增删了状态，但 K2_OPEN_STATUSES 没跟上")


class MetaThresholdsTests(ScreenFixture):
    """CHG-16：阈值必须由**接口**下发，前端不许自带数字（AC-X4）。

    起因很具体：业务规则 3 的中断阈值是 240 min，但接口只下发过
    `freshness.stale_threshold_minutes: 60`，240 在响应里根本不存在 ——
    屏 A 只能把 240 写进 JS。于是"前端无魔法数字"这条验收在现有接口上不可能通过，
    而硬编码 240 又被明令禁止。解法只有下发。

    第二条断言是**防抄数**：下发的值必须等于代码里的常量对象，
    不许在 payload 里重新写一遍字面量 —— 否则改常量不改 payload 时，
    接口会长期说谎，且没有任何东西会红。
    """

    def test_interrupt_threshold_is_emitted(self):
        t = self._screen()["meta"]["thresholds"]
        self.assertEqual(t["interrupt_min"], 240,
                         "业务规则 3 的中断阈值 240 min 没下发 —— 前端只能硬编码")
        self.assertEqual(t["stale_min"], 60)
        self.assertEqual(t["k5_median_multiple"], 2.5)
        self.assertIn("sample_min_reports", t)

    def test_thresholds_come_from_constants(self):
        from dashboard import production_screen as ps

        t = self._screen()["meta"]["thresholds"]
        self.assertEqual(t["interrupt_min"], ps.INTERRUPT_THRESHOLD_MINUTES)
        self.assertEqual(t["stale_min"], ps.STALE_THRESHOLD_MINUTES)
        self.assertEqual(t["sample_min_reports"], ps.K1_SAMPLE_MIN_REPORTS)
        self.assertEqual(t["k5_median_multiple"], ps.K5_MEDIAN_MULTIPLE)
        self.assertEqual(t["dispatch_min"], ps.K3_SAMPLE_MIN_DISPATCH)
        self.assertEqual(t["k9_sample_min_reports"], ps.K9_SAMPLE_MIN_REPORTS)
        self.assertEqual(t["k9_target_max"], ps.K9_TARGET_MAX)

