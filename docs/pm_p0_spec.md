# PM 模块 P0 协作闭环 —— 实现规格（v1.0）

> 版本 v1.0（2026-10-30） · 状态：**已定稿，可开工**
> 上游文档：`docs/pm_plane_gap.md`（能力面差距清单 + 范围判定）
>
> 本文件是 P0 四项的**契约**：表结构、接口路径、字段名、不变式、守卫。
> 前后端都按本文件写，谁都不许自己发挥 —— 契约分叉是本项目踩过的最贵的坑。

---

## 0. 本轮范围与不做什么

**做（4 项）**

| 项 | 内容 | 为什么必须做 |
|---|---|---|
| 评论 | 工作项下评论 + 编辑/删除自己的 | 从"指派"变"协作"的唯一开关 |
| RACI | R/A/C/I 四档，每条工作项恰好一个 A | Plane 的多负责人会导致责任稀释 |
| 依赖 | FS / SS / FF 三种 + 环检测 | 甘特自动推后续任务的前提 |
| 优先级 + 标签 | `priority` 字段 + 全局标签 M2M | 让"我的任务"变成按轻重排的队列 |

**不做（本轮明确排除，避免做到一半发散）**

- Cycle / Sprint / 燃尽图 —— 改判为「计划基线」，是另一张表的活，见 `docs/pm_plane_gap.md` §3 判断一
- 自定义状态 —— 是 P1，且必须先有 P0 的数据
- 看板 / 日历视图 —— P1
- Pages / 附件 —— P1
- SF（Start-to-Finish）依赖 —— 无真实用例，见 §3.3

---

## 1. 数据模型（4 张新表 + 1 个字段）

### 1.1 `PmComment` —— 评论

```python
class PmComment(TimestampMixin):
    item = FK(PmWorkItem, on_delete=CASCADE, related_name="comments")
    author = FK(AUTH_USER_MODEL, on_delete=PROTECT, related_name="pm_comments")
    body = TextField("正文")
```

约束：
- `body` 去空白后不能为空（模型层 `clean()`，与 `PmWorkItem` 同款做法：钉在 `save()` 上，任何入口都绕不过）
- `item` 与 `author` 都 **PROTECT/CASCADE 的理由分开写**：
  - `item` CASCADE —— 工作项删了，评论留着没有意义（它是这条工作的上下文）
  - `author` PROTECT —— 人员离职不等于评论作废，也不该让删人变成级联删数据

⚠ **不建 `is_deleted` 软删**：Plane 的删除是真删。软删会让"评论数"和"实际可见评论数"
两个数不一致，而这种不一致在页面上看不出来。**改为：作者可删自己的，非作者不可删**，
删了就是没了，可接受（内容不是审计对象）。

### 1.2 `PmRaci` —— 工作项角色分工

```python
class RaciRole(TextChoices):
    R = "r", "执行人"
    A = "a", "责任人"
    C = "c", "咨询"
    I = "i", "知会"

class PmRaci(TimestampMixin):
    item = FK(PmWorkItem, on_delete=CASCADE, related_name="raci")
    user = FK(AUTH_USER_MODEL, on_delete=PROTECT, related_name="pm_raci")
    role = CharField(choices=RaciRole.choices)
```

约束：
- `unique(item, user, role)` —— 一个人在同一工作项同一角色只能一条
- **`unique(item)` 且 `condition=Q(role="a")`** —— 数据库层保证"**最多一个 A**"：
  ```python
  models.UniqueConstraint(fields=["item"], condition=models.Q(role="a"),
                            name="pm_raci_single_accountable")
  ```
  为什么放 DB 而不是只靠服务层：两个并发请求各插一个 A 时，服务层的"先查再插"会双双通过，
  出现两个 A。而"两个 A"= 没有责任人 —— 这正是我们要防的。
- 「**至少一个 A**」是跨行规则，DB 表达不了 → 放服务层（§2.3 规则 R2）

