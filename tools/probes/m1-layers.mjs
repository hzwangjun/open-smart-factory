/* =====================================================================
   组态图 M1 图层契约 —— 三开关 / 事件级锁定 / 删层迁移 / 重排 / 性能
   真浏览器实测探针（迁自 tmp/m1-layer-probe.js，逻辑未改，补了 PASS/FAIL）
   ---------------------------------------------------------------------
   为什么必须起浏览器：本轮要验的几件事里有一半**只有真 DOM 才能判**：
     · 锁定到底拦住了什么 —— 唯一可信的证据是**用真鼠标拖一次**，
       看那条 `node:moved` 到底有没有发生（读 nodeMovable 的返回值只是间接证据）；
     · 隐藏图层到底有没有真的把那批 cell 藏掉；
     · 删图层之后元素还在不在、有没有留下悬空的 layer_id。

   它守的不变量（一条一个 PASS 行）：
     L1  未锁层拖得动；锁定层**同样的拖法**拖不动（事件级拦截）
     L2  隐藏图层后工序/泳道/边三类计数同时归零，再显示能回到原值
     L3  audience 不改编辑态可见性，只进序列化（大屏判据与编辑判据分开）
     L4  serialize 的图层字段顺序 / 节点带 layer_id / x 是数字
     L5  删层把元素迁到相邻未锁层，**不留悬空 layer_id**
     L6  最后一层不许删、不许锁（给中文原因，不是只禁用按钮）
     L7  图层上限 32，到顶后按钮禁用 + 说明
     L8  重新布局把手工位置清回契约坐标
     L9  整层显隐与序列化的单次耗时不许数量级退化

   跑法：node tools/probes/m1-layers.mjs [--out <目录>]
        （离线跑：所有请求由 page.route 就地兜掉，含 X6 与两个接口）
   ===================================================================== */
import fs from "node:fs";
import path from "node:path";
import {
  parseArgs, loadPlaywright, makeChecker, finish, ensureDir,
  readLayoutConstants, readText, ROOT, DEFAULT_OUT,
} from "./lib.mjs";

const args = parseArgs();
const outDir = ensureDir(args.out || DEFAULT_OUT);
const check = makeChecker();
const {W, GAP, LANE_H, POOL_DY, POOL_H, source} = readLayoutConstants(args.laneH);

/* ---------------- 假契约：12 条泳道 × 每道 8 工序 ----------------
   规模取 96 工序 + 12 池 = 108 个元素：接近后端上限（200 节点）的量级，
   这样"隐藏一层要多久""序列化要多久"才是真实数字，而不是 5 个节点空跑。
   x 按 M1 的 rank 布局算：x = rank × 列宽，**这是后端该做的事**。
   探针代它算，是为了让前端拿到"后端会给的形状"；前端自己一个字都不算 x ——
   那正是这里要验的东西。 */
const PER_LANE = 8;
const SHOPS = [
  ["fabric", "制布车间"], ["print", "凹印车间"], ["coating", "淋膜车间"],
  ["bag", "制袋车间"], ["", "未分车间"], ["weave", "织带车间"],
  ["cut", "裁切车间"], ["pack", "包装车间"], ["print2", "凹印二车间"],
  ["coat2", "淋膜二车间"], ["bag2", "制袋二车间"], ["qc", "质检车间"],
];
const nodes = [], lanes = [], edges = [];
let rank = 0;
SHOPS.forEach(([code, label], laneIndex) => {
  const lane = {workshop: code, label, step_ids: [], machine_count: PER_LANE};
  for (let i = 0; i < PER_LANE; i++) {
    const id = "s" + (laneIndex * 10 + i);
    lane.step_ids.push(id);
    nodes.push({
      id, type: "step", label: label + " 工序" + (i + 1),
      x: rank * (W + GAP), y: laneIndex * LANE_H, w: W, h: 64,
      src: "from_route", diagram_id: "RT-TEST", workshop: code,
      seq: rank + 1, qc_required: i === 0, incomplete: false, rank,
      binding: {kind: "step", id: 1000 + rank},
    });
    rank++;
  }
  nodes.push({
    id: "pool:" + code, type: "machine_pool", label: label + " 8 台可用",
    x: 0, y: laneIndex * LANE_H + POOL_DY, w: W, h: POOL_H,
    src: "derived", diagram_id: "RT-TEST", machine_count: PER_LANE,
    workshop: code, machines: ["M1", "M2", "M3"],
  });
  lanes.push(lane);
});
for (let i = 0; i < nodes.length - 1; i++) {
  const a = nodes[i], b = nodes[i + 1];
  if (a.type === "step" && b.type === "step") {
    edges.push({id: "e-" + a.id + "-" + b.id, type: "material",
                source: a.id, target: b.id, src: "from_route", diagram_id: "RT-TEST"});
  }
}
const STEP_COUNT = nodes.filter((n) => n.type === "step").length;
const ELEMENT_COUNT = nodes.length;                       // 工序 + 池（不含泳道 cell）
const DIAGRAM = {
  diagram_id: "RT-TEST",
  route: {code: "RT-TEST", name: "探针路线", chain_ok: true},
  lanes, nodes, edges,
  meta: {warnings: [], step_count: STEP_COUNT},
};

