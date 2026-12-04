#!/usr/bin/env bash
# 只跑前端静态断言（不跑 Django）。给"我只改了 JS/CSS/模板"的时候用。
#
# 为什么不并进 tools/test.sh 的带参数模式：那会让"我在改后端、要快速反馈"
# 的人被前端红挡住，以为是自己的改动。职责分开更好用。
#
# 用法：tools/check.sh
# 退出码：0 = 全绿；非 0 = 有失败。
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1

NODE_BIN="${NODE_BIN:-node}"
if ! command -v "$NODE_BIN" >/dev/null 2>&1; then
    echo "⛔ 找不到 node（$NODE_BIN）—— 前端断言无法运行。"
    echo "   不许静默跳过：跳过等于把这些守卫关掉而没人知道。"
    exit 1
fi

echo "==== 主题变量校验（daisy_themes.css 结构 + bridge 契约）===="
PY_BIN="${PY_BIN:-.venv/Scripts/python.exe}"
if [ -x "$PY_BIN" ] || command -v "$PY_BIN" >/dev/null 2>&1; then
    "$PY_BIN" tools/gen_daisy_themes.py --check
    theme_rc=$?
    if [ $theme_rc -ne 0 ]; then
        echo "⛔ 主题变量校验失败：某套主题少了变量，或 bridge 引用了不存在的变量。"
        echo "   daisyUI 升级改名会导致这个问题，且页面不报错、只是图形静默不画。"
        exit $theme_rc
    fi
else
    echo "⛔ 找不到 python（$PY_BIN）—— 主题变量校验无法运行。不许静默跳过。"
    exit 1
fi

echo "==== UI token 一致性（作业台 ⇄ 后台共用尺寸）===="
# 为什么这条要进 CI：两个壳物理上必须各写一份 token（后台不加载前台 CSS），
# 于是"同一组数字定义两次、没人比对"就成了默认状态。2026-10-25 首次对账就发现
# 命名与档位都不一致。人记不住，机器记得住。
"$PY_BIN" tools/check_ui_tokens.py --check
if [ $? -ne 0 ]; then
    echo "⛔ UI token 漂了：作业台与后台的 --ui-* 同名不同值。"
    echo "   改值要两边一起改，或先想清楚它是不是真的该共用。"
    exit 1
fi

echo "==== CSS 悬空变量（带 fallback 但源码里没有定义）===="
# 为什么这条要进 CI：--ui-* 权威表由 check_ui_tokens.py 守，但页面里还有
# 一类 var(--x, 兜底值) 绕过它 —— --x 从未定义，页面看着正常，却没人能
# 统一改它（app.css 的 --radius-default 注释管这叫"假统一"）。
# 基线只许降不许升，台账在 tools/check_token_refs.py 的 BASELINE。
"$PY_BIN" tools/check_token_refs.py --check
if [ $? -ne 0 ]; then
    echo "⛔ 出现新的悬空变量引用。权威取值见 docs/ui_spec.md §2，"
    echo "   台账见 tools/check_token_refs.py。不许往 BASELINE 加名字绕过。"
    exit 1
fi

echo "==== CSS token source boundary tests ==== "
"$PY_BIN" tools/test_check_token_refs.py
if [ $? -ne 0 ]; then exit 1; fi

echo "==== 字号 / 圆角刻度（app.css 只许取规范里的档位）===="
# 为什么这条要进 CI：12.5px / 11.5px 这种半档在屏幕上看不出差别（会被亚像素
# 渲染吸附到整数），却让整套排版显得"没规矩"。2026-10-25 一次清掉 100 处，
# 没有守卫的话下一批新增页面一定会再写出半档。
"$PY_BIN" tools/type_scale_audit.py --check
if [ $? -ne 0 ]; then
    echo "⛔ 出现刻度外的字号/圆角。取值见 docs/ui_spec.md §2，"
    echo "   或跑 python tools/snap_type_scale.py 看该吸附到哪一档。"
    exit 1
fi

