/* =====================================================================
   工艺逻辑层（document['logic']）—— 纯函数判定，不采集、不推演、不写点位
   =====================================================================

   放在哪里、为什么
   ----------------
   后端 twin/logic.py 只管"规则存得进去、安全、能读回来"；本模块管运行态判定：
   读 warehouse_runtime 已经取好的 values，算出设备三态、报警事件，交给
   component_behaviors.js 驱动画面。**不另开 fetch、不另写点位**。

   为什么是纯函数（而不是一个带 state 的对象）
   --------------------------------------------
   ① 后端 validate_logic 返回 deepcopy 后的规范化副本，前端也必须"不改入参"，
      否则编辑态的就地修改会污染已发布快照（那是只读的）；
   ② 纯函数才能在 smoke.test.js 里用 vm 直接测（不需要浏览器 DOM）；
   ③ 编辑态预览与发布态大屏调用同一份函数 —— 不会"编辑器里对、投屏上错"。

   判据：把 values 从仿真切到真实点位，本模块代码 0 改动（设计方案 §4.1）。

   ISA-18.2 报警治理（为什么事件要去重）
   --------------------------------------
   报警每 2.5 秒判定一次，如果越限就生成一条事件，一分钟内同一个液位会刷出
   24 条 —— 那就是教科书式的"报警泛滥"，操作员会条件反射忽略。
   所以：**同一个 alarm + level 未恢复前只生成一条事件**，恢复后再越限才是新事件。
   ===================================================================== */

/** 空逻辑配置（老画布没有 logic 键时用；不写进草稿，只在内存里兜底）。 */
function emptyLogic() {
  return {version: 1, ledger: [], alarms: [], rules: [], events: []};
}

/** 从 document 安全取 logic：老文档没有该键时返回空配置，不抛错。 */
function logicOf(document) {
  const logic = document && document.logic;
  if (!logic || typeof logic !== 'object') return emptyLogic();
  return logic; // 只读使用；任何修改都通过下面返回新对象的函数
}

/**
 * 从 runtime.values 里取一个点，判"能不能用于驱动"。
 *
 * 与 component_behaviors.js:14-15 同一口径：只有 GOOD 且非 stale 才可信。
 * 关键：不能用旧值"演戏"——现场设备早停了，画面还在转（那次事故的记录见
 * component_behaviors.js 头部注释）。
 */
/** 点位键：后端 runtime_payload 以 `iot.<标识>` 注入（component_sources.py:119），
 *  而画布"运行预览"的 preview-values 用**裸属性标识**做 key（scene_editor.js:659）。
 *  两处都要认，否则同一条规则在编辑器里不报警、在大屏上报 —— "编辑时好看、投屏跑偏"。
 *  优先裸键（预览态），回落 iot. 前缀（发布态）。 */
function usablePoint(values, prop) {
  if (!values || typeof values !== 'object' || !prop) return null;
  const keys = prop.indexOf('iot.') === 0 ? [prop, prop.slice(4)] : [prop, 'iot.' + prop];
  for (const key of keys) {
    const point = values[key];
    if (!point || point.value === null || point.value === undefined) continue;
    const quality = point.quality;
    if (quality && quality !== 'GOOD') continue;
    /* stale 无条件拒绝，不看 quality 在不在：
       后端 runtime_payload 的 stale 是"超过 120 秒"的硬判定（component_views.py:34），
       它比 quality 更保守。原来写 `!quality && point.stale`，等于"有 quality=GOOD
       就豁免 stale" —— 那正是拿旧值演戏的口子：点位早停报了，质量位还留着上次的 GOOD。 */
    if (point.stale) continue;
    return point;
  }
  return null;
}

/**
 * 四级阈值判定：返回命中的等级（LL/L/H/HH），未越限返回 ''。
 *
 * 为什么从 LL 往 HH 找：后端 validate_logic 已保证 LL<L<H<HH，
 * 但运行时 values 可能来自不同设备，仍按最紧急优先，避免两行同时亮。
 * 数值低于 LL → LL（低低），高于 HH → HH（高高），中间落在两档之间取较近的一档。
 */
function levelOf(alarm, value) {
  if (typeof value !== 'number' || !isFinite(value)) return '';
  if (value <= alarm.ll) return 'LL';
  if (value >= alarm.hh) return 'HH';
  if (value <= alarm.l) return 'L';
  if (value >= alarm.h) return 'H';
  return '';
}

/**
 * 生成报警事件（返回**新的** events 数组，不修改入参）。
 *
 * 去重规则（ISA-18.2）：同一 alarm + level 若已有未恢复事件，不再生成。
 * 恢复后（restored_at 非空）再次越限才是新事件 —— 这样"液位反复波动"
 * 不会把事件表刷爆。
 */
