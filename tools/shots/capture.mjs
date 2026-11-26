// 重拍 docs/images/modules/ 下的界面截图。
//
// 用法（仓库根目录）：
//   bash tools/serve.sh 8901            # 先起一个 8901 的隔离实例
//   node tools/shots/capture.mjs        # 默认 BASE=http://127.0.0.1:8901
//
// 前置：
//   1. 干净的演示库：migrate + README 里那 5 条 seed_*（只跑 seed_demo 会缺立库与设备）
//   2. Playwright：npm i && npx playwright install chromium
//
// 两条设计约束（都是踩过才写下来的）：
//   · **每张图一个独立 browser context**。作业台的页签条会累积访问过的页面，
//     同一 context 连拍 20 张，后面每张顶部都挂着一长串页签，图和真实使用状态不符。
//     独立 context + 复用 storageState（登录态），页签只剩下当前页一个。
//   · **大屏类页面不能等 networkidle**。大屏是长轮询，永远不 idle，等它就 45 秒超时。
//     这类页面用 domcontentloaded + 固定等待。
import { chromium } from 'playwright';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const BASE = process.env.BASE || 'http://127.0.0.1:8901';
const OUT = process.env.OUT || 'docs/images/modules';
const USER = process.env.SHOT_USER || 'admin';
const PASS = process.env.SHOT_PASS || 'admin123';

// [输出文件名, 面板 key, 等待模式, 交互]
const SHOTS = [
  ['overview', 'home'],
  ['wms-screen', 'wms_screen', 'dom'],
  ['orders', 'orders'],
  ['orders-new', 'orders', 'idle', 'new-order'],
  ['customers', 'customers'],
  ['workorders', 'workorders'],
  ['workorder-detail', 'workorders', 'idle', 'row-detail'],
  ['dispatches', 'dispatches'],
  ['reports', 'reports'],
  ['quality', 'quality'],
  ['scheduling', 'scheduling'],
  ['inventory', 'inventory'],
  ['movements', 'movements'],
  ['warehouse', 'warehouse'],
  ['wms-grid', 'wms_grid'],
  ['task-pool', 'task_pool'],
  ['products', 'products'],
  ['boms', 'boms'],
  ['routes', 'routes'],
  ['report', 'report'],
  ['users', 'users'],
  ['roles', 'roles'],
];

fs.mkdirSync(OUT, { recursive: true });
// 登录态放系统临时目录，**不要放输出目录**：里面是会话 cookie，
// 万一脚本中途崩了没走到最后一步清理，文件就留在 docs/ 里了，一次误提交等于把
// 一个有效会话交出去。临时目录至少不在 git 工作树内。
const STATE = path.join(os.tmpdir(), 'osf-shots-state.json');

const browser = await chromium.launch();

// 1) 登录一次，把登录态存下来给后续 context 复用
{
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await ctx.newPage();
  await page.goto(BASE + '/login/', { waitUntil: 'domcontentloaded' });
  await page.fill('input[name="username"]', USER);
  await page.fill('input[name="password"]', PASS);
  await Promise.all([
    page.waitForLoadState('networkidle'),
    page.click('button[type="submit"], input[type="submit"]'),
  ]);
  fs.writeFileSync(STATE, JSON.stringify(await ctx.storageState()));
  await ctx.close();
  console.log(`login ok as ${USER}`);
}

// 2) 逐张截图
let failed = 0;
for (const [name, key, waitMode, action] of SHOTS) {
  const ctx = await browser.newContext({
    viewport: { width: 1600, height: 1000 },
    deviceScaleFactor: 1,
    storageState: STATE,
  });
  const page = await ctx.newPage();
  try {
    if (waitMode === 'dom') {
      await page.goto(BASE + '/app/#' + key, { waitUntil: 'domcontentloaded', timeout: 60000 });
      await page.waitForTimeout(6000);
    } else {
      await page.goto(BASE + '/app/#' + key, { waitUntil: 'networkidle', timeout: 45000 });
      await page.waitForTimeout(1600);
    }

    if (action === 'new-order') {
      await page.getByRole('button', { name: /新增/ }).first().click();
      await page.waitForTimeout(1200);
    } else if (action === 'row-detail') {
      // 点工单号（第 2 列）打开详情抽屉
      await page.locator('table tbody tr').first().locator('td').nth(1).click();
      await page.waitForTimeout(1600);
    }

    const file = path.join(OUT, name + '.png');
    await page.screenshot({ path: file });
    console.log(`ok   ${name.padEnd(18)} ${Math.round(fs.statSync(file).size / 1024)}KB`);
  } catch (e) {
    failed++;
    console.log(`FAIL ${name.padEnd(18)} ${String(e).split('\n')[0].slice(0, 110)}`);
  }
  await ctx.close();
}

fs.rmSync(STATE, { force: true });
await browser.close();
console.log(failed ? `\n${failed} 张失败` : '\n全部完成');
process.exitCode = failed ? 1 : 0;
