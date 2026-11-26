# 报表壳后端（仓储 / 生产）

> 契约唯一来源：`docs/report_contract.md`（**v1.2，2026-10-30**）。本文是**实现口径说明 +
> 验收记录**（怎么算的、踩过什么坑、实测数字），**不是契约**；两者冲突时以契约为准，
> 并立刻改掉本文里对应的句子，不允许"先写一边再说"。
>
> v1.2 的三处新增（`stale_days_source(_label)`、`?format=csv`、`/reports/settings/`）
> **已折回契约**（§1 / §3.3 / §3.4 / §6），不再有"以本文为准"这种权威倒挂。
> 本文保留更细的实现理由与取舍（尤其 §1.5 的 DRF 内容协商坑、§7 的已知取舍）。
>
> 页面：`GET /app/report/`（独立页，不 extends base.html；内容 `_report_body.html` +
> `report.css` + `report.js`）
> 菜单：`dashboard/roles.py::MENUS["report"]` + `static/js/app.js::PAGES.report`
> （href 型整页跳转；两处必须成对，缺一边就是"菜单看得见点进去空白"或"页面存在但找不到"）
> 接口：`GET /api/v1/reports/<code>/`，`code ∈ {warehouse, production}`；
> 参数：`?days=N`（两表通用）+ `?stale_days=M`（**仅仓储**，v1.1）+ `?format=csv`（导出，v1.2）
> 配置：`GET|PUT /api/v1/reports/settings/`（呆滞阈值的站点配置，**仅管理员可写**，v1.2）
> 实现：`dashboard/reports.py`；路由：`dashboard/urls.py`（additive）
> 测试：`dashboard/tests_reports.py`（63 条：v1.0 21 + v1.1 10 + v1.2 32）
> + Lead 真浏览器验收（v1.0：36 条断言，8847 与 8000 各跑一遍）。
> **v1.1 的「呆滞阈值 30/60/90 下拉」这个说法已经作废**（2026-10-30，v1.2）：
> 现在的实现是**数字输入框 + 「保存」按钮**，写 `SiteConfig.stale_days`、
> 全站生效，见 §1.6。照旧文档改回去会得到"改 45 的过程中先写 4"的即时生效行为。
> v1.2 的导出按钮与阈值设置面板由前端同事实现（92 条真浏览器断言全过），
> 后端只保证接口层。

---

## 1. 契约摘要（响应结构）

一次请求返回整页，`generated_at` 只有一个（KPI 与图必须同一时刻的数）：

```jsonc
{
  "report": {
    "code": "warehouse", "title": "仓储报表", "subtitle": "吞吐 · 呆滞 · 周转",
    "period": { "days": 30, "start": "2026-09-30", "end": "2026-10-29" },
    "generated_at": "2026-10-29T17:12:00+08:00",
    // 按报表不同的条件字段（v1.1 加）：
    "stale_days": 30,                  // 仅 warehouse：呆滞判定阈值（生效值）
    "stale_days_source": "site",       // 仅 warehouse：这个阈值是哪来的（v1.2）
                                       //   query=URL 参数 / site=站点配置 / default=系统默认
    "stale_days_source_label": "站点配置",  // 仅 warehouse：上者的中文（v1.2，前端直接用）
    "plan_window_basis": "plan_start", // 仅 production：计划量窗口基准
    "scope": { "all": true, "workshops": [], "labels": [] },
    "definitions": [ { "key", "label", "unit", "formula" } ]
  },
  "kpis":     [ { "key","label","value","unit","status","definition","hint","flags" } ],
  "blocks":   [ { "kind","key","title","unit","definition","flags", ... } ],
  "warnings": [ { "code","severity","message" } ]
}
```

三条铁律（与项目既有约定一致）：

1. **混单位不许相加换算**：数量直接求和可以，但必须 `flags: ["mixed_unit"]` + warning；
   比率类（达成率 / 周转天数）混单位一律 `value: null`、`status: "unknown"`、`hint` 说明。
2. **`null` 与 `0` 是两件事**：0 = 确实是 0；null = 不可算（无基准 / 混单位 / 无数据）。
3. **口径随响应下发**：每个 KPI / block 都带 `definition`（一句中文公式），前端不自己写业务定义。

### 状态

- `ok`：有数据且可算。
- `empty`：确实没有数据（`value` 仍可能是 0，`hint` 必填）。
- `unknown`：不可算，`value: null`，`hint` 必填。

### 权限与范围

- 登录态 + 只读角色可读（与 charts 接口同一套：`IsAuthenticated` + `DenyReadonlyRoleWrites`，
  后者只拦写，GET 不受影响）。未登录由全局处理成 401/403。
- 数据范围不在这里另写一套：仓储走 `common.scope.scoped(...)`，生产走
  `mes.scoping.visible_work_orders() / scope_by_work_order()`。
- `scope.all=true` = 不限车间（管理层/超管）；受限时 `workshops`/`labels` 给出车间 code 与中文名。

### 时间窗

- 最后 N 天（**含今天**），东八区（`Asia/Shanghai` / `USE_TZ=True`）。
- 分组一律 `TruncDate(..., tzinfo=当前时区)` 或 `timezone.localtime(...).date()`
  —— 直接用 `__date` 会按 UTC 切分，北京时间 08:00 的流水会被算到前一天。
- 缺失日必须补 0（趋势块 x 轴 = 窗口内每一天，series 等长）。
- `days`：默认 30，夹 `1..365`；非数字回落 30，**绝不 500**。
- `stale_days`（v1.1，仅仓储）：呆滞判定阈值，默认 30，夹 `1..365`；非数字回落 30。
  与 `days` **互相独立** —— "看 90 天趋势、只判 30 天呆滞"是合法的；生产报表忽略该参数。
