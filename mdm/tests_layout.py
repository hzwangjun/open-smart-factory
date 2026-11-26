"""画布布局保存（M2）：`POST /api/v1/mdm/machines/layout/`。

盯三件事：
  ① 只改坐标、不改归属，且 `pos_src` 被标成 `manual`（谁产生坐标谁标来源）；
  ② `pos_src ∈ {cad, field}` 的机台**拒绝拖动**（图纸/实测是保护级）；
  ③ 全部校验通过才写库 —— 一条不合法时，别的机台也不许先落库。
"""

from decimal import Decimal

from django.test import TestCase

from common.tests import FLEXO, make_user
from mdm.models import Building, FloorLevel, Machine, SpaceZone


class MachineLayoutSaveTests(TestCase):
    URL = "/api/v1/mdm/machines/layout/"

    @classmethod
    def setUpTestData(cls):
        cls.building = Building.objects.create(code="QA-L-B1", name="测试楼",
                                               cx=0, cy=0, width=60000,
                                               depth=40000)
        cls.floor = FloorLevel.objects.create(building=cls.building, level=0,
                                              name="1F", height=8000)
        cls.zone = SpaceZone.objects.create(floor=cls.floor, code="qa-zone",
                                            name="测试区", kind="workshop",
                                            ox=0, oy=0, w=20000, h=20000)
        cls.m1 = Machine.objects.create(code="QA-L-M1", name="机台1",
                                        workshop=FLEXO, space_zone=cls.zone,
                                        pos_x=1000, pos_y=1000,
                                        pos_w=600, pos_h=400, pos_src="manual")
        cls.m2 = Machine.objects.create(code="QA-L-M2", name="机台2",
                                        workshop=FLEXO, space_zone=cls.zone,
                                        pos_x=6000, pos_y=1000,
                                        pos_w=600, pos_h=400, pos_src="cad")

    def setUp(self):
        self.user = make_user("qa_layout_su", superuser=True)
        self.client.force_login(self.user)

    def test_move_marks_source_manual(self):
        r = self.client.post(self.URL, {"items": [
            {"id": self.m1.pk, "pos_x": 3000, "pos_y": 2000}]},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.m1.refresh_from_db()
        self.assertEqual((self.m1.pos_x, self.m1.pos_y), (3000, 2000))
        self.assertEqual(self.m1.pos_src, "manual")
        self.assertEqual(r.json()["saved"], 1)

    def test_cad_coordinate_is_protected(self):
        """图纸/实测坐标不许被画布拖动覆盖 —— 那会把"来源"变成假的。"""
        r = self.client.post(self.URL, {"items": [
            {"id": self.m2.pk, "pos_x": 7000}]},
            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("保护级", r.json()["detail"])
        self.m2.refresh_from_db()
        self.assertEqual(self.m2.pos_x, 6000)

    def test_all_or_nothing(self):
        """一条不合法 → 另一条也不许落库（避免半截状态）。"""
        r = self.client.post(self.URL, {"items": [
            {"id": self.m1.pk, "pos_x": 3000},
            {"id": self.m2.pk, "pos_x": 7000}]},
            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.m1.refresh_from_db()
        self.assertEqual(self.m1.pos_x, 1000, "第 1 台不该先落库")

    def test_out_of_zone_is_warning_not_block(self):
        """越界属**警告**（仍然保存）：精度只要求示意级，越界不一定错。"""
        r = self.client.post(self.URL, {"items": [
            {"id": self.m1.pk, "pos_x": 19900}]},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertTrue(body["warnings"], "越界应给警告")
        self.m1.refresh_from_db()
        self.assertEqual(self.m1.pos_x, 19900)

    def test_rejects_bad_input(self):
        self.assertEqual(
            self.client.post(self.URL, {"items": []},
                             content_type="application/json").status_code, 400)
        self.assertEqual(
            self.client.post(self.URL, {"items": [{"id": 999999, "pos_x": 1}]},
                             content_type="application/json").status_code, 404)
        self.assertEqual(
            self.client.post(self.URL, {"items": [{"id": self.m1.pk,
                                                   "pos_x": "abc"}]},
                             content_type="application/json").status_code, 400)

    def test_requires_login(self):
        self.client.logout()
        r = self.client.post(self.URL, {"items": [{"id": self.m1.pk,
                                                   "pos_x": 2}]},
                             content_type="application/json")
        self.assertIn(r.status_code, (302, 403))
