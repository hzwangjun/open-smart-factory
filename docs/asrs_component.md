# 参数化立库快照与仓库视图契约 v1.13

## 库区划分与格口形状（v1.13）

库级外观新增 `zones` 字段：**按列区间**分段，纯展示，不改变任何库位身份、编码或坐标。

```json
[{"name": "A区", "color": "#3b82f6", "from_col": 1, "to_col": 6},
 {"name": "B区", "color": "#22c55e", "from_col": 8, "to_col": 13}]
```

校验（不满足即 400，不允许静默丢弃）：最多 12 段；`name` 1～24 字符；`color` 为 `#RRGGBB`；`from_col`、`to_col` 为整数且落在 1～当前列数内、起列不大于止列；**段之间不得重叠**（重叠段在屏上会互相盖住，只能看到一个颜色）。允许留空隙（未划分的列保持底色），空隙是真实状态，不强制铺满。`grid` 响应与 `canvas-style` 端点的 `zones` 必须逐字相同。

两个仓库视图对 `zones` 的画法：2D 在每层块上按列画半透明色带（顶边 3px），段名写在层块头部文字里；3D 在库体底部画同色地面条带。方向反转（`asrs_layout`）时色带按显示列求交，与格口用同一套映射。

`GET /api/v1/wms/asrs/grid/` 的 `library` 新增四个米制派生字段，供 2D 格子长宽比与 3D 体块比例使用：`bay_width`（库房宽 ÷ 列数）、`row_depth`（单排进深）、`layer_height`（库房高 ÷ 层数）、`aisle_width`。三者由后端派生一次，前端不得再除一遍。缺表或未迁移时回落原常量（1.30 / 1.20 / 1.80 / 1.40），即"没配 = 老样子"。

改动 `cols/rows/depths/levels/w/d/h/rack_depth_mm/aisle_width_mm` 后，两个视图须在下次读取时按新比例重画；`zones` 与颜色只影响画法，不触发参数 `revision`。

## 新增与编辑是两项权限（v1.13）

`POST /api/v1/wms/asrs/racks/` 需要 `wms.add_asrsrackconfig`；改参数、应用库位、写外观需要 `wms.change_asrsrackconfig`。两者互不蕴含：只有 change 的账号不能新增（403 文案须点名 `add_asrsrackconfig`），只有 add 的账号不能改。

`GET /api/v1/wms/asrs/racks/` 每行新增 `can_add`，与 `can_edit` 并列。前端据此**显示或隐藏**按钮（不是禁用），判据与后端同一份出参。

默认角色（`dashboard/roles.py`）：只有「系统管理员」带 `add`；「仓管员」保留 `change`（库位损坏/锁定、编辑参数走它）但**不带 `add`** —— 他要新增一座库时，由管理员在「系统管理 → 角色权限」里按需勾选。存量环境的角色不会因改代码自动跟随（`sync_roles` 有意不覆盖既有角色），需执行一次 `manage.py sync_roles --revoke 仓管员:add_asrsrackconfig`。

两个仓库视图提供三个入口，语义固定：`新增仓库`（以当前库为模板，改参数后生成并跳转到新库）、`编辑模板` / `模板属性`（改参数、颜色、格口形状比例、库区，保存即生效，不动库位）、`编辑参数`（仅 3D 视图；改几何并「应用到库位」重建 Location 行）。参数表单两页共用同一份实现，字段与校验只有一处。

## 库级外观配置（v1.12 新增，取代"必须发布整场景"才能改色）

立库外观（2D 格口边框色、3D 横梁色与粗细、方向与特殊位偏移）不再只能来自已发布的仓库大屏场景版本，改为**库级配置**：

`GET /api/v1/wms/asrs/racks/<id>/appearance/` 返回 `rack_id`、`library`、`revision` 与 `appearance`。`appearance` 为 null 表示该库从未保存过外观；否则包含 `color`（#RRGGBB 或空串）、`beam_color`（#RRGGBB）、`beam_thickness`（0.03～0.4 米）、`asrs_layout`（`column_reverse`、`row_reverse`、`depth_reverse`、`offsets`，格式与画布节点一致）、`geometry`（保存外观时的 `cols/rows/depths/levels`）、`excluded_slots`（保存外观时已应用的格口缺口）、`updated_at`。

