/* 日间模式底图 BUG 验收：证明"大屏的底色不会粘到其它页面身上"。

   ## 复现路径（用户报的就是这个）
   系统主题 = 日间；大屏主题 = 夜间（大屏默认夜间，挂墙看）
     → 进「仓库大屏」或「TOC 大屏」
     → 回「生产总览」
   改前：大屏把 #0b1220 写成 body 的**内联**背景，且从不还原；
        SPA 切页不重新加载文档 → 生产总览及其它所有页面都是深色底。

   ## 判据为什么这么定
   - 不比较"看起来亮不亮"（那要截图取色，脆），而是**读 computed style** 并
     与"刚进作业台时的基准值"逐字比较：底色是事实，且只有它能证明"没被改过"。
   - 额外断言 `body.style.background` 为空：这是**机制级**断言——
     只要 JS 还往 body 写内联背景，这个 BUG 就一定会以别的路径复发。
   - 独立页要同时满足"body 与屏同色"：只判亮/暗会漏掉"屏是 #f3f6fb、
     body 是 #eef2f7"这种不同色的一道边。 */
const { chromium } = require("playwright");
const BASE = process.env.LM_BASE || "http://127.0.0.1:8795";
const out = [];
const ok = (n, c, x) => { out.push((c ? "PASS " : "FAIL ") + n + (x ? "  [" + x + "]" : "")); return c; };

const bodyState = (page) => page.evaluate(() => ({
  bg: getComputedStyle(document.body).backgroundColor,
  inline: document.body.style.background || "",
  htmlClass: document.documentElement.className || "",
  dark: document.documentElement.classList.contains("dark"),
}));

