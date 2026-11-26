"""设备实时位置（上报 / 快照 / 过期）—— 放在 wcs 而不是 wms。

为什么在这边：`wms` 不许 import `wcs`（依赖方向守卫
`wcs/tests.py::test_wms_does_not_import_wcs` 遇反向依赖会红）。
位置流属于 **WCS/设备域**，测试就该住在 wcs。本轮把测试放错过一次，
是那条守卫把它抓出来的。
"""

from django.test import TestCase, override_settings

from common.tests import make_user
from wcs.models import WcsEquipment


class EquipmentPositionTests(TestCase):
    """P2：设备位置流 + 在途车辆（真实优先、没有则模拟但带标记）。"""

    def setUp(self):
        from wcs import positions
        positions.clear()                     # 进程内字典，逐例清
        self.client.force_login(make_user("qa_pos_su", superuser=True))
        # 位置上报要校验设备存在；测试库是空的，自己建一台。
        # warehouse 可空（位置上报与仓库归属无关）—— 少一个 wms 依赖。
        self.eq = WcsEquipment.objects.create(
            code="QA-EQ-01", name="测试四向车", equipment_type="shuttle",
            library="multishuttle")

    def tearDown(self):
        from wcs import positions
        positions.clear()

    def test_report_then_snapshot(self):
        eq = self.eq
        r = self.client.post(f"/api/v1/wcs/equipments/{eq.code}/position/",
                             {"x": 1.5, "y": 2.5, "z": 0, "source": "agv_rcs"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["source"], "agv_rcs")

        got = self.client.get("/api/v1/wcs/equipments/positions/").json()
        self.assertEqual(got["count"], 1)
        row = got["data"][0]
        self.assertEqual(row["code"], eq.code)
        self.assertEqual((row["x"], row["y"]), (1.5, 2.5))
        self.assertLess(row["age_seconds"], 5)

    def test_expired_position_is_not_returned(self):
        """过期位置**不返回**：返回了就等于"假装车还在那儿"。"""
        from wcs import positions

        positions.put("QA-EXPIRED", 1, 1, source="sim")
        # 刚写进去的仍在有效期内
        self.assertEqual(len(positions.snapshot()), 1)
        # max_age=0 → 全部算过期（用函数参数测过期判据，不改系统时间）
        self.assertEqual(len(positions.snapshot(max_age=0)), 0)

    def test_report_rejects_bad_payload(self):
        eq = self.eq
        r = self.client.post(f"/api/v1/wcs/equipments/{eq.code}/position/",
                             {"x": "abc", "y": 1},
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/v1/wcs/equipments/NOPE/position/",
                             {"x": 1, "y": 1}, content_type="application/json")
        self.assertEqual(r.status_code, 404)

    def test_invalid_coordinates_and_source_do_not_replace_existing_position(self):
        from wcs import positions
        positions.put(self.eq.code, 1, 2, 3, source='sim')
        for payload in (
            {'x': 'NaN', 'y': 1}, {'x': 'Infinity', 'y': 1},
            {'x': 10001, 'y': 1}, {'x': True, 'y': 1},
            {'x': 1, 'y': 1, 'source': 'x' * 65},
            {'x': 1, 'y': 1, 'source': 'bad\nsource'},
        ):
            with self.subTest(payload=payload):
                response = self.client.post(f'/api/v1/wcs/equipments/{self.eq.code}/position/', payload, content_type='application/json')
                self.assertEqual(response.status_code, 400)
                self.assertEqual(positions.get(self.eq.code)['x'], 1)
        contract = open('docs/asrs_component.md', encoding='utf-8').read()
        self.assertTrue('10000' in contract and '只读角色' in contract, '位置上报契约须说明边界及权限')

    def test_readonly_user_cannot_report_position(self):
        from wcs import positions
        self.client.force_login(make_user('position_guest', role='只读访客'))
        response = self.client.post(f'/api/v1/wcs/equipments/{self.eq.code}/position/', {'x': 1, 'y': 2}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(positions.get(self.eq.code))


@override_settings(WCS_POSITION_DATABASE_ENABLED=True)
class SharedEquipmentPositionTests(EquipmentPositionTests):
    def test_latest_value_and_expiry(self):
        from wcs import positions
        from wcs.models import EquipmentLatestPosition
        positions.put(self.eq.code, 1, 2, 3, source='sim', ts=100)
        positions.put(self.eq.code, 4, 5, 6, source='sim', ts=110)
        self.assertEqual(EquipmentLatestPosition.objects.count(), 1)
        self.assertEqual(positions.snapshot(now=120)[0]['x'], 4)
        self.assertEqual(positions.snapshot(now=231), [])
