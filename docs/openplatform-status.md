# 开放平台（Open Platform）现状说明

> 更新日期：2026-11-17。定位：**现状盘点（as-is）+ 索引**，不是接口契约，不是方案。
> 权威契约在 [twin-openplatform-readiness.md](twin-openplatform-readiness.md) §4（IoT / 北向 / AI 入出向）；本文不复述契约正文，避免两处权威倒挂。
> 口径：凡"没有 / 不支持"结论均附 Grep 命令与命中数；测试数按 `grep "def test"` 统计，与 `manage.py test` 的 Django 用例数口径不同，勿混用。

---

## 0. 一句话结论 + 可量锚点

开放平台（Open Platform）= 系统的**集成中枢**，用配置驱动接入，本身不碰业务单据语义。规模用数字说清：

| 维度 | 数量 | 口径 |
|---|---|---|
| 数据模型（model） | **21 个** | models.py 11 + connection 3 + transport 2 + control 2 + runtime 3 |
| 数据库迁移（migration） | **16 个** | 0001~0016 |
| 函数视图端点（function view） | **31 个** | Grep `@api_view` |
| 资源型视图集（ViewSet） | **7 个** | DefaultRouter 注册 |
| 采集协议（southbound） | **4 种** | modbus_tcp / opc_ua / mqtt / api(http)，均只读 |
| 设备写通道（device control） | **3 种** | Modbus / MQTT / 北向 HTTP，**无 OPC UA 写** |
| AI 服务协议（provider） | **5 种** | openai / azure / anthropic / ollama / custom |
| 对外 MCP 方法 | **4 个** | initialize / ping / tools/list / tools/call |
| 对外 MCP 工具 | **5 个** | 4 只读 + 1 写（`work_order_append_note`） |
| 跨模块外键（inbound FK） | **4 处** | 全部来自 twin（数字孪生） |
| 出向业务外键（outbound FK） | **2 处** | Device → mdm.Machine / wcs.WcsEquipment |
| 后端测试 | **103 条**（点名 9 文件） | 计入另 2 文件为 110 条；twin+openplatform 合计 194 条（193 过 / 1 跳过） |

---

## 1. 能做什么：六组能力 + 硬边界

| 能力域 | 已实现（做到哪一步） | 硬边界（做不到什么） |
|---|---|---|
| 南向采集（southbound ingest） | 4 协议统一入口 `read_source()`；任务队列 + 指纹去重；遥测幂等入库；设备状态反写；数据质量（data quality）4 档 | 驱动只读，不下发 PLC 写指令；无真实时序库 |
| 设备控制（device control） | 3 写通道 + 回读 / 回执确认；namespace/purpose 幂等；超时转 uncertain | 无 OPC UA 写；变更类不自动重试 |
| 北向对接（northbound） | 出向 HTTP 执行 + 字段映射 + 幂等 + 调用审计；入向令牌接收 + 映射校验 | OAuth2 自动换令牌未实现；入向只落 `received`，不自动建改单据 |
| AI 接入（AI access） | 5 协议适配 + 密钥只写不读 + 调用日志；3D 模型生成（Meshy/Tripo/Custom） | prompt ≤ 8000 字；无内容安全审核 |
| MCP 双向 | 我方连别人（`McpServer`，配置态）；别人连我方（`McpExposure` + `/mcp/` 协议端点） | 对外仅 4 方法，无 SSE / sampling / resources / prompts；客户端无主动调用运行时 |
| 搬运模拟（transport simulation） | RCS 报文构造 + 状态机 + 通用 JSON 映射 | 纯模拟，`mode` 仅 `simulation`；不碰真实设备 / 库存 |

---

## 2. 数据在哪：21 个模型分五组

### 2.1 模型清单（关键约束）

| 组 | 模型 | 关键约束 / 身份 |
|---|---|---|
| 南向配置 | `Gateway` 网关 / `ThingModel` 物模型 / `ThingProperty` 物模型属性 / `Device` 设备 / `DataPoint` 数据点 | `code` 唯一；属性 `(thing_model,identifier)` 唯一、地址条件唯一、`scale≠0`；**DataPoint 是最新值缓存，不是时序表** |
| 真实采集 | `IotSource` 采集源 / `IotCollectJob` 采集作业 / `ExternalCodeMap` 外部编码映射 | 每源同时仅一条 queued/running；第三方编码 → Device 翻译 |
| 北向集成 | `NorthboundSystem` / `NorthboundApi` / `FieldMapping` | 系统 `code` 唯一；接口 `(system,code)` 唯一；映射 `(api,target_field)` 唯一；transform 是白名单字符串 |
| 控制 / 搬运 | `DeviceControlPolicy` / `DeviceCommand` / `TransportProfile` / `TransportSimulationTask` | 一设备一条策略；命令 `(namespace,request_id)` 唯一、单设备单 running；搬运任务 `(profile,task_no)` 唯一 |
| 运行时 / AI / MCP | `TelemetryMessage` / `TelemetrySample` / `IntegrationCall` / `AiProvider` / `McpServer` / `McpExposure` | 上报 `(device,message_id)` 唯一；调用审计 `(kind,target_id,request_id)` 唯一；McpExposure 单行 pk=1 |

