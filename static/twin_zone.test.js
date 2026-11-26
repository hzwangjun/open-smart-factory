/* ============================================================================
   twin_zone.js 的纯函数单测（node 直接跑，不需要浏览器）
   ----------------------------------------------------------------------------
   跑法：node static/twin_zone.test.js

   ## 为什么这组测试值得写

   twin_zone.js 是**纯计算层**（不碰 DOM、不发请求），所以它能像数学函数一样测。
   而它产出的两个东西恰好是最容易"静默出错"的：
     · 分档阈值 —— 错了不会报错，只是"某天机台多了以后卡起来"；
     · 命中矩形 —— 错了不会报错，只是"点了没反应 / 点错机器"。
   这两类问题都只能靠断言抓，靠截图看不出来（截图里 80 个格子长得都一样）。

   ## 假 canvas 的边界（写清楚免得误以为测了渲染）

   这里的 ctx 只记录**调用**，不真的画像素。所以本文件能证明：
     ✅ 该画的都调了、数量对、坐标落在区域内、命中矩形数量对
     ❌ 证明不了"颜色好看 / 文字没重叠 / 高 DPI 清晰"
   后者只能靠截图人眼验收 —— 不要把"单测全绿"当成"画面没问题"。
   ========================================================================= */
const assert = require("assert");
const TwinZone = require("./js/twin_zone.js");

/* ---------- 假 canvas ---------- */
function makeCtx() {
  const ops = [];
  const rec = (name) => (...args) => ops.push({ name, args });
  const ctx = {
    ops,
    fillStyle: "", strokeStyle: "", lineWidth: 1, globalAlpha: 1,
    font: "", textAlign: "", textBaseline: "",
    clearRect: rec("clearRect"), fillRect: rec("fillRect"),
    strokeRect: rec("strokeRect"), beginPath: rec("beginPath"),
    moveTo: rec("moveTo"), lineTo: rec("lineTo"), stroke: rec("stroke"),
    fillText: rec("fillText"), setLineDash: rec("setLineDash")
  };
  return ctx;
}
const DIM = { width: 900, height: 600 };
const STYLE = {
  ok: "#059669", idle: "#94a3b8", fault: "#dc2626", mt: "#d97706",
  accent: "#6366f1", line: "#e2e8f0", lineStrong: "#94a3b8", panel: "#fff",
  ink: "#111827", ink2: "#374151", ink3: "#6b7280", rackFill: "#cbd5e1",
  aisle: "#dbeafe", stacker: "#22d3ee"
};
const ZONE = { code: "bag-4", name: "制袋车间", w: 62400, h: 43200, kind: "machine" };

let pass = 0, fail = 0;
function ok(cond, msg) {
  if (cond) { pass++; console.log("  ✓ " + msg); }
  else { fail++; console.log("  ✗ " + msg); }
}
function eq(a, b, msg) { ok(JSON.stringify(a) === JSON.stringify(b), msg + "（实际=" + JSON.stringify(a) + "）"); }
function section(t) { console.log("\n── " + t + " " + "-".repeat(Math.max(0, 58 - t.length))); }

/* ==================== 1. 分档阈值 ==================== */
section("1. 分档阈值（决定画不画编号）");
{
  const T = TwinZone._tiers;
  ok(TwinZone.tier(0) === "code", "0 台 → code 档");
  ok(TwinZone.tier(T.CODE) === "code", T.CODE + " 台仍画编号（边界含等号）");
  ok(TwinZone.tier(T.CODE + 1) === "color", (T.CODE + 1) + " 台退到只画色（边界不含等号）");
  ok(TwinZone.tier(T.COLOR) === "color", T.COLOR + " 台仍只画色");
  ok(TwinZone.tier(T.COLOR + 1) === "block", (T.COLOR + 1) + " 台退到纯块");
  /* 这三条是"顺序反过来也能全绿"的典型：必须验方向 */
  ok(TwinZone.tier(80) === "code" && TwinZone.tier(3000) === "color",
     "小数量走 code、中等数量走 color（方向对）");
}

