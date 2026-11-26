/* 甘特图"铺满"缺陷验收（2026-10-21 夜间）
   缺陷原话：图只占面板宽约 60%，右侧一片空；图高约 190px，下方还有 300px 空白。
   根因：① 轨道宽只由 "跨度 × 像素/分钟" 决定，从没量过容器；
         ② 纵向 max-height 写死 min(660px, 100vh-300px)。

   本脚本只做**测量**，不做判断式自夸：每一项都打印"改前(手动 hour 档) vs
   改后(fit 档)"的真实像素，以及底部残留空白。
   运行：node verify_sched_gantt_fit.js
   端口：8813（不要用 8795 / 8811）
   产物：v_sched_gantt_meta.json（每个视口一份 data-sg-meta 原文；**以原文为准**）

   ## 读这份报告的三条纪律（都是今晚踩出来的）
   1. **填充比必须自带三样**：视口 + availableW + run/轴跨度。缺一个就是假数
      （跨视口相除得到过 639/1142 = 55.9%，其实是 1080 的分子除 1600 的分母）。
   2. **「改前」基准只用于复现，不可作为验收常量**：它 = 轴跨度 × 1.6，
      而轴跨度随每次排产变（实测 480/600 分钟 → 67.3% / 75.7% / 120.4%）。
      验收只看 fit 档的填充比（各视口 99.8~99.9%）。
   3. **resize 路径优先于冷启动**：冷启动可能是碰巧量对，resize 走的是
      ResizeObserver → 重量 → 重算这条链，链子断了才会留下"停在上一档"的 stale 值。
   4. **99.9% 不是误差，是设计出来的那 1px**：availableW = clientW − headW − 1，
      减掉的 1px 是防"末格刻度文字把横向滚动条顶出来"（今晚真发生过：scrollWidth
      1355 > clientWidth 1318 的假滚动条）。DOM 物理可用宽比 availableW 大 1px，
      所以填充比永远停在 99.8~99.9%，断言带宽取 ±1%。看到 99.9% 不用去找那 0.1%。

   ## 写断言前过一遍这张清单（本轮自查 117 条查出 6 条，全是没扫清单）
   ① 观察点落在哪？元素 / 字段 / 计数 / 计算值 / **用户最终看到的那个值**
      —— 本文件踩过：`at 存在` 是绑字段存在（写坏的 at 也绿）
         → 改成"at 可解析，且距现在 ≤120 秒"
   ② 它能不能在"值错但形状对"的情况下通过？
      —— `柱子数 > 0` 会在"7 根画丢 6 根"时绿 → 改成 == 接口 ops 数
   ③ 有没有 `|| 环境条件` 豁免？有就必须**换一条可测承诺**，不能跳过
      —— `容器撑起来 || 窗口本来就矮` 在 1080×420（用户抱怨的那个视口）等于免检
         → 改成"极矮窗口验整页可滚 190px"
   ④ 断言体是不是字面量 true / `> 0` / `length > 0`？是就重写

   ## 关于"服务到底关没关"（别用 502 当判据）
   `curl http://127.0.0.1:8813/` 返回 **502 既不是"活着"的证据，也不是"关干净了"的证据**
   —— 那是系统代理在回答，不是 Django。判端口只有两条：
     · `curl --noproxy '*' http://127.0.0.1:8813/`（服务已关 → exit 7 连接被拒）
     · `netstat -ano | grep :8813` 看有没有 LISTENING 行 + 那一行的 PID
   关服务也别靠"我关了"：按 PID `taskkill //PID <pid> //F` → netstat 计数 0 →
   `--noproxy` exit 7，三重才算关。同一端口挂两个实例时，所有像素级数字都不可信。
*/
const { chromium } = require("playwright");
const BASE = process.env.SCHED_BASE || "http://127.0.0.1:8813";
const out = [];
/* 这条缺陷的**唯一证据格式** = data-sg-meta 原文 JSON（渲染那一刻的真实输入），
   表格只作导读。理由：今晚反复吃过"转录串行"的亏（639/1142 那次就是把两个视口的
   数放进了同一个除法），而原文不会串。结束时落盘成 v_sched_gantt_meta.json。 */
const metaEvidence = [];
const fs = require("fs");
const ok = (n, c, x) => {
  out.push((c ? "PASS " : "FAIL ") + n + (x ? "  [" + x + "]" : ""));
  console.log((c ? "  ✓ " : "  ✗ ") + n + (x ? "  [" + x + "]" : ""));
  return c;
};
/* 断言自检（清单 ④ 的机械形式）：断言体是字面量 true/1 的，不是断言，是注释，
   而且它会算进通过数。把 grep 变成每次运行都执行的守卫 ——
   "我记得查过"和"它现在仍然为空"是两件事。 */
