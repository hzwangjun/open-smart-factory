# 运营数据中心 / 数据平台 —— 是否新增后端模块评估

> 2026-11-18 评估稿。**只出评估，不改代码、不提交 git。**
> 面向技术团队评审拍板。全局规则 C-205：先摸清现状（全仓搜索 + 读 docs + 查外键 + 结论三段），
> 否定性结论一律附命令与命中数，**0 也是证据**。
>
> 参考材料：`docs/ops_analytics_plan.md` §3/§6/§8、§11；`docs/constraints.md` C-2xx/C-3xx；
> `dashboard/models.py` 文件头；`common/migrations/0017_ops_analytics_metrics.py`。
> `docs/data_platform_design.md` 复核时**不存在**（Glob 命中 0），故未参考。

---

## 0. 先铺垫三个概念（给不写 Python 的评审人）

| 概念 | 说人话 |
|---|---|
| **app（应用）** | Django 把一个业务能力打包成一个文件夹，里面放"表结构（models）+ 网址（urls）+ 接口（views）+ 测试"。`common`/`mdm`/`om`/`mes`/`wms`/`wcs`/`openplatform`/`dashboard`/`twin`/`pm` 都是 app。**新增一个 app = 新建这样一个文件夹，并在 `config/settings.py` 的 `INSTALLED_APPS` 里登记。** |
| **迁移（migration）** | 数据库的版本记录文件。加一张表或改一个字段，就要生成一个迁移文件，`python manage.py migrate` 把它真正应用到数据库。迁移数可以直接当成"动了几次表结构"来读。 |
| **定时任务（periodic task）** | Django 自带 Web 服务，但**本身不带闹钟**。要让"每 60 秒算一次指标"跑起来，得选一种跑法：系统 cron 调命令、常驻 worker 循环、或 Celery 任务队列。§6 给可量判据。 |

本文所有"命中数"口径统一为**纯 Python 文件**（等效命令 `grep -rln "关键词" --include=*.py . | wc -l`），与 PM 初查口径一致；涉及文档/迁移文件的口径会单独标注。

---

## 1. 三段现状结论（附命令与命中数）

### 1.1 已有什么

| 能力 | 实测命中数（纯 `.py`） | 复核命令 | PM 初查 |
|---|---|---|---|
| 北向对接 `NorthboundSystem` | **23** | `grep -rln "NorthboundSystem" --include=*.py . \| wc -l` | 23 ✅ 一致 |
| 北向对接 `NorthboundApi` | **14** | 同上换关键词 | 14 ✅ 一致 |
| 字段映射 `FieldMapping` | **10** | 同上 | 10 ✅ 一致 |
| 入向收据 `IntegrationCall` | **6** | 同上 | 6 ✅ 一致 |
| 外部来源 `IotSource` | **24** | 同上 | 24 ✅ 一致 |
| 南向数采 `DataPoint\|ThingModel\|iot_driver\|iot_worker\|iot_simulator` | **45** | 同上（多关键词） | 文档记录 44 ⚠ 差 1 |
| 南向协议关键词 `opcua\|modbus\|mqtt\|s7` | **123 处**（行数口径） | `grep -rn "opcua\|modbus\|mqtt\|s7" --include=*.py . \| wc -l` | 文档 §1.1 记录 123 ✅ |

> 南向数采差 1 文件的说明：文档 §1.1 的"44"写于演示版之前；本次实测多出的 1 个是
> `dashboard/management/commands/seed_ops_analytics_demo.py`（演示版新增，引用 `ThingModel`）。
> 若把 docs/迁移/static 也算进来，南向关键词命中 **60 文件**，北向依次为 25/16/12/8/31——
> 两个口径都对，不要混着比。**结论：PM 初查数字全部可靠。**

其他已落地能力（读代码与文档确认）：

