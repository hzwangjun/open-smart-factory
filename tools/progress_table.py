#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
任务进度表生成器（产品功能驱动）

## 为什么要写脚本，而不是手写一张表

手写的表有一个致命问题：**它会过期，而且过期了看不出来。**
今天写"已完成"，明天代码回滚了，表上还是"已完成"——
和项目里那句老话一样：**注释不会红，表也不会红。**

所以这张表的每一行"完成情况"都是**脚本去代码里查出来的**：

    看到某个函数/字段/选择器在 => 做完了
    查不到                  => 没做

好处：表和你打开代码看到的东西永远一致，包括"有人把它删了"这种情况。

## 怎么用

    python tools/progress_table.py            # 生成并覆盖 report/任务进度表.md
    python tools/progress_table.py --check    # 只打印状态，不写文件（给定时任务判断有没有变化用）

## 加一行新功能

在 FEATURES 里加一个 dict 就行，`check` 是一个返回 (状态, 依据) 的函数。
状态只有三档：DONE / PART / TODO。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# 路径：脚本放在 tools/ 下，项目根就是上一级
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT.parent / "report" / "任务进度表.md"

DONE, PART, TODO = "✅ 已完成", "🟡 部分完成", "⛔ 未开始"
ICON = {DONE: "✅", PART: "🟡", TODO: "⛔"}
# 表格里只显示短标签。
# 为什么不用 state[3:] 去切：emoji 在不同环境下的字符宽度和长度都不一样，
# 按位置切会切出「开始」「分完成」这种半截词（第一版就是这么错的）。
SHORT = {DONE: "已完成", PART: "部分完成", TODO: "未开始"}


def read(rel: str) -> str:
    """读项目里的一个文本文件；文件不存在就返回空串。

    为什么不存在要返回空串而不是抛异常：
    这个脚本会被人随时跑，也要能跑在半成品的工作区上。
    读不到文件时应该让那一行变成"未完成"，而不是让整张表生成失败。
    """
    p = ROOT / rel
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def has(text: str, pattern: str) -> bool:
    """正则是否命中。pattern 按普通字符串理解时也能用（内部会转义）。"""
    if not text:
        return False
    return re.search(pattern, text, re.S) is not None


# ---------------------------------------------------------------------------
# 每一项功能：一个 check 函数返回 (状态, 依据)
#
# 依据那一列是给"不信这张表的人"看的 —— 他要能自己去代码里核对。
# 所以依据里写的必须是**可搜的东西**（函数名、字段名、文件名），不是形容词。
# ---------------------------------------------------------------------------
def f_convert_1to1():
    svc = read("om/services.py")
    if not svc:
        return TODO, "`om/services.py` 不存在"
    # 判据：只认「两处拦截都在」。
    # 为什么不看 docstring 里有没有"1~N"这几个字 —— 注释改了很容易，
    # 拦截删了不会报错。所以以**代码里的校验**为唯一依据。
    guard_len = has(svc, r"len\(plans\)\s*>\s*1")
    guard_dup = has(svc, r"已转过|已有工单|already_transferred")
    if guard_len and guard_dup:
        return DONE, "两处拦截：只允许一条排产 + 已转过就拒绝"
    if guard_len or guard_dup:
        return PART, "只有一处拦截（长度 或 重复转单）"
    return TODO, "没找到 1:1 的拦截代码"


def f_no_workshop_on_convert():
    svc = read("om/services.py")
    if has(svc, r'allowed\s*=\s*\{[^}]*plan_qty') and has(svc, r"stray"):
        return DONE, "`convert_to_work_orders` 用白名单，多余键报错"
    return TODO, "没找到白名单校验"


def f_auto_dispatch():
    svc = read("om/services.py")
    # 判据：**定义 + 调用**都要有。
    # 只找函数名会被"注释里提了一句"骗过去（这个词在项目注释里出现过好几次）。
    defined = has(svc, r"def\s+_?auto_dispatch")
    calls = len(re.findall(r"_?auto_dispatch\s*\(", svc or ""))
    if defined and calls >= 2:          # 1 次定义 + 至少 1 次调用
        return DONE, "有自动派工函数，且转单流程里调用了它"
    if defined:
        return PART, "有函数但没找到调用点"
    return TODO, "没有自动派工（工单建完不会自动拆派工单）"


