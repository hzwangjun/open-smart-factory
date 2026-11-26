"""部门 → 默认角色模板（P2，2026-11-12）。

盯的是三类不会报错的事：

  ① 模板回落到哪一层搞错 —— 空列表被当成"没配"、"改了没保存"看起来
     像保存成功；
  ② 写入不校验 —— 角色名打错一个字不会报错，只在新建账号时静默漏掉一个；
  ③ 给车间/厂区存模板 —— 界面上的「所属部门」下拉只列 kind=dept，
     那条数据永远没人读，也没人会去删。
"""

from django.test import TestCase

from common.tests import make_user

#: 测试库是空的（真实主库里 11 个部门是 `seed_demo` 建的，TestCase 看不到）。
#: 所以要在 setUp 里把部门建出来 —— 用 `DEPT_ROLE_TEMPLATES` 的键，
#: 保证"代码声明了哪些部门"与"组织里有哪些部门"在测试里逐字对齐。
DEPT_NAMES = {
    "D-ADM": "行政部", "D-EQP": "设备部", "D-FIN": "财务部",
    "D-GM": "总经办", "D-HR": "人事部", "D-IT": "IT部",
    "D-PMC": "PMC/精益部", "D-PROD": "生产部", "D-STR": "战略部",
    "D-TECH": "工艺部/研发部", "D-WH": "仓储部",
}


def seed_depts():
    from dashboard.roles import DEPT_ROLE_TEMPLATES
    from mdm.models import OrgUnit

    for code in DEPT_ROLE_TEMPLATES:
        OrgUnit.objects.create(code=code, name=DEPT_NAMES.get(code, code),
                               kind="dept")
    prod = OrgUnit.objects.get(code="D-PROD")
    OrgUnit.objects.create(code="T-BAG", name="制袋车间", kind="team",
                           parent=prod, workshop="bag")


