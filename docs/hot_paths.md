# 热路径与渲染规则（可执行版，2026-10-29）

> 本文回答一个问题：**哪些代码每帧都在跑，它们允许做什么、不允许做什么，以及机器能守到哪一步。**
> 判据优先级：本文 = `tools/check_hotpath.py` 的编码口径；两处冲突时以脚本为准，并同步改本文。
> 真浏览器里的帧率、强制布局次数、GPU draw call 不归本文管，归 `tools/probes/`（见文末）。

## 0. 什么算"热路径"

满足任一条件就算热路径，下面 12 条规则对它生效：

- **逐帧**：`requestAnimationFrame` 回调，或 canvas/WebGL 的每帧 `render()`；
- **高频定时**：`setInterval`、自递归 `setTimeout`（含 1 秒级的时钟/轮询）；
- **高频事件流**：`pointermove`、`scroll`、SSE 推送（一批事件可能在 2 秒内来好几条）。

一次性的事件回调（点击、`change`、打开面板）不算热路径 —— 那里读几次布局没问题，规则只管"每帧/每秒"。

## 0.1 本文的读数口径（照 `AGENTS.md` 五件套的精神）

性能类读数同样不能只写一个数。本文所有计数都是**源码计数**，不是几何 px 读数：

| 项 | 值 |
|---|---|
| 谁量的 | `tools/check_hotpath.py`（本工作区脚本，非人工目测） |
| 怎么量的 | `transition`/`@keyframes` 里布局属性出现次数；`setInterval` 字面量延迟；rAF 实参源码 300 字符窗口 |
| 范围 | `static/css/*.css` 26 个 + `static/mes_theme.css`；`static/js/*.js` 51 个 |
| 何时量的 | 2026-10-29，工作区含并行开发未提交改动（`app.js`/`base.html`/`pm/*` 等） |
| 当时基线 | `app.css` 5、`wms_screen.css` 1；`setInterval` 共 14 处（12 字面量 + 2 变量），无 <1000ms；rAF 27 处、检查 C 0 命中 |

⚠ 这些数字**不能**套到渲染尺寸上：`AGENTS.md` 说的"有池/首中末位/pitch/pad"是几何读数的五件套，本文的数字是"代码里出现了几次"，两者口径不同。

---

## 1. 规则（12 条）

**R1（canvas 逐帧 ≠ DOM 逐帧）** canvas/WebGL 允许每帧重绘；DOM 元素不许每帧改样式，只允许 CSS transition 动 `transform`/`opacity`。
- 为什么：canvas 每帧重绘只是覆盖像素，不产生布局；DOM 样式逐帧变化会把 样式→布局→绘制 整条流水线每帧重跑一遍，大屏 7×24 下帧率不可预测，且"不报错、只是卡"。
- 证据（允许的正例）：`static/js/component_behaviors.js:5`（rAF → `render()` 画 WebGL）、`static/js/scene_editor.js:44-49`（rAF 合并渲染，空闲时 0 个挂起帧）；反例（历史 DOM 布局过渡）：`static/css/app.css:2568`、`static/css/wms_screen.css:357`。

**R2（rAF 会自己停，setInterval 不会）** 逐帧用 `requestAnimationFrame`；用 `setInterval`/自递归 `setTimeout` 的地方必须自己判 `document.hidden`（或走 SSE + 显式 stop），因为浏览器只自动暂停后台标签页的 rAF。
- 为什么：大屏机常开好几个标签页，切走的页面里 rAF 被浏览器暂停，`setInterval` 照跑 —— 不判 hidden 就是"看不见的页面在 1 秒一次打接口/重画"。
- 证据：rAF 自带 hidden 守卫 `static/js/component_behaviors.js:5,21`、`static/js/twin_model_detail.js:31,66`、`static/js/twin_workbench.js:361`；`setInterval` 侧守卫 `static/js/twin_workbench.js:398`（`document.hidden || !root.isConnected`）、`static/js/wms_screen.js:1306-1314`（visibilitychange 停/启轮询）、`static/js/twin.js:2874-2878`（隐藏时清 timer + 停时钟 + 关 SSE）。

