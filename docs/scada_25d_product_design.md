# 2.5D 组态监控（SCADA/HMI）产品设计方案

> 版本 v1.1 · 2026-11-25 · 状态：**已拍板（全量 / 并入 document.logic / 基于现有功能改造），待出实施清单**
>
> 项目决策记录（2026-11-25）：① 范围 = **全量**（P0+P1+P2，约 8 人天）；
> ② 规则存储 = **并入 `TwinSceneDraft.document.logic`**（零新表）；
> ③ **基于当前功能改造，不重复造轮子**——复用现有 2.5D 渲染 / IoT 采集 / 组件绑定 / 发布链，不引新栈。
>
> 触发：用户给了一篇介绍开源 skill `scada-hmi-builder`（github.com/agentthink/scada-hmi-builder，AGPL-3.0）的微信文章，
> 要求"用代码实现类似组态功能，同时参考其他开源组态系统与行业规范，先出产品设计方案"。
>
> 本方案遵守项目铁律：**先摸清现状 → PRD → 设计方案 → 确认 → 执行**。
> 结论先行；术语用中文（English）并列；判断带可量门槛；不另起炉灶。

---

## 0. 一句话结论

**本系统不缺"组态画面"，缺的是"画面背后的工艺逻辑"**（联锁/报警/仿真，全仓 0 命中）。
文章那个 skill 是**演示生成器**（自然语言→浏览器 2.5D Demo，不连真 PLC、不做历史库、不做权限），
本系统是**已接真 IoT 的集成平台**（2.5D 渲染 + 底图配准 + 物模型 + 四协议采集 + 组件绑定 + 发布链全有）。

因此定位不是"抄一个 scada-hmi-builder"，而是：**在现有 2.5D 画布与 IoT 数据链之上，补一层"可配置的工艺逻辑与报警"**，
让现有组态从"设备状态看板"升级成"会讲运行逻辑的监控画面"。不新增渲染栈、不新增前端框架、不新增采集系统。

---

## 1. 参考对象：那个 skill 到底给了什么

依据：微信原文 + GitHub README + 两篇第三方实测评测（2026-11-07 / 11-18）。

### 1.1 它的能力（值得借鉴）

| 能力 | 它的做法 | 对本项目的价值 |
|---|---|---|
| 输入 | 工艺图 / P&ID / 设备清单 → 设备台账（位号/型号/联锁说明），读不懂的列"待确认清单"，不瞎编 | 借鉴"台账先行 + 待确认清单"的整理范式 |
| 布局 | 设备区展开到真实比例的 2~3 倍，`?layout=asbuilt` 保留原比例对照 | 借鉴"演示布局 ≠ 竣工比例"的双布局开关 |
| 视角 | 全景 / 泵区 / 反应罐一键飞行；分区视角 | 借鉴分区导航（本项目已有楼层/层级切换，可复用） |
| 状态呈现 | **状态点**（绿正常/红异常/灰离线）在名称牌前；**不给整台设备染色**；离线停转、数值显示 `--`、按钮禁用 | 直接对齐 ISA-101；本项目现状是整设备高亮，需改 |
| 逻辑 | 备用泵一用一备轮换、低液位联锁停泵、故障自动投运、pH/液位四级阈值报警；全部写在 `sim.js`，画面只读 | **核心借鉴点**：场景/仿真分离，换真 PLC 只改一处 |
| 时间缩放 | 页面 1 秒 = 工艺 120 秒 | 借鉴演示时钟倍率（仅演示模式） |
| 导出 | GLB / 512px PNG 图标 / 四视角 SVG / `tags.csv`（AI/DI/STRING）点位清单 | 借鉴点位清单导出（对接 PLC 点表核对） |
| 边界 | 不连真 PLC、不做历史库/趋势/报表、不做权限/审计/冗余 | 明确它做不到的，正是本项目已有的 |

### 1.2 它明确不做的（本项目已有，别退化）

- 真协议采集：本项目 openplatform 已有 ThingModel / DataPoint / Device，Modbus TCP / OPC UA / MQTT / HTTP API 四协议实测可用（`docs/iot-twin-integration.md`）。
- 权限 / 审计：本项目有车间可见范围、只读角色、操作审计。
- 历史库 / 趋势：本项目已有报表中心与 ECharts。

