# 物料与工艺产品功能规划（ISA-95 对照）

> 性质：**产品规划（PRD 前置）+ 拍板落地设计**。v1.1 已写入 4 项拍板结论；P1-4 进入实施。
> 依据：ISA-95 / IEC 62264 Part 1–3（层级、对象、活动）+ ERP-A + SAP 变体配置 + 本仓库实测代码 + 国标 GB 4806.15-2024 等。
> 口径：术语对应是**业务映射**，不代表通过标准符合性认证（沿用 `docs/manufacturing_terminology.md` 第 3 行）。
> 本文引用的一切契约/既有结论均给出仓库内路径；本文件不复制它们的全文。

## 0 一句话结论

**对象基本齐了，缺的是"定义完整性 + 配置入口 + 语义一致性"三块。**
不要新增物料/BOM/工序/批次的第二套主数据——它们的载体都已存在。

### 4 项拍板结论（2026-11-20 项目决策，本节为准）

| # | 用户原话 | 落地结论 |
|---|---|---|
| P0-3 | 成本先不用做这么细，支持扩展就行；成本一般也是要对接财务系统 | **不自建成本精算**。`costing.resolve()` 保持"材料成本 + 可扩展点"，加工费/实际成本留给财务系统（L4 ERP）对接；界面不显示"工艺成本"，不为对接预留假字段 |
| P1-4 | 现在就建主数据 | **立即实施**。新建 `WorkCenter`（工作中心）主数据，`ProcessStep.work_center` 改 FK，字符串存量一次性迁移；详见 §4 |
| P1-1/P1-2 | 同一产品多工厂是否通过版本区分；胶水属性按行业规范自己定义 | **多工厂：已确认 11 个工厂各自独立核算，统一叫「工厂（Plant）」，已实施**（`ProductionPlan.plant`），不能用产品版本冒充，见 §3.3。**胶水属性：按 GB 4806.15-2024 等国标定义**，见 §3.2 |
| P2-1 | 客户提过，但需提炼、抽象产品能力来满足 | **抽象成"特性（characteristic）+ 选版规则（selection rule）"**，不写死客户/克重；复用现有唯一选版入口，见 §3.4 |

### 三段式现状

**已有什么（实测，证据见 §1.1）**

| 域 | 已落地 |
|---|---|
| 物料（material） | `Product` 四类（`finished/semi/raw/packaging`）+ 原料/包材字符串身份 + 12 条物料档案 |
| 物料批次（material lot） | `mdm.MaterialLot` 6 态 + `material-lots/trace/` 谱系端点 |
| BOM（bill of materials） | `BomHeader` 多版本/审核/默认 + `Bom` 任意层树 + `Bom.operation` 工序归属 + 卷积定价 |
| 工序（operation） | `Operation` 工序主数据 + `ProcessStep` 路线实例 + `output_mode` 三态 |
| 工艺路线（process route） | 多版本 + 复制新版本 + 组态画布 + 12 字段执行快照 |
| 生产方案（production version） | `ProductionPlan` 三对象组合 + 三指纹 + 多级 BOM 逐条固化 + 工单冻结 |

**缺什么（按影响排序）**

1. 工作中心（work center）：原是字符串，改名会静默失效 → **P1-4 已实施**（实测 86 道工序：7 种非空、30 条空；旧文档"55/64、9 条空"已过期）。
2. 配置入口：`output_mode` / `output_product` / `output_warehouse` / `default_machine` 四列**界面无入口**，只能靠迁移与命令写 → P0-2。
3. 产品定义（product definition）侧：物料类属性未结构化 → P1-1（胶水按国标先做）。
4. 条件化选版：无按特性选版，"默认"仍是人工切换 → P2-1（抽象能力）。
5. 文档债务：`docs/isa95_product_assessment.md` 的两个 P0 已落地，文档仍写"缺" → P0-1。
6. 单位口径：`Product.unit` 已加字典校验；存量清洗范围待确认（见 §6）。

**我要加的东西不重复什么**

