# 术语表（Glossary）

> 规则：**中文（English）** 并列。同一个概念只允许一种英文写法，否则将来翻译会分裂成多份。
> 出处标了「ERP-A」的是对照ERP-A截图时确认的行业叫法；标「本项目」的是我们已经用的枚举/字段名。
> 新增术语先查本表，不要就地造词。

## 1. 生产与工序（Production & Operations）

| 中文 | English | 说明 |
|---|---|---|
| 生产工单 | work order (WO) | 一个产品的生产批次 |
| 派工单 | job order / dispatch order | 工单按工序拆到车间/机台的一张小单；本项目 `DispatchList` |
| 工序 | operation step / process step | 本项目 `ProcessStep`，是"某条路线下的一步"，不是工序类型 |
| 工序类型 | operation | 制布/凹印/淋膜/制袋这类**做什么工艺**的加工能力，可跨路线复用；本项目 `Operation` 主数据 |
| 工作中心 | work center | **用哪组机器做**（吹膜机组/印刷机组/包装台）；本项目 `WorkCenter` 主数据，2026-11-20 从自由字符串改 FK。比工序类型细、比机台（machine）粗 |
| 工艺路线 | routing / process route | 本项目 `ProcessRoute`；ERP-A叫"工艺路线" |
| 报工 | production reporting / operation confirmation | 车间上报"这道工序做了多少、良品/报废多少" |
| 完工 | finish / completion | 派工单达标后收尾 |
| 开工 | start / claim | 本项目界面统一叫「开工」，`key` 仍是 `claim` |
| 良品 | good quantity / yield | 与报废（scrap）相对 |
| 报废 | scrap | |
| 在制（在制品） | WIP (work in process) | |
| 派工 | dispatch | |
| 排产 | scheduling | 本项目用 OR-Tools CP-SAT 把工序排到机台与时间 |
| 节拍 / 标准产能 | cycle time / standard rate | 本项目 `Machine.rated_speed`、`ProcessStep.std_rate` |

## 2. 工序产出的三种方式（本项目 `output_mode`）

| 中文 | English | 枚举值 | 含义 |
|---|---|---|---|
| 完工入库 | post output to stock (inbound) | `inbound` | 良品数入 `output_warehouse` 指定的仓 |
| 原位流转（不入库） | pass-through, no output posting | `none` | 不产出、不入库（凹印就是这条：印的还是那张外购膜） |
| 转库（线边→成品仓） | stock transfer (line-side → finished goods) | `transfer` | 从上游线边仓转到目标仓（质检入库放行） |

## 3. BOM

| 中文 | English | 说明 |
|---|---|---|
| 物料清单 | BOM (bill of materials) | |
| BOM 单 / BOM 单头 | BOM header / BOM document | 本项目 `BomHeader`；一个产品可以有多张 |
| BOM 版本 | BOM version / revision | 同产品多套并存，靠"默认"决定用哪套 |
| 默认 BOM | default BOM | 新建工单时的缺省版本 |
| 子项 | component / BOM line | BOM 行；ERP-A叫"子项明细" |
| 用量 | quantity per | 生产 1 个父项消耗多少子项 |
| 损耗率 | scrap rate / loss rate | 本项目 `loss_rate` |
| 净用量 | net quantity | 用量 ×（1 + 损耗率） |
| 审核 / 反审核 | approve / un-approve (revoke approval) | ERP-A两个按钮就叫「审核」「反审核」 |
| 生效日期 / 失效日期 | effective date / expiry date | ERP-A BOM 行上有这两列 |

## 4. 物料与库存（Materials & Inventory）

| 中文 | English | 说明 |
|---|---|---|
| 物料 | material / item | |
| 物料档案 | material master | 原料/包材的身份是字符串编码，不是 Product |
| 库存 | inventory / on-hand stock | |
| 在途 | in-transit | 已下单未到货；**MRP 的关键输入之一**，我们还没有 |
| 安全库存 | safety stock | |
| 库位 / 货位 | storage location / bin | 本项目 `Location` |
| 仓库 | warehouse | |
| 线边仓 | line-side warehouse / supermarket | 车间旁的暂存仓 |
| 立库（自动化立体仓库） | AS/RS (automated storage & retrieval system) | 本项目两座：堆垛机库 + 四向穿梭车库 |
| 入库 / 出库 / 移库 | inbound / outbound / transfer | 单据类型；注意与 §2 的 `inbound`（工序产出方式）**不是一个东西** |
| 收货 | receive / goods receipt | 不写库存，只登记实收并生成上架任务 |
| 上架 | putaway | 任务完成那一刻才写库存 |
| 盘点 | stocktaking / cycle count | |

