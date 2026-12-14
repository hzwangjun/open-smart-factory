/* =====================================================================
   组态图「拓扑」只读视图 —— 数字孪生大屏的第二种看法
   ---------------------------------------------------------------------
   这一屏只回答一个问题：
     「这条工艺路线按什么顺序流过哪些工序 / 机台池，谁分派给谁」
   它**不回答位置** —— 位置是厂区 2.5D 与车间平面图的事。
   所以这张图的坐标是**像素示意图**（`unit: px`），不做任何米制换算：
   `document.process` 里没有米制、没有校准矩阵（见 twin/process.py 文件头）。
   把像素当米去摆 3D 里，一张 200 像素宽的方框会变成 200 米宽的板子。

   ## 渲染方案：为什么手写 SVG，不引 X6
   需求画像：**只读** —— 没有拖拽、没有右键菜单、没有保存按钮，
   图元量级 ≤ 200 节点 / ≤ 400 连线，要自适应宽度，要能被验收脚本
   用 `querySelector` 数出来。

     · X6（不用）：`static/vendor/x6/x6.min.js` 是 UMD，编辑器（scene_process.js）
       用它是因为「要拖、要命中检测、要避让路由」。只读场景为这些能力付 200KB+
       的加载与第二套渲染配置，收益是 0；而且 X6 的 DOM 结构随版本变，
       断言要跟着它改。
     · Canvas 2D（不用）：文字在 canvas 里读屏读不到、缩放随 DPR 抖，
       也没法用 textContent 断言 —— 而这张图的全部信息就是**字**。
     · Three.js（不用）：这张图没有第三维。3D 里的中文要贴图/精灵，
       10 个节点就糊成一片；2.5D 只用在厂区/车间级（要体量感）。
     · 手写 SVG（选用）：矩形 + 文字 + 折线箭头，正好是 SVG 的最小表达；
       `viewBox` + `preserveAspectRatio` 让整图自适应是免费能力；
       每个节点是一个 `<g>`，验收脚本能直接数。

   ⚠ 这一条是**设计**，不是"还没做"：大屏是观众看的，
   「工序 / 机台」是主数据，只能在「工艺路线」页改。
   所以本模块里**没有**任何 mousedown / contextmenu / 保存动作，
   连缩放都只提供"整图自适应"一种 —— 能拖的东西会让人以为能改。

   ## audience（观众可见）与 visible（编辑态显隐）的分工
   `process.layers[]` 上有两个开关，长得像，含义完全不同：

     · `visible`  —— **编辑态显隐**。人在画布建模时随手关掉一层图个清静。
     · `audience` —— **观众可见**。发布出去的这屏，观众能不能看到这一层。

   大屏**只看 audience**。为什么：编辑时随手关掉一层，观众那屏就凭空
   少了一整块，而没有任何人改过"观众设置" —— 现场只会说"图缺了"，
   查三天也查不到是谁关的。`visible` 在大屏上不生效，
   `scene_gis_runtime.js` 里那处「显示图层」面板同样按这条改过。

   两个必须说明的边界：
     ① 元素 `layer_id` 指向**不存在的图层**时 → **当作可见**。
        按图层过滤会把它从每一层里都滤掉，"东西存进去了但看不见"是最难排查的一类；
        所以这里当作可见，并在角上记一行"N 个元素的图层不存在"。
     ② `layer_id` 为空 → 当作可见（它只是没挂层，不是被隐藏）。

   ## 空态与降级（都是真实路径，不是"以后再说"）
     · 没有 `process` / `nodes` 为空 → 给一句**能照着做**的话（见 EMPTY_TEXT）。
     · 某条路线被 audience 全滤掉 → 清单项标灰 + 写明原因，不静默消失。
     · 坐标 NaN / 超 ±100000 像素 → 跳过该元素 + 角上记"已跳过 N 个"，绝不整图白屏。

   ## 数据来源
   `GET /api/v1/twin/screens/twin/` 的 `data.version.scene_document.process`。
   与 3D 场景**同一个接口、同一个版本**（不另开"只给拓扑用"的接口 ——
   那样两处口径迟早不一致）。响应里 `scene_document` 已被
   `twin/gis.py::public_document()` 剥掉了组件 `binding`（敏感绑定不外发），
   我们只用 `process`，与 `nodes` / `gis` 无关。

   ## 契约裁定：车间名**不进文档**，只存 code + 查字典（2026-10-29，team-lead 裁定）
   有人问过"要不要把中文名存进 `process`（加 `NODE_KEYS.label`，或把 `lanes` 落库）"。
   结论是**不**，理由是"一个字段只承载一件事"：

     · `workshop` 承载**归属**，是枚举 code（`common/enums.py::Workshop`）。
     · 中文名承载**文案**，属于字典，唯一来源就是那个枚举（经 `/api/v1/mdm/choices`
       下发，字典优先、后端改了显示名前端不用发版）。
     · 把文案抄进每份已发布文档 = 同一事实存两份：改一次车间名要迁移所有历史文档，
       没迁移的那些会**永远显示旧名**。这种错最难查 —— 文档里看着"对"，只是过时了。

   ⚠ 别拿 `nodes[].label` 来类推：那个字段**存了中文工序名**，因为
   **工序名是路线级主数据**（每条路线可以不同、会被工艺改），与全局枚举标签性质不同。
   同理，`lanes[].label`（生成接口响应里的"制布车间"）**不落库**
   （`scene_process.js::serialize()` 只存 `elements`），从 `document.process` 里读
   它永远是 `undefined` —— 别为了"用上 label"去想办法把它塞进文档。
   谁需要中文名（大屏 / 打印 / 导出 / 第三方），谁去查字典。

   ## 泳道带留白的两个消费者（改之前先读）
   本模块按**邻居间距**算 pad（`clamp(⌊gap/2⌋, 2, 16)`）；编辑器那边是
   "固定 pad 12 + 中缝切分"。两套算法完全不同，但当前**收敛到同一个视觉边距**：
   节距 152、内容高 144 → 间隙 8 → 两边都是 4px。
   这是**并列而非共用**，所以它是潜在的分叉点：哪天有人把编辑器的 `LANE_PAD_Y`
   改成 20，编辑器视觉边距会变、这里不变。改任何一边时，两边都要看一眼。
   ===================================================================== */

/** 坐标上限（像素）：与 `twin/process.py` 的 `COORD_LIMIT` 同一口径。
 *  前端这份是**兜底**：后端已经拦过，但历史文档可能早于校验上线，
 *  一次 `Infinity` 就能让 `viewBox` 变成 `0 0 Infinity Infinity`，整屏白。
 */
export const COORD_LIMIT = 100000;

/** 大屏场景接口。允许用 `data-topology-endpoint` 覆盖（换 target 时不用改代码）。 */
const SCREEN_ENDPOINT = '/api/v1/twin/screens/twin/';