- 不新建 BOM 单头：`mdm.BomHeader` 已存在。
- 不新建工序主数据：`mdm.Operation` 已存在；**工作中心是比工序更细的"机组"维度**，与 `Operation` 不重叠（见 §4.1）。
- 不新建物料编码体系或第二批 `Product`：字符串身份是刻意保留的（`mdm/models.py:45-79`、`:314-341`）。
- 不重做 ISA-95 映射：`docs/isa95_product_assessment.md` 与 `docs/manufacturing_terminology.md` 已做，本文只在其上排期。
- 不新建 `MaterialLot`：已于 2026-11-18 落地（`mdm/models.py:2116`）。
- 不新建第二套选版入口：`bom_lifecycle.production_header()` 是投料与倒扣共用的唯一入口，P2-1 只扩展它。

---

## 1 现状证据（可重放）

### 1.1 落点索引

| 功能 | 模型 / 端点 | 位置 |
|---|---|---|
| 物料档案 | `Product`（12 字段） | `mdm/models.py:204-311` |
| 物料批次 | `MaterialLot` + `LotStatus` 6 态 | `mdm/models.py:2099-2160` |
| 批次谱系 | `GET /mdm/material-lots/trace/` | `mdm/urls.py:13,35` |
| BOM 单头 | `BomHeader`（版本/审核/默认，两条唯一约束） | `mdm/models.py:394-526` |
| BOM 行 | `Bom`（`parent+path+level`，`operation` FK） | `mdm/models.py:529-862` |
| BOM 工作台 | `check/compare/add-line/copy` 四动作 | `mdm/bom_workbench.py:122-194` |
| 成本卷积 | `costing.resolve()`（只算材料，不含加工费） | `mdm/costing.py:17-36,96-210` |
| 生产选版 | `bom_lifecycle.production_header()`（投料与倒扣共用） | `mdm/bom_lifecycle.py:6-32` |
| 工序主数据 | `Operation`（code/name/sort） | `mdm/models.py:342-377` |
| 路线与工序 | `ProcessRoute` / `ProcessStep`（`output_mode` 三态） | `mdm/models.py:886-1022` |
| 工作中心（当前） | `ProcessStep.work_center` 字符串 | `mdm/models.py:953` |
| 执行快照 | `snapshot_steps` 12 字段 + SHA256 + `execution_step` | `mes/route_signature.py:8-42` |
| 生产方案 | `ProductionPlan` / `ProductionPlanBom` + 确认校验 | `mdm/models.py:2032-2096`、`mdm/product_versions.py:109-142` |

### 1.2 已知文档债务（P0-1）

`docs/isa95_product_assessment.md` 2026-11-18 版写"缺 MaterialLot（P0-1）"与"`unit` 不引用 Uom（P0-2）"。
实测两者均已落地（证据见 §0 三段式）。处理：升 v1.1，把 P0-1/P0-2 移入"已完成"，不重写分析正文。

---

## 2 ISA-95 对照（保留 v1.0）

### 2.1 层级定位（Part 1）

ISA-95 把企业控管分 5 层，标准主要处理 **Level 3 ↔ Level 4 接口**。

| 层 | 行业叫法 | 本系统对应 |
|---|---|---|
| L4 业务计划与物流 | ERP | `om` 销售/采购、`mdm` 物料档案与 BOM 顶层结构、**成本/财务** |
| L3 制造运营管理 | MES / WMS | `mes` 工单/派工/报工、`wms` 库存、`mds` 投料 |
| L2 监控与控制 | SCADA / HMI | `wcs` 设备控制、`openplatform` IoT |
| L1/L0 | PLC / 物理设备 | 立库、AGV、机台 |

**归属裁定**：BOM 与工艺路线的顶层结构、成本、供应商归 L4；机台参数、执行状态、批次谱系归 L3。
项目决策 P0-3 正符合此裁定——**成本不进 L3 精算，留给 L4 财务系统**。

### 2.2 对象模型对照（Part 2）

| ISA-95 对象 | 本系统 | 判定 | 动作 |
|---|---|---|---|
| MaterialClass | `Product.category` 字典字符串 | 部分 | 属性模板化（§3.2），不建独立表 |
| MaterialDefinition | `Product(raw/packaging)` + `material_code` | 符合 | 供应商字段在 `MaterialLot` |
| MaterialLot | `mdm.MaterialLot` + trace | 已符合 | 文档债务待修 |
| ProductDefinition | `Product(finished/semi)` + `ProductRevision` | 部分 | 生命周期状态待确认（§3.3） |
| UnitOfMeasure | `Product.unit` → `uom` 字典 | 已符合 | 存量清洗待确认 |
| Operations Definition | `ProcessRoute` + `ProcessStep` | 部分 | 工时成本不做（P0-3） |
| Work Center | `ProcessStep.work_center` 字符串 | 不符合 | **立即建主数据（§4）** |
| 选版 / 变体配置 | `ProductionPlan` 人工确认 | 部分 | 抽象选版规则（§3.4） |

