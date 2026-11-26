"""组织架构：四条层级不变式 + 车间码唯一 + 删除保护 + 树接口计数。

这些规则的共同点是：**违反之后系统不会报错，只会悄悄给出错的数**——
比如部门挂到集团下，树还是画得出来，只是"厂区"这一层永远为空；
车间码重复，授权映射就会把两个人指到同一个车间。
所以每条都单独测。
"""

from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase

from common.enums import Workshop
from mdm.models import (Employee, OrgKind, OrgUnit, OrgUnitProtected, Position)


class OrgFixture(TestCase):
    def setUp(self):
        self.group = OrgUnit.objects.create(code="G-T", name="测试集团",
                                           kind=OrgKind.GROUP)
        self.site = OrgUnit.objects.create(code="S-T", name="测试厂区",
                                          kind=OrgKind.SITE, parent=self.group)
        self.dept = OrgUnit.objects.create(code="D-T", name="生产部",
                                          kind=OrgKind.DEPT, parent=self.site)
        self.team = OrgUnit.objects.create(
            code="T-T", name="制袋车间", kind=OrgKind.TEAM, parent=self.dept,
            workshop=Workshop.BAG)


class HierarchyInvariantTests(OrgFixture):
    """① 层级匹配 / ② 车间码 / ③ 环。"""

    def _clean(self, unit):
        unit.clean()      # 直接调 clean，等价于 API 写入时序列化器做的事

    def test_group_must_be_root(self):
        bad = OrgUnit(code="G-BAD", name="错挂集团", kind=OrgKind.GROUP,
                      parent=self.site)
        with self.assertRaises(ValidationError) as cm:
            self._clean(bad)
        self.assertIn("集团是最顶层", str(cm.exception))

    def test_site_must_hang_under_group(self):
        bad = OrgUnit(code="S-BAD", name="错挂工厂", kind=OrgKind.SITE,
                      parent=self.dept)
        with self.assertRaises(ValidationError) as cm:
            self._clean(bad)
        self.assertIn("必须挂在集团下面", str(cm.exception))

    def test_dept_must_hang_under_site(self):
        bad = OrgUnit(code="D-BAD", name="错挂部门", kind=OrgKind.DEPT,
                      parent=self.group)
        with self.assertRaises(ValidationError) as cm:
            self._clean(bad)
        # 2026-11-24 术语统一：site 层的显示名「厂区」→「工厂」，
        # 报错文案由 _PARENT_KIND_LABEL 生成，断言随之更新（不是删断言）。
        self.assertIn("必须挂在工厂下面", str(cm.exception))

    def test_team_must_hang_under_dept(self):
        bad = OrgUnit(code="T-BAD", name="错挂车间", kind=OrgKind.TEAM,
                      parent=self.site, workshop=Workshop.FABRIC)
        with self.assertRaises(ValidationError) as cm:
            self._clean(bad)
        self.assertIn("必须挂在部门下面", str(cm.exception))

    def test_workshop_unique_across_org_units(self):
        dup = OrgUnit(code="T-DUP", name="重复车间", kind=OrgKind.TEAM,
                      parent=self.dept, workshop=Workshop.BAG)
        with self.assertRaises(ValidationError) as cm:
            self._clean(dup)
        self.assertIn("已经被", str(cm.exception))

    def test_workshop_only_on_team(self):
        bad = OrgUnit(code="D-WS", name="部门带车间", kind=OrgKind.DEPT,
                      parent=self.site, workshop=Workshop.BAG)
        with self.assertRaises(ValidationError) as cm:
            self._clean(bad)
        self.assertIn("只有「科室/车间」这一层能填车间码", str(cm.exception))

    def test_team_requires_workshop(self):
        bad = OrgUnit(code="T-NOWS", name="没车间码", kind=OrgKind.TEAM,
                      parent=self.dept)
        with self.assertRaises(ValidationError) as cm:
            self._clean(bad)
        self.assertIn("必须选择对应车间", str(cm.exception))

    def test_parent_cannot_be_self(self):
        self.dept.parent = self.dept
        with self.assertRaises(ValidationError) as cm:
            self._clean(self.dept)
        self.assertIn("上级不能选自己", str(cm.exception))

    def test_parent_cannot_be_descendant(self):
        """把厂区的上级设成自己的下级（部门）→ 环。"""
        self.site.parent = self.dept
        with self.assertRaises(ValidationError) as cm:
            self._clean(self.site)
        self.assertIn("不能选自己的下级", str(cm.exception))


