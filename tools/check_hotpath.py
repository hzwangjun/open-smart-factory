# -*- coding: utf-8 -*-
r"""热路径与渲染规则守卫（2026-10-29，"第六关"）。

## 为什么需要这条守卫

`tools/check_motion.py` 只管 `ui_components.css` 的**时长/曲线/reduced-motion**，
看不到两件真正会卡的事：

  ① CSS `transition`/`animation` 动了**布局属性**（width/height/top/left/margin/padding/
     font-size/line-height/flex-basis/grid-template*）—— 每一帧都要重算布局，
     大屏 7×24 下掉帧不报错，只表现为"这屏有点卡"；
  ② `setInterval` 延迟小于 1 秒 —— 后台标签页里 rAF 会被浏览器自动暂停，
     但 `setInterval` 不会。大屏机常开好几个页面，小于 1 秒的轮询会在看不见的页面里一直打接口。

这两类缺陷的共同点：**不报错、不白屏、只是慢**。代码评审抓不住，只能靠机器棘轮。

## 查什么

  检查 A（CSS 布局属性过渡/关键帧，棘轮）
    · 扫 `static/css/*.css` 与 `static/mes_theme.css`；
    · 一条 `transition` / `transition-property` 里出现几个布局属性就记几次；
    · `@keyframes` 关键帧体里写了几次布局属性就记几次（`animation` 简写本身
      不写属性名，属性名只可能出现在关键帧里，所以扫关键帧就够了）；
    · 每个文件的次数与 `REGISTERED` 基线比：**只许降不许升**；未登记文件出现 1 次即红。
      基线是 2026-10-29 本工作区实测值（app.css 4 条声明 / 5 个布局属性，wms_screen.css
      1 条声明 / 1 个属性），不是估的。

  检查 B（`setInterval` 延迟 < 1000ms）
    · 扫 `static/js/*.js`；
    · 只认**字面量**延迟；变量延迟（如 `ms || POLL_MS`）静态判不出来，会列进
      "无法静态判定"里，**不假装覆盖**；
    · 允许行内 `hotpath-allow: 理由` 豁免（理由必须有字），脚本会打印全部豁免。

  检查 C（rAF 回调内读布局，可选已实现）
    · 找 `requestAnimationFrame(...)` 的**实参源码**，取前 300 字符；
    · 出现 `getBoundingClientRect` / `getComputedStyle` / `innerHTML` 判红；
    · 当前工作区 0 命中（不误报），所以实现。盲区见文件末尾。

## 它守不到什么（盲区，别当成已覆盖）

  · 具名回调的函数体：`requestAnimationFrame(autoScrollTick)` 只看到标识符，
    看不到 `autoScrollTick` 里每帧读 `scrollHeight`/`clientHeight`；
  · `setTimeout` 自递归形成的循环（`open.js` 的 20 次 ×1s 是**有界**的，但新的
    无界自递归机器拦不住）；
  · 变量延迟的 `setInterval`（1~5 秒的轮询机器只列表、不判红，5 秒门槛靠评审）；
  · JS 里逐帧写 `el.style.width = ...`、内联 transition、模板里的 `<style>`；
  · `transition: all`（没有字面量布局属性，A 查不到）；
  · 真实帧率、强制同步布局次数、GPU/draw call —— 这些只有真浏览器探针能量，
    见 `tools/probes/`（不归本守卫管）。

用法：
    python tools/check_hotpath.py
退出码：0 = 全绿；1 = 有失败。

不新增依赖，只用 Python 标准库。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS_DIR = ROOT / "static" / "css"
THEME_CSS = ROOT / "static" / "mes_theme.css"
JS_DIR = ROOT / "static" / "js"

#: 布局属性（要重算布局的那些）。判据取自 docs/hot_paths.md 规则 R5/R6。
LAYOUT_PROP = re.compile(
    r"^(?:width|height|top|right|bottom|left"
    r"|margin(?:-(?:top|right|bottom|left))?"
    r"|padding(?:-(?:top|right|bottom|left))?"
    r"|font-size|line-height|flex-basis"
    r"|grid-template(?:-columns|-rows|-areas)?)$"
)

#: 棘轮基线：文件 → (布局属性命中次数, 为什么允许留着)。
#: 只许降不许升；文件从表里消失说明基线过期，请顺手删掉这一行。
#: 数字口径 = "布局属性出现次数"，不是"声明条数"：
#:   app.css:2568 一条声明里同时动了 width 与 flex-basis，记 2。
REGISTERED = {
    "static/css/app.css": (
        5,
        "历史遗留（2026-10-29 实测 4 条声明 / 5 个布局属性）："
        ".selbar left(app.css:529) 跟随侧栏收起；.prog i width(app.css:761)；"
        "移动端 .sidebar left(app.css:1174)；.sidebar.is-rail width+flex-basis(app.css:2568)。"
        "全是既有交互，本轮不改行为；只许随重构减少，新增一律红。",
    ),
    "static/css/wms_screen.css": (
        1,
        "历史遗留（2026-10-29 实测 1 条 / 1 个布局属性）："
        "占用率条 .bar > i 的 width 过渡(wms_screen.css:357，600ms)。"
        "大屏 30s/推送更新一次、不是逐帧 JS 驱动，但每帧仍在改 width；只许减。",
    ),
}

#: 检查 C 的判据（与 rAF 回调 300 字符窗口比对）
RAF_BAD = re.compile(r"getBoundingClientRect|getComputedStyle|innerHTML")
RAF_WINDOW = 300

#: 行内豁免关键字：`hotpath-allow: 理由`
ALLOW_RE = re.compile(r"hotpath-allow\s*:\s*(.*?)\s*(?:\*/)?$")

TRANSITION_RE = re.compile(
    r"(?:^|[;{}])\s*(?:-(?:webkit|moz|o)-)?transition(?:-property)?\s*:\s*([^;{}]+)",
    re.I,
)
KEYFRAMES_RE = re.compile(r"@keyframes\s+[\w-]+\s*\{", re.I)
KEYFRAME_PROP_RE = re.compile(
    r"(?:^|[;{}])\s*(?:-(?:webkit|moz|o)-)?"
    r"(?P<prop>width|height|top|right|bottom|left"
    r"|margin(?:-(?:top|right|bottom|left))?"
    r"|padding(?:-(?:top|right|bottom|left))?"
    r"|font-size|line-height|flex-basis"
    r"|grid-template(?:-columns|-rows|-areas)?)\s*:",
    re.I,
)


# --------------------------------------------------------------------------
# 通用工具
# --------------------------------------------------------------------------

def _rel(path):
    return path.relative_to(ROOT).as_posix()


def _strip_css_comments(text):
    """去掉 /* ... */ 注释，但保留换行，行号才不会错位。"""
    def blank(match):
        return re.sub(r"[^\n]", " ", match.group(0))
    return re.sub(r"/\*.*?\*/", blank, text, flags=re.S)


def _brace_body(text, open_index):
    """从 '{' 开始按大括号配对，返回 (body, body_end_index)。"""
    depth = 0
    i = open_index
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_index + 1:i], i
        i += 1
    return text[open_index + 1:], len(text)


def _split_top_level(value, sep=","):
    """按顶层分隔符切分（不切括号/方括号/花括号里的逗号）。"""
    parts, cur, depth = [], "", 0
    for ch in value:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


#: 出现在这些字符后面的 '/' 视为正则字面量的开头，而不是除号。
#: （纯启发式：JS 没有无歧义的词法，但这份代码库够用；判错只会少遮几个字符，
#: 不会把正常代码遮掉，见文件头盲区。）
_REGEX_PREV = set("([{,;:=!&|?+-*%<>~^")
_REGEX_KEYWORDS = (
    "return", "typeof", "instanceof", "in", "of", "new", "delete", "void",
    "case", "throw", "else", "do", "yield", "await",
)


def _mask_js(text):
    """把 JS 的注释 / 字符串 / 正则 / 模板串的**文本部分**替换成空格（保留换行与下标）。

    为什么要这么做：`setInterval` 可能出现在注释或字符串里（例如"为什么不用
    setInterval 常驻"这种注释），不屏蔽就会误报。

    ⚠ 为什么必须处理**正则字面量**：`/[&<>"']/g` 这类正则里有引号，不识别正则就会
    从这里进入"字符串"状态、把文件后半段整段遮掉 —— 第一版就因此漏掉了
    open.js:553 / twin.js:2713 的 setInterval。**误遮比漏遮更危险**（守卫静默失效）。

    ⚠ 为什么必须处理**嵌套模板串**（`` `...${cond ? `inner` : ''}...` ``）：
    不追踪 `${...}`，第一个内层反引号就会被当成外层模板的结束，之后整段错位。
    scene_editor.js:380 就是这种写法 —— 第一版因此把 413 行的 setInterval 遮掉了。
    插值 `${...}` 里的**代码不遮**（那是真代码，里面的 setInterval 应该被抓到）。

    已知盲区：用正则启发式判断"除号还是正则开头"，判错时可能少遮一段或错遮一段；
    宁可少遮（会产生可见误报、能立刻修），也不要静默漏遮。
    """
    out = list(text)
    n = len(text)
    i = 0
    regex_ok = True          # 当前位置是否可能开始一个正则字面量
    stack = []               # 模板串状态栈：{'kind': 'text'} / {'kind': 'expr', 'depth': n}

    def blank(index):
        if text[index] not in "\r\n":
            out[index] = " "

    while i < n:
        ch = text[i]

        # ================= 模板串的文本部分 =================
        if stack and stack[-1]["kind"] == "text":
            if ch == "\\":                      # 转义：连下一个字符一起遮
                blank(i)
                if i + 1 < n:
                    blank(i + 1)
                i += 2
            elif ch == "`":
                blank(i)
                stack.pop()
                regex_ok = False
                i += 1
            elif ch == "$" and i + 1 < n and text[i + 1] == "{":
                blank(i)                          # ${ 本身是模板文本的一部分
                blank(i + 1)
                stack.append({"kind": "expr", "depth": 0})
                regex_ok = True
                i += 2
            else:
                blank(i)
                i += 1
            continue

        # ================= 模板串插值里的代码：配对花括号 =================
        if stack and stack[-1]["kind"] == "expr":
            if ch == "{":
                stack[-1]["depth"] += 1
                regex_ok = True
                i += 1
                continue
            if ch == "}":
                if stack[-1]["depth"] == 0:
                    stack.pop()                   # 插值结束，回到模板文本
                    i += 1
                    continue
                stack[-1]["depth"] -= 1
                regex_ok = True
                i += 1
                continue

        # ================= 注释 =================
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] not in "\r\n":
                blank(i)
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            blank(i)
            blank(i + 1)
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                blank(i)
                i += 1
            if i < n:
                blank(i)
                if i + 1 < n:
                    blank(i + 1)
                i += 2
            continue

        # ================= 字符串 / 模板串开头 =================
        if ch in "\"'`":
            if ch == "`":
                stack.append({"kind": "text"})
                blank(i)
                i += 1
                regex_ok = False
                continue
            quote = ch
            blank(i)
            i += 1
            while i < n:
                if text[i] == "\\":
                    blank(i)
                    if i + 1 < n:
                        blank(i + 1)
                    i += 2
                    continue
                if text[i] == quote:
                    blank(i)
                    i += 1
                    break
                blank(i)
                i += 1
            regex_ok = False
            continue

        # ================= 正则字面量 / 除号 =================
        if ch == "/":
            if regex_ok:
                blank(i)
                i += 1
                in_class = False
                while i < n:
                    c = text[i]
                    if c == "\\":
                        blank(i)
                        if i + 1 < n:
                            blank(i + 1)
                        i += 2
                        continue
                    if c == "[":
                        in_class = True
                    elif c == "]":
                        in_class = False
                    elif c == "/" and not in_class:
                        blank(i)
                        i += 1
                        break
                    elif c == "\n":
                        break          # 没闭合：按除号处理，别吞掉后面的代码
                    blank(i)
                    i += 1
                while i < n and text[i].isalpha():
                    blank(i)           # 正则 flags
                    i += 1
                regex_ok = False
                continue
            regex_ok = True
            i += 1
            continue

        # ================= 普通字符：维护"下一个 '/' 是不是正则" =================
        if not ch.isspace():
            if ch.isalnum() or ch in "_$":
                j = i
                while j > 0 and (text[j - 1].isalnum() or text[j - 1] in "_$"):
                    j -= 1
                regex_ok = text[j:i + 1] in _REGEX_KEYWORDS
            else:
                regex_ok = ch in _REGEX_PREV
        i += 1
    return "".join(out)


def _call_args(masked, open_index):
    """从 '(' 开始配对，返回 (实参文本, 右括号下标)；配不上时返回 (None, -1)。"""
    depth = 0
    i = open_index
    while i < len(masked):
        if masked[i] == "(":
            depth += 1
        elif masked[i] == ")":
            depth -= 1
            if depth == 0:
                return masked[open_index + 1:i], i
        i += 1
    return None, -1


def _line_of(text, index):
    return text.count("\n", 0, index) + 1


def _allow_reason(line):
    """返回该行 `hotpath-allow: 理由` 里的理由；没有/理由为空返回 None。"""
    m = ALLOW_RE.search(line)
    if not m:
        return None
    reason = m.group(1).strip()
    return reason or None


# --------------------------------------------------------------------------
# 检查 A：CSS 布局属性过渡 / 关键帧
# --------------------------------------------------------------------------

def scan_css_layout_animation():
    """返回 {相对路径: 命中次数}，只包含 > 0 的文件。"""
    found = {}
    files = sorted(CSS_DIR.glob("*.css"))
    if THEME_CSS.exists():
        files.append(THEME_CSS)
    for path in files:
        raw = path.read_text(encoding="utf-8")
        css = _strip_css_comments(raw)
        hits = 0

        # transition / transition-property：按逗号分段，每段首 token 是属性名
        for m in TRANSITION_RE.finditer(css):
            for part in _split_top_level(m.group(1)):
                token = part.strip().split()[0].lower() if part.strip() else ""
                if LAYOUT_PROP.match(token):
                    hits += 1

        # keyframes：关键帧体里的布局属性声明
        pos = 0
        while True:
            m = KEYFRAMES_RE.search(css, pos)
            if not m:
                break
            body, end = _brace_body(css, m.end() - 1)
            hits += len(KEYFRAME_PROP_RE.findall(body))
            pos = end + 1

        if hits:
            found[_rel(path)] = hits
    return found


def check_a(found):
    problems, notes = [], []
    print("== 检查 A：CSS 布局属性过渡 / 关键帧（棘轮：只许降不许升）==")
    print("   判据：transition(-property) 值里每个布局属性记 1；@keyframes 体内每个"
          "布局属性声明记 1。")
    print("   登记基线（2026-10-29 实测快照）：")
    for rel, (base, why) in sorted(REGISTERED.items()):
        actual = found.get(rel, 0)
        if actual > base:
            problems.append(
                "{}：布局属性过渡 {} 次 > 基线 {}（新增 {} 次）—— {}"
                .format(rel, actual, base, actual - base, why))
            print("   [X] {}  实测 {} / 基线 {}  ← 涨了".format(rel, actual, base))
        elif actual == base:
            print("   [OK] {}  实测 {} / 基线 {}".format(rel, actual, base))
        else:
            print("   [OK] {}  实测 {} / 基线 {}  ← 已下降，请同步下调基线".format(
                rel, actual, base))
            notes.append("{} 的实测值降到 {}（基线 {}）：下次改这里时把基线调成 {}。"
                         .format(rel, actual, base, actual))
    print("   其它未登记文件（出现即红）：")
    unregistered = sorted(set(found) - set(REGISTERED))
    if unregistered:
        for rel in unregistered:
            problems.append(
                "{}：出现 {} 次布局属性过渡/关键帧，但未在 REGISTERED 登记 —— "
                "新代码一律不许；确有历史遗留要先登记并写理由。".format(rel, found[rel]))
            print("   [X] {}  实测 {}".format(rel, found[rel]))
    else:
        other = sorted(p for p in _css_files() if p not in REGISTERED)
        print("   [OK] 其余 {} 个文件 0 次".format(len(other)))
    for n in notes:
        print("   [!] " + n)
    print()
    return problems


def _css_files():
    rels = [_rel(p) for p in sorted(CSS_DIR.glob("*.css"))]
    if THEME_CSS.exists():
        rels.append(_rel(THEME_CSS))
    return rels


# --------------------------------------------------------------------------
# 检查 B：setInterval 延迟 < 1000ms
# --------------------------------------------------------------------------

LITERAL_RE = re.compile(r"^\(?\s*([0-9][0-9_]*(?:\.[0-9]+)?)\s*\)?$")


def scan_intervals():
    """返回 (calls, unknown)。

    calls: 字面量延迟的调用 [{file, line, delay, value, allow}]；
    unknown: 变量延迟的调用（静态判不出来，只列表，见文件头盲区）。
    """
    calls, unknown = [], []
    for path in sorted(JS_DIR.glob("*.js")):
        rel = _rel(path)
        raw = path.read_text(encoding="utf-8")
        masked = _mask_js(raw)
        raw_lines = raw.splitlines()
        for m in re.finditer(r"setInterval\s*\(", masked):
            args, close = _call_args(masked, m.end() - 1)
            if args is None:
                continue
            line_no = _line_of(masked, m.start())
            line = raw_lines[line_no - 1] if 0 <= line_no - 1 < len(raw_lines) else ""
            parts = _split_top_level(args)
            delay = parts[-1].strip() if len(parts) > 1 else ""
            entry = {
                "file": rel,
                "line": line_no,
                "delay": delay or "（缺省=0）",
                "value": None,
                "allow": _allow_reason(line),
            }
            lit = LITERAL_RE.match(delay) if delay else None
            if lit:
                entry["value"] = float(lit.group(1).replace("_", ""))
                calls.append(entry)
            else:
                unknown.append(entry)
    return calls, unknown


def check_b():
    problems, used_allow = [], []
    calls, unknown = scan_intervals()
    print("== 检查 B：setInterval 字面量延迟 < 1000ms ==")
    print("   判据：字面量延迟 < 1000ms 判红；行内 `hotpath-allow: 理由` 豁免，"
          "理由必须有字。")
    for c in sorted(calls, key=lambda x: (x["file"], x["line"])):
        if c["value"] < 1000:
            if c["allow"]:
                used_allow.append(c)
                print("   [ALLOW] {}:{}  延迟 {}ms  理由：{}".format(
                    c["file"], c["line"], int(c["value"]), c["allow"]))
            else:
                problems.append(
                    "{}:{} setInterval 延迟 {}ms < 1000ms 且没有 hotpath-allow 豁免"
                    .format(c["file"], c["line"], int(c["value"])))
                print("   [X] {}:{}  延迟 {}ms".format(
                    c["file"], c["line"], int(c["value"])))
        else:
            print("   [OK] {}:{}  延迟 {}ms".format(
                c["file"], c["line"], int(c["value"])))

    # 变量延迟：只列表，不判红（静态判不出来，见文件头盲区）
    if unknown:
        print("   无法静态判定（变量延迟，不假装覆盖）：")
        for c in sorted(unknown, key=lambda x: (x["file"], x["line"])):
            print("   [?] {}:{}  延迟 {}".format(c["file"], c["line"], c["delay"]))
    if used_allow:
        print("   豁免清单（共 {} 条）：".format(len(used_allow)))
        for c in used_allow:
            print("     - {}:{}  {}ms  理由：{}".format(
                c["file"], c["line"], int(c["value"]), c["allow"]))
    else:
        print("   豁免清单：无")
    print()
    return problems


# --------------------------------------------------------------------------
# 检查 C：rAF 回调 300 字符窗口内读布局
# --------------------------------------------------------------------------

def scan_raf():
    hits, total = [], 0
    for path in sorted(JS_DIR.glob("*.js")):
        rel = _rel(path)
        raw = path.read_text(encoding="utf-8")
        masked = _mask_js(raw)
        for m in re.finditer(r"requestAnimationFrame\s*\(", masked):
            args, close = _call_args(masked, m.end() - 1)
            if args is None:
                continue
            total += 1
            window = args[:RAF_WINDOW]
            hit = RAF_BAD.search(window)
            if hit:
                line_no = _line_of(masked, m.start())
                hits.append({
                    "file": rel,
                    "line": line_no,
                    "token": hit.group(0),
                    "snippet": " ".join(window.split())[:120],
                })
    return total, hits


def check_c():
    total, hits = scan_raf()
    print("== 检查 C：requestAnimationFrame 回调内读布局（300 字符窗口）==")
    print("   判据：实参源码前 {} 字符里出现 getBoundingClientRect / "
          "getComputedStyle / innerHTML 判红。".format(RAF_WINDOW))
    if not hits:
        print("   [OK] 扫描 {} 处 rAF 调用，0 命中".format(total))
    else:
        for h in hits:
            print("   [X] {}:{}  {}  ← {}".format(
                h["file"], h["line"], h["token"], h["snippet"]))
    print("   [!] 已实现（当前不误报）；盲区：具名回调的函数体看不到，"
          "例如 rAF(autoScrollTick) 里每帧读 scrollHeight 抓不到。")
    print()
    return ["{}:{} rAF 回调内出现 {}".format(h["file"], h["line"], h["token"])
            for h in hits]


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

BLIND_SPOTS = [
    "具名 rAF 回调的函数体（rAF(autoScrollTick) 看不到 autoScrollTick 里的布局读取）",
    "setTimeout 自递归形成的循环（有界重试没问题，无界自递归机器拦不住）",
    "变量延迟的 setInterval（1~5 秒的轮询只列表不判红，5 秒门槛靠评审）",
    "JS 里逐帧写 el.style.width=...、内联 transition、模板内 <style>",
    "transition: all（没有字面量布局属性，检查 A 查不到）",
    "真实帧率 / 强制同步布局次数 / GPU draw call（只有 tools/probes/ 真浏览器能量）",
]


def main():
    try:                                  # 控制台可能是 cp936，别因为符号崩掉
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    css_files = _css_files()
    js_files = sorted(JS_DIR.glob("*.js"))
    # 2026-11-11 B5 空扫看门狗（参照 gen_daisy_themes.py:168 的正确形态：
    # 在解析结果上判空，且必须排在任何「已下降 / 通过 / 没新增」结论之前 return 1）。
    # 没有它时，扫描面为空会让 check_a 把 actual=0 解读成「已下降，请同步下调基线」，
    # 检查 B/C 也空跑判绿 —— 「扫描器坏了」和「全部通过」长得一模一样。
    if not css_files:
        print("⛔ 空扫看门狗：_css_files() 返回 0 个 CSS —— 不能把「没扫到」当成「已下降」。")
        return 1
    if not js_files:
        print("⛔ 空扫看门狗：static/js/*.js 一个都没扫到 —— 检查 B/C 会空跑判绿。")
        return 1
    print("热路径守卫（tools/check_hotpath.py）")
    print("扫描范围：static/css/*.css {} 个 + {}；static/js/*.js {} 个".format(
        len([p for p in css_files if p.startswith("static/css/")]),
        _rel(THEME_CSS) if THEME_CSS.exists() else "（无 static/mes_theme.css）",
        len(js_files)))
    print()

    problems = []
    problems += check_a(scan_css_layout_animation())
    problems += check_b()
    problems += check_c()

    print("== 盲区（机器不覆盖，别当成已守）==")
    for i, spot in enumerate(BLIND_SPOTS, 1):
        print("   {}. {}".format(i, spot))
    print("   完整清单与判定口径见 docs/hot_paths.md。")
    print()

    if problems:
        print("⛔ 热路径校验失败（{} 项）：".format(len(problems)))
        for p in problems:
            print("   - " + p)
        print("   规则与理由见 docs/hot_paths.md；豁免要写 `hotpath-allow: 理由`，"
              "不要为了让守卫变绿而调低基线。")
        return 1

    print("[OK] 热路径校验通过：基线未涨、无新的布局属性过渡、无 <1000ms 的 setInterval。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