- **`stale_days` 的取值优先级（v1.2）**：
  `?stale_days=`（URL，临时覆盖）> `common.SiteConfig.stale_days`（站点配置，全厂默认）
  > 常量 `STALE_DAYS_DEFAULT=30`（配置读不出来时的兜底）。
  每一层都夹 `1..365`。**URL 里的非法值（`abc`/空串）回落到站点配置，不是硬跳 30** ——
  用户手改 URL 写错时想说的是"给我这张报表"，不是"把全厂口径重置成默认"。
  响应里用 `report.stale_days_source` 说明这次生效的值来自哪一层，
  `report.stale_days_source_label` 给中文（前端不维护第二份映射表）。
  读站点配置全程容错（列还没迁移 / 表被删 / 查询异常 → 回落 30 并记 warning），
  **报表页宁可退化，不许白屏**；且只读不写（用 `filter().first()` 而不是 `load()`，
  免得一次 GET 顺手 `get_or_create` 写库）。

### 错误与降级

- 未知 `code` → `404 {"detail": "未知报表"}`（不返回空报表：空报表与"code 不存在"无法区分）。
- 单个 KPI 取数失败 → 该 KPI `status:"unknown"` + hint，其余照常。
- 单个块取数/组装失败 → 该块保留结构但数据清空 + warning（`block_failed`），其余照常。
- 整页兜底：任何未预期异常都降级为 `warnings` + 空 KPI/块（`report_failed`），不整页 500。

---

## 1.5 CSV 导出（v1.2，`?format=csv`）

```
GET /api/v1/reports/<code>/?days=30&stale_days=45&format=csv
-> 200  Content-Type: text/csv; charset=utf-8
        Content-Disposition: attachment; filename="warehouse_report_20261029_1832.csv"
        正文以 UTF-8 BOM（EF BB BF）开头
```

**只在同一个端点上加参数，不新增第二个报表端点。** 理由是本项目的铁律：
两处显示同一批指标只能有一份组装逻辑。导出如果自己再取一次数、再组一遍，
页面 7 种呆滞、文件 9 种只是时间问题，而且**没人会去核对文件**。

要点：

- **不引 `openpyxl` / 不做 .xlsx**：新依赖要登记 `common/checks.py::OPTIONAL_DEPS`
  并扩大部署面；CSV + BOM 在 Windows/Excel 双击就能正确显示中文，够用。
- **四列固定**：`区块,指标,数值,单位`（长表，一行一个数值）。
  区块 = block 的标题，KPI 区块名固定为「关键指标」，指标 = 该数值的完整含义。
  摊法（行数公式，测试按它独立算预期）：
  `len(kpis) + Σtrend(len(x)×len(series)) + Σbars(len(items)) + Σtable(len(rows)×len(columns))`。
- **`null` 写成空串，不是 0**：与契约 §0 同一条铁律，导出后仍要能区分"不可算"与"确实是 0"。
- **BOM 放在最前面**：没有 BOM 时 Excel（Windows）会按系统 ANSI（GBK）解码，
  中文全乱码，且**只有双击打开才复现**（浏览器预览看不出来）。
- **文件名纯 ASCII**：`<code>_report_YYYYMMDD_HHMM.csv`。中文文件名要 RFC 5987 的
  `filename*=UTF-8''...`，各家浏览器/下载器解码不一致（乱码或截断成 "download"）；
  中文报表名写在 CSV 第二行注释里。
- **末尾 ≤5 行 `#` 口径注释**：CSV 没有标准注释语法，只能选破坏面最小的方案 ——
  放**末尾**（放顶部会把表头挤到第二行，透视表会带进脏行）、限 **5 行**、每行以 `# ` 开头。
  **第一行是「本文件共 N 行数据（Excel 里是第 2–N+1 行）」**，其余含报表名/期间/生成时间/
  **本次生效的呆滞阈值与来源**。
  为什么要有这个 N：下载走 `<a download>`（不用 fetch+blob，免得整表进内存），
  而 `download` **不看 `Content-Type`** —— 后端若在点击那一瞬间 500，
  浏览器会把错误 JSON **存成 .csv**，用户双击得到一个"看着是表格、其实一行都不是"的文件。
  加探活能挡住，但要把最重的那次聚合查询翻倍，不换这笔；所以让假文件**可发现**：
  文件自己声明应该有多少行数据，数一眼 Excel 行数就能对出来。
  ⚠ `N` 必须来自**同一份 rows** 的 `len()`，不能另跑一次 count（两次统计在并发下不一致，
  而不一致的样子正好长得像"文件被截断"，比没有这一行更糟）。
  有测试钉着（`test_comment_declares_exact_data_row_count`，仓储与生产各一条）。
- **单元格转义按 RFC 4180**（`csv` 模块默认规则 + `io.StringIO(newline="")` +
  `lineterminator="\r\n"`）。含逗号/引号/换行的文案会被引号包裹、内部引号双写。
- `format` **只认 `csv`**：其它值（`xlsx`、写错、大小写变体）**按 JSON 返回，不报错** ——
  手抖打错一个字母不该变成一次看起来像接口坏了的 404。未知 `code` 仍 404 `{"detail":"未知报表"}`。
- 导出与页面**同一次取数**：降级页（`warnings` + 空块）也照样导，导出的是一张
  只有表头和注释的 CSV —— 比 500 或静默空文件都好。

### ⚠ `?format=` 与 DRF 内容协商（踩过的坑，改代码前先读）

DRF 默认把 URL 上的 `?format=` 当成"换一个渲染器"的指令：
`DefaultContentNegotiation.select_renderer` → `filter_renderers(renderers, "csv")`，
没有 `format=="csv"` 的渲染器时**直接 `raise Http404`**。
而这个协商发生在 `APIView.initial()`，也就是**视图函数执行之前** —— 不处理的话
`?format=csv` 会在我们的代码跑起来之前就 404（而且是和"未知报表"无关的 404，
排查时极易误判成路由写错）。

