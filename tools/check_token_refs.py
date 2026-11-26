# -*- coding: utf-8 -*-
"""CSS 悬空变量守卫（2026-11-06）

## 守的是什么

`docs/ui_spec.md` §2 把字号 / 圆角 / 间距收进了 `--ui-*` 权威表，
`check_ui_tokens.py` 与 `type_scale_audit.py` 也只认这个命名空间。
但页面里还有一类写法绕过了它们所有：

    font-size: var(--fs-body, 14px);

`--fs-body` 全仓**没有定义过**，14px 是 fallback 兜着的。
页面看起来正常、不报错、不白屏，可没人能统一改它 ——
`app.css` 里 `--radius-default` 的注释管这叫「假统一」。

## 为什么用基线棘轮，而不是「一个都不许有」

源码里现存 32 处这类历史欠账（分布在 sched_gantt / twin_config /
runtime_workbench 等页面）。一次性全清要碰十几个文件，而其中几个
正被别的工具并发修改 —— 那才是真正的风险。
所以沿用项目已有的棘轮模式（同 `check_hotpath.py`）：
**名单只许降不许升**，新增一个就判红，减少一个就打印鼓励。

BASELINE 是**台账，不是认可**。每修掉一个，就从这里删掉一行；
删掉之后它反而变成「不许回归」的守卫 —— 再写回去会立刻判红。
⚠ 不许为了让守卫变绿而往 BASELINE 加名字，那等于把 bug 保护起来。

## 常驻自证

每次运行都会往内存里注入一个台账外的坏例子，确认判定逻辑能抓到它；
抓不到说明守卫自己坏了，直接判红。不做成需要人记得去点一下的手工开关 ——
那种开关过两周就没人跑，等于没有守卫（本项目吃过这个亏）。

用法：
    python tools/check_token_refs.py           # 打印台账与当前状态
    python tools/check_token_refs.py --check  # 新增悬空引用就退出码 1
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CSS_DIR = os.path.join(ROOT, "static")

#: 历史欠账台账（2026-11-06 基线，32 个）。修掉一个就从这里删一行。
#: `--fs-body` 已修（改用 --ui-fs-base），所以**故意不在此表**——
#: 它现在属于"不许回归"的项，谁写回来谁判红。
BASELINE = {
    "--radius", "--radius-sm", "--sg-c", "--sg-track-w", "--sg-avail-h",
    "--sg-step", "--sg-i", "--font-mono", "--font-sans", "--error",
    "--warning", "--hover", "--se-right", "--se-left", "--se-gap",
    "--warn-soft", "--warn-bd", "--ok-bd", "--ok-soft", "--info-soft",
    "--shadow-lg", "--split-max-h", "--danger-bg", "--accent-bg",
    "--accent-bd", "--pm-ind", "--pmg-step", "--asset-drawer-width",
    "--tc-drawer-width", "--w-panel-2", "--w-accent-ink", "--w-radius",
}

#: 已修复、且**不许回归**的项。它们故意不在 BASELINE 里：
#: 谁把 var(--fs-body, ...) 写回源码，find_new() 会当场抓到。
#: 每修掉一个欠账，就从 BASELINE 删一行、往这里加一行。
FIXED = {"--fs-body"}

# 与取基线时用的是同一套正则：剥注释后再取定义与带 fallback 的引用。
DEF_RE = re.compile(r"(?m)^\s*(--[a-z0-9-]+)\s*:")
REF_RE = re.compile(r"var\(\s*(--[a-z0-9-]+)\s*,")


def source_files(directory, extensions, excluded=()):
    out = []
    if not os.path.isdir(directory):
        return out
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = [name for name in dirnames if os.path.join(dirpath, name) not in excluded]
        for fn in filenames:
            if fn.endswith(extensions):
                out.append(os.path.join(dirpath, fn))
    return sorted(out)


def css_files():
    # Only the exact release output directory is excluded, not source/vendor CSS.
    return sorted(source_files(CSS_DIR, (".css",), (os.path.join(CSS_DIR, "antd"),)) +
                  source_files(os.path.join(ROOT, "frontend", "src"), (".css",)))


def scan():
    defs, refs = set(), {}
    for path in css_files():
        with open(path, encoding="utf-8", errors="replace") as f:
            text = re.sub(r"/\*.*?\*/", "", f.read(), flags=re.S)
        defs.update(m.group(1) for m in DEF_RE.finditer(text))
        for m in REF_RE.finditer(text):
            refs.setdefault(m.group(1), set()).add(
                os.path.relpath(path, ROOT).replace(os.sep, "/"))
    # Runtime CSS custom properties must be declared by a literal setProperty call.
    js_roots = (os.path.join(ROOT, "static", "js"), os.path.join(ROOT, "frontend", "src"))
    dynamic_def = re.compile(r"\.setProperty\(\s*['\"](--[a-z0-9-]+)['\"]")
    for root in js_roots:
        for path in source_files(root, (".js", ".jsx", ".ts", ".tsx")):
            if re.search(r"(?:\.test|\.spec)\.[^.]+$", path):
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                js = re.sub(r"/\*.*?\*/|^\s*//[^\n]*", "", f.read(), flags=re.S | re.M)
                defs.update(dynamic_def.findall(js))
    dangling = {k: v for k, v in refs.items() if k not in defs}
    return defs, refs, dangling


def find_new(dangling):
    """台账之外的新增悬空引用 —— 这才是要判红的东西。"""
    return {k: v for k, v in dangling.items() if k not in BASELINE}


def self_test(scan_result):
    """常驻自证：**走完整 scan() 的产物**，不是只喂一个伪造 dict。
    ① 扫描面真的解析出了变量定义（否则「没有新增」只是扫描器坏了）；
    ② 注入一个台账外的坏例子，find_new() 必须抓到、台账内的不许误报。

    2026-11-11 B5：旧版直接把 fake 喂给 find_new()，完全绕过 scan()/css_files()，
    于是「自检绿了」和「扫描器真读到文件」在输出上一模一样。"""
    defs, refs, dangling = scan_result
    if not defs:
        print("   ⛔ 自检：scan() 没解析出任何变量定义（扫描器坏了？）")
        return False
    fake = {"--radius": {"a.css"}, "--guard-probe-dangling": {"probe.css"}}
    caught = find_new(fake)
    return "--guard-probe-dangling" in caught and "--radius" not in caught


def run():
    files = css_files()
    if not files:
        print("⛔ 空扫看门狗：css_files() 返回 0 个 CSS —— 不能把「没扫到」当成「没新增」。")
        return 1

    result = scan()
    if not self_test(result):
        print("⛔ 守卫自检失败：注入的坏例子没被抓到，或扫描器没读到定义。")
        return 1
    defs, refs, dangling = result
    print("=== CSS 悬空变量守卫 ===")
    print("  源码 CSS %d 个 · 变量定义 %d 个 · 带 fallback 引用 %d 个"
          % (len(files), len(defs), len(refs)))
    still_fixed = sorted(FIXED - set(dangling))
    print("  历史欠账 %d 个（台账 %d 个 · 已修复且不回归 %d 个）"
          % (len(dangling), len(BASELINE), len(still_fixed)))
    if still_fixed:
        print("  已修复：" + ", ".join(still_fixed))

    new = find_new(dangling)
    if new:
        print("\n⛔ 出现台账之外的新悬空变量引用：")
        for name in sorted(new):
            print("   %s  <- %s" % (name, ", ".join(sorted(new[name])[:3])))
        print("\n  修法二选一：")
        print("   ① 在 static/css/open_shared.css 定义它（若真该前后台共用，")
        print("      还要登记进 tools/check_ui_tokens.py 的 SHARED）；")
        print("   ② 改用 docs/ui_spec.md §2 权威表里的 --ui-* token。")
        print("   ⚠ 不许把它加进 BASELINE 绕过 —— 那是把 bug 保护起来。")
        return 1

    print("\n✅ 没有新增悬空引用（欠账只许降不许升）")
    return 0


if __name__ == "__main__":
    # 与其它守卫保持同一调用习惯；本脚本无论是否带 --check 都用退出码
    # 表达结论 —— 「静默跳过」在这个项目里是禁忌。
    sys.exit(run())
