# 报表壳契约（v1.2，2026-10-30）

> **唯一来源 + 可执行规则**（2026-10-29 定稿 v1.0，2026-10-30 升 v1.2）：
> 后端 `dashboard/reports.py`、前端 `static/js/report.js` 的字段与语义都以此为准。
> **任何一方想改字段/加参数，先改本文件 → 再改两端 → 双方同步复验**，
> 不允许"先写一边再说"。
>
> `docs/reports.md` 是**实现口径说明 + 验收记录**（怎么算的、踩过什么坑、实测数字），
> **不是契约**。两者冲突时**以本文件为准**，并立刻把 `reports.md` 里对应的句子改掉
> —— 反过来"以 reports.md 为准"是不行的：那份文档连"实现细节"都写，
> 一旦让它压过契约，契约就成了摆设。
> （历史教训：v1.1 之后契约落后实现三处，而 `reports.md` 里写着"以 reports.md 为准"，
> 权威倒挂了一整天。v1.2 就是把这笔账补上。）
>
> 页面：`GET /app/report/`（独立页）；接口：`GET /api/v1/reports/<code>/`；
> 配置：`GET|PUT /api/v1/reports/settings/`（v1.2）。
> code 目前两个：`warehouse`（仓储）、`production`（生产）。
>
> **v1.2 变更（2026-10-30）**：① 仓储报表新增 `stale_days_source` /
> `stale_days_source_label`，并把 `stale_days` 的取值改为**三层优先级**
> （URL > 站点配置 `SiteConfig.stale_days` > 常量 30）；② 新增 `?format=csv` 导出；
> ③ 新增 `GET|PUT /api/v1/reports/settings/`。详见 §3.3 / §3.4 / §6。
>
> **v1.1 变更（2026-10-29）**：① 生产报表计划量窗口基准改为 `plan_start`
> （为空回退 `created_at`，新增 `plan_start_missing` warning 与
> `report.plan_window_basis`）；② 仓储报表新增 `?stale_days=` 呆滞阈值与
> `report.stale_days`。详见 §6。

## 0. 三条口径铁律（跟项目现有约定一致）

1. **混合单位不许相加换算**：数量直接求和可以（项目既有做法），但必须带 `flags: ["mixed_unit"]`
   和 warning；**比率类指标（达成率、周转率）在混单位时一律 `value: null` + `status: "unknown"` + hint 说明**，不许硬算。
2. **`null` 与 `0` 是两件事**：0 = 确实是 0；null = 不可算/无基准/无数据。前端 null 显示 `—` + hint。
3. **口径随响应一起下发**：每个 KPI / block 都带 `definition`（一句中文公式/口径），前端不自己写业务定义。
   所有数字必须能回答"分母是什么、窗口是什么、单位是什么"。

## 1. 响应结构（200）