这里**没有**加 CSV renderer，而是自定义了 `ReportFormatNegotiation`
（把 `filter_renderers` 改成不筛不抛），`?format=` 由视图自己判断。两个理由：
renderer 拿不到 request（"哪些参数生效"塞不进去）；而且 renderer 方案下
`?format=xlsx` 仍会 404，与上面"其它值按 JSON"的要求冲突。

**副作用（有意，不要"修"）**：`?format=api` 不再返回 DRF 的 browsable HTML，
和其它未知 format 一样返回 JSON。想在浏览器里点着调试接口的人，直接用
`/admin/` 或前端页面，别依赖 browsable API。

---

## 1.6 设置端点（v1.2）：呆滞阈值「改得动、记得住」

```
GET /api/v1/reports/settings/
  -> 200 {"stale_days": 30, "source": "site"|"default",
          "source_label": "站点配置"|"系统默认", "min": 1, "max": 365}
PUT /api/v1/reports/settings/   body {"stale_days": 45}
  -> 200 与 GET **完全同形状**（写入后的最终状态，前端可直接覆盖本地 state）
  -> 403 {"detail": "只有管理员能改呆滞阈值"}
  -> 400 {"detail": "呆滞阈值必须在 1~365 天之间（收到：366）"}
         {"detail": "请提供 stale_days（呆滞阈值，1~365 的整数）"}
```

- **读**：任何登录用户（报表页要显示"本次生效 N 天"）。
- **写**：**仅管理员**。沿用本项目既有判定 `request.user.is_superuser`
  （同 `common/views.py::menu_layout`）—— 这是**全厂一份**的口径，一个人改掉所有人的
  报表数字都会变，而且没人知道是谁什么时候改的。只读角色更早被
  `common.api.DenyReadonlyRoleWrites` 拦掉（返回它自己的文案）。
- **`source` 为什么 `default` 也要下发**："库里存着 30"和"库里没这一行、回落常量 30"
  对用户是同一件事，对排障不是。看到 `default` 才知道"没人配过"。
- **`min`/`max` 从 GET 读，前端不要写死 1/365**：以后调范围只改后端。
- **非法值一律 400，绝不静默夹取**：读接口（报表）对非法 URL 值是宽容的（回落），
  写接口是严格的 —— 项目约定在说"把阈值设成 0"，静默夹成 1 再返回 200，
  页面显示 1 而他以为设成了 0，这是本项目最忌讳的"静默改值"。
  文案必须带出允许范围与**实际收到的值**。
- 落库走 `SiteConfig.load()`（单例，pk 永远 1）；`SiteConfig.stale_days` 上还有
  `MinValueValidator(1)/MaxValueValidator(365)`，但 **validators 只在表单/序列化器层生效，
  数据库不校验** —— 报表侧读出来还要再夹一次（见 §时间窗）。
- 路由注册顺序：`api/v1/reports/settings/` 必须排在 `api/v1/reports/<str:code>/`
  **之前**，否则被 `<str:code>` 通配吃掉（`code="settings"` → 404 未知报表）。
  这条有测试钉着（`test_settings_route_is_not_shadowed_by_code_route`）。

### 界面约定（2026-10-30，前端已按此实现并验收；改之前先读）

- **全站默认值只有一个存放处**：`SiteConfig.stale_days`（单行，全厂一份）。
- **交互是「数字输入框 + 保存按钮」，不是 30/60/90 下拉，也不做即时生效**。
  原因很具体：即时生效意味着用户从 30 改成 45 的过程中，输入框先出现 `4`，
  后端就**先写了一次 4**（全厂报表瞬间按 4 天判定）。
  这也意味着**改完必须点保存**——这是有意的摩擦，不是没做好。
- **控件细节（2026-10-30，#142 报表触摸屏）**：输入框是 `type=text` +
  `inputmode=numeric` + `pattern="[0-9]*"`，**刻意不用 `type=number`**
  —— 原生上下箭头热区约 12px，手指点不准（这条是触摸屏真机需求，不是风格偏好）。
  旁边四个步进按钮 `−5 / −1 / +1 / +5`（`type=button`，键盘可 Tab 达），
  **点击只改输入值、不自动保存**；写入仍然只有「保存」一次。
  范围来自 `GET /settings/` 的 `min`/`max`（不写死 1/365）；
  ⚠ `type=text` 下浏览器**不校验** `min`/`max` 属性，真正夹取在 `report.js::stepStale()`。
- **⚠ 待验项（#142）**：**工具行全部可点控件** —— 报表切换 2 + 时间窗 3 + 步进 4 +
  保存 1 + 刷新/导出/打印 3 = **13 个**，在 `(pointer: coarse)` 或 `max-width:1366px` 下
  热区都要 **≥ 44×44 CSS px**。
  谁验：fv-report-export；验什么：工控机/触摸屏真机逐个控件的
  `getBoundingClientRect()` 宽高 + 手指连点 +1/−1 各 20 次的**误触与丢点，并记录两次点击间隔（ms）**
  （任务 #144）；间隔只用于区分布局问题与事件问题：误触多=间距不够（调 `gap`/`min-width`），
  丢点多且集中在 <300ms=被当双击或被惯性滚动吞掉（改布局没用）。
  什么算过：**13 个宽高均 ≥44 且误触 0、丢点 0**；"重试一次就过了"不算通过。
  未通过只调布局，**不动接口**。
  注①：CSS 已声明 `min-width|min-height: 44px`、headless 实测也 ≥44，
  但那**只证明几何**；"真机手指点得准"是**手感**，两者不能互相替代。
  注②：所以本条**默认未验**；#144 真机走查完成前，"几何 ≥44"的数字不构成通过。
  为什么要写这么死：**判据弱于验收要求 = 假绿**——只验 5 个按钮时，
  剩下 8 个控件哪怕全 30px，这条也会被勾成"通过"。
  （阈值输入框同为触摸热区，一并量测、同样要求 ≥44；但**不计入**上面的 13，
  计数口径以 **13** 为准，与 #144 台账保持同一句话。）
  → **真机走查按 `docs/report_touch_acceptance.md` 执行**（一页纸台账：三步分段 + 三段可粘脚本 + 回填区 + 通过判据）。
