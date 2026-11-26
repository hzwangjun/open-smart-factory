/* =====================================================================
   泳道带几何 A/B/C 对照 —— 节距 / 池列位 / 中缝切分（真库夹具 + 真浏览器）
   ---------------------------------------------------------------------
   迁自 tmp/m1-pool-probe.js（逻辑未改），补了三件事：① 参数化 ② PASS/FAIL
   ③ 常量不再抄第二份（节距从 mdm/views.py 读，pad 从 scene_process.js 读）。

   它守的不变量（每条都能变红）：
     I1 相邻两条带**相切**：y1(i) == y0(i+1)，既不叠也不留缝
     I2 相切位置落在两个内容区间的**中线**上（两边留白相等）
     I3 内容不越界：任何泳道的内容底边不得越过自己的带底
     I4 「中缝切分」是否触发，只由几何决定：(内容高 + 2×pad) > 节距
     I5 池节点 x 跟**本泳道首列**走（x == lane.rank × 列宽），不是固定 0
     I6 泳道带 x0/x1 只由本道元素的**实际 x** 推导（池不许把带子拉到左边留白）
     I7 前端渲染不改坐标：cell 的位置 == 契约里的 x/y

   为什么这三档而不是只跑一档：单看"当前值"通过说明不了任何事 ——
   140 那档是**负对照**（必须复现"池底越过带底"），200 那档是**正对照**
   （节距够大时切分必须不跑，否则"切分是条件性活代码"这个结论就是假的）。
   探针一旦只剩下"什么都能过"，它就不再是探针。

   跑法：node tools/probes/m1-pool.mjs [--payload <夹具>] [--out <目录>]
        （离线跑：所有请求由 page.route 兜底，/static 直接读磁盘，不需要服务）
   ===================================================================== */
import fs from "node:fs";
import path from "node:path";
import {
  parseArgs, loadPlaywright, makeChecker, finish, ensureDir,
  readLayoutConstants, readText, readJson, ROOT, DEFAULT_OUT,
} from "./lib.mjs";

const args = parseArgs();
const outDir = ensureDir(args.out || DEFAULT_OUT);
const check = makeChecker();

/* ---------------- 常量：唯一来源，不在探针里抄第二份 ---------------- */
const {W, GAP, LANE_H, POOL_DY, POOL_H, source} = readLayoutConstants(args.laneH);
const COL = W + GAP;
const REAL = readJson(args.payload);

/* pad 与 列宽 都从源码里读：抄一份 pad 的后果比抄节距更隐蔽 ——
   抄成 12 而源码改成 8，探针会一直算出"应该切分"，而实际已经不切了。 */
const sceneSrc = readText("static/js/scene_process.js");
const padMatch = /LANE_PAD_X\s*=\s*(\d+)\s*,\s*LANE_PAD_Y\s*=\s*(\d+)/.exec(sceneSrc);
if (!padMatch) {
  console.error("⛔ 读不到 scene_process.js 的 LANE_PAD_X / LANE_PAD_Y —— 那行被改写过了，先修这里。");
  process.exit(2);
}
const PAD_X = Number(padMatch[1]);
const PAD_Y = Number(padMatch[2]);
/* 竖排车间名那一栏的宽度。泳道 cell 的 x = band.x0 − 这个宽度（见 scene_process.js
   `x: band.x0 - LANE_LABEL_W`）—— 量"带子有没有被池拉到左边"必须把这栏算进去，
   否则读数是恒定 40，看着像"永远不对"，其实是自己的算式少了一项。 */
const labelMatch = /LANE_LABEL_W\s*=\s*(\d+)/.exec(sceneSrc);
if (!labelMatch) {
  console.error("⛔ 读不到 scene_process.js 的 LANE_LABEL_W —— 那行被改写过了，先修这里。");
  process.exit(2);
}
const LABEL_W = Number(labelMatch[1]);
const LEFT_INSET = PAD_X + LABEL_W;

/* 历史值：140 是 LANE_H 修成 152 之前的值，**故意**留着当负对照，不是过期残留。 */
const PITCH_LEGACY = 140;
const CONTENT_H = POOL_DY + POOL_H;                       // 带池泳道的内容高（144）
/* 让切分**必然**不触发的节距：内容 + 2×pad 之上再留 32 的呼吸。
   不写死 200：改 POOL_H/pad 之后 200 可能已经不够，那时这条正对照会静默失效。 */
const PITCH_NOOVERLAP = CONTENT_H + PAD_Y * 2 + 32;

/** 按给定节距重排一份 payload：泳道 i 的 y = i*PITCH，池 y = i*PITCH + POOL_DY。
 *  poolX === "zero" 用来复刻 773624c 之前"池固定在最左列"的状态。 */
