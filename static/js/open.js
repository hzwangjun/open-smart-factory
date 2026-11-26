/* =====================================================================
   open.js —— 开放平台 / IoT 接入（/app/open/）
   ---------------------------------------------------------------------
   独立 IIFE + 原生 JS + fetch，**不引入任何前端依赖**，也不碰 app.js。
   与本文件配套的页面是 templates/app/open.html（不 extends base.html）。

   ## 这一页到底在干什么
   把"接一台设备/接一个上游系统"从**改代码**变成**填表单**：
     网关   谁能连上设备（host/port/协议/口令，口令只写不回显）
     设备   哪台设备、用什么物模型、地址是什么、要不要挂到机台
     物模型 这台设备有哪些属性（identifier/类型/单位/上下限/枚举）
     北向   对方系统 -> 接口 -> 字段映射，并能"试运行"看映射结果

   ## 三条必须遵守的展示约束
   1) 顶部常驻「演示模式」提示 + 后端数据时间戳（不用客户端时间：
      两台机器时钟不一致时同一张页面会出现两个时间）。
   2) 探活与 dry-run 的结果里 `demo_mode=true`，弹窗与结果区**必须**显示
      "未真实连接/未真实发送"，否则用户会以为真连上了 PLC / 真调了 WMS。
   3) 接口报错一律在页面内可读地展示（错误横幅 + 重试），不白屏、不 alert。

   ## 数据契约
   列表接口是 DRF 分页响应 {count, results[]}；错误经 common.api 的统一信封
   {code, message, detail}。所以取列表统一走 listOf()，报错统一取 message。

   ## 写入
   全部走 JSON + X-CSRFToken（Session 认证下 DRF 会强制 CSRF）。
   写成功后**重新拉取**再渲染，不做本地乐观更新 —— 后端可能补显示字段
   （display/endpoint/device_count），前端自己拼一份必然与后端分叉。
   ===================================================================== */
