"""角色配置（`RoleProfile`）回归测试：页面新增角色 + 菜单/车间/只读可配（v1.13）。

## 这一组钉的是什么

`ROLES` 从"唯一来源"降级为"种子默认值"以后，有四条路必须同时成立，
少一条就会出现"能建角色、但那个角色是空壳"或"改菜单顺手放开了数据范围"：

  ① **回落**：没有配置行的角色，读到的菜单/车间/只读与改动前一个字不差；
  ② **新增**：POST 建出的角色，`user_profile()` 里真有它勾的菜单（不是回落 home）；
  ③ **不放权**：只改菜单时，车间范围保持原值（车间主任的 `[]` 不能变成 `None`）；
  ④ **只读生效**：抽屉里勾了只读，服务端的写拦截真的拦（不是个假开关）。

第③条最阴：`workshops` 的默认值是 `None` = 不限车间，而"改菜单"是一次
最普通的操作 —— 直接 `update_or_create(defaults={"menus": ...})` 就会把
`[]`（一个车间都看不到）静默改成 `None`（全厂可见）。
"""

from django.contrib.auth.models import Group, Permission
from django.test import TestCase

from common.models import RoleProfile
from common.tests import make_user
from dashboard.roles import ROLES, role_config


class RoleConfigFallbackTests(TestCase):
    """① 没有配置行时必须与改动前完全一致。"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()

    def test_no_row_reads_code_declaration(self):
        cfg = role_config("车间主任")
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg["source"], "code")
        self.assertEqual(cfg["menus"], ROLES["车间主任"]["menus"])
        self.assertEqual(cfg["workshops"], [])
        self.assertFalse(cfg["readonly"])

    def test_readonly_roles_come_from_declaration(self):
        self.assertTrue(role_config("只读访客")["readonly"])
        self.assertFalse(role_config("仓管员")["readonly"])

    def test_unknown_role_returns_none_not_defaults(self):
        """既没表行也不在声明里 → None。

        不能返回"默认权限"：默认给菜单是猜的，猜成 `workshops=None`
        就是一次放权，而且事后查不出来。
        """
        self.assertIsNone(role_config("从来没有过的角色"))

    def test_profile_menus_reach_user_profile(self):
        """回落路径的菜单要真的到 `/api/me/` 的 body 里。"""
        from dashboard.roles import user_profile

        user = make_user("qa_role_fb", role="设备维护")
        menus = [m["id"] for m in user_profile(user)["menus"]]
        self.assertEqual(menus, [m for m in ROLES["设备维护"]["menus"]
                                 if m != "twin_config"])


class RoleCreateTests(TestCase):
    """② 页面上新建角色。"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.mgr = make_user("qa_role_admin", role="系统管理员")
        self.client.force_login(self.mgr)

    def _post(self, **kw):
        body = {"name": "质检员", "menus": ["home", "task_pool"],
                "workshops": [], "perms": ["view_product"], "readonly": False}
        body.update(kw)
        return self.client.post("/api/v1/common/roles/", body,
                                content_type="application/json")

    def test_create_writes_both_halves(self):
        r = self._post()
        self.assertEqual(r.status_code, 201, r.content[:300])
        group = Group.objects.get(name="质检员")
        self.assertEqual(sorted(group.permissions.values_list("codename", flat=True)),
                         ["view_product"])
        row = RoleProfile.objects.get(name="质检员")
        self.assertEqual(row.menus, ["home", "task_pool"])
        self.assertEqual(row.workshops, [])
        self.assertFalse(row.readonly)

    def test_new_role_sees_its_menus(self):
        """核心断言：新建角色登录后**真的**有那两个菜单。

        没有 RoleProfile 时这里会是 ['home']（回落），也就是"建了个空壳"。
        """
        from dashboard.roles import user_profile

        self.assertEqual(self._post().status_code, 201)
        user = make_user("qa_role_qc", role="质检员")
        menus = [m["id"] for m in user_profile(user)["menus"]]
        self.assertEqual(menus, ["home", "task_pool"])

    def test_missing_menus_or_workshops_rejected(self):
        """菜单与车间必须显式给：两个字段的默认值都指向放权。"""
        body = {"name": "缺字段角色", "perms": []}
        r = self.client.post("/api/v1/common/roles/", body,
                             content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("menus", r.content.decode("utf-8"))

        r2 = self.client.post("/api/v1/common/roles/",
                              {"name": "缺车间角色", "menus": ["home"]},
                              content_type="application/json")
        self.assertEqual(r2.status_code, 400, r2.content[:300])
        self.assertIn("workshops", r2.content.decode("utf-8"))

    def test_duplicate_name_rejected(self):
        self.assertEqual(self._post().status_code, 201)
        r = self._post()
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("已存在", r.content.decode("utf-8"))

    def test_unknown_menu_or_workshop_rejected(self):
        r = self._post(name="怪菜单角色", menus=["home", "no_such_menu"])
        self.assertEqual(r.status_code, 400, r.content[:300])
        r2 = self._post(name="怪车间角色", workshops=["no_such_shop"])
        self.assertEqual(r2.status_code, 400, r2.content[:300])

    def test_name_declared_in_roles_inherits_default_perms(self):
        """删了组又重建同名角色时，带上声明里的默认权限（不必从零勾）。"""
        Group.objects.filter(name="设备维护").delete()
        r = self.client.post("/api/v1/common/roles/",
                              {"name": "设备维护", "menus": ["home"],
                               "workshops": None},
                              content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:300])
        codenames = set(Group.objects.get(name="设备维护")
                        .permissions.values_list("codename", flat=True))
        self.assertEqual(codenames, set(ROLES["设备维护"]["perms"]))


