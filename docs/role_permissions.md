# 角色与权限契约 v2.9

> 本文件是角色/权限域**唯一**的接口与语义来源（2026-11-12；v1.1 补「菜单 ↔ 权限」关联，v1.2 补「部门默认角色模板」，v1.3 收紧系统管理写口，v1.4 数据范围改由组织派生，v1.5 补充报工及设备告警写入约束，v1.6 补充工作台授权变更审计，v1.7 明确仓储任务空范围处理，v1.8 收紧账号资料读取，v1.9 收紧盘点仓库范围，v2.0 收紧质检记录操作权限，v2.1 明确库存盘点动作权限，v2.2 记录密码重置事实，v2.3 保护组织人员写操作，v2.4 展示用户车间范围及只读限制，v2.5 保护被引用角色，v2.6 修复单独更新工号，v2.8 收紧销售订单写入口及创建车间范围）。
> 实现：`common/models.py::RoleProfile`、`common/sysviews.py`、`dashboard/roles.py`、
> `static/js/role_perms.js`。改字段先改这里，再改两端。

## 盘点操作提示（v2.9）

盘点单列表、详情和状态动作响应增加 `actions`，包含 `start`、`finish`、`post`、`edit_lines` 四个布尔值。判据分别复用盘点状态机、至少一行实盘的完成条件、过账状态以及原有写权限和只读角色规则；实际请求仍由服务端重新校验，提示不构成并发承诺。缺少请求上下文时均返回 false。`wms.tests_count_action_permissions` 验证状态与权限变化。

## 销售订单写入口（v2.8）

`/api/v1/om/orders/` 的创建、更新、删除、转工单及发货，仅允许超级用户或具有销售订单菜单且非只读的已登录账号；拥有多个角色时，任一只读角色仍禁止写入。菜单权限在每次请求核对，撤销后不等待重新登录。订单读取保留现有权限与车间范围规则。

创建订单时，产品主产车间必须在操作者可见范围内；不限车间的账号可创建任意车间，空范围不可创建。空车间也必须符合当前范围，与订单列表过滤保持一致。范围外创建返回 403；已有范围外订单的详情及写入保持 404。无销售订单菜单但曾直接调用写接口的外部或服务账号需要先配置相应角色；此改动不会自动授予权限。

此约束由 `om.test_sales_order_access` 的无菜单、只读、实时撤权、范围和业务动作测试守护。

## 1. 一个角色由两半组成

| 一半 | 存哪 | 管什么 |
|---|---|---|
| `auth.Group` + `permissions`（多对多） | 数据库（Django 自带） | 名字、成员、**接口权限**（`view_product` 这类 codename） |
| `RoleProfile`（本项目） | 数据库 | **菜单可见性** `menus`、车间范围 `workshops`、只读 `readonly`、说明 `note` |

两半按**角色名**对齐（不建外键）。理由：名字是 `UserWorkshop` 授权、演示账号
`role` 参数、深链与断言的共同引用键，用外键就得先查一次 Group，还要处理"组被删、
配置行还在"的悬空态。

### 读取顺序（三档，永不删除回落）

```
RoleProfile 行存在  → 以行为准（source = "db"）
否则 ROLES 有声明   → 用代码声明（source = "code"）
两者都没有          → None（不返回任何默认权限）
```

`dashboard/roles.py::role_config(name)` 是这三次判定的**唯一实现**。
以下四处判据都必须经它，不得直接读 `ROLES`：

| 判据 | 文件 |
|---|---|
| 用户能看哪些菜单、是否只读 | `dashboard/roles.py::user_profile` |
| 用户可见车间 | `dashboard/roles.py::visible_workshops`、`common/middleware.py::resolve_workshops` |
| 运维页入口 | `common/opsviews.py::can_view_ops` |
| 只读角色不能写 | `common/api.py::DenyReadonlyRoleWrites` |

> 为什么必须统一：`ROLES` 里没有的角色，`ROLES.get(name)` 返回 `None`。
> 若各处直接读它，新建角色会得到"菜单空 → 回落 `["home"]`"和
> "车间范围 `None` → 不限车间"两种不同的静默结果，其中后者是**放权**。

## 2. 字段语义

### `menus`（JSON 数组，字符串）

菜单 id 列表，取自 `dashboard/roles.py::MENUS`（当前 54 项 / 8 组）。

