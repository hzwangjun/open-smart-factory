"""菜单布局（隐藏/排序）：全局一份，只影响显示，不影响权限。

三条容易被写错、且写错了不报错的地方，各有对应用例：
  1. 隐藏之后**清单里还要留着**（否则用户再也找不到它，无法恢复）
  2. `order` 不必列全（未列出的按原顺序追加），否则每加一个菜单都要先改配置
  3. 写权限是**超级管理员**，不是"有写权限的人" —— 它改的是所有人的侧边栏
"""

from django.contrib.auth.models import Group, User
from django.test import TestCase

from common.models import MenuLayout


def _user(username="qa_menu", role="系统管理员", superuser=False):
    from dashboard.roles import sync_roles

    sync_roles()
    u = User.objects.create_user(username, password="x",
                                 is_staff=True, is_superuser=superuser)
    if role:
        u.groups.add(Group.objects.get(name=role))
    return u


class MenuLayoutApiTests(TestCase):
    def setUp(self):
        self.admin = _user("qa_menu_admin", superuser=True)
        self.client.force_login(self.admin)

    def _get(self):
        r = self.client.get("/api/v1/common/menu-layout/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def _put(self, **body):
        return self.client.put("/api/v1/common/menu-layout/", body,
                               content_type="application/json")

    def test_get_returns_visible_menus_and_config(self):
        body = self._get()
        self.assertIn("hidden", body)
        self.assertIn("order", body)
        self.assertIn("menus", body)
        ids = [m["id"] for m in body["menus"]]
        self.assertIn("menulayout", ids, "菜单配置自己也要能出现在清单里")
        self.assertIn("title", body["menus"][0])
        self.assertIn("group", body["menus"][0])
        self.assertEqual(body["hidden"], [])
        self.assertEqual(body["order"], [])

    def test_put_rejects_unknown_menu_key(self):
        r = self._put(hidden=["nope"], order=[])
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("nope", r.json()["detail"])

    def test_put_rejects_malformed_payload(self):
        r = self._put(hidden="products", order=[])
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("字符串数组", r.json()["detail"])

    def test_non_superuser_cannot_put(self):
        """车间主任有写权限，但**不该**能改全厂菜单配置。"""
        boss = _user("qa_menu_boss", role="生产主管")
        self.client.force_login(boss)
        r = self._put(hidden=["products"], order=[])
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertIn("超级管理员", r.json()["detail"])

    def test_hidden_menu_stays_in_catalogue(self):
        """隐藏后清单里**仍在** —— 否则用户再也恢复不了它。"""
        r = self._put(hidden=["products"], order=[])
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = self._get()
        self.assertIn("products", body["hidden"])
        ids = [m["id"] for m in body["menus"]]
        self.assertIn("products", ids,
                      "被隐藏的菜单从清单里消失了 —— 配置页将无法把它恢复")

    def test_order_partial_is_accepted_and_persisted(self):
        """`order` 只列一部分也合法（未列出的按原顺序追加）。"""
        r = self._put(hidden=[], order=["dispatches", "home"])
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = self._get()
        self.assertEqual(body["order"], ["dispatches", "home"])

    def test_single_row_enforced_by_unique_flag(self):
        """单行由**数据库唯一约束**保证，不是靠调用方自觉。

        为什么要用 unique 字段而不是"save 里把 pk 设成 1"：
        后者在某条路径上会退化成 INSERT 且不带 `auto_now_add` 的值，
        直接撞 NOT NULL（第一版就是这样，`MenuLayout(...).save()` 报
        `NOT NULL constraint failed: created_at`）。
        unique 约束的好处是：谁想插第二行都**立刻报错**，不会静默多出一份配置
        （两份配置时谁生效取决于排序，表现为"我改了没生效"，极难查）。
        """
        from django.db import IntegrityError, transaction

        self._put(hidden=[], order=["home"])
        self._put(hidden=[], order=["dispatches"])
        self.assertEqual(MenuLayout.objects.count(), 1)
        self.assertEqual(MenuLayout.load().order, ["dispatches"])

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                # 第二行也是 singleton=True → 必然撞唯一约束
                MenuLayout.objects.create(hidden=[], order=[])
        self.assertEqual(MenuLayout.objects.count(), 1)

    def test_stale_keys_are_filtered_for_other_roles(self):
        """别人不可见的 key 不会泄露给当前用户（GET 时过一遍滤）。"""
        self._put(hidden=["org"], order=["org"])       # org 是系统管理菜单
        worker = _user("qa_menu_worker", role="机台长")
        self.client.force_login(worker)
        body = self._get()
        ids = [m["id"] for m in body["menus"]]
        self.assertNotIn("org", ids)
        self.assertNotIn("org", body["hidden"],
                         "把别的角色的菜单 key 泄露出来了")
