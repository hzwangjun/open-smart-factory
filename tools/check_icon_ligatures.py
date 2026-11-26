# -*- coding: utf-8 -*-
"""图标名校验：模板里写死的 material-symbols 名必须在 vendor 字体里（2026-11-21）

## 守的是什么事故

顶栏 AI 按钮写了 `<span class="material-symbols-outlined">spark</span>`，
但本仓 vendor 的 Material-Symbols-Outlined.woff2 **没有收录 `spark` 这个连字**。
字体只把已收录的名字连成字形，未收录的名字被逐字母渲染 —— 顶栏冒出 "RK" 乱码。
页面不报错、测试不红，只有截图能看出来。这与历史上"图标变成 login 英文"
是同一类：图标字体是资源，不是魔法，名字写错不会有编译错误。

## 判据（能变红才算约束）

扫 templates/ 下**写死在 span 标签里**的图标名（`<span class="material-symbols-outlined">name</span>`），
提取字体 GSUB 的连字集合，未收录的图标名报出 文件:行号 并退出 1。
x-text 动态绑定的图标（如菜单 link.icon）扫不到，那是它的边界 —— 写清楚，
免得被当成"全绿=所有图标都对"。

用法：
    python tools/check_icon_ligatures.py            # 打印现状
    python tools/check_icon_ligatures.py --check    # CI 用，有未收录就退出 1
"""
import os
import re
import sys

from fontTools.ttLib import TTFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FONT = os.path.join(ROOT, "static", "vendor", "material-symbols",
                    "Material-Symbols-Outlined.woff2")
TPL_DIR = os.path.join(ROOT, "templates")

# 写死在 span 里的图标名（跨标签内容，单行足够；x-text 的不在内）
_SPAN_ICON = re.compile(
    r'<span\s+class="[^"]*material-symbols-outlined[^"]*"[^>]*>\s*'
    r'([a-z][a-z0-9_]{1,48})\s*</span>', re.I)


def ligatures():
    """从字体的 GSUB type-4 连字表提取名字集合。"""
    font = TTFont(FONT)
    names = set()
    lookup = font["GSUB"].table.LookupList.Lookup[0]
    for sub in lookup.SubTable:
        for _first, ligs in sub.ligatures.items():
            for lig in ligs:
                comps = getattr(lig, "ComponentChars", None)
                if comps:
                    names.add("".join(comps))
                names.add(lig.LigGlyph)
    return names


def scan():
    known = ligatures()
    bad = []
    total = 0
    for base, _dirs, files in os.walk(TPL_DIR):
        for fn in files:
            if not fn.endswith(".html"):
                continue
            path = os.path.join(base, fn)
            with open(path, "r", encoding="utf-8") as fh:
                for lineno, line in enumerate(fh, 1):
                    for name in _SPAN_ICON.findall(line):
                        total += 1
                        if name not in known:
                            bad.append((os.path.relpath(path, ROOT), lineno, name))
    return known, total, bad


def main():
    check = "--check" in sys.argv
    known, total, bad = scan()
    print("Material Symbols 字体收录连字：%d 个" % len(known))
    print("模板写死图标名：%d 个，未收录 %d 个" % (total, len(bad)))
    if bad:
        print("⛔ 以下图标名不在 vendor 字体里，页面会显示成英文字母：")
        for path, lineno, name in bad:
            print("   %s:%d  %s" % (path, lineno, name))
        return 1
    print("全部图标名都能在字体里连成字形 ✅")
    return 0 if check else 0


if __name__ == "__main__":
    sys.exit(main())
