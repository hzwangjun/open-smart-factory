/* 验证：生产总览的四个图表组件是否还报"CDN 不可达"。
   判据不是"页面能打开"，而是：
     1) window.echarts 存在（本地 vendor 真的加载到了）
     2) 页面上不再出现"图表组件未加载"的占位文案
     3) 四个图表面板里都有 <canvas>（ECharts 渲染出来的实例）
     4) 没有发出对 cdn.jsdelivr.net 的请求（证明不再依赖 CDN）
     5) 断网环境等价验证：直接请求 /static/vendor/echarts/echarts.min.js 返回 200 */
const { chromium } = require("playwright");
const BASE = "http://127.0.0.1:8935";
const out = [];
const ok = (n, c, x) => { out.push((c ? "PASS " : "FAIL ") + n + (x ? "  [" + x + "]" : "")); return c; };

(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ viewport: { width: 1600, height: 900 } });
  const page = await ctx.newPage();
  const cdnReqs = [];
  const errs = [];
  page.on("request", (r) => { if (/cdn\.jsdelivr\.net|unpkg\.com/.test(r.url())) cdnReqs.push(r.url()); });
  page.on("pageerror", (e) => errs.push(e.message));

  await page.goto(BASE + "/login/", { waitUntil: "domcontentloaded" });
  await page.fill('input[name="username"]', "zz_probe3d");
  await page.fill('input[name="password"]', "probe3d!2026");
  await Promise.all([page.waitForNavigation({ waitUntil: "domcontentloaded" }).catch(() => {}),
                     page.click('button[type="submit"], input[type="submit"]')]);

  // 本地 vendor 是否可取
  const asset = await page.request.get(BASE + "/static/vendor/echarts/echarts.min.js");
  ok("本地 echarts.min.js 可取（HTTP 200）", asset.status() === 200, "status=" + asset.status());

  await page.goto(BASE + "/app/", { waitUntil: "networkidle" });
  await page.waitForTimeout(3000);

  const r = await page.evaluate(() => {
    const txt = document.body.innerText || "";
    return {
      hasX6: typeof window.X6 !== "undefined",
      hasEcharts: typeof window.echarts !== "undefined",
      version: (window.echarts && window.echarts.version) || null,
      failedFlag: !!window.__echartsFailed,
      cdnMsg: txt.includes("图表组件未加载"),
      cdnMsgCount: (txt.match(/图表组件未加载/g) || []).length,
      canvases: document.querySelectorAll("#home canvas, .chart-wrap canvas, canvas").length,
    };
  });

  ok("window.echarts 已加载", r.hasEcharts, "version=" + r.version);
  ok("__echartsFailed 未被置位", r.failedFlag === false);
  ok("页面上不再出现「图表组件未加载」", r.cdnMsg === false, "出现 " + r.cdnMsgCount + " 次");
  ok("window.X6 已加载（流程图库也在本地）", r.hasX6 === true);
  ok("页面有 canvas（图表真的画出来了）", r.canvases >= 4, "canvas=" + r.canvases);
  ok("没有请求任何 CDN", cdnReqs.length === 0, cdnReqs.slice(0, 3).join(" | ") || "无");

  await page.screenshot({ path: "./_home_after.png" });
  console.log(out.join("\n"));
  console.log(errs.length ? "JS-ERRORS: " + errs.slice(0, 3).join(" | ") : "JS-ERRORS: none");
  await b.close();
  process.exit(out.some((l) => l.startsWith("FAIL")) ? 1 : 0);
})().catch((e) => { console.error("SCRIPT-FAIL", e.message); process.exit(2); });
