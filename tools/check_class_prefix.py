# -*- coding: utf-8 -*-
"""私有类前缀登记守卫（2026-10-25）

## 守的是什么

`app.css` 里每个页面都有自己的词汇：`bomtree-*`（BOM 树）、`org-*`（组织架构）、
`sched-*`（排产）、`trace-*`（追溯抽屉）…… 2026-10-25 首次统计是 **69 个前缀**（现有 69）。

这不是"代码脏"，而是**结构性症状**：共用组件只到"骨架级"（panel / tbl / badge /
stat / modal / empty / banner / prog），一旦某页需要骨架没覆盖的形态（左树右详情、
时间轴、体检卡），就只能新开一套前缀。于是"新增页面做着做着就没规范了"。

## 为什么用登记 + 棘轮，而不是禁止新增

直接禁止会让正常需求卡死（有些形态确实还没有共用组件）。
所以规则是**登记 + 总数只降不升**：
  · 新增一个前缀 → 必须在 REGISTERED 里加一行，并在评审时回答"为什么现有组件不够"
  · 总数超过 MAX_PREFIXES → 红。想加新的，先合并掉旧的
这样"扩散"从默认行为变成需要辩解的行为 —— 这是唯一有效的刹车。

## 判据的边界

只扫 `static/css/app.css` 里**行首的类选择器**（`^.foo-bar`）。
不扫模板内联 class、不扫其它 CSS 文件 —— 那些范围各自有别的守卫看着，
混在一起会让这条守卫既慢又不准。

用法：
    python tools/check_class_prefix.py          # 打印现状
    python tools/check_class_prefix.py --check  # 有未登记/超预算就退出码 1（CI 用）
"""
import collections
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CSS = os.path.join(ROOT, "static", "css", "app.css")

#: 前缀 → 快照时的规则条数。数字可以变小（收敛），**不许变大**；
#: 新增前缀必须在这里加一行（值写 1 也行），否则 CI 红。
REGISTERED = {
    "admin": 14,
    "all": 11,
    "app": 4,
    "auto": 1,
    "bn": 4,
    "bomnote": 8,
    "bomtree": 4,
    "boot": 4,
    "brand": 4,
    "bt": 16,
    "bw": 10,
    "canvas": 32,
    "chart": 10,
    "col": 4,
    "cyc": 1,
    "disp": 11,
    "dlg": 6,
    "empty": 1,
    "flex": 1,
    "form": 6,
    # ---- 2026-11-20 新增的三个业务形态组件 ----
    # 为什么现有的不够用（守卫要求的回答）：
    #   page（页头）：.panel-hd 是"区块级"标题栏（卡片里的小标题），而页头是
    #     "页面级"标题 + 副标题 + 右侧操作。混用会让页面标题和卡片标题长一样，
    #     看不出层级。原来各页面各写裸 h1，字号间距都不统一。
    #   filter（筛选栏）：.form-grid 是两列纵向表单栅格，筛选栏是"控件横向排 + 右侧操作"，
    #     形态不同。内部复用 .field，只新增容器。
    #   desc（详情列表）：键值对用 dl/dt/dd 语义。.tbl 是行列数据、.stat-list 是统计列表，
    #     都不是"标签-值"语义。原来详情页有的用 table 有的用 div+span。
    "page": 7,
    "filter": 4,
    "desc": 6,
    "gap": 2,
    # "grid": 1, 已删除 —— 2026-11-20 假 Tailwind 类清理：
    #   .grid / .grid-cols-1 / .sm:grid-cols-2 / .lg:grid-cols-4 四个类全部删除，
    #   换成 .kpi-grid（固定 1→2→4 列）与 .split-grid（1→2 列）两个语义类。
    #   净变化：类数 -4 +2 = -2，前缀 grid 整体消失。
    #   为什么不用现成的 .stat-grid：它是 auto-fit minmax(190px)，1440 宽会算出 7 列，
    #   而 KPI 卡固定 4 列（每卡约 340px）。语义不同，不能替代。
    "hint": 1,
    "illus": 1,
    "kpi": 5,  # 4→5（+1: .kpi-grid）。整体类数 -2，见上方 grid 处说明
    "list": 18,
    "lnk": 2,
    "material": 1,
    "menu": 3,
    "mes": 19,
    "min": 1,
    "ml": 37,
    "mod": 11,
    "modal": 22,
    "mt": 1,
    "nav": 20,
    "node": 8,
    "org": 25,
    "p": 1,
    "pager": 2,
    "panel": 2,
    "pd": 35,
    "ptabs": 11,
    "qc": 1,
    "rep": 1,
    "sb": 1,
    "sc": 5,
    "sched": 17,
    "seg": 8,
    "sel": 2,
    "selbar": 3,
    "side": 1,
    "sim": 11,
    "split": 8,  # 7→8（+1: .split-grid 等宽两栏）。.split 是左树右详情，不是栅格
    "stat": 8,
    "step": 1,
    "steplog": 3,
    "stepview": 5,
    "sub": 24,
    "tb": 1,
    "tbl": 1,
    "tl": 13,
    "topbar": 2,
    # ---- 2026-12-15 新增：TOC 首期的约束就近标注 ----
    # 为什么现有的不够用（守卫要求的回答）：
    #   `.toc-limit` 是**约束就近标注专用**。不用 `.badge` 是因为其六个变体
    #   （ok/warn/err/info/mute/estop）都是**状态语义**，用它等于新增一档状态，
    #   而这条不是状态、是「此处不得据此决策」的禁止性约束。
    # ⚠ 它定义在 static/css/production_screen.css（作用域 #prodScreen），
    #   而本守卫只扫 app.css 行首的 `.xx-yy`，所以扫描结果里**永远看不到 toc**，
    #   `main()` 会把它列进「已消失（可以删掉登记项）」—— 那是误报，别删。
    "toc": 1,
    "tp": 8,
    "trace": 20,
    "tw": 12,
    "twin": 16,
    "wo": 2,
    "x6": 1,
}