function pushEvent(logic, event) {
  const events = Array.isArray(logic.events) ? logic.events.slice() : [];
  const active = events.some((e) => e.alarm === event.alarm && e.level === event.level && !e.restored_at);
  if (!active) events.push(event);
  /* 截尾无条件执行：即使这次被去重没新增，传进来的数组也可能已经超过上限
     （后端事件上限与这里不同步、或老草稿存了超量事件）。
     放在 return 前面而不是 active 分支里，才不会漏掉这种"没新增也要收口"的情况。 */
  return events.length > 200 ? events.slice(-200) : events; // 与后端 MAX_EVENTS 一致
}

/**
 * 判定一批报警：返回 `{events, statuses}`。
 *
 * - events：新的事件数组（可能被去重，可能追加新越限）
 * - statuses：`{ [ref]: 'ok'|'LL'|'L'|'H'|'HH' }`，供状态点取色
 *
 * 不修改 logic / values。时间由调用方传 now（ISO 字符串），便于测试与回放。
 */
function evaluateAlarms(logic, values, now) {
  const alarms = Array.isArray(logic.alarms) ? logic.alarms : [];
  let events = Array.isArray(logic.events) ? logic.events.slice() : [];
  const statuses = {};
  let changed = false;

  for (const alarm of alarms) {
    if (alarm.enabled === false) continue;
    const point = usablePoint(values, alarm.property);
    if (!point) {
      // 数据不可信 → 不判定、不生成事件，也不改状态（沿用旧状态不"演戏"）。
      continue;
    }
    const level = levelOf(alarm, Number(point.value));
    const ref = alarm.ref;
    // 同一设备多个报警取最紧急的：LL/HH > L/H
    const rank = {LL: 4, HH: 4, L: 2, H: 2, '': 0};
    if (!statuses[ref] || (rank[level] || 0) > (rank[statuses[ref]] || 0)) {
      statuses[ref] = level || 'ok';
    }
    if (level) {
      const evId = 'ev-' + alarm.id + '-' + level + '-' + String(now).replace(/[^0-9]/g, '').slice(0, 14);
      const existed = events.some((e) => e.id === evId ||
        (e.alarm === alarm.id && e.level === level && !e.restored_at));
      events = pushEvent({events}, {
        id: evId, alarm: alarm.id, level, value: Number(point.value),
        at: now, ack_at: '', ack_by: '', restored_at: '',
      });
      if (!existed) changed = true;
    } else {
      // 恢复正常：把该报警仍活跃的事件标记 restored_at（不删除，留审计）
      events = events.map((e) => {
        if (e.alarm === alarm.id && !e.restored_at) {
          changed = true;
          return Object.assign({}, e, {restored_at: now});
        }
        return e;
      });
    }
  }
  return {events, statuses, changed};
}

/**
 * 确认一条报警事件（ISA-18.2：谁、何时确认必须留痕）。
 * 只给一条事件加 ack，不动其他事件；未找到则原样返回。
 */
function ackEvent(logic, eventId, who, now) {
  const events = (logic.events || []).map((e) =>
    e.id === eventId && !e.ack_at
      ? Object.assign({}, e, {ack_at: now, ack_by: who || ''})
      : e);
  return Object.assign({}, logic, {events});
}

/* =====================================================================
   P1：联锁 / 备用切换 / 仿真时钟
   =====================================================================
   这三者都是**纯函数**：只读 values 与 logic，返回 action 列表或新状态，
   不写 DOM、不写点位、不写库。宿主（画布运行预览 / 大屏）拿到 action 后
   决定怎么呈现 —— 与 component_behaviors.js 的 update(states) 同一形态。
   ===================================================================== */

/**
 * P1-1 联锁规则解释执行。
 *
 * 后端 twin/logic.py 已把条件限定为 {ref, property, operator, value}，
 * 运算符只认 gte/gt/lte/lt/eq，值只认数字/布尔 —— 这里**不做 eval**，
 * 只用查表比较（与 component_behaviors.js:16 同款写法），
 * 否则"校验安全、执行危险"就是最典型的绕过。
 *
 * 返回 `[{rule, action, ref}]`：宿主按 action 决定高亮/停转/报警，
 * 但**绝不直接下发到 PLC**（真实写控制走 openplatform 独立白名单通道）。
 */
