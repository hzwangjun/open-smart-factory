"""班组 / 操作工必须取自组织架构主数据（2026-11-11 BUG 修复回归）。

教学型说明：为什么测试放在 serializer 层而不是模型层
--------------------------------------------------
模型上 `team` / `operator_name` 仍是 CharField —— 这是**故意保留**的：
库里已有「甲班 / 演示验证 / 张三」这类历史手填值，直接改成外键会丢数据。
约束加在「写入那一刻」（serializer.validate_*），历史值原样展示、不清空。

四条口径（缺一条都会出生产事故）：
  1. 主数据表为空时放行 —— seed_org 没有被种子编排调用，演示库可能没有组织数据；
     一律拒绝会让所有派工 / 认领直接瘫痪。
  2. 主数据存在后，只接受其中的值。
  3. 与 instance 原值相同放行 —— 存量脏值不许被清洗。
  4. 派工批量入参里也要逐条校验，并把错误定位到第几条。
"""

from django.test import TestCase
from rest_framework import serializers as drf_serializers

from mdm.models import Employee, OrgKind, OrgUnit
from mes.serializers import DispatchIn, WorkOrderSerializer, org_value_ok


class OrgValueOkTests(TestCase):
    """值域函数本身：数据前提 + 正反向。"""

    def test_no_master_data_allows_legacy_value(self):
        # 演示库可能压根没跑过 seed_org；这时不能把派工/认领全堵死。
        self.assertTrue(org_value_ok("team", "随便写的班组"))
        self.assertTrue(org_value_ok("operator_name", "随便写的人"))

    def test_empty_value_is_allowed(self):
        # 允许清空：班组/操作工都是 blank=True，不是必填。
        self.assertTrue(org_value_ok("team", ""))
        self.assertTrue(org_value_ok("operator_name", None))

    def test_team_must_come_from_org_unit(self):
        OrgUnit.objects.create(code="T-TEST", name="织造甲班",
                               kind=OrgKind.TEAM, is_active=True)
        self.assertTrue(org_value_ok("team", "织造甲班"))
        self.assertFalse(org_value_ok("team", "随便写的班组"))

    def test_inactive_team_is_rejected(self):
        OrgUnit.objects.create(code="T-OFF", name="已停用班组",
                               kind=OrgKind.TEAM, is_active=False)
        self.assertFalse(org_value_ok("team", "已停用班组"))

    def test_non_team_org_unit_does_not_count(self):
        # 部门不是班组，不能拿来填「班组」字段。
        OrgUnit.objects.create(code="D-TEST", name="生产部",
                               kind=OrgKind.DEPT, is_active=True)
        self.assertFalse(org_value_ok("team", "生产部"))

    def test_operator_matches_name_or_employee_no(self):
        unit = OrgUnit.objects.create(code="T-EMP", name="制袋甲班",
                                      kind=OrgKind.TEAM, is_active=True)
        Employee.objects.create(employee_no="E001", name="李师傅",
                                org_unit=unit, is_active=True)
        self.assertTrue(org_value_ok("operator_name", "李师傅"))
        self.assertTrue(org_value_ok("operator_name", "E001"))
        self.assertFalse(org_value_ok("operator_name", "路人甲"))


class SerializerValidateTests(TestCase):
    """两个 serializer 的 validate_*：拒绝新脏值，但放行历史值。"""

    def setUp(self):
        OrgUnit.objects.create(code="T-TEST2", name="复合乙班",
                               kind=OrgKind.TEAM, is_active=True)

    def test_workorder_rejects_new_free_text(self):
        s = WorkOrderSerializer()
        with self.assertRaises(drf_serializers.ValidationError):
            s.validate_team("随便写的班组")
        self.assertEqual(s.validate_team("复合乙班"), "复合乙班")

    def test_workorder_keeps_legacy_value(self):
        # 用 SimpleNamespace 冒充 instance，只测 validate_team 这一行的判据，
        # 不牵扯数据库里的工单（建一张合法工单要带产品/路线，与本题无关）。
        from types import SimpleNamespace
        s = WorkOrderSerializer()
        s.instance = SimpleNamespace(team="历史手填甲班")
        self.assertEqual(s.validate_team("历史手填甲班"), "历史手填甲班")
        with self.assertRaises(drf_serializers.ValidationError):
            s.validate_team("另一个随便写的班组")

    def test_dispatch_plans_error_points_to_index(self):
        payload = {"plans": [
            {"workshop": "bag", "plan_qty": 10, "team": "复合乙班"},
            {"workshop": "bag", "plan_qty": 10, "team": "瞎写的班"},
        ]}
        s = DispatchIn(data=payload)
        self.assertFalse(s.is_valid())
        # 错误必须定位到「第 2 条」，不能只说参数错误让人自己一条条试。
        self.assertIn("第 2 条", str(s.errors))