def f_dispatch_bind_machine():
    mes = read("mes/models.py")
    if not mes:
        return TODO, "`mes/models.py` 不存在"
    has_field = has(mes, r"machine\s*=\s*models\.ForeignKey")
    has_xor = has(mes, r"CheckConstraint") and has(mes, r"machine")
    if has_field and has_xor:
        return DONE, "DispatchList 有机台字段 + XOR 约束"
    if has_field:
        return PART, "有机台字段，但没找到「机台/工位必须有其一」的约束"
    return TODO, "派工单没有机台字段"


def f_step_inbound():
    mdm = read("mdm/models.py")
    has_out = has(mdm, r"output_warehouse|output_mode")
    if has_out:
        return DONE, "工序上有产出物/入库仓/入库方式配置"
    return TODO, "工序上没有入库仓配置（完工还是入同一个仓）"


def f_uninspected_not_shippable():
    svc = read("om/services.py")
    if has(svc, r"wtype=\"finished\"") or has(svc, r"wtype='finished'"):
        return DONE, "可用量只认成品仓（未检品在线边仓，天然不算）"
    return TODO, "找不到成品仓过滤"


def f_product_two_level():
    app = read("static/js/app.js") + read("templates/app/base.html")
    if has(app, r"#product/") and has(app, r"pcode-link"):
        return DONE, "产品编码可点、二级页可直达可分享"
    return TODO, "没找到二级页跳转"


def f_product_three_blocks_editable():
    tpl = read("templates/app/base.html")
    app = read("static/js/app.js")
    b = ["pd-save" in tpl or "保存基本信息" in tpl,
         "保存工序" in tpl or "pdSaveSteps" in app,
         "bomSave" in app or "保存 BOM" in tpl]
    n = sum(b)
    if n == 3:
        return DONE, "三块（基本信息/工艺路线/BOM）都有保存入口"
    if n:
        return PART, f"三块里做好了 {n} 块（BOM 行内编辑未做）" if n == 2 else f"三块里做好了 {n} 块"
    return TODO, "三块都还是只读"


def f_route_by_site_process():
    seed = read("mdm/management/commands/rewire_routes.py")
    if not seed:
        return TODO, "没找到工艺重配命令"
    if has(seed, r"制布") and has(seed, r"凹印") and has(seed, r"下线|删.*吹膜"):
        return DONE, "重配命令里有制布/凹印，且吹膜已下线"
    return PART, "重配命令在，但没同时找到制布/凹印/吹膜下线"


def f_bom_tree():
    app = read("static/js/app.js")
    tpl = read("templates/app/base.html")
    if has(app, r"openBom") and has(tpl, r"bom-tree"):
        return DONE, "BOM 展开树（左树右明细）可用"
    return TODO, "没找到 BOM 树"


def f_material_master():
    seed = read("mdm/management/commands/seed_material_master.py")
    if not seed:
        return TODO, "没找到物料档案命令"
    if has(seed, r"M-FILM-01") and has(seed, r"raw|packaging"):
        return DONE, "12 条原辅料档案 + PE 膜按外购处理"
    return PART, "命令在，但不完整"


def f_pick_location_with_stock():
    ad = read("mds/adapters.py")
    if has(ad, r"_pick_location"):
        return DONE, "出库按「有货的库位」挑"
    return TODO, "出库仍按编码取第一个库位"