- 空数组 = 什么都看不到。`user_profile()` 对"一个人一个菜单都没有"的账号
  回落 `["home"]` 作落地页 —— 空白侧边栏会被当成登录失败。
- 顺序不参与渲染（左侧栏按 `MENUS` 声明顺序排），但有去重保序。
- 未知 id 一律 400，不静默丢弃。

### `workshops`（JSON，三态）

| 值 | 含义 |
|---|---|
| `null` | **不限车间**（管理层，看全部） |
| `[]` | 不授权任何车间（看不到任何车间数据） |
| `["w1","w2"]` | 指定车间（code，见 `common/enums.py::Workshop`） |

⚠ `None` 与 `[]` **不等价**。改动其一必须显式传这个字段；只传 `menus` 时
服务端会先取回落值再覆盖（见 §4 的 `update` 规则），不会把 `[]` 变成 `null`。

### `readonly`（布尔）

只读角色。写操作由 `DenyReadonlyRoleWrites` 在**服务端**拦（前端藏按钮不算）。
与代码里的 `READONLY_ROLES` 的关系：`RoleProfile` 行存在时以行为准，
否则用 `READONLY_ROLES` 判定。

### `perms`（字符串数组，写时全量覆盖）

`Permission.codename` 列表。读：`to_representation` 补；写：`validate` 校验 +
`create/update` 落库。**不在 `Meta.fields` 里** —— 它不是 `Group` 的属性，
写进 fields 会让 DRF 去模型找 `Group.perms` 并 500。

未知 codename → 400，且**不写入任何权限**（不是部分成功）。

### `source`（只读出参）

`"db"` / `"code"` / `"none"`。排障用：回答"我改了菜单为什么不生效"。

## 2.5 菜单与权限的关联（v1.1）

两组勾选不是并列的两张清单，是**同一个意图的两面**：

| 组 | 回答的问题 | 存在形式 |
|---|---|---|
| 菜单可见性 | 这个人要进哪些**页面** | `RoleProfile.menus` |
| 操作权限 | 这个人能读写哪些**数据** | `Group.permissions` |

两者原先互不相干，于是有两种都不报错的不一致：

- 勾了「生产工单」菜单但没给 `view_workorder` → 页面能开，**里面保存/审核会被拒**
- 给了 `view_workorder` 但没勾菜单 → 有数据能力，**看不到入口**

### 连接点：`dashboard/roles.py::MENU_MODELS`

```python
MENU_MODELS = {"workorders": ["mes.workorder"], "roles": ["auth.group", "common.roleprofile"], ...}
MENUS_WITHOUT_MODEL = {"ops", "analytics"}   # 没有对应模型的页面，显式声明
```

`menu_requirements()` 把它展开成真实存在的 codename：

```json
{"workorders": {"view": ["view_workorder"],
                "write": ["add_workorder", "change_workorder", "delete_workorder"]}}
```

`role-options` 的每个菜单因此多三个字段：

| 字段 | 含义 |
|---|---|
| `requires` | 进这个页面**至少**要有的查看权限 |
| `writes` | 该页面里可能用到的写权限（**只作提示**，不自动勾） |
| `no_model` | 该页面没有对应模型（运维 / 数据分析），权限由专门判据管 |

### 界面行为

1. **勾菜单自动带上 `requires`**（只补 view）。勾「生产工单」顺手给出 `delete_workorder` 是最不该发生的授权 —— 用户想的是"让他看工单"。
2. **每个菜单项右侧一枚徽标**：`需 N 项` / `缺 N 项` / `权限就绪` / `专门判据`。
3. **抽屉顶部一条汇总**：缺查看权限的菜单名 + 「一键补齐」；以及"查看权限没有对应菜单"（孤儿）。
4. **不阻止保存。** 缺权限时给提示，但不拦 —— 见下面这条。

### 为什么不阻止保存（重要）

现状是 **11 个角色普遍存在菜单缺查看权限**（例：「系统管理员」54 个菜单 / 49 条权限）。这是历史欠账，不是本轮引入的。若阻止保存，任何一次"改个菜单"都会被迫先补齐几十项权限，实际上等于把这一页锁死。

