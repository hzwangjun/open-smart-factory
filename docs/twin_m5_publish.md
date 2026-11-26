# M5 · 发布 = 一份可追溯的快照（契约 v1.1）

画布上屏可传 `set_root: true` 与 `root_component_id`（可为 null）明确设置入口；版本及入口变更在同一事务中更新指针并写入发布记录，重复相同版本和入口不重复写记录。未传 `set_root` 时保留原发布语义。

> 2026-10-31。这份文档定的是**这一版 M5 到底做什么**，以及为什么不是原计划里那句话。
> 实现前先读完 §1 的两条事实，否则会做出一条"看起来有、实际没人用"的链。

## 1. 现状：发布有两条线，一条是死的

| 线 | 表 | 数据 | 谁在写 |
|---|---|---|---|
| A 节点树线 | `TwinScene`(1) → `TwinSceneNode` → `TwinSceneRelease`(**0**) | 空 | **没有任何代码创建 `TwinSceneRelease`**（只有测试里 `objects.create` 过） |
| B 资产版本线 | `TwinModelAsset`(153) → `TwinAssetVersion`(71) → `TwinScreenScene`(2) | 活着 | `runtime_views.screen_scene` 的 `update_or_create` |

原计划文档（`twin_exec_plan.md` §1.8 M5）写的是「发布简化为一份快照；退役版本链/审核/组合」——
那是按 A 线的语境写的。但 **A 线没有任何生产者**，在它上面做 M5 等于给死线接一个开关。

**所以 M5 改在 B 线上做**，目标一句话：

> 把「哪块屏、用了哪一版、谁在什么时候发的」记下来，并让界面能看见。

现在 `TwinScreenScene` 是 **一行覆盖式指针**：发新版就把旧值盖掉，历史为零。
客户拿着上周的截图问"这一版是哪天发的、谁发的、内容是什么"，系统答不出来。

## 2. 要做的三件事（都不改既有表）

### 2.1 新增发布流水 `TwinScreenPublish`（append-only）

```python
class TwinScreenPublish(TimestampMixin, OperatorMixin):
    target = CharField(max_length=32, db_index=True)      # warehouse / twin
    version = FK(TwinAssetVersion, PROTECT)               # 发出的那一版（PROTECT：删版本前必须先想清楚）
    seq = PositiveIntegerField()                          # 该 target 内递增：1,2,3…
    publish_no = CharField(max_length=48)                 # f"{target}-R{seq:04d}"
    note = CharField(max_length=128, blank=True)          # "10-31 上架四向库右侧"
    checksum = CharField(max_length=64, blank=True)       # 版本指纹（见 §2.3）
    published_at = DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        unique_together = [("target", "seq")]
        ordering = ["-id"]
```

为什么新建表而不是复用 `TwinSceneRelease`：后者挂在 `TwinScene` 上、字段是"节点树快照"
（`node_count` / `triangle_total` / `snapshot`），与"资产版本"不是同一种东西。
硬套会逼着以后每个读它的人先判断"这条记录属于哪条线"——那正是这次要消掉的东西。

为什么 append-only、不做 `status`：发布不是审核流程，撤销另有动作（重新发一版即可）。
加 `status` 就要回答"撤销后大屏显示什么"，那是新需求，这里不做。

### 2.2 接口

```
POST /api/v1/twin/screens/<target>/publish/
  body: {"version_id": 78, "note": "可选", "root_component_id": 12 /* 可选 */}
  → 201 {"publish_no": "twin-R0003", "seq": 3, "version_id": 78,
          "published_at": "...", "published_by": "admin", "unchanged": false,
          "root_component_reset": true   /* 只在"跨版本置空入口组件"时出现，见 2.2.2 */}
  → 200 {"unchanged": true, ...}   同版本重复发布
  → 400/404                       版本不存在 / 未 published / 未确认导入 / 无权限 /
                                  入口组件ID非整数 / 入口组件不属于该版本 /
                                  同版本却要换入口（见 2.2.2，指路到 /screens/）
```

`root_component_reset` 是**响应附加字段，不入库**（没有这一列），字段名由前端冻结使用：
**只在跨版本置空入口组件时出现、值为 `true`；不发生重置时该 key 完全缺席**（不是 `false`）。
前端按**真值**判（`if (body.root_component_reset)`），不按"key 是否存在"判 ——
两种写法在今天等价，差别只在"后端哪天显式发 `false`"时：
真值判把它读成"这次没重置"（正确），key 判会冒出假警报（而那种错误没人会去查）。
口径以本段为准（2026-10-31 统一，此前文档里"按有 key 判"的说法作废）。

