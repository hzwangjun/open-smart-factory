# ADR-0003：MCP 只读工具在 tools/list 层就过滤，而不是调用时拒绝

- **状态**：已接受
- **日期**：2026-11-11
- **决策者**：项目负责人
- **影响范围**：`openplatform/mcp_server.py`（对外 MCP 服务端 `McpExposure`）· 所有接入本系统的 AI 客户端

## 1. 背景（Context）

本系统把自身能力通过 MCP（Model Context Protocol）暴露给外部 AI 客户端，让 AI 能查 MES/WMS 的真实数据。

- **协议实现范围**：Streamable HTTP，四个方法 —— `initialize` / `tools/list` / `tools/call` / `ping`
  （刻意不实现 SSE、sampling、roots、prompts、resources）
- **工具清单**：5 个

| 工具 | 读写 |
|---|---|
| `work_order_list` | 只读 |
| `dispatch_list` | 只读 |
| `inventory_query` | 只读 |
| `machine_status` | 只读 |
| `work_order_append_note` | **写** |

- **使用场景**：工厂现场。AI 可能被接进聊天客户端、被做成语音助手，**使用者不一定看得懂它在调什么**

## 2. 问题（Problem）

AI 客户端与传统 API 使用者有一个关键差异：**它会自己决定调什么，而且失败后会重试。**

如果按常规做法"全部列出来，调用时再按权限拒绝"，会出现一个链式后果：

```
AI 在 tools/list 里看到 work_order_append_note（写工具）
  → 尝试调用 → 403 / 拒绝
  → AI 判断"调用失败"，换参数重试
  → 再失败 → 继续重试（最多 3-5 次）
  → 最后向用户报告"系统不稳定，操作失败"
```

后果有三层，一层比一层糟：

1. 浪费 token 与时间（每次重试都是完整往返）
2. **污染日志**：真实的权限拒绝被记成错误
3. **归因错误**：用户被告知"系统不稳定" —— 而系统完全正常，只是设计上不允许

## 3. 备选方案（Alternatives）

| 方案 | 优点 | 缺点 | 为什么不用 |
|---|---|---|---|
| A. 全部列出，调用时拒绝 | 实现简单，一层判断 | AI 反复重试、日志污染、归因错误 | 见上 |
| B. 全部不列出 | 绝对安全 | 只读查询也没有了，AI 完全无用 | 过度保守 |
| **C. 列表层按权限过滤（选中）** | AI 看不见就不会调 | 需要在 `tools/list` 里做一次筛选 | — |

## 4. 决定（Decision）

**写工具与未授权工具在 `tools/list` 阶段就不出现，调用阶段再做一次校验作为纵深防御。**

配套三条硬约束（改 `mcp_server.py` 前必须读）：

1. **默认关闭**：`McpExposure.enabled = False` 时一律返回 **403**。要开必须有人去页面手动点开 —— 不允许"默认开着忘了关"。
2. **只读过滤在列表层，不是调用层**。代码位置：`visible_tools(cfg)` —— 先按 `readonly` 收一遍，再按 `allowed_tools` 白名单收一遍。
   > 原始注释："因为'看得见但调不动'会让 AI 反复重试，并把失败归因成'系统不稳定'。"
3. **令牌比较用 `secrets.compare_digest`，不用 `==`**。
   普通的 `==` 会在第一个不同字节就返回，**时间差足以逐字节猜出令牌**。这不是理论风险，是教科书攻击（timing attack，时序攻击）。

## 5. 代价与已知限制（Consequences）

- ✅ **得到**：AI 侧不会触发无效重试；日志里只有真实错误；使用者看到的失败就是真失败
- ✅ **得到**：`visible_tools()` 一处收口，加新工具时天然受管控
- ⚠️ **付出**：AI 无法"发现"自己有写权限（必须先被人配进白名单）。这是有意的 —— 工业系统不允许 AI 自我提权
- ❌ **做不到**：没有实现 SSE 长连接、`resources`、`prompts`。需要推送能力时要补一个 GET 分支
- ❌ **做不到**：目前的写工具（追加备注）**没有人工审批环节**。AI 确认即写库 —— 这是已知缺口，见 Revisit
- ⚠️ **限制**：工具返回体没有做分页硬化，`inventory_query` 在超大结果集下的表现未压测

## 6. 翻案条件（Revisit）

| 触发条件 | 门槛 | 届时怎么办 |
|---|---|---|
| 需要 AI 主动发起写操作 | 出现"AI 建议 → 人工确认 → 执行"的诉求 | **加审批表 + 确认页**，不要直接放开写工具 |
| 客户端要求推送 | 有客户端只支持 SSE 传输 | 补 `GET /mcp` 分支，其余方法不变 |
| 工具数超过可读范围 | **> 15 个** | 引入工具分组 + 按场景下发子集 |
| 出现鉴权绕过 | 任何一次未授权调用成功 | 立即关闭 `enabled`，审计 `visible_tools` 与 `_rate_ok` |

## 7. 证据（Evidence）

- 实现：`openplatform/mcp_server.py`（14,370 B），`visible_tools()` L217-234
- 三条安全约束写在文件头 docstring（L1-30），防止后来者改错
- 协议方法：`initialize` / `tools/list` / `tools/call` / `ping`
- 相关测试：`openplatform/tests_runtime.py::test_mcp_env_never_read_back`（环境变量不可回读）
- 令牌比较：`import secrets` + `secrets.compare_digest`
