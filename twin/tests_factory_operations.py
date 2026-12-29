from datetime import timedelta
from pathlib import Path

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from common.tests import BAG, FLEXO, WorldMixin, as_workshops, make_work_order
from mdm.models import ProcessStep
from mes.models import DispatchList, TocConstraint
from openplatform.models import Device, ThingModel

from .component_views import runtime_payload, state
from .models import (TwinAssetComponent, TwinAssetVersion, TwinComponentBinding,
                     TwinModelAsset)


class FactoryOperationsTests(WorldMixin, TestCase):
    def setUp(self):
        self.wo = make_work_order(self.order_flexo, FLEXO, status="running", with_dispatch=False)
        self.step = ProcessStep.objects.create(route=self.route, seq=1, name="印刷", workshop=FLEXO)
        self.version = TwinAssetVersion.objects.create(
            asset=TwinModelAsset.objects.create(code="factory", name="示例工厂"),
            version_no="v1", file_sha256="0"*64, status="published", published_at=timezone.now())
        self.machine_node = self.bind(1, machine=self.m_flexo)
        self.device = Device.objects.create(code="test", name="示例印刷机", machine=self.m_flexo,
                                            thing_model=ThingModel.objects.create(code="press", name="示例物模型"))
        self.device_node = self.bind(2, device=self.device)

    def bind(self, index, **fields):
        component = TwinAssetComponent.objects.create(
            asset_version=self.version, name="示例", node_index=index, comp_id=f"part{index}",
            path=f"/part{index}", path_hash=f"{index:016x}")
        TwinComponentBinding.objects.create(component=component, **fields)
        return component

    def dispatch(self, number, **kwargs):
        params = dict(work_order=self.wo, workshop=FLEXO, machine=self.m_flexo,
                      status="running", step=self.step, plan_qty=40, done_qty=5)
        return DispatchList.objects.create(dispatch_no=number, **{**params, **kwargs})

    def primary(self):
        return TocConstraint.objects.create(
            workshop=FLEXO, object_type="machine", object_ref=self.m_flexo.code,
            constraint_type="capacity", status="active", is_primary=True, rationale="示例人工核对",
            activated_on=timezone.localdate(), confirmed_at=timezone.now(), review_on=timezone.localdate())

    def screen(self):
        return {r["id"]: r["business"] for r in runtime_payload(self.version)["components"]}

    def ops(self):
        return self.screen()[self.machine_node.pk]["operations"]

    def test_progress_is_per_dispatch_and_not_an_implicit_editor_binding(self):
        self.dispatch("PAUSE", status="paused", plan_qty=0, step=None)
        self.dispatch("ACTIVE")
        self.dispatch("ASSIGNED", status="assigned")
        self.dispatch("DONE", status="done")
        self.primary()
        data = self.screen()
        self.assertEqual(data[self.device_node.pk], data[self.machine_node.pk])
        self.assertIsNone(state(self.device_node)["business"])
        ops = data[self.machine_node.pk]["operations"]
        self.assertIs(ops["bottleneck"], True)
        self.assertEqual(ops, state(self.device_node, runtime=True)["business"]["operations"])
        self.assertIn("主瓶颈", ops["summary"])
        self.assertIn("12.5%", ops["summary"])
        self.assertIn("共 2 张", ops["summary"])
        self.assertEqual([r["dispatch_no"] for r in ops["orders"]], ["ACTIVE", "PAUSE"])
        first, paused = ops["orders"]
        self.assertEqual(first["wo_no"], self.wo.wo_no)
        self.assertEqual(first["step_name"], self.step.name)
        self.assertEqual(first["progress_pct"], 12.5)
        self.assertIsNone(paused["progress_pct"])
        self.assertIsNone(paused["step_name"])
        self.assertNotIn("operations", state(self.machine_node)["business"])

    def test_scope_and_invalid_dispatch_do_not_leak(self):
        self.dispatch("OTHER", workshop=BAG)
        self.dispatch("LOCAL")
        self.primary()
        for allowed in (set(), {BAG}):
            with as_workshops(allowed):
                self.assertEqual(list(self.screen().values()), [None, None])
        with as_workshops({FLEXO}):
            self.assertEqual([r["dispatch_no"] for r in self.ops()["orders"]], ["LOCAL"])
        self.wo.status = "done"
        self.wo.save()
        self.assertEqual(self.ops()["orders"], [])

    def test_never_guess_a_bottleneck(self):
        self.dispatch("ACTIVE")
        self.assertIsNone(self.ops()["bottleneck"])
        self.assertFalse(TocConstraint.objects.exists())
        item = self.primary()
        for changes in (dict(workshop=BAG), dict(object_ref=self.m_bag.code), dict(is_primary=False),
                        dict(object_type="team"), dict(constraint_type="policy"),
                        dict(review_on=timezone.localdate() - timedelta(days=1)),
                        dict(activated_on=timezone.localdate() + timedelta(days=1))):
            with self.subTest(**changes):
                TocConstraint.objects.filter(pk=item.pk).update(**changes)
                self.assertIsNone(self.ops()["bottleneck"])
                item.save()

    def test_queries_do_not_grow_per_dispatch_or_machine(self):
        self.dispatch("FIRST")
        with CaptureQueriesContext(connection) as first:
            self.screen()
        self.bind(3, machine=self.m_bag)
        self.dispatch("BAG", machine=self.m_bag, workshop=BAG, step=None)
        for i in range(8):
            self.dispatch(f"MANY{i}")
        with CaptureQueriesContext(connection) as many:
            data = self.screen()
        self.assertEqual(len(data[self.machine_node.pk]["operations"]["orders"]), 9)
        self.assertEqual(len(first), len(many))

    def test_contract_fields_match_runtime(self):
        self.dispatch("A")
        ops = self.ops()
        doc = (Path(__file__).resolve().parents[1] / "docs/twin_factory_operations.md").read_text(encoding="utf-8")
        fields = {line.split("`")[1] for line in doc.splitlines() if line.startswith("| `")}
        self.assertEqual(fields, set(ops) | set(ops["orders"][0]))
        self.assertTrue(doc.splitlines()[0].endswith("v1.0"))