echo "==== 色彩 token（明暗齐全 + WCAG 对比度）===="
# 为什么这条要进 CI：对比度不能靠"看着还行"。
# 2026-10-26 实测我们的中性徽标是 3.66:1（浅）/ 3.96:1（深），
# 都低于 AA 的 4.5 —— 而肉眼在深色主题下几乎看不出差别。
# 门槛写死在这里：正文/标签 4.5、装饰性 3.0（见 docs/color_spec.md）。
"$PY_BIN" tools/check_color_tokens.py
if [ $? -ne 0 ]; then
  echo "⛔ 色彩 token 不达标：要么明暗缺一半，要么对比度低于门槛。"
  echo "   取值与门槛见 docs/color_spec.md；跑 --dump 看完整对比度表。"
  exit 1
fi

echo "==== 组件动效（只用 token + 全部在 reduced-motion 保护内）===="
# 为什么这条要进 CI：改之前全站有 5 档时长（.12/.15/.16/.2/.3s），
# 同类交互快慢不一，而这种"不对但说不出哪不对"的问题靠眼睛抓不住。
# 同时守住"动效必须在 no-preference 里" —— 否则系统要求减少动效时不会生效。
"$PY_BIN" tools/check_motion.py
if [ $? -ne 0 ]; then
  echo "⛔ 动效不合规：出现裸时长/裸曲线，或有动效写在 reduced-motion 保护之外。"
  echo "   三档时长与两条曲线见 docs/components.md。"
  exit 1
fi

echo "==== 反 AI 味界面（跨色相渐变 / emoji 图标 / 过粗字重）===="
# 前几项守的是"实现纪律"（token、刻度、动效），这一项守的是"设计味"：
# 一个页面可以每一项都合规，却仍然是 AI 生成感 —— 紫到蓝渐变、emoji 当标记、
# 满屏 700 粗标题。2026-11-17 运营分析初版就是同类问题，只是当时靠人眼发现。
# 规则、阈值与豁免见 docs/anti_slop.md（借用 unslop 的检查项，CC BY 4.0，已署名）。
"$PY_BIN" tools/check_anti_slop.py --check
if [ $? -ne 0 ]; then
  echo "⛔ 出现反 AI 味规则违规：跨色相渐变 / 界面 emoji / 后台 700+ 字重。"
  echo "   规则与豁免见 docs/anti_slop.md；跑 --dump 看当前各项计数。"
  exit 1
fi

echo "==== 页面私有类前缀登记（只许降不许升）===="
# "新增页面做着做着就没规范"的刹车：新开一套 .xx-* 词汇必须在
# tools/check_class_prefix.py 的 REGISTERED 里登记，且总数不得超预算。
"$PY_BIN" tools/check_class_prefix.py --check
if [ $? -ne 0 ]; then
    echo "⛔ 出现了未登记的私有前缀，或前缀总数超预算。"
    echo "   先问一句：现有 panel / tbl / badge / stat / modal 是不是真的不够用？"
    echo "   如果是可复用形态，做成共用组件（见 docs/ui_spec.md §3 组件清单），"
    echo "   而不是再造一套页面私有词汇。"
    exit 1
fi

echo "==== 热路径（布局属性过渡棘轮 + setInterval ≥1s + rAF 读布局）===="
# 为什么这条要进 CI：布局属性过渡和 <1s 的 setInterval 都不报错、不白屏，
# 只让大屏/常驻页"有点卡"；后台标签页里 rAF 会自动暂停，setInterval 不会。
# 基线只许降不许升，盲区（具名 rAF 回调、setTimeout 自递归等）见 docs/hot_paths.md。
"$PY_BIN" tools/check_hotpath.py
if [ $? -ne 0 ]; then
    echo "⛔ 热路径不合规：出现新的布局属性过渡、<1s 的 setInterval，或 rAF 回调里读布局。"
    echo "   规则、当前基线与盲区见 docs/hot_paths.md；确需豁免写行内 'hotpath-allow: 理由'。"
    echo "   不许为了让守卫变绿而调低 REGISTERED 基线。"
    exit 1
fi