function withPitch(src, pitch, poolX) {
  const out = JSON.parse(JSON.stringify(src));
  const laneIndex = new Map(out.lanes.map((lane, i) => [lane.workshop || "", i]));
  const laneOfStep = new Map();
  out.lanes.forEach((lane) => (lane.step_ids || []).forEach((id) => laneOfStep.set(id, lane.workshop || "")));
  out.nodes.forEach((n) => {
    if (n.type === "step") {
      n.y = (laneIndex.get(laneOfStep.get(n.id)) || 0) * pitch;
    } else if (n.type === "machine_pool" || n.type === "machine") {
      n.y = (laneIndex.get(n.workshop || "") || 0) * pitch + POOL_DY;
      if (n.type === "machine_pool" && poolX === "zero") n.x = 0;
    }
  });
  return out;
}

const VARIANTS = [
  ["legacy", withPitch(REAL, PITCH_LEGACY, "zero"), PITCH_LEGACY, "负对照：池固定 x=0 + 节距 140"],
  ["current", withPitch(REAL, LANE_H), LANE_H, "当前：" + source + " 的 LANE_H"],
  ["nooverlap", withPitch(REAL, PITCH_NOOVERLAP), PITCH_NOOVERLAP, "正对照：节距足够，切分不该跑"],
];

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
const measured = {};

for (const [label, diagram, pitch, why] of VARIANTS) {
  const page = await browser.newPage({viewport: {width: 700, height: 700}});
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
        body: JSON.stringify({results: [{id: 9, code: diagram.diagram_id, chain_ok: true}], next: null})});
    }
    if (u.pathname === "/api/v1/mdm/routes/9/config-graph/") {
      return route.fulfill({status: 200, contentType: "application/json", body: JSON.stringify({data: diagram})});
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
  /* cell 存在 ≠ DOM 已渲染（上一轮被这个假 null 骗过一轮） */
  await page.waitForFunction(() => {
    const api = window.__api;
    return document.querySelectorAll('.x6-node').length >= api.graph.getNodes().length;
  }, null, {timeout: 30000});

  measured[label] = await page.evaluate(({PAD_Y, COL}) => {
    const api = window.__api;
    const cellOf = (id) => api.graph.getCellById(id);
    const rectOf = (el) => {
      const b = el.getBoundingClientRect();
      return {y: Math.round(b.y), bottom: Math.round(b.y + b.height), h: Math.round(b.height)};
    };
    const lanes = api.diagram.lanes.map((lane) => {
      const band = cellOf('lane:' + (lane.workshop || 'none'));
      const bp = band.getPosition(), bs = band.getSize();
      const y0 = Math.round(bp.y), y1 = Math.round(bp.y + bs.height);
      const x0 = Math.round(bp.x), x1 = Math.round(bp.x + bs.width);
      const stepNodes = (lane.step_ids || [])
        .map((id) => api.diagram.nodes.find((n) => n.id === id)).filter(Boolean);
      const stepCells = (lane.step_ids || []).map(cellOf).filter(Boolean);
      const pool = api.diagram.nodes.find(
        (n) => n.type === 'machine_pool' && (n.workshop || '') === (lane.workshop || ''));
      const contentTop = Math.min(...stepNodes.map((n) => n.y), pool ? pool.y : Infinity);
      const contentBottom = Math.max(...stepNodes.map((n) => n.y + n.h), pool ? pool.y + pool.h : -Infinity);
      const rawY0 = contentTop - PAD_Y, rawY1 = contentBottom + PAD_Y;   // 未切分时的上下沿
      /* 本道元素的**实际** x 范围：带子的 x0/x1 只许由它推导（I6） */
      const allNodes = stepNodes.concat(pool ? [pool] : []);
      const minX = Math.min(...allNodes.map((n) => n.x));
      const maxRight = Math.max(...allNodes.map((n) => n.x + (n.w || 200)));
      const bandEl = document.querySelector(
        '.x6-node[data-cell-id="lane:' + (lane.workshop || 'none') + '"] .proc-lane-body');
      const poolEl = pool ? document.querySelector('.x6-node[data-cell-id="' + pool.id + '"]') : null;
      const bandBox = bandEl ? rectOf(bandEl) : null;
      const poolBox = poolEl ? rectOf(poolEl) : null;
      /* 渲染是否忠实于契约（I7）：抽一道工序 + 池，比 cell 位置与契约坐标 */
      const probeStep = stepNodes[0];
      const stepCell = probeStep ? cellOf(probeStep.id) : null;
      return {
        workshop: lane.workshop,
        laneRank: lane.rank,
        contentTop, contentBottom,
        contentH: contentBottom - contentTop,
        band: {y0, y1, x0, x1, h: Math.round(bs.height)},
        raw: {y0: rawY0, y1: rawY1},
        seamCut: (y0 !== rawY0) || (y1 !== rawY1),
        padTop: contentTop - y0,
        padBottom: y1 - contentBottom,
        /* 池底 → 带子底沿。切分跑不跑，这个数最敏感 */
        poolBottomToBandBottom: y1 - contentBottom,
        /* 池子左侧空白：池固定 x=0 时会变成几百 px 的"缺失感"（I6 的负对照）。
           minX 是本道元素的真实最小 x，bandX0 是泳道 cell 的左边界。 */
        minX,
        maxRight,
        bandX0: x0,
        leftBlank: minX - x0,
        pxGap: bandBox && poolBox ? bandBox.bottom - poolBox.bottom : null,
        poolX: pool ? pool.x : null,
        contractPoolX: pool ? pool.x : null,
        stepRenderedX: stepCell ? Math.round(stepCell.getPosition().x) : null,
        stepContractX: probeStep ? probeStep.x : null,
        stepRenderedY: stepCell ? Math.round(stepCell.getPosition().y) : null,
        stepContractY: probeStep ? probeStep.y : null,
        poolRenderedY: pool ? Math.round(cellOf(pool.id).getPosition().y) : null,
      };
    });
    return {
      lanes,
      anySeamCut: lanes.some((l) => l.seamCut),
      cellCount: api.graph.getNodes().length,
      poolColumnOk: api.diagram.lanes.every((lane) => {
        const pool = api.diagram.nodes.find(
          (n) => n.type === 'machine_pool' && (n.workshop || '') === (lane.workshop || ''));
        return !pool || pool.x === lane.rank * COL;
      }),
    };
  }, {PAD_Y, COL});
  if (errors.length) measured[label].errors = errors;
  await page.close();
}

