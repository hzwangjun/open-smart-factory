/* =====================================================================
   组态图（按工艺路线自动生成）—— M0 第一版
   ---------------------------------------------------------------------
   这一版只干一件事：**让人点开就能看到一张图，能拖，能存。**

   渲染方案：为什么是 X6 / 为什么不是另外三个
   -----------------------------------------
   需求画像：≤200 个节点、≤400 条边、要拖动、要命中检测、要"避让式"连线路由、
   要缩放平移、节点里要放**中文两行文字 + 徽标**。

     · X6（选用）：仓库里已有 `static/vendor/x6/x6.min.js`，与 app.js 的
       「工艺路线画布」同一套引擎 —— 两处图形语言一致，用户不用学两遍；
       连线用 orth 路由自动避让，拖拽/命中/缩放都是现成的。
       ⚠ 全局暴露方式：该文件是 **UMD**，文件头是
         `!function(t,e){...e((t=globalThis||self).X6={})}(this,...)`，
       所以浏览器里加载后就是全局 `window.X6`（不是 ESM、不能 import）。
       base.html 已用 <script> 直接引入；本模块仍带一个懒加载兜底（loadX6），
       因为将来若把 x6 从 base 移走，这里不能白屏。
     · Three.js（不用）：这张图没有第三维。组态图要表达的是"顺序 + 归属"，
       不是体量感；3D 里的中文要贴图/精灵，10 个节点就糊成一片。
       本项目 2.5D 只用在厂区/车间级（要体量感），机位级必须俯视正交。
     · Canvas 2D 手绘（不用）：能画，但拖动命中、选中、缩放、泳道层级、
       箭头全要自己实现 —— 这个量级下是几百行且 bug 集中在 hit-test。
     · 手写 SVG（不用）：节点少时可行（<30），但卡片要 hover 态与可选中文字，
       SVG 里得用 foreignObject 把 HTML 塞进去，绕一圈还是回到 DOM。
   结论：**图元 ≤ 几百 + 需要拖拽与命中** → X6（SVG 骨架 + HTML 节点）。

   ⚠ 只读边界（本轮硬约束，不是"还没做"）
   -------------------------------------
   工序 / 机台是**主数据**，只在「工艺路线」页改（改名、删工序、改车间）。
   这里唯一可写的是**位置**（= 人对这张图的排版意图）。所以：
     · 不提供改名 / 删除 / 新增 / 手连线；
     · `connecting` 全关、`interacting` 关掉边的一切编辑；
     · 保存时**只把 x/y 与 layer_id 换掉**，节点与边的其余字段原样回写（见 serialize）。

   ⚠ 存到哪里（踩过就会白干的一条）
   -----------------------------
   `document.process` 是 `document` 的**兄弟键**（与 `gis` 同级），
   **绝不能塞进 document.nodes[]** —— 后者会被后端
   `twin/scene_editor_geometry` 当成 3D 几何去建 GLB，
   一个 200 像素宽的方框会变成 3D 场景里 200 米宽的板子。
   本模块只碰 `document.process`，一个字段都不碰 `nodes`。

   M1 加了什么（图层与自动分层布局）
   --------------------------------
   三件事，边界必须分清，混起来一定变成"点了没反应"：
     · **显隐**：`cell.setVisible(false)` + 泳道重算 —— 图上立刻看得见效果；
     · **锁定**：走 X6 的 `interacting.nodeMovable`（**事件级**），图上没有可见变化，
       只是拖不动。绝不能用 DOM 遮罩（理由见 applyLayerState 顶部的事故记录）；
     · **观众可见**：编辑态**零变化**（它只给大屏只读视图用），只要求能存下来。
   图层归属（`layer_id`）是"元素属于哪一层"的唯一表达，判据只有一条：
   **面板上看到的归属 == 保存后会写进去的归属**（见 nodeLayerId）。
   位置与图层分开存、分开读：位置是逐元素的排版意图，图层是整份文档的分组，
   两者单位不同（`readSaved` / `readLayers` 为什么拆开，见各自的注释）。
   自动分层布局的坐标**只由后端算**（`x = rank × (200+58)`，见
   `mdm/views.py::route_config_graph`）；前端只做两件事 ——
   有手摆坐标时用手摆的，以及提供一个显式的「重新布局」把两者换回来。
   ===================================================================== */
import {call, esc} from './runtime_client.js';

/* ------------------------------------------------------------------ 常量 */

/** mdm 的路线列表。沿用工艺路线页的同一个端点与参数（见 app.js 的 routes 页），
 *  不另开一个"只给组态图用"的列表接口 —— 那样两处口径迟早不一致。 */
const ROUTE_LIST = '/api/v1/mdm/routes/';
const graphPath = (id) => '/api/v1/mdm/routes/' + id + '/config-graph/';
const X6_SRC = '/static/vendor/x6/x6.min.js';

/** 拖动结束后等多久存。800ms 的取法：
 *  比人手连续两次拖动的间隔（约 300～600ms）长，避免一次排版存五次；
 *  又短于"拖完就去看别的"的耐心（1s 以上），不会让人以为没存上。 */
const SAVE_DEBOUNCE = 800;

/** 上次看的路线。存 localStorage 是**显示偏好**（不吃权限），
 *  而且是"刷新页面后还能看到同一张图"的前提 —— 不记的话刷新后是空面板，
 *  "位置保留"这件事根本无从验证。 */
const STORE_KEY = 'mesProcRoute';

/** 契约里的默认尺寸兜底（节点没带 w/h 时才用；正常都带）。 */
const NODE_W = 200, NODE_H = 64, POOL_H = 48;

/** 泳道左右上下留白：带子贴着卡片画会让人分不清边界与卡片边框。 */
const LANE_PAD_X = 14, LANE_PAD_Y = 12;
/** 左侧竖排标签宽度（与 CSS 的 .proc-lane-name 的 flex-basis 必须一致）。 */
const LANE_LABEL_W = 26;

/** HTML 节点形状名。注册一次，全局唯一。 */
const SHAPE_STEP = 'proc-step';
const SHAPE_POOL = 'proc-pool';
const SHAPE_MACHINE = 'proc-machine';
const SHAPE_LANE = 'proc-lane';

const LANE_ID = (workshop) => 'lane:' + (workshop || 'none');

/* ------------------------------------------------------------ 图层常量 */

/**
 * 图层数上限。**必须等于 `twin/process.py::MAX_LAYERS`（32）。**
 *
 * 为什么前端也要有一份：后端超限是 400，用户点"新建图层"点了 33 次，
 * 第 33 次才失败，而且失败发生在**保存**时（不是点按钮时）——
 * 面板上多出来第 33 层，但怎么也存不进去，表现是"每次刷新都少一层"。
 * 所以前端到顶就把按钮禁用掉（并写清原因），根本不让用户走到 400 那一步。
 * 两处同值由 smoke 第 69 节直接比对两个文件守住（漂移会立刻红）。
 */
const MAX_LAYERS = 32;
/** 到上限时的文案。写成常量而不是散在 if 里：它同时被 title、提示条和 smoke 断言用。 */
const LAYER_LIMIT_TEXT = '图层最多 32 个';

/**
 * 默认图层 id。与 `twin/process.py::DEFAULT_LAYER` 的 `id` 一致（`default`）。
 *
 * 为什么不用 uuid：新文档第一次保存时 `process.layers` 是空的，
 * 后端会补一个 `default` 层。前端若在这一刻用了别的 id，
 * 读回时就会看到两个层（一个 `default`、一个自己的），元素归属跟着分裂。
 */
const DEFAULT_LAYER_ID = 'default';

/* ------------------------------------------------------------ X6 懒加载 */

/**
 * 加载 X6 并返回全局 `X6`。
 *
 * 为什么要 3000 行外的一份加载器：base.html 已经用 <script> 引入了 vendor/x6，
 * 正常路径下 `window.X6` 一开始就在，这里直接 resolve（零开销）。
 * 但如果哪天 base 把那个 script 挪走/改成按需加载，没有这个兜底，
 * 表现会是"面板一片空白 + 控制台 reference error"，而不是一句能读的提示。
 */
let x6Loading = null;
function loadX6() {
  if (window.X6) return Promise.resolve(window.X6);
  if (x6Loading) return x6Loading;
  x6Loading = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = X6_SRC;
    script.onload = () => (window.X6 ? resolve(window.X6) : reject(Error('X6 已加载但未暴露全局')));
    script.onerror = () => {
      x6Loading = null;
      reject(Error('组态图引擎未能加载（' + X6_SRC + '），请刷新重试'));
    };
    document.head.append(script);
  });
  return x6Loading;
}

/* ------------------------------------------------------------ 主题取色 */

/**
 * 读主题 token。
 *
 * 为什么不在 CSS 里给颜色、非要读出来塞进 X6：X6 的节点边框/底色是 **SVG attrs**，
 * 不是 CSS 规则，`var()` 在那里不生效（写 `stroke: 'var(--line)'` 会被当成非法色值
 * 静默丢掉 → 描边消失）。所以只有两条路：读出来再画，或在 SVG 里手写色值。
 * 手写色值 = 明暗两套主题只对得上一套，所以只能读。
 * 读的是 `documentElement` 的计算值 —— 主题切换会改根节点上的 token，
 * 所以切换主题后重新 draw() 一次就同步了（retheme()）。
 */
function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

function palette() {
  return {
    panel: cssVar('--panel', '#ffffff'),
    panel2: cssVar('--panel-2', '#f8fafc'),
    panelHover: cssVar('--panel-hover', '#f1f5f9'),
    line: cssVar('--line', '#e2e8f0'),
    lineStrong: cssVar('--line-strong', '#cbd5e1'),
    text: cssVar('--text', '#0f172a'),
    text3: cssVar('--text-3', '#64748b'),
    accent: cssVar('--accent', '#7c3aed'),
    warn: cssVar('--warn', '#d97706'),
    danger: cssVar('--danger', '#dc2626'),
  };
}

/* ---------------------------------------------------------------- 取数 */

/**
 * GET 一个 JSON，**保留 HTTP 状态码**。
 *
 * 为什么这个端点不用 runtime_client 的 call()：call() 把任何非 2xx 都揉成一句
 * `Error(message)`，状态码丢了。而这里 404 有两种完全不同的含义：
 *   · 后端接口还没上线（部署没跟上）→ 要提示"接口未就绪"，不是用户能修的事；
 *   · 路线不存在（被删了 / 车间看不到）→ 要提示"这条路线打不开"。
 * 两者都报"加载失败"的话，现场会去找一条根本不存在的路去修。
 * 其余读写（保存）仍然走 call()/owner 的保存链路，口径不变。
 */
async function getJson(path) {
  const response = await fetch(path, {
    headers: {Accept: 'application/json'},
    credentials: 'same-origin',
  });
  const raw = await response.text();
  let body = null;
  try { body = raw ? JSON.parse(raw) : null; } catch (e) { body = null; }
  /* 与 call() 同样的解包口径：信封 {data:...} 取 data，裸对象原样返回 */
  const data = (body && body.data != null) ? body.data : body;
  const message = (body && (body.message || body.detail)) || '';
  return {ok: response.ok, status: response.status, data, message};
}

/* ------------------------------------------------------- 节点 DOM 构造 */

/**
 * 接口数据 -> 卡片的 DOM。
 *
 * 为什么返回**元素**而不是 HTML 字符串（app.js 里同一个坑的结论）：
 * 卡片上的文字全部来自数据库（工序名可能带 < > &），拼字符串就得处处转义，
 * 漏一处就是注入；而 `textContent` 天然免疫，也不用记"这里要不要 esc"。
 */
function stepCard(node) {
  const el = document.createElement('div');
  el.className = 'proc-card' + (node.qc_required ? ' is-qc' : '');
  el.setAttribute('data-proc-id', node.id);

  const seq = document.createElement('span');
  seq.className = 'proc-seq';
  /* 序号是这张图的第一信息源（"谁先谁后"）。没有 seq 时写「—」而不是 0：
     0 会被读成"第 0 道"，而它其实表示"主数据没填序号"。 */
  seq.textContent = (node.seq === null || node.seq === undefined) ? '—' : String(node.seq);
  el.append(seq);

  const box = document.createElement('div');
  box.className = 'proc-txt';
  const title = document.createElement('div');
  title.className = 'proc-title';
  title.textContent = node.label || '未命名工序';
  const sub = document.createElement('div');
  sub.className = 'proc-sub';
  sub.textContent = stepSubtitle(node);
  box.append(title, sub);
  el.append(box);

  /* 未配全角标：只说"这道工序还没填完"，不用红色 —— 红是故障语义。 */
  if (node.incomplete) {
    const flag = document.createElement('span');
    flag.className = 'proc-flag';
    flag.textContent = '未配全';
    el.append(flag);
  }
  return el;
}

/** 副标题 = 序号 + 是否需质检（任务口径）。缺字段时说"未定/未标注"，不说 0/false。 */
function stepSubtitle(node) {
  const parts = [];
  parts.push((node.seq === null || node.seq === undefined) ? '序号未定' : ('第 ' + node.seq + ' 道'));
  parts.push(node.qc_required ? '需质检' : '不需质检');
  return parts.join(' · ');
}

/**
 * 机台池卡片：「该车间 N 台可用」。
 *
 * 为什么这里**不写车间名**：它整条都躺在属于该车间的泳道里，
 * 泳道左侧已经竖排写着「制布车间」。再写一遍，一屏里就出现三次同一个词
 * （泳道 + 卡片 + 箭头上的标签位），而"这个池子有几台"才是新信息。
 */
function poolCard(node) {
  const el = document.createElement('div');
  el.className = 'proc-pool';
  el.setAttribute('data-proc-id', node.id);

  const icon = document.createElement('span');
  icon.className = 'material-symbols-outlined';
  icon.setAttribute('aria-hidden', 'true');
  icon.textContent = 'precision_manufacturing';

  const text = document.createElement('span');
  text.className = 'proc-pool-txt';
  const count = document.createElement('b');
  count.textContent = String(node.machine_count === undefined || node.machine_count === null ? 0 : node.machine_count);
  text.append('该车间 ', count, ' 台可用');

  el.append(icon, text);
  return el;
}

/**
 * 机台卡片：**一台具体设备**（`type: "machine"`），被某道工序绑定。
 *
 * 为什么必须单独一张卡，而不是复用工序卡片：
 * 复用的后果实测过一次（M1 后端开始给机台列位时暴出来的）——
 * 机台节点会被画成一张"没有序号、没有工序类型"的工序卡片，
 * 读图的人会把它当成**多了一道工序**。这不是难看，是**图在说假话**：
 * 组态图要表达"顺序 + 归属"，多出一个假工序就等于顺序错了。
 * 也不复用池卡片：池卡片写的是"该车间 N 台可用"（集合的口径），
 * 机台是**一台**，`machine_count` 字段根本不存在，复用会渲染出"N 台可用 = 0 台"。
 *
 * 排版类复用 `.proc-pool`（同属"轻量小卡"，视觉重量低于工序卡），
 * 只加 `.proc-machine` 一条区分（细实线 vs 池的虚线）。
 */
function machineCard(node) {
  const el = document.createElement('div');
  el.className = 'proc-pool proc-machine';
  el.setAttribute('data-proc-id', node.id || '');

  const bindingId = node.binding && node.binding.id;
  /* 没有 label 时退回 id：**不许留空**。一张空白小卡会被读成"渲染坏了"。 */
  const label = node.label || (bindingId ? ('机台 #' + bindingId) : (node.id || '机台'));
  el.title = label;

  const icon = document.createElement('span');
  icon.className = 'material-symbols-outlined';
  icon.setAttribute('aria-hidden', 'true');
  icon.textContent = 'precision_manufacturing';

  const text = document.createElement('span');
  text.className = 'proc-pool-txt';
  text.textContent = label;

  el.append(icon, text);
  return el;
}

/**
 * 泳道：左边竖排标签 + 右侧底色块，合成一个节点（理由见模板注释）。
 *
 * `alt` 只管奇偶两档明度：相邻两道要靠明度分开，而不是靠边框 ——
 * 后端给的车道间距 140 比内容高 144 还小 4px，边框必然会压在卡片上。
 */
