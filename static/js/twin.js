/* =====================================================================
   twin.js —— 车间数字孪生 2D/2.5D 组态视图（/app/twin/）
   ---------------------------------------------------------------------
   为什么是独立文件、独立 IIFE、不碰 app.js：
   大屏是一次性展示页（无表单、无弹窗、无权限动作），挂进 mesApp() 只会让两边都更难改。
   这里用原生 JS + 一个闭包，页面上除排障用的 window.__twinDebug 外不暴露任何全局。

   ## 坐标的权威来源是**数据库字段**，不是文件
   每台机的 `pos_x / pos_y / pos_w / pos_h / pos_rot`（单位 mm，相对**本车间平面原点**）
   由 `mdm.Machine` 提供。前端**不写死任何坐标、不写死任何车间尺寸**：
   真实 CAD 到位后只需要 UPDATE 这几个字段，这里一行都不用改。
   `static/data/factory_layout.json` 已降级为**断网兜底**（只提供车间显示名/顺序
   与设备归属快照），里面的坐标一律不用 —— 坐标落文件会变成第二份事实源，
   改一处漏一处不会报错，只会在图上画到一个不存在的位置。

   ## 数据源
     GET /api/v1/mdm/machines/all/      130 条一次拉完（专门的免分页端点）
     GET /api/v1/mes/work-orders/       工单
     GET /api/v1/mes/dispatches/        派工（机台级进度）
     GET /api/v1/dashboard/summary      KPI 聚合
     GET /api/v1/wms/inventories/       库存（复数！）
   为什么不用 `/mdm/machines/`：它是 DRF 分页 20/页且 `page_size` 参数无效，130 台要 7 个
   请求，7 个响应之间数据可能不一致 —— 大屏 30 秒轮询会画出"同一时刻两个车间状态对不上"。

   ## 三条硬约束（改这个文件前先读）
   1) 不引入任何新前端依赖。平面图是纯 CSS 绝对定位，ECharts 只用于右栏一张小图，
      它挂了自动降级成 CSS 条形图 —— 不允许白屏。
   2) ECharts 实例与定时器只放闭包，不进任何响应式数据结构；全局只允许一个定时器。
   3) 状态色只用全站语义变量：running→--ok / standby→--text-3 / fault→--danger /
      maintenance→--warn。mdm.MachineStatus 只有这 4 个值，**没有"停机"**。
   ===================================================================== */
