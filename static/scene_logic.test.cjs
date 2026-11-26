/* 工艺逻辑层纯函数测试（scene_logic.js）。
 *
 * 为什么单独一个测试文件而不是塞进 smoke.test.js
 * ------------------------------------------------
 * smoke 用 vm 把 app.js 与业务域模块拼进同一个上下文（全部是 `function xxx(){}`），
 * 而 scene_logic.js 用 ESM `export` —— 混进去要么改模块形态（失去 import 测试能力），
 * 要么改 smoke 的加载器（那是 4744 条断言的公共底座，不值得为一个新模块动它）。
 * 这里用 Node 的 vm 加载（与 smoke 同款），测试纯函数最省也最清楚。
 * 扩展名 .cjs：项目禁止 package.json（C-407），.js 会被当 CommonJS 而 ESM 报错。
 */
const fs = require("fs");
const vm = require("vm");
const path = require("path");
const sandbox = {console};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname, "js", "scene_logic.js"), "utf8"), sandbox);
const {emptyLogic, logicOf, levelOf, pushEvent, evaluateAlarms, ackEvent,
       evaluateRules, standbyTransfer, simClock, statusOf} = sandbox.sceneLogic;

let pass = 0;
let fail = 0;
const ok = (cond, msg) => {
  if (cond) { pass++; console.log("  ✓ " + msg); }
  else { fail++; console.log("  ✗ " + msg); }
};
const eq = (a, b, msg) => ok(a === b, msg + "（实际=" + JSON.stringify(a) + "）");
const section = (t) => console.log("\n── " + t + " " + "─".repeat(Math.max(0, 56 - t.length)));

const now = "2026-11-25T10:00:00Z";
const alarm = {id: "LIT101", ref: "P101-A", property: "level",
               ll: 0.5, l: 1.0, h: 4.0, hh: 5.0, unit: "m", enabled: true};
const logic = () => ({version: 1,
  ledger: [{ref: {kind: "machine", id: 1}, tag: "P101-A", name: "1#泵", spec: "", interlock_note: ""}],
  alarms: [Object.assign({}, alarm)], rules: [], events: []});
const values = (v, extra) => Object.assign({"iot.level": {value: v, quality: "GOOD", stale: false}}, extra || {});

section("1. 四级阈值");
eq(levelOf(alarm, 0.3), "LL", "低于 LL → LL");
eq(levelOf(alarm, 0.8), "L", "LL 与 L 之间 → L");
eq(levelOf(alarm, 2.0), "", "正常区间不报警");
eq(levelOf(alarm, 4.5), "H", "H 与 HH 之间 → H");
eq(levelOf(alarm, 6.0), "HH", "高于 HH → HH");
eq(levelOf(alarm, NaN), "", "非数字不报警");

section("2. 报警事件（ISA-18.2 去重与留痕）");
{
  const l = logic();
  /* 每轮都传完整 logic（alarms 不能丢），只把 events 换成上轮结果 ——
     宿主真实调用就是这个形状：logic 存在草稿里，events 每轮由判定函数回写。 */
  const withEvents = (events) => Object.assign(logic(), {events});
  const r1 = evaluateAlarms(l, values(4.5), now);
  eq(r1.events.length, 1, "越限生成一条事件");
  eq(r1.events[0].level, "H", "事件等级正确");
  eq(r1.statuses["P101-A"], "H", "状态反映等级");
  eq(l.events.length, 0, "不修改入参 logic（纯函数）");

  const r2 = evaluateAlarms(withEvents(r1.events), values(4.6), "2026-11-25T10:02:30Z");
  eq(r2.events.length, 1, "同一报警未恢复前不重复生成（防报警泛滥）");

  const r3 = evaluateAlarms(withEvents(r2.events), values(2.0), "2026-11-25T10:05:00Z");
  ok(!!r3.events[0].restored_at, "回到正常标记恢复时间（不删事件）");

  const r4 = evaluateAlarms(withEvents(r3.events), values(4.7), "2026-11-25T10:06:00Z");
  eq(r4.events.length, 2, "恢复后再次越限才算新事件");

  const r5 = ackEvent(r4, r4.events[0].id, "张工", "2026-11-25T10:07:00Z");
  eq(r5.events[0].ack_by, "张工", "确认人留痕");
  ok(!!r5.events[0].ack_at, "确认时间留痕");
  eq(r4.events[0].ack_by, "", "确认不改原对象");
}