class RoleUpdateScopeTests(TestCase):
    """③ 改一个字段不许动另一个。"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.mgr = make_user("qa_role_admin2", role="系统管理员")
        self.client.force_login(self.mgr)

    def patch(self, name, **body):
        group = Group.objects.get(name=name)
        return self.client.patch(f"/api/v1/common/roles/{group.pk}/", body,
                                 content_type="application/json")

    def test_patch_menus_keeps_workshop_scope(self):
        """车间主任原本 `[]`（无车间）。只改菜单后**必须还是** `[]`。

        这条失败意味着"改一次菜单，这个人突然能看到全厂数据"。
        """
        self.assertEqual(role_config("车间主任")["workshops"], [])
        r = self.patch("车间主任", menus=["home", "task_pool"])
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(role_config("车间主任")["workshops"], [])
        self.assertEqual(RoleProfile.objects.get(name="车间主任").workshops, [])

    def test_patch_menus_keeps_readonly_flag(self):
        self.assertTrue(role_config("只读访客")["readonly"])
        self.assertEqual(self.patch("只读访客", menus=["home"]).status_code, 200)
        self.assertTrue(role_config("只读访客")["readonly"])

    def test_patch_writes_source_db(self):
        self.assertEqual(role_config("仓管员")["source"], "code")
        self.assertEqual(self.patch("仓管员", menus=["home"]).status_code, 200)
        cfg = role_config("仓管员")
        self.assertEqual(cfg["source"], "db")
        self.assertEqual(cfg["menus"], ["home"])
        # 车间范围原样（仓管员声明是不限 → None）
        self.assertIsNone(cfg["workshops"])

    def test_list_exposes_source_and_menus(self):
        rows = self.client.get("/api/v1/common/roles/").json()["results"]
        one = next(x for x in rows if x["name"] == "车间主任")
        self.assertEqual(one["source"], "code")
        self.assertEqual(one["menus"], ROLES["车间主任"]["menus"])
        self.assertEqual(one["workshops"], [])


class RoleReadonlyTests(TestCase):
    """④ 抽屉里勾"只读"必须真的拦住写（不是假开关）。"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        Group.objects.create(name="稽核员")
        RoleProfile.objects.create(name="稽核员", menus=["home"], workshops=[],
                                   readonly=True)

    def test_readonly_role_cannot_write(self):
        user = make_user("qa_auditor", role="稽核员")
        self.client.force_login(user)
        # 用角色接口自身做样本：它挂着 DenyReadonlyRoleWrites，
        # 未勾只读的账号能过这一层，勾了就必须 403。
        group = Group.objects.get(name="稽核员")
        r = self.client.patch(f"/api/v1/common/roles/{group.pk}/",
                              {"menus": ["home"]}, content_type="application/json")
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(role_config("稽核员")["menus"], ["home"],
                         "被拦住的写操作不许落库")

    def test_profile_readonly_overrides_declaration(self):
        """声明里不是只读的角色，配了行也能变只读（反之亦然）。"""
        group = Group.objects.get(name="仓管员")
        RoleProfile.objects.create(name="仓管员", menus=["home"],
                                   workshops=None, readonly=True)
        self.assertTrue(role_config("仓管员")["readonly"])
        RoleProfile.objects.filter(name="仓管员").update(readonly=False)
        self.assertFalse(role_config("仓管员")["readonly"])
        self.assertEqual(group.name, "仓管员")


