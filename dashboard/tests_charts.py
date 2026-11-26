"""生产趋势图的口径回归：**工单产出只认末道工序**。

## 这个文件在守什么

`production_trend` 原来的取数是 `Sum(ReportRecord.qty)` —— 把每一道工序的报工
都加进"产量"。而本项目的口径（`mes/services.py::report_progress`）是
**只有末道工序的报工算工单产出**：中间工序（制布/凹印/淋膜）做的是半成品，
实物还在产线上，成品一件都还没出来。

两种口径在多工序工单上差**工序数倍**：
一张 100 件、6 道工序的工单，每道都按整批报工 → 旧实现显示 600 件。
而它**不会报错**，只是曲线安静地放大 6 倍 —— 这个数是生产大屏第一个数字，
错了整块屏都不可信。

三条用例分别钉：
  1. 多工序：必须是 1 倍（防 6 倍）
  2. 单工序：回归，别把正常情况改坏
  3. `step` 为 NULL 的派工单：它的报工**必须计入**
     （实测 36/126 = 28.6% 的派工单没有工序；"按 seq == max 过滤"会把它们漏掉，
      而且不报错，只是数字变小）
"""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from common.enums import Workshop
from mes.models import DispatchList, WorkOrder, WoStatus
from mes.services import WorkOrderService


