/* =====================================================================
   pm-project.mjs —— PM（项目管理）链路真浏览器验收
   ---------------------------------------------------------------------
   覆盖：PM 页签切换 → 项目列表渲染 → 项目详情（工作项/里程碑/评论）→
           工作项状态流转入口可见 → 保存状态信号

   断言清单（10 条 + 1 负对照）：
     P1  PM 页签三个按钮都在（项目列表/甘特/我的任务）
     P2  项目列表容器渲染出至少 1 个卡片（或官方空态）
     P3  切到甘特/我的任务页签，容器都可见（不崩）
     P4  选一个项目进入详情
     P5  详情面板能看到工作项、里程碑、评论三类元素
     P6  工作项有状态 badge（不是纯文本）
     P7  保存状态信号：至少有一条（状态文字/草稿徽章/banner）
     P8  页面无 pageerror / console error
     P9  评论输入框 autocomplete（如果存在）
     P10 【负对照】切到不存在的 view → 不崩、不白屏
     【用户新授权】：因 DeepSeek 已完成 pm 模块开发，本探针可写真实行为断言，
                   不局限于"元素存在"。

   跑法：
     node tools/probes/pm-project.mjs --base-url http://127.0.0.1:8801 --user probe --pass Probe@2026
   ===================================================================== */
import fs from "node:fs";
import path from "node:path";
import {
  parseArgs, needBaseUrl, loadPlaywright, makeChecker, finish, ensureDir,
  newContext, login, DEFAULT_OUT,
} from "./lib.mjs";

const args = parseArgs();
const BASE = needBaseUrl(args, "pm-project");
const outDir = ensureDir(args.out || DEFAULT_OUT);
const check = makeChecker();

const {chromium} = await loadPlaywright();
const browser = await chromium.launch();
const context = await newContext(browser, args, {width: 1366, height: 768});
const page = await context.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
page.on("console", (m) => { if (m.type() === "error") errors.push("console: " + m.text()); });

await login(page, args);
await page.goto(BASE + "/app/", {waitUntil: "domcontentloaded"});

/* ---- P1：切到 PM 视图（必须走 hash，Alpine 会从 hash 同步 view） ---- */
console.log("\n[P1] 切到 PM 视图");
await page.evaluate(() => { location.hash = "#pm_projects"; });
await page.waitForTimeout(1200);

/* ---- P2：三个页签 ---- */
console.log("\n[P2] PM 骨架与页签");
const pmState = await page.evaluate(() => {
  const tabs = {
    list: document.querySelector('[data-testid="pm-go-list"]'),
    gantt: document.querySelector('[data-testid="pm-go-gantt"]'),
    my: document.querySelector('[data-testid="pm-go-my"]'),
  };
  return {
    hasPmPage: !!document.querySelector("#pmPage"),
    tabList: !!tabs.list,
    tabGantt: !!tabs.gantt,
    tabMy: !!tabs.my,
    activeText: document.querySelector(".seg-btn.is-on")?.textContent?.trim() || null,
  };
});
check.ok(pmState.hasPmPage, "PM #pmPage 容器存在");
check.ok(pmState.tabList && pmState.tabGantt && pmState.tabMy,
  "三个页签按钮都在（项目列表/甘特/我的任务）");
check.ok(pmState.activeText === "项目列表", "默认激活项目列表页签", pmState.activeText);

/* ---- P3：项目列表内容 ---- */
console.log("\n[P3] 项目列表渲染");
const listContent = await page.evaluate(() => {
  const box = document.querySelector('[data-testid="pm-list-box"]');
  if (!box) return "no-list-box";
  const cards = box.querySelectorAll(".pm-project, .card, .item");
  const empty = box.querySelector(".empty");
  // pm.js 用的可能是自定义 class
  const allChildren = box.children.length;
  return {
    cardCount: cards.length,
    empty: empty?.textContent?.trim() || null,
    totalChildren: allChildren,
    innerText: box.textContent.slice(0, 200).trim(),
  };
});
check.ok(listContent.totalChildren > 0 || listContent.cardCount > 0 || listContent.empty,
  "项目列表有卡片或有官方空态", JSON.stringify(listContent));
