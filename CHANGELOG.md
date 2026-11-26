# 变更日志（Changelog）

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循[语义化版本](https://semver.org/lang/zh-CN/)。

本项目是**演示系统（demo）**，不是开箱即用的生产产品。版本号表达的是"接口与数据模型的稳定程度"，
不是"生产可用程度"。

---

## [未发布]

### 新增

**物料多单位（multi-UoM，P1）**

- `MaterialUom` 换算表 + `common/uom.py` 作为**全站唯一换算入口**（此前换算逻辑埋在
  `mes/handlers.py::_UNIT_BASE`，只服务倒扣，出入库只能复制一份，两份必然漂移且不报错）
- 销售订单支持指定下单单位；批次（`MaterialLot`）记录按 UoM 计的实收数量
- 迁移：`mdm/0050_merge_duplicate_strap`（合并重复的打包带物料）、`mdm/0051_materiallot_uom_qty`、
  `om/0009_salesorder_entry_unit`

**入库逐卷称重（catch weight）**

- 入库收货支持**逐卷登记实称数量**（净重），实收数量以称重结果为准。
  本版只记净重，不含毛重/皮重 —— 纸卷膜卷不拆包称重，多记两列只会多两处没人填的空。
- 迁移：`wms/0033_task_actual_qty`（任务实收量）、`wms/0034_task_weights`（逐卷称重明细）
- 收货弹窗新增「逐卷实重」一列（逗号分隔，如 `287.5,280,291.5`），填了就忽略左侧「实收」。
  一个上架任务搬 N 卷 —— 货位预占约束要求同一货位同时只能有一条未完成任务，
  所以卷重明细记在任务的 `weights` 里，而不是每卷一条任务。
  与「收货不写库存」的既有口径一致（仍只登记实收并生成上架任务）

### 测试

- `mdm/tests_lot_actual_uom.py`（批次按单位计量）、`om/tests_order_entry_unit.py`（下单单位）、
  `wms/tests_uom_inbound.py`（按单位入库换算）、`wms/tests_receive_weights.py`（逐卷称重）
- 四个模块共 26 条用例全绿

### 修复

**`seed_demo` 跑不起来（README 快速开始的第 4 步直接崩）**

模型演进之后没有回头同步种子命令，同一个命令里藏了三个独立缺陷：

- `WorkOrder` 上删掉的 `machine` / `workshop` 还在传参 → 第一次 `get_or_create` 就抛
  `FieldError: Invalid field name(s) ... 'machine', 'workshop'`。车间归属从 2026-10-19 起
  只在派工单上（`DispatchList.workshop`），工单阶段本就不该有车间。
- 机台按 `machines[i % len(machines)]` 从**全表**取，取到别的车间的机台 → 被
  `DispatchList._dispatch_locked` 的跨车间校验拒掉（"所选机台不属于派工车间"）。
  演示数据不该绕过这条校验，改为只在同车间取机台。
- 机台编码前缀用 `wcode[:2].upper()`，`coating` 与 `composite` 都是 `CO` → 两个车间共用
  `MC-CO-01/02`，`get_or_create` 按 code 匹配，复合车间拿到的是淋膜车间的机台对象。
  `composite` 单独取 `CM`，其余前缀与历史数据一致。

**演示数据里的人名**

`seed_demo` 原本把认领人/报工人写死成「赵强」「孙丽」这类常见姓名。演示数据会出现在公开仓库的
截图与文档里，读者无法判断这是虚构还是真实员工；改为「演示员工 NN」，与其余演示数据的命名一致。

### 文档

- `docs/documentation_guide.md` 按业务模块重写：截图 5 张 → 22 张，每张都标注入口与
  "这页能回答什么问题"，并补了空态说明（出入库单、盘点单、批次查询结果要靠业务动作产生，
  种子命令不造单据）与重新生成截图的方法。
- 新增 `tools/shots/capture.mjs`：Playwright 重拍脚本，逐张独立 context（否则页签条会累积
  前面访问过的页面）、大屏类页面不等 `networkidle`（长轮询永远不 idle）。

---

## [0.1.0] - 2026-11-26

首个开源版本。

### 新增

**业务闭环**

- 主数据（MDM）：产品、BOM（多版本单头）、工艺路线、工序、机台、物料多单位换算
- 销售（OM）：销售订单 → 转生产工单（1:1）、可发货量计算、发货
- 制造执行（MES）：工单 → 派工单 → 报工 → 质检 → 物料倒扣
- 仓储（WMS）：仓库 / 库区 / 库位、库存、入库申请、收货上架、发货、盘点
- 设备与调度（WCS）：设备台账、状态与心跳、命令下发（MQTT / REST）
- 运营分析：订单交付、产能、瓶颈、趋势四组看板接口

**数字孪生（TWIN）**

- Three.js 场景搭建与 2.5D 画布、图层契约（visible / locked / audience 三开关）
- 资产树、拓扑大屏、GIS 图层、模型上传与轻量化 worker

**开放平台（OPENPLATFORM）**

- 物模型 / 数据点 / 南向驱动（Modbus / OPC UA / MQTT / HTTP）/ 北向系统
- 传输仿真任务、命令命名空间与用途标记

**工程约束与守卫**

- `dashboard/tests_open_source_data.py`：10 条数据脱敏守卫，其中 4 条为全仓扫描
  （第三方厂商名、私有网段、真实人名、项目名一致性），均做过变异自证
- `tools/check.sh` / `tools/check.ps1`：4744 条静态断言（UI token、字号刻度、`autocomplete` 等）
- `tools/probes/`：真浏览器几何与交互探针（泳道带、图层契约、拓扑渲染）
- 3,195 个 Python 测试方法

**文档**

- 73 篇设计 / 契约 / 决策文档，分类索引见 [docs/README.md](docs/README.md)
- 术语统一为「中文（English）」并列，见 [docs/glossary.md](docs/glossary.md)
- 架构决策记录（ADR）模板与首批条目：`docs/adr/`

**开源治理**

- Apache-2.0 许可证 + `NOTICE` 第三方组件清单
- `CONTRIBUTING.md` / `CODE_OF_CONDUCT.md` / `SECURITY.md`

### 变更（相对私有版本的脱敏）

本版本由私有项目快照派生，一次性脱敏后重新建库，**不含任何私有提交历史**：

| 项 | 处置 |
|---|---|
| 第三方厂商名与产品型号 | 85 处 → 0，统一改为中性代号（`ERP-A` / `立库厂商 A` / `rcs_ref`） |
| 内网地址 | 全部替换为 RFC 5737 文档保留地址（`192.0.2.0/24`） |
| 真实人名 | 改为「演示员工 NN」/「演示销售 NN」 |
| 项目名 | 统一为 `Open Smart-Factory` / `open-smart-factory` |
| 本机绝对路径 | 20 个文件清零 |
| 内部协作措辞 | 76 处中性化 |

数据模型层面另有一处收敛：AGV 调度协议枚举由品牌标识改为 `rcs_ref` / `generic`，
且不再保留旧值迁移步骤（新库无历史数据需要搬运）。

### 代码规模（`git ls-files` 实测）

| 类别 | 文件 | 行数 |
|---|---|---|
| Python | 713 | 154,805 |
| JavaScript（含 vendor） | 106 | 97,411 |
| 模板 HTML | 48 | 15,030 |
| CSS | 38 | 14,387 |
| Markdown | 106 | 20,786 |

其他：12 个 Django app、200 个模型、166 条路由、196 个迁移。

### 已知限制

- **演示数据全部虚构**，业务数字仅供演示，不代表任何真实企业
- 数据库为单文件 SQLite，未适配 PostgreSQL 的连接池与并发写；生产部署需自行评估
- 未做性能压测与容量规划；大屏与两屏看板为演示级实现
- 前端无构建链（三方库直接 vendor），适合阅读与改造，不适合做大型前端工程基线
- 未实现多租户；车间维度的行级隔离是唯一的数据范围机制
- `twin_samples/` 只保留许可原文与下载脚本，**不含任何第三方 `.glb` 二进制**；
  其中两个样本为**非商用许可**，即便自行下载也不得用于商业交付

### 许可证

Apache License 2.0。允许商用、修改、再分发与闭源私有化部署；
需保留版权与许可声明，且**不授予商标权**（不得用本项目名称为你的产品命名或暗示背书）。
第三方组件各自保留原许可证，清单见 [NOTICE](NOTICE)。