- **临时覆盖走 URL `?stale_days=`**，不改站点配置。界面显示形如
  「本次生效 90 天（来自 URL 参数），全站默认 45 天」。
- **输入了但没点保存时**，界面必须说明「数据仍按 M 天判定」——
  否则用户会以为输完就生效了（"看起来改了、其实没改"是最坏的失败方式）。
- 前端有一个**要保留的自证链**：没有 URL 覆盖值时**故意不发** `stale_days`，
  让后端用站点配置。这样"保存 45 → 就地重载（不带参数）→ 响应 `stale_days=45`
  → 口径文案变『最近 45 天内』"能自己证明保存生效，而不是被前端钉住的旧值。
  **后端不要为了"更显式"要求前端必须带这个参数**，那会把这条自证链弄断。
- 非管理员点保存 → 403，界面应禁用保存并提示可用 `?stale_days=` 临时覆盖。
- **演示口径（2026-10-30 裁定，长期不变）**：演示库 `SiteConfig.stale_days = 30`
  （= 代码常量与迁移的 default）。**要展示其它阈值请用 `?stale_days=`，不要改全站值。**
  理由：改全站值演示完就忘了改回来，下一个人看到 45 会以为"默认就是 45"，
  而看到 30 的人也会怀疑"是不是没保存成功"；跟着默认走最不容易误判。
  另外 `?stale_days=` 临时覆盖**正是这套三层优先级存在的意义**——
  给一个人看 90 天口径不需要动全厂。

---

## 2. 仓储报表（`warehouse`）

数据源（**复用现有口径，不重写**）：

- 库存：`scoped(Inventory, "location__warehouse__workshop", shared=True)`
  —— 与库存列表页同口径（规则 R0：`workshop=''` 全厂共用数据对所有车间可见）。
- 流水：`scoped(StockMovement, "workshop", shared=True)` —— 与出入库流水页同口径。
- 仓库清单：`scoped(Warehouse, "workshop", shared=True)`（用于"空仓也要出现"）。

### KPI（固定 7 个，顺序即展示顺序）

| # | key | 名称 | 公式 / 分母 / 窗口 | 单位 | 不可算条件 |
|---|---|---|---|---|---|
| 1 | `total_qty` | 当前库存总量 | Σ `Inventory.quantity`（当前时点，可见库存行直接求和） | 单单位为该单位；混单位为「（混合单位）」 | 无库存行 → `status=empty`、value=0；混单位 → flags=`mixed_unit`（仍给数，但不可换算） |
| 2 | `sku_count` | 物料种类 | `material_code` 去重计数 | 种 | 无库存 → empty |
| 3 | `warehouse_count` | 仓库数 | 当前可见仓库数（**含空仓**，来自 Warehouse 而非库存行） | 个 | 无可见仓库 → empty |
| 4 | `inbound_qty` | 窗口入库量 | 窗口内 `mtype=inbound` 的 `StockMovement.quantity` 求和 | 同 1 | 窗口内无流水 → empty；混单位 → `mixed_unit` |
| 5 | `outbound_qty` | 窗口出库量 | 窗口内 `mtype=outbound` 的 `quantity` 求和 | 同 1 | 同上 |
| 6 | `turnover_days` | 库存周转天数 | `期末库存量 ÷ (窗口出库量 ÷ 窗口天数)`，以期末代替平均（估算） | 天 | **窗口出库=0 → null + unknown + "窗口内无出库，不可计算"**；**混单位 → null + unknown**；始终带 `flags:["estimated"]` |
| 7 | `stale_sku_count` | 呆滞物料数 | 当前有库存、且**最近 `stale_days` 天内**无出库流水的 `material_code` 去重计数（`stale_days` 优先级：`?stale_days=` > 站点配置 > 30，见 §1 时间窗） | 种 | 无库存 → empty |

关于周转天数的两点说明（容易算错的）：

- **分母是"窗口出库量 ÷ 窗口天数"**，即日均出库量；不是"窗口出库量"本身，
  也不是"平均库存"。用期末库存代替平均库存属估算，因此 `flags` 里始终有 `estimated`。
- 混单位时它就是"把米、kg、个加起来再相除"，没有业务含义 —— 按契约 §0 一律 null。

### blocks（固定 3 个）

| # | key | kind | 口径 |
|---|---|---|---|
| 1 | `io_trend` | trend | 按流水日期（东八区）分组，入/出两条 bar，缺失日补 0；数量直接求和、不做换算；混单位 flags |
| 2 | `stock_by_warehouse` | bars | 按仓库聚合 `Inventory.quantity`；**空仓也出现（value=0）**；按量降序取前 8，其余合并为「其他」（sublabel 为空） |
| 3 | `stale_materials` | table | 当前有库存、**最近 `stale_days` 天内**无出库流水的物料（阈值随 `?stale_days=` / 站点配置变，见 §1 时间窗）；`停滞天数 = 今天 − 最近一条出库流水日期`（**全历史**，不只窗口）；从未出库 → `last_out=null`、`days_idle=null` 且**排最前**；其余按停滞天数降序；Top 10。列：编码/名称/数量/单位/最近出库/停滞天数 |

