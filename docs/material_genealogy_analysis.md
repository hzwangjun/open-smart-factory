# 物料谱系（Genealogy）业务链分析 —— 从成品批次反查原料批次

> 2026-11-18。用户要求："加「按成品反查用了哪些批次」，做详细分析，把整个业务链做完整"。
> 结论：**数据链是通的，不需要新建表**；断点只有一处（领料流水批次为空），属数据质量。

---

## 0. 一句话结论

成品 → 原料的追溯链**已经存在**，由四张既有表串起来，缺的只是**一个查询端点**：

```
成品批次 ← 入库流水(ref_type=work_order) ← 工单 ← 投料单(work_order_no) ← 领料流水(material_issue) ← 物料批次
```

**不需要新建表、不需要改模型**。要补的是：① 一个谱系查询 API；② 领料填批次的约束（否则链上有空节点）。

---

## 1. 现状三段（C-205）

### 1.1 已有什么（附命中数）

| 环节 | 载体 | 关键字段 | 证据 |
|---|---|---|---|
| 成品入库 | `wms.StockMovement` | `ref_type='work_order'`、`ref_no=工单号`、`batch_no=成品批次` | 实测 11 条 |
| 工单 | `mes.WorkOrder` | `wo_no`、`product`、`bom_header` | 表存在 |
| **投料单** | `mds.MaterialIssue` | `issue_no`、**`work_order_no`**（有 db_index）、`dispatch_no` | `mds/models.py:221-240` |
| 投料单行 | `mds.MaterialIssueLine` | `material_code`、`need_qty`、`issued_qty`、`operation` | `mds/models.py:262+` |
| 实际领料 | `wms.StockMovement` | `ref_type='material_issue'`、`ref_no=投料单号`、`material_code`、**`batch_no`** | 实测 7 条 |
| 批次主数据 | `mdm.MaterialLot` | `lot_no`、`supplier_name`、`coa_no`、`expiry_at` | 8 条 |

**关键**：`MaterialIssue.work_order_no` 是**字符串引用**，注释写明"不建外键，因为 mes 已依赖 mds，反向会成环"。这不影响追溯——按单号 join 即可，且有 `db_index`。

### 1.2 缺什么

| 缺口 | 影响 | 严重度 |
|---|---|---|
| **无谱系查询端点** | 链在数据库里，但界面上查不到 | P0（本轮补） |
| **领料流水 `batch_no` 可为空** | 7 条领料流水里 3 条无批次 → 链上出现空节点 | P0（要加约束） |
| `MaterialIssueLine` 无批次 | 批次只在实际流水上，计划层看不到 | P1（可不改） |
| 半成品跨工序谱系 | 半成品入库再领用会形成多级链，目前只做一级 | P1（按需扩展） |

### 1.3 不重复什么

- **不新建"谱系表"**：谱系是查询结果，不是存储实体。落表就要同步维护，一漏就错。
- **不新建"批次关联表"**：`StockMovement(batch_no, ref_no)` 已经承载了这层关系。
- **不改 `MaterialIssue.work_order_no` 为外键**：会造成 `mes ↔ mds` 循环依赖（模块注释已论证）。

---

## 2. 完整业务链（含断点标注）

```mermaid
flowchart LR
  A["销售订单<br/>sales_order"] --> B["生产工单<br/>WorkOrder.wo_no"]
  B --> C["投料单<br/>MaterialIssue<br/>work_order_no"]
  C --> D["投料单行<br/>material_code<br/>need/issued_qty"]
  D -.->|"应投量（计划）"| E["实际领料流水<br/>StockMovement<br/>ref_type=material_issue"]
  E -->|"material_code + batch_no"| F["物料批次<br/>MaterialLot<br/>供应商/COA/有效期"]
  B --> G["成品入库流水<br/>StockMovement<br/>ref_type=work_order<br/>batch_no=成品批次"]
  G -->|"反查起点"| H["成品批次"]

  style E fill:#FAEEDA,stroke:#BA7517
  style F fill:#E1F5EE,stroke:#1D9E75
```

**读法**：从 `H 成品批次` 出发，按 `ref_no = 工单号` 找到 `B 工单`，
按 `work_order_no` 找到 `C 投料单`，按 `issue_no` 找到 `E 领料流水`，
按 `material_code + batch_no` 找到 `F 批次主数据`。

