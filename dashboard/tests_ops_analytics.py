"""指标快照 / 点表 / 批次 / 告警的回归测试。

⚠ 文件名叫 tests_ops_analytics，但**运营分析页已于 2026-11-20 整页下线**：
   菜单 / 路由 / 视图 / 模板 / JS / CSS / 静态导出命令全部摘除，
   原来测页面契约的两组用例（OPSA-* 机台卡、payload 七源形状）一并删除。
   这里留下的是**数据层与相邻域**的守卫，仍然每天在跑：

     · OpsAnalyticsRefreshTests   快照刷新（TOC 大屏的数据来源）
     · IotPointTableTests         行业点表字段与覆盖
     · MaterialLotIsa95Tests      批次（ISA-95）字段与状态
     · SeedResetSafetyTests       种子 --reset 只删自己写的行（数据血缘）

   连同页面一起删掉的还有 L1AlarmDedupTests（CHG-04a）：它测的是
   `build_payload()` 里"告警按设备去重、名额按台算"那段取数逻辑 ——
   逻辑随页面删除，测试没有了被测对象。那条缺陷的教训（"先切片、
   再在重复项里挑"会让同一台机占满名额）记在这里，日后若重建同类看板要重读。

   文件名没改：改了会断 git 历史（`git log --follow` 能追，但 blame 会断），
   而收益只是"名字好看"。真要拆，等这些域各自长到需要独立文件时再拆。
"""

from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from common.models import MetricDefinition, MetricSnapshot, MetricSource, MetricTier


class OpsAnalyticsRefreshTests(TestCase):
    """定时刷新的三条契约（后端评估 §4）。"""

    def test_refresh_is_idempotent(self):
        from dashboard.ops_analytics import refresh_metric_snapshots
        from common.models import MetricSnapshot

        MetricDefinition.objects.create(
            code="test.util", name="测试稼动率", source_system="wcs",
            tier="L2", formula="ratio", unit="%")
        n1 = MetricSnapshot.objects.count()
        refresh_metric_snapshots()
        n2 = MetricSnapshot.objects.count()
        refresh_metric_snapshots()          # 重复跑
        n3 = MetricSnapshot.objects.count()
        self.assertGreater(n2, n1)
        self.assertEqual(n3, n2, "重复刷新产生了重复快照（唯一约束没生效）")

    def test_missing_source_writes_sample_zero_not_value_zero(self):
        from dashboard.ops_analytics import refresh_metric_snapshots
        from common.models import MetricSnapshot

        d = MetricDefinition.objects.create(
            code="glue.starvation", name="供胶缺料", source_system="glue",
            tier="L2", formula="duration", unit="min")
        refresh_metric_snapshots()
        snap = MetricSnapshot.objects.filter(metric=d).first()
        self.assertIsNotNone(snap)
        self.assertEqual(snap.sample_count, 0)
        self.assertIsNone(snap.value, "没数据要写 None，不能写 0")

    def test_refresh_never_writes_business_tables(self):
        """只读边界：刷新前后业务表行数不变。"""
        from dashboard.ops_analytics import refresh_metric_snapshots
        from mes.models import WorkOrder

        before = WorkOrder.objects.count()
        refresh_metric_snapshots()
        self.assertEqual(WorkOrder.objects.count(), before,
                         "指标刷新写了业务表 —— 分析系统变成第二写入方")


