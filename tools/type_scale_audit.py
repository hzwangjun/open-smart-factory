# -*- coding: utf-8 -*-
"""字号 / 圆角 / 控件尺寸审计（方案 C：antd 设计语言落地）

为什么单独写成一个脚本而不是临时 grep：
    1. 判定"文字字号"还是"图标字号"要看**选择器**，grep 只能看到数字，
       会把 Material Symbols 的图标尺寸混进文字字号直方图里 —— 实测两者
       混在一起时 23 档里有一半是图标，照着改一定改错。
    2. 这套规则要能进 CI 常驻（--check），不然下次谁又写个 12.5px 回来，
       没人会发现。人工 grep 的一次性检查过两周就失效。

用法：
    python tools/type_scale_audit.py            # 打印分布（人看）
    python tools/type_scale_audit.py --check    # 偏离刻度就退出码 1（CI 用）
"""
import collections
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CSS = os.path.join(ROOT, "static", "css", "app.css")

# 2026-11-11 B4 扩面：**存量欠账台账**（棘轮起点），不是「认可缺失」。
# 扩面前只扫 app.css 一个文件，另外 7 个 CSS 共 69 处半档字号完全在视野外
# （方案写 70，其中 1 处在 open.css 注释里，剥注释后是 69）。
# 方案 §3.3：「扩到 29 CSS 收敛 70 处半档」+「别一次性判红一片」；
# §3.5 禁止「为变绿而放宽断言范围 / 把违规值写成基线」。所以：
#   · 扫描面真的扩到 29 个 CSS；
#   · 台账记录扩面瞬间的实测值：新增 1 处 → 立刻红，修掉 1 处 → 提示下调台账；
#   · app.css 原有的直方图 / 圆角 / --radius-default 判据一字不改（它仍全绿）。
# 每条必须写 ≥10 字原因；台账里出现扫描面不存在的文件会自检判红。
TYPE_SCALE_BASELINE = {
    "static/css/pm.css": (25,
        "项目管理页历史半档字号，扩面前的存量欠账，待逐条吸附到 7 档整数刻度"),
    "static/css/open.css": (16,
        "开放平台页历史半档字号，扩面前的存量欠账（另有 1 处在注释里不计），待吸附到整数档"),
    "static/css/sched_gantt.css": (10,
        "排产甘特图刻度与标签半档字号，扩面前的存量欠账，待按 TEXT_SCALE 收敛"),
    "static/css/production_screen.css": (8,
        "2026-11-11 D3 已裁决：8m 观看需关键数字≥40px，大屏专项例外仅限本文件与 wms_screen.css，8 处半档按棘轮只降不升"),
    "static/css/wms_screen.css": (7,
        "仓库大屏半档字号，wms_screen.css 有用户两次拍板回退记录，只登记不擅改"),
    "static/css/open_shared.css": (2,
        "前后台共用样式的半档字号，扩面前的存量欠账，待与组件层字号表对齐"),
    "static/css/open_ai.css": (1,
        "开放平台 AI 页单处半档字号，扩面前的存量欠账，待吸附到最近整数档"),
}

HALF_STEP = re.compile(r"font-size:\s*[0-9]+\.[0-9]+px", re.I)


def scan_files():
    """扫描面 = static/css/*.css 全部 29 个（扩面前只有 app.css 1 个）。"""
    import glob
    out = []
    for p in sorted(glob.glob(os.path.join(ROOT, "static", "css", "*.css"))):
        rel = os.path.relpath(p, ROOT).replace(os.sep, "/")
        out.append((rel, open(p, encoding="utf-8").read()))
    return out


def count_half_steps(raw):
    """半档 = font-size 出现小数 px。7 档整数表与图标刻度都不含小数，等价。

    不用 scan() 的规则块解析：嵌套 @media 下 `([^{}]+){...}` 会漏掉内层规则
    （实测那种口径全量返回 0，而直搜是 69）。
    """
    clean = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    return len(HALF_STEP.findall(clean))


#: 大屏专项例外文件（docs/ui_spec.md §3.4 D3 裁决）：
#: 只有这两个文件允许关键数字 ≥40px，其它页（含 /app 内嵌的运营分析）一律走 7 档。
BIG_SCREEN_EXEMPT = {"static/css/production_screen.css",
                     "static/css/wms_screen.css"}

