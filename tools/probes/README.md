# tools/probes —— 几何 / 交互复核探针

**一句话**：这**不是** CI 门禁。`tools/check.sh` 是纯静态检查（6 个 python + 1 次 node smoke，秒级、进 CI），它看不到渲染结果；这里用**真 Chromium**量"画到哪了、拖不拖得动、数出来几个图元"，所以它慢、要登录、手动跑。

两者分工：

| | `tools/check.sh` | `tools/probes/` |
|---|---|---|
| 检查对象 | 源码文本（token、前缀、字号刻度、autocomplete…） | 真浏览器里的 DOM / cell 坐标 / computed style |
| 耗时 | 秒级 | 分钟级（一次全量约 3–5 分钟）|
| 触发 | 每次改动，进 CI | 改渲染/几何/图层契约时手动 |
| 失败含义 | 写错了 | 画错了 / 算错了 / 交互失效了 |

## 什么时候必须跑

改过下面任何一样，都必须跑一次（挑相关的单个跑也行）：

- **泳道节距**：`mdm/views.py` 的 `W/H/GAP/LANE_H/POOL_DY/POOL_H`（→ `m1-pool`、`m1-layers`、`m1-machine`）
- **泳道带留白/切分**：`scene_process.js` 的 `LANE_PAD_X/LANE_PAD_Y/LANE_LABEL_W`、`laneBands()`（→ `m1-pool`）
- **图层契约**：visible / locked / audience 三开关、删层迁移、32 上限、serialize 字段（→ `m1-layers`）
- **机台渲染**：`type: "machine"` 的分派、`rank` 与列的对应（→ `m1-machine`）
- **拓扑渲染**：`twin_topology.js` 的泳道带、audience 过滤、marker、rAF 闸门（→ `topo-screen`）
- **GIS 图层**：`scene_gis_runtime.js` 的「显示图层」判据（→ `gis-audience`）
- **右栏物料流 + 素材抽屉**：字段名不外漏 / `null≠0` / 诊断↔下拉同源（→ `twin-flow-drawer`）

## 三条命令

```bash
# ① 想手动控制实例（run.sh 也能自己起，见下一条）
bash tools/serve.sh 8801

# ② 跑全部（自己挑一个 8800+ 的空闲端口起临时实例，跑完停掉）
bash tools/probes/run.sh --user <staff 账号> --pass <密码>

# ③ 跑单个（离线三个不需要服务、不需要账号）
node tools/probes/m1-pool.mjs
bash tools/probes/run.sh --user U --pass P --only topo-screen
```

复用一个已在跑的实例（**不许 8000**，脚本会拒绝）：`--base-url http://127.0.0.1:8801`。
`--list` 看有哪几个，`--help` 看全部参数。退出码：`0` 全 PASS / `1` 有 FAIL / `2` 环境或参数没跑起来（别读成功能坏了）。

产物（截图 + JSON 读数）落在 `tmp/probes-out/`，已被 `.gitignore` 覆盖，可以随时删。

**会写数据的探针必须跑在隔离库上**（`asrs-twin-appearance` 会新建一座库并写外观；
`twin-flow-drawer` 的 C2 写链路默认关闭）。`run.sh` 自己起的实例默认连主库 `db.sqlite3`，
所以这类探针要配 `--settings`：

```bash
cp db.sqlite3 tmp/probe_db.sqlite3                      # 副本，不碰主库
bash tools/probes/run.sh --user U --pass P --settings config.settings_probe \
     --only asrs-twin-appearance
```

`config/settings_probe.py` 只做一件事：把 `DATABASES['default']` 指向 `tmp/probe_db.sqlite3`。
**副本要跑一次迁移**（拷贝的是旧结构时，新字段会 500：`no such column: ...`）：
`DJANGO_SETTINGS_MODULE=config.settings_probe .venv/Scripts/python.exe manage.py migrate`
副本里的账号也要单独建（主库的账号不会自动出现）：
`DJANGO_SETTINGS_MODULE=config.settings_probe .venv/Scripts/python.exe manage.py shell -c "..."`。

## 每个探针守什么（一条一条）

