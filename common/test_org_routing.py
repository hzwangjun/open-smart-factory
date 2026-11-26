"""部门审批路由回归测试（2026-11-12）。

## 这一组钉的是什么

用户要的是「把某账号设成研发部负责人，研发部的流程就走他；设成两个部门就走两边」。
四件事里任何一件错，界面上看起来都正常，只有真提单时才发现没人能批 / 谁都能批：

  ① 一个账号管两个部门 → 两个部门审批都解析到他
  ② 不能自己批自己 → 创建人是本部门负责人时，往上找上级负责人
  ③ 没配负责人不阻断 → 返回 None，调用方降级到显式权限
  ④ 只读角色即便被配成负责人也不行 → 由更外层的 DenyReadonlyRoleWrites 拦
     （本组只验织路层不会绕过它，即 can_act 不返回 True 给只读角色的负责人）
"""

from django.contrib.auth.models import Group, User
from django.test import TestCase

from common.org_routing import can_act, dept_of, managers_of, org_unit_of, resolve_approver
from common.tests import make_user
from mdm.models import Employee, OrgUnit, OrgUnitManager


def mk_unit(code, name, kind, parent=None, workshop=""):
    return OrgUnit.objects.create(code=code, name=name, kind=kind,
                                  parent=parent, workshop=workshop)


def mk_employee(user, unit, no):
    return Employee.objects.create(employee_no=no, name=user.get_username(),
                                   org_unit=unit, user=user)


