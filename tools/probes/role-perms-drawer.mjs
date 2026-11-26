/* 角色权限抽屉 的交互探针（2026-11-12）
   ============================================================================
   ## 它验什么（都是 check.sh 看不到的）

     ① 列表「操作」列真有「编辑」按钮，点得开（用户报过"没有入口"，见 smoke 58e）
     ② 抽屉里是**可勾选**的菜单（54 项 / 8 组）与权限（551 项 / 130+ 组），
        不是上一版那种"在文本框里手打 codename"
     ③ 搜索能过滤，且命中的组自动展开（不展开等于"搜到了看不见"）
     ④ 勾完保存，**接口回读**真的变了（不是提示成功就算）
     ⑤ 「新增」能建出一个**能看见自己菜单**的角色 —— 这是本轮的核心：
        没有 RoleProfile 表之前，新建角色登录后只看得见「生产总览」

   ## 判据为什么读接口而不是读界面

   界面上"勾上了"只证明 DOM 的 checked 属性。真正要证的是"这个角色的
   permissions 多对多与 RoleProfile.menus 落了库"。所以每步保存后都
   `GET /api/v1/common/roles/<id>/` 比对，与后端返回一致才算过。

   ## 别在 8000 上跑

   会新建角色、改已有角色的菜单。用 run.sh 自己起 8800+（配 --settings 指向隔离库）。
   ============================================================================ */
import {loadPlaywright, parseArgs, newContext, login, makeChecker} from "./lib.mjs";

const args = parseArgs();
const check = makeChecker();
/* 角色名带时间戳：探针每次跑都建一个，固定名第二次会 400（重名）。 */
const NEW_ROLE = "探针角色_" + Date.now().toString(36).slice(-6);
/* 拿一个有表单、且权限不多的角色做"编辑"样本：改它对照面最小。 */
const SAMPLE_ROLE = "设备维护";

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

