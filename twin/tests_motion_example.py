from pathlib import Path

from django.test import TestCase
from common.tests import make_user
from wcs.models import EquipmentLatestPosition, EquipmentPositionSample


class ExampleTrackTests(TestCase):
    def test_example_uses_forecast_without_creating_equipment_samples(self):
        url = "/api/v1/twin/motion-example/"
        self.assertIn(self.client.get(url).status_code, [401, 403])
        self.client.force_login(make_user("qa_motion", superuser=True))
        self.assertEqual(self.client.get(url, {"horizon": 11}).status_code, 400)
        data = self.client.get(url, {"horizon": 8}).json()["data"]
        self.assertEqual(set(data), {"code", "source", "points", "forecast", "truncated"})
        self.assertEqual((data["code"], data["source"]), ("DEMO-CART", "sim"))
        self.assertTrue(data["forecast"]["available"], data["forecast"]["reason"])
        self.assertEqual(len(data["forecast"]["points"]), 8)
        self.assertEqual(data["forecast"]["origin_ts"], data["points"][-1]["ts"])
        self.assertFalse(EquipmentPositionSample.objects.exists())
        self.assertFalse(EquipmentLatestPosition.objects.exists())
        doc = (Path(__file__).resolve().parents[1] / "docs/iot_motion.md").read_text("utf8")
        for key in (url, "horizon", data["code"], data["source"], "v1.1"):
            self.assertTrue(key in doc, "示例轨迹契约遗漏 " + key)