而且后果**因模块而异**，不能一律说"403"：读接口多数只校验登录，页面打得开；但**关键写路径真的会查**——`om.change_salesorder`（调整销售订单超交率）、`mes.change_workorder`（入库/报工）、`mes.change_dispatchlist` + `wms.add_stockmovement`（派工）、`mes.*`（质量批次）、`om.view_supplier`（采购接口直接 403）、`om.view_salesorder`（CRM）。

所以界面写的是"页面多半打得开，但里面的保存/审核/入库会被拒"，不写"点进去就 403"。

### 维护规则

- 新增菜单 → 必须同时补 `MENU_MODELS`（或进 `MENUS_WITHOUT_MODEL`）。漏了会显示"需 0 项"，看起来像漏配。
- 映射里写错模型名 → 展开后静默变 0 项。`common/test_role_profile.py::MenuRequirementTests` 校验每个模型真实存在、每个菜单都被覆盖、关键映射语义正确（`workorders → view_workorder`）。

## 2.6 部门默认角色模板（v1.2）

**用途**：新建账号时选了部门，就把该部门默认给的角色自动带进「角色」栏（可改）。
这是「部门」与「角色」之间**唯一**的自动关系 —— 部门不生成角色、不自动授权、不改数据范围。

| 概念 | 落在哪 | 说明 |
|---|---|---|
| 代码默认值 | `dashboard/roles.py::DEPT_ROLE_TEMPLATES` | 按 `OrgUnit.code` 索引；开箱可用 |
| 管理员覆盖 | `common.DeptRoleTemplate`（`org_code` unique） | 表行优先，改完立即生效 |
| 有效值 | `dept_role_template(code)` | 表行 → 代码声明 → `none` |

`source` 三档必须区分，界面靠它给不同的下一步引导：

| source | `roles` | 界面该说什么 |
|---|---|---|
| `db` | 任意（含 `[]`） | 已保存；`[]` = 新人一律手工授权 |
| `code` | 任意（含 `[]`） | 代码默认值；`[]` = **业务缺口**（11 个角色里没有财务/人事/工艺岗） |
| `none` | `[]` | 组织架构新加了部门、还没配模板 → 「去设置」 |

### 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/common/dept-templates/` | `depts` / `unused_roles` / `known_roles` |
| PUT | `/api/v1/common/dept-templates/<org_code>/` | 全量覆盖（角色名数组，最多 8 个） |
| DELETE | 同上 | 删库行、回落代码声明（**恢复默认**，不是复制一份代码值快照） |

- 只认 `kind=dept`：账号表单的「所属部门」下拉只列部门层，给车间/厂区存模板是死数据（404）。
- 角色名按 `Group ∪ ROLES` 校验：写错一个字不会报错，只会静默漏掉一个角色（400 并点名）。
- 角色名而不是 id：角色名是 `ROLES` 的键、菜单白名单、演示账号参数的键。
- `unused_roles`（销售员、采购员、系统管理员、只读访客）是**缺口清单**：组织架构没有销售部/采购部；
  系统管理员是超管级角色，不该随部门默认下发。

### 界面行为（两处，同一份状态 `app.deptTemplates`）

| 位置 | 动作 |
|---|---|
| 系统管理 → 组织架构 → 选中部门 | 详情显示「默认角色」，「设置」打开多选弹窗，保存后回读刷新 |
| 系统管理 → 用户管理 → 新增 | 选「所属部门」→ 自动带入角色的 id 到 `role_ids`，并给一句可理解的回执 |

**只在新建态覆盖，编辑态只提示、不覆盖。** `role_ids` 是全量覆盖语义，
编辑态换部门是**调岗**不是改权限，自动覆盖会把这个人在原部门攒下的角色一笔勾掉。

### 不做什么

- **不自动新建角色**：部门模板引用的是已有角色名。缺角色时界面引导去角色权限页新建，
  而不是"按部门名造一个角色" —— 那会让「生产部」和「生产主管」两个概念混成一个。
- **不追溯到已有账号**：改模板不改动任何已有账号的角色。
- **不直接改数据范围**：模板只预填角色；数据范围按下节规则从角色、显式授权及员工组织计算。

## 2.7 车间数据范围（v1.4，调岗即改范围）

用户裁定：把人调到另一个部门，他**下一次请求**就该按新部门看数据。