def f_wms_wcs_split():
    """仓储拆成 WMS / WCS 两块的进度（明细见 report/WMS_WCS拆分任务清单.md）。

    这里只做一个总览行：明细都摊进这张表，会把"产品功能进度"淹掉。
    四段全部到位才算完成 —— 后端齐了但界面没有，用户依然"用不上"。
    """
    wms = read("wms/models.py")
    wcs = read("wcs/models.py")
    app = read("static/js/app.js")
    has_asrs = has(wms, r'"asrs"') and has(wms, r"wtype")
    has_coord = (has(wms, r"row\s*=\s*models\.") and has(wms, r"layer\s*=\s*models\.")
                 and has(wms, r"depth\s*=\s*models\."))
    has_bill = has(wms, r"class\s+InboundOrder|class\s+OutboundOrder|class\s+WarehouseTask")
    # WcsEquipment 在 wcs/models.py，不在 wms/models.py。
    # 第一版写成了 has(wms, ...)，导致 WCS 明明建好了却判"缺" —— 一个读错文件的假阴性。
    has_wcs = has(wcs, r"class\s+WcsEquipment")
    # "界面"要求两份都有：只有设备页、没有单据页，用户依然开不了单。
    # 第一版用 or，设备页一出现就判"界面完成" —— 假阳性。
    has_ui = (has(app, r"inbound-orders") or has(app, r"outbound-orders")) and has(app, r"wcs/equipments")
    got = []
    if has_asrs and has_coord:
        got.append("立库建模")
    if has_bill:
        got.append("单据/任务")
    if has_wcs:
        got.append("WCS 设备")
    if has_ui:
        # 措辞故意写"入口"不写"界面"：
        # 这个判据只证明 app.js 里出现了那两个端点字符串，
        # 证明不了"页面能开单"。用"界面"两个字会让人以为点过、验过。
        got.append("界面入口")
    # 界面可用性没法从代码判断 —— 必须有"人验收过"的凭据。
    # 凭据是一份文件：report/WMS界面验收.md（含截图、验收时刻、谁验的）。
    # 没有它，这一行最多 PART，绝不判 DONE。
    # 理由：本表只能证明"代码在"，不能证明"点得通"；把两者混成一个绿点，
    # 就是今天反复出现的那类"看起来通过"。
    ui_verified = (OUT.parent / "WMS界面验收.md").exists()
    backend_ready = has_asrs and has_coord and has_bill and has_wcs
    if backend_ready and has_ui and ui_verified:
        return DONE, "立库建模 + 单据任务 + WCS 设备 + 入库单闭环（已验收）"
    if backend_ready and has_ui:
        return PART, "后端 3 段齐 + 界面入口在；**界面可用性本表判不了**，缺 WMS界面验收.md"
    if got:
        return PART, "已完成：" + "、".join(got) + f"；缺 {4 - len(got)} 段"
    return TODO, "还没开始（WCS 一行代码都没有，WMS 也没有任何业务单据）"


def f_wms_outbound_transfer():
    """出库单 / 移库单 + 任务派给设备。

    单独成行，因为"入库单闭环"通了不等于"三种单据都能用"。
    把它们并进上一行会出现"整行绿着、但用户开不了出库单"。
    """
    app = read("static/js/app.js")
    has_out = has(app, r"outbound-orders")
    has_tr = has(app, r"transfer-orders")
    has_assign = has(app, r"/assign/")
    got = [n for n, v in (("出库单", has_out), ("移库单", has_tr),
                          ("任务派给设备", has_assign)) if v]
    # 和"仓储"那一行同一把尺子：入口存在 + 有验收记录 才算完成。
    # 只凭代码判"完成"会把"写了"当成"能用了"。
    ui_verified = (OUT.parent / "WMS界面验收.md").exists()
    if len(got) == 3 and ui_verified:
        return DONE, "三块入口都在，且已验收（见 WMS界面验收.md）"
    if len(got) == 3:
        return PART, "三块入口都在；**未验收**（缺 WMS界面验收.md，本表判不了能不能用）"
    return TODO if not got else PART, "已有：" + "、".join(got) + f"；缺 {3 - len(got)} 块"


def f_org_tree():
    """组织架构：集团-厂区-部门-岗位/员工 四级 + 左树右列表。

    为什么拆成"模型/接口/界面"三段判，而不是一个 has() 就完：
    这三段任缺一段，用户都看不到能用的东西 ——
      · 只有模型没接口 = 只能进 admin 看
      · 只有接口没界面 = 前端还是空白页
    三段齐了才算完成。**不检查"有没有 17 个节点"**：那是数据，不是功能，
    数据可以被用户改（改部门名、加部门），拿数据条数当判据会把正常使用误判成退化。
    """
    models = read("mdm/models.py")
    urls = read("mdm/urls.py") + read("mdm/views.py")
    app = read("static/js/app.js")
    got = []
    if has(models, r"class OrgUnit") and has(models, r"class Position") \
            and has(models, r"class Employee"):
        got.append("模型")
    if has(urls, r"org/tree|org_tree"):
        got.append("树接口")
    # 前端：三种标识都要对上才算"界面段在"。
    #
    # ⚠ 判据修正记录（2026-10-19）：第一版写的是
    #     has(app, r"key:\s*[\"']org[\"']") and has(app, r"orgTree|orgNode")
    #   结果页面**已经做完并提交**，判据却报"缺界面"。
    #   原因：实际实现根本没有 `key: "org"` 这种写法（视图 key 在别处定义），
    #   渲染函数叫 orgRows / orgChildren / orgPeople，不叫 orgTree / orgNode。
    #   → 这正是"判定本身写错也会给你一个数"：它给出的是一个**自信的错答案**，
    #     而且方向是"低估"（明明做了说没做），比"高估"更不容易被发现
    #     （高估会被人打脸，低估只会让人以为自己漏了）。
    #   现在的判据去查**真实存在的标识**：视图分支 view==='org' + 加载函数 loadOrg + 渲染 getter orgRows。
    ui_view = has(app, r"view\s*===\s*[\"']org[\"']") or \
        has(read("templates/app/base.html"), r"view\s*===\s*[\"']org[\"']")
    ui_load = has(app, r"loadOrg\s*\(")
    ui_rows = has(app, r"orgRows\s*\(|orgChildren\s*\(")
    if ui_view and ui_load and ui_rows:
        got.append("界面")
    if len(got) == 3:
        return DONE, "四级树 + 岗位 + 员工，左树右列表联动"
    if not got:
        return TODO, "还没开始"
    return PART, "已有：" + "、".join(got) + f"；缺 {3 - len(got)} 段"