> 呆滞的"单位"列：同一物料有多单位库存行时给 `null`（不能挑一个冒充全部）；
> "最近出库"是**全历史**最近一条，用于算停滞天数 —— 阈值窗内无出库才叫呆滞，
> 但停滞天数要看它到底多久没动。
>
> ⚠ 呆滞判据用的是 `stale_days` 阈值窗，**不是报表窗口 `days`**：`days` 只影响
> 趋势/周转；把两者混用会让"看 90 天"顺带改变"算不算呆滞"，用户无法解释数字变化。

### warnings（仓储）

- `mixed_unit` / `warn`：库存或流水存在多种单位，总量已直接求和，不可换算/成本计算；
  周转天数已置为不可算。
- `no_data` / `info`：窗口内没有任何出入库流水。
- `block_failed` / `warn`：某一块取数失败（该块已降级，不影响其余块）。

---

## 3. 生产报表（`production`）

复用（**不重写**）：

- `mes.scoping.visible_work_orders()` —— 工单可见性（存在本车间派工单）；
- `mes.scoping.scope_by_work_order(ReportRecord)` —— 报工按"它的工单"过滤；
- `mes.services.counts_for_wo_output / last_step_ids` —— **末道工序判定全项目只有这一份**；
- `dashboard.metrics.achievement_by_unit` —— 达成率算法只有这一份；
- `mes.scoping.workshop_map` —— 工单 → 唯一车间；跨车间/未派工为 `None`（**不摊派**）。

### KPI（固定 6 个）

| # | key | 名称 | 公式 / 分母 / 窗口 | 单位 | 不可算条件 |
|---|---|---|---|---|---|
| 1 | `plan_qty` | 计划量 | **计划开始时间（`plan_start`）落在窗口**的工单 `plan_qty` 求和；`plan_start` 为空回退 `created_at`；`report.plan_window_basis="plan_start"` | 单单位为该单位；混单位为「（混合单位）」 | 窗口内无工单 → empty；混单位 → `mixed_unit` |
| 2 | `good_qty` | 良品量 | **同一批窗口工单**（按 plan_start 归属、缺失回退 created_at）的 `WorkOrder.good_qty` 求和（**工单台账口径**） | 同上 | 同上 |
| 3 | `scrap_qty` | 报废量 | **同一批窗口工单**的 `WorkOrder.scrap_qty` 求和（工单台账口径） | 同上 | 同上 |
| 4 | `finished_wo` | 完工工单数 | `status='done'` 且 `actual_end` 落在窗口内的工单数（**按实际完工时刻**，不按计划窗口） | 单 | 窗口内无完工 → empty |
| 5 | `achievement_rate` | 达成率(%) | `Σ工单良品量 ÷ Σ工单计划量 × 100`（同一批按 plan_start 归属的工单），来自 `achievement_by_unit` | % | **跨计量单位 → null + unknown + hint**；单位唯一但计划量为 0 → null + unknown |
| 6 | `reported_qty` | 报工量 | 窗口内报工流水，经 `counts_for_wo_output` 只计**末道工序产出**后求和 | 单单位为该单位 | 窗口内无可计入报工 → empty |

关于"计划量窗口"与"报工量窗口"的差别（有意为之，不是 bug）：

- 计划量按 **`plan_start`（计划开始时间）** 分窗口（2026-10-29 改，原来是 created_at）：
  一张 40 天前下达、这周才开工的工单，计划量属于"计划要开干的那段时间"；
  按创建时间归集会把计划量算到下单那周，与按 `actual_end`/`reported_at` 统计的
  完工、产出错位，达成率的分子分母不在同一期间。
- `plan_start` 为空的工单**回退 `created_at` 并计入**，同时下发
  `plan_start_missing`（info，"N 张工单没有计划开始时间，已按创建时间归属"）——
  静默丢单比口径变更更难发现。
- `plan_qty` / `good_qty` / `scrap_qty` / `achievement_rate` / `by_unit` / `scrap_top`
  共用**同一批工单集合**（同一个 queryset），不许一个按 plan_start、一个按 created_at。
- 报工量/完工工单按**实际发生时刻**（`reported_at` / `actual_end`）分窗口：
  问的是"这段时间实际产出了多少"。
- 两个 KPI 的 `definition` 都写明了各自窗口，用户能看出它们回答的是不同问题。

### blocks（固定 4 个）

| # | key | kind | 口径 |
|---|---|---|---|
| 1 | `output_trend` | trend | 按报工日（东八区）分组，报工量/良品量两条 bar；**只计末道工序**；缺失日补 0 |
| 2 | `workshop_achievement` | bars | 各车间达成率 %：按派工单的**唯一**车间归并工单计划量/良品量后相除；跨车间/未派工不摊派；某车间计划量为 0 或内部跨单位 → `value: null`（不可算，不是 0%） |
| 3 | `by_unit` | table | 对**同一批窗口工单**（按 plan_start 归属）按产品计量单位分组：单位/工单数/计划量/良品量/达成率；**单单位内部达成率仍给出**（不会被一刀切砍掉）；该单位计划量为 0 → `rate: null` |
| 4 | `scrap_top` | table | 对**同一批窗口工单**：报废率 Top 5 = `Σscrap_qty ÷ Σfinished_qty × 100`（分母用**完工量**，含报废）；只取完工量 > 0 且报废率 > 0 的产品；列：产品/报废率/报废量/完工量 |

> 报废率的分母为什么是 `finished_qty` 而不是 `good_qty`：报废率的定义是
> "完工的里面有多少是坏的"；用良品作分母会算成"良品中有多少是坏的"，语义正好反了
> （与 `dashboard/charts.py::scrap_rate` 同一口径）。