| 层 | 落点 | 说明 |
|---|---|---|
| 唯一判据 | `common/workshop_scope.py::resolve_user_workshops(user)` | 中间件与 `user_profile()` 都委托它 |
| 默认 | `Employee.org_unit` 派生 | team → 自己的车间码；dept 及以上 → 子树下所有 team 的车间 |
| 例外 | `UserWorkshop` 显式授权行 | **优先于**部门派生：特批不该被调岗抹掉 |
| 直通 | 超管 / 角色 `workshops=None` | 不限车间，与组织无关 |
| 回滚 | `settings.ORG_SCOPE_DERIVATION_ENABLED=False` | 回到"只有显式授权才给范围"的旧口径 |

### 为什么两处判据必须合一

以前 `common/middleware.resolve_workshops()`（真正过滤数据的边界）只读授权表，
`dashboard/roles.visible_workshops()`（前端车间下拉）还会并入角色硬编码的车间。
两份结果不一致时，界面上看得到车间、点进去一条数据都没有，**且不报错**。

### 为什么不做数据迁移

判据是**纯函数**：不存派生结果、不写冗余表。组织一改，下一个请求立刻生效。
存一份派生结果反而要处理缓存失效，做错的代价是"调岗了还能看老车间数据"。

### 排障

`common.workshop_scope.scope_source(user)` 返回 `anonymous / superuser /
role_unrestricted / explicit / org / role_declared / none`，先定位是哪一层在起作用：

| 标记 | 用户报"调岗没生效"时该怎么处理 |
|---|---|
| `explicit` | 他有一行特批授权，调岗不会覆盖 → 去用户管理清掉那行 |
| `org` | 已经跟着组织走 → 核对 `Employee.org_unit` |
| `role_unrestricted` | 他的角色本来就不限车间，与部门无关 |
| `none` | 没档案、没授权、角色也没声明 → 先绑员工档案 |

## 3. 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/common/roles/` | 列表（DRF 分页，`results`） |
| POST | `/api/v1/common/roles/` | 新增角色 |
| GET / PATCH / DELETE | `/api/v1/common/roles/<id>/` | 详情 / 改 / 删 |
| GET | `/api/v1/common/role-options/` | 可选项：`menus`（54）、`menu_groups`（8）、`workshops` |
| GET | `/api/v1/common/permissions/` | 权限清单，按模型分组的 `groups` |
| GET | `/api/v1/common/dept-templates/` | 部门默认角色（见 §2.6） |
| PUT / DELETE | `/api/v1/common/dept-templates/<org_code>/` | 设置 / 恢复默认（见 §2.6） |

### 写口授权（v1.3）

`roles/<id>/`、`users/`、`users/<id>/`、`dept-templates/<org_code>/`、
`mdm/org-units/<id>/managers/` 的 **POST / PUT / PATCH / DELETE** 需要
`auth.change_group`；403 响应会点名这个 codename。账号列表和详情读取另遵循 §11；其他读取规则不变。
界面上系统管理菜单仍只有「系统管理员」可见 —— 但**菜单可见性不是授权**，
服务端判据才是边界。

`MENU_MODELS["users"]` 因此同时声明 `auth.user` 与 `auth.group`：
用户管理页要选角色，权限树的写权限提示里必须能看见 `change_group`，
否则"按提示勾齐了还是 403"。

### 列表/详情出参

```json
{"id": 7, "name": "仓管员", "user_count": 3, "perm_count": 16,
 "perms": ["view_location", "..."],
 "menus": ["home", "..."], "workshops": null, "readonly": false,
 "note": "", "source": "code"}
```

### `permissions` 的每条

```json
{"codename": "delete_salesorder", "label": "删除销售订单",
 "raw": "Can delete sales order", "action": "delete"}
```

`label` 是**服务端拼的中文**：`Permission.name` 是英文常量（Django 只翻译模型的
`verbose_name`，不翻译 `Permission.name`），直接展示就是 551 行 "Can add group"。
拼不出来的自定义权限（codename 不是 `<动作>_<模型名>`）返回 `raw`，不猜。
组内按 `view → add → change → delete → other` 排序。

### `role-options` 的 `menus`

```json
{"id": "wms_grid", "title": "库位网格", "group": "仓储与调度", "icon": "grid_on"}
```

`group` 是**分组原名**，不是 `MenuLayout.titles` 里改过的显示名 ——
这里的用途是按组全选，拿展示名会把配置和展示互相污染。

## 4. 校验与写入规则

新增（POST）必须显式给 `name`、`menus`、`workshops`：

