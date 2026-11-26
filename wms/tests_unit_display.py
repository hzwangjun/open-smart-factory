from django.test import TestCase

from common.tests import WorldMixin, make_user
from wms.services import wms_service


class UnitDisplayTests(WorldMixin, TestCase):
    def test_inventory_and_movement_preserve_codes_and_display_units(self):
        self.client.force_login(make_user("qa_uom_display", superuser=True))
        wms_service.inbound("QA-UOM", self.loc_finished, 1, batch_no="CODE", unit="piece")
        wms_service.inbound("QA-UOM", self.loc_finished, 1, batch_no="LABEL", unit="个")
        wms_service.inbound("QA-UOM", self.loc_finished, 1, batch_no="UNKNOWN", unit="custom")
        for path in ("inventories", "movements"):
            response = self.client.get(f"/api/v1/wms/{path}/?material_code=QA-UOM")
            self.assertEqual(response.status_code, 200)
            rows = {row["batch_no"]: row for row in response.json()["results"]}
            self.assertEqual((rows["CODE"]["unit"], rows["CODE"]["unit_display"]), ("piece", "个"))
            self.assertEqual(rows["LABEL"]["unit_display"], "个")
            self.assertEqual(rows["UNKNOWN"]["unit_display"], "custom")