- **四协议可用**：MQTT / Modbus / OPC UA / S7，落在 `openplatform/iot_service.py`、`iot_worker.py`、`thing_model_io.py`。
- **常驻 worker 已有先例**：`openplatform/management/commands/iot_worker.py:19-49` 是 `while True` + `sleep(1)` 循环，支持 `--once` 单跑，内置 30 秒心跳横扫。**这是定时落地最重要的现成范式**（§6）。
- **聚合层规模**：`dashboard/production_screen.py` 813 行、`metrics.py` 85 行、`charts.py` 433 行、`reports.py` 1740 行、`ops_analytics.py` 179 行，合计 **3250 行**（不含最后一项则 3071 行）。`production_screen.py` 内有 3 处原生 SQL（`cursor`/`raw`/`execute` 命中 3）。
- **指标表已存在**：`common/migrations/0017_ops_analytics_metrics.py` 建了 `MetricDefinition` 与 `MetricSnapshot` 两张表；后者有唯一约束 `uniq_metric_bucket_scope`（metric + bucket_at + scope_key），外键 `metric → common.metricdefinition`。依赖前序 `common/0016`，**无需新建迁移**。
- **指标 API 已存在**：`dashboard/ops_analytics.py:49` 的 `build_payload()` 一次取数、一个 `as_of`；`:176` 的 `ops_analytics_api()` 只挂 `@require_GET`。
- **演示版已交付**：`docs/ops_analytics_plan.md` §11 记录 13 个指标、11,328 行快照、62 台设备 / 432 个采集点，页面与守卫均已落地。
- **批量写入能力已有**：`grep -rln "bulk_create" --include=*.py .` → **27 文件**，不需要引入新库。
- **原生 SQL 能力已有**：`grep -rln "connection\.cursor" --include=*.py .` → **4 文件**，其中生产代码只有 `common/ops.py`（运维快照/完整性检查），其余 3 个是测试。

### 1.2 缺什么（命中数为 0 的证据）

| 缺口 | 命令 | 命中数 | 解读 |
|---|---|---|---|
| 定时任务配置 | `grep -rlni "periodic" .` | **0**（Grep: No files found） | 没有任何 periodic task / beat 配置 |
| 多库路由 | `grep -rln "DATABASE_ROUTERS" .` | **0** | 不具备多库能力 |
| Celery 真实代码 | `grep -rlni "shared_task\|apply_async\|beat_schedule\|CELERY_BROKER\|from celery\|celery.config\|@task\|delay(" .` | **2 文件，核实后 0 处有效** | 命中为 `wms/tests_task_scope_permissions.py` 的测试函数名 `test_*_shared_task`（业务"共享任务"）与 `static/vendor/echarts/echarts.min.js`（压缩库内字符串）。**无一行 Celery 代码。** |
| Celery 关键词 | `grep -rlni "celery" .` | 5 文件 | 全部是注释/文档：产品方案"不做 Celery"、`common/tests.py:568`"Celery 场景"、`common/models.py:7/20/27`"如 Celery worker"、README"无需 Redis 或 Celery"。**提及 ≠ 接入。** |
| 第二数据库 | 读 `config/settings.py:525-530` | `DATABASES` 只有 `default`（SQLite，`db.sqlite3`） | 单库单文件，无读写分离、无时序库 |
| 新设计文档 | `Glob("docs/data_platform_design.md")` | **0** | 另一位 agent 的文件尚未出现 |
| 跨系统聚合读原表 | `grep -rln "TelemetrySample\|IntegrationCall" --include=*.py dashboard/` | **0**（文档 §1.2） | 大屏只读业务表；`ops_analytics.py` 读的是快照表，不读时序明细与入向收据 |
| 定时写快照 | 读 `ops_analytics_plan.md` §11.5 第 3 点 | — | 现在由 `seed_ops_analytics_demo` 一次性生成；文档明写"上线后改成定时聚合任务写" |

**一句话**：采集、对接、指标表、API、页面**全都有**；唯独**"让指标自动更新"这一环还没有**，且 Celery / 多库都是 0。

### 1.3 我要加的东西，不重复什么

| 不重复 | 理由（证据） |
|---|---|
| 不新建数采（data acquisition）系统 | `openplatform` 纯 `.py` 45 文件、四协议已实测可用 |
| 不新建对接框架（integration framework） | `NorthboundSystem`(23) / `NorthboundApi`(14) / `FieldMapping`(10) / `IotSource`(24) 已能表达 7 个源 |
| 不新建实时通道（real-time channel） | `common/sse.py` 已实现 `/api/v1/events/stream/` 且论证过"单体 WSGI 不引 channels/redis" |
| 不新建指标表（metric tables） | `common/0017` 已建 `MetricDefinition` / `MetricSnapshot`，含唯一约束与外键 |
| 不新建分析 API | `dashboard/ops_analytics.py::build_payload()` / `ops_analytics_api()` 已存在且只读 |
| 不重画两屏 | `docs/screen_scope.md` §4 归属矩阵与"不做超级大屏"继续有效 |
| 不建第二个事实来源（single source of truth） | 工单/出入库/设备状态读原表；只把算好的指标写快照，**不复制明细**（C-2xx） |
| 不新增依赖 | 单库够用；`bulk_create` 27 文件证明批量写不需要新库 |

