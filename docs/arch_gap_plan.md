# 架构缺口施工计划（2026-10-24）

> 来源：已确认「PostgreSQL 延后，其余 3 项安排执行」。
> 本文档是施工依据，不是方案探讨 —— 结论已定，这里只写**怎么做、做到什么算完成**。

## 0. 先纠正两条被证明是错的判断

| 我之前的说法 | 实际情况 | 证据 |
|---|---|---|
| 「零轮询」 | **3 块大屏都在轮询，30 秒一次** | `wms_screen.js:26`、`production_screen.js:23`、`twin.js:36` 均 `POLL_MS = 30000` |
| 「实时能力为 0」 | 作业台 SPA（`app.js`）确实零自动刷新；**大屏有轮询** | `grep setInterval static/js/app.js` = 0 |

而且 `twin.js:23` 的注释自己承认了一个更严重的问题：

> 「7 个响应之间数据可能不一致 —— 大屏 30 秒轮询会画出『同一时刻两个车间状态对不上』」

⇒ **SSE 的价值不是"从无到有"，是替掉"30 秒延迟 + 7 个请求跨请求不一致"**。
3 块屏常驻 = 每分钟 42 个请求，全部换成推送后只有变化时才发。

## 1. 施工顺序与理由

```
第 1 步  SSE 管道（common/sse.py + 端点）        ← 先建管道
   ↓   publish(topic, event, data) 就是契约
第 2 步  采集层（wcs/collector + 遥测表）        ← 上游水源，往管子里灌
   ↓
第 3 步  前端接入（3 大屏去掉 30s 轮询）          ← 下游取水
第 4 步  前端拆分试点（task_pool 一页）           ← 独立，可与 3 并行
```

**为什么 SSE 必须第一**：采集层写完数据要推给看板，如果先建采集层，它自己会手搓一套推送，
第 1 步落地后要返工。**管道先于水源**是顺序问题，不是偏好问题。

**为什么前端拆分排最后**：它要改 `app.js` 与 `base.html`，而 `static/smoke.test.js` 的
**2,658 条断言**里大量是对这两个文件做文本匹配。前 3 步都要跑测试，
如果拆分先动，另外两步的验证会被别人的半成品干扰。**先把功能做完，再动文件组织。**

## 2. 第 1 步：SSE 管道

### 契约（前端与采集层都按这个写，不许改）

```
GET /api/v1/events/stream/?topic=<topic>
Content-Type: text/event-stream

event: <event 名>
id: <单调递增序号>
data: {"ts":"…","topic":"…", …业务字段}
                      ← 每 15 秒发一行 ": ping" 注释心跳，防代理超时断流
```

- **topic 白名单**：`wcs.equipment` / `wcs.alarm` / `wcs.telemetry` / `mes.report` / `wms.task`。
  不在白名单 → 400。不允许前端传任意字符串（否则等于开放任意频道）。
- **必须登录**：未登录 302 到 `/login`。这是工业内网系统，不是公开服务。
- **服务端发布 API**：`from common.sse import publish` → `publish("wcs.equipment", "status", {...})`

### 硬约束（违反即返工）

1. **零新依赖**：不装 channels / redis / asgi。只用 Django + 标准库。
2. **必须能在 `manage.py runserver` 跑**，也必须在 gunicorn sync/gthread worker 下不崩。
3. **生成器里每轮 yield 前调用 `close_old_connections()`**，否则长连接会把 DB 连接占死。
4. **保留 `<script>` 不可用时的降级**：前端仍需能退回轮询（第 3 步做，本步只需文档说明）。
5. **`X-Accel-Buffering: no`** 必须设，否则 nginx 会缓冲住整条流（表现为"一直不推数据"）。

### 已知限制（必须写进代码注释，不修）

进程内队列 = **只在单 worker 下正确**。gunicorn 起 >1 worker 时，A worker 的 publish
推不到连在 B worker 上的浏览器。演示/单机部署够用；上多 worker 前需换 Redis pub/sub。
**这个限制要写在 `common/sse.py` 顶部注释里**，否则将来没人知道为什么"偶尔收不到"。

### 验收

- `manage.py test common.tests_sse` 全绿，且必须包含这 5 条：
  1. publish 后订阅方能收到，`event` / `id` / `data` 三段格式正确
  2. 未登录 → 302（不是 200、不是 500）
  3. 非法 topic → 400
  4. 心跳行 `: ping` 会出现
  5. **流结束后 DB 连接已释放**（`django.db.connections.all()` 均为 closed）
- `curl -N http://127.0.0.1:8000/api/v1/events/stream/?topic=wcs.equipment` 能看到心跳行

## 3. 第 2 步：采集层 —— ⚠ 已作废，改为「整合已有 IoT 链路」