class DeptTemplateFallbackTests(TestCase):
    """`dept_role_template()` 的三档回落（2026-11-12）。"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.mgr = make_user("qa_tpl_mgr", role="系统管理员")
        self.client.force_login(self.mgr)

    def test_code_defaults_are_readable(self):
        from dashboard.roles import dept_role_template

        prod = dept_role_template("D-PROD")
        self.assertEqual(prod["source"], "code")
        self.assertIn("生产主管", prod["roles"])
        self.assertIn("机台长", prod["roles"])
        # 显式写 [] 的部门也是 code，不是 none
        tech = dept_role_template("D-TECH")
        self.assertEqual(tech["source"], "code")
        self.assertEqual(tech["roles"], [])

    def test_new_department_has_source_none(self):
        """组织架构新加了部门、没人填模板 → none（界面给"去设置"引导）。"""
        from dashboard.roles import dept_role_template
        from mdm.models import OrgUnit

        OrgUnit.objects.create(code="D-NEW", name="新部门", kind="dept")
        self.assertEqual(dept_role_template("D-NEW"),
                         {"roles": [], "source": "none", "note": ""})

    def test_db_row_overrides_code_and_keeps_empty_list(self):
        """关键：`roles=[]` 存下去必须仍是 db，不能回落成代码默认。

        否则管理员"清空模板"之后，下次打开又冒出代码里那 3 个角色 ——
        而且界面会显示 source=code，看起来像自己没保存。
        """
        from common.models import DeptRoleTemplate
        from dashboard.roles import dept_role_template

        DeptRoleTemplate.objects.create(org_code="D-PROD", roles=[])
        self.assertEqual(dept_role_template("D-PROD"),
                         {"roles": [], "source": "db", "note": ""})
        DeptRoleTemplate.objects.filter(org_code="D-PROD").update(
            roles=["仓管员"], note="临时借调")
        got = dept_role_template("D-PROD")
        self.assertEqual(got["roles"], ["仓管员"])
        self.assertEqual(got["source"], "db")
        self.assertEqual(got["note"], "临时借调")


class DeptTemplateApiTests(TestCase):
    """GET 全量 + PUT 单个（接口级，含反面用例）。"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        seed_depts()
        self.mgr = make_user("qa_tpl_api", role="系统管理员")
        self.client.force_login(self.mgr)
        self.url = "/api/v1/common/dept-templates/"

    def get(self):
        return self.client.get(self.url)

    def put(self, code, payload):
        return self.client.put(self.url + code + "/", data=payload,
                               content_type="application/json")

    def test_overview_lists_every_dept_with_source(self):
        body = self.get().json()
        self.assertEqual(len(body["depts"]), 11)
        self.assertTrue(all("source" in d and "roles" in d for d in body["depts"]))
        prod = next(d for d in body["depts"] if d["org_code"] == "D-PROD")
        self.assertEqual(prod["source"], "code")
        self.assertIn("车间主任", prod["roles"])

    def test_unused_roles_is_a_real_gap_list(self):
        """销售员/采购员没有部门模板 —— 因为组织架构没有销售部/采购部。

        这条同时防止有人"为了清单好看"把角色硬塞进不相干的部门。
        """
        body = self.get().json()
        self.assertIn("销售员", body["unused_roles"])
        self.assertIn("采购员", body["unused_roles"])
        self.assertIn("系统管理员", body["unused_roles"])
        self.assertNotIn("仓管员", body["unused_roles"])

    def test_put_overrides_and_get_reads_back(self):
        resp = self.put("D-TECH", {"roles": ["计划员", "设备维护"], "note": "试运行"})
        self.assertEqual(resp.status_code, 200, resp.content[:200])
        self.assertEqual(resp.json()["source"], "db")
        got = next(d for d in self.get().json()["depts"]
                   if d["org_code"] == "D-TECH")
        self.assertEqual(got["source"], "db")
        self.assertEqual(got["roles"], ["计划员", "设备维护"])
        self.assertEqual(got["note"], "试运行")

    def test_empty_roles_clears_template_and_stays_db(self):
        self.assertEqual(self.put("D-PROD", {"roles": []}).status_code, 200)
        got = next(d for d in self.get().json()["depts"]
                   if d["org_code"] == "D-PROD")
        self.assertEqual(got["roles"], [])
        self.assertEqual(got["source"], "db")

    def test_put_twice_is_idempotent(self):
        payload = {"roles": ["仓管员"]}
        self.assertEqual(self.put("D-WH", payload).status_code, 200)
        self.assertEqual(self.put("D-WH", payload).status_code, 200)
        from common.models import DeptRoleTemplate

        self.assertEqual(DeptRoleTemplate.objects.filter(org_code="D-WH").count(), 1)

    def test_duplicates_are_deduped_in_order(self):
        resp = self.put("D-WH", {"roles": ["仓管员", "计划员", "仓管员"]})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["roles"], ["仓管员", "计划员"])

    def test_bad_payloads_are_rejected(self):
        cases = [
            ("D-WH", {"roles": ["不存在的角色"]}, 400),
            ("D-WH", {"roles": "仓管员"}, 400),
            ("D-WH", {"roles": [1]}, 400),
            ("D-WH", {"roles": [f"R{i}" for i in range(9)]}, 400),
            ("T-BAG", {"roles": ["仓管员"]}, 404),   # 车间层：界面上永远用不到
            ("D-NOPE", {"roles": []}, 404),
        ]
        for code, payload, expect in cases:
            r = self.put(code, payload)
            self.assertEqual(r.status_code, expect,
                             f"{code}/{payload} 应 {expect}，实得 {r.status_code}")

    def test_unknown_role_message_tells_what_to_do(self):
        r = self.put("D-WH", {"roles": ["不存在"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("请先在角色权限页新建", r.json()["detail"])

    def test_readonly_role_cannot_write(self):
        """只读角色不能改模板（DenyReadonlyRoleWrites 必须挂上）。"""
        ro = make_user("qa_tpl_ro", role="运维工程师")
        self.client.force_login(ro)
        self.assertEqual(self.put("D-WH", {"roles": []}).status_code, 403)

    def test_delete_restores_code_default(self):
        """「恢复默认」= 删库行回落代码，不是把当前代码值复制成一份快照。

        后者会让人以为恢复成功了，但下次 `DEPT_ROLE_TEMPLATES` 改了，
        这个部门还停在旧值上 —— 而且 source=db 看起来像管理员手工配过。
        """
        self.assertEqual(self.put("D-PROD", {"roles": ["仓管员"]}).status_code, 200)
        r = self.client.delete(self.url + "D-PROD/")
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertTrue(r.json()["deleted"])
        got = next(d for d in self.get().json()["depts"]
                   if d["org_code"] == "D-PROD")
        self.assertEqual(got["source"], "code")
        self.assertIn("生产主管", got["roles"])

    def test_delete_on_undeclared_dept_reports_none(self):
        from mdm.models import OrgUnit

        OrgUnit.objects.create(code="D-NEW", name="新部门", kind="dept")
        self.assertEqual(self.put("D-NEW", {"roles": ["仓管员"]}).status_code, 200)
        r = self.client.delete(self.url + "D-NEW/")
        self.assertEqual(r.json()["source"], "none")

    def test_delete_is_idempotent(self):
        self.assertEqual(self.client.delete(self.url + "D-WH/").status_code, 200)
        r = self.client.delete(self.url + "D-WH/")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["deleted"])

    def test_new_role_created_on_page_is_selectable(self):
        """页面新建的角色（只在 Group 里，不在 ROLES 里）必须能写进模板。

        `known_roles = Group ∪ ROLES`：只读一边会让"刚建的角色配不进模板"，
        而用户会以为是模板坏了。
        """
        from django.contrib.auth.models import Group

        Group.objects.create(name="临时质检员")
        r = self.put("D-TECH", {"roles": ["临时质检员"]})
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertIn("临时质检员", self.get().json()["known_roles"])