const PAGE = `<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="csrf-token" content="probe"><title>proc layer probe</title>
<style>body{margin:0;font-family:system-ui;--panel:#fff;--panel-2:#f8fafc;--panel-hover:#f1f5f9;
--line:#e2e8f0;--line-strong:#cbd5e1;--text:#0f172a;--text-2:#475569;--text-3:#64748b;
--accent:#7c3aed;--warn:#d97706;--danger:#dc2626;--bg:#f8fafc;
--ui-dur-fast:100ms;--ui-ease-out:ease-out}
#host{width:460px}</style></head>
<body><div id="host"></div>
<script type="module">
import {processCanvas} from '/static/js/scene_process.js';
window.__mount = (html, doc) => {
  document.getElementById('host').innerHTML = html;
  window.__saves = 0;
  window.__doc = doc;
  window.__api = processCanvas(document.getElementById('host'), {
    canWrite: true,
    getDocument: () => window.__doc,
    save: async () => { window.__saves++; },
    notice: () => {},
  });
};
window.__ready = true;
</script></body></html>`;

const {chromium} = await loadPlaywright();
const browser = await chromium.launch();
const page = await browser.newPage({viewport: {width: 1280, height: 900}});
const errors = [];
page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
page.on("console", (m) => { if (m.type() === "error") errors.push("console: " + m.text()); });

await page.route("**/*", async (route) => {
  const u = new URL(route.request().url());
  if (u.pathname === "/probe.html") {
    return route.fulfill({status: 200, contentType: "text/html; charset=utf-8", body: PAGE});
  }
  if (u.pathname === "/api/v1/mdm/routes/") {
    return route.fulfill({status: 200, contentType: "application/json",
      body: JSON.stringify({results: [{id: 9, code: "RT-TEST", name: "探针路线", chain_ok: true}], next: null})});
  }
  if (u.pathname === "/api/v1/mdm/routes/9/config-graph/") {
    return route.fulfill({status: 200, contentType: "application/json", body: JSON.stringify({data: DIAGRAM})});
  }
  if (u.pathname.startsWith("/static/")) {
    const file = path.join(ROOT, u.pathname.slice(1));
    if (!fs.existsSync(file)) return route.fulfill({status: 404, body: ""});
    const type = file.endsWith(".js") ? "text/javascript; charset=utf-8" : "application/octet-stream";
    return route.fulfill({status: 200, contentType: type, body: fs.readFileSync(file)});
  }
  return route.fulfill({status: 404, body: ""});
});

/* 竞速包装：page.evaluate 在页面主线程被占死时**不会超时**（它没有默认 timeout），
   所以每一步都套 Promise.race —— 卡在哪一步会直接报出来，而不是整个脚本吊死。
   另外每一步都容错：某一步挂了也要把**前面已经量到的**打出来。 */