---

## 2. 现状摸底（三段式，附命令与命中数）

### 2.1 已有什么（实测，不是记忆）

| 能力 | 现状 | 证据 |
|---|---|---|
| 2.5D / 3D 渲染 | Canvas 2D 等轴测（厂区/楼层/车间大屏）+ three.js 只读 GLB（立库 3D 专屏） | `static/js/twin_site.js` 37K、`twin.js` 138K、`ws_twin3d.js` 115K |
| 画布编辑 / 发布 | 2D 底图配准（OpenLayers）、2.5D 等轴测、3D 自由视角同一工程；草稿修订号 409 防并发；生成→确认导入→审核发布 | `docs/scene-editor.md`、`twin/models.py` 18 个模型 |
| 设备台账 | 生产设备 `mdm.Machine` + IoT 设备 `openplatform.Device` + 物模型 `ThingModel` + 点位 `DataPoint` | `openplatform/models.py:197/343/520` |
| 数据绑定 | 组件绑定 `TwinComponentBinding`（19 条）、点位绑定 `TwinPointBinding`；2.5 秒轮询实时值、stale 120s 判定 | `docs/scene-editor.md:42`、`docs/iot-twin-integration.md:32` |
| 采集与模拟 | Modbus TCP / OPC UA / MQTT / HTTP API 四协议；可配置模拟器 50 台×50 点位，支持故障/停报/越界场景 | `docs/iot-twin-integration.md:36-64` |
| 组态图（关系层） | X6 工艺组态图（工序节点+泳道+箭头），1 只读 SVG 拓扑大屏 | `static/js/scene_process.js` 131K、`twin_topology.js` 53K |
| 导出 | GLB（已发布）、PNG 截图（工具）、素材导出 | `grep -rli "GLB 导出"` 命中 4 文件 |
| 协议安全 | OPC UA Basic256Sha256 安全模式、MQTT TLS、凭据走环境变量不落库 | `docs/iot-twin-integration.md:58-62` |

### 2.2 缺什么（否定性结论，附命令与命中数）

在 `mes om mdm wms mds dashboard openplatform twin` 范围内按类名/业务词全仓搜索（`--include=*.py --include=*.js --include=*.md`）：

| 缺失能力 | 命令 | 命中数 | 判定 |
|---|---|---|---|
| 联锁（interlock） | `grep -rliE "联锁\|interlock"` | **0** | 真缺。文章示例的核心能力，本系统无对应模型/逻辑 |
| 报警（alarm） | `grep -rliE "报警\|alarm"` | **0** | 真缺（注意：IoT 有"越界拒绝入库"，但无报警事件/确认/生命周期） |
| 仿真（simulation） | `grep -rliE "仿真\|simulation"` | **0** | 真缺。有真实采集，但无"演示时钟 + 逻辑推演"层 |
| 报警阈值 | `grep -rliE "报警阈值"` | **0** | 真缺 |
| 备用泵 / 一用一备 | `grep -rliE "备用泵"` | **0** | 真缺（业务概念，非设备台账本身） |
| tags.csv 点位清单 | `grep -rliE "tags.csv"` | **0** | 真缺。有 DataPoint，但无"按设备台账导出点表"的交付物 |

### 2.3 我要加的东西不重复什么

1. **不新增采集系统**：IoT 四协议与模拟器已实测可用（`docs/iot-twin-integration.md`），逻辑层只读现有 DataPoint。
2. **不新增渲染栈**：项目已有 5 套渲染（见 `docs/twin_tech_route.md` §1.1），本方案**明确不再引第六套**；2.5D 画面用现有 Canvas/three 展示器 + 现有 HTML 面板层。
3. **不另建设备台账**：设备身份以 `mdm.Machine` / `openplatform.Device` 为准，逻辑规则引用其 ID，不复制位号/型号。
4. **不碰真实控制**：报警/联锁只做"监视 + 演示推演"；真实写控制仍走现有白名单通道（Modbus writing + 授权确认，`docs/scene-editor.md:103`），且不在本方案扩展。

