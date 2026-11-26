# 数字孪生的极简架构（对齐 Django + unfold 的哲学）

> 2026-10-31。问题：整个系统选了 Django + unfold 就不再延伸，数字孪生能不能也这样？
> 答：能，而且现在就该收敛。本文给实测现状、三档方案、以及"砍什么、留什么"。

## 0. 一页结论

| | 现状 | 极简版（推荐 L1） |
|---|---|---|
| 数据表 | **15 张**（其中 **5 张 0 行**、发布链 0 条） | **1 张**（场景 JSON）+ 复用 `mdm` 空间主数据 |
| 渲染栈 | **5 套**（Canvas2D / three.js / OpenLayers / X6 / 手写 SVG） | **1 套 + 1 个特例**（Canvas 2.5D；立库 3D 专屏） |
| 前端 vendor | 4.5 MB（three 1.9 + OL 1.1 + x6 0.5 + echarts 1.0） | 2.9 MB（three 只读 GLB + echarts） |
| 第三方库 | 4 个渲染库 + trimesh/Pillow/shapely/mapbox_earcut | 2 个（three 只读、echarts） |
| 核心能力 | 有，但分散在 5 套里 | 有，全在 1 套里 |

**极简版的判断标准只有一条**：这份代码是"配置工厂的布局与数据"，还是"展示工厂长什么样"？
前者必须能编辑、能绑定、能存一份文件；后者只需要读。**凡是两者之外的，都是延伸。**

## 1. 实测现状

### 1.1 五套渲染（按用途，不按文件）

| 栈 | 主要文件（体积） | 现在干什么 | 编辑态？ |
|---|---|---|---|
| **Canvas 2D 等轴测** | `twin_site.js` 37K（纯投影数学）、`twin.js` 138K、`twin_zone.js` 26K | 厂区/楼层/车间平面 2.5D 大屏 | ❌ 只读 |
| **Canvas 2D 立库** | `asrs_model.js` 439 行 + `asrs_params.js` 338 行 | 仓库大屏的货架排/巷道（2.5D 备胎） | ❌ |
| **three.js** | `ws_twin3d.js` 115K（立库 3D 逐格）、`scene_editor.js` 70K + 6 个协作文件（画布建模编辑器） | 立库 3D + 3D 场景编辑器 | ✅（3D） |
| **OpenLayers** | `scene_gis_map.js` 15K + `shared` 9K + `editor` 14K + `runtime` 6K + `three` 3K | 平面矢量编辑：画点线面、拖拽缩放、CAD 图纸当底图对齐、图层管理、标定 | ✅（平面） |
| **X6** | `scene_process.js` 131K | 工艺组态图（工序节点 + 泳道 + 箭头）编辑器 | ✅ |
| **手写 SVG** | `twin_topology.js` 53K | 大屏上的工艺拓扑只读视图 | ❌ |

> ⚠ 这几个 GIS/3D 文件是**单行密集写法**：`scene_gis_map.js` 只有 47 行却有 15K，
> 等效 700+ 行。行数不可读、diff 不可读、review 做不了 —— 这本身是技术债，
> 与"架构重不重"是两件事，但一起决定了"以后谁都不敢动"。

### 1.2 15 张表，5 张是空的

```
TwinModelAsset 153 / TwinAssetVersion 71 / TwinAssetComponent 3297 / TwinLightweightJob 71   ← 3D 模型资产与轻量化
TwinScene 1 / TwinSceneDraft 96 / TwinSceneDraftReference 26 / TwinMapImage 5 / TwinAssetNode 340
TwinComponentBinding 19                                                                    ← 数据绑定只用了 19 条
TwinScreenScene 2
TwinSceneRelease 0 / TwinSceneReleaseVersion 0 / TwinSceneComposition 0 / TwinDevicePlacement 0 / TwinGenerationJob 0
```

**发布链（Release / ReleaseVersion）0 条数据**，"组合""设备布点""AI 生成"三张表也是空的——
说明最复杂的那几条链**没有真实使用**，是"设计出来但没被用上的容量"。

## 2. 每套到底能实现什么（判据）

**Canvas 2D（等轴测 2.5D）**
- 能：任意自绘图元（三面体/货架/输送线）、几千图元流畅、像素级控制、无依赖、导出图片
- 不能：内建交互（拖拽/选中/手柄全要自己写）、文字无障碍差、无法直接复用 HTML 控件
- 判据：需要"画得自由 + 性能 + 零依赖"，且接受自己做交互

**three.js**
- 能：真 3D（透视/光照/材质/动画/相机漫游）、加载 GLB、GPU 实例化大批同构体
- 不能：不是编辑器（手柄/拖拽仍要自己写）、集显 1366 屏有硬上限（实测 24 个元素 ≈800 draws/帧）、必须配 CAD→GLB 管线
- 判据：**必须**要真实立体感或**必须**用 CAD/BIM 模型时才用；只做平面布局是杀鸡用牛刀

**OpenLayers**
- 能：自定义米制投影、矢量图层（顺序/显隐/透明度）、Draw/Modify/Translate/Snap 交互现成、底图仿射配准、比例尺
- 不能：等轴测（它是平面投影）、3D、大屏展示（DOM+Canvas 混合、样式系统重）
- 判据：要"底图对齐 + 矢量编辑 + 图层"，且**坐标是平面**（我们正是工程米制 + CAD 图纸）

**X6**
- 能：节点+边图（流程图/拓扑/泳道）、拖入面板、对齐线、撤销、导出 JSON、只读模式
- 不能：空间布局（无等轴测、无真实尺寸、无边=无约束）、大量同构图元
- 判据：图表达的是**关系**（工序先后）而不是**空间**时用