function laneCell(lane, warn, alt, availablePx, hintText) {
  const el = document.createElement('div');
  el.className = 'proc-lane' + (warn ? ' is-warn' : '') + (alt ? ' is-alt' : '');
  const name = document.createElement('span');
  name.className = 'proc-lane-name';
  const full = lane.label || '未分车间';
  /* 竖排标签装不下时只放**第一段**（车间名），整句靠 title + 黄条。
     切在 `·` 上不是随便选的：后端那条文案的结构就是「车间名 · 说明」，
     车间名是"这条道属于谁"（竖排的职责），说明是"为什么夹在中间"（黄条的职责）。
     未分车间时首段是「未分车间」—— 不是留空，空标签会被读成"渲染坏了"。

     实测数据（真实 DOM，不是按字号推算；**2026-10-29 复测，后端节距 = 152**）：
       · 「未分车间 · 第 2 道」12 字 → 单列自然长度 **96px**（≈8px/字：
         `·`/空格/阿拉伯数字在 vertical-rl 里是**侧倒排列**，占的纵向比汉字少）；
         ⚠ 同一串更早一次量到的是 **101px** —— 自然长度是**字体/机器相关的**（差 5%），
           所以它只能当"量出来的样例"，**不能当判据**（不同机器上会差几个像素）；
       · 「未分车间」4 字 → **48px**；
       · 有池道带高：**168px**（上下都没有邻居重叠）/ **160px**（下沿被中缝切）/
         **152px**（上下都切，夹在两条有池道中间）；96px 的 12 字都装得下；
       · **无池道（只有 1 道工序）带高 = 80px** → 96px 的 12 字差 16px，必须退让。
     ⚠ 上面每个"带高"都随后端 `LANE_H`（节距）变化。实测节距 140 → 152 时：
       有池道 154 → 160/168、有池中道 140 → 152、无池道 **74 → 80**。
       （表里"无池道"= **上一条是有池道**时的那条。规律已用对照实验确认，见下。
        ⚠ 判据**不是**"在首 / 中 / 末哪一位"，而是**上一条有没有池**：
          无池道内容只有 64 高，它的原始下沿（内容底 + 12）永远低于下一条的原始上沿
          （≥ 节距 − 12），所以它**只可能被上一条切**，下沿永远不切（实测 padBottom 恒 12）。
            · 上一条**有池** → 被切：pitch140 → **74**（带 y 142..216）、
              pitch152 → **80**（148..228）；**中间位与末位同值**（实测末位 74/80
              与中间位完全一致 —— 所以"末位就是 88"这个直觉是错的）；
            · **首条**，或上一条**也是无池道** → 不切：**88**（= 64 + 24），两档节距都是 88。
          实测 4 种排布 × 2 档节距共 8 个读数（`tmp/m1-band-model-probe.js`）：
            pitch140：首位 88 ／ 上条有池 74 ／ 末位+上条有池 74 ／ 末位+上条无池 88
            pitch152：首位 88 ／ 上条有池 80 ／ 末位+上条有池 80 ／ 末位+上条无池 88
          这个模型**预测了两个此前没量过的位置并命中**（末位两种），所以可以写成事实，
          不必再标"待查"；但 88 也不是判据 —— 改 pad 或池高都要重测。
        唯一**不依赖模型**的锚点仍是**有池末道**：两头都不被切，
        恒等于 `内容 + 2×LANE_PAD_Y`（144 + 24 = **168**，实测两档都是 168）。）
       所以**别把这些数当判据**：`laneCell` 每次拿真实带高现量（见下面那段），
       改节距不需要改代码 —— 但**注释里的样例会过期**，拿它去比对渲染结果会误判成 bug。
     ⚠ 别再用 `scrollHeight` 判断"装不装得下"：元素被 flex 拉伸后
     `scrollHeight` 等于带子高度，看起来永远"刚好装满"，会得出"余量 0"的假结论
     （我为此连着写错两版注释）。要量就量**不设高度时的单列自然长度**。

     ⚠⚠ **改 label 文案长度时必须两个数都要（这是 project owner 锁定的规矩）：**
       ① 上限：按**纯汉字**估——**带高 ÷ 12px/字**（纯汉字是 12px/字）。
          当前带高 160px → 天花板 **13 个汉字**（13 × 12 = 156 ≤ 160；14 字 = 168 溢出）；
          168px 的带子 → 14 字；**无池道 80px → 6 个字**（12 字远远放不下）。
          ⚠ 这三个数都挂在当前带高上，节距/池高任何一项变了都要重算（别照抄）；
       ② 现值：把**实际那串**实测一遍（本契约 `未分车间 · 第 2 道` = 96px @ 2026-10-29）。
       只给一个数必错：只按上限会以为"12 字很宽松"，只按实测值会以为"还能加字"。
       **禁止用混合串的平均字距外推汉字数量** —— `·`/空格/数字在 vertical-rl 下
       侧倒排列、比汉字窄（本串平均 8px/字，纯汉字是 12px/字），
       拿 8 去推会**高估 50%**（推出"160px 能放 20 字"，实际 13）。
       一句话：**12 字是约定，不是像素上限；它现在宽松只是因为恰好是混合串。** */
  const short = String(full).split('·')[0].trim() || String(full);
  /* **按带子高度决定显示全句还是只显示车间名**。
     为什么不能一律显示全句：装得下与否取决于**这条带子有多高**，
     而带高取决于该道有没有池、以及它在不在首/末（首末那道只有一侧会被中缝切）——
     实测（节距 152）：有池道 168 / 160 / 152、**无池道 80**。
     所以"12 字成立"只在高带子上成立；一律显示会把短带子裁成半句
     （无池道 80px vs 自然长度 96px → 差 16px，正好裁掉最后两个字）。
     ⚠ 这里**不写死任何像素阈值**：`availablePx` 是调用方传进来的真实带高，
     判据是 `needed > availablePx + 1`。上一版按"每字 13px + 10px 余量"估算，
     公式说余 4px、实测余 0 —— 那套估算已经删掉，**别再加回来**。 */
  /* **判据是实测，不是字数公式。**
     为什么要这样：我上一版用「12px/字 + 6px 余量」估算，公式说 12 字还剩 4px，
     实测却是 154px 占满、余量 0。危险不在这一次（这一版恰好不裁），
     而在于**换台机器/换次字体回退，每字宽 3%（154 → 158.6）就会真裁掉最后一个"道"，
     而公式仍然判"装得下"** —— 静默错字，和"余量 10px"那次的错法一模一样。
     所以：先把全句写上去，量出真溢出再退让。**按字数估算的那两个常量已经删掉**
     （连名字都别留：留着它们，下一个人还会去调，而调参数永远调不出
     "任意字体都对"的结果 —— 这一版就是活证据，调出来的 4px 余量其实是 0）。

     ⚠ 一个必须绕开的坑：这个函数返回的元素此刻**还没进 DOM**
     （X6 拿到 html() 的返回值之后才挂载），detached 元素量 scrollHeight 恒为 0，
     "写上去再量"会永远量出"没溢出"。所以先挂到 body 下的**屏外测量尺**
     （.proc-lane-probe，position:absolute; left:-9999px；不能用 display:none，
     那样没有布局也量不到），量完再摘下来交给泳道元素复用。
     成本：每条泳道一次同步 reflow，全图 ≤ 8 条 —— 可忽略，且没有"先显示全句再跳变"的闪动。 */
  name.textContent = full;
  if (availablePx && availablePx > 0) {
    const ruler = document.createElement('div');
    ruler.className = 'proc-lane-probe';
    /* **故意不给测量尺设高度**：要量的是"这段话单列排下来有多长"。
       设了高度，元素会被拉伸，`scrollHeight` 就变成"带子高"而不是"内容长"。 */
    ruler.append(name);
    document.body.append(ruler);
    try {
      /* 为什么不用 scrollHeight/clientHeight 比：
         竖排（writing-mode: vertical-rl）里排不下时浏览器是**折到第二列**，
         不是纵向溢出 —— 实测 13px 字号 + 154px 带子时，12 字被折成两列、
         横向裁掉半列，而 scrollHeight 仍报 154（= clientHeight）、
         scrollWidth 也报 26（多出来的列在 inline-start 方向，Chromium 不计入）。
         两个轴都"没溢出"，于是判据给出假答案、字被静默裁掉。
         所以改成量**单列自然长度**（不设高度限制时的实际高度），
         再和带子高度比。这仍是"量出来的数"，只是量对了地方。 */
      const needed = Math.round(name.getBoundingClientRect().height);
      if (needed > availablePx + 1) name.textContent = short;
    } finally {
      ruler.remove();              /* name 留着，下面还要挂进泳道 */
    }
  }
  const fits = name.textContent === full;
  /* title 给的是**后端 warnings 的完整原文**（不是 label）：桌面悬停能看到
     "为什么这条道夹在中间 + 哪道工序没填"。触摸屏没有 hover，
     所以真正承担这件事的是黄条（后端把它放在 meta.warnings 里，常驻不靠悬停）。 */
  const hint = hintText && hintText !== name.textContent ? hintText : (fits ? '' : full);
  if (hint) name.setAttribute('title', hint);
  const body = document.createElement('div');
  body.className = 'proc-lane-body';
  el.append(name, body);
  return el;
}

/* ------------------------------------------------- 泳道几何（要算，别猜） */

/**
 * 由节点坐标反推每条泳道的**背景带矩形**。
 *
 * 为什么要算：契约里 `lanes[]` 只给 `workshop / label / step_ids / machine_count`，
 * **没有 y 和 height**。泳道的上下边界必须从"落在这条泳道里的元素的矩形"推出来。
 * 如果改成契约里写死一个 lane 高度，后端一调节点竖向间距，泳道和卡片就对不上。
 *
 * ⚠ 一个必须处理的事实：**内容不再越界，但带子仍然会重叠**（两件事，别混）。
 *   · 历史（节距 140）：一条道的内容高 `64 + 32 + 48 = 144` > 140 → 上一条的池卡片
 *     压住下一条工序卡片 4px（实测 route 9：pool:fabric 96..144，而 s144 从 140 开始）；
 *   · 现在（节距 152，后端 773624c 起）：144 ≤ 152，**内容**不再越界；
 *   · 但带子是 `内容 ± LANE_PAD_Y(12)`（两侧各 12），
 *     `2×12 − (152−144) = 16` → **相邻带子仍重叠 16px**，这段切分照旧在跑。
 *   两条底色带如果各画各的，重叠处会**叠出更深的色块**，看起来像"两个车间共用一块地"。
 *   这里的做法：重叠就把边界切在**两块内容的中缝**上（(上一块下沿 + 这一块上沿)/2），
 *   保证底色带互不覆盖。卡片照旧按契约坐标画，压线 2px 由 z-index 盖住底色带解决。
 *
 * ⚠ 顺带记一笔节距 140 → 152 到底修掉了什么：**它修的是两处 2px，不是一处**。
 *   140 时实测（pitch 140，图内坐标）：
 *     · 有池道：带子下沿比内容底**高 2px**（padBottom = −2）→ 池底越过带底；
 *     · 无池道：带子上沿比内容顶**低 2px**（padTop = −2）→ 内容从带子上沿冒出来。
 *   152 时两处都变成 **+4**（= 切分把 8px 呼吸平分成每侧 4px）。
 *   所以"改节距只修了池底那一处"是个会让人低估这次改动的说法。
 */
function laneBands(data) {
  const byId = new Map((data.nodes || []).map((n) => [n.id, n]));
  /* 挂在这条泳道上的**非工序**节点：机台池（后端每道最多一个）+ 单台机台（0～N）。
     契约里它们靠 `workshop` 认领（没有 parent 字段）。
     ⚠ 机台必须算进带子：M1 起后端把机台排到"所有工序列**右侧的独立列带**"
       （`x = (本路线最大工序列号 + 1 + 槽位) * 258`），离工序列很远 ——
       不把它们算进 x1 的话，机台卡片会**漂在泳道底色外面**，
       看起来像渲染错位（泳道是"这个车间的元素占的那块地"，机台当然也算）。 */
  const attachedOf = (workshop) => (data.nodes || []).filter(
    (n) => (n.type === 'machine_pool' || n.type === 'machine') &&
           (n.workshop || '') === (workshop || ''));

  const bands = [];
  (data.lanes || []).forEach((lane, index) => {
    const steps = (lane.step_ids || []).map((id) => byId.get(id)).filter(Boolean);
    const all = steps.concat(attachedOf(lane.workshop));
    /* 空泳道（工序被删掉但泳道还在）：给一条最小高度的带子，
       否则用户看不到这条车道，会以为"这个车间被漏了"。 */
    const x0 = all.length ? Math.min(...all.map((n) => n.x)) - LANE_PAD_X : 0;
    const x1 = all.length ? Math.max(...all.map((n) => n.x + (n.w || NODE_W))) + LANE_PAD_X : NODE_W;
    const top = all.length ? Math.min(...all.map((n) => n.y)) : null;
    const bottom = all.length ? Math.max(...all.map((n) => n.y + (n.h || NODE_H))) : null;
    bands.push({
      lane,
      index,
      /* 未分车间（workshop 为空串）—— 后端校验里空串是合法值，代表"还没归属" */
      warn: lane.warn === true || !lane.workshop || !lane.label,
      x0,
      x1,
      y0: top === null ? null : top - LANE_PAD_Y,
      y1: bottom === null ? null : bottom + LANE_PAD_Y,
      empty: !all.length,
    });
  });

  /* 空泳道没有坐标参照：按顺序叠在上一条下面（最小高度 80），
     保证"泳道列表"永远能一条不少地显示出来。 */
  bands.forEach((band, i) => {
    if (band.y0 === null) {
      const prev = bands[i - 1];
      band.y0 = prev && prev.y1 !== null ? prev.y1 : 0;
      band.y1 = band.y0 + 80;
    }
  });

  /* 重叠切中缝（见函数头注释） */
  for (let i = 1; i < bands.length; i++) {
    const prev = bands[i - 1], cur = bands[i];
    if (prev.y1 > cur.y0) {
      const seam = Math.round((prev.y1 + cur.y0) / 2);
      prev.y1 = seam;
      cur.y0 = seam;
    }
  }
  return bands;
}

/* ============================================================ 面板本体 */

/**
 * 挂一块组态图面板。
 *
 * @param {Element} root 面板所在容器（默认 document）。用 root 而不是 id 直接取，
 *                       是为了同一个页面里将来能并存两块（多路线对比）。
 * @param {object} ctx  与画布宿主的接口。**全部可选**，但"能存"必须靠 getDocument+save：
 *   - getDocument()  返回**当前正在编辑的那份 document 对象**（同一个引用！）。
 *                    必须是活对象：只有写进宿主手里的那份，宿主的自动保存才会带上
 *                    document.process。若这里给一份拷贝，宿主保存时会把它覆盖掉，
 *                    表现为"拖完提示已保存，刷新回到原位"。
 *   - save()         触发宿主的保存（复用草稿接口，别在这里另写一套 PUT：
 *                    两套保存会各自维护 revision，必然打架）。
 *   - canWrite       boolean，缺省从最近的 [data-can-write] 容器读。
 *   - notice(text, isError) 可选，把状态写到宿主自己的提示条。
 *
 * @returns API（见函数末尾 return）：给接线方与验收脚本用。
 */
