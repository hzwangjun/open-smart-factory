/* static/e2e_deeplink.js —— 深链端到端断言（**进真浏览器**，不是纯函数单测）
 *
 * 为什么单独有这个文件：
 *   `resolveWantedView` 的纯函数单测一直是对的，而这次的 bug 坏在**调用时机**
 *   （init 执行时 location.hash 还是空串）。纯函数单测证明不了"真进浏览器时 hash 生效"。
 *
 * 判据（两条都要，缺一不可）：
 *   view === 目标页   —— 视图切对了
 *   rows > 0          —— 视图切了**并且加载了数据**（只看 view 会漏"切了但没加载"）
 *
 * 两个坑（这次踩过，写死在这里）：
 *   ① **必须新建 context**：复用 context 会命中缓存，测到的是旧 app.js；
 *   ② 用 `#workorders`（20 行）而不是 `#products`（只有少数产品有 BOM，容易空转的绿）。
 *
 * 用法：node static/e2e_deeplink.js [baseUrl] [user] [pass]
 *   默认 http://127.0.0.1:8771 / admin / admin123
 * 退出码：0=全过，1=有失败（可直接进 CI）
 */
/* playwright 的解析：优先本地 node_modules，其次用开发机上的绝对路径 ——
   写死绝对路径会在别人的机器上直接报 MODULE_NOT_FOUND，而这条脚本的价值就是"谁都能跑"。 */
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch (e) {
  ({ chromium } = require("playwright"));
}

const BASE = process.argv[2] || "http://127.0.0.1:8771";
const USER = process.argv[3] || "admin";
const PASS = process.argv[4] || "admin123";

/* 目标页必须满足：直达后 view 等于它 **且** rows > 0 */
const CASES = [
  { hash: "#workorders", view: "workorders", minRows: 1 },
  { hash: "#products", view: "products", minRows: 1 },
  { hash: "#orders", view: "orders", minRows: 1 },
  /* 不在菜单里 / 不存在的页面：必须落 home（且这里不断言 rows —— home 用的不是 rows） */
  { hash: "#no_such_page", view: "home", minRows: 0, allowZero: true },
  /* 二级页：`#products?id=<pk>` —— 直达要打开详情，**刷新后还在同一个产品** */
  { hash: "#products?id=18", view: "products", minRows: 1, productId: 18 },
];

let pass = 0;
const fails = [];
function check(cond, name, extra) {
  if (cond) { pass++; console.log("  \u2713 " + name); }
  else { fails.push(name + (extra ? "  ->  " + extra : "")); console.log("  \u2717 " + name + (extra ? "  ->  " + extra : "")); }
}

(async () => {
  const browser = await chromium.launch();
  for (const c of CASES) {
    /* ⚠ 每个 case **新建 context**：空缓存。复用 context 会拿到旧的 app.js，
       而"测的是哪一版"正是这次排查分裂的原因。 */
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    const errs = [];
    page.on("pageerror", (e) => errs.push((e.message || "").slice(0, 120)));

    await page.goto(BASE + "/login/");
    await page.fill('input[name="username"]', USER);
    await page.fill('input[name="password"]', PASS);
    await Promise.all([
      page.waitForNavigation(),
      page.press('input[name="password"]', "Enter"),
    ]);

    await page.goto(BASE + "/app/" + c.hash, { waitUntil: "networkidle" });
    /* 深链靠 hashchange 补跳，给一点时间；不要用固定超长等待掩盖真实时序问题 */
    await page.waitForTimeout(2000);

    const st = await page.evaluate(() => {
      const d = window.Alpine && Alpine.$data(document.getElementById("root"));
      return d ? { view: d.view, rows: (d.rows || []).length } : null;
    });

    check(!!st, c.hash + " 能读到组件状态（否则页面没挂起来）");
    if (!st) { await ctx.close(); continue; }

    check(st.view === c.view, c.hash + " → view === " + c.view, "实际 " + st.view);

    /* 二级页：详情必须打开，且**刷新后仍是同一个产品**
       （只在点击时设 hash、没在 init 里消费的话，第一次能开、刷新回列表 ——
       而"能开"看起来是好的，这个缺陷会活到演示现场）。 */
    if (c.productId != null) {
      const detail = () => page.evaluate(() => {
        const d = window.Alpine && Alpine.$data(document.getElementById("root"));
        return { open: !!(d && d.prodDetail && d.prodDetail.open),
                 pid: d && d.prodDetail && d.prodDetail.p ? String(d.prodDetail.p.id) : "" };
      });
      const d1 = await detail();
      check(d1.open === true, c.hash + " → 详情已打开");
      check(d1.pid === String(c.productId), c.hash + " → 打开的是产品 " + c.productId, "实际 " + d1.pid);

      await page.reload({ waitUntil: "networkidle" });
      await page.waitForTimeout(2000);
      const d2 = await detail();
      check(d2.open === true, c.hash + " → **刷新后详情仍在**（深链被 init 消费）");
      check(d2.pid === String(c.productId), c.hash + " → 刷新后仍是产品 " + c.productId, "实际 " + d2.pid);
    }
    if (!c.allowZero) {
      check(st.rows > 0, c.hash + " → rows > 0（切了视图还要真加载数据）", "实际 rows=" + st.rows);
    }
    check(errs.length === 0, c.hash + " 无 JS 报错", errs.join(" | "));

    await ctx.close();
  }
  await browser.close();

  console.log("\n" + (fails.length ? "失败 " + fails.length + " 条：" : "") );
  fails.forEach((f, i) => console.log("  " + (i + 1) + ". " + f));
  console.log("通过 " + pass + " 条" + (fails.length ? " / 失败 " + fails.length + " 条" : "，全部通过 \u2705"));
  process.exit(fails.length ? 1 : 0);
})();