---

## 3. 产品定位与边界（PRD 层）

### 3.1 一句话定义

在现有组态画面上，增加**可配置的工艺逻辑层**：让设备按规则动起来、按阈值报警、按联锁关系动作，
既能用**真实点位**驱动（运行态），也能用**仿真数据**驱动（演示态），两者共用同一份规则配置。

### 3.2 三类用户与可量场景

| 用户 | 场景 | 可量门槛（谁 / 多远 / 要能点到什么） |
|---|---|---|
| 项目经理（你） | 给客户演示立库/车间运行逻辑，不用等真设备联调 | 浏览器打开 ≤2s 出全景；点「模拟异常」≤1s 看到备用设备投运 + 报警行 |
| 售前 / 方案 | 访谈现场把 P&ID 变成可交互画面 | 从设备清单建台账 + 出画面 ≤30 分钟（人天级改造为分钟级） |
| 车间工程师 | 现场看真实状态与报警 | 状态点 8m 外可辨红/绿/灰；报警确认 2m 内可点；数值与真实点位偏差 ≤1 个采集周期 |

### 3.3 明确不做（写下来防止反复讨论）

- 不接真 PLC 写控制（现有白名单通道之外不扩展）。
- 不做流体/热力学机理仿真（CFD、PID 整定）。
- 不做历史趋势与报表（已有报表中心/ECharts，复用）。
- 不做 CAD 曲面编辑、不做 P&ID 图片自动识别建模（AI 识别不在本方案）。
- 不引入第二套组态软件引擎，不引 CDN 资源（C-407 离线可用）。

---

## 4. 设计方案（产品层，不含实现代码）

### 4.1 总体结构：三层分离（借鉴它的核心优点）

```
┌─ 场景层 Scene ───── 现有 2.5D 画布 / 组件位置 / 绑定（不重造）
│   设备形状、管线、分区视角、状态点位置
├─ 逻辑层 Logic（本方案新增）── 规则配置（可版本化、可发布）
│   设备台账关联 · 状态机 · 联锁规则 · 报警阈值 · 仿真脚本
└─ 数据源层 Source ── 现有 IoT 点位（运行态） / 仿真时钟（演示态）
    二选一驱动同一份规则；切换只改数据源，不改画面、不改规则
```

**判据**：把数据源从"仿真"切到"真实 IoT"，画面与规则文件 **0 改动**——这是借鉴 scada-hmi-builder 的核心价值，也是本方案的验收硬指标。

### 4.2 新增能力清单（按依赖排序）

| # | 能力 | 中文（English） | 依赖 | 交付形态 | 估时 |
|---|---|---|---|---|---|
| P0-1 | 设备台账增强 | 设备台账（device ledger） | 现有 Machine/Device | 位号/规格/联锁说明字段（复用现有主数据，不复制身份），"待确认清单"导出 | 0.5 人天 |
| P0-2 | 状态点呈现 | 状态指示（status indicator） | 现有 2.5D 组件 | 名称牌前圆点：绿正常/红异常/灰离线；**取消整设备染色**；离线停转+数值 `--`+按钮禁用 | 1 人天 |
| P0-3 | 报警规则与事件 | 报警管理（alarm management） | 现有 DataPoint | 阈值配置（低低/低/高/高高四级）、事件记录、确认/复位；对齐 ISA-18.2 生命周期（识别→合理化→运行→变更→审计）；阈值变更留痕 | 2 人天 |
| P1-1 | 联锁规则 | 联锁（interlock） | P0-2/P0-3 | 条件-动作规则表（IF 液位<1.0m THEN 停泵）；规则执行留痕，不直接写 PLC | 1.5 人天 |
| P1-2 | 备用切换 | 备用自动投运（standby auto-transfer） | P1-1 | 一用一备轮换（按累计运行时间）、故障自动投运 + 事件记录 | 1 人天 |
| P1-3 | 仿真时钟 | 仿真（simulation） | P0-3/P1-1 | 演示态 1s=N 工艺秒（默认 120，可配）；支持"模拟异常/故障复位"按钮；仿真数据不写真实点位 | 1 人天 |
| P2-1 | 点位清单导出 | 点位清单（tag list） | P0-1 | 按设备台账导出 CSV（AI/DI/STRING），供 PLC 点表核对 | 0.5 人天 |
| P2-2 | 双布局开关 | 竣工比例对照（as-built layout） | 现有画布 | 演示布局（设备区放大 2~3 倍）↔ 原比例，`?layout=asbuilt` 切换 | 0.5 人天 |