const race = (promise, ms, tag) => Promise.race([
  promise,
  new Promise((_, rej) => setTimeout(() => rej(new Error("BLOCKED at " + tag + " >" + ms + "ms")), ms)),
]);
const ev = (tag, fn, arg) => race(page.evaluate(fn, arg), 20000, tag);
const step = async (tag, fn, arg) => {
  try { return await ev(tag, fn, arg); }
  catch (e) { return {__error: e.message}; }
};
const section = (name, obj) => check.ok(!obj.__error, name, obj.__error);

await page.goto("http://probe.local/probe.html", {waitUntil: "domcontentloaded"});
await page.waitForFunction(() => window.__ready === true);
const tpl = readText("templates/app/_scene_process.html");
await ev("mount", ([html]) => { window.__mount(html, {process: null, nodes: []}); }, [tpl]);
const t0 = Date.now();
await page.waitForFunction(() => {
  const api = window.__api;
  return !!(api && api.graph && api.graph.getNodes().length > 0);
}, null, {timeout: 40000});
/* cell 存在 ≠ DOM 已渲染。不等这一条，后面用真鼠标抓 s0 会抓到空气，
   报出来是"拖不动"——那是探针的错，不是功能的错。 */
await page.waitForFunction(() => {
  const api = window.__api;
  return document.querySelectorAll('.x6-node').length >= api.graph.getNodes().length;
}, null, {timeout: 30000});
const bootMs = Date.now() - t0;

/* ============ ① 挂载形态 ============ */
console.log("\n[1] 挂载 / 图层面板初态");
const mount = await step("mount-info", () => {
  const api = window.__api;
  const m = api.measure();
  const panel = document.getElementById('seProcLayersPanel').getBoundingClientRect();
  return {
    nodes: m.nodes, edges: m.edges, layers: m.layers, scale: Math.round(m.scale * 100) / 100,
    domRows: document.querySelectorAll('#seProcLayers .proc-layer').length,
    addDisabled: document.getElementById('seProcAddLayer').disabled,
    removeDisabled: document.getElementById('seProcRemoveLayer').disabled,
    relayoutDisabled: document.getElementById('seProcRelayout').disabled,
    detailsOpen: document.getElementById('seProcLayersPanel').open,
    note: document.getElementById('seProcLayerNote').textContent,
    checkboxes: document.querySelectorAll('#seProcLayers [data-layer-visible]').length,
    cbAutocomplete: [...document.querySelectorAll('#seProcLayers input[type="checkbox"]')]
      .map((i) => i.getAttribute('autocomplete')),
    panelSize: {w: Math.round(panel.width), h: Math.round(panel.height)},
  };
});
section("图层契约能挂上并渲染出图元", mount);
if (!mount.__error) {
  check.ok(mount.nodes === ELEMENT_COUNT + lanes.length,
    `图元数 = 元素 ${ELEMENT_COUNT} + 泳道 ${lanes.length}`, mount.nodes);
  check.ok(mount.edges === edges.length, `边数 = ${edges.length}`, mount.edges);
  check.ok(mount.layers === 1 && mount.domRows === 1, "初始只有 1 个默认图层，且列表渲染出 1 行",
    `${mount.layers}/${mount.domRows}`);
  check.ok(!mount.addDisabled && !mount.removeDisabled && !mount.relayoutDisabled,
    "新建/删除/重排三个按钮初始都可用", JSON.stringify([mount.addDisabled, mount.removeDisabled, mount.relayoutDisabled]));
  check.ok(new RegExp(`${ELEMENT_COUNT} 元素`).test(mount.note), `图层行写着元素数（${ELEMENT_COUNT} 元素）`, mount.note);
  /* 自动填充守卫：浏览器把保存的账号填进这些 checkbox 会造出"看不见的勾选状态"，
     用户以为是图层自己变了。全站约定见 AGENTS.md（任何非登录输入框都要声明 autocomplete）。 */
  check.ok(mount.cbAutocomplete.length > 0 && mount.cbAutocomplete.every((v) => v === "off"),
    "图层面板的复选框都声明 autocomplete=off（防密码管理器代填）", JSON.stringify(mount.cbAutocomplete));
  check.note(`boot ${bootMs}ms / fit 缩放 ${mount.scale} / 面板 ${mount.panelSize.w}×${mount.panelSize.h}`);
  check.ok(bootMs < 20000, "首屏挂载 < 20s（不是性能基准，是抓「卡死级」退化）", bootMs + "ms");
}

