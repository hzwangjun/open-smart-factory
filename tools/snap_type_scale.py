# -*- coding: utf-8 -*-
"""把 app.css 里刻度外的字号吸附到规范刻度上（2026-10-25）

## 为什么单独写而不复用 tools/_migrate_tokens.py

那个脚本会顺手把字面量换成 `var(--ui-fs-*)`。换 var() 本身没错，但它会
**改变 CSS 的文本形态**，而 `static/smoke.test.js` 里有一批断言是按
`font-size: 13px` 这种字面量做匹配的（例如 `.sub-tbl td`）—— 换完要改一批断言，
那是"契约变更"，不该混在"清半档"这一件事里。

所以本脚本**只改数值、保留字面量形态**：`12.5px → 13px`。
一次只做一件事，diff 才能看懂。

## 刻度

文字（app.css 用的是 7 档，与 docs/ui_spec.md §2.1 一致）：
    11 / 12 / 13 / 14 / 16 / 20 / 28
图标（Material Symbols 的字号是图标尺寸，另一套刻度）：
    12 / 14 / 16 / 18 / 20 / 24 / 28 / 32 / 40 / 44

## 判据：是文字还是图标，看**选择器**不看数值

`.material-symbols-outlined { font-size: 15px }` 是图标，
`.stat-v { font-size: 15px }` 是文字。同一个数值，两个含义，吸附方向也不同。
只按数值盲改，一定会把图标改错 —— 这是第一次统计时踩过的坑。

用法：
    python tools/snap_type_scale.py            # 演练，只打印
    python tools/snap_type_scale.py --apply    # 真写盘
"""
import collections
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CSS = os.path.join(ROOT, "static", "css", "app.css")

# 文字：吸附到最近的刻度，向下取整优先（不为半像素把版式撑开）
TEXT_SNAP = {
    "9": "11", "9.5": "11", "10": "11", "10.5": "11",      # 下限 11：再小现场远看看不清
    "11": "11",
    "11.5": "12", "12": "12",
    "12.5": "13", "13": "13", "13.5": "13",                # 半档统一归到 13（表格密度基准）
    "14": "14", "15": "14",
    "16": "16", "17": "16",
    "20": "20", "22": "20",
    "28": "28",
}

# 图标：只吸附刻度外的，刻度内原样保留
ICON_SNAP = {"15": "16", "17": "18", "19": "20", "22": "20", "26": "24", "30": "32"}

# 圆角：4 档（4 / 6 / 8 / 999）+ 0。按**语义**归，不按"最接近"归：
#   3px → 4px（行内 chip、小徽标）
#   5px → 6px（控件级：菜单项、分段按钮、调色块）
#   9/10/11px → 8px（卡片级）
#   20px → 999px（toast 是真胶囊，不归 8px）
RADIUS_SNAP = {
    "2px": "4px", "3px": "4px", "4px": "4px",
    "5px": "6px", "6px": "6px",
    "9px": "8px", "10px": "8px", "11px": "8px", "8px": "8px",
    "20px": "999px",
    "999px": "999px",   # 已经是胶囊
    "0": "0", "0px": "0px",
}

ICON_RE = re.compile(r"(material-symbols|\.ms\b|ico|icon)")


def split_comments(text):
    """切成 [(是否注释, 片段)]，保证替换绝不落进注释里。"""
    out, pos = [], 0
    for m in re.finditer(r"/\*.*?\*/", text, flags=re.S):
        if m.start() > pos:
            out.append((False, text[pos:m.start()]))
        out.append((True, m.group(0)))
        pos = m.end()
    if pos < len(text):
        out.append((False, text[pos:]))
    return out


def main():
    apply_changes = "--apply" in sys.argv
    raw = open(CSS, encoding="utf-8").read()
    parts = split_comments(raw)

    # ① 先记录每个选择器的起点偏移（用**原始**文本，替换后不能用新长度累加）
    sel_of = {}
    off = 0
    for is_c, seg in parts:
        if not is_c:
            for m in re.finditer(r"([^{}]+)\{", seg):
                sel_of[off + m.start(1)] = " ".join(m.group(1).split())
        off += len(seg)

    changes = []
    new_parts = []
    off = 0
    for is_c, seg in parts:
        if is_c:
            new_parts.append(seg)
            off += len(seg)
            continue
        orig_len = len(seg)

        def repl(m):
            val = m.group(1)
            before = [k for k in sel_of if k < off + m.start()]
            sel = sel_of[max(before)] if before else ""
            if ICON_RE.search(sel):
                if val in ICON_SNAP:
                    changes.append(("图标", val, ICON_SNAP[val], sel))
                    return "font-size: %spx" % ICON_SNAP[val]
                return m.group(0)
            if val in TEXT_SNAP:
                if TEXT_SNAP[val] != val:
                    changes.append(("文字", val, TEXT_SNAP[val], sel))
                return "font-size: %spx" % TEXT_SNAP[val]
            changes.append(("!!未覆盖", val, val, sel))
            return m.group(0)

        seg = re.sub(r"font-size:\s*([\d.]+)px", repl, seg)

        def rrepl(m):
            val = m.group(1).strip()
            if val.startswith("var(") or val.startswith("50%"):
                return m.group(0)
            if val in RADIUS_SNAP:
                if RADIUS_SNAP[val] != val:
                    changes.append(("圆角", val, RADIUS_SNAP[val], ""))
                return "border-radius: " + RADIUS_SNAP[val]
            if " " in val:      # 多值（如 0 3px 3px 0）逐段映射
                parts = [RADIUS_SNAP.get(p, p) for p in val.split()]
                new = " ".join(parts)
                if new != val:
                    changes.append(("圆角(多值)", val, new, ""))
                return "border-radius: " + new
            changes.append(("!!未覆盖", val, val, ""))
            return m.group(0)

        seg = re.sub(r"border-radius:\s*([^;]+)", rrepl, seg)
        new_parts.append(seg)
        off += orig_len

    out = "".join(new_parts)
    untouched = [c for c in changes if c[0] == "!!未覆盖"]

    by = collections.defaultdict(int)
    for kind, old, new, _ in changes:
        if old != new:
            by[(kind, old, new)] += 1
    print("=== 将要吸附 ===")
    for (kind, old, new), n in sorted(by.items(), key=lambda x: -x[1]):
        print("  %-4s %-7s → %-7s %2d 处" % (kind, old, new, n))
    print("合计 %d 处" % sum(by.values()))
    if untouched:
        print("\n⚠ 刻度外的未覆盖值（需要人工决定归哪档）：")
        for kind, old, new, sel in untouched:
            print("   %s %s  %s" % (kind, old, sel))

    if apply_changes and out != raw:
        open(CSS, "w", encoding="utf-8", newline="").write(out)
        print("\n已写盘。")
    elif not apply_changes:
        print("\n演练模式，未写盘（加 --apply 生效）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
