"""屏 A（生产总览）`data_mode` 的判定守卫。

## 这组测试在防什么
`REAL_DATA_SINCE` 从 `None` 改成某个日期的那一刻，是唯一会让屏 A 谎报的时机：
改之前恒为 unverified（对），改之后若只按快照判就会变 demo/live，而屏 A 红牌区
那四个数（超期/未开工/在制/中断）来自 `WorkOrder`/`DispatchList`/`ReportRecord`，
**这三张表没有 origin 列** —— 于是"看起来被校准了，最关键的四个数没被校准"。

所以这里锁死两条：
1. `REAL_DATA_SINCE is None` → 必须 unverified（现状）
2. `REAL_DATA_SINCE` 配了、但工单类源仍无 origin → **仍然必须 unverified**
   （这条是核心：它红了说明盲区回来了）
"""

from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from common.models import MetricDefinition, MetricOrigin, MetricSnapshot, MetricSource, MetricTier
# 复用项目既有夹具（产品/销售订单/仓库），不自己再造一套 —— 自造的夹具会随模型
# 约束变化而腐坏（我第一版就踩了两次：product_id NOT NULL、成品必须有袋型）。
from common.tests import WorldMixin
from dashboard import production_screen
from mes.models import WorkOrder


class DataModeOpsTests(WorldMixin, TestCase):
    """三个场景 + 作用域隔离 + 能力探测的自动生效。"""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()          # WorldMixin：产品 / 销售订单 / 路线 / 仓库
        cls.metric = MetricDefinition.objects.create(
            code="oee", name="OEE", source_system=MetricSource.MES,
            formula="ratio", tier=MetricTier.L3)

    def _seed_snapshot(self, origin=MetricOrigin.SEED):
        MetricSnapshot.objects.create(
            metric=self.metric, bucket_at=timezone.now(), scope_key="ALL",
            value=Decimal("0.5"), sample_count=10, origin=origin)

    def _wo(self, wo_no, created_at=None):
        return WorkOrder.objects.create(
            wo_no=wo_no, sales_order=self.order_flexo, product=self.p_flexo,
            route=None, plan_qty=Decimal("10"),
            created_at=created_at or timezone.now())

    # ---------- 场景 1：未配置启用日（现状）----------
    @override_settings(REAL_DATA_SINCE=None)
    def test_1_no_real_data_since_is_unverified(self):
        self._seed_snapshot()
        self.assertEqual(production_screen._data_mode_ops(), "unverified")

    # ---------- 场景 2：配了启用日，但工单表只有种子单 ----------
    @override_settings(REAL_DATA_SINCE=date(2020, 1, 1))
    def test_2_configured_but_only_demo_workorders_still_unverified(self):
        """**核心回归**：配了启用日 + 工单表全是演示单 → 必须仍是 unverified。

        若这条变成 demo/live，说明屏 A 又变回"只看快照"，盲区复发。
        """
        self._seed_snapshot()
        self._wo("WO-SIM-0001")
        self._wo("DEMO-QC-WO-1109")
        self._wo("WO-20261017-0001")     # 与人工建单同格式，前缀排除法漏掉的那 71 张
        self.assertEqual(production_screen._data_mode_ops(), "unverified")

    # ---------- 场景 3：有"非种子"工单，但源仍无 origin 列 ----------
    @override_settings(REAL_DATA_SINCE=date(2020, 1, 1))
    def test_3_real_workorder_without_origin_column_still_unverified(self):
        """有非种子工单也不放行 —— 因为"非种子"本身判不出来（见模块注释）。

        这里刻意不断言 demo/live：`_wo_origin_ready()` 为 False 时，
        任何"看起来像真实"的工单都不构成证据。安全方向 = 拒绝宣布。
        """
        self._seed_snapshot()
        self._wo("WO-20991231-0001", created_at=timezone.now() + timedelta(days=1))
        self.assertEqual(production_screen._data_mode_ops(), "unverified")

    # ---------- 能力探测：加列那天自动生效（证明不是写死）----------
    @override_settings(REAL_DATA_SINCE=date(2020, 1, 1))
    def test_4_switch_is_not_hardcoded(self):
        """`_wo_origin_ready` 是能力探测而非常量：把它切成 True 后判定必须能往下走。

        这条证明"永远 unverified"不是我写死的 return，而是第 2 条闸在拦。
        """
        self._seed_snapshot(origin=MetricOrigin.SEED)
        self._wo("WO-20261017-0001")

        orig_ready, orig_origins = production_screen._wo_origin_ready, production_screen._wo_origins
        try:
            production_screen._wo_origin_ready = lambda: True
            production_screen._wo_origins = lambda: {"collect"}
            # 快照全 seed + 工单全 collect → demo（快照是造出来的，标 demo 不是 live）
            self.assertEqual(production_screen._data_mode_ops(), "demo")

            # 快照也全 collect → 才允许 live
            MetricSnapshot.objects.update(origin=MetricOrigin.COLLECT)
            self.assertEqual(production_screen._data_mode_ops(), "live")

            # 工单 origin 里混进 seed → 回到 unverified
            production_screen._wo_origins = lambda: {"collect", "seed"}
            self.assertEqual(production_screen._data_mode_ops(), "unverified")
        finally:
            production_screen._wo_origin_ready = orig_ready
            production_screen._wo_origins = orig_origins

    @override_settings(REAL_DATA_SINCE=None)
    def test_5_config_is_the_only_switch(self):
        """同一条数据、只改配置 → 由于工单源未 instrumented，两态都是 unverified。

        这条与 test_4 成对：单独看"都是 unverified"像写死，配上 test_4 就说明
        取值确实跟着配置和源能力走。
        """
        self._seed_snapshot()
        self.assertEqual(production_screen._data_mode_ops(), "unverified")
        with override_settings(REAL_DATA_SINCE=date(2020, 1, 1)):
            self.assertEqual(production_screen._data_mode_ops(), "unverified")


class DataModeOpsInPayloadTests(TestCase):
    """端到端：payload 顶层真有这个键，且值为四态之一。"""

    def test_payload_has_data_mode_top_level(self):
        payload = production_screen.build_payload(None)
        self.assertIn("data_mode", payload)
        self.assertIn(payload["data_mode"], {"demo", "unverified", "live", "mixed"})
