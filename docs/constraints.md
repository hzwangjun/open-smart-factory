# 项目约束总表（Constraints）

> **这是什么**：全项目约束的**唯一索引**。每条一行 —— 约束是什么、怎么算违反、谁在抓。
> **它不是第二份 AGENTS.md**：详细论证与事故背书在 `AGENTS.md` 对应章节，本表只登记
> "有这条约束、判据是什么、哪条守卫守着"。
>
> **为什么要有这份索引**：`AGENTS.md` 已 350+ 行，新增约束只能往后堆，久了没人读得完；
> 更麻烦的是**看不出哪些是硬的、哪些只是建议** —— 于是所有人按印象挑着遵守。
> 索引回答三个问题：有哪些约束、怎么算违反、违反后谁会红。

## 怎么加一条新约束

1. **先在本表占号**（按分组用 C-0xx / C-1xx / C-2xx / C-3xx / C-4xx），写清约束与判据；
2. **判据必须可验**：一条命令、一个断言、一次扫描。写不出判据，说明这条约束还没想清 ——
   先别加，加了也会变成"下一条被整节跳过的条款"；
3. **能做成守卫的，同一次提交加测试**。没有守卫的约束，会在第三次迭代后悄悄失效，
   而且失效时不报错；
4. 需要长论证的，正文写进 `AGENTS.md` 对应章节，本表「出处」列指向它；
5. **废弃不删行**：状态改「已废弃」并写原因 —— 删掉之后，下一个人会把同一条约束重新提一遍。

新增约束前先问一句：**它守的是哪次真实事故？** 没有事故背书也没有判据的条款，
是在稀释这份表的可信度。

---

## C-0xx 交互与 UI

| 编号 | 约束 | 违反判据 | 守卫 |
|---|---|---|---|
| C-001 | 同一能力只留一个主入口；先复用现有组件/接口/工作区 | 同一动作有两个按钮/两个表单/两个数据源 | 人工（评审） |
| C-002 | 数字孪生只走一条主流程：场景搭建 → 画布内配置 → 发布 → 现有大屏展示 | 新建了第二套大屏或第二套配置系统 | 人工 |
| C-003 | 非登录用途的 `input`/`textarea` 必须显式声明 `autocomplete` | 漏声明；登录框被写成 `off`；令牌框不是 `new-password` | `static/smoke.test.js` 第 66 节（CI 拦） |
| C-004 | 前端不许把后端算过的结论再算一遍（`*_applicable`、`can_retry` 等） | 前端出现 `value \|\| 0`、自己拼 `status in (...)` 决定按钮 | 人工 + 前端评审 |
| C-005 | 给人看的字符串（`label`/`null_reason`/`detail`）不许出现字段名或英文 key | 界面上逐字显示 `by_unit`、`pending`、`*_applicable` | `wms/tests_flow.py::test_null_reason_values_are_prose` |

## C-1xx 交付与提交

| 编号 | 约束 | 违反判据 | 守卫 |
|---|---|---|---|
| C-101 | `git add` 只用明确文件路径，禁 `-A` / `-u` / `.` | `git add` 参数里出现 `.`、`-A`、`-u`、`--all`、`--update` | 人工（`git show --stat HEAD` 核对） |
| C-102 | 提交前必须 `git diff --cached --stat`，提交后 `git show --stat HEAD` 文件数 == 指定路径数 | 两个数字对不上 | 人工 |
| C-103 | 新文件不走 pathspec：先 `git add` → 复核 → 再 `git commit -- <全部路径>` | 提交未跟踪文件报 `pathspec did not match` | 人工 |
| C-104 | 改动落盘就提交，不攒着 | 工作区有跨小时未提交的自有改动 | 人工 |
| C-105 | 中文提交消息：`Write` 落文件 → `grep -c $'\r'` 必须为 0 → `git commit -F` | 消息含 CR（`git log --format=%B \| grep -c $'\r'` 非 0） | 人工（三步顺序不能反） |
| C-106 | **每次任务完成必发交付汇总表**（ID / 类型 / 内容描述 / 提交情况） | 交付回复里没有这张表；提交情况写"已提交"而非哈希 | 人工（`AGENTS.md` §交付汇总表） |
| C-107 | 派并行任务前先列文件清单，有交集就串行 | 两个并行任务改同一文件 | 人工 |
| C-108 | 不替别人提交；发现别人的改动先告知 | 提交里出现非本人文件 | 人工（`git diff -- <路径>` 逐行看） |
| C-109 | 不许推红：`origin/master` 是所有人互引的基准 | 推送时测试未全绿 | 人工 + 门禁 |

## C-2xx 数据与契约