**`m1-pool.mjs`** —— 泳道带几何，三档节距 A/B/C 对照
- 相邻两条带**相切**：`y1(i) == y0(i+1)`，既不叠也不留缝
- 相切点落在两个内容区间的**中线**上（两侧留白相等）
- 内容不越界：任何泳道的内容底边不越过自己的带底
- 中缝切分**是否触发只由几何决定**：`内容高 + 2×pad > 节距`
- 池节点 `x == lane.rank × 列宽`（跟本泳道首列走，不是固定 0）
- 带子左边界 `== 本道最小 x − pad_x − 竖排标签栏宽`（池不许把带子往左拉出空白）
- 前端渲染**不改坐标**：cell 位置 `== ` 契约里的 x/y
- 两个对照必须复现历史缺陷（节距 140 → 内容越界；池 `x=0` → 带子左半截空白），否则说明探针量错了对象

**`m1-layers.mjs`** —— 图层三开关 / 事件级锁定 / 删层迁移 / 重排 / 性能
- 未锁层真鼠标拖得动；**锁定层同样的拖法位置一点没变**（唯一可信的直接证据）
- 隐藏图层后工序/泳道/边三类计数同时归零，再显示全部复原
- audience **不改编辑态可见性**，只进序列化（编辑判据是 visible，大屏判据才是 audience）
- `serialize()` 图层六字段顺序固定、`opacity` 是数字、节点带 `layer_id`、`rank` 保留、x/y 是 number
- 删层把元素迁到相邻未锁层，**不留悬空 `layer_id`**，元素一个不删
- 最后一层不许删、不许锁，且给中文原因（不是只禁用按钮）
- 图层上限 32：到顶后按钮禁用 + 文案说明
- 重新布局把手工位置清回契约坐标
- 整层显隐 / 序列化的单次耗时不许数量级退化（120 图元：显隐 < 100ms、序列化 < 10ms）

**`m1-machine.mjs`** —— 机台节点三分派
- 机台有自己的 shape/类，**不被画成一道工序**，也不写「N 台可用」（那是池的口径）
- 机台 `x == 自己的 rank × 列宽`（rank 与 x 必须同源，不许两个表达式）
- 机台在最后一道工序**右侧**，`rank ≥ 最大工序列 + 1`
- 所有 assign 边**一律朝右**（朝左 = 工艺被读成回退）
- 泳道底色带把机台包进去（cell 尺寸与真 DOM 两处都验）

**`topo-screen.mjs`** —— 大屏拓扑只读视图（真库夹具 + 构造夹具）
- 真库 route 9 夹具：8 元素 / 4 连线全画出，**渲染不改坐标**（rect 的 x/y/w/h == process 里的值）
- 车间名走字典接口（不写死表，也不是 `fabric`/`print` 代码）
- 带包住内容、上下留白对称、相邻带不重叠；提示行没有「车间分带重叠」
- audience 是唯一判据：`audience=false` 不画；`layer_id` 指向不存在的图层**照样画**
- 三类空态文案各不相同（没发布 / 全被观众隐藏 / 坐标异常）
- marker 全 SVG 只有 2 个；assign 是虚线、material 是实线
- 暂停：拓扑打开期间整页 rAF 回调 **0 次**；关闭后补跑，且四个视图的 `hidden` 逐个还原
- 200 节点 / 199 连线首屏 < 15s，缩放比与最小字号写进提示行

**`gis-audience.mjs`** —— 3D 场景 GIS 图层
- 「显示图层」按 **audience** 判定：`visible=false + audience=true` → 勾选；反之不勾选
- 没有 `audience` 字段的老文档沿用 `visible`
- 持续性 rAF 循环在拓扑打开时被闸门**停住**（计数捕获一次后不再增长，不是每帧堆积）
- 关掉再打开：循环又跑起来并再次被捕获（恢复时补跑成功、循环没死）

**`mes-order.mjs`** —— 工单链路 + home 页契约
- home 页 KPI 卡数量固定 9 张（`app.js` kpis getter line 7248-7284），**!= 9 必红**（2026-10-30 故意改成 10 验证过：FAIL -> 9，退出码 1）
- home 页至少有 1 张表格（工单 / 订单）；无 pageerror / console error
- SPA 刷新后 KPI 仍可渲染（Alpine 路由状态不丢）
- 负对照是"KPI 数契约"—— 任何加/删 KPI 都必须改这条断言 + 注释，不许让它继续绿
- admin 模块（`/admin/mes/workorder/`）是 Django Unfold iframe，跨源只读性受限；如需人工验证：进 admin → 生产工单 → 搜 WO-NOT-EXIST-99999，应看到官方空态文案
- **改 `templates/app/base.html` home 分支 KPI 结构 / `static/js/app.js` kpis getter / `static/css/app.css` KPI 样式后必须重跑**