**R3（高频循环禁止读布局）** rAF/高频事件回调里禁止读 `getBoundingClientRect` / `getComputedStyle` / `offset*` / `client*` / `scroll*` / `scrollHeight`；必须"先读完、再统一写"，不允许读-写-读交替。
- 为什么：布局读取会强制浏览器立刻结算布局（forced synchronous layout）。在一个循环里读一次，前面所有待处理的样式写入都得先结算，帧预算直接爆掉。
- 证据（合规正例）：`static/js/twin_topology.js:468-473` 用"按字符估宽"代替 `getComputedTextLength()`，注释写明"200 个节点会触发 200 次强制同步布局"；已修反例（2026-10-29）：`static/js/wms_screen.js:786-916` 原来每帧读 `scrollHeight/clientHeight/scrollTop`，现在缓存 `maxY/shownTop`、只在内容/接管/尺寸事件里重读（见 §3）。

**R4（高频循环禁止重建 DOM）** 高频路径里禁止 `innerHTML` 全量重写或批量建节点；内容没变就不写 DOM，变了的只更新缓存过的文本节点。
- 为什么：`innerHTML` 会把子树全部销毁重建，事件监听、滚动位置、焦点一起丢；量大的时候一帧建几百个节点，比任何布局读写都贵。
- 证据（合规正例）：`static/js/wms_screen.js:1008-1048`（先比字符串，相同则只确保滚动还在跑，不重写 DOM）、`static/js/twin_workbench.js:336`（`if($('versions').innerHTML!==versionHtml)`）、`static/js/scene_process.js:2289-2291`（图层列表整块 `innerHTML` 重画，所以监听必须委托在容器上）。

**R5（高频循环禁止改会触发重排的属性）** 禁止逐帧改 `width/height/top/left/right/bottom/margin/padding/font-size/line-height/flex-basis/grid-template*`；允许 `transform`/`opacity`、canvas 重绘、缓存后的 `textContent` 更新。
- 为什么：前者每一帧都让布局失效；后者走合成层（`transform`/`opacity`）或纯像素（canvas）或纯文本（`textContent`），不触发布局。
- 证据（允许项）：`transform` 过渡 `static/css/ui_components.css:133`、`:364` 的弹窗/抽屉动效；缓存文本 `static/js/wms_screen.js:1012`（只改条数标签）；历史违规项就 5 处，见 §2 检查 A 基线。

**R6（CSS 布局属性过渡只许减）** `transition`/`@keyframes` 里出现布局属性的次数按文件登记基线，只许降不许升；新文件/新位置出现即红。
- 为什么：这类过渡不报错、不白屏，只是让"侧栏收起/进度条"这类动作每帧重排；靠人评审记不住，只能机器棘轮。
- 证据：基线 `static/css/app.css` 4 条声明 / 5 个布局属性（`:529` `left`、`:761` `width`、`:1174` `left`、`:2568` `width+flex-basis`）、`static/css/wms_screen.css` 1 条 / 1 个属性（`:357` `width`）。`app.css` 的 18 条 `transition` 里只有 4 条命中布局，其余动的是背景/颜色/transform；全仓命中的只有这两个文件。

**R7（数据轮询 ≥5 秒，或走 SSE）** 常驻页面/大屏的数据刷新只能是 SSE 推送，或 ≥5 秒的轮询；SSE 断线必须退回原来的轮询，重连按退避。
- 为什么：30 秒一次是"人工动作以分钟计"的业务下限；再用更快的轮询，除了把接口打热没有任何收益。SSE 不可用时必须能退回轮询，否则"推送一挂 → 屏永远停在旧值"，而且没有征兆。
- 证据：SSE + 退避 `static/js/realtime.js:116-125`（5→10→20→40→60s 封顶，`onopen` 重置）、`:107-113`（`onerror` 关连接再退避）；5 分钟兜底 `static/js/wms_screen.js:26-30,1191-1223`、`static/js/production_screen.js:23-26,498-522`、`static/js/twin.js:2637-2656`。现存 <5 秒的轮询是例外，登记在 §4 热点清单里（`scene_editor.js:413` 2500 / `twin_workbench.js:398` 4000 / `iot_sources.js:30` 2000），新增一律拒绝。

