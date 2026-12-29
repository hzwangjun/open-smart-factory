/* =====================================================================
   大屏「拓扑」只读视图 —— 真浏览器验收（两条路：真库夹具 + 构造夹具）
   ---------------------------------------------------------------------
   迁自 tmp/topo_verify.js（41 条）+ tmp/real_topo.js（7 条，真库 route 9），
   逻辑未改；把 base-url / 账号 / 夹具改成参数，补了"渲染不许改坐标"一条。

   为什么这活只能在浏览器里干：下面每一条都是**渲染结果**，静态检查覆盖不到：
     T1  入口按钮在顶栏、点击切换 #topoView，四个旧视图全部让位
     T2  audience 是唯一判据：audience=false 的元素不画；layer_id 指向不存在的图层 → 照样画
     T3  三类空态文案各自不同（没发布 / 全被观众隐藏 / 坐标异常）
     T4  marker 整个 SVG 只定义 2 个（material/assign 各一），不是每根线建一个
     T5  assign 是虚线（computed stroke-dasharray），material 是实线
     T6  暂停：拓扑打开期间整页 rAF 回调 0 次，关闭后补跑（墙屏 24h 不烧 GPU）
     T7  关闭后视图**回到打开前那个**（按快照逐个比对 hidden）
     T8  200 节点 / 199 连线的首屏耗时与图元数（并写进提示行，不让人以为字坏了）
     T9  pageerror / console error = 0
     T10 【真库夹具】渲染不改坐标：rect.x/y == process 里的 x/y（一个像素都不许重排）
     T11 【真库夹具】泳道带包住内容、相邻带不重叠、上下留白对称
     T12 【真库夹具】车间名走字典接口（fabric → 制布车间），不是写死的表

   跑法（需要真服务 + staff 账号）：
     node tools/probes/topo-screen.mjs --base-url http://127.0.0.1:8801 --user U --pass P
   ===================================================================== */
import fs from "node:fs";
import path from "node:path";
import {
  parseArgs, needBaseUrl, loadPlaywright, makeChecker, finish, ensureDir,
  newContext, login, readJson, DEFAULT_OUT,
} from "./lib.mjs";

const args = parseArgs();
const BASE = needBaseUrl(args, "topo-screen");
const outDir = ensureDir(args.out || DEFAULT_OUT);
const check = makeChecker();
const REAL = readJson(args.payload);

let pass = 0;
const ok = (cond, name, extra) => { if (cond) pass += 1; return check.ok(cond, name, extra); };

/* ---------------- 构造夹具（覆盖 audience / 幽灵层 / 坏坐标 / 双路线） ---------------- */
const LAYERS = [
  { id: "L1", name: "主工艺层", visible: false, locked: false, audience: true, opacity: 1 },
  { id: "L2", name: "内部参考层", visible: true, locked: false, audience: false, opacity: 1 },
];

function routeNode(id, label, x, y, extra) {
  return Object.assign({
    id, type: "step", label, x, y, w: 130, h: 52,
    layer_id: "L1", diagram_id: "ROUTE-BAG-01", workshop: "制袋", seq: 1, src: "from_route",
  }, extra || {});
}