**校验条件必须与现有 `screen_scene` 的 POST 完全一致**（`status='published'`、
`import_confirmed=True`、`asset__is_staging=False`、`asset__is_active=True`、
`asset__in=assets_in_scope()`、且有一次 `succeeded` 的转换 job）。
不要复制这段判断——抽成一个函数两处调用；复制出去早晚一处改一处漏。

```
GET /api/v1/twin/screens/<target>/publish/
  → {"current": {…发布记录…}, "history": [{…}, …],   # history 取最近 20 条，seq 倒序
     "screen_version_id": 78}                        # 指针当前指向的版本 id（可 null）
```

**`screen_version_id` 是正式字段**（不是调试残留）：`current` 是"当前屏幕上那一版的发布记录"，
当指针有版本、但那一版**没走过发布流程**（历史上用旧入口 `screen_scene` 配过）时
`current=null` 而它有值 —— 界面据此显示「尚未发布 · 大屏当前指向 v1（无发布记录）」，
而不是只说"尚未发布"（大屏明明在放东西，说"尚未发布"是半句假话）。
`current` 为 null 时该字段**照样返回**（不会缺 key）。

#### 2.2.1 权限（2026-10-31 裁决：用权限点，不用 `is_staff`）

写操作（`POST …/publish/`，以及 **`POST`/`DELETE …/screens/<target>/`**）要求
`is_superuser` 或持有权限点 **`twin.publish_screen`**（"发布场景到大屏"，
声明在 `TwinScreenPublish.Meta.permissions` 上，后台勾选即可授权）。
读（两个 `GET`）只要登录。

为什么不用 `is_staff`（原 `IsAdminUser`）：本项目 `is_staff` 只等于"能进后台"，
销售、访客、计划员都算 —— 实测 8 个演示账号里 7 个是 staff，用它判等于**谁都能换掉
大屏上在放的场景**，而且不留流水（前端实测 `zhuguan` 点一次就 201，把 warehouse 指针
从 4 改成 78）。为什么也不硬判 `is_superuser`：那样没法把发布权交给"仓管主管"这类
具体岗位，每次调整都要改代码发版。

**两个入口必须同时收口**：`POST/DELETE …/screens/<target>/`（选场景 / 清空）与发布
改的是**同一个 `TwinScreenScene` 指针**，只收口发布等于换个入口就能绕过流水改大屏。
403 文案两处一字不差：`发布到大屏需要「发布场景」权限，请联系系统管理员开通`。
`GET …/options/` 的 `can_manage` 与同一判据同源（前端 `warehouse_scene.js` 用它决定
「应用」按钮显隐，两套判据迟早出现"按钮亮着、点下去 403"）。

#### 2.2.2 入口组件 `root_component`（2026-10-31，`716fec2`）

`TwinScreenScene.root_component` 是**大屏运行时的入口组件**（`/runtime/` 取
`scene.version` + `scene.root_component_id` 一起用）。它指的是**某一版**的组件，
所以"换了一版"和"入口还指不指得着"必须一起回答，否则会出现**旧入口 id + 新 GLB**。

三条规则（`/publish/` 的行为）：

| 情形 | 结果 | 响应 |
|---|---|---|
| 显式传 `root_component_id` | 用它；**必须属于本次发布的这一版** | 不属于 → 400 `入口组件不属于该版本`（非整数 → 400 `入口组件ID应为整数`）—— **两个写入口同一份判据、同一句文案** |
| 没传 + 指针上的入口**属于同一版** | **保留**（"只换文件不换入口"不丢东西） | 正常 201 |
| 没传 + 指针上的入口**属于旧版** | **置空** | 201 且带 `root_component_reset: true` |
| **同版本 + 显式传了一个不同的入口** | **拒绝**（幂等分支不许吞掉"换入口"的意图） | 400 `内容未变化；改入口组件请用配置页的「设为该屏场景」（POST /api/v1/twin/screens/<target>/）` |
| 同版本 + 显式传**同一个**入口 | 幂等 | 200 `unchanged: true`（不写流水） |

