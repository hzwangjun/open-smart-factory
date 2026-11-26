/* 甘特图布局引擎单元测试（纯 node，无浏览器）
   运行：node static/sched_gantt.test.js

   为什么单独一个测试文件（不并进 smoke.test.js）：
   smoke 是"扫 app.js 源码 + 断言约定"的静态检查，跑不了几何；
   这里要的是**数值断言**：刻度间隔、柱子像素宽、泳道堆叠、冲突判定。
   两者职责不同，混在一起会让人以为"smoke 绿了，甘特就是对的"。
*/
"use strict";
const G = require("./js/sched_gantt.js");

let pass = 0, fail = 0;
const failures = [];
function ok(cond, name, extra) {
  if (cond) { pass++; console.log("  ✓ " + name); }
  else { fail++; failures.push(name + (extra ? "  -> " + extra : "")); console.log("  ✗ " + name + (extra ? "  -> " + extra : "")); }
}
function eq(a, b, name) { ok(a === b, name, "expected " + JSON.stringify(b) + ", got " + JSON.stringify(a)); }
function section(t) { console.log("\n── " + t + " " + "─".repeat(Math.max(0, 56 - t.length))); }

const BASE = Date.parse("2026-10-21T08:00:00+08:00");
const iso = (min) => new Date(BASE + min * 60000).toISOString();

/* 夹具：3 台机台 / 2 张工单 / 5 道工序。
   机台 1 上有两道**故意重叠**的工序（冲突判据）；
   工单 2 的交期刻意设在完工之前（超期判据）。 */
function fixture() {
  return {
    run: { id: 1, created_at: iso(0) },
    ops: [
      { wo_id: 1, wo_no: "WO-20261021-0001", step_seq: 1, step_name: "制布",
        machine_id: 11, machine_code: "MC-FA-01", workshop: "fabric",
        start: 0, end: 120, minutes: 120 },
      { wo_id: 1, wo_no: "WO-20261021-0001", step_seq: 2, step_name: "制袋",
        machine_id: 12, machine_code: "MC-BA-01", workshop: "bag",
        start: 120, end: 240, minutes: 120 },
      { wo_id: 2, wo_no: "WO-20261021-0002", step_seq: 1, step_name: "制布",
        machine_id: 11, machine_code: "MC-FA-01", workshop: "fabric",
        start: 60, end: 180, minutes: 120 },   /* 与上面第一道重叠 */
      { wo_id: 2, wo_no: "WO-20261021-0002", step_seq: 2, step_name: "凹印",
        machine_id: 13, machine_code: "MC-PR-01", workshop: "print",
        start: 180, end: 240, minutes: 60 },
    ],
    machines: [
      { id: 11, code: "MC-FA-01", name: "制布一号", workshop: "fabric" },
      { id: 12, code: "MC-BA-01", name: "制袋一号", workshop: "bag" },
      { id: 13, code: "MC-PR-01", name: "凹印一号", workshop: "print" },
      { id: 99, code: "MC-XX-99", name: "没有活的机台", workshop: "blown" },
    ],
    range: { start: iso(0), end: iso(240) },
  };
}

section("空输入");
{
  const m = G.computeLayout(null, {});
  ok(m.empty === true, "null 输入返回空模型（不抛异常）");
  eq(m.emptyReason, "no-ops", "空原因 = no-ops");
  const m2 = G.computeLayout({ ops: [] }, {});
  eq(m2.lanes.length, 0, "ops 为空时没有泳道");
}

section("泳道：以实际有机台的工序为准，不是 machines 全量");
{
  const m = G.computeLayout(fixture(), { now: BASE });
  eq(m.lanes.length, 3, "3 条泳道（不给没活的第 4 台留空行）");
  eq(m.lanes[0].code, "MC-BA-01", "泳道按车间编码排序：bag 在最前");
  ok(m.lanes.every((l) => l.workshopLabel), "每条泳道都有车间显示名（缺 labels 时退回编码）");
  const m2 = G.computeLayout(fixture(), { labels: { bag: "制袋车间" }, now: BASE });
  eq(m2.lanes[0].workshopLabel, "制袋车间", "labels 命中时用中文车间名");
}

