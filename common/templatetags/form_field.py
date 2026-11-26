# -*- coding: utf-8 -*-
"""表单字段标签 `{% field %}`（2026-11-12）

## 为什么要有这个标签

全站有 198 个"手写字段"（label 包控件）。它们长得几乎一样 —— 标题、必填星号、
控件、说明、错误位 —— 但**每个页面各写了一遍**，于是：

- 改一次字段排布（标题在上还是左），要改 198 处；
- 两个弹窗的字段间距差 4px，没人说得清哪个是对的；
- 新加的字段忘了写 `autocomplete`，被门禁抓了才补。

这个标签把"一个字段"变成**一次调用**：
    {% field "名称" id="fName" required=True ph="例如 云端主力" %}
    {% field "调用协议" id="fKind" kind="select" choices="openai:OpenAI 兼容|ollama:本地 Ollama" %}
    {% field "启动参数" id="mArgs" kind="textarea" rows=3 %}
    {% field "设为默认" id="fDefault" kind="check" %}

## 为什么是模板标签，不是 `{% include %}`

include 的参数只能一个一个 `with` 传，选择项（options）根本没法在模板里就地
构造 —— 要么在视图里拼好塞进 context（一个字段加一条视图代码），要么在每个
include 前写一段 `{% for %}`。标签把"字段定义"留在一行里，读起来还是一张表单。

## 它和弹窗渲染器（base.html 的 x-for）是什么关系

**两个渲染器，一份契约。** 弹窗的字段是 Alpine 在浏览器里循环生成的
（`dlg.fields`），服务端渲染不到；页面上的字段是 Django 渲的。想让两边真正
合一，只能把所有弹窗改成服务端渲染 —— 那会把"打开弹窗"变成一次请求，
代价远大于收益。

所以：两边各自渲染，但**类名契约必须一致**（`.field` / `.inp` / `.req` /
`.ferr` / `.fhint` / `is-row` / `is-compact`）。契约由
`common/tests_form_field.py` 守住 —— 只改一边会红，这正是本仓对"不得不
重复的两份数据"的一贯做法（见 `tools/check_ui_tokens.py` 的文件头）。

## 支持到哪、不支持到哪

支持：text / number / date / color / password / search、textarea、select、
checkbox；必填、说明、占位、长度、min/max/step、只读、紧凑变体、整行变体。

不支持（保持手写，理由写在各自的页面注释里）：
- 需要 `x-model` 双向绑定的字段（Alpine 弹窗里的那些）—— 静态渲染拿不到状态
- 选项需要运行时拉取的 `<select>`（例如"关联对象""可用数据属性"）
- 依赖 JS 动态显隐的字段组（`#fGenerationConfig` 那一类）
"""
from django import template

register = template.Library()

#: 允许的控件类型。不在表里的一律按 text 处理 —— 宁可画成文本框，
#: 也不要在模板里静默不渲染（那会变成一个看不见的空格子）。
KINDS = ("text", "textarea", "select", "check")


def _parse_choices(raw):
    """`"openai:OpenAI 兼容|ollama:本地 Ollama"` -> [(value, label), ...]

    为什么用字符串而不是列表：模板标签的参数来自模板源码，Django 模板语法
    里没有列表字面量。用 `|` 分隔比在视图里拼列表少一层间接 —— 字段定义
    就在字段旁边，读完一行就知道这个下拉有哪些选项。
    值里不允许出现 `:` 或 `|`（例如 URL）—— 出现了就整体当作标签用，
    不截断：宁可显示得难看，也不要把选项值悄悄改坏。
    """
    out = []
    for item in (raw or "").split("|"):
        item = item.strip()
        if not item:
            continue
        if ":" in item and item.index(":") < 40:
            value, label = item.split(":", 1)
            out.append((value.strip(), label.strip()))
        else:
            out.append((item, item))
    return out


@register.simple_tag
def field(label="", id="", name="", kind="text", type="", value="",
          choices="", ph="", hint="", hint_id="", required=False, checked=False,
          rows=3, maxlength="", min="", max="", step="", readonly=False,
          disabled=False, compact=False, block=False, cls=""):
    """渲染一个字段。所有参数都是可选的，缺什么就不渲染什么属性。

    注意 `type` 与 `kind` 是两回事：
      kind  决定用哪个控件（input / textarea / select / checkbox）
      type  只在 kind="text" 时生效，是 `<input type>`（number / date / color …）
    混成一个参数的后果：想画一个数字输入框得写 kind="number"，而渲染器会以为
    你要一个 number 类型的控件分支 —— 然后找不到对应模板，画成空。
    """
    kind = (kind or "text").strip().lower()
    if kind not in KINDS:
        kind = "text"
    return template.loader.render_to_string("app/_field.html", {
        "f": {
            "label": label, "id": id or name, "name": name or id,
            "kind": kind,
            "type": (type or "").strip(),
            "value": value, "choices": _parse_choices(choices),
            "ph": ph, "hint": hint, "hint_id": hint_id,
            "required": bool(required), "checked": bool(checked),
            "rows": rows, "maxlength": maxlength,
            "min": min, "max": max, "step": step,
            "readonly": bool(readonly), "disabled": bool(disabled),
            "compact": bool(compact), "block": bool(block), "cls": cls,
        },
    })