> **2026-10-24 23:55 更正**：本节原以为"采集层缺失"，实测是**错的**。
> 系统里早已有一套完整采集链路，且比原计划要建的那套强得多。原计划要新建的
> `wcs/collector/` + `EquipmentTelemetry` + `run_collector` 已全部撤销
> （这些是重复实现，项目约定要求「不要又搞一套单独的」）。
> 下面写真实情况与真正缺口。

### 3.1 已有的完整链路（不要重建）

```
协议：Modbus TCP / OPC UA / MQTT / HTTP(API) / 模拟器
   ↓  openplatform/iot_drivers.py
openplatform/management/commands/iot_worker.py     ← 常驻采集，周期 ≥5s，单次时限 ≤20s
   ↓  openplatform/iot_service.py → record_datapoint()
openplatform.models.DataPoint                      ← 最新值（unique_together device+identifier）
   ↓  三处消费者（现成）
① twin.TwinAssetNode(binding_kind="dynamic", dp_device_code, dp_identifier)  → 孪生大屏
② twin.TwinDevicePlacement.device                                          → 模型内设备实例
③ 组件实时数据接口（仓库大屏与孪生共用，不另建接口）
```

配套：`IotSource`（协议/地址/周期/next_poll_at）、`IotCollectJob`（采集任务）、
`ThingModel`/`ThingProperty`（物模型与点位，含字序 ABCD/CDAB/BADC/DCBA）、
`Device`（南向设备，含 `status`/`last_seen_at`）、`iot_simulator`（4 协议模拟器）。
文档见 `docs/iot-twin-integration.md`，已用真实网络验证四协议，268 项后端回归通过。

### 3.2 关联字段已全部存在（不要新建桥梁表）

| 关联 | 字段 | 位置 |
|---|---|---|
| IoT 设备 → 机台 | `Device.machine` FK → `mdm.Machine` | `openplatform/models.py:333` |
| IoT 设备 → 业务设备台账 | `Device.equipment` FK → `wcs.WcsEquipment`（`related_name="iot_devices"`） | `openplatform/models.py:336` |
| 孪生节点 → 机台 / 仓储设备 | `TwinAssetNode.machine` / `.wcs_equipment`（二选一） | `twin/models.py:524` |
| 孪生实例 → IoT 设备 | `TwinDevicePlacement.device` FK → `Device` | `twin/models.py:854` |
| 孪生节点 → 数据点 | `binding_kind="dynamic"` + `dp_device_code` + `dp_identifier` | `twin/models.py:586-603` |

⇒ **"采集层与数字孪生/设备管理整合"这件事，结构上已经做完了**，不需要新表、不需要新外键。

### 3.3 真正缺的两个东西

**缺口 A：反写业务设备状态（需要业务裁定，见 §3.4）**

`openplatform/iot_service.py` 里 **零处**引用 `equipment` / `Machine`（实测 `grep` = 0）。
也就是说：IoT 采到了真实状态、写进了 `Device.status` 与 `DataPoint`，
但 `wcs.WcsEquipment.status` 和 `mdm.Machine.status` **仍然是人工维护**，
而仓库大屏、生产总览、排产读的正是后两个字段。

`docs/iot-twin-integration.md:14` 也明说了这是有意的保守设计：
> 「已有 WCS 业务设备可在 IoT 设备台账中关联；**同步目录不会自动修改业务设备台账**。」

**缺口 B：实时推送**（见第 3 步）。另外 `DataPoint` 的类注释明确写了它**只存最新值、不做时序**：
> 「历史曲线请接 InfluxDB / TDengine / TimescaleDB，本表只做"当前值缓存"。」

⇒ **不要**往业务库里加"设备遥测时序表"。真要看历史曲线，是接时序库的事，
   不是再加一张 `EquipmentTelemetry`。这是已被论证过的架构决定，不重开。

### 3.4 缺口 A：已裁定为方案 A，已落地（2026-10-25）

2026-10-24 项目决策 **方案 A：只反写可达性（online / offline）**。已实现并测试通过（13 条）。

**落地位置**：新增 `openplatform/status_bridge.py`（唯一实现）+ 两处调用点 + 一个横扫。

| 事项 | 做法 |
|---|---|
| 采集成功 | `process_job` 里 `ingest()` 之后 → `bridge_reachability(device, True)` → 台账 online |
| 通信失败 | **只有 `IntegrationError`** 才反写 offline。权限/校验/自身 bug 不代表设备不可达，反写就是误判 |
| 心跳超时 | `sweep_stale_equipment()` 把"关联了 IoT 且超时"的 online 打回 offline；`iot_worker` 每 30 秒调一次 |
| 不夺人工权限 | `WRITABLE = {online, offline}` 硬编码。`fault`/`manual`/`estop` 采集最多更新 `last_seen_at`，绝不动 `status` |
| 不误伤 | 横扫只处理 `iot_devices__isnull=False` 的台账 —— 没接采集的 online 是人工填的 |
| 可追溯 | 新增 `WcsEquipment.status_source`（manual / iot / timeout）+ 迁移 `0004` |
| 实时 | 状态变化时 `publish("wcs.equipment", "status", …)` 推给 SSE，大屏不必等 30 秒轮询 |