| 情况 | 结果 |
|---|---|
| 缺 `menus` | 400，消息点名 `menus` |
| 缺 `workshops` | 400，消息点名 `workshops` |
| `name` 重名 / 空 / 超 64 字 | 400 |
| `menus` 含未知 id / `workshops` 含未知车间 | 400 |
| `name` 恰好是 `ROLES` 里声明过的 | 成功，并沿用声明里的默认 `perms`（显式传 `perms` 时以显式为准） |

> 为什么 `menus` 与 `workshops` 必须显式：两者的默认值都指向"放权"
> （空菜单至少还能看 `home`，`workshops=null` 就是全厂）。允许"不传=默认"
> 会让一次漏传变成静默放权，事后查不出来。

修改（PATCH）：

- `name` 改了 → **400**（不是静默忽略）。名字是 `ROLES`、`UserWorkshop`、
  演示账号 `role` 参数的键，改名会让相关账号突然看不到菜单且不报错。
- 只传 `menus` 时，`workshops` / `readonly` 取**回落值**再写：
  `payload = {menus: 传入, workshops: base.workshops, readonly: base.readonly}`。
  直接 `update_or_create(defaults={"menus": ...})` 会把"车间主任"的 `[]`
  写成模型默认值 `null` = 不限车间 —— 一次改菜单顺手放开了数据范围。
- 写 `RoleProfile` 与改 `Group.permissions` 在同一次请求内完成，不拆两个接口。

## 5. 与 `dashboard/roles.py::ROLES` 的关系

`ROLES` 从"唯一来源"降级为"**种子默认值**"：

- `sync_roles()` 只在角色**首次创建**时应用 `ROLES` 的声明，已存在的角色不覆盖
  （管理员可能在页面上调过权限，无条件重写会让那个页面变成摆设）。
- 因此**改了 `ROLES` 的声明，存量环境不会自动跟随**。要让某个已有角色回到声明值，
  在页面上重勾，或删掉它的 `RoleProfile` 行 + 重置该组的 `permissions`。
- 代码里新增一个菜单（`MENUS`）后，已有角色**不会**自动获得它 —— 需要在页面上勾选。
  这是刻意的不自动化：新菜单自动出现在所有人的侧边栏，比"要手动勾一下"危险得多。

## 6. 界面入口（唯一）

「系统管理 → 角色权限」这一页同时承担新增与编辑，两件事共用**同一张右侧抽屉**
（`static/js/role_perms.js`，复用 `.modal-box.is-drawer` + `drawer_resize.js`）。

| 动作 | 入口 | 说明 |
|---|---|---|
| 新增 | 页头「新增」 | 抽屉里填名称 + 勾菜单（至少 1 个）+ 定车间范围 |
| 编辑 | 行内「编辑」 | 同一张抽屉，名称只读 |

保存后**回读比对**：`perms` / `menus` / `readonly` / `workshops` 任一不一致就
报"没有真正保存"，不只报成功。`perms` 出过"接口 200、权限一个字没变"的事故。

不提供独立入口：不跳 `/admin/`、不在用户页配角色权限、不做第二个权限勾选页。
Django admin 的 Group 页只管 `permissions`，**不管 `menus`** —— 在那里配完权限，
用户照样看不到菜单，比不给入口更糟。

部门默认角色（§2.6）是**另两处入口**，不与上面这页重复：组织架构页负责编辑模板，
用户管理页负责消费模板。它们共用同一份 app 状态，在组织页改完不刷新整页也能生效。

## 7. 已知限制

- ~~写接口的角色判据是"已登录 + 非只读"~~ **v1.3 已收紧**：
  `SysUserViewSet` / `SysRoleViewSet` / `dept_template_detail_view` /
  `OrgUnitViewSet.set_managers` 的写操作统一要求 `auth.change_group`
  （`common/api.py::RequireAccountAdminWrites`），读操作仍放行、超管直通、
  只读角色由 `DenyReadonlyRoleWrites` 先拦。理由与"一把钥匙"的取舍见该类注释。
  「系统管理员」的 `ROLES` 声明补了 6 个 auth 写权限，
  `common/migrations/0015_grant_admin_auth_perms.py` 给**存量组**补同样六项 ——
  只改代码不改存量，会出现"全新环境正常、真实环境全 403"。