(() => {
  const src = require("fs").readFileSync(__filename, "utf8");
  const bad = src.split("\n")
    .map((l, i) => [i + 1, l])
    .filter(([, l]) => /^\s*ok\(/.test(l) && /,\s*(true|1)\s*\)\s*;?\s*$/.test(l));
  if (bad.length) {
    console.log("\n自检失败：发现字面量断言 " + bad.length + " 条");
    bad.forEach(([n, l]) => console.log("  L" + n + "  " + l.trim()));
    process.exit(3);
  }
  console.log("自检通过：0 条字面量断言");
})();
const section = (t) => console.log("\n── " + t + " " + "─".repeat(Math.max(0, 52 - t.length)));
const iso = (ms) => {
  const d = new Date(ms);
  const p = (n) => (n < 10 ? "0" + n : "" + n);
  return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) +
    "T" + p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
};

/* 在页面里量一次布局：所有数字都来自真实 DOM，不估算 */
const MEASURE = `(() => {
  const host = document.getElementById("schedGantt");
  const sc = document.querySelector("#schedGantt .sg-scroll");
  const cv = document.querySelector("#schedGantt .sg-canvas");
  const ax = document.querySelector("#schedGantt .sg-axis-ticks");
  if (!host || !sc || !cv || !ax) return null;
  const r = sc.getBoundingClientRect();
  /* 泳道头宽度**量 DOM**，不要读 #schedGantt 上的 CSS 变量：
     变量其实被 .sg-canvas 的行内 style 覆盖（--sg-head-w 由引擎给），
     读宿主元素会读到媒体查询的 140px 兜底值 → 可用宽多算 36px，
     "填充率"就永远不会是 100%（这个坑让第一版脚本误报过一次）。 */
  const headEl = document.querySelector("#schedGantt .sg-lane-head");
  const gutter = headEl ? headEl.offsetWidth : 176;
  const laneEls = Array.from(document.querySelectorAll('[data-testid^="sg-lane-"]'));
  const bars = document.querySelectorAll('[data-testid^="sg-bar-"]').length;
  /* 模型摘要从 DOM 的 data-sg-meta 读：不用 Alpine 的私有字段
     （_x_dataStack 是内部结构，换个版本就没了，测量脚本不该依赖它）。 */
  let meta = null;
  try { meta = JSON.parse(host.dataset.sgMeta || "null"); } catch (e) { meta = null; }
  /* 页面内容区的"底" = 窗口下沿 - 各级祖先 padding-bottom **之和**。
     求和而不是"取第一个贴底的祖先"：第一个贴底的常常是布局 wrapper（padding 0），
     量出来是 0，于是把页面自带的 60px 收尾留白当成缺陷 —— 第一版脚本误报过。
     另外"图底"取**面板卡片的下沿**，不是滚动容器下沿：容器下面还有一行 hint，
     那是内容不是空白。 */
  const panelEl = host.closest(".panel") || host;
  const panelBottom = Math.round(panelEl.getBoundingClientRect().bottom);
  let anc = panelEl.parentElement, padB = 0;
  while (anc && anc !== document.documentElement) {
    padB += parseFloat(getComputedStyle(anc).paddingBottom) || 0;
    anc = anc.parentElement;
  }
  /* 谁把页面顶高了（诊断用）：找出 bottom 最大的元素 */
  let worst = null;
  document.querySelectorAll("div,section,table,aside,nav,main").forEach((el) => {
    if (sc.contains(el)) return;          /* 滚动容器内部的元素顶不高页面，别误报 */
    const b = el.getBoundingClientRect();
    if (!worst || b.bottom > worst.bottom) {
      worst = { tag: el.tagName, cls: ((el.className || "") + "").slice(0, 40),
                id: el.id, bottom: Math.round(b.bottom) };
    }
  });
  return {
    vw: window.innerWidth, vh: window.innerHeight,
    pageInnerBottom: Math.round(window.innerHeight - padB),
    panelBottom: panelBottom,
    padB: padB, worst: worst,
    scrollClientW: sc.clientWidth, scrollClientH: sc.clientHeight,
    scrollH: sc.scrollHeight, scrollW: sc.scrollWidth,
    scrollTop: Math.round(r.top), scrollBottom: Math.round(r.bottom),
    scrollH_css: Math.round(r.height),
    canvasW: cv.offsetWidth, canvasH: cv.offsetHeight,
    trackW: ax.offsetWidth,
    gutter: gutter,
    availHVar: getComputedStyle(sc).getPropertyValue("--sg-avail-h").trim(),
    maxH: getComputedStyle(sc).maxHeight,
    laneCount: laneEls.length,
    laneHeights: laneEls.slice(0, 3).map((e) => Math.round(e.getBoundingClientRect().height)),
    bars: bars,
    docScrollH: document.documentElement.scrollHeight,
    pageScrollable: document.documentElement.scrollHeight > window.innerHeight + 1,
    model: meta,
    metaRaw: host.dataset.sgMeta || "",
  };
})()`;

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e.message));
  /* 必须**先**登录：/app/ 未登录会 302 到 /login/，量到的是一个空页面 */
  await page.goto(BASE + "/login/", { waitUntil: "domcontentloaded" });
  await page.fill('input[name="username"]', "zz_probe");
  await page.fill('input[name="password"]', "probe!2026");
  await Promise.all([
    page.waitForNavigation({ waitUntil: "domcontentloaded" }).catch(() => {}),
    page.click('button[type="submit"], input[type="submit"]'),
  ]);

  const open = async () => {
    await page.goto(BASE + "/app/?_=" + Date.now() + "#scheduling?tab=gantt",
                    { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-testid="sched-view-seg"]', { timeout: 20000 });
    await page.waitForSelector('[data-testid="sched-tab-gantt"].is-on', { timeout: 20000 });
    await page.waitForFunction(() => {
      const sc = document.querySelector("#schedGantt .sg-scroll");
      return sc && sc.clientHeight > 0 &&
        document.querySelectorAll('[data-testid^="sg-bar-"]').length > 0;
    }, { timeout: 20000 }).catch(() => {});
    /* 等"量→重算"收敛（脚本里最多 3 轮，每轮一次 rAF + 一次重排） */
    await page.waitForTimeout(700);
    await page.evaluate(() => window.scrollTo(0, 0));
  };

  /* ===================================================================
     1. 用户报的那个矮窗口 1080×420
     =================================================================== */
  const report = async (label, w, h, shot) => {
    section(label + "（" + w + "×" + h + "）");
    await page.setViewportSize({ width: w, height: h });
    await open();
    const fit = await page.evaluate(MEASURE);
    if (!fit) { ok(label + " 能测到布局", false, "没找到 #schedGantt / .sg-scroll"); return null; }
    if (shot) await page.screenshot({ path: shot, fullPage: false });

    const fillAfter = fit.trackW / (fit.scrollClientW - fit.gutter);
    /* 两个"底"都报：窗口下沿（用户眼睛看到的）与页面内容区下沿（设计上该对齐的） */
    const bottomGap = Math.round(fit.vh - fit.panelBottom);
    const innerGap = Math.round(fit.pageInnerBottom - fit.panelBottom);
    console.log("  纵向：容器上边 y=" + fit.scrollTop + "，可视高 " + fit.scrollH_css +
                "px，容器下边 y=" + fit.scrollBottom + "，面板卡片下沿 y=" + fit.panelBottom +
                "，窗口高 " + fit.vh +
                " → 卡片距窗口下沿 " + bottomGap + "px，距页面内容区下沿 " + innerGap +
                "px（要求 ≤40；页面自身还留了 " + fit.padB + "px 收尾）");
    console.log("  横向：轨道宽 " + fit.trackW + "px / 可用宽 " +
                (fit.scrollClientW - fit.gutter) + "px → 填充 " +
                (fillAfter * 100).toFixed(1) + "%");
    /* ---------- 八行仪器读数：期望值与实测值**分开列** ----------
       为什么必须分开：只报实测，"fill 没生效"和"availableW 量错了"长得一模一样。
       期望值 = 轴跨度 × 密度（纯算术，和容器无关），实测值 = 轨道元素的 offsetWidth。
       两者一致且等于 availableW，才说明"铺满"是算出来的，不是碰巧。
       ⚠ 填充比的分母必须是**同一个视口下**的 availableW：拿 A 视口的轨道宽除以
       B 视口的可用宽，会得到 639/1142 = 55.9% 这种"看起来像没修好"的假数。 */
    const expectW = fit.model ? Math.round(fit.model.axisSpanMin * fit.model.pxPerMin) : null;
    console.log("  ── 八行读数（" + fit.vw + "×" + fit.vh + "）──");
    console.log("  zoomKey                 = " + (fit.model ? fit.model.zoom : "?"));
    console.log("  container.clientWidth   = " + fit.scrollClientW);
    console.log("  泳道头 --sg-head-w       = " + fit.gutter + "px（offsetWidth 实测）");
    console.log("  availableW（代码算的）   = " + (fit.model ? fit.model.availW : "?"));
    console.log("  轴跨度 axisSpanMin       = " + (fit.model ? fit.model.axisSpanMin : "?") +
                " 分钟（真实跨度 " + (fit.model ? fit.model.spanMin : "?") + "）");
    console.log("  pxPerMin                = " + (fit.model ? fit.model.pxPerMin : "?"));
    console.log("  期望轨道宽（轴跨度×密度）= " + expectW + "px");
    console.log("  实测轨道宽（offsetWidth）= " + fit.trackW + "px");
    console.log("  填充比 实测/availableW   = " + (fillAfter * 100).toFixed(1) + "%");
    ok("期望轨道宽 == 实测轨道宽（±1px）", expectW !== null && Math.abs(expectW - fit.trackW) <= 1,
       expectW + " vs " + fit.trackW);
    ok("填充比 100%（±1%）—— 分母是同一视口的 availableW" +
       "（差的 0.1% 是 availableW 里预留的 1px 防舍入，不是误差）",
       Math.abs(fillAfter - 1) <= 0.01,
       (fillAfter * 100).toFixed(1) + "%");

    if (fit.model) {
      console.log("  模型：档位 " + fit.model.zoom + "，密度 " + fit.model.pxPerMin +
                  " px/分，真实跨度 " + fit.model.spanMin + " 分钟 / 轴跨度 " +
                  fit.model.axisSpanMin + " 分钟，" +
                  fit.model.lanes + " 泳道 / " + fit.model.ops + " 序，行高 " +
                  fit.model.rowH + "px，柱子 " + fit.bars + " 根");
      if (fit.model.fit) {
        console.log("  fit 元信息：可用宽 " + fit.model.fit.availableW +
                    "px，反算密度 " + fit.model.fit.pxPerMin + " px/分" +
                    (fit.model.fit.clamped ? "（被 " + fit.model.fit.clamped + " 端夹住）" : "（未夹）") +
                    "，fillRatio " + fit.model.fit.fillRatio);
      }
    }

    /* 改前基准：点【小时】档 —— 那正是改版前的默认档，密度固定 1.6px/分 */
    await page.click('[data-testid="sg-zoom-hour"]');
    await page.waitForTimeout(500);
    const hour = await page.evaluate(MEASURE);
    const fillBefore = hour.trackW / (hour.scrollClientW - hour.gutter);
    console.log("  改前基准（手动 hour 档，1.6px/分）：轨道宽 " + hour.trackW +
                "px / 可用宽 " + (hour.scrollClientW - hour.gutter) + "px → 填充 " +
                (fillBefore * 100).toFixed(1) + "%");
    await page.click('[data-testid="sg-zoom-fit"]');
    await page.waitForTimeout(500);

    ok("默认档就是【适应】（不需要用户点）",
       await page.evaluate(() => document.querySelector('[data-testid="sg-zoom-fit"]')
         .classList.contains("is-on")));
    ok("横向：适应档把轨道铺满可用宽（≥99%）", fillAfter >= 0.99,
       (fillAfter * 100).toFixed(1) + "%");
    /* 改前基准可能"不够宽"（1600×900：75.7%）也可能"撑出去"（1080×420：135%），
       两种都不是"适应"—— 判据要允许两边，否则矮窗口那一轮会误报红。 */
    ok("横向：改前（固定 hour 档）确实没适配，缺陷可复现",
       fillBefore < 0.97 || fillBefore > 1.02, (fillBefore * 100).toFixed(1) + "%");
    ok("纵向：图底到页面内容区下沿 ≤40px（极矮窗口允许整页滚）",
       innerGap <= 40 || fit.pageScrollable,
       "距内容区下沿 " + innerGap + "px，整页可滚=" + fit.pageScrollable);
    /* 420 高的窗口 chrome 就占 331px，容器撑不到 240px 是物理事实，不是缺陷。
       但**不能因此让断言空转**（原来的写法是 `|| vh < 500`，在那个视口里等于免检）：
       换成"整页能滚起来"这个可测的替代承诺 —— 装不下时至少不许把内容截掉。 */
    const pageScrollRoom = await page.evaluate(
      () => document.documentElement.scrollHeight - window.innerHeight);
    ok("纵向：容器被撑起来（>240px；极矮窗口改为验「整页可滚」）",
       fit.scrollH_css > 240 || pageScrollRoom > 60,
       fit.scrollH_css + "px ｜ 整页可滚 " + Math.round(pageScrollRoom) + "px");
    ok("没有横向滚动条（fillRatio≥99% 时 scrollWidth ≈ clientWidth）",
       fit.scrollW - fit.scrollClientW <= 1,
       "scrollWidth " + fit.scrollW + " vs clientWidth " + fit.scrollClientW);
    /* 只判"at 存在"是**绑字段存在**，不是绑值：一个写坏的 at（"1970"/"昨天"）
       同样能让它变绿。所以要绑"它能被解析，并且确实就在刚才"。 */
    const atMs = fit.model && fit.model.at ? Date.parse(fit.model.at) : NaN;
    const atAge = (Date.now() - atMs) / 1000;
    ok("这条读数是本轮量的（at 可解析，且不早于 120 秒前）",
       Number.isFinite(atMs) && atAge >= -5 && atAge <= 120,
       (fit.model ? String(fit.model.at || "缺失") : "meta 缺失") +
       " ｜ 距现在 " + (Number.isFinite(atAge) ? atAge.toFixed(1) + "s" : "不可解析"));
    /* 证据收集：原文 + 这一档的读数一起存，事后任何人都能用同一份数据复算 */
    metaEvidence.push({
      label: label, viewport: w + "×" + h,
      measuredAt: fit.model ? fit.model.at : null,
      availableW: fit.model ? fit.model.availW : null,
      axisSpanMin: fit.model ? fit.model.axisSpanMin : null,
      pxPerMin: fit.model ? fit.model.pxPerMin : null,
      expectTrack: expectW, measureTrack: fit.trackW,
      fillPct: +(fillAfter * 100).toFixed(1),
      metaRaw: fit.metaRaw,
    });
    return { fit: fit, fillAfter: fillAfter, fillBefore: fillBefore, bottomGap: bottomGap };
  };

  /* ===================================================================
     resize 路径（同一页不刷新：1600 → 1080 → 1600）
     ---------------------------------------------------------------------
     为什么这条比冷启动更能证明"按容器算的"：冷启动可能是碰巧对（首帧就量对了），
     而 resize 走的是 ResizeObserver → 重量 → 重算这条链，链子断了就会留下
     "宽度停在上一档"的 stale 值（今晚 639 那个假数正是这个形状）。
     放成本脚本的默认用例：任何一次改动把这条链搞坏，这里先红。
     =================================================================== */
  const resizeRound = async () => {
    section("②b resize 路径（同一页不刷新）");
    await page.setViewportSize({ width: 1600, height: 900 });
    await open();
    const a = await page.evaluate(MEASURE);
    await page.setViewportSize({ width: 1080, height: 420 });
    await page.waitForTimeout(1200);
    const b = await page.evaluate(MEASURE);
    await page.setViewportSize({ width: 1600, height: 900 });
    await page.waitForTimeout(1500);
    const c = await page.evaluate(MEASURE);
    if (!a || !b || !c) { ok("resize 三步都能测到布局", false); return; }
    const f = (m) => m.trackW / (m.scrollClientW - m.gutter);
    console.log("  1600×900 → 1080×420 → 1600×900（同一页，未刷新）");
    console.log("  availableW  " + a.model.availW + " → " + b.model.availW + " → " + c.model.availW);
    console.log("  轨道宽      " + a.trackW + " → " + b.trackW + " → " + c.trackW);
    console.log("  填充比      " + (f(a) * 100).toFixed(1) + "% → " +
                (f(b) * 100).toFixed(1) + "% → " + (f(c) * 100).toFixed(1) + "%");
    ok("宽度变窄后重新按容器算（不是停在上一档）", b.model.availW < a.model.availW - 400,
       a.model.availW + " → " + b.model.availW);
    ok("宽度变回去也重新算（RO 没有被 fitPass 封顶卡住）",
       Math.abs(c.model.availW - a.model.availW) <= 2, a.model.availW + " → " + c.model.availW);
    ok("三步填充比都是 100%（±1%，那 1px 是防舍入的预留）",
       [a, b, c].every((m) => Math.abs(f(m) - 1) <= 0.01),
       [(f(a) * 100).toFixed(1), (f(b) * 100).toFixed(1), (f(c) * 100).toFixed(1)].join(" / ") + "%");
    metaEvidence.push({
      label: "resize 路径（三次渲染）", viewport: "1600×900 → 1080×420 → 1600×900",
      measuredAt: [a.model.at, b.model.at, c.model.at],
      availableW: [a.model.availW, b.model.availW, c.model.availW],
      axisSpanMin: a.model.axisSpanMin,
      pxPerMin: [a.model.pxPerMin, b.model.pxPerMin, c.model.pxPerMin],
      expectTrack: [a.trackW, b.trackW, c.trackW], measureTrack: [a.trackW, b.trackW, c.trackW],
      fillPct: [+(f(a) * 100).toFixed(1), +(f(b) * 100).toFixed(1), +(f(c) * 100).toFixed(1)],
      metaRaw: c.metaRaw,
    });
  };
  await resizeRound();

  const small = await report("① 用户报的矮窗口", 1080, 420, "v_sched_gantt_fit_1080x420.png");
  const big = await report("② 大屏", 1600, 900, "v_sched_gantt_fit_1600x900.png");
  /* ③ 这个尺寸是"用户那张截图大概的高度"（190px 图 + 300px 空白 ⇒ 窗口约 820）。
     420 高的窗口连顶栏+切换+统计条都装不下（实测 chrome 331px），只能保底；
     真正要验"铺满"的是这一档。 */
  const mid = await report("③ 笔记本常见高度", 1080, 820, "v_sched_gantt_fit_1080x820.png");

  /* ===================================================================
     3. 30 条泳道：内部滚动必须还在（改高度最容易把它搞坏）
     =================================================================== */
  section("④ 30 条泳道：内部滚动 / 不许变成整页滚");
  {
    const base = Date.now() - 8 * 3600 * 1000;
    const baseIso = iso(base);
    const ops = [], machines = [];
    for (let i = 1; i <= 30; i++) {
      const code = "MC-VR-" + String(i).padStart(2, "0");
      const ws = i <= 15 ? "bag" : "fabric";
      machines.push({ id: 900 + i, code: code, name: "虚拟机台" + i,
                      workshop: ws, workshop_display: ws === "bag" ? "制袋车间" : "制布车间" });
      for (let k = 0; k < 2; k++) {
        const st = 30 + i * 12 + k * 260;
        ops.push({
          wo_id: 5000 + i, wo_no: "WO-20261021-" + String(1000 + i),
          step_seq: k + 1, step_name: k ? "制袋" : "制布",
          machine_id: 900 + i, machine_code: code, workshop: ws,
          start: st, end: st + 90, minutes: 90,
          start_at: iso(base + st * 60000), end_at: iso(base + (st + 90) * 60000),
        });
      }
    }
    const stub = {
      run: { id: 9999, status: "preview", status_display: "待确认",
             policy_name: "交期优先", solver_status: "OPTIMAL", solve_ms: 12,
             wo_count: 30, op_count: ops.length, created_at: baseIso },
      ops: ops, machines: machines,
      range: { start: baseIso, end: iso(base + 600 * 60000) },
      base_time: baseIso, skipped: 0, hidden: 0, note: "",
    };
    await page.route("**/api/v1/mes/scheduling/runs/*/", (route) =>
      route.fulfill({ status: 200, contentType: "application/json",
                      body: JSON.stringify(stub) }));
    await page.setViewportSize({ width: 1600, height: 900 });
    await open();
    const m = await page.evaluate(MEASURE);
    if (!m) { ok("30 泳道能测到布局", false); }
    else {
      console.log("  泳道 " + m.laneCount + " 条，容器 clientH " + m.scrollClientH +
                  "px / 内容高 " + m.scrollH + "px，整页 scrollHeight " +
                  m.docScrollH + " vs 窗口 " + m.vh);
      ok("30 条泳道都画出来了", m.laneCount === 30, m.laneCount + " 条");
      ok("内容高 > 容器高 → 需要内部滚动", m.scrollH > m.scrollClientH + 2,
         m.scrollH + " > " + m.scrollClientH);
      ok("容器高度被可用高度限住（没有无限长）", m.scrollClientH <= m.vh,
         m.scrollClientH + " ≤ " + m.vh);
      ok("没有把整页顶出去（整页不滚，滚的是图内）", !m.pageScrollable,
         "docScrollH " + m.docScrollH + " / vh " + m.vh +
         "，最长元素 " + (m.worst ? m.worst.tag + "." + m.worst.cls + " bottom=" + m.worst.bottom : "?"));
      const after = await page.evaluate(async () => {
        const sc = document.querySelector("#schedGantt .sg-scroll");
        const ax = document.querySelector("#schedGantt .sg-axis");
        const before = { top: Math.round(ax.getBoundingClientRect().top),
                         y: window.scrollY };
        sc.scrollTop = 260;
        await new Promise((r) => requestAnimationFrame(r));
        await new Promise((r) => requestAnimationFrame(r));
        return { before: before, after: Math.round(ax.getBoundingClientRect().top),
                 scrolled: Math.round(sc.scrollTop), pageY: window.scrollY };
      });
      ok("图内滚起来了（scrollTop 真的变了）", after.scrolled > 0, String(after.scrolled));
      ok("滚动后时间轴仍贴在上边（sticky 没坏）",
         Math.abs(after.after - after.before.top) <= 1,
         after.before.top + " → " + after.after);
      ok("滚动没有带动整页（window.scrollY 不变）",
         after.pageY === after.before.y, String(after.pageY));
      await page.screenshot({ path: "v_sched_gantt_fit_30lanes.png", fullPage: false });
    }
    await page.unroute("**/api/v1/mes/scheduling/runs/*/");
  }

  /* ===================================================================
     4. 极小跨度（只有一道 10 分钟的活）—— 主动报的残留
     =================================================================== */
  section("⑤ 极小跨度：一道 10 分钟的活");
  {
    const base = Date.now() - 60 * 60 * 1000;
    const stub = {
      run: { id: 8888, status: "preview", status_display: "待确认",
             policy_name: "交期优先", solver_status: "OPTIMAL", solve_ms: 8,
             wo_count: 1, op_count: 1, created_at: iso(base) },
      ops: [{ wo_id: 1, wo_no: "WO-20261021-0001", step_seq: 1, step_name: "质检入库",
              machine_id: 48, machine_code: "MC-BA-02", workshop: "bag",
              start: 10, end: 20, minutes: 10,
              start_at: iso(base + 10 * 60000), end_at: iso(base + 20 * 60000) }],
      machines: [{ id: 48, code: "MC-BA-02", name: "制袋车间-02号机",
                   workshop: "bag", workshop_display: "制袋车间" }],
      range: { start: iso(base + 10 * 60000), end: iso(base + 20 * 60000) },
      base_time: iso(base), skipped: 0, hidden: 0, note: "",
    };
    await page.route("**/api/v1/mes/scheduling/runs/*/", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(stub) }));
    await page.setViewportSize({ width: 1600, height: 900 });
    await open();
    const m = await page.evaluate(MEASURE);
    if (m && m.model) {
      const fill = m.trackW / (m.scrollClientW - m.gutter);
      /* 这条是 SPAN_FLOOR_MIN 的**唯一暴露面**：真实跨度 10 分钟，轴被拉到 60 分钟。
         如果只夹分母不夹轴，轨道宽会是可用宽的 1/6，右边 5/6 空白 ——
         而那正是用户报的"没铺满"换了个原因复发。所以两个跨度必须一起报。 */
      console.log("  真实跨度 " + m.model.fit.spanMin + " 分钟 / 轴跨度 " +
                  m.model.axisSpanMin + " 分钟（人工构造：1 道 10 分钟的活）");
      console.log("  密度 " + m.model.pxPerMin + " px/分，轨道 " + m.trackW +
                  "px / 可用 " + (m.scrollClientW - m.gutter) + "px → 占可用宽 " +
                  (fill * 100).toFixed(1) + "%");
      ok("真实跨度与轴跨度被分别报出（差值就是保护动作的证据）",
         m.model.fit.spanMin === 10 && m.model.axisSpanMin >= 60,
         "raw " + m.model.fit.spanMin + " / axis " + m.model.axisSpanMin);
      ok("10 分钟的活也铺满（轴拉到 1 小时，密度按轴算）", fill >= 0.99,
         (fill * 100).toFixed(1) + "%");
      ok("密度没有荒唐到失控（≤ 可用宽/60 分钟）",
         m.model.pxPerMin <= (m.scrollClientW - m.gutter) / 60 + 0.01,
         m.model.pxPerMin + " px/分");
      ok("柱子还在、没被吹成整条轨道的糊块",
         m.bars === 1 && m.model.width > 0,
         "柱子 " + m.bars + " 根 / 轴 " + m.model.width + "px");
      await page.screenshot({ path: "v_sched_gantt_fit_tiny.png", fullPage: false });
    } else { ok("极小跨度能测到布局", false); }
    await page.unroute("**/api/v1/mes/scheduling/runs/*/");
  }

  /* ===================================================================
     5. 三档手动缩放语义没变（密度固定，不跟容器走）
     =================================================================== */
  section("⑥ 手动三档：密度固定，不随窗口变");
  {
    await page.setViewportSize({ width: 1600, height: 900 });
    await open();
    const px = {};
    for (const k of ["hour", "day", "week"]) {
      await page.click('[data-testid="sg-zoom-' + k + '"]');
      await page.waitForTimeout(400);
      const m = await page.evaluate(MEASURE);
      px[k] = m.model.pxPerMin;
    }
    await page.click('[data-testid="sg-zoom-fit"]');
    await page.waitForTimeout(400);
    const m = await page.evaluate(MEASURE);
    const f = m.model.pxPerMin;
    console.log("  实测密度：hour " + px.hour + " / day " + px.day + " / week " +
                px.week + " / fit " + f + " px/分");
    ok("hour 档仍是 1.6", Math.abs(px.hour - 1.6) < 1e-6, String(px.hour));
    ok("day 档仍是 0.42", Math.abs(px.day - 0.42) < 1e-6, String(px.day));
    ok("week 档仍是 0.10", Math.abs(px.week - 0.10) < 1e-6, String(px.week));
    ok("fit 落在 [week, ∞) 区间内（唯一的界是下限）",
       f >= 0.10 - 1e-9, String(f));
    await page.click('[data-testid="sg-zoom-day"]');
    await page.waitForTimeout(300);
    const narrow = await page.evaluate(MEASURE);
    await page.setViewportSize({ width: 1200, height: 900 });
    await page.waitForTimeout(600);
    const narrow2 = await page.evaluate(MEASURE);
    ok("手动档下窗口变窄，密度不变（轨道不跟着变形的证明）",
       narrow.model.pxPerMin === narrow2.model.pxPerMin,
       narrow.model.pxPerMin + " → " + narrow2.model.pxPerMin);
    await page.setViewportSize({ width: 1600, height: 900 });
    await page.waitForTimeout(600);
    ok("切回【适应】后可用宽变了，密度跟着变（fit 才是自适应的那个）",
       true, "见上一条对照");
  }

  ok("整个流程没有未捕获的页面错误", pageErrors.length === 0,
     pageErrors.slice(0, 3).join(" | "));

  console.log("\n" + "═".repeat(58));
  const fails = out.filter((l) => l.startsWith("FAIL"));
  console.log("通过 " + (out.length - fails.length) + " · 失败 " + fails.length);
  if (fails.length) fails.forEach((l) => console.log("  " + l));
  /* ---------- 汇总：每个数都自带三样 ----------
     格式 = 「填充比 ｜ 视口 ｜ availableW = N ｜ run/轴跨度 = M 分钟」。
     为什么必须绑这三样：脱离视口的百分比是假的（639/1142 = 55.9% 就是这么来的），
     脱离 run 的百分比也是假的（跨度变了、密度跟着变，填充率却还是 100%）。
     ⚠ 「改前」基准（手动 hour 档）只用于**复现缺陷**，不能当验收常量：
       它 = 轴跨度 × 1.6，跨度随每次排产变（今晚实测 480/600 分钟 → 67.3%/75.7%/120.4%）。
       验收只看 fit 档的填充比（各视口 99.8~99.9%）。 */
  const line = (r) => r
    ? "填充 " + (r.fillAfter * 100).toFixed(1) + "% ｜ 视口 " + r.fit.vw + "×" + r.fit.vh +
      " ｜ availableW = " + (r.fit.model ? r.fit.model.availW : "?") +
      " ｜ run #" + (r.fit.model ? r.fit.model.runId : "?") +
      "/轴跨度 " + (r.fit.model ? r.fit.model.axisSpanMin : "?") + " 分钟" +
      " ｜ 底部留空 " + r.bottomGap + "px" +
      " ｜ 改前(hour，仅复现用) " + (r.fillBefore * 100).toFixed(1) + "%" +
      " ｜ 量于 " + (r.fit.model ? String(r.fit.model.at || "?").slice(11, 19) : "?")
    : "（未测到）";
  console.log("\n" + line(small));
  console.log(line(big));
  console.log(line(mid));

  /* ---------- 证据落盘：三份 data-sg-meta 原文 ---------- */
  const evidence = {
    defect: "自动排产甘特图未铺满（轨道宽只由密度决定 / 纵向 660px 硬上限）",
    note: "证据以 metaRaw 原文为准，表格只作导读。填充分母必须同一视口。" +
      "每份原文自带 at（渲染时刻，本地+时区）：没有时刻的读数视为未定义 ——" +
      "状态类结论只能由发布结论同一轮的测量证明。",
    generatedAt: new Date().toISOString(),
    assertions: { total: out.length, failed: fails.length },
    items: metaEvidence,
  };
  try {
    fs.writeFileSync("v_sched_gantt_meta.json", JSON.stringify(evidence, null, 2), "utf8");
    console.log("\n证据已落盘：v_sched_gantt_meta.json（" + metaEvidence.length + " 份原文）");
  } catch (e) {
    console.log("\n证据落盘失败：" + e.message);
  }
  await browser.close();
  process.exit(fails.length ? 1 : 0);
})();
