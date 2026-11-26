"""孪生配置（M3）：图元 ↔ IoT 点位绑定，存草稿表 document['bindings']（不新建表）。"""

from django.test import TestCase
from django.utils import timezone

from common.tests import FLEXO, make_user
from mdm.models import Machine
from openplatform.models import DataPoint, Device, ThingModel
from twin.models import TwinPointBinding


class TwinConfigTests(TestCase):
    URL = "/api/v1/twin/config/"

    @classmethod
    def setUpTestData(cls):
        cls.machine = Machine.objects.create(
            code="QA-M3-M1", name="M3 测试机台", workshop=FLEXO)
        # Device.thing_model 是 NOT NULL（设备必须挂在物模型下），测试里先建一个
        cls.model = ThingModel.objects.create(code="QA-M3-TM", name="M3 物模型")
        cls.device = Device.objects.create(code="QA-M3-D1", name="M3 设备",
                                           thing_model=cls.model)
        DataPoint.objects.create(device=cls.device, identifier="temperature",
                                 value="36.5", num_value=36.5,
                                 collected_at=timezone.now())
        DataPoint.objects.create(device=cls.device, identifier="status",
                                 value="online", collected_at=timezone.now())

    def setUp(self):
        self.user = make_user("qa_m3_su", superuser=True)
        self.client.force_login(self.user)

    def test_get_is_empty_initially(self):
        body = self.client.get(self.URL).json()
        self.assertEqual(body["bindings"], {})
        self.assertIn("value", body["props"])

    def test_put_then_get_roundtrip(self):
        payload = {"bindings": {str(self.machine.pk): {
            "device": self.device.pk, "point": "temperature",
            "prop": "num_value"}}}
        r = self.client.put(self.URL, payload, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["bindings"][str(self.machine.pk)]["point"],
                         "temperature")

        body = self.client.get(self.URL).json()
        self.assertEqual(body["bindings"][str(self.machine.pk)]["prop"],
                         "num_value")
        row = TwinPointBinding.objects.get(machine=self.machine)
        self.assertEqual((row.point, row.prop), ("temperature", "num_value"))

    def test_put_is_whole_replacement(self):
        """整体覆盖：第二次提交没带的那台，绑定必须消失（不是叠加）。"""
        self.client.put(self.URL, {"bindings": {str(self.machine.pk): {
            "device": self.device.pk, "point": "temperature"}}},
            content_type="application/json")
        r = self.client.put(self.URL, {"bindings": {}},
                            content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["bindings"], {})
        self.assertEqual(TwinPointBinding.objects.count(), 0)

    def test_rejects_unknown_point(self):
        """点位拼错必须报错 —— 否则表现是"绑了但永远不更新"，最难查。"""
        r = self.client.put(self.URL, {"bindings": {str(self.machine.pk): {
            "device": self.device.pk, "point": "no_such_point"}}},
            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("没有点位", r.json()["detail"])

    def test_rejects_bad_prop_and_device(self):
        r = self.client.put(self.URL, {"bindings": {str(self.machine.pk): {
            "device": self.device.pk, "point": "temperature", "prop": "x"}}},
            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("属性只能是", r.json()["detail"])

        r = self.client.put(self.URL, {"bindings": {str(self.machine.pk): {
            "device": 999999, "point": "temperature"}}},
            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("设备不存在", r.json()["detail"])

    def test_one_binding_per_machine(self):
        """一台机台只能一条绑定（OneToOne 兜住；重复 PUT 是改不是加）。"""
        for point in ("temperature", "status"):
            self.client.put(self.URL, {"bindings": {str(self.machine.pk): {
                "device": self.device.pk, "point": point}}},
                content_type="application/json")
        self.assertEqual(TwinPointBinding.objects.count(), 1)
        self.assertEqual(
            TwinPointBinding.objects.get(machine=self.machine).point, "status")

    def test_rejects_unknown_machine(self):
        r = self.client.put(self.URL, {"bindings": {"999999": {
            "device": self.device.pk, "point": "temperature"}}},
            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("机台不存在", r.json()["detail"])

    def test_points_endpoint(self):
        body = self.client.get("/api/v1/twin/config/points/",
                               {"device": self.device.pk}).json()
        self.assertEqual(body["count"], 2)
        self.assertEqual([r["identifier"] for r in body["data"]],
                         ["status", "temperature"])   # 按 identifier 排序，顺序稳定

    def test_devices_endpoint(self):
        body = self.client.get("/api/v1/twin/config/devices/").json()
        self.assertTrue(any(r["code"] == "QA-M3-D1" for r in body["data"]))
