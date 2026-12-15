# -*- coding: utf-8 -*-
"""手写表单字段棘轮（2026-11-12）

## 这个脚本数什么

"手写字段" = 模板里**自己写**的字段：一个 `<label>` 包着一个 `<input>` /
`<select>` / `<textarea>`（`type=hidden` 不算，它不可见、不参与排版）。

为什么用这个定义，而不是数 `<input>` 个数：
`<input>` 也会出现在搜索框、工具条、隐藏域里 —— 那些不是"一个字段"，
把它们算进去，数字会随着加一个搜索框就涨一格，很快就没人看了。
"label 包控件"才是字段的形状：有标题、有控件、占一格，**这正是通用渲染器
应该接管的那一格**。

## 为什么是棘轮（只许降不许升）

通用表单渲染器只会画 6 种控件（text / number / date / select / textarea /
checkbox），画不出来的页面就绕开它手写 —— 全站因此有 200 多个手写字段，
同一形状在每个页面各写一遍，改一次只能改一页。

迁移是按页做的（一周搬一页）。如果只看"这周搬了几页"，下周有人手写 5 个新字段
根本不会被发现，总数反而涨回去。所以：**冻结基线，只许降**。
降了就更新这里的 BASELINE（这是唯一被允许的改法）；涨了就是违规，必须先补渲染器。

## 它守不到什么

- 守不到"控件对了但布局还是各写各的"（那要靠 `.form-grid` 与 ui_spec）
- 守不到 Vue/Alpine 之外的方式生成的字段（例如 JS 里拼 HTML 字符串）——
  那一类目前只有渲染器自己在做
- 不会因为"这页字段少"而放过一页：它只看总数，不看页面是否已迁移

## 怎么迁移一页

1. 打开页面，把 `<label class="ai-f"><span>名称</span><input ...></label>`
   换成渲染器画出来的同一种字段（弹窗走 `dlg.fields`，常驻表单走 `.form-grid` + `.field`）
2. 跑 `python tools/check_form_handwritten.py`，数字应当变小
3. 把新数字写回 BASELINE，备注"哪一页迁完了"

用法：
    python tools/check_form_handwritten.py          # 打印每页字段数
    python tools/check_form_handwritten.py --check  # 超过基线就退出码 1（CI 用）
"""
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 文件名 -> 手写字段数。只许调低；调高必须先在 BASELINE_CHANGES 登记原因（见下）。
#: 2026-11-17：base.html 由 27 → 33，原因与字段清单见 BASELINE_CHANGES。
BASELINE = {
    "_scene_editor.html": 81,
    "base.html": 34,
    "_twin_placements.html": 17,
    "_open_runtime_body.html": 11,
    "_twin_config_body.html": 11,
    "_twin_asset_body.html": 10,
    "_open_body.html": 9,
    "_scene_gis.html": 9,
    "_iot_sources.html": 7,
    "_asrs_3d_body.html": 3,
    "_scene_process.html": 1,
    "_wms_grid_body.html": 1,
    # 2026-11-18：批次追溯改为自定义视图（台账 / 成品反查两视图同页）。
    # 7 个都是**筛选条件**，不是业务表单；服务端渲染器只接静态 value/choices，
    # 且本页要"输入成品 → 三层树结果"，不在渲染器能力范围。
    "_lots_body.html": 7,
    # 2026-12-15：TOC 大屏的**车间筛选条**，不是表单字段（理由见 BASELINE_CHANGES）。
    "_production_screen_body.html": 1,
}