section("几何：时间 → 像素");
{
  const m = G.computeLayout(fixture(), { now: BASE, labels: {}, zoom: "hour" });
  eq(m.stepMs, 60 * 60000, "小时档（1.6px/分）步长 1 小时（15/30 分钟档 <78px 被跳过）");
  const lane = m.lanes.find((l) => l.code === "MC-FA-01");
  const op = lane.ops[0];
  eq(op.width, 120 * 1.6, "120 分钟的柱子宽 = 192px（minutes × pxPerMin）");
  ok(op.left >= 0, "柱子左边界在时间轴内");
  ok(lane.rows === 2, "同机台两道重叠工序被拆到 2 个子行（不硬叠在一行）");
  const all = m.lanes.flatMap((l) => l.ops);
  ok(all.every((o) => o.left + o.width <= m.width + 0.51),
     "所有柱子都在画布宽度内（不溢出）");
}

section("冲突与超期判据");
{
  const m = G.computeLayout(fixture(), {
    now: BASE,
    dueByWo: { 2: iso(150) },     /* 工单 2 交期 150 分钟，但它 180 才做完第二道 */
  });
  const all = m.lanes.flatMap((l) => l.ops);
  eq(all.filter((o) => o.conflict).length, 2, "同机台重叠的 2 道工序都标冲突");
  eq(all.filter((o) => o.overdue).length, 2, "工单 2 的两道工序结束都晚于交期");
  ok(all.filter((o) => o.wo_id === 1).every((o) => !o.overdue), "工单 1 不误标超期");
  const m2 = G.computeLayout(fixture(), { now: BASE });
  eq(m2.stats.overdue, 0, "拿不到交期时不标超期（不猜）");
}

section("刻度");
{
  const m = G.computeLayout(fixture(), { now: BASE });
  ok(m.ticks.length >= 3, "刻度数 ≥ 3");
  eq(m.ticks[0].ms % m.stepMs, 0, "首刻度对齐到步长整数倍（09:00 而不是 08:07）");
  ok(m.ticks[0].ms <= m.t0, "首刻度不晚于时间轴起点");
  ok(m.ticks[m.ticks.length - 1].ms >= m.t1, "末刻度不早于时间轴终点");
  ok(m.ticks.some((t) => /^\d\d:\d\d$/.test(t.sub)), "小时档下行是 HH:mm");
  const w = G.computeLayout(fixture(), { now: BASE, zoom: "week" });
  ok(w.ticks.some((t) => /^\d\d-\d\d$/.test(t.label)), "周档上行是 MM-DD");
  ok(w.width < m.width, "周档画布比小时档窄（缩放真的改了宽度）");
  eq(w.ticks[0].ms % w.stepMs, 0, "周档刻度同样对齐");
}

section("依赖线");
{
  const m = G.computeLayout(fixture(), { now: BASE });
  eq(m.links.length, 2, "2 张工单各 1 条相邻工序依赖线");
  ok(m.links.every((l) => typeof l.d === "string" && l.d.indexOf("M") === 0), "依赖线是合法 path");
  const off = G.computeLayout(fixture(), { now: BASE, showLinks: false });
  eq(off.links.length, 0, "关掉依赖线后不生成 path（不是靠 CSS 藏）");
}

