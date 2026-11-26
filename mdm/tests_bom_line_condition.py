"""BOM 行选择条件守卫（2026-11-24 P0 / G2，150% BOM）。

锁五件事：
1. 空条件 = 永远选中（存量 18 张 BOM 每行都空 → 行为不变）；
2. 条件命中 / 不命中，按客户、按克重区间；
3. 缺维度 = 不满足（不是通配，否则越写越宽）；
4. 未知操作符 → 报错不猜（宁可少扣料，不能多扣）；
5. 一张 BOM 覆盖两客户 = 行数不同但 BOM 张数不变（省维护的判据）。
"""
from django.test import SimpleTestCase, TestCase

from mdm.bom_selection import filter_bom_lines, line_selected


class _Line:
    def __init__(self, cond):
        self.selection_condition = cond


class LineSelectedTests(SimpleTestCase):
    def test_empty_condition_always_selected(self):
        """空 dict / None / 非 dict → 选中。这是存量兼容的命门。"""
        for cond in ({}, None, "", []):
            self.assertTrue(line_selected(cond, {}), f"{cond!r} 应默认选中")

    def test_condition_hit(self):
        cond = {"op": "and", "items": [
            {"char": "customer", "op": "in", "value": ["C001", "C002"]}]}
        self.assertTrue(line_selected(cond, {"customer": "C002"}))
        self.assertFalse(line_selected(cond, {"customer": "C999"}))

    def test_numeric_range(self):
        cond = {"op": "and", "items": [
            {"char": "grammage", "op": "gte", "value": "80"}]}
        self.assertTrue(line_selected(cond, {"grammage": "80"}))
        self.assertTrue(line_selected(cond, {"grammage": "120"}))
        self.assertFalse(line_selected(cond, {"grammage": "70"}))

    def test_missing_dimension_does_not_match(self):
        """上下文没有该维度 → 不满足（不是通配）。"""
        cond = {"op": "and", "items": [
            {"char": "customer", "op": "eq", "value": "C001"}]}
        self.assertFalse(line_selected(cond, {}))

    def test_or_logic(self):
        cond = {"op": "or", "items": [
            {"char": "customer", "op": "eq", "value": "C1"},
            {"char": "grammage", "op": "gte", "value": "100"}]}
        self.assertTrue(line_selected(cond, {"grammage": "120"}))
        self.assertTrue(line_selected(cond, {"customer": "C1"}))
        self.assertFalse(line_selected(cond, {"customer": "C2", "grammage": "50"}))

    def test_unknown_operator_raises(self):
        """未知操作符必须报错 —— 静默当 eq 会扣错料。"""
        cond = {"op": "and", "items": [
            {"char": "customer", "op": "like", "value": "C%"}]}
        with self.assertRaises(ValueError) as cm:
            line_selected(cond, {"customer": "C001"})
        self.assertIn("like", str(cm.exception))

    def test_filter_keeps_unconditional_rows(self):
        """150% BOM：一张 BOM 里普通行 + 两客户条件行，按客户过滤后行数不同。"""
        lines = [
            _Line({}),                                            # 通用行
            _Line({"op": "and", "items": [
                {"char": "customer", "op": "eq", "value": "C001"}]}),
            _Line({"op": "and", "items": [
                {"char": "customer", "op": "eq", "value": "C002"}]}),
        ]
        self.assertEqual(len(filter_bom_lines(lines, {"customer": "C001"})), 2)
        self.assertEqual(len(filter_bom_lines(lines, {"customer": "C002"})), 2)
        # BOM 张数不变，只是每次选中的行不同 —— 这就是"省维护"的判据
        self.assertEqual(len(lines), 3)


class BomLineConditionModelTests(TestCase):
    def test_default_is_empty_dict(self):
        """模型默认空 dict（不是 None），因为前端把它当对象用。"""
        from mdm.models import Bom
        field = Bom._meta.get_field("selection_condition")
        self.assertEqual(field.get_default(), {})
