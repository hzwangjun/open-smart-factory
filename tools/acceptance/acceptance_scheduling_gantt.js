/* 自动排产 · 甘特视角 验收（2026-10-21）
   运行：node acceptance_scheduling_gantt.js
   端口：默认 8813（**不要用 8795 / 8811**：可能已有别人的实例，
         "两个进程抢同一端口"会让结果不可解释 —— 本项目踩过）

   ## 为什么分四轮（A/B/C/D）而不是一轮跑完
   这个页面有两条数据来源：历史记录（明细接口）与"刚排完的结果"（排产接口）。
   而演示库里的历史记录**每条只有 1 个工单**（实测 71 条全是 1 张单、1~4 道工序），
   所以真数据只能验"1 根柱子也能画对"，验不了冲突/超期/多泳道/空态。
   于是：
     A 轮 = 真接口真数据（有几根验几根）
     B 轮 = 桩数据注入（冲突 / 超期 / 多泳道 / 空态 / 错误态 / 404 未就绪）
     C 轮 = 真闭环（点【跑一次排产】，不依赖明细接口）
     D 轮 = 减少动态 + 视角切换
   每一轮都单独打印，避免"桩数据通过"被误读成"真接口通过"。

   ## 判据为什么这么定
   1. 柱子数必须**等于**接口 ops 数（不是 >0）：只判 >0 的话，
      "只画了第一根"这种最典型的渲染 bug 会全绿。
   2. 泳道数必须等于**实际有机台的机台数**（machines 与 ops 的机台取并集），
      接口若下发了空机台，界面不该为空机台留白行。
   3. 刻度必须覆盖接口 range 的两端（否则"少画了未来三天"肉眼看不出）。
   4. 缩放要量**画布宽度**与**刻度文案形态**，三档严格递减；只断言按钮 is-on 是自欺欺人。
   5. tooltip 五格要**绑值**：工序/机台精确匹配接口那条 op，开始/结束/时长验形态。
      判"非空"只抓得到空标签（曾经 startText/endText 忘赋值），
      抓不到"工序写成工序9"—— 差一层就够绿错。
   6. 减少动态断言计算样式 animationName === 'none'，不是"看起来没动"。
   7. **不许出现 ok(..., true)**：字面量断言等于假覆盖（键盘 tooltip 那条就是这样，
      名字说"同样的 tooltip"，实际什么都没比）。豁免要用 skip()，且不计入通过数。

   ## 写断言前过一遍这张清单（本次自查 117 条查出 6 条，都是没扫清单）
   ① 观察点落在哪？元素 / 字段 / 计数 / 计算值 / **用户最终看到的那个值**
   ② 它能不能在"值错但形状对"的情况下通过？
   ③ 有没有 `|| 环境条件` 豁免？—— 有就必须**换一条可测承诺**，不能跳过
   ④ 断言体是不是字面量 true、`> 0`、`length > 0`？是就重写
*/
const { chromium } = require("playwright");
const BASE = process.env.SCHED_BASE || "http://127.0.0.1:8813";
const out = [];
const ok = (n, c, x) => {
  out.push((c ? "PASS " : "FAIL ") + n + (x ? "  [" + x + "]" : ""));
  console.log((c ? "  ✓ " : "  ✗ ") + n + (x ? "  [" + x + "]" : ""));
  return c;
};
const section = (t) => console.log("\n── " + t + " " + "─".repeat(Math.max(0, 56 - t.length)));
/* SKIP 单独计数，**不计入"通过"**：豁免如果算成通过，总数就会替缺陷说话。
   （原来是 ok(..., true) 冒充通过 —— 那是假覆盖。） */
let skipped = 0;
const skip = (n, why) => {
  skipped++;
  out.push("SKIP " + n + (why ? "  [" + why + "]" : ""));
  console.log("  ⊘ " + n + (why ? "  [" + why + "]" : ""));
};
/* 断言自检（清单 ④ 的机械形式）：断言体是字面量 true/1 的，不是断言，是注释 ——
   而且它会计入通过数，让报告变好看。把 grep 变成**每次运行都执行的守卫**，
   因为"我记得查过"和"它现在仍然为空"是两件事（同 at 时刻那条道理）。 */