- **模型权限不是所有接口都校验**：多数列表接口用 `IsAuthenticated`，只有关键写路径与
  少数模块（采购 / CRM / 质量 / 入库 / 派工）查 `has_perm`。所以"勾了权限"不保证接口被拦，
  "没勾权限"也不保证会被拦 —— 真正的访问边界目前是「菜单可见性 + 只读角色 + 车间范围」。
  这也是「菜单 ↔ 权限」对齐在当下更像**治理**而非**强制**的原因。
- 现有 11 个角色存在菜单缺查看权限的历史欠账，抽屉顶部会标出来，可逐个「一键补齐」。
- 权限变更审计仅覆盖工作台 API，后台、命令、直接写入和组织变更派生范围尚未覆盖，见 §9。
- 角色删除须检查账号及部门默认角色引用，见 §18。
- 部门默认角色**只影响新建账号**：改模板不追溯已有账号，也不删除已保存的
  `DeptRoleTemplate` 行里引用过的（可能被删掉的）角色名 —— 模板出参不会因角色
  被删而报错，但新建账号时那个角色会勾不上。管理员可在组织页重新设置模板。

## 8. 本轮变更（v1.5）

- 工单报工提交要求 `mes.change_workorder`，并继续按可见工单和派工范围校验。无报工权限时返回 403。批次查询继续使用现有权限规则。
- 仓储设备报警上报禁止只读角色写入；其他已登录账号现阶段仍可上报，独立设备身份、细粒度报警权限与设备范围尚未完成，不得将此限制视为完整授权控制。
- 覆盖守卫：`mes.tests_report_permissions` 与 `wcs.tests_alarm_permissions` 验证受限账号和允许的路径。

## 9. 本轮变更（v1.6）：工作台授权变更审计

工作台用户、角色、部门默认角色模板的创建、修改和删除成功时，在同一数据库事务内记录审计；无授权、校验失败或事务回滚不留下成功事件。只记录授权相关白名单差异及操作者、操作、对象标识与时间，不记录密码、密码散列、令牌、邮箱等敏感值。没有授权变化且没有密码重置的更新不产生审计事件。

工作台入口为「系统管理 → 角色权限 → 授权变更记录」，仅超级管理员可见。`GET /api/v1/common/permission-audit/` 仅超级管理员可读取；只读列表每条包括 `id`、`actor`、`action`、`target_type`、`target_id`、`target_name`、`before`、`after`、`created_at`，不提供修改或删除端点。普通用户和其他管理员无权读取。守卫 `common.test_permission_audit` 验证读取边界、失败回滚、敏感值排除及各类更新。

审计范围仅限上述工作台 API；Django 管理后台、命令、ORM 直接写入、组织树变更引起的派生范围变化均不覆盖，不称为全系统权限审计。

## 10. 本轮变更（v1.7）：仓储任务空范围

未授权任何车间的账号不能访问仓储任务，包含共享仓任务；不限车间账号仍可访问全部，有车间范围的账号按既有共享仓规则访问。任务列表、任务池及生产到库确认共用此范围，拥有库存写权限本身不能绕过范围。`wms.tests_task_scope_permissions` 覆盖空范围拒绝及已授权账号的共享仓正向路径。

## 11. 本轮变更（v1.8）：账号资料读取

`/api/v1/common/users/` 及详情的 GET、HEAD 仅允许超级管理员、具有 `auth.view_user` 或 `auth.change_group` 的账号；普通账号返回 403。写入仍遵循既有 `auth.change_group` 和只读总闸。组织负责人配置沿用该用户列表，已有 `auth.change_group` 的管理人员仍能选择人员。`common.test_user_read_access` 覆盖无权限、分别授权、只读、匿名和超管路径。

## 12. 本轮变更（v1.9）：库存盘点范围

盘点明细列表、详情及修改遵循盘点单所属仓库的车间范围；无车间范围不能访问共享仓明细。有车间范围账号仍按既有共享仓规则访问。创建盘点单必须选择可见仓库，不存在或不可访问返回 400；不可访问的明细详情及修改返回 404，且不改变盘点数据。岗位动作级权限另行处理，本版不以范围校验代替动作授权。`wms.tests_count_scope_permissions` 守护负向和已授权正向路径。

## 13. 本轮变更（v2.0）：质检记录操作权限