/* ==================== 2. 编号截短 ==================== */
section("2. shortCode（格子太窄，只留后两段）");
{
  eq(TwinZone.shortCode("MC-BA-07"), "BA-07", "MC-BA-07 → BA-07");
  eq(TwinZone.shortCode("DEV-CO-03"), "CO-03", "DEV-CO-03 → CO-03");
  eq(TwinZone.shortCode("X"), "X", "短编码原样返回");
  eq(TwinZone.shortCode("MC-FL-01-X"), "01-X", "四段取末两段");
  eq(TwinZone.shortCode(""), "", "空串不炸");
  eq(TwinZone.shortCode(null), "", "null 不炸（容错比崩溃好）");
}

/* ==================== 3. 等比铺满 ==================== */
section("3. fit：等比 + 居中");
{
  /* 62.4 × 43.2 的区铺进 900×600 的画布：宽高比 1.444 vs 1.5 → 受宽度约束 */
  const f = TwinZone.fit(ZONE, 900, 600, 44);
  const usableW = 900 - 88, usableH = 600 - 88;
  const usedW = ZONE.w * f.p, usedH = ZONE.h * f.p;
  /* ⚠ 不要断言"某一侧用满"：哪一侧受限取决于**宽高比**，不是固定的一侧。
     62.4×43.2（1.444）铺进 812×512（1.586）时是**高度**受限 ——
     我第一版写成"宽度正好用满"，红了一次，是测试的前提错了，不是代码错了。
     正确的不变式只有两条：① 至少一个方向用满（不浪费画布）② 两个方向都不溢出。 */
  ok(Math.min(Math.abs(usedW - usableW), Math.abs(usedH - usableH)) < 0.01,
     "至少一个方向正好用满可用空间（不浪费画布）");
  ok(usedW <= usableW + 0.01 && usedH <= usableH + 0.01, "两个方向都不超出留白范围");
  /* 等比：横竖系数必须是**同一个** p —— 这也是"不被拉成正方形"的机器判据 */
  ok(Math.abs((usedW / ZONE.w) - (usedH / ZONE.h)) < 1e-9, "横竖缩放系数相同（等比，不变形）");
  ok(Math.abs(f.ox * 2 + usedW - 900) < 0.01, "水平居中");
  ok(Math.abs(f.oy * 2 + usedH - 600) < 0.01, "垂直居中");
}

/* ==================== 4. machine 形态 ==================== */
section("4. render（machine）：数量 / 界内 / 未布点");
{
  const machines = [
    { code: "MC-BA-01", name: "1号", status: "running", pos_x: 0, pos_y: 0, pos_w: 2400, pos_h: 2000 },
    { code: "MC-BA-02", name: "2号", status: "standby", pos_x: 3800, pos_y: 0, pos_w: 2400, pos_h: 2000 },
    { code: "MC-BA-03", name: "3号", status: "fault", pos_x: 7600, pos_y: 0, pos_w: 2400, pos_h: 2000 },
    /* 无坐标：必须只计数、不进命中列表（否则会画到 (0,0) 抢第一台的位置） */
    { code: "MC-BA-04", name: "4号", status: "standby", pos_x: null, pos_y: null, pos_w: 2400, pos_h: 2000 }
  ];
  const ctx = makeCtx();
  const r = TwinZone.render(ctx, DIM, ZONE, machines, { style: STYLE, hasWo: (c) => c === "MC-BA-02" });

  eq(r.items.length, 3, "命中项 3 个（无坐标那台不计）");
  eq(r.stats.total, 4, "总数 4（含无坐标）");
  eq(r.stats.unplaced, 1, "未布点 1 台");
  eq(r.stats.placed, 3, "布点 3 台");
  eq(r.stats.withWo, 1, "在制 1 台（第二视觉维度）");
  ok(r.stats.byStatus.running === 1 && r.stats.byStatus.fault === 1, "状态分桶正确");

  /* 所有矩形都要在区域轮廓内（画到区外面是视觉事故，但不会报错） */
  const f = r.fit;
  const inside = r.items.every((it) => it.pts.every((pt) =>
    pt[0] >= f.ox - 0.01 && pt[0] <= f.ox + ZONE.w * f.p + 0.01 &&
    pt[1] >= f.oy - 0.01 && pt[1] <= f.oy + ZONE.h * f.p + 0.01));
  ok(inside, "所有机台矩形都在区域轮廓内");
  ok(r.items.every((it) => it.pts.length === 4), "命中项都是四点矩形（hitTest 认的形状）");
  ok(/逐台编号/.test(r.note), "80 台以内 → 说明是'逐台编号'");
}