**R8（主题切换只在事件里重绘）** 主题变更只由"按钮点击"或 `MutationObserver` 触发一次重绘；不许在循环里逐帧比较主题、更不许轮询主题。
- 为什么：主题是低频事件，做成事件后常驻循环里就没有"每次都要算一下主题变没变"的成本；ECharts/canvas 的颜色是初始化时读一次就固化的，不重绘会"外壳变了、图还是旧色"。
- 证据：`static/js/wms_screen.js:118-154`（`applyTheme` 重画趋势/热力/2.5D，`toggleTheme` 只在该事件里调）、`static/js/scene_process.js:2318-2329`（MutationObserver → 一次 rAF 重画 SVG）、`static/js/scene_editor.js:214`、`static/js/app.js:4398-4402`（`data-theme` 观察重绘图表）、`static/js/twin.js:2910-2916`。

**R9（每个常驻循环都要有停止开关）** 任何常驻 rAF/定时器都必须能被显式停掉，并在 SPA 卸载 / 页面隐藏 / 元素断开时调用。
- 为什么：SPA 切页不刷新文档，不停就是"进一次多一个循环"；本项目的老坑是"十个 RAF 一起跑/十个定时器一起打接口"，表现是越用越卡。
- 证据：`static/js/twin_topology.js:519-546`（全局 rAF 闸门 + 补跑）、`:1075/:1086/:1153`（开/关/卸载恢复）；`static/js/wms_screen.js:1409-1421`（unmount 停轮询/SSE/自动滚动/3D）、`static/js/production_screen.js:470-473,493-496,524`、`static/js/component_behaviors.js:23`（dispose cancel）、`static/js/twin_workbench.js:401`、`static/js/warehouse_scene.js:77`。

**R10（有界重试必须真自停）** 等待型轮询（等库、等容器、等编译、等采集任务）必须写上限并自动停止，不许变成事实上的常驻循环。
- 为什么：这类"等到了就停"的写法一旦漏了上限，就会在失败路径上永远跑；有界重试是允许的低频 `setTimeout`，但它必须能证明自己会停。
- 证据：`static/js/app.js:3432-3441`（12 × 200ms ≈ 2.4s）、`static/js/app.js:7281-7291`（`waitLib(ms)` 到点就 resolve）、`static/js/open.js:1742-1750`（20 次 ×1s 后 `clearInterval` 自停）、`static/js/wms_screen.js:1318-1336`（3D 升级 20 × 300ms，成功/失败都停）、`static/js/twin_workbench.js:259-286`（编译等待 300/900ms，`QUEUE_GIVE_UP_MS` 封顶、`seq` 变化即放弃）。

**R11（尺寸/主题变化用观察者 + 防抖）** 容器尺寸、主题、DOM 结构变化用 `ResizeObserver`/`MutationObserver` 响应，窗口 `resize` 要防抖；不许在循环里轮询尺寸。
- 为什么：`resize` 事件在拖动窗口时每帧都来，直接重排 canvas 会把拖动拖成幻灯片；观察者只在真变化时回调，配合 100~200ms 防抖就够。
- 证据：`static/js/wms_screen.js:1338-1355`（ResizeObserver + 120ms 防抖，`resize` 监听只挂一次）、`static/js/twin_model_detail.js:25`、`static/js/twin.js:2888-2895`（120ms 防抖）、`static/js/app.js:4411-4414`（rAF 合并图表 resize）、`static/js/warehouse_scene.js:60`（ResizeObserver）。

**R12（性能读数必须带口径，不许把"推断"写成"实测"）** 本文/注释里每个性能结论都要写清"谁量的、怎么量的、数据规模、什么环境、当时版本"；只解释得通、没量过的成因，标"推断/待查"，不许当事实外推。
- 为什么：`AGENTS.md:48-66` 的教训是"先编一个说得通的理由"导致连续改错；性能读数同样会被后来人套到不同的数据规模/页面上，然后得出"当年错了/现在坏了"。
- 证据：`AGENTS.md:48-66`（五件套与"不要为了注释好看而假设成因"）；本文 §0.1 与 §4 的"实测/推断"列；反例警示 `static/js/wms_screen.js:789-793`（浮点 scrollTop 是"实测踩到整像素舍入"才这么写的，不是猜的）。

---

## 2. 机器现在守什么（`tools/check_hotpath.py`，已进 `tools/check.sh`）

