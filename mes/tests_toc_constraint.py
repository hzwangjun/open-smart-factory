"""TOC M1 约束档案（`mes.TocConstraint` + `mes/toc_constraint_api.py`）守卫。

锁住规划 `docs/toc_product_roadmap.md` §3 M1 / §2.1 / §6 的硬口径：

1. 必填齐全（workshop / object_type / object_ref / constraint_type / rationale /
   review_on），缺任一项 400 且 message 带字段名；**未判类型不得建档**；
2. 约束类型四选一、对象四类（含人工工位 workstation），DB 枚举约束兜底；
3. **禁止自动生效**：新建默认 draft；active 必须人工确认（confirmed_at 非空，DB 兜底）；
   大屏 / toc-buffer / 绳 A1 没有任何代码路径会创建约束档案；
4. **只一条主约束**：DB 部分唯一索引 + 切换事务（先降旧主再升新主）；
   草稿/已关闭不能当主；**设主收窄为管理层**（不限车间角色/超管），
   车间用户调 /primary/ → 403 primary_forbidden 且旧主不动；
5. 关闭必须写原因（API 400 + DB 约束）；关闭清主标记；关闭后可开新档（M6 雏形）；
   **关闭主约束不自动提拔新主**；「有 active 却无主」由列表顶层
   `summary.pending_primary` + note 可见（空态/设主后/关主后）；
6. 缓冲初值 1.5 个班次、下限 1 个班次（8h），API 与 DB 双层拦截；
7. 车间可见性：读 scoped（看不到别车间，传不可见 ?workshop= → 403）、
   写 assert_in_scope（不能给别车间建档）、跨车间 pk 关闭 → 404；
   只读角色只可读不可写（只读角色即使不限车间，也被 DenyReadonlyRoleWrites 先拦）。
"""

from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from common.enums import Workshop
from common.tests import BAG, FLEXO, WorldMixin, make_user
from dashboard.roles import sync_roles
from mes.models import (TOC_BUFFER_DEFAULT_HOURS, TOC_BUFFER_MIN_HOURS,
                        TOC_SHIFT_HOURS, TocConstraint,
                        TocConstraintStatus, TocConstraintType,
                        TocObjectType)

URL = "/api/v1/mes/toc-constraints/"


