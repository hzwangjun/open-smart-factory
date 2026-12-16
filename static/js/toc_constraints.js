/* 约束档案（TOC M1）—— 独立页取数与操作
   ==========================================================================
   接口：/api/v1/mes/toc-constraints/
     GET  /                  列表（scoped；status / constraint_type / object_type /
                             workshop / page）+ 顶层 summary
     POST /                  建档（必填 workshop, object_type, object_ref,
                             constraint_type, rationale, review_on）
     POST /{id}/confirm/     草稿 -> 生效（人工确认）
     POST /{id}/primary/     设为主约束（全厂唯一；仅管理层，403 primary_forbidden）
     POST /{id}/close/       关闭（close_reason 必填；清主标记）

   M5 改善闭环：/api/v1/mes/toc-improvements/
     GET   /                  列表（scoped；constraint / status / workshop / overdue /
                              page）+ 顶层 summary{total,open,done,closed,overdue}
     POST  /                  新建（必填 constraint,title,hypothesis,action,
                              acceptance_metric,owner,review_on；默认 open）
     PATCH /{id}/             部分更新（status 只能 open↔done）
     POST  /{id}/close/       关闭（必填 conclusion）

   M6 约束转移：POST /api/v1/mes/toc-constraints/{id}/transfer/
     （仅管理层；关旧档 + 开新档 + 重挂 open 改善单；403 / 400 原样显示后端 message）

   只读 TOC 视图（独立取数，失败只在各自面板内提示）：
     GET /api/v1/dashboard/toc-constraint-buffer/  M2b 约束前缓冲（availability + summary）
     GET /api/v1/dashboard/toc-rope-a2/            绳 A2 负荷锚（required / formula / a_default）

   ## 口径纪律（与按单缓冲页同一套）
   1. 空态是常态：count=0 且无筛选时展示「还没有约束档案」+ 新建入口，
      不编造默认约束，不拿 0 条冒充有数据；
   2. 权限与校验以接口为准：失败时把后端 message 原样放进 .banner.err，
      不清屏、不静默；403（含 primary_forbidden / transfer_forbidden）必须可读；
   3. 汇总栏只读接口下发的 summary（active_count / primary_present /
      pending_primary / note），不在前端自己推导「有没有主约束」；
   4. XSS：全部 createElement / textContent，不拼 innerHTML；
   5. 动态输入控件一律显式 autocomplete="off"（全站约定，防密码管理器误填）。
   ========================================================================== */