> **`root_component_reset` 的判定口径（2026-10-31 定，别各写各的）**：
> **key 出现且为 `true` 才提示**；`false` 或 key 缺席都视为"未重置"。
> 实现按**真值**判（`if (body.root_component_reset)`），不是按"key 是否存在"——
> 两者今天等价，但真值判对将来"显式发 `false`"更宽容：那说明后端明确回答
> "这次没重置"，界面不该冒出提示。反过来若按 key 存在判，一个新加的 `false`
> 就会触发假警报，而那种错误没人会去查。

第三条为什么必须"说一句"：置空是**改变大屏行为**（入口没了），
静默改会和"点了发布但什么都没发生"一样难查。前端据此在提示行里显示"入口组件已重置"。

`/screens/<target>/`（选场景）对入口的语义：显式传则必须属于该版本（**同一份判据
`_root_component_or_error`，同一个 400 与文案**），**不传即置空**。
两者对"跨版本引用"的处理一致（都不留），差异只剩"不传时"：配置页是"我在重设整场景"，
发布是"我只想换一版"。

> 2026-10-31 修：原来 `/screens/` 这一格是 `get_object_or_404` → **404 + Django 英文原文**
> （`No TwinAssetComponent matches the given query.`），而 `/publish/` 是 400 + 中文。
> 带 `root_component_id` 的真实调用方是孪生工作台（`twin_workbench.js:393/394` 选具体组件时
> 传非空），用户真能看到那句英文。已统一为 **400 + 中文**，存量断言
> `tests_navigation.py:52` 随之由 404 改 400（改断言不改功能）。对拍守卫：
> `twin/tests_publish.py::RootComponentJudgementParityTests`。

#### 2.2.3 两个写入口对照表（2026-10-31 实跑核对，改任何一边前先看这张）

大屏指针 `TwinScreenScene` 有**两个写入口**：`/screens/<target>/`（配置页"选场景"）
与 `/publish/`（发布）。下表逐格是**实际行为**，不是设计意图 —— 因为这张表本来就是
"两处各写一遍"的产物，靠读代码推容易推出想当然。

| 项 | `/screens/<t>/` POST | `/publish/` POST | |
|---|---|---|---|
| 权限判据 | `_can_publish` → 403 `发布到大屏需要「发布场景」权限，请联系系统管理员开通` | 同左 | 一致（同一函数） |
| `version_id` 缺失 / 不存在 / 未 published / 未确认导入 | 404 `版本不存在或不可发布（需已发布、已确认导入，且转换成功）` | 同左 | 一致（同一函数 `_publishable_version_or_404`） |
| `version_id` 合法但无成功转换任务 | 400 `该版本尚未完成模型转换` | 同左 | 一致 |
| `root_component_id` **不传** | **置空**（重设整场景） | 同版→**保留**；跨版→**置空 + `root_component_reset: true`** | **有意不同（理由见下 ①）** |
| `root_component_id` **不属于该版本** | 400 `入口组件不属于该版本` | 同左 | 一致（同一函数 `_root_component_or_error`） |
| `root_component_id` 非整数 / 布尔 | 400 `入口组件ID应为整数` | 同左 | 一致（同一函数） |
| 是否写发布流水 | **不写** | **写**（seq 自增，append-only） | **有意不同（②）** |
| `updated_by` | 更新为操作者 | 同左 | 一致 |
| `created_by` | 仅首次创建时写，后续不覆盖 | 同左 | 一致（`create_defaults`） |
| `note` | 无此字段 | 可选，最长 128 字（超长 400，不截断） | 有意不同（流水才有备注） |
| `unchanged` 幂等 | 无此概念（每次都写指针） | 同版本同指纹 → 200 `unchanged: true`，不写流水 | 有意不同（发布才有幂等语义） |
| DELETE | **204**，删掉指针行 | **405** `方法 "DELETE" 不被允许。` | **有意不同（③）** |
| 响应体 | `{version: {...}, root_component_id}` | 发布记录（12 字段）+ 可选 `root_component_reset` | 各答各的问题 |

**三条"有意不同"的理由**（下一个人看到差异时请先读这里，别急着统一）：

① **`root_component_id` 不传时**：配置页的语义是"**我在重设整个场景**"，入口没指定就该清空；
发布的语义是"**我只想换一版**"，此时把上一版的入口悄悄清掉会让用户丢掉入口选择。
所以发布口：同版本→保留，跨版本→置空并**报告**（旧 id 在新版里不存在，留着就是
"旧入口 id + 新 GLB"）。两者对"跨版本引用"的处理一致：**都不留**。