### 2.2 跨模块关系（查外键结果）

**进开放平台的 4 处外键，全部来自 twin（数字孪生）：**

| 文件:行号 | 字段 | 指向 | on_delete |
|---|---|---|---|
| `twin/models.py:878` | `TwinComponentBinding.device` | `openplatform.Device` | SET_NULL |
| `twin/models.py:896` | `TwinGenerationJob.provider` | `openplatform.AiProvider` | SET_NULL |
| `twin/models.py:935` | `TwinDevicePlacement.device` | `openplatform.Device` | PROTECT |
| `twin/models.py:1005` | `TwinPointBinding.device` | `openplatform.Device` | CASCADE |

**出开放平台的 2 处业务外键：** `Device.machine → mdm.Machine`（SET_NULL，`models.py:366`）、`Device.equipment → wcs.WcsEquipment`（SET_NULL，`models.py:369`）。

**否定性结论（附命令与命中数）：**

- `mdm / mes / wcs / wms / mds / dashboard` 的业务模型**无一处**外键指向开放平台。
  - Grep `pattern="openplatform\." path=. glob="**/models.py"` → 跨 app 命中仅 twin 一家，其余 app `models.py` **0 命中**。
- `mds`（物料搬运）**完全不引用**开放平台。
  - Grep `pattern="openplatform" path=./mds` → **No matches found（0）**，与"两者互不 import"的边界一致。
- **无任何外键**指向 DataPoint / ThingModel / Gateway / ThingProperty。
  - Grep `pattern="(ForeignKey|OneToOneField|ManyToManyField)\s*\(.*\b(DataPoint|ThingModel|Gateway|ThingProperty)\b" path=twin/models.py` → **No matches found（0）**。twin 用字符串 `point` 而非外键，理由是 DataPoint 每次采集一行、外键下次采集即失效（`twin/models.py:994-1009`）。

### 2.3 迁移演进（16 步一句话）

`0001` 核心 8 表 → `0002` 点位三要素（address/byte_order/scale）→ `0003` AI/MCP 配置 → `0004` 对外 MCP → `0005` 遥测三表 + 设备令牌 → `0006` 系统入向令牌 → `0007` AI 3D 生成配置 → `0008` 真实采集源 + Device 关联机台/设备 → `0009` 外部编码映射 → `0010` 物模型 struct 组件树 + 点位分级 L1/L2/L3 → `0011` 设备控制 → `0012` 系统业务方向 → `0013` 南北向归类数据迁移 → `0014` 搬运模拟 → `0015` RCS 协议更名（`rcs_ref`→`rcs_ref`）→ `0016` 命令幂等改造（`(namespace,request_id)` 取代含 NULL 的旧唯一键）。

---

## 3. 接口在哪：端点 + 鉴权矩阵

挂载前缀 `api/v1/open/`（`config/urls.py:25`）；另有 3 个前缀外端点：`/mcp/`、`/mcp/info/`、`/app/open/workbench/`。

### 3.1 六组端点

| 组 | 端点示例 | 鉴权 |
|---|---|---|
| A 资源型 CRUD（7 ViewSet） | `gateways/`、`thing-models/`、`devices/`、`northbound/systems/`、`northbound/apis/`、`mappings/`、`datapoints/` | 会话 + 只读禁写；`datapoints` 刻意只读 |
| B IoT 上报 / 控制 | `ingest/<code>/`、`devices/<pk>/history/`、`devices/<pk>/ingest-token/`、`iot/control/<code>/`、`iot/sources/` | 上报=设备令牌；采集管理=管理员 |
| C 北向出入向 | `northbound/apis/<pk>/execute/`、`receive/<system_code>/<api_code>/`、`receipts/<pk>/`、`calls/` | 出向=管理员；入向=系统令牌 |
| D AI | `ai-providers/<pk>/invoke/`、`ai-providers/`、`ai-providers/<pk>/` | 管理员；密钥只写不读 |
| E MCP 双向 | `mcp-servers/`、`mcp-exposure/`、`/mcp/`、`/mcp/info/` | 配置=管理员；`/mcp/`=MCP 令牌；info 匿名 |
| F 辅助 | `summary/`、`enums/`、`transport/*` | 会话 / 管理员 |