合计约 **8 人天**（P0 3.5 + P1 3.5 + P2 1）。P0 是"能看会报"，P1 是"会讲逻辑"，P2 是"能交付给第三方"。

### 4.3 数据与接口（沿用现有，不新建平行链）

- **规则存哪里**：新增一张轻量规则表（场景 ID + 规则 JSON），或并入现有 `TwinSceneDraft.document` 的新键 `logic`（与 `process`/`gis` 同级）。
  **推荐后者**——与现有"一份工程文件说清一切"的哲学一致（`docs/twin_tech_route.md` §3.1），避免第六张平行表。
  ⚠ 硬约束：`logic` 是 `document` 的兄弟键，**绝不塞进 `nodes[]`**（否则被当成 3D 几何建 GLB，参考 `scene_process.js` 头部事故）。
- **运行态取数**：复用现有整场景实时接口（`docs/scene-editor.md:21`），规则只读 `values` 中的点位值；stale/质量非 GOOD 时不驱动动作，沿用 120s 过期判定。
- **演示态取数**：仿真脚本在前端独立模块运行（类似它的 `sim.js`），不写库、不写 IoT 点位；刷新页面可重置。
- **发布**：规则随场景版本一起冻结（确认导入→审核发布），大屏只读已发布规则；未发布草稿不影响现场画面。

### 4.4 UI 与合规（硬约束）

- 沿用 `docs/ui_spec.md` 7 档字号（11/12/13/14/16/20/28）、4 档圆角、控件高 24/32/40；主题走 `static/mes_theme.css` 变量，不写死 hex。
- **ISA-101 对齐**：中性灰背景；状态用**名称牌前圆点**而非整设备染色；概览只放关键数值，详情进独立面板；层级导航沿用现有"厂区→楼栋→楼层→车间→设备"。
- **ISA-18.2 对齐**：每条报警有唯一标识、阈值来源、发生/确认/恢复时间、确认人；报警泛滥时按区域汇总而非逐条弹窗。
- **IEC 62443 对齐**：规则配置按现有角色权限管控（只读角色不可写）；数据源凭据仍走环境变量；不新增对外端口。
- C-407：三方资源全部 vendor，禁用 `https://` 外链（曾因 Google Fonts 外链导致图标变英文文字）。
- 新增输入框必须声明 `autocomplete`（搜索/业务输入 `off`），过 smoke 第 66 节。

### 4.5 与文章 skill 的关系（决策建议）

| 选项 | 做法 | 代价 | 建议 |
|---|---|---|---|
| A | 安装该 skill 当"演示生成器"，与本系统并行使用 | 引入 AGPL-3.0 依赖 + 一套独立前端项目 + 无权限/无真数据；两套画面口径分叉 | ❌ 不建议作为系统能力 |
| B | 只借鉴其设计思想（场景/仿真分离、状态点、四级阈值、双布局、点表导出），在本系统现有链路上实现 | 8 人天；无新依赖、无新渲染栈 | ✅ **推荐** |
| C | 先装 skill 做一次性客户演示，系统内再按 B 做 | 多一次工具链尝试，但不污染主系统 | ⭕ 可选（需你决定是否试用） |

---

## 5. 验收口径（可量）

| 验收项 | 门槛 |
|---|---|
| 数据源切换 | 仿真→真实 IoT，规则与画面 0 改动；真实点位断开时画面显示 `--`、状态灰、不误报正常 |
| 状态点 | 绿/红/灰三态在 8m 观看距离可辨；整设备不再染色 |
| 报警 | 四级阈值任一级越界 → 1s 内出报警行；确认/复位各留一条带时间戳记录；阈值变更可追溯 |
| 联锁 | 低液位触发停泵 ≤1 个采集周期；故障→备用投运 ≤2s（演示态） |
| 发布隔离 | 草稿规则改动不影响已发布大屏；发布后大屏读到的是冻结快照 |
| 离线可用 | 断网打开画面正常；无 `https://` 外链；C-407 守卫全绿 |
| 回归 | `bash tools/check.sh` 全绿；新增守卫经变异自证（写回违规必须变红） |