### 1.3 `PmDependency` —— 依赖关系

```python
class DependencyType(TextChoices):
    FS = "fs", "完成-开始"   # 前一项完成，后一项才能开始
    SS = "ss", "开始-开始"   # 前一项开始，后一项才能开始
    FF = "ff", "完成-完成"   # 前一项完成，后一项才能完成

class PmDependency(TimestampMixin):
    from_item = FK(PmWorkItem, on_delete=CASCADE, related_name="deps_out")
    to_item = FK(PmWorkItem, on_delete=CASCADE, related_name="deps_in")
    dep_type = CharField(choices=DependencyType.choices, default=FS)
```

约束：
- `unique(from_item, to_item, dep_type)` —— 同类型重复依赖没有意义
- 不得自依赖（`from_item != to_item`）
- 不得跨项目（`from_item.project == to_item.project`）
- **不得成环**（§2.4）

### 1.4 `PmLabel` —— 标签（**全局**，不按项目）

```python
class PmLabel(TimestampMixin):
    name = CharField("标签名", max_length=32, unique=True)
    color = CharField("颜色", max_length=16, default="blue")
```

**为什么全局而不是项目级**：用户会跨项目看"我的任务"（`/api/pm/my/` 已存在），
如果标签按项目隔离，同一个"外协"标签在 5 个项目里是 5 个不同的标签，
跨项目统计"哪些标签的任务积压最多"就做不了。全局标签 + 项目内使用，
既保证跨项目聚合，又不需要"全局标签管理员"这套额外权限。

- `color` 用**有限白名单**（`blue/green/yellow/orange/red/purple/gray`），
  不允许自由字符串 —— 前端要把它拼进 class 名和 style，自由字符串 = XSS 与样式注入。
  白名单在**模型层** `clean()` 校验。

### 1.5 `PmWorkItem` 新增两个字段

```python
priority = CharField("优先级", max_length=8,
                     choices=Priority.choices, default="none", db_index=True)
labels = M2M(PmLabel, blank=True, related_name="items", verbose_name="标签")
```

```python
class Priority(TextChoices):
    URGENT = "urgent", "紧急"
    HIGH = "high", "高"
    MEDIUM = "medium", "中"
    LOW = "low", "低"
    NONE = "none", "无"
```

`db_index=True` —— 「我的任务」按优先级排序是高频查询。

### 1.6 迁移

一个迁移文件 `pm/migrations/0002_pm_collab.py`，包含 4 张新表 + `priority` 字段 + `labels` M2M。
**不拆分** —— 这 4 项互相没有独立价值，拆开会产生"只有评论没有 RACI"的中间态。

---

## 2. 服务层规则（`pm/services.py` 新增）

规则全部放服务层，理由见该文件头部既有说明（前端可绕过，视图层会出现两套判断）。

### 2.1 通用

- `raci_rows(item)` → 该工作项的 RACI 记录（按角色顺序 R→A→C→I，同角色按人名）
- `comment_rows(item)` → 评论列表（按 `created_at` 升序；作者的在前？不 —— **严格按时间升序**，
  讨论是线性的，倒序会让"谁先说的"变成要靠猜的）
- `label_rows()` → 全部标签（按 name）
- `dependency_rows(item)` → 该工作项**作为 from_item** 的依赖 + **作为 to_item** 的被依赖，
  合并返回，每条带 `direction` 字段（`out` / `in`）

### 2.2 评论规则

| 规则 | 判据 |
|---|---|
| C1 空正文 | `body.strip()` 为空 → 400「评论内容不能为空」 |
| C2 编辑权限 | 只有 `author == request.user` 能改/删；否则 403 |
| C3 长度 | 正文 ≤ 5000 字（模型层 `MaxLengthValidator`），超了 400 |

### 2.3 RACI 规则

