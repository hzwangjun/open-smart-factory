/* ==========================================================================
   仓库大屏 —— 数据加载与渲染（SPA 内嵌 + 独立页共用）
   ==========================================================================
   数据源：GET /api/v1/wms/dashboard/（见 wms/views.py::warehouse_dashboard）

   ## 2026-10-19 改造（用户三条要求）
   1) 大屏嵌进 SPA（带侧边栏），不再整页跳转；
   2) 白天/夜间模式与系统主题**分开**，默认夜间，按钮切换；
   3) 右上角全屏按钮。

   ## 三条硬约定
   1) **接口挂了不清屏**：保留上一次成功的数据，顶部显示"数据中断 + 停留时间"。
      大屏白屏等于瞎子 —— 现场分不清"没库存"和"断网"，而这两件事处置完全不同。
   2) **零数据要有形状**：qty=0 的仓要出现、没数据的那天要有 (0,0) 点。
   3) **单位不换算**：kg 和 个 相加没有业务意义，标"（混合单位）"，不偷偷换吨。

   ## 为什么到处 `if (!el) return`
   这块屏有两个宿主（SPA 内嵌 / 独立页）。独立页会在 DOM 就绪前就跑到这里时
   拿不到元素，早期版本直接抛 TypeError → 后续渲染全断、屏幕一片空白。
   统一用 `$()` 返回 null 时提前退出，比到处 try/catch 干净。
*/
(function () {
  "use strict";

  var API = "/api/v1/wms/dashboard/";
  var POLL_MS = 30000;
  /* 2026-10-25：SSE 连上后仍保留的**兜底**刷新间隔（5 分钟）。
     它不是"为了更新"——更新靠推送；它是防漂移：万一某一帧丢了
     （网络抖动 / 后端队列满丢弃），界面不会永远停在旧值而毫无征兆。 */
  var SAFETY_MS = 300000;
  var LS_THEME = "mesScreenTheme";   // 大屏自己的主题（与系统 html.dark 无关）

  var timer = null;
  var rt = null;                     // SSE 实时通道句柄（null = 未启用/已关）
  var lastPushAt = 0;                // 推送刷新的节流时间戳
  var lastOkAt = null;
  var chart = null;
  var started = false;               // 防重复初始化（SPA 里切页会再次调用）
  var importedCleanup = null;
  var importedGeneration = 0;

  function $(id) { return document.getElementById(id); }

  function num(v) {
    var n = Number(v);
    return isFinite(n) ? n : 0;
  }

  function fmt(v) {
    var n = num(v);
    if (Math.abs(n) >= 100000) return (n / 10000).toFixed(1) + "万";
    if (Number.isInteger(n)) return String(n);
    return n.toFixed(1);
  }

  /* ---------------- 颜色：一律从 CSS 变量取，JS 里**不存第二份** ----------------
     ## 为什么（2026-10-22 实测，这是一次真实的可见缺陷）
     这里原来写死了 10 处 hex，其中 6 处是**无条件**的 —— 也就是夜间色被直接
     用在日间白底上。`#38bdf8`（夜间 --w-accent）对白底只有约 **2.16:1**，
     而 WCAG 对图形对象（非文字）要求 **3:1**：日间主题下"入库/出库/移库"的
     图例色和占用率条**肉眼接近看不见**。
     它之所以一直没被报出来：**它和色板是两个来源**。色板改了它不跟着改，
     也没有任何断言会红 —— 只有"日间打开看一眼"才会发现。

     ## 两种正确写法
       · 能写进 HTML/CSS 的地方 → 直接写 `var(--w-in)` 这种**引用**：
         浏览器自己解析，主题切换自动跟随，JS 连色值都不用知道；
       · 必须落到 canvas 的地方（ECharts 只认字面颜色）→ 每次渲染时**现取**
         计算值。**不许缓存**：缓存等于又存了一份，主题切换后就是旧的。

     ## 读不到时返回空串，不给兜底色
     给兜底 hex 就等于把"第二份来源"又请回来，而且它永远正确、永远不报错。
     真读不到（CSS 没加载）时 ECharts 会用自带色板 —— 能画、颜色不对、看得出来。
     宁可"明显不对"，也不要"看不出不对"。 */
  function cssColor(name) {
    try {
      var el = $("wmsScreen");
      if (!el || !window.getComputedStyle) return "";
      var v = getComputedStyle(el).getPropertyValue(name);
      return v ? v.trim() : "";
    } catch (e) { return ""; }
  }

  function fmtTime(iso) {
    if (!iso) return "—";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    function p(x) { return x < 10 ? "0" + x : "" + x; }
    return p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }

  function emptyBox(icon, text) {
    return '<div class="ws-empty"><span class="material-symbols-outlined">' +
           icon + '</span><span>' + text + '</span></div>';
  }

  /* ---------------- 主题（独立于系统） ---------------- */

  function isDark() {
    /* 默认 dark：大屏常驻挂墙，深色省电不刺眼。
       只有明确存过 'light' 才用浅色 —— 用「不等于 light 就算 dark」的写法，
       localStorage 里被塞了脏值时也能安全回到默认。 */
    /* 本屏没设置过主题时跟随系统（mesMode）。
       原来写死"不等于 light 就是暗"，于是系统切到日间、这块屏还是黑的。
       优先级：本屏显式设置 > 系统 mesMode（含 auto）> 默认暗。 */
    var v = null;
    try { v = localStorage.getItem(LS_THEME); } catch (e) { v = null; }
    if (v === "light") return false;
    if (v === "dark") return true;
    var sys = null;
    try { sys = localStorage.getItem("mesMode"); } catch (e) { sys = null; }
    if (sys === "light") return false;
    if (sys === "dark") return true;
    try { return window.matchMedia("(prefers-color-scheme: dark)").matches; }
    catch (e) { return true; }
  }

  function applyTheme() {
    var el = $("wmsScreen");
    if (!el) return;
    var dark = isDark();
    el.classList.toggle("is-dark", dark);
    el.classList.toggle("is-light", !dark);
    /* ⚠ 这里**绝不写 document.body.style.background**（2026-10-21 修 BUG）。
       原来写内联背景，本意是让独立页外壳跟着本屏走；真实后果是把本屏底色
       **粘在全系统共用的 body 上，而且没有任何地方还原**：
         · 大屏正常是夜间 → body 内联 #0b1220
         · 之后切回「生产总览」或任何页面，body 还是 #0b1220 —— 内联样式胜过
           app.css 的 `body{background:var(--bg)}`，于是"系统日间模式底图是深色"。
       SPA 切页不重新加载文档，所以这个内联样式会一直留到下次刷新。
       现在改成：只在 <html> 上打一个**只有独立页才算数**的类（见
       wms_screen.css「独立页外壳」那段），背景由 CSS 按外壳选择器决定。
       类忘在 SPA 里也不生效 —— 从机制上杜绝泄漏，而不是靠记得清理。 */
    try { document.documentElement.classList.toggle("screen-light", !dark); } catch (e) {}
    /* 图标给的是"点下去会变成什么"而不是"当前是什么"：
       现在是夜间 → 显示太阳（点了变白天）。这是切换按钮的通行做法。 */
    var icon = $("wsThemeIcon");
    if (icon) icon.textContent = dark ? "light_mode" : "dark_mode";
    var btn = $("wsThemeBtn");
    if (btn) btn.setAttribute("aria-pressed", dark ? "true" : "false");
    /* 主题一变，图表底色/文字要跟着重画（ECharts 不会自动感知 CSS 变量） */
    renderTrend(lastTrend);
    /* 热力图同样要在换主题后重取色，否则深色主题下会留着一块浅色格子 */
    renderZoneHeat(lastZoneHeat || {});
    /* 2.5D 模型同理：颜色是画进 canvas 的，不重画就还是旧主题的颜色 */
    drawTwin();
  }

  function toggleTheme() {
    try {
      localStorage.setItem(LS_THEME, isDark() ? "light" : "dark");
    } catch (e) { /* 隐私模式下写不了，仅本次生效 */ }
    applyTheme();
  }

  /* ---------------- 全屏 ---------------- */

  function toggleFullscreen() {
    var el = $("wmsScreen");
    if (!el) return;
    var icon = $("wsFullIcon");
    var btn = $("wsFullBtn");

    if (document.fullscreenElement) {
      document.exitFullscreen().catch(function () { /* 浏览器拒绝，忽略 */ });
      return;
    }
    /* 全屏的是**这块屏本身**而不是整个文档：
       用 F11 会把侧边栏一起藏掉，而用户要的是"这块屏占满"，不是"浏览器全屏"。
       Safari 旧版只有 webkitRequestFullscreen，兜一下。 */
    var req = el.requestFullscreen || el.webkitRequestFullscreen;
    if (!req) {
      /* 不支持全屏（部分嵌入式浏览器）：把按钮变成"没反应"是最糟的，
         退化成提示，至少用户知道为什么。 */
      if (btn) btn.title = "当前浏览器不支持全屏，请用 F11";
      return;
    }
    req.call(el).catch(function () {
      if (btn) btn.title = "全屏被浏览器拒绝（可能不是用户手势触发）";
    });
  }

  /* 全屏状态变化时同步图标（Esc 退出也要把图标换回来 ——
     否则用户按 Esc 退出后，按钮还显示"退出全屏"的样子） */
  function syncFullIcon() {
    var icon = $("wsFullIcon");
    if (!icon) return;
    icon.textContent = document.fullscreenElement ? "fullscreen_exit" : "fullscreen";
  }

  /* ---------------- 渲染 ---------------- */

  /* 最近一次成功加载的整包数据：3D 部件卡片要用它取"屏级实时数字"。
     为什么在 renderKpi 里存而不是 load 里：接口失败时会走"保留上一次数据"的
     分支不进 renderKpi，正好符合"卡片显示的是上一次成功的数据"这个语义。 */
  var lastData = null;

  /* ---------- 3D 模型交互：缩放 + 点击查看部件（2026-10-21 新增） ----------
     三个约定（改之前先看）：
       1) **只挂在 3D 画布上**：2D 兜底时不做这些交互（2D 没有部件概念）；
       2) 滚轮必须 preventDefault，否则整页跟着滚，用户会觉得"点了没反应、页面乱跳"；
       3) 卡片里的实时数字**必须标明是三处口径**：
          屏级（全厂今天的数）/ 部件属性（模型参数）/ 未接入（数据源还没有）——
          混着写就会让人以为"这台堆垛机现在有 3 个任务"，而实际是全厂 3 个。 */
  /* 卡片里的值有来自数据库的字符串（物料名、单据号）——真实数据里出现过
     「<临时>」这种字符，直接拼 innerHTML 会把布局打乱。2D 页/3D 页各有同名实现，
     这里是第三份（各写各的：跨文件引用会把两个模块的加载顺序绑死）。 */
  function escHtml(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function hideTwinPop() {
    var pop = $("wsTwinPop");
    if (pop) pop.classList.remove("on");
  }

  /* ---------------- 部件卡片的位置（2026-10-21 修"和右侧浮层重叠"） ----------------
     原来卡片固定 `right:14px; top:40px`（相对整块舞台）。两个毛病：
       ① 右侧约 19% 的舞台被「最近出入库任务」浮层占着，300px 宽的卡片直接把
          人家盖住 —— 用户截图就是这个；
       ② 固定贴右上，跟我点的"左边那台堆垛机"没有任何对应关系。

     现在两步算位置：
       ① **安全区取真实 DOM 边界**（左列右边缘 → 右列左边缘），不写 19% 这种
          魔法数字。理由：网格列宽这周已经改过两次，写死的百分比一旦和实际错位，
          只在某个分辨率下才看得出来，属于最难查的那类。
       ② 贴着点击点放；右边放不下就翻到点击点左侧；最后整体夹进安全区。

     为什么是 clientX - wrapRect.left：卡片是 .ws-twin-wrap 的绝对定位子元素，
     定位基准是那个盒子，不是视口。 */
  var lastPick = null;          // 最近一次点击的视口坐标（窗口变化时用它重算）
  var popResizeBound = false;   // 只绑一次窗口监听（SPA 来回切页会反复 mount）

  function twinSafeZone() {
    var stage = document.querySelector("#wmsScreen .ws-twin-bg");
    if (!stage) return null;
    var r = stage.getBoundingClientRect();
    var leftCell = document.querySelector("#wmsScreen .ws-cell-1");
    var rightCell = document.querySelector("#wmsScreen .ws-cell-3");
    var pad = 8;   // 卡片与浮层之间至少留 8px：贴死会看着像同一块面板
    var x0 = leftCell ? leftCell.getBoundingClientRect().right + pad : r.left + pad;
    var x1 = rightCell ? rightCell.getBoundingClientRect().left - pad : r.right - pad;
    /* 窄屏兜底：极窄时安全区可能算成负数或比卡片还窄，兜一个最小可用宽度 */
    if (!(x1 - x0 >= 220)) {
      var mid = (x0 + x1) / 2;
      x0 = mid - 110; x1 = mid + 110;
    }
    return { x0: x0, x1: x1, y0: r.top + pad, y1: r.bottom - pad };
  }

  function placeTwinPop() {
    var pop = $("wsTwinPop");
    var wrap = document.querySelector("#wmsScreen .ws-twin-wrap");
    if (!pop || !wrap || !lastPick) return;
    if (!pop.classList.contains("on")) return;   // 已经关掉了就别再算（resize 会走到这里）
    var wr = wrap.getBoundingClientRect();
    var z = twinSafeZone();
    if (!z) return;                       // 量不到几何就保留 CSS 兜底值
    var w = Math.min(300, z.x1 - z.x0);
    pop.style.width = w + "px";
    /* offsetHeight 要卡片已经显示（.on）才有值，所以调用点必须在 add("on") 之后 */
    var h = pop.offsetHeight || 220;
    var gap = 16;
    var x = lastPick.x + gap;
    if (x + w > z.x1) x = lastPick.x - gap - w;   // 右边放不下 → 翻到点击点左侧
    if (x < z.x0) x = z.x0;
    if (x + w > z.x1) x = z.x1 - w;
    var y = lastPick.y + gap;
    if (y + h > z.y1) y = z.y1 - h;               // 下方放不下 → 往上顶
    if (y < z.y0) y = z.y0;
    pop.style.left = Math.round(x - wr.left) + "px";
    pop.style.top = Math.round(y - wr.top) + "px";
    if (!popResizeBound) {
      popResizeBound = true;
      /* 记的是视口坐标，所以窗口一变就要按新几何重算，否则卡片会飘在面板上 */
      window.addEventListener("resize", function () { placeTwinPop(); });
    }
  }

  /* 格口 → 卡片内容（标题 + 若干行）。字段口径与 2D 库位网格、3D 视图**逐条一致**：
     编号 / 位置 / 状态 / 库存 / 物料 / 批次 / 数量 / 来源单据 /（该位批次）。
     三处显示同一份数据，字段清单不一样会让人以为是两套数据。 */
  var ASRS_STATE_LABEL = { free: "空闲", used: "占用", locked: "锁定", unregistered: "未建档" };

  function asrsCellInfo(cell) {
    var st = cell.stock || null;
    var rows = [];
    rows.push(["位置", "第 " + cell.row + " 排 · 第 " + cell.col + " 列 · 第 "
      + cell.layer + " 层 · " + cell.depth + " 深"]);
    rows.push(["状态", ASRS_STATE_LABEL[cell.state] || cell.state]);
    rows.push(["库存合计", Number(cell.qty) > 0 ? String(cell.qty) : "—"]);
    if (st) {
      var mat = st.material_code || "";
      if (st.material_name) mat += (mat ? " · " : "") + st.material_name;
      rows.push(["物料", mat || "—"]);
      rows.push(["批次", st.batch_no || "—"]);
      rows.push(["数量", (st.quantity != null && st.quantity !== "")
        ? (Number(st.quantity) + " " + (st.unit || "")).trim() : "—"]);
      rows.push(["来源单据", st.ref_no
        ? (st.ref_no + (st.ref_name ? " · " + st.ref_name : "")) : "—"]);
      if (Number(st.rows) > 1) {
        rows.push(["该位批次", st.rows + " 批（此处显示数量最大的一批）"]);
      }
    } else {
      rows.push(["物料", "—"]);
    }
    return { title: cell.code || "格口", rows: rows };
  }

  /* 部件卡片 → **格口卡片**（2026-10-31 换模型时改）
     ------------------------------------------------------------------
     旧版按 WsTwin3D 的 pick() 返回的 part 类型（rack/aisle/conveyor/...）拼行，
     那些部件在新模型里不存在了。现在由渲染内核的 onPick 给一个格口，
     这里只负责"标题 + 若干行"，不再认识任何"部件"概念。
     位置计算（twinSafeZone/placeTwinPop）原样保留 —— 那套是"别盖住两侧浮层"的
     几何计算，与模型换了没关系，是本文件最值得留的资产。 */
  function showTwinPop(info, clientX, clientY) {
    var wrap = document.querySelector("#wmsScreen .ws-twin-wrap");
    if (!wrap || !info) return;
    var pop = $("wsTwinPop");
    if (!pop) {
      /* 卡片是**动态创建**的（不进模板）：它只在 3D 分支存在，
         写进模板会让 2D 兜底时也多一个永远不显示的节点。 */
      pop = document.createElement("div");
      pop.id = "wsTwinPop";
      pop.className = "ws-twin-pop";
      pop.innerHTML = '<button class="x" type="button" aria-label="关闭">×</button>' +
                      '<h4></h4><dl></dl>';
      wrap.appendChild(pop);
      pop.querySelector(".x").addEventListener("click", hideTwinPop);
    }

    var rows = info.rows || [];
    pop.querySelector("h4").textContent = info.title || "格口";
    pop.querySelector("dl").innerHTML = rows.map(function (r) {
      return "<dt>" + escHtml(r[0]) + "</dt><dd>" + escHtml(r[1]) + "</dd>";
    }).join("");
    pop.classList.add("on");
    /* 顺序不能反：先显示、后定位。offsetHeight 只有显示出来才有值，
       而高度决定了"下方放不下时要往上顶多少"。 */
    if (clientX != null && clientY != null) lastPick = { x: clientX, y: clientY };
    placeTwinPop();
  }

  /* 旧的 bindTwin3dInteractions（滚轮缩放 / 漫游拖动 / 双击复位 / 点击部件）
     已删除：这些交互现在由**渲染内核里的 OrbitCam** 提供（interactive: true 时
     内核自己挂监听），页面再绑一份就会双份响应 —— 拖动速度翻倍、tap 触发两次。
     内核对外的接口只有 onPick（点中格口回调），所以这里也不需要 pick()。 */

  function renderKpi(d) {
    lastData = d;
    var k = (d && d.kpi) || {};
    var el;

    el = $("wsTotal"); if (el) el.textContent = fmt(k.total_qty);
    if (k.mixed_unit_hint) {
      el = $("wsUnit"); if (el) el.textContent = "（混合单位）";
      el = $("wsTotalHint");
      if (el) el.textContent = (k.units && k.units.length)
        ? "含 " + k.units.join(" / ")
        : "含多种计量单位，不可直接相加";
    } else {
      el = $("wsUnit");
      if (el) el.textContent = (k.units && k.units.length === 1) ? k.units[0] : "";
      el = $("wsTotalHint"); if (el) el.innerHTML = "&nbsp;";
    }

    el = $("wsSku"); if (el) el.textContent = fmt(k.sku_count);
    /* 环中央显示**分数**，不显示百分比。
       为什么：分母只是"库里已建的库位数"，而设备清单标称 27076 个货位。
       百分比会被读成"仓库用了两成、还空着八成"，事实是"库位主数据只建了几十个"。
       **分数是事实，百分比是解释** —— 解释在这里会误导，所以只给分数。
       环的弧长按 location_rate 画（视觉是"占了多少比例"，不是"容量用了多少"）。

       ## 分子口径（团队裁定）：环 = **有货的库位数** = location_used / location_rate
       "不可放货"（有货 + 在途预占 + 锁定空闲）**不上环**，只进 hint 的四段分解 ——
       它回答的是另一个问题（"还有几个位子能放货"），和环要说的
       "库里有多少货"不是同一件事；两个都画进同一张卡 = 一张卡两个口径。

       ## 注释的保质期必须长于它描述的值
       这个口径一天改过四次（认 status → 只看库存 → 算上预占 → 回正），
       每次我把当时的百分数写进注释，下一次它就变成错的基准 —— 所以这里写**关系式**：
           占用 = 有货 / 已建（= location_used / location_total）；弧长用 location_rate
       单点观测（**带时刻，会随 seed 变，不要当基准**）：
           2026-10-21 深夜：7 / 34 = 20.6%
           不可放货 = 有货 7 + 预占 5 + 锁定空闲 1 = 13（= total − available）
       要核对就现场看 `location_available` 与四个分项字段，别抄这里的数。

       ## ⚠ 如果环上的数明显大于"有货"，不是这里算错了
       那是 `wms/views.py` 里 `location_used` 被错指到 `usage["unavailable"]`
       （名字没改、取值改了 → 所有消费方安静地显示另一个数，谁都不报错）。
       2026-10-22 出现过一次，已裁定回正。
       **要修的是后端，不要在前端改分子** —— 前端再算一遍就等于把"唯一来源"
       拆成两份，错的时候两边一起错、还对不上。同时
       `wms/tests.py::test_agrees_with_asrs_occupancy` 要求大屏 used ==
       立库页 `asrs_occupancy().occupied`（只看库存），也钉着这条语义。 */
    var locUsed = num(k.location_used), locTotal = num(k.location_total);
    el = $("wsLocRate");
    if (el) el.textContent = locTotal > 0 ? (locUsed + "/" + locTotal) : "—";
    /* ---------------- 库位 hint：**直接用后端那一句**（2026-10-22 定稿） ----------------
       后端 `_location_hint()` 已经把"四类互斥 + 正交括号附注"拼好了，形如
         `有货 7 · 预占 5 · 锁定空闲 1 · 空闲 21（其中 2 格锁定）`
       段序 = 四类互斥顺序（**锁定空闲是第四类**，紧邻"空闲"且在它前面 ——
       它要参与相加，吊在最后会被读成追加项）；正交标记 `location_locked`
       只作括号附注"（其中 N 格锁定）"，**不参与相加**：
       用"另有"会被读成第五段，于是有人把五个数加起来 ≠ 总数。

       ## 为什么前端**不再自己拼**（上一版就是自己拼，被这次的后端改动打回来了）
       自己拼会造出第二套措辞：后端写"锁定空闲 / 其中"，前端写"另有"，
       同一个屏上两个来源各说一套，而且**不报错**。所以这里只做四件事：
       取值 → 空态 → title → 交给 aria；拼句子、零值隐藏、段序、括号全部归后端一处。
       代价是这段文案改了要改后端（那边有 3 条测试钉着），这正是我们要的。
       ⚠ **这是"能力被删除"，不只是"代码被删除"**（team-lead 2026-10-22 要求留痕）：
       删掉的不只是那 20 行，而是"前端还有没有办法另拼一句话"这件事本身。
       判据：diff 行数变少很容易被 review 当成"没动过"（代码更干净了嘛），
       所以这一段的性质必须写出来 —— 下次有人想在这里"顺手补一句文案"，
       他必须先把 `smoke.test.js` 里那条"前端不该有能力拼这句话"的守卫打败。

       ## 前端仍然守的三条
         1) **禁字面量**：这里不许出现"有货 6"这类写死的数（守卫扫字符串字面量）。
         2) **后端返回空串就真的空**，不要兜一句"有货 0"；只有"库位主数据一个都
            没建"这种**非计数**空态才由前端说话。
         3) **aria 与屏幕同一句**（逐字），只把分隔符换掉 —— 读屏听到的必须等于
            屏幕上看到的，否则两个人对着同一屏会说不同的数。 */
    var locHintText = locTotal > 0
      ? String(k.location_hint || "")
      : "库位主数据未建，占用无从计算";
    el = $("wsLocHint");
    if (el) {
      el.textContent = locHintText;
      /* "标称货位见立库参数"原来占 hint 的一整段（这行只有约 17 汉字/行，最费地方），
         挪到 title：视觉上不占行，鼠标停留/长按仍能看到 ——
         它是"分母只算已建库位"的必要提醒，不能直接删。 */
      el.setAttribute("title", "标称货位见立库参数（分母只算已建库位）");
    }

    /* 环形：把百分比与阈值色写进 CSS 变量（P0-4）。
       阈值与"仓库占用"那块的条形**必须一致**（85 红 / 60 橙 / 其余主色）：
       同一个屏上两处用不同阈值，会让人以为它们说的不是一件事。 */
    var ring = $("wsLocRing");
    if (ring) {
      var r = Math.max(0, Math.min(100, num(k.location_rate)));
      ring.style.setProperty("--p", r);
      /* 阈值色写成 `var(--w-*)` **引用**（不是 hex）：浏览器自己解析，
         主题切换自动跟随 —— 日间不会再拿夜间的亮色画在白底上。 */
      ring.style.setProperty("--c",
        r >= 85 ? "var(--w-warn)" : (r >= 60 ? "var(--w-out)" : "var(--w-accent)"));
      /* aria：环是纯装饰，读屏用户拿不到角度信息 —— **这一句是他们唯一的信息来源**。
         所以必须带拆分：只念"库位占用 7 / 34"时，听的人无法知道里面有多少是
         在途预占、多少是锁定空闲，等于听到一个无法核对的数。
         内容就是屏幕那一句（逐字取 locHintText），只把分隔符 " · " 换成"，"：
         **数字一个不改** —— 两个人对着同一屏必须说同一个数。
         也不用"（…）"再套一层"（…）"：hint 自带括号附注，套起来会念成双层。
         ⚠ 这里**不说百分比**，与视觉口径一致。 */
      var lUsed = num(k.location_used), lTotal = num(k.location_total);
      var spoken = locHintText.split(" · ").join("，");
      ring.setAttribute("aria-label", lTotal > 0
        ? "库位占用 " + lUsed + " / " + lTotal + "；" + spoken + "。（按已建库位计，非设计容量）"
        : locHintText);
      ring.setAttribute("role", "img");
    }

    el = $("wsIn"); if (el) el.textContent = fmt(k.inbound_today);
    el = $("wsInHint"); if (el) el.textContent = "累计 " + num(k.inbound_total) + " 单";
    el = $("wsOut"); if (el) el.textContent = fmt(k.outbound_today);
    el = $("wsOutHint"); if (el) el.textContent = "累计 " + num(k.outbound_total) + " 单";

    el = $("wsTask"); if (el) el.textContent = fmt(k.task_pending);
    el = $("wsTaskHint");
    if (el) el.textContent = "执行中 " + num(k.task_running) + " 条";
    /* 待执行任务数**默认不标红**：正常运行中的立库随时有几条待执行任务是常态。
       常亮红色会让整屏有一个"永远在报警"的位置 —— 报警色成了背景，
       真出问题时反而没人看。堆到 >15 才转红。 */
    el = $("wsKpiTask");
    if (el) el.classList.toggle("warn", num(k.task_pending) > 15);
  }

  function renderWarehouses(list) {
    var box = $("wsWhList");
    if (!box) return;
    list = list || [];
    var tag = $("wsWhTag"); if (tag) tag.textContent = list.length + " 个仓库";

    if (!list.length) {
      box.innerHTML = emptyBox("warehouse", "还没有仓库（先到「库位管理」建仓）");
      return;
    }

    /* 占用率配色：>=85% 红（再合并批次就会"有货没位"，现场只能堆通道）、
       >=60% 橙（注意）、其余主色。这是仓库管理的常规阈值，不是随手定的。 */
    box.innerHTML = list.map(function (w) {
      var rate = num(w.rate);
      var cls = rate >= 85 ? "high" : (rate >= 60 ? "mid" : "");
      var wtype = w.wtype_display || w.wtype || "";
      /* 类型标签只在**和仓名不同时**显示：
         WH-ASRS-01 的 name 是「立库」、wtype_display 也是「立库」，
         照拼会得到「立库 立库」（实测就是这么出现的）。 */
      var showType = wtype && wtype !== (w.name || "");
      return '<div class="wh">' +
        '<div class="n" title="' + (w.name || "") + '">' + (w.name || w.code || "—") +
          (showType ? '<i>' + wtype + '</i>' : '') + '</div>' +
        '<div class="bar"><i class="' + cls + '" style="width:' +
          Math.max(0, Math.min(100, rate)) + '%"></i></div>' +
        '<div class="p">' + rate.toFixed(0) + '%</div>' +
        '<div class="q">库存 ' + fmt(w.qty) + ' · 物料 ' + num(w.sku) +
          ' 种 · 库位 ' + num(w.loc_used) + '/' + num(w.loc_total) + '</div>' +
        '</div>';
    }).join("");
  }

  /* ---------------- 库区热力图（仓库 × 库区，2026-10-28） ----------------
     用户要求：把左下角「物料梳理」换成"仓库热力图"。

     值 = **账面占用率**（有货库位 / 该区库位），口径与 KPI 环、后端
     `_location_usage` 完全一致：占用只看库存（`Location.status` 是人手点的
     锁标记，出库后没人改回来，拿它算会永远接近 100% —— 后端文件头那段裁定）。

     为什么不做成"物料 Top10"那种条形：条形只能说"谁多"，答不出"哪个区满了"；
     而"哪个区先满、要不要往上架"才是仓库每天要看的。 */
  var zoneChart = null;

  function renderZoneHeat(map) {
    var el = $("wsZoneHeat");
    if (!el) return;
    map = map || {};
    lastZoneHeat = map;
    var xs = map.x || [], ys = map.y || [], cells = map.cells || [];

    /* CDN 失败 → 用文字把数说完，不留一张空白网格 */
    if (!window.echarts) {
      var hot = cells.filter(function (c) { return c[2] > 0; }).length;
      el.innerHTML = emptyBox("grid_on",
        "图表库未加载（离线）。共 " + xs.length + " 个仓库 / " + ys.length +
        " 个库区，其中 " + hot + " 个组合有占用。");
      return;
    }
    if (!cells.length) {
      /* ⚠ 这里写 innerHTML 会把 canvas 抹掉，而 `zoneChart` 还指着那个已消失的
         容器 —— 之后数据来了会走"已 init"分支、对着一张不存在的画布 setOption，
         结果永久空白且不报错。所以清空前必须先 dispose 并置空。 */
      if (zoneChart) { try { zoneChart.dispose(); } catch (e) {} zoneChart = null; }
      el.innerHTML = emptyBox("grid_on", "还没有库位数据");
      return;
    }
    if (!zoneChart) {
      if (!el.offsetWidth || !el.offsetHeight) {
        if (!el.__wsRetry) {
          el.__wsRetry = true;
          requestAnimationFrame(function () { el.__wsRetry = false; renderZoneHeat(map); });
        }
        return;
      }
      zoneChart = window.echarts.init(el, null, { renderer: "canvas" });
    }

    var textColor = cssColor("--w-text-2");
    var lineColor = cssColor("--w-line");
    var accent = cssColor("--w-accent");
    var panel = cssColor("--w-panel");

    zoneChart.setOption({
      animation: true, animationDuration: 600,
      animationDurationUpdate: 240,
      grid: { left: 4, right: 10, top: 8, bottom: 36, containLabel: true },
      tooltip: {
        formatter: function (p) {
          var v = p.value || [];
          var rate = v[2] < 0 ? "—" : v[2].toFixed(1) + "%";
          return xs[v[0]] + " · " + ys[v[1]] + "<br/>占用率 <b>" + rate +
                 "</b><br/>库位 " + v[4] + "/" + v[3] + " 有货";
        },
        textStyle: { fontSize: 12 },
      },
      xAxis: {
        type: "category", data: xs, splitArea: { show: false },
        axisLine: { lineStyle: { color: lineColor } },
        axisLabel: { color: textColor, fontSize: 10, interval: 0, rotate: xs.length > 6 ? 30 : 0 },
        axisTick: { show: false },
      },
      yAxis: {
        type: "category", data: ys, splitArea: { show: false },
        axisLine: { lineStyle: { color: lineColor } },
        axisLabel: { color: textColor, fontSize: 10 },
        axisTick: { show: false },
      },
      /* 0% 的格子给一个"几乎透明"的底，而不是和深色背景融为一体 ——
         否则"这个区是空的"和"没有数据"看起来一样。 */
      /* ⚠ 必须是**分段**（piecewise）而不是连续渐变：ECharts 在 inRange 两色之间
         做插值，而我们的色是 CSS 变量（可能是 oklch），实测插值退化成黑色 ——
         格子会全黑。分段给的是实心颜色字符串，不插值，和大屏其它图表取色一致。
         语义色：绿=空（还能上架）/ 黄=过半 / 红=快满 —— 仓库现场看的就是这个。 */
      visualMap: {
        type: "piecewise", orient: "horizontal", left: "center", bottom: 0,
        itemWidth: 10, itemHeight: 9, itemGap: 6,
        textStyle: { color: textColor, fontSize: 10 },
        /* ⚠ 变量名必须用**大屏自己的**语义色：这块屏是 --w-in（绿）/ --w-out（琥珀）
           / --w-warn（红），没有 --w-ok/--w-danger。用错名字 cssColor 返回空串，
           ECharts 就把它当黑色 —— 实测格子全黑、图例也是黑方块。 */
        pieces: [
          { min: 0, max: 33.4, label: "≤33%", color: cssColor("--w-in") },
          { min: 33.4, max: 66.7, label: "34–67%", color: cssColor("--w-out") },
          { min: 66.7, max: 100, label: ">67%", color: cssColor("--w-warn") },
        ],
        outOfRange: { color: "transparent" },
      },
      series: [{
        type: "heatmap", data: cells,
        label: { show: true, fontSize: 10, color: textColor,
                 /* 0% 的格子不写数字：满屏都是"0%"反而盖住了有值的格子，
                    而"绿底=空"已经说清楚了。 */
                 formatter: function (p) {
                   var v = p.value || [];
                   return (v[2] > 0) ? v[2].toFixed(0) + "%" : "";
                 } },
        itemStyle: { borderColor: lineColor, borderWidth: 1 },
        emphasis: { itemStyle: { borderColor: accent, borderWidth: 1 } },
      }],
    }, true);

    /* 尺寸跟随容器（与趋势图同一套理由：网格重新分配宽度时 window.resize 不触发） */
    if (window.ResizeObserver && !el.__wsRO) {
      el.__wsRO = new ResizeObserver(function () {
        if (zoneChart) { try { zoneChart.resize(); } catch (e) { /* 已 dispose */ } }
      });
      el.__wsRO.observe(el);
    }
  }

  /* 三类单据完成度（P1-5）。
     每类的分母是"该类总单数"，所以 done/total 是明确的整体完成度 ——
     这是全屏第二处（也是最后一处）适合做环的地方。
     三个环并排能立刻比出"哪一类堵着"，这是立库现场最关心的问题。
     ⚠ 三类**不能**合并成一个饼：入库/出库/移库是流转方向，相加无意义。 */
  function renderOrderRings(orders) {
    var box = $("wsOrderRings");
    if (!box) return;
    /* 三类环的色也走变量引用。移库用 --w-info 而不是 --w-accent：
       单据列表（.rec .it.tr）用的就是 --w-info —— 同一业务类别必须同一色，
       否则"这个蓝是移库还是强调色"要靠猜。 */
    var kinds = [
      ["inbound", "入库", "var(--w-in)"],
      ["outbound", "出库", "var(--w-out)"],
      ["transfer", "移库", "var(--w-info)"],
    ];
    box.innerHTML = kinds.map(function (k) {
      var o = (orders && orders[k[0]]) || {};
      var total = num(o.total);
      var done = num(o.done);
      var pending = num(o.pending);
      /* total=0 时给 0 而不是 NaN —— 空数据的环画成空环是正确的，
         画成 NaN% 会让人以为接口坏了。 */
      var pct = total > 0 ? Math.round(done / total * 100) : 0;
      return '<div class="ws-or">' +
        '<div class="ws-ring ws-ring-sm" style="--p:' + pct + ';--c:' + k[2] + '"' +
          ' role="img" aria-label="' + k[1] + '完成 ' + pct + '%，' +
          done + ' / ' + total + ' 单">' +
          '<span class="ws-ring-val"><b>' + pct + '</b><small>%</small></span>' +
        '</div>' +
        '<div class="ws-or-t">' + k[1] + '</div>' +
        '<div class="ws-or-s' + (pending > 0 ? ' has-pending' : '') + '">' +
          done + '/' + total + (pending > 0 ? ' · 待 ' + pending : '') +
        '</div>' +
        '</div>';
    }).join("");
  }

  /* ---------------- 列表自动滚动（2026-10-21 用户要求"让信息滚起来，有点动感"） ----------------
     先说清这不是装饰：这块屏常驻挂墙，单据列表一屏只能看到 6 条，剩下的要人去滚鼠标
     —— 而挂墙上根本没人操作。所以自动滚动是**功能**。

     五条纪律，少一条就会变成"这屏坏了"：
       1. **只在内容真的溢出时滚**。不溢出让 scrollTop 归零并原地不动，
          否则列表会来回抖，看着像卡顿。
       2. **鼠标悬停 / 键盘聚焦 / 手指触摸时立刻暂停**。仓管正在看某一条时把它滚走，
          比不滚更糟。离开后隔一小会儿再续 —— 立刻续上会让人觉得"抓不住"。
       3. **手动滚过之后先让位 2.5s**：用户自己滚就是在接管，抢夺控制权会很烦。
       4. **到底停 1.5s、回顶停 1.2s**：匀速不停地滚，第一行和最后一行都来不及读。
       5. **SPA 切走必须停**（unmount 里调 autoScrollStop）。这是本项目的老坑：
          切页不重新加载文档，不停就是十个 RAF 一起跑。
     速度 26px/s：6 行列表约 20s 走一屏 —— 看得清，也不至于慢到像没动。
     prefers-reduced-motion 下**完全不滚**：匀速滚动会让前庭敏感的人眩晕。 */
  var autoScroll = {
    SPD: 26, raf: 0, el: null, last: 0, wait: 0,
    paused: false, until: 0, atEnd: false,
    /* ⚠ 自己的浮点位置，不能直接用 el.scrollTop 累加（2026-10-21 实测踩到）：
       26px/s ÷ 60fps ≈ 0.43px/帧，而浏览器**按整像素落地** scrollTop ——
       每帧写 0.43 被舍回 0，读回来还是 0，于是"RAF 在跑、scrollTop 一动不动"。
       表现是：状态全部正常（raf 递增、paused=false、溢出 469px），就是一格都没滚。
       所以这里自己攒浮点，只在跨过整像素时才写回去。 */
    pos: null,
    /* 2026-10-29（task-11）：把"每帧读布局"改成"按事件重读 + 缓存"。
       原来每帧读 el.scrollHeight/clientHeight/scrollTop 再写 scrollTop —— 读-写-读
       交替会强制浏览器同步结算布局，挂墙屏 7×24 下纯属白烧 CPU。
       现在 maxY / shownTop 只在三种时机重读（见下面 autoScrollInvalidate 的调用点）：
         · 内容变更（renderRecent 重写 DOM / 列表清空）
         · 用户接管（滚轮 / 触摸 / 聚焦 / 拖滚动条，见 scroll 监听）
         · 容器尺寸变化（ResizeObserver / window resize / 全屏切换 / 字体到位）
       每帧只写 scrollTop（合成器可直接处理），写之前不再读回来。 */
    maxY: 0, shownTop: 0, measure: true,
    ro: null, roEl: null, resizeBound: false,
    measures: 0,          // 只给验收用：布局重读次数（debug() 暴露），正常应远小于帧数
    /* 归零重放的次数。纯粹为了能被验收脚本验到 ——
       "回到顶部"是个瞬时动作，事后从 scrollTop 读不出来它到底发生过没有。 */
    restarts: 0,
  };

  /* 让下一帧重读 maxY/scrollTop。**只在事件里调用**（内容/尺寸/用户接管），
     每帧调用的地方只有 autoScrollTick 里的"消费一次 measure 标记"。 */
  function autoScrollInvalidate() {
    autoScroll.measure = true;
  }

  /* 真正读布局：一帧最多一次（多次 invalidate 会被合并）。 */
  function autoScrollMeasure() {
    var el = autoScroll.el;
    if (!el) return;
    autoScroll.maxY = el.scrollHeight - el.clientHeight;
    autoScroll.shownTop = el.scrollTop;
    /* 首帧 pos 未初始化，或用户接管后与浮点内核差 >2px：以浏览器真值为准 */
    if (autoScroll.pos === null ||
        Math.abs(autoScroll.shownTop - Math.round(autoScroll.pos)) > 2) {
      autoScroll.pos = autoScroll.shownTop;
    }
    autoScroll.measure = false;
    autoScroll.measures += 1;
  }

  function autoScrollStop() {
    if (autoScroll.raf) cancelAnimationFrame(autoScroll.raf);
    autoScroll.raf = 0;
    autoScroll.el = null;
    autoScroll.paused = false;
    autoScroll.atEnd = false;
    autoScroll.wait = 0;
    autoScroll.last = 0;
    autoScroll.pos = null;
    /* 缓存也要失效：重新进屏时第一帧必须重新量容器（尺寸可能已经变了） */
    autoScroll.maxY = 0;
    autoScroll.shownTop = 0;
    autoScroll.measure = true;
    /* 容器可能已经被 SPA 换掉：先断开，下次 autoScrollStart 再 observe 新元素 */
    if (autoScroll.ro) { autoScroll.ro.disconnect(); autoScroll.roEl = null; }
  }

  /* 让位：一段时间内不自动滚（用户正在操作） */
  function autoScrollYield(ms) {
    autoScroll.paused = false;
    /* 用户接管过滚动：下一帧以浏览器的真实位置重新起算 */
    autoScroll.pos = null;
    autoScrollInvalidate();
    autoScroll.until = (window.performance && performance.now
      ? performance.now() : Date.now()) + ms;
  }

  function autoScrollTick(now) {
    autoScroll.raf = 0;
    var el = autoScroll.el;
    if (!el) return;
    /* 元素被 XSS 之外的正常流程换掉（SPA 切页 / 模板重渲染）时自己收工 */
    if (!el.isConnected) { autoScrollStop(); return; }

    /* 用**时间差**推进而不是"每帧加固定像素"：
       不同机器刷新率不同（60Hz / 120Hz），按帧加会让同一块屏在两种机器上快慢差一倍。 */
    var dt = autoScroll.last ? Math.min(now - autoScroll.last, 120) : 16;
    autoScroll.last = now;

    /* 布局读取只剩这一处：只有内容/尺寸/用户接管把 measure 置 true 时，一帧读一次。 */
    if (autoScroll.measure) autoScrollMeasure();
    var maxY = autoScroll.maxY;
    if (maxY <= 4) {                 // 不溢出：归零停住，别抖
      if (autoScroll.shownTop !== 0) {
        el.scrollTop = 0;
        autoScroll.shownTop = 0;
      }
      autoScroll.wait = 0;
      autoScroll.atEnd = false;
      autoScroll.raf = requestAnimationFrame(autoScrollTick);
      return;
    }

    if (autoScroll.paused || now < autoScroll.until) {
      autoScroll.raf = requestAnimationFrame(autoScrollTick);
      return;
    }
    if (autoScroll.wait > 0) {
      autoScroll.wait -= dt;
      if (autoScroll.wait <= 0 && autoScroll.atEnd) {
        el.scrollTop = 0;            // 一轮结束：回顶重新开始
        autoScroll.shownTop = 0;
        autoScroll.pos = 0;          // 浮点位置必须同步归零，否则下一帧又被拉回底部
        autoScroll.atEnd = false;
        autoScroll.wait = 1200;      // 顶部也停一下，让人看清最新一条
      }
      autoScroll.raf = requestAnimationFrame(autoScrollTick);
      return;
    }

    /* 位置以浮点内核为准；用户接管由 scroll 监听置 measure，autoScrollMeasure() 里重建 */
    autoScroll.pos = Math.min(autoScroll.pos + autoScroll.SPD * dt / 1000, maxY);
    var nextTop = Math.floor(autoScroll.pos);
    if (nextTop !== autoScroll.shownTop) {   // 整数没跳就不写：少一次无谓的 scroll 事件
      el.scrollTop = nextTop;
      autoScroll.shownTop = nextTop;
    }
    if (autoScroll.pos >= maxY - 0.5) {
      el.scrollTop = maxY;
      autoScroll.shownTop = maxY;
      autoScroll.atEnd = true;
      autoScroll.wait = 1500;
    }
    autoScroll.raf = requestAnimationFrame(autoScrollTick);
  }

  function autoScrollStart(el) {
    if (!el) return;
    /* 系统设置里关了动效就别滚 —— 这是无障碍偏好，不是"性能开关" */
    try {
      if (window.matchMedia &&
          window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    } catch (e) { /* 老浏览器没有 matchMedia，按默认滚 */ }

    if (!el.__wsAutoBound) {
      el.__wsAutoBound = true;
      el.addEventListener("mouseenter", function () { autoScroll.paused = true; });
      el.addEventListener("mouseleave", function () { autoScrollYield(1200); });
      el.addEventListener("focusin", function () { autoScroll.paused = true; });
      el.addEventListener("focusout", function () { autoScrollYield(1200); });
      el.addEventListener("touchstart", function () { autoScroll.paused = true; }, { passive: true });
      el.addEventListener("touchend", function () { autoScrollYield(1200); }, { passive: true });
      el.addEventListener("wheel", function () { autoScrollYield(2500); }, { passive: true });
      /* 拖滚动条 / 键盘翻页不会触发上面那些事件，只会来 scroll。
         程序自己写 scrollTop 也会派发 scroll：位置与我们刚写的一致就忽略；
         用户拖到别的值 → 标脏，下一帧重读 maxY/scrollTop 并以真值接管。
         （读 scrollTop 是读"滚动位置"，在 scroll 事件里不会强制结算布局。） */
      el.addEventListener("scroll", function () {
        if (Math.abs(el.scrollTop - autoScroll.shownTop) <= 1) return;
        autoScrollInvalidate();
      }, { passive: true });
      /* 容器尺寸变了（窗口缩放 / 全屏 / 布局重排）必须重读 maxY，
         否则滚动范围还停在旧高度：到底的那一帧会被浏览器夹住，看起来像卡住。 */
      if (window.ResizeObserver) {
        if (!autoScroll.ro) autoScroll.ro = new ResizeObserver(autoScrollInvalidate);
        autoScroll.ro.disconnect();
        autoScroll.roEl = el;
        autoScroll.ro.observe(el);
      }
    }
    /* window 级监听只挂一次（el 会随 SPA 重渲染换新，window 不会） */
    if (!autoScroll.resizeBound && window.addEventListener) {
      autoScroll.resizeBound = true;
      window.addEventListener("resize", autoScrollInvalidate);
      window.addEventListener("fullscreenchange", autoScrollInvalidate);
      /* 字体是异步到的（fonts_ready.js 会派 fonts:ready）：字宽/行高变化会改列表高度 */
      window.addEventListener("fonts:ready", autoScrollInvalidate);
    }
    if (autoScroll.el !== el) autoScrollInvalidate();   // 换了滚动容器：旧缓存作废
    autoScroll.el = el;
    /* 已经在滚同一个容器就**保持现场**：
       这块屏 30s 轮询一次，每次都把 scrollTop 归零的话，用户永远只看得到前 6 条 ——
       自动滚动等于白装。所以只有换容器（首次 / 切页回来）才从头开始。 */
    if (autoScroll.raf) return;
    autoScroll.last = 0;
    autoScroll.paused = false;
    el.scrollTop = 0;
    autoScroll.pos = 0;
    autoScroll.wait = 800;      // 刚进屏先停 0.8s：内容刚换完就动，眼睛跟不上
    autoScroll.atEnd = false;
    autoScroll.raf = requestAnimationFrame(autoScrollTick);
  }

  /* 内容换了（有新单据进来）→ **回到顶部重新滚一轮**。
     用户原话：「如果有新增要自己滚动起来，因为这是大屏，如果当做大屏用的时候，
     是没人来操作滚动条的」。这条列表按时间倒序，新增的就在最上面：
     不回到顶部的话，这一条要等走完一整轮（约 20s）才被看见，而且人根本不知道
     它来过 —— 挂墙屏上等于没显示。

     为什么不跟 autoScrollStart 合并成一条路：
     autoScrollStart 的语义是「确保在滚」（内容没变时 30s 轮询反复调它，必须保持现场），
     这里是「重新开始」（内容变了）。两种语义硬塞进一个函数，
     就会出现"要么轮询把位置冲掉，要么新增后不回到顶部"二选一。

     两条让路：
       · 用户正悬停/聚焦在读（paused）——不抢；
       · 用户刚手动滚过（until 未到期）——不抢。
     这两种情况下位置不动，等他松手；下一帧 autoScrollYield 会把 pos 置 null
     以浏览器真值为准，不会跳回去。 */
  function autoScrollRestart(el) {
    if (!el) return;
    var now = (window.performance && performance.now)
      ? performance.now() : Date.now();
    if (autoScroll.paused || now < autoScroll.until) return;
    if (!autoScroll.raf) { autoScrollStart(el); return; }
    autoScroll.el = el;
    el.scrollTop = 0;
    autoScroll.shownTop = 0;
    autoScroll.pos = 0;
    autoScroll.measure = true;   // 内容变了：下一帧重读 maxY（高度可能变了）
    autoScroll.wait = 800;      // 新内容刚出现，先停一下让人看清最新那条
    autoScroll.atEnd = false;
    autoScroll.last = 0;
    autoScroll.restarts += 1;
  }

  function renderRecent(list) {
    var box = $("wsRecList");
    if (!box) return;
    list = list || [];
    var tag = $("wsRecTag"); if (tag) tag.textContent = list.length + " 条";

    if (!list.length) {
      box.__wsHtml = "";
      box.innerHTML = emptyBox("receipt_long", "最近没有出入库单据");
      /* 列表清空也会改容器高度：让下一帧重读 maxY（缓存不能停在旧内容上） */
      autoScrollInvalidate();
      return;
    }
    var html = list.map(function (o) {
      var cls = o.order_type === "inbound" ? "in"
              : (o.order_type === "outbound" ? "out" : "tr");
      return '<div class="it ' + cls + '">' +
        '<div>' +
          '<div class="no">' + (o.order_no || "—") + '</div>' +
          '<div class="meta">' + (o.order_type_display || "") + ' · ' +
            (o.status_display || o.status || "") + '</div>' +
        '</div>' +
        '<div>' +
          '<div class="qty">' + fmt(o.qty) + '</div>' +
          '<div class="meta" style="text-align:right">' +
            fmtTime(o.at) + '</div>' +
        '</div>' +
        '</div>';
    }).join("");

    /* 内容没变就**不要重写 DOM**（2026-10-21）。
       30s 轮询里绝大多数时候列表是同一批单据；每次重建 innerHTML 会：
         · 把自动滚动的当前位置打断（浏览器会把 scrollTop 夹回 0 一带）→ 永远只看得到前几条
         · 白白让整块列表闪一下
       所以这里做个字符串比对，一样就只"确保滚动还在跑"。 */
    if (box.__wsHtml === html) {
      autoScrollStart(box.parentElement || box);
      return;
    }
    box.__wsHtml = html;
    box.innerHTML = html;
    autoScrollRestart(box.parentElement || box);
  }

  var lastTrend = [];
  var lastZoneHeat = {};   // 换主题要重取色，必须留住最近一次数据

  /* ---------------- 趋势图尺寸（2026-10-21 修"刷新几次就变小"） ----------------
     ## 现象
     刚进屏正常，刷新几次之后柱子挤在角落里、图表只剩一小块（用户截图红框）。

     ## 根因
     `echarts.init(el)` 会在**那一刻**读容器的 offsetWidth/offsetHeight，并把画布
     写成那个像素尺寸，之后**永不自己跟着容器变**（ECharts 不会自动 resize）。
     而这块面板在 CSS 网格里，中间列是 `minmax(150px, 2fr)` ——
     布局还没结算时量到的是 **150px 下限**，等浏览器把 fr 分配完，容器变宽了，
     画布还停在 150×150。
     "第一次正常、刷新几次才坏"正是这个竞态：数据返回快慢不同，量尺寸时布局
     有时已完成、有时没有。

     ## 为什么用 ResizeObserver 而不是只听 window.resize
     窗口大小可能一点没变，而网格把这一格挤小了（侧栏展开、其它面板换行）——
     那种情况 window 的 resize 事件根本不触发。ResizeObserver 直接盯容器本身，
     不管是被谁改的都能收到。

     ## 为什么还要在 init 前兜一次
     容器尺寸为 0 时 init 出来的画布是 0×0，ECharts 会警告且之后即使 resize
     也要等一次重绘才有内容。所以 0 尺寸时直接推迟一帧再 init。 */
  var chartRO = null;      // ResizeObserver（只建一个，SPA 来回切页不会累积）
  var chartROEl = null;    // 当前被观察的容器

  function watchChartSize(el) {
    if (!window.ResizeObserver) return;
    if (!chartRO) {
      chartRO = new ResizeObserver(function () {
        /* 每次回调都重新读容器尺寸再 resize：
           resize() 不带参数 = 按当前 offsetWidth/Height 重算。 */
        if (chart && chartROEl && chartROEl.isConnected) {
          try { chart.resize(); } catch (e) { /* 图表已 dispose 时忽略 */ }
        }
      });
    }
    if (chartROEl === el) return;
    if (chartROEl) chartRO.unobserve(chartROEl);
    chartROEl = el;
    chartRO.observe(el);
  }

  function renderTrend(list) {
    lastTrend = list || [];
    var el = $("wsChart");
    if (!el) return;

    /* CDN 失败降级：不画图，但用**文字把数说完**。
       这个高度上纯 CSS 条形会被压成几条线，不如直接给汇总。 */
    if (!window.echarts) {
      var si = lastTrend.reduce(function (a, x) { return a + num(x.inbound); }, 0);
      var so = lastTrend.reduce(function (a, x) { return a + num(x.outbound); }, 0);
      el.innerHTML = emptyBox("bar_chart",
        "图表库未加载（离线）。近 7 天入库合计 " + fmt(si) +
        "，出库合计 " + fmt(so));
      return;
    }

    if (!chart) {
      /* 容器尺寸为 0 时不要 init（0×0 画布之后要等一次重绘才有内容，表现是"一片空白"），
         推到下一帧再进来一次。防重入用 __wsRetry 标记。 */
      if (!el.offsetWidth || !el.offsetHeight) {
        if (!el.__wsRetry) {
          el.__wsRetry = true;
          requestAnimationFrame(function () {
            el.__wsRetry = false;
            renderTrend(lastTrend);
          });
        }
        return;
      }
      chart = window.echarts.init(el, null, { renderer: "canvas" });
    }
    /* 每一帧之后的尺寸变化都靠它兜住（见上面 watchChartSize 的说明） */
    watchChartSize(el);

    /* 主题色从**大屏自己的 class** 取，不看 html.dark —— 大屏模式与系统模式独立 */
    /* ⚠ 这里原来按 dark 各写死一对 hex，而那两对**已经和色板漂开了**
       （旧的 #8fa3c0 / #1f2d4a 与现在的 --w-text-2 / --w-line 都不一样）。
       ECharts 只认字面颜色，所以只能取计算值——但**每次渲染现取**，不缓存；
       applyTheme() 里会调 renderTrend()，所以主题切换时这些值会重新读到。 */
    var textColor = cssColor("--w-text-2");
    var lineColor = cssColor("--w-line");

    /* 动效（2026-10-21 用户要求"让图表内容动起来"）：
       首次进屏柱子从 0 长上来，且按类目依次起身（animationDelay）——
       一起弹出来只能看到"有柱"，依次起身能看出"哪一天高"。
       之后每 30s 轮询只是改值时走短过渡（animationDurationUpdate 260ms），
       **不重新从 0 长**：每 30s 抖一次会让人以为数据在乱跳。
       首次 notMerge（清空重建 = 播入场动画），之后 merge（只过渡变化的值）。 */
    var opt = {
      animation: true,
      animationDuration: 700,
      animationEasing: "cubicOut",
      animationDelay: function (idx) { return idx * 45; },
      animationDurationUpdate: 260,
      animationEasingUpdate: "cubicOut",
      grid: { left: 8, right: 16, top: 26, bottom: 6, containLabel: true },
      tooltip: { trigger: "axis" },
      legend: {
        right: 0, top: 0, itemWidth: 12, itemHeight: 8,
        textStyle: { color: textColor, fontSize: 11 },
      },
      xAxis: {
        type: "category",
        data: lastTrend.map(function (x) { return x.day; }),
        /* 柱状图必须 true：false 时柱子会压在刻度线上，第一根/最后一根被裁一半 */
        boundaryGap: true,
        axisLine: { lineStyle: { color: lineColor } },
        axisLabel: { color: textColor, fontSize: 11 },
        axisTick: { show: false },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: textColor, fontSize: 11 },
        splitLine: { lineStyle: { color: lineColor, type: "dashed" } },
      },
      /* ⚠ 2026-10-19 由**双折线改成双柱状**（产品经理的 P0-3）。
         原因：这份数据是**稀疏**的 —— 实测近 7 天里有 4 天完全没有流水。
         折线（尤其 smooth:true）会把"没有数据的那天"直接连过去，
         画出一条横跨全宽、带弧度的上扬曲线，读起来就是"突然爆量"；
         而事实上那几天是"没开工/没产生流水"。**0 高的柱子=明确"这天没有"，
         折线的斜边最容易被读成趋势** —— 这是同类数据里最容易骗人的画法。
         同时 boundaryGap 必须是 true（柱状图的类目轴要从刻度中间起，
         否则第一根和最后一根柱会被边框切掉一半）。 */
      series: [
        {
          name: "入库", type: "bar",
          data: lastTrend.map(function (x) { return num(x.inbound); }),
          itemStyle: { color: cssColor("--w-in") },
          barMaxWidth: 26, barGap: "12%",
        },
        {
          name: "出库", type: "bar",
          data: lastTrend.map(function (x) { return num(x.outbound); }),
          itemStyle: { color: cssColor("--w-out") },
          barMaxWidth: 26,
        },
      ],
    };
    var firstPaint = !chart.__wsPainted;
    chart.__wsPainted = true;
    chart.setOption(opt, { notMerge: firstPaint });
  }

  /* ---------------- 连接状态 ---------------- */

  function setConn(ok, msg) {
    var dot = $("wsDot");
    if (dot) dot.className = "ws-dot " + (ok ? "ok" : "bad");
    var t = $("wsConnText");
    if (t) t.textContent = msg;
  }

  function showWarn(on, msg) {
    var el = $("wsWarn");
    if (!el) return;
    el.classList.toggle("show", !!on);
    var t = $("wsWarnText");
    if (on && t) t.textContent = msg;
  }

  /* ---------------- 主加载 ---------------- */

  function load() {
    return fetch(API, {
      headers: { "Accept": "application/json" },
      credentials: "same-origin",
    })
      .then(function (r) {
        if (r.status === 401 || r.status === 403) {
          throw new Error("登录已失效，请重新登录");
        }
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (d) {
        renderKpi(d);
        renderWarehouses(d.warehouses);
        renderZoneHeat(d.zone_heatmap);
        renderOrderRings(d.orders);
        renderRecent(d.orders && d.orders.recent);
        renderTrend(d.trend);

        lastOkAt = new Date();
        setConn(true, "已连接 · " + fmtTime(lastOkAt.toISOString()));
        /* 恢复连接后主动收掉中断条 —— 否则它会一直挂着让人以为现在还是断的 */
        showWarn(false);
        var c = $("wsClock");
        if (c) c.textContent = fmtTime(d.updated_at || lastOkAt.toISOString());
      })
      .catch(function (e) {
        setConn(false, "数据中断");
        /* 保留旧数据 + 明确说"这是旧数据"。不清屏是刻意的：
           现场看到空白分不清"没库存"和"断网"。 */
        showWarn(true,
          "数据中断：" + (e && e.message ? e.message : "未知错误") +
          (lastOkAt ? "（屏上数据停留在 " + fmtTime(lastOkAt.toISOString()) + "）"
                    : "（还没有成功过）"));
      });
  }

  /* ---------------- 轮询 ---------------- */

  function startTimer(ms) {
    stopTimer();
    timer = setInterval(load, ms || POLL_MS);
  }
  function stopTimer() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  /* ---------------- 实时通道（SSE） ----------------
     2026-10-25：30 秒轮询 → 推送驱动。
     轮询**没有删掉**，而是降频成兜底：
       · 连上 → 定时器换成 SAFETY_MS（5 分钟），更新靠事件推
       · 断开 → 立刻回到 POLL_MS（30 秒），行为与改造前完全一致
     这样即使后端 SSE 挂了，这块屏也只是退回 30 秒刷新，不会变成"不刷新"。 */
  function refreshFromPush() {
    /* 隐藏的标签页不刷：大屏机常开好几个页面，切走的那个刷了也没人看；
       而且改造前隐藏时轮询是停的，这里不能偷偷把它打开。 */
    if (document.hidden) return;
    var now = Date.now();
    /* 节流 2 秒：一次采集可能连着推好几条（状态 + 报警），
       不节流会在一瞬间打出一串并发请求。 */
    if (now - lastPushAt < 2000) return;
    lastPushAt = now;
    load();
  }

  function startRealtime() {
    stopRealtime();
    if (!window.MESRealtime) {
      /* 模块没加载（旧缓存 / 被拦截）→ 保持 30 秒轮询，静默降级。
         这里**不能报错**：大屏的观众是一堵墙，没人能处理报错。 */
      return;
    }
    rt = window.MESRealtime.watch({
      topic: window.MESRealtime.TOPICS.equipment,
      onEvent: refreshFromPush,
      onStatus: function (ok) {
        startTimer(ok ? SAFETY_MS : POLL_MS);
      },
    });
  }

  function stopRealtime() {
    if (rt) { rt.close(); rt = null; }
  }

  /* 页面隐藏时停轮询：大屏机常开几个标签页，切走的还在拉数据纯属浪费。
     切回来立刻补一次 —— 屏幕可能离开视角很久，不能干等 30 秒。 */
  document.addEventListener("visibilitychange", function () {
    if (!started) return;
    if (document.hidden) {
      stopTimer();
    } else {
      load();
      startTimer();
    }
  });

  document.addEventListener("fullscreenchange", syncFullIcon);

  /* 时钟独立走：它不该跟着接口节奏（接口断了，"现在几点"仍然是有效信息） */
  function tickClock() {
    var el = $("wsClock");
    if (!el) return;
    var d = new Date();
    function p(x) { return x < 10 ? "0" + x : "" + x; }
    el.textContent = d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" +
      p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes()) +
      ":" + p(d.getSeconds());
  }

  /* ---------------- 对外入口 ---------------- */

  /* SPA 里切到本页时由 app.js 调用（独立页在 DOMContentLoaded 里自己调）。
     幂等：重复调用不会重复起定时器 —— 否则来回切页会攒出 N 个轮询。 */
  /* 画立库模型。canvas 尺寸变化（窗口缩放/全屏）后必须重画，
     否则会糊成拉伸的位图 —— 所以顺手挂了 resize 监听（只挂一次）。
     ------------------------------------------------------------------
     2026-10-21：底图从 Canvas 2D 2.5D 换成 Three.js 真 3D。
     优先级：3D（WebGL）→ 失败回退 2D（老工控机没有 WebGL 很常见）。
     为什么回退是"一层"而不是"一个 try/catch"：现场一台机器起不来 3D 就
     整块底图空白，比 2.5D 还糟 —— 降级路径必须真的能用，不能只是不报错。 */
  function drawTwin() {
    if ($('wmsScreen') && $('wmsScreen').dataset.importedActive === '1') return;
    /* 常驻诊断（现场排障用，成本是一次自增）：
       window.__wsTwinWhy 记录"最近一次底图为什么画成那样"：
         no-dom      → 画布还没渲染/尺寸为 0
         3d          → 走的是 WebGL 3D
         2d-nowebgl  → WebGL 建不起来，已放弃（不会重试）
         2d-waiting  → 3D 模块还没到，先用 2D 顶着，重试中
       大屏挂墙上没人开控制台，出问题只能靠一行可读的原因，不能靠猜。 */
    var cv2 = $("wsTwinCanvas");
    var cv3 = $("wsTwin3dCanvas");
    var wrap = document.querySelector("#wmsScreen .ws-twin-wrap");
    window.__wsTwinDraw = (window.__wsTwinDraw || 0) + 1;

    /* ⚠ 尺寸必须量**容器**，不能量 2D 画布。
       踩过的坑：.use3d 一开，2D 画布就 display:none、宽高归零，
       于是"画布宽度为 0 就据画"这条守卫把之后每一次重画都挡在门外 ——
       表现是切主题时 3D 不变色、窗口缩放不重排，而且一声不响。
       容器 .ws-twin-wrap 在任何模式下都是实尺寸，才是可靠判据。 */
    if (!wrap || !cv2 || !wrap.getBoundingClientRect().width) {
      window.__wsTwinWhy = "no-dom";
      scheduleTwinUpgrade();
      return;
    }

    /* ---- 3D 优先（2026-10-31 换成"立库 3D 视图"同一个渲染内核） ----
       模型从 `ws_twin3d.js`（旧的参数化三层架子）换成 `ws_asrs_scene.js` +
       `asrs_scene.js` 内核：与 /app/asrs-3d/ 是**同一份渲染**，所以两块屏
       长出来的是同一个东西（用户原话："用立库3D视图里的这个模型替换掉
       仓库大屏中间的这个模型"）。
       __wsTwin3dDead：create() 失败过就**别再建**。老工控机上 WebGL 不可用是
       确定性事实，每 300ms 重建一次场景只会白白吃 CPU，还会把控制台刷满。
       （变量名沿用旧名：它只是"这个分支已经判死"的标志，改名会让别处 grep 断掉。） */
    if (!window.__wsTwin3dDead && window.WsAsrsScene && cv3 && cv3.isConnected) {
      if (!window.__wsTwin3dOk) {
        window.__wsTwin3dOk = window.WsAsrsScene.create(cv3, {
          /* 点中格口 → 复用既有的部件卡片（位置计算那套几何还留着）。
             大屏是触摸屏，点一下就该看到"这格是什么"，不该只有高亮。 */
          onPick: function (cell, index, xy) {
            /* 整片未建档的库（四向库）：不是"点空了"，而是这库没有格口数据可点。
               给一句话说明"为什么点不出东西、去哪看逐格"，比静默好。 */
            if (!cell && xy && xy.reason === 'unregistered') {
              showTwinPop({
                title: '该库未落库位主数据',
                rows: [
                  ['说明', '整库没有建档格口，只能按"每层一块整板"显示'],
                  ['逐格详情', '请到「库位网格」页查看'],
                ],
              }, xy.x, xy.y);
              return;
            }
            if (!cell) { hideTwinPop(); return; }   /* 点空白 = 关卡片 */
            showTwinPop(asrsCellInfo(cell), xy && xy.x, xy && xy.y);
          },
          /* 首次取数就失败（接口 500/403）：别留一块空舞台，退回 2D。
             轮播中途失败不清屏 —— 屏幕上还留着上一座库，比切成空白强。 */
          onFail: function () {
            window.__wsTwin3dDead = true;
            window.__wsTwin3dOk = false;
            var w = document.querySelector("#wmsScreen .ws-twin-wrap");
            if (w) w.classList.remove("use3d");
            drawTwin();
          },
        });
      }
      if (window.__wsTwin3dOk) {
        window.__wsTwinWhy = "3d";
        wrap.classList.add("use3d");
        /* 交互（拖动/滚轮/点选）在**内核里**：它 interactive:true 时自带 OrbitCam，
           这里再绑一份就双份响应。所以本分支只负责建、换主题、改尺寸。 */
        window.WsAsrsScene.setTheme(isDark());  // token 从大屏容器读，入参只为签名兼容
        window.WsAsrsScene.resize();
        bindTwinResize();
        return;
      }
      window.__wsTwin3dDead = true;
    }

    /* ---- 回退 2D ---- */
    window.__wsTwinWhy = window.__wsTwin3dDead
      ? (window.__wsAsrsWhy ? "2d-" + window.__wsAsrsWhy : "2d-nowebgl")
      : "2d-waiting";
    wrap.classList.remove("use3d");
    if (window.AsrsModel) window.AsrsModel.draw(cv2, isDark() ? "dark" : "light");
    bindTwinResize();
    scheduleTwinUpgrade();   // 3D 还没到就排一次升级（详见函数注释）
  }

  /* 3D 模块是 ES module，得先把 655KB 的 three 拉下来，执行时机**不确定**；
     而 `wstwin3dready` 事件只派发一次 —— 如果它派发时 SPA 还没把 #wmsScreen
     渲染出来（实测就是这种情况：事件在 Alpine 建视图之前就到了），
     这一枪就永久打空，底图再也升不到 3D。
     所以补一个**有界轮询**：最多 20 次 × 300ms（6 秒），成功/放弃/不可用都停。
     为什么不用 setInterval 常驻：这是"升级"不是"轮询数据"，成功了就该停，
     常驻定时器在 7×24 大屏上一定会被忘记关掉。 */
  var upgradeTries = 0;
  function scheduleTwinUpgrade() {
    if (window.__wsTwin3dOk || window.__wsTwin3dDead) return;
    if (window.__wsTwinUpT || upgradeTries >= 20) return;
    window.__wsTwinUpT = setTimeout(function () {
      window.__wsTwinUpT = null;
      upgradeTries += 1;
      var cv3 = $("wsTwin3dCanvas");
      if (window.WsAsrsScene && cv3 && cv3.isConnected) { drawTwin(); return; }
      scheduleTwinUpgrade();
    }, 300);
  }

  /* resize 监听只挂一次（SPA 里来回切页会反复调用 drawTwin） */
  function bindTwinResize() {
    if (window.__wsTwinResize) return;
    window.__wsTwinResize = true;
    window.addEventListener("resize", function () { drawTwin(); });
    /* 2026-10-21：模型改成"铺满舞台当背景"之后，它的大小不再由固定 px 决定，
       而是由 .ws-stage 的布局结果决定 —— 进页那一瞬间 stage 可能还没量出高度，
       只靠 window.resize 也不会在布局完成时触发。
       所以给舞台挂 ResizeObserver：容器一变就重画（防抖 120ms）。 */
    var host = document.querySelector("#wmsScreen .ws-stage");
    if (host && window.ResizeObserver) {
      window.__wsTwinRO = new ResizeObserver(function () {
        if (window.__wsTwinT) clearTimeout(window.__wsTwinT);
        window.__wsTwinT = setTimeout(drawTwin, 120);
      });
      window.__wsTwinRO.observe(host);
    }
  }

  /* 拆 3D：SPA 切页时释放显存（大屏 7×24 常驻，显存只涨不落一定会崩）。
     释放完**必须换一张新画布**：renderer.dispose() 不会让 canvas 丢掉已获得的
     webgl context，下一轮再 new WebGLRenderer 撞上同一张"带旧 context"的画布，
     行为随浏览器而异（有的直接黑屏）。cloneNode 造一张干净的最省心。 */
  function teardownTwin3d() {
    if (window.__wsTwinUpT) { clearTimeout(window.__wsTwinUpT); window.__wsTwinUpT = null; }
    upgradeTries = 0;
    window.__wsTwin3dDead = false;   // 下次进页重判（换机器/更新驱动后可能就好了）
    if (!window.__wsTwin3dOk) return;
    /* dispose 会停掉轮播定时器 + 释放 geometry/material/renderer（内核实现）。
       大屏 7×24 常驻，显存只涨不落一定会崩 —— 这条路径必须留着。 */
    try { window.WsAsrsScene.dispose(); } catch (e) { /* 已经释放过，忽略 */ }
    var cv3 = $("wsTwin3dCanvas");
    if (cv3 && cv3.parentNode) cv3.parentNode.replaceChild(cv3.cloneNode(false), cv3);
    window.__wsTwin3dOk = false;
    var wrap = document.querySelector("#wmsScreen .ws-twin-wrap");
    if (wrap) wrap.classList.remove("use3d");
  }

  /* 新 3D 适配层是 ES module，用**动态 import** 加载（而不是模板里加
     `<script type="module">`）：独立页外壳 templates/app/wms_screen.html 不在本轮
     改动范围，而 mount() 里已有同样的先例（warehouse_scene.js），版本号复用本脚本
     的 ?v= 即可。加载完成 → 挂到 window.WsAsrsScene → 补画一次。
     （旧的 `wstwin3dready` 事件随 ws_twin3d.js 一起退役，不再监听。） */
  var asrsLoad = 0;            /* 0=未开始 1=加载中 2=就绪 3=失败 */
  function loadAsrsAdapter() {
    if (asrsLoad) return;
    asrsLoad = 1;
    var self = document.querySelector('script[src*="/js/wms_screen.js"]');
    var ver = self ? new URL(self.src, location.href).search : '';
    import('/static/js/ws_asrs_scene.js' + ver).then(function (mod) {
      asrsLoad = 2;
      window.WsAsrsScene = mod.WsAsrsScene || mod.default || mod;
      if (window.WmsScreen && $("wmsScreen")) drawTwin();
    }).catch(function () {
      asrsLoad = 3;
      window.__wsAsrsWhy = "loadfail";
      if (window.WmsScreen && $("wmsScreen")) drawTwin();
    });
  }
  loadAsrsAdapter();

  window.WmsScreen = {
    mount: function () {
      applyTheme();
      syncFullIcon();
      tickClock();
      if (started) { load(); if (!rt) startRealtime(); return; }
      started = true;
      var sceneRoot = $('wmsScreen'), generation = ++importedGeneration;
      sceneRoot.addEventListener('wsimportedscene', teardownTwin3d);
      var sceneScript = document.querySelector('script[src*="/js/wms_screen.js"]');
      var sceneVersion = sceneScript ? new URL(sceneScript.src, location.href).search : '';
      import('/static/js/warehouse_scene.js' + sceneVersion).then(function(module){
        if (generation === importedGeneration && sceneRoot.isConnected) importedCleanup = module.mount(sceneRoot);
      }).catch(function(){var el=$('wsSceneStatus');if(el)el.textContent='导入场景加载器不可用；保留参数化示意';});

      var themeBtn = $("wsThemeBtn");
      if (themeBtn) themeBtn.addEventListener("click", toggleTheme);
      var fullBtn = $("wsFullBtn");
      if (fullBtn) fullBtn.addEventListener("click", toggleFullscreen);

      load();
      startTimer();
      startRealtime();
      if (!window.__wsClockTimer) {
        window.__wsClockTimer = setInterval(tickClock, 1000);
      }
    },
    unmount: function () {
      importedGeneration++;
      if(importedCleanup){importedCleanup();importedCleanup=null;}
      /* 离开本页要停轮询：SPA 里页面切换不刷新浏览器，
         不停的话每进一次大屏就多一个 30 秒定时器，越用越慢。
         SSE 连接同理要关 —— 否则每次进出一趟就多挂一条长连接。 */
      stopTimer();
      stopRealtime();
      /* 自动滚动的 RAF 同理：不停就是十个循环抢着改 scrollTop */
      autoScrollStop();
      /* 时钟是 window 级单例（mount 里 if (!window.__wsClockTimer) 只建一次），
         但 unmount 以前没清 —— 离开大屏后它仍按 1Hz 跑，tickClock 靠元素不在早退。
         这里显式清掉并置 null，下次 mount 重新建一个，重复进出不会叠加（2026-10-29）。 */
      if (window.__wsClockTimer) {
        clearInterval(window.__wsClockTimer);
        window.__wsClockTimer = null;
      }
      teardownTwin3d();   // 显存也要还（WebGL 资源 GC 管不到）
      started = false;
    },
    /* 排障探针：自动滚动与趋势图尺寸的**内部状态**。
       为什么需要：这两样都是"看不见的状态"（RAF 还在跑吗？暂停标志卡住了吗？
       画布现在多大？）。没有它，出问题只能靠猜，而"猜着改"在本项目已经
       制造过假绿（见 MEMORY 里的验证纪律）。验收脚本也读它。 */
    debug: function () {
      var el = autoScroll.el;
      var c = $("wsChart");
      var cv = c ? c.querySelector("canvas") : null;
      return {
        autoScroll: {
          raf: autoScroll.raf,
          paused: autoScroll.paused,
          wait: Math.round(autoScroll.wait),
          atEnd: autoScroll.atEnd,
          connected: !!(el && el.isConnected),
          scrollTop: el ? Math.round(el.scrollTop) : null,
          pos: autoScroll.pos === null ? null : Math.round(autoScroll.pos * 10) / 10,
          overflow: el ? Math.round(el.scrollHeight - el.clientHeight) : null,
          /* 缓存值与"布局重读次数"（2026-10-29 加）：验收脚本可以断言
             measures 不随帧数增长 —— 它涨说明又在每帧读布局了。 */
          maxY: Math.round(autoScroll.maxY),
          shownTop: Math.round(autoScroll.shownTop),
          measure: !!autoScroll.measure,
          measures: autoScroll.measures,
          restarts: autoScroll.restarts,
        },
        chart: c ? {
          elW: c.clientWidth, elH: c.clientHeight,
          cvW: cv ? cv.width : 0, cvH: cv ? cv.height : 0,
        } : null,
      };
    },
  };

  /* 独立页：DOM 就绪后自启（SPA 里由 app.js 显式 mount，这里不重复） */
  function autoMount() {
    if (!$("wmsScreen")) return;
    /* 判断"是不是独立页"：SPA 里 #wmsScreen 是 Alpine 渲染出来的，
       脚本执行时还不存在；而独立页里它已经在 DOM 中。 */
    window.WmsScreen.mount();
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", autoMount);
  } else {
    autoMount();
  }
})();