class TocConstraintBase(WorldMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        sync_roles()

    def setUp(self):
        self.admin = make_user("qa_toc_su", superuser=True)
        self.flexo_user = make_user("qa_toc_flexo", role="车间主任",
                                    workshops=(FLEXO,))
        self.bag_user = make_user("qa_toc_bag", role="车间主任",
                                  workshops=(BAG,))
        self.guest = make_user("qa_toc_guest", role="只读访客")
        self.client.force_login(self.admin)

    # ---- 夹具 ----
    def _payload(self, **overrides):
        data = {
            "workshop": FLEXO,
            "object_type": TocObjectType.MACHINE,
            "object_ref": "QA-M-F1",
            "constraint_type": TocConstraintType.CAPACITY,
            "rationale": "负荷读数：凹印-1 未来 7 日负荷率 104%（人工复核）",
            "review_on": (timezone.localdate() + timedelta(days=7)).isoformat(),
        }
        data.update(overrides)
        return data

    def _post(self, url, data, expect=None):
        r = self.client.post(url, data, content_type="application/json")
        if expect is not None:
            self.assertEqual(r.status_code, expect, r.content[:600])
        return r

    def _create(self, expect=201, **overrides):
        r = self._post(URL, self._payload(**overrides))
        self.assertEqual(r.status_code, expect, r.content[:600])
        return r.json()

    def _make_active(self, **overrides):
        overrides.setdefault("status", "active")
        return self._create(**overrides)

    def _direct(self, **overrides):
        """绕过 API 直接写库（测 DB 约束 / 造历史行）。"""
        now = timezone.now()
        data = {
            "workshop": FLEXO,
            "object_type": TocObjectType.MACHINE,
            "object_ref": "QA-M-F1",
            "constraint_type": TocConstraintType.CAPACITY,
            "rationale": "直接写库夹具",
            "review_on": timezone.localdate() + timedelta(days=7),
        }
        data.update(overrides)
        return TocConstraint.objects.create(**data)


class MandatoryFieldsTests(TocConstraintBase):
    def test_empty_registry_is_honest_zero(self):
        """空库 = 还没人确认过约束：没有种子、不编默认约束。"""
        r = self.client.get(URL)
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["count"], 0)
        self.assertEqual(body["results"], [])
        self.assertEqual(TocConstraint.objects.count(), 0)

    def test_each_mandatory_field_missing_is_400_with_field_level_message(self):
        fields = ["workshop", "object_type", "object_ref",
                  "constraint_type", "rationale", "review_on"]
        for field in fields:
            payload = self._payload()
            payload.pop(field)
            r = self._post(URL, payload)
            self.assertEqual(r.status_code, 400, f"{field}: {r.content[:300]}")
            body = r.json()
            self.assertIn(field, body["message"], body)
            self.assertIsNone(body["data"])
        self.assertEqual(TocConstraint.objects.count(), 0)

    def test_constraint_type_is_mandatory_and_four_choices_only(self):
        """未判类型不得建档：缺失 / 空串 / null / 非法值都 400。"""
        for bad in (None, ""):
            payload = self._payload()
            payload["constraint_type"] = bad
            r = self._post(URL, payload)
            self.assertEqual(r.status_code, 400, f"{bad!r}: {r.content[:300]}")
            self.assertIn("constraint_type", r.json()["message"])
            self.assertIn("未判类型不得建档", r.json()["message"])
        payload = self._payload()
        payload.pop("constraint_type")
        r = self._post(URL, payload)
        self.assertEqual(r.status_code, 400)
        self.assertIn("constraint_type", r.json()["message"])
        self.assertIn("必须判定约束类型", r.json()["message"])
        for bad in ("bottleneck", "capacity ", "BOTTLENECK", "unknown"):
            r = self._post(URL, self._payload(constraint_type=bad))
            self.assertEqual(r.status_code, 400, bad)
            self.assertIn("constraint_type", r.json()["message"])
        self.assertEqual(TocConstraint.objects.count(), 0)

    def test_object_type_is_four_choices_including_workstation(self):
        for bad in ("robot", "", None, "operator"):
            r = self._post(URL, self._payload(object_type=bad))
            self.assertEqual(r.status_code, 400, bad)
            self.assertIn("object_type", r.json()["message"])
        for good, ref in (("machine", "QA-M-F1"),
                          ("workstation", "质检包装台"),
                          ("team", "甲班"),
                          ("policy", "最小批量规则")):
            row = self._create(object_type=good, object_ref=ref)
            self.assertEqual(row["object_type"], good)
        self.assertEqual(
            set(TocConstraint.objects.values_list("object_type", flat=True)),
            {"machine", "workstation", "team", "policy"})

    def test_blank_text_fields_rejected(self):
        for field in ("object_ref", "rationale"):
            for bad in ("", "   "):
                r = self._post(URL, self._payload(**{field: bad}))
                self.assertEqual(r.status_code, 400, f"{field}={bad!r}")
                self.assertIn(field, r.json()["message"])
        self.assertEqual(TocConstraint.objects.count(), 0)

    def test_bad_date_and_workshop_rejected_with_field_message(self):
        r = self._post(URL, self._payload(review_on="2027/01/01"))
        self.assertEqual(r.status_code, 400)
        self.assertIn("review_on", r.json()["message"])
        r = self._post(URL, self._payload(workshop="no_such_workshop"))
        self.assertEqual(r.status_code, 400)
        self.assertIn("workshop", r.json()["message"])