### 2.3 行业做法取舍（ERP-A / SAP）

| 行业做法 | 取舍 |
|---|---|
| ERP-A BOM 单据/工序列/工序主数据 | 已做（`BomHeader`/`Bom.operation`/`Operation`） |
| ERP-A投料单按工序分行 | 已做（`mds.MaterialDispatch`） |
| SAP 生产版本按适用条件自动匹配 | 抽象为"特性 + 规则"（§3.4），不照搬 SKU 爆炸式变体 |
| ERP-A固定/变动损耗双列 | 不抄：单 `loss_rate` 够用，拆两列会破坏倒扣/成本口径 |
| 成本精算 | 不做（项目决策），留财务系统对接 |

---

## 3 拍板落地设计

### 3.1 P0-3 成本：只留扩展点，不自建精算

**决策**：成本不做细粒度工时卷积；`costing.resolve()` 保持"材料成本"单一口径；加工费、实际成本由 L4 财务系统对接。

**具体边界（防止后人误加）**：

- `costing.resolve()` 的 `source` 只保留 `manual / rollup / none` 三种；不新增 `labor` / `overhead`。
- `std_hours / std_rate` 保留为工艺参数，**不参与任何金额计算**，界面标"工时参考，非成本"。
- 不新增"工艺成本""加工费"等金额字段或报表指标（沿用 `docs/reports.md:393-394` 不做金额型指标）。
- 扩展点：若将来接财务系统，只在 L4 侧做成本归集，L3 提供"用料 + 工时"事实数据，不在本系统重算金额。
- 判据：`grep -rn "labor_cost\|overhead\|加工费" mdm/costing.py dashboard/reports.py` 命中数为 0（否定性结论附命令与命中数）。

### 3.2 P1-1 胶水属性：按国标定义（用户授权自行定义）

**依据（网络核实，2026-11-20）**：

| 标准 | 内容 | 本项目用途 |
|---|---|---|
| **GB 4806.15-2024**《食品接触材料及制品用黏合剂》 | 2025-02-08 实施；分**直接接触食品用**与**间接接触食品用** | 胶水合规等级字段的枚举来源 |
| GB 9685-2016 | 食品接触材料用添加剂使用标准 | 添加剂合规声明 |
| GB/T 33372-2020 | 胶粘剂挥发性有机化合物限量 | VOC 限值 |
| GB/T 2794-2022 | 胶黏剂黏度测定 | 粘度单位 mPa·s |
| GB 31604 系列 | 迁移试验方法 | 总迁移量/重金属检测口径 |
| HJ 2541-2016 | 环境标志产品技术要求 | 环保合规 |

**属性字段清单（胶粘剂类，按 ISA-95 MaterialClass "类属性范围"思想，用 JSON 属性模板承载，不建独立表）**：

| 分组 | 字段 | 单位/取值 | 依据 |
|---|---|---|---|
| 合规 | `food_contact_grade` | 直接接触 / 间接接触 / 不适用 | GB 4806.15-2024 |
| 合规 | `compliance_standards` | 多选：GB 4806.15 / GB 9685 / FDA 21 CFR 175.300 / EU 10/2011 | 上述标准 |
| 物理 | `solid_content` | %（固含量/不挥发物） | GB/T 2794 烘箱法 |
| 物理 | `viscosity` | mPa·s @25℃ | GB/T 2794-2022 |
| 物理 | `density` | g/cm³ | GB/T 13354-2025 |
| 物理 | `ph` | — | 行业 TDS |
| 使用 | `mix_ratio` | 字符串，如 `20:1` / `100:50-70` | 厂家 TDS |
| 使用 | `working_concentration` | %（工作液浓度） | 厂家 TDS |
| 使用 | `coating_weight` | g/m²（干胶量） | 厂家 TDS |
| 使用 | `curing_condition` | 字符串，如 `50-60℃ × 48-72h` | 厂家 TDS |
| 使用 | `shelf_life` | 月 | 厂家 TDS |
| 安全 | `voc` | g/L（水基型 ≤50、溶剂型 ≤700） | GB/T 33372-2020 |
| 安全 | `free_formaldehyde` | g/kg（水基型 ≤1.0） | HJ 2541-2016 |
| 安全 | `benzene` / `toluene_xylene` | g/kg | 行业限值 |
| 安全 | `total_migration` | mg/dm² | GB 31604 系列 |
| 性能 | `peel_strength` | kN/m | 行业 TDS |
| 适用 | `substrates` | 多选：OPP / VMCPP / PET / PE / PA / 铝箔 / 纸张 | 厂家 TDS |