② **是否写流水**：流水回答"历史上谁在什么时候发过哪一版"。选场景不是发布行为 ——
如果它也写流水，"发布"这件事就被稀释了，历史里会混进"改配置"。
代价是选场景改指针**不留痕**，所以它是权限点收口的（只有 `publish_screen` 持有者能改）。

③ **DELETE**：发布流水是 append-only 的**事实记录**，物理上没有"删除一次发布"这种语义；
撤销 = 重新发一版（历史自然多一条）。选场景是覆盖式配置，可以清空。

### 2.3 幂等（不许重复写流水）

同一个 target 连续发同一版：
- 若 `TwinScreenScene.version_id` 已经是它，且**版本内容指纹未变** → 返回 `unchanged: true`，
  **不写新流水**（否则点两次就多两条"发布"，历史立刻失真）。
- 指纹：`checksum = sha256(version_no + status + import_confirmed + (succeeded job 的 output_object_key))`。
  用文件指纹而不是 `document`：大屏最终渲染的就是那个 GLB。

### 2.4 入口（前端）

`/app/twin-config/` 顶栏加「发布到大屏」：
- 下拉选 target（仓库大屏 / 数字孪生大屏）
- 显示当前发布状态：`已发布 twin-R0003 · 10-31 20:30 · admin`
- 点发布 → 调接口 → 成功后状态刷新；`unchanged` 时提示"内容未变化，无需重发"
- 失败按 `detail` 原文显示（权限/未转换/未确认导入的文案后端已写清，界面不要翻译成"发布失败"）

## 3. 不做（明确划界）

- **不做审核流**（draft/pending/approved）：当前没有第二个人的角色约束撑着它，加了就是空状态机。
- **不做场景级整包发布**（A 线）：没有生产者，做了也没人用。
- **不做回滚**：重新发旧版本 = 发一版旧的，流水自然记两条（谁在哪天回滚，历史里看得出）。
- **不动 `TwinScreenScene` 的写入语义**（仍是覆盖式指针）：它回答"现在用哪一版"，
  流水回答"历史发生过什么"。两个问题两张表，不合并。

## 4. 验收（可重放）

1. 发布 v78 到 twin → 201、`publish_no=twin-R0001`、`TwinScreenPublish.count()` +1、`TwinScreenScene.version_id=78`。
2. 立刻再发 v78 → `unchanged: true`、**流水条数不变**。
3. 发布一个 `status != published` 的版本 → 400，且流水、指针都不变。
4. `GET .../publish/` 返回 `current` 与按时间倒序的 `history`。
5. 配置页：状态文案正确；`unchanged` 时不显示成功；
6. `manage.py test twin` 全绿（新增测试至少覆盖 1~4）。
7. **非授权账号 403 且状态不变**：`is_staff=True` 但无 `twin.publish_screen` 的账号
   打 `POST …/publish/` 与 `POST/DELETE …/screens/<target>/` 都返回 403，
   且 `TwinScreenPublish` 条数与 `TwinScreenScene` 指针**都不变**；
   显式授权后同一账号 201。（`twin/tests_publish.py::PublishPermissionTests`）

---

## 5. 实现备注（后端，2026-10-31）

> 只记录"落地成了什么样"，不改上面任何结论。

### 5.1 最终 URL（`twin/urls.py`）

```python
path('screens/warehouse/publish/', runtime.screen_publish),
path('screens/twin/publish/', runtime.screen_publish, {'target':'twin'}),
```

按 target 各注册一条而不是 `<str:target>` 通配：target 是白名单，不是自由文本
（否则 `screens/screenn/publish/` 也能建流水）。

### 5.2 单条记录字段（前后端唯一契约，12 个，白名单）