/* ==================== 5. 分档对绘制的影响 ==================== */
section("5. 分档真的改变了绘制（不只是改了一个字段）");
{
  /* 造 1000 台：超过 code 档 → 一次 fillText 都不该有 */
  const many = [];
  for (let i = 0; i < 1000; i++) {
    many.push({ code: "MC-X-" + i, status: "standby",
      pos_x: (i % 20) * 3000, pos_y: Math.floor(i / 20) * 3000, pos_w: 2400, pos_h: 2000 });
  }
  /* 只数"机台编号"那一类文字：画布上还有标题/数量/比例尺/指北，
     把 fillText 总数当机台编号会误判（我第一版就是这么写成 4 次"编号"的，
     那 4 次其实是标题+数量+比例尺+指北）。用短编码前缀区分。 */
  /* ⚠ prefix 必须当参数传：两组测试用的机台编码前缀不同（X- / S-），
     写死一个前缀会让另一组永远数到 0 —— 我第一版就写死了 "X-"。 */
  const labelOps = (ctx, prefix) => ctx.ops.filter(
    (o) => o.name === "fillText" && String(o.args[0]).indexOf(prefix) === 0);

  const c1 = makeCtx();
  TwinZone.render(c1, DIM, ZONE, many, { style: STYLE });
  ok(labelOps(c1, "X-").length === 0,
     "1000 台（color 档）→ 一个机台编号都不画（实际 " + labelOps(c1, "X-").length + " 个）");

  /* 对照组：**必须换一个"区小、机器少"的场景**，不能拿上面那 20 台来对照。
     为什么（这条我写错过一次）：画不画编号的判据是**屏上像素宽 ≥ 46px**，
     不是"台数少"。上面那批机台铺在 62.4m 的区里，单台屏宽只有约 28px，
     就算只有 20 台也不该画编号 —— 代码是对的，是我的对照场景选错了。
     区缩到 12×8m、4 台之后，单台约 160px，这时才该有编号。 */
  const smallZone = { code: "small", name: "小车间", w: 12000, h: 8000, kind: "machine" };
  const few = [0, 1, 2, 3].map((i) => ({
    code: "MC-S-0" + (i + 1), status: "standby",
    pos_x: i * 3000, pos_y: 0, pos_w: 2400, pos_h: 2000
  }));
  const c2 = makeCtx();
  TwinZone.render(c2, DIM, smallZone, few, { style: STYLE });
  ok(labelOps(c2, "S-").length === 4,
     "小区 4 台（code 档且单台够宽）→ 4 个编号都画（对照组，实际 " + labelOps(c2, "S-").length + " 个）");

  /* 反向对照：同样 4 台放进 62.4m 的大区 → 单台变窄，编号自动省略。
     这一条钉的是"阈值真的按像素宽判断"，而不是按台数。 */
  const bigFew = few.map((m) => Object.assign({}, m, { pos_x: m.pos_x * 5 }));
  const c3 = makeCtx();
  TwinZone.render(c3, DIM, ZONE, bigFew, { style: STYLE });
  ok(labelOps(c3, "S-").length === 0,
     "同样 4 台放大区里 → 屏宽不够，编号省略（判据是像素宽不是台数）");
}