class IotPointTableTests(TestCase):
    """行业点表配置的契约（2026-11-18 用户要求：搜行业数据自建点表）。

    守三件不报错但会失真的事：点位定义缺单位/量程、demo 自报虚构缺失
    （C-206）、数值点 num_value 没填导致排序失效。
    """

    def setUp(self):
        import json
        from pathlib import Path
        p = Path(__file__).resolve().parents[0] / "iot_point_table.json"
        self.cfg = json.loads(p.read_text(encoding="utf-8"))
        self.types = dict(self.cfg["equipment_types"])
        self.types.update(self.cfg["shared_equipment"])

    def test_point_table_has_required_fields(self):
        for name, tmpl in self.types.items():
            self.assertGreater(len(tmpl["points"]), 0, f"{name} 没有点位")
            for pt in tmpl["points"]:
                for key in ("identifier", "name", "unit", "data_type", "freq_hz"):
                    self.assertIn(key, pt, f"{name}.{pt.get('identifier')} 缺 {key}")

    def test_industry_sources_are_declared(self):
        # C-206：演示数据必须自报虚构。点表头部要写清"行业调研 demo"
        self.assertIn("行业调研", self.cfg["source_note"])
        self.assertIn("demo", self.cfg["source_note"])

    def test_numeric_points_have_range(self):
        for name, tmpl in self.types.items():
            for pt in tmpl["points"]:
                if pt["data_type"] in ("int", "float") and not pt.get("enums"):
                    self.assertEqual(len(pt.get("range", [])), 2,
                                     f"{name}.{pt['identifier']} 数值点缺量程")

    def test_expected_equipment_types_covered(self):
        # 2026-11-18 业务重估：吉鸿是纸制包装，工艺 淋膜→分切→印刷→模切→成型→包装。
        # 视觉（整套系统）与供胶（胶水辅材）**不在此表**，见 business_reassessment.md
        expected = {"COATING", "SLITTER", "PRINTER", "DIE_CUTTER", "CUP_MACHINE",
                    "PAPER_BAG", "BOX_GLUER", "CASE_PACKER", "PALLETIZER",
                    "AGV", "STACKER", "CONVEYOR"}
        self.assertTrue(expected.issubset(set(self.types)),
                        f"缺设备类型：{expected - set(self.types)}")


class MaterialLotIsa95Tests(TestCase):
    """ISA-95 MaterialLot 与单位口径（2026-11-18 P0 两项）。

    P0-2（unit 校验）**在评估前就已存在**（serializers.validate_unit 查 uom 字典）——
    所以这里守的是"不许退回去"，不是"新做的"。
    P0-1（MaterialLot）是新增：批次要能回答 ISA-95 要求的四问
    （哪家供应商 / 何时生产 / 何时过期 / COA 是否合格）。
    """

    def test_product_unit_rejects_non_dict_value(self):
        from mdm.serializers import ProductSerializer
        s = ProductSerializer(data={"code": "T-U-1", "name": "测试料",
                                    "product_type": "raw", "unit": "公斤"})
        self.assertFalse(s.is_valid(), "非法单位被放行了 —— 单位口径会退化成自由文本")
        self.assertIn("unit", s.errors)

    def test_product_unit_accepts_dict_value(self):
        from mdm.serializers import ProductSerializer
        s = ProductSerializer(data={"code": "T-U-2", "name": "测试料",
                                    "product_type": "raw", "unit": "kg"})
        self.assertTrue(s.is_valid(), s.errors)

    def test_material_lot_carries_isa95_fields(self):
        """批次必须能答四问，否则食品接触合规追溯仍是空白。"""
        from mdm.models import MaterialLot
        names = {f.name for f in MaterialLot._meta.fields}
        for need in ("lot_no", "material_code", "supplier_name", "produced_at",
                     "expiry_at", "coa_no", "coa_ok", "status", "qty", "unit"):
            self.assertIn(need, names, f"MaterialLot 缺 ISA-95 字段 {need}")

    def test_material_lot_is_generic_not_glue_only(self):
        """用户要求：胶水只是物料之一，要支持其它物料。

        判据：批次模型**不绑死物料种类**（没有写死 glue 的字段/常量）。
        """
        import inspect

        from mdm import models as mdm_models
        src = inspect.getsource(mdm_models.MaterialLot)
        self.assertNotIn("glue", src.lower(),
                         "MaterialLot 绑死了胶水 —— 其它物料复用不了")
        self.assertIn("category", src, "缺 category，无法按分类通用聚合")

    def test_lot_status_covers_quarantine(self):
        """待检态必须有：两态模型会把待检料当可用料（合规漏洞）。"""
        from mdm.models import LotStatus
        vals = {s.value for s in LotStatus}
        for need in ("received", "quarantine", "released", "expired", "rejected"):
            self.assertIn(need, vals)