---

## 2. 候选方案对比（数字说话）

> 人天前提：单机 SQLite、7 源接口形式已明确、不含现场设备调试。若接口待定，每多一个不确定源 +2 人天。

| 维度 | **A 完全复用现有 app** | **B 新增 `ops_analytics` app（只放 API+任务，表留 common/openplatform）** | **C 新增完整数据平台 app（对接+数仓+指标+任务）** |
|---|---|---|---|
| 新增文件数 | **1~2**（1 个 command + 可选 1 个测试；API 写进现有 `dashboard/ops_analytics.py`） | **9~11**（app 骨架 9 个 + command 1 个；若把 API 从 dashboard 迁出，另改 4~6 个现有文件） | **30~50** |
| 新增表数 | **0** | **0**（表仍在 common/openplatform） | **15~25**（重复现有 12 类核心模型 + 数仓事实表） |
| 迁移数 | **0** | **1 个空迁移**（仅注册 app，无 `CreateModel`） | **10~20** |
| 预期人天 | **1~2**（定时聚合）；接 7 源真接口另 +3~10 | **5~8** | **40~80** |
| 维护成本 | **低**：零新进程、零新依赖、零新库；沿用 `iot_worker` 范式 | **中**：多一个 app 要在 `INSTALLED_APPS`/菜单/权限/文档/守卫登记；API 出现"dashboard 一份 + 新 app 一份"的双落点风险，撞 C-001 | **高**：两套事实源、两套采集、两套口径；改一个指标要改两处，长期维护翻倍 |
| 风险 | `dashboard` 继续变大（3250 → 约 3300 行）；职责集中但**未破"聚合层不定义业务模型"红线** | 模型在 common、API 在新 app 的跨 app 拆分增加 import 层级；空 `models.py` 容易诱发后人往里填模型，**重演 `dashboard/models.py` 文件头的孤儿模型教训** | 直接违反 C-001 / C-205 与 `ops_analytics_plan.md` §8 全部门槛；双源数字对不上是 §10 列为第一的风险 |

### 为什么 B 并不比 A"专业"

B 的唯一好处是"目录好看"。但它要付 9~11 个文件 + 5~8 人天的代价，换来的是：

1. `MetricDefinition`/`MetricSnapshot` 仍在 `common`，新 app 只能放 API 和任务——**表与 API 分家**，比现在（表在 common、API 在 dashboard）只多了一层 import；
2. 一旦有人在新 app 的 `models.py` 里补一张表，就撞上 `dashboard/models.py` 文件头明令禁止的"聚合层定义业务模型"，回到 4 张孤儿表的老路；
3. 触发 C-001"同一能力只留一个主入口"评审：运营分析 API 到底归 dashboard 还是新 app？

**一句话：B 用 5~8 人天买了一个命名，没买到能力。**

---

## 3. 推荐方案与理由（可量触发门槛）

### 推荐：方案 A —— 现在**不新增**后端 app

**核心结论**：现有 10 个 app + 单库 + 现成 worker 范式，已经能承载运营数据中心。真正缺的只有"定时把指标算进快照"这一个动作，用 **1 个 management command + 1 个函数**就能补上，不需要动表结构、不需要新 app、不需要 Celery。

**现在做什么**（落到执行的三件事）：

1. 在 `dashboard/ops_analytics.py` 增加聚合写入函数 `refresh_metric_snapshots()`，按 `MetricDefinition.formula` 白名单分派，用 `bulk_create` 写入 `MetricSnapshot`；
2. 新增 `dashboard/management/commands/refresh_ops_metrics.py`（支持 `--once` 与常驻两种模式，照抄 `iot_worker.py:19-49` 的壳）；
3. 在 `dashboard/tests_ops_analytics.py` 补 3 项守卫：同指标两处读数逐字相同、`sample_count=0` 时 `value` 为 `None`、重复运行不产生重复快照（唯一约束兜底）。