/* ==================== 6. asrs 形态 ==================== */
section("6. renderAsrs：巷道 / 货架排 / 堆垛机");
{
  const z = { code: "asrs-4", name: "成品四向穿梭车库", w: 62400, h: 43200, kind: "asrs", props: {} };
  const pr = TwinZone.resolveAsrsParams(z, {});
  eq(pr.aisles, 2, "默认 2 条巷道（库里 stacker 2 台）");
  eq(pr.cols, 13, "默认 13 列（rack spec cols 13.5 → 13）");
  /* ⚠ 这里原来是 17 —— 那是**旧层数**（17 层时代），本轮修成 5。
     这条断言当时就在"守住一个错值"：它绿着，而兜底路径画出来的层数跟实际不符。
     判据别写"因为兜底常量是 5"，要写"因为货架A 是 5 层"（同一份事实）。 */
  eq(pr.levels, 5, "默认 5 层（与 asrs_params.js 的货架A 一致；17 是旧层数，已废）");
  ok(pr.assumed === true, "用的是默认值 → assumed=true（图上必须标'示意'）");

  const ctx = makeCtx();
  const r = TwinZone.renderAsrs(ctx, DIM, z, { style: STYLE });
  eq(r.items.length, 2 * 2 + 2, "命中项 = 2 巷道 × 2 排货架 + 2 台堆垛机 = 6");
  ok(r.items.filter((x) => x.kind === "rack").length === 4, "货架排 4 个");
  ok(r.items.filter((x) => x.kind === "stacker").length === 2, "堆垛机 2 台");
  ok(/示意/.test(r.note), "note 里明确写了'示意'（不许把假设画成实测）");
  eq(r.stats.bays, 2 * 2 * 13, "货位面数 = 巷道×2×列 = 52");

  /* 所有命中矩形都在区域内 */
  const f = r.fit, W = DIM.width, H = DIM.height;
  const inside = r.items.every((it) => it.pts.every((pt) =>
    pt[0] >= -0.01 && pt[0] <= W + 0.01 && pt[1] >= -0.01 && pt[1] <= H + 0.01));
  ok(inside, "堆垛机/货架矩形都在画布内");

  /* 参数覆盖：给了 props 就不该再 assumed */
  const z2 = { code: "asrs-7", w: 28800, h: 36480, kind: "asrs",
               props: { asrs: { aisles: 3, cols: 20, levels: 12, rackDepth: 2400, aisleWidth: 1600 } } };
  const pr2 = TwinZone.resolveAsrsParams(z2, {});
  eq(pr2.aisles, 3, "props 覆盖 aisles=3");
  eq(pr2.cols, 20, "props 覆盖 cols=20");
  ok(pr2.assumed === false, "参数全来自 props → assumed=false（不标示意）");

  /* 极端：巷道太多、区太窄 → 必须压缩而不是溢出 */
  const z3 = { code: "narrow", w: 8000, h: 8000, kind: "asrs",
               props: { asrs: { aisles: 6, cols: 5, levels: 5, rackDepth: 2400, aisleWidth: 1500 } } };
  const ctx3 = makeCtx();
  const r3 = TwinZone.renderAsrs(ctx3, DIM, z3, { style: STYLE });
  ok(r3.items.length === 6 * 2 + 6, "6 巷道仍出 18 个命中项（没有因为放不下就少画）");
  const inside3 = r3.items.every((it) => it.pts.every((pt) =>
    pt[0] >= -0.01 && pt[0] <= DIM.width + 0.01 && pt[1] >= -0.01 && pt[1] <= DIM.height + 0.01));
  ok(inside3, "放不下时按比例压缩，仍然不越出画布");
}