class ProductionTrendScopeTests(TestCase):
    """产量曲线的口径：末道工序才算产出。"""

    def setUp(self):
        from mdm.models import (ProcessRoute, ProcessStep, Product,
                                ProductCategory, ProductType)
        from om.models import Customer, SalesOrder

        self.user = User.objects.create_superuser("qa_trend", password="x")
        self.client.force_login(self.user)
        self.product = Product.objects.create(
            code="QA-TREND-P1", name="趋势测试成品", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit="个",
            workshop=Workshop.BAG)
        self.customer = Customer.objects.create(code="QA-TREND-C1", name="趋势客户")
        import datetime

        self.order = SalesOrder.objects.create(
            order_no="QA-TREND-SO1", customer=self.customer,
            product=self.product, total_qty=Decimal("100"), unit="个",
            # delivery_date 是 NOT NULL：订单一定有交期，夹具也得给
            delivery_date=timezone.localdate() + datetime.timedelta(days=7))

        # 6 道工序的路线：前 5 道是中间工序，第 6 道是末道（成品产出）
        self.route = ProcessRoute.objects.create(
            code="QA-TREND-R1", name="六道工序路线", product=self.product)
        self.steps = [
            ProcessStep.objects.create(route=self.route, seq=i + 1,
                                       name=f"工序{i + 1}",
                                       workshop=Workshop.BAG)
            for i in range(6)
        ]

    # ---------- 造数：按真实服务层报工，保证口径来自生产代码 ----------
    def _make_wo(self, steps, plan="100"):
        # 派工单必须有机台：`DispatchList.claim()` 会拒绝"没机台的派工单开工"，
        # 而报工走的是"报工即开工"（服务层自动 claim）。夹具补一台本车间机台。
        from mdm.models import Machine

        machine, _ = Machine.objects.get_or_create(
            code="QA-TREND-M1",
            defaults={"name": "趋势测试机", "workshop": Workshop.BAG})
        wo = WorkOrder.objects.create(
            wo_no=f"QA-TREND-WO-{WorkOrder.objects.count() + 1}",
            sales_order=self.order, product=self.product, route=self.route,
            plan_qty=Decimal(plan), status=WoStatus.NOT_STARTED)
        dispatches = []
        for idx, step in enumerate(steps):
            dispatches.append(DispatchList.objects.create(
                dispatch_no=f"QA-TREND-DP-{wo.pk}-{idx}",
                work_order=wo, step=step, workshop=Workshop.BAG,
                machine=machine, plan_qty=Decimal(plan), status="assigned"))
        return wo, dispatches

    def _report_all(self, wo, dispatches, qty="100"):
        for d in dispatches:
            WorkOrderService.report_progress(
                wo.pk, qty=Decimal(qty), good=Decimal(qty),
                dispatch_id=d.pk, operator="qa", actor="qa")

    def _today_qty(self):
        """从图表接口取"今天"的报工量与良品量。"""
        r = self.client.get("/api/v1/dashboard/charts/production-trend",
                            {"days": 14})
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        today = timezone.localdate().strftime("%Y-%m-%d")
        self.assertIn(today, body["x"], "今天不在 X 轴里，夹具时间有问题")
        idx = body["x"].index(today)
        series = {s["name"]: s["data"][idx] for s in body["series"]}
        return series["报工量"], series["良品量"]

    # ---------- ① 多工序：必须是 1 倍 ----------
    def test_six_step_work_order_counts_once_not_six_times(self):
        """6 道工序各报整批 100 → 图上今天必须是 100，**不是 600**。

        旧实现（`Sum(ReportRecord.qty)`）在这里会得到 600 —— 即 6 倍。
        """
        wo, dispatches = self._make_wo(self.steps)
        self._report_all(wo, dispatches)

        # 先确认夹具本身是"6 条报工、合计 600"：
        # 否则这条测试可能因为"只报了 1 道"而假绿
        self.assertEqual(wo.reports.count(), 6, "夹具应产生 6 条报工")
        self.assertEqual(
            sum(x.qty for x in wo.reports.all()), Decimal("600"),
            "6 道各 100，流水合计应是 600")

        reported, good = self._today_qty()
        self.assertEqual(reported, 100.0,
                         "多工序工单的产量被按工序数放大了（旧实现是 600）")
        self.assertEqual(good, 100.0)

    # ---------- ② 单工序：回归 ----------
    def test_single_step_work_order_unchanged(self):
        """只有一道工序时，"末道"就是它自己 —— 产量必须照旧等于报工量。"""
        wo, dispatches = self._make_wo([self.steps[-1]])
        self._report_all(wo, dispatches)
        reported, good = self._today_qty()
        self.assertEqual(reported, 100.0)
        self.assertEqual(good, 100.0)

    # ---------- ③ step 为 NULL：必须计入 ----------
    def test_dispatch_without_step_still_counts(self):
        """派工单没挂工序（历史数据 28.6%）→ 它的报工**必须计入**。

        为什么单独立一条：如果用"按 seq == max 过滤"来实现末道判定，
        这类派工单会**一条都匹配不上**，产量直接变小而无人察觉。
        服务层的规则是"没有工序归属 → 算"（无法判定就不排除）。
        """
        wo, dispatches = self._make_wo([self.steps[0]])
        # 把唯一那张派工单的工序清空，模拟历史数据
        d = dispatches[0]
        d.step = None
        d.save(update_fields=["step"])

        WorkOrderService.report_progress(
            wo.pk, qty=Decimal("100"), good=Decimal("100"),
            dispatch_id=d.pk, operator="qa", actor="qa")

        reported, good = self._today_qty()
        self.assertEqual(reported, 100.0,
                         "没挂工序的派工单，报工被漏掉了（产量变小且不报错）")
        self.assertEqual(good, 100.0)

    # ---------- ④ 判定函数与服务层一致（防两处各算一遍） ----------
    def test_all_output_scope_entry_points_use_shared_rule(self):
        """图表用的判定与服务层用的是**同一个函数**，不是两份实现。

        这条是"结构性"的：只要 `production_trend` 里出现自己写的工序判断
        （而不是调 `counts_for_wo_output`），就等于重新长出第二份规则 ——
        而那正是这个 6 倍 bug 的成因。
        """
        import inspect
        import pathlib

        from dashboard import charts, production_screen
        from mes import services

        # ⚠ 这条守卫必须覆盖**所有**"算产量"的入口。现在有两个：
        #   1) `production_trend`（趋势图）
        #   2) `production_screen`（生产大屏 K1/K12）
        # 只钉住一个，另一个就是给这条规则开的**后门** ——
        # 后门最坏的地方是：它不会有任何症状，直到有人把两个页面的数对起来看。
        entries = {
            "production_trend": (pathlib.Path(charts.__file__),
                                 "def production_trend(", "\n@api_view"),
            # 大屏的取数在独立模块里，直接整文件扫描
            "production_screen": (pathlib.Path(production_screen.__file__),
                                  None, None),
        }
        for name, (path, start_marker, end_marker) in entries.items():
            text = path.read_text(encoding="utf-8")
            if start_marker:
                start = text.index(start_marker)
                nxt = text.find(end_marker, start)
                src = text[start:nxt if nxt != -1 else len(text)]
            else:
                src = text
            # 用 assertTrue/False 而不是 assertIn —— 后者的失败信息会把**整个
            # 源文件**贴进报错里（几百行），真正的结论被埋掉。
            self.assertTrue(
                "counts_for_wo_output" in src,
                f"{name} 没有复用服务层的判定函数 —— 这是第二条实现")
            # 不许自己手写"末道比较"：那是这个 6 倍 bug 的病根
            self.assertFalse(
                "dispatch_step_id ==" in src,
                f"{name} 里出现了手写的末道判定（dispatch_step_id == …）—— "
                f"规则只能住在 mes/services.py::counts_for_wo_output")

        self.assertTrue(
            "last_step_ids" in pathlib.Path(charts.__file__).read_text(
                encoding="utf-8"),
            "production_trend 应批量取末道工序（避免 N+1）")

        # 判定函数本身在服务层，且签名稳定
        params = list(inspect.signature(
            services.counts_for_wo_output).parameters)
        self.assertEqual(params, ["last_step_id", "dispatch_step_id",
                                  "has_dispatch"])

    def test_rule_is_defined_exactly_once_in_project(self):
        """全项目只有一处定义这条规则 —— 出现第二处就说明"病根"回来了。

        为什么用**源码扫描**而不是"再写一份等价性测试"：
        等价性测试只能证明两条实现对**当前数据**一致；改天有人只改一边，
        测试仍然绿 —— 那是假守卫。定义数只有一处，是结构性的。
        """
        import pathlib

        import re

        root = pathlib.Path(__file__).resolve().parent.parent
        hits, handwritten = [], []
        for path in root.rglob("*.py"):
            # 2026-11-12：`tmp/` 里是历史备份与隔离副本（route_snapshot_backup_*、
            # gitee_clean_verify/），它们是**代码快照**不是源码。扫进去会让
            # "全项目只定义一次"的断言数到 3～10 个额外副本，而源码其实没变。
            # 排除的是"非源码目录"，不是放宽规则 —— 真正的源码重复仍会被抓到。
            if ({"tmp", ".venv", ".git", "node_modules", "__pycache__", "migrations"}
                    & set(path.parts)):
                continue
            # 守卫文件自己会在断言里写出这两个字符串（用来比对的字面量），
            # 那是**提到**不是**定义** —— 用"行首 def"和"排除测试文件"双重区分。
            if path.name.startswith("test") or path.name == "tests_charts.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if re.search(r"^\s*def counts_for_wo_output\(", text, re.M):
                hits.append(path.relative_to(root).as_posix())
            if "dispatch_step_id ==" in text:
                handwritten.append(path.relative_to(root).as_posix())
        self.assertEqual(hits, ["mes/services.py"],
                         f"判定函数被定义了不止一处：{hits}")
        self.assertEqual(handwritten, ["mes/services.py"],
                         f"这些文件里手写了末道判定：{handwritten}")