class RoleOptionsTests(TestCase):
    """抽屉要用的可选项清单。"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.mgr = make_user("qa_role_admin3", role="系统管理员")
        self.client.force_login(self.mgr)

    def test_options_cover_every_menu_and_workshop(self):
        from dashboard.roles import MENUS

        body = self.client.get("/api/v1/common/role-options/").json()
        self.assertEqual(len(body["menus"]), len(MENUS))
        self.assertEqual({m["id"] for m in body["menus"]}, set(MENUS))
        self.assertGreaterEqual(len(body["workshops"]), 1)
        self.assertTrue(all(m["group"] for m in body["menus"]))

    def test_permissions_still_grouped_by_model(self):
        body = self.client.get("/api/v1/common/permissions/").json()
        self.assertGreater(len(body["groups"]), 50)
        total = sum(len(g["items"]) for g in body["groups"])
        self.assertEqual(total, Permission.objects.count())


class MenuRequirementTests(TestCase):
    """菜单 → 所需权限的映射（2026-11-12，「菜单」与「操作权限」的关联点）。

    ## 这一组防的是什么

    映射表 `MENU_MODELS` 是人工维护的，最怕两种错，而且都不会报错：

      ① **拼错模型名** —— `mes.workorder` 写成 `mes.wrokorder`，
         展开时查不到 codename，于是那个菜单"需 0 项"，前端显示成"权限就绪"。
         勾了菜单不给权限，点进去空白。判据：每个写进来的模型必须真实存在。
      ② **漏填菜单** —— 新增一个菜单忘了写映射，同上。

    第三条防的是"映射存在但语义反了"：`workorders` 必须指向 `view_workorder`。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.mgr = make_user("qa_menu_req", role="系统管理员")
        self.client.force_login(self.mgr)

    def test_every_declared_model_exists(self):
        from django.contrib.contenttypes.models import ContentType

        from dashboard.roles import MENU_MODELS

        known = set(ContentType.objects.values_list("app_label", "model"))
        bad = []
        for menu, models in MENU_MODELS.items():
            for spec in models:
                app, _, model = spec.partition(".")
                if (app, model) not in known:
                    bad.append(f"{menu} → {spec}")
        self.assertEqual(bad, [], "映射里写了不存在的模型，展开后会静默变成 0 项")

    def test_every_menu_is_covered(self):
        from dashboard.roles import MENUS, MENU_MODELS, MENUS_WITHOUT_MODEL

        missing = [m for m in MENUS
                   if m not in MENU_MODELS and m not in MENUS_WITHOUT_MODEL]
        self.assertEqual(
            missing, [],
            "这些菜单既没写映射也没进 MENUS_WITHOUT_MODEL —— 前端会显示'需 0 项'，"
            "看起来像漏配。要么补映射，要么显式声明它没有对应模型")

    def test_requirements_are_not_empty_except_declared(self):
        from dashboard.roles import MENUS_WITHOUT_MODEL, menu_requirements

        req = menu_requirements()
        empty = [m for m, v in req.items()
                 if not v["view"] and m not in MENUS_WITHOUT_MODEL]
        self.assertEqual(empty, [], "这些菜单声明了模型却展开出 0 项查看权限（codename 拼错？）")

    def test_key_mappings_are_right(self):
        """抽查语义：菜单指向的权限必须是这个页面真正在用的模型。"""
        from dashboard.roles import menu_requirements

        req = menu_requirements()
        cases = {
            "workorders": "view_workorder",
            "products": "view_product",
            "boms": "view_bomheader",
            "inventory": "view_inventory",
            "wms_grid": "view_asrsrackconfig",
            "orders": "view_salesorder",
            "customers": "view_customer",
            "machines": "view_machine",
        }
        for menu, code in cases.items():
            self.assertIn(code, req[menu]["view"], f"{menu} 应需要 {code}")
        # 写权限只作提示：workorders 应带出 add/change/delete
        self.assertIn("change_workorder", req["workorders"]["write"])
        self.assertNotIn("change_workorder", req["workorders"]["view"])

    def test_options_carry_requires_and_no_model_flag(self):
        body = self.client.get("/api/v1/common/role-options/").json()
        by_id = {m["id"]: m for m in body["menus"]}
        self.assertIn("view_workorder", by_id["workorders"]["requires"])
        self.assertIn("change_workorder", by_id["workorders"]["writes"])
        self.assertFalse(by_id["workorders"]["no_model"])
        # 运维页没有对应模型：要显式标出来，否则前端显示"需 0 项"像漏配
        self.assertTrue(by_id["ops"]["no_model"])
        self.assertEqual(by_id["ops"]["requires"], [])


