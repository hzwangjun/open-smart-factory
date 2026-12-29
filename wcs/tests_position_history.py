"""Device tracks use a separate, scoped read path and never advance snapshots."""

from datetime import datetime, timezone
from pathlib import Path
import time
from unittest.mock import patch

from django.db import IntegrityError
from django.test import TestCase, override_settings

from common.tests import make_user
from wcs import positions
from wcs.models import EquipmentPositionSample, WcsEquipment
from wms.models import Warehouse


@override_settings(WCS_POSITION_DATABASE_ENABLED=True)
class PositionHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = make_user("qa_track", superuser=True)
        cls.eq = WcsEquipment.objects.create(
            code="QA-SHUTTLE", name="测试四向车", equipment_type="shuttle")
        cls.base = "/api/v1/wcs/equipments/"
        cls.url = cls.base + cls.eq.code + "/trajectory/"
        cls.report = cls.base + cls.eq.code + "/position/"

    def setUp(self):
        self.client.force_login(self.user)
        self.now = int(time.time()) - 1

    def put(self, seconds_ago=0, x=0, source="iot"):
        return positions.put(self.eq.code, x, 2, 3, ts=self.now-seconds_ago, source=source)

    def track(self, **params):
        response = self.client.get(self.url, {"source": "iot", **params})
        self.assertEqual(response.status_code, 200)
        return response.json()["data"]

    def test_contract_live_report_and_read_only_history(self):
        response = self.client.post(self.report, {"x": 2, "y": -3, "source": "agv_rcs"},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200)
        data = self.track(source="agv_rcs")
        self.assertEqual(set(data), {"points", "code", "source", "truncated", "forecast"})
        self.assertEqual((data["code"], data["source"]), (self.eq.code, "agv_rcs"))
        point, = data["points"]
        self.assertEqual(set(point), {"x", "y", "z", "ts"})
        self.assertEqual((point["x"], point["y"], point["z"]), (2, -3, 0))
        self.assertIsNotNone(datetime.fromisoformat(point["ts"]).tzinfo)
        self.assertFalse(data["forecast"]["available"])
        self.assertFalse(data["truncated"])
        self.assertEqual(self.client.post(self.url).status_code, 405)
        contract = Path("docs/asrs_component.md").read_text(encoding="utf-8")
        self.assertTrue("v1.14" in contract.splitlines()[0], "轨迹契约未更新版本")
        self.assertTrue(self.url.replace(self.eq.code, "<code>") in contract, "轨迹路由未登记")
        section = contract.split("## 本轮变更 v1.14")[-1]
        for key in [*data, *point, "data", "seconds", "horizon", "end"]:
            self.assertTrue(f"`{key}`" in section, f"轨迹契约缺少 {key}")
        for key in [str(positions.QUERY_LIMIT), str(positions.MAX_SAMPLES), "motion_forecast.md"]:
            self.assertTrue(key in section, f"轨迹契约缺少 {key}")

    def test_out_of_order_and_equal_timestamps_keep_one_source_per_sample(self):
        self.put(0, 9)
        self.put(20, 2)
        self.put(20, 4)
        self.put(20, 5, "sim")
        self.assertEqual([p["x"] for p in self.track()["points"]], [4, 9])
        self.assertEqual([p["x"] for p in self.track(source="sim")["points"]], [5])
        self.assertEqual(self.track(source="SIM")["points"], [])
        self.assertEqual(positions.get(self.eq.code)["x"], 9)
        self.assertEqual(self.eq.position_samples.count(), 3)

    def test_history_supports_a_previous_window_without_reviving_live_position(self):
        for age in [400, 700, 701, 399]:
            self.put(age, age)
        end = datetime.fromtimestamp(self.now-400, timezone.utc).isoformat()
        self.assertEqual(positions.snapshot(), [])
        data = self.track(end=end, seconds=300)
        self.assertEqual([p["x"] for p in data["points"]], [700, 400])
        self.assertEqual(self.track(seconds=300)["points"], [])
        self.assertEqual(len(self.track(seconds=86400)["points"]), 4)
        self.assertEqual(positions.snapshot(), [])

    def test_expiry_is_enforced_when_reading_and_on_next_write(self):
        old = self.now - positions.RETENTION_SECONDS - 60
        EquipmentPositionSample.objects.create(equipment=self.eq, timestamp=old,
                                               source="iot", x=0, y=0, z=0)
        end = datetime.fromtimestamp(old, timezone.utc).isoformat()
        self.assertEqual(self.track(end=end)["points"], [])
        self.put(1)
        self.put(positions.RETENTION_SECONDS + 10)
        self.assertEqual(self.eq.position_samples.count(), 1)
        self.assertEqual(self.eq.position_samples.get().timestamp, self.now-1)

    @patch.object(positions, "MAX_SAMPLES", 4)
    @patch.object(positions, "QUERY_LIMIT", 2)
    def test_pruning_is_per_device_and_query_truncation_keeps_newest_points(self):
        other = WcsEquipment.objects.create(code="QA-OTHER", name="辅助车", equipment_type="shuttle")
        positions.put(other.code, 9, 9, source="iot")
        for age in [1, 3, 2, 4, 0, 8]:
            self.put(age, age)
        self.assertEqual(other.position_samples.count(), 1)
        self.assertEqual(self.eq.position_samples.count(), 4)
        data = self.track()
        self.assertTrue(data["truncated"])
        self.assertEqual([p["x"] for p in data["points"]], [1, 0])
        self.put(0, 8, "sim")
        self.assertEqual(self.eq.position_samples.count(), 4)

    def test_atomic_rollback_if_history_write_fails(self):
        self.put(1, 1)
        with patch.object(EquipmentPositionSample.objects, "bulk_create", side_effect=IntegrityError):
            with self.assertRaises(IntegrityError):
                self.put(0, 9)
        self.assertEqual(positions.get(self.eq.code)["x"], 1)
        self.assertEqual(self.eq.position_samples.count(), 1)

    def test_forecast_receives_only_the_requested_source_and_horizon(self):
        for age in range(12):
            self.put(age, 12-age)
            self.put(age, -50, "sim")
        before = positions.get(self.eq.code)
        data = self.track(horizon=3)
        self.assertTrue(data["forecast"]["available"])
        self.assertEqual(data["forecast"]["horizon_s"], 3)
        self.assertEqual(data["forecast"]["origin_ts"], data["points"][-1]["ts"])
        self.assertEqual(positions.get(self.eq.code), before)

    def test_report_cannot_spoof_telemetry_or_write_invalid_samples(self):
        for source in ["iot", " IOT ", False, [], "x"*65, "bad\n"]:
            response = self.client.post(self.report, {"x": 1, "y": 1, "source": source},
                                        content_type="application/json")
            self.assertEqual(response.status_code, 400)
        for args in [dict(x=True), dict(x=float("nan")), dict(x=1, ts=float("inf")),
                     dict(x=1, ts=time.time()+10), dict(x=1, z=-10001)]:
            with self.assertRaises(ValueError):
                positions.put(self.eq.code, y=0, **args)
        self.assertIsNone(positions.get(self.eq.code))
        self.assertFalse(self.eq.position_samples.exists())

    def test_bad_parameters_and_missing_equipment(self):
        self.assertEqual(self.client.get(self.url).status_code, 400)
        for params in [dict(source=" "), dict(source="X"*65), dict(end="2025-06-01T01:02:03"),
                       dict(end="bad"), dict(seconds=0), dict(seconds=86401), dict(horizon=0),
                       dict(horizon=11), dict(seconds="1.1"), dict(horizon="NaN")]:
            with self.subTest(params=params):
                response = self.client.get(self.url, {"source": "iot", **params})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(self.base+"unknown/trajectory/?source=iot").status_code, 404)
        self.client.logout()
        self.assertIn(self.client.get(self.url, {"source": "iot"}).status_code, [401, 403])

    def test_historical_and_live_visibility_use_warehouse_scope(self):
        warehouse = Warehouse.objects.create(code="QA-LIMIT", name="受限仓", workshop="flexo")
        self.eq.warehouse = warehouse
        self.eq.save()
        self.put()
        self.client.force_login(make_user("track_bag", workshops=["bag"]))
        self.assertEqual(self.client.get(self.url, {"source": "iot"}).status_code, 404)
        self.assertEqual(self.client.get(self.base+"positions/").json()["count"], 0)
        self.assertEqual(self.client.post(self.report, {"x": 0, "y": 0}).status_code, 404)
        self.client.force_login(make_user("track_flexo", workshops=["flexo"]))
        self.assertEqual(len(self.track()["points"]), 1)
        self.assertEqual(self.client.get(self.base+"positions/").json()["count"], 1)

    @override_settings(WCS_POSITION_DATABASE_ENABLED=False)
    def test_memory_fallback_does_not_claim_history(self):
        self.addCleanup(positions.clear)
        self.put()
        self.assertEqual(self.client.get(self.url, {"source": "iot"}).status_code, 503)
        self.assertFalse(self.eq.position_samples.exists())