**`wms-inventory.mjs`** —— WMS 盘点链路
- 盘点单列表渲染（至少 1 行或官方空态「还没有盘点单」）
- 明细行结构：每行 6 列（货位 / 物料 / 批次 / 账面 / 实盘 / 差异），**只有实盘列有 `<input class="sc-qty">`**，其余 4 列是纯 `<td>`
- 所有实盘 input `autocomplete="off"`（AGENTS.md 全站约定）
- 差异列显示数字或「—」占位，**不出现 undefined/null/空字符串**
- 负对照：JS 改只读列 textContent（可改），证明 DOM 层可操作但 Alpine 渲染会还原 —— 这条是"探针真能抓到 DOM 异常"的证明点
- **改 `templates/app/base.html` 盘点分支 / `static/css/app.css` 盘点表格样式后必须重跑**

**`pm-project.mjs`** —— PM（项目管理）链路
- PM 页签三个按钮都在（项目列表 / 甘特 / 我的任务），默认激活项目列表
- 甘特、我的任务页签切换后容器存在（不崩、不白屏）
- 项目详情面板：有状态标记（规划中/进行中/暂停/收尾/关闭/取消）、有里程碑元素
- 页面无 pageerror / console error
- 保存信号审计（§3.6 通用要求）：搜"已保存/草稿/未发布"关键字的常驻文本 / 徽章 / banner，**零命中也不会 FAIL**——只是把"PM 靠什么保存信号"这个问题暴露给人工评审（2026-10-30 实测零命中，需人工判断是否靠按钮禁用态暗示）
- 负对照：设不存在的 view（`definitely-not-a-real-view-xyz`）不抛异常；但**发现 banner.err 堆 11 条**（Alpine 渲染失败雪崩）—— 这条是正面发现，不 FAIL 但需 PM 开发者关注
- **改 `templates/app/_pm_body.html` / `static/js/pm.js` / `static/css/pm.css` 后必须重跑**

**`twin-flow-drawer.mjs`** —— 右栏「物料流」+ 素材抽屉（2026-11）

三组判据，都是**别的检查覆盖不到**的（渲染结果 + 后端文案是否漏到屏上）：

- **A 字段名 / 英文 key 不许漏到 290px 右栏**（扫 9 个：`by_unit`/`null_reason`/`mixed_unit`/`scope_note`/`_applicable`/`as_of`/`pending`/`today`/`basis`）
  ⚠ **两态各扫一次**：折叠态扫「话」、打开口径后确认 `basis` 里的对账串**还在**（`wms.InboundOrder`、`created_at`…）。这两个要求在同一屏同时成立 —— 所以扫描的前置状态本身就是判据的一部分。第一版后端把「明细见 by_unit」直接上屏，就是这么被发现的。
- **B `null ≠ 0` 双向**：存储 `today=null + applicable=false` → 屏上不许出现「0 单」；单据环节今天真没单（`0 + applicable=true`）→ 必须显示 `0 单` 而不是「—」。今天没有 0 的环节时，B4 记**跳过**（不是通过）。
- **C1 诊断 ↔ 发布下拉同源**（抽屉存在的理由）：`ready_count` / `options_count` 与顶栏下拉实际条数一致；`blocker code → 按钮` 映射一致（`not_confirmed` 有确认导入、`not_published` 有审核发布、两者同时在时审核发布必须**禁用**，否则用户按反顺序点必吃 400）；点画布**不关**抽屉（非模态承诺）。
- **C2 写链路**（上传→转换→确认导入→审核发布→下拉出现）：**默认关闭**，`PROBE_ALLOW_WRITE=1` 才跑；它会留下一个新资产，所以默认不碰数据。

**跳过 ≠ 通过**：本探针依赖真库（区域/库存/单据）。没有 `--base-url` 或数据里缺对应场景时，它按 **exit 3** 退出，并逐组打印「N 条未执行」。`check.sh` 里有一条自检（`--self-check-skip`）专门验这件事，输出里能看到 `[跳过] … 合计 N 条未执行`；`run.sh` 把 exit 3 记成 `SKIP` 而不是 `PASS`。

**`asrs-twin-appearance.mjs`** —— 立库参数化视图与库级外观（2026-11，契约 v1.12）

四组判据，都是 `check.sh` 只能查到"字样存在"、看不到是否真生效的：

