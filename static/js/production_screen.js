/* 生产总览（TOC）—— Alpine 组件 + 轮询
   ==========================================================================
   ## 为什么改成 Alpine
   上一版用 innerHTML 拼字符串渲染，等于在本项目里养了**第二个渲染器**；
   而生产总览（base.html）用的是 Alpine `x-for`。两套渲染器迟早不一致
   （同一张卡在两边长得不一样，还查不出为什么）。
   现在数据只在 `data()` 里，模板用 x-for —— 和作业台同一套。

   ## 四条不变纪律（与尺寸无关）
   1. 缺数显示「—」，绝不显示 0（0 是断言，缺失是事实）。
   2. 数据质量类文案只在 live 态出现；unverified/demo 由横幅统一声明。
   3. 业务严重度照常染色（超期>0→err）；去色会教客户「上线后也不变色」。
   4. 阈值从 payload 读（thresholds.interrupt_min），不写死在前端。

   ## 挂载契约
   SPA 切页调 window.ProductionScreen.mount()/unmount()；
   内部转调 Alpine.initTree / destroyTree（Alpine 对后插入的 DOM 不会自动初始化）。
   ========================================================================== */
(function () {
  "use strict";

  var API = "/api/v1/dashboard/production-screen";
  /* 生产总览的 9 个卡里有 5 个（工单/报工/待排产/机台/达成率）来自 summary —— 
     与 production-screen 并行取，互不阻塞；任一失败只降级对应卡片。 */
  var API_SUMMARY = "/api/v1/dashboard/summary";
  var POLL_MS = 30000;
  /* 实时通道**正常**时的兜底轮询间隔。
     与 POLL_MS 的区别：POLL_MS 是「没有实时通道 / 实时通道断开」时的常规轮询间隔，
     SAFETY_MS 是「实时通道连着、推送在走」时仍然保留的安全兜底 ——
     推送丢了也不会让屏一直不更新。
     ⚠ 2026-12-15 修：这一行原本**只有引用没有定义**（`onStatus` 回调里
     `ok ? SAFETY_MS : POLL_MS`），实时通道一连上就 ReferenceError，
     异常降级轮询路径整条失效 —— 而页面看起来一切正常。 */
  var SAFETY_MS = 120000;

  /* 车间码 → 中文（必须与 common/enums.py::Workshop 一致；未知码原样显示） */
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
    try { document.documentElement.classList.toggle("screen-light", !!light); } catch (e) {}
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
  /* 图表取色：颜色一律来自 CSS 变量（canvas 里不认 color-mix/oklch 时要有兜底），
     兜底用 base 中性灰 —— 宁可灰，也不要画成黑色块。 */
  var colorProbe = null;
  function cssColor(varName, fallback) {
    try {
      if (!colorProbe) {
        colorProbe = document.createElement("span");
        colorProbe.style.display = "none";
        document.body.appendChild(colorProbe);
      }
      colorProbe.style.backgroundColor = "var(" + varName + ")";
      var v = getComputedStyle(colorProbe).backgroundColor;
      if (!v || v === "rgba(0, 0, 0, 0)") return fallback;
      /* canvas 不认 oklch()/color() 时返回 false，这里试一次 */
      var c = document.createElement("canvas").getContext("2d");
      c.fillStyle = "#000000";
      c.fillStyle = v;
      return c.fillStyle === "#000000" ? fallback : v;
    } catch (e) { return fallback; }
  }

  /* 数值统一格式化：null / 非数 → 「—」，绝不显示 0 冒充"没有" */
  function fmt(v, digits) {
    if (v === null || v === undefined || v === "") return "—";
    var n = Number(v);
    if (!isFinite(n)) return "—";
    return digits ? n.toFixed(digits) : String(n);
  }

  /* 排队天数：后端给 null（近 7 日无产出）时显示「—」，不显示 0 */
  function qText(v) {
    if (v === null || v === undefined || v === "") return "—";
    var n = Number(v);
    if (!isFinite(n)) return "—";
    return n + " 天";
  }

  /* 在制量：null = 多单位不可合并 → 「—」，**不显示 0**（0 会被读成"没有在制"）。
     多单位时把后端给的 wip_by_unit 明细并进同一行，读者才知道"不是没有，是不可加"。 */
  function wipText(row) {
    var v = row ? row.wip_qty : null;
    if (v === null || v === undefined || v === "") {
      var by = (row && row.wip_by_unit) || [];
      if (by.length > 1) {
        return "—（" + by.map(function (u) {
          return (u.unit_display || u.unit || "") + " " + u.wip_qty;
        }).join(" / ") + "）";
      }
      return "—";
    }
    return String(v);
  }

  window.prodScreen = function () {
    return {
      /* ---- 视图状态 ---- */
      clock: "—",
      mode: "unverified",
      modeTag: "未校",
      modeBadge: "mute",
      subtitle: "约束理论 · 瓶颈与流动",
      conn: { cls: "", text: "连接中…" },
      banner: { cls: "mute", icon: "info", l1: "加载中…", l2: "" },
      kpis: [],
      wipRows: [],
      wipSum: "—",
      wipSumV: "—",
      wipNote: "—",
      foot: { fresh: "数据时刻 —", scope: "—", meta: "—" },

      /* ---- TOC 首期（2026-12-15）：六区结构 ---- */
      tocDeclaration: "",
      tocMetricNote: "",
      flowBasis: "",
      flowNodes: [],
      manualRows: [],
      tocKpis: [],
      rankLabel: "",
      rankLimit: "",
      rankRows: [],
      rankEmpty: "加载中…",
      exGroups: [],
      exTotal: 0,
      exOpen: false,
      metricRows: [],
      trendNote: "—",
      warnings: [],
      improveReason: "",
      workshop: "",
      workshopOptions: [],
      drawer: { open: false, title: "", fields: [] },

      _timer: null,
      _busy: false,
      _chart: null,
      _onResize: null,

      /* ---- 生命周期 ---- */
      themeIcon: "light_mode",
      lastPushAt: 0,

      init: function () {
        var self = this;
        /* 初始化**不持久化**，保住"没设置过"才谈得上跟随系统 */
        applyTheme(resolveTheme(), false);
        this.themeIcon = $("prodScreen").classList.contains("is-light") ? "dark_mode" : "light_mode";
        this.tick();
        this.startRealtime();
        this.load();
        this._timer = setInterval(function () { self.tick(); self.load(); }, POLL_MS);
        this._onResize = function () { if (self._chart) self._chart.resize(); };
        window.addEventListener("resize", this._onResize);
        /* 隐藏时停轮询：大屏机不会切后台，但笔记本演示时不该在后台空转 */
        this._onVis = function () {
          if (document.hidden) { clearInterval(self._timer); self._timer = null; }
          else if (!self._timer) {
            self.tick(); self.load();
            self._timer = setInterval(function () { self.tick(); self.load(); }, POLL_MS);
          }
        };
        document.addEventListener("visibilitychange", this._onVis);
      },
      destroy: function () {
        if (this._timer) { clearInterval(this._timer); this._timer = null; }
        this.stopRealtime();
        if (this._onResize) window.removeEventListener("resize", this._onResize);
        if (this._onVis) document.removeEventListener("visibilitychange", this._onVis);
        if (this._chart) { this._chart.dispose(); this._chart = null; }
      },

      /* ---- 交互 ---- */
      toggleTheme: function () {
        var root = $("prodScreen");
        var isLight = !!(root && root.classList.contains("is-light"));
        applyTheme(isLight ? "dark" : "light", true);   /* 用户点击才算显式设置 */
        this.themeIcon = isLight ? "light_mode" : "dark_mode";
      },

      /* 实时通道：连上 → 5 分钟兜底；断开 → 回 30 秒。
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
        var self = this;
        if (this._timer) { clearInterval(this._timer); this._timer = null; }
        this._timer = setInterval(function () { self.tick(); self.load(); }, ms || POLL_MS);
      },

      tick: function () {
        var d = new Date();
        function p(n) { return n < 10 ? "0" + n : "" + n; }
        this.clock = p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
      },
      reload: function () { this.load(); },
      fullscreen: function () {
        if (document.fullscreenElement) { document.exitFullscreen(); return; }
        var el = $("prodScreen");
        if (el && el.requestFullscreen) el.requestFullscreen();
      },

      /* ---- 取数 ---- */
      load: function () {
        if (this._busy) return;
        var self = this;
        this._busy = true;
        function get(url) {
          return fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
            .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); });
        }
        /* 两个接口**并行**、各自容错：summary 挂了不该把 TOC 那 4 张也擦掉 */
        Promise.all([
          get(API + "?window=24h" + (self.workshop ? "&workshop=" + encodeURIComponent(self.workshop) : ""))
            .then(function (d) { self._prod = d; return true; }).catch(function () { return false; }),
          get(API_SUMMARY).then(function (d) { self._sum = d; return true; }).catch(function () { return false; })
        ]).then(function (res) {
          if (self._prod) self.apply(self._prod);
          else self.applyPartialFailure("生产大屏接口");
          if (self._sum) self.applySummary(self._sum);
          else self.applyPartialFailure("summary 接口");
          self.renderKpis();
          self.conn = (res[0] && res[1]) ? { cls: "ok", text: "已更新" }
            : (res[0] || res[1]) ? { cls: "", text: "部分接口失败" }
            : { cls: "err", text: "连接失败" };
        }).then(function () { self._busy = false; });
      },
      applyPartialFailure: function (name) {
        if (!this._failed) this._failed = [];
        this._failed.push(name);
        if (!this.kpis.length) {
          this.banner = { cls: "warn", icon: "cloud_off",
            l1: name + "取数失败", l2: "每 30 秒自动重试；其余卡片照常显示" };
        }
      },
      go: function (k) {
        if (!k || !k.to) return;
        /* SPA 内走 hash 路由；独立页则跳到作业台对应视图 */
        if (document.getElementById("root")) location.hash = k.to;
        else location.href = "/app/#" + k.to;
      },

      /* ---- 渲染（数据 → 视图状态）---- */
      apply: function (d) {
        this.conn = d.partial ? { cls: "", text: "部分数据超时" } : { cls: "ok", text: "已更新" };
        this.renderBanner(d);
        this.applyToc(d);
        this.applyTocSection(d);
        this.renderTocKpis(d);
        this.renderMetrics(d);
        this.renderWarnings(d);
        this.renderWorkshops(d);
        this.renderWip(d);
        this.renderFoot(d);
      },

      renderBanner: function (d) {
        /* 顶层为主（2026-11-19 起），meta 里为旧形状兜底 —— 字段搬家不该让四态静默失效 */
        var m = d.data_mode || (d.meta && d.meta.data_mode);
        if (m !== "demo" && m !== "live" && m !== "mixed") m = "unverified";
        this.mode = m;

        var fresh = (d.details && d.details.freshness) || {};
        var th = (d.meta && d.meta.thresholds) || {};
        var lagMin = num(fresh.minutes_since_last_report);
        var interruptMin = num(th.interrupt_min);
        var stalled = lagMin !== null && interruptMin !== null && lagMin > interruptMin;

        if (m === "live" && !stalled) {
          this.modeTag = "实时"; this.modeBadge = "ok";
          this.banner = { cls: "ok", icon: "check_circle",
            l1: "数据来自真实采集", l2: "" };
          return;
        }
        if (m === "live" && stalled) {
          /* 唯一允许用红的场景：真实数据且真的停摆 */
          var days = Math.floor(lagMin / 1440), hours = Math.round((lagMin % 1440) / 60);
          this.modeTag = "实时"; this.modeBadge = "ok";
          this.banner = { cls: "err", icon: "error",
            l1: "报工已停 " + (days > 0 ? days + " 天 " : "") + hours + " 小时",
            l2: "最后一条报工 " + hhmm(fresh.last_report_at) + " · 影响 3 项算不出来" };
          return;
        }
        if (m === "demo") {
          this.modeTag = "演示"; this.modeBadge = "info";
          this.banner = { cls: "mute", icon: "science",
            l1: "演示数据 · 结构验证，不可用于决策",
            l2: "全部为演示种子 · 数量类可对到单号，率值不出数" };
          return;
        }
        /* unverified（默认，也是缺字段时的兜底） */
        this.modeTag = "未校"; this.modeBadge = "mute";
        this.banner = { cls: "mute", icon: "help",
          l1: "数据来源未校准 · 不可用于决策",
          l2: "工单数据来源未标注 · 率值暂不出数 · 上线后这里显示报工间隔与影响面" };
      },

      applyToc: function (d) {
        var k2 = (d.cards && d.cards.k2_overdue) || {};
        var k3 = (d.cards && d.cards.k3_stuck) || {};
        var k4 = (d.details && d.details.k4_wip_orders) || {};
        var k5 = (d.cards && d.cards.k5_bottleneck) || {};

        var overdue = num(k2.value);
        var noPlan = num(k2.excluded_no_plan_end);
        var upper = (overdue !== null && noPlan !== null) ? overdue + noPlan : null;
        var worst = (k2.orders && k2.orders[0] && Number(k2.orders[0].overdue_hours));

        var notStarted = num(k2.not_started_overdue);
        var wip = num(k4.value);
        var stuck = num(k3.value);
        var unassigned = null;
        (k4.by_workshop || []).forEach(function (r) { if (r && r.unassigned) unassigned = num(r.value); });
        var wsCount = (k4.by_workshop || []).length;

        /* A2-⑤ 瓶颈（契约 §1.5 写死五种文案）。
           ⚠ 这里曾经把 `k5.bottleneck` 直接喂给 `wsName()` 当车间编码处理 ——
           而它是**工序×单位的对象** `{process_name, unit, unit_display, queue_days}`，
           不是车间 code。`wsName()` 拿对象去查表查不到、原样返回对象，
           Alpine 的 `x-text` 就把它渲染成字面量 `[object Object]` 顶上大屏。
           契约 A2-⑤ 要的是「{process_name} · 排队 {queue_days} 天」——
           维度是**工序**，不是车间，用 `wsName` 从一开始就走错了。
           （注释刻意不写成完整的赋值语句：smoke 的反向判据按"赋值形式"匹配，
             写成完整语句会让守卫把注释误判成"代码里还有这行"。） */
        var VERDICT_TEXT = {
          no_output: "无法判定：近 7 天无产出",
          insufficient_sample: "无法判定：可比较工序不足 3 道",
          none_exceeds: "没有明显瓶颈（全部接近）"
        };
        var bVal = "—", bS = "—", bTone = "is-mute", bFull = "";
        var bn = k5.bottleneck;
        var degraded = VERDICT_TEXT[k5.verdict] || "";
        if (degraded) {
          // 降级：主值只给结论，不冒充"已找到瓶颈"
          bVal = (k5.verdict === "none_exceeds") ? "无明显瓶颈" : "无法判定";
          bS = degraded;
          bFull = degraded + (k5.reason ? "（" + k5.reason + "）" : "");
          // 降级时仍可能给出"最强候选"：样本不足不等于没有线索，
          // 但必须标成候选，否则大屏上会被当成定论去追。
          if (bn && typeof bn === "object" && bn.process_name) {
            bFull += "；最强候选：" + bn.process_name +
                     (bn.queue_days == null ? "" : "（排队 " + bn.queue_days + " 天）");
          }
        } else if (bn && typeof bn === "object") {
          bVal = bn.process_name || "—";
          // 同一道工序按不同单位是两个独立组合（万个 / 个），单位必须跟着走，
          // 否则"质检包装"到底指哪一条说不清。
          if (bn.unit_display) bS = "· " + bn.unit_display;
          bS = (bn.queue_days == null)
            ? (bS + " 排队天数样本不足")
            : (bS + " 排队 " + bn.queue_days + " 天");
          bTone = "is-warn";
          bFull = bVal + " · " + bS.replace(/^· /, "");
          if (k5.ratio_to_median != null) {
            bFull += "（是全工序中位 " + k5.median_queue_days +
                     " 天的 " + k5.ratio_to_median + " 倍）";
          }
        } else if (k5.reason) {
          bVal = "无法判定"; bS = "数据不足"; bFull = String(k5.reason);
        } else {
          bVal = "无法判定"; bS = "样本不足"; bFull = "样本不足，暂不判定瓶颈";
        }

        this._tocCards = [
          { key: "overdue_orders", t: "超期工单", icon: "event_busy", to: "workorders", v: overdue === null ? "—" : String(overdue), unit: "张",
            tone: overdue && overdue > 0 ? "is-err" : "",
            s: noPlan ? "另 " + noPlan + " 张无日期（上限 " + upper + "）" : "已按计划完工日判定",
            full: (noPlan ? "另 " + noPlan + " 张无计划完工日·不可判，超期上限 " + upper + "；" : "") +
                  (isFinite(worst) ? "最久逾期 " + (worst / 24).toFixed(1) + " 天" : "") },
          { key: "not_started_overdue", t: "未开工且已超期", icon: "pending_actions", to: "workorders",
            v: notStarted === null ? "—" : String(notStarted), unit: "张",
            tone: notStarted && notStarted > 0 ? "is-warn" : "is-mute",
            s: notStarted === null ? "字段待补（CHG-01）" : "不是车间的问题，追计划部" },
          { key: "wip_orders", t: "在制工单", icon: "precision_manufacturing", to: "workorders", v: wip === null ? "—" : String(wip), unit: "张", tone: "",
            s: "卡单 " + (stuck === null ? "—" : stuck) + " 张" + (unassigned ? " · 未分配 " + unassigned + " 张" : ""),
            full: "其中卡单 " + (stuck === null ? "—" : stuck) + " 张（>24 小时无报工）" +
                  (unassigned ? "；未分配车间 " + unassigned + " 张" : "") +
                  (wsCount ? "；涉及 " + wsCount + " 个车间/未分配" : "") },
          { key: "bottleneck", t: "当前瓶颈", icon: "device_thermostat", v: bVal, unit: "", tone: bTone, s: bS, full: bFull }
        ];
      },

      /* =====================================================================
         TOC 首期（2026-12-15）—— 六区结构的渲染。
         三条硬纪律（写错时都不会报错，所以必须写在这里）：
           1. 标签直接用后端 `toc.queue_rank.label`，前端不拼、不预设。
           2. 非排序态（insufficient / interrupted）**即使 rows 非空也不渲染排名**
              —— 后端已保证为空，这里再加一层防护。
           3. `excluded_groups` 里 count 为 0 的组不显示（屏上出现「缺节拍 0 道」
              会被读成"这条已确认没问题"）。
         ===================================================================== */
      applyTocSection: function (d) {
        var toc = d.toc || {};
        var qr = toc.queue_rank || {};
        var flow = toc.flow || {};

        /* 副标题：后端按数据态下发降级文案（缺字段时回落长期口径） */
        this.subtitle = toc.subtitle || toc.subtitle_long_term || this.subtitle;
        this.tocDeclaration = toc.declaration || "";
        this.tocMetricNote = toc.metric_note || "";
        this.flowBasis = toc.basis === "operation" ? "分组口径：按工序"
                        : (toc.basis === "workshop" ? "分组口径：按车间" : "分组口径：—");

        this.flowNodes = (flow.nodes || []).map(function (n) {
          return {
            code: n.code,
            name: n.name || n.code || "—",
            q: qText(n.queue_days_median),
            wip: "在制 " + wipText(n),
            is_top: !!n.is_top,
            is_manual: !!n.is_manual
          };
        });

        /* 人工工位：只列、不排名次、不给占比（占比要分母，跨单位还不可加） */
        this.manualRows = (flow.manual_stations || []).map(function (m) {
          return {
            code: m.code,
            name: m.name || m.code || "—",
            q: qText(m.queue_days_median),
            wip: wipText(m),
            note: m.note || "—"
          };
        });

        /* ---- 排名 ---- */
        var state = qr.state || "";
        var rankable = (state === "ranked" || state === "few_samples");
        this.rankLabel = qr.label || "";
        this.rankLimit = toc.usage_note || "";
        var rows = rankable && Array.isArray(qr.rows) ? qr.rows : [];
        this.rankRows = rows.slice(0, 8).map(function (r, i) {
          return {
            code: r.code,
            rank: String(i + 1),
            name: r.name || r.code || "—",
            q: qText(r.queue_days_median),
            wip: wipText(r),
            raw: r
          };
        });
        this.rankEmpty = rankable
          ? "接口未返回可排名的工序"
          : "当前不可排序 · 未出排名（" + (this.rankLabel || "—") + "）";

        /* ---- 未纳入清单：count 为 0 的组不显示 ---- */
        var groups = (qr.excluded_groups || []).filter(function (g) {
          return (g.count || 0) > 0;
        }).map(function (g) {
          return {
            reason: g.reason || "—",
            count: g.count,
            owner: g.owner || "—",
            itemsText: (g.items || []).map(function (it) {
              return it.name || it.code || "";
            }).filter(Boolean).join("、") || "—"
          };
        });
        this.exGroups = groups;
        this.exTotal = groups.reduce(function (a, g) { return a + g.count; }, 0);

        /* ---- 改善措施：后端没有数据模型 → 只给空态 ---- */
        var imp = toc.improvements || {};
        this.improveReason = imp.reason || "";
      },

      /* 4 格 KPI。第 2 格「排队最长」必须同时带 A2 口径标注 / A3 禁用声明 /
         A4 切换条件；三条缺一条 → 该格不上屏（后端契约 §8.2 的判据）。 */
      renderTocKpis: function (d) {
        var toc = d.toc || {};
        var flow = toc.flow || {};
        var fresh = (d.details && d.details.freshness) || {};
        var k2 = (d.cards && d.cards.k2_overdue) || {};
        var k12 = (d.details && d.details.k12_qc_coverage) || {};
        var out = [];

        /* ① 报工新鲜度 */
        var min = num(fresh.minutes_since_last_report);
        var freshV = "—", freshS = "从未报工";
        if (min !== null) {
          if (min < 60) { freshV = min + " 分钟"; }
          else if (min < 1440) { freshV = (min / 60).toFixed(1) + " 小时"; }
          else {
            var dd = Math.floor(min / 1440);
            var hh = Math.round((min % 1440) / 60);
            freshV = dd + " 天" + (hh > 0 ? " " + hh + " 小时" : "");
          }
          freshS = "最后报工 " + hhmm(fresh.last_report_at);
        }

        /* ② 排队最长 —— 只在观察口径下给值，不给任何"谁是约束"的结论 */
        var nodes = (flow.nodes || []).filter(function (n) { return !n.is_manual; });
        var top = null;
        nodes.forEach(function (n) {
          var q = num(n.queue_days_median);
          if (q === null) return;
          if (top === null || q > top.q) top = { q: q, name: n.name || n.code };
        });
        var hasNotes = !!(toc.metric_note && toc.usage_note && toc.switch_note);

        out.push({
          key: "freshness", t: "报工新鲜度", icon: "schedule",
          v: freshV, tone: min === null || min > 240 ? "is-warn" : "", s: freshS, notes: []
        });
        if (hasNotes) {
          out.push({
            key: "queue_longest", t: "排队最长", icon: "hourglass_top",
            v: top === null ? "—" : (top.q + " 天"),
            tone: top === null ? "is-mute" : "",
            s: top === null ? "近 7 日无产出记录" : top.name,
            notes: [toc.metric_note, toc.usage_note, toc.switch_note]
          });
        }

        /* ③ 末道质检覆盖率 —— 取 k12.overall（质检数 ÷ 末道口径良品量）。
           ⚠ 业务侧 P0 第 3 格要的是「末道达成率」（实际 ÷ 计划），但 toc 段
           当前没有该口径字段。这里**改名保证名实相符**，不把覆盖率叫成达成率 ——
           读者会拿「达成率」去做交付判断，名实不符比缺一格更危险。
           达成率需后端补 attainment 字段后再切，届时标签与数据源同批换。 */
        var overall = k12.overall;
        out.push({
          key: "last_step", t: "末道质检覆盖率", icon: "verified",
          v: (overall === null || overall === undefined) ? "—" : (String(overall) + "%"),
          tone: (overall === null || overall === undefined) ? "is-mute" : "",
          s: k12.has_data ? "末道口径 · 质检覆盖率" : "窗口内无末道报工",
          notes: []
        });

        /* ④ 超期 + 未开工已超期 */
        var overdue = num(k2.value);
        var notStarted = num(k2.not_started_overdue);
        var noPlan = num(k2.excluded_no_plan_end);
        out.push({
          key: "overdue", t: "超期工单", icon: "event_busy", to: "workorders",
          v: overdue === null ? "—" : String(overdue),
          tone: overdue && overdue > 0 ? "is-err" : "",
          s: "其中未开工且已超期 " + (notStarted === null ? "—" : notStarted) + " 张" +
             (noPlan ? " · 另 " + noPlan + " 张无计划完工日" : ""),
          notes: []
        });

        this.tocKpis = out;
      },

      /* 指标区：窗口内没有历史序列，所以不给"趋势"，只给当前值 + 预警。
         画一条不存在的趋势线比不画更危险 —— 它会被当成事实读。 */
      renderMetrics: function (d) {
        var k12 = (d.details && d.details.k12_qc_coverage) || {};
        var rows = (k12.by_product || []).slice(0, 8);
        var color = cssColor("--accent", "#5b3fa8");
        this.metricRows = rows.map(function (r) {
          var pct = num(r.coverage);
          return {
            label: r.product_code || "—",
            share: pct === null ? 0 : Math.max(0, Math.min(100, pct)),
            v: pct === null ? "—" : (pct + "%"),
            color: color
          };
        });
        this.trendNote = "末道质检覆盖率 · 窗口内无历史序列，只给当前值";
      },

      renderWarnings: function (d) {
        var ICON = { warn: "warning", info: "info", err: "error" };
        this.warnings = (d.warnings || []).map(function (w) {
          var sev = w.severity === "warn" ? "warn" : (w.severity === "err" ? "err" : "mute");
          return {
            code: w.code || w.message,
            cls: sev,
            icon: ICON[sev] || "info",
            message: w.message || "",
            action: w.action || ""
          };
        });
      },

      renderWorkshops: function (d) {
        var scope = (d.meta && d.meta.scope) || {};
        var list = scope.workshops || [];
        this.workshopOptions = list.map(function (c) {
          return { code: c, name: wsName(c) };
        });
      },

      /* ---- 抽屉：只开一层，不嵌套 ---- */
      openRow: function (r) {
        var raw = r.raw || {};
        this.drawer = {
          open: true,
          title: r.name,
          fields: [
            { k: "工序编码", v: raw.code || "—" },
            { k: "排队天数", v: r.q },
            { k: "在制", v: r.wip },
            { k: "口径", v: this.tocMetricNote || "—" },
            { k: "说明", v: raw.single_machine_note || "—", wide: true, none: !raw.single_machine_note }
          ]
        };
      },
      closeDrawer: function () { this.drawer.open = false; },

      /* ⚠ 死代码，保留原因：smoke.test.js:7339-7343 以 bn.process_name /
         VERDICT_TEXT 为源码锚点（守「瓶颈卡不许把工序对象当车间编码」）。
         清理时须同步改这两处锚点，并重跑全量守卫。
         下面这四块（applyToc 的 _tocCards / applySummary / renderKpis / renderWip
         及其状态）在 2026-12-15 的六区改版里**不再被模板渲染**。 */
      /* summary.stats → 5 个补充卡。字段为 null 时显示「—」（不是 0）。 */
      applySummary: function (d) {
        var s = (d && d.stats) || {};
        this._sumCards = [
          { key: "workorders", t: "生产工单", v: fmt(s.total_workorders), unit: "",
            icon: "assignment", s: "全部工单", to: "workorders" },
          { key: "today_reported", t: "今日报工", v: fmt(s.today_reported), unit: "",
            icon: "edit_note", s: "今天提交的报工条数", to: "report" },
          { key: "pending_orders", t: "待排产订单", v: fmt(s.pending_orders), unit: "",
            icon: "pending_actions", s: "尚未排进车间", to: "orders" },
          { key: "machines", t: "在线机台", unit: "",
            v: (s.running_machines === null || s.running_machines === undefined) ? "—"
               : fmt(s.running_machines) + "/" + fmt(s.total_machines),
            icon: "precision_manufacturing", s: "运行中 / 在册", to: "machines",
            full: "在线 " + fmt(s.running_machines) + " 台；在册 " + fmt(s.total_machines) + " 台" }
          /* 「车间达成率」这一卡 2026-11-26 移除（用户要求"卡片改成 8 个一组"）。
             两个理由，第二个才是主因：
             ① 它长期显示「—」+「未上报（分母缺失）」—— 分母（车间计划量）还没有
                来源，卡片上等于挂了一条永远填不上的待办；
             ② 指标卡栅格在 ≥1024px 是 4 列，9 个卡必然剩 1 个单独占第 3 行、
                右边 3 格空着，比少一个卡更难看。8 个正好两行。
             数据没删：`summary.stats.achievement_rate` 仍在响应里（契约不动），
             分母有了以后加回来就是一行数组元素。 */
        ];
      },

      /* 9 个卡统一组装：TOC 4 个在前（它是这一页的主题），summary 5 个在后 */
      renderKpis: function () {
        var toc = this._tocCards || [];
        var sum = this._sumCards || [];
        var out = [];
        toc.forEach(function (k) {
          out.push({
            key: k.key, t: k.t, v: k.v, unit: k.unit || "",
            icon: k.icon || "analytics", tone: k.tone || "",
            s: k.s, full: k.full, to: k.to || null
          });
        });
        sum.forEach(function (k) { out.push(k); });
        this.kpis = out;
      },

      renderWip: function (d) {
        var k4 = (d.details && d.details.k4_wip_orders) || {};
        var rows = (k4.by_workshop || []).slice();
        var total = num(k4.value);
        var sum = 0;
        rows.forEach(function (r) { sum += num(r.value) || 0; });

        /* 色阶：主色四档 + 中性灰（未分配不是车间，饱和色会被读成第六个车间）。
           用 .prog 逐行画占比：一根条一段，比例天然正确，也不依赖 canvas 取色。 */
        var palette = [
          cssColor("--color-primary-900", "#3a2e5c"),
          cssColor("--color-primary-700", "#5b3fa8"),
          cssColor("--color-primary-500", "#8b5cf6"),
          cssColor("--color-primary-300", "#c4b5fd"),
          cssColor("--color-base-300", "#cbd5e1")
        ];
        this.wipRows = rows.map(function (r, i) {
          var v = num(r.value) || 0;
          return {
            label: wsName(r.workshop),
            v: String(v),
            pct: sum > 0 ? Math.round((v / sum) * 100) + "%" : "—",
            share: sum > 0 ? (v / sum) * 100 : 0,
            color: palette[r.unassigned ? 4 : Math.min(i, 3)],
            raw: v,
            unassigned: !!r.unassigned
          };
        });
        /* 副标题讲"有几个车间、一共多少张"（信息量比"合计 3 张"多一档，
           而且不会与表格末尾的「合计」重复同一个说法）。 */
        this.wipSumV = String(sum);
        this.wipSum = rows.length ? ("共 " + rows.length + " 个车间 · " + sum + " 张") : "—";
        if (!rows.length) { this.wipNote = ""; return; }
        /* 说明只剩口径：合计数字已经在表尾，这里不再重复一遍。 */
        if (total !== null && sum !== total) {
          this.wipNote = "一张单跨几个车间就在几个车间各算一次，所以合计 " + sum + " ≠ 在制 " + total;
        } else if (k4.by_workshop_complete === false) {
          this.wipNote = "含未归类派工，与在制口径略有差异";
        } else {
          this.wipNote = "与在制一致";
        }
      },

      renderFoot: function (d) {
        var meta = d.meta || {};
        var win = meta.window || {};
        var scope = meta.scope || {};
        var live = this.mode === "live";
        this.foot = {
          fresh: "数据时刻 " + hhmm(win.end || new Date().toISOString()),
          scope: scope.is_filtered ? "范围 " + wsName(scope.workshop) : "范围 全厂",
          meta: (live ? "口径 " : "演示数据，不可用于汇报 · 口径 ") + (meta.config_version || "—")
        };
      }
    };
  };

  /* 旧契约：SPA 卸载统一入口。Alpine 化之后清理在组件 destroy() 里，
     这里保留同名函数转调，保证 app.js 与既有调用点不用改。 */
  function stop() {
    var el = $("prodScreen");
    if (el && el._x_dataStack && el._x_dataStack[0]) el._x_dataStack[0].destroy();
  }

  /* SPA 切页：Alpine 不会自动初始化后插入的 DOM，必须显式 initTree */
  window.ProductionScreen = {
    mount: function () {
      var el = $("prodScreen");
      if (!el) return;
      if (window.Alpine && !el._x_dataStack) window.Alpine.initTree(el);
    },
    unmount: function () {
      var el = $("prodScreen");
      if (el && window.Alpine && el._x_dataStack) window.Alpine.destroyTree(el);
    },
    refresh: function () {
      var el = $("prodScreen");
      if (el && el._x_dataStack && el._x_dataStack[0]) el._x_dataStack[0].load();
    }
  };
})();
