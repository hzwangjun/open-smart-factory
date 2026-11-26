"""账号 ↔ 员工档案对齐（2026-11-12）。

## 为什么需要这一组

实测：14 个账号里 **9 个没有 Employee**，31 个员工没有账号。而审批按
「创建人所属部门」路由 —— 没档案的人在 `dept_of()` 里返回 None，
永远找不到部门负责人。

## 四条必须守住的

① 列表出参不能因为"没有员工档案"而 500（`user.employee` 反向为空会抛
   RelatedObjectDoesNotExist，而这是 9/14 的常态）
② 建档案：给个部门就够，工号留空自动生成
③ **没传 department_id 不等于清空**：只改姓名不能顺手把部门清掉
④ 传 null 才是解绑，且只把 `Employee.user` 置空（档案留着算工龄）
"""

from django.contrib.auth.models import User
from django.test import TestCase

from common.tests import make_user
from mdm.models import Employee, OrgUnit


class UserEmployeeLinkTests(TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.admin = make_user("qa_ue_admin", role="系统管理员")
        self.dept = OrgUnit.objects.create(code="D-QA", name="质量部", kind="dept")
        self.target = make_user("qa_ue_user", role="仓管员")
        self.client.force_login(self.admin)

    def patch(self, **body):
        return self.client.patch(f"/api/v1/common/users/{self.target.pk}/", body,
                                 content_type="application/json")

    def test_list_does_not_500_without_employee(self):
        """① 没档案是常态：列表必须能出，department 为空串而不是报错。"""
        resp = self.client.get("/api/v1/common/users/?page_size=200")
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        rows = resp.json()["results"]
        one = next(r for r in rows if r["username"] == "qa_ue_user")
        self.assertEqual(one["department"], "")
        self.assertIsNone(one["department_id"])
        self.assertEqual(one["employee_no"], "")

    def test_link_creates_employee_with_auto_number(self):
        """② 只给部门 → 自动建档案，工号 A-<用户名>。"""
        resp = self.patch(department_id=self.dept.pk)
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        emp = Employee.objects.get(user=self.target)
        self.assertEqual(emp.employee_no, "A-qa_ue_user")
        self.assertEqual(emp.org_unit, self.dept)
        self.assertEqual(emp.name, "qa_ue_user")

    def test_link_with_explicit_number(self):
        resp = self.patch(department_id=self.dept.pk, employee_no="E-1001")
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        self.assertEqual(Employee.objects.get(user=self.target).employee_no, "E-1001")

    def test_patch_without_department_keeps_existing(self):
        """③ 关键：只改姓名不能把部门清掉。"""
        self.patch(department_id=self.dept.pk)
        resp = self.patch(display_name="改个名字")
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        emp = Employee.objects.get(user=self.target)
        self.assertEqual(emp.org_unit, self.dept, "没传 department_id 时不该动档案")

    def test_null_unlinks_but_keeps_employee(self):
        """④ 解绑 ≠ 删档案：员工行还在，只是不再绑这个账号。"""
        self.patch(department_id=self.dept.pk)
        emp_id = Employee.objects.get(user=self.target).pk
        resp = self.patch(department_id=None)
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        emp = Employee.objects.get(pk=emp_id)
        self.assertIsNone(emp.user_id)
        self.assertEqual(emp.org_unit, self.dept, "解绑不清部门")

    def test_relink_moves_department(self):
        other = OrgUnit.objects.create(code="D-QA2", name="技术部", kind="dept")
        self.patch(department_id=self.dept.pk)
        self.patch(department_id=other.pk)
        emp = Employee.objects.get(user=self.target)
        self.assertEqual(emp.org_unit, other)
        self.assertEqual(Employee.objects.filter(user=self.target).count(), 1,
                         "再绑一次不能建出第二条档案")

    def test_duplicate_number_rejected(self):
        Employee.objects.create(employee_no="E-DUP", name="别人",
                                org_unit=self.dept)
        resp = self.patch(department_id=self.dept.pk, employee_no="E-DUP")
        self.assertEqual(resp.status_code, 400, resp.content[:300])
        self.assertFalse(Employee.objects.filter(user=self.target).exists())

    def test_unknown_department_rejected(self):
        resp = self.patch(department_id=999999)
        self.assertEqual(resp.status_code, 400, resp.content[:300])

    def test_department_survives_in_patch_response(self):
        """响应要直接回显部门，否则前端保存后还得再拉一次列表。"""
        body = self.patch(department_id=self.dept.pk).json()
        self.assertEqual(body["department"], "质量部")
        self.assertEqual(body["department_id"], self.dept.pk)
        self.assertTrue(body["employee_no"])
