# Open Smart-Factory 开源智慧工厂平台

**一套能直接跑起来的轻量 MES / WMS / 数字孪生演示系统** —— 一条命令起环境，
覆盖 **销售订单 → 生产工单 → 派工 → 报工与质检 → 入库 → 发货 → 追溯** 完整闭环，
并按**车间维度**做行级数据隔离。

```bash
docker compose up --build     # 然后打开 http://127.0.0.1:8000
```

演示账号 `admin / admin123`；只看制袋车间（越权矩阵演示）用 `chejian / demo1234`。

🎬 **[2 分 45 秒演示视频](docs/demo/demo.mp4)** —— 从生产总览一路点到数字孪生和车间隔离

![生产总览](docs/images/screens/01-production-overview.png)

| | |
|---|---|
| 许可证 | [Apache-2.0](LICENSE)（可商用，商标不授权，见 [NOTICE](NOTICE)） |
| 技术栈 | Python 3.12+ / Django 6 / DRF / Alpine.js / ECharts / three.js |
| 规模 | 12 个 Django app · 约 15.6 万行 Python · 3280 个测试方法 / 9400+ 处断言 |
| 依赖 | 单文件 SQLite，无需 Redis / MQ / 中间件；前端无构建链 |

## 30 秒看懂它

**这不是"能跑通的 Demo"，是把一套真实落地的 MES/WMS 拆开给你看。**
每一处关键设计都写了"为什么这么设计"，不只是"做了什么"。

<table>
<tr>
<td width="50%"><img src="docs/images/screens/02-work-orders.png" alt="生产工单"><br><b>生产工单</b> —— 计划产量由派工+报工累加出来，不是直接赋值的终态</td>
<td width="50%"><img src="docs/images/screens/04-routes.png" alt="工艺路线"><br><b>工艺路线</b> —— 7 个产品 7 条差异化工序链，不是共用一条</td>
</tr>
<tr>
<td><img src="docs/images/screens/05-wms-grid.png" alt="库位网格"><br><b>库位网格</b> —— 840 个货位按货架参数批量生成，占用/锁定/损坏分态</td>
<td><img src="docs/images/screens/06-asrs-3d.png" alt="立库 3D"><br><b>立库 3D</b> —— Three.js 透视视图，与 2D 网格同一份数据</td>
</tr>
<tr>
<td><img src="docs/images/screens/07-wms-screen.png" alt="仓库大屏"><br><b>仓库大屏</b> —— 库存/库位占用/设备心跳/近 7 天出入库同屏</td>
<td><img src="docs/images/screens/08-twin.png" alt="数字孪生"><br><b>数字孪生</b> —— 厂区运行大屏，机台状态、报警、车间达成率实时联动</td>
</tr>
</table>

## 它值得你花时间看的四个地方

**① 车间数据隔离是一套机制，不是散落的 filter。**
全系统只有一个入口 `common/scope.py::scoped()`，禁止别处手写 `filter(workshop__in=...)`。
用 `chejian`（只授权制袋车间）登录，下面五处看到的必须是同一套数据——
口径不一致即为越权漏洞：

```
/api/v1/mes/work-orders/     /api/v1/om/orders/     /api/v1/wms/inventories/
/api/v1/dashboard/summary    /admin/ 首页
```

**② 业务规则只有一份实现，图表和服务层调同一个函数。**
防超量（转工单）、防超交（发货）走同一个 `order.max_deliverable_qty`，
不会出现"排产放行 5% 但发货卡 0%"这种自相矛盾。
超交允收率是三层继承（工单 → 订单 → 产品），"非 0 才生效"意味着 0 表示"本层不表态"。

**③ 并发安全单号。**
`NoSequence` 独立序列表：`get_or_create` 保证行存在 → `select_for_update()` 锁行 →
读改写在同一事务内完成。业务代码一律用 `next_no("WO")`，不要自己写"最大单号 + 1"。

**④ 演示数据能演示"过程"，不是凑出漂亮的终态。**
工单数量从 0 开始、由派工+报工累加出来；派工走服务方法（防超派校验、
NoSequence 取号、状态机都真的走一遍）。所以点开派工单页有数据、追溯链在数据层是通的。