class SeedResetSafetyTests(TestCase):
    """种子命令 `--reset` **只许删自己写的行**（数据血缘，`MetricSnapshot.origin`）。

    守的是一次真实缺陷（2026-11-18）：`seed_ops_analytics_demo._reset()` 里
    设备/物模型按 `OPSA-` 前缀保护，指标快照却是 `all().delete()` ——
    谁在有真实采集数据的库上跑一次 `--reset`，全部真实快照就没了，且不报错。

    三条断言分别对应三条"静默丢数据"的路径：
      1. 快照：真实行（origin=collect）必须还在；
      2. 定义：真实定义必须还在 —— `MetricSnapshot.metric` 是 CASCADE，
         删定义会把刚保护下来的真实快照顺手带走，保护等于白做；
      3. 种子行：必须自报 `origin=seed`，否则下次还是分不清，只能退回整表删。

    用一份**最小配置**跑命令（写临时 JSON）：真的走完整 `handle()` 路径，
    又不至于在测试库里生成几万行快照。
    """

    def _tiny_config(self):
        """最小可用配置：1 线 × 1 台设备 × 1 个公用设备，三个档位各一个指标。"""
        return {
            "generation": {"l3_hours": 2, "l3_step_min": 60,
                           "l2_hours": 1, "l2_step_min": 5,
                           "l1_hours": 1, "l1_step_min": 1,
                           "seed": 1, "missing_ratio": 0.0},
            "lines": [{"code": "LINE-01", "name": "测试一线", "workshop": "bag"}],
            "equipment_types": [{"type": "PAPER_BAG", "name": "制袋机",
                                 "category": "bag", "per_line": 1, "points": 2}],
            "shared_equipment": [],
            "metrics": [
                {"code": "seed.l3", "name": "演示 L3 指标", "source": "device",
                 "formula": "ratio", "unit": "%", "tier": "L3", "refresh_sec": 3600,
                 "owner": "测试", "base": 80, "spread": 2, "description": "测试用"},
                {"code": "seed.l2", "name": "演示 L2 指标", "source": "device",
                 "formula": "ratio", "unit": "%", "tier": "L2", "refresh_sec": 300,
                 "owner": "测试", "base": 70, "spread": 2, "description": "测试用"},
                {"code": "seed.l1", "name": "演示 L1 指标", "source": "device",
                 "formula": "count", "unit": "次", "tier": "L1", "refresh_sec": 10,
                 "owner": "测试", "base": 1, "spread": 1, "description": "测试用"},
            ],
        }

    def setUp(self):
        from decimal import Decimal

        from common.models import MetricSource, MetricTier
        from django.utils import timezone

        # 真实数据：定义用**业务通用码**（种子配置里没有），模拟已接入真实采集
        self.real_def = MetricDefinition.objects.create(
            code="oee", name="设备综合效率（OEE）", source_system=MetricSource.DEVICE,
            formula="ratio", unit="%", tier=MetricTier.L3, refresh_sec=3600)
        bucket = timezone.now().replace(second=0, microsecond=0)
        self.real_snap = MetricSnapshot.objects.create(
            metric=self.real_def, bucket_at=bucket, scope_key="ALL",
            value=Decimal("88.5"), sample_count=120, completeness=Decimal("1"),
            origin="collect")

    def _run_seed_reset(self):
        import json
        import tempfile
        from io import StringIO

        from django.core.management import call_command

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            json.dump(self._tiny_config(), f, ensure_ascii=False)
            path = f.name
        out = StringIO()
        call_command("seed_ops_analytics_demo", "--reset", "--config", path,
                     stdout=out)
        return out.getvalue()

    def test_reset_keeps_real_snapshots(self):
        self._run_seed_reset()
        self.assertTrue(
            MetricSnapshot.objects.filter(pk=self.real_snap.pk).exists(),
            "「--reset」删掉了真实采集的快照（origin=collect）—— 演示命令不能动真实数据")

    def test_reset_keeps_real_metric_definition(self):
        self._run_seed_reset()
        self.assertTrue(
            MetricDefinition.objects.filter(pk=self.real_def.pk).exists(),
            "「--reset」删掉了真实指标定义 —— 且 MetricSnapshot 是 CASCADE，会连带删掉真实快照")

    def test_seed_rows_self_report_origin_seed(self):
        self._run_seed_reset()
        seeded = MetricSnapshot.objects.filter(origin="seed")
        self.assertGreater(seeded.count(), 0,
                           "种子写的快照没有 origin=seed 标记：下次 --reset 还是只能整表删")
        # 反向：不能把所有行都打上 seed（那等于把真实行标成可删）
        self.assertEqual(MetricSnapshot.objects.exclude(origin="seed").count(), 1,
                         "真实行被标成了 seed —— 下一次 --reset 就会删掉它")
