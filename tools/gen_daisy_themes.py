#!/usr/bin/env python3
"""生成 `static/css/daisy_themes.css`（DaisyUI 全量主题变量 + 派生色）。

## 为什么需要这个脚本

`daisy_themes.css` 头部写着"自动生成、勿手改"，但**生成器原本没入库**。
后果不是"改不了"，而是**改名会静默失效**：daisyUI 大版本升级（4→5 已发生过
`--btn-color` 一类改名）后，某套主题少了 `--dz-text-2`，页面不会报错，
只是那条颜色退回 `color-mix()` 或空值 —— 而 canvas 不认 `color-mix`，
ECharts 图形会**静默不画**（本仓库踩过，见文件头注释）。

所以这个脚本有两个模式，都必须能独立用：

    # 1) 结构与契约校验（默认；不需要 npm 包，CI 可直接跑）
    python tools/gen_daisy_themes.py --check

    # 2) 从 daisyui 包重新生成（需要 npm 包里的 theme/*.css）
    python tools/gen_daisy_themes.py --emit --src node_modules/daisyui/theme

    # 3) 只看差异不写盘（升级前先看会变什么）
    python tools/gen_daisy_themes.py --emit --src <dir> --diff

## 上游变量 → 本地变量

daisyUI 主题文件里是 `--color-base-100: oklch(...)`，本文件统一加 `--dz-` 前缀
（避免与 `mes_theme.css` 的 `--color-base-100` 同名互覆盖）。

## 派生色的公式（**在 oklch 空间线性插值**，不是 color-mix）

DaisyUI 每套只给 18 个基础变量，作业台还需要"次级文字/hover 底/强分割线/语义浅底"。
这些**必须在生成时算成具体值**：运行时用 `color-mix()` 的话，`app.js` 的 `cssVar()`
会把 `color-mix(...)` 原样交给 ECharts，canvas 不认，图形静默不画。

    text-2       = mix(base-content → base-100, 0.28)   次级文字
    text-3       = mix(base-content → base-100, 0.50)   三级文字
    line-strong  = mix(base-300 → base-content, 0.22)   强分割线
    accent-glow  = mix(primary → base-100, 0.85)        主色 15% 淡底
    {ok,warn,err,info}-bg = mix(语义色 → base-100, 0.82) 语义浅底
    hover        = base-200 明度下调（浅色主题 -0.75，深色 -0.50）

`mix(a → b, t)` 的含义：L 与 C 各按 t 向 b 线性插值，**H 取 a 的色相**
（色相不插值，否则会绕色轮走一圈出脏色）。

**已知偏差**：`hover` 的原始规则未能完全反推（dark 主题实测 23.26→23.03，
与 -0.75/-0.50 都不完全吻合，差 0.27 个百分点）。因此 `--emit` 会**保留**
现有文件里的 `--dz-hover`，并在报告里列出"保留值"清单，不擅自改这一档。
要改 hover 请单独提出，别让它混在"重新生成"里悄悄变。
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
THEMES_FILE = ROOT / "static" / "css" / "daisy_themes.css"
BRIDGE_FILE = ROOT / "static" / "css" / "daisy_bridge.css"

# 上游 18 个基础变量（daisyUI 每套主题都应有）
UPSTREAM = [
    "base-100", "base-200", "base-300", "base-content",
    "primary", "primary-content",
    "secondary", "secondary-content",
    "accent", "accent-content",
    "neutral", "neutral-content",
    "info", "info-content",
    "success", "success-content",
    "warning", "warning-content",
    "error", "error-content",
]
DERIVED = ["text-2", "text-3", "hover", "line-strong", "accent-glow",
           "ok-bg", "warn-bg", "err-bg", "info-bg"]

# 派生规则：(目标变量, 源变量 a, 源变量 b, t)
MIX_RULES = [
    ("text-2", "base-content", "base-100", 0.28),
    ("text-3", "base-content", "base-100", 0.50),
    ("line-strong", "base-300", "base-content", 0.22),
    ("accent-glow", "primary", "base-100", 0.85),
    ("ok-bg", "success", "base-100", 0.82),
    ("warn-bg", "warning", "base-100", 0.82),
    ("err-bg", "error", "base-100", 0.82),
    ("info-bg", "info", "base-100", 0.82),
]

OKLCH_RE = re.compile(
    r"oklch\(\s*([\d.]+)%\s+([\d.]+)\s+([\d.]+)\s*\)", re.I)
BLOCK_RE = re.compile(r"\[data-theme=[\"']([\w-]+)[\"']\]\s*\{([^}]*)\}", re.S)
VAR_RE = re.compile(r"--color-([a-z0-9-]+)\s*:\s*oklch\(([^)]*)\)")


def parse_oklch(text: str):
    m = OKLCH_RE.search(text)
    if not m:
        return None
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def mix(a, b, t):
    """oklch 线性插值：L、C 向 b 插值，**H 取 a**（色相不插值）。"""
    la, ca, ha = a
    lb, cb, _hb = b
    return (la + (lb - la) * t, ca + (cb - ca) * t, ha)


def fmt(v) -> str:
    l, c, h = v
    return f"oklch({l:.2f}% {c:.4f} {h:.2f})"


def read_themes(path: pathlib.Path):
    """解析现有 daisy_themes.css → {主题名: {变量名: 'oklch(...)'}}。"""
    text = path.read_text(encoding="utf-8")
    out = {}
    for name, body in BLOCK_RE.findall(text):
        vars_ = {}
        for m in re.finditer(r"--dz-([a-z0-9-]+)\s*:\s*([^;]+);", body):
            vars_[m.group(1)] = m.group(2).strip()
        out[name] = vars_
    return out


def parse_source(src_dir: pathlib.Path):
    """解析 daisyui 的 theme/*.css → {主题名: {变量名: 'oklch(...)'}}（不含派生）。"""
    themes = {}
    for css in sorted(src_dir.glob("*.css")):
        text = css.read_text(encoding="utf-8", errors="replace")
        for name, body in BLOCK_RE.findall(text):
            found = {k: f"oklch({v})" for k, v in VAR_RE.findall(body)}
            if found:
                themes[name] = found
        # daisyui 的默认主题常写成 :root，文件名即主题名
        m = re.search(r":root\s*\{([^}]*)\}", text, re.S)
        if m and css.stem not in themes:
            found = {k: f"oklch({v})" for k, v in VAR_RE.findall(m.group(1))}
            if found:
                themes[css.stem] = found
    return themes


def build_block(name: str, upstream: dict, hover=None) -> str:
    """把一套主题的上游变量 + 派生色渲染成一个 CSS 块。"""
    raw = {k: v for k, v in upstream.items() if k in UPSTREAM}
    missing = [k for k in UPSTREAM if k not in raw]
    if missing:
        raise SystemExit(f"[{name}] 缺少上游变量：{', '.join(missing)}")

    as_numbers = {k: parse_oklch(v) for k, v in raw.items()}
    lines = [f'[data-theme="{name}"] {{']
    for k in UPSTREAM:
        if k.endswith("-content"):
            pass
        lines.append(f"  --dz-{k}: {raw[k]};")
    for target, a, b, t in MIX_RULES:
        lines.append(f"  --dz-{target}: {fmt(mix(as_numbers[a], as_numbers[b], t))};")
    if hover:
        lines.append(f"  --dz-hover: {hover};")
    lines.append("}")
    return "\n".join(lines)


def cmd_check(target: pathlib.Path = None) -> int:
    """结构校验：35 套 × 必备变量齐全 + bridge 消费的每个 --dz-* 都必须存在。"""
    target = target or THEMES_FILE
    themes = read_themes(target)
    if not themes:
        print(f"✗ 解析不出任何主题块：{target}")
        return 1

    bridge_text = BRIDGE_FILE.read_text(encoding="utf-8")
    consumed = sorted(set(re.findall(r"var\(--dz-([a-z0-9-]+)", bridge_text)))
    required = UPSTREAM + DERIVED

    problems = []
    for name, vars_ in themes.items():
        for k in required:
            if k not in vars_:
                problems.append(f"{name}: 缺 --dz-{k}")
        bad = [k for k, v in vars_.items() if not v.startswith("oklch(")]
        if bad:
            problems.append(f"{name}: 非 oklch 值 {', '.join(bad)}")
    for k in consumed:
        if not any(k in v for v in themes.values()):
            problems.append(f"bridge 引用了 --dz-{k}，但**没有任何主题**定义它")

    print(f"主题数：{len(themes)}")
    print(f"每套必备变量：{len(required)}（上游 {len(UPSTREAM)} + 派生 {len(DERIVED)}）")
    print(f"bridge 消费：{len(consumed)} 个 → {', '.join(consumed)}")
    if problems:
        print("\n✗ 校验失败：")
        for p in problems:
            print("  -", p)
        return 1
    print("\n✓ 校验通过：全部主题变量齐全，bridge 消费的变量都有定义")
    return 0


def cmd_emit(src: pathlib.Path, diff_only: bool,
             target: pathlib.Path = None, out: pathlib.Path = None) -> int:
    target = target or THEMES_FILE
    out = out or target
    current = read_themes(target) if target.exists() else {}
    source = parse_source(src)
    if not source:
        print(f"✗ 在 {src} 里找不到任何 daisyui 主题块（应含 [data-theme=...]{{--color-*}}）")
        return 2

    missing_src = sorted(set(current) - set(source))
    added_src = sorted(set(source) - set(current))
    if missing_src:
        print(f"⚠ 源里没有这些主题（将保留现有值）：{', '.join(missing_src)}")

    header = (
        "/* ============================================================\n"
        "   DaisyUI 全量主题变量 + 派生色（本文件由工具生成，**勿手改**）\n\n"
        "   生成：python tools/gen_daisy_themes.py --emit --src <daisyui>/theme\n"
        "   校验：python tools/gen_daisy_themes.py --check   ← CI 用这个，不需要 npm 包\n\n"
        "   仅含变量：没有组件样式、没有 Tailwind reset，引入不会打乱 app.css。\n"
        "   变量统一 `--dz-` 前缀，避免与 mes_theme.css 的 --color-base-100 同名互覆盖。\n\n"
        "   ## 派生色\n"
        "   DaisyUI 只给 18 个基础变量；作业台还要「次级文字 / hover 底 / 强分割线 / 语义浅底」。\n"
        "   这些必须在**生成时**算成具体值 —— 运行时用 color-mix() 会被 app.js 的 cssVar()\n"
        "   原样喂给 ECharts，canvas 不认，图形静默不画（本仓库踩过）。\n"
        "   ⇒ 在 oklch 空间按 L/C 线性插值（H 取源色相）。公式见生成器文件头。\n\n"
        "   已知偏差：--dz-hover 的原始规则未完全反推，生成时**保留现值**并在报告中列出。\n"
        "   ============================================================ */\n"
    )

    blocks, kept_hover = [], []
    for name in sorted(source):
        hover = (current.get(name) or {}).get("hover")
        if hover:
            kept_hover.append(name)
        blocks.append(build_block(name, source[name], hover=hover))
    # 源里没有、但现有文件里有的主题：原样保留（不能因为升级把国产自定义主题弄丢）
    for name in missing_src:
        cur = current[name]
        blocks.append(build_block(name, {k: cur[k] for k in UPSTREAM if k in cur},
                                  hover=cur.get("hover")))

    new_text = header + "\n\n".join(blocks) + "\n"
    old_text = target.read_text(encoding="utf-8") if target.exists() else ""

    if new_text == old_text:
        print(f"✓ 生成结果与现有文件**完全一致**（{len(blocks)} 套）")
        return 0

    if diff_only:
        old_lines = set(old_text.splitlines())
        new_lines = new_text.splitlines()
        changed = [l for l in new_lines if l not in old_lines and l.strip()]
        print(f"与现有文件不同：{len(changed)} 行变化（仅显示前 20 行）")
        for l in changed[:20]:
            print("  +", l.strip())
        print(f"\n保留 --dz-hover 现值的主题：{len(kept_hover)} 套")
        return 0

    out.write_text(new_text, encoding="utf-8")
    print(f"✓ 已写入 {out}（{len(blocks)} 套主题）")
    print(f"  保留 --dz-hover 现值：{len(kept_hover)} 套（见文件头「已知偏差」）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成/校验 daisy_themes.css")
    ap.add_argument("--check", action="store_true", help="结构校验（默认）")
    ap.add_argument("--emit", action="store_true", help="从 daisyui 主题目录生成")
    ap.add_argument("--src", type=pathlib.Path, help="daisyui 的 theme 目录")
    ap.add_argument("--diff", action="store_true", help="只显示差异，不写盘")
    ap.add_argument("--file", type=pathlib.Path, help="要校验/比对的目标文件（默认 static/css/daisy_themes.css）")
    ap.add_argument("--out", type=pathlib.Path, help="生成输出路径（默认覆盖目标文件）")
    args = ap.parse_args(argv)

    if args.emit:
        if not args.src or not args.src.is_dir():
            print("✗ --emit 需要 --src <daisyui>/theme（目录不存在）")
            return 2
        return cmd_emit(args.src, args.diff, target=args.file, out=args.out)
    return cmd_check(args.file)


if __name__ == "__main__":
    sys.exit(main())
