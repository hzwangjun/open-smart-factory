"""反"AI 味"界面的可机读守卫（三条）。

规则与理由见 `docs/anti_slop.md`。这里只做一件事：把能机读的部分变成判据。

## 为什么单独一个脚本，而不是塞进 check_class_prefix / check_motion
那两条守的是**实现纪律**（前缀预算、动效 token）；这三条守的是**设计味**
（跨色相渐变、emoji 当图标、过粗字重）。混在一起，红的时候没人知道
该去看 docs/ui_spec.md 还是 docs/anti_slop.md。

## 为什么不检查"非合成层 transition"
`tools/check_hotpath.py` 的 `LAYOUT_PROP` 已经覆盖 width/height/top/left/right/bottom，
再写一份就是两处权威 —— 那条规则记在 docs/anti_slop.md 的 R4 里，指向那个脚本。

## 存量口径
与 MOTION_BASELINE 同一套：**只许降不许升**。降了不自动改台账 —— 要人手改，
因为"自动跟降"会让台账慢慢失去意义（它会追上现状，然后就没有棘轮了）。

用法：
    python tools/check_anti_slop.py --check   # CI 用（退出码 0/1）
    python tools/check_anti_slop.py --dump    # 打印当前各项计数
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# ---------------- 存量台账（只许降不许升） ----------------
# emoji 只登记 base.html 的 5 处：全是 BOM「环」警示标记，待换 warning 图标。
# 字重按文件分：后台逐轮收敛到 600；大屏文件不在此表（见 docs/anti_slop.md R3 的豁免）。
BASELINE = {
    # 三项都已清零（2026-12-04 一次收敛）：
    #   emoji   6 → 0（base.html 的 BOM「环」标记，badge 本身已是红色描边）
    #   字重    34 → 0（700/800/900 统一到 600，层级改由字号与颜色承担）
    #   渐变    本来就是 0
    # 空台账 = 零容忍。再加一笔就是新增，会红。
    "emoji": {},
    "bold": {},
    "gradient": {},
}

# 大屏专用样式：按观看距离放行 700+（详见 docs/anti_slop.md R3）
BIG_SCREEN = {"wms_screen.css", "production_screen.css", "asrs_3d.css", "twin_scene.css"}

EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2728\u2b50\u2705\u274c\u26a0\u2757]")
BOLD = re.compile(r"font-weight\s*:\s*(?:700|800|900)\b")
GRAD = re.compile(r"linear-gradient\(([^;]*?)\)", re.S)
HEX = re.compile(r"#([0-9a-fA-F]{6})\b")
# title / aria-label 里的 emoji 豁免：浏览器原生 tooltip，不参与视觉构图
ATTR_TEXT = re.compile(r'(?:^|\s):?(?:title|aria-label)="[^"]*"', re.I)


def rel(p: Path) -> str:
    return str(p.relative_to(ROOT)).replace("\\", "/")


def strip_css_comments(src: str) -> str:
    return re.sub(r"/\*[\s\S]*?\*/", "", src)


def strip_template(src: str) -> str:
    """剥掉所有"代码注释"形态，只留会渲染出来的文字。

    少剥一种就会误报 —— 这个项目在 smoke 里被"注释骗过 indexOf"坑过两次，
    所以这里把 HTML / Django / Alpine 三种注释都列出来，宁可多写四行正则。
    """
    s = src.replace("&lt;!--", "<!--").replace("--&gt;", "-->")
    s = re.sub(r"<!--[\s\S]*?-->", "", s)                        # HTML
    s = re.sub(r"\{%\s*comment\s*%\}[\s\S]*?\{%\s*endcomment\s*%\}", "", s)  # Django 块
    s = re.sub(r"\{#[\s\S]*?#\}", "", s)                          # Django 行
    s = re.sub(r"\{\{/\*[\s\S]*?\*/\}\}", "", s)                   # Alpine
    # <style> 块与 <script> 里的 CSS/JS 注释：模板里大量 `/* ⚠ ... */` 的说明文字，
    # 不剥会把 14 条注释误算成"界面 emoji"（第一版就是这样，19 → 实际 5）
    s = re.sub(r"/\*[\s\S]*?\*/", "", s)
    s = ATTR_TEXT.sub("", s)                                      # title / aria-label
    return s


def count_gradient(css: str) -> int:
    """两跳之间任一 RGB 通道差 > 40 即算跨色相。

    只认 hex 对：`var()` / `rgb()` 的渐变无法在静态文本里判色相，
    宁可漏报也不误报 —— 一条会误伤的守卫，第一次红就会被人注释掉。
    """
    n = 0
    for m in GRAD.finditer(strip_css_comments(css)):
        hexes = HEX.findall(m.group(1))
        for a, b in zip(hexes, hexes[1:]):
            ca = tuple(int(a[i:i + 2], 16) for i in (0, 2, 4))
            cb = tuple(int(b[i:i + 2], 16) for i in (0, 2, 4))
            if max(abs(x - y) for x, y in zip(ca, cb)) > 40:
                n += 1
                break
    return n


def count_emoji(html: str) -> int:
    return len(EMOJI.findall(strip_template(html)))


def count_bold(css: str) -> int:
    return len(BOLD.findall(strip_css_comments(css)))


def collect():
    actual = {"emoji": {}, "bold": {}, "gradient": {}}

    css_files = sorted((ROOT / "static" / "css").glob("*.css"))
    for p in css_files:
        text = p.read_text(encoding="utf-8", errors="ignore")
        n = count_gradient(text)
        if n:
            actual["gradient"][rel(p)] = n
        if p.name not in BIG_SCREEN:                 # 大屏放行 700+
            n = count_bold(text)
            if n:
                actual["bold"][rel(p)] = n

    for p in sorted((ROOT / "templates").rglob("*.html")):
        n = count_emoji(p.read_text(encoding="utf-8", errors="ignore"))
        if n:
            actual["emoji"][rel(p)] = n

    return actual, len(css_files), len(list((ROOT / "templates").rglob("*.html")))


def run(check: bool) -> int:
    actual, n_css, n_html = collect()

    # 空扫看门狗：路径写错时"0 违规"和"全绿"长得一样
    if n_css < 25 or n_html < 30:
        print(f"⛔ 空扫看门狗：只扫到 {n_css} 个 CSS / {n_html} 个模板（应 ≥25 / ≥30）")
        return 1

    if not check:
        print(f"扫描 {n_css} 个 CSS · {n_html} 个模板")
        for kind, label in (("gradient", "跨色相渐变"), ("emoji", "界面 emoji"), ("bold", "后台 700+ 字重")):
            total = sum(actual[kind].values())
            print(f"  {label}：{total} 处" + (f"  {actual[kind]}" if actual[kind] else ""))
        return 0

    problems = []
    for kind, label in (("gradient", "跨色相渐变"), ("emoji", "界面 emoji"), ("bold", "后台 700+ 字重")):
        base = BASELINE.get(kind, {})
        grew = {k: (v, base.get(k, 0)) for k, v in actual[kind].items() if v > base.get(k, 0)}
        if grew:
            detail = "、".join(f"{k} {v}>{b}" for k, (v, b) in sorted(grew.items()))
            problems.append(f"新增{label}：{detail}")
        # 台账里登记了、但实际已经不存在或降了 —— 提示同步下调（不判红，只提醒）
        for k, v in base.items():
            now = actual[kind].get(k, 0)
            if now < v:
                problems.append(
                    f"台账落后：{label} {k} 记的是 {v}，实际 {now} —— "
                    f"请同步下调 tools/check_anti_slop.py 的 BASELINE")

    if problems:
        print("⛔ 反 AI 味守卫未通过（规则见 docs/anti_slop.md）：")
        for p in problems:
            print("   - " + p)
        return 1

    print(f"✅ 反 AI 味守卫通过：{n_css} 个 CSS · {n_html} 个模板，"
          f"存量台账 {sum(sum(v.values()) for v in BASELINE.values())} 处（只许降不许升）")
    return 0


if __name__ == "__main__":
    sys.exit(run(check="--dump" not in sys.argv))
