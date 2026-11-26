# ERP 同步契约示例（ERP-A / ERP-B / ERP-D）

> 状态：**示例契约 + 本系统 adapter 设计**。四家参数来自公开文档（2026-11-17 搜索），用来确定字段/鉴权/幂等的形状。
> **演示系统不实际连接任何 ERP**——与 `docs/crm.md` 里 PostgreSQL 那段同一口径：不推断、不冒充已联调。
> 权威业务契约始终是 `docs/crm.md`；本文件只管同步接口这一件事。

## 1. 四家接口速查（可查表）

| 厂商 | 鉴权（中文 retrieval） | 端点形状 | 幂等/去重键 | 分页与增量 |
|---|---|---|---|---|
| ERP-A | 第三方应用授权：`appkey` + `appsecret` → `access_token`；禁止明文用户名密码。会话需缓存+刷新，禁止每次调用都鉴权 | `REST /rest/v2/{org_id}/...`，多组织显式传组织编码 | 「候选键（唯一性字段）」唯一索引防重（强制）；发票按**发票代码+号码**去重 | 开放事件订阅 + 定时轮询兜底 |
| ERP-B | URL 参数：`from_account` / `to_account` / `app_key` / `token` / `ds_sequence` | `GET/POST https://api.erp-b.example.com/api/{object}/{action}`，JSON UTF-8；`errcode=0` 正常 | 收款单 `voucher_code`（单据编号）；审核 `accept/verify` 按单据编号 | `acceptlist/batch_get` 按制单日期区间 + 页号/每页行数 |
| ERP-C | `AppKey` + `AppSecret` + 企业账号 ID；测试租户开通后再联调 | 连接集成平台内「API 文档」（文档随自定义字段动态变化） | 客户/供应商按**编码**唯一键匹配 | 需先确认是「凭证对接」还是「业务单据对接」+ 科目对照模板 |
| ERP-D | OAuth：`/erp-d/api/oauth/token`，`app_id`+`app_secret` → token；`Authorization: Bearer {token}`；token 缓存刷新 | OAPI 命名如 `erp_d.oapi.accounts.payable.list.data.query.get`；授权四参数 `ip`/`ver`/`acct`/接口地址 | `key_condition`（前次最后一笔资料的 Key）+ `data_time`（`yyyyMMddHHmmss`）增量 | `use_has_next=true` 分页，`page_size` 默认 50、最大 500 |

**共同的三条硬规矩（本系统照抄）**
1. **应用授权，不是密码登录**：token 有时会效，必须缓存 + 刷新机制——ERP-A 开发规范明确「严禁每次调用接口均执行鉴权接口」。
2. **唯一键防重是强制项**：ERP-A 原话「重要 API 应设置候选键的唯一索引防重，以防并发导致数据重复」；ERP-B 按单据编号、ERP-D 按 `key_condition`。→ 本系统用 `reference`（凭证号/ERP 流水号）唯一。
3. **目标单据默认暂存、不直接过账**：财务凭证须复核后过账。→ 本系统只做「登记 + 状态可见」，不确认收入、不做金税对接。

## 2. 本系统 adapter 契约（vendor-neutral）

**分层**（对齐 C-301/C-302：业务层不直连设备/外部协议）：

```
业务层  om/crm_api.py      —— 只写登记、只改 sync_status，不碰 HTTP/协议
   ↓   调用（唯一入口）
开放平台 openplatform/erp_sync.py —— 唯一构造请求、鉴权、重试的地方
   ↓   按配置选 vendor
ERP-A / ERP-B / ERP-D adapter —— 字段映射，示例形状
```

**统一入参**（四家共同的最小集，字段名保持业务原名，不洗成文案 —— C-203）：

| 字段 | 含义 | 对应四家 |
|---|---|---|
| `kind` | `receipt` / `advance` / `refund` / `invoice` | ERP-B `vouchtype` 48/49；ERP-A对象类型；ERP-D OAPI 名 |
| `reference` | 凭证号 / ERP 流水号 / 发票代码+号码 | 四家的幂等键 |
| `amount` | 金额（CNY `Decimal`，分币舍入） | 各家金额字段 |
| `business_date` | 业务日期 | ERP-B `vouchdate`；ERP-D `data_time` |
| `customer_code` | 客户编码（`om.Customer.code`） | 四家均按编码匹配，非名称 |

**幂等**：`(vendor, reference)` 在同步流水里唯一。重复推送只落一条，返回首次结果——对应ERP-A「候选键唯一索引」、ERP-B `voucher_code`、ERP-D `key_condition`。

**重试**：失败 3 次，间隔 1 / 5 / 15 分钟；3 次后标 `failed` 并把 `reference` 显示给用户复制，不静默丢弃。每次重试带**同一幂等键**。

**依赖缺失**（约束 38）：vendor SDK/配置缺失时回 **503**，文案写明「缺什么 + 怎么配」，不回 500。这是可选依赖，不能连累收款登记本身。

**状态机**：`pending → synced | failed`；`failed → pending`（人工重试）。状态显示在业务记录旁，不在前端重算（C-004）。

## 3. 字段映射示例（本系统 → 四家）

| 本系统 | ERP-A | ERP-B / YonSuite | ERP-D |
|---|---|---|---|
| 登记收款 `CRMReceipt` | 应收单 `AR_RECEIVABLE` | 收款单 `acceptlist`（`vouchtype=48`），审核 `accept/verify` | 应收/收款 OAPI，按 `data_time`+`key_condition` 增量 |
| 开票 `CRMInvoice` | 销售增值税发票（代码+号码去重） | `saleinvoice/get` / 销售发票提交 | 发票接口按客户税号+商品税收分类编码 |
| 退款 `CRMRefund` | 红字应收/退款单 | 退款单保存 / 结算状态回调 | 对应红字单据 |
| 预收 `CRMReceipt(kind=advance)` | 预收单（ERP-A智能会计平台按凭证模板） | 对公预付单 / 预收 | 预收款单 |

**科目/模板**：四家都要求先做科目对照模板（ERP-C 尤其明确）。本系统**不配科目、不生成凭证**，只传业务字段——科目映射是实施期在 ERP 侧配的事。

## 4. 明确不做（防止加戏）

- 不实际连接ERP-A/ERP-B/ERP-D任何真实环境；本仓库无 vendor SDK、无真实 token。
- 不做金税对接、不算税额、不过账、不确认收入。
- 不同步「应收账」给 ERP——ERP 是账的源，不是接收方。
- 不为四家各写一套业务表——只有一套 `CRMReceipt/CRMInvoice/CRMRefund`，vendor 差异全在 adapter 层。

## 5. 验证方式

`python manage.py test om.tests_crm` 覆盖：幂等（同 `reference` 重复推送只落一条）、重试次数、失败状态可见、依赖缺失回 503。
真实接口**未联调**——本节只证明本地 adapter 契约自洽，不证明四家接口可用。