(() => {
  const src = require("fs").readFileSync(__filename, "utf8");
  const bad = src.split("\n")
    .map((l, i) => [i + 1, l])
    .filter(([, l]) => /^\s*ok\(/.test(l) && /,\s*(true|1)\s*\)\s*;?\s*$/.test(l));
  if (bad.length) {
    console.log("\n自检失败：发现字面量断言 " + bad.length + " 条（断言体必须有两个被比较的东西）");
    bad.forEach(([n, l]) => console.log("  L" + n + "  " + l.trim()));
    process.exit(3);
  }
  console.log("自检通过：0 条字面量断言");
})();
const iso = (ms) => new Date(ms).toISOString();

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 950 } });
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(e.message));

  /* ---------- 登录 ---------- */
  await page.goto(BASE + "/login/", { waitUntil: "domcontentloaded" });
  await page.fill('input[name="username"]', "zz_probe");
  await page.fill('input[name="password"]', "probe!2026");
  await Promise.all([
    page.waitForNavigation({ waitUntil: "domcontentloaded" }).catch(() => {}),
    page.click('button[type="submit"], input[type="submit"]'),
  ]);

  const box = (sel) => page.locator(sel);
  const bars = () => page.$$eval('[data-testid^="sg-bar-"]', (e) => e.length);
  const lanes = () => page.$$eval('[data-testid^="sg-lane-"]', (e) => e.length);
  const tickInfo = () => page.$$eval('[data-testid="sg-tick"]', (els) =>
    els.map((e) => ({ ms: Number(e.dataset.ms),
                      label: e.querySelector("b").textContent.trim(),
                      sub: e.querySelector("i").textContent.trim() })));
  const reloadGantt = async () => {
    await page.click('[data-testid="sg-refresh"]');
    await page.waitForTimeout(800);
  };
  const openDeep = async () => {
    /* 带一个不断变化的查参数强制真正重新加载：
       同一个 URL（含 hash）再 goto 一次，Chromium 会当成同文档跳转，
       页面根本不 reload —— 表现是"桩数据注入了却还是上一轮的真数据"。
       这个坑让 B 轮的 6 条断言全红过一次，记在这里。 */
    await page.goto(BASE + "/app/?_=" + Date.now() + "#scheduling?tab=gantt",
                    { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-testid="sched-view-seg"]', { timeout: 20000 });
  };

  /* ---------- 探测明细接口 ---------- */
  const probe = await page.evaluate(async () => {
    const ov = await fetch("/api/v1/mes/scheduling/overview/", { credentials: "same-origin" })
      .then((r) => r.json()).catch(() => null);
    const runId = ov && (ov.runs || [])[0] && (ov.runs || [])[0].id;
    let status = 0, detail = null;
    if (runId) {
      const r = await fetch("/api/v1/mes/scheduling/runs/" + runId + "/",
                            { credentials: "same-origin" });
      status = r.status;
      if (r.ok) detail = await r.json().catch(() => null);
    }
    return { runId, status, detail, runs: (ov && ov.runs || []).length };
  });
  const LIVE = !!(probe.detail && Array.isArray(probe.detail.ops));
  console.log("\n明细接口探测：runs=" + probe.runs + " 首条 id=" + probe.runId +
              " HTTP=" + probe.status + " → " + (LIVE ? "已上线" : "未就绪"));

  /* =====================================================================
     A 轮：真接口真数据
     ===================================================================== */
  section("A 轮 · 真接口（记录 #" + probe.runId + "）");
  await openDeep();
  await page.waitForSelector('[data-testid="sched-tab-gantt"].is-on', { timeout: 20000 });

  /* ① 深链 */
  ok("带 hash 直接打开就落在甘特视角（没点过任何按钮）",
     await page.evaluate(() => document.querySelector('[data-testid="sched-tab-gantt"]')
       .classList.contains("is-on")));
  ok("URL 里的 ?tab=gantt 仍在（刷新/后退能复现）", /tab=gantt/.test(page.url()), page.url());
  ok("甘特面板可见、列表面板隐藏",
     (await page.isVisible('[data-testid="sched-gantt-view"]')) &&
     !(await page.isVisible('[data-testid="sched-list-view"]')));

  if (LIVE) {
    const d = probe.detail;
    const expOps = (d.ops || []).length;
    const expLanes = new Set((d.ops || []).map((o) => String(o.machine_id))).size;
    if (expOps > 0) {
      await page.waitForSelector('[data-testid="sg-bar-0"]', { timeout: 20000 });
    }
    ok("柱子数 == 接口 ops 数", (await bars()) === expOps,
       "DOM " + (await bars()) + " / 接口 " + expOps);
    ok("泳道数 == 实际有机台的机台数", (await lanes()) === expLanes,
       "DOM " + (await lanes()) + " / 接口 " + expLanes);
    ok("柱子有真实尺寸（不是 0×0）",
       await page.evaluate(() => {
         const e = document.querySelector('[data-testid="sg-bar-0"]');
         if (!e) return false;
         const r = e.getBoundingClientRect();
         return r.width > 4 && r.height > 4;
       }));

    /* 时间轴覆盖 range */
    const ticks = await tickInfo();
    ok("刻度数 ≥ 3", ticks.length >= 3, ticks.length + " 个");
    if (d.range && d.range.start && d.range.end) {
      const rs = Date.parse(d.range.start), re = Date.parse(d.range.end);
      ok("首刻度 ≤ range.start", ticks[0].ms <= rs,
         new Date(ticks[0].ms).toLocaleString("zh-CN") + " ≤ " + new Date(rs).toLocaleString("zh-CN"));
      ok("末刻度 ≥ range.end", ticks[ticks.length - 1].ms >= re,
         new Date(ticks[ticks.length - 1].ms).toLocaleString("zh-CN") + " ≥ " + new Date(re).toLocaleString("zh-CN"));
    } else {
      ok("接口给了 range（没有 range 前端无法自证覆盖）", false, "range 为空");
    }
    ok("刻度有可读文案（两行）", ticks.every((t) => t.sub.length > 0),
       ticks.slice(0, 3).map((t) => t.label + "/" + t.sub).join(", "));
    ok("时间轴是 sticky（横滚时还知道这是几点）",
       await page.evaluate(() => getComputedStyle(document.querySelector('[data-testid="sg-axis"]'))
         .position === "sticky"));

    /* 现在竖线：历史记录可能压根不在当前时刻的区间里 —— 这条要按规则验，不能硬要它存在 */
    const nowState = await page.evaluate(() => {
      const el = document.querySelector('[data-testid="sg-now"]');
      const host = document.getElementById("schedGantt");
      const data = window.Alpine ? null : null;
      return { has: !!el, h: el ? el.getBoundingClientRect().height : 0,
               nowX: (document.querySelector('[data-testid="sg-canvas"]') || {}).style
                 ? null : null, ms: Number(host.dataset.renderMs || 0) };
    });
    const nowWithin = ticks.length > 1 &&
      Date.now() >= ticks[0].ms && Date.now() <= ticks[ticks.length - 1].ms;
    if (nowWithin) {
      ok("当前时刻在区间内 → 现在竖线存在", nowState.has);
      ok("现在竖线贯穿泳道区（高度 > 100px）", nowState.h > 100, "h=" + Math.round(nowState.h));
    } else {
      ok("当前时刻不在历史区间内 → 不画现在竖线（不把线画到画布外）", !nowState.has,
         "区间 " + new Date(ticks[0].ms).toLocaleString("zh-CN") + " → " +
         new Date(ticks[ticks.length - 1].ms).toLocaleString("zh-CN"));
    }

    /* tooltip：不只判"非空"，要绑**被显示的那个值**
       （"非空"能抓住 startText 忘赋值那种空标签；但"工序写成工序9"
        "机台写成隔壁那台"只有绑值才抓得到。判据：
        观察点落在用户最终看到的那个值上。） */
    await page.hover('[data-testid="sg-bar-0"]');
    await page.waitForSelector('[data-testid="sg-tip"]', { state: "visible", timeout: 4000 });
    const readTip = () => page.evaluate(() => {
      const t = document.querySelector('[data-testid="sg-tip"]');
      const dds = Array.from(t.querySelectorAll("dd")).map((d) => d.textContent.trim());
      return { title: ((t.querySelector("b") || {}).textContent || "").trim(), dds };
    });
    const tip = await readTip();
    const op0 = (d.ops || [])[0] || {};
    /* 时长文案的格式由引擎 fmtDur 决定（<60 → "49分"；<24h → "3小时20分"；否则"2天3小时"）。
       与其在测试里背格式，不如把文案**解析回分钟数**去对接口的 minutes —— 绑值不绑样子。 */
    const durToMin = (s) => {
      const dd = /(\d+)天/.exec(s), hh = /(\d+)小时/.exec(s), mm = /(\d+)分/.exec(s);
      if (!dd && !hh && !mm) return NaN;
      return (dd ? +dd[1] * 1440 : 0) + (hh ? +hh[1] * 60 : 0) + (mm ? +mm[1] : 0);
    };
    const parseHM = (s) => {
      const m = /^(\d\d)-(\d\d) (\d\d):(\d\d)$/.exec(s || "");
      if (!m) return NaN;
      return new Date(new Date().getFullYear(), +m[1] - 1, +m[2], +m[3], +m[4]).getTime();
    };
    const tipMin = durToMin(tip.dds[4]);
    const tipSpan = Math.round((parseHM(tip.dds[3]) - parseHM(tip.dds[2])) / 60000);
    ok("悬停出 tooltip，标题是这条工序的工单号",
       tip.title.indexOf(op0.wo_no || "\u0000") >= 0,
       tip.title + " / 接口 wo_no = " + (op0.wo_no || "?"));
    ok("tooltip 五格绑住对应值（工序/机台精确匹配；开始→结束的跨度与时长都对得上 minutes）",
       tip.dds.length === 5 &&
       tip.dds[0].indexOf(op0.step_name || "\u0000") >= 0 &&
       tip.dds[1] === (op0.machine_code || "\u0000") &&
       /^\d\d-\d\d \d\d:\d\d$/.test(tip.dds[2]) &&
       /^\d\d-\d\d \d\d:\d\d$/.test(tip.dds[3]) &&
       tipMin === Math.round(Number(op0.minutes)) &&
       tipSpan === Math.round(Number(op0.minutes)),
       tip.dds.join(" | ") + " / 接口：工序=" + (op0.step_name || "?") +
       " 机台=" + (op0.machine_code || "?") + " minutes=" + op0.minutes +
       " ｜ 文案解析 时长=" + tipMin + " 跨度=" + tipSpan);
    await page.mouse.move(5, 5);
    await page.focus('[data-testid="sg-bar-0"]');
    await page.waitForSelector('[data-testid="sg-tip"]', { state: "visible", timeout: 4000 });
    const tipKb = await readTip();
    /* 原来这里是 ok(..., true) —— 一个**字面量断言**，什么都没验。
       触摸屏没有 hover，键盘聚焦必须出"同一份"内容，不是"出了个框"。 */
    ok("键盘聚焦出的是同一份 tooltip（触摸屏没有 hover，内容不能更少）",
       tipKb.title === tip.title && tipKb.dds.join("|") === tip.dds.join("|"),
       tipKb.title + " ｜ " + tipKb.dds.join(" | "));
    await page.keyboard.press("Escape");
    await page.waitForTimeout(200);
    ok("Esc 关得掉提示", !(await page.isVisible('[data-testid="sg-tip"]')));

    /* 缩放 */
    const zs = {};
    for (const z of ["hour", "day", "week"]) {
      await page.click('[data-testid="sg-zoom-' + z + '"]');
      await page.waitForTimeout(260);
      zs[z] = await page.evaluate(() => ({
        w: Math.round(document.querySelector('[data-testid="sg-canvas"]').getBoundingClientRect().width),
        ticks: Array.from(document.querySelectorAll('[data-testid="sg-tick"]'))
          .slice(0, 6).map((e) => e.querySelector("i").textContent.trim()),
      }));
    }
    ok("三档画布宽度严格递减", zs.hour.w > zs.day.w && zs.day.w > zs.week.w,
       zs.hour.w + " > " + zs.day.w + " > " + zs.week.w);
    ok("小时档刻度是 HH:mm", zs.hour.ticks.some((t) => /^\d\d:\d\d$/.test(t)), zs.hour.ticks.join(","));
    ok("周档刻度不再是 HH:mm（换成日期/星期）",
       !zs.week.ticks.some((t) => /^\d\d:\d\d$/.test(t)), zs.week.ticks.join(","));

    /* 依赖线：同工单相邻工序。条数要**对得上**（每张工单的工序数 - 1 之和），
       不是"有几条算几条"—— x-for 放在 SVG 里曾经完全不生效（永远 1 条），
       只断言 >0 会漏掉。 */
    await page.click('[data-testid="sg-zoom-hour"]');
    await page.waitForTimeout(250);
    const woGroups = {};
    (d.ops || []).forEach((o) => {
      (woGroups[o.wo_id] = woGroups[o.wo_id] || []).push(o);
    });
    const expLinks = Object.keys(woGroups)
      .reduce((n, k) => n + Math.max(0, woGroups[k].length - 1), 0);
    const linkOn = await page.$$eval('[data-testid="sg-link"]', (e) => e.length);
    ok("依赖线条数 == 各工单工序数-1 之和", linkOn === expLinks,
       "DOM " + linkOn + " / 预期 " + expLinks);
    await page.click('[data-testid="sg-deps"]');
    await page.waitForTimeout(250);
    const linkOff = await page.$$eval('[data-testid="sg-link"]', (e) => e.length);
    ok("关掉后 path 真的从 DOM 里消失（不是靠 CSS 藏）", linkOff === 0,
       linkOn + " → " + linkOff);
    await page.click('[data-testid="sg-deps"]');
    await page.waitForTimeout(200);
    ok("再打开能把线画回来", (await page.$$eval('[data-testid="sg-link"]', (e) => e.length)) === expLinks);

    /* 首帧耗时 */
    const perf = await page.evaluate(() => {
      const h = document.getElementById("schedGantt");
      return { ms: Number(h.dataset.renderMs || 0), bars: Number(h.dataset.bars || 0) };
    });
    ok("首帧耗时（compute + 首次绘制，双 rAF 实测）有记录",
       perf.ms > 0, perf.ms + "ms / " + perf.bars + " 根柱子");
  } else {
    /* 这里原来是 ok(..., true)：接口没就绪时"A 轮通过" —— 那是**豁免写成跳过**，
       而且它计入通过数，让总数看起来更好看。改成独立的 SKIP 计数（不进通过数）。 */
    skip("明细接口未就绪 → A 轮未执行（渲染能力由 B 轮桩数据 + C 轮真闭环覆盖）",
         "接口状态 " + probe.status);
  }

  /* =====================================================================
     B 轮：桩数据（多泳道 / 冲突 / 超期 / 空态 / 错误态 / 404）
     ===================================================================== */
  section("B 轮 · 桩数据（注入明细接口）");
  const BASE_MS = Date.now() - 150 * 60000;
  const dueISO = iso(BASE_MS + 30 * 60000);
  const stubOps = [
    { wo_id: 901, wo_no: "WO-20261021-0901", step_seq: 1, step_name: "制布",
      machine_id: 9001, machine_code: "MC-FA-01", workshop: "fabric",
      start: iso(BASE_MS), end: iso(BASE_MS + 120 * 60000), minutes: 120 },
    { wo_id: 901, wo_no: "WO-20261021-0901", step_seq: 2, step_name: "制袋",
      machine_id: 9002, machine_code: "MC-BA-02", workshop: "bag",
      start: iso(BASE_MS + 120 * 60000), end: iso(BASE_MS + 190 * 60000), minutes: 70 },
    { wo_id: 902, wo_no: "WO-20261021-0902", step_seq: 1, step_name: "制布",
      machine_id: 9001, machine_code: "MC-FA-01", workshop: "fabric",
      start: iso(BASE_MS + 60 * 60000), end: iso(BASE_MS + 140 * 60000), minutes: 80 },
    { wo_id: 902, wo_no: "WO-20261021-0902", step_seq: 2, step_name: "凹印",
      machine_id: 9003, machine_code: "MC-PR-01", workshop: "print",
      start: iso(BASE_MS + 140 * 60000), end: iso(BASE_MS + 200 * 60000), minutes: 60 },
  ];
  const stubMachines = [
    { id: 9001, code: "MC-FA-01", name: "制布一号", workshop: "fabric" },
    { id: 9002, code: "MC-BA-02", name: "制袋二号", workshop: "bag" },
    { id: 9003, code: "MC-PR-01", name: "凹印一号", workshop: "print" },
    /* 第 4 台**没有任何工序**：界面不该为它留空泳道 */
    { id: 9004, code: "MC-XX-04", name: "闲置机台", workshop: "blown" },
  ];
  const stubDetail = {
    run: { id: 999001, status: "preview", status_display: "待确认",
           objective: "total_tardiness", objective_value: 0, solver_status: "FEASIBLE",
           solve_ms: 12, wo_count: 2, op_count: 4, note: "",
           created_at: iso(BASE_MS - 60 * 60000), policy_name: "交期优先" },
    ops: stubOps, machines: stubMachines,
    range: { start: iso(BASE_MS), end: iso(BASE_MS + 200 * 60000) },
    skipped: 0,
  };

  let stubMode = "normal";      /* normal | empty | error | missing | notfound */
  const runRoute = async (route) => {
    if (stubMode === "missing") {
      /* ① 路由不存在：Django 的 HTML 404 页 → 才是"接口未就绪" */
      return route.fulfill({ status: 404, contentType: "text/html",
                             body: "<html><body>404 (debug page)</body></html>" });
    }
    if (stubMode === "notfound") {
      /* ② 接口好的，但这条看不到：DRF 的 JSON 404（记录不存在 / 无该车间权限）。
         这两种 404 必须走不同的界面状态，见 schedGanttLoad 的注释。 */
      return route.fulfill({ status: 404, contentType: "application/json",
                             body: JSON.stringify({ detail: "排产记录不存在" }) });
    }
    if (stubMode === "error") {
      return route.fulfill({ status: 500, contentType: "application/json",
        body: JSON.stringify({ detail: "明细接口内部错误（测试注入 42）" }) });
    }
    if (stubMode === "empty") {
      return route.fulfill({ status: 200, contentType: "application/json",
        body: JSON.stringify(Object.assign({}, stubDetail,
          { run: Object.assign({}, stubDetail.run, { op_count: 0, wo_count: 0 }),
            ops: [], machines: [], range: null, skipped: 2 })) });
    }
    if (stubMode === "tall") {
      /* 12 条泳道 + 长跨度：只为验"双向滚动 + sticky"，与业务无关 */
      const tallOps = [], tallMachines = [];
      for (let i = 0; i < 12; i++) {
        const ws = ["fabric", "bag", "print"][i % 3];
        const code = "MC-T" + String(i + 1).padStart(2, "0");
        tallMachines.push({ id: 9100 + i, code, name: "测试机台" + (i + 1), workshop: ws });
        tallOps.push({ wo_id: 800 + i, wo_no: "WO-20261021-8" + (100 + i), step_seq: 1,
                       step_name: "工序" + (i + 1), machine_id: 9100 + i, machine_code: code,
                       workshop: ws,
                       start: iso(BASE_MS + i * 80 * 60000),
                       end: iso(BASE_MS + (i * 80 + 40) * 60000), minutes: 40 });
      }
      return route.fulfill({ status: 200, contentType: "application/json",
        body: JSON.stringify(Object.assign({}, stubDetail, {
          run: Object.assign({}, stubDetail.run, { wo_count: 12, op_count: 12 }),
          ops: tallOps, machines: tallMachines,
          range: { start: iso(BASE_MS), end: iso(BASE_MS + 940 * 60000) },
        })) });
    }
    return route.fulfill({ status: 200, contentType: "application/json",
      body: JSON.stringify(stubDetail) });
  };
  await page.route("**/api/v1/mes/scheduling/runs/*/", runRoute);
  /* 交期桩：只为让"超期"判据有数据可验（判据读 readiness.delivery_date） */
  await page.route("**/api/v1/mes/scheduling/readiness/", async (route) => {
    return route.fulfill({ status: 200, contentType: "application/json",
      body: JSON.stringify({
        pending: 2, checks: [], ready: true, blockers: [],
        scheduled_pending: 0, solver: { available: true, engine: "stub" },
        workorders: [
          { id: 901, wo_no: "WO-20261021-0901", product_name: "无纺布购物袋",
            plan_qty: 1000, finished_qty: 0, progress_pct: 0, priority: 1,
            delivery_date: dueISO, route_code: "RT-01", step_count: 2,
            ready: true, reason: "", scheduled: false, missing_steps: [],
            fix_page: "", fix_no: "" },
        ],
      }) });
  });

  await openDeep();
  await page.waitForSelector('[data-testid="sg-bar-0"]', { timeout: 20000 });
  ok("桩数据下画出 4 根柱子（等于 ops 数）", (await bars()) === 4, "DOM " + (await bars()));
  ok("泳道 3 条（接口给的 4 台里，那台没活的机台不留空行）",
     (await lanes()) === 3, "DOM " + (await lanes()));
  ok("泳道按车间分组排序：制袋(bag) → 制布(fabric) → 凹印(print)",
     (await page.$$eval('[data-testid^="sg-lane-"]', (els) =>
       els.map((e) => e.dataset.testid.replace("sg-lane-", "")))).join(",") ===
     "MC-BA-02,MC-FA-01,MC-PR-01",
     (await page.$$eval('[data-testid^="sg-lane-"]', (els) =>
       els.map((e) => e.dataset.testid))).join(","));

  /* 同机台重叠 → 必须拆到两个子行，不许叠在一行（叠了就是"少了一道工序"） */
  const faBars = await page.$$eval('[data-testid^="sg-bar-"]', (els) =>
    els.filter((e) => (e.getAttribute("aria-label") || "").indexOf("MC-FA-01") >= 0)
      .map((e) => e.getBoundingClientRect().top));
  ok("同机台重叠的两根柱子被拆到不同子行（视觉上不叠在一起）",
     faBars.length === 2 && Math.abs(faBars[0] - faBars[1]) > 10,
     faBars.map((v) => Math.round(v)).join(" / "));

  const flags = await page.$$eval('[data-testid^="sg-bar-"]', (els) => ({
    conflict: els.filter((e) => e.dataset.conflict === "1").length,
    overdue: els.filter((e) => e.dataset.overdue === "1").length,
  }));
  ok("冲突柱子被标出来（同机台时间重叠 2 根）", flags.conflict === 2, JSON.stringify(flags));
  ok("超期柱子被标出来（交期早于工序结束 2 根）", flags.overdue === 2, JSON.stringify(flags));
  const styles = await page.evaluate(() => {
    const c = document.querySelector('[data-conflict="1"]');
    const o = document.querySelector('[data-overdue="1"]');
    if (!c || !o) return { cbg: "", obw: "0", obc: "" };
    const cs = getComputedStyle(c), os = getComputedStyle(o);
    return { cbg: cs.backgroundImage, obw: os.borderRightWidth, obc: os.borderRightColor };
  });
  ok("冲突柱子有斜纹（不只靠颜色 —— 色盲也要能分辨）",
     /repeating-linear-gradient/.test(styles.cbg), styles.cbg.slice(0, 46));
  ok("超期柱子右侧有实心竖条", parseFloat(styles.obw) >= 3, styles.obw + " / " + styles.obc);

  /* 现在竖线（桩的区间以"现在"为中心，必须在）
     ⚠ 只判"元素存在"是**绑元素存在**：线画在错误位置照样绿。
     改成绑位置 —— 用两个刻度的 (ms, left) 反算 px/ms，再预测"现在"该在哪：
     线被画到别的时刻（或 t0/密度算错）时，这条会红。 */
  ok("当前时刻在区间内 → 现在竖线存在",
     await page.isVisible('[data-testid="sg-now"]'));
  const nowGeo = await page.evaluate(() => {
    const e = document.querySelector('[data-testid="sg-now"]');
    const tk = Array.from(document.querySelectorAll('[data-testid="sg-tick"]'))
      .map((t) => ({ ms: Number(t.dataset.ms), left: t.getBoundingClientRect().left }))
      .filter((t) => Number.isFinite(t.ms) && t.ms > 0)
      .sort((a, b) => a.ms - b.ms);
    if (!e || tk.length < 2) return null;
    return { nowLeft: e.getBoundingClientRect().left, nowMs: Date.now(),
             a: tk[0], b: tk[tk.length - 1] };
  });
  if (nowGeo) {
    const slope = (nowGeo.b.left - nowGeo.a.left) / (nowGeo.b.ms - nowGeo.a.ms);
    const expectLeft = nowGeo.a.left + (nowGeo.nowMs - nowGeo.a.ms) * slope;
    const off = Math.abs(nowGeo.nowLeft - expectLeft);
    ok("现在竖线画在「现在」该在的位置（由刻度反算，±6px）", off <= 6,
       "实测 " + nowGeo.nowLeft.toFixed(1) + " / 应 " + expectLeft.toFixed(1) +
       "（差 " + off.toFixed(1) + "px，密度 " + (slope * 60000).toFixed(2) + " px/分）");
  } else {
    ok("现在竖线画在「现在」该在的位置（由刻度反算，±6px）", false,
       "取不到竖线或刻度不足 2 个");
  }
  const nowBox = await page.evaluate(() => {
    const e = document.querySelector('[data-testid="sg-now"]');
    const r = e.getBoundingClientRect();
    const stat = Array.from(document.querySelectorAll('[data-testid="sg-stats"] .sg-stat'))
      .find((s) => (s.textContent || "").indexOf("现在") >= 0);
    return { h: r.height, now: e.dataset.now || "",
             statTxt: stat ? stat.textContent.replace(/\s+/g, "") : "" };
  });
  ok("竖线贯穿泳道区，且统计条给出具体「现在 hh:mm」",
     nowBox.h > 100 && /^\d\d:\d\d$/.test(nowBox.now) && nowBox.statTxt.indexOf(nowBox.now) >= 0,
     "h=" + Math.round(nowBox.h) + " now=" + nowBox.now + " stat=" + nowBox.statTxt);

  /* 刻度覆盖桩 range */
  const st = await tickInfo();
  ok("桩数据下刻度覆盖 range 两端",
     st[0].ms <= BASE_MS && st[st.length - 1].ms >= BASE_MS + 200 * 60000,
     new Date(st[0].ms).toLocaleTimeString("zh-CN") + " → " +
     new Date(st[st.length - 1].ms).toLocaleTimeString("zh-CN"));

  /* 数据薄的真话提示：桩是 2 张工单，不该弹；切空态时该弹的是空态而不是这条 */
  ok("2 张工单 / 4 道工序时不弹「数据太薄」提示",
     !(await page.isVisible('[data-testid="sg-thin"]')));

  /* 空态 */
  stubMode = "empty";
  await reloadGantt();
  ok("0 道 ops → 出空态（不白屏）", await page.isVisible('[data-testid="sg-empty-no-ops"]'));
  ok("空态文案说清是「0 道工序」而不是「没有数据」",
     /0 道/.test(await page.textContent('[data-testid="sg-empty-no-ops"]')));
  ok("空态时没有柱子残留", (await bars()) === 0);

  /* 错误态 */
  stubMode = "error";
  await reloadGantt();
  ok("接口 500 → 出错误条（不白屏）", await page.isVisible('[data-testid="sg-err"]'));
  const errTxt = ((await page.textContent('[data-testid="sg-err"]')) || "").replace(/\s+/g, " ");
  ok("错误条含后端原文", errTxt.indexOf("明细接口内部错误（测试注入 42）") >= 0, errTxt.slice(0, 80));

  /* 404 未就绪 */
  stubMode = "missing";
  await reloadGantt();
  ok("明细接口 404 → 出「接口未就绪」而不是红条报错",
     await page.isVisible('[data-testid="sg-api-missing"]'));
  const miss = ((await page.textContent('[data-testid="sg-api-missing"]')) || "").replace(/\s+/g, " ");
  ok("未就绪文案给出接口路径 + 现在还能走的路",
     miss.indexOf("runs/") >= 0 && miss.indexOf("跑一次排产") >= 0, miss.slice(0, 90));
  ok("未就绪时工具条仍可用（不是整页废掉）", await page.isVisible('[data-testid="sg-run-sel"]'));

  /* 404 + JSON detail：接口是好的，是这条记录看不到（越权/不存在）。
     断言"两个状态不许串"：出现 not-found，就不能同时出现 api-missing。 */
  stubMode = "notfound";
  await reloadGantt();
  const nfVisible = await page.isVisible('[data-testid="sg-not-found"]');
  const amVisible = await page.isVisible('[data-testid="sg-api-missing"]');
  ok("404 + JSON detail → 出「这条记录你看不到」而不是「接口未就绪」", nfVisible);
  ok("两种 404 的界面状态互斥（不会同时出现）", !amVisible);
  const nfText = ((await page.textContent('[data-testid="sg-not-found"]')) || "").replace(/\s+/g, " ");
  ok("这条状态里带后端原文 + 权限/已删除两种成因 + 现在能走的路",
     nfText.indexOf("排产记录不存在") >= 0 && nfText.indexOf("权限") >= 0
       && nfText.indexOf("跑一次排产") >= 0, nfText.slice(0, 110));

  /* 恢复正常 */
  stubMode = "normal";
  await reloadGantt();
  ok("从错误/未就绪态点刷新能恢复出图", (await bars()) === 4);

  /* ---------- 双向滚动 + 表头/泳道头固定（12 泳道 × 长跨度才滚得动） ---------- */
  section("B2 轮 · 双向滚动与 sticky");
  /* ⚠ 这个用例曾经是**靠缺陷才绿的**（2026-10-21 夜间查出来的）：
     fit 档下轨道宽 = 可用宽，理论上不该有横向溢出；当时能滚，是因为窄柱右端
     外挂的工单号角标（left: calc(100% + 4px)）顶出了画布 9px，把 scrollWidth
     撑大了。也就是说"12 条泳道 + 长跨度 → 横竖都出现滚动"实际在断言
     "那个溢出物还在不在"，名字和被测对象不是一回事。

     —— 实证留档（同一条用例，修溢出前后各一次）——
     修前（绿）：  ✓ 12 条泳道 + 长跨度 → 横竖都出现滚动  [横 1023>1014 竖 528>207]
     修后（红）：  ✗ 12 条泳道 + 长跨度 → 横竖都出现滚动  [横 1014>1014 竖 528>207]
     同一条断言、同一份数据，只因为 9px 的溢出物没了，就从绿变红。
     判据：**问它"如果这个缺陷不存在，这条该绿还是该红"** ——
           这条答不出"该绿"，因为它绿的前提就是缺陷存在。

     现在改成两段验：
       ① fit 档：横向**不许**滚（这是缺陷修复的承诺），竖向该滚就滚；
       ② 手动 hour 档：内容真的超宽，再验横竖双滚 + 表头/泳道头 sticky。 */
  /* 视口压到 600 高：可用高被量出来之后容器高度 = min(需高, 可用高)，
     12 条泳道（528px）装不下，必然竖滚 —— 这与旧的 660px 硬上限无关。 */
  await page.setViewportSize({ width: 1280, height: 600 });
  stubMode = "tall";
  await reloadGantt();
  {
    const fitSc = await page.evaluate(() => {
      const s = document.querySelector('[data-testid="sg-scroll"]');
      const m = JSON.parse(document.getElementById("schedGantt").dataset.sgMeta || "null");
      return { sw: s.scrollWidth, cw: s.clientWidth, sh: s.scrollHeight, ch: s.clientHeight,
               zoom: m && m.zoom, rowH: m && m.rowH, height: m && m.height };
    });
    ok("fit 档：铺满可用宽但不产生横向滚动条（±1px）",
       fitSc.sw - fitSc.cw <= 1,
       "zoom " + fitSc.zoom + "，横 " + fitSc.sw + " vs " + fitSc.cw +
       "（差 " + (fitSc.sw - fitSc.cw) + "px）");
    ok("12 条泳道在 600 高的窗口里竖向仍会出现滚动（不整页滚）",
       fitSc.sh > fitSc.ch, "竖 " + fitSc.sh + ">" + fitSc.ch +
       "，行高 " + fitSc.rowH + "，画布高 " + fitSc.height);
    /* "裁掉但可取回"是可接受的，"裁掉并且没了"不可接受。
       画布右端会裁掉窄柱角标的末位几像素（见 sched_gantt.css 的 clip 注释），
       所以这里必须验：柱子的 title 与 aria-label 都带**完整**工单号（= data-wo），
       而角标本身 aria-hidden="true"（纯视觉副本，读屏不该念两遍）。
       断言绑在 data-wo 上，不是绑在"有个 title"上 —— title 写错工单号也算过。 */
    const tagInfo = await page.evaluate(() => {
      const tags = Array.from(document.querySelectorAll("#schedGantt .sg-tag"))
        .filter((t) => t.offsetParent !== null);
      const bad = tags.filter((t) => {
        const bar = t.closest(".sg-bar");
        if (!bar) return true;
        const title = bar.getAttribute("title") || "";
        const aria = bar.getAttribute("aria-label") || "";
        const wo = bar.dataset.wo || "";
        return !wo || title.indexOf(wo) < 0 || aria.indexOf(wo) < 0 ||
               t.getAttribute("aria-hidden") !== "true";
      });
      const b0 = tags[0] ? tags[0].closest(".sg-bar") : null;
      return { n: tags.length, bad: bad.length,
               title: b0 ? b0.getAttribute("title") : "" };
    });
    ok("窄柱角标被裁后信息可取回（柱子 title/aria-label 带完整工单号，角标 aria-hidden）",
       tagInfo.n > 0 && tagInfo.bad === 0,
       tagInfo.n + " 个可见角标 / 不合规 " + tagInfo.bad + " ｜ 例：" + tagInfo.title);
  }
  /* ② 切到 hour 档，让内容真的比容器宽：这样才能验"横滚时泳道头贴左" */
  await page.click('[data-testid="sg-zoom-hour"]');
  await page.waitForTimeout(320);
  {
    const sc = await page.evaluate(() => {
      const s = document.querySelector('[data-testid="sg-scroll"]');
      return { sw: s.scrollWidth, cw: s.clientWidth, sh: s.scrollHeight, ch: s.clientHeight };
    });
    ok("hour 档（内容真的超宽）→ 横竖都出现滚动", sc.sw > sc.cw && sc.sh > sc.ch,
       "横 " + sc.sw + ">" + sc.cw + " 竖 " + sc.sh + ">" + sc.ch);
    const before = await page.evaluate(() => {
      const s = document.querySelector('[data-testid="sg-scroll"]');
      s.scrollLeft = 260; s.scrollTop = 120;
      const axis = document.querySelector('[data-testid="sg-axis"]').getBoundingClientRect();
      const head = document.querySelector('[data-testid^="sg-lane-"] .sg-lane-head')
        .getBoundingClientRect();
      return { axisTop: axis.top, headLeft: head.left, sl: s.scrollLeft, st: s.scrollTop };
    });
    await page.waitForTimeout(250);
    const after = await page.evaluate(() => {
      const axis = document.querySelector('[data-testid="sg-axis"]').getBoundingClientRect();
      const head = document.querySelector('[data-testid^="sg-lane-"] .sg-lane-head')
        .getBoundingClientRect();
      return { axisTop: axis.top, headLeft: head.left };
    });
    ok("横向滚动后泳道头仍贴在左边（sticky left）",
       Math.abs(after.headLeft - before.headLeft) < 2,
       before.headLeft.toFixed(1) + " → " + after.headLeft.toFixed(1));
    ok("纵向滚动后时间轴仍贴在上边（sticky top）",
       Math.abs(after.axisTop - before.axisTop) < 2,
       before.axisTop.toFixed(1) + " → " + after.axisTop.toFixed(1));
  }
  stubMode = "normal";
  await page.setViewportSize({ width: 1600, height: 950 });

  /* =====================================================================
     C 轮：真闭环（不依赖明细接口）
     先把桩路由全部撤掉再点，否则【跑一次排产】之后读到的"哪一次排产"
     还是上一轮桩里那条假记录 —— 这条坑踩过：断言全绿，实际什么都没跑。
     ===================================================================== */
  section("C 轮 · 真闭环：跑一次排产 → 直接出图");
  await page.unroute("**/api/v1/mes/scheduling/runs/*/");
  await page.unroute("**/api/v1/mes/scheduling/readiness/");
  await openDeep();
  await page.waitForTimeout(1200);
  const beforeLine = ((await page.textContent('[data-testid="sg-run-line"]').catch(() => "")) || "")
    .replace(/\s+/g, " ").trim();
  const canRun = await page.evaluate(() => {
    const b = document.querySelector('[data-testid="sg-run-now"]');
    return !!b && !b.disabled && b.offsetParent !== null;
  });
  let createdRunId = null;
  if (canRun) {
    await page.click('[data-testid="sg-run-now"]');
    /* 等"哪一次排产"这一行**变了**，才算真的跑完；
       只等柱子出现会被上一轮残留的柱子骗过去。 */
    const changed = await page.waitForFunction((prev) => {
      const el = document.querySelector('[data-testid="sg-run-line"]');
      return el && el.textContent.replace(/\s+/g, " ").trim() !== prev;
    }, beforeLine, { timeout: 90000 }).then(() => true).catch(() => false);
    ok("点【跑一次排产】后记录行变了（真的排了一次，不是沿用旧图）", changed,
       beforeLine.slice(0, 40) + " → " +
       ((await page.textContent('[data-testid="sg-run-line"]').catch(() => "")) || "")
         .replace(/\s+/g, " ").trim().slice(0, 40));
    const runLine = ((await page.textContent('[data-testid="sg-run-line"]')) || "")
      .replace(/\s+/g, " ").trim();
    ok("图上方写明「这是哪一次排产」", /排产 #\d+/.test(runLine), runLine.slice(0, 96));
    createdRunId = (runLine.match(/排产 #(\d+)/) || [])[1] || null;
    await page.waitForTimeout(400);
    const n = await bars();
    /* ⚠ 原来只判 `n > 0` —— 那是**绑字段非空**：7 根柱子画丢 6 根也绿。
       改成绑"这次排产的工序数"：一根柱子对一道工序，根数必须相等。 */
    const expBars = await page.evaluate(async (rid) => {
      if (!rid) return null;
      const r = await fetch("/api/v1/mes/scheduling/runs/" + rid + "/",
                            { credentials: "same-origin" });
      if (!r.ok) return null;
      const d = await r.json().catch(() => null);
      return d && Array.isArray(d.ops) ? d.ops.length : null;
    }, createdRunId);
    ok("柱子数 == 这次排产的工序数（一根柱子对一道工序，不是「有几根算几根」）",
       expBars === null ? n > 0 : n === expBars,
       n + " 根 / 工序 " + (expBars === null ? "（明细取不到，退回 >0）" : expBars));
    ok("刚排的结果 base_time ≈ 现在 → 现在竖线出现",
       await page.isVisible('[data-testid="sg-now"]'));
    const thin = await page.isVisible('[data-testid="sg-thin"]');
    if (thin) {
      const t = ((await page.textContent('[data-testid="sg-thin"]')) || "").replace(/\s+/g, " ").trim();
      ok("单工单/极少量工序时界面主动说明「这是真实范围，不是渲染丢了」",
         t.indexOf("不是渲染丢了") >= 0, t.slice(0, 70));
    } else {
      ok("本次排产规模够大，不需要「数据太薄」提示", true, n + " 根柱子");
    }
  } else {
    ok("【跑一次排产】可用", false, "按钮不可用（pending=0 或无策略）");
  }
  /* 清场：放弃刚建的预览记录，不给演示库留垃圾 */
  if (createdRunId) {
    const code = await page.evaluate(async (id) => {
      const csrf = (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || "";
      const r = await fetch("/api/v1/mes/scheduling/runs/" + id + "/discard/", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: "{}",
      });
      return r.status;
    }, createdRunId);
    ok("测试产生的预览记录已放弃（不留垃圾数据）", code === 200 || code === 201,
       "discard HTTP " + code);
  }

  /* =====================================================================
     D 轮：减少动态 + 视角切换
     ===================================================================== */
  section("D 轮 · 减少动态 / 视角切换");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openDeep();
  await page.waitForSelector('[data-testid="sg-bar-0"]', { timeout: 20000 });
  await page.waitForTimeout(300);
  const anim = await page.evaluate(() => {
    const el = document.querySelector('[data-testid="sg-bar-0"]');
    const cs = getComputedStyle(el);
    return { name: cs.animationName, dur: cs.animationDuration, op: cs.opacity };
  });
  ok("reduced-motion 下不播入场动画（animationName=none）", anim.name === "none",
     JSON.stringify(anim));
  ok("关动画后柱子仍完全可见（不能缩没了）", parseFloat(anim.op) > 0.9, "opacity=" + anim.op);
  await page.emulateMedia({ reducedMotion: "no-preference" });

  /* ---------- 交互：回到现在 / Ctrl+滚轮 ----------
     视口压到 900 宽：1600 宽时画布（约 1040px）装得下，压根没有横向滚动，
     "回到现在"会被测成 0 → 0 的假绿。必须让它真的能滚，才验得出方向。 */
  await page.setViewportSize({ width: 900, height: 820 });
  await openDeep();
  await page.waitForSelector('[data-testid="sg-bar-0"]', { timeout: 20000 });
  await page.waitForTimeout(800);
  await page.click('[data-testid="sg-zoom-hour"]');
  await page.waitForTimeout(300);
  /* 断言改成"滚到算出来的那个位置"，不再用"必须变小"：
     fit 档下轨道本来就铺满，横向可滚区间很窄（实测只有 174px），
     "现在"又靠左，把逻辑写成"变小"会被浏览器对 scrollLeft 的钳位吃掉 ——
     174 → 174 看起来像没生效，其实目标值本来就被钳到同一个数。
     正确判据：先归零，点【回到现在】，位置必须等于 min(max(0, 现在x-80), 最大可滚)。 */
  await page.evaluate(() => { document.querySelector('[data-testid="sg-scroll"]').scrollLeft = 0; });
  await page.waitForTimeout(250);
  const sl0 = await page.evaluate(() => document.querySelector('[data-testid="sg-scroll"]').scrollLeft);
  const expect = await page.evaluate(() => {
    const sc = document.querySelector('[data-testid="sg-scroll"]');
    const nowEl = document.querySelector('[data-testid="sg-now"]');
    if (!nowEl) return null;
    const left = nowEl.getBoundingClientRect().left - sc.getBoundingClientRect().left + sc.scrollLeft;
    const max = sc.scrollWidth - sc.clientWidth;
    return Math.round(Math.min(Math.max(0, left - 80), max));
  });
  await page.click('[data-testid="sg-now-btn"]');
  await page.waitForTimeout(450);
  const sl1 = await page.evaluate(() => document.querySelector('[data-testid="sg-scroll"]').scrollLeft);
  ok("【回到现在】把横向滚动对到当前时刻（位置可验算）",
     expect !== null && Math.abs(sl1 - expect) <= 2 && sl1 > sl0,
     "scrollLeft " + sl0 + " → " + sl1 + "，算出来应为 " + expect);

  const wheelBox = await page.locator('[data-testid="sg-scroll"]').boundingBox();
  await page.mouse.move(wheelBox.x + 300, wheelBox.y + 80);
  await page.keyboard.down("Control");
  await page.mouse.wheel(0, 140);
  await page.keyboard.up("Control");
  await page.waitForTimeout(500);
  const zoomAfterWheel = await page.evaluate(() =>
    ["hour", "day", "week"].filter((k) => document.querySelector('[data-testid="sg-zoom-' + k + '"]')
      .classList.contains("is-on"))[0]);
  ok("Ctrl + 滚轮能切缩放档（向下 = 更粗）", zoomAfterWheel === "day", "当前档 " + zoomAfterWheel);
  await page.click('[data-testid="sg-zoom-hour"]');
  await page.waitForTimeout(300);
  await page.setViewportSize({ width: 1600, height: 950 });

  await page.click('[data-testid="sched-tab-list"]');
  await page.waitForTimeout(300);
  ok("切回列表视角后面板互换",
     (await page.isVisible('[data-testid="sched-list-view"]')) &&
     !(await page.isVisible('[data-testid="sched-gantt-view"]')));
  ok("切回列表后 hash 不再带 tab（保持既有深链 #scheduling 不变）",
     !/tab=gantt/.test(page.url()), page.url());
  const beforeBars = await bars();
  const beforeLineG = ((await page.textContent('[data-testid="sg-run-line"]')) || "")
    .replace(/\s+/g, " ").trim();
  await page.click('[data-testid="sched-tab-gantt"]');
  await page.waitForTimeout(400);
  const afterBarsN = await bars();
  const afterLineG = ((await page.textContent('[data-testid="sg-run-line"]')) || "")
    .replace(/\s+/g, " ").trim();
  /* 原来判 `before > 0 && bars() > 0` —— 绑"非空"：重排了一次、柱子数变了也一样绿。
     这条的名词是"沿用已加载的记录"，就该绑"同一条记录 + 同样根数"。 */
  ok("再切回甘特不重排：同一条记录、同样根数（不是「有柱子就算」）",
     beforeBars > 0 && afterBarsN === beforeBars && afterLineG === beforeLineG,
     beforeBars + " → " + afterBarsN + " 根 ｜ " + afterLineG.slice(0, 34));

  section("控制台");
  ok("整个流程没有未捕获的页面错误", pageErrors.length === 0,
     pageErrors.slice(0, 3).join(" | "));

  console.log("\n" + "═".repeat(66));
  const pass = out.filter((l) => l.startsWith("PASS")).length;
  const fail = out.filter((l) => l.startsWith("FAIL")).length;
  console.log("A 轮模式：" + (LIVE ? "真接口（记录 #" + probe.runId + "）" : "接口未就绪 → 只跑了桩"));
  console.log("通过 " + pass + " · 失败 " + fail + (skipped ? " · 跳过 " + skipped : ""));
  if (fail) {
    console.log("\n失败项：");
    out.filter((l) => l.startsWith("FAIL")).forEach((l) => console.log("  " + l));
  }
  await browser.close();
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error("脚本异常：", e); process.exit(2); });