```jsonc
{
  "report": {
    "code": "warehouse",
    "title": "仓储报表",
    "subtitle": "吞吐 · 呆滞 · 周转",
    "period": { "days": 30, "start": "2026-09-30", "end": "2026-10-29" },
    "generated_at": "2026-10-29T17:12:00+08:00",
    // 下面两个是**按报表不同**的条件字段（2026-10-29 加）：
    "stale_days": 30,              // 仅 warehouse：呆滞判定的年龄阈值（**本次生效值**）
    "stale_days_source": "site",   // 仅 warehouse（v1.2）：这个值是哪来的
                                   //   "query"   = URL ?stale_days= 临时覆盖
                                   //   "site"    = 站点配置 SiteConfig.stale_days
                                   //   "default" = 库里没配置过，回落常量 30
                                   //   ⚠ "default" 的语义是**没人配过**，不是"配成了 30"
    "stale_days_source_label": "站点配置", // 仅 warehouse（v1.2）：上者的中文文案
                                   //   后端给，前端不维护第二份映射表
    "plan_window_basis": "plan_start", // 仅 production：计划量窗口基准（plan_start，缺失回退 created_at）
    "scope": {
      "all": true,                 // true = 不受车间限制
      "workshops": [],             // 受限时的车间 code 列表
      "labels": []                 // 对应中文名，如 ["制袋车间"]
    },
    "definitions": [               // 页面顶部"口径"区，可选展示
      { "key": "turnover_days", "label": "库存周转天数", "unit": "天",
        "formula": "期末库存量 ÷ (窗口出库量 ÷ 窗口天数)，以期末代替平均，属估算" }
    ]
  },
  "kpis": [
    {
      "key": "sku_count",
      "label": "物料种类",
      "value": 8,
      "unit": "种",
      "status": "ok",              // ok | empty（确实没有数据）| unknown（不可算，value=null）
      "definition": "按 material_code 去重",
      "hint": null,                 // status != ok 时必填，给用户可执行的解释
      "flags": []                   // ["mixed_unit"] 之类
    }
  ],
  "blocks": [
    {
      "kind": "trend",              // trend | bars | table
      "key": "io_trend",
      "title": "出入库吞吐",
      "unit": "（混合单位）",
      "definition": "按流水日期分组，缺失日补 0；数量直接求和，不做单位换算",
      "flags": ["mixed_unit"],
      "x": ["2026-09-30", "..."],
      "series": [
        { "name": "入库", "data": [1, 2], "type": "bar" },
        { "name": "出库", "data": [0, 1], "type": "bar" }
      ]
    },
    {
      "kind": "bars",
      "key": "stock_by_warehouse",
      "title": "各仓库存量",
      "unit": "（混合单位）",
      "definition": "按仓库聚合 Inventory.quantity",
      "items": [ { "label": "原料仓", "sublabel": "WH-RAW", "value": 1200.5 } ]
    },
    {
      "kind": "table",
      "key": "stale_materials",
      "title": "呆滞物料 Top 10",
      "unit": "",
      "definition": "当前有库存、窗口内无出库流水的物料；停滞天数 = 今天 − 最近一条出库流水日期；无流水显示 null",
      "columns": [
        { "key": "material_code", "label": "物料编码", "align": "left" },
        { "key": "quantity", "label": "数量", "align": "right" },
        { "key": "last_out", "label": "最近出库", "align": "left" },
        { "key": "days_idle", "label": "停滞天数", "align": "right" }
      ],
      "rows": [
        { "material_code": "M-PE-01", "quantity": 120, "unit": "kg",
          "last_out": null, "days_idle": null }
      ]
    }
  ],
  "warnings": [
    { "code": "mixed_unit", "severity": "warn",
      "message": "库存/流水存在多种单位（kg/个/米/万个），总量已直接求和，不可用于换算或成本计算。" },
    { "code": "no_data", "severity": "info", "message": "窗口内没有任何出入库流水。" }
  ]
}
```

## 2. 两个报表的最小内容（v1 验收范围）

### warehouse（仓储）

KPI（固定 7 个，顺序即展示顺序）：
1. `total_qty` 当前库存总量（混合单位时 flags=mixed_unit，hint 说明不可换算）
2. `sku_count` 物料种类（去重 material_code）
3. `warehouse_count` 仓库数
4. `inbound_qty` 窗口入库量（StockMovement INBOUND 求和；混合单位同上）
5. `outbound_qty` 窗口出库量
6. `turnover_days` 库存周转天数 = 期末库存量 ÷ (窗口出库量 ÷ 窗口天数)；窗口出库=0 → null + "窗口内无出库，不可计算"；必须 `flags:["estimated"]`
7. `stale_sku_count` 呆滞物料数（当前有库存且**最近 `stale_days` 天内**无出库流水；
   `stale_days` 见 §3.1 的三层优先级，默认 30，夹 1..365）

blocks（固定 3 个）：
- `io_trend`（trend，入库/出库两条 bar，按天补 0）
- `stock_by_warehouse`（bars，各仓库存量，取 top 8，其余合并为"其他"；空仓也要出现）
- `stale_materials`（table，Top 10，按停滞天数降序、无流水排最前；列至少：编码/名称/数量/单位/最近出库/停滞天数；判据同上，阈值 = `stale_days`）

### production（生产）

KPI（固定 6 个）：
1. `plan_qty` 计划量（窗口归属：`plan_start` 落在窗口的工作单；`plan_start`
   为空回退 `created_at`；`report.plan_window_basis="plan_start"`；混合单位 flags）
   —— **同一批工单**同时决定 2/3/5 的分子分母，不许各按各的窗口
2. `good_qty` 良品量（同一批窗口工单的 `WorkOrder.good_qty`）
3. `scrap_qty` 报废量（同一批窗口工单的 `WorkOrder.scrap_qty`）
4. `finished_wo` 完工工单数（窗口内 actual_end 落在窗口的 DONE 工单，不按计划窗口）
5. `achievement_rate` 达成率(%) = 良品 ÷ 计划 × 100；**混单位 → null + hint**；单单位才给数
6. `reported_qty` 报工量（只计末道工序产出，口径同 `counts_for_wo_output`）