#: 棘轮：当前快照的前缀总数。合并掉旧前缀后请同时把这个数字调小。
#:
#: 变更记录（棘轮必须诚实，涨了要写原因）：
#:   2026-10-25  69 → 69：删除 35 套主题选择器，pal-* 那 18 条随之消失（收敛，不是新增）。
#:   2026-10-25  68 → 69：新增共用组件 .split（两栏布局）。
#:              这是**加法**，不是扩散：同时把 bomtree(11→4 条规则)、
#:              tp(9→8)、org(27→25) 三处布局收敛掉了，四套参数变一套。
#:              真正的收敛收益体现在**规则条数**上，不体现在前缀个数上。
#: 否则这道守卫就只是"记录现状"，没有收敛压力。
#:   2026-11-11  68 → 69：新增外壳级前缀 ptabs（顶部多页签栏，10 条规则）。
#:              为什么算"命名新词"而不是复用：页签是**外壳元素**（不在任何页面里），
#:              现有组件里没有能承接"可关闭 + 横向滚动 + 选中态"的形态
#:              —— `.seg-btn` 是页面内的视图切换，没有关闭按钮也不滚动。
#:              同批的面包屑**没有**新增前缀：它沿用既有的 `.crumb .xxx`
#:              后代写法（写成行首 `.crumb-it` 会被算成新前缀）。
#:   2026-11-20  69 → 71：新增 page / filter / desc 三个**业务形态共用组件**
#:              （页头 / 筛选栏 / 详情列表）。净增 2 而不是 3，因为同一轮
#:              删掉了 4 个假 Tailwind 栅格类、grid 前缀整体消失。
#:              为什么算"共用组件"而不是"页面私有前缀"：
#:                · 三个都进 app.css 全局层，不在任何页面 CSS 里作用域化；
#:                · 组件库页 /app/components/ 有真实示例与可复制代码；
#:                · 每个业务页都要用（列表页要页头+筛选栏，详情页要详情列表）。
#:              为什么现有的不够用：.panel-hd 是卡片内小标题、不是页面标题；
#:              .form-grid 是纵向两列表单、不是横向筛选条；.tbl 是行列数据、
#:              不是"标签-值"语义（后者用 dl/dt/dd）。
MAX_PREFIXES = 71

