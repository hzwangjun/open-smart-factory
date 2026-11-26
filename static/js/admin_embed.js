/* ============================================================
   Unfold 后台「嵌入模式」

   背景
   ----
   /admin/ 被 /app/ 的「后台管理」页以 iframe 载入时，Unfold 会渲染它自己的
   侧边栏（#nav-sidebar）与顶栏（#main 的第一个子块），与 /app/ 的外壳重复，
   看起来像"两个系统拼在一起"；并且 /admin/ 内部的链接（如"查看站点"指向 /）
   会在 iframe 里把 /app/ 再套一层，形成"跳脱 + 套娃"。

   本脚本在检测到自身处于 iframe（或 URL 带 ?embed=1）时：
     1. 隐藏 Unfold 自带的侧边栏与顶栏 —— 只留内容区，视觉上与 /app/ 融为一体；
     2. 拦截外跳链接：非 /admin/ 开头的链接改由顶层窗口打开，避免在 iframe 内套娃；
     3. 把当前路径/标题 postMessage 给父窗口，供 /app/ 同步面包屑（父窗口可忽略）。

   独立访问 /admin/ 时本脚本不生效 —— 后台仍保留完整导航。
   无依赖、无构建，纯原生 JS。
   ============================================================ */
(function () {
  var EMBEDDED = (function () {
    try {
      return window.self !== window.top;
    } catch (e) {
      return true; // 跨域取 top 会抛错，说明确实在 iframe 里
    }
  })() || /(?:^|[?&])embed=1(?:&|$)/.test(location.search);

  if (!EMBEDDED) return;

  var root = document.documentElement;
  root.classList.add("embedded");

  function hide(el) {
    if (el) { el.style.setProperty("display", "none", "important"); }
  }

  /* 安全隐藏：只隐藏"能明确识别为导航/页头"的元素。
     曾经这里写过 `main.firstElementChild` 兜底 —— Unfold 用 HTMX/Alpine 局部刷新后
     DOM 会被替换，一旦 #header-inner 取不到，兜底就会把**内容区**当成页头隐藏，
     表现就是"后台页面整片空白"。宁可少隐藏，也不能误伤内容。 */
  function safeHide(el) {
    if (!el) return false;
    if (el === document.body || el.id === "main" || el.id === "page") return false;
    // 不隐藏包含表格/表单等实质内容的容器
    if (el.querySelector("table, form, #content, .results, #result_list")) return false;
    hide(el);
    return true;
  }

  function apply() {
    // 1) 侧边栏：只从 #nav-sidebar 往上找"#page 的直接子元素"这一层，找到才隐藏
    var sidebar = document.getElementById("nav-sidebar");
    var page = document.getElementById("page");
    if (sidebar && page) {
      var n = sidebar;
      while (n && n.parentElement !== page) { n = n.parentElement; }
      if (n) { safeHide(n); }
    }

    // 2) 顶栏：必须真的找到 #header-inner，再取它在 #main 下的顶层容器。
    //    找不到就**什么都不做**（保持 Unfold 原样），绝不猜 firstElementChild。
    var hi = document.getElementById("header-inner");
    var main = document.getElementById("main");
    if (hi && main && main.contains(hi)) {
      var n2 = hi;
      while (n2 && n2.parentElement !== main) { n2 = n2.parentElement; }
      if (n2) { safeHide(n2); }
    }

    // 3) 移动端的侧边栏开关（侧栏已隐藏，它没有意义）
    var togglers = document.querySelectorAll("[x-on\\:click*='sidebarToggle']");
    for (var k = 0; k < togglers.length; k++) { safeHide(togglers[k]); }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", apply);
  } else {
    apply();
  }
  // Unfold 局部刷新（HTMX/Alpine）后 DOM 可能被替换，用 MutationObserver 兜住
  if (window.MutationObserver) {
    var mo = new MutationObserver(function () { apply(); });
    mo.observe(document.body, { childList: true, subtree: false });
  }

  /* ---------- 链接不跳脱 ---------- */
  document.addEventListener("click", function (e) {
    var a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (!a) return;
    var href = a.getAttribute("href") || "";

    // 锚点 / javascript: / 新窗口 不处理
    if (!href || href.charAt(0) === "#" || href.indexOf("javascript:") === 0) return;
    if (a.getAttribute("target") === "_blank") return;

    var isAdmin = href.indexOf("/admin/") === 0 || href.indexOf("/admin") === 0;
    if (isAdmin) {
      a.setAttribute("target", "_self");   // 后台内部导航留在 iframe 内
      return;
    }

    // 其余（/app/、/logout/、站外…）一律交给顶层窗口，避免 iframe 里套娃
    e.preventDefault();
    try {
      window.top.location.href = a.href;
    } catch (err) {
      window.location.href = a.href;
    }
  }, true);

  /* ---------- 通知父窗口（面包屑同步，父端可忽略） ---------- */
  function notify() {
    try {
      window.parent.postMessage(
        { type: "sf:admin:location", path: location.pathname, title: document.title },
        window.location.origin
      );
    } catch (e) { /* 跨域忽略 */ }
  }
  window.addEventListener("load", notify);
  window.addEventListener("hashchange", notify);
})();