## 面向谁

- **产品 / 项目经理**：想快速看懂制造业系统怎么落地，尤其是软硬集成项目里
  「软件没测完、硬件没到位」时怎么切分批上线
- **开发者**：需要一套可改的 MES 骨架，12 个 app 边界清楚、约束写成了文档
- **教学团队**：拿它做案例，4000+ 条断言覆盖了大部分容易讲错的地方

> 本仓库是**演示系统**，不是开箱即用的生产产品。演示数据全部为虚构，
> 不含任何真实客户、员工或第三方厂商信息——这条由自动化守卫强制（见文末「数据脱敏」）。

**已实现的能力**

- **主数据**：产品 / BOM（多版本单头）/ 工艺路线 / 工序 / 机台 / 物料多单位换算
- **生产闭环**：销售订单 → 工单（1:1）→ 派工单（按工艺自动生成）→ 报工 → 质检 → 倒扣
- **仓储**：仓库/库区/库位、库存、入库申请、收货上架、发货、盘点
- **设备**：WCS 设备台账、状态与心跳、命令下发（MQTT / REST）
- **数字孪生**：Three.js 场景搭建、图层契约、资产树、拓扑大屏、GIS 图层
- **开放平台**：物模型 / 数据点 / 南向驱动（Modbus / OPC UA / MQTT / HTTP）/ 北向系统
- **运营分析**：订单交付、产能、瓶颈、趋势看板

**目录导航**

- 后台管理：`/admin/`（django-unfold 皮肤）
- 前端作业台：`/app/`
- 业务 API：`/api/v1/...`
- 文档入口：[使用和维护文档](docs/documentation_guide.md) · [约束总表](docs/constraints.md) · [UI 规范](docs/ui_spec.md)

---

## 一、快速开始

### 方式 A：Docker（推荐，一条命令）

```bash
docker compose up --build
```

打开 http://127.0.0.1:8000 ，用 `admin / admin123` 登录。

容器启动时会自动建表并按正确顺序灌完所有演示数据（`docker/entrypoint.sh`），
不需要装 Python、不需要关心版本、不需要记 11 条命令的先后依赖。

### 方式 B：原生 Python

#### 1. 环境准备（Windows / PowerShell 或 Git Bash 均可）

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt
.venv/Scripts/pip install -r requirements-twin.txt   # 数字孪生（可选）
```

依赖版本见 `requirements.txt`（Python 3.13/3.14 + Django 6.1.3 + DRF 3.18.3 + unfold 0.110.1）。

#### 2. 初始化数据库与演示数据

```bash
.venv/Scripts/python manage.py migrate      # 建表
.venv/Scripts/python manage.py seed_demo    # 灌演示数据 + 建演示账号 + 自动排产内置策略（幂等，可重跑）
.venv/Scripts/python manage.py seed_dicts   # 灌数据字典（幂等，可重跑）
.venv/Scripts/python manage.py sync_roles   # 把角色权限同步到 Django Group

# 仓储设备（WCS）演示台账 —— 三步有先后，不能跳
.venv/Scripts/python manage.py seed_asrs              # 立库仓 + 库区（下面两条依赖它）
.venv/Scripts/python manage.py seed_wcs_devices       # 7 台设备，含急停/故障/心跳三档样本
.venv/Scripts/python manage.py seed_wcs_iot_devices   # 按台账的接入方式补建南向设备

# 立库货位（按上面 seed_asrs 的货架参数批量生成；默认只预览）
.venv/Scripts/python manage.py seed_asrs_locations --apply