# 2026-11-11 B4：**存量超基线台账**（棘轮起点），不是「认可缺失」。
# 把 grew 收进 problems 时，下面 3 个前缀在本次扩面前就已超了 REGISTERED 的
# 快照条数（bomtree 4→9、modal 22→24、nav 20→30，合计 +17 条规则）。
# 方案 §3.5 禁止「为变绿而调低基线」，所以 REGISTERED 一字不动，另立台账
# 记录扩面瞬间的实测值，判据改成「超过台账起点就判红」：
#   · 新写 1 条 → 立刻红；修掉 1 条 → 打印「请同步下调台账」（只许降不许升）。
# 每条必须写 ≥10 字原因；台账里出现 REGISTERED 不存在的前缀会自检判红。
KNOWN_GROWTH = {
    "bomtree": (9, "BOM 树四态颜色与连线规则在快照后新增，属扩面前的存量欠账，待按组件合并收敛"),
    "modal": (24, "弹窗三档尺寸与拖拽态规则在快照后新增，属扩面前的存量欠账，待合并通用弹窗样式"),
    "nav": (30, "侧栏折叠、分组与高亮态规则在快照后新增，属扩面前的存量欠账，待合并共用导航组件"),
}


def scan():
    text = open(CSS, encoding="utf-8").read()
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    found = collections.Counter()
    for m in re.finditer(r"^\.([a-z][a-z0-9]*)-[a-z0-9]", text, re.M):
        found[m.group(1)] += 1
    return found


def main():
    found = scan()
    if not found:
        print("⛔ 空扫看门狗：scan() 没解析出任何前缀 —— 扫描器可能坏了，不能判通过。")
        return 1
    unknown = sorted(set(found) - set(REGISTERED))
    gone = sorted(set(REGISTERED) - set(found))

    def cap(k):
        """基线 = max(快照值, 存量台账起点)。台账外的前缀仍按原快照判。"""
        return max(REGISTERED[k], KNOWN_GROWTH.get(k, (0, ""))[0])

    grew = sorted(k for k in found if k in REGISTERED and found[k] > cap(k))
    shrank = sorted(k for k, (v, _why) in KNOWN_GROWTH.items()
                    if k in found and found[k] < v)
    bad_ledger = [k for k, (v, why) in KNOWN_GROWTH.items()
                  if k not in REGISTERED or not isinstance(why, str)
                  or len(why.strip()) < 10 or not isinstance(v, int)]

    print("前缀总数：{}（预算 {}）".format(len(found), MAX_PREFIXES))
    if gone:
        print("已消失（可以删掉登记项）：" + ", ".join(gone))
    if grew:
        print("条数变多（可能又往里加了东西）：" + ", ".join(grew))
    if shrank:
        print("存量已下降（请同步下调台账，棘轮只降不升）：" + ", ".join(shrank))
    if KNOWN_GROWTH:
        print("存量欠账台账：{} 项（只许降不许升，新增一律判红）".format(len(KNOWN_GROWTH)))

    problems = []
    if unknown:
        problems.append("未登记的新前缀：" + ", ".join(unknown))
    if len(found) > MAX_PREFIXES:
        problems.append("总数 {} 超过预算 {} —— 该收敛了，不是继续加"
                        .format(len(found), MAX_PREFIXES))
    if grew:
        problems.append("规则条数超基线：" + ", ".join(
            "{} {}>{}".format(k, found[k], cap(k)) for k in grew))
    if bad_ledger:
        problems.append("存量台账自守失败（前缀未登记 / 原因 <10 字 / 值非整数）：" +
                        ", ".join(bad_ledger))

    if problems:
        print()
        print("[X] " + "；".join(problems))
        print("    新前缀要先在 REGISTERED 里登记，并在评审里回答："
              "为什么现有的 panel/tbl/badge/stat 不够用？")
        print("    如果是可复用的形态，应该做成共用组件，而不是又一个页面私有前缀。")
        return 1

    print()
    print("[OK] 前缀全部已登记，且未超预算")
    return 0


if __name__ == "__main__":
    rc = main()
    if "--check" in sys.argv:
        sys.exit(rc)
    sys.exit(0)
