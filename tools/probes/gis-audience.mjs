/* =====================================================================
   大屏 3D 场景：GIS 图层「显示图层」面板的 audience 判据 + rAF 闸门
   ---------------------------------------------------------------------
   迁自 tmp/gis_audience.js（逻辑未改），参数化 + PASS/FAIL。
   它守的是"两套图层判据不许串味"这件事：

     G1 「显示图层」面板按 **audience** 判定，不按 visible
        （visible=false + audience=true → 勾上；visible=true + audience=false → 不勾）
     G2 没有 audience 字段的老文档 → 沿用 visible（不把老文档全判成"不显示"）
     G3 拓扑打开期间，真有一个持续 rAF 循环（旋转动效）时，它被闸门**停住**：
        计数捕获一次后不再增长（逐帧循环是"跑完这帧再约下帧"，被收走就等在那里）
     G4 关掉再打开：循环又跑起来并再次被捕获（恢复时补跑成功，循环没死）

   前置：需要一个能加载的 .glb（用仓库的验收样本 BoxTextured.glb，
   它不进 git —— 缺了就 `python tools/fetch_sample_models.py` 重抓）。

   跑法：node tools/probes/gis-audience.mjs --base-url http://127.0.0.1:8801 --user U --pass P
   ===================================================================== */
import fs from "node:fs";
import path from "node:path";
import {
  parseArgs, needBaseUrl, loadPlaywright, makeChecker, finish, ensureDir,
  newContext, login, ROOT, DEFAULT_OUT,
} from "./lib.mjs";

const args = parseArgs();
const BASE = needBaseUrl(args, "gis-audience");
const outDir = ensureDir(args.out || DEFAULT_OUT);
const check = makeChecker();

const GLB_PATH = path.join(ROOT, "twin_samples", "clean", "BoxTextured.glb");
if (!fs.existsSync(GLB_PATH)) {
  console.error(
    "⛔ 缺夹具 twin_samples/clean/BoxTextured.glb（3D 场景加载不起来，面板不会渲染）。\n" +
    "   它会不进 git 是因为 52.7MB 二进制可重跑得到，不是因为它不重要。\n" +
    "   抓一次：python tools/fetch_sample_models.py");
  process.exit(2);
}
const GLB = fs.readFileSync(GLB_PATH);

const proc = { layers: [{ id: "L1", name: "主", visible: true, audience: true }], elements: { nodes: [], edges: [] } };
const SCENE = {
  data: {
    version: {
      id: 991, version_no: "V", asset_name: "audience 夹具", render_url: "/api/v1/twin/versions/991/render/", layout_revision: 1,
      components: [{ id: 1, parent_id: null, comp_id: "c1", name: "Box", path: "/0", node_index: 0, mesh_index: null, is_bindable: true, semantic_type_id: null, navigation: {}, detail_version_id: null }],
      map_images: [],
      scene_document: {
        nodes: [], process: proc,
        gis: { layers: [
          { id: "LA", name: "观众可见层", visible: false, locked: false, audience: true, opacity: 1 },
          { id: "LB", name: "内部层", visible: true, locked: false, audience: false, opacity: 1 },
          /* 老文档：没有 audience 字段（2026-10-29 之前发布的），必须沿用 visible */
          { id: "LC", name: "老图层(无audience)", visible: true, locked: false, opacity: 1 },
        ], basemaps: [] },
      },
    }, root_component_id: null,
  },
};
const RUNTIME = { data: { version: { id: 991 }, root_component_id: null, layout_revision: 1, components: [
  { id: 1, node_index: 0, instance_key: null, behaviors: [{ kind: "rotate", property: "speed", speed: 1 }],
    values: { speed: { value: 1, quality: "GOOD", unit: "rpm" } } },
] } };

const {chromium} = await loadPlaywright();
const browser = await chromium.launch();
const context = await newContext(browser, args);
const page = await context.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(e.message));
await page.route("**/api/v1/twin/screens/twin/", (r) => r.request().url().endsWith("/api/v1/twin/screens/twin/")
  ? r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(SCENE) }) : r.fallback());