# 数字孪生演示（装组件库 + 车间模板 + 编译并发布一个场景到大屏）
.venv/Scripts/python manage.py seed_twin_demo
```

> **这两条不跑会怎样**：仓库大屏中间的 3D 立库只有线框（货架画得出来、格口没有
> 数据可填），「数字孪生」页是空画布（`TwinScreenScene` 一条记录都没有）。
> 两种情况都**不报错**，看起来像"渲染坏了"——2026-11-26 有人照着这份文档起环境，
> 为此排查了两小时。`seed_twin_demo` 就是为了让"起完就能看"成立而存在。
>
> `seed_twin_demo` 的四步都可重复执行：组件库与模板复用 install 命令的幂等，
> 编译按 sha256 复用同一份产物，发布只在该大屏**还没有内容**时才写
> （不想覆盖别人发布的版本，需要覆盖就加 `--force`）。

> **仓储设备页只显示"接得进来"的设备**（2026-11-12 起）：堆垛机、四向车、
> 提升机、输送线、RGV、AGV、拆码垛。货架、行吊、液压升降平台、显示屏、称重模块
> 没有通讯口，留在台账里当资产，但不进这一页。
> 判据是台账字段 `control_access`（留空按设备类型兜底）。要看全部资产：
> `/api/v1/wcs/equipments/?access=all`，或后台「WCS 设备」。
>
> 最后一条命令是补两边的数据差：台账（`.xls` 导入）和南向设备（IoT 采集侧）
> 原来是两套互不关联的数据，这条命令按 `Device.equipment` 把需要接入的设备挂上，
> 幂等可重跑。**只建关联与物模型，不写任何地址/密钥** —— 通讯参数要按现场配。

> `seed_demo` 会**无条件重设演示账号密码**（不是只在新建时设），
> 所以重跑一次就能把被人改过的密码恢复成文档里的值。

### 3. 启动

```bash
.venv/Scripts/python manage.py runserver
```

打开 <http://127.0.0.1:8000/> 会自动跳到 `/app/`，未登录再跳 `/login/`。

### 4. 想让演示数据"活"起来（可选）

`seed_demo` 把日期固定在演示基准日（2026-10-17/20、订单交期 10-25），
而页面上的趋势图是**相对今天**取数的 —— 跑 seed 的日子离基准日越远，图越空，
而且不报错、只是"看起来没数据"。另外立库货位默认全空，3D 视图是一片灰。

补三条命令即可（都幂等）：

```bash
.venv/Scripts/python manage.py seed_demo_recenter --apply   # 日期平移到今天附近
.venv/Scripts/python manage.py seed_assign_tasks             # 造 3 条待执行上架任务
.venv/Scripts/python manage.py seed_material_stock --apply   # 按 BOM 需求补原料库存
```

> Docker 方式已包含这三条。

**为什么不直接把 `seed_demo` 改成"相对今天"**：那样每次跑出来的演示库都不一样，
而 seed 的价值恰恰是可复现 —— 同一份代码应该得到同一份数据。
所以拆成"造固定基准日数据"+"平移到今天"两条命令。

---

## 二、演示账号

| 账号 | 密码 | 角色 | 可见车间 | 用来验证什么 |
|------|------|------|----------|--------------|
| `admin` | `admin123` | 系统管理员 | 全部（超管） | 后台全部功能 |
| `zhuguan` | `demo1234` | 生产主管 | 全部（不限车间） | 管理层看全厂 KPI |
| `jihua` | `demo1234` | 计划员 | 全部 | 建订单、排产、转工单 |
| `xiaoshou` | `demo1234` | 销售员 | 全部 | 订单、发货 |
| `cang` | `demo1234` | 仓管员 | 全部 | 仓库、库存、出入库 |
| `chejian` | `demo1234` | 车间主任 | **仅 bag 制袋** | **越权矩阵**：只能看到制袋车间的数据 |
| `jitai` | `demo1234` | 机台长 | **仅 bag 制袋** | 同上 |
| `guest` | `demo1234` | 只读访客 | 需在后台单独授权 | 未授权时看到空列表（不是全量） |

> ⚠ 车间维度的演示账号，车间归属**必须指向有派工单的车间**（现网制袋车间派工单最多）。
> 授权给一个没有数据的车间不会报错，只会让所有按车间过滤的页面变成空列表 ——
> 看起来像"数据丢了"。`seed_demo` 结束时会自检（`workshop_scope_gaps`），
> 归属错会直接报错退出，不让你带着这个问题去演示。

**最重要的一个账号是 `chejian`**：它只被授权了制袋车间。
用它登录后，下面五处看到的**必须是同一套制袋数据**，口径不一致即为越权漏洞：

```
/api/v1/mes/work-orders/
/api/v1/om/orders/
/api/v1/wms/inventories/
/api/v1/dashboard/summary
/admin/ 首页
```

车间授权的维护入口：`/admin/common/userworkshop/`。

---

## 三、目录结构

```
open-smart-factory/
├── config/            # 项目配置（settings / 总路由）
├── common/            # 公共层：车间过滤、响应信封、单号序列、数据字典
│   ├── scope.py       #   scoped() —— 全系统唯一的车间数据范围收口
│   ├── api.py         #   ok()/fail()/exception_handler/TraceMiddleware
│   ├── models.py      #   RequestContext、NoSequence、DictType/DictItem
│   └── enums.py       #   Workshop 车间枚举（权威定义）
├── mdm/               # 主数据：产品 / BOM / 工艺路线 / 机台
├── om/                # 订单：销售订单（转工单、可发货量、发货）
│   └── services.py    #   SalesOrderService —— 业务规则与事务集中地
├── mes/               # 制造执行：生产工单 / 报工 / 质检
│   ├── services.py    #   WorkOrderService.report_progress（锁行 + 状态机）
│   └── handlers.py    #   物料倒扣及历史产出处理
├── wms/               # 仓储：仓库 / 库位 / 库存 / 出入库流水
├── dashboard/         # 仪表盘：汇总 API、图表 API、单据追溯、自定义后台首页
│   ├── charts.py      #   4 个 ECharts 数据接口
│   └── trace.py       #   单据全生命周期追溯
├── static/            # 前端静态资源（勿在 Python 层改动）
├── templates/         # 模板
└── db.sqlite3         # SQLite 数据库（不入版本库）
```

---

## 四、核心机制（改动前请先读这段）

### 1. 车间数据范围：`common/scope.py`

全系统**唯一**的车间过滤入口，禁止在别处手写 `filter(workshop__in=...)`：

```python
from common.scope import scoped