#: 「整数但不在 7 档」的存量台账（2026-11-18 建立，只许降不许升）。
#: 为什么是台账而不是一次全改：33 处散布在 14 个文件，涉及 CRM / 开放平台 /
#: 登录页 / 孪生配置等本轮没碰的页面 —— 一次性改字号会连带影响那些页的
#: 布局与换行（13→14 会让 34 张宽表的中文表头多占 3~4px，见 ui_spec §2.1）。
#: 台账的价值是**让新增变红**：以后谁再写 60px 会直接失败，
#: 存量则逐条吸附到 7 档，改一条下调一条。
#: 运营分析页原有的 60px / 40px 两处已在 2026-11-18 修正（用户报障当日）。
OFF_SCALE_BASELINE = {
    "static/css/asrs_3d.css": 2,
    "static/css/asrs_rack_form.css": 1,
    "static/css/crm.css": 2,
    "static/css/login.css": 3,
    "static/css/open.css": 6,
    "static/css/open_ai.css": 1,
    "static/css/open_shared.css": 1,
    "static/css/pm.css": 2,
    "static/css/runtime_workbench.css": 3,
    "static/css/sched_gantt.css": 1,
    "static/css/theme_picker.css": 1,
    "static/css/twin_config.css": 4,
    "static/css/wms_grid.css": 2,
    "static/css/workspace_polish.css": 4,
}


def off_scale_integers(raw, rel=""):
    """整数但不在 7 档里的 font-size —— 旧逻辑的盲区。

    ## 为什么必须单独扫
    `count_half_steps` 只抓**小数**（12.5px）。而 60px / 40px 这种整数
    照样违反「只准取 11/12/13/14/16/20/28」，却一个都不会红 ——
    实测运营分析页的 `.stat-v` 就用 60px 跑了很久，字号审计全绿。
    一条约束写错时没有东西变红，等于没有这条约束（AGENTS.md 判据）。

    ## 排除项
    - 图标选择器（material-symbols / ico / icon）走 ICON_SCALE，不是正文字号
    - 大屏两个文件整体豁免（D3 已裁决）
    """
    if rel in BIG_SCREEN_EXEMPT:
        return []
    clean = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    bad = []
    # 逐规则块判断选择器，才能把图标字号摘出去
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", clean):
        sel = m.group(1)
        body = m.group(2)
        if any(h in sel for h in ICON_HINT):
            continue          # 图标字号另有刻度
        for v in re.finditer(r"font-size\s*:\s*(\d+)px", body):
            if (v.group(1) + "px") not in TEXT_SCALE:
                bad.append("%s:%spx" % (" ".join(sel.split())[:40], v.group(1)))
    return bad


# 允许的文字字号刻度（方案 C 定的 7 档，见 docs/antd_token_map.md）
TEXT_SCALE = {"11px", "12px", "13px", "14px", "16px", "20px", "28px"}
# 允许的图标字号刻度（Material Symbols 才用）
ICON_SCALE = {"12px", "14px", "16px", "18px", "20px", "24px", "28px", "32px", "40px", "44px"}
# 允许的圆角刻度
RADIUS_SCALE = {"0", "2px", "4px", "6px", "8px", "12px", "999px", "50%"}

ICON_HINT = ("material-symbols", "ico", "icon")


def scan(path):
    """把 CSS 拆成 (选择器, 声明体) 对。注释先剥掉，避免统计到注释里的数字。"""
    raw = open(path, encoding="utf-8").read()
    raw = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", raw):
        sel = " ".join(m.group(1).split())
        out.append((sel, m.group(2)))
    return out, raw