`PUT` 同一路径，接受上述四个字段（全部可选，只改传入的），需要立库配置写权限；保存时服务端固定当前几何与已应用缺口作为比较基准（`geometry`、`excluded_slots` 由服务端写入，客户端传入无效）。`asrs_layout.offsets` 沿用画布限制：键为 `排,列,层,深`、单轴 −10～10 米、最多 200 项、坐标须在库范围内。保存不改 WMS 库位身份、状态或坐标，不影响参数 `revision`。

`DELETE` 清除该库外观，回到"无库级配置"状态（视图随后按兼容路径取值）。

`GET /api/v1/wms/asrs/canvas-style/` 与网格响应里的 `library.canvas_style` 取值顺序固定为：

1. **库级外观**（存在且合法）→ `version_id`、`version_no`、`node_id` 均为 null，`source` 为 `rack`；
2. 已发布到仓库大屏、且调用者可访问的场景版本（旧路径）→ 保持原有字段，`source` 为 `scene`；
3. 都没有 → null，视图回落默认色。

库级路径下 `structure_mismatch` 仍按"库当前几何与外观保存时的几何"比较；几何变了即置真，视图不应用样式并提示重新载入参数后保存外观。`ambiguous` 仅在旧路径（同一库在画布中出现多次）出现。任何一条路径都不得因外观读取失败而阻断格口状态显示。

## 统计摘要与预览态（v1.12 新增）

`GET /api/v1/wms/asrs/grid/?library=<库身份>&summary=1` 只返回 `library`（含 `cols/rows/depths/levels/rack_revision/canvas_style`）与 `stats`（`total/built/free/used/locked/damaged/unregistered/absent`），**不含 `layers`**。用于在画布侧栏显示一座库的实时摘要；格口明细仍须用 `all=1`。

`GET /api/v1/wms/asrs/racks/` 每行继续返回 `slot_count/grid_slot_count/absent_count/location_count/diff`；`diff` 是参数与库位现状的差异，**不是错误**，两个仓库视图须在界面上带数字说明（已建/应建/差异），不得只用颜色或"预览中"三个字表达。

两个仓库视图接受 `?preview=1`：它只切换界面态（显示"参数已保存、库位未重建"横幅并隐藏编辑入口），不改变任何响应字段、不写数据、不改变权限判定。

立库参数接口新增 `type_code`，为系统数据字典 `asrs_rack_type` 的项编码；字典项存储值必须是 `stacker` 或 `multi`，表示既有基础工作方式，并非实现了新类型专用调度。`kind` 继续表示基础工作方式，旧客户端仅传 `kind` 时使用同名默认类型。创建或更换类型必须选择启用的字典项；同时传入的 `kind` 必须与类型一致。已有库位时不允许变更基础工作方式；已有记录保留自己的工作方式，不因字典修改而自动改变。响应包含 `type_code` 和 `kind`。历史数据按原 `kind` 回填类型编码。

绑定 WCS 设备的画布节点可以设置 `position_mapping`：`enabled` 为 true，`source` 为 1～64 字符的上报来源字符串，`offset` 为场景世界坐标的 `[x,y,z]` 米制平移，每轴绝对值不超过 10000 米。仅在已确认上报 XYZ 与场景世界坐标轴一致、单位为米时启用；无该字段即禁用。仅已发布版本生效，位置来源须精确匹配且在有效期内；无效或过期时恢复初始位置，模拟来源应标明。复制组件和保存模板时不继承位置映射。

`POST /api/v1/wcs/equipments/<code>/position/` 要求已认证且不是只读角色；x、y 必填，z 缺省为 0，均须为 −10000～10000 的有限数字（不能为布尔值）；来源最多 64 字符且不能包含控制字符。非法请求返回 400 且不覆盖已有位置。位置快照的默认有效期为 120 秒；数据库保存每个设备的最新位置，支持同一数据库的多进程读取，不提供历史轨迹。部署迁移期间可暂用进程内存，不能用于多进程共享。

立库组件可选 `asrs_layout`：`column_reverse`、`row_reverse`、`depth_reverse` 为布尔值，控制货格在货架局部坐标内的显示方向；`offsets` 以 `排,列,层,深` 为键，值为 `[x,y,z]` 米制局部偏移，单轴范围为 −10～10 米，最多 200 项，坐标必须落在已关联的立库范围内。缺省为不反向、无偏移。显示位置修改不改变 WMS 库位身份、状态或坐标字段；该配置随画布草稿保存，生成新版本并发布后生效，不要求经纬度。复制组件或保存模板时清除特殊库位偏移。

