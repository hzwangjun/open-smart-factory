# 组件库规范（v1，2026-10-26）

> 借鉴 Ant Design 的[动效](https://ant.design/docs/spec/motion-cn/)与[按钮](https://ant.design/docs/spec/buttons-cn/)规范，
> 但**不引运行时**（无构建链、离线部署，改造成本 95 人天，见 `docs/ui_spec.md` §7）。
> 本文只回答：每个组件的**状态**怎么配色、**动效**怎么给、哪些动效我们**故意不做**。

## 0. 三个文件的分工（先认清，不然会改错地方）

| 文件 | 管什么 | 不许做什么 |
|---|---|---|
| `app.css` | 组件**结构与基础外观**（形状、间距、默认色） | 新增动效（历史遗留 18 处已在逐步收编） |
| `open_shared.css` | **尺寸 token**（`--ui-fs-*`/`--ui-radius-*`/`--ui-sp-*`）+ **色彩地基**（`--ui-fg-*`/`--ui-c-*`） | 写具体组件规则 |
| `ui_components.css`（新） | **状态**（hover/active/focus-visible/disabled）+ **动效 token 与关键帧** | 定义新的颜色/字号 |

加载顺序：`app.css` → … → `open_shared.css` → `daisy_themes.css` → `daisy_bridge.css` → `theme_picker.css` → **`ui_components.css`**。
组件层必须最后：它与 `app.css` 里的基础规则**同特异性**，靠"后加载"生效（smoke 第 42 节钉住这个顺序）。

---

## 1. 动效：三档时长 + 两条曲线

```css
--ui-dur-fast: 100ms;   /* 交互反馈：hover / focus / 按压 */
--ui-dur-mid:  200ms;   /* 进场：弹窗、toast */
--ui-dur-slow: 300ms;   /* 整块布局级进场（预留，当前未用） */
--ui-ease-out:     cubic-bezier(0.215, 0.61, 0.355, 1);   /* 进场：先快后慢 */
--ui-ease-in-out:  cubic-bezier(0.645, 0.045, 0.355, 1);  /* 状态切换：平滑来回 */
```

与 antd v5 的 `motionDurationFast/Mid/Slow`、`motionEaseOut/EaseInOut` 同档。
**改之前全站是 5 档时长**（`.12s/.15s/.16s/.2s/.3s`），同类交互快慢不一 ——
这是"不对但说不出哪不对"的典型，只能靠"只有三档、且只能引用 token"根治。

### 1.1 原则（antd 原文）与我们落地的差别

| antd 原则 | 我们的落地 |
|---|---|
| **自然**：符合运动规律 | 按钮按压取"1px 下浮"，**不做回弹** —— 按钮是每天按几百次的东西，不该每次都演一遍 300ms 回弹 |
| **高效**：节省过渡时间，出场更快 | 只给**进场**做动画（弹窗 200ms），**退场瞬时** —— 点关闭就是想它立刻消失 |
| **克制**：只做有意义的动效 | 见 §1.2 的"三不做" |

### 1.2 我们**故意不做**的动效（每条都有理由，别"补上"）

| 不做 | 理由 |
|---|---|
| 表格行位移/淡入 | 一屏几十行同时动，眼睛会晕；只做 `background-color` 过渡 |
| 徽标过渡 | 一张表几百个徽标，逐个淡入＝整页在呼吸 |
| KPI 数字滚动计数 | 会让人分不清"数字变了"还是"动画没播完"；值班看图时这是负担 |
| 导航分组展开的高度动画 | `height/max-height` 过渡逐帧触发布局，768 高工控机上掉帧比没动画更难受（只保留箭头旋转 100ms） |

### 1.3 ⚠ 弹窗动效必须避开 `transform`

弹窗拖动用的是**内联 `style="transform:translate(x,y)"`**，而 CSS 动画的优先级**高于内联样式**。
所以关键帧里只许动 `opacity` 与**独立的 `scale` 属性**，绝不能动 `transform`：

```css
@keyframes ui-modal-in {
  from { opacity: 0; scale: 0.985; }   /* scale 是独立属性，与 transform 互不覆盖 */
  to   { opacity: 1; scale: 1; }
}
```

写成 `transform: translateY(6px) scale(.985)` 的后果：**拖动过的弹窗再打开会先跳回中间**，
200ms 后再弹回原位 —— 已用 playwright 实测过这个跳变。
修复后实测：拖动后 `x=430 / translate(130,68)`，关掉再打开仍是 `x=430 / translate(130,68)`。

### 1.4 无障碍：默认不动，允许才动

所有动效都写在 `@media (prefers-reduced-motion: no-preference)` **里面**。
这样系统要求"减少动效"时，这些规则**根本不进样式表**，不需要逐个组件写补丁
（`app.css` 里那 4 个零散 reduce 补丁就是补丁式做法的后果：覆盖不全）。

另有一道 `reduce` 兜底，把 `app.css` 历史遗留的无条件 transition 一并关掉。

实测（playwright `emulateMedia`）：

| 设置 | `.btn` transition | `.modal-box` animation |
|---|---|---|
| no-preference | `0.1s` × 4 项 | `ui-modal-in 0.2s` |
| reduce | `0s`（none） | `none` |

---

## 2. 组件的状态配色

### 2.1 强调层级（借 antd 按钮规范的"强调程度"）

| 层级 | 我们的类 | 用在哪 | 铁律 |
|---|---|---|---|
| 主 | `.btn.primary` | 完成/推荐类操作 | **一个按钮区最多一个**（antd 原文）；排产弹窗里就是「应用」 |
| 次 | `.btn`（默认） | 非主要动作 | 不确定用哪个时，**次按钮永远最安全** |
| 文字 | `.btn.ghost` / `.linkbtn` | 表格操作列、大面积按钮场景 | 弱化但可点，不抢主操作的视线 |
| 危险 | `.btn.danger` | 删除等有风险操作 | 主意图是删除时才用红色；系统不推荐删除时，把「取消」做成主按钮 |
| 禁用 | `:disabled` | —— | `opacity: .5` + `cursor: not-allowed` + **无过渡**（禁用态不该"有反应"） |

### 2.2 四态映射

| 状态 | `.btn` | `.btn.primary` | `.inp` |
|---|---|---|---|
| default | `--panel` 底 + `--line` 边 | `--accent` 填充 + 白字 | `--panel` 底 + `--line` 边 |
| hover | `--panel-hover` 底 | `--accent` 压暗 15%（`color-mix`） | 同 default |
| active | 内容下浮 1px | 内容下浮 1px | —— |
| focus-visible | `--ui-focus-ring`（3px 主色 28% 透明） | 同左 | 边框变主色 + 环 |
| disabled | 不响应 hover/active | 同左 | —— |

> **为什么用 `:focus-visible` 而不是 `:focus`**：鼠标点按钮也会触发 `:focus`，
> 那圈环会一直挂着，用户会以为按钮处于选中态。`:focus-visible` 只在键盘导航时出现。

### 2.3 状态色（ok/warn/err/info）

沿用 `docs/color_spec.md`：文字 `--ok/--warn/--danger/--info`、浅底 `--*-bg`、实心 `--*-fill`。
**三件套不许混用**：填充色当文字色会掉到 1.6~3.3:1（历史事故）。

---

## 3. 机器校验

| 关卡 | 脚本 | 抓什么 |
|---|---|---|
| 动效合规 | `tools/check_motion.py` | 裸时长/裸曲线、动效写在 reduced-motion 保护之外、token 缺失 |
| 色彩与对比度 | `tools/check_color_tokens.py` | 明暗缺一边、WCAG 不达标、`var(--ui-*)` 悬空 |
| 加载顺序 | `static/smoke.test.js` 第 42 节 | 组件层是否排在 `app.css` 之后、是否挂了 check_motion |

`check_motion.py` 的变异自证（已做）：把一处 `var(--ui-dur-fast)` 换成 `120ms` → 退出码 0→1；
在媒体块外追加 `.badge { transition: background 0.2s; }` → 同样 0→1；还原后回 0。

**它不覆盖什么**：`app.css` 里那 18 处历史 transition（不在本文件范围）。
收编它们要逐条判断"该不该留"，属于后续清理，不在这版里硬改。

---

## 4. 外壳（shell）不属于组件，但组件都住在它里面

外壳的三条固定条（顶栏 `.topbar`、页脚 `.app-footer`、侧栏底部 `.side-foot`）与滚动区 `.content`
构成一个 **flex 列**。这里有一条会让"页面突然跳一下"的陷阱，规则写在 `docs/ui_spec.md` §5.1：

- 固定条必须 `flex: 0 0 auto` —— 否则内容一长，整列溢出时它会被压扁（实测 52→33px）；
- 「回到顶部」只设滚动容器的 `scrollTop`，不用 `scrollIntoView`（它会滚掉容器的 padding）；
- 两者叠加就是 2026-10-26 那次「切页签页面上移 39px」。

组件层（本文）只负责组件自身；**外壳的伸缩与滚动归 §5.1 管**，不要在这里各改一半。

---

## 5. 下一步（按需，不预先做）

1. 把 `app.css` 里 18 处 transition 逐步替换成 token 引用，替换完把范围扩到那个文件；
2. 抽屉 / 侧滑面板（`--ui-dur-slow` 就是留给它的）；
3. 骨架屏（loading 占位）—— 需要和"数据还没到"的语义分清楚，别用成"永远在加载"。