/* ==================== 7. 与仓库大屏共享同一份几何 ==================== */
section("7. 参数只有一个来源（asrs_params.js）");
{
  /* 关键：孪生第三级的默认参数必须来自 asrs_params.js，
     而不是 twin_zone.js 里再抄一份。做法是把共享全局注入后重新解析。 */
  const params = require("./js/asrs_params.js");
  global.ASRS_ZONE_PARAMS = params.ASRS_ZONE_PARAMS;
  const pr = TwinZone.resolveAsrsParams({ code: "x", props: {} }, {});
  eq(pr.aisles, params.ASRS_ZONE_PARAMS.aisles, "巷道数来自共享参数");
  eq(pr.cols, params.ASRS_ZONE_PARAMS.cols, "列数来自共享参数");
  eq(pr.levels, params.ASRS_ZONE_PARAMS.levels, "层数来自共享参数");

  /* 共享参数本身必须与"堆垛机库·货架A"一致 —— 防两个消费方各自漂 */
  const A = params.ASRS_LIBRARIES.filter((x) => x.kind === "stacker" && !x.noLabel)[0];
  ok(!!A, "能在库定义里找到货架A");
  eq(params.ASRS_ZONE_PARAMS.aisles, A.aisles, "共享参数的巷道数 == 货架A 的 aisles");
  eq(params.ASRS_ZONE_PARAMS.cols, Math.round(A.cols), "共享参数的列数 == 货架A 的 cols（四舍五入）");
  eq(params.ASRS_ZONE_PARAMS.levels, A.levels, "共享参数的层数 == 货架A 的 levels");

  /* 库定义的规模没被抽文件时改坏 */
  eq(params.ASRS_LIBRARIES.length, 5, "库定义仍是 5 块（生产/货架A/货架B/四向车/组装）");
  ok(params.ASRS_LIBRARIES.some((x) => x.cols === 68), "四向车库仍是 68 列（CAD 实测 0.78m 列距）");
  delete global.ASRS_ZONE_PARAMS;
}

/* ============ 7b. 兜底常量 ⇄ 共享默认值（改一处必须改两处）============ */
section("7b. 兜底常量 ⇄ 共享默认值（改一处必须改两处）");
{
  /* 这段守的是 2026-11 修掉的一个**静默 bug**：`resolveAsrsParams` 的最后一道兜底
     原来写着 `levels: 17`，而 A 库早已按"轻泡货 3–5 层"改成 5 层。
     兜底只在 `asrs_params.js` 没加载时才走（脚本 404 / 时序问题 / 单页调试），
     那时 L2 会按 17 层画、实际 5 层 —— **不报错**，图上只是多出十几条细线，
     看起来像"扫描线特效"，能一直错到评审会上。

     为什么用测试守而不是只写注释：注释不会红。下次有人把 A 库改成 6 层却忘了
     改兜底，这条会红，而且红了能直接看出"兜底与共享值不一致"。 */
  const params = require("./js/asrs_params.js");
  /* 兜底分支的触发条件就是 `ASRS_ZONE_PARAMS` **未定义**，所以必须先把全局清掉，
     否则测到的是共享值那一支（那支第 7 段已经测过了）。 */
  delete global.ASRS_ZONE_PARAMS;
  const fallback = TwinZone.resolveAsrsParams({ code: "x", props: {} }, {});
  const shared = params.ASRS_ZONE_PARAMS;
  ["aisles", "cols", "levels", "rackDepth", "aisleWidth"].forEach((k) => {
    eq(fallback[k], shared[k],
       "兜底 " + k + " == 共享默认值（asrs_params.js 的货架A 派生值）");
  });
  /* 单独把层数点出来：它就是那个 bug 的现场数字 */
  eq(fallback.levels, 5, "兜底层数 = 5（17 是 17 层时代的旧值，会让 L2 静默多画 12 层）");
  const A = params.ASRS_LIBRARIES.filter((L) => L.kind === "stacker" && !L.noLabel)[0];
  eq(fallback.levels, A.levels, "兜底层数 == 货架A 的 levels（同一份事实，不许各写一份）");
  ok(fallback.assumed === true, "走兜底时 assumed=true（图上必须标'示意'）");
}

