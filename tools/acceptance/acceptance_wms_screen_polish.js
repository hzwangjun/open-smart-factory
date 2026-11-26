/* 仓库大屏 · 滚动条配色 / 列表自动滚动 / 趋势图尺寸 验收（2026-10-21）

   ## 三条用户报的问题
   1. 夜间模式下「最近出入库单据」的滚动条是系统默认的白条 → 与深色底不搭
   2. 这个列表要"滚起来，有点动感"（挂墙大屏没人操作鼠标）
   3. 「近 7 天出入库」柱状图刷新几次就缩成一小块（第一次进来是正常的）

   ## 判据怎么定
   1. 不靠肉眼：读 `scrollbar-color` 的计算值，必须不是 `auto`
      （auto = 浏览器用系统默认配色，正是白条的来源）
   2. 不靠"看起来在动"：连续采样 scrollTop，必须真的在增长；
      并且**鼠标悬停时要停**（正在读某一条时被滚走 = 功能性的错，不是美观问题）
   3. 尺寸不靠截图比：读 canvas 像素宽度，必须接近容器宽度；
      再把容器临时压窄/放开，验证它**跟着变** —— 这正是"刷新几次就缩小"的根因
      （ECharts 只在 resize() 时重算尺寸，而原来没有任何人调它）
   4. 切页后 RAF 必须停 —— 但这条是**否定性断言**，必须先证明"它曾经跑起来过"，
      否则"从来没启动"和"启动后被正确停掉"在断言上长得一模一样（假绿）。
      走 SPA（/app/#wms_screen）：独立页没有客户端路由，`location.hash` 根本不切视图，
      DOM 当然不卸载 —— 这条以前红过，错在测试自己走错入口，不是产品缺陷。
   5. 新增数据要自己滚起来（客户原话：大屏挂墙没人操作滚动条）。
      同样按"先正后负"两步：新增 → 回顶重滚；同数据再加载（模拟 30s 轮询）→ 不许回顶。
      负向那条是本组重点：轮询每次把位置冲回顶部的话，用户永远只看得到前 6 条，
      而失效当场肉眼看完全正常（列表照样在动），只有断言抓得住。
*/
const { chromium } = require("playwright");
const BASE = process.env.WS_BASE || "http://127.0.0.1:8811";
const out = [];
const ok = (n, c, x) => { out.push((c ? "PASS " : "FAIL ") + n + (x ? "  [" + x + "]" : "")); return c; };