/** 车间码 → 中文名。`process` 里存的 `workshop` 是**代码**（fabric / print / bag），
 *  而现场认「制布车间」不认 `fabric`。中文名只能从枚举字典拿：
 *  · 为什么不写死一张表：`common/enums.py::Workshop` 是唯一真相，
 *    业务方在字典里改显示名（比如把"印刷车间"改成"凹印车间"，2026-10-19 真改过）
 *    时，写死的表会**静默过期**，大屏上还叫旧名字。
 *  · 为什么不从 process 里带：`lanes[].label` 只在生成响应里有，不落库
 *    （见 team-lead 的说明 + twin/process.py 的白名单，没有 label 字段）。
 *    「车间名不进文档、只存 code + 查字典」是 2026-10-29 的契约裁定，
 *    理由见文件头「契约裁定」那一节。
 *  拿不到就回落到代码 —— 宁可显示 `fabric`，也不要显示空白。 */
const CHOICES_ENDPOINT = '/api/v1/mdm/choices';

/** 上次看的是哪条路线。存 localStorage 是**显示偏好**，不吃权限。
 *  墙屏刷新后回到同一张图，值班的人不用每次重新点。 */
const LAST_ROUTE_KEY = 'mesTwinTopologyRoute';

/** 接口结果缓存时长。大屏 24 小时挂着，每次开关都拉一遍整份 scene_document
 *  （含 3D 节点）不划算；但也不能永久缓存 —— 重新发布后要能自己更新。 */
const CACHE_MS = 60 * 1000;

const LANE_PAD = 16;    // 泳道带上下留白（与节点同单位：像素）
const LANE_LABEL_GAP = 18;  // 两条车间名之间至少错开的距离（13px 字 + 行距）
const NODE_PAD = 7;     // 节点内文字左右留白
const FONT_MIN = 11;    // 矢量坐标下的字号下限（px）。再小就该"整图放大"而不是压字
const FONT_MAX = 18;
const VIEW_IDS = ['stage', 'siteView', 'siteCrumb', 'tray'];   // 打开拓扑时要让位的四个视图

const EMPTY_TEXT =
  '还没有发布组态图。到 画布建模 → 组态 页签生成并保存后，这里才会出现';
const SVG_NS = 'http://www.w3.org/2000/svg';

/* =====================================================================
   一、纯函数层（不碰 DOM，可被 node 直接 import 做断言）
   ===================================================================== */

/** 图层表：id → layer。id 统一成字符串，避免 `1` 与 `"1"` 对不上。 */
export function layersById(process) {
  const map = new Map();
  const layers = (process && Array.isArray(process.layers)) ? process.layers : [];
  for (const layer of layers) {
    if (layer && layer.id != null) map.set(String(layer.id), layer);
  }
  return map;
}

/**
 * 观众可见判据 —— 大屏唯一判据（说明见文件头）。
 * 返回 `{visible, orphan}`：`orphan` 表示"挂着一个不存在的图层"，
 * 它**仍然可见**，但要被记下来提示人修数据。
 */
export function audienceVisible(layers, layerId) {
  if (layerId == null || layerId === '') return {visible: true, orphan: false};
  const layer = layers.get(String(layerId));
  if (!layer) return {visible: true, orphan: true};
  return {visible: layer.audience !== false, orphan: false};
}

function isFiniteNumber(value) {
  return typeof value === 'number' && Number.isFinite(value);
}

/**
 * 坐标可用性。**只判坐标与尺寸**，不判业务字段：
 * 一个没填车间的节点照样要画出来（漏车间是数据问题，不是渲染问题）。
 */
export function coordStatus(node) {
  if (!node) return {ok: false, reason: 'empty'};
  if (!isFiniteNumber(node.x) || !isFiniteNumber(node.y)) return {ok: false, reason: 'nan'};
  if (Math.abs(node.x) > COORD_LIMIT || Math.abs(node.y) > COORD_LIMIT) {
    return {ok: false, reason: 'range'};
  }
  return {ok: true};
}

/** 缺 w/h 时给默认尺寸：0 宽高会让节点"存在但看不见"，那是最坏的一种空。
 *  返回 `{w, h, assumed}`，`assumed` 为真时要在提示里说一句（不静默补值）。 */
export function nodeSize(node) {
  const hasW = isFiniteNumber(node && node.w) && node.w > 0;
  const hasH = isFiniteNumber(node && node.h) && node.h > 0;
  return {w: hasW ? node.w : 150, h: hasH ? node.h : 54, assumed: !hasW || !hasH};
}

/**
 * 按 `diagram_id` 分组成「路线」。
 *
 * ⚠ 一个 `document` 里可以**并存多条路线的组态图**（同一张画布上生成过两次）。
 * 不分组的结果是两条路线的节点叠在一起 —— 看起来像"图乱了"，
 * 实际上是两份数据被画到了一张纸上。
 *
 * `lanes`（泳道）**不在 document 里**：它是生成接口的响应字段，不落库。
 * 所以泳道带只能由元素的 `workshop` + `y` 归并出来（见 buildLanes）。
 */
