/* =====================================================================
   机台节点（type=machine）渲染核对 —— 真浏览器
   ---------------------------------------------------------------------
   迁自 tmp/m1-machine-probe.js（逻辑未改），补了参数化 + PASS/FAIL，
   并把 W/GAP/LANE_H/POOL_DY/POOL_H 改成从 mdm/views.py 读（不再抄第二份）。

   为什么单独一个探针：后端把机台排到"所有工序列右侧的独立列带"，
   而演示库 `default_machine` 绑定数 = 0 —— 这两条**肉眼看不见**，
   所以只能造一份带机台的契约去验。它守的不变量：

     A1 机台不许被画成"又一道工序"（那会让读图的人把机台读成工序，顺序就错了）
     A2 机台也不许被画成"池"（池是集合、机台是单台，视觉重量不同）
     A3 机台 x == 它自己的 rank × 列宽（rank 与 x 必须同源，不许两个表达式）
     A4 机台在**最后一道工序右侧**（否则 assign 边会朝左，读成工艺回退）
     A5 所有 assign 边一律朝右
     A6 泳道底色带必须把机台包进去（不包 = 机台漂在带子外，看着像渲染错位）

   跑法：node tools/probes/m1-machine.mjs [--out <目录>]
        （离线跑，不需要服务）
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
const COL = W + GAP;

/* 2 道泳道 × 3 工序，工序 x = rank*COL（全局列号）。
   机台 x = (maxRank + 1 + slot) * COL —— 排在所有工序列的右侧。 */
const nodes = [], lanes = [], edges = [];
const plan = [["fabric", "制布车间", 3], ["bag", "制袋车间", 3]];
let rank = 0;
plan.forEach(([code, label, count], li) => {
  const lane = {workshop: code, label, step_ids: [], machine_count: 1, rank};
  for (let i = 0; i < count; i++) {
    const id = "s" + (li * 10 + i);
    lane.step_ids.push(id);
    nodes.push({id, type: "step", label: label + " 工序" + (i + 1),
      x: rank * COL, y: li * LANE_H, w: W, h: 64, src: "from_route",
      diagram_id: "RT-M", workshop: code, seq: rank + 1, rank,
      qc_required: false, incomplete: false, binding: {kind: "step", id: 900 + rank}});
    rank++;
  }
  nodes.push({id: "pool:" + code, type: "machine_pool", label: label + " 1 台可用",
    x: 0, y: li * LANE_H + POOL_DY, w: W, h: POOL_H, src: "derived",
    diagram_id: "RT-M", machine_count: 1, workshop: code, machines: ["M9"], rank: lane.rank});
  lanes.push(lane);
});
const maxRank = rank - 1;
/* 第一道挂 2 台机台（模拟"同一台机被两道工序绑定"的列带形态） */
const machines = [["machine:M1", "M1 平车", 0], ["machine:M2", "M2 高车", 1]];
machines.forEach(([id, label, slot]) => {
  /* 与后端同口径：**先定 rank，再由 rank 算 x**（x == rank*COL），
     不写两个独立表达式 —— 两个表达式迟早会算岔，而差值只有一个列宽，
     看着像"排版没对齐"，其实是两个数不同源。 */
  const machineRank = maxRank + 1 + slot;
  nodes.push({id, type: "machine", label,
    x: machineRank * COL, y: 0 + POOL_DY, w: W, h: POOL_H,
    src: "derived", diagram_id: "RT-M", workshop: "fabric",
    binding: {kind: "machine", id: 500 + slot}, rank: machineRank});
  edges.push({id: "a-s0-" + id, type: "assign", source: "s0", target: id,
    src: "derived", diagram_id: "RT-M"});
});
for (let i = 0; i < nodes.length - 1; i++) {
  const a = nodes[i], b = nodes[i + 1];
  if (a.type === "step" && b.type === "step") {
    edges.push({id: "e-" + a.id + "-" + b.id, type: "material", source: a.id,
                target: b.id, src: "from_route", diagram_id: "RT-M"});
  }
}
const stepCount = nodes.filter((n) => n.type === "step").length;
const poolCount = nodes.filter((n) => n.type === "machine_pool").length;
const DIAGRAM = {diagram_id: "RT-M", route: {code: "RT-M", chain_ok: true},
  lanes, nodes, edges, meta: {warnings: [], step_count: stepCount}};

