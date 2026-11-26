"""车间可用机型（配置）与排产候选池的联动测试。

## 守什么

1. **配置优先**：某车间配了机型，候选池就只留那些机型（空机型仍无条件保留）；
2. **未配置时回退众数**，并在报告里标注 `filter_source=majority` ——
   不能悄悄用众数结果冒充"有配置"；
3. **空集合 ≠ 未配置**：`allowed_types()` 未配置返回 `None`，不是 `set()`。
   混起来会让一次误删把整个车间的候选池清空，而排产只会报"没有可用机台"。
4. 台账里多出来的机型要能被发现（`extra_in_ledger`）——那是**数据待清理**，
   不是代码该替人决定的事。
"""

from decimal import Decimal

from django.db import IntegrityError
from django.test import TestCase

from common.tests import BAG, FLEXO, WorldMixin
from mdm import machinetypes
from mdm.models import Machine, WorkshopMachineType


class MachineTypeConfigModelTests(TestCase):
    def test_unique_per_workshop_and_type(self):
        WorkshopMachineType.objects.create(workshop=BAG, machine_type="制袋机")
        with self.assertRaises(IntegrityError):
            WorkshopMachineType.objects.create(workshop=BAG, machine_type="制袋机")


class MachineTypeServiceTests(WorldMixin, TestCase):
    def test_unconfigured_returns_none_not_empty_set(self):
        """未配置必须是 None —— 空集会被下游理解成"一台都不许用"。"""
        self.assertIsNone(machinetypes.allowed_types(BAG))
        self.assertIsNone(machinetypes.allowed_types("bag"), "未配置车间应返回 None")

    def test_configured_returns_set(self):
        WorkshopMachineType.objects.create(workshop="bag", machine_type="制袋机")
        got = machinetypes.allowed_types("bag")
        self.assertEqual(got, {"制袋机"})
        self.assertIsInstance(got, set)

    def test_report_flags_ledger_extra(self):
        """台账里存在、配置里没有的机型必须被标出来（数据待清理）。"""
        Machine.objects.create(code="MT-TEST-1", name="测试制袋机", workshop="bag",
                               machine_type="制袋机", status="running")
        Machine.objects.create(code="MT-TEST-2", name="测试圆织机", workshop="bag",
                               machine_type="圆织机", status="running")
        WorkshopMachineType.objects.create(workshop="bag", machine_type="制袋机")
        row = [r for r in machinetypes.report() if r["workshop"] == "bag"][0]
        self.assertEqual(row["filter_source"], "config")
        self.assertIn("圆织机", row["extra_in_ledger"])


class CandidatePoolUsesConfigTests(WorldMixin, TestCase):
    """排产候选池：配了按配置，没配按众数。"""

    def _mk(self, ws, mtype, code):
        return Machine.objects.create(code=code, name=code, workshop=ws,
                                      machine_type=mtype, status="running",
                                      rated_speed=Decimal("0"))

    def test_config_excludes_other_types(self):
        from mes.views import _candidate_pools

        self._mk("bag", "制袋机", "MT-CFG-1")
        self._mk("bag", "圆织机", "MT-CFG-2")
        WorkshopMachineType.objects.create(workshop="bag", machine_type="制袋机")
        pools, report = _candidate_pools()
        codes = [m.code for m in pools.get("bag", [])]
        self.assertIn("MT-CFG-1", codes)
        self.assertNotIn("MT-CFG-2", codes, "配置外的机型没有被排除")
        row = [r for r in report if r["workshop"] == "bag"][0]
        self.assertEqual(row["filter_source"], "config")
        self.assertEqual(row["allowed_types"], ["制袋机"])

    def test_empty_machine_type_is_kept(self):
        """空机型无条件保留（缺失证据 ≠ 否定证据）。"""
        from mes.views import _candidate_pools

        self._mk("flexo", "柔印机", "MT-CFG-3")
        self._mk("flexo", "", "MT-CFG-4")
        WorkshopMachineType.objects.create(workshop="flexo", machine_type="柔印机")
        pools, _ = _candidate_pools()
        codes = [m.code for m in pools.get("flexo", [])]
        self.assertIn("MT-CFG-4", codes, "空机型被错误排除了")

    def test_falls_back_to_majority_without_config(self):
        """未配置时回退众数，并且必须自报家门 `filter_source=majority`。"""
        from mes.views import _candidate_pools

        for i in range(3):
            self._mk("print", "凹印机", f"MT-MAJ-{i}")
        self._mk("print", "复合机", "MT-MAJ-X")
        pools, report = _candidate_pools()
        row = [r for r in report if r["workshop"] == "print"][0]
        self.assertEqual(row["filter_source"], "majority")
        codes = [m.code for m in pools.get("print", [])]
        self.assertNotIn("MT-MAJ-X", codes, "众数过滤没有排除异类机型")