export function collectRoutes(process) {
  const layers = layersById(process);
  const allNodes = (process && process.elements && Array.isArray(process.elements.nodes))
    ? process.elements.nodes : [];
  const allEdges = (process && process.elements && Array.isArray(process.elements.edges))
    ? process.elements.edges : [];

  const groups = new Map();
  const group = (id) => {
    const key = (id == null ? '' : String(id));
    if (!groups.has(key)) {
      groups.set(key, {
        id: key, nodes: [], edges: [], raw: 0,
        hiddenByAudience: 0, orphanLayers: 0, badCoords: 0, assumedSize: 0,
        danglingEdges: 0, hiddenEndEdges: 0, hiddenNodeIds: new Set(), drawn: new Set(),
        dead: false, emptyReason: null,
      });
    }
    return groups.get(key);
  };

  const nodeById = new Map();
  for (const node of allNodes) {
    if (!node || typeof node !== 'object') continue;
    const route = group(node.diagram_id);
    route.raw += 1;
    nodeById.set(String(node.id), node);

    const status = coordStatus(node);
    if (!status.ok) { route.badCoords += 1; continue; }

    const aud = audienceVisible(layers, node.layer_id);
    if (aud.orphan) route.orphanLayers += 1;
    if (!aud.visible) {
      route.hiddenByAudience += 1;
      route.hiddenNodeIds.add(String(node.id));
      continue;
    }

    const size = nodeSize(node);
    if (size.assumed) route.assumedSize += 1;
    route.drawn.add(String(node.id));
    route.nodes.push({
      id: String(node.id), type: node.type || 'step', label: node.label || '',
      x: node.x, y: node.y, w: size.w, h: size.h,
      // Generated links have a named canvas scope, independent of MES workshop codes.
      workshop: (node.workshop || '').trim() ||
        (node.src === 'manual' && String(node.id).startsWith('canvas:') ? route.id : ''), seq: node.seq,
      machineCount: isFiniteNumber(node.machine_count) ? node.machine_count : null,
      machines: Array.isArray(node.machines) ? node.machines : null,
    });
  }

  for (const edge of allEdges) {
    if (!edge || typeof edge !== 'object') continue;
    /* 边的归属：优先它自己的 diagram_id；没写就跟着源节点走；
       两样都没有才落进"未标路线"组。写在这里是为了让下面这条注释有处可归：
       边没有 diagram_id 时如果一律丢掉，图上会出现"工序都在、箭头全没"的图。 */
    let routeId = edge.diagram_id;
    if (routeId == null || routeId === '') {
      const source = nodeById.get(String(edge.source));
      const target = nodeById.get(String(edge.target));
      routeId = (source && source.diagram_id) || (target && target.diagram_id) || '';
    }
    const route = group(routeId);

    const aud = audienceVisible(layers, edge.layer_id);
    if (aud.orphan) route.orphanLayers += 1;
    if (!aud.visible) { route.hiddenByAudience += 1; continue; }

    /* 端点画不出来时分两种，因为**修法完全不同**：
       · 端点确实不在这张图里       → 数据坏了（danglingEdges）
       · 端点被观众设置隐藏了       → 配置事（hiddenEndEdges），改 audience 就好
       混成一类的话，人会去查数据，而真正的原因在图层开关上。 */
    if (!route.drawn.has(String(edge.source)) || !route.drawn.has(String(edge.target))) {
      const hiddenSource = route.hiddenNodeIds.has(String(edge.source));
      const hiddenTarget = route.hiddenNodeIds.has(String(edge.target));
      if (hiddenSource || hiddenTarget) route.hiddenEndEdges += 1;
      else route.danglingEdges += 1;
      continue;
    }

    route.edges.push({
      id: String(edge.id), type: edge.type === 'assign' ? 'assign' : 'material',
      source: String(edge.source), target: String(edge.target),
    });
  }

  const routes = [...groups.values()].map((route) => {
    route.lanes = buildLanes(route.nodes);
    route.laneIssues = laneIssues(route.nodes, route.lanes);
    /* 「画不出来」必须能解释，而且三种原因**不能共用一句话**：
       全被观众隐藏 → 去改图层开关；坐标异常 → 去建模页重新生成；
       什么都没 → 生成出来是空的。它们都是"清单里还剩一条路线，点开是空的"，
       但人要去的地方完全不同。 */
    route.dead = route.nodes.length === 0;
    if (!route.dead) route.emptyReason = null;
    else if (route.hiddenByAudience > 0 && route.badCoords === 0) route.emptyReason = 'audience';
    else if (route.badCoords > 0) route.emptyReason = 'coords';
    else route.emptyReason = 'none';
    // 中间状态不外泄：Set 序列化会变成 {}，让人以为"这里本来就没东西"
    delete route.hiddenNodeIds;
    delete route.drawn;
    return route;
  });

  routes.sort((a, b) => (a.id || '\uffff').localeCompare(b.id || '\uffff'));
  return {routes, totalNodes: allNodes.length, totalEdges: allEdges.length};
}

/**
 * 泳道带：按 `workshop` 归并，`y` 取该车间所有节点的最小值。
 * 带高 = `max(y+h) - min(y) + 2*LANE_PAD`，上下各留 LANE_PAD。
 * 车间名为空 → 「未分车间」（不是留白：留白看起来像渲染漏了）。
 */
export function buildLanes(nodes) {
  const groups = new Map();
  for (const node of nodes) {
    const key = node.workshop || '未分车间';
    if (!groups.has(key)) groups.set(key, {key, name: key, hasWorkshop: !!node.workshop, nodes: []});
    groups.get(key).nodes.push(node);
  }
  /* 第一遍：只算**内容**的上下边（minY / maxY），先不管留白。
     判断"重叠"必须用内容，不能用画出来的带 —— 见 laneIssues 的注释。 */
  const lanes = [...groups.values()].map((lane) => {
    const top = Math.min(...lane.nodes.map((n) => n.y));
    const bottom = Math.max(...lane.nodes.map((n) => n.y + n.h));
    return {
      key: lane.key, name: lane.name, hasWorkshop: lane.hasWorkshop,
      minY: top, maxY: bottom, count: lane.nodes.length,
    };
  });
  // 带要按内容上边排序后再算留白：反着排会让留白分配错人
  lanes.sort((a, b) => (a.minY - b.minY) || String(a.name).localeCompare(String(b.name)));

  /* 第二遍：留白**跟着邻居间距走**，最多 LANE_PAD，至少 2。
     为什么不能写死 16px：生成端的泳道节距是 152，而带池的泳道内容底边到 144 ——
     只剩 8px 呼吸。上下各留 16 会让相邻两条带叠 24px，于是
      ① 半透明带叠在一起，看着像"这一带被选中"；
      ② 我的重叠告警会把**健康的数据**报成"重叠 2 处"（真实踩到：route 9）。
     实测结论：留白取间距的一半，带之间正好相切，永远不叠。

     ⚠ 编辑器那边（scene_process.js）对同一件事用的是**另一套算法**：
       固定 pad 12 + 中缝切分，切完的实际边距 = (节距 − 内容)/2 = 4px。
       现在两边视觉边距**恰好相同（4px）**，但那是"两套实现收敛到同一语义"，
       不是共用一份代码 —— 谁改编辑器的 LANE_PAD_Y，这里不会跟着变。
       （见文件头「泳道带留白的两个消费者」。） */
  for (let i = 0; i < lanes.length; i += 1) {
    const gapUp = i > 0 ? lanes[i].minY - lanes[i - 1].maxY : Infinity;
    const gapDown = i < lanes.length - 1 ? lanes[i + 1].minY - lanes[i].maxY : Infinity;
    const gap = Math.min(gapUp, gapDown);
    const pad = Number.isFinite(gap)
      ? Math.max(2, Math.min(LANE_PAD, Math.floor(gap / 2)))
      : LANE_PAD;
    lanes[i].pad = pad;
    lanes[i].top = lanes[i].minY - pad;
    lanes[i].height = (lanes[i].maxY - lanes[i].minY) + pad * 2;
  }
  return lanes;
}

/**
 * 分带的两种问题，都要**说出来**（这类问题不报错、只让图看着怪）：
 *   ① 有元素没填车间 → 它们挤在「未分车间」带里，看起来像"这些工序不属于任何车间"
 *   ② 两个车间的 y 区间交错 → 两条带重叠。只读视图不能重排数据，
 *      所以只能标出来让人回建模页把车间配对。
 *
 * ⚠ 判据是**内容区间**（minY/maxY），不是画出来的带（top/height）：
 * 带上的留白是渲染自己的选择，留白相碰不算数据重叠 ——
 * 用带判会把"内容间距 8px 的健康数据"报成重叠（route 9 实测就是这个假警报）。
 */
export function laneIssues(nodes, lanes) {
  const issues = [];
  const missing = nodes.filter((n) => !n.workshop).length;
  if (missing) issues.push({kind: 'no-workshop', count: missing});
  let overlaps = 0;
  for (let i = 1; i < lanes.length; i += 1) {
    if (lanes[i].minY < lanes[i - 1].maxY) overlaps += 1;
  }
  if (overlaps) issues.push({kind: 'lane-overlap', count: overlaps});
  return issues;
}