| 字段 | 类型 | 说明 |
|---|---|---|
| `publish_no` | str | `twin-R0003` |
| `seq` | int | 该 target 内序号，从 1 起 |
| `target` | str | `warehouse` / `twin` |
| `version_id` | int | 发出的资产版本 id |
| `version_no` | str | 人读版本号（`v2`） |
| `asset_code` | str | 资产编码 |
| `asset_name` | str | 资产名称 |
| `note` | str | 备注（已去两端空白，最长 128 字，超长返回 400 而不是截断） |
| `checksum` | str | sha256(version_no+status+import_confirmed+产物键) |
| `published_at` | str | ISO 8601（带时区） |
| `published_by` | str | 用户名；流水不单独存"发布人"列，取 `created_by.username` |
| `unchanged` | bool | 仅 POST 有意义：`true` = 内容没变，**没有写新流水** |

`GET` 的 body 是 `{"current": <记录|null>, "history": [<记录>, …], "screen_version_id": <int|null>}`：
- `current` = **当前屏幕上那一版的发布记录**（不是"最近一条流水"）；
- `screen_version_id` = `TwinScreenScene` 指针上的版本 id。指针是旧入口写的、
  没有对应流水时，`current` 为 `null` 而它有值 —— 界面此时应该说
  「当前版本无发布记录」，而不是「未发布」（后者会让人以为屏幕上没东西）。

### 5.3 校验只有一份

`twin/runtime_views.py::_publishable_version_or_404(raw_id)` —— `screen_scene` 的 POST
与本接口共用：5 个过滤项 + 成功任务判断 + 404/400 文案，两处一字不差。
等价性由 `twin/tests_publish.py::PublishParityTests` 逐条对拍状态码
（draft / 无成功任务 / 未确认导入 / 未知 id / 缺 id / 暂存资产），
以及 `screen_scene` 的既有回归（`tests_scene_runtime` / `tests_navigation` /
`tests_scene_editor` / `tests_batch_binding` / `tests_gis`）共同守住。

**2026-10-31 补：** 原来这里用 `get_object_or_404`，404 的 `detail` 是 Django 英文原文
（`No TwinAssetVersion matches the given query.`），会原样显示在配置页上给仓管看。
已改成显式查询 + `Http404('版本不存在或不可发布（需已发布、已确认导入，且转换成功）')`：
**状态码仍是 404**（不改 `screen_scene` 的对外语义，存量断言不用改），只把话换成人话，
并把三个必要条件写全（现场看这句就知道该去哪修）。顺带把 `'abc'` / `{}` 这类手搓
`version_id` 从 500 收敛到同一条 404（`except (ValueError, TypeError)`）。
`test_invalid_version_detail_is_chinese_not_django_default` 断言 detail
**不含** `matches the given query`，防止有人改回 `get_object_or_404`。

### 5.4 并发

同一事务内：锁指针行 + 锁该 target 最近一条流水 → 判幂等 → 取 `max(seq)+1` → 写流水 → 改指针。
`unique_together(target, seq)` 是最后一道防线；撞键就**重试一次**（第二次读到对方写入的 seq）。
SQLite 不支持 `SELECT … FOR UPDATE`（本地/演示环境），那里靠唯一键兜底。
未做并发压测（见遗留）。

### 5.5 权限口径（team-lead 2026-10-31 裁决，已实现）

三道门，按顺序：

1. `IsAuthenticated` —— 读也要登录。
2. `DenyReadonlyRoleWrites` —— `只读访客` / `运维工程师` 一切写操作直接 403
   （`detail: 只读角色不能执行写操作`）。**这道门在权限点之前**，所以就算给只读角色
   勾了 `publish_screen` 也写不了（有测试钉住）。
3. `_can_publish(user)` —— `is_superuser or has_perm("twin.publish_screen")`，
   判据**只有这一份**：`screen_publish` 的 POST、`screen_scene` 的 POST/DELETE、
   `screen_options` 的 `can_manage` 全调它。

历史：这版最初沿用 `IsAdminUser`（= `is_staff`）以保持与 `screen_scene` 一致。
前端实测发现那等于"谁都能改大屏"（8 个演示账号 7 个是 staff，`zhuguan` 点一次就 201，
把 warehouse 指针从 4 改成 78），team-lead 裁决改为权限点。**两个入口同时收口**是这次
改动的核心：`screen_scene` 的 POST/DELETE 改的是同一个指针，只收口发布等于换个入口
绕过流水改大屏，而且事后查不到是谁改的。

数据范围是**另一道门**：`assets_in_scope()` 按车间过滤。有权限点但没有对应
`UserWorkshop` 的账号拿到的是 **404（看不见这个版本）**，不是 403 ——
两者必须能分开解释（有测试分别钉住）。