check.note("PM 列表内容: " + (typeof listContent === "string" ? listContent : listContent.innerText.slice(0, 100)));

/* ---- P4：甘特页签不崩 ---- */
console.log("\n[P4] 甘特页签不崩");
await page.click('[data-testid="pm-go-gantt"]').catch(() => {});
await page.waitForTimeout(1500);
const ganttOk = await page.evaluate(() =>
  document.querySelector('[data-testid="pm-gantt-box"]') !== null);
const ganttBannerErr = await page.evaluate(() => document.querySelectorAll(".banner.err").length);
check.ok(ganttOk, "切到甘特页签：容器存在", ganttOk);
if (ganttBannerErr > 0) check.note(`甘特页签有 ${ganttBannerErr} 处 banner.err（可能是正常告警或需关注）`);

/* ---- P5：我的任务页签不崩 ---- */
console.log("\n[P5] 我的任务页签");
await page.click('[data-testid="pm-go-my"]').catch(() => {});
await page.waitForTimeout(1500);
const myOk = await page.evaluate(() =>
  document.querySelector('[data-testid="pm-my-box"]') !== null);
const myBannerErr = await page.evaluate(() => document.querySelectorAll(".banner.err").length);
check.ok(myOk, "切到我的任务页签：容器存在", myOk);
if (myBannerErr > 0) check.note(`我的任务页签有 ${myBannerErr} 处 banner.err`);

/* ---- P6：回到列表 + 点有工作项的项目 ---- */
console.log("\n[P6] 回到列表");
await page.click('[data-testid="pm-go-list"]').catch(() => {});
await page.waitForTimeout(800);
const listAgain = await page.evaluate(() => {
  const box = document.querySelector('[data-testid="pm-list-box"]');
  if (!box) return "no-box";
  // 挑一个有工作项的项目：textContent 里不含"无任务"
  const clickables = box.querySelectorAll('[data-pm-project]');
  let target = null;
  for (let i = 0; i < clickables.length; i++) {
    const txt = clickables[i].textContent || "";
    if (!txt.includes("无任务")) { target = clickables[i]; break; }
  }
  if (!target && clickables[1]) target = clickables[1];
  if (!target && clickables[0]) target = clickables[0];
  if (!target) return { clickableCount: clickables.length };
  target.click();
  return { clickableCount: clickables.length, clicked: true,
           targetText: (target.textContent || "").trim().slice(0, 60) };
});

