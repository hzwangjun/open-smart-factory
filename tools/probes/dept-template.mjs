/* 部门默认角色模板（P2）的交互探针（2026-11-12）
   ============================================================================
   ## 它验什么（check.sh 只能查到"字段/函数存在"，看不到这些）

     ① 用户管理 → 新增 → 选「生产部」→ 角色栏**自动带出** 3 个角色
        （判据是 role_ids 输入框的值，不是"代码里调了函数"）
     ② 编辑态换部门**不覆盖**已有角色 —— role_ids 是全量覆盖语义，
        自动改等于静默丢权
     ③ 组织架构页部门详情显示默认角色，能打开设置弹窗、勾选、保存
     ④ 保存后接口回读 source=db；DELETE 恢复默认后回到 code

   ## 别在 8000 上跑

   会改「生产部」的模板（测完 DELETE 还原）。用 run.sh 起隔离实例 +
   `--settings config.settings_probe`。
   ============================================================================ */
import {loadPlaywright, parseArgs, newContext, login, makeChecker} from "./lib.mjs";

const args = parseArgs();
const check = makeChecker();
const DEPT_CODE = "D-PROD";

const {chromium} = await loadPlaywright();
const browser = await chromium.launch();
const ctx = await newContext(browser, args, {width: 1600, height: 1000});
const page = await ctx.newPage();
const api = (path, method = "GET", body) => page.evaluate(
  async ([p, m, b]) => {
    const r = await fetch(p, {
      method: m,
      headers: {"Content-Type": "application/json",
        "X-CSRFToken": document.querySelector('meta[name="csrf-token"]').content},
      body: b ? JSON.stringify(b) : undefined,
      credentials: "same-origin",
    });
    const text = await r.text();
    return {status: r.status, body: text ? JSON.parse(text) : {}};
  }, [path, method, body]);
const TPL = "/api/v1/common/dept-templates/";
/* 通用表单弹窗在页面上**同时存在多个**（排程、CRM、用户…），只是被
   x-show 藏起来。直接 `.modal-box.is-form` 会选中第一个隐藏的，
   waitForSelector 一直等它可见直到超时 —— 用 :visible 取当前真正打开的那个。 */
const dlg = () => page.locator(".modal-box.is-form:visible").first();

