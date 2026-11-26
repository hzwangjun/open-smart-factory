from django.test import TestCase
from openplatform.tests import OpenFixture, login, BAG


class DeviceMonitorScopeTests(OpenFixture, TestCase):
    def test_monitor_reads_only_authorized_device(self):
        login(self.client, "qa_monitor_scope", role="车间主任", workshops=[BAG])
        for suffix in ("properties", "history"):
            own = self.client.get(f"/api/v1/open/devices/{self.dev_bag.id}/{suffix}/")
            other = self.client.get(f"/api/v1/open/devices/{self.dev_flexo.id}/{suffix}/")
            self.assertEqual(own.status_code, 200, own.content)
            self.assertEqual(other.status_code, 404, other.content)
        data = self.client.get(f"/api/v1/open/devices/{self.dev_bag.id}/properties/").json()
        self.assertIn("quality", data["device"])
        self.assertTrue(all("collected_at" in row for row in data["properties"]))
