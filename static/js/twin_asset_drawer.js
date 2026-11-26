/* ==========================================================================
   素材抽屉 —— 孪生配置页（/app/twin-config/）的浮层
   ==========================================================================
   ## 它为什么存在（比"做什么"更要紧）
   孪生配置页顶栏的「发布到大屏」有一个版本下拉，它为空时的原话是：
     "没有可发布的版本：先去模型资产里选一版、完成转换并勾选「已确认导入」，
       再回来发布"（static/js/twin_config.js:2004）
   这句是这一页**唯一的死路** —— 用户被指去另一个页面，而那个页面正是要下线的旧菜单。
   所以抽屉的首要任务不是"挂模型"，也不是"看模型好不好看"，而是：
   **把发布候选补出来** —— 现在哪些版本能发、不能发的缺哪一步、这一步怎么补。

   ## 三条硬判据（改这个文件前后都要对着看）

   1. **"缺什么"只有后端有权威说法。**
      `GET /publish-readiness/` 的 `blockers[].{code,label,fix}` 是唯一来源；
      前端**不许**自己按 `status` / `import_confirmed` / `job.status` 拼一句"缺确认导入"。
      代价很直白：猜错就是"用户去点了错的那个按钮"，而他点的正是我们指的那个。
      本文件里 code → 按钮 的映射只做**翻译**（后端说这一步 → 这一行给哪个按钮），
      对不上任何 code 的行**一个按钮都不给**，只显示后端那句 fix。
      同理，「重试」能不能点**只读后端的 `job.can_retry`**（判据是
      failed/cancelled 且 attempt_count<3，见 runtime_views.job_action）——
      前端按 status 再算一遍迟早漂成"按钮亮着、点下去 400"。
      接口没上线/挂了时降级成**只陈述事实**（状态、确认导入、job 状态均为接口原值），
      并在摘要条里明说"诊断不可用、不判断能不能发布"。

   2. **长操作必须能看出"转换服务没在跑"。**
      `twin_worker`（manage.py twin_worker）没启动时任务会永远停在"排队"，
      界面上只是转圈 —— 用户会对着不动的进度等十分钟再报"系统卡死"。
      三条阈值语义与旧工作台一致（不发明新数字）：
        · 后端 `job.stale`：排队 > 120s 置真（twin/runtime_views.py:100 QUEUE_STALE_SECONDS）
        · 前端 STALL_MS=3000：3 秒无进展 → 只说"没有进展"，**不下结论**
        · 前端 GIVE_UP_MS=20000：20 秒未结束 → 停自动刷新并说清"点刷新继续看"
      为什么"没进展"不等于"服务没跑"：转换本身可能几分钟（SKP 的
      TWIN_SKP_TIMEOUT_SEC 默认 1800）。只有后端那条 120s 判据才敢下结论。

   3. **删资产后抽屉必须自愈。**
      本页没有删除入口，但旧页/另一个标签页可以删。旧工作台靠
      `scene_editor.js:390` 派发 `twinassetdeleted` 复位 —— 新页没有派发者，
      所以这里自己监听（跨标签页兜底用 visibilitychange + 30s 新鲜度），
      且**每次打开都无条件重拉**：一份过期的资产列表，比慢 200ms 糟得多。

   ## 不做什么（明确留白，并指路）
   组件级数据绑定、批量配置、设备布局、三维预览、用画布生成模型 —— 都仍在旧「模型资产」页。
   它们要求"三维视口 + 模型层级树 + 射线拾取"三者同屏协作，而本页中画布是 2D 正交矩形，
   没有这个底座。做半截比不做更糟：用户会以为功能只剩一半。→ 底部 `#tcDwRef` 常驻指路。

   ## 为什么抽屉是**非模态**、且没有遮罩
   见 static/css/twin_config.css 里 `.tc-dw` 那段。简短版：全屏遮罩会把画布的
   pointerdown 全吃掉，表现成"点了没反应"，而这类故障最难归因。
   关法三条：Esc / 「关闭」按钮 / 点抽屉以外的**非画布**区域（点画布不关）。
   ========================================================================== */
import { call, esc } from './runtime_client.js';

/* 三条阈值：两个沿用旧工作台的实测语义（twin_workbench.js:244-245），
   120s 那条是后端算好的 job.stale（runtime_views.py:100），这里只读不算。 */
const STALL_MS = 3000;
const GIVE_UP_MS = 20000;
const POLL_MS = 2500;
const LIST_POLL_MS = 4000;
const FRESH_MS = 30000;
const DEFAULT_W = 720;      /* 与模型资产抽屉默认宽一致（app.js:6540 双击复位值） */

const A = '/api/v1/twin';

const JOB_TEXT = {
  queued: '排队中', running: '转换中', succeeded: '转换成功',
  failed: '转换失败', cancelled: '已取消',
};
const VER_TEXT = {
  draft: '草稿', transcoding: '转码中', pending_review: '待审',
  published: '已发布', deprecated: '已弃用',
};

let els = null;
const state = {
  open: false,
  loading: false,
  reloadQueued: false,
  loadedAt: 0,
  mode: '',              /* 'ready' = 有诊断接口；'fallback' = 只陈述事实 */
  readiness: null,
  items: [],
  assets: [],
  expanded: {},
  onlyBlocked: true,
  showDrafts: false,
  notice: null,
  pending: {},
  track: null,
  caps: null,
  pollTimer: null,
  listPollTimer: null,
  lastFocus: null,
  reqSeq: 0,
  diagnoseError: '',
};

/* ------------------------------------------------------------------ 工具 */

function $(id) { return document.getElementById(id); }

function nowMs() { return Date.now(); }

function num(v) {
  if (v === null || v === undefined || v === '') return '—';
  const n = Number(v);
  if (!isFinite(n)) return esc(String(v));
  return n.toLocaleString('zh-CN');
}

function setNotice(kind, text) {
  state.notice = text ? { kind: kind || 'info', text: text } : null;
  renderNotice();
}

function renderNotice() {
  const el = els.notice;
  if (!el) return;
  const n = state.notice;
  if (!n) { el.hidden = true; el.textContent = ''; el.className = 'tc-dw-note'; return; }
  el.hidden = false;
  el.className = 'tc-dw-note k-' + n.kind;
  el.textContent = n.text;
}

/** 后端 message 是用户唯一能照着处置的那句话 —— 原样显示，不翻译
 *  （同 twin_config.js::detailOf；call() 已把 detail/message 取出来）。 */
function errText(error) {
  return (error && error.message) ? error.message : String(error);
}

/* --------------------------------------------------------------- 打开/关闭 */

function isOpen() { return !!state.open; }