def main():
    # ---- 全量棘轮：存量只许降不许升，新增一律判红 ----
    files = scan_files()
    if len(files) < 29:
        print("⛔ 空扫看门狗：只扫到 %d 个 CSS（应 29），不能把「没扫到」当成「通过」。"
              % len(files))
        return 1
    actual = {rel: count_half_steps(txt) for rel, txt in files}
    expand_problems = []
    bad_ledger = [k for k, (v, why) in TYPE_SCALE_BASELINE.items()
                  if k not in actual or not isinstance(v, int)
                  or not isinstance(why, str) or len(why.strip()) < 10]
    if bad_ledger:
        expand_problems.append("存量台账自守失败（文件不存在 / 原因 <10 字 / 值非整数）："
                               + ", ".join(bad_ledger))
    grew = [(k, actual[k], TYPE_SCALE_BASELINE.get(k, (0, ""))[0])
            for k in actual if actual[k] > TYPE_SCALE_BASELINE.get(k, (0, ""))[0]]
    if grew:
        expand_problems.append("新增半档字号：" + ", ".join(
            "%s %d>%d" % (k, n, base) for k, n, base in sorted(grew)))

    # 整数越档（60px/40px 这类）：旧盲区，2026-11-18 补，按台账只降不升
    off_grew, off_shrank = [], []
    for rel, txt in files:
        bad = off_scale_integers(txt, rel)
        base = OFF_SCALE_BASELINE.get(rel, 0)
        if len(bad) > base:
            off_grew.append("%s %d>%d（%s）" % (
                rel, len(bad), base, ", ".join(bad[:3])))
        elif len(bad) < base:
            off_shrank.append("%s %d<%d" % (rel, len(bad), base))
    if off_grew:
        expand_problems.append(
            "整数字号越出 7 档（11/12/13/14/16/20/28）：" + "；".join(off_grew))
    if off_shrank:
        print("整数越档存量已下降（请同步下调 OFF_SCALE_BASELINE）：" + ", ".join(off_shrank))
    shrank = [k for k, (v, _why) in TYPE_SCALE_BASELINE.items()
              if k in actual and actual[k] < v]
    if shrank:
        print("存量已下降（请同步下调台账，棘轮只降不升）：" + ", ".join(shrank))
    stock = sum(actual.values())
    print("=== 扩面：29 CSS 半档字号棘轮 ===")
    print("扫描 %d 个 CSS · 存量半档 %d 处 / %d 文件（只许降不许升，新增即红）"
          % (len(files), stock, len([v for v in actual.values() if v])))

    blocks, raw = scan(CSS)
    text = collections.Counter()
    icon = collections.Counter()
    offenders = []          # (类别, 值, 选择器)
    radius_bad = []

    for sel, body in blocks:
        is_icon = any(h in sel for h in ICON_HINT)
        for fm in re.finditer(r"font-size:\s*([\d.]+px)", body):
            v = fm.group(1)
            (icon if is_icon else text)[v] += 1
            scale = ICON_SCALE if is_icon else TEXT_SCALE
            if v not in scale:
                offenders.append(("图标" if is_icon else "文字", v, sel))
        for rm in re.finditer(r"border-radius:\s*([^;]+)", body):
            v = " ".join(rm.group(1).split())
            if v.startswith("var(--radius") or v.startswith("var(--ui-radius"):
                continue
            # 多值（如 `0 4px 4px 0`）要**逐角**判，不能整体当未知：
            # 整体判会把合法的单边圆角误报成"硬编码"，而它其实每个角都在刻度上。
            # 这是判据本身写窄了（2026-10-25 修）。
            if all(part in RADIUS_SCALE for part in v.split()):
                continue
            radius_bad.append((v, sel))

    print("=== 文字字号 ===")
    for k, v in sorted(text.items(), key=lambda x: -float(x[0][:-2])):
        flag = "" if k in TEXT_SCALE else "   ← 不在刻度内"
        print("%4d  %-7s%s" % (v, k, flag))
    print("总计 %d 处 / %d 档（目标 7 档）" % (sum(text.values()), len(text)))

    print("\n=== 图标字号 ===")
    for k, v in sorted(icon.items(), key=lambda x: -float(x[0][:-2])):
        flag = "" if k in ICON_SCALE else "   ← 不在刻度内"
        print("%4d  %-7s%s" % (v, k, flag))
    print("总计 %d 处 / %d 档" % (sum(icon.values()), len(icon)))

    print("\n=== 硬编码圆角（应走 var(--radius-*)）===")
    if radius_bad:
        for v, sel in radius_bad:
            print("  %-8s  %s" % (v, sel))
    else:
        print("  无")

    print("\n=== 偏离刻度 ===")
    if offenders:
        for kind, v, sel in offenders:
            print("  [%s] %-7s  %s" % (kind, v, sel))
    else:
        print("  无")

    # --radius-default 必须真的被定义过，不能靠 var() 的 fallback 撑着
    defined = "--radius-default:" in raw
    print("\n--radius-default 已定义：%s" % ("是" if defined else "否（靠 fallback 保底 = 假统一）"))

    if expand_problems:
        print("\n⛔ 字号扩面校验失败：")
        for p in expand_problems:
            print("   - " + p)

    if "--check" in sys.argv:
        bad = bool(offenders or radius_bad or not defined or expand_problems)
        print("\n结论：%s" % ("不通过" if bad else "通过"))
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