scoped(WorkOrder)                        # 模型自身有 workshop 字段
scoped(SalesOrder, "product__workshop")  # 通过关联路径（订单无车间字段）
```

语义：

| 当前用户状态 | `scoped()` 返回 |
|--------------|-----------------|
| 管理层 / 超管 | 全量 |
| 授权了若干车间 | 这些车间的数据 **+** `workshop=''` 的全厂共用数据（规则 R0） |
| 未授权任何车间 | 空集（**不是全量**） |

规则 R0 的由来：成品仓/原料仓的 `workshop` 是空串，若只按 `__in` 过滤，
车间主任打开库存查询会永远看到 0 条 —— 语义上空串表示"不属于任何车间"的全厂共用资产。

### 2. 业务闭环与两条防超量规则

```
销售订单 → 生产工单 → 派工、报工与质检 → 周转标签 → 入库申请 → 仓管确认到库 → 发货
```

- **R1 防超量**：`om/services.py` 转工单时，已排产 + 本次 ≤ 订单量 ×(1+允收率)
- **R2 防超交**：`om/services.py` 发货时，已交 + 本次 ≤ 同一上限

生产完工不会自动增加成品库存。通过「制造执行 → 生产工单／派工单 → 周转标签」制签并发起入库申请，再由仓管在「仓储与调度 → 任务与设备」核对标签和目标库位、确认到库后更新库存。支持分批申请和确认；具体可操作范围以权限及单据状态为准。

两条规则走**同一个** `order.max_deliverable_qty`，所以不会出现
"排产放行 5% 但发货卡 0%"这种自相矛盾。

### 3. 超交允收率三层继承

`common/models.py` 的 `effective_over_delivery_rate(order)` 是**单一函数**：

```
工单(非0) → 订单(非0) → 产品 → 0（严格不允许超交）
```

"非 0 才生效"意味着 0 表示"本层不表态，继续往上级找"。

### 4. 并发安全单号

`common/models.py` 的 `NoSequence` 独立序列表：`get_or_create` 保证行存在 →
`select_for_update()` 锁住该行 → 读改写在同一事务内完成。
业务代码一律用 `next_no("WO")`，不要自己写"最大单号 + 1"。

### 5. 统一响应信封（`common/api.py`）

```json
{"code": 0, "message": "ok", "data": {...}, "count": 20, "results": [...]}
```

`count` / `results` 是 `data` 的**别名**，前端老代码无需改动。
每个响应都带 `X-Trace-Id` 与 `X-Response-Time-ms` 响应头。

---

## 五、主要 API

### 数据字典（前端下拉框从这里取）

```
GET  /api/v1/common/dict/{code}/          # 例：/dict/workshop/ 返回 7 个车间
GET/POST  /api/v1/common/dict-types/      # 字典类型维护
GET/POST  /api/v1/common/dict-items/      # 字典项维护
```

内置字典（`is_system=True`）**不允许删除**，只能改显示名与排序。

对已存在的计量单位（`uom`）和产品分类（`product_category`）字典项，
`PATCH /api/v1/common/dict-items/{id}/` 不允许变更编码 `code` 或所属字典
`dict_type`：变更时返回 400；回传原值及修改显示名等其他字段仍可用。
需要换编码或类型时，应先新增目标字典项，再逐项迁移引用并核对历史数据，
最后按引用检查结果决定是否停用或删除旧项。此前直接通过 API 改这两类锚点
的客户端需要调整；其他字典类型本次保持原有行为。

### 图表（返回 ECharts 可直接用的结构）

```
GET /api/v1/dashboard/charts/production-trend?days=14      # 报工/良品/良品率/完工数
GET /api/v1/dashboard/charts/workshop-achievement           # 各车间达成率（横向柱状）
GET /api/v1/dashboard/charts/order-delivery?days=30         # 应交/实交/逾期
GET /api/v1/dashboard/charts/scrap-rate?top=10              # 报废率 Top 产品
```

统一返回 `{"x": [...], "series": [{"name","data"}], "meta": {...}}`，前端不做整形。

### 工艺路线画布（AntV X6）

```
GET /api/v1/mdm/routes/{id}/layout/     # 取画布布局
PUT /api/v1/mdm/routes/{id}/layout/     # 存，校验 dict / 节点<=200 / 边两端必须存在
```

**节点 id 规则**：节点 id 就是**工序主键的字符串**（`"17"`），不是 `"step-17"`。
必须与前端 `String(s.id)` 严格一致，否则同一个工序会出现两个节点或直接从图上消失，
而且不报错、只是"看起来不对"，极难排查。

`GET` 在 `layout` 为空时（从没保存过，或工序改动后被置空）会按 `seq`
**自动生成一条水平直线布局**并返回，响应里 `generated: true`；
顶层直接给 `nodes`/`edges`，同时保留 `layout` 字段兼容旧写法。

`PUT` 请求体（与前端实际载荷一致）：
```json
{"nodes":[{"id":"17","x":60,"y":120}],
 "edges":[{"source":"17","target":"18","sourcePort":"out","targetPort":"in"}],
 "names":{"17":"印刷","18":"复合"}}