function open(trigger) {
  if (state.open) return;
  state.open = true;
  state.notice = null;
  state.lastFocus = trigger || els.trigger || null;
  els.root.setAttribute('data-open', '1');
  els.root.setAttribute('aria-hidden', 'false');
  if (els.trigger) {
    els.trigger.setAttribute('aria-expanded', 'true');
    els.trigger.textContent = '关闭素材抽屉';
  }
  /* 焦点进抽屉：放「关闭」而不是第一个可聚焦元素 —— 非模态抽屉里 Tab 会继续
     往页面里走，落在关闭上能做到"进来第一步就能退出"。下一帧再聚焦，因为
     visibility:hidden 的元素不可聚焦。 */
  requestAnimationFrame(function () {
    if (els.close && typeof els.close.focus === 'function') els.close.focus();
  });
  load({ reason: 'open' });
}

function close(reason) {
  if (!state.open) return;
  state.open = false;
  state.pending = {};
  stopPoll();
  stopTrackPoll();
  if (els.trigger) {
    els.trigger.setAttribute('aria-expanded', 'false');
    els.trigger.textContent = '素材抽屉';
  }
  /* **先回焦，再隐藏**：反过来 Chrome 会报"aria-hidden 元素内有焦点"，
     而且读屏在那瞬间会把焦点丢给 body。 */
  const back = state.lastFocus;
  state.lastFocus = null;
  if (back && back.isConnected && typeof back.focus === 'function') back.focus();
  els.root.setAttribute('data-open', '0');
  els.root.setAttribute('aria-hidden', 'true');
  if (reason === 'outside') setNotice('info', '已关闭（点抽屉以外的区域）。Esc 或顶栏「素材抽屉」也能开合。');
}

function toggle() { isOpen() ? close('toggle') : open(els.trigger); }

/* ------------------------------------------------------------- 尺寸（grip） */

function applyWidth(w) {
  const max = Math.max(400, Math.round(innerWidth * 0.95));
  const width = Math.max(Math.min(400, max), Math.min(max, Math.round(w)));
  els.root.style.setProperty('--tc-drawer-width', width + 'px');
  if (els.grip) els.grip.setAttribute('aria-valuenow', String(width));
  try { localStorage.setItem('mesTwinDrawerWidth', String(width)); } catch (e) { /* 隐私模式忽略 */ }
  return width;
}

function initGrip() {
  const grip = els.grip;
  if (!grip) return;
  try {
    const saved = Number(localStorage.getItem('mesTwinDrawerWidth'));
    if (saved > 0) applyWidth(saved);
  } catch (e) { /* 无 localStorage 也能用默认宽 */ }
  let drag = null;
  grip.addEventListener('pointerdown', function (e) {
    if (e.button !== 0) return;
    e.preventDefault();
    drag = { x: e.clientX, w: els.root.getBoundingClientRect().width };
    grip.setPointerCapture(e.pointerId);
  });
  grip.addEventListener('pointermove', function (e) {
    if (!drag) return;
    applyWidth(drag.w + (drag.x - e.clientX));
  });
  grip.addEventListener('pointerup', function () { drag = null; });
  grip.addEventListener('pointercancel', function () { drag = null; });
  grip.addEventListener('dblclick', function () { applyWidth(DEFAULT_W); });
  /* 键盘可达：role=separator + tabindex=0，方向键 ±40（与资产抽屉同语义） */
  grip.addEventListener('keydown', function (e) {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    applyWidth(els.root.getBoundingClientRect().width + (e.key === 'ArrowLeft' ? 40 : -40));
  });
}

/* ------------------------------------------------------------------ 数据层 */

/** 当前发布目标：顶栏那个 select 是唯一事实源（不另存一份）。 */
function target() {
  const sel = $('tcPubTarget');
  return (sel && sel.value) ? sel.value : 'warehouse';
}

function targetLabel() {
  const sel = $('tcPubTarget');
  if (sel && sel.selectedOptions && sel.selectedOptions[0]) return sel.selectedOptions[0].textContent.trim();
  return target();
}

async function fetchAssets() {
  /* 默认**不带** include_pending=1：库里 153 个资产有 87 个是 is_staging 草稿（57%），
     照抄旧工作台那行（twin_workbench.js:331）会让第一屏过半是废弃草稿。
     「显示草稿」开关才带 —— 那是显式选择，不是默认。 */
  const data = await call(A + '/assets/?page_size=200' + (state.showDrafts ? '&include_pending=1' : ''));
  const rows = ((data && data.items) || []).filter(function (a) {
    return state.showDrafts ? true : !a.is_staging;
  });
  /* 组件库模型（LIB-*）排最后：**只调顺序，不做过滤** —— 后端在大屏候选里
     本来就排除它们（runtime_views.py:133 `exclude(asset__code__startswith='LIB-KENNEY-')`），
     但在"只陈述事实"的降级列表里，把它们整批藏起来等于前端偷偷加了条后端规则。
     排序则既不改信息量，又不让 49 个组件库模型压在真实画布资产前面。 */
  return rows.sort(function (a, b) {
    const la = String(a.code || '').indexOf('LIB-') === 0 ? 1 : 0;
    const lb = String(b.code || '').indexOf('LIB-') === 0 ? 1 : 0;
    return la - lb || String(a.code || '').localeCompare(String(b.code || ''));
  });
}

async function fetchVersions(assetId) {
  const data = await call(A + '/assets/' + assetId + '/versions/');
  return (data && data.items) || [];
}

async function load(opts) {
  if (!isOpen()) return;
  if (state.loading) { state.reloadQueued = true; return; }
  state.loading = true;
  const seq = ++state.reqSeq;
  const keepFocus = activeKey();
  setBusy(true);
  try {
    try {
      state.readiness = await fetchReadiness();
      if (seq !== state.reqSeq) return;
      state.mode = 'ready';
      state.items = (state.readiness && state.readiness.items) || [];
      state.assets = [];
      state.expanded = {};
      state.diagnoseError = '';
    } catch (error) {
      if (seq !== state.reqSeq) return;
      /* 诊断接口不可用 ≠ 系统坏了。降级必须把"为什么不可用"说出来，
         而不是偷偷拿事实字段伪装成诊断结论。 */
      state.diagnoseError = errText(error);
      state.assets = await fetchAssets();
      if (seq !== state.reqSeq) return;
      state.mode = 'fallback';
      state.readiness = null;
      state.items = [];
    }
    state.loadedAt = nowMs();
    if (opts && opts.reason === 'open') state.notice = null;
    render();
    scheduleListPoll();
  } catch (error) {
    /* 连资产列表都拿不到：把原因写在摘要条上，不能让界面停在"正在读取…" */
    setNotice('err', '读取失败：' + errText(error));
    if (els.sum) { els.sum.className = 'tc-dw-sum k-err'; els.sum.textContent = '读取失败：' + errText(error); }
  } finally {
    state.loading = false;
    setBusy(false);
    if (state.reloadQueued) { state.reloadQueued = false; load({ reason: 'queued' }); }
  }
  if (keepFocus) restoreFocus(keepFocus);
}