/**
 * 泳道要显示的车间名：**渲染层补的中文名优先**，退回代码。
 * 纯函数（`buildLanes`）只认 `workshop` 代码 —— 它不认识字典接口，
 * 也不该认识（否则 node 里断言它就得 mock 一个 HTTP 响应）。
 * 中文名在 `mountTopology` 取到字典后补到 `lane.display` 上。
 */
function displayName(lane) {
  return (lane && (lane.display || lane.name)) || '未分车间';
}

/**
 * 车间名的纵向位置：正常在带的中线上，但与上一条名字**至少错开 LANE_LABEL_GAP**。
 * 为什么要错开：几个车间的节点都在同一行 y 上时，它们的带完全重合，
 * 三行车间名会叠成一团糊字（实测截图上就是这样）。
 * 只读视图不能重排数据，所以只把**名字**错开；带的重叠本身留给提示行去说。
 * 这个函数被 `boundsOf` 与渲染各调用一次 —— 两边算法必须一致，
 * 否则最后一条名字会被 viewBox 裁掉（"字突然少一截"是最难查的一类）。
 */
export function laneLabelYs(lanes) {
  let last = -Infinity;
  return lanes.map((lane) => {
    const centered = lane.top + lane.height / 2 + 4.6;
    const y = Math.max(centered, last + LANE_LABEL_GAP);
    last = y;
    return y;
  });
}

/** 内容包围盒：所有节点 + 泳道带 + 外侧留白。`viewBox` 就是它。
 *
 *  左侧要单独留一条 `gutter` 给**车间名**：车间名如果写在带内部，
 *  就一定和带里第一个节点重叠（节点从带的最左边开始）—— 实测第一版就是这样，
 *  "未分车间 · 1 项" 被"品检"那个框压掉了半行字。
 *  只读视图不能挪节点，那就把名字挪到带外面，并把这条留白算进 viewBox。 */
export function boundsOf(nodes, lanes) {
  if (!nodes.length) return null;
  const xs = [], ys = [];
  for (const n of nodes) {
    xs.push(n.x, n.x + n.w);
    ys.push(n.y, n.y + n.h);
  }
  let minX = Math.min(...xs), maxX = Math.max(...xs);
  let minY = Math.min(...ys), maxY = Math.max(...ys);
  const safeLanes = lanes || [];
  if (safeLanes.length) {
    minY = Math.min(minY, Math.min(...safeLanes.map((l) => l.top)));
    maxY = Math.max(maxY, Math.max(...safeLanes.map((l) => l.top + l.height)));
  }
  const labelYs = laneLabelYs(safeLanes);
  // 名字可能被错开到带的下方，包围盒要跟着长，否则最后一条名字被裁
  if (labelYs.length) maxY = Math.max(maxY, Math.max(...labelYs) + 8);
  const margin = 24;
  /* gutter：最长那条车间名（含"· N 项"）按 13px 估宽，再留 16px 气口。
     估宽而不是量：这里还在算 viewBox，量文字要先插进 DOM（布局抖动）。 */
  /* 估宽用**显示名**（中文 1em/字，代码 0.55em/字）—— 用代码估会让中文名被挤出留白。 */
  const longest = safeLanes.reduce((max, lane) => Math.max(max, displayName(lane).length), 0);
  const gutter = Math.max(56, Math.round(longest * 13 * 0.78) + 16);
  return {
    x: minX - margin - gutter, y: minY - margin,
    w: (maxX - minX) + margin * 2 + gutter,
    h: Math.max(1, (maxY - minY) + margin * 2),
    gutter, labelYs,
  };
}

/**
 * 连线路径：正交三段折线（出 → 中 → 进）。
 * 为什么不用直线：直线会从别的节点身上穿过去，读者没法判断它连的是哪两个框。
 * 为什么不做完整避让：只读视图上千条线做避让是排版引擎的活，
 * 这里只要"起点终点看得清"。
 */
export function edgePath(a, b) {
  const acx = a.x + a.w / 2, acy = a.y + a.h / 2;
  const bcx = b.x + b.w / 2, bcy = b.y + b.h / 2;
  if (Math.abs(bcx - acx) >= Math.abs(bcy - acy)) {
    if (Math.abs(bcy - acy) < 1) {
      // 同一行：三段折线会退化成一条带重复点的线，直接画直线（少两个顶点）
      const x0 = bcx >= acx ? a.x + a.w : a.x;
      const x1 = bcx >= acx ? b.x : b.x + b.w;
      return `M${x0} ${acy} L${x1} ${bcy}`;
    }
    const rightward = bcx >= acx;
    const x0 = rightward ? a.x + a.w : a.x;
    const x1 = rightward ? b.x : b.x + b.w;
    const midX = (x0 + x1) / 2;
    return `M${x0} ${acy} L${midX} ${acy} L${midX} ${bcy} L${x1} ${bcy}`;
  }
  const downward = bcy >= acy;
  if (Math.abs(bcx - acx) < 1) {
    const y0 = downward ? a.y + a.h : a.y;
    const y1 = downward ? b.y : b.y + b.h;
    return `M${acx} ${y0} L${bcx} ${y1}`;
  }
  const y0 = downward ? a.y + a.h : a.y;
  const y1 = downward ? b.y : b.y + b.h;
  const midY = (y0 + y1) / 2;
  return `M${acx} ${y0} L${acx} ${midY} L${bcx} ${midY} L${bcx} ${y1}`;
}

/** 单字宽度估计：中文（含全角标点）≈ 1em，西文 ≈ 0.55em。
 *  用估计而不是 `getComputedTextLength()`：后者要先把文字插进 DOM 再量，
 *  200 个节点会触发 200 次强制同步布局（布局抖动），首屏直接掉到几百毫秒。 */
function charWidth(ch, fontSize) {
  return /[\u2e80-\u9fff\uff00-\uffef]/.test(ch) ? fontSize : fontSize * 0.55;
}

/** 按可用宽度截字，超出加省略号。宁可多裁一个字，也不让文字溢出方框 —— */
export function fitLabel(text, maxWidth, fontSize) {
  const source = String(text == null ? '' : text);
  if (!source) return '';
  if (maxWidth <= fontSize) return '';
  let width = 0, out = '';
  for (const ch of source) {
    const w = charWidth(ch, fontSize);
    if (width + w > maxWidth - fontSize * 0.8) {
      return out.replace(/\s+$/, '') + '…';
    }
    out += ch;
    width += w;
  }
  return out;
}

/** 节点字号：跟节点高走，夹在 [FONT_MIN, FONT_MAX]。 */
export function fontSizeOf(node) {
  return Math.max(FONT_MIN, Math.min(FONT_MAX, Math.round(node.h * 0.3)));
}

