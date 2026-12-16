"""TOC M2a 红单原因码（`DispatchList.red_reason*` + 派工编辑口 PATCH）守卫。

锁口径（规划 §1.3 / §3 M2a / §9.4「红单原因码填写率 ≥ 90%」）：

1. 六选一枚举（缺料/故障/换型/待料/无单/计划停机），中文标签随枚举下发；
2. 任何派工单都能填（填了但当前不红也不拦、不报错 —— 记录实际）；
3. PATCH /api/v1/mes/dispatches/{id}/ 写/改 red_reason + red_reason_note，
   red_reason_by / red_reason_at 由服务端按当前登录人和时刻自动写入，
   客户端伪造无效；清空原因（null / 空）时归因一并清零；
4. 非枚举值 / 空串 → 400（不落库）；DB 约束也拒绝非法枚举；
5. 权限沿用派工编辑口：只读角色 PATCH → 403，不写入。
"""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from common.tests import FLEXO, WorldMixin, make_user, make_work_order
from dashboard.roles import sync_roles
from mes.models import DispatchList, DispatchRedReason, DispatchStatus

DISPATCH_URL = "/api/v1/mes/dispatches/{pk}/"


class DispatchRedReasonTests(WorldMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        sync_roles()
        cls.wo = make_work_order(cls.order_flexo, FLEXO, plan_qty="100",
                                 with_dispatch=False)
        cls.planner = make_user("qa_rr_planner", role="计划员")
        cls.director = make_user("qa_rr_director", role="车间主任",
                                 workshops=(FLEXO,))
        cls.director2 = make_user("qa_rr_director2", role="车间主任",
                                  workshops=(FLEXO,))
        cls.guest = make_user("qa_rr_guest", role="只读访客")

    def setUp(self):
        self.client.force_login(self.planner)

    def _dispatch(self, no, **extra):
        return DispatchList.objects.create(
            dispatch_no=no, work_order=self.wo, workshop=FLEXO,
            machine=self.m_flexo, plan_qty=Decimal("10"),
            status=DispatchStatus.ASSIGNED, **extra)

    def _patch(self, d, payload):
        return self.client.patch(DISPATCH_URL.format(pk=d.pk), payload,
                                 content_type="application/json")

    def test_enum_covers_six_reasons_with_chinese_labels(self):
        self.assertEqual(
            [(c.value, c.label) for c in DispatchRedReason],
            [("material_shortage", "缺料"), ("equipment_failure", "故障"),
             ("changeover", "换型"), ("waiting_material", "待料"),
             ("no_order", "无单"), ("planned_downtime", "计划停机")])

    def test_patch_sets_reason_note_and_server_attribution(self):
        d = self._dispatch("QA-RR-SET")
        before = timezone.now()
        r = self._patch(d, {
            "red_reason": DispatchRedReason.MATERIAL_SHORTAGE.value,
            "red_reason_note": "QA：等 BOPP 膜到货",
        })
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(body["red_reason"], "material_shortage")
        self.assertEqual(body["red_reason_display"], "缺料")
        self.assertEqual(body["red_reason_note"], "QA：等 BOPP 膜到货")
        self.assertEqual(body["red_reason_by"], self.planner.pk)
        self.assertEqual(body["red_reason_by_name"], self.planner.username)
        self.assertIsNotNone(body["red_reason_at"])

        d.refresh_from_db()
        self.assertEqual(d.red_reason, "material_shortage")
        self.assertEqual(d.red_reason_note, "QA：等 BOPP 膜到货")
        self.assertEqual(d.red_reason_by_id, self.planner.pk)
        self.assertGreaterEqual(d.red_reason_at, before)
        # 不改派工其它字段
        self.assertEqual(d.status, DispatchStatus.ASSIGNED)
        self.assertIsNone(d.released_at)

    def test_any_dispatch_can_be_filled_even_if_not_red(self):
        """填了但当前不红也不拦：记录的是实际，不做「红单才能填」门禁。"""
        d = self._dispatch("QA-RR-NONRED")
        r = self._patch(d, {"red_reason": "changeover"})
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(r.json()["red_reason"], "changeover")
        self.assertEqual(r.json()["red_reason_display"], "换型")
        d.refresh_from_db()
        self.assertEqual(d.red_reason, "changeover")

    def test_change_reason_updates_operator_and_time(self):
        d = self._dispatch("QA-RR-CHANGE")
        self.assertEqual(self._patch(d, {"red_reason": "no_order"}).status_code, 200)
        d.refresh_from_db()
        first_at = d.red_reason_at
        self.assertEqual(d.red_reason_by_id, self.planner.pk)

        self.client.force_login(self.director)
        r = self._patch(d, {"red_reason": "equipment_failure",
                            "red_reason_note": "QA：更换热封刀"})
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(body["red_reason"], "equipment_failure")
        self.assertEqual(body["red_reason_display"], "故障")
        self.assertEqual(body["red_reason_by"], self.director.pk)
        self.assertEqual(body["red_reason_by_name"], self.director.username)
        d.refresh_from_db()
        self.assertEqual(d.red_reason, "equipment_failure")
        self.assertEqual(d.red_reason_by_id, self.director.pk)
        self.assertGreaterEqual(d.red_reason_at, first_at)

    def test_client_cannot_spoof_operator_or_time(self):
        d = self._dispatch("QA-RR-SPOOF")
        r = self._patch(d, {
            "red_reason": "waiting_material",
            "red_reason_by": self.director.pk,
            "red_reason_at": "2020-01-01T00:00:00+08:00",
        })
        self.assertEqual(r.status_code, 200, r.content[:400])
        d.refresh_from_db()
        self.assertEqual(d.red_reason_by_id, self.planner.pk)
        self.assertNotEqual(d.red_reason_at.year, 2020)

    def test_clear_reason_clears_attribution(self):
        d = self._dispatch("QA-RR-CLEAR")
        self.assertEqual(self._patch(d, {"red_reason": "planned_downtime",
                                         "red_reason_note": "QA 计划保养"}).status_code, 200)
        d.refresh_from_db()
        self.assertIsNotNone(d.red_reason_by_id)

        r = self._patch(d, {"red_reason": None, "red_reason_note": ""})
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertIsNone(body["red_reason"])
        self.assertIsNone(body["red_reason_display"])
        self.assertEqual(body["red_reason_note"], "")
        self.assertIsNone(body["red_reason_by"])
        self.assertIsNone(body["red_reason_by_name"])
        self.assertIsNone(body["red_reason_at"])
        d.refresh_from_db()
        self.assertIsNone(d.red_reason)
        self.assertIsNone(d.red_reason_by_id)
        self.assertIsNone(d.red_reason_at)

    def test_invalid_reason_is_400_and_does_not_write(self):
        d = self._dispatch("QA-RR-INVALID")
        for bad in ("not_a_reason", "缺料", "", 123):
            r = self._patch(d, {"red_reason": bad})
            self.assertEqual(r.status_code, 400,
                             f"{bad!r}: {r.content[:300]}")
            self.assertIsNone(r.json().get("data"))
            d.refresh_from_db()
            self.assertIsNone(d.red_reason, f"{bad!r} 不得写入")
        # 非法值也不能把原来合法的原因覆盖掉
        self.assertEqual(self._patch(d, {"red_reason": "no_order"}).status_code, 200)
        r = self._patch(d, {"red_reason": "bogus"})
        self.assertEqual(r.status_code, 400)
        d.refresh_from_db()
        self.assertEqual(d.red_reason, "no_order")

    def test_db_constraint_rejects_invalid_reason(self):
        d = self._dispatch("QA-RR-DB")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DispatchList.objects.filter(pk=d.pk).update(red_reason="bogus")

    def test_readonly_role_cannot_patch_reason(self):
        d = self._dispatch("QA-RR-RO")
        self.client.force_login(self.guest)
        r = self._patch(d, {"red_reason": "material_shortage"})
        self.assertEqual(r.status_code, 403, r.content[:300])
        d.refresh_from_db()
        self.assertIsNone(d.red_reason)
        self.assertIsNone(d.red_reason_by_id)