(async () => {
  const b = await chromium.launch({ args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
  const page = await (await b.newContext({ viewport: { width: 1600, height: 900 } })).newPage();
  const errs = [];
  page.on("pageerror", (e) => errs.push(e.message));

  await page.goto(BASE + "/login/", { waitUntil: "domcontentloaded" });
  await page.fill('input[name="username"]', "zz_probe");
  await page.fill('input[name="password"]', "probe!2026");
  await Promise.all([page.waitForNavigation({ waitUntil: "domcontentloaded" }).catch(() => {}),
                     page.click('button[type="submit"], input[type="submit"]')]);

  await page.goto(BASE + "/app/wms-screen/", { waitUntil: "networkidle" });
  await page.waitForTimeout(3500);

  /* ---------- 1. 滚动条配色 ---------- */
  const sb = await page.evaluate(() => {
    const el = document.getElementById("wsRecList").parentElement;
    const cs = getComputedStyle(el);
    return { cls: el.className, color: cs.scrollbarColor, width: cs.scrollbarWidth };
  });
  ok("① 单据列表的滚动容器是 .ws-bd", /\bws-bd\b/.test(sb.cls), sb.cls);
  ok("① scrollbar-color 不是 auto（auto = 系统白条）",
     sb.color && sb.color !== "auto", "scrollbar-color=" + sb.color);
  ok("① scrollbar-width 是 thin（深色底上细条不抢视线）",
     sb.width === "thin", "scrollbar-width=" + sb.width);

  /* ---------- 2. 列表自动滚动 ---------- */
  const box = await page.evaluate(() => {
    const el = document.getElementById("wsRecList").parentElement;
    return { overflow: el.scrollHeight - el.clientHeight, top: el.scrollTop };
  });
  ok("② 列表内容确实溢出（否则自动滚动无从验证）", box.overflow > 8, "溢出 " + box.overflow + "px");

  await page.waitForTimeout(2600);   // 跨过"进场先停 0.8s"
  const t0 = await page.evaluate(() => document.getElementById("wsRecList").parentElement.scrollTop);
  await page.waitForTimeout(2200);
  const t1 = await page.evaluate(() => document.getElementById("wsRecList").parentElement.scrollTop);
  ok("② 没有人为操作时列表自己在往下滚", t1 > t0 + 10,
     "scrollTop " + Math.round(t0) + " → " + Math.round(t1) +
     "（2.2s 走了 " + Math.round(t1 - t0) + "px）");

  /* 速度检查：26px/s 的设计值，允许 ±40% 偏差（截图/调度会抖动） */
  const speed = (t1 - t0) / 2.2;
  ok("② 滚动速度在可读区间（约 26px/s，允许 15~40）",
     speed > 15 && speed < 40, speed.toFixed(1) + "px/s");

  /* 悬停必须暂停 */
  const listBox = await page.evaluate(() => {
    const r = document.getElementById("wsRecList").parentElement.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
  });
  await page.mouse.move(listBox.x, listBox.y);
  await page.waitForTimeout(300);
  const h0 = await page.evaluate(() => document.getElementById("wsRecList").parentElement.scrollTop);
  await page.waitForTimeout(1800);
  const h1 = await page.evaluate(() => document.getElementById("wsRecList").parentElement.scrollTop);
  ok("② 鼠标停在列表上时暂停滚动（正在读某一条，不许被滚走）",
     Math.abs(h1 - h0) <= 2, "悬停 1.8s 位移 " + Math.round(Math.abs(h1 - h0)) + "px");

  /* 移开之后要恢复 */
  await page.mouse.move(10, 10);
  await page.waitForTimeout(2200);   // 让位 1.2s + 再跑一会
  const r1 = await page.evaluate(() => document.getElementById("wsRecList").parentElement.scrollTop);
  await page.waitForTimeout(1500);
  const r2 = await page.evaluate(() => document.getElementById("wsRecList").parentElement.scrollTop);
  ok("② 鼠标移开后恢复自动滚动", r2 > r1 + 5, "scrollTop " + Math.round(r1) + " → " + Math.round(r2));

  /* ---------- 3. 趋势图尺寸 ---------- */
  const chart0 = await page.evaluate(() => {
    const el = document.getElementById("wsChart");
    const cv = el.querySelector("canvas");
    return {
      elW: el.clientWidth, elH: el.clientHeight,
      cvW: cv ? cv.width : 0, cvH: cv ? cv.height : 0,
    };
  });
  ok("③ 画布宽度贴合容器（不是卡在 150px 下限）",
     chart0.cvW >= chart0.elW - 8,
     "容器 " + chart0.elW + "px / 画布 " + chart0.cvW + "px");

  /* 关键：容器变窄再放开，画布必须跟着走。
     改之前没有任何 resize 调用，画布一旦小过就永远小 —— 这就是"刷新几次就缩小"。 */
  await page.evaluate(() => { document.getElementById("wsChart").style.width = "140px"; });
  await page.waitForTimeout(500);
  const narrow = await page.evaluate(() => {
    const cv = document.querySelector("#wsChart canvas");
    return cv ? cv.width : 0;
  });
  await page.evaluate(() => { document.getElementById("wsChart").style.width = ""; });
  await page.waitForTimeout(600);
  const wide = await page.evaluate(() => {
    const cv = document.querySelector("#wsChart canvas");
    return cv ? cv.width : 0;
  });
  ok("③ 容器被压窄时画布跟着窄（证明尺寸是实时的）", narrow < chart0.cvW * 0.8,
     "画布 " + chart0.cvW + " → " + narrow);
  ok("③ 容器放开后画布恢复满宽（这条就是'刷新几次就缩小'的根因修复）",
     wide >= chart0.elW - 8, "画布恢复 " + wide + "px / 容器 " + chart0.elW + "px");

  /* 动效开关是开着的（用户要求"图表内容动起来"） */
  const anim = await page.evaluate(() => {
    const inst = window.echarts && window.echarts.getInstanceByDom
      ? window.echarts.getInstanceByDom(document.getElementById("wsChart")) : null;
    if (!inst) return null;
    const o = inst.getOption();
    return { animation: o.animation, dur: o.animationDuration, upd: o.animationDurationUpdate };
  });
  ok("③ 柱状图开着入场动画（animation=true）", !!anim && anim.animation !== false,
     anim ? JSON.stringify(anim) : "取不到实例");
  ok("③ 数值更新时用短过渡（不是每 30s 重播一次入场）",
     !!anim && anim.upd > 0 && anim.upd < 500, anim ? "update=" + anim.upd + "ms" : "");

  /* ================= 切到 SPA 环境 =================
     ④⑤ 两组必须走 SPA：切页后"DOM 卸载 / RAF 停 / 容器释放"是 SPA 才有的路径。
     独立页（/app/wms-screen/）没有客户端路由，改 hash 不切视图 —— 那是早先
     第④组假红的原因，不是产品缺陷。 */
  const recBox = () => page.evaluate(() => {
    const b = document.getElementById("wsRecList");
    const el = b && b.parentElement;
    return el ? { top: Math.round(el.scrollTop), overflow: Math.round(el.scrollHeight - el.clientHeight) } : null;
  });
  const dbg = () => page.evaluate(() => window.WmsScreen.debug().autoScroll);

  await page.goto(BASE + "/app/#wms_screen", { waitUntil: "networkidle" });
  await page.waitForSelector("#wmsScreen", { timeout: 15000 });
  /* 等自动滚动真的转起来（raf>0），而不是靠固定 sleep 猜 */
  await page.waitForFunction(
    () => !!(window.WmsScreen && window.WmsScreen.debug().autoScroll.raf > 0),
    null, { timeout: 15000 });

  /* ---------- 4. 切页后 RAF 必须停 ---------- */
  /* 前置锚点（必须有）：先证明"进屏后自动滚动确实启动了"。
     没有这条，下面"raf === 0"会因为"压根没启动过"而假绿 ——
     否定性断言的第一要求是前提成立过。 */
  const preUnmount = await dbg();
  ok("④ 前置锚点：SPA 内大屏已挂载、自动滚动确实启动过（raf>0 且已绑容器）",
     preUnmount.raf > 0 && preUnmount.connected === true && preUnmount.scrollTop !== null,
     JSON.stringify(preUnmount));

  await page.evaluate(() => { location.hash = "#home"; });
  await page.waitForSelector("#wmsScreen", { state: "detached", timeout: 15000 }).catch(() => {});
  const after = await page.evaluate(() => ({
    screenGone: !document.getElementById("wmsScreen"),
    hash: location.hash,
    dbg: window.WmsScreen.debug(),
  }));
  ok("④ 切页后大屏 DOM 已卸载（走 SPA 路由，不是整页导航）",
     after.screenGone === true, "hash=" + after.hash + " #wmsScreen=" + (after.screenGone ? "已移除" : "仍在"));
  /* 比"DOM 没了"更要紧的是循环真的停了：DOM 被删而 RAF 还活着的话，
     回调每帧对着 null 干活，进一次大屏多一条 —— 这是本项目的惯犯。
     用探针读内部状态，不靠"看起来没卡"。 */
  ok("④ 切页后自动滚动的 RAF 已停、容器已释放",
     after.dbg.autoScroll.raf === 0 && after.dbg.autoScroll.scrollTop === null &&
     after.dbg.autoScroll.connected === false,
     JSON.stringify(after.dbg.autoScroll));

  /* ---------- 5. 有新增数据也要自己滚动起来 ----------
     真实路径：30s 轮询 / 手动刷新都会调 load()；内容变了 → 回顶部重滚一轮，
     让挂墙屏前的人看见"刚进来一条"。这里用 WmsScreen.mount()（已 started 时
     它就是再调一次 load()）触发一次真实加载，不为此新增测试专用 API。 */
  await page.evaluate(() => { location.hash = "#wms_screen"; });
  await page.waitForSelector("#wmsScreen", { timeout: 15000 });
  await page.waitForFunction(
    () => !!(window.WmsScreen && window.WmsScreen.debug().autoScroll.raf > 0),
    null, { timeout: 15000 });
  /* 让自动滚动自己走到中段（不手动设 scrollTop：那样测的是"我设得动"，不是"它在动"） */
  await page.waitForFunction(
    () => {
      const b = document.getElementById("wsRecList");
      return !!(b && b.parentElement && b.parentElement.scrollTop > 80);
    }, null, { timeout: 25000 });
  const pre5 = await dbg();
  const pre5Box = await recBox();
  /* 前置锚点：现在确实不在顶部，否则"回到顶部"无从证明 */
  ok("⑤ 前置锚点：列表已被自动滚动带到中段（不在顶部，'回到顶部'才可证）",
     pre5Box.top > 80 && pre5.paused === false, "scrollTop=" + pre5Box.top + " px");

  /* 拦截接口：把假单据 unshift 到 orders.recent 最前面。
     只改这一条数据，其余字段照抄真实响应的结构（order_type / order_type_display /
     order_no / status / status_display / qty / at）。
     ⚠ 改好的 body 缓存复用：若每次请求都再 unshift 一条，第二次响应就和第一次
     不一样，负向断言会被"内容又变了"这个正常行为带红 —— 那是测试自己造的假红。 */
  const FAKE_NO = "WS-TEST-NEW-1";
  let injectedBody = null;
  await page.route("**/api/v1/wms/dashboard/", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    if (!injectedBody) {
      const resp = await route.fetch();
      const j = await resp.json();
      const recent = (j.orders && j.orders.recent) || [];
      j.orders.recent = [{
        order_type: "inbound",
        order_type_display: "入库单",
        order_no: FAKE_NO,
        status: "done",
        status_display: "已完成",
        qty: 888,
        at: "2026-10-21T09:00:00",
      }].concat(recent);
      injectedBody = JSON.stringify(j);
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: injectedBody });
  });

  const baseRestarts = pre5.restarts;
  await page.evaluate(() => { window.WmsScreen.mount(); });   // 已 started → 再走一次真实 load()
  await page.waitForFunction((no) => {
    const first = document.querySelector("#wsRecList .it .no");
    return !!(first && first.textContent.trim() === no);
  }, FAKE_NO, { timeout: 15000 });

  const inj = await page.evaluate(() => {
    const b = document.getElementById("wsRecList");
    const first = document.querySelector("#wsRecList .it .no");
    return {
      firstNo: first ? first.textContent.trim() : null,
      top: b && b.parentElement ? Math.round(b.parentElement.scrollTop) : null,
      dbg: window.WmsScreen.debug().autoScroll,
    };
  });
  /* 前置锚点：注入确实生效了。没有这条，"restarts +1"可能是别的原因引起的 */
  ok("⑤ 前置锚点：新单据已排在列表第一条（注入生效）",
     inj.firstNo === FAKE_NO, "第一条 = " + inj.firstNo);
  ok("⑤ 内容变化后回到顶部重滚一轮（restarts +1）",
     inj.dbg.restarts === baseRestarts + 1,
     "restarts " + baseRestarts + " → " + inj.dbg.restarts);
  ok("⑤ 新内容出现时 scrollTop 回到顶部附近（≤4px）",
     inj.top !== null && inj.top <= 4, "scrollTop=" + inj.top + " px");

  /* 回顶之后还要**继续滚**：新内容停在顶部不动等于"看见第一条、再也看不到后面" */
  await page.waitForTimeout(1000);   // 跨过"新内容先停 0.8s"
  const g0 = (await recBox()).top;
  await page.waitForTimeout(1200);
  const g1 = (await recBox()).top;
  ok("⑤ 回到顶部后继续往下滚（不是停在那里）", g1 > g0 + 10,
     "scrollTop " + g0 + " → " + g1 + "（1.2s 走了 " + (g1 - g0) + "px）");

  /* ---- 负向：同样的数据再加载一次（模拟 30s 轮询），不许把位置冲回顶部 ----
     失效表现：列表照样在动、界面毫无异常，但每 30s 被打回第一条 ——
     用户永远只看得到前 6 条，自动滚动等于白装。只有断言能抓住。 */
  const before2 = await page.evaluate(() => {
    const b = document.getElementById("wsRecList");
    return {
      top: b && b.parentElement ? Math.round(b.parentElement.scrollTop) : null,
      dbg: window.WmsScreen.debug().autoScroll,
    };
  });
  ok("⑤ 负向前置锚点：第二次加载之前列表确实已离开顶部（否则'没回顶'不可证）",
     before2.top !== null && before2.top > 4, "scrollTop=" + before2.top + " px");

  /* 采"这一次加载期间 scrollTop 的最小值"。
     为什么不能只在 1.2s 后采一个终值：若错误地回顶，scrollTop 会先被冲到 0，
     然后自动滚动立刻又往下走 —— 1.2s 后已经爬回 9px 左右，"终值 > 4"照样绿。
     这个假绿我第一次写就撞上了（变异自证时暴露：restarts 那条红了，这条却绿着）。
     最小值采样才是"有没有被冲回顶部"的直接证据。 */
  await page.evaluate(() => {
    const b = document.getElementById("wsRecList");
    const el = b && b.parentElement;
    window.__qaMinTop = el ? Math.round(el.scrollTop) : null;
    window.__qaMinRun = true;
    const tick = () => {
      if (el) {
        const t = Math.round(el.scrollTop);
        if (window.__qaMinTop === null || t < window.__qaMinTop) window.__qaMinTop = t;
      }
      if (window.__qaMinRun) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });

  await page.evaluate(() => { window.WmsScreen.mount(); });   // 同样数据再加载一次
  await page.waitForTimeout(1200);                            // 覆盖一次可能的回顶 + 重新爬升
  const after2 = await page.evaluate(() => {
    const b = document.getElementById("wsRecList");
    window.__qaMinRun = false;
    return {
      top: b && b.parentElement ? Math.round(b.parentElement.scrollTop) : null,
      minTop: window.__qaMinTop,
      dbg: window.WmsScreen.debug().autoScroll,
      firstNo: (document.querySelector("#wsRecList .it .no") || {}).textContent,
    };
  });
  ok("⑤ 同数据再次加载（模拟 30s 轮询）不许重滚：restarts 不增",
     after2.dbg.restarts === before2.dbg.restarts,
     "restarts " + before2.dbg.restarts + " → " + after2.dbg.restarts);
  ok("⑤ 同数据再次加载不许把位置冲回顶部（整段加载期间的最小 scrollTop 不许掉到 4 以下）",
     after2.minTop !== null && after2.minTop > 4,
     "加载前 " + before2.top + " px → 期间最小 " + after2.minTop +
     " px → 结束时 " + after2.top + " px");

  await page.unroute("**/api/v1/wms/dashboard/");

  ok("无 JS 运行时错误", errs.length === 0, errs.join(" | "));

  console.log(out.join("\n"));
  console.log("\n" + (out.every((l) => l.startsWith("PASS")) ? "ALL PASS（" + out.length + " 条）" : "HAS FAIL"));
  await b.close();
})();