(function () {
  "use strict";

  var API = "/api/v1/mes/toc-constraints/";
  var IMP_API = "/api/v1/mes/toc-improvements/";
  /* 只读 TOC 视图：M2b 约束前缓冲 + 绳 A2 负荷锚（均按 ?workshop= 收窄范围） */
  var M2B_API = "/api/v1/dashboard/toc-constraint-buffer/";
  var A2_API = "/api/v1/dashboard/toc-rope-a2/";
  var CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

  /* 枚举中文映射（显示名优先用接口下发的 *_display，这里只做兜底） */
  var OBJECT_TYPE_LABEL = {
    machine: "机台", workstation: "工位（人工）", team: "班组", policy: "规则（政策）"
  };
  var CONSTRAINT_TYPE_LABEL = {
    capacity: "产能约束", feeding: "投料约束", policy: "政策约束", market: "市场约束"
  };
  var STATUS_LABEL = { draft: "草稿", active: "生效", closed: "已关闭" };
  /* 状态徽标：draft=warn / active=ok / closed=mute，三色区分且不写死颜色 */
  var STATUS_BADGE = { draft: "warn", active: "ok", closed: "mute" };
  /* M5 改善单状态：open=warn 进行中 / done=info 待复查 / closed=mute 已关闭 */
  var IMP_STATUS_LABEL = { open: "进行中", done: "待复查", closed: "已关闭" };
  var IMP_STATUS_BADGE = { open: "warn", done: "info", closed: "mute" };

  var OBJECT_OPTIONS = [
    { value: "machine", label: "机台" },
    { value: "workstation", label: "工位（人工）" },
    { value: "team", label: "班组" },
    { value: "policy", label: "规则（政策）" }
  ];
  var CONSTRAINT_OPTIONS = [
    { value: "capacity", label: "产能约束" },
    { value: "feeding", label: "投料约束" },
    { value: "policy", label: "政策约束" },
    { value: "market", label: "市场约束" }
  ];
  var STATUS_OPTIONS = [
    { value: "draft", label: "草稿" },
    { value: "active", label: "生效" },
    { value: "closed", label: "已关闭" }
  ];
  var IMP_STATUS_OPTIONS = [
    { value: "open", label: "进行中" },
    { value: "done", label: "待复查" },
    { value: "closed", label: "已关闭" }
  ];

  var state = {
    seq: 0,
    page: 1,
    filters: { status: "", constraint_type: "", object_type: "", workshop: "" },
    data: null,
    busy: false,
    modal: { open: false, busy: false, lastFocus: null },
    createRefs: null,
    closeRef: null,
    /* 约束全量选项（改善单表单/筛选下拉用；跨页累积） */
    constraintsAll: [],
    constraintsAllReady: false,
    /* M5 改善单列表 */
    imp: {
      seq: 0,
      page: 1,
      filters: { constraint: "", status: "", overdue: "" },
      data: null,
      busy: false,
      mutating: false,
      selects: {}
    },
    impCreateRefs: null,
    impCloseRef: null,
    transferRefs: null
  };

  var filterSelects = {};
  var m2bSeq = 0;
  var a2Seq = 0;

  var boot = readBoot();
  var WORKSHOPS = Array.isArray(boot.workshops) ? boot.workshops : [];
  var CAN_WRITE = boot.canWrite !== false;
  var CAN_MANAGE_PRIMARY = boot.canManagePrimary === true;

  /* ---------- 小工具 ---------- */
  function $(id) { return document.getElementById(id); }

  function clear(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function readBoot() {
    var node = $("tocBoot");
    if (!node) return {};
    try { return JSON.parse(node.textContent || "{}") || {}; } catch (e) { return {}; }
  }

  function workshopLabel(code) {
    if (!code) return "—";
    for (var i = 0; i < WORKSHOPS.length; i++) {
      if (WORKSHOPS[i] && WORKSHOPS[i].code === code) return WORKSHOPS[i].label || code;
    }
    return code;
  }

  function fmtHours(v) {
    if (v === null || v === undefined || v === "") return "—";
    var n = Number(v);
    return isFinite(n) ? n.toFixed(2) : String(v);
  }

  function fmtNum(v) {
    var n = Number(v);
    if (!isFinite(n)) return "—";
    var s = n.toFixed(2);
    if (s.slice(-1) === "0") s = s.slice(0, -1);
    if (s.slice(-1) === "0") s = s.slice(0, -1);
    if (s.slice(-1) === ".") s = s.slice(0, -1);
    return s;
  }

  function hasFilter() {
    var f = state.filters;
    return !!(f.status || f.constraint_type || f.object_type || f.workshop);
  }

  function buildQuery() {
    var parts = [];
    ["status", "constraint_type", "object_type", "workshop"].forEach(function (key) {
      if (state.filters[key]) parts.push(key + "=" + encodeURIComponent(state.filters[key]));
    });
    if (state.page > 1) parts.push("page=" + encodeURIComponent(String(state.page)));
    return parts.length ? "?" + parts.join("&") : "";
  }

  /* ---------- 请求 ---------- */
  function api(method, url, body) {
    var init = {
      method: method,
      credentials: "same-origin",
      headers: { "Accept": "application/json", "X-CSRFToken": CSRF }
    };
    if (body !== undefined && body !== null) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    return fetch(url, init).then(function (r) {
      return r.text().then(function (t) {
        var parsed = null;
        try { parsed = t ? JSON.parse(t) : null; } catch (e) { parsed = null; }
        return { ok: r.ok, status: r.status, body: parsed };
      });
    }, function () { return null; });
  }

  function errorText(res) {
    if (!res) return "请求失败：网络错误或接口不可用";
    var b = res.body;
    if (b && typeof b === "object") {
      if (b.message) return String(b.message);
      if (b.detail) return String(b.detail);
    } else if (typeof b === "string" && b) {
      return b;
    }
    if (res.status === 401) return "登录状态已失效（HTTP 401），请重新登录";
    if (res.status === 403) return "无权执行该操作（HTTP 403）";
    if (res.status === 404) return "约束档案不存在或不在当前可见范围内（HTTP 404）";
    if (!res.status) return "响应无法解析";
    return "请求失败（HTTP " + res.status + "）";
  }

  function showError(msg) {
    $("tccErrorText").textContent = msg;
    $("tccError").hidden = false;
  }

  function hideError() {
    $("tccError").hidden = true;
  }

  function setBusy(busy) {
    state.busy = !!busy;
    var btn = $("tccRefresh");
    if (btn) btn.disabled = state.busy;
    var root = $("tocConstraintsPage");
    if (root) root.setAttribute("aria-busy", state.busy ? "true" : "false");
    var prev = $("tccPrev");
    var next = $("tccNext");
    if (prev) prev.disabled = state.busy || state.page <= 1;
    if (next) next.disabled = state.busy || !(state.data && state.data.next);
  }

  /* ---------- 页头 / 筛选栏 ---------- */
  function renderScope() {
    var badge = $("tccScopeBadge");
    badge.className = "badge mute";
    badge.textContent = boot.scopeFull ? "全厂" : ("可见 " + WORKSHOPS.length + " 个车间");
  }

  function syncWriteUi() {
    $("tccNew").hidden = !CAN_WRITE;
    $("tccEmptyNew").hidden = !CAN_WRITE;
    $("tccReadonlyBanner").hidden = CAN_WRITE;
    var newImp = $("tccNewImp");
    if (newImp) newImp.hidden = !CAN_WRITE;
    var impBarNew = $("tccImpNewBtn");
    if (impBarNew) impBarNew.hidden = !CAN_WRITE;
  }

  function syncClearBtn() {
    var b = $("tccClearFilter");
    if (b) b.hidden = !hasFilter();
  }

  function makeSelect(cls, options, placeholder) {
    var s = document.createElement("select");
    s.setAttribute("autocomplete", "off");
    if (cls) s.className = cls;
    if (placeholder !== null && placeholder !== undefined) {
      var ph = el("option", null, placeholder);
      ph.value = "";
      s.appendChild(ph);
    }
    (options || []).forEach(function (o) {
      var opt = el("option", null, o.label);
      opt.value = o.value;
      s.appendChild(opt);
    });
    return s;
  }

  function renderFilterBar() {
    var host = $("tccFilterBar");
    clear(host);
    filterSelects = {};
    var defs = [
      { key: "status", label: "状态", options: STATUS_OPTIONS },
      { key: "constraint_type", label: "约束类型", options: CONSTRAINT_OPTIONS },
      { key: "object_type", label: "对象类型", options: OBJECT_OPTIONS },
      {
        key: "workshop", label: "车间",
        options: WORKSHOPS.map(function (w) { return { value: w.code, label: w.label }; })
      }
    ];
    defs.forEach(function (def) {
      if (def.key === "workshop" && !def.options.length) return;
      var wrap = el("div", "field");
      wrap.appendChild(el("span", null, def.label));
      var sel = makeSelect("inp", def.options, "全部");
      sel.setAttribute("aria-label", "按" + def.label + "筛选");
      sel.value = state.filters[def.key] || "";
      sel.addEventListener("change", function () {
        state.filters[def.key] = sel.value;
        state.page = 1;
        syncClearBtn();
        load();
        loadReadonlyViews();
      });
      filterSelects[def.key] = sel;
      wrap.appendChild(sel);
      host.appendChild(wrap);
    });
    var act = el("div", "filter-bar-act");
    var clearBtn = el("button", "btn", "清除筛选");
    clearBtn.type = "button";
    clearBtn.id = "tccClearFilter";
    clearBtn.addEventListener("click", function () {
      state.filters = { status: "", constraint_type: "", object_type: "", workshop: "" };
      state.page = 1;
      Object.keys(filterSelects).forEach(function (k) { filterSelects[k].value = ""; });
      syncClearBtn();
      load();
      loadReadonlyViews();
    });
    act.appendChild(clearBtn);
    host.appendChild(act);
    syncClearBtn();
    host.hidden = false;
  }

  /* ---------- 汇总 ---------- */
  function statCard(label, value, sub) {
    var card = el("div", "stat");
    card.appendChild(el("div", "stat-k", label));
    card.appendChild(el("div", "stat-v", value));
    card.appendChild(el("div", "stat-s", sub));
    return card;
  }

  function renderSummary(d) {
    var s = d.summary || {};
    var count = Number(d.count) || 0;
    var filtered = hasFilter();
    var pending = $("tccPendingBanner");

    if (s.pending_primary) {
      var head = "有生效约束但没有主约束，需管理层指定";
      var note = s.note ? String(s.note) : "";
      $("tccPendingText").textContent = note ? (head + "。" + note) : (head + "。");
      pending.hidden = false;
    } else {
      pending.hidden = true;
    }

    var grid = $("tccStats");
    clear(grid);
    grid.appendChild(statCard(
      "档案总数", String(count),
      filtered ? "当前筛选条件下的档案数" : "当前可见范围内全部档案（含已关闭）"));
    grid.appendChild(statCard(
      "生效约束", s.active_count === undefined || s.active_count === null ? "—" : String(s.active_count),
      "当前可见范围 · 草稿不计入生效"));
    grid.appendChild(statCard(
      "主约束", s.primary_present ? "1" : "0",
      s.primary_present ? "全厂同一时点唯一" : "未指定（全厂同一时点唯一）"));

    var p = s.primary && typeof s.primary === "object" ? s.primary : null;
    var primaryRow = null;
    (d.results || []).forEach(function (r) {
      if (r && r.is_primary) primaryRow = r;
    });
    var line = $("tccPrimaryLine");
    var text = $("tccPrimaryText");
    if (p && p.object_ref) {
      /* 优先用接口下发的 summary.primary：筛选/翻页后主档案不在本页仍能显示名称 */
      line.className = "tcc-primary-line is-on";
      text.textContent = "当前主约束：" + (p.object_ref || "—") +
        "（" +
        (OBJECT_TYPE_LABEL[p.object_type] || p.object_type || "—") +
        " · " +
        (CONSTRAINT_TYPE_LABEL[p.constraint_type] || p.constraint_type || "—") + "）";
    } else if (primaryRow) {
      line.className = "tcc-primary-line is-on";
      text.textContent = "当前主约束：" + (primaryRow.object_ref || "—") +
        "（" +
        (primaryRow.object_type_display || OBJECT_TYPE_LABEL[primaryRow.object_type] || primaryRow.object_type || "—") +
        " · " +
        (primaryRow.constraint_type_display || CONSTRAINT_TYPE_LABEL[primaryRow.constraint_type] || primaryRow.constraint_type || "—") +
        " · " +
        (primaryRow.workshop_display || workshopLabel(primaryRow.workshop)) + "）";
    } else if (s.primary_present) {
      line.className = "tcc-primary-line is-on";
      text.textContent = "当前主约束：已指定（接口未返回主约束摘要）";
    } else {
      line.className = "tcc-primary-line";
      text.textContent = "当前主约束：未指定";
    }

    $("tccSummaryNote").textContent = "范围：" +
      (boot.scopeFull ? "全厂" : ("可见 " + WORKSHOPS.length + " 个车间")) +
      (state.filters.workshop ? (" · 车间 " + workshopLabel(state.filters.workshop)) : "");
    $("tccSummaryPanel").hidden = false;
  }

  /* ---------- 列表 ---------- */
  function statusBadge(r) {
    var cls = STATUS_BADGE[r.status] || "mute";
    return el("span", "badge " + cls, r.status_display || STATUS_LABEL[r.status] || r.status || "—");
  }

  function actionButton(label, handler) {
    var b = el("button", "lnk", label);
    b.type = "button";
    b.addEventListener("click", function () {
      if (state.busy) return;
      handler();
    });
    return b;
  }

  /* 行内「更多」：把管理层超出 3 个的行操作收进来（ui_spec §3.2） */
  function moreMenu(items) {
    var det = el("details", "tcc-more");
    var sum = el("summary", "lnk", "更多");
    det.appendChild(sum);
    var menu = el("div", "tcc-more-menu");
    items.forEach(function (it) {
      menu.appendChild(actionButton(it.label, it.fn));
    });
    det.appendChild(menu);
    return det;
  }

  function buildRow(r) {
    var tr = el("tr");
    tr.setAttribute("data-constraint-id", String(r.id === undefined ? "" : r.id));

    /* 对象：类型徽标 + 名称；第二行车间 */
    var tdObj = el("td");
    var obj = el("div", "tcc-obj");
    var main = el("div", "tcc-obj-main");
    main.appendChild(el("span", "badge mute",
      r.object_type_display || OBJECT_TYPE_LABEL[r.object_type] || r.object_type || "—"));
    main.appendChild(el("span", "tcc-obj-ref", r.object_ref || "—"));
    obj.appendChild(main);
    obj.appendChild(el("span", "tcc-sub", r.workshop_display || workshopLabel(r.workshop)));
    tdObj.appendChild(obj);
    tr.appendChild(tdObj);

    /* 约束类型 */
    tr.appendChild(el("td", null,
      r.constraint_type_display || CONSTRAINT_TYPE_LABEL[r.constraint_type] || r.constraint_type || "—"));

    /* 状态 */
    var tdStatus = el("td");
    tdStatus.appendChild(statusBadge(r));
    tr.appendChild(tdStatus);

    /* 主约束 */
    var tdPrimary = el("td");
    if (r.is_primary) tdPrimary.appendChild(el("span", "badge info", "主约束"));
    else tdPrimary.appendChild(el("span", "tcc-muted", "—"));
    tr.appendChild(tdPrimary);

    /* 复核日（过期标注） */
    var tdDate = el("td");
    var dateBox = el("div", "tcc-date");
    dateBox.appendChild(el("span", null, r.review_on || "—"));
    if (r.review_overdue) dateBox.appendChild(el("span", "badge err", "已过期"));
    tdDate.appendChild(dateBox);
    tr.appendChild(tdDate);

    /* 缓冲（小时）+ 折算班次 */
    var tdBuf = el("td", "r num");
    var bufBox = el("div", "tcc-buffer");
    bufBox.appendChild(el("div", null, fmtHours(r.buffer_hours)));
    if (r.buffer_shifts !== undefined && r.buffer_shifts !== null) {
      bufBox.appendChild(el("div", "tcc-sub", "≈ " + fmtNum(r.buffer_shifts) + " 个班次"));
    }
    tdBuf.appendChild(bufBox);
    tr.appendChild(tdBuf);

    /* 操作：查看改善 + 按权限与实际状态显示（后端仍会再校验） */
    var tdActs = el("td", "acts");
    var acts = el("div", "tcc-acts");
    acts.appendChild(actionButton("查看改善", function () { viewImprovements(r); }));

    if (CAN_WRITE && r.status !== "closed") {
      if (CAN_MANAGE_PRIMARY) {
        /* 管理层：行内保留 查看改善 / 转移 / 更多（其余写操作收进更多，≤3） */
        acts.appendChild(actionButton("转移", function () { openTransfer(r); }));
        var more = [];
        if (r.status === "draft") {
          more.push({ label: "确认生效", fn: function () { openConfirm(r, "confirm"); } });
        } else if (r.status === "active" && !r.is_primary) {
          more.push({ label: "设为主约束", fn: function () { openConfirm(r, "primary"); } });
        }
        more.push({ label: "关闭", fn: function () { openClose(r); } });
        acts.appendChild(moreMenu(more));
      } else {
        if (r.status === "draft") {
          acts.appendChild(actionButton("确认", function () { openConfirm(r, "confirm"); }));
        }
        acts.appendChild(actionButton("关闭", function () { openClose(r); }));
      }
    }
    tdActs.appendChild(acts);
    tr.appendChild(tdActs);

    return tr;
  }

  function renderList(d) {
    var rows = (d.results || []).slice();
    var count = Number(d.count) || 0;
    var filtered = hasFilter();
    var showGlobalEmpty = count === 0 && !filtered;

    $("tccEmptyPanel").hidden = !showGlobalEmpty;
    $("tccListPanel").hidden = showGlobalEmpty;

    $("tccEmptyPanel").setAttribute("aria-hidden", showGlobalEmpty ? "false" : "true");
    $("tccListNote").textContent = "共 " + count + " 条" +
      (filtered ? " · 已筛选" : "") +
      (rows.length ? (" · 本页 " + rows.length + " 条") : "");

    var tb = $("tccRows");
    clear(tb);
    if (!rows.length) {
      var tr0 = el("tr");
      var td0 = el("td", "empty-cell", filtered
        ? "当前筛选条件下没有约束档案，可清除筛选后再看"
        : "还没有约束档案");
      td0.colSpan = 7;
      tr0.appendChild(td0);
      tb.appendChild(tr0);
    } else {
      rows.forEach(function (r) { if (r) tb.appendChild(buildRow(r)); });
    }

    var hasNext = !!d.next;
    var pager = $("tccPager");
    pager.hidden = !(state.page > 1 || hasNext);
    $("tccPageInfo").textContent = "共 " + count + " 条";
    $("tccPageCur").textContent = "第 " + state.page + " 页";
    $("tccPrev").disabled = state.busy || state.page <= 1;
    $("tccNext").disabled = state.busy || !hasNext;
  }

  function render(d) {
    renderSummary(d);
    renderList(d);
    syncWriteUi();
    syncClearBtn();
  }

  /* ---------- 取数 ---------- */
  function load() {
    var seq = ++state.seq;
    setBusy(true);
    api("GET", API + buildQuery()).then(function (res) {
      if (seq !== state.seq) return;
      setBusy(false);
      if (!res) {
        showError(errorText(null));
        $("tccLoading").hidden = true;
        return;
      }
      if (!res.ok) {
        showError(errorText(res));
        $("tccLoading").hidden = true;
        return;
      }
      if (!res.body || typeof res.body !== "object") {
        showError(errorText({ status: 0, body: null }));
        $("tccLoading").hidden = true;
        return;
      }
      hideError();
      state.data = res.body;
      $("tccLoading").hidden = true;
      render(res.body);
      if (!state.constraintsAllReady) fillImpConstraintSelect();
      syncImpActiveRow();
    });
  }

  /* ======================================================================
   * M5 改善闭环（改善单列表 / 新建 / 状态切换 / 关闭）
   * ====================================================================== */

  function constraintOptionLabel(c) {
    return "#" + c.id + " " + (c.object_ref || "—") +
      "（" + (c.constraint_type_display || CONSTRAINT_TYPE_LABEL[c.constraint_type] || c.constraint_type || "—") +
      " · " + (c.workshop_display || workshopLabel(c.workshop)) +
      (c.status_display ? (" · " + c.status_display) : "") + "）";
  }

  function fallbackConstraints() {
    return (state.data && Array.isArray(state.data.results)) ? state.data.results : [];
  }

  function currentConstraintList() {
    return state.constraintsAll.length ? state.constraintsAll : fallbackConstraints();
  }

  function findConstraintById(id) {
    var key = String(id);
    var rows = currentConstraintList();
    for (var i = 0; i < rows.length; i++) {
      if (rows[i] && String(rows[i].id) === key) return rows[i];
    }
    return null;
  }

  function creatableConstraints() {
    var rows = currentConstraintList();
    var seen = {};
    var out = [];
    rows.forEach(function (c) {
      if (!c || c.id === undefined || c.status === "closed" || seen[c.id]) return;
      seen[c.id] = true;
      out.push(c);
    });
    return out;
  }

  function fetchAllConstraints() {
    var acc = [];
    var seen = {};
    function step(url, pages) {
      return api("GET", url).then(function (res) {
        if (!res || !res.ok || !res.body || typeof res.body !== "object") return acc;
        var rows = Array.isArray(res.body.results) ? res.body.results : [];
        rows.forEach(function (r) {
          if (r && r.id !== undefined && !seen[r.id]) {
            seen[r.id] = true;
            acc.push(r);
          }
        });
        var next = res.body.next;
        if (next && pages < 10) {
          var path = next;
          try {
            var u = new URL(next, window.location.origin);
            path = u.pathname + u.search;
          } catch (e) { /* 保留原值 */ }
          return step(path, pages + 1);
        }
        return acc;
      });
    }
    return step(API, 0);
  }

  function refreshConstraintOptions() {
    return fetchAllConstraints().then(function (rows) {
      state.constraintsAll = rows || [];
      state.constraintsAllReady = true;
      fillImpConstraintSelect();
      syncImpFilterControls();
      syncImpActiveRow();
      return state.constraintsAll;
    });
  }

  /* 改善单筛选栏（约束 / 状态 / 逾期）—— 控件由 JS 生成，避免模板手写字段 */
  function renderImpBar() {
    var host = $("tccImpBar");
    if (!host) return;
    clear(host);
    state.imp.selects = {};

    var w1 = el("div", "field tcc-imp-cf");
    w1.appendChild(el("span", null, "约束档案"));
    var cSel = makeSelect("inp", [], "全部约束");
    cSel.setAttribute("aria-label", "按约束筛选改善单");
    cSel.addEventListener("change", function () {
      state.imp.filters.constraint = cSel.value;
      state.imp.page = 1;
      syncImpClearBtn();
      syncImpActiveRow();
      loadImprovements();
    });
    state.imp.selects.constraint = cSel;
    w1.appendChild(cSel);
    host.appendChild(w1);

    var w2 = el("div", "field");
    w2.appendChild(el("span", null, "状态"));
    var sSel = makeSelect("inp", IMP_STATUS_OPTIONS, "全部状态");
    sSel.setAttribute("aria-label", "按状态筛选改善单");
    sSel.addEventListener("change", function () {
      state.imp.filters.status = sSel.value;
      state.imp.page = 1;
      syncImpClearBtn();
      loadImprovements();
    });
    state.imp.selects.status = sSel;
    w2.appendChild(sSel);
    host.appendChild(w2);

    var w3 = el("div", "field");
    w3.appendChild(el("span", null, "复查日"));
    var oSel = makeSelect("inp", [{ value: "1", label: "仅逾期未验收" }], "全部");
    oSel.setAttribute("aria-label", "按复查日逾期筛选改善单");
    oSel.addEventListener("change", function () {
      state.imp.filters.overdue = oSel.value;
      state.imp.page = 1;
      syncImpClearBtn();
      loadImprovements();
    });
    state.imp.selects.overdue = oSel;
    w3.appendChild(oSel);
    host.appendChild(w3);

    var act = el("div", "filter-bar-act");
    var newBtn = el("button", "btn primary", "新建改善单");
    newBtn.type = "button";
    newBtn.id = "tccImpNewBtn";
    newBtn.hidden = !CAN_WRITE;
    newBtn.addEventListener("click", function () { openCreateImprovement(); });
    act.appendChild(newBtn);
    var clearBtn = el("button", "btn", "清除筛选");
    clearBtn.type = "button";
    clearBtn.id = "tccImpClearFilter";
    clearBtn.addEventListener("click", function () {
      state.imp.filters = { constraint: "", status: "", overdue: "" };
      state.imp.page = 1;
      syncImpFilterControls();
      syncImpClearBtn();
      syncImpActiveRow();
      loadImprovements();
    });
    act.appendChild(clearBtn);
    host.appendChild(act);

    fillImpConstraintSelect();
    syncImpClearBtn();
    host.hidden = false;
  }

  function fillImpConstraintSelect() {
    var sel = state.imp.selects && state.imp.selects.constraint;
    if (!sel) return;
    var current = state.imp.filters.constraint || "";
    clear(sel);
    var ph = el("option", null, "全部约束");
    ph.value = "";
    sel.appendChild(ph);
    currentConstraintList().forEach(function (c) {
      if (!c || c.id === undefined) return;
      var opt = el("option", null, constraintOptionLabel(c));
      opt.value = String(c.id);
      sel.appendChild(opt);
    });
    if (current) {
      var exists = false;
      for (var i = 0; i < sel.options.length; i++) {
        if (sel.options[i].value === current) { exists = true; break; }
      }
      if (!exists) {
        var extra = el("option", null, "#" + current + "（约束 #" + current + "）");
        extra.value = current;
        sel.appendChild(extra);
      }
    }
    sel.value = current;
  }

  function syncImpFilterControls() {
    var s = state.imp.selects || {};
    if (s.constraint) {
      var cur = state.imp.filters.constraint || "";
      var exists = false;
      for (var i = 0; i < s.constraint.options.length; i++) {
        if (s.constraint.options[i].value === cur) { exists = true; break; }
      }
      if (!exists) fillImpConstraintSelect();
      s.constraint.value = cur;
    }
    if (s.status) s.status.value = state.imp.filters.status || "";
    if (s.overdue) s.overdue.value = state.imp.filters.overdue || "";
  }

  function syncImpClearBtn() {
    var b = $("tccImpClearFilter");
    if (!b) return;
    var f = state.imp.filters;
    b.hidden = !(f.constraint || f.status || f.overdue);
  }

  function syncImpActiveRow() {
    var key = state.imp.filters.constraint || "";
    var tb = $("tccRows");
    if (tb) {
      var trs = tb.querySelectorAll("tr[data-constraint-id]");
      for (var i = 0; i < trs.length; i++) {
        var on = key && trs[i].getAttribute("data-constraint-id") === key;
        trs[i].classList.toggle("is-sel", !!on);
      }
    }
    var box = $("tccImpActive");
    if (!box) return;
    if (!key) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    var c = findConstraintById(key);
    box.textContent = c
      ? ("当前只看约束：" + constraintOptionLabel(c) + " 下的改善单")
      : ("当前只看约束 #" + key + " 下的改善单");
    box.hidden = false;
  }

  function buildImpQuery() {
    var f = state.imp.filters;
    var parts = [];
    if (f.constraint) parts.push("constraint=" + encodeURIComponent(f.constraint));
    if (f.status) parts.push("status=" + encodeURIComponent(f.status));
    if (f.overdue) parts.push("overdue=1");
    if (state.imp.page > 1) parts.push("page=" + encodeURIComponent(String(state.imp.page)));
    return parts.length ? "?" + parts.join("&") : "";
  }

  function impStatusBadge(r) {
    var cls = IMP_STATUS_BADGE[r.status] || "mute";
    return el("span", "badge " + cls,
      r.status_display || IMP_STATUS_LABEL[r.status] || r.status || "—");
  }

  function impTarget(row) {
    var box = el("div", "tcc-confirm-target");
    box.appendChild(impStatusBadge(row));
    box.appendChild(el("span", "tcc-confirm-ref", row.title || "—"));
    box.appendChild(el("span", "tcc-muted", row.constraint_display || ("约束 #" + row.constraint)));
    return box;
  }

  function buildImpRow(r) {
    var tr = el("tr");

    /* 标题 + 所属约束（+ 已关闭时的结论） */
    var tdTitle = el("td");
    var titleBox = el("div", "tcc-imp-title");
    titleBox.appendChild(el("div", "tcc-imp-title-main", r.title || "—"));
    titleBox.appendChild(el("div", "tcc-sub", r.constraint_display || ("约束 #" + r.constraint)));
    if (r.status === "closed" && r.conclusion) {
      titleBox.appendChild(el("div", "tcc-sub", "结论：" + r.conclusion));
    }
    tdTitle.appendChild(titleBox);
    tr.appendChild(tdTitle);

    [r.hypothesis, r.action, r.acceptance_metric].forEach(function (val) {
      var td = el("td");
      var text = val === null || val === undefined || val === "" ? "—" : String(val);
      td.appendChild(el("div", text === "—" ? "tcc-muted" : "tcc-multi", text));
      tr.appendChild(td);
    });

    tr.appendChild(el("td", null, r.owner || "—"));

    var tdDate = el("td");
    var dateBox = el("div", "tcc-date");
    dateBox.appendChild(el("span", null, r.review_on || "—"));
    if (r.review_overdue) dateBox.appendChild(el("span", "badge err", "逾期未验收"));
    tdDate.appendChild(dateBox);
    tr.appendChild(tdDate);

    var tdStatus = el("td");
    tdStatus.appendChild(impStatusBadge(r));
    tr.appendChild(tdStatus);

    var tdActs = el("td", "acts");
    var acts = el("div", "tcc-acts");
    if (CAN_WRITE && r.status !== "closed") {
      if (r.status === "open") {
        acts.appendChild(actionButton("标记待复查", function () { toggleImprovementStatus(r); }));
      } else if (r.status === "done") {
        acts.appendChild(actionButton("退回进行中", function () { toggleImprovementStatus(r); }));
      }
      acts.appendChild(actionButton("关闭", function () { openCloseImprovement(r); }));
    }
    if (!acts.children.length) acts.appendChild(el("span", "tcc-muted", "—"));
    tdActs.appendChild(acts);
    tr.appendChild(tdActs);

    return tr;
  }

  function renderImpError(msg) {
    var tb = $("tccImpRows");
    if (!tb) return;
    clear(tb);
    var tr = el("tr");
    var td = el("td", "empty-cell", "改善单加载失败：" + msg);
    td.colSpan = 8;
    tr.appendChild(td);
    tb.appendChild(tr);
    $("tccImpPager").hidden = true;
  }

  function renderImprovements(d) {
    var s = d.summary || {};
    var grid = $("tccImpStats");
    clear(grid);
    grid.appendChild(statCard("改善单总数", s.total === undefined || s.total === null ? "—" : String(s.total),
      "当前约束范围内全部改善单（含已关闭）"));
    grid.appendChild(statCard("进行中", s.open === undefined || s.open === null ? "—" : String(s.open),
      "状态 open · 尚未完成改善动作"));
    grid.appendChild(statCard("待复查", s.done === undefined || s.done === null ? "—" : String(s.done),
      "状态 done · 等待复查验收"));
    grid.appendChild(statCard("已关闭", s.closed === undefined || s.closed === null ? "—" : String(s.closed),
      "状态 closed · 已填写结论"));
    grid.appendChild(statCard("逾期未验收", s.overdue === undefined || s.overdue === null ? "—" : String(s.overdue),
      "未关闭且已过复查日"));

    var f = state.imp.filters;
    var filtered = !!(f.constraint || f.status || f.overdue);
    var count = Number(d.count) || 0;
    $("tccImpNote").textContent = "共 " + count + " 条" +
      (filtered ? " · 已筛选" : "") +
      " · 统计口径按当前约束范围（不受状态/逾期筛选影响）";

    var rows = Array.isArray(d.results) ? d.results : [];
    var tb = $("tccImpRows");
    clear(tb);
    if (!rows.length) {
      var tr0 = el("tr");
      var td0 = el("td", "empty-cell");
      td0.colSpan = 8;
      var wrap = el("div", "tcc-imp-empty");
      var msg;
      if (filtered) {
        msg = "当前筛选条件下没有改善单，可清除筛选后再看";
      } else if (!creatableConstraints().length) {
        msg = "还没有改善单；改善单必须挂在草稿或生效的约束档案上，请先新建约束档案";
      } else {
        msg = "还没有改善单；点「新建改善单」挂到某条约束档案上（必须挂约束）";
      }
      wrap.appendChild(el("p", null, msg));
      if (CAN_WRITE) {
        var btn = el("button", "btn primary", "新建改善单");
        btn.type = "button";
        btn.addEventListener("click", function () { openCreateImprovement(); });
        wrap.appendChild(btn);
      }
      td0.appendChild(wrap);
      tr0.appendChild(td0);
      tb.appendChild(tr0);
    } else {
      rows.forEach(function (r) { if (r) tb.appendChild(buildImpRow(r)); });
    }

    var hasNext = !!d.next;
    var pager = $("tccImpPager");
    pager.hidden = !(state.imp.page > 1 || hasNext);
    $("tccImpPageInfo").textContent = "共 " + count + " 条";
    $("tccImpPageCur").textContent = "第 " + state.imp.page + " 页";
    $("tccImpPrev").disabled = state.imp.busy || state.imp.page <= 1;
    $("tccImpNext").disabled = state.imp.busy || !hasNext;
  }

  function syncImpPager() {
    var prev = $("tccImpPrev");
    var next = $("tccImpNext");
    if (prev) prev.disabled = state.imp.busy || state.imp.page <= 1;
    if (next) next.disabled = state.imp.busy || !(state.imp.data && state.imp.data.next);
  }

  function loadImprovements() {
    var seq = ++state.imp.seq;
    state.imp.busy = true;
    syncImpPager();
    api("GET", IMP_API + buildImpQuery()).then(function (res) {
      if (seq !== state.imp.seq) return;
      state.imp.busy = false;
      if (!res) {
        var m0 = errorText(null);
        showError(m0);
        renderImpError(m0);
        return;
      }
      if (!res.ok) {
        var msg = errorText(res);
        showError(msg);
        renderImpError(msg);
        syncImpPager();
        return;
      }
      if (!res.body || typeof res.body !== "object") {
        var m1 = errorText({ status: 0, body: null });
        showError(m1);
        renderImpError(m1);
        syncImpPager();
        return;
      }
      hideError();
      state.imp.data = res.body;
      renderImprovements(res.body);
    });
  }

  function viewImprovements(row) {
    if (!row) return;
    state.imp.filters.constraint = String(row.id);
    state.imp.page = 1;
    syncImpFilterControls();
    syncImpClearBtn();
    syncImpActiveRow();
    loadImprovements();
    var panel = $("tccImpPanel");
    if (panel && typeof panel.scrollIntoView === "function") {
      panel.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  /* ---------- 新建改善单（7 必填字段 ≤8 → .is-form，ui_spec §3.3） ---------- */
  function openCreateImprovement() {
    if (!CAN_WRITE) return;
    state.impCreateRefs = {};
    showModal({
      title: "新建改善单",
      boxClass: "is-form",
      build: function (bd) {
        var choices = creatableConstraints();
        if (!choices.length) {
          var warn = el("div", "banner warn");
          var wico = el("span", "material-symbols-outlined", "warning");
          wico.setAttribute("aria-hidden", "true");
          warn.appendChild(wico);
          warn.appendChild(el("span", null,
            "还没有可挂靠的约束档案（草稿或生效）。改善单必须挂在约束档案上，请先新建约束档案。"));
          bd.appendChild(warn);
        }

        var form = el("form", "form-grid");
        form.setAttribute("novalidate", "");
        form.addEventListener("submit", function (ev) {
          ev.preventDefault();
          submitCreateImprovement();
        });

        var w1 = fieldWrap("constraint", "挂靠约束档案", true, true);
        var cSel = makeSelect("inp", choices.map(function (c) {
          return { value: String(c.id), label: constraintOptionLabel(c) };
        }), choices.length ? "请选择约束档案" : "暂无可用约束档案");
        if (!choices.length) cSel.disabled = true;
        if (state.imp.filters.constraint) {
          for (var i = 0; i < cSel.options.length; i++) {
            if (cSel.options[i].value === String(state.imp.filters.constraint)) {
              cSel.value = String(state.imp.filters.constraint);
              break;
            }
          }
        }
        state.impCreateRefs.constraint = cSel;
        w1.appendChild(cSel);
        w1.appendChild(el("small", "tcc-field-hint",
          "只能挂到草稿或生效的约束档案上；已关闭的档案不能再挂新改善单。"));
        form.appendChild(w1);

        var w2 = fieldWrap("title", "问题（title）", true, true);
        var titleInp = makeInput("text", "inp");
        titleInp.maxLength = 128;
        titleInp.placeholder = "一句话描述问题，如：凹印-1 前排队天数持续 4 天";
        state.impCreateRefs.title = titleInp;
        w2.appendChild(titleInp);
        form.appendChild(w2);

        var w3 = fieldWrap("hypothesis", "根因 / 假设", true, false);
        var hyp = makeTextarea("inp tcc-ta");
        hyp.rows = 2;
        hyp.placeholder = "为什么会这样（根因/假设）";
        state.impCreateRefs.hypothesis = hyp;
        w3.appendChild(hyp);
        form.appendChild(w3);

        var w4 = fieldWrap("action", "改善动作", true, false);
        var act = makeTextarea("inp tcc-ta");
        act.rows = 2;
        act.placeholder = "要做什么（可验证的动作）";
        state.impCreateRefs.action = act;
        w4.appendChild(act);
        form.appendChild(w4);

        var w5 = fieldWrap("acceptance_metric", "验收指标", true, true);
        var metric = makeTextarea("inp tcc-ta");
        metric.rows = 2;
        metric.placeholder = "写约束是否变化的可验证读数，如：约束工序排队天数下降";
        state.impCreateRefs.acceptance_metric = metric;
        w5.appendChild(metric);
        w5.appendChild(el("small", "tcc-field-hint",
          "规则 44：看约束是否变化（约束负荷率 / 约束前在制 / 约束等待中位数 / 超期占比）；写成「效率提升 X%」会被服务端 400 拒绝。"));
        form.appendChild(w5);

        var w6 = fieldWrap("owner", "责任人", true, false);
        var owner = makeInput("text", "inp");
        owner.maxLength = 64;
        owner.placeholder = "责任人姓名";
        state.impCreateRefs.owner = owner;
        w6.appendChild(owner);
        form.appendChild(w6);

        var w7 = fieldWrap("review_on", "复查日", true, false);
        var review = makeInput("date", "inp");
        state.impCreateRefs.review_on = review;
        w7.appendChild(review);
        form.appendChild(w7);

        bd.appendChild(form);
      },
      buttons: [
        { label: "取消", cls: "btn", onClick: function () { closeModal(); } },
        { label: "提交改善单", cls: "btn primary", onClick: function () { submitCreateImprovement(); } }
      ]
    });
  }

  function submitCreateImprovement() {
    if (state.modal.busy || !CAN_WRITE) return;
    var refs = state.impCreateRefs || {};
    var payload = {
      title: readVal(refs.title),
      hypothesis: readVal(refs.hypothesis),
      action: readVal(refs.action),
      acceptance_metric: readVal(refs.acceptance_metric),
      owner: readVal(refs.owner),
      review_on: readVal(refs.review_on)
    };
    var cval = readVal(refs.constraint);
    if (cval) {
      var num = Number(cval);
      payload.constraint = isFinite(num) ? num : cval;
    }

    clearModalError();
    clearFieldErrors($("tccModalBd"));
    setModalBusy(true);
    api("POST", IMP_API, payload).then(function (res) {
      setModalBusy(false);
      if (!res) {
        setModalError(errorText(null));
        return;
      }
      if (!res.ok) {
        /* 含 400（规则 44 / 必填字段）与 403（只读 / 跨车间）：后端 message 原样显示 */
        var msg = errorText(res);
        setModalError(msg);
        if (res.status === 400) markFieldErrors($("tccModalBd"), msg);
        else showError(msg);
        return;
      }
      closeModal(true);
      hideError();
      var created = res.body && typeof res.body === "object" ? res.body.constraint : null;
      if (state.imp.filters.constraint && created !== null && created !== undefined &&
          String(created) !== state.imp.filters.constraint) {
        state.imp.filters.constraint = String(created);
        fillImpConstraintSelect();
        syncImpFilterControls();
        syncImpActiveRow();
      }
      state.imp.page = 1;
      loadImprovements();
    });
  }

  /* ---------- 关闭改善单（必填 conclusion） ---------- */
  function openCloseImprovement(row) {
    if (!CAN_WRITE) return;
    state.impCloseRef = null;
    showModal({
      title: "关闭改善单",
      boxClass: "is-form",
      build: function (bd) {
        bd.appendChild(el("p", "tcc-confirm-text",
          "关闭必须填写结论（有效 / 无效 / 约束已转移等）；关闭后不可再修改、不可重复关闭。"));
        bd.appendChild(impTarget(row));

        var form = el("form", "form-grid");
        form.setAttribute("novalidate", "");
        form.addEventListener("submit", function (ev) {
          ev.preventDefault();
          submitCloseImprovement(row);
        });
        var w = fieldWrap("conclusion", "关闭结论", true, true);
        var ta = makeTextarea("inp tcc-ta");
        ta.rows = 3;
        ta.placeholder = "例如：有效：约束排队天数由 6 天降到 2 天 / 无效：约束未变化 / 约束已转移";
        state.impCloseRef = ta;
        w.appendChild(ta);
        form.appendChild(w);
        bd.appendChild(form);
      },
      buttons: [
        { label: "取消", cls: "btn", onClick: function () { closeModal(); } },
        { label: "确认关闭", cls: "btn primary", onClick: function () { submitCloseImprovement(row); } }
      ]
    });
  }

  function submitCloseImprovement(row) {
    if (state.modal.busy || !CAN_WRITE) return;
    var conclusion = readVal(state.impCloseRef);
    clearModalError();
    clearFieldErrors($("tccModalBd"));
    setModalBusy(true);
    api("POST", IMP_API + encodeURIComponent(String(row.id)) + "/close/", {
      conclusion: conclusion
    }).then(function (res) {
      setModalBusy(false);
      if (!res) { setModalError(errorText(null)); return; }
      if (!res.ok) {
        var msg = errorText(res);
        setModalError(msg);
        if (res.status === 400) markFieldErrors($("tccModalBd"), msg);
        else showError(msg);
        return;
      }
      closeModal(true);
      hideError();
      loadImprovements();
    });
  }

  /* ---------- open↔done 状态切换（PATCH 部分更新） ---------- */
  function toggleImprovementStatus(row) {
    if (!CAN_WRITE || state.imp.mutating) return;
    if (row.status !== "open" && row.status !== "done") return;
    var next = row.status === "open" ? "done" : "open";
    state.imp.mutating = true;
    api("PATCH", IMP_API + encodeURIComponent(String(row.id)) + "/", { status: next })
      .then(function (res) {
        state.imp.mutating = false;
        if (!res) { showError(errorText(null)); return; }
        if (!res.ok) { showError(errorText(res)); return; }
        hideError();
        loadImprovements();
      });
  }

  /* ======================================================================
   * M6 约束转移（仅管理层；9 字段 > 8 → .is-sheet，ui_spec §3.3）
   * ====================================================================== */
  function openTransfer(row) {
    if (!CAN_WRITE || !CAN_MANAGE_PRIMARY) return;
    if (row.status === "closed") return;
    state.transferRefs = {};
    showModal({
      title: "转移约束档案",
      boxClass: "is-sheet",
      build: function (bd) {
        bd.appendChild(el("p", "tcc-confirm-text",
          "转移会：① 关闭旧档（必填关闭原因）② 在同一车间开新档 ③ 默认新档立即生效并设为主约束 ④ 旧档下未完成（open）的改善单改挂新档，done / closed 留旧档做历史。"));
        bd.appendChild(confirmTarget(row));

        var form = el("form", "form-grid");
        form.setAttribute("novalidate", "");
        form.addEventListener("submit", function (ev) {
          ev.preventDefault();
          submitTransfer(row);
        });

        var w1 = fieldWrap("new_object_type", "新约束对象类型", true, false);
        var otSel = makeSelect("inp", OBJECT_OPTIONS, "请选择对象类型");
        state.transferRefs.new_object_type = otSel;
        w1.appendChild(otSel);
        form.appendChild(w1);

        var w2 = fieldWrap("new_constraint_type", "新约束类型", true, false);
        var ctSel = makeSelect("inp", CONSTRAINT_OPTIONS, "请选择约束类型");
        state.transferRefs.new_constraint_type = ctSel;
        w2.appendChild(ctSel);
        form.appendChild(w2);

        var w3 = fieldWrap("new_object_ref", "新约束对象", true, false);
        var refInp = makeInput("text", "inp");
        refInp.maxLength = 128;
        refInp.placeholder = "机台编号 / 工位名 / 班组名 / 规则名";
        state.transferRefs.new_object_ref = refInp;
        w3.appendChild(refInp);
        form.appendChild(w3);

        var w4 = fieldWrap("review_on", "新约束复核日", true, false);
        var dateInp = makeInput("date", "inp");
        state.transferRefs.review_on = dateInp;
        w4.appendChild(dateInp);
        form.appendChild(w4);

        var w5 = fieldWrap("status", "新档状态", false, false);
        var stSel = makeSelect("inp", [
          { value: "active", label: "立即生效并设为主约束（默认）" },
          { value: "draft", label: "草稿（暂不设主，需另确认）" }
        ], null);
        stSel.value = "active";
        state.transferRefs.status = stSel;
        w5.appendChild(stSel);
        form.appendChild(w5);

        var w6 = fieldWrap("buffer_hours", "缓冲标准工时（小时）", false, false);
        var bufInp = makeInput("number", "inp");
        bufInp.step = "0.01";
        bufInp.min = "8";
        bufInp.placeholder = "默认 12（1.5 个班次）";
        state.transferRefs.buffer_hours = bufInp;
        w6.appendChild(bufInp);
        w6.appendChild(el("small", "tcc-field-hint",
          "不填按初值 12 小时（1.5 个班次）重设，不继承旧档；下限 8 小时。"));
        form.appendChild(w6);

        var w7 = fieldWrap("close_reason", "关闭旧档原因", true, true);
        var cr = makeTextarea("inp tcc-ta");
        cr.rows = 2;
        cr.placeholder = "旧约束为什么不再是约束（被打破 / 转移 / 重判 / 数据修正）";
        state.transferRefs.close_reason = cr;
        w7.appendChild(cr);
        form.appendChild(w7);

        var w8 = fieldWrap("rationale", "新约束判定依据", true, true);
        var ra = makeTextarea("inp tcc-ta");
        ra.rows = 2;
        ra.placeholder = "负荷读数或队列读数（写明来源），如：质检包装台待料队列 7 批";
        state.transferRefs.rationale = ra;
        w8.appendChild(ra);
        form.appendChild(w8);

        var w9 = fieldWrap("remark", "备注", false, true);
        var rm = makeTextarea("inp tcc-ta");
        rm.rows = 2;
        rm.placeholder = "可选：补充说明";
        state.transferRefs.remark = rm;
        w9.appendChild(rm);
        form.appendChild(w9);

        bd.appendChild(form);
      },
      buttons: [
        { label: "取消", cls: "btn", onClick: function () { closeModal(); } },
        { label: "确认转移", cls: "btn primary", onClick: function () { submitTransfer(row); } }
      ]
    });
  }

  function submitTransfer(row) {
    if (state.modal.busy || !CAN_WRITE || !CAN_MANAGE_PRIMARY) return;
    var refs = state.transferRefs || {};
    var payload = {
      new_object_type: readVal(refs.new_object_type),
      new_object_ref: readVal(refs.new_object_ref),
      new_constraint_type: readVal(refs.new_constraint_type),
      rationale: readVal(refs.rationale),
      review_on: readVal(refs.review_on),
      close_reason: readVal(refs.close_reason),
      status: readVal(refs.status) || "active"
    };
    var buf = readVal(refs.buffer_hours);
    if (buf !== "") payload.buffer_hours = buf;
    var remark = readVal(refs.remark);
    if (remark !== "") payload.remark = remark;

    clearModalError();
    clearFieldErrors($("tccModalBd"));
    setModalBusy(true);
    api("POST", API + encodeURIComponent(String(row.id)) + "/transfer/", payload)
      .then(function (res) {
        setModalBusy(false);
        if (!res) {
          setModalError(errorText(null));
          return;
        }
        if (!res.ok) {
          /* 含 403 transfer_forbidden：后端 message 原样显示在弹窗与页内横幅 */
          var msg = errorText(res);
          setModalError(msg);
          if (res.status === 400) markFieldErrors($("tccModalBd"), msg);
          else showError(msg);
          return;
        }
        closeModal(true);
        hideError();
        state.page = 1;
        load();
        loadImprovements();
        refreshConstraintOptions();
        showTransferResult(res.body || {});
      });
  }

  function descItem(dl, label, value) {
    var box = el("div");
    box.appendChild(el("dt", null, label));
    var dd = el("dd");
    if (typeof value === "string") dd.textContent = value;
    else if (value) dd.appendChild(value);
    box.appendChild(dd);
    dl.appendChild(box);
    return dd;
  }

  function descValue(nodes) {
    var span = el("span", "tcc-res-value");
    (nodes || []).forEach(function (n) {
      if (n) span.appendChild(n);
    });
    return span;
  }

  function showTransferResult(data) {
    var oldR = data.old && typeof data.old === "object" ? data.old : {};
    var newR = data.new && typeof data.new === "object" ? data.new : {};
    var moved = Number(data.moved_improvements) || 0;
    showModal({
      title: "约束转移完成",
      boxClass: "is-form",
      build: function (bd) {
        var ok = el("div", "banner ok");
        var ico = el("span", "material-symbols-outlined", "check_circle");
        ico.setAttribute("aria-hidden", "true");
        ok.appendChild(ico);
        ok.appendChild(el("span", null,
          "旧档已关闭，新档已创建" +
          (data.new_is_primary ? "并设为主约束" : "（草稿，尚未设主）") +
          "；已移动 " + moved + " 张未完成（open）改善单到新档。"));
        bd.appendChild(ok);

        if (data.warning) {
          var warn = el("div", "banner warn");
          var wico = el("span", "material-symbols-outlined", "warning");
          wico.setAttribute("aria-hidden", "true");
          warn.appendChild(wico);
          warn.appendChild(el("span", null, String(data.warning)));
          bd.appendChild(warn);
        }

        var dl = el("dl", "desc-list tcc-result");

        var newBadge = el("span", "badge " + (STATUS_BADGE[newR.status] || "mute"),
          newR.status_display || STATUS_LABEL[newR.status] || newR.status || "—");
        var newNodes = [
          el("span", "tcc-confirm-ref",
            "#" + (newR.id !== undefined && newR.id !== null ? newR.id : "—") + " " + (newR.object_ref || "—")),
          newBadge
        ];
        if (data.new_is_primary) newNodes.push(el("span", "badge info", "主约束"));
        newNodes.push(el("span", "tcc-muted",
          (newR.object_type_display || OBJECT_TYPE_LABEL[newR.object_type] || newR.object_type || "—") +
          " · " +
          (newR.constraint_type_display || CONSTRAINT_TYPE_LABEL[newR.constraint_type] || newR.constraint_type || "—") +
          " · " + (newR.workshop_display || workshopLabel(newR.workshop))));
        descItem(dl, "新档（同车间）", descValue(newNodes));

        var oldNodes = [
          el("span", "tcc-confirm-ref",
            "#" + (oldR.id !== undefined && oldR.id !== null ? oldR.id : "—") + " " + (oldR.object_ref || "—")),
          el("span", "badge mute", oldR.status_display || "已关闭")
        ];
        descItem(dl, "旧档（已关闭，保留可查）", descValue(oldNodes));

        descItem(dl, "关闭旧档原因", oldR.close_reason || "—");
        descItem(dl, "移动的改善单", moved + " 张（旧档下 open 单改挂新档；done / closed 留旧档做历史）");

        var primaryText = (data.old_was_primary ? "旧档原为主约束" : "旧档原非主约束") +
          "；" + (data.new_is_primary ? "新档已设为主约束" : "新档未设主约束");
        var demoted = Array.isArray(data.demoted_primary_ids) ? data.demoted_primary_ids : [];
        if (demoted.length) primaryText += "；已降级原主约束 #" + demoted.join("、#");
        descItem(dl, "主约束变化", primaryText);

        bd.appendChild(dl);
      },
      buttons: [
        { label: "知道了", cls: "btn primary", onClick: function () { closeModal(); } }
      ]
    });
  }

  /* ---------- 动态表单控件（统一显式 autocomplete="off"） ---------- */
  function makeInput(type, cls) {
    var node = document.createElement("input");
    node.setAttribute("autocomplete", "off");
    if (type) node.type = type;
    if (cls) node.className = cls;
    return node;
  }

  function makeTextarea(cls) {
    var node = document.createElement("textarea");
    node.setAttribute("autocomplete", "off");
    if (cls) node.className = cls;
    return node;
  }

  function fieldWrap(key, labelText, required, full) {
    var wrap = el("div", "field" + (full ? " full" : ""));
    wrap.setAttribute("data-field", key);
    var lab = el("span", null, labelText);
    if (required) lab.appendChild(el("i", "req", "*"));
    wrap.appendChild(lab);
    return wrap;
  }

  function readVal(node) {
    return node ? String(node.value === null || node.value === undefined ? "" : node.value).trim() : "";
  }

  /* ---------- 弹窗通用外壳 ---------- */
  function modalErrBanner() {
    var banner = el("div", "banner err");
    banner.id = "tccModalErr";
    banner.setAttribute("role", "alert");
    banner.hidden = true;
    var icon = el("span", "material-symbols-outlined", "error");
    icon.setAttribute("aria-hidden", "true");
    banner.appendChild(icon);
    var txt = el("span");
    txt.id = "tccModalErrText";
    banner.appendChild(txt);
    return banner;
  }

  function setModalError(msg) {
    var banner = $("tccModalErr");
    if (!banner) return;
    $("tccModalErrText").textContent = msg;
    banner.hidden = false;
  }

  function clearModalError() {
    var banner = $("tccModalErr");
    if (banner) banner.hidden = true;
  }

  function setModalBusy(busy) {
    state.modal.busy = !!busy;
    var buttons = $("tccModalFt").querySelectorAll("button");
    for (var i = 0; i < buttons.length; i++) buttons[i].disabled = !!busy;
    $("tccModalBox").setAttribute("aria-busy", busy ? "true" : "false");
  }

  function clearFieldErrors(scope) {
    if (!scope) return;
    var fields = scope.querySelectorAll(".field.has-err");
    for (var i = 0; i < fields.length; i++) fields[i].classList.remove("has-err");
  }

  function markFieldErrors(scope, msg) {
    if (!scope) return;
    clearFieldErrors(scope);
    var parts = String(msg || "").split("；");
    for (var i = 0; i < parts.length; i++) {
      var part = parts[i];
      var idx = part.indexOf(":");
      if (idx <= 0) continue;
      var key = part.slice(0, idx).trim();
      if (!/^[a-z_]+$/.test(key)) continue;
      var node = scope.querySelector('.field[data-field="' + key + '"]');
      if (node) node.classList.add("has-err");
    }
  }

  function showModal(opts) {
    var modal = $("tccModal");
    state.modal.open = true;
    state.modal.busy = false;
    state.modal.lastFocus = document.activeElement;
    $("tccModalBox").className = "modal-box " + (opts.boxClass || "is-form");
    $("tccModalTitle").textContent = opts.title || "";

    var bd = $("tccModalBd");
    clear(bd);
    bd.appendChild(modalErrBanner());
    if (opts.build) opts.build(bd);

    var ft = $("tccModalFt");
    clear(ft);
    (opts.buttons || []).forEach(function (opt) {
      var b = el("button", opt.cls || "btn", opt.label);
      b.type = "button";
      b.addEventListener("click", function () { opt.onClick(b); });
      ft.appendChild(b);
    });

    modal.hidden = false;
    modal.setAttribute("aria-hidden", "false");
    var first = bd.querySelector("input, select, textarea");
    if (!first) first = ft.querySelector("button");
    if (first) first.focus();
  }

  function closeModal(force) {
    if (state.modal.busy && force !== true) return;
    var modal = $("tccModal");
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    modal.setAttribute("aria-hidden", "true");
    state.modal.open = false;
    state.modal.busy = false;
    clear($("tccModalBd"));
    clear($("tccModalFt"));
    var last = state.modal.lastFocus;
    state.modal.lastFocus = null;
    if (last && typeof last.focus === "function") {
      try { last.focus(); } catch (e) { /* 焦点恢复失败不影响操作 */ }
    }
  }

  /* ---------- 新建约束档案 ---------- */
  function openCreate() {
    if (!CAN_WRITE) return;
    state.createRefs = {};
    showModal({
      title: "新建约束档案",
      /* 9 个字段 > 8：按 ui_spec §3.3 用居中宽浮层 .is-sheet（非 .is-form） */
      boxClass: "is-sheet",
      build: function (bd) {
        var form = el("form", "form-grid");
        form.setAttribute("novalidate", "");
        form.addEventListener("submit", function (ev) {
          ev.preventDefault();
          submitCreate();
        });

        var w1 = fieldWrap("workshop", "车间", true, false);
        var wsSel = makeSelect("inp", WORKSHOPS.map(function (x) {
          return { value: x.code, label: x.label };
        }), "请选择车间");
        if (!WORKSHOPS.length) wsSel.disabled = true;
        state.createRefs.workshop = wsSel;
        w1.appendChild(wsSel);
        form.appendChild(w1);

        var w2 = fieldWrap("object_type", "约束对象类型", true, false);
        var otSel = makeSelect("inp", OBJECT_OPTIONS, "请选择对象类型");
        state.createRefs.object_type = otSel;
        w2.appendChild(otSel);
        form.appendChild(w2);

        var w3 = fieldWrap("object_ref", "约束对象", true, false);
        var refInp = makeInput("text", "inp");
        refInp.maxLength = 128;
        refInp.placeholder = "机台编号 / 工位名 / 班组名 / 规则名";
        state.createRefs.object_ref = refInp;
        w3.appendChild(refInp);
        form.appendChild(w3);

        var w4 = fieldWrap("constraint_type", "约束类型", true, false);
        var ctSel = makeSelect("inp", CONSTRAINT_OPTIONS, "请选择约束类型");
        state.createRefs.constraint_type = ctSel;
        w4.appendChild(ctSel);
        form.appendChild(w4);

        var w5 = fieldWrap("review_on", "复核日", true, false);
        var dateInp = makeInput("date", "inp");
        state.createRefs.review_on = dateInp;
        w5.appendChild(dateInp);
        form.appendChild(w5);

        var w6 = fieldWrap("buffer_hours", "缓冲标准工时（小时）", false, false);
        var bufInp = makeInput("number", "inp");
        bufInp.step = "0.01";
        bufInp.min = "8";
        bufInp.value = "12";
        state.createRefs.buffer_hours = bufInp;
        w6.appendChild(bufInp);
        w6.appendChild(el("small", "tcc-field-hint",
          "不填按 12 小时（1.5 个班次）；下限 8 小时（1 个班次）。"));
        form.appendChild(w6);

        var w7 = fieldWrap("rationale", "判定依据", true, true);
        var ta = makeTextarea("inp tcc-ta");
        ta.rows = 3;
        ta.placeholder = "负荷读数或队列读数（写明来源与数值）；未判类型不得建档";
        state.createRefs.rationale = ta;
        w7.appendChild(ta);
        form.appendChild(w7);

        var w8 = fieldWrap("status", "建档状态", true, false);
        var stSel = makeSelect("inp", [
          { value: "draft", label: "草稿（默认，等待人工确认）" },
          { value: "active", label: "立即生效（本次请求即人工确认）" }
        ], null);
        stSel.value = "draft";
        state.createRefs.status = stSel;
        w8.appendChild(stSel);
        form.appendChild(w8);

        var w9 = fieldWrap("remark", "备注", false, false);
        var ta2 = makeTextarea("inp tcc-ta");
        ta2.rows = 2;
        ta2.placeholder = "可选：补充说明";
        state.createRefs.remark = ta2;
        w9.appendChild(ta2);
        form.appendChild(w9);

        bd.appendChild(form);
      },
      buttons: [
        { label: "取消", cls: "btn", onClick: function () { closeModal(); } },
        { label: "提交建档", cls: "btn primary", onClick: function () { submitCreate(); } }
      ]
    });
  }

  function submitCreate() {
    if (state.modal.busy || !CAN_WRITE) return;
    var refs = state.createRefs || {};
    var payload = {
      workshop: readVal(refs.workshop),
      object_type: readVal(refs.object_type),
      object_ref: readVal(refs.object_ref),
      constraint_type: readVal(refs.constraint_type),
      rationale: readVal(refs.rationale),
      review_on: readVal(refs.review_on),
      status: readVal(refs.status) || "draft"
    };
    var buf = readVal(refs.buffer_hours);
    if (buf !== "") payload.buffer_hours = buf;
    var remark = readVal(refs.remark);
    if (remark !== "") payload.remark = remark;

    clearModalError();
    clearFieldErrors($("tccModalBd"));
    setModalBusy(true);
    api("POST", API, payload).then(function (res) {
      setModalBusy(false);
      if (!res) {
        setModalError(errorText(null));
        return;
      }
      if (!res.ok) {
        var msg = errorText(res);
        setModalError(msg);
        if (res.status === 400) markFieldErrors($("tccModalBd"), msg);
        else showError(msg);
        return;
      }
      closeModal(true);
      hideError();
      state.page = 1;
      load();
      refreshConstraintOptions();
    });
  }

  /* ---------- 确认 / 设为主约束（二次确认，.is-confirm） ---------- */
  function confirmTarget(row) {
    var box = el("div", "tcc-confirm-target");
    box.appendChild(el("span", "badge " + (STATUS_BADGE[row.status] || "mute"),
      row.status_display || STATUS_LABEL[row.status] || row.status || "—"));
    box.appendChild(el("span", "tcc-confirm-ref", row.object_ref || "—"));
    box.appendChild(el("span", "tcc-muted",
      (row.object_type_display || OBJECT_TYPE_LABEL[row.object_type] || row.object_type || "—") +
      " · " + (row.workshop_display || workshopLabel(row.workshop))));
    return box;
  }

  function openConfirm(row, kind) {
    if (!CAN_WRITE) return;
    if (kind === "primary" && !CAN_MANAGE_PRIMARY) return;
    var isPrimary = kind === "primary";
    showModal({
      title: isPrimary ? "设为主约束" : "确认约束生效",
      boxClass: "is-confirm",
      build: function (bd) {
        bd.appendChild(el("p", "tcc-confirm-text", isPrimary
          ? "设为主约束会修改全厂唯一的主约束：若已有其他主约束，会在同一事务中先降级旧主再升级本条。"
          : "草稿尚未生效。确认后将记录确认人与确认时间，约束立即生效。"));
        bd.appendChild(confirmTarget(row));
        if (isPrimary) {
          bd.appendChild(el("p", "tcc-confirm-note",
            "仅管理层（不限车间的角色）可操作；无权限时服务端会拒绝并在此显示原因。"));
        }
      },
      buttons: [
        { label: "取消", cls: "btn", onClick: function () { closeModal(); } },
        {
          label: isPrimary ? "设为主约束" : "确认生效",
          cls: "btn primary",
          onClick: function () { submitConfirm(row, kind); }
        }
      ]
    });
  }

  function submitConfirm(row, kind) {
    if (state.modal.busy) return;
    var url = API + encodeURIComponent(String(row.id)) + "/" +
      (kind === "primary" ? "primary" : "confirm") + "/";
    clearModalError();
    setModalBusy(true);
    api("POST", url, {}).then(function (res) {
      setModalBusy(false);
      if (!res) {
        var m0 = errorText(null);
        setModalError(m0);
        showError(m0);
        return;
      }
      if (!res.ok) {
        /* 含 403 primary_forbidden：后端 message 原样展示，不静默 */
        var msg = errorText(res);
        setModalError(msg);
        showError(msg);
        return;
      }
      closeModal(true);
      hideError();
      load();
      refreshConstraintOptions();
    });
  }

  /* ---------- 关闭（必填 close_reason） ---------- */
  function openClose(row) {
    if (!CAN_WRITE) return;
    state.closeRef = null;
    showModal({
      title: "关闭约束档案",
      boxClass: "is-form",
      build: function (bd) {
        var noteText = "关闭必须填写原因（被打破 / 转移 / 重判 / 数据修正等）；" +
          "关闭后该档案不可重开，也不能再确认生效或设为主约束。" +
          (row.is_primary ? "当前是主约束，关闭后会同时清除主约束标记（系统不会自动提拔新主）。" : "");
        bd.appendChild(el("p", "tcc-confirm-text", noteText));
        bd.appendChild(confirmTarget(row));

        var form = el("form", "form-grid");
        form.setAttribute("novalidate", "");
        form.addEventListener("submit", function (ev) {
          ev.preventDefault();
          submitClose(row);
        });
        var w = fieldWrap("close_reason", "关闭原因", true, true);
        var ta = makeTextarea("inp tcc-ta");
        ta.rows = 3;
        ta.placeholder = "例如：约束被打破 / 约束转移 / 重新判定 / 数据修正";
        state.closeRef = ta;
        w.appendChild(ta);
        form.appendChild(w);
        bd.appendChild(form);
      },
      buttons: [
        { label: "取消", cls: "btn", onClick: function () { closeModal(); } },
        { label: "确认关闭", cls: "btn primary", onClick: function () { submitClose(row); } }
      ]
    });
  }

  function submitClose(row) {
    if (state.modal.busy) return;
    var reason = readVal(state.closeRef);
    clearModalError();
    clearFieldErrors($("tccModalBd"));
    setModalBusy(true);
    api("POST", API + encodeURIComponent(String(row.id)) + "/close/", {
      close_reason: reason
    }).then(function (res) {
      setModalBusy(false);
      if (!res) { setModalError(errorText(null)); return; }
      if (!res.ok) {
        var msg = errorText(res);
        setModalError(msg);
        if (res.status === 400) markFieldErrors($("tccModalBd"), msg);
        else showError(msg);
        return;
      }
      closeModal(true);
      hideError();
      load();
      refreshConstraintOptions();
    });
  }

  /* ======================================================================
   * 只读 TOC 视图：M2b 约束前缓冲 + 绳 A2 负荷锚
   *   · 两个接口只读、独立取数，失败只在各自 panel 内提示，不覆盖主列表；
   *   · null 一律显示「—」，不按 0 计；
   *   · 绳 A2 当前恒 available=false：只展示 reason + required + 公式 + a_default，
   *     不画 PL 末端日 / 投料日 / 承诺交期等任何结果数字。
   * ====================================================================== */
  var COLOR_TEXT = { green: "绿", yellow: "黄", red: "红", black: "黑" };

  function fmtIntVal(v) {
    if (v === null || v === undefined || v === "") return "—";
    var n = Number(v);
    return isFinite(n) ? String(n) : "—";
  }

  function fmtPctVal(v) {
    if (v === null || v === undefined || v === "") return "—";
    var n = Number(v);
    if (!isFinite(n)) return "—";
    return (n * 100).toFixed(1) + "%";
  }

  function fmtHoursVal(v) {
    if (v === null || v === undefined || v === "") return "—";
    var n = Number(v);
    return isFinite(n) ? n.toFixed(2) : "—";
  }

  function fmtAsOf(iso) {
    if (!iso) return "—";
    var s = String(iso);
    return s.length >= 16 ? s.slice(0, 16).replace("T", " ") : s;
  }

  function roQuery() {
    return state.filters.workshop
      ? "?workshop=" + encodeURIComponent(state.filters.workshop) : "";
  }

  function roBanner(cls, icon, text) {
    var b = el("div", "banner " + cls);
    var ic = el("span", "material-symbols-outlined", icon);
    ic.setAttribute("aria-hidden", "true");
    b.appendChild(ic);
    b.appendChild(el("span", null, text));
    return b;
  }

  function roGaps(gaps) {
    var list = (gaps || []).filter(function (g) { return !!g; });
    if (!list.length) return null;
    var frag = document.createDocumentFragment();
    frag.appendChild(el("p", "tcc-ro-subhd", "数据缺口 / 口径说明（如实列出）"));
    var ul = el("ul", "tcc-ro-gaps");
    list.forEach(function (g) { ul.appendChild(el("li", null, g)); });
    frag.appendChild(ul);
    return frag;
  }

  function addRoDesc(dl, label, value) {
    var row = el("div");
    row.appendChild(el("dt", null, label));
    row.appendChild(el("dd", null,
      value === null || value === undefined || value === "" ? "—" : String(value)));
    dl.appendChild(row);
  }

  function roConstraintLine(c) {
    var box = el("div", "tcc-ro-constraint");
    box.appendChild(el("span", "badge info", "主约束"));
    box.appendChild(el("span", "tcc-ro-ref", c.object_ref || "—"));
    var parts = [];
    if (c.object_type_display) parts.push(c.object_type_display);
    if (c.constraint_type_display) parts.push(c.constraint_type_display);
    if (c.workshop_display) parts.push(c.workshop_display);
    box.appendChild(el("span", "tcc-muted", parts.join(" · ") || "—"));
    if (c.buffer_hours !== undefined && c.buffer_hours !== null) {
      box.appendChild(el("span", "badge mute", "缓冲 " + fmtHoursVal(c.buffer_hours) + " h"));
    }
    return box;
  }

  /* ---------- M2b 约束前缓冲 ---------- */
  function renderM2bError(msg) {
    var body = $("tccM2bBody");
    clear(body);
    body.appendChild(roBanner("err", "error", "约束前缓冲加载失败：" + msg));
  }

  function renderM2b(d) {
    var body = $("tccM2bBody");
    clear(body);
    $("tccM2bNote").textContent = "只读 · 只针对主约束 · 数据时刻 " + fmtAsOf(d.as_of);

    if (d.available !== true) {
      body.appendChild(roBanner("mute", "info",
        d.reason || "约束前缓冲当前不可用（available=false）"));
      if (d.constraint) body.appendChild(roConstraintLine(d.constraint));
      var restGaps = ((d.summary && d.summary.data_gaps) || []).filter(function (g) {
        return g && g !== d.reason;
      });
      var gaps0 = roGaps(restGaps);
      if (gaps0) body.appendChild(gaps0);
      return;
    }

    if (d.constraint) body.appendChild(roConstraintLine(d.constraint));
    var s = d.summary || {};
    var color = s.color;
    var colorTxt = color ? (COLOR_TEXT[color] || color) : "—";
    var grid = el("div", "stat-grid tcc-stats");
    grid.appendChild(statCard(
      "缓冲消耗", fmtPctVal(s.buffer_consumed),
      "颜色 " + colorTxt + (s.color_basis ? " · " + s.color_basis : "")));
    grid.appendChild(statCard(
      "约束前在制标准工时", fmtHoursVal(s.pre_constraint_wip_hours),
      "排队 " + fmtIntVal(s.pre_constraint_wip_count) + " 张 · 可算 " +
      fmtIntVal(s.computable_wip_count) + " / 不可算 " + fmtIntVal(s.uncomputable_wip_count)));
    grid.appendChild(statCard(
      "缓冲标准工时", fmtHoursVal(s.buffer_hours),
      "取 M1 主约束 buffer_hours"));
    grid.appendChild(statCard(
      "相关派工单", fmtIntVal(s.related_total),
      "加工中 " + fmtIntVal(s.running_count) + " · 已完工 " + fmtIntVal(s.completed_count)));
    body.appendChild(grid);

    var desc = el("dl", "desc-list tcc-ro-desc");
    addRoDesc(desc, "计算公式", (d.meta && d.meta.formula) || "—");
    addRoDesc(desc, "统计口径", (d.meta && d.meta.semantics) || "—");
    body.appendChild(desc);

    var gaps = roGaps(s.data_gaps);
    if (gaps) body.appendChild(gaps);
  }

  function loadM2b() {
    var seq = ++m2bSeq;
    api("GET", M2B_API + roQuery()).then(function (res) {
      if (seq !== m2bSeq) return;
      if (!res) { renderM2bError(errorText(null)); return; }
      if (!res.ok) { renderM2bError(errorText(res)); return; }
      if (!res.body || typeof res.body !== "object") {
        renderM2bError(errorText({ status: 0, body: null }));
        return;
      }
      renderM2b(res.body);
    });
  }

  /* ---------- 绳 A2 负荷锚 ---------- */
  function renderA2Error(msg) {
    var body = $("tccA2Body");
    clear(body);
    body.appendChild(roBanner("err", "error", "绳 A2 负荷锚加载失败：" + msg));
  }

  function renderA2(d) {
    var body = $("tccA2Body");
    clear(body);
    $("tccA2Note").textContent = "只读 · 口径不成立不硬上 · 数据时刻 " + fmtAsOf(d.as_of);

    var available = d.available === true;
    body.appendChild(roBanner(available ? "ok" : "mute",
      available ? "check_circle" : "info",
      d.reason || (available ? "绳 A2 负荷锚可用" : "绳 A2 负荷锚当前不可用（available=false）")));

    if (d.primary_constraint) body.appendChild(roConstraintLine(d.primary_constraint));

    var desc = el("dl", "desc-list tcc-ro-desc");
    addRoDesc(desc, "公式", d.formula);
    addRoDesc(desc, "默认 a", d.a_default === null || d.a_default === undefined
      ? "—" : String(d.a_default));
    addRoDesc(desc, "结果说明", d.result_note);
    body.appendChild(desc);

    var req = d.required || [];
    if (req.length) {
      body.appendChild(el("p", "tcc-ro-subhd",
        "依赖条件（required · 三项全部具备前 available 保持 false）"));
      var ul = el("ul", "tcc-ro-req");
      req.forEach(function (item) {
        if (!item) return;
        var li = el("li", "tcc-ro-req-item");
        var main = el("div", "tcc-ro-req-main");
        var present = item.present === true;
        main.appendChild(el("span", "badge " + (present ? "ok" : "mute"),
          present ? "已具备" : "缺失"));
        main.appendChild(el("span", null, item.label || item.key || "—"));
        li.appendChild(main);
        if (item.note) li.appendChild(el("div", "tcc-ro-req-note", item.note));
        ul.appendChild(li);
      });
      body.appendChild(ul);
    }
  }

  function loadA2() {
    var seq = ++a2Seq;
    api("GET", A2_API + roQuery()).then(function (res) {
      if (seq !== a2Seq) return;
      if (!res) { renderA2Error(errorText(null)); return; }
      if (!res.ok) { renderA2Error(errorText(res)); return; }
      if (!res.body || typeof res.body !== "object") {
        renderA2Error(errorText({ status: 0, body: null }));
        return;
      }
      renderA2(res.body);
    });
  }

  function loadReadonlyViews() {
    loadM2b();
    loadA2();
  }

  /* ---------- 事件绑定与启动 ---------- */
  $("tccModalMask").addEventListener("click", function () { closeModal(); });
  $("tccModalX").addEventListener("click", function () { closeModal(); });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && state.modal.open) {
      ev.preventDefault();
      closeModal();
    }
  });

  $("tccRefresh").addEventListener("click", function () {
    if (!state.busy) load();
    if (!state.imp.busy) loadImprovements();
    refreshConstraintOptions();
    loadReadonlyViews();
  });
  $("tccNew").addEventListener("click", openCreate);
  $("tccEmptyNew").addEventListener("click", openCreate);
  $("tccNewImp").addEventListener("click", function () { openCreateImprovement(); });
  $("tccImpPrev").addEventListener("click", function () {
    if (state.imp.busy || state.imp.page <= 1) return;
    state.imp.page -= 1;
    loadImprovements();
  });
  $("tccImpNext").addEventListener("click", function () {
    if (state.imp.busy) return;
    state.imp.page += 1;
    loadImprovements();
  });
  $("tccPrev").addEventListener("click", function () {
    if (state.busy || state.page <= 1) return;
    state.page -= 1;
    load();
  });
  $("tccNext").addEventListener("click", function () {
    if (state.busy) return;
    state.page += 1;
    load();
  });

  renderScope();
  renderFilterBar();
  renderImpBar();
  syncWriteUi();
  refreshConstraintOptions();
  load();
  loadImprovements();
  loadReadonlyViews();
})();