/* ---- 准备：把内容按确定的位置/倍率摆好，才能用真鼠标抓到卡片 ----
   为什么必须自己摆：fit 之后 24768px 宽的内容被缩到 0.017 倍，
   一张卡片只有 3px 宽，鼠标根本抓不住（那是"工具抓不住"，不是"功能坏了"）。 */
await step("place", () => {
  const api = window.__api;
  api.graph.zoom(0.5, {absolute: true});
  api.graph.positionPoint({x: 0, y: 0}, 60, 60);
});
const geo = await step("geo", () => {
  const canvas = document.getElementById('seProcessCanvas').getBoundingClientRect();
  const el = document.querySelector('.x6-node[data-cell-id="s0"]');
  if (!el) return {__error: "找不到 s0 的节点 DOM"};
  const r = el.getBoundingClientRect();
  return {x: canvas.x + 110, y: canvas.y + 76,
    rect: {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)},
    canvasTop: Math.round(canvas.y)};
});
section("能定位到 s0 卡片（真鼠标抓取的前提）", geo);
if (geo.__error) { await finish(browser, check); }

/* 真鼠标拖拽：从卡片中心往右拖 40px（0.5 倍下 = 图内 80px） */
const dragCard = async () => {
  await page.mouse.move(geo.x, geo.y);
  await page.mouse.down();
  for (let i = 1; i <= 10; i++) {
    await page.mouse.move(geo.x + i * 4, geo.y);
    await page.waitForTimeout(16);
  }
  await page.mouse.up();
  await page.waitForTimeout(150);
};

/* ============ ② 未锁层：真拖得动 ============ */
console.log("\n[2] 未锁层拖得动（后面锁定态的对照）");
const beforePos = await step("pos-before", () => window.__api.graph.getCellById('s0').getPosition());
await dragCard();
const afterPos = await step("pos-after", () => ({
  pos: window.__api.graph.getCellById('s0').getPosition(),
  serializedX: window.__api.serialize().elements.nodes.find((n) => n.id === 's0').x,
  notice: document.getElementById('seProcessNotice').textContent,
}));
section("拖拽后能读到位置", afterPos);
if (!beforePos.__error && !afterPos.__error) {
  check.ok(afterPos.pos.x !== beforePos.x, "真鼠标拖动 40px 后卡片 x 变了（未锁层拖得动）",
    JSON.stringify([beforePos, afterPos.pos]));
  check.ok(afterPos.serializedX === afterPos.pos.x,
    "序列化里的 x 与画布位置一致（拖动真的写进了文档，不是只动了视图）",
    JSON.stringify([afterPos.serializedX, afterPos.pos.x]));
  check.ok(/自动保存|已保存/.test(afterPos.notice), "拖动后给出保存反馈（不是静默丢位置）", afterPos.notice);
}