| 规则 | 判据 |
|---|---|
| R1 角色合法 | `role` 必须是 R/A/C/I 之一（choices 天然保证，但服务层再判一次给中文） |
| R2 **恰好一个 A** | 当一条工作项**存在任意 RACI 记录**时，必须恰好有一条 `role=a`。0 个 → 400「这条任务还没有指定责任人（只能有 1 个 A）」；≥2 个 → 400「一条工作项只能有 1 个责任人」 |
| R3 同一用户多角色 | 允许（比如同一个人既是 R 又是 I）？**不允许**：同一人同一条工作项只能一个角色。理由：同一人既是执行人又是咨询人，问责时说不清他在哪个身份上说话 |

> **R2 的关键取舍**：RACI 全空 = "这条任务还没分工"，**允许**（不强制每条任务都有 A）。
> 强制会让现有 46 条测试里的任务全部无法编辑，且真实场景里"先建后分工"是常态。
> 但**只要有人填了，就必须填全 A** —— 半套分工比没有分工更危险。

### 2.4 依赖规则

| 规则 | 判据 |
|---|---|
| D1 不自依赖 | `from_item == to_item` → 400「不能依赖自己」 |
| D2 不跨项目 | `from_item.project_id != to_item.project_id` → 400「依赖只能在同一个项目内」 |
| D3 **不成环** | 加边 `from → to` 后，图中 `to` 已能到达 `from` → 400「这条依赖会形成循环」 |
| D4 重复 | 同 `(from, to, type)` 已存在 → 400「这条依赖已经存在」 |

**D3 的检测算法**（DFS，带颜色标记）：

```
加边前：查 from → to 是否已存在可达路径
加边后：新图里 to 是否能走回 from
用 DFS + 三色标记（白/灰/黑），灰=在当前递归栈上
O(V + E)，10 条依赖的规模下成本可忽略
```

**为什么必须做**：环会让"甘特按依赖自动推日期"变成死循环，而且**不会报错** ——
表现为页面卡住或日期算出天文数字。这是最典型的"静默失败"。

### 2.5 依赖的日期约束（推演规则，本轮只读不写）

给定 `from` 与 `to` 的类型，`to` 的日期应满足：

| 类型 | 约束 |
|---|---|
| FS | `to.plan_start >= from.plan_finish` |
| SS | `to.plan_start >= from.plan_start` |
| FF | `to.plan_finish >= from.plan_finish` |

**本轮只做"校验提示"，不做自动改期**：
- `GET /api/pm/items/<id>/dependencies/` 每条依赖带 `violation` 字段：
  `null` = 满足约束，`"text"` = 当前日期不满足约束的具体说明。
- 前端在依赖行上显示红色提示。

**为什么不自动推**：自动推 = 服务层替用户改计划日期，而 PM 的日期是**意图**
（见 `pm/models.py` 模块头「与 MES 的关系：只读，绝不回写」）。
自动改期的后果是"我拖了一下甘特，另一条任务被系统偷偷挪了"——
这是本项目反复强调要避免的"静默改数据"。**要推就让人显式点"按依赖推演"**，那是 P1 的事。

---

## 3. 接口契约

**路径前缀** `/api/pm/`（同时挂 `/api/v1/pm/` 别名，见 `config/urls.py:73-74`）。
**响应包装** 用 `common.api::ok(data, count=...)`，与现有 PM 接口一致。

### 3.1 评论

| 方法 | 路径 | 请求体 | 响应 |
|---|---|---|---|
| GET | `/api/pm/items/<id>/comments/` | — | `{code, data: [{id, item, author, author_name, body, created_at, updated_at, can_edit}], count}` |
| POST | `/api/pm/items/<id>/comments/` | `{body}` | 201，同上单条结构 |
| PATCH | `/api/pm/comments/<id>/` | `{body}` | 单条结构 |
| DELETE | `/api/pm/comments/<id>/` | — | 204（`ok(None)`） |