/* ==================== 8. 机台轮廓 ==================== */
section("8. 机台轮廓（大格子画侧柜，小格子只画色块）");
{
  const cnt = (ctx, name) => ctx.ops.filter((o) => o.name === name).length;
  const mk = (bw) => {
    const z = { code: "z", w: 12000, h: 8000, kind: "machine" };
    const m = [{ code: "MC-S-01", status: "standby", pos_x: 100, pos_y: 100, pos_w: bw, pos_h: 2000 }];
    const c = makeCtx();
    TwinZone.render(c, DIM, z, m, { style: STYLE });
    return c;
  };
  /* ⚠ 用**差值**判断，不要数绝对次数：画布每次都会先铺一层背景（1 次 fillRect），
     加上机身块就是 2 次；我第一版断言"小格子 = 1 次"就是因为漏了这层背景。
     差值才是"轮廓多画了几个块"的直读指标。 */
  const big = mk(4000);          /* 12m 区里 4m 宽 → 屏上约 270px，够画轮廓 */
  const tiny = mk(200);          /* 200mm → 屏上约 13px，低于 26px 阈值 */
  /* 2026-11-25 起多一个 ISA-101 状态点：够宽的 code 档在编号前画方形状态点。
     小格子（13px）不满足 bh>=16 与 MIN_LABEL_W，不画编号也不画点 —— 所以差值
     从 2 变 3（侧柜 + 操作屏 + 状态点）。这是**新增一个必须画的块**，不是放宽：
     若状态点没画出来，这里会退回 2 并变红。 */
  eq(cnt(big, "fillRect") - cnt(tiny, "fillRect"), 3,
     "大格子比小格子多画 3 个块（侧柜 + 操作屏 + ISA-101 状态点）");
  ok(cnt(big, "fillRect") >= 5, "大格子总 fillRect " + cnt(big, "fillRect") + " 次（背景+机身+侧柜+操作屏+状态点）");
  eq(cnt(tiny, "fillRect"), 2, "小格子只有背景 + 机身两块（不加细节）");
}

/* ==================== 9. 演示布局倍率（spread） ==================== */
section("9. ?layout=spread：演示布局 2.5 倍，默认仍是竣工比例");
{
  const machines = [
    { code: "MC-S-01", status: "running", pos_x: 100, pos_y: 100, pos_w: 2400, pos_h: 2000 },
    { code: "MC-S-02", status: "standby", pos_x: 3800, pos_y: 100, pos_w: 2400, pos_h: 2000 },
  ];
  const base = TwinZone.render(makeCtx(), DIM, ZONE, machines, { style: STYLE });
  const spread = TwinZone.render(makeCtx(), DIM, ZONE, machines, { style: STYLE, spread: 2.5 });
  ok(Math.abs(spread.fit.zw * 2.5 - base.fit.zw) < 1e-9,
     "展开模式把区域逻辑宽缩到 1/2.5（投影放大 2.5 倍的实现）");
  ok(spread.fit.p > base.fit.p,
     "展开倍率让 px/mm 变大：" + base.fit.p.toFixed(3) + " → " + spread.fit.p.toFixed(3));
  ok(spread.note.indexOf("演示布局 ×2.5") >= 0 && spread.note.indexOf("非竣工比例") >= 0,
     "展开模式在说明里标'非竣工比例'（不让人误当竣工图）");
  eq(base.note.indexOf("演示布局"), -1, "默认模式不出现演示布局字样");
  eq(base.items.length, spread.items.length, "命中项数量不变（缩放不改数据）");
  const zip = machines.every((m, i) => base.items[i].code === spread.items[i].code);
  ok(zip, "命中项顺序与身份不变（点选仍对得上机器）");
}

/* ==================== 汇总 ==================== */
console.log("\n" + "=".repeat(64));
console.log(`断言总数 ${pass + fail} 条：通过 ${pass} / 失败 ${fail}`);
if (fail) { console.log("有断言失败 ❌"); process.exit(1); }
console.log("全部通过 ✅");