/* ============ ③ 锁定后：同样的拖动必须**拖不动** ============ */
console.log("\n[3] 锁定层：事件级拦截（同样的拖法，位置不变）");
const addLock = await step("add-lock", () => {
  const api = window.__api;
  document.getElementById('seProcAddLayer').click();
  const afterAdd = api.layers.length;
  document.querySelector('[data-layer-lock="default"]').click();
  const view = api.graph.findViewByCell(api.graph.getCellById('s0'));
  return {
    afterAdd, activeAfterAdd: api.activeLayer,
    layers: api.layers.map((l) => ({id: l.id, name: l.name, visible: l.visible,
      locked: l.locked, audience: l.audience})),
    nodeMovable: api.graph.options.interacting.nodeMovable(view),
    lockedCursorClass: view.container.classList.contains('is-layer-locked'),
    lockPressed: document.querySelector('[data-layer-lock="default"]').getAttribute('aria-pressed'),
    lockIcon: document.querySelector('[data-layer-lock="default"] .material-symbols-outlined').textContent,
    notice: document.getElementById('seProcessNotice').textContent,
    note: document.getElementById('seProcLayerNote').textContent,
  };
});
section("新建图层 + 锁定默认层", addLock);
await step("select-default", () => window.__api.selectLayer('default'));
const preLockedPos = await step("pos-pre-locked", () => window.__api.graph.getCellById('s0').getPosition());
await dragCard();
const lockedPos = await step("pos-locked", () => ({
  pos: window.__api.graph.getCellById('s0').getPosition(),
}));
if (!addLock.__error) {
  check.ok(addLock.afterAdd === 2, "新建图层后共 2 层", addLock.afterAdd);
  check.ok(addLock.layers.find((l) => l.id === "default").locked === true, "默认层 locked=true");
  check.ok(addLock.nodeMovable === false, "nodeMovable(view) 返回 false（间接证据）", addLock.nodeMovable);
  check.ok(addLock.lockedCursorClass === true, "卡片容器带 is-layer-locked（光标/样式能看出来）");
  check.ok(addLock.lockPressed === "true" && addLock.lockIcon === "lock",
    "锁定按钮 aria-pressed=true 且图标是 lock", `${addLock.lockPressed}/${addLock.lockIcon}`);
  check.ok(new RegExp(`${ELEMENT_COUNT} 个元素拖不动`).test(addLock.notice),
    "锁定时的提示说清「拖不动什么」", addLock.notice);
}
if (!preLockedPos.__error && !lockedPos.__error) {
  check.ok(lockedPos.pos.x === preLockedPos.x && lockedPos.pos.y === preLockedPos.y,
    "锁定层用同样的真鼠标拖拽，位置**一点没变**（唯一可信的直接证据）",
    JSON.stringify([preLockedPos, lockedPos.pos]));
}

/* ============ ④ 显隐：三类计数一起归零，再回来 ============ */
console.log("\n[4] 隐藏 / 显示图层");
const visibility = await step("visibility", () => {
  const api = window.__api;
  const graph = api.graph;
  const stepIds = api.diagram.nodes.filter((n) => n.type === 'step').map((n) => n.id);
  const count = () => stepIds.filter((id) => {
    const c = graph.getCellById(id); return c && c.isVisible();
  }).length;
  const laneCount = () => graph.getNodes().filter((n) => n.id.startsWith('lane:') && n.isVisible()).length;
  const edgeCount = () => graph.getEdges().filter((e) => e.isVisible()).length;
  const snap = () => ({steps: count(), lanes: laneCount(), edges: edgeCount()});
  const before = snap();
  const box = document.querySelector('[data-layer-visible="default"]');
  box.checked = false;
  box.dispatchEvent(new Event('change', {bubbles: true}));
  const hidden = snap();
  const box2 = document.querySelector('[data-layer-visible="default"]');
  box2.checked = true;
  box2.dispatchEvent(new Event('change', {bubbles: true}));
  return {before, hidden, shown: snap()};
});
section("切换图层可见性", visibility);
if (!visibility.__error) {
  const {before, hidden, shown} = visibility;
  check.ok(before.steps === STEP_COUNT && before.lanes === lanes.length && before.edges === edges.length,
    "显示态三类计数 = 契约（工序 / 泳道 / 边）", JSON.stringify(before));
  check.ok(hidden.steps === 0, "隐藏后工序一个都不剩（真的藏了 cell，不是只改了透明度）", hidden.steps);
  check.ok(hidden.lanes === 0, "隐藏后泳道带也跟着收起（不留空壳背景）", hidden.lanes);
  check.ok(hidden.edges === 0, "隐藏后边也一起藏（不留悬空连线）", hidden.edges);
  check.ok(JSON.stringify(shown) === JSON.stringify(before), "再勾回来三类计数全部复原",
    JSON.stringify({before, shown}));
}