### 4.1 仓储设备（Warehouse Equipment）

> 依据：《物流仓储设备 术语》（国标编制说明，SAMR 2020 计划）与 GB/T 18354《物流术语》、
> GB/T 37664《自动化立体仓库 堆垛机 技术条件》、GB/T 30030《自动导引车》。
> 国标是**按设备大类**分的（堆垛机 / 提升机 / 有轨穿梭车 / 输送设备 / 搬运设备 /
> 堆码装卸设备 / 检测与识别设备），我们的 `equipment_type` 与之一一对应。

| 中文 | English | 说明 |
|---|---|---|
| 设备种类 | equipment type | 这台是什么东西。本项目 `equipment_type` |
| 作业环节 | operation stage | 它在流程哪一段。本项目 `stage`：入库 / 库内存储调度 / 出库 / 通用未标注 |
| 接入方式 | control access | 要不要接、怎么接。本项目 `control_access`：WCS 调度 / IoT 采集 / 不接入 |
| 巷道堆垛机 | stacker crane | 沿巷道轨道行走，货叉伸缩取货；库内主力设备 |
| 四向穿梭车 | four-way shuttle | 货架内四个方向行走，可换巷道 |
| 有轨穿梭车 | rail guided vehicle (RGV) | 沿固定轨道往复或环行，多为库前接驳 |
| 提升机 | vertical lift | 垂直输送。国标按负载分托盘 / 箱式 / 载车 / 维修四类 |
| 输送机 | conveyor | 按载体分托盘输送机与箱式输送机；按结构分辊筒 / 链式 / 带式 |
| 自动导引车 | automated guided vehicle (AGV) | 沿导引路径自动行驶，可移载 |
| 码垛/拆垛机器人 | palletizer / depalletizer robot | 自动码垛或拆垛 |
| 检测与识别设备 | inspection & identification equipment | 外形检测 / 称重 / 扫码。**只报结果、不执行动作**，接 IoT 而非 WCS |
| 悬挂起重机 | suspension crane (KBK) | 轻型起重设备，无通讯口，不接入 |
| 升降台 | lift table | 液压升降平台，无通讯口，不接入 |
| 货架 | rack | 存储设施，不是受控设备 |
| 通用/未标注 | shared / unmarked | 清单没写流向 → 记通用。**这是缺数据，不是"它真的跨环节"** |

## 5. 物料消耗（Material Consumption）

| 中文 | English | 说明 |
|---|---|---|
| 领料 | material issue | 按领料单从仓库领出 |
| 领料单 | material issue note / material requisition | 本项目 `mds.MaterialDispatch` |
| 投料单 | material issue note for production | ERP-A的名词；明细**每行带工序名称** |
| 倒扣 | backflush | 不领料也能按 BOM 反算消耗；本项目 `_backflush_materials` |
| 齐套分析 | kitting / shortage analysis | ERP-A「齐套分析」；缺哪些料、缺多少 |

## 6. 计划（Planning）

