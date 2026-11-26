/* 仓库大屏 · 立库 3D 适配层（ES module）
   ============================================================================
   ## 它是什么

   把 `static/js/asrs_scene.js`（渲染内核，与页面无关）接到仓库大屏
   `/app/wms-screen/` 的 `#wsTwin3dCanvas` 上。**这里只做"接线"，不画一个像素**：
   几何/配色/光照/取景/拾取/层隔离全在内核里，两块屏共用 ——
   所以立库 3D 视图和大屏中间那块长出来的是同一个东西。

   ## 为什么是独立一层，而不是塞进 wms_screen.js

   `wms_screen.js` 是 1550 行的经典脚本（无 import，靠全局 + defer 顺序）。
   它不该知道"格口怎么摆、怎么上色"，那已经是内核的事；
   它只需要知道"三件事"：**建/换主题/改尺寸/拆**。
   所以这一层只暴露 5 个函数 + 1 个诊断变量，形状照 `WsTwin3D` 的既有约定，
   调用方（wms_screen.js）改动最小。

   ## 用户定的两条口径（2026-10-31）

   1. **轮播三座库**：每 15 秒切一座（A → B → 四向 → 循环）。切换频率是产品口径，
      不是我拍的数；改就改 `SWITCH_SEC`。
   2. **允许鼠标拖动旋转**：`interactive: true`。大屏平时没人动，但用户要能拖。
      （内核里 OrbitCam 只在 interactive 时才建，事件也只在那时挂。）

   ## 诊断：`window.__wsAsrsWhy`

   挂墙机没人开控制台，出问题只能靠一行可读的原因。取值：
     `loading`     首次取数中
     `ok`          正常渲染中
     `http:<code>` 接口返回非 2xx（例如 http:500 / http:403）
     `nowebgl`     WebGL 建不起来（老工控机常见）→ 调用方回退 2D
     `nobuf`       画布不存在/尺寸为 0
     `loadfail`    本模块自身加载失败（由 wms_screen.js 写）
   ========================================================================= */

import { createAsrsScene } from './asrs_scene.js';

const API = '/api/v1/wms/asrs/grid/';

/* 轮播顺序 = 用户口径：A 堆垛机库 → B 堆垛机库 → 四向车库 → 循环。
   `short` 是顶部指示器上的字（A / B / 四向）。 */
const LIBS = [
  { code: 'stacker_a', short: 'A', name: '堆垛机库 · 货架A' },
  { code: 'stacker_b', short: 'B', name: '堆垛机库 · 货架B' },
  { code: 'multishuttle', short: '四向', name: '四向车库' },
];

const SWITCH_SEC = 15;

const state = {
  scene: null,
  canvas: null,
  idx: 0,
  left: SWITCH_SEC,
  cells: 0,
  timer: null,
  busy: false,
  dead: false,        /* 取数失败过一次就不再轮播重试，避免刷屏 */
  onPick: null,
  onFail: null,
};

/** 写诊断原因（只有一行，覆盖式；历史想看就自己记日志 —— 墙屏要的是"现在为什么"） */
function why(v) { window.__wsAsrsWhy = v; }

/* ---------------- 数据整形（与 asrs_3d.js::flatten 同一份口径） ----------------
   为什么照抄而不是 import 页面脚本：
     `asrs_3d.js` 是**页面入口**（module，顶层就 createAsrsScene + 绑 DOM），
     大屏 import 它会连带把那个页面的初始化跑一遍。
     这 60 行是"接口形状 → 一维格口数组"的转换，属于**数据契约**的一部分，
     两个消费方各写一遍的风险确实存在 —— 所以规则写死在这里：
     顺序 layer → row → col → depth 升序，下标 = instanceId（内核按它拾取/上色）。
   若哪天后端改了返回形状，这两个文件的 flatten 必须一起改。 */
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
            code: c ? c.code : '',
            row, col, depth, layer,
            state: c ? c.state : 'unregistered',
            qty: c ? c.qty : '0',
            location_id: c ? c.location_id : null,
            /* 只有有货的格子才有 stock（空格/未建档没有这个键） */
            stock: (c && c.stock) ? c.stock : null,
          });
        }
      }
    }
  }
  return out;
}

/* ---------------- 主题色：从**大屏容器**读，不是 documentElement ----------------
   大屏用它自己的皮肤（`#wmsScreen.is-dark / .is-light` + `--w-*` 变量），
   与作业台的 `html.dark` 是两套。所以先问容器、拿不到再退回根元素
   （大屏模板也引了 mes_theme.css，`--text/--panel` 在根上有定义）——
   这样"大屏自己定义的变量优先"，而"内核缺的变量"仍有兜底。 */
/* 内核问的是通用 token 名（--panel/--text/--info/--warn/…），
   大屏皮肤的变量名是 --w-*，所以这里做一次**显式映射**。
   为什么要映射而不是让内核读 --w-*：内核同时服务 3D 视图（用 mes_theme 的 --panel/--info），
   把大屏的命名塞进内核 = 让内核认识页面 —— 那正是这轮抽取要消掉的东西。
   映射表放在"页面这一侧"，改动只影响大屏。 */
