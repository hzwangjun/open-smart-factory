# -*- coding: utf-8 -*-
"""前端依赖边界校验（2026-11-12）

## 守的是什么

`docs/adr/ADR-0016-no-ui-framework-runtime.md` 的结论是：**不引入 UI 框架运行时**
（antd / Element / MUI 等），把手写组件层做完。这条决策有两个可机器检查的前提：

1. **没有构建链** —— 发布就是 `migrate` / `seed_demo` / `runserver` 三步，
   陌生人克隆后不需要 `npm ci`。出现 `package.json` 说明这条前提没了。
2. **离线可用** —— 厂区内网可能断，所有三方资源必须 vendor 到 `static/vendor/`。
   模板里出现 `https://` 的 `<script src>` / `<link href>` 说明这条前提也没了。

## 为什么这两条要机器守

它们坏掉时**都不报错**：
- 加了 `package.json` 但没人装依赖，开发机照样跑（依赖在自己机器上），
  一直到别人克隆才发现 `npm ci` 失败 —— 而那时已经进了 git 历史。
- 模板里加一条 CDN `<script>`，开发机有网、看着正常；
  到了厂区内网就是"这个按钮点不动"，控制台只有一条被墙掉的 404。

两者都属于"不报错、只是别人用不了"那一类，正是本仓门禁存在的理由（`docs/ui_spec.md` §6）。

## 它守不到什么

- 守不到"用 vendor 里的 UMD 库手搓组件" —— 那是允许的（AG Grid 就属于这一类，
  见 ADR-0016 §3 方案 C）。
- 守不到"从 node_modules 里拷一个文件进 static/vendor" —— 那是本仓的既有做法，
  只要拷进来的文件能离线加载、并在 `NOTICE` 里登记许可，就不违反决策。

## 真要建构建链怎么办

不是把这个脚本删掉，而是：**新写一篇 ADR 把 0016 标为「被取代」**，再改这里。
先改门禁再改决策，等于让门禁去追认已经发生的事 —— 那它就只是装饰。

用法：
    python tools/check_ui_stack.py           # 打印检查结果
    python tools/check_ui_stack.py --check   # 有违例就退出码 1（CI 用）
"""
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 仓库根出现这些就说明"没有构建链"这条前提破了。
#: 只查根目录：`tools/` 下放脚本是正常的，不构成构建链。
LOCKFILES = ("package.json", "package-lock.json", "yarn.lock",
             "pnpm-lock.yaml", "node_modules")

#: 模板里的远程脚本/样式引用。只匹配 src=/href= 指向 http(s) 的
#: `<script>` / `<link>` —— 正文里出现网址（文档链接、示例）不算违例。
REMOTE_ASSET = re.compile(
    r"<(?:script|link)\b[^>]*\b(?:src|href)\s*=\s*[\"']\s*https?://",
    re.IGNORECASE)


def check_build_chain():
    hits = [name for name in LOCKFILES
            if os.path.exists(os.path.join(BASE, name))]
    return hits


def check_remote_assets():
    hits = []
    root = os.path.join(BASE, "templates")
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            if not fn.endswith((".html", ".htm")):
                continue
            path = os.path.join(dirpath, fn)
            with open(path, encoding="utf-8", errors="replace") as f:
                for lineno, line in enumerate(f, 1):
                    if REMOTE_ASSET.search(line):
                        rel = os.path.relpath(path, BASE).replace("\\", "/")
                        hits.append(f"{rel}:{lineno}")
    return hits


def main(argv):
    strict = "--check" in argv

    build = check_build_chain()
    remote = check_remote_assets()

    print("前端依赖边界（ADR-0016）")
    print(f"  构建链文件：{'发现 ' + '、'.join(build) if build else '无（符合预期）'}")
    print(f"  模板远程资源：{'发现 ' + str(len(remote)) + ' 处' if remote else '无（离线可用）'}")

    if not build and not remote:
        if not strict:
            print("\n✅ 通过")
        return 0

    if build:
        print("\n⛔ 仓库根出现构建链文件：" + "、".join(build))
        print("   这会让「克隆即跑」变成「先 npm ci」。")
        print("   真要引框架，先写新 ADR 取代 ADR-0016，再改 tools/check_ui_stack.py。")
    if remote:
        print("\n⛔ 模板引用了远程资源：")
        for hit in remote:
            print("   " + hit)
        print("   厂区内网断网时这些资源加载不到，表现为「按钮点不动」，且不报错。")
        print("   把文件 vendor 到 static/vendor/ 并登记 NOTICE。")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