class DeleteProtectionTests(OrgFixture):
    """④ 删除保护：有下级 / 岗位 / 员工都不许删，且文案要指路。"""

    def test_cannot_delete_with_children(self):
        with self.assertRaises(OrgUnitProtected) as cm:
            self.dept.delete()
        self.assertIn("下级组织", str(cm.exception))

    def test_cannot_delete_with_employees(self):
        pos = Position.objects.create(org_unit=self.team, name="操作工")
        Employee.objects.create(employee_no="E-T-1", name="张三",
                                org_unit=self.team, position=pos)
        with self.assertRaises(OrgUnitProtected) as cm:
            self.team.delete()
        message = str(cm.exception)
        self.assertIn("岗位", message)
        self.assertIn("员工", message)
        # 文案里提到的处置方式必须真的存在（改上级/改归属/停用都在 API 里）
        self.assertIn("改归属或停用", message)

    def test_can_delete_empty_leaf(self):
        empty = OrgUnit.objects.create(code="T-EMPTY", name="空车间",
                                       kind=OrgKind.TEAM, parent=self.dept,
                                       workshop=Workshop.FABRIC)
        empty.delete()
        self.assertFalse(OrgUnit.objects.filter(code="T-EMPTY").exists())


class OrgTreeApiTests(OrgFixture):
    """树接口：employees_total 必须含后代，include_children 必须真的含子孙。"""

    def setUp(self):
        super().setUp()
        from django.contrib.auth.models import Permission
        user = User.objects.create_user("qa_org", password="x")
        user.user_permissions.add(Permission.objects.get(content_type__app_label="auth", codename="change_group"))
        self.client.force_login(user)
        # 生产部直挂 1 人；制袋车间挂 2 人 → 生产部 employees_total 应为 3
        self.pos_dept = Position.objects.create(org_unit=self.dept, name="生产经理")
        self.pos_team = Position.objects.create(org_unit=self.team, name="操作工")
        Employee.objects.create(employee_no="E100", name="马志强",
                                org_unit=self.dept, position=self.pos_dept)
        Employee.objects.create(employee_no="E101", name="张三",
                                org_unit=self.team, position=self.pos_team)
        Employee.objects.create(employee_no="E102", name="李四",
                                org_unit=self.team, position=self.pos_team)

    def _find(self, nodes, code):
        for node in nodes:
            if node["code"] == code:
                return node
            found = self._find(node["children"], code)
            if found:
                return found
        return None

    def test_tree_counts_employees_total_includes_descendants(self):
        r = self.client.get("/api/v1/mdm/org/tree/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        nodes = r.json()["results"]
        dept = self._find(nodes, "D-T")
        # 这是本用例的重点：**含后代**合计，不是本节点人数
        self.assertEqual(dept["counts"]["employees"], 1, "本节点人数")
        self.assertEqual(dept["counts"]["employees_total"], 3, "含后代合计")
        self.assertEqual(dept["counts"]["children"], 1)
        self.assertEqual(dept["counts"]["positions"], 1)

        team = self._find(nodes, "T-T")
        self.assertEqual(team["counts"]["employees"], 2)
        self.assertEqual(team["counts"]["employees_total"], 2,
                         "叶子节点的合计应等于自身")
        self.assertEqual(team["workshop"], Workshop.BAG)

    def test_employees_include_children(self):
        dept_id = self.dept.pk
        only_dept = self.client.get(f"/api/v1/mdm/employees/?org_unit={dept_id}")
        self.assertEqual(only_dept.json()["count"], 1, "不含下级时只有本部门 1 人")

        with_children = self.client.get(
            f"/api/v1/mdm/employees/?org_unit={dept_id}&include_children=1")
        self.assertEqual(with_children.json()["count"], 3, "含下级应返回 3 人")

    def test_employee_list_does_not_leak_user_fields(self):
        """员工列表只下发 user_id/username，不下发账号的其它字段。"""
        user = User.objects.create_user("qa_emp_link", password="secret")
        Employee.objects.create(employee_no="E103", name="王五",
                                org_unit=self.team, user=user)
        body = self.client.get("/api/v1/mdm/employees/?kw=E103").json()
        row = body["results"][0]
        self.assertEqual(row["username"], "qa_emp_link")
        for forbidden in ("password", "is_superuser", "is_staff", "last_login"):
            self.assertNotIn(forbidden, row)

    def test_org_unit_write_goes_through_invariants(self):
        """API 写入必须走模型 clean：把部门挂到集团下应 400，不是 500/静默存。"""
        r = self.client.post("/api/v1/mdm/org-units/", {
            "code": "D-BADAPI", "name": "错挂部门", "kind": OrgKind.DEPT,
            "parent": self.group.pk}, content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertFalse(OrgUnit.objects.filter(code="D-BADAPI").exists())

    def test_delete_with_employees_returns_400(self):
        r = self.client.delete(f"/api/v1/mdm/org-units/{self.team.pk}/")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("不能删除", r.json()["detail"])


class BomInlineEditTests(TestCase):
    """BOM 行内编辑：**只开放叶子属性**，结构字段一概不动。

    原来整表只读（唯一写入口 `PUT /products/{id}/bom/` 至今不存在），
    现场连改一个用量都要跑 seed。现在放开 quantity / loss_rate / unit / remark。
    """

    def setUp(self):
        from common.enums import Workshop
        from common.models import UserWorkshop
        from mdm.models import Bom, Product, ProductCategory, ProductType

        # BOM 的可见性走 scoped(Bom, "product__workshop")：产品必须挂在某个车间，
        # 且当前用户要有该车间授权，否则列表/详情直接 404（不是"空列表"）。
        user = User.objects.create_user("qa_bom", password="x")
        UserWorkshop.objects.create(user=user, workshop=Workshop.FLEXO)
        self.client.force_login(user)
        self.finished = Product.objects.create(
            code="QA-BOM-P1", name="测试成品", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit="个",
            workshop=Workshop.FLEXO)
        self.raw = Product.objects.create(
            code="QA-BOM-R1", name="测试原料", category=ProductCategory.VEST,
            product_type=ProductType.RAW, unit="kg",
            workshop=Workshop.FLEXO)
        self.root = Bom.objects.create(product=self.finished, quantity=1,
                                       level=0, path="0001")
        # 原料只能用 material_code 字符串当子件（项目既有守卫：原料/包材的
        # 身份是字符串，不许再挂 material 外键，否则同一物料有两个身份）
        self.line = Bom.objects.create(
            product=self.finished, parent=self.root,
            material_code=self.raw.code, material_name=self.raw.name,
            quantity=Decimal("2.5"), loss_rate=Decimal("3"), unit="kg",
            level=1, path="0001.0001")

    def _patch(self, payload):
        return self.client.patch(f"/api/v1/mdm/boms/{self.line.pk}/", payload,
                                 content_type="application/json")

    def test_leaf_fields_are_writable(self):
        r = self._patch({"quantity": "3.5", "loss_rate": "4.5", "unit": "吨",
                         "remark": "行内改"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.line.refresh_from_db()
        self.assertEqual(float(self.line.quantity), 3.5)
        self.assertEqual(float(self.line.loss_rate), 4.5)
        self.assertEqual(self.line.unit, "吨")
        self.assertEqual(self.line.remark, "行内改")

    def test_quantity_must_be_positive(self):
        for bad in ("0", "-1"):
            with self.subTest(quantity=bad):
                r = self._patch({"quantity": bad})
                self.assertEqual(r.status_code, 400, r.content[:200])
                self.line.refresh_from_db()
                self.assertEqual(float(self.line.quantity), 2.5, "被拒后不该改")

    def test_loss_rate_range(self):
        r = self._patch({"loss_rate": "101"})
        self.assertEqual(r.status_code, 400, r.content[:200])
        r2 = self._patch({"loss_rate": "-1"})
        self.assertEqual(r2.status_code, 400, r2.content[:200])

    def test_unit_cannot_be_blank(self):
        r = self._patch({"unit": "  "})
        self.assertEqual(r.status_code, 400, r.content[:200])

    def test_structure_fields_are_ignored(self):
        """改 parent / material 必须**被忽略**（白名单外字段）。

        为什么选"忽略"而不是"报错"：`WhitelistModelSerializer` 的既有约定是
        "不在白名单的字段一律 read_only"，DRF 对 read_only 字段的处理就是忽略。
        改成报错会让它与全项目其他序列化器的行为不一致 —— 那才是更大的坑。
        所以这里断言的是**结果**：parent/material 没变，level/path 也没变。
        """
        from mdm.models import Bom

        other_root = Bom.objects.create(product=self.finished, quantity=1,
                                        level=0, path="0002")
        r = self._patch({"parent": other_root.pk, "material": other_root.pk,
                         "material_code": "SHOULD-NOT-CHANGE",
                         "quantity": "3"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.line.refresh_from_db()
        self.assertEqual(self.line.parent_id, self.root.pk, "parent 竟然被改了")
        self.assertIsNone(self.line.material_id, "material 竟然被改了")
        self.assertEqual(self.line.material_code, self.raw.code,
                         "material_code 竟然被改了（换物料=改结构）")
        self.assertEqual(float(self.line.quantity), 3.0, "同一次请求里的合法字段应生效")

    def test_level_and_path_unchanged_after_edit(self):
        """改 quantity 后 level / path **逐字不变**。

        ⚠ 注意这里"不变"的成立原因，别误读成"save 不碰它们"：
        `Bom.save()` 每次都会用 `_expected_structure()` **重算** level/path。
        之所以改 quantity 之后它们不变，是因为 **parent 没变** —— 重算结果与原来相同。
        换句话说：真正保证树不被破坏的不是"不重算"，而是"重算只依赖 parent"。
        （所以下面断言的是"与改之前逐字相同"，而不是写死某个数字：
         夹具里根节点的 level 由 `_expected_structure` 决定，硬编码会把测试
         绑死在夹具细节上，而不是绑在被测行为上。）
        """
        before = (self.line.level, self.line.path)
        self._patch({"quantity": "9.9"})
        self.line.refresh_from_db()
        self.assertEqual((self.line.level, self.line.path), before,
                         "改用量不该影响层级与路径")
        # 结构一致性：层级仍然等于父层级 + 1，path 仍以父 path 打头
        self.line.refresh_from_db()
        parent = self.line.parent
        self.assertEqual(self.line.level, parent.level + 1)
        self.assertTrue(self.line.path.startswith(parent.path))