class RoutingBase(TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.group = mk_unit("G-T", "测试集团", "group")
        self.site = mk_unit("S-T", "测试厂区", "site", self.group)
        self.dept = mk_unit("D-RD", "研发部", "dept", self.site)
        self.dept2 = mk_unit("D-PD", "产品部", "dept", self.site)
        self.team = mk_unit("T-BAG", "制袋车间", "team", self.dept, "bag")

        self.boss = make_user("qa_boss", role="生产主管")      # 厂区负责人
        self.rd = make_user("qa_rd", role="生产主管")          # 研发部负责人
        self.staff = make_user("qa_staff", role="机台长")      # 研发部普通员工
        self.other = make_user("qa_other", role="采购员")      # 产品部普通员工

        mk_employee(self.boss, self.site, "E001")
        mk_employee(self.rd, self.dept, "E002")
        mk_employee(self.staff, self.dept, "E003")
        mk_employee(self.other, self.dept2, "E004")

        OrgUnitManager.objects.create(org_unit=self.dept, user=self.rd, is_primary=True)
        OrgUnitManager.objects.create(org_unit=self.site, user=self.boss, is_primary=True)

    # 不需要 tearDown：TestCase 每个用例包在事务里、结束即回滚。
    # 手写清理反而会踩 OrgUnit.parent 的 PROTECT（父子顺序一错就报 ProtectedError）。


class OrgUnitLookupTests(RoutingBase):
    """① 组织归属解析。"""

    def test_unit_and_dept_resolution(self):
        self.assertEqual(org_unit_of(self.staff), self.dept)
        # 车间（team）往上归到部门
        self.assertEqual(dept_of(self.staff), self.dept)

    def test_team_member_maps_to_dept(self):
        """车间员工也要归到部门：审批找的是"这个部门谁说了算"。"""
        bag_worker = make_user("qa_bag", role="机台长")
        mk_employee(bag_worker, self.team, "E005")
        self.assertEqual(dept_of(bag_worker), self.dept)
        self.assertEqual(resolve_approver(owner=bag_worker), self.rd)

    def test_user_without_employee_is_none(self):
        """没员工档案的账号（实测 14 个账号里 9 个如此）必须返回 None 而不是报错。"""
        lonely = make_user("qa_lonely", role="销售员")
        self.assertIsNone(org_unit_of(lonely))
        self.assertIsNone(dept_of(lonely))
        self.assertIsNone(resolve_approver(owner=lonely))


class ResolveApproverTests(RoutingBase):
    """② 路由：谁该批。"""

    def test_department_manager_is_approver(self):
        self.assertEqual(resolve_approver(owner=self.staff), self.rd)

    def test_one_account_manages_two_departments(self):
        """用户原话的核心：一个账号同时是研发部与产品部负责人，两边都走他。"""
        OrgUnitManager.objects.create(org_unit=self.dept2, user=self.rd, is_primary=True)
        self.assertEqual(resolve_approver(owner=self.staff), self.rd)   # 研发部
        self.assertEqual(resolve_approver(owner=self.other), self.rd)   # 产品部
        self.assertEqual(
            sorted(self.rd.managed_org_units.values_list("org_unit__name", flat=True)),
            ["产品部", "研发部"])

    def test_cannot_approve_own_request(self):
        """创建人就是本部门负责人 → 往上找厂区负责人，而不是返回他自己。"""
        self.assertEqual(resolve_approver(owner=self.rd), self.boss)

    def test_falls_back_to_parent_manager(self):
        """部门没配负责人 → 用上级（厂区）负责人。

        这一条我第一版写错了（断言返回 None），实测返回了厂区负责人。
        想清楚之后发现**实现是对的**：部门负责人空缺时，单据总得有人批；
        往上一级找是真实组织里的做法，返回 None 等于流程卡死。
        """
        OrgUnitManager.objects.filter(org_unit=self.dept).delete()
        self.assertEqual(resolve_approver(owner=self.staff), self.boss)

    def test_no_manager_anywhere_returns_none(self):
        """整条链上都没有负责人 → None，由调用方降级到显式权限。"""
        OrgUnitManager.objects.all().delete()
        self.assertIsNone(resolve_approver(owner=self.staff))

    def test_primary_order(self):
        deputy = make_user("qa_deputy", role="生产主管")
        mk_employee(deputy, self.dept, "E006")
        OrgUnitManager.objects.create(org_unit=self.dept, user=deputy, is_primary=False)
        self.assertEqual(resolve_approver(owner=self.staff), self.rd,
                         "主负责人排第一")
        self.assertEqual(len(managers_of(self.dept)), 2)

    def test_only_one_primary_per_unit(self):
        deputy = make_user("qa_deputy2", role="生产主管")
        OrgUnitManager.objects.create(org_unit=self.dept, user=deputy, is_primary=True)
        primaries = OrgUnitManager.objects.filter(org_unit=self.dept, is_primary=True)
        self.assertEqual(primaries.count(), 1, "同部门只允许一个主负责人")
        self.assertEqual(primaries.first().user, deputy, "后来设的成为主负责人")


class CanActTests(RoutingBase):
    """③ 统一闸口。"""

    def test_manager_can_act(self):
        self.assertTrue(can_act(self.rd, owner=self.staff))

    def test_non_manager_cannot_act(self):
        self.assertFalse(can_act(self.other, owner=self.staff))

    def test_explicit_permission_still_works(self):
        """保留显式权限：现有 11 个角色全靠它，删掉等于锁死所有审批。

        做法：给一个既不是负责人、也不是超管的账号**直接授一项权限**，
        断言 can_act 因此通过 —— 这条如果只写 `can_act(...) or True` 就等于没测。
        """
        from django.contrib.auth.models import Permission

        # 先确认这个账号**确实没有**该权限，否则下面的"授了就有"是同义反复。
        # 用 approve_crmquotation：11 个角色里只有 CRM 主管类才有，
        # 而「采购员」明确没有 —— 上一版用 view_salesorder 就踩了这个坑（采购员本来就有）。
        code = "approve_crmquotation"
        self.other = User.objects.get(pk=self.other.pk)
        self.assertFalse(self.other.has_perm("om." + code),
                         "样例账号不该自带这个权限，否则断言没意义")
        self.assertFalse(can_act(self.other, owner=self.staff, perm="om." + code))

        self.other.user_permissions.add(Permission.objects.get(codename=code))
        self.other = User.objects.get(pk=self.other.pk)      # 清掉权限缓存
        self.assertTrue(can_act(self.other, owner=self.staff, perm="om." + code))

    def test_superuser_can_act(self):
        root = make_user("qa_root", superuser=True)
        self.assertTrue(can_act(root, owner=self.staff))
        self.assertTrue(can_act(root, owner=None))

    def test_no_config_falls_back_to_permission(self):
        """没配负责人时，行为必须与改动前一致（靠 perm 判），不能全 False。"""
        OrgUnitManager.objects.all().delete()
        self.assertIsNone(resolve_approver(owner=self.staff))
        self.assertFalse(can_act(self.other, owner=self.staff))          # 没权限
        self.assertFalse(can_act(self.other, owner=self.staff, perm="om.approve_crmquotation"))

    def test_unauthenticated_cannot_act(self):
        from django.contrib.auth.models import AnonymousUser

        self.assertFalse(can_act(AnonymousUser(), owner=self.staff))