blocks（固定 4 个）：
- `output_trend`（trend，报工量/良品量按天；只计末道工序）
- `workshop_achievement`（bars，各车间达成率 %，未派工/跨车间不摊派，口径同现有 charts 接口）
- `by_unit`（table，按计量单位：单位/工单数/计划量/良品量/达成率；单单位时达成率有值）
- `scrap_top`（table，报废率 Top 5，列：产品/报废率/报废量/完工量）

## 3. 数据口径 · 参数 · 导出与配置

- 一律复用现有口径函数，不许重写：
  - 仓储：`common.scope.scoped(Inventory, "location__warehouse__workshop", shared=True)`；
    `StockMovement` 走 `scoped(StockMovement, "workshop", shared=True)`（与流水列表页同口径）。
  - 生产：`mes.scoping.visible_work_orders()`、`scope_by_work_order(ReportRecord)`、
    `mes.services.counts_for_wo_output / last_step_ids`、`dashboard.metrics.achievement_by_unit`、
    `mes.scoping.workshop_map`。
- 时间窗：最后 N 天（含今天），按东八区；分组一律 `TruncDate(..., tzinfo=当前时区)` 或
  `timezone.localtime(...).date()`。
- 缺失日必须补 0（折线/柱状图不补零会连错点）。

### 3.1 查询参数表

| 参数 | 适用报表 | 默认 | 夹取 | 非法值 | 含义 |
|---|---|---|---|---|---|
| `days` | warehouse / production | 30 | 1..365 | 回落 30 | 报表统计窗口（趋势图天数、周转分母窗口） |
| `stale_days` | **仅 warehouse**（production 忽略、不报错） | 见下方优先级 | 1..365 | **回落站点配置**（见下） | 呆滞判定的年龄阈值：最近 N 天内有出库 → 不算呆滞 |
| `format` | warehouse / production | （不传） | — | **按 JSON 返回，不报错** | `csv` = 导出 CSV（§3.3）；其它值一律 JSON |

> `days` 与 `stale_days` **互相独立**：可以"看 90 天趋势、只判 30 天呆滞"。
> 两者都不许 500。
>
> **`stale_days` 的三层优先级（v1.2）**：
> `?stale_days=`（URL，临时覆盖）> `SiteConfig.stale_days`（站点配置，全厂默认）
> > 常量 30（配置读不出来时的兜底）。每层都夹 1..365。
> ⚠ URL 里的**非法值回落站点配置，不是硬跳 30**：用户手改 URL 写错时想说的是
> "给我这张报表"，不是"把全厂口径重置成默认"。
> 生效值来源随响应下发（`report.stale_days_source/_label`，见 §1）。
>
> **界面形态（v1.2，与 v1.1 的设想不同）**：仓储报表的阈值是**数字输入框（1–365）
> + 「保存」按钮**，保存写进 `SiteConfig.stale_days`、全站生效。
> **不做 30/60/90 下拉，也不做即时生效** —— 即时生效会让"从 30 改成 45"的过程中
> 先写入一次 `4`（全厂报表瞬间按 4 天判定）。临时试值请用 URL `?stale_days=`。
>
> **控件细节（v1.2 内补，2026-10-30，报表触摸屏 #142）**：输入框用 `type=text` +
> `inputmode=numeric` + `pattern="[0-9]*"`，**不用 `type=number`**（原生上下箭头热区
> 约 12px，触摸不合格）；旁边配四个步进按钮 `−5 / −1 / +1 / +5`，点击**只改输入值、
> 不自动保存**，写入仍只由「保存」按钮触发一次。范围 1–365 的 `min`/`max` 取自
> `GET /api/v1/reports/settings/`（不许写死）；⚠ `type=text` 下浏览器**不校验**
> `min`/`max` 属性（它们只作声明），真正的夹取在前端 `stepStale()`，以后端下发为准。
>
> ⚠ **待验项（#142，写法按"可判定"要求）**：**工具行全部可点控件**
> （报表切换 2 + 时间窗 3 + 步进 4 + 保存 1 + 刷新/导出/打印 3 = **13 个**）
> 在 `(pointer: coarse)` 或 `max-width:1366px` 下热区 **≥ 44×44 CSS px**
> （触摸最小目标；2026-10-30 裁决把范围从"4 步进 + 保存"扩到整个工具行）。
> **谁验**：fv-report-export（前端实现方）；**验什么**：工控机 / 触摸屏真机上逐个控件的
> `getBoundingClientRect()` 宽高 + **手指连点 +1 / −1 各 20 次的误触与丢点，并记录
> 两次点击间隔（ms）**（任务 #144）—— 间隔只用于区分布局问题与事件问题：
> 误触多 = 间距不够（调 `gap`/`min-width`）；丢点多且集中在 <300ms = 被当双击或被
> 惯性滚动吞掉（改布局没用）。**什么算过**：**13 个宽高均 ≥44 且误触 0、丢点 0**。
> "重试一次就过了"不算通过 —— 那是假绿最常见的入口。
> 未通过则只调布局，**不动接口**（本文其余部分与响应字段不受影响）。
> （阈值输入框同为触摸热区，量测时一并记录并把 ≥44 当同样的硬要求；但**不计入**上面的 13，
> 计数口径以 **13** 为准，与 #144 台账保持同一句话。）
>
> 注①：CSS 已给 `.rpt-step` / 输入框 / 保存按钮声明 `min-width|min-height: 44px`，
> headless 也已实测这些热区 ≥44 —— 但那只证明**几何**；"真机手指点得准"是**手感**，
> 两者不能互相替代（同一句教训的另一种形态：**声明 ≠ 事实**）。
> 注②：因此本条**默认未验**；#144 真机走查完成前，任何"几何 ≥44"的数字都不构成通过。