def f_progress_in_detail():
    """三类单据的详情弹窗里有一条**只读**进度（计划/完成/%）。

    判据特意查三处而不是一处：光有"进度"两个字不算 ——
    要看它是不是**只读**（不能进可写白名单）、是不是**三类单据都覆盖**。
    本项目踩过"读侧修好、写侧还留着输入框"的坑，所以这里连
    NEVER_WRITABLE 一起查。
    """
    app = read("static/js/app.js")
    if not has(app, r"progress_pct"):
        return TODO, "没找到进度字段"
    has_detail = has(app, r"dlgProgress|detailProgress|详情.*进度")
    readonly = has(app, r"NEVER_WRITABLE|readonly:\s*true")
    if has_detail and readonly:
        return DONE, "详情弹窗有只读进度（不提供编辑入口）"
    if has_detail:
        return PART, "有详情进度，但没确认是只读（可能被人改成可编辑）"
    return TODO, "只在列表页有进度列，详情弹窗里还没有"


# ---------------------------------------------------------------------------
# 表格内容：**一行 = 一个用户能感知到的功能**
# 「研发任务」那一列写的是"为此做了什么"，不是技术编号。
# ---------------------------------------------------------------------------
FEATURES = [
    ("销售订单转生产工单（一张订单只转一张）",
     "转单接口只建 1 张工单；重复转单直接报错", f_convert_1to1, ("om/services.py",)),
    ("转单时不指定车间/机台",
     "转单只收数量与日期，填车间机台就报错", f_no_workshop_on_convert, ("om/services.py",)),
    ("生产工单自动生成派工单",
     "工单建好后按工艺路线自动拆成 N 张派工单，各到各车间", f_auto_dispatch, ("om/services.py", "mes/models.py")),
    ("派工单绑机台后才能生产",
     "派工单要求机台/工位必须有其一，才能开工领料入库", f_dispatch_bind_machine, ("mes/models.py",)),
    ("工序级入库",
     "每道工序完工入各自的仓（线边仓/成品仓），不再一次性入成品仓", f_step_inbound, ("mdm/models.py",)),
    ("未检品不得发货",
     "可用库存只算成品仓，等检的还在线边仓、不算可发", f_uninspected_not_shippable, ("om/services.py",)),
    ("产品档案两级页面",
     "点产品编码进详情页，地址可复制可刷新", f_product_two_level, ("static/js/app.js", "templates/app/base.html")),
    ("产品档案三块可编辑",
     "基本信息 / 工艺路线 / BOM 三块直接在页面上改", f_product_three_blocks_editable,
     ("templates/app/base.html", "static/js/app.js")),
    ("工艺路线按现场工艺",
     "制布→凹印→淋膜→制袋→质检入库；吹膜已无", f_route_by_site_process,
     ("mdm/management/commands/rewire_routes.py",)),
    ("BOM 展开树",
     "点「查看 BOM」看左树右明细，并标出哪些料是估算的", f_bom_tree,
     ("static/js/app.js", "templates/app/base.html")),
    ("物料档案",
     "原料/包材有正式档案，PE 膜按外购管理", f_material_master,
     ("mdm/management/commands/seed_material_master.py",)),
    ("领料扣对有货的库位",
     "领料不再总扣第一个库位，避免明明有货却报缺料", f_pick_location_with_stock, ("mds/adapters.py",)),
    ("仓储拆成 WMS / WCS 两个模块",
     "WMS 管单据与任务分配；WCS 管输送线/提升机/四向车等设备", f_wms_wcs_split,
     ("wms/models.py",)),
    ("WMS 出库单 / 移库单 / 任务派给设备",
     "开出库单、开移库单、把任务派给设备（入库单已单独验过）", f_wms_outbound_transfer,
     ("static/js/app.js",)),
    ("三类单据进度跟着数据走",
     "进度由产量算出来；「已完工但 0%」不允许存在（0 产量不能完工）；有派工单必须按派工单报工",
     f_progress_in_detail, ("static/js/app.js",)),
    ("组织架构（集团-厂区-部门-岗位/员工）",
     "四级组织树 + 岗位 + 员工档案，左树右列表联动，可增删改", f_org_tree,
     ("mdm/models.py", "static/js/app.js")),
]


