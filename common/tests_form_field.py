# -*- coding: utf-8 -*-
"""字段标签 `{% field %}` 的守卫（2026-11-12）

为什么需要这个测试：字段标记现在有**两个渲染器** ——
  · 服务端：`templates/app/_field.html`（`{% field %}`）
  · 浏览器：`templates/app/base.html` 里 Alpine 的 `x-for dlg.fields`
两者物理上没法合一（一个在服务器渲染、一个在浏览器里循环），但**类名契约
必须一致**：只改一边，弹窗和页面就会慢慢长得不一样，而这件事没有任何报错。

所以这组测试既验"标签渲染得对"，也验"两边还在用同一套类名"。
"""
from django.template import Context, Template
from django.test import SimpleTestCase

CONTRACT_CLASSES = ("field", "inp", "req", "ferr", "fhint")


def render(tag):
    return Template("{% load form_field %}" + tag).render(Context({}))


class FieldTagTests(SimpleTestCase):

    def test_text_field_contract(self):
        h = render('{% field "名称" id="fName" required=True ph="例如 云端主力" hint="必填" %}')
        for cls in CONTRACT_CLASSES:
            self.assertIn('class="' + cls, h, f"缺契约类 {cls}")
        self.assertIn('is-row', h, "默认应是标签在左的横排变体")
        self.assertIn('id="fName"', h)
        self.assertIn('name="fName"', h)
        self.assertIn('autocomplete="off"', h)
        self.assertIn('placeholder="例如 云端主力"', h)
        self.assertIn('名称', h)

    def test_password_never_reuses_autocomplete_off(self):
        """令牌/密码框必须是 new-password（C-003 明确的一条）。"""
        h = render('{% field "API 密钥" id="fKey" type="password" %}')
        self.assertIn('type="password"', h)
        self.assertIn('autocomplete="new-password"', h)

    def test_select_choices(self):
        h = render('{% field "协议" id="fKind" kind="select" '
                   'choices="openai:OpenAI 兼容|ollama:本地 Ollama" %}')
        self.assertIn('<option value="openai">OpenAI 兼容</option>', h)
        self.assertIn('<option value="ollama">本地 Ollama</option>', h)
        self.assertNotIn('<input', h, "select 不该同时画出一个 input")

    def test_empty_value_choice_keeps_placeholder(self):
        h = render('{% field "生成方式" id="g" kind="select" '
                   'choices=":不启用|skill:内置建模" %}')
        self.assertIn('<option value="">不启用</option>', h)

    def test_checkbox_is_bool_and_keeps_checked(self):
        h = render('{% field "启用" id="fEnabled" kind="check" checked=True %}')
        self.assertIn('is-bool', h)
        self.assertIn('type="checkbox"', h)
        self.assertIn('checked', h)
        self.assertIn('启用', h)

    def test_textarea_and_hint_id(self):
        """hint_id 不能丢：open_ai.js 会按它去改提示文案。"""
        h = render('{% field "密钥说明" id="fKeyHintHost" kind="textarea" rows=3 '
                   'hint="密钥只写不读" hint_id="fKeyHint" %}')
        self.assertIn('<textarea', h)
        self.assertIn('rows="3"', h)
        self.assertIn('id="fKeyHint"', h)
        self.assertIn('密钥只写不读', h)

    def test_variants(self):
        h = render('{% field "上限" id="expRate" compact=True block=True cls="narrow" %}')
        self.assertIn('is-compact', h)
        self.assertIn('is-block', h)
        self.assertIn('narrow', h)

    def test_unknown_kind_falls_back_to_text(self):
        """未知 kind 画成文本框，而不是渲染一个空格子（不报错的错最贵）。"""
        h = render('{% field "X" id="x" kind="wtf" %}')
        self.assertIn('<input', h)
        self.assertIn('type="text"', h)


class RendererContractTests(SimpleTestCase):
    """两个渲染器共用一套类名：只改一边就红。"""

    def _read(self, rel):
        from django.conf import settings
        with open(settings.BASE_DIR / rel, encoding="utf-8") as f:
            return f.read()

    def test_dialog_renderer_uses_same_classes(self):
        base = self._read("templates/app/base.html")
        for cls in CONTRACT_CLASSES:
            self.assertIn('class="' + cls, base,
                          f"弹窗渲染器不再产出 .{cls} —— 两边契约漂了")

    def test_field_template_uses_same_classes(self):
        tpl = self._read("templates/app/_field.html")
        for cls in CONTRACT_CLASSES:
            self.assertIn('class="' + cls, tpl,
                          f"字段片段不再产出 .{cls} —— 两边契约漂了")

    def test_ai_page_uses_the_tag(self):
        h = self._read("templates/app/_open_ai_body.html")
        self.assertIn("{% load form_field %}", h)
        self.assertNotIn('<label class="ai-f"', h,
                         "AI 页还有手写的 ai-f 字段（应改用 {% field %}）")
        for key in ("fName", "fKind", "fKey", "mEnv", "fGenerationHint"):
            self.assertIn(key, h, f"迁移后丢了 JS 依赖的 id：{key}")

    def test_scene_editor_has_compact_scope(self):
        h = self._read("templates/app/_scene_editor.html")
        self.assertIn('id="seInspector" class="se-inspector field-compact-scope"', h)


class PasswordBranchParityTests(SimpleTestCase):
    """两支 input（密码 / 非密码）的属性不许漂。

    为什么要拆两支：C-003 的扫描器读的是源码里的 `autocomplete="..."` 字面量，
    模板表达式当属性值会被它判成非法值。代价是同一行属性写了两遍，
    而"两遍"最容易发生的事就是半年后只改一边 —— 所以这里把两支的
    属性名集合拉出来对一次，多一个 / 少一个都红。
    """

    def _attrs(self, html):
        import re
        m = re.search(r"<input\b([^>]*)>", html)
        self.assertIsNotNone(m, "没渲染出 input")
        return set(re.findall(r"([a-z-]+)=", m.group(1)))

    def test_branches_differ_only_in_autocomplete(self):
        plain = render('{% field "备注" id="x" %}')
        secret = render('{% field "API 密钥" id="x" type="password" %}')
        a, b = self._attrs(plain), self._attrs(secret)
        self.assertEqual(a, b, f"两支属性漂了：普通 {sorted(a - b)} / 密码 {sorted(b - a)}")
        self.assertIn('autocomplete="off"', plain)
        self.assertIn('autocomplete="new-password"', secret)