- **新建立库 1 次点击直达**：工具栏按钮可见 → 点一次 → 参数区可见、details 自动展开、焦点在「立库名称」
- **建完有实时摘要**：右栏出现 `已建 0 / 应建 36（差异 +36）`，并带两个跳转（3D 那条必须是 `preview=1`）
- **外观写库级**：改横梁色后 `/canvas-style/` 的 `source` 变 `rack`、颜色等于刚设的值、`version_id/version_no` 为 null
  （判据是接口返回值，不是"看起来变色了" —— 颜色像素受光照/主题影响，归 `rack-slot-color-spec` 那套）
- **两个预览出口**：2D/3D 的 `?preview=1` 横幅都带同一组数字、3D 预览态禁用「编辑参数」、不带参数时横幅隐藏

⚠ **这条会新建一座库**（编码 `rack_prb_<时间戳>`），必须配 `--settings` 指向隔离库，见上面那段。

**`role-perms-drawer.mjs`** —— 角色权限的新增与勾选（2026-11，契约 `docs/role_permissions.md`）

五组判据，都是"界面上看着对、接口里没生效"这类问题：

- **入口**：列表有「操作」列、行内有「编辑」、页头有「新增」（用户报过"选中角色没有按钮进去"）
- **抽屉**：贴右侧、宽 ≥560、菜单按分组渲染（54 项 / 8 组）、权限按模型分组（551 项 / 130+ 组）
- **搜索**：搜「删除」过滤掉不匹配项，且命中的组自动展开（不展开等于搜到了看不见）
- **保存回读**：勾一个菜单 → 保存 → `GET /api/v1/common/roles/<id>/` 里真的多了它；测完还原
- **新增**：空名被拦、建出的角色只拿到勾的菜单、出参 `source=db`、跑完自删

⚠ **这条会新建角色并改已有角色的菜单**（样本是「设备维护」，测完还原），
必须配 `--settings` 指向隔离库。

> 判据读接口而不是读界面：界面上勾选只证明 DOM 的 `checked`，
> 要证的是 `permissions` 多对多与 `RoleProfile.menus` 落了库。

**`dept-template.mjs`** —— 部门默认角色模板（P2，2026-11，契约 `docs/role_permissions.md` §2.6）

- **新建态**：用户管理 → 新增 → 选「生产部」→ `role_ids` 输入框真的出现 3 个角色 id，
  且弹窗给一句"已按「生产部」模板带入 3 个角色"的回执
- **编辑态**：换部门后 `role_ids` **一字不变**（它是全量覆盖语义，自动改 = 静默丢权）
- **组织页**：部门详情显示默认角色 → 设置弹窗里 3 个勾 → 改一个保存 →
  `GET dept-templates/` 回读 `source=db` 且角色数变 2
- **还原**：`DELETE` 库行后回到 `source=code`（"恢复默认"不是复制一份代码值快照）

⚠ 会改「生产部」模板，测完 DELETE 还原；跑在隔离库上（`--settings`）。

> 定位上的两个坑：通用表单弹窗在页面上**同时存在多个**（排程/CRM/用户），
> 要用 `.modal-box.is-form:visible`；一个 `.field` 里 text/textarea/checkbox
> 三种控件都渲染、靠 `x-show` 显隐，取 `input.inp` 才不会撞到隐藏的布尔框。

## 已知限制

- **必须真浏览器**：一台机器没有 Chromium（`npx playwright install chromium`）就跑不了；`m1-*` 三个还要能读仓库里的 `static/js/`。
- **必须登录**（`topo-screen` / `gis-audience`）：要一个能进后台的 staff 账号，或用 `--storage-state` 复用已登录状态。脚本不写死账号。
- **比 `check.sh` 慢得多**：全量 3–5 分钟，其中大半是浏览器启动与页面等待。
- **不进 CI**：要起服务 + 要账号 + 分钟级，放进 CI 会让每次提交都红/都慢。
- **三种退出码**：0 = 全绿、1 = 有失败、**3 = 跳过**（无真库/缺场景，逐组报条数）。看到 `SKIP` 就当「这些守卫今天没跑」，别当通过。
- **会起一个临时实例**：`run.sh` 自己挑 8800+ 的空闲端口，跑完停掉；**永远不碰 8000**（那是开发服务，探针会在上面登录、连点、截图）。
- **`gis-audience` 需要 `twin_samples/clean/BoxTextured.glb`**：它不进 git（52.7MB 二进制、可重抓），缺了就 `python tools/fetch_sample_models.py`。
- **探针会变红，这是设计**：里面有两处"负对照"（故意复现已修的历史缺陷）。删掉它们比让它们通过更糟 —— 那样探针就不再证明"抓得住问题"。