const FIX_A = {
  layers: LAYERS,
  elements: {
    nodes: [
      routeNode("n1", "放卷", 0, 0),
      routeNode("n2", "印刷", 200, 0),
      routeNode("n3", "分切", 400, 0),
      routeNode("n4", "制袋机台池", 600, 0, {
        type: "machine_pool", machine_count: 8, machines: ["BAG-01", "BAG-02"],
      }),
      // 分层：L2 的 audience=false → 不该画；它挂在主路线上，用来证明"过滤发生在元素级"
      routeNode("n-hid", "内部参考工序", 400, 120, { layer_id: "L2" }),
      // 幽灵层：layer_id 指向不存在的图层 → 必须画出来 + 记一行提示
      routeNode("n-ghost", "幽灵层工序", 0, 120, { layer_id: "LAYER-NOT-EXIST", workshop: "" }),
      // 坏坐标：NaN → 跳过 + 记一行提示，不许整图白屏
      routeNode("n-bad", "坏坐标工序", NaN, 0),
      // 第二条路线：全部在 L2 → 整条被隐藏（清单里灰掉，不从清单里消失）
      routeNode("h1", "隐藏路线-1", 0, 400, { layer_id: "L2", diagram_id: "ROUTE-HIDDEN" }),
      routeNode("h2", "隐藏路线-2", 200, 400, { layer_id: "L2", diagram_id: "ROUTE-HIDDEN" }),
    ],
    edges: [
      { id: "e1", type: "material", source: "n1", target: "n2", src: "from_route", diagram_id: "ROUTE-BAG-01", layer_id: "L1" },
      { id: "e2", type: "material", source: "n2", target: "n3", src: "from_route", diagram_id: "ROUTE-BAG-01", layer_id: "L1" },
      { id: "e3", type: "assign", source: "n3", target: "n4", src: "derived", diagram_id: "ROUTE-BAG-01", layer_id: "L1" },
      // 端点被 audience 过滤 → 记成"端点未对观众显示"，不是"悬空"
      { id: "e4", type: "material", source: "n3", target: "n-hid", src: "from_route", diagram_id: "ROUTE-BAG-01", layer_id: "L1" },
      { id: "e5", type: "material", source: "h1", target: "h2", src: "from_route", diagram_id: "ROUTE-HIDDEN", layer_id: "L2" },
    ],
  },
};

/* 真库夹具：`process` 只认 layers + elements（见 twin_topology.js 文件头的契约裁定）。
   夹具里的节点**没有 layer_id** —— 历史文档就是这样，不补：补了就不是"真库导出"了。 */
const REAL_PROCESS = {
  layers: [{ id: "default", name: "默认", visible: true, locked: false, audience: true, opacity: 1 }],
  elements: { nodes: REAL.nodes, edges: REAL.edges },
};

const FIX_EMPTY = null;   // 没有 process

function screenPayload(process) {
  return JSON.stringify({
    data: {
      version: {
        id: 991, version_no: "V-TOPO", asset_name: "拓扑验收夹具",
        render_url: "/api/v1/twin/versions/991/render/",
        components: [], map_images: [],
        scene_document: process
          ? { nodes: [], gis: { layers: [], basemaps: [] }, process }
          : { nodes: [], gis: { layers: [], basemaps: [] } },
      },
      root_component_id: null,
    },
  });
}

function bigFixture(count) {
  const nodes = [], edges = [];
  for (let i = 0; i < count; i += 1) {
    nodes.push(routeNode("b" + i, "工序" + (i + 1) + "·制袋", (i % 10) * 170, Math.floor(i / 10) * 90, {
      workshop: i % 3 === 0 ? "制袋" : (i % 3 === 1 ? "印刷" : "复合"),
      machine_count: i % 5 === 0 ? 6 : null,
      diagram_id: "ROUTE-BIG",
    }));
    if (i) edges.push({ id: "be" + i, type: i % 4 === 0 ? "assign" : "material", source: "b" + (i - 1), target: "b" + i, diagram_id: "ROUTE-BIG", layer_id: "L1" });
  }
  return { layers: LAYERS, elements: { nodes, edges } };
}

const {chromium} = await loadPlaywright();
const browser = await chromium.launch();
const context = await newContext(browser, args);
const page = await context.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
page.on("console", (m) => { if (m.type() === "error") errors.push("console: " + m.text()); });

let currentProcess = REAL_PROCESS;
await page.route("**/api/v1/twin/screens/twin/", async (route) => {
  if (!route.request().url().endsWith("/api/v1/twin/screens/twin/")) return route.fallback();
  await route.fulfill({ status: 200, contentType: "application/json", body: screenPayload(currentProcess) });
});
await page.route("**/api/v1/twin/versions/*/render/", (route) => route.fulfill({ status: 404, body: "" }));

await login(page, args);