### warnings（生产）

- `mixed_unit` / `warn`：工单跨多种计量单位，数量已直接求和、达成率不可算。
- `plan_start_missing` / `info`（v1.1）：N 张工单没有计划开始时间（plan_start），
  已按创建时间（created_at）归属到窗口。**看到计划量比上周小，先看这条 warning**。
- `no_data` / `info`：窗口内没有工单或报工流水。
- `block_failed` / `warn`：某块取数失败已降级。

### 已改口径说明（v1.1，2026-10-29）

计划量窗口由 `created_at` 改为 `plan_start`，**数字会大幅变化，属预期，不是 bug**：

| 项 | 实测（2026-10-29 17:50，全厂，db.sqlite3） |
|---|---|
| 工单总数 | 88 张 |
| plan_start 非空 / 为空 | 80 / 8 |
| 30 天窗口计划量：**仅 plan_start 落在窗口** | 107,636.00（58 张） |
| 30 天窗口计划量：**空 plan_start 回退 created_at 落在窗口** | 150,880.35（8 张） |
| **v1.1 合计（上两行之和 = 接口返回的 plan_qty）** | **258,516.35** |
| v1.0 旧口径：created_at 落在窗口 | 280,759.35（88 张） |

> ⚠ 任务描述里"plan_start 窗口 30 天 = 111,879"与本次实测的 107,636（仅 plan_start）
> 有差异（约 4,243），应是窗口边界/统计方式不同（例如是否含边界日、按 UTC 还是东八区切）。
> 验收**以接口实际返回为准**：v1.1 的 `plan_qty` = 107,636.00 + 150,880.35（回退部分）
> = 258,516.35；若期望值不是这个合计数，先核对"回退工单是否应计入"这条规则。

- 差异来自"下单时间"与"计划开始时间"跨窗口：旧口径把窗口外开工的计划量算进本窗口，
  又把本窗口开工但早先下单的工单算到窗口外。
- 数字对不上旧版时：**不要改回 created_at**；先看有没有 `plan_start_missing`
  warning，再核对工单的 plan_start 是否维护完整（未维护的回退到创建时间）。
- 呆滞阈值 `stale_days` 是新增参数，默认值 30 与 v1.0 的"报表窗口 30 天"**数值巧合但语义不同**；
  旧版把 `days` 同时当趋势窗口和呆滞窗口，v1.1 拆开，`days=90` 不再顺带把呆滞阈值改成 90。
  实测 2026-10-29 17:50 的库：`stale_days=30` 与 `60` 的呆滞数都是 7 种
  （当前呆滞物料要么从未出库、要么最近出库早于 60 天，没有落在 30~60 天带内的样本），
  "阈值改变结果"的行为由单测里的 45 天样本钉住。

---

## 4. 明确不做（v1）

- ❌ 不做"排产/在制/停机/能耗"等生产深水指标：本期只做契约 §2 的验收范围，
  多一个指标就要多一套分母与工厂日历，不如先让现有 13 个指标可信。
- ❌ 不做成本/金额类指标：库存与流水是**混单位数量**，换算成金额需要单价口径
  （BOM 单价 / 移动平均 / 标准成本）尚未裁定，硬做出来就是假精确。
- ❌ 不做"跨单位自动换算"（kg↔个、万个↔个）：项目约定不做量纲归一，
  单位原样保存；换算规则属业务判定，不由报表层发明。
- ❌ 不做平均库存/期初期末加权周转：现有数据没有库存快照表，
  用流水反推期初会与真实盘点不一致；v1 用"期末代替平均"并标 `estimated`。
- ❌ 不让 `stale_days`（呆滞阈值）跟 `days`（趋势窗口）联动：两者混用会让
  "看 90 天"顺带改变"算不算呆滞"，用户无法解释数字为何变化。
- ❌ 不做轮询/实时刷新：报表不是实时页，只有手动刷新 + `generated_at` 展示。
- ❌ 不改动 `templates/app/base.html`、`config/urls.py`、`config/settings.py`、
  `mes/views.py`、`pm/`：报表是独立页 + 独立 API，不需要动 SPA 外壳与业务视图。
  （菜单两处是 additive：`dashboard/roles.py::MENUS` + `static/js/app.js::PAGES.report`；
  两者必须同时存在，缺一边就是"菜单看得见点进去空白"或"页面存在但找不到"。）
- ❌ 不新增数据库迁移：报表只读现有表，`makemigrations --check` 必须无变更。
  > v1.2 例外（2026-10-30）：呆滞阈值要做成"可配置"，配置得有地方存，于是
  > `common/0011_siteconfig_stale_days` 加了一列（`SiteConfig.stale_days`，
  > **只加列、不改既有列**）。v1.2 之后这条恢复原样：报表接口自身仍然只读，
  > `makemigrations --check` 必须 `No changes detected`。

---

## 5. 验证命令（本机 `.venv`）

```powershell
.venv\Scripts\python.exe manage.py check
.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.venv\Scripts\python.exe manage.py test dashboard.tests_reports --noinput
.venv\Scripts\python.exe manage.py test dashboard.tests_charts --noinput   # 防"末道判定长第二份"
```

跑测试前先确认没有别人的 `manage.py test` 在跑（并行开发保护，不许 kill）：

```powershell
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
  Where-Object { $_.CommandLine -match 'manage.py test' }
```

前端（报表页）真浏览器验收，138 条断言（导出下载 / 呆滞阈值 / 403 不假装成功 / 触摸热区）：

```
BASE=http://127.0.0.1:8002 node tools/acceptance_report_page.mjs
```