`can_edit` = `comment.author_id == request.user.id`，**由后端算** ——
前端自己比对也行，但后端算一份权威的，省得两处判断漂移。

### 3.2 RACI

| 方法 | 路径 | 请求体 | 响应 |
|---|---|---|---|
| GET | `/api/pm/items/<id>/raci/` | — | `{code, data: {r: [...], a: [...], c: [...], i: [...]}, count}` |
| PUT | `/api/pm/items/<id>/raci/` | `{raci: [{user: <id>, role: "r"\|"a"\|"c"\|"i"}, ...]}` | 同 GET |

**PUT 是"整体覆盖"语义，不是增量**：
一次请求的 `raci` 数组就是这条工作项**最终的全部**分工。
理由：增量（POST 加一条、DELETE 删一条）需要前端维护中间态，
而"半套 RACI"（有 R 没 A）在中间态是非法的 → 每次操作都可能被规则 R2 拒绝 → 界面做不出来。
整体覆盖天然满足 R2。

响应里 `a` 恒为长度 0 或 1 的数组。

### 3.3 依赖

| 方法 | 路径 | 请求体 | 响应 |
|---|---|---|---|
| GET | `/api/pm/items/<id>/dependencies/` | — | `{code, data: [{id, direction, dep_type, dep_type_display, other_item: {id, title, kind, status}, other_plan_start, other_plan_finish, violation}], count}` |
| POST | `/api/pm/items/<id>/dependencies/` | `{to_item: <id>, dep_type: "fs"\|"ss"\|"ff"}` | 201，单条结构 |
| DELETE | `/api/pm/dependencies/<id>/` | — | 204 |

`other_item` 的方向语义：
- `direction="out"` → `other_item` 是**被依赖的**（我完成后它才能开始）
- `direction="in"` → `other_item` 是**依赖我的**（它完成后我才能开始）

`other_item` 只返回**同一项目内**的工作项（跨项目依赖被 D2 拒绝，所以不会有跨项目的）。

### 3.4 标签

| 方法 | 路径 | 请求体 | 响应 |
|---|---|---|---|
| GET | `/api/pm/labels/` | — | `{code, data: [{id, name, color, item_count}], count}` |
| POST | `/api/pm/labels/` | `{name, color}` | 201，单条结构 |
| DELETE | `/api/pm/labels/<id>/` | — | 204 |

`item_count` = 该标签下的工作项数（全局统计，用于避免建了一堆没人用的标签）。
删除标签会**连带清掉**工作项上的该标签（M2M 的默认行为）——
这是对的：标签是分类，不是业务数据。

### 3.5 工作项字段扩展

`PmWorkItemSerializer` 新增字段：`priority`、`priority_display`、`labels`（列表）、`label_ids`（写入口）。

`WRITABLE_FIELDS` 新增：`priority`、`label_ids`。
`label_ids` 是**写入口**（列表 of id），`labels` 是**读出口**（对象列表）——
两者名字不同是刻意的，避免前端误把读出口当写入口传回去。

### 3.6 筛选扩展

`GET /api/pm/projects/<id>/items/` 新增查询参数：

| 参数 | 含义 |
|---|---|
| `priority=urgent,high` | 优先级筛选（逗号分隔，OR 关系） |
| `labels=3,7` | 标签筛选（**AND**：必须同时含这些标签） |
| `assignee=5` | 负责人筛选（新增） |
| `status=todo,doing` | 状态筛选（新增） |

`GET /api/pm/my/` 新增：`priority`、`labels`、`overdue`（已有）。
**新增排序**：`?ordering=priority` —— 按优先级排（urgent→low），同优先级按 `plan_finish` 升序。

---

## 4. 前端契约

### 4.1 详情页新增「协作」区（`static/js/pm.js`）

在现有详情页（`renderDetail` / `renderDetailSide`）里新增：

