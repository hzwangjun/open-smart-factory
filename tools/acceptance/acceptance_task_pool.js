/* 用法：先起临时实例（manage.py runserver 8933 --noreload）并建好探测账号，
   把 BASE / 账号改成实际值，`node acceptance_task_pool.js`，退出码 0=全绿。
   这是**布局验收**不是单测：它要真浏览器算布局（computed style），跑不了 CI。

   任务与设备 页布局验收：量"真的几列"，不是"类名写对了"。
   判据：
     1) KPI 容器在 1440 宽下是 4 列（computed grid-template-columns 解析出 4 个值）
     2) 4 个 KPI 卡片顶部 y 坐标相同（同一行），且高度一致
     3) 1440 / 900 / 600 三档分别 4 / 2 / 1 列（响应式三档都验）
     4) 两栏 .tp-cols 左右等宽、顶部对齐
     5) 页面无横向滚动（布局没被撑破） */
const { chromium } = require("playwright");
const BASE = "http://127.0.0.1:8933";
const out = [];
const ok = (n, c, x) => { out.push((c ? "PASS " : "FAIL ") + n + (x ? "  [" + x + "]" : "")); return c; };

(async () => {
  const b = await chromium.launch();
  const page = await (await b.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
  const errs = [];
  page.on("pageerror", (e) => errs.push(e.message));

  await page.goto(BASE + "/login/", { waitUntil: "domcontentloaded" });
  await page.fill('input[name="username"]', "zz_probe3d");
  await page.fill('input[name="password"]', "probe3d!2026");
  await Promise.all([page.waitForNavigation({ waitUntil: "domcontentloaded" }).catch(() => {}),
                     page.click('button[type="submit"], input[type="submit"]')]);

  await page.goto(BASE + "/app/#task_pool", { waitUntil: "networkidle" });
  await page.waitForTimeout(2500);

  const probe = async () => page.evaluate(() => {
    const box = document.querySelector('[data-testid="tp-counts"]');
    if (!box) return { missing: true };
    const cs = getComputedStyle(box);
    const cols = cs.gridTemplateColumns.split(/\s+/).filter(Boolean);
    /* 只取 .kpi：容器里还挂着一个 <template x-for>（x-for 的模板节点，尺寸 0×0），
       它是元素子节点但不产生栅格项 —— 用 children 会把 5 个当成一行。 */
    const kids = [...box.querySelectorAll(":scope > .kpi")].map((el) => {
      const r = el.getBoundingClientRect();
      return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
    });
    const colsWrap = document.querySelector(".tp-cols");
    const panels = colsWrap ? [...colsWrap.children].map((el) => {
      const r = el.getBoundingClientRect();
      return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width) };
    }) : [];
    return {
      cols, n: cols.length, kids, panels,
      display: cs.display,
      overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });

  let p = await probe();
  ok("KPI 容器在 1440 宽下是 4 列", p.n === 4, "computed=" + (p.cols || []).join(" | "));
  ok("4 张 KPI 卡片同一行（顶部 y 相同）",
    p.kids.length === 4 && new Set(p.kids.map((k) => k.y)).size === 1,
    JSON.stringify(p.kids.map((k) => k.y)));
  ok("4 张卡片高度一致", new Set(p.kids.map((k) => k.h)).size === 1, JSON.stringify(p.kids.map((k) => k.h)));
  ok("两栏等宽且顶部对齐",
    p.panels.length === 2 && Math.abs(p.panels[0].w - p.panels[1].w) <= 2 && p.panels[0].y === p.panels[1].y,
    JSON.stringify(p.panels));
  ok("页面无横向滚动", p.overflowX <= 0, "溢出 " + p.overflowX + "px");

  // 响应式两档
  await page.setViewportSize({ width: 900, height: 900 });
  await page.waitForTimeout(600);
  const mid = await probe();
  ok("900 宽下是 2 列", mid.n === 2, "computed=" + (mid.cols || []).join(" | "));

  await page.setViewportSize({ width: 600, height: 900 });
  await page.waitForTimeout(600);
  const sm = await probe();
  ok("600 宽下是 1 列", sm.n === 1, "computed=" + (sm.cols || []).join(" | "));

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(400);
  await page.screenshot({ path: "./_tp_after.png", fullPage: false });

  console.log(out.join("\n"));
  console.log(errs.length ? "JS-ERRORS: " + errs.slice(0, 3).join(" | ") : "JS-ERRORS: none");
  await b.close();
  process.exit(out.some((l) => l.startsWith("FAIL")) ? 1 : 0);
})().catch((e) => { console.error("FAIL", e.message); process.exit(2); });