`GET /api/v1/wms/asrs/canvas-mapping/?library=<库身份>` 只读检查当前启用的立库与 WMS 库位：响应根字段 `library`、`revision`、`expected`、`matched`、`missing`、`duplicates`、`outside`、`code_mismatch`、`examples`、`example_limit`。按库身份和排、列、层、深匹配，重复坐标不计为匹配；编码不一致单独计数。不存在的坐标不绑定库位；每类差异样本最多 20 条。预计格口数超过 20,000 时返回 400，不创建或删除数据。

`GET /api/v1/wms/asrs/grid/` 的 `cells[].code` 对已建档格口返回 WMS 的实际编码；未建档格口返回按立库前缀生成的预期编码，`location_id` 为空。仓库大屏仅在立库快照与当前结构一致且坐标无重复时叠加货格；位置是未按现场校准的示意。

`GET /api/v1/wms/asrs/canvas-style/` 返回 `rack_revision`，与网格响应 `library.rack_revision` 一致，为当前立库参数版本。视图轮询发现版本改变时重新读取网格；样式变化则按已发布版本更新。两个仓库视图在前台按 10 秒间隔读取 WMS 网格状态；3D 参数编辑和预览期间暂停状态自动刷新。状态更新保留当前视图位置及可识别的选中库位。

有效的 `canvas_style` 包含 `asrs_layout`，与已发布画布节点的方向和特殊库位局部偏移一致；旧版本缺省方向不反向、无偏移。坐标键始终为原 WMS 排、列、层、深，显示调整不改变身份。布局结构无效或不匹配时不得应用，并由 `structure_mismatch` 提示重新发布。

独立立库 3D 视图按上述方向和局部偏移放置单格；库位网格按方向重排单格，保留原库位编号及命中关系。网格是分层示意图，不表现米制偏移，特殊位置应在 3D 查看。

`GET /api/v1/wms/asrs/grid/?library=<库身份>` 的 `library.canvas_style` 与 `GET /api/v1/wms/asrs/canvas-style/?library=<库身份>` 的 `canvas_style` 相同，均为 null 或对象：`version_id`、`version_no`、`node_id`、`color`、`beam_color`、`beam_thickness`、`structure_mismatch`、`ambiguous`。配置只来自当前发布到仓库大屏、且调用者可访问的场景版本；未发布草稿不生效。`structure_mismatch` 为真时视图不应用样式，并提示重新载入参数及发布。库位结构和库存状态继续由 WMS 提供。同一立库有多个匹配组件时返回 `ambiguous: true`、`structure_mismatch: true`，不返回颜色、节点或粗细，视图提示并回退。

两个仓库视图首次加载及每 10 秒读取展示配置：库位网格使用 `color` 绘制格口边框，立库 3D 的框架与 2.5D 网线使用 `beam_color`；占用、锁定等状态颜色不变。立库 3D 在有效发布配置下使用 `beam_thickness` 绘制框架线段的实体粗细；2D 网格和 2.5D 线框不表示实际横梁截面。位置、旋转、缩放及其他画布组件不由该接口同步。立库 3D 编辑参数时暂停样式轮询。

画布和发布版本保存参数快照；库位状态通过库身份读取 WMS 实时数据，结构不一致时提示重新发布。

画布组件可保存 `asrs_rack_id`，指向启用的立库参数；组件的几何参数为选择时的画布副本，参数修改后需重新载入。复制或保存模板时清除该引用。

生成画布版本时，对关联立库校验载入时的配置版本；版本不一致时拒绝生成并要求重新载入。成功生成后，立库参数快照保存在该模型版本的转换任务中。

模型版本响应增加 `asrs_snapshots`：对象按画布节点 ID 索引，值为生成版本时固定的立库参数快照；没有参数化立库时为空对象。该字段不包含库存或实时状态。

参数化立库节点可选 `asrs_style`：`beam_color` 为 #RRGGBB，`beam_thickness` 为 0.03～0.4 米。缺省沿用原横梁样式；样式随画布版本生成，不修改 WMS 库位。

已发布模型中的立库节点可通过 `asrs_snapshots` 的节点标识定位立库；展示侧读取 WMS 立库网格统计，并在几何参数不一致时标记差异。立库详情页面支持 `?library=` 选择现有库，参数不合法时回到默认库。

立库创建接口 `POST /api/v1/wms/asrs/racks/` 接受自定义库身份：1～16 位小写英文字母、数字或下划线，首位为字母；身份创建后不可修改，与库位字段同长度。原有身份继续有效；新立库仍归当前系统的立库仓。
# 格口存在性配置