| 检查 | 扫什么 | 判据 | 当前状态（2026-10-29 实测） |
|---|---|---|---|
| **A** | `static/css/*.css` + `static/mes_theme.css` | `transition`/`transition-property` 值里每个布局属性记 1；`@keyframes` 体内每个布局属性声明记 1；按文件基线棘轮 | 基线 `app.css` 5、`wms_screen.css` 1；其余 25 个文件 0；绿 |
| **B** | `static/js/*.js` | `setInterval` **字面量**延迟 < 1000ms 判红；行内 `hotpath-allow: 理由` 豁免并打印 | 14 处调用：12 处字面量最小 1000ms、2 处变量延迟；绿 |
| **C** | `static/js/*.js` | `requestAnimationFrame(...)` 实参源码前 300 字符出现 `getBoundingClientRect`/`getComputedStyle`/`innerHTML` 判红 | 27 处 rAF，0 命中；已实现（不误报） |

基线写法（`tools/check_hotpath.py` 顶部 `REGISTERED`）：每行 = `文件 → (次数, 为什么允许留着)`。**只许降不许升**；降了脚本会提示同步下调基线；未登记文件出现 1 次即红。新代码要写布局属性过渡，先回答"为什么不能用 transform/opacity"，再登记 —— 不要为了让守卫变绿而把基线调小。

### 2.1 它守不到什么（**盲区，不是全覆盖**）

1. **具名 rAF 回调的函数体**：`requestAnimationFrame(autoScrollTick)` 只看到标识符，看不到函数体 —— 检查 C 抓不到。§3 那两处已修，但这条盲区仍在：**新代码若在具名 rAF 回调里每帧读布局，机器不会红**，只能靠规则评审 + §5 的浏览器自证（本轮用 Playwright 补位验证，见 §3/§5）。
2. **`setTimeout` 自递归**：无上限的自递归循环机器拦不住（有界的 R10 写法是允许的，机器无法区分"这个 tick 会不会停"）。
3. **变量延迟的 `setInterval`**：`ms || POLL_MS` 静态判不出来，脚本只列在"无法静态判定"里；**1~5 秒的轮询机器只列表、不判红**（5 秒门槛靠评审 + §4 清单）。
4. **JS 里逐帧写样式**：`el.style.width = ...`、内联 `transition`、模板里的 `<style>` 都不在检查 A 范围内。
5. **`transition: all`**：没有字面量布局属性，检查 A 查不到（当前仓库 0 处，别新增）。
6. **真实性能**：帧率、forced synchronous layout 次数、GPU draw call、显存 —— 只有真浏览器探针能量；本守卫是源码文本级，不能替代 `tools/probes/`。
7. **新增 1000~5000ms 轮询**：机器不判红（只列清单），必须靠 R7 评审。

---

## 3. 已修（2026-10-29，task-11；浏览器自证见 §5）

> 上一版这里列了两条"只报告、未修改"的真缺陷。task-11 已修，两条都改在 `static/js/wms_screen.js`，
> 速度/停顿语义未动（`SPD 26` / `1200` / `1500` / `800` 常量与分支原样），只改"什么时候读布局"。

1. **`wms_screen.js` 自动滚动每帧读布局 → 已修（缓存 + 事件驱动重读）**
   - 修法：`autoScroll` 增加 `maxY / shownTop / measure` 缓存（`:786-809`）；`autoScrollMeasure()`（`:818-830`）是唯一的布局读点，一帧最多执行一次；`autoScrollInvalidate()`（`:813-815`）只在**内容变更 / 用户接管 / 容器尺寸变化**时置脏。每帧只剩写 `scrollTop`（`:902-913`），写前不再读回来。
   - 事件来源：内容变更 `renderRecent` → `autoScrollRestart`（`:994-1006`）与列表清空（`:1014-1020`）；用户接管 scroll 监听 + 悬停/滚轮/触摸让位（`:926-953`，`autoScrollYield` 里也置脏）；尺寸变化 ResizeObserver + window resize + fullscreenchange + `fonts:ready`（`:945-959`）。
   - 行为保持：时间差推进、整像素写回、用户接管以真实 `scrollTop` 重建 `pos`、内容变更回顶部重滚（`restarts`）、reduced-motion 不滚 —— 全部保留。
   - 浏览器自证：1 秒内 `scrollHeight/clientHeight` 读取 **0 次（旧代码 60 次/秒）**；`measures` 不随帧增长；滚动速度/接管/回到顶部 17/17 通过。