#: 基线**上调**审计台账（2026-11-17 起）。
#: 2026-11-12 冻结基线后，同事新增「产品版本 / 生产方案」功能（4b209e77 等），
#: 内联表单净增 6 个字段 → 27 变 33。这些字段带 Alpine x-model / x-for /
#: 联动 disabled，服务端 `{% field %}` 渲染器（只接静态 value/choices）接不住，
#: 不是"绕开渲染器偷懒"。台账把这次上调写死并每次自检，下一格增长仍判红。
BASELINE_CHANGES = [
    {
        "date": "2026-11-17",
        "file": "base.html",
        "from": 27,
        "to": 33,
        "why": "产品版本与生产方案内联草稿表单新增七个 Alpine 动态字段，服务端渲染器不支持 x-model 与动态选项，非绕开渲染器",
        "anchors": ["prodDetail.versions.version", "prodDetail.versions.specification",
                    "prodDetail.versions.planCode", "prodDetail.versions.planName",
                    "prodDetail.versions.bom", "prodDetail.versions.route",
                    "pdSelectRevision($event.target.value)"],
    },
    {
        "date": "2026-11-18",
        "file": "_lots_body.html",
        "from": 0,
        "to": 7,
        "why": "批次追溯页改为自定义视图（台账/成品反查两视图共一入口），七个控件全是筛选条件：分类/状态/有效期/COA/关键词/成品编码/成品批次。服务端渲染器只接静态 value+choices，且本页要按输入渲染三层树结果，不在其能力范围；不是把表单页绕开渲染器",
        "anchors": ["fCategory", "fStatus", "fExpiring", "fCoa", "fKw",
                    "tProduct", "tLot"],
    },
    {
        "date": "2026-11-20",
        "file": "base.html",
        "from": 33,
        "to": 34,
        "why": "生产方案草稿表单加「生产基地」下拉（用户确认基地是真需求）。选项由 choices.sites 动态下发、绑定 prodDetail.versions.plant，服务端渲染器只接静态 choices，接不住 Alpine 的 x-for 动态列表；与同表其余 6 个方案字段同属一层，不是绕开渲染器",
        "anchors": ["prodDetail.versions.plant", "choices.sites"],
    },
    {
        "date": "2026-11-25",
        "file": "_scene_editor.html",
        "from": 68,
        "to": 81,  # 2026-12-14 场景参数切换到通用字段，手写数净减 3。
        "why": "新增「工艺逻辑」场景级配置弹窗（台账/报警阈值/联锁规则/仿真时钟共16个字段）。全部是动态配置：设备下拉由 /mdm/machines/all/ 运行时填充、台账与规则列表由 scene_logic_ui.js 按 document.logic 逐行渲染、阈值四级须做 LL<L<H<HH 前端校验、仿真倍率须在 1~10000 内。服务端渲染器只接静态 value/choices，接不住动态下拉与动态行；这是配置面板不是业务录入表单，与同页既有的状态规则字段同构",
        "anchors": ["seLogicMachine", "seLogicTag", "seLogicAlarmRef", "seLogicLL",
                    "seLogicRuleRef", "seLogicRuleOp", "seLogicRuleValue", "seLogicRuleAction",
                    "seLogicSimEnabled", "seLogicSimSpeed"],
    },
    {
        "date": "2026-12-15",
        "file": "_production_screen_body.html",
        "from": 0,
        "to": 1,
        "why": "TOC 大屏新增六区结构，唯一筛选是**车间筛选条**，不是表单字段：选项由 Alpine x-for 按 meta.scope.workshops 动态下发、绑定 workshop 并触发 reload，服务端渲染器只接静态 value/choices，接不住；不属渲染器能力范围，不是把表单页绕开渲染器。⚠ 本条登记的是 `<label class=field>` 写法（与组件库筛选栏示例一致）；曾用 `<div class=field>` 规避本棘轮，那会让这一格永远不进台账 —— 实测登记 1 而实测 0 会判红，故改回 label 并如实登记",
        "anchors": ['x-model="workshop"', "workshopOptions"],
    },
]

#: 渲染器本身不是"手写字段" —— 它恰恰是这 198 个字段要搬进去的那个实现。
#: 把它算进去，等于"每建一个渲染器就多一个手写字段"，数字永远不会归零。
#:
#: 2026-11-20 加入 components_demo.html：
#:   组件库页 /app/components/ 的字段是**示例**，不是业务表单 —— 它的全部内容
#:   就是"把 .field / .form-grid 的正确写法摆出来给人抄"。把它算成"绕过渲染器
#:   手写字段"，等于要求"文档页也不许出现它要教人写的东西"。
#:   数量固定（页头/筛选栏/表单三节共 6 个），不会随业务增长。
EXCLUDE = {"_field.html", "components_demo.html"}

#: `<label ...> ... </label>`，跨行，非贪婪
_LABEL = re.compile(r"<label\b[^>]*>(.*?)</label>", re.S | re.I)
#: 字段控件；hidden 不算（不可见、不占排版）
_CONTROL = re.compile(r"<(input|select|textarea)\b([^>]*)>", re.I)
_HIDDEN = re.compile(r"type\s*=\s*[\"']?hidden", re.I)