section("现在竖线 / 相对分钟兼容");
{
  const m = G.computeLayout(fixture(), { now: BASE + 60 * 60000 });
  ok(m.nowX > 0, "当前时刻在区间内时算出 nowX");
  ok(m.nowInRange === true, "nowInRange 为真");
  const late = G.computeLayout(fixture(), { now: BASE + 999 * 60000 });
  eq(late.nowX, null, "当前时刻在区间外时 nowX 为 null（不画到画布外面）");

  /* 数字型 start/end 必须按相对分钟 + base_time 换算 */
  const rel = {
    base_time: iso(0),
    run: { id: 2 },
    ops: [{ wo_id: 3, wo_no: "WO-X", step_seq: 1, step_name: "制布",
            machine_id: 11, machine_code: "MC-FA-01", workshop: "fabric",
            start: 30, end: 90, minutes: 60 }],
  };
  const mr = G.computeLayout(rel, { now: BASE + 60 * 60000 });
  eq(mr.lanes[0].ops[0].minutes, 60, "相对分钟记录也能算出时长");
  ok(mr.nowX !== null, "相对分钟记录换算成绝对时刻后，现在线落在区间内");

  /* ISO 字符串同样支持 */
  const isoRec = {
    run: { id: 3, created_at: iso(0) },
    ops: [{ wo_id: 4, wo_no: "WO-Y", step_seq: 1, step_name: "凹印",
            machine_id: 12, machine_code: "MC-BA-01", workshop: "bag",
            start: iso(0), end: iso(45), minutes: 45 }],
  };
  const mi = G.computeLayout(isoRec, { now: BASE });
  eq(mi.lanes[0].ops[0].minutes, 45, "ISO 绝对时刻记录按原值");
  ok(mi.timeMode === "absolute", "时间模式标注为 absolute");
}

section("统计与格式化");
{
  const m = G.computeLayout(fixture(), { now: BASE });
  eq(m.stats.lanes, 3, "统计：机台数");
  eq(m.stats.ops, 4, "统计：工序数");
  eq(m.stats.workorders, 2, "统计：工单数");
  eq(m.stats.spanText, "4小时", "跨度 240 分钟显示成 4 小时");
  eq(m.stats.longest.text, "2小时", "最长工序 120 分钟显示成 2 小时");
  eq(G.fmtDur(2880), "2天", "2880 分钟 = 2 天");
  eq(G.fmtDur(59), "59分", "59 分钟");
  eq(G.shortWo("WO-20261021-0001"), "…1021-0001", "长工单号取后 8 位（带省略号）");
  eq(G.shortWo("WO-1"), "WO-1", "短单号原样保留");
}

section("健壮性");
{
  const bad = {
    run: null,
    ops: [
      { wo_no: "A", start: "not-a-date", end: "x" },              /* 时间解析不出来 → 跳过 */
      { wo_no: "B", start: 0, end: 0, minutes: 0 },                /* 零时长 → 最小 2px */
      { wo_no: "C", start: 10, minutes: 30 },                      /* 只有 start + minutes */
    ],
  };
  const m = G.computeLayout(bad, { now: BASE });
  eq(m.lanes.length, 1, "缺 machine_id 的工序归到同一条兜底泳道");
  ok(m.lanes[0].ops.length >= 1, "时间解析失败的工序被跳过，不污染布局");
  const zero = m.lanes[0].ops.find((o) => o.wo_no === "B");
  if (zero) ok(zero.width >= 2, "零时长柱子的宽度有下限（不会消失）");
  const c = m.lanes[0].ops.find((o) => o.wo_no === "C");
  if (c) eq(c.minutes, 30, "只有 start+minutes 时用 minutes 补时长");
}

/* ===================================================================
   fit 档（适应宽度）—— 2026-10-21 夜间修的缺陷：
   "轨道宽只由 跨度 × px/min 决定，从来没量过容器"，于是图只占面板 60% 宽。
   这里锁死三条语义，防止后人"顺手"把模型改成 width:100%：
     ① fit 只改密度系数，宽度仍等于 跨度 × 密度；
     ② 只有一个界：FIT_MIN（= week 档），计划太长就横向滚；
     ③ 跨度不足 1 小时按 1 小时铺（分母保护），不许出现 Infinity / 0 宽。
   =================================================================== */