2. **`wms_screen.js` 时钟定时器不随卸载停止 → 已修（unmount 清理）**
   - 修法：`unmount()`（`:1494-1500`）里 `clearInterval(window.__wsClockTimer)` 并置 `null`；`mount()` 仍用 `if (!window.__wsClockTimer)` 保证只建一个（`:1480-1481`），所以"重复 mount 不叠加、离开即归零"两者同时成立。
   - 浏览器自证：mount 后存活 1s 定时器恰 1 个；unmount 后 0 个；连续两轮 mount/unmount 均不叠加（旧代码每轮 unmount 后仍剩 1 个）。
3. **历史 CSS 布局过渡 5 个属性**（见 R6 证据）：保留是产品取舍（侧栏收起、进度条、占用率条），已登记棘轮；不新增、随重构减少。

> **仍存在的盲区**（不是"已全覆盖"）：机器守卫仍看不到具名 rAF 回调里的布局读（所以要靠 §5 的浏览器自证 + 评审）；`autoScrollMeasure` 的读点虽然少了，但**只要有人以后再把它挪回 tick 内**，检查 A/B/C 都不会红 —— 回归只能靠浏览器自证里"1 秒内 scrollHeight 读取次数"那一条。

---

## 4. 当前热点清单（文件 / 循环 / 现有守卫 / 判定 / 实测或推断）

"实测"= 本轮读过源码/脚本扫过的事实；"推断"= 由代码结构推性能影响、本轮没有在真浏览器里量。

| 文件:行 | 循环 | 现有守卫 | 判定 | 实测/推断 |
|---|---|---|---|---|
| `static/js/realtime.js:116-125` | `setTimeout` 退避重连（非周期） | `onopen` 重置退避、60s 封顶、`close()` 清 timer（`:130-134`） | 合规 | 实测 |
| `static/js/component_behaviors.js:5-23` | rAF → WebGL | `document.hidden` + `spinning` 门控（`:5/:21`）、`dispose` cancel（`:23`） | 合规（canvas 逐帧允许） | 实测 |
| `static/js/twin_model_detail.js:31,66,97` | rAF → WebGL；`setInterval` 5000 | rAF 判 `disposed/document.hidden`；`refresh()` 兜底判 hidden + `root.isConnected`（`:69`）；`cleanup` 清 timer/frame（`:18`） | 合规 | 实测 |
| `static/js/twin_workbench.js:286,359-361,397-398` | 有界编译等待 300/900ms；rAF → WebGL；`setInterval` 4000 | `document.hidden`+`isConnected`（`:398`）、`dispose` 清 timer/cancel rAF（`:401`）、编译等待有 `QUEUE_GIVE_UP_MS` 封顶 | 例外：4s 轮询低于 R7 的 5s（编译进度/实时值场景，已登记） | 实测 |
| `static/js/twin_topology.js:514-546` | 全局 rAF 闸门（暂停时暂存回调） | 暂存队列不丢（`:506-512`）、`resumeRenderLoop` 补跑（`:537-546`）、开/关/卸载调用（`:1075/:1086/:1153`） | 合规 | 实测 |
| `static/js/twin.js:2530-2536,2637-2656,2698-2717,2874-2895` | rAF 合并 2.5D 重绘；单一网络定时器 30s/5min/退避；1s 时钟；resize 防抖 | 隐藏时 `clearTimer()+stopClock()+stopRealtime()`（`:2874-2878`）、`pagehide` 全清（`:2880-2885`）、resize 120ms 防抖 | 合规（时钟是纯显示定时器，例外允许） | 实测 |
| `static/js/wms_screen.js:786-916` | rAF 自动滚动 | 缓存 `maxY/shownTop` + 按事件重读（内容变更/用户接管/ResizeObserver/resize/全屏/字体）；悬停/聚焦/触摸/滚轮让位、reduced-motion 不滚、unmount 停 | 合规（2026-10-29 修复：每帧只写 `scrollTop`，写前不读回） | 实测（浏览器自证：1 秒内 `scrollHeight` 读 0 次；旧代码 60 次/秒） |
| `static/js/wms_screen.js:1258-1314` | `setInterval` 30s / SSE 5min | `document.hidden` 不刷（`:1275`）、visibilitychange 停/启（`:1306-1314`）、unmount 清（`:1490-1491`） | 合规 | 实测 |
| `static/js/wms_screen.js:1480-1481,1497-1500` | `setInterval` 1000 时钟 | `if (!window.__wsClockTimer)` 只建一个；**unmount `clearInterval` + 置 null** | 合规（2026-10-29 修复） | 实测（浏览器自证：unmount 后 0 个 1s 定时器） |
| `static/js/wms_screen.js:1008-1048` | 轮询/推送路径里的列表重写 | 字符串比对相同则不重写 DOM（`:1043-1046`）；列表清空时置脏重读 maxY（`:1018`） | 合规 | 实测 |
| `static/js/wms_screen.js:1340-1362,1414-1430` | 事件驱动的 canvas 重画 | 量容器尺寸（`:1359`）、ResizeObserver 120ms 防抖、只挂一次监听 | 合规 | 实测 |
| `static/js/production_screen.js:470-473,478-522` | `setInterval` 30s / SSE 5min | visibilitychange 停/启、unmount=stop、推送回调判 hidden（`:503`）、节流 2s（`:505`） | 合规 | 实测 |
| `static/js/scene_editor.js:44-49,214,413` | rAF 合并渲染；主题 MutationObserver；`setInterval` 2500 预览 | rAF 空闲 0 挂起；`liveMode` 早退（`:412`）；`dispose` 清 interval/cancel rAF（`:504`） | 例外：2.5s 轮询低于 R7 的 5s（编辑器运行预览，已登记） | 实测 |
| `static/js/scene_process.js:2253-2256,2318-2329` | 重排 rAF + 220ms 兜底；主题 MutationObserver | `disposed` 判（`:2256`）；重排不是周期循环；主题只事件重画 | 合规 | 实测 |
| `static/js/open.js:553,1737-1750` | 1s 时钟；30s 刷新；20×1s 有界守卫 | `alive()` 判（`:1738/:1747`）；守卫 20 次后自停（`:1748`） | 合规（时钟例外、有界重试） | 实测 |
| `static/js/iot_sources.js:29-30,37` | `setInterval` 2000 任务跟踪 | `root.isConnected` 判、任务结束 `clearInterval`（`:29`）、卸载 observer 清（`:37`） | 例外：2s 轮询低于 R7 的 5s（采集任务跟踪，已登记） | 实测 |
| `static/js/warehouse_scene.js:33,53,76` | 15s 选项刷新；5s 运行时刷新 | `document.hidden`/`host.hidden` 判（`:33/:53`）、`dispose` 清两个 timer（`:77`） | 合规（5s 正好达标） | 实测 |
| `static/js/app.js:3432-3441,4398-4414,7281-7291` | 12×200ms 有界重试；主题观察；rAF 合并 resize | 有界自停；MutationObserver 事件驱动；rAF 合并 | 合规 | 实测 |
| `static/css/app.css:529,761,1174,2568`、`static/css/wms_screen.css:357` | 布局属性 CSS 过渡（非 JS 循环） | `REGISTERED` 棘轮（检查 A） | **历史遗留、不合规但冻结**：只许减 | 实测 |