/* ================= 断言 ================= */
for (const [label, diagram, pitch, why] of VARIANTS) {
  const m = measured[label];
  console.log(`\n[${label}] 节距 ${pitch}（${why}）`);
  if (m.errors && m.errors.length) {
    check.ok(false, `${label}：页面无报错`, m.errors.slice(0, 2).join(" | "));
  }
  check.ok(m.cellCount === diagram.nodes.length + diagram.lanes.length,
    `${label}：图元数 = 节点 ${diagram.nodes.length} + 泳道 ${diagram.lanes.length}`,
    m.cellCount);
  m.lanes.forEach((l) => check.note(`${l.workshop || "(未分车间)"} 内容 ${l.contentTop}..${l.contentBottom}` +
    ` 带 ${l.band.y0}..${l.band.y1} 切分=${l.seamCut} pad ${l.padTop}/${l.padBottom}` +
    ` 池底→带底 ${l.poolBottomToBandBottom} 左侧空白 ${l.leftBlank}`));
}

/* ---- 按 I4：每道泳道"该不该切分"由几何算，不看眼前这一档通过与否 ---- */
const pitchOf = (label) => VARIANTS.find((v) => v[0] === label)[2];
for (const [label] of VARIANTS) {
  const pitch = pitchOf(label);
  const m = measured[label];
  const expectCutPerLane = m.lanes.map((l) => l.contentH + PAD_Y * 2 > pitch);
  check.ok(m.lanes.every((l, i) => l.seamCut === expectCutPerLane[i]),
    `${label}：切分触发与几何一致（内容高+2×pad > 节距 时才切）`,
    JSON.stringify(m.lanes.map((l, i) => [l.workshop, l.seamCut, expectCutPerLane[i], l.contentH + PAD_Y * 2, pitch])));
}