export function processCanvas(root, ctx = {}) {
  const host = root || document;
  const q = (id) => host.querySelector('#' + id) || document.getElementById(id);

  /* ---------------------------------------------------------- DOM 句柄 */
  const els = {
    panel: q('seProcessPanel'),
    select: q('seProcessRoute'),
    reload: q('seProcessReload'),
    expand: q('seProcessExpand'),
    banner: q('seProcessBanner'),
    fitView: q('seProcessFit'),
    canvas: q('seProcessCanvas'),
    empty: q('seProcessEmpty'),
    summary: q('seProcessSummary'),
    notice: q('seProcessNotice'),
    /* 图层（浮在画布左上角的 <details>）。容器与它里面的三类按钮都从
       宿主给的 root 里取，不写 document.getElementById —— 同一页面将来
       并存两块组态图时，全局 id 会串。 */
    layers: q('seProcLayers'),
    layerCount: q('seProcLayerCount'),
    layerNote: q('seProcLayerNote'),
    addLayer: q('seProcAddLayer'),
    removeLayer: q('seProcRemoveLayer'),
    relayout: q('seProcRelayout'),
  };

  /* -------------------------------------------------------------- 状态 */
  let graph = null;          // X6.Graph 实例
  let diagram = null;        // 最近一次 config-graph 的返回（契约原样）
  let bands = [];            // 泳道几何（见 laneBands）
  let routeList = null;      // 路线列表缓存（一次会话拉一次）
  let currentRoute = '';     // 当前选中的路线 id（字符串）
  let savedPositions = new Map();  // 从 document.process 读回的位置（id -> {x,y}）
  let saveTimer = 0;
  let saving = false;
  let movedGuard = false;    // 程序化改坐标时别触发保存
  let disposed = false;
  let expanded = false;
  let loadSequence = 0;      // 竞态护栏：连续切路线时只认最后一次

  /* ---- 图层状态（显隐 / 锁定 / 观众可见） ----
     `layers` 是**唯一真相**：面板渲染、cell 可见性、锁定判断、保存全部从这里读。
     为什么不每次现读 `document.process.layers`：
       ① 宿主还没打开草稿时 getDocument() 返回 null，现读会得到空列表 ——
          面板上的图层"凭空消失"，而用户刚才明明建过；
       ② 切显隐要立刻作用到 X6 的 cell 上（见 applyLayerState），
          状态只存在 doc 里就得"先改 doc 再重画"，动作与反馈之间多一次往返。
     代价是多一份状态，压住它的办法只有一条：**除了 readLayers()（唯一从 doc 读回的地方），
     任何地方都不许直接写 document.process.layers** —— 全部走这里，再由 serialize() 一次写出。 */
  let layers = [defaultLayer()];
  /** 节点 id -> 图层 id。**稀疏**：没有条目的节点表示"保存时还没有归属"，
   *  落点由 serialize() 里的 assignLayerId() 决定（见那里的注释）。 */
  let layerOf = new Map();
  /** 当前选中的图层（新建元素归到这里；也是"删除当前图层"的对象）。 */
  let activeLayer = DEFAULT_LAYER_ID;

  /* canWrite 的判据与 twin_workbench.js 完全一致（root.dataset.canWrite!=='0'）：
     两处口径必须一样，否则会出现"画布能拖但组态图不能拖"这种没法解释的状态。 */
  const writeHost = (els.panel && els.panel.closest('[data-can-write]')) || null;
  const canWrite = (ctx.canWrite !== undefined)
    ? !!ctx.canWrite
    : (writeHost ? writeHost.dataset.canWrite !== '0' : true);

  /* ------------------------------------------------------------ 提示区 */

  function say(text, isError) {
    if (els.notice) {
      els.notice.textContent = text;
      els.notice.classList.toggle('is-error', !!isError);
    }
    if (typeof ctx.notice === 'function') ctx.notice(text, !!isError);
  }

  /** 画布中央的一行话。空态与错误态必须都走这里：
   *  "画布全空 + 底下小字提示"这种组合，用户的第一反应是"功能坏了"。*/
  function setEmpty(text, isError) {
    if (!els.empty) return;
    if (!text) { els.empty.hidden = true; els.empty.textContent = ''; return; }
    els.empty.hidden = false;
    els.empty.textContent = text;
    els.empty.classList.toggle('is-error', !!isError);
  }

  /** 黄条：只在"有问题"时出现，平时完全不占高度。 */
  function setBanner(lines) {
    if (!els.banner) return;
    const list = (lines || []).filter(Boolean);
    if (!list.length) { els.banner.hidden = true; els.banner.textContent = ''; return; }
    els.banner.hidden = false;
    /* 多条用「·」连成一行而不是 ul：黄条是**提示**不是清单，
       一屏里出现 3 行黄色项目符号会让它看起来像错误日志。 */
    els.banner.textContent = list.join(' · ');
  }

  function summarize() {
    if (!els.summary) return;
    if (!diagram) { els.summary.textContent = ''; return; }
    const steps = (diagram.nodes || []).filter((n) => n.type === 'step').length;
    const pools = (diagram.nodes || []).filter((n) => n.type === 'machine_pool').length;
    /* 绑定出来的机台节点也要计数：它是"这台工序用哪台机"的证据，
       不数的话摘要只说"9 道工序"，而那 3 台机台在图上明明占着位置。 */
    const machines = (diagram.nodes || []).filter((n) => n.type === 'machine').length;
    const edges = (diagram.edges || []).length;
    els.summary.textContent = '组态图：' + steps + ' 道工序、' + pools + ' 个机台池、' +
      (machines ? machines + ' 台绑定机台、' : '') +
      edges + ' 条连线' +
      (savedPositions.size ? '，其中 ' + savedPositions.size + ' 个元素沿用了上次保存的位置' : '');
  }

  /* ------------------------------------------------------------ 图层 */

  /**
   * 一份**干净**的默认图层对象。
   *
   * 为什么用函数返回而不是共用一个常量对象：`layers` 里的对象是会被就地改的
   * （改 visible / locked），共用一个常量的话，「默认层」与「列表里那一层」
   * 是同一个引用 —— 删掉列表里的层，默认层也跟着没了（下次新建拿到一个幽灵）。
   * 这是 JS 里最常见的"对象当值用"事故，本项目在别处也踩过。
   */
  function defaultLayer() {
    return {id: DEFAULT_LAYER_ID, name: '默认', visible: true, locked: false, audience: true, opacity: 1};
  }

  /** 按 id 找图层。找不到返回 null（**绝不返回一个临时对象** —— 对它赋值会静默丢失）。 */
  function layerById(id) {
    if (id === undefined || id === null) return null;
    const key = String(id);
    return layers.find((layer) => layer && layer.id === key) || null;
  }

  /**
   * 节点**实际**归属的图层 id —— 一定返回一个存在的图层 id，永不返回 null。
   *
   * 判据只有一条：**面板上看到的归属，必须等于保存后会写进去的归属。**
   *   · 有记录的（`layerOf`）→ 用它，但只在那个图层还存在时用（后端
   *     `twin/process.py` 对"元素挂着不存在的 layer_id"直接 400）；
   *   · 还没记录的 → 用 `assignLayerId()`（= 当前选中图层 / 第一个未锁层），
   *     这正是 `serialize()` 会写进去的那一层。
   *     什么时候会"还没记录"：只有**主数据新加的工序**（open() 里给老元素做了锚定，
   *     见那里"为什么必须锚"那段）。所以这条分支不是"兜底彩蛋"，而是新元素的正常路径。
   *
   * ⚠ 这里修过一次真缺陷（真浏览器实测发现的）：原来"没记录"返回 null，
   * 然后 `nodeVisible`/`nodeLocked` 把 null 当成"图层未知 → 可见、未锁"。
   * 后果是**第一版图上所有元素都锁不住、也藏不掉** —— 因为新文档里
   * 每个元素都还没有 layer_id（要等第一次保存才写）。表现是
   * "点锁定 → 图标变成 lock → 卡片照样拖"，最容易被判成"锁定没做"。
   * 判据：一个函数如果承诺"返回某个层的 id"，就不能有"什么都查不到"的分支 ——
   * 那种分支一定会被调用方当成"没问题"。
   */
  function nodeLayerId(nodeId) {
    const kept = layerOf.get(String(nodeId));
    return layerById(kept) ? kept : assignLayerId();
  }

  /** 该图层里有几个元素（用与保存**完全相同**的归属判据）。
   *  谁在用：锁/隐藏的提示条要说清"影响了几个元素"。不说的话，用户锁了一层
   *  看见"没变化"，会以为锁错了层 —— 而这恰恰是"未归属元素跟着当前层走"的必然。 */
  function countInLayer(layerId) {
    let count = 0;
    (diagram ? (diagram.nodes || []) : []).forEach((node) => {
      if (nodeLayerId(node.id) === layerId) count++;
    });
    return count;
  }

  /**
   * 新元素落到哪一层（"新建元素归到当前选中图层"的**唯一实现处**）。
   *
   * ⚠ 加了一条现实约束：当前图层**被锁定时不能让新元素落进去**。
   * 锁定层的语义是"这一层不许动"，刚生成的卡片放进去就拖不动，
   * 用户会以为拖拽坏了 —— 而画面上没有任何地方写着"它落在锁定层里"。
   * 所以被锁时退到第一个未锁层，理由写在这里而不是让它静默发生。
   * ⚠ 全部层都被锁时（只可能是读回来的历史数据，正常操作不允许）退回当前层：
   * 宁可返回一个锁定层，也不能返回一个不存在的 id（后端会 400）。
   */
  function assignLayerId() {
    const active = layerById(activeLayer);
    if (active && !active.locked) return active.id;
    const unlocked = layers.find((layer) => layer && !layer.locked);
    if (unlocked) return unlocked.id;
    return active ? active.id : DEFAULT_LAYER_ID;
  }

  /** 该节点所在图层是否可见（判据统一走 nodeLayerId，见那里的注释）。 */
  function nodeVisible(nodeId) {
    const layer = layerById(nodeLayerId(nodeId));
    return layer ? layer.visible !== false : true;
  }

  /**
   * 该节点是否被锁定 —— **事件级拦截的唯一判据**（见 draw() 里的 nodeMovable）。
   *
   * 泳道恒为"锁定"：它是背景参照物，拖走它之后这张图就读不懂了（draw() 里
   * 已经把它设成 interactive:false，这里再兜一层，两道防线互不依赖）。
   */
  function nodeLocked(nodeId) {
    const id = String(nodeId);
    if (id.startsWith('lane:')) return true;
    const layer = layerById(nodeLayerId(id));
    return layer ? layer.locked === true : false;
  }

  /**
   * 把 `layers` 渲染成面板行。
   *
   * 行是**每次整块重画**（innerHTML），所以事件必须用**委托**绑在容器上：
   * 逐行 addEventListener 在每次重画后都会累积监听器 —— 不报错，
   * 但点一下会触发 N 次（N = 重画次数），表现为"点一次显隐闪两下"。
   */
  function renderLayers() {
    if (els.layerCount) els.layerCount.textContent = String(layers.length);

    if (els.addLayer) {
      /* 到上限就**禁用 + 写清原因**。只把按钮灰掉、不说为什么，
         用户会一直点，然后认为按钮坏了（本项目在别处踩过同样的坑）。 */
      const full = layers.length >= MAX_LAYERS;
      els.addLayer.disabled = full || !canWrite;
      els.addLayer.title = full ? (LAYER_LIMIT_TEXT + '，先删掉不用的图层') : '新建一个空图层，并设为当前图层';
    }
    if (els.removeLayer) {
      /* ⚠ 这里**故意不因为"只剩一层"而禁用**按钮。
         禁用的按钮点不动 → 用户得不到任何理由（理由只能写在 title 里，
         而触摸屏没有 hover）→ 结果是"点了没反应"。改成可点：
         点下去由 removeCurrentLayer() 给出中文原因（"至少要留一个图层…"）。
         这正是"拒绝要带原因"的落实处，禁用只留给"只读角色"这一种真做不了的情况。 */
      els.removeLayer.disabled = !canWrite;
      els.removeLayer.title = layers.length < 2
        ? '至少要留一个图层，不能删掉最后一层'
        : '删除当前图层；层里的元素会迁到相邻的未锁图层（不会丢元素）';
    }
    if (els.relayout) els.relayout.disabled = !diagram;

    if (els.layers) {
      els.layers.innerHTML = layers.map((layer) => {
        const on = layer.id === activeLayer;
        const name = String(layer.name || '未命名图层');
        const id = esc(layer.id);
        const visible = layer.visible !== false;
        const locked = layer.locked === true;
        const audience = layer.audience !== false;
        /* 每层带一个元素数：面板宽 260px 放不下"图层名 12 个"，
           所以放进 title（桌面）+ 提示条（触摸屏，见下面的 layerNote）。
           为什么需要这个数：未归属的元素跟着**当前图层**走，所以"锁了某层却没变化"
           是可能发生的 —— 用户必须能看出"这层里到底有没有东西"。 */
        const count = countInLayer(layer.id);
        /* `autocomplete="off"`：第 66 节的约定对 **JS 拼出来的框**同样有效
           （浏览器不看这个框是谁渲染的）。GIS 的图层面板也是这么写的，
           两边同款，将来抽公共组件时不用改属性。 */
        return '<div class="proc-layer" data-layer-id="' + id + '" aria-current="' + on + '">' +
          '<input autocomplete="off" type="checkbox" data-layer-visible="' + id + '"' +
            ' aria-label="显示图层 ' + esc(name) + '"' + (visible ? ' checked' : '') + '>' +
          '<button type="button" class="proc-layer-name" data-layer-select="' + id + '"' +
            ' title="' + esc(name) + '（' + count + ' 个元素）' + (on ? ' · 当前图层' : '') + '">' +
            esc(name) + '</button>' +
          '<button type="button" class="proc-layer-flag" data-layer-lock="' + id + '"' +
            ' aria-pressed="' + locked + '" aria-label="' + (locked ? '解锁' : '锁定') +
            '图层 ' + esc(name) + '">' +
            '<span class="material-symbols-outlined" aria-hidden="true">' +
            (locked ? 'lock' : 'lock_open') + '</span></button>' +
          '<button type="button" class="proc-layer-flag" data-layer-audience="' + id + '"' +
            ' aria-pressed="' + audience + '" aria-label="观众可见：' + (audience ? '开' : '关') +
            '，图层 ' + esc(name) + '">' +
            '<span class="material-symbols-outlined" aria-hidden="true">' +
            (audience ? 'visibility' : 'visibility_off') + '</span></button>' +
          '</div>';
      }).join('');
    }

    if (els.layerNote) {
      const layer = layerById(activeLayer);
      /* 触摸屏没有 hover：三个开关的状态**必须写出来**，不能只靠图标 + title。
         现场在平板/大屏上就是这么用的，靠悬停才显示的状态在触摸设备上等于不存在。
         元素数也写在这里：它是"为什么锁了这层却没变化"的唯一解释入口。
         ⚠ 这一行必须短：面板只有 ~260px 宽，每多 6 个字就多折一行，
         两行以上的说明会被挤成"一坨灰字"，等于没写。实测 34 字 = 正好两行，
         所以"观众可见"在这个总长里缩写为"观众 ✓/✗"。 */
      els.layerNote.textContent = layer
        ? ('「' + layer.name + '」' + countInLayer(layer.id) + ' 元素 · ' +
           (layer.visible !== false ? '显示' : '已隐藏') +
           ' · ' + (layer.locked ? '已锁定' : '可拖') +
           ' · 观众' + (layer.audience !== false ? '✓' : '✗'))
        : '';
    }
  }

  /**
   * 锁定层的卡片给一个"拖不动"的光标（`.is-layer-locked` 的样式在模板里）。
   *
   * 为什么要有这个视觉：事件级拦截的观感是"拖了没反应"。不给任何提示的话，
   * 用户会以为画布卡住了 / 性能有问题（本项目见过把"拖不动"误报成卡顿的先例）。
   * 只改 DOM 的 class，不动 X6 的 attrs —— 后者会触发一次完整重绘。
   */
  function paintLockCursor(nodeId) {
    if (!graph || typeof graph.findViewByCell !== 'function') return;
    const cell = graph.getCellById(nodeId);
    if (!cell) return;
    try {
      const view = graph.findViewByCell(cell);
      const container = view && view.container;
      if (container && container.classList) {
        container.classList.toggle('is-layer-locked', nodeLocked(nodeId));
      }
    } catch (e) { /* 视图还没建出来 / 已被销毁，下一次重画会补上 */ }
  }

  /**
   * 把图层三态落到画布上 —— **唯一一处**改 cell 可见性的地方。
   *
   * 为什么"锁定"不在这里做：锁定必须走 X6 的 `interacting.nodeMovable`（事件级），
   * **绝不能用 DOM 遮罩**。理由是本项目真踩过的两次：
   *   ① 遮罩会连同滚动、缩放、点击一起吃掉 —— 一块 position:absolute 的透明层
   *      盖上去，下层元素收不到任何事件，于是"锁一个图层"变成"整张图点不动"，
   *      表现是"点击没反应"，查起来完全不像锁的问题（历史上出过
   *      "一个遮罩把全页点击吃掉"的事故）；
   *   ② 用 DOM 盖住 = X6 不知道这些 cell 被隐藏，缩放包围盒还算着它们 ——
   *      "隐藏之后图还是缩得很小"，空白占着位置。
   * 事件级拦截只拒掉"拖动这一个动作"，选中、滚轮缩放、平移、点空白全部正常。
   *
   * ⚠ 这里**刻意不看 audience**：那是"观众可见"，只给大屏只读视图用，
   * 编辑态必须完全不受影响（否则编辑时图会忽然少东西，而这跟当前工作无关）。
   * 它只要能被 serialize() 存下来就算完成职责。
   */
  function applyLayerState() {
    if (!graph || !diagram) return;
    /* ① 节点显隐：走 X6 自己的 setVisible —— 视图层与包围盒一起变 */
    (diagram.nodes || []).forEach((node) => {
      const cell = graph.getCellById(node.id);
      if (!cell || typeof cell.setVisible !== 'function') return;
      try { cell.setVisible(nodeVisible(node.id)); } catch (e) { /* 已销毁 */ }
      paintLockCursor(node.id);
    });
    /* ② 连线：两个端点都可见才画。
       不这样做的后果是"图层一关，图上留下几条连到空处的线"，
       看起来像渲染坏了，而不是"那一层被隐藏了"。 */
    (diagram.edges || []).forEach((edge) => {
      const id = edge.id || ('e-' + edge.source + '-' + edge.target);
      const cell = graph.getCellById(id);
      if (!cell || typeof cell.setVisible !== 'function') return;
      try { cell.setVisible(nodeVisible(edge.source) && nodeVisible(edge.target)); } catch (e) {}
    });
    /* ③ 泳道是按内容**算出来**的（见 laneBands），内容变了必须重算 ——
       否则隐藏一层之后会留下一条没卡片、也没名字的空带子。 */
    layoutLanes();
    summarize();
  }

  /**
   * 图层状态变了：面板重画 + 落到画布 + 存盘（三件事必须一起做）。
   *
   * 漏掉任何一件的后果都是"看起来改了，其实没改"：
   *   漏 renderLayers → 图标不翻，用户以为没点中；
   *   漏 applyLayerState → 状态变了但图上没动静；
   *   漏 scheduleSave → 刷新之后全回来了。
   * 抽成一个函数就是为了让这三件事不可能只做一件。
   */
  function commitLayers(hint) {
    renderLayers();
    applyLayerState();
    if (canWrite) scheduleSave(hint);
    else if (hint) say(hint, true);
  }

  /** 选中图层（只改本地 UI 状态，不写文档，所以只读角色也允许）。 */
  function selectLayer(id) {
    const layer = layerById(id);
    if (!layer) return;
    activeLayer = layer.id;
    renderLayers();
    /* 选中必须留回执：否则用户不知道"新建的元素会落到哪一层"。 */
    say('当前图层：' + layer.name +
        (layer.locked ? '（已锁定：这一层的卡片拖不动）' : '') +
        (layer.visible === false ? '（已隐藏：这一层现在看不见）' : ''));
  }

  /**
   * 显隐开关。
   *
   * ⚠ 绝不能"在图层上盖一层 DOM"来假装隐藏（详见 applyLayerState 的注释）：
   * 遮罩会把滚动/缩放/点击一起吃掉，而且 X6 的包围盒还算着被盖住的 cell。
   * 用 `cell.setVisible(false)` 才是这件事的正解。
   *
   * 泳道**跟着重算**：泳道边界是从"这一层元素的矩形"推出来的（laneBands），
   * 内容少了带子就该缩 —— 不重算会留下一条空带子，读起来像"隐藏没生效"。
   */
  function setLayerVisible(id, visible) {
    const layer = layerById(id);
    if (!layer) return;
    if ((layer.visible !== false) === visible) return;   // 没变就别存盘
    if (!canWrite) { renderLayers(); say('当前角色为只读，图层显隐改不了', true); return; }
    /* 元素数**在改之前**数：改完再数，隐藏的那一层就已经数到 0 了
       （判据是"可见即算"，所以个数必须是改动前的快照）。 */
    const count = countInLayer(layer.id);
    layer.visible = visible;
    commitLayers('图层「' + layer.name + '」' + (visible ? '已显示' : '已隐藏') +
      '：' + count + ' 个元素（卡片、连线、泳道一起重排）' +
      (count ? '' : ' · 这层本来是空的') + '，正在保存…');
  }

  /**
   * 锁定开关（事件级，见 applyLayerState 的注释）。
   *
   * **不能把所有图层都锁上**：锁光之后这张图上的任何卡片都拖不动，
   * 而面板上没有任何地方写着"去解开一层"。判据放在"要锁"这一侧 ——
   * 比事后检测简单，也不会出现"锁完了才发现拖不动"。
   */
  function toggleLayerLock(id) {
    const layer = layerById(id);
    if (!layer) return;
    if (!canWrite) { renderLayers(); say('当前角色为只读，图层锁定改不了', true); return; }
    if (!layer.locked) {
      const wouldRemain = layers.some((other) => other.id !== id && !other.locked);
      if (!wouldRemain) {
        say('不能把所有图层都锁上：至少要留一个未锁定的图层，否则图上的卡片再也拖不动', true);
        return;
      }
      layer.locked = true;
    } else {
      layer.locked = false;
    }
    /* 锁定**在画面上没有可见变化**（只是拖不动），所以回执必须说清"影响了几个元素"：
       不说的话，用户锁了一个空层、发现"没变化"，会以为锁定功能坏了。 */
    const count = countInLayer(layer.id);
    commitLayers('图层「' + layer.name + '」' +
      (layer.locked
        ? '已锁定：' + count + ' 个元素拖不动（选中/缩放照常）'
        : '已解锁：' + count + ' 个元素可以拖') +
      (count ? '' : ' · 这层本来是空的，新元素会跟着当前图层进来') +
      '，正在保存…');
  }

  /**
   * 观众开关。
   *
   * ⚠ 这是一个**在编辑态不产生任何视觉变化**的开关（设计如此，不是没做完）：
   * 它只决定大屏只读视图要不要显示这一层。所以必须**明说**一句 ——
   * 用户点了一下图没变，如果没有任何回执，他会以为按钮坏了。
   * 本项目对"静默变化"的判据是同一套：宁可多说一句，不要让人猜。
   */
  function toggleLayerAudience(id) {
    const layer = layerById(id);
    if (!layer) return;
    if (!canWrite) { renderLayers(); say('当前角色为只读，观众可见改不了', true); return; }
    layer.audience = (layer.audience === false);   // 取反：false -> true，其余 -> false
    commitLayers('图层「' + layer.name + '」观众' + (layer.audience ? '可见' : '不可见') +
      '（编辑态不变，只影响大屏只读视图），正在保存…');
  }

  /**
   * 生成图层 id。
   *
   * 为什么不用 `crypto.randomUUID`（GIS 那边是那么写的）：
   * 它在**非安全上下文**下根本不存在 —— 厂区内网多半是以 IP 直接访问的
   * 明文 http（形如 192.168.x.x），这时它是 undefined，
   * 一点"新建图层"就抛 "crypto.randomUUID is not a function"，
   * 而这条错和图层毫无关系。
   * 这里用"时间戳 + 随机后缀"，只含字母数字：后端 `_ident` 不许空白与引号
   * （id 会被拼进 CSS 选择器与 URL），同一次会话里唯一就够了。
   */
  function newLayerId() {
    let id = '';
    do {
      id = 'L' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
    } while (layerById(id));
    return id;
  }

  /** 新建图层（并设为当前图层 —— 用户点"新建"就是为了往新层里放东西）。 */
  function addLayer() {
    if (!canWrite) { say('当前角色为只读，不能新建图层', true); return; }
    if (layers.length >= MAX_LAYERS) {
      say(LAYER_LIMIT_TEXT + '（后端同一上限），先删掉不用的图层再新建', true);
      return;
    }
    const id = newLayerId();
    layers.push({id, name: '图层 ' + (layers.length + 1), visible: true, locked: false, audience: true, opacity: 1});
    activeLayer = id;
    commitLayers('已新建图层「' + layerById(id).name + '」并设为当前图层，正在保存…');
  }

  /**
   * 删除当前图层 —— **元素不删，迁到相邻的未锁图层**。
   *
   * 为什么不连元素一起删：用户点的是"删图层"，不是"删这层的图元"。
   * 真要删元素是另一个动作，而且必须带确认（本项目"删父级"那次事故
   * 就是没确认：按一下 Delete，元素数 12 → 1）。
   * 为什么必须是"相邻"：相邻符合"这片区域从哪来、到哪去"的直觉；跨好几层迁，
   * 用户下一次找元素会找不到，而这里没有撤销。
   */
  function removeCurrentLayer() {
    if (!canWrite) { say('当前角色为只读，不能删除图层', true); return; }
    if (layers.length < 2) {
      say('至少要留一个图层，不能删掉最后一层（删了图上的元素就没有归属了）', true);
      return;
    }
    const index = layers.findIndex((layer) => layer.id === activeLayer);
    if (index < 0) return;
    const victim = layers[index];
    const target = layers
      .filter((layer) => layer.id !== victim.id && !layer.locked)
      .sort((a, b) => Math.abs(layers.indexOf(a) - index) - Math.abs(layers.indexOf(b) - index))[0];
    if (!target) {
      /* 没有可迁移目标就**拒绝**：其余层都锁着的时候，
         迁过去等于把元素放进一个拖不动的层，等于"悄悄地删掉"它的可编辑性。 */
      say('没有可迁移的目标图层：其余图层都被锁定了。先解锁一个图层，再删这一层', true);
      return;
    }

    /* 迁移前先数：**数的是"用户看到的这层里有几个元素"**（判据与保存一致）。
       为什么不数"文档里 layer_id === victim 的条数"：新文档里所有元素都还没有
       layer_id（要等第一次保存才写），那样数出来是 0，回执会写成
       "已删除图层「图层 3」：其中 0 个元素已迁到…"，而画面上 24 个元素明明被迁走了 ——
       数字和事实不符的回执比没有回执更坏。 */
    const moved = countInLayer(victim.id);
    /* ① 本地归属（显隐/锁定判断用）
       ② 文档里的元素（可能还有**别的路线**的元素挂在这一层 —— 图层是整份
          文档共用的）。留一个指向已删图层的 layer_id，后端 400 会说
          "layer_id 不存在于 process.layers"，而用户刚做的是"删图层"，
          两件事对不上，现场根本联想不到。 */
    layerOf.forEach((layerId, nodeId) => {
      if (layerId === victim.id) layerOf.set(nodeId, target.id);
    });
    const doc = (typeof ctx.getDocument === 'function') ? ctx.getDocument() : null;
    const elements = (doc && doc.process && doc.process.elements) || {};
    (elements.nodes || []).forEach((node) => {
      if (node && node.layer_id === victim.id) node.layer_id = target.id;
    });
    (elements.edges || []).forEach((edge) => {
      if (edge && edge.layer_id === victim.id) edge.layer_id = target.id;
    });

    layers = layers.filter((layer) => layer.id !== victim.id);
    activeLayer = target.id;
    commitLayers('已删除图层「' + victim.name + '」：其中 ' + moved + ' 个元素已迁到「' +
      target.name + '」（元素没有被删除），正在保存…');
  }

  /**
   * 「重新布局」：清掉**本图**元素的手摆位置，回到后端给的坐标。
   *
   * 为什么必须有这个按钮：手摆位置是**粘的** —— savedPositions 里有坐标就
   * 一律用保存的（见 draw 里"人排的版不能被下次生成覆盖"那条）。副作用是：
   * 后端改了排布算法（M1 把 x 改成按工序在整条路线上的 `rank` 算、真正分层）
   * 之后，老图**永远看不到新布局**，因为每个元素都还挂着手摆坐标。
   * 所以必须留一个显式的"忘掉手摆"入口 —— 而且它不能是隐式的：
   * 拖了半小时的排版被一次刷新清掉，是最招人恨的那种"贴心"。
   *
   * ⚠ 只清位置，**不清图层归属**：图层是"这片区域属于谁"的业务表达，
   * 与"卡片摆在哪"是两件事。一起清掉等于顺手删了用户的图层分工。
   * ⚠ 也**绝不自己算 x**：rank 布局（`x = rank × (200+58)`）只由后端
   * `mdm/views.py::route_config_graph` 算。前端再算一遍必然与后端不一致，
   * 表现就是"拖一下跳一下"，而且没有任何报错。
   *
   * ⚠ 函数名带 FromBackend：本文件里已经有一个 `relayout()`（容器尺寸变了让
   * X6 重算视口，见放大/还原那一段）。两个同名函数在同一个作用域里，
   * **后声明的会静默覆盖前一个** —— 不报错、不警告，表现为"放大之后图不重算了"，
   * 而这种"另一个功能的 bug"极难联想到是重名造成的。
   */
  function relayoutFromBackend() {
    if (!diagram) { say('还没有打开组态图，没有可重排的内容', true); return; }
    const ids = new Set((diagram.nodes || []).map((node) => String(node.id)));
    let dropped = 0;
    ids.forEach((id) => { if (savedPositions.delete(id)) dropped++; });
    /* 重画：savedPositions 已经清空，draw() 会退回「契约给的坐标」 */
    draw(diagram);
    const message = '已清掉 ' + dropped + ' 个手摆位置，按工艺顺序重新布局';
    if (canWrite) scheduleSave(message + '，正在保存…');
    else say(message + '（当前角色为只读，重排结果不会保存）');
  }

  /* --------------------------------------------------------- 路线下拉 */

  async function loadRoutes(force) {
    if (routeList && !force) return routeList;

    /* ⚠ **`page_size` 不可信 —— 判断「取完了」的唯一依据是 `next` 为空。**
       实测 2026-10-29：`?page_size=200` 只回 20 条，`count` 39、`next` 非空。
       原因是后端用的 DRF 默认 PageNumberPagination 且没配 page_size_query_param，
       所以 `page_size` 被**静默忽略**（不报错、不 400）。
       我第一版信了参数没看 `next`，后果是 39 条路线只出现 20 条 ——
       剩下 19 条在下拉里**根本不存在**，而"我那条路线在不在下拉里"
       会被用户直接读成"这功能对我没用"。这类错不报错，只能靠翻页兜住。

       翻页必须带自己的守卫：`next` 万一是永不收敛的（后端 bug），
       没有上限就是死循环，界面表现为"选个路线卡死"。50 页 × 20 = 1000 条，
       远超过这张图 200 节点的上限，够用。 */
    const items = [];
    const seen = new Set();
    let path = ROUTE_LIST + '?page_size=200';
    let guard = 0;
    while (path && guard++ < 50) {
      const page = await call(path);
      const rows = Array.isArray(page) ? page : (page.results || page.items || []);
      if (!Array.isArray(rows) || !rows.length) break;
      rows.forEach((row) => {
        if (!row || row.id === undefined || row.id === null) return;
        const id = String(row.id);
        /* 去重：翻页期间如果有人新建了路线，同一行会在两页里各出现一次，
           重复 option 会让"选中的是哪条"变得含混。 */
        if (seen.has(id)) return;
        seen.add(id);
        items.push(row);
      });
      const next = Array.isArray(page) ? '' : (page.next || '');
      /* `next` 是后端按请求 Host 拼出来的**绝对 URL**：只留 path+query 再发，
         避免反向代理 / 换域名后 Host 对不上导致跨域或打到错的环境。 */
      path = next ? String(next).replace(/^https?:\/\/[^/]+/i, '') : '';
    }
    routeList = items;
    return items;
  }

  function paintRoutes(items) {
    if (!els.select) return;
    const previous = els.select.value;
    els.select.innerHTML = '<option value="">请选择工艺路线</option>' + items.map((route) => {
      /* 「未配全」直接写在选项文字里：选之前就该知道这条路线画出来是残缺的，
         否则用户会先怀疑"图没生成全"，再回去查工序，多绕两圈。 */
      const tail = route.chain_ok === false ? ' · 未登记工序' : '';
      return '<option value="' + esc(String(route.id)) + '">' +
        esc(route.code || '') + ' · ' + esc(route.name || '') +
        (route.version ? ' · ' + esc(route.version) : '') + tail + '</option>';
    }).join('');
    els.select.value = previous && [...els.select.options].some((o) => o.value === previous)
      ? previous : '';
  }

  /* --------------------------------------------------------------- 建图 */

  /** 把 X6 的三类 HTML 节点形状注册一次（全局注册表，重复注册会抛）。 */
  let shapesReady = false;
  function ensureShapes() {
    if (shapesReady) return;
    const X6 = window.X6;
    const HTMLShape = X6 && X6.Shape && X6.Shape.HTML;
    /* 被裁剪过的 X6 构建里可能没有 Shape.HTML —— 那就退回默认矩形节点
       （功能不降级，只是没有卡片排版）。宁可难看，不能白屏。 */
    if (!HTMLShape || typeof HTMLShape.register !== 'function') { shapesReady = true; return; }
    HTMLShape.register({
      shape: SHAPE_STEP, width: NODE_W, height: NODE_H,
      /* effect: ['data'] —— 节点 data 变了就重渲染卡片内容。
         M0 的数据从不原地变，但保留它是为了让后面"实时状态刷到卡片上"只改 data。 */
      effect: ['data'],
      html: (cell) => stepCard((cell.getData() || {}).node || {}),
    });
    HTMLShape.register({
      shape: SHAPE_POOL, width: NODE_W, height: POOL_H,
      effect: ['data'],
      html: (cell) => poolCard((cell.getData() || {}).node || {}),
    });
    HTMLShape.register({
      shape: SHAPE_MACHINE, width: NODE_W, height: POOL_H,
      effect: ['data'],
      html: (cell) => machineCard((cell.getData() || {}).node || {}),
    });
    HTMLShape.register({
      shape: SHAPE_LANE, width: NODE_W, height: 160,
      effect: ['data'],
      html: (cell) => {
        const payload = cell.getData() || {};
        /* 带子高度决定竖排标签能放几个字，所以必须把尺寸传下去 ——
           形状的 html() 拿不到"外面算好的高度"，只能在调用时从 cell 现读。 */
        const size = (typeof cell.getSize === 'function') ? cell.getSize() : null;
        return laneCell(payload.lane || {}, payload.warn === true, payload.alt === true,
                        size ? size.height : 0, payload.hint || '');
      },
    });
    shapesReady = true;
  }

  function hasHtmlShapes() {
    const X6 = window.X6;
    return !!(X6 && X6.Shape && X6.Shape.HTML && typeof X6.Shape.HTML.register === 'function');
  }

  function disposeGraph() {
    if (!graph) return;
    try { graph.dispose(); } catch (e) { /* 已销毁 */ }
    graph = null;
    /* 兜底清场（app.js 踩过的坑）：dispose 失败时旧图会留在原地，
       和新图叠在一起，表现为"节点重影、箭头乱飞"。 */
    if (els.canvas) {
      els.canvas.querySelectorAll('.x6-graph').forEach((node) => node.parentNode && node.parentNode.removeChild(node));
    }
  }

  /** 节点边框/底色的统一配方（选中、质检、池、机台各一套）。 */
  function bodyAttrs(kind, tone) {
    if (kind === 'step') {
      return {
        fill: tone.panel,
        stroke: tone.lineStrong,
        strokeWidth: 1.5,
        rx: 8, ry: 8,
      };
    }
    if (kind === 'machine_pool') {
      /* 池卡片：底色用 --panel-2（比工序卡片低一档），虚线边框 ——
         它不是流程里的一站，视觉重量必须低于工序卡片。
         虚线读作"这是一个集合/可选项"，实线读作"这是一个确定的实体"。 */
      return {
        fill: tone.panel2,
        stroke: tone.line,
        strokeWidth: 1,
        strokeDasharray: '4 3',
        rx: 8, ry: 8,
      };
    }
    if (kind === 'machine') {
      /* 机台卡片：与池同一档重量，但用**细实线**（一台确定的设备 vs 一个可用集合）。
         为什么重量也要低于工序：它挂在工序旁边，是"这台工序用哪台机"的注脚，
         一旦画得和工序一样重，读图的人会把机台列当成"又一段工艺"。 */
      return {
        fill: tone.panel2,
        stroke: tone.line,
        strokeWidth: 1,
        rx: 8, ry: 8,
      };
    }
    /* 泳道：底色/描边都交给 CSS（.proc-lane-body），body 矩形完全透明。
       为什么不再让 X6 画一遍：泳道要"标签 + 底块"两段排版，
       X6 的矩形只有一个，套不上。 */
    return {fill: 'transparent', stroke: 'transparent', strokeWidth: 0};
  }

  function draw(data) {
    const X6 = window.X6;
    const tone = palette();
    ensureShapes();
    disposeGraph();

    const html = hasHtmlShapes();
    const graphInstance = new X6.Graph({
      container: els.canvas,
      autoResize: true,
      background: {color: 'transparent'},
      /* 网格用 CSS 底纹（模板里画的），X6 的关掉 —— 两套网格会起摩尔纹 */
      grid: {visible: false},
      panning: {enabled: true, eventTypes: ['leftMouseDown']},
      /* 组态图常在 1366×768 的工控机上看，默认 1:1 会看不全，允许缩到 0.2；
         上限 1.6：再放大只是把 12px 的字拉成糊的字。 */
      mousewheel: {enabled: true, zoomAtMousePosition: true, minScale: 0.2, maxScale: 1.6},
      /* 只读边界的实现处：不许拉线、不许从端口连线、不许连到边/空处。 */
      connecting: {
        allowBlank: false, allowLoop: false, allowMulti: false,
        allowNode: false, allowEdge: false, allowPort: false,
        highlight: false,
      },
      /* 画布级交互：节点可拖（这是唯一允许的编辑），边的一切编辑关掉。
         M0 不做撤销，所以也没有 history。
         ⚠ `nodeMovable` 从布尔值改成**函数**（M1 图层锁定）：
           布尔值只能表达"全局能不能拖"，而锁定是**逐图层**的。
         X6 的判定链是 `view.can('nodeMovable')` → 若 interacting.nodeMovable
           是函数就以 (view) 调它，返回值 `!== false` 即允许。
         所以这里拿到的是被按下的那个节点的 View，`view.cell` 就是节点。
         为什么不用 DOM 遮罩实现锁定 —— 见 applyLayerState() 顶部的两条事故记录：
         遮罩会连同滚动、缩放、点击一起吃掉，反而把"选中/看细节"这些正常操作废掉。 */
      interacting: {
        nodeMovable: (view) => {
          if (!canWrite) return false;          // 只读角色：连拖位置都关掉
          const cell = view && view.cell;
          if (!cell) return false;
          return !nodeLocked(cell.id);          // 锁定图层的节点：拖不动，其余照常
        },
        edgeMovable: false,
        edgeLabelMovable: false,
        arrowheadMovable: false,
        vertexMovable: false,
        vertexAddable: false,
        vertexDeletable: false,
        useEdgeTools: false,
      },
    });
    graph = graphInstance;

    /* ---- ① 泳道（先加，zIndex 最低，永远在最底下） ---- */
    /* 未分车间那句解释的**原文**（含"图中第 2 道"和哪道工序没填）：
       竖排标签装不下时它就是 title，桌面悬停能看全；黄条则是常驻版。 */
    const warnHint = ((data.meta && data.meta.warnings) || [])
      .filter((text) => /未(分|填|指定)车间/.test(String(text))).join(' ');
    bands = laneBands(data);
    bands.forEach((band) => {
      const width = (band.x1 - band.x0) + LANE_LABEL_W;
      graphInstance.addNode({
        id: LANE_ID(band.lane.workshop),
        shape: html ? SHAPE_LANE : 'rect',
        x: band.x0 - LANE_LABEL_W,
        y: band.y0,
        width,
        height: Math.max(1, band.y1 - band.y0),
        zIndex: -10,
        attrs: html ? bodyAttrs('lane', tone) : {
          /* 没有 HTML 形状时的兜底：只靠一条顶边 + 极浅底色，和 CSS 版同构 */
          body: {fill: band.index % 2 === 1 ? tone.panel2 : 'transparent',
                 stroke: 'transparent', strokeWidth: 0},
        },
        /* hint = 后端 warnings 里解释"为什么夹在中间"的那句原文；
           与泳道一一对应不了（那句里提的是工序名不是车间名），
           所以取"所有未分车间类警告"拼起来 —— title 是悬停提示，宁可多说不少说。 */
        data: {lane: band.lane, warn: band.warn, alt: band.index % 2 === 1,
               hint: band.warn ? warnHint : ''},
        /* 泳道不参与任何交互：它不是"元素"，是背景参照物。
           允许拖它 = 允许把参照物拖走，之后这张图就没法读了。 */
        interactive: false,
      });
    });

    /* ---- ② 工序 / 机台池 / 单台机台 ----
       三种 `type` 的**视觉重量必须分开**，否则一眼读过去全是"工序"：
         step         → 实框卡片（流程里的一站，最重）
         machine_pool → 虚线浅底小卡（"可用的集合"，不是一站）
         machine      → 细实线浅底小卡（一台具体设备，挂在某道工序上） */
    const known = new Set();
    (data.nodes || []).forEach((node) => {
      const saved = savedPositions.get(node.id);
      /* 位置优先级：**存过的位置 > 契约给的默认位置**。
         契约每次都由路线 seq 重新算（它是"有哪些工序、什么顺序"的真相），
         但用户拖过的位置是排版意图，不能被下一次生成覆盖。
         ⚠ 前端**一个字都不算 x**：M1 起后端按全局列号排（工序 `x = rank*258`，
         机台排在"所有工序列右侧的独立列带"）。前端若再算一遍，两处算法必然
         会分叉，表现就是"拖一下跳一下"，而且没有任何报错。 */
      const x = saved ? saved.x : node.x;
      const y = saved ? saved.y : node.y;
      const w = node.w || NODE_W;
      const isPool = node.type === 'machine_pool';
      const isMachine = node.type === 'machine';
      /* 高度兜底按类型给：机台与池都是 48 高的小卡（契约里已给 h，这里只是兜底） */
      const h = node.h || ((isPool || isMachine) ? POOL_H : NODE_H);
      const shape = isPool ? SHAPE_POOL : (isMachine ? SHAPE_MACHINE : SHAPE_STEP);
      const kind = isPool ? 'machine_pool' : (isMachine ? 'machine' : 'step');
      known.add(node.id);
      graphInstance.addNode({
        id: node.id,
        shape: html ? shape : 'rect',
        /* z-order：工序在机台/池**之上**（压线时让"主体"盖住"附属"） */
        x, y, width: w, height: h,
        zIndex: (isPool || isMachine) ? 8 : 10,
        attrs: html ? bodyAttrs(kind, tone) : {
          body: {fill: tone.panel, stroke: tone.lineStrong, strokeWidth: 1.5, rx: 8, ry: 8},
          /* 没有 HTML 形状时的兜底文字（否则矩形是空的） */
          label: {text: node.label || node.id, fill: tone.text, fontSize: 13},
        },
        data: {node},
        /* 机台/池也只能拖位置：机台归属是主数据，图上不提供改的机会 */
        interactive: canWrite,
      });
    });

    /* ---- ③ 连线 ---- */
    const seen = new Set();
    (data.edges || []).forEach((edge) => {
      const source = String(edge.source), target = String(edge.target);
      /* 悬空边（指向不存在的节点）不画：只可能是"删了节点留着边"，
         画出来是一条连到坐标 0,0 的线，反而更难查。 */
      if (!known.has(source) || !known.has(target) || source === target) return;
      const key = edge.type + ':' + source + '>' + target;
      if (seen.has(key)) return;
      seen.add(key);
      const assign = edge.type === 'assign';
      /* 锚点要按"目标在不在下一排"分两种，否则正交路由会把竖线画在卡片上：
         实测 route 9 的 提手 → 凹印（跨两条泳道）默认从节点**边界**出线，
         路由器挑了一条 x≈160（正落在 200 宽的卡片里）的竖线，
         于是那根线直接穿过「该车间 80 台可用」这张池卡片。
         显式指定锚点后：往下走的线从「底边」出、到「顶边」进，
         竖线只会走两排之间的**空隙**，横线走在泳道分隔线上 ——
         这是几何上的必然结果，不是碰巧好看。
         判据用 y 差 20px 而不是 != ：卡片被拖了几像素的抖动不该改走线方式。 */
      const from = (data.nodes || []).find((n) => n.id === source);
      const to = (data.nodes || []).find((n) => n.id === target);
      const downward = !!from && !!to && to.y > from.y + 20;
      graphInstance.addEdge({
        id: edge.id || ('e-' + source + '-' + target),
        source: {cell: source, anchor: downward ? 'bottom' : 'right'},
        target: {cell: target, anchor: downward ? 'top' : 'left'},
        zIndex: 1,
        /* orth 路由自动避让节点，rounded 把直角磨圆（工业流程图惯例） */
        connector: {name: 'rounded', args: {radius: 10}},
        router: {name: 'orth', args: {padding: 16}},
        attrs: {
          line: {
            /* 物料流 = 实线 + 实心箭头；分派 = 虚线 + **无箭头**。
               为什么分派边不能有箭头：它表达的是"这道工序在哪台机上做"，
               是**从属关系**，不是"料从这里流到那里"。带箭头会被读成
               又一条物料路径，于是 5 道工序的图看起来像有两条并行产线。 */
            stroke: assign ? tone.text3 : tone.accent,
            strokeWidth: assign ? 1.5 : 2,
            strokeDasharray: assign ? '6 4' : null,
            strokeLinecap: 'round',
            /* ⚠ marker 名只能是 X6 注册表里的那几个：
               block / circle / circlePlus / classic / cross / diamond / ellipse / path。
               写成 "arrow"（JointJS 的叫法）X6 **不报错**，只是不生成箭头 ——
               表现是"线画出来了但一个箭头都没有"，极难排查。
               app.js 里为这条留了长注释，这里照抄结论。 */
            targetMarker: assign ? null : {name: 'block', width: 12, height: 12},
          },
        },
        data: {edge},
        interactive: false,
      });
    });

    /* ---- ④ 拖完保存 ---- */
    graphInstance.on('node:moved', (e) => {
      const node = e && e.node;
      if (!node) return;
      const id = String(node.id);
      /* 泳道节点的坐标是我自己按内容算的（layoutLanes），它移动也会发这个事件；
         不挡住的话会变成"改坐标 -> 触发保存 -> 再算坐标"的自激循环。 */
      if (id.startsWith('lane:')) return;
      if (movedGuard) return;
      if (!diagram || !(diagram.nodes || []).some((n) => n.id === id)) return;
      const pos = node.getPosition();
      savedPositions.set(id, {x: Math.round(pos.x), y: Math.round(pos.y)});
      /* 卡片挪了，它所在泳道的带子要跟着长/缩 —— 否则拖出泳道之后，
         卡片会漂在一块没有名字的底色外面。 */
      layoutLanes();
      scheduleSave();
    });

    /* ---- ⑤ 选中态：只画一圈描边，不做别的（M0 没有属性面板可开） ---- */
    graphInstance.on('node:click', (e) => {
      const node = e && e.node;
      if (!node) return;
      paintSelection(String(node.id));
    });
    graphInstance.on('blank:click', () => paintSelection(''));

    /* ---- ⑥ 把图层的三态落到刚建好的 cell 上 ----
       必须放在所有 cell 建完之后：applyLayerState 要按 id 找 cell，
       找不到的会**静默跳过**（这是它刻意的容错，但也意味着"提前调用"不报错、
       只是什么都不做 —— 那种 bug 看起来像"显隐开关第一次点没反应"）。 */
    renderLayers();
    applyLayerState();

    /* 按**当前模式**落视图，而不是每次都 fit：
       换主题会重画整张图（颜色是读 token 画进 SVG 的），如果这里无脑 fit，
       用户在可读档看东西，一切主题就被缩回缩略图 —— 典型的"系统乱动"。 */
    applyView(viewMode);
    summarize();
    reflowEmpty();
  }

  /**
   * 视图模式：'fit' = 整图（窄栏下就是缩略图）；'readable' = 可读倍率（可能横向超出）。
   *
   * 为什么必须做成**显式两态 + 用户可切**，而不是替他选一个：
   * 左栏可用宽 256px、内容 512px —— "看全"和"看清"在这个宽度里**数学上不能同时满足**。
   * 系统硬选一个的结果必然是"要么字太小、要么图被切，而且用户不知道为什么"。
   * 所以：默认整图（并如实说"这是缩略图"），首次打开自动切一次可读档，
   * 之后完全听用户的 —— 「适应视图」回全貌、「放大」铺满窗口。
   */
  let viewMode = 'fit';
  /** 自动放大只做一次。用户按过「适应视图」之后，系统不许再自作主张放回去。 */
  let autoZoomedOnce = false;
  /** 进放大态之前的模式，收起时还原（否则"放大->还原"会把用户的可读档吃掉）。 */
  let viewModeBeforeExpand = '';

  /** 选中：把被选节点的 border 换成 accent。只改 attrs，不重建图（不丢视野）。 */
  let selectedId = '';
  function paintSelection(id) {
    if (!graph || !diagram) { selectedId = id; return; }
    const tone = palette();
    const paint = (nodeId, on) => {
      const cell = graph.getCellById(nodeId);
      if (!cell || typeof cell.attr !== 'function') return;
      const node = (diagram.nodes || []).find((n) => n.id === nodeId);
      if (!node) return;
      const isPool = node.type === 'machine_pool';
      try {
        cell.attr('body/stroke', on ? tone.accent : (isPool ? tone.line : tone.lineStrong));
        cell.attr('body/strokeWidth', on ? 2.5 : (isPool ? 1 : 1.5));
      } catch (e) { /* 已销毁 */ }
    };
    if (selectedId) paint(selectedId, false);
    selectedId = id;
    if (id) paint(id, true);
  }

  /**
   * 按**当前**卡片坐标重算泳道带子的位置与高度。
   *
   * 为什么拖动后要重算：泳道是"这个车间的元素占的那块地"。
   * 卡片拖到别的车间去了，两个泳道的范围都变了 —— 不重算的话，
   * 图上会出现"卡片漂在泳道外面"或"泳道空着一大块"。
   * 重算的输入始终是契约 + 当前坐标，没有第三份状态。
   *
   * ⚠ 只拿**可见**节点当输入（M1 图层显隐）：
   *   隐藏一整层之后，如果还按"所有节点"算，那些看不见的卡片占的地会被
   *   算进带子里 —— 表现是一条空带子悬在图上（还占着点击命中区），
   *   用户会以为"隐藏没生效"。判据用图层显隐（nodeVisible），
   *   **不用 X6 的 cell 可见性**：后者是"结果"，拿结果当输入会随实现漂。
   */
  function layoutLanes() {
    if (!graph || !diagram) return;
    /* 用当前坐标伪造一份 nodes 快照给 laneBands()，让几何算法只写一处 */
    const live = (diagram.nodes || []).filter((n) => nodeVisible(n.id)).map((n) => {
      const cell = graph.getCellById(n.id);
      if (!cell) return n;
      const pos = cell.getPosition();
      const size = cell.getSize();
      return Object.assign({}, n, {x: pos.x, y: pos.y, w: size.width, h: size.height});
    });
    const next = laneBands(Object.assign({}, diagram, {nodes: live}));
    movedGuard = true;
    try {
      next.forEach((band) => {
        const cell = graph.getCellById(LANE_ID(band.lane.workshop));
        if (!cell) return;
        /* 契约里本来有元素、现在一个不剩 = 被图层隐藏了 → 整条带子一起收起来。
           契约里本来就没有元素（空泳道）→ 保留最小高度带子：那是
           "这个车间还没配工序"的信号，不能因为看不见就消失。
           两种"空"必须分开处理，合成一个判断的话，空泳道会连带消失，
           用户就再也看不到"这个车间漏了"的提示。 */
        const hadMembers = ((band.lane.step_ids || []).length > 0) ||
                           ((band.lane.machine_count || 0) > 0);
        if (typeof cell.setVisible === 'function') {
          try { cell.setVisible(!(band.empty && hadMembers)); } catch (e) {}
        }
        cell.position(band.x0 - LANE_LABEL_W, band.y0);
        cell.size((band.x1 - band.x0) + LANE_LABEL_W, Math.max(1, band.y1 - band.y0));
      });
      bands = next;
    } finally {
      /* 用 microtask 复位：X6 的 node:moved 是**同步**派发的，
         position() 返回后事件已经发完了，所以这里复位是安全的、不会漏事件。 */
      Promise.resolve().then(() => { movedGuard = false; });
    }
  }

  /**
   * 全部节点的并集矩形（图内坐标）。
   *
   * 谁在用：泳道背景带的边界（laneBands）与"内容多大"的实测读数。
   * 自适应不依赖它（那是框架的活，见 fit()），但**必须留一份自己的几何**：
   * 泳道边界不能跟着框架的包围盒走 —— 那个盒子里混着泳道自己，
   * 而泳道高度又是从卡片算出来的，两边互为输入就会漂。
   *
   * ⚠ 一条实测记录（免得下一个人重走一遍）：
   *   route 9 的契约坐标是 3 条泳道 × 2 列，并集 = **512×448**
   *   （含左侧竖排标签的 26px 与上下 12px 留白），
   *   不是"5 道工序排成一条 1000px 的长链"—— 每道工序各占一条泳道的一列。
   *   左栏 258px 宽时等比缩放 = 232/512 = **0.449 倍**，14px 的字只剩 6.3px
   *   —— 这就是"必须提供放大"的量化理由。
   */
  function contentRect() {
    if (!graph) return null;
    const rects = graph.getNodes().map((node) => {
      const pos = node.getPosition(), size = node.getSize();
      return {node, x: pos.x, y: pos.y, w: size.width, h: size.height};
    })
      /* 只算**看得见**的节点（M1 图层显隐）：隐藏一层之后，那批 cell 的坐标
         还在（只是不画），把它们算进包围盒就会出现
         "画布空的，提示条却说'右侧超出可拖动'/'缩略图 0.45 倍'" ——
         一句和事实相反的读数，比没有读数更糟（这也是本文件反复踩的那一类）。 */
      .filter((r) => {
        const visible = (typeof r.node.isVisible === 'function') ? r.node.isVisible() : true;
        return visible && r.w > 0 && r.h > 0;
      });
    if (!rects.length) return null;   // 全隐藏 = 没有内容，别硬编一个包围盒出来
    const minX = Math.min(...rects.map((r) => r.x));
    const minY = Math.min(...rects.map((r) => r.y));
    const maxX = Math.max(...rects.map((r) => r.x + r.w));
    const maxY = Math.max(...rects.map((r) => r.y + r.h));
    return {x: minX, y: minY, w: maxX - minX, h: maxY - minY};
  }

  /** 自适应留白（像素）。12 是"贴着框"和"明显没画满"之间的临界，肉眼一分能分辨。 */
  const FIT_PAD = 12;
  /**
   * 自适应最多放到几倍。
   *
   * 左栏 1 倍封顶：258px 宽时反正只能缩到 0.45，封顶是防"一个节点被拉满屏"。
   * 放大态 1.5 倍：1440 宽的窗口里把 512 宽的图放在 1 倍，四周全是空白，
   * 而放大态的用途就是"看得清/投屏讲"——1.5 倍下 14px 标题 = 21px，站着也读得出。
   * 再大就变成"把字拉大"而不是"看清结构"了。
   */
  const FIT_MAX = 1, FIT_MAX_EXPANDED = 1.5;

  /**
   * 可读倍率。0.8 的算法：标题 14px -> 11.2px、副标题 12px -> 9.6px。
   * 中文正文的"能读"门槛在 11px 上下，所以 0.8 是"标题能扫、副标题勉强"的档。
   * 为什么不是 1.0：1.0 时内容 512px，左栏只有 256px，一屏只剩半张图 ——
   * 那是"看清一道工序"，不是"看懂一条流程"。0.8 是这两者之间的折中档。
   */
  const READABLE_SCALE = 0.8;
  /**
   * 低于这个倍率就认定"不可读"，首次打开自动切到可读档。
   * 0.6 的来处：0.6 × 14px = 8.4px，比这个还小就不是"字小"而是"没有字"。
   * 反过来，栏宽拖到 420px 以上时等比缩放自然 > 0.6，这时**不该**再自动放大
   * （整图本来就清楚，再放大会白白裁掉两边）—— 所以这是下限而不是目标值。
   */
  const AUTO_ZOOM_BELOW = 0.6;

  /**
   * 当前缩放倍数。
   *
   * 两个坑都实测过，别再踩：
   *  ① `graph.zoom()` 不带参**恒返回 1**（X6 2.x 里它不做 getter），
   *     拿它当"现在几倍"会在提示条上印"当前 1.00 倍"而画面明明缩到一半；
   *  ② `graph.matrix()` 返回的是浏览器**原生 SVGMatrix**，它的 `.a` 文档上是
   *     缩放系数，但 Chromium 下实测读到 1，而同一个对象的 `m[0]` 是 0.449
   *     （两者本该相等）。所以取**数字下标** m[0]，`.a` 只作兜底。
   * 一个会主动说谎的读数比没有读数更糟 —— 这条注释就是防止下一个人改回去。
   */
  /**
   * 当前缩放倍数 —— **只认 DOM 上的真实变换**。
   *
   * 两个"看起来对、其实是假的"来源，都实测过，别再踩：
   *  ① `graph.zoom()` 不带参**恒返回 1**（X6 2.x 里它不做 getter）；
   *  ② `graph.matrix()` 返回浏览器原生 **SVGMatrix**，`.a` 在 Chromium 下读到 1
   *     而 `m[0]` 是 0.449（两者本该相等）；更坑的是**给它设值不落到视图上**：
   *     `graph.matrix([1,0,0,1,503,182])` 之后读回来是 503，可
   *     `.x6-graph-svg-viewport` 上的 transform 还是 `matrix(1,0,0,1,0,0)` ——
   *     图一动不动。也就是说它是"存储"，不是"画布"。
   * 真正的变换在 `g.x6-graph-svg-viewport[transform]` 上（X6 的视图层）。
   * 一个会主动说谎的读数比没有读数更糟 —— 所以这里直接读那个属性。
   */
  function currentScale() {
    if (!els.canvas) return 1;
    const viewport = els.canvas.querySelector('.x6-graph-svg-viewport');
    const raw = viewport && viewport.getAttribute('transform');
    const found = raw && /matrix\(\s*([-\d.e+]+)/i.exec(raw);
    const scale = found ? Number(found[1]) : NaN;
    return (Number.isFinite(scale) && scale > 0) ? scale : 1;
  }

  /** 视野自适应：一进来就该看到整条链，而不是四角留白的几个方块。 */
  function fit() {
    if (!graph) return;
    /* 自适应交给框架的 zoomToFit：它内部会算内容包围盒 + 居中，
       而且**真的会动视图**（实测：调用后 .x6-graph-svg-viewport 的 scale
       从 1 变成 0.457，节点跟着缩）。自己拼 zoom()+translate() 是可行的，
       但 translate 是相对量，得先知道当前值，而"当前值"详见 currentScale()
       那段注释 —— 绕远路不划算。 */
    if (typeof graph.zoomToFit === 'function') {
      try { graph.zoomToFit({padding: FIT_PAD, maxScale: expanded ? FIT_MAX_EXPANDED : FIT_MAX}); } catch (e) {}
    }
    /* 再居中一次：zoomToFit 被 maxScale 夹住时内容会贴在上方/左侧，
       留出大半片空白，看起来像"图没画完"（app.js 里为同一件事补过这次调用）。 */
    if (typeof graph.centerContent === 'function') {
      try { graph.centerContent(); } catch (e) {}
    }
  }

  /**
   * 把内容对齐到**左上（阅读起点）**，而不是居中。
   *
   * 为什么不用 centerContent 就完事（实测过一次，不是猜的）：
   * 0.8 倍时内容 410px、可用宽 256px，居中会把**两侧各切 77px** ——
   * 左边切掉泳道竖排标签（"制布车间"整个消失）和第一列的序号徽标，
   * 于是"制布"只剩"布"、"第 1 道"只剩"道"；右边把第二列卡片切一半。
   * 那比字小更糟：字小是"看不清"，切一半是"看错了"。
   * 改成左上对齐后：泳道标签 + 第一列完整可读，超出部分全在右侧/下方，
   * 顺着阅读顺序拖一下就到 —— 裁切方向与阅读方向一致，才叫"可平移"。
   */
  function alignToStart() {
    if (!graph) return;
    const rect = contentRect();
    /* positionPoint：把"内容左上角"这个**图坐标点**摆到画布的 (FIT_PAD, FIT_PAD)。
       它是 X6 里唯一同时接受"图坐标 + DOM 坐标"的定位 API，不需要我算平移量。
       ⚠ 这里踩过两次坑，记下来免得重走：
         ① 用 centerContent() 居中 → 0.8 倍时两侧各切 77px，泳道标签整个消失；
         ② 改成"读 viewport 的矩阵、算差值、调 translate(dx,dy)" →
            translate 的入参**不是屏幕像素**（实测系数约等于当前缩放），
            一次校正也没救回来，最后把内容挪到 −31，标签照样跑出去。
       结论：不要试图自己算平移，用按图坐标寻址的 API。 */
    if (!rect) return;
    if (typeof graph.positionPoint === 'function') {
      try { graph.positionPoint({x: rect.x, y: rect.y}, FIT_PAD, FIT_PAD); return; } catch (e) {}
    }
    /* 极端兜底（没有 positionPoint 的裁剪版 X6）：居中，至少不是乱放 */
    if (typeof graph.centerContent === 'function') { try { graph.centerContent(); } catch (e) {} }
  }

  /** 当前缩放下内容是否横向超出视口（超出 = 要看全得平移）。 */
  function overflows() {
    const rect = contentRect();
    const vw = els.canvas ? els.canvas.clientWidth : 0;
    if (!rect || !vw) return false;
    return rect.w * currentScale() + FIT_PAD * 2 > vw + 0.5;
  }

  /**
   * 切视图模式，返回 {scale, overflows} 供提示条如实说明"现在是什么状态"。
   *
   * 为什么切完要把状态**再说一遍**：用户看到图突然变大/变小，不知道是自己点错了
   * 还是系统在动。一句"已放大到 0.80 倍（标题约 11px）"就把这件事关掉了；
   * 反过来静默变化，用户下次点「适应视图」缩回去时只会以为按钮坏了。
   */
  function applyView(mode) {
    if (!graph) return {scale: 0, overflows: false};
    viewMode = (mode === 'readable') ? 'readable' : 'fit';
    if (viewMode === 'readable') {
      /* ⚠ 可读档是"**至少** 0.8"，不是"就是 0.8"。
         实测 route 24（只有 1 条泳道）整图能到 0.91 倍 —— 这时硬套 0.8 反而是
         **把图缩小了**，而且"可读档"这个名字就成了谎话（既没必要放大，也没裁边）。
         所以先算一次整图倍率：整图已经 ≥ 0.8 就停在整图档，只有确实读不清才放大。
         这个分支也顺手覆盖了"用户把左栏拖到 420px 以上"的情况。 */
      fit();
      if (currentScale() < READABLE_SCALE) {
        /* zoom(absolute) 是实测确认"真的会动视图"的那个 API；
           graph.matrix() 设值不落到视图上（见 currentScale 的注释）。 */
        try { graph.zoom(READABLE_SCALE, {absolute: true}); } catch (e) { fit(); }
        alignToStart();
      } else {
        /* 状态名必须和现实一致：没放大就别说自己在可读档。 */
        viewMode = 'fit';
      }
    } else {
      fit();
    }
    return {scale: currentScale(), overflows: overflows()};
  }

  /** 一句话说清"看的是全貌还是细节、字多大、下一步点哪"。 */
  function describeView(label) {
    const scale = currentScale();
    const head = label ? (label + ' · ') : '';
    if (!scale) return head;
    if (viewMode === 'readable') {
      /* 左栏只有 258px，这句话每多 10 个字就多占一行 —— 只留三个信息：
         几倍（+标题实际多大）、右边还有内容、怎么退回全图。 */
      return head + '已放大到 ' + scale.toFixed(2) + ' 倍（标题 ' + Math.round(14 * scale) + 'px）' +
        (overflows() ? ' · 右侧超出可拖动' : ' · 整图可读') +
        ' · 点「适应视图」看全貌';
    }
    if (scale < AUTO_ZOOM_BELOW) {
      /* 如实叫"缩略图"。这不是自谦，是防止用户把"图能看全"误当成"字坏了"。 */
      return head + '整图缩略图 ' + scale.toFixed(2) + ' 倍（标题 ' +
        (14 * scale).toFixed(1) + 'px）· 点「放大」看细节';
    }
    return head + '整图 ' + scale.toFixed(2) + ' 倍';
  }

  /* --------------------------------------------------------------- 保存 */

  /**
   * 序列化成 `document.process`。
   *
   * 三条硬约束，每条都对应一次真实事故：
   *  ① 只换 x/y（+ 图层归属），其余字段**原样**回写 —— 契约字段就是后端白名单
   *     (twin/process.py 的 NODE_KEYS / EDGE_KEYS)。前端不自己过滤字段：
   *     将来契约多一个字段，后端会 400 点名，比前端悄悄丢掉好查得多。
   *  ② `layers` 必须给，而且必须是**用户现在的图层**。
   *     ⚠ 这一行原来是硬编码的：`layers: [{id:'default', …}]`。
   *     真实后果是"新建的图层保存一次就没了" —— 面板上刚点出来的第 2 层，
   *     保存后回到只有「默认」一层，而元素还挂着那个已经消失的 layer_id。
   *     这类错误的可怕之处在于**不报错**：面板照画（它读的是本地状态），
   *     只有刷新之后人才发现图层没了，而且已经分不清是哪一次操作弄丢的。
   *     现在改成从本地 `layers`（唯一真相）写，字段严格按 LAYER_KEYS 六个。
   *  ③ **别的路线的元素要保留**。一个 document 里可以并存多张组态图，
   *     本面板一次只编辑一条 —— 直接整体覆盖会把别的路线的图删掉。
   */
  function serialize() {
    const doc = (typeof ctx.getDocument === 'function') ? ctx.getDocument() : null;
    const existing = (doc && doc.process && doc.process.elements) || {};
    const diagramId = (diagram && diagram.diagram_id) || '';
    /* 新元素的落点**只算一次**：一次保存里同一个判据算两遍就可能给出两个答案
       （比如中途切了当前图层），存出来的图会分裂到两层去。 */
    const fallbackLayer = assignLayerId();
    const layerIds = new Set(layers.map((layer) => layer.id));

    const mine = (diagram.nodes || []).map((node) => {
      const cell = graph && graph.getCellById(node.id);
      let x = node.x, y = node.y;
      if (cell) {
        const pos = cell.getPosition();
        x = Math.round(pos.x);
        y = Math.round(pos.y);
      }
      /* 图层归属：**已有元素保持原层**（拖一下卡片不该把它挪到别的层去），
         没有归属的新元素归到当前选中图层（见 assignLayerId）；
         原层已经被删掉了就退回 fallback —— 指向不存在的图层会被后端 400，
         而那条报错（"layer_id 不存在于 process.layers"）和"存位置"这件事
         表面上毫无关系，现场根本联想不到。 */
      const kept = layerOf.get(String(node.id));
      const layerId = (kept && layerIds.has(kept)) ? kept : fallbackLayer;
      /* 契约给的 map，只覆盖 x/y 与 layer_id */
      return Object.assign({}, node, {x, y, layer_id: layerId});
    });

    /**
     * 别的路线的元素：原样保留，但**不许留下指向已删图层的 layer_id**。
     *
     * 为什么这件事必须在写出去的最后一刻做：删图层的动作只迁了本地归属和
     * 当前文档里能看到的那些元素，而"别的路线"的元素可能挂在同一层上
     * （图层是整份文档共用的）。清理放在 serialize 这个唯一出口，
     * 就不会有"某条路径忘了迁移"的漏洞。
     */
    const scrubLayers = (element) => {
      const out = Object.assign({}, element);
      if (out.layer_id !== undefined && out.layer_id !== null && !layerIds.has(out.layer_id)) {
        out.layer_id = fallbackLayer;
      }
      return out;
    };
    const keepNodes = (existing.nodes || []).filter(
      (n) => n && n.diagram_id && diagramId && n.diagram_id !== diagramId).map(scrubLayers);
    const keepEdges = (existing.edges || []).filter(
      (e) => e && e.diagram_id && diagramId && e.diagram_id !== diagramId).map(scrubLayers);

    return {
      /* 六个字段严格对应 twin/process.py 的 LAYER_KEYS：
         id / name / visible / locked / audience / opacity。
         多带一个字段后端就 400（白名单），少带一个则被后端补默认值 ——
         两种都会让"存进去的和看到的不是一回事"。 */
      layers: layers.map((layer) => ({
        id: layer.id,
        name: layer.name,
        visible: layer.visible !== false,
        locked: layer.locked === true,
        audience: layer.audience !== false,
        opacity: typeof layer.opacity === 'number' ? layer.opacity : 1,
      })),
      elements: {
        nodes: keepNodes.concat(mine),
        /* 连线的图层**不单独记**：它由两端节点的可见性推出来（见 applyLayerState）。
           给边单独存一个层，会出现"两端都在隐藏层、边自己在一个可见层"这种
           自相矛盾的数据，而且没人会去看。 */
        edges: keepEdges.concat((diagram.edges || []).map((edge) => Object.assign({}, edge))),
      },
    };
  }

  /**
   * 排一次自动保存。
   *
   * @param {string} [hint] 这次要存的是什么（图层改动 / 重新布局 / 拖位置）。
   *   为什么要参数：图层开关存盘时说"位置已更新"，用户会以为只有位置被改过，
   *   于是不敢确定"图层设置到底存没存"。提示条说的必须就是刚发生的那件事。
   */
  function scheduleSave(hint) {
    clearTimeout(saveTimer);
    /* 动作完成就把话说明白，而不是存完才说 ——
       800ms 内用户可能已经在看别处了。 */
    say(hint || '位置已更新，正在自动保存…');
    saveTimer = setTimeout(() => { save().catch(() => {}); }, SAVE_DEBOUNCE);
  }

  async function save() {
    clearTimeout(saveTimer);
    if (!canWrite) { say('当前角色为只读，位置不会保存', true); return false; }
    if (!diagram) return false;
    if (typeof ctx.getDocument !== 'function' || typeof ctx.save !== 'function') {
      /* 没接线时报清楚"缺什么"，而不是静默什么都不做。
         这一版面板不自己另写一套保存：宿主已经在管 revision / 冲突 / 新草稿，
         另写一套必然出现"两边各自保存、互相覆盖"。 */
      say('保存功能暂不可用，请刷新页面后重试。', true);
      return false;
    }
    if (saving) return false;
    saving = true;
    try {
      const doc = ctx.getDocument();
      if (!doc) throw Error('当前没有打开的画布文档');
      doc.process = serialize();
      await ctx.save();
      const count = (diagram.nodes || []).length;
      say('已保存 · ' + count + ' 个元素的位置（' + new Date().toLocaleTimeString() + '）');
      return true;
    } catch (error) {
      say('保存失败：' + (error && error.message ? error.message : error), true);
      return false;
    } finally {
      saving = false;
    }
  }

  /* ------------------------------------------------------------- 渲染主流程 */

  /**
   * 从 document.process 读回**图层定义**（整份文档共用，与哪条路线无关）。
   *
   * 为什么与"读位置"分成两个函数，而不是一个函数返回两个 map：
   * 两者的**归属单位不同** —— 位置是逐元素的（必须按 diagram_id 过滤），
   * 图层是整份文档的（所有组态图共用一套）。塞进一个函数就得传 diagramId
   * 才能读图层，而图层根本不需要它 —— 那种签名会让下一个人以为
   * "图层也是按图分的"，然后写出"两张图各一套图层"的东西，
   * 后端 LAYER_KEYS 里可没有 diagram_id，一存就 400。
   *
   * 字段白名单（LAYER_KEYS 六个）在这里做一次**收口**：
   * 后端是白名单校验，多带一个字段就 400；这里把脏数据挡在渲染之前，
   * 总比让"图层名带了个 null"一路传到面板上再崩强。
   */
  function readLayers(doc) {
    const raw = (doc && doc.process && Array.isArray(doc.process.layers)) ? doc.process.layers : [];
    const cleaned = [];
    const seen = new Set();
    raw.forEach((item) => {
      if (!item || typeof item.id !== 'string') return;
      const id = item.id.trim();
      /* id 长度上限 64 与后端 `_ident` 一致；重复 id 会破坏"当前图层"的判据 */
      if (!id || id.length > 64 || seen.has(id)) return;
      seen.add(id);
      const name = (typeof item.name === 'string' && item.name.trim()) ? item.name.trim() : '图层';
      cleaned.push({
        id,
        name: name.slice(0, 64),
        visible: item.visible !== false,
        locked: item.locked === true,
        audience: item.audience !== false,
        opacity: (typeof item.opacity === 'number' && item.opacity >= 0 && item.opacity <= 1)
          ? item.opacity : 1,
      });
    });
    /* 一层都没有（新文档 / 后端补的默认层还没落库）→ 给一个默认层。
       与 twin/process.py::DEFAULT_LAYER 同一个 id，元素才有地方挂。 */
    return cleaned.length ? cleaned : [defaultLayer()];
  }

  /**
   * 从 document.process 读回**本图**元素的位置与图层归属。
   *
   * 为什么返回一个对象、而不是拆成两个函数：这两件事的过滤条件**完全一样**
   * （同一次遍历、同一个 diagram_id 判据）。拆成两个函数就是把"按图过滤"
   * 这条规则写两遍 —— 改一处漏一处的经典温床。返回 `{positions, layersOf}`
   * 还顺手把"位置和图层是同一批元素的两个属性"这件事写得明明白白。
   *
   * ⚠ 位置以外还读 `layer_id`（M1 新增）。不读的后果是图层归属**存得住但读不回**：
   * 存进去时每个元素都带着 layer_id，一刷新全回到默认层 ——
   * 用户分好的层每次都白分一遍，而且他不会认为是 bug，只会觉得"这功能没用"。
   */
  function readSaved(doc, diagramId) {
    const positions = new Map();
    const layersOf = new Map();
    const nodes = (doc && doc.process && doc.process.elements && doc.process.elements.nodes) || [];
    nodes.forEach((node) => {
      if (!node || !node.id) return;
      /* diagram_id 不一致就跳过：同一个 document 里可能并存多张图，
         pool:fabric 这种 id 在每条路线里**都叫这个名字**，不按图过滤会串位。 */
      if (node.diagram_id && diagramId && node.diagram_id !== diagramId) return;
      if (typeof node.x === 'number' && typeof node.y === 'number') {
        positions.set(String(node.id), {x: node.x, y: node.y});
      }
      if (typeof node.layer_id === 'string' && node.layer_id.trim()) {
        layersOf.set(String(node.id), node.layer_id.trim());
      }
    });
    return {positions, layersOf};
  }

  /**
   * 打开一条路线的组态图。
   *
   * 空态 / 异常的四种文案（都是"用户能照着做"的句子，不是错误码）：
   *   ① 库里没有路线     → "还没有工艺路线，先去工艺路线页新建"
   *   ② 没选路线         → "选一条工艺路线…"
   *   ③ 接口 404         → "该工艺路线的组态图暂无数据"
   *                       （**绝不偷偷填假数据**：假图比空白更糟，
   *                        它会让评审以为功能好了、让现场以为数据错了。）
   *   ④ 路线没有工序     → "这条路线还没有工序，先去加工序"
   */
  async function open(routeId, opts = {}) {
    if (disposed) return;
    currentRoute = routeId ? String(routeId) : '';
    /* 下拉框是"当前在看哪条路线"的唯一显示处：programmatic 打开（宿主深链、
       重载按钮、验收脚本）时如果不同步，会出现"图是 A 路线，下拉显示空"，
       下一步用户一改下拉就会以为"图变了"，其实是它一直是 B。 */
    if (els.select && els.select.value !== currentRoute
        && [...els.select.options].some((option) => option.value === currentRoute)) {
      els.select.value = currentRoute;
    }
    try {
      const X6 = await loadX6();
      if (disposed) return;
      if (!X6) throw Error('组态图引擎未就绪');

      if (!currentRoute) {
        disposeGraph();
        diagram = null;
        setBanner([]);
        summarize();
        setEmpty('选一条工艺路线，按工序顺序自动生成组态图。');
        say('组态图按工艺路线的工序顺序生成；工序名与顺序来自主数据，这里只调整位置。');
        return;
      }

      try {
        localStorage.setItem(STORE_KEY, currentRoute);
      } catch (e) { /* 隐私模式忽略：记不住偏好不影响看图 */ }

      const sequence = ++loadSequence;
      setEmpty('正在按工艺路线生成组态图…');
      setBanner([]);
      const response = await getJson(graphPath(currentRoute));
      /* 竞态护栏：连续切两条路线时，只认最后一次的结果，
         否则慢的那次返回会把快的覆盖掉（图上出现上一条路线的节点）。 */
      if (disposed || sequence !== loadSequence) return;

      if (response.status === 404) {
        disposeGraph();
        diagram = null;
        summarize();
        setEmpty('该工艺路线的组态图暂无数据', true);
        say('组态图暂不可用，可先查看工序列表。', true);
        return;
      }
      if (!response.ok) {
        disposeGraph();
        diagram = null;
        summarize();
        setEmpty('组态图接口返回 ' + response.status + '：' + (response.message || '未知原因'), true);
        say('组态图加载失败：' + (response.message || response.status), true);
        return;
      }

      const data = response.data || {};
      if (!Array.isArray(data.nodes) || !Array.isArray(data.lanes)) {
        disposeGraph();
        diagram = null;
        setEmpty('组态图接口返回的结构不认识（缺少 nodes / lanes）', true);
        return;
      }
      diagram = data;

      const doc = (typeof ctx.getDocument === 'function') ? ctx.getDocument() : null;
      /* 先读图层（整份文档共用），再读逐个元素的位置与归属 ——
         顺序不能反：元素归属要拿去和"图层是否存在"比对，图层还没有就对不了。 */
      layers = readLayers(doc);
      /* 历史数据兜底：读回来**全是锁定层**的话，这张图就再也拖不动了，
         而面板上没有任何地方写着"去解开一层"。解锁第一层，并且**说出来**
         （静默修复 = 留给下一个人一个谜题；本项目的判据是"改了什么都要有回执"）。 */
      let healedLock = false;
      if (!layers.some((layer) => !layer.locked)) {
        layers[0].locked = false;
        healedLock = true;
      }
      if (!layerById(activeLayer)) activeLayer = layers[0].id;
      const saved = readSaved(doc, data.diagram_id);
      savedPositions = saved.positions;
      layerOf = saved.layersOf;
      /* 归属指向已不存在的图层（比如别人在另一台设备上删了那层）→ 丢掉这条归属，
         留着会在保存时 400。 */
      layerOf.forEach((layerId, nodeId) => { if (!layerById(layerId)) layerOf.delete(nodeId); });
      /* ---- 给"没有归属"的元素**锚定**到一个确定图层（真浏览器实测逼出来的） ----
         为什么必须锚：不锚的话，这些元素的归属只能靠 `assignLayerId()` 现算，
         而它是跟着**当前选中图层**变的。后果实测过两次，两次都是"面板在说谎"：
           · 用户锁了「默认」→ 面板写"已锁定"→ 卡片照样拖得动
             （因为当时选中的是别的层，元素跟着那层走，那层没锁）；
           · 用户隐藏「默认」→ 96 张卡片一张都没消失。
         锚定规则（只锚一次，之后跟着 doc 里记录的 layer_id 走）：
           · 文档里**已经有**这个元素（或文档整个还没有 process）→ 锚到 layers[0]
             （= 第一次保存会写进去的那一层，见 assignLayerId）；
           · 文档里**没有**这个元素 = 主数据新加的工序 → 不锚，留给
             assignLayerId()（"新建元素归到当前选中图层"）。
         判据：**面板上看到的归属，必须等于保存后会写进去的归属**；
         任何"现算"的归属只要依赖会被用户改的输入（当前图层），就一定会说谎。 */
      const savedIds = new Set();
      ((doc && doc.process && doc.process.elements && doc.process.elements.nodes) || [])
        .forEach((node) => {
          if (!node || !node.id) return;
          if (node.diagram_id && data.diagram_id && node.diagram_id !== data.diagram_id) return;
          savedIds.add(String(node.id));
        });
      (data.nodes || []).forEach((node) => {
        const id = String(node.id);
        if (layerById(layerOf.get(id))) return;             // 已有有效归属：保持原层
        layerOf.delete(id);
        if (!savedIds.size || savedIds.has(id)) layerOf.set(id, layers[0].id);
      });

      if (!data.nodes.length) {
        disposeGraph();
        setEmpty('这条路线还没有工序。先去「工艺路线 → 工序」把工序加上，再回来看组态图。');
        say('路线 ' + (data.route && data.route.code ? data.route.code : '') + ' 没有工序，无法生成组态图。');
        summarize();
        return;
      }

      setEmpty('');
      setBanner(bannerLines(data));
      /* 先按整图画出来，再判断可读性 —— 顺序不能反：不知道 fit 之后是几倍，
         就无从判断"该不该自动放大"。 */
      draw(data);

      /* "已按 5 道工序生成 / 8 个元素沿用上次位置"这类一次性信息走 sr-only 摘要
         （summarize 里），不占视觉行 —— 左栏一条提示每多一行都是净损失。 */
      /* 自动选中必须有回执：用户第一次进来就"被"看了一条他没选的路线，
         不说清楚的话，他会以为"这软件只会显示这一条"，或者以为上次的选择被记住了。
         所以第一句就把路线编码点出来，并告诉他可以切换。 */
      let lead = opts.autoPick
        ? '已自动选择第一条完整路线「' + opts.autoPick + '」，可在上方切换'
        : '';
      /* 首次打开若落在不可读倍率，自动切到可读档。
         ⚠ 只做一次：用户按过「适应视图」之后，系统不能再把他拽回去 ——
         那不是帮忙，是抢方向盘。 */
      if (currentScale() < AUTO_ZOOM_BELOW && !autoZoomedOnce) {
        autoZoomedOnce = true;
        applyView('readable');
        /* 不带尾部分隔符：describeView() 自己会补 " · "（曾因此出现 " ·  · "） */
        lead = (lead ? lead + ' · ' : '') + '首次打开已自动切到可读档';
      }
      /* 兜底也必须留回执：悄悄把锁定解开、用户下次发现"我明明锁过"，
         只会以为锁定功能不可靠。 */
      if (healedLock) {
        lead = (lead ? lead + ' · ' : '') +
          '这张图的图层全是锁定状态，已自动解锁第一层（否则卡片拖不动）';
      }
      say(describeView(lead));
    } catch (error) {
      disposeGraph();
      diagram = null;
      setEmpty('组态图打开失败：' + (error && error.message ? error.message : error), true);
      say('组态图打开失败：' + (error && error.message ? error.message : error), true);
    }
  }

  /**
   * 黄条文案。
   *
   * 优先用后端 `meta.warnings` 的**原文**：那是业务侧算出来的口径
   * （"该路线只有 1 道工序，不能发布到现场"），前端另写一句就会有两份措辞。
   * 前端只补后端还没覆盖的一种：泳道未分车间（契约里没有 warn 字段，
   * 只能从 workshop/label 为空推）。
   */
  function bannerLines(data) {
    const lines = [];
    const warnings = (data.meta && data.meta.warnings) || [];
    warnings.forEach((text) => { if (text) lines.push(text); });
    const route = data.route || {};
    if (route.chain_ok === false && !warnings.length) {
      lines.push('该路线尚未登记工序，请先维护工艺路线。');
    }
    const unassigned = (data.lanes || []).filter((lane) => lane.warn === true || !lane.workshop || !lane.label);
    /* ⚠ 去重：后端已经把"有 N 道工序未指定车间（工序名），已放进「未分车间」泳道
       （图中第 N 道）…"整句放进 meta.warnings 了。前端再补一句功能相似的，
       读者会以为**有两个问题**，而实际是同一件事的两种说法。
       判据只看"后端是否已经说过这件事"，不比对文本是否逐字相同 ——
       逐字比对会在后端改标点时静默失效。 */
    const saidByServer = ((data.meta && data.meta.warnings) || [])
      .some((text) => /未(分|填|指定)车间/.test(String(text)));
    if (unassigned.length && !saidByServer) {
      lines.push('有 ' + unassigned.length + ' 个泳道未指定车间（显示为「未分车间」），分派时会找不到机台');
    }
    return lines;
  }

  /** 上下留白会随「放大」变，空态文案本身不用重算 —— 但 X6 的视口要重算。 */
  function reflowEmpty() {
    if (!graph) return;
    const host = els.canvas;
    if (!host) return;
    try { graph.resize(host.clientWidth, host.clientHeight); } catch (e) {}
  }

  /* ------------------------------------------------------------ 放大/还原 */

  /**
   * 把面板搬到 body 下铺满窗口（再搬回来）。
   *
   * 为什么不用 `position:fixed` 就够了 —— 实测不行。
   * `position:fixed` 是相对**视口**定位，但只要任意祖先带 `transform` /
   * `filter` / `contain`，它就会退化成"相对那个祖先定位"（CSS 规范里的
   * containing block 规则）。画布建模这个弹层的祖先链上正好有 `transform`
   * （工作台的进场动效），结果第一次实现在放大后**只有容器变宽了，
   * 面板高度还是按左栏算的**，图缩在左上角一小块。
   * 与其去追"哪个祖先把 fixed 吃掉了"（那种 bug 一换主题/一加动效就会复发），
   * 不如显式搬出去：`document.body` 是唯一保证没有祖先干扰的落点。
   *
   * 原位留一个等高的占位块：不留的话左栏内容会**瞬间塌回顶部**，
   * 关掉放大时用户已经找不到刚才是从哪点开的（滚动位置全变）。
   */
  let originSlot = null;
  const placeholder = document.createElement('div');
  placeholder.className = 'proc-placeholder';
  placeholder.setAttribute('aria-hidden', 'true');

  function setExpanded(next) {
    expanded = !!next;
    if (!els.panel) return;
    if (expanded) {
      /* 铺满窗口时 1.5 倍已经够读，"可读档"没有意义（也省掉一次多余的平移）；
         收起后还原成进来之前那一档，否则"放大→还原"会把用户的可读档吃掉。 */
      viewModeBeforeExpand = viewMode;
      viewMode = 'fit';
      originSlot = {parent: els.panel.parentNode, next: els.panel.nextSibling};
      /* 占位块撑住原来的高度：不留的话左栏内容瞬间塌回顶部，
         关掉放大时用户已经找不到刚才是从哪点开的（滚动位置全变了）。 */
      placeholder.style.height = els.panel.offsetHeight + 'px';
      if (originSlot.parent) originSlot.parent.insertBefore(placeholder, els.panel);
      document.body.append(els.panel);
      els.panel.classList.add('is-expanded');
    } else {
      els.panel.classList.remove('is-expanded');
      if (originSlot && originSlot.parent) {
        originSlot.parent.insertBefore(els.panel, originSlot.next || null);
      }
      if (placeholder.parentNode) placeholder.parentNode.removeChild(placeholder);
      originSlot = null;
      if (viewModeBeforeExpand) {
        viewMode = viewModeBeforeExpand;
        viewModeBeforeExpand = '';
      }
    }
    if (els.expand) {
      els.expand.setAttribute('aria-pressed', String(expanded));
      const label = els.expand.lastChild;
      if (label && label.nodeType === 3) label.textContent = expanded ? '还原' : '放大';
    }
    relayout();
  }

  /**
   * 容器尺寸变了 -> 让 X6 重算视口 -> 重新自适应。
   *
   * 为什么要跑**两次**：第一帧的 rAF 里，`flex:1` 的高度可能还没算完
   * （面板刚插进 body，样式与布局是两趟），此时 resize 拿到一个偏小的
   * 高度，zoomToFit 就会按那个高度把图缩到很小 —— 看起来就是"放大后图更小了"。
   * 220ms 后的第二次是兜底：第一次对了它只是重复算一次（幂等，无副作用）。
   * 用 setTimeout 而不是 transitionend：放大态没有过渡（也不该有，
   * 布局级动画会让画布在动画中反复重算，帧率掉到 20 以下）。
   */
  function relayout() {
    const once = () => { reflowEmpty(); applyView(viewMode); };
    requestAnimationFrame(once);
    setTimeout(() => { if (!disposed) once(); }, 220);
  }

  /* --------------------------------------------------------------- 事件 */

  if (els.select) {
    els.select.onchange = () => { open(els.select.value).catch(() => {}); };
  }
  if (els.reload) {
    els.reload.onclick = () => {
      /* 重载 = 按主数据重新生成，但**保留**已拖过的位置（savedPositions 不变）。
         要"忘掉手排位置"是另一件事，M0 不做，也不做隐式版本 —— 用户没要求的事
         不要替他做（拖了半小时的排版被一次刷新清掉，是最招人恨的那种"贴心"。）*/
      open(currentRoute).catch(() => {});
    };
  }
  if (els.fitView) {
    els.fitView.onclick = () => {
      /* 手动的"适应视图"必须有个明确回执：用户按下去看到图变小了，
         得确认"这是我要的全貌"，而不是"我是不是把图弄丢了"。 */
      applyView('fit');
      say(describeView('已适应视图'));
    };
  }
  if (els.expand) {
    els.expand.onclick = () => {
      setExpanded(!expanded);
      if (expanded) say(describeView('已铺满窗口'));
      else say(describeView('已还原'));
    };
  }

  /* ---- 图层面板的事件 ----
     行是 innerHTML 整块重画的（见 renderLayers），所以监听必须**委托**在容器上：
     逐行绑监听器会在每次重画后累积（不报错，但点一下触发 N 次 ——
     表现是"点一次显隐闪两下"，很像是渲染性能问题，其实是监听器叠了）。 */
  if (els.layers) {
    els.layers.addEventListener('change', (event) => {
      const target = event.target;
      if (!target || !target.dataset || !target.dataset.layerVisible) return;
      setLayerVisible(target.dataset.layerVisible, target.checked === true);
    });
    els.layers.addEventListener('click', (event) => {
      /* `closest` 是为了让"点在图标上"也算点到按钮（图标是按钮里的 span）。
         触摸屏上手指落点比鼠标粗，热区必须按按钮算，不能按图标算。 */
      const hit = event.target && event.target.closest
        ? event.target.closest('[data-layer-select],[data-layer-lock],[data-layer-audience]')
        : null;
      if (!hit || !els.layers.contains(hit)) return;
      if (hit.dataset.layerSelect) selectLayer(hit.dataset.layerSelect);
      else if (hit.dataset.layerLock) toggleLayerLock(hit.dataset.layerLock);
      else if (hit.dataset.layerAudience) toggleLayerAudience(hit.dataset.layerAudience);
    });
  }
  if (els.addLayer) els.addLayer.onclick = () => addLayer();
  if (els.removeLayer) els.removeLayer.onclick = () => removeCurrentLayer();
  if (els.relayout) els.relayout.onclick = () => relayoutFromBackend();

  /* 面板先渲染一次：还没打开任何路线时也该看到"有一层：默认"，
     而不是一块空白 div —— 空白会被读成"图层功能没加载"。 */
  renderLayers();

  /* 主题切换：颜色是读 token 画进 SVG 的（见 palette 的注释），
     所以换主题后必须重画一次，否则深色主题下卡片还是浅色边框。 */
  let themeObserver = null;
  if (typeof MutationObserver === 'function') {
    themeObserver = new MutationObserver(() => requestAnimationFrame(() => {
      if (disposed || !diagram) return;
      const keepExpanded = expanded;
      draw(diagram);
      if (keepExpanded) { /* 重画后仍保持放大态 */ }
    }));
    themeObserver.observe(document.documentElement, {attributes: true, attributeFilter: ['class', 'data-theme', 'data-accent', 'style']});
  }

  /* --------------------------------------------------------------- 启动 */

  /**
   * 第一次进入：拉路线列表 + 恢复上次那条。
   * 为什么恢复上一次：验收口径里有"刷新后位置还在"，而刷新后如果连路线都没选中，
   * 用户看到的是一块空面板，会以为"没存上"。记住上次的路线是让这件事可验证的前提。
   */
  async function boot() {
    if (disposed) return;
    if (!els.select) return;
    try {
      const items = await loadRoutes(false);
      if (disposed) return;
      paintRoutes(items);
      if (!items.length) {
        setEmpty('还没有工艺路线。先去「基础数据 → 工艺路线」新建一条并配好工序，再回来看组态图。');
        say('库里没有工艺路线，组态图无从生成。');
        return;
      }
      let remembered = '';
      try { remembered = localStorage.getItem(STORE_KEY) || ''; } catch (e) { remembered = ''; }
      const exists = remembered && items.some((route) => String(route.id) === remembered);
      if (exists) {
        els.select.value = remembered;
        await open(remembered);
        return;
      }

      /* 没有记忆时自动选第一条已登记工序的路线。 */
      const firstComplete = items.find((route) => route.chain_ok === true);
      if (firstComplete) {
        els.select.value = String(firstComplete.id);
        await open(firstComplete.id, {autoPick: firstComplete.code || String(firstComplete.id)});
        return;
      }
      /* 一条完整路线都没有：这是**数据问题**不是渲染问题，所以文案要指路，
         不能只说"没有数据"（那会让人反复刷新页面）。 */
      setEmpty('当前路线尚未登记工序。请先到「工艺路线」维护，再回来看组态图。');
      say('当前没有已登记工序的路线，无法生成组态图。');
    } catch (error) {
      setEmpty('工艺路线列表加载失败：' + (error && error.message ? error.message : error), true);
    }
  }

  const ready = boot();

  return {
    ready,
    openRoute: (id) => open(id),
    refresh: () => open(currentRoute),
    save,
    serialize,
    fit,
    /** 视图切档（宿主/验收用）：'fit' = 整图，'readable' = 可读倍率 */
    applyView,
    /** 验收与宿主用：拿到 X6 图实例（统计节点数/边数、量 transform 都要它） */
    get graph() { return graph; },
    get diagram() { return diagram; },
    get routeId() { return currentRoute; },
    get expanded() { return expanded; },
    /** 图层状态（验收与宿主用）。
     *  返回**副本**而不是内部数组：外部拿到引用后一改，面板与画布的判据就分叉了，
     *  表现为"面板显示可见、图上却没有" —— 这种 bug 找起来极贵。 */
    get layers() { return layers.map((layer) => Object.assign({}, layer)); },
    get activeLayer() { return activeLayer; },
    /** 三开关 / 增删 / 重排的编程入口（验收脚本点不到 DOM 时用，行为与按钮完全一致）。 */
    setLayerVisible,
    toggleLayerLock,
    toggleLayerAudience,
    selectLayer,
    addLayer,
    removeLayer: removeCurrentLayer,
    relayout: relayoutFromBackend,
    /** 某个元素现在归哪一层、可见吗、锁了吗 —— 断言"存得住也读得回"的最小接口。
     *  归属判据与保存**完全相同**（nodeLayerId），所以这里读到的就是会被写进去的那层。 */
    layerStateOf(nodeId) {
      const layer = layerById(nodeLayerId(nodeId));
      return {
        layer_id: layer ? layer.id : null,
        visible: nodeVisible(nodeId),
        locked: nodeLocked(nodeId),
      };
    },
    /** 量尺寸用：缩放到多少倍、视口多大、内容多大。
     *  "性能与尺寸必须实测"——这几个数就是实测的入口，
     *  也是判断"要不要点放大"的依据（scale < 0.55 时提示条就会这么说）。 */
    measure() {
      if (!graph || !els.canvas) return null;
      const rect = contentRect();
      return {
        scale: currentScale(),
        viewport: {w: els.canvas.clientWidth, h: els.canvas.clientHeight},
        content: rect ? {w: Math.round(rect.w), h: Math.round(rect.h)} : null,
        nodes: graph.getNodes().length,
        edges: graph.getEdges().length,
        layers: layers.length,
        expanded,
      };
    },
    dispose() {
      if (expanded) setExpanded(false);
      disposed = true;
      clearTimeout(saveTimer);
      loadSequence++;
      if (themeObserver) themeObserver.disconnect();
      disposeGraph();
    },
  };
}
