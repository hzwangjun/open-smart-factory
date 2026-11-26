/* 立库 3D 视图 —— 页面壳（/app/asrs-3d/）
   ============================================================================
   ## 分工（2026-10-31 抽内核之后）

     渲染内核  static/js/asrs_scene.js   —— 几何 / 矩阵 / 配色 / 光照 / 取景 /
                                           拾取 / 层隔离 / 主题重刷（不认识本页 DOM）
     页面壳    本文件                    —— 库/层下拉、浮层电梯、右侧详情、统计条、
                                           提示、加载与错误态、数据整形（flatten）

   为什么要抽：仓库大屏中间那块要换成**这一套**（用户原话："用立库3D视图中的这个
   模型替换掉仓库大屏中间的这个模型"）。复制一份渲染代码 = 第二套真相，改一处漏
   一处且不报错；所以抽内核，两处共用。

   ## 本文件还能直接读数据吗

   能，但**只做整形、不做渲染**：`flatten()` 把接口响应摊成一维格口数组，
   顺序定死 layer→row→col→depth（这个顺序就是 instanceId，必须由前端固定）。
   然后把数组交给 `scene.setData(cells, library)`。

   ## 交互都在内核里

   OrbitCam（左键转 / 滚轮缩 / 右键平移 / 双指 / 键盘方向键+Home+Esc）随
   `interactive: true` 由内核创建；点击拾取经 `onPick(cell, index)` 回到本文件，
   本文件只负责把详情画进侧栏。**别在这里再绑一份 pointer 事件** —— 会双份响应。

   ## 数据只有一个来源

     GET /api/v1/wms/asrs/grid/?library=stacker_a&all=1
     · 几何（cols/rows/depths/levels）与编号 code 全部来自后端（`wms/asrs_spec.py`）；
     · 前端不自己算格口数、不自己拼编号；
     · 四态与 2D 页逐字相同：free 空闲 / used 占用 / locked 锁定 / unregistered 未建档。
   ============================================================================ */

/* ============================================================================
   2026-11 起本文件还管「参数配置」（画布编辑模式）—— 三条硬判据 + 两条纪律
   ----------------------------------------------------------------------------
   用户原话：「库位网格的 2D 平面图、立库 3D 视图都是后台根据之前导入的立库参数
   信息生成的，**没有配置入口**；而我的需求是要支持用户在画布上通过配置和选择
   生成、编辑、发布。」
   于是这一页多了「编辑参数」：右栏变参数表单，改几何数字**立刻**在图上重画（占位
   预览）。保存（PATCH + revision）与「应用到库位」（POST apply，会增删 Location 行）
   **刻意分成两步** —— 改参数是配置；重建库位是增删事实记录行（可能压着货）。

   ## 判据一：预览必须与真实数据可区分
   失败形态很具体：用户改了 cols 13→14，画布上变成一片空位，他以为"A 库的货全丢了"。
   所以预览态有**四重**标记同时出现：
     · 统计条 `#a3Stat` 里的 `<b class="a3-pv">预览</b>`
     · 提示条 `#a3Hint` 的"占位（真实状态未应用）"
     · 画布琥珀色虚线边框（`#a3Stage.a3-preview`）
     · 画布右上角水印 `#a3PvBadge`
   验（可重放）：编辑态改 cols → `#a3Stage` 带 `a3-preview`、`#a3PvBadge` 可见、
   `#a3Hint` 含"占位"、`#a3Stat` 含"预览"；点「取消」后四者全部消失。

   ## 判据二：`diff != 0` 不许静默保存或应用
   保存前：派生区 `#a3Derived` 必须出现"格口数 N ≠ 已建库位 M（差 ±D）"那一行。
   应用前：必须先跑 dry-run，把"新增 N / 删除 M / 保持 K"摆到 `#a3Plan`，
   点「确认执行」才真写。草稿未保存时「应用到库位」**关掉** —— 它按**已保存**的
   参数算，拿草稿去点会得到一份"看起来对"的旧清单（这是最典型的假成功）。
   验（可重放）：cols 13→14 → `#a3Derived` 含"差异"与"+40"、`#a3Apply.disabled`
   为 true；保存后转 false。

   ## 判据三：有货格口删不掉要看得见
   apply 遇 409 时后端给 `blocked: [{code, reason}]`：逐条上屏、可滚动，并明确说
   "一行库位都没动" —— 只显示"操作失败"等于让人猜。
   验（可重放）：409 之后 `#a3Plan .a3-blk` 条数 = `blocked.length`，
   且 `#a3Hint` 含"一行库位都没动"。

   ## 纪律一：视图切换（透视 3D / 2.5D）要换一块**新** canvas
   内核的投影模式在实例创建时定死（见 asrs_scene.js 文件头），不支持热切。
   而同一块 canvas 上再 new 一个 WebGLRenderer，`getContext` 返回**同一个**上下文，
   两个渲染器抢一份 GL 状态 —— 不报错、不白屏，只是画不出东西。所以切视图 =
   dispose 旧实例 → 换新 canvas 元素 → 重建实例 → `refeed()` 重喂当前数据
   （预览态照喂占位，别喂成真数据 —— 那会让"预览"两个字变成谎话）。

   ## 纪律二：右栏只有一个写入者
   编辑态下 `renderSide()` 直接 return：右栏归表单所有。否则用户改到一半点一下画布，
   格口详情就把表单顶掉，而他会以为"我刚改的东西丢了"。
   ============================================================================ */

/* 内核走 importmap 里的**绝对路径**（见 templates/app/asrs_3d.html），
   这样它与其他静态资源一样带 ?v={{STATIC_VERSION}} 缓存戳；
   用 './asrs_scene.js' 相对路径会丢掉版本参数，改了内核浏览器可能吃旧缓存。 */
import { createAsrsScene } from '/static/js/asrs_scene.js';

/* ---------------- 接口与库清单 ---------------- */

const API = '/api/v1/wms/asrs/grid/';

/* 立库**参数**接口（配置入口的数据源）。与上面那个 grid 接口职责不重叠，别混：
     GET   /asrs/racks/              列表（每座库一行，带 revision / slot_count /
                                     location_count / diff / can_edit）
     PATCH /asrs/racks/<pk>/         改参数（**必须**带 revision：不带 400、过期 409）
     POST  /asrs/racks/<pk>/apply/   按当前参数重建库位（?dry_run=1 只算不写）

   为什么参数不塞进 grid 接口：grid 是"看图"用的（520/6528 格），参数是"改配置"用的
   （一次一行）。混成一个接口的后果是——看图要等写权限校验，或者改一次参数顺手取回
   6528 个格口。两边权限本来也不一样（写要 wms.change_asrsrackconfig，看图不要）。 */
const RACK_API = '/api/v1/wms/asrs/racks/';

/* 没有权限时的按钮说明。措辞与后端 403 的 message **同源**（都指向同一个权限名）：
   前端说"找管理员"、后端说"要 wms.xxx"，两句话接不上，用户只能猜。 */
const NO_PERM_TITLE = '你没有修改立库参数的权限（需要 wms.change_asrsrackconfig）';

/* 预览最多画多少格口。四向库 68 列调到 200 列 = 19200 格，浏览器还扛得住；
   再大就只是在测"前端会不会卡死"，不是在看图。超了就不重画并说明原因 ——
   **静默不重画**比画得慢更糟（用户以为参数没生效）。 */
const MAX_PREVIEW_CELLS = 20000;

/* 三座立库的固定身份（与 wms.Location.library 的 choices 一致）。
   与 2D 页一样写死在前端：一年也不会变，做成接口只是多一次往返。 */
const LIBS = [
  { code: 'stacker_a', label: '堆垛机库 · 货架A' },
  { code: 'stacker_b', label: '堆垛机库 · 货架B' },
  { code: 'multishuttle', label: '四向车库' },
];

/* 四态中文名：必须与 2D 页 STATE_LABEL 逐字相同（同一个人在两页之间来回看） */
const STATE_LABEL = {
  free: '空闲', used: '占用', locked: '锁定', damaged: '损坏', unregistered: '未建档', absent: '不存在',
};

/* 预览态开关（2026-11-12）：场景画布用 ?preview=1 打开，只读。
   常量而不是 state 字段：它在页面生命周期内不可能变（改 URL 会重载整页），
   放进 state 只会让人以为有地方能切它。 */
const PREVIEW = new URLSearchParams(location.search).get('preview') === '1';


/* ---------------- 运行时状态 ---------------- */

const state = {
  lib: 'stacker_a',
  layer: 'all',        /* 'all' 或 '1'..'N'（字符串，来自 <select>） */
  data: null,          /* 最近一次的接口响应 */
  lastSlotRead: null,  /* 浏览器收到当前库格口响应的时间，不代表设备采集时间 */
  cells: [],           /* 扁平化格口数组，下标 = instanceId（顺序固定，见 flatten()） */
  selIndex: -1,        /* 选中格的 instanceId，-1 = 未选中 */
  selLayer: null,      /* iso 选中层的层块对象（第一参数），null = 未选中 */
  hover: -1,
  ready: false,
  proj: 'persp',       /* 当前投影：'persp' 透视 3D / 'iso' 2.5D 等轴测 */
  /* ---- 参数编辑（画布配置入口）---- */
  racks: [],           /* racks 接口最近一次响应（每座库一行） */
  rack: null,          /* 当前库那一行：带 id / revision / location_count / can_edit */
  rackErr: '',         /* 读参数失败的原因（'' = 正常）。编辑按钮据此给说明 */
  editing: false,      /* true = 右栏是参数表单；false = 右栏是格口详情 */
  feed: 'real',        /* 画布上是真实格口（'real'）还是占位预览（'preview'） */
  pvCells: [],         /* 预览用的占位格口（全 free，编号留空） */
  pvLib: null,         /* 预览用的 library（新几何） */
  pvSaved: false,      /* 预览的这批参数是否已存到后端（只影响提示措辞） */
  plan: null,          /* apply dry-run 的返回（确认区就靠它） */
  busy: false,         /* 保存/应用进行中：防连点（连点会发两次 PATCH） */
};

const els = {};

/* 渲染内核（static/js/asrs_scene.js）。几何/矩阵/配色/光照/取景/拾取/层隔离
   全在里面；本文件只剩页面逻辑。
   ⚠ 内核不认识本页任何 DOM —— 它手里只有 els.canvas 一块画布。 */
let scene = null;
let ro = null;         /* ResizeObserver：容器变了通知内核重设尺寸 */

/* 编辑态的表单控件引用与预览重画的 rAF 句柄。
   为什么要 rAF 合并：数字输入每敲一个键都会触发 input；6528 格的
   `scene.setData()` 每次都重建几何，连敲三个键就等于重建三次（还会把相机
   复位三次）。合并到同一帧里只留最后一次，手感和开销都对。 */
let formEls = null;
let pvRaf = 0;












/* ==========================================================================
   五、数据
   ========================================================================== */

/**
 * 把 all=1 的响应摊平成**一维格口数组**，数组下标 = instanceId。
 *
 * 为什么自己排序、而不是照抄接口里的顺序：
 *   instanceId 是拾取与配色的唯一键，它的含义必须由**前端固定**。
 *   接口明天换了返回顺序（或某层乱序），图不会变，但"点第 7 个实例是谁"会全错
 *   —— 这种错不报错、只是点谁都显示别人。
 * 顺序定死：layer → row → col → depth，全部升序。
 */