```
┌─ 协作 ────────────────────────────────┐
│  评论 (3)                              │
│  ┌──────────────────────────────────┐  │
│  │ 张三 · 10-28 14:03              │  │
│  │ 堆垛机到货了吗？供应商说本周五到   │  │
│  │                          [编辑][删]│  │
│  └──────────────────────────────────┘  │
│  ┌──────────────────────────────────┐  │
│  │ 李四 · 10-29 09:11              │  │
│  │ 到了，铭牌照片我传附件            │  │
│  └──────────────────────────────────┘  │
│  [_______________________________]  │
│  [发送]                               │
└────────────────────────────────────────┘
```

- 评论按时间**升序**（讨论是线性的）
- 输入框为空时「发送」按钮 disabled（前端拦一道，后端再拦一道 —— 双保险不是冗余，
  因为前端这一道能省一次无谓的往返）
- 编辑：点「编辑」→ 正文变成 textarea + 「保存/取消」
- 删除：二次确认（`confirm()`），文案「删了就找不回来了，确定？」
- 非作者不渲染「编辑/删除」按钮（后端也会拦，但前端不该显示不能用的按钮）

### 4.2 详情页「分工」区

四个角色分组（可折叠），每组一行：

```
分工
  责任人 (A)  张三            [改]
  执行人 (R)  李四、王五      [改]
  咨询   (C)  —               [改]
  知会   (I)  赵六            [改]
```

「改」打开一个选择器：列出项目成员（复用现有成员数据），
按角色分四个 tab，可勾选。提交走 `PUT /raci/`（整体覆盖）。

**前端必须在 A 组为空时拦提交并提示**「责任人只能有 1 个，且必填」——
与后端 R2 同判据，但**两处的文案要一字不差**（与 `docs/report_contract.md` 里
"两处判据逐字一致"的守卫做法相同）。

### 4.3 详情页「依赖」区

```
依赖
  ← 被我依赖 (1)
    设备到货验收  [完成-开始]  ⚠ 开始日期早于前置完成日
  → 依赖我 (0)
  [+ 添加依赖]
```

添加依赖：选一个同项目的工作项 + 选类型。
删除：行尾 × 按钮，二次确认。

`violation` 非空时行内显示红色提示（用现有 `--danger` 变量，不硬编码颜色）。

### 4.4 工作项编辑表单新增

- 优先级：下拉（紧急/高/中/低/无）
- 标签：多选 chip（已有标签 + 「新建标签」入口）

### 4.5 我的任务页

- 新增按优先级排序（默认 `ordering=priority`）
- 优先级用**颜色点**表示（红/橙/黄/蓝/灰），并配 `title` 文本说明 ——
  **不能只用颜色区分**（色觉障碍用户看不出来）。CSS 类名 `pm-prio-urgent` 等。

### 4.6 列表页（项目列表）

- 新增「优先级」列（颜色点 + 文字）
- 筛选栏加优先级多选

> **勘误（2026-10-30，实现时发现）**：**项目列表不新增优先级列**。
> 原因是数据上不成立：`PmProject` 没有 `priority` 字段（`pm/models.py:198-278`
> 只有 code / name / customer / status / 计划日期 / owner / remark）。
> 硬加一列只能有两种做法，两种都不能接受：
> ① 显示固定值 —— 一列全是同一个颜色，比没有更误导；
> ② 聚合"该项目下最高优先级"—— 那是**另一个口径**（项目里有一条紧急任务
> 不等于项目紧急），会在早会上被当成"这个项目是紧急项目"来读。
>
> 改为：优先级在**工作项行**上体现（任务树 + 我的任务 + 详情）。
> 项目级别的紧急程度目前没有业务口径，等真有了需求再单独设计
> （届时要先回答"谁定项目优先级、依据是什么"，不是加个字段就行）。

---

## 5. 守卫（测试）

### 5.1 后端（`pm/tests.py`，从 46 条扩到 ≥ 95 条）