```
`names` 是"画布里改了节点名 → 同步回工序名"的映射：
**值去空白后为空则不改**（不能把工序名改成空），超过 128 字返回 400。

### 工序（工艺路线双视图的"列表样式"）

```
GET    /api/v1/mdm/routes/{id}/steps/            # 该路线工序，按 seq 升序
POST   /api/v1/mdm/routes/{id}/steps/            # 新增工序（seq 可省，后端取 max+1）
PATCH  /api/v1/mdm/steps/{pk}/                   # 改单道工序
DELETE /api/v1/mdm/steps/{pk}/                   # 删工序
POST   /api/v1/mdm/routes/{id}/steps/reorder/     # 重排，返回重排后的工序列表
```

重排入参 `{"ordered_ids":[3,1,2]}`，成功后 seq 变为 1,2,3。

三条要点：

1. **`(route, seq)` 有唯一约束**，所以重排是"先把全部 seq 统一 `+10000`
   （临时号段）`bulk_update` 一次，再按目标顺序写回 1..N"两段式。
   **逐条 update 是绕不过去的** —— 任何更新顺序下，中间态总有两条 seq 相同。
2. **`ordered_ids` 严格校验**：长度必须等于现有工序数、集合必须完全一致、
   不能有重复，否则 400 + 中文说明。工序是有向无环图，少一个 id 就会静默
   丢掉一道工序的顺序，事后极难发现，所以宁可当场拒绝。
3. **改 `seq` 撞上已占用的序号时不自动顺延**，而是返回 400 并提示改用
   `/reorder/`。因为改 seq 是用户主动的排序意图，自动顺延会让
   "我想插到第 2 位"变成"它跑到末尾了"。

**画布失效**：工序的 `seq` / `name` 变化（PATCH / 新增 / 删除 / reorder）后，
后端把 `ProcessRoute.layout` 置空，下次 `GET /layout/` 会按新顺序重新生成，
前端不必自己判断"画布是不是过期了"。改工时/车间/节拍**不会**置空
（不影响位置与连线），避免每次改个数都要重画。

**车间数据范围**：工序可见性取决于所属路线的产品车间。车间受限用户
只能改自己可见车间的工序（PATCH/DELETE 都校验），新增时改车间会走
`assert_in_scope()`——客户端传的 workshop 必须落在可见范围内。

### 单据追溯

```
GET /api/v1/trace/{sales_order|work_order|product}/{单号}/
```

### 派工单（工单 → 派工单 → 机台）

派工单是**生产工单的子单**：一张工单可派多张（不同机台 / 班组 / 工序）。
工单是"计划"，派工单是"执行单元"，报工挂派工单上。

```
GET  /api/v1/mes/work-orders/{id}/dispatches/          # 工单下的派工单
POST /api/v1/mes/work-orders/{id}/dispatch/             # 批量派工
GET  /api/v1/mes/dispatches/                           # 派工单列表（机台待办）
POST /api/v1/mes/dispatches/{id}/claim/                 # 机台认领
POST /api/v1/mes/dispatches/{id}/start/                 # 开始执行
POST /api/v1/mes/dispatches/{id}/pause/                 # 暂停
POST /api/v1/mes/dispatches/{id}/finish/                # 强制完工
```

派工入参：

```json
{"plans": [{"step_id": null, "workshop": "flexo", "machine_id": 1,
            "team": "柔印一班", "plan_qty": 600}]}