> 前置：库里有报表数据、`guest`/`zhuguan` 演示账号存在；脚本会 PUT `stale_days`（首尾各复位 30），
> **不要指向生产库**。说明见脚本文件头与 `docs/report_touch_acceptance.md`（真机手感另算）。

手工验接口（需先登录拿到 session cookie）：

```
GET /api/v1/reports/warehouse/?days=30
GET /api/v1/reports/warehouse/?days=30&stale_days=30      # v1.1 呆滞阈值
GET /api/v1/reports/warehouse/?days=90&stale_days=60      # 趋势 90 天 / 呆滞 60 天
GET /api/v1/reports/production/?days=30
GET /api/v1/reports/production/?days=30&stale_days=999    # 生产忽略该参数，仍 200
GET /api/v1/reports/nope/          -> 404 {"detail": "未知报表"}
GET /app/report/                   -> 未登录 302 /login/?next=/app/report/

# ---- v1.2 ----
GET /api/v1/reports/warehouse/?days=30&format=csv         # CSV 导出（BOM + attachment）
                                                          # 看前三字节应含 ef bb bf
GET /api/v1/reports/warehouse/?format=xlsx                # 200 application/json（不报错）
GET /api/v1/reports/nope/?format=csv                      # 仍 404 {"detail":"未知报表"}
GET /api/v1/reports/settings/                             # {"stale_days","source","source_label","min","max"}
PUT /api/v1/reports/settings/  {"stale_days": 45}         # 200 同形状
PUT /api/v1/reports/settings/  {"stale_days": 366}        # 400（带范围）
PUT /api/v1/reports/settings/  {"stale_days": 45} as 车间主任   # 403 只有管理员能改呆滞阈值
```

v1.2 的实测记录（2026-10-30，真服务 8002 + 真 cookie，`[可重放]`）：

```
GET .../warehouse/?days=30&format=csv
HTTP/1.1 200 OK
Content-Type: text/csv; charset=utf-8
Content-Disposition: attachment; filename="warehouse_report_20261029_1832.csv"
前 3 字节: ef bb bf
区块,指标,数值,单位
关键指标,当前库存总量,163488.23,（混合单位）
关键指标,物料种类,14,种
...
# 本文件共 116 行数据（Excel 里是第 2–117 行；不含表头，也不含本段 # 说明）。
# 报表：仓储报表（warehouse）；期间：2026-09-30 ~ 2026-10-29，共 30 天；生成时间：…；与报表页同一次取数
# 呆滞阈值：30 天（来源：站点配置）。
# 每行『指标』是该数值的完整含义；空数值表示不可算（不是 0）。
# 本段以 # 开头，不是数据行，共 5 行；脚本解析时请跳过文件末尾的这几行。
（同日复验：脚本数出来的数据行 = 116，与页脚声明一致；生产报表 104 / 104，注释 4 行）

GET  /reports/settings/  -> {"stale_days":45,"source":"site","source_label":"站点配置","min":1,"max":365}
PUT  {"stale_days":45}   -> 200 同形状；随后不带 stale_days 的报表 stale_days=45 / source=site
PUT  {"stale_days":366}  -> 400 {"detail":"呆滞阈值必须在 1~365 天之间（收到：366）"}
```

真浏览器（登录态，2026-10-29 Lead 验收口径）：

1. `/app/report/?r=warehouse&days=30`：KPI=7、blocks=3、ECharts 有图、明细表有行、
   混单位 warning 可见、周转/达成率显示「—」+「不可算」+ hint；
2. 切「生产」：KPI=6、blocks=4、URL 变 `r=production`；切 7/90 天：URL 与期间同步；
3. 深链 `?r=production&days=90` 直接打开生效；浅色/深色都无横向溢出；
4. 打印（`emulateMedia({media:'print'})`）：操作区与回作业台链接隐藏、强制浅色；
5. `chejian`（仅制袋车间）：菜单仍有报表，范围显示「制袋车间」，KPI 无 NaN/Infinity。

---

## 6. 已知限制 / 未验证项

- ✅ 模板与前端已交付并做真浏览器验收（2026-10-29）：Chrome headless，
  1366×768 / 1920×1080、深/浅色、打印 media、受限账号，36 条断言全过（8847 与 8000 各跑一遍）。
  **未覆盖**：Firefox / Safari / 触屏 / 真实 print-to-pdf 的 A4 分页。
- ✅ 菜单已接线（`roles.py` + `app.js::PAGES.report`，href 型整页跳转）。
  若后续改成 SPA 内嵌，需要同时改 `CUSTOM_VIEWS` 登记与 `base.html` 分支，并复验打印。
- ⚠ 并行开发提示：`static/js/app.js` 当时有 WorkBuddy 未提交的 PM 前端改动，
  本次只 additive 加了 `PAGES.report` 一行；若对方后续整体覆盖该文件，需要把这一行补回。
- **冲销报工（`ReportRecord.reversed_at`）**：本报表与现有
  `dashboard/charts.py::production_trend` 保持同一口径（不额外过滤冲销行）；
  若后续要排除冲销，应同时改服务层/图表/报表三处并补测试，而不是只改报表。
- 数据规模：报工按窗口拉回 Python 侧判定（与现有图表一致，千级以内）；
  若单次窗口报工行数 > 5 万，应改为宽表预聚合（与 `charts.py` 注释里的触发条件一致）。