**手写 SVG**
- 能：只读、缩放不失真、文字可选中可读屏、DOM 可点、零依赖
- 不能：图元上千会卡（DOM 节点数）、没有任何编辑能力
- 判据：只读 + 中等规模 + 要无障碍

## 3. 极简版设计（L1）

### 3.1 数据：1 张表

```python
class TwinScene(TimestampMixin, OperatorMixin):
    name = CharField(max_length=64, unique=True)
    document = JSONField(default=dict)          # 工厂整体模型文件（唯一真相）
    published_document = JSONField(default=dict)  # 发布快照（只读大屏读它）
    published_at = DateTimeField(null=True)
```

`document` 结构（一份文件说清一切）：

```json
{"levels":[{"id":"L1","name":"一层","plan_image":"..."}],
 "items":[{"id":"m12","kind":"machine","machine":12,
           "cx":1200,"cy":800,"w":600,"d":400,"rot":0,
           "binding":{"datapoint":45,"prop":"status"}}]}
```

- **空间主数据仍然在 `mdm`**（Building/FloorLevel/SpaceZone/Machine），不复制；
  `items[].machine` 是引用，`cx/cy/w/d` 是"摆在哪"（布局），两者分离。
- 数据绑定**写进 JSON**（`binding`），不另建表 —— 绑定是"图元的属性"，不是独立实体。
- 15 张表 → **1 张**；`mdm` 四张表复用。

### 3.2 渲染：1 套，编辑与展示同源

- **一个投影**（`twin_site.js` 的 `project/toScreen` + 新增 `unproject` 约 30 行）
- **一个画布**：只读模式 = 现在的大屏；编辑模式 = 多一层交互（选中/拖拽/手柄/属性面板）
- 新增约 **500 行**（拖拽 80 + 命中 60 + 手柄 100 + 属性面板 150 + 保存/校验 110）
- **不引任何编辑器库**：X6/OpenLayers/Meta2d 各自都会带来"第二套渲染 + 第二套坐标"

### 3.3 大屏：同一函数的只读调用

`render(ctx, doc, {editable:false})` —— 大屏与编辑看到的是同一份渲染，
不存在"编辑时好看、投屏跑偏"。

### 3.4 入口：不新增框架

- 场景/发布的增删改：**Django admin（unfold）** 管元数据（名称、发布状态）
- 布局编辑：SPA 里一个页面（画布 + 右侧属性面板），复用现有 `app.js` 的模态/表格/提示
- 不新增前端框架、不新增构建链

## 4. 三档方案

| | L0 只读 | **L1 极简（推荐）** | L2 现状 |
|---|---|---|---|
| 表 | 0 新表（纯 mdm） | 1 | 15 |
| 渲染栈 | 1（Canvas 2.5D） | 1 + 立库 3D 特例 | 5 |
| 能改布局 | ❌ | ✅ | ✅（3D/GIS 两套编辑器） |
| 能绑数据 | ❌ | ✅（JSON 内） | ✅（19 条，几乎没用） |
| 能发布 | ❌ | ✅（一份快照） | ✅（但 0 条数据） |
| 工艺组态图 | ❌ | ❌（需另定） | ✅（X6 2443 行） |
| CAD 模型导入 | ❌ | ❌（GLB 直读可留） | ✅（转换管线 1100 行 + 4 个依赖） |
| 前端代码量 | ~3700 | **~4500** | 14,795 |
| 需要维护的"坐标系" | 1 | 1 | **4** |

## 5. 从现状到 L1 的动作（不重写，只收敛）

**保留**
- `twin_site.js`（投影）+ `twin.js`（绘制）→ 成为唯一渲染
- `mdm` 空间四表
- `ws_twin3d.js`（立库 3D 专屏，只读、单场景）→ **唯一特例**，理由：它是"实物外观展示"，不是"布局配置"
- ECharts

**退役（先从菜单/入口摘掉，稳定后再删代码）**
- OpenLayers 那一套（底图/点线面/标定）→ 若真要"按图纸布置"，用"上传底图 + 两点标定"自研约 100 行替代，不值得为它背 1.1 MB
- X6 组态图编辑器 → 需求另行确认（若要，就在 Canvas 2.5D 里画节点；不要，就删）
- 手写 SVG 拓扑 → 若要只读拓扑，直接用 Canvas 渲染同一份 JSON
- three.js 画布建模编辑器（`scene_editor.js` + 6 个协作文件，约 2600 行）→ 编辑能力迁移到 2.5D 编辑层

**退役的表**：`TwinSceneRelease*`、`TwinSceneComposition`、`TwinDevicePlacement`、`TwinGenerationJob`（全部 0 行）、
`TwinComponentBinding`（并入 JSON）、`TwinModelAsset/Version/Component/LightweightJob`（若不接 CAD）

## 6. 三条硬规则（防第六套）

1. **一个场景只有一个渲染 owner**。新页面先问"它属于空间 / 关系 / 图表 哪一层"，再选库；不允许"顺手引一个"。
2. **编辑与展示必须同源**。除立库 3D 这一个特例，任何"编辑器一套、大屏一套"的方案都要求共用同一份 JSON，并做像素级对齐校验。
3. **新库门槛**：本地 vendor（禁 CDN）+ 有 UMD 产物（无构建链）+ 写清"它替代谁的哪一块"，三条缺一不引。

## 7. 待拍板

1. **工艺组态图要不要保留？** 要 → 它是唯一允许的第二套交互；不要 → 一并退役。
2. **CAD/SKP 模型导入要不要？** 不要 → 3D 资产四张表 + 转换管线（1100 行 + 4 个依赖）全部退役，立库只读现成 GLB。
3. **立库 3D 是否保留为特例？** 建议保留（已交付、只读、单场景）。

三条定完，我就按 L1 出实施清单（含删表迁移与入口摘除顺序）。