function flatten(data) {
  const lib = data.library || {};
  const levels = Math.max(0, Math.round(+lib.levels || 0));
  const rows = Math.max(0, Math.round(+lib.rows || 0));
  const cols = Math.max(0, Math.round(+lib.cols || 0));
  const depths = Math.max(0, Math.round(+lib.depths || 0));

  const byLayer = new Map();
  (data.layers || []).forEach((L) => { byLayer.set(Number(L.layer), L); });

  const out = [];
  for (let layer = 1; layer <= levels; layer++) {
    const L = byLayer.get(layer);
    const idx = new Map();
    ((L && L.cells) || []).forEach((c) => {
      idx.set(`${c.row}|${c.col}|${c.depth}`, c);
    });
    for (let row = 1; row <= rows; row++) {
      for (let col = 1; col <= cols; col++) {
        for (let depth = 1; depth <= depths; depth++) {
          const c = idx.get(`${row}|${col}|${depth}`);
          out.push({
            /* 编号**照抄后端**（不许前端拼，见文件头）。缺失时留空串，
               侧栏显示"—" —— 让"数据缺口"是可见的，而不是看起来像编号本身。 */
            code: c ? c.code : '',
            row, col, depth, layer,
            state: c ? c.state : 'unregistered',
            qty: c ? c.qty : '0',
            location_id: c ? c.location_id : null,
            damage_reason: c ? (c.damage_reason || '') : '',
            /* 物料与来源单据（后端 commit fca19f5 起）。
               ⚠ **只有有货的格子有这个键**，空格/未建档格没有（四向库 6528 个空格
                 不背这 8 个键，所以必须 `|| null`，不能在别处假设它存在）。
               为什么白名单式地一个个字段搬、而不是 Object.assign(c)：
                 这个数组的每一项都会被 instanceId 长期持有，"多带了什么"
                 不该由接口的返回形状决定 —— 那会让渲染层依赖它不认识的字段。 */
            stock: (c && c.stock) ? c.stock : null,
          });
        }
      }
    }
  }
  return out;
}

function load() {
  const url = `${API}?library=${encodeURIComponent(state.lib)}&all=1`;
  state.ready = false;
  state.lastSlotRead = null;
  state.selIndex = -1;
  /* 层块选中也要清：2.5D 下它指向"旧数据里的第 N 层"，
     换库/重读之后那一层可能已经不存在（层数变了），留着会让右栏报一个假的占用率。 */
  state.selLayer = null;
  state.hover = -1;
  showState('<b>读取中…</b><span>正在获取 ' + escapeHtml(libLabel(state.lib))
    + ' 的格口状态</span>');
  setStat('');

  const t0 = performance.now();
  /* 返回这条链：应用成功后要"先刷新库位状态、再重画表单"，
     没有返回值就只能靠 setTimeout 猜什么时候加载完了。 */
  return fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    .then((r) => r.json().then((body) => {
      if (!r.ok) {
        throw new Error((body && (body.detail || body.message)) || `HTTP ${r.status}`);
      }
      return body;
    }))
    .then((data) => {
      document.getElementById('a3RefreshWarning').hidden = true;
      state.data = data;
      state.lastSlotRead = new Date();
      const lib = data.library || {};
      state.cells = flatten(data);

      /* 层下拉：先「全部层」再 1..N（N 来自接口，不写死 5 或 12） */
      fillLayerSelect(+lib.levels || 0);

      if (!state.cells.length) {
        showState('<b>这座库按规格没有格口</b>'
          + '<span>检查 wms/asrs_spec.py 里 ' + escapeHtml(state.lib)
          + ' 的 cols / rows / depths / levels 是否都为 0</span>');
        setStat('');
        renderSide();
        return;
      }

      /* 渲染全部交给内核：喂"格口数组 + 库规格"，它建场景、定 aspect、取景、画一帧。
         顺序（先定投影比例再取景）由内核保证，本文件不再操心。 */
      scene.setData(state.cells, lib);
      /* buildMs 仍按"从 fetch 开始算"的口径写回（内核那个只算建场景本身），
         否则与历史数据不可比。 */
      scene.probe.buildMs = Math.round((performance.now() - t0) * 10) / 10;
      state.ready = true;

      showState(null);
      renderStat(data);
      renderSide();
      setHintFor(lib);
      if (lib.canvas_style?.structure_mismatch && els.hint) els.hint.textContent += ' 库参数已变更，外观需重新保存（场景画布 → 选中立库 → 改一次横梁样式）。';
    })
    .catch((e) => {
      state.data = null;
      state.cells = [];
      state.ready = false;
      /* 清场景 + 清画布：别让上一座库的残影留在"加载失败"的提示底下 */
      if (scene) scene.setData([], null);
      const msg = (e && e.message) ? e.message : String(e);
      showState('<b>加载失败</b><span>' + escapeHtml(msg) + '</span>'
        + '<span>接口：' + escapeHtml(API) + '?library='
        + escapeHtml(state.lib) + '&all=1</span>'
        + '<a href="/app/wms-grid/">先打开 2D 库位网格看看（同一份数据）</a>');
      setStat('');
      setHint('格口状态没读到，立体图不能凭空画 —— 失败原因写在上面的提示里。');
    });
}

let stylePolling = false;
function refreshCanvasStyle() {
  if (stylePolling || document.hidden || state.editing || state.feed === 'preview' || !scene || !state.data?.library) return;
  const lib = state.lib; stylePolling = true;
  fetch('/api/v1/wms/asrs/canvas-style/?library=' + encodeURIComponent(lib), {credentials:'same-origin',headers:{Accept:'application/json'}})
    .then(r => { if (!r.ok) throw Error('style'); return r.json(); })
    .then(body => {
      if (lib !== state.lib || state.editing || state.feed === 'preview' || !state.data?.library) return;
      if (body.rack_revision != null && state.data.library.rack_revision != null && body.rack_revision !== state.data.library.rack_revision) {
        return load();
      }
      const next = body.canvas_style || null;
      if (JSON.stringify(next) === JSON.stringify(state.data.library.canvas_style || null)) return;
      state.data.library.canvas_style = next;
      scene.setCanvasStyle(next);
      setHintFor(state.data.library);
      if (next?.structure_mismatch && els.hint) els.hint.textContent += ' 库参数已变更，外观需重新保存（场景画布 → 选中立库 → 改一次横梁样式）。';
    }).catch(() => {}).finally(() => {stylePolling = false;});
}

let statusPolling = false;
function refreshSlotStates() {
  if (statusPolling || document.hidden || state.editing || state.feed === 'preview' || !state.ready || !state.data?.library) return;
  const lib = state.lib, previous = state.data;
  statusPolling = true;
  const controller = new AbortController(), timeout = setTimeout(() => controller.abort(), 8000);
  fetch(`${API}?library=${encodeURIComponent(lib)}&all=1`, {credentials:'same-origin', headers:{Accept:'application/json'}, signal:controller.signal})
    .then(r => { if (!r.ok) throw Error('grid'); return r.json(); })
    .then(data => {
      if (lib !== state.lib || state.editing || state.feed === 'preview' || state.data !== previous) return;
      if (!data.library || !Array.isArray(data.layers)) throw Error('grid');
      document.getElementById('a3RefreshWarning').hidden = true;
      if (data.library?.rack_revision !== previous.library.rack_revision) return load();
      if (JSON.stringify(data.layers) === JSON.stringify(previous.layers)) {
        markSlotRead();
        return;
      }
      const cells = flatten(data);
      if (!scene.updateCells(cells)) return load();
      if (JSON.stringify(data.library.canvas_style || null) !== JSON.stringify(previous.library.canvas_style || null)) {
        scene.setCanvasStyle(data.library.canvas_style || null);
      }
      state.data = data;
      state.cells = cells;
      state.lastSlotRead = new Date();
      showTip(0, 0, null);
      if (state.selLayer && state.proj === 'iso') {
        const layers = scene.probe.layerBlocks()?.layers || [];
        state.selLayer = layers.find(x => x.layer === state.selLayer.layer) || null;
      }
      renderStat(data);
      renderSide();
    }).catch(() => {
      if (lib === state.lib && !state.editing && state.feed !== 'preview' && state.data === previous)
        document.getElementById('a3RefreshWarning').hidden = false;
    }).finally(() => { clearTimeout(timeout); statusPolling = false; });
}


/* ==========================================================================
   六、参数编辑（画布配置入口）
   --------------------------------------------------------------------------
   三条硬判据写在文件头的独立注释块里，这一节是实现。读代码顺序建议：
     loadRacks → syncEditBtn → enterEdit → renderEditForm
     → buildPreview（预览）→ saveParams（写参数）→ startApply / execApply（重建库位）
   ========================================================================== */

/* 表单里的两组字段。**只有这两张表**说"哪些字段能改、按什么单位填"——
   模板里逐个手写的话，加一个字段就要改三处（模板 + 收集 + 比对），
   漏一处不会报错，只会"填了没生效"。 */
const F_INT = [
  { k: 'cols', label: '列数', min: 1 },
  { k: 'rows', label: '排数', min: 1 },
  { k: 'depths', label: '深数', min: 1 },
  { k: 'levels', label: '层数', min: 1 },
  { k: 'aisles', label: '巷道数', min: 1 },
];
const F_M = [
  { k: 'w', label: '库房宽', min: 0 },
  { k: 'd', label: '库房深', min: 0 },
  { k: 'h', label: '库房高', min: 0 },
  { k: 'x', label: '原点 X', min: -99999 },
  { k: 'y', label: '原点 Y', min: -99999 },
];

/* 2.5D 层块三档的中文名与标签样式。判据由内核算（aggregateLayers），
   这里只做"档位 → 人话"，**不重算**一遍 —— 重算就是第二套真相。 */
const BUCKET_LABEL = { empty: '空层', half: '半层', full: '满层' };