- **v1.1 未验证项（2026-10-29）**：
  - 后端单测 31 条通过（v1.1 新增 10 条：plan_start 窗口/回退/两者不计/同集合 5 条，
    stale_days 边界与效果 5 条）；`check` / `makemigrations --check` 均通过。
  - ~~前端 30/60/90 下拉与 SPA 内嵌由前端同事同步加~~ ——
    **已作废（2026-10-30）**：v1.2 改成数字输入框 + 「保存」按钮（写
    `SiteConfig.stale_days`，全站生效），不是下拉、也不是即时生效。
    `report.js` 对 `report.stale_days` / `report.stale_days_source(_label)` /
    `report.plan_window_basis` / `plan_start_missing` warning 的消费方式属前端契约，
    未在后端测试范围内（前端自测：`tmp/rpt_accept.js` 92 条 + 桩测 3 条）。
  - ✅ `tmp/report-contract.md` **已删除**（2026-10-30，Lead 处理）。删除前它是
    2026-10-29 17:04 的 v1.0 副本（8287 字节），与 `docs/report_contract.md` 的
    **v1.2 差两个版本** —— 这是当时最容易让人照旧版实现的入口（新同学 grep 到
    `tmp/` 那份就完了，而且他看不到 docs 里的护栏）。
    **由此立一条纪律**：契约类文件不要在 `tmp/`（gitignore 草稿区）留副本；
    真要草稿就在文件名里带 `DRAFT-<日期>`，并且**合并即删**。
    判据永远是：`docs/report_contract.md` 是唯一契约，别处出现同名文件就是隐患。
- **plan_start 数据质量**：实测 88 张工单中 8 张 plan_start 为空（回退 created_at +
  `plan_start_missing` warning）。回退只是兜底，长期应把"工单必填 plan_start"
  做进主数据校验；否则窗口边界附近的计划量仍会有一部分按创建时间归属。
- 文中的实测数字是 2026-10-29 17:45 的数据快照，后续业务数据变化后不具可比性；
  校验口径时应重新取数，不要拿旧数字当断言。
- **v1.2 未验证项（2026-10-30）**：
  - 后端单测 **63 条**通过（v1.2 新增 32 条：阈值优先级/回落/配置异常 8 条、
    CSV 11 条、设置端点 10 条、后台字段守卫 3 条）；
    `manage.py test dashboard common` = **375 条 OK**；`check` / `makemigrations --check` 均通过。
  - 接口层已在**真服务 8002 + 真 cookie** 上实测（见 §5 的原始输出）；
    **导出按钮落盘、下载文件名在浏览器里的表现、无权限时按钮隐藏**属前端，
    本次后端未做真浏览器复验。
  - 导出**未做大数据量压测**：当前 payload 摊出来是百级行（真实库 6.9KB）；
    若某天窗口/物料数让它涨到十万行级，应改成流式输出（`StreamingHttpResponse`），
    现状是先在内存里拼字符串。
  - 后台「品牌配置」页曾经**看不到** `stale_days`（`fieldsets` 是白名单，新字段不会自动出现，
    且不报错）。已补组并加了机器守卫
    （`dashboard/tests_reports.py::SiteConfigAdminFieldsetTests`）——
    以后给 `SiteConfig` 加字段忘了登记，测试会红。

---

## 7. 已知取舍（v1.2，改之前先读）

这些都是**想清楚了才这么做的**，不是没做完。要改的话先确认消费方。

1. **CSV 是长表，不是宽表。** 四列固定 `区块,指标,数值,单位`，一行一个数值；
   明细表按"每个单元格一行、行标识 = 首列的值"摊开。
   好处是任何一格数字都不会丢（契约里四种块形状字段完全不同，硬塞进固定四列必然丢东西），
   代价是同一个物料的 6 个字段变成 6 行，人读着啰嗦。
   **想在 Excel 里看宽表，请用页面上的那张明细表**（那才是给人看的）；
   导出的定位是**留档与二次处理**（长表更好做透视/导入别的系统）。
2. **末尾 5 行 `#` 注释会破坏严格 CSV 解析。** 「严格」指 `csv.reader` 之外的
   `split(",")` 式解析和部分 BI 导入器（pandas `read_csv` 默认会把它们当数据读成 1 列，
   要用 `skiprows` 或 `comment='#'`）。选择末尾而不是顶部，是为了让 Excel 双击后
   表格从第 1 行开始（顶部注释会把表头挤到第二行，透视表带进脏行）。
   如果下游有严格解析器，自己跳过 `#` 开头的行即可（页脚那句"共 N 行"正是为此准备的：
   跳过的标准 = 行首是 `#`）。
3. **`<a download>` 不看 `Content-Type`，5xx 的错误 JSON 会被存成 `.csv`**（2026-10-30 裁决）。
   窗口很窄（页面渲染成功后、点击前服务崩），但后果是"静默的假文件"。
   **决定不加探活**：探活要把最重的那次聚合查询翻倍，不划算。
   替代方案是让假文件**可发现**——页脚第一行声明「本文件共 N 行数据」，
   用户数一眼 Excel 行数就能判断文件是不是真的（见 §1.5）。
   想要彻底避免，得先 fetch 探状态再导航，那会把整表塞进内存并失去下载进度 ——
   是另一笔账，本轮不换。
4. **CSV 不做单位换算、不做成本金额**：与页面上同一条边界（见 §4）。
   导出**只是换个格式**，不会因为"能给财务"就多算一套口径。
5. **导出与页面共用一次取数，因此不能"只导出某个块"**：`?format=csv` 永远导整页。
   要单块导出应另做（并明确它属于另一套契约），不要在这里加 `?only=kpi`
   这种参数——那会重新长出第二套组装逻辑。
6. **`?format=api` 不再返回 browsable HTML**：见 §1.5 末尾。有意为之，不要"修"。
7. **阈值配置放在 `SiteConfig`（模型 verbose_name 还叫「品牌配置」）**：
   它是单行、全厂一份、管理员改一次所有人可见的配置，与品牌信息同类；
   为它单开一张只有一列的表，读写/权限/迁移都要多一套。
   真要拆分时应该**整体**重命名（含后台分组文案），而不是先分叉出第二套配置表。