await page.route("**/api/v1/twin/screens/twin/runtime/", (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(RUNTIME) }));
await page.route("**/api/v1/twin/versions/*/render/", (r) => r.fulfill({ status: 200, contentType: "model/gltf-binary", body: GLB }));

await login(page, args);
await page.goto(BASE + "/app/twin/", { waitUntil: "domcontentloaded" });
await page.waitForTimeout(4000);

console.log("\n[1] 「显示图层」面板：判据是 audience");
const panel = await page.evaluate(() => {
  const box = document.querySelector("#wsSceneTree .gis-display-layers");
  if (!box) return null;
  return [...box.querySelectorAll("label")].map((l) => ({ name: l.textContent.trim(), checked: l.querySelector("input").checked }));
});
check.note("面板：" + JSON.stringify(panel));
check.ok(!!panel, "「显示图层」面板已渲染（3D 场景加载成功）");
if (panel) {
  const byName = (n) => panel.find((p) => p.name === n);
  check.ok(byName("观众可见层") && byName("观众可见层").checked === true,
    "visible=false 但 audience=true → 勾选（判据是 audience，不是 visible）", JSON.stringify(byName("观众可见层")));
  check.ok(byName("内部层") && byName("内部层").checked === false,
    "visible=true 但 audience=false → 不勾选", JSON.stringify(byName("内部层")));
  check.ok(byName("老图层(无audience)") && byName("老图层(无audience)").checked === true,
    "没有 audience 字段的老文档 → 沿用 visible", JSON.stringify(byName("老图层(无audience)")));
  check.ok(panel.length === 3, "三个图层都在面板里（隐藏的不从清单里消失）", panel.length);
}

console.log("\n[2] rAF 闸门：持续性循环被停住，不是每帧堆积");
await page.click("#btnTopology");
await page.waitForTimeout(800);
const d1 = await page.evaluate(() => window.__twinTopoDebug());
await page.waitForTimeout(600);
const d2 = await page.evaluate(() => window.__twinTopoDebug());
check.note("暂停后：" + JSON.stringify({ suppressed: d1.suppressedFrames, queued: d1.queuedFrames })
  + "  →  600ms 后：" + JSON.stringify({ suppressed: d2.suppressedFrames, queued: d2.queuedFrames }));
/* 关键判据：**捕获了一次，然后不再增长**。
   逐帧循环是"跑完这一帧再约下一帧"，第一帧被闸门收走后它就永远等在那里，
   所以计数停在 1 —— 这正好证明它是被**停住**的，而不是还在排队堆积。 */
check.ok(d1.suppressedFrames >= 1,
  "旋转动效的逐帧循环在暂停瞬间被闸门捕获（证明确实有循环在跑）", d1.suppressedFrames);
check.ok(d2.suppressedFrames === d1.suppressedFrames && d2.queuedFrames === d1.queuedFrames,
  "600ms 内计数不再增长：循环已停住（不是每帧排队堆积）", JSON.stringify([d1, d2]));
await page.click("#btnTopology");
await page.waitForTimeout(700);
const s3 = await page.evaluate(() => window.__twinTopoDebug().suppressedFrames);
await page.click("#btnTopology");
await page.waitForTimeout(700);
const s4 = await page.evaluate(() => window.__twinTopoDebug().suppressedFrames);
check.ok(s4 > s3, "关掉再打开：循环又跑起来并再次被捕获（恢复时补跑成功、循环没死）", s3 + "->" + s4);
check.ok(errors.length === 0, "无 pageerror", errors.slice(0, 2).join(" | "));

await page.screenshot({ path: path.join(outDir, "gis-audience.png") });
fs.writeFileSync(path.join(outDir, "gis-audience.json"), JSON.stringify({panel, d1, d2, s3, s4, errors}, null, 2));
await finish(browser, check);
