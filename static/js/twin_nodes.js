/* 孪生节点页：分类树（大类 → 子类，可折叠/展开）  2026-10-22
 * ============================================================================
 * 为什么用原生 <details> 而不是自己写折叠：
 *   折叠/展开是浏览器自带能力（可键盘操作、可被读屏识别），
 *   自己写一套就要自己处理 aria-expanded / 焦点 / 动画 —— 而需求只是"能折叠"。
 *
 * 层级（后端 /api/v1/twin/nodes/tree/ 给的）：
 *   大类 = 节点类型（区域轮廓 / 生产机台 / 仓储设备 / 参数化格口 / 纯模型）
 *   子类 = 所属区域（车间 / 库区；没挂区域的归「未归属」）
 *
 * 点子类 = 给列表加筛选（node_type + zone），点大类 = 只按类型筛。
 * 计数**始终是全厂数**，不随筛选变 —— 否则每点一次别的子树数就跳，越看越乱。
 */
(function () {
  "use strict";

  var API = "/api/v1/twin";

  function $(id) { return document.getElementById(id); }
  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  /* 读取当前列表用的筛选器（列表页自己的 filter 控件），点树时同步它 */
  function currentFilters() {
    var out = {};
    var nodes = document.querySelectorAll("[data-filter-key]");
    Array.prototype.forEach.call(nodes, function (el) {
      var k = el.getAttribute("data-filter-key");
      if (el.value) out[k] = el.value;
    });
    return out;
  }

  function appData() {
    /* 列表的筛选状态在 Alpine 根组件上（app.filters / app.loadList）。
       走它而不是自己改 URL —— 因为**列表取数时读的是 app.filters**，
       改 URL 不会触发重新取数（列表页不解析 hash 里的 query）。
       这就是"页面控件"与"外部脚本"之间最容易白改的地方。 */
    var el = document.querySelector("[x-data]");
    if (!el || !window.Alpine || !window.Alpine.$data) return null;
    try { return window.Alpine.$data(el); } catch (e) { return null; }
  }

  function applyFilter(nodeType, zoneId) {
    var app = appData();
    if (!app) return;
    app.filters = Object.assign({}, app.filters, {
      node_type: nodeType || "",
      zone: zoneId || "",
    });
    app.page = 1;              // 换筛选要回到第一页，否则可能停在一个空页上
    if (typeof app.loadList === "function") app.loadList();
  }

  function render(tree) {
    var box = $("twinNodeTree");
    if (!box) return;
    if (!tree || !tree.length) {
      box.innerHTML = '<div class="tree-empty">还没有节点（点「同步节点」从空间树生成）</div>';
      return;
    }
    var html = '<div class="tree-head">' +
      '<a href="javascript:;" data-act="all" class="tree-all">全部（' +
      tree.reduce(function (a, t) { return a + t.count; }, 0) + '）</a>' +
      '<span class="tree-hint">点子类筛选列表</span></div>';

    html += tree.map(function (t) {
      var kids = t.children.map(function (c) {
        return '<li><a href="javascript:;" data-act="leaf" data-type="' + esc(t.key) +
          '" data-zone="' + esc(c.zone_id || "") + '">' + esc(c.label) +
          '<b>' + c.count + "</b></a></li>";
      }).join("");
      /* details 默认展开第一个大类：刚进来时给个结构感，
         又不把 5 个大类全铺开（340 行会很长）。 */
      var open = tree.indexOf(t) === 0 ? " open" : "";
      return '<details class="tree-node"' + open + ">" +
        "<summary>" + esc(t.label) + "<b>" + t.count + "</b></summary>" +
        '<ul class="tree-kids">' + kids + "</ul></details>";
    }).join("");

    box.innerHTML = html;
  }

  function load() {
    var box = $("twinNodeTree");
    if (!box) return;
    fetch(API + "/nodes/tree/", { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (d) { render(d && d.tree); })
      .catch(function () {
        box.innerHTML = '<div class="tree-empty">分类加载失败，节点列表不受影响</div>';
      });
  }

  function bind() {
    var box = $("twinNodeTree");
    if (!box || box.dataset.bound === "1") return;
    box.dataset.bound = "1";
    box.addEventListener("click", function (e) {
      var a = e.target.closest("a[data-act]");
      if (!a) return;
      e.preventDefault();
      if (a.dataset.act === "all") applyFilter("", "");
      else applyFilter(a.dataset.type, a.dataset.zone);
    });
  }

  /* 取 IoT 设备候选，填进映射表单的下拉。
     为什么动态取而不是写死在 PAGES：设备清单会变（新增/下线），
     写死就是第二份真值 —— 界面上下拉里有一台已经不存在的设备，
     而它不会报错，只会在保存时被后端 400 才发现。 */
  function fillIotOptions() {
    var app = appData();
    if (!app || !app.cfg || !Array.isArray(app.cfg.form)) return;
    fetch(API + "/nodes/iot-options/", { credentials: "same-origin",
                                       headers: { Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var items = (d && d.items) || [];
        app.cfg.form.forEach(function (f) {
          if (f.key !== "dp_device_code") return;
          f.options = [{ value: "", label: "（不映射）" }].concat(items.map(function (x) {
            var np = (x.points || []).length;
            return {
              value: x.code,
              label: x.code + " · " + (x.name || "")
                + (np ? "（" + np + " 个点位）" : "（无点位）")
                + (x.used ? " · 已被占用" : ""),
            };
          }));
        });
      })
      .catch(function () { /* 取不到就保持空下拉，不挡页面 */ });
  }

  /* 入口：base.html 的 x-init 调它。
     为什么不用"包装 window.loadView"：列表页的 loadView 是 **Alpine 组件的方法**，
     不是 window 上的属性 —— 包装 window.loadView 等于包装一个不存在的东西，
     页面永远不触发（2026-10-22 实测：树不渲染）。
     x-init 挂在容器的 x-if 模板里，每次进入这一页都会重建 → 每次都会 init。 */
  window.twinNodesInit = function () {
    bind();
    load();
    fillIotOptions();
  };
})();