async function fetchReadiness() {
  /* 这里不用 runtime_client.js 的 call()：它对"非 JSON 响应"统一报
     "接口未返回有效 JSON，请检查登录状态"，而诊断接口没上线时 Django 回的是
     404 HTML —— 那句话会把"接口还没做"误导成"登录掉了"，正是最难查的一类误报。
     所以自己判状态码，让降级理由说人话。（GET 不需要 CSRF，所以不必复用 call。） */
  const url = A + '/publish-readiness/?target=' + encodeURIComponent(target());
  const res = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
  if (res.status === 404) throw new Error('接口还没有上线（HTTP 404）');
  if (!res.ok) throw new Error('HTTP ' + res.status);
  const body = await res.json();
  return body.data !== undefined ? body.data : body;
}

function setBusy(busy) {
  if (els.reload) {
    els.reload.disabled = busy;
    els.reload.textContent = busy ? '读取中…' : '刷新';
  }
}

/* --------------------------------------------------------------- 轮询控制 */

function stopPoll() {
  if (state.listPollTimer) { clearTimeout(state.listPollTimer); state.listPollTimer = null; }
}
function stopTrackPoll() {
  if (state.pollTimer) { clearTimeout(state.pollTimer); state.pollTimer = null; }
}

/** 列表里有在飞任务（排队/转换中）才隔 4 秒重拉。
 *  不做常驻定时器：这一页的主工作是画布，没有在飞任务时刷新毫无意义，
 *  只会让数字一直跳（动效要有节制）。 */
function scheduleListPoll() {
  stopPoll();
  if (!isOpen() || !hasInFlight()) return;
  state.listPollTimer = setTimeout(function () { load({ reason: 'poll' }); }, LIST_POLL_MS);
}

function flattenVersions() {
  const out = [];
  Object.keys(state.expanded).forEach(function (k) {
    (state.expanded[k] || []).forEach(function (v) { out.push(v); });
  });
  return out;
}

function hasInFlight() {
  if (state.track) return true;
  const rows = state.mode === 'ready' ? state.items : flattenVersions();
  return rows.some(function (v) {
    const s = jobStatus(v);
    return s === 'queued' || s === 'running';
  });
}

function jobOf(v) { return (v && v.job) || null; }
function jobStatus(v) { const j = jobOf(v); return (j && j.status) || ''; }
function jobId(v) { const j = jobOf(v); return (j && j.id) ? j.id : null; }
/* 诊断接口对"该资产一版都没传"会给 version_id: null（readiness_views.py::_ready_item
   的 no_version 分支）—— 这种行也能显示，只是没有版本号可秀。 */
function versionIdOf(v) {
  if (v && v.version_id !== undefined) return v.version_id || null;
  return (v && v.id) || null;
}
function assetIdOf(v) { return (v && v.asset_id) || null; }

/* ------------------------------------------------------------------ 渲染 */

function activeKey() {
  const el = document.activeElement;
  return (el && el.getAttribute) ? el.getAttribute('data-key') : null;
}