(function () {
  "use strict";

  var B = "/api/v1";
  var POLL_MS = 30000;
  /* 2026-10-25：SSE 连上后的**兜底**间隔（5 分钟）。更新靠推送，这条只防丢帧。
     注意它与"全局只允许一个网络轮询定时器"不冲突：S.timer 仍然是唯一那个，
     这里只是把它的下一次到期时间推远。 */
  var SAFETY_MS = 300000;
  var BACKOFF_START = 5000;
  var BACKOFF_MAX = 60000;
  /* SSE 通道句柄与节流时间戳（模块级，不进 S —— S 是渲染状态，这是连接状态） */
  var rt = null;
  var sseOk = false;
  var lastPushAt = 0;
  /* 明暗模式的 localStorage key —— **数字孪生专属，不与主应用共用**。
     2026-10-19 用户要求："数字孪生大屏的夜间模式/白天模式独立使用，
     跟整体系统的分开。"

     原来这里是 "mesMode"，与主应用（static/js/app.js）共用同一个 key，
     后果是：在大屏上切成浅色 → 回作业台也变浅色，反之亦然。
     而这两个场景的诉求本来就相反 ——
        · 大屏挂墙上远看：要深色（高对比、不刺眼、省电）；
        · 作业台坐着录单：很多人习惯浅色（白底黑字更容易长时间看表格）。
     共用 key 等于强迫它们选同一边，谁先改谁赢。

     改 key 之后两边各自记自己的；**默认都是 dark**（initTheme 里
     `v === "light" ? false : true`），符合"大屏默认夜间"的要求。 */
  var LS_MODE = "mesTwinTheme";

  /* 状态色 = 大屏皮肤的 --st-* 变量（在 twin.html 里按明暗主题各定义一套）。
     语义锁死：运行绿 / 待机黄 / 故障红 / 保养橙 / 未布点灰。
     注意 standby 以前用 --text-3（灰），现在改成 --st-idle（黄）——
     色相变了但**不透明度**压到很低（见 twin.html 的 .mc.block），
     否则 122 台待机会把整块屏刷成黄色，“发光=异常”的视觉约定就失效了。
     保养单独给橙，避免和待机黄撞色。 */
  /* ==================== 八态的可见文案（唯一来源） ====================
     ⚠ 本表只收**固定文案**。两类故意不在表里，不是遗漏：
       · 态2「无此业务」——串由 `display_mode` 对应的**业务类型**驱动（办公/动力辅助/仓储/立体库），
         是数据决定的，不是固定文案；
       · 态8「过期」——显示**旧值 + 灰卡 + 黄时间戳**，根本没有固定串。
     把它们塞进表里会长出一个假的"文案"，而那个文案没人会去维护。
     为什么单独抽成一张表：这些串以前散在 renderCard 的几个分支里，于是
       · **测不到"映射层"** —— 只能靠渲染出某个态的实例来间接验证，
         而态7（数据未到）没有实例，就永远测不到；
       · **漂移过两次** —— 产品改了 3b 文案、我又在渲染层挂了不该挂的角标，
         都是"同一个事实在两处各写一遍"。
     现在：文案只在这里定义，渲染层一律从这里取；
       (a) 映射层断言 = 这张表的值两两不等（不依赖任何实例）
       (b) 渲染层断言 = 某个态在真实路径上渲染出的串 == 这张表里的值
     `kind`（无此业务）不在这张表里：它的串来自 `display_mode` 对应的业务类型
     （办公/动力辅助/仓储/立体库），是数据驱动的，不是固定文案。 */
  var STATE_TEXT = {
    lock: "无权查看",        // 态1 整卡锁
    miss: "机台未录入",      // 态3 该有没录（显示口径）
    outscope: "不在范围",    // 态4 机台不在范围（partial + visible=0 + machine>0）
    noattr: "无归属",        // 态5 有业务、归不到
    dash: "取不到"           // 态6 请求失败且从未有值
    // 态7 数据未到（`—` + 徽标「待采集」）本轮**未实现**：接口没有"字段未维护"标记，
    //     没有实例就不能造断言；将来实现时在这里加一条，自动被 (a) 覆盖。
  };

  var STATUS_META = {
    running:     { label: "运行", color: "var(--st-run)",  pill: "ok" },
    standby:     { label: "待机", color: "var(--st-idle)", pill: "warn" },
    fault:       { label: "故障", color: "var(--st-fault)", pill: "err" },
    maintenance: { label: "保养", color: "var(--st-mt)",   pill: "mt" }
  };

  /* 车间显示名与排列顺序。
     `print` 的对外显示名是「凹印车间」（用户 2026-10-19 决定；出处：提交 11b5d72；
     历史上叫过「印刷车间」，改回会破坏既有单据与对接；截至 2026-10-21 未见覆盖）。
     改名的理由：无纺布行业里大部分是凹印，"印刷"是包含凹印与复合印的统称，
     而本厂现场只有凹印这一道工序 —— 叫"印刷车间"会让人以为还有别的印刷工艺。
     **码仍然叫 `print`**：它是数据锚点（机台/工序/仓库都存着这个值），
     改码等于静默断掉全部引用，而界面上只会看到"车间没了"。
     这只是**标签与顺序**，不含任何几何信息；正常渲染时优先用接口带回来的
     `workshop_display`（见 workshopLabel()），这里只是首帧与断网兜底用的默认值。 */
  var WORKSHOP_LABEL = { print: "凹印车间" };
  var WORKSHOP_ORDER = ["fabric", "coating", "flexo", "print", "composite", "blown", "bag"];

  var el = function (id) { return document.getElementById(id); };
  var $ = {
    stage: el("stage"), wrap: el("stageWrap"),
    /* 厂区 2.5D（L1/L2）：canvas 画几何 + DOM 画文字 */
    siteView: el("siteView"), siteCanvas: el("siteCanvas"), siteLabels: el("siteLabels"),
    siteCrumb: el("siteCrumb"), siteScalebar: el("siteScalebar"), siteNote: el("siteNote"),
    siteBanner: el("siteBanner"), siteBannerText: el("siteBannerText"),
    siteRetry: el("siteRetry"), siteToPlant: el("siteToPlant"),
    fresh: el("freshText"), freshBox: el("freshBox"),
    live: el("liveDot"), hint: el("hint"),
    alarmBox: el("alarmBox"), alarmTag: el("alarmTag"),
    stockBox: el("stockBox"), rateChart: el("rateChart"),
    drawer: el("drawer"), mask: el("mask"), drBody: el("drBody"),
    drName: el("drName"), drCode: el("drCode"),
    kWo: el("kWo"), kTotal: el("kTotal"),
    kUnattr: el("kUnattr"), kRepVal: el("kRepVal"), kRepUnit: el("kRepUnit"),
    kpiUnattr: el("kpiUnattr"), kpiRep: el("kpiRep"),
    gRun: el("gRun"), gIdle: el("gIdle"), gFault: el("gFault"), gOff: el("gOff"),
    clockNow: el("clockNow"), clockDate: el("clockDate"),
    btnDensity: el("btnDensity"), densityText: el("densityText"),
    btnNow: el("btnNow"), btnTheme: el("btnTheme"), btnPalette: el("btnPalette"),
    drClose: el("drClose"),
    tray: el("tray"), trayBd: el("trayBd"), trayHd: el("trayHd")
  };

  var S = {
    labels: null,               /* 断网兜底里的车间显示名/顺序（有就覆盖默认） */
    machines: [],
    workOrders: [],
    dispatches: [],
    summary: null,
    inventory: [],
    alarms: [],
    selectedMachine: null,
    drillWorkshop: null,
    density: "detail",          /* detail | compact：紧凑=一律只画色块 */
    lastOk: null,
    sources: {},
    timer: null,
    clock: null,                /* 秒级时钟的定时器，与轮询 timer 分开管理生命周期 */
    backoff: BACKOFF_START,
    hidden: false,
    chart: null,
    cdnMissing: false,
    degraded: false,            /* true = 走了 /all/ 不可用的兜底路径 */

    /* ---- 三级下钻（厂区 L1 / 楼层 L2 / 车间 L3）----
       S.nav 是**唯一真相**，只有两处写入：hashchange 解析、以及用户点击
       （点击也只写 location.hash，再由 hashchange 统一落地）。
       tick()/render() 只读它 —— 没有写入者，30 秒轮询就不可能把用户打回 L1。 */
    nav: { level: "site", b: null, f: null, z: null },
    site: null,                 /* tree 响应（结构：楼栋/楼层/区域/可见台数） */
    siteRev: null,              /* tree.revision，用来判断结构要不要重解 */
    siteAt: 0,                  /* 上次成功取到结构的时间，喂 needTree() */
    siteErr: null,              /* 结构接口的错误文案；有值就显示常驻横幅 */
    siteMetrics: null,          /* metrics 响应（as_of / buildings / zones / report_today） */
    metricsErr: null,
    zoneMachines: null,         /* L3 单区视图的机台子集（null = 不按区过滤） */
    cards: {},                  /* 每栋卡片的上一次数字：{ state, asOf, nums } —— C-e 靠它保留旧值 */
    view: { zoom: 1, panX: 0, panY: 0 },   /* 只影响 L1/L2，不进 URL */
    hit: [],                    /* 当前帧的命中列表（近 → 远），随每次重绘重建 */
    frame: 0                    /* rAF 句柄：同一帧内多次请求重绘只画一次 */
  };

  /* ==================== 配色跟随（临时镜像） ====================
     主应用的配色由 `unfold_palette.js` + app.js 的 `applyPaletteVars()` 写进
     documentElement.style，两者都依赖 Alpine；孪生页不加载它们（不为一块屏引整套 SPA）。
     后果：本页 --accent 只会拿到 mes_theme.css 默认值（indigo），用户选了 emerald 时
     大屏与主应用会两种主色。所以这里读**同一个** localStorage key 再写那 3 个变量。
     色值表逐字抄自 app.js 的 applyPaletteVars()（不要自编色值，否则两边出现色差）。
     这是临时镜像：孪生页正式并入 base.html 外壳后整段删除，届时自动生效。 */
  var LS_PALETTE = "unfoldPalette";
  var PALETTE_MAP = {
    indigo:  ["#6366f1", "#818cf8", "#a5b4fc"],
    emerald: ["#10b981", "#34d399", "#6ee7b7"],
    amber:   ["#f59e0b", "#fbbf24", "#fcd34d"],
    rose:    ["#f43f5e", "#fb7185", "#fda4af"],
    cyan:    ["#06b6d4", "#22d3ee", "#67e8f9"],
    violet:  ["#8b5cf6", "#a78bfa", "#c4b5fd"]
  };

  function syncPalette() {
    var id = null;
    try { id = localStorage.getItem(LS_PALETTE); } catch (e) { return; }
    var c = PALETTE_MAP[id];
    if (!c) return;
    var r = document.documentElement.style;
    r.setProperty("--accent", c[0]);
    r.setProperty("--color-primary-500", c[1]);
    r.setProperty("--color-primary-400", c[2]);
  }

  /* 顶栏配色切换：循环这 6 套（与主应用同一份色值表），写回同一个 localStorage key。
     没选过（key 为空）时**不写**，让 twin.html 的默认霓虹青蓝生效 —— 大屏默认是青蓝，
     但用户在主应用里选过 emerald 的话，这里跟着走，两边不会两种主色。 */
  var PALETTE_ORDER = ["cyan", "emerald", "violet", "indigo", "amber", "rose"];

  function paletteLabel(id) {
    return ({ cyan: "青蓝", emerald: "翡翠", violet: "靛紫",
              indigo: "靛蓝", amber: "琥珀", rose: "玫红" })[id] || "默认青蓝";
  }

  function cyclePalette() {
    var cur = null;
    try { cur = localStorage.getItem(LS_PALETTE); } catch (e) {}
    var i = PALETTE_ORDER.indexOf(cur);
    var next = PALETTE_ORDER[(i + 1) % PALETTE_ORDER.length];
    try { localStorage.setItem(LS_PALETTE, next); } catch (e) {}
    syncPalette();
    renderRateChart();          /* ECharts 吃的是读出来的实色，换色必须重画 */
    if ($.btnPalette) $.btnPalette.title = "主色：" + paletteLabel(next) + "（点击切换，与主应用共用偏好）";
  }

  /* ==================== 工具 ==================== */
  function pad2(n) { return n < 10 ? "0" + n : "" + n; }
  function fmtTime(d) {
    return pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
  }
  function fmtDateTime(v) {
    if (!v) return "—";
    var s = String(v).replace("T", " ");
    return s.length >= 16 ? s.slice(5, 16) : s;
  }
  function num(v, digits) {
    if (v === null || v === undefined || v === "") return "—";
    var n = Number(v);
    if (!isFinite(n)) return "—";
    return digits === 0 ? String(Math.round(n)) : n.toFixed(digits === undefined ? 0 : digits);
  }
  function txt(node, s) { if (node) node.textContent = s; }

  function cssVar(name, fallback) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name);
    v = (v || "").trim();
    return v || fallback;
  }

  /* 把 CSS 颜色归一化成 rgba。
     实测（三组对照，柱区像素统计）：**ECharts 5.5.1 原生支持 oklch()** ——
     同 option 下 oklch 与 rgba 渲染像素完全一致（5596:5596 / 2601:2601），
     所以这里**不是**在绕开某个 bug，只是不想依赖"zrender 支持 CSS Color 4 函数"
     这个版本相关行为（老版本可能只认 rgb/hex）。同时把 color-mix() 也归一化。
     ⚠ 别再judgement "oklch 不兼容" 并因此加转换层 —— 见方案文档 §8。 */
  var _rgbaCache = {};
  function toRgba(cssColor, fallback) {
    if (!cssColor) return fallback || "#64748b";
    if (_rgbaCache[cssColor]) return _rgbaCache[cssColor];
    var out = cssColor;
    try {
      var cv = document.createElement("canvas");
      cv.width = cv.height = 1;
      var ctx = cv.getContext("2d");
      ctx.fillStyle = "#000";
      ctx.fillStyle = cssColor;
      ctx.fillRect(0, 0, 1, 1);
      var d = ctx.getImageData(0, 0, 1, 1).data;
      if (d[3] > 0) out = "rgba(" + d[0] + "," + d[1] + "," + d[2] + "," + (d[3] / 255).toFixed(3) + ")";
    } catch (e) { /* 失败就用原值 */ }
    _rgbaCache[cssColor] = out;
    return out;
  }

  function get(url) {
    return fetch(url, {
      method: "GET", credentials: "same-origin",
      headers: { "Accept": "application/json" }
    }).then(function (r) {
      if (r.status === 401) {
        location.href = "/login/?next=" + encodeURIComponent(location.pathname);
        throw new Error("登录已失效");
      }
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }

  /* 仅用于仍分页的接口（工单/派工/库存）。机台走 /all/ 不分页，见文件头说明。 */
  function getAll(url, limit) {
    var out = [], guard = 0;
    function step(u) {
      if (!u || guard++ > 40) return Promise.resolve(out);
      return get(u).then(function (d) {
        if (d && Array.isArray(d.results)) {
          out = out.concat(d.results);
          if (limit && out.length > limit) out = out.slice(0, limit);
          return step(d.next);
        }
        return Array.isArray(d) ? out.concat(d) : out;
      });
    }
    return step(url);
  }

  function settle(name, p) {
    return p.then(function (v) {
      S.sources[name] = { ok: true, n: (v && v.length) || 0 };
      return v;
    }).catch(function (e) {
      S.sources[name] = { ok: false, err: e.message };
      return null;
    });
  }

  /* ==================== 坐标 → 屏幕 ==================== */
  function hasPos(m) {
    return m && m.pos_x !== null && m.pos_x !== undefined &&
      m.pos_y !== null && m.pos_y !== undefined;
  }
  /* 朝向只有 0/90/180/270：90/270 时占地宽深互换（不旋转 DOM，避免文字跟着歪）。 */
  function footprint(m) {
    var w = Number(m.pos_w) || 0, h = Number(m.pos_h) || 0;
    var rot = Number(m.pos_rot) || 0;
    if (rot === 90 || rot === 270) { var t = w; w = h; h = t; }
    return { w: w, h: h };
  }

  function workshopLabel(code, fallback) {
    if (S.labels && S.labels[code]) return S.labels[code];
    if (WORKSHOP_LABEL[code]) return WORKSHOP_LABEL[code];
    return fallback || code;
  }

  /* 按车间分组并算各车间自己的包围盒（mm）。**只从数据算，不写死任何尺寸**。 */
  function buildGroups(machines) {
    var map = {}, out = [];
    machines.filter(hasPos).forEach(function (m) {
      var g = map[m.workshop];
      if (!g) {
        g = map[m.workshop] = {
          code: m.workshop, label: workshopLabel(m.workshop, m.workshop_display),
          machines: [], minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity
        };
        out.push(g);
      }
      g.machines.push(m);
      var f = footprint(m);
      g.minX = Math.min(g.minX, m.pos_x);
      g.minY = Math.min(g.minY, m.pos_y);
      g.maxX = Math.max(g.maxX, m.pos_x + f.w);
      g.maxY = Math.max(g.maxY, m.pos_y + f.h);
    });
    out.forEach(function (g) {
      g.w = Math.max(1, g.maxX - g.minX);
      g.h = Math.max(1, g.maxY - g.minY);
    });
    var order = (S.labels && S.labels.__order) || WORKSHOP_ORDER;
    out.sort(function (a, b) {
      var ia = order.indexOf(a.code), ib = order.indexOf(b.code);
      if (ia < 0) ia = 99;
      if (ib < 0) ib = 99;
      return ia - ib || a.code.localeCompare(b.code);
    });
    return out;
  }

  function activeWoOf(machineCode) {
    var list = S.workOrders.filter(function (w) { return w.machine_code === machineCode; });
    var running = list.filter(function (w) { return w.status === "running"; });
    if (running.length) return running[0];
    var pend = list.filter(function (w) {
      return w.status === "not_started" || w.status === "released";
    });
    if (pend.length) return pend[0];
    return list[0] || null;
  }
  function dispatchOf(machineCode) {
    var list = S.dispatches.filter(function (d) { return d.machine_code === machineCode; });
    var open = list.filter(function (d) { return d.status !== "done"; });
    return (open.length ? open : list)[0] || null;
  }

  /* ==================== 平面图渲染 ==================== */
  /* 尺寸自适应档位：按**真实占地**渲染，装得下文字才显示文字。
     这是 125 台（制袋 80 台）唯一诚实的画法 —— 把 80 台硬塞成 80 张卡片，
     每张不到 30px 宽，字必然糊成一团。 */
  var MODE = { block: 0, tag: 1, card: 2 };

  function modeFor(w, h) {
    if (S.density === "compact") return MODE.block;
    if (w >= 86 && h >= 62) return MODE.card;
    /* tag 的下限按"能不能放下一小段编号"定（约 24px 文字 + 内边距），
       低于这个宽度只上颜色块 —— 硬塞文字的结果是换行成两截，比只给颜色更难读。 */
    if (w >= 46 && h >= 18) return MODE.tag;
    return MODE.block;
  }

  /* 窄格里的编号缩写：所有编号都以 MC-/MD- 开头，这一截在小格子里是纯冗余，
     去掉后 "CO-01" 比 "…CO-01" 更好认；全量编号在 tooltip 里。 */
  function shortCode(code) {
    var t = String(code).replace(/^M[CD]-/, "");
    return t.length > 7 ? "…" + t.slice(-6) : t;
  }

  function renderFloor() {
    var stage = $.stage;
    stage.innerHTML = "";

    /* L3 只有 machine 且有设备时才画机位图；其余四种情况走"说明页"。
       为什么必须先判：renderFloor 的兜底文案是"没有任何机台带坐标"，
       而 asrs/storage 区本来就**没有机台口径** —— 用同一句话会让人以为
       "数据没同步"，跑去报障。四种情况四种话，这跟卡片上五种"没有数字"
       是同一个原则。 */
    if (S.nav.level === "zone" && S.nav.zone) {
      var z0 = S.nav.zone;
      var why = null;
      if (z0.access === "none") why = ["无权查看", "该区域不在你的授权范围内。"];
      else if (z0.kind !== "machine") {
        /* 2026-10-22 用户明确了两块屏的分工：
             数字孪生 = 厂区 → 车间 → **生产设备**的运行情况
             仓库大屏 = **立库设备与运行**（货架/巷道/堆垛机/库位/库存）
           所以立库区在这里不是"还没做"，是**不属于这一屏**。
           这两句话对用户的意义完全不同：
             "本轮不实现" → 他会等，或者来催进度；
             "不在这一屏，去仓库大屏" → 他当场就能看到想看的东西。
           凡是"能力在别处"的情况，必须说清去处，不能只说没有。 */
        if (z0.kind === "asrs") {
          why = ["立库区 · 不在本屏",
                 "立库的设备与运行（货架排 / 巷道 / 堆垛机 / 库位状态）请到「仓库大屏」查看。" +
                 "本屏只覆盖厂区 → 车间 → 生产设备的运行情况。"];
          why.cross = { href: "/app/#wms_screen", text: "去仓库大屏看立库" };
        } else if (z0.kind === "storage") {
          why = ["平库 / 货架库 · 不在本屏",
                 "库位网格、占用率与库存数量请到「仓库大屏」查看。" +
                 "本屏只覆盖厂区 → 车间 → 生产设备的运行情况。"];
          why.cross = { href: "/app/#wms_screen", text: "去仓库大屏看库位" };
        } else {
          why = [z0.kind_display || "非生产区",
                 "该类型区域本屏只画轮廓与说明（不承载生产设备运行数据）。"];
        }
      } else if (z0.display_mode === "machine_missing") {
        why = ["机台未录入",
               "该区已声明为「" + (z0.name || z0.code) + "」，但台账里还没有挂机台坐标。去机台台账补录后再看。"];
      } else if (S.zoneMachines && S.zoneMachines.length &&
                 !S.zoneMachines.some(hasPos)) {
        /* 第五种：**台账里有设备，但一台都没有坐标**（flexo 区就是：3 台全未布点）。
           以前这里会掉进"没有任何机台带坐标"的兜底 → 空舞台（panels=0），
           用户看到的是"这区什么都没有"，而事实是"有 3 台，只是没画坐标"。
           两种现实必须分开说。 */
        var codes = S.zoneMachines.slice(0, 6).map(function (m) { return m.code; }).join("、");
        if (S.zoneMachines.length > 6) codes += " 等";
        why = ["机台未布点",
               "该区有 " + S.zoneMachines.length + " 台机台（" + codes +
               "），但都还没有坐标（pos_x/pos_y 为空），无法画机位图。补坐标后这里会自动出现。"];
      }
      if (why) {
        renderTray(S.machines.filter(function (m) { return !hasPos(m); }));
        /* 说明页同样要能返回。以前 .drill-back 只在"正常机位图"那条路径创建，
           于是这四种说明页（asrs / storage / 机台未录入 / 机台未布点）在触摸屏上
           **没有任何出路** —— 大屏通常没有键盘，Esc 等于不存在。 */
        var oldB = $.wrap.querySelector(".drill-back");
        if (oldB) oldB.remove();
        var backBtn = document.createElement("button");
        backBtn.className = "drill-back";
        backBtn.type = "button";
        backBtn.innerHTML = '<span class="ms" aria-hidden="true">arrow_back</span>返回全厂视图';
        backBtn.addEventListener("click", function () { setHash({ level: "plant" }); });
        $.wrap.appendChild(backBtn);
        stage.className = "stage single";
        stage.style.gridTemplateColumns = "1fr";
        var pnl = document.createElement("div");
        pnl.className = "panel";
        var hd0 = document.createElement("div");
        hd0.className = "panel-hd";
        var b0 = document.createElement("b");
        b0.textContent = (z0.name || z0.code) + " · " + why[0];
        hd0.appendChild(b0);
        pnl.appendChild(hd0);
        var body = document.createElement("div");
        body.className = "panel-empty";
        body.textContent = why[1];
        pnl.appendChild(body);
        /* 跨屏跳转：数据在另一块屏上时，给一个能点的去处。
           大屏通常没有键盘/地址栏，只写"去仓库大屏查看"等于让人自己找 ——
           而这一屏本来就是挂在墙上没人操作的。 */
        if (why.cross) {
          var xa = document.createElement("a");
          xa.className = "panel-crosslink";
          xa.href = why.cross.href;
          xa.textContent = why.cross.text + " →";
          pnl.appendChild(xa);
        }
        /* 机台没录 ≠ 这里什么都没发生。composite 就是实例：0 台机、1 张在制
           （按区域声明归属）。所以只要 metrics 给了这一行的数，就把它显示出来 ——
           否则"机台未录入"会被读成"这区是空的"，而那 1 张单就被一句话抹掉了。 */
        var zr = zoneMetricsRow(z0);
        if (zr && zr.attribution !== "none" && (zr.open_wo != null || zr.overdue_wo != null)) {
          var line = document.createElement("div");
          line.className = "panel-empty";
          line.style.marginTop = "6px";
          line.textContent = "本区在制 " + (zr.open_wo == null ? "—" : zr.open_wo) +
            " 张 · 超期 " + (zr.overdue_wo == null ? "—" : zr.overdue_wo) + " 张" +
            (zr.attribution === "declaration" ? "（按区域声明归属）" : "");
          pnl.appendChild(line);
        }
        stage.appendChild(pnl);
        return;
      }
    }

    /* 先渲染托盘：它的出现会让 .stage 多出 40px 底部留白（见 CSS 的 :has 规则），
       而机器是按面板的**像素尺寸**摆放的 —— 顺序反了就会按旧高度摆放，
       最后一行被画到面板外面（实测踩过：制袋最后一行被托盘切掉）。 */
    renderTray(S.machines.filter(function (m) { return !hasPos(m); }));

    var groups = buildGroups(S.zoneMachines || S.machines);
    var drilledGroup = null;
    groups.forEach(function (g) { if (g.code === S.drillWorkshop) drilledGroup = g; });
    /* L3 单区：只要在这一级，就一定是单面板（哪怕 zone 内的 workshop 不唯一，
       也该在一个框里按 workshop 分块，而不是拆成 2×2 跑到屏幕另一边去）。 */
    if (!drilledGroup && S.nav.level === "zone" && groups.length) drilledGroup = groups[0];

    var panels = drilledGroup ? [drilledGroup] : groups;
    stage.className = "stage" + (drilledGroup ? " single" : "");
    stage.style.gridTemplateColumns = drilledGroup ? "1fr"
      : (panels.length <= 1 ? "1fr" : (panels.length === 2 ? "1fr 1fr" : "1fr 1fr"));

    if (!panels.length) {
      var e = document.createElement("div");
      e.className = "panel-empty";
      e.textContent = S.degraded
        ? "机台接口不可用，且兜底快照里也没有可用坐标 —— 无法绘制车间平面。"
        : "没有任何机台带坐标（pos_x/pos_y 为空）。请在主数据里补坐标。";
      stage.appendChild(e);
      return;
    }

    var built = [];
    panels.forEach(function (g) {
      var panel = document.createElement("div");
      panel.className = "panel";
      /* 四角 L 形装饰角标：一个 .corners 子元素 + 4 个伪元素（见 twin.html §2） */
      var cnr = document.createElement("span");
      cnr.className = "corners";
      cnr.setAttribute("aria-hidden", "true");
      panel.appendChild(cnr);

      var hd = document.createElement("div");
      hd.className = "panel-hd";
      var nm = document.createElement("b");
      /* L3 的标题必须是 zone.name（区域名），不是 workshop 的显示名 ——
         「立体袋车间（1F）」和「制袋车间」不是一回事，而 L3 看的是一个区域。 */
      var ptitle = g.label || g.code;
      if (S.nav.level === "zone" && S.nav.zone) {
        ptitle = S.nav.zone.name || ptitle;
      }
      nm.textContent = ptitle;
      var cnt = document.createElement("span");
      var run = g.machines.filter(function (m) { return m.status === "running"; }).length;
      var flt = g.machines.filter(function (m) { return m.status === "fault"; }).length;
      cnt.textContent = g.machines.length + " 台 · " + run + " 运行";
      hd.appendChild(nm); hd.appendChild(cnt);
      if (flt) {
        var f = document.createElement("span");
        f.className = "pfault";
        f.textContent = flt + " 故障";
        hd.appendChild(f);
      }
      /* L3 单区：显示「今日报工 N 笔」。
         **只显示笔数，不显示数量** —— `mes.ReportRecord` 没有 `unit` 字段，
         现场按工序习惯单位报工时，`qty` 会在同一张工单内混单位且不报错；
         而笔数（"今天发生过几次报工"）与单位无关，永远正确。
         笔数取自 `reported_today_n`（Count），**不是** `reported_today.length` ——
         后者是按单位聚合后的行数，一个区只有一种单位时它恒等于 1，看起来完全合法。
         **判据是语义不是写法**：`Object.keys(...).length`、`rows.filter(...).length` 同样违规，
         只是静态扫描抓不到；换个写法不等于没违规（有数据时探针会红）。 */
      if (S.nav.level === "zone" && S.nav.zone) {
        var zr2 = zoneMetricsRow(S.nav.zone);
        var rep = document.createElement("span");
        rep.className = "prep";
        rep.textContent = "今日报工 " + (zr2 ? (zr2.reported_today_n == null ? "—" : zr2.reported_today_n) : "—") + " 笔";
        rep.title = "只显示笔数：报工记录没有单位字段，数量可能混单位，暂不当产量显示";
        hd.appendChild(rep);
      }
      if (!drilledGroup) {
        var hint = document.createElement("span");
        hint.className = "pzoom";
        hint.textContent = "点开看详情";
        hd.appendChild(hint);
      }
      panel.appendChild(hd);

      var plot = document.createElement("div");
      plot.className = "plot";
      panel.appendChild(plot);

      if (!drilledGroup) {
        /* ⚠ 这里以前是 `S.drillWorkshop = g.code; render()` —— 写的是**派生字段**，
           下一次 render 会被 syncNavDerived() 覆盖回 null，所以**点了完全没反应**
           （实测 before/after 都是 #plant、4 个面板）。
           菜单删掉之后，这是从"全厂 2×2"下钻的唯一入口，必须是真通的：
           写 hash → hashchange 统一落地（§6.2「hash 是唯一真相」）。 */
        panel.addEventListener("click", function (ev) {
          if (ev.target.closest && ev.target.closest(".mc")) return;
          goWorkshop(g.code);
        });
      }
      stage.appendChild(panel);
      built.push({ group: g, plot: plot });
    });

    /* 第二遍：先让面板进 DOM 拿到像素尺寸，再按 mm→px 比例摆放。
       比例 = min(plotW/bboxW, plotH/bboxH)，居中留白 —— 保证**真实比例**，
       不拉伸厂房（拉伸会让"这条通道到底多宽"变成假信息）。 */
    /* 若浏览器还没完成布局（clientWidth/Height 为 0），不要按 0 摆放 ——
       那会把机器全堆到左上角。等一帧重来一次即可。 */
    var needRetry = false;
    built.forEach(function (b) {
      var g = b.group, plot = b.plot;
      var pw = plot.clientWidth, ph = plot.clientHeight;
      if (!pw || ph < 20) { needRetry = true; return; }
      /* 留 8px 内边距：不留的话最外圈机器会贴着面板边框，
         看起来像"被裁掉了"，而其实几何是准的（实测误判过一次）。 */
      var pad = 8;
      var scale = Math.min((pw - pad * 2) / g.w, (ph - pad * 2) / g.h);
      var offX = (pw - g.w * scale) / 2;
      var offY = (ph - g.h * scale) / 2;
      g.machines.forEach(function (m) {
        var f = footprint(m);
        var w = Math.max(4, f.w * scale), h = Math.max(4, f.h * scale);
        plot.appendChild(machineNode(m, {
          left: offX + (m.pos_x - g.minX) * scale,
          top: offY + (m.pos_y - g.minY) * scale,
          w: w, h: h, scale: scale
        }));
      });
      /* 比例尺：让"多密"这件事可被检验，而不是凭感觉 */
      var bar = document.createElement("div");
      bar.className = "scalebar";
      var mm = g.w >= g.h ? Math.round(g.w / 4 / 1000) * 1000 : Math.round(g.h / 4 / 1000) * 1000;
      mm = Math.max(1000, mm);
      bar.innerHTML = '<i style="width:' + Math.round(mm * scale) + 'px"></i><span>' +
        (mm / 1000) + " m</span>";
      plot.appendChild(bar);
    });
    if (needRetry && (S._retry = (S._retry || 0) + 1) <= 3) {
      /* 最多重试 3 帧：容器永远量不到高度时（比如页面在后台标签页里），
         无限 rAF 会变成 CPU 空转。超过就给上一次的结果，不再折腾。 */
      requestAnimationFrame(function () {
        if (!S.hidden) renderFloor();
      });
      return;
    }
    S._retry = 0;

    /* 下钻返回 */
    var oldBack = $.wrap.querySelector(".drill-back");
    if (oldBack) oldBack.remove();
    if (drilledGroup) {
      var back = document.createElement("button");
      back.className = "drill-back";
      back.type = "button";
      back.innerHTML = '<span class="ms" aria-hidden="true">arrow_back</span>返回全厂视图';
      /* ⚠ 这里以前是 `S.drillWorkshop = null; render()`。
         `drillWorkshop` 现在是从 nav 派生出来的（`syncNavDerived`），
         清掉它下一次 render 又派发回来 —— 表现就是"点了没反应、hash 一字未变"。
         返回类按钮**只能写 hash**，不能改派生状态（§6.2「hash 是唯一真相」）。 */
      back.addEventListener("click", function () { setHash({ level: "plant" }); });
      $.wrap.appendChild(back);
    }
  }

  /* 车间 → 它"物理上"在哪个区（R1 唯一持有），然后跳过去。
     ⚠ 不能取"第一个声明了该车间的区"：`bag` 被 6 个区声明，而它的 80 台机台
     只在 4#2F 的 bag-4 —— 按声明顺序抓到的是 silk（0 台机），会跳进「机台未录入」。
     所以按**该区内机台数最多**挑；全为 0 时再退到第一个声明区。
     这个逻辑原来在顶部菜单的点击处理里；菜单删了（用户要求空间切换只走 2.5D 图），
     但**这条"取哪个区"的判据必须留下** —— 它现在是"点 #plant 面板下钻"的实现。 */
  function goWorkshop(ws) {
    if (!ws) return;
    var cands = [];
    (S.site && S.site.buildings || []).forEach(function (bd) {
      (bd.floors || []).forEach(function (f) {
        (f.zones || []).forEach(function (z) {
          if (z.workshop === ws && z.access !== "none" &&
              z.display_mode !== "non_production") {
            cands.push({ b: bd.code, f: f.level, z: z.code, n: machinesOfZone(z).length });
          }
        });
      });
    });
    if (!cands.length) return;          // 结构还没到：等下次渲染再试，别写派生字段
    var best = cands[0];
    for (var i = 1; i < cands.length; i++) if (cands[i].n > best.n) best = cands[i];
    setHash({ level: "zone", b: best.b, f: best.f, z: best.z });
  }

  function machineNode(m, box) {
    var meta = STATUS_META[m.status] || { label: m.status || "未知", color: "var(--text-3)", pill: "mute" };
    var mode = modeFor(box.w, box.h);
    var node = document.createElement("button");
    node.type = "button";
    /* 类名映射注意：卡片档输出 .mcard，**不能**输出 .card ——
       右栏面板就用了 .card（带 position:relative + 玻璃底），撞名会把
       这里 .mc 的 position:absolute 覆盖掉，机器退化成"按静态位置往下堆"，
       屏上就是斜着一列。见 twin.html 里 .mc 的注释。 */
    node.className = "mc " + (mode === MODE.card ? "mcard" : (mode === MODE.tag ? "tag" : "block")) +
      (m.status === "running" ? " run" : "") +
      (m.status === "fault" ? " fault" : "") +
      (S.selectedMachine === m.code ? " sel" : "");
    node.style.left = box.left + "px";
    node.style.top = box.top + "px";
    node.style.width = box.w + "px";
    node.style.height = box.h + "px";
    node.style.setProperty("--mc-c", meta.color);
    node.dataset.code = m.code;

    var wo = activeWoOf(m.code);
    var dp = dispatchOf(m.code);

    if (mode === MODE.card) {
      var code = document.createElement("span");
      code.className = "mc-code";
      code.textContent = m.code;
      var st = document.createElement("span");
      st.className = "mc-st";
      st.textContent = meta.label;
      var line1 = document.createElement("div");
      line1.className = "mc-l1";
      line1.appendChild(st);
      var woEl = document.createElement("span");
      woEl.className = "mc-wo";
      woEl.textContent = wo ? "WO" + String(wo.wo_no).replace(/^WO-\d{8}/, "") : "无工单";
      line1.appendChild(woEl);
      node.appendChild(code);
      node.appendChild(line1);
      if (dp) {
        var out = document.createElement("div");
        out.className = "mc-out";
        /* 口径：这是该机台**当前派工单的累计完成量**，不是"当班产量"。
           当班产量需要按 08:00/20:00 班次窗口聚合报工流水，现有接口不提供，
           所以标签必须说实话（显示一个口径对不上的数字比不显示更糟）。 */
        out.textContent = "本单 " + num(dp.done_qty, 1) + "/" + num(dp.plan_qty, 1);
        node.appendChild(out);
      }
      if (wo) {
        var bar = document.createElement("div");
        bar.className = "mc-bar";
        var i = document.createElement("i");
        i.style.width = Math.max(0, Math.min(100, Number(wo.progress_pct) || 0)) + "%";
        bar.appendChild(i);
        node.appendChild(bar);
      }
    } else if (mode === MODE.tag) {
      var c2 = document.createElement("span");
      c2.className = "mc-code";
      c2.textContent = box.w >= 70 ? m.code : shortCode(m.code);
      node.appendChild(c2);
    }

    node.title = m.code + " " + (m.name || "") +
      "\n车间：" + (m.workshop_display || m.workshop) +
      "\n状态：" + meta.label +
      (hasPos(m) ? ("\n占地：" + (m.pos_w || "?") + "×" + (m.pos_h || "?") + " mm，坐标 " +
        m.pos_x + "," + m.pos_y) : "\n未布点") +
      (wo ? ("\n工单：" + wo.wo_no + " 进度 " + num(wo.progress_pct, 1) + "%") : "\n工单：无") +
      (dp ? ("\n本单累计完成 " + num(dp.done_qty, 1) + " / " + num(dp.plan_qty, 1)) : "");

    node.addEventListener("click", function (ev) {
      ev.stopPropagation();
      openDrawer(m.code);
    });
    return node;
  }

  function renderTray(unplaced) {
    var tray = $.tray, bd = $.trayBd;
    if (!tray || !bd) return;
    bd.innerHTML = "";
    if (!unplaced.length) { tray.hidden = true; return; }
    tray.hidden = false;
    txt($.trayHd, "未布点 " + unplaced.length + " 台（无 pos_x/pos_y，点击查看）");
    unplaced.forEach(function (m) {
      var meta = STATUS_META[m.status] || { label: m.status, color: "var(--text-3)" };
      var b = document.createElement("button");
      b.type = "button";
      b.className = "chip";
      b.style.setProperty("--c", meta.color);
      var dot = document.createElement("i");
      var t = document.createElement("span");
      t.textContent = m.code;
      b.appendChild(dot); b.appendChild(t);
      b.title = m.code + " " + (m.name || "") + " · " + meta.label +
        " · " + (m.workshop_display || m.workshop) + "（主数据里没有坐标）";
      b.addEventListener("click", function () { openDrawer(m.code); });
      bd.appendChild(b);
    });
  }

  /* ==================== KPI ==================== */
  /* 底栏两个独立角标：未归属单（张）与今日报工（按单位分组）。
     红线：两者**不可相加** —— 前者是工单张数，后者跨 4 种计量单位（万个/个/米/卷），
     加起来的数没有物理意义。也正因为不可相加，它们是两个格子而不是一个。 */
  function renderExtraKpis() {
    var m = S.siteMetrics;
    var un = (m && m.unattributed) ? m.unattributed.open_wo : null;
    if ($.kUnattr) {
      txt($.kUnattr, un == null ? "—" : String(un));
      if ($.kpiUnattr) {
        $.kpiUnattr.className = "kpi" + (un ? " err" : "");
        $.kpiUnattr.title = un == null
          ? "指标接口未到，暂时没有这个数"
          : un ? "有 " + un + " 张工单归不到任何楼栋（车间跨楼，按契约不摊派）—— 该去治理数据了"
               : "所有未完工工单都归到了具体楼栋";
      }
    }
    /* 底栏报工：**只显示笔数**。
       `qty` 保留在接口里但**不当产量显示** —— `mes.ReportRecord` 没有 `unit` 字段，
       现场按工序习惯单位报工时，同一张工单内的数量可能混单位，且不报任何错。
       笔数与单位无关，是唯一永远正确的量。等 `ReportRecord` 补单位或甲方确认口径后再显示数量，
       届时只改这一处，接口不用动。 */
    var n = (m && m.report_today) ? m.report_today.total_n : null;
    if ($.kRepVal) {
      txt($.kRepVal, n == null ? "—" : String(n));
      if ($.kRepUnit) txt($.kRepUnit, "笔");
      if ($.kpiRep) {
        $.kpiRep.title = n == null
          ? "指标接口未到，暂时没有这个数"
          : "今日共 " + n + " 笔报工（数量暂不显示：报工记录无单位字段，跨工序可能混单位）";
      }
    }
  }

  function renderKpis() {
    var ms = S.machines;
    var run = ms.filter(function (m) { return m.status === "running"; }).length;
    var stb = ms.filter(function (m) { return m.status === "standby"; }).length;
    var flt = ms.filter(function (m) { return m.status === "fault"; }).length;
    var total = ms.length;
    var unplaced = ms.filter(function (m) { return !hasPos(m); }).length;
    var wip = S.workOrders.filter(function (w) {
      return w.status === "running" || w.status === "not_started" || w.status === "released";
    }).length;

    txt($.kTotal, total ? String(total) : "—");
    renderExtraKpis();
    txt($.kWo, String(wip));
    var split = document.querySelector(".machine-split");
    if (split) [run, stb, flt].forEach(function (n, index) {
      split.children[index].style.width = (total ? 100 * n / total : 0) + "%";
    });
    txt($.gRun, String(run));
    txt($.gIdle, String(stb));
    txt($.gFault, String(flt));
    txt($.gOff, total ? String(unplaced) : "—");
  }

  /* ==================== 推导"伪报警" ====================
     现在没有 AlarmEvent 模型，只有 Machine.status / WorkOrder 时间与进度 / DispatchList。
     所以这一栏是按业务规则**推导**的异常，不是设备报警流；每条都把依据写在 desc 里。
     125 台里 122 台是待机且没有工单 —— 如果逐条报"待机无工单"，报警区会变成车间名册，
     真正的异常反而被埋掉。所以这类只给**聚合数**，不逐条列（见下面 rule 6）。 */
  function buildAlarms() {
    var out = [];
    var now = new Date();

    S.machines.forEach(function (m) {
      if (m.status === "fault") {
        out.push({
          sev: 1, machine: m.code, title: "机台故障：" + m.code,
          desc: (m.name || "") + " · " + (m.workshop_display || m.workshop)
        });
      }
      if (m.status === "maintenance") {
        out.push({
          sev: 3, machine: m.code, title: "保养中：" + m.code,
          desc: (m.name || "")
        });
      }
    });

    S.workOrders.forEach(function (w) {
      var ps = w.plan_start ? new Date(String(w.plan_start).replace(" ", "T")) : null;
      var pe = w.plan_end ? new Date(String(w.plan_end).replace(" ", "T")) : null;
      if (w.status !== "done" && pe && pe < now) {
        out.push({
          sev: 1, machine: w.machine_code, title: "工单超期：" + w.wo_no,
          desc: "计划完工 " + fmtDateTime(w.plan_end) + "，当前进度 " + num(w.progress_pct, 1) + "%"
        });
      }
      if (w.status === "not_started" && ps && ps < now) {
        out.push({
          sev: 2, machine: w.machine_code, title: "未开工：" + w.wo_no,
          desc: "计划开工 " + fmtDateTime(w.plan_start) + " 已过，仍是未开工"
        });
      }
      if (w.status === "running" && ps && pe && pe > ps) {
        var timePct = (now - ps) / (pe - ps) * 100;
        var gap = timePct - Number(w.progress_pct || 0);
        if (timePct > 5 && timePct < 100 && gap > 15) {
          out.push({
            sev: 2, machine: w.machine_code, title: "进度滞后：" + w.wo_no,
            desc: "时间进度 " + num(timePct, 0) + "% / 产量进度 " + num(w.progress_pct, 1) +
              "%（差 " + num(gap, 0) + " 个点）"
          });
        }
      }
    });

    /* 状态不一致：工单在制、机台却报待机。seed 数据里真实存在，现场最该核对这一类。 */
    S.machines.forEach(function (m) {
      if (m.status !== "standby") return;
      var runningWo = S.workOrders.filter(function (w) {
        return w.machine_code === m.code && w.status === "running";
      })[0];
      if (runningWo) {
        out.push({
          sev: 2, machine: m.code, title: "状态不一致：" + m.code,
          desc: "工单 " + runningWo.wo_no + " 在制，但机台状态为待机（需现场核对）"
        });
      }
    });

    /* 聚合项：待机且无在制工单。不逐条列，只给数 —— 见本函数头部说明。 */
    var idleNoWo = S.machines.filter(function (m) {
      if (m.status !== "standby") return false;
      return !S.workOrders.some(function (w) {
        return w.machine_code === m.code && w.status !== "done";
      });
    });
    if (idleNoWo.length) {
      var byWs = {};
      idleNoWo.forEach(function (m) {
        var k = m.workshop_display || m.workshop;
        byWs[k] = (byWs[k] || 0) + 1;
      });
      out.push({
        sev: 3, count: idleNoWo.length, title: "待机且无在制工单：" + idleNoWo.length + " 台",
        desc: Object.keys(byWs).map(function (k) { return k + " " + byWs[k]; }).join(" · ") +
          "（数量级过大，不逐条列出；点机台看详情）"
      });
    }

    out.sort(function (a, b) { return a.sev - b.sev; });
    return out;
  }

  function renderAlarms() {
    var box = $.alarmBox;
    box.innerHTML = "";
    if (!S.alarms.length) {
      var e = document.createElement("div");
      e.className = "empty";
      e.textContent = "当前没有从状态/工单推导出的异常。";
      box.appendChild(e);
    } else {
      S.alarms.slice(0, 30).forEach(function (a) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "alarm s" + a.sev;
        var sev = document.createElement("i");
        sev.className = "sev";
        var wrap = document.createElement("div");
        var t = document.createElement("div");
        t.className = "alarm-t";
        t.textContent = a.title;
        var d = document.createElement("div");
        d.className = "alarm-d";
        d.textContent = a.desc;
        wrap.appendChild(t); wrap.appendChild(d);
        b.appendChild(sev); b.appendChild(wrap);
        if (a.machine) {
          b.title = "点击定位到机台 " + a.machine;
          b.addEventListener("click", function () { openDrawer(a.machine); });
        }
        box.appendChild(b);
      });
      if (S.alarms.length > 30) {
        var more = document.createElement("div");
        more.className = "empty";
        more.textContent = "另有 " + (S.alarms.length - 30) + " 条未显示（按严重度排序取前 30）";
        box.appendChild(more);
      }
    }
    if ($.alarmTag) $.alarmTag.title = "依据机台状态与工单进度推导";
    var severe = S.alarms.filter(function (a) { return a.sev === 1; }).length;
    txt($.alarmTag, severe + " 严重 · 共 " + S.alarms.length + " 条");
  }

  /* ==================== 库存 ==================== */
  function renderStock() {
    var box = $.stockBox;
    box.innerHTML = "";
    if (!S.inventory.length) {
      var e = document.createElement("div");
      e.className = "empty";
      e.textContent = "未取到库存数据。";
      box.appendChild(e);
      return;
    }
    /* 按 **(material_code, unit)** 分组，不再只按 material_code。
       为什么：`wms.Inventory` 的 `material_code` 与 `unit` 都是**自由文本 CharField**，
       没有主档表、没有 choices、没有约束 —— 所以"每个物料只有一个基准单位"这句话
       在数据层**无处安放**，跨批次求和时"用第一行的单位代表整组"就是一个静默错误
       （数量加对了，单位说错了）。宁可多一行，也不做跨单位求和。
       ⚠ `unit` 仍是自由文本，所以 `kg` / `KG` / `公斤` 会是三个组 ——
       **不在这层做归一化**：归一化要有一张权威别名表，前端自己猜就是第二份事实。
       因此同一物料出现多个单位组时，行上打「单位不一致」标记把它显式说出来。 */
    var agg = {};
    S.inventory.forEach(function (r) {
      var unit = String(r.unit == null ? "" : r.unit).trim();   // 只去首尾空白
      var k = r.material_code + "\u0000" + unit;
      if (!agg[k]) {
        agg[k] = { code: r.material_code, name: r.material_name || r.material_code,
                   qty: 0, unit: unit, n: 0 };
      }
      agg[k].qty += Number(r.quantity) || 0;
      agg[k].n += 1;
    });
    /* `unitGroups` **基于全集**（`S.inventory` 是 getAll 翻完所有页后的完整数组，
       本页也没有关键字筛选/分页），所以这个角标回答的是"该物料在本库里有没有多单位"，
       而不是"当前看到的这几行里有没有"。**判定不能被当前视图裁剪** ——
       若将来加筛选/分页，这里必须改成基于全量（或让后端直接下发 `multi_unit`），
       否则会出现"筛一下角标就消失，但数据问题还在"。 */
    var unitGroups = {};                       // material_code 下有几个单位组（全集口径）
    Object.keys(agg).forEach(function (k) {
      var c = agg[k].code;
      unitGroups[c] = (unitGroups[c] || 0) + 1;
    });
    Object.keys(agg).slice(0, 8).forEach(function (k) {
      var a = agg[k];
      var row = document.createElement("div");
      row.className = "stk";
      var nm = document.createElement("span");
      nm.className = "sn";
      nm.textContent = a.name;
      var v = document.createElement("span");
      v.className = "sv";
      v.textContent = num(a.qty, 1) + " " + (a.unit || "");
      var c = document.createElement("span");
      c.className = "sc";
      c.textContent = a.n + " 批";
      row.appendChild(nm); row.appendChild(v); row.appendChild(c);
      if (unitGroups[a.code] > 1) {
        var flag = document.createElement("span");
        flag.className = "sunit";
        flag.textContent = "单位不一致";
        flag.title = "同一物料在本库有 " + unitGroups[a.code] +
          " 种单位（分组显示、不跨单位相加）。若看起来是同一个单位，多为录入写法不同。";
        row.appendChild(flag);
      }
      box.appendChild(row);
    });
    var note = document.createElement("div");
    note.className = "note";
    note.textContent = "按物料和单位汇总，未设置安全库存。";
    box.appendChild(note);
  }

  /* ==================== 达成率图（ECharts / CSS 降级） ==================== */
  function rateData() {
    var rows = (S.summary && S.summary.workshop_rates) || [];
    return rows.map(function (r) {
      return {
        code: r.workshop,
        name: workshopLabel(r.workshop, r.workshop_display),
        rate: Number(r.rate) || 0,
        plan: Number(r.plan_qty) || 0,
        good: Number(r.good_qty) || 0
      };
    });
  }

  function renderRateChart() {
    var rows = rateData();
    var box = $.rateChart;

    if (!window.echarts) {
      box.className = "rate-fb";
      box.innerHTML = "";
      if (!rows.length) { box.innerHTML = '<div class="empty">暂无数据</div>'; return; }
      rows.forEach(function (r) {
        var d = document.createElement("div");
        d.className = "rate-row";
        var n = document.createElement("span"); n.className = "rn"; n.textContent = r.name;
        var b = document.createElement("span"); b.className = "rb";
        var i = document.createElement("i"); i.style.width = Math.max(0, Math.min(100, r.rate)) + "%";
        b.appendChild(i);
        var v = document.createElement("span"); v.className = "rv"; v.textContent = num(r.rate, 1) + "%";
        d.appendChild(n); d.appendChild(b); d.appendChild(v);
        box.appendChild(d);
      });
      S.cdnMissing = true;
      showHint("ECharts 未加载（CDN 不可用），右栏图表已降级为 CSS 条形图；平面图不依赖 CDN，显示不受影响。", true);
      return;
    }

    if (!S.chart) S.chart = window.echarts.init(box, null, { renderer: "canvas" });
    var accent = toRgba(cssVar("--accent", "#6366f1"), "rgba(99,102,241,1)");
    var text3 = toRgba(cssVar("--text-3", "#94a3b8"), "rgba(148,163,184,1)");
    var line = toRgba(cssVar("--line", "#e2e8f0"), "rgba(226,232,240,1)");
    S.chart.setOption({
      animationDuration: 300,
      grid: { left: 4, right: 44, top: 4, bottom: 2, containLabel: true },
      tooltip: {
        trigger: "item",
        formatter: function (p) {
          var r = rows[p.dataIndex];
          return r.name + "<br/>达成率 " + num(r.rate, 1) + "%<br/>计划 " +
            num(r.plan, 1) + " / 良品 " + num(r.good, 1);
        }
      },
      xAxis: { type: "value", max: 100, show: false },
      yAxis: {
        type: "category", inverse: true,
        data: rows.map(function (r) { return r.name; }),
        axisLine: { lineStyle: { color: line } },
        axisTick: { show: false },
        axisLabel: { color: text3, fontSize: 10.5, width: 62, overflow: "truncate" }
      },
      series: [{
        /* barWidth 10：柱子在 200px 高的卡片里只有 8px 宽时，缩略/远看几乎不可见
           —— 这是"以为柱子没画出来"的常见误判来源，宁可略粗。 */
        type: "bar", barWidth: 10, itemStyle: { color: accent, borderRadius: 4 },
        data: rows.map(function (r) { return r.rate; }),
        label: {
          show: true, position: "right", color: text3, fontSize: 10,
          formatter: function (p) { return num(p.value, 0) + "%"; }
        }
      }]
    }, true);
  }

  /* ==================== 数据新鲜度 ==================== */
  function renderFresh() {
    var okN = 0, all = 0, bad = [];
    var NAMES = { machines: "机台", workOrders: "工单", dispatches: "派工",
                  summary: "KPI", inventory: "库存", layout: "兜底布局" };
    Object.keys(S.sources).forEach(function (k) {
      all++;
      if (S.sources[k].ok) okN++; else bad.push(NAMES[k] || k);
    });

    var placed = S.machines.filter(hasPos).length;
    if (S.lastOk) {
      var t = fmtTime(S.lastOk);
      var rest = (S.degraded ? " · 演示机台（非现场数据） " : " · 来源 MES · 机台 ") + S.machines.length +
        " 台（已布点 " + placed + "）· 接口 " + okN + "/" + all;
      /* 时间戳拆成 <b>时间 + <span>其余：**textContent 与原来逐字相同**
         （"截至 HH:MM:SS · 来源 MES · …"），只是把时刻加大加亮。
         数据时间戳必须常驻 —— 它比任何动画都重要：没有它，屏上的数字是几点的没人知道。 */
      if ($.fresh) {
        $.fresh.innerHTML = "<b>截至 " + esc(t) + "</b><span>" + esc(rest) + "</span>";
      }
      if ($.freshBox) $.freshBox.title = "截至 " + t + rest;
      $.live.className = "dot-live" + (bad.length ? " stale" : "");
      if (bad.length) {
        showHint((S.degraded ? "机台显示的是演示数据，非现场数据。" : "") +
          "以下数据源本次未取到：" + bad.join("、") + "。页面其余部分照常显示，30 秒后自动重试。", S.degraded);
      } else if (!S.cdnMissing) {
        hideHint();
      }
    } else {
      txt($.fresh, "尚未取到数据");
      $.live.className = "dot-live off";
    }
  }

  var hintTimer = null;
  /* 提示条会占掉 .body 的高度（约 19~30px），而机台是按**摆位那一刻**的绘图区高度
     算坐标的 —— 提示条一出现，每块面板最后一整排就会被 `.plot{overflow:hidden}` 裁掉。
     实测（拦掉 wms/inventories 让提示条出现）：绘图区 391px → 372px，
     可见性 125/125 → 105/125（制袋少 10 台、凹印/淋膜各少 5 台，正好一排）。
     这条最阴的地方是：**只在降级时发生**，也就是最需要看板保持正确的时候。
     所以提示条每次显示/隐藏后都要重新摆位（等价于立刻跑一次布局，而不是等 30 秒轮询）。 */
  function relayoutAfterHint() {
    /* 用 rAF 等一帧，让 class 引起的回流先完成，否则量到的还是旧高度 */
    (window.requestAnimationFrame || function (f) { return setTimeout(f, 16); })(function () {
      if (!S.hidden) renderFloor();
    });
  }
  function showHint(msg, sticky) {
    $.hint.textContent = msg;
    var wasShown = $.hint.classList.contains("show");
    $.hint.classList.add("show");
    if (!wasShown) relayoutAfterHint();
    if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
    if (!sticky) hintTimer = setTimeout(function () {
      $.hint.classList.remove("show");
      relayoutAfterHint();          /* 收起来同样会「长高」绘图区，也要重摆 */
    }, 20000);
  }
  function hideHint() {
    if (!$.hint.classList.contains("show")) return;
    $.hint.classList.remove("show");
    relayoutAfterHint();
  }

  /* ==================== 机台详情抽屉 ==================== */
  /* 跳工作台的入口。
     改之前先读（这几条都是踩过才写下的）：
     1) **只做链接，不在大屏里长出编辑表单**。编辑只在工作台一处发生，
        否则必然出现"大屏改了一半、工作台还拿着旧数据"这种对不上的情况。
     2) `target=_blank`：这块屏是车间墙上常驻的，点一下就整页跳走等于把看板关了，
        操作工回来还得重新点菜单、等下一个 30 秒轮询。
     3) `?no=` 现在是**工作台已支持的**深链参数（app.js 解析 → 命中则高亮该行 +
        顶部提示 + scrollIntoView；**找不到就静默退化到列表页**，不弹错也不筛空）。
        参数按单号**完全相等**匹配，所以这里必须原样传 `wo_no` / `dispatch_no`，
        不做 encode —— 单号是 `WO-YYYYMMDD-NNNN(-NN)` 这种纯字母数字加连字符，
        编码与否结果一样，但原样传才不会和 app.js 的匹配口径分叉。
     4) 单号为空时**不带参数**（退化成列表页）。绝不能拼出 `?no=undefined` ——
        那会让工作台按 "undefined" 去匹配，既不命中也不报错，是最难查的一种静默失效。 */
  function wbLink(page, label, title, no) {
    var a = document.createElement("a");
    a.className = "wblink";
    a.href = "/app/#" + page + (no ? "?no=" + no : "");
    a.target = "_blank";
    a.rel = "noopener";
    a.title = title || "在工作台打开";
    var icon = document.createElement("span");
    icon.className = "ms";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "open_in_new";
    a.appendChild(icon);
    a.appendChild(document.createTextNode(label));
    return a;
  }

  var modelDetailCleanup = null;
  var modelDetailGeneration = 0;
  function openDrawer(code) {
    modelDetailGeneration++;
    if (modelDetailCleanup) { modelDetailCleanup(); modelDetailCleanup = null; }
    var m = null;
    for (var i = 0; i < S.machines.length; i++) {
      if (S.machines[i].code === code) { m = S.machines[i]; break; }
    }
    if (!m) return;
    closeLookup();
    if(S.selectedMachine!==code)document.dispatchEvent(new CustomEvent('twin:locate-machine', {detail:{code:code}}));
    S.selectedMachine = code;
    renderFloor();

    txt($.drName, m.name || code);
    txt($.drCode, code + " · " + workshopLabel(m.workshop, m.workshop_display));

    var meta = STATUS_META[m.status] || { label: m.status, pill: "mute" };
    var body = $.drBody;
    body.innerHTML = "";

    var sec = document.createElement("div");
    sec.className = "sec";
    sec.appendChild(secTitle("设备台账"));
    var dl = document.createElement("dl");
    dl.className = "kv";
    kv(dl, "状态", '<span class="pill ' + meta.pill + '">' + esc(meta.label) + "</span>", true);
    kv(dl, "所属车间", esc(workshopLabel(m.workshop, m.workshop_display)));
    kv(dl, "设备类型", esc(m.machine_type || "—"));
    kv(dl, "额定节拍", m.rated_speed ? num(m.rated_speed, 0) + " 件/h" : "—");
    kv(dl, "平面坐标", hasPos(m)
      ? (m.pos_x + ", " + m.pos_y + " mm（车间局部坐标）")
      : "未布点（pos_x/pos_y 为空）");
    kv(dl, "占地尺寸", m.pos_w && m.pos_h ? (m.pos_w + " × " + m.pos_h + " mm") : "—");
    kv(dl, "朝向", m.pos_rot !== null && m.pos_rot !== undefined ? (m.pos_rot + "°") : "—");
    sec.appendChild(dl);
    body.appendChild(sec);

    var modelSection = document.createElement('div');
    modelSection.className = 'sec';
    modelSection.setAttribute('data-testid', 'twin-published-model');
    body.appendChild(modelSection);
    var modelGeneration = modelDetailGeneration;
    import('/static/js/twin_model_detail.js').then(function (module) {
      if (modelGeneration !== modelDetailGeneration || S.selectedMachine !== code) return;
      var dispose = module.mount(modelSection, code);
      if (modelGeneration !== modelDetailGeneration) dispose();
      else modelDetailCleanup = dispose;
    }).catch(function () {
      modelSection.textContent = '三维模型暂不可用，原平面图与业务详情照常可用。';
    });

    var wos = S.workOrders.filter(function (w) { return w.machine_code === code; });
    var s2 = document.createElement("div");
    s2.className = "sec";
    s2.appendChild(secTitle("工单（" + wos.length + "）"));
    if (!wos.length) s2.appendChild(emptyLine("该机台当前没有挂工单。"));
    wos.forEach(function (w) {
      var row = document.createElement("div");
      row.className = "list-row";
      var l1 = document.createElement("div");
      l1.className = "lr1";
      var no = document.createElement("span");
      no.className = "lr-no";
      no.textContent = w.wo_no;
      l1.appendChild(no);
      var pill = document.createElement("span");
      pill.className = "pill " + (w.status === "done" ? "ok" : (w.status === "running" ? "warn" : "mute"));
      pill.textContent = w.status_display || w.status;
      l1.appendChild(pill);
      l1.appendChild(wbLink("workorders", "工作台",
        "在工作台 › 生产工单 打开并高亮（" + w.wo_no + "）—— 编辑统一在工作台做，本抽屉只读",
        w.wo_no));
      row.appendChild(l1);
      var l2 = document.createElement("div");
      l2.className = "lr2";
      l2.textContent = (w.product_name || "") + " · 计划 " + num(w.plan_qty, 1) +
        " / 完成 " + num(w.finished_qty, 1) + " · 进度 " + num(w.progress_pct, 1) + "%";
      row.appendChild(l2);
      var l3 = document.createElement("div");
      l3.className = "lr2";
      l3.textContent = "计划 " + fmtDateTime(w.plan_start) + " → " + fmtDateTime(w.plan_end) +
        " · 班组 " + (w.team || "—");
      row.appendChild(l3);
      s2.appendChild(row);
    });
    body.appendChild(s2);

    var ds = S.dispatches.filter(function (d) { return d.machine_code === code; });
    var s3 = document.createElement("div");
    s3.className = "sec";
    s3.appendChild(secTitle("派工（" + ds.length + "）"));
    if (!ds.length) s3.appendChild(emptyLine("该机台当前没有派工单。"));
    ds.forEach(function (d) {
      var row = document.createElement("div");
      row.className = "list-row";
      var l1 = document.createElement("div");
      l1.className = "lr1";
      var no = document.createElement("span");
      no.className = "lr-no dn";
      no.textContent = d.dispatch_no;
      l1.appendChild(no);
      var pill = document.createElement("span");
      pill.className = "pill " + (d.status === "done" ? "ok" : "warn");
      pill.textContent = d.status_display || d.status;
      l1.appendChild(pill);
      l1.appendChild(wbLink("dispatches", "编辑",
        "在工作台 › 派工单 打开并高亮（" + d.dispatch_no + "）—— 编辑统一在工作台做，本抽屉只读",
        d.dispatch_no));
      row.appendChild(l1);

      /* 父工单号必须露出来：派工单脱离工单看就是一堆没有上下文的数字。
         工单-派工是父子关系，这里用「父工单」三个字明确层级，不是并列。 */
      var l2 = document.createElement("div");
      l2.className = "lr2";
      l2.textContent = "父工单 " + (d.wo_no || "—") +
        " · " + (d.step_name || "工序未指定") +
        " · 操作工 " + (d.operator_name || "未派");
      row.appendChild(l2);

      var l3 = document.createElement("div");
      l3.className = "lr2";
      l3.textContent = "本单累计 " + num(d.done_qty, 1) + "/" + num(d.plan_qty, 1) +
        " · 进度 " + num(d.progress_pct, 1) + "%" +
        (d.remaining_qty !== undefined && d.remaining_qty !== null
          ? " · 剩余 " + num(d.remaining_qty, 1) : "");
      row.appendChild(l3);

      var pct = Math.max(0, Math.min(100, Number(d.progress_pct) || 0));
      var bar = document.createElement("div");
      bar.className = "dbar";
      var fill = document.createElement("i");
      fill.style.width = pct + "%";
      bar.appendChild(fill);
      row.appendChild(bar);

      s3.appendChild(row);
    });
    if (ds.length) {
      var wbNote = document.createElement("div");
      wbNote.className = "note";
      wbNote.textContent = "派工单在本抽屉**只读**：编辑统一在「工作台 › 派工单」里做，" +
        "避免两套编辑界面各改一半。点右上角「编辑」直接跳过去。";
      s3.appendChild(wbNote);
    }
    body.appendChild(s3);

    var s4 = document.createElement("div");
    s4.className = "sec";
    var active = activeWoOf(code);
    s4.appendChild(secTitle("最近报工" + (active ? "（" + active.wo_no + "）" : "")));
    var repBox = document.createElement("div");
    repBox.textContent = "加载中…";
    repBox.className = "note";
    s4.appendChild(repBox);
    body.appendChild(s4);

    var s5 = document.createElement("div");
    s5.className = "note";
    s5.textContent = "口径说明：机台卡片上的产量是**该机台当前派工单的累计完成量**；" +
      "「当班产量」需按班次窗口（早班 08:00–20:00 / 夜班 20:00–08:00）聚合报工流水，" +
      "暂无相关数据。机台状态以台账记录为准。";
    body.appendChild(s5);

    if (active) {
      get(B + "/mes/work-orders/" + active.id + "/reports/").then(function (list) {
        repBox.textContent = "";
        repBox.className = "";
        if (!list || !list.length) {
          repBox.textContent = "该工单暂无报工记录。";
          repBox.className = "note";
          return;
        }
        var t = document.createElement("table");
        t.className = "mini-table";
        t.innerHTML = "<thead><tr><th>报工时间</th><th>数量</th><th>良品</th><th>操作工</th></tr></thead>";
        var tb = document.createElement("tbody");
        list.slice(0, 8).forEach(function (r) {
          var tr = document.createElement("tr");
          [fmtDateTime(r.reported_at), num(r.qty, 1), num(r.good_qty, 1), r.operator || "—"]
            .forEach(function (v, idx) {
              var td = document.createElement("td");
              if (idx === 1 || idx === 2) td.className = "num";
              td.textContent = v;
              tr.appendChild(td);
            });
          tb.appendChild(tr);
        });
        t.appendChild(tb);
        repBox.appendChild(t);
      }).catch(function (e) {
        repBox.className = "note";
        repBox.textContent = "报工明细加载失败：" + e.message;
      });
    } else {
      repBox.textContent = "该机台没有可查询报工的工单。";
    }

    $.drawer.classList.add("open");
    $.drawer.setAttribute("aria-hidden", "false");
    $.mask.classList.add("open");
  }

  function closeDrawer() {
    modelDetailGeneration++;
    if (modelDetailCleanup) { modelDetailCleanup(); modelDetailCleanup = null; }
    $.drawer.classList.remove("open");
    $.drawer.setAttribute("aria-hidden", "true");
    $.mask.classList.remove("open");
    S.selectedMachine = null;
    renderFloor();
  }

  function secTitle(t) {
    var d = document.createElement("div");
    d.className = "sec-t";
    d.textContent = t;
    return d;
  }
  function emptyLine(t) {
    var d = document.createElement("div");
    d.className = "note";
    d.textContent = t;
    return d;
  }
  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function kv(dl, k, v, isHtml) {
    var dt = document.createElement("dt");
    dt.textContent = k;
    var dd = document.createElement("dd");
    if (isHtml) dd.innerHTML = v; else dd.textContent = v;
    dl.appendChild(dt); dl.appendChild(dd);
  }

  /* ==================== 主渲染 ==================== */
  function render() {
    S.alarms = buildAlarms();
    renderView();          /* 三级分派：L1/L2 走 canvas，L3/全厂走 DOM 平面图 */
    renderKpis();
    renderAlarms();
    renderStock();
    renderRateChart();
    renderFresh();
  }

  /* =====================================================================
     三级导航（L1 厂区 / L2 楼层 / L3 车间）+ 全厂 2×2
     ---------------------------------------------------------------------
     URL 是唯一真相。格式：
       无 hash / #site         → L1 厂区 2.5D（**默认首页**，用户已拍板）
       #plant                  → 全厂 2×2（现状视图，保留）
       #b:8                    → L2 楼层爆炸
       #b:8/f:0                → L2 只看 1F
       #b:8/f:0/z:fabric       → L3 单区（也接受 /w:fabric 作别名）

     三条不能破的规矩：
     1) hashchange **只重绘**，不调 loadAndRender/schedule（深链切换 = 0 请求、
        0 定时器操作，否则切层级会把轮询节奏打乱甚至重启）。
     2) 数据没到时画骨架，**不回退 plant**，也不画假的楼栋形状
        （栋数是数据不是常量，画出 12 个假块会被验收脚本误读）。
     3) 结构接口挂了**绝不自动改 hash**：停在原地 + 常驻横幅，
        只有人点「回全厂视图」才换视图 —— 数据层不许反向驱动导航层。
     ===================================================================== */

  var NAV_DEFAULT = { level: "site", b: null, f: null, z: null };

  function parseHash(raw) {
    var h = String(raw == null ? location.hash : raw).replace(/^#/, "");
    if (!h) return { level: "site", b: null, f: null, z: null };
    if (h === "site") return { level: "site", b: null, f: null, z: null };
    if (h === "plant") return { level: "plant", b: null, f: null, z: null };
    // b:<楼栋>[/f:<层>][/z|w:<区>]
    var m = /^b:([^/]+)(?:\/f:(-?\d+))?(?:\/(?:z|w):([^/]+))?$/.exec(h);
    if (!m) return { level: "site", b: null, f: null, z: null, bad: h };
    var nav = { level: "building", b: dec(m[1]), f: null, z: null };
    if (m[2] != null) { nav.f = parseInt(m[2], 10); }
    if (m[3]) { nav.z = dec(m[3]); nav.level = "zone"; }
    return nav;
  }

  function toHash(nav) {
    if (!nav || nav.level === "site") return "#site";
    if (nav.level === "plant") return "#plant";
    var s = "#b:" + enc(nav.b);
    if (nav.f != null) s += "/f:" + nav.f;
    if (nav.z) s += "/z:" + enc(nav.z);
    return s;
  }

  function enc(s) { return encodeURIComponent(String(s)); }
  function dec(s) { try { return decodeURIComponent(s); } catch (e) { return String(s); } }

  function sameNav(a, b) {
    return !!a && !!b && a.level === b.level && a.b === b.b &&
      (a.f == null ? null : a.f) === (b.f == null ? null : b.f) && a.z === b.z;
  }

  /* 用户点击唯一要做的事：写 hash。剩下的都交给 onHashChange 统一落地。 */
  function setHash(nav, replace) {
    var h = toHash(nav);
    if (location.hash === h) { onHashChange(); return; }
    if (replace && history.replaceState) {
      history.replaceState(null, "", h);
      onHashChange();
    } else {
      location.hash = h;             // 产生一条历史记录 → 浏览器后退 = 返回上一级
    }
  }

  function onHashChange() {
    var next = parseHash();
    /* 手敲/别人分享的链接常写成 #b:8（而内部生成的是 #b:8%23，因为 # 在 URL 里是锚点符）。
       两种都得认 —— 认不出时 buildingOf 返回 null，页面会静默什么都不画。 */
    next = resolveNavB(next);
    // 单层单区自动跳到 L3（0#~3#）：跳过的是"楼层选择"，不是"区域选择"
    next = collapseIfTrivial(next);
    if (sameNav(S.nav, next)) { renderView(); return; }   // 同层级：只重绘，别重置视图
    S.nav = next;
    S.view = { zoom: 1, panX: 0, panY: 0 };               // 换层级才重置缩放
    syncNavDerived();
    renderView();
  }

  /* 结构还没到时，"#b:8" 里的 8 无法与真实 code 对上（会变成 building 级但 b 对不上，
     页面静默什么都不画）。所以每次渲染前都要能重新解析一次 —— 数据到了才算数。 */
  function resolveNavB(nav) {
    if (nav && nav.b) nav.b = resolveBuildingCode(nav.b);
    return nav;
  }

  /* "8" 与 "8#" 都要能对上真实楼栋 code（现场口头只说"8 号"，图纸写"8#"） */
  function resolveBuildingCode(code) {
    var bs = (S.site && S.site.buildings) || [];
    var want = String(code);
    var i;
    for (i = 0; i < bs.length; i++) if (bs[i].code === want) return want;
    var bare = want.replace(/#$/, "");
    for (i = 0; i < bs.length; i++) {
      if (String(bs[i].code).replace(/#$/, "") === bare) return bs[i].code;
    }
    return want;
  }

  function collapseIfTrivial(nav) {
    if (nav.level !== "building" || !S.site) return nav;
    var b = buildingOf(nav.b);
    if (!b || !b.floors || b.floors.length !== 1) return nav;
    var zs = b.floors[0].zones || [];
    if (zs.length !== 1) return nav;
    return { level: "zone", b: nav.b, f: 0, z: zs[0].code };
  }

  /* 把 nav 派生到老代码依赖的那几个字段上（S.drillWorkshop 只读派生，不再被点击写） */
  function syncNavDerived() {
    var z = zoneOfNav();
    S.nav.zone = z || null;
    S.drillWorkshop = z && z.workshop ? z.workshop : null;
    S.zoneMachines = (S.nav.level === "zone" && z) ? machinesOfZone(z) : null;
  }

  function buildingOf(code) {
    var bs = (S.site && S.site.buildings) || [];
    for (var i = 0; i < bs.length; i++) if (bs[i].code === code) return bs[i];
    return null;
  }

  function floorOf(b, level) {
    if (!b || !b.floors) return null;
    for (var i = 0; i < b.floors.length; i++) if (b.floors[i].level === level) return b.floors[i];
    return null;
  }

  function zoneOfNav() {
    var b = buildingOf(S.nav.b);
    if (!b) return null;
    if (S.nav.z) {
      for (var i = 0; i < (b.floors || []).length; i++) {
        var fs = b.floors[i];
        if (S.nav.f != null && fs.level !== S.nav.f) continue;
        for (var j = 0; j < (fs.zones || []).length; j++) {
          if (fs.zones[j].code === S.nav.z) { fs.zones[j].level = fs.level; return fs.zones[j]; }
        }
      }
    }
    if (S.nav.f != null) return null;
    return null;
  }

  /* ---------- 机台 → 区域 → 楼栋 的归属（契约 P0-1：分母必须 scoped） ----------
     space_zone_code 是 (building, level, code) 里的第三段，跨楼可能重名，
     所以按 "机台的 workshop 与区的 workshop 对上" 消歧，对不上取第一个并告警。 */
  function zoneIndex() {
    if (S._zidx) return S._zidx;
    var idx = {};
    ((S.site && S.site.buildings) || []).forEach(function (b) {
      (b.floors || []).forEach(function (f) {
        (f.zones || []).forEach(function (z) {
          (idx[z.code] = idx[z.code] || []).push({
            building: b.code, level: f.level, zone: z
          });
        });
      });
    });
    S._zidx = idx;
    return idx;
  }

  function zoneEntryOf(m) {
    var code = m.space_zone_code || m.space_zone;
    if (!code) return null;
    var list = zoneIndex()[code];
    if (!list || !list.length) return null;
    if (list.length === 1) return list[0];
    for (var i = 0; i < list.length; i++) {
      if (list[i].zone.workshop && list[i].zone.workshop === m.workshop) return list[i];
    }
    return list[0];
  }

  function machinesOfZone(z) {
    return S.machines.filter(function (m) {
      var e = zoneEntryOf(m);
      return e && e.zone === z;
    });
  }

  function machinesOfBuilding(code) {
    return S.machines.filter(function (m) {
      var e = zoneEntryOf(m);
      return e && e.building === code;
    });
  }

  /* ---------- 视图分派 ----------
     zone（第三级：车间 / 库区）也走 canvas：那里要画几十上百个机位块，
     用 DOM 每个机台一个 <button> 的话，2400 个库位格子的方案实测建一次 9.5ms、
     每 30 秒轮询重建就不可接受了（详见 twin_zone.js 文件头的实测依据）。
     DOM 那条路（renderFloor）保留为降级路径：canvas 出异常时还能看。 */
  function isCanvasLevel() {
    return S.nav.level === "site" || S.nav.level === "building" ||
           S.nav.level === "floor" || S.nav.level === "zone";
  }

  function renderView() {
    syncNavDerived();                 // 先派生（zone / drillWorkshop / zoneMachines），后渲染
    var canvasLevel = isCanvasLevel();
    if ($.siteView) $.siteView.hidden = !canvasLevel;
    if ($.stage) $.stage.hidden = canvasLevel;
    /* 比例尺是 DOM 的、且 drawScalebar 只会显示不会隐藏 ——
       进入非画布层级（plant 概览 / 平面 DOM 视图）时必须显式藏起来，
       否则会挂着上一个层级的数值，看起来像"比例尺乱跳"。 */
    if (!canvasLevel && $.siteScalebar) $.siteScalebar.hidden = true;
    renderCrumb();
    renderBanner();
    if (canvasLevel) {
      renderSiteCanvas();
    } else {
      /* 从 canvas 切回 DOM 平面图时必须**显式**重排一次：隐藏期间 clientWidth=0，
         renderFloor 用像素摆放，不重排会把 125 台全堆到左上角。 */
      renderFloor();
    }
  }

  function renderCrumb() {
    var box = $.siteCrumb;
    if (!box) return;
    var nav = S.nav;
    /* 「全厂 2×2」原来是**顶栏菜单**的一级；菜单删掉后，如果这里继续 hidden，
       就再没有任何入口回到 L1 厂区图（plant 上没有楼栋可点）。所以 plant 层
       也必须给面包屑：`厂区 › 全厂`，其中"厂区"可点回去。
       —— 删入口不能顺手把退路也删掉。 */
    if (nav.level === "plant") {
      box.hidden = false;
      box.innerHTML = '<button type="button" data-nav="' +
        esc(encodeURIComponent(JSON.stringify({ level: "site" }))) +
        '">厂区</button><span class="sep">›</span><span class="cur">全厂</span>';
      return;
    }
    box.hidden = false;
    var parts = [];
    parts.push({ label: "厂区", to: { level: "site" } });
    var b = buildingOf(nav.b);
    if (b) parts.push({ label: b.code, to: { level: "building", b: b.code } });
    if (nav.f != null && b) {
      var f = floorOf(b, nav.f);
      parts.push({ label: (f && f.name) || (nav.f + 1) + "F",
                   to: { level: "building", b: b.code, f: nav.f } });
    }
    var z = nav.zone;
    if (z) parts.push({ label: z.name || z.code, cur: true });

    var html = '<button type="button" data-to="plant" title="回到全厂 2×2 视图">全厂</button><span class="sep">|</span>';
    parts.forEach(function (p, i) {
      if (i) html += '<span class="sep">›</span>';
      if (p.cur || i === parts.length - 1) {
        html += '<span class="cur">' + esc(p.label) + "</span>";
      } else {
        /* 目标层级用 encodeURIComponent 存进 data 属性：直接塞 JSON 会和属性引号打架，
           而且 JSON 里的 # 会被当成锚点。点回来时再 decode。 */
        html += '<button type="button" data-nav="' +
          esc(encodeURIComponent(JSON.stringify(p.to))) + '">' + esc(p.label) + "</button>";
      }
    });
    box.innerHTML = html;
  }

  function renderBanner() {
    var box = $.siteBanner;
    if (!box) return;
    var msg = "";
    if (S.siteErr) msg = "厂区结构加载失败 · " + S.siteErr;
    else if (S.siteAt && (Date.now() - S.siteAt) > 12 * 60000) {
      msg = "结构数据可能过期 · 上次成功 " + fmtTime(new Date(S.siteAt));
    }
    box.hidden = !msg;
    if (msg) txt($.siteBannerText, msg);
  }

  /* ---------- 卡片状态机（契约 §8.5 八行 + §9.2bis 一卡一态） ----------
     内容层决定"画哪种形态"，时效层决定"要不要变灰"。
     partial 是**装饰层**（角标），不占内容层的一行 —— 否则它会和 3b 互相吞掉。 */
  /* 区级指标行：键是 (building, level, code) 三元组 —— code 只在楼层内唯一，
     单独拿 code 当键会在"同一栋两层都有同名区"时取错行。 */
  function zoneMetricsRow(z) {
    var m = S.siteMetrics;
    if (!m || !m.zones || !z) return null;
    var b = S.nav.b, f = S.nav.f;
    for (var i = 0; i < m.zones.length; i++) {
      var r = m.zones[i];
      if (r.code === z.code && r.building === b &&
          (f == null || r.level === f)) return r;
    }
    return null;
  }

  function metricsRowOf(code) {
    var m = S.siteMetrics;
    if (!m || !m.buildings) return null;
    for (var i = 0; i < m.buildings.length; i++) if (m.buildings[i].code === code) return m.buildings[i];
    return null;
  }

  function cardOf(b) {
    var ms = machinesOfBuilding(b.code);
    var total = ms.length;
    var run = 0, fault = 0;
    ms.forEach(function (m) {
      if (m.status === "running") run++;
      if (m.status === "fault") fault++;
    });

    var content;
    if (b.access === "none") content = "lock";
    else if (b.display_mode === "non_production") content = "kind";
    else if (b.display_mode === "machine_missing") content = "miss";
    else if (b.visible_machine_count === 0 && b.machine_count > 0) content = "outscope";
    else content = "numbers";

    var row = metricsRowOf(b.code);
    var nums = {
      run: run, total: total, fault: fault,
      open: row ? row.open_wo : null,
      over: row ? row.overdue_wo : null,
      attribution: row ? row.attribution : null
    };

    /* 时效层：任一路**本次失败** → 有旧值就 stale（保留数字），没旧值就 dash。
       ⚠ 判据是 `S.metricsErr` / `S.machinesErr`（本次请求结果），不是 `S.siteMetrics` 和
       `S.machines.length`（那是"有没有历史值"）。两者混用会让态8永远不触发 —— 实测踩过。 */
    /* ⚠ 判据里**不能有** `S.machines.length > 0`。
       "可见机台数为 0" 是**合法业务值**（composite-only 用户全厂只看见 0 台机），
       不是"接口失败"。把它当失败会让这类用户的所有可访问楼栋都显示「取不到」——
       实测就踩到了：composite-only 看 9# 应出「不在范围/不在范围/1/0」，
       实际渲染成 `—`/'取不到'，而接口全是 200。
       可用性只看**请求结果**（`S.machinesErr` / `S.degraded`），不看数据内容。 */
    var machinesOk = !S.degraded && !S.machinesErr;
    var metricsOk = !!S.siteMetrics && !S.metricsErr;
    var mismatch = (b.visible_machine_count != null && total !== b.visible_machine_count);
    var fresh = machinesOk && metricsOk && !mismatch;
    var prev = S.cards[b.code];

    var out;
    if (content === "numbers" || content === "outscope") {
      if (fresh || !prev) {
        out = { state: fresh ? "ok" : "dash", content: content, nums: nums };
      } else {
        out = { state: "stale", content: content, nums: prev.nums };  // C-e：旧数字留着
      }
    } else {
      out = { state: "ok", content: content, nums: nums };
    }
    out.asOf = S.siteMetrics && S.siteMetrics.as_of
      ? Math.min(Date.parse(S.siteMetrics.as_of) || 0, S.lastOk ? S.lastOk.getTime() : Infinity)
      : (S.lastOk ? S.lastOk.getTime() : 0);
    S.cards[b.code] = { state: out.state, nums: out.nums, asOf: out.asOf };
    return out;
  }

  /* ---------- canvas 尺寸 / DPR ---------- */
  function sizeCanvas() {
    var cv = $.siteCanvas, wrap = $.wrap;
    if (!cv || !wrap) return null;
    var trayH = ($.tray && !$.tray.hidden) ? 42 : 0;
    var w = Math.max(1, wrap.clientWidth);
    var h = Math.max(1, wrap.clientHeight - trayH);
    var dpr = Math.min(window.devicePixelRatio || 1, TwinSite.PROJ.DPR_CAP);
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
      cv.width = Math.round(w * dpr);
      cv.height = Math.round(h * dpr);
    }
    cv.style.width = w + "px";
    cv.style.height = h + "px";
    var ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);     // 之后所有绘制用 CSS px
    return { ctx: ctx, width: w, height: h };
  }

  function cssColor(name, fallback) { return cssVar(name, fallback); }

  function drawColors() {
    var accent = cssColor("--accent", "#6366f1");
    return {
      base: cssColor("--site-bounds", "rgba(0,0,0,.10)"),
      top: cssColor("--site-top", "#1a2a41"),
      side: cssColor("--site-side", "#111b2c"),
      line: cssColor("--site-edge", "rgba(150,200,255,.26)"),
      grid: cssColor("--site-grid", "rgba(150,200,255,.09)"),
      bounds: cssColor("--site-bounds", "rgba(150,200,255,.3)"),
      zoneFill: function (z) {
        // 区域色：按 kind 区分，但只在"有业务"的区上着色；锁定的区走中性
        return z.access === "none" ? "rgba(140,150,165,.14)"
          : z.kind === "machine" ? toRgba(accent, 0.18)
          : z.kind === "asrs" ? "rgba(90,180,255,.14)"
          : z.kind === "storage" ? "rgba(120,200,160,.14)"
          : "rgba(160,160,180,.12)";
      }
    };
  }

  /* 楼栋状态 = 最严重的机台状态（故障 > 保养 > 待机 > 运行 > 无机台）。
     只用来做**一层薄色罩 + 描边**，不改底色 —— 12 栋里 5 栋异常时整屏不该变红。 */
  function statusOfBuilding(code) {
    var ms = machinesOfBuilding(code);
    var fault = 0, mt = 0, run = 0;
    ms.forEach(function (m) {
      if (m.status === "fault") fault++;
      else if (m.status === "maintenance") mt++;
      else if (m.status === "running") run++;
    });
    return { n: ms.length, fault: fault, mt: mt, run: run,
             sev: fault ? "fault" : (mt ? "mt" : (run ? "run" : (ms.length ? "idle" : "none"))) };
  }

  function sevColor(sev) {
    if (sev === "fault") return cssColor("--st-fault", "#ef4444");
    if (sev === "mt") return cssColor("--st-mt", "#fb923c");
    if (sev === "run") return cssColor("--st-run", "#22c55e");
    if (sev === "idle") return cssColor("--st-idle", "#eab308");
    return cssColor("--text-3", "#8aa0b6");
  }

  /* 厂区专用样式：三面色 + 状态罩 + 描边，全部来自 CSS 变量 */
  /* 第三级（区域平面）的取色：全部走语义变量，主题切换自动跟随。
     为什么不复用上面的 siteStyle()：那一套是给等轴测楼栋用的（含罩色/连线色），
     平面图只要四个状态色 + 三种线 + 三种字色，混在一起会让两边都难改。
     ⚠ 每个颜色都过一遍 toRgba：语义色是 oklch() 字符串，canvas 每次给 fillStyle
     赋值都要解析一次；80 台机台 × 填充/描边 = 160 次解析，实测是这一帧的主要开销
     （归一化后缓存命中，同一帧里只剩 rgba 赋值）。 */
  function zoneStyle() {
    var c = function (name, fb) { return toRgba(cssVar(name, fb), fb); };
    return {
      ok: c("--ok", "#059669"),
      idle: c("--text-3", "#94a3b8"),
      fault: c("--danger", "#dc2626"),
      mt: c("--warn", "#d97706"),
      accent: c("--accent", "#6366f1"),
      line: c("--line", "rgba(0,0,0,.08)"),
      lineStrong: c("--line-strong", "#94a3b8"),
      panel: c("--panel", "#ffffff"),
      ink: c("--text", "#111827"),
      ink2: c("--text-2", "#374151"),
      ink3: c("--text-3", "#6b7280")
    };
  }

  function siteStyle() {
    var st = drawColors();
    var cache = {};
    function sevOf(code) {
      if (cache[code] == null) cache[code] = statusOfBuilding(code).sev;
      return cache[code];
    }
    st.overlayOf = function (f) {
      var sev = sevOf(f.code);
      if (sev === "none" || sev === "run") return null;   // 正常运行不加罩：会刷屏
      return toRgba(sevColor(sev), sev === "fault" ? 0.20 : 0.12);
    };
    st.lineOf = function (f) {
      if (f.kind !== "top") return st.line;
      var sev = sevOf(f.code);
      return sev === "fault" ? sevColor("fault")
        : sev === "mt" ? sevColor("mt")
        : st.line;
    };
    st.zoneFill = function (z) {
      // L2 的区域块：先看有没有事（状态），再看它是什么（kind）
      if (z.access === "none") return "rgba(140,150,165,.14)";
      var s = z._status;
      if (s && s.fault) return toRgba(sevColor("fault"), 0.26);
      if (s && s.mt) return toRgba(sevColor("mt"), 0.20);
      if (z.display_mode === "machine_missing") return "rgba(251,146,60,.10)";
      if (z.kind === "machine") return toRgba(cssColor("--accent", "#22d3ee"), 0.16);
      if (z.kind === "asrs") return "rgba(90,180,255,.13)";
      if (z.kind === "storage") return "rgba(120,200,160,.13)";
      return "rgba(160,160,180,.12)";
    };
    return st;
  }

  /* ---------- L1 / L2 主渲染 ---------- */
  function renderSiteCanvas() {
    if (!$.siteCanvas || !$.siteView || $.siteView.hidden) return;
    var t0 = (window.performance && performance.now) ? performance.now() : 0;
    var dim = sizeCanvas();
    if (!dim) return;
    var ctx = dim.ctx;
    ctx.clearRect(0, 0, dim.width, dim.height);

    if (!S.site) {                         // 骨架：网格 + 文案，**不画任何楼栋**
      drawGrid(ctx, dim, null);
      drawSkeletonText(ctx, dim);
      S.hit = [];
      if ($.siteLabels) $.siteLabels.innerHTML = "";
      return;
    }

    var lvl = S.nav.level;
    var b = lvl === "building" || lvl === "floor" || lvl === "zone" ? buildingOf(S.nav.b) : null;
    var scene, fitBuildings;

    if (lvl === "site") {
      fitBuildings = S.site.buildings || [];
      scene = TwinSite.sceneSite(fitBuildings, dummyView());
      var fv = TwinSite.fit(fitBuildings, { width: dim.width, height: dim.height });
      var view = {
        s: fv.s * S.view.zoom,
        offX: fv.offX * S.view.zoom + S.view.panX,
        offY: fv.offY * S.view.zoom + S.view.panY
      };
      scene = TwinSite.sceneSite(fitBuildings, view);
      drawGrid(ctx, dim, view);
      drawBoundary(ctx, S.site.bounds, view);
      TwinSite.drawScene(ctx, scene, siteStyle());
      paintLabels(ctx, scene, "site", fv);
      buildHitList(scene, "site");
      drawScalebar(fv.s, dim);
      drawNorth(ctx, view, dim);
      txt($.siteNote, precisionNote(fitBuildings));
    } else if (lvl === "zone" && S.nav.zone) {
      /* ---------- 第三级：区域平面 ----------
         按 SpaceZone.kind 分派形态 —— 这是数据驱动的，**不许写 if (zone.name==='制袋车间')**：
            machine  → 机位图（每台一个块 + 编号）
            asrs     → 货架排 + 巷道 + 堆垛机（参数取自 rack/stacker 的 spec，缺的标示意）
            storage  → 库位网格（现在库里只有 5 条库位有排层坐标，先画轮廓 + 告警）
            office/utility/receiving → 只画轮廓 + 说明
         加一种新形态只需要在 SpaceZone.kind 里加一个值 + 这里加一个分支。 */
      var zk = (S.nav.zone.kind || "machine");
      var zres;
      if (zk === "asrs") {
        zres = TwinZone.renderAsrs(ctx, dim, S.nav.zone, {
          style: zoneStyle(),
          /* 货位总数：库里 Location 只有 32 条（其中 5 条有坐标），
             不足以当真数报，所以只在有 >= 1 条时透出，否则留空。 */
          total: null
        });
      } else if (zk === "storage" || zk === "receiving" || zk === "office" || zk === "utility") {
        /* 没有库位几何数据：**画轮廓 + 说明**，不假装有格子。
           这也是"允许为空、不许伪造"那条纪律的具体落法。 */
        zres = TwinZone.renderAsrs(ctx, dim, S.nav.zone, {
          style: zoneStyle(),
          params: { aisles: 1, cols: 1, levels: 1 }
        });
        zres.note = "该区类型 " + zk + " · 库位几何数据未建（先画轮廓）";
      } else {
        /* 演示布局（2026-11-25）：URL 带 ?layout=spread 时把设备区展开 2.5 倍，
           不带或 ?layout=asbuilt 保持现状比例。为什么默认不展开：现场现有画面
           就是竣工比例，改默认值等于让所有人一觉醒来发现图变了。
           缩放只在 TwinZone 的投影层发生，不改 zone 和机器坐标、不进 GLB。 */
        var layoutMode = '';
        try { layoutMode = new URLSearchParams(location.search).get('layout') || ''; } catch (e) {}
        zres = TwinZone.render(ctx, dim, S.nav.zone, S.zoneMachines || [], {
          style: zoneStyle(),
          spread: layoutMode === 'spread' ? 2.5 : 1,
          /* 第二视觉维度：有在制工单的机台单独标一下。
             实测 130 台里 8 running / 122 standby，只靠状态色分不出谁在干活。 */
          hasWo: function (code) { return !!activeWoOf(code); }
        });
      }
      S.hit = zres.items;
      if ($.siteLabels) $.siteLabels.innerHTML = "";   /* 第三级的字都画在 canvas 上 */
      /* 比例尺：必须**在这里重算一次**。
         drawScalebar 只负责写 DOM、从不隐藏，所以不调它的层级会留着上一层的值 ——
         用户报的「机位图上有两个比例尺」就是它：L1 的 "50 m" 留在原地，
         加上画布上又画了一根，看着就是两把。现在全局只有 DOM 这一根。 */
      drawScalebar(zres.fit.p * 1000, dim);
      txt($.siteNote, zres.note + (zres.stats && zres.stats.placed !== undefined
        ? " · " + zres.stats.placed + " 台机台" : ""));
    } else if (b) {
      var bb = { width: b.width, depth: b.depth, cx: b.cx, cy: b.cy, rotation: b.rotation };
      var one = { cx: b.cx, cy: b.cy, width: b.width, depth: b.depth, rotation: b.rotation };
      var sf = selFloors(b);
      var fv2 = TwinSite.fit([{ cx: b.cx, cy: b.cy, width: b.width, depth: b.depth,
                                 rotation: b.rotation, floors: sf, exploded: true }],
                              { width: dim.width, height: dim.height });
      var view2 = {
        s: fv2.s * S.view.zoom,
        offX: fv2.offX * S.view.zoom + S.view.panX,
        offY: fv2.offY * S.view.zoom + S.view.panY
      };
      var model = { cx: b.cx, cy: b.cy, width: b.width, depth: b.depth,
                    rotation: b.rotation, floors: sf };
      scene = TwinSite.sceneFloors(model, view2);
      drawGrid(ctx, dim, view2);
      TwinSite.drawScene(ctx, scene, siteStyle());
      paintLabels(ctx, scene, "floors", fv2);
      buildHitList(scene, "floors");
      drawScalebar(fv2.s, dim);
      drawNorth(ctx, view2, dim);
      txt($.siteNote, layoutNote(b));
    }
    if (t0) S.lastDrawMs = performance.now() - t0;
  }

  function selFloors(b) {
    if (!b) return [];
    var fs = (S.nav.f == null) ? (b.floors || [])
      : (floorOf(b, S.nav.f) ? [floorOf(b, S.nav.f)] : (b.floors || []));
    /* 给每个区挂上聚合状态：L2 的区域块要用"有没有事"着色，不只是"是什么类型"。
       这一步在这里做（而不是在绘制里），因为绘制函数不该去查机台。 */
    fs.forEach(function (f) {
      (f.zones || []).forEach(function (z) {
        var ms = machinesOfZone(z);
        var o = { n: ms.length, fault: 0, mt: 0, run: 0 };
        ms.forEach(function (m) {
          if (m.status === "fault") o.fault++;
          else if (m.status === "maintenance") o.mt++;
          else if (m.status === "running") o.run++;
        });
        z._status = o;
      });
    });
    return fs;
  }

  function dummyView() { return { s: 1, offX: 0, offY: 0 }; }

  function drawGrid(ctx, dim, view) {
    var step = 50 * 1000;                       // 50 m 一格
    if (!view) return;
    ctx.save();
    ctx.strokeStyle = cssColor("--site-grid", "rgba(150,200,255,.09)");
    ctx.lineWidth = 1;
    var b = S.site && S.site.bounds;
    if (!b) { ctx.restore(); return; }
    var x0 = Math.floor(b.min_x / step) * step, x1 = b.max_x + step;
    var y0 = Math.floor(b.min_y / step) * step, y1 = b.max_y + step;
    for (var x = x0; x <= x1; x += step) line(ctx, x, y0, x, y1, view);
    for (var y = y0; y <= y1; y += step) line(ctx, x0, y, x1, y, view);
    ctx.restore();
  }

  function line(ctx, x1, y1, x2, y2, view) {
    var a = TwinSite.toScreen.apply(null, [0, 0, view]);
    var p1 = TwinSite.project(x1, y1, 0), p2 = TwinSite.project(x2, y2, 0);
    var s1 = TwinSite.toScreen(p1.u, p1.v, view), s2 = TwinSite.toScreen(p2.u, p2.v, view);
    ctx.beginPath(); ctx.moveTo(s1.sx, s1.sy); ctx.lineTo(s2.sx, s2.sy); ctx.stroke();
  }

  function drawBoundary(ctx, bounds, view) {
    if (!bounds) return;
    var pts = [[bounds.min_x, bounds.min_y], [bounds.max_x, bounds.min_y],
               [bounds.max_x, bounds.max_y], [bounds.min_x, bounds.max_y]];
    ctx.save();
    ctx.setLineDash([6, 5]);
    ctx.strokeStyle = cssColor("--site-bounds", "rgba(150,200,255,.3)");
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    pts.forEach(function (q, i) {
      var pr = TwinSite.project(q[0], q[1], 0);
      var sc = TwinSite.toScreen(pr.u, pr.v, view);
      if (i) ctx.lineTo(sc.sx, sc.sy); else ctx.moveTo(sc.sx, sc.sy);
    });
    ctx.closePath(); ctx.stroke();
    ctx.restore();
  }

  function drawSkeletonText(ctx, dim) {
    ctx.save();
    ctx.fillStyle = cssColor("--text-3", "#8aa0b6");
    ctx.font = "13px system-ui,-apple-system,'Microsoft YaHei',sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("正在加载厂区结构…", dim.width / 2, dim.height / 2);
    ctx.restore();
  }

  function precisionNote(buildings) {
    var assumed = 0;
    (buildings || []).forEach(function (b) {
      var p = b.precision || {};
      if (p.position === "assumed" || p.footprint === "assumed") assumed++;
    });
    if (!assumed) return "";
    return "位置 ±5% · 长宽为估值（未标定 " + assumed + " 栋）\n点楼栋进入楼层";
  }

  function layoutNote(b) {
    var p = (b && b.precision) || {};
    if (p.layout !== "synthetic") return "点区域进入车间";
    return "层内布局为示意（等分网格），非实测图纸";
  }

  /* ---------- 楼栋卡（DOM）：位置 + 密度分级 + 防重叠 ---------- */
  /* ---------------------------------------------------------------
     paintLabels —— 楼栋卡的位置：四向候选 + 避让 + 引线

     为什么要引线：卡片被推开之后，"这张卡说的是哪栋楼"只能靠猜。
     而楼栋卡上的 4 个数字是给人做判断用的，指错楼比不显示更糟。

     避让要同时避开两样东西：
       ① 别的卡片（否则 12 张叠成一片）；
       ② **别的楼栋的顶面**（否则 8# 的卡压在 9# 楼上，看上去像 9# 的数据）。
     候选顺序 = 上方 → 右 → 左 → 下方 → 上方更远；第一个不冲突的就用。
     顺序固定 ⇒ 同一份数据每次排布结果相同（不会帧间跳）。
     --------------------------------------------------------------- */
  function paintLabels(ctx, scene, kind, fitv) {
    var box = $.siteLabels;
    if (!box) return;
    var items = scene.labels || [];

    if (kind === "site") {
      var d = minSpacing(items);
      var tier = d >= 130 ? 1 : (d >= 90 ? 2 : 3);

      // 各楼顶面的屏幕包围盒：卡片不能压在别人的楼上
      var roof = {};
      (scene.faces || []).forEach(function (f) {
        if (f.kind !== "top") return;
        var r = roof[f.code] || (roof[f.code] = { x0: 1e9, y0: 1e9, x1: -1e9, y1: -1e9 });
        f.pts.forEach(function (p) {
          if (p[0] < r.x0) r.x0 = p[0];
          if (p[0] > r.x1) r.x1 = p[0];
          if (p[1] < r.y0) r.y0 = p[1];
          if (p[1] > r.y1) r.y1 = p[1];
        });
      });

      var W = ctx ? ctx.canvas.width : 0;   // 仅用于夹边界（dpr 不影响 CSS px 判断，后面用 style 宽度更准）
      var cssW = $.siteCanvas ? parseFloat($.siteCanvas.style.width) : 0;
      var cssH = $.siteCanvas ? parseFloat($.siteCanvas.style.height) : 0;

      var order = items.slice().sort(function (p, q) {
        if (p.y !== q.y) return p.y - q.y;
        return p.x - q.x;
      });
      var placed = [];
      var leaders = [];

      order.forEach(function (it) {
        var b = buildingOf(it.code);
        if (!b) return;
        var card = cardOf(b);
        var el2 = ensureCard(it.code);
        renderCard(el2, b, card, tier);
        var w = el2.offsetWidth || 96, h = el2.offsetHeight || 44;

        /* 候选位置（相对锚点=顶面中心）：dx 是卡片中心偏移，dy 是卡片**底边**偏移。
           卡片 CSS 是 translate(-50%,-100%)，即 (left,top) = 底边中点。 */
        var cands = [
          { dx: 0, dy: -10 },                    // 正上方（默认）
          { dx: w / 2 + 16, dy: -h * 0.55 },     // 右侧
          { dx: -(w / 2 + 16), dy: -h * 0.55 },  // 左侧
          { dx: 0, dy: h + 26 },                 // 下方
          { dx: 0, dy: -(h + 34) },              // 上方更远
          { dx: w / 2 + 16, dy: -(h + 20) },
          { dx: -(w / 2 + 16), dy: -(h + 20) }
        ];

        var pick = null;
        for (var ci = 0; ci < cands.length && !pick; ci++) {
          var c = cands[ci];
          var px = it.x + c.dx, py = it.y + c.dy;
          var rect = { x0: px - w / 2, y0: py - h, x1: px + w / 2, y1: py };
          if (cssW && (rect.x0 < 2 || rect.x1 > cssW - 2)) continue;
          if (cssH && (rect.y0 < 2 || rect.y1 > cssH - 2)) continue;
          var bad = false;
          for (var i = 0; i < placed.length && !bad; i++) {
            if (overlaps(rect, placed[i], 3)) bad = true;
          }
          for (var code in roof) {
            if (bad) break;
            if (code === it.code) continue;              // 自己的楼可以压（引线会消歧）
            if (overlaps(rect, roof[code], -2)) bad = true;   // -2：允许贴边不算压
          }
          if (!bad) pick = { x: px, y: py, rect: rect };
        }
        if (!pick) {
          var c0 = cands[0];
          var px0 = it.x + c0.dx, py0 = it.y + c0.dy;
          pick = { x: px0, y: py0, rect: { x0: px0 - w / 2, y0: py0 - h, x1: px0 + w / 2, y1: py0 } };
        }
        el2.style.left = pick.x + "px";
        el2.style.top = pick.y + "px";
        placed.push(pick.rect);

        // 卡片底边中点离锚点超过 18px 就画引线（否则紧贴上方的卡不需要）
        var off = Math.hypot(pick.x - it.x, pick.y - it.y);
        if (off > 18) leaders.push([pick.x, pick.y, it.x, it.y]);
      });

      if (ctx && leaders.length) {
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1;
        ctx.strokeStyle = cssVar("--site-leader", "rgba(150,200,255,.42)");
        leaders.forEach(function (L) {
          ctx.beginPath();
          ctx.moveTo(L[0], L[1]);
          ctx.lineTo(L[2], L[3]);
          ctx.stroke();
        });
        ctx.restore();
      }
      pruneCards(items.map(function (i) { return i.code; }));
    } else {
      // L2：层号 + 区域名（区域名用 DOM 小标签，不占色块）
      box.innerHTML = "";
      items.forEach(function (it) {
        var d = document.createElement("div");
        d.className = "bcard" + (it.kind === "floor" ? " kind" : "");
        d.style.left = it.x + "px";
        d.style.top = it.y + "px";
        var hd = document.createElement("div");
        hd.className = "bc-hd";
        var t = it.kind === "floor"
          ? ((it.level + 1) + "F")
          : (it.name || it.code);
        hd.textContent = t;
        d.appendChild(hd);
        box.appendChild(d);
      });
    }
  }

  function overlaps(a, b, pad) {
    var p = pad || 0;
    return a.x0 < b.x1 - p && a.x1 > b.x0 + p && a.y0 < b.y1 - p && a.y1 > b.y0 + p;
  }

  function minSpacing(items) {
    var m = Infinity;
    for (var i = 0; i < items.length; i++) {
      for (var j = i + 1; j < items.length; j++) {
        var d = Math.hypot(items[i].x - items[j].x, items[i].y - items[j].y);
        if (d < m) m = d;
      }
    }
    return isFinite(m) ? m : 999;
  }

  function ensureCard(code) {
    var box = $.siteLabels;
    var id = "bc-" + code.replace(/[^\w-]/g, "_");
    var n = document.getElementById(id);
    if (!n) {
      n = document.createElement("div");
      n.id = id;
      n.className = "bcard";
      n.dataset.code = code;
      box.appendChild(n);
    }
    return n;
  }

  function pruneCards(keep) {
    if (!$.siteLabels) return;
    var alive = {};
    keep.forEach(function (c) { alive["bc-" + c.replace(/[^\w-]/g, "_")] = 1; });
    Array.prototype.slice.call($.siteLabels.children).forEach(function (n) {
      if (!alive[n.id]) n.remove();
    });
  }

  /* 一张卡 = 内容形态(5 种) × 时效(stale) × 装饰(partial 角标) */
  function renderCard(node, b, card, tier) {
    node.className = "bcard tier" + tier +
      (card.content === "lock" ? " lock" : "") +
      (card.content === "miss" ? " miss" : "") +
      (card.content === "kind" ? " kind" : "") +
      (card.state === "stale" || card.state === "dash" ? " stale" : "");

    var n = card.nums;
    var partial = b.access === "partial";
    var badge = partial ? '<span class="bc-badge" title="仅统计你有权查看的区">部分可见</span>' : "";
    var html = "";
    /* ISA-101 状态点三态（2026-11-25）：原来写 "run" 但 CSS 里只有 .dot.running，
       导致在跑的设备圆点永远是默认灰 —— 一个"看着像没接上"的假象。
       现在类名与 app.css:881-884 逐字对齐：running / fault / idle（离线走 stale 分支）。 */
    var dotCls = n.fault ? "fault" : (n.run ? "running" : "idle");
    html += '<div class="bc-hd"><span class="dot ' + dotCls + '"></span>' +
      esc(b.code) + (b.name && b.name.indexOf(b.code) !== 0 ? " " + esc(shortName(b.name)) : "") + "</div>";

    /* 内容层：契约 §8.5 八行表，第一命中即止。
       ⚠ 第 1 行（access==="none"）必须最先判 —— 它是唯一一个"四个槽全盖"的情况
       （整栋都没你的生产区，没有任何真值需要保护）。 */
    if (card.content === "lock") {
      /* 文案按契约 §8.5 第 1 行：「无权查看」+（楼栋再加）「本栋另有 N 个区不在你的范围」。
         N 用 hidden_zone_count —— 只给个数不给名字：给名字等于把组织结构说出来。 */
      html += '<div class="bc-bd"><b>—</b><small>' + STATE_TEXT.lock + '</small></div>';
      if (b.hidden_zone_count) {
        html += '<div class="bc-note">本栋另有 ' + b.hidden_zone_count + ' 个区不在你的范围</div>';
      }
      node.innerHTML = html;
      node.title = cardTitle(b, card);
      return;
    }
    if (card.content === "kind") {
      html += '<div class="bc-hd" style="font-size:11.5px">' + esc(b.kind_display || "非生产") + "</div>";
      node.innerHTML = html;
      node.title = cardTitle(b, card);
      return;
    }
    if (card.content === "miss") {
      html += '<div class="bc-hd" style="font-size:11.5px">' + STATE_TEXT.miss + '</div>';
      node.innerHTML = html;
      node.title = cardTitle(b, card);
      return;
    }

    /* 机台两槽：3b 三档（契约 §8.5 最终版）
       - partial + visible=0 + machine>0 → 「—」+「机台不在你的授权范围」
       - full   + 同条件 → 不该出现（后端 bug），降级 + 告警，**不当权限态画**
       - visible=0 且 machine=0 → 「机台未录入」（这台设备该有台账却没有） */
    /* 机台两槽的文字（null = 显示真数字）。
       产品八态定稿后**不许再画 `—`**：`—` 的语义收窄成"这个槽从未拿到过值"（态6/7），
       而「不在范围」「机台未录入」都是**结论**（态4/3）—— 压成 `—` 就是把
       "设备不归你" 说成 "技术故障"，用户会去报 IT 而该做的是找权限管理员。 */
    var mText = null;
    if (b.machine_count > 0 && b.visible_machine_count === 0) {
      if (b.access === "partial") {
        mText = STATE_TEXT.outscope;
      } else {
        mText = STATE_TEXT.miss;
        if (window.console && console.warn) {
          console.warn("[twin] 数据不一致：楼栋 " + b.code + " access=full 但 visible_machine_count=0 / machine_count=" +
            b.machine_count + "。按降级处理，别当权限态排查。");
        }
      }
    } else if (b.visible_machine_count === 0) {
      mText = STATE_TEXT.miss;
    }

    /* 工单两槽：判据是 **attribution，不是值本身**。
       attribution==="none" 时后端给的是 0（不是 null）—— 但**不能显示 0**（那会把
       "归不到"说成"确实没有"），也**不能显示 `—`**（那是"取不到"）。
       产品八态第 5 态定稿用文字 **`无归属`**：它是一个结论，不是一个缺失。 */
    var wText = (n.attribution === "none") ? STATE_TEXT.noattr : null;

    if (card.state === "dash") {
      html += '<div class="bc-bd"><b>—</b><small>' + STATE_TEXT.dash + '</small></div>';
    } else if (tier === 1) {
      html += '<div class="bc-bd">' +
        cell(mText || (n.run + "/" + n.total), "运行/共", mText) +
        cell(mText || n.fault, "故障", mText) +
        cell(wText || (n.open == null ? "—" : n.open), "在制", wText) +
        cell(wText || (n.over == null ? "—" : n.over), "超期", wText) + "</div>";
    } else if (tier === 2) {
      html += '<div class="bc-bd">' +
        cell(mText || (n.run + "/" + n.total), "运行/共", mText) +
        cell(wText || (n.open == null ? "—" : n.open), "在制", wText) + "</div>";
    }
    /* P-a/P-b 的边界：角标的前提是"有一个真值被缩小了统计范围"。
       四个槽全是 `—` 时（10# 对 flexo-only 就是这样）不许挂 ——
       挂在未知上的角标比不挂更糟：它暗示"这里有个被缩小的数"。 */
    var anyNumber = card.state !== "dash" && (!mText || !wText);
    if (badge && anyNumber) html += badge;
    node.innerHTML = html;
    node.title = cardTitle(b, card);
  }

  function cell(v, label, txt) {
    /* txt 非空 = 这个槽放的是**文字结论**（不在范围 / 无归属 / 机台未录入），
       不是数字：用小号字，否则 4 个字的串会把卡片撑到 140px 宽、压住邻居。 */
    var cls = txt ? ' class="tx"' : "";
    return "<span><b" + cls + ">" + esc(String(v)) + "</b><small>" + esc(label) + "</small></span>";
  }

  function cardTitle(b, card) {
    var t = b.code + " " + (b.name || "");
    var hasNums = card.content === "numbers" || card.content === "outscope";
    if (hasNums && card.nums.attribution === "declaration") {
      t += " · 按区域归属";
    }
    if (b.access === "partial") t += " · 部分可见（仅统计你有权查看的区）";
    /* 只有"有数字"的卡才解释归属；锁定的卡上写"无可归属工单"是误导 ——
       那栋楼的真实原因是"你没有权限"，不是"工单归不到它"。 */
    if (hasNums && card.nums && card.nums.attribution === "none") {
      t += " · 本栋无可归属工单（车间跨楼，不摊派）";
    }
    if (card.state === "stale") t += " · 数据未同步，显示的是上一次的值";
    return t;
  }

  function shortName(s) { return String(s || "").replace(/（.*?）/g, "").trim(); }

  /* ---------- 命中列表（近 → 远） ---------- */
  function buildHitList(scene, kind) {
    var list = [];
    if (kind === "site") {
      list = (scene.faces || []).slice().reverse().map(function (f) {
        return { code: f.code, kind: f.kind, level: f.level, pts: f.pts };
      });
    } else {
      list = (scene.zones || []).slice().reverse().map(function (z) {
        return { code: z.code, kind: z.kind, level: z.level, pts: z.pts,
                 access: z.access, display_mode: z.display_mode, name: z.name };
      });
    }
    S.hit = list;
  }

  /* 指北针：等轴测里"屏幕上方"不是正北，而是"上偏右"——
     北投影到 (u,v) = (+cos30, −sin30)，即右上方 30°。所以箭头必须按投影算，
     不能简单画一支朝上的箭头（那会与图上的楼栋方向矛盾 30°）。 */
  function drawNorth(ctx, view, dim) {
    var o = TwinSite.toScreen(0, 0, view);
    var n = TwinSite.toScreen(TwinSite.PROJ.C30, -TwinSite.PROJ.S30, view);
    var dx = n.sx - o.sx, dy = n.sy - o.sy;
    var len = Math.hypot(dx, dy) || 1;
    dx /= len; dy /= len;
    var x0 = 34, y0 = (dim ? dim.height : 600) - 64;   // 左下角、比例尺上方
    var L = 26;
    ctx.save();
    ctx.strokeStyle = cssColor("--site-edge", "rgba(150,200,255,.5)");
    ctx.fillStyle = cssColor("--text-3", "#8aa0b6");
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(x0, y0);
    ctx.lineTo(x0 + dx * L, y0 + dy * L);
    ctx.stroke();
    // 箭头
    var ax = x0 + dx * L, ay = y0 + dy * L;
    var px = -dy, py = dx;
    ctx.beginPath();
    ctx.moveTo(ax, ay);
    ctx.lineTo(ax - dx * 7 + px * 4, ay - dy * 7 + py * 4);
    ctx.lineTo(ax - dx * 7 - px * 4, ay - dy * 7 - py * 4);
    ctx.closePath();
    ctx.fillStyle = cssColor("--site-edge", "rgba(150,200,255,.7)");
    ctx.fill();
    ctx.font = "11px system-ui,-apple-system,'Microsoft YaHei',sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("北", ax + dx * 10, ay + dy * 10 + 4);
    ctx.restore();
  }

  function drawScalebar(pxPerM, dim) {
    var box = $.siteScalebar;
    if (!box) return;
    box.hidden = false;
    var opts = [10, 20, 50, 100, 200, 500];
    var m = opts[0];
    for (var i = 0; i < opts.length; i++) if (opts[i] * pxPerM <= 140) m = opts[i];
    var w = Math.max(24, Math.round(m * pxPerM));
    box.innerHTML = '<i style="width:' + w + 'px"></i><span>' + m + " m</span>";
  }

  function requestSiteDraw() {
    if (S.frame) return;
    S.frame = requestAnimationFrame(function () {
      S.frame = 0;
      if (isCanvasLevel()) renderSiteCanvas();
    });
  }

  /* ==================== 数据加载 ==================== */
  /* 装配：5 个接口结果一次性落到状态并渲染。
     逐接口独立 settle —— 一个接口挂了，其余区域照常显示（降级不白屏）。 */
  function loadAndRender() {
    return Promise.all([
      settle("machines", get(B + "/mdm/machines/all/").then(function (d) {
        return Array.isArray(d) ? d : (d.results || []);
      })),
      settle("workOrders", getAll(B + "/mes/work-orders/")),
      settle("dispatches", getAll(B + "/mes/dispatches/")),
      settle("summary", get(B + "/dashboard/summary")),
      settle("inventory", getAll(B + "/wms/inventories/")),
      /* 结构（月级数据）：不另设定时器，"唯一定时器"这条硬约束不破。
         取不到时保留上一份（结构 20 分钟前的 8# 轮廓和现在完全一样），
         并在顶部挂常驻横幅 —— **绝不因此改 hash**。 */
      needTree()
        ? settle("site", get(B + "/mdm/site/tree/").then(function (d) {
            if (d && d.buildings) { S.site = d; S.siteRev = d.revision; S.siteAt = Date.now(); S.siteErr = null; S._zidx = null; }
            else S.siteErr = "结构响应为空";
            return d;
          })).then(function (d) {
            if (d === null) S.siteErr = "接口不可用";
            return d;
          })
        : Promise.resolve(S.site),
      /* 指标（30 秒级）：与机台同一批发出，保证卡片上的数字尽量同帧 */
      settle("siteMetrics", get(B + "/mdm/site/metrics/").then(function (d) {
        if (d && d.buildings) { S.siteMetrics = d; S.metricsErr = null; }
        return d;
      })).then(function (d) {
        if (d === null) S.metricsErr = "接口不可用";
        return d;
      })
    ]).then(function (r) {
      var machines = r[0];
      /* 本轮新鲜度：**必须记"本次成不成功"，不能拿"有没有历史数据"代替**。
         这是态8（过期）第一次实现时踩的坑：metrics 失败后我保留了 S.siteMetrics
         （这是对的，要留旧值），但如果新鲜度也读它，就永远判成"新鲜"，
         于是"有历史值 + 本次失败"永远不会变灰 —— 而它恰恰是态8存在的理由。 */
      S.machinesErr = machines ? null : "机台接口不可用";
      if (machines) {
        S.degraded = false;
        S.machines = machines;
        renderMachineLookup();
      } else {
        /* 兜底：只有在从没拿到过数据时才用快照，避免把"曾经的真实数据"降级成快照 */
        if (!S.machines.length) {
          return settle("layout", get($.stage.dataset.layout ||
            "/static/data/factory_layout.json")).then(function (snap) {
            if (snap && snap.workshops) {
              S.labels = {};
              snap.workshops.forEach(function (z) {
                if (z.code) S.labels[z.code] = z.name;
              });
              if (snap.order) S.labels.__order = snap.order;
            }
            S.machines = ((snap && snap.machines) || []).map(function (m) {
              return {
                code: m.code, name: m.name || m.code, workshop: m.workshop,
                workshop_display: (S.labels && S.labels[m.workshop]) || m.workshop,
                status: "standby", machine_type: "", rated_speed: 0, utilization_rate: 0,
                pos_x: null, pos_y: null, pos_w: null, pos_h: null, pos_rot: null,
                has_position: false
              };
            });
            S.degraded = true;
            render();
            showHint("机台数据暂不可用，当前显示 " + S.machines.length + " 台演示机台，非现场数据；恢复连接后将自动更新。", true);
            return true;
          });
        }
      }
      S.workOrders = r[1] || S.workOrders;
      S.dispatches = r[2] || S.dispatches;
      S.summary = r[3] || S.summary;
      S.inventory = r[4] || S.inventory;

      var any = (r[0] !== null) || (r[3] !== null);
      if (any) S.lastOk = new Date();

      /* 结构刚到 / 刚更新：重新解析一次 nav。
         典型场景：直接打开 /app/twin/#b:8 时，boot 阶段还没有楼栋清单，
         "8" 无法解析成 "8#"，于是 buildingOf 返回 null、画布一片空白。
         这里重解析一次就对了 —— 不重置缩放、不发请求。 */
      if (S.site) {
        var n2 = collapseIfTrivial(resolveNavB(parseHash()));
        if (!sameNav(S.nav, n2)) { S.nav = n2; syncNavDerived(); }
      }

      render();
      if (S.selectedMachine) openDrawer(S.selectedMachine);
      return any;
    }).catch(function (e) {
      showHint("刷新失败：" + e.message + "。将按退避策略自动重试。");
      renderFresh();
      return false;
    });
  }

  /* ==================== 轮询（全局唯一一个定时器） ==================== */
  function clearTimer() { if (S.timer) { clearTimeout(S.timer); S.timer = null; } }
  function schedule(ms) { clearTimer(); S.timer = setTimeout(tick, ms); }

  /* 结构要不要重取：10 分钟。**不另设定时器** —— 硬约束 #2 是"全局只允许一个定时器"，
     所以这里用时间戳守卫，搭在 tick() 的同一班车上（304 只花约 200 字节）。 */
  function needTree() {
    if (!S.site) return true;
    return (Date.now() - S.siteAt) > 600000;
  }

  function tick() {
    if (S.hidden) return;
    loadAndRender().then(function (ok) {
      if (ok) S.backoff = BACKOFF_START; else S.backoff = Math.min(S.backoff * 2, BACKOFF_MAX);
      /* 连上 SSE 时把下一次轮询推远（只推时间，不新增定时器 —— 守住"只有一个网络轮询"）。
         断开时立刻回到 30 秒，与改造前完全一致。 */
      schedule(ok ? (sseOk ? SAFETY_MS : POLL_MS) : S.backoff);
    });
  }

  /* ==================== 实时通道（SSE）====================
     2026-10-25：把 30 秒轮询换成"推送驱动 + 长间隔兜底"。

     顺带解决一个历史问题
     --------------------
     本文件原先的注释承认过：「7 个响应之间数据可能不一致 —— 30 秒轮询会画出
     『同一时刻两个车间状态对不上』」。改成推送后，一次事件只触发**一次**
     loadAndRender（2 秒节流），7 个请求仍然在一个函数里连着发，
     但不再是"上拍的数据 + 这拍的状态"拼在一起。 */
  function refreshFromPush() {
    if (S.hidden) return;
    var now = Date.now();
    if (now - lastPushAt < 2000) return;   // 节流：一批事件只刷一次
    lastPushAt = now;
    clearTimer();                          // 取消即将到来的轮询，避免叠加
    tick();
  }

  function startRealtime() {
    stopRealtime();
    if (!window.MESRealtime) { sseOk = false; return; }   // 模块缺失 → 保持轮询
    rt = window.MESRealtime.watch({
      topic: window.MESRealtime.TOPICS.equipment,
      onEvent: refreshFromPush,
      onStatus: function (ok) {
        sseOk = ok;
        /* 刚连上时不必立刻拉：事件马上会来；断开时把下一次轮询拉回 30 秒 */
        if (!ok) schedule(POLL_MS);
      }
    });
  }

  function stopRealtime() {
    sseOk = false;
    if (rt) { rt.close(); rt = null; }
  }

  /* ==================== 交互 ==================== */
  var resizeTimer = null;

  /* ---- 秒级时钟 ----------------------------------------------------------
     为什么这里多一个 setInterval：顶部条要"实时时钟"，而轮询是 30 秒一次，
     拿轮询顺带刷时钟会出现"秒针一跳 30 秒"。它是一个纯显示定时器（不发请求、
     不碰状态），生命周期与轮询 timer 一起管理：页面隐藏 / 卸载时一并清掉，
     所以文件头"全局只有一个定时器"说的是**只有一个网络轮询**，这条不破。 */
  function tickClock() {
    var d = new Date();
    txt($.clockNow, fmtTime(d));
    if ($.clockDate) {
      txt($.clockDate, pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) +
        " 周" + "日一二三四五六".charAt(d.getDay()));
    }
  }
  function startClock() {
    tickClock();
    if (!S.clock) S.clock = setInterval(tickClock, 1000);
  }
  function stopClock() {
    if (S.clock) { clearInterval(S.clock); S.clock = null; }
  }

  function renderMachineLookup() {
    var list = el('machineLookupOptions');
    if (!list) return;
    list.innerHTML = '';
    S.machines.forEach(function (machine) {
      var option = document.createElement('option');
      option.value = machine.code;
      option.label = machine.name || machine.code;
      list.appendChild(option);
    });
  }

  function lookupMachine() {
    var input = el('machineLookup');
    var query = ((input && input.value) || '').trim().toLowerCase();
    if (!query) { showHint('请输入机台编码或名称，再查看模型与详情。', true); return; }
    var exact = S.machines.filter(function (machine) { return String(machine.code).toLowerCase() === query || String(machine.name || '').toLowerCase() === query; });
    var matches = exact.length ? exact : S.machines.filter(function (machine) { return (machine.code + ' ' + (machine.name || '')).toLowerCase().indexOf(query) >= 0; });
    if (matches.length === 1) { openDrawer(matches[0].code); return; }
    showHint(matches.length ? '匹配到多台机台，请从候选项选择准确编码。' : '没有找到可查看的机台，请检查编码或当前数据权限。', true);
  }

  function closeLookup() {
    var panel=el('lookupPanel');
    if (panel) panel.hidden=true;
    el('openLookup')?.setAttribute('aria-expanded','false');
  }

  function setupOverview() {
    var tools=el('screenTools'), panel=el('lookupPanel'), lookup=el('openLookup');
    var rail=el('operationsRail'), toggle=el('toggleRail'), media=window.matchMedia('(max-width: 920px)');
    function setRail(show) {
      rail.hidden=!show;
      toggle.setAttribute('aria-expanded',String(show));
      toggle.title=show?'收起运行概览':'展开运行概览';
      requestAnimationFrame(function(){ if(S.chart && !S.chart.isDisposed())S.chart.resize(); });
    }
    setRail(!media.matches);
    media.addEventListener('change',function(){setRail(!media.matches);});
    toggle.onclick=function(){ setRail(rail.hidden); };
    lookup.onclick=function(){
      if(!panel.hidden){ closeLookup();return; }
      tools.open=false;panel.hidden=false;lookup.setAttribute('aria-expanded','true');
      el('machineLookup').focus();
    };
    document.addEventListener('click',function(ev){
      if(!ev.target.closest('.lookup-host')) closeLookup();
      if(!tools.contains(ev.target)||ev.target.closest('.tool-menu button'))tools.open=false;
      if(media.matches&&!rail.hidden&&!rail.contains(ev.target)&&!toggle.contains(ev.target))setRail(false);
    });
    document.addEventListener('keydown',function(ev){
      if(ev.key!=='Escape'||$.drawer?.classList.contains('open'))return;
      if(!panel.hidden){closeLookup();lookup.focus();}
      else if(tools.open){tools.open=false;tools.querySelector('summary').focus();}
      else if(media.matches&&!rail.hidden){setRail(false);toggle.focus();}
      else return;
      ev.preventDefault();ev.stopPropagation();
    },true);
    var tabs=rail.querySelectorAll('[data-panel]');
    tabs.forEach(function(tab){
      tab.onclick=function(){
        tabs.forEach(function(t){
          t.setAttribute('aria-pressed',String(t===tab));
          el(t.getAttribute('aria-controls')).hidden=t!==tab;
        });
        if(tab.dataset.panel==='chart'){
          renderRateChart();
          if(S.chart&&!S.chart.isDisposed())S.chart.resize();
        }
      };
    });
  }

  function bind() {
    setupOverview();
    var lookupButton = el('machineLookupOpen');
    var lookupInput = el('machineLookup');
    if (lookupButton) lookupButton.addEventListener('click', lookupMachine);
    if (lookupInput) lookupInput.addEventListener('keydown', function (event) { if (event.key === 'Enter') { event.preventDefault(); lookupMachine(); } });
    /* 面包屑：点任一段回该级（写 hash → hashchange 统一落地） */
    if ($.siteCrumb) {
      $.siteCrumb.addEventListener("click", function (ev) {
        var b = ev.target.closest && ev.target.closest("button");
        if (!b) return;
        if (b.dataset.to === "plant") { setHash({ level: "plant" }); return; }
        if (!b.dataset.nav) return;
        try { setHash(JSON.parse(decodeURIComponent(b.dataset.nav))); } catch (e) {}
      });
    }

    if ($.siteRetry) {
      $.siteRetry.addEventListener("click", function () {
        S.siteAt = 0;                       // 强制下一拍重取结构
        loadAndRender().then(function () { schedule(POLL_MS); });
      });
    }
    if ($.siteToPlant) {
      $.siteToPlant.addEventListener("click", function () {
        setHash({ level: "plant" });         // 只有"人"能改 hash，数据失败不许改
      });
    }

    /* ---- canvas 交互：点选 / 拖动 / 滚轮缩放 ----
       触摸屏没有 hover，所以"点一下 = 一个动作一个结果"（进下一级），
       hover 只做描边加亮这一层纯装饰，不承载任何信息。 */
    if ($.siteCanvas) {
      var drag = null;
      $.siteCanvas.addEventListener("pointerdown", function (ev) {
        drag = { x: ev.clientX, y: ev.clientY, ox: S.view.panX, oy: S.view.panY, moved: 0 };
        $.siteCanvas.classList.add("dragging");
        if ($.siteCanvas.setPointerCapture) $.siteCanvas.setPointerCapture(ev.pointerId);
      });
      $.siteCanvas.addEventListener("pointermove", function (ev) {
        if (!drag) return;
        var dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
        drag.moved = Math.max(drag.moved, Math.abs(dx) + Math.abs(dy));
        S.view.panX = drag.ox + dx;
        S.view.panY = drag.oy + dy;
        requestSiteDraw();
      });
      $.siteCanvas.addEventListener("pointerup", function (ev) {
        $.siteCanvas.classList.remove("dragging");
        var wasDrag = drag && drag.moved > 4;
        drag = null;
        if (wasDrag) return;
        var r = $.siteCanvas.getBoundingClientRect();
        var px = ev.clientX - r.left, py = ev.clientY - r.top;
        /* 触摸热区外扩 6px：1366 屏上最小楼栋投影约 87×50 px，手指按不准。
           最小中心距 101 px，扩 6 px 不会抢相邻楼栋的命中。 */
        var hit = TwinSite.hitTest(px, py, S.hit, ev.pointerType === "touch" ? 6 : 2);
        if (!hit) return;
        if (S.nav.level === "site") {
          setHash({ level: "building", b: hit.code });
        } else if (S.nav.level === "building" || S.nav.level === "floor") {
          if (hit.access === "none") return;              // 锁定的区不进 L3
          setHash({ level: "zone", b: S.nav.b, f: hit.level, z: hit.code });
        } else if (S.nav.level === "zone") {
          /* 第三级：点机台 → 打开右侧抽屉看详情（不再下钻，已经是最底层） */
          if (hit.code) openDrawer(hit.code);
        }
      });
      $.siteCanvas.addEventListener("pointercancel", function () {
        drag = null; $.siteCanvas.classList.remove("dragging");
      });
      $.siteCanvas.addEventListener("wheel", function (ev) {
        ev.preventDefault();
        var k = Math.exp(-ev.deltaY * 0.0012);
        var z = S.view.zoom * k;
        z = Math.max(0.6, Math.min(3, z));
        // 以指针为锚点缩放：先算出指针在"未缩放坐标"里的位置，再反推平移
        var r = $.siteCanvas.getBoundingClientRect();
        var px = ev.clientX - r.left, py = ev.clientY - r.top;
        var ratio = z / S.view.zoom;
        S.view.panX = px - (px - S.view.panX) * ratio;
        S.view.panY = py - (py - S.view.panY) * ratio;
        S.view.zoom = z;
        requestSiteDraw();
      }, { passive: false });
    }

    /* 楼栋卡点击：卡片是 DOM、体块是 canvas，两条路径都得能下钻。
       只有 L1 的卡片带 data-code（L2 的标签是层号/区名，不在这条路径上）。 */
    if ($.siteLabels) {
      $.siteLabels.addEventListener("click", function (ev) {
        var c = ev.target.closest ? ev.target.closest(".bcard") : null;
        if (!c || !c.dataset.code || S.nav.level !== "site") return;
        setHash({ level: "building", b: c.dataset.code });
      });
    }

    /* 深链：hashchange 只重绘。**不调 loadAndRender、不碰 schedule** ——
       否则切换层级会把轮询节奏打乱（甚至把用户 30 秒后弹回原层级）。 */
    window.addEventListener("hashchange", onHashChange);

    $.btnNow.addEventListener("click", function () {
      $.btnNow.disabled = true;
      loadAndRender().then(function () {
        $.btnNow.disabled = false;
        S.backoff = BACKOFF_START;
        schedule(POLL_MS);
      });
    });

    $.btnDensity.addEventListener("click", function () {
      S.density = S.density === "detail" ? "compact" : "detail";
      txt($.densityText, S.density === "detail" ? "明细" : "色块");
      $.btnDensity.classList.toggle("on", S.density === "compact");
      renderFloor();
    });

    $.btnTheme.addEventListener("click", applyThemeToggle);
    if ($.btnPalette) $.btnPalette.addEventListener("click", cyclePalette);
    $.drClose.addEventListener("click", closeDrawer);
    $.mask.addEventListener("click", closeDrawer);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        /* Esc 的优先级链：抽屉打开时**先关抽屉**（这是现状行为，不能变），
           否则退回上一级；在全厂 2×2 上不动（没有更上一级）。 */
        if ($.drawer && $.drawer.classList.contains("open")) { closeDrawer(); return; }
        if (S.nav.level === "zone") { setHash(parentNav(S.nav)); return; }
        if (S.nav.level === "building" || S.nav.level === "floor") {
          setHash({ level: "site" }); return;
        }
        if (S.nav.level === "site") { setHash({ level: "plant" }); }
      }
    });

    document.addEventListener("visibilitychange", function () {
      S.hidden = document.hidden;
      if (S.hidden) { clearTimer(); stopClock(); stopRealtime(); }
      else { S.backoff = BACKOFF_START; startClock(); startRealtime(); tick(); }
    });

    window.addEventListener("pagehide", function () {
      clearTimer();
      stopClock();
      stopRealtime();              // 长连接必须显式收，否则离开页面后还挂在后端
      if (S.chart && !S.chart.isDisposed()) S.chart.dispose();
    });

    /* 平面图按**像素**摆放（mm→px），窗口一变就必须重排；去抖 120ms 防拖动时狂重排。 */
    window.addEventListener("resize", function () {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () {
        if (isCanvasLevel()) renderSiteCanvas();
        else renderFloor();          // 隐藏期间 clientWidth=0，切回来必须显式重排
        if (S.chart && !S.chart.isDisposed()) S.chart.resize();
      }, 120);
    });
  }

  /* 上一层：zone → 楼层（该栋只有一层就直接到楼栋）→ 楼栋 → 厂区 */
  function parentNav(nav) {
    if (nav.level === "zone") {
      var b = buildingOf(nav.b);
      if (!b || (b.floors || []).length <= 1) return { level: "building", b: nav.b };
      return { level: "building", b: nav.b, f: nav.f };
    }
    if (nav.level === "floor") return { level: "building", b: nav.b };
    if (nav.level === "building") return { level: "site" };
    return { level: "plant" };
  }

  function applyThemeToggle() {
    var dark = document.documentElement.classList.toggle("dark");
    try { localStorage.setItem(LS_MODE, dark ? "dark" : "light"); } catch (e) {}
    var icon = $.btnTheme.querySelector(".ms");
    if (icon) txt(icon, dark ? "dark_mode" : "light_mode");
    renderRateChart();
  }

  /* 本页（数字孪生）没设置过主题时，跟随系统主题。
     原来写死"没设置就是暗"，于是系统切到日间、这块屏还是黑的 ——
     用户（2026-10-21）报的"系统日间模式的底图是深色的"就是它。
     优先级：本页显式设置 > 系统 mesMode（含 auto）> 默认暗。 */
  function systemDark() {
    var m = null;
    try { m = localStorage.getItem("mesMode"); } catch (e) { m = null; }
    if (m === "light") return false;
    if (m === "dark") return true;
    try { return window.matchMedia("(prefers-color-scheme: dark)").matches; }
    catch (e) { return true; }
  }

  function initTheme() {
    var v = null;
    try { v = localStorage.getItem(LS_MODE); } catch (e) {}
    var dark = v === "light" ? false : (v === "dark" ? true : systemDark());
    document.documentElement.classList.toggle("dark", dark);
    var icon = $.btnTheme.querySelector(".ms");
    if (icon) txt(icon, dark ? "dark_mode" : "light_mode");
  }

  /* ==================== 启动 ==================== */
  function boot() {
    if (!$.stage) return;
    initTheme();
    syncPalette();
    if ($.btnPalette) {
      var cur = null;
      try { cur = localStorage.getItem(LS_PALETTE); } catch (e) {}
      $.btnPalette.title = "主色：" + paletteLabel(cur) + "（点击切换，与主应用共用偏好）";
    }
    bind();
    startClock();
    S.hidden = document.hidden;
    /* 先把 URL 解析成 S.nav，**再**发第一发请求 —— 否则首帧会先画 L1 再跳走 */
    S.nav = collapseIfTrivial(parseHash());
    if (S.nav.bad != null) {
      // 无法识别的 hash：静默退到默认层级，并用 replaceState 归一化（不产生历史项）
      setHash(NAV_DEFAULT, true);
    }
    syncNavDerived();
    tick();
    startRealtime();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  window.__twinDebug = function () {
    return {
      sources: S.sources,
      machines: S.machines.length,
      plotted: S.machines.filter(hasPos).length,
      unplaced: S.machines.filter(function (m) { return !hasPos(m); }).length,
      workOrders: S.workOrders.length,
      dispatches: S.dispatches.length,
      alarms: S.alarms.length,
      degraded: S.degraded,
      lastOk: S.lastOk ? S.lastOk.toString() : null,
      drilled: S.drillWorkshop,
      density: S.density,
      echarts: !!window.echarts,
      /* 三级导航的排障出口：层级、结构到没到、卡片状态、命中数 */
      nav: { level: S.nav.level, b: S.nav.b, f: S.nav.f, z: S.nav.z,
             /* 派生出来的**区域对象**（不是 nav.z 那个字符串）——
                第三级画布靠它拿 w/h，它为空就走不到 zone 分支。 */
             zone: S.nav.zone ? (S.nav.zone.code || "?") : null,
             zoneWH: S.nav.zone ? [S.nav.zone.w, S.nav.zone.h] : null,
             zoneMachines: S.zoneMachines ? S.zoneMachines.length : -1 },
      /* 命中列表长度 + 上一帧耗时：第三级（区域平面）加了画布渲染之后，
         这两项是"到底画了没有 / 画了多久"的唯一可断言出口 ——
         光看截图分不出"没画"和"画在画布外面"。 */
      hit: (S.hit || []).length,
      lastDrawMs: Math.round(S.lastDrawMs || 0),
      site: S.site ? {
        buildings: S.site.buildings.length,
        revision: S.siteRev,
        err: S.siteErr,
        zones: (S.site.buildings || []).reduce(function (a, b) {
          return a + (b.floors || []).reduce(function (c, f) { return c + (f.zones || []).length; }, 0);
        }, 0)
      } : null,
      siteMetrics: S.siteMetrics ? { asOf: S.siteMetrics.as_of } : null,
      siteBuildings: (S.site && S.site.buildings || []).map(function (b) {
        return { code: b.code, cx: b.cx, cy: b.cy };
      }),
      metricsErr: S.metricsErr,
      cards: Object.keys(S.cards).length,
      hit: S.hit.length,
      /* 命中区中心点（画布 CSS 像素，已含 zoom/pan）。**给验收脚本用**：
         楼栋/楼层/区是画在 canvas 上的，没有 DOM 元素可点，
         脚本只能按坐标点；没有这个出口就只能靠估算坐标，一改布局就失效。 */
      hitBoxes: (S.hit || []).map(function (h) {
        var pts = h.pts || [], x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        pts.forEach(function (pt) {
          if (pt[0] < x0) x0 = pt[0]; if (pt[0] > x1) x1 = pt[0];
          if (pt[1] < y0) y0 = pt[1]; if (pt[1] > y1) y1 = pt[1];
        });
        return { code: h.code, level: h.level,
                 x: Math.round((x0 + x1) / 2), y: Math.round((y0 + y1) / 2) };
      }),
      stateText: STATE_TEXT,
      drawMs: S.lastDrawMs || null,
      view: { zoom: S.view.zoom, panX: Math.round(S.view.panX), panY: Math.round(S.view.panY) }
    };
  };
})();