class NoAutoActivationTests(TocConstraintBase):
    def test_create_defaults_to_draft_not_active(self):
        body = self._create()
        self.assertEqual(body["status"], "draft")
        self.assertEqual(body["status_display"], "草稿")
        self.assertFalse(body["is_primary"])
        self.assertIsNone(body["confirmed_at"])
        self.assertIsNone(body["confirmed_by"])
        self.assertIsNone(body["activated_on"])
        self.assertEqual(body["created_by_name"], "qa_toc_su")
        self.assertEqual(body["workshop_display"], "柔印车间")
        self.assertEqual(body["object_type_display"], "机台")
        self.assertEqual(body["constraint_type_display"], "产能约束")
        row = TocConstraint.objects.get(pk=body["id"])
        self.assertEqual(row.status, TocConstraintStatus.DRAFT)
        self.assertIsNone(row.confirmed_at)

    def test_explicit_active_create_is_human_confirmation(self):
        body = self._make_active()
        self.assertEqual(body["status"], "active")
        self.assertEqual(body["confirmed_by_name"], "qa_toc_su")
        self.assertIsNotNone(body["confirmed_at"])
        self.assertEqual(body["activated_on"], timezone.localdate().isoformat())

    def test_active_without_confirmation_rejected_by_db(self):
        """DB 兜底：active 但没有 confirmed_at 的行写不进去（禁止自动生效）。"""
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._direct(status=TocConstraintStatus.ACTIVE)
        self.assertEqual(TocConstraint.objects.count(), 0)

    def test_invalid_enum_and_empty_fields_rejected_by_db(self):
        cases = [
            {"constraint_type": "bottleneck"},
            {"object_type": "robot"},
            {"status": "running"},
            {"workshop": ""},
            {"object_ref": ""},
            {"rationale": ""},
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        self._direct(**extra)
        self.assertEqual(TocConstraint.objects.count(), 0)

    def test_screen_and_toc_helpers_never_create_constraints(self):
        """禁止把大屏「排队最长」/ 缓冲计算自动写成约束：观测代码不碰档案表。"""
        import pathlib

        root = pathlib.Path(__file__).resolve().parent.parent
        watched = [
            root / "dashboard" / "production_screen.py",
            root / "dashboard" / "toc_buffer.py",
            root / "dashboard" / "views.py",
            root / "mes" / "toc_rope.py",
            root / "mes" / "scheduling.py",
        ]
        for path in watched:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("TocConstraint", text,
                             f"{path.name} 不许引用/创建约束档案（观测层不得自动成档）")

    def test_hitting_screen_and_buffer_endpoints_creates_nothing(self):
        before = TocConstraint.objects.count()
        self.assertEqual(before, 0)
        for url in ("/api/v1/dashboard/toc-buffer",
                    "/api/v1/dashboard/toc-buffer/",
                    "/api/v1/dashboard/production-screen"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"{url}: {r.content[:300]}")
        self.assertEqual(TocConstraint.objects.count(), 0)


class PrimaryConstraintTests(TocConstraintBase):
    def test_draft_cannot_be_primary_confirm_then_primary(self):
        draft = self._create()
        r = self._post(f"{URL}{draft['id']}/primary/", {})
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertEqual(r.json()["code"], "constraint_not_active")
        self.assertFalse(TocConstraint.objects.get(pk=draft["id"]).is_primary)

        r = self._post(f"{URL}{draft['id']}/confirm/", {})
        self.assertEqual(r.status_code, 200, r.content[:300])
        confirmed = r.json()
        self.assertEqual(confirmed["status"], "active")
        self.assertEqual(confirmed["confirmed_by_name"], "qa_toc_su")
        self.assertIsNotNone(confirmed["confirmed_at"])
        self.assertEqual(confirmed["activated_on"], timezone.localdate().isoformat())

        r = self._post(f"{URL}{draft['id']}/confirm/", {})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "already_active")

        r = self._post(f"{URL}{draft['id']}/primary/", {})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertTrue(body["is_primary"])
        self.assertFalse(body["demoted"])
        # 幂等：再设一次主不报错、仍只有一条主
        r = self._post(f"{URL}{draft['id']}/primary/", {})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["demoted"])
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1)

    def test_switch_primary_demotes_old_in_transaction(self):
        a = self._make_active(object_ref="QA-M-F1")
        b = self._make_active(object_ref="QA-M-F2")
        self.assertEqual(self._post(f"{URL}{a['id']}/primary/", {}).status_code, 200)
        self.assertTrue(TocConstraint.objects.get(pk=a["id"]).is_primary)

        r = self._post(f"{URL}{b['id']}/primary/", {})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertTrue(body["is_primary"])
        self.assertTrue(body["demoted"])
        self.assertFalse(TocConstraint.objects.get(pk=a["id"]).is_primary,
                         "旧主必须被降级")
        self.assertTrue(TocConstraint.objects.get(pk=b["id"]).is_primary)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1,
                         "全表任何时刻至多一条主约束")

    def test_one_primary_enforced_by_db_unique_index(self):
        now = timezone.now()
        a = self._make_active(object_ref="QA-M-F1")
        self.assertEqual(self._post(f"{URL}{a['id']}/primary/", {}).status_code, 200)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._direct(object_ref="QA-M-F2", status=TocConstraintStatus.ACTIVE,
                             confirmed_at=now, confirmed_by=self.admin, is_primary=True)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1)

    def test_primary_only_active_enforced_by_db(self):
        """草稿/已关闭挂主标记 → DB 约束直接拒绝。"""
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._direct(is_primary=True)  # draft
        now = timezone.now()
        closed = self._direct(status=TocConstraintStatus.CLOSED,
                              close_reason="被打破", closed_at=now,
                              confirmed_at=now, confirmed_by=self.admin,
                              is_primary=False)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TocConstraint.objects.filter(pk=closed.pk).update(is_primary=True)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 0)

    def test_only_management_can_set_primary(self):
        """设主收窄为管理层：车间用户 403 且旧主不动；非超管的管理层角色可切主。"""
        old = self._make_active(object_ref="QA-M-F1")
        cand = self._make_active(object_ref="QA-M-F2")
        self.assertEqual(self._post(f"{URL}{old['id']}/primary/", {}).status_code, 200)

        # 车间主任：即使目标与旧主都在本车间可见，也无权改全厂唯一的主约束
        self.client.force_login(self.flexo_user)
        r = self._post(f"{URL}{cand['id']}/primary/", {})
        self.assertEqual(r.status_code, 403, r.content[:300])
        body = r.json()
        self.assertEqual(body["code"], "primary_forbidden")
        self.assertIn("管理层", body["message"])
        self.assertIn("全厂唯一", body["message"])
        self.assertIsNone(body["data"])
        self.assertTrue(TocConstraint.objects.get(pk=old["id"]).is_primary,
                        "非管理层设主不得降级旧主")
        self.assertFalse(TocConstraint.objects.get(pk=cand["id"]).is_primary)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1)

        # 别车间用户同样 403（先拒权限，不靠 404 隐藏）
        self.client.force_login(self.bag_user)
        r = self._post(f"{URL}{cand['id']}/primary/", {})
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(r.json()["code"], "primary_forbidden")
        self.assertTrue(TocConstraint.objects.get(pk=old["id"]).is_primary)
        self.assertFalse(TocConstraint.objects.get(pk=cand["id"]).is_primary)

        # 非超管的「不限车间」管理层角色（生产主管）可以切换
        manager = make_user("qa_toc_manager", role="生产主管")
        self.client.force_login(manager)
        r = self._post(f"{URL}{cand['id']}/primary/", {})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertTrue(r.json()["is_primary"])
        self.assertTrue(r.json()["demoted"])
        self.assertFalse(TocConstraint.objects.get(pk=old["id"]).is_primary)
        self.assertTrue(TocConstraint.objects.get(pk=cand["id"]).is_primary)

    def test_closed_cannot_be_confirmed_or_set_primary(self):
        row = self._make_active()
        self.assertEqual(self._post(f"{URL}{row['id']}/primary/", {}).status_code, 200)
        r = self._post(f"{URL}{row['id']}/close/", {"close_reason": "约束转移"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        for action in ("primary", "confirm"):
            r = self._post(f"{URL}{row['id']}/{action}/", {})
            self.assertEqual(r.status_code, 400, f"{action}: {r.content[:300]}")
            self.assertEqual(r.json()["code"], "constraint_closed")


class CloseTests(TocConstraintBase):
    def test_close_requires_reason_api_and_db(self):
        row = self._make_active()
        self.assertEqual(self._post(f"{URL}{row['id']}/primary/", {}).status_code, 200)
        for bad in ({}, {"close_reason": ""}, {"close_reason": "   "}, {"close_reason": None}):
            r = self._post(f"{URL}{row['id']}/close/", bad)
            self.assertEqual(r.status_code, 400, f"{bad!r}: {r.content[:300]}")
            self.assertIn("close_reason", r.json()["message"])
        obj = TocConstraint.objects.get(pk=row["id"])
        self.assertEqual(obj.status, TocConstraintStatus.ACTIVE)
        self.assertTrue(obj.is_primary, "关闭失败不得产生任何副作用")
        self.assertEqual(obj.close_reason, "")

        # DB 兜底：status=closed 且空原因写不进去
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._direct(status=TocConstraintStatus.CLOSED, close_reason="")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TocConstraint.objects.filter(pk=row["id"]).update(
                    status=TocConstraintStatus.CLOSED, close_reason="")

    def test_close_writes_reason_clears_primary_and_blocks_repeat(self):
        row = self._make_active()
        self.assertEqual(self._post(f"{URL}{row['id']}/primary/", {}).status_code, 200)
        r = self._post(f"{URL}{row['id']}/close/",
                       {"close_reason": "被打破：凹印换型压缩后不再是约束"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["status"], "closed")
        self.assertEqual(body["status_display"], "已关闭")
        self.assertEqual(body["close_reason"], "被打破：凹印换型压缩后不再是约束")
        self.assertEqual(body["closed_by_name"], "qa_toc_su")
        self.assertIsNotNone(body["closed_at"])
        self.assertFalse(body["is_primary"])
        self.assertTrue(body["was_primary"])
        db = TocConstraint.objects.get(pk=row["id"])
        self.assertEqual(db.status, TocConstraintStatus.CLOSED)
        self.assertFalse(db.is_primary)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 0)

        r = self._post(f"{URL}{row['id']}/close/", {"close_reason": "再关一次"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "constraint_already_closed")
        self.assertEqual(TocConstraint.objects.get(pk=row["id"]).close_reason,
                         "被打破：凹印换型压缩后不再是约束")

    def test_close_old_then_open_new_primary_is_m6_shape(self):
        """M6 雏形：关旧档（写原因）→ 开新档 → 确认 → 设主；旧档仍在且可查。"""
        old = self._make_active(object_ref="QA-M-F1", constraint_type="capacity")
        self.assertEqual(self._post(f"{URL}{old['id']}/primary/", {}).status_code, 200)
        r = self._post(f"{URL}{old['id']}/close/", {"close_reason": "约束转移到制袋"})
        self.assertEqual(r.status_code, 200, r.content[:300])

        new = self._create(object_ref="制袋-2", object_type="machine",
                           constraint_type="capacity")
        self.assertEqual(new["status"], "draft")
        self.assertEqual(self._post(f"{URL}{new['id']}/confirm/", {}).status_code, 200)
        r = self._post(f"{URL}{new['id']}/primary/", {})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertTrue(r.json()["is_primary"])
        self.assertFalse(r.json()["demoted"], "旧主已在关闭时清掉，无可降级对象")

        rows = {c.id: c for c in TocConstraint.objects.all()}
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[old["id"]].status, TocConstraintStatus.CLOSED)
        self.assertEqual(rows[old["id"]].close_reason, "约束转移到制袋")
        self.assertFalse(rows[old["id"]].is_primary)
        self.assertTrue(rows[new["id"]].is_primary)
        self.assertEqual(TocConstraint.objects.filter(status="active").count(), 1)
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 1)


class BufferParameterTests(TocConstraintBase):
    def test_default_is_1_5_shifts_and_floor_is_1_shift(self):
        self.assertEqual(TOC_SHIFT_HOURS, Decimal("8.0"))
        self.assertEqual(TOC_BUFFER_MIN_HOURS, Decimal("8.0"))
        self.assertEqual(TOC_BUFFER_DEFAULT_HOURS, Decimal("12.00"))
        body = self._create()
        self.assertEqual(Decimal(body["buffer_hours"]), Decimal("12.00"))
        self.assertEqual(body["buffer_shifts"], 1.5)
        self.assertEqual(body["buffer_min_hours"], 8.0)

    def test_below_one_shift_rejected_api_and_db(self):
        for bad in ("7.99", "0", "-4"):
            r = self._post(URL, self._payload(buffer_hours=bad))
            self.assertEqual(r.status_code, 400, f"{bad}: {r.content[:300]}")
            msg = r.json()["message"]
            self.assertIn("buffer_hours", msg)
            self.assertIn("1 个班次", msg)
        r = self._post(URL, self._payload(buffer_hours="abc"))
        self.assertEqual(r.status_code, 400)
        self.assertIn("buffer_hours", r.json()["message"])
        self.assertEqual(TocConstraint.objects.count(), 0)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._direct(buffer_hours=Decimal("7.99"))
        self.assertEqual(TocConstraint.objects.count(), 0)

    def test_exactly_one_shift_is_allowed(self):
        body = self._create(buffer_hours="8")
        self.assertEqual(Decimal(body["buffer_hours"]), Decimal("8.00"))
        self.assertEqual(body["buffer_shifts"], 1.0)
        body2 = self._create(buffer_hours="12.5")
        self.assertEqual(body2["buffer_shifts"], 1.56)

    def test_review_overdue_flag(self):
        today = timezone.localdate()
        active = self._make_active(review_on=(today - timedelta(days=1)).isoformat())
        self.assertTrue(active["review_overdue"])
        draft = self._create(review_on=(today - timedelta(days=3)).isoformat())
        self.assertFalse(draft["review_overdue"])
        fresh = self._make_active(review_on=today.isoformat())
        self.assertFalse(fresh["review_overdue"])


class ScopeAndPermissionTests(TocConstraintBase):
    def test_workshop_visibility_and_cross_workshop_write_denied(self):
        flexo_row = self._make_active(workshop=FLEXO, object_ref="QA-M-F1")
        bag_row = self._make_active(workshop=BAG, object_ref="QA-M-B1")

        # 管理员看全部
        r = self.client.get(URL)
        self.assertEqual(r.json()["count"], 2)

        # 柔印车间主任只看到本车间
        self.client.force_login(self.flexo_user)
        r = self.client.get(URL)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual([x["id"] for x in body["results"]], [flexo_row["id"]])
        self.assertEqual(body["results"][0]["workshop"], FLEXO)

        # 看别车间详情 → 404
        r = self.client.get(f"{URL}{bag_row['id']}/")
        self.assertEqual(r.status_code, 404)

        # 显式筛选不可见车间 → 403（不是空列表）
        r = self.client.get(URL, {"workshop": BAG})
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(r.json()["code"], "workshop_not_visible")
        r = self.client.get(URL, {"workshop": FLEXO})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["count"], 1)

        # 给别车间建档 → 403（assert_in_scope）；本车间 → 201
        r = self._post(URL, self._payload(workshop=BAG, object_ref="QA-M-B9"))
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(TocConstraint.objects.filter(object_ref="QA-M-B9").count(), 0)
        r = self._post(URL, self._payload(workshop=FLEXO, object_ref="QA-M-F9"))
        self.assertEqual(r.status_code, 201, r.content[:300])
        self.assertEqual(r.json()["created_by_name"], "qa_toc_flexo")

        # 对别车间档案做动作：关闭（车间范围过滤）→ 404；
        # 设主（全厂唯一，仅管理层）→ 403 primary_forbidden（自己的档案也不行）
        r = self._post(f"{URL}{bag_row['id']}/close/", {"close_reason": "越权"})
        self.assertEqual(r.status_code, 404)
        r = self._post(f"{URL}{bag_row['id']}/primary/", {})
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(r.json()["code"], "primary_forbidden")
        r = self._post(f"{URL}{flexo_row['id']}/primary/", {})
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(r.json()["code"], "primary_forbidden")
        bag = TocConstraint.objects.get(pk=bag_row["id"])
        self.assertEqual(bag.status, TocConstraintStatus.ACTIVE)
        self.assertEqual(bag.close_reason, "")
        self.assertFalse(bag.is_primary)

        # 制袋车间主任只看到制袋的
        self.client.force_login(self.bag_user)
        r = self.client.get(URL)
        self.assertEqual([x["id"] for x in r.json()["results"]], [bag_row["id"]])

    def test_readonly_role_can_read_but_not_write(self):
        row = self._make_active()
        self.client.force_login(self.guest)
        r = self.client.get(URL)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 1)
        for url, payload in (
            (URL, self._payload(object_ref="QA-GUEST")),
            (f"{URL}{row['id']}/close/", {"close_reason": "只读角色不能关"}),
            (f"{URL}{row['id']}/primary/", {}),
            (f"{URL}{row['id']}/confirm/", {}),
        ):
            r = self._post(url, payload)
            self.assertEqual(r.status_code, 403, f"{url}: {r.content[:300]}")
        self.assertEqual(TocConstraint.objects.count(), 1)
        self.assertFalse(TocConstraint.objects.get(pk=row["id"]).is_primary)

    def test_anonymous_gets_403(self):
        self.client.logout()
        r = self.client.get(URL)
        self.assertIn(r.status_code, (401, 403))


