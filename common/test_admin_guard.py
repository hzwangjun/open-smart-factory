"""系统管理写口的授权回归（2026-11-12）。

## 这一组防的是什么

收紧之前，`SysUserViewSet` / `SysRoleViewSet` / `dept_template_detail_view` /
`OrgUnitViewSet.set_managers` 的写判据只有「已登录 + 非只读」。
界面上系统管理菜单只有「系统管理员」看得见，但**菜单可见性不是授权**：
一个普通的仓管员账号拿 curl 直接 POST `/api/v1/common/roles/`
就能给自己加权限、把别人的角色改成不限车间。

功能级越权的特点是：界面上完全看不出来，也不会有任何报错，
只有有人去翻接口才会发现。所以判据必须在服务端，且要有测试。

## 判据为什么统一是 `auth.change_group`

见 `common/api.py::RequireAccountAdminWrites` 的注释：用户、角色、
部门默认角色、部门负责人，本质都是"决定别人能做什么"。
分成两把钥匙会出现"能建账号但不能给角色"的半截管理员。
"""

from django.contrib.auth.models import Group, Permission
from django.test import TestCase

from common.tests import make_user
from mdm.models import OrgUnit


def change_group_perm():
    return Permission.objects.get(content_type__app_label="auth",
                                  codename="change_group")


class AccountAdminGuardTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group as AuthGroup
        from dashboard.roles import sync_roles

        sync_roles()
        self.plain = make_user("qa_guard_plain", role="仓管员")
        self.admin = make_user("qa_guard_admin", role="系统管理员")
        self.granted = make_user("qa_guard_granted", role="销售员")
        self.granted.user_permissions.add(change_group_perm())
        # 缓存：user_permissions.add 之后同一个实例上的 has_perm 可能仍读旧缓存
        from django.contrib.auth import get_user_model
        self.granted = get_user_model().objects.get(pk=self.granted.pk)

        self.group = AuthGroup.objects.get(name="仓管员")
        self.dept = OrgUnit.objects.create(code="D-GUARD", name="守卫测试部",
                                           kind="dept")
        self.client.force_login(self.plain)

    # ---- 四个写口：普通账号一律 403 ----
    def test_plain_user_cannot_write_any_account_admin_endpoint(self):
        cases = [
            ("POST", "/api/v1/common/users/",
             {"username": "qa_guard_new", "password": "demo123456"}),
            ("PATCH", f"/api/v1/common/roles/{self.group.pk}/", {"note": "改了"}),
            ("PUT", f"/api/v1/common/dept-templates/{self.dept.code}/", {"roles": []}),
            ("PUT", f"/api/v1/mdm/org-units/{self.dept.pk}/managers/",
             {"users": []}),
        ]
        for method, url, body in cases:
            r = self.client.generic(method, url,
                                    data=self._json(body),
                                    content_type="application/json")
            self.assertEqual(r.status_code, 403,
                             f"{method} {url} 应 403，实得 {r.status_code}")

    @staticmethod
    def _json(body):
        import json
        return json.dumps(body)

    def test_403_message_names_the_permission(self):
        """403 要告诉人去申请哪个权限，不能只说"没权限"。"""
        r = self.client.post("/api/v1/common/users/",
                             {"username": "x", "password": "demo123456"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 403)
        self.assertIn("auth.change_group", str(r.json()))

    def test_reads_are_still_open(self):
        """角色与模板清单仍供已登录用户读取；账号资料需单独授权。"""
        for url in ("/api/v1/common/roles/",
                    "/api/v1/common/dept-templates/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    # ---- 有钥匙的人 ----
    def test_explicit_permission_unlocks_write(self):
        """显式授 change_group 就能写（不要求必须叫"系统管理员"这个角色名）。"""
        self.client.force_login(self.granted)
        r = self.client.put(f"/api/v1/common/dept-templates/{self.dept.code}/",
                            {"roles": []}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:200])

    def test_system_admin_role_unlocks_write(self):
        """sync_roles 建出来的「系统管理员」必须自带钥匙，
        否则收紧写口的当天系统管理页就全 403。"""
        self.assertTrue(self.admin.has_perm("auth.change_group"))
        self.client.force_login(self.admin)
        r = self.client.put(f"/api/v1/common/dept-templates/{self.dept.code}/",
                            {"roles": []}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:200])

    def test_superuser_is_not_blocked(self):
        from django.contrib.auth import get_user_model

        root = get_user_model().objects.create_superuser(
            "qa_guard_root", password="demo1234")
        self.client.force_login(root)
        r = self.client.put(f"/api/v1/common/dept-templates/{self.dept.code}/",
                            {"roles": []}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:200])

    def test_readonly_role_still_blocked_even_with_permission(self):
        """只读角色即便被单独授了 change_group 也不许写：
        DenyReadonlyRoleWrites 在 RequireAccountAdminWrites 之前执行。"""
        ro = make_user("qa_guard_ro", role="只读访客")
        ro.user_permissions.add(change_group_perm())
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.get(pk=ro.pk))
        r = self.client.put(f"/api/v1/common/dept-templates/{self.dept.code}/",
                            {"roles": []}, content_type="application/json")
        self.assertEqual(r.status_code, 403)

    # ---- 声明与迁移的一致性 ----
    def test_admin_role_declares_the_six_auth_write_perms(self):
        """ROLES 声明与迁移补的权限必须同源，否则新环境 OK、存量环境 403。"""
        from dashboard.roles import ROLES

        declared = set(ROLES["系统管理员"]["perms"])
        for code in ("add_user", "change_user", "delete_user",
                     "add_group", "change_group", "delete_group"):
            self.assertIn(code, declared)
        group = Group.objects.get(name="系统管理员")
        real = set(group.permissions.filter(
            content_type__app_label="auth").values_list("codename", flat=True))
        self.assertTrue({"add_user", "change_user", "delete_user",
                         "add_group", "change_group", "delete_group"} <= real)

    def test_users_menu_declares_group_model(self):
        """用户管理页的写权限提示里必须看得见 change_group，
        否则"按提示勾齐了还是 403"。"""
        from dashboard.roles import MENU_MODELS

        self.assertIn("auth.group", MENU_MODELS["users"])