**落法（复用优先，不建 MaterialClass 表）**：

- `Product.attributes` JSONField（新增 1 字段），按 `product.category` 决定用哪套属性模板。
- 属性模板存在 `common.DictType` 或配置常量里（沿用现有字典机制），**不新建属性主数据表**。
- `spec` 单字符串保留兼容，不删； attributes 只做结构化补充。
- COA 相关字段（编号/合格）已在 `MaterialLot`，不重复。

### 3.2.1 实施结果（2026-11-20）

- `Product.attributes` JSONField（迁移 0037，`default=dict`；空 = 未维护 ≠ 0）。
- 模板 `mdm/material_attributes.py`：胶粘剂 17 个字段分 6 组（合规/物理/使用/安全/性能/适用基材），
  每字段带 `standard` 注明国标出处；`CATEGORY_TEMPLATES` 按 `category` 取，未知分类返回 None。
- 校验 `validate_attributes()`：未知字段拒绝、number 非数字拒绝、空放行（不强必填）。
- 序列化器下发 `attributes` + `attribute_template`（前端按模板渲染，不硬编码）；
  产品详情页新增属性区，随基本信息一起保存。
- 后台 `ProductAdmin` 增"物料属性"折叠块。
- 测试 `mdm/tests_material_attributes.py` 6 条。
- **未做**：MaterialClass 独立表（§5 触发门槛）；多选控件（multi 暂用逗号分隔文本）。

### 3.3 P1-2 多工厂与生命周期

**用户问："同一产品多工厂是否通过版本区分？"**

**2026-11-24 已确认**：**11 个工厂，各自独立核算**。并要求统一用**行业标准术语「工厂（Plant）」**，
不再叫"基地/厂区"。

**实测答复**：系统**已有工厂实体**（组织树 `OrgUnit(kind='site')`），只是原先没把物料/BOM/工艺绑上去。
- `OrgUnit` 有 `kind` 四级：`group`(集团) → `site`(工厂) → `dept`(部门) → `team`(车间)，
  现有 1 个工厂 `S-HZW 杭州湾新工厂`，11 个部门挂在它下面。
- `ProductRevision` 是**产品工程版本**（规格哪版），不表示工厂。
- `ProductionPlan` 组合"产品版本 + BOM + 路线"，原先没有工厂字段。

**已实施**（见 §3.3.1）。四条边界：

- **不要**用产品版本冒充工厂——那会把"规格变更"和"哪个厂做的"混成一个维度，按工厂统计会算错。
- **不新建 Plant 表**：`OrgUnit(kind='site')` 已是工厂，再建一张就是"同一概念两个身份"。
- 工厂挂在**生产方案**上（`ProductionPlan.plant`），不挂 BOM/路线：BOM 与路线是定义层、可跨工厂共用，
  "这套组合在哪个厂投产"才是方案要回答的（SAP 的 production version 也按 plant 限定）。
- 生命周期（`Product.lifecycle_status`）**未做**：要业务先确认停产物料范围。

**术语裁定（2026-11-24）**：
- 中文 **工厂**，英文 **Plant**。判据是 SAP 定义——"MRP、库存、成本核算相互独立"，与用户说的"独立核算"完全对上。
- **不叫"基地"**（口语，无标准对应）、**不叫"厂区"**（那是地理范围）。
- ⚠ 两个 site 不能混：组织树 `OrgUnit(kind='site')` = 工厂（核算单位）；
  孪生场地树 `site` = 物理厂区范围（`Building` 的上级）。枚举值仍是 `site`，只改显示名，不迁移数据。

#### 3.3.1 工厂实施结果（2026-11-20 实施，2026-11-24 统一术语）