| 编号 | 约束 | 违反判据 | 守卫 |
|---|---|---|---|
| C-201 | 契约只有一份，在 `docs/` 下；`tmp/`、转发副本一律视为过期；草稿合并即删 | `docs/` 外出现同契约全文 | 人工（`grep -rln` 排查） |
| C-202 | 可机读的契约内容必须配机器守卫（字段/端点/格式双向都守） | 契约改错没有任何测试变红 | `dashboard/tests_reports.py::ReportContractSyncTests` |
| C-203 | 对账串（`basis`）必须保留模型名/字段名原名，不许"洗成文案" | `basis` 里出现"今日收到的单数"这类自然语言 | `wms/tests_flow.py::test_basis_stays_reconcilable` |
| C-204 | 引用任何读数必须带五件套：谁量的 / 有无池 / 首中末位 / 图内坐标还是 rect / 当时节距 | 只写"实测 74px"就下结论 | 人工（`AGENTS.md` §读数引用方式） |
| C-205 | **做方案/变更前先摸清现状**：全仓搜索 + 读 docs + 查外键 + 结论三段（已有/缺什么/不重复什么） | 只搜自己以为该在的目录就断言"系统没有 X"；结论缺第三段 | 人工（否定性结论须附命令与命中数） |
| C-206 | 演示数据必须自报虚构：客户/供应商/员工/设备品牌一律"演示""示例"开头 | 品牌或客户名是真实企业 | `dashboard/tests_open_source_data.py` |

## C-3xx 架构与分层

| 编号 | 约束 | 违反判据 | 守卫 |
|---|---|---|---|
| C-301 | IoT 平台负责"指令到达设备并被确认"，业务层负责"该不该发、失败怎么算" | IoT 平台调 `wms.services`/`mes.services` 写业务表 | `wcs/tests_dispatch.py::test_openplatform_never_calls_business_write_logic` |
| C-302 | 业务层不得直连设备协议（socket / pymodbus / paho） | `wcs` 下出现 `import socket` / `pymodbus` / `paho` | `wcs/tests_dispatch.py::test_wcs_never_talks_to_devices_directly` |
| C-303 | 命令必须幂等：`(namespace, request_id)` 唯一；系统下发必须带 `ref` | 唯一键依赖 `requested_by`（NULL 不参与比较，等于没约束） | `openplatform/tests_control.py`、`wcs/tests_dispatch.py` |
| C-304 | 设备口径三维：种类 × 环节 × 接入，三者不可互替 | 用类型字段去表达"入库/出库" | `wcs/tests_access_scope.py` |
| C-305 | 依赖方向：`wcs → wms` 单向，`wms` 不许反向 import `wcs` | `wms` 里出现 `import wcs` | `wcs/tests.py::test_wms_does_not_import_wcs` |

## C-4xx 环境与门禁

| 编号 | 约束 | 违反判据 | 守卫 |
|---|---|---|---|
| C-401 | 改布局常量/图层契约/机台渲染/拓扑/GIS 后必须跑 `tools/probes/`；**不许探 8000** | 改了几何常量却没跑探针；探针打到开发服务 | 人工（`tools/probes/README.md`） |
| C-402 | 门禁分批跑；「被掐」必须与「失败」可区分；取退出码不接管道 | `bash tools/test.sh \| tail; echo $?` 取到的是 `tail` 的码 | `tools/test.sh`（自身即为此存在） |
| C-403 | 守卫写完必须变异自证：把违规写回去，确认它会红 | 只做正向验证；或为了让探针绿而放宽断言 | 人工（每次新增守卫） |
| C-404 | `AGENTS.md` 与守卫脚本里的词表不许自指 | 静态扫描把写词表的测试文件自己扫红 | 需 `skip=("tests_dispatch.py",)` 这类排除 |
| C-405 | Windows PowerShell 5.1 的 `.ps1` 只写纯 ASCII | 脚本内含中文 → 无 BOM 时按 GBK 解释成乱码 | 人工 |
| C-406 | 交付前同步 8000 有边界：只合已验证改动、先备份代码与库、不整目录覆盖 | 把未验证功能或另一会话半成品一起发上去 | 人工（`AGENTS.md` §默认交付环境） |
| C-407 | 前端不引 UI 框架运行时、不建构建链、三方资源全部 vendor（离线可用） | 仓库根出现 `package.json`/`node_modules`；模板里出现 `https://` 的 `<script src>`/`<link href>` | `tools/check_ui_stack.py --check`（已挂 `tools/check.sh`） |

---

## 变更记录

| 日期 | 变更 |
|---|---|
| 2026-11-12 | 建立本表，收录 31 条（C-001~C-406）；新增 C-106 交付汇总表、C-301~C-305 设备分层与口径 |
| 2026-11-12 | 新增 C-407（前端不引 UI 框架运行时），配套 `ADR-0016` 与 `tools/check_ui_stack.py` |