section("3. 数据可信度（不许拿旧值演戏）");
{
  const l = logic();
  const stale = {"iot.level": {value: 4.9, quality: "GOOD", stale: true}};
  const r = evaluateAlarms(l, stale, now);
  eq(r.events.length, 0, "stale 不生成报警");
  const bad = {"iot.level": {value: 4.9, quality: "BAD", stale: false}};
  eq(evaluateAlarms(l, bad, now).events.length, 0, "质量非 GOOD 不生成报警");
  const absent = evaluateAlarms(l, {}, now);
  eq(absent.events.length, 0, "无点位不生成报警");
}

section("4. 三态状态点（ISA-101）");
eq(statusOf({}, true), "running", "正常 → running（绿）");
eq(statusOf({"P101-A": "H"}, true), "fault", "报警 → fault（红）");
eq(statusOf({"P101-A": "H"}, false), "offline", "断线优先 → offline（灰）");
eq(statusOf({}, false), "offline", "无状态但断线 → offline");

section("5. 环形缓冲与兜底");
{
  const evs = Array.from({length: 205}, (_, i) => ({
    id: "e" + i, alarm: "LIT101", level: "H", value: 4.5, at: now,
    ack_at: "", ack_by: "", restored_at: "",
  }));
  const out = pushEvent({events: evs}, {
    id: "e-new", alarm: "LIT101", level: "H", value: 4.5, at: now,
    ack_at: "", ack_by: "", restored_at: "",
  });
  eq(out.length, 200, "超过 200 条截尾（与后端 MAX_EVENTS 一致）");
  eq(logicOf(null).version, 1, "老画布无 logic 时给空配置");
  eq(logicOf({}).events.length, 0, "空文档事件列表为空");
  eq(emptyLogic().rules.length, 0, "空配置无规则");
}

section("6. P1-1 联锁规则解释执行（禁 eval）");
{
  const l = logic();
  l.rules = [
    {id: "R1", name: "低液位停泵", kind: "interlock", enabled: true,
     when: {ref: "P101-A", property: "level", operator: "lt", value: 1.0},
     then: {ref: "P101-A", action: "stop"}},
  ];
  const hit = evaluateRules(l, values(0.8));
  eq(hit.length, 1, "条件命中产出一条动作");
  eq(hit[0].action, "stop", "动作是白名单里的 stop");
  eq(evaluateRules(l, values(2.0)).length, 0, "条件不命中无动作");
  eq(evaluateRules(l, {"iot.level": {value: 0.8, stale: true}}).length, 0, "stale 不动作");
  eq(evaluateRules(l, values(0.8), {R1: false}).length, 0, "仿真态可禁用某条规则");
}

section("7. P1-2 备用自动投运（一用一备）");
{
  const group = ["P101-A", "P101-B"];
  const rt = {"P101-A": {running: true, fault: true, hours: 120},
              "P101-B": {running: false, fault: false, hours: 80}};
  const r = standbyTransfer(rt, group, "now1");
  eq(r.next["P101-A"].running, false, "故障泵停机");
  eq(r.next["P101-B"].running, true, "备用泵投运");
  eq(r.events.length, 2, "留两条事实：停机 + 投运");
  eq(rt["P101-A"].running, true, "不修改入参 runtime");

  const noFault = standbyTransfer({"P101-A": {running: true, fault: false, hours: 1},
                                   "P101-B": {running: false, fault: false, hours: 2}}, group, "n");
  eq(noFault.events.length, 0, "运行泵正常时不切换");
  const multi = standbyTransfer({"P101-A": {running: true, fault: true},
                                 "P101-B": {running: true, fault: false}}, group, "n");
  eq(multi.reason, "multiple_running", "两台同时运行拒绝自动切换");

  /* 按累计运行时间轮换：B Hours 更少，A 故障时应投 B（上面已验证）；
     反过来 B 故障、A 小时数更少则投 A。 */
  const swap = standbyTransfer({"P101-A": {running: false, fault: false, hours: 10},
                                "P101-B": {running: true, fault: true, hours: 200}}, group, "n2");
  eq(swap.next["P101-A"].running, true, "按累计运行时间选备用");
}

section("8. P1-3 仿真时钟（不写真实点位）");
eq(simClock(2, 120), 240, "1 秒 = 120 秒工艺时间");
eq(simClock(1.5, 60), 90, "倍率可配");
eq(simClock(5, 0), 600, "非法倍率回落默认 120");
eq(simClock(-1, 120), 0, "负时间不倒转");
eq(simClock(NaN, 120), 0, "NaN 不产生 NaN 工艺时间");

console.log("\n================================================");
console.log(`断言总数 ${pass + fail} 条：通过 ${pass} / 失败 ${fail}`);
if (fail) { console.log("有断言失败 ❌"); process.exit(1); }
console.log("全部通过 ✅");