/* =====================================================================
   二、渲染开关：拓扑打开期间**停掉整页的动画帧**
   ---------------------------------------------------------------------
   为什么非停不可：墙屏 24 小时挂机。孪生的 3D 侧有
   `component_behaviors.js` 的旋转动效循环（每帧 `requestAnimationFrame`
   → `renderer.render()`），2.5D 侧有 `twin.js::requestSiteDraw()` 的合并重绘。
   两套渲染同时跑不会报错，只会白烧 GPU —— 本项目在货架上实测过
   「单帧 105 次 draw call，集显上限 200~300」，两台一起跑就是一台卡。

   做法：暂停期间把 `requestAnimationFrame` 换成**暂存队列**（不是丢弃）。
     · 丢弃会出静默故障：`twin.js` 的 `requestSiteDraw()` 把
       `S.frame = requestAnimationFrame(cb)` 当"已排队的标记"用，
       回调如果永远不来，`S.frame` 就永远非零，**关掉拓扑后 2.5D 再也不重绘**
       （表现为"数据在变、图不动"）。
     · 暂存后补跑：恢复时把排队的回调一次性交给真 rAF，
       时间戳由浏览器重新给，`component_behaviors` 的 `dt` 有 0.1s 上限，不会跳帧。
   ===================================================================== */
const gate = {
  on: false, raf: null, caf: null, seq: 0,
  queue: new Map(), suppressed: 0,
};

export function pauseRenderLoop() {
  if (gate.on || typeof window === 'undefined') return;
  gate.on = true;
  gate.raf = window.requestAnimationFrame;
  gate.caf = window.cancelAnimationFrame;
  window.requestAnimationFrame = function queuedFrame(callback) {
    gate.seq -= 1;                 // 负数 id：绝不会和浏览器真实 id 撞上
    const id = gate.seq;
    gate.queue.set(id, callback);
    gate.suppressed += 1;
    return id;
  };
  window.cancelAnimationFrame = function queuedCancel(id) {
    if (gate.queue.delete(id)) return;
    gate.caf.call(window, id);
  };
}

export function resumeRenderLoop() {
  if (!gate.on || typeof window === 'undefined') return;
  gate.on = false;
  const pending = [...gate.queue.values()];
  const raf = gate.raf;
  gate.queue.clear();
  window.requestAnimationFrame = raf;
  window.cancelAnimationFrame = gate.caf;
  for (const callback of pending) raf.call(window, callback);   // 补跑，不丢
}

/* =====================================================================
   三、DOM 层
   ===================================================================== */
function svgEl(tag, attrs, text) {
  const node = document.createElementNS(SVG_NS, tag);
  if (attrs) {
    for (const key of Object.keys(attrs)) {
      const value = attrs[key];
      if (value != null) node.setAttribute(key, String(value));
    }
  }
  if (text != null) node.textContent = String(text);
  return node;
}

function htmlEl(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = String(text);
  return node;
}

/**
 * 挂载「拓扑」视图。
 *
 * @param {HTMLElement} host 模板里的 `#topoView`（常驻空容器，内部结构由本函数建）
 * @param {{button?: HTMLElement}} options 顶栏那个 `#btnTopology`（负责 aria-pressed 联动）
 * @returns {{open, close, toggle, isOpen, reload, dispose}}
 */