async function openPage() {
  await page.goto(BASE + "/app/twin/", { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#btnTopology", { timeout: 15000 });
  await page.waitForTimeout(900);
}

/* 字典里的车间中文名：不写死"制布车间"。写死就等于探针自己成了第二份真相，
   哪天字典把"印刷车间"改成"凹印车间"（2026-10-19 真改过），这里会红得莫名其妙。 */
async function workshopLabels() {
  return page.evaluate(async () => {
    const response = await fetch('/api/v1/mdm/choices', {credentials: 'same-origin'});
    if (!response.ok) return {};
    const raw = await response.json();
    const payload = raw && raw.data ? raw.data : raw;
    const rows = Array.isArray(payload && payload.workshops) ? payload.workshops : [];
    const map = {};
    rows.forEach((row) => { if (row && row.value != null && row.label) map[String(row.value)] = String(row.label); });
    return map;
  });
}

/* ============ 0. 真库夹具：route 9（8 元素 / 4 连线 / 3 车间带） ============ */
console.log("\n[0] 真库夹具（fixtures/route9-config-graph.json）：渲染忠实于契约");
await openPage();
await page.waitForFunction(() => new Promise((resolve) => {
  let last = "", same = 0;
  const poll = () => {
    const now = ["stage", "siteView", "siteCrumb", "tray"]
      .map((id) => { const el = document.getElementById(id); return el ? el.hidden : null; }).join(",");
    same = now === last ? same + 1 : 0;
    last = now;
    if (same >= 4) resolve(true); else setTimeout(poll, 200);
  };
  poll();
}), { timeout: 20000 });
await page.click("#btnTopology");
await page.waitForSelector("#topoSvg .topo-node", { timeout: 15000 });
await page.waitForTimeout(500);

const labels = await workshopLabels();
const realSvg = await page.evaluate(() => ({
  nodes: [...document.querySelectorAll("#topoSvg .topo-node")].map((g) => {
    const rect = g.querySelector("rect");
    return {id: g.dataset.node, type: g.dataset.type,
      x: +rect.getAttribute("x"), y: +rect.getAttribute("y"),
      w: +rect.getAttribute("width"), h: +rect.getAttribute("height")};
  }),
  edges: document.querySelectorAll("#topoSvg .topo-edge").length,
  lanes: [...document.querySelectorAll("#topoSvg .topo-lane")].map((g) => {
    const band = g.querySelector(".topo-lane-band");
    const name = g.querySelector(".topo-lane-name");
    return {key: g.dataset.workshop,
      label: name ? name.textContent : null,
      hasBand: !!band,
      y: band ? +band.getAttribute("y") : null,
      h: band ? +band.getAttribute("height") : null};
  }),
  notice: document.getElementById("topoNotice").innerText,
  routes: document.querySelectorAll(".topo-route").length,
}));

const fixtureNodes = new Map(REAL.nodes.map((n) => [n.id, n]));
ok(realSvg.nodes.length === REAL.nodes.length,
  `真库夹具：${REAL.nodes.length} 个元素全部画出（一个不许少）`, realSvg.nodes.length);
ok(realSvg.edges === REAL.edges.length, `真库夹具：${REAL.edges.length} 条连线全部画出`, realSvg.edges);
ok(realSvg.nodes.every((n) => {
  const src = fixtureNodes.get(n.id);
  return src && n.x === src.x && n.y === src.y && n.w === src.w && n.h === src.h;
}), "真库夹具：渲染不改坐标（rect 的 x/y/w/h == process 里的值，一个像素都不重排）",
  JSON.stringify(realSvg.nodes.filter((n) => {
    const src = fixtureNodes.get(n.id);
    return !src || n.x !== src.x || n.y !== src.y;
  })));
const shops = [...new Set(REAL.nodes.map((n) => n.workshop || "未分车间"))];
ok(realSvg.lanes.length === shops.length,
  `真库夹具：车间带数 = 数据里的车间数（${shops.length}）`, realSvg.lanes.length);
/* T12：车间名必须是字典给的中文，不能是 code */
const nameOf = (text) => (text ? text.split(" · ")[0] : "");
ok(realSvg.lanes.every((l) => nameOf(l.label) === (labels[l.key] || l.key)),
  "真库夹具：车间名 == 字典接口给的中文名（不是写死的表，也不是 fabric/print code）",
  JSON.stringify(realSvg.lanes.map((l) => [l.key, nameOf(l.label), labels[l.key]])));
ok(realSvg.lanes.some((l) => /[\u4e00-\u9fff]/.test(nameOf(l.label))),
  "真库夹具：至少一条带名是中文（字典真的用上了）", JSON.stringify(realSvg.lanes.map((l) => l.label)));

/* T11：带包住内容 / 相邻带不重叠 / 上下留白对称 —— 全部用**内容区间**判，
   不用"带"判带（用带判会把健康数据报成重叠，route 9 上真踩过这个假警报）。 */
const bands = realSvg.lanes.filter((l) => l.hasBand)
  .map((l) => {
    const own = REAL.nodes.filter((n) => (n.workshop || "未分车间") === l.key);
    return {key: l.key, y: l.y, h: l.h,
      top: Math.min(...own.map((n) => n.y)),
      bottom: Math.max(...own.map((n) => n.y + n.h))};
  })
  .sort((a, b) => a.y - b.y);
ok(bands.every((b) => b.y <= b.top && b.y + b.h >= b.bottom),
  "真库夹具：每条带都包住自己的内容（不越界、不裁掉）",
  JSON.stringify(bands.map((b) => [b.key, b.y, b.top, b.bottom, b.y + b.h])));
ok(bands.every((b) => Math.abs((b.top - b.y) - (b.y + b.h - b.bottom)) <= 1),
  "真库夹具：带的上下留白对称（不是一边 4 一边 12）",
  JSON.stringify(bands.map((b) => [b.key, b.top - b.y, b.y + b.h - b.bottom])));
ok(bands.every((b, i) => i === 0 || b.y >= bands[i - 1].y + bands[i - 1].h - 0.01),
  "真库夹具：相邻带不重叠（相切可以，叠上去不行 —— 半透明带叠起来像被选中）",
  JSON.stringify(bands.map((b) => [b.key, b.y, b.h])));
ok(!/分带重叠/.test(realSvg.notice), "真库夹具：提示行里没有「车间分带重叠」（数据健康）", realSvg.notice);
ok(realSvg.routes === 1, "真库夹具：路线清单只有 1 条（这个夹具只含一条路线）", realSvg.routes);
await page.screenshot({ path: path.join(outDir, "topo-screen-real9.png") });
await page.click("#btnTopology");
await page.waitForTimeout(300);

/* ============ 1. 入口与视图切换（构造夹具） ============ */
console.log("\n[1] 入口 / 视图让位 / 还原");
currentProcess = FIX_A;
await openPage();
/* twin.js 的数据是异步回来的，回来时才决定"停在厂区 2.5D 还是某个车间"。
   不等它稳定就快照，比较的就不是"我们的还原"，而是"twin.js 恰好跑到哪一步"。 */
await page.waitForFunction(() => new Promise((resolve) => {
  let last = "", same = 0;
  const poll = () => {
    const now = ["stage", "siteView", "siteCrumb", "tray"]
      .map((id) => { const el = document.getElementById(id); return el ? el.hidden : null; }).join(",");
    same = now === last ? same + 1 : 0;
    last = now;
    if (same >= 4) resolve(true); else setTimeout(poll, 200);
  };
  poll();
}), { timeout: 20000 });
ok(await page.isHidden("#topoView"), "初始 #topoView 是隐藏的");
const before = await page.evaluate(() => ["stage", "siteView", "siteCrumb", "tray"].map((id) => {
  const el = document.getElementById(id);
  return [id, el ? el.hidden : null];
}));
await page.click("#btnTopology");
await page.waitForTimeout(600);
ok(await page.isVisible("#topoView"), "点「拓扑」后 #topoView 可见");
const during = await page.evaluate(() => ["stage", "siteView", "siteCrumb", "tray"].map((id) => {
  const el = document.getElementById(id);
  /* "不可见"的判据取两条之和：hidden 属性 或 容器级 CSS 让位
     （twin.js 30 秒刷新会把 hidden 改回来，所以只看属性会假绿/假红） */
  return [id, !el || el.hidden || getComputedStyle(el).visibility === "hidden"];
}));
ok(during.every(([, gone]) => gone === true), "打开拓扑时四个旧视图全部不可见", JSON.stringify(during));
ok(await page.getAttribute("#btnTopology", "aria-pressed") === "true", "按钮 aria-pressed=true");
ok(await page.evaluate(() => document.getElementById("btnTopology").classList.contains("on")),
  "按钮带 .on（与同排按钮同一套样式）");

/* ============ 2. audience / visible 分工 ============ */
console.log("\n[2] audience 判据");
const svgState = await page.evaluate(() => ({
  nodes: document.querySelectorAll("#topoSvg .topo-node").length,
  edges: document.querySelectorAll("#topoSvg .topo-edge").length,
  lanes: document.querySelectorAll("#topoSvg .topo-lane").length,
  markers: document.querySelectorAll("#topoSvg marker").length,
  nodeIds: [...document.querySelectorAll("#topoSvg .topo-node")].map((el) => el.dataset.node),
  viewBox: document.getElementById("topoSvg").getAttribute("viewBox"),
  notice: document.getElementById("topoNotice").innerText,
  routes: [...document.querySelectorAll(".topo-route")].map((el) => ({
    id: el.dataset.route, dead: el.classList.contains("is-dead"),
    text: el.innerText.replace(/\n/g, " | "),
  })),
  labelSample: document.querySelector("#topoSvg .topo-node-label").textContent,
}));
ok(svgState.nodes === 5, "audience=true 的 5 个元素被画出（L1 的 visible=false 也不影响 —— visible 不参与）", svgState.nodes);
ok(!svgState.nodeIds.includes("n-hid"), "L2（audience=false）的元素一个都没画");
ok(svgState.nodeIds.includes("n-ghost"), "layer_id 指向不存在图层的元素**照样画**（不静默丢）");
ok(!svgState.nodeIds.includes("n-bad"), "NaN 坐标的元素被跳过");
ok(svgState.markers === 2, "整个 SVG 只有 2 个 marker（material/assign 各一）", svgState.markers);
ok(svgState.edges === 3, "3 条连线画出（第 4 条端点未对观众显示、第 5 条属另一路线）", svgState.edges);
ok(svgState.lanes >= 2, "泳道带按 workshop 归并出 2 条以上", svgState.lanes);
ok(/已跳过 1 个坐标异常元素/.test(svgState.notice), "提示里写明跳过了几个坐标异常元素", svgState.notice);
ok(/图层不存在，已按可见处理/.test(svgState.notice), "提示里写明有元素挂在不存在的图层上", svgState.notice);
ok(/端点未对观众显示/.test(svgState.notice), "端点被隐藏的连线单独记账（不与悬空混为一类）", svgState.notice);
ok(svgState.routes.length === 2, "两条路线都在清单里", JSON.stringify(svgState.routes));
const deadRoute = svgState.routes.find((r) => r.id === "ROUTE-HIDDEN");
ok(deadRoute && deadRoute.dead, "全被观众隐藏的路线：清单里灰掉（不从清单消失）", JSON.stringify(deadRoute));
ok(deadRoute && /所有图层都对观众隐藏/.test(deadRoute.text), "灰掉的路线写清原因", deadRoute && deadRoute.text);
const vb = svgState.viewBox.split(/\s+/).map(Number);
ok(vb.length === 4 && vb.every((n) => Number.isFinite(n)) && vb[2] > 0 && vb[3] > 0,
  "viewBox 是 4 个有限数且宽高为正", svgState.viewBox);

const dash = await page.evaluate(() => {
  const assign = document.querySelector("#topoSvg .topo-edge.assign");
  const material = document.querySelector("#topoSvg .topo-edge.material");
  return {
    assign: assign ? getComputedStyle(assign).strokeDasharray : null,
    material: material ? getComputedStyle(material).strokeDasharray : null,
    assignMarker: assign ? assign.getAttribute("marker-end") : null,
  };
});
ok(dash.assign && dash.assign !== "none", "assign 连线是虚线（computed stroke-dasharray）", dash.assign);
ok(!dash.material || dash.material === "none", "material 连线是实线", dash.material);
ok(dash.assignMarker === "url(#topoArrow-assign)", "箭头指向共享 marker（不是每根线建一个）", dash.assignMarker);

/* ============ 3. 暂停渲染 ============ */
console.log("\n[3] 渲染循环暂停（墙屏 24h 不烧 GPU）");
const debug = await page.evaluate(() => window.__twinTopoDebug());
ok(debug.paused === true, "打开拓扑后 rAF 闸门处于暂停态");
const frameProbe = async () => {
  await page.evaluate(() => {
    window.__probeTicks = 0;
    const tick = () => { window.__probeTicks += 1; requestAnimationFrame(tick); };
    requestAnimationFrame(tick);
  });
  await page.waitForTimeout(400);
  return page.evaluate(() => window.__probeTicks);
};
const pausedTicks = await frameProbe();
ok(pausedTicks === 0, "暂停期间 400ms 内 rAF 回调 0 次", pausedTicks);
const suppressed = await page.evaluate(() => window.__twinTopoDebug().suppressedFrames);
ok(suppressed > 0, "闸门记录了被暂存的帧请求数（>0 说明真的拦到了）", suppressed);

/* ============ 4. 关闭后还原 ============ */
console.log("\n[4] 关闭 / 还原到打开前那个视图");
await page.click("#btnTopology");
await page.waitForTimeout(400);
ok(await page.isHidden("#topoView"), "再点一次关闭");
const after = await page.evaluate(() => ["stage", "siteView", "siteCrumb", "tray"].map((id) => {
  const el = document.getElementById(id);
  return [id, el ? el.hidden : null];
}));
ok(JSON.stringify(after) === JSON.stringify(before), "四个视图的 hidden 状态与打开前**逐个相同**",
  JSON.stringify({ before, after }));
ok(await page.evaluate(() => window.__twinTopoDebug().paused) === false, "关闭后闸门恢复");
const resumedTicks = await frameProbe();
ok(resumedTicks > 5, "恢复后 rAF 真的在跑（400ms 内补跑并持续）", resumedTicks);

/* ============ 5. Esc 关闭 ============ */
console.log("\n[5] 键盘可达");
await page.click("#btnTopology");
await page.waitForTimeout(300);
await page.keyboard.press("Escape");
await page.waitForTimeout(200);
ok(await page.isHidden("#topoView"), "Esc 关闭拓扑");
ok(await page.getAttribute("#btnTopology", "aria-pressed") === "false", "Esc 后 aria-pressed 回到 false");

/* ============ 6. 主题：颜色走 token ============ */
console.log("\n[6] 明暗两套都要能读（颜色来自 token）");
await page.click("#btnTopology");
await page.waitForTimeout(300);
const darkFill = await page.evaluate(() => getComputedStyle(document.querySelector("#topoSvg .topo-node rect")).fill);
const darkBg = await page.evaluate(() => getComputedStyle(document.getElementById("topoView")).backgroundColor);
await page.click("#screenTools summary");
await page.click("#btnTheme");
await page.waitForTimeout(400);
const lightFill = await page.evaluate(() => getComputedStyle(document.querySelector("#topoSvg .topo-node rect")).fill);
const lightBg = await page.evaluate(() => getComputedStyle(document.getElementById("topoView")).backgroundColor);
ok(darkFill !== lightFill, "切到浅色后节点填充色**变了**（说明用的是 token 而不是写死）", darkFill + " -> " + lightFill);
ok(darkBg !== lightBg, "面板底色也跟着主题变", darkBg + " -> " + lightBg);
await page.click("#screenTools summary");
await page.click("#btnTheme");
await page.waitForTimeout(300);

/* ============ 7. 空态 ============ */
console.log("\n[7] 空态三句话各不相同");
currentProcess = FIX_EMPTY;
await openPage();
await page.click("#btnTopology");
await page.waitForTimeout(500);
const emptyText = await page.evaluate(() => document.getElementById("topoEmpty").innerText.trim());
ok(emptyText === "还没有发布组态图。到 画布建模 → 组态 页签生成并保存后，这里才会出现",
  "没有 process → 给出照着能做的空态文案", emptyText);
await page.click("#btnTopology");
await page.waitForTimeout(200);

currentProcess = { layers: LAYERS, elements: { nodes: [], edges: [] } };
await openPage();
await page.click("#btnTopology");
await page.waitForTimeout(500);
const emptyNodes = await page.evaluate(() => document.getElementById("topoEmpty").innerText.trim());
ok(emptyNodes === "还没有发布组态图。到 画布建模 → 组态 页签生成并保存后，这里才会出现",
  "nodes 为空 → 同一句空态（不是白屏）", emptyNodes);

/* 全被观众隐藏的路线：点它要给原因 */
currentProcess = FIX_A;
await openPage();
await page.click("#btnTopology");
await page.waitForTimeout(500);
await page.click('.topo-route[data-route="ROUTE-HIDDEN"]');
await page.waitForTimeout(300);
const hiddenText = await page.evaluate(() => document.getElementById("topoEmpty").innerText.trim());
ok(/所有图层都对观众隐藏/.test(hiddenText) && /画布建模/.test(hiddenText),
  "点灰掉的路线：说清原因 + 说清去哪改", hiddenText);

/* ============ 8. 规模实测 ============ */
console.log("\n[8] 200 节点 / 199 连线实测");
currentProcess = bigFixture(200);
await openPage();
const t0 = Date.now();
await page.click("#btnTopology");
await page.waitForFunction(() => document.querySelectorAll("#topoSvg .topo-node").length > 0, { timeout: 15000 });
const openMs = Date.now() - t0;
const big = await page.evaluate(() => ({
  nodes: document.querySelectorAll("#topoSvg .topo-node").length,
  edges: document.querySelectorAll("#topoSvg .topo-edge").length,
  lanes: document.querySelectorAll("#topoSvg .topo-lane").length,
  domNodes: document.querySelectorAll("#topoSvg *").length,
  vb: document.getElementById("topoSvg").getAttribute("viewBox"),
  notice: document.getElementById("topoNotice").innerText,
  scale: window.__twinTopoDebug().scale,
  box: (() => { const r = document.getElementById("topoSvg").getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; })(),
}));
ok(big.nodes === 200, "200 个节点全部画出", big.nodes);
ok(big.edges === 199, "199 条连线画出", big.edges);
check.note("实测：首屏 " + openMs + "ms / SVG 图元 " + big.domNodes + " 个 / viewBox " + big.vb +
  " / 画布 " + big.box.join("×") + " / 缩放 " + big.scale.toFixed(3) + "×");
check.note("提示行：" + big.notice.replace(/\n/g, " / "));
ok(/整图缩放/.test(big.notice), "把实测缩放比与最小字号写进提示行（不让人误以为字坏了）", big.notice);
ok(!/NaN/.test(big.vb), "viewBox 里没有 NaN", big.vb);
ok(openMs < 15000, "200 节点首屏 < 15s（数量级守卫）", openMs + "ms");

/* ============ 9. 页面无报错 ============ */
console.log("\n[9] 报错统计");
const real = errors.filter((e) => !/render\/|404|模型文件不可用|Failed to load resource/.test(e));
ok(real.length === 0, "无 pageerror / console error", real.slice(0, 3).join(" | "));

check.note(`夹具：${args.payload}`);
fs.writeFileSync(path.join(outDir, "topo-screen.json"),
  JSON.stringify({realSvg, svgState, big, openMs, errors}, null, 2));
await finish(browser, check);
