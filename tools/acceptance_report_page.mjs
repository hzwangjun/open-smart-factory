/* ==========================================================================
   报表页验收 —— 真浏览器（138 条断言）
   --------------------------------------------------------------------------
   证据分级：全部 [可重放]（真后端、真下载、真 PUT、真 403）。每条断言都打印原始值，
   不写"应该没问题"。

   ## 它守什么（四组）
     A 导出 CSV       点按钮真的触发 download 事件；URL 带当前 days/stale_days/format=csv；
                      文件名来自后端 Content-Disposition；落盘文件有 UTF-8 BOM、CRLF、
                      四列表头「区块,指标,数值,单位」、数据行 ≥20；页脚声明的 N == 实际数据行数
                      （自适应：后端没声明 N 时只打 ⚠ 不判红，加了就自动变硬断言）。
     B 呆滞阈值       输入框初值/min/max 来自 GET settings（不写死）；本地校验拦
                      0/366/空/4.5/1e5/abc/3o 且**请求数 0**；PUT 45 → 200 → 就地重载且
                      **不带** stale_days → 响应 stale_days=45 且 KPI 口径文案跟着变
                      （这条"不带参数"是保存生效的自证链，别改成带参数）；
                      URL 覆盖 ?stale_days=90 时显示「本次生效 90 天（来自 URL 参数）」，
                      且导出钉住 90（不是全站默认值）。
     C 权限           guest（只读）/ zhuguan（非超管）PUT → 403：输入框+保存+± 全禁用，
                      文案复述后端 detail，且**不出现"已保存"**（不假装成功）。
     D 触摸热区       1366 下 13 个可点控件 getBoundingClientRect 均 ≥44×44（**实测值**，
                      不是 CSS 声明值）；1366/1920 均无横向滚动；1920 保持 32px（设计如此）；
                      步进只改值不发请求、边界禁用。

   ## 跑法
     BASE=http://127.0.0.1:8002 node tools/acceptance_report_page.mjs
     可选环境变量：REPORT_USER（默认 admin）、REPORT_PASS（默认 admin123）、OUT（默认 tmp/）

   ## 前置（缺一样就会有红，且红得合理）
     · 服务在跑，/app/report/ 能登录访问；
     · 库里有报表数据（仓储报表 30 天窗口有库存/流水；否则 KPI 全 0、导出数据行不足 20）；
     · 演示账号 guest / zhuguan（密码 demo1234）存在 —— C 组要用；`manage.py seed_demo` 会建；
     · ⚠ **本脚本会 PUT `stale_days`（45 / 40 / 30）**：开头复位 30、结尾复位 30。
       不要指向生产库；指向别人的演示库时先说一声。

   ## 依赖
     playwright。加载策略与 tools/probes 一致（先 ESM `import("playwright")`，再 CJS 向上解析），
     实测本机命中 `D:/claudecode/node_modules/playwright`。
     **刻意不引 tools/probes/lib.mjs**：那套带着探针的端口纪律与临时实例假设，而本脚本要的是
     "打真服务、用真库数据"，适配成本大于收益。
   输出：截图与下载的 CSV 落在 OUT（默认 tmp/，不进 git）。

   ## 为什么这活只能在浏览器里干
     下面每一条都是**行为**，不是文本。静态检查能证明"按钮存在"，但证明不了"点它真的会下载"、
     "403 之后真的没有假装成功"、"值到 365 时 +1 真的禁用"。
   ========================================================================== */
import fs from "node:fs";
import { createRequire } from "node:module";

/* playwright 三种加载方式依次试（装在哪因机器而异），与 tools/probes/lib.mjs 同一策略：
   ① ESM 直接解析（仓库根装了 node_modules 时）
   ② CJS 从本文件位置向上解析（本机命中 D:/claudecode/node_modules）
   ③ 都没有就给一条能照做的报错，而不是 "Cannot find module" */
async function loadPlaywright() {
  try {
    return await import("playwright");
  } catch (e) { /* 落到 CJS */ }
  try {
    return createRequire(import.meta.url)("playwright");
  } catch (e) { /* 落到报错 */ }
  throw new Error(
    "找不到 playwright。装法（三选一）：\n" +
    "  · 仓库根：npm i playwright && npx playwright install chromium\n" +
    "  · 复用机器上已有的：把它的父目录放进 NODE_PATH\n" +
    "  · 只装浏览器不装包是不行的，脚本要 playwright 的 API");
}
const { chromium } = await loadPlaywright();

const BASE = process.env.BASE || "http://127.0.0.1:8002";
const USER = process.env.REPORT_USER || "admin";
const PASS = process.env.REPORT_PASS || "admin123";
/* OUT 默认 tmp/：截图与下载的 CSV 属会话产物，不进 git（与探针一致的做法）。 */
const OUT = process.env.OUT || "tmp/";
let pass = 0;
let fail = 0;
const fails = [];