/* ---- current：I1 I2 I3 I5 I6 I7 ---- */
{
  const m = measured.current;
  const pitch = pitchOf("current");
  const lanes = m.lanes;
  console.log(`\n[current 不变量]`);
  let tangent = true, midOk = true, inside = true, gapDetail = [];
  for (let i = 1; i < lanes.length; i += 1) {
    const up = lanes[i - 1], down = lanes[i];
    const touching = up.band.y1 === down.band.y0;
    if (!touching) tangent = false;
    /* I2：相切点应在两个内容区间的中线上 —— 不是"每边固定 12"，那是未切分时的样子 */
    const upPad = up.band.y1 - up.contentBottom;
    const downPad = down.contentTop - down.band.y0;
    if (Math.abs(upPad - downPad) > 1) midOk = false;
    gapDetail.push(`${up.workshop}↓${down.workshop} y=${up.band.y1}/${down.band.y0} pad=${upPad}/${downPad}`);
  }
  lanes.forEach((l) => { if (l.padTop < 0 || l.padBottom < 0) inside = false; });
  check.ok(tangent, "相邻泳道带相切（y1(i) == y0(i+1)，不叠不留缝）", gapDetail.join(" ; "));
  check.ok(midOk, "相切点落在两个内容区间的中线（两侧留白相等，容差 1px）", gapDetail.join(" ; "));
  check.ok(inside, "内容不越界：每条带的上下沿都不穿过内容", JSON.stringify(lanes.map((l) => [l.workshop, l.padTop, l.padBottom])));
  check.ok(m.poolColumnOk, `池节点 x == 本泳道首列 rank × ${COL}（不是固定 0）`,
    JSON.stringify(lanes.map((l) => [l.workshop, l.poolX, l.laneRank])));
  check.ok(lanes.every((l) => l.bandX0 === l.minX - LEFT_INSET),
    `带子左边界 = 本道最小 x − (pad_x ${PAD_X} + 竖排标签栏 ${LABEL_W})（池不把带子往左拉出空白）`,
    JSON.stringify(lanes.map((l) => [l.workshop, l.bandX0, l.minX - LEFT_INSET])));
  check.ok(lanes.every((l) => l.stepRenderedX === l.stepContractX && l.stepRenderedY === l.stepContractY),
    "前端渲染不改工序坐标（cell 位置 == 契约 x/y）",
    JSON.stringify(lanes.map((l) => [l.workshop, l.stepRenderedX, l.stepContractX, l.stepRenderedY, l.stepContractY])));
  check.ok(lanes.every((l) => l.poolRenderedY === null || l.poolRenderedY === l.contentBottom - POOL_H),
    "池节点 y 也不被前端改（== 契约 y）",
    JSON.stringify(lanes.map((l) => [l.workshop, l.poolRenderedY, l.contentBottom - POOL_H])));
  check.ok(lanes.every((l) => l.poolBottomToBandBottom >= 0),
    "池底不越过带底（节距下溢的那个缺陷）",
    JSON.stringify(lanes.map((l) => [l.workshop, l.poolBottomToBandBottom])));
  check.note(`当前节距 ${pitch}，内容高 ${CONTENT_H}，切分阈值 ${CONTENT_H + PAD_Y * 2}：` +
    `152 < 168 → 切分仍是活代码（删它会叠色块）`);
}

/* ---- legacy：负对照必须复现两个历史缺陷，否则这个探针抓不住它们 ---- */
{
  const m = measured.legacy;
  const cur = measured.current;
  const byShop = (arr, w) => arr.find((l) => l.workshop === w);
  /* 非首列泳道才看得出"池固定在 0"：首列本来就该在 0。 */
  const late = m.lanes.filter((l) => (l.laneRank || 0) > 0).map((l) => l.workshop);
  const blankOf = (w) => {
    const leg = byShop(m.lanes, w), now = byShop(cur.lanes, w);
    return {workshop: w, legacyX0: leg.bandX0, currentX0: now.bandX0,
      blankPx: now.bandX0 - leg.bandX0};
  };
  const blanks = late.map(blankOf);
  check.ok(m.lanes.some((l) => l.poolBottomToBandBottom < 0),
    "负对照(节距 140)复现「内容越过带底」（不复现说明探针量错了对象）",
    JSON.stringify(m.lanes.map((l) => [l.workshop, l.poolBottomToBandBottom])));
  check.ok(late.length > 0 && blanks.every((b) => b.blankPx > 300),
    "负对照(池 x=0)复现「带子左半截空白」：非首列泳道的带子被往左拉了 300px 以上",
    JSON.stringify(blanks));
  check.ok(m.lanes.filter((l) => (l.laneRank || 0) > 0).every((l) => l.minX === 0),
    "负对照里非首列泳道的最小 x 确实是 0（池固定最左列）",
    JSON.stringify(late.map((w) => [w, byShop(m.lanes, w).minX])));
}

/* ---- nooverlap：正对照——节距够大时切分必须不跑，且留白回到满额 pad ---- */
{
  const m = measured.nooverlap;
  check.ok(m.anySeamCut === false, "正对照(节距足够)下切分不触发（证明它是条件性代码，不是死代码）", m.anySeamCut);
  check.ok(m.lanes.every((l) => l.padTop === PAD_Y && l.padBottom === PAD_Y),
    `正对照下上下留白都回到满额 ${PAD_Y}px`,
    JSON.stringify(m.lanes.map((l) => [l.workshop, l.padTop, l.padBottom])));
}

fs.writeFileSync(path.join(outDir, "m1-pool.json"), JSON.stringify({padX: PAD_X, padY: PAD_Y,
  laneH: LANE_H, constants: source, measured}, null, 2));
console.log(`\n读数已落盘：${path.join(outDir, "m1-pool.json")}`);
await finish(browser, check);