/* ============ ⑤ 观众可见：编辑态零变化，但存得下来 ============ */
console.log("\n[5] 观众可见（audience）");
const audience = await step("audience", () => {
  const api = window.__api;
  const graph = api.graph;
  const visibleBefore = graph.getNodes().filter((n) => n.isVisible()).length;
  const pressedBefore = document.querySelector('[data-layer-audience="default"]').getAttribute('aria-pressed');
  api.toggleLayerAudience('default');
  return {
    visibleBefore,
    visibleAfter: graph.getNodes().filter((n) => n.isVisible()).length,
    pressedBefore,
    audienceStored: api.layers.find((l) => l.id === 'default').audience,
    icon: document.querySelector('[data-layer-audience="default"] .material-symbols-outlined').textContent,
    notice: document.getElementById('seProcessNotice').textContent,
  };
});
section("切换 audience", audience);
if (!audience.__error) {
  check.ok(audience.visibleAfter === audience.visibleBefore,
    "audience 不改变编辑态可见性（编辑判据是 visible，大屏判据才是 audience）",
    JSON.stringify([audience.visibleBefore, audience.visibleAfter]));
  check.ok(audience.audienceStored === false, "audience 的值翻转并留在图层对象上", audience.audienceStored);
  check.ok(audience.icon === "visibility_off", "按钮图标能看出「观众不可见」", audience.icon);
  check.ok(/只影响大屏/.test(audience.notice), "提示说清影响范围（只影响大屏只读视图）", audience.notice);
}

/* ============ ⑥ serialize：字段契约 ============ */
console.log("\n[6] 序列化契约");
const serialize = await step("serialize", () => {
  const api = window.__api;
  const s = api.serialize();
  const one = s.elements.nodes.find((n) => n.type === 'step');
  return {
    layers: s.layers,
    layerFieldOrder: Object.keys(s.layers[0]),
    nodeLayerId: one.layer_id,
    nodeRankKept: one.rank,
    nodeCount: s.elements.nodes.length,
    edgeHasLayerId: !!s.elements.edges[0].layer_id,
    xType: typeof one.x,
    yType: typeof one.y,
  };
});
section("serialize()", serialize);
if (!serialize.__error) {
  check.ok(JSON.stringify(serialize.layerFieldOrder) ===
    JSON.stringify(["id", "name", "visible", "locked", "audience", "opacity"]),
    "图层六字段且顺序固定（后端白名单按这份顺序收）", JSON.stringify(serialize.layerFieldOrder));
  check.ok(serialize.layers.every((l) => typeof l.opacity === "number"),
    "opacity 是数字（不是字符串，别在存盘时变成字符串）", JSON.stringify(serialize.layers.map((l) => l.opacity)));
  check.ok(!!serialize.nodeLayerId, "每个节点带 layer_id（元素有归属）", serialize.nodeLayerId);
  check.ok(serialize.nodeRankKept === 0, "节点保留 rank（x 由 rank 派生，丢了 rank 就丢了推导关系）",
    serialize.nodeRankKept);
  check.ok(serialize.nodeCount === ELEMENT_COUNT, `元素总数不变（${ELEMENT_COUNT}）`, serialize.nodeCount);
  check.ok(serialize.xType === "number" && serialize.yType === "number", "x / y 是数字类型",
    `${serialize.xType}/${serialize.yType}`);
  check.ok(serialize.edgeHasLayerId === false,
    "边不单独带 layer_id（随端点走；改了要么是有意的、要么是漏了，都得人看一眼）",
    serialize.edgeHasLayerId);
}