class PrimaryStatusSummaryTests(TocConstraintBase):
    """「有生效却无主」必须在列表顶层看得见（不能只读单条才发现）。"""

    def _summary(self, params=None):
        r = self.client.get(URL, params or {})
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()["summary"], r.json()

    def test_pending_primary_visible_from_empty_to_closed_primary(self):
        summary, body = self._summary()
        self.assertEqual(body["count"], 0)
        self.assertEqual(summary, {"active_count": 0, "total_count": 0, "draft_count": 0,
                                   "overdue_count": 0, "primary_present": False,
                                   "primary": None, "pending_primary": False,
                                   "note": None})

        a = self._make_active(object_ref="QA-M-F1")
        b = self._make_active(object_ref="QA-M-F2")
        summary, _ = self._summary()
        self.assertEqual(summary["active_count"], 2)
        self.assertFalse(summary["primary_present"])
        self.assertTrue(summary["pending_primary"])
        self.assertIn("2 条生效约束", summary["note"])
        self.assertIn("不会自动提拔", summary["note"])

        self.assertEqual(self._post(f"{URL}{a['id']}/primary/", {}).status_code, 200)
        summary, _ = self._summary()
        self.assertEqual(summary["active_count"], 2)
        self.assertTrue(summary["primary_present"])
        self.assertFalse(summary["pending_primary"])
        self.assertIsNone(summary["note"])
        self.assertEqual(summary["primary"], {
            "id": a["id"], "object_type": "machine", "object_ref": "QA-M-F1",
            "constraint_type": "capacity", "is_primary": True})

        # 关闭主约束 → 不自动提拔；剩余 active 无主 → pending_primary=true
        r = self._post(f"{URL}{a['id']}/close/", {"close_reason": "约束转移"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        summary, _ = self._summary()
        self.assertEqual(summary["active_count"], 1)
        self.assertFalse(summary["primary_present"])
        self.assertIsNone(summary["primary"])
        self.assertTrue(summary["pending_primary"])
        self.assertIn("1 条生效约束", summary["note"])
        self.assertFalse(TocConstraint.objects.get(pk=b["id"]).is_primary,
                         "关闭主约束不得自动提拔剩余 active")
        self.assertEqual(TocConstraint.objects.filter(is_primary=True).count(), 0)

        # 管理层设新主 → 恢复
        self.assertEqual(self._post(f"{URL}{b['id']}/primary/", {}).status_code, 200)
        summary, _ = self._summary()
        self.assertTrue(summary["primary_present"])
        self.assertFalse(summary["pending_primary"])
        self.assertIsNone(summary["note"])
        self.assertEqual(summary["primary"]["id"], b["id"])

    def test_summary_primary_object_present_and_null(self):
        """summary.primary：有主时给出主档案摘要（筛选/翻页后仍可显示名称），无主=null。"""
        row = self._make_active(object_type="workstation", object_ref="质检包装台",
                                constraint_type="feeding")
        summary, _ = self._summary()
        self.assertIsNone(summary["primary"])
        self.assertFalse(summary["primary_present"])
        self.assertTrue(summary["pending_primary"])

        r = self._post(f"{URL}{row['id']}/primary/", {})
        self.assertEqual(r.status_code, 200, r.content[:300])
        summary, _ = self._summary()
        self.assertEqual(summary["primary"], {
            "id": row["id"],
            "object_type": "workstation",
            "object_ref": "质检包装台",
            "constraint_type": "feeding",
            "is_primary": True,
        })
        # 带上不相关筛选（列表 results 为空）时，summary.primary 仍是全范围的主档案
        summary, body = self._summary({"status": "draft"})
        self.assertEqual(body["count"], 0)
        self.assertEqual(summary["primary"]["object_ref"], "质检包装台")

        r = self._post(f"{URL}{row['id']}/close/", {"close_reason": "被打破"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        summary, _ = self._summary()
        self.assertIsNone(summary["primary"])
        self.assertFalse(summary["primary_present"])

    def test_summary_respects_workshop_scope_and_filter(self):
        flexo = self._make_active(workshop=FLEXO, object_ref="QA-M-F1")
        bag = self._make_active(workshop=BAG, object_ref="QA-M-B1")
        self.assertEqual(self._post(f"{URL}{bag['id']}/primary/", {}).status_code, 200)

        # 管理层看全厂：已有一条（制袋）主约束 → 不 pending
        summary, _ = self._summary()
        self.assertEqual(summary["active_count"], 2)
        self.assertTrue(summary["primary_present"])
        self.assertFalse(summary["pending_primary"])
        self.assertEqual(summary["primary"]["id"], bag["id"])
        self.assertEqual(summary["primary"]["object_ref"], "QA-M-B1")

        # 管理层按车间筛选：柔印范围内无主 → pending_primary，primary=null
        summary, _ = self._summary({"workshop": FLEXO})
        self.assertEqual(summary["active_count"], 1)
        self.assertFalse(summary["primary_present"])
        self.assertIsNone(summary["primary"])
        self.assertTrue(summary["pending_primary"])
        self.assertIn("当前范围内", summary["note"])

        # 柔印车间主任只算自己可见范围：看不到别车间的主约束
        self.client.force_login(self.flexo_user)
        summary, body = self._summary()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["results"][0]["id"], flexo["id"])
        self.assertEqual(summary["active_count"], 1)
        self.assertFalse(summary["primary_present"])
        self.assertIsNone(summary["primary"])
        self.assertTrue(summary["pending_primary"])


class FilterTests(TocConstraintBase):
    def test_embedded_archive_entry(self):
        self.assertRedirects(self.client.get("/app/toc-constraints/"), "/app/#toc_constraints",
                             fetch_redirect_response=False)
        shell = self.client.get("/app/")
        self.assertContains(shell, "view==='toc_constraints'")
        self.assertContains(shell, 'id="tocConstraintsPage"', count=1)

    def test_search_and_review_scope(self):
        def summary(params):
            response = self.client.get(URL, params)
            self.assertEqual(response.status_code, 200)
            return response.json()["summary"], response.json()

        from pathlib import Path
        contract = (Path(__file__).resolve().parents[1] / "docs/toc_constraints_contract.md").read_text(encoding="utf8")
        today = timezone.localdate()
        past = (today - timedelta(days=1)).isoformat()
        late = self._make_active(review_on=past, object_ref="Press-7", rationale="工序排队", remark="换型")
        self._make_active(workshop=BAG, review_on=past, object_ref="Press-7")
        self._create(review_on=past, object_ref="Press-7")
        self._make_active(review_on=today.isoformat())
        self.client.force_login(self.flexo_user)
        for keyword in (" press-7 ", "排队", "换型"):
            counts, body = summary({"q": keyword, "overdue": "1"})
            self.assertEqual([row["id"] for row in body["results"]], [late["id"]])
            self.assertTrue(body["results"][0]["review_overdue"])
            self.assertEqual(body["count"], 1)
            for key, count in dict(total_count=3, draft_count=1, active_count=2, overdue_count=1).items():
                self.assertEqual(counts[key], count)
                self.assertTrue(key in contract, f"约束档案契约缺少 {key}")
        self.assertEqual(summary({"q": "不存在的对象"})[1]["count"], 0)
        self.assertEqual(summary({"q": "  "})[1]["count"], 3)
        self.assertEqual(summary({"status": "draft", "overdue": "1"})[1]["count"], 0)

    def test_filters_by_status_and_type(self):
        active_capacity = self._make_active(object_ref="M1", constraint_type="capacity")
        draft_feeding = self._create(object_ref="M2", constraint_type="feeding")
        bag_policy = self._make_active(workshop=BAG, object_ref="规则1",
                                       object_type="policy",
                                       constraint_type="policy")

        def ids(params):
            r = self.client.get(URL, params)
            self.assertEqual(r.status_code, 200, r.content[:300])
            return [x["id"] for x in r.json()["results"]]

        self.assertEqual(ids({"status": "active"}),
                         [bag_policy["id"], active_capacity["id"]])
        self.assertEqual(ids({"status": "draft"}), [draft_feeding["id"]])
        self.assertEqual(ids({"status": "closed"}), [])
        self.assertEqual(ids({"type": "feeding"}), [draft_feeding["id"]])
        self.assertEqual(ids({"constraint_type": "policy"}), [bag_policy["id"]])
        self.assertEqual(ids({"status": "active", "type": "capacity"}),
                         [active_capacity["id"]])
        self.assertEqual(ids({"object_type": "policy"}), [bag_policy["id"]])
        self.assertEqual(ids({"workshop": BAG}), [bag_policy["id"]])
        self.assertEqual(ids({"status": "no_such_status"}), [])

    def test_detail_returns_same_shape_as_list(self):
        row = self._create()
        r = self.client.get(f"{URL}{row['id']}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["id"], row["id"])
        self.assertEqual(r.json()["status"], "draft")
        self.assertEqual(r.json()["buffer_shifts"], 1.5)