### 3.2 warnings code 表

| code | severity | 含义 |
|---|---|---|
| `mixed_unit` | warn | 跨计量单位直接求和/比率不可算 |
| `no_data` | info | 窗口内没有流水/工单/报工 |
| `plan_start_missing` | info | N 张工单没有计划开始时间（plan_start），已按创建时间（created_at）归属到窗口（**仅 production**） |
| `block_failed` | warn | 某块取数失败已降级 |
| `report_failed` | warn | 整页取数失败已降级 |

- 未知 code：404 `{"detail": "未知报表"}`。
- 鉴权：登录态 + 只读角色可读（与 charts 接口一致）；未登录 403/302 由全局处理。

### 3.3 CSV 导出（v1.2，`?format=csv`）

```
GET /api/v1/reports/<code>/?days=30&stale_days=45&format=csv
-> 200  Content-Type: text/csv; charset=utf-8
        Content-Disposition: attachment; filename="<code>_report_YYYYMMDD_HHMM.csv"
        正文以 UTF-8 BOM（EF BB BF）开头
```

- **只在同一个端点上加参数，不新增第二个报表端点**：导出必须与页面**同一次取数、
  同一份 payload**。另开一个导出端点等于允许"导出自己再组装一遍"，
  两套逻辑一定分叉，而没人会去核对文件。
- **不引 `openpyxl` / 不做 .xlsx**：新依赖要登记 `common/checks.py::OPTIONAL_DEPS`
  并扩大部署面；CSV + BOM 在 Excel 双击即可正确显示中文。
- **四列固定长表**：`区块,指标,数值,单位`，一行一个数值。
  KPI 的区块名固定为「关键指标」，其余取 block 的 `title`。
  行数 = `len(kpis) + Σtrend(len(x)×len(series)) + Σbars(len(items)) + Σtable(len(rows)×len(columns))`。
- **`null` 写成空串，不是 0**：与 §0 铁律 2 一致，导出后仍要能区分"不可算"与"确实是 0"。
- **文件名纯 ASCII**：`<code>_report_YYYYMMDD_HHMM.csv`（中文文件名在部分浏览器/下载器
  会乱码或截断；报表中文名写在文件内的说明段里）。
- **末尾 ≤5 行 `#` 说明段**（CSV 无标准注释语法，选破坏面最小：末尾 + ≤5 行 + `# ` 前缀）：
  - **第一行必须是** `# 本文件共 N 行数据（…）`，N = **实际写出去的数据行数**
    （不含表头、不含本段）。用途：`<a download>` 触发下载时后端若 5xx，
    浏览器仍会把错误 JSON 存成 `.csv`；我们**不加探活**（会让最重的聚合查询翻倍），
    改为让假文件**可发现** —— 用户数一眼 Excel 行数就能对出来。
    ⚠ N 必须来自"真正写出去那批 rows 的 `len()`"，**不许另起一次 count 查询**：
    两次统计在并发下会不一致，而不一致的样子正好长得像"文件被截断"，比不写更糟。
  - 其余行写：报表名/期间/生成时间、本次生效的呆滞阈值与来源、`null` 语义、本段行数。