echo "==== 库位渲染纯函数（ws_slots.js：索引/展开判据/分类/色板/CSS 一致性）===="
# 为什么这条要进 CI：这份文件有几百条断言，而它**从来没被任何门禁执行过**。
#   （不写具体数字：断言条数会变，写进注释就会变成下一个要维护的假数 ——
#     要读当前值看它自己的"[断言条数]"行。）
# 起因：它第 1345 行裸读 `ws_twin3d.js`，那个模块在 155e16c 退役后
# `node static/js/ws_slots.test.js` 直接 ENOENT 崩在 1345 行 —— 后面 700 多行
# 一次都没跑过，而文件还在目录里，看起来像有覆盖。**死测试比没有测试更糟。**
#
# ⚠ 读数方式：本文件会把结论分四栏（通过 / 失败 / 未取证 / 跳过）。
#   「跳过」= 被测对象已退役（如 ws_twin3d.js 的探针契约），**不算通过**；
#   「未取证」= 计划里有、通道还没到（浏览器段的像素实测等），也不计入通过。
#   所以判红绿只看退出码，而"这轮到底验了多少"要看那三行计数 —— 别只看 ✅。
"$NODE_BIN" static/js/ws_slots.test.js
ws_rc=$?
if [ $ws_rc -ne 0 ]; then
    echo "⛔ 库位渲染的纯函数断言有失败（上面是完整失败清单，带 got/want 原始值）。"
    echo "   这份套件守的是：索引往返恒等、9px 展开门槛、4 填充档 + 2 正交布尔、"
    echo "   三类深位不交并、四类分流（未知≠非法）、色板 6 对分离度、CSS⇄JS 色值一致。"
    echo "   改色值/改库几何/改分类判据都会落在这里。判红绿只看退出码；"
    echo "   而「这轮到底验了多少」要看汇总那几行计数（通过/失败/未取证/跳过），别只看 ✅。"
    exit $ws_rc
fi

echo "==== 立库色板不变量（rack_color_invariants：配色/纹理/对比度 + 色值指纹）===="
# 为什么这条要进 CI：它是**色板层唯一的机器守卫**（6 对分离度、未建双向、锁定斜纹逐档、
# 形态不变式、CSS⇄JS 色值、色值指纹）。2026-11-01 之前它**不在任何门禁里** ——
# 结果就是它红了很久没人知道（⑯ 段三条断言停在层数改 5/5/12 之前的口径上）。
# 那次红也顺手证明了一件事：不在门禁里的测试，红了和绿了没有区别。
"$NODE_BIN" static/rack_color_invariants.test.js
rc_ci=$?
if [ $rc_ci -ne 0 ]; then
    echo "⛔ 色板不变量有失败（上面是完整输出，含分段条数与未取证/待数据两栏）。"
    echo "   注意它的三栏口径：未取证 = 验不了（缺通道/样本），待数据 = 没法验（归现场），"
    echo "   两栏都**不计入通过**；判红绿只看退出码。"
    exit $rc_ci
fi

echo "==== 排产甘特（sched_gantt.js 纯函数：刻度/条带/冲突放置）===="
"$NODE_BIN" static/sched_gantt.test.js
rc_gantt=$?
if [ $rc_gantt -ne 0 ]; then
    echo "⛔ 甘特图纯函数断言有失败（时间轴刻度、并行道放置、跨天/跨班边界）。"
    exit $rc_gantt
fi

echo "==== 空间树站点（twin_site.js 纯函数：层级/坐标/汇总）===="
"$NODE_BIN" static/twin_site.test.js
rc_site=$?
if [ $rc_site -ne 0 ]; then
    echo "⛔ 空间树断言有失败（厂区→车间→设备三层聚合口径、坐标归一）。"
    exit $rc_site
fi

echo "==== 孪生分区（twin_zone.js 纯函数：区框/兜底参数/越界）===="
"$NODE_BIN" static/twin_zone.test.js
rc_zone=$?
if [ $rc_zone -ne 0 ]; then
    echo "⛔ 孪生分区断言有失败（区框几何、兜底 levels/cols、越界判据）。"
    exit $rc_zone
fi