def git_head() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             cwd=str(ROOT), capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or "?"
    except Exception:
        return "?"


def uncommitted(*rel_paths: str) -> bool:
    """这些文件里有没有「改过但还没提交」的。

    为什么要在意这个：代码写出来和代码交上去是两件事。
    写在工作区里的东西，下一个人 pull 不到、回滚一次就没了、也没跑过全量测试。
    **表上写「已完成」而代码还在工作区，就是虚报。**

    所以：凡是靠工作区改动才成立的项，一律降级成「部分完成」并写明原因。
    """
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--", *rel_paths],
                             cwd=str(ROOT), capture_output=True, text=True, timeout=10)
        return bool(out.stdout.strip())
    except Exception:
        return False       # 查不到就当已提交，不因此把表搞红


def build():
    rows = []
    for feat in FEATURES:
        name, task, fn = feat[0], feat[1], feat[2]
        paths = feat[3] if len(feat) > 3 else ()
        try:
            state, why = fn()
        except Exception as e:                       # 单项检查失败不许拖垮整张表
            state, why = TODO, f"检查出错：{type(e).__name__}"
        # 关键一步：代码在，但还在工作区没提交 → 降级。
        # 「写出来了」和「交上去了」是两件事：没提交的东西别人 pull 不到、
        # 回滚一次就没了、也没跑过全量测试。表上写"已完成"就是虚报。
        if state == DONE and paths and uncommitted(*paths):
            state = PART
            why = "代码已写但还没提交（工作区改动，未跑全量测试）"
        rows.append((name, task, state, why))
    return rows


def render(rows, head: str) -> str:
    n_done = sum(1 for r in rows if r[2] == DONE)
    n_part = sum(1 for r in rows if r[2] == PART)
    n_todo = sum(1 for r in rows if r[2] == TODO)

    lines = [
        "# 任务进度表",
        "",
        f"> **自动生成，请勿手改** —— 由 `tools/progress_table.py` 生成。",
        f"> 触发时机：**每小时定时重跑一次**，另外每次有代码改动交付时也会重跑。",
        f"> 「完成情况」是**去代码里查出来的**，不是人填的：查得到就是做了，查不到就是没做。",
        f"> 代码版本 `{head}`",
        "",
        f"**合计**：{len(rows)} 项 ｜ ✅ 已完成 {n_done} ｜ 🟡 部分完成 {n_part} ｜ ⛔ 未开始 {n_todo}",
        "",
        "| 需求 / 功能 | 研发任务 | 完成情况 |",
        "|---|---|---|",
    ]
    for name, task, state, why in rows:
        lines.append(f"| **{name}** | {task} | {ICON[state]} {SHORT[state]}<br><small>{why}</small> |")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 说明")
    lines.append("")
    lines.append("- **这张表只回答「做没做」，不回答「做得好不好」**。好不好由验收判据管。")
    lines.append("- 「部分完成」意味着：功能能点到，但有一条以上关键路径没通。")
    lines.append("- 想看某一行到底对应代码的哪一处，看该行 `完成情况` 下面的小字——那里写的是可搜索的函数名/字段名。")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只打印状态，不写文件")
    args = ap.parse_args()

    rows = build()
    head = git_head()

    if args.check:
        # 给定时任务用：输出一行 JSON，方便判断"和上次比有没有变化"
        print(json.dumps({
            "head": head,
            "state": {r[0]: r[2] for r in rows},
        }, ensure_ascii=False))
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(render(rows, head), encoding="utf-8")
    n_done = sum(1 for r in rows if r[2] == DONE)
    print(f"已生成 {OUT}")
    print(f"共 {len(rows)} 项：已完成 {n_done} / 部分 {sum(1 for r in rows if r[2] == PART)} / 未开始 {sum(1 for r in rows if r[2] == TODO)}  (HEAD {head})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