| 组 | 条数 | 覆盖 |
|---|---|---|
| 评论 | 12 | 空正文 400 / 编辑权限 403 / 删除权限 403 / 排序升序 / can_edit / 项目外 404 / viewer 只读 |
| RACI | 16 | 恰好一个 A（0 个 400 / 2 个 400）/ 同人同工作项只能一角色 / PUT 覆盖语义 / 全空允许 / 跨项目成员 / DB 层单 A 约束 |
| 依赖 | 18 | 不自依赖 / 不跨项目 / **成环 400（A→B→C→A）** / 重复 / 三种类型的 violation / 删除 / 方向语义 |
| 标签 | 10 | name 唯一 / 颜色白名单 / 删除连带清 M2M / item_count 统计 |
| 优先级 | 8 | 默认 none / 筛选 / ordering / 写入口 `label_ids` 与读出口 `labels` 分离 |
| 筛选扩展 | 8 | priority / labels(AND) / assignee / status / my 排序 |

**关键守卫（必须有，否则等于没做）**：

1. `test_raci_exactly_one_accountable` —— 0 个 A 与 2 个 A 都要 400
2. `test_dependency_cycle_rejected` —— A→B→C→A 必须 400，且**错误文案里含"循环"**
3. `test_dependency_self_rejected`
4. `test_comment_empty_body_rejected`
5. `test_raci_put_replaces_not_appends` —— 覆盖语义
6. `test_priority_and_labels_are_separate_write_read_channels`

> **实际落地（2026-10-30）**：`pm/tests.py` 46 → **127 条**（新增 81 条，
> 第 12–19 节），`manage.py test pm` 全绿、`skipped=0`。六条关键守卫全部存在。
> 另补了几条原表没列但缺了会漏事的：`test_raci_put_is_atomic`（整组校验不过时
> 一条都不写）、`test_dependency_never_reschedules`（加依赖不许改任何日期）、
> `test_label_item_count_not_writable`（派生值传了要报错，不许静默丢弃）、
> `test_viewer_can_read_comments`（只读 = 不能改，不是看不见）。

### 5.2 前端（`static/smoke.test.js`，从 3692 → ≥ 3760）

- 评论提交后列表立即出现（不需要刷新）
- 空评论时发送按钮 disabled
- 非作者看不到编辑/删除按钮
- RACI 的 A 组为空时提交被拦（前端这一道）
- 优先级颜色点同时有 `title` 文本（无障碍）
- 依赖行 violation 时有红色提示

### 5.3 迁移守卫

`pm/tests.py` 里加一条：**迁移后 `PmWorkItem.priority` 默认 `none`，
`labels` 为空**（老数据不被迁移脚本破坏）。

---

## 6. 完成判据（Definition of Done）

- [ ] `python manage.py test pm` 全绿，**skipped 必须为 0**
- [ ] `python manage.py test` 全量全绿（不低于当前的 1956 条）
- [ ] `node static/smoke.test.js` 全绿（不低于 3760 条）
- [ ] `bash tools/check.sh` 7 项全过
- [ ] 新表在 admin 里有 ModelAdmin（`pm/admin.py`）
- [ ] 菜单**不需要新增**（都在现有三个 PM 视图内）
- [ ] 本文件（规格）与实现一致；改了字段先改本文件再改代码
- [ ] 提交信息写明产出者；`git diff --cached --stat` 复核后再 commit
- [ ] 不 push（除非获得明确授权）

---

## 7. 给实现者的三个提醒

1. **不要在视图层写判断** —— 判断一律进 `pm/services.py`。理由见该文件头部。
2. **不要用 `git add -A` / `git add .`** —— 本仓库有并行会话，只 add 你自己动的文件。
3. **注释写"为什么"** —— 本项目代码即教材。参考 `pm/models.py` 与 `pm/services.py` 的现有注释风格。