- `ProductionPlan.plant` FK → `OrgUnit`，`limit_choices_to={"kind": "site"}`，可空（空=不限工厂）。
- `clean()`：所选节点必须是工厂层级；已确认方案不能换工厂（与换 BOM/路线同级，`save()` 拦截清单加 `plant_id`）。
- 序列化器下发 `plant` + `plant_name`；`choices` 补 `sites`；生产方案表单加"工厂（可选）"下拉。
- 选版上下文加 `plant` 维度（工单→生产方案→工厂编码），规则可写 `{"plant": "S-HZW"}` 按厂选 BOM。
- 契约同步：`docs/manufacturing_terminology.md` 生产方案字段补 `plant`/`plant_name`（守卫测试要求）。
- 测试 3 条：工厂可作 plant、部门/车间被拒、已确认方案不能换工厂。
- 2026-11-24 改名：`OrgKind.SITE` 显示名「厂区」→「工厂」；字段 `verbose_name`「生产基地」→「工厂」；
  模型注释、`_PARENT_KIND_LABEL`、前端下拉、术语表、契约全部同步。**枚举值不变，无数据迁移**。

### 3.4 P2-1 选版抽象：特性 + 规则（不写死客户/克重）

**用户要求**：客户提过"按客户/克重自动选版"，但要**提炼、抽象产品能力**来满足。

**行业参照**：SAP 变体配置（variant configuration）用"特性（characteristics）+ 对象依赖（object dependencies）+ 配置档案（configuration profile）"，一个可配置物料 + Super BOM，按订单选项生成专属 BOM——解决"配置爆炸"（20 个选项 × 5 取值 = 百万 SKU）问题。

**抽象设计（复用现有，不建第二套选版入口）**：

| 抽象层 | 定义 | 为什么抽象 |
|---|---|---|
| **选版维度**（characteristic） | 编码 + 名称 + 取值来源（订单属性 / 产品属性 / 物料属性）。如 `customer`、`grammage`、`effective_date` 都只是**维度的实例** | 客户明天提"按厚度""按订单量"，不用改代码 |
| **选版规则**（selection rule） | 条件（维度 = 值）+ 目标 BOM 单 + 优先级 + 生效期 | 写死"客户=吉鸿→BOM-A"会 늘 一堆 if；抽象成规则表可维护 |
| **选版上下文**（context） | 订单/工单携带的维度值集合 | 与具体业务解耦 |
| **选版引擎** | 给定上下文 → 匹配规则 → 输出 BOM header；无匹配走默认，多匹配按优先级，**冲突/无匹配不猜测、显式报错** | 复用 `bom_lifecycle.production_header()` 的唯一入口 |

**关键边界**：

- 不实现 SAP 式"生成订单专属 BOM"（会复制 BOM 行，破坏"同一信息一个地方能改"）；只做**从已有多版本里选一张**。
- 维度值来自已有数据（订单/产品/物料属性），不新建"客户档案"等主数据。
- 规则命中结果仍需走 `ProductionPlan` 确认与指纹校验，不绕过冻结。
- 判据：新增一个维度（如"厚度"）不写任何 Python 代码即可配置并命中；`bom_lifecycle.production_header()` 仍是唯一被投料/倒扣调用的选版函数。

### 3.4.1 实施结果（2026-11-20）

- 模型 `mdm.BomSelectionRule`：`conditions` JSON `{维度: 值}` + 优先级 + 生效期 + 启用开关；
  `clean()` 校验"条件非空 / 目标 BOM 属本产品 / 必须已审核 / 生效期不颠倒"。
- 引擎 `mdm/bom_selection.py`：`build_context()`（从工单→订单→客户编码、
  `Product.attributes["grammage"]` 派生维度）、`resolve_bom_header()`。
  **缺维度不算通配、同优先级冲突报错不猜、无命中返回 None**。
- 接入 `mdm/bom_lifecycle.py::production_header()`：优先级 **冻结 > 规则 > 默认 > 唯一已审核**。
- 后台 `BomSelectionRuleAdmin` 维护。
- 测试 `mdm/tests_bom_selection.py` 8 条：命中、回落、冲突、优先级、缺维度、生效期、
  停用、**冻结优先**。
- 维度当前支持 `customer` / `grammage` / `order_date`；新增维度改 `build_context()` 一行，规则表不动。

---

