"""物料属性模板守卫（P1-1，2026-11-20）。

锁三件事，都是"写错不报错"的类型：
1. 胶粘剂分类有模板，其它分类没有（不能给包材渲染 VOC 之类的空框）；
2. 未知属性字段被拒（手滑写错键名 → 值静默丢失，比报错难查）；
3. number 类型非数字被拒。
"""
from django.test import SimpleTestCase

from mdm.material_attributes import (CATEGORY_TEMPLATES, GLUE_ATTRIBUTES,
                                     validate_attributes)


class _P:
    def __init__(self, category=""):
        self.category = category


class MaterialAttributeTests(SimpleTestCase):
    def test_glue_category_has_template(self):
        tpl = CATEGORY_TEMPLATES.get("胶粘剂")
        self.assertIs(tpl, GLUE_ATTRIBUTES)
        # 国标来源的必有关键字段必须在
        for key in ("food_contact_grade", "solid_content", "viscosity",
                    "voc", "shelf_life"):
            self.assertIn(key, tpl, f"胶粘剂模板缺 {key}")

    def test_other_category_has_no_template(self):
        # 包材/原料不该有胶水属性模板（否则前端给它们渲一堆空框）
        self.assertNotIn("包装", CATEGORY_TEMPLATES)
        self.assertEqual(validate_attributes("packaging", "包装", {"x": 1}), [])

    def test_unknown_key_rejected_for_glue(self):
        errs = validate_attributes("raw", "胶粘剂", {"no_such_attr": 1})
        self.assertTrue(errs, "未知属性字段必须被拒绝，不能静默丢")

    def test_number_field_rejects_text(self):
        errs = validate_attributes("raw", "胶粘剂", {"solid_content": "六十"})
        self.assertTrue(errs, "固含量填中文必须报错")

    def test_valid_attributes_pass(self):
        ok = {"solid_content": "60", "viscosity": 1000,
              "food_contact_grade": "间接接触"}
        self.assertEqual(validate_attributes("raw", "胶粘剂", ok), [])

    def test_empty_or_none_ok(self):
        self.assertEqual(validate_attributes("raw", "胶粘剂", None), [])
        self.assertEqual(validate_attributes("raw", "胶粘剂", {}), [])
