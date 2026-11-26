"""节拍标定命令的测试。

## 守什么

1. **样本不足不写库** —— 这是整个命令存在的理由。一条编出来的节拍会让排产
   给出看起来精确的工期，比"排不出来"更糟（排不出来至少会被发现）。
2. **演示数据不能用来标定** —— seed 的时长按理论节拍正推，拿它标定是自证。
3. **CSV 坏行必须报错退出**，不许静默跳过 —— 少几条样本时中位数照样算得出来，
   于是没人会发现（这类"静默少数"是本项目反复在治的病）。
4. 中位数抗异常值：加一条离谱的长时长单，结果不应被拉跑。
"""

import io as _io
import os
import tempfile
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from common.tests import BAG, WorldMixin
from mdm.management.commands.calibrate_step_rates import _median, _percentile
from mdm.models import ProcessStep
from mes.models import DispatchList, WorkOrder


class StatHelpersTests(TestCase):
    def test_median_odd_and_even(self):
        self.assertEqual(_median([3, 1, 2]), 2)
        self.assertEqual(_median([1, 2, 3, 4]), 2.5)
        self.assertIsNone(_median([]))

    def test_median_is_robust_to_outlier(self):
        """一条异常单不该把节拍带跑 —— 这正是用中位数不用平均数的理由。"""
        normal = [100, 102, 98, 101, 99]
        with_outlier = normal + [5]          # 中间停机的单
        mean_with_outlier = sum(with_outlier) / len(with_outlier)
        self.assertAlmostEqual(_median(normal), 100.0, places=3)
        # 中位数几乎不动（99.5），平均数被拉到 84 —— 这就是用中位数的理由
        self.assertAlmostEqual(_median(with_outlier), 99.5, places=3)
        self.assertLess(mean_with_outlier, 90)
        self.assertGreater(_median(with_outlier), mean_with_outlier + 10)

    def test_percentile_bounds(self):
        xs = [10, 20, 30, 40, 50]
        self.assertAlmostEqual(_percentile(xs, 0.0), 10)
        self.assertAlmostEqual(_percentile(xs, 1.0), 50)
        self.assertAlmostEqual(_percentile(xs, 0.5), 30)


class CalibrateCommandTests(WorldMixin, TestCase):
    """WorldMixin 提供路线/产品/机台；工单由本用例自己造（它不建工单）。"""

    def setUp(self):
        import datetime as dt

        from django.utils import timezone

        from mdm.models import ProcessRoute
        from om.models import SalesOrder

        self.route = ProcessRoute.objects.filter(is_active=True).first()
        self.so = SalesOrder.objects.order_by("id").first()
        self.assertIsNotNone(self.route, "WorldMixin 没造出工艺路线")
        self.assertIsNotNone(self.so, "WorldMixin 没造出销售订单")
        self.wo = WorkOrder.objects.create(
            wo_no="WO-T-0001", sales_order=self.so, product=self.route.product,
            route=self.route, plan_qty=1000)
        self.t0 = timezone.now() - dt.timedelta(days=1)

    def _make_step(self, seq=99, name="测试制袋"):
        return ProcessStep.objects.create(
            route=self.route, seq=seq, name=name, workshop=BAG,
            std_rate=Decimal("0"), std_hours=Decimal("0"))

    def _make_dispatch(self, step, qty, minutes, wo=None):
        import datetime as dt
        wo = wo or self.wo
        # 序号递增：用 qty/minutes 拼号会在"同工序同参数两条样本"时撞唯一键
        n = DispatchList.objects.count() + 1
        return DispatchList.objects.create(
            dispatch_no=f"DP-T-{n:04d}",
            work_order=wo, step=step, workshop=BAG,
            plan_qty=qty, done_qty=qty,
            actual_start=self.t0,
            actual_end=self.t0 + dt.timedelta(minutes=minutes),
        )

    def test_insufficient_samples_writes_nothing(self):
        """只有 2 条样本（<5）时，--apply 也不许写。"""
        step = self._make_step()
        self._make_dispatch(step, 1000, 60)
        self._make_dispatch(step, 1000, 60)
        out = _io.StringIO()
        call_command("calibrate_step_rates", "--apply", stdout=out)
        step.refresh_from_db()
        self.assertEqual(float(step.std_rate), 0.0, "样本不足却写了节拍")
        self.assertIn("缺样本", out.getvalue())

    def test_demo_data_is_excluded(self):
        """`WO-SIM-` 的派工单不能进标定样本。"""
        step = self._make_step()
        wo = self.wo
        wo.wo_no = "WO-SIM-TEST"
        wo.save(update_fields=["wo_no"])
        DispatchList.objects.create(
            dispatch_no="DP-SIM-1", work_order=wo, step=step, workshop=BAG,
            plan_qty=1000, done_qty=1000,
            actual_start=self.t0,
            actual_end=self.t0 + __import__("datetime").timedelta(minutes=60))
        out = _io.StringIO()
        call_command("calibrate_step_rates", stdout=out)
        self.assertIn("缺样本(0/5)", out.getvalue(), "演示数据被算进了标定样本")

    def test_apply_writes_when_enough_samples(self):
        """达到门槛才写，并把改动写进 remark 便于事后审计。"""
        step = self._make_step()
        for qty, minutes in [(1000, 60), (2000, 120), (1500, 90),
                             (1200, 72), (800, 48)]:
            self._make_dispatch(step, qty, minutes)
        call_command("calibrate_step_rates", "--apply", stdout=_io.StringIO())
        step.refresh_from_db()
        # 每条约 1000 件/h，中位数应在 1000 附近
        self.assertAlmostEqual(float(step.std_rate), 1000.0, delta=30)
        self.assertIn("节拍标定", step.remark, "改动必须留痕，否则无法回溯节拍来源")

    def test_csv_import_and_bad_row_fails(self):
        """CSV 导入可用；坏行必须报错退出，不许静默跳过。"""
        step = self._make_step()
        tmp = tempfile.mkdtemp()
        good = os.path.join(tmp, "ok.csv")
        with open(good, "w", encoding="utf-8", newline="") as fh:
            fh.write("step_id,qty,minutes\n")
            for _ in range(5):
                fh.write(f"{step.id},1000,60\n")
        out = _io.StringIO()
        call_command("calibrate_step_rates", "--csv", good, stdout=out)
        self.assertIn("可标定", out.getvalue())

        bad = os.path.join(tmp, "bad.csv")
        with open(bad, "w", encoding="utf-8", newline="") as fh:
            fh.write("step_id,qty,minutes\n999999,1000,60\n")
        with self.assertRaises(SystemExit):
            call_command("calibrate_step_rates", "--csv", bad,
                         stdout=_io.StringIO(), stderr=_io.StringIO())