const TOKEN_MAP = {
  '--panel': '--w-panel',
  '--panel-2': '--w-panel-2',
  '--text': '--w-text',
  '--text-2': '--w-text-2',
  '--line': '--w-line',
  '--accent': '--w-accent',
  '--info': '--w-slot-used',      /* 占用 = 蓝（与 3D 视图同色相） */
  '--warn': '--w-slot-locked',    /* 锁定 = 橙（本屏 --w-warn 是红，不能借用） */
};

function readToken(name) {
  const el = document.getElementById('wmsScreen');
  if (el) {
    const cs = window.getComputedStyle(el);
    const alt = TOKEN_MAP[name];
    if (alt) {
      const v = (cs.getPropertyValue(alt) || '').trim();
      if (v) return v;
    }
    const v0 = (cs.getPropertyValue(name) || '').trim();
    if (v0) return v0;
  }
  /* 兜底：根元素（大屏模板也引了 mes_theme.css）。走到这里说明大屏没定义该变量，
    属于"皮肤缺项"，不是正常路径。 */
  return (window.getComputedStyle(document.documentElement)
    .getPropertyValue(name) || '').trim();
}

/* ---------------- 取景内缩：按两侧浮层面板的**实际宽度**算 ----------------
   为什么要有：模型是按整块舞台取景的，而舞台左右各压着一列浮层面板
   （「仓库占用/库区热力图」与「最近出入库/近7天」）—— 被盖住的部分等于没画。
   取的是**比例**而不是像素：实测三档分辨率下左右都是 0.194（面板按 fr 分栏，
   与视口成比例），所以比例是稳定量、像素不是。
   留 0.006 余量，避免模型边缘正好压在面板的 1px 边框上。 */
function measureInsets() {
  const stage = document.querySelector('#wmsScreen .ws-stage');
  const left = document.querySelector('#wmsScreen .ws-cell-1');
  const right = document.querySelector('#wmsScreen .ws-cell-3');
  const bar = document.querySelector('#wmsScreen .ws-scene-controls');
  if (!stage) return null;
  const s = stage.getBoundingClientRect();
  if (!s.width || !s.height) return null;
  const clamp = (v) => Math.min(0.45, Math.max(0, v));
  let l = 0;
  let r = 0;
  if (left) l = clamp((left.getBoundingClientRect().right - s.left) / s.width + 0.006);
  if (right) r = clamp((s.right - right.getBoundingClientRect().left) / s.width + 0.006);
  /* 底部中间那条控制条（"整场景演示 · 三层仓库"）也会压住模型下沿：
     按它的高度比例让出一点，别把货架底部切掉。 */
  const b = bar ? clamp((s.bottom - bar.getBoundingClientRect().top) / s.height) : 0;
  /* 顶部让出标签那一行（约 0.03），免得模型顶格贴着"当前是哪座库" */
  return { l, r, b, t: 0.03 };
}

function webglOk() {
  try {
    const c = document.createElement('canvas');
    return !!(window.WebGLRenderingContext
      && (c.getContext('webgl2') || c.getContext('webgl')));
  } catch (e) { return false; }
}

/* ---------------- 顶部指示器与文案 ---------------- */

function libOf(i) { return LIBS[i % LIBS.length]; }

function nextLibName() {
  const n = libOf(state.idx + 1);
  return n.short === '四向' ? '四向车库' : `${n.short} 库`;
}

function paintChrome(libCode, stats) {
  /* 三个小圆点：让人一眼知道"还有两座库会轮过来"，也标出当前是哪座。
     只用文字（A/B/四向）而不是纯色点 —— 色觉障碍用户读不出颜色含义。 */
  const box = document.getElementById('wsAsrsChips');
  if (box) {
    Array.prototype.forEach.call(box.children, (el) => {
      el.classList.toggle('is-on', el.getAttribute('data-lib') === libCode);
    });
  }
  const txt = document.getElementById('wsAsrsLabelText');
  if (!txt) return;
  const s = stats || {};
  const cur = LIBS.filter((x) => x.code === libCode)[0] || LIBS[0];
  txt.textContent = `${cur.name} · ${state.cells} 格（占用 ${s.used || 0} · 锁定 `
    + `${s.locked || 0} · 未建档 ${s.unregistered || 0}）`
    + ` · ${state.left}s 后切到 ${nextLibName()}`;
}

/* ---------------- 取数与换库 ---------------- */

function load(i) {
  if (state.dead || !state.scene) return;
  const lib = libOf(i);
  state.busy = true;
  const url = `${API}?library=${encodeURIComponent(lib.code)}&all=1`;
  fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    .then((r) => {
      if (!r.ok) { why('http:' + r.status); throw new Error('http ' + r.status); }
      return r.json();
    })
    .then((data) => {
      const cells = flatten(data);
      state.cells = cells.length;
      state.idx = i % LIBS.length;
      state.scene.setData(cells, data.library || {});
      state.busy = false;
      why('ok');
      paintChrome(lib.code, (data.stats) || {});
    })
    .catch((e) => {
      state.busy = false;
      if (!window.__wsAsrsWhy || window.__wsAsrsWhy === 'ok') why('http:0');
      /* 首次就失败 → 告诉调用方回退 2D：一块永远空的舞台比 2.5D 更糟。
         已经渲染过（轮播中途失败）则保留上一座库的画面，只是不再自动切 —— 
         屏幕上还留着可用的图，比切成空白强。 */
      if (!state.cells) {
        state.dead = true;
        if (typeof state.onFail === 'function') state.onFail(e);
      }
    });
}

