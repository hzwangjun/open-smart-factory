"""组织负责人配置接口测试（2026-11-12）。

`common/test_org_routing.py` 测"路由算得对"，这组测"配得进、配得干净"：
全量覆盖语义、空数组清空、未知账号报错、只读角色不能写。
"""

from django.contrib.auth.models import User
from django.test import TestCase

from common.tests import make_user
from mdm.models import OrgUnit, OrgUnitManager


class OrgManagerApiTests(TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.admin = make_user("qa_org_admin", role="系统管理员")
        self.zhang = make_user("qa_zhang", role="生产主管")
        self.li = make_user("qa_li", role="生产主管")
        self.dept = OrgUnit.objects.create(code="D-T1", name="研发部", kind="dept")
        self.client.force_login(self.admin)

    def put(self, users, unit=None):
        return self.client.put(
            f"/api/v1/mdm/org-units/{(unit or self.dept).pk}/managers/",
            {"users": users}, content_type="application/json")

    def test_set_and_read(self):
        resp = self.put([{"user_id": self.zhang.pk, "is_primary": True},
                         {"user_id": self.li.pk}])
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        self.assertEqual(resp.json()["count"], 2)
        self.assertEqual(resp.json()["primary"], self.zhang.pk)

        body = self.client.get("/api/v1/mdm/org-units/manager-map/").json()
        rows = body[str(self.dept.pk)]
        self.assertEqual([r["username"] for r in rows], ["qa_zhang", "qa_li"])
        self.assertTrue(rows[0]["is_primary"], "主负责人排第一")

    def test_full_overwrite_not_append(self):
        """语义是覆盖：页面提交的是"最终由谁负责"，不是追加。"""
        self.put([{"user_id": self.zhang.pk, "is_primary": True}])
        self.put([{"user_id": self.li.pk, "is_primary": True}])
        names = list(OrgUnitManager.objects.filter(org_unit=self.dept)
                     .values_list("user__username", flat=True))
        self.assertEqual(names, ["qa_li"], "上一批负责人应被移除")

    def test_empty_list_clears(self):
        self.put([{"user_id": self.zhang.pk, "is_primary": True}])
        self.assertEqual(self.put([]).status_code, 200)
        self.assertEqual(OrgUnitManager.objects.filter(org_unit=self.dept).count(), 0)

    def test_only_first_primary_survives(self):
        """两个人都传 is_primary → 只有第一个是主，其余降为副（不报错）。"""
        self.put([{"user_id": self.zhang.pk, "is_primary": True},
                  {"user_id": self.li.pk, "is_primary": True}])
        primaries = OrgUnitManager.objects.filter(org_unit=self.dept, is_primary=True)
        self.assertEqual(primaries.count(), 1)
        self.assertEqual(primaries.first().user, self.zhang)

    def test_duplicate_user_deduplicated(self):
        self.put([{"user_id": self.zhang.pk, "is_primary": True},
                  {"user_id": self.zhang.pk, "is_primary": False}])
        self.assertEqual(OrgUnitManager.objects.filter(org_unit=self.dept).count(), 1)

    def test_unknown_user_rejected(self):
        resp = self.put([{"user_id": 999999}])
        self.assertEqual(resp.status_code, 400, resp.content[:200])
        self.assertIn("不存在", resp.json()["detail"])

    def test_bad_payload_rejected(self):
        self.assertEqual(self.put("not-a-list").status_code, 400)
        self.assertEqual(self.put([{"is_primary": True}]).status_code, 400)

    def test_readonly_role_cannot_write(self):
        auditor = make_user("qa_org_auditor", role="只读访客")
        self.client.force_login(auditor)
        resp = self.put([{"user_id": self.zhang.pk, "is_primary": True}])
        self.assertEqual(resp.status_code, 403, resp.content[:200])
        self.assertEqual(OrgUnitManager.objects.count(), 0)