/* ============ ⑦ 删层：元素迁到相邻未锁层，不留悬空 id ============ */
console.log("\n[7] 删除有元素的图层");
const remove = await step("remove", () => {
  const api = window.__api;
  const noticeEl = document.getElementById('seProcessNotice');
  /* 先把 default 解锁（③锁过它），否则"没有未锁层可迁移"会正确地拒绝删除。 */
  api.layers.forEach((l) => { if (l.locked) api.toggleLayerLock(l.id); });
  const layersBefore = api.layers.length;
  const nodesBefore = api.graph.getNodes().length;
  const victim = 'default';
  const inVictim = api.serialize().elements.nodes.filter((n) => n.layer_id === victim).length;
  api.selectLayer(victim);
  document.getElementById('seProcRemoveLayer').click();
  const after = api.serialize();
  return {
    layersBefore, layersAfter: api.layers.length,
    nodesBefore, nodesAfter: api.graph.getNodes().length,
    inVictim,
    dangling: after.elements.nodes.filter((n) => !after.layers.some((l) => l.id === n.layer_id)).length,
    activeAfter: api.activeLayer,
    allInTarget: after.elements.nodes.every((n) => n.layer_id === api.activeLayer),
    notice: noticeEl.textContent,
  };
});
section("删除图层", remove);
if (!remove.__error) {
  check.ok(remove.layersAfter === remove.layersBefore - 1, "图层数减 1", `${remove.layersBefore}→${remove.layersAfter}`);
  check.ok(remove.nodesAfter === remove.nodesBefore, "元素一个都没被删掉（删的是图层，不是内容）",
    `${remove.nodesBefore}→${remove.nodesAfter}`);
  check.ok(remove.inVictim === ELEMENT_COUNT, `被删图层里确实有 ${ELEMENT_COUNT} 个元素（不是空层白测）`, remove.inVictim);
  check.ok(remove.dangling === 0, "没有悬空 layer_id（元素没指向已不存在的图层）", remove.dangling);
  check.ok(remove.allInTarget, "元素全部迁到当前活动层", remove.activeAfter);
  check.ok(new RegExp(`已迁到`).test(remove.notice) && /元素没有被删除/.test(remove.notice),
    "提示说清「迁移」而不是「删除」", remove.notice);
}

/* ============ ⑧ 拒绝规则 ============ */
console.log("\n[8] 拒绝规则（说原因，不只是禁用）");
const refusals = await step("refusals", () => {
  const api = window.__api;
  const noticeEl = document.getElementById('seProcessNotice');
  api.layers.forEach((l) => { if (l.locked) api.toggleLayerLock(l.id); });
  let guard = 0;
  while (api.layers.length > 1 && guard++ < 40) api.removeLayer();
  api.removeLayer();                       // 剩一层：必须被拒
  const msgLast = noticeEl.textContent;
  const removeDisabled = document.getElementById('seProcRemoveLayer').disabled;
  api.toggleLayerLock(api.activeLayer);    // 锁唯一一层：必须被拒
  return {layers: api.layers.length, removeDisabled, msgLast,
    locked: api.layers[0].locked, msgLock: noticeEl.textContent,
    removeTitle: document.getElementById('seProcRemoveLayer').title};
});
section("最后一层的拒绝规则", refusals);
if (!refusals.__error) {
  check.ok(refusals.layers === 1, "只剩 1 层时删不动", refusals.layers);
  check.ok(/至少要留一个图层/.test(refusals.msgLast), "删最后一层给出中文原因", refusals.msgLast);
  check.ok(refusals.locked === false, "唯一一层也锁不上", refusals.locked);
  check.ok(/不能把所有图层都锁上/.test(refusals.msgLock), "锁最后一层给出中文原因", refusals.msgLock);
  check.ok(!!refusals.removeTitle, "删除按钮的 title 里写了原因（触摸屏没有 hover，所以真正承担说明的是点击后的黄条）",
    refusals.removeTitle);
}

/* ============ ⑨ 32 上限 ============ */
console.log("\n[9] 图层数量上限");
const limit = await step("limit", () => {
  const api = window.__api;
  while (api.layers.length < 32) api.addLayer();
  api.addLayer();
  const btn = document.getElementById('seProcAddLayer');
  return {layers: api.layers.length, disabled: btn.disabled, title: btn.title,
    countText: document.getElementById('seProcLayerCount').textContent,
    domRows: document.querySelectorAll('#seProcLayers .proc-layer').length,
    notice: document.getElementById('seProcessNotice').textContent};
});
section("图层上限", limit);
if (!limit.__error) {
  check.ok(limit.layers === 32, "到 32 层就不再增加", limit.layers);
  check.ok(limit.disabled === true, "新建按钮禁用（不是点了没反应）", limit.disabled);
  check.ok(limit.domRows === 32, "列表 DOM 行数 == 图层数（虚拟化没做，但也不许少行）", limit.domRows);
  check.ok(limit.countText === "32", "计数文案跟着走", limit.countText);
  check.ok(/最多 32 个/.test(limit.notice), "提示说清上限与怎么办", limit.notice);
}