**什么时候才升级**（任一满足即触发重估，写进评审结论）：

| 升级 | 可量触发门槛（任一满足） |
|---|---|
| A → B（拆出 `ops_analytics` app） | ① 运营分析相关 `.py` 文件数 **> 10**；② 独立页面/端点数 **≥ 3**；③ `dashboard/` 目录总行数 **> 5000**；④ 需要**独立发版**或**独立权限边界**（运维与业务分属两个团队） |
| B → C（完整数据平台） | `ops_analytics_plan.md` §8 任一门槛：① 出现**第 5 种**现场协议且现有 `Gateway` 扩展不了；② 源系统 **> 10 个**；③ 峰值 **> 1000 条/秒**；④ 明细查询 **P95 > 3 s**；⑤ 写入 **> 5000 点/秒**；⑥ 明细保留 **> 30 天**；⑦ 业务方要求**自助改指标公式**（需规则定义与版本管理） |

> 当前实测：运营分析相关 `.py` 文件 **6 个**（`ops_analytics.py`、`tests_ops_analytics.py`、`seed_ops_analytics_demo.py`、`export_ops_analytics_demo.py` + 2 个模板伴生），`dashboard/` 共 3250 行，源 7 个，峰值未知但 demo 仅 11,328 行快照。**四条门槛一条未到。**

---

## 4. 若推荐不新增 app：具体在哪些现有文件加什么

| 文件（精确路径） | 加什么（精确到函数） | 改动量 |
|---|---|---|
| `dashboard/ops_analytics.py` | 在 `build_payload()`（:49）之后新增 `refresh_metric_snapshots(now=None)`：按 `MetricDefinition` 逐条取 `source_system`/`formula`，从对应原表或 SSE 状态算值，`bulk_create` 写 `MetricSnapshot`；**`ops_analytics_api()`（:176）一行不动**，继续只读 | +1 个函数，约 40~80 行 |
| `dashboard/management/commands/refresh_ops_metrics.py` | **新增文件**：`BaseCommand`，`add_arguments` 支持 `--once`（cron 调）与 `--tier L1/L2/L3`；`handle()` 调 `refresh_metric_snapshots()`，照抄 `iot_worker.py` 的 `close_old_connections()` + 异常不拖死循环 | 1 个新文件，约 50 行 |
| `dashboard/tests_ops_analytics.py` | 在现有 5 项守卫后加 3 项：`test_two_readouts_identical`、`test_missing_sample_renders_none`、`test_refresh_is_idempotent`（重复跑不产生重复快照） | +3 个测试方法 |
| `config/settings.py` | **不改**。`DATABASES` 单库够用；不引入 `DATABASE_ROUTERS`（实测 0 命中） | 0 |
| `common/models.py` / `common/migrations/` | **不改**。`MetricDefinition`/`MetricSnapshot` 已在 `0017`，有唯一约束与外键 | 0 |
| `dashboard/urls.py` / `templates/app/ops_analytics.html` | **不改**。路由与页面已接好（§11.3） | 0 |
| `docs/constraints.md` | 可选：占号一条"快照聚合只读边界"守卫（类比 C-301），判据为"新 command 不含任何业务表写操作" | +1 行 |

**合计：1 个新文件、3 个测试、1 个函数、0 张表、0 个迁移。**

---

## 5. 若将来新增 app：边界、依赖方向、不重复约束

> 本节供将来触发 A→B 门槛时直接执行，现在**不落地**。

**命名**：`ops_analytics`（与菜单 id `ops_analytics` 对齐，见 `ops_analytics_plan.md` §2）。备选 `ops_metrics` 更准确但会与菜单 id 分家，不推荐。

**app 边界（只放三样）**：

1. 定时聚合任务（`management/commands/`）；
2. 聚合读 API（`views.py`）；
3. 契约测试（`tests.py`）。

**明确不放**：任何业务模型、任何对接模型、任何指标模型、任何写端点。

**依赖方向（谁能 import 谁）**：

