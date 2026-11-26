/* 批次追溯页（2026-11-18）
   ==========================================================================
   两个视图共用一个页面：批次台账（Inventory Tracking）/ 成品反查（backward genealogy）。
   为什么放同一页：ISA-95 把它俩算同一能力的两个方向，按 C-001 一个主入口。

   ## 样式只用系统既有组件
   .panel / .tbl / .seg / .badge / .empty 全来自 app.css（SPA 内嵌已在 base.html 引入），
   本文件只补三个布局类（lots-top / lots-filters / trace-node），不新造组件。
   颜色走 token（--text-2 / --line / --ok / --warn / --danger），不写死 hex。
   ========================================================================== */
(function () {
  "use strict";

  var API = "/api/v1/mdm/material-lots/";
  var TRACE = "/api/v1/mdm/material-lots/trace/";
  var inited = false;

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c];
    });
  }
  function fmtNum(v) { return v == null ? "—" : Number(v).toFixed(2); }

  /* COA 三态 → .badge 语义色。missing/pending 都是问题，但严重度不同：
     没交 COA 比交了没合格更基础，两者都用 warn，文案要区分开。 */
  function coaBadge(state) {
    if (state === "ok") return '<span class="badge ok">合格</span>';
    if (state === "pending") return '<span class="badge warn">未合格</span>';
    return '<span class="badge err">缺编号</span>';
  }
  function statusBadge(text, status) {
    var cls = status === "released" ? "ok"
      : status === "quarantine" ? "warn"
      : status === "expired" || status === "rejected" ? "err" : "mute";
    return '<span class="badge ' + cls + '">' + esc(text || status) + "</span>";
  }
  /* 剩余天数：后端已算（C-004 前端不重算）。≤0 标红，≤30 标黄。 */
  function daysCell(d) {
    if (d == null) return '<span class="subtle">—</span>';
    var cls = d < 0 ? "err" : (d <= 30 ? "warn" : "");
    return cls ? '<span class="badge ' + cls + '">' + d + "</span>" : String(d);
  }

  /* ---------- 台账 ---------- */
  function loadLedger() {
    var qs = [];
    ["fCategory:category", "fStatus:status", "fExpiring:expiring",
     "fCoa:coa_missing", "fKw:kw"].forEach(function (pair) {
      var parts = pair.split(":"), el = $(parts[0]);
      var v = el && el.value ? String(el.value).trim() : "";
      if (v) qs.push(parts[1] + "=" + encodeURIComponent(v));
    });
    var body = $("lotsBody");
    if (body) body.innerHTML = '<tr><td colspan="13" class="empty-cell">加载中…</td></tr>';
    fetch(API + (qs.length ? "?" + qs.join("&") : ""),
          {credentials: "same-origin", headers: {"Accept": "application/json"}})
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (payload) {
        var rows = payload.results || payload;
        if ($("lotsCount")) $("lotsCount").textContent = rows.length + " 条批次";
        if (!body) return;
        if (!rows.length) {
          body.innerHTML = '<tr><td colspan="13" class="empty-cell">' +
            "没有符合条件的批次 —— 换个筛选条件试试</td></tr>";
          return;
        }
        body.innerHTML = rows.map(function (x) {
          return "<tr>" +
            "<td>" + esc(x.lot_no) + "</td>" +
            "<td>" + esc(x.material_code) + "</td>" +
            "<td>" + esc(x.material_name) + "</td>" +
            "<td>" + esc(x.category) + "</td>" +
            "<td>" + esc(x.supplier_name) + "</td>" +
            "<td>" + esc(x.produced_at || "") + "</td>" +
            "<td>" + esc(x.expiry_at || "") + "</td>" +
            '<td class="tr">' + daysCell(x.days_to_expiry) + "</td>" +
            "<td>" + esc(x.coa_no || "—") + "</td>" +
            "<td>" + coaBadge(x.coa_state) + "</td>" +
            "<td>" + statusBadge(x.status_display, x.status) + "</td>" +
            '<td class="tr">' + fmtNum(x.qty) + "</td>" +
            "<td>" + esc(x.unit) + "</td>" +
            "</tr>";
        }).join("");
      })
      .catch(function (e) {
        if (body) body.innerHTML = '<tr><td colspan="13" class="empty-cell">' +
          "加载失败：" + esc(e.message) + "</td></tr>";
      });
  }

  /* ---------- 成品反查（三层：工单 → 投料单 → 物料批次） ---------- */
  function runTrace() {
    var product = ($("tProduct") && $("tProduct").value || "").trim();
    var lot = ($("tLot") && $("tLot").value || "").trim();
    var out = $("traceOut");
    if (!product) {
      if (out) out.innerHTML = '<div class="empty">请先填成品编码</div>';
      return;
    }
    if (out) out.innerHTML = '<div class="empty">查询中…</div>';
    var qs = "?product_code=" + encodeURIComponent(product);
    if (lot) qs += "&lot_no=" + encodeURIComponent(lot);
    fetch(TRACE + qs, {credentials: "same-origin",
                       headers: {"Accept": "application/json"}})
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(renderTrace)
      .catch(function (e) {
        if (out) out.innerHTML = '<div class="empty">查询失败：' + esc(e.message) + "</div>";
      });
  }

  function renderTrace(p) {
    var out = $("traceOut");
    if (!out) return;
    if (p.message && !p.orders.length) {
      out.innerHTML = '<div class="empty">' + esc(p.message) + "</div>";
      return;
    }
    var s = p.summary || {};
    var head = '<div class="panel"><div class="panel-hd"><h3>' +
      esc(p.product.name || p.product.code) + "</h3>" +
      '<span class="subtle">' + s.orders + " 张工单 · " + s.materials +
      " 种物料 · " + s.lots + " 个批次可追溯" +
      (s.gaps ? ' · <span class="badge warn">' + s.gaps + " 处断点</span>" : "") +
      "</span></div></div>";

    var orders = p.orders.map(function (o) {
      var lots = (o.finished_lots || []).map(function (f) {
        return '<span class="badge info">' + esc(f.batch_no || "无批次") + "</span>";
      }).join(" ");
      var issues = (o.issues || []).map(function (i) {
        return '<span class="badge mute">' + esc(i.issue_no) + "</span>";
      }).join(" ") || '<span class="subtle">无投料单</span>';

      var rows = (o.materials || []).map(function (m) {
        var lot = m.lot;
        return "<tr>" +
          "<td>" + esc(m.material_code) + "</td>" +
          "<td>" + esc(m.material_name) + "</td>" +
          '<td class="tr">' + fmtNum(m.qty) + " " + esc(m.unit) + "</td>" +
          "<td>" + (m.batch_no ? esc(m.batch_no)
            : '<span class="badge warn">未记批次</span>') + "</td>" +
          "<td>" + (lot ? esc(lot.supplier || "—") : "—") + "</td>" +
          "<td>" + (lot ? esc(lot.coa_no || "—") : "—") + "</td>" +
          "<td>" + (lot ? (lot.coa_ok
            ? '<span class="badge ok">合格</span>'
            : '<span class="badge warn">未合格</span>') : "—") + "</td>" +
          "<td>" + (lot ? esc(lot.expiry_at || "—") : "—") + "</td>" +
          "</tr>";
      }).join("");

      var gaps = (o.gaps || []).length
        ? '<div class="trace-gaps"><span class="badge warn">断点 ' +
          o.gaps.length + " 处</span><ul>" +
          o.gaps.map(function (g) { return "<li>" + esc(g) + "</li>"; }).join("") +
          "</ul></div>"
        : "";

      return '<div class="panel">' +
        '<div class="panel-hd"><h3>工单 ' + esc(o.wo_no) + "</h3>" +
        '<span class="subtle">成品批次：</span>' + lots +
        '<span class="subtle">投料单：</span>' + issues + "</div>" +
        '<div class="tablewrap"><table class="tbl dense"><thead><tr>' +
        "<th>物料编码</th><th>物料名称</th><th class=\"tr\">数量</th>" +
        "<th>批次</th><th>供应商</th><th>COA</th><th>COA 状态</th><th>有效期至</th>" +
        "</tr></thead><tbody>" +
        (rows || '<tr><td colspan="8" class="empty-cell">该工单没有领料记录</td></tr>') +
        "</tbody></table></div>" + gaps + "</div>";
    }).join("");

    out.innerHTML = head + orders;
  }

  /* ---------- 视图切换 ---------- */
  function switchView(view) {
    Array.prototype.forEach.call(document.querySelectorAll(".lots-view"), function (s) {
      s.hidden = s.getAttribute("data-view") !== view;
    });
    Array.prototype.forEach.call(document.querySelectorAll("#lotsViews .seg-btn"), function (b) {
      var on = b.getAttribute("data-view") === view;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    var hints = {
      ledger: "按物料分类、状态、有效期、COA 筛选",
      trace: "从成品反查原料批次（反向谱系）"
    };
    if ($("lotsHint")) $("lotsHint").textContent = hints[view] || "";
    if (view === "ledger") loadLedger();
  }

  function mount() {
    var root = $("lotsPage");
    if (!root) return;
    if (!inited) {
      inited = true;
      ["fCategory", "fStatus", "fExpiring", "fCoa"].forEach(function (id) {
        var el = $(id);
        if (el) el.addEventListener("change", loadLedger);
      });
      var kw = $("fKw");
      if (kw) {
        // 输入防抖：每敲一个字就打一次接口，等于把筛选器变成洪水
        var t = null;
        kw.addEventListener("input", function () {
          if (t) clearTimeout(t);
          t = setTimeout(loadLedger, 300);
        });
      }
      var re = $("lotsReload");
      if (re) re.addEventListener("click", function () {
        var active = document.querySelector("#lotsViews .seg-btn.is-on");
        var v = active ? active.getAttribute("data-view") : "ledger";
        if (v === "ledger") loadLedger(); else runTrace();
      });
      var run = $("tRun");
      if (run) run.addEventListener("click", runTrace);
      var prod = $("tProduct");
      if (prod) prod.addEventListener("keydown", function (e) {
        if (e.key === "Enter") { e.preventDefault(); runTrace(); }
      });
      Array.prototype.forEach.call(document.querySelectorAll("#lotsViews .seg-btn"), function (b) {
        b.addEventListener("click", function () {
          switchView(b.getAttribute("data-view"));
        });
      });
    }
    switchView("ledger");
  }

  window.LotsPage = {mount: mount};
})();