**为什么要动既有的「心跳超时不自动改 status」裁定**

`wcs/models.py` 原来写死了一条规则：心跳超时不自动改 status，理由是**无法追溯**
（"是设备自己报的、是人按的、还是后台任务改的，三者混在一个字段里"）。
方案 A 要的正是自动反写，所以不是推翻它，而是**补齐它要的前提**：
加 `status_source` 之后，落到字段上的是 `offline + timeout`，一眼看出不是人判的。
同一次改动里，`status` 的 help_text、`heartbeat_state()` 的 docstring、
`save()` 的注释都已同步更新 —— 不留一处还在说旧规则的自相矛盾文字。

**测试钉死的四件"不该发生的事"**（都属不报错的静默错误）：
1. 采集把人工置的 `fault` 改回 online → 现场误以为已修复
2. 校验失败被当成设备离线 → 正常设备在大屏上变红，之后没人再信这块屏
3. 横扫误伤没有采集来源的人工台账
4. `status_changed_at` 没刷新（= 绕过 `save()`），"故障持续多久"永远是错的

**机台侧（`mdm.Machine`）没有落地，需要单独裁定**

`MachineStatus` 是 `running / standby / fault / maintenance / retired`，
**没有 online/offline 这一维** —— 它是"生产运行状态"，不是"连通状态"。
把采集到的 online 写成 `running` 会把待机机台报成运行中，
直接污染 `running_machines` 指标和排产候选池（`status in (running, standby)`）。
要让机台也有"在线"这个维度，需给它加独立字段（如 `connectivity`），那是另一件事。


## 4. 第 3 步：前端接入（替掉 30 秒轮询）

- `wms_screen.js` / `production_screen.js` / `twin.js`：把 `setInterval(load, 30000)` 换成
  `EventSource`，保留一份"连不上就退回轮询"的降级路径。
- `twin.js` 顺手解决它自己承认的**跨请求不一致**：7 个请求改成 1 个 SSE 事件里的合并载荷。
- **降级必须是默认安全的**：SSE 不可用 → 自动回轮询，不是白屏。

## 5. 第 4 步：前端拆分试点（仅一页）

现状：`base.html` 4,647 行 + `app.js` 12,791 行 + `app.css` 2,897 行 = **20,335 行**。

**只做一页试点，验证模式，不批量迁移。** 选 `task_pool`（4,778 字符，最小的实质页面；
三个 iframe 页 `sim_readiness`/`wms_screen`/`production_screen` 已经是隔离的，没有拆分价值）。

拆法：
- 模板 → `templates/app/pages/task_pool.html`，`base.html` 里改 `{% include %}`
- JS → `static/js/pages/task_pool.js`，挂在 `window.MES.pages` 上注册
- 模式验证通过后，剩下 36 页按同一模式分批，**每批 3~5 页，每批跑一次全量断言**

### 最大风险：2,658 条断言是对 `app.js` 做文本匹配的

搬走代码会让一批断言变红。处理规矩：

- **改路径，不改语义**：断言从读 `app.js` 改成读新文件，判据本身不动。
- **不许删断言**。若某条断言守的文本确实已不存在，**停下报告**，由人判断它守的是"行为"还是"现状"。
- 开工前先跑一次基线并记下条数，改完再跑，条数只能相等或增加。

## 6. 明确不做

| 不做 | 理由 |
|---|---|
| PostgreSQL | 项目约定延后 |
| 真实 Modbus / OPC UA / MQTT 驱动 | 供应商接口未确认，写了也是猜 |
| 多 worker 的 Redis pub/sub | 先满足单机演示；限制写进注释 |
| 批量迁移 36 页 | 试点通过后再分批 |
| 拆微服务 / 换前端框架 | 已论证过，95 人天且收益为负 |

## 7. 排期

| 步 | 内容 | 依赖 | 验证方式 |
|---|---|---|---|
| 1 | SSE 管道 | 无 | `manage.py test common.tests_sse` |
| 2 | 采集层 | 第 1 步的 `publish()` 契约 | `manage.py test wcs.tests_collector` + `--once` 实跑 |
| 3 | 大屏去轮询 | 第 1、2 步 | 浏览器实测 + 断网降级测试 |
| 4 | 拆分试点 1 页 | 无（但排最后，避免干扰前三步验证） | `node static/smoke.test.js` 条数不减少 |