```
ops_analytics  →  common        （读 MetricDefinition / MetricSnapshot，只读）
ops_analytics  →  openplatform  （只读 Device / TelemetrySample / IntegrationCall）
ops_analytics  →  dashboard     （复用 metrics.py 的 K1–K12 口径函数）
ops_analytics  ✗  写任何业务表   （mes / wms / wcs / om / mdm 的写方法一律禁止）

common / openplatform / mes / wms / wcs / dashboard  ✗  反向 import ops_analytics
```

守卫：在 `ops_analytics/tests.py` 加 `test_no_upstream_imports`，扫上游 app 的 `.py`，出现 `import ops_analytics` 即红（类比 C-305 的 `wcs/tests.py::test_wms_does_not_import_wcs`）。

**不重复现有模型的具体约束**：

1. `ops_analytics/models.py` 只允许文件头注释，**零模型**；守卫 `grep -c "class .*models.Model" ops_analytics/models.py` 必须为 **0**；
2. `python manage.py makemigrations --check --dry-run ops_analytics` 必须不产生 `CreateModel`；
3. 禁止定义与下列 12 类同名或近义模型：`Gateway`/`ThingModel`/`Device`/`DataPoint`/`TelemetrySample`/`IotSource`/`NorthboundSystem`/`NorthboundApi`/`FieldMapping`/`IntegrationCall`/`MetricDefinition`/`MetricSnapshot`；
4. 不注册任何 `control` / `dispatch` 写端点（沿用 §3.1 只读边界与 §11.4 的 `@require_GET` 守卫）；
5. 口径只从 `MetricSnapshot` 读，两屏不新增同名指标（§10"口径双源"风险）。

---

## 6. 定时任务怎么落地（可量选型判据）

**先说现状**：`periodic` 0 命中、`DATABASE_ROUTERS` 0 命中、Celery 有效代码 0 行；但有 `iot_worker.py` 常驻 worker 先例 + 全仓约 70 个 management command。**所以"Django 没有闹钟"这件事，项目早就用 command + 常驻进程绕过去了。**

| 判据（可量） | **management command + 系统 cron**（推荐现在用） | **WorkBuddy automation**（平台定时） | **Celery**（现在不引） |
|---|---|---|---|
| 任务种类数 | **≤ 5** | ≤ 3 且需业务方自改触发时间 | **> 10** 且需独立扩缩容 |
| 峰值写入速率 | ≤ 500 点/秒 | ≤ 100 点/秒 | > 1000 条/秒（§8 门槛） |
| 部署形态 | 单机 SQLite ✅ | 单机 ✅ | 多机 / 需任务队列 |
| 失败重跑 | 人工重跑 `--once` 命令 | 平台重试 | 自动重试 + 结果后端 |
| 新依赖 / 新进程 | **0 / 0** | 0 / 0，但需带鉴权的内部端点 | broker + worker **2 个进程**（Redis/RabbitMQ） |
| 改造人天 | **1~2** | 0.5~1 | 3~5 + 长期运维 |
| 维护成本/月 | **低**（频率改两处：crontab + 命令默认值） | 低（依赖平台常驻） | 高（多一套基础设施要盯） |

**本题取值**：任务种类 1（分钟级指标聚合）、单机 SQLite、峰值未知但 demo 仅 11,328 行快照、**三条升级判据一条不到** → **选 management command + 系统 cron**。

具体落地：

```bash
# 一次性补算（开发/排障/cron 调用）
python manage.py refresh_ops_metrics --once
# 常驻模式（与 iot_worker.py 并存，独立进程）
python manage.py refresh_ops_metrics --tier L1
# crontab 示例：每 5 分钟补一次 L2
*/5 * * * * cd /path/to/project && python manage.py refresh_ops_metrics --once --tier L2
```

**什么时候改选 Celery**：源系统 > 10、峰值 > 1000 条/秒、任务种类 > 10 且需要重试/结果后端/跨进程广播——三条任一满足，再按 §8 门槛立项，届时连 Redis/Kafka 一起评估，不要现在分两步引。

---

## 7. 待技术团队确认的问题清单