try {
  await login(page, args);
  await page.goto(args.baseUrl + "/app/#roles", {waitUntil: "networkidle"});
  await page.waitForSelector("tbody tr", {timeout: 20000});
  await page.waitForTimeout(600);

  /* ---------- ① 入口：操作列 + 编辑按钮 ---------- */
  const headText = await page.$$eval("thead th", (els) => els.map((e) => e.textContent.trim()));
  check.ok(headText.includes("操作"), "列表有「操作」列", JSON.stringify(headText));
  const editBtn = page.locator("tbody tr", {hasText: SAMPLE_ROLE})
    .locator("button", {hasText: "编辑"}).first();
  check.ok(await editBtn.count() > 0, `「${SAMPLE_ROLE}」行内有「编辑」按钮`);
  const addBtn = page.locator("button.btn.primary", {hasText: "新增"}).first();
  check.ok(await addBtn.isVisible(), "页头有「新增」按钮（不再提示不支持新建）");

  /* ---------- ② 抽屉：结构与数据量 ---------- */
  const options = (await api("/api/v1/common/role-options/")).body;
  const permGroups = (await api("/api/v1/common/permissions/")).body.groups;
  await editBtn.click();
  await page.waitForSelector("[data-role-drawer]", {timeout: 15000});
  check.ok(await page.locator("[data-role-drawer]").isVisible(), "点「编辑」开出右侧抽屉");
  const boxW = await page.locator("[data-role-drawer]").evaluate((el) => Math.round(el.getBoundingClientRect().width));
  check.ok(boxW >= 560, "抽屉宽度够放多列勾选项（≥560px）", boxW + "px");
  /* 抽屉是贴右边的：left 应当明显大于 0，且右边距接近 0。 */
  const boxLeft = await page.locator("[data-role-drawer]").evaluate((el) => Math.round(el.getBoundingClientRect().left));
  const vw = await page.evaluate(() => window.innerWidth);
  check.ok(boxLeft > vw * 0.2, "抽屉贴在右侧（不是居中弹窗）", `left=${boxLeft} vw=${vw}`);

  const menuGroups = await page.locator("[data-tree] .rp-block").count();
  check.ok(menuGroups === options.menu_groups.length,
    "菜单按分组渲染（组数 = role-options 的组数）", `${menuGroups}/${options.menu_groups.length}`);
  /* 「其他操作权限」只渲染**没挂到任何菜单上**的模型（实测 138 组里约 94 组）。
     断言要按这个口径算，不能拿 permissions 的总组数比 —— 那会让"改对了"看起来像错。 */
  const coveredModels = new Set();
  options.menus.forEach((m) => (m.models || []).forEach((g) => coveredModels.add(g.key)));
  const expectOther = permGroups.filter((g) => !coveredModels.has(g.key)).length;
  const permBlockCount = await page.locator("[data-perms] .rp-block").count();
  check.ok(permBlockCount === expectOther,
    "「其他操作权限」按模型分组，只含未挂菜单的（组数 = 总组数 − 已覆盖模型数）",
    `${permBlockCount}/${expectOther}`);

  const menuCount = (await page.locator('[data-count="tree"]').textContent() || "");
  const sample = (await api("/api/v1/common/roles/?page_size=200")).body.results
    .find((r) => r.name === SAMPLE_ROLE);
  check.ok(menuCount.includes(String(sample.menus.length) + " / " + options.menus.length),
    "菜单已选计数与接口一致", menuCount);

  /* 编辑态：角色名只读 —— 改名会让三处按名字的引用静默失配。 */
  check.ok(await page.locator("#rpName").count() === 0, "编辑态不出现角色名输入框（名字不可改）");

  await page.screenshot({path: args.out + "/role-perms-edit.png"});

  /* ---------- ②b 徽标与勾选必须一致 ----------
     徽标说「缺 N 项」而展开后那些查看项明明是勾上的，是最容易骗过肉眼的一种错：
     两者读的是同一份 state，**只要有一条路径没刷新就会不一致**。
     判据：每个已勾菜单，徽标里的 N 必须等于"它下面未勾的 view 项数"。 */
  const badgeMismatch = await page.evaluate(() => {
    const out = [];
    document.querySelectorAll("[data-node]").forEach((node) => {
      const menu = node.querySelector("[data-menu]");
      const badge = node.querySelector("[data-badge]");
      if (!menu || !menu.checked || !badge) return;
      const text = badge.textContent.trim();
      if (text.includes("专门判据")) return;
      const viewBoxes = [...node.querySelectorAll('[data-action="view"]')];
      const unchecked = viewBoxes.filter((b) => !b.checked).length;
      const ready = text.includes("权限就绪");
      const missMatch = text.match(/缺\s*(\d+)\s*项/);
      if (ready && unchecked > 0) out.push(`${menu.dataset.menu}: 说就绪但有 ${unchecked} 项未勾`);
      if (missMatch && Number(missMatch[1]) !== unchecked) {
        out.push(`${menu.dataset.menu}: 说缺 ${missMatch[1]} 项，实际 ${unchecked} 项未勾`);
      }
    });
    return out;
  });
  check.ok(badgeMismatch.length === 0,
    "每个已勾菜单的徽标与它下面的勾选状态一致", JSON.stringify(badgeMismatch.slice(0, 5)));

  /* ---------- ③ 搜索过滤 ---------- */
  /* 「操作权限」默认折叠（551 项全展开是十几屏长，没人会滚），
     折叠状态下搜索框不可见 —— 先展开，这不改变产品行为，只是让探针能操作。 */
  await page.locator(".rp-group").nth(1).evaluate((el) => { el.open = true; });
  await page.waitForTimeout(150);
  const totalVisibleBefore = await page.locator("[data-perms] .rp-item:not([hidden])").count();
  await page.fill('input[data-search="perms"]', "删除");
  await page.waitForTimeout(200);
  const totalVisibleAfter = await page.locator("[data-perms] .rp-item:not([hidden])").count();
  check.ok(totalVisibleAfter > 0 && totalVisibleAfter < totalVisibleBefore,
    "搜索「删除」过滤掉不匹配项", `${totalVisibleBefore} → ${totalVisibleAfter}`);
  const openBlocks = await page.locator("[data-perms] .rp-block[open]").count();
  check.ok(openBlocks > 0, "搜索后命中的组自动展开（否则搜到了也看不见）", openBlocks);
  await page.fill('input[data-search="perms"]', "");

  /* ---------- ④ 菜单 ↔ 权限的关联 ----------
     这是本轮的重点：两组勾选不是并列清单。
       ① 勾菜单要**自动带上**它要读的查看权限
       ② 菜单项上要能看到"需 N 项 / 缺 N 项 / 权限就绪"
       ③ 顶部要有一条汇总，能一键补齐
     判据读的都是真实 DOM 与真实计数，不看"代码里有这个函数"。 */
  const linkText = (await page.locator("[data-link]").textContent() || "").trim();
  check.ok(linkText.length > 0, "抽屉顶部有一致性汇总条", linkText.slice(0, 40));
  const badgeCount = await page.locator("[data-tree] [data-badge]").count();
  check.ok(badgeCount > 0, "菜单项带权限徽标（需 N 项 / 权限就绪）", badgeCount + " 个");

  /* 选一个"本来没勾、且声明了所需权限"的菜单 —— 用它验证自动补齐。
     条件里必须有 requires.length：挑到 no_model 的菜单（运维页）就测不出东西。 */
  const extraMenu = options.menus.find((m) => !sample.menus.includes(m.id)
    && !m.no_model && (m.requires || []).length);
  check.ok(!!extraMenu, "样例角色还有未勾且带权限要求的菜单", extraMenu && extraMenu.id);

  /* 数**全部**已勾选权限（按 codename 去重）。
     不能读 `[data-count="perms"]` —— 那是"其他权限"组的计数，勾菜单补的
     查看权限属于被菜单覆盖的那 176 条，不会进这个数（实测 1→1 假失败）。 */
  const permCountOf = () => page.evaluate(() => {
    const set = new Set();
    document.querySelectorAll("[data-role-drawer] [data-perm]:checked")
      .forEach((el) => set.add(el.dataset.perm));
    return set.size;
  });
  const before = await permCountOf();
  const extraBox = page.locator(`[data-menu="${extraMenu.id}"]`);
  if (!(await extraBox.isChecked())) await extraBox.check();
  await page.waitForTimeout(200);
  const after = await permCountOf();
  const missingBefore = extraMenu.requires.filter((c) => !(sample.perms || []).includes(c));
  check.ok(after === before + missingBefore.length,
    `勾「${extraMenu.title}」自动带上 ${missingBefore.length} 项查看权限`,
    `${before} → ${after}`);

  /* 自动带上的必须真的**勾上框**，不能只改计数。
     而且同一权限可能出现在**多个菜单**下（`view_twinscene` 同时属于
     「数字孪生」和「场景管理」），所以每一处都要勾上 —— 只同步第一处
     会让用户看到"计数变了，但另一处还是空的"。 */
  const uncheckedReq = [];
  for (const code of extraMenu.requires) {
    const boxes = page.locator(`[data-perm="${code}"]`);
    const n = await boxes.count();
    for (let i = 0; i < n; i += 1) {
      if (!(await boxes.nth(i).isChecked())) uncheckedReq.push(`${code}#${i}`);
    }
  }
  check.ok(uncheckedReq.length === 0,
    "自动补的权限在权限列表里也是选中态（含同一权限出现在多处的情况）",
    JSON.stringify(uncheckedReq));

  /* 徽标要跟着变：勾上且权限齐 → 「权限就绪」。 */
  const badge = (await extraBox.locator("xpath=..").locator("[data-badge]").textContent() || "").trim();
  check.ok(badge.includes("权限就绪"), "该菜单徽标变成「权限就绪」", badge);

  /* 「一键补齐」：把当前所有缺查看权限的菜单一次补上。
     示例角色（设备维护）本来就有欠账，所以这个按钮通常存在。 */
  const fixBtn = page.locator("[data-fix-missing]");
  if (await fixBtn.count()) {
    await fixBtn.first().click();
    await page.waitForTimeout(250);
    const linkAfterFix = (await page.locator("[data-link]").textContent() || "");
    check.ok(!linkAfterFix.includes("缺查看权限"),
      "点「一键补齐」后不再有缺查看权限的菜单", linkAfterFix.slice(0, 50));
    const missBadges = await page.locator("[data-tree] .rp-need.is-miss").count();
    check.ok(missBadges === 0, "补齐后没有「缺 N 项」徽标残留", String(missBadges));
  }

  /* ---------- ⑤ 保存闭环：回读验证，再还原 ---------- */
  await page.click("[data-save]");
  await page.waitForSelector("[data-role-drawer]", {state: "detached", timeout: 20000});
  const afterSave = (await api("/api/v1/common/roles/" + sample.id + "/")).body;
  check.ok((afterSave.menus || []).includes(extraMenu.id),
    "保存后接口回读真的多了那个菜单", (afterSave.menus || []).length + " 项");
  const missingAfter = extraMenu.requires.filter((c) => !(afterSave.perms || []).includes(c));
  check.ok(missingAfter.length === 0,
    "自动补的查看权限也一起落库了（不只是界面上勾着）", JSON.stringify(missingAfter));
  /* 还原：不还原的话，每跑一次探针就给「设备维护」多加一个菜单。 */
  await api("/api/v1/common/roles/" + sample.id + "/", "PATCH",
    {menus: sample.menus, perms: sample.perms});

  /* ---------- ⑥ 新增角色 ---------- */
  await addBtn.click();
  await page.waitForSelector("#rpName", {timeout: 15000});
  check.ok(await page.locator("#rpName").isVisible(), "点「新增」开出抽屉，且有角色名输入框");

  /* 空名保存必须被拦（否则会建出一个空名组，历史上真发生过）。 */
  await page.click("[data-save]");
  await page.waitForTimeout(300);
  const errName = await page.locator("[data-error]").textContent();
  check.ok((errName || "").includes("角色名"), "空角色名被拦下并说明原因", errName || "(空)");
  check.ok(await page.locator("[data-role-drawer]").count() === 1, "校验失败时抽屉不关闭（已填内容不丢）");

  await page.fill("#rpName", NEW_ROLE);
  await page.screenshot({path: args.out + "/role-perms-new.png"});
  /* 取消唯一默认勾选的 home，再勾两个：证明"勾选真的决定菜单"。
     不取消 home 的话，即使勾选完全失效也会因为 home 存在而通过。 */
  await page.locator('[data-menu="home"]').uncheck();
  await page.locator('[data-menu="task_pool"]').check();
  await page.locator('[data-menu="wms_grid"]').check();
  await page.click("[data-save]");
  await page.waitForSelector("[data-role-drawer]", {state: "detached", timeout: 20000});
  await page.waitForTimeout(800);
  check.ok(await page.locator("tbody tr", {hasText: NEW_ROLE}).count() > 0,
    "新建的角色出现在列表里");

  const created = (await api("/api/v1/common/roles/?page_size=200")).body.results
    .find((r) => r.name === NEW_ROLE);
  check.ok(!!created, "接口里查得到这个角色");
  check.ok(JSON.stringify((created.menus || []).slice().sort()) ===
    JSON.stringify(["task_pool", "wms_grid"]),
    "新角色只拿到勾了的那两个菜单（home 已取消）", JSON.stringify(created.menus));
  check.ok(created.source === "db", "出参 source=db（配置来自库，不是代码声明）", created.source);

  /* 最后一道：这个角色真的"看得见"它的菜单（本轮核心承诺）。
     直接打 /api/me/ 不行（那是当前登录者），改看 user_profile 的等价口径：
     role-options 只给候选，真正渲染菜单的是 user_profile —— 用后端 shell 验不了，
     所以这里退一步：断言菜单数与列表一致，并在后端测试
     common.test_role_profile.RoleCreateTests.test_new_role_sees_its_menus 里
     已用 user_profile 直接验证。探针不重复造这个判据。 */
  check.ok((created.menus || []).length === 2, "菜单数 = 2，与勾选一致");

  await page.screenshot({path: args.out + "/role-perms-list.png"});

  /* 清理：探针每跑一次建一个角色，不删会把下拉和列表越堆越多。 */
  const del = await api("/api/v1/common/roles/" + created.id + "/", "DELETE");
  check.ok(del.status === 204, "清理：删除探针角色", String(del.status));
} finally {
  /* 收尾统一走 check.summary()（返回退出码）+ 关浏览器。
     lib.mjs 没有 check.finish —— 第一版写了它，报 TypeError 之后
     前 10 条 PASS 全被吞成 exit 1。 */
  const code = check.summary();
  await browser.close();
  process.exitCode = code;
}