const PAGE = `<!doctype html><html><head><meta charset="utf-8"><meta name="csrf-token" content="p">
<style>body{margin:0;--panel:#fff;--panel-2:#f8fafc;--panel-hover:#f1f5f9;--line:#e2e8f0;
--line-strong:#cbd5e1;--text:#0f172a;--text-2:#475569;--text-3:#64748b;--accent:#7c3aed;
--warn:#d97706;--danger:#dc2626;--bg:#f8fafc;--on-warn:#1a1206;
--ui-dur-fast:100ms;--ui-ease-out:ease-out}#host{width:460px}</style></head>
<body><div id="host"></div><script type="module">
import {processCanvas} from '/static/js/scene_process.js';
window.__mount=(h,d)=>{document.getElementById('host').innerHTML=h;window.__doc=d;
window.__api=processCanvas(document.getElementById('host'),{canWrite:true,
getDocument:()=>window.__doc,save:async()=>{},notice:()=>{}});};
window.__ready=true;
</script></body></html>`;

const {chromium} = await loadPlaywright();
const browser = await chromium.launch();
const page = await browser.newPage({viewport: {width: 900, height: 700}});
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
      body: JSON.stringify({results: [{id: 9, code: "RT-M", chain_ok: true}], next: null})});
  }
  if (u.pathname === "/api/v1/mdm/routes/9/config-graph/") {
    return route.fulfill({status: 200, contentType: "application/json", body: JSON.stringify({data: DIAGRAM})});
  }
  if (u.pathname.startsWith("/static/")) {
    const file = path.join(ROOT, u.pathname.slice(1));
    if (!fs.existsSync(file)) return route.fulfill({status: 404, body: ""});
    return route.fulfill({status: 200, contentType: file.endsWith(".js")
      ? "text/javascript; charset=utf-8" : "application/octet-stream", body: fs.readFileSync(file)});
  }
  return route.fulfill({status: 404, body: ""});
});
await page.goto("http://probe.local/probe.html", {waitUntil: "domcontentloaded"});
await page.waitForFunction(() => window.__ready === true);
await page.evaluate((h) => window.__mount(h, {process: null, nodes: []}),
  readText("templates/app/_scene_process.html"));
await page.waitForFunction(() => {
  const api = window.__api;
  return !!(api && api.graph && api.graph.getNodes().length > 0);
}, null, {timeout: 30000});
/* ⚠ cell 存在 ≠ DOM 已渲染。上一版只等上面那条，于是 `machineEl` 有时是 null：
   量出来是"机台没有 .proc-machine 类""泳道没包住机台"——看着像功能坏了，
   实际是探针查得太早（tmp/m1-pool-probe.js 里踩过同一个坑）。 */
await page.waitForFunction(() => {
  const api = window.__api;
  const need = api.graph.getNodes().length;
  return document.querySelectorAll('.x6-node').length >= need;
}, null, {timeout: 30000});

const out = await page.evaluate(({COL}) => {
  const api = window.__api;
  const graph = api.graph;
  const cell = (id) => graph.getCellById(id);
  const machineEl = document.querySelector('.x6-node[data-cell-id="machine:M1"]');
  const stepEl = document.querySelector('.x6-node[data-cell-id="s0"]');
  const laneCell = cell('lane:fabric');
  const laneRect = {x: laneCell.getPosition().x, w: laneCell.getSize().width};
  const m1 = cell('machine:M1').getBBox();
  const machineNodes = api.diagram.nodes.filter((n) => n.type === 'machine');
  const stepNodes = api.diagram.nodes.filter((n) => n.type === 'step');
  return {
    machineShape: cell('machine:M1').shape,
    stepShape: cell('s0').shape,
    poolShape: cell('pool:fabric').shape,
    machineIsStepCard: machineEl ? machineEl.querySelector('.proc-card') !== null : null,
    machineText: machineEl ? machineEl.textContent.trim() : null,
    machineHasCount: machineEl ? /台可用/.test(machineEl.textContent) : null,
    stepText: stepEl ? stepEl.textContent.trim() : null,
    laneRect,
    machineRect: {x: m1.x, w: m1.width},
    laneCoversMachine: laneRect.x + laneRect.w >= m1.x + m1.width - 1,
    /* 机台 x 必须等于 rank*COL，且 rank 必须是"最大工序列 + 1 + 槽位" */
    machineRankMatchesX: machineNodes.filter((n) => n.id === 'machine:M1')
      .every((n) => n.x === n.rank * COL),
    machineRankIsAfterLastStep: machineNodes.filter((n) => n.id === 'machine:M1')
      .every((n) => n.rank >= Math.max(...stepNodes.map((s) => s.rank)) + 1),
    machineSameRowAsPool: (() => {
      const pool = api.diagram.nodes.find((n) => n.type === 'machine_pool' && n.workshop === 'fabric');
      const m = machineNodes.find((n) => n.id === 'machine:M1');
      return m && pool ? m.y === pool.y : false;
    })(),
    machineRightOfLastStep: (() => {
      const last = stepNodes[stepNodes.length - 1];
      return m1.x > last.x;
    })(),
    assignEdgesRightward: api.diagram.edges.filter((e) => e.type === 'assign').map((e) => {
      const s = cell(e.source).getBBox(), t = cell(e.target).getBBox();
      return t.x > s.x;
    }),
    summary: document.getElementById('seProcessSummary').textContent,
    /* 像素级核对（不信我自己的算式，量真 DOM）：泳道底色块的矩形必须包住机台卡片。
       用 getBoundingClientRect 而不是 cell 坐标 —— 前者含缩放/平移，是"眼里看到的"。 */
    px: (() => {
      const laneEl = document.querySelector('.x6-node[data-cell-id="lane:fabric"] .proc-lane-body');
      const mEl = document.querySelector('.x6-node[data-cell-id="machine:M1"] .proc-machine');
      const poolEl = document.querySelector('.x6-node[data-cell-id="pool:fabric"] .proc-pool');
      if (!laneEl || !mEl) return {__error: '找不到泳道底块或机台卡片'};
      const r = (el) => { const b = el.getBoundingClientRect();
        return {x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.width), h: Math.round(b.height)}; };
      const L = r(laneEl), M = r(mEl), B = poolEl ? r(poolEl) : null;
      return {lane: L, machine: M, pool: B,
        coveredX: M.x >= L.x - 1 && M.x + M.w <= L.x + L.w + 1,
        coveredY: M.y >= L.y - 1 && M.y + M.h <= L.y + L.h + 1,
        machineWeightLower: mEl.className.split(' ').includes('proc-machine')};
    })(),
  };
}, {COL});