---

## 6. 拍板结果（2026-11-25）

| 决策项 | 用户选择 | 对实施的影响 |
|---|---|---|
| 范围 | **全量**（P0+P1+P2，约 8 人天） | 8 项能力全做，含点表导出与双布局开关 |
| 规则存储 | **并入 `TwinSceneDraft.document.logic`** | 零新表；与 `process`/`gis` 同级兄弟键，禁止塞进 `nodes[]` |
| skill 是否试用 | 用户未要求安装 | 只借鉴思想，不引入 AGPL 依赖、不建第二套画面 |
| 改造原则 | **基于当前功能改造，不重复造轮子** | 复用现有 2.5D 渲染 / IoT 采集 / 组件绑定 / 发布链；不引新渲染栈、新前端框架、新采集系统 |

下一步：出文件级实施清单（路径 + 函数 + 复用点 + 守卫 + 测试），确认后进入实现。

---

## 7. 文件级实施清单（2026-11-25 摸底后定稿）

> 摸底方式：三个只读探查并行跑完，结论均带文件:行号；下面每个改动点都写清**复用什么 / 改什么 / 不新增什么**。
> 关键发现改变了两处原设计：① 状态点**雏形已存在**（不是从零加）；② `document` 顶层白名单**必须同步扩**。

### 7.0 落点与复用映射（先看清再动手）

| 能力需求 | 现有落点（复用） | 本方案动作 |
|---|---|---|
| 等轴测渲染 | `twin_site.js:104 project` / `:271 toScreen`、`twin.js:1985 renderSiteCanvas`、`twin_zone.js:79 render` | **复用**，不改投影数学 |
| 状态点 | `twin.js:2351 renderCard` → `:2362 dotCls` 已有圆点；`twin_zone.js:401 colorOf` 整设备染色 | **统一口径**：把 `twin_zone.js:132-138` 整台染色改为名称牌圆点 + 薄罩；`dotCls` 扩为三态 |
| 设备详情 | `twin.js:2788 pointerup` → `:2806/1264 openDrawer`，模板 `templates/app/twin.html:1206 #drawer` | **复用**抽屉，加"实时值/报警"一栏 |
| 实时值 | `twin/component_views.py:91 warehouse_runtime` → `:98 runtime_payload` → `values[target]={value,source_id,collected_at,stale,unit,data_type}`（:32-38）；stale 120s 在 :34 | **复用接口**，逻辑层只读 `values`，不另开端点 |
| 质量判定 | `openplatform/quality.py:217 quality_of` / `:260 point_payload` / `:280` stale | **复用**，不重写 GOOD 判定 |
| 组件行为 | `component_behaviors.js:1` → `update`（:6）支持 visibility/highlight/rotate，仅 GOOD 驱动（:15） | **扩展**：新增 `alarm`/`interlock` 两类 behavior，共用同一 update |
| 数据绑定 | `TwinComponentBinding`（models.py:876）、`TwinPointBinding`（:980），确认导入 `import_views.py:42` → `scene_editor_views.py:545 apply_bindings` | **复用**绑定，不另建设备身份 |
| document 扩展先例 | 前端 `scene_process.js:1793 serialize` → `:1895 doc.process`；后端 `scene_editor_views.py:165-167 validate_process` → `twin/process.py:149`；白名单在 `scene_editor_views.py:39` | **照抄先例**做 `logic` 键 |
| 发布链 | `compile_draft`(:496) → `confirm_import`(:42) → `publish_version`(:566) → `screen_publish`(:289)；大屏读 `TwinScreenScene.version`（:437） | **复用**，规则随版本冻结，不改发布流程 |
| 测试 | `static/smoke.test.js` 147 section，17726 行后为同步块（无 await）；后端 `twin/tests_*.py` 34 个 | 新增守卫按同步块追加；后端测试进 `tests_process.py` 旁新文件 |