---

## 5. 验证命令

```bash
# 单一守卫（秒级）：基线、setInterval、rAF 窗口
.venv\Scripts\python.exe tools/check_hotpath.py

# 全量前端守卫（含 smoke 3622 条，几十秒）
bash tools/check.sh
```

- 退出码：`0` 绿 / `1` 红。红了不要改阈值，按提示处理：布局属性过渡 → 先想能不能用 `transform`/`opacity`；`setInterval` → 改 SSE 或提到 ≥5s（或写 `hotpath-allow: 理由`）；rAF 读布局 → 挪到事件里或缓存。
- **Windows/Git Bash 编码**：本机 `bash` 下 Python 管道输出是 cp936，既有脚本打印 `✓`/`✅` 会 `UnicodeEncodeError`（与本守卫无关，第一关就崩）。用 `PYTHONUTF8=1 bash tools/check.sh` 即可；CI/Linux 的 UTF-8 环境不需要。
- **真浏览器渲染**（帧率、强制布局、draw call、暂停行为）：不归本文，归 `tools/probes/`；改了拓扑 rAF 闸门、泳道、GIS 图层按 `AGENTS.md` 的要求跑一次探针。
- 变异自证（本轮已做）：把 `REGISTERED['static/css/app.css']` 从 5 调到 4 → 红；临时加 `setInterval(function(){},200)` → 红；还原后回绿。两次红的原因分别就是"基线涨 1"和"延迟 200ms < 1000ms"，不是别的检查项连带变红。
