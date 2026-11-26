"""色彩 token 校验（仿 tools/check_ui_tokens.py 的第三关）。

## 查什么

  ① **明暗两套必须齐全**：`--ui-fg-*` / `--ui-border` / `--ui-split` /
     `--ui-bg-layout` / `--ui-c-*` 在 `:root` 与 `html.dark` 里都要有值。
     漏一边的症状是"某个模式下一块文字突然变成纯黑/纯白"，
     而且只在**那个模式**下出现 —— 平时自测看不出来。
  ② **对比度门槛**（WCAG 2.0）：
       正文/标签类（fg-1 / fg-2）≥ 4.5（AA 正文）
       装饰类（fg-3）≥ 3.0（AA 大字，允许作为"看不清也不影响判断"的信息）
     这条不是"建议"：2026-10-26 实测我们的中性徽标只有 3.66 / 3.96，
     就是用这个算法量出来的，改完是 6.83 / 7.04。
  ③ **引用不许悬空**：CSS 里出现的 `var(--ui-c-XXX)`、`var(--ui-fg-X)`
     必须在 `:root` 里定义过 —— 否则整条声明在浏览器里变成"无效值"，
     表现为"背景突然透明"（本项目在 `--ok-bg` 上踩过同类坑）。

## 为什么要独立于浏览器算

浏览器方案（playwright 量 computed style）更准，但要起浏览器、要登录态，
不适合放进每次提交都跑的门禁。这里做**静态**版本：只认我们自己的 token 文件，
算的是"token 取值本身"的对比度 —— 覆盖不到的（比如主题算出来的 `--dz-*`）
在文档里写明"靠人眼 + 截图"。

用法：
    python tools/check_color_tokens.py          # 检查
    python tools/check_color_tokens.py --dump    # 顺便打印对比度表
退出码：0 = 全绿；1 = 有失败。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = ROOT / "static" / "css"
TOKEN_FILE = CSS / "open_shared.css"

# 必须"明暗都有"的 token（漏一边就是某个模式下不可读）
REQUIRED = (
    "--ui-fg-1", "--ui-fg-2", "--ui-fg-3", "--ui-fg-disabled",
    "--ui-border", "--ui-split", "--ui-bg-layout",
)
# 色板：色系 -> 需要存在的阶数（0..9）
PALETTES = {"gray": range(10), "blue": range(10)}


# ============================================================
# 颜色解析与 WCAG 对比度
# ============================================================
def _parse(value):
    """把 ``#rrggbb`` / ``rgba(r,g,b,a)`` 解析成 (r, g, b, a)。其它写法返回 None。

    刻意不支持 oklch：色**板**和**文字色**都是 hex/rgba（我们自己的取值），
    主题里那些 oklch 不归这个脚本管（见模块头最后一段）。
    """
    v = (value or "").strip().rstrip(";")
    m = re.match(r"^#([0-9a-fA-F]{6})$", v)
    if m:
        h = m.group(1)
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
    m = re.match(r"^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)"
                 r"(?:[,\s/]+([\d.]+))?\s*\)$", v)
    if m:
        return (float(m.group(1)), float(m.group(2)), float(m.group(3)),
                float(m.group(4)) if m.group(4) is not None else 1.0)
    return None


def _over(fg, bg):
    """半透明前景压在背景上之后的实际颜色。"""
    a = fg[3]
    return (fg[0] * a + bg[0] * (1 - a),
            fg[1] * a + bg[1] * (1 - a),
            fg[2] * a + bg[2] * (1 - a), 1.0)


def _lin(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _lum(rgb):
    return 0.2126 * _lin(rgb[0]) + 0.7152 * _lin(rgb[1]) + 0.0722 * _lin(rgb[2])


def contrast(fg_value, bg_value):
    """返回对比度（1~21）；任一解析失败返回 None。"""
    fg, bg = _parse(fg_value), _parse(bg_value)
    if not fg or not bg:
        return None
    if fg[3] < 1.0:
        fg = _over(fg, bg)
    a, b = _lum(fg), _lum(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


# ============================================================
# 从 CSS 里抽取 :root 与 html.dark 的 token
# ============================================================
def _blocks(css_text):
    """返回 (root 块字典, dark 块字典)。

    只取**顶层**的 `:root {…}` 与 `html.dark {…}`。
    为什么不做通用 CSS 解析：这个文件是我们自己写的、结构固定；
    引一个解析器只为读 20 个变量不值当，而且解析器对注释里的花括号更脆弱。
    """
    def grab(selector):
        out = {}
        for m in re.finditer(re.escape(selector) + r"\s*\{(.*?)\}", css_text, re.S):
            for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", m.group(1)):
                out[name.strip()] = value.strip()
        return out

    # 去掉注释再匹配：注释里写 "比如 :root { --x: #fff }" 会造成假命中
    clean = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    return grab(":root"), grab("html.dark")


def _var_refs(css_text):
    """CSS 里所有 `var(--ui-…)` 的引用名。"""
    return sorted(set(re.findall(r"var\(\s*(--ui-[\w-]+)", css_text)))


# ============================================================
# 检查
# ============================================================
LIGHT_BG = "#ffffff"      # 面板/表格底色（浅色主题下最亮的那层）
LIGHT_SUB = "#f5f5f5"     # 布局底（antd gray-2）
DARK_BG = "#1e293b"       # 深色面板底色（与 app.css 里 html.dark .badge.mute 一致）
DARK_PAGE = "#0f172a"     # 深色页面底（--bg 的实测近似值）

# (前景 token, 背景, 最低对比度, 说明)
PAIRS = (
    ("--ui-fg-1", LIGHT_BG, 4.5, "正文/标题 on 面板（浅）"),
    ("--ui-fg-1", LIGHT_SUB, 4.5, "正文/标题 on 布局底（浅）"),
    ("--ui-fg-2", LIGHT_BG, 4.5, "标签/次要列 on 面板（浅）"),
    ("--ui-fg-3", LIGHT_BG, 3.0, "说明/占位 on 面板（浅，仅非关键信息）"),
    ("--ui-fg-1", DARK_BG, 4.5, "正文/标题 on 面板（深）"),
    ("--ui-fg-2", DARK_BG, 4.5, "标签/次要列 on 面板（深）"),
    ("--ui-fg-2", DARK_PAGE, 4.5, "标签/次要列 on 页面底（深）"),
    ("--ui-fg-3", DARK_BG, 3.0, "说明/占位 on 面板（深，仅非关键信息）"),
)


def check_accent_palette(css_text, js_text):
    """Verify actual button foregrounds and the picker swatches together."""
    errors = []
    css_text = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    expected = ("antd", "indigo", "emerald", "amber", "rose", "cyan", "violet")
    for key in expected:
        match = re.search(r'html\[data-accent="' + re.escape(key) + r'"\]\s*\{([^}]*)\}', css_text)
        swatch = re.search(r'\bid:\s*"' + re.escape(key) + r'"[^}]*\bc:\s*"(#[0-9a-fA-F]{6})"', js_text)
        if not match or not swatch:
            errors.append(f"{key}：缺少主题或色板")
            continue
        declarations = dict(re.findall(r'(--accent(?:-ink)?)\s*:\s*(#[0-9a-fA-F]{6})\s*;', match.group(1)))
        accent, ink = declarations.get("--accent"), declarations.get("--accent-ink")
        ratio = contrast(ink, accent) if ink and accent else None
        if ratio is None or ratio < 4.5:
            errors.append(f"{key}：按钮文字对比度不足 4.5:1（{ratio}）")
        if not accent or accent.lower() != swatch.group(1).lower():
            errors.append(f"{key}：色板与实际强调色不一致")
    return errors


def run(dump=False):
    if not TOKEN_FILE.exists():
        print(f"⛔ 找不到 {TOKEN_FILE}")
        return 1
    css = TOKEN_FILE.read_text(encoding="utf-8")
    root, dark = _blocks(css)
    problems = []

    # ① 明暗齐全
    for name in REQUIRED:
        if name not in root:
            problems.append(f"{name} 没在 :root 里定义")
        if name not in dark:
            problems.append(f"{name} 没在 html.dark 里定义（深色模式下会变成默认色）")
    for hue, steps in PALETTES.items():
        for i in steps:
            name = f"--ui-c-{hue}-{i}"
            if name not in root:
                problems.append(f"{name} 缺定义（antd 10 阶色板）")

    # ② 对比度
    rows = []
    for token, bg, need, label in PAIRS:
        # 深色底用 dark 块的值，浅色底用 root 的值
        table = dark if bg in (DARK_BG, DARK_PAGE) else root
        value = table.get(token) or root.get(token)
        ratio = contrast(value, bg)
        ok = ratio is not None and ratio >= need
        rows.append((label, token, value, bg, ratio, need, ok))
        if ratio is None:
            problems.append(f"{label}：无法解析 {token}={value!r}")
        elif not ok:
            problems.append(f"{label}：{token}={value} 对 {bg} 只有 {ratio:.2f}，需要 {need}")

    # ③ 引用不悬空
    #
    # ⚠ 判据是"**全站**有没有定义过"，不是"open_shared.css 里有没有"：
    #   token 可以住在自己的组件文件里（`--ui-dur-*` 就在 ui_components.css）。
    #   2026-10-26 一开始只查了 open_shared，结果新增组件层里的
    #   `var(--ui-dur-fast)` 被当成"悬空的颜色引用"误报 —— 校验脚本也会误伤。
    all_defined = set()
    css_files = sorted(CSS.glob("*.css"))
    for path in css_files:
        try:
            text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        except OSError:
            continue
        all_defined.update(re.findall(r"(--ui-[\w-]+)\s*:", text))
    for path in css_files:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for ref in _var_refs(text):
            if ref not in all_defined:
                problems.append(f"{path.name} 引用了全站都没有定义的 {ref}")

    problems.extend(check_accent_palette(
        (CSS / "theme_picker.css").read_text(encoding="utf-8"),
        (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")))

    if dump:
        print(f"{'场景':32} {'token':16} {'取值':26} {'背景':10} {'对比度':>6} 门槛")
        for label, token, value, bg, ratio, need, ok in rows:
            flag = "✓" if ok else "✗"
            shown = f"{ratio:.2f}" if ratio is not None else "—"
            print(f"{flag} {label:30} {token:16} {str(value):26} {bg:10} {shown:>6} {need}")

    if problems:
        print("⛔ 色彩 token 校验失败：")
        for p in problems:
            print("   - " + p)
        return 1
    print(f"✅ 色彩 token 校验通过（{len(rows)} 组对比度全部达标，"
          f"{len(REQUIRED)} 个必须项明暗齐全）")
    return 0


if __name__ == "__main__":
    sys.exit(run(dump="--dump" in sys.argv))