(function () {

  /* =====================================================================
     可重复初始化（SPA 需要）
     ---------------------------------------------------------------------
     独立页：DOMContentLoaded 时跑一次（元素就在那儿）。
     SPA：base.html 的 x-if="view==='open'" 每次切进来都会**销毁重建 DOM**，
          DOMContentLoaded 不会再触发 —— 如果不暴露一个可重复调用的入口，
          表现就是"第一次进去有数据、切走再回来一片空白"。

     所以这里有两条硬要求：
       1) 暴露 window.openPageInit()，可被反复调用；
       2) 每次调用先 **teardown()**：清掉自己的定时器与 document 级监听。
          否则反复进出会累积多个 setInterval（请求越来越多、越来越卡），
          而界面上完全看不出来。
     元素级监听（el(...).onclick / addEventListener）不需要清理：
     那些元素随 DOM 一起被销毁，新 DOM 会重新绑。 */
  var TIMERS = { clock: null, refresh: null, guard: null };
  var ON_KEYDOWN = null;
  /* ⚠ 这里原来有一个 `var INITED = false` / `INITED = true` 的"已初始化"旗标，
     用来守一些只该跑一次的活儿。它从来没被读过（写了两处、读零处），
     但它的存在很危险：任何人只要顺手写一个 `if (INITED) return;`，
     "进入即重置筛选"就会被跳过 —— 而筛选残留正是用户**报过两次**的那个 bug。
     所以它不是"暂时没用"，而是"等着被误用的坑"：删掉，并让 smoke 断言它不存在。 */

  function teardown() {
    if (TIMERS.clock) { clearInterval(TIMERS.clock); TIMERS.clock = null; }
    if (TIMERS.refresh) { clearInterval(TIMERS.refresh); TIMERS.refresh = null; }
    if (TIMERS.guard) { clearInterval(TIMERS.guard); TIMERS.guard = null; }
    if (ON_KEYDOWN) { document.removeEventListener("keydown", ON_KEYDOWN); ON_KEYDOWN = null; }
  }

  /* 容器还在不在？
     为什么每个回调都要问这一句：SPA 里 x-if 切走会**直接销毁 #openPage**，
     但定时器（1s 时钟 / 30s 统计刷新）还活着 —— 回调里 `el("clock").textContent = ...`
     会拿到 null 并抛 TypeError：'Cannot set properties of null'。
     用户看不见（控制台报错），但**每次切走都会每秒刷一条**。
     两层防护：① 这里兜底；② 切 view 时由外壳主动调 window.openPageTeardown()。 */
  function alive() { return !!document.getElementById("openPage"); }
  /* 外壳（base.html 的 $watch）在离开 open 页时调它 —— 见 base.html 根节点 x-init */
  window.openPageTeardown = teardown;
  "use strict";

  var B = "/api/v1/open";
  var LS_MODE = "mesMode";           /* 与主应用/大屏共用同一个明暗 key */
  var CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

  var el = function (id) { return document.getElementById(id); };

  /* ---------- 状态色（与全站语义一致，只有三种） ---------- */
  var STATUS_META = {
    online:  { label: "在线", cls: "ok" },
    offline: { label: "离线", cls: "err" },
    unknown: { label: "未知", cls: "idle" }
  };

  var S = {
    enums: null,
    summary: null,
    gateways: [], devices: [], thingModels: [], systems: [], apis: [],
    machines: [],
    tab: "north", direction: "north", mainTab: "north", southSection: "south_system", simTask: null,
    /* ---- 筛选条件：这里是**镜像**，不是真值 ----
       真值在 DOM（#gwKw / #devKw / #gwProtocol / #devStatus / #devGateway），
       由 readFilters() 在每次请求前读一次并写回这里。
       为什么不让 S 当真值（2026-10 第一版的做法，用户 2026-11 又报了一次）：
         ① 输入框是 DOM 的一部分，x-if 重建时会新建一个空的；
         ② S 是模块级变量，重建 DOM 不影响它 —— 两者生命周期不同，
            于是"框里空着、列表被筛空"和"框里有字、列表是全量"两种谎言都会出现；
         ③ 更狠的是还有**第三方写入者**：浏览器密码管理器会把保存的登录名
            admin 填进页面第一个文本框（本页 #gwKw），而且会派发 input 事件 ——
            一次写入就把 S 变成 "admin"，3 个网关全被筛掉，用户完全不知道为什么。
       现在请求参数、空态文案、输入框显示三者只认一个来源，不可能互相打脸。 */
    gwKw: "", gwProtocol: "",
    devKw: "", devStatus: "", devGateway: "",
    tmSel: null,          /* 选中的物模型 id */
    nbSys: null,          /* 选中的北向系统 id */
    nbApi: null,          /* 选中的北向接口 id */
    dryResult: null
  };

  /* ==================== 小工具 ==================== */
  function esc(v) {
    if (v === null || v === undefined) return "";
    return String(v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function attr(v) { return esc(v); }
  function listOf(body) {
    if (!body) return [];
    if (Array.isArray(body)) return body;
    if (Array.isArray(body.results)) return body.results;
    if (Array.isArray(body.data)) return body.data;
    return [];
  }
  function badge(status) {
    var m = STATUS_META[status] || { label: status || "-", cls: "idle" };
    return '<span class="badge ' + m.cls + '">' + esc(m.label) + "</span>";
  }
  /* 数据质量位（四档，后端 openplatform/quality.py 派生）
     ---------------------------------------------------------------------
     为什么不能再用 status 一个字段表达"能不能用"：
       第三方采集超时后属性**保持上次的值**（不是变 null），设备的 status 也
       停在最后一次成功的 online。于是"网关断了 7 天"在表格里是一片绿。
       quality 是**时间的函数**（网关断 → 整网关子设备 BAD），只有它能说清
       "这个值此刻可不可信"。

     四档的显示口径（与 docs/twin_data_quality.md 一致）：
       GOOD       可信
       STALE      延迟 Ns     —— 超过采集周期 3 倍未更新，值还是"真值"但旧
       BAD        不可信      —— 网关离线，**不该显示数值**
       UNCERTAIN  未知        —— 从没采到过 / 没有时间基准
     四档都带 title=quality_reason：徽标只有两三个字，原因（"网关「制袋车间
     Modbus 网关」心跳已停 7 天 6 小时"）必须能就地读到，不能逼人去翻日志。

     关于 GOOD 的 reason：后端在 GOOD 时给空串（正常态不写原因），
     所以这里补一句自解释的话 —— 空的 title 等于没有提示。 */
  function qualityBadge(d) {
    var q = d ? d.quality : null;
    var reason = (d && d.quality_reason) || "";
    var age = d ? d.quality_age_sec : null;
    if (q === "GOOD") {
      return '<span class="badge ok" title="' +
        attr(reason || "数据在采集周期内，可放心使用") + '">可信</span>';
    }
    if (q === "STALE") {
      /* age 为 null 时只写「延迟」：宁可少一个数字，也不显示 "延迟 nulls"。
         数字过 humanAge：`延迟 2407s` 要人自己去除，`延迟 40 分钟` 不用。
         同一页的横幅已经用 humanAge 了，两处口径必须一样。 */
      var hasAge = age !== null && age !== undefined && isFinite(age);
      return '<span class="badge warn" title="' +
        attr(reason || "数据超过采集周期的 3 倍未更新") + '">延迟' +
        (hasAge ? " " + esc(humanAge(Number(age))) : "") + "</span>";
    }
    if (q === "BAD") {
      return '<span class="badge err" title="' +
        attr(reason || "所属网关已离线，这个值不可信") + '">不可信</span>';
    }
    if (q === "UNCERTAIN") {
      return '<span class="badge idle" title="' +
        attr(reason || "还没有可用的时间基准，值不参与判断") + '">未知</span>';
    }
    /* quality 为 null = 后端没给（字段没上线 / 老版本接口）：
       显示破折号，而不是猜一个"可信"—— 猜错就是又一次说谎。 */
    return '<span class="muted">—</span>';
  }
  /* 秒 → 人话（"7.3 天" / "36 小时" / "12 分钟"）。
     为什么不直接显示秒数：6 位数的 628478 秒没人能一眼读出量级，
     而项目经理要在早会上把它念出来。
     ⚠ 任何非法输入（null / NaN / 负数）都必须返回 ""，让调用方**省略整句**：
       页面上出现 "NaN 天" 比不显示时长更糟（用户会当成数据坏了）。 */
  function humanAge(sec) {
    /* null / undefined / "" 必须先挡掉：Number(null) === 0，
       不挡就会把"没有时间基准"说成"断了 0 秒"（反过来说还更糟）。 */
    if (sec === null || sec === undefined || sec === "") return "";
    var s = Number(sec);
    if (!isFinite(s) || s < 0) return "";
    if (s < 90) return Math.round(s) + " 秒";
    if (s < 5400) return Math.round(s / 60) + " 分钟";
    if (s < 172800) return Math.round(s / 3600) + " 小时";
    return (s / 86400).toFixed(1) + " 天";
  }
  function dash(v) {
    return (v === null || v === undefined || v === "") ? '<span class="muted">—</span>' : esc(v);
  }
  function jsonText(v) {
    try { return JSON.stringify(v === undefined ? null : v, null, 2); }
    catch (e) { return String(v); }
  }
  function parseJsonInput(text, label) {
    var t = (text || "").trim();
    if (!t) return {};
    try { return JSON.parse(t); }
    catch (e) { throw new Error(label + " 不是合法 JSON：" + e.message); }
  }
  function toast(msg, kind) {
    var box = el("toast");
    box.className = "toast " + (kind || "info");
    el("toastText").textContent = msg;
    box.hidden = false;
    clearTimeout(box._t);
    box._t = setTimeout(function () { box.hidden = true; }, kind === "err" ? 7000 : 4200);
  }

  /* ==================== 请求层 ==================== */
  function req(path, opts) {
    opts = opts || {};
    var method = opts.method || "GET";
    var init = {
      method: method,
      credentials: "same-origin",
      headers: { "Accept": "application/json" }
    };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    if (method !== "GET" && method !== "HEAD") {
      init.headers["X-CSRFToken"] = CSRF;
    }
    return fetch(path, init).then(function (r) {
      return r.text().then(function (text) {
        var body = null;
        if (text) { try { body = JSON.parse(text); } catch (e) { body = null; } }
        if (!r.ok) {
          var msg = (body && (body.message || body.detail)) || ("请求失败 HTTP " + r.status);
          var err = new Error(msg);
          err.status = r.status;
          err.body = body;
          throw err;
        }
        return body;
      });
    });
  }
  function qs(obj) {
    var parts = [];
    Object.keys(obj).forEach(function (k) {
      if (obj[k] !== "" && obj[k] !== null && obj[k] !== undefined) {
        parts.push(encodeURIComponent(k) + "=" + encodeURIComponent(obj[k]));
      }
    });
    return parts.length ? "?" + parts.join("&") : "";
  }

  /* =====================================================================
     筛选状态层（2026-11 第二次修同一个用户报障）
     ---------------------------------------------------------------------
     用户原话两次：「开放平台/网关 的搜索过滤条件还是默认有 admin」。
     第一次（2026-10）的判断是对的 —— admin 是浏览器把登录名填进页面第一个
     文本框进来的 —— 但解法只有一行 `autocomplete="off"`。那只是一个**提示**，
     浏览器完全可以不理；而且这个页面里还有一个 type=password（上报令牌
     #ingestToken），浏览器据此把整页当登录表单，正好有理由去填。

     所以这一层不再靠"求浏览器别填"，而是靠三条**自己说了算**的规则：

     R1 只有一个所有者：筛选真值在 DOM。请求参数、空态文案、输入框显示
        全部经过 readFilters()，S 上的四个字段只是镜像。任何一方想"自己记一份"
        都会重新打开这个 bug（这正是第一版 S.gwKw 的问题）。
     R2 只有人能造出筛选：FILTER_TOUCHED[页签] 为 false 时（用户还没碰过这一页
        的筛选控件），输入框里的任何非空值都不当真 —— 直接清掉。
        这条不依赖"写入者有没有派发事件"：自动填充派发事件也好、只写 value 也好，
        结果一样。**这是让 bug 结构性不可能发生的那一条。**
     R3 写值必须带焦点：input 事件里 `document.activeElement !== input` 的，
        不是人打的字（人打字之前不可能不聚焦），丢弃且连请求都不发。

     顺带把"进入即重置"从"某一处顺手清一下"变成唯一实现 resetFilters()，
     由 boot / pageshow(bfcache) / clearFilters 共用 —— 三处各写一遍必然会漂。
     ===================================================================== */
  var FILTER_TOUCHED = { gw: false, dev: false };

  /* 页签 → 控件 id。加新的筛选控件只改这张表，别在业务函数里散着写 id 字符串。 */
  var FILTER_SPEC = {
    gw: { kw: "gwKw", selects: ["gwProtocol"] },
    dev: { kw: "devKw", selects: ["devStatus", "devGateway"] }
  };

  function domStr(id) {
    var n = el(id);
    return n ? String(n.value || "").trim() : "";
  }

  /* 读真值（顺带刷新 S 镜像）。**所有**筛选参数都必须从这里来。 */
  function readFilters(which) {
    var spec = FILTER_SPEC[which];
    var out = { kw: domStr(spec.kw) };
    if (out.kw && !FILTER_TOUCHED[which]) {
      /* R2：没人碰过这一页的筛选，框里却有字 → 不是人填的（浏览器自动填充 /
         bfcache 复原 / 别的脚本）。清掉并留一条可查的痕迹：
         这类"看不见的筛选"正是用户两次报障时说不出原因的东西。 */
      var n = el(spec.kw);
      if (n) n.value = "";
      if (window.console && console.warn) {
        console.warn("[open] 忽略非用户输入的筛选词「" + out.kw +
          "」（浏览器自动填充/页面恢复），已清空：" + spec.kw);
      }
      out.kw = "";
    }
    spec.selects.forEach(function (id) { out[id] = domStr(id); });
    if (which === "gw") { S.gwKw = out.kw; S.gwProtocol = out.gwProtocol; }
    else { S.devKw = out.kw; S.devStatus = out.devStatus; S.devGateway = out.devGateway; }
    return out;
  }

  /* 把筛选归零：DOM 与镜像一起清，TOUCHED 一起清。
     `which` 省略 = 两个页签都清（进入页面 / 离开页面）。 */
  function resetFilters(which) {
    (which ? [which] : ["gw", "dev"]).forEach(function (k) {
      var spec = FILTER_SPEC[k];
      FILTER_TOUCHED[k] = false;
      if (k === "gw") { S.gwKw = ""; S.gwProtocol = ""; }
      else { S.devKw = ""; S.devStatus = ""; S.devGateway = ""; }
      [spec.kw].concat(spec.selects).forEach(function (id) {
        var n = el(id);
        if (n) n.value = "";
      });
    });
  }

  /* 搜索框接线：防抖取数 + R3 焦点守卫。
     注意这里**不再写 S.gwKw** —— 输入框就是真值，写第二份等于把 bug 请回来。 */
  function bindFilterInput(inputId, which, reload) {
    var n = el(inputId);
    if (!n) return;
    /* 用户碰过就算"这一页的筛选归他"：点、聚焦、按键任意一种都算。
       为什么不在这里加 readonly 挡自动填充：Playwright/自动化 fill() 对
       readonly 元素直接报错，会把别人的验收脚本弄红；而 R2/R3 两条已经把
       自动填充的效果挡死了，不需要动可编辑性。 */
    var claim = function () { FILTER_TOUCHED[which] = true; };
    ["focus", "pointerdown", "keydown"].forEach(function (ev) {
      n.addEventListener(ev, claim);
    });
    n.oninput = debounce(function (e) {
      if (document.activeElement !== n) {
        /* R3：没焦点的事件不是人打的字（自动填充/脚本写入）。
           清掉、不给它变成筛选的机会，也不发请求 —— 发了就等于承认它。 */
        n.value = "";
        FILTER_TOUCHED[which] = false;
        return;
      }
      FILTER_TOUCHED[which] = true;
      reload().catch(function (er) { toast(er.message, "err"); });
    }, 260);
  }

  /* 下拉筛选（协议/状态/网关）：用户改一次就 claim 一次，读值一律走 readFilters。 */
  function bindFilterSelect(selectId, which, reload) {
    var n = el(selectId);
    if (!n) return;
    n.onchange = function () {
      FILTER_TOUCHED[which] = true;
      reload().catch(function (er) { toast(er.message, "err"); });
    };
  }

  /* ==================== 数据加载 ==================== */
  function loadEnums() {
    return req(B + "/enums/").then(function (b) { S.enums = b; });
  }
  function loadSummary() {
    return req(B + "/summary/").then(function (b) {
      S.summary = b;
      paintSummary();
    });
  }
  function loadGateways() {
    /* 筛选条件现读 DOM（见筛选状态层的 R1）：请求发出去的 kw 一定等于
       用户此刻在框里看到的字，不会有一份"看不见的 S"在背后加条件。 */
    var f = readFilters("gw");
    return req(B + "/gateways/" + qs({ kw: f.kw, protocol: f.gwProtocol }))
      .then(function (b) {
        S.gateways = listOf(b);
        paintGateways();
        /* 横幅同时依赖网关与设备两边，所以两个加载链的链尾都要重算一次 ——
           少算一次的表现是"切到设备 tab 后横幅还是旧数字"。 */
        paintCascade();
      });
  }
  function loadDevices() {
    var f = readFilters("dev");
    return req(B + "/devices/" + qs({
      kw: f.kw, status: f.devStatus, gateway: f.devGateway
    })).then(function (b) {
      S.devices = listOf(b);
      paintDevices();
      paintCascade();
    });
  }
  function loadThingModels() {
    return req(B + "/thing-models/").then(function (b) {
      S.thingModels = listOf(b);
      if (!S.tmSel && S.thingModels.length) S.tmSel = S.thingModels[0].id;
      paintThingList();
      paintThingDetail();
    });
  }
  function loadSystems() {
    var direction = S.direction, seq = S.systemLoadSeq = (S.systemLoadSeq || 0) + 1;
    return req(B + "/northbound/systems/" + qs({business_direction:direction})).then(function (b) {
      if (seq !== S.systemLoadSeq || direction !== S.direction) return;
      S.systems = listOf(b);
      if (!S.systems.some(function(x){return x.id === S.nbSys;})) { S.nbSys = S.systems.length ? S.systems[0].id : null; S.nbApi = null; }
      paintSystems();
      paintApis();
      paintApiDetail();
    });
  }
  function loadApis() {
    var direction = S.direction, seq = S.apiLoadSeq = (S.apiLoadSeq || 0) + 1;
    return req(B + "/northbound/apis/" + qs({business_direction:direction})).then(function (b) {
      if (seq !== S.apiLoadSeq || direction !== S.direction) return;
      S.apis = listOf(b);
      paintApis();
      paintApiDetail();
    });
  }
  function loadMachines() {
    /* 复用 mdm 的免分页端点（130 台一次拉完）。失败不影响主流程：
       没有机台可选时，设备表单的"关联机台"下拉只有"不关联"一项。 */
    return req("/api/v1/mdm/machines/all/").then(function (b) {
      S.machines = listOf(b);
    }).catch(function () { S.machines = []; });
  }

  /* ==================== 顶部：统计 + 时钟 ==================== */
  var STAT_SPECS = [
    { key: "gateways", label: "网关", icon: "router", sub: function (c) {
        return "在线 " + c.gateways_online; }, cls: "ok" },
    { key: "thing_models", label: "物模型", icon: "schema", sub: function () {
        return "属性模板"; } },
    /* 南向设备卡的副标题走**质量口径**，不走 status（2026-10-26 收尾决定）。
       为什么必须换：原来写「在线 10 / 离线 1」，而表格里 2 台状态列是
       「在线（网关断）」—— 同一屏上两个数字互相打架，运维当场会问
       "到底 10 台在线还是 8 台在线"。这正是本轮要消灭的那种矛盾。
       为什么用可信/不可信而不是在线/离线：`status` 是设备最后一次上报的旧事实
       （网关断了它不会自动翻），`quality` 才是"此刻能不能用"。
       口径：可信 = quality GOOD；不可信 = quality != GOOD（STALE+BAD+UNCERTAIN），
       与 summary 的 `devices_untrusted` 同一个数，页面里只有一个真相。
       `devices_online / devices_offline` 仍留在接口里，只是不再上这张卡。 */
    { key: "devices", label: "南向设备", icon: "precision_manufacturing",
      sub: function (c) {
        return "共 " + c.devices + " 台 · 可信 " +
          (c.devices - (c.devices_untrusted || 0)) + " / 不可信 " +
          (c.devices_untrusted || 0);
      },
      cls: "ok" },
    { key: "devices_linked_machine", label: "已挂机台", icon: "link",
      sub: function (c) { return "共 " + c.devices + " 台设备"; } },
    { key: "datapoints", label: "数据点", icon: "sensors",
      sub: function () { return "只留最新值"; } },
    { key: "northbound_apis", label: "系统接口", icon: "api",
      sub: function (c) { return "全部方向 · " + c.northbound_systems + " 个系统 · " + c.field_mappings + " 条映射"; },
      cls: "warn" }
  ];

  function paintSummary() {
    var box = el("stats");
    var sm = S.summary;
    if (!sm) { box.innerHTML = ""; return; }
    var c = sm.counts || {};
    box.innerHTML = STAT_SPECS.map(function (spec) {
      var v = c[spec.key] === undefined ? 0 : c[spec.key];
      var sub = spec.sub ? spec.sub(c) : "";
      return '<div class="stat ' + (spec.cls || "") + '">' +
        '<div class="k"><i class="ms">' + spec.icon + "</i>" + esc(spec.label) + "</div>" +
        '<div class="v">' + esc(v) + (sub ? "<small>" + esc(sub) + "</small>" : "") + "</div>" +
        "</div>";
    }).join("");

    /* ⚠ 2026-10-26 收尾：**删掉**了临时加的「不可信设备」卡。
       它的数字（6）与南向设备卡副标题里的「不可信 6」重复 ——
       两张卡都在说"12 台里 6 台不可信"，一屏两个同源数字只是噪音。
       现在设备那张卡的副标题就是质量口径，卡片回到原来的 6 张。 */

    /* Tab 上的计数：让用户在没进页面时就知道有多少东西 */
    document.querySelectorAll("[data-count]").forEach(function (n) {
      var k = n.getAttribute("data-count");
      n.textContent = c[k] === undefined ? 0 : c[k];
    });

    el("dataTime").textContent = "数据时间 " + (sm.data_time || "--");
    if (sm.demo_note) el("demoText").textContent = sm.demo_note;
  }

  /* =====================================================================
     级联离线横幅（KPI 下方常驻一条）
     ---------------------------------------------------------------------
     一句话必须说完三个事实：**几个网关断了 / 断了多久 / 影响几台设备**。
     为什么不能用平均值表示"断了多久"：平均值会被刚断的那台稀释
     （3 台里 1 台断了 7 天、2 台断了 1 分钟 → 平均 2.3 天，看着像"还行"），
     所以取**最长**的那个。
     为什么设备数取 quality === "BAD"：那正是后端级联判据的产物；
     前端自己再按"网关是否离线"推一遍，就多出第二套口径（迟早分叉）。
     ===================================================================== */
  function paintCascade() {
    var banner = el("cascadeBanner");
    var text = el("cascadeText");
    if (!banner || !text) return;          /* SPA 已切走：容器被销毁了 */
    var offs = (S.gateways || []).filter(function (g) { return g.offline === true; });
    if (!offs.length) {
      banner.hidden = true;
      text.textContent = "";
      return;
    }
    var affected = (S.devices || []).filter(function (d) {
      return d.quality === "BAD";
    }).length;
    /* 设备列表还没回来（或当前筛选把它筛空了）时，按离线网关的 device_count
       兜底 —— 否则会写出"其下 0 台设备不可信"这种自相矛盾的话，比不说更糟。
       为什么兜底也用 device_count：一个离线网关下受影响的设备就是它挂的全部
       子设备，这是后端级联判据的定义，不是我另推的口径。 */
    if (!affected) {
      affected = offs.reduce(function (n, g) {
        var v = Number(g.device_count);
        return n + (isFinite(v) && v > 0 ? v : 0);
      }, 0);
    }
    /* 最长停了多久：last_seen_at 是后端给的 ISO 字符串。
       解析不出来（null / 非日期 / 时钟偏差算出负数）就**整句省略**，
       绝不显示 "NaN 天" —— 用户看到 NaN 会以为数据坏了，而不是时间坏了。 */
    var worst = null;
    var now = Date.now();
    offs.forEach(function (g) {
      if (!g.last_seen_at) return;
      var t = Date.parse(g.last_seen_at);
      if (!isFinite(t)) return;
      var sec = (now - t) / 1000;
      if (!isFinite(sec) || sec < 0) return;
      if (worst === null || sec > worst) worst = sec;
    });
    var ageText = worst === null ? "" : humanAge(worst);
    text.textContent = offs.length + " 个网关心跳已停" +
      (ageText ? "（最长 " + ageText + "）" : "") +
      "，其下 " + affected + " 台设备的数值不可信 —— " +
      "3D/大屏已按「不显示数值」降级。请先确认网关电源与网络，" +
      "再到「网关」页执行探活。";
    banner.hidden = false;
  }

  function startClock() {
    function tick() {
      if (!alive()) { teardown(); return; }
      var d = new Date();
      var p = function (n) { return (n < 10 ? "0" : "") + n; };
      el("clock").textContent = p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
    }
    tick();
    TIMERS.clock = setInterval(tick, 1000);
  }

  /* ==================== 主题 ==================== */
  function applyMode(dark) {
    document.documentElement.classList.toggle("dark", !!dark);
    try { localStorage.setItem(LS_MODE, dark ? "dark" : "light"); } catch (e) {}
  }
  function initMode() {
    var v = null;
    try { v = localStorage.getItem(LS_MODE); } catch (e) {}
    if (v === "light") applyMode(false);
    else if (v === "dark") applyMode(true);
  }

  /* ==================== 下拉选项 ==================== */
  function options(list, selected, withEmpty) {
    var html = withEmpty ? '<option value="">' + esc(withEmpty) + "</option>" : "";
    (list || []).forEach(function (o) {
      html += '<option value="' + attr(o.value) + '"' +
        (String(o.value) === String(selected === undefined ? "" : selected) ? " selected" : "") +
        ">" + esc(o.label) + "</option>";
    });
    return html;
  }
  function enumList(name) { return (S.enums && S.enums[name]) || []; }

  function fillFilterSelects() {
    /* 三个下拉的当前选择**从 DOM 读回来再重建**：重写 innerHTML 会把选择清掉，
       所以必须先把"用户选的那个值"接住（以前读的是 S，S 和控件可能已经不同步）。 */
    var cur = { gwProtocol: domStr("gwProtocol"), devStatus: domStr("devStatus"),
      devGateway: domStr("devGateway") };
    S.gwProtocol = cur.gwProtocol; S.devStatus = cur.devStatus; S.devGateway = cur.devGateway;
    el("gwProtocol").innerHTML = options(enumList("protocol"), cur.gwProtocol, "全部协议");
    el("devStatus").innerHTML = options(enumList("status"), cur.devStatus, "全部状态");
    var gwOpts = S.gateways.map(function (g) {
      return { value: g.id, label: g.code + " " + g.name };
    });
    el("devGateway").innerHTML = options(gwOpts, cur.devGateway, "全部网关");
  }

  /* ==================== Tab 切换 ==================== */
  function switchTab(name) {
    if (name === "north" || name === "south") {
      S.mainTab = name;
      S.direction = name;
      name = name === "south" ? S.southSection : "north";
    } else if (name !== "north") {
      S.mainTab = "south"; S.direction = "south"; S.southSection = name;
    }
    S.tab = name;
    el("northRuntime").hidden = true;
    var south = S.mainTab === "south";
    el("southSubnav").style.display = south ? "flex" : "none";
    document.querySelectorAll("#southSubnav [data-south-tab]").forEach(function (button) {
      button.classList.toggle("active", button.getAttribute("data-south-tab") === name);
      button.setAttribute("aria-current", button.getAttribute("data-south-tab") === name ? "page" : "false");
    });
    document.querySelectorAll("#tabs .tab").forEach(function (t) {
      t.classList.toggle("on", t.getAttribute("data-tab") === S.mainTab);
    });
    el("systemTitle").textContent = south ? "南向系统接口" : "北向系统接口";
    var pane = name === "south_system" ? "north" : name;
    document.querySelectorAll(".pane").forEach(function (p) { p.classList.toggle("on", p.id === "pane-" + pane || (name === "device" && p.id === "pane-south-runtime")); });
    /* 切页签先过一遍 R2：**没人认领**的筛选词（自动填充/页面恢复留下的）
       在这一刻清掉，所以页签之间不可能靠它互相污染。
       用户自己输入的筛选则保留 —— 切一下页签就把人家刚敲的关键字抹掉，
       是另一种"页面自作主张"，同样会被投诉。 */
    readFilters("gw"); readFilters("dev");
    var jobs = [];
    if (name === "gateway") jobs.push(loadGateways());
    if (name === "device") {
      jobs.push(S.gateways.length ? Promise.resolve() : loadGateways());
      jobs.push(loadDevices());
    }
    if (name === "thing") jobs.push(loadThingModels());
    if (name === "north" || name === "south_system") { jobs.push(loadSystems()); jobs.push(loadApis()); }
    if (name === "transport") jobs.push(loadTransport());
    Promise.all(jobs).catch(function (e) { toast(e.message, "err"); });
  }

  /* =====================================================================
     ① 网关
     ===================================================================== */
  /* ⚠ 2026-10-26 契约修正：**没有** `affected_devices` 这个字段，也不会加。
     理由（team-lead 拍板）：一个离线网关下"受影响的设备"就是它挂的全部子设备，
     值恒等于已有的 `device_count` —— 再加一个同义字段，读的人还得先想"该信哪个"。
     所以离线时仍然用 `g.device_count`，只是把它说成「N 台受影响」。
     想验证"设备是不是真的都不可信"请看设备列表的质量列（后端级联判据在那里），
     不要在这里再推一遍口径。 */

  /* 当前生效的筛选条件 → ["关键词「admin」", "协议「Modbus TCP」"]。
     空数组 = 没筛。空态文案与「清空筛选」按钮都靠它，保证**说的是同一件事**。
     ⚠ 2026-11 改口径：以前这里读 S（"口径以请求参数来源为准"，怕 DOM 被 x-if 重建）。
       实测那个担心是反的 —— 读 S 才是谎言来源：S 与输入框生命周期不同，
       第三方（浏览器自动填充）还能只改其中一个。现在 readFilters() 读 DOM，
       和 loadGateways/loadDevices 用的是**同一个函数**，所以"空态里写的筛选条件"
       按定义就等于"真正发给后端的参数"。 */
  function labelOfSelect(id, fallback) {
    var sel = el(id);
    var opt = sel && sel.options ? sel.options[sel.selectedIndex] : null;
    var text = opt && opt.textContent ? opt.textContent.trim() : "";
    return text || fallback || "";
  }
  function gwFilters() {
    var f = readFilters("gw");
    var out = [];
    if (f.kw) out.push("关键词「" + f.kw + "」");
    if (f.gwProtocol) out.push("协议「" + labelOfSelect("gwProtocol", f.gwProtocol) + "」");
    return out;
  }
  function devFilters() {
    var f = readFilters("dev");
    var out = [];
    if (f.kw) out.push("关键词「" + f.kw + "」");
    if (f.devStatus) out.push("状态「" + labelOfSelect("devStatus", f.devStatus) + "」");
    if (f.devGateway) out.push("网关「" + labelOfSelect("devGateway", f.devGateway) + "」");
    return out;
  }

  /* 清空筛选：走 resetFilters() 那唯一一份实现，然后重新取数。
     只清一边会出现"控件空了但还在筛"或"不筛了但框里还写着关键词"，
     用户判断不了当前看的是不是全量。 */
  function clearFilters(which) {
    resetFilters(which === "gw" ? "gw" : "dev");
    var reload = which === "gw" ? loadGateways() : loadDevices();
    if (reload && reload.catch) reload.catch(function (e) { toast(e.message, "err"); });
  }

  function paintGateways() {
    if (!alive()) return;
    var tb = el("gwTable").querySelector("tbody");
    if (!S.gateways.length) {
      /* 空态必须说真话（2026-10-26 用户报"多了 admin 筛选，3 个网关显示不出来"）。
         改之前不管为什么空，都写「还没有网关。南向接入的第一步是建一个网关」——
         库里有 3 个网关，只是被筛掉了，页面却在教用户"先去建一个网关"。
         这是**说谎的空态**，比空白更糟：用户会去重复建数据。
         现在：有筛选项就说出筛了什么、并给一个能点的「清空筛选」；
         真·没有数据才显示引导文案。 */
      var f = gwFilters();
      tb.innerHTML = '<tr><td colspan="10"><div class="empty"><i class="ms">' +
        (f.length ? "filter_alt_off" : "router") + "</i>" +
        (f.length
          ? "没有符合筛选的网关 —— 当前筛选：" + esc(f.join(" · ")) +
            '。<br><br><button class="btn" data-clear-gw-filter="1">清空筛选</button>'
          : "还没有网关。南向接入的第一步是建一个网关（或者直连设备时选 direct）。") +
        "</div></td></tr>";
      return;
    }
    tb.innerHTML = S.gateways.map(function (g) {
      /* 状态列看 `offline`（级联判据），不看 `status`。
         原因：status 是网关**最后一次上报**的状态，心跳停了没人去翻它 ——
         满库 3 台网关 7 天前就断了，status 还是 online。
         offline 由后端按"心跳停了多久 vs 宽限期"实时算，才是"此刻可不可达"。 */
      var gwStatusCell = (g.offline === true)
        ? '<span class="badge err" title="' +
            attr(g.offline_reason || "心跳已超时，网关当前不可达") + '">离线</span>'
        : badge(g.status);
      /* 设备列在离线时改**说法**、不改数字：
         一个离线网关下受影响的设备就是它挂的全部子设备（口径 = device_count）。
         为什么数字不变还要改文案：干巴巴的「5」会被读成"5 台还在跑"；
         「5 台受影响」把"这些现在都不能用"直接写出来，运维不用自己推。 */
      var gwDeviceCell = (g.offline === true)
        ? '<span class="num badnum">' + esc(g.device_count) + " 台受影响</span>"
        : esc(g.device_count);
      return "<tr>" +
        '<td class="code">' + esc(g.code) + "</td>" +
        "<td>" + esc(g.name) + "</td>" +
        "<td>" + esc(g.gateway_type_display) + "</td>" +
        '<td><span class="badge info">' + esc(g.protocol_display) + "</span></td>" +
        '<td class="mono">' + dash(g.endpoint) + "</td>" +
        "<td>" + (g.username ? esc(g.username) : '<span class="muted">—</span>') +
          (g.has_secret ? ' <span class="badge info" title="已配置口令（不会回显）">已配口令</span>' : "") + "</td>" +
        '<td class="num">' + gwDeviceCell + "</td>" +
        "<td>" + gwStatusCell + "</td>" +
        '<td class="mono">' + dash(g.last_seen_at) + "</td>" +
        '<td><div class="rowacts">' +
          '<button class="btn sm" data-gw-edit="' + g.id + '"><i class="ms">edit</i>编辑</button>' +
          '<button class="btn sm danger" data-gw-del="' + g.id + '"><i class="ms">delete</i></button>' +
        "</div></td>" +
        "</tr>";
    }).join("");
  }

  function gwForm(g) {
    g = g || {};
    var isEdit = !!g.id;
    var html = '<div class="formgrid">' +
      fieldText("编码", "f-code", g.code, "唯一，如 GW-MB-01", isEdit) +
      fieldText("名称", "f-name", g.name, "如 制袋车间 Modbus 网关") +
      fieldSelect("类型", "f-type", enumList("gateway_type"), g.gateway_type || "hardware") +
      fieldSelect("协议", "f-protocol", enumList("protocol"), g.protocol || "modbus_tcp") +
      fieldText("主机", "f-host", g.host, "IP 或域名") +
      fieldText("端口", "f-port", g.port, "1-65535", false, "number") +
      fieldText("账号", "f-username", g.username, "可空") +
      fieldText("口令", "f-password", "",
        isEdit && g.has_secret ? "已配置；留空表示不修改，输入新值则覆盖" : "只写不回显，库里存 PBKDF2 密文",
        false, "password") +
      '<div class="field wide"><label>备注</label>' +
        '<input autocomplete="off" type="text" id="f-remark" value="' + attr(g.remark || "") + '"></div>' +
      "</div>";
    return html;
  }

  function openGatewayModal(g) {
    g = g || {};
    var isEdit = !!g.id;
    openModal(isEdit ? "编辑网关" : "新增网关", "router", gwForm(g), [
      { id: "cancel", text: "取消", cls: "ghost" },
      { id: "save", text: isEdit ? "保存" : "创建", cls: "primary" }
    ]);
    el("modalFoot").querySelector('[data-mbtn="cancel"]').onclick = closeModal;
    el("modalFoot").querySelector('[data-mbtn="save"]').onclick = function () {
      var body = {
        name: val("f-name"),
        gateway_type: val("f-type"),
        protocol: val("f-protocol"),
        host: val("f-host"),
        port: val("f-port") === "" ? null : Number(val("f-port")),
        username: val("f-username"),
        remark: val("f-remark")
      };
      if (!isEdit) body.code = val("f-code");
      var pw = val("f-password");
      if (pw !== "" || !isEdit) body.password = pw;
      var p = isEdit
        ? req(B + "/gateways/" + g.id + "/", { method: "PATCH", body: body })
        : req(B + "/gateways/", { method: "POST", body: body });
      p.then(function () {
        closeModal();
        toast(isEdit ? "网关已保存" : "网关已创建", "ok");
        loadGateways().then(fillFilterSelects).then(loadSummary).catch(function () {});
      }).catch(function (e) { toast(e.message, "err"); });
    };
  }

  /* =====================================================================
     ② 南向设备
     ===================================================================== */
  function paintDevices() {
    if (!alive()) return;
    var tb = el("devTable").querySelector("tbody");
    if (!S.devices.length) {
      /* 同 paintGateways 的空态：区分「没有设备」和「被筛掉了」，
         后者要说出筛了什么并给「清空筛选」。 */
      var f = devFilters();
      tb.innerHTML = '<tr><td colspan="11"><div class="empty"><i class="ms">' +
        (f.length ? "filter_alt_off" : "precision_manufacturing") + "</i>" +
        (f.length
          ? "没有符合筛选的设备 —— 当前筛选：" + esc(f.join(" · ")) +
            '。<br><br><button class="btn" data-clear-dev-filter="1">清空筛选</button>'
          : "还没有设备。南向接入的第二步是建一台设备（选物模型 + 填地址）。") +
        "</div></td></tr>";
      return;
    }
    tb.innerHTML = S.devices.map(function (d) {
      /* 「状态」列不再单独相信 d.status —— 这是本次的核心。
         设备自己最后一次上报确实成功过，所以网关断了它的 status 仍停在
         online（没人再去翻它）。直接在状态列写绿色"在线"就是一句真话的
         一半：设备此刻根本不可达。
         判据两条同时成立才改写：quality === BAD（级联判定"不可信"）
         且 status === online（它确实是"停在旧事实"的那种，而不是本来
         就 offline）。其余三态一律走 badge(d.status)，不动既有语义。 */
      var statusCell = (d.quality === "BAD" && d.status === "online")
        ? '<span class="badge err" title="' +
            attr(d.quality_reason || "所属网关已离线，这里显示的是最后一次上报的旧状态") +
            '">在线（网关断）</span>'
        : badge(d.status);
      return "<tr>" +
        '<td class="code">' + esc(d.code) + "</td>" +
        "<td>" + esc(d.name) + "</td>" +
        '<td><span class="badge info">' + esc(d.thing_model_code) + "</span> " +
          '<span class="muted">' + esc(d.thing_model_name) + "</span></td>" +
        '<td class="mono">' + dash(d.gateway_code) + "</td>" +
        '<td class="mono">' + (d.machine_code
          ? esc(d.machine_code) + ' <span class="muted">' + esc(d.machine_name) + "</span>"
          : '<span class="muted">不挂机台</span>') + "</td>" +
        '<td><span class="badge idle">' + esc(d.effective_protocol || "-") + "</span></td>" +
        '<td class="mono">' + dash(d.address) + "</td>" +
        "<td>" + statusCell + "</td>" +
        "<td>" + qualityBadge(d) + "</td>" +
        '<td class="mono">' + dash(d.last_seen_at) + "</td>" +
        '<td><div class="rowacts">' +
          '<button class="btn sm" data-dev-data="' + d.id + '">查看数据</button>' +
          '<button class="btn sm" data-dev-probe="' + d.id + '"><i class="ms">bolt</i>探活</button>' +
          '<button class="btn sm" data-dev-edit="' + d.id + '"><i class="ms">edit</i></button>' +
          '<button class="btn sm danger" data-dev-del="' + d.id + '"><i class="ms">delete</i></button>' +
        "</div></td>" +
        "</tr>";
    }).join("");
  }

  function showDeviceData(d) {
    var marker = "device-data-" + d.id + "-" + Date.now();
    openModal("设备数据 · " + d.code, "sensors", '<div id="' + marker + '">正在读取设备数据…</div>', [{id:"close", text:"关闭"}]);
    var box = el(marker);
    el("modalFoot").querySelector('[data-mbtn="close"]').onclick = closeModal;
    Promise.allSettled([
      req(B + "/devices/" + d.id + "/properties/"),
      req(B + "/devices/" + d.id + "/history/")
    ]).then(function (results) {
      if (!box || !box.isConnected || el("modal").hidden) return;
      var latest = results[0], history = results[1], html = "";
      if (latest.status === "fulfilled") {
        var data = latest.value, device = data.device || {}, rows = data.properties || [];
        html += '<p>数据质量：' + qualityBadge(device) + ' ' + esc(device.quality_reason || "") + '</p>';
        html += '<p class="muted">以下为最近采集值，时间与质量以服务端返回为准。</p>';
        html += rows.length ? '<div class="tablewrap"><table class="tbl-grid"><thead><tr><th>属性</th><th>最近值</th><th>采集时间（UTC）</th></tr></thead><tbody>' + rows.map(function (p) {
          var value = p.value === null || p.value === undefined ? '暂无数据' : String(p.value) + (p.unit ? ' ' + p.unit : '');
          return '<tr><td>' + esc(p.name || p.identifier) + '</td><td>' + esc(value) + '</td><td>' + esc(p.collected_at || '暂无数据') + '</td></tr>';
        }).join('') + '</tbody></table></div>' : '<p>该设备没有已配置的属性。</p>';
      } else html += '<p>最近值读取失败：' + esc(latest.reason.message || '请稍后重试') + '</p>';
      if (history.status === "fulfilled") {
        var items = history.value.items || [];
        html += '<h3>历史采样</h3><p class="muted">仅显示已保存的采样，部分数据来源可能没有历史记录。</p>' + (items.length ? '<div class="tablewrap"><table class="tbl-grid"><thead><tr><th>属性</th><th>值</th><th>采集时间（含时区）</th></tr></thead><tbody>' + items.map(function (p) {
          return '<tr><td>' + esc(p.identifier) + '</td><td>' + esc(p.value === null || p.value === undefined ? '暂无数据' : String(p.value)) + '</td><td>' + esc(p.collected_at || '未知') + '</td></tr>';
        }).join('') + '</tbody></table></div><p class="muted">最多显示最近 500 条。</p>' : '<p>暂无历史采样。</p>');
      } else html += '<p>历史采样读取失败：' + esc(history.reason.message || '请稍后重试') + '</p>';
      box.innerHTML = html;
    });
  }

  function machineOptions(selectedId) {
    var html = '<option value="">不关联（电表 / 传感器 / 平台设备）</option>';
    S.machines.forEach(function (m) {
      html += '<option value="' + attr(m.id) + '"' +
        (String(m.id) === String(selectedId || "") ? " selected" : "") +
        ">" + esc(m.code) + " " + esc(m.name) + "</option>";
    });
    return html;
  }

  function devForm(d) {
    d = d || {};
    var isEdit = !!d.id;
    var tmOpts = S.thingModels.map(function (t) {
      return { value: t.id, label: t.code + " " + t.name };
    });
    var gwOpts = S.gateways.map(function (g) {
      return { value: g.id, label: g.code + " " + g.name };
    });
    var hint = (S.enums && S.enums.address_hint) || {};
    var proto = d.protocol_override || (d.effective_protocol || "");
    return '<div class="formgrid">' +
      fieldText("编码", "f-code", d.code, "唯一，如 DEV-BA-01", isEdit) +
      fieldText("名称", "f-name", d.name, "如 制袋 01 号机采集") +
      '<div class="field"><label>物模型</label><select id="f-tm">' +
        options(tmOpts, d.thing_model) + "</select></div>" +
      '<div class="field"><label>所属网关</label><select id="f-gw">' +
        options(gwOpts, d.gateway, "无（直连）") + "</select></div>" +
      '<div class="field"><label>关联机台</label><select id="f-machine">' +
        machineOptions(d.machine) + "</select>" +
        '<span class="hint">挂机台后会按机台车间做数据范围过滤</span></div>' +
      '<div class="field"><label>协议覆盖</label><select id="f-override">' +
        options(enumList("protocol"), d.protocol_override, "沿用网关协议") + "</select></div>" +
      '<div class="field"><label>设备地址</label>' +
        '<input autocomplete="off" type="text" id="f-address" value="' + attr(d.address || "") + '">' +
        '<span class="hint" id="f-address-hint">' + esc(hint[proto] || "按协议填写地址") + "</span></div>" +
      '<div class="field"><label>启用</label><select id="f-active">' +
        '<option value="1"' + (d.is_active === false ? "" : " selected") + ">启用</option>" +
        '<option value="0"' + (d.is_active === false ? " selected" : "") + ">停用</option></select></div>" +
      "</div>" +
      '<div class="msg info"><i class="ms">info</i> 设备状态与最后上报时间由采集/探活推进，' +
      "不在表单里手工填 —— 手填会出现「页面显示在线、实际早就断了」。</div>";
  }

  function openDeviceModal(d) {
    d = d || {};
    var isEdit = !!d.id;
    var ready = S.thingModels.length
      ? Promise.resolve()
      : loadThingModels();
    ready.then(function () {
      openModal(isEdit ? "编辑设备" : "新增设备", "precision_manufacturing",
        devForm(d), [
          { id: "cancel", text: "取消", cls: "ghost" },
          { id: "save", text: isEdit ? "保存" : "创建", cls: "primary" }
        ]);
      el("f-override").onchange = function () {
        var h = (S.enums && S.enums.address_hint) || {};
        el("f-address-hint").textContent = h[this.value] || "按协议填写地址";
      };
      el("modalFoot").querySelector('[data-mbtn="cancel"]').onclick = closeModal;
      el("modalFoot").querySelector('[data-mbtn="save"]').onclick = function () {
        var body = {
          name: val("f-name"),
          thing_model: Number(val("f-tm")),
          gateway: val("f-gw") ? Number(val("f-gw")) : null,
          machine: val("f-machine") ? Number(val("f-machine")) : null,
          protocol_override: val("f-override"),
          address: val("f-address"),
          is_active: val("f-active") === "1"
        };
        if (!isEdit) body.code = val("f-code");
        var p = isEdit
          ? req(B + "/devices/" + d.id + "/", { method: "PATCH", body: body })
          : req(B + "/devices/", { method: "POST", body: body });
        p.then(function () {
          closeModal();
          toast(isEdit ? "设备已保存" : "设备已创建", "ok");
          loadDevices(); loadSummary();
        }).catch(function (e) { toast(e.message, "err"); });
      };
    }).catch(function (e) { toast(e.message, "err"); });
  }

  function probeDevice(id) {
    req(B + "/devices/" + id + "/test-connection/", { method: "POST" })
      .then(function (r) {
        var kind = r.ok ? "ok" : "warn";
        openModal("探活结果 · " + (r.device ? r.device.code : ""), "bolt",
          '<div class="msg warn"><i class="ms">science</i> ' +
            "演示模式：<b>未真实连接硬件</b>。下面是一次模拟探测的结果，" +
            "真实实现要按协议分岔到 Modbus / OPC UA / MQTT 客户端。</div>" +
          '<div class="formgrid">' +
            kv("结果", r.ok ? "可达" : "不可达") +
            kv("耗时", (r.latency_ms || 0) + " ms") +
            kv("协议", r.protocol || "-") +
            kv("地址", r.address || "-") +
            kv("探测时间", r.probed_at || "-") +
          "</div>" +
          '<div class="msg ' + kind + '">' + esc(r.message) + "</div>" +
          (r.address_hint ? '<div class="muted">地址格式提示：' + esc(r.address_hint) + "</div>" : ""),
          [{ id: "close", text: "知道了", cls: "primary" }]);
        el("modalFoot").querySelector('[data-mbtn="close"]').onclick = closeModal;
        toast(r.message, r.ok ? "ok" : "err");
        loadDevices();
      }).catch(function (e) { toast(e.message, "err"); });
  }

  /* =====================================================================
     ③ 物模型
     ===================================================================== */
  function paintThingList() {
    el("tmCount").textContent = S.thingModels.length;
    var box = el("tmList");
    if (!S.thingModels.length) {
      box.innerHTML = '<div class="empty"><i class="ms">schema</i>还没有物模型</div>';
      return;
    }
    box.innerHTML = S.thingModels.map(function (t) {
      return '<div class="sideitem' + (t.id === S.tmSel ? " on" : "") +
        '" data-tm="' + t.id + '">' +
        '<div class="t">' + esc(t.code) +
          (t.is_active ? "" : ' <span class="badge idle">停用</span>') + "</div>" +
        '<div class="s">' + esc(t.name) + " · " + esc(t.category || "-") + " · " +
          t.property_count + " 属性 · " + t.device_count + " 设备</div>" +
        "</div>";
    }).join("");
  }

  function currentTm() {
    return S.thingModels.filter(function (t) { return t.id === S.tmSel; })[0] || null;
  }

  function paintThingDetail() {
    var box = el("tmDetail");
    var tm = currentTm();
    if (!tm) {
      box.innerHTML = '<div class="empty"><i class="ms">schema</i>左侧选一个物模型</div>';
      return;
    }
    var propRows = tm.properties.map(function (p) { return propRow(p); }).join("");
    box.innerHTML =
      '<div class="detailhd"><h3><i class="ms">schema</i>' + esc(tm.code) + "</h3>" +
        '<span class="muted">' + esc(tm.name) + " " + esc(tm.version) + "</span>" +
        '<span class="grow"></span>' +
        '<button class="btn sm" id="btnTmDel"><i class="ms">delete</i>删除模型</button>' +
      "</div>" +
      '<div class="detailbd">' +
        '<div class="formgrid">' +
          fieldText("编码", "tm-code", tm.code, "唯一", true) +
          fieldText("名称", "tm-name", tm.name) +
          fieldText("类别", "tm-category", tm.category, "制袋机 / 淋膜机 / 电表 / 温控器") +
          fieldText("版本", "tm-version", tm.version, "结构性变更请发新版本") +
          '<div class="field"><label>启用</label><select id="tm-active">' +
            '<option value="1"' + (tm.is_active ? " selected" : "") + ">启用</option>" +
            '<option value="0"' + (tm.is_active ? "" : " selected") + ">停用</option></select></div>" +
          '<div class="field wide"><label>说明</label>' +
            '<input autocomplete="off" type="text" id="tm-desc" value="' + attr(tm.description || "") + '"></div>' +
        "</div>" +
        '<div class="panelbox">' +
          '<div class="hd"><i class="ms">tune</i>属性（' + tm.properties.length + "）" +
            '<span class="grow"></span>' +
            '<label class="chk sm" title="字节序 / 缩放系数默认收起：表格已经很宽">' +
              '<input autocomplete="off" type="checkbox" id="chkPropAdv">展开高级</label>' +
            '<button class="btn sm" id="btnPropAdd"><i class="ms">add</i>添加属性</button>' +
            '<button class="btn sm primary" id="btnTmSave"><i class="ms">save</i>保存物模型</button>' +
          "</div>" +
          '<table class="inline" id="propTable"><thead><tr>' +
            "<th>标识符</th><th>名称</th><th>类型</th><th>单位</th><th>读写</th>" +
            '<th class="num">下限</th><th class="num">上限</th><th class="num">排序</th>' +
            /* 点位地址常显：**一个属性一个寄存器**才是 Modbus 的真实形态，
               靠 Device.address 一个字段共用是不对的。 */
            "<th>点位地址</th>" +
            '<th class="adv">字节序</th><th class="adv num">缩放系数</th><th></th>' +
          "</tr></thead><tbody>" + propRows + "</tbody></table>" +
          '<div class="muted" style="margin-top:6px">标识符是数据点的 key：一旦有设备在报数，' +
            "改名会让历史数据变成孤儿（请用停用+新增）。</div>" +
        "</div>" +
      "</div>";

    el("btnPropAdd").onclick = function () {
      var tb = el("propTable").querySelector("tbody");
      tb.insertAdjacentHTML("beforeend", propRow({
        identifier: "", name: "", data_type: "float", unit: "",
        access: "r", min_value: "", max_value: "", sort: tb.children.length + 1,
        address: "", byte_order: "ABCD", scale: 1
      }));
      wirePropRows();
    };
    el("btnTmDel").onclick = function () {
      if (!confirm("删除物模型 " + tm.code + "？被设备引用时会被拒绝。")) return;
      req(B + "/thing-models/" + tm.id + "/", { method: "DELETE" }).then(function () {
        toast("已删除", "ok");
        S.tmSel = null;
        loadThingModels(); loadSummary();
      }).catch(function (e) { toast(e.message, "err"); });
    };
    el("btnTmSave").onclick = function () { saveThingModel(tm); };
    /* 高级列（字节序/缩放）默认收起：它们只在协议对接时才看，平时让表格清爽。
       `address` 不进高级 —— 它是最常填的那一列。 */
    var adv = el("chkPropAdv");
    if (adv) adv.onchange = function () {
      el("propTable").classList.toggle("show-adv", !!adv.checked);
    };
    wirePropRows();
  }

  function propRow(p) {
    p = p || {};
    var dt = enumList("data_type"), ac = enumList("access");
    return "<tr>" +
      '<td><input autocomplete="off" type="text" data-p="identifier" value="' + attr(p.identifier || "") + '" placeholder="temperature"></td>' +
      '<td><input autocomplete="off" type="text" data-p="name" value="' + attr(p.name || "") + '" placeholder="料筒温度"></td>' +
      '<td><select data-p="data_type">' + options(dt, p.data_type || "float") + "</select></td>" +
      '<td><input autocomplete="off" type="text" data-p="unit" value="' + attr(p.unit || "") + '" placeholder="℃"></td>' +
      '<td><select data-p="access">' + options(ac, p.access || "r") + "</select></td>" +
      '<td><input autocomplete="off" type="number" step="any" data-p="min_value" value="' +
        attr(p.min_value === null || p.min_value === undefined ? "" : p.min_value) + '"></td>' +
      '<td><input autocomplete="off" type="number" step="any" data-p="max_value" value="' +
        attr(p.max_value === null || p.max_value === undefined ? "" : p.max_value) + '"></td>' +
      '<td><input autocomplete="off" type="number" data-p="sort" value="' + attr(p.sort || 0) + '"></td>' +
      /* 点位地址：一台设备 20 个属性共用 Device.address 是不对的 ——
         Modbus 的真实形态是**一个属性一个寄存器**。这一列常显（最常填）。 */
      '<td><input autocomplete="off" type="text" data-p="address" value="' + attr(p.address || "") +
        '" placeholder="40001 / ns=2;s=Temp"></td>' +
      /* 字节序 / 缩放：属"高级"，默认收起（表格已经很宽）。 */
      /* ⚠ options() 收的是 [{value,label}]，不是纯字符串数组。
         传字符串会生成 value="undefined" —— 下拉既选不中也提交不了（实测踩到）。 */
      '<td class="adv"><select data-p="byte_order">' +
        options([{ value: "ABCD", label: "ABCD" }, { value: "CDAB", label: "CDAB" },
                 { value: "BADC", label: "BADC" }, { value: "DCBA", label: "DCBA" }],
                p.byte_order || "ABCD") + "</select></td>" +
      '<td class="adv"><input autocomplete="off" type="number" step="any" data-p="scale" value="' +
        attr(p.scale === null || p.scale === undefined ? 1 : p.scale) + '"></td>' +
      '<td><button class="del" data-prop-del="1" title="删除这一行"><i class="ms">close</i></button></td>' +
      "</tr>";
  }

  function wirePropRows() {
    el("propTable").querySelectorAll("[data-prop-del]").forEach(function (b) {
      b.onclick = function () { b.closest("tr").remove(); };
    });
  }

  function saveThingModel(tm) {
    var rows = [];
    var dup = {};
    var addr = {};        /* 地址 -> 首次出现的行号（1 基），用于指出重在哪两行 */
    var bad = null;
    el("propTable").querySelectorAll("tbody tr").forEach(function (tr) {
      var o = {};
      tr.querySelectorAll("[data-p]").forEach(function (inp) {
        var k = inp.getAttribute("data-p");
        var v = inp.value;
        if (k === "min_value" || k === "max_value") v = v === "" ? null : Number(v);
        else if (k === "sort") v = v === "" ? 0 : Number(v);
        else if (k === "scale") v = v === "" ? 1 : Number(v);
        else v = v.trim();
        o[k] = v;
      });
      if (!o.identifier || !o.name) { bad = "每一行都必须填「标识符」和「名称」"; return; }
      if (dup[o.identifier]) { bad = "标识符重复：" + o.identifier; return; }
      dup[o.identifier] = 1;
      var no = rows.length + 1;
      /* 缩放系数 = 0 会让采上来的值**全变成 0**（乘出来就是 0），必须拦。 */
      if (o.scale === 0) {
        bad = "第 " + no + " 行（" + o.identifier + "）缩放系数不能为 0 —— 会让采上来的值全变成 0";
        return;
      }
      /* 地址重复：**指出是哪两行**，否则用户要在几十行里自己找。 */
      if (o.address) {
        if (addr[o.address]) {
          /* 提示里带 **identifier**：现场配点位的人记的是属性标识符（temperature / speed），
             不是行号；而且行会随排序变化 —— **行号会飘，identifier 不会**。
             行号保留作兜底（极端情况下同一 identifier 出现两次，还能靠行号定位）。 */
          bad = "点位地址重复：" + o.address + "（第 " + addr[o.address].no + " 行 " +
                addr[o.address].id + " 与第 " + no + " 行 " + o.identifier + "）";
          return;
        }
        addr[o.address] = { no: no, id: o.identifier };
      }
      if (o.address === undefined) o.address = "";
      if (!o.byte_order) o.byte_order = "ABCD";
      if (o.scale === undefined || isNaN(o.scale)) o.scale = 1;
      rows.push(o);
    });
    if (bad) { toast(bad, "err"); return; }

    var body = {
      name: val("tm-name"),
      category: val("tm-category"),
      version: val("tm-version"),
      description: val("tm-desc"),
      is_active: val("tm-active") === "1",
      properties: rows
    };
    req(B + "/thing-models/" + tm.id + "/", { method: "PATCH", body: body })
      .then(function () {
        toast("物模型已保存（" + rows.length + " 个属性）", "ok");
        return loadThingModels();
      })
      .then(loadSummary)
      .catch(function (e) { toast(e.message, "err"); });
  }

  function openThingModelModal() {
    openModal("新增物模型", "schema",
      '<div class="formgrid">' +
        fieldText("编码", "tm-code", "", "如 TM-BAG-MACHINE") +
        fieldText("名称", "tm-name", "", "如 制袋机") +
        fieldText("类别", "tm-category", "", "如 制袋机") +
        fieldText("版本", "tm-version", "v1.0", "结构性变更请发新版本") +
        '<div class="field wide"><label>说明</label><input autocomplete="off" type="text" id="tm-desc" value=""></div>' +
      "</div>" +
      '<div class="msg info"><i class="ms">info</i> 创建后到右侧"属性"里加属性；' +
      "一台设备的数据点就是按这些标识符上报的。</div>",
      [
        { id: "cancel", text: "取消", cls: "ghost" },
        { id: "save", text: "创建", cls: "primary" }
      ]);
    el("modalFoot").querySelector('[data-mbtn="cancel"]').onclick = closeModal;
    el("modalFoot").querySelector('[data-mbtn="save"]').onclick = function () {
      req(B + "/thing-models/", {
        method: "POST",
        body: {
          code: val("tm-code"), name: val("tm-name"),
          category: val("tm-category"), version: val("tm-version") || "v1.0",
          description: val("tm-desc"), properties: []
        }
      }).then(function (r) {
        closeModal();
        toast("物模型已创建，请添加属性", "ok");
        S.tmSel = r && r.id ? r.id : null;
        return loadThingModels();
      }).then(loadSummary).catch(function (e) { toast(e.message, "err"); });
    };
  }

  /* =====================================================================
     ④ 北向对接
     ===================================================================== */
  function paintSystems() {
    el("nbSysCount").textContent = S.systems.length;
    var box = el("nbSystems");
    if (!S.systems.length) {
      box.innerHTML = '<div class="empty"><i class="ms">dns</i>还没有对端系统</div>';
      return;
    }
    box.innerHTML = S.systems.map(function (s) {
      return '<div class="sideitem' + (s.id === S.nbSys ? " on" : "") +
        '" data-nbsys="' + s.id + '">' +
        '<div class="t">' + esc(s.code) +
          (s.is_active ? "" : ' <span class="badge idle">停用</span>') + "</div>" +
        '<div class="s">' + esc(s.name) + " · " + esc(s.auth_type_display) +
          " · " + s.api_count + " 接口</div></div>";
    }).join("");
  }

  function paintApis() {
    var list = S.apis.filter(function (a) { return a.system === S.nbSys; });
    el("nbApiCount").textContent = list.length;
    var box = el("nbApis");
    if (!list.length) {
      box.innerHTML = '<div class="empty"><i class="ms">api</i>该体系下还没有接口</div>';
      return;
    }
    box.innerHTML = list.map(function (a) {
      return '<div class="sideitem' + (a.id === S.nbApi ? " on" : "") +
        '" data-nbapi="' + a.id + '">' +
        '<div class="t">' + esc(a.code) + "</div>" +
        '<div class="s">' + esc(a.method) + " " + esc(a.path) + " · " +
          (a.direction === "in" ? "入向" : "出向") + " · " + a.mapping_count + " 映射</div>" +
        "</div>";
    }).join("");
  }

  function currentApi() {
    return S.apis.filter(function (a) { return a.id === S.nbApi; })[0] || null;
  }

  function paintApiDetail() {
    var box = el("nbDetail");
    var sys = S.systems.filter(function (s) { return s.id === S.nbSys; })[0];
    el("northRuntime").hidden = S.direction !== "north" || !sys;
    var api = currentApi();

    if (!sys) {
      box.innerHTML = '<div class="empty"><i class="ms">swap_horiz</i>左侧选一个对端系统</div>';
      return;
    }
    var sysBlock =
      '<div class="panelbox">' +
        '<div class="hd"><i class="ms">dns</i>对端系统：' + esc(sys.code) + " " + esc(sys.name) +
          '<span class="grow"></span>' +
          '<button class="btn sm" id="btnSysEdit"><i class="ms">edit</i>编辑</button>' +
          '<button class="btn sm danger" id="btnSysDel"><i class="ms">delete</i></button>' +
        "</div>" +
        '<div class="formgrid">' +
          kv("根地址", sys.base_url || "-") +
          kv("鉴权", sys.auth_type_display) +
          kv("超时/重试", sys.timeout_seconds + " s / " + sys.retry_times + " 次") +
          kv("配置键", (sys.auth_keys || []).join(", ") || "-") +
        "</div>" +
        '<div class="muted" style="margin-top:6px">密钥值在接口里一律脱敏成 ***，' +
          "保存时回传 *** 表示「不修改」。</div>" +
      "</div>";

    if (!api) {
      box.innerHTML = '<div class="detailbd">' + sysBlock +
        '<div class="empty"><i class="ms">api</i>选中一个接口看字段映射</div></div>';
      wireSysButtons(sys);
      return;
    }

    var mappingRows = api.mappings.map(function (m) { return mappingRow(m); }).join("");
    var inbound = api.direction === "in";
    var leftLabel = inbound ? "对方字段" : "我方字段";
    var rightLabel = inbound ? "我方字段" : "对方字段";

    box.innerHTML = '<div class="detailbd">' + sysBlock +
      '<div class="panelbox">' +
        '<div class="hd"><i class="ms">api</i>接口：' + esc(api.code) + " " + esc(api.name) +
          '<span class="grow"></span>' +
          '<button class="btn sm" id="btnApiEdit"><i class="ms">edit</i>编辑</button>' +
          '<button class="btn sm danger" id="btnApiDel"><i class="ms">delete</i></button>' +
        "</div>" +
        '<div class="formgrid">' +
          kv("方法/路径", api.method + " " + api.path) +
          kv("方向", api.direction_display) +
          kv("启用", api.enabled ? "是" : "否") +
          kv("映射条数", api.mapping_count) +
        "</div>" +
      "</div>" +

      '<div class="panelbox">' +
        '<div class="hd"><i class="ms">swap_horiz</i>字段映射' +
          '<span class="muted">' + esc(leftLabel) + " → " + esc(rightLabel) + "</span>" +
          '<span class="grow"></span>' +
          '<button class="btn sm" id="btnMapAdd"><i class="ms">add</i>加一行</button>' +
          '<button class="btn sm primary" id="btnMapSave"><i class="ms">save</i>保存映射</button>' +
        "</div>" +
        '<table class="inline" id="mapTable"><thead><tr>' +
          "<th>" + esc(leftLabel) + "</th><th></th><th>" + esc(rightLabel) + "</th>" +
          "<th>转换</th><th>必填</th><th></th>" +
        "</tr></thead><tbody>" + mappingRows + "</tbody></table>" +
        '<div class="muted" style="margin-top:6px">转换只支持白名单（trim/upper/lower/int/float/date_fmt），' +
          "不做表达式求值 —— 允许自由表达式等于开放服务端代码执行。</div>" +
      "</div>" +

      '<div class="panelbox">' +
        '<div class="hd"><i class="ms">science</i>试运行（dry-run）' +
          '<span class="muted">只跑字段映射，不发真实 HTTP</span>' +
          '<span class="grow"></span>' +
          '<button class="btn sm" id="btnSample">填入示例</button>' +
          '<button class="btn sm primary" id="btnDry"><i class="ms">play_arrow</i>运行</button>' +
        "</div>" +
        '<div class="field"><label>示例入参（JSON，键 = ' + esc(leftLabel) + "）</label>" +
          '<textarea autocomplete="off" id="dryPayload" rows="5" class="mono"></textarea></div>' +
        '<div id="dryOut" style="margin-top:8px"></div>' +
      "</div>" +
      "</div>";

    wireSysButtons(sys);
    wireApiButtons(api);
  }

  function wireSysButtons(sys) {
    var e1 = el("btnSysEdit"), e2 = el("btnSysDel");
    if (e1) e1.onclick = function () { openSystemModal(sys); };
    if (e2) e2.onclick = function () {
      if (!confirm("删除系统 " + sys.code + "？其下接口与映射会一起删除。")) return;
      req(B + "/northbound/systems/" + sys.id + "/", { method: "DELETE" })
        .then(function () {
          toast("已删除", "ok");
          S.nbSys = null; S.nbApi = null;
          return Promise.all([loadSystems(), loadApis()]).then(loadSummary);
        }).catch(function (e) { toast(e.message, "err"); });
    };
  }

  function wireApiButtons(api) {
    el("btnApiEdit").onclick = function () { openApiModal(api); };
    el("btnApiDel").onclick = function () {
      if (!confirm("删除接口 " + api.code + "？其字段映射会一起删除。")) return;
      req(B + "/northbound/apis/" + api.id + "/", { method: "DELETE" })
        .then(function () {
          toast("已删除", "ok");
          S.nbApi = null;
          return Promise.all([loadApis(), loadSystems()]).then(loadSummary);
        }).catch(function (e) { toast(e.message, "err"); });
    };
    el("btnMapAdd").onclick = function () {
      var tb = el("mapTable").querySelector("tbody");
      tb.insertAdjacentHTML("beforeend", mappingRow({
        source_field: "", target_field: "", transform: "", is_required: false
      }));
      wireMapRows();
    };
    el("btnMapSave").onclick = function () { saveMappings(api); };
    el("btnSample").onclick = function () {
      req(B + "/northbound/apis/" + api.id + "/sample-payload/").then(function (r) {
        el("dryPayload").value = jsonText(r.payload || {});
      }).catch(function (e) { toast(e.message, "err"); });
    };
    el("btnDry").onclick = function () { runDry(api); };
    wireMapRows();
  }

  function mappingRow(m) {
    m = m || {};
    return "<tr>" +
      '<td><input autocomplete="off" type="text" data-m="source_field" value="' + attr(m.source_field || "") + '" placeholder="wo_no"></td>' +
      '<td class="arrow">→</td>' +
      '<td><input autocomplete="off" type="text" data-m="target_field" value="' + attr(m.target_field || "") + '" placeholder="orderNo"></td>' +
      '<td><select data-m="transform">' + options(enumList("transform"), m.transform || "") + "</select></td>" +
      '<td style="text-align:center"><input autocomplete="off" type="checkbox" data-m="is_required"' +
        (m.is_required ? " checked" : "") + ' style="width:auto"></td>' +
      '<td><button class="del" data-map-del="1" title="删除这一行"><i class="ms">close</i></button></td>' +
      "</tr>";
  }

  function wireMapRows() {
    el("mapTable").querySelectorAll("[data-map-del]").forEach(function (b) {
      b.onclick = function () { b.closest("tr").remove(); };
    });
  }

  function saveMappings(api) {
    var rows = [];
    var bad = null, dup = {};
    el("mapTable").querySelectorAll("tbody tr").forEach(function (tr) {
      var o = { is_required: false };
      tr.querySelectorAll("[data-m]").forEach(function (inp) {
        var k = inp.getAttribute("data-m");
        if (k === "is_required") o[k] = inp.checked;
        else o[k] = inp.value.trim();
      });
      if (!o.source_field || !o.target_field) { bad = "每一行的两侧字段都要填"; return; }
      if (dup[o.target_field]) { bad = "对方字段重复映射：" + o.target_field; return; }
      dup[o.target_field] = 1;
      rows.push(o);
    });
    if (bad) { toast(bad, "err"); return; }
    req(B + "/northbound/apis/" + api.id + "/", { method: "PATCH", body: { mappings: rows } })
      .then(function () {
        toast("字段映射已保存（" + rows.length + " 条）", "ok");
        return Promise.all([loadApis(), loadSystems()]).then(loadSummary);
      }).catch(function (e) { toast(e.message, "err"); });
  }

  function runDry(api) {
    var payload;
    try { payload = parseJsonInput(el("dryPayload").value, "示例入参"); }
    catch (e) { toast(e.message, "err"); return; }
    req(B + "/northbound/apis/" + api.id + "/dry-run/",
      { method: "POST", body: { payload: payload } })
      .then(function (r) {
        var rows = (r.rows || []).map(function (row) {
          var cls = row.status === "ok" ? "ok"
            : (row.status === "missing" ? "err" : "warn");
          return "<tr>" +
            '<td class="mono">' + esc(row.source) + "</td>" +
            '<td class="arrow">→</td>' +
            '<td class="mono">' + esc(row.target) + "</td>" +
            "<td>" + (row.transform ? '<span class="badge idle">' + esc(row.transform) + "</span>" : '<span class="muted">原样</span>') + "</td>" +
            '<td class="mono">' + dash(row.raw_value) + "</td>" +
            '<td class="mono">' + (row.value === null || row.value === "" ? '<span class="muted">—</span>' : esc(row.value)) + "</td>" +
            "<td>" + (row.required ? '<span class="badge warn">必填</span>' : "") + "</td>" +
            '<td><span class="badge ' + cls + '">' + esc(row.status) + "</span></td>" +
            "</tr>";
        }).join("");

        var out = el("dryOut");
        if (!out) { toast(r.message, r.ok ? "ok" : "err"); return; }
        out.innerHTML =
          '<div class="msg warn" style="margin-bottom:6px"><i class="ms">science</i> ' +
            "演示模式：<b>未真实发送 HTTP 请求</b>。下面是字段映射的结果。</div>" +
          '<table class="inline"><thead><tr>' +
            "<th>" + esc(r.source_side) + "</th><th></th><th>" + esc(r.target_side) + "</th>" +
            "<th>转换</th><th>入参原值</th><th>映射值</th><th>必填</th><th>状态</th>" +
          "</tr></thead><tbody>" + (rows || '<tr><td colspan="8"><div class="empty">没有映射</div></td></tr>') + "</tbody></table>" +
          '<div class="msg ' + (r.ok ? "ok" : "err") + '" style="margin-top:7px">' + esc(r.message) + "</div>" +
          (r.missing_required && r.missing_required.length
            ? '<div class="msg err" style="margin-top:6px">必填未映射：' + esc(r.missing_required.join("、")) + "</div>" : "") +
          (r.unmapped_source_fields && r.unmapped_source_fields.length
            ? '<div class="muted" style="margin-top:6px">入参里未配置映射的字段：' +
              esc(r.unmapped_source_fields.join("、")) + "</div>" : "") +
          '<div style="margin-top:7px"><div class="muted" style="margin-bottom:4px">' +
            "实际要" + (r.direction === "in" ? "接收" : "发送") + "的 body：</div>" +
            "<pre class='json'>" + esc(jsonText(r.mapped)) + "</pre></div>";
        toast(r.message, r.ok ? "ok" : "err");
        /* 结果区在折叠线以下，滚过去让用户立刻看到（不动表格的滚动位置） */
        try { out.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
        catch (e) {}
      }).catch(function (e) { toast(e.message, "err"); });
  }

  function openSystemModal(sys) {
    sys = sys || {};
    var isEdit = !!sys.id;
    openModal(isEdit ? "编辑对端系统" : "新增对端系统", "dns",
      '<div class="formgrid">' +
        fieldText("编码", "s-code", sys.code, "如 NB-WMS", isEdit) +
        fieldText("名称", "s-name", sys.name, "如 集团 ERP") +
        fieldSelect("业务方向", "s-direction", [{value:"north",label:"北向上游"},{value:"south",label:"南向下游"}], sys.business_direction || S.direction) +
        '<div class="field wide"><label>接口根地址</label>' +
          '<input autocomplete="off" type="text" id="s-base" value="' + attr(sys.base_url || "") + '" placeholder="https://wms.example.com/api"></div>' +
        fieldSelect("鉴权方式", "s-auth", enumList("auth_type"), sys.auth_type || "none") +
        fieldText("超时(秒)", "s-timeout", sys.timeout_seconds === undefined ? 5 : sys.timeout_seconds, "1-120", false, "number") +
        fieldText("重试次数", "s-retry", sys.retry_times === undefined ? 2 : sys.retry_times, "", false, "number") +
        '<div class="field"><label>启用</label><select id="s-active">' +
          '<option value="1"' + (sys.is_active === false ? "" : " selected") + ">启用</option>" +
          '<option value="0"' + (sys.is_active === false ? " selected" : "") + ">停用</option></select></div>" +
        '<div class="field wide"><label>鉴权配置（JSON）</label>' +
          '<textarea autocomplete="off" id="s-cfg" rows="4" class="mono">' +
          esc(isEdit ? jsonText(sys.auth_config_masked) : "{}") + "</textarea>" +
          '<span class="hint">演示回填的是脱敏副本；把 *** 原样保存回来表示「不修改该密钥」。</span></div>' +
      "</div>",
      [
        { id: "cancel", text: "取消", cls: "ghost" },
        { id: "save", text: isEdit ? "保存" : "创建", cls: "primary" }
      ]);
    el("modalFoot").querySelector('[data-mbtn="cancel"]').onclick = closeModal;
    el("modalFoot").querySelector('[data-mbtn="save"]').onclick = function () {
      var cfg;
      try { cfg = parseJsonInput(val("s-cfg"), "鉴权配置"); }
      catch (e) { toast(e.message, "err"); return; }
      var body = {
        name: val("s-name"),
        business_direction: val("s-direction"),
        base_url: val("s-base"),
        auth_type: val("s-auth"),
        auth_config: cfg,
        timeout_seconds: Number(val("s-timeout") || 5),
        retry_times: Number(val("s-retry") || 0),
        is_active: val("s-active") === "1"
      };
      if (!isEdit) body.code = val("s-code");
      var p = isEdit
        ? req(B + "/northbound/systems/" + sys.id + "/", { method: "PATCH", body: body })
        : req(B + "/northbound/systems/", { method: "POST", body: body });
      p.then(function (r) {
        closeModal();
        toast(isEdit ? "系统已保存" : "系统已创建", "ok");
        if (!isEdit && r && r.id) S.nbSys = r.id;
        return Promise.all([loadSystems(), loadApis()]).then(loadSummary);
      }).catch(function (e) { toast(e.message, "err"); });
    };
  }

  function openApiModal(api) {
    api = api || {};
    var isEdit = !!api.id;
    var sysOpts = S.systems.map(function (s) {
      return { value: s.id, label: s.code + " " + s.name };
    });
    openModal(isEdit ? "编辑接口" : "新增接口", "api",
      '<div class="formgrid">' +
        '<div class="field"><label>所属系统</label><select id="a-sys">' +
          options(sysOpts, api.system || S.nbSys) + "</select></div>" +
        fieldText("编码", "a-code", api.code, "如 wms.inbound", isEdit) +
        fieldText("名称", "a-name", api.name, "如 完工入库推送") +
        fieldSelect("方向", "a-dir", enumList("direction"), api.direction || "out") +
        fieldText("方法", "a-method", api.method || "POST", "GET/POST/PUT/PATCH/DELETE") +
        '<div class="field wide"><label>路径（相对系统根地址）</label>' +
          '<input autocomplete="off" type="text" id="a-path" value="' + attr(api.path || "") + '" placeholder="/stock/inbound"></div>' +
        '<div class="field"><label>启用</label><select id="a-enabled">' +
          '<option value="1"' + (api.enabled === false ? "" : " selected") + ">启用</option>" +
          '<option value="0"' + (api.enabled === false ? " selected" : "") + ">停用</option></select></div>" +
      "</div>" +
      '<div class="msg info"><i class="ms">info</i> 方向决定映射的列顺序：' +
        "出向 = 我方字段 → 对方字段；入向 = 对方字段 → 我方字段。</div>",
      [
        { id: "cancel", text: "取消", cls: "ghost" },
        { id: "save", text: isEdit ? "保存" : "创建", cls: "primary" }
      ]);
    el("modalFoot").querySelector('[data-mbtn="cancel"]').onclick = closeModal;
    el("modalFoot").querySelector('[data-mbtn="save"]').onclick = function () {
      var body = {
        system: Number(val("a-sys")),
        name: val("a-name"),
        direction: val("a-dir"),
        method: val("a-method"),
        path: val("a-path"),
        enabled: val("a-enabled") === "1"
      };
      if (!isEdit) body.code = val("a-code");
      var p = isEdit
        ? req(B + "/northbound/apis/" + api.id + "/", { method: "PATCH", body: body })
        : req(B + "/northbound/apis/", { method: "POST", body: body });
      p.then(function (r) {
        closeModal();
        toast(isEdit ? "接口已保存" : "接口已创建", "ok");
        if (!isEdit && r && r.id) S.nbApi = r.id;
        return Promise.all([loadApis(), loadSystems()]).then(loadSummary);
      }).catch(function (e) { toast(e.message, "err"); });
    };
  }

  /* =====================================================================
     通用表单片段 + 弹窗
     ===================================================================== */
  function fieldText(label, id, value, hint, readonly, type) {
    /* type 是调用方传的：网关「口令」传 password，其余都是文本/数字。
       口令框必须 new-password（浏览器不许把它当登录密码记住，也不许把
       本机保存的登录凭据填进来）；其余一律 off。
       ⚠ 全站约定见 AGENTS.md「输入框 autocomplete」，漏一条被 static/smoke.test.js 第 66 节拦下。 */
    var ac = (type === "password") ? "new-password" : "off";
    return '<div class="field"><label>' + esc(label) + "</label>" +
      '<input autocomplete="' + ac + '" type="' + (type || "text") + '" id="' + id + '" value="' +
      attr(value === null || value === undefined ? "" : value) + '"' +
      (readonly ? " readonly" : "") + ">" +
      (hint ? '<span class="hint">' + esc(hint) + "</span>" : "") + "</div>";
  }
  function fieldSelect(label, id, list, selected) {
    return '<div class="field"><label>' + esc(label) + "</label>" +
      '<select id="' + id + '">' + options(list, selected) + "</select></div>";
  }
  function kv(k, v) {
    return '<div class="field"><label>' + esc(k) + "</label>" +
      '<div class="mono">' + esc(v) + "</div></div>";
  }
  function val(id) {
    var n = el(id);
    return n ? String(n.value || "").trim() : "";
  }

  function openModal(title, icon, bodyHtml, buttons) {
    el("modalTitle").textContent = title;
    el("modalIcon").textContent = icon || "edit";
    el("modalBody").innerHTML = bodyHtml;
    el("modalFoot").innerHTML = (buttons || []).map(function (b) {
      return '<button class="btn ' + (b.cls || "") + '" data-mbtn="' + b.id + '">' +
        esc(b.text) + "</button>";
    }).join("");
    el("modal").hidden = false;
  }
  function closeModal() { el("modal").hidden = true; }

  /* =====================================================================
     事件绑定
     ===================================================================== */
  function syncTransportProfile() {
    var id = el("transportSystem").value;
    var profile = (S.transportProfiles || []).find(function (p) { return String(p.system) === id; });
    el("transportProtocol").value = profile ? profile.protocol : "rcs_ref";
    el("transportPath").value = profile ? profile.task_path : "/rcs/rtas/api/robot/controller/task/submit";
    el("transportMapping").value = JSON.stringify(profile ? profile.mapping : {task:"task",robot:"robot",event:"event",station:"station"}, null, 2);
    el("transportStates").value = JSON.stringify(profile ? profile.states : {start:"started",outbin:"in_transit",end:"arrived"}, null, 2);
    el("transportGenericFields").hidden = el("transportProtocol").value !== "generic";
  }
  function loadTransport() {
    return Promise.all([req(B + "/northbound/systems/?business_direction=south"), req(B + "/transport/profiles/")]).then(function (data) {
      var selected = el("transportSystem").value;
      var systems = listOf(data[0]);
      S.transportProfiles = data[1].items || [];
      el("transportSystem").innerHTML = options(systems.map(function(x){return {value:x.id,label:x.code+" · "+x.name};}), selected, "请选择南向系统");
      syncTransportProfile();
    });
  }
  function transportError(e){el("transportResult").textContent=e.message || "操作失败";}
  function bind() {
    el("transportProtocol").onchange=function(){el("transportGenericFields").hidden=this.value!=="generic";};
    el("transportGenericFields").hidden=el("transportProtocol").value!=="generic";
    el("transportSystem").onchange=function(){S.simTask=null; syncTransportProfile(); el("transportResult").textContent="";};
    document.querySelectorAll("#southSubnav [data-south-tab]").forEach(function(button){
      button.onclick=function(){switchTab(button.getAttribute("data-south-tab"));};
    });
    el("transportSave").onclick=function(){try{var body={system:Number(el("transportSystem").value),protocol:el("transportProtocol").value,task_path:el("transportPath").value,mapping:JSON.parse(el("transportMapping").value),states:JSON.parse(el("transportStates").value)};req(B+"/transport/profiles/",{method:"POST",body:body}).then(function(x){el("transportResult").textContent=x.detail;return loadTransport();}).catch(transportError);}catch(e){transportError(e);}};
    el("transportSubmit").onclick=function(){var profile=(S.transportProfiles||[]).find(function(p){return String(p.system)===el("transportSystem").value;});if(!profile){transportError(new Error("请先保存该系统的模拟配置"));return;}req(B+"/transport/simulations/",{method:"POST",body:{profile:profile.id,task_no:el("transportTask").value,robot:el("transportRobot").value,source:el("transportSource").value,destination:el("transportDestination").value}}).then(function(x){S.simTask=x.task.id;el("transportResult").textContent=JSON.stringify(x,null,2);}).catch(transportError);};
    [["transportStart","start"],["transportOut","outbin"],["transportEnd","end"]].forEach(function(pair){el(pair[0]).onclick=function(){if(!S.simTask){transportError(new Error("请先模拟下发任务"));return;}req(B+"/transport/simulations/"+S.simTask+"/event/",{method:"POST",body:{event:pair[1]}}).then(function(x){el("transportResult").textContent=JSON.stringify(x,null,2);}).catch(transportError);};});
    document.querySelectorAll(".tab").forEach(function (t) {
      t.onclick = function () { switchTab(t.getAttribute("data-tab")); };
    });

    el("btnRefresh").onclick = function () {
      Promise.all([loadSummary(), loadGateways().then(fillFilterSelects)])
        .then(function () { return switchTab(S.tab); })
        /* 刷新按钮单独补一次：switchTab 只重载**当前 tab** 的数据，
           若用户停在"物模型"页，网关/设备两份数据都不会重拉，
           横幅就会停在上一次的数字上。 */
        .then(paintCascade)
        .then(function () { toast("已刷新", "ok"); })
        .catch(function (e) { toast(e.message, "err"); });
    };
    el("btnTheme").onclick = function () {
      applyMode(!document.documentElement.classList.contains("dark"));
    };

    /* ---- 网关 ---- */
    /* 搜索框与下拉统一走 bindFilterInput/bindFilterSelect：
       防抖、焦点守卫、"用户认领"标记三件事只实现一遍（见筛选状态层 R2/R3）。 */
    bindFilterInput("gwKw", "gw", loadGateways);
    bindFilterSelect("gwProtocol", "gw", loadGateways);
    el("btnGwNew").onclick = function () { openGatewayModal(null); };
    el("gwTable").addEventListener("click", function (ev) {
      var b = ev.target.closest("button");
      if (!b) return;
      /* 空态里的「清空筛选」也走这条委托：它同样是一个 button，
         所以必须在取 id 之前先认出来，否则会被当成"没有 id 的按钮"静默忽略。 */
      if (b.hasAttribute("data-clear-gw-filter")) { clearFilters("gw"); return; }
      var id = b.getAttribute("data-gw-edit") || b.getAttribute("data-gw-del");
      if (!id) return;
      var g = S.gateways.filter(function (x) { return String(x.id) === id; })[0];
      if (b.hasAttribute("data-gw-edit")) { openGatewayModal(g); return; }
      if (!confirm("删除网关 " + g.code + "？其下设备会变成「无网关」。")) return;
      req(B + "/gateways/" + g.id + "/", { method: "DELETE" }).then(function () {
        toast("已删除", "ok");
        return loadGateways().then(fillFilterSelects).then(loadSummary);
      }).catch(function (e) { toast(e.message, "err"); });
    });

    /* ---- 设备 ---- */
    bindFilterInput("devKw", "dev", loadDevices);
    bindFilterSelect("devStatus", "dev", loadDevices);
    bindFilterSelect("devGateway", "dev", loadDevices);
    el("btnDevNew").onclick = function () { openDeviceModal(null); };
    el("devTable").addEventListener("click", function (ev) {
      var b = ev.target.closest("button");
      if (!b) return;
      if (b.hasAttribute("data-clear-dev-filter")) { clearFilters("dev"); return; }
      var id = b.getAttribute("data-dev-edit") || b.getAttribute("data-dev-del") ||
        b.getAttribute("data-dev-probe") || b.getAttribute("data-dev-data");
      if (!id) return;
      var d = S.devices.filter(function (x) { return String(x.id) === id; })[0];
      if (b.hasAttribute("data-dev-data")) { showDeviceData(d); return; }
      if (b.hasAttribute("data-dev-probe")) { probeDevice(d.id); return; }
      if (b.hasAttribute("data-dev-edit")) { openDeviceModal(d); return; }
      if (!confirm("删除设备 " + d.code + "？其数据点会一起删除。")) return;
      req(B + "/devices/" + d.id + "/", { method: "DELETE" }).then(function () {
        toast("已删除", "ok");
        return loadDevices().then(loadSummary);
      }).catch(function (e) { toast(e.message, "err"); });
    });

    /* ---- 物模型 ---- */
    el("btnTmNew").onclick = openThingModelModal;
    el("tmList").addEventListener("click", function (ev) {
      var item = ev.target.closest("[data-tm]");
      if (!item) return;
      S.tmSel = Number(item.getAttribute("data-tm"));
      paintThingList(); paintThingDetail();
    });

    /* ---- 北向 ---- */
    el("nbSystems").addEventListener("click", function (ev) {
      var item = ev.target.closest("[data-nbsys]");
      if (!item) return;
      S.nbSys = Number(item.getAttribute("data-nbsys"));
      S.nbApi = null;
      paintSystems(); paintApis(); paintApiDetail();
    });
    el("nbApis").addEventListener("click", function (ev) {
      var item = ev.target.closest("[data-nbapi]");
      if (!item) return;
      S.nbApi = Number(item.getAttribute("data-nbapi"));
      paintApis(); paintApiDetail();
    });
    el("btnSysNew").onclick = function () { openSystemModal(null); };
    el("btnApiNew").onclick = function () {
      if (!S.systems.length) { toast("请先建一个对端系统", "err"); return; }
      openApiModal(null);
    };

    /* ---- 弹窗遮罩点击关闭 ---- */
    el("modal").addEventListener("click", function (ev) {
      if (ev.target === el("modal")) closeModal();
    });
    /* document 级监听必须能移除：它挂在 document 上，不随 DOM 销毁 */
    ON_KEYDOWN = function (ev) {
      if (!alive()) { teardown(); return; }
      if (ev.key === "Escape" && !el("modal").hidden) closeModal();
    };
    document.addEventListener("keydown", ON_KEYDOWN);
  }

  function debounce(fn, ms) {
    var t;
    return function (ev) {
      var self = this;
      clearTimeout(t);
      t = setTimeout(function () { fn.call(self, ev); }, ms);
    };
  }

  /* =====================================================================
     启动
     ===================================================================== */
  function boot() {
    /* 先清上一次的资源（SPA 反复进出：每次 x-if 重建都会再调一次） */
    teardown();
    /* 进入即重置筛选 —— **无条件**、没有"已初始化就跳过"的分支。
       用户为这个 bug 报了两次，第二次原话是「搜索过滤条件还是默认有 admin」。
       第一版在这里手写了一串 `S.gwKw = ""` + 清输入框，问题有两个：
         ① 清的是两份状态的其中一份（DOM 那份清、S 那份也清，但下一轮
            任何一处漏清就又脱钩）—— 现在只剩 resetFilters() 一份实现；
         ② 清完之后没有任何机制防住**再被写进来**（浏览器自动填充照样填）。
       所以 resetFilters() 之后，读值一律走 readFilters() 的 R2/R3 守卫。 */
    resetFilters();
    /* 主题只在独立页接管：SPA 里 html.dark 由主应用控制，
       这里再按 localStorage 覆盖一次，会让"主应用浅色、这一页深色"互相打架。 */
    var inSpa = !!document.getElementById("root");
    if (!inSpa) initMode();
    startClock();
    bind();
    /* 让浏览器别把这一页当登录表单：页面里唯一一个 type=password 是「上报令牌」
       （#ingestToken），浏览器据此认定本页有登录框，于是把保存的登录名填进
       **页面第一个文本框** —— 就是 #gwKw。new-password 让密码管理器跳过
       已保存凭据的自动填充（这个字段要的是设备令牌，本来就不该填登录密码：
       它会作为 Authorization: Bearer 发到上报接口，填错是拿管理员口令当令牌用）。 */
    var tok = el("ingestToken");
    if (tok) tok.setAttribute("autocomplete", "new-password");

    loadEnums()
      .then(function () {
        fillFilterSelects();
        return Promise.all([loadSummary(), loadGateways(), loadDevices(),
          loadThingModels(), loadSystems(), loadApis(), loadMachines()]);
      })
      .then(function () {
        fillFilterSelects();
        paintThingDetail();
        paintApiDetail();
        /* 横幅要同时看网关与设备两份数据（几个网关断了 + 几台设备 BAD），
           所以等 Promise.all 落地后再算一次；网关表本身只依赖网关自己的
           字段（device_count 是网关行上的），不需要在这里重画。 */
        paintCascade();
      })
      .catch(function (e) {
        toast("初始化失败：" + e.message, "err");
        var tb = el("gwTable").querySelector("tbody");
        if (tb) {
          tb.innerHTML = '<tr><td colspan="10"><div class="empty">' +
            '<i class="ms">error</i>接口加载失败：' + esc(e.message) +
            "<br><br><button class='btn' onclick='location.reload()'>重试</button>" +
            "</div></td></tr>";
        }
      });

    /* 30 秒刷新统计（只刷顶栏数字，不动正在编辑的表格） */
    TIMERS.refresh = setInterval(function () {
      if (!alive()) { teardown(); return; }
      loadSummary().catch(function () {});
    }, 30000);

    /* 自动填充的"迟到窗口"：没人能保证它在 load 之前发生（实测 Chrome 可以晚几秒）。
       所以只在前 20 秒每秒扫一次两个搜索框 —— 每次两个字符串比较，
       20 秒后自己停掉，不留常驻轮询，也不用 MutationObserver（改 value 不触发 DOM 变更）。 */
    var ticks = 0;
    TIMERS.guard = setInterval(function () {
      if (!alive()) { teardown(); return; }
      if (++ticks > 20) { clearInterval(TIMERS.guard); TIMERS.guard = null; return; }
      sweepUntouchedFilters();
    }, 1000);
  }

  /* SPA 的入口（base.html 的 x-if 分支用 x-init 调它，可重复调用） */
  window.openPageInit = boot;

  /* 独立页自启：**只在 #openPage 真的存在时**才跑。
     base.html 也会加载本文件，但 SPA 首屏没有这个容器 ——
     不加这个判断就会在每个 SPA 页面上对着 null 调 el()，抛错后整个脚本失效。 */
  function autoBoot() {
    if (!document.getElementById("openPage")) return;
    boot();
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", autoBoot);
  } else {
    autoBoot();
  }
  /* =====================================================================
     补刀：页面恢复 / 迟到写入
     ---------------------------------------------------------------------
     自动填充和"浏览器的表单值恢复"都不保证发生在什么时候：可能在 load 前，
     也可能在 load 之后几秒。所以这里给两个入口：
       pageshow(persisted)  —— bfcache 复原：DOM 与模块变量一起原样复活，
                               脚本不重跑，等于"上一次的页面"复活（包括那个 admin）。
       sweepUntouchedFilters() —— 只清"没人认领"的值（R2），不碰用户自己的筛选。
     ===================================================================== */
  function sweepUntouchedFilters() {
    if (!alive()) return;
    var gwBefore = domStr("gwKw");
    var devBefore = domStr("devKw");
    readFilters("gw"); readFilters("dev");
    if (gwBefore && gwBefore !== domStr("gwKw")) loadGateways().catch(function () {});
    if (devBefore && devBefore !== domStr("devKw")) loadDevices().catch(function () {});
  }
  window.addEventListener("pageshow", function (ev) {
    if (!ev.persisted || !alive()) return;
    resetFilters();
    loadEnums().then(fillFilterSelects).then(function () {
      return Promise.all([loadGateways(), loadDevices(), loadSummary()]);
    }).catch(function () {});
  });
})();