规则网格的物理缺口使用 `[排, 列, 层, 深]` 四个正整数表示。缺口属于立库结构，与库位锁定和库存状态分开；空列表表示规则网格全部存在。应用结构前必须预览并检查库存、任务及受保护单据；草稿不直接修改 WMS 数据。

接口 `GET /api/v1/wms/asrs/racks/<id>/slot-layout/` 返回 `revision` 和 `excluded_slots`；`POST` 接受 `revision`、`excluded_slots` 和 `action`（`preview` 或 `apply`）。预览不写入；应用需立库写权限、匹配版本，并原子检查和调整库位。部署开关关闭时接口不可用。

画布参数化立库节点可选 `excluded_slots`，格式同上；它是草稿，必须关联立库并在当前立库参数范围内。保存画布不改变正式格口配置；复制为模板时移除。

启用格口结构功能时，立库网格响应的格口状态新增 `absent`，表示物理不存在；`unregistered` 仍表示物理存在但未建档。统计新增 `absent` 数量；`total` 仍是规则网格的格口总数。若缺口坐标仍有库位记录，保留真实业务状态并附 `layout_conflict: true`，不能掩盖库存。

启用格口结构功能后，生成场景版本时必须确认画布缺口与已应用立库结构一致；不一致时拒绝生成并提示先应用。旧画布没有缺口字段时使用当前已应用结构。版本的立库快照固定 `excluded_slots`，供发布后的视图核对。

仓库视图读取发布样式时同时比较缺口快照与当前已应用结构；不同则返回 `structure_mismatch`，提醒重新发布。历史版本未记录缺口时按空列表比较。

立库格口匹配中的 `expected` 只统计物理存在的格口；缺口中仍有库位记录时按参数外库位报告。单格解析对不存在的位置返回 `absent`，如果仍有库位记录则返回 `conflict`。

修改立库尺寸时，若已应用的缺口坐标超出新范围，参数保存必须拒绝并提示先调整缺口，避免后续网格读取失效。

启用格口结构功能后，立库参数接口的 `slot_count` 为扣除不存在格口后的物理库位数，`diff` 与该数对比；`grid_slot_count` 为规则网格的总格数，`absent_count` 为不存在格口数。

损坏状态（开发中）与物理缺口分开记录：标记损坏须保留真实库位及库存并将库位锁定；清除损坏后锁定仍保留，由有权限的人员另行解除，避免误放行。
启用损坏功能后，库位维护接口不得在损坏未清除时解除锁定；入库服务即使遇到被外部错误解除锁定的数据，也必须拒绝损坏库位的入库。
开发中的 `POST /api/v1/wms/asrs/racks/<id>/slot-damage/` 接受 `row`、`col`、`layer`、`depth`、`damaged`（布尔）及可选 `reason`；只能作用于匹配到的真实库位，需要立库配置写权限。格口不存在、未建档或映射冲突时拒绝操作。
`POST /api/v1/wms/asrs/racks/<id>/slot-lock/` 接受同样的坐标及布尔值 `locked`；损坏未清除时不得解除锁定。锁定状态修改即时作用于真实库位，不更改库存。
启用损坏功能时，立库网格对损坏库位返回 `state: damaged`、`damage_reason`，统计新增 `damaged`；该状态优先于锁定和库存显示，库存数量及物料信息仍保留。


本轮 v1.11：格口存在性与损坏功能已在 8000 开发环境启用；该能力仍受部署开关控制。位置模拟来源在大屏显示标识，WCS 位置来源和 IoT 模拟器不会自动关联。

本轮 v1.12：外观配置下沉到库级（`AsrsRackAppearance`），`canvas_style` 新增 `source` 字段并优先读库配置；旧发布版本路径保留为兼容层，两页仍按其原有字段消费。新增 `grid?summary=1` 与 `?preview=1` 界面态。字段到画面的完整映射（哪些参数在 2D/3D 生效、哪些只存不画）见 `docs/asrs_render_matrix.md`，那份文档不是契约。

本轮 v1.13：库区划分 `zones` 与格口米制比例（`bay_width / row_depth / layer_height / aisle_width`）进入契约；`grid` 的 `library` 从此是"画法参数"的唯一来源，2D/3D 不再各写一套节距。新增与编辑拆成两项权限（`add_asrsrackconfig` / `change_asrsrackconfig`），`can_add` 与 `can_edit` 并列出参，前端按它隐藏按钮。两个仓库视图各提供三个入口（新增仓库 / 编辑模板或模板属性 / 编辑参数），参数表单两页共用一份。
