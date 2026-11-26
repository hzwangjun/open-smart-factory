r"""组件层动效校验（第五关，2026-10-26）。

## 查什么

  ① **时长与曲线必须走 token**：`ui_components.css` 里出现裸的 `120ms` /
     `0.15s` / `cubic-bezier(...)` 一律报错。
     为什么：改之前全站有 `.12s/.15s/.16s/.2s/.3s` **五档**时长，
     同一类交互在不同组件上快慢不一 —— 而这种"不对但说不出哪不对"
     只能靠"只有三档、且只能引用 token"来根治。
  ② **动效必须写在 `prefers-reduced-motion: no-preference` 里**：
     把该媒体块剥掉之后，剩下的 CSS 里不许再出现 `transition:` / `animation:`
     （`transition: none` 例外，那是兜底）。
     这样做的好处是"系统要求减少动效"时，规则根本不进样式表，
     而不是靠逐个组件写补丁（app.css 里那 4 个零散补丁就是补丁式做法的后果）。
  ③ **必须有一道 reduce 兜底**：`@media (prefers-reduced-motion: reduce)`
     里把过渡/动画关掉，覆盖历史遗留的无条件 transition。
  ④ token 三档时长 + 两条曲线都得定义（缺一条，引用它的地方会**静默失效**：
     `var()` 解析失败时整条声明作废，表现为"没有过渡"而不是报错）。

用法：
    python tools/check_motion.py
退出码：0 = 全绿；1 = 有失败。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "static" / "css" / "ui_components.css"
REF_NAME = "static/css/ui_components.css"

REQUIRED_TOKENS = ("--ui-dur-fast", "--ui-dur-mid", "--ui-dur-slow",
                   "--ui-ease-out", "--ui-ease-in-out")

# 2026-11-11 B4 扩面：**存量欠账台账**（棘轮起点），不是「认可缺失」。
# 扩面前实测 42 个扫描单元（29 CSS + 13 个模板内联 <style>），其中 10 个单元
# 共 77 条动效声明不符合「块内 + 只用 token」判据。方案 §3.3 要求「棘轮 +
# 白名单收敛历史欠账，别一次性判红一片」，§3.5 又禁止「为变绿而放宽断言
# 范围 / 把违规值写成基线」。所以：
#   · ui_components.css 原有的四条严格判据**一字不改**（它实测 0 违规，仍全绿）；
#   · 扫描面真的扩到 42 个单元；
#   · 台账记录扩面瞬间的实测值：新增 1 条 → 立刻红，修掉 1 条 → 提示下调台账。
# 每条必须写 ≥10 字原因；台账里出现扫描面不存在的单元会自检判红。
MOTION_BASELINE = {
    "static/css/app.css": (38,
        "作业台主样式表的历史动效声明，扩面前的存量欠账，待逐条并入 --ui-dur-* / --ui-ease-* token"),
    "templates/app/twin.html#style1": (16,
        "孪生页内联样式的 breathe/pulse 等无限动画，扩面前的存量欠账，B6 已补 reduce 兜底但尚未 token 化"),
    "static/css/wms_screen.css": (6,
        "仓库大屏的滚动与高亮动效，扩面前的存量欠账，待跟随组件层三档时长统一"),
    "static/css/sched_gantt.css": (5,
        "排产甘特图拖拽与展开动效，扩面前的存量欠账，待并入组件层 token"),
    "static/css/login.css": (2,
        "登录壳入场过渡，扩面前的存量欠账，独立壳待评估是否加载 ui_components.css"),
    "static/css/open_shared.css": (2,
        "前后台共用样式的过渡声明，扩面前的存量欠账，待合并到组件层统一定义"),
    "static/css/pm.css": (2,
        "项目管理页卡片过渡，扩面前的存量欠账，待按三档时长收敛"),
    "static/css/runtime_workbench.css": (2,
        "运行时工作台状态切换动效，扩面前的存量欠账，待并入 no-preference 媒体块"),
    "static/css/twin_config.css": (2,
        "孪生配置面板展开动效，扩面前的存量欠账，待跟随组件层 token"),
    "templates/app/_scene_process.html#style1": (2,
        "场景工序片段内联样式的动效，扩面前的存量欠账，待抽取为共用样式并 token 化"),
}
# 允许的"无动效"写法（兜底关掉不算违规）
ALLOW = ("transition: none", "animation: none", "transition:none", "animation:none")

NOPREF = re.compile(r"@media\s*\(prefers-reduced-motion:\s*no-preference\)\s*\{", re.I)
REDUCE = re.compile(r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{", re.I)


def _strip_comments(text):
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def _strip_media_block(text, pattern):
    r"""把某个媒体查询块整个删掉（按大括号配对，不靠正则的贪婪）。

    为什么要手写括号配对：媒体块里还有一层层 `{}`，
    正则 `\{.*?\}` 会在第一个内层 `}` 就收尾，把剩下的规则当成"块外"。
    """
    out = []
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos:m.start()])
        i = m.end() - 1              # 指向 '{'
        depth = 0
        while i < len(text):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        pos = i
    return "".join(out)


def scan_units():
    """扫描面 = 29 个 CSS + 模板内联 <style>，返回 [(相对路径, 文本)]。

    模板内联样式此前 8 个 python 守卫全员不看（grep 'templates' = 0），
    正是 twin.html 的 breathe/pulse 能长期绕过 reduce 检查的原因。
    """
    units = []
    for p in sorted((ROOT / "static" / "css").glob("*.css")):
        units.append((p.relative_to(ROOT).as_posix(), p.read_text(encoding="utf-8")))
    for p in sorted((ROOT / "templates").rglob("*.html")):
        raw = p.read_text(encoding="utf-8")
        blocks = re.findall(r"<style[^>]*>([\s\S]*?)</style>", raw, re.I)
        for j, block in enumerate(blocks, 1):
            units.append((p.relative_to(ROOT).as_posix() + "#style%d" % j, block))
    return units


# 与存量快照逐字一致的判据（用字符类而非 \s / \d，保证台账数字可重放）。
# 三类违规：① 动效在 no-preference 块外 ② 裸时长 ③ 裸 cubic-bezier。
NOPREF_ALL = re.compile(r"@media[ ]*[(]prefers-reduced-motion:[ ]*no-preference[)][ ]*[{]", re.I)
DUR = re.compile(r"[0-9]+[.]?[0-9]*(ms|s)")
DECL = re.compile(r"(transition|animation)[ ]*:[ ]*([^;]+);")


def count_violations(css):
    css = _strip_comments(css)
    n = 0
    for line in _strip_media_block(css, NOPREF_ALL).splitlines():
        st = line.strip()
        if st.startswith(("/*", "*", "//")):
            continue
        if ("transition:" in st or "animation:" in st) and not any(a in st for a in ALLOW):
            n += 1
    for m in DECL.finditer(css):
        val = m.group(2)
        if any(a.split(":")[1].strip() in val for a in ALLOW):
            continue
        if "var(" not in val and DUR.search(val):
            n += 1
        if "cubic-bezier(" in val and "var(" not in val:
            n += 1
    return n


def run():
    units = scan_units()
    # 空扫看门狗：扫描器坏了时「42 个单元里 0 条违规」和「全绿」长得一样。
    if len(units) < 30:
        print("⛔ 空扫看门狗：扫描单元只有 %d 个（应 ≥30：29 CSS + 模板内联 style），"
              "不能把「没扫到」当成「通过」。" % len(units))
        return 1
    ref = dict(units).get(REF_NAME)
    if ref is None:
        print("⛔ 扫描面里找不到 %s（参考文件缺失）" % REF_NAME)
        return 1
    raw = ref
    css = _strip_comments(raw)
    problems = []

    # ---- 全量棘轮：存量只许降不许升，新增一律判红 ----
    actual = {name: count_violations(text) for name, text in units}
    bad_ledger = [k for k, (v, why) in MOTION_BASELINE.items()
                  if k not in actual or not isinstance(v, int)
                  or not isinstance(why, str) or len(why.strip()) < 10]
    if bad_ledger:
        problems.append("存量台账自守失败（单元不存在 / 原因 <10 字 / 值非整数）："
                        + ", ".join(bad_ledger))
    grew = [(k, actual[k], MOTION_BASELINE.get(k, (0, ""))[0])
            for k in actual if actual[k] > MOTION_BASELINE.get(k, (0, ""))[0]]
    if grew:
        problems.append("新增动效违规：" + ", ".join(
            "%s %d>%d" % (k, n, base) for k, n, base in sorted(grew)))
    shrank = [k for k, (v, _why) in MOTION_BASELINE.items()
              if k in actual and actual[k] < v]
    if shrank:
        print("存量已下降（请同步下调台账，棘轮只降不升）：" + ", ".join(shrank))

    # ④ token 齐不齐
    for name in REQUIRED_TOKENS:
        if not re.search(re.escape(name) + r"\s*:", css):
            problems.append(f"缺少 {name}（引用它的地方会静默失效：整条声明作废）")

    # ③ reduce 兜底
    if not REDUCE.search(css):
        problems.append("缺少 @media (prefers-reduced-motion: reduce) 兜底块")

    # ② 媒体块之外不许有动效
    outside = _strip_media_block(css, NOPREF)
    for line_no, line in enumerate(outside.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(("/*", "*", "//")):
            continue
        if ("transition:" in stripped or "animation:" in stripped):
            if any(a in stripped for a in ALLOW):
                continue
            problems.append(
                f"媒体块之外出现动效（第 {line_no} 行）：{stripped[:70]}")

    # ① 时长 / 曲线必须走 token
    for m in re.finditer(r"(transition|animation)\s*:\s*([^;]+);", css):
        value = m.group(2)
        if any(a.split(":")[1].strip() in value for a in ALLOW):
            continue
        # 裸时长：数字后跟 ms / s，且前面不是 var( 的一部分
        for dur in re.finditer(r"(?<![\w.-])(\d*\.?\d+)(ms|s)\b", value):
            problems.append(
                f"{m.group(1)} 里用了裸时长 {dur.group(0)}（应改 var(--ui-dur-*)）："
                f"{value.strip()[:60]}")
        # 裸曲线
        if "cubic-bezier(" in value and "var(" not in value:
            problems.append(f"{m.group(1)} 里直接写了 cubic-bezier（应改 var(--ui-ease-*)）")

    if problems:
        print("⛔ 组件动效校验失败：")
        for p in problems:
            print("   - " + p)
        return 1

    n_trans = len(re.findall(r"transition\s*:", css))
    n_anim = len(re.findall(r"animation\s*:", css))
    stock = sum(actual.values())
    print(f"✅ 组件动效校验通过：扫描 {len(units)} 个单元（29 CSS + 模板内联 style），"
          f"参考文件 {len(REQUIRED_TOKENS)} 个 token 齐全、{n_trans} 处过渡 / "
          f"{n_anim} 处动画全在保护内；全量存量欠账 {stock} 条 / "
          f"{len(MOTION_BASELINE)} 单元（只许降不许升，新增即红）")
    return 0


if __name__ == "__main__":
    sys.exit(run())
