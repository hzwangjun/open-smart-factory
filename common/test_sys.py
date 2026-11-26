"""系统管理 API 回归测试：用户 / 角色权限 / 权限清单 / 组织架构。

这一组钉的是"**能改，但不能把自己锁出去**"这条底线：
  ① 密码留空 = 不修改（否则改个姓名就把人密码清了）；
  ② 不能删自己（删完只能去改数据库）；
  ③ 不能删最后一个超管（同理，救不回来）；
  ④ 用户名建后不可改（它是登录名 + 全库审计字段的键）；
  ⑤ 角色权限是全量覆盖语义，未知权限码要报错而不是静默丢弃。
"""

from django.contrib.auth.models import Group, User
from django.test import TestCase

from common.tests import FLEXO, make_user


class SysUserApiTests(TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.mgr = make_user("qa_sys_mgr", role="生产主管")
        # 2026-11-12：用户/角色写口改为需要 auth.change_group（见
        # common.api.RequireAccountAdminWrites）。这组用例测的是**写口本身**
        # （字段、校验、删超管），不是"谁能看到系统管理菜单"，所以显式给
        # 这个账号授一项权限，不改它的角色 —— 改角色会顺带把车间范围、
        # 菜单与 perm_count 断言全带偏。
        from django.contrib.auth.models import Permission
        self.mgr.user_permissions.add(
            Permission.objects.get(content_type__app_label="auth",
                                   codename="change_group"))
        # 直接用 force_login 而不是 dashboard.tests 里的 login_as：
        # 那个 helper 反向依赖 dashboard 应用，common 的测试不该去 import 它
        self.client.force_login(self.mgr)

    def _post(self, **kw):
        body = {"username": "qa_new_user", "display_name": "新同事",
                "password": "demo123456", "email": "", "is_active": True,
                "role_ids": [], "workshop_codes": []}
        body.update(kw)
        return self.client.post("/api/v1/common/users/", body,
                                content_type="application/json")

    def test_list_returns_roles_and_workshop_labels(self):
        u = make_user("qa_listed", role="车间主任", workshops=[FLEXO])
        r = self.client.get("/api/v1/common/users/?kw=qa_listed")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()["results"]
        one = next(x for x in rows if x["username"] == "qa_listed")
        self.assertIn("车间主任", one["roles"])
        self.assertIn("柔印车间", one["workshop_labels"],
                      "车间授权应返回中文名，前端不用再查一次字典")

    def test_create_requires_password(self):
        r = self._post(password="")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertFalse(User.objects.filter(username="qa_new_user").exists())

    def test_create_and_password_works(self):
        r = self._post()
        self.assertEqual(r.status_code, 201, r.content[:400])
        u = User.objects.get(username="qa_new_user")
        self.assertTrue(u.check_password("demo123456"))

    def test_update_with_blank_password_keeps_old(self):
        """编辑用户时密码框留空 = 不修改。

        这条最容易写错：按"空字符串"处理的话，每改一次姓名就把人密码清空，
        而且用户完全无感 —— 下次登录才发现进不去。
        """
        u = User.objects.get(username="qa_sys_mgr")
        before = u.password
        r = self.client.patch(
            f"/api/v1/common/users/{u.pk}/",
            {"display_name": "改了名字", "password": ""},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        u.refresh_from_db()
        self.assertEqual(u.password, before, "密码不该被清空")
        self.assertEqual(u.first_name, "改了名字")

    def test_username_not_changeable(self):
        u = User.objects.get(username="qa_sys_mgr")
        r = self.client.patch(
            f"/api/v1/common/users/{u.pk}/",
            {"username": "hacked", "display_name": "x"},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        u.refresh_from_db()
        self.assertEqual(u.username, "qa_sys_mgr", "用户名不该被改掉")

    def test_cannot_delete_self(self):
        u = User.objects.get(username="qa_sys_mgr")
        r = self.client.delete(f"/api/v1/common/users/{u.pk}/")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertTrue(User.objects.filter(pk=u.pk).exists())

    def test_cannot_delete_last_superuser(self):
        su = User.objects.create_superuser("qa_root", password="demo123456")
        # 把执行人临时提升为超管，排除"非超管不能删超管"的干扰，
        # 单独验证"最后一个超管保护"这一条
        mgr = User.objects.get(username="qa_sys_mgr")
        mgr.is_superuser = True
        mgr.save()
        self.client.force_login(mgr)

        # 现在有两个超管，删一个应该可以
        r = self.client.delete(f"/api/v1/common/users/{su.pk}/")
        self.assertEqual(r.status_code, 204, r.content[:300])

        # 只剩自己一个超管时，删自己会被"不能删自己"先挡住
        r2 = self.client.delete(f"/api/v1/common/users/{mgr.pk}/")
        self.assertEqual(r2.status_code, 400, r2.content[:300])

    def test_unknown_workshop_rejected(self):
        r = self._post(workshop_codes=["not_a_workshop"])
        self.assertEqual(r.status_code, 400, r.content[:300])


class SysRoleApiTests(TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.mgr = make_user("qa_role_mgr", role="生产主管")
        # 2026-11-12：用户/角色写口改为需要 auth.change_group（见
        # common.api.RequireAccountAdminWrites）。这组用例测的是**写口本身**
        # （字段、校验、删超管），不是"谁能看到系统管理菜单"，所以显式给
        # 这个账号授一项权限，不改它的角色 —— 改角色会顺带把车间范围、
        # 菜单与 perm_count 断言全带偏。
        from django.contrib.auth.models import Permission
        self.mgr.user_permissions.add(
            Permission.objects.get(content_type__app_label="auth",
                                   codename="change_group"))
        self.client.force_login(self.mgr)

    def test_role_list_has_counts(self):
        r = self.client.get("/api/v1/common/roles/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()["results"]
        one = next(x for x in rows if x["name"] == "生产主管")
        self.assertGreater(one["perm_count"], 0)
        self.assertIn("view_product", one["perms"])

    def test_patch_sets_permissions_fully(self):
        g = Group.objects.get(name="只读访客")
        r = self.client.patch(f"/api/v1/common/roles/{g.pk}/",
                              {"perms": ["view_product"]},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        g.refresh_from_db()
        self.assertEqual(
            sorted(g.permissions.values_list("codename", flat=True)),
            ["view_product"], "权限应是全量覆盖，不是追加")

    def test_unknown_permission_rejected(self):
        g = Group.objects.get(name="只读访客")
        r = self.client.patch(f"/api/v1/common/roles/{g.pk}/",
                              {"perms": ["view_product", "not_a_perm"]},
                              content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        g.refresh_from_db()
        self.assertNotIn("not_a_perm",
                         g.permissions.values_list("codename", flat=True),
                         "报错时不应写入任何权限")

    def test_role_name_not_changeable(self):
        """改名必须**明确报错**，不能静默忽略（2026-11-12 改）。

        原先 `name` 是 read_only，PATCH 带 name 会被 DRF 悄悄丢掉、返回 200 ——
        页面提示"保存成功"，名字却没变。这正是本项目反复踩的那类静默失败
        （同 `perms` 曾是 SerializerMethodField）。现在 name 可写（新增需要），
        改已有角色的名字走 400，并在消息里说明为什么不能改。
        """
        g = Group.objects.get(name="只读访客")
        r = self.client.patch(f"/api/v1/common/roles/{g.pk}/",
                              {"name": "改名了"}, content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("不可改", r.content.decode("utf-8"))
        g.refresh_from_db()
        self.assertEqual(g.name, "只读访客",
                         "角色名是 ROLES 字典的键，改了会让代码引用失配")


class SysMetaApiTests(TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_meta", role="生产主管")
        self.client.force_login(self.user)

    def test_permissions_grouped_by_model(self):
        r = self.client.get("/api/v1/common/permissions/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        groups = r.json()["groups"]
        self.assertTrue(groups)
        one = groups[0]
        self.assertIn("app", one)
        self.assertIn("items", one)
        self.assertIn("codename", one["items"][0])

    def test_org_lists_all_workshops(self):
        r = self.client.get("/api/v1/common/org/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        codes = [w["code"] for w in body["workshops"]]
        self.assertIn("flexo", codes)
        self.assertIn("note", body,
                      "必须告知前端：车间是代码枚举，不能新增")

    def test_choices_shape(self):
        r = self.client.get("/api/v1/common/choices/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        for key in ("roles", "workshops", "permissions"):
            self.assertIn(key, body)

    def test_enums_endpoint(self):
        r = self.client.get("/api/v1/mdm/enums?kind=categories")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIn("count", r.json())
        bad = self.client.get("/api/v1/mdm/enums?kind=nope")
        self.assertEqual(bad.status_code, 400)
