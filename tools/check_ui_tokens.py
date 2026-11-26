# -*- coding: utf-8 -*-
"""UI token 一致性校验（2026-10-25）

## 守的是什么

这套系统有**两个壳**：作业台 `/app`（手写 CSS）与后台 `/admin`（unfold 皮肤）。
它们共用同一套尺寸语言（圆角 / 控件高 / 字号阶），但**物理上必须各写一份**：
后台只加载 `UNFOLD["STYLES"]` 里的文件，不加载前台那份 `open_shared.css`。

于是就有了典型风险：同一组数字被定义两次、**没人比对**。
2026-10-25 第一次对账就发现三处不一致：后台把"卡片圆角"叫 `--antd-radius-lg`、
前台叫 `--ui-radius-card`；字号档数量也不同（前台 7 档有 13px 表格档，后台 3 档）。

## 为什么不合并成一个文件

前台有 4 个独立外壳（base.html / open.html / twin.html / production_screen.html），
后台是第 5 个。想让它们都加载同一份 token 文件，要在 5 个模板里各加一条 link，
**漏一个就静默失效**（页面照样打开，只是尺寸退回默认值）。
所以选择"各写一份 + 机器校验相等"：重复是**受控的**，而不是靠人记得。

## 命名约定

  `--ui-*`   前后台**共用**（值必须相同，本脚本校验）
  `--antd-*` 后台专有（边框色、表头底色、聚焦环、行高）

用法：
    python tools/check_ui_tokens.py          # 打印对账结果
    python tools/check_ui_tokens.py --check  # 不一致就退出码 1（CI 用）
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

FRONT = os.path.join(ROOT, "static", "css", "open_shared.css")
ADMIN = os.path.join(ROOT, "static", "css", "admin_antd.css")

#: 两个壳**必须一致**的 token。加新条目前先想清楚：
#: 它真的是两边共用吗？只为后台服务的量（如行高 1.5714）不该进这张表。
SHARED = [
    "ui-radius-sm", "ui-radius", "ui-radius-card",
    "ui-ctrl-h-sm", "ui-ctrl-h", "ui-ctrl-h-lg",
    "ui-fs-xs", "ui-fs-base", "ui-fs-lg",
]

PAT = re.compile(r"--([a-z0-9-]+):\s*([0-9.]+px)")


def collect(path):
    """抓一份 CSS 里所有 `--x: Npx` 定义（同名多定义取最后一个，与浏览器一致）。"""
    text = open(path, encoding="utf-8").read()
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)   # 剥注释，避免统计到说明里的示例
    out = {}
    for m in PAT.finditer(text):
        out[m.group(1)] = m.group(2)
    return out


def main():
    front = collect(FRONT)
    admin = collect(ADMIN)

    print("=== 共用 token 对账 ===")
    print("%-16s %-10s %-10s %s" % ("token", "作业台", "后台", "结论"))
    problems = []
    for name in SHARED:
        f, a = front.get(name), admin.get(name)
        if f is None and a is None:
            verdict = "两边都没定义"
            problems.append(name)
        elif f is None:
            verdict = "作业台缺"
            problems.append(name)
        elif a is None:
            verdict = "后台缺"
            problems.append(name)
        elif f != a:
            verdict = "值不一致"
            problems.append(name)
        else:
            verdict = "一致"
        print("%-16s %-10s %-10s %s" % (name, f or "—", a or "—", verdict))

    # 反向守卫：--antd-* 不该出现在共用名单里（专有量混进共用名单会导致误报）
    stray = [n for n in SHARED if n.startswith("antd-")]
    if stray:
        problems.append("共用名单里混进了后台专有量：" + ",".join(stray))

    # 只在前台出现的字号档要**显式登记**，避免"以为是漏了"和"故意不要"分不清
    front_only = sorted(set(front) - set(admin) - {"ui-lh", "ui-gap", "ui-line",
                                                   "ui-bg-soft", "ui-text", "ui-text-2",
                                                   "ui-text-3", "ui-primary",
                                                   "ui-primary-strong"})
    print("\n=== 只在前台定义的量（后台不用的，正常）===")
    print("  " + ", ".join(front_only) if front_only else "  无")

    if problems:
        print("\n⛔ 不一致：" + ", ".join(problems))
        print("   修法：改 `static/css/admin_antd.css` 或 `static/css/open_shared.css`，")
        print("   让两边同名的 --ui-* 取同一个值。**不要**改本脚本的 SHARED 名单来绕过。")
        return 1

    print("\n✅ 共用 token 全部一致")
    return 0


if __name__ == "__main__":
    rc = main()
    if "--check" in sys.argv:
        sys.exit(rc)
    sys.exit(0)