echo "==== 探针跳过机制（无真库时必须说清跳过多少条；跳过 ≠ 通过）===="
# 为什么这条进纯静态门禁：check.sh 不连数据库，所以它**跑不了**那个探针的断言。
# 但如果连"没有真库时会怎样"都不验，那条探针就可以被人改成 exit 0 ——
# 于是"这些守卫今天没跑"这件事在输出里彻底消失（和死测试一个性质）。
# 这里只验两件：无 --base-url 时它按**跳过**退出（3），且逐组打出了条数。
"$NODE_BIN" tools/probes/twin-flow-drawer.mjs --self-check-skip
rc_probe=$?
if [ "$rc_probe" -ne 3 ]; then
    echo "⛔ twin-flow-drawer 自检没按跳过退出（exit=$rc_probe，期望 3）。"
    echo "   「跳过」必须与「通过」可区分：否则没人会知道它今天一条都没跑。"
    exit 1
fi
echo "✅ 跳过声明可见（exit 3 = 跳过，不是通过）"

echo "==== 前端依赖边界（无构建链 / 离线可用）===="
# 为什么这条进 CI：ADR-0016 决定不引 UI 框架运行时，前提是"没有构建链 + 全部 vendor"。
# 两条前提坏掉时都不报错 —— 加了 package.json，开发机有依赖照样跑，别人克隆才失败；
# 模板里加一条 CDN <script>，开发机有网看着正常，厂区内网就是"按钮点不动"。
# 这类缺陷只有机器能抓。真要建构建链：先写新 ADR 取代 0016，再改这里。
"$PY_BIN" tools/check_ui_stack.py --check
if [ $? -ne 0 ]; then
    echo "⛔ 前端依赖边界被破坏（见上）。不要靠改脚本绕过，先改 ADR。"
    exit 1
fi

echo "==== 手写表单字段棘轮（只许降不许升）===="
# 为什么这条进 CI：迁移是按页做的（一周搬一页），但"这周搬了 3 页"和"有人顺手
# 又手写了 5 个字段"可以同时成立，总数反而涨回去 —— 只看搬了几页发现不了。
# 基线 198（2026-11-12 冻结）；降了就更新 BASELINE，涨了必须先补渲染器。
"$PY_BIN" tools/check_form_handwritten.py --check
if [ $? -ne 0 ]; then
    echo "⛔ 手写字段数超基线：先补通用渲染器（FIELD_TYPES / .field 分支），再写页面。"
    exit 1
fi

echo "==== 授权变更记录展示检查 ===="
"$NODE_BIN" static/permission_audit.test.js
if [ $? -ne 0 ]; then
    echo "⛔ 授权变更记录展示检查失败"
    exit 1
fi

echo "==== Dictionary action display ===="
"$NODE_BIN" static/dictionary_actions.test.js
if [ $? -ne 0 ]; then
    echo "Dictionary action display failed"
    exit 1
fi

echo "==== Theme settings ===="
"$NODE_BIN" static/js/theme_settings.test.cjs
if [ $? -ne 0 ]; then
    echo "Theme settings failed"
    exit 1
fi

echo "==== Scene theme observer ===="
"$NODE_BIN" static/js/scene_theme.test.cjs
if [ $? -ne 0 ]; then
    echo "Scene theme observer failed"
    exit 1
fi

echo "==== Scene empty version hint ===="
"$NODE_BIN" static/js/scene_editor_empty_hint.test.cjs
if [ $? -ne 0 ]; then
    echo "Scene empty version hint failed"
    exit 1
fi

echo "==== Machine drawer contract ===="
"$NODE_BIN" static/js/machine_drawer_contract.test.cjs
if [ $? -ne 0 ]; then
    echo "Machine drawer contract failed"
    exit 1
fi

echo "==== 图标连字校验（模板写死的 material-symbols 名必须在 vendor 字体里）===="
# 2026-11-21：顶栏 AI 按钮写 spark 未在字体收录，页面显示成 "RK" 乱码，
# 页面不报错、测试不红，只有截图能看出来。这类事故必须机器抓。
"$PY_BIN" tools/check_icon_ligatures.py --check
if [ $? -ne 0 ]; then
    echo "⛔ 有图标名不在 vendor 字体里，会渲染成英文字母（根因见 tools/check_icon_ligatures.py）。"
    exit 1
fi

echo "==== 前端 smoke ===="
"$NODE_BIN" static/smoke.test.js
rc=$?

if [ $rc -eq 0 ]; then
    echo "✅ 前端断言全绿"
else
    echo "⛔ 前端断言有失败（上面是完整输出）"
fi
exit $rc