### 3.2 四个运行态端点契约要点

| 端点 | 鉴权 | 幂等键 | 关键入参限制 | 响应 |
|---|---|---|---|---|
| `POST ingest/<code>/` | 设备令牌 | `message_id` | values 1~100 项；采集时间 ≤now+5min、≥now-30d；限流 120/min | 重复同内容 `200 duplicate:true`（**不是 409**）；内容冲突 `400` |
| `POST receive/<s>/<api>/` | 系统令牌 | `Idempotency-Key` | Body 须 dict；限流 60/min | `202`，status=`received`；**不建改业务单据**；冲突 `409` |
| `POST execute/<pk>/` | 管理员 | `Idempotency-Key`/`request_id` | 路径须站内相对；限流 30/min；变更类不重试 | 成功 `200` / 远端失败 `502` / 幂等冲突 `409` |
| `POST ai-providers/<pk>/invoke/` | 管理员 | `Idempotency-Key`/`request_id` | prompt ≤8000 字；限流 10/min；`model_generation` 须为空或 skill | 与 execute 共用响应框架 |

### 3.3 鉴权口径（重要认知）

- 全项目默认且唯一 DRF 认证 = `SessionAuthentication`，默认权限 `[IsAuthenticated, DenyReadonlyRoleWrites]`（`config/settings.py:219-228`）。
- **令牌（Bearer）不是 DRF 认证类**，是各视图手写读 `Authorization` 头 + 比对数据库哈希，用 `@authentication_classes([]) + @permission_classes([AllowAny])` 绕过默认鉴权。
  - Grep `pattern="TokenAuthentication|JWTAuthentication|BasicAuthentication|SessionAuthentication" path=openplatform` → **0 命中**（仅全局配置里有 Session）。
  - Grep `pattern="LoginRequiredMiddleware|ForceLoginMiddleware|RequireLoginMiddleware|LOGIN_REQUIRED" path=.` → **0 命中**（无全局强制登录中间件）。
- 三套令牌彼此独立：设备令牌（`ingest_token_hash`）、系统入向令牌（`inbound_token_hash`）、MCP 令牌（`auth_token` + `secrets.compare_digest`）。明文仅生成时返回一次，可轮换 / 吊销。

---

## 4. 运行时链路：数据怎么流

**采集（southbound）：** 协议源 → `read_source()` 分派（`iot_drivers.py:206-210`，4 协议）→ `validate_readings()` 时间窗 → `telemetry.ingest()`（`coerce()` 按 data_type/scale/min/max/enum 归一化，SHA256 幂等）→ TelemetryMessage/Sample + 最新 DataPoint → 设备状态反写。任务由 `iot_worker` 管理命令从队列取，`next_poll_at`/`interval_seconds`（5~86400s）定时入队。`iot_simulator` 命令在单进程内起 4 个真实协议服务（Modbus :15020 / OPC UA :14840 / MQTT :11883 / HTTP :8930）。

**控制（device control）：** `control` → `device_control.execute()` → 写通道（Modbus FC5/FC16 回读比对、MQTT command_topic + 可选 ack、北向 HTTP）→ 状态 `running → confirmed/accepted/failed/uncertain`。人下发须 `confirmed=true`，系统下发须 `ref` 业务单号；`namespace` 物化为 `system` 或 `user:{pk}` 字符串，绕开 NULL 不参与唯一索引比较的坑（0016 修复点）。

**状态与质量：** `status_bridge` 只反写 `online/offline`（`WRITABLE=frozenset`，fault/manual/estop 保留人工）；`quality.py` 读时派生 4 档质量位，TTL = 3 × 采集周期，网关级联离线。

**北向 / AI：** `dry_run_mapping` 先校验字段映射 → `execute_northbound` / `call_ai`（`adapters.py`）真实 HTTP → `run_call` 统一包装幂等 + 限流 + `IntegrationCall` 审计。

**MCP：** `/mcp/` 收 JSON-RPC 2.0，Bearer + enabled 开关（默认关闭）+ 进程内滑动窗口限流；5 个工具在列表层过滤写工具与未授权工具。

---

## 5. 缺口与"不要重复造"

### 5.1 缺什么（明确边界，非缺陷）

