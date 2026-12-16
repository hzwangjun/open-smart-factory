/* ==========================================================================
   报表壳 —— 取数与渲染（独立页 /app/report/ + SPA 内嵌共用同一份）
   ==========================================================================
   契约唯一来源：docs/report_contract.md。本文件**只按契约画响应**，
   不自己定义业务口径、不给字段补含义（口径文案一律用后端下发的 definition / hint）。
   接口：GET /api/v1/reports/<code>/?days=N[&stale_days=30|60|90]
         （code ∈ warehouse | production；stale_days 只属于仓储）

   ## 三条硬约定（与仓库大屏 static/js/wms_screen.js 同一套纪律）
   1) **失败不清屏**：保留上一次成功的数据，顶部显示"数据中断 + 屏上数据停在几点"；
      从没成功过则显示可读空态 —— 不白屏，也不拿 0 冒充"没有数据"。
   2) **null 与 0 分开**：null 显示 —（不可算 / 无数据），0 就是 0；
      KPI 的 status 不是 ok 时，把后端给的 hint 展示出来。
   3) **颜色只有一份来源**：JS 每次渲染都现取 CSS 变量（getComputedStyle），
      不缓存、不写第二份 hex —— ECharts 画在 canvas 上，吃不到 var()。

   ## 无轮询
   报表不是实时页（契约 §5）：不 setInterval，只有手动刷新与切换报表/窗口/阈值时取数。
   ## 页面隐藏时不渲染
   document.hidden 时取到的数据先挂起，回到可见后再渲染（隐藏时 ECharts init 是 0×0）。
   ## 主题切换只重设配色
   html 的 class / data-theme 变化时，对已存在的 ECharts 实例 setOption 只改视觉；
   **不重建 DOM、不重新取数**。
   ## XSS
   接口字符串一律 textContent / setAttribute；ECharts 的 tooltip formatter 返回 HTML，
   统一走 esc()。本文件**没有 innerHTML / outerHTML / insertAdjacentHTML / document.write**。
   ## CSV 导出（2026-10-29 改：从"前端拼 Blob"改成"让后端出文件"）
   为什么不再在前端 buildCsv：
     · 导出的口径必须和屏幕**同源**。前端只能拿渲染出来的 table 区块拼一遍，
       后端 `?format=csv` 给的是"区块/指标/数值/单位"四列长表（含 KPI，含图的数）；
       两边各拼一份 = 早晚两份数不一致，出错时无从判断哪份对。
     · 大表要整个进内存（Blob），而且 Blob 与"服务器下载"的保存对话框行为不一样，
       用户会问"为什么这次直接存到下载目录、上次弹框"。
   触发方式是 `<a download>`（空值 → 文件名交给后端 Content-Disposition）：
     · 不 fetch 再 blob（理由同上），也不 window.location.href（下载失败时整页被
       JSON 错误页替换掉，用户会以为报表崩了）；
     · **已知代价（2026-10-29 team-lead 裁决：接受，不做探活）**：浏览器对 download
       属性不看 Content-Type，后端 500/404 的 JSON 会被存成 .csv。
       本侧的缓解只有一条：没有数据时按钮必须 disabled（别在没数据时让人导出）。
       剩下的窗口（页面已渲染、点击前服务崩）**故意不堵**：
       探活要同参数把整份报表聚合查询再跑一遍，为极窄窗口翻倍最重的开销，不值。
       "拿到假文件"改成**可发现**而不是静默 —— 由 CSV 文件自己声明数据行数
       （口径段第一行「本文件共 N 行数据」，be-report-export 实现），
       用户对不上 Excel 行数即知文件是错的。
       ⚠ 后人别"顺手加个 HEAD/fetch 探活"：那正是被否掉的方案（见 docs/reports.md）。
   参数必须带当前筛选条件（days / stale_days），否则导出的不是屏幕上这一份；见 exportUrl()。

   ## 呆滞阈值 = 全站设置（2026-10-29 新增）
   `GET  /api/v1/reports/settings/` → {stale_days, source, source_label, min, max}
   `PUT` 同一路径 → 保存全站默认值（返回与 GET 同形状；非管理员 403，非法值 400 中文 detail）。
   它不是"本次请求参数"：改它会写服务端、影响所有人，所以是"输入框 + 保存"而不是
   即时生效的下拉。临时对比仍可用地址参数 `?stale_days=` 覆盖本次请求。
   报表响应额外给 `report.stale_days` + `stale_days_source`(query|site|default) +
   `stale_days_source_label`（后端中文："URL 参数"/"站点配置"/"系统默认"）。
   **来源一律读后端，前端不推断**：settings 的 `source` 说的是"全站默认值来自哪"，
   报表的 `stale_days_source` 说的是"本次生效值来自哪"，是两个问题，别混写一个变量
   （曾经混写过，见 mount 里 staleSource 的注释）。
   两个参数一起出现时永远以 URL 覆盖值为准，且界面必须显示"本次生效 N 天（来自 URL 参数）"，
   否则用户会以为"保存没生效"。

   ## 独立页与 SPA 内嵌（两套宿主，一份代码）
   window.MESReport = {
     mount(root, opts)  — 幂等挂载；
       opts: { standalone, code, days, staleDays, ignoreUrl, fetcher }
       · standalone=true  → 独立页：状态写进 location.search（?r=&days=&stale=）
       · standalone=false → SPA：**绝不写 location.search**（会破坏 hash 路由），
         root 加 .is-embedded、body 加 .rpt-embedded，opts.code/days/staleDays 优先
     unmount()          — 销毁当前实例（图表/事件/observer/body 类），SPA 离开时调
     get()              — 当前实例只读快照（排障）；未挂载返回 null
   }
   本文件在 DOM 就绪后自启，但 **`document.getElementById("root")` 存在时直接 return**：
   那是 SPA 外壳，deep link 到 #report 时必须由 app.js 用 standalone:false 显式 mount，
   否则会被独立页模式抢绑（地址栏被写、嵌入类没加）。独立页没有 #root，不受影响。
*/
(function () {
  "use strict";

  var API_BASE = "/api/v1/reports/";
  /* 全站设置（呆滞阈值）与报表同域同前缀，单独一条路径。
     ⚠ 后端要把它注册在 `api/v1/reports/<str:code>/` **之前**，
     否则 settings 会被通配当成 report code（实测过：返回 {"detail":"未知报表"}）。 */
  var SETTINGS_URL = API_BASE + "settings/";

  /* 契约 §0/§2 只定义这两个 code；URL / data-* 上的其它值一律回落到默认（契约 §5） */
  var CONTRACT_CODES = { warehouse: true, production: true };
  /* 页面只给三档时间窗（7 / 30 / 90）；非法值回落 30（与契约 §3 的 days 默认一致） */
  var DAY_OPTIONS = [7, 30, 90];
  var DEFAULT_CODE = "warehouse";
  var DEFAULT_DAYS = 30;
  /* 呆滞阈值的合法范围与默认值（契约：夹 1..365，默认 30）。
     注意它不是三档下拉了：三档把"阈值"表达成 UI 选项，用户量到 45 天填不进去。
     这里只做**范围**校验，档位概念整体去掉；min/max 优先用接口下发的。 */
  var STALE_MIN = 1;
  var STALE_MAX = 365;
  var DEFAULT_STALE_DAYS = 30;
  /* ECharts 只认字面色，所以只能把这些 **CSS 变量名** 翻译成计算值。
     这是一个"取色清单"，不是色板：真正的值全部住在 mes_theme.css。 */
  var COLOR_VARS = ["--accent", "--ok", "--warn", "--danger", "--text-3"];

  /* 当前挂载的实例。
     为什么需要它：SPA 里 app.js 用 window.MESReport.unmount() 收尾，而 mount()
     是"传 root 进来"的，unmount 没有参数 —— 这里记一份，纯前端、不引状态库。
     同一时刻只可能有一块报表在屏幕上（独立页或 SPA 的一个视图），所以单例足够。 */
  var activeInstance = null;

  /* ==================================================================
     小工具（全部 ES5，无框架、无构建、无新依赖）
     ================================================================== */

  function toArray(list) {
    var out = [];
    if (!list) return out;
    for (var i = 0; i < list.length; i++) out.push(list[i]);
    return out;
  }

  function node(tag, cls) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    return e;
  }

  /* 所有文本都从这里进 DOM：textContent，绝不拼 HTML 字符串 */
  function text(tag, cls, content) {
    var e = node(tag, cls);
    e.textContent = content === null || content === undefined ? "" : String(content);
    return e;
  }

  function icon(name) {
    var e = text("span", "material-symbols-outlined", name);
    e.setAttribute("aria-hidden", "true");
    return e;
  }

  function clear(target) {
    if (!target) return;
    while (target.firstChild) target.removeChild(target.firstChild);
  }

  function el(state, id) {
    return state.root ? state.root.querySelector("#" + id) : null;
  }

  function setText(state, id, value) {
    var target = el(state, id);
    if (target) target.textContent = value === null || value === undefined ? "" : String(value);
  }

  /* 颜色：一律从 CSS 变量现取、不缓存。
     读不到时返回空串，**不给兜底 hex**：给兜底就等于在 JS 里存第二份色值，
     主题改了它不跟着改，而且永远"看起来正常"（wms_screen.js 的注释里记过这个事故）。 */
  function cssVar(name) {
    try {
      var root = document.documentElement;
      if (!root || !window.getComputedStyle) return "";
      var v = window.getComputedStyle(root).getPropertyValue(name);
      return v ? String(v).trim() : "";
    } catch (e) {
      return "";
    }
  }

  function chartPalette() {
    var out = [];
    for (var i = 0; i < COLOR_VARS.length; i++) {
      var c = cssVar(COLOR_VARS[i]);
      if (c) out.push(c);
    }
    return out;
  }

  function hasEcharts() {
    return !!(window.echarts && typeof window.echarts.init === "function");
  }

  function esc(value) {
    return String(value === null || value === undefined ? "" : value).replace(
      /[&<>"']/g,
      function (ch) {
        if (ch === "&") return "&amp;";
        if (ch === "<") return "&lt;";
        if (ch === ">") return "&gt;";
        if (ch === '"') return "&quot;";
        return "&#39;";
      }
    );
  }

  /* 契约 §5：整数原样、非整数保留 1 位、≥100000 可缩写为「万」但必须带 title 原值
     （title 由调用方在 DOM 上补；canvas 里的 tooltip 一律显示完整 fmt 值）。
     null/undefined → —；空串保留空（"没有这个字符"和"没有数据"是两件事）。 */
  function fmt(value) {
    if (value === null || value === undefined) return "—";
    if (value === "") return "";
    var n = Number(value);
    if (!isFinite(n)) return String(value); /* 日期 / 编码等非数值原样显示 */
    if (Math.abs(n) >= 100000) return (n / 10000).toFixed(1) + "万";
    if (Number.isInteger(n)) return String(n);
    return n.toFixed(1);
  }

  /* 图表数据：null 保持 null（ECharts 画成缺口），非数值也当 null，不硬补 0 */
  function numOrNull(value) {
    if (value === null || value === undefined || value === "") return null;
    var n = Number(value);
    return isFinite(n) ? n : null;
  }

  /* 一块数据里有没有**任何**可画的数值：
     全是 null 时（例如混单位下的达成率，契约要求 ratio 类给 null）不画空图，
     改成纯文本表格 —— 一张只有类目、没有柱子、也没有坐标刻度的空图
     看起来就是"渲染坏了"，而不是"这个数不可算"。 */
  function anyNumber(list) {
    if (!Array.isArray(list)) return false;
    for (var i = 0; i < list.length; i++) {
      if (numOrNull(list[i]) !== null) return true;
    }
    return false;
  }

  function pad2(n) {
    return n < 10 ? "0" + n : String(n);
  }

  function fmtClock(d) {
    return pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
  }

  function fmtDateTime(value) {
    if (value === null || value === undefined || value === "") return "—";
    var d = new Date(value);
    if (isNaN(d.getTime())) return String(value); /* 无法解析就原样显示，不吞掉信息 */
    return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) +
      " " + fmtClock(d);
  }

  function requestFrame(fn) {
    try {
      if (typeof window.requestAnimationFrame === "function") {
        window.requestAnimationFrame(fn);
        return;
      }
      window.setTimeout(fn, 0);
    } catch (e) {
      fn();
    }
  }

  function emptyBox(iconName, title, hint) {
    var box = node("div", "rpt-empty");
    box.appendChild(icon(iconName));
    box.appendChild(text("p", "rpt-empty-title", title));
    if (hint) box.appendChild(text("p", "rpt-empty-hint", hint));
    return box;
  }

  /* ==================================================================
     参数：code / days 的合法值与回落（非法值不许 500，也不许把请求打出去）
     ================================================================== */

  function normCode(value) {
    if (value === null || value === undefined) return null;
    var v = String(value);
    return Object.prototype.hasOwnProperty.call(CONTRACT_CODES, v) ? v : null;
  }

  function normDays(value) {
    if (value === null || value === undefined || value === "") return null;
    var n = Number(value);
    return DAY_OPTIONS.indexOf(n) >= 0 ? n : null;
  }

  /* opts.days 来自 SPA 的 hash 深链（app.js 直接把 #report?days=45 里的数传进来），
     契约允许 1..365，所以这里比页面按钮宽一档：**只认范围、不认三档**。
     页面按钮仍只有 7/30/90；非三档时按钮不高亮，但请求按传入值发。 */
  function normDaysRange(value) {
    if (value === null || value === undefined || value === "") return null;
    var n = Number(value);
    if (!isFinite(n)) return null;
    n = Math.round(n);
    return n >= 1 && n <= 365 ? n : null;
  }

  /* 呆滞阈值只认范围（1..365 的整数），不认"三档"。
     返回 null = 这个值不可用（非数字 / 小数 / 越界 / 空）；
     调用方据此回落到"没有覆盖值"，让后端用全站默认值。 */
  function normStaleDays(value) {
    if (value === null || value === undefined || value === "") return null;
    var n = Number(value);
    if (!isFinite(n) || n !== Math.round(n)) return null;
    return n >= STALE_MIN && n <= STALE_MAX ? n : null;
  }

  /* 输入框校验：和 normStaleDays 的区别是**要告诉用户错在哪**。
     为什么前端先拦：等后端 400 再提示，用户得先网络往返、再读一段 detail；
     而且 0 / 366 / 空 / "45天" 这四类错误本地就能判，没必要打到服务端。
     只认纯数字（/^\d+$/）：允许 "4e1" "45.0" "0x2d" 会让"看起来填对了但没生效"，
     阈值是天数，只有十进制整数有意义。 */
  function validateStaleInput(raw) {
    var s = String(raw === null || raw === undefined ? "" : raw).trim();
    if (!s) return { ok: false, reason: "empty" };
    if (!/^\d+$/.test(s)) return { ok: false, reason: "nan" };
    var n = Number(s);
    if (n < STALE_MIN || n > STALE_MAX) return { ok: false, reason: "range" };
    return { ok: true, value: n };
  }

  /* 校验失败的中文原因（同一条文案在多处复用，避免两处措辞不一致）。
     "nan" 的措辞改过：输入框从 type=number 改成 text 之后，字母/小数点/空格
     真的能敲进去了（number 类型浏览器会直接吞掉），所以要说"只能填整数"，
     而不是旧的"不是整数"（后者听起来像"你填的是小数"，但用户可能填的是 "abc"）。 */
  function invalidReasonText(reason) {
    if (reason === "empty") return "没有填值";
    if (reason === "nan") return "只能填整数（数字）";
    if (reason === "range") return "超出 " + STALE_MIN + "–" + STALE_MAX + " 天";
    return "不合法";
  }

  /* 首次加载的来源优先级：显式 opts > URL > 节点 data-* > 契约默认。
     深链（?r=production&days=90&stale_days=60）可直达；非法值回落默认（契约 §5）。
     ## stale 的两种名字
     页面地址栏用 `?stale_days=`（与后端参数同名，用户看到的名字和接口一致）；
     旧深链 `?stale=` 仍然**读**（不能因为改名就让别人收藏的链接失效），但只写新名字。
     ## 为什么返回"覆盖值"而不是"生效值"
     没有覆盖值时我们**故意不把 stale_days 发给后端**，让后端用它自己的全站默认值 ——
     保存后能靠"响应里的 stale_days 变了"证明保存真的生效，而不是被前端钉住一个旧数。
     stale 只有独立页才从 URL 读：SPA 的地址栏属于外壳（hash 路由），
     ?stale_days= 是独立页自己的深链参数，混进 SPA 只会让同一块屏有两种入口语义。 */
  function initialSelection(root, opts, standalone) {
    var fromUrlCode = null;
    var fromUrlDays = null;
    var fromUrlStale = null;
    try {
      if (!opts.ignoreUrl && window.location && window.location.href &&
          typeof window.URL === "function") {
        var u = new window.URL(window.location.href);
        fromUrlCode = u.searchParams.get("r");
        fromUrlDays = u.searchParams.get("days");
        if (standalone) {
          fromUrlStale = u.searchParams.get("stale_days") || u.searchParams.get("stale");
        }
      }
    } catch (e) { /* URL 解析失败按没有参数处理 */ }

    var attrCode = null;
    var attrDays = null;
    try {
      if (root && typeof root.getAttribute === "function") {
        attrCode = root.getAttribute("data-report");
        attrDays = root.getAttribute("data-days");
      }
    } catch (e) { /* 忽略 */ }

    return {
      code: normCode(opts.code) || normCode(fromUrlCode) || normCode(attrCode) || DEFAULT_CODE,
      days: normDaysRange(opts.days) || normDays(fromUrlDays) || normDays(attrDays) || DEFAULT_DAYS,
      /* null = 没有覆盖值（用全站默认值）。opts.staleDays 来自 SPA 的 hash 深链，
         app.js 会传一个数（缺省 30）：内嵌模式下它就是本屏的覆盖值，行为与改造前一致。 */
      staleOverride: normStaleDays(opts.staleDays) || normStaleDays(fromUrlStale),
    };
  }

  /* 状态写回 URL：replaceState（切报表/窗口不该在浏览器历史里堆一长串）。
     ⚠ 内嵌（SPA）时**一个字都不写**：地址栏属于外壳的 hash 路由，
       报表改 ?r=&days=&stale_days= 会把 SPA 的路由/深链搞乱。
       内嵌状态由 app.js 的 opts 决定，不靠地址栏。
     ## 只写 stale_days，且只在有覆盖值时写
     · 参数名与后端同名（用户复制地址去问后端/看接口时是同一个词）；
     · 没有覆盖值就**删掉**它 —— 地址栏里留着 ?stale_days=30 会让用户以为
       "我看到了一个固定的阈值"，而实际它应该是"跟着全站默认值走"；
       保存成功后也靠这条把旧覆盖值清掉，屏上才会真的换到新默认值。
     · 旧参数 stale= 顺手清掉（只读不写，见 initialSelection）。 */
  function writeUrl(state) {
    if (state.embedded) return;
    try {
      if (!window.history || typeof window.history.replaceState !== "function") return;
      if (!window.location || typeof window.URL !== "function") return;
      var u = new window.URL(window.location.href);
      u.searchParams.set("r", state.code);
      u.searchParams.set("days", String(state.days));
      if (state.code === "warehouse" && state.staleOverride !== null &&
          state.staleOverride !== undefined) {
        u.searchParams.set("stale_days", String(state.staleOverride));
      } else {
        u.searchParams.delete("stale_days");
      }
      u.searchParams.delete("stale");
      window.history.replaceState(null, "", u.pathname + u.search + u.hash);
    } catch (e) { /* 隐私模式 / file:// 下写不了，仅本次生效 */ }
  }

  /* 呆滞阈值控件：只在仓储报表可见（生产报表没有呆滞口径，连设置块都不显示）。 */
  function syncStaleControl(state) {
    var box = el(state, "rptStaleBox");
    var input = el(state, "rptStaleInput");
    var save = el(state, "rptStaleSave");
    var visible = state.code === "warehouse";
    if (box) box.hidden = !visible;
    if (input) {
      /* min/max 跟接口走（后端可能把范围收窄/放宽）。改范围不改文案：
         提示里的 1–365 由 invalidReasonText 从同一对常量拼，避免两处措辞不一致。 */
      input.min = String(state.staleMin);
      input.max = String(state.staleMax);
      /* 用户正在改的时候**不许**被刷新覆盖掉（否则"我明明填了 45，一刷新变回 30"）。
         只在没动过输入框时才同步成"当前全站默认值"（读不到就用本次生效值）。 */
      if (!state.staleDirty) input.value = String(inputStaleValue(state));
      input.setAttribute("aria-invalid", state.staleInvalid ? "true" : "false");
      input.disabled = state.staleLocked;
      /* 禁用状态必须说明"为什么禁用、怎么办"：只有一个灰输入框，
         用户会以为页面卡了。触摸屏没有 hover，所以真正的解释在说明行里，
         这里只是给鼠标用户的补充。 */
      input.setAttribute("title", state.staleLocked
        ? "保存被拒绝（" + (state.staleLockReason || "权限不足") + "），临时对比请用" +
          (state.standalone ? "地址参数 ?stale_days=" : "外层页面传入的 staleDays")
        : "最近多少天内没有出库流水算呆滞，范围 " + state.staleMin + "–" + state.staleMax +
          " 天（只影响仓储报表）");
    }
    if (save) {
      save.disabled = state.staleLocked || state.staleSaving || !visible;
      save.textContent = state.staleSaving ? "保存中…" : "保存";
      save.setAttribute("title", state.staleLocked
        ? "没有权限保存全站默认值（" + (state.staleLockReason || "权限不足") + "）"
        : "保存为全站默认值（需要管理员）；保存后就地重载报表，不整页刷新");
    }
    /* ± 按钮的可用性必须跟输入框的值同步（值到了 365，+1/+5 要立刻变灰）。 */
    updateStepButtons(state);
  }

  /* 步进按钮的起点值：纯数字就认它（**哪怕越界** —— 从 0 按 +1 得到 1 是最自然的救法），
     空/乱码则从"当前生效值"起步（不猜用户想干什么，用屏上正在用的那个数）。
     这样"填了 0 再点 +1"= 1、"填了 366 再点 −1"= 365，不用先改对再步进。 */
  function stepBase(state) {
    var input = el(state, "rptStaleInput");
    var raw = input && input.value !== null && input.value !== undefined
      ? String(input.value).trim()
      : "";
    if (/^\d+$/.test(raw)) return Number(raw);
    return currentStale(state);
  }

  /* 四个 ± 按钮的可用状态：**到边界就禁用**，而不是"点了数字不动"。
     判据是"点下去结果也不会变"：值 >= max 时 +1 与 +5 一起禁用（+1 也是白点），− 同理。
     另外 staleLocked（403 后）/ 保存中 / 生产报表（块已隐藏）时一律禁用。
     为什么按下标逐个找元素而不缓存：这个函数会在每次 sync 时跑，
     缓存一份就不再是"从 DOM 现取"，容易和实际 DOM 漂移（本项目反复踩过）。 */
  function updateStepButtons(state) {
    var base = stepBase(state);
    var off = state.staleLocked || state.staleSaving || state.code !== "warehouse";
    var atMax = base >= state.staleMax;
    var atMin = base <= state.staleMin;
    var setDisabled = function (id, disabled) {
      var btn = el(state, id);
      if (btn) btn.disabled = !!disabled;
    };
    setDisabled("rptStaleDec5", off || atMin);
    setDisabled("rptStaleDec1", off || atMin);
    setDisabled("rptStaleInc1", off || atMax);
    setDisabled("rptStaleInc5", off || atMax);
  }

  /* 点 ± ：**只改输入框里的数字，不发 PUT**。
     这是本轮的硬约束：全站默认值改到一半（45→4）就被写进库、影响所有人的报表，
     是明确否掉的形态；写入只能由「保存」触发一次。
     夹取在点击时做（min/max 来自 GET /settings/，不写死 1/365），
     夹完顺手清掉红框并刷新说明行 —— 数字变了，"未保存"那句必须跟着变。 */
  function stepStale(state, delta) {
    if (state.staleLocked || state.staleSaving) return;
    if (state.code !== "warehouse") return;
    var input = el(state, "rptStaleInput");
    if (!input) return;
    var next = stepBase(state) + delta;
    if (next < state.staleMin) next = state.staleMin;
    if (next > state.staleMax) next = state.staleMax;
    input.value = String(next);
    state.staleDirty = true;   /* 改过但没保存：刷新/重载不许覆盖它 */
    state.saveMsg = null;      /* 上一条"已保存 45"不再是当前事实 */
    state.staleInvalid = null; /* 夹取过的值一定落在范围内，红框可以撤了 */
    syncStaleControl(state);
    renderStaleHint(state);
  }

  function syncControls(state) {
    state.codeBtns.forEach(function (btn) {
      var on = normCode(btn.getAttribute("data-rpt-code")) === state.code;
      btn.classList.toggle("is-on", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
    state.daysBtns.forEach(function (btn) {
      var on = normDays(btn.getAttribute("data-rpt-days")) === state.days;
      btn.classList.toggle("is-on", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  /* ==================================================================
     呆滞阈值（全站设置：读 / 存 / 显示生效值）
     ------------------------------------------------------------------
     这是本页唯一"会写服务端"的控件，状态机比别的控件复杂，所以单独一节。
     状态字段（都在 state 上，初值见 mount）：
       staleOverride  本次请求用的覆盖值（来自 URL / SPA opts）；null = 用全站默认值
       staleSaved     全站默认值（GET settings 得到；未知为 null）
       staleEffective 上一次报表响应里真正生效的值（report.stale_days）
       staleSource    生效值来源（report.stale_days_source；后端没下发时前端兜底推断）
       staleDirty     用户是否动过输入框（动过就不许被刷新覆盖）
       staleInvalid   本地校验未通过的原因（空/非整数/越界）
       staleLocked    PUT 被 403 拒绝过 → 输入框与保存都禁用，且提示怎么写临时参数
       staleSaving    保存请求在途（按钮文案改"保存中…"，防连点）
       saveMsg        保存结果文案 {tone,text}；下一次编辑/保存前不清空
     ================================================================== */

  /* 本次请求"应该用"的阈值：覆盖值 > 全站默认值 > 上次生效值 > 契约默认。
     顺序不能反：覆盖值永远优先（用户可以临时对比），没有覆盖才谈默认值。 */
  function currentStale(state) {
    if (state.staleOverride !== null && state.staleOverride !== undefined) return state.staleOverride;
    if (state.staleSaved !== null && state.staleSaved !== undefined) return state.staleSaved;
    if (state.staleEffective !== null && state.staleEffective !== undefined) return state.staleEffective;
    return DEFAULT_STALE_DAYS;
  }

  /* 输入框里该显示什么：它代表"全站默认值"，所以优先 staleSaved。
     拿不到全站默认值（GET settings 失败）时才退到覆盖值/生效值，
     并在说明行里讲清"全站默认值未知"——不假装知道。 */
  function inputStaleValue(state) {
    if (state.staleSaved !== null && state.staleSaved !== undefined) return state.staleSaved;
    return currentStale(state);
  }

  /* 覆盖值的说法要跟着宿主变：
     独立页的覆盖值来自地址栏（?stale_days=），SPA 内嵌时地址栏属于外壳，
     覆盖值来自 app.js 的 hash 参数 —— 说成"来自 URL 参数"在内嵌态就是一句假话
     （用户去改地址栏没有任何效果）。所以这里按 standalone 分两种措辞。 */
  function overrideOriginText(state) {
    return state.standalone ? "来自 URL 参数" : "来自页面传参";
  }

  /* 覆盖值怎么给：独立页写地址栏，内嵌写在 SPA 的 hash 参数里 */
  function overrideHowToText(state) {
    return state.standalone
      ? "用地址参数 ?stale_days= 覆盖本次请求，例如地址栏加 ?r=warehouse&stale_days=45。"
      : "由外层页面传入 staleDays 参数覆盖本次请求（内嵌模式下没有可改的地址栏）。";
  }

  /* 生效值说明：保存后用户最关心"现在到底按几天判"。
     来源是覆盖值时必须点出来，否则用户会以为"我保存的 45 没生效"。
     ## 来源措辞用后端下发的 label
     site →「来自站点配置」、default →「系统默认，还没有人配置过」、query →「来自 URL 参数」。
     default 那句话是刻意加的：它在告诉用户"这个 30 不是谁配的，是系统兜底"，
     有人排查"为什么是 30"时能立刻停止怀疑配置被别人改过。 */
  function effectiveText(state) {
    var eff = state.staleEffective;
    if (eff === null || eff === undefined) return "";
    var fromQuery = state.staleOverride !== null && state.staleOverride !== undefined;
    var label = state.staleSourceLabel || "";
    if (fromQuery || state.staleSource === "query") {
      return "本次生效 " + eff + " 天（" + overrideOriginText(state) + "）" +
        (state.staleSaved !== null && state.staleSaved !== undefined
          ? "，全站默认 " + state.staleSaved + " 天。"
          : "，全站默认值未知（读取失败）。");
    }
    if (state.staleSource === "default") {
      return "本次生效 " + eff + " 天（" + (label || "系统默认") + "，还没有人配置过）。";
    }
    if (state.staleSource === "site") {
      return "本次生效 " + eff + " 天（来自" + (label || "站点配置") + "）。";
    }
    /* 来源未知（后端没下发）：只说"全站默认"，不编具体来源 */
    return "本次生效 " + eff + " 天（全站默认）。";
  }

  /* 输入框当前敲进去的值（不触发任何副作用），给"未保存"提示用 */
  function typedStale(state) {
    var input = el(state, "rptStaleInput");
    return validateStaleInput(input ? input.value : "");
  }

  /* 说明行唯一的渲染入口：状态文案 + 生效值文案拼一句。
     为什么合成一句而不是两个元素：这句话是给"扫一眼"的人看的，
     拆成两块会变成"哪句才是现在的状态"。
     tone 取**最严重**的那个（warn > ok > info）：被拒/非法时不许被"已保存"盖掉。 */
  function renderStaleHint(state) {
    var line = el(state, "rptStaleHint");
    if (!line) return;
    var tone = "info";
    var head = "";
    /* 「改了但还没保存」要看输入框当前值，所以先取一份（纯函数，无副作用） */
    var typed = typedStale(state);
    var unsaved = state.staleDirty && typed.ok && typed.value !== state.staleSaved;
    if (state.code !== "warehouse") {
      /* 生产报表没有呆滞口径：说清"为什么这块不见了"，比沉默消失好 */
      line.textContent = "呆滞阈值：只适用于仓储报表（生产报表没有呆滞判定，本控件已隐藏）。";
      line.setAttribute("data-tone", tone);
      return;
    }
    if (state.staleLocked) {
      tone = "warn";
      head = "保存被拒绝" + (state.staleLockReason ? "（" + state.staleLockReason + "）" : "") +
        "：全站默认值未变。" + overrideHowToText(state);
    } else if (state.staleInvalid) {
      tone = "warn";
      head = "输入不合法（" + invalidReasonText(state.staleInvalid) + "），没有发出保存请求。" +
        "请填 " + state.staleMin + "–" + state.staleMax + " 之间的整数。";
    } else if (state.staleSaving) {
      head = "正在保存…";
    } else if (unsaved) {
      /* 「改了但还没保存」必须说出来：
         否则用户填了 45、看一眼屏上数字没变，会以为"保存过了 / 不生效"。
         这里明确讲清"屏上数据仍按几天判定"，并指出动作在哪。 */
      head = "输入 " + typed.value + " 天尚未保存，" +
        "屏上数据仍按 " + (state.staleEffective !== null && state.staleEffective !== undefined
          ? state.staleEffective
          : currentStale(state)) + " 天判定；点「保存」才会写入全站默认值。";
    } else if (state.saveMsg) {
      tone = state.saveMsg.tone || "info";
      head = state.saveMsg.text;
    } else if (state.settingsLoading) {
      head = "正在读取全站默认值…";
    } else if (state.settingsError) {
      tone = "warn";
      head = "读取全站默认值失败（" + state.settingsError + "），输入框里是本次报表的生效值；" +
        "保存会重新尝试，失败会明确报错。";
    } else {
      head = state.staleSource === "site" || state.staleSource === "default"
        ? "判定「最近多少天没有出库算呆滞」，范围 " + state.staleMin + "–" + state.staleMax +
          " 天，改的是全站默认值（影响所有人）。它与上面「看多少天趋势」是两个独立参数。"
        : "判定「最近多少天没有出库算呆滞」，范围 " + state.staleMin + "–" + state.staleMax +
          " 天，只影响仓储报表；它与上面「看多少天趋势」是两个独立参数。";
    }
    var eff = effectiveText(state);
    line.textContent = "呆滞阈值：" + head + (eff ? " " + eff : "");
    line.setAttribute("data-tone", tone);
  }

  /* CSRF：Session 认证下 DRF 对 PUT/POST 强制校验。
     优先读 <meta name="csrf-token">（base.html / report.html 都有），
     退到 cookie csrftoken（app.js 也是这个读法）。
     "NOTPROVIDED" 是 Django 在拿不到 token 时的占位值，当成没有。 */
  function csrfToken() {
    try {
      var meta = document.querySelector('meta[name="csrf-token"]');
      var v = meta ? meta.getAttribute("content") : "";
      if (v && v !== "NOTPROVIDED") return v;
    } catch (e) { /* 忽略 */ }
    try {
      var m = document.cookie ? String(document.cookie).match(/csrftoken=([^;]+)/) : null;
      if (m && m[1] && m[1] !== "NOTPROVIDED") return m[1];
    } catch (e) { /* 忽略 */ }
    return "";
  }

  /* 读全站设置。失败**不清零**已有值：宁可显示"读取失败"，
     也不要把输入框刷成 30 让用户以为"全站默认值就是 30"。 */
  function loadSettings(state) {
    if (!state.fetcher) return;
    state.settingsLoading = true;
    state.settingsError = null;
    renderStaleHint(state);
    var pending;
    try {
      pending = state.fetcher(SETTINGS_URL, {
        headers: { "Accept": "application/json" },
        credentials: "same-origin",
      });
    } catch (e) {
      state.settingsLoading = false;
      state.settingsError = e && e.message ? String(e.message) : "请求没有发出去";
      renderStaleHint(state);
      return;
    }
    Promise.resolve(pending).then(function (response) {
      if (state.destroyed) return null;
      if (!response || response.ok !== true) {
        return readError(response).then(function (message) {
          throw new Error(message);
        });
      }
      if (typeof response.json !== "function") throw new Error("响应无法解析为 JSON");
      return response.json();
    }).then(function (body) {
      if (state.destroyed || body === null) return;
      /* 兼容裸对象与 {data:{...}} 信封：本项目错误响应走统一信封，
         成功响应目前是裸的，两种都认一下，免得因为一层信封把设置读丢。 */
      var d = body && body.data && typeof body.data === "object" ? body.data : body;
      if (!d || typeof d !== "object") throw new Error("设置响应不是对象");
      var v = normStaleDays(d.stale_days);
      if (v === null) throw new Error("设置响应缺少可用的 stale_days");
      state.staleSaved = v;
      /* 后端下发的 min/max 优先（范围是后端的口径，前端不自己定死） */
      var lo = normStaleDays(d.min);
      var hi = normStaleDays(d.max);
      if (lo !== null) state.staleMin = lo;
      if (hi !== null && hi > state.staleMin) state.staleMax = hi;
      /* ⚠ 这里**故意不写** state.staleSource。
         settings 响应里的 `source` 说的是"**全站默认值**是站点配置还是系统兜底"，
         而报表响应里的 `stale_days_source` 说的是"**本次生效值**来自 query / site / default"。
         两个是不同的问题；曾经在这里写过一行 `state.staleSource = d.source`，
         实测被桩测抓出来：报表明明回 default，settings 的 site 后到把它盖掉，
         界面就把"没人配过"说成"来自站点配置"。**来源只有报表响应一个写者**。 */
      state.settingsLoading = false;
      state.settingsError = null;
      syncStaleControl(state);
      renderStaleHint(state);
    }).catch(function (e) {
      if (state.destroyed) return;
      state.settingsLoading = false;
      state.settingsError = e && e.message ? String(e.message) : "未知错误";
      renderStaleHint(state);
    });
  }

  /* 读后端给的拒绝原因（403/400 的中文 detail），用于"保存被拒绝"时**复述后端的话**。
     为什么不自己写死"只有管理员能改"：
       实测同一个 403 有两种原因 —— 只读角色被权限层拦住（"只读角色不能执行写操作"）、
       非超管改全局配置（"只有管理员能改呆滞阈值"）。写成一句话就会把其中一种说错，
       用户拿着错误的解释去找管理员，问题查不下去。
     信封兼容：本项目错误响应可能是 {code,message,detail}，detail 里带 "detail: " 前缀，剥掉。
     读不到就给空串，由调用方用通用文案兜底，绝不编一个原因。 */
  function readDetailMessage(response) {
    if (!response || typeof response.json !== "function") return Promise.resolve("");
    return Promise.resolve(response.json()).then(function (body) {
      var d = body && (body.detail || body.message);
      var s = d === null || d === undefined ? "" : String(d).trim();
      return s.replace(/^detail:\s*/i, "");
    }).catch(function () {
      return "";
    });
  }

  /* 保存全站默认值。
     流程：本地校验 → PUT → (200) 记下新默认值 + 清掉 URL 覆盖值 + 就地重载报表。
     为什么成功后要**清掉覆盖值再重载**：如果地址栏还留着 ?stale_days=90，
     重载出来的还是 90，用户会以为"保存的 45 没生效"。清掉后请求不带该参数，
     响应里的 stale_days 就是后端真正的默认值 —— 这是保存是否生效的自证。 */
  function saveStale(state) {
    if (state.staleLocked || state.staleSaving) return;
    if (state.code !== "warehouse") return; /* 生产报表没有这个口径，不发请求 */
    var input = el(state, "rptStaleInput");
    var check = validateStaleInput(input ? input.value : "");
    if (!check.ok) {
      state.staleInvalid = check.reason;
      state.saveMsg = null;
      syncStaleControl(state);
      renderStaleHint(state);
      /* 焦点送回输入框并全选：用户能直接重打，不用先找光标 */
      try {
        if (input) { input.focus(); if (input.select) input.select(); }
      } catch (e) { /* 忽略 */ }
      return;
    }
    state.staleInvalid = null;
    var csrf = csrfToken();
    if (!csrf) {
      /* 没 token 就发 PUT 必然 403，先把原因说清楚，别让用户以为"权限不够" */
      state.saveMsg = {
        tone: "warn",
        text: "保存没有发出去：读取 CSRF 令牌失败（登录状态可能已失效），请刷新页面后重试。",
      };
      renderStaleHint(state);
      return;
    }
    state.staleSaving = true;
    state.saveMsg = null;
    syncStaleControl(state);
    renderStaleHint(state);

    var pending;
    try {
      pending = state.fetcher(SETTINGS_URL, {
        method: "PUT",
        headers: {
          "Accept": "application/json",
          "Content-Type": "application/json",
          "X-CSRFToken": csrf,
        },
        credentials: "same-origin",
        body: JSON.stringify({ stale_days: check.value }),
      });
    } catch (e) {
      state.staleSaving = false;
      state.saveMsg = {
        tone: "warn",
        text: "保存失败：" + (e && e.message ? e.message : "请求没有发出去") + "（全站默认值未变）。",
      };
      syncStaleControl(state);
      renderStaleHint(state);
      return;
    }

    Promise.resolve(pending).then(function (response) {
      var status = response && response.status !== null && response.status !== undefined
        ? response.status
        : 0;
      if (status === 403) {
        /* 权限不足：不是"再试一次"能解决的。锁住控件 + 给出可行的替代路径，
           绝不显示"已保存"。原因用后端原话（见 readDetailMessage 的说明）。 */
        return readDetailMessage(response).then(function (reason) {
          state.staleSaving = false;
          state.staleLocked = true;
          state.staleLockReason = reason || "";
          state.saveMsg = null;
          syncStaleControl(state);
          renderStaleHint(state);
          return null;
        });
      }
      if (!response || response.ok !== true) {
        return readError(response).then(function (message) {
          throw new Error(message);
        });
      }
      return true;
    }).then(function (ok) {
      if (state.destroyed || ok !== true) return;
      state.staleSaving = false;
      state.staleSaved = check.value;
      state.staleDirty = false;
      state.staleInvalid = null;
      /* 清掉覆盖值：保存后应当以"新的全站默认值"为准（理由见函数头） */
      state.staleOverride = null;
      state.saveMsg = {
        tone: "ok",
        text: "已保存，呆滞阈值改为 " + check.value + " 天。这是全站默认值（影响所有人）；" +
          "临时对比可用 URL 参数覆盖：?stale_days=" + check.value + "。",
      };
      syncStaleControl(state);
      writeUrl(state);
      renderStaleHint(state);
      /* 就地重载报表数据（不整页刷新）：KPI「呆滞物料数」与明细表都要按新阈值重算。
         请求不带 stale_days，让后端用刚保存的默认值。 */
      load(state);
    }).catch(function (e) {
      if (state.destroyed) return;
      state.staleSaving = false;
      state.saveMsg = {
        tone: "warn",
        text: "保存失败：" + (e && e.message ? String(e.message) : "未知错误") + "（全站默认值未变）。",
      };
      syncStaleControl(state);
      renderStaleHint(state);
    });
  }

  /* ==================================================================
     页头 / warnings
     ================================================================== */

  function periodText(report, fallbackDays) {
    var p = report && report.period && typeof report.period === "object" ? report.period : {};
    var days = p.days === null || p.days === undefined ? fallbackDays : p.days;
    var start = p.start === null || p.start === undefined ? "" : String(p.start);
    var end = p.end === null || p.end === undefined ? "" : String(p.end);
    if (start && end) return start + " ~ " + end + "（" + days + " 天）";
    if (start || end) return (start || "?") + " ~ " + (end || "?");
    return days ? "近 " + days + " 天" : "—";
  }

  function scopeText(scope) {
    if (!scope || typeof scope !== "object") return "—";
    if (scope.all === true) return "全部车间（未受限）";
    var labels = Array.isArray(scope.labels) ? scope.labels.filter(function (x) {
      return x !== null && x !== undefined && x !== "";
    }) : [];
    if (labels.length) return labels.join(" / ");
    var workshops = Array.isArray(scope.workshops) ? scope.workshops.filter(function (x) {
      return x !== null && x !== undefined && x !== "";
    }) : [];
    if (workshops.length) return workshops.join(" / ");
    return "受限范围（接口未标注）";
  }

  function renderDefinitions(state, definitions) {
    var box = el(state, "rptDefsBox");
    var list = el(state, "rptDefs");
    if (!box || !list) return;
    var defs = Array.isArray(definitions) ? definitions.filter(function (d) {
      return d && typeof d === "object";
    }) : [];
    clear(list);
    if (!defs.length) {
      /* 没有页面级口径就收起，不摆空壳；每张 KPI 卡里仍有自己的「口径」入口 */
      box.hidden = true;
      return;
    }
    box.hidden = false;
    defs.forEach(function (d) {
      var item = node("li", "rpt-def-item");
      var label = d.label === null || d.label === undefined
        ? (d.key === null || d.key === undefined ? "" : String(d.key))
        : String(d.label);
      var unit = d.unit === null || d.unit === undefined ? "" : String(d.unit);
      var formula = d.formula === null || d.formula === undefined
        ? "接口未下发公式"
        : String(d.formula);
      item.appendChild(text("b", "", label + (unit ? "（" + unit + "）" : "")));
      item.appendChild(text("span", "", "：" + formula));
      list.appendChild(item);
    });
  }

  function renderHeader(state, report) {
    setText(state, "rptTitle", report.title === null || report.title === undefined || report.title === ""
      ? "报表"
      : report.title);
    setText(state, "rptSubtitle", report.subtitle === null || report.subtitle === undefined
      ? ""
      : report.subtitle);
    setText(state, "rptPeriod", periodText(report, state.days));
    setText(state, "rptGenerated", fmtDateTime(report.generated_at));
    var generated = el(state, "rptGenerated");
    if (generated && report.generated_at !== null && report.generated_at !== undefined &&
        report.generated_at !== "") {
      generated.setAttribute("title", String(report.generated_at));
    }
    setText(state, "rptScope", scopeText(report.scope));
    renderDefinitions(state, report.definitions);
    /* 独立页才改浏览器标题；SPA 内嵌时标题属于外壳，不许本组件抢 */
    if (state.standalone && typeof document.title !== "undefined") {
      document.title = (report.title ? String(report.title) : "报表") + " · MES";
    }
  }

  function renderWarnings(state, warnings) {
    var box = el(state, "rptWarnings");
    if (!box) return;
    clear(box);
    var list = Array.isArray(warnings) ? warnings.filter(function (w) {
      return w && typeof w === "object";
    }) : [];
    if (!list.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    list.forEach(function (w) {
      var severity = w.severity === null || w.severity === undefined
        ? "info"
        : String(w.severity);
      var item = node("div", "rpt-warn");
      item.setAttribute("data-severity", severity);
      item.appendChild(icon(severity === "warn" ? "warning" : (severity === "err" ? "error" : "info")));
      item.appendChild(text("p", "rpt-warn-text",
        w.message === null || w.message === undefined ? "" : String(w.message)));
      box.appendChild(item);
    });
  }

  /* ==================================================================
     KPI 卡
     ================================================================== */

  function statusChip(status, hint) {
    var label = status === "unknown"
      ? "不可算"
      : (status === "empty" ? "无数据" : status);
    var chip = text("span", "rpt-chip", label);
    chip.setAttribute("data-tone", status === "unknown" ? "warn" : "mute");
    if (hint) chip.setAttribute("title", hint);
    return chip;
  }

  function renderKpis(state, kpis) {
    var box = el(state, "rptKpis");
    if (!box) return;
    clear(box);
    var list = Array.isArray(kpis) ? kpis.filter(function (k) {
      return k && typeof k === "object";
    }) : [];
    if (!list.length) {
      box.appendChild(emptyBox("assignment", "接口未返回指标",
        "响应里 kpis 为空；这里不显示 0，也不显示上一条报表的旧指标。"));
      return;
    }

    list.forEach(function (k) {
      var status = k.status === null || k.status === undefined ? "ok" : String(k.status);
      var label = k.label === null || k.label === undefined
        ? (k.key === null || k.key === undefined ? "未命名指标" : String(k.key))
        : String(k.label);
      var unit = k.unit === null || k.unit === undefined ? "" : String(k.unit);
      var hint = k.hint === null || k.hint === undefined ? "" : String(k.hint);
      var definition = k.definition === null || k.definition === undefined
        ? ""
        : String(k.definition);

      var card = node("article", "rpt-kpi");
      card.setAttribute("data-status", status);

      var head = node("div", "rpt-kpi-hd");
      head.appendChild(text("h3", "rpt-kpi-label", label));
      if (status !== "ok") head.appendChild(statusChip(status, hint));

      /* 每张卡都要有口径入口（契约 §5）：definition 来自响应，前端不自己写。
         入口是卡片右上角的 "!" 角标（2026-12 用户要求：原来是卡片底部一行"口径"灰字，
         改成右上角角标，口径文本点开是浮层）。继续用 <details>/<summary>：
         不写 JS 也能点开、键盘可达，展开的文本由 CSS 绝对定位成浮层，
         不撑高卡片、不顶动下一行。角标放在 hd 里、紧跟 status chip（有的话）。 */
      var details = node("details", "rpt-kpi-def");
      var defBtn = text("summary", "", "!");
      defBtn.setAttribute("aria-label", "查看口径说明");
      defBtn.setAttribute("title", "查看口径说明");
      details.appendChild(defBtn);
      details.appendChild(text("p", "rpt-kpi-def-text",
        definition || "接口未下发该指标口径（按契约应由后端随响应下发）。"));
      head.appendChild(details);
      card.appendChild(head);

      var valRow = node("div", "rpt-kpi-val");
      var numEl = text("span", "rpt-num", fmt(k.value));
      /* 缩写（万）必须能核到原值：title 给接口原始值，不给人重算的印象 */
      if (k.value !== null && k.value !== undefined && k.value !== "") {
        numEl.setAttribute("title", String(k.value) + (unit ? " " + unit : ""));
      }
      valRow.appendChild(numEl);
      if (unit) valRow.appendChild(text("small", "rpt-kpi-unit", unit));
      card.appendChild(valRow);

      /* status != ok 时 hint 必须可见（契约 §1：hint 给用户可执行的解释） */
      if (status !== "ok" && hint) {
        card.appendChild(text("p", "rpt-kpi-hint", hint));
      }

      /* 口径不再塞进 title：它已经有专属入口（右上角 ! 角标），
         留在 title 里会让鼠标停在角标上时再弹一层原生 tooltip，和浮层打架。 */
      var titleParts = [label];
      if (unit) titleParts.push("单位：" + unit);
      if (hint) titleParts.push("说明：" + hint);
      card.setAttribute("title", titleParts.join("；"));
      box.appendChild(card);
    });
  }

  /* ==================================================================
     区块：trend / bars / table
     ================================================================== */

  function axisKeysOf(block) {
    var keys = [];
    var series = Array.isArray(block.series) ? block.series : [];
    series.forEach(function (s) {
      if (!s || typeof s !== "object") return;
      var key = s.axis === null || s.axis === undefined ? "" : String(s.axis);
      if (keys.indexOf(key) < 0) keys.push(key);
    });
    return keys;
  }

  /* 双轴按 series.axis 分组：**不假设 axis 的取值**（契约只写"双轴按 series.axis"），
     按首次出现顺序分组，组 0 挂左轴、组 1（以及更多组）挂右轴。
     这样后端把 axis 叫 "right" / "y2" / 任何名字都不影响渲染。 */
  function axisIndexFor(block, series) {
    var keys = axisKeysOf(block);
    if (keys.length < 2) return 0;
    var key = series && series.axis !== null && series.axis !== undefined
      ? String(series.axis)
      : "";
    return keys.indexOf(key) <= 0 ? 0 : 1;
  }

  function valueAxis(textColor, lineColor) {
    return {
      type: "value",
      axisLabel: { color: textColor, fontSize: 11 },
      splitLine: { lineStyle: { color: lineColor, type: "dashed" } },
    };
  }

  /* ECharts tooltip 默认按 HTML 渲染：series 名 / 类目都来自接口，
     所以这里必须自己拼并逐个 esc()（契约 §5 的 XSS 要求）。 */
  function tooltipRows(params) {
    var list = Array.isArray(params) ? params : [params];
    if (!list.length) return "";
    var first = list[0] || {};
    var head = first.axisValue === null || first.axisValue === undefined
      ? ""
      : esc(first.axisValue);
    var rows = list.map(function (p) {
      p = p || {};
      /* ECharts 自带的色块标记是库生成的 HTML，只认它以 <span 开头，避免把接口串当 HTML */
      var marker = typeof p.marker === "string" && p.marker.indexOf("<span") === 0 ? p.marker : "";
      return marker + esc(p.seriesName === null || p.seriesName === undefined ? "" : p.seriesName) +
        "：" + esc(fmt(p.value));
    }).join("<br/>");
    return head ? head + "<br/>" + rows : rows;
  }

  function buildTrendOption(block) {
    var textColor = cssVar("--text-2");
    var lineColor = cssVar("--line");
    var palette = chartPalette();
    var series = Array.isArray(block.series) ? block.series.filter(function (s) {
      return s && typeof s === "object";
    }) : [];
    var dual = axisKeysOf(block).length > 1;
    var yAxis = [valueAxis(textColor, lineColor)];
    if (dual) yAxis.push(valueAxis(textColor, lineColor));

    var seriesOptions = series.map(function (s, i) {
      var type = s.type === "line" ? "line" : "bar";
      var color = palette.length ? palette[i % palette.length] : "";
      var option = {
        name: s.name === null || s.name === undefined ? "" : String(s.name),
        type: type,
        data: (Array.isArray(s.data) ? s.data : []).map(numOrNull),
        yAxisIndex: dual ? axisIndexFor(block, s) : 0,
        barMaxWidth: 26,
        barGap: "12%",
      };
      if (color) option.itemStyle = { color: color };
      if (type === "line") {
        option.smooth = false; /* 折线不许平滑：稀疏数据会被画成"趋势在涨" */
        option.symbol = "none";
        if (color) option.lineStyle = { width: 2, color: color };
      }
      return option;
    });

    return {
      /* 报表不是实时页：只有首次/切换时动一下，之后不抖 */
      animation: true,
      animationDuration: 500,
      animationDurationUpdate: 200,
      textStyle: { fontSize: 11 },
      color: palette,
      grid: { left: 8, right: 16, top: 26, bottom: 8, containLabel: true },
      tooltip: { trigger: "axis", formatter: tooltipRows },
      legend: {
        right: 0,
        top: 0,
        itemWidth: 12,
        itemHeight: 8,
        textStyle: { color: textColor, fontSize: 11 },
      },
      xAxis: {
        type: "category",
        data: (Array.isArray(block.x) ? block.x : []).map(function (v) {
          return v === null || v === undefined ? "" : String(v);
        }),
        boundaryGap: true, /* 柱状图必须 true：否则首尾柱被裁一半 */
        axisLine: { lineStyle: { color: lineColor } },
        axisLabel: { color: textColor, fontSize: 11 },
        axisTick: { show: false },
      },
      yAxis: yAxis,
      series: seriesOptions,
    };
  }

  function buildBarsOption(block) {
    var textColor = cssVar("--text-2");
    var lineColor = cssVar("--line");
    var muted = cssVar("--text-3");
    var palette = chartPalette();
    var items = Array.isArray(block.items) ? block.items.filter(function (it) {
      return it && typeof it === "object";
    }) : [];
    var rows = items.map(function (it) {
      return {
        label: it.label === null || it.label === undefined ? "" : String(it.label),
        sub: it.sublabel === null || it.sublabel === undefined ? "" : String(it.sublabel),
        value: numOrNull(it.value),
      };
    });
    /* 横向柱状图：ECharts 的类目轴是从下往上画的，所以这里反转一次，
       让接口给的顺序（契约：top 8 + "其他" 在后）在屏幕上保持"第一项在最上面"。 */
    var reversed = rows.slice().reverse();
    var firstColor = palette.length ? palette[0] : "";
    var series = {
      name: block.title === null || block.title === undefined ? "" : String(block.title),
      type: "bar",
      data: reversed.map(function (r) { return r.value; }),
      barMaxWidth: 18,
      label: {
        show: true,
        position: "right",
        color: muted,
        fontSize: 11,
        formatter: function (p) { return fmt(p.value); },
      },
    };
    if (firstColor) series.itemStyle = { color: firstColor };

    return {
      animation: true,
      animationDuration: 500,
      animationDurationUpdate: 200,
      textStyle: { fontSize: 11 },
      grid: { left: 8, right: 24, top: 8, bottom: 8, containLabel: true },
      tooltip: {
        trigger: "item",
        formatter: function (p) {
          var row = reversed[p && p.dataIndex] || { label: "", sub: "", value: null };
          var lines = [esc(row.label)];
          if (row.sub) lines.push(esc(row.sub));
          lines.push("值：" + esc(fmt(row.value)));
          return lines.join("<br/>");
        },
      },
      xAxis: {
        type: "value",
        axisLabel: { color: textColor, fontSize: 11 },
        splitLine: { lineStyle: { color: lineColor, type: "dashed" } },
      },
      yAxis: {
        type: "category",
        data: reversed.map(function (r) { return r.label; }),
        axisLine: { lineStyle: { color: lineColor } },
        axisLabel: { color: textColor, fontSize: 11 },
        axisTick: { show: false },
      },
      series: [series],
    };
  }

  /* ---------------- ECharts 降级：纯文本表格（契约 §4） ---------------- */

  function tableWrap() {
    var wrap = node("div", "rpt-table-wrap");
    wrap.setAttribute("tabindex", "0");
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", "报表明细，可使用方向键横向滚动");
    return wrap;
  }

  function fallbackTable(body, note, columns, rows) {
    if (note) body.appendChild(text("p", "rpt-fallback-note", note));
    var wrap = tableWrap();
    var table = node("table", "rpt-table rpt-table-sm");
    var thead = node("thead");
    var headRow = node("tr");
    columns.forEach(function (col) {
      var th = text("th", "", col.label);
      th.setAttribute("data-align", col.align === "right" ? "right" : "left");
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    table.appendChild(thead);
    var tbody = node("tbody");
    rows.forEach(function (cells) {
      var tr = node("tr");
      cells.forEach(function (cell, i) {
        var td = text("td", "", cell.text);
        td.setAttribute("data-align",
          columns[i] && columns[i].align === "right" ? "right" : "left");
        if (cell.title) td.setAttribute("title", cell.title);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    body.appendChild(wrap);
  }

  function renderTrendFallback(block, body, note) {
    var series = Array.isArray(block.series) ? block.series.filter(function (s) {
      return s && typeof s === "object";
    }) : [];
    var x = Array.isArray(block.x) ? block.x : [];
    var columns = [{ label: "日期 / 类目", align: "left" }].concat(series.map(function (s) {
      return {
        label: s.name === null || s.name === undefined ? "—" : String(s.name),
        align: "right",
      };
    }));
    var rows = x.map(function (xv, i) {
      var cells = [{ text: fmt(xv), title: xv === null || xv === undefined ? "" : String(xv) }];
      series.forEach(function (s) {
        var data = Array.isArray(s.data) ? s.data : [];
        var raw = data[i];
        cells.push({
          text: fmt(raw),
          title: raw === null || raw === undefined ? "" : String(raw),
        });
      });
      return cells;
    });
    fallbackTable(body,
      note || "图表库未加载，以下为同一份响应的数据表（契约 §4 的降级路径，不是另一份数据）。",
      columns, rows);
  }

  function renderBarsFallback(block, body, note) {
    var items = Array.isArray(block.items) ? block.items.filter(function (it) {
      return it && typeof it === "object";
    }) : [];
    var hasSub = items.some(function (it) {
      return it.sublabel !== null && it.sublabel !== undefined && it.sublabel !== "";
    });
    var columns = [{ label: "名称", align: "left" }];
    if (hasSub) columns.push({ label: "编码 / 子标签", align: "left" });
    columns.push({ label: "值", align: "right" });
    var rows = items.map(function (it) {
      var cells = [{ text: fmt(it.label), title: it.label === null || it.label === undefined ? "" : String(it.label) }];
      if (hasSub) {
        cells.push({
          text: fmt(it.sublabel),
          title: it.sublabel === null || it.sublabel === undefined ? "" : String(it.sublabel),
        });
      }
      cells.push({
        text: fmt(it.value),
        title: it.value === null || it.value === undefined ? "" : String(it.value),
      });
      return cells;
    });
    fallbackTable(body,
      note || "图表库未加载，以下为同一份响应的数据表（契约 §4 的降级路径，不是另一份数据）。",
      columns, rows);
  }

  /* ---------------- table 区块 ---------------- */

  function buildTable(block, body) {
    var columns = Array.isArray(block.columns) ? block.columns.filter(function (c) {
      return c && typeof c === "object";
    }) : [];
    var rows = Array.isArray(block.rows) ? block.rows.filter(function (r) {
      return r && typeof r === "object";
    }) : [];
    var definition = block.definition === null || block.definition === undefined
      ? ""
      : String(block.definition);

    if (!columns.length && rows.length) {
      /* 契约要求 columns 随响应下发；确实缺失时按行内键兜底，只为不白屏，
         不推导列的业务含义（label 直接用键名）。 */
      columns = Object.keys(rows[0]).map(function (key) {
        return { key: key, label: key, align: "left" };
      });
    }
    if (!columns.length) {
      body.appendChild(emptyBox("table_chart", "接口未返回表格列",
        "响应里 columns 为空；不拿猜测的列名顶替（契约要求列定义随响应下发）。"));
      return;
    }
    if (!rows.length) {
      body.appendChild(emptyBox("inbox", "本次窗口没有符合条件的数据",
        definition ? "口径：" + definition : ""));
      return;
    }

    var wrap = tableWrap();
    var table = node("table", "rpt-table");
    var thead = node("thead");
    var headRow = node("tr");
    columns.forEach(function (col) {
      var th = text("th", "", col.label === null || col.label === undefined
        ? (col.key === null || col.key === undefined ? "—" : String(col.key))
        : String(col.label));
      th.setAttribute("data-align", col.align === "right" ? "right" : "left");
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    table.appendChild(thead);

    var tbody = node("tbody");
    rows.forEach(function (row) {
      var tr = node("tr");
      columns.forEach(function (col) {
        var raw = col.key !== null && col.key !== undefined &&
          Object.prototype.hasOwnProperty.call(row, col.key) ? row[col.key] : null;
        var td = text("td", "", fmt(raw));
        td.setAttribute("data-align", col.align === "right" ? "right" : "left");
        if (raw !== null && raw !== undefined) td.setAttribute("title", String(raw));
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    body.appendChild(wrap);
  }

  function buildBlock(state, block) {
    var kind = block.kind === null || block.kind === undefined ? "" : String(block.kind);
    var section = node("section", "rpt-block");
    section.setAttribute("data-kind", kind);

    var head = node("div", "rpt-block-hd");
    head.appendChild(text("h3", "rpt-block-title",
      block.title === null || block.title === undefined || block.title === ""
        ? "未命名区块"
        : String(block.title)));
    if (block.unit) head.appendChild(text("span", "rpt-block-unit", String(block.unit)));
    section.appendChild(head);

    var body = node("div", "rpt-block-body");
    section.appendChild(body);

    var definition = block.definition === null || block.definition === undefined
      ? ""
      : String(block.definition);

    if (kind === "trend") {
      var trendHasData = Array.isArray(block.x) && block.x.length &&
        Array.isArray(block.series) && block.series.length;
      var trendHasNumbers = trendHasData && block.series.some(function (s) {
        return s && typeof s === "object" && anyNumber(s.data);
      });
      if (!trendHasData) {
        body.appendChild(emptyBox("bar_chart", "本窗口没有可画的数据",
          definition ? "口径：" + definition : "接口未返回 x / series。"));
      } else if (!trendHasNumbers) {
        /* 全 null（不可算）时不画空图：没有柱子、没有刻度的图会被读成"渲染坏了" */
        renderTrendFallback(block, body,
          "本块数值均为 null（不可算 / 无数据），不画图；下表为同一份响应的数据。");
      } else if (hasEcharts()) {
        var trendEl = node("div", "rpt-chart");
        body.appendChild(trendEl);
        state.charts.push({ kind: "trend", block: block, el: trendEl, body: body, chart: null });
      } else {
        renderTrendFallback(block, body);
      }
    } else if (kind === "bars") {
      var barsHasData = Array.isArray(block.items) && block.items.length;
      var barsHasNumbers = barsHasData && block.items.some(function (it) {
        return it && typeof it === "object" && numOrNull(it.value) !== null;
      });
      if (!barsHasData) {
        body.appendChild(emptyBox("bar_chart", "本窗口没有可画的明细",
          definition ? "口径：" + definition : "接口未返回 items。"));
      } else if (!barsHasNumbers) {
        /* 契约里 ratio 类在混单位时给 null（例如各车间达成率）——
           全 null 时画出来是一张只有类目的空图，改表格并明说原因 */
        renderBarsFallback(block, body,
          "本块数值均为 null（不可算 / 无数据），不画柱状图；下表为同一份响应的数据。");
      } else if (hasEcharts()) {
        var barsEl = node("div", "rpt-chart");
        body.appendChild(barsEl);
        state.charts.push({ kind: "bars", block: block, el: barsEl, body: body, chart: null });
      } else {
        renderBarsFallback(block, body);
      }
    } else if (kind === "table") {
      buildTable(block, body);
    } else {
      body.appendChild(emptyBox("help", "未知区块类型：" + (kind || "（空）"),
        "报表契约只定义 trend / bars / table；本块不渲染，避免前端猜字段含义。"));
    }

    if (definition) section.appendChild(text("p", "rpt-block-def", "口径：" + definition));
    return section;
  }

  function renderBlocks(state, blocks) {
    var box = el(state, "rptBlocks");
    if (!box) return;
    destroyCharts(state);
    clear(box);
    var list = Array.isArray(blocks) ? blocks.filter(function (b) {
      return b && typeof b === "object";
    }) : [];
    if (!list.length) {
      box.appendChild(emptyBox("dashboard_customize", "接口未返回区块",
        "响应里 blocks 为空；这里不拿占位图或旧图冒充。"));
      return;
    }
    list.forEach(function (block) {
      box.appendChild(buildBlock(state, block));
    });
    /* 等浏览器把网格布局结算完再 init，否则量到的是 0 尺寸（画布 0×0） */
    requestFrame(function () {
      state.charts.forEach(function (c) { initChart(state, c); });
    });
  }

  /* ==================================================================
     CSV 导出
     ------------------------------------------------------------------
     导的是**接口按当前筛选条件算出来的同源数据**（区块/指标/数值/单位 四列长表），
     不是"把屏幕上的表格再拼一遍"：前端拼一份、后端拼一份，两份数迟早不一致；
     而且页面只画了 table 区块，KPI 与趋势图的数前端根本拼不出来。
     触发方式：<a download>（空值 → 文件名交给后端 Content-Disposition）。
     为什么不用 fetch+Blob / window.location.href：见文件头「CSV 导出」。
     ================================================================== */

  /* 导出 URL：参数取**上一次成功响应**那一组，不是"现在输入框里的值"。
     差别举例：用户点了 90 天但请求失败（屏幕还停在 30 天那份数据），
     这时导出应该给 30 天 —— 导出与眼睛看到的一致，才谈得上核对。
     stale_days 一律钉住（即使后端自己有默认值）：导出期间同事改了全站默认值，
     不钉住就会出现"屏幕按 30 天判呆滞、文件里按 45 天判"，这是最难向人解释的一类 bug。 */
  function exportUrl(state) {
    var q = state.lastQuery;
    var url = API_BASE + encodeURIComponent(q.code) + "/?days=" + String(q.days);
    if (q.staleDays !== null && q.staleDays !== undefined) {
      url += "&stale_days=" + String(q.staleDays);
    }
    return url + "&format=csv";
  }

  /* 导出按钮的可用条件 + 旁边那行小字，一起在这里算（避免"按钮能点但导不出"）。
     "可用"的判据是**屏幕上的数据与当前选中的报表一致**（lastQuery.code === state.code）：
     切到生产报表后请求失败时，屏上还是仓储那份数据 —— 这时既不能导仓储的（标签写着
     生产，人会以为导出的是生产表），也没生产数据可导，所以只能说"数据未就绪"。
     ## 生产报表为什么留着禁用按钮、而不是整块隐藏
     切到生产报表时按钮突然消失，读起来像"功能坏了 / 没加载出来"；
     留一个禁用按钮 + 旁边一行「生产报表无 CSV 导出」，是"明确告诉你没有"。
     而且触摸屏没有 hover，title 永远不出现，说明必须写成可见文字。 */
  function refreshExportButton(state) {
    var button = el(state, "rptExport");
    var cap = el(state, "rptExportCap");
    var warehouse = state.code === "warehouse";
    var q = state.lastQuery;
    var ready = !!q && q.code === state.code;
    if (button) {
      button.disabled = !warehouse || !ready;
      button.setAttribute("title", !warehouse
        ? "生产报表无 CSV 导出（本页导出按仓储口径实现：区块/指标/数值/单位 四列长表）"
        : (!ready
          ? "报表数据还没到，先不要导出（避免导出空文件或错误内容）"
          : "导出当前筛选条件（days=" + q.days +
            (q.staleDays !== null && q.staleDays !== undefined
              ? "&stale_days=" + q.staleDays
              : "") + "，UTF-8 CSV）"));
    }
    if (cap) {
      cap.textContent = !warehouse
        ? "生产报表无 CSV 导出"
        : (!ready ? "数据未就绪，暂不可导出" : "导出的是当前筛选条件下的数据");
    }
  }

  function downloadCsv(state) {
    var q = state.lastQuery;
    if (state.code !== "warehouse" || !q || q.code !== state.code) {
      showToast(state, state.code !== "warehouse"
        ? "生产报表无 CSV 导出。"
        : "报表数据还没加载完（或刚切过报表还没取到），先等一下再导出。", "warn");
      return;
    }
    var link = document.createElement("a");
    link.href = exportUrl(state);
    /* download="" 空值 = 文件名交给后端 Content-Disposition
       （后端给 report-<code>-<start>_<end>.csv）；写死一个值就会盖掉后端命名，
       两边名字不一致，用户按名字找文件时会怀疑导错了。 */
    link.setAttribute("download", "");
    link.rel = "noopener";
    try {
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
    } catch (e) {
      showToast(state, "导出没有发起：" + (e && e.message ? e.message : "未知错误"), "warn");
      return;
    }
    /* 把真正发出去的条件写在屏上：用户能自己核对"这份文件是不是我这一屏"。 */
    showToast(state, "已发起导出：days=" + q.days +
      (q.staleDays !== null && q.staleDays !== undefined ? "，stale_days=" + q.staleDays : "") +
      "（UTF-8 CSV）", "ok");
  }

  /* 操作区短提示：3 秒自动收，不弹全局弹窗（报表是"看完就走"的页面，弹窗会打断阅读）。
     tone 用来区分"成功"与"失败"：导出发起成功用 ok，权限/非法值用 warn。
     颜色全部由 CSS 的 data-tone 规则决定，这里不写任何色值。 */
  function showToast(state, message, tone) {
    var toast = el(state, "rptToast");
    if (!toast) return;
    toast.textContent = message;
    toast.setAttribute("data-tone", tone || "info");
    toast.hidden = false;
    if (state.toastTimer) {
      try { window.clearTimeout(state.toastTimer); } catch (e) { /* 忽略 */ }
    }
    state.toastTimer = window.setTimeout(function () {
      toast.hidden = true;
      state.toastTimer = null;
    }, 3000);
  }

  /* ==================================================================
     ECharts 生命周期
     ================================================================== */

  function ensureChartObserver(state) {
    if (state.chartRO || !window.ResizeObserver) return;
    try {
      state.chartRO = new window.ResizeObserver(function () {
        state.charts.forEach(function (c) {
          if (!c.chart) return;
          try { c.chart.resize(); } catch (e) { /* 图表已 dispose 时忽略 */ }
        });
      });
    } catch (e) {
      state.chartRO = null;
    }
  }

  function initChart(state, c) {
    if (state.destroyed) return;
    if (!c || c.chart || !c.el || c.el.isConnected === false) return;
    if (!c.el.clientWidth || !c.el.clientHeight) {
      if (!c.__retry) {
        c.__retry = true;
        requestFrame(function () {
          c.__retry = false;
          initChart(state, c);
        });
      }
      return;
    }
    try {
      c.chart = window.echarts.init(c.el, null, { renderer: "canvas" });
      c.chart.setOption(
        c.kind === "trend" ? buildTrendOption(c.block) : buildBarsOption(c.block),
        { notMerge: true }
      );
      ensureChartObserver(state);
      if (state.chartRO) state.chartRO.observe(c.el);
      /* SPA 里内容区宽度可能在 init 之后才结算完（侧栏折叠/视图切换动画），
         ECharts 不会自己 resize —— 主动再量一次。独立页同样无害。 */
      requestFrame(function () {
        if (!c.chart) return;
        try { c.chart.resize(); } catch (e) { /* 已 dispose 时忽略 */ }
      });
    } catch (e) {
      /* 图表库存在但初始化失败：降级成文本表格，不能留一块空白（契约 §4） */
      c.chart = null;
      if (c.el.parentNode) c.el.parentNode.removeChild(c.el);
      if (c.kind === "trend") renderTrendFallback(c.block, c.body);
      else renderBarsFallback(c.block, c.body);
    }
  }

  function destroyCharts(state) {
    state.charts.forEach(function (c) {
      if (!c.chart) return;
      try { c.chart.dispose(); } catch (e) { /* 忽略 */ }
      c.chart = null;
    });
    state.charts = [];
    if (state.chartRO) {
      try { state.chartRO.disconnect(); } catch (e) { /* 忽略 */ }
      state.chartRO = null;
    }
  }

  /* 主题切换：只 setOption 视觉项，不重建 DOM、不重新取数。
     色值每次现取（cssVar）—— 缓存等于在 JS 里存第二份色板。 */
  function trendThemePatch(block) {
    var textColor = cssVar("--text-2");
    var lineColor = cssVar("--line");
    var palette = chartPalette();
    var axisKeys = axisKeysOf(block);
    var axisCount = Math.min(2, axisKeys.length || 1);
    var yAxis = [];
    for (var i = 0; i < axisCount; i++) {
      yAxis.push({
        axisLabel: { color: textColor },
        splitLine: { lineStyle: { color: lineColor, type: "dashed" } },
      });
    }
    var series = Array.isArray(block.series) ? block.series.filter(function (s) {
      return s && typeof s === "object";
    }) : [];
    return {
      color: palette,
      legend: { textStyle: { color: textColor } },
      xAxis: {
        axisLine: { lineStyle: { color: lineColor } },
        axisLabel: { color: textColor },
      },
      yAxis: yAxis,
      series: series.map(function (s, i) {
        var patch = { itemStyle: {} };
        if (palette.length) patch.itemStyle.color = palette[i % palette.length];
        return patch;
      }),
    };
  }

  function barsThemePatch() {
    var textColor = cssVar("--text-2");
    var lineColor = cssVar("--line");
    var muted = cssVar("--text-3");
    var palette = chartPalette();
    var seriesPatch = { itemStyle: {}, label: { color: muted } };
    if (palette.length) seriesPatch.itemStyle.color = palette[0];
    return {
      xAxis: {
        axisLabel: { color: textColor },
        splitLine: { lineStyle: { color: lineColor, type: "dashed" } },
      },
      yAxis: {
        axisLabel: { color: textColor },
        axisLine: { lineStyle: { color: lineColor } },
      },
      series: [seriesPatch],
    };
  }

  function applyChartTheme(state) {
    state.charts.forEach(function (c) {
      if (!c.chart) return;
      try {
        c.chart.setOption(
          c.kind === "trend" ? trendThemePatch(c.block) : barsThemePatch(),
          false
        );
      } catch (e) { /* 图表已 dispose 时忽略 */ }
    });
  }

  /* ==================================================================
     加载 / 失败 / 空态
     ================================================================== */

  function setBusy(state, busy) {
    try { state.root.setAttribute("aria-busy", busy ? "true" : "false"); } catch (e) {}
    var button = el(state, "rptRefresh");
    if (button) button.disabled = !!busy;
  }

  function hideBanner(state) {
    var box = el(state, "rptBanner");
    if (box) box.hidden = true;
  }

  function showBanner(state, message) {
    var box = el(state, "rptBanner");
    var label = el(state, "rptBannerText");
    if (!box) return;
    var stayed = state.lastOkAt
      ? "屏上数据停留在 " + fmtDateTime(state.lastOkAt)
      : "还没有成功加载过";
    box.hidden = false;
    if (label) {
      label.textContent = "数据中断：" + message + "（" + stayed + "；可点「刷新」重试）";
    }
  }

  function readError(response) {
    if (!response) return Promise.resolve("没有收到响应");
    var status = response.status === null || response.status === undefined
      ? 0
      : response.status;
    if (status === 401 || status === 403) {
      return Promise.resolve("登录已失效，请重新登录");
    }
    if (typeof response.json === "function") {
      return Promise.resolve(response.json()).then(function (body) {
        if (body && body.detail) return String(body.detail);
        return "HTTP " + status;
      }).catch(function () {
        return "HTTP " + status;
      });
    }
    return Promise.resolve("HTTP " + status);
  }

  /* 应用一份响应。query = 本次请求真正发出去的条件（{days, staleDays}），
     必须由调用方传进来：不能用"现在 state 里的值"反推 ——
     用户点了 90 天而这次请求失败时，屏上仍是 30 天那份数据，
     导出与"数据中断"提示都要按 30 天说，才对得上眼睛看到的东西。 */
  function applyData(state, data, query) {
    if (state.destroyed) return; /* 实例已 unmount（SPA 切走）：不要把数据画进已摘除的 DOM */
    state.lastData = data;
    state.lastOkAt = new Date();
    state.pendingData = null;
    state.pendingLoad = false;
    try { state.root.setAttribute("data-state", "ready"); } catch (e) {}
    hideBanner(state);
    var report = data && data.report && typeof data.report === "object" ? data.report : {};
    renderHeader(state, report);
    renderWarnings(state, data ? data.warnings : null);
    renderKpis(state, data ? data.kpis : null);
    renderBlocks(state, data ? data.blocks : null);
    applyStaleMeta(state, data, report, query);
    refreshExportButton(state);
  }

  /* 从响应里取"本次到底按几天判呆滞、这个值是谁定的"，并决定界面怎么讲这件事。
     数据来源优先级：report.stale_days（v1.2 后端下发）→ meta.stale_days（契约里也叫 meta）
     → 我们发出去的值。三者都取不到就保持 null，让说明行不编数字。
     ## 来源一律读后端下发的 stale_days_source(+_label)，前端不推断
     原来这里有一段"发过覆盖值=query、没发=site"的兜底推断，实测会讲错一句话：
     库里**没有**配置行时后端回落常量 30，source 是 `default`（系统默认），
     前端按"没发=site"会显示成「站点配置」—— 把"没人配过"说成"有人配成了 30"，
     这两种情况对排障是两件事（后端 docstring 专门解释过为什么区分）。
     所以：能读后端就读后端，读不到才兜底，且兜底只敢说"全站默认"这种不指明来源的话。 */
  function applyStaleMeta(state, data, report, query) {
    var meta = data && data.meta && typeof data.meta === "object" ? data.meta : {};
    var eff = normStaleDays(report ? report.stale_days : null);
    if (eff === null) eff = normStaleDays(meta.stale_days);
    if (eff === null) eff = query && query.staleDays !== null && query.staleDays !== undefined
      ? query.staleDays
      : null;
    state.staleEffective = eff;
    var src = (report && report.stale_days_source) || meta.stale_days_source;
    /* 后端给的中文标签（"URL 参数" / "站点配置" / "系统默认"）：直接显示，
       不在前端维护映射表 —— 多一份映射表就多一处会跟后端走偏的地方。 */
    var label = (report && report.stale_days_source_label) || meta.stale_days_source_label;
    if (src === "query" || src === "site" || src === "default") {
      state.staleSource = src;
      state.staleSourceLabel = label === null || label === undefined ? "" : String(label);
    } else {
      /* 后端没给（旧版本 / 字段缺失）：只知道"这次有没有发覆盖值"。
         发过覆盖值 → 它确实来自 query；没发 → **说不了**是 site 还是 default，
         所以留 null（文案走"全站默认"这种不指明来源的说法），不猜。 */
      state.staleSource = query && query.staleDays !== null && query.staleDays !== undefined
        ? "query"
        : null;
      state.staleSourceLabel = "";
    }
    /* 没发覆盖值时，响应里的生效值**就是**后端全站默认值 —— 记下来当输入框初值。
       这条让"GET settings 没通"时页面依然可用，也顺便验证了保存是否生效。 */
    if ((!query || query.staleDays === null || query.staleDays === undefined) && eff !== null) {
      state.staleSaved = eff;
    }
    /* 导出用的条件快照：code 一起记下来 —— 切报表失败时屏上还是上一份数据，
       导出必须按"屏上这份"的参数走，而不是按刚点的那个标签。 */
    state.lastQuery = {
      code: query && query.code ? query.code : state.code,
      days: query && query.days !== undefined ? query.days : state.days,
      staleDays: eff !== null ? eff : (query ? query.staleDays : null),
    };
    syncStaleControl(state);
    renderStaleHint(state);
  }

  function renderEmptyFailure(state, message) {
    var kpisBox = el(state, "rptKpis");
    if (kpisBox) {
      clear(kpisBox);
      kpisBox.appendChild(emptyBox("cloud_off", "指标暂时取不到",
        "原因：" + message + "。报表不白屏、也不拿 0 冒充数据；恢复后点「刷新」重试。"));
    }
    var blocksBox = el(state, "rptBlocks");
    if (blocksBox) {
      clear(blocksBox);
      blocksBox.appendChild(emptyBox("cloud_off", "区块暂时取不到",
        "原因：" + message + "。区块与指标来自同一个响应，接口恢复后一起出现。"));
    }
    setText(state, "rptPeriod", "—");
    setText(state, "rptGenerated", "—");
    setText(state, "rptScope", "—");
    var defsBox = el(state, "rptDefsBox");
    if (defsBox) defsBox.hidden = true;
    refreshExportButton(state);
  }

  function onError(state, error) {
    var message = error && error.message ? String(error.message) : "未知错误";
    try {
      state.root.setAttribute("data-state", state.lastData ? "stale" : "empty");
    } catch (e) {}
    showBanner(state, message);
    /* 有旧数据就一个字都不动（保留上次成功数据）；没有才显示空态 */
    if (!state.lastData) renderEmptyFailure(state, message);
  }

  function finishError(state, seq, error) {
    if (state.destroyed) return;
    if (seq !== state.seq) return;
    state.loading = false;
    setBusy(state, false);
    onError(state, error);
  }

  function load(state) {
    if (state.destroyed) return;
    if (!state.fetcher) {
      onError(state, new Error("当前浏览器不支持 fetch"));
      return;
    }
    /* 页面不可见时取数没有意义：挂起，等 visibilitychange 回到可见再取（不轮询） */
    if (document.hidden) {
      state.pendingLoad = true;
      return;
    }
    state.pendingLoad = false;
    var seq = ++state.seq;
    state.loading = true;
    setBusy(state, true);

    var url = API_BASE + encodeURIComponent(state.code) + "/?days=" + String(state.days);
    /* 呆滞阈值只属于仓储报表（生产报表没有这个口径，不发参数）。
       ## 只在**有覆盖值**时才发 stale_days
       没有覆盖值就一个参数都不发，让后端用它自己的全站默认值。这样：
         · 响应里的 report.stale_days 就是真正的全站默认值 → 输入框显示的是真值；
         · "保存 45 天后就地重载"能靠响应里的数字变过来**自证**保存生效，
           而不是被前端一路钉着 45 自己证明自己。
       这正是"前端不解释业务口径"的落地：默认值属于后端，前端只透传覆盖值。 */
    var query = { code: state.code, days: state.days, staleDays: null };
    if (state.code === "warehouse" && state.staleOverride !== null &&
        state.staleOverride !== undefined) {
      query.staleDays = state.staleOverride;
      url += "&stale_days=" + String(state.staleOverride);
    }
    var pending;
    try {
      pending = state.fetcher(url, {
        headers: { "Accept": "application/json" },
        credentials: "same-origin",
      });
    } catch (e) {
      finishError(state, seq, e);
      return;
    }

    Promise.resolve(pending).then(function (response) {
      if (!response || response.ok !== true) {
        return readError(response).then(function (message) {
          throw new Error(message);
        });
      }
      if (typeof response.json !== "function") throw new Error("响应无法解析为 JSON");
      return response.json();
    }).then(function (data) {
      if (state.destroyed) return;
      if (seq !== state.seq) return; /* 切报表/窗口后回来的旧响应直接丢掉 */
      state.loading = false;
      setBusy(state, false);
      if (!data || typeof data !== "object") throw new Error("响应不是 JSON 对象");
      if (document.hidden) {
        /* 隐藏时不渲染（ECharts init 会量到 0×0）；先挂起，回到可见再画。
           查询条件一起挂起：回到可见时渲染的是"这份数据 + 它对应的参数"。 */
        state.pendingData = { data: data, query: query };
        return;
      }
      applyData(state, data, query);
    }).catch(function (e) {
      finishError(state, seq, e);
    });
  }

  /* ==================================================================
     打印：展开所有 <details>（口径必须印在纸上）
     ------------------------------------------------------------------
     为什么用 JS 而不是纯 CSS：Chrome 128+ 把折叠内容藏进 `::details-content`
     的 content-visibility 里，`details:not([open]) > * { display:block }`
     覆盖不到 —— 实测"等效渲染"里页面口径与每张卡的口径仍然不见。
     beforeprint 是标准事件，浏览器打印 / 另存为 PDF 都会触发；
     afterprint 只还原**我们自动展开的那些**，用户自己点开的保持展开。
     ================================================================== */

  function setDetailsExpanded(state, expanded) {
    var list = state.root.querySelectorAll("details");
    for (var i = 0; i < list.length; i++) {
      var details = list[i];
      if (!details || typeof details.hasAttribute !== "function") continue;
      if (expanded) {
        if (!details.hasAttribute("open")) {
          details.setAttribute("open", "");
          details.__rptAutoOpen = true;
        }
      } else if (details.__rptAutoOpen) {
        details.removeAttribute("open");
        details.__rptAutoOpen = false;
      }
    }
  }

  /* ==================================================================
     主题监听
     ================================================================== */

  function watchTheme(state) {
    if (typeof window.MutationObserver !== "function") return;
    try {
      state.observer = new window.MutationObserver(function () {
        if (document.hidden) return;
        applyChartTheme(state);
      });
      state.observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["class", "data-theme"],
      });
    } catch (e) {
      state.observer = null;
    }
  }

  /* ==================================================================
     mount / 自动初始化
     ================================================================== */

  function resolveRoot(root) {
    if (!root) {
      return document.getElementById ? document.getElementById("reportPage") : null;
    }
    if (typeof root === "string") {
      return document.querySelector ? document.querySelector(root) : null;
    }
    return root && typeof root.querySelector === "function" ? root : null;
  }

  function listen(state, target, eventName, handler) {
    if (!target || typeof target.addEventListener !== "function") return;
    target.addEventListener(eventName, handler);
    state.handlers.push([target, eventName, handler]);
  }

  function bindControls(state) {
    state.codeBtns.forEach(function (button) {
      listen(state, button, "click", function () {
        var code = normCode(button.getAttribute("data-rpt-code"));
        if (!code || code === state.code) return;
        state.code = code;
        syncControls(state);
        syncStaleControl(state);  /* 生产报表收起呆滞阈值设置块 */
        renderStaleHint(state);   /* 说明行也要跟着改口（"只适用于仓储报表"） */
        refreshExportButton(state); /* 生产报表：按钮转禁用 + 小字改成"无 CSV 导出" */
        writeUrl(state);          /* 内嵌时 writeUrl 直接 return，不碰 SPA 路由 */
        load(state);
      });
    });
    state.daysBtns.forEach(function (button) {
      listen(state, button, "click", function () {
        var days = normDays(button.getAttribute("data-rpt-days"));
        if (!days || days === state.days) return;
        state.days = days;
        syncControls(state);
        writeUrl(state);
        load(state);
      });
    });
    /* 呆滞阈值输入框：只做**本地校验**，不即时生效。
       为什么不边输入边发请求：它是全站默认值，写一下影响所有人；
       变成"每次按键都改全站配置"是最糟的一种交互（打 "45" 的过程中会先写 4）。
       这里只把非法状态标出来（边框 + 说明行），真正的写入由「保存」按钮触发。 */
    listen(state, el(state, "rptStaleInput"), "input", function (event) {
      var target = event && event.target ? event.target : el(state, "rptStaleInput");
      state.staleDirty = true;
      state.saveMsg = null; /* 用户又改了，上一条"已保存 45 天"就不再是当前事实 */
      var check = validateStaleInput(target ? target.value : "");
      state.staleInvalid = check.ok ? null : check.reason;
      syncStaleControl(state); /* aria-invalid / 边框色 */
      renderStaleHint(state);
    });
    /* 聚焦即全选：手指点进来就是为了填个新值，不全选的话"30"会变成"3045"
       （实测最容易被当成"输入框坏了"）。
       用 focus 而不是 click：click 在已聚焦时会把光标重新放到点的位置，
       连点两次就失去全选效果；鼠标用户点第二下仍然能正常定位光标（浏览器原生行为）。 */
    listen(state, el(state, "rptStaleInput"), "focus", function (event) {
      var target = event && event.target ? event.target : el(state, "rptStaleInput");
      if (!target) return;
      try { if (target.select) target.select(); } catch (e) { /* 忽略 */ }
    });
    /* 回车 = 保存（表单习惯）。这不是 <form>，所以手动接 keydown：
       输入框里回车没反应会让人以为"这控件不能提交"。 */
    listen(state, el(state, "rptStaleInput"), "keydown", function (event) {
      if (!event || event.key !== "Enter") return;
      event.preventDefault();
      saveStale(state);
    });
    /* 四个步进按钮 −5 / −1 / +1 / +5：只改输入框里的数字，**不发 PUT**
       （全站默认值必须一次明确的保存动作；理由见 stepStale 与模板注释）。
       用 <button> 是为了键盘可达，所以这里不需要再补 keydown —— Enter/Space 原生触发 click。 */
    [["rptStaleDec5", -5], ["rptStaleDec1", -1],
     ["rptStaleInc1", 1], ["rptStaleInc5", 5]].forEach(function (pair) {
      listen(state, el(state, pair[0]), "click", function () {
        stepStale(state, pair[1]);
      });
    });
    listen(state, el(state, "rptStaleSave"), "click", function () {
      saveStale(state);
    });
    listen(state, el(state, "rptRefresh"), "click", function () {
      load(state);
    });
    listen(state, el(state, "rptExport"), "click", function () {
      downloadCsv(state);
    });
    listen(state, el(state, "rptPrint"), "click", function () {
      try {
        if (typeof window.print === "function") window.print();
      } catch (e) { /* 浏览器拒绝打印时忽略 */ }
    });
  }

  function mount(root, opts) {
    opts = opts || {};
    root = resolveRoot(root);
    if (!root) return null; /* 没有报表节点：SPA 里由 app.js 显式 mount，不报错 */
    if (root.__mesReport) return root.__mesReport; /* 幂等：重复 mount 不重复绑事件 */

    /* 若上一个实例还活着（SPA 直接换视图、忘了 unmount），先收掉它：
       否则旧实例的窗口/文档监听和 ResizeObserver 会一直挂着，越切越慢。 */
    if (activeInstance) {
      try { activeInstance.destroy(); } catch (e) { /* 忽略 */ }
    }

    /* standalone 只有两种：独立页外壳显式传 true；SPA 显式传 false。
       缺省按独立页处理（历史行为），但 SPA 侧永远传 false，不靠猜。 */
    var standalone = opts.standalone !== false;

    var state = {
      root: root,
      code: "",
      days: 0,
      /* 呆滞阈值相关状态（含义见「呆滞阈值」那一节的表格）。
         初值全按"还不知道"处理：null 而不是 30 ——
         先把 30 写进来再被真值覆盖，中间那一瞬就是在屏幕上撒谎。 */
      staleOverride: null,  /* 本次请求的覆盖值（URL/opts）；null = 用全站默认值 */
      staleSaved: null,     /* 全站默认值（GET settings / 响应推断）；null = 未知 */
      staleEffective: null, /* 上次响应里真正生效的值 */
      staleSource: null,    /* query | site | default（后端下发，前端不推断） */
      staleSourceLabel: "", /* 后端给的中文来源："URL 参数" / "站点配置" / "系统默认" */
      staleMin: STALE_MIN,
      staleMax: STALE_MAX,
      staleDirty: false,    /* 用户动过输入框（动过就不许被刷新覆盖） */
      staleInvalid: null,   /* 本地校验失败原因：empty | nan | range */
      staleLocked: false,   /* PUT 403 过 → 锁住控件，只给"用 URL 参数"这条替代路 */
      staleLockReason: "",  /* 403 时后端给的原因原话（复述用，不自己编） */
      staleSaving: false,
      saveMsg: null,        /* {tone,text}：保存结果文案 */
      settingsLoading: false,
      settingsError: null,
      /* 导出用的条件快照（上一次**成功响应**的 days/stale_days）。
         null = 还没有数据 → 导出按钮必须禁用，不允许导空文件。 */
      lastQuery: null,
      codeBtns: [],
      daysBtns: [],
      handlers: [],
      charts: [],
      chartRO: null,
      seq: 0,
      loading: false,
      lastData: null,
      lastOkAt: null,
      pendingData: null,
      pendingLoad: false,
      observer: null,
      toastTimer: null,
      destroyed: false,
      standalone: standalone,
      embedded: !standalone,
      fetcher: typeof opts.fetcher === "function"
        ? opts.fetcher
        : (typeof window.fetch === "function"
          ? function (url, init) { return window.fetch(url, init); }
          : null),
    };

    var initial = initialSelection(root, opts, standalone);
    state.code = initial.code;
    state.days = initial.days;
    state.staleOverride = initial.staleOverride;

    /* 内嵌标记：CSS 用 #reportPage.is-embedded 去掉 standalone 的 min-height/大 padding，
       body 上的 rpt-embedded 给外壳（base.html）一个可挂打印/布局钩子的类。
       destroy() 里成对移除，避免 SPA 切走后污染别的视图。 */
    if (state.embedded) {
      try { root.classList.add("is-embedded"); } catch (e) { /* 忽略 */ }
      try { document.body.classList.add("rpt-embedded"); } catch (e) { /* 忽略 */ }
    }

    state.codeBtns = toArray(root.querySelectorAll("[data-rpt-code]"));
    state.daysBtns = toArray(root.querySelectorAll("[data-rpt-days]"));
    bindControls(state);
    syncControls(state);
    syncStaleControl(state);
    /* 保存按钮：模板里是 disabled（无 JS 兜底）。脚本起来了才有保存逻辑，
       这里把它打开；403 会在 saveStale 里再关回去。这一行不能省 ——
       省了就是"页面能看、保存永远点不动"，而用户不会知道是脚本没跑完还是权限问题。 */
    var saveBtn = el(state, "rptStaleSave");
    if (saveBtn) saveBtn.disabled = state.staleLocked;
    renderStaleHint(state);     /* 说明行先给出静态可读文案，再被设置/响应更新 */
    writeUrl(state); /* 独立页：把回落后的默认值写进地址栏；内嵌：writeUrl 内部直接 return */
    refreshExportButton(state); /* 首屏数据到之前导出是禁用的 */
    watchTheme(state);
    /* 全站默认值（呆滞阈值）单独取一次：它不在报表响应里，
       但输入框初值必须是"当前全站默认值"，不能拿 30 冒充（30 只是契约默认）。 */
    loadSettings(state);

    /* 打印时展开口径（见 setDetailsExpanded 的说明），打印结束还原。
       body 上的 rpt-printing 是给外壳用的：SPA 的 base.html 打印规则靠它
       隐藏侧栏/顶栏/页脚（由 Lead 在 base.html 里加），报表这边只负责挂/摘类。 */
    listen(state, window, "beforeprint", function () {
      setDetailsExpanded(state, true);
      try { document.body.classList.add("rpt-printing"); } catch (e) { /* 忽略 */ }
    });
    listen(state, window, "afterprint", function () {
      setDetailsExpanded(state, false);
      try { document.body.classList.remove("rpt-printing"); } catch (e) { /* 忽略 */ }
    });

    /* 不可见时回来的数据要补画；不可见期间点过刷新/切过报表则回到可见补取一次
       （事件驱动，仍无轮询） */
    listen(state, document, "visibilitychange", function () {
      if (document.hidden) return;
      if (state.pendingData) {
        /* pendingData 里带着"这份数据对应的查询条件"（{data, query}），
           一起交给 applyData：导出与提示都按它说，不用猜当前控件值。 */
        var pendingItem = state.pendingData;
        state.pendingData = null;
        applyData(state, pendingItem.data, pendingItem.query);
        return;
      }
      if (state.pendingLoad || (!state.lastData && !state.loading)) load(state);
    });

    /* 老浏览器没有 ResizeObserver：窗口尺寸变化时手动 resize（只改画布，不取数） */
    if (!window.ResizeObserver) {
      listen(state, window, "resize", function () {
        state.charts.forEach(function (c) {
          if (!c.chart) return;
          try { c.chart.resize(); } catch (e) { /* 忽略 */ }
        });
      });
    }

    var instance = {
      refresh: function () { load(state); },
      destroy: function () {
        state.destroyed = true; /* 在途 fetch / rAF 回来时据此放弃渲染 */
        destroyCharts(state);
        state.handlers.forEach(function (h) {
          try { h[0].removeEventListener(h[1], h[2]); } catch (e) { /* 忽略 */ }
        });
        state.handlers = [];
        if (state.observer) {
          try { state.observer.disconnect(); } catch (e) { /* 忽略 */ }
          state.observer = null;
        }
        if (state.toastTimer) {
          try { window.clearTimeout(state.toastTimer); } catch (e) { /* 忽略 */ }
          state.toastTimer = null;
        }
        /* 成对移除 mounting 时加在 root / body 上的类，SPA 切页后不污染外壳 */
        try { root.classList.remove("is-embedded"); } catch (e) { /* 忽略 */ }
        try { document.body.classList.remove("rpt-embedded", "rpt-printing"); } catch (e) { /* 忽略 */ }
        if (root.__mesReport === instance) delete root.__mesReport;
        if (activeInstance === instance) activeInstance = null;
      },
      /* 排障/验收用：只读快照，不暴露内部可变引用。
         stale* 与 lastQuery 是验收脚本要抓的字段（例如"改阈值后重载请求带了什么"），
         所以原样暴露只读值，不藏起来。 */
      state: function () {
        return {
          code: state.code,
          days: state.days,
          staleDays: currentStale(state),   /* 兼容旧字段名：本次请求"应该用"的阈值 */
          staleOverride: state.staleOverride,
          staleSaved: state.staleSaved,
          staleEffective: state.staleEffective,
          staleSource: state.staleSource,
          staleSourceLabel: state.staleSourceLabel,
          staleLocked: state.staleLocked,
          lastQuery: state.lastQuery,
          embedded: state.embedded,
          standalone: state.standalone,
          loading: state.loading,
          hasData: !!state.lastData,
          lastOkAt: state.lastOkAt,
          charts: state.charts.length,
        };
      },
    };
    root.__mesReport = instance;
    activeInstance = instance;

    load(state);
    return instance;
  }

  /* 对外入口（独立页自动调用；SPA 由 app.js 显式 mount / unmount）：
       mount(root, opts)   — 幂等挂载；opts: {standalone, code, days, staleDays, ignoreUrl, fetcher}
       unmount()           — 销毁当前实例（图表/事件/observer/body 类），SPA 离开时调
       get()               — 当前实例的只读快照（排障）；未挂载返回 null
       fmt(value)          — 与页面同一套数字格式（给外部复用/验收）
     为什么 unmount/get 不带 root：同一时刻屏幕上只有一块报表（独立页或 SPA 一个视图），
     单例足够；调用方不必记得自己挂到哪个节点。 */
  window.MESReport = {
    mount: mount,
    unmount: function () {
      var destroyed = false;
      if (activeInstance) {
        activeInstance.destroy();
        destroyed = true;
      }
      /* 防御：即使没有活动实例，也确保外壳类不残留（例如页面被换掉后没走 destroy） */
      try { document.body.classList.remove("rpt-embedded", "rpt-printing"); } catch (e) { /* 忽略 */ }
      return destroyed;
    },
    get: function () {
      return activeInstance ? activeInstance.state() : null;
    },
    fmt: fmt,
  };

  function autoMount() {
    if (typeof document === "undefined" || !document.getElementById) return;
    /* ⚠ SPA 外壳一旦存在（#root），就**绝不**自动 mount：
       deep link 到 #report 时 base.html 可能已经把 #reportPage 渲染出来，
       这里若用 standalone:true 抢绑，app.js 之后再用 standalone:false 调 mount
       会命中幂等分支直接返回那个"错模式"的实例 —— 地址栏被写、嵌入类没加。
       所以：有 #root → 交给 app.js 显式 mount；没有 #root → 独立页，自己 mount。 */
    if (document.getElementById("root")) return;
    var root = document.getElementById("reportPage");
    /* 没有节点 = 当前不是报表宿主（比如 SPA 里还没切到报表页）。
       直接 return，不抛错、不找全局节点。 */
    if (!root) return;
    mount(root, { standalone: true });
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", autoMount);
    } else {
      autoMount();
    }
  }
})();