/* 截图：把镜头挪到**机台列**（最后一列右侧），证明"机台在工序列右侧、且落在带子里" */
await page.evaluate(() => {
  const api = window.__api;
  api.graph.zoom(0.9, {absolute: true});
  api.graph.positionPoint({x: 1300, y: 0}, 20, 60);
});
await page.waitForTimeout(300);
const shot = path.join(outDir, "m1-machine.png");
await page.locator("#host").screenshot({path: shot});

check.ok(out.machineShape === "proc-machine", "机台有自己的 shape（proc-machine），没落进工序分支", out.machineShape);
check.ok(out.stepShape === "proc-step" && out.poolShape === "proc-pool",
  "工序 / 池 的 shape 各自正确（三种类型视觉重量必须分开）", `${out.stepShape}/${out.poolShape}`);
check.ok(!out.px.__error, "机台与泳道底块的 DOM 都拿到了（否则后面几条是在量空气）", out.px.__error);
check.ok(out.machineIsStepCard === false, "机台 DOM 里没有工序卡片（.proc-card）—— 不被读成一道工序");
check.ok(out.machineHasCount === false, "机台不写「N 台可用」（那是池的口径，别混）", out.machineText);
check.ok(out.px.machineWeightLower === true, "机台卡片带 .proc-machine 类（细实线浅底，比工序轻）", JSON.stringify(out.px.machine));
check.ok(out.machineRankMatchesX, "机台 x == 自己的 rank × 列宽（rank 与 x 同源）", JSON.stringify(out.machineRect));
check.ok(out.machineRankIsAfterLastStep, "机台 rank ≥ 最大工序列 + 1（排在工序列右侧的独立列带）");
check.ok(out.machineRightOfLastStep, "机台 x 大于最后一道工序的 x", JSON.stringify(out.machineRect));
check.ok(out.machineSameRowAsPool, "机台与池同一行（同泳道的第二行）");
check.ok(out.assignEdgesRightward.length > 0 && out.assignEdgesRightward.every(Boolean),
  "所有 assign 边一律朝右（朝左=工艺读成回退）", JSON.stringify(out.assignEdgesRightward));
check.ok(out.laneCoversMachine && out.px.coveredX && out.px.coveredY,
  "泳道底色带把机台包进去（cell 尺寸 + 真 DOM 两处都包住）",
  JSON.stringify({cell: out.laneCoversMachine, px: out.px && {coveredX: out.px.coveredX, coveredY: out.px.coveredY}}));
check.ok(new RegExp(`${stepCount} 道工序`).test(out.summary) &&
  new RegExp(`${poolCount} 个机台池`).test(out.summary) &&
  new RegExp(`${machines.length} 台绑定机台`).test(out.summary),
  "摘要里的工序/池/机台数与契约一致", out.summary);
check.ok(errors.length === 0, "页面无 pageerror / console error", errors.slice(0, 2).join(" | "));

check.note(`泳道带 ${JSON.stringify(out.px.lane)} / 机台 ${JSON.stringify(out.px.machine)}（整幅截图：${shot}）`);
check.note(`节距 ${LANE_H}、列宽 ${COL}（来自 ${source}）；机台列落在 x=${out.machineRect.x}`);

fs.writeFileSync(path.join(outDir, "m1-machine.json"), JSON.stringify({out, laneH: LANE_H, col: COL}, null, 2));
await finish(browser, check);
