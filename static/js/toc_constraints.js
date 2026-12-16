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

   ## 口径纪律（与按单缓冲页同一套）
   1. 空态是常态：count=0 且无筛选时展示「还没有约束档案」+ 新建入口，
      不编造默认约束，不拿 0 条冒充有数据；
   2. 权限与校验以接口为准：失败时把后端 message 原样放进 .banner.err，
      不清屏、不静默；403（含 primary_forbidden）必须可读；
   3. 汇总栏只读接口下发的 summary（active_count / primary_present /
      pending_primary / note），不在前端自己推导「有没有主约束」；
   4. XSS：全部 createElement / textContent，不拼 innerHTML；
   5. 动态输入控件一律显式 autocomplete="off"（全站约定，防密码管理器误填）。
   ========================================================================== */
(function () {
  "use strict";

  var API = "/api/v1/mes/toc-constraints/";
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

  var state = {
    seq: 0,
    page: 1,
    filters: { status: "", constraint_type: "", object_type: "", workshop: "" },
    data: null,
    busy: false,
    modal: { open: false, busy: false, lastFocus: null },
    createRefs: null,
    closeRef: null
  };

  var filterSelects = {};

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
  }

  function syncClearBtn() {
    var b = $("tccClearFilter");
    if (b) b.hidden = !hasFilter();
  }

  function makeSelect(cls, options, placeholder) {
    var s = document.createElement("select");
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

  function buildRow(r) {
    var tr = el("tr");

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

    /* 操作：按权限与实际状态显示（后端仍会再校验） */
    var tdActs = el("td", "acts");
    var acts = el("div", "tcc-acts");
    if (CAN_WRITE) {
      if (r.status === "draft") {
        acts.appendChild(actionButton("确认", function () { openConfirm(r, "confirm"); }));
      } else if (r.status === "active" && !r.is_primary && CAN_MANAGE_PRIMARY) {
        acts.appendChild(actionButton("设为主约束", function () { openConfirm(r, "primary"); }));
      }
      if (r.status !== "closed") {
        acts.appendChild(actionButton("关闭", function () { openClose(r); }));
      }
    }
    if (!acts.children.length) acts.appendChild(el("span", "tcc-muted", "—"));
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
    });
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
  });
  $("tccNew").addEventListener("click", openCreate);
  $("tccEmptyNew").addEventListener("click", openCreate);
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
  syncWriteUi();
  load();
})();
