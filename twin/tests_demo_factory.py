from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from mdm.models import Machine
from openplatform.models import DataPoint, Device, TelemetrySample
from wms.asrs_spec import location_code
from wms.models import AsrsRackConfig, AsrsRackSlotLayout, Location, Warehouse
from .asrs_slot_mapping import summarize_rack_slots
from .component_views import runtime_payload
from .models import (TwinPointBinding, TwinSceneDraft, TwinScreenPublish,
                     TwinScreenScene)


def run_command(name, *options, **kwargs):
    out = StringIO()
    call_command(name, *options, stdout=out, **kwargs)
    return out.getvalue()


class FourwayDemoTests(TestCase):
    def setUp(self):
        self.rack = AsrsRackConfig.objects.get(library="multishuttle")
        self.rack.rows = self.rack.levels = self.rack.depths = 1
        self.rack.cols = 3
        self.rack.is_active = True
        self.rack.save()

    def location(self, library):
        wh = Warehouse.objects.create(code="WH-ASRS-01", wtype="asrs", name="演示立库")
        return Location.objects.create(
            warehouse=wh, code=location_code(self.rack.zone, 1, 1, 1, 1),
            zone=self.rack.zone, row=1, col=1, layer=1, depth=1, status="locked", library=library)

    def test_preview_never_writes_and_apply_is_explicit(self):
        self.assertIn("缺少 3", run_command("twin_demo_run", "--fourway"))
        with self.assertRaises(CommandError):
            run_command("twin_demo_run", "--apply")
        self.assertFalse(Warehouse.objects.filter(code="WH-ASRS-01").exists())

    @override_settings(ASRS_SLOT_LAYOUT_ENABLED=True)
    def test_add_only_missing_skip_physical_gap_preserve_locked(self):
        old = self.location("multishuttle")
        AsrsRackSlotLayout.objects.create(rack=self.rack, excluded_slots=[[1, 2, 1, 1]])
        for expected in (1, 0):
            self.assertIn(f"新增 {expected} 个", run_command("twin_demo_run", "--fourway", "--apply"))
        old.refresh_from_db()
        self.assertEqual(old.status, "locked")
        self.assertEqual(summarize_rack_slots(self.rack)["matched"], 2)
        self.assertEqual(list(Location.objects.order_by("col").values_list("col", flat=True)), [1, 3])

    def test_full_size_rack_preview_and_repeated_apply(self):
        self.rack.cols, self.rack.rows, self.rack.levels, self.rack.depths = 68, 4, 12, 2
        self.rack.save()
        self.assertIn("缺少 6528", run_command("twin_demo_run", "--fourway"))
        self.assertFalse(Location.objects.exists())
        self.assertIn("新增 6528 个", run_command("twin_demo_run", "--fourway", "--apply"))
        self.assertIn("新增 0 个", run_command("twin_demo_run", "--fourway", "--apply"))
        self.assertEqual(summarize_rack_slots(self.rack)["matched"], 6528)

    def test_no_implicit_reassignment_or_partial_inserts(self):
        old = self.location("")
        for library in ("", "stacker_a", "multishuttle"):
            old.library = library
            if library == "multishuttle":
                old.col = 2
            old.save()
            with self.assertRaises(CommandError):
                run_command("twin_demo_run", "--fourway", "--apply")
            old.refresh_from_db()
            self.assertEqual(old.library, library)
            self.assertEqual(Location.objects.count(), 1)


class LiveFactoryTests(TestCase):
    def setUp(self):
        User.objects.create_superuser("qa_factory")
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))

    def seed(self, *args):
        run_command("seed_twin_demo", "--live-factory", *args)
        return TwinSceneDraft.objects.get(asset__code="DEMO-TWIN-FACTORY")

    def test_factory_has_real_runtime_values_edges_and_repeatable_ticks(self):
        draft = self.seed()
        scene = TwinScreenScene.objects.get(target="twin")
        self.assertEqual(scene.version, draft.compiled_version)
        self.assertEqual(len(draft.document["process"]["elements"]["edges"]), 3)
        self.assertEqual(TwinPointBinding.objects.count(), 4)
        self.assertEqual(Machine.objects.filter(space_zone__isnull=False).count(), 4)
        rows = [r for r in runtime_payload(scene.version)["components"] if r["device_code"]]
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["behaviors"] and not r["values"]["temperature"]["stale"] for r in rows))
        self.assertEqual(DataPoint.objects.count(), 24)
        temp = DataPoint.objects.filter(identifier="temperature").first()
        before = temp.num_value
        run_command("twin_demo_run")
        temp.refresh_from_db()
        self.assertNotEqual(temp.num_value, before)
        self.assertEqual(TelemetrySample.objects.count(), 48)
        self.assertEqual(self.seed().compiled_version_id, scene.version_id)
        self.assertEqual(TwinScreenPublish.objects.count(), 1)

    @patch("twin.management.commands.twin_demo_run.sleep")
    def test_pause_fault_and_recovery_continue_after_restart(self, sleep):
        self.seed()
        machine = Machine.objects.get(code="DEMO-TWIN-M4")
        device = machine.iot_devices.get()
        self.assertEqual(machine.status, "standby")
        run_command("twin_demo_run", "--ticks", "5", "--interval", "1")
        self.assertEqual(sleep.call_count, 4)
        machine.refresh_from_db()
        self.assertEqual(machine.status, "fault")
        self.assertEqual(device.datapoints.get(identifier="alarm").num_value, 1)
        self.assertEqual(device.datapoints.get(identifier="count").num_value, 0)
        run_command("twin_demo_run", "--ticks", "4")
        machine.refresh_from_db()
        self.assertEqual(machine.status, "running")
        self.assertEqual(device.datapoints.get(identifier="alarm").num_value, 0)
        self.assertGreater(device.datapoints.get(identifier="count").num_value, 0)

    def test_preserve_user_publish_and_edits(self):
        draft = self.seed("--no-publish")
        self.assertFalse(TwinScreenScene.objects.exists())
        original = TwinScreenScene.objects.create(target="twin", version=draft.compiled_version)
        self.seed()
        with self.assertRaises(CommandError):
            self.seed("--force")
        self.assertFalse(TwinScreenPublish.objects.exists())
        draft.document["name"] = "用户编辑的场景"
        draft.revision += 1
        draft.save()
        self.assertEqual(self.seed().document["name"], "用户编辑的场景")
        self.assertEqual(TwinScreenScene.objects.get(target="twin").pk, original.pk)
        self.assertFalse(TwinScreenPublish.objects.exists())

    def test_do_not_adopt_unmarked_devices_or_machines(self):
        with self.assertRaises(CommandError):
            run_command("twin_demo_run")
        self.seed()
        machine = Machine.objects.order_by("pk").last()
        machine.remark = ""
        machine.save()
        with self.assertRaises(CommandError):
            run_command("twin_demo_run")
        self.assertEqual(TelemetrySample.objects.count(), 24)
        self.assertEqual(Device.objects.count(), 4)
