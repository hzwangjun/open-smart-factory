/* TOC 大屏和作业台共用同一份只读视图。队列按后端状态展示，工单不跨范围复用。 */
(function () {
  "use strict";
  var API = "/api/v1/dashboard/production-screen?window=24h";
  var IMP_API = "/api/v1/mes/toc-improvements/";
  var POLL_MS = 30000, SAFETY_MS = 120000;

  var WS_LABEL = {
    fabric: "制布", coating: "淋膜", flexo: "柔印",
    bag: "制袋", blown: "吹膜", print: "凹印", composite: "复合"
  };
  function wsName(code) { return code ? (WS_LABEL[code] || code) : "未分配"; }

  function $(id) { return document.getElementById(id); }

  /* ---------- 日间/夜间：与系统主题分开 ----------
     大屏机常驻挂墙，与作业台的偏好可以不同；只读自己这个键，绝不读 html.dark。 */
  var THEME_KEY = "mesTocScreenTheme";
  function systemDark() {
    var m = null;
    try { m = localStorage.getItem("mesMode"); } catch (e) { m = null; }
    if (m === "light") return false;
    if (m === "dark") return true;
    try { return window.matchMedia("(prefers-color-scheme: dark)").matches; }
    catch (e) { return true; }
  }
  function resolveTheme() {
    var v = null;
    try { v = localStorage.getItem(THEME_KEY); } catch (e) { v = null; }
    if (v === "light") return "light";
    if (v === "dark") return "dark";
    return systemDark() ? "dark" : "light";
  }
  function applyTheme(mode, persist) {
    var light = mode === "light";
    var root = $("prodScreen");
    if (!root) return;
    root.classList.toggle("is-light", light);
    root.classList.toggle("is-dark", !light);
    var icon = $("psThemeIcon");
    /* 图标给的是「点下去会变成什么」：日间显示月亮 */
    if (icon) icon.textContent = light ? "dark_mode" : "light_mode";
    var btn = $("psTheme");
    if (btn) btn.setAttribute("aria-pressed", light ? "false" : "true");
    /* 绝不写 body 内联背景：内联样式不还原，SPA 切页会污染整个系统 */
    if (document.documentElement.classList.contains("screen-standalone")) {
      document.documentElement.classList.toggle("screen-light", !!light);
      document.documentElement.classList.toggle("dark", !light);
      document.documentElement.dataset.theme = mode;
    }
    if (persist) { try { localStorage.setItem(THEME_KEY, light ? "light" : "dark"); } catch (e) {} }
  }
  function num(v) {
    if (v === null || v === undefined || v === "") return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }
  function hhmm(iso) {
    if (!iso) return "—";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return "—";
    function p(n) { return n < 10 ? "0" + n : "" + n; }
    return p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function qty(value) {
    var v = num(value);
    return v === null ? "—" : v.toLocaleString("zh-CN", { maximumFractionDigits: 3 });
  }
  function wipText(row) {
    if (row.wip_by_unit && row.wip_by_unit.length) {
      return row.wip_by_unit.map(function (u) {
        return qty(u.wip_qty) + (u.unit_display || u.unit || "");
      }).join(" / ");
    }
    return qty(row.wip_qty);
  }
  function days(v) { return num(v) === null ? "—" : qty(v) + " 天"; }
  function elapsed(minutes) {
    if (minutes === null) return "—";
    if (minutes < 60) return minutes + " 分钟";
    if (minutes < 1440) return (minutes / 60).toFixed(1) + " 小时";
    var hours = Math.floor(minutes % 1440 / 60);
    return Math.floor(minutes / 1440) + " 天" + (hours ? " " + hours + " 小时" : "");
  }
  function get(url, signal) {
    return fetch(url, { signal: signal, credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        if (!r.ok || r.redirected) throw new Error("加载失败");
        return r.json();
      });
  }
  window.prodScreen = function () {
    var controller, opener, interval = POLL_MS;
    var preferenceKey;
    return {
      themeIcon: "light_mode", full: false, fullError: "",
      ready: false, busy: false, failed: false, partial: false,
      modeTag: "", modeBadge: "mute", updated: "", scope: "", subtitle: "", declaration: "",
      workshop: "", workshopOptions: [], lastPushAt: 0, _timer: null,
      kpis: [], notes: [], flowBasis: "", flowNodes: [], manualRows: [], manualOpen: false,
      routes: [], summaryNodes: [], routeId: "", flowChoices: [], hiddenSteps: {}, choosingSteps: false,
      routeNotice: "",
      ranked: false, rankLabel: "", rankHint: "", rankRows: [], groups: [], excluded: 0,
      orderTab: "overdue", orders: { overdue: {}, stuck: {} },
      metrics: [], warnings: [], improvements: null, improvementsFailed: false,
      drawer: { open: false, title: "", kind: "", fields: [] },

      init: function () {
        var self = this;
        var user = this.$root.dataset.userId;
        if (user) {
          preferenceKey = "mesTocFlow:" + user;
          try {
            var saved = JSON.parse(localStorage.getItem(preferenceKey));
            if (saved && typeof saved.routeId === "string") {
              this.routeId = saved.routeId;
              if (saved.hidden && typeof saved.hidden === "object") this.hiddenSteps = saved.hidden;
            }
          } catch (_) { /* 禁用本地存储时仍可在当前页面选择 */ }
        }
        this.syncTheme = function () {
          applyTheme(resolveTheme(), false);
          self.themeIcon = $("prodScreen").classList.contains("is-light") ? "dark_mode" : "light_mode";
        };
        this.syncTheme();
        if ($("root")) {
          this._themeObserver = new MutationObserver(this.syncTheme);
          this._themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
        }
        this._onFull = function () { self.full = document.fullscreenElement === $("prodScreen"); };
        document.addEventListener("fullscreenchange", this._onFull);
        this._onVis = function () {
          self.armTimer(interval);
          if (!document.hidden) self.load();
        };
        document.addEventListener("visibilitychange", this._onVis);
        this.armTimer(interval);
        this.startRealtime();
        this.load();
      },
      destroy: function () {
        this.stopRealtime();
        clearInterval(this._timer);
        if (controller) controller.abort();
        controller = null;
        if (this._themeObserver) this._themeObserver.disconnect();
        document.removeEventListener("visibilitychange", this._onVis);
        document.removeEventListener("fullscreenchange", this._onFull);
      },
      toggleTheme: function () {
        var root = $("prodScreen");
        var isLight = !!(root && root.classList.contains("is-light"));
        applyTheme(isLight ? "dark" : "light", true);   /* 用户点击才算显式设置 */
        this.themeIcon = isLight ? "light_mode" : "dark_mode";
      },

      /* 实时通道：连上 → 2 分钟兜底；断开 → 回 30 秒。
         推送刷新要节流：一次采集会连推多条，不节流就是一串并发请求。 */
      startRealtime: function () {
        var self = this;
        if (!window.MESRealtime) return;      /* 模块缺失 → 静默保持轮询 */
        this._rt = window.MESRealtime.watch({
          topic: window.MESRealtime.TOPICS.report,
          onEvent: function () {
            if (document.hidden) return;
            var now = Date.now();
            if (now - (self.lastPushAt || 0) < 2000) return;
            self.lastPushAt = now;
            self.load();
          },
          onStatus: function (ok) { self.armTimer(ok ? SAFETY_MS : POLL_MS); }
        });
      },
      stopRealtime: function () {
        if (this._rt) { this._rt.close(); this._rt = null; }
      },

      armTimer: function (ms) {
        interval = ms;
        clearInterval(this._timer);
        if (!document.hidden) this._timer = setInterval(() => this.load(), ms);
      },
      fullscreen: async function () {
        this.fullError = "";
        try {
          if (document.fullscreenElement) await document.exitFullscreen();
          else await $("prodScreen").requestFullscreen();
        } catch (_) { this.fullError = "无法切换全屏，请检查浏览器的全屏权限。"; }
      },
      switchWorkshop: function (code) {
        this.workshop = code;
        this.closeDrawer();
        this.ready = false;
        this.failed = false;
        this.improvements = null;
        this.improvementsFailed = false;
        this.load(true);
      },
      load: async function (force) {
        if (this.busy && !force) return;
        if (controller) controller.abort();
        var request = controller = new AbortController();
        var timeout = setTimeout(() => request.abort(), 15000);
        var filter = this.workshop ? "workshop=" + encodeURIComponent(this.workshop) : "";
        this.busy = true;
        // 改善单有自己的权限和统计口径，失败不阻塞主画面，也不能把失败当成 0。
        var extra = Promise.resolve();
        if (this.$root.dataset.improvements) {
          extra = get(IMP_API + (filter ? "?" + filter : ""), request.signal).then(d => {
            if (request !== controller) return;
            this.improvements = d.summary;
            this.improvementsFailed = !d.summary;
          }).catch(() => {
            if (request !== controller) return;
            this.improvementsFailed = true;
            this.improvements = null;
          });
        }
        try {
          var d = await get(API + (filter ? "&" + filter : ""), request.signal);
          if (request !== controller) return;
          if (!d.toc || !d.meta || (d.meta.scope.workshop || "") !== this.workshop) throw new Error("范围不匹配");
          this.apply(d);
          this.ready = true;
          this.failed = false;
        } catch (_) {
          if (request === controller) this.failed = true;
        } finally {
          await extra;
          clearTimeout(timeout);
          if (request === controller) this.busy = false;
        }
      },
      saveFlow: function () {
        if (!preferenceKey) return;
        try {
          localStorage.setItem(preferenceKey, JSON.stringify({routeId:this.routeId, hidden:this.hiddenSteps}));
        } catch (_) {}
      },
      routeOptions: function (routes) {
        var counts = new Map();
        var key = r => JSON.stringify([r.product_code, r.version]);
        routes.forEach(r => counts.set(key(r), (counts.get(key(r)) || 0) + 1));
        return routes.map(r => {
          var name = r.name.startsWith(r.product_name) ? r.name : r.product_name + " · " + r.name;
          var label = name + " " + r.version + " · " + r.product_code;
          if (counts.get(key(r)) > 1) label += " / " + r.code;
          return { ...r, label:label };
        });
      },
      selectRoute: function (id) {
        this.routeId = id;
        this.routeNotice = "";
        this.updateFlow();
        this.saveFlow();
        this.$refs.flow.scrollLeft = 0;
      },
      updateFlow: function () {
        var route = this.routes.find(r => String(r.id) === this.routeId);
        if (this.routeId && !route) {
          this.routeId = "";
          this.routeNotice = "原路线已不可用，已切回汇总。";
          this.saveFlow();
        }
        // 只在当前路线内按步骤主键筛选。相同工序可重复出现，序号也可能调整。
        var group = this.routeId || this.flowBasis;
        var hidden = this.hiddenSteps[group];
        var choices = (route ? route.steps : this.summaryNodes).map(n => ({
          ...n, key:group + ":" + (route ? n.id : n.code),
          q:days(n.queue_days_median), wip:wipText(n),
          is_top:!route && this.ranked && n.is_top && !n.is_manual
        }));
        choices.forEach(n => { n.visible = !Array.isArray(hidden) || !hidden.includes(n.key); });
        if (choices.length && !choices.some(n => n.visible)) {
          choices.forEach(n => { n.visible = true; });
          delete this.hiddenSteps[group];
          this.saveFlow();
        }
        this.flowChoices = choices;
        this.flowNodes = choices.filter(n => n.visible);
      },
      toggleStep: function (key) {
        var group = this.routeId || this.flowBasis;
        var hidden = this.flowChoices.filter(n => n.key === key ? n.visible : !n.visible);
        if (hidden.length === this.flowChoices.length) return;
        this.hiddenSteps[group] = hidden.map(n => n.key);
        this.updateFlow();
        this.saveFlow();
      },
      showAllSteps: function () {
        delete this.hiddenSteps[this.routeId || this.flowBasis];
        this.updateFlow();
        this.saveFlow();
      },
      apply: function (d) {
        var toc = d.toc, scope = d.meta.scope || {}, flow = toc.flow || {};
        var rank = toc.queue_rank || {};
        var fresh = (d.details || {}).freshness || {}, qc = (d.details || {}).k12_qc_coverage || {};
        var overdue = (d.cards || {}).k2_overdue || {}, stuck = (d.cards || {}).k3_stuck || {};
        var mode = { demo: ["演示数据","info"], live: ["实时数据","ok"], mixed: ["混合数据","warn"] }[d.data_mode];
        this.modeTag = mode ? mode[0] : "数据未校验";
        this.modeBadge = mode ? mode[1] : "mute";
        this.partial = !!d.partial;
        this.updated = hhmm(d.as_of || (d.meta.window || {}).end);
        this.subtitle = toc.subtitle || "";
        this.declaration = toc.declaration || "";
        this.scope = scope.scope_full ? "全部车间" : "全部可见车间";
        // 全厂账号筛选后的 scope.workshops 只含该车间的在制数据，不覆盖完整选项。
        if (!scope.is_filtered || !scope.scope_full) {
          var codes = scope.scope_full ? Object.keys(WS_LABEL) : (scope.workshops || []);
          this.workshopOptions = codes.map(code => ({ code:code, name:wsName(code) + "车间" }));
        }
        this.ranked = rank.state === "ranked" || rank.state === "few_samples";
        this.rankLabel = rank.label || "暂无排名";
        this.rankHint = rank.state === "interrupted" ? "报工中断，请核对现场报工记录。"
          : "可比较的工序不足，请核对未纳入原因。";
        this.groups = (rank.excluded_groups || []).filter(g => g.count > 0);
        this.excluded = this.groups.reduce((sum,g) => sum + g.count, 0);
        this.rankRows = this.ranked ? (rank.rows || []).slice(0,8).map(r => ({
          ...r, q:days(r.queue_days_median), wip:wipText(r)
        })) : [];
        var max = Math.max(0,...this.rankRows.map(r => num(r.queue_days_median)));
        this.rankRows.forEach(r => { r.percent = max > 0 ? num(r.queue_days_median) / max * 100 : 0; });
        this.flowBasis = toc.basis === "workshop" ? "按车间" : "按工序";
        this.routes = this.routeOptions(flow.routes || []);
        this.summaryNodes = flow.nodes || [];
        this.updateFlow();
        this.manualRows = (flow.manual_stations || []).map(m => ({
          ...m, q:days(m.queue_days_median), wip:wipText(m)
        }));
        this.notes = [toc.metric_note, toc.usage_note, toc.switch_note];
        // 顶部指标保持整个车间范围，不跟随局部工序筛选。
        var top = this.ranked && this.summaryNodes.find(n => n.is_top && !n.is_manual);
        var min = num(fresh.minutes_since_last_report);
        this.kpis = [
          { key:"overdue", t:"超期工单", icon:"event_busy", v:qty(overdue.value), unit:"张",
            tone:overdue.value > 0 ? "err" : "", s:"其中未开工 " + qty(overdue.not_started_overdue) + " 张" },
          { key:"freshness", t:this.workshop ? "距上次报工（全部可见）" : "距上次报工", icon:"schedule", v:elapsed(min),
            tone:rank.state === "interrupted" ? "warn" : "",
            s:fresh.last_report_at ? "最近报工 " + hhmm(fresh.last_report_at) : "暂无报工记录" }
        ];
        // 三项声明完整且后端标记 is_top 才展示最长队列，不能从候选自行推断。
        if (this.notes.every(Boolean)) this.kpis.push({
          key:"queue", t:"最长排队时间", icon:"hourglass_top", v:top ? days(top.queue_days_median) : "—",
          s:top ? top.name : this.rankLabel, tone:""
        });
        this.kpis.push({ key:"quality", t:"末道质检覆盖率", icon:"verified",
          v:qc.overall == null ? "—" : qty(qc.overall) + "%", tone:"",
          s:qc.overall == null ? "暂无可统计的末道产出" : "近 24 小时" });
        this.orders = { overdue:overdue, stuck:stuck };
        this.warnings = d.warnings || [];
        this.metrics = (qc.by_product || []).map(r => ({
          name:r.product_code, v:r.coverage == null ? "—" : qty(r.coverage) + "%",
          share:r.coverage == null ? null : Math.max(0, Math.min(100, r.coverage))
        }));
      },
      openDetails: function (kind, title, row) {
        opener = document.activeElement;
        var fields = [];
        if (row) {
          fields = [
            ["编码",row.code], ["排队天数",row.q], ["在制",row.wip],
            ["统计口径",this.notes[0]], ["使用限制",this.notes[1]]
          ];
          if (row.dispatch_count != null) fields.push(["派工单数",qty(row.dispatch_count)]);
          if (row.operation_name) fields.push(["工序类型",row.operation_name]);
          if (row.single_machine_note) fields.push(["说明", row.single_machine_note]);
        }
        this.drawer = { open:true, title:title, kind:kind, fields:fields, updated:this.updated };
        this.$nextTick(() => this.$refs.close.focus());
      },
      closeDrawer: function () {
        if (!this.drawer.open) return;
        this.drawer.open = false;
        if (opener && opener.isConnected) opener.focus();
      },
      trapFocus: function (event) {
        var list = Array.from(this.$refs.dialog.querySelectorAll("button, [href], [tabindex='0']"))
          .filter(node => node.getClientRects().length);
        var first = list[0], last = list[list.length - 1];
        if ((event.shiftKey && document.activeElement === first) || (!event.shiftKey && document.activeElement === last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      },
      showOverdue: function () {
        this.orderTab = "overdue";
        this.$refs.overdue.focus({preventScroll:true});
        this.$refs.orderPanel.scrollIntoView({block:"nearest"});
      },
      overdueTime: function (hours) {
        return num(hours) === null ? "—" : elapsed(Math.floor(hours * 60));
      },
      orderCaption: function () {
        var item = this.orders[this.orderTab];
        var text = this.orderTab === "overdue" ? "按超期时长排序" : "生产中且近 24 小时无报工";
        if (item.orders_truncated) text += " · 仅列前 5 张";
        if (item.excluded_no_plan_end) text += " · 另有 " + item.excluded_no_plan_end + " 张无计划结束时间";
        return text;
      },
      qty: qty, date: hhmm,
      orderLink: function (no) { return "/app/#workorders?no=" + encodeURIComponent(no); }
    };
  };

  function stop() {
    var el = $("prodScreen");
    if (el && window.Alpine && el._x_dataStack) window.Alpine.destroyTree(el);
  }

  /* SPA 切页：Alpine 不会自动初始化后插入的 DOM，必须显式 initTree */
  window.ProductionScreen = {
    mount: function () {
      var el = $("prodScreen");
      if (!el) return;
      if (window.Alpine && !el._x_dataStack) window.Alpine.initTree(el);
    },
    unmount: stop,
    refresh: function () {
      var el = $("prodScreen");
      if (el && el._x_dataStack && el._x_dataStack[0]) el._x_dataStack[0].load();
    }
  };
})();