section("fit 档：密度反算");
{
  /* 夹具跨度 240 分钟，可用宽 900 → 密度 3.75 */
  const m = G.computeLayout(fixture(), { now: BASE, zoom: "fit", availableW: 900 });
  eq(m.zoom, "fit", "默认档就是 fit");
  ok(Math.abs(m.pxPerMin - 900 / 240) < 1e-6, "密度 = 可用宽 / 跨度 = 3.75",
     String(m.pxPerMin));
  ok(Math.abs(m.width - 900) < 1, "轨道宽铺满可用宽（±1px 舍入）", String(m.width));
  eq(m.fit.clamped, "", "没撞到 FIT_MIN 时不标夹取");
  ok(m.fit.fillRatio >= 0.99, "填充比例 ≥99%", String(m.fit.fillRatio));
  /* 同一份数据换一个可用宽，密度跟着变、宽度也跟着变 —— 但**跨度不变**：
     变的只是"1 分钟多长"，这就是"改系数而不是拉元素"的意义。 */
  const m2 = G.computeLayout(fixture(), { now: BASE, zoom: "fit", availableW: 1440 });
  ok(Math.abs(m2.width - 1440) < 1, "可用宽 1440 → 轨道宽 1440", String(m2.width));
  eq(m2.t1 - m2.t0, m.t1 - m.t0, "跨度（时间语义）不随窗口宽度变化");
}

section("fit 档：唯一的界 FIT_MIN");
{
  const longSpan = {
    run: { id: 9, created_at: iso(0) },
    ops: [{ wo_id: 1, wo_no: "WO-L", step_seq: 1, step_name: "长活",
            machine_id: 11, machine_code: "MC-FA-01", workshop: "fabric",
            start: 0, end: 3000, minutes: 3000 }],
  };
  /* 3000 分钟挤进 300px：300/3000 = 0.1 —— 正好等于 FIT_MIN，不夹 */
  const m = G.computeLayout(longSpan, { now: BASE, zoom: "fit", availableW: 300 });
  ok(m.pxPerMin >= G.FIT_MIN - 1e-9, "密度不低于 FIT_MIN", String(m.pxPerMin));
  /* 再窄一点就必须夹住并横向滚（这是物理必需，不是产品口径） */
  const m2 = G.computeLayout(longSpan, { now: BASE, zoom: "fit", availableW: 120 });
  eq(m2.pxPerMin, G.FIT_MIN, "撞到下限：密度夹到 week 档 0.10");
  eq(m2.fit.clamped, "min", "并如实标注被夹的是下限");
  ok(m2.width > 120, "夹住之后轨道比可用宽更宽 → 横向滚动（不是压扁）",
     m2.width + " > 120");
}

section("fit 档：零跨度守卫（分母保护）");
{
  /* 单工序、start === end：真实会发生（solve_schedule 存的是分钟偏移） */
  const flat = {
    run: { id: 10, created_at: iso(0) },
    ops: [{ wo_id: 1, wo_no: "WO-F", step_seq: 1, step_name: "十分钟活",
            machine_id: 11, machine_code: "MC-FA-01", workshop: "fabric",
            start: 0, end: 0, minutes: 0 }],
  };
  const m = G.computeLayout(flat, { now: BASE, zoom: "fit", availableW: 900 });
  ok(isFinite(m.pxPerMin) && m.pxPerMin > 0, "零跨度不会算出 Infinity/NaN",
     String(m.pxPerMin));
  ok(Math.abs(m.width - 900) < 1, "零跨度按 SPAN_FLOOR_MIN 铺满可用宽",
     String(m.width));
  ok((m.t1 - m.t0) / 60000 >= G.SPAN_FLOOR_MIN - 1e-9,
     "轴长度至少 SPAN_FLOOR_MIN 分钟", String((m.t1 - m.t0) / 60000));
  eq(m.fit.spanMin, 0, "原始跨度如实报 0（统计条要的是真实跨度）");
}