## 4 P1-4 工作中心主数据（立即实施）

### 4.1 概念边界（必须先钉死）

| 概念 | 粒度 | 例子 | 当前载体 |
|---|---|---|---|
| 工序类型（operation） | 做什么工艺 | 制布 / 凹印 / 淋膜 | `mdm.Operation`（已建） |
| **工作中心（work center）** | 用哪组机器做 | 吹膜机组 / 印刷机组 / 淋膜机组 / 复合机组 / 包装台 | `ProcessStep.work_center` 字符串 → **本次改 FK** |
| 机台（machine） | 具体哪台 | 1# 凹印机 | `mdm.Machine`（已建） |

**三者不可互替**：一道工序可以换工作中心，工序还是那道工序；一个工作中心有多台机台。

### 4.2 实施清单（改哪些文件，先列后动）

按项目"派并行任务前先列文件，有交集就串行"——本项串行执行，不派并行。

| # | 文件 | 改动 |
|---|---|---|
| 1 | `mdm/models.py` | 新增 `WorkCenter` 模型（code/name/workshop/sort/remark）；`ProcessStep.work_center` 字符串改 FK |
| 2 | `mdm/migrations/00NN_workcenter.py` | 建表 + 数据迁移（字符串→FK）+ 字段改型 |
| 3 | `mdm/serializers.py` | `WRITABLE_FIELDS` / `fields` / 默认值适配 FK |
| 4 | `mes/route_signature.py` | 快照 `work_center` 保持**字符串 name**（兼容旧工单快照，不存 pk） |
| 5 | `dashboard/trace.py` | 读 FK 的 name（`s.work_center.name`） |
| 6 | `dashboard/admin.py` | fields 适配 |
| 7 | `dashboard/management/commands/seed_demo.py` | 种子改为创建/引用 WorkCenter |
| 8 | `static/js/app.js` | 工序表单 `work_center` 改下拉（从主数据取） |
| 9 | `common/tests.py` / `dashboard/tests.py` | 白名单与快照桩适配 |
| 10 | `docs/glossary.md` / `docs/bom_erp_a_gap.md` | 术语与状态更新 |

### 4.3 迁移策略（不静默失效）

- **55 条有值**：按字符串名创建 WorkCenter 并回填；同名归一（"制布机组"与"制布机"须人工确认是否同一中心）。
- **9 条空值**：留空（NULL），不猜；`check_bom_tree` / 路线检查报"工作中心未指定"告警。
- **改名**：改 WorkCenter.name 一处，所有引用同步；不再按字符串匹配（消除静默失效）。
- **PROTECT**：WorkCenter 被路线引用时禁止删除（沿用机台改 FK 的先例 `mdm/migrations/0028`）。
- 判据：`grep -n 'work_center = models.CharField' mdm/models.py` 命中数为 0；空值有告警；改名后所有引用显示新名。

### 4.4 实施结果（2026-11-20）

- 迁移：`mdm/migrations/0036_workcenter_master.py` 已应用；迁移前备份 `db.sqlite3.bak_workcenter_*`（本地保留，遵循 .gitignore，不入库）。
- 实测存量：**86 道工序 / 7 种非空 / 30 条空**（旧文档 64/55/9 已作废）。
  7 个中心：包装台39、吹膜机组7、柔印机组3、淋膜机组3、印刷机组2、卷筒包装台1、复合机组1。
- 回填：56 条非空全部指向主数据，30 条空保持 NULL，零丢失。
- 「卷筒包装台」与「包装台」**未合并**（名字不同，留人工判断）。
- 快照兼容：`mes/route_signature.py::_snapshot_value` 仍存名字字符串；
  `execution_step` 跳过 work_center（FK 不接收字符串）；守卫测试
  `mes/tests_frozen_terminal.py::test_snapshot_keeps_work_center_name_not_fk_pk`。
- 验证：`manage.py check` 0 error；mdm 590 测试、dashboard+冻结 121 测试全绿；
  静态门禁 4731/4731；node smoke 4731/4731。
- 维护入口：`WorkCenterAdmin`（后台注册）；工序表单仍按名字填（SlugRelatedField），
  placeholder 提示"填已建主数据的名字"。

---

## 5 分档规划（更新）