`/api/v1/mes/quality-records/` 创建、修改、删除分别要求 `mes.add_qualityrecord`、`mes.change_qualityrecord`、`mes.delete_qualityrecord`；无权限返回 403，不产生或修改质检记录。权限不替代既有工单及派工的车间范围校验。`mes.tests_quality_action_permissions` 覆盖无权限拒绝、授权同车间操作及跨车间拒绝。

## 14. 本轮变更（v2.1）：库存盘点动作权限

盘点建单需要 `wms.add_stockcount`；开始、完成、表头备注及明细修改需要 `wms.change_stockcount`；过账同时需要 `wms.change_stockcount` 和 `wms.add_stockmovement`。只读规则与仓库范围同时生效，不因菜单可见自动赋予写权限。存量角色不批量补权；盘点人代录的身份语义待设计。`wms.tests_count_action_permissions` 守护动作授权。

## 15. 本轮变更（v2.2）：密码重置审计

工作台账号更新成功且密码被重置时，在该账号的同一条审计事件的 `after.credential_reset` 标记为 true；与角色等授权同时变更时仍只产生一条事件。只记录重置事实，不保存密码明文、新旧散列或其他派生值。空密码不触发重置记录，失败和事务回滚不得留下成功事件。审计页面将此标记显示为“密码已重置”。`common.test_password_audit` 守护独立及组合重置、空密码、敏感值排除与回滚。

## 16. 本轮变更（v2.3）：组织、岗位与员工写操作

组织单元、岗位和员工接口的新增、修改及删除要求 `auth.change_group` 或超级管理员；只读角色写入仍被拒绝。读取保持现有规则，不因此授予账号管理权限。组织与员工变更可能影响车间派生范围，本规则不自动修改既有角色授权；`mdm.test_org_write_permissions` 验证无权拒绝、授权及只读行为。

## 17. 本轮变更（v2.4）：用户车间范围展示

用户目录返回只读字段 `effective_scope_label`、`scope_source_label`、`readonly_role_label`：分别展示按现有范围解析规则计算的中文范围、来源和只读角色限制。停用账号须标明这是配置范围而非可登录权限；只读限制只描述接入该限制的接口，不代表全部动作授权。原 `workshops` / `workshop_codes` 仍只表示个人显式授权，不能把派生范围写回个人授权。原用户目录读取权限不变。`common.test_effective_scope_preview` 守护范围来源、只读、超管及读取边界。

## 18. 本轮变更（v2.5）：角色删除引用保护

角色被账号或已保存部门默认角色模板引用时，删除返回 400 并说明先移除引用；不修改账号、模板、角色配置和审计记录。无引用的角色沿用原删除及审计规则；代码声明的默认模板不在本次保护范围，删除组后同名 `RoleProfile` 仍保留，并发新增引用与删除未专门验证。`common.test_role_delete_references` 覆盖各引用、无引用删除及权限边界。

## 19. 本轮变更（v2.6）：账号员工工号更新

用户更新仅传非空工号时，保留原员工关联及部门并更新工号；未关联员工时返回 400，提示先关联部门。仅显式传空部门或 null 才解绑员工。未提交的角色和车间授权保持不变；`common.test_user_employee_update` 守护关联、授权及解绑边界。


## 2.7 字典维护写权限（v2.7）

`/api/v1/common/dict-types/` 与 `/api/v1/common/dict-items/` 的 GET、HEAD、OPTIONS 继续允许已认证账号读取，供业务下拉与场景配置使用。写操作要求对应模型的 Django 动作权限：POST 分别要求 `common.add_dicttype`、`common.add_dictitem`；PUT/PATCH 分别要求 `common.change_dicttype`、`common.change_dictitem`；DELETE 分别要求 `common.delete_dicttype`、`common.delete_dictitem`。超管保持放行；只读角色即使拥有写权限也必须拒绝写入。无角色或没有对应权限的账号返回 403，菜单可见性本身不是写授权。

字典项编辑若更改所属类型，仍须满足字典项修改权限及原有校验；计量单位和产品分类的编码与所属类型不允许变更。系统字典保护、业务引用检查继续执行。本次不自动给存量角色授予写权限；已有依赖字典写接口的角色或外部客户端需要由管理员按实际岗位和动作授予，模型权限对该模型下的字典生效，并不限制具体字典类型。对应接口测试必须覆盖动作权限、只读限制、公共读取和删除保护。