function tick() {
  if (!state.scene || state.dead) return;
  state.left -= 1;
  if (state.left <= 0) {
    state.left = SWITCH_SEC;
    if (!state.busy) load(state.idx + 1);
  }
  const txt = document.getElementById('wsAsrsLabelText');
  if (txt && state.cells) {
    /* 只改倒计时那一截：整行重写会让人以为内容在闪 */
    const s = txt.textContent;
    const i = s.indexOf('· ');
    const tail = `${state.left}s 后切到 ${nextLibName()}`;
    if (i >= 0) {
      const head = s.slice(0, s.lastIndexOf('· ', s.length - 2) + 2);
      txt.textContent = head + tail;
    }
  }
}

/* ---------------- 对外（形状照 WsTwin3D 的既有约定） ---------------- */

export const WsAsrsScene = {
  /**
   * 建场景。同步返回 bool（调用方靠它决定 .use3d 要不要开）；
   * 首次取数是异步的，成功后才有画面。失败原因看 window.__wsAsrsWhy。
   * @param {HTMLCanvasElement} cv
   * @param {{onPick?: function, onFail?: function}} [opts]
   */
  create(cv, opts) {
    const o = opts || {};
    state.onPick = typeof o.onPick === 'function' ? o.onPick : null;
    state.onFail = typeof o.onFail === 'function' ? o.onFail : null;
    if (state.scene) { this.resize(); return true; }
    if (!cv || !cv.isConnected) { why('nobuf'); return false; }
    if (!webglOk()) { why('nowebgl'); return false; }
    try {
      state.scene = createAsrsScene({
        canvas: cv,
        interactive: true,          /* 用户口径：允许拖动旋转 */
        readToken,
        insets: measureInsets() || undefined,
        onPick: (cell, index, xy) => {
          if (state.onPick) state.onPick(cell, index, xy);
        },
      });
    } catch (e) {
      why('nowebgl');
      state.scene = null;
      return false;
    }
    state.canvas = cv;
    state.dead = false;
    state.cells = 0;
    state.idx = 0;
    state.left = SWITCH_SEC;
    why('loading');
    this.resize();
    load(0);
    if (!state.timer) state.timer = setInterval(tick, 1000);
    return true;
  },

  /**
   * 主题切换。入参 `dark` 故意**不用**：颜色一律走 token（readToken 从大屏容器取），
   * 由内核按当前 CSS 变量重算 —— 传布尔会让"主题"有两个真相。
   */
  setTheme() {
    if (!state.scene) return;
    state.scene.applyTheme();
  },

  resize() {
    if (!state.scene) return;
    /* 先把新的内缩比例记进去（不重取景），再改画布尺寸 ——
       这样换库/复位时用的是当前容器算出来的值，而用户此刻的视角不动。 */
    const ins = measureInsets();
    if (ins && state.scene.setInsets) state.scene.setInsets(ins);
    state.scene.resize();
  },

  /** 手动切下一座（诊断/演示按钮用；轮播也是调它） */
  next() {
    if (!state.scene || state.dead) return;
    state.left = SWITCH_SEC;
    load(state.idx + 1);
  },

  /**
   * 诊断快照：当前库 + 相机姿态（方位/仰角/距离）+ 帧统计。
   * 为什么要有相机：验收要证明"拖动真的改了视角"，而视角是内核里的私有状态，
   * 只能由这一层代问（内核 probe 已提供 cameraInfo，见 asrs_scene.js）。
   */
  debug() {
    const pr = state.scene ? state.scene.probe : null;
    const cam = (pr && pr.cameraInfo) ? pr.cameraInfo() : null;
    const box = (pr && pr.modelBox) ? pr.modelBox() : null;
    return Object.assign({}, this.current(), {
      camera: cam,
      modelBox: box,
      wholeUnreg: pr ? !!pr.wholeUnreg : null,
      tokens: pr ? pr.tokens : null,
      instances: pr ? pr.instances : null,
      insets: measureInsets(),
    });
  },

  /** 当前状态（诊断用：哪座库、多少格、draw call） */
  current() {
    const lib = libOf(state.idx);
    return {
      lib: lib.code, name: lib.name, cells: state.cells,
      left: state.left, why: window.__wsAsrsWhy || null,
      drawCalls: state.scene ? state.scene.getDrawCalls() : null,
    };
  },

  dispose() {
    if (state.timer) { clearInterval(state.timer); state.timer = null; }
    if (state.scene) { state.scene.dispose(); state.scene = null; }
    state.canvas = null;
    state.cells = 0;
    state.busy = false;
  },
};

export default WsAsrsScene;
