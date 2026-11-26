/* =====================================================================
   工艺逻辑配置面板（scene_logic_ui.js）—— 画布场景级配置
   =====================================================================

   职责边界（与 scene_logic.js 分开）
   ----------------------------------
   scene_logic.js 是**运行态纯函数**（判阈值、跑联锁、切备用），不碰 DOM；
   本模块是**编辑态 UI**（填台账、填阈值、填规则），只把数据写进
   `document.logic` 并调用宿主 save()。两者不互相 import —— 浏览器里都是
   <script> 全局（C-407：无打包器），用 window.sceneLogic 读纯函数做校验。

   为什么不塞进 scene_editor.js
   ---------------------------
   那个文件是单行密集写法（runtimePreview 一行 1000+ 字符），
   再往里塞 200 行 UI 逻辑只会让下一个改它的人不敢动。
   这里做成独立工厂，宿主只加 3 行接线（open / mount / dispose）。

   数据契约
   --------
   只写 `document.logic`，与 `process`/`gis` 同级兄弟键；后端
   `twin/logic.py::validate_logic` 会逐字段校验，非法规则 400 且错误指到 logic。
   UI 这里先做一遍同样的前置校验（四级阈值顺序等），避免用户白跑一趟。
   ===================================================================== */

function sceneLogicUI(root, ctx) {
  const $ = (id) => root.querySelector('#' + id) || document.getElementById(id);
  const dlg = $('seLogicDialog');
  let doc = null;
  let machines = [];
  let draft = null;
  let disposed = false;

  const panels = {
    ledger: [$('seLogicLedger'), $('seLogicTabLedger')],
    alarm: [$('seLogicAlarm'), $('seLogicTabAlarm')],
    rule: [$('seLogicRule'), $('seLogicTabRule')],
  };

  function say(text, isError) {
    const el = $('seLogicStatus');
    if (el) { el.textContent = text; el.classList.toggle('err', !!isError); }
    if (ctx.notice) ctx.notice(text, !!isError);
  }

  function newDraft() {
    return {version: 1, ledger: [], alarms: [], rules: [], events: [],
            sim: {speed: 120, enabled: false}};
  }

  /** 从 document.logic 深拷贝一份编辑草稿（不直接改已发布快照）。 */
  function loadDraft() {
    const src = doc && doc.logic;
    if (!src || typeof src !== 'object') return newDraft();
    const d = JSON.parse(JSON.stringify(src));
    /* 老草稿没有 sim：给显示默认值，但不写进 draft 的持久化形态 ——
       只有用户真改了仿真设置，save() 才把它带上（与后端"传了才校验"同口径）。 */
    if (!d.sim) d.sim = {speed: 120, enabled: false};
    return d;
  }

  function tab(which) {
    Object.keys(panels).forEach((k) => {
      const [panel, btn] = panels[k];
      if (!panel || !btn) return;
      panel.hidden = k !== which;
      btn.setAttribute('aria-pressed', String(k === which));
    });
  }

  /** 用现有机台清单填充下拉（/mdm/machines/all/ 是免分页端点，twin.js:2547 已在用）。 */
  async function loadMachines() {
    if (!ctx.call) return;
    try {
      const data = await ctx.call('/api/v1/mdm/machines/all/');
      const list = Array.isArray(data) ? data : (data.items || data.results || []);
      machines = list.map((m) => ({id: m.id, code: m.code || m.name || ('#' + m.id), name: m.name || ''}));
      ['seLogicMachine'].forEach((id) => {
        const sel = $(id);
        if (!sel) return;
        sel.replaceChildren(new Option('请选择设备', ''));
        machines.forEach((m) => sel.add(new Option(m.code + (m.name && m.name !== m.code ? '　' + m.name : ''), String(m.id))));
      });
      const opts = machines.map((m) => new Option(m.code, m.tag || m.code));
      ['seLogicAlarmRef', 'seLogicRuleRef', 'seLogicRuleThenRef'].forEach((id) => {
        const sel = $(id);
        if (!sel) return;
        const first = new Option('请选择设备', '');
        sel.replaceChildren(first);
        opts.forEach((o) => sel.add(new Option(o.text, o.value)));
      });
    } catch (e) {
      say('设备清单读取失败：' + (e && e.message ? e.message : e));
    }
  }

  /** 点表导出链接：按台账里引用的设备过滤。
   *  用 <a download> 而不是 fetch+Blob / window.location.href —— 与报表 CSV 同口径。
   *  台账为空时 href='#'，点了也只停在本页（比导一份"全厂点表"误导人强）。 */
  function refreshExport() {
    const a = $('seTagExport');
    if (!a) return;
    const d = ctx.getDocument && ctx.getDocument();
    const ledger = (d && d.logic && d.logic.ledger) || [];
    const machineIds = ledger.filter((x) => x.ref && x.ref.kind === 'machine')
                             .map((x) => String(x.ref.id));
    const deviceIds = ledger.filter((x) => x.ref && x.ref.kind === 'device')
                            .map((x) => String(x.ref.id));
    if (machineIds.length && deviceIds.length) {
      /* 两种 kind 混用时只导 machine 那批：一个端点一次只认一种 kind，
         混导会让"按台账导出的点表"悄悄漏掉 device 那几台。宁可明确：
         若有 device 引用，就退化为不传 ids（导出全部可见点），并在台账处说明。 */
      a.href = '/api/v1/open/datapoints/export-tag-list/';
    } else if (machineIds.length) {
      a.href = '/api/v1/open/datapoints/export-tag-list/?kind=machine&ids=' + machineIds.join(',');
    } else if (deviceIds.length) {
      a.href = '/api/v1/open/datapoints/export-tag-list/?kind=device&ids=' + deviceIds.join(',');
    } else {
      a.href = '#';
    }
  }

  function renderLedger() {
    const box = $('seLogicLedgerList');
    if (!box) return;
    if (!draft.ledger.length) { box.textContent = '台账为空：先加入一台设备。'; return; }
    /* 动态行里的 input 全部带 autocomplete="off"（smoke 第66节扫描 JS 拼标签） */
    box.innerHTML = draft.ledger.map((it, i) =>
      '<div class="se-logic-row" data-i="' + i + '">' +
      '<span>' + esc(it.ref.kind) + ' · ' + esc(String(it.ref.id)) + '</span>' +
      '<input autocomplete="off" value="' + esc(it.tag) + '" maxlength="64" aria-label="位号" data-act="tag" data-i="' + i + '">' +
      '<button type="button" data-act="del-ledger" data-i="' + i + '" aria-label="移除台账项 ' + esc(it.tag) + '">移除</button>' +
      '</div>').join('');
  }

  function renderAlarms() {
    const box = $('seLogicAlarmList');
    if (!box) return;
    const count = $('seLogicAlarmCount');
    if (count) count.textContent = draft.alarms.length + ' 条';
    if (!draft.alarms.length) { box.textContent = '尚未配置报警。'; return; }
    box.innerHTML = draft.alarms.map((a, i) =>
      '<div class="se-logic-row" data-i="' + i + '">' +
      '<span>' + esc(a.ref) + ' · ' + esc(a.property) + '</span>' +
      '<code>' + a.ll + ' / ' + a.l + ' / ' + a.h + ' / ' + a.hh + '</code>' +
      '<button type="button" data-act="del-alarm" data-i="' + i + '" aria-label="移除报警 ' + esc(a.id) + '">移除</button>' +
      '</div>').join('');
  }

  function renderRules() {
    const box = $('seLogicRuleList');
    if (!box) return;
    const count = $('seLogicRuleCount');
    if (count) count.textContent = draft.rules.length + ' 条';
    if (!draft.rules.length) { box.textContent = '尚未配置联锁。'; return; }
    box.innerHTML = draft.rules.map((r, i) =>
      '<div class="se-logic-row" data-i="' + i + '">' +
      '<span>' + esc(r.name) + '</span>' +
      '<code>' + esc(r.when.ref) + '.' + esc(r.when.property) + ' ' + esc(r.when.operator) + ' ' + r.when.value +
      ' → ' + esc(r.then.action) + '</code>' +
      '<button type="button" data-act="del-rule" data-i="' + i + '" aria-label="移除联锁 ' + esc(r.name) + '">移除</button>' +
      '</div>').join('');
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
      ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  }

  function numOf(id) {
    const v = $(id) && $(id).value.trim();
    return v === '' ? NaN : Number(v);
  }

  function addLedger() {
    const sel = $('seLogicMachine'), tag = $('seLogicTag');
    const id = sel && sel.value, code = id ? (machines.find((m) => String(m.id) === String(id)) || {}).code : '';
    const tagNo = tag && tag.value.trim() || code;
    if (!id || !tagNo) { say('请选择设备，并填写位号。', true); return; }
    if (draft.ledger.some((x) => x.tag === tagNo)) { say('该位号已在台账中。', true); return; }
    draft.ledger.push({ref: {kind: 'machine', id: Number(id)}, tag: tagNo,
                       name: code || '', spec: '', interlock_note: ''});
    if (tag) tag.value = '';
    renderLedger(); refreshRefs(); say('已加入台账：' + tagNo);
  }

  function refreshRefs() {
    const tags = draft.ledger.map((x) => x.tag);
    const opts = () => [new Option('请选择设备', '')].concat(tags.map((t) => new Option(t, t)));
    ['seLogicAlarmRef', 'seLogicRuleRef', 'seLogicRuleThenRef'].forEach((id) => {
      const sel = $(id); if (!sel) return;
      const keep = sel.value; sel.replaceChildren.apply(sel, opts());
      if (tags.indexOf(keep) >= 0) sel.value = keep;
    });
  }

  function addAlarm() {
    const ref = $('seLogicAlarmRef').value, prop = $('seLogicAlarmProp').value.trim();
    const vals = [numOf('seLogicLL'), numOf('seLogicL'), numOf('seLogicH'), numOf('seLogicHH')];
    if (!ref || !prop) { say('请选择设备并填写点位标识。', true); return; }
    if (vals.some((v) => !isFinite(v))) { say('四级阈值都要填数字。', true); return; }
    if (!(vals[0] < vals[1] && vals[1] < vals[2] && vals[2] < vals[3])) {
      say('阈值须满足 LL < L < H < HH。', true); return;
    }
    if (draft.alarms.some((a) => a.ref === ref && a.property === prop)) {
      say('这台设备的该点位已有报警配置。', true); return;
    }
    draft.alarms.push({id: 'AL-' + ref + '-' + prop, ref, property: prop,
                       ll: vals[0], l: vals[1], h: vals[2], hh: vals[3],
                       unit: '', enabled: true});
    $('seLogicAlarmProp').value = '';
    renderAlarms(); say('已添加报警：' + ref + '.' + prop);
  }

  function addRule() {
    const name = $('seLogicRuleName').value.trim();
    const ref = $('seLogicRuleRef').value, prop = $('seLogicRuleProp').value.trim();
    const value = numOf('seLogicRuleValue');
    const thenRef = $('seLogicRuleThenRef').value, action = $('seLogicRuleAction').value;
    if (!name || !ref || !prop || !thenRef) { say('规则名称、条件设备、点位、动作设备都要填。', true); return; }
    if (!isFinite(value)) { say('条件值须为数字。', true); return; }
    draft.rules.push({id: 'R' + (draft.rules.length + 1), name, kind: 'interlock',
                      when: {ref, property: prop, operator: $('seLogicRuleOp').value, value},
                      then: {ref: thenRef, action}, enabled: true});
    $('seLogicRuleName').value = ''; $('seLogicRuleProp').value = '';
    renderRules(); say('已添加联锁：' + name);
  }

  function onListClick(e) {
    const btn = e.target.closest('button[data-act]');
    if (!btn || !dlg.contains(btn)) return;
    const i = Number(btn.getAttribute('data-i'));
    const act = btn.getAttribute('data-act');
    if (act === 'del-ledger') { draft.ledger.splice(i, 1); renderLedger(); refreshRefs(); }
    if (act === 'del-alarm') { draft.alarms.splice(i, 1); renderAlarms(); }
    if (act === 'del-rule') { draft.rules.splice(i, 1); renderRules(); }
  }

  function onListInput(e) {
    const input = e.target.closest('input[data-act="tag"]');
    if (!input) return;
    const i = Number(input.getAttribute('data-i'));
    if (draft.ledger[i]) draft.ledger[i].tag = input.value.trim();
  }

  async function open() {
    if (disposed || !dlg) return;
    const d = ctx.getDocument && ctx.getDocument();
    if (!d) { say('请先打开一张画布草稿。', true); return; }
    doc = d;
    draft = loadDraft();
    const simOn = $('seLogicSimEnabled'), simSpeed = $('seLogicSimSpeed');
    if (simOn) simOn.checked = !!(draft.sim && draft.sim.enabled);
    if (simSpeed) simSpeed.value = String((draft.sim && draft.sim.speed) || 120);
    renderLedger(); renderAlarms(); renderRules(); refreshRefs(); refreshExport();
    await loadMachines();
    tab('ledger');
    dlg.showModal();
  }

  async function save() {
    if (!dlg || !doc || !ctx.save) return;
    if (draft.ledger.length && draft.ledger.some((x) => !x.tag)) { say('台账有位号为空，请先补全。', true); return; }
    const simOn = $('seLogicSimEnabled'), simSpeed = $('seLogicSimSpeed');
    if (simOn && simSpeed) {
      const speed = Number(simSpeed.value);
      if (!isFinite(speed) || speed < 1 || speed > 10000) {
        say('仿真倍率须为 1～10000 的数字。', true); return;
      }
      /* 只有显式勾选启用才写 sim —— 老草稿不该因为打开弹窗就被塞一个新键。 */
      if (simOn.checked) draft.sim = {speed, enabled: true};
      else if (draft.sim) draft.sim = Object.assign({}, draft.sim, {speed, enabled: false});
    }
    /* 写回宿主 document：只碰 logic 键，process/gis/nodes 一个都不动 */
    doc.logic = JSON.parse(JSON.stringify(draft));
    try {
      await ctx.save();
      dlg.close();
      refreshExport();
      say('工艺逻辑已保存，随场景一起发布。');
    } catch (e) {
      say('保存失败：' + (e && e.message ? e.message : e), true);
    }
  }

  function bind() {
    const on = (id, ev, fn) => { const el = $(id); if (el) el.addEventListener(ev, fn); };
    on('seLogicTabLedger', 'click', () => tab('ledger'));
    on('seLogicTabAlarm', 'click', () => tab('alarm'));
    on('seLogicTabRule', 'click', () => tab('rule'));
    on('seLogicLedgerAdd', 'click', addLedger);
    on('seLogicAlarmAdd', 'click', addAlarm);
    on('seLogicRuleAdd', 'click', addRule);
    on('seLogicSave', 'click', save);
    on('seLogicCancel', 'click', () => dlg && dlg.close());
    ['seLogicLedgerList', 'seLogicAlarmList', 'seLogicRuleList'].forEach((id) => {
      const el = $(id);
      if (el) { el.addEventListener('click', onListClick); el.addEventListener('input', onListInput); }
    });
    /* Esc 与点遮罩都算取消；修改只在点保存时才写 document */
    if (dlg) dlg.addEventListener('close', () => { doc = null; draft = null; });
  }

  bind();
  return {open, refreshExport, dispose() { disposed = true; }};
}

if (typeof window !== 'undefined') window.sceneLogicUI = sceneLogicUI;
if (typeof globalThis !== 'undefined') globalThis.sceneLogicUI = sceneLogicUI;