export function mountTopology(host, options = {}) {
  const button = options.button || null;
  const state = {
    labels: new Map(),          // 车间码 → 中文名（字典接口拿不到时是空 Map）
    open: false, loading: false, error: null,
    process: null, routes: [], activeId: null, layout: null,
    fetchedAt: 0, snapshot: null, scale: 1,
  };
  const listeners = [];

  /* ---------------- 骨架 ---------------- */
  const shell = htmlEl('div', 'topo-shell');
  const side = htmlEl('aside', 'topo-side');
  side.setAttribute('aria-label', '工艺路线清单');

  const sideHd = htmlEl('div', 'topo-side-hd');
  const sideIcon = htmlEl('span', 'ms', 'account_tree');
  sideIcon.setAttribute('aria-hidden', 'true');
  sideHd.append(sideIcon, htmlEl('b', null, '工艺路线'));
  const sideCount = htmlEl('span', 'topo-side-cnt', '');
  sideHd.append(sideCount);

  const routeBox = htmlEl('div', 'topo-routes');
  routeBox.id = 'topoRoutes';
  routeBox.setAttribute('role', 'listbox');
  routeBox.setAttribute('aria-label', '按工艺路线切换');

  const sideNote = htmlEl('p', 'topo-side-note',
    '只读视图 · 只画观众可见的图层');
  side.append(sideHd, routeBox, sideNote);

  const stage = htmlEl('div', 'topo-stage');
  const stageHd = htmlEl('div', 'topo-stage-hd');
  const stageTitle = htmlEl('b', null, '—');
  const stageMeta = htmlEl('span', 'topo-stage-meta', '');
  stageHd.append(stageTitle, stageMeta);

  const plot = htmlEl('div', 'topo-plot');
  const empty = htmlEl('div', 'topo-empty', EMPTY_TEXT);
  empty.id = 'topoEmpty';
  empty.hidden = true;
  const svg = svgEl('svg', {
    class: 'topo-svg', id: 'topoSvg', role: 'img',
    'aria-label': '工艺路线拓扑（只读）',
    preserveAspectRatio: 'xMidYMid meet',
    viewBox: '0 0 100 100',
  });
  svg.hidden = true;
  plot.append(empty, svg);

  const notice = htmlEl('div', 'topo-notice');
  notice.id = 'topoNotice';
  notice.hidden = true;
  notice.setAttribute('role', 'status');

  stage.append(stageHd, plot, notice);
  shell.append(side, stage);
  host.replaceChildren(shell);

  /* ---------------- 视图让位 / 还原 ----------------
     打开前的 hidden 状态逐个记下来，关掉时**原样还原**。
     绝不写死"回到车间平面图"：入口可能在 2.5D 厂区，也可能在某个车间，
     硬编码的结果是"看完拓扑被丢到另一个楼层"（现场的投诉语言是"我回不去了"）。 */
  function snapshotViews() {
    return VIEW_IDS.map((id) => {
      const el = document.getElementById(id);
      return {el, hidden: el ? el.hidden : null};
    });
  }
  function hideViews() {
    for (const id of VIEW_IDS) {
      const el = document.getElementById(id);
      if (el) el.hidden = true;
    }
    /* 只设 hidden 不够：twin.js 的定时刷新（30 秒一轮）会重新 `hidden = false`
       把 siteView / siteCrumb 自己放回来 —— 打开拓扑十几秒后它们就"复活"，
       被我们的面板盖住时看不出来，一旦面板有透明边就露馅。
       所以再加一个**宿主级开关**，由 CSS 兜底（与 twin_scene.css 里
       `[data-imported-active]` 同一个套路：视觉判据挂在容器上，不挂在子元素的属性上）。 */
    const wrap = host.parentElement;
    if (wrap) wrap.dataset.topologyActive = '1';
  }
  function restoreViews(snapshot) {
    const wrap = host.parentElement;
    if (wrap) delete wrap.dataset.topologyActive;
    if (!snapshot) return;
    for (const item of snapshot) {
      if (item.el) item.el.hidden = item.hidden;
    }
  }

  /* ---------------- 取数 ---------------- */
  async function fetchProcess() {
    const endpoint = host.dataset.topologyEndpoint || SCREEN_ENDPOINT;
    const response = await fetch(endpoint, {credentials: 'same-origin', cache: 'no-store'});
    if (!response.ok) throw new Error('接口返回 HTTP ' + response.status);
    const raw = await response.json();
    const payload = raw && raw.data ? raw.data : raw;
    const version = payload && payload.version;
    const document = version ? version.scene_document : null;
    // 没有已发布场景 → 返回 null（空态），不是错误
    return document ? (document.process || null) : null;
  }

  /** 车间码 → 中文名（见 CHOICES_ENDPOINT 的注释）。失败不抛：只是名字难看，图照画。 */
  async function fetchWorkshopLabels() {
    try {
      const response = await fetch(CHOICES_ENDPOINT, {credentials: 'same-origin'});
      if (!response.ok) return new Map();
      const raw = await response.json();
      const payload = raw && raw.data ? raw.data : raw;
      const rows = Array.isArray(payload && payload.workshops) ? payload.workshops : [];
      const map = new Map();
      for (const row of rows) {
        if (row && row.value != null && row.label) map.set(String(row.value), String(row.label));
      }
      return map;
    } catch (error) {
      return new Map();   // 断网/无权限 → 回落成代码，不让整屏空掉
    }
  }

  function workshopName(key) {
    if (!key) return '未分车间';
    return state.labels.get(String(key)) || String(key);
  }

  async function ensureData(force) {
    const fresh = state.fetchedAt && (Date.now() - state.fetchedAt) < CACHE_MS;
    if (!force && fresh) { renderAll(); return; }
    state.loading = true;
    state.error = null;
    renderRouteList();
    try {
      /* 两件事并发拉：场景文档 + 车间字典。字典慢/挂了都不该拖住图。 */
      const [process, labels] = await Promise.all([fetchProcess(), fetchWorkshopLabels()]);
      state.process = process;
      state.labels = labels;
      state.fetchedAt = Date.now();
    } catch (error) {
      /* 读不到 ≠ 没发布组态图。两句话必须不一样，否则人会去建模页找一个
         早就存好的图（真实故障是接口挂了 / 登录态过期）。 */
      state.process = null;
      state.error = error && error.message ? error.message : String(error);
    } finally {
      state.loading = false;
    }
    const collected = state.process ? collectRoutes(state.process) : {routes: [], totalNodes: 0, totalEdges: 0};
    state.routes = collected.routes;
    /* 泳道名字落成中文：`buildLanes` 是纯函数（只认代码），显示名在渲染层补，
       这样纯函数仍可在 node 里直接断言，不用为了名字去 mock 一整个字典接口。 */
    for (const route of state.routes) {
      for (const lane of route.lanes) lane.display = workshopName(lane.key);
    }
    const remembered = readRememberedRoute();
    const usable = state.routes.filter((r) => !r.dead);
    if (!state.routes.some((r) => r.id === state.activeId)) {
      state.activeId = (remembered && state.routes.some((r) => r.id === remembered && !r.dead))
        ? remembered
        : (usable[0] ? usable[0].id : (state.routes[0] ? state.routes[0].id : null));
    }
    renderAll();
  }

  function readRememberedRoute() {
    try { return localStorage.getItem(LAST_ROUTE_KEY) || ''; } catch (error) { return ''; }
  }
  function rememberRoute(id) {
    try { localStorage.setItem(LAST_ROUTE_KEY, id || ''); } catch (error) { /* 隐私模式忽略 */ }
  }

  /* ---------------- 路线清单 ---------------- */
  function renderRouteList() {
    routeBox.replaceChildren();
    if (state.loading) {
      routeBox.append(htmlEl('div', 'topo-empty-inline', '正在读取已发布场景…'));
      sideCount.textContent = '';
      return;
    }
    if (state.error) {
      routeBox.append(htmlEl('div', 'topo-empty-inline', '组态图读取失败：' + state.error));
      sideCount.textContent = '';
      return;
    }
    if (!state.routes.length) {
      routeBox.append(htmlEl('div', 'topo-empty-inline', '没有可显示的路线'));
      sideCount.textContent = '';
      return;
    }
    sideCount.textContent = state.routes.length + ' 张';
    for (const route of state.routes) {
      const item = htmlEl('button', 'topo-route');
      item.type = 'button';
      item.setAttribute('role', 'option');
      item.dataset.route = route.id;
      const selected = route.id === state.activeId;
      item.setAttribute('aria-selected', selected ? 'true' : 'false');
      if (route.dead) {
        item.classList.add('is-dead');
        /* 灰掉的路线**仍然可点**：点它会说清"为什么画不出来"。
           所以这里刻意**不写** `aria-disabled` —— 那是"点了也没反应"的语义，
           写上去等于告诉读屏用户"这条路不能走"，而实际上它是唯一能看到原因的地方。 */
      }
      const title = htmlEl('span', 'topo-route-id', route.id || '未标路线');
      const meta = htmlEl('span', 'topo-route-meta',
        route.nodes.length + ' 元素 · ' + route.edges.length + ' 连线' +
        (route.hiddenByAudience ? ' · ' + route.hiddenByAudience + ' 个未对观众显示' : ''));
      item.append(title, meta);
      if (route.dead) {
        item.append(htmlEl('span', 'topo-route-warn', deadText(route)));
      } else if (route.laneIssues.length) {
        item.append(htmlEl('span', 'topo-route-warn', laneIssueText(route.laneIssues)));
      }
      item.addEventListener('click', () => selectRoute(route.id));
      routeBox.append(item);
    }
  }

  function laneIssueText(issues) {
    return issues.map((issue) => {
      if (issue.kind === 'no-workshop') return issue.count + ' 个元素没填车间';
      if (issue.kind === 'lane-overlap') return '车间分带重叠 ' + issue.count + ' 处';
      return '';
    }).filter(Boolean).join(' · ');
  }

  /** 「这条路线点开是空的」的三种原因，说清各自该去哪修（见 collectRoutes 里的注释）。 */
  function deadText(route) {
    if (route.emptyReason === 'audience') return '该路线所有图层都对观众隐藏';
    if (route.emptyReason === 'coords') return route.badCoords + ' 个元素坐标异常，画不出来';
    return '这条路线没有可画的元素';
  }

  function selectRoute(id) {
    const route = state.routes.find((item) => item.id === id);
    if (!route) return;
    state.activeId = id;
    rememberRoute(id);
    renderRouteList();
    renderActive();
    // 清单项重排后焦点会落到 body：手动把焦点还给新选中的项（键盘用户不至于"丢了"）
    const next = routeBox.querySelector('[data-route="' + cssEscape(id) + '"]');
    if (next) next.focus({preventScroll: true});
  }

  function cssEscape(value) {
    return String(value).replace(/["\\]/g, '\\$&');
  }

  /* ---------------- 画布 ---------------- */
  function renderActive() {
    /* 实测耗时（墙屏要能算账：切一条 200 节点的路线要多久）。
       取 `performance.now()` 包住整段建 DOM 的过程，不做任何估算。 */
    const startedAt = (typeof performance !== 'undefined' && performance.now) ? performance.now() : 0;
    const result = renderActiveBody();
    state.lastRenderMs = startedAt ? +(performance.now() - startedAt).toFixed(1) : null;
    return result;
  }

  function renderActiveBody() {
    const route = state.routes.find((item) => item.id === state.activeId) || state.routes[0] || null;
    svg.replaceChildren();
    if (!route) {
      svg.hidden = true;
      empty.hidden = false;
      empty.textContent = state.error
        ? '组态图读取失败：' + state.error + '（切到其它页面再回来会重试）'
        : EMPTY_TEXT;
      stageTitle.textContent = '—';
      stageMeta.textContent = '';
      setNotice([]);
      return;
    }
    stageTitle.textContent = route.id || '未标路线';
    stageMeta.textContent = route.nodes.length + ' 元素 · ' + route.edges.length + ' 连线 · ' +
      route.lanes.length + ' 个车间';

    if (route.dead) {
      svg.hidden = true;
      empty.hidden = false;
      /* 空态要能照着做：说清"被哪条设置挡掉了"和"去哪改"。 */
      if (route.emptyReason === 'audience') {
        empty.textContent = '该路线所有图层都对观众隐藏（共 ' + route.raw +
          ' 个元素）。到 画布建模 → 组态 页签把对应图层的「观众可见」打开后重新发布。';
      } else if (route.emptyReason === 'coords') {
        empty.textContent = '该路线 ' + route.badCoords +
          ' 个元素坐标异常（NaN 或超出 ±' + COORD_LIMIT + ' 像素），一个都画不出来。' +
          '到 画布建模 → 组态 页签重新生成这张图。';
      } else {
        empty.textContent = '这条路线没有可画的元素。到 画布建模 → 组态 页签重新生成这条路线。';
      }
      setNotice(layoutNotes(route, null));
      return;
    }
    if (!route.nodes.length) {
      svg.hidden = true;
      empty.hidden = false;
      /* 走到这里说明"有记录但一个都画不出来"，与"压根没发布"是两件事：
         前者要说明是被坐标异常还是被过滤掉的，否则用户会去建模页从零生成一遍。 */
      empty.textContent = route.raw
        ? '该路线的 ' + route.raw + ' 个元素都画不出来（坐标异常或被观众设置隐藏），详见下方提示。'
        : '这条路线只有连线、没有工序节点。到 画布建模 → 组态 页签重新生成这条路线。';
      setNotice(layoutNotes(route, null));
      return;
    }

    empty.hidden = true;
    svg.hidden = false;
    const layout = {bounds: boundsOf(route.nodes, route.lanes)};
    state.layout = layout;
    svg.setAttribute('viewBox',
      [layout.bounds.x, layout.bounds.y, layout.bounds.w, layout.bounds.h].join(' '));

    /* marker（箭头）**整个 SVG 只定义一次**：每根线建一个 marker 是 400 个
       重复定义，既涨 DOM 又让浏览器反复解析同一段几何。两个类型各一个。 */
    const defs = svgEl('defs');
    for (const kind of ['material', 'assign']) {
      const marker = svgEl('marker', {
        id: 'topoArrow-' + kind, class: 'topo-arrow-' + kind,
        viewBox: '0 0 10 8', refX: 9, refY: 4,
        markerWidth: 7, markerHeight: 6, orient: 'auto-start-reverse',
        markerUnits: 'strokeWidth',
      });
      marker.append(svgEl('path', {d: 'M0 0 L10 4 L0 8 Z'}));
      defs.append(marker);
    }
    svg.append(defs);

    const laneGroup = svgEl('g', {class: 'topo-lanes'});
    const edgeGroup = svgEl('g', {class: 'topo-edges'});
    const nodeGroup = svgEl('g', {class: 'topo-nodes'});

    const nodeIndex = new Map(route.nodes.map((node) => [node.id, node]));
    const gutter = layout.bounds.gutter || 0;

    let lastLabelY = -Infinity;
    const seenBands = new Set();
    const labelYs = layout.bounds.labelYs || [];
    route.lanes.forEach((lane, laneIndex) => {
      const g = svgEl('g', {class: 'topo-lane'});
      g.dataset.workshop = lane.key;
      /* 几个车间的节点都在同一行 y 上时，它们的带**完全重合**。
         同一个矩形画三遍，边框会叠成一条发粗的黑边（看着像"这一带被选中了"）。
         所以几何相同的带只画一次；名字仍然每个车间一行（见 laneLabelYs）。 */
      const bandKey = lane.top.toFixed(1) + '|' + lane.height.toFixed(1);
      if (!seenBands.has(bandKey)) {
        seenBands.add(bandKey);
        g.append(svgEl('rect', {
          class: 'topo-lane-band',
          x: layout.bounds.x + gutter, y: lane.top,
          width: Math.max(1, layout.bounds.w - gutter - 24), height: lane.height, rx: 8,
        }));
      }
      /* 名字的位置由 `laneLabelYs()` 统一定（与 boundsOf 用同一套算法，
         否则最后一条名字会被 viewBox 裁掉）。这里再兜一次单调递增，
         防止以后有人改了其中一个函数而漏改另一个。 */
      const labelY = Math.max(labelYs[laneIndex] || (lane.top + lane.height / 2 + 4.6), lastLabelY + LANE_LABEL_GAP);
      lastLabelY = labelY;
      g.append(svgEl('text', {
        class: 'topo-lane-name',
        x: layout.bounds.x + 10,
        y: labelY,
        'font-size': 13,
      }, displayName(lane) + ' · ' + lane.count + ' 项'));
      laneGroup.append(g);
    });

    for (const edge of route.edges) {
      const a = nodeIndex.get(edge.source), b = nodeIndex.get(edge.target);
      if (!a || !b) continue;
      const path = svgEl('path', {
        class: 'topo-edge ' + edge.type,
        d: edgePath(a, b),
        'marker-end': 'url(#topoArrow-' + edge.type + ')',
      });
      path.dataset.edge = edge.id;
      path.dataset.type = edge.type;
      edgeGroup.append(path);
    }

    let minFont = Infinity;
    for (const node of route.nodes) {
      const fontSize = fontSizeOf(node);
      minFont = Math.min(minFont, fontSize);
      const g = svgEl('g', {class: 'topo-node type-' + node.type});
      g.dataset.node = node.id;
      g.dataset.type = node.type;
      g.append(svgEl('rect', {
        x: node.x, y: node.y, width: node.w, height: node.h, rx: 6,
      }));

      const hasCount = node.machineCount != null && node.machineCount > 0;
      const labelWidth = node.w - NODE_PAD * 2;
      const label = fitLabel(node.label || node.id, labelWidth, fontSize);
      g.append(svgEl('text', {
        class: 'topo-node-label',
        x: node.x + node.w / 2,
        y: node.y + (hasCount ? node.h * 0.4 : node.h * 0.5) + fontSize * 0.35,
        'text-anchor': 'middle', 'font-size': fontSize,
      }, label));
      /* 完整文字挂在 <title>：截断后仍能读到原值。
         这是**补充**不是主路径 —— 触摸屏没有 hover，所以截断必须自己就看得懂。 */
      const full = svgEl('title', null, (node.label || node.id) +
        (hasCount ? ' · ' + node.machineCount + ' 台' : ''));
      g.append(full);
      if (hasCount) {
        g.append(svgEl('text', {
          class: 'topo-node-count',
          x: node.x + node.w / 2,
          y: node.y + node.h * 0.78,
          'text-anchor': 'middle', 'font-size': Math.max(10, Math.round(fontSize * 0.78)),
        }, '×' + node.machineCount + ' 台'));
      }
      nodeGroup.append(g);
    }

    svg.append(laneGroup, edgeGroup, nodeGroup);
    state.minFont = minFont === Infinity ? FONT_MIN : minFont;
    updateScale();
    setNotice(layoutNotes(route, state.layout));
  }

  /**
   * 把"这张图有哪些不完美"列出来。
   * 为什么非要写：只读视图最容易被当成"图就长这样"。缺车间、坐标异常、
   * 图层不存在这三件事都是**数据问题**，它们不会报错，只会让图上少点东西。
   */
  function layoutNotes(route, layout) {
    const notes = [];
    if (route.badCoords) {
      notes.push('已跳过 ' + route.badCoords + ' 个坐标异常元素（NaN 或超出 ±' + COORD_LIMIT + ' 像素）');
    }
    if (route.danglingEdges) {
      notes.push('已跳过 ' + route.danglingEdges + ' 条悬空连线（端点不在这张图里）');
    }
    if (route.hiddenEndEdges) {
      notes.push(route.hiddenEndEdges + ' 条连线的一个端点未对观众显示，已略去（改图层「观众可见」可恢复）');
    }
    if (route.orphanLayers) {
      notes.push(route.orphanLayers + ' 个元素挂的图层不存在，已按可见处理');
    }
    if (route.assumedSize) {
      notes.push(route.assumedSize + ' 个元素缺宽高，按 150×54 画');
    }
    const issues = laneIssueText(route.laneIssues);
    if (issues) notes.push(issues + '（车间分带由 y 坐标归并，重叠说明数据里 y 交错）');
    if (layout && state.scale < 1) {
      const tiny = (state.minFont * state.scale).toFixed(1);
      notes.push('整图缩放 ' + state.scale.toFixed(2) + '×，最小字 ' + tiny + 'px' +
        (state.minFont * state.scale < 11 ? '（偏小：这张图元素多，屏上只能看结构，细节需放大设备视图）' : ''));
    }
    return notes;
  }

  function setNotice(lines) {
    if (!lines || !lines.length) {
      notice.hidden = true;
      notice.replaceChildren();
      return;
    }
    notice.hidden = false;
    notice.replaceChildren();
    for (const line of lines) notice.append(htmlEl('div', null, line));
  }

  /** 整图缩放比：`viewBox` 自适应后，矢量单位 1px = 屏幕多少 px。
   *  这是**实测值**（量容器），不是估算 —— 大屏上"字够不够大"只能量出来。 */
  function updateScale() {
    const bounds = state.layout && state.layout.bounds;
    if (!bounds) return;
    const box = plot.getBoundingClientRect();
    if (!box.width || !box.height) return;
    state.scale = Math.min(box.width / bounds.w, box.height / bounds.h);
    if (state.open && state.routes.length) {
      const route = state.routes.find((item) => item.id === state.activeId);
      if (route && !route.dead) setNotice(layoutNotes(route, state.layout));
    }
  }

  function renderAll() {
    renderRouteList();
    renderActive();
  }

  /* ---------------- 开 / 关 ---------------- */
  function syncButton() {
    if (!button) return;
    button.classList.toggle('on', state.open);
    button.setAttribute('aria-pressed', state.open ? 'true' : 'false');
  }

  async function open() {
    if (state.open) return;
    state.open = true;
    state.snapshot = snapshotViews();
    hideViews();
    host.hidden = false;
    syncButton();
    pauseRenderLoop();          // 墙屏 24h：拓扑期间不烧 GPU（见上方 gate 注释）
    await ensureData(false);
  }

  function close() {
    if (!state.open) return;
    state.open = false;
    host.hidden = true;
    restoreViews(state.snapshot);
    state.snapshot = null;
    syncButton();
    resumeRenderLoop();
  }

  function toggle() {
    if (state.open) close(); else open();
    return state.open;
  }

  async function reload() {
    state.fetchedAt = 0;
    await ensureData(true);
  }

  /* ---------------- 事件 ---------------- */
  const onClickButton = () => { toggle(); };
  if (button) {
    button.setAttribute('aria-pressed', 'false');
    button.addEventListener('click', onClickButton);
    listeners.push([button, 'click', onClickButton]);
  }
  const onKeydown = (event) => {
    if (state.open && (event.key === 'Escape' || event.key === 'Esc')) {
      event.stopPropagation();
      close();
    }
  };
  document.addEventListener('keydown', onKeydown);
  listeners.push([document, 'keydown', onKeydown]);

  let resizeObserver = null;
  if (typeof ResizeObserver === 'function') {
    resizeObserver = new ResizeObserver(() => updateScale());
    resizeObserver.observe(plot);
  }

  /* 排障入口：与 `window.__twinDebug` 同一套约定（只读快照，不提供任何动作）。
     验收脚本靠它量"暂停到底有没有生效"，而不是看截图猜。 */
  window.__twinTopoDebug = () => ({
    open: state.open,
    loading: state.loading,
    error: state.error,
    activeRoute: state.activeId,
    routes: state.routes.map((route) => ({
      id: route.id, nodes: route.nodes.length, edges: route.edges.length,
      raw: route.raw, hiddenByAudience: route.hiddenByAudience,
      badCoords: route.badCoords, dead: route.dead, lanes: route.lanes.length,
    })),
    svg: {
      nodes: svg.querySelectorAll('.topo-node').length,
      edges: svg.querySelectorAll('.topo-edge').length,
      lanes: svg.querySelectorAll('.topo-lane').length,
      markers: svg.querySelectorAll('marker').length,
    },
    scale: state.scale,
    lastRenderMs: state.lastRenderMs ?? null,
    paused: gate.on,
    suppressedFrames: gate.suppressed,
    queuedFrames: gate.queue.size,
  });

  return {
    open, close, toggle, reload,
    isOpen: () => state.open,
    dispose() {
      for (const [target, type, handler] of listeners) target.removeEventListener(type, handler);
      listeners.length = 0;
      if (resizeObserver) resizeObserver.disconnect();
      resumeRenderLoop();
      if (window.__twinTopoDebug) delete window.__twinTopoDebug;
      host.replaceChildren();
    },
  };
}