function restoreFocus(key) {
  if (!key) return;
  const next = els.root.querySelector('[data-key="' + String(key).replace(/"/g, '') + '"]');
  if (next && typeof next.focus === 'function') next.focus();
}

function rowsForRender() {
  if (state.mode !== 'ready') return state.assets;
  if (!state.onlyBlocked) return state.items;
  return state.items.filter(function (r) { return !r.ready; });
}

function render() {
  if (!isOpen()) return;
  renderSub();
  renderSum();
  renderRows();
  renderTrack();
  renderRef();
  renderNotice();
}

function renderSub() {
  if (!els.sub) return;
  els.sub.textContent = state.mode === 'ready'
    ? ('发布候选 · ' + targetLabel())
    : ('模型版本（诊断不可用） · ' + targetLabel());
}

function renderSum() {
  const el = els.sum;
  if (!el) return;
  if (state.mode === 'ready') {
    const d = state.readiness || {};
    const items = state.items || [];
    const ready = items.filter(function (i) { return i.ready; }).length;
    const blocked = items.length - ready;
    /* ready_count 用后端那个数（统计范围可能比本清单更宽），两个数不一样时说清，
       否则用户会算不通"说 3 个能发，表里只看得到 1 个"。 */
    const declared = (typeof d.ready_count === 'number') ? d.ready_count : ready;
    /* options_count = 顶栏那下拉里到底有几条。它 ≥ ready_count：同一资产有两个都能发的
       版本时下拉两条都列，而诊断按"每资产一版"只报最新那条（readiness_views.py 判据 2）。
       把两个数都摆出来，用户才不会问"诊断说 1 个，下拉里怎么 2 条"。 */
    const opts = (typeof d.options_count === 'number') ? d.options_count : null;
    el.className = 'tc-dw-sum ' + (blocked ? 'k-warn' : 'k-ok');
    el.innerHTML =
      '<span>「' + esc(targetLabel()) + '」可发布 <b>' + num(declared) + '</b> 个</span>'
      + (opts !== null ? '<span>下拉里 <b>' + num(opts) + '</b> 条</span>' : '')
      + '<span>缺步骤 <b>' + num(blocked) + '</b> 个</span>'
      + '<span>资产 <b>' + num(items.length) + '</b> 个</span>'
      + (declared !== ready
        ? '<span class="tc-dw-note" style="margin:0">（本清单内可见 ' + num(ready) + ' 个）</span>' : '')
      /* 后端那句 note 是**口径说明**（每资产只列一版、options_count ≥ ready_count 为什么），
         对第一次看的人有用，但常驻会把摘要条压成 4 行、把表挤下去。
         折进 <details>：默认收起，需要时点开 —— 摘要是"一眼扫过"的位置。 */
      + (d.note ? '<details class="tc-dw-why"><summary>口径说明</summary>' + esc(d.note) + '</details>' : '');
    if (els.blockHd) els.blockHd.textContent = '待补充信息';
    return;
  }
  /* 降级：只陈述事实，不给结论 */
  const staging = state.showDrafts ? state.assets.filter(function (a) { return a.is_staging; }).length : 0;
  /* 停用（归档）数：这是**事实字段**（serializer 的 is_active），不是判断。
     它必须出现在摘要里 —— 因为后端的大屏候选按 is_active=True 过滤
     （runtime_views.py:130），一个已归档的资产无论转换多成功都不会出现在发布下拉里。
     不把这个数摆出来，用户会以为是抽屉没算对。 */
  const inactive = state.assets.filter(function (a) { return a.is_active === false; }).length;
  el.className = 'tc-dw-sum k-err';
  el.innerHTML =
    '<span><strong>诊断接口不可用</strong>：本列表只陈述事实，不判断能不能发布</span>'
    + '<span>资产 <b>' + num(state.assets.length) + '</b> 个</span>'
    + (staging ? '<span>其中草稿 <b>' + num(staging) + '</b> 个</span>' : '')
    + (inactive ? '<span>其中<strong>已停用（归档）' + num(inactive) + '</strong> 个 —— 停用的资产不进大屏候选</span>' : '')
    + (state.diagnoseError
      ? '<span class="tc-dw-note" style="margin:0">原因：' + esc(state.diagnoseError) + '</span>' : '');
  if (els.blockHd) els.blockHd.textContent = '缺什么（诊断不可用，以下为事实字段）';
}

function statusClass(v) {
  if (state.mode === 'ready') return v.ready ? 'k-ok' : 'k-warn';
  if (v.status === 'published') return 'k-ok';
  if (v.status === 'pending_review') return 'k-warn';
  const js = jobStatus(v);
  if (js === 'failed' || js === 'cancelled') return 'k-err';
  return '';
}

function stateCell(v) {
  if (state.mode === 'ready' && !versionIdOf(v)) {
    return '<span class="tc-dw-tag k-warn">无版本</span>';
  }
  const label = v.status_label || (state.mode === 'ready'
    ? (v.ready ? '可发布' : '缺步骤')
    : (VER_TEXT[v.status] || v.status || '—'));
  const js = jobStatus(v);
  const job = jobOf(v);
  /* 「第 N 次」：重试上限是 3（后端 MAX_JOB_ATTEMPTS），把次数摆出来，
     用户才知道"还能不能再点一次重试"。第 1 次不显示（噪音）。 */
  const attempt = (job && job.attempt_count > 1)
    ? '<span class="tc-dw-tri">第 ' + job.attempt_count + ' 次</span>' : '';
  return '<span class="tc-dw-tag ' + statusClass(v) + '">' + esc(label) + '</span>'
    + (js ? '<span class="tc-dw-tri">' + esc(JOB_TEXT[js] || js) + '</span>' : '')
    + attempt;
}

/** 阻塞项列表：label / fix 全部原样取自后端。 */
function blockerCell(v) {
  if (state.mode === 'ready') {
    const list = v.blockers || [];
    /* note：后端在"这一版不是最新版"时给的说明（is_newest=false），
       例如"更新的版本 v4 过不了检查；这里列的是能发的 v3"。
       不显示它，用户会以为自己的新版本丢了。 */
    const note = v.note ? '<span class="tc-dw-tri">' + esc(v.note) + '</span>' : '';
    if (v.ready || !list.length) return '<span class="tc-dw-ok">可以发布</span>' + note;
    return note + '<ul class="tc-dw-blk">' + list.map(function (b) {
      return '<li><span class="lb">' + esc(b.label || b.code || '缺步骤') + '</span>'
        + (b.fix ? '<span class="fix">' + esc(b.fix) + '</span>' : '') + '</li>';
    }).join('') + '</ul>';
  }
  /* 降级模式这里**不写任何"缺什么"**，只把三个事实字段并排列出来 */
  const facts = ['版本状态：' + (VER_TEXT[v.status] || v.status || '—'),
                 '确认导入：' + (v.import_confirmed ? '已确认' : '未确认')];
  const j = jobOf(v);
  facts.push('转换：' + (j ? (JOB_TEXT[j.status] || j.status) : '无任务'));
  if (j && j.error_message) facts.push('原因：' + j.error_message);
  if (j && j.stale) facts.push('⚠ 排队超过 2 分钟没人认领（转换服务未运行）');
  return '<span class="tc-dw-tri">' + esc(facts.join(' · ')) + '</span>';
}

/** 由 blocker code 反查该给哪个按钮。
 *  只做 code → 动作的**翻译**，不做"字段 → 缺什么"的推断：code 来自后端。
 *  对不上任何 code 的行一个按钮都不给 —— 宁可让用户读 fix 那句话，
 *  也不能让他点一个我们自己编出来的按钮。 */
function actionCodes(v) {
  if (state.mode !== 'ready') return fallbackActions(v);
  const codes = (v.blockers || []).map(function (b) { return String(b.code || ''); });
  const out = [];
  codes.forEach(function (c) {
    if (/confirm|import/i.test(c)) { if (out.indexOf('confirm') < 0) out.push('confirm'); }
    else if (/publish|release/i.test(c)) { if (out.indexOf('publish') < 0) out.push('publish'); }
    else if (/job|transcod|convert|worker|queue|timeout/i.test(c)) { if (out.indexOf('job') < 0) out.push('job'); }
  });
  return out;
}

/** 降级模式的按钮集：只按**接口原值**决定，按钮文案就是动作名，
 *  不附带任何"你缺的是 X"的判断。点错了后端回 400/409，message 原样上屏。 */
function fallbackActions(v) {
  const out = [];
  const js = jobStatus(v);
  if (!v.import_confirmed && v.status === 'pending_review' && js === 'succeeded') out.push('confirm');
  if (v.import_confirmed && v.status === 'pending_review' && js === 'succeeded') out.push('publish');
  if (js === 'failed' || js === 'cancelled' || js === 'queued') out.push('job');
  return out;
}

function btn(act, v, text, primary, opts) {
  const o = opts || {};
  const vid = versionIdOf(v);
  const key = act + ':' + vid;
  const busy = !!state.pending[key];
  const dis = busy || !!o.disabled;
  return '<button type="button" class="tc-btn tc-btn-xs' + (primary ? ' tc-act-primary' : '') + '"'
    + ' data-act="' + act + '" data-vid="' + esc(String(vid || '')) + '"'
    + ' data-jid="' + esc(String(o.jid || jobId(v) || '')) + '"'
    + ' data-key="' + esc(key) + '"'
    + (dis ? ' disabled' : '')
    + (o.title ? ' title="' + esc(o.title) + '"' : '')
    + '>' + esc(busy ? (text + '中…') : text) + '</button>';
}

function actionCell(v) {
  const acts = actionCodes(v);
  const out = [];
  const hasConfirm = acts.indexOf('confirm') >= 0;
  if (hasConfirm) out.push(btn('confirm-import', v, '确认导入', true));
  if (acts.indexOf('publish') >= 0) {
    /* **先确认导入，才能审核发布** —— 这不是前端加的规矩，是服务端的顺序：
       `import_service.py:568` 的第一道闸就是 `if not version.import_confirmed: raise`。
       后端把这两条 blocker 同时列出来时（staging 资产就是这样），若两个按钮都可点，
       用户按顺序点反了一定吃 400 —— 而那正是判据 1 要避免的"点错按钮"。
       所以这里把它禁用并把 reasons 写在 title 上：禁用是因为上一条还没做，
       而且禁用理由是**后端自己的 blocker**，不是我猜的。 */
    out.push(btn('publish', v, '审核发布', !hasConfirm, hasConfirm
      ? { disabled: true, title: '先完成上一条：未确认导入（服务端要求先确认导入才能审核发布）' }
      : null));
  }
  if (acts.indexOf('job') >= 0) {
    /* ⚠ 判据：**只用后端给的 `job.can_retry`**，不许按 status 自己算。
       后端的判据是「failed/cancelled 且 attempt_count < 3」（runtime_views.job_action），
       前端再算一遍迟早漂成"按钮亮着、点下去 400"—— 而那种错不会报错，
       只会让用户以为系统坏了（be-readiness 的 BlockerCodeContractTest 就是为此而加：
       它拿真的 POST /jobs/<id>/retry/ 对拍 6 种情形）。
       `job` 为 null = 这一版没有任务（或资产没有版本）。 */
    const job = jobOf(v);
    if (!job) {
      out.push('<span class="tc-dw-tri">没有任务可操作</span>');
    } else if (job.can_retry === true) {
      out.push(btn('retry', v, '重试', acts.length === 1));
    } else if (job.status === 'queued') {
      /* 「取消」没有 can_cancel 这种标志位，但后端只允许 queued（单状态判断，
         不是多条件推算）；与 job_action 的 `if job.status != 'queued': raise` 一字对应。 */
      out.push(btn('cancel', v, '取消', false));
    } else if (job.status === 'running') {
      out.push('<span class="tc-dw-tri">转换中…</span>');
    } else {
      /* failed/cancelled 但 can_retry=false ⇒ 已达重试上限。
         这是**结论**，来自后端那个布尔；不要在这里自己数列数。 */
      out.push('<span class="tc-dw-tri">已达重试上限</span>');
    }
  }
  /* 源文件：只用后端给的键（version_row.source_url），没有就不显示 */
  if (v.source_url) {
    out.push('<a class="tc-btn tc-btn-xs" href="' + esc(v.source_url) + '" title="下载源文件">源文件</a>');
  }
  if (!out.length) {
    out.push(v.ready
      ? '<span class="tc-dw-tri">已可发：用顶栏「发布到大屏」</span>'
      : '<span class="tc-dw-tri">无可用操作</span>');
  }
  return '<div class="tc-dw-act">' + out.join('') + '</div>';
}

function renderRows() {
  const tb = els.rows;
  if (!tb) return;
  const rows = rowsForRender();
  if (state.mode === 'ready') {
    tb.innerHTML = rows.map(function (v) {
      return '<tr data-testid="tc-dw-row" data-vid="' + esc(String(versionIdOf(v))) + '">'
        + '<td><span class="tc-dw-asset">' + esc(v.asset_name || v.asset_code || ('资产 #' + (v.asset_id || '?'))) + '</span>'
        + (v.asset_code ? '<span class="tc-dw-code" title="' + esc(v.asset_code) + '">' + esc(v.asset_code) + '</span>' : '')
        + '</td>'
        + '<td class="tc-dw-ver">' + esc(v.version_no || '—') + '</td>'
        + '<td>' + stateCell(v) + '</td>'
        + '<td>' + blockerCell(v) + '</td>'
        + '<td>' + actionCell(v) + '</td>'
        + '</tr>';
    }).join('');
  } else {
    tb.innerHTML = rows.map(function (a) {
      const versions = state.expanded[a.id];
      const open = !!versions;
      return '<tr data-testid="tc-dw-asset-row" data-aid="' + esc(String(a.id)) + '">'
        + '<td><span class="tc-dw-asset">' + esc(a.name || a.code || ('#' + a.id)) + '</span>'
        + '<span class="tc-dw-code" title="' + esc(a.code || '') + '">' + esc(a.code || '') + '</span>'
        + (a.is_active === false ? '<span class="tc-dw-tag k-err">已停用</span>' : '')
        + '</td>'
        + '<td class="tc-dw-ver">' + esc(a.latest_version || '—') + '</td>'
        + '<td><span class="tc-dw-tag">' + esc(a.status_label || VER_TEXT[a.status] || a.status || '—') + '</span>'
        + '<span class="tc-dw-tri">' + num(a.version_count) + ' 版 · ' + num(a.triangle_count) + ' 面</span></td>'
        + '<td><span class="tc-dw-tri">诊断不可用：展开看版本原值</span></td>'
        + '<td><div class="tc-dw-act"><button type="button" class="tc-btn tc-btn-xs"'
        + ' data-act="expand" data-aid="' + esc(String(a.id)) + '"'
        + ' data-key="expand:' + esc(String(a.id)) + '" aria-expanded="' + (open ? 'true' : 'false') + '">'
        + (open ? '收起版本' : '展开版本') + '</button></div></td>'
        + '</tr>'
        + (open ? versions.map(function (v) {
          return '<tr data-testid="tc-dw-version-row">'
            + '<td><span class="tc-dw-code">└ 版本</span></td>'
            + '<td class="tc-dw-ver">' + esc(v.version_no || ('#' + v.id)) + '</td>'
            + '<td>' + stateCell(v) + '</td>'
            + '<td>' + blockerCell(v) + '</td>'
            + '<td>' + actionCell(v) + '</td>'
            + '</tr>';
        }).join('') : '');
    }).join('');
  }
  const empty = els.empty;
  if (!empty) return;
  const total = state.mode === 'ready' ? state.items.length : state.assets.length;
  if (rows.length) { empty.hidden = true; empty.textContent = ''; return; }
  empty.hidden = false;
  empty.textContent = total
    ? ('当前筛选下没有行：' + total + ' 条里都标为可发布。取消「只看缺步骤」可以看全。')
    : (state.mode === 'ready'
      ? '后端没有返回任何发布候选。刚上传过模型的话，等转换完成后点「刷新」。'
      : '没有任何资产。展开下面的「上传新模型」传第一份。');
}

function renderTrack() {
  const el = els.track;
  if (!el) return;
  const t = state.track;
  if (!t) { el.hidden = true; el.textContent = ''; el.className = 'tc-dw-track'; return; }
  el.hidden = false;
  const since = nowMs() - t.since;
  const silent = nowMs() - (t.lastChange || t.since);
  const job = t.job;
  const js = (job && job.status) || t.status || 'queued';
  const done = (js === 'succeeded' || js === 'failed' || js === 'cancelled');
  let kind = js === 'succeeded' ? 'k-ok' : ((js === 'failed' || js === 'cancelled') ? 'k-err' : 'k-warn');
  const head = ['刚上传：' + t.name + ' · ' + t.versionNo + ' · ' + (JOB_TEXT[js] || js)
    + (job && typeof job.in_triangles === 'number'
      ? '（' + num(job.in_triangles) + ' → ' + num(job.out_triangles || 0) + ' 面）' : '')
    + ' · 已等 ' + (since / 1000).toFixed(1) + 's'];
  const notes = [];
  /* 判据 2 的三档：只有"排队超 120s"是**结论**（后端算的），其余是提示。 */
  if (job && job.stale) {
    kind = 'k-err';
    notes.push('排队超过 2 分钟仍无进展，转换服务可能未启动。请联系系统管理员处理后点「刷新」。');
  } else if (!done && silent > STALL_MS) {
    notes.push('已 ' + (silent / 1000).toFixed(0) + ' 秒没有进展。转换本身可能要几分钟（大装配），'
      + '只有"排队超 2 分钟"才说明服务没跑 —— 现在还不能下这个结论。');
  }
  if (!done && since > GIVE_UP_MS) {
    notes.push('已自动刷新 ' + (GIVE_UP_MS / 1000) + ' 秒仍未结束，停止自动刷新（避免一直打接口）。'
      + '点右上「刷新」继续看，或关掉抽屉 —— 转换在后台继续，回来再看即可。');
  }
  if (js === 'succeeded') notes.push('转换完成。若表里出现「未确认导入」，点该行的「确认导入」。');
  if (js === 'failed' || js === 'cancelled') {
    notes.push(job && job.error_message ? ('失败原因：' + job.error_message) : '任务结束但没拿到失败原因，展开版本表看原值。');
    if (job && job.stale_hint) notes.push(job.stale_hint);
  }
  /* 重试/取消放在跟踪条上：这一条的任务 id 一定在手里（上传响应给的），
     而诊断清单里的行不一定带 job 详情 —— 那几行按 fix 那句话办。 */
  const acts = [];
  if (job && (js === 'failed' || js === 'cancelled') && job.id) {
    acts.push(btn('retry', { id: t.versionId, job: job }, '重试', false, { jid: job.id }));
  }
  if (job && js === 'queued' && job.id) {
    acts.push(btn('cancel', { id: t.versionId, job: job }, '取消', false, { jid: job.id }));
  }
  if (js === 'succeeded') {
    acts.push('<button type="button" class="tc-btn tc-btn-xs" data-act="track-clear" data-key="track-clear">收起这条</button>');
  }
  el.className = 'tc-dw-track ' + kind;
  el.innerHTML = '<div>' + esc(head[0]) + '</div>'
    + (acts.length ? '<div class="tc-dw-act" style="margin-top:6px">' + acts.join('') + '</div>' : '')
    + notes.map(function (s) { return '<span class="tech">' + esc(s) + '</span>'; }).join('');
}

function renderRef() {
  const el = els.ref;
  if (!el) return;
  el.textContent = '编辑三维模型、组件绑定或设备布局，请使用上方的「编辑模型和画布」。';
}

/* ------------------------------------------------------------------ 动作 */

/** 防连点：项目的既有铁律（发布是 append-only 写动作，连点会写两条流水，
 *  见 twin_config.js::publishToScreen 的注释）。 */
function withPending(key, fn) {
  if (state.pending[key]) return;
  state.pending[key] = true;
  renderRows();
  Promise.resolve()
    .then(fn)
    .then(function (msg) { if (msg) setNotice('ok', msg); })
    .catch(function (error) { setNotice('err', errText(error)); })
    .then(function () {
      delete state.pending[key];
      if (isOpen()) load({ reason: 'action' });
    });
}

async function doJob(v, act) {
  let jid = jobId(v);
  if (!jid) {
    /* 诊断清单不保证带任务详情：需要时按版本反查一次，别自己编一个 id。
       反查只发生在用户点击的那一刻，不会在列表渲染时打 N 个请求。 */
    const aid = assetIdOf(v);
    const vid = versionIdOf(v);
    if (!aid) throw new Error('这一行没有资产信息，无法定位任务；请到「模型资产」页处理。');
    const versions = await fetchVersions(aid);
    const mine = versions.filter(function (x) { return String(x.id) === String(vid); })[0];
    jid = mine && jobId(mine);
  }
  if (!jid) throw new Error('这一版没有可操作的任务（可能已结束）。点「刷新」看最新状态。');
  return call(A + '/jobs/' + jid + '/' + act + '/', 'POST', {});
}

/* 顶栏「发布到大屏」的下拉必须跟着刷新 —— 否则抽屉刚说"可以发布了"，
   顶栏还停在旧清单，用户会以为没生效。
   为什么用事件而不是直接调 twin_config.js 的函数：那份脚本是 IIFE，没有导出；
   事件是两套代码之间唯一不需要互相依赖的接口（监听端见 twin_config.js）。 */
function afterPublishChanged() {
  try {
    window.dispatchEvent(new CustomEvent('tc:publish-options-changed', { detail: { from: 'drawer' } }));
  } catch (e) { /* 极老浏览器不支持构造器时忽略：用户手动点「刷新」也能恢复 */ }
}

function onClick(ev) {
  const t = ev.target;
  if (!t || !t.closest) return;
  const b = t.closest('[data-act]');
  if (!b) return;
  const act = b.getAttribute('data-act');
  const vid = Number(b.getAttribute('data-vid') || 0);
  const jid = Number(b.getAttribute('data-jid') || 0);
  const aid = Number(b.getAttribute('data-aid') || 0);
  /* 从当前渲染数据里找出这一行（拿它的 job 详情，别再用 DOM 反推） */
  function rowByVersion() {
    const pool = state.mode === 'ready' ? state.items
      : [].concat(state.assets, flattenVersions());
    return pool.filter(function (x) { return String(versionIdOf(x)) === String(vid); })[0] || { id: vid };
  }
  if (act === 'confirm-import') {
    withPending('confirm:' + vid, function () {
      return call(A + '/versions/' + vid + '/confirm-import/', 'POST', {}).then(function () {
        return '已确认导入。若表里随后出现「未发布」，点该行的「审核发布」。';
      });
    });
  } else if (act === 'publish') {
    withPending('publish:' + vid, function () {
      return call(A + '/versions/' + vid + '/publish/', 'POST', {}).then(function () {
        afterPublishChanged();
        return '已审核发布。顶栏「发布到大屏」的下拉已刷新，现在可以把它发到' + targetLabel() + '。';
      });
    });
  } else if (act === 'retry' || act === 'cancel') {
    const row = rowByVersion();
    if (jid) row.job = row.job || { id: jid };
    withPending(act + ':' + vid, function () {
      return doJob(row, act).then(function () {
        return act === 'retry' ? '已重新排队，转换在后台继续（最多 3 次）。' : '已取消排队中的任务。';
      });
    });
  } else if (act === 'expand') {
    toggleExpand(aid);
  } else if (act === 'track-clear') {
    state.track = null;
    stopTrackPoll();
    renderTrack();
  }
}

async function toggleExpand(aid) {
  if (!aid) return;
  if (state.expanded[aid]) { delete state.expanded[aid]; renderRows(); return; }
  state.expanded[aid] = [];            /* 先占位（按钮立刻变"收起"） */
  const key = 'expand:' + aid;
  state.pending[key] = true;
  renderRows();
  try {
    state.expanded[aid] = await fetchVersions(aid);
  } catch (e) {
    delete state.expanded[aid];
    setNotice('err', errText(e));
  } finally {
    delete state.pending[key];
    renderRows();
    scheduleListPoll();
  }
}

/* ------------------------------------------------------------------ 上传 */

async function loadCapabilities() {
  if (state.caps !== null) return state.caps;
  try {
    state.caps = await call(A + '/capabilities/');
  } catch (e) {
    state.caps = { error: errText(e) };
  }
  renderCapabilities();
  return state.caps;
}

function renderCapabilities() {
  const el = els.cap;
  if (!el) return;
  const c = state.caps || {};
  if (c.error) {
    el.textContent = '读不到当前支持的格式（' + c.error + '）；上传仍可尝试，失败原因会显示在下面。';
    return;
  }
  const fmts = [].concat(c.formats || [], c.cad_formats || []);
  el.innerHTML = '支持：' + esc(fmts.join(' / ') || '（后端未声明）')
    + '　单文件上限 ' + esc(String(c.max_upload_mb || '?')) + ' MB'
    + (c.unsupported && c.unsupported.length
      ? '　<strong>不支持：' + esc(c.unsupported.join(' / ')) + '（请先用原软件导出 STEP 或 GLB）</strong>' : '')
    + (c.cad_note ? '<br>' + esc(c.cad_note) : '');
  if (fmts.length && els.file) {
    els.file.setAttribute('accept', fmts.map(function (f) { return '.' + f; }).join(','));
  }
}

/** 提交前同步校验：格式与大小。判据来自 /capabilities/（与后端同一份），
 *  不写死 —— 写死的那份会在后端装上 openskp/OCP 之后变成假的。 */
function preCheck(file) {
  const c = state.caps || {};
  if (!file) return '请先选择模型文件';
  if (typeof c.max_upload_mb === 'number' && file.size > c.max_upload_mb * 1048576) {
    return '文件 ' + (file.size / 1048576).toFixed(1) + ' MB，超过上限 ' + c.max_upload_mb
      + ' MB。先减面/缩贴图再转，或联系管理员调整上限。';
  }
  const ext = (file.name.split('.').pop() || '').toLowerCase();
  const allowed = [].concat(c.formats || [], c.cad_formats || []).map(function (f) { return String(f).toLowerCase(); });
  if (allowed.length && allowed.indexOf(ext) < 0) {
    return '当前环境不支持 .' + ext + '（支持：' + allowed.join(' / ') + '）。';
  }
  if ((c.unsupported || []).indexOf(ext) >= 0) {
    return '不支持直接上传 .' + ext + '，请先用原软件导出 STEP 或 GLB。';
  }
  return '';
}

async function submitUpload(ev) {
  if (ev) ev.preventDefault();
  if (state.pending['upload']) return;
  if (!state.caps) await loadCapabilities();
  const file = els.file && els.file.files && els.file.files[0];
  const bad = preCheck(file);
  if (bad) { setNotice('warn', bad); return; }

  const fd = new FormData();
  fd.append('file', file, file.name);
  fd.append('version_no', (els.versionNo.value || '').trim() || 'v1');
  fd.append('model_scope', els.scope.value);
  fd.append('units', els.units.value);
  fd.append('target_triangles', els.target.value);
  fd.append('tolerance_mm', els.tolerance.value);
  if (els.draco.checked) fd.append('draco', '1');
  /* defer_import：先转换，确认导入后才并入资产（与旧工作台同一语义，
     见 import_views.py:30）。不传它就会跳过"确认导入"这一步 ——
     那种"少一步更顺"其实是把闸门拆掉了。 */
  fd.append('defer_import', '1');

  state.pending['upload'] = true;
  els.submit.disabled = true;
  els.submit.textContent = '上传中…';
  setNotice('info', '正在上传 ' + file.name + '（' + (file.size / 1048576).toFixed(1) + ' MB）…');
  try {
    const data = await call(A + '/imports/prepare/', 'POST', fd);
    const version = (data && data.version) || {};
    const job = (data && data.job) || null;
    const reuse = (data && data.reuse) || null;
    state.track = {
      assetId: version.asset_id,
      versionId: version.id,
      versionNo: version.version_no || (els.versionNo.value || 'v1'),
      name: file.name,
      since: nowMs(),
      lastChange: nowMs(),
      lastSig: '',
      job: job,
      status: (job && job.status) || version.status || 'queued',
      workerCommand: (state.caps && state.caps.worker_command) || 'python manage.py twin_worker',
    };
    setNotice('ok', reuse && reuse.reused
      ? ('内容与已有版本相同，已复用现有转换结果（省 ' + (reuse.saved_seconds || 0) + ' 秒）。')
      : '已进入转换队列。下面这条会跟着进度变；关掉抽屉也行 —— 转换在后台继续。');
    els.file.value = '';
    renderTrack();
    pollTrack();
    load({ reason: 'uploaded' });
  } catch (error) {
    setNotice('err', errText(error));
  } finally {
    delete state.pending['upload'];
    els.submit.disabled = false;
    els.submit.textContent = '上传并转换';
  }
}

/** 跟踪刚上传那一版：它可能还没进诊断清单（未转换完），所以单独拉它所属资产的
 *  版本表按 versionId 定位。终态后停止跟踪，但把这一条留在界面上。 */
async function pollTrack() {
  stopTrackPoll();
  const t = state.track;
  if (!t || !t.assetId) return;
  if (!isOpen()) return;                       /* 关掉就停，重开时由 load() 接手 */
  const elapsed = nowMs() - t.since;
  if (elapsed > GIVE_UP_MS) { renderTrack(); return; }
  try {
    const versions = await fetchVersions(t.assetId);
    const mine = versions.filter(function (v) { return String(v.id) === String(t.versionId); })[0];
    if (mine) {
      const sig = [mine.status, jobStatus(mine), jobId(mine), (jobOf(mine) || {}).out_triangles].join('|');
      if (sig !== t.lastSig) { t.lastSig = sig; t.lastChange = nowMs(); }
      t.job = jobOf(mine) || t.job;
      t.status = mine.status;
      const js = jobStatus(mine);
      if (js === 'succeeded' || js === 'failed' || js === 'cancelled') {
        renderTrack();
        load({ reason: 'track-done' });
        return;
      }
    }
  } catch (e) {
    /* 单次失败不重置 lastChange：网络抖动不该被说成"转换卡住" */
  }
  renderTrack();
  state.pollTimer = setTimeout(pollTrack, POLL_MS);
}

/* ------------------------------------------------------------ 事件绑定 */

function onKeydown(ev) {
  if (ev.key !== 'Escape' || !isOpen()) return;
  /* Esc 只关抽屉：顶栏发布区与右栏未保存草稿各有自己的收口，不能一起关 */
  ev.stopPropagation();
  close('esc');
}

function onDocPointerDown(ev) {
  if (!isOpen()) return;
  const t = ev.target;
  if (!t || !t.nodeType) return;
  if (els.root.contains(t)) return;                    /* 抽屉内部（含拖宽手柄） */
  if (t.closest && t.closest('#tcAssetOpen')) return;   /* 入口按钮自己管开关 */
  /* **点画布不关**：画布是本页的主工作区，抽屉是"看一眼再回去干活"的形态。
     点一下就关，用户每次核对车间都得重开；而吃掉画布事件（模态遮罩）更糟 ——
     表现成"点了没反应"，这类故障最难归因。 */
  const canvas = $('tcCanvas');
  if (canvas && (t === canvas || canvas.contains(t))) return;
  close('outside');
}

function onVisibility() {
  if (document.hidden) { stopTrackPoll(); return; }
  if (!isOpen()) return;
  /* 跨标签页兜底：另一个标签页删了资产/传了新模型，切回来时列表要是对的。
     30 秒内的不重拉 —— 频繁切窗口不该变成频繁请求。 */
  if (nowMs() - state.loadedAt > FRESH_MS) load({ reason: 'visible' });
  if (state.track) pollTrack();
}

function onTargetChange() {
  /* 顶栏换了大屏 → 候选清单完全不同 → 必须重拉（否则会拿 A 屏的清单说 B 屏） */
  if (isOpen()) load({ reason: 'target' });
}

/* --------------------------------------------------------------- 初始化 */

function mount() {
  const root = $('tcDrawer');
  if (!root) return null;                /* 别的模板复用这份脚本时不该崩 */
  els = {
    root: root,
    panel: $('tcDrawerPanel'),
    grip: $('tcDrawerGrip'),
    close: $('tcDwClose'),
    reload: $('tcDwReload'),
    sub: $('tcDwSub'),
    sum: $('tcDwSum'),
    rows: $('tcDwRows'),
    empty: $('tcDwEmpty'),
    blockHd: $('tcDwBlockHd'),
    notice: $('tcDwNotice'),
    track: $('tcDwTrack'),
    ref: $('tcDwRef'),
    trigger: $('tcAssetOpen'),
    form: $('tcDwForm'),
    file: $('tcDwFile'),
    cap: $('tcDwCap'),
    versionNo: $('tcDwVersionNo'),
    scope: $('tcDwScope'),
    units: $('tcDwUnits'),
    target: $('tcDwTarget'),
    tolerance: $('tcDwTolerance'),
    draco: $('tcDwDraco'),
    submit: $('tcDwSubmit'),
    onlyBlocked: $('tcDwOnlyBlocked'),
    showDrafts: $('tcDwShowDrafts'),
  };
  if (!els.panel || !els.rows) return null;

  if (els.trigger) els.trigger.addEventListener('click', toggle);
  if (els.close) els.close.addEventListener('click', function () { close('button'); });
  if (els.reload) els.reload.addEventListener('click', function () { load({ reason: 'manual' }); });
  /* 一个委托就够了：actionCell / renderTrack / 展开按钮都带 data-act */
  root.addEventListener('click', onClick);
  if (els.form) els.form.addEventListener('submit', submitUpload);
  if (els.onlyBlocked) {
    els.onlyBlocked.checked = state.onlyBlocked;
    els.onlyBlocked.addEventListener('change', function () {
      state.onlyBlocked = !!els.onlyBlocked.checked;
      renderRows();
    });
  }
  if (els.showDrafts) {
    els.showDrafts.checked = state.showDrafts;
    els.showDrafts.addEventListener('change', function () {
      state.showDrafts = !!els.showDrafts.checked;
      state.expanded = {};
      load({ reason: 'filter' });      /* 这个开关改的是**请求参数**，必须重拉 */
    });
  }
  /* 格式说明在第一次展开上传区时才拉（低频动作，不占首屏请求） */
  const up = $('tcDwUp');
  if (up) up.addEventListener('toggle', function () { if (up.open) loadCapabilities(); });

  initGrip();
  document.addEventListener('keydown', onKeydown, true);
  document.addEventListener('pointerdown', onDocPointerDown, true);
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('twinassetdeleted', function () {
    /* 本页没有派发者（旧页 scene_editor.js:390 才有），另一个标签页可能有。
       监听它是为"不知道会不会来"的那天；真正的兜底是"每次打开都重拉"。 */
    if (isOpen()) load({ reason: 'asset-deleted' });
  });
  const pubSel = $('tcPubTarget');
  if (pubSel) pubSel.addEventListener('change', onTargetChange);

  const handle = api();
  window.__tcAssetDrawer = handle;
  return handle;
}

/* 只读探针：给自动化验收用。约束与 twin_config.js 的 window.__tcProbe 一致 ——
   只读、不改渲染、不发请求、不吐整份 state。 */
function api() {
  return {
    probe: function () {
      const panel = els && els.panel ? els.panel.getBoundingClientRect() : null;
      const body = els && els.root ? els.root.querySelector('.tc-dw-body') : null;
      const tbl = $('tcDwTable');
      return {
        open: isOpen(),
        mode: state.mode,
        target: target(),
        width: panel ? Math.round(panel.width) : 0,
        rowCount: els && els.rows ? els.rows.children.length : 0,
        itemCount: state.mode === 'ready' ? state.items.length : state.assets.length,
        readyCount: state.mode === 'ready' ? state.items.filter(function (i) { return i.ready; }).length : null,
        blockedCount: state.mode === 'ready' ? state.items.filter(function (i) { return !i.ready; }).length : null,
        tableScroll: tbl ? { scroll: tbl.scrollWidth, client: tbl.clientWidth } : null,
        bodyScroll: body ? { scroll: body.scrollWidth, client: body.clientWidth } : null,
        track: state.track ? {
          versionNo: state.track.versionNo,
          status: state.track.status,
          waitedSec: Math.round((nowMs() - state.track.since) / 1000),
        } : null,
        notice: state.notice,
        diagnoseError: state.diagnoseError || null,
        expanded: Object.keys(state.expanded),
      };
    },
    open: function () { open(els && els.trigger); },
    close: function () { close('api'); },
    reload: function () { return load({ reason: 'api' }); },
    /** 验收用：等一次 load 结束（不改变任何状态，只等） */
    whenIdle: function () {
      return new Promise(function (resolve) {
        (function tick() {
          if (!state.loading) resolve(true);
          else setTimeout(tick, 60);
        })();
      });
    },
  };
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', mount);
} else {
  mount();
}
