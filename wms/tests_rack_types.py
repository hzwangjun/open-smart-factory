from django.test import TestCase
from django.contrib.auth import get_user_model

from common.models import DictItem, DictType
from wms.models import AsrsRackConfig, Location
from wms.rack_views import _validate_rack, _rack_row


class RackTypeTests(TestCase):
    def setUp(self):
        self.group = DictType.objects.get(code="asrs_rack_type")
        self.rack = AsrsRackConfig.objects.create(
            library="type_test", zone="T", short="T", name="测试库",
            kind="stacker", type_code="stacker", cols=1, rows=1, depths=1,
            levels=1, w_mm=1000, d_mm=1000, h_mm=1000)

    def test_custom_type_uses_explicit_base_and_is_serialized(self):
        DictItem.objects.create(dict_type=self.group, code="shuttle", label="穿梭库", value="multi")
        errors, clean = _validate_rack({"type_code": "shuttle"}, self.rack)
        self.assertEqual(errors, [])
        self.assertEqual((clean["type_code"], clean["kind"]), ("shuttle", "multi"))
        for key, value in clean.items():
            setattr(self.rack, key, value)
        self.rack.save()
        self.assertEqual(_rack_row(AsrsRackConfig.objects.get(pk=self.rack.pk))["type_code"], "shuttle")
        errors, clean = _validate_rack({"kind": "multi"}, self.rack)
        self.assertEqual(errors, [])
        self.assertEqual(clean["type_code"], "shuttle")

    def test_invalid_mapping_disabled_and_mismatched_kind_are_rejected(self):
        item = DictItem.objects.create(dict_type=self.group, code="custom", label="自定义", value="unknown")
        self.assertTrue(_validate_rack({"type_code": "custom"}, self.rack)[0])
        item.value = "multi"
        item.is_active = False
        item.save()
        self.assertTrue(_validate_rack({"type_code": "custom"}, self.rack)[0])
        item.is_active = True
        item.save()
        self.assertTrue(_validate_rack({"type_code": "custom", "kind": "stacker"}, self.rack)[0])

    def test_existing_type_remains_usable_when_disabled_and_legacy_kind_works(self):
        DictItem.objects.filter(dict_type=self.group, code="stacker").update(is_active=False)
        self.assertEqual(_validate_rack({"type_code": "stacker"}, self.rack)[0], [])
        errors, clean = _validate_rack({"kind": "multi"}, self.rack)
        self.assertEqual(errors, [])
        self.assertEqual(clean["type_code"], "multi")

    def test_existing_locations_block_change_of_base(self):
        # Existence of a location, not its content, protects the base-workflow change.
        from unittest.mock import patch
        with patch.object(Location.objects, "filter") as query:
            query.return_value.exists.return_value = True
            errors, _ = _validate_rack({"kind": "multi"}, self.rack)
        self.assertTrue(errors)

    def test_create_via_api_and_read_back(self):
        DictItem.objects.create(dict_type=self.group, code="shuttle", label="穿梭库", value="multi")
        user = get_user_model().objects.create_superuser(username="rack_types", password="test")
        self.client.force_login(user)
        response = self.client.post("/api/v1/wms/asrs/racks/", {
            "library": "api_type_test", "zone": "Q", "short": "Q", "name": "测试穿梭库",
            "type_code": "shuttle", "cols": 1, "rows": 1, "depths": 1,
            "levels": 1, "w_mm": 1000, "d_mm": 1000, "h_mm": 1000,
        }, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()["data"]
        self.assertEqual((data["type_code"], data["kind"]), ("shuttle", "multi"))
        response = self.client.get(f'/api/v1/wms/asrs/racks/{data["id"]}/')
        self.assertEqual(response.json()["data"]["type_code"], "shuttle")

    def test_legacy_orm_creation_uses_kind(self):
        self.rack.pk = None
        self.rack.library = "legacy_multi"
        self.rack.kind = "multi"
        self.rack.type_code = ""
        self.rack.save()
        self.assertEqual(AsrsRackConfig.objects.get(library="legacy_multi").type_code, "multi")