#### 403 有两条文案，都合法（下一个人别写死）

| 被哪道门拦住 | `detail` |
|---|---|
| 角色门 `DenyReadonlyRoleWrites`（更早） | `只读角色不能执行写操作` |
| 权限点 `_can_publish` | `发布到大屏需要「发布场景」权限，请联系系统管理员开通` |

两者状态码都是 **403**，谁先拦都对。**契约目的是**：e2e/测试别假设"403 一定是发布权那句"，
否则会在一个**正确**的实现上报红，而红的原因只是猜错了文案。测试里对只读角色只断言
「403 + detail 非空 + 与权限点那句不同」，不逐字钉死角色门措辞（那句住在 `common/api.py`）。

#### `detail: ` 机器前缀（已根治，记录来龙去脉）

现象：`common/api.py::exception_handler` 的 `APIException` 分支把单键 `{"detail": …}`
当字段错误拼成 `f"{k}: {v}"`，于是用户在屏幕上看到 `detail: 发布到大屏需要…`。

- **根因已在 `b015170` 修掉**：单键 `detail` 直接取 `str(one)`，多键才拼 key
  （那时 key 是**字段名**，有信息量）。所以现在 `guest` 这条（角色门，DRF 异常）
  也是干净的 `只读角色不能执行写操作`，两种 403 文案都不带前缀。
- twin 侧同时保留了"抛 **Django 的** `PermissionDenied`"的写法（`runtime_views`）：
  它在信封里走专门分支、不经过任何拼装逻辑。**少一层依赖** —— 这条 403 的文案要能
  直接贴给现场，不该押在别人会改的格式化分支上。
- 断言：`PermissionDetailTests` 对 `/publish/`、`/screens/<target>/` 的 403 都断言
  `not detail.startswith("detail:")`。

### 5.6 授权命令与演示口径

| 场景 | 命令 |
|---|---|
| 给具体的人开/收发布权 | `manage.py grant_publish_perm zhuguan` ／ `… zhuguan --revoke` |
| 给整个角色组补齐 twin 权限 | `manage.py grant_twin_perms --group 生产主管` |
| 全量补（会跳过只读角色） | `manage.py grant_twin_perms --all-groups` |
| 只看差异不写库（CI 闸门） | `manage.py grant_twin_perms --check`（有缺口 exit 1） |

**演示口径**：演示走 `zhuguan`（生产主管），上线/演示前跑一次
`manage.py grant_publish_perm zhuguan`；`admin` 保底（超管天然通过）。
理由：「班组长把当班那版发到大屏」才是真实场景，只能超管发会让这个功能看起来是 IT 专用。

#### 验收"首次发布 → 201"的前提（别把自己坑进去）

`201` 只在**该 target 没有流水、或内容指纹变了**时出现。开发库基线是
**流水 0 行、指针 `warehouse→4 / twin→78`**；一旦有人先发了一次 `78`，
下一个人再发同一版拿到的就是 **200 `unchanged`** —— 看起来像"回归失败"，其实是幂等按设计生效。

- 验收/录像前先看一眼：`TwinScreenPublish.objects.values_list('target','seq')`；
- 开发/演示库要回到"从未发布"：`TwinScreenPublish.objects.filter(target='twin').delete()`
  + 把指针还原（`warehouse→4` / `twin→78`）。**仅限开发库**；
  ⚠ **别用 delete 行 + create 重建 `TwinScreenScene`**：那样会把 `root_component`
  （大屏运行时的入口组件）一起丢掉，而它通常是 `None`、丢了无感 —— 等哪天有人设了入口，
  这次"复位"就会把它弄没，且没人会想到是复位干的。
  正确做法是把**基线记成一对值**（`version_id` + `root_component_id`），一起还原：
  ```python
  TwinScreenScene.objects.update_or_create(
      target='twin', defaults={'version_id': 78, 'root_component_id': None})
  ```
  两条规则：① 只改这两列，别重建行、别碰 `created_at`；
  ③ **别用 `filter(...).update(...)`**：指针行不存在时它静默影响 0 行、退出码 0，
  后面几条断言就变成"空对空"全绿（team-lead 的 e2e 踩过）。`update_or_create`
  行不存在会建、存在才改，两种情况都有确定结果；
  ② `root_component_id` 的还原值是**基线快照里的那个**；不确定就置 `None` ——
  宁可让大屏"没有入口"（可见、可重选），也不要留一个指向别的版本的入口 id
  （静默错位，看不出是错的）。
