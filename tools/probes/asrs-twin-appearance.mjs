/* 立库外观 / 新建库预览 的交互探针（2026-11-12，配套契约 v1.12）
   ============================================================================
   ## 它验什么（都是 check.sh 看不到的）

   `tools/check.sh` 只能证明"代码里有这个调用的字样"。这一支要证明**真的生效**：

     ① 场景画布工具栏有「新建立库」，点一次就能填参数（不是"藏在新建场景里再找一次"）
     ② 建完库，右栏出现实时摘要（已建 0 / 应建 N + 差异），不是一片空白
     ③ 改横梁色后，`/canvas-style/` 的 `source` 从 null/scene 变成 `rack`
        —— 这条是 v1.12 的核心承诺：外观不再需要发布整场景
     ④ 两个仓库视图的 `?preview=1` 横幅带数字，且 3D 页预览态禁用「编辑参数」

   ## 判据为什么是"接口返回值"而不是"看起来变色了"

   颜色对不对要读 WebGL 像素，而像素受光照/主题影响（见 docs/rack-slot-color-spec.md
   的 LIGHT_CAL 一节）。这里要证的是**接线通了**，不是"这个橙色好不好看"：
   `canvas_style.source === 'rack'` 且颜色等于刚设的值，就说明画布 → 库 → 两页这条路通了。
   像素级校对归 rack-slot-color-spec 那套，不在这里重复。

   ## 别在 8000 上跑

   会新建一座库、往库里写外观。8000 是用户日常实例。用 run.sh 自己起 8800+，
   或指一个明确隔离的实例（本轮用的是 tmp/probe_db.sqlite3 上的 8811）。
   ============================================================================ */
import {loadPlaywright, parseArgs, newContext, login, makeChecker} from "./lib.mjs";

const args = parseArgs();
const check = makeChecker();
/* 编码带时间戳后缀：探针每跑一次都会新建一座库，固定编码会在第二次 409
   （库身份唯一）。16 字符上限：rack_prb_ + 5 位 = 14。 */
const RACK_CODE = process.argv.includes("--rack-code")
  ? process.argv[process.argv.indexOf("--rack-code") + 1]
  : "rack_prb_" + Date.now().toString(36).slice(-5);

const {chromium} = await loadPlaywright();
const browser = await chromium.launch();
const ctx = await newContext(browser, args, {width: 1600, height: 1000});
const page = await ctx.newPage();