**⚠ 断点**：`E` 的 `batch_no` 有 3/7 为空 —— 到 F 的边会断。

---

## 3. 两个追溯方向（术语要说准）

| 方向 | ISA-95 叫法 | 回答什么 | 触发场景 | 本轮 |
|---|---|---|---|---|
| 成品 → 原料 | **Backward genealogy（反向谱系）** | 这批成品用了哪些批次 | 客诉、召回、质量问题定位 | ✅ 做这个 |
| 原料 → 成品 | **Forward genealogy（正向谱系）** | 这个批次流向了哪些成品 | 供应商来料异常、批次隔离 | 下一轮（同一套链，换个起点） |

用户说的"按成品反查用了哪些批次"，标准术语是 **backward genealogy**。名字不影响实现——只是文档里要写准，避免以后两个人对同一个词理解相反。

---

## 4. 实现方案（不新增表）

### 4.1 后端：一个只读端点

```
GET /api/v1/mdm/material-lots/trace/?product_code=<成品编码>&lot_no=<成品批次，可选>&wo_no=<工单号，可选>
```

返回结构（三层，前端直接画）：

```json
{
  "product": {"code": "...", "name": "..."},
  "orders": [
    {
      "wo_no": "WO-20261109-0001",
      "finished_lots": [{"lot_no": "...", "qty": 10, "at": "..."}],
      "issues": [
        {"issue_no": "TL-...", "dispatch_no": "DP-...", "status": "..."}
      ],
      "materials": [
        {"material_code": "GLUE-WB-01", "material_name": "水性胶（食品级）",
         "qty": 1800, "unit": "kg", "batch_no": "L-GLUE-WB-2601",
         "lot": {"supplier": "演示化工", "coa_no": "COA-WB-2601",
                 "coa_ok": true, "expiry_at": "2027-04-01"}}
      ],
      "gaps": ["2 条领料未记批次（TL-...）"]
    }
  ],
  "summary": {"orders": 1, "materials": 5, "lots": 4, "gaps": 2}
}
```

**为什么带 `gaps`**：链上有空节点时，界面要**明说"这里缺数据"**，不能静默少一行——少一行会让人以为"这批没用这个料"。

### 4.2 前端：入口放在批次追溯页

- 页顶加「按成品反查」按钮 → 弹窗选成品（复用系统 `.modal`）
- 结果用 `.tbl` 三层展开：工单 → 投料单 → 物料批次
- 缺口用 `.badge.warn` 标注

**为什么不新开菜单**：这是批次追溯的**同一个能力**（问"批次去向/来源"），
按 C-001「同一能力一个主入口」，放同页不同视图（`.seg` 切"批次台账 / 成品反查"）。

### 4.3 补一条约束（P0，防链断）

领料流水写批次：`StockMovement(ref_type='material_issue')` 时 `batch_no` 必填。
先在服务层校验 + 测试钉住，**不加数据库 NOT NULL**（历史数据有 3 条为空，加约束会炸迁移）。
历史脏数据用命令补：按同物料最近入库批次回填，**并打 `remark` 标明"回填推断"**——
推断值不能和实测值长得一样，否则以后没人分得清哪条是编的。

---

## 5. 验收判据

| # | 判据 | 验证 |
|---|---|---|
| A1 | 给定成品批次，返回该工单全部领料物料与批次 | API 测试 |
| A2 | 批次能带出供应商/COA/有效期 | API 测试 |
| A3 | 领料无批次时进 `gaps`，不静默省略 | API 测试 |
| A4 | 端点只读（POST 405） | API 测试 |
| A5 | 不新增表/迁移 | `git show --stat` 核对 |
| A6 | 前端入口在批次追溯页内（不新增菜单） | smoke 守卫 |
| A7 | 空结果给明确空态（"该成品没有入库记录"），不是空白 | 人工 + 守卫 |

---

## 6. 待确认

| # | 问题 | 影响 |
|---|---|---|
| 1 | 领料是否一律记批次？现场有没有"整卷领用不扫批次"的情况 | 决定 A3 的 gap 会不会长期存在 |
| 2 | 半成品是否也需入库再领用（多级谱系） | 决定要不要做递归 |
| 3 | 成品批次号规则（是否与工单号一致） | 现在样例里两者相同，若实际不同要按批次查 |

---

## 7. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0 | 2026-11-18 | 首次分析。结论：链路已通、不新建表；断点在领料批次为空 |