function csrfToken() {
  return (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
}

/** 统一 JSON 请求：返回 {status, body}，不抛（HTTP 4xx 也是"有答复"）。 */
function jsonSend(method, url, payload) {
  return fetch(url, {
    method,
    credentials: 'same-origin',
    headers: {
      Accept: 'application/json',
      'Content-Type': 'application/json',
      'X-CSRFToken': csrfToken(),
    },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  }).then((res) => res.json().catch(() => ({}))
    .then((body) => ({ status: res.status, body })));
}

/** 接口给的中文 message 原样取用。**不许自己再编一句** —— 编的会和后端规则漂移。 */
function msgOf(body, status) {
  return (body && (body.message || body.detail)) || ('HTTP ' + status);
}

/* ---------------- 读参数 ---------------- */

/**
 * 读 racks 列表，把当前库那一行放进 state.rack。
 *
 * 失败**不上遮罩**：读不到参数不等于这一页不能看 —— 格口状态照画，
 * 只是不能改。所以只把编辑按钮关掉并说明原因（遮罩会让人以为整页挂了）。
 */
function loadRacks() {
  return fetch(RACK_API, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    .then((r) => r.json()
      .catch(() => ({}))
      .then((body) => {
        if (!r.ok) throw new Error(msgOf(body, r.status));
        return body;
      }))
    .then((body) => {
      state.racks = Array.isArray(body.data) ? body.data : [];
      if (state.racks.length) {
        LIBS.splice(0, LIBS.length, ...state.racks.map(r => ({code:r.library,label:r.name})));
        const requested = new URLSearchParams(location.search).get('library');
        if (!state.ready && requested && LIBS.some(l => l.code === requested)) state.lib = requested;
        if (!LIBS.some(l => l.code === state.lib)) state.lib = LIBS[0].code;
        fillLibSelect();
      }
      state.rackErr = '';
      syncRack();
      syncEditBtn();
      syncRackActions();
      return state.rack;
    })
    .catch((e) => {
      state.racks = [];
      state.rack = null;
      state.rackErr = '读不到立库参数：' + (e && e.message ? e.message : e);
      syncEditBtn();
      return null;
    });
}

function syncRack() {
  const hit = state.racks.filter((r) => r.library === state.lib)[0];
  state.rack = hit || null;
  renderPreviewBar();
}

/* ---------------- 预览态（?preview=1） ----------------
   场景画布把这一页当作"新库参数的预览出口"：填完参数点进来看一眼，
   看完就回画布改。所以预览态**只读** —— 编辑参数按钮在这里关掉，
   否则同一件事就有了两个入口（画布一处、本页一处），字段集合还不一样。

   为什么横幅必须带数字：新库刚建时库位一行都没有，整屏全是"未建档"灰格。
   只写"预览中"三个字，看到的人会问"那这座库到底建了多少格"。
   所以横幅固定写三件事：已建 N / 应建 M / 差异 ±D。 */
function renderPreviewBar() {
  const bar = document.getElementById('a3PreviewBar');
  if (!bar) return;
  if (!PREVIEW) { bar.hidden = true; return; }
  const r = state.rack;
  bar.hidden = false;
  if (!r) { bar.textContent = '预览 · 参数已保存、库位未重建；这里只读。'; return; }
  const built = Number(r.location_count || 0);
  const need = Number(r.slot_count || 0);
  const diff = Number.isFinite(Number(r.diff)) ? Number(r.diff) : need - built;
  bar.textContent = '预览 · 参数已保存、库位未重建：已建 ' + built + ' / 应建 ' + need
    + ' 格口' + (diff ? '（差异 ' + (diff > 0 ? '+' : '') + diff + '）' : '')
    + '。这里只读；改参数请回场景画布。';
}

/**
 * ISO 时间 → 本地 `YYYY-MM-DD HH:mm`。解析不出来回空串。
 *
 * 为什么给用户看的是这个而不是 `revision`：
 * `revision` 是**乐观锁计数器**，不是版本号 —— 它只说明"这一行被 PATCH 过几次"。
 * 测试/联调时它会被打到 19 这种数字，摆给用户看只会引出一个我们答不了的问题：
 * "为什么是 19？谁改了 18 次？是不是被改坏了？"
 * 用户真正需要知道的是"这份参数最后一次改是什么时候"，那就是 updated_at。
 * ⚠ `revision` 仍必须**照旧**在 PATCH 里传（见 saveParams），乐观锁一行不能动。
 */
function fmtTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const p = (n) => (n < 10 ? '0' + n : String(n));
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
    + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}

/**
 * 编辑按钮可用性的**唯一写入点**（init / 换库 / 保存或应用之后都调它）。
 *
 * 判据来自后端 `can_edit`，前端不自己算权限：两处各写一份会出现
 * "按钮能点但接口 403" 或反过来（UI 白挡人）。`can_edit === false` 才算不能改，
 * 字段缺失时按"能改"处理 —— 缺字段是接口还在演进，不该让整页变成只读。
 */
function syncEditBtn() {
  if (!els.edit) return;
  const r = state.rack;
  const can = !!(r && r.can_edit !== false) && !PREVIEW;
  els.edit.disabled = !can;
  els.edit.title = PREVIEW
    ? '预览态只读：参数在场景画布中修改'
    : (can
      ? '在这块画布上配置这座库的参数：改完先「保存参数」，再「应用到库位」重建库位'
      : (r ? NO_PERM_TITLE : (state.rackErr || '还没读到这座库的参数，暂时不能改')));
}

/* ---------------- 「模板属性 / 新增仓库」（2026-11-12） ----------------
   权限：两项各自独立，初始 hidden（用户要求"不是所有用户都能看到"）。
   判据与后端同源 —— 都用 `/asrs/racks/` 出参里的 can_add / can_edit，
   前端不再自己判断 is_superuser，否则界面与接口会各说一套。

   为什么「模板属性」与「编辑参数」并存：
   · 编辑参数 = 几何 + 「应用到库位」重建 Location 行（重操作，有 dry-run 与 409）；
   · 模板属性 = 颜色 / 格口形状比例 / 库区（纯配置，保存即生效，不碰库位）。
   合成一个的代价是：只想改个区名，也得走过"重建库位"的确认流程。 */
function syncRackActions() {
  const add = document.getElementById('a3Add');
  const tpl = document.getElementById('a3Tpl');
  const r = state.rack;
  if (add) add.hidden = !(r && r.can_add);
  if (tpl) tpl.hidden = !(r && r.can_edit);
}

function bindRackActions() {
  const add = document.getElementById('a3Add');
  const tpl = document.getElementById('a3Tpl');
  if (add) add.onclick = () => {
    const r = state.rack;
    if (!r || !window.AsrsRackForm) return;
    window.AsrsRackForm.openCreate({
      rack: r,
      onDone: (res) => {
        /* 新库已生成：切过去。留在老库上，用户会以为没成功。 */
        const lib = res.rack && res.rack.library;
        if (lib) location.href = '/app/asrs-3d/?library=' + encodeURIComponent(lib);
      }
    });
  };
  if (tpl) tpl.onclick = () => {
    const r = state.rack;
    if (!r || !window.AsrsRackForm) return;
    window.AsrsRackForm.openEdit({
      rack: r,
      onDone: () => {
        /* 参数可能变了（形状比例、层数）→ 库清单与格口都要重读。
           不刷新整页：这页常被单独投在会议室屏上。 */
        loadRacks().then(() => load()).catch((e) => setHint('刷新失败：' + e.message));
      }
    });
  };
}

/* ---------------- 编辑态骨架 ---------------- */

function clearPreviewVisual() {
  if (els.stage) els.stage.classList.remove('a3-preview');
  if (els.pvbadge) { els.pvbadge.hidden = true; els.pvbadge.textContent = ''; }
}

function markPreviewVisual(text) {
  if (els.stage) els.stage.classList.add('a3-preview');
  if (els.pvbadge) { els.pvbadge.hidden = false; els.pvbadge.textContent = text; }
}

/** 用最近一次 load() 的响应把画布恢复成真实状态（退出编辑 / 切视图都走它）。 */
function restoreReal() {
  state.feed = 'real';
  clearPreviewVisual();
  if (!scene || !state.data || !state.cells.length) return;
  scene.setData(state.cells, state.data.library);
  scene.setLayer(state.layer);
  renderStat(state.data);
  setHintFor(state.data.library);
}

function enterEdit() {
  if (!state.rack || state.busy) return;
  state.editing = true;
  state.plan = null;
  if (els.page) els.page.classList.add('a3-editing');
  if (els.edit) {
    els.edit.classList.add('is-on');
    els.edit.textContent = '退出编辑';
  }
  renderEditForm();
  setHint('编辑态：右栏是这座库的参数。改任意几何数字都会立刻在图上看到效果，'
    + '但那是「占位预览」（格口一律画成空位），真实库存状态要等'
    + '「保存参数」之后点「应用到库位」才会出现。');
}

/**
 * 退出编辑：丢弃草稿，画面回真实状态。
 * **不弹确认框**：这一页的草稿随时可以重新填（只有几个数字），
 * 而"点取消还要再确认一次"会让"取消"变成一个不可信的动作。
 * 代价是误点会丢草稿 —— 所以按钮叫「取消」不叫「返回」。
 */
function exitEdit(msg) {
  state.editing = false;
  state.plan = null;
  formEls = null;
  if (pvRaf) { cancelAnimationFrame(pvRaf); pvRaf = 0; }
  if (els.page) els.page.classList.remove('a3-editing');
  if (els.side) els.side.classList.remove('has-plan');
  if (els.edit) {
    els.edit.classList.remove('is-on');
    els.edit.textContent = '编辑参数';
  }
  restoreReal();
  renderSide();
  if (msg) setHint(msg);
}

/* ---------------- 表单 ---------------- */

function numField(k, label, val, opt) {
  const o = opt || {};
  return '<label class="a3-f"><span>' + label + '</span>'
    + '<input id="a3F_' + k + '" data-k="' + k + '" type="number"'
    + ' inputmode="' + (o.dec ? 'decimal' : 'numeric') + '"'
    + ' step="' + (o.dec ? '0.1' : '1') + '"'
    + ' min="' + o.min + '"'
    + ' autocomplete="off" value="' + escapeHtml(String(val)) + '"></label>';
}

/**
 * 渲染参数表单到右栏。
 *
 * 为什么用右栏而不是弹窗：右栏本来就是属性栏（点格口看详情也是它），
 * "看属性"和"改属性"在同一个位置，用户不用在两个注意力焦点之间跳。
 * 弹窗还有个实际问题：3D 画布在弹窗后面看不见，改数字看不到效果 ——
 * 那就把这一页最大的价值（画布预览）挡掉了。
 *
 * 为什么每敲一下就重画而不是等"保存"：用户问的是"13 列变 14 列长什么样"，
 * 这个问题的答案只能靠看。等保存才画，等于让他盲填。
 */
function renderEditForm() {
  const r = state.rack;
  if (!r) return;
  /* 重画表单会重建 #a3Plan（默认 hidden），所以 has-plan 必须一起清：
     这个类是"按钮组要不要吸底"的开关，留着会让按钮压住清单。 */
  if (els.side) els.side.classList.remove('has-plan');

  const ro = (k, v) => '<dt>' + k + '</dt><dd>' + v + '</dd>';
  const changed = fmtTime(r.updated_at);
  let html = '<h2>立库参数</h2>'
    + '<p class="a3-side-hint">' + escapeHtml(r.name || r.library)
    + ' · ' + (changed ? '最后修改 ' + escapeHtml(changed) : '未修改过') + '</p>'
    + '<dl class="a3-frm-ro">'
    + ro('库身份', '<code>' + escapeHtml(r.library) + '</code>')
    + ro('编码前缀', escapeHtml(r.zone) + '（编号 ' + escapeHtml(r.zone) + '-排-列-层-深）')
    + ro('短名', escapeHtml(r.short || '—'))
    + '</dl>'
    + '<p class="a3-side-note">库身份不可修改：它关联着已建库位，改了那批库位就失去归属。</p>'
    + '<details class="a3-details"><summary>从 Excel 填写参数</summary>'
    + '<p class="a3-side-note">下载当前立库模板，填写后导入；只填入表单，保存前不会修改数据。</p>'
    + '<a id="a3ExcelTemplate" href="' + RACK_API + r.id + '/excel-template/">下载参数模板</a>'
    + '<label class="a3-f"><span>选择 Excel 文件</span><input autocomplete="off" id="a3Excel" type="file" accept=".xlsx"></label>'
    + '<button type="button" class="a3-btn" id="a3ExcelImport">导入并预览</button><p id="a3ExcelStatus" role="status"></p></details>'
    + '<h3 class="a3-frm-hd">格口排布</h3>'
    + '<div class="a3-grid">'
    + F_INT.map((f) => numField(f.k, f.label, r[f.k], { min: f.min })).join('')
    + '</div>'
    + '<p class="a3-side-note">列数、层数、巷道数：大于 0 的整数；排数、深数：1、2 或 4。'
    + '当前参数接口未设置其他数量上限；画布最多预览 20,000 格。</p>'
    + '<div class="a3-derived" id="a3Derived" data-testid="a3-derived"></div>'
    + '<p class="a3-warn-line" id="a3Validation" role="alert"></p>'
    + '<h3 class="a3-frm-hd">库体尺寸与位置（米，1 位小数）</h3>'
    + '<div class="a3-grid">'
    + F_M.map((f) => numField(f.k, f.label, r[f.k], { min: f.min, dec: true })).join('')
    + '</div>'
    + '<p class="a3-side-note">尺寸与位置用于库体标注与大屏摆放；'
    + '格口排布由货架结构决定，不随库房尺寸变化。</p>'
    /* 备注默认折叠：它是可选字段，但内容可能很长（A 库那条注释有 200 多字）。
       展开着就把「保存参数」推出视口 —— 主操作看不见等于没有。
       折叠不藏信息：summary 上标出"有内容"，点一下就能看。 */
    + '<details class="a3-details">'
    + '<summary>备注' + (r.note ? '<span class="a3-note-flag">有内容</span>' : '') + '</summary>'
    + '<textarea id="a3F_note" data-k="note" rows="3" autocomplete="off"></textarea>'
    + '</details>'
    + '<p class="a3-side-note" id="a3Dirty" data-testid="a3-dirty" hidden>'
    + '参数有未保存的改动；点击「应用到库位」将先保存参数，再预览库位变更。</p>'
    + '<div class="a3-act a3-act-sticky">'
    + '<button class="a3-btn" id="a3Cancel" data-testid="a3-cancel" type="button">取消</button>'
    + '<button class="a3-btn a3-btn-primary" id="a3Save" data-testid="a3-save" type="button">保存参数</button>'
    + '<button class="a3-btn a3-btn-warn" id="a3Apply" data-testid="a3-apply" type="button">应用到库位</button>'
    + '</div>'
    + '<div id="a3Plan" class="a3-plan" data-testid="a3-plan" hidden></div>';

  els.side.innerHTML = html;

  formEls = {};
  F_INT.concat(F_M).forEach((f) => {
    const inp = document.getElementById('a3F_' + f.k);
    if (!inp) return;
    formEls[f.k] = inp;
    /* 只有**几何四列**改了才会改变画面 —— 内核按 cols/rows/depths/levels 建体块，
       巷道数 / 尺寸 / 位置都不参与建体块。让它们也触发重画，会得到一个很难解释的
       现象：只改了一个备注，满库的货突然画成一片空位（判据①的失败形态反过来发生）。 */
    const geom = (f.k === 'cols' || f.k === 'rows' || f.k === 'depths' || f.k === 'levels');
    const h = () => { document.getElementById('a3Validation').textContent = ''; renderDerived(); if (geom) queuePreview(); syncActions(); };
    inp.addEventListener('input', h);
    inp.addEventListener('change', h);
  });
  const note = document.getElementById('a3F_note');
  if (note) {
    formEls.note = note;
    note.value = r.note || '';
    /* 备注只影响"有没有未保存的改动"，与画面无关 */
    const h = () => { renderDerived(); syncActions(); };
    note.addEventListener('input', h);
    note.addEventListener('change', h);
  }
  const excelImport = document.getElementById('a3ExcelImport');
  if (excelImport) excelImport.addEventListener('click', async () => {
    const inp = document.getElementById('a3Excel'), status = document.getElementById('a3ExcelStatus');
    const file = inp && inp.files[0], rack = state.rack, editing = state.editing;
    if (!file) { status.textContent = '请先选择 Excel 文件'; return; }
    const before = Object.fromEntries(Object.entries(formEls || {}).map(([key, input]) => [key, input.value]));
    excelImport.disabled = true; status.textContent = '正在检查文件…';
    try {
      const data = new FormData(); data.append('file', file);
      const response = await fetch(RACK_API + rack.id + '/excel-preview/', {method:'POST', credentials:'same-origin', headers:{'Accept':'application/json','X-CSRFToken':csrfToken()}, body:data});
      const body = await response.json(); if (!response.ok) throw Error(body.message || body.detail || '文件读取失败');
      if (!editing || !state.editing || state.rack?.id !== rack.id || state.rack?.revision !== rack.revision || !document.contains(status)) return;
      if (Object.entries(before).some(([key, value]) => formEls[key]?.value !== value)) { status.textContent = '表单已变化，请重新导入。'; return; }
      const fields = body.data.fields;
      for (const [key, value] of Object.entries(fields)) { if (formEls[key]) formEls[key].value = value; }
      renderDerived(); if (['cols','rows','depths','levels'].some(key => Number(fields[key]) !== Number(rack[key]))) queuePreview(); syncActions(); status.textContent = '已填入表单，请检查预览后保存参数。';
    } catch (e) { if (document.contains(status)) status.textContent = e.message; }
    finally { if (document.contains(excelImport)) excelImport.disabled = false; }
  });
  const btnCancel = document.getElementById('a3Cancel');
  const btnSave = document.getElementById('a3Save');
  const btnApply = document.getElementById('a3Apply');
  if (btnCancel) btnCancel.addEventListener('click', () => exitEdit('已取消：未保存的改动丢弃，画面回到真实格口状态。'));
  if (btnSave) btnSave.addEventListener('click', saveParams);
  if (btnApply) btnApply.addEventListener('click', startApply);

  renderDerived();
  syncActions();
}

function readInts() {
  const g = {};
  for (let i = 0; i < F_INT.length; i++) {
    const f = F_INT[i];
    const inp = formEls && formEls[f.k];
    if (!inp) return null;
    const raw = String(inp.value || '').trim();
    if (raw === '') return null;
    const n = Number(raw);
    if (!Number.isFinite(n)) return null;
    g[f.k] = Math.round(n);
  }
  return g;
}

function readMetres() {
  const m = {};
  for (let i = 0; i < F_M.length; i++) {
    const f = F_M[i];
    const inp = formEls && formEls[f.k];
    if (!inp) return null;
    const raw = String(inp.value || '').trim();
    if (raw === '') return null;
    const n = Number(raw);
    if (!Number.isFinite(n)) return null;
    /* 保留 3 位：后端是毫米整数，1 位小数（0.1m）已经不是它的最小刻度了 */
    m[f.k] = Math.round(n * 1000) / 1000;
  }
  return m;
}

/**
 * 派生数字区：格口数 / 已建库位 / 差异。**判据二的落点**。
 *
 * `diff` 不是"错误"，是"参数与库位现状不同步"这个事实 —— 它必须一直在眼前，
 * 因为接下来要做的动作（保存 / 应用到库位）正是围绕它展开的。
 */
function renderDerived() {
  const box = document.getElementById('a3Derived');
  if (!box) return;
  const g = readInts();
  const m = readMetres();
  const built = state.rack ? Number(state.rack.location_count || 0) : 0;
  if (!g || !m) {
    box.innerHTML = '<span class="a3-warn-line">数字没填全或不是数字 —— 格口数与差异算不出来</span>';
    return;
  }
  const slots = g.cols * g.rows * g.depths * g.levels;
  const diff = slots - built;
  const sign = diff > 0 ? '+' : '';
  let html = '<p class="a3-dv" data-testid="a3-derived-line">'
    + '格口数 = ' + g.cols + ' × ' + g.rows + ' × ' + g.depths + ' × ' + g.levels
    + ' = <b>' + slots + '</b>'
    + ' ｜ 已建库位 <b>' + built + '</b>'
    + ' ｜ 差异 <b>' + sign + diff + '</b></p>';
  if (diff !== 0) {
    html += '<p class="a3-warn-line">格口数 ' + slots + ' ≠ 已建库位 ' + built
      + '（差 ' + sign + diff + '）：保存只改参数，库里的库位行不会跟着变 —— '
      + '要点「应用到库位」才会重建。</p>';
  }
  /* 排数 / 深数的白名单（后端只认 1/2/4）。提前说，别等一次往返才报错 ——
     但**不阻止预览**：用户想看"3 排长什么样"是正当的，只是保存会被拒。 */
  if ([1, 2, 4].indexOf(g.rows) < 0) {
    html += '<p class="a3-warn-line">排数填的是 ' + g.rows
      + '：目前仅支持 1、2 或 4，请修改后保存。</p>';
  }
  if ([1, 2, 4].indexOf(g.depths) < 0) {
    html += '<p class="a3-warn-line">深数填的是 ' + g.depths
      + '：目前仅支持 1、2 或 4，请修改后保存。</p>';
  }
  if (slots > MAX_PREVIEW_CELLS) {
    html += '<p class="a3-warn-line">超过 20,000 格，画布不会更新预览；请检查数量，保存和库位变更仍需单独确认。</p>';
  }
  box.innerHTML = html;
}

/** 草稿与**已保存**参数有没有差别（决定「应用到库位」能不能点）。 */
function isDirty() {
  const r = state.rack;
  if (!r) return false;
  const g = readInts();
  const m = readMetres();
  if (!g || !m) return true;    /* 填坏了也算"有改动"：保存按钮要能点，让后端来说哪里不对 */
  for (let i = 0; i < F_INT.length; i++) {
    const k = F_INT[i].k;
    if (g[k] !== Number(r[k])) return true;
  }
  for (let i = 0; i < F_M.length; i++) {
    const k = F_M[i].k;
    if (Math.abs(m[k] - Number(r[k])) > 1e-6) return true;
  }
  const note = formEls && formEls.note ? formEls.note.value : '';
  return note !== (r.note || '');
}

function syncActions() {
  const save = document.getElementById('a3Save');
  const apply = document.getElementById('a3Apply');
  const dirty = document.getElementById('a3Dirty');
  if (!save || !apply) return;
  const changed = isDirty();
  save.disabled = !!state.busy;
  /* 应用前先保存草稿，仍须展示变更清单并由用户确认。 */
  apply.disabled = !!state.busy;
  apply.title = changed ? '先保存参数，再预览库位变更' : '';
  if (dirty) dirty.hidden = !changed;
}

/* ---------------- 预览（判据一） ---------------- */

/**
 * 生成占位格口：全部 free、编号留空。
 *
 * 为什么全 free 而不是保留原状态：新几何下的格子与旧库位**不是同一个东西**
 * （新增的 40 格根本没有库位行），把旧状态"映射"过来会造出一种看着合理、
 * 实际不存在的库存图。留白 = 诚实。
 *
 * 为什么编号留空：编号是后端的事（flatten 也只照抄）。参数还没保存、
 * 库位还没重建，这个编号此刻并不存在 —— 编一个出来就是在页面上造假数据。
 *
 * 顺序必须与 flatten() 完全一致（layer → row → col → depth），因为它同样会被
 * 当 instanceId 用；不一致不会报错，只会点这格显示那格。
 */
function placeholderCells(g) {
  const out = [];
  for (let layer = 1; layer <= g.levels; layer++) {
    for (let row = 1; row <= g.rows; row++) {
      for (let col = 1; col <= g.cols; col++) {
        for (let depth = 1; depth <= g.depths; depth++) {
          out.push({
            code: '', row, col, depth, layer,
            state: 'free', qty: '0', location_id: null, stock: null,
          });
        }
      }
    }
  }
  return out;
}

function queuePreview() {
  if (pvRaf) return;
  pvRaf = requestAnimationFrame(() => { pvRaf = 0; buildPreview(); });
}

/** 按右栏草稿重画预览（不写库、不改 state.data）。 */
function buildPreview() {
  if (!state.editing || !scene) return;
  const g = readInts();
  if (!g) return;                      /* 还没填全：保持上一帧，不要把画面清空 */
  const slots = g.cols * g.rows * g.depths * g.levels;
  if (!slots) return;

  if (slots > MAX_PREVIEW_CELLS) {
    setHint('预览：格口数 ' + slots + ' 超过 ' + MAX_PREVIEW_CELLS
      + ' 个，画面先不重画（这么大的库多半是某个数字填错了）。保存不受影响，'
      + '但请先确认列数 / 层数是不是多打了一位。');
    return;
  }

  const base = (state.data && state.data.library) || {};
  state.pvLib = {
    code: state.lib,
    zone: state.rack ? state.rack.zone : base.zone,
    name: state.rack ? state.rack.name : base.name,
    cols: g.cols, rows: g.rows, depths: g.depths, levels: g.levels,
  };
  state.pvCells = placeholderCells(g);
  state.feed = 'preview';
  state.pvSaved = false;

  scene.setData(state.pvCells, state.pvLib);
  scene.setLayer(state.layer);
  fillLayerSelect(g.levels);           /* 层数改了，电梯与下拉要跟着重建 */
  renderStatPreview(slots);
  setPreviewHint();
  markPreviewVisual('预览 · 参数未保存，图上格口是占位');
  state.ready = true;
  showState(null);
}

function renderStatPreview(slots) {
  const built = state.rack ? Number(state.rack.location_count || 0) : 0;
  const diff = slots - built;
  setStat('<b class="a3-pv">预览</b> · 格口 <b>' + slots + '</b> 格（占位，一律画成空位）'
    + ' ｜ 已建库位 <b>' + built + '</b>'
    + ' ｜ 差异 <b>' + (diff > 0 ? '+' : '') + diff + '</b>');
}

function setPreviewHint() {
  setHint('预览：参数未保存，图上格口全为占位（真实状态未应用）。'
    + '占用 / 锁定这些真实状态要等「保存参数」之后再点「应用到库位」建出库位才会出现 —— '
    + '现在看到的空格不代表这座库的货没了。');
  els.hint.classList.add('is-preview');
}

/* ---------------- 保存参数（判据二） ---------------- */

function buildPatch(r) {
  const g = readInts();
  const m = readMetres();
  const patch = {};
  if (g) {
    F_INT.forEach((f) => {
      if (g[f.k] !== Number(r[f.k])) patch[f.k] = g[f.k];
    });
  }
  if (m) {
    F_M.forEach((f) => {
      if (Math.abs(m[f.k] - Number(r[f.k])) > 1e-6) patch[f.k] = m[f.k];
    });
  }
  const note = formEls && formEls.note ? formEls.note.value : (r.note || '');
  if (note !== (r.note || '')) patch.note = note;
  return patch;
}

function saveParams() {
  const r = state.rack;
  if (!r || state.busy) return Promise.resolve(false);
  const invalid = (message) => {
    const box = document.getElementById('a3Validation');
    if (box) box.textContent = message;
    setHint(message);
    return Promise.resolve(false);
  };
  for (const field of F_INT) {
    const raw = formEls?.[field.k]?.value.trim();
    const value = Number(raw);
    if (!raw || !Number.isInteger(value) || value < field.min) {
      return invalid(field.label + '请填写大于或等于 ' + field.min + ' 的整数。');
    }
    if ((field.k === 'rows' || field.k === 'depths') && ![1, 2, 4].includes(value)) {
      return invalid(field.label + '目前只支持 1、2 或 4，请修改后再保存或应用。');
    }
  }
  if (!readMetres()) {
    return invalid('请完整填写有效的库体尺寸与位置。');
  }
  const patch = buildPatch(r);
  if (!Object.keys(patch).length) {
    setHint('没有改动，不用保存。');
    return Promise.resolve(true);
  }
  /* 乐观锁：**必带** revision。不带的话后端 400（它刻意不猜"你要改哪一版"），
     带了但不是当前版本 → 409。这样"两个人同时改"会变成一次可见的冲突，
     而不是"后保存的静默覆盖前一个"。 */
  patch.revision = r.revision;
  state.busy = true;
  syncActions();
  return jsonSend('PATCH', RACK_API + r.id + '/', patch)
    .then(({ status, body }) => {
      if (status === 200 && body && body.data) {
        /* 以后端返回的那一行为准（revision 由它 +1，其他字段也可能是它规范化过的） */
        state.rack = body.data;
        state.racks = state.racks.map((x) => (x.library === body.data.library ? body.data : x));
        /* 只在**画布确实处于占位预览**时才改水印措辞。
           若这次只改了尺寸/备注（画面仍是真实格口），却挂出"图上格口是占位"，
           那是让提示条替画布说谎 —— 比不提示更糟。 */
        if (state.feed === 'preview') {
          state.pvSaved = true;
          markPreviewVisual('参数已保存 · 库位未重建（图上格口是占位）');
        }
        const built = Number(state.rack.location_count || 0);
        const slots = Number(state.rack.slot_count || 0);
        const diff = slots - built;
        setHint('参数已保存。'
          + (diff === 0
            ? '格口数与已建库位一致（' + slots + ' = ' + built + '），不用重建库位。'
            : '库位仍是旧的 —— 格口 ' + slots + ' vs 已建库位 ' + built
              + '（差 ' + (diff > 0 ? '+' : '') + diff + '），点「应用到库位」才会重建。'));
        renderEditForm();
        return true;
      }
      handleWriteError(status, body);
      return false;
    })
    .catch((e) => { setHint('保存失败：' + (e && e.message ? e.message : e)); return false; })
    .finally(() => { state.busy = false; syncActions(); });
}

/**
 * 写操作失败的统一出口。
 * 409 有**两种**含义，文案不能混：40900 = 乐观锁冲突（别人先改了），
 * 其它 409 = 业务闸门（例如库已停用）。前者要"刷新后重试"，后者要"先处理那个状态"。
 */
function handleWriteError(status, body) {
  const msg = msgOf(body, status);
  if (status === 409 && body && body.code === 40900) {
    setHintHtml('这座库的参数已被别人改过（<b>' + escapeHtml(msg) + '</b>）。'
      + '请先 <button class="a3-btn a3-btn-inline" id="a3RefreshRack" type="button">'
      + '重新读取参数</button> 再改 —— 直接重试还是会冲突。');
    const b = document.getElementById('a3RefreshRack');
    if (b) b.addEventListener('click', refreshRack);
    return;
  }
  setHint(msg);
}

function setHintHtml(html) {
  if (!els.hint) return;
  els.hint.innerHTML = html;
}

/** 重新读参数：丢弃草稿（草稿基于旧 revision，留着只会再冲突一次）。 */
function refreshRack() {
  return loadRacks().then(() => {
    if (!state.editing) return null;
    /* 草稿作废 → 画面也必须回到真实格口状态：
       否则会停在"旧参数算出来的占位图 + 新参数的表单"这个自相矛盾的组合上。 */
    state.feed = 'real';
    clearPreviewVisual();
    return load().then(() => {
      if (state.editing) renderEditForm();
      /* 提示里也不报 revision（同上：那是内部计数器）。草稿确实清空了，
         这个事实要留着 —— 否则用户会以为刚填的东西还在。 */
      setHint('已重新读取参数。右栏里的草稿已清空 —— 它是基于改之前那一版填的。');
    });
  });
}

/* ---------------- 应用到库位（判据二 + 判据三） ---------------- */

/**
 * 变更清单区的开关（**唯一写入点**）。
 * 顺带切 `has-plan` 类：按钮组在清单出现后必须从"吸底"改回普通流，
 * 否则它会盖住清单最下面的「确认执行」—— 两颗按钮叠在一起，点哪个都危险。
 */
function setPlanOpen(open) {
  const box = document.getElementById('a3Plan');
  if (box) {
    box.hidden = !open;
    if (!open) box.innerHTML = '';
  }
  if (els.side) els.side.classList.toggle('has-plan', !!open);
  if (!open) state.plan = null;
}

function setPlanMsg(text) {
  const box = document.getElementById('a3Plan');
  if (!box) return;
  setPlanOpen(true);
  box.innerHTML = '<p class="a3-side-note">' + escapeHtml(text) + '</p>';
}

function codesHtml(codes, label) {
  const list = Array.isArray(codes) ? codes : [];
  if (!list.length) return '<p class="a3-side-note">（没有）</p>';
  return '<h4>' + escapeHtml(label) + '（前 ' + list.length + ' 个）</h4>'
    + '<div class="a3-codes">'
    + list.map((c) => '<code>' + escapeHtml(c) + '</code>').join('')
    + '</div>';
}

/**
 * 第一步永远是 dry_run：只算三类清单，**不写库**。
 * 为什么必须先预览：apply 会增删 Location 行（事实记录），
 * 删错一行就是"图上没了、库里还有、可能压着货"的幽灵格口。
 */
async function startApply() {
  if (!state.rack || state.busy) return;
  if (isDirty() && !await saveParams()) return;
  const r = state.rack;
  if (!r || state.busy) return;
  state.busy = true;
  syncActions();
  setPlanMsg('正在算变更清单（dry-run，不写库）…');
  jsonSend('POST', RACK_API + r.id + '/apply/?dry_run=1', { dry_run: 1 })
    .then(({ status, body }) => {
      if (status === 200 && body && body.data) { renderPlan(body.data); return; }
      if (status === 409) { renderBlocked(body); return; }
      setPlanMsg('算变更清单失败：' + msgOf(body, status));
    })
    .catch((e) => setPlanMsg('算变更清单失败：' + (e && e.message ? e.message : e)))
    .then(() => { state.busy = false; syncActions(); });
}

function renderPlan(plan) {
  state.plan = plan;
  const box = document.getElementById('a3Plan');
  if (!box) return;
  const add = Number(plan.add || 0);
  const remove = Number(plan.remove || 0);
  const keep = Number(plan.keep || 0);

  let html = '<h3>将要发生的变更（预览，未写库）</h3>'
    + '<p class="a3-plan-sum" data-testid="a3-plan-sum">新增 <b>' + add + '</b>'
    + ' · 删除 <b>' + remove + '</b> · 保持 <b>' + keep + '</b></p>';

  if (remove > 0) {
    /* 判据二：这条不能缩成一行小字。删库位是这个接口里最危险的部分。 */
    html += '<p class="a3-danger-line">将删除 ' + remove + ' 个库位行。'
      + '有货的格口不会被删 —— 只要有一个要删的格口压着货，整次操作会失败，'
      + '一行库位都不动。</p>';
  }
  /* 后端在 dry-run 里就已经算出"哪些要删的格口有货"（blocked_codes）。
     提前摆出来，用户就不用"先点确认再被拒" —— 那一次往返除了让人受惊，
     没有任何信息增益。 */
  const blockedCodes = Array.isArray(plan.blocked_codes) ? plan.blocked_codes : [];
  if (blockedCodes.length) {
    html += '<p class="a3-danger-line">其中 ' + blockedCodes.length
      + ' 个格口存在库存引用或编码归属冲突，点「确认执行」会被整单拒绝，'
      + '一行库位都不会动。请先清货，或把参数改成让这些格口仍然存在。</p>'
      + codesHtml(blockedCodes, '存在冲突的格口');
  }
  if (Number(plan.unattributed || 0) > 0) {
    html += '<p class="a3-side-note">另有 ' + plan.unattributed
      + ' 行同区库位归属不明（不是这座库的），不会自动删。</p>';
  }
  html += codesHtml(plan.add_codes, '新增 ' + add + ' 个');
  if (remove > 0) html += codesHtml(plan.remove_codes, '删除 ' + remove + ' 个');
  html += '<p class="a3-side-note">保持 ' + keep + ' 个不变（已有库位按编号对齐，不动）。</p>'
    + '<div class="a3-act">'
    + '<button class="a3-btn" id="a3PlanCancel" data-testid="a3-plan-cancel" type="button">不执行</button>'
    + '<button class="a3-btn a3-btn-danger" id="a3PlanGo" data-testid="a3-plan-go" type="button">确认执行</button>'
    + '</div>';

  setPlanOpen(true);
  box.innerHTML = html;
  const cancel = document.getElementById('a3PlanCancel');
  const go = document.getElementById('a3PlanGo');
  if (cancel) {
    cancel.addEventListener('click', () => {
      setPlanOpen(false);
      setHint('没有执行。库位一行都没动，参数也没变。');
    });
  }
  if (go) go.addEventListener('click', execApply);
  /* 点在视口外等于"点了没反应"：右栏是滚动容器，清单可能落在下方 */
  if (box.scrollIntoView) box.scrollIntoView({ block: 'nearest' });
}

function execApply() {
  const r = state.rack;
  if (!r || state.busy) return;
  state.busy = true;
  const go = document.getElementById('a3PlanGo');
  if (go) { go.disabled = true; go.textContent = '执行中…'; }
  jsonSend('POST', RACK_API + r.id + '/apply/', {})
    .then(({ status, body }) => {
      if (status === 200 && body && body.data) {
        const d = body.data;
        const msg = '已重建库位：新增 ' + (d.created || 0) + ' / 删除 ' + (d.deleted || 0)
          + ' / 保持 ' + (d.keep || 0) + '。图上占用状态已按新库位重新读取。';
        /* 库位真的重建了 —— 占位预览到此结束，画布必须回到真实数据 */
        clearPreviewVisual();
        state.feed = 'real';
        setPlanOpen(false);
        /* 顺序：先刷参数（新 location_count）→ 再刷格口 → 最后重画表单，
           这样右栏的「差异」会变成 0，而不会停在旧值上骗人。 */
        loadRacks()
          .then(() => load())
          .then(() => {
            if (state.editing) renderEditForm();
            setHint(msg);
          });
        return;
      }
      if (status === 409) { renderBlocked(body); return; }
      setPlanMsg('应用失败：' + msgOf(body, status));
    })
    .catch((e) => setPlanMsg('应用失败：' + (e && e.message ? e.message : e)))
    .then(() => { state.busy = false; syncActions(); });
}

/**
 * 409：有货的格口不能删（判据三）。
 * 三件事必须一起说：哪些格口、为什么、以及"一行库位都没动"——
 * 最后这句是用户最需要知道的（否则他会怀疑是不是删了一半）。
 */
function renderBlocked(body) {
  const box = document.getElementById('a3Plan');
  const list = (body && body.blocked) || [];
  if (!box) return;
  let html = '<h3>没有执行 —— 一行库位都没动</h3>';
  if (list.length) {
    html += '<p class="a3-danger-line">以下 ' + list.length
      + ' 个格口有货，不能删除。请先清货，或把参数改回让这些格口仍然存在。</p>'
      + '<div class="a3-blocked" data-testid="a3-blocked">'
      + list.map((b) => '<div class="a3-blk"><code>' + escapeHtml(b.code || '')
        + '</code><span>' + escapeHtml(b.reason || '') + '</span></div>').join('')
      + '</div>';
  } else {
    /* 没有清单的 409 是另一种闸门（例如库已停用）：只把后端的话原样摆出来 */
    html += '<p class="a3-warn-line">' + escapeHtml(msgOf(body, 409)) + '</p>';
  }
  html += '<div class="a3-act">'
    + '<button class="a3-btn" id="a3BlockedOk" type="button">知道了</button></div>';
  setPlanOpen(true);
  box.innerHTML = html;
  const ok = document.getElementById('a3BlockedOk');
  if (ok) {
    ok.addEventListener('click', () => { setPlanOpen(false); });
  }
  if (box.scrollIntoView) box.scrollIntoView({ block: 'nearest' });
  setHint('应用被拒绝：有货的格口不能删（清单在右栏，可滚动）。'
    + '一行库位都没动，参数也没变 —— 没有留下半套几何。');
}

/* ==========================================================================
   七、页面（统计条 / 侧栏 / 状态遮罩 / 提示）
   ========================================================================== */

function libLabel(code) {
  const hit = LIBS.filter((l) => l.code === code)[0];
  return hit ? hit.label : code;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (ch) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

function setStat(html) { els.stat.innerHTML = html; els.stat.removeAttribute('title'); }
function markSlotRead() {
  state.lastSlotRead = new Date();
  const item = document.getElementById('a3SlotReadTime');
  if (item) item.textContent = state.lastSlotRead.toLocaleString('zh-CN', {hour12: false});
}
/* 提示条是**唯一**的"操作说明书"，所以它的样式也必须跟着语义走：
   普通提示 = 灰；预览提示 = 琥珀加粗（判据①）。清标记放在这里而不是
   各个调用点，避免"某处忘了清，出了编辑态提示条还是黄的"。 */
function setHint(text) {
  els.hint.classList.remove('is-preview');
  els.hint.textContent = text;
}

function showState(html) {
  if (!els.state) return;
  if (!html) { els.state.hidden = true; els.state.innerHTML = ''; return; }
  els.state.hidden = false;
  els.state.innerHTML = html;
}

function fillLayerSelect(levels) {
  const cur = state.layer;
  els.layer.innerHTML = '<option value="all">全部层</option>';
  for (let n = 1; n <= levels; n++) {
    const o = document.createElement('option');
    o.value = String(n);
    o.textContent = `第 ${n} 层`;
    els.layer.appendChild(o);
  }
  /* 换库后层数会变（A 5 层 / 四向 12 层）：原来选的层若超出范围就回「全部层」 */
  const keep = (cur === 'all') || (Number(cur) >= 1 && Number(cur) <= levels);
  state.layer = keep ? cur : 'all';
  els.layer.value = String(state.layer);
  /* 电梯与下拉是**同一份状态的两个入口**，所以每次重建下拉就跟着重建电梯 ——
     只在下拉变的时候同步、下拉重建时忘了同步，是这类"两个控件一个状态"
     最常见的分叉。 */
  buildLift(levels);
}

/* ---------------- 楼层导航（"电梯"）----------------

   为什么按钮**驱动下拉**、而不是自己再调一次渲染：
   层过滤已经有唯一入口（#a3Layer 的 change → repaintAll）。电梯自己再算一遍，
   就成了两条路径各渲染一次 —— 今天结果一样，哪天改了一处就会分叉，而且不报错。
   所以这里只做三件事：设 select 的值、派发 change、回写高亮。

   高亮为什么由 syncLift() 统一回写（而不是点击时顺手设一下）：
   用户完全可能从**下拉**里改层（页头就有），那时按钮也得跟着亮；如果只在点击
   回调里设高亮，两边就会打架 —— 界面上表现为"按钮亮着第 3 层，画面却是全部层"。 */

function buildLift(levels) {
  if (!els.lift) return;
  els.lift.innerHTML = '';

  const addBtn = (value, layerNo) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'a3-lift-btn';
    btn.setAttribute('data-testid', 'a3-lift-' + value);
    /* 悬停标题带该层真实格口数（与 2D 页电梯同款）：不用点进去就知道哪层空。
       预览态没有真实格口数（画的是占位），标题就直说"预览"，不编一个 0 格出来。 */
    const stats = layerStats(layerNo);
    const head = (layerNo === 'all' ? '全部层' : `第 ${layerNo} 层`);
    btn.title = (stats === null)
      ? `${head} · 预览（占位，参数未保存）`
      : head + ` · ${stats.total || 0} 格（占用 ${stats.used || 0} · 锁定 ${stats.locked || 0}`
        + (stats.damaged ? ` · 损坏 ${stats.damaged}` : '') + (stats.unregistered ? ` · 未建档 ${stats.unregistered}` : '') + (stats.absent ? ` · 不存在 ${stats.absent}` : '') + '）';
    btn.innerHTML = layerNo === 'all'
      ? '<span>全</span><small>部</small>'
      : `<span>${layerNo}</span><small>层</small>`;
    /* 读屏软件念的是文字；"全 部" 被念成"全 部"没问题，但显式给个 aria-label
       更稳（层数多了以后"3 层"比"3层"更容易读对）。 */
    btn.setAttribute('aria-label', layerNo === 'all' ? '全部层' : `第 ${layerNo} 层`);
    btn.addEventListener('click', () => {
      /* 值没变就别派发 —— 无谓地重绘 520 个实例（四向库 6528 个） */
      const next = String(value);
      if (els.layer.value !== next) {
        els.layer.value = next;
        els.layer.dispatchEvent(new Event('change'));
      }
      syncLift();
    });
    els.lift.appendChild(btn);
  };

  addBtn('all', 'all');
  for (let n = 1; n <= levels; n++) addBtn(n, n);
  syncLift();
}

/**
 * 某层的统计（'all' = 全库合计）。接口没给时回空对象，别让标题变 NaN。
 *
 * 预览态返回 `null`（而不是空对象）：空对象的标题会写成"0 格"，而 0 格是个
 * **具体的假数字**（画面上一堆占位格）。buildLift 拿到 null 就改说"预览（占位）"。
 */
function layerStats(layerNo) {
  if (state.feed === 'preview') return null;
  const d = state.data || {};
  if (layerNo === 'all') return d.stats || {};
  const hit = (d.layers || []).filter((x) => Number(x.layer) === Number(layerNo))[0];
  return (hit && hit.stats) || {};
}

/** 把高亮与 aria-current 对齐到 #a3Layer 的当前值（**唯一**的高亮写入点） */
function syncLift() {
  if (!els.lift || !els.layer) return;
  const cur = String(els.layer.value);
  Array.prototype.forEach.call(els.lift.children, (btn) => {
    const on = btn.getAttribute('data-testid') === 'a3-lift-' + cur;
    btn.classList.toggle('is-on', on);
    /* 只靠配色的话，色觉障碍用户读不出"现在在哪层"（本项目反复强调的一条） */
    btn.setAttribute('aria-current', on ? 'true' : 'false');
  });
  /* 切到第 N 层后把当前按钮滚进可视区：四向库 12 层时电梯可能已滚动，
     不滚的话"刚点了什么"看不见（列表本身不滚，只滚容器）。 */
  const on = els.lift.querySelector('.is-on');
  if (on && on.scrollIntoView) on.scrollIntoView({ block: 'nearest' });
}

function fillLibSelect() {
  els.lib.innerHTML = '';
  LIBS.forEach((l) => {
    const o = document.createElement('option');
    o.value = l.code;
    o.textContent = l.label;
    if (l.code === state.lib) o.selected = true;
    els.lib.appendChild(o);
  });
}

function renderStat(data) {
  if (!data) { setStat(''); return; }
  const s = data.stats || {};
  const layerTxt = (state.layer === 'all') ? '全部层' : `第 ${state.layer} 层`;
  /* 单层统计用该层 stats，不用全库合计 —— 两个数混着显示最容易误读
     （"占用 12" 是这层 12 个还是全库 12 个？）。 */
  let scope = s;
  if (state.layer !== 'all') {
    const L = (data.layers || []).filter((x) => Number(x.layer) === Number(state.layer))[0];
    if (L) scope = L.stats || s;
  }
  /* 外观来源（2026-11-12，契约 v1.12）：同一屏上"这个横梁色从哪来"必须有答案。
     没有这一句，排障时会出现"我在画布改了颜色，为什么这里没变" ——
     而真相可能是这库的外观还来自旧发布版本（source=scene），或结构变更后没重新保存。 */
  const st = (data.library && data.library.canvas_style) || null;
  const styleTxt = st
    ? ` ｜ 外观：${st.source === 'rack' ? '库配置' : '场景发布'}`
      + (st.structure_mismatch ? '（库参数已变更，外观需重新保存）' : '')
    : ' ｜ 外观：默认色';
  const damageTxt = Object.prototype.hasOwnProperty.call(scope, 'damaged')
    ? ` · 损坏 <b>${scope.damaged}</b>` : '';
  const absentTxt = Object.prototype.hasOwnProperty.call(scope, 'absent')
    ? ` · 不存在 <b>${scope.absent}</b>` : '';
  setStat(`${layerTxt} · 规划格口 <b>${scope.total || 0}</b> 格 ｜ 正常有货 <b title="不含已锁定或损坏的有货库位">${scope.used || 0}</b>`
    + ` · 正常无货（可能预占） <b title="可能包含已预占库位，不等同于可用库位">${scope.free || 0}</b>`
    + ` · 锁定 <b>${scope.locked || 0}</b>` + damageTxt
    + ` · 未建档 <b>${scope.unregistered || 0}</b>` + absentTxt
    + ` ｜ 全库 <b>${s.total || 0}</b> 格` + styleTxt
    + (state.lastSlotRead ? ` ｜ 本机读取时间 <span id="a3SlotReadTime" title="浏览器成功读取库位数据的时间，不代表设备采集时间">${state.lastSlotRead.toLocaleString('zh-CN', {hour12: false})}</span>` : ''));
  els.stat.title = '格口按损坏、锁定、有货、无货依次分类；正常无货可能包含预占，不能直接视为可用库位。';
}

/**
 * 「整片未建档」时侧栏要说的话。
 * 为什么不是一句"无数据"：用户点了一下什么都没发生，会以为**程序坏了**。
 * 正确的说法是三段：这库什么状态 → 为什么点不出东西 → 去哪儿能看逐格。
 */
function renderSideUnregistered() {
  els.side.innerHTML = '<h2>格口详情</h2>'
    + '<p class="a3-side-hint">该库尚未建立库位，画面仅展示货架结构，因此没有库位编号和库存信息。</p>'
    + '<p class="a3-side-hint">请通过上方「编辑参数」，核对货架规格后选择「应用到库位」；确认前可先查看新增和删除清单。没有编辑权限时，请联系管理员。</p>'
    + '<p class="a3-side-hint"><a href="/app/wms-grid/">打开库位网格 →</a></p>';
}

/**
 * 2.5D（iso）的侧栏：选中对象是**层块**，不是格口。
 *
 * 为什么不能沿用下面那套格口详情：iso 的 onPick 第一参数是
 * `{layer, total, occupied, ratio, bucket, reason}`，**没有 code / row / col**。
 * 硬套模板会渲染出一堆 `undefined`（更糟的是拿 index 去读 cells[index]，
 * 读到一个真实但无关的格口 —— 界面上看着完全正常，只有懂业务的人能发现不对）。
 *
 * 文案要给的是"这一层多满"，并明确告诉用户"想看单个格口该去哪"——
 * 2.5D 的信息粒度是层，这一点不写出来，用户会以为点不出格口是 bug。
 */
function renderSideLayer() {
  const L = state.selLayer;
  if (!L) {
    els.side.innerHTML = '<h2>层块详情</h2>'
      + '<p class="a3-side-hint">点任意层块查看该层占用率。2.5D 是按层看体量的视图，'
      + '要看单个格口请切到「透视 3D」，或打开 2D 库位网格。</p>';
    return;
  }
  const bucket = BUCKET_LABEL[L.bucket] || '—';
  const ratio = Math.round(Number(L.ratio || 0) * 1000) / 10;
  const cls = L.bucket ? 'bk-' + escapeHtml(L.bucket) : 'bk-empty';
  const wholeUnreg = !!(scene && scene.probe && scene.probe.wholeUnreg);
  els.side.innerHTML = '<h2>层块详情</h2><dl>'
    + `<dt>层号</dt><dd>第 ${escapeHtml(String(L.layer))} 层</dd>`
    + `<dt>占用率</dt><dd>${ratio}% <span class="tag ${cls}">${bucket}</span></dd>`
    + `<dt>格口</dt><dd>占用 ${Number(L.occupied || 0)} / 共 ${Number(L.total || 0)}</dd>`
    + '</dl>'
    + '<p class="a3-side-note">三档判据：占用 0 = 空层；占用率 &lt; 50% = 半层；'
    + '≥ 50% = 满层。</p>'
    + (wholeUnreg
      ? '<p class="a3-side-note">这座库<b>未落库位主数据</b>，所以每层的「占用」恒为 0 ——'
        + ' 那不是没货，是没建档。请核对参数并应用到库位后再查看。</p>'
      : '')
    + '<p class="a3-side-note">要逐格、要判断距离与相邻关系：切到「透视 3D」'
    + '或打开 <a href="/app/wms-grid/">2D 库位网格</a>（正交俯视）。</p>';
}

/** 侧栏：结构与 2D 页 renderSide() 的 <dl> 一致（同一个信息，人在两页来回看） */
function renderSide() {
  /* 编辑态：右栏归参数表单所有（文件头"纪律二"）。这里 return 不是偷懒 ——
     少了这一句，用户改到一半点一下画布，表单就被格口详情顶掉。 */
  if (state.editing) return;
  /* 2.5D：选中的是层块，字段清单与格口完全不同（见 renderSideLayer）*/
  if (state.proj === 'iso') { renderSideLayer(); return; }
  /* 整片未建档：这库没有逐格数据，面板直接说清"为什么没有 + 去哪看" */
  if (scene && scene.probe && scene.probe.wholeUnreg) { renderSideUnregistered(); return; }
  const c = state.selIndex >= 0 ? state.cells[state.selIndex] : null;
  if (!c) {
    els.side.innerHTML = '<h2>格口详情</h2>'
      + '<p class="a3-side-hint">点任意货格查看（点空白处取消选中）</p>';
    return;
  }
  const lib = (state.data && state.data.library) || {};
  const qty = Number(c.qty || 0);
  els.side.innerHTML = '<h2>格口详情</h2><dl>'
    + `<dt>编号</dt><dd>${c.code ? escapeHtml(c.code) : '—'}</dd>`
    + `<dt>位置</dt><dd>第 ${c.row} 排 · 第 ${c.col} 列 · 第 ${c.layer} 层 · ${c.depth} 深</dd>`
    + `<dt>状态</dt><dd><span class="tag ${escapeHtml(c.state)}">`
    + `${STATE_LABEL[c.state] || escapeHtml(c.state)}</span></dd>`
    + (c.damage_reason ? `<dt>损坏原因</dt><dd>${escapeHtml(c.damage_reason)}</dd>` : '')
    + `<dt>库存</dt><dd>${qty > 0 ? escapeHtml(c.qty) : '—'}</dd>`
    + stockRowsHtml(c)
    + `<dt>所属库</dt><dd>${escapeHtml(lib.name || lib.code || state.lib)}</dd>`
    + '</dl>';
}

/**
 * 物料 / 批次 / 数量 / 来源单据 四行（+ "该位批次"）。
 *
 * ## 与 2D 页的关系：**逐条一致，包括空格时只有一行**
 * 字段、顺序、以及"没有数据时显示什么"，都与 `static/js/wms_grid.js::renderSide()`
 * 对齐，位置都在「库存」与「所属库」之间。同一份数据的两个视图，字段清单不一样
 * 会让人以为看到的是两套数据 —— 这比"少一个字段"更容易误导。
 *
 * 空格时**只输出一行「物料 —」**，不是四行占位。两个具体理由：
 *   · 现场点空格是高频动作（"这格还能不能放货"是找货位时最常问的一句），
 *     四行「—」是噪声；有货时四行都是真数据，才值得占位；
 *   · "面板会不会跳"这条不成立：2D 页的 renderSide() 也是整块 innerHTML 重绘，
 *     同样会跳。两页既然都不避免跳，就不该拿它当字段清单不一致的理由。
 *
 * ## 三个坑，都踩过/看接口验证过
 * 1. `stock` **只在有货的格子上存在**（518/520 个格口没有这个键）——
 *    所以一律走 `c.stock || null`，不写 `c.stock.xxx`。
 * 2. `quantity` 是**已格式化的小数字符串**（"50.00"）。这里 `Number()` 再拼，
 *    得到 "50 kg"；直接用字符串会显示成 "50.00 kg"，与 2D 页不一致。
 * 3. `quantity` 是"该位**数量最大的一批**"，不是合计 —— 合计是格口的 `qty`
 *    （上面「库存」那行）。`rows > 1` 时必须补一行说明，否则
 *    「库存 100 / 数量 50」会被读成数据自相矛盾。
 *
 * ## 为什么要转义
 * 物料名/单据名来自数据库，真实数据里出现过「<临时>」这类字符；直接拼进
 * innerHTML 会把布局打乱（浏览器会把 <临时> 当标签吃掉）。所以每个从接口来的
 * 字符串都过 escapeHtml()。
 */
function stockRowsHtml(c) {
  const st = c.stock || null;
  const DASH = '—';
  if (!st) {
    /* 空格/未建档：只一行「物料 —」，与 2D 页一致（理由见函数头注释） */
    return `<dt>物料</dt><dd>${DASH}</dd>`;
  }
  /* 物料 = 编码 · 名称；名称为空（历史数据）就只显示编码；两者都没有显示 — */
  let matTxt = st.material_code ? escapeHtml(st.material_code) : '';
  if (st.material_name) matTxt += ` · ${escapeHtml(st.material_name)}`;
  if (!matTxt) matTxt = DASH;
  const qtyTxt = (st.quantity === undefined || st.quantity === null || st.quantity === '')
    ? DASH
    : `${escapeHtml(Number(st.quantity))} ${escapeHtml(st.unit || '')}`.trim();
  const refTxt = st.ref_no
    ? escapeHtml(st.ref_no) + (st.ref_name ? ` · ${escapeHtml(st.ref_name)}` : '')
    : DASH;
  const rows = Number(st.rows || 0);
  return `<dt>物料</dt><dd>${matTxt}</dd>`
    + `<dt>批次</dt><dd>${st.batch_no ? escapeHtml(st.batch_no) : DASH}</dd>`
    + `<dt>数量</dt><dd>${qtyTxt}</dd>`
    + `<dt>来源单据</dt><dd>${refTxt}</dd>`
    + (rows > 1
      ? `<dt>该位批次</dt><dd class="a3-sub">${rows} 批（此处显示数量最大的一批）</dd>`
      : '');
}

/**
 * 提示条文案：**按投影分支**，不能写死"本页是透视"。
 *
 * 上一轮加 2.5D 时模板被冻结，这里留了一句写死的"本页是透视"，于是
 * `?proj=iso` 下提示条在骗人：那模式画的是每层一块板，既不能转、也点不到格口。
 * 提示条是用户唯一的"操作说明书"，说错等于把人往错的动作上引 ——
 * 所以它必须与 state.proj 同源。
 *
 * 同时**去掉原来的 `**` 星号**：这条提示走 textContent（不是 innerHTML），
 * 星号会原样显示成"该库**未落库位主数据**"，读起来像排版坏了。
 */
function setHintFor(lib) {
  const n = state.cells.length;
  const geoText = `${lib.cols} 列 × ${lib.rows} 排 × ${lib.depths} 深 × ${lib.levels} 层`;

  /* ---- 2.5D：粒度是"层"，不是格口 ---- */
  if (state.proj === 'iso') {
    const unreg = !!(scene && scene.probe && scene.probe.wholeUnreg);
    setHint(`${geoText}，共 ${n} 个格口。2.5D 是按层看的视图：每层一块板，`
      + '板面色 = 该层占用率（空层 / 半层 / 满层），点板看层号与占用率。'
      + (unreg ? '该库未落库位主数据，所以每层占用恒为 0（不是没货，是没建档）。' : '')
      + '要看单个格口、要判断距离与相邻关系：切到「透视 3D」或打开 2D 库位网格（正交俯视）。');
    return;
  }

  /* ---- 透视：整片未建档的库（四向库 6528 格）---- */
  if (lib.code === 'multishuttle') {
    setHint(`${lib.name || '四向车库'}：${geoText}，共 ${n} 个格口。该库未落库位主数据，`
      + '格子按规格生成、状态显示为「未建档」。左键拖拽旋转、滚轮缩放；点格口看详情。');
    return;
  }

  setHint(`${geoText}，共 ${n} 个格口。编号 ${lib.zone || ''}-排-列-层-深。`
    + '左键拖拽旋转 / 滚轮缩放 / 右键平移；点格口看详情，点空白取消。'
    + '要判断距离与是否相邻请看 2D 库位网格（正交俯视），本页是透视。');
}


/* ---------------- 悬停提示（只在鼠标设备上出现）---------------- */

function showTip(clientX, clientY, text) {
  if (!els.tip) return;
  if (!text) { els.tip.hidden = true; return; }
  const rect = els.stage.getBoundingClientRect();
  els.tip.hidden = false;
  els.tip.textContent = text;
  els.tip.style.left = Math.max(0, Math.min(rect.width - 150, clientX - rect.left)) + 'px';
  els.tip.style.top = Math.max(0, clientY - rect.top) + 'px';
}

/* 悬停：拾取与高亮在内核（scene.cellAt 会顺手刷实例色），
   本文件只负责把 tooltip 摆到鼠标旁边。 */
function hoverAt(clientX, clientY) {
  if (!scene) return;
  const c = scene.cellAt(clientX, clientY);
  if (c) {
    showTip(clientX, clientY,
      `${c.code || '（无编号）'} · ${STATE_LABEL[c.state] || c.state}`
      + (c.stock && c.stock.material_code ? ` · ${c.stock.material_code}` : ''));
    els.canvas.style.cursor = 'pointer';
  } else {
    showTip(0, 0, null);
    els.canvas.style.cursor = 'grab';
  }
}

/* ==========================================================================
   八、初始化
   ========================================================================== */

/* WebGL 可用性：老工控机的显卡驱动经常没有 WebGL。
   必须在**建 renderer 之前**判断 —— 失败的 renderer 会往控制台抛异常，
   而用户看到的只是一片白，白屏是这类系统最坏的失败方式。 */
function webglAvailable() {
  try {
    const cv = document.createElement('canvas');
    return !!(window.WebGLRenderingContext
      && (cv.getContext('webgl2') || cv.getContext('webgl')
          || cv.getContext('experimental-webgl')));
  } catch (e) { return false; }
}

function fallbackTo2D(reason) {
  showState('<b>本机浏览器不能画 3D（WebGL 不可用）</b>'
    + `<span>${escapeHtml(reason)}</span>`
    + '<span>立库的格口状态在 2D 库位网格里一样能看，那里是正交俯视、位置更精确。</span>'
    + '<a href="/app/wms-grid/">打开 2D 库位网格 →</a>');
  setHint('WebGL 不可用：已给出降级入口。3D 需要显卡驱动支持 WebGL（厂区老机器常见）。');
  setStat('');
}

/* ---------------- 画布事件的**唯一**绑定处 ----------------
   为什么要单独拎出来：切视图会换一块新 canvas（见文件头"纪律一"），
   绑在旧元素上的监听随之消失。写成内联函数就只能绑一次，
   切到 2.5D 再切回来，悬停提示就永远不动了 —— 而且不报错。 */
function onCanvasMove(e) {
  /* 编辑态不出 tooltip：画的是占位格（无编号、无状态），弹一行
     "（无编号）· 空闲" 只会让人更糊涂。 */
  if (e.pointerType !== 'mouse' || !state.ready || state.editing) return;
  hoverAt(e.clientX, e.clientY);
}

function onCanvasLeave() {
  if (scene) scene.setHover(-1);
  showTip(0, 0, null);
}

/**
 * 内核的点击回调。三种"点到了什么"必须分开处理，不能靠猜：
 *   meta.reason === 'layer-block' → iso 的层块（第一参数是层块对象，index 恒 -1）
 *   meta.reason === 'unregistered' → 整片未建档的库（点了也没格口可看）
 *   其它                          → 透视的格口（index 是 instanceId，-1 = 点空白）
 */
function onPickFromScene(obj, index, meta) {
  /* 编辑态：右栏归表单（文件头"纪律二"）。画布上的点选仍会高亮（内核做），
     但**不改右栏** —— 否则用户改到一半点一下画布，表单就没了。 */
  if (state.editing) return;
  if (meta && meta.reason === 'layer-block') {
    state.selLayer = obj;
    state.selIndex = -1;
    renderSide();
    return;
  }
  if (meta && meta.reason === 'unregistered') {
    state.selIndex = -1;
    state.selLayer = null;
    renderSideUnregistered();
    return;
  }
  state.selIndex = index;
  state.selLayer = null;
  renderSide();
}

/**
 * 建/重建渲染内核。
 *
 * 换视图时**必须换一块新的 canvas 元素**：同一块 canvas 上再 new 一个
 * WebGLRenderer，`getContext` 返回的是**已经存在的那个** WebGL 上下文，
 * 两个渲染器抢同一份 GL 状态 —— 不抛异常、控制台可能只有一句 warning，
 * 表现是"画面空的"，最难查。cloneNode(false) 保住 id / class / data-testid /
 * tabindex / aria-label（验收脚本与读屏都靠这些属性）。
 */
function mountScene(proj) {
  if (scene) {
    try { scene.dispose(); } catch (e) { /* 释放失败不该挡住换视图 */ }
    scene = null;
  }
  if (!els.canvas) return false;
  const fresh = els.canvas.cloneNode(false);
  els.canvas.replaceWith(fresh);
  els.canvas = fresh;

  try {
    scene = createAsrsScene({
      canvas: els.canvas,
      interactive: true,
      projection: proj,
      /* 读主题色是**页面**的事：内核不碰 DOM，只收"名字 → CSS 颜色字符串"。
         换主题时内核会重新调这个函数取一遍（见 scene.applyTheme）。 */
      readToken: (name) => (window.getComputedStyle(document.documentElement)
        .getPropertyValue(name) || '').trim(),
      onPick: onPickFromScene,
    });
  } catch (e) {
    /* 极端情况：能建上下文但 renderer 初始化失败（驱动黑名单）。
       这里也要降级，不能让异常冒到用户面前变成白屏。 */
    fallbackTo2D('WebGL 上下文建立失败：' + (e && e.message ? e.message : e));
    return false;
  }
  /* 验收探针出口：内核不碰 window，由壳来挂（约定见 asrs_scene.js 文件头）。
     换视图后要**重新挂**：新实例是新探针对象。 */
  window.__asrs3d = scene.probe;
  els.canvas.addEventListener('pointermove', onCanvasMove);
  els.canvas.addEventListener('pointerleave', onCanvasLeave);
  return true;
}

/**
 * 把"当前该显示什么"喂回内核。换视图 / 重读参数之后都走它。
 * 为什么要有这个函数：预览态与真实态是两套数据（占位 vs 真格口）。
 * 如果在换视图的地方各写一遍 if，迟早有一处忘掉预览态 ——
 * 表现是"切一下视图，占位突然变成真数据了"，而提示条还写着"预览"。
 */
function refeed() {
  if (!scene) return;
  if (state.feed === 'preview' && state.pvCells.length) {
    scene.setData(state.pvCells, state.pvLib);
    scene.setLayer(state.layer);
    renderStatPreview(state.pvCells.length);
    setPreviewHint();
    markPreviewVisual(state.pvSaved
      ? '参数已保存 · 库位未重建（图上格口是占位）'
      : '预览 · 参数未保存，图上格口是占位');
    state.ready = true;
    return;
  }
  if (state.data && state.cells.length) {
    scene.setData(state.cells, state.data.library);
    scene.setLayer(state.layer);
    renderStat(state.data);
    setHintFor(state.data.library);
  }
}

/** 图例/提示随投影换一套：两套图例同时在 DOM 里，只切显隐（见模板注释） */
function applyProjChrome() {
  const iso = state.proj === 'iso';
  if (els.legendCell) els.legendCell.hidden = iso;
  if (els.legendLayer) els.legendLayer.hidden = !iso;
  if (els.canvas) {
    els.canvas.setAttribute('aria-label', iso
      ? '立库 2.5D 等轴测视图，点层块查看该层占用率'
      : '立库三维视图，可拖拽旋转、滚轮缩放，点选格口查看详情');
  }
}

/**
 * 切视图。URL 跟着改（replaceState 不产生历史记录）：
 * 这一页常被单独开窗贴在会议室屏上，链接里带 proj=iso 要能直接打开 2.5D。
 */
function switchProj(next) {
  const proj = (next === 'iso') ? 'iso' : 'persp';
  if (proj === state.proj) return;
  state.proj = proj;
  /* 两个模式的"选中"是不同东西（格口 / 层块），切过去必须清空 ——
     留着旧值会让侧栏显示一个已经不存在的选中对象。 */
  state.selIndex = -1;
  state.selLayer = null;
  state.hover = -1;

  const url = new URL(location.href);
  if (proj === 'iso') url.searchParams.set('proj', 'iso');
  else url.searchParams.delete('proj');
  history.replaceState(null, '', url.toString());

  applyProjChrome();
  if (!mountScene(proj)) return;
  refeed();
  renderSide();
  if (els.proj) els.proj.value = proj;
}

function locateSlot() {
  const input = document.getElementById('a3LocateCode');
  const result = document.getElementById('a3LocateResult');
  const code = input.value.trim();
  if (!code) { result.textContent = '请输入库位编码。'; return; }
  if (!state.ready || state.editing || state.feed === 'preview') {
    result.textContent = '请先退出参数编辑并等待库位数据加载完成。'; return;
  }
  const matches = state.cells.map((cell, index) => ({cell, index}))
    .filter(item => item.cell.location_id && String(item.cell.code).toLocaleLowerCase() === code.toLocaleLowerCase());
  if (matches.length !== 1) {
    result.textContent = matches.length ? '发现多个相同编码，请先核对库位档案。' : '当前库没有找到该已建库位，请核对编码。';
    return;
  }
  const {cell, index} = matches[0];
  if (state.proj !== 'persp') switchProj('persp');
  if (!scene) { result.textContent = '视图暂时不可用，请刷新后重试。'; return; }
  state.layer = String(cell.layer);
  els.layer.value = state.layer;
  syncLift();
  scene.setLayer(state.layer);
  if (!scene.focusCell(cell.code)) { result.textContent = '无法定位该库位，请刷新后重试。'; return; }
  state.selIndex = index;
  state.selLayer = null;
  scene.setSelected(index);
  renderStat(state.data);
  renderSide();
  result.textContent = '已定位 ' + cell.code + '（第 ' + cell.layer + ' 层）。';
}

function init() {
  els.lib = document.getElementById('a3Lib');
  els.layer = document.getElementById('a3Layer');
  els.page = document.getElementById('asrs3dPage');
  els.stat = document.getElementById('a3Stat');
  els.hint = document.getElementById('a3Hint');
  els.stage = document.getElementById('a3Stage');
  els.canvas = document.getElementById('a3Canvas');
  els.side = document.getElementById('a3Side');
  els.state = document.getElementById('a3State');
  els.lift = document.getElementById('a3Lift');
  els.tip = document.getElementById('a3Tip');
  els.proj = document.getElementById('a3Proj');
  els.edit = document.getElementById('a3Edit');
  bindRackActions();
  document.getElementById('a3LocateForm').addEventListener('submit', (event) => { event.preventDefault(); locateSlot(); });
  els.pvbadge = document.getElementById('a3PvBadge');
  els.legendCell = document.getElementById('a3LegendCell');
  els.legendLayer = document.getElementById('a3LegendLayer');
  if (!els.canvas) return;

  const initialLibrary = new URLSearchParams(location.search).get('library');
  if (LIBS.some(item => item.code === initialLibrary)) state.lib = initialLibrary;
  fillLibSelect();

  /* 投影初值：URL ?proj=iso 优先（分享链接要能直接打开 2.5D），否则透视。
     页头下拉只是**同一份状态的另一个入口**，值以 state.proj 为准。 */
  state.proj = (new URLSearchParams(location.search).get('proj') === 'iso') ? 'iso' : 'persp';
  if (els.proj) els.proj.value = state.proj;
  applyProjChrome();

  if (!webglAvailable()) {
    fallbackTo2D('检测不到 WebGL 上下文（webgl / webgl2 都建不起来）。');
    /* 没有画面就没有"所见即所得"，参数编辑在这一页没有意义 —— 关掉并说明，
       不要留一颗点了不知道会发生什么的按钮。 */
    if (els.edit) {
      els.edit.disabled = true;
      els.edit.title = '本机不能画 3D（WebGL 不可用），没有画面预览就不在这里改参数';
    }
    return;
  }

  /* 建渲染内核。相机 / 渲染器 / OrbitCam 都在内核里；换库只喂新数据，
     换**视图**才重建（见 mountScene 的注释）。 */
  if (!mountScene(state.proj)) return;

  els.lib.addEventListener('change', () => {
    state.lib = els.lib.value;
    document.getElementById('a3LocateResult').textContent = '';
    state.layer = 'all';        /* 换库后层数不同，先回「全部层」 */
    state.selLayer = null;
    /* 换库时正在编辑：必须显式退出并把原因说出来。
       悄悄把草稿套到另一座库上，是这类表单最危险的一种"顺手"。
       （library 差异在后端会 400，但用户不该靠一次往返才知道。） */
    if (state.editing) exitEdit('已退出编辑：换库会丢弃未保存的改动（草稿属于上一座库）。');
    syncRack();
    syncEditBtn();
    loadRacks();                /* 新库的参数行（revision / can_edit / 已建库位数） */
    load();
  });

  els.layer.addEventListener('change', () => {
    state.layer = els.layer.value;
    /* 高亮先同步：ready 之前（数据还没到）也要让下拉/电梯看起来一致 */
    syncLift();
    if (!state.ready) return;
    /* 层隔离只改矩阵与颜色，**不重新取数**（接口是 520 格的全量，取一次够用） */
    scene.setLayer(state.layer);
    /* 统计条要与视图同一套数：预览态走预览，别把真实占用数盖到占位图上 */
    if (state.feed === 'preview' && state.pvCells.length) {
      renderStatPreview(state.pvCells.length);
    } else if (state.data) {
      renderStat(state.data);
    }
  });

  if (els.proj) {
    els.proj.addEventListener('change', () => switchProj(els.proj.value));
  }

  document.getElementById('a3Reset').addEventListener('click', () => {
    scene.frameAll(true);
  });

  document.getElementById('a3Reload').addEventListener('click', () => {
    /* 刷新等于"重新读一遍真实数据"：编辑态下草稿会失去对照基准（revision 可能已变），
       所以显式退出编辑并说明。 */
    if (state.editing) exitEdit('已退出编辑：刷新会重新读取参数与格口状态，未保存的改动已丢弃。');
    loadRacks();
    load();
  });

  if (els.edit) {
    els.edit.addEventListener('click', () => {
      if (state.editing) {
        exitEdit('已退出编辑：未保存的改动丢弃，画面回到真实格口状态。');
        return;
      }
      /* 参数还没读到（上一枪失败）就先补一次：直接进编辑态会没有 revision 可带 */
      if (!state.rack) {
        loadRacks().then(() => { if (state.rack) enterEdit(); });
        return;
      }
      enterEdit();
    });
  }

  /* 尺寸变化 */
  if (window.ResizeObserver) {
    ro = new ResizeObserver(() => { if (scene) scene.resize(); });
    ro.observe(els.stage);
  } else {
    window.addEventListener('resize', () => { if (scene) scene.resize(); });
  }

  /* 主题切换：<html class="dark"> 变了就重读 token、重刷颜色（见 applyTheme） */
  if (window.MutationObserver) {
    let last = document.documentElement.classList.contains('dark');
    new MutationObserver(() => {
      const now = document.documentElement.classList.contains('dark');
      if (now === last) return;
      last = now;
      if (scene) scene.applyTheme();
    }).observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
  }

  /* 参数与格口**并行**读：参数只决定"编辑按钮能不能点"，读失败不影响看图
     （所以 loadRacks 内部不上遮罩）。 */
  loadRacks().then(() => load());
  setInterval(refreshCanvasStyle, 10000);
  setInterval(refreshSlotStates, 10000);
  window.addEventListener('focus', refreshCanvasStyle);
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
