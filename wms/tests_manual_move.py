from decimal import Decimal
from django.test import TestCase
from common.tests import WorldMixin, make_user, FLEXO, BAG
from dashboard.roles import sync_roles
from wms.models import Inventory, Location, StockMovement, Warehouse, WarehouseTask
from wms.services import wms_service, create_transfer_order, confirm_transfer_order, create_move_tasks


class ManualMoveTests(WorldMixin, TestCase):
    def setUp(self):
        sync_roles()
        self.user = make_user("qa_manual_move", role="仓管员", workshops=[FLEXO])
        self.client.force_login(self.user)
        self.source = Location.objects.create(warehouse=self.wh_flexo, code="QA-MANUAL-SRC")
        self.target = Location.objects.create(warehouse=self.wh_flexo, code="QA-MANUAL-DST")
        wms_service.inbound("QA-MANUAL-MAT", self.source, 3, batch_no="A", unit="kg")
        wms_service.inbound("QA-MANUAL-MAT", self.source, 4, batch_no="B", unit="kg")
        order = create_transfer_order(self.wh_flexo, self.wh_flexo, [{
            "material_code": "QA-MANUAL-MAT", "unit": "kg", "plan_qty": 5,
            "from_location": self.source, "to_location": self.target}], source_no="QA-MANUAL")
        confirm_transfer_order(order)
        self.task = create_move_tasks(order)[0]
        self.url = f"/api/v1/wms/tasks/{self.task.pk}/manual-complete/"

    def test_manual_move_visible_and_preserves_batches(self):
        row = next(t for t in self.client.get("/api/v1/wms/task-pool/").json()["tasks"] if t["id"] == self.task.pk)
        self.assertTrue(row["can_manual_complete"])
        response = self.client.post(self.url, {}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.task.refresh_from_db()
        self.assertEqual((self.task.status, self.task.executor), ("done", "human:qa_manual_move"))
        self.assertEqual(dict(Inventory.objects.filter(location=self.target, material_code="QA-MANUAL-MAT").values_list("batch_no", "quantity")), {"A": Decimal("3"), "B": Decimal("2")})
        self.assertEqual(self.client.post(self.url, {}, content_type="application/json").status_code, 400)
        self.assertEqual(StockMovement.objects.filter(material_code="QA-MANUAL-MAT", ref_type="transfer").count(), 4)

    def test_locked_target_rolls_back_claim_and_inventory(self):
        self.target.status = "locked"
        self.target.save(update_fields=["status"])
        response = self.client.post(self.url, {}, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        self.task.refresh_from_db()
        self.assertEqual((self.task.status, self.task.executor), ("pending", ""))
        self.assertFalse(StockMovement.objects.filter(material_code="QA-MANUAL-MAT", ref_type="transfer").exists())

    def test_device_assigned_task_is_not_available_or_mutable(self):
        self.task.status = "assigned"
        self.task.executor = "wcs:DEVICE"
        self.task.save(update_fields=["status", "executor"])
        row = next(t for t in self.client.get("/api/v1/wms/task-pool/").json()["tasks"] if t["id"] == self.task.pk)
        self.assertFalse(row["can_manual_complete"])
        self.assertEqual(self.client.post(self.url, {}, content_type="application/json").status_code, 400)
        self.assertFalse(StockMovement.objects.filter(material_code="QA-MANUAL-MAT", ref_type="transfer").exists())

    def test_user_without_stock_permission_cannot_complete(self):
        self.client.force_login(make_user("qa_no_move", workshops=[FLEXO]))
        row = next(t for t in self.client.get("/api/v1/wms/task-pool/").json()["tasks"] if t["id"] == self.task.pk)
        self.assertFalse(row["can_manual_complete"])
        self.assertEqual(self.client.post(self.url, {}, content_type="application/json").status_code, 403)

    def test_cross_workshop_destination_is_not_authorized(self):
        from django.contrib.auth.models import Permission
        restricted = make_user("qa_restricted_move", workshops=[FLEXO])
        restricted.user_permissions.add(Permission.objects.get(content_type__app_label="wms", codename="add_stockmovement"))
        self.client.force_login(restricted)
        self.task.to_location = self.loc_bag
        self.task.save(update_fields=["to_location"])
        row = next(t for t in self.client.get("/api/v1/wms/task-pool/").json()["tasks"] if t["id"] == self.task.pk)
        self.assertFalse(row["can_manual_complete"])
        self.assertEqual(self.client.post(self.url, {}, content_type="application/json").status_code, 400)

    def test_readonly_role_overrides_stock_permission(self):
        from django.contrib.auth.models import Group
        self.user.groups.add(Group.objects.get(name="只读访客"))
        row = next(t for t in self.client.get("/api/v1/wms/task-pool/").json()["tasks"] if t["id"] == self.task.pk)
        self.assertFalse(row["can_manual_complete"])
        self.assertEqual(self.client.post(self.url, {}, content_type="application/json").status_code, 403)

    def test_external_warehouse_is_not_manually_writable(self):
        self.wh_flexo.stock_owner = "external"
        self.wh_flexo.save(update_fields=["stock_owner"])
        row = next(t for t in self.client.get("/api/v1/wms/task-pool/").json()["tasks"] if t["id"] == self.task.pk)
        self.assertFalse(row["can_manual_complete"])
        self.assertEqual(self.client.post(self.url, {}, content_type="application/json").status_code, 400)
        self.assertFalse(StockMovement.objects.filter(material_code="QA-MANUAL-MAT", ref_type="transfer").exists())

    def test_mismatched_task_unit_cannot_change_inventory(self):
        self.task.unit = "个"
        self.task.save(update_fields=["unit"])
        self.task.transfer_line.unit = "个"
        self.task.transfer_line.save(update_fields=["unit"])
        response = self.client.post(self.url, {}, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("单位", response.json()["detail"])
        self.task.refresh_from_db()
        self.assertEqual((self.task.status, self.task.executor), ("pending", ""))
        self.assertFalse(StockMovement.objects.filter(material_code="QA-MANUAL-MAT", ref_type="transfer").exists())