### 7.1 P0 — 能看会报（3.5 人天）

| # | 改动点 | 文件:函数 | 复用 / 新增 | 守卫与测试 |
|---|---|---|---|---|
| P0-0 | **document.logic 通道**（所有后续的地基） | `scene_editor_views.py:39` 白名单加 `logic`；`:165` 旁加 `validate_logic()`（新文件 `twin/logic.py`，照抄 `twin/process.py:149` 的形状：白名单 + deepcopy）；`scene_process.js:1895` 旁新增 `doc.logic` 写入 | 复用 process/gis 的校验与序列化范式；**零新表** | 后端 `twin/tests_logic.py`：白名单外键拒绝、深拷贝隔离、非法规则 400；源码守卫 `validate_logic` 必被白名单调用 |
| P0-1 | 设备台账增强 | `mdm/models.py::Machine` 加可选 `tag_no`/`ledger_note`？→ **改为不新增字段**：台账用现有 Machine 字段 + 规则 JSON 里的 `spec`/`interlock_note`；"待确认清单"作为导出视图 | **不复制主数据** | 测试：台账导出引用 Machine ID，不产生副本 |
| P0-2 | 状态点统一 | `twin.js:2362 dotCls` 扩三态（正常/异常/离线）；`twin_zone.js:132-138` 整台染色改薄罩 + `:401 colorOf` 供圆点；`component_behaviors.js:6 update` 接报警态 | 复用现有圆点与 `colorOf`，**取消整设备染色** | 浏览器探针：三态可辨、设备主体不再整块变色；smoke 源码守卫 |
| P0-3 | 报警阈值与事件 | `twin/logic.py` 定义阈值 schema（LL/L/H/HH）；前端新模块 `static/js/scene_logic.js`（独立域 `mesAppLogic()`，`mergeComponentParts` 合并，与 `app-ai.js` 同构）；复用 `warehouse_runtime.values` 判定；事件存 `logic` 内的 ring buffer（≤200 条） | 复用实时接口/质量判定/组件外壳；**不建报警表、不新增后端端点** | 后端校验阈值四级顺序（LL<L<H<HH）；smoke：阈值越界→事件、确认/复位留痕；ISA-18.2 字段齐全性断言 |

### 7.2 P1 — 会讲逻辑（3.5 人天）

| # | 改动点 | 文件:函数 | 复用 / 新增 | 守卫与测试 |
|---|---|---|---|---|
| P1-1 | 联锁规则 | `twin/logic.py` 加 `interlocks` schema（条件表达式白名单：字段/比较符/阈值，**不 eval 任意代码**）；`scene_logic.js` 加 `evaluateLogic(values)` 纯函数，复用 `:663 runtimePreview` 的取数口径 | 复用取数与质量判定；**规则解释执行，不写 PLC** | 白名单挡注入（字符串比较符只允许白名单）；变异自证：非法表达式必须 400 |
| P1-2 | 备用自动投运 | `logic.interlocks` 内 `standby` 类型；复用 `component_behaviors.js update` 改运行状态；事件写 P0-3 的 ring buffer | 复用行为驱动与事件通道；**不新增设备模型** | 测试：运行泵故障→备用投运≤2s（演示态）+ 事件两条；禁止双泵同时运行 |
| P1-3 | 仿真时钟 | `scene_logic.js` 加 `simClock`（默认 1s=120s 可配）；接现有"模拟异常/故障复位"入口位置（`templates/app/base.html` 找按钮区，复用 `.btn` 组件）；仿真值**不写** IoT 点位 | 复用现有按钮组件与 drawer；**不写库、不写点位** | 守卫：仿真数据路径不出现 API.post 写点位；测试：切换数据源后规则与画面 0 改动 |

### 7.3 P2 — 能交付（1 人天）