| 中文 | English | 说明 |
|---|---|---|
| 物料需求计划 | MRP (material requirements planning) | ERP-A「计划管理」的主体 |
| 毛需求 | gross requirement | 需求 × BOM 用量 |
| 净需求 | net requirement | 毛需求 − 库存 − 在途 + 安全库存 |
| 计划订单 | planned order | MRP 算出来的建议单，还没投放 |
| 投放 | release | 计划订单转成采购申请 / 生产订单 |
| 计划方案 | planning scheme | ERP-A：一堆运算开关的集合 |
| 运算向导 | planning run wizard | ERP-A四步：选方案 → 选需求范围 → 计算 → 看结果 |
| 主生产计划 | MPS (master production schedule) | |
| 产品版本 | product version / product engineering revision | 产品工程上的版本（`ProductRevision`），挂在物料身份上，不复制物料主档。**不是** BOM 版本，也不是路线版本 |
| 基本单位 | base unit of measure（base UoM） | 物料在库存账上的**唯一计量基准**（`Product.unit`）。`Inventory` 只存这个单位，报表也按它汇总。替代单位必须先换成它才能落库 |
| 替代单位 | alternative unit of measure（alt UoM） | 采购/销售/生产时更顺手的单位（卷、桶、托盘），只在**单据录入与界面显示**出现，不参与库存记账。一个物料可配多个（`MaterialUom`） |
| 单位倍数 | UoM multiple | **全局**换算：1 万个 = 10000 个、1 吨 = 1000 kg。所有物料一样，写在代码常量 `common/uom.py::_UNIT_BASE` 里，**不要**配成物料级换算 |
| 单位换算率 | conversion factor | **物料级**换算：1 卷打包带 = 1000 米、1 桶胶 = 25 kg。因物料而异，存 `MaterialUom.factor`，方向恒为"1 个该单位 = N 个基本单位" |
| 浮动换算（逐卷称重） | catch weight / variable UoM | 同一物料的换算率**随批次变化**（每卷实重不同），所以真实值记在批次上（`MaterialLot.qty` 实称 + `uom_qty` 卷数，`actual_factor` 由两者反算）。主数据的 `factor` 只是计划值，两者不同**是正常的**。**不要**用主数据 factor 顶替实称 |
| 生产方案 | production version / manufacturing configuration | 把一个产品版本、一张 BOM 单、一条工艺路线组合成的**定义类配置**（`ProductionPlan`）；人工确认后工单选用并冻结快照。**非生产执行、非销售**：车间执行只消费它，销售订单不关心用哪套生产 |
| 工厂 | plant | **独立核算**的生产单位（2026-11-24 确认：11 个工厂各自独立核算）。本项目复用 `OrgUnit(kind='site')`，**不是**独立的 Plant 主数据表。同一产品的不同工厂各建一个生产方案（`ProductionPlan.plant`）组合不同 BOM/路线。**不要用产品版本或 BOM 版本冒充工厂**；也不要叫"基地"——统一叫工厂 |
| 厂区（物理） | site / campus | **地理空间范围**，本项目属数字孪生场地树（`Building`/`FloorLevel`/`SpaceZone`，坐标原点在厂区西南角）。**与组织树的"工厂"不是一回事**：一个厂区里可以有多个工厂，也可以一个工厂跨几处；不许互相代入 |

## 7. 数据质量与设备（Data Quality & Equipment）

| 中文 | English | 说明 |
|---|---|---|
| 质量位 / 数据质量 | data quality | 四档：GOOD / STALE / BAD / UNCERTAIN |
| 可信 / 延迟 / 不可信 / 未知 | good / stale / bad / uncertain | 对应「可信」「延迟 N」「不可信」「未知」 |
| 采集周期 | polling interval | TTL = 3 × 采集周期 |
| 网关 | gateway | |
| 心跳 | heartbeat | |
| 数据点 | data point / tag | 本项目 `DataPoint` |
| 物模型 | thing model | 本项目 `ThingModel` |
| 数字孪生 | digital twin | |

## 7.1 界面与外壳（Shell & Navigation）

| 中文 | English | 说明 |
|---|---|---|
| 外壳 | shell / app shell | 侧栏 + 顶栏 + 内容区那一圈固定框架（`base.html` 的 `.main`） |
| 面包屑 | breadcrumb | 页面路径导航：首页 / 分组 / 当前页（`crumbItems`） |
| 多页签 | tags view（Ant Design Pro 的叫法） | 顶部「已打开页面」那一排（`openTabs`） |
| 页签 | tab | 单个页；**本项目页签不持久化**，刷新即清 |
| 侧边栏 | sidebar / nav | 左侧菜单树（`navGroups`） |
| 折叠态图标栏 | rail | 侧栏收成只剩图标时的形态 |
| 深链 | deep link | 带参数的地址，如 `#workorders?no=WO-xxx` |
| 数据范围 | scope | 顶栏那句「数据范围：全部车间」，来自用户授权 |

## 7.2 组态与监控（SCADA / HMI）

> 2026-11-25 新增。首次出现给全称，同一段内后续可只用中文。
> 依据：ISA-101（HMI 屏幕设计）、ISA-18.2（报警管理）、IEC 62443（工控安全）与本项目 `docs/scada_25d_product_design.md`。