function evaluateRules(logic, values, enabledRules) {
  const rules = Array.isArray(logic.rules) ? logic.rules : [];
  const allowed = enabledRules && typeof enabledRules === 'object' ? enabledRules : null;
  const out = [];
  for (const rule of rules) {
    if (rule.enabled === false) continue;
    if (allowed && allowed[rule.id] === false) continue; // 仿真态可临时禁用某条
    const c = rule.when;
    const point = usablePoint(values, c.property);
    if (!point) continue; // 数据不可信不动作（与报警同一口径）
    const left = typeof point.value === 'boolean' ? Number(point.value) : Number(point.value);
    const right = typeof c.value === 'boolean' ? Number(c.value) : c.value;
    if (!isFinite(left) || typeof right !== 'number' || !isFinite(right)) continue;
    const hit = ({gte: left >= right, gt: left > right,
                  lte: left <= right, lt: left < right,
                  eq: left === right})[c.operator];
    if (hit) out.push({rule: rule.id, ref: c.ref, action: rule.then.action});
  }
  return out;
}

/**
 * P1-2 备用自动投运（一用一备轮换）。
 *
 * 输入 `runtime` 是每台泵的 `{running, hours, fault}`（由宿主维护累计运行时间）。
 * 规则：
 *   ① 运行泵故障 → 找同组备用中 hours 最小的一台投运（按累计运行时间轮换）；
 *   ② 同时只允许一台 running —— 两台一起转会把"一用一备"变成"两用无备"，
 *      现场切换测试时这是要当场叫停的错误。
 * 返回 `{next, events}`：next 是新 runtime，events 追加两条事实（停机 + 投运）。
 */
function standbyTransfer(runtime, group, now) {
  const state = Object.assign({}, runtime);
  const events = [];
  const members = group.filter((id) => state[id]);
  /* running 必须**包含**故障的那台：故障泵仍然是"当前运行中的泵"，
     只不过坏了。若在这里加 `!fault` 过滤，running 会变 0，下面直接返回
     no_running，备用永远不投运 —— 那正是这个功能要解决的现场场景。 */
  const running = members.filter((id) => state[id].running);
  if (running.length !== 1) {
    // 0 台（还没起）或 >1 台（异常）都不自动切换，交人工处理。
    return {next: state, events, reason: running.length ? 'multiple_running' : 'no_running'};
  }
  const failed = running[0];
  if (!state[failed].fault) return {next: state, events};
  state[failed] = Object.assign({}, state[failed], {running: false});
  events.push({id: 'ev-fail-' + failed + '-' + now, action: 'stop', ref: failed, at: now});
  const candidates = members.filter((id) => id !== failed && !state[id].fault);
  candidates.sort((a, b) => Number(state[a].hours || 0) - Number(state[b].hours || 0));
  if (candidates.length) {
    const next = candidates[0];
    state[next] = Object.assign({}, state[next], {running: true});
    events.push({id: 'ev-standby-' + next + '-' + now, action: 'standby', ref: next, at: now});
  }
  return {next: state, events};
}

/**
 * P1-3 仿真时钟（演示态专用，不写真实点位）。
 *
 * `speed` 是"1 秒真实时间 = 多少秒工艺时间"，默认 120（文章示例同款）。
 * 返回经过 `elapsedSec` 真实秒后的工艺秒数；宿主把它喂给自己的演示值生成器。
 * 为什么是纯函数：回放、测试、调整倍率都不该影响真实采集。
 */
function simClock(elapsedSec, speed) {
  const rate = Number(speed) > 0 ? Number(speed) : 120;
  if (!isFinite(elapsedSec) || elapsedSec < 0) return 0;
  return elapsedSec * rate;
}

/**
 * 三态判定（ISA-101 状态点）：正常 / 异常 / 离线。
 *
 * 与 twin.js:2362 的 dotCls 对齐，但多一个"离线"：
 * 点位 stale 或质量非 GOOD → 离线（灰），不是"正常"。
 * 报警命中 → 异常（红）；其余 → 正常（绿）。
 */
function statusOf(statuses, alive) {
  if (!alive) return 'offline';
  const st = statuses && Object.keys(statuses).find((k) => statuses[k] && statuses[k] !== 'ok');
  return st ? 'fault' : 'running';
}

/* 暴露到全局：本项目没有打包器（C-407 禁止构建链），浏览器用 <script> 直接加载，
   Node 测试用 vm 在同一个上下文里跑 —— 与 app-*.js 的业务域模块同一形态。
   不挂到 mesApp 上：这些是纯函数，不持有任何 UI 状态。 */
const sceneLogic = {emptyLogic, logicOf, levelOf, pushEvent,
                    evaluateAlarms, ackEvent, evaluateRules,
                    standbyTransfer, simClock, statusOf};
if (typeof window !== 'undefined') window.sceneLogic = sceneLogic;
if (typeof globalThis !== 'undefined') globalThis.sceneLogic = sceneLogic;