function eq(actual, expected, name) {
  const ok = JSON.stringify(actual) === JSON.stringify(expected);
  console.log((ok ? "  ✅ " : "  ❌ ") + name + " | 实际=" + JSON.stringify(actual) +
    (ok ? "" : " 期望=" + JSON.stringify(expected)));
  ok ? pass++ : (fail++, fails.push(name));
  return ok;
}
function ok(cond, name, detail) {
  console.log((cond ? "  ✅ " : "  ❌ ") + name + (detail === undefined ? "" : " | " + detail));
  cond ? pass++ : (fail++, fails.push(name));
  return cond;
}
function section(t) { console.log("\n──────── " + t + " ────────"); }

async function login(page, username, password) {
  await page.goto(BASE + "/login/", { waitUntil: "domcontentloaded" });
  await page.fill("#id_username", username);
  await page.fill("#id_password", password);
  await Promise.all([
    page.waitForNavigation({ waitUntil: "domcontentloaded" }).catch(() => {}),
    page.click("form button[type=submit], .lf-form button"),
  ]);
}

(async () => {
  const browser = await chromium.launch();

  /* ==================================================================
     一、admin：首屏 / 导出 / 合法与非法输入 / 保存 45
     ================================================================== */
  const ctx = await browser.newContext({ viewport: { width: 1366, height: 768 }, acceptDownloads: true });
  const page = await ctx.newPage();
  const reqLog = [];
  page.on("request", (r) => {
    const u = r.url();
    if (u.includes("/api/v1/reports/")) {
      reqLog.push({
        method: r.method(),
        path: u.replace(BASE, ""),
        body: r.postData() || null,
      });
    }
  });
  const respLog = [];
  page.on("response", (r) => {
    const u = r.url();
    if (u.includes("/api/v1/reports/")) respLog.push({ status: r.status(), path: u.replace(BASE, "") });
  });

  await login(page, USER, PASS);
  /* 把全站默认值复位成 30 再开始：这份脚本要能反复跑，
     不能依赖"上一次跑到哪一步"。复用的是页面自己的 PUT 路径，
     所以顺带证明了 PUT 能写（只不过这里不测它）。
     注意：这会把站点配置写进去（source 从 default 变 site），跑完在末尾复位。 */
  const reset0 = await page.evaluate(async () => {
    const meta = document.querySelector('meta[name="csrf-token"]');
    const r = await fetch("/api/v1/reports/settings/", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "X-CSRFToken": meta ? meta.content : "" },
      body: JSON.stringify({ stale_days: 30 }),
    });
    return { status: r.status, body: await r.text() };
  });
  console.log("  [前置] 复位全站默认值 30 →", JSON.stringify(reset0));
  const adminStorage = await ctx.storageState();

  await page.goto(BASE + "/app/report/?r=warehouse&days=30", { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);

  section("① 首屏：控件形态与文案（admin，无 URL 覆盖值）");
  const first = await page.evaluate(() => {
    const q = (id) => document.querySelector("#" + id);
    const r = (id) => { const e = q(id); if (!e) return null; const b = e.getBoundingClientRect(); return { x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.width), h: Math.round(b.height) }; };
    return {
      hint: q("rptStaleHint").textContent.trim(),
      hintTone: q("rptStaleHint").getAttribute("data-tone"),
      staleBoxHidden: q("rptStaleBox").hidden,
      inputValue: q("rptStaleInput").value,
      inputMin: q("rptStaleInput").min,
      inputMax: q("rptStaleInput").max,
      /* 触摸判据要的是"实际渲染尺寸"，不是 CSS 声明值 —— 所以量 getBoundingClientRect */
      inputType: q("rptStaleInput").type,
      inputMode: q("rptStaleInput").getAttribute("inputmode"),
      inputPattern: q("rptStaleInput").getAttribute("pattern"),
      inputBox: r("rptStaleInput"),
      steps: {
        rptStaleDec5: r("rptStaleDec5"),
        rptStaleDec1: r("rptStaleDec1"),
        rptStaleInc1: r("rptStaleInc1"),
        rptStaleInc5: r("rptStaleInc5"),
      },
      inputDisabled: q("rptStaleInput").disabled,
      saveDisabled: q("rptStaleSave").disabled,
      exportDisabled: q("rptExport").disabled,
      exportTitle: q("rptExport").getAttribute("title"),
      exportCap: q("rptExportCap").textContent,
      staleTag: document.querySelector(".rpt-stale-tag").textContent,
      geom: {
        seg: r("rptTools").y,
        refresh: r("rptRefresh"),
        exportBox: r("rptExport"),
        print: r("rptPrint"),
        staleBox: r("rptStaleBox"),
      },
      snapshot: window.MESReport.get(),
    };
  });
  console.log(JSON.stringify(first, null, 1));
  eq(first.inputValue, "30", "输入框初值来自 GET settings（当前 30）");
  eq(first.inputMin, "1", "输入框 min 来自接口下发");
  eq(first.inputMax, "365", "输入框 max 来自接口下发");
  eq(first.saveDisabled, false, "admin：保存按钮可用（模板里默认 disabled，JS 打开）");
  eq(first.exportDisabled, false, "有数据后导出按钮可用");
  eq(first.staleBoxHidden, false, "仓储报表：呆滞阈值设置块可见");
  eq(first.staleTag, "全站", "设置块带「全站」标记（与时间窗区分）");
  ok(first.exportTitle.indexOf("days=30") >= 0 && first.exportTitle.indexOf("stale_days=30") >= 0,
    "导出按钮 title 里带当前筛选条件", first.exportTitle);
  eq(first.exportCap, "导出的是当前筛选条件下的数据", "导出按钮旁小字存在");

  /* ---- 触摸屏判据（2026-10-29 第二轮，硬判据 44×44）---- */
  eq(first.inputType, "text", "输入框 type 不是 number（原生小箭头热区约 12px，不合格）");
  eq(first.inputMode, "numeric", "输入框 inputmode=numeric（触摸弹数字键盘）");
  eq(first.inputPattern, "[0-9]*", "输入框 pattern=[0-9]*");
  ok(first.inputBox.w >= 44 && first.inputBox.h >= 44,
    "输入框实测点击区 ≥44×44", first.inputBox.w + "×" + first.inputBox.h);
  for (const [id, box] of Object.entries(first.steps)) {
    ok(box.w >= 44 && box.h >= 44,
      "步进按钮 #" + id + " 实测 ≥44×44（getBoundingClientRect）", box.w + "×" + box.h);
  }
  /* 来源措辞用后端下发的 stale_days_source_label（site → "站点配置"），
     不写死"全站默认"：库里存着 30 与"没配过"是两种来源，得能分清。 */
  ok(first.hint.indexOf("本次生效 30 天（来自站点配置）") >= 0, "说明行给出生效值与来源（站点配置）", first.hint);
  eq(first.snapshot.staleSource, "site", "stale_days_source = site");
  eq(first.snapshot.staleSourceLabel, "站点配置", "stale_days_source_label 原样透传（前端不维护映射表）");
  eq(first.geom.seg, first.geom.refresh.y, "工具行顶部对齐：分段按钮 y == 刷新 y");
  eq(first.geom.refresh.y, first.geom.exportBox.y, "工具行顶部对齐：刷新 y == 导出块 y");
  eq(first.geom.print.y, first.geom.exportBox.y, "工具行顶部对齐：打印 y == 导出块 y");
  await page.screenshot({ path: OUT + "report_export_01_first.png" });
  await page.screenshot({ path: OUT + "report_touch_02_default.png",
    clip: { x: 0, y: 100, width: 1366, height: 130 } });

  section("①c 触摸语境：工具行所有可点控件 ≥44×44（1366）；1920 另测不溢出");
  const toolbar = await page.evaluate(() => {
    const list = Array.from(document.querySelectorAll("#rptTools button")).map((e) => {
      const r = e.getBoundingClientRect();
      return {
        id: e.id || e.textContent.trim().slice(0, 6),
        w: Math.round(r.width),
        h: Math.round(r.height),
      };
    });
    return {
      list,
      scrollW: document.documentElement.scrollWidth,
      docW: document.documentElement.clientWidth,
      toolsH: Math.round(document.querySelector("#rptTools").getBoundingClientRect().height),
    };
  });
  console.log("  工具行工具行高 =", toolbar.toolsH);
  console.log("  按钮实测 =", toolbar.list.map((x) => x.id + ":" + x.w + "x" + x.h).join("  "));
  eq(toolbar.list.length, 13, "工具行共 13 个按钮（2 报表 + 3 时间窗 + 4 步进 + 保存 + 刷新 + 导出 + 打印）");
  const tooSmall = toolbar.list.filter((x) => x.w < 44 || x.h < 44);
  eq(tooSmall, [], "1366 下所有按钮实测 ≥44×44（不是 CSS 声明值）");
  ok(toolbar.scrollW === toolbar.docW, "1366 无横向滚动",
    toolbar.scrollW + " == " + toolbar.docW);
  await page.screenshot({ path: OUT + "report_touch_06_toolbar_1366.png",
    clip: { x: 0, y: 100, width: 1366, height: 150 } });
  /* 1920（桌面鼠标档）：媒体查询 (max-width:1366px) 不触发，按钮回到 32px 是**设计如此**；
     这里只验"不许横向滚动"，不要求 44px。 */
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.waitForTimeout(400);
  const wide = await page.evaluate(() => ({
    scrollW: document.documentElement.scrollWidth,
    docW: document.documentElement.clientWidth,
    refreshH: Math.round(document.querySelector("#rptRefresh").getBoundingClientRect().height),
  }));
  console.log("  1920 =", JSON.stringify(wide));
  ok(wide.scrollW === wide.docW, "1920 无横向滚动", wide.scrollW + " == " + wide.docW);
  eq(wide.refreshH, 32, "1920（鼠标/宽屏）不触发 44px 媒体查询，刷新仍是 32px（设计如此）");
  await page.screenshot({ path: OUT + "report_touch_06_toolbar_1920.png",
    clip: { x: 0, y: 100, width: 1920, height: 150 } });
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.waitForTimeout(300);

  /* ================= 步进按钮：改值 ≠ 保存（本轮红线） ================= */
  section("①b 步进按钮：改值不写库 / 到边界禁用 / 夹取");
  reqLog.length = 0; respLog.length = 0;
  await page.click("#rptStaleInc1");
  await page.waitForTimeout(250);
  const afterInc = await page.evaluate(() => ({
    value: document.querySelector("#rptStaleInput").value,
    hint: document.querySelector("#rptStaleHint").textContent,
    unsavedShown: document.querySelector("#rptStaleHint").textContent.indexOf("尚未保存") >= 0,
  }));
  console.log("  点 +1 后 =", JSON.stringify(afterInc));
  eq(afterInc.value, "31", "点 +1 后输入框 30 → 31");
  eq(reqLog.length, 0, "点 +1 **没有**发出任何请求（PUT 计数 0）");
  eq(respLog.length, 0, "点 +1 没有任何报表/settings 响应");
  ok(afterInc.unsavedShown, "点 +1 后说明行转成「尚未保存」（不会让人以为已生效）");

  await page.click("#rptStaleInc5");
  await page.waitForTimeout(150);
  eq((await page.inputValue("#rptStaleInput")), "36", "再点 +5 → 36（累加而不是重置）");
  await page.click("#rptStaleDec5");
  await page.waitForTimeout(150);
  eq((await page.inputValue("#rptStaleInput")), "31", "点 −5 → 31");
  eq(reqLog.length, 0, "连点四个按钮后仍然 0 个请求");

  /* 边界：上界 365 → +1/+5 禁用；下界 1 → −1/−5 禁用 */
  await page.fill("#rptStaleInput", "364");
  await page.waitForTimeout(150);
  await page.click("#rptStaleInc1");
  await page.waitForTimeout(150);
  const atMax = await page.evaluate(() => {
    const s = (id) => document.querySelector("#" + id).disabled;
    return { value: document.querySelector("#rptStaleInput").value,
      inc1: s("rptStaleInc1"), inc5: s("rptStaleInc5"), dec1: s("rptStaleDec1") };
  });
  console.log("  364 点 +1 后 =", JSON.stringify(atMax));
  eq(atMax.value, "365", "364 +1 = 365");
  eq(atMax.inc1, true, "值到 365：+1 禁用");
  eq(atMax.inc5, true, "值到 365：+5 禁用");
  eq(atMax.dec1, false, "值到 365：−1 仍可用");
  await page.screenshot({ path: OUT + "report_touch_03_max_disabled.png",
    clip: { x: 0, y: 100, width: 1366, height: 130 } });

  await page.fill("#rptStaleInput", "2");
  await page.waitForTimeout(150);
  await page.click("#rptStaleDec1");
  await page.waitForTimeout(150);
  const atMin = await page.evaluate(() => {
    const s = (id) => document.querySelector("#" + id).disabled;
    return { value: document.querySelector("#rptStaleInput").value,
      dec1: s("rptStaleDec1"), dec5: s("rptStaleDec5"), inc1: s("rptStaleInc1") };
  });
  console.log("  2 点 −1 后 =", JSON.stringify(atMin));
  eq(atMin.value, "1", "2 −1 = 1");
  eq(atMin.dec1, true, "值到 1：−1 禁用");
  eq(atMin.dec5, true, "值到 1：−5 禁用");
  eq(atMin.inc1, false, "值到 1：+1 仍可用");
  await page.screenshot({ path: OUT + "report_touch_04_min_disabled.png",
    clip: { x: 0, y: 100, width: 1366, height: 130 } });

  /* 越界值也能靠 ± 救回来：0 是非法值，点 +1 → 1（不是拒绝、不是 0） */
  await page.fill("#rptStaleInput", "0");
  await page.waitForTimeout(150);
  const invalidBefore = await page.getAttribute("#rptStaleInput", "aria-invalid");
  await page.click("#rptStaleInc1");
  await page.waitForTimeout(150);
  const rescued = await page.evaluate(() => ({
    value: document.querySelector("#rptStaleInput").value,
    invalid: document.querySelector("#rptStaleInput").getAttribute("aria-invalid"),
  }));
  eq(invalidBefore, "true", "填 0 时 aria-invalid=true");
  eq(rescued.value, "1", "非法值 0 点 +1 → 夹到 1（不用先改对再步进）");
  eq(rescued.invalid, "false", "夹取后红框自动撤掉");
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForTimeout(1200);

  section("② 点「导出 CSV」：真下载 + 请求 URL 带筛选条件");
  reqLog.length = 0; respLog.length = 0;
  const [download] = await Promise.all([
    page.waitForEvent("download", { timeout: 8000 }),
    page.click("#rptExport"),
  ]);
  const csvPath = OUT + "rpt_downloaded.csv";
  await download.saveAs(csvPath);
  console.log("  download.suggestedFilename() =", download.suggestedFilename());
  console.log("  download.url() =", download.url().replace(BASE, ""));
  console.log("  请求日志 =", JSON.stringify(reqLog));
  console.log("  响应日志 =", JSON.stringify(respLog));
  const dlUrl = download.url();
  eq(dlUrl.replace(BASE, ""), "/api/v1/reports/warehouse/?days=30&stale_days=30&format=csv",
    "下载请求 URL 带 days + stale_days + format=csv");
  ok(/warehouse_report_\d{8}_\d{4}\.csv/.test(download.suggestedFilename()),
    "文件名来自后端 Content-Disposition（前端 download 属性为空值）", download.suggestedFilename());

  const buf = fs.readFileSync(csvPath);
  const csvText = buf.toString("utf8");
  eq([buf[0], buf[1], buf[2]], [0xef, 0xbb, 0xbf], "CSV 带 UTF-8 BOM");
  ok(csvText.indexOf("\r\n") > 0, "CSV 用 CRLF 换行");
  if (csvText.indexOf("共 30 天") >= 0) ok(true, "文件头写着当前窗口（共 30 天）");
  const csvLines = csvText.replace(/^\uFEFF/, "").split("\r\n").filter((l) => l && l[0] !== "#");
  const csvFoot = csvText.replace(/^\uFEFF/, "").split("\r\n").filter((l) => l && l[0] === "#");
  console.log("  数据行数（不含 # 注释） =", csvLines.length);
  console.log("  页脚 # 行数 =", csvFoot.length);
  eq(csvLines[0], "区块,指标,数值,单位", "表头是契约的四列");
  ok(csvLines.length > 20, "文件里确实有数据行", csvLines.length + " 行");
  /* team-lead 裁决的"假文件可发现"手段：文件自己声明数据行数，用户数一眼 Excel 行数就能对。
     后端还没加这一行时**不判红**（只打印"未声明"），加了之后这条断言自动生效 —— 
     免得为了这一行再约一次复验。声明值必须等于真实数据行数（不是另查一次 count）。 */
  const declared = csvFoot.map((l) => l.match(/共\s*(\d+)\s*行数据/)).find(Boolean);
  if (declared) {
    eq(Number(declared[1]), csvLines.length - 1,
      "页脚声明的 N == 实际数据行数（N 不含表头）");
  } else {
    console.log("  ⚠ 页脚尚未声明「本文件共 N 行数据」（等 be-report-export 加，加上后本行会自动变成断言）");
  }
  const toast = await page.evaluate(() => {
    const t = document.querySelector("#rptToast");
    return { text: t.textContent, tone: t.getAttribute("data-tone"), hidden: t.hidden };
  });
  console.log("  toast =", JSON.stringify(toast));
  ok(toast.text.indexOf("days=30") >= 0 && toast.text.indexOf("stale_days=30") >= 0,
    "导出后屏上写明实际条件", toast.text);
  eq(toast.tone, "ok", "成功提示用 ok 色调（不是告警色）");
  await page.screenshot({ path: OUT + "report_export_02_downloaded.png" });

  section("③ 非法值本地拦截：0 / 366 / 空 / 4.5 / 1e5 —— 一个请求都不许发");
  /* 说明：`<input type="number">` 在浏览器层就挡掉了字母（"45天" 根本敲不进去，
     用 page.fill 会被 Chrome 拒绝）。能真正进来的是这些：0、越界、空、小数（step=1 不拦输入）、
     以及科学计数法 1e5。所以这里就按"能进来的"测；正则 /^\d+$/ 负责兜最后两种。 */
  /* 说明：改成 type=text 之后，**字母真的能敲进去了**（number 类型浏览器会吞掉），
     所以 "abc" 这类现在必须由前端校验兜住 —— 这是本轮新增的输入面。 */
  for (const bad of ["0", "366", "", "4.5", "1e5", "abc", "3o"]) {
    reqLog.length = 0;
    await page.fill("#rptStaleInput", bad);
    await page.waitForTimeout(120);
    await page.click("#rptStaleSave");
    await page.waitForTimeout(350);
    const st = await page.evaluate(() => {
      const i = document.querySelector("#rptStaleInput");
      const h = document.querySelector("#rptStaleHint");
      return { invalid: i.getAttribute("aria-invalid"), hint: h.textContent, tone: h.getAttribute("data-tone") };
    });
    ok(reqLog.length === 0, "输入「" + bad + "」不发请求", "请求数=" + reqLog.length);
    eq(st.invalid, "true", "输入「" + bad + "」aria-invalid=true");
    eq(st.tone, "warn", "输入「" + bad + "」说明行为告警色");
    ok(st.hint.indexOf("1–365") >= 0 || st.hint.indexOf("1-365") >= 0,
      "输入「" + bad + "」提示里有范围 1–365", st.hint.slice(0, 90));
  }
  await page.screenshot({ path: OUT + "report_export_03_invalid.png" });

  section("④ 改 45 → 保存：抓 PUT 体/状态码 + 重载是否用新阈值");
  reqLog.length = 0; respLog.length = 0;
  await page.fill("#rptStaleInput", "45");
  await page.waitForTimeout(150);
  await page.click("#rptStaleSave");
  await page.waitForTimeout(2000);
  console.log("  请求日志 =", JSON.stringify(reqLog, null, 1));
  console.log("  响应日志 =", JSON.stringify(respLog, null, 1));
  const putReq = reqLog.find((r) => r.method === "PUT");
  const putResp = respLog.find((r) => r.path.indexOf("/settings/") >= 0);
  ok(!!putReq, "发出了 PUT /api/v1/reports/settings/");
  eq(putReq && putReq.body, '{"stale_days":45}', "PUT 请求体是非法值以外的合法值 45");
  eq(putResp && putResp.status, 200, "PUT 返回 200");
  const reloadGet = reqLog.filter((r) => r.method === "GET" && r.path.indexOf("/reports/warehouse/") >= 0);
  console.log("  重载请求 =", JSON.stringify(reloadGet));
  ok(reloadGet.length >= 1, "保存后自动重载报表（不整页刷新）");
  ok(reloadGet.every((r) => r.path.indexOf("stale_days=") < 0),
    "重载请求**不带** stale_days（让后端用新默认值，才能真正证明保存生效）",
    reloadGet.map((r) => r.path).join(" | "));
  const afterSave = await page.evaluate(() => ({
    hint: document.querySelector("#rptStaleHint").textContent,
    tone: document.querySelector("#rptStaleHint").getAttribute("data-tone"),
    inputValue: document.querySelector("#rptStaleInput").value,
    exportTitle: document.querySelector("#rptExport").getAttribute("title"),
    snapshot: window.MESReport.get(),
    staleKpi: Array.from(document.querySelectorAll(".rpt-kpi")).map((k) => k.textContent.replace(/\s+/g, " ").slice(0, 40)).find((t) => t.indexOf("呆滞") >= 0),
  }));
  console.log("  保存后 =", JSON.stringify(afterSave, null, 1));
  ok(afterSave.hint.indexOf("已保存，呆滞阈值改为 45 天") >= 0, "成功提示带数字「改为 45 天」", afterSave.hint.slice(0, 80));
  ok(afterSave.hint.indexOf("全站默认值") >= 0 && afterSave.hint.indexOf("?stale_days=45") >= 0,
    "成功提示说明「这是全站默认值 + 可用 URL 参数覆盖」");
  eq(afterSave.tone, "ok", "成功态用 ok 色调");
  eq(afterSave.snapshot.staleSaved, 45, "本地记录的全站默认值 = 45");
  eq(afterSave.snapshot.staleEffective, 45, "重载响应里生效值 = 45（round-trip 自证）");
  ok(afterSave.exportTitle.indexOf("stale_days=45") >= 0, "导出条件跟着变成 45", afterSave.exportTitle);
  await page.screenshot({ path: OUT + "report_export_04_saved45.png" });

  section("⑤ URL 覆盖值优先：?stale_days=90 → 必须说清「本次生效 90（来自 URL）」");
  await page.goto(BASE + "/app/report/?r=warehouse&days=30&stale_days=90", { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);
  const ovr = await page.evaluate(() => ({
    hint: document.querySelector("#rptStaleHint").textContent,
    inputValue: document.querySelector("#rptStaleInput").value,
    url: location.href,
    snapshot: window.MESReport.get(),
  }));
  console.log("  覆盖值生效 =", JSON.stringify(ovr, null, 1));
  ok(ovr.hint.indexOf("本次生效 90 天（来自 URL 参数）") >= 0, "说明行：本次生效 90 天（来自 URL 参数，用后端 stale_days_source_label）", ovr.hint);
  ok(ovr.hint.indexOf("全站默认 45 天") >= 0, "说明行同时给出全站默认 45 天（不含糊）");
  eq(ovr.inputValue, "45", "输入框显示的是全站默认值 45，不是覆盖值 90");
  eq(ovr.snapshot.staleOverride, 90, "快照里覆盖值 = 90");
  eq(ovr.snapshot.staleEffective, 90, "快照里生效值 = 90");
  eq(ovr.snapshot.staleSource, "query", "后端下发的 stale_days_source = query");
  // 导出必须钉住 90，而不是全站默认 45
  reqLog.length = 0;
  const [download2] = await Promise.all([
    page.waitForEvent("download", { timeout: 8000 }),
    page.click("#rptExport"),
  ]);
  console.log("  覆盖值下导出 URL =", download2.url().replace(BASE, ""));
  eq(download2.url().replace(BASE, ""),
    "/api/v1/reports/warehouse/?days=30&stale_days=90&format=csv",
    "导出钉住生效值 90（不是全站默认 45）");
  await page.screenshot({ path: OUT + "report_export_05_url_override.png" });

  section("⑥ 切生产报表：设置块收起、导出按钮禁用并写明原因");
  await page.goto(BASE + "/app/report/?r=warehouse&days=30", { waitUntil: "networkidle" });
  await page.waitForTimeout(1200);
  await page.click('[data-rpt-code="production"]');
  await page.waitForTimeout(1500);
  const prod = await page.evaluate(() => ({
    staleBoxHidden: document.querySelector("#rptStaleBox").hidden,
    exportDisabled: document.querySelector("#rptExport").disabled,
    exportCap: document.querySelector("#rptExportCap").textContent,
    exportTitle: document.querySelector("#rptExport").getAttribute("title"),
    hint: document.querySelector("#rptStaleHint").textContent,
    url: location.href,
  }));
  console.log("  生产报表 =", JSON.stringify(prod, null, 1));
  eq(prod.staleBoxHidden, true, "生产报表：呆滞阈值设置块隐藏");
  eq(prod.exportDisabled, true, "生产报表：导出按钮禁用（不隐藏，说明为什么）");
  eq(prod.exportCap, "生产报表无 CSV 导出", "生产报表：按钮旁小字写明无导出");
  ok(prod.hint.indexOf("只适用于仓储报表") >= 0, "说明行改口说明只适用仓储", prod.hint);
  ok(prod.url.indexOf("stale_days") < 0, "切生产后地址栏不再留 stale_days", prod.url);
  await page.screenshot({ path: OUT + "report_export_06_production.png" });

  section("⑦ 打印：操作区与说明行都不上纸");
  await page.goto(BASE + "/app/report/?r=warehouse&days=30", { waitUntil: "networkidle" });
  await page.waitForTimeout(1200);
  await page.emulateMedia({ media: "print" });
  const pr = await page.evaluate(() => {
    const vis = (sel) => {
      const e = document.querySelector(sel);
      if (!e) return "missing";
      const cs = getComputedStyle(e);
      return cs.display === "none" ? "hidden" : cs.display;
    };
    return { tools: vis("#rptTools"), hint: vis("#rptStaleHint"), kpis: vis("#rptKpis") };
  });
  console.log("  打印态可见性 =", JSON.stringify(pr));
  eq(pr.tools, "hidden", "打印时操作区隐藏");
  eq(pr.hint, "hidden", "打印时呆滞阈值说明行隐藏");
  ok(pr.kpis !== "hidden" && pr.kpis !== "missing", "打印时 KPI 仍在", pr.kpis);
  await page.emulateMedia({ media: "screen" });
  await ctx.close();

  /* ==================================================================
     二、非管理员（guest 只读 / zhuguan 主管）：403 必须明确失败
     ================================================================== */
  for (const who of [["guest", "demo1234", "只读角色"], ["zhuguan", "demo1234", "主管（非超管）"]]) {
    section("⑧ 非管理员 " + who[0] + "（" + who[2] + "）：保存必须失败且说清原因");
    const ctx2 = await browser.newContext({ viewport: { width: 1366, height: 768 } });
    const p2 = await ctx2.newPage();
    const log2 = [];
    p2.on("response", (r) => {
      if (r.url().indexOf("/api/v1/reports/settings/") >= 0) log2.push({ status: r.status(), method: r.request().method() });
    });
    await login(p2, who[0], who[1]);
    await p2.goto(BASE + "/app/report/?r=warehouse&days=30", { waitUntil: "networkidle" });
    await p2.waitForTimeout(1500);
    await p2.fill("#rptStaleInput", "45");
    await p2.waitForTimeout(150);
    await p2.click("#rptStaleSave");
    await p2.waitForTimeout(1500);
    const st2 = await p2.evaluate(() => ({
      hint: document.querySelector("#rptStaleHint").textContent,
      tone: document.querySelector("#rptStaleHint").getAttribute("data-tone"),
      inputDisabled: document.querySelector("#rptStaleInput").disabled,
      saveDisabled: document.querySelector("#rptStaleSave").disabled,
      inputTitle: document.querySelector("#rptStaleInput").getAttribute("title"),
      snapshot: window.MESReport.get(),
    }));
    console.log("  settings 响应 =", JSON.stringify(log2));
    console.log("  界面 =", JSON.stringify(st2, null, 1));
    ok(log2.some((x) => x.status === 403), "PUT 收到 403");
    eq(st2.tone, "warn", "说明行转告警色");
    eq(st2.inputDisabled, true, "输入框禁用");
    eq(st2.saveDisabled, true, "保存按钮禁用");
    eq(st2.snapshot.staleLocked, true, "快照 staleLocked = true");
    ok(st2.hint.indexOf("全站默认值未变") >= 0, "明确说「全站默认值未变」（不假装成功）", st2.hint.slice(0, 100));
    ok(st2.hint.indexOf("?stale_days=") >= 0, "给出可用 URL 参数临时生效的替代路径");
    ok(st2.hint.indexOf("已保存") < 0, "没有出现「已保存」字样");
    ok(st2.inputTitle.indexOf("?stale_days=") >= 0, "禁用态 title 也说明了替代路径", st2.inputTitle);
    /* 403 之后 ± 也必须一起禁用：否则还能改数字、却永远保存不了，
       用户会反复点保存 → 反复 403，这比直接禁用更伤。 */
    const stepLocked = await p2.evaluate(() => ({
      inc1: document.querySelector("#rptStaleInc1").disabled,
      dec5: document.querySelector("#rptStaleDec5").disabled,
    }));
    console.log("  403 后 ± 按钮 =", JSON.stringify(stepLocked));
    eq(stepLocked.inc1, true, "403 后：+1 禁用");
    eq(stepLocked.dec5, true, "403 后：−5 禁用");
    await p2.screenshot({ path: OUT + "report_export_07_forbidden_" + who[0] + ".png" });
    await ctx2.close();
  }

  /* ==================================================================
     三、无 JS 兜底：按钮必须"看起来不可用"
     ================================================================== */
  section("⑨ 禁用 JavaScript：导出与保存按钮必须是灰的 + 有 title");
  /* 必须带上 admin 的登录态（storageState）：不带就是被重定向到 /login/，
     页面上根本没有报表节点，测出来是"missing"——那是脚本的错，不是页面的错。 */
  const ctx3 = await browser.newContext({
    viewport: { width: 1366, height: 768 },
    javaScriptEnabled: false,
    storageState: adminStorage,
  });
  const p3 = await ctx3.newPage();
  await p3.goto(BASE + "/app/report/?r=warehouse&days=30", { waitUntil: "domcontentloaded" });
  await p3.waitForTimeout(500);
  const nojs = await p3.evaluate(() => {
    const e = document.querySelector("#rptExport");
    const s = document.querySelector("#rptStaleSave");
    const h = document.querySelector("#rptStaleHint");
    const n = document.querySelector(".rpt-nojs");
    return {
      exportDisabled: e ? e.disabled : "missing",
      exportTitle: e ? e.getAttribute("title") : null,
      saveDisabled: s ? s.disabled : "missing",
      saveTitle: s ? s.getAttribute("title") : null,
      hint: h ? h.textContent.trim().slice(0, 120) : null,
      nojsHint: n ? n.textContent.trim().slice(0, 100) : null,
      inputValue: document.querySelector("#rptStaleInput") ? document.querySelector("#rptStaleInput").value : null,
    };
  });
  console.log("  无 JS 状态 =", JSON.stringify(nojs, null, 1));
  eq(nojs.exportDisabled, true, "无 JS：导出按钮 disabled");
  ok(!!nojs.exportTitle, "无 JS：导出按钮有 title 说明", nojs.exportTitle);
  eq(nojs.saveDisabled, true, "无 JS：保存按钮 disabled");
  ok(!!nojs.saveTitle, "无 JS：保存按钮有 title 说明", nojs.saveTitle);
  ok(!!nojs.nojsHint && nojs.nojsHint.indexOf("未启用 JavaScript") >= 0,
    "无 JS：<noscript> 明确说明为什么不可用", nojs.nojsHint);
  await p3.screenshot({ path: OUT + "report_export_08_nojs.png" });
  await ctx3.close();

  /* ==================================================================
     收尾：把全站默认值复位成 30
     ------------------------------------------------------------------
     这份脚本会真的写站点配置（第④步）。验收脚本不该给演示库留副作用 ——
     否则下一个人打开报表看到"呆滞阈值 45 天"，会以为是产品默认值。
     ================================================================== */
  section("⑩ 收尾：复位全站默认值 30");
  const ctxR = await browser.newContext({ storageState: adminStorage });
  const pR = await ctxR.newPage();
  await pR.goto(BASE + "/app/report/?r=warehouse&days=30", { waitUntil: "networkidle" });
  const restored = await pR.evaluate(async () => {
    const meta = document.querySelector('meta[name="csrf-token"]');
    const r = await fetch("/api/v1/reports/settings/", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "X-CSRFToken": meta ? meta.content : "" },
      body: JSON.stringify({ stale_days: 30 }),
    });
    return { status: r.status, body: await r.text() };
  });
  console.log("  复位结果 =", JSON.stringify(restored));
  eq(restored.status, 200, "全站默认值已复位为 30");

  await browser.close();

  console.log("\n================ 汇总 ================");
  console.log("通过 " + pass + " / 失败 " + fail);
  if (fail) console.log("失败项：\n - " + fails.join("\n - "));
  process.exit(fail ? 1 : 0);
})().catch((e) => {
  console.error("脚本异常：", e);
  process.exit(2);
});