def count_in(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    n = 0
    for m in _LABEL.finditer(text):
        for c in _CONTROL.finditer(m.group(1)):
            if c.group(1).lower() == "input" and _HIDDEN.search(c.group(2)):
                continue
            n += 1
            break          # 一个 label 里多个控件仍只算一个字段
    return n


def scan():
    root = os.path.join(BASE, "templates")
    out = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in sorted(filenames):
            if not fn.endswith((".html", ".htm")) or fn in EXCLUDE:
                continue
            n = count_in(os.path.join(dirpath, fn))
            if n:
                out[fn] = n
    return out


def check_ledger(now):
    """审计台账自检。台账不是免责金牌 —— 任何一条不成立都判红。

    查五件事：
      ① 原因 ≥10 字（防止写"改了"这种等于没写的理由）；
      ② 每个文件**最后一条**登记记录的 to 必须等于当前 BASELINE[file]
         （防止台账与基线各说各话）。注意是"最后一条"而不是"每一条"：
         同一文件二次上调时，旧记录的 to 是历史值（如 27→33），
         与当前基线（34）天然不等 —— 要求每一条都相等等于禁止二次上调，
         那会逼人改写历史记录，审计链就断了。
      ③ to > from（不许借台账偷偷降基线再涨回来）；
      ④ 登记的锚点字段仍能找到（字段被迁走后要下调台账）；
      ⑤ 实测不低于 to（低于说明字段已搬走，基线该降）。
    """
    problems = []
    # 每个文件的最后一条登记（按列表顺序）才与当前基线比对。
    last_by_file = {}
    for entry in BASELINE_CHANGES:
        last_by_file[entry.get("file", "")] = entry.get("to")
    for entry in BASELINE_CHANGES:
        fn = entry.get("file", "")
        why = entry.get("why", "")
        old, new = entry.get("from"), entry.get("to")
        if not isinstance(why, str) or len(why.strip()) < 10:
            problems.append("%s：上调原因 <10 字" % fn)
        if not isinstance(old, int) or not isinstance(new, int) or new <= old:
            problems.append("%s：from/to 非法（要求 to > from）" % fn)
            continue
        if last_by_file.get(fn) != BASELINE.get(fn):
            problems.append("%s：台账最后一条 to=%s 与基线 %s 不一致" %
                            (fn, last_by_file.get(fn), BASELINE.get(fn)))
        elif BASELINE.get(fn) != new:
            # 非最后一条：只校验"不高于最终基线"，历史值允许低于它
            if new > BASELINE.get(fn):
                problems.append("%s：历史记录 to=%d 高于当前基线 %s" %
                                (fn, new, BASELINE.get(fn)))
        path = None
        for dirpath, _dirs, files in os.walk(os.path.join(BASE, "templates")):
            if fn in files:
                path = os.path.join(dirpath, fn)
                break
        if path is None:
            problems.append("%s：台账指向的模板不存在" % fn)
            continue
        text = open(path, encoding="utf-8", errors="replace").read()
        missing = [a for a in entry.get("anchors", []) if a not in text]
        if missing:
            problems.append("%s：锚点已消失（请下调台账）%s" % (fn, ", ".join(missing)))
        if fn in now and now[fn] < new:
            problems.append("%s：实测 %d 已低于台账 to=%d，请下调基线与台账" %
                            (fn, now[fn], new))
    return problems


def main(argv):
    strict = "--check" in argv
    now = scan()
    total_now = sum(now.values())
    total_base = sum(BASELINE.values())

    ledger_problems = check_ledger(now)
    if ledger_problems:
        print("⛔ 基线审计台账自检失败：")
        for p in ledger_problems:
            print("   " + p)
        return 1

    print("手写表单字段（label 包控件）：%d 个，基线 %d" % (total_now, total_base))
    if BASELINE_CHANGES:
        print("基线审计台账 %d 条（最近：%s，%d→%d，原因 %d 字）" %
              (len(BASELINE_CHANGES), BASELINE_CHANGES[-1]["file"],
               BASELINE_CHANGES[-1]["from"], BASELINE_CHANGES[-1]["to"],
               len(BASELINE_CHANGES[-1]["why"].strip())))
    rows = []
    for fn in sorted(set(now) | set(BASELINE)):
        cur, base = now.get(fn, 0), BASELINE.get(fn, 0)
        if cur != base:
            rows.append((fn, base, cur))
    if rows:
        for fn, base, cur in rows:
            flag = "↑ 涨了" if cur > base else "↓ 降了"
            print("  %-30s 基线 %3d → 实测 %3d  %s" % (fn, base, cur, flag))
        kept = [r for r in rows if r[2] > r[1]]
        if kept:
            print("\n⛔ 有页面的手写字段增加了：")
            for fn, base, cur in kept:
                print("   %s：%d → %d（多 %d 个）" % (fn, base, cur, cur - base))
            print("   正确做法是**先补通用渲染器**（FIELD_TYPES / .field 的控件分支），")
            print("   再在页面里声明字段；绕过去手写的那一处，就是下次'这页为什么不一样'的答案。")
            return 1
        print("\n⚠ 数字降了但没有更新基线。降下来的数字要写回 BASELINE，")
        print("   否则下次它可以悄悄涨回去而不被发现。")
        return 1

    if not strict:
        print("\n✅ 与基线一致")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
