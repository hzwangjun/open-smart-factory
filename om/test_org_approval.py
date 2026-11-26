"""部门负责人审批的端到端验证（2026-11-12）。

## 为什么要单独一组接口级测试

`common/test_org_routing.py` 测的是路由函数本身（纯逻辑）。但用户要的是
**"把账号设成研发部负责人，研发部的单就归他批"** —— 这句话要成立，
必须证明三个接口级事实：

  ① 被设成负责人、但**没有采购审批角色**的账号，真的能批这张单
  ② 同部门但不是负责人的账号，仍然被拒（不然等于给大家开了绿灯）
  ③ 把负责人删掉后，行为回到改动前（靠显式权限），
     即"没配置"不会把流程卡死，也不会偷偷放宽

第 ① 条是这次需求的核心；第 ③ 条是回滚保险 —— 没有它，
一旦路由写错，现场会把"谁都批不了"当成"权限没配"。
"""

from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase

from common.tests import make_user
from mdm.models import Employee, OrgUnit, OrgUnitManager
from om.purchase_models import PurchaseDemand


class PurchaseApprovalByManagerTests(TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        # 组织：集团 → 厂区 → 生产部 → 制袋车间
        self.group = OrgUnit.objects.create(code="G-A", name="集团", kind="group")
        self.site = OrgUnit.objects.create(code="S-A", name="厂区", kind="site",
                                           parent=self.group)
        self.dept = OrgUnit.objects.create(code="D-PROD", name="生产部", kind="dept",
                                           parent=self.site)
        self.team = OrgUnit.objects.create(code="T-BAG", name="制袋车间", kind="team",
                                           parent=self.dept, workshop="bag")

        # 仓管员：Access 类允许（在列表中），但**不是 buyer**（buyer 只有
        # 系统管理员/采购员/生产主管）—— 这样才能证明"能批"不是角色给的老权限。
        self.manager_user = make_user("qa_prod_mgr", role="仓管员")
        self.colleague = make_user("qa_prod_col", role="仓管员")
        Employee.objects.create(employee_no="M001", name="生产部部长",
                                org_unit=self.dept, user=self.manager_user)
        Employee.objects.create(employee_no="M002", name="生产部同事",
                                org_unit=self.dept, user=self.colleague)

        self.demand = PurchaseDemand.objects.create(
            demand_no="PR-TEST-1", workshop="bag", material_code="MAT-1",
            material_name="无纺布", unit="kg", quantity=100,
            needed_on=date.today(), created_by=self.colleague)

    def act(self, user, action="approve"):
        self.client.force_login(user)
        return self.client.post(f"/api/v1/om/purchase/demands/{self.demand.pk}/{action}/",
                                {"revision": self.demand.revision},
                                content_type="application/json")

    def test_department_manager_can_approve_without_buyer_role(self):
        """核心断言：设成部门负责人就能批，不需要采购审批角色。"""
        self.assertFalse(
            self.manager_user.groups.filter(name__in=["采购员", "系统管理员", "生产主管"]).exists(),
            "这个账号本来不该有采购审批能力，否则断言没意义")
        OrgUnitManager.objects.create(org_unit=self.dept, user=self.manager_user,
                                      is_primary=True)
        resp = self.act(self.manager_user)
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        self.demand.refresh_from_db()
        self.assertEqual(self.demand.status, "approved")

    def test_colleague_still_rejected(self):
        """同部门同事不是负责人 → 仍然 403。"""
        OrgUnitManager.objects.create(org_unit=self.dept, user=self.manager_user,
                                      is_primary=True)
        resp = self.act(self.colleague)
        self.assertEqual(resp.status_code, 403, resp.content[:300])
        self.demand.refresh_from_db()
        self.assertEqual(self.demand.status, "draft")

    def test_manager_covers_two_departments(self):
        """一人管两个部门：另一个部门的单也归他。"""
        other_dept = OrgUnit.objects.create(code="D-WH2", name="仓储部", kind="dept",
                                            parent=self.site)
        other_team = OrgUnit.objects.create(code="T-WH2", name="成品库", kind="team",
                                            parent=other_dept, workshop="composite")
        OrgUnitManager.objects.create(org_unit=self.dept, user=self.manager_user,
                                      is_primary=True)
        OrgUnitManager.objects.create(org_unit=other_dept, user=self.manager_user,
                                      is_primary=True)
        second = PurchaseDemand.objects.create(
            demand_no="PR-TEST-2", workshop="composite", material_code="MAT-2",
            material_name="托盘", unit="个", quantity=10, needed_on=date.today(),
            created_by=self.colleague)
        self.client.force_login(self.manager_user)
        resp = self.client.post(f"/api/v1/om/purchase/demands/{second.pk}/approve/",
                                {"revision": second.revision},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        self.assertTrue(other_team.pk)

    def test_removing_manager_restores_old_behaviour(self):
        """删掉负责人 → 回到"靠角色权限"的老行为：该拒的还是拒。"""
        OrgUnitManager.objects.create(org_unit=self.dept, user=self.manager_user,
                                      is_primary=True)
        self.assertEqual(self.act(self.manager_user).status_code, 200)

        self.demand.refresh_from_db()
        self.demand.status = "draft"
        self.demand.revision += 1
        self.demand.save()
        OrgUnitManager.objects.all().delete()
        resp = self.act(self.manager_user)
        self.assertEqual(resp.status_code, 403, resp.content[:300])

    def test_creator_is_manager_goes_to_parent(self):
        """创建人自己就是部门负责人 → 往上找厂区负责人，不能自己批自己。"""
        site_boss = make_user("qa_site_boss", role="仓管员")
        Employee.objects.create(employee_no="M003", name="厂区长",
                                org_unit=self.site, user=site_boss)
        OrgUnitManager.objects.create(org_unit=self.dept, user=self.manager_user,
                                      is_primary=True)
        OrgUnitManager.objects.create(org_unit=self.site, user=site_boss,
                                      is_primary=True)
        own = PurchaseDemand.objects.create(
            demand_no="PR-TEST-3", workshop="bag", material_code="MAT-3",
            material_name="胶带", unit="卷", quantity=5, needed_on=date.today(),
            created_by=self.manager_user)
        # 自己批自己的单 → 被拒（路由把他解析成上级厂区长，不是他自己）
        self.client.force_login(self.manager_user)
        resp = self.client.post(f"/api/v1/om/purchase/demands/{own.pk}/approve/",
                                {"revision": own.revision},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 403, resp.content[:300])
        # 上级厂区长可以批
        self.client.force_login(site_boss)
        own.refresh_from_db()
        resp2 = self.client.post(f"/api/v1/om/purchase/demands/{own.pk}/approve/",
                                 {"revision": own.revision},
                                 content_type="application/json")
        self.assertEqual(resp2.status_code, 200, resp2.content[:300])