- **生产不许删流水**：它是"谁在哪天发了什么"的事实记录，append-only 是设计而不是洁癖。
  线上要"重发一版"就发新版本，历史自然多一条。

两条与命令有关的坑，已修并有测试：
- `grant_twin_perms` 的 `ACTIONS` 原来只认 `view/add/change/delete` 四个 CRUD 前缀，
  而 `publish_screen` 前缀是 `publish` → **永远授不出去**。跑完 76 项仍 403，
  而现场会以为"权限已经给过了"。现在 `ACTIONS` 含 `publish`；**以后再加非 CRUD 权限点
  必须同步加进去**。
- 不带 `--group` 的写模式原来会处理**所有**角色组（含「只读访客」「销售员」）。
  现在必须显式 `--all-groups`，且全量/检查模式都自动跳过只读角色
  （否则 `--check` 会永远 exit 1，闸门就废了）。

### 5.7 已知问题与遗留

#### 已修：`unchanged` 曾静默丢弃 `root_component_id`（`b397eb6`）

曾经的行为（`716fec2` 留下的洞）：同版本、同指纹时 `unchanged` 判断在**计算入口之前**
提前返回，于是 `POST {"version_id": 78, "root_component_id": B}`（指针已在 78、入口是 A）
拿到 **200 `unchanged`**、入口仍是 A、不写流水、没有任何提示 —— "返回成功但没做事"。

现在的规则（两行都实测过）：

| 请求 | 结果 |
|---|---|
| 同版本 + 显式传**不同**入口 | **400** `内容未变化；改入口组件请用配置页的「设为该屏场景」（POST /api/v1/twin/screens/<target>/）`，指针与流水都不动 |
| 同版本 + 显式传**同一个**入口 | 200 `unchanged: true`（正常幂等，别把它也拦掉） |
| 同版本 + **不传**入口 | 200 `unchanged: true` |

为什么是"拒绝 + 指路"而不是"顺手改入口"：发布口只管**发哪一版**，入口是**场景配置**；
一个按钮同时改两件事，出问题时没人说得清是发版还是改配置改坏的。守卫测试：
`twin/tests_publish.py::UnchangedMustNotSwallowRootChangeTests`。

#### 已修（**向后修好、向前不可还原**）：`created_by` 曾被每次发布/保存重写

两个入口都用 `update_or_create(defaults={... 'created_by': user})`。Django 的
`defaults` **在"更新"分支也会写**，所以"谁建的这行指针"会被最后一次操作的人覆盖。
实测：指针 `created_by=zhuguan`，admin 走 `/publish/` 之后 `created_by` 变成 admin。

修法（Django 6.1 支持 `create_defaults`）：把 `created_by` 从 `defaults` 挪到
`create_defaults`，更新分支就只动 `updated_by`。**两个入口一起改**，否则又是一处改一处漏。
守卫测试：`twin/tests_publish.py::PointerOperatorTests`。

> ⚠ **但历史数据不因此变对 —— 这条比"修好了"更重要。**
> 被覆盖期间留下的 `created_by` 已经被改写，**无法回溯**：开发库现存两行指针
> `created_by=admin`、而 `created_at` 分别是 10-23 与 10-29，admin 未必是当初建立这行的人。
> 所以从此以后：
>   · `TwinScreenScene.created_by` **只能读作"当前归属人"**，不能当"谁建的"用；
>   · 需要审计"谁在哪天把哪一版发上去"时，看 **`TwinScreenPublish` 流水**（append-only，
>     写下去就不改），不要看指针行的 `created_by`。
>
> 一句话：**"代码已修" 和 "历史已对" 是两件事**，别让前者替后者作保。




- 没有"发布历史"列表页（契约 §2.4 只要求顶栏状态行）。接口已给 `history`，要列表随时可加。
- 并发未做真机压测（SQLite 无法真实并发写）。唯一键 + 撞键重试一次是逻辑保证，
  要在 MySQL/PG 上用两个真连接验证才算强证据。
- 演示库目前没有任何账号被授 `publish_screen`，所以**除超管外都发不了**（这正是裁决要的）。
  要让某个岗位能发布：后台「用户 → 用户权限」勾「发布场景到大屏」即可，不用发版。