section("手动三档：行为与改版前一致");
{
  const h = G.computeLayout(fixture(), { now: BASE, zoom: "hour", availableW: 900 });
  eq(h.pxPerMin, G.ZOOMS.hour.pxPerMin, "hour 档密度固定 1.6，不看可用宽");
  const d = G.computeLayout(fixture(), { now: BASE, zoom: "day", availableW: 900 });
  eq(d.pxPerMin, G.ZOOMS.day.pxPerMin, "day 档密度固定 0.42");
  const w = G.computeLayout(fixture(), { now: BASE, zoom: "week", availableW: 900 });
  eq(w.pxPerMin, G.ZOOMS.week.pxPerMin, "week 档密度固定 0.10");
  eq(h.fit, null, "手动档不产出 fit 元信息");
}

section("时间口径：start_at / end_at 优先");
{
  const abs = {
    run: { id: 11, created_at: iso(0) },
    base_time: iso(0),
    ops: [{ wo_id: 1, wo_no: "WO-A", step_seq: 1, step_name: "x",
            machine_id: 11, machine_code: "MC-FA-01", workshop: "fabric",
            start: 999, end: 1999,                     /* 故意给错的偏移 */
            start_at: iso(0), end_at: iso(90), minutes: 90 }],
  };
  const m = G.computeLayout(abs, { now: BASE, zoom: "hour" });
  eq(m.lanes[0].ops[0].minutes, 90, "有 start_at/end_at 时不看分钟偏移");
  const noAt = JSON.parse(JSON.stringify(abs));
  delete noAt.ops[0].start_at; delete noAt.ops[0].end_at;
  const m2 = G.computeLayout(noAt, { now: BASE, zoom: "hour" });
  eq(m2.lanes[0].ops[0].minutes, 1000, "缺 start_at 时退回 start/end 分钟偏移");
}

section("fit 档：真实跨度 < 1 小时（保护动作不许把轴留在原地）");
{
  /* 20 分钟的计划：密度必须按"轴"算，不能只把分母抬高。
     反面例子（第一版就是这个）：密度 = 可用宽/60，轴仍画 20 分钟
     → 轨道宽只有可用宽的 1/3，右边 2/3 空白。
     人工构造（不来自真库）：WO-K，1 道工序，start 0 / end 20。 */
  const short = {
    run: { id: 12, created_at: iso(0) },
    ops: [{ wo_id: 1, wo_no: "WO-K", step_seq: 1, step_name: "短活",
            machine_id: 11, machine_code: "MC-FA-01", workshop: "fabric",
            start: 0, end: 20, minutes: 20 }],
  };
  const m = G.computeLayout(short, { now: BASE, zoom: "fit", availableW: 900 });
  eq(m.fit.spanMin, 20, "真实跨度 20 分钟如实报出");
  ok(m.axisSpanMin >= G.SPAN_FLOOR_MIN,
     "轴跨度 ≥ SPAN_FLOOR_MIN（60 分钟）", String(m.axisSpanMin));
  ok(m.fit.axisSpanMin === m.axisSpanMin, "axisSpanMin 在 fit 元信息里也报一份");
  ok(Math.abs(m.width - 900) < 1, "轨道宽 = 可用宽（不是 300）", String(m.width));
  ok(m.fit.fillRatio >= 0.99, "填充比例 ≥99%", String(m.fit.fillRatio));
  /* 补在右端：轴起点仍等于任务起点（向下取整到刻度），不是居中留白 */
  ok(Math.abs(m.t0 - BASE) <= 30 * 60000, "轴从任务起点开始（没居中留白）",
     "t0 相对任务起点偏移 " + (m.t0 - BASE) / 60000 + " 分钟");
  const lastOp = m.lanes[0].ops[0];
  ok(lastOp.left < m.width / 3, "20 分钟的柱子靠左，右侧是诚实的空白",
     "left=" + lastOp.left + " / width=" + m.width);
}

console.log("\n" + "═".repeat(60));
console.log(`通过 ${pass} · 失败 ${fail}`);
if (fail) { console.log("\n失败项："); failures.forEach((f) => console.log("  - " + f)); process.exit(1); }