class OpsAnalyticsMenuRemovedTests(TestCase):
    """运营分析入口已于 2026-11-20 整页下线（用户要求），守卫方向反过来。

    原来这个类守的是"业务角色必须看得见"（PRD v2 FR-04）；页面下线后，
    留着正向断言只会让测试红，而**删掉整个类更糟** —— 那样谁把名字加回
    角色白名单都没人拦。菜单漏配的历史教训是「不报错，用户只是找不到」，
    反过来也一样：菜单项不存在了、角色白名单还留着它，侧边栏会静默少一项。

    所以守三件：MENU 里没有、任何角色的 menus 里没有、无模型白名单里没有。
    """

    def test_menu_definition_dropped(self):
        from dashboard.roles import MENUS

        self.assertNotIn("ops_analytics", MENUS,
                         "MENUS 里仍有已下线的运营分析 —— 菜单会重新出现在侧边栏")

    def test_no_role_still_lists_it(self):
        from dashboard.roles import ROLES

        offenders = [name for name, cfg in ROLES.items()
                     if "ops_analytics" in cfg.get("menus", [])]
        self.assertEqual(offenders, [],
                         "这些角色的菜单里还留着已下线的 ops_analytics："
                         + "、".join(offenders))

    def test_not_in_model_whitelist(self):
        from dashboard.roles import MENUS_WITHOUT_MODEL

        self.assertNotIn("ops_analytics", MENUS_WITHOUT_MODEL,
                         "无模型白名单里留着不存在的菜单，守卫就抓不到这类漂移")


class MaterialLotMenuAccessTests(TestCase):
    """批次追溯入口必须覆盖仓储相关角色（与运营分析当年同类的问题）。

    历史上 `ops_analytics` 只在超管可见；新加的 lots 差点重演 ——
    菜单漏配不报错，用户只会"找不到入口"。（运营分析本身已于 2026-11-20 下线，
    这里只借它的教训，不再断言它存在。）
    """

    def test_storage_roles_can_see_lots(self):
        from dashboard.roles import ROLES
        for name in ["系统管理员", "仓管员", "生产主管", "计划员", "车间主任"]:
            self.assertIn("lots", ROLES[name]["menus"], f"{name} 看不到批次追溯")

    def test_unrelated_roles_stay_out(self):
        from dashboard.roles import ROLES
        # 器械维修与只读访客不需要批次台账
        for name in ["设备维护", "只读访客", "运维工程师"]:
            self.assertNotIn("lots", ROLES[name]["menus"], f"{name} 不该有批次追溯")
