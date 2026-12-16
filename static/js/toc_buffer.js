/* 按单缓冲 PB（TOC M2a）—— 独立页取数与渲染
   ==========================================================================
   接口：GET /api/v1/dashboard/toc-buffer[?workshop=<车间码>]
   口径/阈值/颜色/优先序/占比状态全部由后端下发，本文件**不重算、不补口径**：
     · 口径文字只用 meta.formula / meta.time_basis_note / meta.unit_note / meta.basis；
     · 颜色只用 row.color 与 summary.color_counts，不自己判「高/低」；
     · 排序只用后端给的 priority_rank（原样展示，不在前端做业务判断）；
     · 红单占比状态只认 red_ratio_status 四档，文案与 meta.thresholds 一致。

   ## 四条不变纪律（与生产大屏 / 报表同一套）
   1. null 显示「—」，绝不显示 0：penetration=null、red_ratio=null 都不是 0。
   2. 失败不清屏：刷新失败保留上一次成功的数据，顶部 .banner.err 常驻提示；
      从没成功过则显示可读错误 + 空态，不白屏。
   3. 空态是常态：has_data=false 时显眼展示「当前没有可计数的单」+ 排除原因
      分组（details 可展开看派工单号），这两块是当前最有信息量的内容。
   4. XSS：全部 textContent / createElement，不用 innerHTML。

   ## 主题与样式
   独立页外壳加载了 open_shared.css + app.css + toc_buffer.css；
   主题（html.dark）由 _theme_boot.html 首帧定好，本文件不碰主题。
   ========================================================================== */