- **RFC 4180 转义**：含逗号/引号/换行的单元格由引号包裹、内部引号双写。
- `format` **只认 `csv`**：其它值（`xlsx`、大小写变体、写错）**按 JSON 返回、不报错**。
  未知 `code` 仍 404 `{"detail":"未知报表"}`。

#### ⚠ `?format=` 与 DRF 内容协商（有意为之，不要"修"）

DRF 默认把 `?format=` 当成"换渲染器"的指令，`filter_renderers` 找不到
`format=="csv"` 的渲染器会 **`raise Http404`**，而协商发生在 `APIView.initial()`
——即**视图函数执行之前**。所以本实现自定义了 `content_negotiation_class`
（让 `filter_renderers` 不筛不抛），`?format=` 由视图自己判断。

- 为什么不用"注册一个 CSVRenderer"：renderer 拿不到 `request`；
  且它**解决不了 `?format=xlsx` 仍会 404**（本节要求非 csv 一律按 JSON）。
- **副作用（有意）**：`?format=api` 不再返回 DRF 的 browsable HTML，按 JSON 返回。
  想点着调试接口请用前端页面或 `/admin/`，**不要把它"修"回 browsable**。

### 3.4 设置端点（v1.2）：呆滞阈值「改得动、记得住」

```
GET /api/v1/reports/settings/
  -> 200 {"stale_days": 30, "source": "site"|"default",
          "source_label": "站点配置"|"系统默认", "min": 1, "max": 365}
PUT /api/v1/reports/settings/   body {"stale_days": 45}
  -> 200 与 GET **完全同形状**（写入后的最终状态）
  -> 403 {"detail": "只有管理员能改呆滞阈值"}
  -> 400 {"detail": "呆滞阈值必须在 1~365 天之间（收到：366）"}
         {"detail": "请提供 stale_days（呆滞阈值，1~365 的整数）"}
```

- **读**：任何登录用户（报表页要显示"本次生效 N 天"）。
- **写**：**仅 `is_superuser`**（沿用 `common/views.py::menu_layout` 的既有判定）。
  只读角色更早被 `common.api.DenyReadonlyRoleWrites` 拦掉。
- **`source: "default"` 的语义是"库里没配置过"**，不是"配成了 30"——
  设置页据此提示"当前是系统默认"，排查"为什么是 30"时能立刻停止怀疑配置被改过。
- **`min`/`max` 必须从 GET 读，前端不许写死 1/365**（以后调范围只改后端）。
- **非法值：读宽容、写严格 —— 两条路径语义相反，别"统一"**：

  | 路径 | 非法值（`0` / `366` / `abc` / 空） | 为什么 |
  |---|---|---|
  | **读**：报表 `?stale_days=` | **回落站点配置**（配置也读不到才回落 30），出报表 | 用户手改 URL 写错时想说的是"给我这张报表"，不是"把全厂口径重置成默认" |
  | **写**：`PUT /settings/` | **400，绝不夹取**，不落库 | 他明确在说"设成 0"；静默夹成 1 再返回 200、页面显示 1 而他以为设成了 0，是最坏的失败方式 |

  写路径的 400 文案必须带**允许范围**与**实际收到的值**。
- **路由顺序**：`api/v1/reports/settings/` 必须注册在 `api/v1/reports/<str:code>/`
  **之前**，否则被 `<str:code>` 通配吃掉（`code="settings"` → 404 未知报表）。

## 4. 错误与降级

- 后端任何单块算不出来，不许整个 500：该块降级为 `status:"unknown"` / 空 rows + warning。
- 前端接口失败：保留上次成功数据 + 顶部"数据中断"横幅（同仓库大屏）；无历史数据时显示空态，不白屏。
- ECharts 未加载：trend/bars 块降级为纯文本表格（不能白屏），其余块照常。

## 5. 前端渲染约定