```

返回 `{"created": [{id, dispatch_no, workshop, workshop_display,
machine_name, team, plan_qty}]}`。

三条业务规则（实现见 `mes/models.py::DispatchList.dispatch_from_work_order`）：

1. **防超派**：已派 `plan_qty` 合计 + 本次 ≤ 工单 `plan_qty`，超出直接 400。
   （刻意不引超交率 —— 工单层已有"超交允收率"继承，派工再加一层会让口径
   变成两个维度相乘，现场解释不清。）
2. **状态机**：`待派工 → 已派工 → 执行中 ⇄ 暂停 → 已完工`，
   非法流转抛 `IllegalTransition`，视图翻译成 400 + 中文原因。
3. **报工必须挂派工单**：报工时带 `dispatch_id`，服务层用 `F()` 表达式同步累加
   该派工单的 `done_qty/good_qty/scrap_qty`，并在达标（`done_qty ≥ plan_qty`）
   时自动完工。不带 `dispatch_id` 就是整批报工（兼容老前端）。

---

## 六、部署前必做

1. **生成 SECRET_KEY**：
   ```bash
   python -c "from django.core.management.utils import get_random_secret_key as g; print(g())"
   ```
   设进环境变量 `SECRET_KEY`。
2. **关掉 DEBUG**：环境变量 `DEBUG=False`。
   （默认值刻意保留 `True` —— 演示环境改 False 会让本地白屏，详见 `settings.py` 注释。）
3. **设 ALLOWED_HOSTS**：默认空列表，上线必须填真实域名，否则请求全被 400 拒绝。
4. **改所有演示账号密码**，或直接删除演示账号。
5. 静态资源：`python manage.py collectstatic`，由 Nginx / 托管服务提供 `staticfiles/`。

---

## 七、常用命令

```bash
manage.py check                              # 配置自检
manage.py makemigrations --check --dry-run   # 迁移是否遗漏（CI 应为 No changes detected）
manage.py test                               # 跑全部测试
manage.py seed_demo                          # 演示数据（幂等）
manage.py seed_dicts --verify                # 只校验字典齐全，不写库
```

## 八、数字孪生与开放平台接入

模型上传、轻量化、版本审核、三维预览及属性行为配置集中在「孪生配置 → 模型资产」当前页面；设备上报、外部系统和 AI 联调位于原开放平台、AI 接入页面内。

模型转换依赖按需安装，Web 服务外另启一个 Django worker，无需 Redis 或 Celery：

```powershell
.venv\Scripts\python -m pip install -r requirements-twin.txt
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py twin_worker
```

支持格式、接口示例、维护命令及现场验收边界见 [数字孪生与开放平台评估及交付说明](docs/twin-openplatform-readiness.md)。真实设备采集与生产业务对接仍需使用现场配置完成联调。

模型源文件默认可上传500MB，管理员可通过环境变量 `TWIN_MAX_UPLOAD_MB` 调整并重启 Web/worker；需同步网关的上传限制。常用 CAD、SketchUp 格式转换及大文件处理步骤见 [模型资产操作说明](docs/model-assets-workflow.md)。

系统内新增 [AI模型生成](docs/ai-model-generation.md)：在AI接入配置生成服务，在模型资产中生成并预览，确认导入后沿用组件配置和审核发布流程。模型导入不再要求预先新建资产；独立场景/任务菜单已合并至模型资产工作区，节点与发布记录直接关联模型版本。

---

## 九、数据脱敏（开源约定）

本仓库从私有项目派生，派生时做了一次性脱敏，并由自动化守卫**持续**防止回退。
四类内容不允许出现在代码与演示数据里：

| 类别 | 规则 | 守卫 |
|---|---|---|
| 第三方厂商 | 设备品牌、系统型号、ERP 产品名一律用中性代号（`ERP-A` / `立库厂商 A` / `rcs_ref`） | `test_no_vendor_brand_in_code` |
| 内网地址 | 只允许 RFC 5737 文档保留地址（`192.0.2.0/24`）与 `example.com` | `test_no_private_ip_in_demo_data` |
| 个人信息 | 客户、员工、联系人全部为「演示客户 / 演示员工 NN」，不含手机号 | `test_no_real_person_name` |
| 项目名 | 统一写作 `Open Smart-Factory` / `open-smart-factory` | `test_project_name_consistency` |

守卫位置：`dashboard/tests_open_source_data.py`。把任一处改回旧值，测试会变红。

**提交前请自检**：

```bash
python manage.py test dashboard.tests_open_source_data
```

---

## 十、参与贡献

- 提交前请跑 `bash tools/check.sh`（Windows 用 `tools/check.ps1`），它检查 UI token、
  字号刻度、输入框 `autocomplete` 等静态约束；改动涉及布局/渲染时再跑 `tools/probes/`。
- 提交信息用 `feat(模块):` / `fix(模块):` / `docs:` 前缀，一次提交只做一件事。
- 不要提交 `db.sqlite3`、`media/`、`tmp/`、以及任何真实业务数据。
- 详细规范见 [CONTRIBUTING.md](CONTRIBUTING.md)；行为准则见 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)；
  安全问题请走 [SECURITY.md](SECURITY.md)，不要开公开 issue。

---

## 十一、许可证与商标

本项目以 **Apache License 2.0** 发布，全文见 [LICENSE](LICENSE)。

**允许**：商用、修改、再分发、私有化部署（包括闭源）。需要保留版权与许可声明；
若修改了文件，需在修改的文件中说明改动（Apache 2.0 §4(b)）。

**不允许**：使用 "Open Smart-Factory" 名称命名你发布的产品或服务，或暗示原作者为你背书
（Apache 2.0 §6 **不授予商标权**）。

前端随分发的第三方组件（Apache ECharts / three.js / OpenLayers / AntV X6 / Alpine.js / 各字体）
各自保留原有许可证，逐项清单与许可证全文位置见 [NOTICE](NOTICE)。

> 为什么是 Apache 2.0 而不是 MIT：多一层**专利授权（patent grant）**——企业法务的常见准入门槛；
> 多一条**商标条款（trademark clause）**——MIT 对此完全沉默。
> 为什么不是 AGPL：本项目面向"想读懂、想跑起来"的读者，
> AGPL 会让企业法务直接放弃评估，与"被看见"的目标相反。