try {
  await login(page, args);

  /* ---------- ① 进入场景画布 ---------- */
  await page.goto(args.baseUrl + "/app/#twin_assets", {waitUntil: "networkidle"});
  await page.waitForSelector("#sceneEditor:not([hidden])", {timeout: 20000});
  check.ok(await page.locator("#seNewRackQuick").isVisible(),
    "工具栏「新建立库」可见（不必先进新建场景再展开）");

  await page.screenshot({path: args.out + "/asrs-1-canvas.png"});

  /* ---------- ② 点它 → 参数面板直接打开 ---------- */
  await page.click("#seNewRackQuick");
  await page.waitForSelector("#seFactoryDialog[open]", {timeout: 10000});
  check.ok(await page.locator("#seWarehouseSetup").isVisible(), "点一次就露出立库参数区");
  check.ok(await page.locator("#seNewRackDetails").evaluate((el) => el.open),
    "新建立库 details 自动展开");
  const focused = await page.evaluate(() => document.activeElement && document.activeElement.id);
  check.ok(focused === "seNewRackName", "焦点落在「立库名称」", focused);

  const typeOptions = await page.locator("#seNewRackKind option").count();
  check.ok(typeOptions > 1, "立库类型下拉已加载（>1 个选项）", typeOptions);

  /* ---------- ③ 建一座库 ---------- */
  await page.fill("#seNewRackName", "探针测试库");
  await page.fill("#seNewRackCode", RACK_CODE);
  await page.fill("#seNewRackZone", "P");
  await page.selectOption("#seNewRackKind", {index: 1});
  await page.fill("#seNewRackCols", "6");
  await page.selectOption("#seNewRackRows", {label: "2"});
  await page.fill("#seNewRackLevels", "3");
  await page.selectOption("#seNewRackDepths", {label: "1"});
  await page.fill("#seNewRackAisles", "1");
  await page.fill("#seNewRackW", "9");
  await page.fill("#seNewRackD", "4");
  await page.fill("#seNewRackH", "12");
  await page.fill("#seNewRackDepthMm", "2400");
  await page.fill("#seNewRackAisleWidthMm", "1500");
  await page.click("#seNewRackCreate");

  /* 建库会：POST → newScene → add('asrs') → 载入参数 → 保存草稿，链路有几秒 */
  await page.waitForSelector("#seAsrsLive:not([hidden])", {timeout: 60000});
  const liveText = (await page.locator("#seAsrsLiveText").textContent() || "").trim();
  check.ok(/已建\s*0\s*\/\s*应建\s*36/.test(liveText),
    "右栏实时摘要：已建 0 / 应建 36（6×2×1×3）", liveText);
  check.ok(/差异\s*\+36/.test(liveText), "摘要写明差异 +36（不让人以为库坏了）", liveText);
  check.ok(await page.locator("#seAsrsGridLink").getAttribute("href") !== null,
    "摘要带「库位网格 →」跳转");
  check.ok(((await page.locator("#seAsrs3dLink").getAttribute("href")) || "").includes("preview=1"),
    "摘要带「立库 3D →」跳转且是预览态");

  await page.screenshot({path: args.out + "/asrs-2-created.png"});

  /* ---------- ④ 改横梁色 → 库级外观 ---------- */
  await page.evaluate(() => {
    const el = document.getElementById("seAsrsBeamColor");
    el.value = "#ff8800";
    el.dispatchEvent(new Event("change", {bubbles: true}));
  });
  /* 等外观落地：轮询 canvas-style，最多 10 秒（比 sleep 固定 3 秒更可靠） */
  let style = null;
  for (let i = 0; i < 20; i += 1) {
    const resp = await page.request.get(
      args.baseUrl + "/api/v1/wms/asrs/canvas-style/?library=" + RACK_CODE);
    if (resp.ok()) {
      const body = await resp.json();
      if (body.canvas_style && body.canvas_style.source === "rack") { style = body.canvas_style; break; }
    }
    await page.waitForTimeout(500);
  }
  check.ok(!!style, "改横梁色后 canvas_style.source 变成 rack（不再依赖发布）");
  if (style) {
    check.ok(String(style.beam_color).toLowerCase() === "#ff8800",
      "库级外观记住了刚设的颜色", style.beam_color);
    check.ok(style.version_id === null && style.version_no === null,
      "库级路径下没有场景版本号（前端不该显示来自 v3）",
      JSON.stringify([style.version_id, style.version_no]));
    check.ok(style.structure_mismatch === false,
      "刚配的外观与当前几何一致（不误报结构不一致）");
  }

  /* ---------- ⑤ 两个预览出口 ---------- */
  await page.goto(args.baseUrl + "/app/wms-grid/?library=" + RACK_CODE + "&preview=1",
    {waitUntil: "networkidle"});
  await page.waitForSelector("#wgPreviewBar:not([hidden])", {timeout: 20000});
  const wgBar = (await page.locator("#wgPreviewBar").textContent() || "").trim();
  check.ok(/已建\s*0\s*\/\s*应建\s*36/.test(wgBar), "2D 预览横幅带 已建 0 / 应建 36", wgBar);
  check.ok(/只读/.test(wgBar), "2D 横幅写明只读（改参数回画布）", wgBar);
  const wgStat = (await page.locator("#wgStat").textContent() || "");
  check.ok(/外观：库配置/.test(wgStat), "2D 统计条显示外观来源=库配置", wgStat);
  await page.screenshot({path: args.out + "/asrs-3-grid-preview.png"});

  await page.goto(args.baseUrl + "/app/asrs-3d/?library=" + RACK_CODE + "&preview=1",
    {waitUntil: "networkidle"});
  await page.waitForSelector("#a3PreviewBar:not([hidden])", {timeout: 20000});
  const a3Bar = (await page.locator("#a3PreviewBar").textContent() || "").trim();
  check.ok(/已建\s*0\s*\/\s*应建\s*36/.test(a3Bar), "3D 预览横幅带同一组数字", a3Bar);
  check.ok(await page.locator("#a3Edit").isDisabled(),
    "3D 预览态禁用「编辑参数」（入口只在画布一处）");
  const a3Stat = (await page.locator("#a3Stat").textContent() || "");
  check.ok(/外观：库配置/.test(a3Stat), "3D 统计条显示外观来源=库配置", a3Stat);
  await page.screenshot({path: args.out + "/asrs-4-3d-preview.png"});

  /* ---------- ⑥ 非预览态不显示横幅（防止"横幅常驻"变成噪音） ---------- */
  await page.goto(args.baseUrl + "/app/wms-grid/?library=" + RACK_CODE,
    {waitUntil: "networkidle"});
  await page.waitForTimeout(800);
  check.ok(await page.locator("#wgPreviewBar").isHidden(),
    "不带 ?preview=1 时横幅隐藏");

  /* ---------- ⑦ 新增仓库（以当前库为模板） ----------
     用户要求：两页各有一个「新增仓库」，在弹出的参数里调模板 → 确认后按新参数生成。
     判据分三段：模板预填对、库身份必须换新的、生成后**视线切到新库**。 */
  const NEW_CODE = "rack_new_" + Date.now().toString(36).slice(-5);
  await page.click('[data-testid="wg-add-rack"]');
  await page.waitForSelector(".arf[open]", {timeout: 10000});
  const prefillName = await page.locator("#arfName").inputValue();
  check.ok(prefillName.length > 0, "新增仓库：名称按模板预填", prefillName);
  check.ok((await page.locator("#arfLibrary").inputValue()) === "",
    "新增仓库：库身份留空（必须换新的，不能与已有库撞）");
  check.ok((await page.locator("#arfLibrary").isEditable()),
    "新增仓库：库身份可编辑（编辑模板时才是只读）");

  await page.fill("#arfName", "探针新库");
  await page.fill("#arfLibrary", NEW_CODE);
  await page.fill("#arfZone", "N");
  await page.fill("#arfShort", "N");
  /* 改一个几何参数：证明"模板可改"，且新库格口数跟着变（7×2×1×3 = 42） */
  await page.fill("#arfCols", "7");
  await page.click("#arfSave");
  await page.waitForURL(new RegExp("library=" + NEW_CODE), {timeout: 30000});
  check.ok(true, "新增仓库：确认后跳到新库（不是留在模板库上）");
  await page.waitForSelector("#wgStat", {timeout: 20000});
  await page.waitForTimeout(600);
  const newStat = (await page.locator("#wgStat").textContent() || "");
  check.ok(/共\s*42\s*格/.test(newStat), "新库按改过的列数生成（7×2×1×3=42 格）", newStat);

  /* ---------- ⑧ 编辑模板：库区划分 ---------- */
  await page.click('[data-testid="wg-edit-rack"]');
  await page.waitForSelector(".arf[open]", {timeout: 10000});
  check.ok(await page.locator("#arfLibrary").evaluate((el) => el.readOnly),
    "编辑模板：库身份只读（改它会让已建库位失去归属）");
  await page.click("#arfZoneAdd");
  const zoneRow = page.locator(".arf-zone").last();
  await zoneRow.locator('input[data-k="name"]').fill("甲区");
  await zoneRow.locator('input[data-k="from_col"]').fill("1");
  await zoneRow.locator('input[data-k="to_col"]').fill("7");
  await page.click("#arfSave");
  /* 对话框是 close() 不是移除 → 只能等 [open] 消失（等 detached 会一直等到超时） */
  await page.waitForFunction(() => !document.querySelector(".arf[open]"), {timeout: 20000});
  await page.waitForTimeout(1200);
  /* 分区文字在**每个层块的头部**（`.wg-block-stat`），不是页头那条 #wgStat。
     第一版断言读错了目标，于是"没分区"与"读错选择器"看起来一模一样 ——
     这正是探针最容易骗自己的地方：断言要对着**改动落点**写。 */
  const zoneStat = (await page.locator(".wg-block-stat").first().textContent() || "");
  check.ok(/分区\s*甲区\s*1–7\s*列/.test(zoneStat),
    "2D：层块头部出现库区（甲区 1–7 列）", zoneStat);
  await page.screenshot({path: args.out + "/asrs-5-zone-2d.png"});

  /* ---------- ⑨ 3D 页：同一座库、同一套按钮与库区 ---------- */
  await page.goto(args.baseUrl + "/app/asrs-3d/?library=" + NEW_CODE, {waitUntil: "networkidle"});
  await page.waitForSelector("#a3Canvas", {timeout: 20000});
  await page.waitForTimeout(1500);
  check.ok(await page.locator('[data-testid="a3-add"]').isVisible(),
    "3D 页：有「新增仓库」（与 2D 页同一入口语义）");
  check.ok(await page.locator('[data-testid="a3-tpl"]').isVisible(),
    "3D 页：有「模板属性」（与 2D 页「编辑模板」同一张表单）");
  check.ok(await page.locator('[data-testid="a3-edit"]').isVisible(),
    "3D 页：原「编辑参数」保留（几何 + 应用到库位）");
  /* 探针出口是 window.__asrs3d（内核不碰 window，由 asrs_3d.js 挂） */
  const bandCount = await page.evaluate(() => {
    const probe = window.__asrs3d;
    return probe && probe.zoneBands != null ? probe.zoneBands : -1;
  });
  check.ok(bandCount === 1, "3D：库区地面带建了 1 段（甲区 1–7 列）", String(bandCount));
  await page.screenshot({path: args.out + "/asrs-6-zone-3d.png"});
} finally {
  const code = check.summary();
  await browser.close();
  process.exit(code);
}