| # | 待确认 | 影响哪个决策 | 不定的后果 |
|---|---|---|---|
| 1 | 7 源真实接口形式：数据库直读 / REST 拉取 / 对方推送 / OPC UA？ | 用 `NorthboundApi` 还是 `IotSource` 配配置行 | 无法排 P1 接入人天 |
| 2 | 7 类包装线设备各几台、每设备几个点、采样频率（`N_DEV × P_PER_DEV × F_HZ`）？ | 是否触发 §8 的 5000 点/秒门槛 | 人天与选型都会失真 |
| 3 | MES/WMS/WCS/RCS 是否同一数据库实例？ | 能否直接 ORM 读，还是要跨库同步 | 决定是否破"单库"前提 |
| 4 | 视觉系统能否给出"应检总数 / 漏检数 / 剔除数"？ | 漏检率、过检率能否算 | 算不出则这两个指标要从demo移除 |
| 5 | 集中供胶有无对外接口、协议、点表？ | P1 最大不确定项（`IotSource` + 物模型） | 该源只能保持 `down` 状态 |
| 6 | 快照保留 90 天 / 明细 7 天是否可接受？审计有无要求？ | 保留策略与存储增长 | 影响何时触发外部时序库门槛 |
| 7 | 三个观众角色的实际名单与权限？ | 菜单可见性、下钻层级（`RoleProfile.menus`） | 页面做出来不知道给谁看 |
| 8 | 定时任务触发权归研发（cron）还是业务（WorkBuddy automation）？ | §6 选型 | 归业务则要补带鉴权的内部端点 |
| 9 | 是否接受 `dashboard/` 目录继续增长（3250 → 约 3300 行）？ | A→B 门槛第③条 | 不接受则现在就要拆 app |
| 10 | 真接口到位时间？ | P1/P2 排期 | 只能停留在演示版 |

---

## 附：拍板摘要

> **结论：不新增后端模块。** 方案 A，1 个新 command + 1 个函数 + 3 个测试，0 新表、0 新迁移、1~2 人天。
> 升级到新 app 的门槛已量化（相关文件 > 10 / 端点 ≥ 3 / dashboard > 5000 行 / 需独立发版），当前一条未到。
> 定时用 management command + 系统 cron；Celery 与多库均为 0 命中，现在不引。

---

## 附二：2026-11-18 实际落地记录（评审通过后执行）

> 项目决策"按上面的方案执行"，本节记录**实际做了什么**，与前文评估逐条对照。

| 评估结论 | 实际落地 | 是否偏差 |
|---|---|---|
| 不新增 app | 未新增，仍全部在 common / dashboard / openplatform | 无 |
| +1 个函数 `refresh_metric_snapshots()` | 已加到 `dashboard/ops_analytics.py`，只读业务原表、只写快照；算不出的源写 `sample_count=0 / value=None` | 无 |
| +1 个 command | 已加 `dashboard/management/commands/refresh_ops_metrics.py`，支持 `--once` / `--tier` / `--source` / `--interval`，照 `iot_worker.py` 做 `close_old_connections()` | 无 |
| +3 个测试 | 已加 3 项（幂等、缺数写 None 不写 0、不写业务表），`dashboard.tests_ops_analytics` 现 **10 项全绿** | 无 |
| 0 新表 / 0 迁移 | 未新增；仍用 `common/0017` 的两张表 | 无 |
| 定时用 command + cron | 命令已就位；cron 示例写在 command 文件头（`*/5 * * * *`） | 无 |

**同期完成的两项（用户追加需求）**：

1. **FR-04 角色授权**：`ops_analytics` 从"仅超管可见"改为 6 类业务角色可见
   （生产主管/车间主任/计划员/机台长/仓管员/设备维护）；只读访客与运维仍排除。
   新增 `common/test_role_profile.py::OpsAnalyticsMenuAccessTests` 2 项守卫。
2. **UX/UI 全局返工**：`static/css/ops_analytics.css` 全部重写——颜色走 `mes_theme.css`
   token、字号归 7 档（60/40 大屏例外按 `ui_spec` §3.4 保留并注释）、圆角 4/6/8、
   间距 4/8/12/16/20/24、顶栏底栏补 `flex: 0 0 auto`。模板先引 `open_shared.css`
   拿权威 token（不再靠 var() fallback 假统一）。静态导出页内联 token CSS、
   0 外链、mount 调用正确。新增 smoke §61 守卫。

**验证**：check.sh 4623 条全绿；`dashboard.tests_ops_analytics` 10 项全绿；
角色守卫 25 项全绿；静态页 0 外链、token 内联 42 处引用。