(function () {
  "use strict";

  var API = "/api/v1/dashboard/toc-buffer";

  /* 车间码 → 中文（与 common/enums.py::Workshop 一致；未知码原样显示） */
  var WS_LABEL = {
    fabric: "制布", coating: "淋膜", flexo: "柔印",
    bag: "制袋", blown: "吹膜", print: "凹印", composite: "复合"
  };

  /* 颜色名与徽标变体：颜色语义由后端 color 字段给，这里只选现成的 .badge 变体 */
  var COLOR_LABEL = { green: "绿", yellow: "黄", red: "红", black: "黑" };
  var COLOR_BADGE = { green: "ok", yellow: "warn", red: "err", black: "tcb-black" };

  /* red_ratio_status 四档：与 meta.thresholds（3% ~ 10%，目标 5%）一致 */
  var RATIO_STATUS = {
    no_data: { label: "未知", badge: "mute" },
    below_target: { label: "低于下限", badge: "warn" },
    in_target: { label: "目标区间内", badge: "ok" },
    above_target: { label: "高于上限", badge: "err" }
  };

  /* 红单原因六码：与后端 summary.red_reason_counts 的固定键一致（顺序固定） */
  var RED_REASONS = [
    ["material_shortage", "缺料"],
    ["equipment_failure", "故障"],
    ["changeover", "换型"],
    ["waiting_material", "待料"],
    ["no_order", "无单"],
    ["planned_downtime", "计划停机"]
  ];

  var state = {
    workshop: readWorkshop(),   /* 当前筛选（空串 = 全部） */
    seq: 0,                     /* 请求序号：只认最后一次响应，防快速切换乱序覆盖 */
    data: null,                 /* 最近一次成功的响应体 */
    busy: false
  };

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

  function readWorkshop() {
    try {
      var v = new URLSearchParams(location.search).get("workshop");
      return v ? v.trim() : "";
    } catch (e) { return ""; }
  }

  function syncUrl() {
    try {
      var u = new URL(location.href);
      if (state.workshop) u.searchParams.set("workshop", state.workshop);
      else u.searchParams.delete("workshop");
      history.replaceState(null, "", u.pathname + u.search + u.hash);
    } catch (e) { /* 地址栏同步失败不影响页面数据 */ }
  }

  function wsLabel(code) {
    if (!code) return "—";
    return WS_LABEL[code] || code;
  }

  function num(v) {
    if (v === null || v === undefined || v === "") return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }

  function fmtInt(v) {
    var n = num(v);
    return n === null ? "—" : String(n);
  }

  function fmtH(v) {
    var n = num(v);
    return n === null ? "—" : n.toFixed(2);
  }

  function pct(v, digits) {
    var n = num(v);
    if (n === null) return "—";
    return (n * 100).toFixed(digits === undefined ? 1 : digits) + "%";
  }

  /* 阈值/比例短格式：0.3333 → 33.3%，0.03 → 3% */
  function pctShort(v) {
    var n = num(v);
    if (n === null) return "—";
    var s = (n * 100).toFixed(1);
    if (s.slice(-2) === ".0") s = s.slice(0, -2);
    return s + "%";
  }

  function pad2(n) { return n < 10 ? "0" + n : "" + n; }

  function fmtTime(iso) {
    if (!iso) return "—";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) +
      " " + pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }

  /* ---------- 页头 / 筛选 ---------- */
  function segBtn(code, label, active) {
    var b = el("button", "seg-btn" + (active ? " is-on" : ""), label);
    b.type = "button";
    b.setAttribute("data-workshop", code);
    b.setAttribute("aria-pressed", active ? "true" : "false");
    if (code) b.title = code;
    b.addEventListener("click", function () {
      if (state.workshop === code) return;
      state.workshop = code;
      syncUrl();
      load();
    });
    return b;
  }

  function renderFilter(d) {
    var scope = (d.meta && d.meta.scope) || {};
    var codes;
    if (scope.scope_full) codes = Object.keys(WS_LABEL);
    else codes = (scope.workshops || []).slice();
    if (state.workshop && codes.indexOf(state.workshop) < 0) codes.push(state.workshop);

    var host = $("tcbWorkshops");
    clear(host);
    host.appendChild(segBtn("", "全部", !state.workshop));
    codes.forEach(function (code) {
      host.appendChild(segBtn(code, wsLabel(code), state.workshop === code));
    });
    $("tcbFilter").hidden = !codes.length;

    var badge = $("tcbScopeBadge");
    if (scope.is_filtered) {
      badge.className = "badge info";
      badge.textContent = "车间 · " + wsLabel(scope.workshop);
    } else if (scope.scope_full) {
      badge.className = "badge mute";
      badge.textContent = "全厂";
    } else {
      badge.className = "badge mute";
      badge.textContent = "可见 " + codes.length + " 个车间";
    }
  }

  /* ---------- 口径与公式 ---------- */
  function scopeText(scope) {
    if (scope.is_filtered) {
      return "当前筛选：车间 " + wsLabel(scope.workshop) +
        (scope.workshop ? "（" + scope.workshop + "）" : "");
    }
    if (scope.scope_full) return "全厂（不限车间）";
    var list = scope.workshops || [];
    return list.length ? ("可见车间：" + list.map(wsLabel).join("、")) : "无可见车间";
  }

  function addDesc(dl, label, value) {
    var row = el("div");
    row.appendChild(el("dt", null, label));
    row.appendChild(el("dd", null, value || "—"));
    dl.appendChild(row);
  }

  function renderMeta(d) {
    var meta = d.meta || {};
    var dl = $("tcbMeta");
    clear(dl);
    addDesc(dl, "单位", meta.unit_note);
    addDesc(dl, "统计范围", scopeText(meta.scope || {}));
    addDesc(dl, "计算公式", meta.formula);
    addDesc(dl, "时间口径", meta.time_basis_note || meta.time_basis);
    addDesc(dl, "取数依据", meta.basis);
    $("tcbMetaPanel").hidden = false;
  }

  /* ---------- 汇总条 ---------- */
  function thresholdsText(th) {
    if (!th || th.green_below == null) return "";
    var parts = [
      "颜色阈值：绿 < " + pctShort(th.green_below) +
      " · 黄 " + pctShort(th.yellow_from) + " ~ " + pctShort(th.red_above) + "（含两端）" +
      " · 红 > " + pctShort(th.red_above) +
      " · 黑 ≥ " + pctShort(th.black_from) + "（已到期/超期）"
    ];
    if (th.red_ratio_min != null) {
      parts.push("红单占比 " + pctShort(th.red_ratio_min) + " ~ " +
        pctShort(th.red_ratio_max) + "（目标值 " + pctShort(th.red_ratio_target) + "）");
    }
    return parts.join(" ｜ ");
  }

  function colorCard(label, value, badgeCls, sub) {
    var card = el("div", "stat");
    var k = el("div", "stat-k tcb-stat-k");
    k.appendChild(el("span", "badge " + badgeCls, label));
    card.appendChild(k);
    card.appendChild(el("div", "stat-v", fmtInt(value)));
    card.appendChild(el("div", "stat-s", sub));
    return card;
  }

  function renderSummary(d) {
    var s = d.summary || {};
    var th = (d.meta && d.meta.thresholds) || {};
    var cc = s.color_counts || {};
    var grid = $("tcbStats");
    clear(grid);

    var totalCard = el("div", "stat");
    totalCard.appendChild(el("div", "stat-k", "可计数单"));
    totalCard.appendChild(el("div", "stat-v", fmtInt(s.counted) + " / " + fmtInt(s.total)));
    totalCard.appendChild(el("div", "stat-s",
      "计入缓冲 / 全部派工单 · 未计入 " + fmtInt(s.excluded_total) + " 张"));
    grid.appendChild(totalCard);

    grid.appendChild(colorCard("绿", cc.green, "ok", "< " + pctShort(th.green_below)));
    grid.appendChild(colorCard("黄", cc.yellow, "warn",
      pctShort(th.yellow_from) + " ~ " + pctShort(th.red_above) + "（含两端）"));
    grid.appendChild(colorCard("红", cc.red, "err",
      "> " + pctShort(th.red_above) + " 且 < " + pctShort(th.black_from)));
    grid.appendChild(colorCard("黑", cc.black, "tcb-black",
      "≥ " + pctShort(th.black_from) + "（已到期/超期）"));

    /* 红单占比：null 显示「—」，状态文案按 red_ratio_status 四档如实渲染 */
    var rs = RATIO_STATUS[s.red_ratio_status] ||
      { label: s.red_ratio_status || "—", badge: "mute" };
    var ratioCard = el("div", "stat");
    var rk = el("div", "stat-k tcb-stat-k");
    rk.appendChild(el("span", null, "红单占比（红+黑）"));
    rk.appendChild(el("span", "badge " + rs.badge, rs.label));
    ratioCard.appendChild(rk);
    ratioCard.appendChild(el("div", "stat-v", pct(s.red_ratio, 1)));
    ratioCard.appendChild(el("div", "stat-s",
      "红单 " + fmtInt(s.red_count) + " 张 · " + (s.red_ratio_note || "—")));
    grid.appendChild(ratioCard);

    $("tcbThresholds").textContent = thresholdsText(th);
    $("tcbSummaryPanel").hidden = false;
  }

  /* ---------- 红单原因分布 + 填写率（只统计红单 is_red：红 + 黑） ---------- */
  function reasonItem(code, label, count) {
    var n = num(count);
    var isZero = n === null || n === 0;
    var cell = el("div", "tcb-red-item" + (isZero ? " is-zero" : ""));
    cell.setAttribute("data-reason", code);
    cell.appendChild(el("span", "tcb-red-label", label));
    cell.appendChild(el("span", "tcb-red-count", fmtInt(count)));
    return cell;
  }

  function renderRedReason(d) {
    var s = d.summary || {};
    var panel = $("tcbRedPanel");
    /* 空态（counted=0）只留空态说明，不展示原因分布；无此能力时不展示 */
    var hasData = !!s.has_data && Number(s.counted) > 0;
    if (!hasData || s.red_reason_available !== true) {
      panel.hidden = true;
      return;
    }
    panel.hidden = false;

    var counts = s.red_reason_counts || {};
    $("tcbRedNote").textContent = "红单（含黑单）" + fmtInt(s.red_count) +
      " 张 · 已填 " + fmtInt(s.red_reason_filled) + " 张";

    /* 填写率：无红单时后端给 null → 显示「—」，不显示 0% */
    var rateBox = $("tcbRedRateBox");
    var rateNull = num(s.red_reason_fill_rate) === null;
    rateBox.className = "tcb-red-rate" + (rateNull ? " is-null" : "");
    $("tcbRedRate").textContent = pct(s.red_reason_fill_rate, 1);
    $("tcbRedFilled").textContent = "已填 " + fmtInt(s.red_reason_filled) +
      " / 红单 " + fmtInt(s.red_count) + " 张";
    $("tcbRedDesc").textContent = s.red_reason_note || "—";

    var grid = $("tcbRedGrid");
    clear(grid);
    var seen = {};
    RED_REASONS.forEach(function (it) {
      seen[it[0]] = true;
      grid.appendChild(reasonItem(it[0], it[1], counts[it[0]]));
    });
    /* 防御：后端若新增未知原因码也如实列出，不丢计数 */
    Object.keys(counts).forEach(function (code) {
      if (seen[code]) return;
      grid.appendChild(reasonItem(code, code, counts[code]));
    });
  }

  /* ---------- 空态 ---------- */
  function renderEmpty(d) {
    var s = d.summary || {};
    var panel = $("tcbEmptyPanel");
    if (s.has_data) { panel.hidden = true; return; }
    panel.hidden = false;

    var note = $("tcbEmptyNote");
    note.textContent = "计入 " + fmtInt(s.counted) + " 张 / 全部 " + fmtInt(s.total) + " 张" +
      "，未计入 " + fmtInt(s.excluded_total) + " 张" +
      (Number(s.excluded_total) > 0 ? "（按原因分组见下方，可展开看单号）" : "");

    var ul = $("tcbGaps");
    clear(ul);
    (s.data_gaps || []).forEach(function (gap) {
      if (gap) ul.appendChild(el("li", null, gap));
    });
    ul.hidden = !ul.children.length;
  }

  /* ---------- 排除原因分组 ---------- */
  function renderExcluded(d) {
    var s = d.summary || {};
    var groups = (s.excluded_groups || []).filter(function (g) {
      return g && Number(g.count) > 0;
    });
    var panel = $("tcbExcludedPanel");
    if (!groups.length) { panel.hidden = true; return; }
    panel.hidden = false;

    var total = 0;
    groups.forEach(function (g) { total += Number(g.count) || 0; });
    $("tcbExcludedNote").textContent =
      "未计入 " + total + " 张 · 全部派工单 " + fmtInt(s.total) + " 张";

    var host = $("tcbExcluded");
    clear(host);
    groups.forEach(function (g) {
      var det = el("details", "tcb-ex-group");
      var sum = el("summary", "tcb-ex-sum");
      sum.appendChild(el("span", "tcb-ex-reason", g.reason || g.code || "—"));
      sum.appendChild(el("span", "badge mute", fmtInt(g.count) + " 张"));
      var chev = el("span", "material-symbols-outlined tcb-ex-chev", "expand_more");
      chev.setAttribute("aria-hidden", "true");
      sum.appendChild(chev);
      det.appendChild(sum);

      var body = el("div", "tcb-ex-body");
      var items = g.items || [];
      if (!items.length) {
        body.appendChild(el("p", "tcb-ex-none", "接口未返回单号明细"));
      } else {
        var ul = el("ul", "tcb-ex-items");
        items.forEach(function (it) {
          var li = el("li", "tcb-ex-item");
          li.appendChild(el("span", "tcb-ex-no", (it && it.dispatch_no) || "—"));
          if (it && it.work_order_no) {
            li.appendChild(el("span", "tcb-ex-wo", "工单 " + it.work_order_no));
          }
          ul.appendChild(li);
        });
        body.appendChild(ul);
      }
      det.appendChild(body);
      host.appendChild(det);
    });
  }

  /* ---------- 优先序列表格 ---------- */
  function colorBadge(color, text) {
    return el("span", "badge " + (COLOR_BADGE[color] || "mute"), text);
  }

  function renderRows(d) {
    var s = d.summary || {};
    var panel = $("tcbRowsPanel");
    if (!s.has_data) { panel.hidden = true; return; }
    panel.hidden = false;

    var rows = (d.rows || []).slice().sort(function (a, b) {
      var x = num(a && a.priority_rank);
      var y = num(b && b.priority_rank);
      if (x === null) x = 1e9;
      if (y === null) y = 1e9;
      return x - y;
    });
    $("tcbRowsNote").textContent = "共 " + rows.length + " 张 · 按优先序排列";

    var tb = $("tcbRows");
    clear(tb);
    if (!rows.length) {
      var tr0 = el("tr");
      var td0 = el("td", "empty-cell", "接口未返回明细行");
      td0.colSpan = 12;
      tr0.appendChild(td0);
      tb.appendChild(tr0);
      return;
    }

    rows.forEach(function (r) {
      if (!r) return;
      var tr = el("tr");

      tr.appendChild(el("td", "r num", fmtInt(r.priority_rank)));
      tr.appendChild(el("td", "tcb-mono", r.dispatch_no || "—"));
      tr.appendChild(el("td", "tcb-mono", r.work_order_no || "—"));
      tr.appendChild(el("td", "tcb-mono", r.sales_order_no || "—"));
      tr.appendChild(el("td", null, r.workshop_display || wsLabel(r.workshop)));
      tr.appendChild(el("td", "tcb-mono", r.due_date || "—"));
      tr.appendChild(el("td", "tcb-mono", fmtTime(r.released_at)));
      tr.appendChild(el("td", "r num", fmtH(r.pb_hours)));
      tr.appendChild(el("td", "r num", fmtH(r.remaining_hours)));

      /* 穿透：null 显示「—」（不显示 0），颜色用后端给的 color 选 badge 变体 */
      var tdPen = el("td");
      tdPen.appendChild(colorBadge(r.color,
        r.penetration == null ? "—" : pct(r.penetration, 1)));
      if (r.note) tdPen.appendChild(el("span", "tcb-cell-note", r.note));
      tr.appendChild(tdPen);

      var tdColor = el("td");
      tdColor.appendChild(colorBadge(r.color, COLOR_LABEL[r.color] || r.color || "—"));
      tr.appendChild(tdColor);

      /* 红单原因：只对红单（is_red：红 + 黑）展示；未填显示「未填」；非红单占位 */
      tr.appendChild(redReasonCell(r));

      tb.appendChild(tr);
    });
  }

  function redReasonCell(r) {
    var td = el("td");
    var isRed = r.is_red === true ||
      r.color === "red" || r.color === "black";
    if (!isRed) {
      td.appendChild(el("span", "tcb-cell-mute", "—"));
      return td;
    }
    var code = r.red_reason;
    if (!code || code === "none") {
      td.appendChild(el("span", "badge warn", "未填"));
      return td;
    }
    td.appendChild(el("span", "badge mute", r.red_reason_display || code));
    if (r.red_reason_note) {
      td.appendChild(el("span", "tcb-cell-note", r.red_reason_note));
    }
    var meta = [];
    if (r.red_reason_by_name) meta.push("填写：" + r.red_reason_by_name);
    if (r.red_reason_at) meta.push(fmtTime(r.red_reason_at));
    if (meta.length) td.title = meta.join(" · ");
    return td;
  }

  /* ---------- 末尾说明：红单原因码暂无 ---------- */
  function renderReason(d) {
    var s = d.summary || {};
    var banner = $("tcbReasonBanner");
    if (s.red_reason_available === false) {
      $("tcbReasonText").textContent = "红单原因码暂无" +
        (s.red_reason_note ? " · " + s.red_reason_note : "（当前只报占比、不报原因）");
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  /* ---------- 渲染入口 ---------- */
  function render(d) {
    state.data = d;
    $("tcbLoading").hidden = true;
    $("tcbAsOf").textContent = "数据时刻 " + fmtTime(d.as_of);
    renderFilter(d);
    renderMeta(d);
    renderSummary(d);
    renderRedReason(d);
    renderEmpty(d);
    renderExcluded(d);
    renderRows(d);
    renderReason(d);
  }

  function setBusy(busy) {
    state.busy = busy;
    var btn = $("tcbRefresh");
    if (btn) btn.disabled = !!busy;
    var root = $("tocBufferPage");
    if (root) root.setAttribute("aria-busy", busy ? "true" : "false");
  }

  function showError(res) {
    var msg;
    if (!res) {
      msg = "加载失败：网络错误或接口不可用";
    } else {
      var b = res.body || {};
      if (b.detail) msg = b.detail;
      else if (b.code === "workshop_not_visible") msg = "你看不到所选车间的数据";
      else if (!res.status) msg = "加载失败：响应无法解析";
      else msg = "加载失败（HTTP " + res.status + "）";
    }
    $("tcbErrorText").textContent = msg;
    $("tcbError").hidden = false;
    if (!state.data) $("tcbLoading").hidden = true;
  }

  function hideError() {
    $("tcbError").hidden = true;
  }

  /* ---------- 取数 ---------- */
  function load() {
    var seq = ++state.seq;
    setBusy(true);
    var url = API + (state.workshop ? "?workshop=" + encodeURIComponent(state.workshop) : "");
    fetch(url, {
      credentials: "same-origin",
      headers: { "Accept": "application/json" }
    }).then(function (r) {
      return r.text().then(function (t) {
        var body = null;
        try { body = t ? JSON.parse(t) : null; } catch (e) { body = null; }
        return { ok: r.ok, status: r.status, body: body };
      });
    }).then(function (res) {
      if (seq !== state.seq) return;
      if (!res.ok) { showError(res); return; }
      hideError();
      if (!res.body || typeof res.body !== "object") {
        showError({ status: 0, body: null });
        return;
      }
      render(res.body);
    }).catch(function () {
      if (seq !== state.seq) return;
      showError(null);
    }).then(function () {
      if (seq === state.seq) setBusy(false);
    });
  }

  /* ---------- 启动 ---------- */
  $("tcbRefresh").addEventListener("click", function () { load(); });
  load();
})();