| # | 改动点 | 文件:函数 | 复用 / 新增 | 守卫与测试 |
|---|---|---|---|---|
| P2-1 | 点位清单导出 | 复用现有 CSV 导出口径（`static/js/report.js` 文件头"CSV 导出"三段理由：不 fetch+Blob、不 window.location.href）；新导出按钮挂场景编辑器现有工具栏 | 复用 CSV 导出实现与 `DataPoint` 台账；**不新造导出机制** | 测试：导出含 AI/DI/STRING 列、位号来自 Machine/Device 而非复制 |
| P2-2 | 双布局开关 | **实施时的语义修正**：文章示例默认"展开布局"、用 `?layout=asbuilt` 看原比例；本系统现状默认就是**竣工比例**，改默认会让所有人一觉醒来发现图变了。所以反过来：默认不变，**`?layout=spread` 才展开 2.5 倍**。实现在 `twin_zone.js::fit(zone,w,h,pad,spread)` 投影层缩 zone 宽深，`twin.js` 从 `location.search` 读参数传给 `TwinZone.render`；展开时说明栏标"非竣工比例" | 复用现有投影与命中测试（同一个 f）；**不新增坐标系，不改 zone/机器坐标，不进 GLB** | 测试：展开只改 fit.p 与 fit.zw，命中项身份/顺序不变；默认模式说明栏不出现"演示布局" |

### 7.4 实现纪律（防止重复造轮子）

1. **先跑地基（P0-0）再动画面**：`logic` 通道没通之前写任何规则都是空中楼阁。
2. **不引新前端框架/构建链**：`scene_logic.js` 用现有 `function mesAppLogic(){return{...}}` + `mergeComponentParts` 模式（与 `app-ai.js:110` 行级同构），模板里加 `<script src>` 带独立版本戳。
3. **不新增第六套投影**：`asrs_model.js:94` 与 `twin_site.js:104` 已是两套（历史债），本方案**不再增加第三套**，逻辑层只吃 `values` 不碰坐标。
4. **不新开平行数据链**：规则校验走现有 `PUT editor/` 的 `validate_document` 扩展，实时仍走 `warehouse_runtime`。
   唯一新增的 HTTP 出口是点表导出 `GET /api/v1/open/datapoints/export-tag-list/`——它挂在**现有** `DataPointViewSet`
   上（复用车间范围过滤与只读权限），不建新 ViewSet / 新服务；AI/DI/STRING 映射必须在服务端按物模型 `data_type` 判，
   前端只拿得到 value 字符串猜不准。CSV 响应沿用 report.js 文件头的口径（`<a download>`，不 fetch+Blob、不 window.location.href）。
5. **守卫写完必须变异自证**（C-403）：把违规写回，确认守卫变红。
6. **按 P0→P1→P2 分批提交**，每批跑 `bash tools/check.sh` + 相关后端测试；不一次塞进一个 commit。

### 7.5 实施顺序与主数据保护

```
P0-0 logic 通道（地基）
  └─ P0-2 状态点统一 ─┬─ P0-3 报警阈值/事件
                      └─ P1-1 联锁 → P1-2 备用切换 → P1-3 仿真时钟
                                                          └─ P2-1 点表导出 + P2-2 双布局
```

每批提交前核对：`git diff -- <明确路径>` 只看本批文件；`git commit -- <明确路径>` 绕过索引；不碰工作区未跟踪文件。

---

## 附：本文档的证据来源

| 声称 | 来源 |
|---|---|
| skill 能力 / 边界 | 微信原文 `mp.weixin.qq.com/s/JeYQvo6L0WHV6dWE3IOM-Q`；GitHub `agentthink/scada-hmi-builder` README；两篇第三方评测（2026-11-07、11-18） |
| 本系统渲染栈 / 表数 | `docs/twin_tech_route.md` §1.1/§1.2（5 套渲染、15 张表） |
| 本系统画布 / 发布 / 绑定 | `docs/scene-editor.md`、`docs/iot-twin-integration.md` |
| 联锁/报警/仿真 0 命中 | `grep -rliE "联锁\|interlock\|报警\|alarm\|仿真\|simulation" --include=*.py --include=*.js --include=*.md .`（排除 _/db/.git/.venv/staticfiles/tmp/node_modules） |
| ISA-101 / 18.2 / IEC 62443 | 公开行业资料（HMI 屏幕设计层级配色、报警生命周期、工控安全凭据管理） |