- 协议完整性：对外 MCP 无 SSE / sampling / resources / prompts；采集与控制均无 OPC UA 写；北向 OAuth2 自动换令牌未实现。
- 运行时缺口：`McpServer`（客户端方向）只有配置模型，无主动拉工具执行的运行时；入向报文只落库等待业务消费；搬运协议仅模拟，未接真实 RCS / WCS 下发与库存回写。
- 覆盖面：AI 无 gemini / deepseek / 国产大模型直连适配器；无真实时序库（DataPoint 只留最新一条）。
- 安全加固（P1，`models.py:574` 标注）：AiProvider.api_key / Gateway.password / McpExposure.auth_token 应加密列或外置密钥管理（KMS）；MCP 进程内限流多 worker 部署不生效。

### 5.2 若新增能力，不要重复什么

1. **不要重造设备 / 点位 / 协议模型** —— Device / ThingProperty / IotSource / DataPoint 已覆盖，twin 已通过 4 处外键接入，新增能力应复用这些身份。
2. **不要把 DataPoint 当时序表或给它开写接口** —— 它是最新值缓存，`unique_together(device,identifier)` 从结构上禁止堆叠；历史走 TelemetrySample / 外接时序库。
3. **不要重造令牌认证** —— 三套令牌已覆盖上报 / 入向 / MCP；新增接入复用或抽成认证类，别再写一份 `header[7:]+check_password`，也别引入 JWT 造第二套体系。
4. **不要重造采集驱动 / 遥测幂等 / 状态反写 / 控制幂等 / AI 密钥掩码 / MCP 鉴权骨架** —— 各有稳定实现，扩展应走"加分派分支 / 加 policy mode / 加 transform 纯函数 / 加 GET 分支"，而非新起点。
5. **不要把 McpServer（我方连别人）与 McpExposure（别人连我方）混用** —— 方向相反，命名刻意不同。
6. **不要在 openplatform 内实现 mds 的业务单据语义**（领料 / 发货 / 入库拆单）—— 明确边界，两者互不 import。
7. **不要把模拟搬运状态机拿去直写真实库存** —— 它刻意与业务表隔离；真实下发走 `execute_northbound` + 幂等键 + ExternalCodeMap 翻译。

### 5.3 否定性结论证据汇总

| 结论 | Grep 命令 | 命中数 |
|---|---|---|
| 采集驱动无 PLC 写功能码 | `pattern="opcode\s*=\s*(5\|6\|15\|16)\|func=5\|func=15" path=iot_drivers.py` | 0（写码只在 device_control.py 有 2 处） |
| 设备控制无 OPC UA 写 | `pattern="opc_ua\|opcua" path=device_control.py` | 0 |
| 对外 MCP 无 SSE/sampling/resources/prompts | `pattern="def .*(sampling\|roots\|prompts\|resources\|progress)" path=mcp_server.py` | 0（仅 4 方法） |
| 搬运不碰业务表 | `pattern="Inventory\|DispatchList\|WorkOrder\|WcsTask\|\.save\(\|objects\.create" path=transport_protocol.py` | 0 |
| AI 无国产/其他适配器 | `pattern="gemini\|google\|bedrock\|deepseek\|qwen\|baidu\|dashscope" path=adapters.py` | 0 |
| 无 DRF 认证类 / 无强制登录中间件 | 见 §3.3 | 0 / 0 |
| mds 不引用开放平台 | `pattern="openplatform" path=mds` | 0 |

---

## 6. 怎么看页面 / 怎么跑验证

- 页面入口：`/app/open/workbench/`（`@login_required`），前端模板 `templates/app/_open_body.html`、`_open_ai_body.html`。
- 后端用例：`python manage.py test twin openplatform --noinput`；迁移一致性：`python manage.py makemigrations --check --dry-run`。
- 采集联调：`python manage.py iot_simulator`（4 协议真服务）；`python manage.py demo_gateway`（一键模拟网关 + 机台 + Modbus 只读源）。

## 参考

- 契约：[twin-openplatform-readiness.md](twin-openplatform-readiness.md)（§4 IoT / 北向 / AI 出入向契约）；[model-assets-workflow.md](model-assets-workflow.md)
- 术语：[glossary.md](glossary.md)（第 7 节数据质量与设备）
- 证据文件：`openplatform/` 下 `models.py`、`urls.py`、`views.py`、`runtime_views.py`、`iot_drivers.py`、`device_control.py`、`transport_protocol.py`、`adapters.py`、`mcp_server.py`、`quality.py`