try {
  await login(page, args);

  /* ---------- ① 契约：接口先可信，后面的界面断言才有意义 ---------- */
  const tpl0 = (await api(TPL)).body;
  const prod0 = (tpl0.depts || []).find((d) => d.org_code === DEPT_CODE);
  check.ok(!!prod0 && prod0.roles.length === 3,
    "接口：生产部默认 3 个角色", prod0 && prod0.roles.join("、"));
  check.ok(prod0 && prod0.source === "code",
    "接口：未改过的模板来源是 code（回落代码声明）", prod0 && prod0.source);
  check.ok((tpl0.unused_roles || []).includes("销售员"),
    "接口：反向清单列出没有部门模板的角色（销售员）");

  const choices = (await api("/api/v1/common/choices/")).body;
  const roleByName = Object.fromEntries(
    (choices.roles || []).map((r) => [r.label, String(r.value)]));
  const orgList = (await api("/api/v1/mdm/org-units/?kind=dept&page_size=200")).body;
  const orgRows = orgList.results || orgList.items || orgList.data || [];
  const prodUnit = orgRows.find((u) => u.code === DEPT_CODE);
  const itUnit = orgRows.find((u) => u.code === "D-IT");
  check.ok(!!prodUnit && !!itUnit, "部门下拉里有生产部 / IT部 可供选择");

  await page.goto(args.baseUrl + "/app/#users", {waitUntil: "networkidle"});
  await page.waitForSelector("tbody tr", {timeout: 20000});
  await page.waitForTimeout(600);

  /* ---------- ② 新建态：选部门自动带角色 ---------- */
  await page.locator("button.btn.primary", {hasText: "新增"}).first().click();
  await dlg().waitFor({state: "visible", timeout: 10000});
  const roleField = dlg().locator(".field", {hasText: "角色（逗号填 id）"}).first();
  const deptField = dlg().locator(".field", {hasText: "所属部门"}).first();
  const beforeVal = await roleField.locator("input.inp").inputValue();
  await deptField.locator("select").selectOption(String(prodUnit.id));
  await page.waitForTimeout(300);
  const afterVal = await roleField.locator("input.inp").inputValue();
  const expectIds = prod0.roles.map((n) => roleByName[n]).filter(Boolean);
  check.ok(expectIds.length === 3,
    "角色名能映射到 id（choices.roles 口径与模板一致）", JSON.stringify(expectIds));
  check.ok(beforeVal === "" && afterVal.split(",").sort().join(",")
    === expectIds.slice().sort().join(","),
    "选「生产部」后 role_ids 自动带入 3 个角色", `${beforeVal} → ${afterVal}`);
  const hint = (await dlg().locator("div.note[x-show='dlg.hint']").first()
    .textContent() || "").trim();
  check.ok(hint.includes("已按「生产部」模板带入 3 个角色"),
    "界面有可理解的回执（带入几个、哪个部门、可修改）", hint.slice(0, 60));
  await page.screenshot({path: args.out + "/dept-template-user-new.png"});
  await dlg().locator(".modal-ft button", {hasText: "取消"}).first().click();
  await page.waitForTimeout(300);

  /* ---------- ③ 编辑态：换部门不许覆盖已有角色 ---------- */
  const firstRow = page.locator("tbody tr").first();
  const existingUser = (await firstRow.textContent() || "").trim().slice(0, 20);
  await firstRow.locator("button", {hasText: "编辑"}).first().click();
  await dlg().waitFor({state: "visible", timeout: 10000});
  const roleField2 = dlg().locator(".field", {hasText: "角色（逗号填 id）"}).first();
  const deptField2 = dlg().locator(".field", {hasText: "所属部门"}).first();
  const oldRoles = await roleField2.locator("input.inp").inputValue();
  await deptField2.locator("select").selectOption(String(itUnit.id));
  await page.waitForTimeout(300);
  const newRoles = await roleField2.locator("input.inp").inputValue();
  check.ok(oldRoles === newRoles,
    "编辑态换部门不覆盖已有角色（role_ids 是全量覆盖语义）",
    `${oldRoles} → ${newRoles}｜账号 ${existingUser}`);
  const hint2 = (await dlg().locator("div.note[x-show='dlg.hint']").first()
    .textContent() || "").trim();
  check.ok(hint2.includes("编辑态不自动改角色"),
    "编辑态有明确提示：需要请手工追加", hint2.slice(0, 60));
  await dlg().locator(".modal-ft button", {hasText: "取消"}).first().click();
  await page.waitForTimeout(300);

  /* ---------- ④ 组织架构页：显示 + 设置 + 落库 ---------- */
  await page.goto(args.baseUrl + "/app/#org", {waitUntil: "networkidle"});
  await page.waitForSelector('[data-testid^="org-node-"]', {timeout: 20000});
  await page.waitForTimeout(800);
  await page.locator("li.org-node", {hasText: "生产部"}).first().click();
  await page.waitForTimeout(500);
  const detail = (await page.locator('[data-testid="org-detail"]').textContent() || "");
  check.ok(detail.includes("默认角色") && detail.includes("生产主管"),
    "部门详情显示「默认角色」及角色名", detail.replace(/\s+/g, " ").slice(0, 90));

  await page.locator('[data-testid="org-dept-template"]').click();
  await page.waitForSelector('[data-testid="org-tpl-dlg"]', {timeout: 10000});
  const checkedNames = await page.locator('[data-testid="org-tpl-list"] input:checked')
    .evaluateAll((els) => els.map((e) => e.getAttribute("aria-label") || ""));
  check.ok(checkedNames.length === 3,
    "设置弹窗里生产部的 3 个默认角色是选中态", JSON.stringify(checkedNames));

  /* 取消一个 → 保存 → 接口回读：证明保存真的落库，不是只改了 DOM */
  await page.locator('[data-testid="org-tpl-list"] input:checked').first().click();
  const draftCount = await page.locator('[data-testid="org-tpl-list"] input:checked').count();
  check.ok(draftCount === 2, "取消一个后草稿剩 2 个", String(draftCount));
  await page.locator('[data-testid="org-tpl-save"]').click();
  await page.waitForTimeout(900);
  const saved = (await api(TPL)).body.depts.find((d) => d.org_code === DEPT_CODE);
  check.ok(saved.source === "db" && saved.roles.length === 2,
    "保存后接口回读 source=db 且角色数 = 2", JSON.stringify(saved.roles));
  await page.screenshot({path: args.out + "/dept-template-org.png"});

  /* ---------- ⑤ 还原：DELETE 回到代码声明 ---------- */
  const del = await api(TPL + DEPT_CODE + "/", "DELETE");
  check.ok(del.status === 200 && del.body.deleted,
    "DELETE 能删掉库行", JSON.stringify(del.body));
  const restored = (await api(TPL)).body.depts.find((d) => d.org_code === DEPT_CODE);
  check.ok(restored.source === "code" && restored.roles.length === 3,
    "还原后回到代码默认（3 个角色 / source=code）", JSON.stringify(restored));
} finally {
  const code = check.summary();
  await browser.close();
  process.exitCode = code;
}