- 颜色一律从 CSS 变量取（`--accent/--ok/--warn/--danger/--text-3/--line`），JS 里不写第二份色值。
- 数字格式：整数原样、非整数保留 1 位；≥100000 可缩写为「万」但**必须带 title 原值**。
- null 一律显示 `—`，并把 `hint`/`definition` 放到 `title` 与块底部说明里。
- 每个 KPI 卡必须有"口径"入口（`<details>` 或 `title`），不许只给数字。
- 页面支持独立页（`/app/report/`）与将来 SPA 内嵌（同一个 `_report_body.html` + `MESReport.mount()`）。
- 打印：`@media print` 隐藏操作区、强制浅色、保留生成时间与口径。
- 无轮询：报表不是实时页，只有手动刷新 + `generated_at` 展示（符合热路径规则）。

## 6. 变更记录

### v1.2（2026-10-30）—— CSV 导出 + 呆滞阈值可配置

**① 仓储报表 `stale_days` 从"查询参数"升级为"三层优先级的可配置口径"**

| 项 | v1.1 | v1.2 |
|---|---|---|
| 取值来源 | 仅 `?stale_days=`，默认 30 | **URL > `SiteConfig.stale_days` > 常量 30**（每层夹 1..365） |
| URL 非法值 | 回落 30 | **回落站点配置**（配置读不出来才回落 30） |
| 来源可见性 | 无 | `report.stale_days_source`（`query`/`site`/`default`）+ `_label`（中文） |
| 界面 | 设想 30/60/90 下拉 | **数字输入框 + 保存按钮**（写 `SiteConfig`，全站生效，非即时生效） |
| 站点配置读失败 | — | 回落常量 30 + warning，**报表绝不整页 500**；只读不写（不用 `get_or_create`） |

迁移：`common/0011_siteconfig_stale_days`（**只加一列**，不改既有列）。

**② 新增 `?format=csv` 导出**：见 §3.3。不新增端点、不加 `openpyxl`、
长表四列、BOM、ASCII 文件名、末尾 ≤5 行 `#` 说明（第一行声明数据行数）。
`?format=api` 不再返回 browsable HTML，属有意为之。

**③ 新增 `GET|PUT /api/v1/reports/settings/`**：见 §3.4。写仅 superuser，非法值 400。

**④ 后台可改性**：`SiteConfigAdmin.fieldsets` 补「报表」组（`fields` 是白名单，
不登记的话字段在后台**静默不存在**），并加机器守卫反查
（`dashboard/tests_reports.py::SiteConfigAdminFieldsetTests`）。

**明确不做**：xlsx（可选依赖 + 部署面）、把 CSV 改成宽表（长表保证一格数字不丢）、
导出探活（会让最重聚合翻倍）、即时生效的阈值输入（会在打字过程中写脏值）。

### v1.1（2026-10-29）—— 计划量窗口改 plan_start + 仓储呆滞阈值 stale_days

**① 生产报表计划量窗口基准：`created_at` → `plan_start`**

| 项 | v1.0 | v1.1 |
|---|---|---|
| 计划量归属 | 工单创建时间（created_at）落在窗口 | **计划开始时间（plan_start）落在窗口** |
| plan_start 为空 | 无 | **回退 created_at 并计入**，发 `plan_start_missing`(info) |
| 两者都不在窗口 | 不计（按 created） | 不计 |
| 响应声明 | 无 | `report.plan_window_basis: "plan_start"` |
| 受影响指标 | plan_qty / good_qty / scrap_qty / achievement_rate / by_unit / scrap_top 共用**同一批工单**；finished_wo 仍按 actual_end | 同左，集合换成新口径 |

实测数据（2026-10-29 17:45，全厂）：工单 88 张，plan_start 非空 80、为空 8；
30 天窗口计划量：按 plan_start = **111,879**，按 created_at = 280,759。
**改口径后数字会大幅变化，属预期，不是 bug。** 前后端都不得"修正"成旧值。

**② 仓储报表呆滞阈值 `?stale_days=`**

- 新参数：默认 30，夹 1..365，非法回落 30；仅 warehouse 生效，production 忽略且不报错。
- 影响 `stale_sku_count` KPI 与 `stale_materials` Top10；判据 = 当前有库存 且
  最近 `stale_days` 天内无出库流水。
- 响应声明：`report.stale_days`；相关 `definition` 文案写明阈值。
- 与 `days` 互相独立（趋势窗口 ≠ 呆滞阈值）。