/* ============ ⑩ 重新布局 ============ */
console.log("\n[10] 重新布局（手摆位置清回契约坐标）");
const relayout = await step("relayout", () => {
  const api = window.__api;
  const contract = api.diagram.nodes.find((n) => n.id === 's0');
  const beforeClick = api.graph.getCellById('s0').getPosition();
  document.getElementById('seProcRelayout').click();
  const after = api.graph.getCellById('s0').getPosition();
  return {contractX: contract.x, contractY: contract.y,
    movedX: beforeClick.x, movedY: beforeClick.y,
    backX: after.x, backY: after.y,
    notice: document.getElementById('seProcessNotice').textContent};
});
section("重新布局", relayout);
if (!relayout.__error) {
  check.ok(relayout.movedX !== relayout.contractX,
    "重排前确实偏离契约（否则这条断言是空转）", `${relayout.movedX} vs ${relayout.contractX}`);
  check.ok(relayout.backX === relayout.contractX && relayout.backY === relayout.contractY,
    "重排后回到契约坐标", `${relayout.backX},${relayout.backY} vs ${relayout.contractX},${relayout.contractY}`);
  check.ok(/已清掉/.test(relayout.notice), "提示说清清掉了几个手摆位置", relayout.notice);
}

/* ============ ⑪ 性能 ============ */
console.log("\n[11] 性能（数量级守卫，不是基准）");
const perf = await step("perf", () => {
  const api = window.__api;
  /* ⚠ 用**当前存在的**图层 id，不要写死 'default'：
     前面的删层步骤会把它删掉，写死的话 setLayerVisible 会立刻 return，
     量出来是 0ms —— 一个"太快了"的假数字比没有数字更糟（我第一版就是这样）。 */
  const layerId = api.layers[0].id;
  const t0 = performance.now();
  for (let i = 0; i < 10; i++) api.setLayerVisible(layerId, i % 2 === 0);
  const hideMs = (performance.now() - t0) / 10;
  api.setLayerVisible(layerId, true);
  const t1 = performance.now();
  for (let i = 0; i < 100; i++) api.serialize();
  const serMs = (performance.now() - t1) / 100;
  return {layerId, nodes: api.graph.getNodes().length, edges: api.graph.getEdges().length,
    hideMs: Math.round(hideMs * 100) / 100, serializeMs: Math.round(serMs * 100) / 100};
});
section("性能采样", perf);
if (!perf.__error) {
  check.ok(perf.hideMs > 0, "整层显隐耗时 > 0（0 说明图层 id 是空的，量了个假数）", perf.hideMs);
  check.ok(perf.hideMs < 100, `${perf.nodes} 个图元整层显隐 < 100ms/次`, perf.hideMs);
  check.ok(perf.serializeMs > 0 && perf.serializeMs < 10, "serialize < 10ms/次", perf.serializeMs);
  check.note(`实测：${perf.nodes} 图元 / ${perf.edges} 边；整层显隐 ${perf.hideMs}ms/次，序列化 ${perf.serializeMs}ms/次`);
}

check.ok(errors.length === 0, "页面无 pageerror / console error", errors.slice(0, 2).join(" | "));
check.note(`布局常量来自 ${source}：W=${W} GAP=${GAP} LANE_H=${LANE_H} POOL=${POOL_DY}/${POOL_H}`);

fs.writeFileSync(path.join(outDir, "m1-layers.json"),
  JSON.stringify({bootMs, mount, visibility, audience, serialize, remove, refusals, limit, relayout, perf,
    errors}, null, 2));
await finish(browser, check);