(async () => {
  const b = await chromium.launch();
  const page = await (await b.newContext({ viewport: { width: 1600, height: 900 } })).newPage();
  const errs = [];
  page.on("pageerror", (e) => errs.push(e.message));

  await page.goto(BASE + "/login/", { waitUntil: "domcontentloaded" });
  await page.fill('input[name="username"]', "zz_probe");
  await page.fill('input[name="password"]', "probe!2026");
  await Promise.all([page.waitForNavigation({ waitUntil: "domcontentloaded" }).catch(() => {}),
                     page.click('button[type="submit"], input[type="submit"]')]);

  /* 预置：系统日间 + 两块大屏都显式夜间 —— 这是最容易复现 BUG 的组合，也是现场真实组合 */
  await page.goto(BASE + "/app/", { waitUntil: "domcontentloaded" });
  await page.evaluate(() => {
    localStorage.setItem("mesMode", "light");
    localStorage.setItem("mesScreenTheme", "dark");
    localStorage.setItem("mesTocScreenTheme", "dark");
  });
  await page.goto(BASE + "/app/", { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);

  const base = await bodyState(page);
  ok("① 作业台基准：html 无 dark（系统确实是日间）", base.dark === false, base.htmlClass);
  ok("① 作业台基准：body 没有内联背景", base.inline === "", "inline=" + (base.inline || "(空)"));

  for (const [id, name, rootId] of [["#wms_screen", "仓库大屏", "wmsScreen"],
                                    ["#production_screen", "TOC 大屏", "prodScreen"]]) {
    await page.evaluate((h) => { location.hash = h; }, id);
    await page.waitForTimeout(2600);
    const inScreen = await bodyState(page);
    /* 屏本身是不是真的进了夜间 —— 这条是"防空过"的关键。
       如果只断言"回生产总览是浅色"，那么一个根本没走深色路径的测试也会绿。 */
    const screenDark = await page.evaluate((rid) => {
      const r = document.getElementById(rid);
      return !!(r && r.classList.contains("is-dark"));
    }, rootId);
    await page.evaluate(() => { location.hash = "#home"; });
    await page.waitForTimeout(1300);
    const back = await bodyState(page);

    ok("② 进过「" + name + "」（该屏夜间）后回生产总览：body 无内联背景",
       back.inline === "", "inline=" + (back.inline || "(空)"));
    ok("② 进过「" + name + "」后回生产总览：body 底色与基准逐字相同",
       back.bg === base.bg, "基准=" + base.bg + " 现在=" + back.bg + " | 屏内=" + inScreen.bg);
    ok("② 「" + name + "」屏内确实是夜间（证明这一轮走的是深色路径，不是空过）",
       screenDark === true, "#" + rootId + ".is-dark=" + screenDark);
  }

  /* ---- 独立页：先"未设置→跟系统"，再"显式夜间" ---- */
  const standalone = async (url, rootId) => {
    await page.goto(BASE + url, { waitUntil: "networkidle" });
    await page.waitForTimeout(2200);
    return page.evaluate((rid) => {
      const r = document.getElementById(rid);
      return {
        bodyBg: getComputedStyle(document.body).backgroundColor,
        rootBg: getComputedStyle(r).backgroundColor,
        isLight: r.classList.contains("is-light"),
        inline: document.body.style.background || "",
        shell: document.documentElement.classList.contains("screen-standalone"),
        htmlLight: document.documentElement.classList.contains("screen-light"),
      };
    }, rootId);
  };

  /* 清掉两块屏各自的偏好，回到"本屏未设置"，只剩系统主题（此时是日间） */
  await page.goto(BASE + "/app/", { waitUntil: "domcontentloaded" });
  await page.evaluate(() => {
    localStorage.removeItem("mesScreenTheme");
    localStorage.removeItem("mesTocScreenTheme");
    localStorage.setItem("mesMode", "light");
  });

  const tocL = await standalone("/app/production-screen/", "prodScreen");
  ok("③ 独立页 TOC 大屏：html 带外壳类 screen-standalone", tocL.shell === true);
  ok("③ 独立页 TOC 大屏（系统日间、本屏未设置）：跟系统走 → 日间",
     tocL.isLight === true && tocL.htmlLight === true,
     "is-light=" + tocL.isLight + " html.screen-light=" + tocL.htmlLight);
  ok("③ 独立页 TOC 大屏 日间：body 与屏同色（无深色边）",
     tocL.bodyBg === tocL.rootBg, "body=" + tocL.bodyBg + " root=" + tocL.rootBg);
  ok("③ 独立页 TOC 大屏：body 无内联背景", tocL.inline === "", "inline=" + (tocL.inline || "(空)"));

  const wmsL = await standalone("/app/wms-screen/", "wmsScreen");
  ok("④ 独立页 仓库大屏：html 带外壳类 screen-standalone", wmsL.shell === true);
  ok("④ 独立页 仓库大屏 日间：is-light 生效", wmsL.isLight === true);
  ok("④ 独立页 仓库大屏 日间：body 与屏同色（无深色边）",
     wmsL.bodyBg === wmsL.rootBg, "body=" + wmsL.bodyBg + " root=" + wmsL.rootBg);
  ok("④ 独立页 仓库大屏：body 无内联背景", wmsL.inline === "", "inline=" + (wmsL.inline || "(空)"));

  /* 系统切夜间：两块屏都"未设置"，应当跟着变深，且 body 与屏仍然同色 */
  await page.evaluate(() => localStorage.setItem("mesMode", "dark"));
  const wmsD = await standalone("/app/wms-screen/", "wmsScreen");
  ok("⑤ 独立页 仓库大屏（系统夜间、本屏未设置）：跟系统 → 夜间，body 与屏同深",
     wmsD.isLight === false && wmsD.bodyBg === wmsD.rootBg,
     "is-light=" + wmsD.isLight + " body=" + wmsD.bodyBg + " root=" + wmsD.rootBg);

  const tocD = await standalone("/app/production-screen/", "prodScreen");
  ok("⑥ 独立页 TOC 大屏（系统夜间、本屏未设置）：跟系统 → 夜间，body 与屏同深",
     tocD.isLight === false && tocD.bodyBg === tocD.rootBg,
     "is-light=" + tocD.isLight + " body=" + tocD.bodyBg + " root=" + tocD.rootBg);

  /* 系统日间 + 本屏显式夜间：这是"独自夜间"的关键组合 —— body 必须跟着本屏深，
     不能跟着系统浅（否则屏是深的、四周一圈白边） */
  await page.evaluate(() => {
    localStorage.setItem("mesMode", "light");
    localStorage.setItem("mesScreenTheme", "dark");
    localStorage.setItem("mesTocScreenTheme", "dark");
  });
  const wmsX = await standalone("/app/wms-screen/", "wmsScreen");
  ok("⑦ 独立页 仓库大屏（系统日间 + 本屏显式夜间）：body 跟本屏深，不被系统主题拉亮",
     wmsX.isLight === false && wmsX.bodyBg === wmsX.rootBg,
     "is-light=" + wmsX.isLight + " body=" + wmsX.bodyBg + " root=" + wmsX.rootBg);

  const tocX = await standalone("/app/production-screen/", "prodScreen");
  ok("⑧ 独立页 TOC 大屏（系统日间 + 本屏显式夜间）：body 跟本屏深",
     tocX.isLight === false && tocX.bodyBg === tocX.rootBg,
     "is-light=" + tocX.isLight + " body=" + tocX.bodyBg + " root=" + tocX.rootBg);

  ok("无 JS 运行时错误", errs.length === 0, errs.join(" | "));

  console.log(out.join("\n"));
  console.log("\n" + (out.every((l) => l.startsWith("PASS")) ? "ALL PASS（" + out.length + " 条）" : "HAS FAIL"));
  await b.close();
})();