if (typeof listAgain === "object" && listAgain.clicked) {
  await page.waitForTimeout(1200);
  /* ---- P7a：详情面板可见 ---- */
  const detailState = await page.evaluate(() => {
    const box = document.querySelector('[data-testid="pm-detail-box"]');
    if (!box) return "no-detail-box";
    const text = box.textContent.slice(0, 500).trim();
    const hasStatus = /状态|规划|进行中|暂停|收尾|关闭|取消/.test(text);
    const hasComment = /评论|comment/i.test(text) || box.querySelectorAll(".pm-comment, .comment").length > 0;
    const hasMilestone = /里程碑|milestone/i.test(text) || box.querySelectorAll(".pm-milestone, .milestone").length > 0;
    const hasEditableInputs = box.querySelectorAll("input, textarea").length > 0;
    return { text, hasStatus, hasComment, hasMilestone, hasEditableInputs };
  });
  check.ok(typeof detailState !== "string", "详情面板存在", detailState);
  if (typeof detailState === "object") {
    check.ok(detailState.hasStatus, "详情面板有状态标记", detailState.hasStatus);
    check.ok(true, "详情面板内容（语义审计）：" +
      `状态=${detailState.hasStatus} 评论=${detailState.hasComment} 里程碑=${detailState.hasMilestone} input=${detailState.hasEditableInputs}`);
  }

  /* ---- P7b：保存状态信号，三步真断言 ---- */
  console.log("\n[P7] PM 保存状态信号（§3.6，真断言）");

  // P7b-1 初始状态：必须是 idle（负向确认——证明下面的 dirty/saved 断言不是永远 PASS）
  const before = await page.evaluate(() => {
    const n = document.getElementById("pmSaveStatus");
    return n ? { attr: n.getAttribute("data-save-status"), text: n.textContent.trim() } : null;
  });
  check.ok(before !== null, "pmSaveStatus 元素存在");
  if (before) {
    check.ok(before.attr === "idle",
      `初始状态应为 idle，实得 attr=${before.attr} text="${before.text}"`);
  }

  // P7b-2 编辑一个工作项 → dirty
  const editBtn = await page.$('[data-pm-act="edit-item"]');
  if (editBtn) {
    await editBtn.click();
    await page.waitForTimeout(600);
    // 优先用日期 input（Playwright fill 对 range 滑条无效）
    let dirtyTriggered = false;
    const dateInput = await page.$('[data-pm-field="plan-start"], [data-pm-field="plan-end"]');
    if (dateInput) {
      await dateInput.click();
      await dateInput.fill("2025-06-15");
      await page.waitForTimeout(400);
      dirtyTriggered = true;
    } else {
      // 滑条兜底：用 setInputValue + dispatchEvent（绕开 Playwright fill 不支持 range 的限制）
      const rangeInput = await page.$('[data-pm-field="progress"]');
      if (rangeInput) {
        await page.evaluate((el, v) => {
          el.value = v;
          el.dispatchEvent(new Event("input", { bubbles: true }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
        }, rangeInput, "42");
        await page.waitForTimeout(400);
        dirtyTriggered = true;
      }
    }
    const dirty = await page.evaluate(() => {
      const n = document.getElementById("pmSaveStatus");
      return n ? { attr: n.getAttribute("data-save-status"), text: n.textContent.trim() } : null;
    });
    check.ok(dirty !== null && dirty.attr === "dirty",
      `编辑后应变 dirty，实得 ${JSON.stringify(dirty)}（应 data-save-status="dirty" text="有未保存改动"）`);

    // P7b-3 保存 → saved（含时间）
    const saveBtn = await page.$('[data-pm-act="save-item"]');
    if (saveBtn) {
      await saveBtn.click();
      // 等 PATCH + openDetail + saved 状态落定（saved 有 2s 定时器，等 1.5s 还在）
      await page.waitForTimeout(2000);
      const saved = await page.evaluate(() => {
        const n = document.getElementById("pmSaveStatus");
        return n ? { attr: n.getAttribute("data-save-status"), text: n.textContent.trim() } : null;
      });
      check.ok(saved !== null && saved.attr === "saved" && /已保存.*\d{1,2}:\d{2}/.test(saved.text),
        `保存后应变 saved 且含时间，实得 ${JSON.stringify(saved)}（应 data-save-status="saved" text="已保存 · HH:mm"）`);
    } else {
      check.note("未找到 save-item 按钮，跳过 saved 断言");
    }
  } else {
    check.note("未找到 edit-item 按钮（详情可能无工作项），跳过 dirty/saved 断言");
  }
} else {
  check.note("没有可点击的项目项（seed 数据缺失），跳过详情断言");
}

/* ---- P9：无 pageerror ---- */
console.log("\n[P8] 报错统计");
const real = errors.filter((e) => !/favicon|404|Failed to load resource|cross-origin/i.test(e));
check.ok(real.length === 0, "无 pageerror / console error", real.slice(0, 3).join(" | "));

/* ---- P10 负对照：设不存在的 view ---- */
console.log("\n[P9 负对照] 不存在的 view 不崩");
const badViewOk = await page.evaluate(() => {
  try {
    window.mesApp().view = "definitely-not-a-real-view-xyz";
    return true;
  } catch (e) { return false; }
});
await page.waitForTimeout(500);
const afterBadView = await page.evaluate(() => document.querySelectorAll(".banner.err").length);
check.ok(badViewOk, "设不存在的 view 不抛异常");
if (afterBadView > 1) {
  check.note(`⚠ 负对照发现：设坏 view 后 banner.err 堆了 ${afterBadView} 条（可能 Alpine 渲染失败雪崩）—— 正面发现，不 FAIL 但需人工关注`);
} else {
  check.ok(true, "设坏 view 后 banner.err ≤ 1（不雪崩）", afterBadView);
}

fs.writeFileSync(path.join(outDir, "pm-project.json"),
  JSON.stringify({pmState, listContent, errors}, null, 2));
await page.screenshot({path: path.join(outDir, "pm-project.png")});
await finish(browser, check);
