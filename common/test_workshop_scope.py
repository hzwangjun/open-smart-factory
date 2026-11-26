"""调岗即改数据范围：统一判据的回归测试（2026-11-13）。

## 这一组钉的是什么

用户裁定「调岗 = 改数据可见范围」。实现里最容易悄悄错回去的三件事：

  ① 两处判据（中间件 / user_profile）又各自算一遍，界面与过滤不一致；
  ② 部门派生把 `UserWorkshop` 的**显式特批**覆盖掉（静默收权）；
  ③ 只处理 team 节点，人挂在部门层时派生不出车间（返回空集合，什么也看不到）。

三条都不会报错，只有现场"我调岗了怎么还能看老车间 / 怎么一条都看不到"才发现。
"""

from django.test import TestCase, override_settings

from common.middleware import resolve_workshops
from common.models import UserWorkshop
from common.tests import make_user
from common.workshop_scope import resolve_user_workshops, scope_source
from dashboard.roles import visible_workshops
from mdm.models import Employee, OrgUnit

BAG, PRINT, COATING = "bag", "print", "coating"


def mk_unit(code, name, kind, parent=None, workshop=""):
    return OrgUnit.objects.create(code=code, name=name, kind=kind,
                                  parent=parent, workshop=workshop)


class OrgDerivedScopeTests(TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.group = mk_unit("G-QA", "测试集团", "group")
        self.site = mk_unit("S-QA", "测试厂区", "site", self.group)
        self.dept = mk_unit("D-QA", "生产部", "dept", self.site)
        self.bag = mk_unit("T-QA-BAG", "制袋车间", "team", self.dept, BAG)
        self.print = mk_unit("T-QA-PRINT", "凹印车间", "team", self.dept, PRINT)
        self.coating = mk_unit("T-QA-COAT", "淋膜车间", "team", self.dept, COATING)
        self.other_dept = mk_unit("D-QA2", "仓储部", "dept", self.site)

        # 「车间主任」的 workshops=[]（受限角色），不会命中"管理层不限"直通。
        self.user = make_user("qa_scope_emp", role="车间主任")
        self.emp = Employee.objects.create(
            employee_no="QA-SCOPE-1", name="测试员工",
            org_unit=self.bag, user=self.user)

    def move_to(self, unit):
        self.emp.org_unit = unit
        self.emp.save(update_fields=["org_unit"])
        # 判据每个请求重算、不缓存；这里不需要刷新 user 实例。
        return resolve_user_workshops(self.user)

    def test_team_member_sees_only_that_workshop(self):
        self.assertEqual(resolve_user_workshops(self.user), {BAG})
        self.assertEqual(scope_source(self.user), "org")

    def test_transfer_changes_scope_immediately(self):
        """核心需求：把人从制袋车间调到凹印车间，下一次判定就是新车间。"""
        self.assertEqual(self.move_to(self.bag), {BAG})
        self.assertEqual(self.move_to(self.print), {PRINT})
        self.assertNotIn(BAG, resolve_user_workshops(self.user))

    def test_dept_member_sees_all_child_teams(self):
        """挂在部门层（不是产线）的人，看得到该部门下所有车间。"""
        self.assertEqual(self.move_to(self.dept), {BAG, PRINT, COATING})

    def test_empty_dept_sees_nothing(self):
        """部门下没有任何 team → 空集合，绝不回落成"不限"。"""
        self.assertEqual(self.move_to(self.other_dept), set())
        self.assertNotIn(BAG, resolve_user_workshops(self.user))

    def test_explicit_grant_is_exception_override(self):
        """`UserWorkshop` 有行 = 特批覆盖；调岗不该把特批抹掉。"""
        UserWorkshop.objects.create(user=self.user, workshop=COATING)
        self.assertEqual(resolve_user_workshops(self.user), {COATING})
        self.assertEqual(scope_source(self.user), "explicit")
        self.move_to(self.print)
        self.assertEqual(resolve_user_workshops(self.user), {COATING})

    def test_two_judgements_are_identical(self):
        """中间件（数据过滤）与 user_profile（前端）必须是同一个结果。"""
        for unit in (self.bag, self.print, self.dept, self.other_dept):
            self.move_to(unit)
            self.assertEqual(resolve_workshops(self.user),
                             visible_workshops(self.user),
                             f"{unit.name}：两处判据不一致")

    def test_unrestricted_role_ignores_org(self):
        """管理层 `workshops=None` 直通，不受部门与特批影响。"""
        mgr = make_user("qa_scope_mgr", role="生产主管")
        Employee.objects.create(employee_no="QA-SCOPE-2", name="主管",
                                org_unit=self.bag, user=mgr)
        UserWorkshop.objects.create(user=mgr, workshop=BAG)
        self.assertIsNone(resolve_user_workshops(mgr))
        self.assertEqual(scope_source(mgr), "role_unrestricted")

    def test_superuser_is_unrestricted(self):
        root = make_user("qa_scope_root", superuser=True)
        self.assertIsNone(resolve_user_workshops(root))
        self.assertEqual(scope_source(root), "superuser")

    def test_no_employee_falls_back_to_role_declaration(self):
        """没建档案的账号行为与改动前一致（不因本次改造被放权/收权）。"""
        u = make_user("qa_scope_noemp", role="车间主任")
        self.assertEqual(resolve_user_workshops(u), set())
        self.assertEqual(scope_source(u), "none")
        UserWorkshop.objects.create(user=u, workshop=PRINT)
        self.assertEqual(resolve_user_workshops(u), {PRINT})

    @override_settings(ORG_SCOPE_DERIVATION_ENABLED=False)
    def test_switch_rolls_back_to_old_behavior(self):
        """现场发现某岗位被收权时，一行配置即可回到改动前口径。"""
        self.assertEqual(resolve_user_workshops(self.user), set())
        self.assertEqual(scope_source(self.user), "none")

    def test_anonymous_sees_nothing(self):
        self.assertEqual(resolve_user_workshops(None), set())
        self.assertEqual(scope_source(None), "anonymous")