| 档 | 项 | 状态 |
|---|---|---|
| **P0** | P0-1 文档债务 | ✅ **已完成**（isa95 评估升 v1.1） |
| | P0-2 工序产出四列入 UI | ✅ **已完成**（序列化器+choices+表单+smoke） |
| | P0-3 成本口径 | ✅ **已拍板：不做精算**（§3.1） |
| | P0-4 命名统一 | ✅ **已完成**（产品档案→物料信息） |
| **P1** | P1-4 工作中心主数据 | ✅ **已完成**（迁移 0036；0039 合并卷筒包装台） |
| | P1-1 胶水属性 | ✅ **已完成**（attributes 字段 + 国标模板 + 迁移 0037，§3.2） |
| | P1-2 生命周期 | 工厂维度已做（§3.3.1）；生命周期状态**待业务确认** |
| | P1-3 工艺工时成本 | **取消**（并入 P0-3） |
| **P2** | P2-1 选版抽象 | ✅ **已完成**（规则表 + 引擎 + 迁移 0038，§3.4） |
| | P2-2 通用路线共享 | 有真需求才做 |
| | P2-3 检验项绑工序 | 待业务确认 |

### 5.1 本轮交付汇总（2026-11-20）

| 项 | 迁移 | 新文件 | 测试 |
|---|---|---|---|
| P1-4 工作中心 | 0036 | `mdm/models.WorkCenter` + 守卫测试 | mdm 590 / 冻结 121 全绿 |
| P1-1 胶水属性 | 0037 | `mdm/material_attributes.py` + `tests_material_attributes.py` | 6 条 |
| P2-1 选版规则 | 0038 | `mdm/bom_selection.py` + `tests_bom_selection.py` | 8 条 |
| P0-2 产出四列 | 无 | 序列化器四列 + choices 三下拉 + 表单四字段 | smoke 4731 |

---

## 6 三项确认结果（2026-11-20 用户答复）

1. **单位存量清洗范围 —— 不需要做。** 实测 68 个物料的 `unit` 只有 5 种值
  （`kg` 24 / `wan_piece` 24 / `piece` 14 / `meter` 3 / `roll` 3），全部在 `uom` 字典内，
  **没有 `KG`/`公斤` 这类脏值**。字典校验（`mdm/serializers.py:187-197`）已能挡住新增脏值，
   存量无需清洗。此项关闭。
2. **多工厂是真需求 —— 已实施。** 2026-11-24 已确认 **11 个工厂各自独立核算**，
   统一用行业标准术语**工厂（Plant）**（不叫"基地/厂区"）。`ProductionPlan.plant`
   指向 `OrgUnit(kind='site')`；同一产品多工厂各建一个方案组合不同 BOM/路线；
   选版规则可加 `plant` 维度。见 §3.3.1。
3. **「卷筒包装台」并入「包装台」—— 已执行。** 迁移 `0039` 把唯一引用它的 1 道工序
   改挂到「包装台」后删除该中心；工作中心从 7 个降为 6 个，包装台引用 39→40 道。

---

## 7 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0 | 2026-11-20 | 首次规划：三段式现状 + ISA-95 Part 1/2/3 对照 + ERP-A/SAP 取舍 + P0/P1/P2 分档 + 4 项待拍板 |
| v1.1 | 2026-11-20 | 写入 4 项拍板：成本只留扩展点（§3.1）、胶水属性按国标定义（§3.2）、多基地不混入产品版本（§3.3）、选版抽象为特性+规则（§3.4）；P1-4 工作中心主数据进入实施（§4） |
| v1.2 | 2026-11-20 | P0-1/P0-2/P0-4/P1-1/P2-1 全部落地（迁移 0036~0038）；补 §3.2.1 胶水属性实施、§3.4.1 选版实施、§5.1 交付汇总 |
| v1.3 | 2026-11-20 | 三项确认落地：单位无需清洗（实测无脏值）、基地实施（`ProductionPlan.plant`→`OrgUnit(site)`，§3.3.1）、卷筒包装台并入包装台（迁移 0039） |
| v1.4 | 2026-11-24 | 术语统一：**基地/厂区 → 工厂（Plant）**（已确认 11 个工厂独立核算）。`OrgKind.SITE` 显示名改「工厂」，字段 `verbose_name`「生产基地」→「工厂」，模型/前端/术语表/契约同步；枚举值不变、无数据迁移。§3.3 重写并写入两个 site 的区分 |