| 中文 | English | 说明 |
|---|---|---|
| 组态 | configuration / HMI configuration | 用图元搭配设备与管线、绑定数据形成监控画面的过程；不是"配置参数"的泛称 |
| 数据采集与监视控制（SCADA） | SCADA (supervisory control and data acquisition) | 偏系统的采集+画面+报警+归档四件套；本项目开放平台承担采集侧 |
| 人机界面（HMI） | HMI (human-machine interface) | 操作员直接看的画面层；本项目的 2.5D 大屏与孪生画布 |
| 2.5D 组态 | 2.5D HMI / isometric mimic | 等轴测投影的立体感画面，不是真 3D；适合设备位置+流向表达 |
| 管道及仪表流程图（P&ID） | P&ID (piping and instrumentation diagram) | 工艺专业的图纸，组态画面的输入，不是竣工图 |
| 设备台账 | device ledger | 位号/名称/规格/联锁说明的资料卡；身份以 `mdm.Machine`/`openplatform.Device` 为准，不复制主数据 |
| 位号 | tag / instrument tag | 设备在 P&ID 与 PLC 点表里的唯一标识（如 P101-A） |
| 点位 | data point | 一个可采集/可判定的量；本项目 `openplatform.DataPoint` |
| 点表 / 点位清单 | tag list | 供 PLC 核对的 AI/DI/STRING 清单；本文方案新增导出能力 |
| 联锁 | interlock | 条件不满足即禁止/停止某动作的规则（如液位低于 1.0m 停泵）；本系统当前无此模型 |
| 报警 | alarm | 越限产生的需确认事件，区别于普通"提示"；含发生/确认/恢复时间 |
| 报警阈值 | alarm threshold | 低低/低/高/高高（LL/L/H/HH）四级限值 |
| 备用自动投运 | standby auto-transfer | 运行设备故障时备用设备按条件自动投入；一用一备轮换按累计运行时间 |
| 仿真 | simulation | 用演示时钟与逻辑推演驱动画面，不写真实点位；与"真实采集"相对 |
| 状态指示 | status indicator | 名称牌前圆点（绿正常/红异常/灰离线）；对齐 ISA-101，不给整台设备染色 |
| 竣工比例对照 | as-built layout | 演示布局按 2~3 倍展开，保留原比例开关 `?layout=asbuilt` 作对照 |

## 8. 容易混的几对

| 容易混 | 区别 |
|---|---|
| 产品版本（product version） vs BOM 版本（BOM version） vs 生产方案（production version） | 产品版本管"这版规格是什么"；BOM 版本管"这版用什么料"；生产方案把前两者加工艺路线组合成一套可投产配置，工单选用时冻结它 |
| 生产方案（production version，定义类） vs 工单（work order，事务类） | 前者是"这批货该怎么做"的配置，归生产工程；后者是"现在做这批"的执行单据，归生产执行。工单只消费方案快照，不拥有方案 |
| 入库（inbound，单据类型） vs 完工入库（`output_mode=inbound`，工序产出方式） | 前者是"单"；后者是"这道工序做完，良品进哪个仓" |
| 工序步（process step） vs 工序类型（operation） vs 工作中心（work center） vs 机台（machine） | 四层粒度：路线下的一步（本产品 `ProcessStep`）／做什么工艺（制布，`Operation`）／用哪组机器做（吹膜机组，`WorkCenter`）／具体哪台（1# 机，`Machine`）。「制布」在 7 条路线里各有一份工序步，但只有一个工序类型 |
| 倒扣（backflush，事后反算） vs 领料（issue，事前领出） | 同一批料只能走一条；两条都走就扣两次 |
| 移库（transfer order，单据） vs 转库（`output_mode=transfer`，工序产出方式） | 同上 |
| 投料单（material issue note for production，BOM 驱动的应投清单） vs 领料单（material requisition，物料搬运的实领/实发） | 两张单，不是同一张：前者答「这道工序该投多少」，后者答「仓库实际发出多少」；`PAGES.issues` 页的「领料」行操作属于投料单，物料搬运页同名的筛选值是另一回事 |
| 组态（SCADA/HMI） vs 数字孪生（digital twin） | 组态回答「现在这台设备什么状态、报警了没」——监视层；孪生回答「这个空间里东西怎么摆、和真实对象怎么对应」——空间与映射层。本项目两者共用 2.5D 画面但数据用途不同，不要互相替代 |
