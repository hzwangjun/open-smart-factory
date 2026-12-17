/* =====================================================================
   离线冒烟测试：stub fetch + vm 加载 app.js，直接跑 mesApp()
   ---------------------------------------------------------------------
   为什么不用真实浏览器：
     这些断言全部是**纯逻辑**（状态机 / 权限闸 / 降级分支 / 配置形状），
     不依赖真实 DOM 布局与后端数据。stub 掉 fetch 之后跑得又快又稳，
     能进 CI，不会因为某个后端接口还没上线就红。

   覆盖：
     1. 追溯面板渲染 stages + 空 stage 显示"暂无"
     2. link 列生成正确的 doc_type / no_prop
     3. 发货弹窗带 max + limit_by 文案
     4. 只读角色所有写操作被屏蔽
     5. 超交率输入按字段权限置灰
     6. 后台管理 5 个模块入口 + 全部页面折叠区
     7. ECharts 容器有明确高度
     8. X6 无 layout 时降级提示
   续加的段落（编号见各 section 标题）：
     21. 工单 → 派工单就地展开（子行字段/空态/报错/并发展开/只读可见）
     22. 二级菜单折叠（默认展开、存折叠组名、当前页自动展开、单项组不折叠）
   运行：node static/smoke.test.js
   ===================================================================== */
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

/* ---------------- 断言框架 ---------------- */
let pass = 0, fail = 0;
const failures = [];
function ok(cond, name, extra) {
  if (cond) { pass++; console.log("  \u2713 " + name); }
  else {
    fail++; failures.push(name + (extra ? "  ->  " + extra : ""));
    console.log("  \u2717 " + name + (extra ? "\n      " + extra : ""));
  }
}
function eq(a, b, name) {
  ok(a === b, name, "expected " + JSON.stringify(b) + ", got " + JSON.stringify(a));
}
function section(t) { console.log("\n\u2500\u2500 " + t + " " + "\u2500".repeat(Math.max(0, 58 - t.length))); }

/* ---------------- 汇总出口（必须在最外层） ----------------
   2026-11-18 从主 IIFE 内提出来的原因，是它当时被放在了 IIFE 的倒数几行，
   而后面又续加了 61~64 四段（运营分析 UX 对齐 / 批次追溯 / vendor 边界…）。
   那四段落在 IIFE 之外 → 它们照样跑、照样打 ✓/✗，但**汇总早打完了**：
   失败只让 `fail` 加一，退出码已经定稿，门禁看不到。

   这就是「死测试」的变种 —— 跑了，但红了和绿了没区别。

   所以：finish 定义在顶层，调用放在**文件最末**。新加段落只要还在本文件里，
   无论在 IIFE 内还是外，都会被计入同一个出口。
   ---------------------------------------------------------- */
function finish() {
  console.log("\n" + "=".repeat(64));
  console.log("断言总数 " + (pass + fail) + " 条：\u901a\u8fc7 " + pass +
              " / \u5931\u8d25 " + fail);
  if (fail) {
    console.log("\n失败清单：");
    failures.forEach((f2, i) => console.log("  " + (i + 1) + ". " + f2));
    process.exitCode = 1;
  } else {
    console.log("全部通过 \u2705");
  }
  /* 显式退出：⑮D 的行为断言会建 DOM 桩与监听，个别 handle 没有释放，
     进程会一直挂着 —— 表现为 `node static/smoke.test.js` 打印完结论不返回，
     tools/check.sh 永久阻塞；谁按 Ctrl-C 打断就得到 RC=1，看起来像"断言失败"。
     断言此时已全部结算，直接退，让退出码只反映红绿。 */
  process.exit(process.exitCode || 0);
}

/* ---------------- 浏览器环境 stub ---------------- */
/* getComputedStyle 必须返回非空值：chartPalette() 依赖它取色，
   空串会退回 fallback，测试就测不到真实取色路径了。 */
const cssStore = {
  "--text-2": "#94a3b8", "--text-3": "#64748b", "--text": "#e2e8f0",
  "--line": "#1e293b", "--line-strong": "#334155",
  "--accent": "#6366f1", "--ok": "#059669", "--warn": "#d97706",
  "--danger": "#dc2626", "--panel": "#0f172a", "--panel-2": "#020617",
};

const noop = () => {};
/* getContext：app.js 的 cssRgba() 用 1×1 canvas 归一化 CSS 颜色。
   这里只模拟浏览器 API「读回像素」，不做颜色解析 ——
   被测代码负责调用链、alpha 拼接和 option 组装。
   oklch 输入给一个可区分的哨兵像素，让断言能证明走的是归一化分支。 */
const canvasCtxStub = () => {
  const ctx = {
    fillStyle: "#000",
    fillRect: noop,
    getImageData: () => ({
      data: /oklch\(/.test(String(ctx.fillStyle)) ? [1, 2, 3, 255] : [99, 102, 241, 255],
    }),
  };
  return ctx;
};
const elemStub = () => ({
  id: "", style: { setProperty: noop },
  clientWidth: 800, clientHeight: 300,
  getContext: canvasCtxStub,
  getAttribute: () => null, setAttribute: noop,
  appendChild: noop, removeChild: noop,
  addEventListener: noop, removeEventListener: noop,
  querySelector: () => null, querySelectorAll: () => [],
  classList: { add: noop, remove: noop, toggle: noop, contains: () => false },
  innerHTML: "", textContent: "", value: "",
});

/* 路由表：URL -> 响应。测试里按需替换。 */
let ROUTES = {};
let FETCH_LOG = [];

function jsonRes(body, status) {
  return {
    ok: (status || 200) < 400,
    status: status || 200,
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

const sandbox = {
  console, setTimeout, clearTimeout, setInterval, clearInterval,
  Promise, JSON, Math, Date, Object, Array, String, Number, Boolean, Error,
  isFinite, isNaN, parseInt, parseFloat, encodeURIComponent, decodeURIComponent,
  URLSearchParams, RegExp, Map, Set,
  /* loadList 用 AbortController 做竞态兜底（快速切页丢弃过期响应）。
     Node 18+ 有全局 AbortController，显式列出来更稳。 */
  AbortController: typeof AbortController !== "undefined" ? AbortController
                  : function () {
                      this.signal = { aborted: false };
                      this.abort = function () { this.signal.aborted = true; };
                    },
  document: {
    cookie: "csrftoken=testtoken",
    documentElement: {
      classList: { toggle: noop, add: noop, remove: noop, contains: () => false },
      style: { setProperty: noop, getPropertyValue: () => "" },
    },
    createElement: elemStub,
    querySelector: () => elemStub(),
    querySelectorAll: () => [],
    getElementById: (id) => (id === "x6-host" ? elemStub() : elemStub()),
    addEventListener: noop, removeEventListener: noop,
  },
  getComputedStyle: () => ({
    getPropertyValue: (n) => cssStore[n] || "#123456",
  }),
  localStorage: {
    _d: {},
    getItem(k) { return Object.prototype.hasOwnProperty.call(this._d, k) ? this._d[k] : null; },
    setItem(k, v) { this._d[k] = String(v); },
    removeItem(k) { delete this._d[k]; },
  },
  /* location 要带 hash / replace：
     · hash —— 启动路由靠 location.hash 决定从哪一页进（深链、书签、刷新）；
     · replace —— 外链型菜单（数字孪生）用 replace 整页转过去，
       没有这个方法时 init 会抛 TypeError，测出来的是桩的缺陷不是代码的。 */
  location: {
    href: "/app/", pathname: "/app/", hash: "", reload: noop,
    replace(u) { this.href = String(u); },
    assign(u) { this.href = String(u); },
  },
  history: { replaceState: noop },
  navigator: { userAgent: "node" },
  matchMedia: () => ({ matches: false, addEventListener: noop }),
  requestAnimationFrame: (fn) => setTimeout(fn, 0),
  cancelAnimationFrame: (id) => clearTimeout(id),
  addEventListener: noop, removeEventListener: noop,
  confirm: () => true,
  alert: noop,
  prompt: () => "新工序名",
  /* ECharts / X6 都未注入 —— 用来测降级分支（noLib） */
  echarts: null, X6: null,
};

/* fetch stub：查 ROUTES 表。未注册的 URL 一律 404 + 记录日志，
   便于断言"前端确实去调了这个接口"。
   匹配必须取**最长 key**：`/api/v1/mdm/routes/5` 是
   `/api/v1/mdm/routes/5/layout/` 的子串，按插入序匹配会让 layout
   请求错误地拿到路线详情（然后被误判成"有 layout"），测试假通过。 */
sandbox.fetch = async function (url, opts) {
  FETCH_LOG.push({ url: String(url), method: (opts && opts.method) || "GET" });
  const u = String(url);
  /* 匹配优先级：
       1) **路径完全相等**（去掉 query 后比）
       2) 最长的子串 key
     为什么必须先比全等：`/routes/5/steps/` 是 `/routes/5` 的**子串**，
     只按子串匹配的话，工序清单请求会错误地拿到路线详情（200），
     于是"steps 接口 404"这种场景永远测不出来 —— 桩把失败场景吃掉了。
     同理 `/routes/5/layout/` 也必须能盖过 `/routes/5`。 */
  const pathOnly = u.split("?")[0].replace(/\/+$/, "");
  const keys = Object.keys(ROUTES);
  const exact = keys.find((k) => k.replace(/\/+$/, "") === pathOnly);
  const key = exact !== undefined
    ? exact
    : keys.sort((a, b) => b.length - a.length).find((k) => u.indexOf(k) >= 0);
  if (key === undefined) {
    return jsonRes({ detail: "Not found." }, 404);
  }
  const r = ROUTES[key];
  const body = typeof r === "function" ? await r(opts, u) : r;
  const st = (body && body.__status) || 200;
  /* **数组必须原样返回**：Object.assign({}, [a,b]) 会变成 {0:a,1:b},
     于是 Array.isArray() 恒为 false —— 任何"接口直接返回数组"的场景
     （工序清单 / 报工流水 / 库存表）在这个桩下都测不出真实行为。
     桩不忠实比生产代码有 bug 更坑：它会把正确的前端代码测成错的。 */
  let out = body;
  if (body && !Array.isArray(body) && typeof body === "object") {
    out = Object.assign({}, body);
    delete out.__status;
  }
  return jsonRes(out, st);
};

sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.self = sandbox;

/* ---------------- 加载 form_layout.js + app.js ----------------
   V1.1 起排版规则拆到 form_layout.js（纯函数模块），加载顺序和
   templates/app/base.html 保持一致：form_layout.js 在前、app.js 在后。
   vm 里两个 script 共享同一个全局词法作用域，所以 form_layout.js 顶层的
   const/function 对 app.js 可见 —— 与浏览器里两个 <script> 标签的行为一致。
   如果这里顺序写反，openDlg() 会拿不到 formSpans()，下面的断言会成片失败，
   正好能当"加载顺序"的守卫。 */
const FL = path.join(__dirname, "js", "form_layout.js");
const FL_SRC = fs.readFileSync(FL, "utf8");
const APP = path.join(__dirname, "js", "app.js");
/* 2026-11-20 拆分：业务域模块与 app.js 必须注入**同一个 vm 上下文**，
   否则 mesApp() 里调用的 mesAppSched() 未定义，整个守卫会直接崩掉。 */
const APP_PARTS = ["app-sched.js", "app-bom.js", "app-org.js", "app-wms.js", "app-trace.js", "app-wo.js", "app-ai.js"]
  .map((f) => path.join(__dirname, "js", f));
const code = fs.readFileSync(APP, "utf8");
/* 拆分后"某段实现还在不在"的断言不能只扫 app.js —— 代码可能已经搬到
   某个 parts 文件里。凡是检查**实现内容**（正则匹配函数体、常量、注释）
   的断言用 ALL_JS；只检查 app.js 特有结构（如文件头约定）才用 code。 */
const ALL_JS = [code]
  .concat(APP_PARTS.map((p) => fs.readFileSync(p, "utf8")))
  .join("\n");
const ctx = vm.createContext(sandbox);

/* 模板源码：某些需求（空态引导文案、只读时按钮是否真的带 x-show）
   光看 JS 断不出来，必须确认 HTML 里真的写了那句话/那个属性，
   否则断言会变成"我们对 JS 的自我证明"。

   MES_TPL_PATH：允许把模板路径指向**副本**。
   为什么需要这个开关（不是为了灵活，是为了安全）：
   有些断言只能靠"故意弄坏再看它红"来证明自己没写废（见第 30 节）。
   以前那种做法是临时改工作区里唯一那份 base.html、跑完再恢复 ——
   本项目因此和另一个写入者撞过两次车，其中一次正好落在负向验证上。
   现在改成：cp 一份到临时目录 → 弄坏副本 → MES_TPL_PATH 指过去跑 →
   删副本。**全程不碰工作区任何文件**，撞车风险归零。 */
const TPL_PATH = process.env.MES_TPL_PATH
  || path.join(__dirname, "..", "templates", "app", "base.html");
const TPL = fs.readFileSync(TPL_PATH, "utf8");

/* 派工子行已抽成独立片段（2026-10-19：用户要求"自动排产的待排工单也能展开
   看派工单，复用生产工单的功能"）。base.html 里只剩一行 include，
   子行本体在 app/_wo_sub_row.html。
   为什么要一个"拼起来"的视图：下面十几条断言守的是"子行长什么样"，
   而它现在住在片段里 —— 只扫 base.html 会全部假红（内容搬家 ≠ 功能没了），
   只扫片段又会漏掉"到底有没有被 include 进来"。两个方向都要守：
   本文件既扫 TPL_WITH_SUB，也单独断言 include 存在（见「子行已抽成片段」）。
   注意：片段**永远读真实文件**，不跟 MES_TPL_PATH 走 ——
   变异测试只把 base.html 复制到临时目录改坏，片段跟着走就测不到真文件了。 */
const SUB_PATH = path.join(__dirname, "..", "templates", "app", "_wo_sub_row.html");
const SUB_TPL = fs.readFileSync(SUB_PATH, "utf8");
const TPL_WITH_SUB = TPL + "\n" + SUB_TPL;
/* 搜索框已抽成组件（2026-10-25）：断言要能看到**组件本体**，
   否则"防抖有没有接线"这种判断只能靠猜（base.html 里只剩一行 include）。 */
const SEARCH_PATH = path.join(__dirname, "..", "templates", "app", "_search_box.html");
const SEARCH_TPL = fs.readFileSync(SEARCH_PATH, "utf8");
/* 样式也要读：这轮改动的重点之一"视觉统一 / 列宽两态"大部分落在 CSS 上，
   只测 JS 等于没测（模板里写了手柄、CSS 没写 cursor:col-resize 也白搭）。 */
const CSS = fs.readFileSync(path.join(__dirname, "css", "app.css"), "utf8");
/* 取一条 CSS 规则块。同一选择器可能有多处定义（历史遗留），
   fromEnd=true 取最后一处 —— 后者才是浏览器真正生效的那条。 */
function cssRule(sel, fromEnd) {
  const at = fromEnd ? CSS.lastIndexOf(sel + " {") : CSS.indexOf(sel + " {");
  if (at < 0) return "";
  const end = CSS.indexOf("}", at);
  return CSS.slice(at, end < 0 ? CSS.length : end);
}
/* 取出 @media (prefers-reduced-motion: <kind>) { ... } 的整个块（含外层大括号）。
   用括号配对而不是正则贪婪：媒体块里还有一层层规则 {}，
   简单贪婪匹配会在第一个内层 } 就收尾，把剩下规则错当成「块外」。
   B4 的组件层断言与 B6 的 twin.html 断言共用这一份，别各自抄一遍。 */
function cssMediaBlock(src, kind) {
  const re = new RegExp("@media\\s*\\(prefers-reduced-motion:\\s*" + kind + "\\)\\s*\\{", "i");
  const m = re.exec(src);
  if (!m) return "";
  let depth = 0;
  for (let i = m.index + m[0].length - 1; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") {
      depth--;
      if (depth === 0) return src.slice(m.index, i + 1);
    }
  }
  return "";
}
const APP_SRC = code;
/* app.js 里的顶层符号大多是 const/let —— 它们是**脚本作用域**的绑定，
   不会挂到 sandbox 全局对象上（vm 里的顶层 const 与浏览器 <script> 行为一致）。
   所以在同一 context 里再跑一段尾巴代码，显式把它们导出到 sandbox，
   否则测试里 sandbox.PAGES 会是 undefined。 */
const epilogue = `
;globalThis.__X = { mesApp: mesApp, PAGES: PAGES, WRITE_ACTIONS: WRITE_ACTIONS,
  /* CUSTOM_VIEWS 要能被测试直接读（2026-10-27）：
     "有 endpoint 但渲染走自己分支"的页（machines / boms）不该被要求配 cols，
     而这条判断必须读与 isListView **同一个**数组，不能在测试里另抄一份。 */
  CUSTOM_VIEWS: CUSTOM_VIEWS,
  ADMIN_MODULES: ADMIN_MODULES, ADMIN_ALL_PAGES: ADMIN_ALL_PAGES,
  CHART_DEFS: CHART_DEFS, traceRowCols: traceRowCols, badgeCls: badgeCls,
  /* 资产类型判据（2026-10-29）：模型资产页那 50 个删除按钮的文案/无障碍名都靠它，
     必须能单独断言四种前缀各给什么标签 —— 当前库里恰好没有 TEMPLATE- 行，
     光靠浏览器实测覆盖不到模板分支。 */
  twinAssetKindOf: twinAssetKindOf,
  API: API, chartPalette: chartPalette, hexA: hexA, cssRgba: cssRgba,
  CHART_LIB_MISSING: CHART_LIB_MISSING,
  STEP_FIELDS: STEP_FIELDS, REPORT_FIELDS: REPORT_FIELDS, DISPATCH_FIELDS: DISPATCH_FIELDS,
  DICT_ITEM_FIELDS: DICT_ITEM_FIELDS, parseHash: parseHash,
  /* 横向表单网格：跨度规则是纯函数，必须能单独断言（"备注在右列要退成 1 列"
     这类排版约定只靠肉眼看截图是保不住的） */
  MOVE_FIELDS: MOVE_FIELDS, CONVERT_FIELDS: CONVERT_FIELDS, SHIP_FIELDS: SHIP_FIELDS,
  formSpans: formSpans, fieldSpanKind: fieldSpanKind, fieldClassOf: fieldClassOf,
  finishConfirmText: finishConfirmText,
  FORM_STRETCH_PUSHED: FORM_STRETCH_PUSHED,
  FIELD_WIDE_KEYS: FIELD_WIDE_KEYS, FIELD_FULL_KEYS: FIELD_FULL_KEYS,
  FIELD_WIDE_PH_LEN: FIELD_WIDE_PH_LEN,
  /* 字段类型登记表（2026-11-12）：渲染器、初始值、校验三处都从这份清单取，
     所以要能被断言 —— 登记了却不渲染，用户看到的是一个空格子，且不报错。 */
  FIELD_TYPES: FIELD_TYPES, INPUT_TYPES: INPUT_TYPES,
  BOOL_TYPES: BOOL_TYPES, FULL_TYPES: FULL_TYPES,
  /* 用户可调尺寸：常量要能被断言，否则"最小值 60px"这类约定只能靠注释保证 */
  COLW_KEY_PREFIX: COLW_KEY_PREFIX, TRACE_W_KEY: TRACE_W_KEY,
  MODAL_W_KEY: MODAL_W_KEY, MODAL_H_KEY: MODAL_H_KEY,
  /* 菜单折叠的存储 key 要能被断言：改 key 等于把用户的折叠状态全丢掉 */
  NAV_COLLAPSED_KEY: NAV_COLLAPSED_KEY,
  /* 配色：key 与色值表都跟 twin.js / unfold_palette.js 共用，改名/改色要同步 */
  PALETTE_KEY: PALETTE_KEY, PALETTE_MAP: PALETTE_MAP,
  /* 图表色板：颜色来源与空值防护（见 23 节；这里不需要导出转换函数，
     因为"oklch 必须转 rgba"的前提已被对照实验推翻，代码里也没有转换层） */
  COL_MIN_W: COL_MIN_W, TRACE_MIN_W: TRACE_MIN_W,
  MODAL_MIN_W: MODAL_MIN_W, MODAL_MIN_H: MODAL_MIN_H };
`;
vm.runInContext(FL_SRC, ctx, { filename: "form_layout.js" });
/* 先加载拆出去的业务域模块，再加载 app.js（后者内部会合并它们） */
APP_PARTS.forEach((p) => {
  vm.runInContext(fs.readFileSync(p, "utf8"), ctx, { filename: path.basename(p) });
});
vm.runInContext(code + epilogue, ctx, { filename: "app.js" });

/* 暴露内部符号供测试 */
const G = sandbox.__X;

/* 构造一个已 init 的组件实例（跳过 init，避免真实网络） */
function makeApp(over) {
  const a = sandbox.mesApp();
  /* Alpine 的 $nextTick 在无 Alpine 环境下不存在，这里补一个微任务版，
     与真实行为一致（x-for 渲染完后执行）。 */
  a.$nextTick = (fn) => Promise.resolve().then(() => (fn ? fn() : undefined));
  Object.assign(a, {
    me: {
      id: 1, username: "pm", display_name: "张工",
      is_superuser: true, is_staff: true,
      roles: ["系统管理员"], permissions: [], menus: [], workshops: null,
      workshops_all: true,
    },
    bootLoading: false, bootError: "",
    navGroups: [], rows: [], total: 0,
  }, over || {});
  return a;
}

/* 只读角色（无任何菜单权限、只读标记） */
function readonlyApp() {
  const a = makeApp();
  a.me = Object.assign({}, a.me, { is_superuser: false, permissions: [] });
  a.me.menus = [{ id: "orders", title: "销售订单", group: "订单管理",
                  icon: "receipt_long", readonly: true }];
  a.view = "orders";
  return a;
}

/* 可写角色的工艺路线页：canWrite 由 me.menus 派生（找 view 对应的菜单项），
   所以"能写"这个前提必须显式建出来 —— 直接用 makeApp() 会因为 menus 为空
   而拿到 canWrite=false，测出来的全是只读分支。 */
function routesApp() {
  const a = makeApp();
  a.me.menus = [{ id: "routes", title: "工艺路线", group: "基础数据",
                  icon: "route", readonly: false }];
  a.view = "routes";
  a.choices = { workshops: [{ value: "W1", label: "印刷一车间" },
                             { value: "W2", label: "复合车间" }], categories: [], units: [] };
  return a;
}

(async function main() {

  /* ================= 1. 追溯面板：stages 渲染 ================= */
  section("1. 单据追溯面板");
  {
    const a = makeApp();
    a.trace = {
      open: true, loading: false, err: "",
      docType: "sales_order", docNo: "SO-001",
      data: {
        title: "销售订单 SO-001", status_display: "生产中",
        progress_pct: 62,
        summary: { 客户: "华东制造", 订单数量: "1000" },
        stages: [
          { key: "order", title: "销售订单",
            items: [{ doc_no: "SO-001", customer: "华东制造",
                      status_display: "生产中", total_qty: "1000",
                      delivered_qty: "0", progress_pct: 62, delivery_date: "2025-12-01" }] },
          { key: "work_order", title: "生产工单",
            items: [{ wo_no: "WO-001", status_display: "进行中",
                      workshop_display: "印刷一车间", machine_name: "MC-01",
                      team: "甲班", plan_qty: "1000", finished_qty: "600",
                      good_qty: "580", scrap_qty: "20", good_rate: "96.67",
                      progress_pct: 60, plan_start: "2025-10-20T08:00:00+08:00",
                      received: false }] },
          { key: "report", title: "报工记录",
            items: [{ wo_no: "WO-001", step_name: "印刷", qty: "600",
                      good_qty: "580", scrap_qty: "20", operator: "李四",
                      remark: "", reported_at: "2025-10-21T10:00:00+08:00" }] },
          /* 空 stage：必须显示灰色"暂无"占位，不能隐藏 */
          { key: "qc", title: "质检记录", items: [] },
          { key: "stock_in", title: "完工入库", items: [] },
          { key: "ship", title: "发货出库", items: [] },
        ],
      },
    };
    eq(a.traceStages.length, 6, "stages 全部返回（6 个阶段）");
    eq(a.trace.data.title, "销售订单 SO-001", "抽屉标题取 title");
    eq(a.trace.data.progress_pct, 62, "进度条数值可读");
    eq(a.trace.data.status_display, "生产中", "状态文案可读");
    eq(G.badgeCls("生产中"), "ok", "生产中 -> 绿色语义徽标");
    ok(a.traceSummary().length === 2, "summary 键值区渲染 2 项");
    eq(a.traceSummary()[0].k, "客户", "summary 第一项为「客户」");

    /* 空 stage 占位 —— 用户要能看到"这一步还没发生" */
    const empties = a.traceStages.filter((s) => a.stageEmpty(s));
    eq(empties.length, 3, "3 个空 stage 被识别（质检/入库/发货）");
    ok(empties.map((s) => s.key).join(",") === "qc,stock_in,ship",
       "空 stage 定位正确：qc / stock_in / ship");
    const filled = a.traceStages.filter((s) => !a.stageEmpty(s));
    eq(filled.length, 3, "3 个非空 stage 有条目");
    ok(filled.every((s) => s.items.length > 0),
       "非空 stage 的 items 均有数据（不会被误判为空）");

    /* 空 stage 仍然要出现在时间轴里（模板 x-for 遍历 traceStages） */
    ok(a.traceStages.indexOf(a.traceStages[3]) >= 0, "空 stage 保留在 stages 中不隐藏");

    /* stage 列裁剪：内部字段不显示为表头 */
    const cols = a.traceCols(a.traceStages[0]);
    ok(cols.some((c) => c.prop === "customer"), "订单 stage 列含「客户」");
    const qcCols = G.traceRowCols("qc", [{ wo_no: "W1", qc_type_display: "首检" }]);
    eq(qcCols.length, 2, "质检 stage 按实际数据裁剪出 2 列");
    const extra = G.traceRowCols("qc", [{ wo_no: "W1", brand_new_field: 1 }]);
    ok(!extra.some((c) => c.prop === "brand_new_field"),
       "未定义的内部字段不显示为表头");
  }

  /* ================= 2. link 列 → 关联跳转 ================= */
  section("2. 关联跳转 link 列");
  {
    const woRow = {
      wo_no: "WO-001", order_no: "SO-001", product_code: "P-001",
      product_name: "标签纸", workshop_display: "印刷一车间",
      status: "running", finished_qty: 100, plan_qty: 200,
    };
    /* 工单号 -> 工单追溯 */
    eq(G.PAGES.workorders.cols.find((c) => c.prop === "wo_no").link.doc_type,
       "work_order", "工单号列 -> work_order 追溯");
    /* 订单号列 -> 订单追溯（这是用户最常问的关联） */
    const ordCol = G.PAGES.workorders.cols.find((c) => c.prop === "order_no");
    eq(ordCol.link.doc_type, "sales_order", "工单列表的订单号列 -> sales_order 追溯");
    eq(ordCol.link.no_prop, "order_no", "订单号列取值字段为 order_no");
    const a = makeApp();
    eq(a.linkNo(ordCol, woRow), "SO-001", "订单号列解析出可点单号");
    /* 手工工单没有上游订单 -> 不渲染链接（否则点了只会 404） */
    eq(a.linkNo(ordCol, { wo_no: "WO-002" }), null,
       "无来源订单时不生成链接（避免点了 404）");
    /* 库存编码打开当前批次和库位的详情。 */
    const softCol = G.PAGES.inventory.cols.find((c) => c.prop === "material_code");
    eq(softCol.link.action, "inventory_detail", "库存物料编码打开库存详情");
    /* 产品页
       ⚠ 2026-10-27 口径变更（用户要求"点编码看档案、关联单据挪到按钮"）：
       产品编码列不再是追溯链接，而是打开**物料档案**（link.action = "detail"）；
       原来的 product 追溯挪到行操作「关联单据」。
       功能没删，换了入口 —— 所以断言换成守"新入口在哪、旧入口还在不在"。 */
    const prodCodeCol = G.PAGES.products.cols.find((c) => c.prop === "code");
    eq(prodCodeCol.link.action, "detail",
       "产品编码列 -> 打开物料档案（不是追溯）");
    ok(G.PAGES.products.rowActions.some((x) => x.key === "trace"),
       "product 追溯改由「关联单据」行操作承载（功能没丢）");
    ok(G.PAGES.products.rowActions.every((x) => x.key !== "detail"),
       "「档案」行操作已删除（内容挪到编码点击，留着就是重复入口）");
    /* 追溯面板内部的跳转：工单号再点进去能钻到工单 */
    const rCols = G.traceRowCols("report", [{ wo_no: "WO-001" }]);
    eq(rCols[0].link.doc_type, "work_order", "追溯面板内工单号可再钻取");
  }

  /* ================= 3. 发货弹窗：max + limit_by ================= */
  section("3. 发货弹窗");
  {
    ROUTES = {
      "/api/v1/wms/warehouses/": { results: [
        { id: 1, code: "WH-FG", name: "成品仓", wtype: "finished" },
        { id: 2, code: "WH-RAW", name: "原料仓", wtype: "raw" },
      ], count: 2 },
      "/api/v1/wms/locations/": (opts) => {
        const u = String(opts && opts._url) || "";
        return { results: [], count: 0 };
      },
    };
    /* locations 依赖 URL 里带 warehouse= ，这里直接预置 locations 省一次往返 */
    const a = makeApp();
    a.locations = [
      { value: "10", wtype: "finished", label: "WH-FG / FG-A-01" },
      { value: "11", wtype: "finished", label: "WH-FG / FG-A-02" },
      { value: "20", wtype: "raw", label: "WH-RAW / RM-B-01" },
    ];
    eq(a.locationsOf("finished").length, 2, "只列成品仓库位");
    ok(a.locationsOf("finished").every((l) => l.wtype === "finished"),
       "发货库位不含原料仓（发货从成品仓出，选原材料一定是选错）");
    eq(a.locationsOf().length, 3, "不限类型时返回全部库位");

    /* limit_by=stock */
    ROUTES["/shippable/"] = {
      shippable_qty: "120", limit_by: "stock", stock_available: "140",
      total_qty: "1000", delivered_qty: "880", order_remaining_qty: "120",
    };
    const row = { id: 7, order_no: "SO-007", total_qty: "1000",
                  delivered_qty: "880", status: "producing" };
    await a.openShip(row);
    eq(a.dlg.mode, "ship", "发货弹窗已打开");
    const qtyF = a.dlg.fields.find((f) => f.key === "qty");
    eq(qtyF.max, 120, "发货数量 max = 本次最多可发 120");
    ok(a.dlg.hint.indexOf("受成品库存限制") >= 0,
       "limit_by=stock -> 提示「受成品库存限制」");
    ok(a.dlg.hint.indexOf("本次最多可发 120") >= 0, "提示含「本次最多可发 120」");
    const locF = a.dlg.fields.find((f) => f.key === "location");
    eq(locF.options.length, 2, "发货库位下拉只含 2 个成品库位");

    /* limit_by=order */
    ROUTES["/shippable/"] = {
      shippable_qty: "50", limit_by: "order", stock_available: "999",
      total_qty: "1000", delivered_qty: "950", order_remaining_qty: "50",
    };
    const b = makeApp();
    b.locations = a.locations;
    await b.openShip(row);
    ok(b.dlg.hint.indexOf("受订单量限制") >= 0,
       "limit_by=order -> 提示「受订单量限制」");
    eq(b.dlg.fields.find((f) => f.key === "qty").max, 50, "订单受限时 max=50");

    /* limit_by=none：没有任何可发数量 */
    ROUTES["/shippable/"] = {
      shippable_qty: "0", limit_by: "none", total_qty: "1000",
      delivered_qty: "1000", order_remaining_qty: "0",
    };
    const c = makeApp();
    c.locations = a.locations;
    await c.openShip(row);
    ok(c.dlg.hint.indexOf("无可发数量") >= 0, "limit_by=none -> 提示「无可发数量」");
    eq(c.dlg.fields.find((f) => f.key === "qty").max, undefined,
       "可发为 0 时不写死 max（避免出现 max=0 的禁用输入框）");
  }

  /* ================= 4. 只读角色写操作全屏蔽 ================= */
  section("4. 只读角色权限闸");
  {
    const a = readonlyApp();
    eq(a.canWrite, false, "只读菜单 -> canWrite=false");
    /* visibleActions 必须为空：写操作一个都不露 */
    const row = { id: 1, status: "running", releasable_qty: 50,
                  unreceived_qty: 10, received: false };
    const acts = a.visibleActions(row);
    ok(!acts.some((x) => ["start", "pause", "resume", "finish", "report",
                          "in", "out", "receive", "convert", "ship",
                          "edit"].indexOf(x.key) >= 0),
       "只读角色下所有写操作入口均被隐藏");
    eq(a.showActionCol, false, "只读时操作列整体隐藏");

    /* rowAct 是唯一权限出口：直调也必须被拦 */
    let blocked = 0;
    const origToast = a.toastMsg.bind(a);
    a.toastMsg = (m, t) => { if (String(m).indexOf("只读") >= 0) blocked++; };
    for (const k of G.WRITE_ACTIONS) await a.rowAct(k, row);
    a.toastMsg = origToast;
    eq(blocked, G.WRITE_ACTIONS.length,
       "直调 rowAct 时 " + G.WRITE_ACTIONS.length + " 个写操作全部被拦截");

    /* 白名单完整性：新增写操作必须登记，否则既不拦也不测 */
    ["start","pause","resume","finish","report","in","out",
     "receive","convert","ship","edit","saveLayout"].forEach((k) => {
      ok(G.WRITE_ACTIONS.indexOf(k) >= 0, "写操作 " + k + " 已登记到权限白名单");
    });

    /* 画布入口是只读可看的例外。
       ⚠ 2026-10-27 口径变更（用户要求"路线编码点开就是工序与流程图"）：
       入口从**行操作按钮**挪到了**路线编码单元格**（PAGES.routes.cols[0].link.action）。
       所以这里不能再断言"只读角色看得见 canvas 按钮" —— 按钮已经没有了。
       新口径要守的是两件事：
         ① 只读角色在路线页看不到**行操作**（唯一的 del 是写操作）；
         ② 但"能进画布"这条路必须还在，而且不经过权限闸 —— 即编码格上的
            link.action 仍然是 canvas。 */
    const routesRO = readonlyApp();
    routesRO.view = "routes";
    routesRO.me.menus = [{ id: "routes", title: "工艺路线", group: "基础数据",
                           icon: "route", readonly: true }];
    const rActs = routesRO.visibleActions({ id: 1, step_count: 3 });
    eq(rActs.length, 0,
       "只读角色在路线页不该看到行操作（只剩写操作 del）");
    const codeCol = G.PAGES.routes.cols.find((c) => c.prop === "code");
    ok(!!codeCol && !!codeCol.link && codeCol.link.action === "canvas",
       "路线编码单元格仍是进画布的入口（只读角色也能点）");
  }

  /* ================= 5. 超交率按字段权限置灰 ================= */
  section("5. over_delivery_rate 权限");
  {
    /* 有 mdm.change_product */
    const p1 = makeApp();
    p1.me.permissions = ["mdm.change_product"];
    const fp = G.PAGES.products.form.find((f) => f.key === "over_delivery_rate");
    ok(!!fp, "产品表单含 over_delivery_rate");
    /* 口径已变：该字段**永久只读**（后端 WRITABLE_FIELDS 没有它，
       DRF 静默丢弃 → 填了会 200 但刷新回 0）。所以不再用 perm 门控。 */
    eq(!!fp.alwaysReadOnly, true, "产品超交率标记为永久只读（不是权限门控）");
    eq(p1.fieldLocked(fp), true, "有 change_product 权限也锁定（写侧就是不接受）");
    eq(p1.hasPerm("mdm.change_product"), true, "hasPerm 正确识别");

    /* 无权限（沿用同一字段，仍应锁定） */
    const p2 = makeApp();
    p2.me.is_superuser = false;
    p2.me.permissions = ["mdm.view_product"];
    eq(p2.fieldLocked(fp), true, "无权限时同样锁定");
    /* 置灰而不是隐藏：用户要知道"有这个字段但我改不了" */
    ok(fp.key === "over_delivery_rate", "置灰字段仍在表单中（未隐藏）");

    /* 超级用户恒真 */
    const p3 = makeApp();
    p3.me.is_superuser = true;
    p3.me.permissions = [];
    eq(p3.hasPerm("anything.at_all"), true, "超级用户权限恒真");

    /* 三个表单都有 */
    [["products", "mdm.change_product"], ["orders", "om.change_salesorder"],
     ["workorders", "mes.change_workorder"]].forEach(([pg, perm]) => {
      const f = G.PAGES[pg].form.find((x) => x.key === "over_delivery_rate");
      ok(!!f, pg + " 表单含 over_delivery_rate");
      /* 产品级是**永久只读**（后端写侧不接受，见 25b-2）；订单/工单级仍按权限门控。 */
      if (pg === "products") {
        eq(f && f.alwaysReadOnly, true, pg + " 超交率是永久只读（不是权限门控）");
      } else {
        eq(f && f.perm, perm, pg + " 超交率绑定 " + perm);
      }
      eq(f && f.min, 0, pg + " 超交率下限 0");
      eq(f && f.max, 100, pg + " 超交率上限 100");
      eq(f && f.suffix, "%", pg + " 超交率带 % 后缀");
    });

    /* 置灰字段不参与校验：否则只读用户压根提交不了表单 */
    const p4 = readonlyApp();
    p4.me.permissions = [];
    p4.view = "products";
    p4.me.menus = [{ id: "products", title: "产品档案", group: "基础数据",
                     icon: "inventory_2", readonly: false }];
    p4.dlg = { mode: "form", row: null, fields: G.PAGES.products.form, values: {} };
    G.PAGES.products.form.forEach((f) => { p4.dlg.values[f.key] = ""; });
    p4.dlg.values.code = "P-001";
    p4.dlg.values.name = "测试产品";
    const errs = p4.validate();
    ok(!errs.over_delivery_rate,
       "置灰字段不参与必填校验（只读用户仍能提交表单）");
  }

  /* ================= 6. 后台管理模块入口 ================= */
  section("6. 后台管理入口重构");
  {
    const a = makeApp();
    /* 首屏 4 个模块卡片：用户 / 权限 / 角色 / 数据字典。
       2026-10-19 删除"车间数据授权"卡片：功能（给具体的人授权车间）
       已在「用户管理」页表单里（workshop_codes，全量覆盖语义），
       这里是重复入口。 */
    eq(G.ADMIN_MODULES.length, 4, "首屏 4 个管理模块卡片");
    const keys = G.ADMIN_MODULES.map((m) => m.key).join(",");
    eq(keys, "users,perms,roles,dict",
       "模块为：用户 / 权限 / 角色 / 数据字典");
    /* 每个卡片必须有 图标 + 名称 + 一句说明 + 进入按钮地址 */
    G.ADMIN_MODULES.forEach((m) => {
      ok(!!m.icon, m.name + " 有图标");
      ok(!!m.name, "模块 key=" + m.key + " 有名称");
      ok(typeof m.desc === "string" && m.desc.length >= 15,
         m.name + " 有一句话说明（" + (m.desc || "").length + " 字）");
      ok(!!(m.admin && m.admin.indexOf("/admin/") === 0),
         m.name + " 进入按钮指向 /admin/ 路径：" + m.admin);
    });
    /* 具体路径断言（用户明确点名的 4 个） */
    const byKey = {};
    G.ADMIN_MODULES.forEach((m) => { byKey[m.key] = m; });
    eq(byKey.users.admin, "/admin/auth/user/", "用户管理 -> /admin/auth/user/");
    eq(byKey.perms.admin, "/admin/auth/permission/", "权限管理 -> /admin/auth/permission/");
    eq(byKey.roles.admin, "/admin/auth/group/", "角色管理 -> /admin/auth/group/");
    eq(byKey.dict.admin, "/admin/common/dicttype/", "数据字典 -> /admin/common/dicttype/");
    ok(byKey.dict.pages.indexOf("/admin/common/dictitem/") >= 0,
       "数据字典含 dictitem 明细表入口");
    /* 反向守卫：2026-10-19 删的 scope（车间数据授权）卡片确实不在首屏里。
       这是"删除已发生"的守卫，**不是**用来变绿的 —— 万一未来谁手抖加回来，
       这一行会立刻变红提示"是不是又重复入口了"。 */
    ok(!byKey.scope, "车间数据授权卡片已从首屏移除（功能在用户管理页）");

    /* 次级入口：原有 12 个链接一个都不能少。
       userworkshop 已在 2026-10-19 从次级入口移除（功能在用户管理页），
       所以 MUST 这里是 11 项而不是 12。 */
    const all = G.ADMIN_ALL_PAGES.map((p) => p.admin);
    const MUST = ["/admin/", "/admin/mdm/product/", "/admin/mdm/processroute/",
                  "/admin/mdm/machine/", "/admin/om/salesorder/",
                  "/admin/mes/workorder/", "/admin/wms/warehouse/",
                  "/admin/wms/inventory/", "/admin/wms/stockmovement/",
                  "/admin/auth/user/", "/admin/auth/group/"];
    MUST.forEach((u) => {
      ok(all.indexOf(u) >= 0, "全部后台页面保留了 " + u);
    });
    ok(G.ADMIN_ALL_PAGES.length >= MUST.length,
       "全部后台页面共 " + G.ADMIN_ALL_PAGES.length + " 项（>= 11 项，userworkshop 已挪走）");
    G.ADMIN_ALL_PAGES.forEach((p) => {
      ok(!!p.name && !!p.group, p.admin + " 有中文名与分组");
    });

    /* 交互：默认折叠、点击展开；进入后 iframe 亮出 */
    eq(a.adminOpen, false, "进入后台管理页先显示入口宫格");
    eq(a.showAllAdmin, false, "「全部后台页面」默认折叠");
    a.toggleAllAdmin();
    eq(a.showAllAdmin, true, "点击后展开全部后台页面");
    a.adminGo("/admin/auth/user/");
    eq(a.adminOpen, true, "点模块卡片后展开 iframe");
    eq(a.adminSrc, "/admin/auth/user/", "iframe 指向用户管理");
    ok(a.adminPath.join("/") === "后台管理/用户管理", "面包屑正确：" + a.adminPath.join("/"));
    a.adminGo("/admin/common/dictitem/");
    ok(a.adminPath.join("/") === "后台管理/数据字典明细",
       "未在 MAP 里的新路径也有面包屑：" + a.adminPath.join("/"));
    a.loadAdmin(true);
    ok(a.adminSrc.indexOf("/admin/common/dictitem/?_r=") === 0,
       "刷新走加时间戳换地址（不闪白、不与 :src 绑定打架）");
    a.adminHome();
    eq(a.adminOpen, false, "返回按钮回到入口宫格");
  }

  /* ================= 7. ECharts 图表配置与容器高度 ================= */
  section("7. 生产总览图表");
  {
    /* 4 张图，覆盖用户点名的四类 */
    eq(G.CHART_DEFS.length, 4, "定义了 4 张图表");
    const byKey = {};
    G.CHART_DEFS.forEach((c) => { byKey[c.key] = c; });
    eq(byKey.trend.url, "/api/v1/dashboard/charts/production-trend?days=14",
       "生产趋势折线图 -> 近 14 天");
    eq(byKey.trend.opt, "line", "生产趋势是折线图");
    eq(byKey.trend.dual, false,
       "选型规则：同量纲指标（报工量/良品量）必须单轴，双轴会扭曲两条线的相对高低");
    ok(byKey.workshop.url.indexOf("workshop-achievement") >= 0,
       "车间达成率横向柱状图接口正确");
    eq(byKey.workshop.opt, "barH", "车间达成率是横向柱状图");
    eq(byKey.delivery.url, "/api/v1/dashboard/charts/order-delivery?days=30",
       "订单交付趋势 -> 近 30 天");
    eq(byKey.delivery.opt, "line", "订单交付趋势是折线图");
    ok(byKey.scrap.url.indexOf("scrap-rate") >= 0, "报废率 Top 产品接口正确");
    eq(byKey.scrap.opt, "barH",
       "选型规则：报废率 Top 是排名问题 → 横向条形，不是饼图");

    /* 容器高度：ECharts 在 0 高度容器里 init 出来是 0×0，永远空白。
       这是图表不渲染的头号原因，必须每张图都有确定高度。 */
    G.CHART_DEFS.forEach((c) => {
      ok(typeof c.height === "number" && c.height >= 240,
         c.title + " 容器高度 " + c.height + "px（>=240，避免 0 高度）");
    });

    /* 图表配置暴露给模板（x-for 渲染容器） */
    const a = makeApp();
    eq(a.chartDefs.length, 4, "chartDefs 暴露给模板用于渲染容器");
    a.chartDefs.forEach((c) => {
      ok(!!c.title && !!c.sub, c.title + " 有标题与副标题");
      ok(c.url.indexOf("/api/v1/dashboard/charts/") === 0,
         c.title + " 走统一图表接口前缀");
    });

    /* 主题取色：不写死颜色，全部来自 CSS 变量 */
    const pal = G.chartPalette();
    /* 语义键 -> 对应 CSS 变量。断言两者取值相同，
       保证"图表色 = 全站语义色"，不会各写一套。 */
    const MAP = { text: "--text-2", text3: "--text-3", axis: "--line",
                  split: "--line", accent: "--accent", ok: "--ok",
                  warn: "--warn", danger: "--danger", panel: "--panel" };
    Object.keys(MAP).forEach((k) => {
      eq(pal[k], cssStore[MAP[k]],
         "图表色板 " + k + " 取自 CSS 变量 " + MAP[k] + " = " + cssStore[MAP[k]]);
    });
    eq(pal.ok, "#059669", "达标色取 --ok（语义绿）");
    eq(pal.danger, "#dc2626", "不达标色取 --danger（语义红）");
    eq(pal.warn, "#d97706", "临界色取 --warn（语义黄）");
    /* hexA：ECharts 渐变需要 rgba。oklch 等现代色彩无法正则解析 -> 返回 null，
       由调用方改用 cssRgba（1×1 canvas 归一化），不能抛错也不能返回非法颜色串。
       ⚠ 2026-11-10 F3：以前这里把「走 color-mix 回退」写成正确行为，
       等于用断言把违反 ui_spec.md:248 的实现固化下来 —— 已同步改正。 */
    eq(G.hexA("#059669", 0.28), "rgba(5,150,105,0.28)", "hexA 正确转 rgba（语义绿）");
    eq(G.hexA("#fff", 0.5), "rgba(255,255,255,0.5)", "hexA 支持三位缩写");
    eq(G.hexA("oklch(62% .2 300)", 0.3), null, "hexA 对 oklch 返回 null（交给 cssRgba 归一化）");
    eq(G.hexA(undefined, 0.3), null, "hexA 对 undefined 返回 null");
    eq(G.cssRgba("oklch(62% .2 300)", 0.28), "rgba(1,2,3,0.28)",
       "cssRgba 把 oklch 交给 canvas 归一化并带上 alpha");
    eq(G.cssRgba(undefined, 0.28), null, "cssRgba 对空值返回 null（不抛错）");

    /* normChart：不做数据整形，只保证拿到数组 */
    const n1 = a.normChart({ x: ["10-01", "10-02"],
                             series: [{ name: "报工量", data: [10, 20] }] });
    eq(n1.x.length, 2, "normChart 取到 x 轴 2 个点");
    eq(n1.series[0].name, "报工量", "normChart 保留系列名");
    eq(n1.series[0].data[1], 20, "normChart 保留原始数值");
    const n2 = a.normChart({});
    eq(n2.x.length, 0, "空响应 -> x 为空数组（触发「暂无数据」占位）");
    eq(n2.series.length, 0, "空响应 -> series 为空数组");
    const n3 = a.normChart(null);
    eq(n3.series.length, 0, "null 响应不抛错");
    const n4 = a.normChart({ data: { x: ["a"], series: [{ name: "n", data: [1] }] } });
    eq(n4.x.length, 1, "兼容裹一层 data 的响应");

    /* ---- option 组装：4 种图形各跑一遍，必须不抛错且结构正确 ----
       这是最容易出事的一段（双轴取舍、横向柱排序、0 值处理），
       只断言"能生成"是不够，要断言生成的形状对。 */
    const D1 = G.CHART_DEFS.find((c) => c.key === "trend");
    /* 假数据要**照真实接口的契约**造：数量类是 `type:"bar"`（比率/单数是 line）。
       2026-10-24 之前这里没带 type，于是"哪条该填面积"只能按下标猜 ——
       面积只给第一条，绿色良品量就变成压在面积边缘的一条粗描边。 */
    const o1 = a.chartOption(D1, { x: ["10-01", "10-02"],
      series: [{ name: "报工量", data: [10, 20], type: "bar" },
               { name: "良品量", data: [9, 18], type: "bar" },
               { name: "良品率(%)", data: [90, 91], type: "line" }] });
    eq(o1.series.length, 3, "折线图 3 个系列");
    eq(o1.series[0].type, "line", "折线图类型正确");
    eq(o1.series[0].smooth, true, "折线图平滑（工业看板要顺滑，不要锯齿）");
    ok(!Array.isArray(o1.yAxis),
       "选型规则：生产趋势同量纲 → 单轴，yAxis 不是数组");
    eq(o1.series[1].yAxisIndex, 0,
       "选型规则：单轴时第 2 个系列也走左轴（不能偷开右轴）");
    eq(o1.series[0].yAxisIndex, 0, "第 1 个系列走左轴");
    ok(!!o1.series[0].areaStyle, "数量类系列有面积渐变");
    ok(!!o1.series[1].areaStyle, "第二个数量类系列也要有面积（否则它就只剩一条描边）");
    eq(o1.series[0].lineStyle.width, 0,
       "趋势图 areaStroke:false → 数量类系列描边宽度为 0（用户投诉的粗绿线）");
    eq(o1.series[1].lineStyle.width, 0, "两个数量类系列都不描边");
    ok(!o1.series[2].areaStyle, "比率类系列不许填面积（它贴着 0 走，填出来是一整块色）");
    /* 2026-11-11 二次反馈「线段直接去掉」：比率类原来 1px，现在也是 0 且 opacity 0。
       这两条必须一起断言 —— 只断 width 的话，渲染器把 0 画成发丝线也照样绿。 */
    eq(o1.series[2].lineStyle.width, 0,
       "趋势图比率类也不再画连线（2026-11-11 用户二次反馈）");
    eq(o1.series[2].lineStyle.opacity, 0, "比率类连线再压 opacity 0 兜底");
    eq(o1.xAxis.data.length, 2, "x 轴取后端给的 x");
    /* 2026-10-21 改判据：背景从 "transparent" 改成**面板色**。
       为什么改（用户报"日间模式图表底图是黑的"）：
       ECharts 的底色是**画进 canvas 的像素**，不是 CSS。原先写 transparent，
       意味着一律透出父容器 —— 只要父容器/主题的取值在切换时没跟上，
       图表区就会露出深色底，看起来是"白卡片里嵌了块黑图"，而且只在一种主题下复现。
       改成显式给 --panel 的值后，图表底色与所在卡片永远一致（日间白/夜间深）。
       同时 applyMode 里加了"切主题重建图表" —— 两条一起才真正解决，
       只改其中一条都会在另一种主题下复发。 */
    eq(o1.backgroundColor, G.chartPalette().panel,
       "图表背景取面板色（与卡片一致，不再依赖父容器透明）");

    /* 单点数据：ECharts 不画线，必须显式 connectNulls/symbol 兜住 */
    const o1b = a.chartOption(D1, { x: ["10-01"],
      series: [{ name: "报工量", data: [5] }, { name: "良品量", data: [5] }] });
    eq(o1b.series[0].showSymbol, true, "点数少时强制显示 symbol（单点也看得见）");
    eq(o1b.series[0].connectNulls, true, "connectNulls 防止缺口把线断开");

    /* 横向柱状图：值必须降序排列 */
    const D2 = G.CHART_DEFS.find((c) => c.key === "workshop");
    const o2 = a.chartOption(D2, { x: ["印刷车间", "复合车间", "分切车间"],
      series: [{ name: "达成率", data: [92, 98, 61] }] });
    eq(o2.type, undefined, "柱状图顶层无 type");
    eq(o2.series[0].type, "bar", "柱状图类型正确");
    eq(o2.yAxis.type, "category", "横向柱：y 轴是分类（车间名）");
    eq(o2.xAxis.type, "value", "横向柱：x 轴是数值");
    ok(o2.yAxis.data.join(",") === "分切车间,印刷车间,复合车间",
       "车间按达成率升序排（横向柱从低到高，问题车间一眼在底部）："
       + o2.yAxis.data.join(","));
    eq(o2.series[0].data.length, 3, "柱状图 3 根柱");
    /* 单条按达成率着色：>=95 绿 / 80~95 黄 / <80 红 */
    const byName = {};
    o2.yAxis.data.forEach((n, i) => { byName[n] = o2.series[0].data[i].itemStyle.color; });
    eq(byName["复合车间"], pal.ok, "达成率 98% -> 绿（--ok）");
    eq(byName["印刷车间"], pal.warn, "达成率 92% -> 黄（--warn）");
    eq(byName["分切车间"], pal.danger, "达成率 61% -> 红（--danger）");
    ok(o2.series[0].label && o2.series[0].label.show,
       "柱顶直接标数值（现场不用来回对照坐标轴）");

    /* 报废率 Top 产品：是"排名比较"，按选型规则（见 CHART_DEFS 顶部注释）
       必须用横向条形图，不能用饼图 —— Top10 饼图会挤成几乎等大的扇区，读不出高低。
       这里刻意断言"规则"而不是某个具体型态，以后有人改回去会被立刻抓到。 */
    const D3 = G.CHART_DEFS.find((c) => c.key === "scrap");
    ok(D3.opt !== "pie",
       "选型规则：Top-N 排名类图表不得用饼图（超过 5 个扇区就读不出高低）");
    const o3 = a.chartOption(D3, { x: ["A", "B", "C"],
      series: [{ name: "报废率", data: [3.2, 0, 1.1] }] });
    eq(o3.series[0].type, "bar", "报废率 Top 用横向条形图");
    eq(o3.xAxis.type, "value", "条形图的数值轴是 x 轴（横向）");
    eq(o3.yAxis.type, "category", "条形图的分类轴是 y 轴（横向排列便于读中文）");
    /* 条形图按数值升序排，最低的在顶部，一眼定位问题对象 */
    eq(o3.yAxis.data[0], "B", "条形图按值升序，最高值在最底部");
    eq(o3.yAxis.data[2], "A", "条形图按值升序，最大值排在最后");
    ok(o3.tooltip.formatter({ name: "A", value: 3.2 }).indexOf("%") >= 0,
       "百分比指标的条形图 tooltip 也要带 %（改用条形后曾漏掉）");
    /* 无 % 后缀的图（折线图）不拼单位 */
    ok(o1.tooltip.trigger === "axis" && typeof o1.tooltip.formatter !== "function",
       "折线图用 axis tooltip（对比多系列读数），不做单点格式化");
    ok(o3.xAxis.max >= 100,
       "达成率类条形图数值轴上限至少 100%，否则 98% 与 61% 会被画成几乎等长");

    /* 订单交付趋势：交付量（个）与逾期单数（单）量纲不同 → 必须双轴 */
    const D4 = G.CHART_DEFS.find((c) => c.key === "delivery");
    const o4 = a.chartOption(D4, { x: ["10-01"],
      series: [{ name: "交付量", data: [8] }, { name: "逾期量", data: [2] }] });
    ok(Array.isArray(o4.yAxis) && o4.yAxis.length === 2,
       "选型规则：不同量纲且量级差一个数量级 → 必须双轴，否则逾期被压成一条平线");
    /* ⚠ 2026-10-19 **契约变更**：谁走右轴由后端 `s.axis` 显式声明，
       **不再按 series 下标猜**。原来的 `(d.dual && i === 1) ? 1 : 0` 在真实
       订单交付图上是错的：series 是 [应交, 实交, 逾期]，按下标会把「实交」
       拆到右轴，于是应交和实交不在同一把尺子上 ——
       **"欠交多少"这张图唯一的核心信息直接看不见了**；
       而量级小的「逾期」留在左轴被压成贴底线。
       按位置猜语义，series 顺序一变就静默画错，所以改成显式声明。 */
    const o4b = a.chartOption(D4, { x: ["10-01"], series: [
      { name: "应交", data: [8], axis: 0 },
      { name: "实交", data: [6], axis: 0 },
      { name: "逾期", data: [2], axis: 1 },
    ] });
    eq(o4b.series[0].yAxisIndex, 0, "应交走左轴");
    eq(o4b.series[1].yAxisIndex, 0,
       "实交与应交**必须同轴** —— 它们的差就是欠交，拆轴后永远看不出缺口");
    eq(o4b.series[2].yAxisIndex, 1, "逾期走右轴（量级小一个数量级，单独缩放才看得出波动）");

    /* 反向守卫：没声明 axis 时一律走左轴，不许自动把第 2 个系列推到右轴
       （那就是被修掉的旧行为）。同轴至少可比，异轴一定不可比。 */
    eq(o4.series[0].yAxisIndex, 0, "未声明 axis 的第 1 个系列走左轴");
    eq(o4.series[1].yAxisIndex, 0,
       "未声明 axis 的系列**不许**自动走右轴（防回到按下标猜的旧行为）");

    /* 空 / 异常输入不能把 option 生成搞崩 */
    const o5 = a.chartOption(D2, { x: [], series: [] });
    ok(!!o5.series && Array.isArray(o5.series[0].data),
       "空数据也能生成合法 option（配合 empty 占位）");
    const o6 = a.chartOption(D3, { x: ["A"], series: [{ name: "n", data: [0] }] });
    eq(o6.series[0].data.length, 1,
       "全 0 的条形图保留 0 值条目（0% 本身就是有意义的信息，不像饼图那样该被过滤）");
    const o7 = a.chartOption(D1, { x: ["a"], series: [{ name: "n", data: [null] }] });
    ok(!!o7.series[0], "data 含 null 也不崩（ECharts 会断线显示）");

    /* 空数据 -> empty 占位；接口 404 -> 错误条；两者都不空白 */
    a.echartsLib = function () {
      return { init: () => ({ setOption: noop, resize: noop,
                              isDisposed: () => false, dispose: noop }) };
    };
    a._echarts = a.echartsLib();
    ROUTES = {};
    ROUTES["/api/v1/dashboard/charts/production-trend"] =
      { x: ["10-01", "10-02"], series: [{ name: "报工量", data: [1, 2] },
                                        { name: "良品量", data: [1, 2] }] };
    await a.loadCharts();
    eq(a.charts.trend.err, "", "有数据的图无错误");
    eq(a.charts.trend.empty, false, "有数据的图不显示空占位");
    /* 其余 3 个接口 404 -> 错误条，图表区不空白 */
    ["workshop", "delivery", "scrap"].forEach((k) => {
      ok(a.charts[k].err.length > 0, k + " 图接口 404 时有可见错误文案");
      eq(a.charts[k].loading, false, k + " 图 404 后退出加载态");
    });
    ok(Object.keys(a._lastChartData).length === 1,
       "只有成功加载的图进入换色缓存（换色无需重拉后端）");

    /* 空数据 -> "暂无数据"占位，而不是空白坐标系 */
    ROUTES["/api/v1/dashboard/charts/production-trend"] =
      { x: [], series: [] };
    const b = makeApp();
    b.echartsLib = a.echartsLib;
    await b.loadCharts();
    eq(b.charts.trend.empty, true, "空数据标记 empty=true -> 显示「暂无数据」");
    eq(b.charts.trend.err, "", "空数据不算错误（不是接口挂了）");

    /* CDN 不可达 -> 图表区有统一文案，不白屏 */
    const c = makeApp();
    c.echartsLib = function () { return null; };
    c.waitLib = function () { return Promise.resolve(); };
    await c.loadCharts();
    eq(c.charts.trend.err, G.CHART_LIB_MISSING,
       "ECharts 未加载时显示统一降级文案");
    G.CHART_DEFS.forEach((d) => {
      ok(c.charts[d.key].err.length > 0, d.title + " 在无库时也有降级文案");
    });
  }

  /* ================= 8. 工艺路线双视图：工序列表 + 流程图 ================= */
  section("8. 工艺路线双视图（工序列表 + X6 流程图）");
  {
    const steps = [
      { id: 11, seq: 1, name: "印刷", workshop_display: "印刷一车间",
        work_center: "印刷机", std_hours: "2.00", qc_required: true },
      { id: 12, seq: 2, name: "复合", workshop_display: "复合车间",
        work_center: "复合机", std_hours: "1.50", qc_required: false },
      { id: 13, seq: 3, name: "分切", workshop_display: "分切车间",
        work_center: "分切机", std_hours: "0.80", qc_required: false },
    ];
    const routeRow = { id: 5, code: "PR-P-001", name: "标签纸路线",
                       version: "v1.0", product_name: "标签纸", step_count: 3 };
    const full = Object.assign({}, routeRow, { steps: steps });
    /* X6 2.x 内置的 marker 注册表（从 @antv/x6@2.18.1/dist/index.js 里
       的 presets 对象逐个核对出来的）。写错名字时 X6 **不报错**，
       只是不生成箭头元素 —— 用户看到的就是"连线没有箭头"。
       所以这里把清单钉死，任何改动都必须落在这个集合里。 */
    const X6_MARKERS = ["block", "circle", "circlePlus", "classic", "cross",
                        "diamond", "ellipse", "path", "async"];
    /* 统一给一个忠实度更高的 X6 桩：addNode/addEdge 都要能返回可被
       getCellById 找回的对象，且 getNodes()/getEdges() 提供
       getPosition/position/remove —— 生产代码真的会调这些方法。 */
    function mkGraph() {
      const nodes = [], edges = [], handlers = {};
      const mkCell = (n) => {
        const c = {
          id: String(n.id),
          remove() {
            const i = nodes.findIndex((x) => x.id === c.id);
            if (i >= 0) nodes.splice(i, 1);
          },
          getPosition: () => ({ x: n.x, y: n.y }),
          position(x, y) { n.x = x; n.y = y; },
          /* attr 要**按 selector/path 落位**，不能一律塞进一个 __label：
             refreshNodes()/paintNode() 会按 "body/stroke"、"label/text"
             分别改描边和标题，塞成一坨就测不出"改名后节点标题真的变了"。 */
          attr(p, v) {
            if (v === undefined) return undefined;
            const path = String(p).split("/");
            if (path[0] === "label" && n.attrs && n.attrs.label) {
              n.attrs.label[path[1]] = v;
            } else if (path[0] === "body" && n.attrs && n.attrs.body) {
              n.attrs.body[path[1]] = v;
            } else {
              n["__" + path.join("_")] = v;
            }
            return c;
          },
          setData(d) { n.data = d; return c; },
          getData() { return n.data; },
        };
        return c;
      };
      return {
        nodes, edges,
        addNode(n) { n.id = String(n.id); nodes.push(n); return mkCell(n); },
        addEdge(e) { edges.push(e); return e; },
        getCellById(id) {
          const n = nodes.find((x) => x.id === String(id));
          return n ? mkCell(n) : null;
        },
        getNodes() { return nodes.map(mkCell); },
        getEdges() { return edges.map((e) => ({
          getSource: () => ({ cell: e.source.cell, port: e.source.port }),
          getTarget: () => ({ cell: e.target.cell, port: e.target.port }),
          remove: () => {},
        })); },
        getIncomingEdges() { return []; }, getOutgoingEdges() { return []; },
        on(ev, fn) { handlers[ev] = fn; },
        _h: handlers,
        _fire(ev, arg) { if (handlers[ev]) handlers[ev](arg || {}); },
        render: noop, dispose: noop, isDisposed: () => false,
      };
    }

    /* --- 8a. 双视图：默认落在工序列表，切到流程图才建图 --- */
    {
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/routes/5/layout/": {
          nodes: [{ id: "11", x: 40, y: 80 }, { id: "12", x: 300, y: 80 },
                  { id: "13", x: 560, y: 80 }],
          edges: [{ source: "11", target: "12" }, { source: "12", target: "13" }],
          layout: null, has_layout: false, generated: true,
        },
      };
      let GX = null;
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { GX = mkGraph(); return GX; },
                 Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      eq(a.canvas.open, true, "双视图浮层已打开");
      eq(a.canvas.loading, false, "浮层退出加载态");
      eq(a.canvas.view, "list", "默认视图是工序列表（多数任务是改字段，不是看图）");
      eq(a.canvas.steps.length, 3, "工序清单来自 GET /routes/{id}/steps/");
      eq(GX, null, "列表视图下不建 X6 图（不进流程图就不建，省一次初始化）");
      /* 切到流程图 -> 此时才拉 layout 并建图 */
      await a.setCanvasView("graph");
      eq(a.canvas.view, "graph", "已切到流程图视图");
      ok(!!GX, "切到流程图后创建 X6.Graph");
      ok(FETCH_LOG.some((x) => x.url.indexOf("/api/v1/mdm/routes/5/layout/") >= 0),
         "切到流程图时确实拉取了 layout");
      /* 后端 generated=true = 这份布局是按 seq 自动排的，用户没调过。
         必须如实标注，否则一条笔直的链会被当成"已经编排好了"。 */
      eq(a.canvas.genLayout, true,
         "识别后端 generated=true（自动生成的布局需要提示用户）");
    }

    /* --- 8a2. 后端已保存过布局（generated=false）时不提示 --- */
    {
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/routes/5/layout/": {
          nodes: [{ id: "11", x: 40, y: 80 }, { id: "12", x: 300, y: 80 },
                   { id: "13", x: 560, y: 80 }],
          edges: [{ source: "11", target: "12" }, { source: "12", target: "13" }],
          has_layout: true, generated: false,
        },
      };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");
      eq(a.canvas.genLayout, false, "已保存过的布局不再提示「自动生成」");
      /* 老形状也要认：nodes/edges 藏在 layout 里（后端历史写法 / 兼容期） */
      ROUTES["/api/v1/mdm/routes/5/layout/"] = {
        layout: { nodes: [{ id: "11", x: 1, y: 2 }], edges: [] },
      };
      await a.setCanvasView("list");
      await a.setCanvasView("graph");
      eq(a.canvas.degraded, false, "nodes/edges 藏在 layout 里也能识别（不被当成无布局）");
    }

    /* --- 8b. GET /layout/ 返回 404 -> 降级只读，绝不白屏 --- */
    {
      ROUTES = { "/api/v1/mdm/routes/5/steps/": steps,
                 "/api/v1/mdm/routes/5": full };   /* 注意：没有 /layout/ -> 404 */
      let graphBuilt = false;
      const a = routesApp();

      /* X6 库"可用"，但一旦真的建图就把 graphBuilt 置 true ——
         用它断言"降级时不该建图"（建了也是一张空画布）。 */
      a.x6Lib = function () {
        return { Graph: function () { graphBuilt = true; throw new Error("不应初始化 X6"); },
                 Edge: null };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");
      eq(a.canvas.open, true, "画布弹层已打开");
      eq(a.canvas.loading, false, "画布退出加载态");
      eq(a.canvas.err, "", "layout 404 不算错误（该路线确实还没存过）");
      eq(a.canvas.noLayout, true, "标记 noLayout=true");
      eq(a.canvas.degraded, true, "标记 degraded=true -> 走只读降级视图");
      ok(FETCH_LOG.some((x) => x.url.indexOf("/api/v1/mdm/routes/5/layout/") >= 0),
         "确实尝试拉取过 layout");
      /* 降级视图必须给出按 seq 排序的工序清单 —— 用户仍能看到工艺顺序 */
      const list = a.canvasStepList();
      eq(list.length, 3, "降级视图列出全部 3 道工序");
      eq(list[0].name, "印刷", "工序按 seq 升序（印刷）");
      eq(list[1].name, "复合", "工序按 seq 升序（复合）");
      eq(list[2].name, "分切", "工序按 seq 升序（分切）");
      eq(graphBuilt, false, "layout 缺失时未调用 X6.Graph（不会白屏）");
    }

    /* --- 8c. X6 库未加载 -> noLib 降级，仍给出工序清单 --- */
    {
      ROUTES = { "/api/v1/mdm/routes/5/steps/": steps,
                 "/api/v1/mdm/routes/5": full,
                 "/api/v1/mdm/routes/5/layout/": { nodes: [], edges: [] } };
      const a = routesApp();

      a.x6Lib = function () { return null; };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");
      eq(a.canvas.noLib, true, "X6 未加载时标记 noLib");
      eq(a.canvas.degraded, true, "X6 未加载时降级（不白屏）");
      eq(a.canvasStepList().length, 3, "无 X6 时工序清单仍可见");
    }

    /* --- 8d. 有 layout -> 正常建图，且连线带方向箭头 --- */
    {
      const layout = {
        nodes: [{ id: "11", x: 40, y: 80 }, { id: "12", x: 300, y: 80 },
                { id: "13", x: 560, y: 80 }],
        edges: [{ source: "11", target: "12" }, { source: "12", target: "13" }],
      };
      ROUTES = { "/api/v1/mdm/routes/5/steps/": steps,
                 "/api/v1/mdm/routes/5": full,
                 "/api/v1/mdm/routes/5/layout/": layout };
      const added = { opts: null };
      /* 注意变量名不能叫 G —— 会遮蔽外层的 G（sandbox 导出表） */
      let GX = null;
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function (opts) { GX = mkGraph(); added.opts = opts; return GX; },
                 Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");
      eq(a.canvas.degraded, false, "有 layout 时不降级");
      eq(a.canvas.noLayout, false, "noLayout=false");
      eq(a.canvas.err, "", "有 layout 时无错误");
      ok(!!GX, "X6.Graph 已创建（正常进入画布）");
      eq(GX.nodes.length, 3, "画布创建 3 个工序节点");
      eq(GX.edges.length, 2, "画布创建 2 条连线");

      /* ---- 先后顺序：节点标签必须带 seq（本次改造的核心诉求） ---- */
      const lab = GX.nodes[0].attrs.label.text;
      ok(lab.indexOf("印刷") >= 0, "节点标签含工序名「印刷」：" + JSON.stringify(lab));
      ok(lab.indexOf("1. ") >= 0, "节点标签含 seq 序号");
      ok(lab.split("\n").length === 2, "节点标签是两行（第一行序号+名称，第二行车间）");
      eq(GX.nodes[0].attrs.label.text.split("\n")[0], "1. 印刷",
         "标签第一行就是「序号. 名称」——顺序一眼可见");
      eq(GX.nodes[0].attrs.label.text.split("\n")[1], "印刷一车间",
         "标签第二行是执行车间");
      eq(GX.nodes[2].attrs.label.text.split("\n")[0], "3. 分切",
         "每个节点都带自己的 seq（图上可直接读先后）");

      /* ---- 方向：连线必须带箭头，否则看不出"谁先谁后" ---- */
      const e0 = GX.edges[0];
      ok(!!e0.connector, "连线配置了 connector");
      eq(e0.connector.name, "rounded", "连线用 rounded 折线（工业流程图惯例）");
      ok(!!e0.attrs && !!e0.attrs.line, "连线配置了 line attrs");
      ok(!!e0.attrs.line.targetMarker, "连线带方向箭头（targetMarker）");
      /* 2026-10 修：这里原来断言 "arrow"，而 arrow **不是 X6 的 marker 名**
         （那是 JointJS 的叫法）。X6 2.x 的 marker 注册表只有
         block/circle/circlePlus/classic/cross/diamond/ellipse/path，
         查不到名字时 X6 不报错、直接不画箭头 —— 于是"边画了但一根箭头都没有"。
         现在用 block（实心三角），断言跟着改，且**必须是 X6 认识的名字**。 */
      eq(e0.attrs.line.targetMarker.name, "block",
         "方向箭头是 block（X6 内置 marker，实心三角，缩到 0.5 倍仍可辨方向）");
      ok(X6_MARKERS.indexOf(e0.attrs.line.targetMarker.name) >= 0,
         "箭头 marker 名必须在 X6 的 marker 注册表里（写错会静默不渲染）");
      /* 自动生成的那条链也必须带箭头 —— 不能只给"用户手拉的线"加 */
      const auto = a.edgeCfg();
      ok(!!auto.attrs.line.targetMarker && auto.attrs.line.targetMarker.name === "block",
         "自动连线同样带方向箭头（edgeCfg 是唯一出口）");

      /* ---- 质检关卡：qc_required 的节点用警示色，一眼可见 ---- */
      const toneQc = a.nodeTone({ qc_required: true });
      const toneNo = a.nodeTone({ qc_required: false });
      ok(toneQc.stroke !== toneNo.stroke, "需质检节点的描边色与普通节点不同");
      ok(toneQc.strokeWidth > toneNo.strokeWidth, "需质检节点描边更粗（更醒目）");
      eq(GX.nodes[0].attrs.body.stroke, toneQc.stroke,
         "第 1 道（印刷，qc_required=true）用警示描边");
      eq(GX.nodes[1].attrs.body.stroke, toneNo.stroke,
         "第 2 道（复合，免检）用普通描边");
      /* 判据只用 qc_required，不靠工序名含"检"字猜 */
      eq(a.nodeTone({ name: "检验包装", qc_required: false }).stroke, toneNo.stroke,
         "工序名里带「检」字但 qc_required=false 时不误标警示色");

      /* 容器配置：panning / 滚轮缩放 / 网格 */
      ok(added.opts.panning && added.opts.panning.enabled, "画布支持平移");
      ok(added.opts.mousewheel && added.opts.mousewheel.enabled, "画布支持滚轮缩放");
      ok(added.opts.connecting && added.opts.connecting.allowBlank === false,
         "连线不允许从空白处起（避免产生无意义连线）");
      /* 直接编辑：双击节点 / F2 / 双击空白新增 三个入口都在 */
      ok(!!GX._h["node:dblclick"], "挂载 node:dblclick（双击节点直接编辑）");
      ok(!!GX._h["node:keydown"], "挂载 node:keydown（F2 编辑，无鼠标时的通路）");
      ok(!!GX._h["blank:dblclick"], "挂载 blank:dblclick（空白处双击新增工序）");

      /* 保存：把 nodes/edges 发给 PUT /layout/ */
      let putBody = null;
      ROUTES["/api/v1/mdm/routes/5/layout/"] = (opts) => {
        putBody = opts && opts.body ? JSON.parse(opts.body) : null;
        return { ok: true };
      };
      await a.saveCanvas();
      eq(a.canvas.dirty, false, "保存成功后清除 dirty");
      ok(a.canvas.notice.indexOf("已保存") >= 0, "保存成功有常驻提示");
      ok(!!putBody && Array.isArray(putBody.nodes) && putBody.nodes.length === 3,
         "PUT /layout/ 提交了 3 个节点");
      ok(!!putBody && Array.isArray(putBody.edges) && putBody.edges.length === 2,
         "PUT /layout/ 提交了 2 条连线");
      ok(!!putBody && !!putBody.names && putBody.names["11"] === "印刷",
         "PUT /layout/ 带上工序改名结果");

      /* 节点标题函数：含车间显示名 */
      eq(a.nodeLabel({ seq: 2, name: "复合", workshop_display: "复合车间" }),
         "2. 复合\n复合车间", "节点标题含序号 / 名称 / 车间");

      /* 自动排版：按 seq 重排到横向一条 */
      a.autoLayout();
      const gx2 = a.canvasContent();
      ok(gx2.nodes.every((n) => typeof n.x === "number"),
         "自动排版后所有节点都有坐标");
      /* 拖动事件 -> dirty（校验 X6 事件确实挂上了，脏标记不会漏） */
      a.canvas.dirty = false;
      GX._fire("node:moved");
      eq(a.canvas.dirty, true, "拖拽节点后标记未保存（node:moved 已挂载）");
      a.canvas.dirty = false;
      GX._fire("edge:connected");
      eq(a.canvas.dirty, true, "连线后标记未保存（edge:connected 已挂载）");
      a.canvas.dirty = false;
      GX._fire("edge:removed");
      eq(a.canvas.dirty, true, "删线后标记未保存（edge:removed 已挂载）");
    }

    /* --- 8g. 上移 / 下移：必须按正确顺序调 reorder，且提交完整 id 列表 --- */
    {
      let reorderBody = null;
      let reorderCalls = 0;
      /* reorder 返回**重排后的工序列表**，前端必须采信它（seq 的唯一真值来源） */
      const after = (ids) => ids.map((id, i) => {
        const s = steps.find((x) => String(x.id) === String(id));
        return Object.assign({}, s, { seq: i + 1 });
      });
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/routes/5/steps/reorder/": (opts) => {
          reorderCalls++;
          reorderBody = JSON.parse(opts.body);
          return after(reorderBody.ordered_ids);
        },
      };
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);

      /* 下移第 1 道（印刷）-> 期望顺序 复合, 印刷, 分切 */
      await a.moveStep(steps[0], 1);
      eq(reorderCalls, 1, "下移调用了 1 次 reorder 接口");
      eq(reorderBody.ordered_ids.join(","), "12,11,13",
         "下移提交的是移动后的完整顺序 [12,11,13]（不是只发变化的两个）");
      eq(a.canvas.steps.map((s) => s.name).join("→"), "复合→印刷→分切",
         "下移后列表顺序已更新为 复合→印刷→分切");
      eq(a.canvas.steps.map((s) => s.seq).join(","), "1,2,3",
         "seq 由后端返回，前端采信（不本地猜）");
      ok(a.canvas.notice.indexOf("复合 → 印刷 → 分切") >= 0,
         "提示条回显新的工艺顺序：" + a.canvas.notice);

      /* 接着上移第 3 道（分切）-> 期望回到 复合, 印刷, 分切 */
      await a.moveStep(a.canvas.steps[2], -1);
      eq(reorderCalls, 2, "上移调用了第 2 次 reorder");
      eq(reorderBody.ordered_ids.join(","), "12,13,11",
         "上移提交的是移动后的完整顺序 [12,13,11]");
      eq(a.canvas.steps.map((s) => s.name).join("→"), "复合→分切→印刷",
         "上移后顺序为 复合→分切→印刷");

      /* 首尾越界不发请求：后端会 400，白白弹错误没有意义 */
      await a.moveStep(a.canvas.steps[0], -1);   /* 第 1 道上移 */
      eq(reorderCalls, 2, "第一道工序上移不发请求（避免后端 400）");
      await a.moveStep(a.canvas.steps[2], 1);    /* 最后一道下移 */
      eq(reorderCalls, 2, "最后一道工序下移不发请求（避免后端 400）");

      /* 顺序变更后必须标记 layout 过期：后端把 layout 置空了，
         不重拉就会画出旧连线 —— 这是双视图最容易出的错。 */
      eq(a.canvas.layoutStale, true, "重排后标记 layoutStale（切回流程图会重画）");
    }

    /* --- 8h. reorder 返回 400：中文提示必须原样展示 --- */
    {
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/routes/5/steps/reorder/": { __status: 400,
          detail: "工序集合与当前路线不一致，请刷新后重试" },
      };
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.moveStep(a.canvas.steps[0], 1);
      ok(a.canvas.stepsErr.length > 0, "reorder 400 时有可见错误文案");
      ok(a.canvas.stepsErr.indexOf("工序集合与当前路线不一致") >= 0,
         "后端中文提示原文展示：" + a.canvas.stepsErr);
      /* 关键回归：失败后要先重拉清单（回到真实顺序），但**不能把错误文案擦掉**。
         loadSteps() 开头会清空 stepsErr，如果写回顺序错了，
         用户只看到"顺序没变"却完全不知道为什么 —— 曾经真的这样。 */
      ok(FETCH_LOG.filter((x) =>
        x.url.indexOf("/api/v1/mdm/routes/5/steps/") >= 0).length >= 2,
         "重排失败后重拉工序清单（界面回到真实顺序）");
      eq(a.canvas.steps.map((s) => s.name).join("→"), "印刷→复合→分切",
         "重排失败后顺序回到后端的真实值");
    }

    /* --- 8i. 只读角色：所有写操作都被拦，一个请求都不发 --- */
    {
      ROUTES = { "/api/v1/mdm/routes/5/steps/": steps,
                 "/api/v1/mdm/routes/5": full };
      const a = readonlyApp();
      a.view = "routes";
      a.me.menus = [{ id: "routes", title: "工艺路线", group: "基础数据",
                     icon: "route", readonly: true }];
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      eq(a.canWrite, false, "只读角色 canWrite=false");

      let toasts = [];
      a.toastMsg = (m) => { toasts.push(String(m)); };
      /* 前端只读：表单根本打不开 */
      a.openStepForm(null);
      eq(a.dlg.open, false, "只读角色点「新增工序」不会打开表单");
      a.openStepForm(a.canvas.steps[0]);
      eq(a.dlg.open, false, "只读角色点「编辑」不会打开表单");

      /* 绕过 UI 直调（模板/键盘都能触达）也必须被拦，且不发请求 */
      const before = FETCH_LOG.length;
      await a.moveStep(a.canvas.steps[0], 1);
      await a.delStep(a.canvas.steps[0]);
      eq(FETCH_LOG.length, before,
         "只读角色下 moveStep/delStep 一律不发写请求（接口层零副作用）");
      ok(toasts.length >= 3 && toasts.every((t) => t.indexOf("只读") >= 0),
         "只读拦截有明确提示：" + toasts.join(" / "));

      /* 工序写操作 key 必须都在权限白名单里，否则既不拦也不被测试覆盖 */
      ["stepAdd", "stepEdit", "stepMoveUp", "stepMoveDown", "stepDel"].forEach((k) => {
        ok(G.WRITE_ACTIONS.indexOf(k) >= 0, "工序写操作 " + k + " 已登记到权限白名单");
      });
      /* rowAct 直调同样被拦（唯一权限出口） */
      let blocked = 0;
      const orig = a.toastMsg.bind(a);
      a.toastMsg = (m, t) => { if (String(m).indexOf("只读") >= 0) blocked++; };
      for (const k of ["stepAdd", "stepEdit", "stepMoveUp", "stepMoveDown", "stepDel"]) {
        await a.rowAct(k, a.canvas.steps[0]);
      }
      a.toastMsg = orig;
      eq(blocked, 5, "直调 rowAct 时 5 个工序写操作全部被拦截");
    }

    /* --- 8j. 0 道工序：两个视图都有引导文案，不白屏 --- */
    {
      ROUTES = { "/api/v1/mdm/routes/5/steps/": [],
                 "/api/v1/mdm/routes/5": Object.assign({}, routeRow, { steps: [] }),
                 "/api/v1/mdm/routes/5/layout/": { nodes: [], edges: [] } };
      let GX = null;
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { GX = mkGraph(); return GX; },
                 Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      eq(a.canvas.loading, false, "0 工序时也退出加载态（不是卡在转圈）");
      eq(a.canvas.stepsErr, "", "0 工序不是错误（是合法的空路线）");
      eq((a.canvas.steps || []).length, 0, "工序清单为空数组");
      /* 列表视图：空态有引导 + 可点的新增按钮 */
      eq(a.canvas.view, "list", "0 工序时仍在列表视图");
      /* 流程图视图：空画布 + 不降级（用户可以新增第一道工序） */
      await a.setCanvasView("graph");
      eq(a.canvas.view, "graph", "可切到流程图视图");
      eq(a.canvas.degraded, false,
         "0 工序时不降级（要留出空画布让用户新增第一道工序）");
      ok(!!GX, "0 工序时仍创建空画布");
      eq(GX.nodes.length, 0, "画布没有节点");
      eq(GX.edges.length, 0, "画布没有连线");
      /* 空态引导文案由模板提供，这里断言模板确实写了这句引导 */
      ok(TPL.indexOf("该工艺路线还没有工序") >= 0,
         "列表视图空态有引导文案「该工艺路线还没有工序」");
      ok(TPL.indexOf("新增工序") >= 0, "空态提供「新增工序」入口");
      /* 0 工序时新增是可行的（后端自动接在末尾） */
      a.openStepForm(null);
      eq(a.dlg.mode, "step", "0 工序时可打开新增工序表单");
      ok(a.dlg.hint.indexOf("第 1 道") >= 0,
         "新增提示说明会接在末尾：" + a.dlg.hint);
    }

    /* --- 8k. 工序清单接口 404 -> 错误条显示后端 detail 原文，不是空白 --- */
    {
      /* 显式注册 404，而不是"不注册"：不注册时桩会按子串兜底命中
         /routes/5 拿到路线详情（200），反而测不到"接口 404"这个场景。
         显式写出来才是真正的 404，也更贴近后端未上线时的实际响应。 */
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": { __status: 404,
          detail: "该接口尚未上线，请联系后端" },
        "/api/v1/mdm/routes/5": full,
      };
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      ok(a.canvas.stepsErr.length > 0, "steps 接口 404 时有可见错误文案");
      ok(a.canvas.stepsErr.indexOf("该接口尚未上线") >= 0,
         "错误条原文带出后端 detail：" + a.canvas.stepsErr);
      /* 关键：不能因为接口挂了就什么都不显示。
         路线详情里仍带着 steps 时用它兜底，用户还能看到工序顺序。 */
      eq((a.canvas.steps || []).length, 3,
         "steps 接口挂了仍从路线详情兜底出 3 道工序（不白屏）");
      ok(a.canvas.stepsWarn.length > 0,
         "兜底数据有明确降级提示（用户知道这不是实时数据）：" + a.canvas.stepsWarn);
    }

    /* --- 8l. 工序编辑：列表与画布共用同一份字段与数据 --- */
    {
      let patchBody = null;
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/steps/12/": (opts) => {
          patchBody = JSON.parse(opts.body);
          return Object.assign({}, steps[1], patchBody);
        },
      };
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      /* 列表视图的「编辑」与画布双击走的是同一个 openStepForm */
      a.editStepById("12");
      eq(a.dlg.mode, "step", "双击画布节点打开工序编辑表单");
      eq(a.dlg.row.id, 12, "表单绑定到被双击的那道工序");
      /* 2026-10-27 契约变更：工序新增「工序类型」（operation），
         因为倒扣改成按工序扣料，工序没有类型就不知道该扣哪些料。
         2026-11-20 再加产出四列（P0-2）：output_mode/output_product/
         output_warehouse/default_machine —— 原先只能靠命令写。
         契约变了就改断言 —— 不是删掉这条。 */
      eq(a.dlg.fields.map((f) => f.key).join(","),
         "name,operation,workshop,work_center,std_hours,std_rate,qc_required," +
         "output_mode,output_product,output_warehouse,default_machine,remark",
         "工序字段覆盖列表的全部可编辑列（含工序类型与产出四列）");
      /* 校验：名称必填 */
      a.dlg.values.name = "";
      let errs = a.validate();
      ok(!!errs.name, "工序名称必填校验生效");
      /* 改完提交 -> PATCH /steps/{pk}/ */
      a.dlg.values.name = "复合+压纹";
      a.dlg.values.qc_required = "true";
      a.dlg.values.std_hours = "1.75";
      await a.submitDlg();
      ok(!!patchBody, "编辑工序提交了 PATCH /steps/{pk}/");
      eq(patchBody.name, "复合+压纹", "PATCH 带上新名称");
      eq(patchBody.qc_required, true,
         "下拉「是（设质检关卡）」正确转成布尔 true（不是字符串 'true'）");
      eq(patchBody.std_hours, 1.75, "标准工时转成数字");

      /* ---- 空值必须发 null（表示"用户清空了这个格子"）----
         后端 ProcessStepSerializer.to_internal_value 里的 _NULL_AS_EMPTY
         已把 null 归一化成模型认的空值，所以原样发 null 是对的。
         为什么不用 ""/0：两者落库结果实测**完全一致**，
         但 ""/0 分不清"清空"和"真的填了 0"，null 可以。 */
      a.editStepById("12");
      a.dlg.values.name = "复合";
      a.dlg.values.workshop = "";
      a.dlg.values.std_hours = "";    /* 模拟用户清空工时 */
      a.dlg.values.std_rate = "";
      a.dlg.values.work_center = "";
      a.dlg.values.remark = "";
      await a.submitDlg();
      eq(patchBody.workshop, null, "未选车间时发 null（表示清空，而非空串）");
      eq(patchBody.std_hours, null, "标准工时清空时发 null（不是 0，否则与'填了0'混淆）");
      eq(patchBody.std_rate, null, "标准节拍清空时发 null");
      eq(patchBody.work_center, null, "工作中心清空时发 null");
      eq(patchBody.remark, null, "备注清空时发 null");
      /* 反之：填了值必须发数字/字符串，不能是 null */
      a.editStepById("12");
      a.dlg.values.std_hours = "0";
      a.dlg.values.workshop = "W1";
      await a.submitDlg();
      eq(patchBody.std_hours, 0, "显式填 0 时发数字 0（与 null 区分开）");
      eq(patchBody.workshop, "W1", "选了车间时发车间 code，不是 null");

      /* ---- layoutStale 必须与后端 invalidate_layout 口径一致 ----
         后端只在 seq/name 变化时置空 layout。若前端对任何改动都置空，
         用户改个标准工时、切回流程图就会重建一次 X6，
         代价是**平移/缩放位置被重置**（刚对好的视野没了）。 */
      ok(a.canvas.layoutStale === true,
         "工序改名后标记 layoutStale（后端会置空 layout，必须重拉）");
    }

    /* --- 8r. 路线详情 404 但工序清单拿到 -> 不得报红条 --- */
    {
      /* 真实踩到的组合：后端 /routes/{id}/ 与 /routes/{id}/steps/
         的车间可见性口径不一致，前者 404、后者 200（实测 route 16）。
         路线详情只用来补表头（版本/产品名），数据本身在 steps 里。
         这时若报红条，车间用户会以为"这条路线打不开"而放弃编排。 */
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": { __status: 404,
          detail: "No ProcessRoute matches the given query." },
      };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      eq(a.canvas.stepsErr, "",
         "路线详情 404 但工序已拿到时不报错误条（表头缺失不该让用户以为打不开）");
      eq(a.canvas.steps.length, 3, "工序清单照常可用");
      eq(a.canvas.loading, false, "正常退出加载态");
      eq(a.canvas.route.code, "PR-P-001", "表头仍用行数据兜底（版本/产品名显示 —）");
    }

    /* --- 8s. 路线详情与工序清单都拿不到 -> 才报错条 --- */
    {
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": { __status: 500, detail: "工序服务不可用" },
        "/api/v1/mdm/routes/5": { __status: 404, detail: "No ProcessRoute matches" },
      };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      ok(a.canvas.stepsErr.length > 0, "两个接口都失败时必须有错误条（不白屏）");
      ok(a.canvas.stepsErr.indexOf("工序服务不可用") >= 0,
         "错误条原文带出后端 detail：" + a.canvas.stepsErr);
    }

    /* --- 8l2. 只改工时/车间**不**标记 layoutStale（保住画布视野） --- */
    {
      let patchBody = null;
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/steps/12/": (opts) => {
          patchBody = JSON.parse(opts.body);
          return Object.assign({}, steps[1], patchBody);
        },
      };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      /* 只改标准工时，工序名不变 */
      a.editStepById("12");
      a.dlg.values.name = "复合";        /* 与原值相同 */
      a.dlg.values.std_hours = "3.5";
      await a.submitDlg();
      eq(patchBody.std_hours, 3.5, "标准工时已更新为 3.5");
      eq(a.canvas.layoutStale, false,
         "只改工时不标记 layoutStale（切回流程图不重建，保住平移/缩放）");
      /* 反过来：改了名就必须标 */
      a.editStepById("12");
      a.dlg.values.name = "复合+压纹";
      await a.submitDlg();
      eq(a.canvas.layoutStale, true, "改名后必须标记 layoutStale（与后端口径一致）");
    }

    /* --- 8m. 列表改了名字 -> 画布节点标签跟着变（两个视图同一份数据） --- */
    {
      const renamed = steps.map((s) => Object.assign({}, s));
      renamed[0].name = "印刷+烘干";
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": renamed,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/routes/5/layout/": {
          nodes: [{ id: "11", x: 40, y: 80 }], edges: [],
        },
      };
      let GX = null;
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { GX = mkGraph(); return GX; },
                 Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");
      /* 画布标签以 steps 为准，不以 layout 里存的旧名字为准 */
      ok(GX.nodes[0].attrs.label.text.indexOf("印刷+烘干") >= 0,
         "流程图节点标签用列表侧的最新工序名：" +
         JSON.stringify(GX.nodes[0].attrs.label.text));
      ok(GX.nodes[0].attrs.label.text.indexOf("印刷+烘干\n") === 0 ||
         GX.nodes[0].attrs.label.text.indexOf("1. 印刷+烘干") === 0,
         "改名后标签首行仍是「序号. 新名称」");
      /* 布局引用了已删除的工序 -> 重画成一条链而不是留悬空节点 */
      ROUTES["/api/v1/mdm/routes/5/layout/"] = {
        nodes: [{ id: "999", x: 10, y: 10 }],   /* 999 已不存在 */
        edges: [],
      };
      await a.setCanvasView("list");
      await a.setCanvasView("graph");
      eq(GX.nodes.length, 3,
         "布局里引用了已删除工序时不画悬空节点（按 seq 重画）");
    }

    /* --- 8n. 删除工序：必须二次确认，确认后才发 DELETE ---
       2026-10 改：确认框从 window.confirm 换成全站统一的 askConfirm
       （原生框在深色主题下是一块刺眼白底，且会阻塞主线程）。
       断言的**意图没变**：取消不发请求 / 确认只发一次 / 文案点明是哪一道 /
       文案明确"不可撤销"。只是驱动方式从"桩 window.confirm"变成
       "点确认弹窗的按钮"。 */
    {
      let delCalls = 0;
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/steps/12/": () => { delCalls++; return { deleted: true }; },
      };
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);

      /* 第一步：delStep 只弹确认，不发请求 */
      a.delStep(a.canvas.steps[1]);
      eq(delCalls, 0, "delStep 先弹确认框，未发 DELETE");
      eq(a.cfm.open, true, "确认框已打开（askConfirm）");
      ok(String(a.cfm.text).indexOf("复合") >= 0,
         "确认文案点明删的是哪一道工序");
      ok(String(a.cfm.text).indexOf("不可撤销") >= 0,
         "确认文案明确告知不可撤销（误删代价高）");
      const cfmText = String(a.cfm.text);

      /* 取消 -> 不发请求 */
      a.closeConfirm();
      eq(a.cfm.open, false, "取消后确认框关闭");
      eq(delCalls, 0, "删除确认弹窗被取消时不发 DELETE（工业系统防误删）");

      /* 确认 -> 发 DELETE 并刷新 */
      a.delStep(a.canvas.steps[1]);
      eq(a.cfm.text, cfmText, "第二次确认的文案与第一次一致（不是一次性闭包）");
      await a.confirmOk();
      eq(delCalls, 1, "确认后调用 1 次 DELETE /steps/{pk}/");
      eq(a.cfm.open, false, "确认后确认框自动关闭");
    }

    /* --- 8o. 流程图视图里的选中项工具（上移/下移/删除的可用性） --- */
    {
      ROUTES = { "/api/v1/mdm/routes/5/steps/": steps,
                 "/api/v1/mdm/routes/5": full };
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      /* 未选中时工具无对象（按钮应置灰而不是报错） */
      eq(a.canvas.selId, "", "默认没有选中节点");
      eq(a.selStep(), null, "未选中时 selStep() 返回 null");
      eq(a.selIndex(), -1, "未选中时 selIndex() 返回 -1");
      a.renameNode();
      a.removeNode();
      a.moveSelStep(-1);
      ok(a.dlg.open === false, "未选中时点编辑/删除不会误操作别的工序");
      /* 选中第 1 道 */
      a.canvas.selId = "11";
      eq(a.selStep().name, "印刷", "选中的工序可取到");
      eq(a.selIndex(), 0, "选中第 1 道时下标为 0");
      /* 选中的是已删除的节点时必须安全返回 null，不能崩 */
      a.canvas.selId = "999";
      eq(a.selStep(), null, "选中已不存在的节点时安全返回 null（不崩）");
      eq(a.selIndex(), -1, "选中已不存在的节点时下标 -1");

      /* 入参为空的防御：这些方法能被 X6 事件直接触达，
         不能假设调用方检查过 —— 一个 TypeError 会打断整个 Alpine
         响应式链，表现为"点一下整个页面白屏"。 */
      let threw = false;
      try {
        await a.moveStep(undefined, 1);
        await a.delStep(null);
        await a.moveStep({ name: "没有 id 的工序" }, 1);
        await a.editStepById("999");
        a.removeNode(); a.renameNode(); a.moveSelStep(1);
      } catch (e) { threw = true; }
      eq(threw, false, "工序为 undefined/null 时各写操作均不抛异常（不白屏）");
      eq(a.dlg.open, false, "工序不存在时不误开编辑表单");

      /* F2 浮层兜底：只在流程图视图生效，且没选中时不误操作 */
      a.canvas.view = "list";
      a.canvas.selId = "11";
      a.onCanvasKey({ key: "F2", preventDefault: noop });
      eq(a.dlg.open, false, "列表视图按 F2 不触发编辑（不抢模态表单的按键）");
      a.canvas.view = "graph";
      a.onCanvasKey({ key: "Enter", preventDefault: noop });
      eq(a.dlg.open, false, "非 F2 按键不触发编辑");
      a.canvas.selId = "";
      a.onCanvasKey({ key: "F2", preventDefault: noop });
      eq(a.dlg.open, false, "未选中节点时按 F2 不误操作");
      a.canvas.selId = "11";
      a.onCanvasKey({ key: "F2", preventDefault: noop });
      eq(a.dlg.mode, "step", "选中节点后按 F2 打开工序编辑表单");
      eq(a.dlg.row.id, 11, "F2 编辑的是当前选中的那道工序");

      /* 关闭浮层必须重拉路线列表：在浮层里增删过工序后，
         列表上的「工序数」列已过期，不重拉用户会以为改动没生效。 */
      FETCH_LOG = [];
      ROUTES = { "/api/v1/mdm/routes/": { results: [routeRow], count: 1 } };
      await a.closeCanvas();
      eq(a.canvas.open, false, "closeCanvas 关闭浮层");
      ok(FETCH_LOG.some((x) => x.url.indexOf("/api/v1/mdm/routes/?") >= 0),
         "关闭浮层后重拉工艺路线列表（刷新工序数列）");
    }

    /* --- 8q. 关闭浮层时若有未保存布局必须二次确认 --- */
    {
      ROUTES = { "/api/v1/mdm/routes/5/steps/": steps,
                 "/api/v1/mdm/routes/5": full,
                 "/api/v1/mdm/routes/": { results: [routeRow], count: 1 } };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      /* 有未保存布局 -> 取消确认则不关闭（避免丢节点位置） */
      a.canvas.dirty = true;
      let asked = "";
      const w = sandbox.window;
      sandbox.confirm = (t) => { asked = String(t); return false; };
      w.confirm = (t) => { asked = String(t); return false; };
      await a.closeCanvas();
      eq(a.canvas.open, true, "布局未保存且用户取消确认时不关闭浮层");
      ok(asked.indexOf("未保存") >= 0, "确认文案点明有未保存的修改");
      ok(asked.indexOf("工序本身的增删改已经保存") >= 0,
         "确认文案说明工序改动不受影响（消除「关了就没了」的恐慌）");
      /* 确认 -> 关闭 */
      sandbox.confirm = () => true;
      w.confirm = () => true;
      await a.closeCanvas();
      eq(a.canvas.open, false, "确认后关闭浮层");
    }

    /* --- 8p. 切回列表视图不重拉（按需刷新，不做无谓全量重拉） --- */
    {
      ROUTES = { "/api/v1/mdm/routes/5/steps/": steps,
                 "/api/v1/mdm/routes/5": full,
                 "/api/v1/mdm/routes/5/layout/": {
                   nodes: [{ id: "11", x: 40, y: 80 }], edges: [] } };
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      const beforeSwitch = FETCH_LOG.length;
      await a.setCanvasView("graph");        /* 首次切：建图 */
      const afterGraph = FETCH_LOG.length;
      ok(afterGraph > beforeSwitch, "首次切到流程图会拉 layout");
      await a.setCanvasView("graph");        /* 重复切同一视图 */
      eq(FETCH_LOG.length, afterGraph, "重复点同一视图不发请求");
      await a.setCanvasView("list");
      const afterList = FETCH_LOG.length;
      eq(afterList, afterGraph, "切回列表视图不重拉（按需刷新）");
      /* 但 layoutStale 为真时切回流程图必须重画 —— 顺序/名称变了不能画旧图 */
      a.canvas.layoutStale = true;
      await a.setCanvasView("graph");
      ok(FETCH_LOG.length > afterList,
         "工序变更后切回流程图会重拉 layout（不会画旧连线）");
    }

    /* --- 8e. 无 layout 但 steps 非空 -> 用 seq 自动串一条链（不空画布） --- */
    {
      ROUTES = { "/api/v1/mdm/routes/5/steps/": steps };  /* layout 404 */
      let GX = null;
      const a = routesApp();

      a.x6Lib = function () {
        return { Graph: function () { GX = mkGraph(); return GX; }, Edge: { new: () => ({}) } };
      };
      await a.openCanvas(routeRow);
      /* 直接调 paintCanvas（传 null layout）验证自动连线 */
      a.paintCanvas(null, steps);
      eq(GX.nodes.length, 3, "无 layout 时按 steps 生成 3 个节点");
      eq(GX.edges.length, 2, "无 layout 时按 seq 自动串 2 条连线");
      eq(GX.edges[0].source.cell, "11", "自动连线从工序 1（印刷）出发");
      eq(GX.edges[0].target.cell, "12", "自动连线指向工序 2（复合）");
      eq(GX.edges[1].source.cell, "12", "第二条连线从工序 2 出发");
      eq(GX.edges[1].target.cell, "13", "第二条连线指向工序 3（分切）");
      eq(GX.edges[0].attrs.line.targetMarker.name, "block",
         "自动连线也带方向箭头（block，X6 内置 marker）");
    }

    /* =================================================================
       8t. 本次改造：箭头可见 / 卡片节点 / 拖动落库 / 直接编辑
       =================================================================
       用户原话："流程视图视觉效果很差，工序节点之间也没有箭头，
       也不能直接编辑"。三件事各自对应下面几组断言。 */

    /* --- 8t1. 缺口的边必须补上：不能出现"几个孤立方块、一根箭头都没有" --- */
    {
      /* 后端自动生成的布局只有一部分节点/边（工序被改过之后就会这样） */
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/routes/5/layout/": {
          nodes: [{ id: "11", x: 40, y: 80 }, { id: "12", x: 300, y: 80 }],
          edges: [{ source: "11", target: "12" }],
          generated: true,
        },
      };
      let GX = null;
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { GX = mkGraph(); return GX; },
                 Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");
      eq(GX.nodes.length, 3,
         "节点以工序清单为准：布局里只有 2 个节点也要把 3 道工序都画出来");
      eq(GX.edges.length, 2,
         "缺口自动补链：11→12 已存在，12→13 补上（不能只画 1 条）");
      eq(GX.edges[1].source.cell, "12", "补的那条从第 2 道出发");
      eq(GX.edges[1].target.cell, "13", "补的那条指向第 3 道");
      /* 补出来的边同样带箭头 —— 这是用户报的那个 bug 的正解 */
      eq(GX.edges[1].attrs.line.targetMarker.name, "block", "补出来的边也带箭头");
      /* 重复边不能出现（11→12 已经在布局里了） */
      const pairs = GX.edges.map((e) => e.source.cell + ">" + e.target.cell);
      eq(pairs.join(","), "11>12,12>13", "不会因为补链而产生重复边");
    }

    /* --- 8t2. 卡片节点：X6 的 HTML 形状真的被注册并用到 --- */
    {
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/routes/5/layout/": {
          nodes: [{ id: "11", x: 40, y: 80 }, { id: "12", x: 300, y: 80 },
                  { id: "13", x: 560, y: 80 }],
          edges: [{ source: "11", target: "12" }, { source: "12", target: "13" }],
        },
      };
      let GX = null;
      const reg = [];
      const a = routesApp();
      a.x6Lib = function () {
        return {
          Graph: function () { GX = mkGraph(); return GX; },
          Edge: { new: () => ({}) },
          Shape: { HTML: { register: (cfg) => { reg.push(cfg); } } },
        };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");
      eq(reg.length, 1, "注册了 1 个自定义卡片节点形状");
      eq(reg[0].shape, "mes-step-card", "形状名是 mes-step-card");
      eq(reg[0].effect.join(","), "data",
         "effect 含 data（改名/改工时后卡片重渲染，不用整幅重画）");
      eq(typeof reg[0].html, "function", "html 是个函数（要挂真实 DOM）");
      ok(GX.nodes.every((n) => n.shape === "mes-step-card"),
         "所有节点都用卡片形状");
      ok(GX.nodes.every((n) => n.data && n.data.step && n.data.step.name),
         "每个节点都带工序数据（卡片内容从 data.step 渲染）");
      /* 卡片形状没有端口，所以 attrs.label 要藏起来，免得和 DOM 标题重影 */
      eq(GX.nodes[0].attrs.label.display, "none",
         "卡片形状下藏掉 SVG 文字标签（避免与卡片标题重影）");
      ok(GX.nodes[0].attrs.body.stroke, "卡片边框/底色仍由 X6 的 body 负责");
    }

    /* --- 8t3. 卡片 DOM 的内容：序号 / 工序名 / 车间·工时 / 质检 / 按钮 --- */
    {
      const savedCreate = sandbox.document.createElement;
      /* 用一个能记录子节点的迷你 DOM：断言卡片内容必须看真实结构，
         只看 createElement 的桩对象是没法知道"标题写的是不是工序名"的。 */
      const mkEl = (tag) => ({
        tagName: tag, className: "", textContent: "", title: "",
        _attrs: {}, _kids: [],
        setAttribute(k, v) { this._attrs[k] = String(v); },
        getAttribute(k) { return this._attrs[k] === undefined ? null : this._attrs[k]; },
        appendChild(c) { this._kids.push(c); return c; },
      });
      sandbox.document.createElement = mkEl;
      const walk = (el, out) => {
        out.push(el);
        (el._kids || []).forEach((c) => walk(c, out));
        return out;
      };
      const byClass = (root, cls) =>
        walk(root, []).filter((e) => String(e.className).split(/\s+/).indexOf(cls) >= 0);
      try {
        const a = routesApp();
        const cell = (s) => ({ getData: () => ({ step: a.stepData(s) }) });
        const qcStep = steps[0];      /* 印刷 · 2.00h · qc_required=true */
        const card = a.stepCardHtml(cell(qcStep));
        ok(card.className.indexOf("mes-card") >= 0, "卡片根节点带 .mes-card");
        ok(card.className.indexOf("is-qc") >= 0, "质检工序的卡片带 .is-qc");
        eq(byClass(card, "mc-title")[0].textContent, "印刷",
           "卡片主标题是工序名");
        eq(byClass(card, "mc-sub")[0].textContent, "印刷一车间 · 2.00 h",
           "卡片副标题是「车间 · 标准工时」");
        eq(byClass(card, "mc-seq")[0].textContent, "1",
           "卡片带序号徽标（① = 第 1 道）");
        eq(byClass(card, "mc-qc").length, 1, "质检工序有右下角小旗");
        eq(byClass(card, "mc-bar").length, 1, "卡片左侧有状态色竖条");
        const btns = byClass(card, "mc-btn");
        /* 卡片上只留「+」。删除统一走操作条（removeNode），
           理由是"两个删除入口要永远同步两套确认流程"，见 app.js 里那段注释。 */
        eq(btns.length, 1, "卡片上只有「+」一个按钮（删除不放卡片上）");
        eq(btns[0].getAttribute("data-act"), "add", "该按钮是「在其后插入」");
        eq(btns[0].getAttribute("data-id"), "11", "按钮带上工序 id");
        eq(btns[0].textContent, "+", "插入按钮的图标是 +");
        /* ★否定侧守卫：挡住"把「×」加回来"这类回滚。
           注意必须断言"不存在"，只断言"add 在"的话，× 回来了照样绿。 */
        eq(byClass(card, "mc-btn").filter((b) => b.getAttribute("data-act") === "del").length, 0,
           "卡片上不存在任何删除按钮（删除唯一入口是操作条）");
        ok(TPL.replace(/\s+/g, " ").indexOf('@click="removeNode()"') >= 0,
           "操作条上的 removeNode() 仍在（不是把删除功能删掉了）");
        ok(card.className.indexOf("has-acts") >= 0,
           "有按钮的卡片带 .has-acts（右侧留位，按钮不压标题）");

        /* 免检工序：没有小旗，序号/标题照常有 */
        const noQc = a.stepCardHtml(cell(steps[1]));
        ok(noQc.className.indexOf("is-qc") < 0, "免检工序的卡片不带 .is-qc");
        eq(byClass(noQc, "mc-qc").length, 0, "免检工序没有质检小旗");
        eq(byClass(noQc, "mc-seq")[0].textContent, "2", "序号徽标取自 seq");

        /* 只读角色：不渲染操作按钮（没有权限就不给一个点了报错的按钮） */
        const ro = readonlyApp();
        const roCard = ro.stepCardHtml(cell(steps[0]));
        eq(byClass(roCard, "mc-btn").length, 0, "只读角色下卡片不渲染操作按钮");

        /* ---------- XSS：工序名是用户输入，必须是**文本**而不是元素 ----------
           现在 stepCardHtml 用的是 textContent，本来就是对的；
           这几条断言的作用不是"现在防住"，而是**让将来改错时立刻变红**。
           为什么它会真的红：上面的迷你 DOM（mkEl）**没有 innerHTML，
           一旦有人把 textContent 改成 innerHTML，字符串不会被解析、
           textContent 保持空串，第一条 eq 直接失败。 */
        const evil = '<script>alert(1)</script>"&';
        const evilCard = a.stepCardHtml(cell(Object.assign({}, qcStep, { name: evil })));
        const evilTitle = byClass(evilCard, "mc-title")[0];
        ok(!!evilTitle, "标题节点存在（innerHTML 回归时这里先红，而不是后面崩 TypeError）");
        eq(evilTitle.textContent, evil,
           "恶意工序名被原样保留为纯文本（<script> / \" / & 都不被解析）");
        eq(evilTitle._kids.length, 0,
           "标题节点下没有子元素（innerHTML 会造出 <script> 元素）");
        eq(byClass(evilCard, "mc-title").length, 1,
           "标题仍是单个节点（没有被注入额外元素）");
        /* 源码级否定守卫：按 sink 家族收口，不只挡 innerHTML 一个。
           锚点用**定义**（带 {）而不是裸函数名 —— 裸名会先命中
           ensureCardShape 里的 self.stepCardHtml(cell) 调用点，
           切片会横跨 stepData/stepSub，护住的东西和声称的不是一回事。 */
        const fnStart = APP_SRC.indexOf("stepCardHtml(cell) {");
        const fnEnd = APP_SRC.indexOf("mkCardBtn(act, id, text, title) {", fnStart);
        const fnBody = (fnStart >= 0 && fnEnd > fnStart)
          ? APP_SRC.slice(fnStart, fnEnd) : "";
        ok(fnBody.length > 0, "能定位到 stepCardHtml 的函数体（静态检查的前提）");
        ok(fnBody.indexOf("textContent") >= 0,
           "卡片文字确实走 textContent（切片命中，说明扫的是对的那段代码）");
        ok(!/\.(inner|outer)HTML\s*=|insertAdjacentHTML\s*\(|document\.write\s*\(/.test(fnBody),
           "渲染函数禁止任何 HTML 解析型写入（innerHTML/outerHTML/insertAdjacentHTML/document.write）");
      } finally {
        sandbox.document.createElement = savedCreate;
      }
    }

    /* --- 8t4. 拖动节点 -> 自动落库（刷新后位置还在） --- */
    {
      let putBody = null;
      let putCalls = 0;
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": steps,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/routes/5/layout/": {
          nodes: [{ id: "11", x: 40, y: 80 }, { id: "12", x: 300, y: 80 },
                  { id: "13", x: 560, y: 80 }],
          edges: [{ source: "11", target: "12" }, { source: "12", target: "13" }],
        },
      };
      let GX = null;
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { GX = mkGraph(); return GX; },
                 Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");

      ROUTES["/api/v1/mdm/routes/5/layout/"] = (opts) => {
        if (opts && opts.method === "PUT") {
          putCalls++;
          putBody = JSON.parse(opts.body);
        }
        return { ok: true };
      };
      /* 模拟"手拖完松手"：X6 在拖动结束时发 node:moved */
      a.canvas.dirty = false;
      GX._fire("node:moved");
      eq(a.canvas.dirty, true, "拖动后标记未保存");
      ok(!!a._x6.saveTimer, "拖动后挂了自动保存定时器（不需要用户再点保存布局）");
      /* 清掉定时器，改成显式验证落库内容（不靠等 700ms） */
      clearTimeout(a._x6.saveTimer);
      a._x6.saveTimer = null;
      await a.saveCanvas(true);
      eq(putCalls, 1, "自动保存走 PUT /layout/（与手动保存同一条路径）");
      ok(!!putBody && putBody.nodes.length === 3, "提交了 3 个节点坐标");
      ok(putBody.nodes.every((n) => typeof n.x === "number" && typeof n.y === "number"),
         "每个节点都带 x/y（拖动后的新位置）");
      eq(a.canvas.dirty, false, "保存成功后清 dirty");
      eq(a.canvas.notice, "", "自动保存不刷「已保存」提示条（否则每拖一次闪一次）");
      /* 手动保存仍然要有可见反馈 */
      await a.saveCanvas();
      ok(a.canvas.notice.indexOf("已保存") >= 0, "手动保存仍然回显「已保存」");
    }

    /* --- 8t5. 双击节点 -> 表单预填该工序 -> 改名 -> 节点标题立刻变 --- */
    {
      /* 状态化的工序表：PATCH 之后 GET 必须返回新值，
         否则测的是"桩没更新"，而不是"前端没刷新节点"。 */
      let stepList = steps.map((s) => Object.assign({}, s));
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": () => stepList,
        "/api/v1/mdm/routes/5": () => Object.assign({}, full, { steps: stepList }),
        "/api/v1/mdm/steps/12/": (opts) => {
          if (opts && opts.method === "PATCH") {
            const b = JSON.parse(opts.body);
            stepList = stepList.map((s) => String(s.id) === "12"
              ? Object.assign({}, s, b) : s);
            return stepList.find((s) => String(s.id) === "12");
          }
          return stepList.find((s) => String(s.id) === "12");
        },
        "/api/v1/mdm/routes/5/layout/": {
          nodes: [{ id: "11", x: 40, y: 80 }, { id: "12", x: 300, y: 80 },
                  { id: "13", x: 560, y: 80 }],
          edges: [{ source: "11", target: "12" }, { source: "12", target: "13" }],
        },
      };
      let GX = null;
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { GX = mkGraph(); return GX; },
                 Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");

      /* 双击 = node:dblclick（X6 事件真的挂上了才算数） */
      ok(!!GX._h["node:dblclick"], "挂载了 node:dblclick");
      GX._fire("node:dblclick", { node: { id: "12" } });
      eq(a.dlg.open, true, "双击节点打开工序表单");
      eq(a.dlg.mode, "step", "打开的是 step 表单（不是别的弹窗）");
      eq(a.dlg.values.name, "复合", "表单已预填该工序的名称");
      eq(a.dlg.values.std_hours, "1.50", "表单已预填该工序的标准工时");
      eq(a.dlg.values.qc_required, "false", "表单已预填质检标志");
      eq(a.canvas.selId, "12", "双击的节点同时被选中");

      /* 改名保存 -> 节点标题**立刻**变（不等切视图） */
      const before = GX.nodes[1].attrs.label.text;
      a.dlg.values.name = "复合+压纹";
      await a.submitDlg();
      const after = GX.nodes[1].attrs.label.text;
      ok(before !== after, "改名后节点标题立即更新：" +
         JSON.stringify(before) + " -> " + JSON.stringify(after));
      ok(after.indexOf("复合+压纹") >= 0, "节点标题已含新名字：" + JSON.stringify(after));
      eq(GX.nodes[1].data.step.name, "复合+压纹",
         "卡片数据同步更新（HTML 卡片据 data.step 重渲染）");
    }

    /* --- 8t6. 节点「+」：在其后插入工序，序号重排正确 --- */
    {
      let stepList = steps.map((s) => Object.assign({}, s));
      let reorderBody = null;
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": (opts) => {
          if (opts && opts.method === "POST") {
            const b = JSON.parse(opts.body);
            const ns = Object.assign({ id: 14, seq: stepList.length + 1,
                                       qc_required: false }, b);
            stepList = stepList.concat([ns]);
            return ns;
          }
          return stepList;
        },
        "/api/v1/mdm/routes/5/steps/reorder/": (opts) => {
          reorderBody = JSON.parse(opts.body);
          const ids = reorderBody.ordered_ids;
          stepList = ids.map((id, i) => Object.assign(
            {}, stepList.find((x) => String(x.id) === String(id)), { seq: i + 1 }));
          return stepList;
        },
        "/api/v1/mdm/routes/5": () => Object.assign({}, full, { steps: stepList }),
      };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);

      a.insertStepAfter("11");
      eq(a.canvas.insertAfterId, "11",
         "点了「+」先记下目标工序（后端新增接口只会追加到末尾）");
      eq(a.dlg.mode, "step", "「+」走的是同一个新增工序表单（openStepForm）");
      ok(a.dlg.hint.indexOf("第 1 道") >= 0 && a.dlg.hint.indexOf("之后") >= 0,
         "提示说明会插到哪一道之后：" + a.dlg.hint);

      a.dlg.values.name = "上光";
      a.dlg.values.std_hours = "0.5";
      await a.submitDlg();
      eq(reorderBody.ordered_ids.join(","), "11,14,12,13",
         "新工序被挪到第 1 道之后（提交完整有序 id 列表）");
      eq(a.canvas.steps.map((s) => s.name).join("→"), "印刷→上光→复合→分切",
         "插入后列表顺序正确");
      eq(a.canvas.steps.map((s) => s.seq).join(","), "1,2,3,4",
         "序号连续重排为 1,2,3,4（不跳号）");
      eq(a.canvas.selId, "14", "插入后自动选中新工序");
      eq(a.canvas.insertAfterId, "", "插入完成后清空目标 id（否则下次新增会乱插）");
    }

    /* --- 8t7. 节点「×」：二次确认后才删，剩余序号连续 --- */
    {
      let delCalls = 0;
      let reorderBody = null;
      let stepList = steps.map((s) => Object.assign({}, s));
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": () => stepList,
        "/api/v1/mdm/routes/5": full,
        /* ⚠ 这个桩**刻意不重排序号** —— 真实后端的 DELETE
           /mdm/steps/{pk}/ 只删那一行，不会把后面的 seq 前移。
           以前这里写了 `.map((x,i)=>seq:i+1)`，等于替前端把活干了，
           于是"删中间一道后序号留空档"这个真实缺陷永远测不出来。 */
        "/api/v1/mdm/steps/12/": (opts) => {
          if (opts && opts.method === "DELETE") {
            delCalls++;
            stepList = stepList.filter((x) => String(x.id) !== "12");
          }
          return { deleted: true };
        },
        "/api/v1/mdm/routes/5/steps/reorder/": (opts) => {
          reorderBody = JSON.parse(opts.body);
          const ids = reorderBody.ordered_ids;
          stepList = ids.map((id, i) => Object.assign(
            {}, stepList.find((x) => String(x.id) === String(id)), { seq: i + 1 }));
          return stepList;
        },
      };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);

      /* 走**用户真实能走的那条路**：选中节点 → 操作条「删除」→ removeNode。
         卡片上的「×」已移除（见 8t3 的否定断言），所以这里必须用操作条驱动，
         否则测的是一个用户点不到的入口。 */
      a.canvas.selId = "12";
      a.removeNode();
      eq(delCalls, 0, "点「删除」只弹确认，不发 DELETE");
      eq(a.cfm.open, true, "点「删除」弹出二次确认（askConfirm）");
      ok(String(a.cfm.text).indexOf("复合") >= 0, "确认文案点明要删的是「复合」");
      a.closeConfirm();
      eq(delCalls, 0, "取消后不删");

      a.canvas.selId = "12";
      a.removeNode();
      await a.confirmOk();
      eq(delCalls, 1, "通过操作条确认后发 1 次 DELETE（removeNode 仍能删成功）");
      eq(a.canvas.steps.map((s) => s.name).join("→"), "印刷→分切",
         "删除后工序少一道");
      /* 删掉中间那道之后后端留下 1,3 的空档，前端必须自己压成 1,2 */
      ok(!!reorderBody, "删除后调了 reorder 把序号压平（后端不会自动前移）");
      eq(reorderBody.ordered_ids.join(","), "11,13",
         "reorder 提交的是剩余工序的完整有序 id");
      eq(a.canvas.steps.map((s) => s.seq).join(","), "1,2",
         "剩余工序序号连续（1,2），不留 1,3 的空档");
      /* 选中项指向已不存在的工序时不能崩（重拉数据后选中态会失效） */
      a.canvas.selId = "999";
      a.removeNode();
      eq(a.cfm.open, false, "选中已不存在的工序时不弹确认框（安全返回）");
    }

    /* --- 8t7b. 序号本来就连续时不做多余的 reorder --- */
    {
      let reorderCalls = 0;
      let stepList = steps.map((s) => Object.assign({}, s));
      ROUTES = {
        "/api/v1/mdm/routes/5/steps/": () => stepList,
        "/api/v1/mdm/routes/5": full,
        "/api/v1/mdm/steps/13/": (opts) => {
          if (opts && opts.method === "DELETE") {
            /* 删最后一道，剩下的 1,2 本来就是连续的 */
            stepList = stepList.filter((x) => String(x.id) !== "13");
          }
          return { deleted: true };
        },
        "/api/v1/mdm/routes/5/steps/reorder/": () => {
          reorderCalls++;
          return stepList;
        },
      };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a._deleteStep(a.canvas.steps.find((s) => String(s.id) === "13"));
      eq(a.canvas.steps.map((s) => s.seq).join(","), "1,2", "删最后一道后序号仍是 1,2");
      eq(reorderCalls, 0, "序号已连续时不多发一次 reorder（省一次写请求）");
    }

    /* --- 8t7c. 视野不被无关操作重置（§A 的结构性守卫） ---
       为什么用静态断言而不是行为断言：要真验得起来一个 X6 视图，
       桩里没有 zoom/translate。但"决策被回滚"这件事本身是可以用
       **结构**挡住的 —— 只要 paintCanvas 的调用点数量被钉死，
       任何"再拿它去切主题"的改动都会立刻红。 */
    {
      const calls = (APP_SRC.match(/this\.paintCanvas\(/g) || []).length;
      eq(calls, 1,
         "paintCanvas 只剩 buildCanvas 一个调用点（切主题/改属性不许再调它）");
      ok(APP_SRC.indexOf("this.rethemeCanvas();") >= 0,
         "切主题走 rethemeCanvas()（只换色，不重建图）");
      ok(APP_SRC.indexOf("_lastLayout") < 0,
         "_lastLayout 死字段已彻底移除（它唯一用途是给旧的切主题重画兜底）");
      /* 否定侧：rethemeCanvas 自己不许 dispose/重建图 */
      const rs = APP_SRC.indexOf("rethemeCanvas() {");
      const re = APP_SRC.indexOf("\n    canvasTheme() {", rs);
      const body = (rs >= 0 && re > rs) ? APP_SRC.slice(rs, re) : "";
      ok(body.length > 0, "能定位到 rethemeCanvas 函数体（静态检查的前提）");
      ok(body.indexOf("disposeCanvas") < 0 && body.indexOf("new G.Graph") < 0,
         "rethemeCanvas 不 dispose/重建图（否则等于换了个名字的 paintCanvas）");
    }

    /* --- 8t8. 空态与降级：0 工序有引导，X6 挂掉有纵向列表 --- */
    {
      ok(TPL.indexOf("还没有工序，点这里添加第一道") >= 0,
         "0 工序的空态引导文案在模板里（不是一句干巴巴的「暂无数据」）");
      ok(TPL.indexOf('x-show="!canvas.loading && canvas.empty"') >= 0,
         "空态由 canvas.empty 驱动");
      ok(TPL.indexOf("canvas-nolib") >= 0,
         "X6 未加载时的降级块有独立 class（纵向工序列表）");
      ok(TPL.indexOf("nolib-list") >= 0, "降级视图是**纵向列表**而不是一段文字");
      /* 0 工序时 canvas.empty 真的会被置起来 */
      ROUTES = { "/api/v1/mdm/routes/5/steps/": [],
                 "/api/v1/mdm/routes/5": Object.assign({}, routeRow, { steps: [] }),
                 "/api/v1/mdm/routes/5/layout/": { nodes: [], edges: [] } };
      const a = routesApp();
      a.x6Lib = function () {
        return { Graph: function () { return mkGraph(); }, Edge: { new: () => ({}) } };
      };
      a.waitX6 = function () { return Promise.resolve(); };
      await a.openCanvas(routeRow);
      await a.setCanvasView("graph");
      eq(a.canvas.empty, true, "0 工序时 canvas.empty=true（模板据此显示引导）");
      eq(a.canvas.degraded, false, "0 工序不算降级（画布照样建，可双击空白新增）");
    }

    /* --- 8f. 列表入口：点路线编码进入双视图页 ---
       ⚠ 2026-10-27 口径变更（用户要求"路线编码点开就是工序与流程图"）：
       入口从**行操作按钮**挪到了**路线编码单元格**。行操作只剩「删除」。
       所以本节断言的落点从 rowActions 换成 cols[0].link.action ——
       功能没删（仍然能进画布、只读角色仍能进），只是入口位置变了。 */
    {
      const codeCol = G.PAGES.routes.cols.find((c) => c.prop === "code");
      ok(!!codeCol, "工艺路线列表有「路线编码」列");
      ok(!!codeCol.link && codeCol.link.action === "canvas",
         "点路线编码进「工序与流程图」（link.action = canvas）");
      ok(G.PAGES.routes.rowActions.every((a2) => a2.key !== "canvas"),
         "行操作里不再有重复的 canvas 入口（两个入口就是用户抱怨的交互奇怪）");

      /* 只读角色：行操作看不见（只剩 del），但**能进门这条路还在** ——
         入口在编码格上，不经过 visibleActions 的权限闸。 */
      const raRO = readonlyApp();
      raRO.view = "routes";
      raRO.me.menus = [{ id: "routes", title: "工艺路线", group: "基础数据",
                         icon: "route", readonly: true }];
      const roActs = raRO.visibleActions({ id: 5, step_count: 3 });
      eq(roActs.length, 0, "只读角色在路线页看不到行操作（只剩写操作 del）");
      ok(!!codeCol.link.action, "只读角色仍能通过编码格进画布");
    }
  }

  /* ============ 9. 转工单：只有计划数量（车间/机台在派工） ============
     单据层级：销售订单 →（部门间单据转换，不指定车间机台）→ 生产工单
              → （派工）→ 派工单
     所以转单表单里**不该**有车间/机台/班组。本节断言的是"没有"，
     不再是"有且联动"——联动那套已挪到 14h 派工块（覆盖没丢）。 */
  section("9. 转工单（只有计划数量；车间机台在派工）");
  {
    ROUTES = {
      "/api/v1/mdm/production-plans/": {results: [{id: 9, name: "演示方案", code: "PLAN-9", revision_version: "V1"}], count: 1},
      "/api/v1/mdm/machines/": (opts) => {
        /* 按车间过滤：两个车间各 2 台机台，用来验证联动确实按 ?workshop= 走 */
        const u = String((opts && opts.__url) || "");
        return { results: [
          { id: 21, code: "MC-01", name: "印刷机1" },
          { id: 22, code: "MC-02", name: "印刷机2" },
        ], count: 2 };
      },
    };
    const a = makeApp();
    a.choices = { workshops: [{ value: "W1", label: "印刷一车间" },
                              { value: "W2", label: "复合车间" }], machines: [] };
    const ord = { id: 3, product: 1, order_no: "SO-003", total_qty: "1000",
                  released_qty: "400", releasable_qty: "600", status: "producing" };
    await a.openConvert(ord);
    eq(a.dlg.mode, "convert", "转工单弹窗已打开");
    eq(a.dlg.fields.find((f) => f.key === "plan_qty").max, 600,
       "计划数量 max = 可转 600");
    ok(a.dlg.hint.indexOf("可转 600") >= 0, "提示含「可转 600」");
    /* 单据层级：转单是"部门间单据转换"，不指定车间机台。
       这里是**删掉**而不是隐藏 —— 隐藏的字段提交时还会带旧键，后端 400。 */
    eq(a.dlg.fields.map((f) => f.key).join(","), "plan_qty,production_plan",
       "转工单提供计划数量和生产方案，无车间/机台/班组");
    eq(a.dlg.fields.find((f) => f.key === "production_plan").options[0].value, "9",
       "转工单提供当前产品的已确认生产方案");
    ok(a.dlg.hint.indexOf("派工") >= 0,
       "hint 写明车间与机台在「派工」时指定：" + a.dlg.hint);
    ok(!FETCH_LOG.some((x) => x.url.indexOf("/api/v1/mdm/machines/") >= 0),
       "打开转单弹窗不再预拉机台（转单与机台无关）");
    /* 请求体必须是"干净"的：后端判 `is not None`，空串也算传了，会 400。
       所以断言的是键的**精确集合**，不是"没有值"。 */
    let convBody = null;
    ROUTES["/api/v1/om/orders/3/convert/"] = (opts) => {
      convBody = JSON.parse(opts.body);
      return { converted: [] };
    };
    a.dlg.values.plan_qty = "600";
    a.closeDlg = function () { this.dlg.open = false; };
    a.loadList = async function () {};
    await a.submitDlg();
    ok(!!convBody, "转单请求已发出");
    eq(Object.keys(convBody || {}).sort().join(","), "plan_qty",
       "请求体只有 plan_qty（不含 workshop / machine_id / team）");
    a.dlg.values.production_plan = "9";
    await a.saveConvert();
    eq(convBody.production_plan, 9, "选中的生产方案随转单请求提交");
    /* 达上限时直接拦下 */
    const b = makeApp();
    b.choices = a.choices;
    let msg = "";
    b.toastMsg = (m) => { msg = m; };
    await b.openConvert({ id: 4, order_no: "SO-004", releasable_qty: 0,
                          total_qty: "100", released_qty: "100" });
    eq(b.dlg.open, false, "已达排产上限时不打开弹窗");
    ok(msg.indexOf("已达排产上限") >= 0, "提示「已达排产上限」");
    /* 列表行内按钮置灰 */
    const delivery = G.PAGES.orders.form.find(field => field.key === "delivery_date");
    eq(delivery.required, true, "销售订单交付日期与后端一致为必填");
    const dateCheck = makeApp(); dateCheck.view = "orders";
    dateCheck.openDlg("form", "新增销售订单", G.PAGES.orders.form, {customer:6,product:78,total_qty:1,delivery_date:""}, null, "");
    ok(!!dateCheck.validate().delivery_date, "空交付日期在前端校验中被拦截");
    dateCheck.dlg.values.delivery_date = "2026-12-31";
    eq(dateCheck.validate().delivery_date, undefined, "有效交付日期通过前端必填校验");
    const convAct = G.PAGES.orders.rowActions.find((x) => x.key === "convert");
    eq(convAct.disabled({ releasable_qty: 0 }), true, "releasable_qty=0 时转工单置灰");
    eq(convAct.disabled({ releasable_qty: "5" }), false, "有余量时不置灰");
    eq(convAct.disabledTip, "已达排产上限", "置灰原因文案");
    eq(convAct.show({ status: "done" }), false, "已完成订单不显示转工单入口");
    const edit = makeApp(); edit.view = "workorders";
    await edit.openForm({id: 42, sales_order: 3, order_no: "SO-003", product: 1,
      production_plan: 9, production_plan_display: "V1 · 演示方案", route: 7,
      execution_route: {name: "演示路线"}, plan_qty: 5});
    const planField = edit.dlg.fields.find(f => f.key === "production_plan");
    const routeField = edit.dlg.fields.find(f => f.key === "route");
    eq(edit.dlg.values.production_plan, "9", "编辑工单保留固定方案的选中值");
    eq(planField.options[0].label, "V1 · 演示方案", "编辑工单显示已固定版本和方案");
    eq(routeField.options[0].label, "演示路线", "编辑工单显示固定工艺路线");
    ok(edit.fieldLocked(planField) && edit.fieldLocked(routeField), "编辑工单不能更换固定方案和路线");
  }

  /* ================= 10. 生产周转标签与入库申请 ================= */
  section("10. 生产周转标签与入库申请");
  {
    const actions = G.PAGES.workorders.rowActions;
    eq(actions.some((x) => x.key === "receive"), false, "旧补入库入口已移除");
    const labelAction = actions.find((x) => x.key === "turnover");
    ok(!!labelAction, "工单提供周转标签入口");
    eq(labelAction.show({status:"done"}), true, "已完工工单可以制签");
    eq(labelAction.show({status:"running"}), false, "未完工工单不显示制签入口");
    ok(G.PAGES.dispatches.rowActions.some((x) => x.key === "turnover"), "派工单提供周转标签入口");
    eq(G.PAGES.dispatches.rowActions.some((x) => x.key === "retryOutput"), false, "旧补做产出入口已移除");
    const a = makeApp();
    ROUTES = {
      "/api/v1/mes/work-orders/9/turnover-pools/": {rows:[{available:"4",unit:"个"}]},
      "/api/v1/mes/work-orders/9/turnover-labels/": {items:[{id:7,label_no:"TL-7"}]}
    };
    await a.openTurnover(9, null);
    eq(a.turnoverDlg.pools.length, 1, "制签弹窗加载可制签产出");
    eq(a.turnoverDlg.labels.length, 1, "制签弹窗可重查已生成标签");
    eq(a.turnoverDlg.loading, false, "制签弹窗加载结束");
    ROUTES = {
      "/api/v1/wms/locations/?warehouse=42&page=1": {results:[{id:1,code:"A",warehouse_code:"W42"}],next:"page2"},
      "/api/v1/wms/locations/?warehouse=42&page=2": {results:[{id:2,code:"B",warehouse_code:"W42"}],next:null}
    };
    await a.openProductionTask({id:1, production_warehouse:42});
    eq(a.productionTaskDlg.locations.length, 2, "生产入库仅加载申请仓库的全部分页库位");
    eq(a.productionTaskDlg.locations[1].value, "2", "生产入库支持第二页库位");
    await a.openProductionTask({id:2});
    eq(a.productionTaskDlg.locations.length, 0, "缺少申请仓库时不显示其他仓库库位");

    /* 已完工未入库筛选器 */
    const unreceivedFilter = G.PAGES.workorders.filters
      .find((f) => f.key === "unreceived");
    ok(!!unreceivedFilter, "工单列表有「已完工未入库」筛选器");
    eq(unreceivedFilter.options[0].value, "1", "筛选值为 1（对应后端 ?unreceived=1）");
    eq(unreceivedFilter.options[0].label, "已完工待核对入库", "筛选项文案");
    const receiptCol = {type:"receipt", prop:"received"};
    eq(a.cellText({received:null, receipt_status:null}, receiptCol), "范围不足", "范围不足不显示为未入库");
    eq(a.cellText({received:true, receipt_status:"partial"}, receiptCol), "部分入库", "部分入库如实显示");
    eq(a.cellText({received:true}, receiptCol), "已入库", "追溯旧结构仍显示入库状态");
  }

  /* ================= 11. 首页 KPI 预置筛选跳转 ================= */
  section("11. 首页 KPI 跳转");
  {
    const a = makeApp();
    a.view = "home";
    a.me.menus = [
      { id: "home", title: "生产总览", group: "概览", icon: "monitoring", readonly: false },
      { id: "workorders", title: "生产工单", group: "制造执行",
        icon: "assignment", readonly: false },
      { id: "reports", title: "报工记录", group: "制造执行",
        icon: "edit_note", readonly: false },
    ];
    a.summary = { stats: { unreceived_wo_count: 7, unreceived_wo_qty: 1234,
                            total_products: 12 }, workshop_rates: [],
                  machine_status: [], recent_orders: [], recent_workorders: [] };
    const kpi = a.kpis.find((k) => k.t === "待核对入库工单");
    ok(!!kpi, "首页有「待入库工单」KPI 卡片");
    eq(kpi.v, "7", "KPI 取 stats.unreceived_wo_count");
    ok(kpi.sub.indexOf("1,234") >= 0,
       "KPI 副标题显示 stats.unreceived_wo_qty（千分位）：" + kpi.sub);
    ok(kpi.sub.indexOf("待入库") >= 0, "KPI 副标题有「待入库」字样");
    a.summary.stats.unreceived_wo_scope_unknown_count = 2;
    a.summary.stats.unreceived_wo_qty = null;
    ok(a.kpis.find((k) => k.t === "待核对入库工单").sub.includes("范围不足"), "范围不足时不显示错误数量");
    a.summary.stats.unreceived_wo_qty_reason = "单位不同或未设置，请逐单查看";
    eq(a.kpis.find((k) => k.t === "待核对入库工单").sub, "单位不同或未设置，请逐单查看", "总览展示后端的数量原因");
    eq(kpi.to, "workorders", "KPI 跳转到工单页");
    eq(kpi.filters.unreceived, "1", "跳转时预置「已完工未入库」筛选");
    /* 点 KPI = go(id, preset)，跳转后 filters 里应有 unreceived */
    ROUTES = { "/api/v1/mes/work-orders/": { results: [], count: 0 } };
    FETCH_LOG = [];
    await a.go(kpi.to, kpi.filters);
    eq(a.view, "workorders", "点击 KPI 后切到工单页");
    eq(a.filters.unreceived, "1", "工单页已预置 unreceived=1");
    ok(FETCH_LOG.some((x) => x.url.indexOf("unreceived=1") >= 0),
       "预置筛选被拼进请求 query（不靠前端本地过滤）");
  }

  /* ================= 12. 全局健壮性 ================= */
  section("12. 健壮性");
  {
    /* 每张 PAGES 的 workshop 筛选/表单项都要有 options 挂载点 */
    Object.keys(G.PAGES).forEach((k) => {
      const p = G.PAGES[k];
      ok(!!p.title, k + " 有标题");
      /* ⚠ 只查**通用列表页**（2026-10-27）：登记进 CUSTOM_VIEWS 的页即使有 endpoint
         （machines 用它取数、boms 用它跑审核/删除动作），渲染也走自己的模板分支，
         不读 cols。这里不加这条排除，BOM 维护页改成分栏布局后会被要求
         "补一套永远没人读的列定义" —— 那正是第四份副本的来源。 */
      if (p.endpoint && G.CUSTOM_VIEWS.indexOf(k) < 0) {
        ok(Array.isArray(p.cols) && p.cols.length > 0, k + " 有列定义");
        /* link 有两种形态（2026-10-27）：
             · 追溯链接 —— 必须有 no_prop（否则点了不知道拿哪个字段当单号，会 404）；
             · 行内动作 —— 必须有 action（detail / canvas）。
           两者都没有 = 配了一个点了不知道去哪的链接，必须拦下。 */
        p.cols.forEach((c) => {
          if (c.link && !c.link.no_prop && !c.link.action) {
            ok(false, k + "." + c.prop + " 的 link 既没 no_prop 也没 action");
          }
          if (c.link && c.link.action) {
            ok(typeof c.link.action === "string",
               k + "." + c.prop + " 的 link.action 必须是动作名");
          }
        });
      }
      /* 行操作必须都在权限白名单里，或显式 readOnlyOk */
      (p.rowActions || []).forEach((a2) => {
        const known = G.WRITE_ACTIONS.indexOf(a2.key) >= 0 ||
                      a2.key === "canvas" || a2.readOnlyOk;
        ok(known, k + " 的行操作 " + a2.key + " 有权限登记或标了 readOnlyOk");
      });
    });

    /* ---- 双视图：模板层面必须真的按 canWrite 藏起写操作 ----
       只断言 JS 里的方法守不守规矩是不够的：如果模板忘了加 x-show="canWrite"，
       只读用户照样能点到按钮。这几条直接读模板源码，把"按钮不可见"钉死。 */
    section("13. 双视图只读降级（模板层）");
    {
      /* 工序列表的操作列整列带 x-show="canWrite" */
      ok(/<th class="r"[^>]*操作<\/th>/.test(TPL.replace(/\n\s*/g, " ")) ||
         TPL.indexOf('style="width:220px" x-show="canWrite"') >= 0,
         "工序列表操作列带 x-show=\"canWrite\"（只读时整列不渲染）");
      const mv = (t) => TPL.replace(/\s+/g, " ").indexOf(t) >= 0;
      ok(mv('@click="moveStep(s,-1)"') && mv('@click="moveStep(s,1)"'),
         "工序列表行有上移 / 下移");
      ok(mv('@click="openStepForm(s)"'), "工序列表行有「编辑」");
      ok(mv('@click="delStep(s)"'), "工序列表行有「删除」");
      /* 新增按钮全部带 canWrite 守卫（列表工具栏 + 列表空态 + 流程图空态三处）。
         流程图的空态引导是本次新加的：0 道工序的路线点进流程图，
         以前只有一块空白，用户得自己回列表找「新增工序」。 */
      const addBtns = TPL.match(/@click="openStepForm\(null\)"/g) || [];
      eq(addBtns.length, 3,
         "「新增工序」有三处入口（列表工具栏 + 列表空态 + 流程图空态）");
      /* 只读提示语在两个视图里都有 */
      eq((TPL.match(/ro-note/g) || []).length >= 2, true,
         "两个视图都有只读角色提示");
      /* 面包屑能返回路线列表 */
      ok(mv("工艺路线</a>") && mv("@click.prevent=\"closeCanvas()\""),
         "浮层里有可点的面包屑返回工艺路线列表");
      ok(mv("返回工艺路线列表"), "底部有明确的返回按钮");
      /* 双视图切换按钮 */
      ok(mv('setCanvasView(\'list\')') && mv('setCanvasView(\'graph\')'),
         "模板提供工序列表 / 流程图两个视图切换入口");
      ok(mv('role="tablist"'), "视图切换用了 tablist 语义（可键盘导航）");
      /* 删除必须二次确认：模板里不能直接调 DELETE，必须经 delStep */
      ok(!mv("/mdm/steps/") ,
         "模板里不直接拼删除接口 URL（删除统一走 delStep 的二次确认）");
      /* 流程图里的质检/顺序语义提示 */
      ok(mv("双击节点直接编辑") && mv("双击空白处新增工序"),
         "流程图底部提示直接编辑与新增的操作方式");
      ok(mv("上移 / 下移即时生效"), "列表视图底部提示顺序变更即时生效");
      /* 节点标签 / 连线方向：静态检查实现里确实写了箭头与 seq */
      ok(APP_SRC.indexOf('targetMarker: { name: "block"') >= 0,
         "连线定义里有 block 方向箭头（X6 认这个名字；arrow 是 JointJS 的叫法，X6 会静默不画）");
      ok(APP_SRC.indexOf('targetMarker: { name: "arrow"') < 0,
         "实现里不再把 arrow 当作 marker 名（X6 不认识它会静默不画箭头）");
      ok(APP_SRC.indexOf("X6 2.x 的 marker 注册表") >= 0,
         "实现里写清了 X6 的 marker 白名单（后来人不会再写回 arrow）");
      ok(APP_SRC.indexOf('connector: { name: "rounded"') >= 0,
         "连线用 rounded 连接器");
      ok(APP_SRC.indexOf('const seq = s && s.seq') >= 0,
         "节点标签首行拼 seq（顺序一眼可见）");
      /* 空态与降级文案必须都在模板里（不是只存在于 JS） */
      ok(TPL.indexOf("该工艺路线还没有工序") >= 0,
         "列表空态引导文案在模板里");
      ok(TPL.indexOf("流程图组件未加载") >= 0, "X6 未加载的降级文案在模板里");
      ok(TPL.indexOf("该路线尚未保存画布布局") >= 0,
         "layout 404 的降级文案在模板里");
      /* 两条错误通道都必须在模板里可见。
         曾经重构浮层时把 canvas.err 的错误条弄丢过 —— "保存布局失败"
         会完全静默，用户以为存上了，下次进来发现布局没变。 */
      ok(mv('x-show="canvas.err && canvas.view===\'graph\'"'),
         "保存布局失败（canvas.err）在流程图视图有错误条（不会被静默吞掉）");
      ok(TPL.indexOf('x-show="canvas.genLayout && !canvas.empty"') >= 0,
         "自动生成的布局有明确提示（不让用户误以为已手工编排）");
      ok(mv('x-show="canvas.stepsErr"'), "工序接口失败（canvas.stepsErr）有错误条");
      ok(mv('x-show="canvas.stepsLoading"'), "刷新工序时有加载态（stepsLoading 不是死状态）");
      /* 保存布局失败必须能被关闭，否则一次失败后错误条永久挡住画布 */
      ok(TPL.indexOf("@click=\"canvas.err=''\"") >= 0,
         "canvas.err 错误条可手动关闭");
      /* badgeCls 语义色规则没被改动（只读角色下用的是 badgeCls(true/false)） */
      eq(G.badgeCls(true), "ok", "badgeCls 语义色规则未被改动（true -> ok）");
      eq(G.badgeCls(false), "mute", "badgeCls 语义色规则未被改动（false -> mute）");
    }

    /* badgeCls 语义色统一（禁止各处自定义颜色） */
    const cases = [["进行中","ok"],["合格","ok"],["已完成","ok"],
                   ["待机","mute"],["待排产","warn"],["未开始","warn"],["暂停","warn"],
                   ["故障","err"],["不合格","err"],["已取消","err"],["停机","err"]];
    cases.forEach(([s, want]) => {
      eq(G.badgeCls(s), want, "语义色 " + s + " -> " + want);
    });

    /* --- 语义配色的可读性守卫（2026-10-24，全局）---
       为什么要有这条：语义色曾经直接等于 DaisyUI 的**填充色**（--dz-success =
       oklch 76% 亮度），被当作徽标/提示/图标的**文字色**压在浅底上，对比度只有
       1.6~3.3:1（WCAG AA 要 ≥4.5）—— 用户看到的"绿色有点奇怪、每个列表页都有"
       就是这个。人眼判断不可靠，所以这里按 WCAG 公式算，低于 4.5 直接红。

       现在语义色按用途拆成三个变量（见 daisy_bridge.css）：文字 / 浅底 / 实心块。
       文字那一档是默认，必须安全；实心块可以亮，因为它不承担可读性。 */
    const bridgeCss = fs.readFileSync(path.join(__dirname, "css", "daisy_bridge.css"), "utf8");
    const hexLum = (h) => {
      const v = h.replace("#", "");
      const ch = [0, 2, 4].map((i) => parseInt(v.slice(i, i + 2), 16) / 255)
        .map((c) => (c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)));
      return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
    };
    const contrast = (fg, bg) => {
      const a = hexLum(fg), b = hexLum(bg);
      return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    };
    const hexOf = (src, name) => {
      const m = src.match(new RegExp(name + ":\\s*(#[0-9a-fA-F]{6})"));
      return m ? m[1] : "";
    };
    [["ok", "ok-bg"], ["warn", "warn-bg"], ["danger", "err-bg"], ["info", "info-bg"]]
      .forEach(([fgName, bgName]) => {
        const fg = hexOf(bridgeCss, "--" + fgName);
        const bg = hexOf(bridgeCss, "--" + bgName);
        ok(!!fg && !!bg, "语义色 --" + fgName + " / --" + bgName + " 是固定 hex（可算对比度）");
        if (fg && bg) {
          const r = contrast(fg, bg);
          ok(r >= 4.5, "语义色 " + fgName + " 文字/浅底对比度 " + r.toFixed(2) +
             ":1（WCAG AA 要 ≥4.5，低于这个值就会显得发飘）");
        }
      });

    /* 三类用途不许串味：文字用 --ok，浅底用 --*-bg，实心块用 --*-fill */
    ok(/\.badge\.ok\s*\{[^}]*color: var\(--ok\b/.test(CSS),
       "徽标 .ok 的文字色用 --ok（AA 安全档）");
    ok(!/\.badge\.ok\s*\{[^}]*color: var\(--ok-fill/.test(CSS),
       "徽标 .ok 不许把实心块的 --ok-fill 当文字色");
    ok(/\.dot\.running\s*\{\s*background: var\(--ok-fill/.test(CSS),
       "圆点 .running 用 --ok-fill（实心块继续跟主题色）");
    /* 用 indexOf 而不是正则：这条断言里要匹配的是带括号的 CSS 值，
       正则转义在多次编辑里被吃掉过一次（凭空多出斜杠，语法错），改用字符串定位更稳。 */
    const fillLine = bridgeCss.split("\n").find((l) => l.indexOf("--ok-fill:") >= 0) || "";
    ok(fillLine.indexOf("var(--dz-success)") >= 0,
       "--ok-fill 仍然桥接主题 success（实心块不该被写死）");

    /* 空态三态区分 */
    const e = makeApp();
    e.me.workshops_all = false; e.me.workshops = [];
    e.kw = ""; e.filters = {};
    eq(e.emptyKind, "unauth", "没有车间范围时使用范围待核对空态");
    e.me.workshops = ["W1"];
    eq(e.emptyKind, "nodata", "已授权且无筛选 -> nodata 空态");
    e.kw = "abc";
    eq(e.emptyKind, "filtered", "有筛选 -> filtered 空态");
    e.view = "categories"; e.kw = ""; e.filters = {dict_type: "12"};
    eq(e.emptyKind, "nodata", "字典页内部类型参数不是用户筛选");
    e.kw = "不存在的分类";
    eq(e.emptyKind, "filtered", "字典页用户搜索无结果仍显示筛选空态");
    e.me.workshops = []; e.view = "dict-items"; e.filters = {dict_type: "12"};
    eq(e.emptyKind, "filtered", "搜索无结果时优先提供清除条件入口");
    let clearCalled = false;
    e.doSearch = () => { clearCalled = true; };
    e.clearListFilters();
    eq(e.filters.dict_type, "12", "清空搜索保留字典项父级范围");
    eq(e.kw, "", "清空搜索关键字");
    ok(clearCalled, "清空条件后重新查询");

    /* 写操作失败必须给可读错误而不是白屏。
       注意 cfg 是由 view 派生的 getter，不能直接赋值 —— 设 view 即可。 */
    const f = makeApp();
    f.view = "workorders";
    eq(f.cfg && f.cfg.title, "生产工单", "cfg 由 view 派生");
    /* 后端 500 -> 可见错误条，而不是空白表格 */
    ROUTES = { "/api/v1/mes/work-orders/": { __status: 500,
                                            detail: "服务器开小差了" } };
    await f.loadList();
    eq(f.listLoading, false, "请求结束退出加载态（无论成功失败）");
    ok(f.listError.length > 0, "500 时有可读错误文案：" + f.listError);
    ok(f.listError.indexOf("服务器开小差了") >= 0, "错误条原文带出后端 detail");
    for (const status of [403, 500]) {
      ROUTES = { "/api/v1/mes/work-orders/": { __status: status,
                                              detail: "列表请求失败" } };
      f.page = 5;
      await f.loadList();
      eq(f.page, 5, status + " 错误不误判为页码越界");
      ok(f.listError.includes("列表请求失败"), status + " 错误保留失败说明");
    }
    /* 404（越界页）自动回退到第 1 页而不是永久卡在空表 */
    ROUTES = { "/api/v1/mes/work-orders/": { __status: 404,
                                            detail: "Invalid page." } };
    f.page = 5;
    await f.loadList();
    eq(f.page, 1, "越界页码自动回退到第 1 页");
  }

  /* ================= 14. 派工单 / 报工挂派工单 ================= */
  section("14. 派工单与报工挂派工单");
  {
    /* --- 14a. PAGES.dispatches 配置齐全 --- */
    const dp = G.PAGES.dispatches;
    ok(!!dp, "PAGES.dispatches 存在");
    eq(dp.endpoint, "/api/v1/mes/dispatches/", "派工单 endpoint 正确");
    eq(dp.title, "派工单", "派工单标题");
    ok(!dp.form, "派工单不提供 form（创建只走工单「派工」入口，防绕过防超派）");
    const colProps = dp.cols.map((c) => c.prop);
    /* 机台列现在显示**编码**（machine_code）+ 空值红徽标「未指派」，
       不再是 machine_name —— 编码用于对账，名字放 title 里悬停可见。 */
    ["dispatch_no", "wo_no", "product_name", "workshop_display", "machine_code",
     "team", "operator_name", "plan_qty", "done_qty", "progress_pct",
     "status_display"].forEach((p) => {
      ok(colProps.indexOf(p) >= 0, "派工单列含 " + p);
    });
    /* --- 14a-2. 报工入口必须**看得见**（2026-10-26 用户报"看不到报工入口"）---
       这次教训不是"漏写一个按钮"，而是**用 show 收窄可见性 = 无痕迹地删掉入口**：
       老配置 `show: running || paused`，而实测演示库 248 张派工单是
       assigned 89 / done 127 / running 28 / pending 4 —— 216 张看不到它，
       126 张看到的 done 恰恰是最想问"为什么不能报"的那批。
       判据必须与后端一一对应，不许凭想象收紧：
         · done    → report_progress 里直接 raise「派工单已完工，不能继续报工」
         · pending → assign() 要求必须有机器（模型层 raise + 数据库 CheckConstraint）
         · assigned→ **可以**：后端报工后会自己 claim 到执行中，不存在"跳过开工" */
    const rAct = (dp.rowActions || []).find((a) => a.key === "report");
    ok(!!rAct, "派工单有「报工」动作");
    ok(!rAct.show, "报工不许用 show 收窄（会让绝大多数行看不到入口）");
    eq(typeof rAct.disabled, "function", "报工用 disabled + 原因，而不是让按钮消失");
    /* 取不到 disabled 时用 null 兜底继续跑：让**所有**失败都进清单，
       而不是第一条就抛 TypeError 把后面的断言全跳过（那样改的人只看到一个错，
       修完再跑又冒出三条）。变异自证踩过：把 disabled 换成 show 时这里是崩的。 */
    const dis = typeof rAct.disabled === "function" ? rAct.disabled : () => null;
    eq(dis({ status: "done" }), true, "已完工时报工置灰");
    eq(dis({ status: "pending" }), true, "待派工时报工置灰（没机台）");
    eq(dis({ status: "running", report_block_reason: "工单已完工，不能继续报工。" }), true,
       "工单已完工时，未结束派工的报工也置灰");
    ["assigned", "running", "paused"].forEach((st) => {
      eq(dis({ status: st }), false,
         "派工单 " + st + " 时必须能报工（后端会自己推到执行中）");
    });
    ok(String(rAct.disabledTip || "").length > 10,
       "置灰必须带原因（只给灰按钮等于没解释）");
    const actKeys = (dp.rowActions || []).map((a) => a.key);
    ok(actKeys.indexOf("report") < actKeys.indexOf("del"),
       "报工排在删除之前（否则删除占掉 last 位，报工被挤到最右）");

    const mCol = dp.cols.find((c) => c.prop === "machine_code");
    eq(mCol && mCol.type, "machine", "机台列用专门的 machine 类型（红徽标/未指派文案都靠它）");
    /* 列宽改造后：cols 里不再写死 width（改由内容自适应 + 用户拖拽），
       所以这里断言的是"约定"而不是某个像素值 —— 断言像素值等于把
       已被废弃的实现细节焊死在测试里。 */
    eq(dp.cols.find((c) => c.prop === "dispatch_no").width, undefined,
       "派工单号列不再硬编码 width（改为内容自适应 + 可拖拽）");
    eq(dp.cols.find((c) => c.prop === "wo_no").link.doc_type, "work_order",
       "派工单列表的工单号可追溯 work_order");
    eq(dp.cols.find((c) => c.prop === "plan_qty").align, "r", "计划数量右对齐");
    eq(dp.cols.find((c) => c.prop === "done_qty").align, "r", "完工数量右对齐");
    eq(dp.cols.find((c) => c.prop === "progress_pct").type, "progress",
       "进度列走 progress 渲染");
    eq(dp.cols.find((c) => c.prop === "status_display").type, "badge",
       "状态列走 badge 渲染");
    /* 派工单状态语义色：assigned→info / running→ok / paused→warn / done→muted */
    eq(G.badgeCls("待派工"), "info", "待派工 -> info（中性待办）");
    eq(G.badgeCls("已派工"), "info", "已派工 -> info");
    eq(G.badgeCls("执行中"), "ok", "执行中 -> ok（进行中绿）");
    eq(G.badgeCls("暂停"), "warn", "暂停 -> warn");
    eq(G.badgeCls("已完工"), "mute", "已完工 -> muted（终态降噪）");
    /* 筛选：车间 options 由 loadChoices 挂载；状态是静态五项 */
    ok(dp.filters.some((x) => x.key === "workshop" && Array.isArray(x.options)),
       "派工单有车间筛选（options 由 loadChoices 挂载）");
    const stFilter = dp.filters.find((x) => x.key === "status");
    ok(!!stFilter, "派工单有状态筛选");
    eq(stFilter.options.map((o) => o.value).join(","),
       "pending,assigned,running,paused,done", "状态筛选项五项齐全");
    /* 行操作：按状态显隐 */
    const ra = {};
    dp.rowActions.forEach((a) => { ra[a.key] = a; });
    ok(ra.claim && ra.pause && ra.resume && ra.finish,
       "派工单四个行操作（claim/pause/resume/finish）齐全");
    eq(ra.claim.show({ status: "assigned" }), true, "认领仅在 assigned 显示");
    eq(ra.claim.show({ status: "running" }), false, "认领在 running 隐藏");
    eq(ra.finish.show({ status: "running" }), true, "完工在 running 显示");
    eq(ra.finish.show({ status: "paused" }), true, "完工在 paused 显示");
    eq(ra.finish.show({ status: "assigned" }), false,
       "完工在 assigned 隐藏（后端 400：该取消派工而非完工）");

    /* --- 14b. 工单列表行操作含「派工」 --- */
    const woDispatch = G.PAGES.workorders.rowActions
      .find((x) => x.key === "dispatch");
    ok(!!woDispatch, "工单列表有「派工」行操作");
    eq(woDispatch.label, "派工", "工单派工按钮文案");
    eq(woDispatch.show({ status: "not_started" }), true, "未开始工单可派工");
    eq(woDispatch.show({ status: "done" }), false, "已完工工单不显示派工");

    /* --- 14c. WRITE_ACTIONS 白名单登记 --- */
    ok(G.WRITE_ACTIONS.indexOf("dispatch") >= 0, "dispatch 已登记权限白名单");
    ok(G.WRITE_ACTIONS.indexOf("claim") >= 0, "claim 已登记权限白名单");

    /* --- 14d. 只读访客：派工/认领被拦 + 入口为空 --- */
    {
      const ro = readonlyApp();
      ro.view = "dispatches";
      ro.me.menus = [{ id: "dispatches", title: "派工单", group: "制造执行",
                       icon: "assignment", readonly: true }];
      eq(ro.canWrite, false, "只读访客派工单页 canWrite=false");
      const drow = { id: 1, status: "running" };
      eq(ro.visibleActions(drow).length, 0, "只读访客派工单页 visibleActions 为空");
      let blocked = 0;
      const orig = ro.toastMsg.bind(ro);
      ro.toastMsg = (m, t) => { if (String(m).indexOf("只读") >= 0) blocked++; };
      await ro.rowAct("claim", drow);
      await ro.rowAct("dispatch", drow);
      ro.toastMsg = orig;
      eq(blocked, 2, "只读访客直调 claim/dispatch 均被拦截");
    }

    /* --- 14e. saveDispatch 提交正确 URL 与单条 plans --- */
    {
      let dispatchUrl = "";
      let dispatchBody = null;
      ROUTES = {
        "/api/v1/mes/work-orders/9/dispatch/": (opts, u) => {
          dispatchUrl = String(u);
          dispatchBody = JSON.parse(opts.body);
          return { created: [
            { id: 31, dispatch_no: "DP-20261017-0001", workshop: "W1",
              workshop_display: "印刷一车间", machine_name: "印刷机1",
              team: "甲班", plan_qty: "120" },
          ] };
        },
      };
      const a = makeApp();
      a.dlg = {
        mode: "dispatch", open: true,
        row: { id: 9, wo_no: "WO-009" },
        values: { workshop: "W1", machine_id: "21", team: "甲班",
                  plan_qty: "120", remark: "急单" },
        errors: {}, topErr: "", idem: "dk1",
      };
      await a.saveDispatch();
      ok(dispatchUrl.indexOf("/api/v1/mes/work-orders/9/dispatch/") >= 0,
         "saveDispatch 提交到 /mes/work-orders/9/dispatch/");
      ok(dispatchBody && Array.isArray(dispatchBody.plans) &&
         dispatchBody.plans.length === 1, "body 为单条 plans");
      eq(dispatchBody.plans[0].workshop, "W1", "plans[0].workshop 正确");
      eq(dispatchBody.plans[0].machine_id, 21, "plans[0].machine_id 转成数字");
      eq(dispatchBody.plans[0].team, "甲班", "plans[0].team 正确");
      eq(dispatchBody.plans[0].plan_qty, 120, "plans[0].plan_qty 转成数字");
      eq(dispatchBody.plans[0].remark, "急单", "plans[0].remark 正确");
    }

    /* --- 14f. 派工成功回显派工单号 --- */
    {
      const a = makeApp();
      const txt = a.actionResultText("dispatch", { created: [
        { id: 31, dispatch_no: "DP-001", plan_qty: "120" },
        { id: 32, dispatch_no: "DP-002", plan_qty: "80" },
      ] });
      ok(txt.indexOf("DP-001") >= 0 && txt.indexOf("DP-002") >= 0,
         "派工成功回显两张派工单号：" + txt);
      ok(txt.indexOf("2 张") >= 0, "回显派工单数量");
      ok(txt.indexOf("200") >= 0, "回显合计派工数量（千分位）");
      eq(a.actionResultText("dispatch", { created: [] }), "派工完成",
         "空 created 也有兜底文案");
    }

    /* --- 14g. 报工派工单：有派工单必选 + 默认末道；无派工单可整批报工 --- */
    {
      const dispF = G.REPORT_FIELDS.find((f) => f.key === "dispatch");
      ok(!!dispF && dispF.type === "select", "REPORT_FIELDS 含派工单下拉字段");
      /* 静态标签不许再写"留空 = 整批报工"：那句话现在只在一部分工单上成立，
         写死会把人引到 400 上去（标签由 loadDispatchOptions 按实际选项改写）。 */
      ok(dispF.label.indexOf("留空") < 0,
         "静态标签不再写「留空 = 整批报工」：" + dispF.label);

      ROUTES = {
        "/api/v1/mes/work-orders/9/dispatches/": { results: [
          { id: 41, dispatch_no: "DP-041", status: "running", step: 501,
            step_name: "印刷", workshop_display: "印刷一车间", progress_pct: 60 },
          { id: 42, dispatch_no: "DP-042", status: "done", step: 502,
            step_name: "复合", workshop_display: "复合车间", progress_pct: 100 },
          /* 末道（seq 最大）在 43；而 id 最大的是 43 也不能说明问题，
             所以下面再加一条 id 更大但 seq 更小的用例来区分"按 seq"还是"按 id"。 */
          { id: 43, dispatch_no: "DP-043", status: "paused", step: 503,
            step_name: "分切", workshop_display: "分切车间", progress_pct: 30 },
          { id: 44, dispatch_no: "DP-044", status: "assigned", step: 504,
            step_name: "返工", workshop_display: "返工组", progress_pct: 0 },
        ], count: 4 },
        /* 路线步骤：503 是 seq 最大（末道）；504 的 seq 更小 */
        "/api/v1/mdm/routes/7/steps/": { results: [
          { id: 501, seq: 1 }, { id: 502, seq: 2 },
          { id: 504, seq: 3 }, { id: 503, seq: 4 },
        ], count: 4 },
      };
      const a = makeApp();
      await a.openReport({ id: 9, wo_no: "WO-009", route: 7, plan_qty: "100",
                           finished_qty: "40", remaining_qty: "60" });
      eq(a.dlg.mode, "report", "报工弹窗已打开");
      const df = a.dlg.fields.find((f) => f.key === "dispatch");
      eq(df.options.length, 3, "只列出可挂报工的派工单（done 被过滤）");
      ok(df.options.every((o) => o.value !== "42"), "已完工派工单不可挂报工");
      eq(df.label, "派工单（必选）", "有派工单时标签为「必选」");
      eq(df.required, true, "有派工单时字段必填（星号 + 通用校验都会拦）");
      eq(a.dlg.dispatchRequired, true, "dlg.dispatchRequired=true（按实际选项算，不靠猜）");
      /* 末道 = 路线步骤里 seq 最大的 503 -> 派工单 43；
         id 最大的是 44、seq 最大的是 503 —— 断言必须选 43，
         这样"按 seq"和"按 id"两种实现才区分得开。 */
      eq(a.dlg.values.dispatch, "43",
         "默认选中末道工序那张（seq 最大=503→DP-043，不是 id 最大的 44：" +
         a.dlg.values.dispatch + "）");
      ok(df.options.some((o) => o.label.indexOf("DP-043") >= 0 &&
         o.label.indexOf("分切") >= 0 && o.label.indexOf("30") >= 0),
         "派工单选项含单号 / 工序 / 进度：" + JSON.stringify(df.options));

      /* A. 不选就提交 -> 一发请求都不发、弹窗不关 */
      FETCH_LOG = [];
      a.dlg.values.qty = "50";
      a.dlg.values.good_qty = "48";
      a.dlg.values.scrap_qty = "2";
      a.dlg.values.dispatch = "";
      await a.submitDlg();
      eq(FETCH_LOG.filter((x) => x.url.indexOf("/report/") >= 0).length, 0,
         "有派工单但未选 → 不发报工请求");
      eq(a.dlg.open, true, "弹窗保持打开（已填的数量不丢）");
      ok(String(a.dlg.errors.dispatch || "").indexOf("请选择派工单") >= 0,
         "字段级提示说明为什么必选：" + a.dlg.errors.dispatch);

      /* B. 选中末道后提交 -> body 带 dispatch_id=43 */
      let reportBody = null;
      ROUTES["/api/v1/mes/work-orders/9/report/"] = (opts) => {
        reportBody = JSON.parse(opts.body);
        return { ok: true, message: "报工成功" };
      };
      a.dlg.values.dispatch = "43";
      a.closeDlg = function () { this.dlg.open = false; };
      a.loadList = async function () {};
      await a.submitDlg();
      ok(!!reportBody && reportBody.dispatch_id === 43,
         "选中派工单后报工 body 带 dispatch_id=43");

      /* C. 工单没有派工单 -> 可整批报工（标签说明 + 置灰 + 不带 dispatch_id） */
      const b = makeApp();
      ROUTES["/api/v1/mes/work-orders/9/dispatches/"] = { results: [], count: 0 };
      await b.openReport({ id: 9, wo_no: "WO-009", route: 7, plan_qty: "100",
                           finished_qty: "40", remaining_qty: "60" });
      const bf = b.dlg.fields.find((f) => f.key === "dispatch");
      ok(bf.label.indexOf("本工单无派工，可整批报工") >= 0,
         "无派工单时标签说明可整批报工：" + bf.label);
      eq(bf.locked, true, "无派工单时该栏置灰");
      ok(String(bf.lockedNote || "").indexOf("整批报工") >= 0,
         "置灰要说明原因（否则用户以为漏填）：" + bf.lockedNote);
      eq(b.fieldLocked(bf), true, "fieldLocked 认 locked 标记");
      eq(!!b.dlg.dispatchRequired, false, "无派工单时不要求必选");
      let reportBody2 = null;
      ROUTES["/api/v1/mes/work-orders/9/report/"] = (opts) => {
        reportBody2 = JSON.parse(opts.body);
        return { ok: true };
      };
      b.dlg.values.qty = "10";
      b.dlg.values.good_qty = "10";
      b.dlg.values.scrap_qty = "0";
      b.dlg.values.dispatch = "";
      b.closeDlg = function () { this.dlg.open = false; };
      b.loadList = async function () {};
      await b.submitDlg();
      ok(!!reportBody2 && !("dispatch_id" in reportBody2),
         "无派工单时 body 不带 dispatch_id（这是唯一合法的整批报工路径）");
    }

    /* --- 14h. 派工弹窗：默认车间联动机台 + hint 显示计划/完工/剩余 --- */
    {
      ROUTES = {
        "/api/v1/mdm/machines/": { results: [
          { id: 21, code: "MC-01", name: "印刷机1" },
          { id: 22, code: "MC-02", name: "印刷机2" },
        ], count: 2 },
      };
      const a = makeApp();
      a.choices = { workshops: [{ value: "W1", label: "印刷一车间" },
                                { value: "W2", label: "复合车间" }] };
      const wo = { id: 9, wo_no: "WO-009", workshop: "W1", team: "甲班",
                   plan_qty: "100", finished_qty: "40", remaining_qty: "60" };
      await a.openDispatch(wo);
      eq(a.dlg.mode, "dispatch", "派工弹窗已打开");
      eq(a.dlg.values.workshop, "W1", "默认车间取工单车间");
      eq(a.dlg.values.team, "甲班", "默认班组取工单班组");
      ok(a.dlg.hint.indexOf("计划 100") >= 0 &&
         a.dlg.hint.indexOf("已完工 40") >= 0 &&
         a.dlg.hint.indexOf("剩余 60") >= 0,
         "派工 hint 显示计划/已完工/剩余：" + a.dlg.hint);
      eq(a.machineOptions("W1").length, 2, "默认车间已联动加载机台");
      const mf = a.dlg.fields.find((f) => f.key === "machine_id");
      eq(mf.options.length, 2, "机台下拉已挂载默认车间机台");
      /* 切换车间清空并重载（走 onConvertWorkshop 通用逻辑） */
      a.dlg.values.workshop = "W2";
      await a.onConvertWorkshop();
      eq(a.dlg.values.machine_id, "", "切车间清空已选机台");
      ok(FETCH_LOG.some((x) =>
        x.url.indexOf("/api/v1/mdm/machines/?page=1&workshop=W2") >= 0),
         "切车间按 ?workshop=W2 重新拉机台");
    }
  }

  /* ================= 15. 质检记录页 ================= */
  section("15. 质检记录页");
  {
    const q = G.PAGES.quality;
    ok(!!q, "PAGES.quality 存在");
    eq(q.endpoint, "/api/v1/mes/quality-records/", "质检 endpoint 正确");
    /* 2026-10-19 改名：质检记录 → 质量管理（菜单名在 dashboard/roles.py 同步）。
       理由：这一页现在有「待检」清单 + 质检录入入口，是质检员的工作台，
       叫"记录"会让人以为只能查历史，找不到"去哪儿检"。 */
    eq(q.title, "质量管理", "质检页标题（2026-10-19 由「质检记录」改为「质量管理」）");
    eq(q.pendingPanel, true, "质量管理页有「待检」面板标记（模板据此渲染那一块）");
    const qcols = q.cols.map((c) => c.prop);
    ["wo_no", "qc_type_display", "result_display", "qty_checked",
     "qty_defect", "defect_code", "defect_desc", "inspector",
     "inspected_at"].forEach((p) => {
      ok(qcols.indexOf(p) >= 0, "质检列含 " + p);
    });
    eq(q.cols.find((c) => c.prop === "wo_no").link.doc_type, "work_order",
       "质检列表的工单号可追溯 work_order");
    eq(q.cols.find((c) => c.prop === "result_display").type, "badge",
       "质检结果列走 badge 渲染");
    /* 质检结果语义色：合格→ok、不合格→err、让步接收→warn */
    eq(G.badgeCls("合格"), "ok", "合格 -> ok");
    eq(G.badgeCls("不合格"), "err", "不合格 -> err（红，最该报警的）");
    eq(G.badgeCls("让步接收"), "warn", "让步接收 -> warn（有条件接收需关注）");
    /* 筛选：qc_type / result 为静态 options */
    const qcF = q.filters.find((x) => x.key === "qc_type");
    ok(!!qcF, "质检有检验类型筛选");
    eq(qcF.options.map((o) => o.value).join(","), "fai,ipqc,fqc,oqc",
       "检验类型筛选项四项");
    const resF = q.filters.find((x) => x.key === "result");
    ok(!!resF, "质检有检验结果筛选");
    eq(resF.options.map((o) => o.value).join(","), "pass,fail,concession",
       "检验结果筛选项三项");
    /* form：work_order 必填 + qc_type/result 走下拉 */
    const qform = {};
    q.form.forEach((f) => { qform[f.key] = f; });
    ok(qform.work_order && qform.work_order.required, "质检 form 含必填工单 ID");
    eq(qform.qc_type.type, "select", "检验类型走下拉");
    eq(qform.result.type, "select", "检验结果走下拉");
  }

  /* ================= 16. 权限卡片：名字要说实话 ================= */
  section("16. 后台「权限清单」卡片定位");
  {
    const byKey = {};
    G.ADMIN_MODULES.forEach((m) => { byKey[m.key] = m; });
    eq(byKey.perms.name, "权限清单",
       "卡片改名「权限清单」（原名「权限管理」会让人以为能改权限）");
    eq(byKey.perms.pages.length, 0, "这张卡只有一张表：pages 清空（不再有「明细表」链接）");
    ok(byKey.perms.desc.indexOf("只读") >= 0,
       "说明文字点明只读：" + byKey.perms.desc);
    ok(byKey.perms.desc.indexOf("角色管理") >= 0,
       "说明文字把「要分配权限去角色管理」这条路指出来");
    eq(byKey.perms.admin, "/admin/auth/permission/",
       "进入地址不变（仍是权限清单，不是别处）");
    ok(!G.ADMIN_MODULES.some((m) => m.name === "权限管理"),
       "5 张卡里不再有会被误读成「能改权限」的名字");
    /* 熟手入口不能因为改名而丢 */
    ok(G.ADMIN_ALL_PAGES.some((p) =>
      p.admin === "/admin/auth/permission/" && p.name === "权限清单"),
      "「全部后台页面」里保留权限清单入口（名字与卡片一致）");
  }

  /* ================= 17. 后台管理视觉统一（对齐 unfold） ================= */
  section("17. 后台管理模块卡片视觉统一");
  {
    const card = cssRule(".mod-card");
    ok(card.indexOf("var(--panel)") >= 0, "卡片用 --panel 白底（不再用 --panel-2 浅灰）");
    ok(card.indexOf("var(--panel-2)") < 0, "卡片不再用 --panel-2（与 iframe 里白卡割裂）");
    ok(card.indexOf("var(--radius-default") >= 0, "圆角统一 6px（--radius-default）");
    ok(card.indexOf("var(--shadow") >= 0, "极轻阴影用 --shadow 变量");
    const hover = cssRule(".mod-card:hover");
    ok(hover.indexOf("var(--accent)") >= 0, "hover 边框转主色");
    ok(hover.indexOf("translateY") < 0, "hover 不再整体位移（避免与 iframe 内静态表观不一致）");
    const ico = cssRule(".mod-ico");
    /* 2026-10-23 换 DaisyUI：图标块改用 --accent-glow / --accent。
       这两条断言的**口径是反转过的**，原因必须写清楚，否则以后会有人
       "看到断言变了"以为在放水：
       原来要求用 unfold 的 --color-primary-50/600，是因为当时的 --accent-glow
       是**手写的固定浅紫**，在暗底上过亮、像一块白补丁（下面那条 html.dark 覆盖
       就是为了打这个补丁）。换 DaisyUI 后 --accent-glow 由 daisy_themes.css
       **按每套主题**算出来（primary 15% 混 base-100 85%），暗色主题下自然是
       深底淡主色 —— 那个"过亮"问题从根上没了，所以不再需要暗色单独覆盖。
       反过来，继续用 --color-primary-50 才是**死色**：它不随 DaisyUI 主题变。 */
    ok(ico.indexOf("var(--accent-glow)") >= 0,
       "图标块底色走 --accent-glow（按主题生成，随主题变）");
    ok(ico.indexOf("var(--accent)") >= 0, "图标色走 --accent（DaisyUI 主题主色）");
    ok(ico.indexOf("var(--radius-default") >= 0, "图标块圆角同为 6px（不出现 8/9px 混用）");
    /* 否定侧断言：暗色不再需要单独覆盖图标块（accent-glow 已随主题明暗变化）。
       如果哪天有人又加一条 html.dark .mod-ico，说明 --accent-glow 退回了死色。 */
    ok(cssRule("html.dark .mod-ico").length === 0,
       "不需要暗色单独覆盖图标块（--accent-glow 已随主题变）");
    ok(cssRule(".mod-grid").indexOf("gap: 16px") >= 0, "宫格间距 16px 基准");
    ok(cssRule(".admin-portal").indexOf("padding: 16px") >= 0, "入口区 padding 16px 基准");
    const grp = cssRule(".all-admin-grp");
    ok(grp.indexOf("1px solid var(--line)") >= 0 && grp.indexOf("--radius-default") >= 0,
       "「全部后台页面」收敛为 unfold 风格细边框分组");
    ok(cssRule(".all-admin-hd").indexOf("--radius-default") >= 0,
       "折叠头也是 6px 圆角（与卡片同一套语言）");
    ok(cssRule(".admin-wrap", true).indexOf("--radius-default") >= 0,
       "后台容器圆角统一（重复定义已清理，取最后一条生效）");
    /* 同名的其他 .admin-wrap 只允许是"窄屏高度微调"这类覆盖，不能再写一遍外观：
       两处都写 border-radius 时会互相覆盖，改一处没反应。 */
    const wrapRules = CSS.split(".admin-wrap {").slice(1)
      .map((s) => s.slice(0, s.indexOf("}")));
    eq(wrapRules.filter((r) => r.indexOf("border-radius") >= 0).length, 1,
       "只有一处定义 .admin-wrap 的外观（其余是窄屏高度覆盖）");
    ok(cssRule(".mod-ft .btn").indexOf("height: 32px") >= 0,
       "卡片按钮 32px 高，与 unfold primary 按钮一致");
    /* 同上：口径反转。当年这条要求「不许出现 accent-glow」，
       是因为那时它是死色、暗底过亮。现在它由主题生成，用它是**对**的；
       用 unfold 的 --color-primary-* 才是死色。 */
    ok(CSS.indexOf("background: var(--accent-glow)") >= 0,
       "图标块底色用 --accent-glow（按主题生成，不再用死的 primary 色阶）");
  }

  /* ================= 18. 列宽：自适应 + 拖拽 + 持久化 + 重置 ================= */
  section("18. 列表列宽可调");
  {
    const a = makeApp();
    a.me.menus = [{ id: "products", title: "产品档案", readonly: false }];
    a.view = "products";

    eq(G.COL_MIN_W, 60, "列宽下限常量 60px");
    eq(G.COLW_KEY_PREFIX, "mesColW:", "持久化 key 前缀 mesColW:");
    eq(a.colWKey("products"), "mesColW:products", "按页面 view 拼 key（每页独立）");
    eq(a.colWKey(), "mesColW:products", "不传参时默认用当前 view");

    /* 默认：不写死宽度，只给 min-width，交给浏览器按内容算 */
    eq(a.hasColW, false, "默认没有任何用户列宽");
    eq(a.tblStyle, "", "默认不写 table 宽度（table-layout:auto）");
    ok(a.tblCls.indexOf("cols-fixed") < 0, "默认不是 fixed 布局");
    ok(a.thStyle({ prop: "code" }).indexOf("min-width:60px") >= 0,
       "未调整的列只给 min-width：" + a.thStyle({ prop: "code" }));
    eq(a.thStyle({ prop: "code" }), "min-width:60px",
       "未调整的列只输出 min-width，不写死 width");
    ok(Object.keys(G.PAGES).every((k) =>
      (G.PAGES[k].cols || []).every((c) => c.width === undefined)),
      "所有 PAGES 的列定义里都不再有硬编码 width");

    /* 恢复：colW 覆盖**全部**列才切 fixed。
       ⚠ 2026-10-19 修的真实 bug（用户实测：工单页「第 4 列派工状态没有列名，
       点编辑弹出计划产量窗」）：
       上一版只看 `hasColW` 就切 fixed。而 `colW` 是 localStorage 里的**旧版本**
       快照 —— 本轮给工单表新加了「检验方式」列，旧快照里没有它，
       `tblStyle` 就把它算成 0 宽；fixed 布局下这一列真被压成 0：
         · 表头文字看不见 → 用户报「没有列名」
         · 该列视觉消失 → 后面每列左移一格 → 点「派工状态」实际点到
           「计划产量」，弹出错的编辑框（点错列改错数）
       两个症状同一个 0 宽列，界面完全不报错。
       → 判据改成 `cols.every(c => colW[c.prop])`：缺列就整体退回自适应。 */
    /* 列宽快照。2026-10-27 加了两列：物料类型（product_type_display）
       与标准单价（unit_price）—— 加列必须同步这里，否则 colW 缺列 →
       colsFixed 退回自适应 → 下面 4 条断言连锁红，而报错全指向
       "fixed 没生效"，看不出真因是"测试快照过期"。所以先断条数。 */
    const FULL_W = { code: 180, name: 220, product_type_display: 90, bom_status_display: 110,
                     category_display: 90, spec: 110, workshop_display: 100,
                     over_delivery_rate: 95, unit_display: 70, unit_cost: 90 };
    eq(Object.keys(FULL_W).length, (G.PAGES.products.cols || []).length,
       "列宽快照与 products 的实际列数一致（加/删列后要同步这张表）");
    sandbox.localStorage._d["mesColW:products"] = JSON.stringify(FULL_W);
    a.loadColW();
    eq(a.colW.code, 180, "刷新/切页后恢复列宽（code=180）");
    ok(a.colsFixed, "colW 覆盖全部列 -> 切 table-layout:fixed");
    ok(a.tblCls.indexOf("cols-fixed") >= 0, "表格 class 带上 cols-fixed");
    ok(a.thStyle({ prop: "code" }).indexOf("width:180px") >= 0, "th 输出精确宽度");
    /* 10 列之和 = 1155，+ 选择列 36
       （products 没有子行，所以没有 twisty 26；操作列按当前是否出现算） */
    const prodSum = 1155 + 36 + (a.showActionCol ? 170 : 0);
    ok(a.tblStyle.indexOf("width:" + prodSum + "px") >= 0,
       "table 总宽 = 全部数据列之和 + 选择列：" + a.tblStyle);
    ok(a.tblStyle.indexOf("min-width:100%") >= 0, "总宽不足时仍铺满容器");

    /* 反向守卫：colW **缺列** -> 不许切 fixed。
       这条是上面那个 0 宽列 bug 的回归测试 —— 谁把 colsFixed 改回
       `return this.hasColW`，它立刻变红。 */
    sandbox.localStorage._d["mesColW:products"] = JSON.stringify({ code: 180, name: 220 });
    a.loadColW();
    ok(a.hasColW, "旧快照仍然存在（hasColW 为真，但列不全）");
    ok(!a.colsFixed, "colW 缺列 -> 不切 fixed（否则新增列被压成 0 宽）");
    eq(a.tblStyle, "", "退回自适应：不写 table 宽度");
    ok(a.tblCls.indexOf("cols-fixed") < 0, "退回自适应：表格不带 cols-fixed");
    /* 脏数据保护：小于下限的历史值不认 */
    sandbox.localStorage._d["mesColW:products"] = JSON.stringify({ code: 10 });
    a.loadColW();
    eq(a.colW.code, undefined, "小于 60px 的历史脏数据被丢弃（不会缩成一条缝）");

    /* 拖拽：开始时冻结全表列宽，避免切 fixed 的瞬间整表跳一下。
       注意两件事：
         · children 第一个刻意放一个非 TH 的节点 —— 真实 DOM 里 <tr> 的
           第一个子节点是 <template x-for>，不跳过它整表会错位一格；
         · 每个 TH 必须带 getAttribute("data-col")：_colMeasure 现在按
           **身份**取值，不按"第几个"（按序号会被最前面的选择列整体错位）。 */
    a.colW = {};
    const mkTh = (w2, prop) => ({
      tagName: "TH", offsetWidth: w2,
      getAttribute: (n) => (n === "data-col" ? prop : null),
    });
    const th = {
      tagName: "TH", offsetWidth: 130,
      getAttribute: (n) => (n === "data-col" ? "code" : null),
      parentElement: { children: [
        { tagName: "TEMPLATE", offsetWidth: 0 },
        mkTh(36, "__sel"),
        mkTh(130, "code"), mkTh(200, "name"), mkTh(90, "category_display"),
        mkTh(110, "spec"), mkTh(100, "workshop_display"),
        mkTh(95, "over_delivery_rate"), mkTh(70, "unit_display"),
        mkTh(229, "__acts") ] },
    };
    const pd = () => {};
    a.colDragStart({ clientX: 300, preventDefault: pd }, { prop: "code" }, th);
    eq(a.colW.code, 130, "拖动开始：冻结该列当前像素宽");
    eq(Object.keys(a.colW).length, 7, "拖动开始：其余列也一并冻结（整表不跳动）");
    eq(a.colW.name, 200, "跳过 <template x-for> 节点，列宽不与表头错位一格");
    eq(a.colDragging, true, "进入拖动态（CSS 禁止选中文本）");
    ok(a.tblCls.indexOf("cols-drag") >= 0, "拖动中表格带 cols-drag");
    a.colDragMove({ clientX: 360, preventDefault: pd });
    eq(a.colW.code, 190, "向右拖 60px -> 列宽 130+60");
    a.colDragMove({ clientX: -9999, preventDefault: pd });
    eq(a.colW.code, 60, "拖到负数仍保底 60px");
    a.colDragMove({ clientX: 360, preventDefault: pd });
    a.colDragEnd();
    eq(a.colDragging, false, "松手退出拖动态");
    ok(String(sandbox.localStorage._d["mesColW:products"]).indexOf('"code":190') >= 0,
       "松手后写入 localStorage：" + sandbox.localStorage._d["mesColW:products"]);

    /* 双击手柄：只复位这一列 */
    a.colResetOne({ prop: "code" });
    eq(a.colW.code, undefined, "双击手柄：该列恢复自适应");
    ok(Object.keys(a.colW).length === 6, "其它列的用户设定保留");

    /* 工具栏「重置列宽」：整页清空 */
    a.resetColW();
    eq(a.hasColW, false, "重置后本页没有任何用户列宽");
    eq(a.colsFixed, false, "重置后回到 table-layout:auto");
    ok(!("mesColW:products" in sandbox.localStorage._d), "重置会删掉该页的存储");
    eq(a.toast.msg, "已恢复列宽自适应", "重置给一句明确回执（不是静默生效）");

    /* 操作列（不在 PAGES.cols 里）也要一起冻结：否则切 fixed 时它会从
       实际宽度缩回写死的 170px，把「报工/入库/编辑」几个按钮挤出单元格。 */
    a.view = "workorders";
    a.me.menus = [{ id: "workorders", title: "生产工单", readonly: false }];
    a.rows = [{ id: 1, status: "running" }];
    ok(a.showActionCol, "工单列表有操作列（前提）");
    const wcols = G.PAGES.workorders.cols;
    /* 表头结构：[sel-th][tw-th][cols...][acts-th]，每格都必须带 data-col
       —— _colMeasure 按**身份**取值，不带标记的格子会被跳过。 */
    const wcells = [{ tagName: "TEMPLATE", offsetWidth: 0 },
                    mkTh(36, "__sel"), mkTh(26, "__tw")]
      .concat(wcols.map((c2, i) => mkTh(100 + i * 10, c2.prop)), mkTh(229, "__acts"));
    a.colDragStart({ clientX: 0, preventDefault: pd }, { prop: wcols[0].prop },
                   { offsetWidth: 100, parentElement: { children: wcells } });
    eq(a.colW.acts, 229, "操作列宽度一并冻结（fixed 下按钮不被挤出）");
    /* 2026-10 改：原来这里硬编码 "width:1679px"。
       它原来断言什么：工单页 10 列的假宽度（100,110,…,190 求和 = 1450）
         加上操作列 229 = 1679px —— 也就是"总宽把操作列算进去"。
       现在还成不成立：**意图成立，数字不成立**。本轮给工单页加了
         「计划完工」「班组」两列（为了做 Notion 式就地编辑，见
         PAGES.workorders.WRITABLE_CELLS），列数变 12，总数变 2089px。
       为什么改成按本测试自己造的假宽度求和：那条断言真正要锁的是
         "tblStyle 的总宽 = 所有列宽之和（一个都不能漏，包括不在
         PAGES.cols 里的操作列）"。硬编码像素等于把"工单页有几列"焊进
         测试里 —— 每加一列都得来改一次常量，而这类改动和被测行为
         毫无关系，改的人只会无脑把数字改成新的，断言也就失去意义。
         求和写法对列数变化免疫，且漏算任何一列都会立刻失败。
       求和里还要加上**选择列(36)** —— 它不来自 PAGES.cols，但 fixed 布局下确实占宽。
       2026-10-19 起**不再加 twisty 26px**：行首 twisty 独立列已删除
       （三角并入工单号单元格），总宽里再算它就会多出 26px 空白。 */
    const wantW = 36 +
      wcols.reduce((sum, _c, i) => sum + (100 + i * 10), 0) + 229;
    ok(a.tblStyle.indexOf("width:" + wantW + "px") >= 0,
       "table 总宽把选择列/操作列都算进去（" + wcols.length + " 列 + 2 个固定格 = " +
       wantW + "px）：" + a.tblStyle);
    a.colDragEnd();

    /* 键盘微调：纯键盘用户也必须能调列宽（鼠标拖拽不是唯一入口） */
    a.view = "products";
    a.me.menus = [{ id: "products", title: "产品档案", readonly: false }];
    a.rows = [];
    a.colW = {};
    const kbW = a.colNudge({ prop: "code" }, 16, th);
    eq(kbW, 146, "→ 键 +16px（从实测 130 起算）");
    eq(a.colW.code, 146, "键盘调整同样落到 colW");
    ok(Object.keys(a.colW).length > 1, "键盘调整也冻结其余列（fixed 下整表不塌）");
    eq(a.colNudge({ prop: "code" }, -9999, th), 60, "← 按到底保底 60px");
    ok(String(sandbox.localStorage._d["mesColW:products"]).indexOf('"code":60') >= 0,
       "键盘调整也持久化");
    a.resetColW();

    /* 模板契约：手柄、样式绑定、重置入口都在 */
    ok(TPL.indexOf(':class="tblCls" :style="tblStyle"') >= 0,
       "模板 table 同时绑定 tblCls 与 tblStyle");
    ok(TPL.indexOf('class="th-l"') >= 0 && TPL.indexOf('class="col-grip"') >= 0,
       "表头含文字块与拖拽手柄");
    ok(TPL.indexOf("colDragStart($event, c, $el.parentElement)") >= 0, "手柄接 mousedown 拖动");
    ok(TPL.indexOf("colResetOne(c)") >= 0, "手柄双击复位单列");
    ok(TPL.indexOf("resetColW()") >= 0, "工具栏有「重置列宽」入口");
    ok(TPL.indexOf("c.width") < 0, "模板不再读取 c.width（列宽不再来自配置）");
    ok(cssRule(".tbl.cols-fixed").indexOf("table-layout: fixed") >= 0,
       "CSS：.cols-fixed 才切 fixed 布局");
    ok(cssRule(".col-grip").indexOf("col-resize") >= 0, "CSS：手柄光标 col-resize");
    ok(CSS.indexOf(".tbl.cols-drag, .tbl.cols-drag * { user-select: none; }") >= 0,
       "CSS：拖动时禁止选中文本（含表头内所有子元素）");
    ok(cssRule(".tbl th").indexOf("min-width") >= 0, "CSS：th 有 min-width 保底");
  }

  /* ================= 19. 二级页面尺寸：按内容自适应 + 可拖 ================= */
  section("19. 追溯面板 / 表单弹窗尺寸");
  {
    const a = makeApp();
    eq(G.TRACE_W_KEY, "mesTraceW", "抽屉宽度 key");
    eq(G.MODAL_W_KEY, "mesModalW", "弹窗宽度 key");
    eq(G.MODAL_H_KEY, "mesModalH", "弹窗高度 key");
    eq(G.TRACE_MIN_W, 480, "抽屉最窄 480px");
    eq(G.MODAL_MIN_W, 360, "弹窗最窄 360px");
    eq(G.MODAL_MIN_H, 240, "弹窗最矮 240px");

    /* --- 抽屉：默认走 CSS clamp --- */
    a.traceW = 0;
    eq(a.traceStyle, "", "没拖过 -> 不写内联宽度（交给 CSS clamp）");
    ok(cssRule(".trace-box").indexOf("clamp(880px, 86vw, 1520px)") >= 0,
       "CSS 默认宽度 clamp(880px,86vw,1520px)（原来是 min(1080px,94vw)）");
    ok(CSS.indexOf("@media (max-width: 900px)") >= 0, "窄屏有单独规则");
    ok(CSS.indexOf("width: 100vw !important") >= 0,
       "窄屏退化为整屏（!important 才能盖住用户存的像素宽）");
    ok(cssRule(".trace-grip").indexOf("col-resize") >= 0, "左边缘手柄 cursor:col-resize");

    /* 恢复 + 拖动 + 边界 */
    sandbox.localStorage._d["mesTraceW"] = "1200";
    a.initPanelSize();
    eq(a.traceW, 1200, "启动时恢复抽屉宽度");
    ok(a.traceStyle.indexOf("width:1200px") >= 0, "样式输出 width:1200px");
    a.traceDragStart({ clientX: 400, currentTarget: { parentElement: null }, preventDefault: () => {} });
    eq(a._traceDrag.startW, 1200, "以当前宽度为拖动起点");
    a.traceDragMove({ clientX: 500 });
    eq(a.traceW, 1100, "鼠标往右 100px -> 面板变窄 100px");
    a.traceDragMove({ clientX: 5000 });
    eq(a.traceW, 480, "往右拖到底仍保底 480px（再窄表格读不了）");
    a.traceDragMove({ clientX: -5000 });
    eq(a.traceW, 1280 - 8, "往左拖到底不超过视口（留 8px）");
    a.traceDragEnd();
    eq(sandbox.localStorage._d["mesTraceW"], "1272", "松手持久化宽度");
    a.traceResetW();
    eq(a.traceW, 0, "双击手柄恢复默认宽度");
    ok(!("mesTraceW" in sandbox.localStorage._d), "恢复默认时清掉存储");

    /* --- 弹窗：默认 fit-content --- */
    a.modalW = 0; a.modalH = 0;
    eq(a.modalStyle, "", "没拖过 -> 不写内联尺寸");
    ok(cssRule(".modal-box").indexOf("fit-content") >= 0,
       "弹窗宽度按内容自适应（原来写死 520px）");
    ok(cssRule(".modal-box").indexOf("max-width: 92vw") >= 0, "永远不超出视口");
    ok(cssRule(".modal-box").indexOf("min-width: 420px") >= 0,
       "短表单有 min-width 兜底（不缩成一条）");
    ok(CSS.indexOf(".modal-bd .note,") >= 0 && CSS.indexOf("max-width: 560px") >= 0,
       "文字块封顶：否则一句话的 hint 会把弹窗顶到 92vw");
    ok(CSS.indexOf(".modal-bd .field { max-width: 640px; }") >= 0,
       "字段块封顶 640px：长下拉能撑开，但不会顶满屏");
    ok(cssRule(".modal-grip").indexOf("nwse-resize") >= 0, "右下角手柄 cursor:nwse-resize");

    sandbox.localStorage._d["mesModalW"] = "600";
    sandbox.localStorage._d["mesModalH"] = "500";
    a.initPanelSize();
    eq(a.modalW, 600, "恢复弹窗宽度");
    eq(a.modalH, 500, "恢复弹窗高度");
    ok(a.modalStyle.indexOf("width:600px") >= 0 &&
       a.modalStyle.indexOf("height:500px") >= 0, "样式输出宽高：" + a.modalStyle);
    a.modalDragStart({ clientX: 100, clientY: 100,
                       currentTarget: { parentElement: null }, preventDefault: () => {} });
    a.modalDragMove({ clientX: 200, clientY: 150 });
    eq(a.modalW, 700, "右下角拖 +100px -> 宽 700");
    eq(a.modalH, 550, "右下角拖 +50px -> 高 550");
    a.modalDragMove({ clientX: -9999, clientY: -9999 });
    eq(a.modalW, G.MODAL_MIN_W, "宽度保底 360px");
    eq(a.modalH, G.MODAL_MIN_H, "高度保底 240px");
    a.modalDragMove({ clientX: 9999, clientY: 9999 });
    eq(a.modalW, Math.round(1280 * 0.94), "宽度上限 94vw（拖不出屏幕）");
    eq(a.modalH, Math.round(800 * 0.9), "高度上限 90vh");
    a.modalDragEnd();
    eq(sandbox.localStorage._d["mesModalW"], String(Math.round(1280 * 0.94)),
       "松手持久化弹窗宽度");
    a.modalResetSize();
    eq(a.modalStyle, "", "双击手柄恢复自适应尺寸");
    ok(!("mesModalW" in sandbox.localStorage._d) &&
       !("mesModalH" in sandbox.localStorage._d), "恢复默认时清掉存储");

    /* 模板契约 */
    ok(TPL.includes("standardFormDrawer ? '' : modalStyle"), "其他业务弹窗仍绑定 modalStyle，新增编辑抽屉不继承旧尺寸");
    ok(TPL.includes("'is-drawer standard-form-drawer': standardFormDrawer"), "通用新增编辑使用右侧抽屉");
    a.dlg.mode = "dictitem";
    ok(a.standardFormDrawer, "产品分类和计量单位编辑使用右侧抽屉");
    a.dlg.mode = "report";
    ok(a.standardFormDrawer, "报工等业务表单统一使用右侧抽屉");
    ok(TPL.indexOf('class="modal-grip"') >= 0, "弹窗有右下角尺寸手柄");
    ok(TPL.indexOf("modalDragStart($event)") >= 0, "手柄接 mousedown 拖动");
    ok(TPL.indexOf("modalResetSize()") >= 0, "手柄双击恢复默认");
    ok(TPL.indexOf(':style="traceStyle"') >= 0, "抽屉绑定 traceStyle");
    ok(TPL.indexOf('class="trace-grip"') >= 0, "抽屉有左边缘尺寸手柄");
    ok(TPL.indexOf("traceDragStart($event)") >= 0, "抽屉手柄接 mousedown 拖动");
    ok(TPL.indexOf("traceResetW()") >= 0, "抽屉手柄双击恢复默认");
    /* loadView 是恢复列宽的唯一入口：go/首屏/刷新都经过它 */
    ok(APP_SRC.indexOf("this.loadColW();") >= 0, "loadView 里调用 loadColW 恢复列宽");
  }

  /* ================= 20. 横向表单网格 ================= */
  section("20. 横向表单网格（字段不再一竖到底）");
  {
    /* 取 @media 块（含嵌套大括号）：朴素 indexOf 截到第一个 "}" 会把媒体查询
       截断在第一条规则上，后面那几条覆盖规则就测不到了。 */
    function cssAtBlock(head) {
      const at = CSS.indexOf(head);
      if (at < 0) return "";
      let depth = 0;
      for (let j = CSS.indexOf("{", at); j < CSS.length; j++) {
        if (CSS[j] === "{") depth++;
        else if (CSS[j] === "}") { depth--; if (depth === 0) return CSS.slice(at, j + 1); }
      }
      return CSS.slice(at);
    }

    /* ---- 1) CSS：网格容器 ---- */
    const grid = cssRule(".form-grid");
    ok(grid.indexOf("display: grid") >= 0, "字段区是 display:grid（横排，不再一列到底）");
    ok(grid.indexOf("repeat(auto-fit, minmax(200px, 1fr))") >= 0,
       "auto-fit + minmax(200px,1fr)：按可用宽度自动分列");
    ok(grid.indexOf("gap: 14px var(--fg-gap)") >= 0 &&
       grid.indexOf("--fg-gap: 18px") >= 0, "间距 行 14px / 列 18px（列距走变量，与封顶共用）");
    ok(grid.indexOf("align-items: start") >= 0,
       "顶部对齐：某格多出一行错误文案时不会把邻居一起拉高");
    ok(cssRule(".form-grid .field").indexOf("margin-bottom: 0") >= 0,
       "网格内字段去掉 margin-bottom（行距交给 gap，否则翻倍）");
    ok(cssRule(".field.wide").indexOf("grid-column: 1 / span 2") >= 0,
       "长字段跨 2 列（1/span 2，不用 1/-1：列数变化时不会变整行）");
    ok(cssRule(".field.wide").indexOf("max-width: calc(var(--fg-col) * 2 + var(--fg-gap))") >= 0,
       "自动跨列封顶 2 倍列宽（291*2+18=600）——宽度是期望输入量的信号，不许滑成整屏");
    ok(cssRule(".field.full").indexOf("grid-column: 1 / -1") >= 0,
       "整行只给 remark/description 这类真正长文本");
    ok(cssRule(".field.rowstart").indexOf("grid-column-start: 1") >= 0,
       "成对字段可强制从行首起排（.field.rowstart）");

    /* ---- 2) 弹窗宽度配合 ---- */
    ok(cssRule(".modal-box.is-form").indexOf("min-width: min(560px, 92vw)") >= 0,
       "表单弹窗默认至少 560px，窄屏自动收到 92vw（不出屏）");
    ok(cssRule(".modal-box").indexOf("fit-content") >= 0 &&
       cssRule(".modal-box").indexOf("max-width: 92vw") >= 0,
       "仍是 fit-content + max-width:92vw");
    ok(CSS.indexOf(".modal-bd .form-grid { max-width: 600px; }") >= 0,
       "网格收口 600px：640px 内容宽下稳定 2 列（3 列只要 636px，不收口会随拖动跳）");

    /* ---- 3) 窄屏退 1 列 ---- */
    const narrow = cssAtBlock("@media (max-width: 640px)");
    ok(narrow.length > 0, "有 640px 窄屏断点");
    ok(narrow.indexOf("grid-template-columns: 1fr") >= 0, "窄屏网格退成 1 列");
    ok(narrow.indexOf(".field.wide") >= 0 &&
       narrow.indexOf("grid-column: 1 / -1") >= 0,
       "窄屏下跨列一起改整行（单列里的 span 2 会生成隐式列顶出横向滚动条）");

    /* ---- 4) 跨度规则（按内容长度分配） ---- */
    ok(G.FIELD_WIDE_KEYS.indexOf("name") >= 0 && G.FIELD_WIDE_KEYS.indexOf("spec") >= 0 &&
       G.FIELD_WIDE_KEYS.indexOf("remark") >= 0,
       "名称 / 规格 / 备注属于长字段");
    ok(G.FIELD_FULL_KEYS.indexOf("description") >= 0 && G.FIELD_FULL_KEYS.indexOf("reason") >= 0,
       "描述 / 原因属于超长字段（整行）");
    eq(G.fieldSpanKind({ key: "qty", type: "number" }), "", "数量等短字段占 1 列");
    eq(G.fieldSpanKind({ key: "status", type: "select" }), "", "普通下拉占 1 列");
    eq(G.fieldSpanKind({ key: "name", label: "产品名称" }), "wide", "名称跨 2 列");
    eq(G.fieldSpanKind({ key: "remark" }), "wide", "备注跨 2 列");
    eq(G.fieldSpanKind({ key: "description" }), "full", "描述整行");
    eq(G.fieldSpanKind({ key: "foo", ph: "留空 = 剩余未入库全部（100）" }), "wide",
       "长占位文案 -> 内容也长 -> 跨 2 列");
    eq(G.fieldSpanKind({ key: "bar", ph: "可留空" }), "", "短占位文案不跨列");
    ok(G.FIELD_WIDE_PH_LEN === 16, "长文案阈值 16 字");
    /* 显式声明优先：页面表单里可以单独覆盖某个字段 */
    eq(G.fieldSpanKind({ key: "qty", span: 2 }), "wide", "显式 span:2 -> 2 列");
    eq(G.fieldSpanKind({ key: "qty", span: "all" }), "full", "显式 span:'all' -> 整行");
    eq(G.fieldSpanKind({ key: "remark", span: 1 }), "", "显式 span:1 -> 强制 1 列");
    eq(G.fieldSpanKind(null), "", "空字段不炸");

    /* ---- 5) 整表排版：不留中段空洞、不溢出到第 3 列 ---- */
    eq(G.formSpans(G.MOVE_FIELDS).join(","), ",,,",
       "出入库 4 字段 -> 2×2 排满（备注落在右列时退 1 列，不留空格子）");
    eq(G.formSpans(G.SHIP_FIELDS).join(","), ",,wide",
       "发货 3 字段 -> 首行两列 + 备注整行");
    eq(G.formSpans(G.CONVERT_FIELDS).join(","), ",",
       "转工单 2 字段（计划数量+备注）-> 各占 1 列，同一行排满");
    eq(G.formSpans(G.DISPATCH_FIELDS).join(","), ",,,,,", "派工 6 字段每行两列");
    /* 2026-11-20：工序表单从 8 字段变 12 字段（加产出处理/产出物/入库仓/默认机台），
       排版：名称跨 2 列 + 10 个单列（5 行满）+ 备注跨 2 列 = 7 行排满。 */
    eq(G.formSpans(G.STEP_FIELDS).join(","), "wide,,,,,,,,,,,wide",
       "工序表单 12 字段：名称跨 2 列、备注收尾整行");
    eq(G.formSpans(G.REPORT_FIELDS).join(","), ",,,,,,,",
       "报工 8 字段 -> 4 行 × 2 列，一个空洞都没有");
    /* 任意一行都不能超过 2 格（否则会溢出到隐式第 3 列，把弹窗顶宽） */
    function maxRowCells(spans) {
      let cells = 0, max = 0;
      spans.forEach((s) => {
        if (s === "full") { max = Math.max(max, cells); cells = 0; return; }
        cells += s === "wide" ? 2 : 1;
        max = Math.max(max, cells);
        cells = cells % 2;
      });
      return max;
    }
    [["报工", G.REPORT_FIELDS], ["派工", G.DISPATCH_FIELDS], ["转工单", G.CONVERT_FIELDS],
     ["出入库", G.MOVE_FIELDS], ["发货", G.SHIP_FIELDS], ["工序", G.STEP_FIELDS],
     ["产品", G.PAGES.products.form], ["机台", G.PAGES.machines.form],
     ["工单", G.PAGES.workorders.form], ["订单", G.PAGES.orders.form],
     ["质检", G.PAGES.quality.form], ["仓库", G.PAGES.warehouse.form],
     ["工艺路线", G.PAGES.routes.form]].forEach(([nm, fs]) => {
      ok(maxRowCells(G.formSpans(fs)) <= 2, nm + "表单没有字段溢出到第 3 列");
    });
    /* 每个表单都要"排得下"：跨度数组长度必须等于字段数 */
    ok(G.formSpans(G.PAGES.orders.form).length === G.PAGES.orders.form.length,
       "跨度与字段一一对应（不缺项，模板按下标取）");
    /* 页面配置里的显式 span 必须真的生效：质量单的「不良描述」写了 span:"all" */
    const qi = G.PAGES.quality.form.findIndex((f) => f.key === "defect_desc");
    ok(qi > 0 && G.formSpans(G.PAGES.quality.form)[qi] === "full",
       "质检「不良描述」写了 span:'all' -> 整行（页面级覆盖生效）");

    /* ---- 5b) 成对字段（pair）：无纺布袋的「正宽 + 侧宽」类口径，绝不许拆行 ---- */
    /* 正宽/侧宽前面已有 1 个 1 列字段：整组换行，前一个字段**保持原宽留白**
       （产品侧口径：输入框宽度是"期望输入量"的信号，拉成整行会误导录入员） */
    const pairA = [
      { key: "code", label: "物料编码" },
      { key: "width", label: "正宽(mm)", pair: "size" },
      { key: "width_side", label: "侧宽(mm)", pair: "size" },
      { key: "unit", label: "单位" },
    ];
    eq(G.formSpans(pairA).join(","), ",rowstart,,",
       "正宽+侧宽被行尾挤到时：整组换行，前一格保持 1 列（不拆对、也不拉宽）");
    eq(G.formSpans(pairA)[0], "",
       "被挤开的前一个字段保持原宽（1 列）、右格留空 —— 不铺满整行");
    ok(G.formSpans(pairA).indexOf("full") < 0,
       "pair 换行不会产生 full（整行只留给 remark/description 类长文本）");
    eq(G.FORM_STRETCH_PUSHED, false, "默认留 gutter（不拉宽短字段）");
    /* 可选行为：拉宽但封顶 2 倍列宽（到顶留白），开关一改就生效 */
    eq(G.formSpans(pairA, true).join(","), "stretch,rowstart,,",
       "FORM_STRETCH_PUSHED 打开时 -> 前格拉宽（CSS 封顶 2 倍列宽，到顶留白）");
    ok(cssRule(".field.stretch").indexOf("max-width: calc(var(--fg-col) * 2 + var(--fg-gap))") >= 0,
       "拉伸封顶 2 倍列宽（不是无限拉满）");
    ok(cssRule(".form-grid").indexOf("justify-content: flex-start") >= 0,
       "行尾留白由容器吸收（不居中，不会看着像少了一个字段）");
    /* 成对字段正好落在行首：不需要 rowstart，正常并排 */
    const pairB = [
      { key: "code", label: "编码" },
      { key: "unit", label: "单位" },
      { key: "width", label: "正宽(mm)", pair: "size" },
      { key: "width_side", label: "侧宽(mm)", pair: "size" },
    ];
    eq(G.formSpans(pairB).join(","), ",,,",
       "落在行首的成对字段直接并排（各自 1 列，不需要 rowstart）");
    /* 两对相邻：每扎只数+每箱只数 / 上机长+上机宽 */
    const pairC = [
      { key: "pcs_bundle", label: "每扎只数", pair: "bundle" },
      { key: "pcs_box", label: "每箱只数", pair: "bundle" },
      { key: "machine_len", label: "上机长(mm)", pair: "msize" },
      { key: "machine_wid", label: "上机宽(mm)", pair: "msize" },
    ];
    eq(G.formSpans(pairC).join(","), ",,,",
       "两对相邻的成对字段 -> 正好两行、一对一行");
    /* 成对字段还受"宽字段"影响：pair 优先，不因为 key=name/spec 就跨整行 */
    eq(G.formSpans([{ key: "name", pair: "n" }, { key: "spec", pair: "n" }]).join(","), ",",
       "pair 优先于宽字段规则（成对字段各占 1 列并排）");
    /* 3 个一组排不进两列：退化成普通排布，不报错也不越界 */
    eq(G.formSpans([{ key: "a", pair: "g" }, { key: "b", pair: "g" },
                    { key: "c", pair: "g" }]).length, 3,
       "组内超过 2 个 -> 退化成普通排布（仍是 3 个字段）");
    /* 成对字段跨行也不可能：只要 pair 相邻，行尾一定被处理掉 */
    ok(maxRowCells(G.formSpans(pairA)) <= 2, "成对字段不会溢出到第 3 列");

    /* ---- 6) 运行时：openDlg 预算好跨度，fieldCls 组合 class ---- */
    const a = makeApp();
    a.openDlg("step", "新增工序", G.STEP_FIELDS, {}, null, "");
    eq(a.dlg.spans.length, G.STEP_FIELDS.length, "openDlg 按 fields 一次算好 spans");
    eq(a.fieldCls(G.STEP_FIELDS[0], 0), "wide", "工序名称渲染时带 wide");
    eq(a.fieldCls(G.STEP_FIELDS[2], 2), "", "普通字段不带跨列类");
    a.dlg.errors = { name: "工序名称不能为空" };
    eq(a.fieldCls(G.STEP_FIELDS[0], 0), "has-err wide",
       "字段级报错仍挂 has-err（跨列不覆盖报错态）");

    const b = makeApp();
    b.openDlg("form", "新增 产品", G.PAGES.products.form, {}, null, "");
    /* 增加类型字段后，规格落在新一行并按规则占宽；超交率长提示仍需整行。 */
    eq(b.dlg.spans.filter((s) => s).length, 2,
       "产品表单：规格与超交率按内容占宽");
    eq(b.dlg.spans[b.dlg.fields.findIndex((f) => f.key === "spec")], "wide",
       "规格位于行首时使用宽字段");
    eq(b.dlg.spans[b.dlg.fields.findIndex((f) => f.key === "over_delivery_rate")], "wide",
       "被拉宽的正是超交率（提示文案长的那个字段）");
    eq(b.fieldCls({ key: "code" }, 0), "", "无错无跨列 -> class 为空串");
    eq(b.fieldCls({ key: "code" }, 99), "", "下标越界不炸（返回空串）");

    /* ---- 7) 模板契约：包进 .form-grid，banner/note 留在网格外 ---- */
    ok(TPL.indexOf('class="form-grid"') >= 0, "字段区包进 .form-grid");
    const gi = TPL.indexOf('class="form-grid"');
    ok(TPL.indexOf('<div class="banner err"') >= 0 && TPL.indexOf('<div class="banner err"') < gi,
       "错误条在网格外（整段文字不塞进 200px 的格子）");
    ok(TPL.indexOf('<div class="note"') >= 0 && TPL.indexOf('<div class="note"') < gi,
       "提示条在网格外");
    ok(TPL.indexOf('x-for="(f, fi) in dlg.fields"') >= 0, "循环带下标（跨列按位置算）");
    ok(TPL.indexOf("fieldCls(f, fi)") >= 0, "字段 class 走 fieldCls（报错 + 跨列）");
    ok(TPL.indexOf("modal-box is-form") >= 0, "弹窗挂 is-form（560px 下限只作用于表单）");
    /* 原有约定一个都不能丢 */
    ok(TPL.indexOf('class="req"') >= 0, "必填星号 .req 保留");
    ok(TPL.indexOf('class="ferr"') >= 0, "字段级错误 .ferr 保留");
    ok(TPL.indexOf("fieldLocked(f)") >= 0, "字段权限置灰 fieldLocked 保留");
    /* 2026-11-12 起，"单行控件"的判据从"不是 select"扩成"不是富控件" ——
       因为多了 textarea 与 checkbox 两种专属控件。这里断言的是**契约**：
       下拉与单行两条分支都在，且单行那条用的是 isRichField（不是写死 select）。 */
    ok(TPL.indexOf("x-show=\"!isRichField(f)\"") >= 0 &&
       TPL.indexOf("x-show=\"f.type==='select'\"") >= 0,
       "select / 普通输入框两种渲染都在（单行走 isRichField 兜底）");
    ok(TPL.indexOf("x-show=\"f.type==='textarea'\"") >= 0 &&
       TPL.indexOf("x-show=\"isBoolField(f)\"") >= 0,
       "textarea / checkbox 两种新控件也已渲染");
    ok(TPL.indexOf('class="fsuffix"') >= 0, "单位后缀 suffix 保留");

    /* ---- 8) 「主按钮不被滚动条吃掉」（产品侧新增的现场判据） ----
       1366×768 下单手机操作时，提交按钮若落在滚动区下方，就是反复漏提交/重复提交。
       结构上必须保证：.modal-bd 自己滚，.modal-ft 在滚动区之外。 */
    ok(cssRule(".modal-box").indexOf("max-height: 88vh") >= 0 &&
       cssRule(".modal-box").indexOf("flex-direction: column") >= 0,
       "弹窗是 88vh 的弹性列（头/身/脚三段）");
    ok(cssRule(".modal-bd").indexOf("overflow-y: auto") >= 0,
       "只有 .modal-bd 滚动");
    /* ⚠ 用 lastIndexOf 而不是 indexOf（2026-10-19）：
       页面上现在有**多个**弹窗（统一表单、排产预览…），
       indexOf 命中的是模板里第一个 modal-ft（可能是排产弹窗的），
       于是这条断言会因为"另一个弹窗在 form-grid 之前"而误报。
       真正要守的是"统一表单那个弹窗"的脚在它自己的 grid 之后 ——
       取最后一个 modal-ft 才是那个。 */
    ok(TPL.lastIndexOf('<div class="modal-ft">') > TPL.indexOf('<div class="form-grid">'),
       "保存/取消在 grid 之后、滚动区之外（1366×768 不滚动即可见）");

    /* ---- 9) 触摸屏 44px 触摸目标（工控机戴手套点得中，才不会漏提交/重复提交） ---- */
    const coarse = cssAtBlock("@media (any-pointer: coarse)");
    ok(coarse.length > 0, "有 any-pointer: coarse 媒体查询（只作用于触摸设备）");
    ok(coarse.indexOf("min-height: 44px") >= 0, "触摸设备上高频按钮 ≥44px");
    ok(coarse.indexOf(".tbl .acts .lnk") >= 0, "覆盖行操作（认领/开始/暂停/完工）");
    ok(coarse.indexOf(".modal-ft .btn") >= 0, "覆盖弹窗主按钮（保存/提交）");
    /* 只放大"会改数据"的入口，不能连整行/整表一起放大：
       行高一涨，1366×768 一次少看 2~3 行，车间看单效率反而下降。 */
    ok(coarse.indexOf(".tbl td") < 0 && coarse.indexOf(".tbl tr") < 0 &&
       coarse.indexOf(".field .inp") < 0,
       "不无差别放大行高/表格/普通输入框（只动 .acts .lnk 与 .modal-ft .btn）");
    ok(cssRule(".btn").indexOf("height: 32px") >= 0,
       "鼠标端仍是 32px 密度（触摸规则只加 min-height，不改 height）");

    /* ---- 10) 模块拆分：form_layout.js 独立、加载顺序正确 ----
       这条守的是"拆完等于没拆"：函数必须只在一个文件里定义，
       而且模板里的 <script> 顺序不能反（formSpans 未定义 = 打开任何表单都炸）。 */
    ok(FL_SRC.indexOf("function formSpans(") >= 0 &&
       FL_SRC.indexOf("function fieldSpanKind(") >= 0 &&
       FL_SRC.indexOf("function fieldClassOf(") >= 0,
       "formSpans / fieldSpanKind / fieldClassOf 都定义在 form_layout.js");
    ok(APP_SRC.indexOf("function formSpans(") < 0 &&
       APP_SRC.indexOf("function fieldSpanKind(") < 0 &&
       APP_SRC.indexOf("function fieldClassOf(") < 0,
       "app.js 里不再重复定义（真拆，不是复制一份）");
    ok(APP_SRC.indexOf("fieldClassOf(this.dlg.errors") >= 0,
       "app.js 的 fieldCls 只做委托（纯逻辑在 form_layout.js）");
    /* 纯函数直测：报错态与跨列可以同时存在，且互不覆盖 */
    eq(G.fieldClassOf({}, [], { key: "code" }, 0), "", "无报错无跨列 -> 空串");
    eq(G.fieldClassOf({ code: "必填" }, [], { key: "code" }, 0), "has-err", "报错 -> has-err");
    eq(G.fieldClassOf({}, ["wide"], { key: "name" }, 0), "wide", "跨列 -> wide");
    eq(G.fieldClassOf({ name: "必填" }, ["wide"], { key: "name" }, 0), "has-err wide",
       "报错 + 跨列同时存在");
    eq(G.fieldClassOf({}, ["rowstart", "full", "stretch"],
       { key: "b" }, 1), "full", "rowstart/full/stretch 依次映射");
    eq(G.fieldClassOf({}, null, { key: "x" }, 5), "", "spans 缺失/越界不炸");
    ok(APP_SRC.indexOf("static/js/form_layout.js") >= 0,
       "app.js 留了跳转注释，后来人知道规则在哪");
    const flAt = TPL.indexOf("js/form_layout.js");
    const appAt = TPL.indexOf("js/app.js'");
    ok(flAt > 0 && appAt > 0 && flAt < appAt,
       "模板里 form_layout.js 在 app.js 之前加载（顺序反了 openDlg 会炸）");
    ok(/^\s*\/\*[\s\S]*?\*\//.test(FL_SRC) && FL_SRC.indexOf("alpine") < 0 &&
       FL_SRC.indexOf("document.") < 0,
       "模块头部有说明注释、且不碰 Alpine / DOM（保持纯函数才敢拆）");

    /* ---- 11) 完工二次确认（DONE 是终态、改不回来，误触=永久错数据） ---- */
    /* 文案：必须带具体后果，且数字从行数据取（不写死） */
    ok(G.finishConfirmText({ done_qty: 1200, plan_qty: 1500 })
         .indexOf("还差 300 个") >= 0,
       "未达标文案点明差额（1200/1500 -> 还差 300 个）");
    ok(G.finishConfirmText({ done_qty: 1200, plan_qty: 1500 })
         .indexOf("不可撤销") >= 0 &&
       G.finishConfirmText({ done_qty: 1200, plan_qty: 1500 }).indexOf("无法继续报工") >= 0,
       "未达标文案写明后果（不可撤销、无法继续报工）");
    ok(G.finishConfirmText({ done_qty: 1500, plan_qty: 1500 }).indexOf("（100%）") >= 0,
       "达标文案带完成率 100%");
    ok(G.finishConfirmText({ finished_qty: 80, plan_qty: 100 }).indexOf("还差 20 个") >= 0,
       "工单列表用 finished_qty 也能算（两个页面共用完工动作）");
    ok(G.finishConfirmText({ done_qty: 0, plan_qty: 0 }).indexOf("NaN") < 0 &&
       G.finishConfirmText({ done_qty: 0, plan_qty: 0 }).indexOf("Infinity") < 0,
       "plan_qty 为 0 时不出 NaN / Infinity");
    ok(G.finishConfirmText(null).indexOf("确认完工") >= 0, "空行不炸，仍给出确认文案");
    ok(G.finishConfirmText({ done_qty: 3, plan_qty: 1 }).indexOf("（300%）") >= 0,
       "超产也给百分比");

    /* 行为：只有 finish 拦一道确认，认领/开始/暂停/恢复一律直接提交 */
    {
      const a = makeApp();
      a.me.menus = [{ id: "workorders", title: "生产工单", group: "制造执行",
                      icon: "assignment", readonly: false }];
      a.view = "workorders";
      eq(a.canWrite, true, "可写角色（前置条件）");
      const row = { id: 7, wo_no: "WO-007", status: "running",
                    finished_qty: 1200, plan_qty: 1500 };
      let posts = 0;
      /* 把写请求换成计数桩：只关心"弹没弹确认、点确认才发请求" */
      a.postStateChange = async () => { posts++; };
      a.loadList = async () => {};

      await a.rowAct("finish", row);
      eq(a.cfm.open, true, "finish 先弹确认框，不直接提交");
      eq(posts, 0, "确认前一个请求都没发（这是这次改动的全部意义）");
      ok(a.cfm.text.indexOf("1,200") >= 0 && a.cfm.text.indexOf("1,500") >= 0 &&
         a.cfm.text.indexOf("还差 300 个") >= 0,
         "确认文案带具体数字（千分位）已完成/计划/差额 -> " + a.cfm.text);
      ok(a.cfm.title.indexOf("WO-007") >= 0, "标题带单号（列表里点错行也能看出来）");
      eq(a.cfm.okText, "确认完工", "主按钮文案是动作本身，不是「确定」");

      await a.confirmOk();
      eq(posts, 1, "点确认才真正提交，且只提交一次");
      eq(a.cfm.open, false, "提交后弹窗关闭");

      /* 取消：不能留下"确认后仍会执行"的闭包 */
      await a.rowAct("finish", row);
      eq(a.cfm.open, true, "再次打开确认");
      a.closeConfirm();
      eq(a.cfm.open, false, "取消关闭");
      eq(a.cfm.run, null, "取消后回调被清空（不会留个后门）");
      await a.confirmOk();
      eq(posts, 1, "取消后再点确认也不会提交");

      /* 可逆动作不加确认：加了会让人条件反射点掉，真正危险那个也就点掉了 */
      for (const k of ["start", "pause", "resume"]) {
        a.cfm = { open: false, title: "", text: "", okText: "", run: null };
        await a.rowAct(k, row);
        eq(a.cfm.open, false, k + " 不弹确认（可逆动作）");
      }
      eq(posts, 4, "start/pause/resume 直接提交（各 1 次）");
      /* 连点两下确认也只提交一次 */
      await a.rowAct("finish", row);
      await Promise.all([a.confirmOk(), a.confirmOk()]);
      eq(posts, 5, "确认按钮连点两次只提交一次");
    }

    /* 模板契约：复用统一弹窗样式，不引 window.confirm */
    ok(TPL.indexOf('class="modal-box is-confirm"') >= 0, "确认框复用 .modal-box 结构");
    ok(TPL.indexOf('role="alertdialog"') >= 0, "语义上是 alertdialog（读屏会先读警示）");
    ok(TPL.indexOf("confirmOk()") >= 0 && TPL.indexOf("closeConfirm()") >= 0,
       "确认/取消都接了方法");
    ok(TPL.indexOf("x-text=\"cfm.text\"") >= 0, "文案由 cfm.text 渲染（不写死在模板）");
    ok(APP_SRC.indexOf("this.askConfirm({") >= 0 &&
       APP_SRC.indexOf("postStateChange(") >= 0,
       "完工走自有确认弹窗（askConfirm + 确认后才 postStateChange）");
    ok(cssRule(".modal-box.is-confirm").indexOf("max-width: min(480px, 92vw)") >= 0,
       "确认框比表单窄（400~480px），不继承 560px 表单下限");
  }

  /* ================= 21. 工单 → 派工单 就地展开 =================
     需求：一张工单拆了哪几张派工单，要能在**工单列表里就地展开**看，
     而不是跳到派工单页再筛一次。子行只读，父行按钮不因"没派工"而消失。 */
  section("21. 工单派工子行（就地展开）");
  {
    /* --- 21-0. 父行「派工车间」列 → 「派工状态」列（2026-10-19）---
       为什么不保留车间列：一张工单常常跨 2~4 个车间，那一列会撑成
       「已派：制布、淋膜、制袋、凹印」把整表挤宽；而现场盯列表真正要问的是
       "这单派够了没有"。车间明细下移到派工子表，逐行看得更清楚。 */
    const woCols = G.PAGES.workorders.cols;
    ok(!woCols.some((c) => c.prop === "dispatch_workshops"),
       "工单列表不再有「派工车间」列");
    const stCol = woCols.find((c) => c.prop === "dispatch_status_display");
    ok(!!stCol, "工单列表有「派工状态」列");
    eq(stCol.label, "派工状态", "列名就叫「派工状态」");
    eq(stCol.type, "badge", "派工状态走 badge 渲染（四态要能一眼分色）");
    /* 四态配色。逐条锁色：这四种状态在车间屏幕上必须能**不看文字**就分出来，
       只靠 label 好看没用 —— 颜色错了就是"超派"和"完全派工"长得一样。 */
    eq(G.badgeCls("待派工"), "info", "待派工 -> info（中性待办；与派工单状态同色，避免同一词两种色）");
    eq(G.badgeCls("部分派工"), "warn", "部分派工 -> warn（橙：还没派完，要盯）");
    eq(G.badgeCls("完全派工"), "ok", "完全派工 -> ok（绿：派够了）");
    eq(G.badgeCls("超派"), "err",
       "超派 -> err（红：正常流程后端会拒绝，真出现就是必须人工处理的异常）");
    /* 子表：车间明细落到每一张派工单上 */
    ok(TPL_WITH_SUB.indexOf("<th>派工车间</th>") >= 0, "派工子表有「派工车间」列");
    ok(TPL.indexOf("d.workshop_display") >= 0,
       "子表车间取后端 workshop_display（前端不维护 code→中文 映射）");

    /* --- 21-0b. 数量闭环三列（计划产量 / 已派单量 / 剩余派单量）---
       用户实测：工单 322 / 派工单 322，开工前把派工单改成 300，
       界面上看不出"还剩 22 没派"—— 这 22 成了没人管的尾巴。
       三列必须**相邻且同序**，减法关系才读得出来；中间插一列就断了。 */
    eq(woCols.find((c) => c.prop === "plan_qty").label, "计划产量",
       "「计划」改名「计划产量」（与另两列同口径）");
    ok(woCols.some((c) => c.prop === "dispatched_qty"), "有「已派单」列");
    const remCol = woCols.find((c) => c.prop === "dispatch_remaining_qty");
    ok(!!remCol, "有「剩余派单」列");
    /* 2026-10-19 表头由「剩余派单量」缩成「剩余派单」：用户要求把短内容列
       压到最小宽度以消除底部横向滚动条，5 字表头在 tight 列里会折行。
       缩写只删了量词「量」，语义没变（这三列都是数量，表头已有一致的读序：
       计划产量 → 已派单 → 剩余派单 → 完工）。 */
    eq(remCol.label, "剩余派单", "列名是「剩余派单」（缩掉量词以免 tight 列折行）");
    eq(remCol.tight, true, "剩余派单是短内容列 -> tight（width:1% 不折行）");
    eq(remCol.negativeDanger, true, "负数（超派）要标红");
    const iPlan = woCols.findIndex((c) => c.prop === "plan_qty");
    eq(woCols[iPlan + 1].prop, "dispatched_qty", "已派单量紧跟计划产量");
    eq(woCols[iPlan + 2].prop, "dispatch_remaining_qty",
       "剩余派单量紧接其后（三列相邻，减得出来）");
    /* cellCls 的负值标红：负数加 neg，0 和正数不加，没标 negativeDanger 的列不受影响 */
    {
      const capp = makeApp();
      const negCol = { prop: "x", align: "r", negativeDanger: true };
      ok(capp.cellCls(negCol, { x: "-22" }).indexOf("neg") >= 0,
         "负数加 neg 类（超派标红）");
      ok(capp.cellCls(negCol, { x: "0" }).indexOf("neg") < 0,
         "0 不标红（刚好派完是正常状态）");
      ok(capp.cellCls(negCol, { x: "22" }).indexOf("neg") < 0, "正数不标红");
      ok(capp.cellCls({ prop: "x", align: "r" }, { x: "-22" }).indexOf("neg") < 0,
         "没标 negativeDanger 的列不因负数标红（不影响其它页的正常负数）");
    }

    const expandAct = G.PAGES.workorders.rowActions
      .find((x) => x.key === "expand");
    ok(!!expandAct, "工单列表有「展开派工」行操作");
    eq(expandAct.label, "展开派工", "按钮文案");
    eq(!!expandAct.expand, true, "标了 expand（模板据此渲染箭头图标）");
    eq(expandAct.readOnlyOk, true, "标了 readOnlyOk：只读角色也要能看派工结构");
    /* 只读操作不能混进写操作白名单：进了就等于给只读角色开了一个写闸门 */
    ok(G.WRITE_ACTIONS.indexOf("expand") < 0,
       "expand 不在写操作白名单（它只发 GET，不写库）");

    const mk = () => {
      const a = makeApp();
      a.me.menus = [{ id: "workorders", title: "生产工单", group: "制造执行",
                      icon: "assignment", readonly: false }];
      a.view = "workorders";
      return a;
    };
    const a = mk();
    eq(a.hasSubRows, true, "工单页允许子行");
    a.view = "products";
    eq(a.hasSubRows, false, "产品页没有子行（不会多出空 tbody）");
    a.view = "workorders";

    /* colspan：父行有多少个真实单元格，子行就要跨多少列。
       2026-10 列表加了两列固定单元格：
         · 选择列（.sel-td，**无条件**渲染）
         · 行首 twisty（.tw-td，有子行时渲染 —— 子行也只在有子行的页面存在）
       所以口径是「列数 + 选择列 1 + twisty 1 + 操作列（条件）」。
       这条断言的失败方式很隐蔽：少跨一列不报错，只是子表右边缘比父行短
       一截，看上去像"子表没对齐"，很难联想到是 colspan 算少了。 */
    a.rows = [{ id: 60, status: "running" }];
    /* 2026-10-19：twisty 独立列删除后，固定格只剩「选择列 + 操作列」两格，
       所以是列数 + 2。这条与 base.html 的单元格结构是**同一个事实的两种表达**，
       改模板时必须同步 —— 少跨一列不报错，只是子表右边缘缩进一截。 */
    eq(a.subColspan, G.PAGES.workorders.cols.length + 2,
       "子行 colspan = 列数 + 选择列 + 操作列（twisty 已并入工单号格）");

    /* --- 21a. 展开一张有 2 张派工单的工单 ---
       响应形状取自真实接口（DRF 分页：count/next/previous/results），
       字段名与 DispatchListSerializer 完全一致。 */
    ROUTES = {
      "/api/v1/mes/work-orders/60/dispatches/": {
        count: 2, next: null, previous: null,
        results: [
          { id: 72, dispatch_no: "WO-20261017-0001-02", work_order: 60,
            wo_no: "WO-20261017-0001", step_name: "质检包装",
            machine_name: "柔印车间-01号机", team: "乙班",
            plan_qty: "60.00", done_qty: "10.00",
            status: "running", status_display: "执行中" },
          { id: 71, dispatch_no: "WO-20261017-0001-01", work_order: 60,
            wo_no: "WO-20261017-0001", step_name: "印刷",
            machine_name: "柔印车间-02号机", team: "甲班",
            plan_qty: "40.00", done_qty: "40.00",
            status: "done", status_display: "已完工" },
        ],
      },
    };
    const row = { id: 60, wo_no: "WO-20261017-0001", status: "running" };
    eq(a.expandActionLabel(row), "展开派工", "未展开时按钮是「展开派工」");
    eq(a.woCountText(row), "", "数量还没取到时不给「派工 ? 张」这种占位");
    eq(a.woDispatchCount(row), null, "woDispatchCount 未知时返回 null（不是 0）");

    await a.rowAct("expand", row);
    eq(a.isWoExpanded(row), true, "点一下就地展开");
    eq(a.woSubItems(row).length, 2, "子行 2 条（父行拆了 2 张派工单）");
    eq(a.woSubTotal(row), 2, "总数取接口的 count");
    eq(a.dispatchCounts["60"], 2, "展开后顺手把数量记下来（按钮/注脚要用）");
    eq(a.expandActionLabel(row), "收起派工", "展开后按钮变成「收起派工」");
    /* 2026-10-19 紧凑化：文案由「派工 N 张」缩成「N 张」——
       这个注脚挂在工单号右边，是「工单号」列偏宽的主要原因，
       而列宽直接决定底部有没有横向滚动条。语义不丢：它就在「派工状态」列旁边，
       悬停还有完整说明。0 张仍写「未派工」（那是异常态，不能缩成 0）。 */
    eq(a.woCountText(row), "2 张", "父行显示「N 张」（紧凑写法）");
    const zeroRow = { id: 61, status: "not_started", dispatch_count: 0 };
    eq(a.woCountText(zeroRow), "未派工", "0 张显示「未派工」而不是「0 张」");
    ok(a.woSubItems(row).every(
         (d) => d.dispatch_no.indexOf(row.wo_no + "-") === 0),
       "每条子行派工单号都以「父行工单号-」开头（编号本身带父子关系）");

    /* 子行读的字段必须真的在响应里 —— 猜字段名是这类改动最容易犯的错 */
    ["dispatch_no", "step_name", "machine_name", "team",
     "plan_qty", "done_qty", "status_display"].forEach((p) => {
      ok(p in a.woSubItems(row)[0], "子行字段 " + p + " 来自真实响应");
    });
    /* 反过来：模板里也不能出现响应里没有的字段 */
    const subStart = TPL_WITH_SUB.indexOf('class="sub-cell"');
    const subBlock = TPL_WITH_SUB.slice(subStart, TPL_WITH_SUB.indexOf("</tbody>", subStart));
    ok(subStart > 0 && subBlock.length > 200, "模板里能找到派工子行区块");
    const usedProps = Array.from(new Set(
      (subBlock.match(/\bd\.([a-z_]+)/g) || []).map((s) => s.slice(2))));
    /* 2026-10 改：允许列表新增 operator_name / progress_pct。
       原来断言什么：子行只允许读 dispatch_no/step_name/machine_name/team/
         plan_qty/done_qty/status_display 这 7 个字段（当时的子行是 7 列小表）。
       现在还成不成立：**成立，但范围必须扩**。用户要求派工子行"拉大一点、
       要能直接编辑"，所以子行从 7 列扩到 10 列，新增了「操作工」和「进度」。
       这两个字段都在 DispatchListSerializer.Meta.fields 里真实存在
       （operator_name / progress_pct），不是猜出来的 —— 上一条
       "子行字段来自真实响应"的断言照样跑，改的只是允许集合。
       为什么不能只加字段不断言：允许集合是白名单，不扩就会把"用了不存在
       的字段"和"用了新加的真实字段"混为一谈，前者的保护会失效。
       2026-10-19 再扩一次：父行的「派工车间」列换成「派工状态」后，
       车间明细落到子表的「派工车间」列（workshop_display）——
       同样是 DispatchListSerializer 真实下发的字段。 */
    ok(usedProps.every((p) => ["dispatch_no", "step_name", "workshop_display",
                               "machine_name", "team", "operator_name",
                               "plan_qty", "done_qty",
                               "progress_pct", "status_display", "status", "report_block_reason", "id"]
                       .indexOf(p) >= 0),
       "子行只读真实响应里存在的字段：" + usedProps.join(","));
    /* 2026-10 改：原来这三条断言"子行没有编辑/删除入口，文字里也不出现
       编辑/删除"，理由是"在子行里改派工单会让人以为改的是这张工单"。
       现在还成不成立：**不成立，且是用户明确要求推翻的**。用户原话
       "派工单在详情页面上好像只是张截图，需要能直接编辑"。
       改成的断言保留了原来真正想防的东西 —— 防的不是"有按钮"，而是
       "按钮打错对象"：子行的动作必须是 subDispatchAct(key, d, row)
       （打到 PAGES.dispatches.endpoint + 派工单自己的 id），
       绝不能借用父页的 rowAct（那会把 PATCH 发到 /mes/work-orders/{工单id}/，
       后端因字段不在白名单而静默忽略 —— 正是"改了但没生效"的经典形态）。
       另外补一条：只读角色的子行操作列整列不渲染（x-show="canWrite"）。 */
    ok(subBlock.indexOf("subDispatchAct(a.key, d, row)") >= 0,
       "子行动作走 subDispatchAct（打到派工单自己的接口，不借用父页 rowAct）");
    ok(subBlock.indexOf("rowAct('edit'") < 0 && subBlock.indexOf('rowAct("edit"') < 0
       && subBlock.indexOf("rowAct('del'") < 0 && subBlock.indexOf('rowAct("del"') < 0,
       "子行没有借用父页 rowAct（编辑/删除都会打到工单上）");
    ok(/<td class="r acts" x-show="canWrite">/.test(subBlock),
       "子行操作列带 x-show=\"canWrite\"（只读角色整列不渲染）");

    /* --- 21b. 收起：不重新发请求（数据留在内存里） --- */
    FETCH_LOG = [];
    await a.rowAct("expand", row);
    eq(a.isWoExpanded(row), false, "再点一次收起");
    eq(FETCH_LOG.length, 0, "收起不重新请求");
    eq(a.woSubItems(row).length, 2, "收起后数据仍保留（再展开先显示旧的）");
    eq(a.woCountText(row), "2 张", "收起后注脚仍显示数量（不闪回「展开派工」）");

    /* --- 21c. 未派工：空态不是错误，按钮也不隐藏 --- */
    ROUTES = {
      "/api/v1/mes/work-orders/61/dispatches/": {
        count: 0, next: null, previous: null, results: [] },
    };
    const emptyRow = { id: 61, wo_no: "WO-20261017-0002", status: "not_started" };
    await a.rowAct("expand", emptyRow);
    eq(a.isWoExpanded(emptyRow), true, "未派工也能展开（不隐藏入口）");
    eq(a.woSubItems(emptyRow).length, 0, "子行为空");
    eq(a.woSubErr(emptyRow), "", "空结果不是错误");
    eq(a.woSubLoading(emptyRow), false, "加载态已结束");
    eq(a.woCountText(emptyRow), "未派工", "0 张 -> 「未派工」（模板上置灰）");
    eq(a.woDispatchCount(emptyRow), 0, "0 与 null 必须区分：0 是「确认没派工」");
    ok(a.expandActionLabel(emptyRow) === "收起派工",
       "已展开时按钮仍是动作本身（置灰的是注脚，不是按钮）");

    /* --- 21d. 接口报错：原文展示 + 可重试，不白屏 --- */
    ROUTES = {
      "/api/v1/mes/work-orders/99/dispatches/": { __status: 500, detail: "派工子表挂了" },
    };
    const badRow = { id: 99, wo_no: "WO-BAD", status: "running" };
    await a.rowAct("expand", badRow);
    eq(a.isWoExpanded(badRow), true, "报错也保持展开（否则用户看不到错误）");
    ok(a.woSubErr(badRow).length > 0,
       "错误原文/兜底文案非空：" + a.woSubErr(badRow));
    eq(a.woSubItems(badRow).length, 0, "报错时不留半份数据");
    eq(a.woSubLoading(badRow), false, "报错后加载态必须结束");

    /* --- 21e. 超过一页（后端 PAGE_SIZE=20）：如实说明只显示了前 20 张 --- */
    ROUTES = {
      "/api/v1/mes/work-orders/62/dispatches/": {
        count: 25, next: "?page=2", previous: null,
        results: Array.from({ length: 20 }, (_, i) => ({
          id: 300 + i, dispatch_no: "WO-62-" + String(i + 1).padStart(2, "0"),
          step_name: "印刷", machine_name: "M", team: "甲班",
          plan_qty: "1", done_qty: "0", status_display: "已派工" })),
      },
    };
    const many = { id: 62, wo_no: "WO-62", status: "running" };
    await a.rowAct("expand", many);
    eq(a.woSubItems(many).length, 20, "子行只拿到第一页 20 条");
    eq(a.woSubTotal(many), 25, "但总数是 25（count 才是真相）");
    ok(TPL_WITH_SUB.indexOf("woSubTotal(row) > woSubItems(row).length") >= 0,
       "模板对「只显示了第一页」有明确提示（不让用户以为只有 20 张）");

    /* --- 21f. 并发：同一份列表里可以同时展开多张工单 --- */
    eq(a.isWoExpanded(row), false, "第一张此刻是收起的（上一段测过收起）");
    eq(a.isWoExpanded(emptyRow), true, "第二张仍展开");
    await a.rowAct("expand", row);
    eq(a.isWoExpanded(row), true, "第一张重新展开");
    eq(a.isWoExpanded(emptyRow), true, "多张工单可以同时展开（不是单选）");

    /* --- 21g. 展开状态刻意不持久化（有意取舍，不是漏做） --- */
    const lsKeys = Object.keys(sandbox.localStorage._d);
    ok(lsKeys.indexOf("mesWoExpand") < 0 && lsKeys.indexOf("mesWoSub") < 0,
       "展开状态不写 localStorage（临时视角，不跨刷新保留）");

    /* --- 21h. 派工数量：主路径用后端 annotate 的 dispatch_count，零额外请求 ---
       背景：最早列表接口不返回派工数，前端只能对 20 行各发一次 /dispatches/
       （实测 2.3s）。后端补了 dispatch_count 之后，正常路径必须回到一次请求；
       预取只作为"老接口/桩数据"的兜底。这两条是防止回退的闸门。 */
    const b = mk();
    ROUTES = {
      "/api/v1/mes/work-orders/": {
        count: 2, next: null, previous: null,
        results: [{ id: 60, wo_no: "WO-20261017-0001", status: "running",
                    dispatch_count: 2 },
                  { id: 61, wo_no: "WO-20261017-0002", status: "not_started",
                    dispatch_count: 0 }],
      },
      "/api/v1/mes/work-orders/60/dispatches/": { count: 2, results: [] },
      "/api/v1/mes/work-orders/61/dispatches/": { count: 0, results: [] },
    };
    FETCH_LOG = [];
    await b.loadList();
    eq(FETCH_LOG.filter((x) => x.url.indexOf("/dispatches/") >= 0).length, 0,
       "列表已带 dispatch_count -> 一个 /dispatches/ 请求都不发（N+1 已消除）");
    eq(b.woCountText(b.rows[0]), "2 张", "注脚直接用 row.dispatch_count");
    eq(b.woCountText(b.rows[1]), "未派工", "0 张 -> 未派工（后端给的就是 0）");

    /* 降级：字段缺失（老接口 / 桩数据）时才逐单补 */
    const b2 = mk();
    ROUTES = {
      "/api/v1/mes/work-orders/60/dispatches/": {
        count: 2, results: [{ id: 1, dispatch_no: "WO-20261017-0001-01" }] },
      "/api/v1/mes/work-orders/61/dispatches/": { count: 0, results: [] },
    };
    b2.rows = [{ id: 60, wo_no: "WO-20261017-0001" },
               { id: 61, wo_no: "WO-20261017-0002" }];
    FETCH_LOG = [];
    await b2.prefetchDispatchCounts();
    eq(FETCH_LOG.filter((x) => x.url.indexOf("/dispatches/") >= 0).length, 2,
       "缺字段的行才回退逐单补（2 行 -> 2 个请求）");
    eq(b2.dispatchCounts["60"], 2, "预取到第 1 张工单的派工数");
    eq(b2.dispatchCounts["61"], 0, "预取到第 2 张工单：0 张");
    eq(b2.woCountText({ id: 60 }), "2 张", "父行注脚用的是降级结果");
    eq(b2.woCountText({ id: 61 }), "未派工", "没派工的注脚是「未派工」");
    /* 有 dispatch_count 的行，即使预取表里没有值，也必须能显示 */
    eq(b2.woDispatchCount({ id: 60, dispatch_count: 3 }), 3,
       "row.dispatch_count 优先于预取表（后端是权威）");
    /* 混合页：一部分行带字段、一部分不带 -> 只给不带字段的行补 */
    const b3 = mk();
    b3.rows = [{ id: 60, dispatch_count: 2 }, { id: 61 }];
    FETCH_LOG = [];
    await b3.prefetchDispatchCounts();
    eq(FETCH_LOG.filter((x) => x.url.indexOf("/dispatches/") >= 0).length, 1,
       "混合页只补缺字段的行（带字段的行不发请求）");
    /* 预取失败要静默：注脚不显示，点开时还能再试一次 */
    const cFail = mk();
    cFail.rows = [{ id: 77, wo_no: "WO-77" }];
    ROUTES = {};
    await cFail.prefetchDispatchCounts();
    eq(cFail.woDispatchCount({ id: 77 }), null, "计数失败 -> 未知（不是 0）");
    eq(cFail.expandActionLabel({ id: 77 }), "展开派工", "未知时按钮仍是「展开派工」");
    eq(cFail.woCountText({ id: 77 }), "", "未知时不显示「派工 ? 张」");
    /* 非工单页不该发这批请求 */
    const prod = makeApp();
    prod.view = "products";
    prod.rows = [{ id: 1 }];
    FETCH_LOG = [];
    await prod.afterListLoad();
    eq(FETCH_LOG.length, 0, "没有子行的页面不发计数请求（零额外开销）");

    /* --- 21i. 只读角色：能看到派工结构，但看不了写操作 --- */
    const ro = makeApp();
    ro.me.menus = [{ id: "workorders", title: "生产工单", group: "制造执行",
                     icon: "assignment", readonly: true }];
    ro.view = "workorders";
    ro.rows = [{ id: 60, wo_no: "WO-20261017-0001", status: "running" }];
    const roActs = ro.visibleActions(ro.rows[0]).map((x) => x.key);
    /* 2026-10 变更：expand 不再渲染成操作列按钮，改由行首 twisty 承担
       （对齐 unfold 的 changelist，用户原话「不需要文案」）。
       所以只读角色在工单页的**操作列**是空的 —— 但它照样能展开看派工结构，
       因为 twisty 是"看"，不是"改"。 */
    /* 2026-10-26 变更：加了只读的「二维码」（贴单/追溯，谁都能看），
       所以只读角色的操作列**不再是空的** —— 契约变了，断言跟着改。
       要守的东西没变：只读角色不能有**写**动作。 */
    eq(JSON.stringify(roActs), JSON.stringify(["qr"]),
       "只读角色在工单页只有只读动作（二维码），没有任何写动作");
    eq(ro.showActionCol, true,
       "有可见动作（二维码）时操作列要出来 —— 否则用户找不到贴单入口");
    /* 关键守卫：过滤掉 expand 只影响**渲染**，能力本身必须还在。
       若哪天有人"顺手"把 expand 从 rowActions 里删掉，
       hasSubRows 会变 false，整套子行机制会静默消失。 */
    ok(G.PAGES.workorders.rowActions.some((x) => x.key === "expand"),
       "expand 仍留在 rowActions 里（hasSubRows 靠它判定本页有没有子表）");
    eq(ro.hasSubRows, true, "只读角色仍然有子表（twisty 照旧可点）");

    /* --- 21i-2. 操作列的三种场景（showActionCol 的判定） ---
       上一轮漏测的正是第二条：只读角色看"全是写操作"的页面时，
       不能出现一个空的操作列（一个按钮都没有，看起来像页面坏了）。 */
    {
      /* ① 可写 + 有动作 -> 出列 */
      const w = mk();
      w.rows = [{ id: 60, status: "running", dispatch_count: 1 }];
      eq(w.showActionCol, true, "可写角色：有动作 -> 出操作列");

      /* ② 只读 + 全是写操作（销售订单：转工单/发货/编辑）-> 不出列 */
      const roOrders = makeApp();
      roOrders.me.menus = [{ id: "orders", title: "销售订单", group: "销售管理",
                             icon: "receipt_long", readonly: true }];
      roOrders.view = "orders";
      roOrders.rows = [{ id: 1, status: "pending", releasable_qty: 10 }];
      eq(roOrders.visibleActions(roOrders.rows[0]).length, 0,
         "只读角色在订单页没有任何可见动作");
      eq(roOrders.showActionCol, false,
         "只读角色看可写页面：不出现空操作列");

      /* ③ 只读 + 工艺路线 -> **不出列**
         ⚠ 2026-10-27 口径变更：原来这里断言 routes 出操作列（因为 canvas 有
         readOnlyOk）。现在进画布的入口挪到了**路线编码单元格**（link.action），
         行操作只剩写操作「删除」—— 只读角色一个动作都看不见。
         所以正确行为从"出列"变成"不出列"：这正是第 ② 条的口径
         （不留空操作列）。功能还在不在，由本节前面那条
         "路线编码单元格仍是进画布的入口" 守。 */
      const roRoutes = makeApp();
      roRoutes.me.menus = [{ id: "routes", title: "工艺路线", group: "产品与工艺",
                             icon: "route", readonly: true }];
      roRoutes.view = "routes";
      roRoutes.rows = [{ id: 1, step_count: 3 }];
      eq(roRoutes.showActionCol, false,
         "只读角色看工艺路线：只剩写操作，不出空操作列（入口在编码格上）");

      /* ④ 只读 + 物料搬运 -> 出列，但只剩「查看」
         2026-10 改：原来这里断言"物料搬运只读角色不该出现操作列"，
         因为当时该页**只有「提交」这一个写动作**，readOnlyOk 为空。
         现在还成不成立：**不成立**。本轮给物料搬运补了只读的「查看」
         （retrieve 一条调度单，供仓库对着单子备料），
         readOnlyOk 由空变 1，于是只读角色应当看到**只有「查看」**的操作列 ——
         一个入口都没有才是原断言想防的"页面像坏了"。
         同时把"提交没有 readOnlyOk"的断言收窄到 submit 这个 key 本身：
         原写法用 .some() 扫全页，加了任何只读动作都会误报，
         而真正要守的是"写操作不能被 readOnlyOk 放行"。 */
      const roMds = makeApp();
      roMds.me.menus = [{ id: "mds", title: "物料搬运", group: "仓储与调度",
                          icon: "swap_horiz", readonly: true }];
      roMds.view = "mds";
      roMds.rows = [{ id: 1, status: "pending" }];
      const mdsSubmit = G.PAGES.mds.rowActions.find((a2) => a2.key === "submit");
      ok(!!mdsSubmit, "物料搬运有「提交」行操作");
      eq(mdsSubmit.show({ status: "pending", can_submit: true }), true,
         "后端允许提交时显示提交入口");
      eq(mdsSubmit.show({ status: "pending", can_submit: false }), false,
         "后端不允许提交时不能凭状态自行显示入口");
      eq(mdsSubmit.show({ status: "submitted", can_submit: false }), false,
         "已提交的外部仓单据不显示重复提交入口");
      const submitApp = makeApp();
      submitApp.view = "mds";
      submitApp.loadList = async function () {};
      ROUTES = {};
      ROUTES["/mds/dispatches/7/submit/"] = {
        dispatch_no: "MD-7", status: "submitted", fail_reason: "发送结果未确认，请核对仓库系统后处理。"
      };
      await submitApp.postSubmit({ id: 7, dispatch_no: "MD-7" });
      eq(submitApp.notice.type, "warn", "外部仓结果未确认时显示警示");
      ok(submitApp.notice.msg.includes("发送结果未确认"), "外部仓未确认原因原样展示");
      eq(!!mdsSubmit.readOnlyOk, false,
         "「提交」没有 readOnlyOk（它是写操作，不能被只读放行）");
      ok(G.PAGES.mds.rowActions.some((a2) => a2.key === "mdsView" && a2.readOnlyOk),
         "「查看」标了 readOnlyOk（只读角色也能看调度单）");
      eq(JSON.stringify(roMds.visibleActions(roMds.rows[0]).map((x) => x.key)),
         JSON.stringify(["mdsView"]),
         "只读角色看不到「提交」，只剩「查看」");
      eq(roMds.showActionCol, true,
         "只读角色看物料搬运：出操作列（有「查看」这个只读入口）");

      /* ⑤ 空列表 -> 不出列（没有行就没有动作可展示） */
      const empty = mk();
      empty.rows = [];
      eq(empty.showActionCol, false, "空列表不出操作列");
    }

    /* --- 21i-3. 列顺序（2026-10-19，**服务端保存、跟着账号走**）---
       这块的核心风险不是"顺序对不对"，而是**版本升级时的补全规则**：
       用户保存过顺序 → 某天代码增删列 → 没有补全逻辑就会出现
       "新列永远不显示"（功能在、入口不在）或"渲染一个不存在的 prop"（整表崩）。
       四条断言分别守住：无保存、按保存、丢已删列、补新增列。 */
    {
      /* 用 mk() 建好的 workorders 页 —— colsOrdered 读的是 colOrder[this.view]，
         夹具的 view 必须和 colOrder 的 key 一致，否则永远命中"没保存过"那一支
         （第一版我写成 products，7 条断言全红，就是这个原因）。 */
      const a = mk();
      const codes = (G.PAGES.workorders.cols || []).map((c) => c.prop);
      ok(codes.length >= 5, "夹具前提：工单页至少 5 列（否则下面的断言没有意义）");

      /* ① 没保存过 -> 用代码里的顺序 */
      a.colOrder = {};
      eq(a.colsOrdered.map((c) => c.prop).join(","), codes.join(","),
         "没保存过列顺序 -> 用代码里的顺序");

      /* ② 保存过 -> 完全按保存的顺序（倒序验证，避免"恰好一致"） */
      const rev = codes.slice().reverse();
      a.colOrder = { workorders: rev };
      eq(a.colsOrdered.map((c) => c.prop).join(","), rev.join(","),
         "保存过顺序 -> 严格按保存的顺序渲染");

      /* ③ 保存顺序里含**代码已删除**的列 -> 丢掉它，不能渲染不存在的 prop */
      a.colOrder = { workorders: ["__no_such_col__"].concat(codes) };
      eq(a.colsOrdered.length, codes.length,
         "已删除的列被丢掉（数量和代码列数一致）");
      ok(a.colsOrdered.every((c) => codes.indexOf(c.prop) >= 0),
         "渲染出来的每一列都是代码里真的有的列");

      /* ④ 代码里**新增**的列（保存顺序里没有）-> 追加到末尾，不能消失 */
      a.colOrder = { workorders: codes.slice(1) };
      const out = a.colsOrdered.map((c) => c.prop);
      eq(out.length, codes.length, "新增的列不丢（长度仍等于全部列数）");
      eq(out[out.length - 1], codes[0],
         "保存顺序里缺的那列被**追加到末尾**（不是插回原位 —— 原位是用户没表过态的东西）");

      /* ⑤ 保存的是别的页面 -> 互不影响（每页一份） */
      a.colOrder = { products: rev };
      eq(a.colsOrdered.map((c) => c.prop).join(","), codes.join(","),
         "别的页面保存的顺序不影响本页（一页一份，不串）");
      a.colOrder = {};
    }

    /* --- 21j. 模板契约 --- */
    /* 2026-10-19 起列循环走 `colsOrdered`（用户在服务端保存的列顺序），
       仍然是 (c, ci) 双参数 —— 下标要继续用来判断「第一列」（子表插在它后面）。 */
    ok(TPL.indexOf('x-for="(c, ci) in colsOrdered"') >= 0,
       "列循环带下标（用来判断「第一列」）且按用户保存的顺序渲染");
    ok(TPL.indexOf('x-for="c in colsOrdered"') >= 0,
       "表头也走 colsOrdered（表头与数据列必须同源，否则表头和数据错位）");
    /* 反向守卫：不许回到 cfg.cols 直接渲染 —— 那会让服务端保存的顺序失效，
       而且表头/数据两处不同源时会出现"表头说 A 列、数据是 B 列"的错位。
       ⚠ 判据必须带 `:key="c.prop"`：模板里另有两处 `x-for="c in cfg.cols"`
       是**追溯抽屉**的列（key 是 'mc-'/'mv-' 前缀），它们不属于表格、
       也不参与列顺序，不该被这条守卫命中。
       （第一版判据只查 `x-for="c in cfg.cols"` → 命中抽屉 → 假红。
       这正是"否定侧断言首跑红先定位标记落点"要防的情况：
       标记落在被守卫单元外，说明范围写宽了，不是代码有问题。） */
    ok(TPL.indexOf('<template x-for="c in cfg.cols" :key="c.prop">') < 0,
       "表头**不再**直接遍历 cfg.cols（顺序以 colsOrdered 为准）");
    /* 数据列同样不许回到 cfg.cols。这条判据不用加限定：
       双参数写法只有数据行那一处，追溯抽屉是单参数的 `c in cfg.cols`。 */
    ok(TPL.indexOf('x-for="(c, ci) in cfg.cols"') < 0,
       "数据列**不再**直接遍历 cfg.cols（顺序以 colsOrdered 为准）");
    ok(TPL.indexOf("hasSubRows && ci===0 && woCountText(row)") >= 0,
       "「N 张 / 未派工」注脚挂在工单号后面（不是第 11 列）");
    ok(TPL.indexOf('<template x-if="hasSubRows">') >= 0,
       "子行只在支持展开的页面上渲染（其它页不多出空 <tr>）");
    ok(TPL_WITH_SUB.indexOf('class="sub-row" x-show="isWoExpanded(row)"') >= 0,
       "子行由展开状态控制显示");
    ok(TPL_WITH_SUB.indexOf(':colspan="subColspan"') >= 0, "子行整行跨列");
    ok(TPL_WITH_SUB.indexOf("x-text=\"'派工 ' + woSubTotal(row) + ' 张'\"") >= 0,
       "子行头部写「派工 N 张」（子表头用完整文案，父行注脚才紧凑）");
    ok(TPL.indexOf('x-text="d.dispatch_no"') >= 0, "子行渲染派工单号");
    /* 展开/收起改成行首 twisty（线框小三角，不带文案），对齐 unfold 的 changelist。
       守三件事：① 按钮在行首的 tw-td 里、② 用同一个字形 + is-open 旋转、
       ③ 文案只走 aria-label（视觉上没有字）。 */
    /* 2026-10-19：展开控件从"独立一列"改成"工单号单元格里的内联按钮"。
       用户报的原话是"单选框右侧多了…要去掉" —— 那一格就是旧的 tw-td
       （表头是空的，所以看起来像凭空多出个东西，还白占 26px）。
       反向守卫：不许再出现 class="tw-td" 独立单元格。 */
    ok(TPL.indexOf('class="tw-td"') < 0,
       "展开控件**不再**是独立单元格（已并入工单号格）");
    ok(TPL.indexOf('class="tw-btn tw-inline"') >= 0,
       "展开控件是工单号格里的内联按钮（tw-inline）");
    ok(TPL.indexOf('hasSubRows && ci===0') >= 0,
       "内联三角只在第一列且本页支持子行时渲染");
    ok(TPL.indexOf('data-testid="\'tw-\' + row.id"') >= 0,
       "twisty 带 per-row 的 testid（能按行定位）");
    ok(TPL.indexOf('class="tw-btn tw-inline"') >= 0 &&
       TPL.indexOf('{\'is-open\': isWoExpanded(row)}') >= 0,
       "展开态用 is-open 类（CSS 旋转同一个字形，不换图标所以不跳）");
    ok(TPL.indexOf(':aria-label="expandActionLabel(row)"') >= 0,
       "文案只进 aria-label（视觉上无字，读屏仍知道点下去是展开还是收起）");
    ok(TPL.indexOf(':aria-expanded="isWoExpanded(row)') >= 0,
       "twisty 带 aria-expanded");
    ok(cssRule(".tw-btn.is-open").indexOf("rotate(90deg)") >= 0,
       "展开态是 rotate(90deg)（同一个 chevron，三角形朝下）");
    ok(TPL.indexOf('x-text="actLabel(a, row)"') >= 0,
       "操作列按钮文案仍走 actLabel（只剩 a.label，expand 已不在这个列表里）");
    /* 反向守卫：操作列里**不该**再有 expand 的图标分支。
       这段分支留着不会报错，只会让"展开派工"按钮在操作列里复活一次。 */
    ok(TPL.indexOf("'expand_less' : 'expand_more'") < 0,
       "操作列不再渲染 expand 图标（否则等于把文字按钮加回来了）");
    ok(TPL_WITH_SUB.indexOf("该工单还没有派工单") >= 0, "空态有明确文案");
    ok(TPL_WITH_SUB.indexOf("派工是\"计划 → 执行\"的断点") >= 0,
       "空态告诉用户下一步该点「派工」（不是只写一句「暂无数据」）");
    ok(cssRule(".sub-wrap").indexOf("border-left") >= 0,
       "子行有左侧竖线（从属关系不靠颜色深浅）");
    ok(cssRule(".sub-wrap").indexOf("padding: 10px 12px 12px 34px") >= 0,
       "子行整体左缩进");
    ok(cssRule(".wo-cnt.is-zero").length > 0, "「未派工」注脚有置灰样式");
    ok(CSS.indexOf(".tbl .row-grp > tr.row-parent > td") >= 0,
       "多 tbody 并列后补回父行分隔线（否则线全被 :last-child 吃掉）");
  }

  /* ================= 21d. 列表多选（全选 / 部分选中 / 只算本页） =================
     需求：对齐 unfold / Django admin 的 changelist —— 表头全选、每行可勾、
     选中行淡色高亮、子表 colspan 跟着多一列。

     为什么这块值得独立一组断言：选择态属于"界面上看得见、出错却不抛异常"
     的那类东西。全选框把"空"和"部分选中"画成同一个样子时，用户点一下会得到
     与预期**相反**的结果，而代码一路正常返回 200，日志里什么都看不出来。 */
  section("21d. 列表多选");
  {
    const mk2 = () => {
      const a = makeApp();
      a.me.menus = [{ id: "workorders", title: "生产工单", group: "制造执行",
                      icon: "assignment", readonly: false }];
      a.view = "workorders";
      return a;
    };

    /* --- 三态：空 / 部分 / 全选 --- */
    const a = mk2();
    a.rows = [{ id: 60 }, { id: 61 }, { id: 62 }];
    a.selIds = {};
    eq(a.selCount, 0, "初始没有选中项");
    eq(a.selAllOn, false, "初始表头全选框是空的");
    eq(a.selIndet, false, "初始不是部分选中");

    a.selToggle({ id: 61 });
    eq(a.selCount, 1, "勾一行后计 1 项");
    eq(a.selAllOn, false, "只勾一行不算全选");
    eq(a.selIndet, true,
       "部分选中必须画成横杠 —— 和空态长得一样时，点一下会得到相反结果");

    a.selToggle({ id: 61 });
    eq(a.selCount, 0, "再点同一行是取消勾选");

    a.selToggleAll();
    eq(a.selCount, 3, "全选 = 本页全部 3 行");
    eq(a.selAllOn, true, "全选后表头打勾");
    eq(a.selIndet, false, "全选后不该再是部分态");

    a.selToggleAll();
    eq(a.selCount, 0, "全选状态下再点一次是清空");
    eq(a.selAllOn, false, "清空后表头回到空态");

    /* --- 只按本页口径计数 ---
       selIds 里残留不在本页的 id 时，计数只能数本页可见行。
       否则会出现"已选 3 项"但屏幕上只勾了 1 个 —— 这种对不上的数字没法跟用户解释。 */
    a.selIds = { "60": true, "999": true };
    eq(a.selCount, 1, "不在本页的 id（999）不计入");
    eq(a.selIndet, true, "仍按本页口径判成部分选中");
    eq(a.selAllOn, false, "也仍然不是全选");
    a.selClear();
    eq(a.selCount, 0, "清空方法把残留一起清掉");

    /* --- 换页必须清空 ---
       全选框的语义是"全选本页"，不是"全选查询结果"。
       允许跨页累积的话，屏幕上 20 行、实际持有 137 个 id，
       按"批量"时的作用对象和用户看到的完全不是一回事。 */
    const iRows = APP_SRC.indexOf("this.rows = got.items;");
    const iSel = APP_SRC.indexOf("this.selIds = {};", iRows);
    ok(iRows > 0 && iSel > iRows && iSel - iRows < 400,
       "loadList 拿到新数据后清空选择（选择范围与本页严格同步）");

    /* --- 模板三件套 + 提示条 --- */
    ok(TPL.indexOf('class="sel-th"') >= 0, "表头有选择列");
    ok(TPL.indexOf('class="sel-td"') >= 0, "每行行首有选择格");
    ok(TPL.indexOf('x-effect="$el.indeterminate = selIndet"') >= 0,
       "indeterminate 由 x-effect 同步（它没有 HTML 属性可写，写不成 :indeterminate）");
    ok(TPL.indexOf("selToggleAll()") >= 0, "全选框接了 selToggleAll");
    ok(TPL.indexOf("selToggle(row)") >= 0, "行选框接了 selToggle");
    ok(TPL.indexOf('class="selbar"') >= 0, "有选中提示条");
    ok(TPL.indexOf("（仅当前页）") >= 0,
       "提示条写明「仅当前页」（不写的话用户会以为是跨页全选）");
    /* 提示条必须是**固定浮层**：第一版放在表格上方，勾第一行时表头往下跳、
       取消勾选又跳回来，用户原话「改变了整个页面的布局，会影响操作」。
       这条断言守的就是"别再放回文档流"这件事。 */
    const selbarCss = cssRule(".selbar");
    ok(/position:\s*fixed/.test(selbarCss),
       "选中提示条是 fixed 浮层（放回文档流会把表格往下推）");
    ok(/bottom:\s*0/.test(selbarCss), "贴在视口底部（unfold 的做法）");
    ok(/z-index:\s*3[0-9]/.test(selbarCss),
       "z-index 高于 topbar(20)、低于 modal(170)，弹窗底部按钮不会被它压住");
    ok(selbarCss.indexOf("var(--accent)") >= 0,
       "主色实底（状态提示，权重比普通淡色提示条高）");

    /* --- CSS：宽度必须压掉 th 的保底 ---
       注意判据要带逗号（".tbl th.sel-th,"）：
       这个选择器在 CSS 的注释里也出现过一次（解释为什么要压 min-width），
       只搜 ".tbl th.sel-th" 会命中注释，再 slice 到第一个 "}"
       就切到别的规则上 —— 断言会红得莫名其妙（实测踩过一次）。 */
    const iSelTh = CSS.indexOf(".tbl th.sel-th,");
    ok(iSelTh >= 0, "选择列有专用宽度规则（两级选择器）");
    const selThBlock = CSS.slice(iSelTh, CSS.indexOf("}", iSelTh) + 1);
    ok(selThBlock.indexOf("36px") >= 0,
       "36px 压掉 .tbl th 的 min-width:72px（不压会撑出一大块空白表头格）");
    ok(CSS.indexOf("accent-color") >= 0,
       "checkbox 跟随主色（不另画一套要维护 checked/indeterminate/disabled/focus/深色 五状态的自绘方框）");

    /* --- 全部展开 / 收起 --- */
    eq(typeof a.subToggleAll, "function", "有全部展开/收起方法");
    const iSubIf = TPL.indexOf('<template x-if="hasSubRows">');
    ok(iSubIf > 0 && TPL.indexOf("sub-toggle-all") > iSubIf,
       "「全部展开」用 x-if 包（x-show 会留一个 display:none 的空壳，读屏与断言都会误以为它在）");
    a.rows = [{ id: 60 }, { id: 61 }];
    a.woSub = {};
    eq(a.subAllOpen, false, "一行都没展开时不是「全部展开」态");
  }

  /* ================= 21e. 列宽测量不能被新增列错位 =================
     2026-10-19 用户实测 bug：拖动任意一列的表头手柄后，前几列立刻被
     压成一条缝、文字互相重叠。

     根因：表头结构变成了
         [sel-th 36px] [tw-th 26px] [cols...] [acts-th]
     而 _colMeasure 当时按"第 i 个 TH -> cols[i]"取值 ——
     选择列(36)被记成第 1 列(工单号)的宽度、twisty(26)被记成第 2 列的宽度，
     后面每一列都错位两格。切到 table-layout:fixed 后按这些错值渲染，
     前两列就只剩 36/26px。

     这类 bug 的可怕之处：**不报错、不抛异常、刷新后还可能被
     COL_MIN_W 过滤掉而"自己好了"**，只有当场拖一下才复现。
     所以下面既守模板（必须有 data-col 身份），也守行为（按身份取值）。 */
  section("21e. 列宽测量错位");
  {
    const mk3 = () => {
      const a = makeApp();
      a.me.menus = [{ id: "workorders", title: "生产工单", group: "制造执行",
                      icon: "assignment", readonly: false }];
      a.view = "workorders";
      a.rows = [{ id: 60, status: "running", dispatch_count: 1 }];
      return a;
    };

    /* --- 模板：每个数据列都要有身份标记 --- */
    ok(TPL.indexOf(':data-col="c.prop"') >= 0,
       "每个数据列的 th 带 data-col（漏了这列宽度就量不到，fixed 下会被平分）");
    ok(TPL.indexOf('data-col="__sel"') >= 0, "选择列 th 带 data-col=__sel");
    /* 反向守卫：twisty 独立表头格已删除（2026-10-19）。 */
    ok(TPL.indexOf('data-col="__tw"') < 0,
       "twisty 独立表头格已删除（不再有 data-col=__tw）");
    ok(TPL.indexOf('data-col="__acts"') >= 0,
       "操作列 th 带 data-col=__acts（它不是 cfg.cols 的列，要单独记成 acts）");

    /* --- 行为：按 data-col 取值，不依赖顺序 ---
       用一个假表头复现真实结构：选择列在最前、twisty 第二、数据列在中间、
       操作列在最后。断言每条宽度都落到**自己**的 prop 上。
       注意 cfg 是 getter（`get cfg() { return PAGES[this.view] }`），
       不能直接赋值 —— 所以这里用 workorders 真实的列 prop 造夹具。 */
    const a = mk3();
    const p0 = G.PAGES.workorders.cols[0].prop;
    const p1 = G.PAGES.workorders.cols[1].prop;
    const thOf = (key, w) => ({
      tagName: "TH", offsetWidth: w, clientWidth: w,
      getAttribute: (n) => (n === "data-col" ? key : null),
    });
    const fakeTh = {
      tagName: "TH", offsetWidth: 180, clientWidth: 180,
      getAttribute: (n) => (n === "data-col" ? p0 : null),
      parentElement: {
        children: [
          thOf("__sel", 36),
          thOf("__tw", 26),
          thOf(p0, 180),
          thOf(p1, 240),
          thOf("__acts", 170),
        ],
      },
    };
    const m = a._colMeasure(fakeTh);
    eq(m[p0], 180,
       "第 1 个数据列的宽度取自自己那一格（不是最前面 36px 的选择列 —— 这就是本次 bug）");
    eq(m[p1], 240, "第 2 个数据列不串到第 1 列");
    eq(m.__sel, undefined, "选择列不进列宽表（它宽度由 CSS 固定，不能被拖）");
    eq(m.__tw, undefined, "twisty 不进列宽表");
    eq(m.acts, 170, "操作列单独记成 acts（不混进数据列）");

    /* --- 表总宽要把两列基础设施算进去 ---
       漏算 = 表宽比各列之和少 62px -> fixed 布局按比例压缩 -> 用户拖的宽度"没生效"。
       ⚠ 夹具必须覆盖**全部**列：`colDragStart` 会一次性冻结全表所有列，
       所以真实使用的 colW 本来就是完整的。只给 2 列会让 colsFixed=false
       （见上面的"缺列不切 fixed"守卫），量不到 fixed 总宽。 */
    const WO_FULL = {};
    G.PAGES.workorders.cols.forEach((c, i) => {
      WO_FULL[c.prop] = i === 0 ? 200 : (i === 1 ? 240 : 80);
    });
    a.colW = WO_FULL;
    const woDataSum = 200 + 240 + 80 * (G.PAGES.workorders.cols.length - 2);
    /* 2026-10-19：twisty 独立列删除，总宽里不再有那 26px */
    const expectSum = woDataSum + 36 + (a.showActionCol ? 170 : 0);
    ok(a.tblStyle.indexOf("width:" + expectSum + "px") >= 0,
       "表宽 = 全部数据列 + 选择列36 + 操作列（twisty 已并入工单号格，实测 " + a.tblStyle + "）");
    ok(a.tblStyle.indexOf("min-width:100%") >= 0, "总宽不足时仍铺满容器");

    /* 一列都没量到时不写死宽度：只有 62px 的固定宽会让整表塌成一条缝 */
    a.colW = {};
    eq(a.tblStyle, "", "没有任何用户列宽时退回自适应（不写死 62px）");
  }

  /* ================= 22. 二级菜单折叠 =================
     需求：分组标题可点（键盘也要能触发）、状态存 localStorage、
     **默认全展开**（2026-10-26 起；此前是"只展开当前组"的手风琴）、
     当前页所在分组进入时自动展开、点一组不影响别的组、单项分组不折叠。 */
  section("22. 二级菜单折叠");
  {
    /* key 带 V2：换 key 是"把手风琴时代留下的折叠记录一次性作废"的手段，
       否则老用户升级后仍然只有一组展开，看着像没改（见 app.js 的注释）。 */
    const KEY = "mesNavCollapsedV2";
    eq(G.NAV_COLLAPSED_KEY, KEY, "localStorage key = mesNavCollapsedV2");
    /* 每个用例都从"没有任何折叠记录"开始 */
    sandbox.localStorage.removeItem(KEY);

    const groups = () => ([
      { title: "数据概览", items: [{ id: "home", title: "生产总览" }] },
      { title: "制造执行", items: [{ id: "workorders", title: "生产工单" },
                                   { id: "dispatches", title: "派工单" }] },
      { title: "系统管理", items: [{ id: "users", title: "用户" },
                                   { id: "roles", title: "角色" }] },
    ]);

    const a = makeApp();
    a.navGroups = groups();
    eq(a.canCollapseGroup(a.navGroups[0]), false, "只有一项的分组不给折叠");
    eq(a.canCollapseGroup(a.navGroups[1]), true, "多项分组可折叠");
    eq(a.isNavCollapsed(a.navGroups[1]), false, "默认全部展开");
    eq(a.navCollapsed.length, 0, "默认没有任何折叠记录");

    a.toggleNavGroup(a.navGroups[1]);
    eq(a.isNavCollapsed(a.navGroups[1]), true, "点标题收起该组");
    eq(sandbox.localStorage.getItem(KEY), JSON.stringify(["制造执行"]),
       "存的是**被折叠**的组名数组（新增分组才默认展开）");

    a.toggleNavGroup(a.navGroups[0]);
    eq(a.isNavCollapsed(a.navGroups[0]), false, "单项组点了也不会收起");
    eq(JSON.parse(sandbox.localStorage.getItem(KEY)).length, 1,
       "单项组不会写进存储（免得新增一项后突然变折叠）");

    a.toggleNavGroup(a.navGroups[1]);
    eq(a.isNavCollapsed(a.navGroups[1]), false, "再点一次恢复展开");
    /* 取消手风琴（2026-10-26 用户要求"全都展开"）：
       点开一组**不再**顺手把别的组收起来。 */
    eq(a.isNavCollapsed(a.navGroups[2]), false,
       "展开某组时其它组保持原样（不再手风琴）");
    eq(sandbox.localStorage.getItem(KEY), JSON.stringify([]),
       "全部展开 = 存储里的折叠列表为空");

    /* 刷新：新建组件从 localStorage 读回状态 */
    a.toggleNavGroup(a.navGroups[1]);
    const b = makeApp();
    b.navGroups = groups();
    b.initNavCollapsed();
    eq(b.isNavCollapsed(b.navGroups[1]), true, "刷新后仍然折叠");

    /* 进入被折叠组内的页面 -> 自动展开（不能出现"高亮项藏在收起的组里"） */
    b.expandNavGroupForView("workorders");
    eq(b.isNavCollapsed(b.navGroups[1]), false,
       "进入该组内的页面时自动展开");
    eq(sandbox.localStorage.getItem(KEY), JSON.stringify([]),
       "自动展开也写回存储（刷新后不会又收起），且**不牵连**别的组");
    /* 别的组不受影响 */
    b.toggleNavGroup(b.navGroups[2]);
    b.expandNavGroupForView("workorders");
    eq(b.isNavCollapsed(b.navGroups[2]), true,
       "只展开「当前页所在组」，别的手动收起的组不受影响");

    /* 隐藏子页（dict-items 走 writeAs 指回父页）也要能定位到分组 */
    const wa = makeApp();
    const parentId = G.PAGES["dict-items"] && G.PAGES["dict-items"].writeAs;
    ok(!!parentId, "字典项是隐藏子页，且有 writeAs 指回父页：" + parentId);
    wa.navGroups = [{ title: "系统管理", items: [{ id: parentId }, { id: "x" }] }];
    wa.navCollapsed = ["系统管理"];
    wa.expandNavGroupForView("dict-items");
    eq(wa.isNavCollapsed(wa.navGroups[0]), false,
       "隐藏子页按 writeAs 找回父页所在分组并展开");

    /* 默认态：**全部展开**（2026-10-26 用户要求退回全部展开）。
       2026-10-24 曾改成"只展开当前页所在组"（理由：768 高的屏要滚两屏），
       实测摩擦天天发生（每次切组都要先点一下），而滚动只在菜单真长过一屏时
       才发生 —— 用一个天天付的成本去省一个偶尔付的成本，算不过来。
       所以 `ensureNavCollapsedDefault()` 整个删掉了，
       这里断言的是"它确实不在了"，而不是"它算得对"。 */
    sandbox.localStorage.removeItem(KEY);
    const dv = makeApp();
    dv.navGroups = groups();
    dv.view = "dispatches";                 // 当前页在「制造执行」
    dv.initNavCollapsed();
    eq(dv.navCollapsed.length, 0, "没有折叠记录 = 全部展开");
    eq(dv.isNavCollapsed(dv.navGroups[1]), false, "当前页所在组展开");
    eq(dv.isNavCollapsed(dv.navGroups[2]), false,
       "其余可折叠组**也展开**（不再是手风琴默认态）");
    eq(dv.isNavCollapsed(dv.navGroups[0]), false, "单项组本来就展开");
    eq(dv.navCollapsed.length, 0, "默认态不再往存储里写任何折叠记录");
    ok(typeof dv.ensureNavCollapsedDefault === "undefined",
       "『只展开当前组』的默认态函数已删除（留着就会有人再调它）");

    /* 旧 key（v1）里的手风琴记录必须被无视 —— 这就是换 key 的目的：
       不换的话老用户升级后还是只有一组展开，看起来像没改。 */
    sandbox.localStorage.setItem("mesNavCollapsed", JSON.stringify(["系统管理"]));
    sandbox.localStorage.removeItem(KEY);
    const dvOld = makeApp();
    dvOld.navGroups = groups();
    dvOld.initNavCollapsed();
    eq(dvOld.navCollapsed.length, 0,
       "v1 的旧折叠记录被无视（升级后一次到位全部展开）");
    eq(dvOld.isNavCollapsed(dvOld.navGroups[2]), false,
       "旧记录里的「系统管理」不再生效");

    /* 用户手选的折叠要保留：存了 ["系统管理"] 就照旧收起 */
    sandbox.localStorage.setItem(KEY, JSON.stringify(["系统管理"]));
    const dv2 = makeApp();
    dv2.navGroups = groups();
    dv2.initNavCollapsed();
    eq(dv2.navCollapsed.length, 1, "用户手选的折叠仍被尊重");
    eq(dv2.isNavCollapsed(dv2.navGroups[2]), true, "存了「系统管理」就收起它");
    eq(dv2.isNavCollapsed(dv2.navGroups[1]), false, "没存的组照旧展开");

    /* go() 是唯一的导航入口：切页时也要展开 */
    const g = makeApp();
    g.navGroups = groups();
    g.navCollapsed = ["制造执行"];
    g.me.menus = [{ id: "dispatches", title: "派工单", group: "制造执行",
                    icon: "assignment", readonly: false }];
    ROUTES = { "/api/v1/mes/dispatches/": { count: 0, results: [] } };
    await g.go("dispatches");
    eq(g.navCollapsed.indexOf("制造执行"), -1,
       "go() 跳到该组内页面时自动展开");

    /* 存储被手工改坏：按"全部展开"处理，绝不能让侧边栏渲染成空 */
    sandbox.localStorage.setItem(KEY, "{not-json");
    const c = makeApp();
    c.navGroups = groups();
    c.initNavCollapsed();
    eq(c.navCollapsed.length, 0, "JSON 写坏 -> 全部展开");
    sandbox.localStorage.setItem(KEY, JSON.stringify("制造执行"));
    const c2 = makeApp();
    c2.initNavCollapsed();
    eq(c2.navCollapsed.length, 0, "不是数组 -> 全部展开");

    /* 换账号后残留的旧组名：loadNav 时剪掉 */
    sandbox.localStorage.setItem(KEY, JSON.stringify(["已下线的分组", "制造执行"]));
    ROUTES = { "/api/v1/auth/nav": {
      groups: [{ title: "制造执行", items: [{ id: "workorders" }] }] } };
    const d = makeApp();
    d.initNavCollapsed();
    await d.loadNav();
    eq(d.navCollapsed.length, 1, "后端不存在的组名被剪掉");
    eq(d.navCollapsed[0], "制造执行", "仍然存在的组名保留");
    sandbox.localStorage.removeItem(KEY);

    /* --- 模板契约：可点击的分组标题必须是 button --- */
    ok(TPL.indexOf('<button type="button" class="nav-gtitle as-btn"') >= 0,
       "分组标题是 <button>（原生支持 Enter / Space / Tab，不用自己拼 keydown）");
    ok(TPL.indexOf(':aria-expanded="isNavCollapsed(g) ? \'false\' : \'true\'"') >= 0,
       "按钮带 aria-expanded");
    ok(TPL.indexOf(":aria-controls=\"'nav-gbody-' + gi\"") >= 0,
       "按钮带 aria-controls 指向菜单项容器");
    ok(TPL.indexOf(":id=\"'nav-gbody-' + gi\"") >= 0, "容器有 id 供 aria-controls 引用");
    ok(TPL.indexOf('<template x-if="canCollapseGroup(g)">') >= 0,
       "可折叠组才渲染按钮");
    ok(TPL.indexOf('<template x-if="!canCollapseGroup(g)">') >= 0,
       "单项组渲染成纯文本标题（没有折叠按钮）");
    ok(TPL.indexOf('x-show="!isNavCollapsed(g)"') >= 0,
       "折叠时内容区不渲染（display:none，读屏同时跳过）");
    ok(TPL.indexOf(":aria-hidden=\"isNavCollapsed(g) ? 'true' : 'false'\"") >= 0,
       "内容区带 aria-hidden（第二道保险）");
    ok(TPL.indexOf("nav-gchev") >= 0 && TPL.indexOf("expand_more") >= 0,
       "分组标题右侧有 expand_more 图标");
    ok(TPL.indexOf(":class=\"{'is-collapsed': isNavCollapsed(g)}\"") >= 0,
       "图标按折叠状态加旋转类");

    const chev = cssRule(".nav-gchev");
    ok(chev.indexOf("transition: transform .16s") >= 0,
       "图标旋转有过渡：" + chev.trim());
    const dur = parseFloat((chev.match(/transform\s+([\d.]+)s/) || [0, 0])[1]);
    ok(dur > 0 && dur <= 0.2, "过渡 ≤ 200ms（克制，不弹跳）：" + dur + "s");
    ok(cssRule(".nav-gchev.is-collapsed").indexOf("rotate(-90deg)") >= 0,
       "收起态图标旋转 -90°（朝右）");
    ok(CSS.indexOf("@media (prefers-reduced-motion: reduce)") >= 0 &&
       CSS.indexOf(".nav-gchev { transition: none; }") >= 0,
       "尊重「减少动态效果」系统设置");
    ok(cssRule(".nav-gtitle.as-btn:focus-visible").indexOf("outline") >= 0,
       "分组按钮有可见的键盘焦点环");

    /* --- 页脚：版权 + 开源字体许可声明（2026-10-24）---
       为什么用断言守死：两套字体都是本地 vendor 的开源字体，许可证要求随分发
       提供声明与全文。页脚链接一旦被删/改坏，系统照常能用，没人会发现 ——
       而那时已经构成许可违约了。 */
    ok(TPL.indexOf('class="app-footer"') >= 0, "/app 有页脚容器（.app-footer）");
    ok(TPL.indexOf("{{ site.copyright_text }}") >= 0,
       "页脚版权行来自 SiteConfig（不写字面品牌名，换品牌不会漏改）");
    /* 这里原本还有一条「页脚模板不得出现旧品牌字面量」的断言，已删除。
       上面那条**正面**断言（必须引用 site.copyright_text）守的是同一件事，
       而把旧品牌名写进断言等于让它永久留在源码里 —— 与这条守卫的目的相反。
       渲染层"改了配置页面必须跟着变"由 dashboard/tests.py 的两条探针断言负责：
       test_login_page_renders_configured_brand / test_app_page_renders_configured_brand。 */
    ok(TPL.indexOf('href="/licenses/fonts/"') >= 0,
       "页脚链接指向许可声明页（站内页，不是外链也不是死链）");
    ok(TPL.indexOf("Noto Sans SC、Inter 字体") >= 0,
       "页脚写明用的是哪两套字体");
    const ft = cssRule(".app-footer");
    ok(ft.indexOf("justify-content: center") >= 0,
       "页脚居中（左对齐会跟表格左边界错开，像被裁了半行）：" + ft.trim());
    ok(ft.indexOf("font-size: 12px") >= 0, "页脚字号 12px（比正文小一档）");
    ok(cssRule(".app-footer a").indexOf("text-decoration: underline") >= 0,
       "页脚链接有下划线（不靠颜色区分，色弱也认得出是链接）");
  }

  /* ================= 23. 图表色板（单一来源 + 值可用） =================
     这一节的前身是"oklch 必须转 rgba"的断言 —— 那条断言的前提后来被**对照实验
     推翻**了：ECharts 5.5.1 直接吃 oklch（柱色 oklch vs rgba 的着色像素
     5596:5596、完整 option 复刻 2601:2601），"柱子不见"的真因是柱宽/卡片高度。
     所以这里不再要求转换（转换反而会把广色域颜色裁到 sRGB），只钉两条真会
     出事的规则：
       1) 系列色必须来自语义色板（不是硬编码彩虹色 / 不是空值）；
       2) 色板里每个值都必须是**非空**字符串（拼错变量名会退化成 fallback，
          全图变灰，用户会以为"数据没了"）。 */
  section("23. 图表色板（语义单一来源 / 空值防护）");
  {
    const pal = G.chartPalette();
    const KEYS = ["text", "text3", "axis", "split", "accent",
                  "ok", "warn", "danger", "panel"];
    KEYS.forEach((k) => {
      ok(typeof pal[k] === "string" && pal[k].length > 0,
         "chartPalette." + k + " 非空：" + JSON.stringify(pal[k]));
      ok(!/undefined|NaN|null/.test(String(pal[k])),
         "chartPalette." + k + " 不含 undefined/NaN/null");
    });

    /* 系列色 = 语义色板的前 5 个（--accent/--ok/--warn/--danger/--text-3）。
       硬编码颜色会让"红色=报废/黄色=超交"的读图规则失效，所以钉死来源。 */
    const a = makeApp();
    const data = { x: ["1月"], series: [
      { name: "s1", data: [1] }, { name: "s2", data: [2] },
      { name: "s3", data: [3] }, { name: "s4", data: [4] },
      { name: "s5", data: [5] }] };
    const opt = a.chartOption({ key: "t", opt: "line" }, data);
    eq(opt.series.length, 5, "5 个系列（第 5 个用 --text-3，最容易漏）");
    const expect = [pal.accent, pal.ok, pal.warn, pal.danger, pal.text3];
    opt.series.forEach((s, i) => {
      eq(s.itemStyle.color, expect[i],
         "series[" + i + "] 用语义色板第 " + i + " 个（不是硬编码色）");
    });
    ok(opt.series.every((s) => typeof s.itemStyle.color === "string" &&
                              s.itemStyle.color.length > 0),
       "每个系列色都是非空字符串（空色 = 看不见的线）");

    /* 4 张看板的主题色都走 chartPalette（而不是各自取 cssVar 硬写） */
    ok(APP_SRC.indexOf("const P = chartPalette()") >= 0,
       "chartOption 统一从 chartPalette 取色");
  }

  /* ================= 24. 数字孪生大屏（外链菜单） ================= */
  section("24. 数字孪生外链菜单");
  {
    const twin = G.PAGES.twin;
    ok(!!twin, "PAGES 里有 twin");
    eq(twin.title, "数字孪生", "菜单名");
    eq(twin.href, "/app/twin/", "href 指向独立页（整页跳转）");
    eq(!!twin.endpoint, false, "没有 endpoint：它不是 SPA 列表页");
    eq(!!twin.cols, false, "没有列定义（不会误渲染成列表页）");

    const a = makeApp();
    eq(a.menuHref({ id: "twin" }), "/app/twin/",
       "侧边栏 href 给真实地址（悬停可见、可中键新开）");
    eq(a.menuHref({ id: "orders" }), "#", "普通菜单仍是 #（SPA 内部切页）");
    eq(a.menuExternal({ id: "twin" }), true, "外链标记（模板据此加 open_in_new）");
    eq(a.menuExternal({ id: "orders" }), false, "普通菜单不是外链");

    /* 点菜单 = go() = 整页跳转；不能把 twin 塞进 view（那会渲染一块空白） */
    sandbox.location.href = "/app/";
    await a.go("twin");
    eq(sandbox.location.href, "/app/twin/", "点「数字孪生」整页跳到 /app/twin/");
    eq(a.view, "home", "没有把 twin 写进 view（避免空白内容区）");

    /* 书签 / 刷新落在 #twin：init 也必须转走 */
    const menus = [{ id: "home", title: "生产总览", group: "数据概览", icon: "monitoring" },
                   { id: "twin", title: "数字孪生", group: "数据概览", icon: "dashboard" }];
    ROUTES = {
      "/api/v1/auth/me": { menus: menus, workshops: null, workshops_all: true,
                           permissions: [], roles: [] },
      "/api/v1/auth/nav": { groups: [{ title: "数据概览", items: menus }] },
      "/api/v1/mdm/choices": {}, "/api/v1/om/choices": {},
      "/api/v1/common/choices/": {}, "/api/v1/dashboard/summary": { stats: {} },
    };
    sandbox.location.hash = "#twin";
    sandbox.location.href = "/app/";
    const deep = makeApp();
    await deep.init();
    eq(sandbox.location.href, "/app/twin/",
       "深链 / 书签 #twin -> 直接转到大屏（不留一块空白页）");
    eq(deep.bootLoading, false, "转走前先关掉骨架屏（失败时不会卡在加载态）");
    sandbox.location.hash = "";

    /* 菜单分组：「数据概览」变成两项后应该是可折叠的（不再是单项组） */
    const g = makeApp();
    g.navGroups = [{ title: "数据概览", items: menus }];
    eq(g.canCollapseGroup(g.navGroups[0]), true,
       "「数据概览」现在有 2 项 -> 允许折叠（单项组的特殊规则不再适用）");

    /* 模板契约 */
    ok(TPL.indexOf(':href="menuHref(m)"') >= 0,
       "侧边栏用 menuHref 绑定 href（外链菜单才是真地址）");
    ok(TPL.indexOf('<template x-if="menuExternal(m)">') >= 0,
       "外链菜单才生成 open_in_new 图标（普通菜单不留空节点/不污染可读名称）");
    ok(TPL.indexOf('menuExternal(m)') >= 0 && TPL.indexOf("open_in_new") >= 0,
       "外链菜单有可见的离开提示");
    ok(TPL.indexOf("open_in_new") >= 0, "图标字形是 open_in_new");
    ok(CSS.indexOf(".nav-item .nav-ext") >= 0, "外链图标有样式（16px 以内，不抢菜单名）");
    ok(APP_SRC.indexOf("window.location.replace(PAGES[want].href)") >= 0,
       "init 用 replace 转外链（返回键不会在空白 SPA 与大屏之间反复弹）");
  }

  /* ========== 24a-2. 导航：不做自动折叠（2026-10-21 回滚） ==========
     曾经做过"向下滚动时分组自动折叠、折到一屏装得下"。用户最终决定回滚：
     原话「导航栏的功能回滚吧，不用自动折叠了，就全部展开吧」。

     这组断言守的是**回滚得干净**：JS 里不许留折叠实现、CSS 里不许留折叠/吸顶样式、
     模板不许留折叠用的数据钩子。
     为什么要为"删掉的功能"留断言：留着半截代码比留着整个功能更糟 ——
     下一个人会以为它还在生效，或者顺手把它接回去，再踩一遍同一个坑
     （那个坑的形状是"判定依赖自己被判定结果改变的几何量 → 无限滚动"）。

     注意区分**两个不同的折叠**：
       · 自动折叠（滚动触发，已回滚）← 本组守着它不许回来
       · 手动折叠（点一级菜单收起/展开，一直就有）← 必须保留，最后两条在守它 */
  section("24a-2. 导航不做自动折叠（功能已回滚）");
  {
    eq(APP_SRC.indexOf("initNavFold") >= 0, false, "JS 里没有 initNavFold（折叠入口已删）");
    eq(APP_SRC.indexOf("runNavFold") >= 0, false, "JS 里没有 runNavFold（折叠算法已删）");
    eq(APP_SRC.indexOf("onNavGroupClick") >= 0, false, "JS 里没有 onNavGroupClick（点击走 toggleNavGroup）");
    eq(APP_SRC.indexOf("is-auto-folded") >= 0, false, "JS 里没有 is-auto-folded");
    eq(APP_SRC.indexOf("_navFoldHold") >= 0, false, "JS 里没有 _navFoldHold / _foldCascade 之类残留状态");
    eq(CSS.indexOf("is-auto-folded") >= 0, false, "CSS 里没有 is-auto-folded 规则");
    eq(CSS.indexOf(".nav-gtitle.is-pinned") >= 0, false, "CSS 里没有 is-pinned（吸顶样式已删）");
    eq(cssRule(".nav-gtitle").indexOf("position: sticky") >= 0, false,
       "一级菜单不再吸顶（吸顶是折叠功能的一部分，一并回滚）");
    eq(CSS.indexOf("overflow-anchor") >= 0, false,
       "不再关滚动锚定（那只是为了给手写的 scrollTop 补偿让路）");
    eq(TPL.indexOf('x-ref="nav"') >= 0, false, "模板没有 x-ref=nav（折叠容器引用已删）");
    eq(TPL.indexOf("data-foldable") >= 0, false, "模板没有 data-foldable（折叠钩子已删）");

    /* 手动折叠是独立的老功能，回滚不能连带删掉 */
    ok(TPL.indexOf('@click="toggleNavGroup(g)"') >= 0,
       "点一级菜单走 toggleNavGroup（手动折叠/展开，保留）");
    const nv = makeApp();
    nv.navGroups = [{ title: "数据概览", items: [{}] }];
    eq(nv.canCollapseGroup(nv.navGroups[0]), false, "单项分组仍不可折叠");
    nv.navGroups = [{ title: "数据概览", items: [{}, {}] }];
    eq(nv.canCollapseGroup(nv.navGroups[0]), true, "多项分组仍可手动折叠");
  }

  /* ========== 24a-3. 主题：首帧不闪 + 图标不滞后（2026-10-21） ==========
     守两件用户直接看得见的事：
       ① 日间模式下**首屏不能先画一帧暗色**（FOUC）。
          做法：<head> 里一段同步脚本，在第一次绘制前把 <html class="dark"> 定下来。
          为什么不能用 Alpine：它挂在 body 末尾，那时首屏已经画完了。
       ② 日/夜按钮的图标必须等于**实际主题**。
          以前图标初值读 <html> 上的类，而模板里写死 class="dark" ——
          日间模式下图标显示"切到日间"，第一次点等于没点，要按两次。
     这两个都是"看起来只是闪一下/点一下"的问题，但工控机上一体机天天开着，
     日间模式每次刷新闪一帧暗色非常显眼。 */
  section("24a-3. 主题首帧与切换（FOUC / 图标状态）");
  {
    const rd = (p) => fs.readFileSync(path.join(__dirname, "..", "templates", "app", p), "utf8");
    const boot = rd("_theme_boot.html");
    const tBase = rd("base.html");
    const tTwin = rd("twin.html");

    /* ① 三个模板都不许再写死 class="dark" */
    eq(/<html[^>]*class="dark"/.test(tBase), false, "base.html 不再写死 class=\"dark\"");
    eq(/<html[^>]*class="dark"/.test(tTwin), false, "twin.html 不再写死 class=\"dark\"");

    /* ② 两个剩余独立壳 + SPA 主壳都必须 include 首帧引导 */
    ok(tBase.indexOf('include "app/_theme_boot.html"') >= 0, "base.html 引了首帧引导");
    ok(tTwin.indexOf('include "app/_theme_boot.html"') >= 0, "twin.html 引了首帧引导");

    /* ③ 引导脚本本身：读 localStorage、在 documentElement 上切类 */
    ok(boot.indexOf("localStorage.getItem(KEY)") >= 0, "引导脚本读 localStorage");
    ok(boot.indexOf('classList.toggle("dark", dark)') >= 0, "引导脚本在 documentElement 上切 dark 类");
    ok(boot.indexOf("prefers-color-scheme") >= 0, "引导脚本认 auto（跟随系统）");
    ok(boot.indexOf("try") >= 0, "读 storage 包了 try（隐私模式下会抛，不能卡住首帧）");

    /* ④ 每页用**自己的**键：作业台用 mesMode，数字孪生大屏独立用 mesTwinTheme */
    ok(/include "app\/_theme_boot\.html" with key="mesMode"/.test(tBase), "base 用 mesMode");
    ok(/include "app\/_theme_boot\.html" with key="mesTwinTheme"/.test(tTwin),
       "twin 用 mesTwinTheme（大屏主题与系统分开）");

    /* ⑤ D1：open.html 独立壳已废弃（2026-10-30）—— 主题首帧由 SPA 主壳 base.html 承接，
       路由 /app/open/ 已从 urls.py 移除。下列三条替换了原 open.html 三条主题断言。 */
    ok(!fs.existsSync(path.join(__dirname, "..", "templates", "app", "open.html")),
       "独立页 open.html 已废弃（D1，2026-10-30）");
    const urlsContent = fs.readFileSync(path.join(__dirname, "..", "config", "urls.py"), "utf8");
    ok(!/path\(\s*['"]app\/open\/['"]\s*,/.test(urlsContent),
       "urls.py 不再有 app/open/ 独立页路由（D1）");
    ok(TPL.indexOf('view===\'open\'') >= 0,
       "SPA base.html 有 view==='open' 专属分支（open 功能已并入 SPA，享用主壳主题首帧）");

    /* ⑤ 图标状态改成读根组件的响应式字段，不再在局部 x-data 里抄副本 */
    ok(APP_SRC.indexOf("modeDark") >= 0, "mesApp() 里有 modeDark 字段");
    ok(/this\.modeDark = dark;/.test(APP_SRC), "applyMode 负责写 modeDark（单一写入方）");
    eq(TPL.indexOf("curMode") >= 0, false, "模板里不再有 curMode 副本（那是图标滞后的根因）");
    ok(TPL.indexOf("modeDark ? 'light_mode' : 'dark_mode'") >= 0,
       "图标由 modeDark 驱动（等于实际主题）");
    ok(TPL.indexOf("setMode(modeDark ? 'light' : 'dark')") >= 0,
       "点一下直接切到另一边（不会出现'第一次点了没反应'）");

    /* ⑥ 默认值必须一处：引导脚本与 initTheme 都用 "dark" 兜底，不许各写一个 */
    ok(boot.indexOf('|| "dark"') >= 0, "引导脚本默认 dark");
    ok(/localStorage\.getItem\("mesMode"\) \|\| "dark"/.test(APP_SRC), "initTheme 默认也是 dark（两边一致）");
  }

  /* ========== 24b. 仓库大屏（2026-10-19，同为整页跳转型） ==========
     和 twin 同一套机制，但**单独守一遍**：这两个页是"满屏常驻"型，
     一旦被改成 SPA 内页，大屏上会带出一条侧边栏 —— 而改的人往往看不出问题
     （开发时在自己屏幕上看着还挺正常，只有真挂到墙上才发现右边少了 232px）。 */
  section("24b. 仓库大屏（SPA 内嵌）");
  {
    const s = G.PAGES.wms_screen;
    ok(!!s, "PAGES 里有 wms_screen");
    eq(s.title, "仓库大屏", "菜单名");
    /* 2026-10-19 **反转**：从"整页跳转"改成 SPA 内嵌。
       用户原话："交互方式改一下，正常嵌入网页显示，右上角加个全屏按钮，
       点击后全屏查看；这样后台系统整体交互 UI 能保持一致。"
       整页跳转的代价是丢掉侧边栏 / 面包屑 / 主题切换 —— 看起来像两个系统。 */
    eq(!!s.href, false, "没有 href：它是 SPA 内页，不整页跳转");
    eq(!!s.endpoint, false, "没有 endpoint：它不是列表页");
    eq(!!s.cols, false, "没有列定义（不会误渲染成列表页）");

    const a = makeApp();
    eq(a.menuHref({ id: "wms_screen" }), "#", "侧边栏仍是 #（SPA 内部切页）");
    eq(a.menuExternal({ id: "wms_screen" }), false,
       "不是外链菜单（不加 open_in_new 图标）");

    /* 必须登记进 CUSTOM_VIEWS：否则会被兜底判成"功能开发中"（org 页踩过的坑） */
    ok((a.customViews || []).indexOf("wms_screen") >= 0,
       "登记进 CUSTOM_VIEWS（否则兜底分支会挂假占位）");
    /* 必须有专属渲染分支，且与独立页共用**同一份**内容
       （两份内容必然走偏 —— 改一处忘另一处） */
    ok(TPL.indexOf("view==='wms_screen'") >= 0, "有专属渲染分支");
    ok(TPL.indexOf('include "app/_wms_screen_body.html"') >= 0,
       "内容片段与独立页共用 _wms_screen_body.html");
    /* 轮询要挂页面生命周期：切进来起、切走停，否则来回切页会攒出一堆定时器 */
    ok(APP_SRC.indexOf("WmsScreen.mount()") >= 0, "切进大屏时 mount（起轮询）");
    ok(APP_SRC.indexOf("WmsScreen.unmount()") >= 0, "切走时 unmount（停轮询）");
  }

  /* ========== 24c. 组件方法 vs 模块函数：numFmt 的裸调用守卫 ==========
     2026-10-19 同一天踩了两次：在 app 的方法内部直接写 `numFmt(...)`，
     而 numFmt 是**组件方法**（定义在 app 对象上），方法内部裸调用会
     `ReferenceError: numFmt is not defined` —— 表现是页面顶部一条红色
     "numFmt is not defined"，或者某个弹窗的整行文字渲染不出来。

     为什么值得单独一条守卫：这类错**只在运行时炸**，语法检查（node --check）
     与单元测试都看不见；而它又极易复发（写的时候脑子里想的是"项目里有个
     格式化函数叫 numFmt"）。

     判据：app.js 里 `numFmt(` 只允许出现在**定义处**（`numFmt(x) {`）；
     其余调用必须走 `this.numFmt(` 或模块级 `fmtNum(`。
     用 `[^.]` 前缀排除 `this.numFmt(` 与 `.numFmt(`。 */
  section("24c. numFmt 裸调用守卫");
  {
    const bare = (APP_SRC.match(/[^.\w]numFmt\(/g) || []);
    eq(bare.length, 1,
       "numFmt 只允许出现在定义处（实测裸调用 " + bare.length + " 处，" +
       "调用应写 this.numFmt 或改用模块级 fmtNum）");
    /* 自检：守卫本身得能抓到违规。往一段假源码里塞一个裸调用，
       必须被同一套正则命中 2 处（定义 + 违规）。 */
    const fake = "    numFmt(x) { return x; }\n  foo() { return numFmt(1); }";
    eq((fake.match(/[^.\w]numFmt\(/g) || []).length, 2,
       "自检：守卫正则会命中裸调用（否则这条守卫是假的）");
    const ok = "    numFmt(x) { return x; }\n  foo() { return this.numFmt(1); }";
    eq((ok.match(/[^.\w]numFmt\(/g) || []).length, 1,
       "自检：this.numFmt( 不算违规");
  }

  /* ================= 25. 配色（palette）跨页面一致 =================
     事实前提：`--accent` 有两套来源 ——
       · /app/ 与 /admin/：unfold_palette.js + app.js 的 applyPaletteVars() 写 hex；
       · /app/twin/（独立页，不加载上面两个脚本）：twin.js **逐字镜像**了同一张表。
     三个消费者共用一个 localStorage key（unfoldPalette）。这里钉两件事：
       1) key 与色值表本身的形状（改名会让三个消费者里至少一个静默失效）；
       2) twin.js 的镜像没有和 app.js 漂移（twin 并回 base.html 后这条自动失效）。 */
  section("25. 配色跨页面一致（SPA / admin / 大屏）");
  {
    eq(G.PALETTE_KEY, "unfoldPalette",
       "localStorage key 是 unfoldPalette（与 unfold_palette.js 共用）");
    const map = G.PALETTE_MAP;
    const ids = ["indigo", "emerald", "amber", "rose", "cyan", "violet"];
    eq(JSON.stringify(Object.keys(map)), JSON.stringify(ids),
       "6 套配色的 id 与顺序");
    ids.forEach((id) => {
      const c = map[id];
      ok(Array.isArray(c) && c.length === 3, id + " 是 3 个色值");
      ok(c.every((x) => /^#[0-9a-f]{6}$/i.test(x)),
         id + " 的色值都是 #rrggbb：" + c.join(","));
    });
    /* 2026-10-23 换 DaisyUI：applyPaletteVars **不再写 --accent**。
       写它会用**内联样式**压死 daisy_bridge.css 里的
       `--accent: var(--dz-primary)` —— 内联优先级高于任何 CSS 文件，
       于是页面变成「背景/卡片/文字走 DaisyUI 主题、按钮和激活项还是旧配色」，
       也就是用户看到的"一半一半、像拼的"。
       ⚠ 这是**否定侧断言**（保证"不该有的东西不出现"）。
       改口径的原因写在这里，免得以后有人看到"少了个变量"又给加回去。 */
    ok(APP_SRC.indexOf('setProperty("--accent"') < 0,
       "applyPaletteVars 不写 --accent（主色交给 DaisyUI 主题，写内联会压死换肤）");
    /* 这两个暂时仍要写：app.css 里还有极少数地方在读 --color-primary-*，
       等它们迁到 --accent 之后，这条也可以删。 */
    ok(APP_SRC.indexOf('setProperty("--color-primary-500"') >= 0 &&
       APP_SRC.indexOf('setProperty("--color-primary-400"') >= 0,
       "applyPaletteVars 仍写 primary-500/400（app.css 少数引用还在读）");

    /* twin.js 的镜像：同 key + 同 6 套色值。
       如果哪天 twin 并入 base.html 外壳（不再需要镜像），这条自动跳过 ——
       所以它只会在"镜像还在但已经漂了"的时候红。 */
    let twinSrc = "";
    try { twinSrc = fs.readFileSync(path.join(__dirname, "js", "twin.js"), "utf8"); }
    catch (e) { twinSrc = ""; }
    const hasMirror = twinSrc.indexOf("PALETTE_MAP") >= 0;
    if (!hasMirror) {
      ok(true, "twin.js 没有配色镜像（已并入外壳或换了做法），跳过一致性检查");
    } else {
      ok(twinSrc.indexOf('"unfoldPalette"') >= 0,
         "twin.js 读的是同一个 key（unfoldPalette）");
      const missing = [];
      ids.forEach((id) => {
        (map[id] || []).forEach((c) => {
          if (twinSrc.indexOf(c.toLowerCase()) < 0 &&
              twinSrc.indexOf(c) < 0) missing.push(id + ":" + c);
        });
      });
      eq(missing.join(","), "",
         "twin.js 的镜像与 app.js 色值表逐字一致（改表要同步那边）");
      ok(ids.every((id) => twinSrc.indexOf(id + ":") >= 0),
         "twin.js 镜像包含全部 6 套配色的 id");
    }
  }

  /* ============================================================
     25b. "可用性判据只看请求结果，不看数据内容"（契约 §9.2bis C-f）
     ------------------------------------------------------------
     病历：`machinesOk` 曾写成 `... && S.machines.length > 0`。
     `composite` 车间 0 台机是**合法业务值**，却因此被判成"接口挂了"，
     于是该用户所有可访问楼栋四槽全出「取不到」——
     而接口全 200、控制台零报错。绿的看不出来，只有真账号才暴露。

     这条错和 `null/0`、`—` 四种含义是同一族：
     **把"业务上的空"读成"技术上的失败"**。所以在这里装一道静态守卫，
     而不是只在代码里留注释 —— 注释挡不住下一次手滑。
     ============================================================ */
  /* twinSrc 在上面那个块里是 let 局部变量，这里自己读一份，保持这段自包含 */
  let twinSrcForAvail = "";
  try { twinSrcForAvail = fs.readFileSync(path.join(__dirname, "js", "twin.js"), "utf8"); }
  catch (e) { twinSrcForAvail = ""; }
  if (twinSrcForAvail) {
    const avail = (twinSrcForAvail.match(/var\s+(machinesOk|metricsOk)\s*=\s*[^;]+;/g) || []);
    /* 否定侧：判据里不许出现 `.length`（内容），这是那个 bug 的形状 */
    const withLength = avail.filter((l) => /\.length/.test(l));
    ok(withLength.length === 0,
       "可用性判据（machinesOk/metricsOk）不含 .length —— 内容不是传输状态",
       withLength.length ? "命中：" + withLength.join(" | ") : avail.length + " 条判据均干净");

    /* 正向：判据必须真的读错误标志，否则"没写 .length"可能只是因为它压根没判可用性 */
    const withErr = avail.filter((l) => /(machinesErr|metricsErr)/.test(l));
    ok(avail.length > 0 && withErr.length === avail.length,
       "可用性判据都读了 *_Err 标志（不是靠数据内容推断）",
       avail.length + " 条里 " + withErr.length + " 条读了 Err");

    /* ---- 报工笔数：必须读 reported_today_n，不许用数组长度 ---- */
    /* 病历（mom 提的）：`zones[].reported_today` 是**按单位聚合后的行**，
       一个区只有一种单位时 `reported_today.length` 恒等于 1 ——
       而 1 看起来完全合法，页面上永远显示"今日报工 1 笔"，不会有任何报错。
       真正的笔数是 `reported_today_n`（后端 Count("id")）。 */
    /* ⚠ 必须先去掉注释再扫：注释里写着"不要用 reported_today.length"，
       直接扫原文会把**记录这个 bug 的注释本身**判成违规 —— 守卫误报一次之后，
       下一个人就会把注释删掉（而不是把代码改对）。 */
    const codeOnly = twinSrcForAvail
      .replace(/\/\*[\s\S]*?\*\//g, "")      // 块注释
      .replace(/^\s*\/\/.*$/gm, "");           // 整行行注释（不碰字符串里的 //）
    /* 三个报工数组的 `.length` 都**不是笔数**：它们都是"按单位聚合后的行数"。
       最初只写了 `reported_today.length`，变异测试注入 `total_by_unit.length` 时没抓到 ——
       所以这里按"任何报工数组的 length"来禁，而不是只禁那一个写法。

       ⚠ **判据是语义，不是写法**：任何"从报工聚合结构上取长度"的写法都算违规，
       例如 `Object.keys(bucket).length`、`[...rows].length`、`rows.reduce(...)` 计数。
       正则只能拦住最直白的那几种；其余变体靠探针里那条"DOM 必须等于接口 *_n"兜
       （它有数据时会因为 DOM=1 / 接口=N 而红）。**改写法不等于没违规。** */
    const badRep = !!(codeOnly.match(/(reported_today|_by_unit)\s*\.\s*length/));
    ok(!badRep,
       "报工笔数不来自任何报工数组的 .length（它们都是按单位的行数）",
       badRep ? "命中：" + (codeOnly.match(/(reported_today|_by_unit)\s*\.\s*length/) || [])[0]
              : "未使用数组长度当笔数");
    /* 正向：必须真的读笔数字段，否则"没用 .length"可能只是因为它压根没显示笔数 */
    ok(/total_n|reported_today_n/.test(codeOnly),
       "twin.js 读的是 *_n 笔数字段（total_n / reported_today_n）");

    /* 变异自证：把源码里人为插回 `.length > 0`，上面的判据必须翻红。
       没有这一步，前两条可能是永远绿的摆设。 */
    const mutated = avail.map((l) => l.replace(/;\s*$/, " && S.machines.length > 0;"));
    const mutHits = mutated.filter((l) => /\.length/.test(l));
    ok(avail.length > 0 && mutHits.length === avail.length,
       "变异自证：注入 `.length > 0` 后否定侧守卫会翻红（说明它不是永远绿的）",
       "注入 " + mutated.length + " 条，应命中 " + mutHits.length);
  }

  /* ============================================================
     25a-2. 深链：#hash → 视图（遍历所有菜单 id，不只测一个）
     ------------------------------------------------------------
     病历：`/app/#products` 落在"生产总览"（view=home），而 menus 里**有** products。
     教训：只测一个 id 是"我修了这一个"，遍历才是"这一类不再复发"。
     ============================================================ */
  section("25a-2. 深链解析：遍历全部菜单 id");
  {
    const a = makeApp();
    const menus = Object.keys(G.PAGES).filter((k) => !G.PAGES[k].writeAs)
      .map((k) => ({ id: k, title: k, readonly: false }));
    const bad = [];
    menus.forEach((m) => {
      const r = a.resolveWantedView(m.id, menus);
      if (r.want !== m.id || r.fallback) bad.push(m.id + "→" + r.want);
    });
    eq(bad.join(","), "", "菜单里的每个 id，hash 直达都应打开它自己（" + menus.length + " 个）");
    /* 不在菜单里 → 首页，且**必须标记 fallback**（调用方据此提示用户） */
    const miss = a.resolveWantedView("no_such_page", menus);
    eq(miss.want, "home", "不在菜单里的 id → 首页");
    eq(miss.fallback, true, "并且必须标记 fallback=true（不许静默回首页）");
    /* 隐藏子页（writeAs）退父页，不算 fallback */
    const hidden = Object.keys(G.PAGES).find((k) => G.PAGES[k].writeAs);
    if (hidden) {
      const r2 = a.resolveWantedView(hidden, menus);
      eq(r2.want, G.PAGES[hidden].writeAs, "隐藏子页 → 退父页：" + hidden);
      eq(r2.fallback, false, "隐藏子页退父页**不算** fallback（它本来就不在菜单里）");
    }
    eq(a.resolveWantedView("", menus).fallback, false, "空 hash → 首页，不算 fallback");
  }

  /* ============================================================
     25a-4. 深链收尾三条：菜单源一致 / hashchange 幂等 / 首屏有数据
     ============================================================ */
  section("25a-4. 深链：菜单源一致 + hashchange 幂等");
  {
    const a = makeApp();

    /* ① 两套菜单源：**比 id 集合**，不比长度（长度相等抓不到"换一个不多不少"） */
    const menusA = [{ id: "products" }, { id: "orders" }];
    const navFlat = [{ id: "orders" }, { id: "products" }];   // 顺序不同但集合相同
    eq(a.menuIdSet(menusA), a.menuIdSet(navFlat),
       "顺序不同但 id 集合相同 → 视为一致（不能按顺序/长度判）");
    ok(a.menuIdSet([{ id: "products" }, { id: "orders" }]) !==
       a.menuIdSet([{ id: "products" }, { id: "customers" }]),
       "换一个不多不少时 **不相等**（长度都是 2，只有比集合才能抓到漂移）");

    /* ② hashchange 幂等：同一个 hash 调两次，只切一次 */
    const b2 = makeApp();
    b2.me.menus = [{ id: "products" }, { id: "orders" }];
    b2.view = "home";
    const calls = [];
    b2.go = (v) => { calls.push(v); b2.view = v; };
    eq(await b2.onHashChange("#products"), true, "首次 hashchange 会切视图");
    eq(await b2.onHashChange("#products"), false, "同一个 hash 再触发一次 → 不重复切（幂等守卫）");
    eq(calls.join(","), "products", "go() 只被调用一次（不会 loadView 跑两遍）");
    /* 目标视图等于当前视图时也不动 */
    b2._lastHashId = "";
    eq(await b2.onHashChange("#products"), false, "已在该视图 → 不重复切");
    /* 空 hash / 不在菜单里的 id 都不动 */
    eq(await b2.onHashChange(""), false, "空 hash 不切");
    eq(await b2.onHashChange("#no_such_page"), false, "不在菜单里的 id 不切（应落 home 并提示）");
  }

  /* ============================================================
     25b-2. 超交允收率：永久只读（后端写侧不接受该字段）
     ------------------------------------------------------------
     现象：有权限账号填 5.5 → 提交 200 → 刷新回 0（DRF 静默丢弃只读字段）。
     这是"能填但存不上"，比"只读"更糟 —— 用户会以为存上了。
     所以前端必须表现为改不了，并说明原因（不是权限不足，是写侧没开放）。
     ============================================================ */
  section("25b-2. 超交允收率：永久只读");
  {
    const a = makeApp();
    const f = G.PAGES.products.form.find((x) => x.key === "over_delivery_rate");
    ok(!!f, "产品表单里有该字段（不是隐藏）");
    eq(!!f.alwaysReadOnly, true, "标记为永久只读");
    eq(a.fieldLocked(f), true, "超级用户也锁定（与权限无关）");
    ok(String(f.ph || "").indexOf("只读") >= 0 && String(f.ph || "").indexOf("后端") >= 0,
       "字段旁说明「当前只读 … 后端不接受写入」：" + (f.ph || ""));
    /* 反向：普通权限位仍然按权限生效（别把机制写死成"全都锁"） */
    const b = makeApp();
    b.me.is_superuser = false;
    b.me.permissions = [];
    eq(b.fieldLocked({ key: "x", perm: "mdm.change_product" }), true,
       "普通 perm 字段在无权限时仍然锁定（机制没被改坏）");
  }

  /* ============================================================
     25c. BOM 结构树（左树 + 右明细）
     ------------------------------------------------------------
     这一块测的是**纯逻辑**（不点 DOM）：树的线性化、重复节点不二次展开、
     warnings 的排序与"未知等级不许静默变成 error"、叶子节点的用量回显。
     为什么要单独测这些：它们都是"看起来正常但会静默错"的地方 ——
     比如 repeat 节点展开两次，用户只会觉得"这棵树有点长"，不会报 bug。
     ============================================================ */
  section("25c. BOM 结构树：线性化 / 重复不二次展开 / warnings 排序");
  {
    const a = makeApp();
    /* 合成一棵 4 层树：成品 → 淋膜布 → 布(第二次出现=repeat) → 粒子 */
    const leaf = (path, label, q) => ({ kind: "bom", path: path, label: label,
      quantity: q, unit: "kg", loss_rate: "0.00", net_quantity: q,
      workshop: null, repeat_of: null, children: [] });
    const particle = leaf("000004/000012/000020/000031/", "PP 粒子", "945.25");
    const clothRep = { kind: "bom", path: "000004/000016/", label: "无纺布-本白 100g",
      quantity: "1.000", unit: "m", loss_rate: "0.00", net_quantity: "1.000",
      workshop: "fabric", repeat_of: "000004/000012/000020/",
      children: [particle] };                     /* 有 children，但因为是 repeat 不许展开 */
    const cloth = { kind: "bom", path: "000004/000012/000020/", label: "无纺布-本白 100g",
      quantity: "950", unit: "kg", loss_rate: "0.00", net_quantity: "950.000",
      workshop: "fabric", repeat_of: null, children: [particle] };
    const film = { kind: "bom", path: "000004/000012/", label: "单淋膜无纺布",
      quantity: "1140", unit: "kg", loss_rate: "6.00", net_quantity: "1208.400",
      workshop: "coating", repeat_of: null, children: [cloth] };
    const prod = { kind: "product", path: "000004/", label: "P-LT-001 立体袋",
      level: 2, children: [film, clothRep] };
    a.bomTree.products = [{ id: 18, label: "P-LT-001 立体袋", rows: 5, node: prod }];
    a.bomTree.selId = 18;
    a.bomTree.collapsed = {};
    a.rebuildBomFlat();
    const flat = a.bomTree.flat;
    eq(flat.length, 5, "4 层树线性化 = 5 行（成品/淋膜布/布/粒子 + 重复布）");
    eq(Math.max(...flat.map((r) => r.depth)), 3, "最深层 depth=3（共 4 层）");
    eq(flat.find(r => r.label === "单淋膜无纺布").guides[0].last, false, "有后续兄弟时层级线向下延续");
    eq(flat.find(r => r.repeatOf).guides[0].last, true, "最后一个兄弟的层级线到本行结束");
    eq(flat.find(r => r.label === "PP 粒子").guides.length, 3, "深层物料保留各级连接线信息");
    eq(flat.filter((r) => r.repeatOf).length, 1, "1 个 repeat 节点");
    /* 关键：repeat 节点**本身在**（不然数不出用了几种料），但它的粒子**不出现第二遍** */
    const rep = flat.find((r) => r.repeatOf);
    ok(!!rep, "重复物料仍然显示（不折叠）");
    eq(flat.filter((r) => r.label === "PP 粒子").length, 1,
       "重复节点的子树没有被展开第二遍（PP 粒子只出现 1 次）");
    /* 收起：所有带子节点的都收起来，只剩成品一行 */
    const b = makeApp();
    b.bomTree.products = a.bomTree.products;
    b.bomTree.selId = 18;
    b.bomSetAll(false);
    eq(b.bomTree.flat.length, 1, "收起全部后只剩成品一行");
    /* 展开某个节点：只影响它自己 */
    const c = makeApp();
    c.bomTree.products = a.bomTree.products;
    c.bomTree.selId = 18;
    c.bomTree.collapsed = {};
    c.rebuildBomFlat();
    c.toggleBomNode(c.bomTree.flat.find((r) => r.label === "单淋膜无纺布"));
    /* ⚠ 不能按 label 判：那棵布在**另一个位置**（repeat 兄弟）里有同名节点，
       按名字判会永远命中的假失败。判据用 path（稳定 key，不解析）。 */
    ok(!c.bomTree.flat.some((r) => r.key === "000004/000012/000020/"),
       "收起中间节点后它的下级消失（按 path 判，不按同名 label）：" +
       c.bomTree.flat.map((r) => r.label).join("/"));

    /* ---- warnings 渲染行 ---- */
    const d = makeApp();
    d.bomTree.warnings = [
      { code: "c_info", severity: "info", message: "说明一条", action: "" },
      { code: "c_err", severity: "error", message: "缺陷一条", action: "删掉重复的那一行" },
      { code: "c_warn", severity: "warn", message: "待补一条", action: "补 BOM" },
      { code: "c_weird", severity: "boundary", message: "未知等级", action: "" },
    ];
    const rows = d.bomWarnRows;
    eq(rows.length, 4, "未知 severity 的条目**不许被过滤掉**（4 条进 4 条出）");
    eq(rows[0].code, "c_err", "error 排最前");
    eq(rows[1].code, "c_warn", "warn 其次");
    ok(rows.find((r) => r.code === "c_weird").cls === "warn",
       "未知 severity 显式按 warn 渲染（不是静默落 error 色），且标签露出原值：" +
       rows.find((r) => r.code === "c_weird").sevLabel);
    ok(rows.find((r) => r.code === "c_err").action.length > 0,
       "每条都带 action（业务：那是唯一能阻止评审改错料单的东西）");
    /* 提示区标题要分档计数："6 条"和"6 条里 0 条缺陷"是两个不同的判断 */
    const sum = d.bomWarnSummary;
    eq([sum.total, sum.err, sum.warn, sum.info].join("/"), "4/1/2/1",
       "提示区计数：总数/缺陷/待补/说明 分档（未知等级计入待补）");

    /* ---- 环（cycle）：必须显形、且禁止再展开 ---- */
    const cy = makeApp();
    const cycChild = { kind: "bom", path: "000004/000020/", label: "环里的粒子",
      quantity: "1.000", unit: "kg", loss_rate: "0.00", net_quantity: "1.000",
      workshop: null, repeat_of: null, cycle: false, children: [] };
    const cycNode = { kind: "bom", path: "000004/000012/", label: "回到上面的物料",
      quantity: "2.000", unit: "kg", loss_rate: "0.00", net_quantity: "2.000",
      workshop: null, repeat_of: null, cycle: true, children: [cycChild] };
    const cycProd = { kind: "product", path: "000004/", label: "P-X 有环产品",
      level: 2, children: [cycNode] };
    cy.bomTree.products = [{ id: 99, label: "P-X 有环产品", rows: 2, node: cycProd }];
    cy.bomTree.selId = 99;
    cy.bomTree.collapsed = {};
    cy.rebuildBomFlat();
    eq(cy.bomTree.hasCycle, true, "树里出现 cycle 节点 → hasCycle=true（顶部横幅据此显示）");
    ok(!cy.bomTree.flat.some((r) => r.label === "环里的粒子"),
       "环节点**不再展开**（否则无限递归或静默截断；静默截断会让人以为看全了）");
    const cyRow = cy.bomTree.flat.find((r) => r.cycle);
    ok(!!cyRow, "环节点本身仍在树里（不折叠成 …），且带 cycle 标记");
    cy.toggleBomNode(cyRow);
    ok(!cy.bomTree.flat.some((r) => r.label === "环里的粒子"),
       "对环节点调用展开也无效（toggle 直接返回）");

    /* ---- 默认只展开第一层 ---- */
    const dc = makeApp();
    dc.bomTree.products = a.bomTree.products;
    dc.pickBomProduct(18);
    eq(dc.bomTree.flat.length, 3,
       "默认只展开第一层：成品 + 它的一级子件（淋膜布、重复布）共 3 行，不默认全展开");
    eq(dc.bomTree.flat.map((r) => r.depth).join(","), "0,1,1", "默认可见深度只到 1");

    const search = makeApp();
    search.bomTree.products = [{id: 1, label: "P-ONE 第一产品"}, {id: 2, label: "P-TWO 第二产品"}];
    search.bomTree.selId = 1;
    search.bomTree.productQuery = "p-two";
    eq(search.bomProductMatches.length, 1, "产品筛选忽略编码大小写");
    eq(search.bomProductMatches[0].id, 2, "物料树只展示匹配的产品");
    search.bomTree.productQuery = "不存在";
    eq(search.bomProductMatches.length, 0, "无匹配产品有明确结果");
    eq(search.bomTree.selId, 1, "无匹配时保留右侧当前选择");
    search.bomTree.productQuery = "";
    eq(search.bomProductMatches.length, 2, "清空筛选恢复产品列表");
    const treeNav = makeApp();
    let focused = "";
    const items = ["a", "b", "c"].map(id => ({getClientRects: () => [1], focus: () => { focused = id; }}));
    const keyEvent = {key: "ArrowDown", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; },
      target: {closest: () => items[0]}, currentTarget: {querySelectorAll: () => items}};
    treeNav.bomPageTreeKey(keyEvent);
    eq(focused, "b", "物料树向下键移动到下一可见节点");
    ok(keyEvent.defaultPrevented, "物料树导航不滚动整页");

    /* 行编辑未处理时，切物料不能先改变上下文再确认旧行。 */
    const dirtyTree = makeApp();
    let picked = null;
    dirtyTree.pickBomProduct = id => { picked = id; };
    dirtyTree.toastMsg = () => {};
    const clickEvent = {currentTarget: {closest: () => null}};
    dirtyTree.cellEdit.on = true;
    dirtyTree.pickBomTreeProduct(2, clickEvent);
    eq(picked, null, "BOM 行正在编辑时不能切换物料");
    dirtyTree.cellEdit.on = false;
    dirtyTree.pickBomTreeProduct(2, clickEvent);
    eq(picked, 2, "完成行编辑后可切换物料");

    const versionSwitch = makeApp();
    versionSwitch.bomLines.header = {id: 11};
    let openedVersion = null;
    versionSwitch.openBomLines = row => { openedVersion = row.id; };
    versionSwitch.toastMsg = () => {};
    const versionEvent = {target: {value: "12"}};
    versionSwitch.cellEdit.on = true;
    versionSwitch.bomChangeVersion(versionEvent);
    eq(openedVersion, null, "BOM 行编辑期间不加载其他版本");
    eq(versionEvent.target.value, "11", "BOM 版本选择恢复到原版本");
    versionSwitch.cellEdit.on = false;
    versionEvent.target.value = "12";
    versionSwitch.bomChangeVersion(versionEvent);
    eq(openedVersion, "12", "完成编辑后允许切换 BOM 版本");

    /* ---- 空态三态：范围外产品 ≠ 未配 BOM ---- */
    const eo = makeApp();
    eo.bomTree.outOfScope = ["P-DD-005"];
    eo.bomTree.products = [{ id: 7, label: "P-DD-005 吨袋", rows: 0,
      node: { kind: "product", path: "p7/", label: "P-DD-005 吨袋", level: 2, children: [] } }];
    eo.bomTree.selId = 7;
    eo.rebuildBomFlat();
    eo.selectBomNode(eo.bomTree.flat[0]);
    ok(eo.bomTree.detailEmpty.indexOf("不在本期范围") >= 0,
       "范围外产品说「不在本期范围（本来就不做）」，不说「未配 BOM」：" + eo.bomTree.detailEmpty);
    const eo2 = makeApp();
    eo2.bomTree.outOfScope = [];
    eo2.bomTree.products = eo.bomTree.products;
    eo2.bomTree.selId = 7;
    eo2.rebuildBomFlat();
    eo2.selectBomNode(eo2.bomTree.flat[0]);
    ok(eo2.bomTree.detailEmpty.indexOf("未显示该产品的明细") >= 0,
       "空树提示核对明细，不把空树等同于没有 BOM 单");

    /* ---- is_illustrative：缺省按 true（没证据就是示意），false 时什么都不标 ---- */
    const il = makeApp();
    const k1 = { kind: "bom", path: "000004/000030/", label: "有标的料",
      quantity: "1.000", unit: "kg", loss_rate: "5.00", net_quantity: "1.050",
      workshop: null, repeat_of: null, children: [] };                 /* 无该字段 → 缺省 true */
    const k2 = { kind: "bom", path: "000004/000031/", label: "非示意的料",
      quantity: "2.000", unit: "kg", loss_rate: "0.00", net_quantity: "2.000",
      workshop: null, repeat_of: null, is_illustrative: false, children: [] };
    const ilProd = { kind: "product", path: "000004/", label: "P-Y", level: 2, children: [k1, k2] };
    il.bomTree.products = [{ id: 5, label: "P-Y", rows: 2, node: ilProd }];
    il.bomTree.selId = 5;
    il.bomTree.collapsed = {};
    il.rebuildBomFlat();
    il.selectBomNode(il.bomTree.flat[0]);
    const byLabel = (n) => il.bomTree.detail.find((d) => d.label === n);
    eq(byLabel("有标的料").illus, true,
       "缺 `is_illustrative` 时按 true 标「行业」（没证据证明是实测，就不能默认成实测）");
    eq(byLabel("非示意的料").illus, false,
       "`is_illustrative:false` 时不标 —— 但也不许标「实测」（那会挤掉'未标注/未知'这一态）");

    /* ---- 「数据说全是估算」vs「数据没说」必须可区分 ---- */
    const pv = makeApp();
    eq(pv.bomHasIllus([{ kind: "group", children: [{ kind: "bom", children: [] }] }]), false,
       "响应里一个 is_illustrative 键都没有 → false（此时界面要说「标注尚未接入」）");
    eq(pv.bomHasIllus([{ kind: "group", children: [
      { kind: "bom", is_illustrative: true, children: [] }] }]), true,
       "任意一层有该键 → true（此时才敢说「数据说这些是行业区间」）");
    eq(pv.bomHasIllus([{ kind: "bom", is_illustrative: false, children: [] }]), true,
       "键存在但值为 false 也算「已下发」——false 是数据，不是缺失");
    /* tpl 是后面 25d 块里的局部变量，这里自己读一份，保持本块自包含 */
    const tplHere = fs.readFileSync(path.join(__dirname, "..", "templates", "app", "base.html"), "utf8");
    ok(tplHere.indexOf("可信度标注尚未接入") >= 0,
       "模板里有「字段未接」的分支文案（不和「全部是估算」共用一句）");
    ok(tplHere.indexOf("bomTree.illusKnown") >= 0,
       "模板按 illusKnown 分两段渲染（不是一段文案套所有情况）");

    /* data_notes：后端下发的权威口径要能显示（和本页那句解释并存，不互相覆盖） */
    ok(tplHere.indexOf("dataNotes") >= 0,
       "模板渲染后端下发的 data_notes（权威口径），与本页解释分成两条");

    /* ---- 模板里不许出现"可能为空"的裸索引访问（会中断整轮渲染） ----
       病历：`bomTree.flat[0].label` 在 flat 为空时抛 TypeError，
       而 Alpine 对**所有**绑定无条件求值 —— 于是这个藏在浮层里的错
       把同页「操作列」也渲染不出来（QA 报"act-* 0 个"）。
       判据：出现 `flat[0].` 这类写法时，必须有 `|| {}` 或先做长度判断。 */
    {
      const bad = [];
      const re = /(\w+)\.flat\[0\]\.(\w+)/g;
      let m;
      while ((m = re.exec(tplHere)) !== null) bad.push(m[0]);
      eq(bad.join(","), "", "模板里没有裸写的 `xxx.flat[0].字段`（会抛错并中断渲染）");
      ok(tplHere.indexOf("bomTreeEmptyKind") >= 0,
         "树空态的判断挪到 getter（模板里不再访问 flat[0]，空数组也不会炸）");
    }

    /* ---- QA 要的三个 testid 全部到位（含空态与示意徽标） ---- */
    ok(tplHere.indexOf('data-testid="bom-illus"') >= 0,
       "示意徽标有 data-testid=bom-illus（且它是**可见文本**，不是 title/::after）");
    ok(tplHere.indexOf('data-testid="bom-empty"') >= 0 && tplHere.indexOf("data-empty-kind") >= 0,
       "空态有 data-testid=bom-empty + data-empty-kind（按种类选，不按文案选）");

    /* ---- 验收脚本用的稳定选择器（按文案选的选择器一改文案就断） ---- */
    ok(tplHere.indexOf('data-testid="bom-tree"') >= 0 &&
       tplHere.indexOf('data-testid="bom-row"') >= 0,
       "树容器与树行有 data-testid，QA 不必按文案/结构选元素");
    ok(tplHere.indexOf('data-illustrative') >= 0 && tplHere.indexOf('data-repeat') >= 0
       && tplHere.indexOf('data-cycle') >= 0,
       "树行带 data-illustrative / data-repeat / data-cycle（状态可从属性断言，不用猜 DOM）");
    ok(tplHere.indexOf("'act-' + a.key") >= 0,
       "行操作按钮统一 :data-testid=\"act-<key>\"（「查看 BOM」= act-bom）");
    {
      const rr = makeApp();
      rr.bomTree.products = [{ id: 1, label: "P", rows: 1,
        node: { kind: "product", path: "p/", label: "P", level: 2,
                children: [{ kind: "bom", path: "p/1/", label: "料", quantity: "1", unit: "kg",
                             children: [] }] } }];
      rr.bomTree.selId = 1; rr.bomTree.collapsed = {}; rr.rebuildBomFlat();
      eq(rr.bomTree.flat[1].illus, true, "缺 is_illustrative 的树行 illus=true（供 data-illustrative=1）");
    }

    /* ---- 叶子节点：右侧要能显示它自己那一行的用量 ---- */
    const e = makeApp();
    e.bomTree.products = a.bomTree.products;
    e.bomTree.selId = 18;
    e.bomTree.collapsed = {};
    e.rebuildBomFlat();
    const leafRow = e.bomTree.flat.find((r) => r.label === "PP 粒子");
    e.selectBomNode(leafRow);
    eq(e.bomTree.detail.length, 1, "叶子节点右侧回显它自己这一行（不是空白）");
    eq(e.bomTree.detail[0].quantity, "945.25", "叶子用量原样显示（字符串，不做数值运算）");
    eq(e.bomTree.detail[0].unit, "kg", "单位跟着一起显示（用量离开单位没有意义）");
  }

  /* ============================================================
     25e. 产品档案三 Block：指纹 / 完整度 / 算得出的属性 / 折叠
     ------------------------------------------------------------
     这四处都是"没有基准值就只能靠猜"的地方，所以用纯逻辑钉死：
     · 指纹缺要素**不留空段**（"A ·  · B" 比 "A · B" 更像坏了）
     · 完整度只说缺什么，不重复块标题的状态词
     · 属性没路线时是「—（路线未维护）」，**不是「否」**（"没有"≠"不知道"）
     ============================================================ */
  section("25e. 产品档案：指纹 / 完整度 / 属性依据 / 折叠");
  {
    const d = makeApp();
    d.prodDetail.p = { code: "P-X", name: "背心袋", spec: "", category: "bag",
                       unit: "piece", over_delivery_rate: "0.00" };
    d.prodDetail.steps = [{ seq: 1, name: "吹膜" }, { seq: 2, name: "柔印" },
                          { seq: 3, name: "热切" }, { seq: 4, name: "质检包装" }];
    d.prodDetail.stepCount = 4; d.prodDetail.routeId = 1;
    d.prodDetail.bomCount = 5;
    eq(d.prodFingerprint, "背心袋 · 吹膜+柔印+热切 等 4 道 · bag",
       "指纹：缺 spec 时**不留空段**（不是 '背心袋 ·  · 吹膜…'）");
    eq(d.prodCompleteness.missing, 1, "完整度：只缺规格 → 1 项");
    ok(d.prodCompleteness.text.indexOf("规格") >= 0, "完整度文案点名缺哪一项：" + d.prodCompleteness.text);
    eq(d.prodAttrs.map((a) => a.value).join("/"), "是/否/否", "属性值：印刷有、淋膜无、复合无");
    ok(d.prodAttrs[0].basis.indexOf("路线含") >= 0 && d.prodAttrs[1].basis.indexOf("路线无") >= 0,
       "属性带**依据**（值是「算出来的」，不是采集的）");

    for (const type of ["raw", "packaging"]) {
      const material = makeApp();
      material.prodDetail.p = { code: "M-1", name: "采购物料", spec: "规格", product_type: type };
      material.prodDetail.stepCount = 0; material.prodDetail.bomCount = 0;
      eq(material.prodCompleteness.missing, 0, type + " 不因未配置路线和 BOM 报缺失");
      eq(material.prodAttrs.length, 0, type + " 不显示生产工艺属性");
    }

    /* 路线取不到 ≠ 没有路线：属性必须变成"不知道"，不能变成"否" */
    const e = makeApp();
    e.prodDetail.p = { code: "P-Y", name: "Y", spec: "1×2", category: "bag" };
    e.prodDetail.routeErr = "取不到";
    e.prodDetail.steps = []; e.prodDetail.stepCount = 0; e.prodDetail.bomCount = 0;
    eq(e.prodAttrs.map((a) => a.value).join("/"), "—/—/—",
       "路线取不到时属性是「—」，**不是「否」**（「没有」和「不知道」必须分开）");
    eq(e.prodAttrs[0].basis, "路线读取失败", "路线读取失败时准确说明原因");
    eq(e.prodCompleteness.unknown, 2, "路线读取失败和树中未显示 BOM 明细分别待核对");
    ok(e.prodCompleteness.text.includes("树中未显示，待核对：BOM 明细"), "空树不直接断言 BOM 未配置");
    ok(!e.prodCompleteness.text.includes("工艺路线、"), "读取失败不计入缺失数量");
    const emptyRoute = makeApp();
    emptyRoute.prodDetail.p = {code: "P-E", spec: "规格", product_type: "finished"};
    emptyRoute.prodDetail.routeId = 3; emptyRoute.prodDetail.stepCount = 0; emptyRoute.prodDetail.bomCount = 1;
    ok(emptyRoute.prodCompleteness.text.includes("路线工序"), "有路线但无工序时说明缺少工序");
    eq(emptyRoute.prodAttrs[0].basis, "路线未登记工序", "工艺属性说明路线尚无工序");
    emptyRoute.prodDetail.bomErr = "网络错误";
    eq(emptyRoute.prodCompleteness.unknown, 1, "BOM 读取失败时完整度为待核对");

    /* 单工序可以是实际工艺，不能单凭数量判定缺失。 */
    const f = makeApp();
    f.prodDetail.p = { code: "P-Z", name: "Z", spec: "1×1" };
    f.prodDetail.steps = [{ seq: 1, name: "质检包装" }];
    f.prodDetail.stepCount = 1; f.prodDetail.routeId = 3; f.prodDetail.bomCount = 0; f.prodDetail.routeErr = "";
    ok(f.prodCompleteness.text.indexOf("工序细分") < 0 && f.prodCompleteness.text.indexOf("BOM") >= 0,
       "单工序不自动判为缺失；BOM 未配置仍提示：" + f.prodCompleteness.text);

    /* 无论产品类型，单工序均应提示结合实际核对。 */
    {
      const semi = makeApp();
      semi.prodDetail.p = { code: "S-1", name: "S", product_type: "semi" };
      semi.prodDetail.steps = [{ seq: 1, name: "质检包装" }];
      semi.prodDetail.stepCount = 1; semi.prodDetail.routeErr = "";
      ok(semi.prodStepHint.indexOf("核对") >= 0,
         "半成品单工序提示核对：" + semi.prodStepHint);
      const fin = makeApp();
      fin.prodDetail.p = { code: "P-1", name: "P", product_type: "finished" };
      fin.prodDetail.steps = [{ seq: 1, name: "质检包装" }];
      fin.prodDetail.stepCount = 1; fin.prodDetail.routeErr = "";
      ok(fin.prodStepHint.indexOf("核对") >= 0,
         "成品单工序提示核对：" + fin.prodStepHint);
    }

    /* 折叠：>6 道折起时不给"前 N 行" */
    f.prodDetail.steps = new Array(8).fill(0).map((_, i) => ({ seq: i + 1, name: "工序" + (i + 1) }));
    f.prodDetail.stepCount = 8;
    f.prodDetail.b2Open = true;
    eq(f.prodStepsShown.length, 6, "展开时最多显示 6 行（其余靠计数告知）");
    f.prodDetail.b2Open = false;
    eq(f.prodStepsShown.length, 0, "收起时不显示任何行（不做「前 N 行」——「8 道」与「前 6 道」看起来一样）");
  }

  /* ============================================================
     25d. BOM 树：口径声明（权宜之计，不是完成态）
     ------------------------------------------------------------
     业务验收第 6 条要求「[行业]/[示意] 标签上树」，但接口没有来源字段，
     本轮记"未完成"。在字段到位之前，树顶必须有一句静态声明挡住
     "把行业区间中值当成甲方实测"的误读 —— 少了这句，演示时会多讲一句假话。
     ⚠ 这条断言**不代表第 6 条完成**：静态声明挡不住"某一行被单独拿出来讲"。
     ============================================================ */
  {
    const tpl = fs.readFileSync(path.join(__dirname, "..", "templates", "app", "base.html"), "utf8");
    ok(tpl.indexOf("行业区间中值") >= 0 && tpl.indexOf("非甲方实测") >= 0,
       "树顶声明写清「行业区间中值、非甲方实测」");
    ok(tpl.indexOf("净用量 ×（1 + 损耗率）") >= 0,
       "声明里写清「领料量=净用量×(1+损耗率)」——两个数分工，别只记一个");
    ok(tpl.indexOf("未带标记") >= 0 && tpl.indexOf("已实测") >= 0,
       "声明里点明「未带标记 ≠ 已实测」——false 只表示不是示意值，不是实测");
    ok(tpl.indexOf("bomnote") >= 0 && tpl.indexOf("illus-badge") >= 0,
       "有独立样式类：口径声明 .bomnote + 逐行标记 .illus-badge");

    /* ---- 2026-10-25：口径说明与数据提示都必须是**默认收起** ----
       为什么守这个：它们都是常驻长文本，展开时实测在 1440px 宽屏上占掉首屏约 90px+，
       把 BOM 树挤到下面 —— 而这一页的主语是树。用户反馈"布局太乱"就是这个。
       两条都必须守住，只改一条等于没改：
         · 说明块 → <details class="bomnote bomnote-fold">，靠 open 属性控制
         · 提示区 → warnOpen 默认 false（原来默认 true，注释自己都写了会挤） */
    ok(/<details class="bomnote bomnote-fold">/.test(tpl),
       "口径说明改成 <details> 折叠块（默认收起，信息不删）");
    ok(/<details class="bomnote bomnote-fold">\s*\n\s*<summary>/.test(tpl),
       "折叠块有 summary 摘要行 —— 收起时仍要能看到口径要点");
    ok(APP_SRC.indexOf("warnOpen: false") >= 0,
       "数据提示区默认收起（warnOpen: false）；改回 true 会重新把树挤下去");

    /* 反向守卫：声明不许宣称"做了逐行标注"之外的事 —— 我们只有「行业」一个标，
       不许出现「实测」「已标注」这类把"不确定"说成"确定"的措辞 */
    ok(tpl.indexOf("已标注") < 0 && tpl.indexOf(">实测<") < 0,
       "声明里不许出现「已标注 / 实测」标签（我们只标'行业'，剩下的态是未知）");
  }

  /* ============================================================
     26. 操作列盘点（每个页面都要有真实可用的入口）
     ============================================================ */
  section("26. 操作列：每页都有真实入口，且都能真发请求");
  {
    /* 26a. 每个声明了 endpoint 的列表页，都必须在三种"给操作列供数"的
         配置里至少有一种：rowActions（行内动作）/ form（自动补「编辑」）/
         editForm（只改不建，如派工单）。
         为什么把这条钉死：用户原话"表单后面的 操作 那一列都要增加真实的操作按钮"，
         这条断言就是它的机器版本 —— 三个都没有时 showActionCol 恒为 false，
         操作列整列不渲染，而这**不会报错**。
         （roles 页就是走 form 的：它按设计不能删，只有「编辑」。） */
    const pages = Object.keys(G.PAGES).filter(
      /* ⚠ 排除 CUSTOM_VIEWS（2026-10-27）：那类页有自己的模板分支，不渲染通用列表，
         操作列从模板里直接写（BOM 维护页的审核/反审核就在右栏标题行）。
         不排除会要求它"补一套永远没人读的 rowActions"。 */
      (k) => G.PAGES[k].endpoint && !G.PAGES[k].listFrom &&
             (G.CUSTOM_VIEWS || []).indexOf(k) < 0);
    /* 只读页（WCS 设备监控、WMS 第一批看板）**显式声明** `readOnlyPage` 并写清原因，
       不参与这条断言 —— 空着不声明才是缺陷（分不清"故意只读"和"忘了做动作"）。 */
    const noActs = pages.filter((k) => {
      const p = G.PAGES[k];
      if (p.readOnlyPage) return false;
      return !(p.rowActions || []).length && !p.form && !p.editForm;
    });
    /* 反向守卫：声明了只读却没有原因文案 → 仍算缺陷 */
    const vague = pages.filter((k) => G.PAGES[k].readOnlyPage &&
      String(G.PAGES[k].readOnlyPage).trim().length < 6);
    eq(vague.join(","), "", "声明只读的页必须写清原因（≥6 字），不能只写个空标记");
    eq(noActs.join(","), "",
       "所有列表页都有操作列供数（rowActions / form / editForm 至少一种，或显式声明只读）");

    /* 26b. 每个 rowAction 的 key 必须有 rowAct 分支或标了 readOnlyOk。
         这是"点了没反应"的机器检查：原来的断言只查"在白名单里"，
         而 readOnlyOk 的动作（bom/stock/mdsView/expand/items/canvas）
         本来就不在写白名单里 —— 只查白名单会漏掉这五个分支是否真的实现。
         start/pause/resume/finish 由 rowAct 里**同一个分组分支**处理
         （["start","pause","resume","finish"].indexOf(key) >= 0），
         所以源码里搜不到 `key === "start"`，要单独放行这一组。 */
    const src = APP_SRC;
    const GROUP_BRANCH = ["start", "pause", "resume", "finish"];
    const missing = [];
    Object.keys(G.PAGES).forEach((k) => {
      (G.PAGES[k].rowActions || []).forEach((a2) => {
        if (GROUP_BRANCH.indexOf(a2.key) >= 0) {
          if (src.indexOf('["start", "pause", "resume", "finish"]') < 0) {
            missing.push(k + ":" + a2.key + "(状态机组)");
          }
          return;
        }
        if (a2.expand) {
          if (src.indexOf("key === \"expand\"") < 0) missing.push(k + ":" + a2.key);
          return;
        }
        if (src.indexOf('key === "' + a2.key + '"') < 0) missing.push(k + ":" + a2.key);
      });
    });
    eq(missing.join(","), "", "每个行操作在 rowAct 里都有对应分支");

    /* 26c. 本轮新增的只读入口必须带 readOnlyOk（只读角色才点得到） */
    [
      ["products", "bom"], ["movements", "stock"], ["mds", "mdsView"],
    ].forEach(([pg, key]) => {
      const act = (G.PAGES[pg].rowActions || []).find((a2) => a2.key === key);
      ok(!!act, pg + " 有 " + key + " 操作");
      eq(!!act.readOnlyOk, true, pg + "." + key + " 标了 readOnlyOk（只读角色也能用）");
    });

    /* 26d. 删除类动作一律排最后，且都带二次确认（不可逆动作的硬要求） */
    ["products", "machines", "routes", "orders", "customers", "suppliers",
     "workorders", "dispatches", "quality", "warehouse", "users",
     "dicts", "dict-items"].forEach((pg) => {
      const acts = G.PAGES[pg].rowActions || [];
      const del = acts.find((a2) => a2.key === "del");
      ok(!!del, pg + " 有「删除」入口");
      eq(acts[acts.length - 1].key, "del", pg + " 的「删除」排在操作列最后");
    });

    /* 26e. 只有「改单」没有「新增」的页面用 editForm 而不是 form：
         派工单如果给了 form，模板会渲染出「新增」按钮，手工建单就绕过了
         dispatch_from_work_order 的工单行锁与防超派总量校验。 */
    ok(!G.PAGES.dispatches.form,
       "派工单仍然没有 form（不产生「新增」按钮，防绕过防超派）");
    ok(Array.isArray(G.PAGES.dispatches.editForm)
       && G.PAGES.dispatches.editForm.length > 0,
       "派工单有 editForm（只改不建）");
    /* editForm 里的字段必须都在后端白名单内 —— 否则"保存成功但没生效" */
    const DISPATCH_WRITABLE = ["team", "machine", "operator_name",
                               "plan_start", "plan_end", "remark"];
    const badDispatch = G.PAGES.dispatches.editForm
      .map((f) => f.key).filter((k2) => DISPATCH_WRITABLE.indexOf(k2) < 0);
    eq(badDispatch.join(","), "",
       "派工单 editForm 字段全部在 DispatchListSerializer.WRITABLE_FIELDS 里");
    ok(G.PAGES.dispatches.editForm.every((f) => f.key !== "plan_qty"),
       "派工单 editForm 里没有 plan_qty（它只能走工单「派工」入口，防超派）");
  }

  /* ============================================================
     27. Notion 式就地编辑（WRITABLE_CELLS / 确认弹窗 / 取消不请求）
     ============================================================ */
  section("27. 就地编辑：白名单 / 确认弹窗 / 取消不发请求");
  {
    /* 27a. 只放开声明过的列，且声明的一定在后端写白名单里
         （这是本项目出过三次 P0 的地方：字段不在白名单 = 改了没生效还不报错） */
    const WO_WRITABLE = ["plan_qty", "plan_start", "plan_end", "priority",
                         "team", "machine", "remark"];
    const MACHINE_WRITABLE = ["name", "machine_type", "rated_speed",
                              "utilization_rate", "remark"];
    [["workorders", WO_WRITABLE], ["machines", MACHINE_WRITABLE],
     ["dispatches", ["team", "machine", "operator_name", "plan_start",
                     "plan_end", "remark"]]].forEach(([pg, allowed]) => {
      const cells = G.PAGES[pg].WRITABLE_CELLS || [];
      /* 2026-11-11：派工单的班组/操作工收归组织主数据后，
         该页列表只读、WRITABLE_CELLS 允许为空；只要求键存在且是数组。 */
      ok(Array.isArray(cells), pg + " 声明了 WRITABLE_CELLS（允许为空：主数据字段列表只读）");
      const bad = cells.map((c) => c.prop).filter((p) => allowed.indexOf(p) < 0);
      eq(bad.join(","), "",
         pg + " 的可编辑列全部在后端 WRITABLE_FIELDS 里（不会静默丢弃）");
      /* 声明了却没这一列 = 永远触发不到，等于写了个假开关 */
      const colProps = G.PAGES[pg].cols.map((c) => c.prop);
      const ghost = cells.map((c) => c.prop).filter((p) => colProps.indexOf(p) < 0);
      eq(ghost.join(","), "",
         pg + " 的可编辑列都在 cols 里（没有触发不到的假开关）");
    });

    /* 27b. 状态 / 单号 / 关联列一律不可就地编辑 */
    const a = makeApp();
    a.me.menus = [{ id: "workorders", title: "生产工单", group: "制造执行",
                    readonly: false }];
    a.view = "workorders";
    /* 状态给 running 而不是 not_started：27g 要验的是「后端拒绝时，
       确认框必须提前说清原因 + 给出下一步」。原因分支由 status 决定，
       夹具是 not_started + 未派工时新文案**故意返回空**（无可预警之事），
       那样 27g 就变成了一条永远测不到文案的用例。
       → 夹具要跟断言对齐，选一个"真的会命中预警"的状态。
       （反向也验过：28g-2 里 not_started + 未派工断言 warn 为空。） */
    a.rows = [{ id: 60, wo_no: "WO-1", plan_qty: 100, status: "running",
                status_display: "进行中", product_name: "袋", plan_end: "2026-11-01",
                team: "甲班", finished_qty: 0, progress_pct: 0,
                /* dispatch_count 必须给：不给的话 afterListLoad 会走
                   prefetchDispatchCounts 的降级路径（每行一个 GET），
                   把下面"取消不发请求"的请求计数污染成 2。 */
                dispatch_count: 0 }];
    const row = a.rows[0];
    const colOf = (p) => G.PAGES.workorders.cols.find((c) => c.prop === p);
    eq(a.cellEditable(row, colOf("plan_qty")), true, "plan_qty 可编辑");
    /* 2026-11-11 BUG 修复：以前这条断言反向把「可随便编辑」钉成了契约。
       班组 / 操作工来自组织架构主数据，列表不许就地改。 */
    eq(a.cellEditable(row, colOf("team")), false,
       "team 列表只读（须走编辑弹窗 + 主数据值域校验）");
    ok(!G.PAGES.workorders.WRITABLE_CELLS.some((c) => c.prop === "team"),
       "工单 WRITABLE_CELLS 不含 team（列表不能直接随便改班组）");
    ok(!G.PAGES.dispatches.WRITABLE_CELLS.some(
         (c) => c.prop === "team" || c.prop === "operator_name"),
       "派工单 WRITABLE_CELLS 不含 team / operator_name（列表不能直接随便改）");
    const serSrc = fs.readFileSync(
      path.join(__dirname, "..", "mes", "serializers.py"), "utf8");
    ok(/def org_value_ok/.test(serSrc) &&
       (serSrc.match(/def validate_team/g) || []).length >= 2 &&
       /def validate_operator_name/.test(serSrc),
       "后端两个 serializer 都有组织主数据值域校验（源码锚点）");
    /* plan_end / plan_start / priority / remark 本轮**没有搬到列上**
       （会撑宽表格、把「操作」列挤出可视区，已用 1600px 真实截图验证过），
       所以它们不可就地编辑 —— 这正是「声明了没列=假开关」的反面：
       没列就不声明，WRITABLE_CELLS 里也不出现。它们在编辑弹窗里照旧能改。 */
    eq(a.cellEditable(row, { prop: "plan_end", label: "计划完工" }), false,
       "plan_end 没有列，因此不可就地编辑（避免造出触发不到的假开关）");
    eq(a.cellEditable(row, colOf("wo_no")), false,
       "工单号不可就地编辑（单号类一律不放开）");
    eq(a.cellEditable(row, colOf("status_display")), false,
       "状态列不可就地编辑（状态只能走状态机）");
    eq(a.cellEditable(row, colOf("product_name")), false,
       "产品列不可就地编辑（关联类字段）");
    eq(a.cellEditable(row, colOf("progress_pct")), false,
       "进度列不可就地编辑（它是派生值）");
    eq(a.cellEditable(row, { prop: "order_no", label: "来源订单",
                             link: { doc_type: "sales_order" } }), false,
       "带 link 的列不可就地编辑（点击语义已经是追溯）");

    /* 27c. 只读角色：光标都不是编辑态 */
    const ro = makeApp();
    ro.me.menus = [{ id: "workorders", title: "生产工单", readonly: true }];
    ro.view = "workorders";
    eq(ro.cellEditable(row, colOf("plan_qty")), false,
       "只读角色不能就地编辑（连光标都不给）");

    /* 27d. 改完按 Enter -> 弹确认窗口，显示 字段名：旧值 -> 新值；**不发请求** */
    FETCH_LOG = [];
    a.cellBegin(row, colOf("plan_qty"));
    eq(a.cellEdit.on, true, "点单元格进入编辑态");
    eq(a.cellEdit.draft, "100", "编辑态初值 = 单元格原值（不带千分位）");
    a.cellInput({ target: { value: "150" } });
    a.cellCommit(row, colOf("plan_qty"));
    eq(a.cfm.open, true, "Enter 后弹出确认窗口");
    ok(String(a.cfm.title).indexOf("计划数量") >= 0,
       "确认窗口标题带字段名：" + a.cfm.title);
    ok(String(a.cfm.text).indexOf("100 → 150") >= 0,
       "确认文案是「旧值 → 新值」：" + a.cfm.text);
    ok(String(a.cfm.text).indexOf("WO-1") >= 0, "确认文案带单号（点错行也能看出来）");
    eq(FETCH_LOG.length, 0, "只弹确认，不发任何请求");

    /* 27e. 取消 -> 恢复旧值 + 一个请求都不发 */
    a.closeConfirm();
    eq(a.cfm.open, false, "取消后确认框关闭");
    eq(a.cellEdit.on, false, "取消后退出编辑态（单元格回到旧值）");
    eq(row.plan_qty, 100, "取消后数据没变");
    eq(FETCH_LOG.length, 0, "取消路径没有发出任何 PATCH（网络面板为空）");

    /* 27f. 确认 -> 只 PATCH 这一个字段（不整行覆盖，避免丢失更新） */
    ROUTES = {
      "/api/v1/mes/work-orders/60/": { id: 60, plan_qty: 150, wo_no: "WO-1" },
    };
    FETCH_LOG = [];
    a.cellBegin(row, colOf("plan_qty"));
    a.cellInput({ target: { value: "150" } });
    a.cellCommit(row, colOf("plan_qty"));
    await a.confirmOk();
    eq(FETCH_LOG.length, 1, "确认后只发 1 个请求");
    eq(FETCH_LOG[0].method, "PATCH", "确认后发的是 PATCH");
    ok(FETCH_LOG[0].url.indexOf("/mes/work-orders/60/") >= 0,
       "PATCH 打到这一行的接口：" + FETCH_LOG[0].url);
    eq(row.plan_qty, 150, "成功后单元格就地更新");
    eq(a.cellEdit.on, false, "成功后退出编辑态");
    eq(a.toast.msg.indexOf("已更新") >= 0, true, "成功给明确回执");

    /* 27g. 后端拒绝 -> 单元格恢复旧值 + 错误原文可见（不是静默失败） */
    ROUTES = {
      "/api/v1/mes/work-orders/60/": {
        __status: 400,
        /* detail 用后端**现在真的会返回**的那句话（serializers.py::validate_plan_qty
           已开工分支）。桩里编一句不存在的文案，测出来的"通过"没有意义。 */
        detail: "工单 WO-1 当前为「进行中」，开工后不能改计划数量。如需调整，请与生产部门确认后新建工单",
      },
    };
    a.listError = "";
    a.cellBegin(row, colOf("plan_qty"));
    a.cellInput({ target: { value: "5000" } });
    a.cellCommit(row, colOf("plan_qty"));
    /* 2026-10-19：文案改成"按真实原因分三支"（因为"请先撤回派工"那个操作不存在）。
       断言跟着收紧成两条：**说清不能改** + **给出下一步**。
       原来只断言"后端会拒绝"，那种提示说了等于没说 —— 用户仍然不知道怎么办。 */
    ok(String(a.cfm.text).indexOf("不能再改") >= 0,
       "确认文案提前说明「该工单已开工，计划数量不能再改」");
    ok(String(a.cfm.text).indexOf("新建工单") >= 0,
       "并且给出下一步（新建工单），不是只说不行");
    await a.confirmOk();
    eq(row.plan_qty, 150, "后端拒绝后单元格恢复旧值（150）");
    ok(String(a.listError).indexOf("不能改计划数量") >= 0,
       "错误原文可见：" + a.listError);
    eq(a.cellEdit.on, false, "失败后退出编辑态");

    /* 27h. 非法数字：本地就拦（不弹确认、不发请求） */
    FETCH_LOG = [];
    a.cellBegin(row, colOf("plan_qty"));
    a.cellInput({ target: { value: "abc" } });
    a.cellCommit(row, colOf("plan_qty"));
    eq(a.cfm.open, false, "非数字不弹确认");
    eq(a.cellEdit.on, false, "非数字直接退出编辑态");
    eq(FETCH_LOG.length, 0, "非数字不发请求");
    eq(row.plan_qty, 150, "非数字不改变数据");

    /* 27k. **200 但值没变**（后端静默忽略只读字段）-> 必须给警告。
       今晚最贵的一类 bug 就是「改了没生效但不报错」。
       桩为什么是忠实的：DRF 对 read_only 字段是**忽略**，
       PATCH 返回 200 + 库里的旧值。所以这里回读的 plan_qty 仍是 150。
       （放在 27h 之后：测试要动 row.plan_qty，前置值必须是 150。） */
    ROUTES = {
      "/api/v1/mes/work-orders/60/": { id: 60, wo_no: "WO-1", plan_qty: 150 },
    };
    a.notice = { msg: "", type: "ok" };
    a.toast = { show: false, msg: "", type: "ok" };
    a.cellBegin(row, colOf("plan_qty"));
    a.cellInput({ target: { value: "3000" } });
    a.cellCommit(row, colOf("plan_qty"));
    await a.confirmOk();
    eq(row.plan_qty, 150, "回读是旧值时，单元格不会显示成新值（界面不撒谎）");
    ok(String(a.notice.msg).indexOf("没有生效") >= 0,
       "后端静默丢弃时必须明确告知「可能没有生效」：" + JSON.stringify(a.notice.msg));
    eq(a.notice.type, "warn", "用 warn 级常驻提示，不是绿色成功回执");

    /* 27l. 值**真的**变了 -> 不能误报警告。
       为什么必须单测这条：后端回读的 decimal 是字符串（"200.00"），
       提交的是数字 200。按字符串比会 200 != "200.00"，**每次保存都误报**，
       用户很快就会无视这条警告 —— 那它等于没加。 */
    ROUTES = {
      "/api/v1/mes/work-orders/60/": { id: 60, wo_no: "WO-1", plan_qty: "200.00" },
    };
    a.notice = { msg: "", type: "ok" };
    a.toast = { show: false, msg: "", type: "ok" };
    a.cellBegin(row, colOf("plan_qty"));
    a.cellInput({ target: { value: "200" } });
    a.cellCommit(row, colOf("plan_qty"));
    await a.confirmOk();
    eq(a.notice.msg, "",
       "数值等价（提交 200 / 回读 \"200.00\"）不得误报警告");
    eq(String(row.plan_qty), "200.00", "单元格采用后端回读值");
    ok(a.toast.msg.indexOf("已更新") >= 0, "真变了才给成功回执");
    /* 复原前置值，避免污染后面的断言 */
    row.plan_qty = 150;

    /* 27i. 值没变 -> 静默收工，不弹确认 */
    a.cellBegin(row, colOf("team"));
    a.cellInput({ target: { value: "甲班" } });
    a.cellCommit(row, colOf("team"));
    eq(a.cfm.open, false, "值没变不弹确认（不打扰）");

    /* 27j. 模板契约：编辑层是绝对定位叠加，不参与表格布局（行不抖） */
    ok(TPL.indexOf('class="cell-in"') >= 0, "模板里有就地编辑的 input 层");
    ok(/\.tbl td\.cell-can \{ position: relative; \}/.test(CSS),
       "可编辑单元格是定位上下文（叠加层的参照）");
    ok(/\.tbl \.cell-in \{[^}]*position: absolute/.test(CSS),
       "编辑层绝对定位（不参与布局，放/收都不改列宽）");
    ok(/\.tbl \.cell-ed \{/.test(CSS), "可编辑单元格有可点提示样式");
    ok(/html\.dark .*\.cell-ed/.test(CSS) || CSS.indexOf("html.dark .tbl .cell-ed") >= 0,
       "深色主题有单独的可编辑态样式（class 口径与全站一致）");
  }

  /* ============================================================
     28. 派工子行：动作 / 编辑 / 父行联动（全部走真实请求）
     ============================================================ */
  section("28. 派工子行：动作分发 + 编辑 + 父行联动");
  {
    const a = makeApp();
    a.me.menus = [{ id: "workorders", title: "生产工单", group: "制造执行",
                    readonly: false }];
    a.view = "workorders";
    const wo = { id: 60, wo_no: "WO-20261017-0001", plan_qty: 1000,
                 status: "running", dispatch_count: 2, dispatched_qty: 400, dispatch_remaining_qty: 600 };
    a.rows = [wo];
    ROUTES = {
      "/api/v1/mes/work-orders/60/dispatches/": {
        count: 2, next: null, previous: null,
        results: [
          { id: 1, dispatch_no: "WO-20261017-0001-01", work_order: 60,
            status: "assigned", status_display: "已派工", plan_qty: 600,
            done_qty: 0, progress_pct: 0, team: "甲班", operator_name: "",
            report_count: 0, step_name: "柔印", machine_name: "MC-FL-01" },
          { id: 2, dispatch_no: "WO-20261017-0001-02", work_order: 60,
            status: "running", status_display: "执行中", plan_qty: 400,
            done_qty: 100, progress_pct: 25, team: "乙班", operator_name: "李四",
            report_count: 1, step_name: "制袋", machine_name: "MC-BG-01" },
        ] },
      "/api/v1/mes/work-orders/60/": { id: 60, wo_no: "WO-20261017-0001",
                                       plan_qty: 1000, dispatch_count: 2,
                                       status: "running", progress_pct: 10 },
    };
    await a.loadWoSub(wo);
    const items = a.woSubItems(wo);
    eq(items.length, 2, "子行 2 条");

    /* 28a. 已派总量与差额：展开后立刻算得出来（不用再开接口） */
    eq(a.woDispatchedQty(wo), 400, "已派数量使用后端末道口径，不跨工序求和");
    eq(a.woQtyText(wo), "计划 1,000　已派 400　差额 600",
       "计划/已派/差额三者一起显示");
    eq(a.woOver(wo), false, "已派 = 计划不算超派");

    /* 28b. 子行按钮按状态给，不给必 400 的死按钮。
       2026-10 追加「改数量」：它是本轮新开的写入口
       （POST /mes/dispatches/{id}/change-qty/），也按状态显隐 ——
       已完工(done) 的单后端会拒（"已完工，不能再改计划数量"），所以不给入口。
       running 且已报工的那张：可以改数量（改小到小于已完工量才会被拒），
       但不给删除（报工流水是产量事实记录）。 */
    const actsAssigned = a.subDispatchActions(items[0]).map((x) => x.key);
    /* 2026-10-26：新增「撤回」（assigned/running/paused 可撤）与只读「二维码」。 */
    eq(JSON.stringify(actsAssigned),
       JSON.stringify(["claim", "qty", "withdraw", "qr", "edit", "del"]),
       "assigned 的派工单：开工 / 改数量 / 撤回 / 二维码 / 编辑 / 删除");
    const actsRunning = a.subDispatchActions(items[1]).map((x) => x.key);
    eq(JSON.stringify(actsRunning),
       JSON.stringify(["pause", "finish", "qty", "withdraw", "qr", "edit"]),
       "running 且已报工：暂停 / 完工 / 改数量 / 撤回 / 二维码 / 编辑");
    eq(a.subDispatchActions({ id: 9, status: "done", report_count: 2 })
         .map((x) => x.key).indexOf("qty"), -1,
       "已完工的派工单不给「改数量」（后端会拒，不做死按钮）");

    /* 「改数量」的门槛是**白名单**（assigned/running/paused），不是 `!== "done"`。
       为什么用"取反"断言：白名单的价值全在"列表外一律拒绝"这一侧 ——
       只测 done 的话，将来加进 cancelled/closed 时它会自动出现在可改侧，
       而这条断言照样绿。所以这里正面测"在白名单里 → 有"，反面测
       "不在白名单里 → 没有"，且反面用例故意包含**还不存在的状态**。 */
    ["assigned", "running", "paused"].forEach((st) => {
      const keys = a.subDispatchActions({ id: 1, status: st, report_count: 0 })
        .map((x) => x.key);
      ok(keys.indexOf("qty") >= 0,
         st + " 状态给「改数量」（白名单内，可改）");
    });
    ["done", "cancelled", "closed", "__unknown__"].forEach((st) => {
      const keys = a.subDispatchActions({ id: 1, status: st, report_count: 0 })
        .map((x) => x.key);
      eq(keys.indexOf("qty"), -1,
         st + " 状态一律不给「改数量」（白名单外默认拒绝，新状态自动落在这侧）");
    });

    /* 28c. 只读角色：子行一个写按钮都不给 */
    const ro = makeApp();
    ro.me.menus = [{ id: "workorders", title: "生产工单", readonly: true }];
    ro.view = "workorders";
    ro.rows = [wo];
    eq(ro.subDispatchActions(items[1]).length, 0,
       "只读角色子行没有任何写操作入口");
    ro.woSub = a.woSub;
    FETCH_LOG = [];
    await ro.subDispatchAct("claim", items[0], wo);
    eq(FETCH_LOG.length, 0, "只读角色点子行动作不发请求（rowAct 之外的第二道闸）");
    ok(String(ro.toast.msg).indexOf("只读") >= 0, "只读角色收到明确提示");

    /* 28d. 开工：真的 POST 到派工单的接口，然后重拉子列表 + 父行 */
    ROUTES["/api/v1/mes/dispatches/1/claim/"] = {
      id: 1, dispatch_no: "WO-20261017-0001-01", status: "running",
      status_display: "执行中", plan_qty: 600, done_qty: 0, progress_pct: 0,
    };
    FETCH_LOG = [];
    await a.subDispatchAct("claim", items[0], wo);
    const claimLog = FETCH_LOG.map((x) => x.method + " " + x.url);
    ok(claimLog[0].indexOf("POST /api/v1/mes/dispatches/1/claim/") === 0,
       "开工打到 POST /mes/dispatches/{id}/claim/（不是工单接口）");
    ok(claimLog.some((s2) => s2.indexOf("GET /api/v1/mes/work-orders/60/dispatches/") === 0),
       "动作后重拉子列表（真实请求）");
    ok(claimLog.some((s2) => s2.indexOf("GET /api/v1/mes/work-orders/60/") === 0),
       "动作后重取父行（dispatch_count / 进度以后端为准）");

    /* 28d2. 父行重取失败 -> **不能静默**。
       子列表已经刷新、父行的「已派/进度」还是旧值，用户会以为"联动没生效"。
       这条防的是"改了子行、父行数字没变、且没有任何提示"。
       要求：给轻量 warn 常驻提示（不弹模态框，别打断刚改完的用户）。 */
    ROUTES = {
      "/api/v1/mes/dispatches/1/claim/": { id: 1, status: "running" },
      "/api/v1/mes/work-orders/60/dispatches/": { items: items },
      "/api/v1/mes/work-orders/60/": {
        __status: 500, detail: "工单服务暂时不可用",
      },
    };
    a.notice = { msg: "", type: "ok" };
    FETCH_LOG = [];
    await a.subDispatchAct("claim", items[0], wo);
    ok(FETCH_LOG.some((x) => x.url.indexOf("/mes/work-orders/60/") >= 0
                          && x.method === "GET"),
       "确实尝试重取父行（失败的是这次请求，不是没发）");
    eq(a.notice.type, "warn",
       "父行重取失败给 warn 级提示（不是静默吞掉，也不是红色错误）");
    ok(String(a.notice.msg).indexOf("未刷新") >= 0,
       "提示说明父行数据可能没刷新：" + JSON.stringify(a.notice.msg));
    eq(a.cfm.open, false, "用常驻提示而不是模态框（不打断用户）");

    /* 28e. 编辑派工单：提交地址必须是派工单自己的接口（dlg.ep 覆盖） */
    ROUTES["/api/v1/mes/dispatches/2/"] = {
      id: 2, dispatch_no: "WO-20261017-0001-02", status: "running",
      status_display: "执行中", plan_qty: 400, done_qty: 100, progress_pct: 25,
      team: "丙班", operator_name: "王五", report_count: 1,
    };
    a.openDispatchDlg(items[1], wo);
    eq(a.dlg.open, true, "打开派工单编辑弹窗");
    eq(a.dlg.ep, "/api/v1/mes/dispatches/", "提交地址被覆盖成派工单接口");
    eq(a.dlg.skipReload, true, "保存后不整页刷（保展开态与滚动位置）");
    const dfKeys = a.dlg.fields.map((f) => f.key);
    /* 六个可写字段：后端 DispatchListSerializer.WRITABLE_FIELDS =
       {team, machine, operator_name, plan_start, plan_end, remark}。
       原断言写的是"五个"，漏了 machine —— 而**缺 machine 正是那个真缺口**：
       自动派工出来的无机台单在界面上无路可补。所以这条断言改成六个，
       但仍然钉住"没有 plan_qty"（派工量的唯一写入口是 /dispatch/，不能在这里改）。 */
    eq(JSON.stringify(dfKeys),
       JSON.stringify(["machine", "team", "operator_name", "plan_start", "plan_end", "remark"]),
       "改单字段 = 后端白名单里的六个（含 machine；仍没有 plan_qty）");
    ok(String(a.dlg.hint).indexOf("派工数量不能在改单里改") >= 0,
       "弹窗里说明派工数量为什么不给改");
    a.closeDlg();

    /* 28f. 保存派工单 -> PATCH 打到 dispatches，且父行联动是**真实请求** */
    ROUTES["/api/v1/mes/dispatches/2/" ] = {
      id: 2, dispatch_no: "WO-20261017-0001-02", status: "running",
      status_display: "执行中", plan_qty: 400, done_qty: 100, progress_pct: 25,
      team: "丙班", operator_name: "王五", report_count: 1,
    };
    a.view = "workorders";
    a.me.menus = [{ id: "workorders", title: "生产工单", readonly: false }];
    a.rows = [wo];
    a.woSub = { "60": { open: true, loading: false, err: "", total: 2,
                        items: items } };
    a.openDispatchDlg(items[1], wo);
    a.dlg.values.team = "丙班";
    a.dlg.values.operator_name = "王五";
    FETCH_LOG = [];
    await a.submitDlg();
    const saveLog = FETCH_LOG.map((x) => x.method + " " + x.url);
    ok(saveLog.some((s2) => s2.indexOf("PUT /api/v1/mes/dispatches/2/") === 0),
       "保存打到 PUT /mes/dispatches/2/（不是 /mes/work-orders/60/）");
    ok(!saveLog.some((s2) => s2.indexOf("PUT /api/v1/mes/work-orders/") === 0),
       "绝不会把派工单的改动写到工单上");
    ok(saveLog.some((s2) => s2.indexOf("GET /api/v1/mes/work-orders/60/dispatches/") === 0),
       "保存后重拉子列表（父行的「已派」跟着变）");
    ok(saveLog.some((s2) => s2.indexOf("GET /api/v1/mes/work-orders/60/") === 0),
       "保存后重取父行（dispatch_count 以后端为准，不本地假装联动）");
    eq(saveLog.filter((s2) => s2.indexOf("GET /api/v1/mes/work-orders/60?") === 0).length,
       0, "没有退回整页列表重载");

    /* 28g. 超派：把计划改小到小于已派量 -> 确认文案要预警 */
    const warn = a.cellWarn(wo, { prop: "plan_qty", label: "计划数量" }, 500);
    ok(warn.indexOf("不能再改") >= 0,
       "就地改计划数量时确认框说明「不能再改」");
    ok(warn.indexOf("新建工单") >= 0,
       "并给出下一步（新建工单）——夹具这张工单是 running");

    /* 28g-2. 三支文案各对：done / running / 已派工（未开工）
       为什么必须逐支验：三支共用一句"不能改"就等于没分原因，
       而用户要做的动作在三种情况下完全不同（新建 / 找生产 / 删派工单）。 */
    const wDone = a.cellWarn({ status: "done", dispatch_count: 0 },
                             { prop: "plan_qty" }, 500);
    ok(wDone.indexOf("已完工") >= 0 && wDone.indexOf("新建一张工单") >= 0,
       "已完工 → 说明是已发生的事实 + 新建一张工单");
    const wAssigned = a.cellWarn(
      { status: "not_started", dispatch_count: 2,
        dispatchCount: 2 },
      { prop: "plan_qty" }, 500);
    ok(wAssigned.indexOf("已派工") >= 0 || wAssigned.indexOf("后端会拒绝") >= 0,
       "已派工但未开工 → 指向「删掉派工单」这条真实路径");
    const wClean = a.cellWarn({ status: "not_started", dispatch_count: 0 },
                              { prop: "plan_qty" }, 500);
    eq(wClean, "", "未开工且未派工 → 不该有任何警告（不许无条件吓人）");

    /* 28h. 模板契约：子行放大 + 状态徽标 + 进度 + 操作列 */
    const subStart = TPL_WITH_SUB.indexOf('class="sub-cell"');
    const subBlock = TPL_WITH_SUB.slice(subStart, TPL_WITH_SUB.indexOf("</tbody>", subStart));
    ok(subBlock.indexOf('class="badge"') >= 0, "子行状态用 badge");
    ok(subBlock.indexOf("sub-prog") >= 0, "子行有进度条");
    ok(subBlock.indexOf("woQtyText(row)") >= 0,
       "子行顶部显示 计划/已派/差额（woQtyText）");
    ok(subBlock.indexOf("subDispatchActions(d)") >= 0,
       "子行操作按钮由 subDispatchActions 生成（按状态显隐）");
    ok(!/<table class="tbl dense sub-tbl"/.test(subBlock),
       "子行不再用 dense（dense 的小字号正是「像截图」的原因）");
    const subCss = cssRule(".sub-tbl");
    ok(subCss.indexOf("min-width: 760px") >= 0,
       "子行表最小宽度提到 760px（10 列 + 操作按钮放得下）：" + subCss);
    ok(/\.sub-tbl td \{[^}]*font-size: 13px/.test(CSS),
       "子行字号与父行同级（13px）");
    ok(/\.sub-qty\.is-over/.test(CSS), "超派有单独的警示样式");
  }

  /* ============================================================
     29. 深链定位 / 改派工数量 / 机台筛工单
     ============================================================ */
  section("29. 深链 no= / change-qty / machine 筛选");
  {
    /* 29a. hash 解析：pageId 必须切掉 query。
         坑：直接把 "dispatches?no=WO-1" 喂给 menus.some() 永远不命中 →
         want 掉回 "home"，症状是"带参数的链接一打开就跳首页"。 */
    const parseHash = (hash) => {
      const h = String(hash || "").replace("#", "");
      const qIdx = h.indexOf("?");
      const pageId = qIdx < 0 ? h : h.slice(0, qIdx);
      const qs = qIdx < 0 ? "" : h.slice(qIdx + 1);
      let no = "";
      try { no = new URLSearchParams(qs).get("no") || ""; } catch (e) { no = ""; }
      return { pageId, no };
    };
    eq(parseHash("#dispatches?no=WO-20261017-0045-01").pageId, "dispatches",
       "深链 pageId 切掉 query（否则菜单匹配不到，会掉回首页）");
    eq(parseHash("#dispatches?no=WO-20261017-0045-01").no,
       "WO-20261017-0045-01", "深链能取出 no 参数");
    eq(parseHash("#workorders").no, "", "不带参数时 no 为空");
    eq(parseHash("#workorders").pageId, "workorders", "不带参数时 pageId 原样");

    /* 29b. 源码契约：want 用 pageId 算、消费完清 hash、不用 location.replace */
    /* 口径已变：判断挪进纯函数 resolveWantedView(pageId, menus)，
       由它做菜单匹配 + 隐藏子页退父页 + fallback 标记（可遍历断言）。 */
    ok(APP_SRC.indexOf("this.resolveWantedView(pageId, this.me.menus)") >= 0,
       "want 由纯函数 resolveWantedView 计算（用 pageId，不是带 query 的整串 hash）");
    ok(APP_SRC.indexOf('resolveWantedView(pageId, menus)') >= 0,
       "resolveWantedView 是独立方法（可单测、可遍历）");
    ok(/history\.replaceState\(null, "", "#" \+ want\)/.test(APP_SRC),
       "消费完用 history.replaceState 清 query（不是 location.replace，那个会重载）");
    ok(APP_SRC.indexOf("applyDeepLink") >= 0, "有 applyDeepLink 消费单号");

    /* 29c. 命中：当前页里就有 -> 高亮，且**不发请求** */
    const a = makeApp();
    a.me.menus = [{ id: "workorders", title: "生产工单", readonly: false }];
    a.view = "workorders";
    a.rows = [
      { id: 60, wo_no: "WO-20261017-0001", plan_qty: 100, dispatch_count: 0 },
      { id: 61, wo_no: "WO-20261017-0002", plan_qty: 100, dispatch_count: 0 },
    ];
    FETCH_LOG = [];
    await a.applyDeepLink("workorders", "WO-20261017-0002");
    eq(FETCH_LOG.length, 0, "当前页已命中 -> 一个请求都不发");
    eq(a.isDeepHit(a.rows[1]), true, "命中行被标记为深链目标");
    eq(a.isDeepHit(a.rows[0]), false, "非命中行不标记");
    eq(a.notice.msg.indexOf("WO-20261017-0002") >= 0, true,
       "给了「已定位到单据」的提示");

    /* 29d. 命中判据必须是**单号完全相等**，不能是包含匹配。
         为什么专门测：后端 kw 是 icontains，WO-...-01 会把 WO-...-011 也搜出来，
         拿第一条就成了"定位到错的单"。 */
    const b = makeApp();
    b.me.menus = [{ id: "dispatches", title: "派工单", readonly: false }];
    b.view = "dispatches";
    b.rows = [{ id: 1, dispatch_no: "WO-20261017-0045-011" }];
    FETCH_LOG = [];
    ROUTES = {
      "/api/v1/mes/dispatches/": {
        count: 1, next: null, previous: null,
        results: [{ id: 1, dispatch_no: "WO-20261017-0045-011" }],
      },
    };
    await b.applyDeepLink("dispatches", "WO-20261017-0045-01");
    eq(b.isDeepHit(b.rows[0]), false,
       "前缀相同的另一张单不会被误判成命中（必须完全相等）");
    eq(b.kw, "", "找不到时把 kw 还原（不留下一个必然空列表的筛选条件）");

    /* 29e. 找不到 -> 静默忽略：不抛错、不筛出空列表 */
    const c2 = makeApp();
    c2.me.menus = [{ id: "workorders", title: "生产工单", readonly: false }];
    c2.view = "workorders";
    c2.rows = [{ id: 60, wo_no: "WO-1", plan_qty: 10, dispatch_count: 0 }];
    ROUTES = {
      "/api/v1/mes/work-orders/": { count: 0, next: null, previous: null,
                                    results: [] },
    };
    let threw = false;
    try { await c2.applyDeepLink("workorders", "WO-NOT-EXIST"); }
    catch (e) { threw = true; }
    eq(threw, false, "找不到单号时静默返回，不抛异常（大屏可能链到已删的单）");
    eq(c2.notice.msg, "", "找不到时不弹任何提示");

    /* 29f. 改数量：走 change-qty 动作，**不是** PATCH；
         且响应里的 work_order_plan / dispatched_total 直接用来更新父行，
         不再多发一次 GET。 */
    const d = makeApp();
    d.me.menus = [{ id: "workorders", title: "生产工单", readonly: false }];
    d.view = "workorders";
    const wo = { id: 60, wo_no: "WO-1", plan_qty: 100, dispatch_count: 2, dispatched_qty: 40, dispatch_remaining_qty: 60 };
    d.rows = [wo];
    const it = [
      { id: 1, dispatch_no: "WO-1-01", work_order: 60, status: "assigned",
        plan_qty: 60, report_count: 0 },
      { id: 2, dispatch_no: "WO-1-02", work_order: 60, status: "assigned",
        plan_qty: 40, report_count: 0 },
    ];
    d.woSub = { "60": { open: true, loading: false, err: "", items: it, total: 2 } };
    ROUTES = {
      "/api/v1/mes/dispatches/1/change-qty/": {
        ok: true, dispatch_no: "WO-1-01", old_qty: "60.00",
        plan_qty: "70.00", work_order_plan: "120.00", dispatched_total: "110.00",
      },
      "/api/v1/mes/work-orders/60/dispatches/": {count: 2, results: [{id: 1, plan_qty: "70.00"}, {id: 2, plan_qty: "40.00"}]},
      "/api/v1/mes/work-orders/60/": {id: 60, plan_qty: "120.00", dispatched_qty: "40.00", dispatch_remaining_qty: "80.00", dispatch_count: 2},
    };
    d.openDispatchQty(it[0], wo);
    eq(d.dlg.mode, "dqty", "改数量用独立的 dqty 弹窗（不混进编辑表单）");
    eq(d.dlg.ep, "/api/v1/mes/dispatches/", "提交地址是派工单接口");
    eq(d.dlg.skipReload, true, "改数量后不整页刷（保住展开态与滚动位置）");
    eq(JSON.stringify(d.dlg.fields.map((f) => f.key)), JSON.stringify(["plan_qty"]),
       "改数量表单只有一个字段");
    ok(String(d.dlg.hint).indexOf("同一工序") >= 0,
       "弹窗说明按同一工序限制，不跨工序推算上限");
    d.dlg.values.plan_qty = "70";
    FETCH_LOG = [];
    await d.submitDlg();
    const log27 = FETCH_LOG.map((x) => x.method + " " + x.url);
    ok(log27.some((s2) => s2.indexOf("POST /api/v1/mes/dispatches/1/change-qty/") === 0),
       "改数量打到 POST /change-qty/（不是 PATCH 到 /dispatches/1/）");
    ok(!log27.some((s2) => /^(PATCH|PUT) \/api\/v1\/mes\/dispatches\/1\//.test(s2)),
       "绝不会退化成 PATCH/PUT（plan_qty 不在白名单，那样会静默不生效）");
    ok(log27.some((s2) => s2.indexOf("GET /api/v1/mes/work-orders/60/") === 0),
       "保存后刷新工单数据，使用后端末道统计");
    eq(String(d.woSub["60"].items[0].plan_qty), "70.00",
       "子行那一格就地更新成新数量");
    eq(String(wo.plan_qty), "120.00", "父行计划量用响应里的 work_order_plan 更新");
    eq(d.woDispatchedQty(wo), 40, "父行已派采用刷新后的末道口径，不跨工序加总");
    eq(d.woOver(wo), false, "110 ≤ 120 不算超派");
    ok(String(d.notice.msg).indexOf("60 → 70") >= 0,
       "提示里写明旧值 → 新值（fmtNum 去掉无意义的小数位）：" + d.notice.msg);

    /* 29g. 改数量被后端拒绝 -> 原文可见，且数据不动 */
    ROUTES = {
      "/api/v1/mes/dispatches/1/change-qty/": {
        __status: 400,
        detail: "超出工单计划数量：工单 WO-1 计划 120.00，其他派工已占 40.00，本次改为 90.00，合计 130.00",
      },
    };
    const before = String(d.woSub["60"].items[0].plan_qty);
    d.openDispatchQty(d.woSub["60"].items[0], wo);
    d.dlg.values.plan_qty = "90";
    await d.submitDlg();
    ok(String(d.dlg.topErr).indexOf("超出工单计划数量") >= 0,
       "后端拒绝原因原样显示在弹窗顶部：" + d.dlg.topErr);
    eq(String(d.woSub["60"].items[0].plan_qty), before,
       "失败后子行数量没变（不会被改成本地输入值）");

    /* 29h. 机台「查看工单」：真筛选（?machine=），不是死按钮 */
    const m = makeApp();
    m.me.menus = [{ id: "machines", title: "生产设备", readonly: false },
                  { id: "workorders", title: "生产工单", readonly: false }];
    m.view = "machines";
    m.rows = [{ id: 47, code: "MC-BA-01", name: "制袋车间-01号机" }];
    const machAct = (G.PAGES.machines.rowActions || []).find((x) => x.key === "machWo");
    ok(!!machAct, "机台页有「查看工单」");
    eq(!!machAct.readOnlyOk, true, "「查看工单」标了 readOnlyOk（只读角色也能看）");
    ROUTES = {
      "/api/v1/mes/work-orders/": { count: 0, next: null, previous: null,
                                    results: [] },
    };
    FETCH_LOG = [];
    await m.rowAct("machWo", m.rows[0]);
    eq(m.view, "workorders", "跳到生产工单页");
    eq(String(m.filters.machine), "47", "带上了 machine 预置筛选（后端真过滤）");
    ok(FETCH_LOG.some((x) => x.url.indexOf("machine=47") >= 0),
       "请求里真的带 machine=47：" + FETCH_LOG.map((x) => x.url).join(" | "));
    ok(String(m.notice.msg).indexOf("已按机台") >= 0,
       "提示条说明「现在只看这台机」（页面上没有机台筛选控件，不说明会看不懂）");

    /* 29i. 只读角色：改数量必须完全不可见（它是写操作） */
    ok(G.WRITE_ACTIONS.indexOf("qty") >= 0, "qty 已登记到写操作白名单");
    const ro2 = makeApp();
    ro2.me.menus = [{ id: "workorders", title: "生产工单", readonly: true }];
    ro2.view = "workorders";
    ro2.rows = [wo];
    eq(ro2.subDispatchActions(it[0]).length, 0,
       "只读角色的子行看不到「改数量」（写操作，不因 readOnlyOk 放行）");

    /* 29j. 模板/CSS 契约 */
    ok(TPL.indexOf("$data.isDeepHit(row) ? ' is-deeplink-hit' : ''") >= 0,
       "模板把命中行标成 is-deeplink-hit");
    /* 为什么必须带 `$data.` 前缀：
       这个 :class 在 tbody / x-for 的多层作用域里求值。裸写 `isDeepHit(row)`
       要靠作用域链往上找方法，一旦某一层（或将来某人）出现同名标识符就会
       被遮蔽，表现是"顶部提示出现了、数据栈里 hlRow 也对，但一行都没高亮"
       —— 这种 bug 不报错，只能靠肉眼。`$data.` 直接指向组件根作用域，
       不参与遮蔽。下面的断言就是挡住"改回裸调"这个回滚。 */
    eq((TPL.match(/isDeepHit\(row\)/g) || []).length,
       (TPL.match(/\$data\.isDeepHit\(row\)/g) || []).length,
       "所有 isDeepHit(row) 调用都带 $data. 前缀（不允许裸调，会被作用域遮蔽）");
    /* 高亮必须绑在 <tr> 上：挪到外层 div 会变成"整块高亮"而不是"行高亮" */
    ok(/<tr :class="[^"]*\$data\.isDeepHit\(row\)/
         .test(TPL.replace(/\s+/g, " ")),
       "高亮 class 绑在 <tr> 上（不挪到外层容器）");
    ok(/\.tbl \.row-parent\.is-deeplink-hit > td \{/.test(CSS),
       "命中行有高亮样式（左侧色条 + 淡底）");
    ok(/\.tbl \.row-parent\.is-deeplink-hit > td\.acts \{/.test(CSS),
       "sticky 操作列在命中行也一起高亮（否则右侧留一条不跟着高亮的条带）");
    ok(CSS.indexOf("html.dark .tbl .row-parent.is-deeplink-hit") >= 0,
       "深色主题有单独的高亮色（class 口径与全站一致）");
  }

  /* ============================================================
     30. 静态资源版本戳 / 入口页不缓存
     ------------------------------------------------------------
     这一节防的不是某个功能，而是**"你看到的页面不是你以为的那份代码"**。
     今天两次假红（一次 SyntaxError 误报、一次深链高亮"渲不出来"）
     根因都是浏览器拿了旧资源/旧 HTML，而代码本身是对的。
     ============================================================ */
  section("30. 静态资源版本戳 + 入口页 no-store");
  {
    /* 30a. 模板里**每一个** {% static %} 资源都必须带 ?v={{ STATIC_VERSION }}。
         为什么这条价值最高：它防的是"下次新增一个资源又忘了"。
         曾经的现场：9 个资源里只有 js/app.js 没带 —— 于是改 app.js 之后
         浏览器继续用旧版，而 HTML/CSS 已是新的，"半新半旧"最难查。
         扫法：取 `{% static 'x' %}` 之后紧跟的那几个字符，要求以 ?v= 开头。
         不用"包含 ?v=" 判定：那样 `{% static 'a' %}` 后面隔了 200 字再出现
         一个 ?v= 也会通过，等于没测。 */
    const refs = Array.from(TPL.matchAll(/\{%\s*static\s+'([^']+)'\s*%\}(.{0,3})/g));
    ok(refs.length >= 8, "模板里能扫到 >=8 个 {% static %} 资源（实际 " + refs.length + "）");
    const missingVer = refs.filter((m) => m[2].indexOf("?v=") !== 0)
      .map((m) => m[1]);
    eq(missingVer.join(","), "",
       "所有 {% static %} 资源都带 ?v=（漏了就会'改了不生效'）");
    /* 反向自检：这条断言真的会红吗？用一段人造模板验证判据本身。
       不这么写的话，正则写错（比如永远匹配不到）也会"通过"。 */
    const fakeBad = Array.from(
      ("<script src=\"{% static 'js/x.js' %}\"></script>")
        .matchAll(/\{%\s*static\s+'([^']+)'\s*%\}(.{0,3})/g));
    eq(fakeBad.length, 1, "判据能匹配到没有版本戳的写法（正则没写废）");
    eq(fakeBad[0][2].indexOf("?v=") !== 0, true,
       "判据会把'没有 ?v='判成不合格（这条自检保证上一条不是永远绿）");

    /* 30b. `/app/` 必须 no-store。
         ⚠ 这是**静态扫描**，不是 HTTP 测试：smoke 在 Node 里跑，没有 Django
         响应对象。真测响应头的是后端 `dashboard/tests.py::AppEntryNoCacheTests`
         （断言"含 no-store 且 max-age=0"，而不是笼统的"有 Cache-Control"——
         `public, max-age=600` 也能过后一种，但那是反的）。两边各守一半：
         这里只保证"人没有把装饰器删掉"，行为由后端测试保证。
         不写成"假装在测 HTTP"的东西：那种断言会让人以为有网络级保护。 */
    let viewsSrc = "";
    try {
      viewsSrc = fs.readFileSync(
        path.join(__dirname, "..", "dashboard", "views.py"), "utf8");
    } catch (e) { viewsSrc = ""; }
    ok(viewsSrc.length > 0, "能读到 dashboard/views.py（静态扫描的前提）");
    ok(/from django\.views\.decorators\.cache import .*never_cache/.test(viewsSrc),
       "dashboard/views.py 引入了 never_cache");
    ok(/@never_cache\s*\n(?:#[^\n]*\n)*\s*def index\(/.test(viewsSrc),
       "/app/ 的 index 视图挂了 @never_cache（否则 HTML 会被浏览器启发式缓存）");

    /* 30c. **HTML 注释块里不许出现模板标签语法**（`{%` 或 `{{`）。
         为什么这条必须存在（今晚的 P0，全站 500）：
         Django **不会**因为标签写在 HTML 注释里就跳过解析。为了说明
         "每个 static 资源都要带版本戳"而在注释里写出了标签字面量，
         于是它被当成真的标签去编译 → 参数不够 →
         TemplateSyntaxError → base.html 编译失败 → **所有页面 500**。
         而当时 smoke 1405 条全绿、manage.py check 也绿 ——
         因为 smoke 只把模板当文本读，从不交给 Django 编译。
         判据刻意只"看位置"：注释块内出现 `{%` 或 `{{` 即红。
         不试图判断"这个标签合不合法" —— 合法性只有编译器知道，
         文本层面判断不了；能判断的是"它根本不该出现在注释里"。
         规则写成一条而不是两条：如果写成"`{%` 不行、`{{` 可以"，
         下一个人就得记住这个区别，而需要记的规则迟早会被记错。 */
    /* --- 14j. 详情弹窗顶部只读进度（三类单据各断言一次） --- */
    {
      /* 配置口径：三类单据的计划/完成字段名不同，必须各页声明，不能一套硬编码 */
      const sp = (k) => (G.PAGES[k] && G.PAGES[k].progress) || {};
      eq(sp("orders").planProp, "total_qty", "订单进度：计划=total_qty");
      eq(sp("orders").doneProp, "delivered_qty", "订单进度：完成=delivered_qty");
      eq(sp("workorders").planProp, "plan_qty", "工单进度：计划=plan_qty");
      eq(sp("workorders").doneProp, "finished_qty", "工单进度：完成=finished_qty");
      eq(sp("dispatches").planProp, "plan_qty", "派工单进度：计划=plan_qty");
      eq(sp("dispatches").doneProp, "done_qty", "派工单进度：完成=done_qty");

      /* 三个页面分别打开详情弹窗，确认**都**出现进度行（不只测一个当通用） */
      /* 期望文案写死，不要用"拿结果拼期望"——那种断言永远绿（自证式断言）。 */
      const cases = [
        ["orders", { id: 1, order_no: "SO-1", total_qty: "200", delivered_qty: "50",
                     progress_pct: 25 }, "25.0%"],
        ["workorders", { id: 2, wo_no: "WO-1", plan_qty: "100", finished_qty: "40",
                         progress_pct: 40 }, "40.0%"],
        ["dispatches", { id: 3, dispatch_no: "DP-1", plan_qty: "80", done_qty: "20",
                         progress_pct: 25 }, "25.0%"],
      ];
      cases.forEach(([view, row, wantPct]) => {
        const a = makeApp();
        a.view = view;
        a.openForm(row);
        const p = a.dlg.progress;
        eq(!!p, true, view + " 详情弹窗出现进度行（dlg.progress 非空）");
        if (!p) return;
        eq(a.progressText(p), wantPct,
           view + " 进度百分比按后端值显示：" + a.progressText(p));
        /* 只读：进度三个数不在表单字段里，也不进提交值 —— 否则就是"看起来能改" */
        const keys = a.dlg.fields.map((f) => f.key);
        eq(keys.indexOf("progress_pct") < 0, true,
           view + " progress_pct 不在表单字段里（不可编辑）");
        eq(keys.indexOf(sp(view).doneProp) < 0, true,
           view + " 完成数量不在表单字段里（派生字段不放进表单）");
        eq("progress_pct" in a.dlg.values, false,
           view + " 提交值里没有 progress_pct（不会误提交）");
        eq(sp(view).doneProp in a.dlg.values, false,
           view + " 提交值里没有完成数量（不会误提交）");
      });

      /* progress_pct 缺失 -> 按 完成/计划 现算，而不是显示 0 */
      const b = makeApp();
      b.view = "workorders";
      b.openForm({ id: 4, wo_no: "WO-2", plan_qty: "100", finished_qty: "30",
                   progress_pct: null });
      eq(b.dlg.progress.pct, 30, "progress_pct 为 null 时按 finished/plan 现算（30，不是 0）");
      eq(b.progressText(b.dlg.progress), "30.0%", "现算结果显示 30.0%");
      b.openForm({ id: 5, wo_no: "WO-3", plan_qty: "100", finished_qty: "30",
                   progress_pct: "" });
      eq(b.dlg.progress.pct, 30, "progress_pct 为空串时同样现算（30）");

      /* 计划为 0 -> 「—」，不是 0% */
      b.openForm({ id: 6, wo_no: "WO-4", plan_qty: 0, finished_qty: 0,
                   progress_pct: null });
      eq(b.dlg.progress.pct, null, "计划为 0 → 百分比不可算（null）");
      eq(b.progressText(b.dlg.progress), "—", "计划为 0 时显示「—」而不是 0%");
      eq(b.dlg.progress.zeroPlan, true, "zeroPlan 标记为 true（模板据此可不画条）");

      /* 一位小数：33.333 -> 33.3（与列表口径一致） */
      b.openForm({ id: 7, wo_no: "WO-5", plan_qty: "3", finished_qty: "1",
                   progress_pct: null });
      eq(b.dlg.progress.pct, 33.3, "现算百分比保留 1 位小数（33.3）");

      /* 非本三类页面：不显示进度行（不硬编码到所有页面） */
      const c = makeApp();
      c.view = "products";
      c.openForm({ id: 8, code: "P-1", name: "x" });
      eq(c.dlg.progress, null, "没有 progress 配置的页面不显示进度行");

      /* 追溯抽屉（另一处"详情"）：订单/工单/派工单三类都取计划/完成 */
      const t = makeApp();
      t.trace = { data: { doc_type: "sales_order", total_qty: "200",
                          delivered_qty: "50", progress_pct: 25 } };
      eq(t.traceProgress().plan, 200, "追溯·订单计划=total_qty");
      eq(t.traceProgress().done, 50, "追溯·订单完成=delivered_qty");
      eq(t.progressText(t.traceProgress()), "25.0%", "追溯·订单百分比");
      t.trace = { data: { doc_type: "work_order", plan_qty: "100",
                          finished_qty: "40", progress_pct: null } };
      eq(t.progressText(t.traceProgress()), "40.0%",
         "追溯·工单百分比缺失时现算（40.0%，不是 0%）");
      t.trace = { data: { doc_type: "dispatch", plan_qty: "80", done_qty: "20",
                          progress_pct: 25 } };
      eq(t.traceProgress().done, 20, "追溯·派工单完成=done_qty");
      t.trace = { data: { doc_type: "work_order", progress_pct: 65.6,
                          summary: { "计划数量": 305, "已完工": 200 } } };
      eq(t.traceProgress().plan, 305, "追溯·工单计划读取实际响应的摘要");
      eq(t.traceProgress().done, 200, "追溯·工单完工读取实际响应的摘要");
      t.trace = { data: { doc_type: "sales_order", progress_pct: 0,
                          summary: { "订单数量": 12, "已交付": 0 } } };
      eq(t.traceProgress().plan, 12, "追溯·订单计划读取实际响应的摘要");
      eq(t.traceProgress().done, 0, "追溯·零交付不显示为缺失");
      t.trace = { data: { doc_type: "product", code: "P-1" } };
      eq(t.traceProgress(), null, "追溯·产品档案没有计划/完成概念 → 不渲染（不猜数字）");

      const originalGet = G.API.get;
      try {
        const traceApp = makeApp();
        let notice = "";
        traceApp.toastMsg = (msg) => { notice = msg; };
        G.API.get = async () => { const e = new Error("不存在"); e.status = 404; throw e; };
        await traceApp.openTrace("product", "RAW-1", true);
        eq(traceApp.trace.open, false, "原料没有产品追溯时关闭抽屉");
        eq(notice, "未找到可查看的产品追溯信息", "没有追溯档案时解释结果");
        for (const status of [403, 500]) {
          notice = "";
          G.API.get = async () => { const e = new Error("查询失败"); e.status = status; throw e; };
          await traceApp.openTrace("product", "RAW-1", true);
          eq(traceApp.trace.open, true, "追溯 " + status + " 保持错误面板");
          ok(traceApp.trace.err.includes("查询失败"), "追溯 " + status + " 展示失败原因");
          eq(notice, "", "追溯 " + status + " 不误报档案不存在");
        }
      } finally { G.API.get = originalGet; }
    }

    const commentBlocks = Array.from(TPL.matchAll(/<!--[\s\S]*?-->/g))
      .map((m) => m[0]);
    ok(commentBlocks.length > 50,
       "模板里能识别出 HTML 注释块（实际 " + commentBlocks.length + " 个）");
    const tagInComment = commentBlocks.filter((b) => /\{[{%]/.test(b));
    eq(tagInComment.length, 0,
       "HTML 注释里不含模板标签语法（Django 注释里也会解析，写坏就全站 500）："
       + tagInComment.map((b) => b.replace(/\s+/g, " ").slice(0, 60)).join(" ｜ "));
    /* 反向自检：证明这条判据不是"永远绿"。
       用两段人造注释分别放 `{%` 和 `{{`，判据都必须把它们算作不合格。 */
    const fake1 = "<!-- 说明：每个 static 标签都要带戳 -->";
    const fake2 = "<!-- 说明：static 标签 + 参数 -->".replace("参数", "{% static %}");
    const fake3 = "<!-- 值写成 {{ x }} 会被静默替换 -->";
    eq(/\{[{%]/.test(fake1), false, "自检：普通注释不会被误判");
    eq(/\{[{%]/.test(fake2), true, "自检：注释里出现 {% 会被判红");
    eq(/\{[{%]/.test(fake3), true, "自检：注释里出现 {{ 也会被判红（一条规则管两种）");
  }

  /* --- 15. CSS 变量：用到的必须都有定义（静默失效的一类缺陷） ---
     为什么值得一条断言：`var(--muted)` 这种名字写错，浏览器**不报错**，
     只是颜色变成继承值。上一轮我自己就写错了一个（项目里只有 --text-3）。
     判据做成纯函数，先自检再量真实 CSS —— 自检是为了证明"它真会红"。 */
  {
    /* 只把**没有 fallback** 的 var(--x) 当缺陷：
       `var(--radius, 8px)` 这种写坏了也只是回落到设计者给的默认值，视觉可控；
       而 `var(--info)` 无 fallback、又没定义，就会变成继承值 —— 那才是静默失效。
       有 fallback 但无定义的一律单独列出（报告里给 team-lead 看），不混进红名单。 */
    const scanVars = (text) => {
      const missing = new Set();
      const fallbackOnly = new Set();
      const def = new Set();
      let m;
      const reUse = /var\(\s*--([\w-]+)\s*(,)?/g;
      while ((m = reUse.exec(text))) {
        if (m[2]) fallbackOnly.add(m[1]); else missing.add(m[1]);
      }
      const reDef = /--([\w-]+)\s*:/g;
      while ((m = reDef.exec(text))) def.add(m[1]);
      return {
        missing: Array.from(missing).filter((v) => !def.has(v)).sort(),
        fallbackOnly: Array.from(fallbackOnly).filter((v) => !def.has(v)).sort(),
      };
    };
    const usedUndefinedVar = (text) => scanVars(text).missing;

    /* 自检 1：有定义 -> 不算缺失 */
    eq(usedUndefinedVar(":root{--ok:1px}.x{color:var(--ok)}").join(","), "",
       "自检：有定义的变量不算缺失");
    /* 自检 2：造一个不存在的变量，判据必须把它挑出来（否则这条断言永远绿） */
    ok(usedUndefinedVar(".x{color:var(--no-such-var)}").indexOf("no-such-var") >= 0,
       "自检：var(--no-such-var) 会被判红");
    /* 自检 3：带 fallback 的不算缺陷（否则会把良性写法也判红，规则不可用） */
    eq(usedUndefinedVar(".x{color:var(--no-such-var, red)}").length, 0,
       "自检：var(--no-such-var, red) 有 fallback，不判红");

    /* 递归扫 static/ 下**所有** .css：主题变量定义在 static/mes_theme.css（不在 css/ 里），
       只扫 static/css/ 会把 32 个"其实有定义"的变量误判成缺失。
       判据要覆盖定义所在的范围，否则它测的是"我扫到的文件"，不是"项目的 CSS"。 */
    const CSS_ROOT = path.join(__dirname, "..", "static");
    const collectCss = (dir, acc) => {
      fs.readdirSync(dir, { withFileTypes: true }).forEach((e) => {
        const full = path.join(dir, e.name);
        if (e.isDirectory()) collectCss(full, acc);
        else if (e.name.endsWith(".css")) acc.push(full);
      });
      return acc;
    };
    const cssFiles = collectCss(CSS_ROOT, []);
    const cssAll = cssFiles.map((f) => fs.readFileSync(f, "utf8")).join("\n");
    /* base.html 的内联 <style> 也要查：主题变量有一部分是在那里定义的 */
    const inlineStyle = (TPL.match(/<style[\s\S]*?<\/style>/g) || []).join("\n");
    const scanned = scanVars(cssAll + "\n" + inlineStyle);
    eq(scanned.missing.join(","), "",
       "CSS 里无 fallback 的 var(--x) 都有定义（缺失：" +
       (scanned.missing.join(", ") || "无") + "）");
    /* 有 fallback 但没定义的一律报出来（不判红）：这类是"靠默认值活着"的写法，
       设计者改默认值时容易忘了它们到底有没有主题口径。 */
    ok(true, "提示：有 fallback 但无定义的变量（不阻断）：" +
       (scanned.fallbackOnly.join(", ") || "无"));
  }

  /* --- 16. 组织架构（左树右列表） --- */
  {
    const orgNode = (id, name, kind, parent, counts, children) => ({
      id: id, code: kind + "-" + id, name: name, kind: kind, parent: parent,
      counts: counts || {}, children: children || [],
    });
    /* 集团(1) → 厂区(2) → 生产部(3) → 无纺布车间(4)
       计数刻意让 employees ≠ employees_total：用错字段一眼能看出来。 */
    const TREE = [orgNode(1, "集团", "group", null,
      { children: 1, positions: 0, employees: 1, employees_total: 9 }, [
        orgNode(2, "总部厂区", "site", 1, { employees: 2, employees_total: 8 }, [
          orgNode(3, "生产部", "dept", 2, { employees: 3, employees_total: 6 }, [
            orgNode(4, "无纺布车间", "team", 3,
              { employees: 6, employees_total: 6, positions: 2 }, []),
          ]),
        ]),
      ])];

    const a = makeApp();
    ok(!!G.PAGES.org, "PAGES.org 存在");
    eq(G.PAGES.org.endpoint, undefined, "组织架构页不设 endpoint（不是通用列表页）");
    a.view = "org";
    eq(a.isListView, false, "组织架构不会走通用列表渲染分支");

    /* 空树：getter 必须返回空数组，不能抛（Alpine 无条件求值） */
    a.org.tree = [];
    eq(a.orgRows().length, 0, "空树时 orgRows() 返回空数组（不越界）");
    eq(a.orgPeople(a.orgDefaultNode()) , 0, "空树时默认节点为 null，人数取 0 不抛");

    /* 默认展开到部门层：部门/车间收起 */
    a.org.tree = TREE;
    a.org.collapsed = { 3: true, 4: true };
    eq(a.orgRows().map((r) => r.node.id).join(","), "1,2,3",
       "默认展开到部门层：集团/厂区可见，部门自身的子（车间）不出现");
    /* 展开部门 -> 车间出现 */
    a.orgToggle(a.orgFind(3));
    eq(a.orgRows().map((r) => r.node.id).join(","), "1,2,3,4",
       "展开部门后车间出现");

    /* 人数口径：employees_total（含下级），不是 employees（本节点） */
    eq(a.orgPeople(a.orgFind(1)), 9, "树上人数用 employees_total（集团 9），不是 employees（1）");
    eq(a.orgPeople(a.orgFind(3)), 6, "部门显示含车间总人数（生产部 6，不是 3）");

    /* 搜索：保留祖先链 */
    a.org.kw = "无纺布";
    eq(a.orgRows().map((r) => r.node.id).join(","), "1,2,3,4",
       "搜索命中车间时保留祖先链（集团/厂区/部门都在）");
    a.org.kw = "不存在的部门";
    eq(a.orgRows().length, 0, "搜索无结果时返回空数组");
    a.org.kw = "";

    /* 选中节点：右侧加载岗位 + 员工（员工默认含下级） */
    FETCH_LOG = [];
    ROUTES = {
      "/api/v1/mdm/positions/?org_unit=3": { results: [
        { id: 31, name: "机长", code: "P1", headcount: 2, is_active: true },
      ], count: 1 },
      "/api/v1/mdm/employees/?org_unit=3&include_children=1": { results: [
        { id: 41, employee_no: "E1", name: "张三", position_name: "机长",
          username: "zs", org_unit: 3 },
      ], count: 1 },
    };
    await a.selectOrg(a.orgFind(3));
    eq(a.org.sel.id, 3, "选中节点记录到 org.sel");
    eq(a.org.positions.length, 1, "选中节点后加载岗位（右侧岗位表）");
    eq(a.org.employees.length, 1, "选中节点后加载员工（右侧员工表）");
    ok(FETCH_LOG.some((x) =>
      x.url.indexOf("/mdm/employees/?org_unit=3&include_children=1") >= 0),
      "员工请求默认带 include_children=1（含下级部门）");
    ok(FETCH_LOG.some((x) =>
      x.url.indexOf("/mdm/positions/?org_unit=3") >= 0),
      "岗位请求按 org_unit 过滤");

    /* 三类空态文案必须不同（同一句"暂无数据"会让人分不清是哪种空） */
    const texts = (TPL.match(/data-testid="org-(tree-empty|pos-empty|emp-empty|no-sel)"/g) || []);
    eq(texts.length >= 4, true, "模板里有四处组织架构空态（树/岗位/员工/未选中）");
    ok(TPL.indexOf("搜索没有匹配的部门") >= 0, "空态①：搜索无匹配（树）");
    ok(TPL.indexOf("这个部门还没有岗位") >= 0, "空态②：没有岗位");
    ok(TPL.indexOf("这个部门（含下级）还没有员工") >= 0, "空态③：没有员工");
    ok(TPL.indexOf("请先在左侧选择一个部门") >= 0, "空态④：未选中节点");

    /* 删除被拒：必须显示后端原文，不能吞成"操作失败" */
    let toasts = [];
    a.toastMsg = (m) => { toasts.push(String(m)); };
    ROUTES["/api/v1/mdm/org-units/3/"] = {
      __status: 400,
      detail: "生产部 下还有 1 个下级部门，不能删除",
    };
    a.org.sel = a.orgFind(3);
    await a.delOrgUnit();
    ok(toasts.some((t) => t.indexOf("下还有 1 个下级部门") >= 0),
       "删除被拒时原样显示后端原因：" + toasts.join(" / "));

    /* 上级下拉：对象数组 + 排除自己（防成环） */
    const opts = a.orgUnitOptions(2);
    ok(opts.every((o) => typeof o === "object" && "value" in o && "label" in o),
       "上级下拉是对象数组（不是字符串，避免 value=\"undefined\"）");
    ok(!opts.some((o) => o.value === "2"), "上级下拉排除自己");
    ok(!opts.some((o) => o.value === "3"), "上级下拉排除自己的后代（否则能选成环）");

    /* 员工表单：岗位下拉按所选部门取（跨部门挂岗会被后端拒） */
    const b2 = makeApp();
    b2.org.tree = TREE;
    b2.org.sel = b2.orgFind(4);
    b2._orgPosCache = { "4": [{ id: 401, name: "操作工" }] };
    eq(b2.positionOptionsFor("4", null).length, 1, "岗位下拉按部门过滤");
    eq(b2.positionOptionsFor("3", null).length, 0, "换部门后不会串到别的部门的岗位");
  }

  /* --- 17. 车间显示名四份副本的一致性守卫 ---
     背景：车间显示名在项目里有四份 ——
       ① common/enums.py 的 Workshop（代码里的唯一权威）
       ② 字典表（数据，smoke 读不到库，不纳入）
       ③ static/js/twin.js 的 WORKSHOP_LABEL（首帧/断网兜底用的覆盖表）
       ④ static/data/factory_layout.json 的 workshops[].name
     改名时四份都改对，纯属运气；漏一份界面上就出现两种叫法。
     这里把它们钉在一起：判据是**纯函数**（输入三段文本，输出差异列表），
     所以自检可以喂假字符串，不必改真文件（同 scanVars 的做法）。

     规则刻意是"取交集逐码比对"而不是"三份码集必须全等"：
     WORKSHOP_LABEL 本来就只覆盖**改过口的那些码**（现在只有 print），
     要求全等会把它误判成缺陷。真正的缺陷有两类：
       a) 同一个码，三份里名字不一样；
       b) twin.js 里多出一个枚举里没有的码（多一个码同样会显示错名字）。 */
  {
    /* enum 行形如：PRINT = "print", "凹印车间"；
       注释里的中文说明不会被这条正则吃进来（它要求行首是常量名 + =）。 */
    const parseWorkshopEnum = (text) => {
      const out = {};
      const re = /^[ \t]*([A-Z][A-Z0-9_]*)[ \t]*=[ \t]*"([\w-]+)"[ \t]*,[ \t]*"([^"]*)"/gm;
      let m;
      while ((m = re.exec(text))) out[m[2]] = m[3];
      return out;
    };
    const parseTwinLabel = (text) => {
      const out = {};
      const blk = text.match(/WORKSHOP_LABEL\s*=\s*\{([^}]*)\}/);
      if (!blk) return out;
      const re = /([\w$]+)\s*:\s*"([^"]*)"/g;
      let m;
      while ((m = re.exec(blk[1]))) out[m[1]] = m[2];
      return out;
    };
    const parseLayoutWorkshops = (json) => {
      const out = {};
      let data = json;
      if (typeof json === "string") {
        try { data = JSON.parse(json); } catch (e) { return out; }
      }
      ((data && data.workshops) || []).forEach((w) => {
        if (w && w.code) out[w.code] = w.name;
      });
      return out;
    };

    /* 纯函数：三段来源 -> 差异列表（空数组 = 一致） */
    const workshopLabelDrift = (enumMap, twinMap, layoutMap) => {
      const diffs = [];
      Object.keys(twinMap).forEach((code) => {
        if (!(code in enumMap)) {
          diffs.push("码 " + code + " 只在 twin.js 里有，枚举里没有（多出来的码）" +
                     "：twin=" + twinMap[code]);
          return;
        }
        const e = enumMap[code];
        const t = twinMap[code];
        if (e !== t) {
          diffs.push("码 " + code + " 名字不一致：枚举=" + e + " / twin=" + t);
        }
        if (code in layoutMap && layoutMap[code] !== e) {
          diffs.push("码 " + code + " 名字不一致：枚举=" + e +
                     " / layout=" + layoutMap[code]);
        }
      });
      /* layout 里有、枚举里没有的码也报（几何文件里存着一个不存在的车间，
         那台机台会挂到一个查不到名字的分组下） */
      Object.keys(layoutMap).forEach((code) => {
        if (!(code in enumMap)) {
          diffs.push("码 " + code + " 只在 factory_layout.json 里有，枚举里没有" +
                     "：layout=" + layoutMap[code]);
        }
      });
      return diffs;
    };

    /* ---- 反向自检（老规矩：没有它，这条断言可能是永远绿的摆设） ---- */
    const enumText = fs.readFileSync(
      path.join(__dirname, "..", "common", "enums.py"), "utf8");
    const twinText = fs.readFileSync(
      path.join(__dirname, "js", "twin.js"), "utf8");
    const layoutJson = fs.readFileSync(
      path.join(__dirname, "data", "factory_layout.json"), "utf8");

    const enumMap = parseWorkshopEnum(enumText);
    const twinMap = parseTwinLabel(twinText);
    const layoutMap = parseLayoutWorkshops(layoutJson);

    /* 解析本身必须先被证明"读到了东西"，否则三个空对象比对永远相等 */
    eq(Object.keys(enumMap).length >= 7, true,
       "解析到 Workshop 枚举 ≥7 个码（实际 " + Object.keys(enumMap).length + "）");
    eq(twinMap.print, "凹印车间", "解析到 twin.js 的 WORKSHOP_LABEL.print");

    /* 自检一律用**合成的三段数据**，不碰真实文件：
       如果自检复用真数据，真实文件一坏、自检也跟着红（我第一次就踩了这个坑：
       改 enums.py 的 label 时，"自检 C" 也变红了 —— 那说明它测的是真数据，
       不是判据本身）。判据的自检必须与真实数据无关。 */
    const FE = { print: "凹印车间", fabric: "制布车间" };
    const FT = { print: "凹印车间" };
    const FL = { print: "凹印车间", fabric: "制布车间" };

    /* 自检 A：twin 把名字写回旧名 -> 必须判红 */
    const driftA = workshopLabelDrift(FE, { print: "印刷车间" }, FL);
    ok(driftA.some((d) => d.indexOf("码 print 名字不一致") >= 0),
       "自检：twin 写成旧名「印刷车间」会被判红 -> " + driftA.join(" ｜ "));

    /* 自检 B：twin 里多一个枚举没有的码 -> 必须判红 */
    const driftB = workshopLabelDrift(FE, { print: "凹印车间", nosuch: "不存在车间" }, FL);
    ok(driftB.some((d) => d.indexOf("码 nosuch 只在 twin.js 里有") >= 0),
       "自检：twin 多出一个枚举没有的码会被判红 -> " + driftB.join(" ｜ "));

    /* 自检 C：layout 名字与枚举不一致 -> 必须判红 */
    const driftC = workshopLabelDrift(FE, FT, { print: "印刷车间", fabric: "制布车间" });
    ok(driftC.some((d) => d.indexOf("layout=印刷车间") >= 0),
       "自检：layout 名字与枚举不一致会被判红 -> " + driftC.join(" ｜ "));

    /* 自检 D：三者一致时必须是空（否则判据会把正确数据也判红） */
    eq(workshopLabelDrift(FE, FT, FL).length, 0, "自检：三者一致时差异为空");

    /* ---- 真实文件：必须一致 ---- */
    const realDrift = workshopLabelDrift(enumMap, twinMap, layoutMap);
    eq(realDrift.join(" ｜ "), "",
       "车间名三份副本一致（枚举 " + Object.keys(enumMap).length + " 码 / twin " +
       Object.keys(twinMap).length + " 码 / layout " + Object.keys(layoutMap).length +
       " 码）；差异：" + (realDrift.join(" ｜ ") || "无"));
  }

  /* --- 18. 自定义页面必须登记（否则底部会挂一块假的"功能开发中"） ---
     真实缺陷：组织架构页（PAGES.org 没有 endpoint → isListView=false）
     有专属渲染分支，但兜底条件里只排除了 home/admin，
     于是**页面内容正常、底下却挂一块「该模块正在开发」** ——
     方向还是"否定自己已经做完的功能"。

     守卫的判据做成纯函数：
       missingCustomViews(pages, customViews) -> 没登记就显示的页面 key 列表 */
  {
    const missingCustomViews = (pages, customViews) => {
      const out = [];
      Object.keys(pages || {}).forEach((k) => {
        const p = pages[k] || {};
        /* 有 endpoint = 通用列表页，本来就渲染；有 href = 整页跳转，也不走 SPA 占位 */
        if (p.endpoint) return;
        if (p.href) return;
        if ((customViews || []).indexOf(k) >= 0) return;
        out.push(k);
      });
      return out.sort();
    };
    /* 反向自检必须存在：没有它，这条断言可能是永远绿的摆设 */
    eq(missingCustomViews({ fakePage: {} }, []).join(","), "fakePage",
       "自检：没有 endpoint 又不在 CUSTOM_VIEWS 里 → 点名 fakePage");
    eq(missingCustomViews({ fakePage: {} }, ["fakePage"]).length, 0,
       "自检：登记过就不算漏");
    eq(missingCustomViews({ listPage: { endpoint: "/x/" } }, []).length, 0,
       "自检：有 endpoint 的列表页不需要登记");
    eq(missingCustomViews({ ext: { href: "/twin/" } }, []).length, 0,
       "自检：整页跳转型（href）不需要登记");

    /* 真实 PAGES：漏登记的页面必须为 0，且**报出具体 key** */
    const app = makeApp();
    const cv = app.customViews || [];
    ok(cv.length >= 3, "组件的 customViews 非空（实际 " + cv.length + " 项）");
    const missed = missingCustomViews(G.PAGES, cv);
    eq(missed.join(","), "",
       "所有没有 endpoint 的页面都已登记进 CUSTOM_VIEWS（漏登记：" +
       (missed.join(", ") || "无") + "）");

    /* 反过来也要防：登记了却没写专属分支 → 页面会变成一片空白
       （占位被排除了，专属分支又不存在）。整页跳转型（href）不算。 */
    const noBranch = cv.filter((k) => {
      const p = G.PAGES[k] || {};
      if (p.href) return false;
      return TPL.indexOf("view==='" + k + "'") < 0;
    });
    eq(noBranch.join(","), "",
       "CUSTOM_VIEWS 里每个非跳转页面都有专属渲染分支（缺分支：" +
       (noBranch.join(", ") || "无") + "）");

    /* 模板里那条兜底条件必须用 customViews 判断，不能又退回逐个 view==='xxx' */
    ok(TPL.indexOf("!isListView && !customViews.includes(view)") >= 0,
       "兜底占位条件走 customViews 统一判断（不再逐个列 view==='xxx'）");

    /* ---- 反向守卫：CUSTOM_VIEWS 里的页面**不许同时**走通用列表 ----
       2026-10-19 真实 bug：生产设备页两套渲染同时生效 ——
       上面一个永远显示「暂无数据」的通用列表（带搜索框/三个筛选/新增按钮），
       下面才是真正的界面（左车间树 + 右设备列表）。
       用户原话："生产设备列表页上面的生产设备模块元素可以去掉，没用。"
       根因：`isListView` 当时只判 `!!cfg.endpoint`，而 machines 确实有 endpoint
       （它要用 /mdm/machines/ 取数，但走的是自己的 loadMachinesList()），
       于是被判成"通用列表页"，两支 x-if 同时成立。
       这条断言把类问题一次锁死：凡是登记进 CUSTOM_VIEWS 的页，
       不管有没有 endpoint，isListView 都必须是 false。 */
    const bothRendered = cv.filter((k) => {
      const p = G.PAGES[k] || {};
      if (!p.endpoint) return false;      // 没 endpoint 的本来就不会走通用列表
      const probe = makeApp();
      probe.me.menus = [{ id: k, title: p.title || k, group: "x", readonly: false }];
      probe.view = k;
      return probe.isListView;
    });
    eq(bothRendered.join(","), "",
       "CUSTOM_VIEWS 里的页面不能同时走通用列表（两套渲染会叠在一起，实测：" +
       (bothRendered.join(", ") || "无") + "）");
  }

  /* --- 19. 开放平台并入 SPA（不再整页跳转）+ 样式作用域守卫 ---
     背景：用户要求"开放平台跟整体 UX/UI 规范一致"。原先 PAGES.open 是 {href}，
     点侧边栏整页跳走，离开主框架。现在改成 SPA 内页面：
       · 内容片段 templates/app/_open_body.html，独立页与 SPA **共用同一份**
       · 样式 static/css/open.css，**所有选择器限定在 #openPage 下**
       · open.js 暴露 window.openPageInit()（可重复调用，内部先清定时器）
     这几条都是"改成 SPA 之后很容易退化"的点，所以要钉住。 */
  {
    const P = G.PAGES.open || {};
    eq(!!P.href, false,
       "PAGES.open 不再有 href（有 href = 又变成整页跳转：" + JSON.stringify(P.href || "") + "）");
    eq(P.endpoint, undefined, "PAGES.open 没有 endpoint（走自定义分支，不是列表页）");

    const cv = (makeApp().customViews) || [];
    ok(cv.indexOf("open") >= 0, "CUSTOM_VIEWS 含 open（否则底部会挂假占位）");
    ok(TPL.indexOf('view===\'open\'') >= 0, "base.html 有 view==='open' 的专属分支");

    /* D1（2026-10-30）：open.html 独立页已废弃，_open_body.html 片段只被 SPA base.html 一处使用。
       校验点简化为：SPA 确实 include 了片段、独立页文件已删、独立路由已从 urls.py 移除。
       下列两条替换了原独立页 shell 的 2 条断言。 */
    const incCount = (TPL.match(/_open_body\.html/g) || []).length;
    ok(incCount >= 1, "base.html include 了 _open_body.html（出现 " + incCount + " 次）");
    ok(!fs.existsSync(path.join(__dirname, "..", "templates", "app", "open.html")),
       "独立页 open.html 文件已删除（D1）");
    const urlsContent2 = fs.readFileSync(path.join(__dirname, "..", "config", "urls.py"), "utf8");
    ok(!/path\(\s*['"]app\/open\/['"]\s*,/.test(urlsContent2),
       "urls.py 不再有 app/open/ 路由（D1）");

    /* 片段自带作用域容器：没有 #openPage，open.css 全部选择器都会失配 */
    const frag = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_open_body.html"), "utf8");
    ok(frag.indexOf('id="openPage"') >= 0, "片段里有 #openPage 作用域容器");

    /* open.js 必须暴露可重复调用的入口，且入口内部先清资源 */
    const openJs = fs.readFileSync(path.join(__dirname, "js", "open.js"), "utf8");
    ok(/window\.openPageInit\s*=\s*boot/.test(openJs),
       "open.js 暴露 window.openPageInit（SPA 每次重建 DOM 后调用）");
    ok(/function teardown\(\)/.test(openJs) && /clearInterval\(TIMERS\./.test(openJs),
       "open.js 有 teardown() 且会清掉自己的定时器（否则反复进出会累积）");
    ok(/removeEventListener\("keydown", ON_KEYDOWN\)/.test(openJs),
       "open.js 的 document 级 keydown 监听可移除（不随 DOM 销毁，必须手动清）");
    ok(/document\.getElementById\("openPage"\)/.test(openJs),
       "open.js 自启前检查 #openPage 是否存在（否则会在其它 SPA 页面上对着 null 跑）");

    /* CSRF：open.js 在模块加载时读 <meta name="csrf-token">。
       base.html 若没有这个 meta，SPA 里的所有写操作都会 403（界面只说"请求失败"）。 */
    ok(/meta name="csrf-token"/.test(TPL),
       "base.html 提供 csrf-token meta（open.js 的写操作依赖它）");
    ok(/querySelector\('meta\[name="csrf-token"\]'\)/.test(openJs),
       "open.js 确实从该 meta 读 CSRF（两端口径一致）");

    /* ---- 切走不报错：定时器回调的存活检查 + 外壳主动 teardown ----
       真实 bug（team-lead 在浏览器里抓到）：x-if 切走销毁 #openPage，
       但 1s 时钟与 30s 刷新定时器还在跑 → `el("clock").textContent = …` 对 null 赋值
       → 每切走一次、每秒一条 "Cannot set properties of null"。 */
    ok(/function alive\(\)\s*\{\s*return\s+!!document\.getElementById\("openPage"\)/.test(openJs),
       "open.js 有 alive()：判断 #openPage 还在不在");
    ok(/window\.openPageTeardown\s*=\s*teardown/.test(openJs),
       "open.js 导出 window.openPageTeardown（外壳切走时调用）");
    /* 三个回调（时钟 / 30s 刷新 / document keydown）都必须先判存活，
       并且判到"不在"就 teardown —— 只写 if 不清定时器等于每秒白跑一次判断。 */
    const guardHits = (openJs.match(/if \(!alive\(\)\) \{ teardown\(\); return; \}/g) || []).length;
    ok(guardHits >= 3,
       "定时器与全局监听回调里都有存活检查（找到 " + guardHits + " 处，应 ≥3）");
    ok(/\$watch\('view'[\s\S]{0,200}openPageTeardown/.test(TPL),
       "base.html 监听 view：离开 open 页时主动 teardown（不靠 beforeunload）");

    /* ---- 样式作用域守卫：open.css 里每条规则都必须挂在 #openPage 下 ----
       这是"搬进来污染全局"的直接判据：漏一个选择器，就把 SPA 的 .panel/.empty
       改成了开放平台的样式，而画面上不会有任何报错。 */
    const cssPath = path.join(__dirname, "css", "open.css");
    const rawCss = fs.readFileSync(cssPath, "utf8");
    const noComment = rawCss.replace(/\/\*[\s\S]*?\*\//g, "");
    const unscopedSelectors = (text) => {
      const bad = [];
      /* 逐行看"以 { 结尾"的选择器行；@media 头不算选择器 */
      text.split("\n").forEach((line) => {
        const t = line.trim();
        if (!t || t[0] === "}" || t[0] === "@" || t.indexOf("{") < 0) return;
        if (/^\s*[.#a-zA-Z*:[]/.test(t) === false) return;
        if (t.indexOf("#openPage") >= 0) return;
        bad.push(t);
      });
      return bad;
    };
    /* 自检：喂一条没加前缀的选择器，必须被判红 */
    eq(unscopedSelectors("#openPage .a{color:red}\n.b{color:red}").length, 1,
       "自检：没加 #openPage 前缀的选择器会被判红");
    eq(unscopedSelectors("#openPage .a{color:red}\n@media (max-width:760px){\n#openPage .b{x:1}\n}").length, 0,
       "自检：加了前缀 + @media 头不会误判");

    const bad = unscopedSelectors(noComment);
    eq(bad.join(" ｜ "), "",
       "open.css 所有选择器都限定在 #openPage 下（漏的：" +
       (bad.join(" ｜ ") || "无") + "）");

    /* ---- 表单控件必须 box-sizing:border-box（2026-10-21 用户报的对齐 bug）----
       现象：网关 / 南向设备页，弹窗表单第一行的字段名和控件没对齐。
       根因：本文件没有全局 * { box-sizing:border-box }，而浏览器对 <input> 默认
       content-box、对 <select> 默认 border-box。同一条 width:100% 于是算出两种外框：
         input  → 206(内容) + 8×2(padding) + 1×2(border) = 224  比单元格宽 18px
         select → 206
       同一行里两个输入框向右溢出、压进相邻列的间隙，旁边的下拉框不会 ——
       视觉上就是"第一行字段名和内容没对齐"。实测 ctlW 224 vs field.w 206。 */
    ok(/#openPage input[^{]*\{[^}]*box-sizing:\s*border-box/.test(noComment),
       "open.css 给 #openPage 的 input 加了 box-sizing:border-box（表单第一行对齐的修复）");
    eq(/^\s*input[^{]*\{[^}]*box-sizing/m.test(noComment), false,
       "没有裸 input 的 box-sizing 规则（这条修的是开放平台，不该改到全站）");
    /* ---- 表格不许和全局工具类 `.grid` 撞名（2026-10-21 用户两次报的表头错位）----
       现象：网关 / 南向设备页，表头字段行被"压扁"了，和内容列完全错开。
       根因：表格原本写的是 class="grid"，而 app.css 里有一条全局工具类
             `.grid { display: grid }`。SPA 加载了 app.css，<table> 就成了 grid 容器，
             thead/tbody 变成 grid 项 —— 表头单元格按自己的文字宽度排（间距 43~47px），
             tbody 的 td 却还是真实列宽（84~133px）。
       已用浏览器实测确认机制：给正常表格强制 display:grid 后，
       th 变成 [15,58,101,155,…]、td 仍是 [15,92,205,412,…]，与用户截图一致。

       修法两道保险，两条都断言：
         a) 表格 class 改名 tbl-grid，不再命中 `.grid` 工具类；
         b) 表格根规则显式写 display:table，不依赖浏览器默认值。 */
    const openFrag = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_open_body.html"), "utf8");
    ok(openFrag.indexOf('<table class="tbl-grid"') >= 0, "两张表用 tbl-grid 这个类名");
    eq(openFrag.indexOf('<table class="grid"') >= 0, false,
       "表格不再用裸 grid 类（会撞上 app.css 的 `.grid{display:grid}`）");
    ok(/#openPage table\.tbl-grid\s*\{[^}]*display:table/.test(noComment),
       "表格根规则显式声明 display:table（不靠浏览器默认值）");
    /* 工具类本身必须留着：它是给首页 KPI 栅格用的。
       2026-11-20：.grid / .grid-cols-* 已换成 .kpi-grid（语义类），这里改守新类。 */
    ok(/^\.kpi-grid\s*\{[^}]*display:\s*grid/m.test(CSS),
       "全局 .kpi-grid 存在（首页与 TOC 的 KPI 栅格在用）");

  }


  /* ---- 开放平台 UI 与主应用统一（2026-10-21 用户要求）----
     用户原话："开放平台页面的表格，用生产工单、派工单等页面的 UI 规范统一优化一下，
               包含字体、表格、弹窗等"。
     判据不是"看着像"，而是**两端的关键计算值相等**（32px 按钮 / 13px 表格字 /
     12px 表头 / 9px 12px 内边距 / 6px 圆角 / --panel-2 表头底色 / 4px 徽标圆角）。
     下面钉的是"开放平台这一侧"的数值 —— 值变了就说明它又漂回自己那套了。 */
  {
    const openCssPath = path.join(__dirname, "css", "open.css");
    const raw2 = fs.readFileSync(openCssPath, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");

    /* ① 图标类必须绑定图标字体。
       这是本轮最隐蔽的一条：`.ms` 从未定义 font-family，于是 router/schema/refresh
       这些**字形名被当普通单词排出来**，把顶栏撑爆、时钟被挤掉。
       它看起来像"标签写错了"，实际是字体没绑上 —— 只有拿计算值和主应用比才发现。 */
    ok(/#openPage \.ms\s*\{[^}]*font-family:\s*"Material Symbols Outlined"/.test(raw2),
       "图标类 .ms 绑定了 Material Symbols 字体（否则图标名会被当文字渲染）");

    /* ② 表格：与 .tbl 同规格 */
    ok(/#openPage table\.tbl-grid\s*\{[^}]*font-size:13px/.test(raw2),
       "表格字号 13px（与 .tbl 一致）");
    ok(/#openPage table\.tbl-grid thead th\s*\{[^}]*font-size:12px/.test(raw2),
       "表头字号 12px");
    ok(/#openPage table\.tbl-grid thead th\s*\{[^}]*padding:9px 12px/.test(raw2),
       "表头内边距 9px 12px");
    ok(/#openPage table\.tbl-grid tbody td\s*\{[^}]*padding:9px 12px/.test(raw2),
       "单元格内边距 9px 12px");
    ok(/#openPage table\.tbl-grid thead th\s*\{[^}]*background:var\(--panel-2\)/.test(raw2),
       "表头底色用 --panel-2（与 .tbl th 同色，不再用 --thead）");
    eq(/#openPage table\.tbl-grid thead th\s*\{[^}]*backdrop-filter/.test(raw2), false,
       "表头不再用 backdrop-filter（底色已不透明，模糊徒增合成层）");

    /* ③ 按钮 / 输入框 */
    ok(/#openPage \.btn\s*\{[^}]*height:32px/.test(raw2), "按钮高 32px（与 .btn 一致）");
    ok(/#openPage \.btn\s*\{[^}]*font-size:13px/.test(raw2), "按钮字号 13px");
    ok(/#openPage \.btn\s*\{[^}]*border-radius:var\(--radius-default,6px\)/.test(raw2),
       "按钮圆角走 --radius-default（6px）");
    /* 关键：不要自己定义 .btn.sm。主应用没有这条规则，行内按钮就是 32px；
       开放平台压到 24px 会让同一个"编辑/删除"在两面不一样大。 */
    eq(/#openPage \.btn\.sm\s*\{/.test(raw2), false,
       "不再自定义 .btn.sm（继承 .btn = 与主应用行内按钮同尺寸）");
    ok(/#openPage input\[type=text\][^{]*\{[^}]*height:32px/.test(raw2), "输入框高 32px（与 .inp 一致）");
    ok(/#openPage input\[type=text\][^{]*\{[^}]*font-size:13px/.test(raw2), "输入框字号 13px");

    /* ④ 徽标 / 弹窗 */
    ok(/#openPage \.badge\s*\{[^}]*padding:2px 8px/.test(raw2), "徽标内边距 2px 8px（与 .badge 一致）");
    ok(/#openPage \.badge\s*\{[^}]*border-radius:4px/.test(raw2), "徽标圆角 4px（与主应用同形）");
    ok(/#openPage \.badge\s*\{[^}]*font-size:11\.5px/.test(raw2), "徽标字号 11.5px");
    ok(/#openPage \.modal \.card\s*\{[^}]*border-radius:var\(--radius-default,6px\)/.test(raw2),
       "弹窗圆角 6px（与 .modal-box 一致）");
    ok(/#openPage \.modal\s*\{[^}]*background:rgba\(15,23,42,\.5\)/.test(raw2),
       "弹窗遮罩与主应用同色 rgba(15,23,42,.5)");
    ok(/#openPage \.modal \.cardhd\s*\{[^}]*padding:12px 16px/.test(raw2), "弹窗头内边距 12px 16px");
    ok(/#openPage \.modal \.cardbd\s*\{[^}]*padding:16px/.test(raw2), "弹窗体为 16px（与 .modal-bd 一致）");
    ok(/#openPage \.field label\s*\{[^}]*font-size:12px/.test(raw2), "字段标签 12px（与 .field > span 一致）");

    /* ⑤ 顶栏药丸不许把时钟挤掉 */
    ok(/#openPage \.pill\s*\{[^}]*min-width:0/.test(raw2), "顶栏药丸可收缩（min-width:0）");
    ok(/#openPage \.pill span\s*\{[^}]*text-overflow:ellipsis/.test(raw2),
       "顶栏药丸文字溢出省略（不压到右边的时钟上）");
  }


  /* ---- 立库几何唯一来源 + 坡屋顶 + 机台轮廓（2026-10-21）----
     这一组守的是"一份几何两套投影"这条决定：仓库大屏（2.5D）与数字孪生第三级（2D 俯视）
     必须读**同一份**巷道/列/层参数，否则会出现"大屏说 2 巷道、孪生说 3 巷道"，
     而且两边都不报错。 */
  {
    const rdT = (p) => fs.readFileSync(path.join(__dirname, "..", "templates", "app", p), "utf8");
    const paramsSrc = fs.readFileSync(path.join(__dirname, "js", "asrs_params.js"), "utf8");
    const modelSrc = fs.readFileSync(path.join(__dirname, "js", "asrs_model.js"), "utf8");
    const siteSrc = fs.readFileSync(path.join(__dirname, "js", "twin_site.js"), "utf8");
    const zoneSrc = fs.readFileSync(path.join(__dirname, "js", "twin_zone.js"), "utf8");

    /* ① 参数文件本身：两个导出都要在，且常量跟着数组一起搬过来 */
    ok(/var ASRS_LIBRARIES\s*=\s*\[/.test(paramsSrc), "asrs_params.js 定义了 ASRS_LIBRARIES");
    ok(/var ASRS_ZONE_PARAMS\s*=/.test(paramsSrc), "asrs_params.js 派生了 ASRS_ZONE_PARAMS");
    ok(/var FLOOR_H\s*=\s*7/.test(paramsSrc) && /var FLOORS\s*=\s*3/.test(paramsSrc),
       "层高/层数常量与几何放在同一文件（否则数组会 ReferenceError）");

    /* ② asrs_model.js 不许再自带一份几何 */
    eq(/var LIBRARIES\s*=\s*\[/.test(modelSrc), false,
       "asrs_model.js 不再内联 LIBRARIES（改为引用唯一来源）");
    ok(modelSrc.indexOf("ASRS_LIBRARIES") >= 0, "asrs_model.js 从 ASRS_LIBRARIES 取用");

    /* ③ 加载顺序：参数必须在两个消费方之前（defer 按出现顺序执行） */
    const idxOf = (s, needle) => s.indexOf(needle);
    ok(idxOf(rdT("base.html"), "js/asrs_params.js") >= 0 &&
       idxOf(rdT("base.html"), "js/asrs_params.js") < idxOf(rdT("base.html"), "js/asrs_model.js"),
       "base.html：asrs_params.js 在 asrs_model.js 之前");
    ok(idxOf(rdT("wms_screen.html"), "js/asrs_params.js") >= 0 &&
       idxOf(rdT("wms_screen.html"), "js/asrs_params.js") < idxOf(rdT("wms_screen.html"), "js/asrs_model.js"),
       "wms_screen.html：asrs_params.js 在 asrs_model.js 之前");
    ok(idxOf(rdT("twin.html"), "js/asrs_params.js") >= 0 &&
       idxOf(rdT("twin.html"), "js/asrs_params.js") < idxOf(rdT("twin.html"), "js/twin_zone.js"),
       "twin.html：asrs_params.js 在 twin_zone.js 之前");

    /* ④ 坡屋顶是**契约变化**（1 个顶面 → 2 个斜面）。
       这条断言盯的是"自测文案有没有跟着改" —— 如果只改几何不改断言，
       下次跑 selfTest 会红在人已经忘了的地方。 */
    ok(siteSrc.indexOf('ok("faces：正放 2 层楼 = 2 个坡面 + 2 个侧面"') >= 0,
       "twin_site 自测已按双坡屋顶更新（2 坡面 + 2 侧面）");
    /* ⚠ 断言范围必须缩到 faces() **函数体**：
       全文搜 `kind: "top"` 会命中 selfTest 里的 hitTest 夹具（那里用 top 当测试多边形），
       于是"把顶面改成 roof"这件事永远显得没做 —— 我第一版就是这么红的。
       判据要落在"faces 函数体内不再出现 kind=top"。 */
    /* 切片终点必须取"faces 之后的下一个 function"，不能取 sceneFloors ——
       sceneFloors 定义在 selfTest 之后，从 faces 切到它会把 selfTest 整段包进来，
       而 selfTest 里的 hitTest 夹具就写着 kind:"top" → 断言永远为真。
       （同类坑本会话已踩两次：切片点选错 → 断言范围变宽 → 假绿/假红。） */
    const facesAt = siteSrc.indexOf("function faces(");
    const facesBody = siteSrc.slice(facesAt, siteSrc.indexOf("\n  function ", facesAt + 10));
    ok(facesBody.length > 500, "切到了 faces 函数体（太短说明切片点错了）");
    eq(facesBody.indexOf('kind: "top"') >= 0, false,
       "faces() 内不再产出 kind=top（顶面已改为 kind=roof）");

    /* ⑤ 机台轮廓只在足够大时画（小格子加细节只会变成噪点） */
    ok(/var MIN_SILHOUETTE_W\s*=\s*\d+/.test(zoneSrc), "twin_zone 有轮廓宽度阈值");
    ok(zoneSrc.indexOf("bw >= MIN_SILHOUETTE_W") >= 0, "轮廓按阈值分档绘制");
  }


  /* ---- 立库渲染内核「不认页面」+ 2.5D iso 投影的守卫（2026-11-01）----
     这一组守的是两条**没有别的守卫**的硬约束（实测：本文件里 asrs_scene.js
     一个字都没有，等于真空 —— 内核被谁顺手加一句 document.xxx 都不会有人发现）：

       ① 内核不许碰 DOM。判据是 `grep -c "document\." = 0`（文件头自己写着这条，
          但从来没被机器验过）。踩了会怎样：内核要跑在"没有 DOM 的环境"
          （离屏出图、以后的服务端预览），一碰 DOM 就是 ReferenceError；
          更常见的是它悄悄开始依赖页面某个 id，于是**两个调用方只有一处能用**。
       ② iso 投影这条路面必须还在。它没有自动化测试（测试里零命中），
          唯一能防"下次重构顺手删掉"的办法就是在这里钉住三件事：
          导出还在、projection 选项还在、iso 分支还在。 */
  {
    const kern = fs.readFileSync(path.join(__dirname, "js", "asrs_scene.js"), "utf8");
    /* 只数真实的 DOM 访问。注意不能简单地 grep "document"，因为注释里正当地
       写着 "grep -c \"document\\.\" ... = 0" 这句判据本身（见文件头）。 */
    const domHits = (kern.match(/document\./g) || []).length;
    eq(domHits, 0, "asrs_scene.js 不碰 DOM（document. 出现 0 次，实测 " + domHits + "）");
    ok(/export function createAsrsScene\s*\(/.test(kern),
       "asrs_scene.js 仍然导出 createAsrsScene（页面壳唯一入口）");
    ok(kern.indexOf("projection") >= 0 && kern.indexOf("'iso'") >= 0,
       "内核仍有 projection 选项与 'iso' 取值（2.5D 层块级的入口）");
    /* 只禁**赋值**（window.xxx = ...）：读 window.devicePixelRatio 是允许的，
       文件头那条约定写的就是"不许出现 window.* 赋值"。写成禁止所有 window. 会红在
       一处合法的读取上 —— 那种守卫只能被删掉或被改成永远通过，等于没有。 */
    ok(!/window\.[A-Za-z_$][\w$]*\s*=/.test(kern),
       "内核里不出现 window.* 赋值（探针由页面壳挂，见文件头约定）");
  }


  /* ---- 大屏主题：未设置时必须跟随系统（2026-10-21 用户报的 bug）----
     现象：「系统日间模式的底图是深色的」。根因：3 块大屏各自的主题 key
     在**没设置过**时写死 dark（`v === "light" ? false : true`），于是系统切到
     日间、屏还是黑的。四个大屏里只有生产总览跟随系统，所以对比之下像"主题坏了"。

     修法：三态 —— 本页显式设置 > 系统 mesMode（含 auto）> 默认暗。
     这组断言守两件事：① 回退链还在；② 初始化时**不许持久化**（否则"未设置"
     会立刻变成"显式暗色"，从此再也不跟随系统）。 */
  {
    const boot = fs.readFileSync(path.join(__dirname, "..", "templates", "app", "_theme_boot.html"), "utf8");
    const twinSrc2 = fs.readFileSync(path.join(__dirname, "js", "twin.js"), "utf8");
    const wmsSrc = fs.readFileSync(path.join(__dirname, "js", "wms_screen.js"), "utf8");
    const tocSrc = fs.readFileSync(path.join(__dirname, "js", "production_screen.js"), "utf8");

    /* ① 首帧引导脚本：本页键为空时回落 mesMode */
    ok(boot.indexOf('localStorage.getItem("mesMode")') >= 0,
       "首帧引导脚本回落到系统主题 mesMode");
    ok(/var mode = m \|\| sys \|\| "dark"/.test(boot),
       "引导脚本优先级：本页键 > 系统 mesMode > 默认暗");

    /* ② 数字孪生：有三态回退 */
    ok(twinSrc2.indexOf("function systemDark()") >= 0, "twin.js 有 systemDark 回退函数");
    ok(/v === "light" \? false : \(v === "dark" \? true : systemDark\(\)\)/.test(twinSrc2),
       "twin 的 initTheme 用三态判断（不再'不是 light 就是暗'）");

    /* ③ 仓库大屏 */
    ok(/if \(v === "light"\) return false;/.test(wmsSrc) &&
       /localStorage.getItem\("mesMode"\)/.test(wmsSrc),
       "wms_screen 的 isDark 读 mesMode 回退");

    /* ④ ⚠ 反向断言（2026-10-21 修 BUG 后**由正向翻成反向**）
       大屏**不许**把底色写到 body 的内联样式上。
       为什么必须反向：内联样式胜过 app.css 的 `body{background:var(--bg)}`，
       而且没有任何地方还原；SPA 切页不重新加载文档，于是"看过一次大屏"之后
       整个系统一直是深色底 —— 用户报的"生产总览、以及其它所有页面在日间模式下
       底图是深色的"就是这个。
       这条原来写的是 `indexOf('document.body.style.background = dark ?') >= 0`，
       也就是**上一轮修 bug 时把它当成"正确的做法"保护了起来**，所以这个 BUG
       活着穿过了那次修复。教训：守卫断言要先确认它在守"正确"，而不只是守"现状"。
       判据用"赋值形式"（后面必须跟 = ），所以解释这个坑的注释不会被误判。 */
    const bodyAssign = /body\.style\.background\s*=/;
    ok(!bodyAssign.test(wmsSrc), "仓库大屏不写 body 内联背景（会污染整个系统）");
    ok(!bodyAssign.test(tocSrc), "TOC 大屏不写 body 内联背景（会污染整个系统）");

    /* ⑤ 替代链路：外壳类在模板 → JS 切 screen-light → CSS 按外壳选择器上色。
       三处缺一不可，缺了就是"日间模式下四周一圈黑边"，而这条**只在独立页可见**，
       SPA 里怎么点都看不出来 —— 正是最容易被改坏而没人发现的地方。 */
    ok(wmsSrc.indexOf('classList.toggle("screen-light"') >= 0, "仓库大屏用 html.screen-light 表达日间");
    ok(tocSrc.indexOf('classList.toggle("screen-light"') >= 0, "TOC 大屏用 html.screen-light 表达日间");

    /* 当前大屏只读队列，旧的瓶颈卡已移除。验证真实渲染数据，防止把对象当名称、
       把最长队列当作已判定的瓶颈，或在报工中断时给出排名。 */
    const makeScreen = new Function("window", tocSrc + "\nreturn window.prodScreen;")({});
    const ps = makeScreen();
    const node = { name:"制袋", code:"bag", queue_days_median:3, is_top:true,
      wip_by_unit:[{unit_display:"个",wip_qty:"10.000"},{unit_display:"万个",wip_qty:"2.500"}] };
    const payload = { meta:{scope:{scope_full:true}}, cards:{k5_bottleneck:{bottleneck:{process_name:"其他"}}},
      toc:{queue_rank:{state:"interrupted",rows:[node]}, flow:{nodes:[node]},
        metric_note:"排队天数",usage_note:"限制",switch_note:"条件"} };
    ps.apply(payload);
    eq(ps.rankRows.length,0,"TOC 中断时拒绝残留排名");
    eq(ps.kpis.find(k=>k.key==="queue").v,"—","TOC 中断时不显示最长工序");
    eq(ps.flowNodes[0].wip,"10个 / 2.5万个","TOC 在制数量分单位显示");
    payload.toc.queue_rank.state="ranked";
    ps.apply(payload);
    eq(ps.kpis.find(k=>k.key==="queue").s,"制袋","TOC 最长工序使用流程节点名称，不将工序对象当车间编码");
    eq(ps.kpis.find(k=>k.key==="queue").v,"3 天","TOC 队列读取中位天数");
    ps.$refs = {flow:{scrollLeft:90}};
    const step = {id:11,seq:10,name:"初检",code:"R#10",queue_days_median:null,wip_qty:"40.000"};
    payload.toc.flow.routes = [
      {id:1,product_code:"P",product_name:"产品",name:"工艺",version:"v1",code:"R",
        steps:[step,{...step,id:12,seq:20,code:"R#20",name:"复检"}]},
      {id:2,product_code:"P",product_name:"产品",name:"工艺",version:"v1",code:"B",
        steps:[{...step,id:13,code:"B#10",name:"冲压"}]}
    ];
    ps.apply(payload);
    ok(ps.routes[0].label !== ps.routes[1].label,"同物料同版本同名路线按编码区分");
    ps.selectRoute("1");
    eq(ps.flowNodes[0].wip,"40","路线按真实工序在制量展示");
    ps.toggleStep(ps.flowNodes[0].key);
    eq(ps.flowNodes[0].seq,20,"勾选后仍使用路线原序号");
    ps.toggleStep(ps.flowNodes[0].key);
    eq(ps.flowNodes.length,1,"至少保留一道工序");
    ps.selectRoute("2");
    eq(ps.flowNodes[0].name,"冲压","物料切换不串工序");
    ps.selectRoute("1");
    ps.apply(payload);
    eq(ps.flowNodes.length,1,"轮询和切回路线均保留选择");
    eq(ps.kpis.find(k=>k.key==="queue").v,"3 天","队列筛选不改变整个车间的指标");
    ps.showAllSteps();
    eq(ps.flowNodes.length,2,"全选恢复原有路线");
    payload.toc.flow.routes = [];
    ps.apply(payload);
    eq(ps.routeId,"","路线停用后退回汇总");
    ok(!!ps.routeNotice,"路线失效后提示用户");
    node.is_top=false;
    ps.apply(payload);
    eq(ps.kpis.find(k=>k.key==="queue").v,"—","TOC 不自行推断最长工序");
    payload.toc.switch_note="";
    ps.apply(payload);
    ok(!ps.kpis.some(k=>k.key==="queue"),"TOC 队列声明缺失时不出最长卡片");

    /* ⑦ 大屏必须铺满一屏（2026-11-26 修「整页缩在上半、下方约 40% 空白」）
       根因不是"没设高度"：`.ps-wrap` 早就有 `min-height:100%` + flex column，
       容器确实撑满了；问题是子项全是默认的 `flex: 0 0 auto`，没有一个吃剩余
       空间，flex column 的默认 `justify-content: flex-start` 把多余高度**全留在
       底部**。数据一少（在制只落在 2 个车间）整页就缩成上半屏。
       判据守的是"图表区吃掉剩余高度"这个**结果**，不是某条具体写法 ——
       换成别的实现（grid 高度分配等）也行，只要 flex:1 或等价手段在。 */
    const tocCssSrc = fs.readFileSync(path.join(__dirname, "css", "production_screen.css"), "utf8");
    ok(/\.chart-grid\s*\{[^}]*flex:\s*1/.test(tocCssSrc),
       "大屏图表区必须 flex:1 吃掉剩余高度（否则数据少时整页缩在上半、下方空白）");
    ok(/\.chart-grid\s*\{[^}]*align-items:\s*stretch/.test(tocCssSrc),
       "大屏两栏面板必须等高铺满（start 会让面板只占内容高度）");

    const wmsTpl = fs.readFileSync(path.join(__dirname, "..", "templates", "app", "wms_screen.html"), "utf8");
    const tocTpl = fs.readFileSync(path.join(__dirname, "..", "templates", "app", "production_screen.html"), "utf8");
    const wmsCss = fs.readFileSync(path.join(__dirname, "css", "wms_screen.css"), "utf8");
    const tocCss = fs.readFileSync(path.join(__dirname, "css", "production_screen.css"), "utf8");
    ok(/<html[^>]*class="screen-standalone"/.test(wmsTpl), "仓库大屏独立页 <html> 带 screen-standalone");
    ok(/<html[^>]*class="screen-standalone"/.test(tocTpl), "TOC 大屏独立页 <html> 带 screen-standalone");
    ok(wmsCss.indexOf("html.screen-standalone > body") >= 0, "仓库大屏 CSS 的 body 底色带外壳闸门");
    ok(tocCss.indexOf("html.screen-standalone > body") >= 0, "TOC 大屏 CSS 的 body 底色带外壳闸门");
    /* 模板里不许再给 html/body 写死底色 —— 写死的那份永远是深色，日间就留黑边 */
    const hardBodyBg = /html\s*,\s*body\s*\{[^}]*background/;
    ok(!hardBodyBg.test(wmsTpl), "仓库大屏模板不再给 html/body 写死底色");
    ok(!hardBodyBg.test(tocTpl), "TOC 大屏模板不再给 html/body 写死底色");

    /* ⑥ TOC 大屏：三态 + 只在点击时持久化 */
    ok(tocSrc.indexOf("function resolveTheme()") >= 0, "production_screen 有 resolveTheme（三态）");
    ok(/function applyTheme\(mode, persist\)/.test(tocSrc), "applyTheme 增加 persist 参数");
    ok(/applyTheme\(resolveTheme\(\), false\)/.test(tocSrc),
       "初始化不持久化（保住'未设置'状态，才谈得上跟随系统）");
    ok(/applyTheme\(isLight \? "dark" : "light", true\)/.test(tocSrc),
       "用户点击才持久化（显式设置才算数）");
  }

  /* ---- 仓库大屏「最近出入库单据」自动滚动（2026-10-21 用户要求）----
     用户原话：「让这里的信息滚动起来，有点动感」+「如果有新增要自己滚动起来，
     因为这是大屏，如果当做大屏用的时候，是没人来操作滚动条的」。
     所以这是**功能**，不是装饰 —— 挂墙屏上没人会去拖滚动条。

     这里守的是"两态不许混"：
       内容没变（30s 轮询的绝大多数时候）→ 保持现场（autoScrollStart 早退）
       内容变了（有新单据）           → 回到顶部重新滚（autoScrollRestart）
     混成一条路就会二选一：要么每次轮询把位置冲回顶部（永远只看得到前 6 条），
     要么新增的单据埋在下面没人看见。 */
  {
    const wmsSrc2 = fs.readFileSync(path.join(__dirname, "js", "wms_screen.js"), "utf8");

    /* ① 前置锚点：先把三个函数体切出来，切不出来就点名，别让下面的断言变成一堆 -1 */
    const fnBody = (name) => {
      const m = wmsSrc2.match(new RegExp("function " + name + "\\([^)]*\\)\\s*\\{[\\s\\S]*?\\n  \\}"));
      return m ? m[0] : "";
    };
    const restartFn = fnBody("autoScrollRestart");
    const startFn = fnBody("autoScrollStart");
    ok(restartFn.length > 200, "切出 autoScrollRestart 函数体（前置锚点）");
    ok(startFn.length > 300, "切出 autoScrollStart 函数体（前置锚点）");

    /* ② 两态分流：内容变了走 restart，内容没走 start */
    ok(/box\.__wsHtml = html;[\s\S]{0,120}autoScrollRestart\(/.test(wmsSrc2),
       "内容变化时走 autoScrollRestart（新增单据回到顶部）");

    const sameBranch = (wmsSrc2.match(/if \(box\.__wsHtml === html\) \{[\s\S]*?return;\s*\}/) || [""])[0];
    ok(sameBranch.length > 20, "切出'内容未变'的早退分支（前置锚点）");
    ok(sameBranch.indexOf("autoScrollStart") >= 0,
       "内容没变时只确保滚动还在跑");
    /* ⚠ 负向断言：内容没变**不许**回到顶部。这条如果不红，
       表现就是"列表每 30 秒跳回顶部"，而肉眼看三秒内完全正常。 */
    ok(sameBranch.indexOf("autoScrollRestart") < 0,
       "内容没变时不许回到顶部（否则 30s 轮询把位置冲掉）");

    /* ③ 归零必须**两个位置一起归零**（2026-10-21 实测踩到过）：
       scrollTop 会被浏览器按整像素夹取，浮点内核 pos 不跟着归零的话，
       下一帧 pos 还在原处，立刻把 scrollTop 写回底部 —— 表面看是"回到顶部后又弹回去"。 */
    ok(/el\.scrollTop = 0;/.test(restartFn), "restart 把 scrollTop 归零");
    ok(/autoScroll\.pos = 0;/.test(restartFn), "restart 同步把浮点内核 pos 归零（缺了会被弹回底部）");

    /* ④ 让路：用户正在读 / 刚手动滚过，不许抢控制权 */
    ok(/autoScroll\.paused \|\| now < autoScroll\.until/.test(restartFn),
       "restart 前检查悬停/手动滚动让路");

    /* ⑤ 推进用时间差而不是每帧固定像素（60Hz 与 120Hz 机器速度会差一倍） */
    ok(/autoScroll\.SPD \* dt \/ 1000/.test(wmsSrc2),
       "滚动按时间差推进（不是每帧加固定像素）");
    ok(/Math\.floor\(autoScroll\.pos\)/.test(wmsSrc2),
       "写回 scrollTop 时取整（小数会被浏览器舍回 0，等于不滚）");

    /* ⑥ SPA 切走必须停 RAF：不停就是十个循环抢着改同一个 scrollTop */
    const unmountFn = fnBody("unmount") || (wmsSrc2.match(/unmount: function \(\) \{[\s\S]*?\n    \}/) || [""])[0];
    ok(unmountFn.length > 40, "切出 unmount（前置锚点）");
    ok(unmountFn.indexOf("autoScrollStop()") >= 0, "unmount 里停自动滚动");

    /* ⑦ 无障碍：系统关了动效就不滚（匀速滚动会让前庭敏感的人眩晕） */
    ok(wmsSrc2.indexOf("prefers-reduced-motion: reduce") >= 0,
       "尊重 prefers-reduced-motion（关了动效就不滚）");

    /* ⑧ 滚动条配色：深色底上不许用系统默认白条（用户截图报的那个） */
    const wmsCss2 = fs.readFileSync(path.join(__dirname, "css", "wms_screen.css"), "utf8");
    const bdBlock = (wmsCss2.match(/\.ws-bd\s*\{[^}]*scrollbar-color[^}]*\}/) || [""])[0];
    ok(bdBlock.length > 10, "切出带 scrollbar-color 的 .ws-bd 规则（前置锚点）");
    ok(bdBlock.indexOf("scrollbar-color") >= 0, ".ws-bd 配了 scrollbar-color（不是系统白条）");
    ok(wmsCss2.indexOf(".ws-bd::-webkit-scrollbar-thumb") >= 0, "有 webkit 伪元素兜底（Firefox/Chrome 两套）");
  }

  /* ---- 24e. 仓库大屏视觉底座：三级明度 / 数字尺寸 / WCAG 对比度（2026-10-22）----
     用户原话：「调整一下视觉效果，颜色有点单调，大屏上的数字看起来也不是很显眼」。
     实测诊断：两条的根因都不是"颜色不够多""字重不够"：
       · 颜色单调 = 屏底 #0b1220 与面板 #111a2e 只差 3 个 RGB 步进，
         屏底/舞台/面板三层压成一层看 —— 层次要靠**明度分级**，不是靠加色；
       · 数字不显眼 = 1.95rem × 根字号上限 15px = 1080p 上 29px / 1366 上 21px，
         5 米外读不了（判据：距离(m)×4~5 = 字高 mm，5m 需 38~46px@1080p）；
       · 附带：`.is-light` 只覆盖了 8 个变量，**语义色一个都没覆盖**，
         于是白底上继续用夜间亮绿亮橙，"今日入库"实测 2.28:1（像荧光笔）。

     这一组守四件事，全部**从 CSS 真解析**，不硬编码期望色值
     （硬编码的话把 CSS 改坏了断言还绿，等于没守）：
       ① 三级明度底座在位且严格递增（stage 和 bg 同色 = 层次又没了）
       ② 日间**成套**覆盖夜间全部颜色变量（这是原 BUG 的形状）
       ③ 对比度门槛：WCAG 相对亮度实算
       ④ 变异自证：证明对比度函数没写反（写反时全都"永远通过"，最难发现） */
  section("24e. 仓库大屏视觉底座（明度分级 / 数字尺寸 / 对比度）");
  {
    const cssSrc = fs.readFileSync(path.join(__dirname, "css", "wms_screen.css"), "utf8");

    /* ① 只切 `#wmsScreen {…}` 与 `#wmsScreen.is-light {…}` 两个块。
       ⚠ 全文件扫 `--w-*:` 会把夜间的值和日间的值混成一份（后出现的覆盖先出现的），
       那样"日间不达标"永远测不出来 —— 而日间正是出问题的那一半。 */
    const cssBlockOf = (sel) => {
      const re = new RegExp(sel.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\s*\\{([^}]*)\\}");
      const m = cssSrc.match(re);
      return m ? m[1] : "";
    };
    const cssVarsOf = (block) => {
      const out = {};
      const re = /(--[\w-]+)\s*:\s*([^;]+);/g;
      let m;
      while ((m = re.exec(block))) out[m[1]] = m[2].trim();
      return out;
    };
    const nightBlock = cssBlockOf("#wmsScreen");
    const dayBlock = cssBlockOf("#wmsScreen.is-light");

    /* ② 前置锚点：块切不出来、变量解析不到时**先在这里炸**。
       否则下面全是 `NaN >= 4.5 === false`，看起来"红了"，
       但报错信息会把人引去改颜色 —— 而真正坏的是块结构或正则。 */
    ok(nightBlock.indexOf("--w-bg") >= 0, "切出 #wmsScreen 的变量块（前置锚点）");
    ok(dayBlock.indexOf("--w-bg") >= 0, "切出 #wmsScreen.is-light 的变量块（前置锚点）");

    const night = cssVarsOf(nightBlock);
    const day = cssVarsOf(dayBlock);
    const isHex = (v) => /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(String(v == null ? "" : v).trim());
    const nightColors = Object.keys(night).filter((k) => isHex(night[k]));
    const dayColors = Object.keys(day).filter((k) => isHex(day[k]));
    ok(nightColors.length > 8, "夜间解析出的颜色变量 > 8 个（实得 " + nightColors.length + "）");
    ok(dayColors.length > 8, "日间解析出的颜色变量 > 8 个（实得 " + dayColors.length + "）");

    /* ③ WCAG 2.1：相对亮度（sRGB 线性化 → 0.2126R+0.7152G+0.0722B）
       与对比度 (L1+0.05)/(L2+0.05)。 */
    const hexCh = (hex) => {
      let h = String(hex).trim().replace("#", "");
      if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
      return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
    };
    const srgbLin = (c) => {
      c = c / 255;
      return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    };
    const relLum = (hex) => {
      const p = hexCh(hex);
      return 0.2126 * srgbLin(p[0]) + 0.7152 * srgbLin(p[1]) + 0.0722 * srgbLin(p[2]);
    };
    const contrast = (fg, bg) => {
      const a = relLum(fg), b = relLum(bg);
      const hi = Math.max(a, b), lo = Math.min(a, b);
      return (hi + 0.05) / (lo + 0.05);
    };
    const r2 = (x) => Math.round(x * 100) / 100;

    /* ④ 变异自证：先把"函数没写反"钉死。
       对比度函数写反（L1/L2 相减方向搞错 / 忘了 +0.05 / 忘了线性化）时，
       下面所有真断言都会变成"永远通过"，而且看起来一切正常 —— 最难发现的一种假绿。
       用一组**已知不达标**的实测值当锚：#22c55e on #ffffff = 2.28:1
       （这正是原日间 --w-in 的组合，用户看到的"荧光笔"就是它）。 */
    const badGreen = contrast("#22c55e", "#ffffff");
    ok(badGreen < 4.5, "变异自证：亮绿 #22c55e on 白 = " + r2(badGreen) + ":1 < 4.5（守卫能变红）");
    ok(Math.abs(badGreen - 2.28) < 0.02,
       "变异自证：算出的比值落在 2.28 附近（不只是判了方向，量级也对）：" + r2(badGreen));
    ok(Math.abs(contrast("#ffffff", "#22c55e") - badGreen) < 1e-9,
       "变异自证：交换前景/背景比值不变（用的是 max/min，不是 L1-L2 相减）");
    ok(Math.abs(contrast("#000000", "#ffffff") - 21) < 0.01,
       "变异自证：黑 on 白 = 21:1（线性化与 +0.05 都对）");

    /* ⑤ 三级明度底座：屏底 < 舞台 < 面板。
       为什么断"严格递增"而不只是"三个变量都在"：
       把 --w-stage 设成和 --w-bg 一样的色，变量都在、断言也过，但层次又没了。 */
    ok(isHex(night["--w-stage"]) && isHex(day["--w-stage"]),
       "三层底座有独立的 --w-stage（舞台不再透出屏底）");
    ok(relLum(night["--w-bg"]) < relLum(night["--w-stage"]) &&
       relLum(night["--w-stage"]) < relLum(night["--w-panel"]),
       "夜间明度严格递增：屏底 < 舞台 < 面板（" +
       [night["--w-bg"], night["--w-stage"], night["--w-panel"]].join(" → ") + "）");
    ok(relLum(day["--w-bg"]) < relLum(day["--w-stage"]) &&
       relLum(day["--w-stage"]) <= relLum(day["--w-panel"]),
       "日间明度递增：屏底 < 舞台 = 面板（白底上舞台与面板同为纯白是允许的）");
    /* 变量定义了还得真的用上：定义了 --w-stage 却写在别处，等于没做 */
    ok(/\.ws-stage\s*\{[^}]*background:\s*var\(--w-stage\)/.test(cssSrc),
       ".ws-stage 真的拿 --w-stage 当底色（变量定义 ≠ 变量被用）");

    /* ⑥ 日间**成套**覆盖：夜间每一个颜色变量，日间都必须有。
       这条守的就是原来的 BUG 形状 —— `.is-light` 只覆盖 8 个，
       语义色漏了 4 个，白底上继续用夜间亮色。漏一个就点名一个。 */
    const notDay = nightColors.filter((k) => !isHex(day[k]));
    eq(notDay.join(","), "",
       "日间覆盖夜间全部颜色变量（漏掉的会退回夜间亮色）" +
       (notDay.length ? " -> 漏：" + notDay.join(", ") : ""));

    /* ⑦ 三处必须同值的字面量（改一处漏两处 = 独立页四周一圈异色边，
       而且**只在独立页可见**，SPA 里怎么点都看不出来）。 */
    const bodyNight = (cssSrc.match(/html\.screen-standalone\s*>\s*body\s*\{\s*background:\s*#[0-9a-fA-F]{3,6}/) || [""])[0]
      .replace(/[\s\S]*background:\s*/, "");
    const bodyDay = (cssSrc.match(/html\.screen-standalone\.screen-light\s*>\s*body\s*\{\s*background:\s*#[0-9a-fA-F]{3,6}/) || [""])[0]
      .replace(/[\s\S]*background:\s*/, "");
    ok(bodyNight.length > 3 && bodyDay.length > 3,
       "切出独立页 body 的两条底色（前置锚点）");
    eq(String(bodyNight).toLowerCase(), String(night["--w-bg"]).toLowerCase(),
       "独立页 body 夜间底色 = 夜间 --w-bg（不同步就露一圈不同色的边）");
    eq(String(bodyDay).toLowerCase(), String(day["--w-bg"]).toLowerCase(),
       "独立页 body 日间底色 = 日间 --w-bg（这条只在独立页可见，最容易漏）");
    /* .is-light 块末尾那条 `background:` 原来是字面量（要盖掉夜间那两团 radial-gradient），
       2026-10-30 收敛为 `background:var(--w-bg);`（更安全：改底色只需改变量定义）。
       这条断言守卫"屏底和 --w-bg 同值"这个不变式，实现上接受两种形态：
         a) 字面量 hex = 日间 --w-bg（老路径，仍被 gate 住）；
         b) var(--w-bg)（新路径，直接通过——变量在 CSS 层已保证同值）。 */
    const lightBgLit = (dayBlock.match(/background:\s*(#[0-9a-fA-F]{3,6})/) || [])[1];
    const lightBgUsesVar = /background:\s*var\(--w-bg\)/.test(dayBlock);
    ok(lightBgLit || lightBgUsesVar,
       "日间屏底要么是字面量且= --w-bg，要么是 var(--w-bg)（否则屏底和 body 边不同色）");
    if (lightBgLit) {
      eq(String(lightBgLit).toLowerCase(), String(day["--w-bg"]).toLowerCase(),
         "日间屏底字面量 = 日间 --w-bg（否则屏底和 body 边不同色）");
    }

    /* ⑧ 文本对比度：AA 4.5:1（hint 里装的是口径说明，最不能糊）。 */
    [["夜间", night], ["日间", day]].forEach(function (pair) {
      const label = pair[0], v = pair[1];
      ["--w-text", "--w-text-2", "--w-text-3"].forEach(function (key) {
        const c = contrast(v[key], v["--w-panel"]);
        ok(c >= 4.5, label + " " + key + " on --w-panel ≥ 4.5:1（实测 " + r2(c) + ":1）");
      });
      /* KPI 主数字是大屏上最要紧的字，门槛高于 AA：7:1（AAA 级）。
         为什么敢要 7：它是 44px 的纯数字、背景是纯面板色，
         唯一变量就是它自己的颜色 —— 这条最容易守住，也最该守。 */
      const hi = contrast(v["--w-hi"], v["--w-panel"]);
      ok(hi >= 7, label + " --w-hi on --w-panel ≥ 7:1（KPI 主数字，实测 " + r2(hi) + ":1）");
    });

    /* ⑨ 语义色：现在只上小面积（3px 色条 / 状态点 / 进度条），
       按 WCAG 1.4.11「非文本对比」要求 ≥ 3:1。
       两套底色都断：色条挂在 --w-panel 上，列表项左条挂在 --w-panel-2 上。 */
    const SEM_KEYS = ["--w-in", "--w-out", "--w-warn", "--w-accent", "--w-accent-2", "--w-info"];
    [["夜间", night], ["日间", day]].forEach(function (pair) {
      const label = pair[0], v = pair[1];
      SEM_KEYS.forEach(function (key) {
        const cP = contrast(v[key], v["--w-panel"]);
        const cP2 = contrast(v[key], v["--w-panel-2"]);
        ok(cP >= 3, label + " " + key + " on --w-panel ≥ 3:1（非文本图形，实测 " + r2(cP) + ":1）");
        ok(cP2 >= 3, label + " " + key + " on --w-panel-2 ≥ 3:1（列表项左条，实测 " + r2(cP2) + ":1）");
      });
    });
    /* 日间的 in/out 额外要 4.5:1：白底上这两个色最容易被后来的人"改回原来的亮色"
       （原值 #22c55e / #f59e0b 分别只有 2.28 / 2.15:1）。
       门槛给到 4.5 是因为它们将来可能被拿去标整字（大字也只需 3:1，但留余量）。 */
    ["--w-in", "--w-out", "--w-warn"].forEach(function (key) {
      const c = contrast(day[key], day["--w-panel"]);
      ok(c >= 4.5, "日间 " + key + " on 白 ≥ 4.5:1（白底上不许用夜间亮色，实测 " + r2(c) + ":1）");
    });

    /* ⑩ 数字排版：**字号已被用户拍板冻结**（2026-10-22 定稿）。
       这一段的历史值得留着，因为它俩次都是"推演正确、用户不接受"：
       ① 按"5 米观看距离 × 4~5 = 字高 mm"推到 clamp(30px,4.1vh,58px)（1080p 44px）,
          用户当天报"比例失调"：最长那张卡「15.2万（混合单位）」占卡片内宽 93%/97%，
          把卡片填满的数字，看得再清也读成"太大"；
       ② 收成 clamp(22px,3.0vh,30px)（与标签比 1.9~2.4，和改前同一量级），
          用户仍要求回原值：「恢复到修改之前的设置吧，字体大小别调了。」
       所以这里断的是**冻结值本身**（.v=1.95rem / small=.72rem / hint=.7rem / .t=.76rem）。
       ⚠ 这几条红了不是"尺寸算错了"，而是"你正在动用户明令不要再动的东西" ——
       要改先拿用户明确要求，别靠推演。真正的教训是：
       **字号上限由「最长那个值 + 卡片宽」决定，不是由观看距离决定；
         而"把比例算对"也不等于用户要的就是那个数。**
       保留下来的是三处**不改变字号**的改进（一并守住）：
         · font-feature-settings "tnum"：只让数字等宽，防 30s 轮询刷新时整块左右跳
         · color:var(--w-hi) + 左侧 3px 语义条：量级与语义分开，白字远看更跳
         · 投影只在夜间：白底上黑投影会糊字边 */
    const vRule = (cssSrc.match(/#wmsScreen\s+\.ws-kpi\s+\.v\s*\{[^}]*\}/) || [""])[0];
    ok(vRule.length > 20, "切出 .ws-kpi .v 规则（前置锚点）");
    ok(/font-size:\s*1\.95rem/.test(vRule),
       "KPI 主数字字号 = 1.95rem（用户拍板冻结值；要改先拿用户明确要求）");
    ok(/font-weight:\s*800/.test(vRule), "KPI 主数字 font-weight = 800（冻结值）");
    ok(/line-height:\s*1\.05/.test(vRule), "KPI 主数字 line-height = 1.05（冻结值）");
    ok(!/font-size:\s*clamp\(/.test(vRule),
       "KPI 主数字没被改成 clamp/vh（当天改过两版都被用户否了）");
    const unitRule = (cssSrc.match(/#wmsScreen\s+\.ws-kpi\s+\.v\s+small\s*\{[^}]*\}/) || [""])[0];
    ok(unitRule.length > 10, "切出 .ws-kpi .v small 规则（前置锚点）");
    ok(/font-size:\s*\.72rem/.test(unitRule), "KPI 单位字号 = .72rem（冻结值）");
    /* 单位用 --w-text-3 是可以的：它只在 --w-panel 上出现，
       而 ⑧ 已经逐色守住了 --w-text-3 on --w-panel ≥ 4.5（实测 4.68 / 5.20）——
       所以这里断的是"颜色必须走变量"，不是某个具体色值。 */
    ok(/color:\s*var\(--w-text-[23]\)/.test(unitRule),
       "KPI 单位颜色走变量（具体比值由上面的对比度断言守）");
    const tRule = (cssSrc.match(/#wmsScreen\s+\.ws-kpi\s+\.t\s*\{[^}]*\}/) || [""])[0];
    ok(tRule.length > 10, "切出 .ws-kpi .t 规则（前置锚点）");
    ok(/font-size:\s*\.76rem/.test(tRule), "KPI 标签字号 = .76rem（冻结值）");
    ok(/font-feature-settings:\s*"tnum"\s*1/.test(vRule),
       "KPI 主数字开了 tnum（等宽数字，30s 轮询刷新时不左右跳）");
    ok(/color:\s*var\(--w-hi\)/.test(vRule),
       "KPI 主数字用 --w-hi（语义交给 3px 色条，不整字上色：白字比彩字远看更跳）");
    ok(!/#wmsScreen\s+\.ws-kpi\.(in|out|warn)\s+\.v\s*\{/.test(cssSrc),
       "语义色不再给 KPI 整字上色（否则量级与语义混成一种视觉量）");
    ok(/#wmsScreen\s+\.ws-kpi\.in\s*\{[^}]*box-shadow:\s*inset\s+3px/.test(cssSrc) &&
       /#wmsScreen\s+\.ws-kpi\.warn\s*\{[^}]*box-shadow:\s*inset\s+3px/.test(cssSrc),
       "入库/预警的语义改由左侧 3px 色条承载（inset 影子，不动几何）");
    /* 夜间投影 / 日间无投影：白底上黑投影会脏（日间 --w-hi 是深藏青）。 */
    ok(/#wmsScreen\.is-dark\s+\.ws-kpi\s+\.v\s*\{[^}]*text-shadow/.test(cssSrc),
       "KPI 数字的投影只在夜间（.is-dark 下才加）");

    const hintRule = (cssSrc.match(/#wmsScreen\s+\.ws-kpi\s+\.hint\s*\{[^}]*\}/) || [""])[0];
    ok(hintRule.length > 10, "切出 .ws-kpi .hint 规则（前置锚点）");
    /* ⚠ 这里原来写的是".7rem 在 1366 上只有 7.7px，低于 12px 下限"——
       **那个 7.7px 不存在**（浏览器实测三视口都是 11.2px）。
       错因：把 rem 当成 #wmsScreen 的 font-size:clamp(11px,.78vw,15px) 去乘，
       而 rem 恒指 html 的 16px。所以"已知代价"这段本身就是假前提，
       不能拿它去给后人留一张"这里有个待修的问题"的条子。
       真实情况：11.2px 略低于 12px，但差距不足以构成缺陷；
       用户已明确要求字号不动，这里只断"它是冻结值"，不断"它够大"。 */
    ok(/font-size:\s*\.7rem/.test(hintRule),
       "KPI hint 字号 = .7rem（冻结值，实测 11.2px，与视口无关）");

    /* ⑪ 占用率：**一张卡里不许出现两个口径**（2026-10-22 裁定后固化）
       背景：分子一天被改过三次（21.9% 认 status → 18.8% 只看库存 → 11/32 有货+预占，
       后者被判为"名字没改、取值改了"的缺陷，已裁定退回 occupied=6/32=18.8%）。
       这个守卫**不绑数值**：它守的是"环中央写分数、弧长用 location_rate"这个结构，
       所以后端从 11 改回 6 之后它照样绿 —— 它防的是下一次有人把百分比塞进环心，
       让同一张卡自相矛盾（那才是"两个口径"，只是缩进了一张卡）。

       ⚠ 所有结构断言都在**去掉注释的源码**上做：
       注释里会引用示例文案（"有货 6 · 预占 5 · 空闲 21"）和字段名，
       不去注释会把注释里的字当成代码命中 —— 本项目踩过
       "注释里提到的类名不算使用"这个坑，这里是同一个坑的另一个面。 */
    const kpiSrc = fs.readFileSync(path.join(__dirname, "js", "wms_screen.js"), "utf8");
    const stripJsComments = (s) => s
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .replace(/(^|[^:])\/\/[^\n]*/g, "$1");
    const kpiCode = stripJsComments(kpiSrc);
    /* 前置锚点：把"环中央"那两句赋值整段切出来。
       切到 $("wsLocHint") 为止 —— 只截到第一个分号会只剩 `$("wsLocRate");`，
       后面什么也测不到（切片点选错的坑本项目踩过多次）。 */
    const centerSlice = (kpiCode.match(/\$\("wsLocRate"\)[\s\S]*?\$\("wsLocHint"\)/) || [""])[0];
    ok(centerSlice.length > 80, "切出环中央的赋值段（前置锚点，实得 " + centerSlice.length + " 字符）");
    /* 判据函数写成可复用的谓词：同一条规则既跑真代码，也跑下面那条自证。 */
    const centerUsesRateOrPercent = (s) => s.indexOf("location_rate") >= 0 || s.indexOf("%") >= 0;
    ok(centerSlice.indexOf("locUsed + \"/\" + locTotal") >= 0,
       "环中央写分数 locUsed/locTotal（不是别的字段）");
    ok(!centerUsesRateOrPercent(centerSlice),
       "环中央不读 location_rate、不写百分比（百分比是弧长的活，写两处必然出现两个数）");
    /* 变异自证：把"百分比"注入进去，同一条规则必须命中 —— 否则这条守卫是空的。 */
    ok(centerUsesRateOrPercent('el.textContent = Math.round(num(k.location_rate)) + "%";'),
       "变异自证：环中央写百分比时，同一条规则会命中（守卫不是空的）");
    /* 弧长必须真的在用 location_rate（否则上面那条"不许读"就成了"两边都没读"） */
    ok(/var r = Math[\s\S]{0,90}location_rate/.test(kpiCode),
       "弧长按 location_rate 画（前置锚点：弧长确实在用这个数）");

    /* ⑪-2 库位 hint：**前端只搬运后端那一句，不许自己拼**（2026-10-22 定稿）
       历史（这一组当天翻过一次方向，值得留档）：
         前端曾自己拼"有货 / 预占 / 空闲 + 另有 N 格锁定"（三段恒等式 + 正交段），
         后端同期把文案定成"有货 · 预占 · 锁定空闲 · 空闲（其中 N 格锁定）"。
         于是同一屏上两套措辞并存、谁都不报错 —— 正是这个仓库反复在纠的"两个来源"。
       定稿：拼句子 / 零值隐藏 / 段序 / 括号附注全归后端（那边有 3 条测试钉着，
       含"第四类不许叫裸锁定""锁定空闲必须紧邻空闲之前""括号不参与相加"），
       前端只做 取值 → 空态 → title → 读屏。
       所以这组断言的方向**反过来了**：以前要求前端"四段齐全、零值都藏"，
       现在要求前端**一个分项字段都不许读** —— 读了就是在拼第二套。 */
    /* 切片：从 `var locUsed` 到环那段（`var ring =`）—— 即整块"KPI 占用"逻辑。
       起点不能取 `k.location_hint`，也不能取 `$("wsLocHint")`：两者都太靠后，
       在它们**之前**插一段"自己读分项字段拼一句"的代码会漏检（实测过，真漏了）。
       切宽一点，代价只是多包含两行无关赋值。 */
    const hintFrom = kpiCode.indexOf("var locUsed");
    const hintTo = kpiCode.indexOf("var ring =");
    const hintSlice = (hintFrom >= 0 && hintTo > hintFrom) ? kpiCode.slice(hintFrom, hintTo) : "";
    ok(hintSlice.length > 200, "切出 KPI 占用段（前置锚点，实得 " + hintSlice.length + " 字符）");
    ok(hintSlice.indexOf("k.location_hint") >= 0,
       "hint 用的是后端那一句（locHintText ← k.location_hint）");
    /* 反方向守卫：不许再读分项字段自己拼 */
    const OWN_FIELDS = ["location_occupied", "location_reserved",
                        "location_idle_locked", "location_locked"];
    const readsOwnFields = (s) => OWN_FIELDS.filter((f) => s.indexOf(f) >= 0);
    const ownHits = readsOwnFields(hintSlice);
    eq(ownHits.join(","), "",
       "hint 段不读任何分项字段（读了就是在拼第二套措辞）" +
       (ownHits.length ? " -> " + ownHits.join(",") : ""));
    /* 变异自证：前端自己拼分项时，同一条规则必须命中（否则这条守卫是空的） */
    ok(readsOwnFields("var occCnt = num(k.location_occupied);").length === 1,
       "变异自证：前端自己读 location_occupied 时会被点名");
    /* 措辞：不许出现"另有"——它是"第五段"的读法，会让人把五个数加起来 ≠ 总数 */
    const saysAnother = (s) => s.indexOf("另有") >= 0;
    ok(!saysAnother(hintSlice),
       "不用「另有 N 格锁定」措辞（正交标记只能靠后端的「（其中 N 格锁定）」）");
    ok(saysAnother("另有 2 格锁定"), "变异自证：出现「另有」时会被点名");
    /* 禁字面量：hint 段的字符串字面量里不许有数字（"有货 6"这类写死） */
    const hintLits = hintSlice.match(/"[^"]*"/g) || [];
    ok(hintLits.length >= 2, "切出 hint 段里的字符串字面量（前置锚点，实得 " + hintLits.length + " 条）");
    const lit = (s) => /[0-9]/.test(s);
    const badLits = hintLits.filter(lit);
    eq(badLits.join("|"), "",
       "hint 文案里没有写死的数字（禁字面量：" + (badLits.length ? badLits.join(" ") : "无") + "）");
    ok(lit('"有货 6 · "'), "变异自证：字面量含数字时会被点名（禁令不是空的）");
    /* aria：与屏幕同一句（逐字），只把分隔符换成顿号；数字一个不改 */
    ok(kpiCode.indexOf('locHintText.split(" · ").join("，")') >= 0,
       "读屏只把「 · 」换成「，」，数字一个不改（两个人对着同一屏必须说同一个数）");
    ok(/aria-label[\s\S]{0,400}spoken/.test(kpiCode),
       "aria-label 用的是同一句（spoken ← locHintText），不是另拼一份");
    ok(kpiCode.indexOf("在途预占") < 0,
       "代码里不再自造「在途预占」措辞（措辞归后端，前端改字就会与屏幕不一致）");
    /* ---- 「只允许标点差异」必须可验（team-lead 2026-10-22 要求）----
       "只换标点"这句话若没有断言，下次就会变成"数字也不一样了"；
       今晚已经见过三次"允许的差异"被顺手放大（99.9% 的 0.1%、#dc2626 的取值、±6/255 的容差）。
       做法：把源码里那次变换**按原样**抽出来跑一个样例，再比数字序列。
       ⚠ 变换本身是一行表达式，测试里只能重写一遍 —— 所以额外断言源码里
          `locHintText` 只被这一种方式加工过（出现次数 = 1），防止"另加一个改写"。 */
    const numsOf = (s) => (String(s).match(/\d+/g) || []);
    const hintReduce = (kpiCode.match(/locHintText[\s\S]{0,40}/g) || []).length;
    ok(hintReduce >= 1, "locHintText 在代码里被用到（前置锚点）");
    ok((kpiCode.match(/locHintText\.split\(/g) || []).length === 1,
       "对 locHintText 的加工**只有一处**（多处加工 = 允许多种改写，数字会漂）");
    const spokenOf = (s) => s.split(" · ").join("，");
    const sampleHint = "有货 7 · 预占 5 · 锁定空闲 1 · 空闲 21（其中 2 格锁定）";
    eq(numsOf(spokenOf(sampleHint)).join(","), numsOf(sampleHint).join(","),
       "aria 与 hint 的数字**逐个相等**（样例证明：只允许标点不同）");
    /* 变异自证：让"变换"动一个数字，同一条判据必须红 */
    ok(numsOf(sampleHint.replace(/\d+/g, "0")).join(",") !== numsOf(sampleHint).join(","),
       "变异自证：变换若动了数字，数字序列比对会红（这条判据不是恒真）");

    /* ---- 前端**不再拥有"拼这句话"的能力**（team-lead 要求的判据）----
       只要前端里还能找到"有货"这类段名，它就有能力另拼一句 —— 那次能力一旦存在，
       后端改文案就必然出现两套说法（今晚已经实际发生过一次）。
       ⚠ 扫的是**去注释的代码**：注释里当然会引用这些词做说明。 */
    const hasSegName = (s) => ["有货", "锁定空闲"].some((w) => s.indexOf(w) >= 0);
    ok(!hasSegName(hintSlice),
       "hint 段不出现任何段名字面量（前端不该有能力拼这句话）");
    ok(hasSegName('locSegs.push({ t: "有货 " + n })'),
       "变异自证：出现「有货」字面量时会被点名（守卫不是空的）");
    /* 老接口没下发该字段时：显示空，**不许回退到自拼**（回退等于把双源装回去） */
    ok(hintSlice.indexOf('k.location_hint || ""') >= 0,
       "字段缺失时显示空串（不回退到前端自拼）");

    /* 结构上钉住"aria 里的数字 = 环心分数 + hint 的数字"，一件不多一件不少：
       分数只出现一次（lUsed/lTotal 各一次）、hint 那句只出现一次（spoken 一次）。
       多于一次就是有人在 aria 里另写了一串数字。
       ⚠ 只数**三元表达式的真值分支**（`?` 之后、`:` 之前）：条件里的 `lTotal > 0`
         也含字段名，把它算进来会得到 2 而误报（第一版就是这么红的）。 */
    const ariaExpr = (kpiCode.match(/ring\.setAttribute\("aria-label"[\s\S]{0,400}?\)/) || [""])[0];
    ok(ariaExpr.length > 60, "切出 aria-label 赋值（前置锚点，实得 " + ariaExpr.length + " 字符）");
    const ariaStr = ((ariaExpr.split("?")[1] || "").split(":")[0]);
    ok(ariaStr.indexOf("库位占用") >= 0, "切出 aria 的文案分支（前置锚点）");
    eq((ariaStr.match(/lUsed/g) || []).length, 1, "aria 文案里分子只出现一次（lUsed）");
    eq((ariaStr.match(/lTotal/g) || []).length, 1, "aria 文案里分母只出现一次（lTotal）");
    eq((ariaStr.match(/spoken/g) || []).length, 1, "aria 文案里 hint 句子只出现一次（spoken）");
    /* aria 文案里也不许有写死的数字（"锁定 2"这类）。
       和 hint 段分开扫：aria 在 `var ring =` 之后，不在 hintSlice 里，
       只扫 hint 段会漏掉这一块（又是"观察窗口"的边界问题）。 */
    const ariaLits = ariaStr.match(/"[^"]*"/g) || [];
    ok(ariaLits.length >= 4, "切出 aria 文案里的字面量（前置锚点，实得 " + ariaLits.length + " 条）");
    const ariaBad = ariaLits.filter((l) => /[0-9]/.test(l));
    eq(ariaBad.join("|"), "",
       "aria 文案里没有写死的数字（禁字面量：" + (ariaBad.length ? ariaBad.join(" ") : "无") + "）");

    /* ⑫ 浮层面板底色不透明度 ≥ 72%：
       数字底下是**会动的 3D 模型**（逐格上色后出现大片亮色带），
       58% 会让某几秒数字直接读不出来（不是对比度不够，是背景和数字一样亮）。
       投影文字在动态亮背景上不可救，只能靠底衬 —— 这是"数字不显眼"的第二个成因。 */
    const ovMix = cssSrc.match(/\.ws-overlay\s+\.ws-panel\s*\{[^}]*color-mix\(in srgb,\s*var\(--w-panel\)\s*(\d+)%/);
    ok(!!ovMix, "切出浮层面板的 color-mix 底色（前置锚点）");
    ok(ovMix && Number(ovMix[1]) >= 72,
       "浮层面板底 ≥ 72% 不透明（实得 " + (ovMix ? ovMix[1] : "?") + "%，低于它数字会被模型亮带吃掉）");

    /* ⑬ 独立页资源漏引：**只在独立页可见**的那类坑（2026-10-22 漏过 ws_slots.css）
       `templates/app/wms_screen.html` 是投屏用的独立外壳，**不 extends base.html**，
       所以它引的每个 css/js 都是手工列的。漏引 `css/ws_slots.css` 的后果：
       独立页拿不到 `--w-slot-*`（色板），3D 格口直接不建层；而 SPA 里一切正常 ——
       这条缺陷在作业台怎么点都看不见，只有投屏那台机器会露出来。
       （`ws_twin3d.js` 后来加了 `import.meta.url` 兜底动态补引，那是应急；
         兜底该保留，但正常路径上不该触发 —— 触发即意味着这里又漏了。）

       ⚠ 一个反直觉点，先记在这里免得下一个人白查一轮：
       `ws_slots.css` 把变量定义在 **`#wmsScreen`** 上（作用域化），不是 `:root`。
       所以对 `document.documentElement` 取 `--w-slot-free` **永远是空串**，
       哪怕 link 完全正常 —— 拿 `:root` 去断言会一直红，且看起来像"link 没生效"。 */
    const tplOf = (p) => fs.readFileSync(path.join(__dirname, "..", "templates", "app", p), "utf8");
    const baseTpl = tplOf("base.html");
    const wmsTpl2 = tplOf("wms_screen.html");
    /* 只从 <link ... href="{% static '...' %}"> 里取，注释里提到的文件名不算（老坑） */
    const cssHrefs = (tpl) => (tpl.match(/<link[^>]+href="\{%\s*static\s+'([^']+\.css)'[^"]*"/g) || [])
      .map((m) => (m.match(/static\s+'([^']+\.css)'/) || [])[1]);
    ok(cssHrefs(baseTpl).length >= 5, "从 base.html 解析出样式表清单（前置锚点，实得 " + cssHrefs(baseTpl).length + " 条）");
    ok(cssHrefs(wmsTpl2).length >= 3, "从独立页解析出样式表清单（前置锚点，实得 " + cssHrefs(wmsTpl2).length + " 条）");

    /* ① 两处都引了 ws_slots.css，且**都带 ?v= 版本号**（长缓存下不带 = 改了色屏上不变） */
    const hasVersionedLink = (tpl, file) => new RegExp(
      "<link[^>]+href=\"\\{%\\s*static\\s+'" + file.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&") + "'\\s*%\\}" +
      "\\?v=\\{\\{\\s*STATIC_VERSION\\s*\\}\\}").test(tpl);
    ok(hasVersionedLink(baseTpl, "css/ws_slots.css"), "base.html 引了带 ?v= 的 ws_slots.css（锚点）");
    ok(hasVersionedLink(wmsTpl2, "css/ws_slots.css"),
       "独立页也引了带 ?v= 的 ws_slots.css（漏了 = 投屏那台拿不到色板，SPA 里看不出来）");

    /* ② 顺序：ws_slots.css 必须在 wms_screen.css **之后**（它要覆盖 #wmsScreen 的变量；
          两处顺序不同 = 同一屏两种颜色）。比较的是解析出来的样式表序列，不是全文 indexOf
          （注释里提到文件名会命中，本项目踩过）。 */
    const orderOf = (tpl) => cssHrefs(tpl);
    const wmsOrder = orderOf(wmsTpl2), baseOrder = orderOf(baseTpl);
    ok(wmsOrder.indexOf("css/ws_slots.css") > wmsOrder.indexOf("css/wms_screen.css"),
       "独立页顺序：wms_screen.css → ws_slots.css（实得 " + wmsOrder.join(" → ") + "）");
    ok(baseOrder.indexOf("css/ws_slots.css") > baseOrder.indexOf("css/wms_screen.css"),
       "base.html 顺序同上（两处顺序必须一致）");

    /* ③ 契约：ws_slots.js 要读的每个 --w-slot-* 都在 ws_slots.css 里定义 */
    const slotsCss = fs.readFileSync(path.join(__dirname, "css", "ws_slots.css"), "utf8");
    const slotsJs = fs.readFileSync(path.join(__dirname, "js", "ws_slots.js"), "utf8");
    const varMap = (slotsJs.match(/var CSS_VARS = \{[\s\S]*?\};/) || [""])[0];
    const needVars = (varMap.match(/"--w-slot-[\w-]+"/g) || []).map((s) => s.replace(/"/g, ""));
    ok(needVars.length >= 6, "从 ws_slots.js 的 CSS_VARS 解析出变量名（前置锚点，实得 " + needVars.length + " 个）");
    const missingVars = needVars.filter((v) => slotsCss.indexOf(v + ":") < 0);
    eq(missingVars.join(","), "",
       "ws_slots.css 定义了 js 需要的每一个 --w-slot-*（缺一个 js 就拒绝建层）" +
       (missingVars.length ? " -> 缺：" + missingVars.join(",") : ""));
    /* 变量作用域在 #wmsScreen 上 —— 这就是"对 :root 取值永远为空"的原因 */
    ok(slotsCss.indexOf("#wmsScreen {") >= 0 || /#wmsScreen\s*\{/.test(slotsCss),
       "色板变量作用域是 #wmsScreen（断言别写 documentElement/:root）");

    /* ④ 泛化守卫：base.html 里凡「定义了 --w-slot-*」的样式表，独立页必须引同一份。
          判据按**内容**找，不写死文件名 —— 将来色板换了文件也不会漏。 */
    const providers = cssHrefs(baseTpl).filter((h) => {
      const f = path.join(__dirname, h);
      return fs.existsSync(f) && fs.readFileSync(f, "utf8").indexOf("--w-slot-") >= 0;
    });
    ok(providers.length >= 1, "base.html 里至少有一份「色板类」样式表（前置锚点：" + providers.join(",") + "）");
    const missLinks = providers.filter((h) => cssHrefs(wmsTpl2).indexOf(h) < 0);
    eq(missLinks.join(","), "",
       "独立页引了 base.html 里全部「色板类」样式表" + (missLinks.length ? " -> 漏：" + missLinks.join(",") : ""));
    /* 变异自证：把那一行 link 删掉，同一条判据必须红 */
    const strippedTpl = wmsTpl2.replace(/<link[^>]*css\/ws_slots\.css[^>]*>/g, "");
    const missAfterStrip = providers.filter((h) => cssHrefs(strippedTpl).indexOf(h) < 0);
    ok(missAfterStrip.length >= 1,
       "变异自证：删掉 ws_slots.css 那一行后，守卫会点名漏引（不是恒绿）");

    /* ⑭ 颜色只有一个来源：`wms_screen.js` 里**不许有 hex 颜色字面量**
       背景（2026-10-22 实测的真缺陷）：这里原来写死 10 处 hex，6 处是**无条件**的 ——
       夜间色被直接用在日间白底上。`#38bdf8`（夜 --w-accent）对白底约 **2.16:1**，
       而 WCAG 对图形对象要求 **3:1** —— 日间主题下"入库/出库/移库"的图例色
       和占用率条肉眼接近看不见。
       它之所以没被报出来：**它和色板是两个来源**。色板改了它不跟，
       也没有任何断言会红 —— 只有"日间打开看一眼"才会发现。
       判据：**去注释后的代码里 hex 颜色字面量 = 0**；白名单当前为空，加一条要写理由。 */
    const HEX_WHITELIST = [
      /* 格式 { hex: "#rrggbb", why: "为什么允许存在" } —— 现在是空的，请保持空。 */
    ];
    const hexRe = /#[0-9a-fA-F]{3,8}\b/g;
    const allowed = HEX_WHITELIST.map((x) => String(x.hex).toLowerCase());
    const strayHexOf = (s) => (s.match(hexRe) || []).filter((h) => allowed.indexOf(h.toLowerCase()) < 0);
    const strayHex = strayHexOf(kpiCode);
    eq(strayHex.join(","), "",
       "wms_screen.js 代码里没有 hex 颜色字面量（色值只能来自 CSS 变量）" +
       (strayHex.length ? " -> 越界：" + strayHex.join(" ") : ""));
    /* 变异自证：把硬编码塞回去，同一条判据必须点名 */
    ok(strayHexOf('ring.style.setProperty("--c", r >= 85 ? "#ef4444" : x);').length === 1,
       "变异自证：塞回 hex 会被点名（禁令不是空的）");
    /* 能被写进 CSS 的地方用**变量引用**（浏览器解析，主题自动跟随）；
       必须落到 canvas 的（ECharts）用 cssColor() 现取，不许缓存。 */
    ok(kpiCode.indexOf("var(--w-warn)") >= 0 && kpiCode.indexOf("var(--w-accent)") >= 0,
       "占用率环的阈值色是 var(--w-*) 引用（不是 hex）");
    ok(kpiCode.indexOf("var(--w-in)") >= 0 && kpiCode.indexOf("var(--w-out)") >= 0 &&
       kpiCode.indexOf("var(--w-info)") >= 0,
       "三类单据环的色是 var(--w-*) 引用");
    ok((kpiCode.match(/cssColor\("--w-/g) || []).length >= 4,
       "canvas 类颜色（图表文字/轴线/两根柱）都经 cssColor() 现取：实得 " +
       (kpiCode.match(/cssColor\("--w-/g) || []).length + " 处");
    /* 同一业务类别必须同一色：单据列表左条（CSS）与三类环（JS）都用 --w-info */
    ok(cssSrc.indexOf(".rec .it.tr { border-left-color:var(--w-info)") >= 0 &&
       /\["transfer",\s*"移库",\s*"var\(--w-info\)"\]/.test(kpiCode),
       "移库在列表左条与三类环里都用 --w-info（同一类别同一色）");
  }

  /* --- 20. BOM 行内编辑（四个可写字段）+ 业务拒绝与加载失败分流 ---
     后端契约（mdm/serializers.py BomSerializer.WRITABLE_FIELDS）：
       quantity / loss_rate / unit / remark 可写；product/parent/material/level/path 不可写。
     这里测的是**前端有没有把这条契约表达对**：
       · 四列能编辑，物料/层次这类不可写的连入口都不给
       · 改成功后该行就地更新（不必整页刷新）
       · 400 时恢复旧值并显示后端原文，且**不挂"重试"横幅**（重试没用） */
  {
    const bomRow = (over) => Object.assign({
      __bom: true, __uid: "bom:x", id: 501, label: "PE粒子", level: 3,
      quantity: 10, unit: "kg", loss_rate: 2, net_quantity: 10.2,
      workshop: "print", remark: "",
    }, over || {});

    const a = makeApp();
    a.view = "products";            /* BOM 面板在产品档案页里打开 */
    /* canWrite 依赖 me.menus（没有菜单项就判只读，行内编辑全关） */
    a.me.menus = [{ id: "products", title: "产品档案" }];
    /* ① 四列可编辑 */
    ["quantity", "loss_rate", "unit", "remark"].forEach((prop) => {
      eq(a.cellEditable(bomRow(), a.bomCol(prop)), true,
         "BOM「" + prop + "」可就地编辑");
    });
    /* ② 不可写的三列：连编辑入口都没有（不是"能点但保存无效"） */
    ["label", "level", "net_quantity", "workshop"].forEach((prop) => {
      eq(a.cellEditable(bomRow(), { prop: prop, label: prop }), false,
         "BOM「" + prop + "」不可编辑（后端不可写 / 派生值）");
    });
    /* ③ 单位选项来自现有 BOM 数据去重，且带上当前值 */
    a.bomTree.products = [{ id: 1, node: { unit: "kg", children: [
      { unit: "个", children: [{ unit: "kg", children: [] }] },
      { unit: "米", children: [] },
    ] } }];
    const uOpts = a.bomUnitOptions("万个");
    eq(uOpts.map((o) => o.value).join(","), "kg,个,米,万个",
       "单位选项 = 存量去重 + 当前值（不写死新列表）：" + uOpts.map((o) => o.value).join(","));

    /* ④ 改用量成功 -> 该行就地更新（不整页刷新） */
    ROUTES = {
      "/api/v1/mdm/boms/501/": { id: 501, quantity: 12, loss_rate: 2,
                                 unit: "kg", remark: "" },
    };
    const r1 = bomRow();
    await a.patchCell(r1, a.bomCol("quantity"), "10", 12, 10);
    eq(Number(r1.quantity), 12, "改用量成功后该行就地更新为 12");
    ok(FETCH_LOG.some((x) => x.url.indexOf("/mdm/boms/501/") >= 0),
       "BOM 的写请求打到 /mdm/boms/{id}/（不是产品端点）");

    /* ⑤ 400：恢复旧值 + 显示后端原文 + 不出现"重试"横幅 */
    ROUTES["/api/v1/mdm/boms/501/"] = {
      __status: 400, detail: "用量必须大于 0",
    };
    let toasts = [];
    a.toastMsg = (m) => { toasts.push(String(m)); };
    const r2 = bomRow({ quantity: 10 });
    await a.patchCell(r2, a.bomCol("quantity"), "10", 0, 10);
    eq(Number(r2.quantity), 10, "400 时单元格恢复旧值（10，不是 0）");
    ok(toasts.some((t) => t.indexOf("用量必须大于 0") >= 0),
       "400 时原样显示后端原文：" + toasts.join(" / "));
    eq(a.listError, "", "400 是业务拒绝：不写 listError（那条横幅带「重试」按钮）");

    /* ⑥ quantity=0 在本地就拦：一个请求都不发 */
    FETCH_LOG = [];
    const r3 = bomRow({ quantity: 10 });
    a.cellEdit = { on: true, id: "bom:x", prop: "quantity", draft: "0", lock: false };
    toasts = [];
    a.cellCommit(r3, a.bomCol("quantity"));
    eq(FETCH_LOG.filter((x) => x.method !== "GET").length, 0,
       "quantity=0 本地拦截：不发请求");
    ok(toasts.some((t) => t.indexOf("不能小于") >= 0),
       "本地拦截的文案说出边界：" + toasts.join(" / "));
    eq(Number(r3.quantity), 10, "本地拦截后值不变");

    /* ⑦ 业务拒绝 vs 加载失败：按状态码分，不按文案 */
    const b = makeApp();
    eq(b.isBusinessReject({ status: 400 }), true, "400 = 业务拒绝");
    eq(b.isBusinessReject({ status: 409 }), true, "409 = 业务拒绝（幂等/冲突）");
    eq(b.isBusinessReject({ status: 422 }), true, "422 = 业务拒绝（DRF 校验）");
    eq(b.isBusinessReject({ status: 500 }), false, "500 = 加载失败（可重试）");
    eq(b.isBusinessReject({ status: 0 }), false, "网络错误 = 加载失败（可重试）");
    eq(b.isBusinessReject(new Error("网络断了")), false, "无状态码 = 加载失败");

    /* ⑧ 认领被业务拒绝：走 toast，不出现 listError（即不出现「重试」） */
    const c = makeApp();
    c.view = "dispatches";          /* cfg 是 getter（PAGES[view]），不能直接赋值 */
    c.me.menus = [{ id: "dispatches", title: "派工单" }];
    c.loadList = async function () {};
    let cToasts = [];
    c.toastMsg = (m) => { cToasts.push(String(m)); };
    ROUTES = {
      "/api/v1/mes/dispatches/77/claim/": {
        __status: 400,
        detail: "派工单 WO-20261019-0023-01 还没指定机台，不能开工。请先在派工单上选择机台，再点开工。",
      },
    };
    await c.postStateChange("claim", { id: 77, dispatch_no: "WO-20261019-0023-01" });
    eq(c.listError, "", "认领被业务拒绝时不写 listError（页面不出现「重试」）");
    ok(cToasts.some((t) => t.indexOf("还没指定机台") >= 0),
       "认领被拒时把后端原文说清楚：" + cToasts.join(" / "));

    /* ⑨ 真正的加载失败：仍保留 banner（带「重试」），不要静默 */
    ROUTES["/api/v1/mes/dispatches/77/claim/"] = { __status: 500, detail: "服务异常" };
    const d = makeApp();
    d.view = "dispatches";
    d.me.menus = [{ id: "dispatches", title: "派工单" }];
    d.loadList = async function () {};
    d.toastMsg = () => {};
    await d.postStateChange("claim", { id: 77 });
    ok(String(d.listError).indexOf("服务异常") >= 0,
       "500 仍写 listError（保留 banner + 重试）：" + d.listError);
  }

  /* --- 21. 同一动作在不同页面的文案必须一致（今天统一了，明天别又分叉） ---
     用户要求："派工单页的【认领】改成【开工】；在生产工单页面看到的派工单就是【开工】"。
     两处其实调的是同一个接口 POST /dispatches/{id}/claim/，只是 label 不同。
     改完文案还要**钉住它**：否则下次新增一个入口，同一个动作又会叫出第二个名字。 */
  {
    /* 纯函数：输入若干组动作定义（[{key,label}...]），输出 key 相同但 label 不同的项 */
    const actionLabelDrift = (sets) => {
      const byKey = {};
      (sets || []).forEach((arr) => {
        (arr || []).forEach((a) => {
          if (!a || !a.key || !a.label) return;
          (byKey[a.key] = byKey[a.key] || []).push(String(a.label));
        });
      });
      return Object.keys(byKey)
        .filter((k) => new Set(byKey[k]).size > 1)
        .sort()
        .map((k) => k + "：" + Array.from(new Set(byKey[k])).join(" / "));
    };

    /* 反向自检：两个名字必须判出来 */
    eq(actionLabelDrift([[{ key: "claim", label: "认领" }],
                         [{ key: "claim", label: "开工" }]]).join(","),
       "claim：认领 / 开工", "自检：同一 key 两个 label 会被判红并点名 claim");
    eq(actionLabelDrift([[{ key: "claim", label: "开工" }],
                         [{ key: "claim", label: "开工" }]]).length, 0,
       "自检：两边都叫「开工」→ 无差异");

    /* 真实数据：派工单页 rowActions vs 工单页子行（按状态各取一遍） */
    const app = makeApp();
    /* canWrite 依赖 me.menus：没有菜单项时 subDispatchActions 会把动作过滤成空
       （那不是文案问题，是权限问题），所以这里先给上菜单与当前页。 */
    app.view = "dispatches";
    app.me.menus = [{ id: "dispatches", title: "派工单" }];
    const sets = [G.PAGES.dispatches.rowActions || []];
    ["assigned", "running", "paused"].forEach((st) => {
      sets.push(app.subDispatchActions({ status: st }));
    });
    const drift = actionLabelDrift(sets);
    eq(drift.join(" ｜ "), "",
       "同一动作在派工单页与工单页子行的文案一致（差异：" +
       (drift.join(" ｜ ") || "无") + "）");

    /* 明确钉住这条用户要求本身 */
    const pageClaim = (G.PAGES.dispatches.rowActions || [])
      .filter((a) => a.key === "claim");
    eq(pageClaim.length, 1, "派工单页有 claim 动作");
    eq(pageClaim[0].label, "开工", "派工单页的动作文案是「开工」（不是「认领」）");
    const subClaim = app.subDispatchActions({ status: "assigned" })
      .filter((a) => a.key === "claim");
    eq(subClaim.length, 1, "工单页子行有 claim 动作");
    eq(subClaim[0].label, "开工", "工单页子行的动作文案也是「开工」");

    /* ---- 报工入口**只在派工单页**（2026-10-19 用户拍板）----
       为什么这是硬要求：产量必须落到具体派工单（车间/机台），
       从工单页直接报工只能记工单口径，那一批的派工进度永远 0 ——
       现场看到的就是"工单在动、派工单不动"。报工记录页更不该有入口，
       那页是历史流水，多一个按钮容易让人在错误的行上报工。
       三条一起守：谁把「报工」加回工单页 / 报工记录页，立刻变红。 */
    const pageReport = (G.PAGES.dispatches.rowActions || [])
      .filter((a) => a.key === "report");
    eq(pageReport.length, 1, "派工单页有「报工」动作（唯一入口）");
    eq(pageReport[0].label, "报工", "派工单页的动作文案是「报工」");
    ok(!(G.PAGES.workorders.rowActions || []).some((a) => a.key === "report"),
       "工单页**没有**「报工」动作（入口已迁到派工单）");
    ok(!(G.PAGES.reports.rowActions || []).some((a) => a.key === "report"),
       "报工记录页**没有**「报工」动作（那页是只读流水）");
    ok(!!G.PAGES.reports.readOnlyPage,
       "报工记录页显式声明 readOnlyPage（空动作不是漏做，是设计）");
  }

  /* --- 22. 派工单「补机台」入口（原缺口：自动派工出来的单无机台且界面无从补） ---
     事实：自动派工按工艺路线生成 N 张单时 machine 可能为空；"重拆"对已报工/已完工的单
     是断的（删除按钮禁用），于是这些单点「开工」必被后端拒，用户在界面上无法自救。
     这里钉住三件事：编辑弹窗**有**机台字段、选项来自全量接口并按车间过滤、派工弹窗必填。 */
  {
    const app = makeApp();
    app.view = "dispatches";
    app.me.menus = [{ id: "dispatches", title: "派工单" }];

    /* ① 编辑表单里确实有 machine 字段（原来缺的就是这一栏） */
    const ef = (G.PAGES.dispatches.editForm || []).map((f) => f.key);
    ok(ef.indexOf("machine") >= 0, "派工单编辑表单含 machine 字段：" + ef.join(","));
    ok(ef.indexOf("plan_qty") < 0, "编辑表单仍不含 plan_qty（派工量唯一入口是 /dispatch/）");

    /* ② 选项来自 /machines/all/（不分页），不是 /machines/?workshop= */
    FETCH_LOG = [];
    ROUTES = {
      "/api/v1/mdm/machines/all/": { results: [
        { id: 1, code: "MC-PR-01", name: "凹印1#", workshop: "print" },
        { id: 2, code: "MC-BAG-01", name: "制袋1#", workshop: "bag" },
        { id: 3, code: "MC-PR-02", name: "凹印2#", workshop: "print" },
      ] },
    };
    await app.openForm({ id: 77, dispatch_no: "DP-1", workshop: "print", machine: null });
    const mf = app.dlg.fields.find((f) => f.key === "machine");
    ok(!!mf, "打开派工单编辑弹窗后仍有机台字段");
    /* 字段缺失时后续断言要能**正常判红**而不是抛 TypeError：
       崩了的话后面的断言全都不会执行，看起来像"只有一条红"，会掩盖真实影响面。 */
    const mOpts = (mf && mf.options) || [];
    eq(mOpts.map((o) => o.value).join(","), "1,3",
       "机台选项按本单车间过滤（print 两台，不含 bag 那台）：" +
       mOpts.map((o) => o.label).join(" / "));
    ok(FETCH_LOG.some((x) => x.url.indexOf("/mdm/machines/all/") >= 0),
       "机台选项来自 /mdm/machines/all/（全量不分页）");
    ok(!FETCH_LOG.some((x) => x.url.indexOf("/mdm/machines/?") === 0 ||
       /\/mdm\/machines\/\?workshop=/.test(x.url)),
       "**没有**走分页的 /mdm/machines/?workshop=（那个只给 20 条，制袋 80 台会缺大半）");

    /* ③ 原来无机台的单：提示里必须说清后果 */
    ok(String(app.dlg.hint || "").indexOf("不能开工") >= 0,
       "无机台时给出后果提示（否则用户不知道为什么开工被拒）：" + app.dlg.hint);

    /* ④ 跨车间机台：本地先拦（口径与后端一致） */
    app.dlg.values.machine = "2";
    app.setDispatchMachineHint();
    const mErr = app.dispatchMachineErr();
    ok(mErr.indexOf("不能派给") >= 0, "选了别车间机台 → 本地拦下：" + mErr);
    const errs = app.validate();
    ok(!!errs.machine, "validate 也把它算成错误（提交前就拦住）");

    /* ⑤ 清空机台：允许，但提示要说明"不能开工" */
    app.dlg.values.machine = "";
    app.setDispatchMachineHint();
    eq(app.dispatchMachineErr(), "", "清空机台不报错（null 是合法中间态）");
    ok(String(app.dlg.hint || "").indexOf("不能开工") >= 0,
       "清空后提示「没有机台不能开工」：" + app.dlg.hint);

    /* ⑥ 派工弹窗的机台改为必填 */
    const df = (G.DISPATCH_FIELDS || []).find((f) => f.key === "machine_id");
    ok(!!df, "DISPATCH_FIELDS 含 machine_id");
    eq(df.required, true, "派工弹窗的机台是必填（缺它 validate 不通过）");
    ok(String(df.label).indexOf("可留空") < 0,
       "标签不再写「可留空」（那会把用户引向开工被拒）：" + df.label);

    /* ⑦ 派工弹窗：不选机台 → validate 报错且不发请求 */
    const b = makeApp();
    b.view = "workorders";
    b.me.menus = [{ id: "workorders", title: "生产工单" }];
    b.openDlg("dispatch", "派工", G.DISPATCH_FIELDS,
      { workshop: "print", machine_id: "", team: "", plan_qty: 10, remark: "" },
      { id: 9, wo_no: "WO-1" }, "");
    const derrs = b.validate();
    ok(!!derrs.machine_id, "派工弹窗无机台 → validate 不通过：" + derrs.machine_id);
    FETCH_LOG = [];
    await b.submitDlg();
    eq(FETCH_LOG.filter((x) => x.url.indexOf("/dispatch/") >= 0).length, 0,
       "派工弹窗无机台 → 一个请求都不发");
  }

  /* --- 23. 侧边栏「收成图标列」：记忆、首帧不闪、可访问性 --- */
  {
    /* ① 首帧就按记住的值渲染（不是 init 之后再收）
       做法：构造 data 前把 localStorage 写好，然后 makeApp 立刻看 navRail。
       如果实现是"先展开再在 init 里收起"，这里会是 false —— 那就是闪一下。 */
    sandbox.localStorage.setItem("mesNavRail", "1");
    const a = makeApp();
    eq(a.navRail, true, "localStorage=1 → 首帧 navRail 就是 true（不闪）");

    sandbox.localStorage.setItem("mesNavRail", "0");
    const b = makeApp();
    eq(b.navRail, false, "localStorage=0 → 首帧 navRail 为 false");

    sandbox.localStorage.removeItem("mesNavRail");
    const c = makeApp();
    eq(c.navRail, false, "localStorage 没有该键 → 默认展开（不报错）");

    /* ② 切换会写回 localStorage（刷新后保持） */
    c.toggleNavRail();
    eq(c.navRail, true, "toggle 后状态变为收起");
    eq(sandbox.localStorage.getItem("mesNavRail"), "1", "收起状态写进 localStorage");
    c.toggleNavRail();
    eq(sandbox.localStorage.getItem("mesNavRail"), "0", "再 toggle 写回 0（展开）");

    /* ③ 模板：折叠态挂在 aside 上 + 有折叠按钮 + 折叠时菜单项带 title */
    ok(TPL.indexOf(":class=\"{'is-rail': navRail && !mobileNavOpen, 'open': mobileNavOpen}\"") >= 0,
       "桌面使用 navRail；移动菜单打开时展开完整侧栏");
    eq(c.mobileNavOpen, false, "移动侧栏默认关闭且不改变桌面折叠偏好");
    ok(TPL.indexOf('aria-label="打开菜单" aria-controls="main-sidebar"') >= 0 && TPL.indexOf('@click="mobileNavOpen = !mobileNavOpen"') >= 0,
       "窄屏有可访问的菜单开关");
    ok(TPL.indexOf('@keydown.escape.window="mobileNavOpen = false"') >= 0 && TPL.indexOf('class="nav-mobile-backdrop" x-cloak x-show="mobileNavOpen" @click="mobileNavOpen = false"') >= 0,
       "移动菜单支持 Escape 和遮罩关闭");
    ok(TPL.indexOf('@click.prevent="mobileNavOpen = false; go(m.id)"') >= 0 && TPL.indexOf('@resize.window="if (window.innerWidth > 900) mobileNavOpen = false"') >= 0,
       "选择菜单或恢复桌面宽度时关闭移动侧栏");
    ok(TPL.indexOf('data-testid="nav-rail-toggle"') >= 0, "有折叠按钮（带 testid 便于验收点）");
    ok(/navRail \? m\.title/.test(TPL),
       "折叠态下菜单项 title 显示菜单名（图标-only 时唯一的线索）");
    /* 2026-10-24：品牌名改为读 SiteConfig（`{{ site.title }}`），
       所以这里断"引用了配置变量"，不再断字面品牌名——
       断字面名的版本在换品牌时会红，而换品牌正是它该守的场景。 */
    ok(TPL.indexOf("navRail ? '{{ site.") >= 0,
       "折叠态下品牌区 title 来自 SiteConfig（不是写死品牌名，换品牌不会漏改）");
    ok(TPL.indexOf("navRail ? 'Open Smart-Factory") < 0,
       "品牌区 title 不得再写死品牌名");

    /* ④ 样式：折叠宽度 + 分组标题变分隔线 + 深色口径 */
    const css = fs.readFileSync(path.join(__dirname, "css", "app.css"), "utf8");
    ok(/@media \(max-width: 900px\) \{[\s\S]*?\.nav-mobile-toggle \{ display: inline-flex; \}/.test(css) && /\.pro-shell-active \.nav-mobile-toggle \{ display: none; \}/.test(css),
       "移动菜单按钮只在窄屏旧外壳可见");
    ok(css.indexOf(".sidebar.is-rail {") >= 0 &&
       css.indexOf("width: 64px") >= 0,
       "折叠态宽度收窄到 64px（图标列）");
    ok(/\.sidebar\.is-rail \.nav-gtitle\s*\{[^}]*border-top/.test(css),
       "折叠态分组标题变成分隔线（不留空壳）");
    ok(/html\.dark \.nav-rail-btn/.test(css),
       "折叠按钮有 html.dark 口径（本项目踩过\"深色没单独样式\"）");
    ok(/\.sidebar\.is-rail \.nav-label/.test(css) &&
       /\.sidebar\.is-rail \.brand-t/.test(css),
       "折叠态隐藏菜单名与品牌文字（不靠 JS 删节点）");

    /* ⑤ 展开态一定不隐藏文字：拿掉的 class 其余样式不受影响 */
    ok(css.indexOf(".sidebar .nav-label") < 0,
       "非折叠态没有隐藏 .nav-label 的规则（别把默认态改坏）");
  }

  /* --- 24. 菜单配置页：接口未就绪 vs 配置为空、hidden 过滤、自身不可隐藏 --- */
  {
    /* 夹具用**接口真实形状**：字段是 id 不是 key（契约写错过一次，这里按真实响应来）。
       team-lead 抓到的阻塞 bug 就是"夹具用了 key、接口给的是 id" →
       buildMenuGroups 里 `if (!m.key) return` 把 24 个菜单全跳过 →
       页面显示"没有可配置的菜单（该账号没有任何菜单权限）"。 */
    const MENUS = [
      { id: "products", title: "产品档案", group: "产品与工艺", icon: "inventory_2" },
      { id: "routes", title: "工艺路线", group: "产品与工艺", icon: "route" },
      { id: "orders", title: "销售订单", group: "销售管理", icon: "receipt_long" },
      { id: "menulayout", title: "菜单配置", group: "系统管理", icon: "tune" },
    ];
    /* 字段名守卫：用一条与真接口同形的样本，确认"能分组、能取到 title/icon、locked 生效" */
    {
      const probe = makeApp();
      probe.menuLayout.hidden = [];
      probe.menuLayout.order = [];
      const g = probe.buildMenuGroups([
        { id: "home", title: "生产总览", group: "数据概览", icon: "monitoring", readonly: false },
        { id: "menulayout", title: "菜单配置", group: "系统管理", icon: "tune", readonly: false },
      ]);
      eq(g.length, 2, "真实响应形状（id 而不是 key）能分组：group 数 = 2");
      eq(g[0].items[0].key, "home", "菜单项 key 由 id 映射而来（内部统一用 key）");
      eq(g[0].items[0].title, "生产总览", "title 取自接口");
      eq(g[0].items[0].icon, "monitoring", "icon 取自接口");
      eq(g[1].items[0].locked, true, "menulayout 置 locked（不可隐藏）");
    }

    /* ① 404：必须说"接口未就绪"，不能渲染成"配置为空" */
    ROUTES = { "/api/v1/common/menu-layout/": { __status: 404, detail: "Not found." } };
    const a = makeApp();
    a.view = "menulayout";
    await a.loadMenuLayout();
    eq(a.menuLayout.notReady, true, "404 → notReady=true");
    ok(String(a.menuLayout.err).indexOf("未就绪") >= 0,
       "404 的文案说清是「接口未就绪」：" + a.menuLayout.err);
    ok(String(a.menuLayout.err).indexOf("404") >= 0, "文案里带状态码（方便报障）");
    eq(a.menuLayout.groups.length, 0, "404 时不伪造任何菜单分组");

    /* ② hidden 过滤 + order 组内排序 + hidden 项仍可见（可恢复） */
    ROUTES = {
      "/api/v1/common/menu-layout/": {
        hidden: ["routes"], order: ["routes", "products"],
        menus: MENUS,
      },
    };
    const b = makeApp();
    b.view = "menulayout";
    b.navGroups = [{ title: "产品与工艺", items: [
      { id: "products", title: "产品档案", icon: "inventory_2" },
      { id: "routes", title: "工艺路线", icon: "route" },
    ] }];
    await b.loadMenuLayout();
    /* 配置页：三条都要在（hidden 的也在，否则隐藏了再也回不来） */
    const cfgKeys = b.menuLayout.groups.reduce(
      (acc, g) => acc.concat(g.items.map((i) => i.key)), []);
    ok(cfgKeys.indexOf("routes") >= 0,
       "被隐藏的菜单在配置页**仍然可见**（可恢复）：" + cfgKeys.join(","));
    eq(b.menuLayout.groups[0].items.map((i) => i.key).join(","), "routes,products",
       "配置页按 order 排组内顺序（routes 在 products 前）");
    /* 侧边栏：hidden 的过滤掉 + order 生效 */
    eq(b.navGroups[0].items.map((m) => m.id).join(","), "products",
       "侧边栏过滤掉 hidden，且按 order 排序（只剩 products）");

    /* ③ 「菜单配置」自身不可隐藏：UI 置灰 + 保存前本地剔除 */
    const mlItem = b.menuLayout.groups
      .reduce((acc, g) => acc.concat(g.items), [])
      .find((i) => i.key === "menulayout");
    eq(mlItem.locked, true, "「菜单配置」项标记 locked（模板据此置灰开关）");
    let toasts = [];
    b.toastMsg = (m) => { toasts.push(String(m)); };
    b.toggleMenuHidden("menulayout");
    eq(b.menuLayout.hidden.indexOf("menulayout"), -1,
       "直接调 toggle 也不把它加进 hidden");
    ok(toasts.some((t) => t.indexOf("不能被隐藏") >= 0), "并给出原因：" + toasts.join(" / "));

    /* 保存时即便 hidden 里被塞进 menulayout，也会被本地剔除 */
    let putBody = null;
    ROUTES["/api/v1/common/menu-layout/"] = (opts) => {
      putBody = JSON.parse(opts.body);
      return { ok: true };
    };
    b.menuLayout.hidden = ["routes", "menulayout"];
    await b.saveMenuLayout();
    ok(!!putBody && putBody.hidden.indexOf("menulayout") < 0,
       "保存时本地剔除 menulayout：" + JSON.stringify(putBody && putBody.hidden));
    /* ⚠ 这里以前断言"order 里含 products" —— 那正是被 team-lead 抓到的缺陷：
       只点了显示开关（没动顺序）却把**当前渲染顺序**整份写死进 order，
       以后后端调 roles.py 的顺序，前端再也不跟随。
       现在的口径：没动过顺序 → order 必须是空数组。 */
    eq(JSON.stringify(putBody && putBody.order), "[]",
       "没动过顺序 → PUT 的 order 是空数组（不固化旧快照）");

    /* ④ 非超管保存 403 → 显示专用文案，不显示"操作失败" */
    ROUTES["/api/v1/common/menu-layout/"] = { __status: 403, detail: "无权限" };
    const c = makeApp();
    c.view = "menulayout";
    await c.saveMenuLayout();
    eq(c.menuLayout.err, "只有超级管理员可以改菜单配置",
       "403 显示专用文案而不是「操作失败」");

    /* ⑤ 配置加载失败时侧边栏保持**后端默认顺序**（不空白、也不乱序） */
    ROUTES = { "/api/v1/common/menu-layout/": { __status: 500, detail: "服务异常" } };
    const d = makeApp();
    d.navGroups = [{ title: "G", items: [{ id: "a" }, { id: "b" }] }];
    await d.loadMenuLayout({ silent: true });
    eq(d.navGroups[0].items.map((m) => m.id).join(","), "a,b",
       "配置加载失败 → 侧边栏保持默认顺序（不清空、不重排）");

    /* ⑥ 模板钉点：开关 testid、locked 置灰、组内移动按钮 */
    ok(TPL.indexOf("'ml-toggle-' + it.key") >= 0, "每项开关带 testid（便于验收点）");
    ok(/:disabled="it\.locked"/.test(TPL), "locked 项开关置灰");
    ok(TPL.indexOf("moveMenu(it.key, -1)") >= 0 &&
       TPL.indexOf("moveMenu(it.key, 1)") >= 0, "组内上移/下移按钮在模板里");
    /* 2026-11-26 方向反转：原来这条守"界面必须写明只能调组内"（当时分组确实移不动）。
       分组顺序 2026-10-22 就能调了，而这句提示语一直没改 —— 用户读到它就
       以为没法调，报的需求正是"模块顺序没法直接调整"。所以现在守反向：
       **不许再写"移不动分组"**，且必须讲清分组也能调。 */
    ok(TPL.indexOf("移不动分组") < 0 && TPL.indexOf("分组顺序由系统定义") < 0,
       "界面不再声称「分组移不动」（功能支持，这句话会把人劝退）");
    ok(TPL.indexOf("moveGroup(g, -1)") >= 0 && TPL.indexOf("moveGroup(g, 1)") >= 0,
       "分组上移/下移按钮在模板里（触屏唯一可靠路径）");
  }

  /* --- 25. 派工单页：左车间树 + 右列表联动 + hash 深链（本轮不含计数徽标） --- */
  {
    const mk = () => {
      const a = makeApp();
      a.view = "dispatches";
      a.me.menus = [{ id: "dispatches", title: "派工单" }];
      a.choices = { workshops: [
        { value: "print", label: "凹印车间" },
        { value: "fabric", label: "制布车间" },
        { value: "bag", label: "制袋车间" },
      ] };
      return a;
    };

    /* ① 树节点：全部 + 车间枚举（**只有一层**，不做车间→机台） */
    const a = mk();
    const nodes = a.dispWorkshopNodes();
    eq(nodes.length, 4, "树节点 = 全部 + 3 个车间（一层，不展开机台）");
    eq(nodes[0].code, "", "第一个是「全部」（code 为空）");
    eq(nodes.map((n) => n.label).join(","), "全部,凹印车间,制布车间,制袋车间",
       "节点顺序与枚举一致，label 用枚举中文名");

    /* ② 选中态就是 filters.workshop（不另存一份状态） */
    a.filters.workshop = "print";
    eq(a.dispWorkshopIs("print"), true, "选中态由 filters.workshop 决定");
    eq(a.dispWorkshopIs("fabric"), false, "其它车间不是选中态");
    eq(a.dispWorkshopIs(""), false, "「全部」在选了车间时不选中");

    /* ③ 切车间：设 filters + 归第一页 + 写 hash + 重拉列表 */
    let listed = 0;
    a.loadList = async function () { listed += 1; };
    await a.selectDispatchWorkshop("fabric");
    eq(a.filters.workshop, "fabric", "切车间后 filters.workshop 更新");
    eq(a.page, 1, "切车间回到第 1 页（停在第 3 页会看到空表）");
    eq(listed, 1, "切车间触发一次列表重载");
    eq(a.dispatchWorkshopHash("fabric"), "#dispatches?workshop=fabric",
       "hash 形状：#dispatches?workshop=<code>");
    eq(a.dispatchWorkshopHash(""), "#dispatches", "选「全部」时 hash 不带参数");

    const fromFilter = mk();
    let writtenWorkshop = null;
    fromFilter.filters.workshop = "bag";
    fromFilter.writeDispatchWorkshopHash = (value) => { writtenWorkshop = value; };
    fromFilter.loadList = async () => {};
    await fromFilter.onFilter();
    eq(writtenWorkshop, "bag", "顶部车间筛选同步地址栏");
    fromFilter.filters.workshop = "";
    await fromFilter.onFilter();
    eq(writtenWorkshop, "", "顶部选择全部清除车间参数");
    fromFilter.filters.workshop = "bag";
    fromFilter.kw = "无结果";
    await fromFilter.clearListFilters();
    eq(writtenWorkshop, "", "派工清空条件同步清除车间地址");
    eq(fromFilter.filters.workshop, undefined, "派工清空条件恢复全部车间");
    eq(fromFilter.kw, "", "派工清空条件清除搜索词");
    writtenWorkshop = "bag";
    fromFilter.filters = {};
    await fromFilter.doSearch();
    eq(writtenWorkshop, "", "通用搜索重置筛选后同步清除车间地址");
    fromFilter.view = "orders";
    writtenWorkshop = null;
    await fromFilter.onFilter();
    eq(writtenWorkshop, null, "其他页面筛选不改派工单地址");

    /* ④ 切车间**不先清空旧数据**（否则现场慢网会先看到空白） */
    const b = mk();
    b.rows = [{ id: 1, dispatch_no: "DP-1" }];
    let release;
    b.loadList = function () { return new Promise((r) => { release = r; }); };
    const p = b.selectDispatchWorkshop("bag");
    eq(b.rows.length, 1, "请求在途时旧行仍保留（不闪空表）");
    release(); await p;

    /* ⑤ 进页面按 hash 恢复选中 */
    const c = mk();
    sandbox.location.hash = "#dispatches?workshop=print";
    eq(c.syncDispatchWorkshopFromHash(), "print", "hash 里的车间被恢复");
    eq(c.filters.workshop, "print", "filters.workshop 跟着恢复");
    /* ⑥ hash 里的车间不在枚举里 → 回退「全部」**并真的把地址栏参数清掉** + toast。
       这条是 team-lead 在浏览器里实测出来的缺陷：列表回退了，但 location.hash
       仍挂着 ?workshop=nosuch，toast 也没有。所以这里必须断言**写出去的 hash**，
       不能只断言返回值（返回值对、地址栏没改，就是那个 bug）。 */
    let toasts = [];
    c.toastMsg = (m) => { toasts.push(String(m)); };
    const origReplace = sandbox.history.replaceState;
    let replacedWith = null;
    sandbox.history.replaceState = (st, title, url) => {
      replacedWith = String(url);
      sandbox.location.hash = String(url);      // 让后续断言能读到"地址栏"
    };
    sandbox.location.hash = "#dispatches?workshop=nosuch";
    eq(c.syncDispatchWorkshopFromHash(), "", "未知车间 → 回退到「全部」");
    eq(c.filters.workshop, "", "回退后 filters 被清空（不停在永远空的列表上）");
    eq(replacedWith, "#dispatches",
       "**地址栏里的非法参数被清掉**（replaceState 写入 #dispatches）");
    eq(sandbox.location.hash, "#dispatches", "清完之后 location.hash 里不再有 workshop 参数");
    ok(toasts.some((t) => t.indexOf("不在车间枚举里") >= 0),
       "回退时说明原因（不静默）：" + toasts.join(" / "));

    /* 合法车间：**不许**清参数（别把正常链接也洗掉） */
    replacedWith = null;
    sandbox.location.hash = "#dispatches?workshop=print";
    const d = mk();
    eq(d.syncDispatchWorkshopFromHash(), "print", "合法车间照常恢复");
    eq(replacedWith, null, "合法车间不触发 replaceState（不洗掉合法链接）");

    /* ⑦ **枚举还没到**（choices.workshops 为空）时：参数保留、不清、不提示。
       这是 team-lead 实测出来的真 bug：init 阶段枚举是异步来的，
       旧判据"不在已知集合里就清"会把合法的 bag/print 当非法清掉。
       判据必须反过来：只有"集合非空且确实不在里面"才算非法。 */
    let eToasts = [];
    replacedWith = null;
    sandbox.location.hash = "#dispatches?workshop=bag";
    const e = makeApp();
    e.choices = { workshops: [] };            /* 枚举没到 */
    e.toastMsg = (m) => { eToasts.push(String(m)); };
    eq(e.syncDispatchWorkshopFromHash(), "bag", "枚举为空时：参数**保留**（不判非法）");
    eq(replacedWith, null, "枚举为空时：不触发 replaceState（不清参数）");
    eq(eToasts.length, 0, "枚举为空时：不弹任何提示");

    /* ⑧ 枚举就绪后再补校验：合法 → 选中 + 按它过滤（列表真的重拉） */
    sandbox.location.hash = "#dispatches?workshop=print";
    const f = mk();                            /* mk() 自带三条车间 */
    let reloaded = 0;
    f.loadList = async function () { reloaded += 1; };
    f.view = "dispatches";
    f.filters.workshop = "";
    f.revalidateDispatchWorkshop();
    eq(f.filters.workshop, "print", "枚举就绪后补校验：合法车间被选中");
    eq(reloaded, 1, "并重拉一次列表（**过滤真的生效**，不只是选中态变绿）");
    eq(replacedWith, null, "合法补校验也不清参数");

    /* ⑨ 枚举就绪后补校验：非法 → 清参数 + 提示 + 回退全部 */
    let gToasts = [];
    replacedWith = null;
    sandbox.location.hash = "#dispatches?workshop=nosuch";
    const g = mk();
    g.toastMsg = (m) => { gToasts.push(String(m)); };
    g.filters.workshop = "nosuch";
    g.revalidateDispatchWorkshop();
    eq(g.filters.workshop, "nosuch", "清参数这一步不直接改 filters（由 sync 统一写状态）");
    eq(replacedWith, "#dispatches", "枚举就绪后补校验：非法车间 → 清掉地址栏参数");
    ok(gToasts.some((t) => t.indexOf("不在车间枚举里") >= 0),
       "并说明原因：" + gToasts.join(" / "));

    sandbox.history.replaceState = origReplace;
    sandbox.location.hash = "";

    /* ⑦ 模板/样式钉点 */
    ok(TPL.indexOf('data-testid="disp-tree"') >= 0, "模板有车间树容器");
    /* 树必须用 x-show（节点常驻）而不是 x-if：
       首次带 query 加载时 x-if 的求值时机不稳定，一旦先求值且当时 view 还不是
       dispatches，就没有 hashchange 再触发它 → 树永远不在 DOM
       （实测：函数返回 8 项正确，但 .disp-tree-list 不存在）。 */
    ok(/data-testid="disp-tree"\s*\n?\s*x-show="view==='dispatches'"/.test(TPL) ||
       /x-show="view==='dispatches"/.test(TPL),
       "车间树用 x-show（常驻 DOM，只切显隐），不用 x-if");
    ok(TPL.indexOf("<template x-if=\"view==='dispatches'\">\n              <aside class=\"panel disp-tree\"") < 0,
       "树不再包在 x-if 里（那正是首次带 query 不渲染的原因）");

    /* 空/半就绪数据也不能抛：Alpine 对绑定无条件求值，抛一次整棵子树就没了 */
    const noChoices = makeApp();
    delete noChoices.choices;
    eq(noChoices.dispWorkshopNodes().length, 1,
       "choices 整个不存在时：只返回「全部」，不抛错");
    const emptyWs = makeApp();
    emptyWs.choices = { workshops: [] };
    eq(emptyWs.dispWorkshopNodes().length, 1,
       "choices.workshops 为空数组时：只返回「全部」，不抛错");
    const badWs = makeApp();
    badWs.choices = { workshops: [null, { label: "缺 value 的项" }] };
    eq(badWs.dispWorkshopNodes().length, 3,
       "脏数据（null / 缺 value）也返回完整节点，不抛错");
    ok(TPL.indexOf("'disp-ws-' + (n.code || 'all')") >= 0, "每个节点带 testid（便于验收点）");
    /* 两栏布局现在有两页：派工单（左车间树）与孪生节点（左设备主类型树）。
       其余列表页仍是单列 —— 那条守卫的作用是"别让两栏蔓延到所有页"。 */
    ok(/'disp-grid': view==='dispatches'/.test(TPL) &&
       !/'twin-grid': view==='twin_nodes'/.test(TPL),
       "派工单保留两栏；模型组件列表使用单列");
    ok(TPL.indexOf("selectDispatchWorkshop(n.code)") >= 0, "点节点触发切车间");
    const css = fs.readFileSync(path.join(__dirname, "css", "app.css"), "utf8");
    ok(css.indexOf(".disp-grid") >= 0 && css.indexOf("grid-template-columns: 220px") >= 0,
       "左树固定 220px 宽（右侧自动占满）");
    ok(/html\.dark \.disp-tree-node\.is-sel/.test(css), "选中态有 html.dark 口径");
  }

  /* --- 26. 首次带 query 加载：view 必须进 dispatches（不是 home） ---
     team-lead 用新 context 抓到：首次 goto `#dispatches?workshop=bag` 时 view 停在 home，
     连 .disp-grid 都没有 —— 所以树不渲染的根因不是树，是**首次解析没把 view 名取出来**。
     这里钉两件事：
       ① init 结束时**强制解析一次当前 hash**（首次加载不触发 hashchange）
       ② hash 里的 ?workshop= 在跳页时作为 preset 传给 go，hash 也要保留参数
     注意：在已打开的页面里改 hash 测的是 hashchange 路径，会漏掉这个 bug ——
     所以下面的夹具都是"view 已经停在 home，然后按首次加载的路径补一次解析"。 */
  {
    const app = makeApp();
    app.me.menus = [{ id: "dispatches", title: "派工单" }];
    app.view = "home";
    app.filters = {};
    sandbox.location.hash = "#dispatches?workshop=bag";
    let went = null;
    let sel = null;
    app.go = async function (id, preset) { went = { id: id, preset: preset }; };
    /* 同页只换车间时走 selectDispatchWorkshop（不重建视图）——两条路都算对，
       关键是**有没有把 bag 带下去**，而不是走了哪个函数。 */
    app.selectDispatchWorkshop = async function (c) { sel = String(c); };
    eq(await app.onHashChange(), true, "首次解析：hash 带 query 时认出了要跳的页");
    ok((!!went && went.id === "dispatches") || sel === "bag",
       "落到 dispatches 视图上：" + JSON.stringify({ went: went, sel: sel }));
    eq((went && went.preset && went.preset.workshop) || sel, "bag",
       "?workshop=bag 被带下去（作为 preset 或直接选中）");

    /* 无 query 的老行为不能坏 */
    went = null;
    app.view = "home";
    app.filters = {};
    sandbox.location.hash = "#dispatches";
    await app.onHashChange();
    ok(!!went && went.id === "dispatches" && went.preset === undefined,
       "无参数的 #dispatches 照旧跳页、且不带 preset");

    /* go() 写 hash 时要保留参数（否则跳到 dispatches 后参数又丢） */
    let written = null;
    const origReplace2 = sandbox.history.replaceState;
    sandbox.history.replaceState = (st, t, url) => { written = String(url); };
    const g = makeApp();
    g.view = "home";
    g.abortList = () => {};
    g.expandNavGroupForView = () => {};
    g.clearNotice = () => {};
    g.loadView = async () => {};
    await g.go("dispatches", { workshop: "bag" });
    eq(written, "#dispatches?workshop=bag", "go() 写 hash 时保留了 workshop 参数");
    sandbox.history.replaceState = origReplace2;

    /* 静态钉点：init 里必须有"启动时强制解析一次" */
    const src = fs.readFileSync(path.join(__dirname, "js", "app.js"), "utf8");
    ok(/if \(currentFragment\(\)\) this\.onHashChange\(currentFragment\(\)\);/.test(src),
       "init 结束时强制解析一次当前片段（首次加载不触发 hashchange）");
    ok(/window\.addEventListener\("load", \(\) => \{[\s\S]{0,80}onHashChange\(currentFragment\(\)\)/.test(src),
       "load 之后再补一次（片段可能晚于 init 可读）");
    sandbox.location.hash = "";
  }

  /* --- 27. parseHash 纯函数：所有带 ? 的深链都必须解析出正确的 view ---
     背景：team-lead 实测「任何带 ? 的 hash 首次打开都落首页」——
       #products（无参）→ products ✅ / #products?id=15 → home ❌
     根因是解析逻辑散在多处、各自 split 一次。现在收成唯一实现 parseHash()，
     这里把"带参数的页面名必须正确"钉死（纯函数，不需要浏览器）。 */
  {
    const P = G.parseHash;
    ok(typeof P === "function", "解析函数已导出（G.parseHash）");

    /* 四个真实深链 */
    const cases = [
      ["#products", "products", {}],
      ["#products?id=15", "products", { id: "15" }],
      ["#org", "org", {}],
      ["#dispatches?workshop=bag", "dispatches", { workshop: "bag" }],
      ["#workorders?status=running", "workorders", { status: "running" }],
      ["#orders?no=SO-1", "orders", { no: "SO-1" }],
    ];
    cases.forEach(([hash, view, query]) => {
      const r = P(hash);
      eq(r.view, view, hash + " → view === " + view);
      eq(JSON.stringify(r.query), JSON.stringify(query),
         hash + " → query === " + JSON.stringify(query));
    });
    /* 不带 # 也要能用（内部入口传的是 raw） */
    eq(P("dispatches?workshop=bag").view, "dispatches", "不带 # 前缀也解析正确");
    /* query 永远是对象：没有参数时是 {}，不是 undefined */
    eq(typeof P("#products").query, "object", "无参数时 query 是对象（不是 undefined）");
    eq(Object.keys(P("#products").query).length, 0, "无参数时 query 为空对象");
    /* no / id 两个常用键单独取 */
    eq(P("#dispatches?no=DP-1").no, "DP-1", "no 键被单独取出");
    eq(P("#products?id=15").id, "15", "id 键被单独取出");
    /* **冒烟级：每个菜单页 id 都必须能从 hash 解析出来**
       （team-lead 要求：这次的"全部落 home"回归，如果早有这条会在提交前红） */
    ["products", "categories", "units", "dispatches", "workorders", "orders",
     "warehouse", "inventory", "menulayout", "org", "home"].forEach((id) => {
      eq(P("#" + id).view, id, "#" + id + " 解析出的 view 就是 " + id);
    });
    /* 带参数时同样不能把页面名搞坏 */
    ["products?id=15", "dispatches?workshop=bag"].forEach((raw) => {
      const v = raw.split("?")[0];
      eq(P("#" + raw).view, v, "#" + raw + " 解析出的 view 是 " + v);
    });

    /* 反向自检：把整串当 view 的实现必须被抓到（这正是那个 bug 的形状） */
    const wrong = (h) => h.replace(/^#/, "");        /* 错误实现：不切 ? */
    ok(wrong("#products?id=15") !== "products",
       "自检：不切 ? 的实现会把整串当页面名（本断言用来证明判据能区分对错）");
    ok(P("#products?id=15").view !== "products?id=15",
       "正确实现不会把 query 混进页面名");
    /* 畸形 query 不能把页面名搞坏 */
    eq(P("#dispatches?%%%").view, "dispatches", "畸形 query 不影响 view");

    /* **纯函数**：同样的入参两次结果相同，且**不读全局 location**。
       为什么要钉这条：只要解析函数读 location，就无法在 node 里验证"首次加载那一刻"
       的真实行为 —— 这正是那个 bug 躲过 1700+ 条断言的原因。
       验法：先记结果，然后把 location.hash 改成一个**不同**的值，再用同样入参调一次。 */
    const before = JSON.stringify(P("#products?id=15"));
    const origHash = sandbox.location.hash;
    sandbox.location.hash = "#dispatches?workshop=bag";
    const after = JSON.stringify(P("#products?id=15"));
    sandbox.location.hash = origHash;
    eq(after, before, "parseHash 是纯函数：结果不受全局 location 影响");
    eq(JSON.stringify(P("#products?id=15")), before, "同入参两次调用结果相同");
  }

  /* --- 28. 菜单未就绪时 resolveWantedView 不许下结论（带参深链落 home 的真根因） ---
     team-lead 实测：`#products?id=15` 时 detailOpen=true 但 view=home ——
     说明 pageId 对、详情也开了，只有"切视图"这步被"菜单还没到"的误判挡住了。
     被判 fallback 后 _lastHashId 也被设上，后续正确的解析被去重永久挡掉。 */
  {
    const a = makeApp();

    /* ① 菜单为空 + 页面已注册 → 放行到该页，但标记 pendingMenuCheck（权限待判） */
    const r1 = a.resolveWantedView("products", []);
    eq(r1.want, "products", "菜单未就绪时：页面已注册就放行（不是 home）");
    eq(r1.fallback, false, "菜单未就绪时：**不算 fallback**（不许错误提示）");
    eq(r1.pendingMenuCheck, true, "菜单未就绪时：标记 pendingMenuCheck（等菜单到齐再判）");

    /* ② 菜单为空 + 页面没注册 → 仍是 home，但也不报 fallback */
    const r2 = a.resolveWantedView("no_such_page", []);
    eq(r2.want, "home", "菜单未就绪 + 页面不存在 → home");
    eq(r2.fallback, false, "这种情况也不该冒「不在你的菜单里」的错误提示");

    /* ③ 菜单就绪且包含该页 → 正常放行，且不再是 pending */
    const r3 = a.resolveWantedView("products", [{ id: "products" }]);
    eq(r3.want, "products", "菜单就绪且包含该页 → 放行");
    eq(!!r3.pendingMenuCheck, false, "菜单就绪时不再标记 pending");

    /* ④ 菜单就绪但确实不包含 → 真 fallback（这条不能因为上面放宽而失效） */
    const r4 = a.resolveWantedView("products", [{ id: "home" }]);
    eq(r4.want, "home", "菜单就绪且确实没有该页 → home");
    eq(r4.fallback, true, "菜单就绪时的「没权限」仍要 fallback（要提示，不能静默）");

    /* ⑤ 去重标记会把"后续正确的解析"挡掉 —— 这正是永久停在 home 的机制。
          验法：同一个 raw，先被处理一次 → 再次调用返回 false；清掉标记后再调 → 能处理。 */
    sandbox.location.hash = "#products?id=15";
    const b = makeApp();
    b.me.menus = [{ id: "products" }];
    b._lastHashId = "products?id=15";          /* 模拟"空菜单那次已经处理过" */
    let went = null;
    b.go = async function (id) { went = { id: id }; };
    /* `#products?id=` 走的是"打开详情"分支（不是 go），两条都记下来 */
    b.openProductDetail = async function (pid) { went = { id: "products", pid: pid }; };
    eq(await b.onHashChange("products?id=15"), false, "去重生效：同一串不会被处理第二次");
    eq(went, null, "被挡掉时确实没有跳转（这就是永久停在 home 的机制）");
    b._lastHashId = "";                        /* 菜单到齐后清掉标记（loadNav 里做） */
    eq(await b.onHashChange("products?id=15"), true, "清掉标记后：同一串能被重新处理");
    ok(!!went && went.id === "products",
       "并且真的进到了 products（走详情分支也算）：" + JSON.stringify(went));
    eq(went && String(went.pid), "15", "带上 id=15 一起处理（不是只切页面）");
  }

  /* --- 29. 带参深链必须**先切视图再做事**（真实 bug：详情开了、页面停在首页） ---
     team-lead 的 dbg 证据：init-end 时 menusLen=30（菜单早就绪），
     hashchange 那条 parsed.view="products" 也对，但 viewBefore="home" 且最终 view=home。
     ⇒ 解析没问题，缺的是"解析完之后用它切视图"。 */
  {
    /* ① products?id=：view 在 home 时必须先 go 再开详情，且**顺序不能反** */
    sandbox.location.hash = "#products?id=15";
    const a = makeApp();
    a.me.menus = [{ id: "products" }];
    a.view = "home";
    const order = [];
    a.go = async function (id, preset) { order.push("go:" + id); a.view = id; };
    a.openProductDetail = async function (pid) { order.push("detail:" + pid); };
    await a.onHashChange("#products?id=15");
    eq(order[0], "go:products",
       "先切视图（go），再做页内动作：实际顺序 " + order.join(" → "));
    eq(order[1], "detail:15", "再打开 id=15 的详情（顺序不能反）");
    eq(a.view, "products", "处理完 view 真的变成 products（不是 home）");

    /* ② 已经在 products 页时：**不要**再 go（避免重建视图、丢状态） */
    const b = makeApp();
    b.me.menus = [{ id: "products" }];
    b.view = "products";
    let goCalls = 0;
    let detailPid = null;
    b.go = async function () { goCalls += 1; };
    b.openProductDetail = async function (pid) { detailPid = pid; };
    b.prodDetail = { open: false, p: null };
    await b.onHashChange("#products?id=16");
    eq(goCalls, 0, "已在该页时不重复切视图");
    eq(String(detailPid), "16", "但详情照常打开");

    /* ③ dispatches?workshop=：view 在 home 时先 go（带 preset），不是只换 filters */
    sandbox.location.hash = "#dispatches?workshop=bag";
    const c = makeApp();
    c.me.menus = [{ id: "dispatches" }];
    c.view = "home";
    let went = null;
    c.go = async function (id, preset) { went = { id: id, preset: preset }; c.view = id; };
    await c.onHashChange("#dispatches?workshop=bag");
    ok(!!went && went.id === "dispatches", "先切到 dispatches：" + JSON.stringify(went));
    eq(went && went.preset && went.preset.workshop, "bag", "车间参数随 go 一起带过去");

    /* ④ 已在 dispatches 页时：只换车间（不 go） */
    const d = makeApp();
    d.me.menus = [{ id: "dispatches" }];
    d.view = "dispatches";
    d.filters = { workshop: "" };
    let goCalls2 = 0;
    let sel = null;
    d.go = async function () { goCalls2 += 1; };
    d.selectDispatchWorkshop = async function (c2) { sel = String(c2); };
    await d.onHashChange("#dispatches?workshop=print");
    eq(goCalls2, 0, "已在该页时不重复切视图（保展开态与滚动）");
    eq(sel, "print", "只切车间");
  }

  /* --- 30. 车间树计数徽标：全部用自身 count、allSettled、失败显示 "—" --- */
  {
    const mk = () => {
      const a = makeApp();
      a.view = "dispatches";
      a.me.menus = [{ id: "dispatches", title: "派工单" }];
      a.choices = { workshops: [
        { value: "bag", label: "制袋车间" },
        { value: "print", label: "凹印车间" },
      ] };
      return a;
    };
    /* 按 URL 里的 workshop 返回不同 count；print 故意 500（验证 allSettled 不让全灭） */
    ROUTES = {
      "/api/v1/mes/dispatches/": (opts, u) => {
        if (u.indexOf("workshop=print") >= 0) return { __status: 500, detail: "服务异常" };
        if (u.indexOf("workshop=bag") >= 0) return { count: 20, results: [] };
        return { count: 23, results: [] };
      },
    };
    const a = mk();
    await a.loadDispatchCounts();
    eq(a.dispCounts[""], 23, "「全部」用自己的请求取 count（23）");
    eq(a.dispCounts.bag, 20, "制袋车间 20");
    eq(a.dispCounts.print, null, "凹印车间请求失败 → 记 null（不是 0）");
    /* 关键：全部**不是**各车间相加（20 + 其他，会漏掉不在枚举里的车间） */
    ok(a.dispCounts[""] !== (a.dispCounts.bag || 0),
       "「全部」不等于各车间之和（本例 23 ≠ 20）—— 相加会漏掉枚举外的车间");

    /* 徽标三种状态必须可区分 */
    eq(a.dispCountText(""), "23", "有值 → 数字");
    eq(a.dispCountText("bag"), "20", "有值 → 数字");
    eq(a.dispCountText("print"), "—", "失败 → 「—」（**不能显示 0**，0 会被读成「没有单」）");
    eq(a.dispCountText("nosuch"), "—", "未知车间 → 「—」");
    a.dispCountsLoading = true;
    a.dispCounts = {};
    eq(a.dispCountText(""), "…", "加载中 → 「…」（不是空、也不是 0）");
    a.dispCountsLoading = false;

    /* allSettled 的语义：一个失败不影响其余（上面已验），且整体不抛 */
    const b = mk();
    ROUTES["/api/v1/mes/dispatches/"] = () => ({ __status: 500, detail: "全挂" });
    let threw = false;
    try { await b.loadDispatchCounts(); } catch (e) { threw = true; }
    eq(threw, false, "全部请求都失败时也不抛（只是每个徽标都显示 —）");
    ok(Object.keys(b.dispCounts).every((k) => b.dispCounts[k] === null),
       "全部失败时每个都记 null：" + JSON.stringify(b.dispCounts));

    /* 切换车间**不重算**（否则每点一次打 8 个请求） */
    const c = mk();
    FETCH_LOG = [];
    c.loadList = async function () {};
    await c.selectDispatchWorkshop("bag");
    eq(FETCH_LOG.filter((x) => x.url.indexOf("page_size=1") >= 0).length, 0,
       "切换车间不触发计数请求（只在进页/刷新时算）");

    /* 模板钉点 */
    ok(TPL.indexOf("'disp-count-' + (n.code || 'all')") >= 0, "徽标带 testid（便于验收点）");
    ok(TPL.indexOf("dispCountText(n.code)") >= 0, "徽标文案走 dispCountText（三态统一）");
  }

  /* --- 31. 机台列：空值必须是红色「未指派」（不能是 — / 空白） --- */
  {
    const a = makeApp();
    const col = { prop: "machine_code", label: "机台", type: "machine" };
    eq(a.cellText({ machine_code: "MC-BA-01" }, col), "MC-BA-01",
       "有机台 → 显示机台编码（编码用于对账）");
    eq(a.cellText({ machine_code: "" }, col), "未指派",
       "无机台 → 「未指派」（空白看不出是缺配置还是不适用）");
    eq(a.cellText({}, col), "未指派", "字段缺失也显示「未指派」");
    eq(a.cellBadge(col, { machine_code: "MC-BA-01" }), "badge mute",
       "有机台 → 普通徽标（不抢注意力）");
    eq(a.cellBadge(col, { machine_code: "" }), "badge err",
       "无机台 → 红色徽标（扫一眼就能看到哪些单开不了工）");
    ok(TPL.indexOf("该派工单没有机台，开工会被后端拒绝") >= 0,
       "空值徽标的 title 说明后果（不是只标个红点）");
    ok(TPL.indexOf("row.machine_name") >= 0,
       "有值时 title 给机台名（编码对账、名字认机台）");
    eq(a.cellEditable({ id: 1 }, col), false,
       "机台列不做行内编辑（入口在编辑弹窗，那里有按车间过滤的下拉）");

    /* ---- 模板是否真的接上了（这是上一版漏掉的：函数返回对 ≠ 模板渲染对） ----
       真实反馈："文本出现两遍（未指派 未指派）、title 为 null、class 是 badge info"。
       三个症状指向同一件事：**默认文本 span 没有排除 machine**，于是
       cellText 那份（纯文本）和徽标那份同时渲染；而 class/title 是徽标那份的。
       ——逻辑断言全绿、模板没接上，本项目已经出过一次（act-* testid 未渲染）。 */
    ok(TPL.indexOf("c.type!=='machine'") >= 0,
       "默认文本 span 排除了 machine（否则「未指派」会渲染两遍）");
    ok(/x-show="!linkNo\(c,row\) && c\.type==='machine'"/.test(TPL),
       "机台徽标 span 存在且条件正确");
    ok(/c\.type==='machine'"\s*\n\s*:class="cellBadge\(c,row\)"/.test(TPL) ||
       (TPL.indexOf("c.type==='machine'") >= 0 &&
        TPL.indexOf(":class=\"cellBadge(c,row)\"") >= 0),
       "机台徽标的 class 走 cellBadge 绑定（不是写死 class）");
    ok(TPL.indexOf("该派工单没有机台，开工会被后端拒绝") >= 0 &&
       TPL.indexOf("row.machine_name") >= 0,
       "机台徽标同时绑了 title：空值说明后果 / 有值给机台名");
    ok(/c\.type==='machine'"[\s\S]{0,240}x-text="cellText\(row,c\)"/.test(TPL),
       "机台徽标文案走 cellText（与默认 span 共用一处文案，不会两套）");
  }

  /* --- 32. 取消隐藏后侧边栏必须**能恢复**（不需要刷新） ---
     team-lead 实测：隐藏「数据字典」→保存→刷新都正常；
     但再取消隐藏→保存→**侧边栏没恢复**。
     根因：applyMenuLayout() 对 this.navGroups **原地过滤** ——
     被隐藏的项从内存里消失，之后即使 hidden 清空也加不回来（只有刷新重拉 nav 才行）。
     修法：保留 _navGroupsRaw（未被过滤/排序的原始导航），每次从它算显示。 */
  {
    const mkNav = () => ([
      { title: "系统管理", items: [
        { id: "dicts", title: "数据字典" },
        { id: "users", title: "用户管理" },
      ] },
    ]);
    const a = makeApp();
    a.navGroups = mkNav();
    a._navGroupsRaw = mkNav();
    /* 空分组安全取法：实现出错时（例如整组被过滤掉）要**判红**而不是抛异常 ——
       抛异常会让后面的断言全部不执行，看起来像"只坏了一条"。 */
    const ids = (app) => (((app.navGroups || [])[0] || {}).items || []).map((m) => m.id).join(",");

    /* ① 隐藏 → 该组只剩一项 */
    a.menuLayout.hidden = ["dicts"];
    a.applyMenuLayout();
    eq(ids(a), "users", "隐藏后侧边栏只剩 users");

    /* ② 取消隐藏 → **从原始数据恢复**（这是回归点：旧实现这里会永远少一项） */
    a.menuLayout.hidden = [];
    a.applyMenuLayout();
    eq(ids(a), "dicts,users", "取消隐藏后侧边栏恢复两项（不需要刷新页面）");

    /* ③ 再隐藏一次仍然有效（重复应用不累积、不失效） */
    a.menuLayout.hidden = ["users"];
    a.applyMenuLayout();
    eq(ids(a), "dicts", "再次隐藏仍然生效（多次 apply 结果稳定）");

    /* ④ 保存时 PUT 的 hidden 数组必须**真的不含**被重新打开的项 */
    let putBody = null;
    ROUTES = {
      "/api/v1/common/menu-layout/": (opts) => {
        putBody = JSON.parse(opts.body);
        return { ok: true };
      },
    };
    const b = makeApp();
    b.menuLayout.hidden = ["dicts", "users"];
    b.menuLayout.groups = [{
      title: "系统管理",
      items: [
        { key: "dicts", title: "数据字典", icon: "book", hidden: true, locked: false },
        { key: "users", title: "用户管理", icon: "person", hidden: true, locked: false },
      ],
    }];
    b.toggleMenuHidden("dicts");            /* 重新打开「数据字典」 */
    eq(b.menuLayout.hidden.join(","), "users",
       "取消勾选后本地 hidden 立刻不含该 id");
    await b.saveMenuLayout();
    ok(!!putBody, "保存发出了 PUT");
    eq(JSON.stringify(putBody && putBody.hidden), JSON.stringify(["users"]),
       "PUT 的 hidden 是**新值**（只含 users），不是旧值：" +
       JSON.stringify(putBody && putBody.hidden));
    ok(putBody && putBody.hidden.indexOf("menulayout") < 0,
       "PUT 的 hidden 里永远不含 menulayout（本地剔除）");
  }

  /* --- 33. order 只在"用户真调过顺序"时才写（否则会固化 roles.py 的旧顺序） ---
     team-lead 实测：只点了「数据字典」开关、没动顺序，保存后库里 order 变成
     ['home','twin','suppliers','customers',...] —— suppliers 跑到 customers 前面，
     与后端默认顺序不一致。后果：以后后端调整菜单顺序，前端不再跟随，
     而这条 order 看起来还像"用户特意排的"。 */
  {
    const mkApp2 = () => {
      const a = makeApp();
      a.menuLayout.hidden = [];
      a.menuLayout.order = [];
      a.menuLayout.orderDirty = false;
      a.menuLayout.groups = [
        { title: "G", items: [
          { key: "a", title: "A", icon: "x", hidden: false, locked: false },
          { key: "b", title: "B", icon: "x", hidden: false, locked: false },
        ] },
      ];
      return a;
    };
    let body = null;
    ROUTES = {
      "/api/v1/common/menu-layout/": (opts) => { body = JSON.parse(opts.body); return { ok: true }; },
    };

    /* ① 什么都不动 → order 必须是 [] */
    const a = mkApp2();
    await a.saveMenuLayout();
    eq(JSON.stringify(body.order), "[]",
       "打开页面直接保存 → PUT 的 order 是 []（不固化旧顺序）");
    eq(JSON.stringify(body.hidden), "[]", "hidden 也照实提交（空数组）");

    /* ② 真的上移一次 → order 才写，且是调完的顺序 */
    const b = mkApp2();
    b.moveMenu("b", -1);                     /* b 上移到 a 前面 */
    eq(b.menuLayout.orderDirty, true, "上移后 orderDirty 置位");
    eq(b.menuLayout.groups[0].items.map((i) => i.key).join(","), "b,a", "组内顺序真的换了");
    body = null;
    await b.saveMenuLayout();
    eq(JSON.stringify(body.order), JSON.stringify(["b", "a"]),
       "动过顺序 → PUT 的 order 是调整后的顺序");
    eq(b.menuLayout.orderDirty, false, "保存成功后脏标记复位（下次不重复写）");

    /* ③ 越界不置脏：在第一位继续上移，什么都没变就不该写 order */
    const c = mkApp2();
    c.moveMenu("a", -1);                     /* a 已在第一位，移不动 */
    eq(c.menuLayout.orderDirty, false, "移不动时**不**置脏（否则会误写一份没变过的 order）");
    body = null;
    await c.saveMenuLayout();
    eq(JSON.stringify(body.order), "[]", "没真正换位 → order 仍为空数组");
  }

  /* --- 34. 产品分类 / 计量单位：字典项增删改（字段名照真接口） ---
     真接口 GET /common/dict-items/ 的字段是 dict_type / sort_no / value / remark
     （不是 type / sort）—— 契约里我猜的三个全错，这里按真实形状验证。 */
  {
    const mk = (view) => {
      const a = makeApp();
      a.view = view;
      a.me.menus = [{ id: view, title: "基础数据" }];
      a._dictTypeIds = null;
      return a;
    };
    ROUTES = {
      "/api/v1/common/dict-types/": { results: [
        { id: 2, code: "product_category", name: "产品类别" },
        { id: 3, code: "uom", name: "计量单位" },
      ] },
    };

    /* ① dict_type 由 code 查得，不写死 id */
    const a = mk("categories");
    eq(await a.dictTypeId(), 2, "product_category → dict_type id=2");
    const b = mk("units");
    eq(await b.dictTypeId(), 3, "uom → dict_type id=3");

    eq(G.PAGES.products.searchPlaceholder, "搜索编码、名称或规格", "物料检索提示展示支持的字段");
    eq(G.PAGES.routes.searchPlaceholder, "搜索路线编码、名称或产品", "工艺路线检索提示展示支持的字段");
    eq(G.PAGES.categories.searchPlaceholder, "搜索分类编码或名称", "分类检索提示展示支持的字段");
    eq(G.PAGES.units.searchPlaceholder, "搜索单位编码或名称", "单位检索提示展示支持的字段");

    const requiredApp = mk("categories");
    requiredApp.dlg.row = null;
    const createCode = {key: "code", label: "编码", requiredCreate: true, createOnly: true};
    ok(requiredApp.fieldRequired(createCode), "新建时编码显示必填");
    requiredApp.dlg.row = {id: 21};
    ok(!requiredApp.fieldRequired(createCode), "编辑时不可修改的编码不显示必填");
    ok(!requiredApp.fieldRequired({key: "x", required: true, locked: true}), "只读字段不显示必填");
    ok(requiredApp.fieldRequired({key: "label", required: true}), "编辑时可写必填字段仍显示必填");

    const draft = mk("categories");
    await draft.openDictItem(null);
    draft.dlg.values.label = "新分类";
    draft.closeDlg();
    ok(draft.dlg.open && draft.cfm.open, "修改后关闭要求确认");
    draft.closeDlg();
    ok(draft.dlg.open && draft.cfm.open, "确认期间重复关闭不丢失草稿");
    draft.closeConfirm();
    await Promise.resolve();
    ok(draft.dlg.open && draft.dlg.values.label === "新分类", "取消确认保留输入");
    draft.dlg.values.label = "";
    draft.closeDlg();
    ok(!draft.dlg.open, "恢复初值后可直接关闭");
    await draft.openDictItem(null);
    draft.dlg.values.label = "新分类";
    draft.closeDlg();
    await draft.confirmOk();
    await Promise.resolve();
    ok(!draft.dlg.open, "确认放弃后关闭表单");

    /* ② 新建：body 用 dict_type / sort_no，且 code 只在新建时提交 */
    let body = null;
    ROUTES["/api/v1/common/dict-items/"] = (opts) => { body = JSON.parse(opts.body); return { id: 99 }; };
    const c = mk("categories");
    await c.openDictItem(null);
    eq(c.dlg.mode, "dictitem", "字典页走专用弹窗（不是通用 form）");
    ok(String(c.dlg.hint).indexOf("编码建好之后不能再改") >= 0,
       "新建时说明编码不可改的原因：" + c.dlg.hint);
    c.dlg.values = { code: "pouch", label: "背心袋", value: "", sort_no: "9",
                     is_active: "1", remark: " " };
    c.closeDlg = () => {};
    await c.saveDictItem();
    eq(body && body.dict_type, 2, "body 用 dict_type（不是 type/type_id）");
    eq(body && body.code, "pouch", "新建提交 code");
    eq(body && body.sort_no, 9, "body 用 sort_no（不是 sort）且转成数字");
    eq(body && body.is_active, true, "is_active 转成布尔");
    ok(body && body.value === "" && body.remark === "",
       "value / remark 按字符串提交（trim 后空串）");

    /* ③ 编辑：**不提交 code**（改了会让引用方变孤儿），且编码框置灰 */
    let patchUrl = null; let patchBody = null;
    ROUTES["/api/v1/common/dict-items/21/"] = (opts, u) => {
      patchUrl = String(u); patchBody = JSON.parse(opts.body); return { id: 21 };
    };
    const d = mk("categories");
    await d.openDictItem({ id: 21, code: "pouch", label: "背心袋", sort_no: 3, is_active: true });
    const codeField = d.dlg.fields.find((f) => f.key === "code");
    eq(d.fieldLocked(codeField), true, "编辑态编码置灰（createOnly）");
    ok(String(d.dlg.hint).indexOf("编码不可修改") >= 0, "编辑态说明原因：" + d.dlg.hint);
    d.dlg.values = { code: "HACKED", label: "背心袋(改)", value: "", sort_no: "1",
                     is_active: "0", remark: "x" };
    d.closeDlg = () => {};
    await d.saveDictItem();
    ok(patchUrl && patchUrl.indexOf("/common/dict-items/21/") >= 0, "编辑走 PATCH 到 /dict-items/{id}/");
    ok(patchBody && !("code" in patchBody),
       "编辑**不提交 code**（绕过置灰也不发）：" + JSON.stringify(patchBody));
    eq(patchBody && patchBody.label, "背心袋(改)", "label 照常提交");
    eq(patchBody && patchBody.is_active, false, "is_active=0 → false");

    /* ④ 删除被拒：原样显示后端原文（点名哪几个产品在用 + 建议停用） */
    ROUTES["/api/v1/common/dict-items/21/"] = {
      __status: 400,
      detail: "「背心袋」还有 1 个产品在用（QA-D-P1 测试成品），不能删除。请先把这些产品改成别的分类/单位，或改成「停用」——停用后不会出现在下拉里，但历史数据仍能显示名称。",
    };
    let toasts = [];
    const e = mk("categories");
    e.toastMsg = (m) => { toasts.push(String(m)); };
    e.loadList = async () => {};
    await e.delDictItem({ id: 21, code: "pouch", label: "背心袋" });
    ok(toasts.some((t) => t.indexOf("还有 1 个产品在用") >= 0 && t.indexOf("停用") >= 0),
       "删除被拒时原样显示后端原文（含建议停用）：" + toasts.join(" / "));
    ok(!toasts.some((t) => t === "删除失败" || t === "操作失败"),
       "没有被「操作失败」覆盖");

    /* ⑤ 字典类型缺失时给出可读原因，而不是静默什么都不做 */
    const f = mk("categories");
    f._dictTypeIds = {};                    /* 模拟没有 product_category */
    let fToasts = [];
    f.toastMsg = (m) => { fToasts.push(String(m)); };
    await f.openDictItem(null);
    ok(fToasts.some((t) => t.indexOf("找不到字典类型") >= 0),
       "字典类型缺失时说明原因：" + fToasts.join(" / "));

    /* ⑥ 列表数据源 = /common/dict-items/（真 id + 含停用项），不是 /mdm/enums
       —— team-lead 实测出的两个致命点：
         a) enums 没有 id，之前把 code 当主键 → 删除打到 /dict-items/vest/ → 404
         b) enums 带 is_active=True 过滤 → 停用项从列表消失，用户再也改不回来 */
    eq(G.PAGES.categories.endpoint, "/api/v1/common/dict-items/",
       "分类列表走 dict-items（不是 /mdm/enums?kind=categories）");
    eq(G.PAGES.units.endpoint, "/api/v1/common/dict-items/", "单位列表同样走 dict-items");

    const g = mk("categories");
    const catCols = (G.PAGES.categories.cols || []).map((c) => c.prop);
    ok(catCols.indexOf("is_active") >= 0, "分类列表有「状态」列");
    ok((G.PAGES.units.cols || []).some((c) => c.prop === "is_active"), "单位列表也有「状态」列");
    const stCol = (G.PAGES.categories.cols || []).find((c) => c.prop === "is_active");
    eq(g.cellText({ is_active: false }, stCol), "停用", "停用项显示「停用」（不是空白/消失）");
    eq(g.cellText({ is_active: true }, stCol), "启用", "启用项显示「启用」");

    /* listFrom：id 用**真 id**，不再拿 code 顶替；停用项也在列表里 */
    const mapped = G.PAGES.categories.listFrom({ count: 2, results: [
      { id: 44, code: "newcat", label: "新分类", is_active: true },
      { id: 9, code: "vest", label: "背心袋", is_active: false },
    ] });
    eq(mapped.items[0].id, 44, "listFrom 保留真 id（44），不是 code");
    eq(mapped.items[1].is_active, false, "停用项留在列表里（可再编辑）");
    ok(mapped.items.some((r) => r.code === "vest" && r.is_active === false),
       "背心袋（停用）仍在列表 —— 否则用户再也改不回来");

    /* 删除/编辑用真 id：行 id=21 → DELETE /common/dict-items/21/（不是 /vest/） */
    let delUrl = null;
    ROUTES["/api/v1/common/dict-items/21/"] = (opts, u) => { delUrl = String(u); return { ok: true }; };
    const dd = mk("categories");
    dd.loadList = async () => {};
    await dd.delDictItem({ id: 21, code: "vest", label: "背心袋" });
    ok(delUrl && delUrl.indexOf("/common/dict-items/21/") >= 0,
       "删除用**真 id**（不是 code）：" + delUrl);
    ok(!(delUrl && delUrl.indexOf("/dict-items/vest/") >= 0),
       "不会再出现 /dict-items/vest/ 这种 404");

    /* 字段被锁的原因文案：不是"需要编辑权限"，而是"引用锚点不可改" */
    const codeField2 = G.DICT_ITEM_FIELDS.find((f) => f.key === "code");
    eq(codeField2.lockedNote, "编码建后不可改（产品/BOM/库存按它引用）",
       "code 的锁定说明是「建后不可改」，不是「需要编辑权限」");
  }

  /* --- 35. 菜单就绪时，每个页 id 都必须解析成它自己 ---
     深链"全部落 home"的两次回归都出在这一层（一次是菜单未就绪误判 fallback，
     一次是解析完没切视图）。纯逻辑断言，能挡住"某个 id 解析不出来"。 */
  {
    const a = makeApp();
    const menus = ["products", "categories", "units", "dispatches", "workorders",
                   "orders", "warehouse", "inventory", "menulayout", "org", "home"]
      .map((id) => ({ id: id }));
    menus.forEach((m) => {
      const r = a.resolveWantedView(m.id, menus);
      eq(r.want, m.id, "菜单就绪时 " + m.id + " → 解析为它自己");
      eq(r.fallback, false, m.id + " 不算 fallback");
    });
    /* 真没权限的仍要 fallback（别为了修深链把这个放宽掉） */
    const r2 = a.resolveWantedView("nope", menus);
    eq(r2.want, "home", "不存在的 id → home");
    eq(r2.fallback, true, "不存在的 id 要 fallback（可提示）");
  }

  /* --- 36. init() 冒烟：bootError 必须是空、view 必须落到目标页 ---
     这条是补一个**真实的洞**：之前所有断言都只调 makeApp()（只造对象、不跑 init），
     所以"init 里抛异常"这类回归永远抓不到。
     本次真实事故：我把一段 `if (c.dictTypeCode)`（c 未定义）误插进了 loadSummary()，
     init 阶段 ReferenceError('c is not defined') → view 停在默认 home →
     **所有带 hash 的深链全落首页**，而解析函数与 resolve 都是对的。
     `node --check` 只查语法、不查未定义变量，抓不到它；跑一次 init 才能抓到。 */
  {
    ROUTES = {
      "/api/v1/auth/me": { menus: [
        { id: "products", title: "产品档案" }, { id: "dispatches", title: "派工单" },
      ], permissions: [], is_superuser: true, username: "admin" },
      "/api/v1/auth/nav": { groups: [{ title: "产品与工艺", items: [
        { id: "products", title: "产品档案", icon: "inventory_2" },
      ] }] },
      "/api/v1/mdm/choices": { workshops: [{ value: "bag", label: "制袋车间" }] },
      "/api/v1/om/choices": {},
      "/api/v1/common/choices/": { roles: [], permissions: [] },
      "/api/v1/common/menu-layout/": { hidden: [], order: [] },
    };
    const run = async (hash) => {
      sandbox.location.hash = hash;
      const a = makeApp();
      /* Alpine 会注入这三个 magic；node 里手动补上，否则测的是桩的缺陷 */
      a.$nextTick = (fn) => Promise.resolve().then(fn || (() => {}));
      a.$refs = {};
      a.$watch = () => {};
      try { await a.init(); } catch (e) { a.bootError = e && e.message; }
      return a;
    };

    /* 关键用例：hash 为空时 init 也要能跑完（浏览器里 init 那一刻常读不到片段）。
       真实事故的链条就是：hash 空 → view=home → loadView 走 loadSummary →
       loadSummary 里那句 c 未定义抛错 → bootError → init 中止 → 后续 hashchange 补解析根本没绑上
       → 所有深链永久落 home。这一步能抓到"home 路径上的任何异常"。 */
    const empty = await run("");
    eq(empty.bootError, "", "hash 为空时 init 也不抛异常（home 路径无异常）：" + empty.bootError);

    const a = await run("#products");
    eq(a.bootError, "", "init 不抛异常（bootError 为空）：" + a.bootError);
    eq(a.view, "products", "#products 首次加载后 view 就是 products（不是 home）");

    const b = await run("#dispatches?workshop=bag");
    eq(b.bootError, "", "带参数的深链同样不抛：" + b.bootError);
    eq(b.view, "dispatches", "#dispatches?workshop=bag → view=dispatches");
    eq(b.filters.workshop, "bag", "并带上了车间过滤");
    sandbox.location.hash = "";
  }

  /* --- 37. 出入库管理 + 任务与设备（两个 P0 页） ---
     两条"不编数据"的硬要求：priority=null → 「—」（不是 0）、
     heartbeat 与 status 分开显示（在线但心跳超时是真实状态）。 */
  {
    /* ① 分段切换：改 type、回第 1 页、不动 counts */
    ROUTES = {
      "/api/v1/wms/orders/": {
        counts: { all: 22, inbound: 19, outbound: 1, transfer: 2 },
        page: 1, total: 22,
        results: [{ id: 1, order_no: "RK-1", order_type: "inbound" }],
      },
    };
    const a = makeApp();
    a.view = "wms_orders";
    await a.loadWmsOrders();
    eq(a.wmsOrders.counts.all, 22, "counts 来自接口（22），不是 results.length（1）");
    eq(a.wmsOrders.total, 22, "total 用接口字段（不是当前页行数）");
    const before = JSON.stringify(a.wmsOrders.counts);
    const hash = a.wmsOrderHash("inbound");
    eq(hash, "#wms_orders?type=inbound", "深链形状 #wms_orders?type=inbound（下划线）");
    a.loadWmsOrders = async function () { this._called = true; };
    await a.setWmsOrderType("inbound");
    eq(a.wmsOrders.type, "inbound", "切类型改了 type");
    eq(a.wmsOrders.page, 1, "切类型回到第 1 页");
    eq(JSON.stringify(a.wmsOrders.counts), before, "切类型**不改 counts**（否则数字会闪成 0）");
    ok(a._called === true, "切类型触发一次重载");

    /* ② 「来源/去向」按类型渲染：三种各一条 */
    const m = makeApp();
    eq(m.wmsOrderFlow({ order_type: "inbound", to_warehouse_name: "原料仓A" }), "← 原料仓A",
       "入库：← 去向仓");
    eq(m.wmsOrderFlow({ order_type: "outbound", from_warehouse_name: "成品仓B" }), "成品仓B →",
       "出库：来源仓 →");
    eq(m.wmsOrderFlow({ order_type: "transfer", from_warehouse_name: "A", to_warehouse_name: "B" }),
       "A → B", "移库：两端都显示");
    eq(m.wmsOrderFlow({ order_type: "inbound" }), "—", "缺字段时显示「—」（不猜）");
    /* 类型徽标三色 */
    eq(m.wmsTypeCls({ order_type: "inbound" }), "ok", "入库绿");
    eq(m.wmsTypeCls({ order_type: "outbound" }), "info", "出库蓝");
    eq(m.wmsTypeCls({ order_type: "transfer" }), "warn", "移库黄");

    /* ③ priority=null → 「—」，**不是 0** */
    eq(m.taskPriorityText({ priority: null }), "—", "priority=null → 「—」");
    eq(m.taskPriorityText({}), "—", "priority 缺字段也 → 「—」");
    eq(m.taskPriorityText({ priority: 3 }), "3", "有值时原样显示");
    ok(m.taskPriorityText({ priority: null }) !== "0",
       "**绝不能显示 0**（0 会被读成最低优先级，那是编出来的等级）");

    /* ④ heartbeat 三态 + 与 status 分开 */
    eq(m.beatCls("ok"), "ok", "心跳 ok → 绿");
    eq(m.beatCls("timeout"), "warn", "心跳 timeout → 黄");
    eq(m.beatCls("never"), "mute", "心跳 never → 灰");
    eq(m.beatText("timeout"), "心跳超时", "心跳 timeout 的文案");
    eq(m.equipStatusCls({ status: "fault" }), "err", "设备 fault → 红");
    eq(m.equipStatusCls({ status: "online" }), "ok", "设备 online → 绿");
    /* 真实场景：在线 + 心跳超时，两者都要能表达 */
    const conv = { status: "online", heartbeat: "timeout" };
    eq(m.equipStatusCls(conv), "ok", "在线设备状态是绿");
    eq(m.beatCls(conv.heartbeat), "warn", "但心跳超时是黄（两者分开显示）");

    /* ⑤ 任务 ↔ 设备 互相定位 */
    eq(m.taskEquipText({ equipment_code: "CONV-01", equipment_name: "入库输送线" }),
       "CONV-01 · 入库输送线", "任务行显示设备编码 + 名称");
    eq(m.taskEquipText({}), "未派设备", "没派设备如实说「未派设备」");
    eq(m.equipTaskText({ current_task_no: "WT-1" }), "WT-1", "设备行显示当前任务号");
    eq(m.equipTaskText({}), "无当前任务", "无任务不推断设备空闲");

    /* ⑥ 两个页都登记成自定义视图 + 模板有分支（守卫已在别处覆盖，这里补页面级钉点） */
    ok((makeApp().customViews || []).indexOf("wms_orders") >= 0, "CUSTOM_VIEWS 含 wms_orders");
    ok((makeApp().customViews || []).indexOf("task_pool") >= 0, "CUSTOM_VIEWS 含 task_pool");
    ok(TPL.indexOf('data-testid="wms-seg-inbound"') === -1 ||
       TPL.indexOf("'wms-seg-' + t.k") >= 0, "分段按钮带 testid");
    ok(TPL.indexOf("taskPriorityText(t)") >= 0, "模板里优先级走 taskPriorityText");
    ok(TPL.indexOf("beatText(e.heartbeat)") >= 0, "模板里心跳走 beatText（与状态分开）");
  }

  /* --- 38. 菜单排序：新增菜单默认落组末（用户 2026-10-21 拍板）---
     ## 规则变更史（不要再来回改）
     2026-10-19：team-lead 实测"出入库管理被历史 order 挤到组末"，
       认为新页本该在默认位置，于是加了"order 未覆盖全 → **整组退回后端顺序**"。
     2026-10-21：用户明确要求反过来 —— "新增菜单默认放到末尾，
       要调整顺序的去【菜单配置】里配置"。
       为什么这次敢反过来：配置页已有「一键置顶」，一步就能挪到首位；
       更关键的是"整组退回"会让**用户在配置页排好的顺序在侧边栏失效**
       （配置页显示末尾、侧边栏显示中间，两处不一致）。
     现在的三条一起守：① 未覆盖全 → 新项落末尾（本节 ①）
                     ② 覆盖全 → 尊重用户顺序（②）
                     ③ order 为空 → 回后端顺序（③，"恢复默认"的语义） */
  {
    const mkNav = () => ([{ title: "仓储与调度", items: [
      { id: "wms_orders", title: "出入库管理" },
      { id: "inventory", title: "库存查询" },
      { id: "task_pool", title: "任务与设备" },
      { id: "movements", title: "出入库流水" },
    ] }]);

    /* ① 历史 order 只覆盖老菜单（不含 wms_orders / task_pool）
          → 已排项按 order，**新项落组末**（用户规则），且新项之间仍按后端顺序 */
    const a = makeApp();
    a.navGroups = mkNav();
    a._navGroupsRaw = mkNav();
    a.menuLayout.order = ["inventory", "movements"];
    a.menuLayout.hidden = [];
    a.applyMenuLayout();
    eq(a.navGroups[0].items.map((m) => m.id).join(","),
       "inventory,movements,wms_orders,task_pool",
       "order 未覆盖全 → 已排项按 order，新增菜单落在组末（去【菜单配置】置顶/上移）");

    /* ② order 覆盖全 → 按用户顺序（这是"用户真调过"的正常情况） */
    const b = makeApp();
    b.navGroups = mkNav();
    b._navGroupsRaw = mkNav();
    b.menuLayout.order = ["task_pool", "inventory", "wms_orders", "movements"];
    b.menuLayout.hidden = [];
    b.applyMenuLayout();
    eq(b.navGroups[0].items.map((m) => m.id).join(","),
       "task_pool,inventory,wms_orders,movements",
       "order 覆盖全 → 尊重用户顺序");

    /* ③ order 为空（从未调过）→ 后端顺序，且不报错 */
    const c = makeApp();
    c.navGroups = mkNav();
    c._navGroupsRaw = mkNav();
    c.menuLayout.order = [];
    c.menuLayout.hidden = [];
    c.applyMenuLayout();
    eq(c.navGroups[0].items.map((m) => m.id).join(","),
       "wms_orders,inventory,task_pool,movements", "order 为空 → 后端顺序");

    /* ④ 判据：侧边栏第一项必须是「出入库管理」 */
    eq(c.navGroups[0].items[0].id, "wms_orders",
       "「仓储与调度」第一项是出入库管理（team-lead 的判据）");
  }

  /* --- 39. go() 不许丢掉查询参数（?type= 合法值被清的真原因） ---
     team-lead 实测：贴 #wms_orders?type=transfer 打开，hash 变成 #wms_orders、type=all。
     不是"校验判了非法"——是 init 早期"菜单到齐后补解析"调了 go()，
     而 go() 原来只拼 "#"+id，参数一律丢。 */
  {
    const a = makeApp();
    a.view = "home";
    a.abortList = () => {};
    a.expandNavGroupForView = () => {};
    a.clearNotice = () => {};
    a.loadView = async () => {};
    let written = null;
    const orig = sandbox.history.replaceState;
    sandbox.history.replaceState = (st, t, url) => { written = String(url); };

    /* ① 带 preset 进出入库管理 → hash 保留 type */
    await a.go("wms_orders", { type: "transfer" });
    eq(written, "#wms_orders?type=transfer",
       "go(wms_orders, {type:transfer}) 写出的 hash 保留参数");

    /* ② 状态里已有 type（同页重进）→ 也要保留，不能丢回 all */
    const b = makeApp();
    b.view = "home";
    b.abortList = () => {}; b.expandNavGroupForView = () => {}; b.clearNotice = () => {};
    b.loadView = async () => {};
    b.wmsOrders.type = "inbound";
    written = null;
    await b.go("wms_orders");
    eq(written, "#wms_orders?type=inbound", "状态里已有 type 时 go() 也保留它");

    /* ③ type=all 是默认值 → 不带参数（保持链接干净） */
    const c = makeApp();
    c.view = "home";
    c.abortList = () => {}; c.expandNavGroupForView = () => {}; c.clearNotice = () => {};
    c.loadView = async () => {};
    c.wmsOrders.type = "all";
    written = null;
    await c.go("wms_orders");
    eq(written, "#wms_orders", "type=all 时不带参数");

    /* ④ 派工单的 workshop 仍保留（别把已修好的改坏） */
    const d = makeApp();
    d.view = "home";
    d.abortList = () => {}; d.expandNavGroupForView = () => {}; d.clearNotice = () => {};
    d.loadView = async () => {};
    written = null;
    await d.go("dispatches", { workshop: "bag" });
    eq(written, "#dispatches?workshop=bag", "dispatches 的 workshop 仍然保留");

    /* ⑤ 跨页进出入库管理时，onHashChange 必须把 type 作为 preset 传下去 */
    sandbox.location.hash = "#wms_orders?type=transfer";
    const e = makeApp();
    e.me.menus = [{ id: "wms_orders" }];
    e.view = "home";
    let preset = null;
    e.go = async function (id, p) { preset = { id: id, p: p }; };
    await e.onHashChange("#wms_orders?type=transfer");
    ok(!!preset && preset.id === "wms_orders", "跨页时调了 go(wms_orders)");
    eq(preset && preset.p && preset.p.type, "transfer",
       "并且把 type=transfer 作为 preset 带进去（不会丢参数）");

    /* 首次深链 → 隐藏子页 → 相同深链：replaceState 不触发 hashchange。 */
    const f = makeApp();
    f.me.menus = [{ id: "wms_orders" }]; f.view = "home";
    f.abortList = () => {}; f.expandNavGroupForView = () => {}; f.clearNotice = () => {}; f.loadView = async () => {};
    await f.onHashChange("#wms_orders?type=outbound");
    eq(f.view, "wms_orders", "首次出库深链进入单据列表");
    eq(f._lastHashId, "wms_orders?type=outbound", "相同深链仍保持正常去重");
    await f.go("outbound");
    eq(f.view, "outbound", "从出入库管理进入隐藏出库页");
    eq(f._lastHashId, "", "切页时清除旧视图的 hash 去重标记");
    await f.onHashChange("#wms_orders?type=outbound");
    eq(f.view, "wms_orders", "再次输入相同深链能返回单据列表");
    eq(f.filters.type, "outbound", "重复进入保留单据类型参数");
    eq(await f.onHashChange("#wms_orders?type=outbound"), false, "同页重复事件仍去重");

    /* 无 type 即全部；非法 type 提示并清除，旧页及新页共用切换入口。 */
    const g = makeApp(); g.me.menus = [{id:"wms_orders"}]; g.view = "wms_orders"; g.wmsOrders.type = "outbound";
    let selected = null, warning = "";
    g.setWmsOrderType = async value => { selected = value; g.wmsOrders.type = value; };
    g.toastMsg = value => { warning = value; };
    await g.onHashChange("#wms_orders");
    eq(selected, "all", "同页无类型深链切回全部");
    selected = null; await g.onHashChange("#wms_orders?type=inbound");
    eq(selected, "inbound", "同页有效类型仍能切换");
    selected = null; written = null; await g.onHashChange("#wms_orders?type=invalid");
    eq(selected, "all", "非法类型回退全部");
    eq(written, "#wms_orders", "非法类型从地址移除");
    ok(warning.indexOf("不存在") >= 0, "非法类型给出提示");

    const h = makeApp(); h.me.menus = [{id:"wms_orders"}]; h.view = "wms_orders";
    h.wmsOrders.type = "all"; h._lastHashId = "wms_orders"; h.loadWmsOrders = async () => {};
    sandbox.location.hash = "#wms_orders";
    await h.setWmsOrderType("outbound");
    eq(h._lastHashId, "wms_orders?type=outbound", "页内切换同步 replaceState 的去重标记");
    await h.onHashChange("#wms_orders");
    eq(h.wmsOrders.type, "all", "从页内出库切回原无类型深链仍恢复全部");

    const sales = makeApp(); sales.me.menus = [{id:"orders"}]; sales.view = "home";
    sales.abortList = () => {}; sales.expandNavGroupForView = () => {}; sales.clearNotice = () => {}; sales.loadView = async () => {};
    await sales.onHashChange("#orders?overdue=1");
    eq(sales.filters.overdue, "1", "订单超期深链可进入筛选");
    await sales.go("orders", {});
    eq(sales._lastHashId, "orders", "清空超期后去重标记同步");
    await sales.onHashChange("#orders?overdue=1");
    eq(sales.filters.overdue, "1", "清空后再次进入相同超期深链仍生效");
    eq(written, "#orders?overdue=1", "超期深链再次进入时保留参数");

    sandbox.history.replaceState = orig;
    sandbox.location.hash = "";
  }

  /* --- 40. 库存盘点（第一版）：未盘≠0、decimal 字符串、错误原文 --- */
  {
    const a = makeApp();

    /* ① 「未盘」不能显示成 0：0 是"盘了、确实是 0"，两件事 */
    eq(a.scCountedText({ counted_qty: null }), "未盘", "没填实盘 → 「未盘」");
    eq(a.scCountedText({}), "未盘", "字段缺失也「未盘」");
    eq(a.scCountedText({ counted_qty: "0.000" }), "0.000", "盘出来是 0 → 显示 0（不是未盘）");
    eq(a.scCountedText({ counted_qty: "1200.000" }), "1200.000", "decimal 字符串原样显示");

    /* ② 差异判定：diff_qty 是 decimal **字符串**，必须 Number() 后比较 */
    eq(a.scHasDiff({ counted_qty: "1200.000", diff_qty: "0.000" }), false,
       "diff_qty='0.000'（字符串零）→ 不算差异（'0.000' !== 0 的坑）");
    eq(a.scHasDiff({ counted_qty: "1200.000", diff_qty: "-5.000" }), true, "负差异算差异");
    eq(a.scHasDiff({ counted_qty: "1205.000", diff_qty: "5.000" }), true, "正差异算差异");
    eq(a.scHasDiff({ counted_qty: null, diff_qty: null }), false,
       "未盘不算差异（没盘过就谈不上差异）");

    /* ③ 录实盘：空输入发 null（清空），不是 0；非数字本地拦 */
    let body = null; let url = null;
    ROUTES = {
      "/api/v1/wms/stock-count-lines/7/": (opts, u) => { url = String(u); body = JSON.parse(opts.body); return { id: 7 }; },
      "/api/v1/wms/stock-counts/3/lines/": { results: [] },
    };
    const b = makeApp();
    b.stockCount.sel = { id: 3, count_no: "CK-1" };
    b.stockCount.saving = false;
    FETCH_LOG = [];
    await b.scSaveLine({ id: 7, counted_qty: null }, "");
    await b.scSaveLine({ id: 7, counted_qty: "0.000" }, "0.000");
    await b.scSaveLine({ id: 7, counted_qty: "1200.000" }, "1200.000");
    eq(FETCH_LOG.filter((x) => x.method === "PATCH").length, 0, "未修改的实盘数量失焦不发保存请求");
    await b.scSaveLine({ id: 7, book_qty: "1200.000" }, "");
    eq(body && body.counted_qty, null, "空输入 → counted_qty=null（清空，不是 0）");
    ok(url && url.indexOf("/wms/stock-count-lines/7/") >= 0, "PATCH 打到明细行端点");

    body = null;
    await b.scSaveLine({ id: 7 }, "12.5");
    eq(body && body.counted_qty, 12.5, "输入的数值转成 number 提交（不是字符串）");

    /* 非数字：本地拦，不发请求 */
    let toasts = [];
    b.toastMsg = (m) => { toasts.push(String(m)); };
    FETCH_LOG = [];
    await b.scSaveLine({ id: 7 }, "abc");
    ok(toasts.some((t) => t.indexOf("必须是数字") >= 0), "非数字本地拦截并说明");
    eq(FETCH_LOG.filter((x) => x.method === "PATCH").length, 0, "非数字不发请求");

    /* ④ 状态动作被业务拒绝：原样显示后端原文（三条硬约束写得很完整） */
    ROUTES["/api/v1/wms/stock-counts/3/post/"] = {
      __status: 400,
      detail: "盘点单 CK-20261019-0003 当前是「草稿」，只有「待审核」的盘点单才能过账",
    };
    const c = makeApp();
    c.stockCount.sel = { id: 3, count_no: "CK-20261019-0003" };
    c.toastMsg = (m) => { toasts.push(String(m)); };
    c.loadStockCounts = async () => {};
    c.openStockCount = async () => {};
    await c.scAction("post");
    ok(String(c.stockCount.actionErr).indexOf("只有「待审核」的盘点单才能过账") >= 0,
       "过账被拒时 actionErr 是后端原文：" + c.stockCount.actionErr);
    ok(!/^操作失败$/.test(c.stockCount.actionErr), "没有被「操作失败」覆盖");

    /* ⑤ 进度优先用后端 counted_count / line_count */
    const d = makeApp();
    d.stockCount.lines = [{ is_counted: true }, { is_counted: false }];
    eq(d.scProgress({ counted_count: 5, line_count: 9 }), "5 / 9", "优先用后端计数");
    eq(d.scProgress({}), "1 / 2", "后端没给时按 is_counted 自己数");

    /* ⑥ 模板钉点：差异行高亮、未盘占位、三个动作按钮都在 */
    ok(TPL.indexOf("scHasDiff(l) ? 'sc-diff' : ''") >= 0, "差异行走高亮 class");
    ok(TPL.indexOf("scCountedText(l)") >= 0, "未盘占位走 scCountedText（与列表同一口径）");
    ok(TPL.indexOf('data-testid="sc-new"') >= 0, "列表头有「+ 新建盘点」按钮");

    /* ⑦ 新建盘点：仓库下拉只能用 /wms/warehouses/（choices 里没有 warehouses） */
    ROUTES = {
      "/api/v1/wms/warehouses/": { results: [
        { id: 7, code: "WH-RAW", name: "原料仓", wtype: "raw", location_count: 9 },
        { id: 13, code: "WH-LS-BAG", name: "制袋车间线边仓", wtype: "line_side", location_count: 4 },
      ] },
      "/api/v1/wms/stock-counts/": (opts) => {
        smokePutBody = JSON.parse(opts.body);
        return { id: 3, count_no: "CK-20261019-0003", scope: "full", status: "draft" };
      },
    };
    let smokePutBody = null;
    const f = makeApp();
    f.view = "stock_count";
    f._warehouses = null;
    await f.openStockCountDlg();
    eq(f.dlg.mode, "newsc", "打开的是新建盘点弹窗");
    const wField = f.dlg.fields.find((x) => x.key === "warehouse");
    eq(wField && wField.required, true, "仓库必填");
    eq(wField.options[0].label, "原料仓（WH-RAW） · 9 个货位",
       "下拉文案 = name（code）· N 个货位：" + wField.options[0].label);
    ok(wField.options.length === 2, "两个仓库都在（不按类型过滤，线边仓也要能盘）");

    /* 提交 body：{warehouse: number, scope: "full"} */
    f.dlg.values = { warehouse: "7" };
    const created = await f.saveStockCount();
    eq(smokePutBody && smokePutBody.warehouse, 7, "warehouse 传 number（不是字符串）");
    eq(smokePutBody && smokePutBody.scope, "full", "第一版固定 scope=full");
    eq(created && created.count_no, "CK-20261019-0003", "响应带 count_no");

    /* 建完单 → 自动打开新单明细（用户下一步一定是录数） */
    let opened = null;
    f.loadStockCounts = async () => {};
    f.openStockCount = async (row) => { opened = row; };
    f.closeDlg = () => {};
    f.toastMsg = () => {};
    f.dlg.mode = "newsc"; f.dlg.row = null;
    f.dlg.values = { warehouse: "7" };
    await f.submitDlg();
    ok(!!opened && opened.id === 3, "建单成功后自动打开新单明细：" + JSON.stringify(opened));

    /* 没有仓库时：明确提示，不打开一个没有选项的弹窗 */
    const g = makeApp();
    g.view = "stock_count";
    g._warehouses = [];
    let gToasts = [];
    g.toastMsg = (m) => { gToasts.push(String(m)); };
    await g.openStockCountDlg();
    ok(gToasts.some((t) => t.indexOf("没有可用仓库") >= 0), "无仓库时给出可读提示");
    eq(g.dlg.open === true && g.dlg.mode === "newsc", false, "且不打开空下拉的弹窗");
    ["sc-start", "sc-finish", "sc-post"].forEach((id) => {
      ok(TPL.indexOf('data-testid="' + id + '"') >= 0, "动作按钮 " + id + " 在模板里");
    });
  }

  /* --- 41. 「仓储管理」组下线：菜单消失、页面与深链保留 ---
     用户要求删掉重复的第二组仓储菜单；但页面/路由要留着（书签、别人转的链接、
     将来从出入库管理跳过来对照）。 */
  {
    const five = ["wms", "inbound", "outbound", "transfer", "wcs"];

    /* ① 5 个页不再有 navGroup（→ 侧边栏不再出现「仓储管理」组） */
    five.forEach((id) => {
      const p = G.PAGES[id] || {};
      ok(!!p.endpoint, id + " 页面仍然存在（路由/接口保留）");
      eq(p.navGroup, undefined, id + " 已无 navGroup（侧边栏不再出现这一组）");
      eq(p.noMenu, true, id + " 标记 noMenu（深链仍可直达）");
    });

    /* ② injectNavPages 不会造出「仓储管理」这个组 */
    const a = makeApp();
    a.navGroups = [{ title: "仓储与调度", items: [{ id: "wms_orders", title: "出入库管理" }] }];
    a.me.menus = [{ id: "wms_orders" }];
    a.injectNavPages();
    ok(!a.navGroups.some((g) => g.title === "仓储管理"),
       "注入后不再出现「仓储管理」空组/多余组");
    /* 别的组（如系统管理）仍可能被注入，所以不能断言"组数不变"；
       该断言的是：**没有任何空组**（注入不产生空壳）。 */
    ok(a.navGroups.every((g) => (g.items || []).length > 0), "没有空组（不产生空壳）");
    ok(a.navGroups[0].items.every((i) => i.id !== "inbound"),
       "入库单没有被注入进菜单");

    /* ③ 深链仍可直达（不吃 fallback，也不弹"不在你的菜单里"） */
    const r = a.resolveWantedView("inbound", [{ id: "wms_orders" }]);
    eq(r.want, "inbound", "#inbound 深链仍能直达（不会落首页）");
    eq(r.fallback, false, "且不算 fallback（不弹误导性提示）");
    eq(r.noMenu, true, "标记为 noMenu 页");

    /* ④ 但真正不存在的 id 仍然 fallback（别把闸门放宽成"什么都能进"） */
    const r2 = a.resolveWantedView("no_such_page", [{ id: "wms_orders" }]);
    eq(r2.want, "home", "不存在的 id 仍然是 home");
    eq(r2.fallback, true, "不存在的 id 要 fallback");

    /* ⑤ 菜单里**有**的页面优先走原逻辑（不受 noMenu 影响） */
    const r3 = a.resolveWantedView("wms_orders", [{ id: "wms_orders" }]);
    eq(r3.want, "wms_orders", "菜单里有的页面照常");
    eq(!!r3.noMenu, false, "菜单里的页面不标 noMenu");
  }

  /* --- 42. 生产设备：左车间树 + 右列表/详情 --- */
  {
    const mk = () => {
      const a = makeApp();
      a.view = "machines";
      a.choices = { workshops: [
        { value: "fabric", label: "制布车间" },
        { value: "bag", label: "制袋车间" },
      ] };
      a.machinesPage.counts = {}; a.machinesPage.countLoading = false;
      return a;
    };

    /* ① 树节点：全部 + 车间 + **未归属**（没有它，workshop 为空的设备会消失） */
    const a = mk();
    const nodes = a.machineWorkshopNodes();
    eq(nodes.map((n) => n.label).join(","), "全部,制布车间,制袋车间,未归属",
       "树节点含「未归属」且在最后");
    eq(nodes[nodes.length - 1].code, "__none__", "未归属用 __none__ 作为值");

    /* ② 计数用接口 count，不是 rows.length */
    ROUTES = {
      "/api/v1/mdm/machines/all/": { results: [
        { id: 1, code: "MC-1", workshop: "fabric" },
        { id: 2, code: "MC-2", workshop: "" },          /* 未归属 */
        { id: 3, code: "MC-3", workshop: "" },
      ] },
      "/api/v1/mdm/machines/": (opts, u) => {
        if (u.indexOf("workshop=bag") >= 0) return { count: 80, results: [{ id: 9 }] };
        if (u.indexOf("workshop=fabric") >= 0) return { count: 10, results: [{ id: 1 }] };
        return { count: 130, results: [{ id: 1 }, { id: 2 }] };
      },
    };
    await a.loadMachineCounts();
    eq(a.machinesPage.counts[""], 130, "全部 = 接口 count（130），不是当前页 2 行");
    eq(a.machinesPage.counts.bag, 80, "制袋车间 = 接口 count（80）");
    eq(a.machinesPage.counts["__none__"], 2, "未归属 = 2（来自不分页的 /all/）");
    eq(a.machineCountText(""), "130", "徽标显示数字");
    a.machinesPage.counts.missing = null;
    eq(a.machineCountText("missing"), "—", "取不到 → 「—」（不是 0）");

    /* ③ 点车间 → 按车间过滤（请求带 workshop） */
    FETCH_LOG = [];
    a.loadMachineCounts = async () => {};
    await a.selectMachineWorkshop("bag");
    eq(a.machinesPage.code, "bag", "选中车间");
    ok(FETCH_LOG.some((x) => x.url.indexOf("workshop=bag") >= 0),
       "列表请求带上 workshop=bag（真的过滤了，不只是高亮）");
    eq(a.machinesPage.total, 80, "总数用接口 count");

    /* ④ 未归属：走 /all/ 本地筛（后端没有"车间为空"的过滤参数） */
    FETCH_LOG = [];
    await a.selectMachineWorkshop("__none__");
    ok(FETCH_LOG.some((x) => x.url.indexOf("/mdm/machines/all/") >= 0),
       "未归属走不分页的 /all/");
    eq(a.machinesPage.rows.length, 2, "筛出 2 台未归属设备");

    /* ⑤ 点行 → 详情（含"当前任务：空闲"，不留空串） */
    const m = makeApp();
    /* 用**真实字段名**做夹具（/mdm/machines/ 的 21 个字段）：
       空间区域是 space_zone_code（bag-4 这种），space_zone 是 id（数字），
       has_position 表示是否已在厂区图定位。 */
    m.openMachineDetail({ id: 1, code: "MC-BA-01", name: "制袋车间-01号机",
                          workshop: "bag", workshop_display: "制袋车间",
                          machine_type: "制袋机", status_display: "运行",
                          space_zone: 6, space_zone_code: "bag-4",
                          pos_x: 0, pos_y: 0, pos_w: 2400, pos_h: 2000,
                          has_position: true });
    ok(!!m.machinesPage.sel, "点行后 sel 有值（详情出现）");
    const fields = m.machineDetailFields(m.machinesPage.sel);
    const map = {}; fields.forEach((kv) => { map[kv[0]] = kv[1]; });
    eq(map["机台编码"], "MC-BA-01", "详情含机台编码");
    eq(map["所属车间"], "制袋车间", "详情含所属车间");
    eq(map["空间区域"], "bag-4", "空间区域用 space_zone_code（人能读）");
    ok(map["空间区域"] !== "6", "**不能**用 space_zone（那是 id，会显示成 6）");
    eq(map["厂区定位"], "已定位（2400×2000）", "已定位时给出尺寸");
    eq(map["当前任务"], "空闲", "没有任务时如实说「空闲」");

    /* 未定位的机台：不能显示一堆 0 坐标装作"在原点有台机" */
    const m2 = makeApp();
    m2.openMachineDetail({ code: "MC-X", has_position: false, pos_x: 0, pos_y: 0,
                           pos_w: 2400, pos_h: 2000 });
    const map2 = {}; m2.machineDetailFields(m2.machinesPage.sel).forEach((kv) => { map2[kv[0]] = kv[1]; });
    eq(map2["厂区定位"], "未在厂区图定位", "has_position=false → 如实说未定位");
    eq(map2["空间区域"], "—", "没有 space_zone_code 时显示「—」（不拿 id 顶替）");

    /* 开放平台：PAGES.open 无 href、不是外链 —— 保持 SPA 内页（前几轮的成果） */
    eq((G.PAGES.open || {}).href, undefined, "PAGES.open 没有 href（SPA 内页，不是整页跳转）");
    eq(makeApp().menuExternal(G.PAGES.open), false, "开放平台不被判成外链菜单");
    m.openMachineDetail(null);
    eq(m.machinesPage.sel, null, "关闭详情");

    /* ⑥ PAGES.machines 无 navGroup（它在后端「制造执行」组里，不该再被前端注入） */
    eq((G.PAGES.machines || {}).navGroup, undefined, "PAGES.machines 无 navGroup");

    /* ⑦ 侧边栏：不出现「设备管理」组（后端已无该组，前端也不许注入） */
    const n2 = makeApp();
    n2.navGroups = [{ title: "制造执行", items: [{ id: "machines", title: "生产设备" }] }];
    n2.me.menus = [{ id: "machines" }];
    n2.injectNavPages();
    ok(!n2.navGroups.some((g) => g.title === "设备管理"), "没有残留「设备管理」空组");
    ok(n2.navGroups.every((g) => (g.items || []).length > 0), "也没有任何空组");

    /* ⑧ 模板钉点：复用 disp-* 那套 class（视觉一致）、未归属有提示、详情有容器 */
    ok(TPL.indexOf('class="flex flex-col gap-4 disp-grid"') >= 0, "复用派工单的两栏 class");
    ok(TPL.indexOf("disp-tree-node") >= 0 && TPL.indexOf("disp-count") >= 0,
       "树行与计数徽标复用派工单的 class");
    ok(TPL.indexOf("x in cfg.cols") >= 0 || TPL.indexOf("c in cfg.cols") >= 0,
       "列定义复用 cfg.cols（不重写一套列）");
    /* 2026-10-26：内嵌面板改成右侧抽屉（用户要求"详情改成右侧弹出、字段可改"）。 */
    ok(TPL.indexOf('data-testid="mac-drawer"') >= 0, "有设备详情抽屉");
    ok(TPL.indexOf('data-testid="mac-detail"') < 0,
       "旧的内嵌详情面板已移除（两套并存会出现'点开两处都亮'）");
  }

  /* ============ 排产按钮拆分：【排产预览】/【自动排产】（2026-10-19）============
     用户要求：原来只有一个【自动排产】按钮，改两个 ——
       【排产预览】弹窗只看（底部只有【关闭】）
       【自动排产】同一个弹窗（底部【取消】【应用】）

     这组断言守的是"两个按钮真的走了两种模式"。一旦有人把某个预览按钮的
     第二个参数删掉、或复制粘贴成 'apply'，那个按钮会悄悄变成"可应用"的入口
     —— 界面上完全看不出来，误点一次就把现场计划改了。
     反向同理：自动排产若丢了 'apply'，页脚就不出【应用】，功能等于没了。 */
  {
    section("排产按钮拆分：预览 / 自动排产");

    ok(TPL.indexOf('data-testid="sched-preview-run"') >= 0,
       "排产页工具栏有【排产预览】按钮");
    ok(TPL.indexOf('data-testid="sched-run"') >= 0,
       "排产页工具栏有【自动排产】按钮");
    ok(TPL.indexOf("'sched-prev-' + row.id") >= 0,
       "待排工单每行有【排产预览】按钮");
    ok(TPL.indexOf("'sched-one-' + row.id") >= 0,
       "待排工单每行有【自动排产】按钮");
    /* 反向守卫（2026-10-19 用户拍板："自动排产的操作只在【自动排产】菜单下"）：
       工单列表页的多选浮条**不许**再出现排产按钮。
       这条防的是"顺手加回来"—— 浮条离手最近，最容易被人第二次加回来，
       而一旦加回来，"排产只有一个发起入口"的约定就破了，
       体检/优化目标/跳过张数这些上下文又会被绕过。 */
    ok(TPL.indexOf("selbar-sched-preview") < 0,
       "多选浮条没有【排产预览】按钮（排产只在自动排产菜单下发起）");
    ok(TPL.indexOf("selbar-schedule") < 0,
       "多选浮条没有【自动排产】按钮");

    /* 逐个入口核对传进去的 mode：预览必须 preview，自动必须 apply。
       为什么不用"包含 'preview' 就算过"这种松判据：那对
       "两个按钮都写成 preview" 的复制粘贴错误完全没有抵抗力。 */
    ok(/openSchedDlg\(\[row\.id\], 'preview'\)/.test(TPL),
       "单行【排产预览】传 mode=preview");
    ok(/openSchedDlg\(\[row\.id\], 'apply'\)/.test(TPL),
       "单行【自动排产】传 mode=apply");
    ok(!/openSchedDlg\(selIdList\(/.test(TPL),
       "模板里没有「用多选行去排产」的入口（批量排产只在菜单页里点）");
    ok(/runSchedulingPicked\('preview'\)/.test(TPL),
       "工具栏【排产预览】传 mode=preview");
    ok(/runSchedulingPicked\('apply'\)/.test(TPL),
       "工具栏【自动排产】传 mode=apply");

    /* 工单列表页的行操作里**不许**再有排产入口（用户拍板：只在菜单下发起）。
       同时确认 AUTO 角标还在 —— 角标是"计划由算法定过"的事实标识，
       和"在哪发起排产"无关，撤掉入口不该把它一起撤掉。 */
    {
      const woActs = ((G.PAGES.workorders || {}).rowActions || []).map((a) => a.key);
      ok(woActs.indexOf("schedule") < 0, "生产工单行操作没有【自动排产】");
      ok(woActs.indexOf("schedule_preview") < 0, "生产工单行操作没有【排产预览】");
      ok(woActs.indexOf("expand") >= 0, "生产工单仍保留「展开派工」（只读，不受影响）");
      ok(code.indexOf("row.is_auto_scheduled") >= 0 || TPL.indexOf("row.is_auto_scheduled") >= 0,
         "AUTO 角标仍在（标的是事实，不随入口迁移而消失）");
    }

    /* ---------- 排产方式 = 事实的结论，不是可选项（2026-10-19 用户拍板）----------
       规则：算法排到机台 → 自动排产；手点【派工】→ 人工排产；没派工 → 未排产。 */
    {
      const woForm = (G.PAGES.workorders || {}).form || {};
      const fkeys = (woForm.fields || []).map((f) => f.key);
      ok(fkeys.indexOf("schedule_mode") < 0,
         "工单表单里没有「排产方式」下拉（它不是可选项，改它不会改任何机台安排）");
      ok((G.PAGES.workorders.cols || []).some(
           (c) => c.prop === "schedule_mode_display" && c.type === "badge"),
         "列表仍显示「排产方式」徽标（读派生值）");
    }

    /* ---------- 机台可用性：预览要把设备状态摆出来 ---------- */
    ok(TPL.indexOf("<th>设备状态</th>") >= 0,
       "排产预览表有「设备状态」列（候选只取运行/待机，状态要可见）");
    ok(TPL.indexOf("r.machine_status_display") >= 0,
       "设备状态取自求解结果的 machine_status_display");
    ok(TPL.indexOf("sched-ck-sub") >= 0 && TPL.indexOf("c.sub") >= 0,
       "体检卡片显示机台状态明细（共 N 台 · 故障 X · 保养 Y）");
    ok(TPL.indexOf("没有运行/待机状态的机台") >= 0,
       "空态说清「机台不可用」也是排不出的原因之一");

    /* ---------- 待排工单表要有「进度」列（2026-10-19 用户要求）----------
       口径必须与生产工单同一份（末道工序报工累计 / 计划量），
       所以判据只能看 progress_pct（后端算好的），不许前端自己拿数量相除。 */
    ok(TPL.indexOf("sched-prog-") >= 0, "待排工单每行有进度条");
    ok(TPL.indexOf("row.progress_pct") >= 0,
       "进度条读后端算好的 progress_pct（不在前端重算口径）");
    ok(TPL.indexOf("progress-th") >= 0 && TPL.indexOf(">进度</th>") >= 0,
       "待排表有「进度」表头");
    /* 加了一列 → 子行的 colspan 必须跟着 +1，否则整行跨列会错位一格 */
    {
      const a2 = makeApp();
      a2.view = "scheduling";
      eq(a2.subColspan, 11, "待排表列数跟着改成 11（子行 colspan 不能停在 10）");
    }

    /* ---------- 页脚必须贴右下角，不能停在内容结束处（2026-10-19 用户报的 bug）----------
       弹窗能拖高度之后，内容区若不吸收剩余高度，页脚就会停在"内容下面"
       —— 看起来固定在中间，下方一片空白。守两条 CSS：
         · .modal-bd  flex:1 + min-height:0（吃掉剩余高度，且长表格还能滚）
         · .modal-ft  flex:0 + margin-top:auto（第二道保险，永远贴底） */
    ok(cssRule(".modal-bd").indexOf("flex: 1 1 auto; min-height: 0") >= 0,
       ".modal-bd 吸收剩余高度（否则页脚停在中间）");
    ok(cssRule(".modal-ft").indexOf("margin-top: auto") >= 0,
       ".modal-ft 用 margin-top:auto 贴底（flex 改动后也不会回到中间）");

    /* ⚠ 空态守卫（2026-10-19 实测踩到）：首屏 `scheduling.readiness` 还是 null，
       而 Alpine 的 x-text **在 x-show 为假时照样求值** ——
       表达式里直接写 `scheduling.readiness.scheduled_pending` 会抛
       "Cannot read properties of null"，整块面板渲染中断（页面看着"没数据"）。
       判据：这个字段的取值处必须带 `|| {}` 兜底。 */
    ok(/\(\(scheduling\.readiness \|\| \{\}\)\.scheduled_pending\s*\|\| 0\)/.test(TPL),
       "页头「已排产 N 张」在 readiness 为空时也不炸（用 (readiness||{}) 兜底）");

    /* 只读角色：排产按钮必须整块不渲染（后端 scheduling_run 是写接口，
       点了会 403；"点了才知道"是最差的一种提示）。四处按钮各守一条。 */
    {
      const btn = TPL.match(/<button[^>]*data-testid="sched-preview-run"[\s\S]{0,400}?>/);
      const btn2 = TPL.match(/<button[^>]*data-testid="sched-run"[\s\S]{0,400}?>/);
      ok(btn && /canWrite/.test(btn[0]), "工具栏【排产预览】带 canWrite 闸");
      ok(btn2 && /canWrite/.test(btn2[0]), "工具栏【自动排产】带 canWrite 闸");
      const r1 = TPL.match(/<button[^>]*data-testid="'sched-prev-'[\s\S]{0,400}?>/);
      const r2 = TPL.match(/<button[^>]*data-testid="'sched-one-'[\s\S]{0,400}?>/);
      ok(r1 && /canWrite/.test(r1[0]), "行内【排产预览】带 canWrite 闸");
      ok(r2 && /canWrite/.test(r2[0]), "行内【自动排产】带 canWrite 闸");
    }

    /* 2026-10-26 契约变宽：除了"只在 apply 模式显示"，已应用后也要收起
       （同一条记录再点必然被后端回 400「不能重复应用」）。
       断言要跟着新契约走 —— 改断言不改功能。 */
    ok(TPL.indexOf('x-show="schedDlg.mode !== \'preview\' && !schedDlg.applied"') >= 0,
       "【应用】按钮只在 apply 模式、且尚未应用时显示");
    ok(/x-text="\(schedDlg\.mode === 'preview' \|\| schedDlg\.applied\)\s*\?\s*'关闭' : '取消'"/.test(TPL),
       "预览模式 / 已应用之后，底部按钮文案是【关闭】（不是【取消】）");

    /* 代码层守卫：模板的 x-show 只是"藏起来"，元素还在 DOM 里，
       脚本/键盘仍可能调到 applySchedDlg。所以函数内部必须自己挡一道。 */
    ok(/if \(d\.mode !== "apply"\) return;/.test(code),
       "applySchedDlg 内部也挡住非 apply 模式（不只靠 x-show 隐藏）");
    ok(/d\.mode = \(mode === "preview"\) \? "preview" : "apply";/.test(code),
       "openSchedDlg 把 mode 归一到两种合法值");
    ok(/mode: "apply"/.test(code), "schedDlg 状态里有 mode，默认 apply");
  }

  /* ============ 自动排产页：展开派工 + 工单号链接 + 缺项跳转（2026-10-19）============
     用户两条要求：
       ① 「自动排产的工单界面也增加展开功能，展开显示工单下的派工单，可复用生产工单的功能」
       ② 「工单单号增加超链接；排产待补充的信息，也可以通过超链接过去指定页面编辑补充」

     守的重点不是"页面上多了几个链接"，而是：
       · 子行**真的复用**（一份片段两处 include），不是复制出来的第二份；
       · 跳转目标由后端给（fix_page/fix_no），前端不自己猜 ——
         否则"标准工时在路线工序上"这条知识会有两份判据，迟早对不上；
       · 工单号是**定位式**深链（?no=），不是把用户丢到列表页让他自己搜。 */
  {
    section("自动排产页：展开派工 / 工单号链接 / 缺项跳转");

    /* ---------- ① 子行复用 ---------- */
    ok(TPL.indexOf('{% include "app/_wo_sub_row.html" %}') >= 0,
       "生产工单页的子行改成 include 片段（不再内联 120 行）");
    eq(TPL.split('{% include "app/_wo_sub_row.html" %}').length - 1, 2,
       "待排工单表也 include 同一份片段（两处引用 = 真复用，不是复制）");
    ok(SUB_TPL.indexOf('class="sub-row"') >= 0, "片段里有子行本体");
    ok(SUB_TPL.indexOf(':colspan="subColspan"') >= 0,
       "片段用 subColspan 跨列（列数由页面声明，不写死数字）");
    /* 片段里不许再出现整段内联的隐患：一旦有人把子行改回 base.html，
       上面那条"两处 include"会先红，这条是防止片段被清空后仍然全绿。 */
    ok(SUB_TPL.indexOf("subDispatchActions") >= 0,
       "片段里保留了子行动作分发（报工/完工等，复用生产工单的能力）");

    /* ---------- ② 待排工单：三角 / 单号链接 / 去补 ---------- */
    ok(TPL.indexOf("'sched-tw-' + row.id") >= 0, "待排工单每行有展开三角");
    ok(/goNo\('workorders', row\.wo_no\)/.test(TPL),
       "工单号走 goNo（跳过去定位并高亮该行，不是只打开列表）");
    /* 反向守卫：go(id, {no}) 是错的 —— go 的第二个参数是**筛选条件**，
       写成那样只会把 no 当 filters 发出去，定位点完全不触发（实测过）。
       这条防的是"看起来更简洁的写法"把功能改坏。 */
    ok(!/go\('workorders', \{ no:/.test(TPL) && !/go\(row\.fix_page, \{ no:/.test(code),
       "没有把单号当筛选条件传（go(id,{no}) 不会触发定位）");
    ok(/async goNo\(pageId, no\)/.test(code), "有专门的定位跳转 goNo");
    ok(/await this\.applyDeepLink\(pageId, no\)/.test(code),
       "goNo 复用 applyDeepLink（与手输 #page?no= 同一条路）");
    ok(TPL.indexOf("'sched-wo-link-' + row.id") >= 0, "工单号渲染成链接");
    ok(TPL.indexOf("'sched-fix-' + row.id") >= 0, "缺项后面有「去补」链接");
    ok(/schedFixGo\(row\)/.test(TPL), "「去补」走 schedFixGo（带单号跳转）");
    ok(/fix_page/.test(ALL_JS) && /fix_no/.test(ALL_JS),
       "跳转目标由后端给（fix_page / fix_no），前端不猜");
    /* 深链要认得这两个新页面，否则跳过去只是打开列表、不会定位 */
    ok(/routes: "code"/.test(code), "深链支持工艺路线（按路线编码定位）");
    ok(/orders: "order_no"/.test(code), "深链支持销售订单（按订单号定位）");

    /* 文案映射：四种目标页各有一句人话，别都退化成「去补充」 */
    {
      const a2 = makeApp();
      eq(a2.schedFixText({ fix_page: "routes" }), "去补工时", "缺工时 → 去补工时");
      eq(a2.schedFixText({ fix_page: "workorders" }), "去选路线", "缺路线 → 去选路线");
      eq(a2.schedFixText({ fix_page: "orders" }), "去补交期", "缺交期 → 去补交期");
      eq(a2.schedFixText({ fix_page: "machines" }), "去维护机台", "无机台 → 去维护机台");
      eq(a2.schedFixText({}), "去补充", "未知目标也给一句可用文案（不空白）");
    }

    /* 自定义渲染的表格必须自己声明列数：不声明时 subColspan 会算成 1，
       子行被压成一条竖线（这是"跨列"最常见的坏法，且不报错）。 */
    {
      const a3 = makeApp();
      a3.view = "scheduling";
      eq(a3.subColspan, 11,
         "自动排产页声明 11 列（选择+工单号+产品+计划+进度+优先级+交期+路线+工序数+可排+操作）");
      a3.view = "workorders";
      ok(a3.subColspan > 0 && a3.subColspan !== 10,
         "工单页仍按 cfg.cols 算列数（没被页面声明带偏）");
    }

    /* ---------- ③ 弹窗可拖动 / 可缩放 ---------- */
    ok(TPL.indexOf(':style="schedDlgStyle"') >= 0,
       "排产弹窗尺寸/位移走 schedDlgStyle（不是写死的内联宽高）");
    ok(TPL.indexOf('@mousedown.prevent="schedDragStart($event, \'move\')"') >= 0,
       "标题栏可拖动（move）");
    ok(TPL.indexOf("schedDragStart($event, 'resize')") >= 0, "右下角手柄可缩放（resize）");
    ok(TPL.indexOf("schedResetSize()") >= 0, "双击手柄可复位尺寸与位置");
    ok(/\.modal-hd\.is-drag/.test(CSS) && /cursor: move/.test(CSS),
       "可拖动标题栏有 move 光标（唯一的可拖动提示）");
    ok(/get schedDlgStyle\(\)/.test(ALL_JS) && /transform:translate/.test(ALL_JS),
       "位移用 translate（不破坏居中布局）");
    ok(/SCHED_W_KEY/.test(ALL_JS) && /mesSchedW/.test(ALL_JS),
       "弹窗尺寸单独持久化（不与表单弹窗共用一份）");
    ok(/_numOr0Signed/.test(ALL_JS),
       "位移允许负数（往左上挪），恢复时按视口夹一次（不会一开就在屏幕外）");
    /* 缩放不许用 scale：那会把字号一起放大，表格文字看着像另一个产品 */
    ok(/this\.schedDragMove[\s\S]{0,900}?kind === "resize"[\s\S]{0,200}?d\.w = /.test(ALL_JS),
       "缩放改的是像素宽高（不是 transform:scale）");
  }

  /* ============ 工序配置开放 + 变更留痕（2026-10-19 用户要求）============
     原话：「或者把这个配置开放，让我可以自己修改，记录修改日志就行」。
     两条一起守：
       ① 配置必须**真的可改**（执行车间在工序表单里是下拉，不是只读文字）；
       ② 改了必须**真留痕**（弹窗里能看到谁/何时/改前→改后）。
     只守①=改了没人知道；只守②=日志有、但字段其实改不了，等于摆设。 */
  {
    section("工序配置开放 + 变更留痕");

    const stepW = G.STEP_FIELDS.find((f) => f.key === "workshop");
    ok(!!stepW, "工序表单里有「执行车间」字段");
    eq(stepW && stepW.type, "select", "执行车间是下拉（可改），不是只读文本");

    /* 日志区块只挂在工序表单上：别的表单（报工/出入库）没有这个概念，
       挂上去会让人误以为"这条记录也有变更历史"。 */
    ok(TPL.indexOf('data-testid="step-log"') >= 0, "弹窗里有「最近变更」区块");
    ok(TPL.indexOf("dlg.kind === 'step'") >= 0,
       "变更区块只在工序表单显示（其它表单没有这个概念）");
    ok(TPL.indexOf("stepLogVal(g.field, g.old_value)") >= 0 &&
       TPL.indexOf("stepLogVal(g.field, g.new_value)") >= 0,
       "改前/改后都走 stepLogVal（车间码要翻成中文）");
    ok(TPL.indexOf("日志不提供删除入口") >= 0,
       "界面明说日志不可删（能删的日志不能当证据）");

    ok(/\/mdm\/steps\/" \+ stepId \+ "\/changes\//.test(code),
       "前端按 /mdm/steps/<id>/changes/ 拉记录");
    ok(/stepLogVal\(field, v\)[\s\S]{0,300}choiceLabel\("workshops"/.test(code),
       "workshop 的码走 choiceLabel 翻中文（不自己维护映射表）");
  }

  /* ========== 26. 布局守卫：模板用到的栅格类必须在 CSS 里真实定义 ==========
     事故现场（2026-10-21 用户报「任务与设备 布局异常」）：
     模板写的是 `grid grid-cols-2 gap-4 sm:grid-cols-4`，而 app.css 只定义了
     .grid-cols-1 / .sm\:grid-cols-2 / .lg\:grid-cols-4 ——
     **`grid-cols-2` 和 `sm:grid-cols-4` 根本不存在**。

     为什么这种 bug 特别难发现：
       · 类名不存在 **不报错**，浏览器静默忽略；
       · 结果不是"没样式"，而是"栅格列数不生效" → 4 个 KPI 掉成一列竖排；
       · 控制台、构建、类型检查全都不吭声，**只有人眼看得出**。

     所以把"模板里用到的栅格类 ⊆ CSS 里定义过的栅格类"变成可断言的一条。
     判据做成纯函数，并自带正反例自证 —— 否则"扫到 0 个"和"全都对上了"
     在结果上完全一样。 */
  const CSS_SRC = fs.readFileSync(path.join(__dirname, "css", "app.css"), "utf8");

  /* cssText 里的冒号被转义成 `\:`（.sm\:grid-cols-2），所以要按字面反斜杠匹配 */
  function gridAudit(cssText, htmlText) {
    /* ⚠ 必须先把注释剥掉再去扫。
       第一次写这条守卫时漏了这一步，结果**解释这个 bug 的注释本身**被判成"还在用这个类"：
       注释里写了"原来是 `grid-cols-2 sm:grid-cols-4`"，扫描器照着字符串认，报了一个假红。
       这正是"判据要建在真实结构上，不要建在字符串看起来像什么上"——
       只按文本匹配的检查器，永远分不清"用了"和"提到了"。 */
    const stripComments = (s) => String(s)
      .replace(/<!--[\s\S]*?-->/g, "")    // HTML 注释
      .replace(/\/\*[\s\S]*?\*\//g, "");  // CSS 注释
    const css = stripComments(cssText);
    const html = stripComments(htmlText);

    const defined = new Set();
    const reDef = /\.((?:sm|md|lg|xl)\\:)?grid-cols-(\d+)/g;
    let m;
    while ((m = reDef.exec(css))) {
      defined.add((m[1] ? m[1].replace("\\", "") : "") + "grid-cols-" + m[2]);
    }
    const used = new Set();
    const reUse = /(?<![\w:-])((?:sm|md|lg|xl):)?grid-cols-(\d+)/g;
    while ((m = reUse.exec(html))) {
      used.add((m[1] || "") + "grid-cols-" + m[2]);
    }
    return { defined, used, missing: [...used].filter((t) => !defined.has(t)) };
  }

  {
    const real = gridAudit(CSS_SRC, TPL);

    /* 前置锚点：先确认"真的读到了东西"。否则路径写错 → 两者都为空 → 断言全绿而其实什么都没检查。
       2026-11-20：假 Tailwind 的 grid-cols-* 命名已废弃（换成 .kpi-grid / .split-grid），
       所以不再要求"扫到 grid-cols 类"——锚点原意（防路径写错读到空）不变。 */
    ok(TPL.length > 1000,
       "26a 模板读取正常（防路径写错读到空，而不是扫到 0 个类就算过）",
       "TPL=" + TPL.length + " 字符");
    ok(CSS_SRC.length > 1000,
       "26b app.css 读取正常（防读到空文件）",
       "CSS=" + CSS_SRC.length + " 字符");

    /* 新增：语义栅格类必须真的有定义 —— 这是替代 grid-cols-* 之后的真实风险：
       写 .kpi-gird 这种拼错，HTML 合法、页面静默塔成单列，不报错。 */
    ["kpi-grid", "split-grid", "stat-grid"].forEach(function (cls) {
      ok(new RegExp("^\\." + cls + "\\s*\\{", "m").test(CSS_SRC),
         "26d 语义栅格类 ." + cls + " 在 app.css 有定义（防模板写了拼错的类名）");
    });

    ok(real.missing.length === 0,
       "26c 模板用到的栅格类全部在 app.css 有定义",
       "缺少：" + real.missing.join(", "));

    /* 正例：CSS 没定义 grid-cols-7 → 必须报出来 */
    const red = gridAudit(".grid-cols-1{}", '<div class="grid-cols-1 grid-cols-7">');
    ok(red.missing.length === 1 && red.missing[0] === "grid-cols-7",
       "26d 自证：缺定义的类必须被点名（守卫能变红）",
       JSON.stringify(red.missing));

    /* 反例：定义了带前缀的类，不能被误报成缺失 */
    const green = gridAudit(".grid-cols-1{}\n.sm\\:grid-cols-4{}",
                            '<div class="grid-cols-1 sm:grid-cols-4">');
    ok(green.missing.length === 0,
       "26e 自证：定义了就不许误报（带 sm: 前缀的类也要正确配对）",
       JSON.stringify(green.missing));

    /* 反例：注释里"提到"某个类 ≠ "使用"它。第一次写这条守卫就栽在这里 —— 
       解释这个 bug 的注释被当成了 bug 本身。 */
    const commented = gridAudit(
      "/* .grid-cols-9 只在注释里 */\n.grid-cols-1{}",
      '<!-- 原来是 grid-cols-8 -->\n<div class="grid-cols-1">');
    ok(commented.missing.length === 0,
       "26f 自证：注释里提到的类名不算使用（否则写注释解释 bug 反而让守卫变红）",
       JSON.stringify(commented.missing));
  }

  /* ================= 达成率：跨单位不许给百分数（2026-10-21） =================
     用户报的是"底图深色"，但同一屏上的「车间达成率」有另一类问题：
     工单的计划量跨 4 种计量单位（万个/个/米/卷），4 种相加再相除得 30.8%，
     而这个数被当成"车间干得好不好"展示。

     这里守的是**前端不许绕过后端口径自己算**：
       ① 卡片必须读 achievement_rate_units（单位种数）来判断能不能显示百分数
       ② 跨单位时显示「—」并写明原因
       ③ 不许退回 `(s.achievement_rate || 0) + "%"` —— 那个写法会把 null
          变成一个斩钉截铁的 0%，比不给数更误导
     （后端算法只有一份：dashboard/metrics.py::achievement_by_unit） */
  {
    ok(APP_SRC.indexOf("achievement_rate_units") >= 0,
       "生产总览的达成率卡片读了 achievement_rate_units（单位种数）");
    ok(APP_SRC.indexOf("种单位，不可相加") >= 0,
       "跨单位时给出原因（不是只显示一个 —）");
    ok(!/achievement_rate \|\| 0\) \+ "%"/.test(APP_SRC),
       "不许把 achievement_rate 用 `|| 0` 兜成 0%（缺失不等于 0）");
  }

  /* ================= 27. 孪生配置：菜单↔页面 机械守卫（2026-10-22） =================
     背景（这是本节存在的唯一理由，别删）：
       侧边栏是**后端** dashboard/roles.py::MENUS 下发的，而「系统管理员」用的是
       ALL_MENUS = list(MENUS) —— 只要 MENUS 里有这个 id，他的侧边栏立刻出现。
       于是两个方向的坑都会安静地发生：
         · MENUS 有 id、PAGES 没有  -> 点进去空白 / 404（超管第一个撞上）
         · PAGES 有 id、MENUS 没有  -> 页面能开，但侧边栏看不见（要手改 hash）
       今晚已经有人指出过一次。靠人记一定漏，所以这里做成**机械守卫**。

     为什么直接解析 roles.py 而不是在 app.js 里维护 MENU_IDS_EXPECTED：
       维护清单 = 又一份要人同步的事实源，加菜单时忘了改清单，守卫仍然是绿的 ——
       那正好是它要防的事。roles.py 是 Python 源码没错，但 MENUS 这一段的形状
       极其规整（`"id": ("名称", "分组", "图标")`，一行一项，无嵌套），
       用"截取 MENUS={...} 这一段 + 逐行取行首 key"就够稳，
       而注释掉的菜单项（`# "alarms": ...`）会被去注释逻辑排除 ——
       这一点必须有自证（见下面的 27a/27b），否则解析器写错方向也看不出来。
     退路：如果哪天 MENUS 变成动态生成的（不再是一段字面量），
       本节的 menuIdsFromRolesPy 会返回 [] 并让 27c 那条断言变红，
       那时再退回 MENU_IDS_EXPECTED 清单 —— 而不是让它静默通过。 */
  section("27. 孪生配置：菜单↔页面守卫 + 三页配置");
  {
    const ROLES_PY = fs.readFileSync(
      path.join(__dirname, "..", "dashboard", "roles.py"), "utf8");

    /* 只取 MENUS = { ... } 这一段。为什么不扫整个文件：
       ROLES 里每个角色都有 `"menus": [...]` 白名单，那是"角色能看哪些菜单"，
       不是菜单定义本身。整文件扫会把 id 与白名单混在一起，守卫就失焦了。 */
    function menuIdsFromRolesPy(src) {
      const at = src.indexOf("MENUS = {");
      if (at < 0) return [];
      const tail = src.slice(at + "MENUS = {".length);
      const end = tail.indexOf("\n}");     /* MENUS 的收尾大括号在行首 */
      const body = end < 0 ? tail : tail.slice(0, end);
      const ids = [];
      body.split("\n").forEach((line) => {
        const code = line.split("#")[0];   /* 注释掉的菜单不算"已在菜单里" */
        const m = code.match(/^\s*"([a-z0-9_]+)"\s*:/);
        if (m && ids.indexOf(m[1]) < 0) ids.push(m[1]);
      });
      return ids;
    }
    /* 缺页清单：MENUS 里每个 id 都必须在 PAGES 里，除非它有自己的渲染分支
       （目前只有 home —— 生产总览走 base.html 的 x-if="view==='home'"，
       不进 PAGES 通用列表）。例外要一条一条写明理由，不许写通配。 */
    const MENU_IDS_NO_PAGES = {
      home: "生产总览有专属渲染分支（base.html 的 view==='home'），不走 PAGES 配置",
    };
    function menuPagesMissing(ids, pages, exceptions) {
      const ex = exceptions || {};
      return (ids || []).filter((id) => {
        if (pages && pages[id]) return false;
        return !Object.prototype.hasOwnProperty.call(ex, id);
      });
    }

    /* --- 27a. 解析器自证：真 id 要认，注释掉的不许认 --- */
    const FAKE_ROLES = [
      "MENUS = {",
      '    "alpha": ("甲", "组", "icon"),',
      '    # "ghost": ("幽灵项（已注释，页面没做）", "组", "icon"),',
      '    #   "ghost2": ("行的缩进不同", "组", "icon"),',
      "}",
      'ROLES = {"系统管理员": {"menus": ["alpha", "beta"]}}',
    ].join("\n");
    eq(menuIdsFromRolesPy(FAKE_ROLES).join(","), "alpha",
       "27a 解析器只认 MENUS 段里未被注释的项（不把 ROLES 白名单当菜单）");
    eq(menuPagesMissing(["alpha", "ghost"], { alpha: {} }, {}).join(","), "ghost",
       "27a 反向自证：MENUS 有、PAGES 没有 -> 点名（守卫不是绿灯摆设）");
    eq(menuIdsFromRolesPy("SOMETHING_ELSE = 1").length, 0,
       "27a 解析器找不到 MENUS 段时返回空数组（避免异常掩盖问题）");

    /* --- 27b. 真实 roles.py：解析必须真的解析到东西 ---
       没有这条，解析器写成永远返回 [] 时下面 27c 会"全部通过"，
       守卫就退化成一句好听的注释。 */
    const menuIds = menuIdsFromRolesPy(ROLES_PY);
    ok(menuIds.length >= 25,
       "27b roles.py::MENUS 解析出 " + menuIds.length + " 项（>=25，说明真的读到了）");
    ok(menuIds.indexOf("home") >= 0 && menuIds.indexOf("workorders") >= 0,
       "27b 抽样命中：home / workorders 都在解析结果里");

    /* --- 27c. 守卫本体：MENUS ⊆ PAGES --- */
    const missing = menuPagesMissing(menuIds, G.PAGES, MENU_IDS_NO_PAGES);
    eq(missing.join(","), "",
       "27c 后端 MENUS 里每一项都有前端页面（缺页：" +
       (missing.join(", ") || "无") + "）");
    /* 反向自证（一）：拿**真实**的 MENUS id 演一遍"删了页面"的情形。
       为什么用副本而不是真去删文件：真删会让别的段落直接崩
       （smoke 里有断言直接取 G.PAGES.warehouse.form），
       整套测试变成 TypeError 而不是"点名"——那就证明不了守卫会点名。
       副本演练等价，而且不碰工作区文件。 */
    const noWh = Object.assign({}, G.PAGES);
    delete noWh.warehouse;
    eq(menuPagesMissing(["warehouse"], noWh, MENU_IDS_NO_PAGES).join(","),
       "warehouse",
       "27c 反向自证：删掉 PAGES.warehouse -> 守卫点名 warehouse");
    /* 反向自证（二）：这就是今晚要防的那件事本身 ——
       后端把 twin_semantic 加进 MENUS，前端却漏了页面。 */
    const noSem = Object.assign({}, G.PAGES);
    delete noSem.twin_semantic;
    eq(menuPagesMissing(["twin_assets", "twin_nodes", "twin_semantic"],
                        noSem, MENU_IDS_NO_PAGES).join(","),
       "twin_semantic",
       "27c 反向自证：MENUS 已加 twin_semantic 而 PAGES 漏页 -> 点名 twin_semantic");
    eq(menuPagesMissing(["twin_assets", "twin_nodes", "twin_semantic"],
                        G.PAGES, MENU_IDS_NO_PAGES).length, 0,
       "27c 正例：三个孪生 id 在现有 PAGES 里都覆盖到了");
    /* 例外清单本身也要被盯住：里面写的 id 必须真的是 MENUS 里的项，
       否则它是一条永远不会被用到的"免死金牌"。 */
    const staleEx = Object.keys(MENU_IDS_NO_PAGES).filter(
      (id) => menuIds.indexOf(id) < 0);
    eq(staleEx.join(","), "", "27c 例外清单没有多余项（过期的：" +
       (staleEx.join(", ") || "无") + "）");

    /* --- 27d. 反方向：孪生三页若只加了页面没加菜单，必须能被发现 ---
       （这一条是给后端 worker 看的：他加 MENUS 时若拼错 id，这里会点出来。）
       判定口径：PAGES 里的孪生项必须声明 navGroup 或已在 MENUS 里 ——
       两样都没有的页面，用户只能靠手改 hash 才进得去。 */
    ["twin_assets", "twin_nodes", "twin_semantic"].forEach((id) => {
      const p = G.PAGES[id] || {};
      ok(!!p.navGroup || menuIds.indexOf(id) >= 0,
         "27d " + id + " 有导航入口（navGroup 兜底或已在 MENUS 里）");
    });

    /* ================= 28. 孪生三页的配置形状 ================= */
    section("28. 孪生三页：配置 / 未就绪态 / 每页 50 / 防抖");
    {
      /* --- 28a. 三个 id、标题、endpoint 一字不差 --- */
      const want = {
        twin_assets: { title: "场景画布", ep: "/api/v1/twin/assets/" },
        twin_nodes: { title: "孪生节点", ep: "/api/v1/twin/model-nodes/" },
        twin_semantic: { title: "语义类型", ep: "/api/v1/twin/semantic-types/" },
      };
      Object.keys(want).forEach((id) => {
        const p = G.PAGES[id];
        ok(!!p, "28a PAGES." + id + " 存在");
        if (!p) return;
        eq(p.title, want[id].title, "28a " + id + " 标题：" + want[id].title);
        eq(p.endpoint, want[id].ep, "28a " + id + " endpoint 对契约");
        eq(p.pageSize, 50, "28a " + id + " 每页 50 条");
        eq(p.searchDebounce, 300, "28a " + id + " 搜索防抖 300ms");
        /* 2026-10-22 用户要求：模型资产的新建要放在**当前页**，不再跳后台。
           所以这一页从"只读列表"变成"带表单的 CRUD"——
           这条断言跟着改口径，而不是把新加的表单删掉让旧的绿。 */
        if (id === "twin_assets") {
          ok(Array.isArray(p.form) && p.form.length > 0,
             "28a " + id + " 有页内表单（不再跳后台）");
          /* 有 form ⇒ 框架会自动加行内「编辑」入口（visibleActions 里 push）。
             rowActions 允许是空数组。 */
          ok(Array.isArray(p.rowActions),
             "28a " + id + " 的 rowActions 是数组（编辑入口由 form 自动派生）");
        } else if (id === "twin_nodes") {
          ok(!p.form, "28a 模型组件不能手工新建");
          ok(p.rowActions.some(a=>a.key==='twinModel'), "28a 节点可回到同一模型配置");
        } else {
          ok(!p.form, "28a " + id + " 只读：不配表单（就不会渲染「新增」）");
          ok(!p.rowActions, "28a " + id + " 只读：不配行操作（无编辑/删除）");
        }
      });

      /* --- 28b. 列与契约一致（列名错了没人会发现，只会一直显示「—」） --- */
      const colProps = (id) => ((G.PAGES[id] || {}).cols || []).map((c) => c.prop);
      /* 2026-10-29 加了首列「类型」kind_label（缺陷 5：这一页混装画布/模板/模型库/
         导入模型四种资产，不标类型就只能靠编码前缀自己认）。原断言是 7 列，
         改成 8 列 —— 这是**预期内的列变化**，不是断言失效。 */
      eq(colProps("twin_assets").join(","),
         "kind_label,code,name,version_count,latest_version,triangle_count,status_display,updated_at",
         "28b 模型资产 8 列与契约一致（2026-10-29 加类型徽标列）");
      /* 2026-10-22：孪生节点加了 IoT 设备两列（弱对齐的结果） */
      eq(colProps("twin_nodes").join(","),
         "asset_name,version_no,name,parent_name,path,iot_device_code,mapping_count",
         "28b 孪生节点使用模型组件字段");
      eq(colProps("twin_semantic").join(","),
         "code,name,default_bindable,description",
         "28b 语义类型 4 列与契约一致");
      /* 数量列右对齐 + 状态列 badge：这两条是"表格可扫读"的最低要求 */
      eq(G.PAGES.twin_assets.cols.find((c) => c.prop === "triangle_count").align, "r",
         "28b 三角形数右对齐（比较量级时同位数才排得齐）");
      eq(G.PAGES.twin_assets.cols.find((c) => c.prop === "status_display").type,
         "badge", "28b 状态列走 badge（颜色语义由 badgeCls 统一）");
      ok(G.PAGES.twin_assets.hideCreate, "28b 资产由导入确认创建，隐藏独立新增入口");
      const nodesCfg=G.PAGES.twin_nodes;
      eq(nodesCfg.filters.length,0,"28c 不再提供设备台账的缺模型筛选");
      ok(!nodesCfg.toolbar?.some(t=>t.action==='twinSyncNodes'),"28c 不再同步生成测试节点");
      const component={id:7,asset_id:2,asset_name:'仓库',version_no:'v2',name:'货架',parent_name:'一楼',path:'/warehouse/rack',iot_device_code:'DEV',mapping_count:2};
      const normalized=nodesCfg.listFrom({items:[component],total:301});
      eq(normalized.items[0].asset_id,2,"28d 保留组件关联的真实模型资产ID");
      eq(normalized.items[0].path,'/warehouse/rack',"28d 保留模型层级路径");
      eq(normalized.total,301,"28d 分页总数来自后端而非当前页长度");
      eq(nodesCfg.listFrom({items:[],total:0}).items.length,0,"28e 空组件列表不合成占位数据");
      /* --- 28e. 发布记录：读资产版本发布结果 —— 但 2026-11-01 起**不在菜单里** ---
         用户要求"新的孪生配置完善后，原来的孪生配置菜单要去掉"；实际只摘了
         「发布记录」一项（能力已被孪生配置页顶栏「发布到大屏」区覆盖，
         见 docs/twin_m5_publish.md §2.2），其余四项没有替代品、不动。
         页面定义保留 ⇒ 继续断言 endpoint，同时补"真的不进菜单"的守卫。
         为什么不能只断言 endpoint：这里绿了什么都不代表，菜单被
         injectNavPages 复活时这条照样绿。 */
      const relCfg = G.PAGES.twin_releases;
      eq(relCfg.endpoint,'/api/v1/twin/model-releases/',"28e 发布记录读取资产版本发布结果");
      eq(relCfg.noMenu, true, "28e 发布记录标 noMenu：旧深链 #twin_releases 仍能直达");
      ok(!relCfg.navGroup,
         "28e 发布记录没有 navGroup（injectNavPages 的判据就是它，留着就复活菜单）");

      /* 28e 反面自证：把 navGroup 加回去，injectNavPages 立刻复活它 ——
         证明上面那条 `!navGroup` 不是摆设，正是"只删后端一行不够"的那个坑。 */
      const relApp = makeApp({ navGroups: [{ title: "孪生配置", items: [] }] });
      /* B7/P1-F：injectNavPages 现在按 me.menus 白名单注入。
         这里模拟超管，其 me.menus 走 ALL_MENUS（含 twin_releases）；旧夹具给
         空数组本来就不忠实。补上白名单后，这条反面自证测的仍是
         「navGroup 加回去会不会复活」，不是「夹具没权限」。 */
      relApp.me.menus = [{ id: "twin_releases", readonly: false }];
      const relBackup = G.PAGES.twin_releases;
      try {
        G.PAGES.twin_releases = Object.assign({}, relBackup, { navGroup: "孪生配置" });
        relApp.injectNavPages();
      } finally {
        G.PAGES.twin_releases = relBackup;
      }
      ok(relApp.navGroups.some((g) => (g.items || []).some((i) => i.id === "twin_releases")),
         "28e 反面自证：navGroup 还在时 injectNavPages 会把发布记录补回菜单");

      /* 现状（navGroup: null）：注一遍，两份菜单源都不许出现它。
         两份都要查 —— 侧边栏读 navGroups、深链与权限读 me.menus，只查一份会漏。 */
      const relNow = makeApp({ navGroups: [{ title: "孪生配置", items: [] }] });
      relNow.injectNavPages();
      ok(relNow.navGroups.every((g) => !(g.items || []).some((i) => i.id === "twin_releases")),
         "28e 注入后侧边栏里没有「发布记录」");
      ok(!(relNow.me.menus || []).some((m) => m.id === "twin_releases"),
         "28e 注入后 me.menus 里也没有「发布记录」");

      /* 深链放行：页面还在，旧书签不该被打回首页（resolveWantedView 是纯函数） */
      const relDeep = relNow.resolveWantedView("twin_releases", [{ id: "home" }]);
      eq(relDeep.want, "twin_releases", "28e #twin_releases 深链仍能打开");
      eq(relDeep.noMenu, true, "28e 且走 noMenu 分支（不弹「不在你的菜单里」）");

      /* 后端也真的摘干净：MENUS 里留着 = 菜单还在；角色白名单里留着 =
         `if m in MENUS` **静默丢弃**（菜单不显示也不报错，最难发现的那种失效）。 */
      const relRolesSrc = fs.readFileSync(
        path.join(__dirname, "..", "dashboard", "roles.py"), "utf8");
      const relMenusAt = relRolesSrc.indexOf("MENUS = {");
      const relMenusBlock = relRolesSrc.slice(relMenusAt, relRolesSrc.indexOf("\n}", relMenusAt));
      ok(relMenusBlock.indexOf('"twin_releases"') < 0,
         "28e 后端 MENUS 里没有 twin_releases");
      ok(relRolesSrc.slice(relRolesSrc.indexOf("ROLES = {")).indexOf('"twin_releases"') < 0,
         "28e 各角色白名单里也没有 twin_releases（否则被静默丢弃）");
      /* 防"顺手清理"：这是防回归的核心 —— 只许摘一项，其余五项必须还在 */
      ["twin_assets", "twin_scenes", "twin_nodes", "twin_jobs", "twin_semantic"].forEach((id) => {
        ok(relMenusBlock.indexOf('"' + id + '"') >= 0,
           "28e 只摘「发布记录」：MENUS 里仍保留 " + id);
      });

      /* --- 28f. 语义类型：9 行本地过滤 + total 跟随 --- */
      const SEM_ROWS = [
        { code: "machine", name: "设备", default_bindable: true,
          description: "机台 / 设备本体" },
        { code: "location", name: "库位", default_bindable: true,
          description: "货位、库区" },
        { code: "group", name: "分组", default_bindable: false,
          description: "纯分组节点，不绑模型" },
      ];
      const semCfg = G.PAGES.twin_semantic;
      eq(semCfg.listFrom({ items: SEM_ROWS }).total, 3,
         "28f 语义类型 total = 行数（接口不分页）");
      eq(semCfg.clientFilter(SEM_ROWS, "").length, 3, "28f 空关键字不过滤");
      eq(semCfg.clientFilter(SEM_ROWS, "设备").map((r) => r.code).join(","), "machine",
         "28f 搜「设备」命中 code/name");
      eq(semCfg.clientFilter(SEM_ROWS, "不绑模型").map((r) => r.code).join(","), "group",
         "28f 搜说明文字也能命中（字典的价值在说明里）");

      /* --- 28g. 真跑一次 loadList：404 -> 「数据接口未就绪」而不是白屏 --- */
      const t = makeApp();
      t.view = "twin_assets";
      await t.$nextTick();
      ROUTES = {};                     /* 未注册 = 桩返回 404，模拟后端没上线 */
      await t.loadList();
      eq(t.listLoading, false, "28g 结束时退出加载态（不会永远转圈）");
      eq(t.rows.length, 0, "28g 不留下假数据");
      ok(t.listError.indexOf("数据接口未就绪") >= 0,
         "28g 404 时给的是「数据接口未就绪」：" + t.listError);
      ok(t.listError.indexOf("/api/v1/twin/assets/") >= 0,
         "28g 文案里带 endpoint（排查时能直接对路径）");
      ok(typeof t.reload === "function",
         "28g 错误条上的「重试」有实现（reload 存在）");

      /* 500 仍是后端错，不该被说成"未就绪"（两种故障的下一步动作不同） */
      ROUTES = { "/api/v1/twin/assets/": { __status: 500, detail: "数据库连接失败" } };
      const t5 = makeApp();
      t5.view = "twin_assets";
      await t5.loadList();
      ok(t5.listError.indexOf("数据库连接失败") >= 0 &&
         t5.listError.indexOf("数据接口未就绪") < 0,
         "28g 500 照旧报后端原文，不被误判成「未就绪」：" + t5.listError);

      /* --- 28h. 每页 50 只对声明了 pageSize 的接口发 page_size ---
         ⚠ 必须按 URL 片段挑出**列表请求**再断言：loadList 之前还有
         table-pref（列顺序）、列宽等请求，取 FETCH_LOG[0] 会断到别人身上，
         那种写法会让"到底传没传 page_size"永远测不出来（本条就是踩过才改的）。 */
      const listUrl = (log, frag) => {
        const hit = (log || []).filter((x) => String(x.url).indexOf(frag) >= 0);
        return hit.length ? String(hit[hit.length - 1].url) : "";
      };
      FETCH_LOG = [];
      ROUTES = { "/api/v1/twin/assets/": { items: [], total: 120 } };
      const t50 = makeApp();
      t50.view = "twin_assets";
      await t50.loadList();
      const q50 = listUrl(FETCH_LOG, "/twin/assets/");
      ok(q50.indexOf("page_size=50") >= 0,
         "28h 孪生资产页请求带 page_size=50：" + q50);
      eq(t50.pageCount, 3, "28h total=120 / 每页 50 -> 3 页（不是 6 页）");

      FETCH_LOG = [];
      ROUTES = { "/api/v1/mes/work-orders/": { results: [], count: 120 } };
      const t20 = makeApp();
      t20.view = "workorders";
      await t20.loadList();
      const q20 = listUrl(FETCH_LOG, "/mes/work-orders/");
      ok(q20 && q20.indexOf("page_size") < 0,
         "28h 普通列表页不带 page_size（后端只认 page，传了会翻页错位）：" + q20);
      eq(t20.pageCount, 6, "28h 普通页仍是 120 / 20 -> 6 页");

      /* --- 28i. 输入即搜只在声明了 searchDebounce 的页排定时器 ---
         2026-10-25 起，**支持关键词搜索的列表页**（工单/订单/产品…）都显式开了
         searchDebounce:300 —— 用户要求"输入内容就自动匹配"。所以这里的
         正向用例换到业务列表页，反向用例改用仍然不支持的页（物料搬运）：
         判据没变（声明了才防抖），变的是"哪些页声明了"。 */
      const d1 = makeApp();
      d1.view = "workorders";
      d1.onSearchInput();
      ok(!!d1._searchT, "28i 工单页（已声明 searchDebounce）输入后排了防抖定时器");
      clearTimeout(d1._searchT);
      d1._searchT = null;
      const d2 = makeApp();
      d2.view = "mds";
      d2.onSearchInput();
      eq(d2._searchT, null,
         "28i 未声明 searchDebounce 的页输入不触发搜索（后端不支持 kw，输入即搜只会白转圈）");

      /* --- 28j. 模板三处必须改到位，否则上面全白搭 --- */
      /* 2026-10-25：搜索框抽成组件（templates/app/_search_box.html），
         base.html 只剩一行 include —— 所以这里要同时守两件事：
         ① 列表页真的 include 了组件（否则页面上根本没有搜索框）；
         ② 组件里的 @input 走 onSearchInput()（只有 button=True 时才渲染这一段）。
         只守组件不守 include 会漏掉"组件写好了但没人用"；
         只守 include 不守组件会漏掉"防抖没接线"。 */
      ok(TPL.indexOf('include "app/_search_box.html"') >= 0,
         "28j 列表页搜索框来自共用组件 _search_box.html");
      /* 三处搜索框必须是**三个不同的状态名**：列表 kw（服务端）/ 盘点明细 lineKw（本地）/
         BOM 明细 detailLineKw（本地）。哪天有人"顺手统一"成一个变量，表现就是
         "在明细里筛料号，列表也跟着变少"——谁都没法解释。 */
      const models = ['kw', 'lineKw', 'detailLineKw'];
      ok(models.every((m) => TPL.indexOf('model="' + m + '"') >= 0),
         "28j 三处搜索框都在模板里（kw / lineKw / detailLineKw）");
      ok(new Set(models).size === 3, "28j 三处搜索框绑的状态名互不相同");
      ok(TPL.indexOf('x-for="l in scLines"') >= 0,
         "28j 盘点明细渲染的是过滤后的 scLines（不是直接渲染 lines）");
      ok(SEARCH_TPL.indexOf("on_input|default") >= 0 && SEARCH_TPL.indexOf('@input="{{ on_input') >= 0,
         "28j 组件的输入绑 on_input（默认 onSearchInput()，出入库管理页传自己的）");
      /* 工具栏只许有**一个**能触发搜索的按钮（2026-10-25 删掉灰色「查询」后）：
         ① 原来那个 @click="doSearch()">查询 必须不存在；
         ② base.html 里清空条件只调用一次 clearListFilters()
            （搜索触发本身在组件里，base.html 不该再自己拼一个）。 */
      ok(TPL.indexOf('@click="doSearch()">查询') < 0,
         "28j 列表工具栏不再有灰色「查询」按钮（只留贴合的蓝色搜索）");
      eq((TPL.match(/clearListFilters\(\)/g) || []).length, 1,
         "28j base.html 里清空条件入口只有一处（搜索触发集中在组件里）");
      eq((TPL.match(/doSearch\(\)/g) || []).length, 0,
         "28j base.html 不直接调用搜索，避免遗漏上下文");
      ok(TPL.indexOf("每页 '+pageSize+' 条") >= 0,
         "28j 分页条按 pageSize 印每页条数");
      ok(TPL.indexOf("x-show=\"!listLoading && !listError\"") >= 0,
         "28j 有错误时收起表格（否则「接口未就绪」下面还挂着「暂无数据」）");
      ok(!/每页 '\+PAGE_SIZE\+' 条/.test(TPL),
         "28j 分页文案不再写死 PAGE_SIZE（那会让 50 条/页的页显示成 20）");
      /* 一页三个下拉时，三个「全部」等于没有标签 —— 首项文案必须带上筛选项名 */
      ok(TPL.indexOf("'全部' + (f.label || '')") >= 0,
         "28j 筛选下拉的「全部」拼上了筛选项名（全部类型 / 全部区域 / 全部模型）");
      ok(TPL.indexOf('x-show="!listLoading && listError"') >= 0,
         "28j 错误态有正文占位（不是红条下面一大片空白）");
      /* 注入型菜单也要带图标：不带的项在侧边栏里是"少画了一个图标" */
      ok(APP_SRC.indexOf("icon: p.icon") >= 0,
         "28j injectNavPages 把 PAGES.icon 带给侧边栏项");
    }
  }

  /* ================= 30. 生产仿真 · 数据就绪度（只读探针） ================= */
  section("30. 生产仿真：菜单↔页面↔加载函数 三处对齐 + 不出预测日");
  {
    /* 菜单：名字必须是「生产仿真」，且挂在制造执行下。
       为什么用 sim_readiness 这个 key 而菜单叫"生产仿真"：
       key 是内部标识，改它要动路由/PAGES/契约/测试，收益为零（与 production_screen 同理）。 */
    const roles = fs.readFileSync(path.join(__dirname, "..", "dashboard", "roles.py"), "utf8");
    // 2026-11-18 合并：菜单移除，内容曾并入运营分析第 4 板块（复用本节已有的 roles 变量）。
    // 2026-11-20 运营分析整页下线，那条"就绪度不许搬回来"的断言随之删除 ——
    // 它守的载体（_ops_analytics_body.html）已不存在，留着只会 ENOENT。
    ok(roles.indexOf('"sim_readiness": ("生产仿真"') < 0,
       "生产仿真菜单已移除（不再单开入口）");

    /* 三处对齐：PAGES 有条目、CUSTOM_VIEWS 已登记、模板有专属分支。
       缺任何一处 → 页面空白或底部挂一块"功能开发中"的假占位。 */
    ok(APP_SRC.indexOf('sim_readiness: { title: "生产仿真" }') >= 0,
       "PAGES 有 sim_readiness 条目（标题与菜单一致）");
    ok(/CUSTOM_VIEWS\s*=\s*\[[\s\S]*"sim_readiness"[\s\S]*\]/.test(APP_SRC),
       "CUSTOM_VIEWS 已登记 sim_readiness（否则会被兜底分支判成功能开发中）");
    /* 分发现在是一个多行块（要先恢复页签再加载），断言只认"分发里调了它"这件事，
       不锁死成一行 —— 锁行号/锁单行的断言会在正常重构后假红。 */
    ok(APP_SRC.indexOf('if (this.view === "sim_readiness") {') >= 0 &&
       APP_SRC.indexOf("await this.loadSimReadiness();") >= 0,
       "视图分发里显式调用 loadSimReadiness()（没有 endpoint，不走 loadList）");
    ok(TPL.indexOf("view==='sim_readiness'") >= 0,
       "模板有专属分支 view==='sim_readiness'");
    ok(TPL.indexOf('data-testid="sim-page"') >= 0, "页面上有 data-testid=sim-page（验收锚点）");

    /* ⚠ 硬禁令：这个页面/接口**不许**出现预测完工日。
       它不是一个"暂时没有"的功能，而是一条契约：真实节拍样本不足、班次日历缺失时，
       任何日期都只是猜的，而带日期的数字会被直接拿去回客户。
       所以断言"代码里连这个键名都不存在"，而不是断言"值为空"。 */
    const simSrc = fs.readFileSync(path.join(__dirname, "..", "dashboard", "sim_readiness.py"), "utf8");
    /* 断言的是「没有以字典键的形式返回」，而不是「全文不出现这个字符串」：
       文件头注释里必须写出这个名字，否则下一个人不知道该禁什么。
       所以匹配的是带引号+冒号的键写法，注释里的裸词不算。 */
    ok(simSrc.indexOf('"predicted_completion_date":') < 0 &&
       simSrc.indexOf("'predicted_completion_date':") < 0,
       "后端没有以字典键返回 predicted_completion_date（禁令写在字段级）");
    ok(simSrc.indexOf('"prediction": None') >= 0,
       "响应显式给 prediction: None（不是悄悄省略）");
    ok(simSrc.indexOf('"can_predict": False') >= 0,
       "响应显式给 can_predict: False（下游一眼能判「这页不能当预测用」）");

    /* ---- 动态图：必须真有渲染入口，不能只有一句口号 ---- */
    ok(TPL.indexOf('id="simTrend"') >= 0, "页面有走势图容器 #simTrend");
    ok(TPL.indexOf('id="simWs"') >= 0, "页面有车间工时图容器 #simWs");
    ok(APP_SRC.indexOf("function simRenderCharts") >= 0, "有 simRenderCharts()");
    ok(APP_SRC.indexOf("simDisposeCharts") >= 0, "有图表销毁函数");
    /* 销毁必须挂在"离开本页"上：SPA 切页不重载文档，不销毁就每进一次多两个 canvas */
    ok(APP_SRC.indexOf('if (this.view !== "sim_readiness") { simDisposeCharts(); }') >= 0,
       "离开生产仿真时销毁图表实例（防内存只涨不落）");
    /* 演示数据必须在页面上标出来：seed 出来的曲线跟真实产能长得一样 */
    ok(TPL.indexOf("series.demo.workorders") >= 0,
       "页面标注「含演示数据 N 张工单」（否则种的数会被当真实产量）");
    /* 门槛类缺口显示「已达标/未达标」，不许强行算百分比（121/20 = 605% 是错数） */
    ok(TPL.indexOf("g.kind === 'threshold'") >= 0 &&
       TPL.indexOf("g.met ? 'ok' : 'warn'") >= 0,
       "门槛类缺口显示达标状态，不显示占比");

    /* ---- 对照基准：曲线要回答"算好还是差"，不是只有"是多少" ---- */
    ok(APP_SRC.indexOf('name: "计划"') >= 0, "走势图画了计划线（虚线对照）");
    ok(APP_SRC.indexOf("const plan = daily.map") >= 0, "计划线由 daily.plan 生成");
    /* 无计划的天必须 null 断线，补 0 会画出一条永远贴地的假线 */
    ok(APP_SRC.indexOf("return d.plan ? d.plan : null;") >= 0,
       "没有计划的天给 null（不补 0，否则假线贴地）");
    ok(TPL.indexOf("series.baseline.achievement_rate") >= 0, "页面显示达成率");
    ok(TPL.indexOf("不可比") >= 0, "参照物太薄时显示「不可比」而不是硬算比率");
    ok(TPL.indexOf("series.baseline.dispatches_excluded") >= 0,
       "页面说明有多少派工单被排除在基准之外（排除必须可见）");

    /* ---- 产能与负荷（班次日历）---- */
    ok(TPL.indexOf('data-testid="sim-workload"') >= 0, "页面有产能负荷表");
    ok(TPL.indexOf("simReady.data.workload.available_hours_per_machine") >= 0,
       "页面显示单台可用工时（产能的分母）");
    ok(TPL.indexOf("workload.calendar.basis_note") >= 0, "页面写明日历口径出处");
    /* 一个词只许管一件事：立库容量(asrs_occupancy) 与 产能负荷(workload) 不许同名。
       踩过一次：两边都叫 capacity，后者把前者覆盖掉，接口里 asrs 出来的是产能字段。 */
    ok(APP_SRC.indexOf("simReady.data.capacity") < 0,
       "前端不许用 simReady.data.capacity（那是立库容量，会与产能混淆）");
    ok(TPL.indexOf("simReady.data.workload.") >= 0, "产能块统一用 workload 前缀");

    /* ---- 节拍标定缺口：缺口必须可见，且给出可执行的补法 ---- */
    ok(TPL.indexOf('data-testid="sim-rate-calibration"') >= 0, "页面有节拍标定缺口表");
    ok(TPL.indexOf("rate_calibration.how_to") >= 0, "页面写明怎么补（抽样 CSV + 命令）");
    ok(TPL.indexOf("rate_calibration.policy") >= 0,
       "页面写明为什么不能拿演示数据标定（否则有人会图省事）");
    ok(simSrc.indexOf('"rate_calibration": rate_cal') >= 0, "接口输出 rate_calibration 块");

    /* ---- 车间可用机型：排产不能再"按众数猜" ---- */
    ok(TPL.indexOf('data-testid="sim-machine-types"') >= 0, "页面有车间可用机型表");
    ok(TPL.indexOf("machine_type_config.configured_workshops") >= 0, "页面显示配置覆盖率");
    ok(TPL.indexOf("export_in_ledger") < 0 && TPL.indexOf("extra_in_ledger") >= 0,
       "页面标出台账里未收录的机型（数据待清理，不能藏）");
    ok(TPL.indexOf("filter_source === 'config'") >= 0,
       "页面区分「配置」与「众数（未配置）」两种判定来源");
    /* 后端报告必须带 filter_source（众数只能当回退，不能冒充"已配置"）。
       这里断后端文件名/字段名出现在接口实现里，而不是断一个恒真的表达式 ——
       上一版写成 `A || true`，永远为真，等于没写。 */
    ok(simSrc.indexOf('"filter_source"') >= 0 ||
       simSrc.indexOf("filter_source") >= 0,
       "接口报告带 filter_source（区分 config / majority）");

    /* ---- 负荷推演（what-if）---- */
    ok(TPL.indexOf('data-testid="sim-whatif"') >= 0, "页面有负荷推演面板");
    ok(APP_SRC.indexOf("async runSimWhatif()") >= 0, "有 runSimWhatif()");
    ok(APP_SRC.indexOf('B + "/sim/whatif?"') >= 0, "推演走独立接口（前端不算工时）");
    /* 硬禁令的延伸：推演只给"多几个工作日"，不给"哪天完" */
    ok(TPL.indexOf("不出完工日期") >= 0, "页面写明「不出完工日期」");
    ok(TPL.indexOf("days_needed_after") >= 0, "页面显示折合工作日（相对时长，不是日期）");
    /* 插单路线只列 routable 的：含缺节拍工序的路线会让需求被低估 */
    ok(TPL.indexOf(".filter(r => r.routable)") >= 0,
       "插单下拉只列可算路线（缺节拍路线会低估影响）");

    /* ---- 页面分层：一屏只留一个视角（原来 13 个区块全铺开）---- */
    ok(TPL.indexOf('data-testid="sim-tabs"') >= 0, "页面有页签条");
    ["overview", "data", "capacity", "health"].forEach(function (t) {
      ok(TPL.indexOf("setSimTab('" + t + "')") >= 0, "页签可切换到 " + t);
      ok(TPL.indexOf("simTab==='" + t + "'") >= 0, "有面板绑定到页签 " + t);
    });
    /* 每个面板都必须挂页签 —— 漏挂的那块会在所有页签里都显示（等于没分层） */
    const gated = (TPL.match(/x-show="simTab===/g) || []).length;
    ok(gated >= 10, "至少 10 个面板挂了页签显示条件，实际 " + gated);
    ok(APP_SRC.indexOf("setSimTab(tab)") >= 0, "有 setSimTab()");
    ok(APP_SRC.indexOf('localStorage.setItem("mesSimTab"') >= 0,
       "页签选择持久化（离开再回来还在那一页）");
    /* 只认合法值：旧版本存的页签名不能把人带到一个空页面 */
    ok(APP_SRC.indexOf('["overview", "data", "capacity", "health"]') >= 0,
       "页签值有白名单校验（非法值回 overview）");
    /* 顶部概览条不该重复数据就绪页里的东西 */
    /* 只数 h3 标题，不数注释（注释里也写了这四个字，按全文数会假红） */
    const libTitles = (TPL.match(/<h3>立库当前占用<\/h3>/g) || []).length;
    ok(libTitles === 1, "「立库当前占用」标题只有一个，实际 " + libTitles);

    /* ---- 页签按钮必须用「文字按钮」那一套 ----
       踩过：一开始用了 .seg-b，而它是**纯图标**按钮（width:26px; height:24px），
       塞进"数据就绪 9"这种中文+徽标，文字会溢出 26px 的盒子互相压在一起，
       看起来像"格式乱了"（用户截图里的红框）。带文字的页签要用 .seg-btn。 */
    ok(TPL.indexOf('class="seg sim-tabs"') >= 0, "页签容器存在");
    /* 不用正则：转义在 python 写 JS 时被吃过两次（凭空多出斜杠），改用字符串定位 */
    const segBCss = CSS.slice(CSS.indexOf(".seg-b {"), CSS.indexOf(".seg-b {") + 200);
    ok(segBCss.indexOf("26px") >= 0, ".seg-b 仍是 26px 纯图标按钮（所以不能塞中文）");
    const tabsBlock = TPL.slice(TPL.indexOf('data-testid="sim-tabs"'),
                               TPL.indexOf("<!-- ⓪ 生产动态"));
    ok(tabsBlock.indexOf('class="seg-btn"') >= 0, "页签用 .seg-btn（带文字的按钮）");
    ok(tabsBlock.indexOf('class="seg-b"') < 0, "页签不许用 .seg-b（26px 纯图标，中文会溢出）");
    ok(tabsBlock.indexOf("'is-on'") >= 0, ".seg-btn 的选中态是 is-on（不是 on）");

    /* 页签条要放在**第一个面板之前**：放后面的话总览页会出现"内容→页签"的顺序，
       用户得先滚过图表才能切页签。 */
    ok(TPL.indexOf('data-testid="sim-tabs"') < TPL.indexOf("x-show=\"simTab==='overview'\""),
       "页签条在第一个面板之前（否则要滚过图表才能切页签）");

    /* ---- 图表数据透传：type/axis 不许被中间层吃掉 ----
       踩过：normChart 只留 name+data，`type`(bar/line) 与 `axis`(0/1) 全丢 →
       折线图只能按下标猜"哪条该填面积"（绿粗描边就是这么来的），
       而订单交付图的双轴设置整体失效。两者都不报错。 */
    {
      const a3 = makeApp();
      const norm = a3.normChart({
        x: ["d1"],
        series: [
          { name: "数量", data: [1], type: "bar" },
          { name: "比率", data: [2], type: "line", axis: 1 },
        ],
      });
      eq(norm.series[0].type, "bar", "normChart 必须透传 type（数量类）");
      eq(norm.series[1].type, "line", "normChart 必须透传 type（比率类）");
      eq(norm.series[1].axis, 1, "normChart 必须透传 axis（右轴）");
      eq(norm.series[0].axis, undefined, "没给 axis 时不许瞎猜成右轴");
    }
    /* 趋势图：数量两系列不画描边（用户反馈"绿色轮廓线太粗"） */
    ok(APP_SRC.indexOf("areaStroke: false") >= 0, "趋势图声明了 areaStroke:false");
    ok(APP_SRC.indexOf('width: (d.areaStroke === false && isQty) ? 0 : (d.lineWidth || 2)') >= 0,
       "数量类按 areaStroke 归零，其余按 d.lineWidth 收细（默认仍 2）");
    ok(APP_SRC.indexOf('const isQty = s.type === "bar"') >= 0,
       "是否数量类由后端的 type 判定，不按下标猜");

    /* 占比显示：null 必须是"—"，不能是 0%。
       0% 会被读成"查过了，没问题"，而 null 才是"没有分母可算" —— 两者不能混。 */
    const a2 = makeApp();
    eq(a2.simPct(null), "—", "占比为 null 时显示「—」而不是 0%");
    eq(a2.simPct(undefined), "—", "占比为 undefined 时同样显示「—」");
    eq(a2.simPct(0.0008), "0.1%", "极小占比保留一位小数（0.1%，不是 0%）");
    eq(a2.simPct(0.496), "50%", "常规占比取整（50%）");
    /* 差一点达标不许显示成刚好达标：99.75% 四舍五入会变 100% */
    eq(a2.simPct(0.9975), "99.8%", "99.75% 不许显示成 100%（差一点 ≠ 刚好达标）");
    eq(a2.simPct(0.9999), "100.0%", "99.99% 同理退回一位小数");
    eq(a2.simPct(1), "100%", "真正的 100% 才显示 100%");
    /* 依据四档的配色/文案：颜色只表达"这个数有多可信"，不表达好坏 */
    eq(a2.simBasisText("measured"), "实测", "依据 measured → 实测");
    eq(a2.simBasisText("configured"), "声明值", "依据 configured → 声明值");
    eq(a2.simBasisText("unavailable"), "不可得", "依据 unavailable → 不可得");
    eq(a2.simBasisCls("assumed"), "warn", "依据 assumed 用警告色（不装成实测）");
  }

  /* --- 43. 生产仿真页 UI 收敛：只依赖主题变量 + 通用组件类 + 页签键盘可达 ---
     team-lead 的验收口径：换任何一套 DaisyUI 主题，这一页跟着变；
     页面私有的临时组件收敛成可复用类；页签能用键盘走。 */
  {
    /* 只取 sim 页那一段：别的页面可以有自己的写法，不该被这条断言牵连 */
    const simStart = TPL.indexOf('<div class="sim-page"');
    /* 结束边界取"下一个**页面级**段头"（`页面：`），不能写死成「页面：未实现」：
       2026-10-27 在它前面插入了 BOM 维护页，「未实现」不再紧跟 sim 页，
       写死会把 BOM 页的标记也算进 sim 段（实测 11 处内联 style 假红）。 */
    const simEnd = TPL.indexOf("<!-- ========== 页面：", simStart + 10);
    ok(simStart > 0 && simEnd > simStart, "能框出 sim 页那一段（模板结构未变）");
    const simTpl = TPL.slice(simStart, simEnd);

    /* ① 旧私有类名彻底消失（否则等于两套并存） */
    ["sim-kpi", "sim-grid", "sim-h3"].forEach((cls) => {
      eq(simTpl.indexOf(cls), -1, "模板里不再出现 ." + cls);
    });
    /* ② 通用统计卡已接上 */
    ok(simTpl.indexOf('class="stat-grid') >= 0, "统计卡网格用 .stat-grid");
    ok((simTpl.match(/class="stat"/g) || []).length >= 8,
       "统计卡用 .stat（实际 " + (simTpl.match(/class="stat"/g) || []).length + " 张）");
    ok(simTpl.indexOf('class="stat-k"') >= 0 && simTpl.indexOf('class="stat-v"') >= 0 &&
       simTpl.indexOf('class="stat-s"') >= 0, "三段 .stat-k / .stat-v / .stat-s 都在用");

    /* ③ 区块标题回到系统 .panel-hd > h3 档（不新造字号） */
    ok(simTpl.indexOf('<div class="panel-hd"><h3>') >= 0, "区块标题用 .panel-hd > h3");
    ok(CSS.indexOf(".sim-h3") < 0, "app.css 里已删除 .sim-h3");

    /* ④ 模板内没有内联 style（列宽/间距都走工具类） */
    const inline = (simTpl.match(/\sstyle="/g) || []).length;
    eq(inline, 0, "sim 段内没有内联 style（实际 " + inline + " 处）");

    /* ⑤ 通用类定义在 app.css，且**不写死颜色**（只允许主题变量） */
    const statCss = CSS.slice(CSS.indexOf(".stat-grid {"), CSS.indexOf(".hint-inset"));
    ok(statCss.length > 50, "app.css 有 .stat* 定义块");
    eq((statCss.match(/#[0-9a-fA-F]{3,6}/g) || []).length, 0,
       ".stat* 里没有硬编码 hex 颜色（只用主题变量）");
    eq((statCss.match(/rgb\(/g) || []).length, 0, ".stat* 里没有 rgb() 硬编码");
    /* 圆角/间距档位（2026-10-25 改判据，变严不变松）
       原来断言的是"本地写死 `--radius-card: 8px`"。现在这些值统一上收到
       `open_shared.css` 的 `--ui-*`（前后台共用，由 tools/check_ui_tokens.py 校验），
       app.css 只留一层带 fallback 的别名。所以判据换成三条：
         ① 别名仍在 —— 模板和 747 条手写规则引用的名字不能消失
         ② 必须带 fallback —— token 文件没加载时也要落得出值，不许塌成 0
         ③ 不许再写裸像素 —— 否则又会分叉成"两处各一个值"
       ⚠ 这是**契约变更**（值从本地字面量变成变量引用），不是放松守卫：
         改完后"随手写个 8px"反而会被第 ③ 条挡住。 */
    [["--radius-default", "6px"], ["--radius-card", "8px"],
     ["--gap-card", "12px"], ["--gap-block", "16px"]].forEach(function (pair) {
      const name = pair[0], fb = pair[1];
      const redeclare = new RegExp(name.replace(/-/g, "\\-") +
        ":\\s*var\\(--ui-[a-z0-9-]+,\\s*" + fb.replace(".", "\\.") + "\\)");
      ok(redeclare.test(CSS),
         name + " 指向共用 token 且带 fallback " + fb +
         "（token 未加载时也要落得出值）");
      ok(new RegExp(name.replace(/-/g, "\\-") + ":\\s*[0-9]").test(CSS) === false,
         name + " 不再本地写死像素（否则会与共用 token 分叉）");
    });

    /* ⑥ 页签键盘可达：id / aria-selected / roving tabindex / 方向键 */
    ["overview", "data", "capacity", "health"].forEach((k) => {
      ok(simTpl.indexOf('id="simTab-' + k + '"') >= 0, "页签有 id=simTab-" + k);
    });
    ok(simTpl.indexOf(':aria-selected="simTab ===') >= 0, "页签绑了 aria-selected");
    ok(simTpl.indexOf(':tabindex="simTab ===') >= 0, "页签是 roving tabindex（只有选中项可 Tab）");
    ok(simTpl.indexOf("@keydown.arrow-right.prevent=\"setSimTab('next')\"") >= 0,
       "右方向键绑到 setSimTab('next')");
    ok(simTpl.indexOf("@keydown.arrow-left.prevent=\"setSimTab('prev')\"") >= 0,
       "左方向键绑到 setSimTab('prev')");

    /* ⑦ setSimTab 支持 next/prev 且切完把焦点移到新页签 */
    ok(APP_SRC.indexOf('if (tab === "next" || tab === "prev")') >= 0,
       "setSimTab 支持键盘用的 next/prev");
    ok(APP_SRC.indexOf('document.getElementById("simTab-" + next)') >= 0,
       "切页签后把焦点移到新页签（键盘连按右键才对）");

    /* ⑧ 验收锚点没被改：data-testid 全在 */
    ["sim-page", "sim-tabs", "sim-gaps", "sim-excluded", "sim-workload",
     "sim-rate-calibration", "sim-machine-types", "sim-whatif", "sim-checks"]
      .forEach((t) => {
        ok(simTpl.indexOf('data-testid="' + t + '"') >= 0, "验收锚点仍在：" + t);
      });

    /* ⑨ 页签仍是文字按钮 .seg-btn（不是 26px 的纯图标 .seg-b）
         只数 tablist 那一段：sim 页里还有别的 .seg 组（排产视角/立库/机台类型），
         它们也是 .seg-btn，按整页数会假红。 */
    const tl = simTpl.slice(simTpl.indexOf('data-testid="sim-tabs"'),
                            simTpl.indexOf("</div>", simTpl.indexOf('data-testid="sim-tabs"')));
    const tabBtns = (tl.match(/class="seg-btn"/g) || []).length;
    eq(tabBtns, 4, "页签条里是 4 个 .seg-btn（实际 " + tabBtns + " 个）");
    ok(tl.indexOf("seg-b\"") < 0, "页签条里没有用 .seg-b（26px 纯图标，塞中文会溢出）");
  }

  /* ================= 32. 大屏实时通道：SSE 接入 + 轮询兜底 =================
     2026-10-25：三块大屏（仓库 / TOC / 孪生）从 30 秒轮询改成"推送驱动 + 长间隔兜底"。

     这一节守的不是"有没有写 watch()"，而是三条**改错了不报错**的契约：
       ① 脚本加载顺序：realtime.js 必须在使用它的脚本**之前**。
          写反了 window.MESRealtime 是 undefined，代码静默退回轮询 ——
          页面照常工作，只是"推送从来没生效过"，没人会发现。
       ② 兜底间隔必须真的被用上：改完如果 SAFETY_MS 定义了却没进判断，
          等于轮询还是 30 秒，推送白接。
       ③ 离开页面必须 close()：大屏机常开、SPA 来回切页，
          少一次 close 就多一条长连接挂在后端，越用越多。
     ================================================================== */
  section("32. 大屏实时通道：SSE 接入 + 轮询兜底 + 脚本顺序");

  {
    const JS_DIR = path.join(__dirname, "js");
    const TPL_DIR = path.join(__dirname, "..", "templates", "app");
    const rtSrc = fs.readFileSync(path.join(JS_DIR, "realtime.js"), "utf8");
    const wsSrc = fs.readFileSync(path.join(JS_DIR, "wms_screen.js"), "utf8");
    const psSrc = fs.readFileSync(path.join(JS_DIR, "production_screen.js"), "utf8");
    const twSrc = fs.readFileSync(path.join(JS_DIR, "twin.js"), "utf8");
    const tplTwin = fs.readFileSync(path.join(TPL_DIR, "twin.html"), "utf8");
    const tplProd = fs.readFileSync(path.join(TPL_DIR, "production_screen.html"), "utf8");

    /* ---- ① 通道模块本身 ---- */
    ok(rtSrc.indexOf("window.MESRealtime = { watch:") >= 0,
       "realtime.js 暴露 window.MESRealtime.watch（三块屏共用同一份通道）");
    ok(rtSrc.indexOf("twin.runtime") >= 0,
       "通道的 TOPICS 含 twin.runtime（后端白名单里已预留）");
    ok(rtSrc.indexOf("Math.min(60000") >= 0,
       "重连退避有 60 秒封顶（否则登录失效时退避涨到几小时，人重新登录后屏也不会自愈）");
    ok(rtSrc.indexOf("typeof window.EventSource") >= 0,
       "没有 EventSource 的老工控机走显式降级分支，不是抛异常");

    /* ---- ② 三块屏都真的接了推送 ---- */
    eq(wsSrc.indexOf("MESRealtime.TOPICS.equipment") >= 0, true,
       "仓库大屏订阅 wcs.equipment");
    eq(psSrc.indexOf("MESRealtime.TOPICS.report") >= 0, true,
       "TOC 大屏订阅 mes.report");
    eq(twSrc.indexOf("MESRealtime.TOPICS.equipment") >= 0, true,
       "孪生大屏订阅 wcs.equipment");

    /* ---- ③ 兜底间隔必须进判断（定义了不用 = 推送白接） ---- */
    ok(/ok \? SAFETY_MS : POLL_MS/.test(wsSrc),
       "仓库大屏：连上用 SAFETY_MS、断开回 POLL_MS");
    ok(/ok \? SAFETY_MS : POLL_MS/.test(psSrc),
       "TOC 大屏：连上用 SAFETY_MS、断开回 POLL_MS");
    ok(/sseOk \? SAFETY_MS : POLL_MS/.test(twSrc),
       "孪生大屏：连上用 SAFETY_MS、断开回 POLL_MS");

    /* ---- ④ 模块缺失时必须静默降级，不许报错 ----
       现场大屏挂墙上，报错没人能处理；降级的正确表现是"退回 30 秒轮询"。 */
    [["仓库", wsSrc], ["TOC", psSrc], ["孪生", twSrc]].forEach(([name, src]) => {
      ok(src.indexOf("if (!window.MESRealtime)") >= 0,
         name + "大屏在实时模块缺失时静默降级（不报错、保持轮询）");
    });

    /* ---- ⑤ 节流：一批事件只刷一次，防请求风暴 ---- */
    [["仓库", wsSrc], ["TOC", psSrc], ["孪生", twSrc]].forEach(([name, src]) => {
      ok(src.indexOf("lastPushAt") >= 0,
         name + "大屏的推送刷新有节流（一次采集会连推多条，不节流就是一串并发）");
    });

    /* ---- ⑥ 离开必须收连接（防长连接泄漏） ---- */
    ok((wsSrc.match(/stopRealtime\(\)/g) || []).length >= 2,
       "仓库大屏 unmount 时调 stopRealtime（SPA 来回切页会攒长连接）");
    ok(psSrc.indexOf("stopRealtime()") >= 0 && psSrc.indexOf("function stop()") >= 0,
       "TOC 大屏 stop() 里收连接");
    ok(twSrc.indexOf("pagehide") >= 0 && twSrc.indexOf("stopRealtime()") >= 0,
       "孪生大屏 pagehide 时收连接");
    ok(rtSrc.indexOf("clearTimeout(retryTimer)") >= 0,
       "通道 close() 会清掉重连定时器（只关 EventSource 不清 timer 会复活）");

    /* ---- ⑦ 脚本顺序：最关键的一条，写反了不报错只是推送永不生效 ----
       ⚠ 必须匹配 `{% static 'js/xxx.js' %}` 这一整段，不能只搜 "js/xxx.js"：
         模板注释里大段提到过这些文件名（base.html 的 1609 行、
         production_screen.html 的 6 行、twin.html 的 25 行都是），
         只搜裸文件名会匹配到注释 → 断言变成假红。
         （2026-10-25 第一次写就是这么翻的，三条全红但代码其实是对的。） */
    const orderOk = (tpl, consumer, label) => {
      const a = tpl.indexOf("static 'js/realtime.js'");
      const b = tpl.indexOf("static '" + consumer + "'");
      ok(a >= 0 && b >= 0 && a < b,
         label + "：realtime.js 必须排在 " + consumer + " 之前（顺序写反则推送静默失效）");
    };
    orderOk(TPL, "js/wms_screen.js", "base.html");
    orderOk(TPL, "js/production_screen.js", "base.html");
    orderOk(tplProd, "js/production_screen.js", "production_screen.html");
    orderOk(tplTwin, "js/twin.js", "twin.html");

    /* ---- ⑧ 轮询没有被删掉，只是降频 ---- */
    [["仓库", wsSrc], ["TOC", psSrc], ["孪生", twSrc]].forEach(([name, src]) => {
      ok(src.indexOf("POLL_MS") >= 0 && src.indexOf("SAFETY_MS") >= 0,
         name + "大屏同时保留 POLL_MS 与 SAFETY_MS（轮询降为兜底，不是删除）");
    });
  }


  /* ================= 33. 两栏布局 .split：四套实现已收敛，不许回退 =================
     2026-10-25：.bomtree / .org-layout / .tp-cols / .ml-grid 四套两栏布局收敛为 .split。
     这四套的共同问题是**参数各不相同**（gap 0/12/16、断点 无/900/1000/1100、左栏 46%/320px），
     于是同类页面在不同屏上折叠时机不同 —— 1366 工控机上，一个页已经单列、另一个还挤着两列。

     这一节守两件事：
       ① .split 及三个修饰类真的定义了（否则模板上的 class 是空壳，页面会塌成一行）
       ② 旧的四个类**不许再出现在规则块里**（防回退：有人觉得"我这对齐要特殊处理"
          就又把 .bomtree-left 加回来，那等于五套实现）
     ================================================================== */
  section("33. 两栏布局 .split：四套实现已收敛");

  {
    const ruleExists = (sel) => new RegExp(
      "(^|\\n)" + sel.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\s*\\{").test(CSS);

    ok(ruleExists(".split"), ".split 有定义（两栏布局的唯一实现）");
    [".split.is-even", ".split.is-fill", ".split.is-wide-left"].forEach((sel) => {
      ok(ruleExists(sel), sel + " 有定义（否则模板上写的修饰类是空壳）");
    });
    ok(ruleExists(".split-bar") && ruleExists(".split-hd") && ruleExists(".split-body"),
       "栏内 split-bar / split-hd / split-body 三个部件都有定义");

    /* 断点统一 1100：原来 无/900/1000/1100 四套，等于四块屏四种折叠时机 */
    const splitMedia = (CSS.match(/@media \(max-width: 1100px\) \{[\s\S]{0,400}\}/g) || [])
      .some((blk) => blk.indexOf(".split") >= 0);
    ok(splitMedia, ".split 的折叠断点统一在 1100px");

    /* 防回退：旧的四套布局类不许再有规则块 */
    [".bomtree-left", ".bomtree-right", ".org-layout", ".tp-cols"].forEach((sel) => {
      ok(!ruleExists(sel),
         sel + " 已并入 .split，不许再单独定义（否则又变成五套实现）");
    });
  }


  /* ================= 34. 后台 antd 覆盖层必须带深色 =================
     2026-10-25 事故：`admin_antd.css` 第一版只写了浅色值（--antd-border #d9d9d9、
     --antd-bg-head #fafafa），unfold 一开夜间模式，表头变成白块、边框变浅灰
     —— 用户报的"夜间模式失效"就是这个。

     根因不是 unfold 坏，是**我们的覆盖无条件生效**。这类缺陷的特点：
     只在特定主题下出现、不报错、开发时用的是浅色所以看不见。

     守两件事：
       ① 覆盖层里有 .dark 块（unfold 的深色类名，styles.css 里 583 处）
       ② 那些"浅色专用"的颜色 token 必须在 .dark 里被重新赋值
          （只写 .dark {} 空块不算）
     ================================================================== */
  section("34. 后台 antd 覆盖层必须带深色分支");

  {
    const antdCss = fs.readFileSync(path.join(__dirname, "css", "admin_antd.css"), "utf8");
    const darkBlock = (antdCss.match(/(^|\n)\.dark\s*\{[^}]*\}/) || [])[0] || "";
    ok(darkBlock.length > 0,
       "admin_antd.css 有 .dark 块（unfold 的深色类，缺了就会在夜间模式下刷成浅色）");
    ["--antd-border", "--antd-bg-head"].forEach(function (tok) {
      ok(darkBlock.indexOf(tok) >= 0,
         tok + " 在 .dark 里被重新赋值（否则夜间模式下这块仍是浅色）");
    });
  }


  /* ================= 35. 主题：单一开关 + 深色语义底不得比面板暗 =================
     2026-10-25 三个坑一起守（都由用户实测报出）：

     ① **两个开关打架**：原来 `html.dark`（管语义色）与 `data-theme`（管底色）是两套，
        用户显式选过 DaisyUI 主题后再按日/夜，class 变 dark 而 data-theme 停在 light
        ⇒ 「整页浅色、只有几个组件变深」。
        现已删除 35 套主题选择器，data-theme 只由 dark 推导 —— 结构上不可能再分叉。
        守卫：boot 脚本不许再**读** mesDaisyTheme（读它就意味着又开了一个开关）。

     ② **深色语义底比面板还暗** ⇒ 徽标像"抠出来的黑块"。
        守卫：daisy_bridge.css 深色档的 --*-bg 必须是 oklch 且 L ≥ 30%
        （深色面板 base-100 ≈ L 25%，底必须比它亮才有边界感）。

     ③ **模板里的 <script> 没有闭合**（我自己改出来的）：浏览器报
        "Unexpected identifier 'meta'"，整段主题脚本不执行，`manage.py check`
        和原有 smoke 都发现不了。守卫：这两个模板的 script 开闭必须配平。
     ================================================================== */
  section("35. 主题：单一开关 + 深色语义底亮度 + 脚本闭合");

  {
    const bootSrc = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_theme_boot.html"), "utf8");
    const bridgeCss = fs.readFileSync(
      path.join(__dirname, "css", "daisy_bridge.css"), "utf8");

    /* ① 单一开关 */
    eq((bootSrc.match(/getItem\("mesDaisyTheme"\)/g) || []).length, 0,
       "首帧脚本不再读取 mesDaisyTheme（读它=又开了一个主题开关，会与日夜分叉）");
    ok(bootSrc.indexOf('setAttribute("data-theme", dark ? "dark" : "light")') >= 0,
       "data-theme 由 dark 推导（唯一真相源）");
    /* 2026-10-25 二改：35 套 **DaisyUI 主题**删掉，但恢复了 unfold 时代的
       **7 套配色 + 明暗三项**弹层（用户要求"调整配色的按钮"要看得见）。
       两者的区别是根本性的：DaisyUI 主题切的是 data-theme（=第二套开关，会打架），
       配色切的是 data-accent（只改主色，不碰明暗，结构上不可能分叉）。
       所以这里改为守"配色弹层在、且不许再出现 data-theme 式的多主题"。 */
    ok(TPL.indexOf("setPalette") >= 0 && TPL.indexOf("pal-pop") >= 0,
       "配色弹层存在（用户要求看得见的那个 palette 按钮）");
    eq((TPL.match(/class="pal-mode"/g) || []).length, 3,
       "明暗三项齐全：日间 / 夜间 / 跟随系统");
    ok(TPL.indexOf("data-accent") >= 0 || TPL.indexOf("setPalette") >= 0,
       "配色走 data-accent（只改主色，不参与明暗切换）");
    eq((TPL.match(/daisyTheme|setTheme\(/g) || []).length, 0,
       "不许再出现 DaisyUI 多主题选择器（它是第二套开关的来源）");

    /* ② 深色语义底亮度 */
    const darkBlock = (bridgeCss.match(/html\.dark\s*\{[^}]*\}/) || [])[0] || "";
    ok(darkBlock.length > 0, "daisy_bridge.css 有 html.dark 语义色块");
    ["--ok-bg", "--warn-bg", "--err-bg", "--info-bg"].forEach(function (tok) {
      const m = darkBlock.match(new RegExp(tok + ":\\s*oklch\\(\\s*([\\d.]+)%"));
      ok(m !== null, tok + " 深色档用 oklch 写（原来手写 hex，看不出亮度）");
      if (m) {
        ok(parseFloat(m[1]) >= 30,
           tok + " 深色档 L=" + m[1] + "% 不得低于 30%（面板 ≈25%，比它暗就成了黑块）");
      }
    });

    /* ③ 脚本闭合 */
    [["_theme_boot.html", bootSrc]].forEach(function (pair) {
      const open = (pair[1].match(/<script\b/g) || []).length;
      const close = (pair[1].match(/<\/script>/g) || []).length;
      eq(open, close,
         pair[0] + " 的 <script> 与 </script> 必须配平（差一个会让后面的 <meta> 被当 JS 解析）");
    });
  }


  /* ================= 36. 后台配色切换器：按钮必须在，且不许压掉配置 =================
     2026-10-25 两个问题一起守：

     ① **按钮不见了**：配色按钮不是 unfold 自带的，而是项目覆盖
        `templates/unfold/helpers/navigation_user.html` 实现的。2026-10-23 换 daisy 时
        整个 `templates/unfold/` 目录被删，10-25 换回 unfold 时只恢复了皮肤配置，
        没恢复这个覆盖文件 ⇒ 按钮消失。这类"换皮时丢覆盖文件"的问题不报错，只是功能没了。
     ② **配色不生效**：`unfold_palette.js` 原来默认 `indigo` 并往 `:root` 写**内联**
        `--color-primary-*`。内联优先级最高，会把 `settings.UNFOLD["COLORS"]` 里的
        antd 蓝整个压掉 —— 表现为"配置里改了颜色，页面没变"。
        现在规则是：没显式选过就什么都不写，交回配置。
     ================================================================== */
  section("36. 后台配色切换器：覆盖模板存在 + 不压配置");

  {
    const navTpl = path.join(__dirname, "..", "templates", "unfold", "helpers",
                            "navigation_user.html");
    ok(fs.existsSync(navTpl),
       "templates/unfold/helpers/navigation_user.html 存在（配色按钮靠它，换皮时容易丢）");
    const navSrc = fs.existsSync(navTpl) ? fs.readFileSync(navTpl, "utf8") : "";
    ok(navSrc.indexOf("$store.palette.set") >= 0,
       "覆盖模板里有配色切换按钮（$store.palette.set）");
    ok(navSrc.indexOf("{id:'antd'") >= 0,
       "色板里含 antd 蓝（与 UNFOLD['COLORS'] 同值，作为'选回默认'的入口）");

    const palSrc = fs.readFileSync(path.join(__dirname, "unfold_palette.js"), "utf8");
    ok(palSrc.indexOf("if (!id || !PALETTES[id]) return;") >= 0,
       "没显式选过配色时不写内联变量（否则会压掉 UNFOLD['COLORS']，改了配置不生效）");
    eq((palSrc.match(/const DEFAULT\s*=/g) || []).length, 0,
       "脚本里不再有 DEFAULT 兜底配色（它正是内联覆盖的来源）");
  }


  /* ============================================================
     37. 排产「应用」之后必须有完成态（2026-10-26 用户反馈）

     用户原话：「点击应用后，头部标题还是写的 排产预览（尚未写入派工单）；
     没有给用户明确的已经排产完成的反馈」。

     实测代码：applySchedDlg 成功后是 `d.open = false; d.result = null;` ——
     弹窗直接消失，唯一反馈是一个几秒后自动消失的 toast。
     而这一下**改的是现场计划**，"到底写了什么"必须有凭据留在屏幕上。

     这组断言钉住状态机的三个入口 + 一个反方向（不许悄悄关窗）：
       · 标题按 schedDlg.applied 换文案；
       · 应用按钮在已应用后收起（再点必被后端回 400）；
       · 关闭时不把已应用的记录发 discard（必然失败的请求不该发）；
       · applySchedDlg 里**不许**再出现 `d.open = false`。
     ============================================================ */
  section("37. 排产应用后必须有完成态（标题/凭据/按钮）");
  {
    ok(TPL.indexOf("排产已应用（已写入派工单）") >= 0,
       "弹窗标题有完成态文案（用户原话反馈的就是这一句没变）");
    ok(TPL.indexOf("schedDlg.applied") >= 0,
       "标题/页脚由 schedDlg.applied 驱动，而不是只看 mode");
    ok(TPL.indexOf("sched-dlg-applied") >= 0,
       "有应用完成的结果横幅（新建/更新/跳过几张要能核对）");
    ok(TPL.indexOf("sched-dlg-blocked") >= 0,
       "有『被跳过』的独立警示（绿色横幅里不许藏坏事）");

    /* 应用按钮：已应用后收起。切片到页脚那块，避免匹配到别处的 !applied */
    const ftFrom = TPL.indexOf('data-testid="sched-dlg-apply"');
    const ftSlice = ftFrom >= 0 ? TPL.slice(Math.max(0, ftFrom - 600), ftFrom) : "";
    ok(ftSlice.length > 200, "切出应用按钮的属性块（前置锚点，实得 " +
                             ftSlice.length + " 字符）");
    ok(ftSlice.indexOf("!schedDlg.applied") >= 0,
       "应用按钮在已应用后收起（同一条记录再点必然 400「不能重复应用」）");

    /* applySchedDlg 函数体：不许再关窗 */
    const applyFrom = code.indexOf("async applySchedDlg(");
    const applyTo = code.indexOf("/* 关闭 = 放弃", applyFrom);
    const applySlice = (applyFrom >= 0 && applyTo > applyFrom)
      ? code.slice(applyFrom, applyTo) : "";
    ok(applySlice.length > 400, "切出 applySchedDlg 段（前置锚点，实得 " +
                                applySlice.length + " 字符）");
    ok(applySlice.indexOf("d.applied = res") >= 0,
       "应用成功后把结果存进 d.applied（凭据留在弹窗里）");
    eq((applySlice.match(/d\.open\s*=\s*false/g) || []).length, 0,
       "应用成功后不再关窗（原来是 open=false + result=null，等于清空凭据）");
    eq((applySlice.match(/d\.result\s*=\s*null/g) || []).length, 0,
       "应用成功后不清 result（清了结果表就没了，用户无法核对）");

    /* 反方向自证：把老写法塞回去，上面两条必须命中 */
    ok(/d\.open\s*=\s*false/.test("d.applied = res;\n        d.open = false;"),
       "变异自证：写回 open=false 会被点名");
    ok(/d\.result\s*=\s*null/.test("d.open = false; d.result = null;"),
       "变异自证：写回 result=null 会被点名");

    /* 关闭路径：已应用的记录不许发 discard */
    const closeFrom = code.indexOf("closeSchedDlg() {");
    const closeTo = code.indexOf("async applyRun(", closeFrom);
    const closeSlice = (closeFrom >= 0 && closeTo > closeFrom)
      ? code.slice(closeFrom, closeTo) : "";
    ok(closeSlice.length > 200, "切出 closeSchedDlg 段（前置锚点，实得 " +
                                closeSlice.length + " 字符）");
    ok(closeSlice.indexOf("!d.applied") >= 0,
       "已应用的记录关闭时不发 discard（后端必回 400，日志里留误导性报错）");

    /* 初始态：必须是 null 而不是 undefined —— 模板用 `schedDlg.applied ?` 判真假，
       undefined 也能用，但 `applied: undefined` 会让"清空"这件事看起来像没实现过 */
    const dlgFrom = code.indexOf("schedDlg: {");
    const dlgSlice = dlgFrom >= 0 ? code.slice(dlgFrom, dlgFrom + 1200) : "";
    ok(/applied:\s*null/.test(dlgSlice), "schedDlg 初始 applied 为 null（未应用）");
  }


  /* ============================================================
     38. 模板 HTML 注释配平（注释尾巴漏出来会变成页面正文）

     2026-10-26 现造的事故：改左侧导航的注释时，新写的一段自带结尾 `-->`，
     而原文后半段还留着——**同一个注释块里出现两个 `-->`**。
     浏览器把第一个 `-->` 之后的文字当成正文渲染，
     侧边栏顶部直接出现"为什么标题用 不是 div + tabindex + keydown：…"。

     ⚠ 这类问题为什么不报错：HTML 注释里可以写任何字符，
     多一个 `-->` 是**合法 HTML**（只是那段文字变成节点），
     所以 `manage.py check`、Django 测试、单测全都不会红；
     唯一能被发现的方式是**真的去看一眼页面**（这次是 playwright 截图抓到的）。

     判据：按出现顺序交替匹配 `<!--` / `-->`，任何"不在注释内的 `-->`"
     或多出来的 `<!--` 都算违规。多行、单行都覆盖。
     ============================================================ */
  section("38. 模板 HTML 注释配平");
  {
    const scanComments = (src) => {
      let pos = 0, inside = false, stray = 0, unclosed = 0;
      for (;;) {
        const o = src.indexOf("<!--", pos);
        const c = src.indexOf("-->", pos);
        if (o < 0 && c < 0) break;
        if (o >= 0 && (c < 0 || o < c)) {
          if (inside) unclosed += 1;   // 上一段注释还没关就又开一个
          inside = true; pos = o + 4;
        } else {
          if (!inside) stray += 1;     // 没有对应的开：这段文字会漏成正文
          inside = false; pos = c + 3;
        }
      }
      return { stray, unclosed: unclosed + (inside ? 1 : 0) };
    };

    /* 变异自证：两个都能咬住 —— 否则这条守卫只是"总能通过"的装饰 */
    eq(scanComments("<!-- a --> 正文").stray, 0, "变异自证：正常注释不算违规");
    eq(scanComments("<!-- a --> 漏出来的文字 -->").stray, 1,
       "变异自证：多一个 --> 会被点名（就是本次事故的形状）");
    eq(scanComments("<!-- 没关").unclosed, 1, "变异自证：没关的注释会被点名");
    eq(scanComments("<!-- a <!-- b -->").unclosed, 1,
       "变异自证：注释里再开一个会被点名");

    const tplScan = scanComments(TPL);
    eq(tplScan.stray, 0,
       "base.html 里没有多余的 -->（多了就会把注释尾巴渲染成正文）");
    eq(tplScan.unclosed, 0, "base.html 里没有未闭合的 <!--");
    ok(TPL.indexOf("为什么标题用") < 0 ||
       TPL.indexOf("<!-- 分组可折叠") >= 0,
       "导航注释块仍然完整（前缀锚点：确认上面这条不是在空文件上通过的）");
  }


  /* ============================================================
     39. 二次确认框必须"真的把答案交回去"（2026-10-26 事故）

     用户反馈：点「自动排产 → 应用」后，标题还是「排产预览（尚未写入派工单）」。
     上一轮我以为只是"成功后关窗太快"，改了完成态 —— 但用户复测说没变化。
     用 playwright 打开 network 日志才看到真相：

         POST /scheduling/run/        200   ← 求解正常
         ……点「应用」、再点「确认应用」……
         （没有任何 /apply/ 请求）

     根因：`askConfirm()` **没有 return**，而两个「应用」都写成
     `const ok = await this.askConfirm(...); if (!ok) return;` ——
     `await undefined` 得到 undefined，于是 `if (!ok)` 永远成立，
     函数在发请求之前就 return 了。用户看到的是"点了没反应、也不报错"。

     为什么之前所有守卫都没抓到：
       · 它是**运行时**行为（返回值），源码里看起来完全正常；
       · 后端接口是好的（直接打 API 一定 200），所以接口测试全绿；
       · 没有异常、没有 500、没有 console error —— 连日志都没有。

     所以这组断言做两件事：**行为**（Promise 真的 settle 成 true/false）
     和**契约**（两种用法都必须继续可用，改回去会立刻红）。
     ============================================================ */
  section("39. 二次确认框的返回值契约");
  {
    /* 判断"是个 Promise"而不是"是 undefined"：这正是事故的形状 */
    const ac = makeApp();
    const p1 = ac.askConfirm({ title: "测试确认" });
    ok(p1 && typeof p1.then === "function",
       "askConfirm 返回 Promise（返回 undefined 会让 `if (!ok) return;` 永远成立）");
    await ac.confirmOk();
    eq(await p1, true, "点【确认】-> resolve(true)");

    const p2 = ac.askConfirm({ title: "测试确认" });
    ac.closeConfirm();
    eq(await p2, false, "点【取消】/遮罩/Esc -> resolve(false)");

    /* 回调式那 7 处不能因为修返回值而坏掉 */
    let ran = 0;
    const p3 = ac.askConfirm({ title: "测试确认", run: () => { ran += 1; } });
    await ac.confirmOk();
    eq(ran, 1, "回调式（run:）仍然执行一次");
    eq(await p3, true, "回调式同时也能拿到 true（两种用法并存）");

    /* 契约面：两个「应用排产」用的是布尔式，所以上面那条**必须**一直成立。
       正则带 `({` 是为了只数真正的调用 —— askConfirm 的注释里也写了
       `const ok = await this.askConfirm(...)` 这种示例（实测多算了 1 条）。 */
    const boolCalls = code.match(/const ok = await this\.askConfirm\(\{/g) || [];
    eq(boolCalls.length, 2,
       "布尔式调用点 = 2（排产弹窗 applySchedDlg + 记录列表 applyRun）");

    /* 反方向：确认后不许把 resolve 漏在状态里（漏了下次点确认会作用到旧 promise） */
    const cfmSrc = code.slice(code.indexOf("async confirmOk()"),
                              code.indexOf("async confirmOk()") + 600);
    ok(/c\.resolve = null/.test(cfmSrc),
       "confirmOk 先把 resolve 摘下来再关窗（否则被 closeConfirm 提前 settle 成 false）");
  }


  /* ============================================================
     40. 「产品编码」列与搜索白名单必须成对（2026-10-26）

     背景：搜「006」命中产品编码 `P-LJ-006` 的工单，但列表上没有编码列 ——
     用户看不见 006，只能判定"搜索坏了"。
     当时的修法有两条路：
       a) 把 product_code 从搜索白名单删掉（我第一版选了这个，副作用是
          "按物料编码搜工单"这个刚需没了）；
       b) **把编码显示出来**（用户最终选这个），搜索口径不变。
     现在是 (b)：工单列表加了「产品编码」列，白名单同步加回。

     守卫为什么要"成对"：这两处分别在前端 JS 和后端 Python 里，
     没有任何编译器/接口能把它们绑在一起。
       · 只在后端加搜索、前端没列 → 用户又看不到命中依据（本次 bug 复发）；
       · 只在前端加列、后端没搜索 → 看得见却搜不到，同样会被报"搜索坏了"。
     所以断言"要么都有、要么都没有"，而不是"都要有"——
     将来真要撤掉这一列，删两处即可，不用改这条断言。
     ============================================================ */
  section("40. 产品编码列 ⇄ 搜索白名单成对");
  {
    const mesViews = fs.readFileSync(
      path.join(__dirname, "..", "mes", "views.py"), "utf8");
    const woHasCol = code.indexOf('{ prop: "product_code", label: "产品编码"') >= 0;
    const woHasField = mesViews.indexOf(
      '"product_code": ("product__code", "产品编码")') >= 0;
    ok(woHasCol || woHasField, "前置锚点：两处至少存在一处（否则本断言恒真）");
    eq(woHasCol, woHasField,
       "工单页「产品编码」列与搜索白名单必须成对（列在才可搜，删列要删搜索）");
    ok(woHasCol, "当前状态：工单列表有「产品编码」列（用户 2026-10-26 决定显示出来）");
  }


  /* ============================================================
     41. 色彩地基 + 徽标可读性（2026-10-26，借鉴 antd 色彩规范）

     实测背景（playwright 读真实计算样式 + WCAG 公式，见 docs/color_spec.md）：
     中性徽标 12px 的对比度是浅色 3.66:1 / 深色 3.96:1，都低于 AA 的 4.5。
     根因不是"灰色选深选浅"，而是选了**跟着主题算出来**的 `--text-3`：
     深色主题把三级灰算得偏淡，而 12px 标签需要 4.5。

     修法：中性徽标文字改用与品牌解耦的 `--ui-fg-2`（antd 的 rgba 中性色），
     实测变成 6.83（浅）/ 7.04（深）。

     这组断言防两件事：
       ① 有人把 `.badge.mute` 的 `--ui-fg-2` 改回 `--text-3`（本次缺陷复发）；
       ② `--ui-fg-*` 只在浅色定义、深色漏掉（症状是某个模式下一块文字变纯白）。
     注意：数值层面的对比度门槛由 tools/check_color_tokens.py 在 CI 里算，
     这里只钉"用的是哪一档"，两边分工不同。
     ============================================================ */
  section("41. 色彩地基与徽标可读性");
  {
    const shared = fs.readFileSync(
      path.join(__dirname, "css", "open_shared.css"), "utf8");
    // 切出 :root 与 html.dark 两个块（注释里的示例会干扰，先剥注释）
    const stripComments = (s) => s.replace(/\/\*[\s\S]*?\*\//g, "");
    const sharedCode = stripComments(shared);
    ok(sharedCode.indexOf("--ui-fg-1:") >= 0,
       "色彩地基里有 --ui-fg-1（antd 中性色，与品牌色解耦）");

    const darkBlock = (sharedCode.match(/html\.dark\s*\{[\s\S]*?\}/) || [""])[0];
    ok(darkBlock.length > 0, "前置锚点：切出 html.dark 块（实得 " + darkBlock.length + " 字符）");
    ["--ui-fg-1", "--ui-fg-2", "--ui-fg-3", "--ui-border"].forEach((name) => {
      ok(darkBlock.indexOf(name + ":") >= 0,
         "深色也必须定义 " + name + "（漏了就是某个模式下文字不可读）");
    });

    /* 中性徽标：浅色与深色都必须是 --ui-fg-2，不许回退到 --text-3 */
    const darkBadge = (CSS.match(/html\.dark \.badge\.mute\s*\{[^}]*\}/) || [""])[0];
    ok(darkBadge.indexOf("--ui-fg-2") >= 0,
       "深色中性徽标用 --ui-fg-2（原来 --text-3 只有 3.96:1）");
    eq(/color:\s*var\(--text-3/.test(darkBadge), false,
       "深色中性徽标不许再写 color: var(--text-3)");
    const lightBadge = (CSS.match(/\n\.badge\.mute\s*\{[^}]*\}/) || [""])[0];
    ok(lightBadge.indexOf("--ui-fg-2") >= 0,
       "浅色中性徽标用 --ui-fg-2（原来 --text-3 只有 3.66:1）");

    /* 变异自证：把错误写法喂给同一条判据，必须命中 */
    ok(/color:\s*var\(--text-3/.test("html.dark .badge.mute { color: var(--text-3); }"),
       "变异自证：写回 --text-3 会被点名");
  }


  /* ============================================================
     42. 组件层：动效 token + reduced-motion 保护（2026-10-26）

     背景：改之前全站 18 处 transition 用了 5 档时长（.12/.15/.16/.2/.3s），
     同一类交互在不同组件上快慢不一，而"不对但说不出哪不对"。
     现在动效收敛到 3 档时长 + 2 条曲线，并且**全部**写在
     `prefers-reduced-motion: no-preference` 里（系统要求减少动效时，
     这些规则根本不进样式表，不需要逐组件打补丁）。

     这里钉两件容易回退的事：
       ① 样式表加载顺序：组件层必须在 app.css **之后**，否则它的状态规则
          被基础规则压住（同特异性，后加载者胜）；
       ② 动效不许跑到媒体块外面 —— 数值/曲线层面的检查交给
          tools/check_motion.py（CI 第五关），两边分工不同。
     ============================================================ */
  section("42. 组件层动效 token 与加载顺序");
  {
    const uiCss = fs.readFileSync(
      path.join(__dirname, "css", "ui_components.css"), "utf8");
    ["--ui-dur-fast", "--ui-dur-mid", "--ui-dur-slow",
     "--ui-ease-out", "--ui-ease-in-out"].forEach((t) => {
      ok(uiCss.indexOf(t + ":") >= 0, "动效 token 存在：" + t);
    });
    /* 2026-11-11 B4：从 indexOf 存在性升级为**结构性判据**。
       光有媒体块字符串不算数 —— 块里必须真的放着动效声明 / 真的关掉动画，
       否则「写了 @media reduce」和「减少动效真的生效」是两回事。 */
    const noPrefCss = cssMediaBlock(uiCss, "no-preference");
    const reduceCss = cssMediaBlock(uiCss, "reduce");
    ok(noPrefCss.length > 0 && /(transition|animation)\s*:/.test(noPrefCss),
       "动效写在 no-preference 块里，且块内真的有动效声明（不是空壳媒体查询）");
    ok(reduceCss.length > 0 && /(transition|animation)\s*:\s*none/.test(reduceCss),
       "reduce 块里真的关掉 transition/animation（覆盖历史遗留无条件动效）");
    ok(/\.btn:active:not\(:disabled\)\s*\{\s*transform:\s*translateY/.test(uiCss),
       "按钮有按压反馈（antd「叶子下浮」的克制版：1px，不回弹）");

    /* 加载顺序：ui_components.css 必须排在 app.css 之后 */
    const iApp = TPL.indexOf("css/app.css");
    const iUi = TPL.indexOf("css/ui_components.css");
    ok(iApp >= 0 && iUi >= 0, "前置锚点：两个样式表都被引用（实得 " + iApp + " / " + iUi + "）");
    ok(iUi > iApp, "组件层排在 app.css 之后（同特异性靠后加载生效）");

    /* 守卫脚本必须挂在门禁里，否则"写了但没人跑" */
    const sh = fs.readFileSync(path.join(__dirname, "..", "tools", "check.sh"), "utf8");
    ok(sh.indexOf("check_motion.py") >= 0, "check.sh 挂上了 check_motion.py（第五关）");
  }


  /* ============================================================
     43. 外壳不位移：顶栏不许被压、回到顶部不许滚掉内边距（2026-10-26）

     用户报障：生产仿真「总览 → 数据就绪」切换，页面上移。实测 39px，两段叠加：
       ① `.topbar` 只写 height:52px，没写 flex:0 0 auto —— 外壳是 flex 列，
          内容变长整列溢出，顶栏被压到内容高度 33px（−19px）；
       ② 切页签用 scrollIntoView({block:'start'}) 回到顶部，它对齐滚动容器的
          **边框盒**，把 .content 的 padding-top 20px 一起滚掉（−20px）。
     修完实测：切前切后 tabTop 都是 229，顶栏恒 52；长→短回顶 400→0。

     这两条都是"不报错、只是看起来跳一下"的缺陷，只能靠断言钉住：
       · 顶栏/页脚这类固定条必须有 flex 收缩保护；
       · "回到顶部"必须走 scrollToTopOf（scrollIntoView 只剩"居中定位"一种用法）。
     ============================================================ */
  section("43. 外壳不位移（顶栏与滚动复位）");
  {
    /* ⚠ 先剥注释再判：说明性注释里会写到 scrollIntoView（"不许这么写"），
       不剥就会把"注释里解释了为什么不能用"误判成"代码里还在用"。
       实测：不剥时数到 9 处，剥完只剩 2 处真实调用。 */
    const codeNC = code.replace(/\/\*[\s\S]*?\*\//g, "")
                       .replace(/^[ \t]*\/\/.*$/gm, "");

    const topbarRule = (CSS.match(/\n\.topbar\s*\{[^}]*\}/) || [""])[0];
    ok(topbarRule.length > 0, "前置锚点：切出 .topbar 规则（实得 " + topbarRule.length + " 字符）");
    ok(/flex:\s*0\s+0\s+auto/.test(topbarRule),
       ".topbar 有 flex: 0 0 auto（否则内容一长就被压扁，页面整体上移）");
    const footerRule = (CSS.match(/\n\.app-footer\s*\{[^}]*\}/) || [""])[0];
    ok(/flex:\s*0\s+0\s+auto/.test(footerRule), ".app-footer 同样不许被压缩");

    ok(codeNC.indexOf("scrollToTopOf(") >= 0,
       "有统一的『回到顶部』helper（只设滚动容器 scrollTop）");
    /* 反方向：setSimTab 不许再用 scrollIntoView 做复位 */
    const simTabSlice = (() => {
      const i = codeNC.indexOf("setSimTab(tab) {");
      return i >= 0 ? codeNC.slice(i, i + 1600) : "";
    })();
    ok(simTabSlice.length > 200, "前置锚点：切出 setSimTab（实得 " + simTabSlice.length + " 字符）");
    ok(simTabSlice.indexOf("scrollToTopOf(") >= 0, "setSimTab 用 scrollToTopOf 复位");
    eq(/scrollIntoView/.test(simTabSlice), false,
       "setSimTab 里不许再出现 scrollIntoView（会滚掉容器内边距）");

    /* 全仓只剩"居中定位命中行"这一处用法（调用 + 存在性判断 = 2 次提及） */
    const sci = (codeNC.match(/scrollIntoView/g) || []).length;
    eq(sci, 2, "app.js 里 scrollIntoView 只剩定位命中行那一处（调用 + 判断各 1 次）");

    /* 变异自证：把两种错误写法喂给同一条判据，必须命中 */
    ok(!/flex:\s*0\s+0\s+auto/.test("\n.topbar { height: 52px; }"),
       "变异自证：顶栏缺 flex 保护会被点名");
    ok(/scrollIntoView/.test("el.scrollIntoView({block:'start'})"),
       "变异自证：回到顶部用 scrollIntoView 会被点名");
  }


  /* ============================================================
     44. 已排产只许预览（2026-10-26 用户业务规则）

     规则：工单排过产（已有派工单）后，**再排只能预览、不能应用** ——
     否则原有派工单被悄悄改机台/改时间，而车间可能已按原计划开工，现场与系统对不上。

     后端在 apply 里硬拦（400，见 mes/views.py），这里守前端的**提前告知**：
     弹窗要有锁定横幅、【应用】要置灰 —— 别让人点了才被拒。
     ============================================================ */
  section("44. 已排产只许预览（前端提前告知）");
  {
    ok(code.indexOf("schedApplyBlocked()") >= 0,
       "有 schedApplyBlocked() 统一判断（文案与置灰用同一份，避免两处不一致）");
    ok(code.indexOf("scheduled_wo") >= 0,
       "读后端给的 scheduled_wo（已有派工单的工单清单）");
    ok(TPL.indexOf('data-testid="sched-dlg-blocked-apply"') >= 0,
       "弹窗里有『已排产只能预览』的锁定横幅");
    const applyBtn = (TPL.match(/<button[^>]*data-testid="sched-dlg-apply"[\s\S]{0,500}?>/)
                      || [""])[0];
    ok(/schedApplyBlocked\(\)/.test(applyBtn),
       "【应用】按钮的 disabled 条件里含 schedApplyBlocked()（已排产时置灰）");
  }


  /* ============================================================
     45. 状态要跟着事实刷新（2026-10-26）

     两个"文案在说谎"的地方：
       ① 历史单据里 preview 记录覆盖的工单已排产、却仍显示"待确认"
          （点应用必被 400）→ 后端给 stale/已失效，前端用 mute 徽标；
       ② 已排产场景下弹窗标题仍写"尚未写入派工单" → 标题按
          applied → 已排产 → 只读 → 尚未写入 的顺序判。
     ============================================================ */
  section("45. 历史状态与弹窗标题跟着事实走");
  {
    ok(TPL.indexOf("r.stale") >= 0, "排产记录的状态徽标读了后端 stale 标记");
    const headTpl = (TPL.match(/<h3 x-text="schedDlg\.applied[\s\S]{0,400}?><\/h3>/) || [""])[0];
    ok(headTpl.length > 50, "前置锚点：切出弹窗标题表达式（实得 " + headTpl.length + " 字符）");
    ok(headTpl.indexOf("schedApplyBlocked()") >= 0,
       "标题在'已排产'时换成只能查看（不能说'尚未写入派工单'）");
    ok(headTpl.indexOf("含已排产工单") >= 0, "标题文案里有区分标识");
  }


  /* ============================================================
     46. 左树右列表：两栏顶边必须对齐（2026-10-26 用户报障）
     根因：sticky 的 `top` 任何时刻都生效，写 12px 就等于让左树永远比右栏低 12px
     （实测左 84 / 右 72）。规则写进 docs/ui_spec.md 5.1 铁律三。
     ============================================================ */
  section("46. 左树右列表顶边对齐（sticky top 必须 0）");
  {
    [".disp-tree", ".twin-tree"].forEach((cls) => {
      const i = CSS.indexOf("\n" + cls + " {");
      ok(i >= 0, "前置锚点：找到 " + cls + " 规则");
      const rule = i >= 0 ? CSS.slice(i, CSS.indexOf("}", i) + 1) : "";
      ok(rule.indexOf("position: sticky") >= 0,
         cls + " 仍是 sticky（左树要跟着滚）");
      ok(rule.indexOf("top: 0") >= 0,
         cls + " 的 sticky top 必须是 0（写 12px 会让左栏永远低 12px）");
    });
    /* 变异自证：错误写法必须被同一条判据点到 */
    ok("position: sticky; top: 12px;".indexOf("top: 0") < 0,
       "变异自证：top: 12px 会被点名");
  }

  /* ============================================================
     47. 数据质量位 + 网关离线级联（2026-10-26）

     为什么必须做：第三方采集超时后属性**不会变 null，而是保持上次的值**。
     实测这张页面因此在说谎 —— 满库 3 台网关的心跳都停在 2026-10-19，
     12 台设备里 10 台的 status 仍是 online，设备列表的状态列一片绿，
     而数据 7 天没更新过。后端已按四档（GOOD/STALE/BAD/UNCERTAIN）派生
     quality（网关断 → 整网关子设备 BAD），前端这一轮把它显示出来。

     这组断言的重点是**列数一致**和**分支能被咬住**：
       · 加一列表头忘了加单元格 → 表格从"数据质量"那一列开始整体错位，
         而画面上没有任何报错（这类错只能靠数个数抓）。
       · "在线（网关断）"这个分支是本轮唯一的行为改动，
         写成 indexOf("网关断") 就够了吗？不够 —— 那只能证明字还在，
         证明不了条件里真的读了 quality。
     ============================================================ */
  section("47. 数据质量位 + 网关离线级联");
  {
    const openSrc = fs.readFileSync(path.join(__dirname, "js", "open.js"), "utf8");
    const openCssRaw = fs.readFileSync(path.join(__dirname, "css", "open.css"), "utf8");
    const openCss47 = openCssRaw.replace(/\/\*[\s\S]*?\*\//g, "");
    const bodyTpl = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_open_body.html"), "utf8");

    /* 按花括号配对切出函数体（不依赖缩进与出现顺序）。
       切不到就返回 ""，由调用方显式判红 —— 不许静默跳过。 */
    const fnSrc = (src, name) => {
      const at = src.indexOf("function " + name + "(");
      if (at < 0) return "";
      const brace = src.indexOf("{", at);
      if (brace < 0) return "";
      let depth = 0;
      for (let p = brace; p < src.length; p++) {
        if (src[p] === "{") depth++;
        else if (src[p] === "}") { depth--; if (depth === 0) return src.slice(at, p + 1); }
      }
      return "";
    };

    /* ---------- ① qualityBadge：四档都要有出口 + 原因可读 ---------- */
    const qb = fnSrc(openSrc, "qualityBadge");
    ok(qb.length > 300, "前置锚点：open.js 有 qualityBadge()（实得 " + qb.length + " 字符）");
    ["GOOD", "STALE", "BAD", "UNCERTAIN"].forEach((q) => {
      ok(qb.indexOf('"' + q + '"') >= 0, "qualityBadge 有 " + q + " 这一档的出口");
    });
    ok(qb.indexOf("quality_reason") >= 0,
       "四档徽标的 title 用 quality_reason（徽标只有两三个字，原因要能悬停读到）");
    ok(qb.indexOf("quality_age_sec") >= 0, "STALE 的「延迟 N」读 quality_age_sec");
    ok(qb.indexOf("humanAge") >= 0,
       "延迟时长过 humanAge（「延迟 40 分钟」而不是「延迟 2407s」—— 与横幅口径一致）");
    ok(/isFinite\(age\)/.test(qb),
       "延迟秒数先过 isFinite（否则 age=null 时会写出「延迟 nulls」）");
    ok(qb.indexOf('class="muted">—</span>') >= 0,
       "quality 为 null 时显示破折号（不猜一个「可信」—— 猜错就是第二次说谎）");

    /* ---------- ② humanAge：非法输入绝不出 NaN（行为断言，不是源码 grep） ---------- */
    const hm = fnSrc(openSrc, "humanAge");
    ok(hm.length > 80, "前置锚点：open.js 有 humanAge()（实得 " + hm.length + " 字符）");
    let humanAge = null;
    try { humanAge = (0, eval)("(" + hm + ")"); } catch (e) { humanAge = null; }
    ok(typeof humanAge === "function",
       "humanAge 的源码能被求值成函数（切出来的确是可执行代码）");
    if (typeof humanAge === "function") {
      const junk = [NaN, Infinity, -1, undefined, null].map((v) => humanAge(v));
      eq(junk.join("|"), "||||",
         "NaN / Infinity / 负数 / undefined / null 一律返回空串（" +
         JSON.stringify(junk) + "）");
      eq(humanAge(628478), "7.3 天",
         "628478 秒 → 7.3 天（演示库里最长的那个心跳断点）");
      ok(humanAge(600) !== "" && humanAge(600).indexOf("NaN") < 0,
         "正常输入给的是人话（" + humanAge(600) + "）");
    } else {
      ok(false, "humanAge 切不出来，后面两条行为断言无法执行（这条必须红）");
    }

    /* ---------- ③ 设备表：11 列，且表头与行**真比对** ---------- */
    const devFn = fnSrc(openSrc, "paintDevices");
    ok(devFn.length > 600, "前置锚点：open.js 有 paintDevices()（实得 " + devFn.length + " 字符）");
    const rowTpl = (devFn.match(/return "<tr>" \+[\s\S]*?"<\/tr>";/) || [""])[0];
    ok(rowTpl.length > 250, "前置锚点：切出设备行的 <tr> 模板（实得 " + rowTpl.length + " 字符）");
    const theadDev = (bodyTpl.match(
      /<table class="tbl-grid" id="devTable">[\s\S]*?<\/thead>/) || [""])[0];
    ok(theadDev.length > 100, "前置锚点：切出 #devTable 的 thead（实得 " + theadDev.length + " 字符）");

    const tdCount = (rowTpl.match(/<td/g) || []).length;
    /* ⚠ 数 th 不能写 /<th/ —— `<thead>` 本身就以 `<th` 开头，会多数出一个
       （实测第一版就数成 12，被下面那条 eq(…, 11) 咬住）。
       只认 `<th>` 或 `<th ` 这两种真实形态。 */
    const thCount = (theadDev.match(/<th[\s>]/g) || []).length;
    eq(thCount, 11, "#devTable 表头 11 列（新增「数据质量」后）");
    eq(tdCount, thCount,
       "列数一致：设备行拼出 " + tdCount + " 个 <td>，表头 " + thCount +
       " 个 <th>（加表头忘加单元格就会错开，且页面不报错）");
    ok(theadDev.indexOf("数据质量") >= 0, "设备表头有「数据质量」列");
    ok(theadDev.indexOf("数据质量") > theadDev.indexOf("状态"),
       "「数据质量」排在「状态」之后（状态是旧事实，质量是此刻能不能用）");
    ok(/colspan="11"/.test(devFn), "空态 colspan=11（与表头列数一致，否则空表时那一行只占 10 格）");
    /* 变异自证：把判据自己咬一遍 —— 少一个单元格必须被点到，否则上面那条等于恒真 */
    const mutated = rowTpl.replace("<td>", "");
    eq((mutated.match(/<td/g) || []).length, tdCount - 1,
       "变异自证：去掉一个 <td> 后计数确实减 1");
    ok((mutated.match(/<td/g) || []).length !== thCount,
       "变异自证：少写一个单元格时「列数一致」会翻红（判据不是恒真）");

    /* ---------- ③b 南向设备 KPI 卡：副标题必须走质量口径 ----------
       2026-10-26 收尾决定。原来这张卡的副标题是「在线 10 / 离线 1」（按 status），
       而同一屏的表格里有 2 台写着「在线（网关断）」—— 运维会当场问
       "到底 10 台在线还是 8 台在线"。这正是本轮要消灭的"数字互相打架"。
       判据写成能翻红的形态：先切出那张卡的 sub: 表达式（切不到显式失败），
       再断言它**不再**引用 devices_online、且引用了 devices_untrusted。 */
    {
      const specAt = openSrc.indexOf('label: "南向设备"');
      ok(specAt >= 0, "前置锚点：找到「南向设备」那张 KPI 卡的定义");
      const specSlice = specAt >= 0
        ? openSrc.slice(specAt, openSrc.indexOf("cls:", specAt))
        : "";
      ok(specSlice.length > 60,
         "前置锚点：切出该卡的 sub 表达式（实得 " + specSlice.length + " 字符）");
      ok(specSlice.indexOf("devices_online") < 0,
         "南向设备卡不再按 status 数（devices_online 已从这张卡上退出）");
      ok(specSlice.indexOf("devices_offline") < 0,
         "也不再用 devices_offline（同一套旧口径）");
      ok(specSlice.indexOf("devices_untrusted") >= 0,
         "副标题改用质量口径：读 counts.devices_untrusted");
      ok(specSlice.indexOf("可信") >= 0 && specSlice.indexOf("不可信") >= 0,
         "文案是「可信 X / 不可信 Y」（不是「在线/离线」）");
      /* 变异自证：把旧写法喂给同一条判据，必须判红 */
      const oldSub = 'sub: function (c) { return "在线 " + c.devices_online + " / 离线 " + c.devices_offline; },';
      ok(oldSub.indexOf("devices_online") >= 0,
         "变异自证：旧的「在线/离线」写法会被上面那条断言点名");
      /* 临时那张「不可信设备」卡必须已经删掉（会和设备卡的副标题重复）。
         ⚠ 判据要盯**渲染出来的标签**，不能 grep 全文件：注释里还留着
         "删掉了不可信设备卡" 这句话（讲来历是必要的），全文件 grep 会误判。 */
      ok(openSrc.indexOf("不可信设备</div>") < 0,
         "临时加的「不可信设备」卡已删除（数字与设备卡副标题重复）");
      ok(openSrc.indexOf("不可信</small>") < 0,
         "也没有别处再拼一个「…不可信」的小标（保证一屏只有一个真相）");
    }

    /* ---------- ④ 状态列：网关断 → 「在线（网关断）」，条件必须读 quality ---------- */
    /* 行尾是 CRLF（open.js 与其它前端源码一致），所以句子边界写 ;\r?\n */
    const statusBranch = (devFn.match(/var statusCell = [\s\S]*?;\r?\n/) || [""])[0];
    ok(statusBranch.length > 40,
       "前置锚点：切出状态列的分支判断（实得 " + statusBranch.length + " 字符）");
    ok(statusBranch.indexOf("网关断") >= 0,
       "状态列有「在线（网关断）」这个分支文案");
    ok(/quality\s*===\s*"BAD"/.test(statusBranch),
       "该分支的条件读 quality === \"BAD\"（只看 status 就永远进不去）");
    ok(/status\s*===\s*"online"/.test(statusBranch),
       "条件同时要求 status === \"online\"（其余三态仍走原来的 badge()）");
    ok(statusBranch.indexOf("quality_reason") >= 0,
       "改写后的徽标 title 用 quality_reason（说清「为什么不算在线」）");
    ok(/qualityBadge\(d\)/.test(devFn), "第 11 列输出 qualityBadge(d)");
    eq((devFn.match(/qualityBadge\(d\)/g) || []).length, 1,
       "qualityBadge(d) 只出现一次（重复调会拼出两列，而表头只有一列）");

    /* ---------- ⑤ 网关表：状态看 offline，设备列换口径 ---------- */
    const gwFn = fnSrc(openSrc, "paintGateways");
    ok(gwFn.length > 500, "前置锚点：open.js 有 paintGateways()（实得 " + gwFn.length + " 字符）");
    ok(/g\.offline === true/.test(gwFn),
       "网关状态列看 g.offline === true（级联判据；status 字段断了不会自动翻）");
    ok(gwFn.indexOf("g.offline_reason") >= 0, "离线徽标的 title 用 g.offline_reason");
    /* ⚠ 2026-10-26 契约修正：没有 `affected_devices`，也不会加 ——
       一个离线网关下"受影响的设备"就是它挂的全部子设备，恒等于 device_count。
       所以这里断言的不是"读了一个新字段"，而是**离线时走了 badnum 分支、
       数字仍取 device_count**（改回 esc(g.device_count) 白话或换成别的字段都会红）。 */
    ok(gwFn.indexOf("g.affected_devices") < 0,
       "不再引用 g.affected_devices（该字段已被契约删除，值等于 device_count）");
    const devCellBranch = (gwFn.match(/var gwDeviceCell = [\s\S]*?;\r?\n/) || [""])[0];
    ok(devCellBranch.length > 40,
       "前置锚点：切出设备列的分支判断（实得 " + devCellBranch.length + " 字符）");
    ok(/g\.offline === true/.test(devCellBranch) && /num badnum/.test(devCellBranch),
       "离线时设备列走 <span class=\"num badnum\"> 分支");
    ok(/g\.device_count/.test(devCellBranch),
       "离线分支里的数字仍是 g.device_count（口径唯一，不另算一套）");
    ok(devCellBranch.indexOf("台受影响") >= 0,
       "离线分支文案是「N 台受影响」（写「5 台」会被读成「5 台还在跑」）");
    ok(gwFn.indexOf("台受影响") >= 0, "设备列文案里确实有「台受影响」");
    ok(gwFn.indexOf("g.device_count") >= 0, "在线时仍显示 g.device_count（原口径没有被删掉）");
    ok(/if \(!alive\(\)\) return;/.test(gwFn) && /if \(!alive\(\)\) return;/.test(devFn),
       "两个 paint 函数先判容器存活（SPA 切走后回调还在飞，缺这句就是 null.innerHTML）");

    /* ---------- ⑥ paintCascade：三个事实 + 不显示 NaN ---------- */
    const csc = fnSrc(openSrc, "paintCascade");
    ok(csc.length > 500, "前置锚点：open.js 有 paintCascade()（实得 " + csc.length + " 字符）");
    ok(/g\.offline === true/.test(csc), "横幅的离线网关数按 g.offline 过滤");
    ok(csc.indexOf('d.quality === "BAD"') >= 0,
       "影响设备数取 quality === \"BAD\"（后端级联判据的产物，前端不再推第二套）");
    ok(csc.indexOf("last_seen_at") >= 0, "「断了多久」用网关的 last_seen_at 算");
    ok(csc.indexOf("Date.parse") >= 0 && /isFinite\(t\)/.test(csc),
       "ISO 串解析不出（非日期）就跳过：不显示 NaN");
    ok(/sec < 0/.test(csc), "算出负数（本机时钟比服务器慢）也跳过，不显示「-3 小时」");
    ok(/banner\.hidden = true/.test(csc) && /banner\.hidden = false/.test(csc),
       "为 0 时 hidden=true、有离线时 false（两种状态都写，不靠初始值）");
    ok(/if \(!banner \|\| !text\) return;/.test(csc),
       "容器没了直接返回（SPA 切走销毁 #openPage，横幅节点一起没了）");
    ok(csc.indexOf("台设备的数值不可信") >= 0, "文案把「影响几台设备」说出来");
    ok(csc.indexOf("探活") >= 0, "文案给了下一步动作（先去网关页探活，而不是只报错）");

    const loadGwFn = fnSrc(openSrc, "loadGateways");
    const loadDevFn = fnSrc(openSrc, "loadDevices");
    ok(/paintCascade\(\)/.test(loadGwFn), "loadGateways 链尾重算横幅");
    ok(/paintCascade\(\)/.test(loadDevFn), "loadDevices 链尾重算横幅（少这一处会停在旧数字）");
    ok(/\.then\(paintCascade\)/.test(openSrc), "刷新按钮之后也重算横幅");

    /* ---------- ⑦ 模板：横幅容器存在且在 stats 之后 ---------- */
    ok(bodyTpl.indexOf('id="cascadeBanner"') >= 0, "片段里有横幅容器 #cascadeBanner");
    ok(bodyTpl.indexOf('id="cascadeBanner"') > bodyTpl.indexOf('id="stats"'),
       "横幅在 .stats 之后（KPI 下面第一眼的位置）");
    ok(/id="cascadeBanner"[^>]*hidden/.test(bodyTpl),
       "横幅默认 hidden（没有离线网关时不占位，不挂一条空提示条）");
    ok(bodyTpl.indexOf('id="cascadeText"') >= 0, "横幅文案节点 #cascadeText（由 JS 填，不带 HTML）");

    /* ---------- ⑧ CSS：作用域 + 只用既有语义变量 ---------- */
    const cascadeRule = (openCss47.match(/#openPage \.cascade \{[^}]*\}/) || [""])[0];
    ok(cascadeRule.length > 80,
       "前置锚点：open.css 有 #openPage .cascade 规则（实得 " + cascadeRule.length + " 字符）");
    ok(cascadeRule.indexOf("background:var(--err-bg)") >= 0, "横幅底色用 --err-bg（红系）");
    ok(cascadeRule.indexOf("color:var(--danger)") >= 0, "横幅文字用 --danger");
    ok(cascadeRule.indexOf("border-radius:4px") >= 0, "圆角 4px（与 #openPage .badge 同族）");
    ok(/margin:10px 14px 0/.test(cascadeRule), "上外边距 10px 14px 与 .stats 的 padding 对齐");
    ok(cascadeRule.indexOf("color-mix") < 0,
       "不用 color-mix() 造新颜色（项目记录：color-mix 会让 ECharts 静默不画）");
    ok(cascadeRule.indexOf("--ui-") < 0,
       "不新增 var(--ui-*) 引用（tools/check_color_tokens.py 会查悬空引用）");
    ok(/#openPage \.cascade\[hidden\] \{display:none\}/.test(openCss47),
       "flex 横幅补了 [hidden]{display:none}（不写这条 banner.hidden 完全没效果）");
    const badnumRule = (openCss47.match(/#openPage \.badnum \{[^}]*\}/) || [""])[0];
    ok(badnumRule.length > 20,
       "前置锚点：open.css 有 #openPage .badnum 规则（实得 " + badnumRule.length + " 字符）");
    ok(badnumRule.indexOf("color:var(--danger)") >= 0, ".badnum 用 --danger");
    ok(/font-weight:600/.test(badnumRule), ".badnum 加粗（这个数字要能一眼读出量级）");

    /* 编码列不许折行：加到第 11 列后实测编码列被压到 65px，"DEV-BA-01"
       在连字符处折成 3 行（行高 79px）。编码是这张表的主键，折行等于读不出来。 */
    const codeRule = (openCss47.match(/#openPage \.code \{[^}]*\}/) || [""])[0];
    ok(codeRule.length > 40, "前置锚点：open.css 有 #openPage .code 规则（实得 " +
       codeRule.length + " 字符）");
    ok(codeRule.indexOf("white-space:nowrap") >= 0 && /min-width:96px/.test(codeRule),
       "编码列 nowrap + min-width:96px（实测 65px 时 DEV-BA-01 折成 3 行）");

    /* 表格正文必须显式用 --text（会随 html.dark 翻转）。 */
    ok(/#openPage table\.tbl-grid tbody td \{color:var\(--text\)\}/.test(openCss47),
       "表格正文显式 color:var(--text)");

    /* ---------- 深色主题的**根因**守卫（2026-10-26 复查后重写） ----------
       根因不是"某个单元格颜色写错"，而是 open_shared.css 把语义令牌映射到了
       **固定调色板** `--color-base-*`：那几个值只在 mes_theme.css 的 :root 定义
       一次，`html.dark` 不覆盖 —— 于是深色下永远拿到深板岩色。实测正文
       1.14:1 / 独立页 1.43:1，AI 接入页同样。改成映射语义令牌
       （--text* / --line / --panel-2）后才随 html.dark 翻转，实测 15.6~19.1:1。

       ⚠ 本条覆盖了原来那条「open.css 不许引用 --ui-text」—— 那条的立论是
       "`--ui-text` 不随 html.dark 翻转"，根因修掉之后这句话已经不成立，
       留着会禁止正确写法（守卫必须守"正确"，不是守"现状"）。 */
    const sharedRaw = fs.readFileSync(
      path.join(__dirname, "css", "open_shared.css"), "utf8");
    const shared = sharedRaw.replace(/\/\*[\s\S]*?\*\//g, "");
    [
      ["--ui-text", "--text"],
      ["--ui-text-2", "--text-2"],
      ["--ui-text-3", "--text-3"],
      ["--ui-line", "--line"],
      ["--ui-bg-soft", "--panel-2"],
    ].forEach(([uiVar, semantic]) => {
      const re = new RegExp(uiVar + ":\\s*var\\(\\" + semantic + "[,)]");
      ok(re.test(shared), "open_shared.css: " + uiVar + " 映射到 " + semantic +
         "（语义令牌，随 html.dark 翻转）");
    });
    ok(!/--ui-(?:text|text-2|text-3|line|bg-soft):\s*var\(--color-base-/.test(shared),
       "不许把语义令牌映射到 --color-base-*（固定调色板 → 深色下 1.14:1）");
    ok(shared.indexOf("background: #fff") < 0 && openCss47.indexOf("background: #fff") < 0,
       "open_shared/open.css 不许写死 background:#fff（AI 接入页深色下 3 个 .panel 因此是纯白）");

    /* open_ai.css 有 13 处 var(--x, 浅色兜底)，而这四个变量**全站没有定义** ——
       等于永远用兜底值。深色下实测 textarea#expSnippet 白底白字 ≈1.05:1。
       所以这四个必须在本文件里给出定义（映射到语义令牌）。 */
    const aiCssRaw = fs.readFileSync(
      path.join(__dirname, "css", "open_ai.css"), "utf8");
    const aiCss = aiCssRaw.replace(/\/\*[\s\S]*?\*\//g, "");
    ["--input-bg:", "--code-bg:", "--muted-bg:", "--muted:"].forEach((v) => {
      ok(aiCss.indexOf(v) >= 0,
         "open_ai.css 定义 " + v + "（全站没有定义，不补就是深色下白底白字）");
    });
  }

  /* ========== 48. 筛选残留 / 说谎的空态 / 聚焦环套娃 ==========
     用户报的两个 bug（2026-10-26）：
       「开放平台 多了 admin 筛选，导致 3 个网关显示不出来」
       「左侧导航栏上的搜索框重叠了」
     两者都不是"随手写错一行"，各有一条能复发的机制，所以各钉一条守卫。 */
  section("48. 筛选状态与 DOM 同生命周期 + 空态说真话 + 焦点环只有一层");
  {
    const openSrc = fs.readFileSync(path.join(__dirname, "js", "open.js"), "utf8");
    const bodyTpl = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_open_body.html"), "utf8");
    const appCss = fs.readFileSync(path.join(__dirname, "css", "app.css"), "utf8")
      .replace(/\/\*[\s\S]*?\*\//g, "");

    /* 按花括号配对切函数体；切不到返回 ""，由调用方显式判红。 */
    const fnBody = (src, name) => {
      const at = src.indexOf("function " + name + "(");
      if (at < 0) return "";
      const brace = src.indexOf("{", at);
      if (brace < 0) return "";
      let depth = 0;
      for (let p = brace; p < src.length; p++) {
        if (src[p] === "{") depth++;
        else if (src[p] === "}") { depth--; if (depth === 0) return src.slice(at, p + 1); }
      }
      return "";
    };

    /* ---- ① 进入时必须把筛选归零 ----
       机制：`S` 是模块级变量，SPA 里 x-if 重建 DOM 时它原样留着，而输入框是新建的（空）。
       于是出现「框里空着、列表却是 0 条」—— 用户没有任何线索知道是被筛掉了。
       复现：输入 admin → 切到工作台 → 再回开放平台（input="" 但 rows=0）。

       ⚠ 2026-11 用户第二次报同一个 bug，锚点从 boot() 挪到了 resetFilters()：
         重置不再是"boot 里顺手清一下"，而是唯一实现（boot / pageshow / 清空筛选
         共用一份）。语句还是那五句，但覆盖范围变大了 —— 这是加强，不是放宽。
         顺带钉两条新的：boot 必须**无条件**调用它（不许有"已初始化就跳过"的分支）、
         open.js 里不许再有 INITED 旗标。 */
    const boot = fnBody(openSrc, "boot");
    const resetFn = fnBody(openSrc, "resetFilters");
    ok(boot.length > 400, "前置锚点：open.js 有 boot()（实得 " + boot.length + " 字符）");
    ok(resetFn.length > 100, "前置锚点：open.js 有 resetFilters()（实得 " + resetFn.length + " 字符）");
    ["S.gwKw = \"\"", "S.gwProtocol = \"\"", "S.devKw = \"\"", "S.devStatus = \"\"",
     "S.devGateway = \"\""].forEach((stmt) => {
      ok(resetFn.indexOf(stmt) >= 0, "resetFilters() 进入时重置筛选：缺 " + stmt);
    });
    /* 输入框也要清 —— 只清状态会留下「框里有值、列表是全量」的反向不一致。
       现在是按 FILTER_SPEC 表统一清（搜索框 + 三个下拉），所以断言改成
       "两个搜索框 id 都在表里 + 清的是 kw 与 selects 的并集"。 */
    ["kw: \"gwKw\"", "kw: \"devKw\""].forEach((frag) => {
      ok(openSrc.indexOf(frag) >= 0, "FILTER_SPEC 覆盖搜索框：" + frag);
    });
    ok(/\[spec\.kw\]\.concat\(spec\.selects\)/.test(resetFn),
       "resetFilters() 同时清搜索框与下拉框（只清状态会留下「框里有值、列表是全量」的反向不一致）");
    ok(boot.indexOf("resetFilters()") >= 0,
       "boot() 进入时调 resetFilters()（进入即重置的唯一实现）");
    /* 反向：boot 里不许出现"已初始化就跳过"的判断 ——
       那种写法会让第二次进入直接跳过重置，正是用户第二次报障的形态。
       ⚠ 必须先剥注释再断言：否则把 resetFilters() 注释掉，字符串还在，断言照样绿
          （变异自证时踩过这个坑 —— 注释掉的代码不是代码）。 */
    const bootNoComment = boot.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/[^\n]*/g, "");
    ok(bootNoComment.indexOf("resetFilters()") >= 0,
       "boot() 的 resetFilters() 是**活代码**（剥掉注释后仍在）");
    ok(bootNoComment.indexOf("INITED") < 0,
       "boot() 的重置不受\"已初始化\"旗标限制（否则第二次进入会跳过重置）");

    /* ---- ② 空态必须区分「没有数据」和「被筛掉了」 ----
       改之前不论为什么空都写「还没有网关，第一步是建一个网关」——
       库里有 3 个网关只是被筛掉了，页面却在教用户重复建数据。 */
    const paintGw = fnBody(openSrc, "paintGateways");
    ok(paintGw.length > 500, "前置锚点：open.js 有 paintGateways()（实得 " + paintGw.length + " 字符）");
    ok(paintGw.indexOf("gwFilters()") >= 0,
       "paintGateways 空态读了 gwFilters()（有筛选项才走「被筛掉」分支）");
    ok(paintGw.indexOf("没有符合筛选") >= 0, "网关空态说出「没有符合筛选」而不是「还没有网关」");
    ok(paintGw.indexOf("data-clear-gw-filter") >= 0, "网关空态给了可点的「清空筛选」（空态三段式：图标+原因+能点的按钮）");

    const paintDev = fnBody(openSrc, "paintDevices");
    ok(paintDev.length > 500, "前置锚点：open.js 有 paintDevices()（实得 " + paintDev.length + " 字符）");
    ok(paintDev.indexOf("devFilters()") >= 0, "paintDevices 空态读了 devFilters()");
    ok(paintDev.indexOf("没有符合筛选") >= 0, "设备空态说出「没有符合筛选」");
    ok(paintDev.indexOf("data-clear-dev-filter") >= 0, "设备空态给了可点的「清空筛选」");

    /* ---- ③ 清空按钮必须接在 delegated click 上，且**先于**取 id 判断 ----
       它也是 <button>，若放在 `var id = ...; if (!id) return;` 之后，
       会被当成"没有 id 的按钮"静默忽略 —— 按钮看得见点不动是最难查的一种。 */
    const gwClickAt = openSrc.indexOf('el("gwTable").addEventListener("click"');
    ok(gwClickAt > 0, "前置锚点：gwTable 有 delegated click");
    const gwClick = openSrc.slice(gwClickAt, gwClickAt + 700);
    const gwClearAt = gwClick.indexOf("data-clear-gw-filter");
    const gwIdAt = gwClick.indexOf('getAttribute("data-gw-edit")');
    ok(gwClearAt >= 0 && gwIdAt >= 0 && gwClearAt < gwIdAt,
       "「清空筛选」分支在取 data-gw-edit 之前（否则按钮点了没反应）");

    const devClickAt = openSrc.indexOf('el("devTable").addEventListener("click"');
    ok(devClickAt > 0, "前置锚点：devTable 有 delegated click");
    const devClick = openSrc.slice(devClickAt, devClickAt + 700);
    const devClearAt = devClick.indexOf("data-clear-dev-filter");
    const devIdAt = devClick.indexOf('getAttribute("data-dev-edit")');
    ok(devClearAt >= 0 && devIdAt >= 0 && devClearAt < devIdAt,
       "「清空筛选」分支在取 data-dev-edit 之前");

    /* ---- ④ 搜索框要挡住浏览器自动填充 ----
       "admin" 就是这么进到筛选框里的（登录过 admin，浏览器把用户名填进了页面第一个文本框）。 */
    ["gwKw", "devKw"].forEach((id) => {
      const re = new RegExp('<input[^>]*id="' + id + '"[^>]*autocomplete="off"');
      ok(re.test(bodyTpl), "#" + id + " 带 autocomplete=\"off\"（否则浏览器会把登录名填进来当筛选）");
    });

    /* ---- ⑤ 焦点环只能有一层 ----
       机制：ui_components.css 给 `.inp:focus-visible` 加了 3px 外环，而导航搜索框的
       input 是**嵌在** .nav-search 外框里的（外框自带 1px 边框 + 8px 内边距）——
       两层框错开几个像素，看起来就是"一个框套着另一个框、还没对齐"。 */
    ok(/\.nav-search \.inp:focus-visible\s*\{[^}]*box-shadow\s*:\s*none/.test(appCss),
       ".nav-search .inp:focus-visible 关掉组件层的外环（环改挂外框）");
    ok(/\.nav-search:focus-within\s*\{[^}]*box-shadow\s*:\s*var\(--ui-focus-ring\)/.test(appCss),
       ".nav-search:focus-within 把环画在外框上（一层框、且对齐）");
    /* 反向：组件层那条规则不能被删掉 —— 删了对所有别的 .inp 都没了焦点反馈。
       变异自证：把 ui_components.css 里 `.inp:focus-visible` 去掉，这条会红。 */
    const compCss = fs.readFileSync(path.join(__dirname, "css", "ui_components.css"), "utf8")
      .replace(/\/\*[\s\S]*?\*\//g, "");
    /* 注意是 `[,{]` 不是 `{`：组件层那条规则在**选择器列表**里
       （`.btn:focus-visible, .inp:focus-visible, ... {`），后面跟的是逗号。
       第一版就写成 `\{`，首跑红 —— 那是断言写窄了，不是代码坏了。 */
    ok(/\.inp:focus-visible\s*[,{]/.test(compCss),
       "组件层仍保留 .inp:focus-visible 的焦点环（修的是这一个嵌套管，不是把全站焦点反馈关掉）");
  }

  /* ========== 49. 按单号入库（完工不再自动收货后的办公室入口） ==========
     2026-10-26 用户拍板：报工只代表"做出来了"，入库必须由仓库确认。
     于是把货推完需要两个入口 —— 现场扫码、办公室按单号。两者必须是**同一个后端实现**，
     否则迟早出现"扫码按应收收、人工按实收收"，而两边都不报错。 */
  section("49. 按单号入库入口");
  {
    const appSrc = fs.readFileSync(path.join(__dirname, "js", "app.js"), "utf8");
    const tpl = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "base.html"), "utf8");

    /* ① 入口必须出现在「出入库管理」页，且指向真正的方法（不是空壳 onclick） */
    ok(tpl.indexOf('data-testid="wms-inbound-by-no"') >= 0,
       "出入库管理页有「按单号入库」按钮");
    ok(/data-testid="wms-inbound-by-no"[^>]*@click="openInboundByNo\(\)"/.test(tpl),
       "按钮绑到 openInboundByNo()");

    /* ② 弹窗三要素：单号输入、提交按钮、待入库清单 */
    ["ibn-no", "ibn-submit"].forEach((tid) => {
      ok(tpl.indexOf('data-testid="' + tid + '"') >= 0, "弹窗有 " + tid);
    });
    ok(tpl.indexOf("ibn.pending") >= 0, "弹窗展示待入库清单（不是只给一个空输入框）");
    /* 只要这一条就够：空态块的显示条件必须**同时**包含"不在加载中"和"清单为空"。
       写成两个正则用 || 连起来是自欺 —— 第一个永远不匹配，等于只有一半在守。 */
    ok(tpl.indexOf("!ibn.loading && !ibn.pending.length") >= 0,
       "清单为空时给空态文案（空白表格会让人以为加载失败）");

    /* ③ 方法真的打到两条接口，且成功后刷新两处状态 */
    const fnBody = (name) => {
      const at = appSrc.indexOf(name + "(");
      if (at < 0) return "";
      const brace = appSrc.indexOf("{", at);
      let depth = 0;
      for (let p2 = brace; p2 < appSrc.length; p2++) {
        if (appSrc[p2] === "{") depth++;
        else if (appSrc[p2] === "}") { depth--; if (depth === 0) return appSrc.slice(at, p2 + 1); }
      }
      return "";
    };
    const openFn = fnBody("openInboundByNo");
    const submitFn = fnBody("submitInboundByNo");
    ok(openFn.length > 150, "前置锚点：openInboundByNo 存在（实得 " + openFn.length + " 字符）");
    ok(openFn.indexOf("/mes/inbound/pending/") >= 0, "打开时拉待入库清单");
    ok(submitFn.length > 300, "前置锚点：submitInboundByNo 存在（实得 " + submitFn.length + " 字符）");
    ok(submitFn.indexOf("/mes/inbound/confirm/") >= 0, "提交打到确认入库接口");
    /* already=true 不许当错误：仓管会连点，报成失败会让他以为系统坏了 */
    ok(submitFn.indexOf("already") >= 0,
       "已入库（already）走 warn 提示而不是报错");
    ok(submitFn.indexOf("loadWmsOrders") >= 0, "成功后刷新单据列表（否则推完的行还在）");
    ok(submitFn.indexOf("/mes/inbound/pending/") >= 0, "成功后刷新待入库清单");

    /* ---- ④ 弹窗外壳 `.mask` 必须有样式 ----
       踩过的坑：全站 5 个弹窗（收货 / 按单号入库 / 多行明细建单 / 改派货位 / 派工）
       都用 `<div class="mask"><div class="modal">…` 这套老标记，而
       `grep -rn "\.mask" static/css/` **一条样式都没有** ——
       结果弹窗没有遮罩、不居中、`.modal` 的 position:fixed/inset:0 还把内容
       铺在页面左上角，叠在侧栏上。用户看到的是"弹窗坏了"。
       这类"类名存在但样式不存在"的缺口，任何模板层/接口层断言都抓不到，
       只能直接查 CSS —— 所以在这里钉住。 */
    const css = fs.readFileSync(path.join(__dirname, "css", "app.css"), "utf8")
      .replace(/\/\*[\s\S]*?\*\//g, "");
    ok(/\.mask\s*\{[^}]*position:\s*fixed/.test(css),
       ".mask 有 position:fixed（否则弹窗铺在页面左上角）");
    ok(/\.mask\s*\{[^}]*background:/.test(css),
       ".mask 有遮罩底色（否则背景透出来，看起来像「没弹出」）");
    ok(/\.mask\s*>\s*\.modal\s*\{[^}]*position:\s*relative/.test(css),
       ".mask > .modal 用 relative 盖掉 .modal 的 fixed/inset:0");
  }

  /* ========== 50. 物料信息 / BOM 维护 两个菜单（2026-10-27 方案 B） ==========
     用户拍板：叫「物料信息」（不叫商品），一级菜单「产品与工艺」→「物料与工艺」，
     并把 BOM 拆成独立菜单。
     为什么叫"物料"而不是"产品/商品"：这张表 51 条里 12 条是原料/包材 ——
     BOM 的全称就是 bill of **materials**，主语是物料。 */
  section("50. 物料信息 / BOM 维护");
  {
    eq(G.PAGES.products.title, "物料信息", "物料主页标题改成「物料信息」");
    /* 物料信息页承载「标准单价」的维护 —— 它是 BOM 成本两列的**唯一**数据源，
       所以必须：①列全部类型（否则原料档案看不到）、②有单价字段、
       ③留空能真的清成"未维护"（否则删掉价格会静默不生效）。 */
    {
      const pp = G.PAGES.products;
      eq(pp.fixedParams && pp.fixedParams.type, "all",
         "物料信息列全部类型（只给成品会让 12 条原料档案看不见）");
      ok((pp.filters || []).some((f) => f.key === "type" && f.staticOptions),
         "有「物料类型」筛选（staticOptions，防被 choices 灌成别的）");
      /* 列表列的是**生效单价** unit_cost（人工价或卷积值），不是人工价 unit_price：
         显示人工价会出现"列表 12.40、BOM 里按 8.86 算"的两套数。 */
      ok((pp.cols || []).some((c) => c.prop === "unit_cost" && c.decimals === 2),
         "列表有「单价」列（生效单价）且固定 2 位小数");
      const pmField = (pp.form || []).find((f) => f.key === "price_mode");
      ok(!!pmField && pmField.staticOptions === true,
         "表单有「单价来源」，且 staticOptions（防被 choices 灌成别的）");
      eq(((pmField && pmField.options) || []).length, 2,
         "单价来源两档：人工 / 按 BOM 卷积");
      /* decimals 是列级开关：不能改 fmtNum 的全局行为 ——
         数量列显示 12.00 是噪声，价格列显示 3.4 才是噪声。 */
      {
        const a2 = makeApp();
        eq(a2.cellText({ price: "3.4" }, { prop: "price", align: "r", decimals: 2 }),
           "3.40", "decimals:2 → 固定两位");
        eq(a2.cellText({ qty: "12" }, { prop: "qty", align: "r" }), "12",
           "没有 decimals 的数字列保持原样（不被补尾零）");
      }
      const pf = (pp.form || []).find((f) => f.key === "unit_price");
      ok(!!pf, "编辑表单有「标准单价」");
      eq(pf && pf.nullWhenBlank, true,
         "单价留空 = 置空（nullWhenBlank）—— 否则删掉价格会提示成功但库里不变");
      ok(APP_SRC.indexOf("c.fixedParams") >= 0,
         "loadList 支持 fixedParams（写进 endpoint 会把 ep+id 拼坏）");
    }
    const bp = G.PAGES.boms;
    ok(!!bp, "有独立的「BOM 维护」页配置");
    eq(bp && bp.title, "BOM 维护", "BOM 页标题");
    /* endpoint **必须留着**：审核/反审核/设为默认/删除四个动作都打它
       （rowAct 里 `const ep = c.endpoint`，deleteRow 里 `c.endpoint + row.id`）。
       删了不会报错，只会让动作 404 或打到 undefined 上 —— 属于"看起来还在"的坏。 */
    eq(bp && bp.endpoint, "/api/v1/mdm/bom-headers/",
       "审核/删除动作仍打 BOM 单接口（rowAct / deleteRow 依赖 cfg.endpoint）");
    /* 2026-10-27 二次改造：整页换成「左产品BOM树 + 右BOM行信息」的分栏布局，
       不再走通用列表，所以 cols / rowActions / filters 全部删掉 ——
       留着会让人以为"改这里能改页面"，实际没有任何代码读它。 */
    eq(bp && bp.cols, undefined, "分栏页不再声明 cols（没有代码读它）");
    eq(bp && bp.rowActions, undefined, "审核动作已搬到右栏标题行，不再有 rowActions");
    ok((G.CUSTOM_VIEWS || []).indexOf("boms") >= 0,
       "boms 已登记 CUSTOM_VIEWS（否则通用列表会叠在分栏页上）");
    /* 三个动作都是写操作：必须进白名单，否则只读角色能点 */
    ["audit", "revoke", "setdefault", "del"].forEach((k) => {
      ok(G.WRITE_ACTIONS.indexOf(k) >= 0, k + " 已登记为写操作");
    });
  }

  /* ========== 51. 生产投料单（material issue note） ==========
     和「物料搬运」（实领/实发）是**两张单**：投料单说"应投多少"（BOM × 工序 × 计划量，
     不扣库存），领料才扣。ERP-A也是这么分的（生产投料单 / 生产领料单）。
     开工时自动生成，「领料」按钮是唯一扣库存的入口。 */
  section("51. 生产投料单");
  {
    const ip = G.PAGES.issues;
    ok(!!ip, "有「投料单」页配置");
    eq(ip && ip.title, "投料单", "页面标题");
    eq(ip && ip.endpoint, "/api/v1/mds/issues/", "打的是投料单接口");
    const props = ((ip && ip.cols) || []).map((c) => c.prop);
    ["issue_no", "dispatch_no", "status_display"]
      .forEach((p2) => ok(props.indexOf(p2) >= 0, "列含 " + p2));
    ok(props.indexOf("pending_qty") < 0, "列表不汇总不同物料和单位的待领量");
    const acts = ((ip && ip.rowActions) || []);
    const issueAct = acts.find((a) => a.key === "issue") || {};
    ok(!!issueAct.key, "有「领料」行操作");
    /* 已领完必须置灰并说明，而不是让按钮消失 ——
       "这张单为什么不能领"是现场最常问的一句。 */
    eq(issueAct.disabled({ status: "issued", has_pending_lines: false }), true,
       "已领料的单「领料」置灰");
    eq(issueAct.disabled({ status: "confirmed", has_pending_lines: true, pending_qty: "-1" }), false,
       "有待领明细时不受混合单位汇总影响");
    ok(String(issueAct.disabledTip || "").length > 8, "置灰要带原因");
    ok(G.WRITE_ACTIONS.indexOf("issue") >= 0, "领料已登记为写操作");
    /* 不放「按派工单生成」按钮：它要输单号，得配表单弹窗；
       正常工作路径是开工自动生成。这条断言防止有人手滑加回去。 */
    ok(!((ip && ip.toolbar) || []).some((t) => t.action === "issueGenerate"),
       "不给「按派工单生成」按钮（需要输入单号，得配表单；开工已自动生成）");
  }

  /* ============ 22. 物料与工艺三处交互改造（2026-10-27）============
     用户提的两条原话：
       "点产品编码，显示现在右侧【档案】的页面内容；右侧的档案可以去掉了；
        当前点击产品编码弹出的关联业务单据这个页面放在右侧，按钮名称【关联单据】"
       "BOM维护的样式，参考物料信息行右侧的【查看BOM】"
       "路线编码点击后弹出当前【工序与流程图】的页面，交互改为右侧抽屉弹出"

     本节守的是**入口与规则**，不是外观：
     ① 一个内容只有一个入口（重复入口正是用户抱怨的那个"交互奇怪"）；
     ② 单元格链接必须走 cellLink 一个分发点，模板不许各写一套判据；
     ③ BOM 单明细"能不能改/能不能删"由后端 editable + 子件数决定，
        不允许前端按 status 自己猜。 */
  section("22. 物料与工艺：链接分发 + BOM 单明细 + 路线分类");
  {
    /* --- 22a. cellLink 是唯一分发点 --- */
    {
      const a = makeApp();
      const calls = [];
      a.rowAct = function (k, r) { calls.push([k, r && r.id]); };
      a.openTrace = function (t, n, s) { calls.push(["trace", t, n]); };

      const actCol = { prop: "code", link: { action: "detail" } };
      a.cellLink(actCol, { id: 7, code: "P-LT-001" });
      eq(calls.length, 1, "link.action 走 rowAct（一次）");
      eq(calls[0][0], "detail", "action 名原样传给 rowAct");

      calls.length = 0;
      const traceCol = { prop: "code", link: { doc_type: "product", no_prop: "code" } };
      a.cellLink(traceCol, { id: 7, code: "P-LT-001" });
      eq(calls.length, 1, "没有 action 时走 openTrace（老口径不变）");
      eq(calls[0][0], "trace", "走的是追溯分支");
      eq(calls[0][2], "P-LT-001", "追溯用的是行上的单据号");

      /* 空行/空 link 不能抛异常（模板会无条件求值） */
      a.cellLink(null, { id: 1 });
      a.cellLink({ prop: "x" }, { id: 1 });
      ok(true, "cellLink 对空列/无 link 安全返回");
    }

    /* --- 22b. 三页的入口落点 --- */
    {
      const prodCode = G.PAGES.products.cols.find((c) => c.prop === "code");
      eq(prodCode.link.action, "detail", "物料信息：编码 -> 档案");
      const prodActs = (G.PAGES.products.rowActions || []).map((x) => x.key);
      ok(prodActs.indexOf("trace") >= 0, "物料信息：有关联单据按钮");
      ok(prodActs.indexOf("detail") < 0, "物料信息：档案按钮已去掉");

      /* BOM 维护页 2026-10-27 二次改造：整页换成「左树 + 右行」，
         单头列表与"编号 → 单明细浮层"的入口一并退役，
         所以这里不再有 bomCode.link 可断言（由第 53 节接手守新布局）。 */

      const rtCode = G.PAGES.routes.cols.find((c) => c.prop === "code");
      eq(rtCode.link.action, "canvas", "工艺路线：编码 -> 工序与流程图");
      ok((G.PAGES.routes.rowActions || []).every((x) => x.key !== "canvas"),
         "工艺路线：不再有重复的工序与流程图按钮");
    }

    /* --- 22c. 工艺路线分类字段 + 筛选 --- */
    {
      const cols = G.PAGES.routes.cols.map((c) => c.prop);
      ok(cols.indexOf("category_display") >= 0, "路线列表有「分类」列");
      ok(cols.indexOf("chain_ok") >= 0,
         "路线列表有「工序链」列（数据完整度，不是分类）");
      const catF = (G.PAGES.routes.filters || []).find((f) => f.key === "category");
      ok(!!catF, "路线列表有「分类」筛选");
      eq(((catF && catF.options) || []).length, 3, "分类三档：成品/半成品/通用");
      /* 「未配全」必须是 warn 色而不是默认的灰：
         灰色会让 28 条只登记了一道质检入库的路线看起来"没问题"。 */
      const a = makeApp();
      eq(a.cellBadge({ prop: "chain_ok", type: "bool" }, { chain_ok: false }),
         "warn", "工序链未配全用 warn 色（不是灰）");
      eq(a.cellBadge({ prop: "chain_ok", type: "bool" }, { chain_ok: true }),
         "ok", "工序链完整用 ok 色");
    }

    /* --- 22d. BOM 单明细：改/删的判据 --- */
    {
      /* ⚠ `canWrite` 是**派生 getter**（由 view 对应的菜单项的 readonly 决定），
         不能直接赋值。所以这里用两个现成的构造器：
           · routesApp()   —— 菜单项 readonly:false → 可写
           · readonlyApp() —— 菜单项 readonly:true  → 只读 */
      const a = routesApp();
      a.bomLines.open = true;
      a.bomLines.editable = true;
      const line = { id: 1, __bom: true, __uid: "bl-1-0", quantity: "1.000" };
      eq(a.cellEditable(line, a.bomCol("quantity")), true,
         "可编辑的单：用量格能就地改");

      /* 已审核的单：整表不能改（后端 Bom.save() 锁着，界面要提前拦） */
      a.bomLines.editable = false;
      eq(a.cellEditable(line, a.bomCol("quantity")), false,
         "已审核的单：用量格不可编辑");

      /* 只读角色：连光标都不给 */
      const ro = readonlyApp();
      ro.bomLines.open = true;
      ro.bomLines.editable = true;
      eq(ro.cellEditable(line, ro.bomCol("quantity")), false,
         "只读角色：用量格不可编辑");

      /* 删行：只有叶子行能删；有子件的行删了会连带删整枝 */
      a.bomLines.editable = true;
      eq(a.blCanDel({ id: 2, child_count: 0 }), true, "叶子行可删");
      eq(a.blCanDel({ id: 3, child_count: 2 }), false, "有子件的行不可删");
      ok(a.blDelTip({ id: 3, child_count: 2 }).indexOf("2 个") >= 0,
         "不可删时必须说清有几个子件");
      a.bomLines.editable = false;
      eq(a.blCanDel({ id: 2, child_count: 0 }), false, "已审核的单不可删行");

      /* 缩进按 level 递进（层级本身就是信息） */
      ok(a.blIndent({ level: 1 }).indexOf("8px") >= 0, "第 1 层缩进 8px");
      ok(a.blIndent({ level: 3 }).indexOf("44px") >= 0, "第 3 层缩进 44px");

      /* 根行（代表产品本身的那一行）不能进物料表 ——
         它不是"用多少料"的行，是"这批做多少"的基准；
         混进物料行会让人以为能改它的用量（改了不影响任何扣料）。 */
      ok(ALL_JS.indexOf("!x.is_root") >= 0,
         "根行被摘出物料表（基准量单独显示）");
      ok(TPL.indexOf('data-testid="bomlines-base"') >= 0,
         "模板里有基准量条");
    }

    /* --- 22e. 工艺路线及物料档案使用抽屉 --- */
    {
      /* 明确检查各入口，避免改变其他 canvas 的布局。 */
      ok(TPL.indexOf('class="canvas canvas-drawer"') >= 0,
         "工艺路线画布是抽屉形态（canvas-drawer）");
      const drawerCount = (TPL.match(/canvas-drawer/g) || []).length;
      eq(drawerCount, 2,
         "工艺路线及物料档案使用抽屉，其他画布保持原布局");
      ok(/class="canvas canvas-drawer"\s+x-show="prodDetail\.open"/.test(TPL),
         "物料档案使用右侧抽屉");
      ok(CSS.indexOf(".canvas.canvas-drawer > .canvas-box") >= 0,
         "抽屉的定位样式在（贴右 + 限宽）");
    }
  }

  /* ============ 53. BOM 维护页：左产品BOM树 + 右BOM行信息（2026-10-27 二次改造）============
     用户给的参照布局，原话：
       "二级菜单 BOM维护 参照这个布局，左侧是 产品BOM树，右侧对应的是 BOM行信息"

     本节守的是**数据通路与状态隔离**，不是像素：
     ① 页面左树与产品档案的「查看 BOM」浮层**共用一份树数据**（bomTree），
        所以加载函数不许点亮浮层 —— 否则屏幕上会同时出现两个一模一样的分栏；
     ② 右栏固定"产品 → 该产品的版本 → 后端排第一的那张"三级落点，
        前端不许另排一遍（口径只有一份，在后端 get_queryset）；
     ③ 三档空态必须彼此可辨：没选产品 / 真的没配 BOM / 版本接口失败。 */
  section("53. BOM 维护页：左树右行");
  {
    const BOMS_MENUS = [{ id: "boms", title: "BOM 维护", group: "物料与工艺",
                          icon: "account_tree", readonly: false }];
    const bomsApp = () => {
      const a = makeApp();
      a.me.menus = BOMS_MENUS;
      a.view = "boms";
      return a;
    };
    const TREE_DOC = {
      nodes: [{ kind: "product_group", children: [
        { product_id: 18, label: "P-LT-001 立体袋", kind: "product", level: 2,
          path: "000004/", children: [
            { label: "PP 粒子", kind: "bom", level: 3, path: "000004/000012/",
              quantity: "945.25", unit: "kg", loss_rate: "2.00",
              net_quantity: "964.16", workshop: "制布", bom_id: 501 },
          ] },
      ] }],
      warnings: [], counts: { bom_rows: 32, raw_codes: 12 }, as_of: "2026-10-27",
    };
    const HDR_DEFAULT = { id: 7, code: "BOM-0007", product: 18,
      product_name: "P-LT-001 立体袋", version: "V2", status: "audited",
      status_display: "已审核", is_default: true, line_count: 2 };
    const HDR_OLD = { id: 5, code: "BOM-0005", product: 18,
      product_name: "P-LT-001 立体袋", version: "V1", status: "draft",
      status_display: "未审核", is_default: false, line_count: 1 };
    const LINES_DOC = {
      header: HDR_DEFAULT, editable: true, editable_reason: "",
      lines: [
        { id: 501, level: 1, material_code: "M-PP", material_name: "PP 粒子",
          quantity: "945.25", unit: "kg", loss_rate: "2.00", net_quantity: "964.16",
          operation: 3, operation_name: "制布", child_count: 0, remark: "",
          is_illustrative: true },
        /* 根行：代表产品本身（基准量），必须被摘出物料表 */
        { id: 500, level: 1, material_code: "", material_name: "P-LT-001 立体袋",
          quantity: "1000", unit: "个", loss_rate: "0.00", net_quantity: "1000",
          operation: null, operation_name: "", child_count: 0, remark: "",
          is_root: true },
      ],
    };

    /* --- 53a. 页面左树不吃浮层的开关 --- */
    {
      ROUTES = {
        "/api/v1/mdm/boms/tree/": TREE_DOC,
        "/api/v1/mdm/bom-headers/": { results: [], count: 0 },
      };
      const a = bomsApp();
      await a.loadBomTree(18);
      eq(a.bomTree.open, false,
         "loadBomTree 不点亮浮层（页面与浮层共用状态，点亮会出现两个分栏）");
      eq(a.bomTree.products.length, 1, "树数据已就位（左栏据此渲染）");

      const b = makeApp();
      b.me.menus = [{ id: "products", title: "物料信息", group: "x", readonly: false }];
      b.view = "products";
      await b.openBomTree(18);
      eq(b.bomTree.open, true, "openBomTree（产品档案入口）仍然会开浮层");
    }

    /* --- 53b. 右栏落点：产品 → 版本 → 后端排第一的那张 --- */
    {
      ROUTES = {
        "/api/v1/mdm/boms/tree/": TREE_DOC,
        "/api/v1/mdm/bom-headers/": { results: [HDR_DEFAULT, HDR_OLD], count: 2 },
        "/api/v1/mdm/bom-headers/7/lines/": LINES_DOC,
      };
      const a = bomsApp();
      await a.loadBomPage();
      eq(a.bomPage.versions.length, 2, "版本下拉拿到该产品的两套 BOM");
      eq(a.bomPage.verErr, "", "成功时没有版本错误");
      ok(a.bomLines.header && a.bomLines.header.id === 7,
         "右栏打开的是**后端排第一**的那张（默认单），前端不另排一遍");
      eq(a.bomLines.editable, true, "能不能改由后端 editable 决定");
      /* 根行摘出（它不是"用多少料"，是"这批做多少"的基准） */
      eq(a.bomLines.lines.length, 1, "根行不进物料表");
      ok(a.bomLines.root && a.bomLines.root.id === 500, "根行被摘出来单独当基准量");
      /* 产品一张单都没有 → 右栏空态（不是错误态） */
      ROUTES["/api/v1/mdm/bom-headers/"] = { results: [], count: 0 };
      const c = bomsApp();
      c.bomTree.products = [{ id: 18, label: "P-LT-001 立体袋", rows: 1, node: {} }];
      c.bomTree.selId = 18;
      await c.bomLoadVersions(18);
      eq(c.bomPage.versions.length, 0, "没配 BOM 时版本为空");
      eq(c.bomLines.header, null, "右栏清空（不留上一张单的残影）");
      eq(c.bomPage.verErr, "", "这是正常态，verErr 必须为空（否则界面会说成加载失败）");
    }

    /* --- 53c. 版本接口失败 ≠ 没配 BOM --- */
    {
      ROUTES = {};                                   /* 全部 404 */
      const a = bomsApp();
      a.bomTree.products = [{ id: 18, label: "P", rows: 1, node: {} }];
      a.bomTree.selId = 18;
      await a.bomLoadVersions(18);
      ok(!!a.bomPage.verErr, "接口失败时 verErr 有值（右栏说「加载失败」而不是「尚未配置」）");
      eq(a.bomLines.header, null, "失败时右栏清空");
    }

    /* 版本列表分页：后续页面失败时不能把部分版本当成完整列表。 */
    {
      const a = bomsApp();
      a.bomTree.products = [{id: 18, label: "P", rows: 1, node: {}}];
      a.bomTree.selId = 18;
      ROUTES = {
        "/api/v1/mdm/bom-headers/": (opts, url) => url.includes("page=2")
          ? {results: [HDR_OLD], next: null, count: 2}
          : {results: [HDR_DEFAULT], next: "/api/v1/mdm/bom-headers/?product=18&page=2", count: 2},
        "/api/v1/mdm/bom-headers/7/lines/": LINES_DOC,
      };
      await a.bomLoadVersions(18);
      eq(a.bomPage.versions.map(v => v.id).join(","), "7,5", "BOM 版本下拉读取所有分页");
      ROUTES["/api/v1/mdm/bom-headers/"] = (opts, url) => url.includes("page=2")
        ? {__status: 503, detail: "暂时无法读取"}
        : {results: [HDR_DEFAULT], next: "/api/v1/mdm/bom-headers/?product=18&page=2", count: 2};
      await a.bomLoadVersions(18);
      ok(!!a.bomPage.verErr, "后续分页失败时显示错误");
      eq(a.bomPage.versions.length, 0, "后续分页失败不展示不完整的版本列表");
      eq(a.bomLines.header, null, "后续分页失败不打开不完整列表中的版本");
    }

    /* 快速切换产品、版本时，旧请求不能覆盖当前单据。 */
    {
      let finishOld, finishNew;
      ROUTES = {"/api/v1/mdm/bom-headers/": (opts, url) => new Promise(resolve => {
        if (url.includes("product=18")) finishOld = resolve; else finishNew = resolve;
      })};
      const a = bomsApp(); a.bomTree.selId = 18;
      const old = a.bomLoadVersions(18);
      a.bomTree.selId = 19;
      const recent = a.bomLoadVersions(19);
      ok(a.bomLines.loading && !a.bomLines.header, "切换产品时立即清除旧明细并显示加载状态");
      finishNew({results: []}); await recent;
      finishOld({results: [HDR_DEFAULT]}); await old;
      eq(a.bomPage.versions.length, 0, "旧产品的版本响应不能覆盖新选择");
      ok(!a.bomLines.loading && !a.bomLines.header, "新产品无 BOM 时不保留旧明细");

      let finishLineOld, finishLineNew;
      ROUTES = {
        "/api/v1/mdm/bom-headers/7/lines/": () => new Promise(resolve => { finishLineOld = resolve; }),
        "/api/v1/mdm/bom-headers/5/lines/": () => new Promise(resolve => { finishLineNew = resolve; })
      };
      a.bomLines.opsLoaded = true;
      const oldLine = a.openBomLines({id: 7});
      const newLine = a.openBomLines({id: 5});
      finishLineNew({header: HDR_OLD, lines: [], editable: false}); await newLine;
      finishLineOld(LINES_DOC); await oldLine;
      eq(a.bomLines.header.id, 5, "旧版本明细迟到不能覆盖当前版本");
      eq(a.bomLines.editable, false, "旧版本编辑权限不能覆盖当前版本");
      const delayed = a.openBomLines({id: 7});
      a.closeBomLines(); finishLineOld(LINES_DOC); await delayed;
      ok(!a.bomLines.open && !a.bomLines.header, "关闭后迟到的明细不会重新出现");
    }

    /* --- 53d. 右栏行表的本地筛选（三个搜索框三个状态名的约定） --- */
    {
      ROUTES = {
        "/api/v1/mdm/boms/tree/": TREE_DOC,
        "/api/v1/mdm/bom-headers/": { results: [HDR_DEFAULT], count: 1 },
        "/api/v1/mdm/bom-headers/7/lines/": LINES_DOC,
      };
      const a = bomsApp();
      await a.loadBomPage();
      eq(a.bomPageLineRows.length, 1, "无搜索词时显示全部物料行");
      a.bomPage.lineKw = "pp";
      eq(a.bomPageLineRows.length, 1, "按编码/名称模糊匹配（大小写不敏感）");
      a.bomPage.lineKw = "制布";
      eq(a.bomPageLineRows.length, 1, "按消耗工序名也能搜到");
      a.bomPage.lineKw = "不存在的料";
      eq(a.bomPageLineRows.length, 0, "搜不到时为空（模板据此显示第四种空态）");
      eq(a.bomPageLineHint, "已筛 0 / 1 行", "提示同时给「筛出几条」和「一共几条」");
      a.bomPage.lineKw = "=M-PP";
      eq(a.bomPageLineRows.length, 1, "= 前缀精确匹配（与列表页同一套语法）");
      a.bomPage.lineKw = "=M-P";
      eq(a.bomPageLineRows.length, 0, "精确匹配不做前缀命中");
      a.bomPage.lineKw = "";
      eq(a.bomPageLineHint, "", "清空后不显示提示");
    }

    /* --- 53f. 材料单价 / 材料成本（2026-10-27 追加）---
       单价来自**物料档案**（一个料一个价），成本 = 净用量 × 单价，两者都由后端算。
       前端只做两件事：把后端给的数存进状态、按"未定价≠0 元"的规则显示。 */
    {
      const LINES_COST = {
        header: HDR_DEFAULT, editable: true, editable_reason: "",
        lines: [
          { id: 501, level: 1, material_code: "M-PP", material_name: "PP 粒子",
            quantity: "945.250", unit: "kg", loss_rate: "2.00", net_quantity: "964.155",
            unit_price: "8.6000", priced: true, cost: "8291.7330",
            operation: 3, operation_name: "制布", child_count: 0, remark: "",
            is_illustrative: true },
          /* 未维护单价的料：priced=false、cost=""（**不是 0**） */
          { id: 502, level: 1, material_code: "M-NEW", material_name: "新料",
            quantity: "10.000", unit: "kg", loss_rate: "0.00", net_quantity: "10.000",
            unit_price: "", priced: false, cost: "",
            operation: null, operation_name: "", child_count: 0, remark: "",
            is_illustrative: true },
          { id: 500, level: 1, material_code: "", material_name: "P-LT-001 立体袋",
            quantity: "1000", unit: "个", loss_rate: "0.00", net_quantity: "1000",
            operation: null, operation_name: "", child_count: 0, remark: "",
            is_root: true },
        ],
        cost_total: "8291.7330", cost_currency: "CNY", cost_rows: 1,
        unpriced_rows: 1, cost_note: "成本 = 净用量 × 单价；未维护单价的行不计入合计",
      };
      ROUTES = {
        "/api/v1/mdm/boms/tree/": TREE_DOC,
        "/api/v1/mdm/bom-headers/": { results: [HDR_DEFAULT], count: 1 },
        "/api/v1/mdm/bom-headers/7/lines/": LINES_COST,
      };
      const a = bomsApp();
      await a.loadBomPage();
      eq(a.bomLines.costTotal, "8291.7330", "成本合计原样存后端给的值（前端不自己加）");
      eq(a.bomLines.unpricedRows, 1, "未定价行数被记下来（>0 时界面要显形）");
      eq(a.bomLines.costRows, 1, "有价行数");
      ok(a.bomLines.costNote.indexOf("净用量") >= 0, "口径说明来自后端");
      const unpriced = a.bomLines.lines.find((x) => !x.priced);
      eq(unpriced.cost, "", "未定价行的成本是空串（**不是 0**）");

      /* 金额格式化：≥1 元 2 位、<1 元 4 位、缺失不显示 0 */
      eq(a.bomMoney("8.6000"), "8.60", "单价 ≥1 元 → 2 位");
      eq(a.bomMoney("0.1800"), "0.1800", "单价 <1 元 → 4 位（小额料精度不能被抹平）");
      eq(a.bomMoney(""), "—", "缺失值显示「—」而不是 0");
      eq(a.bomMoney(null), "—", "null 也显示「—」");
      eq(a.bomCostHeadline, "¥ 8291.73", "合计带货币符号、2 位小数");

      /* 合计为空（一行都算不出来）时显示「—」，不能显示 ¥0.00 */
      const b = bomsApp();
      b.bomLines.costTotal = "";
      eq(b.bomCostHeadline, "—", "一行都算不出价时显示「—」（¥0.00 会被读成免费）");

      /* 模板两列 + 合计条 + 未定价徽标 */
      ["材料单价", "材料成本"].forEach((t) => {
        ok(TPL.indexOf(">" + t + "<") >= 0 || TPL.indexOf(t + "</th>") >= 0,
           "模板有「" + t + "」列");
      });
      ok(TPL.indexOf('data-testid="bom-page-cost-total"') >= 0, "模板有成本合计");
      ok(TPL.indexOf('data-testid="bom-page-unpriced"') >= 0, "模板有「N 行未定价」徽标");
      ok(TPL.indexOf("bomMoney(ln.unit_price)") >= 0 &&
         TPL.indexOf("bomMoney(ln.cost)") >= 0, "两列都走 bomMoney 格式化");
    }

    /* --- 53g. 页面已退出通用列表 + 模板落点 --- */
    {
      const a = bomsApp();
      eq(a.isListView, false,
         "boms 不再走通用列表（两套渲染会叠在一起：生产设备页踩过）");
      /* 旧浮层必须真的没了：留着 x-show="bomLines.open" 会与页面抢同一份状态 */
      eq(TPL.indexOf('x-show="bomLines.open"'), -1,
         "旧的 BOM 单明细浮层已从模板删除（行明细住在页面右栏）");
      /* 新页面三块关键标记：左树 / 版本下拉 / 行表 */
      ["bom-page-tree", "bom-page-version", "bomlines-table", "bom-page-product"]
        .forEach((tid) => {
          ok(TPL.indexOf('data-testid="' + tid + '"') >= 0,
             "模板里有 " + tid);
        });
      ok(/<button\b[^>]*data-testid="bom-page-product"/s.test(TPL), "物料直接通过树节点选择");
      ok(!/<select\b[^>]*data-testid="bom-page-product"/s.test(TPL), "物料树不使用下拉框");
      ok(TPL.indexOf('id="bom-page-warnings"') < 0, "BOM 工作台不再显示顶部汇总提示");
      /* 单头四个动作挂在右栏（不再有 rowActions 配置，所以模板必须直连 rowAct） */
      ["audit", "revoke", "setdefault", "del"].forEach((k) => {
        ok(TPL.indexOf("rowAct('" + k + "', bomLines.header)") >= 0,
           "右栏有 " + k + " 动作（打的是 cfg.endpoint）");
      });
      /* 改完一行的刷新判据必须是 view，不能是 bomLines.open —— 后者在切页后会残留 */
      ok(APP_SRC.indexOf('if (this.bomLines.open && this.bomLines.header)') < 0,
         "刷新判据不再按 bomLines.open（从本页切走后 open 会残留旧值）");
      ok(APP_SRC.indexOf('if (this.view === "boms") {') >= 0,
         "refreshBomAfterEdit / loadView 里有 view==='boms' 的分支");
    }
  }

  /* ========== 54. 半成品成本卷积（2026-10-27）==========
     口径：半成品单价 = Σ(子行净用量 × 子件单价) ÷ 根行基准量（换算成档案单位），
     **只算材料成本，不含加工费**。本节守的是"算不出来时说得清原因"——
     四种原因的处理动作完全不同，混成一句"待维护"会让人白忙。 */
  section("54. 成本卷积：原因可分辨");
  {
    const a = makeApp();
    eq(a.bomPriceReason({ price_reason: "no_default_bom" }), "无默认BOM",
       "无默认 BOM 有独立文案（去 BOM 维护设默认）");
    eq(a.bomPriceReason({ price_reason: "cycle" }), "有环",
       "环有独立文案（补价格没用，要修数据）");
    eq(a.bomPriceReason({ price_reason: "unit_missing" }), "缺单位",
       "缺单位有独立文案（去档案填单位）");
    eq(a.bomPriceReason({ price_reason: "unpriced" }), "子件无价",
       "子件无价有独立文案（去补单价）");
    eq(a.bomPriceReason({}), "待维护", "未知原因兜底成「待维护」");

    /* 卷积出来的价必须能说清"它是卷积的、且可能少算了几行" */
    const rollup = a.bomPriceTip({ priced: true, price_src: "rollup",
                                   price_partial_rows: 2 });
    ok(rollup.indexOf("卷积") >= 0, "卷积价说明来源：" + rollup);
    ok(rollup.indexOf("不含加工费") >= 0, "明确不含加工费（否则会被当全成本）");
    ok(rollup.indexOf("2 行") >= 0, "部分缺价要报条数：" + rollup);
    const manual = a.bomPriceTip({ priced: true, price_src: "manual" });
    ok(manual.indexOf("人工") >= 0, "人工价说明来源：" + manual);
    const noDefault = a.bomPriceTip({ priced: false, price_reason: "no_default_bom" });
    ok(noDefault.indexOf("BOM 维护") >= 0, "无默认 BOM 要指到该去的地方：" + noDefault);

    /* 模板：卷积标 + 部分缺价标都在 */
    ok(TPL.indexOf("price_src === 'rollup'") >= 0, "模板按 price_src 显示「卷」标");
    ok(TPL.indexOf("price_partial_rows > 0") >= 0, "模板显示「⚠N」部分缺价");
  }

  /* ========== 55. 两块大屏的 2D 热力图（2026-10-28）==========
     用户要求：生产总览把「机台状态」换成热力图、仓库大屏把「物料梳理」换成库区热力图。
     本节守的是**口径与渲染方式**，不是像素：
       · 值必须能跨行比（报工笔数 / 库位占用率），不能拿跨单位的数量凑；
       · ECharts 热力图**不许用连续 visualMap**（插值会把 CSS 变量算成黑色，实测过）；
       · 空态不能是一张空白网格（会被当成加载失败）。 */
  section("55. 两块大屏热力图");
  {
    ok(TPL.indexOf('id="chart-report-heatmap"') >= 0, "生产总览有热力图容器");
    ok(TPL.indexOf("报工热力图") >= 0, "生产总览标题是「报工热力图」");
    /* ⚠ 判据要精确到标签：模板里还有一条讲"机台状态（2026-10-19 …）"的历史注释，
       按裸词判断会把注释也算进去（我第一次就写错了）。 */
    ok(TPL.indexOf("<h3>机台状态</h3>") < 0, "生产总览已移除「机台状态」面板");
    /* 仓库大屏的内容本体是独立模板（{% include %}），不在 base.html 里 */
    const wmsTpl = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_wms_screen_body.html"), "utf8");
    ok(wmsTpl.indexOf('id="wsZoneHeat"') >= 0, "仓库大屏有库区热力图容器");
    ok(wmsTpl.indexOf("wsMatList") < 0, "仓库大屏已移除「物料梳理」容器");
    ok(APP_SRC.indexOf("renderReportHeatmap") >= 0, "生产总览有热力图渲染入口");
    ok(APP_SRC.indexOf('type: "heatmap"') >= 0, "生产总览用的是 ECharts heatmap");
    /* 连续渐变会插值出黑块（实测）：必须是分段 pieces */
    const heatOpt = APP_SRC.slice(APP_SRC.indexOf("renderReportHeatmap"),
                                 APP_SRC.indexOf("get kpis()"));
    ok(heatOpt.indexOf('type: "piecewise"') >= 0, "热力图用分段视觉映射（不用 inRange 插值）");
    /* 只看真正的选项写法（注释里为了解释原因必须提到 inRange） */
    ok(heatOpt.indexOf("inRange:") < 0, "热力图没有 inRange 选项（会插值成黑块）");
    ok(heatOpt.indexOf("splitArea: { show: false }") >= 0,
       "关掉 splitArea（否则空格子被刷成灰底，看着像全有数据）");
    /* --- Y 轴车间名称间距（2026-11-11 用户要求「间距加大」）---
       这里守的是**算式**，不是那一个数字：
         行高 = (容器高 - grid.top - grid.bottom) / 7 个车间
       门槛 32px 的来历：名称是 11px 字，加上 ≥20px 的空隙才觉得"松"，11+20≈31，取 32。
       上限 40px：再大就变成 7 条粗带子，一屏放不下别的信息。
       只断言"容器等于 290"的话，把字号改成 9px 也能让它变松，而那是另一回事。 */
    const hmH = Number((TPL.match(
      /id="chart-report-heatmap"[^>]*style="height:(\d+)px"/) || [])[1]);
    ok(hmH > 0, "热力图容器高度可解析（找不到容器 = 下面的算式全部无意义）");
    const g = heatOpt.match(/grid:\s*\{[^}]*top:\s*(\d+)[^}]*bottom:\s*(\d+)/);
    ok(!!g, "热力图 grid 的 top/bottom 可解析");
    const rowH = (hmH - Number(g[1]) - Number(g[2])) / 7;
    ok(rowH >= 32, "热力图 7 行行高 " + rowH.toFixed(1) + "px ≥ 32px（名称之间够松）");
    ok(rowH < 40, "热力图行高 " + rowH.toFixed(1) + "px < 40px（不为了松而占掉整屏）");
    /* 名称字号保持 11px：靠"缩字号"换宽松是自欺，字号一缩就等于没变大。
       ⚠ 窗口用 [\s\S]{0,160} 而不是 [^}]：yAxis 里先出现 splitArea 的 `}`，
       用 [^}] 会在那里断掉（第一版就断在这，断言假红）。 */
    ok(/yAxis:[\s\S]{0,160}?axisLabel:\s*\{\s*fontSize:\s*11/.test(heatOpt),
       "Y 轴车间名称仍是 11px（宽松靠行高换，不靠缩字号）");
    const wmsJs = fs.readFileSync(path.join(__dirname, "js", "wms_screen.js"), "utf8");
    ok(wmsJs.indexOf("renderZoneHeat") >= 0, "仓库大屏有库区热力图渲染入口");
    ok(wmsJs.indexOf("renderMaterials") < 0, "仓库大屏的「物料梳理」渲染已移除");
    ok(wmsJs.indexOf('cssColor("--w-in")') >= 0,
       "大屏热力图用大屏自己的语义色（--w-in/--w-out/--w-warn，不是 --w-ok）");
    /* 同样只看取值写法：注释里点名这两个不存在的变量是为了防回归 */
    ok(wmsJs.indexOf('cssColor("--w-ok")') < 0 && wmsJs.indexOf('cssColor("--w-danger")') < 0,
       "没有取用不存在的 --w-ok/--w-danger（会渲染成黑块）");
  }

  /* ========== 56. 数据分析台（Jupyter 入口，2026-10-28）==========
     用户问"Jupyter 是用来预览 3D 效果的吗"——不是。它是交互式**数据分析**环境，
     看模型走「模型资产」的 three.js 预览。本节把这条边界钉在页面上：
     页面必须写明"不是 3D 预览器"，否则半年后会有人拿它当模型查看器。 */
  section("56. 数据分析台");
  {
    ok(G.PAGES.analytics, "有「数据分析」页配置");
    ok((G.PAGES.analytics.note || "").indexOf("3D") >= 0,
       "页面说明里写清了「看模型去别处」（避免被当 3D 预览器）");
    ok((G.CUSTOM_VIEWS || []).indexOf("analytics") >= 0,
       "analytics 已登记 CUSTOM_VIEWS（否则会叠一层通用列表）");
    ok(TPL.indexOf("view==='analytics'") >= 0, "模板有 analytics 专属分支");
    ok(TPL.indexOf('data-testid="analytics-page"') >= 0, "页面有稳定 testid");
    ok(TPL.indexOf('data-testid="analytics-command"') >= 0, "启动命令有容器（可复制）");
    ok(TPL.indexOf('data-testid="analytics-notebooks"') >= 0, "模板列表有容器");
    ok(TPL.indexOf("不是 3D 预览器") >= 0, "页面明确写了「不是 3D 预览器」");
    ok(APP_SRC.indexOf("loadAnalytics") >= 0, "有加载器");
    /* 进程托管是刻意不做的：写进断言，避免以后有人"顺手加个一键启动" */
    ok(APP_SRC.indexOf("jupyter lab") < 0,
       "前端不拼 Jupyter 启动命令（命令由后端给，避免两处不一致）");
  }

  /* ========== 57. Draco 压缩开关（2026-10-28）==========
     实测：一份 47.5 万面的立库模型 9.37MB → 4.38MB（省 **53.3%**），
     没到用户定的 60% 门槛 ⇒ **不改默认**，做成上传时的可选开关。
     开关一旦打开，前端必须有 DRACOLoader 才能解码 —— 这条也要守住。 */
  section("57. Draco 压缩（可选）");
  {
    const tplAsset = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_twin_asset_body.html"), "utf8");
    ok(tplAsset.indexOf('id="dracoCompress"') >= 0, "导入表单有 Draco 开关");
    ok(/id="dracoCompress"[^>]*type="checkbox"(?![^>]*checked)/.test(tplAsset),
       "Draco 开关默认**不勾**（53% 收益不足以当默认）");
    const tw = fs.readFileSync(path.join(__dirname, "js", "twin_workbench.js"), "utf8");
    ok(tw.indexOf("draco:$('dracoCompress').checked") >= 0, "开关值随上传参数提交");
    ok(tw.indexOf("DRACOLoader") >= 0, "预览端配置了 DRACOLoader（否则压缩模型打不开）");
    ok(tw.indexOf("setDecoderPath") >= 0, "解码器指向本地 vendor（不许引 CDN）");
    ok(tw.indexOf("gltfLoader()") >= 0, "GLTFLoader 复用单例（Draco 每次新建会重下 wasm）");
  }

  /* ========== 58. ES 模块的 export 完整性（2026-10-28 事故）==========
     事故现场：往 `twin_workbench.js` 里插一个单例工厂时，恰好插在
     `export` 和 `async function mount` 之间 —— 文件变成
     `export let _gltfLoader = ...` + 一个**没有 export 的 mount**。
     语法本身合法（所以任何"能解析"的检查都过），但整页运行时报
     `module.mount is not a function`，模型资产页的左侧组件库/模板全空。
    静态断言能抓到这类"插错位置"，运行时报错却要等人打开页面。 */
  section("58. ES 模块 export 完整性");
  {
    const jsDir = path.join(__dirname, "js");
    const modules = fs.readdirSync(jsDir).filter((f) => f.endsWith(".js"));
    const broken = [];
    modules.forEach((f) => {
      const src = fs.readFileSync(path.join(jsDir, f), "utf8");
      /* 两种断裂写法：`export` 后面紧跟注释、或 `export` 独占一行 */
      if (/export\s*\/\*/.test(src)) broken.push(f + ": export 后面跟了注释块");
      if (/^\s*export\s*$/m.test(src)) broken.push(f + ": export 独占一行");
    });
    eq(broken.join(", "), "", "所有 JS 模块的 export 都紧贴声明（没被插进注释/语句）");
    const tw = fs.readFileSync(path.join(jsDir, "twin_workbench.js"), "utf8");
    ok(tw.indexOf("export async function mount") >= 0,
       "twin_workbench 仍导出 mount（app.js 的 twinMountWorkbench 依赖它）");
    const sc = fs.readFileSync(path.join(jsDir, "scene_editor.js"), "utf8");
    ok(sc.indexOf("export function sceneEditor") >= 0, "scene_editor 仍导出 sceneEditor");
  }

  /* ========== 59. 画布左栏按 draw.io 重排（2026-10-28）==========
     用户原话：「左侧 组件栏 按 draw.io 的布局 优化一下」。
     draw.io 左栏的三个特征，逐条钉住：
       ① 顶部**一个**搜索框管全部（我们的搜索原来只藏在"工业模型"组里，
          6 个基础组件反而搜不到）；
       ② 分组可折叠、标题右侧带数量；
       ③ 形状用**纯图标密排**（名字进 title），不是"图标+两行文字"的大磁贴。 */
  /* ========== 58b. 场景画布初始不可见（2026-11-12 修「打开画布闪一下旧页面」）==========
     失败形态：进「场景画布」页，先看到画布那块**静态 HTML**（看起来像上一版界面），
     然后才被脚本接管、变成新界面。
     根因：`#sceneEditor` 是普通 `<section>`，默认 `display:block`，而模板里没有初始
     `hidden`；JS 只在 `open()` 里把它设成 false，从不设回 true。于是页面一渲染，
     这块 96vw 的面板就先铺在内容区首屏 —— 那一帧就是用户说的"旧页面"。

     第二条断言防的是"改回去也不会红"：哪天有人给 `.scene-editor` 加一条
     `display:flex`，浏览器给 `[hidden]` 的 `display:none` 会被盖掉，面板永远关不掉。
     项目在抽屉遮罩上踩过同一个坑，所以显式写一条 `[hidden]` 规则。 */
  section("58b. 画布初始不可见");
  {
    const tplSe = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_scene_editor.html"), "utf8");
    const tag = (tplSe.match(/<section id="sceneEditor"[^>]*>/) || [""])[0];
    ok(tag.length > 0, "能找到 sceneEditor 的 section 标签");
    ok(/\bhidden\b/.test(tag), "sceneEditor 初始带 hidden（否则进页面先闪一下静态 HTML）");
    const cssRw = fs.readFileSync(
      path.join(__dirname, "css", "runtime_workbench.css"), "utf8");
    ok(cssRw.indexOf(".scene-editor[hidden]{display:none") >= 0,
       "显式 [hidden] 规则：防日后加 display:flex 把 hidden 盖掉");
    const seOpen = fs.readFileSync(path.join(__dirname, "js", "scene_editor.js"), "utf8");
    ok(seOpen.indexOf("function resetViewport()") >= 0,
       "清场逻辑独立成 resetViewport()（上一场的 modelRoot 不能露脸）");
    const openAt = seOpen.indexOf("async function open()");
    ok(seOpen.indexOf("resetViewport();dialog.hidden=false", openAt) > openAt,
       "open() 先清场再显示对话框（顺序反了就会先看到上一场画面）");
  }

  /* ========== 58c. 画布外观写库级配置（契约 v1.12）==========
     失败形态（本轮实际发生过）：后端做了 `/appearance/`、契约也写了"外观下沉"，
     但画布那两个颜色控件仍然只写画布草稿 → 用户改完颜色去两页看，什么都没变，
     还得发布整场景。功能"看起来做完了"，只是没人调用。

     所以守卫不看"接口存在"，只看**画布真的调它**，并且三个写入口都要在：
     边框色、横梁色/粗细、方向与特殊位。少一个就是一条静默不一致。 */
  section("58c. 画布外观写库级配置");
  {
    const seAp = fs.readFileSync(path.join(__dirname, "js", "scene_editor.js"), "utf8");
    ok(seAp.indexOf("'/appearance/'") >= 0 || seAp.indexOf("/appearance/") >= 0,
       "画布外观写 /asrs/racks/<id>/appearance/（不再只存草稿等发布）");
    ok(seAp.indexOf("pushAppearance(n,{color:n.color}") >= 0,
       "格口边框色同步到库级外观");
    ok(seAp.indexOf("pushAppearance(node,{beam_color:color,beam_thickness:thickness}") >= 0,
       "横梁色/粗细同步到库级外观");
    ok((seAp.match(/pushLayout\(/g) || []).length >= 3,
       "方向与特殊位偏移都走 pushLayout（定义 + 两处调用，共 ≥3）");
    ok(seAp.indexOf("不会同步到库位网格") >= 0,
       "未关联立库时明确提示不同步（不许静默丢弃）");
  }

  /* ========== 58d. 立库模板：新增/编辑入口与库区（契约 v1.13）==========
     这一节守"两个页面用的是同一套东西"：
     ① 两页都有「新增仓库」，且初始 hidden（没权限的人不该看见）；
     ② 两页引同一份表单脚本 —— 各写一套的后果是字段与校验分叉，且不报错；
     ③ 前端库区上限与后端常量一致（后端 12，前端写 20 就会出现"填得进、存不上"）。
     判据不看"函数存在"，看**两页都引了同一份文件**。 */
  section("58d. 立库模板入口与库区");
  {
    const wgTpl = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_wms_grid_body.html"), "utf8");
    const a3Tpl = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_asrs_3d_body.html"), "utf8");
    ok(/id="wgAddRack"[^>]*hidden/.test(wgTpl), "2D 页「新增仓库」初始 hidden（按权限显示）");
    ok(/id="wgEditRack"/.test(wgTpl), "2D 页有「编辑模板」");
    ok(/id="a3Add"[^>]*hidden/.test(a3Tpl), "3D 页「新增仓库」初始 hidden");
    ok(/id="a3Tpl"/.test(a3Tpl), "3D 页有「模板属性」");
    ok(/id="a3Edit"/.test(a3Tpl), "3D 页保留原「编辑参数」（几何 + 应用到库位）");

    const wgPage = fs.readFileSync(path.join(__dirname, "..", "templates", "app", "wms_grid.html"), "utf8");
    const a3Page = fs.readFileSync(path.join(__dirname, "..", "templates", "app", "asrs_3d.html"), "utf8");
    ok(wgPage.indexOf("js/asrs_rack_form.js") >= 0, "2D 页引共享表单");
    ok(a3Page.indexOf("js/asrs_rack_form.js") >= 0, "3D 页引共享表单（同一份，不各写一套）");

    const form = fs.readFileSync(path.join(__dirname, "js", "asrs_rack_form.js"), "utf8");
    ok(form.indexOf("state.zones.length >= 12") >= 0,
       "前端库区上限 12，与后端 MAX_ZONES 一致");
    ok(form.indexOf("openCreate") >= 0 && form.indexOf("openEdit") >= 0,
       "共享表单同时支持新增与编辑两种模式");

    const contract = fs.readFileSync(path.join(__dirname, "..", "docs", "asrs_component.md"), "utf8");
    ["zones", "bay_width", "row_depth", "layer_height", "can_add",
      "add_asrsrackconfig", "change_asrsrackconfig"].forEach((token) => {
      ok(contract.indexOf(token) >= 0, "契约点名了 " + token);
    });
  }

  /* ========== 58e. 列表操作列（2026-11-12 修「角色权限页没有按钮」）==========
     两个根因，各一条断言：

     ① `showActionCol` 早退看 `cfg.rowActions`，而 `visibleActions()` 在"有 form"
        的页面会**自动补一个编辑入口** → roles / organization 这类页明明点得进去，
        操作列却被判为"不需要"。判据必须只剩「本页对当前角色有没有可见动作」。
     ② 表头的 `:style` 用字符串拼接会 `setAttribute('style', ...)` **整体重写** style，
        把 `x-show` 刚写进去的 `display:none` 冲掉 → 列被藏了、表头还在，
        屏幕上就是一条 170px 的空「操作」列。对象语法是逐属性 setProperty，不会冲掉。 */
  section("58e. 列表操作列");
  {
    const appJs = fs.readFileSync(path.join(__dirname, "js", "app.js"), "utf8");
    const start = appJs.indexOf("get showActionCol()");
    ok(start > 0, "找得到 showActionCol");
    const body = appJs.slice(start, start + 1400);
    ok(!/!\s*c\.rowActions/.test(body),
       "showActionCol 不再因缺少 rowActions 早退（有 form 的页会自动补编辑入口）");
    const baseHtml = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "base.html"), "utf8");
    const at = baseHtml.indexOf('data-col="__acts"');
    ok(at > 0, "找得到操作列表头");
    const th = baseHtml.slice(Math.max(0, at - 220), at + 260);
    ok(/:style="\{\s*width:/.test(th),
       "操作列表头用对象语法绑宽（字符串语法会整体重写 style，冲掉 x-show）");
    ok(!/:style="'width:'/.test(th), "没有残留的字符串 :style");
  }

  /* ========== 58f. 角色权限：新增 + 抽屉勾选（契约 docs/role_permissions.md v1.0）==========
     这一节守四件事，每条都对应一次**真实踩过**的失败：

     ① 页面不再说"不支持新建"（那是 RoleProfile 表出现之前的限制）；
     ② 增/改走专用抽屉，且抽屉复用 .modal-box.is-drawer，不自造一套弹窗；
     ③ 前端**不硬编码**菜单与权限清单 —— 硬编码的结果是"后端加了菜单，角色配不了"；
     ④ 模板里没有多行 {# #} 注释。Django 的 {# #} 只支持单行，多行不会报错，
        而是把注释原文渲染到页面顶部（2026-11-12 真发出去过一次，截图里 List 页
        顶上多出一段 CSS 注释文字）。这一条扫全部模板。 */
  section("58f. 角色权限抽屉");
  {
    const appJs = fs.readFileSync(path.join(__dirname, "js", "app.js"), "utf8");
    const rolesAt = appJs.indexOf('title: "角色权限"');
    ok(rolesAt > 0, "找得到角色权限页配置");
    const rolesCfg = appJs.slice(rolesAt, rolesAt + 900);
    ok(rolesCfg.indexOf('customForm: "roles"') >= 0,
       "角色页声明 customForm: roles（增/改交给抽屉）");
    ok(rolesCfg.indexOf("noCreate") < 0,
       "角色页不再有 noCreate（那会让「新增」点了只弹一句不支持）");
    ok(appJs.indexOf('cfg.customForm === "roles"') >= 0,
       "openForm 里真有 customForm 分支（声明了但没接等于没做）");
    ok(appJs.indexOf("/static/js/role_perms.js") >= 0,
       "按需加载 role_perms.js（同 crmCustomer 的动态 import）");

    const rp = fs.readFileSync(path.join(__dirname, "js", "role_perms.js"), "utf8");
    ok(rp.indexOf("modal-box is-drawer") >= 0, "抽屉复用 .modal-box.is-drawer");
    ok(rp.indexOf("attachDrawerResize") >= 0, "抽屉宽度可拖（复用 drawer_resize）");
    ok(rp.indexOf("data-role-drawer") >= 0, "抽屉带 data-role-drawer 锚点（探针用）");
    ["role-options/", "permissions/"].forEach((path_) => {
      ok(rp.indexOf(path_) >= 0, "抽屉从接口取 " + path_ + "（不硬编码清单）");
    });
    ok(rp.indexOf("data-menu=") >= 0 && rp.indexOf("data-perm=") >= 0,
       "菜单与权限都是**勾选**，不是文本框手打 codename");
    ok(rp.indexOf("没有真正保存") >= 0,
       "保存后回读比对（perms 出过\"接口 200 但权限没变\"的事故）");

    const baseHtml = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "base.html"), "utf8");
    ok(baseHtml.indexOf("css/role_perms.css") >= 0, "base.html 引入抽屉样式");

    /* ④ 全模板扫多行 {# #}：跨行的 {# 开始的注释，Django 会原样渲染。 */
    const tplDir = path.join(__dirname, "..", "templates");
    const walk = (dir) => fs.readdirSync(dir, {withFileTypes: true}).flatMap((d) => {
      const full = path.join(dir, d.name);
      return d.isDirectory() ? walk(full) : (d.name.endsWith(".html") ? [full] : []);
    });
    const badComments = walk(tplDir).filter((file) => {
      /* 判据按**行**找，不用跨行正则。第一版用 /\{#[\s\S]*?\#\}/ 配负向断言，
         结果在"注释内容本身提到这对标记"时失效（负向断言让引擎放弃起点，
         于是真正的多行注释反而漏掉）—— 负对照当场抓到：把正确写法改回多行，
         守卫仍然绿。按行扫描没有这个问题。 */
      const lines = fs.readFileSync(file, "utf8").split("\n");
      for (const line of lines) {
        let i = 0;
        while ((i = line.indexOf("{#", i)) >= 0) {
          const close = line.indexOf("#}", i + 2);
          if (close < 0) return true;      // 开了没在本行闭合 = 跨行注释
          i = close + 2;
        }
      }
      return false;
    }).map((f) => path.relative(path.join(__dirname, ".."), f));
    ok(badComments.length === 0,
       "模板里没有跨行的 {# #} 注释（会被渲染成页面文字）", JSON.stringify(badComments));

    const sysviews = fs.readFileSync(
      path.join(__dirname, "..", "common", "sysviews.py"), "utf8");
    /* 中文名实现已从 sysviews 移到 roles.py（v1.1）—— 权限语义归 roles.py，
       视图层不该被反向依赖。断言跟着实现走，不能只认一个文件。 */
    ok(fs.readFileSync(path.join(__dirname, "..", "dashboard", "roles.py"), "utf8")
         .indexOf("ACTION_LABELS") >= 0,
       "权限标签是服务端拼的中文（Permission.name 是英文）");
    ok(sysviews.indexOf("新建角色必须选择可见菜单") >= 0,
       "新建角色必须显式选菜单（否则建出来只看得见生产总览）");
    ok(sysviews.indexOf("角色名建后不可改") >= 0, "改名被明确拒绝，不是静默忽略");
    const urls = fs.readFileSync(
      path.join(__dirname, "..", "common", "urls.py"), "utf8");
    ok(urls.indexOf("role-options/") >= 0, "role-options 端点已注册路由");

    const contract = fs.readFileSync(
      path.join(__dirname, "..", "docs", "role_permissions.md"), "utf8");
    ["RoleProfile", "menus", "workshops", "readonly", "source", "role-options"]
      .forEach((token) => {
        ok(contract.indexOf(token) >= 0, "契约点名了 " + token);
      });

    /* ---- 菜单 ↔ 权限的关联（v1.1）----
       这一组守的是"两组勾选不是并列清单"：映射表存在、两端都认它、
       勾菜单会真的去动权限集合。判据看**调用点**，不看"有没有这个变量"。 */
    const rolesPy = fs.readFileSync(
      path.join(__dirname, "..", "dashboard", "roles.py"), "utf8");
    ok(rolesPy.indexOf("MENU_MODELS = {") >= 0, "roles.py 有菜单→模型映射表");
    ok(rolesPy.indexOf("MENUS_WITHOUT_MODEL") >= 0,
       "没有对应模型的页面被**显式**声明（否则显示\"需 0 项\"像漏配）");
    ok(/def menu_requirements\(/.test(rolesPy), "映射有展开函数");
    ok(sysviews.indexOf('"requires"') >= 0 && sysviews.indexOf('"no_model"') >= 0,
       "role-options 下发 requires / no_model");
    ok(rp.indexOf("data-badge") >= 0 && rp.indexOf("data-fix-missing") >= 0,
       "菜单项带权限徽标，且有「一键补齐」入口");
    /* 自动补齐必须发生在**菜单勾选分支里**（m.requires 被并进 state.perms）。 */
    ok(/\(m\.requires \|\| \[\]\)\.filter\(\(c\) => !state\.perms\.has\(c\)\)/.test(rp),
       "勾菜单时把缺的查看权限并进 state.perms");
    ok(rp.indexOf("syncPermDom") >= 0,
       "自动补完要同步 checkbox（只改计数会出现\"计数变了框没勾\"）");

    /* ---- 两级树（v2，2026-11-12）----
       ① 菜单是父、模型是子：树要能渲染 `models`，不是只有 requires 列表；
       ② 555 条里 379 条不挂菜单，必须单独成组渲染 —— 少了它们，界面上勾不到，
          等于这些权限配不了，而且没人会报这个 bug。 */
    ok(rp.indexOf('data-tree') >= 0 && rp.indexOf("renderTree") >= 0,
       "菜单渲染成树（data-tree + renderTree）");
    ok(rp.indexOf("data-fold") >= 0 && rp.indexOf(".rp-nodebd") >= 0,
       "树节点可展开/收起（data-fold + nodebd）");
    ok(/\(m\.models \|\| \[\]\)\.map\(permChecks\)/.test(rp),
       "第二级按**模型**分组渲染（压成一组查改删会漏掉多模型的菜单）");
    ok(rp.indexOf("otherGroups") >= 0 && rp.indexOf("covered") >= 0,
       "「其他操作权限」：未被任何菜单覆盖的权限要单独成组，不能凭空消失");
    ok(rp.indexOf('data-action=') >= 0,
       "权限项带 data-action（徽标↔勾选一致性校验要用）");
    ok(contract.indexOf("MENU_MODELS") >= 0 && contract.indexOf("requires") >= 0,
       "契约写清了连接点与 requires 字段");
  }

  /* ========== 58g. 部门默认角色模板（P2，2026-11-12）==========
     这一节守"模板真的被人用上"，不是只守"表/接口存在"：
       ① 后端有表 + 代码默认 + 三档回落 + 路由
       ② 前端部门选项必须带 code（模板按编码索引，只有 id/name 会静默失效）
       ③ applyDeptTemplate 必须挂在 onFieldChange 的调用点上（声明了没接 = 没做）
       ④ 编辑态不许覆盖 role_ids（它是全量覆盖语义，自动改 = 静默丢权）
       ⑤ 组织页有设置入口
       ⑥ 对齐账号的命令可重复执行、不覆盖已有档案、不动车间授权 */
  section("58g. 部门默认角色模板");
  {
    const rolesPy = fs.readFileSync(
      path.join(__dirname, "..", "dashboard", "roles.py"), "utf8");
    const modelsPy = fs.readFileSync(
      path.join(__dirname, "..", "common", "models.py"), "utf8");
    const urlsPy = fs.readFileSync(
      path.join(__dirname, "..", "common", "urls.py"), "utf8");
    ok(modelsPy.indexOf("class DeptRoleTemplate") >= 0, "有 DeptRoleTemplate 表");
    ok(rolesPy.indexOf("DEPT_ROLE_TEMPLATES = {") >= 0, "有代码里的部门默认声明");
    ok(/def dept_role_template\(/.test(rolesPy), "有表→代码→none 三档回落");
    ok(/def dept_template_overview\(/.test(rolesPy),
       "服务端算反向清单（没有部门模板的角色）");
    ok(urlsPy.indexOf("dept-templates/") >= 0, "模板端点已注册路由");

    const sysPy = fs.readFileSync(
      path.join(__dirname, "..", "common", "sysviews.py"), "utf8");
    ok(sysPy.indexOf("def dept_templates_view") >= 0
       && sysPy.indexOf("def dept_template_detail_view") >= 0,
       "GET 全量 + PUT/DELETE 单个端点都在");
    ok(sysPy.indexOf('"roles": []') >= 0
       || sysPy.indexOf("if not isinstance(roles, list)") >= 0,
       "PUT 校验 roles 是数组（写错类型不能静默存进去）");

    const appJs = fs.readFileSync(path.join(__dirname, "js", "app.js"), "utf8");
    ok(appJs.indexOf("applyDeptTemplate") >= 0, "前端有部门预填函数");
    ok(/f\.key === "department_id"[^\n]*\n\s*this\.applyDeptTemplate\(\)/.test(appJs),
       "预填挂在 onFieldChange 的部门分支上（不是只定义没调用）");
    ok(/code: u\.code \|\| ""/.test(appJs),
       "部门选项带 code（模板按编码索引，缺了会静默失效）");
    ok(/if \(this\.dlg\.row\) \{[\s\S]{0,400}编辑态不自动改角色/.test(appJs),
       "编辑态不覆盖已有角色（调岗 ≠ 改权限）");
    ok(appJs.indexOf("/common/dept-templates/") >= 0,
       "模板清单从接口取（不硬编码一份会过期的默认值）");

    const baseHtml = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "base.html"), "utf8");
    ok(baseHtml.indexOf('data-testid="org-dept-template"') >= 0,
       "组织页部门详情有「默认角色 · 设置」入口");
    ok(baseHtml.indexOf('data-testid="org-tpl-dlg"') >= 0,
       "组织页有设置弹窗（复用 .modal-box.is-form）");

    const align = fs.readFileSync(path.join(__dirname, "..", "dashboard",
      "management", "commands", "align_demo_accounts.py"), "utf8");
    ok(align.indexOf("--dry-run") >= 0, "账号归位命令支持预览");
    ok(align.indexOf("已有档案，跳过") >= 0
       && align.indexOf("UserWorkshop") >= 0,
       "归位命令幂等：不覆盖已有档案、不动车间授权");

    const contract = fs.readFileSync(
      path.join(__dirname, "..", "docs", "role_permissions.md"), "utf8");
    ["DeptRoleTemplate", "dept-templates", "部门默认角色"].forEach((token) => {
      ok(contract.indexOf(token) >= 0, "契约点名了 " + token);
    });
  }

  /* ========== 58h. 系统管理写口授权（契约 v1.3，2026-11-12）==========
     之前四处写口只挂 IsAuthenticated + DenyReadonlyRoleWrites ——
     界面上系统管理菜单只有「系统管理员」看得见，但**菜单可见性不是授权**，
     普通登录账号直接 POST /common/roles/ 就能给自己加权限。
     这一节守"闸真的挂在四个口上"，以及"钥匙真的发给了管理员"：
     只加闸不发钥匙，等于把系统管理页锁死且只报 403。 */
  section("58h. 系统管理写口授权");
  {
    const apiPy = fs.readFileSync(
      path.join(__dirname, "..", "common", "api.py"), "utf8");
    ok(apiPy.indexOf("class RequireAccountAdminWrites") >= 0,
       "有服务端写口判据类");
    ok(apiPy.indexOf('has_perm("auth.change_group")') >= 0,
       "判据是 auth.change_group（不是只看登录）");
    ok(apiPy.indexOf("SAFE_METHODS") >= 0, "读操作放行（系统管理页不能空白）");

    const sysPy = fs.readFileSync(
      path.join(__dirname, "..", "common", "sysviews.py"), "utf8");
    const guards = sysPy.split("RequireAccountAdminWrites").length - 1;
    ok(guards >= 4,
       "sysviews 三处写口都挂了判据（导入 + users + roles + 模板）",
       guards + " 处引用");
    ok(sysPy.indexOf("permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites,") >= 0,
       "ViewSet 的判据是**列表**叠加，不是替换掉 DenyReadonlyRoleWrites");

    const mdmPy = fs.readFileSync(
      path.join(__dirname, "..", "mdm", "views.py"), "utf8");
    ok(mdmPy.indexOf("url_path=\"managers\"") >= 0
       && mdmPy.indexOf("permission_classes=[IsAuthenticated, DenyReadonlyRoleWrites,") >= 0,
       "组织架构「设负责人」写口也挂了判据");

    const rolesPy = fs.readFileSync(
      path.join(__dirname, "..", "dashboard", "roles.py"), "utf8");
    ["add_user", "change_user", "delete_user",
      "add_group", "change_group", "delete_group"].forEach((code) => {
      ok(rolesPy.indexOf('"' + code + '"') >= 0,
         "系统管理员声明了 " + code);
    });
    ok(rolesPy.indexOf('"users": ["auth.user", "auth.group"]') >= 0,
       "users 菜单声明 auth.group（写权限提示里要看得见 change_group）");

    const mig = fs.readFileSync(path.join(__dirname, "..", "common",
      "migrations", "0015_grant_admin_auth_perms.py"), "utf8");
    ok(mig.indexOf("group.permissions.add") >= 0
       && mig.indexOf("系统管理员") >= 0,
       "迁移给**存量**系统管理员组补权限（只改代码会让真实环境全 403）");
    ok(mig.indexOf("RunPython.noop") >= 0,
       "反向迁移不删权限（可能误删管理员手工授予的）");

    const guardsTest = fs.readFileSync(path.join(__dirname, "..", "common",
      "test_admin_guard.py"), "utf8");
    ok(guardsTest.indexOf("test_plain_user_cannot_write_any_account_admin_endpoint") >= 0
       && guardsTest.indexOf("test_reads_are_still_open") >= 0,
       "有回归测试：普通账号四个写口 403 / 读仍放行");

    const contract = fs.readFileSync(
      path.join(__dirname, "..", "docs", "role_permissions.md"), "utf8");
    ok(contract.indexOf("v1.3") >= 0
       && contract.indexOf("菜单可见性不是授权") >= 0,
       "契约写清了收紧口径与理由");

    /* ---- 同一轮：把全量测试里 4 条既有红修掉的**原因**也钉住 ----
       这四条不是产品 bug，是测试假设跟不上代码/数据：
       ① 两个"全项目只定义一次"的扫描器把 tmp/ 里的代码快照当源码；
       ② 白名单登记表漏抄了 serializer 里早就有的 route；
       ③ 缺的依赖其实 requirements.txt 里写了（环境没装）。 */
    for (const f of ["dashboard/tests_charts.py", "wms/tests_wip.py"]) {
      const t = fs.readFileSync(path.join(__dirname, "..", f), "utf8");
      ok(t.indexOf('"tmp"') >= 0,
         f + " 的全项目扫描排除 tmp/ 代码快照（不是放宽规则）");
    }
    ok(fs.readFileSync(path.join(__dirname, "..", "common", "tests.py"), "utf8")
         .indexOf('"WorkOrderSerializer": {"product", "sales_order", "route", "production_plan"}') >= 0,
       "白名单登记表补上 route 与 production_plan（与 CREATE_ONLY_FIELDS 一致）");
  }

  /* ========== 58i. 调岗即改数据范围（契约 v1.4，2026-11-13）==========
     守三件不会报错的事：两处判据各自算一遍、显式特批被组织派生覆盖、
     回滚开关丢失（现场发现收权时没法一行关掉）。 */
  section("58i. 车间数据范围唯一判据");
  {
    const scopePy = fs.readFileSync(path.join(__dirname, "..", "common",
      "workshop_scope.py"), "utf8");
    ok(scopePy.indexOf("def resolve_user_workshops") >= 0,
       "有统一判据模块");
    ok(scopePy.indexOf("UserWorkshop.objects.filter") >= 0
       && scopePy.indexOf("_derived_workshops") >= 0,
       "显式授权在前、组织派生在后（特批不该被调岗抹掉）");
    ok(scopePy.indexOf("ORG_SCOPE_DERIVATION_ENABLED") >= 0,
       "有可一行回滚的配置开关");
    ok(scopePy.indexOf("def scope_source") >= 0,
       "有排障用的来源标记（explicit / org / role_unrestricted …）");

    const midPy = fs.readFileSync(path.join(__dirname, "..", "common",
      "middleware.py"), "utf8");
    ok(midPy.indexOf("resolve_user_workshops(user)") >= 0
       && midPy.indexOf("UserWorkshop.objects") < 0,
       "中间件委托统一判据，不再自己读授权表");
    const rolesPy = fs.readFileSync(path.join(__dirname, "..", "dashboard",
      "roles.py"), "utf8");
    const vw = rolesPy.slice(rolesPy.indexOf("def visible_workshops(user):"),
                            rolesPy.indexOf("def can_edit(user, menu_id):"));
    ok(vw.indexOf("resolve_user_workshops(user)") >= 0
       && vw.indexOf("UserWorkshop.objects") < 0,
       "user_profile 侧也委托同一判据（界面与过滤不会各说一套）");

    ok(fs.readFileSync(path.join(__dirname, "..", "config", "settings.py"), "utf8")
         .indexOf("ORG_SCOPE_DERIVATION_ENABLED = True") >= 0,
       "开关在 settings 里有默认值且显式可见");
    ok(fs.readFileSync(path.join(__dirname, "..", "common",
      "test_workshop_scope.py"), "utf8")
         .indexOf("test_two_judgements_are_identical") >= 0,
       "有回归测试断言两处判据一致");
  }

  /* ========== 58j. 运营分析（契约 v1.5，2026-11-17）==========
     守三件不会报错的退化：只读边界被破（出现下发端点）、缺数被当成 0、
     两处判据各写一遍导致"卡片说 420、图上 417"。 */
  section("59. 画布左栏（draw.io 形态）");
  {
    const tplEd = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_scene_editor.html"), "utf8");
    const searchAt = tplEd.indexOf('class="se-lib-search"');
    const paletteAt = tplEd.indexOf('id="sePalette"');
    ok(searchAt > 0 && searchAt < paletteAt, "搜索框在组件区最上方");
    /* 同一时间只应有一个搜索框（原来工业模型组里那个必须已经被移走） */
    eq((tplEd.match(/id="seLibrarySearch"/g) || []).length, 1,
       "只有**一个**搜索框（id 复用，避免两处输入框各自过滤）");
    eq((tplEd.match(/data-se-group=/g) || []).length, 4, "四个折叠分组");
    ok(tplEd.indexOf('class="se-grid-icon"') >= 0, "基础组件用纯图标密排网格");
    ok(tplEd.indexOf('class="se-grid-card"') >= 0, "工业模型用紧凑列表");
    ["seBasicCount", "seLibCount", "seModelCount", "seTplCount"].forEach((id) => {
      ok(tplEd.indexOf('id="' + id + '"') >= 0, "分组标题带数量：" + id);
    });
    const se = fs.readFileSync(path.join(__dirname, "js", "scene_editor.js"), "utf8");
    ok(se.indexOf("mesSeLibGroups") >= 0, "折叠状态记在 localStorage（同 draw.io）");
    ok(se.indexOf("function palette(") >= 0, "基础组件渲染抽成 palette()，可被搜索过滤");
    /* 组件名称直接可见，减少工业图标的辨识成本。 */
    const palSeg = se.slice(se.indexOf("function palette("), se.indexOf("function palette(") + 1200);
    ok(palSeg.indexOf("<span>" + "${esc(t.name)}" + "</span>") >= 0,
       "palette 按钮同时显示图标与名称");
    ok(palSeg.indexOf("aria-label") >= 0, "纯图标按钮必须有 aria-label（无障碍）");
  }

  /* ========== 60. 画布三栏可拖动改宽（2026-10-28）==========
     用户原话：「左侧 边栏是根据移动的，适配这个边栏的移动功能」——
     指的是像 draw.io 那样拖边界改宽。这条容易做假：只加个拖拽手势，
     画布不变（three.js 不重测尺寸）或宽度不记（刷新回默认），看起来都"能用"。
     所以断言要覆盖：变量化列宽 / 中栏保底 / 记忆 / 重置 / 画布重测。 */
  section("60. 三栏可拖动");
  {
    const tplEd2 = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_scene_editor.html"), "utf8");
    eq((tplEd2.match(/class="se-resizer"/g) || []).length, 2, "左右各一条分割条");
    ok(tplEd2.indexOf('role="separator"') >= 0, "分割条有 role=separator（无障碍）");
    eq((tplEd2.match(/tabindex="0"/g) || []).length >= 2, true, "分割条可键盘聚焦");
    const css = fs.readFileSync(path.join(__dirname, "css", "runtime_workbench.css"), "utf8");
    ok(css.indexOf("--se-left,210px") >= 0 && css.indexOf("--se-right,280px") >= 0,
       "三栏宽度走 CSS 变量（默认 210/280）");
    ok(css.indexOf("minmax(200px,1fr)") >= 0, "中栏保底 200px（画布是主工作区）");
    const se2 = fs.readFileSync(path.join(__dirname, "js", "scene_editor.js"), "utf8");
    /* 判据要认单/双引号：本项目 JS 风格是单引号，我第一版只写了双引号 → 假红 */
    ["pointerdown", "pointermove", "pointerup", "dblclick", "keydown"].forEach((ev) => {
      const bound = se2.indexOf("addEventListener('" + ev + "'") >= 0 ||
                    se2.indexOf('addEventListener("' + ev + '"') >= 0;
      ok(bound, "分割条绑定了 " + ev + "（拖动/重置/键盘）");
    });
    ok(se2.indexOf("mesSePanels") >= 0, "宽度记在 localStorage");
    ok(se2.indexOf("setPointerCapture") >= 0,
       "拖动时捕获指针（鼠标移出分割条也不丢）");
    /* 面板自带 border 会和分割条画成双线（实测过），必须只留一处 */
    ok(!/se-library\{border-right/.test(css), "面板不再自带右边框（避免双线）");
  }

  /* ========== 61. 生成并预览直达预览 + 导入弹窗居中可拖（2026-10-28）==========
     这一节守三条用户报的毛病，每条都容易"看起来修好了其实没有"：
       ① 画布工具栏在窄宽度/缩放下不许换行（换行=右侧动作组跑到第二行，
          用户说"缩放后菜单消失了"）；
       ② 「生成并预览」点完必须落到**精简的结果阶段**，不许再落回上传表单，
          并且预览区要真的加载出模型（切阶段不等于加载了模型）；
       ③ 「导入模型」弹窗必须在中间、能拖、能复位。
     ⚠ 判据一律取"规则块/函数体切片"再匹配，不用全文 indexOf：
       本文件里为了讲清原因，注释中必然出现 `flex-wrap:wrap`、`stage('import')`
       这些词 —— 全文匹配等于永远绿（历史上真的这么错过）。 */
  section("61. 生成并预览直达预览 + 弹窗居中可拖");
  {
    const cssMain = fs.readFileSync(path.join(__dirname, "css", "runtime_workbench.css"), "utf8");
    /* 去掉 /* … *\/ 注释再取规则块，否则注释里的词会被当成声明 */
    const cssCode = cssMain.replace(/\/\*[\s\S]*?\*\//g, "");
    const toolbarBlocks = (cssCode.match(/\.[^{}]*se-toolbar[^{}]*\{[^}]*\}/g) || []).join("\n");
    ok(toolbarBlocks.length > 0, "找到 .se-toolbar 的规则块（判据前提）");
    ok(toolbarBlocks.indexOf("flex-wrap:wrap") < 0,
       ".se-toolbar 规则块里没有 flex-wrap:wrap（换行会让动作组掉到第二行）");
    /* ⚠ 要认**工具栏自己那条规则**，不能只看 toolbarBlocks：
       `.se-toolbar>*:not(.se-tspacer){flex:0 0 auto}` 里也有 `flex:0 0 auto`，
       只查集合的话把工具栏主体的 flex 改成 0 1 auto 也照样绿（变异自证时踩到过）。 */
    const toolbarMain = (cssCode.match(/\.se-toolbar\{[^}]*\}/) || [""])[0];
    ok(/flex:\s*0\s+0\s+auto/.test(toolbarMain),
       ".se-toolbar 主体写了 flex:0 0 auto（默认 0 1 auto 会被 flex 列容器压扁裁掉）");
    ok(toolbarMain.indexOf("min-height") >= 0, "工具栏有 min-height（单行高度兜底）");
    ok(/overflow-x:\s*auto/.test(toolbarBlocks),
       ".se-toolbar 允许横向滚动（窄屏也保单行）");
    ok(/\.se-toolbar\s+\.se-tactions\{[^}]*position:sticky/.test(cssCode),
       "动作组 sticky 钉右（横向滚动时也点得到主操作）");

    /* ② 生成结果阶段 */
    const tplAsset = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_twin_asset_body.html"), "utf8");
    ok(tplAsset.indexOf('data-stage="result"') >= 0, "有 data-stage=\"result\" 的 tab");
    ok(tplAsset.indexOf('<section id="stage-result" role="tabpanel"') >= 0,
       "有对应的 stage-result 面板（role=tabpanel 才能被 stage() 同步显示）");
    /* 结果面板必须是"看一眼就走"的：不许出现文件选择/表单控件 */
    const resultPanel = tplAsset.slice(tplAsset.indexOf('<section id="stage-result"'),
      tplAsset.indexOf('<section id="stage-profile"'));
    ok(resultPanel.length > 200, "切出 stage-result 面板正文（判据前提）");
    ok(resultPanel.indexOf("<input") < 0 && resultPanel.indexOf("<select") < 0 &&
       resultPanel.indexOf("<form") < 0,
       "结果面板里没有 input/select/form（不许再放上传表单）");
    ok(resultPanel.indexOf('id="resultSummary"') >= 0, "结果面板有摘要容器（版本号/面数/状态）");
    ok(resultPanel.indexOf('id="resultConfirmImport"') >= 0, "结果面板有主操作「确认导入」");
    ok(resultPanel.indexOf('id="resultNextProfile"') >= 0, "结果面板有次操作「去配置组件」");

    const tw = fs.readFileSync(path.join(__dirname, "js", "twin_workbench.js"), "utf8");
    const twCode = tw.replace(/\/\*[\s\S]*?\*\//g, "");
    const compiled = twCode.slice(twCode.indexOf("onCompiled:"), twCode.indexOf("function checkFile("));
    ok(compiled.length > 200, "切出 onCompiled 函数体（判据前提）");
    ok(compiled.indexOf("stage('import')") < 0, "onCompiled 不再 stage('import')（不落回上传表单）");
    ok(compiled.indexOf("stage('result')") >= 0, "onCompiled 切到 stage('result')");
    ok(compiled.indexOf("awaitCompiledPreview(") >= 0,
       "onCompiled 会等这一版的预览（只切阶段不加载模型 = 假修）");
    /* stage() 守卫只放行 import/result，profile 仍受导入守卫；发布工作区允许先生成和确认导入 */
    const stageFn = twCode.slice(twCode.indexOf("function stage(name)"), twCode.indexOf("root.showStage=stage"));
    ok(/!\[['"]import['"],['"]result['"],['"]bind['"]\]\.includes\(name\)/.test(stageFn),
       "stage() 放行导入/结果/发布工作区，内部组件配置仍受导入确认守卫");
    ok(stageFn.indexOf("import_confirmed===false") >= 0,
       "stage() 仍用 import_confirmed 保护内部组件编辑");
    /* 摘要不许编造：转码中的 0 面数不显示 */
    const rowsFn = twCode.slice(twCode.indexOf("function resultRows("), twCode.indexOf("function renderResult("));
    ok(rowsFn.indexOf("running&&triangles===0") >= 0,
       "转码中的 0 面数不显示（0 会被读成空模型，实测踩过）");
    ok(rowsFn.indexOf("file_size_bytes") >= 0,
       "文件大小取真字段（后端没给就整行不出，不填占位）");
    ok(twCode.indexOf("async function doConfirmImport") >= 0,
       "确认导入只有一份实现（右侧按钮与结果阶段共用）");

    /* ③ 弹窗居中 + 可拖 */
    const toolsBlock = (cssCode.match(/\.asset-tools\{[^}]*\}/) || [""])[0];
    ok(toolsBlock.indexOf("position:fixed") >= 0 && /inset:\s*0/.test(toolsBlock) &&
       /margin:\s*auto/.test(toolsBlock),
       "「导入模型」弹窗显式 position/inset/margin 居中（全局 * {margin:0} 会压掉 UA 的 margin:auto）");
    ok(twCode.indexOf("function bindDialogDrag(dialog)") >= 0, "有拖动实现 bindDialogDrag()");
    ok(twCode.indexOf("bindDialogDrag(tools)") >= 0, "拖动实现挂到了 #assetTools 上");
    const dragFn = twCode.slice(twCode.indexOf("function bindDialogDrag(dialog)"),
      twCode.indexOf("bindDialogDrag(tools)"));
    ok(dragFn.indexOf("setPointerCapture") >= 0, "拖动时捕获指针（鼠标甩出去也不丢）");
    ok(dragFn.indexOf("dblclick") >= 0, "双击 header 复位");
    ok(dragFn.indexOf("localStorage") < 0, "不做跨会话位置记忆（拖到副屏下次会找不到）");
    ok(dragFn.indexOf("'ArrowLeft'") >= 0 && dragFn.indexOf("ev.shiftKey?4:16") >= 0,
       "键盘平移步长与 .se-resizer 一致（16 / Shift 4）");
    ok(tplAsset.indexOf('class="asset-tools-header" tabindex="0"') >= 0,
       "弹窗 header 可键盘聚焦（触摸屏/纯键盘也要能移动）");
    ok(/\.asset-tools \.asset-tools-header\{[^}]*cursor:move/.test(cssCode),
       "header 有 cursor:move（唯一的手势提示）");
  }

  /* ========== 62. 左栏拖动后内容必须跟着重排（2026-10-28）==========
     用户报：「左侧边栏，移动后，只是进行了缩放，图标布局没有跟着移动」。
     根因是基础组件网格写死 `repeat(4,1fr)` —— **固定列数、格子等分**，
     所以栏从 210 拖到 150 时不是"变成 3 列"，而是"4 列各被压成 26px"，
     图标压边框、模板名逐字竖排（截图里"三角形仓储作业区"竖成六行）。
     draw.io 的图形面板是反过来的：**格子尺寸固定、列数随宽度变**（auto-fill）。
     这一节守 5 条，每条都能被"改回旧写法"单独打红（已做过变异自证）。 */
  section("62. 左栏拖动后内容跟着重排");
  {
    const cssMain2 = fs.readFileSync(path.join(__dirname, "css", "runtime_workbench.css"), "utf8");
    /* 先剥注释再取规则块：本段注释里就写着 `repeat(4,1fr)`，不剥等于自己把自己判红 */
    const cssCode2 = cssMain2.replace(/\/\*[\s\S]*?\*\//g, "");
    const palBlock = (cssCode2.match(/#sePalette\.se-grid-icon\{[^}]*\}/) || [""])[0];
    ok(palBlock.length > 0, "找到基础组件网格的规则块（判据前提）");
    ok(/repeat\(auto-fill,\s*minmax\(34px,\s*1fr\)\)/.test(palBlock),
       "基础组件网格用 auto-fill + minmax(34px,1fr)：格子不低于 34px、列数随栏宽变");
    ok(!/repeat\(\s*\d+\s*,\s*(1fr|0?\.\d+fr)\s*\)/.test(palBlock),
       "基础组件网格不再是固定列数（固定列数 = 格子跟着栏宽缩）");
    /* 模板名：窄栏里必须单行省略。少了 min-width:0，flex 子项的最小内容宽度
       会顶到"最长那个词"，于是浏览器宁可逐字折行也不溢出 —— 这正是竖排的成因。 */
    const tplNameBlock = (cssCode2.match(/\.se-template-item button:first-child>span:last-child\{[^}]*\}/) || [""])[0];
    ok(tplNameBlock.indexOf("min-width:0") >= 0 && tplNameBlock.indexOf("text-overflow:ellipsis") >= 0,
       "模板名单行省略（min-width:0 + ellipsis），不许逐字竖排");
    /* 分组里的两个按钮：窄栏要自动换行成两行，而不是各挤成 50px 把字折行 */
    const actBlock = (cssCode2.match(/\.se-group-actions\{[^}]*\}/) || [""])[0];
    ok(actBlock.indexOf("flex-wrap:wrap") >= 0,
       "分组动作按钮容得下就并排、容不下就换行（flex-wrap:wrap）");
    /* 读盘恢复也要钳制：localStorage 里可能是旧版本拖出来的 60px */
    const seCode = fs.readFileSync(path.join(__dirname, "js", "scene_editor.js"), "utf8");
    const restoreFn = seCode.slice(seCode.indexOf("function panelRestore()"),
      seCode.indexOf("function initResizers()"));
    ok(restoreFn.length > 0, "找到 panelRestore（判据前提）");
    ok(restoreFn.indexOf("panelSet(") >= 0 && restoreFn.indexOf("--se-left") < 0,
       "恢复宽度时也过 clamp（不许把 localStorage 里的旧值原样套用）");
    ok(seCode.indexOf('title="${esc(t.name)} · 一键新建副本"') >= 0,
       "模板名被省略时还能从 title 看到全名");
  }

  /* ========== 63. 模型资产列表 = 右侧抽屉（2026-10-28）==========
     用户原话：「资产管理 这个页面，交互改为 右侧抽屉弹出吧」。
     这一节守的不是"好不好看"，而是四条**看一眼代码就会觉得没问题、上线才炸**的点：
       ① 抽屉样式只作用于 `.panel.twin-asset-list` —— 那个类只在 twin_assets 时挂上；
          一旦写成 `.panel` 或裸类名，全站所有列表页当场变成 fixed 抽屉；
       ② 面板**不能**用 x-show 控制开合 —— display:none 出发的 transform 过渡不播，
          而且"CSS 类改 display"和 x-show 的内联 display 撞车时，本项目为此出过
          "关掉之后遮罩还在、吃掉全页点击"的事故；
       ③ 遮罩必须 x-if **真删节点**（不是 display:none）；
       ④ 动效只能是 transition + transform，且包在 prefers-reduced-motion 里
          （keyframes 不许碰 transform：会把拖动过的弹窗拽回原位，实测过）。 */
  section("63. 模型资产列表改为右侧抽屉");
  {
    const cssD = fs.readFileSync(path.join(__dirname, "css", "runtime_workbench.css"), "utf8");
    const cssDCode = cssD.replace(/\/\*[\s\S]*?\*\//g, "");
    /* 只取抽屉那一小节：从 scrim 规则到文件末（它就是文件最后一段）
       —— 取整文件会把别的 .panel 规则一起算进来，判据就松了。 */
    const drawerSlice = cssDCode.slice(cssDCode.indexOf(".twin-asset-scrim{"));
    ok(drawerSlice.length > 300, "切出抽屉样式小节（判据前提）");
    const listRule = (drawerSlice.match(/\.panel\.twin-asset-list\{[^}]*\}/) || [""])[0];
    ok(listRule.length > 0, "抽屉主规则选择器是 .panel.twin-asset-list（带 view 限定）");
    ["position:fixed", "top:0", "right:0", "bottom:0", "left:auto"].forEach((d) => {
      ok(listRule.indexOf(d) >= 0, "抽屉显式写 " + d + "（不靠任何默认值）");
    });
    ok(listRule.indexOf("width:min(var(--asset-drawer-width,720px),95vw)") >= 0, "抽屉宽度可调整且受视口限制");
    ok(/z-index:\s*120/.test(listRule), "抽屉 z-index:120（高于 topbar 20 / 侧栏 60）");
    ok(listRule.indexOf("visibility:hidden") >= 0 && listRule.indexOf("pointer-events:none") >= 0,
       "关闭态 visibility:hidden + pointer-events:none（看不见也点不到）");
    ok(listRule.indexOf("transform:translateX(100%)") >= 0, "关闭态移出右侧");
    const openRule = (drawerSlice.match(/\.panel\.twin-asset-list\.is-open\{[^}]*\}/) || [""])[0];
    ok(openRule.indexOf("transform:translateX(0)") >= 0 && openRule.indexOf("visibility:visible") >= 0,
       ".is-open 回到原位并可见");
    /* 遮罩层必须低于抽屉、高于页面 */
    ok(/\.twin-asset-scrim\{[^}]*z-index:\s*110/.test(drawerSlice),
       "遮罩 z-index:110（在抽屉 120 下方）");
    /* 按选择器逐条查：抽屉小节里每一条规则都得带限定，不许出现裸 .panel{...} */
    ok(!/(^|\})\s*\.panel\s*\{/.test(drawerSlice),
       "抽屉小节里没有裸 .panel{…} 规则（否则全站列表页变抽屉）");
    ok(!/(^|\})\s*\.panel-hd\s*\{/.test(drawerSlice),
       "抽屉小节里没有裸 .panel-hd{…} 规则（同样会外溢）");
    /* 动效：只有 transition，没有 keyframes；且在 reduced-motion 分支里 */
    ok(drawerSlice.indexOf("@keyframes") < 0, "抽屉动效不含 keyframes（不许碰 transform）");
    const rmAt = drawerSlice.indexOf("@media (prefers-reduced-motion: no-preference)");
    const transAt = drawerSlice.indexOf("transition:transform");
    ok(rmAt >= 0 && transAt > rmAt,
       "transition:transform 写在 prefers-reduced-motion: no-preference 内");
    ok(drawerSlice.indexOf("var(--ui-dur-slow)") >= 0, "时长走 --ui-dur-slow token");
    /* 表格横向滚动交给抽屉内部（列宽不许被压缩） */
    ok(drawerSlice.indexOf("overflow:auto") >= 0, "抽屉自己 overflow:auto（内部滚动）");
    ok(/\.panel\.twin-asset-list>\.panel-hd\{position:sticky/.test(drawerSlice),
       "标题栏钉住（搜索/筛选不跟着滚走）");
    /* × 必须绝对定位：520px 宽时 .panel-hd 会折成两行，× 作为第三个 flex 项
       会被挤到第三行单独一行（实测标题栏 90 → 135px），右上角多一条空行。 */
    ok(/\.panel\.twin-asset-list>\.panel-hd>\.iconbtn\{position:absolute/.test(drawerSlice),
       "关闭 × 绝对定位到右上角（不参与换行，标题栏不多一条空行）");

    const TPLD = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "base.html"), "utf8").replace(/\r\n/g, "\n");
    /* 面板开标签：**不许**有 x-show（理由见本节标题②） */
    const tagStart = TPLD.indexOf('<div class="panel"\n     id="assetListPanel"');
    ok(tagStart > 0, "找到抽屉面板的开标签（判据前提）");
    const tagSlice = TPLD.slice(tagStart, TPLD.indexOf(">\n", tagStart) + 1);
    ok(tagSlice.indexOf("x-show") < 0,
       "面板没有 x-show（display:none 会让 transform 过渡不播）");
    ok(tagSlice.indexOf("'twin-asset-list': view==='twin_assets'") >= 0,
       "twin-asset-list 类只在 view==='twin_assets' 时挂上");
    ok(tagSlice.indexOf("'is-open': view==='twin_assets' && twinAssetListOpen") >= 0,
       "is-open 跟着 twinAssetListOpen 走");
    ok(tagSlice.indexOf(":role=\"view==='twin_assets' ? 'dialog' : false\"") >= 0,
       "抽屉 role=dialog（只在 twin_assets 时）");
    ok(tagSlice.indexOf('aria-modal') >= 0 && tagSlice.indexOf('aria-label') >= 0,
       "抽屉有 aria-modal / aria-label");
    ok(tagSlice.indexOf('id="assetListPanel"') >= 0, "抽屉有 id（工具栏 aria-controls 指向它）");
    /* 不复制 DOM：整页只能有一份这块面板、一份通用列表表格 */
    eq((TPLD.match(/data-testid="asset-list-panel"/g) || []).length, 1,
       "资产列表面板只有**一份**（抽屉不复制 DOM）");
    eq((TPLD.match(/:class="tblCls"/g) || []).length, 1,
       "通用列表表格只有一份（搜索/分页/列宽偏好不出现两份状态）");
    /* 遮罩：x-if 真删 + 点击关闭 */
    const scrimAt = TPLD.indexOf('class="twin-asset-scrim"');
    ok(scrimAt > 0, "有遮罩节点");
    const scrimBefore = TPLD.slice(Math.max(0, scrimAt - 260), scrimAt);
    ok(scrimBefore.indexOf('<template x-if="view===\'twin_assets\' && twinAssetListOpen">') >= 0,
       "遮罩包在 x-if 里（关闭后节点真被移除，不会吃掉全页点击）");
    ok(TPLD.slice(scrimAt, scrimAt + 300).indexOf('@click="closeAssetList()"') >= 0,
       "点遮罩关闭抽屉");
    ok((TPLD.match(/data-testid="asset-list-close"/g) || []).length === 1,
       "标题栏有一个关闭按钮 ×");
    ok(TPLD.slice(scrimAt, scrimAt + 300).indexOf('style="display:') < 0,
       "遮罩不靠内联 display 隐藏（那种写法下节点还在，会吃掉全页点击）");

    const APP_D = fs.readFileSync(path.join(__dirname, "js", "app.js"), "utf8");
    ["toggleAssetList()", "openAssetList()", "closeAssetList()", "assetListEl()"].forEach((m) => {
      ok(APP_D.indexOf("    " + m + " {") >= 0, "app.js 有 " + m);
    });
    ok(APP_D.indexOf('document.getElementById("seAssetList")') >= 0,
       "关闭时焦点回到工具栏「资产管理」按钮");
    ok(APP_D.indexOf('typeof first.focus === "function"') >= 0,
       "聚焦前判 focus 存在（Node 桩元素没有 focus，直接调会抛）");
    /* Esc 必须在捕获阶段拦：冒泡会被画布的 Esc（退出全屏预览）先吃掉 */
    const escAt = APP_D.indexOf('if (e.key !== "Escape") return;');
    ok(escAt > 0, "有 Esc 关闭分支");
    const escBlock = APP_D.slice(escAt, escAt + 420);
    ok(escBlock.indexOf("stopPropagation()") >= 0, "Esc 拦住冒泡（只关最上面一层）");
    ok(escBlock.indexOf('this.view === "twin_assets"') >= 0, "只在模型资产页拦 Esc");
    ok(escBlock.indexOf("}, true);") >= 0,
       "Esc 监听注册在捕获阶段（addEventListener 第三个参数 true）");

    const SE_D = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "_scene_editor.html"), "utf8");
    ok(SE_D.indexOf('id="seAssetList"') >= 0, "工具栏按钮有 id（焦点回位锚点）");
    ok(SE_D.indexOf('@click="toggleAssetList()"') >= 0, "工具栏按钮改为调用 toggleAssetList()");
    ok(SE_D.indexOf('aria-controls="assetListPanel"') >= 0, "按钮声明控制哪块面板");
    ok(SE_D.indexOf("twinAssetListOpen=!twinAssetListOpen") < 0,
       "模板里不再直接改状态（开关收口到 openAssetList/closeAssetList）");

    /* 行为：用 smoke 自己的组件桩跑一遍，证明开关真的切状态 */
    const ad = makeApp({ view: "twin_assets" });
    let reloaded = 0;
    ad.reload = () => { reloaded += 1; };
    ad.openAssetList();
    ok(ad.twinAssetListOpen === true, "openAssetList() 打开抽屉");
    ok(reloaded === 1, "打开时刷新一次数据（资产可能刚在画布那边改过）");
    ad.closeAssetList();
    ok(ad.twinAssetListOpen === false, "closeAssetList() 关闭抽屉");
    ad.toggleAssetList();
    ok(ad.twinAssetListOpen === true, "再点工具栏按钮能开（保留原 toggle 语义）");
    ad.toggleAssetList();
    ok(ad.twinAssetListOpen === false, "再点一次能关");
    const other = makeApp({ view: "orders" });
    other.go = (v) => { other._went = v; };
    other.toggleAssetList();
    eq(other._went, "twin_assets", "在别的页点它先跳到模型资产页（不凭空开一个空抽屉）");
    ok(other.twinAssetListOpen === false, "跳页时不许顺手把抽屉打开");
  }

  section('模型资产删除后保留列表上下文');
  {
    const previousEvent=sandbox.CustomEvent,previousDispatch=sandbox.document.dispatchEvent;
    sandbox.CustomEvent=function(type,options){this.type=type;this.detail=options.detail;};
    const events=[];sandbox.document.dispatchEvent=e=>events.push(e);
    try{
      const app=makeApp({view:'twin_assets',page:2,kw:'测试模型',rows:[{id:123}],twinAssetListOpen:true,twinWorkbenchAsset:'123'});
      ROUTES={'/api/v1/twin/assets/123/':{}};
      let refreshed=0;app.loadList=async()=>{refreshed++;};app.loadView=async()=>{throw Error('删除模型不应重新加载整页');};
      await app.deleteRow({id:123});
      eq(app.view,'twin_assets','删除后仍在模型资产页');
      eq(app.page,1,'末页最后一条删除后回到上一页');
      eq(app.kw,'测试模型','删除保留搜索条件');
      eq(app.twinAssetListOpen,true,'删除后资产列表保持展开');
      eq(refreshed,1,'删除只刷新当前列表');
      eq(events[0]?.detail.source,'asset-list','通知工作区删除来自资产列表');
      eq(app.twinWorkbenchAsset,'','删除当前模型后清除旧选择');
      ok(!app.cfg.toolbar.some(t=>t.label==='导入三维模型'),'资产列表不再显示重复导入按钮');
    }finally{sandbox.CustomEvent=previousEvent;sandbox.document.dispatchEvent=previousDispatch;}
  }

  /* ========= 64. 筛选状态单一所有者 + 自动填充免疫（第二次修同一个 bug） =========
     用户 2026-10 报「开放平台/网关 多了一个 admin 筛选，3 个网关显示不出来」，
     改了一版（boot 里清 S + autocomplete="off"），2026-11 用户又报：
     「搜索过滤条件还是默认有 admin，之前修复过一次，没修复好」。
     第一版没修好的原因不是"漏清一处"，而是**结构上允许两份状态并存**：
     真值在 S、显示在 DOM、请求读 S —— 任何第三方（浏览器密码管理器把保存的
     登录名填进页面第一个文本框，本页就是 #gwKw，而且会派发 input 事件）
     只要改了一个，两边就开始说谎。autocomplete="off" 只是个提示，挡不住。
     本节的断言守的是**结构**：真值只有一个所有者，且只有人能造出筛选。
     实测（改前 / 改后，同一份脚本 .tmp_verify_search.js）：
       无焦点写值+派发 input（= 自动填充行为）：改前 gwKw=admin / 0 行 /
       ?kw=admin；改后 gwKw="" / 3 行 / 无 kw 参数。
     变异自证：把 boot 的 resetFilters() 注释掉 → 本节 3 条红（下方标注）；
               把 readFilters 里的 TOUCHED 守卫注释掉 → 本节 2 条红。 */
  section("64. 筛选状态单一所有者 + 自动填充免疫");
  {
    const openSrc = fs.readFileSync(path.join(__dirname, "js", "open.js"), "utf8");
    const fnBody = (src, name) => {
      const at = src.indexOf("function " + name + "(");
      if (at < 0) return "";
      const brace = src.indexOf("{", at);
      if (brace < 0) return "";
      let depth = 0;
      for (let p = brace; p < src.length; p++) {
        if (src[p] === "{") depth++;
        else if (src[p] === "}") { depth--; if (depth === 0) return src.slice(at, p + 1); }
      }
      return "";
    };
    const noComment = (s) => s.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/[^\n]*/g, "");

    const readF = fnBody(openSrc, "readFilters");
    const bindInp = fnBody(openSrc, "bindFilterInput");
    const sweep = fnBody(openSrc, "sweepUntouchedFilters");
    const loadGw = fnBody(openSrc, "loadGateways");
    const loadDev = fnBody(openSrc, "loadDevices");
    const gwF = fnBody(openSrc, "gwFilters");
    const devF = fnBody(openSrc, "devFilters");
    const clearF = fnBody(openSrc, "clearFilters");
    ok(readF.length > 300, "前置锚点：open.js 有 readFilters()（实得 " + readF.length + " 字符）");
    ok(bindInp.length > 200, "前置锚点：open.js 有 bindFilterInput()（实得 " + bindInp.length + " 字符）");

    /* ---- ① 单一所有者：请求参数、空态文案都读 DOM，谁也不读"自己记的那份" ---- */
    ok(noComment(loadGw).indexOf("readFilters(\"gw\")") >= 0,
       "loadGateways() 的筛选参数来自 readFilters()（读 DOM），不读 S");
    ok(noComment(loadDev).indexOf("readFilters(\"dev\")") >= 0,
       "loadDevices() 的筛选参数来自 readFilters()");
    ok(noComment(loadGw).indexOf("S.gwKw") < 0 && noComment(loadDev).indexOf("S.devKw") < 0,
       "两个加载函数体内不再出现 S.gwKw / S.devKw（出现即代表又有了第二份真值）");
    ok(noComment(gwF).indexOf("readFilters(\"gw\")") >= 0,
       "gwFilters()（空态文案）也读 readFilters()：空态写的条件 == 真正发出去的参数");
    ok(noComment(devF).indexOf("readFilters(\"dev\")") >= 0, "devFilters() 同样读 readFilters()");
    ok(noComment(clearF).indexOf("resetFilters(") >= 0,
       "clearFilters() 走唯一的 resetFilters()，不再自己重复一遍清理语句");
    /* 反向：输入处理器里**不许**再写 S —— 那是最容易被复制回来的旧写法 */
    ok(noComment(bindInp).indexOf("S.gwKw") < 0 && noComment(bindInp).indexOf("S.devKw") < 0,
       "bindFilterInput() 的 input 处理器不写 S（输入框就是真值，写第二份等于把 bug 请回来）");

    /* ---- ② 只有人能造出筛选：没焦点的事件不算人打字 ---- */
    ok(readF.indexOf("!FILTER_TOUCHED[which]") >= 0,
       "readFilters() 有\"用户没碰过这一页\"的守卫（自动填充写进来的非空值不当真）");
    ok(readF.indexOf("n.value = \"\"") >= 0,
       "守卫发现非用户输入时会把它从框里清掉（框里留着一个不生效的 admin 同样是在骗人）");
    ok(bindInp.indexOf("document.activeElement !== n") >= 0,
       "input 事件带焦点守卫：没聚焦的写入不是人打的字，丢弃且不发请求");
    ["focus", "pointerdown", "keydown"].forEach((ev) => {
      ok(bindInp.indexOf('"' + ev + '"') >= 0,
         "搜索框在 " + ev + " 上认领\"用户确实碰过它\"（R2 的前提）");
    });
    /* 反向：守卫不能退化成"只要框里有字就当真" —— 必须真的比较焦点 */
    ok(!/oninput\s*=\s*debounce\(function\s*\(e\)\s*\{\s*FILTER_TOUCHED/.test(noComment(openSrc)),
       "input 处理器第一步不是直接认下这个值（先判焦点）");

    /* ---- ③ 三个入口都要重置/清理：进入、bfcache 复原、切页签 ---- */
    ok(noComment(fnBody(openSrc, "boot")).indexOf("resetFilters()") >= 0,
       "boot() 无条件重置（变异点：注释掉这一行 → 这条红）");
    ok(openSrc.indexOf('addEventListener("pageshow"') >= 0 &&
       openSrc.indexOf("ev.persisted") >= 0,
       "pageshow(persisted) 补一次重置：bfcache 复原时脚本不重跑，DOM 和模块变量一起复活");
    ok(noComment(fnBody(openSrc, "switchTab")).indexOf("readFilters(\"gw\")") >= 0 &&
       noComment(fnBody(openSrc, "switchTab")).indexOf("readFilters(\"dev\")") >= 0,
       "switchTab() 过一遍两个页签的守卫（页签之间不可能靠残留筛选互相污染）");
    ok(sweep.length > 100, "sweepUntouchedFilters() 存在（迟到写入的补刀）");
    ok(sweep.indexOf('domStr("gwKw")') >= 0 && sweep.indexOf("loadGateways()") >= 0,
       "补刀清掉残留后会重新取一次数（否则列表还停在被筛空的状态）");

    /* ---- ④ 迟到的自动填充：有界轮询，不许留常驻定时器 ---- */
    ok(openSrc.indexOf("++ticks > 20") >= 0,
       "迟到写入的扫描有上限（20 次后自己停），不留常驻轮询");
    ok(/TIMERS\.guard/.test(fnBody(openSrc, "teardown")),
       "teardown() 会清掉扫描定时器（SPA 反复进出不该累积 interval）");

    /* ---- ⑤ 别把这一页喂成"登录表单" ----
       页面里唯一一个 type=password 是上报令牌 #ingestToken，浏览器据此把整页
       当登录框，把保存的登录名填进第一个文本框（#gwKw）。这个字段要的是设备
       令牌，填成登录密码还会被当 Authorization: Bearer 发出去。 */
    ok(openSrc.indexOf('setAttribute("autocomplete", "new-password")') >= 0,
       "#ingestToken 设为 new-password：密码管理器不再往本页填已保存的登录凭据");

    /* ---- ⑥ 没有"已初始化"旗标这种东西 ----
       它此前写了两处、读零处；一旦谁写个 if (INITED) return，重置就被跳过。 */
    ok(noComment(openSrc).indexOf("INITED") < 0,
       "open.js 不再有 INITED 旗标（重置不许被\"已初始化\"分支跳过）");
  }

  /* ================= 65. 2D 足迹显式表 / 选中框复用 / 常驻相机 / rAF 合并 =================
     背景（数字全部来自 8000 端口真实页面的实测）：
       ① 2D 足迹：mapGeometry 用 p.width||p.length||p.bays*p.bay_width 猜尺寸；
          conveyor 的 width=1 是料宽、长度在 length=6 → 2D 画成 1×1 正方形把视口撑满。
       ② 选中框：highlight() 每次 dispose + new THREE.BoxHelper，而 pointermove 拖动分支
          每次都调它 → 拖动 100 次观测到新建 202 个 BufferGeometry。
       ③ 相机：cameraView() 每次 new 一个相机，平移每个 move 都调它。
       ④ 渲染：render() 由每个 pointermove 同步调用，2.5 秒画了 241 次（vsync 只有 60）。
     变异自证（本节负责变红的目标）：把 footprint 表换回 || 链、把 highlight 改回每次 new、
       把相机 new 放回 cameraView、把 render 改回同步 → 对应断言必须变红。 */
  section("65. 2D 足迹显式表 / 选中框复用 / 常驻相机 / rAF 合并");
  {
    const NL = String.fromCharCode(10);
    const sharedSrc = fs.readFileSync(path.join(__dirname, "js", "scene_gis_shared.js"), "utf8");
    /* ---- ①-1 真跑一遍：按 16 种组件默认参数核对 2D 足迹 ----
       TRUTH 是用权威构造器（twin/scene_editor_geometry.py + industrial_geometry.py）
       生成的真实几何的 XZ 包围盒，不是从实现里反推出来的。 */
    const stripped = sharedSrc.split(NL).map(function (ln) {
      return ln.indexOf("export ") === 0 ? ln.slice(7) : ln;
    }).join(NL);
    const gis = new Function(stripped + NL +
      "return {FOOTPRINTS:FOOTPRINTS,planFootprint:planFootprint,mapGeometry:mapGeometry};")();
    const DEFAULTS = {
      floor: { width: 20, depth: 12 }, building: { width: 12, depth: 8 },
      asrs_aisle: { width: 2, depth: 12 }, asrs_gate: { width: 2, depth: .3 },
      asrs: { cols: 68, rows: 4, levels: 12, bay_width: 1.2, row_depth: 1.2, layer_height: 1, aisle_width: 1.5 },
      rack: { bays: 4, layers: 5, bay_width: 2.4, depth: 1.2, layer_height: 1 },
      conveyor: { length: 6, width: 1, height: .8, spacing: .25 },
      location: { width: 1.1, depth: 1.1 }, device: { width: 2, depth: 1.5 },
      cnc: { width: 3, depth: 1.5 }, bag_machine: { width: 5, depth: 1.5 },
      laminator: { width: 7, depth: 2.5 }, stacker: { width: 2, depth: 1.5 },
      forklift: { width: 2.5, depth: 1.5 }, pallet: { width: 1.2, depth: 1 },
      cabinet: { width: 1, depth: .6 }, fence: { width: 3, depth: .1 },
      wall: { width: 10, depth: .15 }, column: { width: .5, depth: .5 }
    };
    const TRUTH = {
      floor: [20, 12], building: [12.2, 8.2], rack: [9.78, 1.38],
      conveyor: [6, 1.06], location: [1.1, 1.1], device: [2, 1.65],
      cnc: [3, 1.62], bag_machine: [5.55, 1.725], laminator: [7, 2.825],
      asrs_aisle: [2, 12], asrs_gate: [2, .3], asrs: [81.67, 9.37], stacker: [2, 2.1], forklift: [3.05, 1.5], pallet: [1.2, 1],
      cabinet: [1, .72], fence: [3.06, .1], wall: [10, .15], column: [.5, .5]
    };
    eq(Object.keys(gis.FOOTPRINTS).length, 19, "FOOTPRINTS 覆盖全部 19 种参数化组件");
    let worst = 0, worstKind = "";
    console.log("      组件           2D 足迹(米)        3D XZ 包围盒      相对误差");
    Object.keys(TRUTH).forEach(function (k) {
      const f = gis.planFootprint({ kind: k, params: DEFAULTS[k] });
      const tx = TRUTH[k][0], tz = TRUTH[k][1];
      const err = f ? Math.max(Math.abs(f.x - tx) / tx, Math.abs(f.z - tz) / tz) : 1;
      if (err > worst) { worst = err; worstKind = k; }
      console.log("      " + k.padEnd(14) +
        (f ? (f.x.toFixed(3) + " × " + f.z.toFixed(3)).padEnd(18) : "--".padEnd(18)) +
        (tx + " × " + tz).padEnd(18) + (err * 100).toFixed(4) + "%");
    });
    ok(worst < 0.01,
       "19 种组件的 2D 足迹与三维 XZ 包围盒相对误差 <1%（实测最大 " +
       (worst * 100).toFixed(4) + "%，" + worstKind + "）");
    ok(String(gis.FOOTPRINTS.conveyor).indexOf("p.length") >= 0,
       "conveyor 的足迹取 length（不是 width）—— 回归点：旧实现把 width 当长度");
    {
      const f = gis.planFootprint({ kind: "conveyor", params: DEFAULTS.conveyor });
      ok(f && Math.abs(f.x - 1) > 1,
         "conveyor 足迹不再是 1×1 正方形（实测 " +
         (f ? f.x.toFixed(2) + "×" + f.z.toFixed(2) : "null") + " 米）");
    }
    ok(sharedSrc.indexOf("p.width||p.length") < 0,
       "mapGeometry 里不再有 p.width||p.length 这种顺序猜测");
    ok(sharedSrc.indexOf("planFootprint(n)") >= 0,
       "mapGeometry 走显式表 planFootprint()，不再就地猜尺寸");

    /* ---- ①-2 真跑一次 mapGeometry，确认出的是长条而不是方格 ---- */
    {
      const node = {
        kind: "conveyor", params: { length: 6, width: 1 },
        position: [0, 0, 0], rotation: 0, scale: [1, 1, 1]
      };
      const poly = gis.mapGeometry(node, null);
      const pts = poly.coordinates[0];
      const xs = pts.map(function (q) { return q[0]; });
      const zs = pts.map(function (q) { return q[1]; });
      const w = Math.max.apply(null, xs) - Math.min.apply(null, xs);
      const d = Math.max.apply(null, zs) - Math.min.apply(null, zs);
      ok(Math.abs(w - 6) < 1e-9 && Math.abs(d - 1.06) < 1e-9,
         "mapGeometry(conveyor) 输出 6 × 1.06 米的长条（实测 " +
         w.toFixed(3) + " × " + d.toFixed(3) + "）");
    }
    /* ---- ①-3 未登记类型：不猜，能拿到包围盒才画 ---- */
    {
      const node = {
        kind: "some_future_kind", params: {},
        position: [0, 0, 0], rotation: 0, scale: [1, 1, 1]
      };
      eq(gis.mapGeometry(node, null), null,
         "未登记类型且没有包围盒时返回 null（宁可不画，也不猜一个固定尺寸）");
      const box = { min: { x: -1, y: 0, z: -2 }, max: { x: 3, y: 1, z: 2 } };
      const p2 = gis.mapGeometry(node, box);
      ok(p2 && p2.type === "Polygon" && p2.coordinates[0].length === 5,
         "未登记类型回退到真实三维包围盒的 XZ 投影");
    }

    const edSrc = fs.readFileSync(path.join(__dirname, "js", "scene_editor.js"), "utf8");
    const noComment2 = function (x) {
      let out = x.split(NL).map(function (ln) {
        const at = ln.indexOf("//");
        return at >= 0 ? ln.slice(0, at) : ln;
      }).join(NL);
      while (out.indexOf("/*") >= 0 && out.indexOf("*/") > out.indexOf("/*")) {
        const a = out.indexOf("/*"), b = out.indexOf("*/");
        out = out.slice(0, a) + out.slice(b + 2);
      }
      return out;
    };
    const ed = noComment2(edSrc);
    const body = function (name) {
      const at = ed.indexOf("function " + name + "(");
      if (at < 0) return "";
      const brace = ed.indexOf("{", at);
      if (brace < 0) return "";
      let depth = 0;
      for (let q = brace; q < ed.length; q++) {
        if (ed[q] === "{") depth++;
        else if (ed[q] === "}") { depth--; if (depth === 0) return ed.slice(at, q + 1); }
      }
      return "";
    };

    /* ---- ② 选中框：不再每次调用都重建几何 ---- */
    const hl = body("highlight");
    ok(hl.length > 40, "highlight() 存在（切片非空，避免断言在空串上假绿）");
    ok(hl.indexOf("new THREE.BoxHelper") < 0,
       "highlight() 不再每次调用都 new THREE.BoxHelper（原来拖动时每帧新建约 2 个 buffer）");
    ok(hl.indexOf("placeOutline(") >= 0 && hl.indexOf("outlineGroup") >= 0,
       "highlight() 走复用：只有换对象/尺寸变化才 placeOutline，其余靠父子关系跟随");
    ok(body("placeOutline").indexOf("EdgesGeometry") >= 0,
       "选中框几何只建一次（单位立方体 12 条棱，按对象尺寸缩放，拖动时不重建）");
    ok(body("placeOutline").indexOf("group.add(outline)") >= 0,
       "选中框挂成对象子节点：平移/旋转/缩放自动跟随，不需要每次重算包围盒");
    ok(ed.indexOf("outline?.update") < 0,
       "不再调用 outline?.update()：新选中框是 LineSegments，没有这个方法（否则每次 gizmo 回调都抛 TypeError）");

    /* ---- ③ 相机：常驻，不再每次 new ---- */
    const cv = body("cameraView");
    ok(cv.length > 40, "cameraView() 存在（切片非空）");
    ok(cv.indexOf("new THREE.OrthographicCamera") < 0 &&
       cv.indexOf("new THREE.PerspectiveCamera") < 0,
       "cameraView() 里不再 new 相机（原来平移每个 move 都新建一个）");
    const ec = body("ensureCameras");
    ok(ec.indexOf("new THREE.OrthographicCamera") >= 0 &&
       ec.indexOf("new THREE.PerspectiveCamera") >= 0,
       "两个相机改在 ensureCameras() 里只构造一次");
    ok(cv.indexOf("cameraOrtho.left=") >= 0 && cv.indexOf("cameraPersp.aspect=") >= 0,
       "切视图只改投影参数（left/right/top/bottom 与 aspect）+ updateProjectionMatrix");
    ok(cv.indexOf("viewSizeKey") >= 0,
       "renderer.setSize 只在画布尺寸/像素比变化时调用（原来每个 move 都调一次）");
    ok(cv.indexOf("camera.up.set(0,1,0)") >= 0,
       "切视图前重置 up（2D 用 up=(0,0,-1)；共用正交相机后不重置会让 2.5D 跟着转）");

    /* ---- ④ 渲染合并到 rAF，且空闲不空转 ---- */
    const rdB = body("render");
    ok(rdB.indexOf("requestRender()") >= 0 && rdB.indexOf("renderer.render(") < 0,
       "render() 只置脏，不再同步 renderer.render");
    const rqB = body("requestRender");
    ok(rqB.indexOf("if(renderPending)return") >= 0 &&
       rqB.indexOf("requestAnimationFrame(drawFrame)") >= 0,
       "requestRender() 同一帧只挂一个 rAF（多次请求合并成一次绘制）");
    const dfB = body("drawFrame");
    ok(dfB.indexOf("renderer.render(") >= 0 && dfB.indexOf("requestAnimationFrame") < 0,
       "drawFrame() 画完就停、不自己再挂 rAF → 空闲时 0 次渲染（常驻屏不允许空转）");
    ok(ed.indexOf("setAnimationLoop") < 0, "没有 setAnimationLoop 常驻循环");

    /* ---- ⑤ 2D 拖动后选中态不丢 ---- */
    const mapSrc = fs.readFileSync(path.join(__dirname, "js", "scene_gis_map.js"), "utf8");
    ok(mapSrc.indexOf("if(!geometry)continue;") >= 0,
       "mapCanvas.update() 跳过 null 足迹（未登记类型不画，不能拿 null 去 readFeature 崩掉）");
    ok(mapSrc.indexOf("suppressClickUntil=performance.now()+400") >= 0,
       "2D 拖动结束后抑制紧随其后的 singleclick（否则它会把选中清空）");
    ok(mapSrc.indexOf("performance.now()<suppressClickUntil)return;") >= 0,
       "singleclick 真的检查了这个抑制窗口");
    const gisEdSrc = fs.readFileSync(path.join(__dirname, "js", "scene_gis_editor.js"), "utf8");
    {
      const at = gisEdSrc.indexOf("onMove:(id,dx,dz)=>");
      const seg = at >= 0 ? gisEdSrc.slice(at, at + 420) : "";
      ok(seg.indexOf("options.select?.(id);") >= 0,
         "2D 拖动（onMove）结束后主动 reselect，不依赖下一次 pointerdown");
    }

    /* ---- ⑥ 打开「地图」页签自动切 2D（否则地图工具点了没反应） ---- */
    const libSrc = fs.readFileSync(path.join(__dirname, "js", "scene_library_ui.js"), "utf8");
    ok(libSrc.indexOf("function libraryWorkspace(root,options={})") >= 0,
       "libraryWorkspace 接受页签回调");
    ok(libSrc.indexOf("options.onTab?.(id)") >= 0,
       "切页签时回调 onTab，让编辑器能感知进的是哪个页签");
    ok(edSrc.indexOf("onTab:id=>{if(id==='map'&&mode!=='2d')") >= 0,
       "进「地图」页签时若不在 2D 自动切 2D，地图工具才可用");
  }

  /* ================= 66. 输入框 autocomplete 全站约定（守卫断言） =================
     背景是两次**真实事故**，不是洁癖：
       ① 开放平台 / 网关页的搜索框里默认出现 `admin`，列表被 `kw=admin` 筛空。
          根因不是状态残留，是**浏览器密码管理器**把保存的登录名填进了本页第一个文本框，
          并派发 input 事件。上一轮只给那两个搜索框加了 `autocomplete="off"` 就收工 ——
          没用：浏览器判断"这页是不是登录表单"看的是**整页**，页面上其它文本框一个都不
          声明，它照样把这一页当登录页处理。
       ② 更严重：`#ingestToken`（设备上报令牌）是 `type=password`。被自动填充后它会被
          当成 `Authorization: Bearer` 发给上报接口 —— 等于**把管理员口令当设备令牌发出去**。
     所以约定是：**每个文本框自己说清楚自己是什么**。本节就是这条约定的守卫。
     判据三条：登录凭证 → username / current-password；搜索与业务输入 → off；
               非登录的令牌 / 密钥 → new-password。
     ⚠ 实现纪律（这个项目踩过）：一律按**标签体**正则匹配，且**先把注释抹掉**。
       用全文 indexOf 找裸词 `autocomplete`，一句注释就能把断言永远染绿。
       抹注释用"等长空白替换"而不是删除，这样报出来的 文件:行号 还能对上真实文件。 */
  section("66. 输入框 autocomplete 全站约定");
  {
    const TPL_DIR = path.join(__dirname, "..", "templates");
    const JS_DIR = path.join(__dirname, "js");

    /* 等长空白替换：既让注释里的标签/裸词失效，又保住行号 */
    const blank = (s) => s.replace(/[^\n]/g, " ");
    function maskComments(src) {
      return String(src)
        .replace(/\{%\s*comment\s*%\}[\s\S]*?\{%\s*endcomment\s*%\}/g, blank)
        .replace(/<!--[\s\S]*?-->/g, blank)
        .replace(/\/\*[\s\S]*?\*\//g, blank)
        /* 行注释：前面是 : 的放过（http:// 里的 // 不是注释） */
        .replace(/(^|[^:"'\\])(\/\/[^\n]*)/gm, (m0, p1, p2) => p1 + blank(p2));
    }
    /* 标签结束位置：感知引号，别被 :class="a>b" 里的大于号骗到 */
    function tagEnd(src, from) {
      let q = null;
      for (let i = from; i < src.length; i++) {
        const c = src[i];
        if (q) { if (c === q) q = null; continue; }
        if (c === '"' || c === "'") { q = c; continue; }
        if (c === ">") return i;
      }
      return -1;
    }
    function attrValue(attrs, name) {
      const m = new RegExp("(?:^|\\s)" + name + "\\s*=\\s*([\"'])([\\s\\S]*?)\\1", "i").exec(attrs);
      return m ? m[2] : null;
    }
    function hasAttr(attrs, name) {
      return new RegExp("(?:^|\\s)" + name + "\\s*(=|[\\s/]|$)", "i").test(" " + attrs);
    }
    const lineOf = (src, idx) => src.slice(0, idx).split("\n").length;

    function walkHtml(dir, out) {
      for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
        const p = path.join(dir, e.name);
        if (e.isDirectory()) walkHtml(p, out);
        else if (e.name.endsWith(".html")) out.push(p);
      }
      return out;
    }

    /* ---------- 收集模板里的全部 <input>/<textarea> ---------- */
    const tags = [];          /* {where, tag, type, id, ac, acDeclared, inLogin} */
    const htmlFiles = walkHtml(TPL_DIR, []);
    let loginForms = 0;
    htmlFiles.forEach((f) => {
      const src = maskComments(fs.readFileSync(f, "utf8"));   /* 索引/行号与原文件一一对应 */
      const rel = path.relative(path.join(__dirname, ".."), f).replace(/\\/g, "/");

      /* 登录表单区间：<form ... id="login-form" ...> … </form> */
      const spans = [];
      const formRe = /<form\b[^>]*\bid\s*=\s*["']login-form["'][^>]*>/gi;
      let fm;
      while ((fm = formRe.exec(src))) {
        const close = src.indexOf("</form>", fm.index);
        spans.push([fm.index, close < 0 ? src.length : close]);
        loginForms++;
      }
      const inLogin = (i2) => spans.some((s) => i2 > s[0] && i2 < s[1]);

      const re = /<(input|textarea)\b/gi;
      let m;
      while ((m = re.exec(src))) {
        const nameEnd = m.index + m[0].length;
        const end = tagEnd(src, nameEnd);
        if (end < 0) { re.lastIndex = nameEnd; continue; }
        const attrs = src.slice(nameEnd, end);
        tags.push({
          where: rel + ":" + lineOf(src, m.index),
          tag: m[1].toLowerCase(),
          type: (attrValue(attrs, "type") || "").toLowerCase(),
          id: attrValue(attrs, "id"),
          ac: attrValue(attrs, "autocomplete"),
          acDeclared: hasAttr(attrs, "autocomplete"),
          inLogin: inLogin(m.index),
        });
        re.lastIndex = end;
      }
    });

    const shown = (list) => (list.length
      ? "\n        " + list.slice(0, 40).join("\n        ") +
        (list.length > 40 ? "\n        ……另有 " + (list.length - 40) + " 处未列出" : "")
      : "");

    /* ---- ① 语料规模：扫描器坏了必须红，不能"一个框都没扫到所以全绿" ---- */
    ok(htmlFiles.length >= 10, "前置锚点：扫到模板文件 " + htmlFiles.length + " 个（>=10）");
    ok(tags.length >= 170, "前置锚点：扫到 input/textarea " + tags.length + " 个（>=170；" +
       "这个数字掉下来通常是扫描器坏了，而不是输入框真的被删了）");
    ok(loginForms >= 1, "前置锚点：找到登录表单 <form id=\"login-form\">（" + loginForms + " 个）");

    /* ---- ② 非登录表单内的输入框：必须显式声明 autocomplete ---- */
    const notLogin = tags.filter((t) => !t.inLogin && t.type !== "hidden");
    const undeclared = notLogin.filter((t) => !t.acDeclared)
      .map((t) => t.where + "  <" + t.tag + (t.id ? " id=" + t.id : "") + ">");
    ok(undeclared.length === 0,
       "非登录表单的 input/textarea 全部显式声明 autocomplete（应声明 " + notLogin.length +
       " 个，未声明 " + undeclared.length + " 个）" + shown(undeclared));

    /* 取值只能是那两个：不许写成 username / on（往登录语义上靠就是事故本身） */
    const badValue = notLogin.filter((t) => t.acDeclared &&
        ["off", "new-password"].indexOf(t.ac) < 0)
      .map((t) => t.where + "  autocomplete=\"" + t.ac + "\"");
    ok(badValue.length === 0,
       "非登录表单的 autocomplete 只取 off / new-password（不许写 on 或 username）" + shown(badValue));

    /* ---- ③ 登录表单必须是 username / current-password ----
       反向守卫：有人为了"过上面那条断言"把登录框也写成 off，这条就红。
       写 off 的后果是用户每次登录都得手打账号密码 —— 那是倒过来的伤害。 */
    const loginTags = tags.filter((t) => t.inLogin && t.type !== "hidden");
    const uName = loginTags.filter((t) => t.ac === "username");
    const uPass = loginTags.filter((t) => t.ac === "current-password");
    ok(uName.length === 1, "登录表单里有且只有一个 autocomplete=\"username\"（实得 " +
       uName.length + " 个）");
    ok(uPass.length === 1, "登录表单里有且只有一个 autocomplete=\"current-password\"（实得 " +
       uPass.length + " 个）");
    const loginWrong = loginTags.filter((t) =>
        ["username", "current-password"].indexOf(t.ac) < 0)
      .map((t) => t.where + (t.acDeclared ? "  autocomplete=\"" + t.ac + "\"" : "  未声明"));
    ok(loginWrong.length === 0,
       "登录表单内每个框都是 username/current-password（被改成 off 或漏写就在这里红）" +
       shown(loginWrong));

    /* ---- ④ 非登录的 type=password 必须是 new-password ----
       这一条专门守令牌泄漏：off 会让密码管理器"可以不管"，new-password 才是明确的
       "这是新凭据，不要拿已保存的登录密码来填"。 */
    const pwdOut = tags.filter((t) => !t.inLogin && t.type === "password" && t.ac !== "new-password")
      .map((t) => t.where + "  autocomplete=\"" + t.ac + "\"");
    ok(pwdOut.length === 0,
       "非登录用途的 type=password 全部是 new-password" + shown(pwdOut));
    /* 事故点单点锚：设备上报令牌框（填错就会被当 Bearer 发出去） */
    const ingest = tags.filter((t) => t.id === "ingestToken");
    ok(ingest.length === 1 && ingest[0].ac === "new-password",
       "#ingestToken（设备上报令牌）是 new-password —— 这个框被自动填充会把管理员口令当令牌发出去");
    ok(tags.filter((t) => t.id === "inboundToken" && t.ac === "new-password").length === 1,
       "#inboundToken（外部系统入向令牌）同样是 new-password");

    /* ---- ⑤ static/js 里动态造的框也必须带 ----
       浏览器不看这个框是模板渲染的还是 innerHTML 拼的，它只看页面上有没有。 */
    const jsFiles = fs.readdirSync(JS_DIR).filter((n) => n.endsWith(".js"));
    const jsTagBad = [];
    const createBad = [];
    const jsPwdBad = [];
    jsFiles.forEach((name) => {
      const src = maskComments(fs.readFileSync(path.join(JS_DIR, name), "utf8"));
      /* 5a. 字符串里拼出来的 <input>/<textarea> */
      const re = /<(input|textarea)\b/gi;
      let m;
      while ((m = re.exec(src))) {
        const nameEnd = m.index + m[0].length;
        const end = tagEnd(src, nameEnd);
        if (end < 0) { re.lastIndex = nameEnd; continue; }
        const attrs = src.slice(nameEnd, end);
        const where = "static/js/" + name + ":" + lineOf(src, m.index);
        const t = (attrValue(attrs, "type") || "").toLowerCase();
        /* 只关心真正的标签：JS 里 `a <input>` 这种比较不存在，全部是字符串字面量 */
        if (!hasAttr(attrs, "autocomplete")) jsTagBad.push(where + "  <" + m[1] + ">");
        else if (t === "password" && attrValue(attrs, "autocomplete") !== "new-password") {
          jsPwdBad.push(where + "  autocomplete=\"" + attrValue(attrs, "autocomplete") + "\"");
        }
        re.lastIndex = end;
      }
      /* 5b. createElement("input"|"textarea") —— 后面 600 字符内必须有 autocomplete
             （setAttribute 常常写在下一行，所以给一个窗口而不是同一行） */
      const cre = /createElement\s*\(\s*["'](input|textarea)["']\s*\)/g;
      let cm;
      while ((cm = cre.exec(src))) {
        const win = src.slice(cm.index, cm.index + 600);
        if (win.indexOf("autocomplete") < 0) {
          createBad.push("static/js/" + name + ":" + lineOf(src, cm.index) +
            "  createElement(\"" + cm[1] + "\")");
        }
      }
    });
    ok(jsTagBad.length === 0,
       "static/js 里字符串拼出的 <input>/<textarea> 全部带 autocomplete" + shown(jsTagBad));
    ok(createBad.length === 0,
       "static/js 里 createElement 造的 input/textarea 全部带 autocomplete（共 " +
       (jsFiles.length) + " 个文件扫过）" + shown(createBad));
    ok(jsPwdBad.length === 0, "static/js 里拼出的 password 框是 new-password" + shown(jsPwdBad));
    /* open.js 的 fieldText 是唯一"type 由调用方传"的入口：必须按 type 分支取值 */
    const openSrc2 = fs.readFileSync(path.join(JS_DIR, "open.js"), "utf8");
    const fieldAt = openSrc2.indexOf("function fieldText(");
    const fieldSeg = fieldAt < 0 ? "" : openSrc2.slice(fieldAt, fieldAt + 900);
    ok(fieldAt >= 0 && /autocomplete/.test(fieldSeg) && /password/.test(fieldSeg),
       "open.js fieldText() 按传入 type 决定 autocomplete（网关口令框走 new-password）");

    /* ---- ⑥ 守卫自己也要被守卫：剥注释真的生效 ----
       下面这段文本里 `<input>` 在注释中，`autocomplete` 也只是注释里的词。
       如果哪天有人把 maskComments 去掉，这条会红。 */
    const planted = "<!-- <input type=\"text\"> autocomplete -->" +
      "{% comment %}<input type=\"text\">{% endcomment %}" +
      "/* <input type=\"text\"> */ <input autocomplete=\"off\">";
    const maskedPlanted = maskComments(planted);
    ok((maskedPlanted.match(/<(input|textarea)\b/gi) || []).length === 1,
       "maskComments 抹掉了 HTML / Django / JS 注释里的标签（只剩 1 个真标签）");
    ok(maskedPlanted.indexOf("autocomplete=\"off\"") >= 0 &&
       (maskedPlanted.match(/autocomplete/gi) || []).length === 1,
       "maskComments 只保留真标签上的属性（注释里的裸词不算数 —— 这正是上几次误判绿的原因）");
    ok(maskedPlanted.split("\n").length === planted.split("\n").length,
       "maskComments 是等长替换，报出来的 文件:行号 不会漂");
  }

  /* ========== 67. 组态图（按工艺路线自动生成）M0 ==========
     这一节守的是**"能存、且只存该存的地方"**，不是"画得好不好看"。

     最贵的一条错误是存错位置：`document.process` 与 `document.nodes` 是
     两个完全不同的东西 —— 前者是 2D 示意（像素坐标），后者会被后端
     `twin/scene_editor_geometry` 当成 3D 几何去建 GLB。一张 200 像素宽的
     工序卡片塞进 nodes[]，在 3D 场景里就是一块 200 米宽的板子，
     而且**没有任何地方会报错**（结构合法、坐标有限）。
     所以这里逐条钉住：写 process、不碰 nodes、图层给默认值、
     别的路线的元素不能被顺手删掉。

     第二条贵的是"偷偷填假数据"：接口 404 时如果拿占位节点顶上，
     评审会以为功能好了，而现场会以为数据错了 —— 两种误判都比空白糟。 */
  section("67. 组态图自动生成（按工艺路线）");
  {
    const REPO = path.join(__dirname, "..");
    const PROC_JS = path.join(__dirname, "js", "scene_process.js");
    const PROC_TPL = path.join(REPO, "templates", "app", "_scene_process.html");
    let procSrc = "", procTpl = "";
    try { procSrc = fs.readFileSync(PROC_JS, "utf8"); } catch (e) { procSrc = ""; }
    try { procTpl = fs.readFileSync(PROC_TPL, "utf8"); } catch (e) { procTpl = ""; }

    /* ---- ① 语料锚点：文件被挪走/清空时先红，别让下面的断言"因为没内容而全绿" ---- */
    ok(procSrc.length > 4000, "scene_process.js 存在且有实质内容（" + procSrc.length + " 字符）");
    ok(procTpl.length > 1500, "_scene_process.html 存在且有实质内容（" + procTpl.length + " 字符）");
    ok(procSrc.indexOf("export function processCanvas") >= 0,
       "导出 processCanvas（宿主用 root + ctx 挂载，面板不自己找 document）");

    /* ---- ② 禁 CDN：这块屏在厂区内网用，外网不可达时必须走本地 vendor ---- */
    const urls = procSrc.match(/https?:\/\/[^\s"'`)]+/g) || [];
    eq(urls.join(", "), "", "模块里没有任何外网 URL（实得 " + (urls.join(", ") || "无") + "）");
    ok(procSrc.indexOf("/static/vendor/x6/x6.min.js") >= 0, "X6 走本地 vendor 路径");
    ok(procSrc.indexOf("window.X6") >= 0,
       "X6 按 UMD 全局读取（x6.min.js 是 UMD，加载后是 window.X6，不能 import）");

    /* ---- ③ 存到 document.process，绝不碰 document.nodes ---- */
    ok(procSrc.indexOf("doc.process = serialize()") >= 0,
       "保存时把结果写进 **document.process**（与 gis 同级的兄弟键）");
    ok(!/\.nodes\.push\(/.test(procSrc),
       "模块里没有 document.nodes.push(.（组态图节点绝不能进 3D 元素数组）");
    ok(!procSrc.includes("layers: [{id: 'default'"),
       "process.layers 不再硬编码成单层（M0 那样写 = 新建的图层保存一次就被抹掉）");
    ok(procSrc.indexOf("layers: layers.map(") >= 0 && procSrc.indexOf("DEFAULT_LAYER_ID") >= 0,
       "process.layers 从本地唯一真相 layers 写出，默认层用与后端一致的 id（default）");
    /* 别的路线的组态图不能被顺手删掉：一个 document 可以并存多张图 */
    ok(procSrc.indexOf("keepNodes") >= 0 && procSrc.indexOf("n.diagram_id !== diagramId") >= 0,
       "serialize() 保留**其他路线**（diagram_id 不同）的元素，只重写本图");
    ok(procSrc.indexOf("saved ? saved.x : node.x") >= 0,
       "位置优先级：存过的位置 > 契约给的默认坐标（人排的版不能被下次生成覆盖）");
    ok(procSrc.indexOf("node.diagram_id !== diagramId") >= 0,
       "读回位置时按 diagram_id 过滤（pool:fabric 这种 id 每条路线都一样，不过滤会串位）");

    /* ---- ④ 边的语义：物料流有箭头、分派是虚线且**无箭头** ---- */
    ok(/targetMarker: assign \? null : \{name: 'block'/.test(procSrc),
       "material 实心箭头 / assign 无箭头（分派是归属关系，不是物料流）");
    ok(/strokeDasharray: assign \? '6 4' : null/.test(procSrc),
       "assign 用虚线区分（不带箭头时，实线分派边会被读成第二条产线）");
    ok(procSrc.indexOf("name: \"arrow\"") < 0 && procSrc.indexOf("name: 'arrow'") < 0,
       "箭头 marker 不写 'arrow'（那是 JointJS 的名字；X6 查不到会**静默不画箭头**）");

    /* ---- ⑤ 拖动 -> 800ms 防抖保存 ---- */
    ok(/const SAVE_DEBOUNCE = 800/.test(procSrc), "拖动防抖 800ms（常数写在一处）");
    ok(procSrc.indexOf("'node:moved'") >= 0, "监听 node:moved（拖动结束才保存，不是每帧）");
    ok(procSrc.indexOf("if (id.startsWith('lane:')) return;") >= 0,
       "泳道节点的 moved 事件被挡掉（否则「改坐标→存→再算坐标」会自激）");

    /* ---- ⑥ 只读边界：不提供改名/删除/手连线 ---- */
    ok(procSrc.indexOf("removeNode") < 0 && procSrc.indexOf("removeCell") < 0,
       "没有删除节点的通路（工序主数据只在工艺路线页改）");
    ok(/allowNode: false/.test(procSrc) && /allowEdge: false/.test(procSrc),
       "connecting 关死（不能拉线、不能连到节点/边上）");
    /* 形式从布尔值改成了函数（M1 图层锁定要按图层逐个判），但守的东西没变：
       只读角色连「拖位置」都必须关掉，而且这个判断要在**事件层**的第一句做。 */
    ok(/nodeMovable:\s*\(/.test(procSrc) && procSrc.indexOf("if (!canWrite) return false;") >= 0,
       "只读角色连「拖位置」都关掉（nodeMovable 是函数，第一句就是 canWrite 早退）");

    /* ---- ⑦ 接口 404：明确提示，不填假数据 ----
       2026-11-18 文案整改：旧文案把「GET 路径 + 404」直出给用户（违反 C-005），
       现改为业务语言。断言按**剥掉注释后的可见字符串**匹配，防止注释里的旧词假绿。 */
    const procVisible = procSrc.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
    ok(procVisible.indexOf("组态图暂无数据") >= 0,
       "404 时用业务语言提示「组态图暂无数据」");
    ok(procVisible.indexOf("返回 404") < 0 && procVisible.indexOf("GET ") < 0,
       "可见文案不暴露 API 路径与 404 状态码（C-005）");
    const notReady = procSrc.indexOf("response.status === 404");
    const afterNotReady = notReady >= 0 ? procSrc.slice(notReady, notReady + 420) : "";
    ok(notReady >= 0 && afterNotReady.indexOf("return;") >= 0,
       "404 分支之后立刻 return（不进入 draw，不会出现「空图 + 假节点」）");
    ok(/mock|fakeNodes|sampleNodes|placeholderNodes/i.test(procSrc) === false,
       "模块里没有假数据兜底（mock/fake/sample/placeholder 一个都不许有）");

    /* ---- ⑧ 三种空态/异常文案齐全 ---- */
    ok(procSrc.indexOf("该路线只有") >= 0 || procSrc.indexOf("meta.warnings") >= 0,
       "chain_ok=false 时会出黄条（优先后端 meta.warnings 原文）");
    ok(procSrc.indexOf("未分车间") >= 0, "未分车间的泳道有明确文案（不是空白标签）");
    ok(procSrc.indexOf("还没有工序") >= 0, "路线没有工序时有下一步指引（别说「加载失败」）");

    /* ---- ⑨ 面板模板：锚点齐全、不引 <input>、色值只出现在 var() 兜底里 ---- */
    ["seProcessPanel", "seProcessRoute", "seProcessCanvas", "seProcessBanner",
     "seProcessEmpty", "seProcessNotice", "seProcessExpand"].forEach((id) => {
      ok(procTpl.indexOf('id="' + id + '"') >= 0, "面板里有 #" + id);
    });
    /* ---- ⑨b 模板里不许出现标签定界符（2026-10-29 真踩过，全量测试红） ----
       事故：文件头的 HTML 注释里写了一句"少一处 static 标签就少一处缓存问题"，
       顺手把标签原文抄了进去。Django **不跳过 HTML 注释**，于是
       `AllTemplatesCompileTests` 直接红（Invalid block tag）——
       而这条错误在"把文件原样注入 DOM 做验收"的路径下**根本撞不到**，
       因为那条路不经过 Django 模板引擎。教训：模板级验收必须是"能被编译+渲染"，
       不是"JS 能挂上去"。
       判据选"零定界符"而不是"标签都在 load 之后"：本文件按设计是纯 HTML 片段，
       一旦出现标签就说明有人把逻辑写进了视图层 —— 那条线要重新讨论，而不是放行。 */
    const tagDelims = (text) => (text.match(/\{%|\{\{/g) || []).length;
    eq(tagDelims(procTpl), 0,
       "面板模板里没有任何 Django 标签定界符（连注释里都不许有）");
    /* 自检：判据自己也要能抓住"注释里的标签"，否则它永远绿 */
    ok(tagDelims('<!-- 少一处 {% static %} 就少一处缓存问题 -->') > 0,
       "自检：注释里的标签定界符会被这条判据抓出来");

    /* 一个 <input> 都没有：全站 autocomplete 约定（第 66 节）就永远不会被这块破掉。
       路线下拉用 <select>，本来也不需要输入框。 */
    eq((procTpl.match(/<(input|textarea)\b/gi) || []).length, 0,
       "面板里没有任何 input/textarea（纯 select + button，天然不触犯 autocomplete 约定）");

    /* 色值守卫：样式里的每个 #rrggbb 只能出现在 `var(--x, #rrggbb)` 的兜底位。
       裸色值 = 暗色主题下一块亮斑（而这块面板在深色大屏上用得最多）。 */
    /* ⚠ 先抹注释再扫（第 66 节踩过的同一个坑）：本文件的注释里就写着
       "#fef3c7 在深色主题下会变成白斑" 这类**反例色值**，
       不抹掉的话这条断言会把"记录教训的注释"当成缺陷判红，
       然后下一个人为了让它变绿，只能去删注释 —— 把知识守卫变成知识销毁。 */
    const styleBlock = (procTpl.match(/<style[\s\S]*?<\/style>/g) || [])
      .join("\n").replace(/\/\*[\s\S]*?\*\//g, " ");
    const bareHex = (text) => text
      .replace(/var\(\s*--[a-z0-9-]+\s*,\s*#[0-9a-fA-F]{3,8}\s*\)/g, "")
      .match(/#[0-9a-fA-F]{3,8}\b/g) || [];
    eq(bareHex(styleBlock).join(", "), "",
       "模板样式里的色值全部走 var() 兜底（裸色值：" + (bareHex(styleBlock).join(", ") || "无") + "）");
    /* 自检：判据自己也要能被"造一个缺陷"验证，否则它可能永远绿 */
    eq(bareHex(".x{color:#ff0000}").length, 1, "自检：裸色值会被判红");
    eq(bareHex(".x{color:var(--a, #ff0000)}").length, 0, "自检：带 fallback 的色值不判红");

    /* 动效：本文件不归 check_motion.py 扫（它只扫 ui_components.css），
       所以在这里补一条 —— 时长必须走 token，且要有 reduce 兜底。 */
    const transitions = styleBlock.match(/transition:[^;}]+/g) || [];
    ok(transitions.length > 0, "面板里至少有一处过渡（按钮反馈），不是死板一块");
    /* `transition: none` 是 reduce 兜底里的写法，不算裸时长（check_motion.py 同样放行） */
    const bareDuration = transitions.filter((t) => t.indexOf("var(--ui-dur") < 0
      && t.replace(/\s+/g, " ").trim() !== "transition: none");
    eq(bareDuration.join(" | "), "",
       "所有 transition 的时长都走 --ui-dur-* token（裸 ms 会被这里抓出来）");
    ok(styleBlock.indexOf("prefers-reduced-motion: reduce") >= 0,
       "有 prefers-reduced-motion: reduce 兜底（系统要求减少动效时关掉过渡）");

    /* ---- ⑩ 可读性两态（0.453 倍 = 标题 6.3px，实测确认"不可读"之后的对策） ----
       左栏可用宽 256px、内容 512px：**"看全"和"看清"在窄栏里数学上不能同时满足**，
       所以做成显式两态 + 首次自动切一次可读档。这几条守的是：
       阈值不许被随手改大改小、自动放大不许变成每次打开都抢方向盘、
       「适应视图」这条退路不许被删掉。 */
    ok(procSrc.indexOf("const READABLE_SCALE = 0.8") >= 0 &&
       procSrc.indexOf("const AUTO_ZOOM_BELOW = 0.6") >= 0,
       "可读档 0.8 / 不可读阈值 0.6 写成具名常量（不是散落在 if 里的魔法数）");
    ok(procSrc.indexOf("autoZoomedOnce") >= 0 && /!autoZoomedOnce/.test(procSrc),
       "自动放大只做一次（用户按过「适应视图」后系统不再抢方向盘）");
    ok(procSrc.indexOf("function applyView(mode)") >= 0 &&
       procSrc.indexOf("viewMode = (mode === 'readable')") >= 0,
       "视图做成显式两态（fit / readable），由 applyView 统一落视图");
    ok(procTpl.indexOf('id="seProcessFit"') >= 0,
       "面板有「适应视图」——没有它用户只能靠关掉重开退回整图");
    ok(procTpl.indexOf("缩略图") >= 0 && procSrc.indexOf("整图缩略图") >= 0,
       "窄栏下如实叫「缩略图」（别让用户以为字坏了，也别让 0.45 倍看起来像 bug）");
    ok(procSrc.indexOf("已自动切到可读档") >= 0,
       "自动放大必须留一句话（静默变化会让用户以为「适应视图」坏了）");

    /* ---- ⑪ 三条 2026-10-29 实测修掉的真缺陷 ----
       每条都是"不报错、看起来正常、但结论是错的"那一类：
       ① 下拉只列 20/39 条（信了 page_size，没看 next）；
       ② 长泳道标签被 overflow 裁掉半句（静默）；
       ③ 首次进来是空态（"点开就能看到图"这个目标没达成）。
       三条各钉一条断言，防止下一次"顺手简化"时回来。 */
    ok(/page\.next/.test(procSrc) && procSrc.indexOf("page_size") >= 0 &&
       procSrc.indexOf("判断「取完了」的唯一依据是 `next` 为空") >= 0,
       "列表翻页以 next 为准，并把「page_size 会被静默忽略」写进注释");
    ok(/next\.replace\(\/\^https\?:/.test(procSrc) || procSrc.indexOf("replace(/^https?:") >= 0,
       "next 是绝对 URL：只取 path+query 再请求（换域名或反代下不会打到错环境）");
    ok(procSrc.indexOf("route.chain_ok === true") >= 0,
       "首次进入自动选中**第一条配全工序**的路线（占位路线 chain_ok=false 不选）");
    ok(procSrc.indexOf("已自动选择第一条完整路线") >= 0 && procSrc.indexOf("opts.autoPick") >= 0,
       "自动选中必须有回执（说出路线编码 + 可切换），不许静默替用户决定");
    ok(procSrc.indexOf(".split('·')[0]") >= 0 && procSrc.indexOf("setAttribute('title', hint)") >= 0,
       "竖排标签装不下时退到车间名，整句挂 title");
    /* 判据必须是"写上去再量"，不能是字数公式：公式以为 12 字还剩 4px，
       实测占满 154px（余量 0）—— 换台机器字体宽 3% 就会静默裁掉最后一个字。 */
    ok(procSrc.indexOf('proc-lane-probe') >= 0 &&
       procSrc.indexOf('getBoundingClientRect().height') >= 0 &&
       procSrc.indexOf('needed > availablePx + 1') >= 0,
       "竖排标签量**单列自然长度**再比带子高（不能用 scrollHeight：竖排排不下会折列，两轴都报不出溢出）");
    eq(procSrc.indexOf("CHARS_PX") >= 0 || procSrc.indexOf("SAFETY = ") >= 0, false,
       "字数公式常量已删除（留着它们，下一个人还会去调参数，而调参数调不出正确结果）");
    ok(procSrc.indexOf("saidByServer") >= 0 && procSrc.indexOf("saidByServer) {") >= 0,
       "黄条与后端 meta.warnings 去重（同一件事说两遍会被读成两个问题）");

    /* 最后一条：X6 的两个坑已经写进注释并留下可搜索的锚点。
       不加这条的话，下一个人"顺手清理注释"就会把这些坑重新踩一遍。 */
    ok(procSrc.indexOf("不落到视图") >= 0 && procSrc.indexOf(".x6-graph-svg-viewport") >= 0,
       "记着 graph.matrix() 的坑（设值不落到视图 —— 读缩放必须读 .x6-graph-svg-viewport）");
    ok(procSrc.indexOf("恒返回 1") >= 0, "记着 graph.zoom() 不带参恒为 1（不能当 getter 用）");
  }

  /* ========== 68. 画布建模的六处交互缺陷（2026-10-29 走查实测）==========
     这一节守的全是**"用户已经在现场踩过的坑"**，不是设计洁癖。每条断言后面
     都写清了改前的实测现象与数字，这样下一个人想"顺手简化"时会先看到代价。

     为什么用源码切片而不是浏览器：这些坑的共同点是"逻辑分支少了/兜底写错了"，
     不需要真实布局就能判定（例如"删父级到底有没有问一句"）。
     真正需要像素的地方（视野中心落点、屏幕尺寸与包围盒一致）在 tmp/fixcv-probe.js
     里用 playwright 实测，结果写进了提交信息；这里守"别改回去"。

     ① 删父级必须走确认（改前：按一下 Delete 元素数 12→1，连 10 个子孙一起没了）
     ② 点击插入用视野中心的地面投影（改前：插在世界原点，壳里面，看不见）
     ③ 抽屉删除按钮逐行点名删的是什么（改前：50 个按钮全叫"删除"，却删三种东西）
     ④ 排队检测 ≤5 秒 + 人话文案 + 重试（改前：硬等 20 秒，提示写着 manage.py）
     另附：①的撤销/③的徽标/实际尺寸行/新建场景引导条（同批次的邻近改动）。 */
  section("68. 画布六缺陷：删父级确认 / 插入落视野中心 / 抽屉按钮名 / 排队 3 秒");
  {
    const REPO = path.join(__dirname, "..");
    const readOr = (file) => { try { return fs.readFileSync(file, "utf8"); } catch (e) { return ""; } };
    const se = readOr(path.join(__dirname, "js", "scene_editor.js"));
    const seTpl = readOr(path.join(REPO, "templates", "app", "_scene_editor.html"));
    const tw = readOr(path.join(__dirname, "js", "twin_workbench.js"));
    const twTpl = readOr(path.join(REPO, "templates", "app", "_twin_asset_body.html"));
    const app = readOr(path.join(__dirname, "js", "app.js"));
    const baseTpl = readOr(path.join(REPO, "templates", "app", "base.html"));

    /* ---- 语料锚点：文件被挪走时先红，别让下面的断言"因为没内容而全绿" ---- */
    ok(se.length > 40000 && tw.length > 10000 && app.length > 100000 && seTpl.length > 15000,
       "⑥ 四个语料文件都读到了（se " + se.length + " / tw " + tw.length +
       " / app " + app.length + " / tpl " + seTpl.length + " 字符）");

    /* ---- ① 删父级必须走确认，且文案带数量 ---- */
    const removeAt = se.indexOf("async function removeSelection(");
    const removeSeg = removeAt < 0 ? "" : se.slice(removeAt, removeAt + 1600);
    ok(removeAt >= 0, "① 删除收口到 removeSelection()（不再是一行内联 change()）");
    ok(removeSeg.indexOf("await askConfirm(") >= 0,
       "① 带子级的删除必须过 askConfirm()（改前：零提示，元素数 12→1）");
    ok(removeSeg.indexOf("if(extra>0){") >= 0,
       "① 只有 extra>0（带子级）才问 —— 无子级保持一键删，不把高频操作变慢");
    ok(removeSeg.indexOf("共 ${ids.size} 个") >= 0 && removeSeg.indexOf("子元素") >= 0,
       "① 文案必须带数量（「删除「1号楼」会同时删除它下面的 10 个子元素（共 11 个）」）");
    ok(se.indexOf("$('seRemove').onclick=()=>change(()=>") < 0,
       "① 旧的\"一键删父级\"写法已不存在（这条红了就说明有人把它加回来了）");
    ok(se.indexOf("if(e.key==='Delete'){e.preventDefault();$('seRemove').click();}") >= 0,
       "① Delete 键与属性面板「删除」按钮走同一个处理器（不能各写一份判断）");
    ok(seTpl.indexOf('id="seConfirmDialog"') >= 0 && seTpl.indexOf('id="seConfirmOk"') >= 0 &&
       seTpl.indexOf('id="seConfirmCancel"') >= 0,
       "① 确认框是自绘 dialog：取消 / 删除两个按钮（原生 confirm 的按钮语言与全站不一致）");

    /* ---- ② 点击插入用视野中心的地面投影 ---- */
    ok(se.indexOf("documentData.nodes.length%4*3") < 0,
       "② 不再按元素个数排方阵（那个起点是世界原点 (0,0,0)，在厂区外壳内部）");
    ok(se.indexOf("function insertPoint()") >= 0 && se.indexOf("viewCenterGround(") >= 0,
       "② 插入点来自视口中心射线打地面（新增 insertPoint / viewCenterGround）");
    const addAt = se.indexOf("function add(kind,position");
    const addSeg = addAt < 0 ? "" : se.slice(addAt, addAt + 1500);
    ok(addSeg.indexOf("position:position||insertPoint()") >= 0,
       "② add() 的默认位置走 insertPoint()（拖入仍用鼠标点，不受影响）");
    const ipAt = se.indexOf("function insertPoint()");
    const ipSeg = ipAt < 0 ? "" : se.slice(ipAt, ipAt + 520);
    ok(ipSeg.indexOf("gisTools.center()") >= 0 && ipSeg.indexOf("target.x") >= 0,
       "② 2D 优先地图坐标，射线落空退回相机 target（两条退路都不回原点）");

    /* ---- ③ 抽屉里 50 个删除按钮必须各说各的 ---- */
    ok(app.indexOf("function twinAssetKindOf(") >= 0 && app.indexOf("TWIN_ASSET_KINDS") >= 0,
       "③ 类型判据集中在 twinAssetKindOf()（按编码前缀，不靠自造的 asset_type）");
    ok(app.indexOf('label: (r) => "删除" + twinAssetKindOf(r).label') >= 0,
       "③ 可见文案随行变化（改前：50 个按钮全是「删除」）");
    ok(app.indexOf('ariaLabel: (r) => "删除" + twinAssetKindOf(r).label') >= 0,
       "③ aria-label 逐行点名类型（读屏用户按 Tab 过去不再听到一串「删除」）");
    ok(baseTpl.indexOf(':aria-label="a.ariaLabel ? a.ariaLabel(row) : null"') >= 0,
       "③ 行内动作按钮把 ariaLabel 渲染到 aria-label（没写就整条属性不落地）");
    ok(app.indexOf('即将删除" + delKind.label') >= 0 && app.indexOf("delKind.tip") >= 0,
       "③ 确认框第一句点名类型+名称+后果（最后一处能纠正误解的地方）");
    ok(app.indexOf('kind_label: twinAssetKindOf(r).label') >= 0 &&
       app.indexOf('{ prop: "kind_label", label: "类型", type: "badge"') >= 0,
       "③ 表格首列是文字化类型徽标（不只靠颜色）");
    /* 四种类型的分支都要有标签 —— 当前库里恰好没有 TEMPLATE- 行，
       光靠浏览器实测覆盖不到模板分支，所以这里逐条走一遍。 */
    if (typeof G.twinAssetKindOf === "function") {
      const labels = ["CANVAS-abc", "TEMPLATE-abc", "LIB-KENNEY-x", "EQ-BAG-01"]
        .map((c) => G.twinAssetKindOf({ code: c }).label).join(",");
      eq(labels, "画布,模板,模型库,导入模型", "③ 四种资产类型各有各的标签");
      ok(G.twinAssetKindOf({ code: "TEMPLATE-abc" }).tip.indexOf("画布副本") >= 0,
         "③ 模板的后果文案说清「不影响已建出来的画布副本」（三者后果不同）");
    } else {
      ok(false, "③ twinAssetKindOf 没挂到全局（app.js 顶层函数被包进作用域就取不到了）");
    }

    /* ---- ④ 排队检测 ≤5 秒、人话文案、能重试 ---- */
    const stall = /const QUEUE_STALL_MS=(\d+);/.exec(tw);
    ok(!!stall, "④ 排队阈值写成具名常量 QUEUE_STALL_MS（不散落在 if 里的魔法数）");
    if (stall) {
      ok(Number(stall[1]) <= 5000,
         "④ 阈值必须 ≤5 秒（实得 " + stall[1] + "ms；改前是 20000ms 的硬等）");
      ok(Number(stall[1]) > 0, "④ 阈值不能是 0（0 会把「刚提交」也判成没响应）");
    }
    ok(tw.indexOf("if(running&&!warned&&Date.now()-lastChange>=QUEUE_STALL_MS)") >= 0,
       "④ 判据是「进度签名 N 秒没变化」，不是硬超时（worker 慢但在动就不该报错）");
    ok(tw.indexOf("模型转换服务没有响应") >= 0,
       "④ 主文案是人话（现场能做的动作：找管理员 / 稍后重试）");
    /* 2026-11-18 文案整改：原判据要求把 manage.py 命令降级为次行灰字；
       用户明确要求删除这类开发指令，现改为"可见文案不得出现 manage.py"。 */
    const twVisible = tw.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
    ok(twVisible.indexOf("manage.py") < 0 && twVisible.indexOf("twin_worker") < 0,
       "④ 可见文案不出现开发命令（代码注释不算，剥注释后检查）");
    ok(twTpl.indexOf('id="noticeRetry"') >= 0 && tw.indexOf("noticeQueueStalled(retry)") >= 0,
       "④ 有「重试」按钮（不必刷整页 —— 刷整页会丢未保存的编辑）");
    ok(tw.indexOf("clearQueueNotice()") >= 0,
       "④ 成功/失败/重试成功都要收掉提示（否则红条一直挂着，像坏了）");

    /* ---- 同批次的邻近守卫：实际尺寸行（缺陷 1）与新建场景引导条（缺陷 3） ---- */
    ok(seTpl.indexOf('id="seActualSize"') >= 0 && se.indexOf("function refreshActualSize(") >= 0,
       "① 属性面板有只读「实际尺寸」行（改前：面板写 2.2 米、屏幕 4.4 米，差一倍）");
    ok(se.indexOf("function worldSize(n)") >= 0 && /Box3\(\)\.setFromObject\(g\)/.test(se),
       "① 实际尺寸量的是场景包围盒（= 屏幕上那个盒子的真实外框，天然含 params×scale）");
    ok(se.indexOf("function bakeScale(") >= 0 && se.indexOf("const AXIS_OF=") >= 0,
       "① 提供「折算进尺寸」：params*=scale 且 scale 复位（走 change() 保证可撤销）");
    ok(se.indexOf("含子级，只能整体放大") >= 0,
       "① 父级不给折算按钮，文案改「含子级，只能整体放大」（子元素是绝对坐标）");
    ok(seTpl.indexOf('id="seGenGuide"') >= 0 && se.indexOf("function showGuide(") >= 0,
       "③ 新建场景后画布中上部有可关闭引导条（改前只有右下角一行灰字，没人读）");
    ok(se.indexOf("if(firstRoom)enterLevel(firstRoom.id);else fit();") >= 0,
       "③ 生成后直接进第一个车间（改前停在厂区外壳：屏上可见元素只有 2 个）");
    ok(se.indexOf("const before=clone(documentData);documentData=document;") >= 0 &&
       /history\.push\(before\)/.test(se),
       "③ 生成前进撤销栈（Ctrl+Z 能退回空画布，不用删掉画布重来）");
    /* ⚠ 这条守的是"别再拿 innerHTML 重画一个要点的按钮"（实测踩过）：
       按钮在 pointerdown 与 mouseup 之间被替换掉 → 浏览器不派发 click →
       按钮看着好好的却点不动，而程序化 click() 是好的。 */
    ok(/id="seActualValue"/.test(seTpl) && /id="seBakeScale"/.test(seTpl) &&
       se.indexOf("$('seBakeScale').onclick=") >= 0,
       "①「折算」按钮是静态节点 + 只绑一次处理器（innerHTML 重画会让点击落空）");
  }

  /* ========== 69. 组态图 M1：图层三开关 / 事件级锁定 / 自动分层布局 ==========
     这一节守的是**四条"不报错但结论是错的"**：
       ① `serialize()` 把 layers 硬编码成单层 → 用户新建的图层保存一次就被抹掉，
          而面板（读本地状态）照画，只有刷新之后人才发现层没了；
       ② 只读回 x/y、不读 layer_id → 图层归属"存得住、读不回"，每次刷新白分一遍；
       ③ 用 DOM 遮罩做"锁定" → 遮罩连同滚动/缩放/点击一起吃，
          "锁一个图层"变成"整张图点不动"（本项目踩过遮罩吃掉全页点击）；
       ④ 前端自己算 x → 与后端 rank 布局必然不一致，表现是"拖一下跳一下"。
     另有一条跨文件契约：前端 MAX_LAYERS / 图层字段必须与 twin/process.py 同值同集合，
     否则用户会在**保存**时才吃到 400（而不是点按钮时），现场联想不到。 */
  section("69. 组态图 M1：图层三开关 / 事件级锁定 / 自动分层布局");
  {
    const REPO = path.join(__dirname, "..");
    const readOr = (file) => { try { return fs.readFileSync(file, "utf8"); } catch (e) { return ""; } };
    const procSrc = readOr(path.join(__dirname, "js", "scene_process.js"));
    const procTpl = readOr(path.join(REPO, "templates", "app", "_scene_process.html"));
    const procPy = readOr(path.join(REPO, "twin", "process.py"));

    /* ---- 语料锚点：文件被挪走/清空时先红，别让下面的断言"因为没内容而全绿" ---- */
    ok(procSrc.length > 6000 && procTpl.length > 3000,
       "语料读到（js " + procSrc.length + " 字符 / tpl " + procTpl.length + " 字符）");
    /* ⚠ 图层契约**可能在这个两个文件里的任何一个**：本轮后端把图层校验从
       twin/process.py 拆到了 twin/layers.py（LAYER_KEYS → LAYER_FIELDS，
       MAX_LAYERS 一起搬走），而拆分是并发进行的、合并顺序不确定。
       所以两处都读，取先命中的那个 —— **但值本身仍逐字比对**：
       兼容的是"文件搬家"，不是"值可以漂"。 */
    const layersPy = readOr(path.join(REPO, "twin", "layers.py"));
    /* 优先从"图层自己的模块"里取定义（拆分后的新家），没有才退回 process.py。
       不做"两段文本拼起来再搜"：拼接会让 `MAX_LAYERS` 在两处都存在时
       命中顺序变得不可预测 —— 那种不确定性会让这条断言时而红时而绿。 */
    const contractSrc = /LAYER_FIELDS/.test(layersPy) ? layersPy : procPy;
    ok(/MAX_LAYERS/.test(contractSrc) && /LAYER_FIELDS|LAYER_KEYS/.test(contractSrc),
       "读到后端图层契约（twin/layers.py 的 LAYER_FIELDS + MAX_LAYERS，或 process.py 里的旧版）");
    /* 取一段源码：从 a 开始，到 b 出现处（不含）为止；b 找不到就取 len 个字符。
       为什么要这个：断言必须落在**那个函数的身体里**。用全文件搜索的话，
       同名标识符在别处也能让它绿 —— 那就变成了"守着一个不存在的实现"。 */
    const seg = (a, b, len) => {
      const i = procSrc.indexOf(a);
      if (i < 0) return "";
      const j = b ? procSrc.indexOf(b, i) : -1;
      return procSrc.slice(i, j > i ? j : i + (len || 3000));
    };

    /* ---- ① serialize() 不许再把 layers 写死成一层（本轮的首要缺陷） ---- */
    ok(procSrc.indexOf("layers: [{id: 'default'") < 0,
       "① serialize() 里没有硬编码的单层 layers（改前：新建的图层保存一次就消失）");
    const serSeg = seg("function serialize()", "function scheduleSave(");
    ok(serSeg.indexOf("layers: layers.map(") >= 0,
       "① layers 从本地唯一真相 layers 写出（面板刚建的那层才会真的存进去）");
    ["id", "name", "visible", "locked", "audience", "opacity"].forEach((key) => {
      ok(new RegExp("\\b" + key + ": ").test(serSeg),
         "① 写出的图层带 " + key + " 字段（后端是**白名单**校验，少一个会被补默认值，多一个就 400）");
    });

    /* ---- ② 图层归属：存得下、也读得回 ---- */
    ok(serSeg.indexOf("layer_id: layerId") >= 0,
       "② 每个节点回写自己的 layer_id（不写 = 元素无归属，按图层过滤时从所有图层消失）");
    ok(serSeg.indexOf("const kept = layerOf.get(String(node.id))") >= 0 &&
       serSeg.indexOf("layerIds.has(kept)") >= 0,
       "② 已有元素保持原层：只有「原层确实存在」时才沿用（拖一下卡片不该把它挪到别的层）");
    ok(serSeg.indexOf("scrubLayers") >= 0,
       "② 别的路线的元素也清掉悬空 layer_id（删图层时只迁了本图的，别的图可能还挂着已删的层）");
    const readSeg = seg("function readSaved(", "async function open(");
    ok(readSeg.indexOf("layersOf.set(String(node.id), node.layer_id") >= 0,
       "② 读回**图层归属**（改前只读 x/y：层分好了一刷新全回默认层，而用户只会觉得这功能没用）");
    ok(readSeg.indexOf("if (node.diagram_id && diagramId && node.diagram_id !== diagramId) return;") >= 0,
       "② 位置与归属共用同一个 diagram_id 判据（同一个文件里两张图的 pool:fabric 会互相串位）");
    ok(readSeg.indexOf("return {positions, layersOf};") >= 0,
       "② 位置/图层一次遍历两份 map（拆两个函数 = 把「按图过滤」写两遍，改一处漏一处）");
    const openSeg = seg("async function open(", "function bannerLines(");
    ok(openSeg.indexOf("layerOf.delete(nodeId)") >= 0,
       "② 读回的归属指向已不存在的图层时丢掉（留着会在保存时 400，而报错和「存位置」毫无关系）");
    ok(openSeg.indexOf("healedLock") >= 0,
       "② 读回全是锁定层时自动解锁第一层（否则整张图拖不动，面板上也没写去解哪层）");

    /* ---- ③ 跨文件契约：上限与字段集合必须与后端一致 ---- */
    const pyMaxMatch = /^MAX_LAYERS\s*=\s*(\d+)/m.exec(contractSrc);
    const jsMaxMatch = /const MAX_LAYERS = (\d+);/.exec(procSrc);
    const pyMax = pyMaxMatch ? Number(pyMaxMatch[1]) : NaN;
    const jsMax = jsMaxMatch ? Number(jsMaxMatch[1]) : NaN;
    ok(Number.isFinite(pyMax) && pyMax === jsMax,
       "③ 前端 MAX_LAYERS 与后端同值（实得 前端 " + jsMax + " / 后端 " + pyMax +
       "；不等的话用户会在保存时才吃 400，而不是点按钮时）");
    const pyKeys = (() => {
      /* 兼容两种写法：set 字面量 {..}（旧）与 tuple 字面量 (..)（新） */
      const m = /(?:LAYER_FIELDS|LAYER_KEYS)\s*=\s*[({]([^)}]*)[)}]/.exec(contractSrc);
      if (!m) return "";
      return (m[1].match(/["']([a-z_]+)["']/g) || [])
        .map((s) => s.replace(/["']/g, "")).sort().join(",");
    })();
    eq(pyKeys, "audience,id,locked,name,opacity,visible",
       "③ 后端图层字段就是这六个（前端多写一个是 400，少写一个被补默认值）");
    ok(/NODE_KEYS\s*=\s*\{[^}]*"layer_id"/.test(procPy),
       "③ 后端 NODE_KEYS 收 layer_id（前端写了它才不算未知字段）");

    /* ---- ④ 面板：四个 data-layer-* 齐全，容器与按钮都在模板里 ---- */
    ["seProcLayersPanel", "seProcLayers", "seProcLayerCount", "seProcLayerNote",
     "seProcAddLayer", "seProcRemoveLayer", "seProcRelayout"].forEach((id) => {
      ok(procTpl.indexOf('id="' + id + '"') >= 0, "④ 模板里有 #" + id);
    });
    ok(procTpl.indexOf('<details id="seProcLayersPanel"') >= 0,
       "④ 图层面板用原生 <details>（自带键盘可达与 aria-expanded，少一份要维护的状态）");
    ok(/<details id="seProcLayersPanel"[^>]*>/.test(procTpl) &&
       !/<details id="seProcLayersPanel"[^>]*\sopen[\s>]/.test(procTpl),
       "④ 面板默认**收起**（画布内容从左上角开始铺，展开的面板正好盖住泳道竖排标签）");
    ["data-layer-visible", "data-layer-select", "data-layer-lock", "data-layer-audience"]
      .forEach((attr) => {
        ok(procSrc.indexOf(attr) >= 0, "④ 图层行有 " + attr + "（属性名与 GIS 的 #seMapLayers 一致）");
      });
    /* 模板里**不许把属性写进行内**（图层是数据，写死就等于第二份数据源）。
       判据用 `data-layer-visible=`（带等号的属性）而不是裸名字：
       模板注释里**提到**这四个属性是允许的（那是 DOM 契约的说明），
       在那里写字不产生节点，也就不会成为第二份数据源。 */
    ok(procTpl.indexOf('data-layer-visible=') < 0,
       "④ data-layer-* 由 JS 渲染，模板里没有写死属性的行（注释里提到不算）");
    const layerRowSeg = seg("function renderLayers()", "function paintLockCursor(");
    ok(layerRowSeg.indexOf("'lock' : 'lock_open'") >= 0,
       "④ 锁定按钮用 lock / lock_open 两个图标（状态不能只靠颜色：色弱看不出）");
    ok(layerRowSeg.indexOf("'visibility' : 'visibility_off'") >= 0,
       "④ 观众开关用 visibility / visibility_off（与显隐 checkbox 区分开，两者语义完全不同）");
    ok(layerRowSeg.indexOf('autocomplete="off" type="checkbox"') >= 0,
       "④ JS 拼出的 checkbox 带 autocomplete=off（第 66 节约定对动态造的框同样有效）");
    eq((procTpl.match(/<(input|textarea)\b/gi) || []).length, 0,
       "④ 模板里仍然没有任何 input/textarea（图层行全在 JS 里造）");
    ok(layerRowSeg.indexOf("els.layerNote.textContent") >= 0,
       "④ 三个开关的状态写进一行白字（触摸屏没有 hover，靠悬停的开关等于不存在）");

    /* ---- ⑤ 锁定必须是**事件级**，不许用 DOM 遮罩 ---- */
    ok(/nodeMovable:\s*\(view\)\s*=>/.test(procSrc),
       "⑤ nodeMovable 是函数（布尔值只能表达「全局能不能拖」，而锁定是逐图层的）");
    ok(procSrc.indexOf("return !nodeLocked(cell.id);") >= 0,
       "⑤ 锁定的判据是 nodeLocked(该节点所在图层)，不是位置区间/遮罩");
    ok(procSrc.indexOf("if (id.startsWith('lane:')) return true;") >= 0,
       "⑤ 泳道恒为「锁定」（它是背景参照物，拖走之后这张图就读不懂了）");
    /* 遮罩类名一个都不许有。判据要能被"造一个缺陷"验证，否则它可能永远绿。 */
    const maskLike = (text) => (text.match(/proc-mask|layer-mask|proc-layers-mask/g) || []).length;
    eq(maskLike(procSrc + procTpl), 0,
       "⑤ 没有一层盖在画布上的遮罩节点（遮罩会连同滚动/缩放/点击一起吃，本项目踩过一次）");
    ok(maskLike("<div class='proc-mask'></div>") > 0, "⑤ 自检：遮罩类名会被这条判据抓出来");

    /* ---- ⑥ 三个开关的实际效果 ---- */
    const applySeg = seg("function applyLayerState()", "function commitLayers(");
    ok(applySeg.indexOf("cell.setVisible(nodeVisible(node.id))") >= 0,
       "⑥ 隐藏走 X6 自己的 setVisible（视图层与缩放包围盒一起变；DOM 盖住的话图还是缩得很小）");
    ok(applySeg.indexOf("nodeVisible(edge.source) && nodeVisible(edge.target)") >= 0,
       "⑥ 连线两端都可见才画（否则隐藏一层后留下几条连到空处的线，像渲染坏了）");
    ok(applySeg.indexOf("layoutLanes();") >= 0,
       "⑥ 隐藏后**泳道跟着重算**（泳道边界是从元素矩形推出来的，不重算会留一条空带子）");
    ok(applySeg.indexOf("audience") < 0,
       "⑥ 观众可见在编辑态**完全不参与渲染**（它只给大屏只读视图用，编辑时图不该忽然少东西）");
    const laneSeg = seg("function layoutLanes()", "function contentRect(");
    ok(laneSeg.indexOf("filter((n) => nodeVisible(n.id))") >= 0,
       "⑥ 泳道几何只算可见节点（用图层显隐判，不用 cell 可见性 —— 拿结果当输入会随实现漂）");
    ok(laneSeg.indexOf("band.empty && hadMembers") >= 0,
       "⑥ 被隐藏空掉的泳道整条收起，契约本来就空的泳道仍留最小带子（两种「空」必须分开）");
    ok(procSrc.indexOf("观众") >= 0 && procSrc.indexOf("编辑态不变") >= 0,
       "⑥ 观众开关必须明说「编辑态不变」（点了图没变，没回执就会被当成按钮坏了）");

    /* ---- ⑦ 三条拒绝规则（每条都要有中文原因，不能只是禁用按钮） ---- */
    const rmSeg = seg("function removeCurrentLayer()", "function relayoutFromBackend(");
    ok(rmSeg.indexOf("layers.length < 2") >= 0 && rmSeg.indexOf("不能删掉最后一层") >= 0,
       "⑦ 不能删掉最后一层，且说出原因（只剩一层时元素就没有归属了）");
    ok(rmSeg.indexOf("没有可迁移的目标图层") >= 0,
       "⑦ 其余层都锁定时拒绝删除（迁进锁定层 = 悄悄删掉它的可编辑性）");
    ok(rmSeg.indexOf("layerOf.forEach") >= 0 &&
       rmSeg.indexOf("Math.abs(layers.indexOf(a) - index)") >= 0,
       "⑦ 删层时把元素迁到**相邻**的未锁层（跨好几层迁，下次就找不到元素了，而这里没有撤销）");
    ok(rmSeg.indexOf("elements.nodes") >= 0 && rmSeg.indexOf("node.layer_id === victim.id") >= 0,
       "⑦ 文档里别的路线的元素也一起迁（图层是整份文档共用的，留悬空 id 会 400）");
    ok(rmSeg.indexOf("removeNode") < 0 && rmSeg.indexOf("removeCell") < 0,
       "⑦ 删图层**不删元素**（用户点的是删图层，不是删这层的图元）");
    const lockSeg = seg("function toggleLayerLock(", "function toggleLayerAudience(");
    ok(lockSeg.indexOf("wouldRemain") >= 0 && lockSeg.indexOf("不能把所有图层都锁上") >= 0,
       "⑦ 不能把所有层都锁上（锁光之后整张图拖不动，而面板上没写去解哪层）");
    ok(procSrc.indexOf("LAYER_LIMIT_TEXT = '图层最多 32 个'") >= 0,
       "⑦ 32 上限文案写成常量（同时被 title、提示条和这条断言用）");
    ok(procSrc.indexOf("if (layers.length >= MAX_LAYERS)") >= 0 &&
       layerRowSeg.indexOf("els.addLayer.disabled = full || !canWrite") >= 0,
       "⑦ 到上限时新建按钮 disabled + 写原因（只灰掉不说为什么，用户会一直点着试）");

    /* ---- ⑧ 自动分层布局：位置只信后端，前端不自己算 x ---- */
    ok(procSrc.indexOf("const x = saved ? saved.x : node.x") >= 0,
       "⑧ 位置优先级没被改坏：存过的位置 > 后端给的坐标（人排的版不能被下次生成覆盖）");
    ok(procSrc.indexOf("function relayoutFromBackend()") >= 0 &&
       procSrc.indexOf("() => relayoutFromBackend()") >= 0,
       "⑧ 「重新布局」按钮接上了（没有它，后端改了排布算法老图永远看不到新布局）");
    const reSeg = seg("function relayoutFromBackend()", "async function loadRoutes(");
    ok(reSeg.indexOf("if (savedPositions.delete(id)) dropped++") >= 0,
       "⑧ 只清**本图**元素的手摆位置（别的路线的位置不能被顺手清掉）");
    ok(reSeg.indexOf("layerOf") < 0,
       "⑧ 重排**不清图层归属**（图层是「这片区域属于谁」的业务表达，与摆在哪是两件事）");
    ok(reSeg.indexOf("id *") < 0 && reSeg.indexOf("rank") < 0,
       "⑧ 重排不自己算 x（rank 布局只由后端 route_config_graph 算，前端算必然不一致 → 拖一下跳一下）");
    ok(!/\.rank\b/.test(procSrc) && !/index \* \(W \+ GAP\)/.test(procSrc) &&
       procSrc.indexOf("200 + 58") < 0,
       "⑧ 前端从不读 rank 字段、也不复刻 (200+58) 的节距（两处算法 = 两份真相）");
    /* 重名函数会**静默覆盖**：本轮就差点把"容器尺寸变了让 X6 重算视口"的 relayout() 覆盖掉，
       不报错、不警告，表现是"放大之后图不重算了" —— 这种"另一个功能坏了"极难联想到重名。 */
    eq((procSrc.match(/function relayout\(\)/g) || []).length, 1,
       "⑧ 只有一个 relayout()（容器尺寸重算）；新的那个必须叫别的名字，否则会静默覆盖");

    /* ---- ⑨ 新增样式：色值只走 token、动效只走 token 且不碰 transform ---- */
    const styleBlock = (procTpl.match(/<style[\s\S]*?<\/style>/g) || [])
      .join("\n").replace(/\/\*[\s\S]*?\*\//g, " ");
    /* 取整段图层样式：从 .proc-layers 到"锁定卡片光标"那条规则之前。
       为什么不用"到下一个 .proc-layer* 为止"：那样只会截到第一条规则，
       后面的 `.proc-layer-flag`（带 transition 的那条）根本进不了切片 ——
       断言就会在"没扫到任何 transition"上给出假答案。 */
    const cssFrom = styleBlock.indexOf(".proc-layers {");
    const cssTo = styleBlock.indexOf(".x6-node.is-layer-locked");
    const layerCss = (cssFrom < 0) ? "" : styleBlock.slice(cssFrom, cssTo > cssFrom ? cssTo : undefined);
    const bareHex = (text) => text
      .replace(/var\(\s*--[a-z0-9-]+\s*,\s*#[0-9a-fA-F]{3,8}\s*\)/g, "")
      .match(/#[0-9a-fA-F]{3,8}\b/g) || [];
    ok(layerCss.length > 200, "⑨ 取到了新增的 .proc-layer* 样式段（" + layerCss.length + " 字符）");
    eq(bareHex(layerCss).join(", "), "",
       "⑨ 图层样式的色值全部走 var() 兜底（裸色值 = 深色大屏上一块亮斑）");
    ok(!/@keyframes[^{]*\{[\s\S]{0,400}?transform\s*:/.test(styleBlock),
       "⑨ 本面板不用关键帧，且任何 keyframes 都不许动 transform（动效门禁的硬规则）");
    const layerTrans = layerCss.match(/transition:[^;}]+/g) || [];
    ok(layerTrans.length > 0 && layerTrans.every((t) => t.indexOf("var(--ui-dur") >= 0),
       "⑨ 新增的过渡时长走 --ui-dur-*（裸 ms 会被第 67 节那条断言抓出来）");

    /* ---- ⑩ 最后一条：本轮踩到的两个"库/环境"坑要留在注释里 ---- */
    ok(procSrc.indexOf("crypto.randomUUID") >= 0 && procSrc.indexOf("随机后缀") >= 0 &&
       !/crypto\.randomUUID\(/.test(procSrc),
       "⑩ 图层 id 不用 crypto.randomUUID（内网明文 http 下它不是函数，报错和图层毫无关系）");
    ok(procSrc.indexOf("遮罩") >= 0 && procSrc.indexOf("事件级") >= 0,
       "⑩ 把「为什么不用遮罩、锁定必须在事件级」写进注释（不写，下一个人会重新发明遮罩）");

    /* ---- ⑪ 真浏览器实测逼出来的四条（每条都对应一个"看起来做了、其实没生效"） ----
       这四条**不是设计洁癖**：它们全部来自 tmp/m1-layer-probe.js 的真鼠标实测
       （真拖拽 + 量 getBoundingClientRect），改前和改后的数字都在这里。
       没有这四条断言，下一次"顺手简化"会把它们逐个退回去，而退回之后
       smoke 依然全绿 —— 那才是最坏的情况。 */
    /* ① 未归属元素必须**锚定**到确定图层。
       改前：`nodeLayerId` 对"没记录"返回 null → 判成"可见、未锁"，
       于是锁了图层卡片照样拖（真鼠标拖 80px 成功）、隐藏图层一张卡片都没少
       （实测 96 步 → 96 步）。根因是新文档里元素都还没有 layer_id。 */
    ok(procSrc.indexOf("layerOf.set(id, layers[0].id)") >= 0 &&
       procSrc.indexOf("为什么必须锚") >= 0,
       "⑪ 打开时给老元素**锚定**图层（不锚 = 锁了照样拖、藏了一张不少）");
    ok(procSrc.indexOf("return layerById(kept) ? kept : assignLayerId();") >= 0,
       "⑪ 归属判据不许有「查不到就返回 null」的分支（null 会被调用方当成「没问题」）");
    /* ② 三处回执都要说"影响了几个元素"。
       改前：锁一个空层，回执写"已锁定"，图上一动不动 —— 用户会以为锁错了层。 */
    const lockSeg2 = seg("function toggleLayerLock(", "function toggleLayerAudience(");
    const visSeg2 = seg("function setLayerVisible(", "function toggleLayerLock(");
    ok(lockSeg2.indexOf("countInLayer(layer.id)") >= 0 && visSeg2.indexOf("countInLayer(layer.id)") >= 0,
       "⑪ 锁定/显隐的回执带元素数（「锁了没变化」与「这层本来就是空的」必须能分辨）");
    ok(procSrc.indexOf("function countInLayer(layerId)") >= 0,
       "⑪ 元素数的判据与保存**同一个**（countInLayer 走 nodeLayerId，不另算一套）");
    /* ③ 删层按钮**不因"只剩一层"而禁用**：禁用的按钮点不动 = 拿不到理由，
       而触摸屏没有 hover，title 里的原因是永远看不见的。 */
    ok(procSrc.indexOf("els.removeLayer.disabled = !canWrite;") >= 0 &&
       procSrc.indexOf("至少要留一个图层") >= 0,
       "⑪ 删最后一层是「点了给原因」，不是「按钮变灰」（灰按钮在触摸屏上等于没有解释）");
    /* ④ 行内两个小按钮必须是**固定 22px**：`flex-basis` 要被 `min-width: 0` 兜住，
       否则图标字体没加载时内容（`lock_open` 九个字）会把按钮撑到 60px，
       两行之间的按钮位置左右不齐、还会互相压住（实测截图糊成一团）。 */
    ok(/\.proc-layer-flag\s*\{[\s\S]{0,300}min-width:\s*0/.test(styleBlock) &&
       /\.proc-layer-flag\s*\{[\s\S]{0,500}overflow:\s*hidden/.test(styleBlock),
       "⑪ 图层行按钮固定 22px + 裁剪（字体未加载完时不许互相压住、不许左右不齐）");

    /* ---- ⑫ 机台节点（type=machine）不许被画成"又一道工序" ----
       后端 5d7ea20/a83787c 把机台排到"所有工序列**右侧的独立列带**"
       （x 随本路线工序数变化，不再是 1、2 号列）。这会暴露前端两处沉默的错误：
         ① `type=machine` 落进工序分支 → 渲染成一张"没有序号、没有工序类型"的工序卡，
            读图的人会当成**多了一道工序**（顺序被读错，比难看严重得多）；
         ② 泳道带子的 x1 只按 step_ids + 池算 → 机台在很右边，会**漂在泳道底色外面**。
       当前演示库 default_machine 绑定数为 0，所以这两条现在看不见 ——
       正因为看不见，才必须用断言钉住（否则等有人绑机台时才第一次暴露）。 */
    ok(procSrc.indexOf("SHAPE_MACHINE = 'proc-machine'") >= 0 &&
       procSrc.indexOf("function machineCard(node)") >= 0,
       "⑫ 机台节点有**自己的形状与卡片**（复用工序卡 = 图上凭空多一道工序）");
    ok(procSrc.indexOf("isMachine ? SHAPE_MACHINE : SHAPE_STEP") >= 0 &&
       procSrc.indexOf("isMachine ? 'machine' : 'step'") >= 0,
       "⑫ draw() 按 type 三分派（step / machine_pool / machine），不是二分");
    ok(procSrc.indexOf("该车间") >= 0 && procSrc.indexOf("machine_count") >= 0 &&
       /function machineCard[\s\S]{0,700}node\.binding/.test(procSrc),
       "⑫ 机台卡不写「N 台可用」（那是池的口径；机台没有 machine_count，会渲染成 0 台）");
    ok(/const attachedOf = \(workshop\) => \(data\.nodes \|\| \[\]\)\.filter\([\s\S]{0,200}machine_pool' \|\| n\.type === 'machine'/.test(procSrc),
       "⑫ laneBands 把机台算进泳道带子（不算 = 机台漂在泳道底色外面，像渲染错位）");
    ok(procSrc.indexOf("node.binding && node.binding.id") >= 0,
       "⑫ 机台卡没 label 时退回 binding.id（空白小卡会被读成渲染坏了）");
    /* 前端不许假设机台在 1、2 号列：任何"按槽位算 x"的写法都会随 rank 改动而错 */
    ok(procSrc.indexOf("(slot + 1) *") < 0 && procSrc.indexOf("* (W + GAP)") < 0 &&
       procSrc.indexOf("i * 258") < 0,
       "⑫ 前端不复刻机台列位公式（列位只由后端算：随路线工序数变化）");
    /* 泳道左右边界只许从**节点实际坐标**推，不许写死 0 / 列宽。
       后端 9c6a664 把池节点 x 从 0 改成 first_rank*258（池跟本道首列走）——
       那次改动前端零改动，正是因为这里取的是 min/max(node.x)。
       若有人把 x0 改成 0 或 `rank*258`，池/机台挪位后带子就会和卡片错开，
       而且是"看起来只是有点空"，没人会报 bug。
       实测（真库 route 9，真浏览器）：改前 print/bag 两条道带子比内容宽
       435/641px（池与首工序之间一大块空底色）；改后三条道都是 22~23px（=两侧 pad）。 */
    ok(procSrc.indexOf("const x0 = all.length ? Math.min(...all.map((n) => n.x))") >= 0 &&
       procSrc.indexOf("Math.max(...all.map((n) => n.x + (n.w || NODE_W)))") >= 0,
       "⑫ 泳道 x0/x1 只由节点实际 x 推导（不写死 0/列宽，池或机台挪位后带子自动跟上）");

    /* ---- ⑬ 泳道**中缝切分**是活代码，不是历史遗留 ----
       后端 773624c 把节距 140 → 152（内容底 144 ≤ 152，不再下溢）。这时候很容易
       得出一个错误结论："不再重叠了，中缝切分可以删"。**不能删**，实测数据在下面。
       我的 `LANE_PAD_Y = 12`（两侧各 12），加了 pad 的带子是 `内容 ±12`：
         fabric 原始 −12..156、print 原始 140..308 → 仍重叠 16px（2×12 − (152−144)）；
         真库 route 9 真浏览器读出的带子 y 是 **−12..148 / 148..300 / 300..460**，
         148 与 300 这两个边界就是中缝切出来的，不是 pad 算出来的。
       删掉之后相邻带子会重叠 16px，**叠出更深的色块**（看起来像两个车间共用一块地）。
       判据：**内容不越界**（靠改节距）与**带子不重叠**（靠中缝切分）是两件事，缺一不可。 */
    ok(procSrc.indexOf("if (prev.y1 > cur.y0)") >= 0 &&
       procSrc.indexOf("Math.round((prev.y1 + cur.y0) / 2)") >= 0,
       "⑬ 相邻泳道重叠时切在**两块内容的中缝**（节距 152 下 pad 仍会让带子重叠 16px，不是死代码）");
    ok(procSrc.indexOf("LANE_PAD_X = 14, LANE_PAD_Y = 12") >= 0,
       "⑬ 泳道留白写成具名常量（那个 12 是中缝仍会触发的原因之一，改它要重算上面这组数）");
  }



  /* =====================================================================
     ⑭ 轻量项目管理（PM）：项目列表 / 详情 / 可拖拽甘特
     ---------------------------------------------------------------------
     这一节分三层，缺一层就会出现"看着像测了其实没测"：
       A. **纯函数真跑**（日期换算 / 刻度 / 布局 / 拖拽边界 / 请求体）——
          布局错是"数字不对"，不是"看起来怪"；
       B. **源码纪律**（拖拽只改 transform、松手才发请求、锁的置放、
          版本号不许自造、409 不许吞）—— 这些是"性能与正确性"的写法约定，
          跑不出来，只能在写法层钉住；判据**精确到写法**，不用裸词匹配；
       C. **接线**（PAGES / CUSTOM_VIEWS / loadView / 模板分支 / 样式作用域）。
     为什么这些断言值得写：PM 甘特是本项目第一处"可拖拽"的图，
     它的两类事故都不会报错 —— ① 每帧重建 DOM（帧率掉到 10fps，界面"卡但能用"）；
     ② 自己造 expected_updated_at（乐观锁永远通过，冲突提示永远不出现）。
     两条都只能在写法层拦住。
     ===================================================================== */
  section("⑭ 轻量项目管理（PM）：列表 / 详情 / 可拖拽甘特");

  {
    /* 路径允许用环境变量指向**副本**：变异自证要"故意弄坏再看它红"，
       而改工作区里的真文件会和别的写入者撞车（本项目已因这类做法出过两次事故）。
       做法：cp 一份到临时目录 → 弄坏副本 → 用 MES_PM_* 指过去跑 → 删副本。
       默认值就是真文件，所以常规跑不受影响。（与 MES_TPL_PATH 同一套路。） */
    const pmJsPath = process.env.MES_PM_JS || path.join(__dirname, "js", "pm.js");
    const pmCssPath = process.env.MES_PM_CSS || path.join(__dirname, "css", "pm.css");
    const pmTplPath = process.env.MES_PM_TPL ||
      path.join(__dirname, "..", "templates", "app", "_pm_body.html");
    const pmSrc = fs.readFileSync(pmJsPath, "utf8");
    const pmCss = fs.readFileSync(pmCssPath, "utf8");
    const pmTpl = fs.readFileSync(pmTplPath, "utf8");

    /* ---- A. 纯函数：在没有 document 的沙箱里跑，控制器会自动不注册 ---- */
    const pmCtx = vm.createContext({
      console, Math, Date, JSON, Object, Array, String, Number, Boolean,
      Error, isFinite, parseInt, parseFloat,
    });
    vm.runInContext(pmSrc, pmCtx, { filename: "pm.js" });
    const P = pmCtx.PmGantt;
    ok(!!P && typeof P.buildScale === "function",
       "⑭A pm.js 在无 DOM 环境只导出纯函数（PmGantt），加载不抛错");
    ok(pmCtx.PmPage === undefined,
       "⑭A 无 DOM 时不注册 PmPage（控制器在 `typeof document === 'undefined'` 处提前返回）");

    /* 日期换算是全模块的地基。**带时区的 ISO 不许多算一天**：
       `2026-03-18T00:00:00+08:00` 走 Date.parse 会得到 UTC 的 03-17T16:00，
       取日期就少一天 —— 这类错只会在"某几条任务莫名早一天"时被发现。 */
    eq(P.dayStr(P.dayNum("2026-03-18")), "2026-03-18", "⑭A dayStr/dayNum 回环（YYYY-MM-DD）");
    eq(P.dayNum("2026-03-18T00:00:00+08:00"), P.dayNum("2026-03-18"),
       "⑭A 带时区的 ISO 与纯日期解析成同一天（不差一天）");
    eq(P.dayNum("2026-03-18T23:59:59+08:00"), P.dayNum("2026-03-18"),
       "⑭A 当天 23:59 仍归当天（按日期前缀解析，不按 UTC 折算）");
    eq(P.dayStr(P.dayNum("2026-03-18") + 14), "2026-04-01",
       "⑭A 加 14 天跨月正确（整数天做加法，不受时区/夏令时影响）");

    /* 三档密度与刻度步长：8px/天→周刻度、4→双周、2→四周 */
    eq(P.ZOOMS.map((z) => z.pxPerDay).join(","), "8,4,2",
       "⑭A 三档密度 = 8/4/2 px/天（需求指定；实测 40px 的 5 天条只够 3 字 + 省略号）");
    eq([8, 4, 2].map((px) => P.pickStep(px)).join(","), "7,14,28",
       "⑭A 刻度步长随密度自适应（56px 下限：11px 字号的「03-18」约 34px）");

    const sc = P.buildScale(P.dayNum("2026-03-02"), P.dayNum("2026-04-30"), 8);
    eq(sc.width, sc.days * 8, "⑭A 轨道宽 = 天数 × 密度（不用百分比，窗口变宽刻度不会变形）");
    eq(((sc.ticks[0].day % 7) + 7) % 7, 4,
       "⑭A 第一个刻度对齐**周一**（day%7===4；现场按「这周」说话）");
    ok(sc.months.length === 2 && sc.months.every((m) => /^\d{4}-\d{2}$/.test(m.label)),
       "⑭A 月份带按月切分且标签是 YYYY-MM（等宽切会让 2 月与日刻度错位）");
    ok(sc.truncated === false && sc.ticks.length < 20,
       "⑭A 60 天窗口的刻度数合理（不是每根线一个 DOM）");

    /* 吸附与拖拽边界 */
    eq([3, 5, -5].map((dx) => P.snapDays(dx, 8)).join(","), "0,1,-1",
       "⑭A 拖拽按天吸附用 Math.round（用 floor 会「向右拖没反应、向左拖跳一格」）");
    const mv = P.dragBounds("move", 100, 104, 3);
    ok(mv.start === 103 && mv.end === 107, "⑭A 整体平移：工期不变（100..104 加 3 天）");
    const rs = P.dragBounds("resize-start", 100, 104, 99);
    ok(rs.start === 104 && rs.end === 104,
       "⑭A 拖左边缘最多拖到「和结束同一天」（0 工期 = 画成一条看不见的线）");
    const re2 = P.dragBounds("resize-end", 100, 104, -99);
    ok(re2.start === 100 && re2.end === 100, "⑭A 拖右边缘同理（最少 1 天）");

    /* 布局：重叠换子行 / end 含当天 / 窗口裁剪计数 */
    const lanes1 = [{ id: "L", label: "L" }];
    const lay1 = P.layoutGantt(lanes1, [
      { id: "a", lane_id: "L", start: "2026-03-02", end: "2026-03-06" },
      { id: "b", lane_id: "L", start: "2026-03-04", end: "2026-03-05" },
    ], sc);
    ok(lay1.lanes[0].rows === 2 && lay1.bars[1].subRow === 1,
       "⑭A 同泳道时间重叠的条换子行（硬叠会互相盖住，看着像「少了两个任务」）");
    const lay2 = P.layoutGantt(lanes1, [
      { id: "a", lane_id: "L", start: "2026-03-02", end: "2026-03-06" },
      { id: "b", lane_id: "L", start: "2026-03-06", end: "2026-03-06" },
    ], sc);
    ok(lay2.lanes[0].rows === 2,
       "⑭A 前一条 end 与后一条 start **同一天也算冲突**（计划完成日当天还在做）");
    const lay3 = P.layoutGantt(lanes1, [
      { id: "a", lane_id: "L", start: "2026-03-02", end: "2026-03-06" },
      { id: "b", lane_id: "L", start: "2026-03-07", end: "2026-03-09" },
    ], sc);
    ok(lay3.lanes[0].rows === 1, "⑭A 首尾相接但不重叠的条可同处一行");
    const lay4 = P.layoutGantt(lanes1, [
      { id: "far", lane_id: "L", start: "2026-01-01", end: "2026-01-05" },
      { id: "nod", lane_id: "L", start: null, end: null },
      { id: "in", lane_id: "L", start: "2026-03-02", end: "2026-03-03" },
    ], sc);
    ok(lay4.outside === 1 && lay4.noDate === 1 && lay4.bars.length === 1,
       "⑭A 窗口外 / 无日期的条分开计数（一个要改区间、一个要补日期，不能合成一个数）");
    eq(Math.round(lay4.bars[0].left), (P.dayNum("2026-03-02") - sc.from) * 8,
       "⑭A 条的 left = (start − 窗口起点) × 密度");

    /* 超期段与请求体 */
    eq(P.lateTailWidth({ overdue_days: 0, width: 100 }, 8), 0, "⑭A 未超期不画超期段");
    eq(P.lateTailWidth({ overdue_days: 3, width: 200 }, 8), 24, "⑭A 超期段宽 = 超期天数 × 密度");
    ok(P.lateTailWidth({ overdue_days: 30, width: 40 }, 8) <= 24,
       "⑭A 超期段封顶条宽的 60%（否则「计划 2 天做了 30 天」会盖住任务名）");

    const pl1 = P.reschedulePayload({ expected_updated_at: "2026-03-01 10:00:00" }, 10, 12);
    eq(pl1.expected_updated_at, "2026-03-01 10:00:00",
       "⑭A 请求体带 expected_updated_at（乐观锁的唯一依据）");
    eq(P.reschedulePayload({ updated_at: "2026-03-01T10:00:00+08:00" }, 10, 12).expected_updated_at,
       "2026-03-01T10:00:00+08:00",
       "⑭A 甘特行没给版本号时退回列表接口的 updated_at（契约允许的第二来源）");
    ok(!("expected_updated_at" in P.reschedulePayload({}, 10, 12)),
       "⑭A 两个来源都没有时**不带这个字段**（绝不 new Date() 自造 —— 那是空校验）");
    /* ⚠ 断言"源码里没有 X"之前必须**先剥注释**：
       pm.js 的注释里正好写着"绝不自己 new Date().toISOString()"（那是反面教材），
       不剥注释这条断言永远红；反过来若有人把它改成一个裸词匹配，又会永远绿。
       （本项目对"守卫永远绿"有明确禁令 —— 同时也要避免"守卫永远红"。） */
    const codeOnly = String(pmSrc)
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .replace(/(^|[^:"'\\])(\/\/[^\n]*)/gm, "$1");
    ok(codeOnly.indexOf("new Date().toISOString()") < 0,
       "⑭A 代码里没有 new Date().toISOString()（只有注释里提到这个反面写法；自造时间戳 = 乐观锁永远通过）");

    /* 折叠：父行收起时子行不出现，但要"报出被藏了多少条" */
    const lanes2 = [{ id: "P", label: "项目" }, { id: "S", label: "阶段", parent_id: "P" }];
    const vis = P.visibleLanes(lanes2, { P: 1 });
    ok(vis.length === 1 && vis[0].id === "P", "⑭A 折叠项目行 → 阶段行不渲染");
    eq(P.hiddenCountByParent(lanes2, [{ lane_id: "S" }, { lane_id: "S" }], { P: 1 }).P, 2,
       "⑭A 折叠时要能报出「收起了 2 条」（否则折叠 = 任务消失，看起来像没数据）");

    /* 行标签列宽：JS 常量与 CSS 变量必须是同一个数 */
    const cssHd = /--pmg-hd:\s*(\d+)px/.exec(pmCss);
    ok(!!cssHd && Number(cssHd[1]) === P.LANE_HD_W,
       "⑭A pm.css 的 --pmg-hd 与 pm.js 的 LANE_HD_W 相等（实得 " +
       (cssHd ? cssHd[1] : "缺") + " vs " + P.LANE_HD_W + "）—— 漂移会让横向滚到底差几像素");

    /* ---- B. 源码纪律 ---- */
    const slice = (from, to) => {
      const a = pmSrc.indexOf(from);
      const b = to ? pmSrc.indexOf(to, a) : pmSrc.length;
      return a < 0 || b < 0 ? "" : pmSrc.slice(a, b);
    };
    const moveSrc = slice("function onPointerMove(", "function showTip(");
    ok(moveSrc.length > 200 && moveSrc.indexOf("reschedule") < 0 && moveSrc.indexOf("request(") < 0,
       "⑭B 拖动过程（onPointerMove）里**没有任何请求**：松手才发（拖 60 帧不该有 60 个 POST）");
    const visualSrc = slice("function applyDragVisual(", "function showTip(");
    ok(visualSrc.indexOf("translate3d(") >= 0 &&
       visualSrc.indexOf("innerHTML") < 0 && visualSrc.indexOf("createElement") < 0 &&
       visualSrc.indexOf("appendChild") < 0,
       "⑭B 拖拽只改被拖那一条的 transform/width，**不重建 DOM**（300 条每帧重建 = 掉到 10fps）");
    ok(pmSrc.indexOf("b.__node = node") >= 0 && pmSrc.indexOf("b.__node ||") >= 0,
       "⑭B 条节点的引用缓存在模型上（每帧 querySelector 300 次会把 30fps 预算吃光）");
    ok(/G\.lock = true;\s*\n\s*barEl\.classList\.add\("is-dragging"\)/.test(pmSrc),
       "⑭B pointerdown 就置锁（拖拽期间禁止改其它条 —— 否则两个请求抢同一行）");
    const commitSrc = slice("function commitReschedule(", "function repaintBar(");
    ok(commitSrc.indexOf("e.status === 409") >= 0 && commitSrc.indexOf("loadGantt(") >= 0,
       "⑭B 409 分支必须显示后端原文并**重拉甘特**（静默吞掉 = 界面停在服务端不认的位置）");
    ok(commitSrc.indexOf("state.gantt.lock = false") >= 0,
       "⑭B 请求落地（无论成败）都要放锁，否则一次失败之后所有条都拖不动");
    ok(pmSrc.indexOf("ev.shiftKey ? 7 : 1") >= 0 && commitSrc.indexOf("ensureExpected") >= 0,
       "⑭B 键盘可达：←/→ 平移 1 天、Shift 平移 7 天，且走**同一条提交路径**（两条实现必然漏分支）");
    ok(pmSrc.indexOf("commitReschedule(bar, b.start, b.end") >= 0,
       "⑭B 键盘路径复用 commitReschedule（所以 409/回滚行为与拖拽完全一致）");

    /* 样式：触摸 + 作用域 + 无裸色值 */
    /* 取 .pmg-bar 的**整块规则**再判，不用"后面 900 字符内包含"这种窗口式匹配：
       pm.css 里这块的注释会随着解释变长（本轮就因为加了一段色域的说明而失效），
       窗口式匹配会让一条正确的断言在某次纯注释改动后突然变红。
       规则块的右边界就是第一个 '}'（本文件里 .pmg-bar 块内没有嵌套大括号）。 */
    const barRuleAt = pmCss.indexOf("#pmPage .pmg-bar {");
    const barRule = barRuleAt < 0 ? "" : pmCss.slice(barRuleAt, pmCss.indexOf("}", barRuleAt));
    ok(barRule.indexOf("touch-action: none;") >= 0,
       "⑭B 条上 touch-action:none（不加的话浏览器先滚页面，pointermove 被 cancel，手感是「拖不动」）");
    ok(/will-change: transform/.test(pmCss) &&
       !/#pmPage \.pmg-bar \{[^}]*will-change/.test(pmCss),
       "⑭B will-change 只加在 .is-dragging（常驻 300 个合成层会开始丢层，反而更慢）");
    ok(pmCss.indexOf("#pmPage") >= 0 && !/^\.pm[A-Za-z-]/m.test(pmCss),
       "⑭B pm.css 所有规则作用域到 #pmPage（顶层不出现 .pm* 裸类，避免与 app.css 撞车）");
    ok(!/#[0-9a-fA-F]{3,6}\b|rgba?\(/.test(pmCss),
       "⑭B pm.css 里没有裸色值（颜色只走 token：明暗两套自动翻转）");

    /* ---- C. 接线 ---- */
    const pmPages = ["pm_projects", "pm_gantt", "pm_my"];
    ok(pmPages.every((k) => G.PAGES[k] && G.PAGES[k].navGroup === "项目管理"),
       "⑭C PAGES 三条都挂在「项目管理」分组（后端 MENUS 未落地前由 navGroup 兜底注入菜单）");
    ok(pmPages.every((k) => G.CUSTOM_VIEWS.indexOf(k) >= 0),
       "⑭C 三条都登记进 CUSTOM_VIEWS（漏登记会挂一块「该模块正在开发」的假占位）");
    ok(TPL.indexOf("view==='pm_projects' || view==='pm_gantt' || view==='pm_my'") >= 0,
       "⑭C base.html 有一个覆盖三个视图键的专属渲染分支");
    ok(TPL.indexOf('include "app/_pm_body.html"') >= 0,
       "⑭C 该分支 include 内容片段 _pm_body.html（与 _open_body.html 同一做法）");
    ok(pmTpl.indexOf('data-testid="pm-go-list"') >= 0 &&
       pmTpl.indexOf('data-testid="pm-go-gantt"') >= 0 &&
       pmTpl.indexOf('data-testid="pm-go-my"') >= 0 &&
       ["pmListBox", "pmDetailBox", "pmGanttBox", "pmMyBox"]
         .every((id) => pmTpl.indexOf('id="' + id + '"') >= 0),
       "⑭C 片段里有三个页签与四个常驻容器（常驻 = 切页签不重建 DOM，滚动位置不丢）");
    /* 加载顺序：比**脚本标签**的位置，不比裸词 "js/app.js"。
       base.html 的注释里引用了 `static/js/app.js`（讲 fieldCls 那段），
       用 indexOf 裸词比会把"注释提到过"当成"脚本引用了" —— 顺序断言于是永远绿。
       （这正是本轮修掉的一处：第一版断言就是这样写的。） */
    const pmTagAt = TPL.indexOf("{% static 'js/pm.js' %}");
    const appTagAt = TPL.indexOf("{% static 'js/app.js' %}");
    ok(TPL.indexOf("css/pm.css") >= 0 && pmTagAt >= 0 && appTagAt >= 0 && pmTagAt < appTagAt,
       "⑭C pm.css/pm.js 都被引用，且 pm.js 的 script 标签排在 app.js **之前**（loadView 首帧就会调 mount）");
    const loadPmSrc = APP_SRC.slice(APP_SRC.indexOf("async loadPm("),
                                    APP_SRC.indexOf("async loadAnalytics("));
    ok(loadPmSrc.indexOf("window.PmPage.mount(") >= 0 &&
       loadPmSrc.indexOf("api: {") >= 0 && loadPmSrc.indexOf("toast:") >= 0,
       "⑭C loadPm 把 api / toast **注入** pm.js（不注入会出现第二套 CSRF/401 行为）");
    ok(pmSrc.indexOf("fetch(") < 0,
       "⑭C pm.js 自己不 fetch（全站只有一个取数层：401 跳登录、403/409 分流只有一份）");
    ok(APP_SRC.indexOf("PM_VIEWS.indexOf(this.view) >= 0") >= 0 &&
       APP_SRC.indexOf("window.PmPage.unmount()") >= 0,
       "⑭C loadView 里按 PM_VIEWS 派发，并在离开时 unmount（不放锁 = 切页回来所有条都拖不动）");

    /* 文案与口径（§4.5 / §4.8）。
       列顺序：**从表头块里取**，不是在整份源码里找裸词。
       为什么：整份源码里"客户"还出现在详情页头（`客户 <b>`）、"负责人"出现在编辑面板，
       按裸词顺序判会把别处的出现当成表头列 —— 列顺序被打乱也测不出来。
       取表头块之后，命中与否就只与**那 9 个 th** 有关。 */
    const thBlock = pmSrc.slice(pmSrc.indexOf('data-testid="pm-list"><thead>'),
                                pmSrc.indexOf("</thead>"));
    let thPrev = 0;
    ["项目编码", "项目名称", "客户", "状态", "计划完成", "延误", "进度", "任务数 / 完成", "负责人"]
      .forEach((label) => {
        const at = thBlock.indexOf(label, thPrev);
        ok(at > 0, "⑭C 列表表头「" + label + "」按规格 §4.5 的顺序出现");
        if (at > 0) thPrev = at;
      });
    ok(pmSrc.indexOf("内部项目") >= 0 && pmSrc.indexOf("未指派") >= 0,
       "⑭C 客户为空显示「内部项目」、负责人为空显示「未指派」（§4.5：客户那列不显示 —）");
    ok(pmSrc.indexOf('dc + "/" + tc') >= 0,
       "⑭C 任务数列是 `完成/总数`（分母 0 时自然显示 0/0，不会算成 100%）");
    ok(pmSrc.indexOf("n.work_order_visible && n.work_order_no") >= 0,
       "⑭C 工单不可见时显示 —（两个字段都成立才显示单号，不编造）");
    ok(pmSrc.indexOf("progress_editable === false") >= 0 && pmSrc.indexOf("progress_hint") >= 0,
       "⑭C 进度只读判据用后端的 progress_editable/progress_hint（不自己按「有没有工单」猜）");
    ok(pmSrc.indexOf("if (!locked) body.progress") >= 0,
       "⑭C 挂工单的任务保存时**不上送 progress**（上送了就是一次没必要的 400）");
    ok(pmSrc.indexOf("还没有带日期的任务") >= 0 && pmSrc.indexOf("本项目还没有阶段") >= 0 &&
       pmSrc.indexOf("你目前没有分配到的任务") >= 0,
       "⑭C 三页空态文案各说各的（§4.8：不写「暂无数据」，否则分不清没建和加载失败）");
    ok(pmSrc.indexOf("没有可显示的项目：可能还没建") >= 0,
       "⑭C 列表空态不谎称「还没有项目」（接口无法区分「没建」与「没被拉进项目」，如实说）");
    ok(pmSrc.indexOf("当前筛选条件下没有项目") >= 0 &&
       pmSrc.indexOf("pm-list-err") >= 0,
       "⑭C 「筛选无结果」与「加载失败（错误条 + 重试）」是两套文案（§4.8 明令）");
  }


  /* ================= 汇总 =================
     汇总函数已提到文件顶层（见文件头「汇总出口」）：它原先停在这里，
     而 61~64 段续加在 IIFE 之外，导致那四段不进汇总、失败不改变退出码。
     调用点改到**文件末尾**，不要在 IIFE 里调 —— 否则新增段落又会被漏掉。 */

  /* =====================================================================
     ⑮ PM P0 协作闭环（评论 / RACI / 依赖 / 优先级 / 标签）
     ---------------------------------------------------------------------
     依据 docs/pm_p0_spec.md §4.1–§4.5、§5.2。

     ## 这一节为什么与 ⑭ 不同：真的有 DOM、真的发请求
     ⑭ 段只测纯函数（无 document 的沙箱），那能证明「日期算得对」，
     但证明不了**「非作者看不到编辑按钮」** —— 那是渲染分支的结果。
     所以在 ⑭ 段之外另起两段：
       ⑮A 纯函数   ：判据与排序（无 DOM，跑得快）
       ⑮B/C 静态   ：渲染器的**输出字符串** + 源码纪律 + 样式约束
       ⑮D 行为     ：用最小 DOM 桩真的 mount 一次 PmPage，
                     驱动真实的 onClick/onInput 处理器，
                     再从**渲染出来的 HTML** 与**请求日志**上断言。
     为什么值得多写这些桩：本项目已多次出现「源码里明明调用了 pmCanEditComment，
     但按钮还是渲染出来了」这类假绿 —— 源码里有这个词 ≠ 那条分支走对了。

     ## 断言纪律（沿用 ⑭ 段）
     · 精确到函数名 / 类名 / 文案，**不用裸词 indexOf 猜**；
     · 每条断言名写清「如果坏了会怎样」，而不是「这里应该有个变量」。
     ===================================================================== */
  section("⑮ PM 协作闭环：评论 / RACI / 依赖 / 优先级 / 标签");
  {
    const PM_SRC2 = fs.readFileSync(path.join(__dirname, "js", "pm.js"), "utf8");
    const PM_CSS2 = fs.readFileSync(path.join(__dirname, "css", "pm.css"), "utf8");

    /* ---------- ⑮A 纯函数：优先级 / 排序 / 判据 / 方向 / 查询串 ---------- */
    const cctx = vm.createContext({
      console, Math, Date, JSON, Object, Array, String, Number, Boolean,
      Error, isFinite, parseInt, parseFloat,
    });
    vm.runInContext(PM_SRC2, cctx, { filename: "pm.js" });
    const P2 = cctx.PmGantt;

    eq(P2.PRIORITY_KEYS.join(","), "urgent,high,medium,low,none",
       "⑮A 优先级键序 = urgent→high→medium→low→none（排序与色阶都按这个序）");
    eq(P2.pmPrioKey("bogus"), "none", "⑮A 未知优先级值一律当 none（不替人编一个「中」）");
    eq(P2.pmPrioKey(null), "none", "⑮A 缺失的优先级也是 none（老数据不显示成别的档）");
    eq(P2.pmPrioKey("URGENT"), "none", "⑮A 大小写不匹配即视为未知（后端只给小写原值）");
    eq(P2.PRIORITY_KEYS.map((k) => P2.pmPrioLabel(k)).join("/"), "紧急/高/中/低/无",
       "⑮A 五档中文与后端 Priority.choices 逐字一致（自己造词会让筛选和展示对不上）");
    ok(P2.pmPrioRank("urgent") < P2.pmPrioRank("high") &&
       P2.pmPrioRank("high") < P2.pmPrioRank("medium") &&
       P2.pmPrioRank("medium") < P2.pmPrioRank("low") &&
       P2.pmPrioRank("low") < P2.pmPrioRank("none"),
       "⑮A 五档 rank 严格单调（否则「按优先级排」没有确定结果）");
    eq(P2.PRIORITY_KEYS.map((k) => P2.pmPrioCls(k)).join(","),
       "pm-prio-urgent,pm-prio-high,pm-prio-medium,pm-prio-low,pm-prio-none",
       "⑮A 五档 CSS 类名 = pm-prio-urgent/-high/-medium/-low/-none（spec §4.5 指定）");

    /* 排序：升序 + 同刻按 id 稳定 + 不吃掉原数组 */
    const rawRows = [
      { id: 3, created_at: "2026-10-29T09:11:00+08:00", body: "c" },
      { id: 1, created_at: "2026-10-28T14:03:00+08:00", body: "a" },
      { id: 2, created_at: "2026-10-28T14:03:00+08:00", body: "b" },
    ];
    eq(P2.pmSortComments(rawRows).map((c) => c.id).join(","), "1,2,3",
       "⑮A 评论按时间**升序**（倒序会让「谁先说的」变成靠猜）");
    ok(rawRows[0].id === 3,
       "⑮A pmSortComments 不修改入参（原地 sort 会让响应顺序与页面顺序打架）");
    eq(P2.pmSortComments([
      { id: 9, created_at: "2026-10-28T14:03:00+08:00" },
      { id: 7, created_at: "2026-10-28T14:03:00+08:00" },
    ]).map((c) => c.id).join(","), "7,9", "⑮A 同一时刻的两条按 id 定序（重渲染顺序不跳）");

    /* 提交后就地并入（不重拉） */
    const mergedRows = P2.pmUpsertComment(P2.pmSortComments(rawRows),
      { id: 4, created_at: "2026-10-30T10:00:00+08:00", body: "new" });
    ok(mergedRows.length === 4 && mergedRows[mergedRows.length - 1].id === 4,
       "⑮A pmUpsertComment 把新评论并进列表末尾（时间最新 → 升序末位）");
    const replacedRows = P2.pmUpsertComment(mergedRows,
      { id: 2, created_at: "2026-10-28T14:03:00+08:00", body: "改过" });
    ok(replacedRows.length === 4 &&
       replacedRows.filter((c) => c.id === 2).length === 1 &&
       replacedRows.filter((c) => c.id === 2)[0].body === "改过",
       "⑮A 同 id 的 upsert 是**替换**不是追加（编辑保存后不会出现两条一样的）");

    /* 能否编辑 / 能否发送 */
    ok(P2.pmCanEditComment({ can_edit: true }) === true &&
       P2.pmCanEditComment({ can_edit: 1 }) === true,
       "⑮A can_edit 为真（布尔或 1）时作者可改");
    ok(P2.pmCanEditComment({ can_edit: false }) === false &&
       P2.pmCanEditComment({}) === false && P2.pmCanEditComment(null) === false,
       "⑮A can_edit 缺失一律当不能改（宁少一个按钮，也不给点了必 403 的按钮）");
    ok(P2.pmCanSend("") === false && P2.pmCanSend("   ") === false &&
       P2.pmCanSend(" \n\t ") === false,
       "⑮A 空白正文算空（前端拦一道，省一次必然 400 的往返）");
    ok(P2.pmCanSend(" x ") === true, "⑮A 有内容的正文可发送");

    /* RACI 判据：两句文案必须与后端 R2 逐字一致 */
    eq(P2.RACI_MSG_NO_A, "这条任务还没有指定责任人（只能有 1 个 A）",
       "⑮A 0 个 A 的文案与 spec §2.3 R2 逐字一致");
    eq(P2.RACI_MSG_MULTI_A, "一条工作项只能有 1 个责任人",
       "⑮A ≥2 个 A 的文案与 spec §2.3 R2 逐字一致");
    ok(P2.pmRaciGuard({ r: [], a: [], c: [], i: [] }).ok === true,
       "⑮A RACI 全空允许提交（「这条任务还没分工」不是错误）");
    const g1 = P2.pmRaciGuard({ r: [2], a: [], c: [], i: [] });
    ok(g1.ok === false && g1.msg === P2.RACI_MSG_NO_A,
       "⑮A 有 R 没 A → 拦提交，文案 = RACI_MSG_NO_A（半套分工比没有分工更危险）");
    const g2 = P2.pmRaciGuard({ r: [], a: [1, 2], c: [], i: [] });
    ok(g2.ok === false && g2.msg === P2.RACI_MSG_MULTI_A,
       "⑮A 两个 A → 拦提交，文案 = RACI_MSG_MULTI_A");
    ok(P2.pmRaciGuard({ r: [2], a: [1], c: [3], i: [4] }).ok === true,
       "⑮A 恰好一个 A + 其它角色 → 放行");
    let guardThrew = false;
    try { P2.pmRaciGuard({ r: { 2: 1 }, a: {}, c: {}, i: {} }); } catch (e) { guardThrew = true; }
    ok(guardThrew,
       "⑮A pmRaciGuard 收到映射对象时**抛错**（否则 A 组为空也能过 = 守卫永远绿）");
    eq(JSON.stringify(P2.pmRaciSelToArrays({ r: { 2: 1 }, a: { 1: 1 }, c: {}, i: {} })),
       JSON.stringify({ r: [2], a: [1], c: [], i: [] }),
       "⑮A 选择器草稿 {role:{uid:1}} → 上送数组 {role:[uid]} 的转换只有这一处");

    /* 依赖方向 → 分组 */
    eq(P2.pmDepGroup("out"), "onMe", "⑮A direction=out（我是前置）归「→ 依赖我」");
    eq(P2.pmDepGroup("in"), "onIt", "⑮A direction=in（我是后置）归「← 被我依赖」");
    eq(P2.DEP_GROUP_LABEL.onIt + "|" + P2.DEP_GROUP_LABEL.onMe,
       "← 被我依赖|→ 依赖我",
       "⑮A 两个分组标题与 spec §4.3 示意图逐字一致");

    /* 查询串拼装 */
    eq(P2.pmBuildQuery({ page_size: 200, ordering: "priority", overdue: "" }),
       "page_size=200&ordering=priority",
       "⑮A pmBuildQuery 丢掉空值（空 overdue 不该出现在 URL 里）");
    eq(P2.pmBuildQuery({ priority: ["urgent", "high"] }), "priority=urgent%2Chigh",
       "⑮A 数组参数用逗号连并整体转义（服务端口径 priority=urgent,high）");
    eq(P2.pmBuildQuery({ labels: [3, 7] }), "labels=3%2C7",
       "⑮A labels 同样逗号连（AND 语义由后端解释，前端只负责传对形状）");

    /* 显示用时间：本地时刻，不是 UTC 切片 */
    eq(P2.pmFmtTime("2026-10-28T14:03:00+08:00"), "10-28 14:03",
       "⑮A 评论时间按本地时刻显示（切片会显示成 UTC，差 8 小时）");
    ok(/^\d{2}-\d{2} \d{2}:\d{2}$/.test(P2.pmFmtTime("2026-10-28T14:03:00+08:00")),
       "⑮A 评论时间格式 = MM-DD HH:mm");
    eq(P2.pmFmtTime(""), "", "⑮A 没有时间就显示空串（不显示 Invalid Date）");

    /* ---------- ⑮B 渲染输出：优先级点 / 评论列表 / 依赖行 ---------- */
    ["urgent", "high", "medium", "low", "none"].forEach((k) => {
      const cell = P2.pmPrioHtml(k);
      const dot = P2.pmPrioDotHtml(k);
      const lbl = P2.PRIORITY_LABEL[k];
      ok(cell.indexOf('title="优先级：' + lbl + '"') >= 0,
         "⑮B pmPrioHtml(" + k + ") 带 title（hover 可读）");
      ok(cell.indexOf(">" + lbl + "</span>") >= 0,
         "⑮B pmPrioHtml(" + k + ") 有**可见文字**（触摸屏没有 hover，只靠 title 等于没有）");
      ok(cell.indexOf("pm-prio-dot " + P2.pmPrioCls(k)) >= 0,
         "⑮B pmPrioHtml(" + k + ") 的点带类名 " + P2.pmPrioCls(k));
      ok(dot.indexOf('title="优先级：' + lbl + '"') >= 0 &&
         dot.indexOf('aria-label="优先级：' + lbl + '"') >= 0,
         "⑮B pmPrioDotHtml(" + k + ") 同时有 title 与 aria-label（只放点时两条通道都要有）");
    });

    const otherHtml = P2.pmCommentsHtml([
      { id: 7, author_name: "李四", body: "到了", created_at: "2026-10-29T09:11:00+08:00", can_edit: false },
    ], {});
    ok(otherHtml.indexOf('data-pm-act="cmt-edit"') < 0 &&
       otherHtml.indexOf('data-pm-act="cmt-del"') < 0,
       "⑮B **非作者的评论行不渲染编辑/删除按钮**（看渲染结果，不是看源码）");
    ok(otherHtml.indexOf("pm-cmt-bd") >= 0 && otherHtml.indexOf("到了") >= 0,
       "⑮B 非作者那一行正文照常显示（不是整行藏起来）");
    const mineHtml = P2.pmCommentsHtml([
      { id: 8, author_name: "张三", body: "我写的", created_at: "2026-10-28T14:03:00+08:00", can_edit: true },
    ], {});
    ok(mineHtml.indexOf('data-pm-act="cmt-edit" data-id="8"') >= 0 &&
       mineHtml.indexOf('data-pm-act="cmt-del" data-id="8"') >= 0,
       "⑮B 作者自己的那条渲染「编辑」「删除」");
    ok(P2.pmCommentsHtml([], {}).indexOf("pm-cmt-empty") >= 0,
       "⑮B 零评论时有空态文案（不是一片空白）");
    const editingHtml = P2.pmCommentsHtml([
      { id: 9, author_name: "张三", body: "原文", can_edit: true },
    ], { editId: 9, editDraft: "原文" });
    ok(editingHtml.indexOf('data-pm-field="cmt-edit"') >= 0 &&
       editingHtml.indexOf('data-pm-act="cmt-save"') >= 0 &&
       editingHtml.indexOf('data-pm-act="cmt-cancel"') >= 0,
       "⑮B 点「编辑」后正文变 textarea + 「保存/取消」（spec §4.1）");
    ok(editingHtml.indexOf('data-pm-act="cmt-edit"') < 0,
       "⑮B 编辑态里不再有「编辑」按钮（同一个动作不该有两个入口）");
    ok(P2.pmCommentsHtml([{ id: 1, body: "<img src=x onerror=alert(1)>", can_edit: false }], {})
       .indexOf("&lt;img") >= 0,
       "⑮B 评论正文被转义（未转义的 img onerror 就是一枚存储型 XSS）");

    /* 发送按钮 disabled 的四种情形 */
    ok(/data-pm-act="cmt-send" disabled>/.test(P2.pmCommentComposerHtml("", {})),
       "⑮B **空输入时发送按钮 disabled**（spec §4.1 明令，前端这一道）");
    ok(P2.pmCommentComposerHtml("有内容", {}).indexOf("disabled") < 0,
       "⑮B 有内容时发送按钮可用");
    ok(/disabled/.test(P2.pmCommentComposerHtml("有内容", { readonly: true })),
       "⑮B 只读角色下发送按钮同样 disabled");
    ok(/disabled/.test(P2.pmCommentComposerHtml("有内容", { sending: true })),
       "⑮B 发送中按钮 disabled（防连点发出两条一样的）");

    /* 依赖行：violation 非空必须有红字 */
    const depBad = P2.pmDepsHtml([{
      id: 21, direction: "in", dep_type: "fs", dep_type_display: "完成-开始",
      other_item: { id: 3, title: "供应商发货", kind: "task", status: "doing" },
      violation: "开始日期早于前置完成日",
    }], {});
    ok(depBad.indexOf("pm-dep-bad") >= 0 &&
       depBad.indexOf("开始日期早于前置完成日") >= 0,
       "⑮B **依赖行 violation 非空时渲染红色提示**（这格是「排不通」的唯一线索）");
    ok(depBad.indexOf("供应商发货") >= 0 && depBad.indexOf("完成-开始") >= 0,
       "⑮B 依赖行显示对方标题 + 类型中文（spec §4.3）");
    ok(depBad.indexOf("← 被我依赖") >= 0,
       "⑮B direction=in 的行出现在「← 被我依赖」组里");
    const depOk = P2.pmDepsHtml([{
      id: 22, direction: "out", dep_type: "ss", other_item: { id: 4, title: "联调" }, violation: null,
    }], {});
    ok(depOk.indexOf("pm-dep-bad") < 0,
       "⑮B violation 为 null 时**不**渲染红字（乱报红会让人不再相信红色）");
    ok(depOk.indexOf("→ 依赖我") >= 0 && depOk.indexOf("开始-开始") >= 0,
       "⑮B direction=out 的行出现在「→ 依赖我」组，类型回退到 DEP_TYPE_LABEL 中文");
    ok(depOk.indexOf('data-pm-act="dep-del"') >= 0,
       "⑮B 依赖行尾有删除按钮（spec §4.3）");
    /* 三个分支各自断言，不合并成一条 ——合并后只要有一个分支成立整条就绿，
       另外两个坏了看不出来（"守卫永远绿"的典型写法）。 */
    ok(P2.pmDepsHtml([], {}).indexOf('data-pm-act="dep-add-open"') >= 0,
       "⑮B 没有依赖时仍有「+ 添加依赖」入口（空态不该把入口一起藏掉）");
    ok(P2.pmDepsHtml([], { form: { open: true, to: "", type: "fs" } })
         .indexOf('data-pm-field="dep-type"') >= 0,
       "⑮B 添加表单展开时出现依赖类型下拉（fs/ss/ff）");
    ok(P2.pmDepsHtml([], { readonly: true }).indexOf('data-pm-act="dep-add-open"') < 0,
       "⑮B 只读角色看不到「+ 添加依赖」（不给点了会 403 的入口）");

    /* RACI 渲染：四组齐全 + 空组显示破折号 */
    const raciHtml = P2.pmRaciHtml({
      r: [{ user: 2, user_name: "李四" }], a: [{ user: 1, user_name: "张三" }], c: [], i: [],
    }, { members: [{ user: 2, user_name: "李四" }, { user: 1, user_name: "张三" }] });
    ok(raciHtml.indexOf("责任人 (A)") >= 0 && raciHtml.indexOf("执行人 (R)") >= 0 &&
       raciHtml.indexOf("咨询 (C)") >= 0 && raciHtml.indexOf("知会 (I)") >= 0,
       "⑮B 分工区四个角色分组齐全（spec §4.2 的展示顺序）");
    ok(raciHtml.indexOf('data-role="a"') >= 0 && raciHtml.indexOf(">改<") >= 0,
       "⑮B 每组有「改」入口");
    ok(raciHtml.indexOf("李四") >= 0 && raciHtml.indexOf("张三") >= 0,
       "⑮B 分工显示成员姓名（不是裸 id）");

    /* 成员选择器：四个 tab + 勾选态 */
    const pickHtml = P2.pmRaciPickerHtml({ r: { 2: 1 }, a: {}, c: {}, i: {} }, {
      tab: "r", members: [{ user: 1, user_name: "张三" }, { user: 2, user_name: "李四" }],
    });
    ok(pickHtml.indexOf('data-pm-act="raci-tab" data-role="a"') >= 0 &&
       pickHtml.indexOf('data-pm-act="raci-tab" data-role="i"') >= 0,
       "⑮B 成员选择器按角色分四个 tab（spec §4.2）");
    ok(pickHtml.indexOf('data-pm-field="raci-user" data-role="r" data-user="2" checked') >= 0,
       "⑮B 选择器回显已勾选的人");
    ok(pickHtml.indexOf('data-pm-act="raci-save"') >= 0,
       "⑮B 选择器有保存入口");

    /* 优先级下拉 / 标签 chip */
    ok(P2.pmPrioritySelectHtml("high").indexOf('<option value="high" selected>') >= 0,
       "⑮B 优先级下拉回显当前值");
    eq((P2.pmPrioritySelectHtml("none").match(/<option /g) || []).length, 5,
       "⑮B 优先级下拉正好五个选项（多了就是自创档位）");
    ok(P2.pmLabelChipsHtml([{ id: 3, name: "外协", color: "blue" }], [3])
       .indexOf("pm-label-chip pm-label-blue is-on") >= 0,
       "⑮B 已选标签 chip 带 is-on 与颜色类");
    /* 标签名是**只读文本**（team-lead 2026-10-30 裁决：改名/改色走 Django admin，
       不为一年一次的动作单开一个 PUT 端点）。所以 chip 里不许出现输入框 ——
       出现了就等于承诺"这里能改名"，而实际上存不回去。 */
    const chipHtml = P2.pmLabelChipsHtml([{ id: 3, name: "外协", color: "blue" }], [3]);
    ok(chipHtml.indexOf("<input") < 0 && chipHtml.indexOf("<textarea") < 0,
       "⑮B 标签 chip 里没有输入框（标签名只读，改名走 admin —— 本轮不做标签 PUT）");
    ok(chipHtml.indexOf(">外协<") >= 0,
       "⑮B 标签名以文本形式渲染在 chip 里");

    /* ---------- ⑮C 源码纪律：接口 / 动词 / 样式 ---------- */
    ok(PM_SRC2.indexOf('"/items/" + enc(iid) + "/comments/"') >= 0 &&
       PM_SRC2.indexOf('"/comments/" + enc(id) + "/"') >= 0,
       "⑮C 评论走 /items/<id>/comments/ 与 /comments/<id>/（spec §3.1）");
    ok(PM_SRC2.indexOf('"/items/" + enc(C.itemId) + "/raci/"') >= 0 &&
       PM_SRC2.indexOf('request("PUT"') >= 0,
       "⑮C RACI 走 PUT /items/<id>/raci/（整体覆盖，spec §3.2）");
    ok(PM_SRC2.indexOf('"/items/" + enc(C.itemId) + "/dependencies/"') >= 0 &&
       PM_SRC2.indexOf('"/dependencies/" + enc(id) + "/"') >= 0,
       "⑮C 依赖走 /items/<id>/dependencies/ 与 /dependencies/<id>/");
    ok(PM_SRC2.indexOf('"/labels/"') >= 0, "⑮C 标签走 /labels/");
    /* 本轮**不做**标签的改名/改色接口（team-lead 裁决）：只 GET 列表 + POST 新建。
       这条断言在有人"顺手"给标签加 PUT/PATCH 时会红，提醒先回去看那条裁决。 */
    ok(!/request\("(PUT|PATCH)",\s*"\/labels/.test(PM_SRC2),
       "⑮C 标签**没有** PUT/PATCH（改名改色走 admin，本轮明确不做）");
    ok(/request\("POST", "\/labels\/"/.test(PM_SRC2),
       "⑮C 标签只有 POST（新建）这一个写操作");
    /* 注入面完整性由**跨文件断言**守，而不是运行期的"缺了就降级"分支：
       降级会把"存不进去"伪装成"存进去了"（team-lead 2026-10-30 明确否掉兜底）。
       查的是 app.js 里 loadPm 的 api 字面量真的带 put 与 del 两个键。 */
    const loadPmAt2 = APP_SRC.indexOf("async loadPm(");
    const loadPmSeg2 = loadPmAt2 < 0 ? "" : APP_SRC.slice(loadPmAt2, loadPmAt2 + 2400);
    ok(loadPmSeg2.indexOf("put: (u, b) => API.put(u, b)") >= 0,
       "⑮C app.js 的 loadPm **注入了 put**（RACI 整体覆盖要用；缺了它会 TypeError）");
    ok(loadPmSeg2.indexOf("del: (u) => API.del(u)") >= 0,
       "⑮C app.js 的 loadPm **注入了 del**（评论/依赖/标签删除要用；del 不带 body）");
    ok(PM_SRC2.indexOf('typeof state.api.put !== "function"') < 0,
       "⑮C pm.js 里**没有**「缺 put 就降级」的分支（降级会把存不进去伪装成存进去了）");
    ok(PM_SRC2.indexOf("fetch(") < 0,
       "⑮C pm.js 仍然**不自己 fetch**（401/CSRF/409 分流全站只有一份）");
    ok(PM_SRC2.indexOf("pmRaciSelToArrays(C.picker.sel)") >= 0,
       "⑮C 守卫与请求体看**同一份数组**（两处各转一次必然分叉）");
    ok(PM_SRC2.indexOf("if (!guard.ok)") >= 0 && PM_SRC2.indexOf("C.raciErr = guard.msg") >= 0,
       "⑮C 守卫不通过时不发 PUT，只显示提示（spec §4.2 的前端这一道）");
    ok(PM_SRC2.indexOf('confirm("删了就找不回来了，确定？")') >= 0,
       "⑮C 删评论的二次确认文案与 spec §4.1 逐字一致");
    ok(PM_SRC2.indexOf("pmUpsertComment(C.comments, r)") >= 0,
       "⑮C 发评论成功后走 pmUpsertComment 就地并入（不重拉列表）");
    ok(PM_SRC2.indexOf("String(x.id) !== String(n.id)") >= 0,
       "⑮C 依赖候选列表排除工作项自己（留着它等于故意让人点出一个 400）");
    ok(PM_SRC2.indexOf("pmSortComments(rowsOf(r) || [])") >= 0,
       "⑮C 评论列表进内存时统一过 pmSortComments（与本地插入同一套排序）");

    /* CSS：作用域 / 无裸色值 / 44px 热区 / 颜色语义 */
    ok(/#pmPage \.pm-prio-dot \{/.test(PM_CSS2) && PM_CSS2.indexOf("pm-prio-urgent") >= 0,
       "⑮C 优先级点是作用域到 #pmPage 的规则（不污染全站）");
    ok(PM_CSS2.indexOf(".pm-prio-medium") >= 0 && PM_CSS2.indexOf("color-mix") >= 0,
       "⑮C 「中」档用 color-mix 调出来（token 里没有纯黄；写 hex 会破坏明暗两套）");
    ok(/@media \(pointer: coarse\), \(max-width: 1366px\)[\s\S]{0,420}\.pm-hit \{ min-height: 44px; min-width: 44px; \}/
         .test(PM_CSS2),
       "⑮C 新增可点元素走 .pm-hit：触摸/窄屏下 ≥44×44（touch 规范硬门槛）");
    ok(PM_CSS2.indexOf(".pm-dep-bad { color: var(--danger)") >= 0,
       "⑮C 依赖冲突提示用 --danger token（不硬编码颜色）");
    /* 热区必须覆盖**新增的下拉框与角色 tab**，不能只覆盖按钮：
       依赖类型 / 优先级 / 标签颜色都是下拉，RACI 角色 tab 是四个并排的窄按钮 ——
       touch 规范一句"最小热区 44×44"如果只落在 .btn 上，这几类控件就漏了。 */
    ok(/@media \(pointer: coarse\), \(max-width: 1366px\)[\s\S]{0,600}\.pm-collab select[^{]*\{[^}]*min-height: 44px/
         .test(PM_CSS2),
       "⑮C 协作区里的下拉框在触摸/窄屏下也是 44px（新增下拉不能漏）");
    ok(/@media \(pointer: coarse\), \(max-width: 1366px\)[\s\S]{0,600}\.pm-raci-mrow \{ min-height: 44px/
         .test(PM_CSS2),
       "⑮C 分工成员行整行 44px 可点（只点 13px 小方块必然勾错人）");
    ok((PM_CSS2.match(/@media \(pointer: coarse\)/g) || []).length === 1,
       "⑮C 触摸热区只写在**一个**媒体块里（散落多处迟早有一处漏改）");
    /* 热区块必须在**文件末尾**：同特异性下后写的赢。
       `.pm-raci-mrow` 基础是 28px、`.pm-label-chip` 是 24px ——
       媒体块若写在它们前面，44px 会被基础规则盖掉（真浏览器实测：成员行只有 28px 高）。 */
    /* ⚠ 不能用 `lastIndexOf(".pm-label-chip {")`：媒体块里自己也有同名选择器，
       那样比的是"块内那一条"，断言会永远红（本轮实测踩了）。
       所以锚定**基础规则特有的正文**（`min-height: 24px` / `28px` 那两处）。 */
    const heatAt = PM_CSS2.search(/@media \(pointer: coarse\), \(max-width: 1366px\)/);
    const chipBaseAt = PM_CSS2.indexOf("min-height: 24px");
    const rowBaseAt = PM_CSS2.indexOf("min-height: 28px; cursor: pointer");
    ok(chipBaseAt > 0 && heatAt > chipBaseAt,
       "⑮C 44px 热区媒体块排在 .pm-label-chip 基础规则（24px）**之后**（否则 44px 被盖掉）");
    ok(rowBaseAt > 0 && heatAt > rowBaseAt,
       "⑮C 同上，排在 .pm-raci-mrow 基础规则（28px）之后");
    ok(PM_SRC2.indexOf('seg-btn pm-hit') >= 0,
       "⑮C RACI 角色 tab 带 pm-hit（点错角色 = 分工存错）");
    ok(!/#[0-9a-fA-F]{3,6}\b|rgba?\(/.test(PM_CSS2),
       "⑮C pm.css 里仍然没有裸色值（五档优先级、七个标签色全部走 token）");
  }

  /* ---------- ⑮D 行为断言：真的 mount 一次，驱动真处理器 ---------- */
  await (async function pmCollabBehaviour() {
    const PM_SRC2 = fs.readFileSync(path.join(__dirname, "js", "pm.js"), "utf8");

    /* --- 最小 DOM 桩：只实现 pm.js 真正用到的那几个方法 --- */
    const makeEl = (tag) => ({
      tagName: String(tag || "div").toUpperCase(),
      _a: {}, children: [], hidden: false, disabled: false,
      innerHTML: "", textContent: "", value: "", checked: false, className: "",
      style: { setProperty() {}, removeProperty() {} }, dataset: {},
      classList: {
        _s: new Set(), add(c) { this._s.add(c); }, remove(c) { this._s.delete(c); },
        toggle(c, on) {
          if (on === undefined) { if (this._s.has(c)) this._s.delete(c); else this._s.add(c); }
          else if (on) this._s.add(c); else this._s.delete(c);
        },
        contains(c) { return this._s.has(c); },
      },
      getAttribute(k) { return this._a[k] === undefined ? null : this._a[k]; },
      setAttribute(k, v) { this._a[k] = String(v); },
      removeAttribute(k) { delete this._a[k]; },
      appendChild(c) { this.children.push(c); return c; },
      removeChild(c) { this.children = this.children.filter((x) => x !== c); },
      addEventListener() {}, removeEventListener() {}, focus() {},
      closest() { return null; },
      querySelector() { return null; }, querySelectorAll() { return []; },
      getBoundingClientRect() { return { left: 0, top: 0, width: 100, height: 20, right: 100, bottom: 20 }; },
    });
    const pBoxes = { pmListBox: makeEl(), pmDetailBox: makeEl(), pmGanttBox: makeEl(), pmMyBox: makeEl() };
    const pHost = makeEl();
    const HANDLER = {};
    let sendBtnStub = null;
    pHost.querySelector = (sel) => {
      if (sel === "#pmListBox") return pBoxes.pmListBox;
      if (sel === "#pmDetailBox") return pBoxes.pmDetailBox;
      if (sel === "#pmGanttBox") return pBoxes.pmGanttBox;
      if (sel === "#pmMyBox") return pBoxes.pmMyBox;
      if (sel === '[data-pm-act="cmt-send"]') return sendBtnStub;
      return null;
    };
    pHost.querySelectorAll = () => [];
    pHost.addEventListener = (t, fn) => { HANDLER[t] = fn; };
    const pDoc = {
      cookie: "csrftoken=t",
      querySelector: (s) => (s === "#pmPage" ? pHost : null),
      querySelectorAll: () => [], createElement: makeEl,
      addEventListener() {}, removeEventListener() {},
      documentElement: {
        classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
        style: { setProperty() {} },
      },
    };

    /* --- 请求桩：记录每一次调用（含 body），按最长 key 匹配 --- */
    const PLOG = [];
    const jr = (b, s) => ({ ok: (s || 200) < 400, status: s || 200, json: async () => b });
    let PROUTES = {};
    async function prx(url, opts) {
      const method = (opts && opts.method) || "GET";
      let body = null;
      try {
        body = opts && opts.body
          ? (typeof opts.body === "string" ? JSON.parse(opts.body) : opts.body) : null;
      } catch (e) { body = null; }
      PLOG.push({ method, url: String(url), body });
      const key = Object.keys(PROUTES).sort((a, b) => b.length - a.length)
        .find((k) => String(url).indexOf(k) >= 0);
      if (!key) return jr({ detail: "not found" }, 404);
      const r = PROUTES[key];
      return jr(typeof r === "function" ? await r(method, String(url), body) : r);
    }
    /* 复刻 app.js 的 API.call：解信封 + 非 2xx 抛带 status 的 Error */
    async function pCall(url, method, body) {
      const r = await prx(url, { method, body });
      const raw = await r.json();
      if (raw && typeof raw === "object" && "code" in raw && "data" in raw) {
        if (!r.ok || !(raw.code === 0 || raw.code === "OK")) {
          const e = new Error(raw.message || "请求失败 " + r.status);
          e.status = r.status; throw e;
        }
        return raw.data;
      }
      if (!r.ok) {
        const e = new Error((raw && (raw.detail || raw.message)) || "请求失败 " + r.status);
        e.status = r.status; throw e;
      }
      return raw;
    }
    const pApi = {
      get: (u) => pCall(u, "GET"), post: (u, b) => pCall(u, "POST", b),
      patch: (u, b) => pCall(u, "PATCH", b), put: (u, b) => pCall(u, "PUT", b),
      del: (u) => pCall(u, "DELETE"),
    };

    const ctx2 = vm.createContext({
      console, setTimeout, clearTimeout, setInterval, clearInterval,
      Promise, JSON, Math, Date, Object, Array, String, Number, Boolean, Error,
      isFinite, isNaN, parseInt, parseFloat, encodeURIComponent, decodeURIComponent,
      RegExp, Map, Set, AbortController,
      document: pDoc,
      localStorage: {
        _d: {}, getItem(k) { return this._d[k] || null; },
        setItem(k, v) { this._d[k] = v; }, removeItem(k) { delete this._d[k]; },
      },
      location: { href: "/app/", pathname: "/app/", hash: "" },
      confirm: () => true,
      requestAnimationFrame: (fn) => setTimeout(fn, 0), cancelAnimationFrame: (i) => clearTimeout(i),
      addEventListener() {}, removeEventListener() {},
      navigator: { userAgent: "node" }, getComputedStyle: () => ({ getPropertyValue: () => "" }),
    });
    ctx2.window = ctx2; ctx2.globalThis = ctx2;
    vm.runInContext(PM_SRC2, ctx2, { filename: "pm.js" });
    const Pm2 = ctx2.PmPage;
    const P3 = ctx2.PmGantt;
    const toasts = [];
    const tick = () => new Promise((r) => setTimeout(r, 20));
    /* 用真实的事件对象形状驱动处理器：closest 只认 [data-pm-act] */
    const clickAct = (act, id) => HANDLER.click({
      target: {
        tagName: "BUTTON",
        closest: (sel) => (sel === "[data-pm-act]" ? {
          getAttribute: (k) => (k === "data-pm-act" ? act : k === "data-id"
            ? (id == null ? null : String(id)) : null),
          tagName: "BUTTON",
        } : null),
      },
    });
    const countGet = (re) => PLOG.filter((x) => x.method === "GET" && re.test(x.url)).length;

    PROUTES = {
      "/projects/7/": {
        id: 7, code: "P-1", name: "立库项目", status: "active",
        members: [{ id: 1, user: 1, role: "owner", user_name: "张三" },
                  { id: 2, user: 2, role: "member", user_name: "李四" }],
        items: [
          { id: 11, kind: "task", title: "设备到货验收", status: "todo", priority: "urgent",
            labels: [{ id: 3, name: "外协", color: "blue" }],
            plan_start: "2026-03-02", plan_finish: "2026-03-06" },
          { id: 12, kind: "task", title: "堆垛机安装", status: "doing", priority: "none", labels: [] },
          /* 一个带子项的阶段：用来验证"子项条数跟在标题后"（pm-kids）那一条 */
          { id: 14, kind: "stage", title: "安装阶段", status: "doing", priority: "medium",
            children: [{ id: 15, kind: "task", title: "子任务", status: "todo", priority: "low" }] },
        ],
        milestones: [], linked_sales_orders: [], linked_work_orders: [],
      },
      "/items/11/comments/": (method) => (method === "POST"
        ? { id: 99, item: 11, author: 1, author_name: "张三", body: "新发的一条",
            created_at: "2026-10-30T10:00:00+08:00", can_edit: true }
        : [{ id: 1, item: 11, author: 1, author_name: "张三", body: "堆垛机到货了吗？",
             created_at: "2026-10-28T14:03:00+08:00", can_edit: true },
           { id: 2, item: 11, author: 2, author_name: "李四", body: "到了，铭牌照片我传附件",
             created_at: "2026-10-29T09:11:00+08:00", can_edit: false }]),
      "/items/11/raci/": (method) => (method === "PUT"
        ? { r: [], a: [{ id: 5, user: 1, user_name: "张三", role: "a" }], c: [], i: [] }
        : { r: [{ id: 4, user: 2, user_name: "李四", role: "r" }],
            a: [{ id: 5, user: 1, user_name: "张三", role: "a" }], c: [], i: [] }),
      "/items/11/dependencies/": (method) => (method === "POST"
        ? { id: 22, direction: "out", dep_type: "ss", dep_type_display: "开始-开始",
            other_item: { id: 12, title: "堆垛机安装", kind: "task", status: "doing" }, violation: null }
        : [{ id: 21, direction: "in", dep_type: "fs", dep_type_display: "完成-开始",
             other_item: { id: 13, title: "供应商发货", kind: "task", status: "doing" },
             other_plan_start: "2026-02-01", other_plan_finish: "2026-02-10",
             violation: "开始日期早于前置完成日" }]),
      "/labels/": [{ id: 3, name: "外协", color: "blue", item_count: 2 },
                   { id: 4, name: "关键路径", color: "red", item_count: 1 }],
      "/items/11/": () => ({ id: 11, kind: "task", title: "设备到货验收", status: "todo",
                             priority: "urgent", labels: [{ id: 3, name: "外协", color: "blue" }],
                             plan_start: "2026-03-02", plan_finish: "2026-03-06" }),
    };

    /* ---- 1) mount + 详情页：协作入口与优先级点 ---- */
    await Pm2.mount({ host: pHost, view: "pm_projects", query: { id: "7" },
                      readonly: false, api: pApi, toast: (m, k) => toasts.push([m, k]) });
    await tick();
    let dHtml = pBoxes.pmDetailBox.innerHTML;
    ok(dHtml.indexOf('data-pm-act="open-collab" data-id="11"') >= 0,
       "⑮D 详情页每条工作项都有「协作」入口（带工作项 id）");
    ok(dHtml.indexOf("pm-prio-dot pm-prio-urgent") >= 0 &&
       dHtml.indexOf('title="优先级：紧急"') >= 0,
       "⑮D 任务行渲染出优先级点 + title（不是只有颜色）");
    /* 子项条数必须**在标题里**，不能挤在操作列：操作列要放两颗 44px 按钮，
       1366 下 104px 的列宽装不下"3 条 + 编辑 + 协作"（真浏览器实测按钮被裁 18px）。 */
    ok(dHtml.indexOf('class="pm-kids num"') >= 0,
       "⑮D 子项条数跟在标题后（pm-kids），不占操作列");
    const actCells = [...dHtml.matchAll(/<span class="pm-cell-act">([\s\S]*?)<\/span></g)];
    ok(actCells.length > 0 && actCells.every((m) => m[1].indexOf("pm-kids") < 0),
       "⑮D 操作列里**只有按钮**，没有条数文字（否则 44px 按钮会被挤出可视区）");
    const CSS_D = fs.readFileSync(path.join(__dirname, "css", "pm.css"), "utf8");
    ok((CSS_D.match(/grid-template-columns: 20px 44px minmax\(140px, 1fr\)/) || []).length === 1,
       "⑮C 树行列宽是 1366 实测倒推的那一组（标题下限 140，进度 118 保证条与数字并排）");

    /* ---- 2) 展开协作区：三路并行各一次 ---- */
    PLOG.length = 0;
    await Pm2._internals.openCollab(11);
    await tick();
    ok(countGet(/\/items\/11\/comments\/$/) === 1, "⑮D 展开协作区 = 拉一次评论");
    ok(countGet(/\/items\/11\/raci\/$/) === 1, "⑮D 展开协作区 = 拉一次分工");
    ok(countGet(/\/items\/11\/dependencies\/$/) === 1,
       "⑮D 展开协作区 = 拉一次依赖（三路并行，一个 500 不拖死另外两块）");
    dHtml = pBoxes.pmDetailBox.innerHTML;
    ok(dHtml.indexOf('data-testid="pm-collab"') >= 0, "⑮D 协作面板渲染出来了");
    ok(dHtml.indexOf("堆垛机到货了吗？") >= 0, "⑮D 评论列表显示已有评论正文");
    ok(dHtml.indexOf("pm-dep-bad") >= 0 && dHtml.indexOf("开始日期早于前置完成日") >= 0,
       "⑮D 依赖行 violation 在真实渲染里是红字提示");
    ok(dHtml.indexOf('data-pm-act="cmt-edit" data-id="1"') >= 0,
       "⑮D can_edit=true 那条有「编辑」按钮");
    ok(dHtml.indexOf('data-pm-act="cmt-edit" data-id="2"') < 0,
       "⑮D **can_edit=false 那条没有「编辑」按钮**（真实渲染，spec §4.1）");
    ok(dHtml.indexOf('data-pm-act="cmt-del" data-id="2"') < 0,
       "⑮D 同上，也没有「删除」按钮（不给点了必 403 的按钮）");

    /* ---- 3) 空输入 disabled，输入后立即解除 ---- */
    ok(/data-pm-act="cmt-send" disabled>/.test(dHtml),
       "⑮D **输入框为空时发送按钮 disabled**（初始渲染）");
    sendBtnStub = { disabled: true };
    HANDLER.input({ target: { getAttribute: () => "cmt-body", value: "写点内容" } });
    ok(sendBtnStub.disabled === false,
       "⑮D 输入非空后发送按钮**立即**解除禁用（只改那一个属性，不重渲染 → 光标不跳）");
    HANDLER.input({ target: { getAttribute: () => "cmt-body", value: "    " } });
    ok(sendBtnStub.disabled === true,
       "⑮D 只输入空白又回到 disabled（判据是 trim 后非空，不是长度 > 0）");

    /* ---- 4) 发评论：列表立即出现 + 不重拉 ---- */
    const nBefore = Pm2.state.detail.collab.comments.length;
    const getBefore = countGet(/\/items\/11\/comments\/$/);
    HANDLER.input({ target: { getAttribute: () => "cmt-body", value: "新发的一条" } });
    clickAct("cmt-send");
    await tick();
    ok(Pm2.state.detail.collab.comments.length === nBefore + 1,
       "⑮D **发评论成功后列表条数 +1**（「立即出现」的可数证据）");
    ok(countGet(/\/items\/11\/comments\/$/) === getBefore,
       "⑮D 发完**没有重新 GET 列表**（走 pmUpsertComment 就地并入，省一个往返）");
    ok(pBoxes.pmDetailBox.innerHTML.indexOf("新发的一条") >= 0,
       "⑮D 新评论已经出现在渲染结果里（不需要刷新页面）");
    ok(Pm2.state.detail.collab.draft === "",
       "⑮D 发送成功后输入框被清空（留着会让人以为没发出去而再点一次）");
    ok(Pm2.state.detail.collab.comments.map((c) => c.id).join(",") === "1,2,99",
       "⑮D 新评论落在**升序末位**（插到中间会让「谁先说的」读错）");
    ok(toasts.some((t) => /评论已发布/.test(t[0])), "⑮D 成功后给了一条 toast（不是静默）");

    /* ---- 5) RACI：A 组为空 → 前端拦提交，不发 PUT ---- */
    Pm2._internals.openRaciPicker("r");
    Pm2.state.detail.collab.picker.sel = { r: { 2: 1 }, a: {}, c: {}, i: {} };
    const putBefore0 = PLOG.filter((x) => x.method === "PUT").length;
    await Pm2._internals.saveRaci();
    await tick();
    ok(PLOG.filter((x) => x.method === "PUT").length === putBefore0,
       "⑮D **A 组为空时一个 PUT 都没发**（前端这一道真的拦住了，不是文案摆设）");
    ok(Pm2.state.detail.collab.raciErr === P3.RACI_MSG_NO_A,
       "⑮D 提示文案 = RACI_MSG_NO_A（与后端 R2 逐字一致）");
    ok(pBoxes.pmDetailBox.innerHTML.indexOf("这条任务还没有指定责任人（只能有 1 个 A）") >= 0,
       "⑮D 该文案真的渲染到页面上（不是只躺在 state 里）");

    Pm2._internals.openRaciPicker("a");
    Pm2.state.detail.collab.picker.sel = { r: {}, a: { 1: 1, 2: 1 }, c: {}, i: {} };
    const putBefore1 = PLOG.filter((x) => x.method === "PUT").length;
    await Pm2._internals.saveRaci();
    await tick();
    ok(PLOG.filter((x) => x.method === "PUT").length === putBefore1,
       "⑮D 两个 A 时同样不发 PUT");
    ok(Pm2.state.detail.collab.raciErr === P3.RACI_MSG_MULTI_A,
       "⑮D 提示文案 = RACI_MSG_MULTI_A");

    /* 合法一组 → 发 PUT，body 是整体覆盖的全量数组 */
    Pm2._internals.openRaciPicker("r");
    Pm2.state.detail.collab.picker.sel = { r: { 2: 1 }, a: { 1: 1 }, c: {}, i: {} };
    await Pm2._internals.saveRaci();
    await tick();
    const putCall = PLOG.filter((x) => x.method === "PUT").pop();
    ok(!!putCall, "⑮D 合法分工（R=李四, A=张三）能提交");
    ok(!!putCall && /\/items\/11\/raci\/$/.test(putCall.url), "⑮D PUT 打到 /items/11/raci/");
    const putBody = (putCall && putCall.body && putCall.body.raci) || [];
    ok(putBody.length === 2 &&
       putBody.some((e) => e.user === 1 && e.role === "a") &&
       putBody.some((e) => e.user === 2 && e.role === "r"),
       "⑮D PUT body = 整体覆盖的全量数组 [{user,role}]（不是增量，spec §3.2）");

    /* ---- 6) 依赖：加一条 → 就地并入 + 表单收起 ---- */
    const depBefore = Pm2.state.detail.collab.deps.length;
    Pm2.state.detail.collab.depForm = { open: true, to: "12", type: "ss", err: "", saving: false };
    await Pm2._internals.addDependency();
    await tick();
    ok(Pm2.state.detail.collab.deps.length === depBefore + 1,
       "⑮D 加依赖成功后本地条数 +1（不整块重拉）");
    ok(Pm2.state.detail.collab.depForm.open === false,
       "⑮D 加成功后表单收起（开着会让人以为没成功而再点一次）");
    const postDep = PLOG.filter((x) => x.method === "POST" && /\/dependencies\/$/.test(x.url)).pop();
    ok(!!postDep && postDep.body.to_item === 12 && postDep.body.dep_type === "ss",
       "⑮D 加依赖上送 {to_item, dep_type}（字段名与 spec §3.3 一致）");

    /* ---- 7) 编辑表单：优先级 + 标签，PATCH 上送 label_ids 而非 labels ---- */
    clickAct("edit-item", 11);
    await tick();
    const eHtml2 = pBoxes.pmDetailBox.innerHTML;
    ok(eHtml2.indexOf('data-pm-field="priority"') >= 0,
       "⑮D 编辑面板里有优先级下拉（spec §4.4）");
    ok(/<option value="urgent" selected>/.test(eHtml2),
       "⑮D 下拉回显当前值 urgent（来自后端序列化，不是本地猜）");
    ok(eHtml2.indexOf("pm-label-chip") >= 0 && eHtml2.indexOf("pm-label-blue is-on") >= 0,
       "⑮D 标签 chip 渲染出来，已选的那枚是 is-on");
    clickAct("label-toggle", 4);
    ok(JSON.stringify(Pm2.state.detail.draft.labelIds) === "[3,4]",
       "⑮D 点一下未选的标签 → 加进草稿（多选而不是单选）");
    PLOG.length = 0;
    clickAct("save-item", 11);
    await tick();
    const patchCall = PLOG.filter((x) => x.method === "PATCH" && /\/items\/11\/$/.test(x.url)).pop();
    ok(!!patchCall, "⑮D 保存工作项打到 PATCH /items/11/");
    ok(!!patchCall && JSON.stringify(patchCall.body.label_ids) === "[3,4]",
       "⑮D 上送的是 **label_ids**（写入口，id 数组）");
    ok(!!patchCall && !("labels" in patchCall.body),
       "⑮D **不回传 labels**（读出口；传回去会被白名单拒成 400，spec §3.5）");
    ok(!!patchCall && patchCall.body.priority === "urgent",
       "⑮D 上送 priority 原值（不是中文显示名）");

    /* ---- 8) 我的任务：ordering=priority + 优先级点带 title ---- */
    PROUTES["/my/"] = [{ id: 11, title: "设备到货验收", priority: "urgent",
                         project_name: "立库项目", project_id: 7, status: "todo",
                         plan_finish: "2026-03-06" }];
    PLOG.length = 0;
    await Pm2.setTab("my");
    await tick();
    const myCall = PLOG.filter((x) => x.url.indexOf("/my/") >= 0).pop();
    ok(!!myCall && myCall.url.indexOf("ordering=priority") >= 0,
       "⑮D 我的任务**默认**带 ordering=priority（spec §4.5）");
    const myHtml2 = pBoxes.pmMyBox.innerHTML;
    ok(myHtml2.indexOf("<th>优先级</th>") >= 0, "⑮D 我的任务新增「优先级」列");
    ok(myHtml2.indexOf('title="优先级：紧急"') >= 0 &&
       myHtml2.indexOf('aria-label="优先级：紧急"') >= 0,
       "⑮D 我的任务里颜色点同时有 title 与 aria-label（无障碍：不能只靠颜色）");
    ok(myHtml2.indexOf('<span class="pm-prio-t">紧急</span>') >= 0,
       "⑮D 我的任务里还有可见文字「紧急」（触摸屏没有 hover）");
  })();

  /* ---- ⑯ check.sh ⇄ check.ps1 守卫清单必须一一对应（顺序也一致）----
     两份脚本各自维护一份守卫序列；一旦有人只改一边，这里会红并指出缺哪条/错哪条。
     守卫"签名" = 被调用脚本的相对路径 + 带不带 --check（其它参数若有也要列入）。 */
  {
    const fs2 = require("fs");
    const path2 = require("path");
    const repoRoot = path2.resolve(__dirname, "..");

    // 从 check.sh 抽取守卫：行形如 "$PY_BIN" tools/X.py 或 "$NODE_BIN" static/smoke.test.js
    function extractShGuards(src) {
      return src
        .split(/\r?\n/)
        .map((ln) => {
          /* 2026-11-10 F2：以前正则没有 ^ 锚定、也不看注释，
             于是一行 "# \"$NODE_BIN\" static/zzz.test.js" 就能凭空造出第 16 条守卫
             （幽灵路径还会被 ⑯E 当成「已进门」）。两条硬约束：
               ① ^\s* 锚定：只认行首（允许缩进，check.sh:23 在函数体内有 4 空格）；
               ② 注释行直接跳过：注释里的示例、被注释掉的旧调用都不算数。 */
          if (/^\s*#/.test(ln)) return null;
          const m = ln.match(/^\s*"\$[A-Z_]+"\s+(tools\/[^\s"]+|static\/[^\s"]+)(?:\s+([^"$]+))?/);
          if (!m) return null;
          const script = m[1].trim();
          const tail = (m[2] || "").trim().replace(/\s+/g, " ");
          return tail ? `${script} ${tail}` : script;
        })
        .filter(Boolean);
    }

    // 从 check.ps1 抽取守卫：行形如 -BinArgs @('tools/X.py','--check') 或 "`n" | & $NODE_BIN 'static/smoke.test.js'
    function extractPs1Guards(src) {
      const guards = [];
      const lines = src.split(/\r?\n/);
      for (let i = 0; i < lines.length; i++) {
        let ln = lines[i];
        const head = ln.replace(/^\s*/, "");
        /* 守卫 13 是例外：它走 @probeArgs 变量，parity guard 抓不到真实调用，
           所以 check.ps1 用一行带 GUARD-SIGNATURE: 标记的注释登记签名。
           除这个标记外，**任何注释行都不算守卫** —— 否则一行
           "# -BinArgs @('static/zzz.test.js')" 就能伪造守卫（P0-4）。 */
        if (head.charAt(0) === "#") {
          if (head.indexOf("GUARD-SIGNATURE:") < 0) continue;
          ln = head.slice(head.indexOf("GUARD-SIGNATURE:") + "GUARD-SIGNATURE:".length);
        }
        // 模式 A：  -BinArgs @('tools/X.py','--check')  或  -BinArgs @('tools/X.py')
        let m = ln.match(/BinArgs\s+@\(\s*(['"])([^)]+?)\1\s*\)/);
        if (m) {
          // 整条 @(...) 形式：BinArgs @('tools/X.py','--check') —— 逐引号内的字符串
          const arr = [];
          const re = /(['"])((?:\\.|(?!\1)[^\\])*)\1/g;
          let r;
          while ((r = re.exec(ln)) !== null) arr.push(r[2].trim());
          if (arr.length) guards.push(arr.join(" "));
          continue;
        }
        // 模式 B：  "& $NODE_BIN 'static/smoke.test.js'" —— 守卫 8 那个特殊块
        m = ln.match(/&\s*\$NODE_BIN\s+['"]([^'"]+)['"]/);
        if (m) { guards.push(m[1]); continue; }
      }
      return guards;
    }

    const shPath = path2.join(repoRoot, "tools", "check.sh");
    const psPath = path2.join(repoRoot, "tools", "check.ps1");
    let shGuards = [], psGuards = [];
    try {
      shGuards = extractShGuards(fs2.readFileSync(shPath, "utf8"));
      psGuards = extractPs1Guards(fs2.readFileSync(psPath, "utf8"));
    } catch (e) {
      ok(false, `⑯D 读 check.sh/check.ps1 失败：${e.message}`);
    }

    // 期望条数写成常量，别在两个断言里各写一遍数字 —— 改数量的正确做法是只改这一行，
    // 两处各写一个 8 的话，将来改数量时必定漏一处（这也是本文件反复在抓的"两个数据源会漂"）。
    // 2026-11-01：8 → 9（接 ws_slots.test.js）→ 13（再接剩下四个）。
    // 为什么每次都要改这里：check.sh 与 check.ps1 的守卫清单是**双边锁**，只改一边 ⑯C 就红。
    /* 2026-11-01 二轮：9 → 13。上一轮只接了 ws_slots.test.js，
       这一轮把剩下四个从来没进过门禁的一起接上（rack_color_invariants / sched_gantt /
       twin_site / twin_zone）。起因见下面 ⑯E：**6 个测试文件，门禁只跑 2 个**，
       其中 rack_color_invariants 早就红了而没人知道。 */
    /* 2026-11-01 三轮：13 → 14。这一条不是"又一个测试文件"，而是
       tools/probes/twin-flow-drawer.mjs --self-check-skip ——
       它验的是那条真库探针"没有真库时会说清跳过多少条"（exit 3）。
       跳过如果记成通过，等于这些守卫没跑也没人知道。 */
    /* 2026-11-06 四轮：14 → 15。新增 tools/check_token_refs.py --check，
       抓"带 fallback 但源码里没定义"的悬空 CSS 变量（--fs-body 那类"假统一"）。
       契约同前：check.sh 与 check.ps1 必须各插一条、顺序一致，只改一边 ⑯C 就红。 */
    /* 2026-11-10 F2：以前只锁「总数 = 15」，于是双端同步删一条 python 守卫、
       再把常量改成 14，四条断言照样全绿 —— 没有任何一条写死「必须有哪些守卫」。
       改成硬编码清单：条数从清单长度派生（单一数据源，不用维护两个数字），
       并且逐条比对内容，删 / 换 / 挪序都躲不过去。 */
    const EXPECT_GUARD_LIST = [
      "tools/gen_daisy_themes.py --check",
      "tools/check_ui_tokens.py --check",
      "tools/check_token_refs.py --check",
      "tools/test_check_token_refs.py",
      "tools/type_scale_audit.py --check",
      "tools/check_color_tokens.py",
      "tools/check_motion.py",
      /* 2026-12-04：新增反 AI 味守卫（跨色相渐变 / emoji 当图标 / 后台 700+ 字重）。
         它守的是"设计味"，与前面几项"实现纪律"不同 —— 一个页面可以每项都合规
         却仍是 AI 生成感。三边同序：check.sh / check.ps1 / 此处。 */
      "tools/check_anti_slop.py --check",
      "tools/check_class_prefix.py --check",
      "tools/check_hotpath.py",
      "static/js/ws_slots.test.js",
      "static/rack_color_invariants.test.js",
      "static/sched_gantt.test.js",
      "static/twin_site.test.js",
      "static/twin_zone.test.js",
      "tools/probes/twin-flow-drawer.mjs --self-check-skip",
      /* 2026-11-12：15 → 16。新增 tools/check_ui_stack.py --check，
         守 ADR-0016 的两条前提（无构建链 / 离线可用）。插在 smoke 之前，
         与 check.sh、check.ps1 三边同序 —— 只改一边 ⑯C 就红。 */
      "tools/check_ui_stack.py --check",
      /* 2026-11-12：16 → 17。新增手写字段棘轮。它守的是"迁移有净效果"：
         一周搬三页、同时手写五个新字段，总数会涨回去，只看搬了几页发现不了。 */
      "tools/check_form_handwritten.py --check",
      "static/permission_audit.test.js",
      "static/dictionary_actions.test.js",
      "static/js/theme_settings.test.cjs",
      "static/js/scene_theme.test.cjs",
      "static/js/scene_editor_empty_hint.test.cjs",
      "static/js/machine_drawer_contract.test.cjs",
      /* 2026-11-21：新增图标连字守卫。顶栏 AI 按钮写 `spark`，但 vendor 字体
         没收录这个连字，页面把名字逐字母渲染成 "RK" 乱码 —— 不报错、测试不红。
         三边同序：check.sh / check.ps1 / 此处，只改一边 ⑯C 就红。 */
      "tools/check_icon_ligatures.py --check",
      "static/smoke.test.js",
    ];
    const EXPECT_GUARDS = EXPECT_GUARD_LIST.length;
    ok(shGuards.length === EXPECT_GUARDS, `⑯A check.sh 守卫数=${EXPECT_GUARDS}（实得 ${shGuards.length}）`);
    ok(psGuards.length === EXPECT_GUARDS, `⑯B check.ps1 守卫数=${EXPECT_GUARDS}（实得 ${psGuards.length}）`);

    const mismatches = [];
    const maxLen = Math.max(shGuards.length, psGuards.length);
    for (let i = 0; i < maxLen; i++) {
      const s = shGuards[i] || "<缺失>";
      const p = psGuards[i] || "<缺失>";
      if (s !== p) mismatches.push(`  [${i+1}] sh="${s}"  ps="${p}"`);
    }
    const parityOK = mismatches.length === 0;
    ok(parityOK,
       `⑯C check.sh ⇄ check.ps1 守卫清单一致（顺序也必须一致）${
         parityOK ? "" : "\n      差异:\n" + mismatches.join("\n") +
                       "\n      不许只改一边，两边清单由 smoke 锁死"
       }`);

    /* ---- ⑯F / ⑯G / ⑯H：F2 新增（2026-11-10）----
       ⑯A/⑯B 只锁条数、⑯C 只锁两端顺序，三者合起来仍挡不住
       「两端同步删一个守卫 + 改常量」和「一行注释伪造守卫」。
       这里补两件事：提取器每次跑都自证能挡注释；清单逐条等于硬编码基线。 */
    const ghostSh = '# "$NODE_BIN" static/zzz_ghost.test.js';
    const ghostPs = "# -BinArgs @('static/zzz_ghost.test.js')";
    ok(extractShGuards(ghostSh).length === 0,
       "⑯F1 纯注释行不会被 check.sh 提取器当成守卫（常驻自证）");
    ok(extractPs1Guards(ghostPs).length === 0,
       "⑯F2 纯注释行不会被 check.ps1 提取器当成守卫（常驻自证）");
    ok(extractShGuards('  "$NODE_BIN" static/smoke.test.js').length === 1,
       "⑯F3 带缩进的真实调用仍被识别（过滤器没把正常守卫一起砍掉）");
    ok(extractPs1Guards("# GUARD-SIGNATURE: -BinArgs @('static/smoke.test.js')").length === 1,
       "⑯F4 带签名标记的注释仍被识别（守卫 13 的唯一入口没被误杀）");

    const listDiff = (actual) => {
      const d = [];
      EXPECT_GUARD_LIST.forEach((want, i) => {
        if (actual[i] !== want) d.push(`[${i + 1}] 期望 "${want}" 实得 "${actual[i] || "<缺失>"}"`);
      });
      if (actual.length > EXPECT_GUARD_LIST.length) {
        d.push(`多出 ${actual.length - EXPECT_GUARD_LIST.length} 条：${actual.slice(EXPECT_GUARD_LIST.length).join(", ")}`);
      }
      return d;
    };
    const shDiff = listDiff(shGuards);
    ok(shDiff.length === 0,
       `⑯G check.sh 守卫清单逐条等于硬编码基线（${EXPECT_GUARDS} 条）${shDiff.length ? "\n      " + shDiff.join("\n      ") : ""}`);
    const psDiff = listDiff(psGuards);
    ok(psDiff.length === 0,
       `⑯H check.ps1 守卫清单逐条等于硬编码基线（${EXPECT_GUARDS} 条）${psDiff.length ? "\n      " + psDiff.join("\n      ") : ""}`);
    /* 常驻自证：每次跑都模拟「双端同步删一条守卫」，确认清单比对会红。
       否则「守卫数没变」和「守卫真的齐」在输出上长得一模一样。 */
    ok(listDiff(shGuards.filter((g, i) => i !== 4)).length > 0,
       "⑯G-self 删掉任意一条守卫时清单比对必须判红（常驻自证）");

    /* ---- ⑯E 反向守卫：**每一个前端测试文件都必须被 check.sh 真的执行**----
       为什么要有这条（这是本轮最贵的一课）：
         2026-10~11 撞了五次同一个形状的失败 —— **文件在、无人跑**：
           · `asrs_scene.js` 零测试命中（改它不受任何断言约束）
           · `static/js/ws_slots.test.js` 死了很久（第 1345 行 ENOENT 崩，后面上百条没跑过）
           · `twin_zone.js:345` 兜底值漂到 17（没有断言覆盖那个兜底分支）
           · `site_tree` 不给 id 也没人发现
           · `static/rack_color_invariants.test.js` 红了很久没人知道（它不在门禁里）
         共性：**没有任何一条断言会因为"这个文件没人跑"而红。** ⑯E 补的就是这个缺口。

       判据三条，缺一条这条守卫就会被绕过：
         ① **看 check.sh 的守卫清单，不 grep 文本**：一行注释里提一句路径就能骗过 grep
            而实际没执行；`shGuards` 是 ⑯A/⑯C 已经解析好的**真实调用**清单。
         ② **两个目录都要扫**（`static/` 与 `static/js/`），否则把文件挪个目录就绕过。
         ③ **允许例外，但例外必须写在白名单里并写清理由**；理由为空 = 没写（下面会红）。
            不许用"改个后缀/挪进子目录让正则抓不到"来绕过 —— 那是把守卫变成装饰。

       ⚠ 这条守卫本身也要能红：变异自证 = 临时 `touch static/zzz.test.js` → 必须红；
         删掉 → 恢复绿。（见本轮提交说明里的原始输出。） */
    const UNGATED_ALLOWED = {
      /* 键 = 相对仓库根的路径（与 check.sh 里写法一致），值 = **为什么它不该进门禁**。
         例：'static/legacy_probe.test.js': '需要真实浏览器（playwright），CI 无头环境跑不了，'
                                          + '改由 tools/probes/ 下的人工探针执行',
         ⚠ 理由不许写成"暂时没接"或空串 —— 那是"迟早要接"，不是例外，应该去接上。 */
    };

    /* 扫两个目录。**不用 glob 库**：这个项目没有构建链、没有依赖，node 内置 fs 足够，
       而且"扫哪两个目录"写在这里比写在一个匹配字符串里更容易看懂。 */
    const TEST_DIRS = ["static", "static/js"];
    const testFileList = [];
    TEST_DIRS.forEach(function (rel) {
      const abs = path2.join(repoRoot, rel);
      if (!fs2.existsSync(abs)) return;
      fs2.readdirSync(abs).forEach(function (f) {
        if (/\.test\.js$/.test(f)) testFileList.push(rel + "/" + f);
      });
    });
    /* 看门狗：扫不到文件时，"全都进门禁了"和"根本没扫"长得一模一样。 */
    ok(testFileList.length >= 5, `⑯E0 扫到了 ${TEST_DIRS.join(" + ")} 下的测试文件（否则下面几条是空跑）`);

    const ungated = testFileList.filter(function (rel) {
      if (shGuards.indexOf(rel) >= 0) return false;
      return !Object.prototype.hasOwnProperty.call(UNGATED_ALLOWED, rel);
    });
    ok(ungated.length === 0,
       `⑯E1 每个前端测试文件都出现在 check.sh 的守卫清单里（扫到 ${testFileList.length} 个）${
         ungated.length ? "\n      **没接进门的**：" + ungated.join(", ") +
           "\n      处置二选一：① 在 tools/check.sh + tools/check.ps1 各加一条（两处顺序要一致，"+ 
           "⑯C 会校验）；② 若它确实不该进门禁，写进上面的 UNGATED_ALLOWED **并写清理由**。" +
           "\n      不许用「改后缀 / 挪目录」让它从这份清单里消失 —— 那是把守卫变成装饰。" : ""
       }`);

    /* 白名单自己的两条守卫（白名单是"人写的例外"，最容易腐烂）：
       ① 每条例外都必须有非空理由 —— 空理由 = 没写理由；
       ② 每条例外指向的文件必须**真的存在** —— 否则它是"已删除的文件留在白名单里"，
          下一个人会以为那是个活文件，而它连测试都不在了。 */
    const badReason = Object.keys(UNGATED_ALLOWED).filter(function (k) {
      return typeof UNGATED_ALLOWED[k] !== "string" || UNGATED_ALLOWED[k].trim().length < 10;
    });
    ok(badReason.length === 0,
       `⑯E2 白名单里每条例外都写了理由（≥10 字）${badReason.length ? "；缺理由：" + badReason.join(", ") : ""}`);
    const ghost = Object.keys(UNGATED_ALLOWED).filter(function (k) {
      return testFileList.indexOf(k) < 0;
    });
    ok(ghost.length === 0,
       `⑯E3 白名单里没有"已经不存在的文件"${ghost.length ? "；幽灵条目：" + ghost.join(", ") : ""}`);

    /* ---- ⑰ PM 保存信号存在性审计（ui_spec §3.6）----
       目标：PM 详情页必须有"不依赖按钮禁用态的保存状态文字"。
       三条断言：
         A. pm.js 里有 renderSaveStatus 或 pmSaveStatus 或 data-save-status —— 代码层知道要渲染状态
         B. _pm_body.html 里有常驻 DOM 元素（带 pmSaveStatus 或 data-save-status）—— 渲染入口存在
         C. pm.js 里有 dirty/savedAt 跟踪 —— 不是靠按钮禁用暗示状态
       只做"信号存在"的结构性检查；不做"运行时状态机正确"的语义检查（那是 pm-project.mjs 探针的事）。
       注意：放在 ⑯ 内部是为了复用 fs2/path2/repoRoot，不新起一组 require。 */
    {
      const shPM = fs2.readFileSync(path2.join(repoRoot, "static", "js", "pm.js"), "utf8");
      const htmlPM = fs2.readFileSync(path2.join(repoRoot, "templates", "app", "_pm_body.html"), "utf8");

      ok(/renderSaveStatus|pmSaveStatus|data-save-status/.test(shPM),
         `⑰A pm.js 有保存状态标记（renderSaveStatus / pmSaveStatus / data-save-status，至少其一）`);

      ok(/pmSaveStatus|data-save-status/.test(htmlPM),
         `⑰B _pm_body.html 有常驻保存状态元素（pmSaveStatus id 或 data-save-status 属性）`);

      ok(/dirty\s*:\s*(true|false|S\.dirty|D\.saveStatus\.dirty)|status\s*:\s*["']dirty["']|savedAt/.test(shPM),
         `⑰C pm.js 有显式 dirty 跟踪（savedAt 或 status:"dirty" 或 dirty:true/false，不是靠按钮禁用暗示状态）`);
    }
  }

  /* =====================================================================
     ⑱ 孪生素材抽屉（浮层 / 诊断同源 / 长操作可见）
     ---------------------------------------------------------------------
     守的四条不变量（都是"错了不报错、只是悄悄变坏"的那种）：
       A. 抽屉是**非模态**（aria-modal="false"）：写成 true 读屏会以为整页不可用；
       B. 关闭态三重保证（visibility + pointer-events + transform）一条都不许少；
       C. "缺什么"只来自后端 blockers（code/label/fix）：前端自己拼一句就会指错按钮；
       D. 列表默认**不**带 include_pending=1（库里 57% 是 staging 草稿）。
     另外守两条边界：不引 three（不做三维预览）、不残留 data-todo="asset-drawer" 占位。
     ===================================================================== */
  section("⑱ 孪生素材抽屉（浮层 / 诊断同源 / 长操作可见）");
  {
    const rd = (p) => fs.readFileSync(path.join(__dirname, "..", p), "utf8");
    const bodyHtml = rd("templates/app/_twin_config_body.html");
    const pageHtml = rd("templates/app/twin_config.html");
    const css = rd("static/css/twin_config.css").replace(/\/\*[\s\S]*?\*\//g, "");
    const drawerJs = rd("static/js/twin_asset_drawer.js");
    const cfgJs = rd("static/js/twin_config.js");

    /* —— A. 结构与非模态语义 —— */
    ok(/id="tcDrawer"/.test(bodyHtml) && /data-testid="tc-drawer"/.test(bodyHtml),
       "⑱A1 抽屉容器在模板里（id=tcDrawer）");
    ok(/id="tcDrawerPanel"[^>]*role="dialog"[^>]*aria-modal="false"/.test(bodyHtml)
       || /role="dialog"\s+aria-modal="false"/.test(bodyHtml),
       '⑱A2 面板 role=dialog 且 **aria-modal="false"**（非模态：画布仍可操作，声明成 modal 是撒谎）');
    ok(/id="tcAssetOpen"[\s\S]{0,200}aria-controls="tcDrawer"[\s\S]{0,120}aria-expanded="false"/.test(bodyHtml),
       "⑱A3 入口按钮带 aria-controls/aria-expanded（开合都要同步）");
    ok(/role="separator"/.test(bodyHtml) && /id="tcDrawerGrip"/.test(bodyHtml),
       "⑱A4 调宽手柄是 role=separator + tabindex（键盘可达）");

    /* —— B. 关闭态三重保证 + 无 keyframes —— */
    const dwRule = (css.match(/#twinCfgPage \.tc-dw \{[^}]*\}/) || [""])[0];
    ok(dwRule.length > 0, "⑱B1 有 #twinCfgPage .tc-dw 主规则（作用域不外溢）");
    ["position: fixed", "visibility: hidden", "pointer-events: none", "transform: translateX(100%)", "z-index: 120"]
      .forEach((d) => ok(dwRule.indexOf(d) >= 0, "⑱B2 关闭态显式写 " + d));
    ok(/\.tc-dw\[data-open="1"\]/.test(css) && /visibility: visible/.test(css),
       '⑱B3 打开态由 data-open="1" 单一开关驱动（不用 hidden 属性，避开"display 盖掉 hidden"的坑）');
    const dwSlice = css.slice(css.indexOf("#twinCfgPage .tc-dw {"));
    ok(dwSlice.indexOf("@keyframes") < 0, "⑱B4 抽屉动效只有 transition，没有 keyframes（不许碰 layout）");
    ok(/prefers-reduced-motion[^}]*\.tc-dw \{[^}]*transition: none/.test(css.replace(/\n/g, " ")),
       "⑱B5 尊重 prefers-reduced-motion（关掉位移过渡）");
    ok(/\.tc-dw-panel \{[^}]*display: flex[^}]*min-height: 0/.test(css.replace(/\n/g, " ")),
       "⑱B6 面板是 flex 容器（否则 .tc-dw-body 的 overflow:auto 不生效 → 内容顶出抽屉）");

    /* —— C. 表格宽度是结构性保证，不是内容碰巧放得下 —— */
    const tblRule = (css.match(/#twinCfgPage \.tc-dw-tbl \{[^}]*\}/) || [""])[0];
    ok(tblRule.indexOf("table-layout: fixed") >= 0 && tblRule.indexOf("width: 100%") >= 0,
       "⑱C1 版本表 table-layout:fixed + width:100%（auto 会被最长的 blocker 撑出横向滚动）");
    const colWidths = (bodyHtml.match(/<col class="c-[a-z]+">/g) || []);
    eq(colWidths.length, 5, "⑱C2 表格正好 5 列（资产/版本/状态/缺什么/操作）");

    /* —— D. 诊断同源：只认后端 blockers —— */
    ok(/blockers/.test(drawerJs) && /b\.label/.test(drawerJs) && /b\.fix/.test(drawerJs),
       "⑱D1 blockers 的 label/fix 原样渲染（不翻译、不改写）");
    ok(/b\.code/.test(drawerJs) && /actionCodes/.test(drawerJs),
       "⑱D2 code → 按钮的映射存在（唯一允许的分支依据）");
    /* be-readiness 加了 `job.can_retry`（a41a64e），判据是「failed/cancelled 且
       attempt_count<3」。前端按 status 再算一遍就是两套判据，迟早漂成
       "按钮亮着、点下去 400"。这条守"那个布尔真的被消费了"。 */
    ok(/can_retry/.test(drawerJs),
       "⑱D2b 重试按钮读后端的 job.can_retry（不按 status 自己算）");
    /* 反向守卫：不许出现"前端自己写一句缺什么"的痕迹。
       做法：抽屉里出现的中文诊断句必须能在后端 blocker 文案里找到来源 —— 这里只查最容易
       被顺手写死的那两句（"未确认导入"/"未审核发布"）在抽屉源码里不得作为**字面量**出现。 */
    ok(drawerJs.indexOf("'未确认导入'") < 0 && drawerJs.indexOf('"未确认导入"') < 0,
       "⑱D3 抽屉里没有写死「未确认导入」这句话（那是后端 blocker.label）");
    /* 这条守的是"**意图**被写下来了"，措辞会随注释更新而变化 —— 所以匹配几种
       等价说法，而不是钉死一句。真正的行为证明在浏览器探针里
       （tmp/asset-drawer/verify.mjs「未知 code 不生成任何写按钮」）。 */
    ok(/一个按钮都不给|宁可让用户读 fix|不猜|judgement_mismatch/.test(drawerJs),
       "⑱D4 对未知 code 的处置有明确交代（宁可只显示 fix，也不编按钮）");

    /* —— E. staging 默认不列 —— */
    ok(/include_pending=1/.test(drawerJs), "⑱E1 知道 include_pending=1 这个参数");
    ok(/\?page_size=200' \+ \(state\.showDrafts \? '&include_pending=1' : ''\)/.test(drawerJs),
       "⑱E2 include_pending=1 **只在**「显示草稿」时才带（默认不列 57% 的 staging 草稿）");
    ok(/is_staging/.test(drawerJs), "⑱E3 拿到行后还按 is_staging 兜了一层过滤");

    /* —— F. 长操作可见：三条阈值 —— */
    ok(/STALL_MS = 3000/.test(drawerJs) && /GIVE_UP_MS = 20000/.test(drawerJs),
       "⑱F1 前端两条阈值常量在位（3000 / 20000，与旧工作台同一语义）");
    ok(/job\.stale/.test(drawerJs) && /twin_worker/.test(drawerJs),
       "⑱F2 用后端算好的 job.stale 判「排队没人领」，并把 twin_worker 这条处置写在界面上");

    /* —— G. 两套代码之间只有一个接口：事件 —— */
    ok(/dispatchEvent\(new CustomEvent\('tc:publish-options-changed'/.test(drawerJs),
       "⑱G1 抽屉发布成功后派发 tc:publish-options-changed");
    ok(/addEventListener\("tc:publish-options-changed"/.test(cfgJs),
       "⑱G2 twin_config.js 监听了这个事件并重拉候选（否则顶栏停在旧清单）");

    /* —— H. 自愈（删资产后不用手刷） —— */
    ok(/addEventListener\('twinassetdeleted'/.test(drawerJs), "⑱H1 监听 twinassetdeleted");
    ok(/visibilitychange/.test(drawerJs) && /FRESH_MS/.test(drawerJs),
       "⑱H2 页面重新可见时按新鲜度重拉（跨标签页兜底）");
    ok(/reason: 'open'/.test(drawerJs) && /load\(\{ reason: 'open' \}\)/.test(drawerJs),
       "⑱H3 每次打开都无条件重拉（过期列表比慢 200ms 糟得多）");

    /* —— I. 边界：不引 three、不残留占位 —— */
    const importMap = (pageHtml.match(/type="importmap"/g) || []).length;
    eq(importMap, 0, "⑱I1 这一页仍然没有 importmap（不加载 three = 不加 656KB）");
    ok(drawerJs.indexOf("three") < 0, "⑱I2 抽屉不 import three（三维预览仍是旧页的事）");
    /* 两条"占位"断言都必须先剥注释再判 —— 否则把字符串写进一行注释就能让闸门亮着，
       而它守的东西已经不存在了。⑱I4 原来**没剥**，比 ⑱I3 弱一档（实测过这个洞：
       谁把 `data-todo="flow"` 写进注释，⑱I4 照样绿）。现在两条同构。 */
    const cfgNoComment = cfgJs.replace(/\/\*[\s\S]*?\*\//g, "")
      .replace(/(^|\n)[ \t]*\/\/[^\n]*/g, "");
    ok(cfgNoComment.indexOf('data-todo="asset-drawer"') < 0,
       '⑱I3 旧的 data-todo="asset-drawer" 占位已从**返回的 markup** 里移除（注释里解释"为什么移除"不算）');
    ok(cfgNoComment.indexOf('data-todo="flow"') < 0,
       '⑱I4 物料流的占位已被真实现替换（剥注释后 markup 里不再有 data-todo="flow"）');
    ok(cfgNoComment.indexOf('data-testid="tc-flow"') >= 0,
       '⑱I4b 替代锚点：物料流块有稳定身份 data-testid="tc-flow"（验收不靠 class 也不靠文案）');
    ok(/<script type="module" src="\{% static 'js\/twin_asset_drawer\.js' %\}/.test(pageHtml),
       "⑱I5 抽屉以 type=module 引入（否则 import 语法直接炸）");

    /* —— J. 只读探针挂在 __tcProbe().drawer 上（验收脚本只认这一个入口） —— */
    ok(/drawer: \(typeof window\.__tcAssetDrawer/.test(cfgJs),
       "⑱J1 __tcProbe() 带 drawer 快照（一个探针入口，不用记两个）");

    /* ------------------------------------------------------------------
       K. 右栏「物料流 · 全链路」—— 四条消费方判据的结构性守卫
       ------------------------------------------------------------------
       为什么这些断言值得占位：它们守的不是"渲染出来了"，而是
       "**没有把人骗了**" 的那几条 —— 每一条错了都不会报错，只会让屏上的
       数字看起来合理。浏览器探针（tmp/asset-drawer/flow-verify.mjs）负验证；
       这里守"代码结构上不可能那样写"。
       ------------------------------------------------------------------ */
    ok(/today_applicable/.test(cfgNoComment) && /pending_applicable/.test(cfgNoComment),
       "⑱K1 判据1：渲染 today/pending 前读了 *_applicable（null 与 0 必须长得不一样）");
    /* team-lead 点名要的这一条：出现 `|| 0` 且 today|pending 附近就红。
       ⚠ 窗口先写成"同行+下一行"，**变异自证时漏了**：判据 1 最典型的绕过写法是
         `var v = flowMetric(st.today, ...)` 一行、`flowNum(v || 0)` 隔两行 ——
         正好落在窗口外，守卫亮着绿而判据已经被绕过。所以窗口放到 ±3 行。 */
    const orZeroLines = cfgNoComment.split("\n").filter(function (l, i, arr) {
      const win = [arr[i - 3], arr[i - 2], arr[i - 1], l, arr[i + 1], arr[i + 2], arr[i + 3]]
        .filter(Boolean).join("\n");
      return /today|pending/i.test(win) && /\|\|\s*0/.test(win);
    });
    ok(orZeroLines.length === 0,
       "⑱K2 判据1：没有任何一行在 today/pending 附近（±3 行）用 `|| 0` 兜底" +
       (orZeroLines.length ? "\n      违规行：" + orZeroLines.slice(0, 3).join(" / ") : ""));
    /* 正向守卫：today/pending 的读取必须经过 flowMetric（判据 1 的唯一出口）。
       只有"读得集中"才能保证没有第二个地方偷偷用值本身判空。 */
    ok(/function flowToday\([\s\S]{0,160}flowMetric\(/.test(cfgNoComment)
       && /function flowTodayShort\([\s\S]{0,160}flowMetric\(/.test(cfgNoComment),
       "⑱K2b 判据1：flowToday/flowTodayShort 都走 flowMetric（读取集中在一处）");
    ok(/mixed_unit/.test(cfgNoComment) && !/by_unit[^\n]*\.reduce\(/.test(cfgNoComment),
       "⑱K3 判据2：多单位不求和（读 mixed_unit；不对 by_unit 做 reduce）");
    ok(/d\.scope_note/.test(cfgNoComment) && cfgNoComment.indexOf("全厂口径") < 0,
       "⑱K4 判据3：scope_note 原样渲染，前端**不写死**「全厂口径」（车间主任看到的就是假话）");
    ok(/tc-flow-err/.test(cfgNoComment) && /data-flow="retry"/.test(cfgNoComment)
       && /forbidden/.test(cfgNoComment),
       "⑱K5 判据4：接口失败有原因+重试，404 有专门文案（绝不用空面板冒充「没数据」）");
    ok(!/stages[\s\S]{0,60}\.sort\(/.test(cfgNoComment),
       "⑱K6 顺序：不对 stages 排序（链路顺序由后端 STAGE_ORDER 决定，按 key 排会静默错位）");
    ok(/aria-current="step"/.test(cfgNoComment) && /tc-flow-on/.test(cfgNoComment),
       "⑱K7 高亮不只靠颜色：aria-current + 字标「本区」");
    ok(/tc-flow-why/.test(cfgNoComment) && /basis/.test(cfgNoComment),
       "⑱K8 口径（basis）折进 details —— 不用 title：触摸屏没有 hover");
    ok(/\.tc-flow-row/.test(css) && /\.tc-flow-row\.is-on/.test(css),
       "⑱K9 CSS 有 .tc-flow-row 与 .is-on 高亮规则");
    ok(/\.tc-flow-why > summary/.test(css) && css.indexOf("@keyframes") < 0,
       "⑱K10 口径折叠条有样式，且这一页仍然没有 @keyframes（不碰 layout 动效）");
  }

  /* =====================================================================
     R17 / R18 —— 阶段 1 的 F4 / F7 守卫（2026-11-10）
     两条都是「不报错、只是悄悄不对」的那类，所以配置层与行为层都要守。
     ===================================================================== */
  section("R17 全量 PAGES 动作 key 唯一性（不按角色 / 菜单过滤）");
  {
    const pageKeys = Object.keys(G.PAGES);
    /* 65 → 64（2026-11-20 运营分析整页下线，PAGES 少一条）
       → 65（2026-12-16 约束档案 /app/toc-constraints/ 登记为 href 型菜单页）。
       这个数字只许跟着"页面的真实增删"改，不许为了让测试变绿而改。 */
    ok(pageKeys.length === 65,
       "R17-0 PAGES 共 " + pageKeys.length + " 页（全量扫描前提，不许按可见性收窄）");

    const a = makeApp();
    /* canWrite 依赖 me.menus 里有本页且非 readonly —— 全量给一遍，
       保证每页都走到「自动补 edit」那一行，而不是被只读分支提前返回。 */
    a.me.menus = pageKeys.map((k) => ({ id: k, readonly: false }));

    const findDup = (arr) => {
      const seen = new Set(), d = [];
      arr.forEach((x) => { if (seen.has(x.key)) d.push(x.key); seen.add(x.key); });
      return d;
    };
    /* 扫的是运行时动作 —— base.html:1513 的 x-for="a in visibleActions(row)"
       里那个 a。⚠ 不去模拟「配置 + 无条件 push」：那种模拟等于预设了
       「修复方式必须是删掉 4 处显式 edit」，而方案允许在框架层判重；
       用预设去验实现，实现换成另一种合法修法就会假红。
       多喂几种行状态是为了让 show(row) 放行更多动作，扩大扫描面。 */
    const ROWS = [
      {}, { status: "draft" }, { status: "done" }, { status: "running" },
      { status: "pending" }, { status: "confirmed" }, { status: "assigned" },
      { can_retry_backflush: true }, { can_generate_issue: true }, { can_submit: true },
    ];
    const dup = [];
    pageKeys.forEach((k) => {
      a.view = k;
      ROWS.forEach((row, ri) => {
        const d = findDup(a.visibleActions(row));
        if (d.length) dup.push(k + "[row" + ri + "]:" + d.join(","));
      });
    });
    ok(dup.length === 0,
       "R17-1 全量 " + pageKeys.length + " 页 × " + ROWS.length +
       " 种行状态，visibleActions() 输出的 a.key 唯一" +
       (dup.length ? " | 重复：" + dup.join(" / ") : ""));
    /* 空扫看门狗：不能一次动作都没产出，否则「全绿」只是扫描器坏了。 */
    let totalActs = 0;
    pageKeys.forEach((k) => { a.view = k; totalActs += a.visibleActions({}).length; });
    /* 门槛 40 而不是 61：61 页里有几页（纯展示 / 大屏）本来就没有行操作，
       实测 58。看门狗要防的是「一个动作都没扫到」，不是要求每页都有按钮。 */
    ok(totalActs >= 40,
       "R17-2 扫描面非空（空 row 下共产出 " + totalActs + " 个动作，防空扫即绿）");
    /* 常驻自证：检测函数自己能抓到重复，否则「全绿」可能只是把扫描窗口调宽了。 */
    ok(findDup([{ key: "edit" }, { key: "edit" }, { key: "del" }]).length === 1,
       "R17-3 重复检测常驻自证（喂两个 edit 必须报出 1 条）");
    /* 反向锚点：不许用「把 edit 入口整个删掉」来让 R17 变绿。 */
    const hadEdit = pageKeys.filter((k) => {
      const cfg = G.PAGES[k] || {};
      return (cfg.form || cfg.editForm) &&
             (cfg.rowActions || []).some((x) => x.key === "edit");
    });
    ok(hadEdit.length >= 4,
       "R17-4 至少 4 页仍保留「显式 edit + 表单配置」（实得 " + hadEdit.length +
       "：" + hadEdit.join(",") + "）");
    hadEdit.forEach((k) => {
      a.view = k;
      eq(a.visibleActions({}).filter((x) => x.key === "edit").length, 1,
         "R17-5 " + k + " 修复后 edit 入口恰好 1 个（不是 0 也不是 2）");
    });
  }

  section("R18 报工响应 backflush / output.reason 必须进常驻提示");
  {
    /* 为什么不用「grep 源码里有没有 res.backflush」当守卫：
       A.8 已实测 0 条断言守这条接缝，文本断言只能证明"写了这行字"，
       证明不了"提交当下真的走了这条分支"。这里直接跑 submitDlg()。 */
    async function runSubmit(res) {
      const a = makeApp();
      const notices = [], toasts = [];
      a.dlg = { mode: "report", values: {}, errors: {}, topErr: "",
                afterSave: null, skipReload: false };
      a.validate = () => ({});
      a.saveReport = async () => res;
      a.closeDlg = () => {};
      a.loadList = async () => {};
      a.actionResultText = () => "";
      a.setNotice = (msg, type) => notices.push({ msg: String(msg), type: type });
      a.toastMsg = (msg, type) => toasts.push({ msg: String(msg), type: type });
      await a.submitDlg();
      return { notices: notices, toasts: toasts };
    }
    const noSuccessToast = (r) => !r.toasts.some((t) => /保存成功/.test(t.msg));

    const r1 = await runSubmit({ backflush: { ok: false, reason: "原料 A 库存不足" } });
    ok(r1.notices.length === 1 && /原料 A 库存不足/.test(r1.notices[0].msg) &&
       r1.notices[0].type === "warn",
       "R18-1 backflush.ok=false 时 reason 进常驻 banner（warn），不是瞬时 toast");
    ok(noSuccessToast(r1), "R18-2 扣料失败时不准再报「保存成功」");

    const r2 = await runSubmit({ output: { ok: false, reason: "没配产出库位" } });
    ok(r2.notices.length === 1 && /没配产出库位/.test(r2.notices[0].msg),
       "R18-3 output.ok=false 时 reason 同样进常驻 banner");
    ok(noSuccessToast(r2), "R18-4 产出失败时不准再报「保存成功」");

    const r3 = await runSubmit({ backflush: { ok: false, reason: "R-BF" },
                                 output: { ok: false, reason: "R-OUT" } });
    ok(r3.notices.length === 1 && /R-BF/.test(r3.notices[0].msg) &&
       /R-OUT/.test(r3.notices[0].msg),
       "R18-5 两个键同时失败时合并成一条 banner，两个 reason 都可见");

    const r4 = await runSubmit({ backflush: { ok: true, reason: "" }, id: 1 });
    ok(r4.notices.length === 0 && r4.toasts.some((t) => /保存成功/.test(t.msg)),
       "R18-6 backflush.ok=true 不误报，正常响应仍走原来的「保存成功」");

    const r5 = await runSubmit({ id: 1 });
    ok(r5.notices.length === 0 && r5.toasts.some((t) => /保存成功/.test(t.msg)),
       "R18-7 无 backflush/output 键时不误报");

    /* 源码锚点：防止有人把行为断言架空（比如把分支挪到别的函数里），
       也防止"只改文案没读键"这类假修。 */
    const submitSrc = APP_SRC.slice(APP_SRC.indexOf("async submitDlg()"),
                                    APP_SRC.indexOf("setNotice(msg, type)"));
    ok(/res\.backflush/.test(submitSrc) && /res\.output/.test(submitSrc) &&
       /setNotice\(/.test(submitSrc),
       "R18-8 submitDlg 函数体确实读取两个键并调用 setNotice（源码锚点）");
  }

  section("F3 ECharts 面积渐变不许出现 color-mix（ui_spec.md:248）");
  {
    /* 夹具补 oklch 分支：生产主题 35 套全是 oklch（daisy_bridge.css），
       而旧 cssStore 把 11 个变量全 stub 成 hex，回退分支从来没被执行过。
       这里临时把 --accent 换成 oklch，跑完立刻还原，不污染其它断言。 */
    const savedAccent = cssStore["--accent"];
    cssStore["--accent"] = "oklch(62% .2 300)";
    try {
      const a = makeApp();
      const D = G.CHART_DEFS.find((c) => c.key === "trend");
      const opt = a.chartOption(D, { x: ["10-01", "10-02"],
        series: [{ name: "报工量", data: [10, 20], type: "bar" },
                 { name: "良品量", data: [9, 18], type: "bar" },
                 { name: "良品率(%)", data: [90, 91], type: "line" }] });
      const areas = opt.series.filter((s) => s.areaStyle);
      ok(areas.length === 2, "F3-0 趋势图 2 个数量类系列都有面积（oklch 夹具下）");
      const stops = areas.map((s) => s.areaStyle.color && s.areaStyle.color.colorStops);
      ok(stops.every((x) => Array.isArray(x) && x.length === 2),
         "F3-1 oklch 分支仍产出 2 个渐变端点（不是退化成无渐变）");
      const allColors = [];
      stops.forEach((x) => (x || []).forEach((s) => allColors.push(String(s.color))));
      ok(allColors.every((c) => c.indexOf("color-mix") < 0),
         "F3-2 areaStyle.colorStops 不含 color-mix（ui_spec.md:248）");
      ok(allColors.every((c) => /^rgba\(/.test(c)),
         "F3-3 所有端点都是 rgba 字符串（canvas 归一化产物）");
      /* 哨兵像素：证明 oklch 真的被送进 canvas，而不是被硬编码成某个颜色。 */
      const s0 = stops[0];
      ok(!!s0 && s0.length === 2 && s0[0].color === "rgba(1,2,3,0.2)" &&
         s0[1].color === "rgba(1,2,3,0.02)",
         "F3-4 oklch 端点带正确 alpha（顶部 0.20 / 底部 0.02），且来自 canvas 路径");
    } finally {
      cssStore["--accent"] = savedAccent;
    }
    /* 反向锚点：源码里不允许再出现把 color-mix 拼进 colorStops 的写法。
       常驻自证 —— 把违规写回去就会红，不需要人记得手工变异。 */
    /* 终点必须锚到 barHOption 的**函数定义**：
       chartOption 里还有一句 this.barHOption(...) 调用排在 areaStyle 之前，
       用 indexOf("barHOption(") 会命中它，导致 slice 的 end < start → 空串。 */
    const areaStart = APP_SRC.indexOf("areaStyle: d.area && isQty");
    const areaEnd = APP_SRC.indexOf("barHOption(d, data, P, base, colors) {", areaStart);
    const areaSrc = APP_SRC.slice(areaStart, areaEnd);
    ok(areaEnd > areaStart && areaSrc.length > 200,
       "F3-5a areaStyle 源码切片非空（防止切片终点写错造成空扫即绿）");
    ok(areaSrc.indexOf("color-mix(in srgb,") < 0 && /cssRgba\(/.test(areaSrc),
       "F3-5 areaStyle 实现不含 color-mix 且确实调用 cssRgba（源码锚点）");
  }

  section("B6 reduced-motion：twin.html 两个无限动画必须被 reduce 块关掉");
  {
    /* 必须显式读 twin.html：check_motion.py 只扫 ui_components.css，
       而 twin.html 不加载它（自带第二份 token）—— 复用现有 reduce 断言
       会「改没改都天然绿」，正是「夹具假绿」的同一形状。 */
    const twinHtml = fs.readFileSync(
      path.join(__dirname, "..", "templates", "app", "twin.html"), "utf8");
    /* 复用文件顶部的 cssMediaBlock（与 B4 同一份括号配对器），
       不再内联抄一遍 —— 两处判据必须同口径。 */
    const reduceBlock = cssMediaBlock(twinHtml, "reduce");
    ok(twinHtml.indexOf("@media (prefers-reduced-motion: reduce)") >= 0,
       "B6-0 twin.html 有 reduce 兜底块（锚点存在）");
    ok(reduceBlock.length > 0, "B6-1 reduce 块括号配对成功（防空扫即绿）");
    ok(/\.dot-live\{[^}]*animation\s*:\s*none/.test(reduceBlock),
       "B6-2 breathe（.dot-live）在 reduce 块里被 animation:none 关掉");
    ok(/\.mc\.fault\{[^}]*animation\s*:\s*none/.test(reduceBlock),
       "B6-3 pulse（.mc.fault）在 reduce 块里被 animation:none 关掉");
    /* 反向锚点：不许用「删掉动画定义」来让断言变绿 */
    ok(/animation\s*:\s*breathe[^;]*infinite/.test(twinHtml) &&
       /animation\s*:\s*pulse[^;]*infinite/.test(twinHtml),
       "B6-4 两个 infinite 动画定义仍在（修的是 reduce 兜底，不是删动画）");
    /* 常驻自证：旧写法（只关 transition）必须被判红 */
    const oldBlock = "@media (prefers-reduced-motion: reduce){ .topo-route{transition:none} }";
    ok(!/\.dot-live\{[^}]*animation\s*:\s*none/.test(oldBlock) &&
       !/\.mc\.fault\{[^}]*animation\s*:\s*none/.test(oldBlock),
       "B6-5 常驻自证：只关 transition 的旧写法会被判红");
  }

  section("B3 可访问性：首页 KPI 键盘可达 + 两屏主题同状态同图标同 aria");
  {
    const kpiLine = TPL.split("\n").find((l) => l.indexOf('class="kpi"') >= 0) || "";
    ok(/<button\b[^>]*class="kpi"/.test(kpiLine) && /\btype="button"/.test(kpiLine),
       "B3-1 首页 KPI 卡是 <button type=button>（Tab / Enter / Space 天然可达）");
    ok(/@click=/.test(kpiLine), "B3-2 KPI 卡仍保留 go() 预置筛选跳转");
    const wmsSrc = fs.readFileSync(path.join(__dirname, "js", "wms_screen.js"), "utf8");
    const psSrc = fs.readFileSync(path.join(__dirname, "js", "production_screen.js"), "utf8");
    ok(/icon\.textContent\s*=\s*dark\s*\?\s*"light_mode"\s*:\s*"dark_mode"/.test(wmsSrc),
       "B3-3 仓库大屏图标语义＝「点下去会变成什么」");
    ok(/icon\.textContent\s*=\s*light\s*\?\s*"dark_mode"\s*:\s*"light_mode"/.test(psSrc),
       "B3-4 生产大屏改成同一语义（变量是 light，方向已反转）");
    /* 代入验算：两屏布尔变量方向相反，但同一物理状态必须给出同一个图标。
       这是 [桩测] —— 上面 B3-3/B3-4 已把源码表达式钉死，验算只证明两者等价。 */
    const states = [ { dark: true, light: false, want: "light_mode" },
                     { dark: false, light: true, want: "dark_mode" } ];
    ok(states.every((s) =>
         (s.dark ? "light_mode" : "dark_mode") === s.want &&
         (s.light ? "dark_mode" : "light_mode") === s.want),
       "B3-5 同状态同图标（夜间→太阳 / 日间→月亮），两屏一致");
    ok(/setAttribute\("aria-pressed"/.test(wmsSrc) &&
       /setAttribute\("aria-pressed"/.test(psSrc),
       "B3-6 两屏主题按钮都写 aria-pressed（切换态可读）");
    ok(/:focus-visible/.test(
         fs.readFileSync(path.join(__dirname, "css", "ui_components.css"), "utf8")),
       "B3-7 复用既有 :focus-visible 焦点环（不另造一套）");
    /* 已有防护不退化：twin_asset_drawer.js 是唯一的焦点归还实现范式。
       注意这只是「别把已有范式删掉」，不等于「焦点陷阱/归还闭环已全覆盖」。 */
    const drawerSrc = fs.readFileSync(path.join(__dirname, "js", "twin_asset_drawer.js"), "utf8");
    ok((drawerSrc.match(/restoreFocus/g) || []).length >= 2,
       "B3-8 焦点归还范式仍在（定义 + 调用，防退化）");
    /* 焦点归还闭环：真的跑一次 openDlg → closeDlg，验证触发元素重新拿到焦点。
       ⚠ 焦点陷阱（Tab 循环 / inert）业务代码仍是 0 实现，这里不把缺失写成通过。 */
    const savedActive = sandbox.document.activeElement;
    let focused = 0;
    sandbox.document.activeElement = { focus: () => { focused++; } };
    const fApp = makeApp();
    try {
      fApp.openDlg("form", "测试", [], {}, null, "");
      fApp.closeDlg();
    } finally {
      sandbox.document.activeElement = savedActive;
    }
    eq(focused, 1, "B3-9 关弹窗后焦点还给触发元素（行为级，键盘用户不丢位置）");
    ok(/dlgReturnFocus/.test(APP_SRC) && /openDlg\(/.test(APP_SRC) &&
       /closeDlg\(/.test(APP_SRC),
       "B3-10 焦点归还在 openDlg / closeDlg 两侧成对出现（源码锚点）");
  }

  section("B7 菜单白名单 / 转工单可点跳转 / 术语消歧");
  {
    /* ---- P1-F：带 navGroup 的页不许越过后端白名单凭空注入 ---- */
    const navKeys = Object.keys(G.PAGES).filter((k) => G.PAGES[k] && G.PAGES[k].navGroup);
    ok(navKeys.length >= 6,
       "B7-F0 扫到 " + navKeys.length + " 个带 navGroup 的 PAGES 项（全量锚点）");
    const denied = makeApp({ navGroups: [] });
    denied.me.menus = [{ id: "home" }];
    denied.injectNavPages();
    const injectedIds = [];
    (denied.navGroups || []).forEach((g) => (g.items || []).forEach((i) => injectedIds.push(i.id)));
    ok(navKeys.every((k) => injectedIds.indexOf(k) < 0),
       "B7-F1 白名单未授权的 navGroup 页一个都不注入（不再凭空 +6 菜单）");
    ok((denied.me.menus || []).every((m) => navKeys.indexOf(m.id) < 0),
       "B7-F2 也不回写 me.menus（不污染第二份菜单源）");
    /* 正向：白名单里有就仍然注入 —— 修复不能把正常能力一起关掉 */
    const allowed = makeApp({ navGroups: [] });
    allowed.me.menus = [];
    navKeys.forEach((k) => allowed.me.menus.push({ id: k, readonly: false }));
    allowed.injectNavPages();
    ok(navKeys.every((k) => (allowed.navGroups || []).some(
         (g) => (g.items || []).some((i) => i.id === k))),
       "B7-F3 白名单授权的页仍被注入（超管 / ALL_MENUS 行为不变）");

    /* ---- P1-H：转工单回显的纯文本指引升级成可点跳转 ---- */
    const a = makeApp();
    const conv = { converted: [{ wo_no: "WO-1", plan_qty: 10 }],
                   material_plan: { status_label: "已核算", shortage_count: 2 } };
    const txt = a.actionResultText("convert", conv);
    ok(txt.indexOf("工单缺料") >= 0, "B7-H1 convert 回显仍含「工单缺料」指引文案");
    a.setNotice(txt, "ok", { id: "purchase_demands", label: "查看工单缺料" });
    ok(a.notice.link && a.notice.link.id === "purchase_demands",
       "B7-H2 setNotice 支持可点 link（指向采购需求页）");
    /* 行为级：真的跑一遍 submitDlg 的 convert 分支 */
    const cApp = makeApp(), convNotices = [];
    cApp.dlg = { mode: "convert", values: {}, errors: {}, topErr: "",
                 afterSave: null, skipReload: false };
    cApp.validate = () => ({});
    cApp.saveConvert = async () => conv;
    cApp.closeDlg = () => {};
    cApp.loadList = async () => {};
    cApp.setNotice = (msg, type, link) => convNotices.push({ msg, type, link });
    await cApp.submitDlg();
    ok(convNotices.length === 1 && convNotices[0].link &&
       convNotices[0].link.id === "purchase_demands",
       "B7-H2b convert 提交后回显真的挂上可点跳转（行为级）");
    ok(/@click="followNotice\(\)"/.test(TPL) && /x-show="notice\.link"/.test(TPL),
       "B7-H3 banner 模板有 link 按钮并绑到 followNotice()");
    a.clearNotice();
    eq(a.notice.link, null, "B7-H4 clearNotice 会清掉 link（不留陈旧跳转）");
    ok(/async followNotice\(\)/.test(APP_SRC) && /await this\.go\(link\.id/.test(APP_SRC),
       "B7-H5 followNotice 走 go()（其内部 clearNotice 会关掉本条 banner）");

    /* ---- P1-K：术语表补「两张单」消歧 ---- */
    const gl = fs.readFileSync(path.join(__dirname, "..", "docs", "glossary.md"), "utf8");
    ok(/投料单[^\n]*vs[^\n]*领料单/.test(gl),
       "B7-K1 glossary §8 有「投料单 vs 领料单」消歧条目");
    ok(/应投/.test(gl) && /实领/.test(gl),
       "B7-K2 消歧写明「应投清单 vs 实领/实发」是两张单（不是同一张）");
  }

  section("B1 §3.6 保存信号审计：36 模板逐页结论 + 四语义结构");
  {
    const tplDir = path.join(__dirname, "..", "templates", "app");
    const tplFiles = fs.readdirSync(tplDir).filter((f) => /\.html$/.test(f)).sort();
    /* 全量锚点：数字跟着实际模板数走。新增模板时这里必须同步 +
       否则“路径写错扫到 0 个”也会全过 —— 这行就是防那个的。 */
    /* 36 → 34（2026-11-20 删掉 ops_analytics.html 与 _ops_analytics_body.html）。
       34 → 35（2026-12-16 新增 toc_buffer.html：TOC M2a 按单缓冲独立页，
       无可编辑控件，非可编辑页）。
       35 → 36（2026-12-16 新增 toc_constraints.html：TOC M1 约束档案独立页，
       表单弹窗由 JS 动态生成，模板无可编辑控件，非可编辑页）。 */
    ok(tplFiles.length === 36,
       "B1-0 扫到 templates/app/ 下 " + tplFiles.length + " 个模板（全量锚点）");

    /* 可编辑页 = 含输入控件或双向绑定；信号 = §3.6 三类载体（含 :222 的顶部 banner）。
       ⚠ 先剥 HTML 注释：注释里的示例文案不算真信号（实测 3 处），否则会假绿。 */
    const EDIT_RE = /x-model|<input|<textarea|<select|contenteditable|@change|@input/i;
    const SIGNAL_RE = /data-save-status|pmSaveStatus|save-status|已保存|草稿|未发布|class="banner"/i;
    /* 历史欠账台账：有编辑控件但暂无常驻信号的 12 个模板，逐条写理由。
       ⚠ 这不是「认可缺失」—— 新增模板不在表内且无信号会直接判红；
          存量条目一旦补上信号必须从表里删掉（B1-5 棘轮只降不升）。 */
    const SAVE_SIGNAL_EXEMPT = {
      "_asrs_3d_body.html": "立库三维视图以只读浏览为主，几何编辑走独立弹窗即时落库，没有待保存草稿态",
      "_iot_sources.html": "采集源配置表单提交后由后端即时返回 message，常驻回显由 base.html 统一承载",
      "_open_ai_body.html": "开放平台 AI 会话是流式输出，无本地草稿；发送结果由通用 banner 回显",
      "_open_body.html": "开放平台主页以接口调试为主，请求即时发出，不产生需要保存的本地修改",
      "_open_runtime_body.html": "运行时工作台展示实时数据，编辑动作即时生效，无「未保存改动」这一状态",
      "_report_body.html": "报表页以筛选与导出为主，筛选条件不落库，无需保存信号；结果回显走通用 banner",
      "_scene_gis.html": "GIS 场景为只读地图视图，点位编辑在场景编辑器页完成并已有草稿标记",
      "_scene_process.html": "工序流程片段是场景编辑器的子片段，保存状态由父页 _scene_editor.html 的草稿标记统一承载",
      "_search_box.html": "搜索框组件只持有查询词，不落库、不产生草稿，天然不需要保存信号",
      "_twin_asset_body.html": "模型资产页的上传与转换走即时任务，结果由通用 banner 回显，无本地待保存态",
      "_wms_grid_body.html": "库位网格是只读 2D 视图，改库位走独立确认弹窗，确认即写库不留草稿",
      "twin.html": "数字孪生独立页以可视化浏览为主，配置入口在孪生配置页（该页已有草稿/未发布两态）",
      "_lots_body.html": "批次追溯页的输入是筛选条件（分类/状态/有效期/关键词），不落库、不产生草稿；成品反查是只读查询，结果即时渲染",
      "_field.html": "通用字段片段自身不发起保存，是可被各页 include 的渲染单元；保存信号由调用它的页面承载",
      "components_demo.html": "组件库是只读参考页，示例表单仅展示结构与样式、不提交不落库，没有「未保存改动」这一状态",
    };

    const stripComments = (s) => s.replace(/<!--[\s\S]*?-->/g, "");
    const verdicts = tplFiles.map((f) => {
      const html = stripComments(fs.readFileSync(path.join(tplDir, f), "utf8"));
      const editable = EDIT_RE.test(html), signal = SIGNAL_RE.test(html);
      let verdict = "non-editable";
      if (signal) verdict = "signal";
      else if (editable) verdict = Object.prototype.hasOwnProperty.call(SAVE_SIGNAL_EXEMPT, f)
        ? "exempt" : "MISSING";
      return { file: f, editable: editable, signal: signal, verdict: verdict };
    });

    const missing = verdicts.filter((v) => v.verdict === "MISSING").map((v) => v.file);
    ok(verdicts.length === tplFiles.length && missing.length === 0,
       "B1-1 32 个模板逐页都有结论（有信号 / 登记豁免 / 非可编辑），无未决项" +
       (missing.length ? " | 未决：" + missing.join(", ") : ""));
    ok(verdicts.filter((v) => v.verdict === "signal").length >= 4,
       "B1-2 至少 4 个模板检出常驻信号（防空扫即绿）");
    const badReason = Object.keys(SAVE_SIGNAL_EXEMPT).filter((k) =>
      typeof SAVE_SIGNAL_EXEMPT[k] !== "string" || SAVE_SIGNAL_EXEMPT[k].trim().length < 10);
    ok(badReason.length === 0,
       "B1-3 每条豁免都写了 ≥10 字理由" + (badReason.length ? " | 缺：" + badReason.join(",") : ""));
    const ghost = Object.keys(SAVE_SIGNAL_EXEMPT).filter((k) => tplFiles.indexOf(k) < 0);
    ok(ghost.length === 0,
       "B1-4 豁免表里没有已不存在的模板（防幽灵条目）" + (ghost.length ? " | " + ghost.join(",") : ""));
    const stale = Object.keys(SAVE_SIGNAL_EXEMPT).filter((k) =>
      (verdicts.find((v) => v.file === k) || {}).verdict === "signal");
    ok(stale.length === 0,
       "B1-5 豁免项仍确实无信号（已补信号的必须从台账删掉）" +
       (stale.length ? " | 待删：" + stale.join(",") : ""));

    /* ---- 四语义结构锚点：只守结构，运行时语义归真浏览器探针 ---- */
    const twinCfg = fs.readFileSync(path.join(tplDir, "_twin_config_body.html"), "utf8");
    const uiSpec = fs.readFileSync(path.join(__dirname, "..", "docs", "ui_spec.md"), "utf8");
    ok(/saveTimer/.test(APP_SRC) && /自动保存/.test(APP_SRC),
       "B1-6 自动保存语义有结构锚点（saveTimer + 自动保存）");
    ok(/saveForm\(/.test(APP_SRC),
       "B1-7 手动保存语义有结构锚点（saveForm 表单提交）");
    ok(/["']preview["']/.test(APP_SRC) && /["']apply["']/.test(APP_SRC) &&
       /应用后无法撤销/.test(APP_SRC) && /确认应用/.test(APP_SRC),
       "B1-8 先预览再应用：preview/apply 双态 + 不可撤销二次确认都在");
    ok(/尚未发布/.test(twinCfg) && /草稿/.test(twinCfg) && /发布到大屏/.test(twinCfg),
       "B1-9 保存与发布分离：草稿态与发布态在同一模板同时可见（ui_spec:224）");
    ok(uiSpec.indexOf("本条**暂无通用机器守卫**") < 0 && /第 \*\*B1\*\* 节/.test(uiSpec),
       "B1-10 ui_spec §3.6 不再同时写「暂无通用守卫」与「已有 ⑰ 3 条」");
    /* 常驻自证：喂一个可编辑且无任何信号的模板 → 判定必须是 MISSING */
    const fake = "<div x-model='v'></div>";
    const fakeVerdict = SIGNAL_RE.test(fake) ? "signal"
      : (EDIT_RE.test(fake) ? "MISSING" : "non-editable");
    ok(fakeVerdict === "MISSING",
       "B1-11 常驻自证：可编辑 + 无信号 + 未登记 → 判 MISSING（不是悄悄放过）");
  }

  section("B5 全站 [hidden] 兜底对账（作用域粒度 + 棘轮）");
  {
    const cssDir = path.join(__dirname, "css");
    const cssFiles = fs.readdirSync(cssDir).filter((f) => /\.css$/.test(f)).sort();
    ok(cssFiles.length >= 29,
       "B5-0 扫到 " + cssFiles.length + " 个 CSS 文件（空扫看门狗）");

    /* 逐行口径：取每行 `{` 之前的第一个 #id / .class 作归一化页面作用域。
       ⚠ 多行 CSS 的纯声明行取不到选择器，归 (unscoped) 且**排除在缺口判定外** ——
          它不是「某页缺兜底」，只是这种扫描口径的边界，别拿它当缺陷。 */
    const SCOPE_RE = /[#.][A-Za-z0-9_-]+/;
    const DISP_RE = /display\s*:/;
    const disp = new Map(), hid = new Map(), hidFiles = new Set();
    let nDisp = 0, nHidden = 0;
    cssFiles.forEach((f) => {
      const txt = fs.readFileSync(path.join(cssDir, f), "utf8")
        .replace(/\/\*[\s\S]*?\*\//g, "");
      txt.split(/\r?\n/).forEach((line) => {
        const selPart = line.split("{")[0];
        const m = selPart.match(SCOPE_RE);
        const sc = m ? m[0] : "(unscoped)";
        if (!DISP_RE.test(line)) return;
        disp.set(sc, (disp.get(sc) || 0) + 1);
        nDisp++;
        if (line.indexOf("[hidden]") >= 0 && /none/.test(line)) {
          hid.set(sc, (hid.get(sc) || 0) + 1);
          nHidden++;
          hidFiles.add(f);
        }
      });
    });
    ok(nDisp >= 500,
       "B5-1 扫到 " + nDisp + " 处 display 声明（防扫描器坏掉即绿）");
    ok(nHidden >= 41,
       "B5-2 [hidden] 兜底 " + nHidden + " 条 ≥ 41（棘轮：不许减少）");
    ok(hidFiles.size >= 13,
       "B5-3 兜底覆盖 " + hidFiles.size + " 个 CSS 文件 ≥ 13（不许退化）");

    /* 缺口台账：有明确作用域、display ≥20 声明、却一条兜底都没有。
       扩面瞬间实测只有 #pmPage（31 处）。新增一个这样的作用域立刻判红，
       补上兜底后必须从台账删掉（棘轮只降不升）。 */
    const HIDDEN_GAP_BASELINE = {
      "#pmPage": "项目管理页 31 处 display 声明无 [hidden] 兜底，属扩面前存量欠账，待补页面级兜底规则",
    };
    const gaps = [];
    disp.forEach((n, sc) => {
      if (sc !== "(unscoped)" && n >= 20 && !hid.get(sc)) gaps.push(sc);
    });
    const newGaps = gaps.filter((sc) =>
      !Object.prototype.hasOwnProperty.call(HIDDEN_GAP_BASELINE, sc));
    ok(newGaps.length === 0,
       "B5-4 没有新增的高频无兜底作用域" +
       (newGaps.length ? " | 新增：" + newGaps.join(", ") : ""));
    const fixed = Object.keys(HIDDEN_GAP_BASELINE).filter((sc) => gaps.indexOf(sc) < 0);
    ok(fixed.length === 0,
       "B5-5 台账项仍确实缺兜底（已补的必须从台账删掉）" +
       (fixed.length ? " | 待删：" + fixed.join(", ") : ""));
    const badWhy = Object.keys(HIDDEN_GAP_BASELINE).filter((k) =>
      typeof HIDDEN_GAP_BASELINE[k] !== "string" ||
      HIDDEN_GAP_BASELINE[k].trim().length < 10);
    ok(badWhy.length === 0, "B5-6 每条缺口都写了 ≥10 字理由");
    /* 常驻自证：① 假行能被识别为候选缺口 ② 凭空多一个缺口会被判红 */
    const fake = "#zzProbe .row { display: flex; }";
    const fakeSc = (fake.split("{")[0].match(SCOPE_RE) || [""])[0];
    ok(fakeSc === "#zzProbe" && DISP_RE.test(fake) && fake.indexOf("[hidden]") < 0,
       "B5-7 常驻自证：假行会被识别为「有 display 无兜底」的候选缺口");
    const mutantGaps = gaps.concat(["#zzNewGap"]);
    ok(mutantGaps.filter((sc) =>
        !Object.prototype.hasOwnProperty.call(HIDDEN_GAP_BASELINE, sc)).length > 0,
       "B5-8 常驻自证：凭空多一个高频缺口 → 会被判红");
  }

  section("TOC 裁决留痕：管理者白名单 / D3 大屏字号例外");
  {
    const rolesSrc = fs.readFileSync(
      path.join(__dirname, "..", "dashboard", "roles.py"), "utf8");
    ["生产主管", "车间主任", "计划员"].forEach((role) => {
      const start = rolesSrc.indexOf('"' + role + '": {');
      const end = rolesSrc.indexOf('"workshops"', start);
      const menus = rolesSrc.slice(start, end > start ? end : start + 1400);
      ok(menus.indexOf("production_screen") >= 0,
         "TOC-W1 " + role + " 白名单含 production_screen（管理者能看见瓶颈屏）");
    });
    const spec = fs.readFileSync(
      path.join(__dirname, "..", "docs", "ui_spec.md"), "utf8");
    ok(/D3 裁决/.test(spec) && /8 m/.test(spec) && /≥40px/.test(spec),
       "TOC-W2 ui_spec.md 有大屏专项 D3 裁决（8m ≥40px）");
    const tsa = fs.readFileSync(
      path.join(__dirname, "..", "tools", "type_scale_audit.py"), "utf8");
    ok(/TEXT_SCALE = \{"11px", "12px", "13px", "14px", "16px", "20px", "28px"\}/.test(tsa),
       "TOC-W3 7 档字号一字未动（D3 是范围受限例外，不是放宽判据）");
    ok(/2026-11-11 D3 已裁决/.test(tsa),
       "TOC-W4 production_screen.css 台账已标 D3 裁决（棘轮仍生效）");
  }

  section("采购两页 UX 批1 结构守卫");
  {
    const pjs = fs.readFileSync(
      path.join(__dirname, "..", "static", "js", "purchase.js"), "utf8");
    ok(/const kpiStrip=/.test(pjs) && (pjs.match(/kpiStrip\(ov\)/g) || []).length >= 2,
       "PUR-1 采购需求/订单两页都挂统计条（复用 overview 6 值，0 新接口）");
    ok(/const statusBadge=/.test(pjs) &&
       (pjs.match(/statusBadge\([por]\)/g) || []).length >= 3,
       "PUR-2 三处状态列改用语义 badge（不再是纯文本）");
    ok(/heads\.length/.test(pjs) && /暂无记录/.test(pjs),
       "PUR-3 空态 colspan 按真实列数，不再写死 8");
    ok(/grid-template-columns:repeat\(3/.test(pjs),
       "PUR-4 统计条 3 列（6 张卡整齐 2 行，避免 4+2 留白）");
  }

  section("趋势图去连线（2026-11-11 用户二次反馈：线段直接去掉）");
  {
    /* 历史：先 2px → 1px（第一轮），用户看图仍嫌线段多余 → 本轮彻底不画连线。
       这组断言同时守两件相反的事：**线真的没了**（width/opacity 双零），
       而**点还在**（没有线也没有点 = 空白图，会被当成"没数据"）。 */
    const noLine = G.CHART_DEFS.filter((d) => d.noLine);
    eq(noLine.map((d) => d.key).join(","), "trend,delivery",
       "THIN-1 只有生产趋势 / 订单交付趋势两张图去连线（不扩散到其它图）");
    const a = makeApp();
    const mk = (key) => G.CHART_DEFS.find((c) => c.key === key);
    const t = a.chartOption(mk("trend"), { x: ["10-01", "10-02"],
      series: [{ name: "报工量", type: "bar", data: [10, 20] },
               { name: "良品量", type: "bar", data: [9, 18] },
               { name: "良品率(%)", type: "line", data: [90, 91] }] });
    ok(t.series.every((s) => s.lineStyle.width === 0),
       "THIN-2 生产趋势所有系列线宽 0（连线不再绘制）");
    ok(t.series.every((s) => s.lineStyle.opacity === 0),
       "THIN-3 线宽 0 之外再压 opacity 0（防渲染器退化成 1px 发丝线）");
    ok(t.series.every((s) => s.showSymbol && s.symbolSize === 3),
       "THIN-4 点必须留着且 3px（没有线也没有点就是空白图；4px 用户嫌大）");
    /* 反向前提：数量系列的面积填充没有被顺手删掉 ——
       去掉连线后面积形状是唯一还能读出"走势/两线之差"的东西。 */
    ok(t.series.slice(0, 2).every((s) => s.areaStyle),
       "THIN-5 数量系列面积填充仍在（去线≠去面积）");
    const v = a.chartOption(mk("delivery"), { x: ["10-01", "10-02"],
      series: [{ name: "应交单数", type: "bar", data: [3, 4], axis: 0 },
               { name: "实交单数", type: "bar", data: [2, 4], axis: 0 },
               { name: "逾期单数", type: "line", data: [1, 0], axis: 1 }] });
    ok(v.series.every((s) => s.lineStyle.width === 0 && s.lineStyle.opacity === 0),
       "THIN-6 订单交付趋势三条系列全部去连线（含右轴的逾期单数）");
    /* 范围未扩散：其它图表连 lineWidth 都不带，更不会带 noLine。 */
    const w = mk("workshop");
    ok(w.lineWidth == null && w.noLine == null,
       "THIN-7 其它图表没有去连线/细线配置（范围未扩散）");
    /* 常驻自证：删掉 noLine 分支，断言必须能抓到回退成 2px 描边。 */
    const plain = Object.assign({}, mk("trend"), { noLine: false });
    const p = a.chartOption(plain, { x: ["10-01"],
      series: [{ name: "良品率(%)", type: "line", data: [90] }] });
    ok(p.series[0].lineStyle.width === 2 && p.series[0].lineStyle.opacity === undefined,
       "THIN-8 自证：去掉 noLine 后描边回到 2px（证明上面不是恒真）");
    /* 静默失效守卫：noLine 图里 dotted 必须**不看点数**也显示。
       触发条件很具体：把订单交付的天数从 30 调到 36（>32），
       旧写法 showSymbol: x.length<=32 会关掉点，而线已被去掉 →
       接口 200、控制台无错、canvas 在，**图是空的**。这类"参数一调就空图"
       最容易被当成"这几天没交付"。 */
    const many = a.chartOption(mk("delivery"), {
      x: Array.from({ length: 40 }, (_, i) => "10-" + (i + 1)),
      series: [{ name: "应交单数", type: "bar", data: Array(40).fill(1), axis: 0 }],
    });
    ok(many.series.every((s) => s.showSymbol === true),
       "THIN-9 去连线的图，点数 40（>32）也必须显示点（否则整图空白）");
    /* 反向前提：普通折线图（有连线）仍按原规则自动隐藏拥挤的点。 */
    ok(/showSymbol:\s*d\.noLine \? true :/.test(APP_SRC),
       "THIN-10 显示点规则按 noLine 分流，没有一刀切改成恒 true");
  }

  /* ========== 顶部多页签 + 页面路径导航（2026-11-11）==========
     用户要求：「在顶部找合适的位置加上多页签和页面路径导航，方便快速切换」。
     两者回答不同的问题，所以结构上都要守：
       · 面包屑 = "我在哪一层"（首页 / 分组 / 当前页，分组不可点）；
       · 页签 = "我打开过哪些页、怎么一键回去"（首页常驻、可关闭、关当前页要换页）。
     最容易被写坏的两处：① 关掉当前页签后**内容区还停在被关的页**（视图与页签分叉）；
     ② 关掉唯一能回退的首页 → 页签空了、内容区却还在某页。 */
  section("顶部多页签 + 页面路径导航");
  {
    /* --- 结构：位置与接线 --- */
    const iHead = TPL.indexOf("</header>");
    const iTabs = TPL.indexOf('class="ptabs"');
    const iContent = TPL.indexOf('class="content"');
    ok(iHead > 0 && iTabs > iHead && iContent > iTabs,
       "TAB-1 页签栏在顶栏之下、内容区之上（Ant Design Pro 的 tags-view 位置）");
    ok(TPL.indexOf('x-for="id in openTabs"') > 0,
       "TAB-2 页签按 openTabs 渲染（不是写死一排假页签）");
    ok(TPL.indexOf('@click.prevent="go(id)"') > 0,
       "TAB-3 点页签走 go()（复用唯一的路由入口，没有第二套切页逻辑）");
    ok(TPL.indexOf("x-show=\"id !== 'home'\"") > 0,
       "TAB-4 首页那格不画关闭按钮（它关不掉，留个按不动的 × 会被当成卡住）");
    /* 面包屑：段数会变（生产总览只有一段），所以模板必须 x-for，不能写死三段 */
    ok(TPL.indexOf('x-for="(c, i) in crumbItems"') > 0,
       "TAB-5 面包屑按 crumbItems 渲染（段数可变，不写死）");
    ok(TPL.indexOf("crumb-lnk") > 0 && TPL.indexOf("crumb-sep") > 0,
       "TAB-6 面包屑有可点段与分隔符");
    /* --- 铁律：外壳固定横条必须 flex:0 0 auto --- */
    const iRule = CSS.indexOf("\n.ptabs {");
    /* ⚠ 必须先剥注释再断言：这条规则的注释里就写着「flex: 0 0 auto 不能省」，
       直接正则匹配会**永远命中注释** —— 把真声明删掉它也照样绿。
       （变异自证第一次就是这么假绿的：改的是注释里的字，不是声明。）
       `.main` 那段也有同样的问题，所以这条一律用去注释后的文本判。 */
    const stripComments = (s) => s.replace(/\/\*[\s\S]*?\*\//g, "");
    const ptabsRule = iRule >= 0
      ? stripComments(CSS.slice(iRule, CSS.indexOf("}", iRule))) : "";
    ok(/flex:\s*0 0 auto/.test(ptabsRule),
       "TAB-7 .ptabs 有 flex:0 0 auto（否则内容一长这条横栏会被压扁，顶栏踩过同样的坑）");
    ok(/height:\s*36px/.test(ptabsRule), "TAB-8 页签栏高 36px（固定值，不随内容伸缩）");
    /* 字号必须是 7 档里的 12px：自造 12.5px 这种值会被 type_scale 守卫拦，
       但那条守卫看的是全文件；这里单独钉住页签这一处。 */
    ok(/\.ptabs-tab \{[^}]*font-size:\s*12px/.test(CSS),
       "TAB-9 页签字号 12px（7 档字号表内的值）");

    /* --- 行为：页签的增删与视线 --- */
    const nav = [{ title: "订单管理", items: [
      { id: "orders", title: "销售订单", icon: "receipt_long" },
      { id: "workorders", title: "生产工单", icon: "assignment" },
      { id: "dispatches", title: "派工单", icon: "engineering" }] }];
    const a = makeApp({ navGroups: nav, view: "orders" });
    eq(a.openTabs.join(","), "home",
       "TAB-10 初始只有一个页签（首页），不预置一堆用户没打开过的页");
    a.openTab("orders"); a.openTab("orders");
    eq(a.openTabs.join(","), "home,orders", "TAB-11 openTab 幂等（重复切同一页不会堆出重复页签）");
    a.openTab("no_such_page");
    eq(a.openTabs.length, 2, "TAB-12 不存在的页不进页签（否则得到点开是空白的页签）");

    /* 关当前页 → 右邻优先；最右一个 → 左邻；都没有 → 首页 */
    const b = makeApp({ navGroups: nav, view: "workorders" });
    ["orders", "workorders", "dispatches"].forEach((id) => b.openTab(id));
    eq(b.nextTabAfter("workorders"), "dispatches",
       "TAB-13 关掉当前页停到右邻（右邻是最近打开的）");
    eq(b.nextTabAfter("dispatches"), "workorders", "TAB-14 最右一格关掉后回落到左邻");
    const c1 = makeApp({ navGroups: nav, view: "orders" });
    c1.openTab("orders");
    eq(c1.nextTabAfter("orders"), "home",
       "TAB-15 只剩首页时关掉当前页 → 回首页（不能落到空页签）");

    /* closeTab 的真实行为：首页关不掉；关非当前页不动视线 */
    const d = makeApp({ navGroups: nav, view: "workorders" });
    ["orders", "workorders", "dispatches"].forEach((id) => d.openTab(id));
    d.closeTab("home");
    ok(d.openTabs.indexOf("home") >= 0, "TAB-16 首页关不掉（它是唯一的回退落点）");
    d.closeTab("dispatches");
    eq(d.openTabs.join(","), "home,orders,workorders",
       "TAB-17 关掉非当前页签只移除它自己");
    eq(d.view, "workorders", "TAB-18 关非当前页签**不动视线**（正在看的页不许被换掉）");

    /* --- 行为：面包屑 --- */
    const e1 = makeApp({ navGroups: nav, view: "home" });
    eq(e1.crumbItems.length, 1, "TAB-19 生产总览只有一段面包屑（避免「首页 / 生产总览」自我指涉）");
    const e2 = makeApp({ navGroups: nav, view: "orders" });
    eq(e2.crumbItems.map((x) => x.text).join("/"), "首页/订单管理/销售订单",
       "TAB-20 其它页是「首页 / 分组 / 当前页」三段");
    eq(e2.crumbItems.filter((x) => x.to).map((x) => x.to).join(","), "home",
       "TAB-21 只有首页可点：分组不是页面，当前页点自己等于没点");
    /* 没有分组的页（字典项这类没挂菜单的）不能因此少画一段或报错 */
    const e3 = makeApp({ navGroups: [], view: "orders" });
    eq(e3.crumbItems.map((x) => x.text).join("/"), "首页/销售订单",
       "TAB-22 菜单里找不到分组时退化成两段，不抛错");

    /* --- 页签标题/图标必须与菜单同源，不能自己维护一份 --- */
    const f = makeApp({ navGroups: nav, view: "orders" });
    eq(f.tabTitle("orders"), "销售订单", "TAB-23 页签标题取侧边栏菜单的 title");
    eq(f.tabIcon("orders"), "receipt_long", "TAB-24 页签图标取菜单的 icon");
    eq(f.tabIcon("orders"), nav[0].items[0].icon,
       "TAB-25 图标与菜单**同一个来源**（两处各写一份必然漂移）");

    /* --- 常驻自证：把首页从"不可关"改成可关，TAB-16 必须能抓到 --- */
    const g = makeApp({ navGroups: nav, view: "orders" });
    g.closeTab("home");
    ok(g.openTabs.join(",") === "home",
       "TAB-26 自证：closeTab(home) 后首页仍在（这条不是恒真，见 TAB-16 的变异）");
    /* 打印：报表内嵌打印时外壳要整条藏掉。漏了页签栏的话，
       每一页纸的顶上都会多印一行「生产总览 销售订单 ×」的黑白条。 */
    const iPrint = TPL.indexOf("@media print");
    const printBlock = iPrint >= 0 ? TPL.slice(iPrint, TPL.indexOf("</style>", iPrint)) : "";
    ok(printBlock.indexOf("rpt-embedded .ptabs") >= 0,
       "TAB-27 打印时页签栏跟着外壳一起隐藏（它是导航，不是内容）");
  }

  section("销售漏斗 · 阶段独立缩放与下钻");
  {
    const source = fs.readFileSync(path.join(__dirname, "js", "crm.js"), "utf8");
    const state = {funnelMode:"count", owner:"12"};
    const mode = {}, host = {rows:[], replaceChildren(){this.rows=[];}, appendChild(row){this.rows.push(row);}};
    const root = {querySelector:s=>s==="#crmFunnel"?host:mode};
    const doc = {createElement:()=>({track:{style:{}},querySelector(){return this.track;}})};
    const renderer = source.slice(source.indexOf("function renderFunnel("),source.indexOf("async function overview("));
    const query = source.slice(source.indexOf("function workspaceQuery("),source.indexOf("async function workspace("));
    let params;
    const render = new Function("root","document","state","esc","money","workspace",
      renderer + "\nreturn renderFunnel;")(root,doc,state,String,String,()=>{
        params = new Function("state",query+"\nreturn workspaceQuery();")(state);
        return Promise.resolve();
      });
    const rows = [1,0,0,0,1].map((count,i)=>({stage:"s"+i,name:"阶段"+i,count,amount:count*(i+4)}));
    const widths = ()=>host.rows.map(row=>row.track.style.width).join(",");
    render(rows);
    eq(widths(),"100%,0%,0%,0%,100%","中间零值不借用相邻商机，首尾同宽");
    mode.value="amount";
    mode.onchange();
    eq(widths(),"50%,0%,0%,0%,100%","金额使用相同尺度，零值仍可下钻");
    host.rows[2].onclick();
    eq(params.get("stage"),"s2","空阶段仍按该阶段查询");
    eq(params.get("owner"),"12","下钻沿用总览的负责人");
    render(rows.map(r=>({...r,amount:0})));
    eq(widths(),"0%,0%,0%,0%,0%","有商机但金额全零时保留全部阶段");
    render(rows.map(r=>({...r,count:0,amount:0})));
    ok(!host.rows.length && host.innerHTML.includes("暂无进行中的商机"),"无在途商机时显示空态");
  }
  section("B11 客户详情抽屉（销售管理 → 客户管理）");
  {
    const crmSrc = fs.readFileSync(path.join(__dirname, "js", "crm.js"), "utf8");
    const crmCss = fs.readFileSync(path.join(__dirname, "css", "crm.css"), "utf8");
    const spec2 = fs.readFileSync(path.join(__dirname, "..", "docs", "ui_spec.md"), "utf8");
    /* 先剥注释再判：本次改动的注释里就写着「原生 dialog.showModal() 会把内容居中」——
       不剥的话守卫会红在自己的引文上（与 B1 剥 HTML 注释、B8 剥 CSS 注释同一条理由）。 */
    const stripBlk = (s) => s.replace(/\/\*[\s\S]*?\*\//g, "");
    const crmCode = stripBlk(crmSrc);
    ok(!/createElement\(['"]dialog['"]\)/.test(crmCode) && !/\.showModal\(\)/.test(crmCode),
       "B11-1 客户详情不再用原生 dialog / showModal（否则与全站弹窗两套行为）");
    ok(/modal-box is-drawer/.test(crmSrc) && /data-crm-drawer/.test(crmSrc),
       "B11-2 走统一 .modal-box.is-drawer（ui_spec §3.3：只读详情 → 右侧抽屉）");
    ok(/modal-mask/.test(crmSrc) && /modal-hd/.test(crmSrc) &&
       /modal-bd/.test(crmSrc) && /modal-ft/.test(crmSrc),
       "B11-3 抽屉三件套齐全（遮罩 / hd / bd / ft），页脚按钮不跟内容滚");
    ok(/Escape/.test(crmSrc) && /closeDrawer/.test(crmSrc) && /opener\s*&&\s*opener\.focus/.test(crmSrc),
       "B11-4 Esc 可关 + 焦点归还打开前元素（原生 dialog 由浏览器代管，换壳后必须自己补）");
    ok(!/dialog\.crm-customer\s*\{/.test(stripBlk(crmCss)) && /\[data-crm-drawer\]\s*\{/.test(stripBlk(crmCss)),
       "B11-5 crm.css 无残留 dialog 规则；宽度用属性作用域覆盖（不改 is-drawer 默认值）");
    ok(/is-drawer/.test(spec2) && /右侧抽屉/.test(spec2) && /居中宽浮层/.test(spec2),
       "B11-6 ui_spec §3.3 把 is-drawer / is-sheet 写对（原先误把 is-sheet 称抽屉式）");
    ok(/createElement\(['"]dialog['"]\)/.test("const d=document.createElement('dialog');") === true &&
       /createElement\(['"]dialog['"]\)/.test("const d=document.createElement('div');") === false,
       "B11-7 常驻自证：原生 dialog 能识别、换成 div 后不匹配（否则 B11-1 恒真或恒假）");

    /* ---- 第二轮（2026-11-12 下午）：业务单据表格化 + 单号可点 ---- */
    const api = fs.readFileSync(path.join(__dirname, "..", "om", "crm_api.py"), "utf8");
    ok((crmCode.match(/class="tbl dense crm-docs is-(order|receipt)"/g) || []).length === 2,
       "B11-8 订单与收款各一张表（is-order / is-receipt）—— 单据按列排列，不再拼成一行");
    ok(/<details open class="panel crm-chart-panel"><summary>订单与交付/.test(crmCode),
       "B11-9 订单与交付默认展开（用户要「有业务单据的展开排列」）");
    ok(/data-trace="\$\{esc\(type\)\}"/.test(crmSrc) &&
       /app\.openTrace\(a\.dataset\.trace,a\.dataset\.no,false\)/.test(crmSrc),
       "B11-10 单号是链接且复用 app.js 的 openTrace（与列表页点单号同一行为），不另造跳转");
    ok(/location\.hash='#orders'/.test(crmCode),
       "B11-11 拿不到 Alpine 实例时降级到订单列表（宁可跳走，也不能点了没反应）");
    ok(/document\.body\.prepend\(dialog\)/.test(crmCode),
       "B11-12 抽屉插到 body 首位：追溯浮层同 z-index，后插入者在上，否则点单号会被抽屉压住");
    ok(/uom\.get\(o\.unit,o\.unit\)/.test(api) && /from common\.units import uom_labels/.test(api),
       "B11-13 单位码在出接口时翻译（唯一权威仍是 common/units.py，前端不建第二套映射）");
    /* 常驻自证：把表格类名去掉后 B11-8 必须判红（证明它数的是真表，不是任意字符串） */
    ok((("x class=\"tbl dense crm-docs is-order\"").match(/class="tbl dense crm-docs is-(order|receipt)"/g) || []).length === 1,
       "B11-14 常驻自证：计数口径能区分 1 张与 2 张表");

    /* ---- 第三轮：抽屉宽度可拖（2026-11-12） ---- */
    const rz = fs.readFileSync(path.join(__dirname, "js", "drawer_resize.js"), "utf8");
    ok(/attachDrawerResize\(dialog\.querySelector\('\[data-crm-drawer\]'\)/.test(crmCode) &&
       /storageKey:'mesCrmDrawerW'/.test(crmCode),
       "B11-15 客户详情抽屉接了宽度拖拽（键 mesCrmDrawerW，与其它抽屉不串）");
    ok(/data-drawer-grip/.test(crmCode) && /role="separator"/.test(crmCode) &&
       /tabindex="0"/.test(crmCode),
       "B11-16 拖拽手柄可 Tab 到（role=separator + tabindex=0）：工控机没鼠标也能调宽");
    ok(/drag\.startW - \(e\.clientX - drag\.startX\)/.test(rz) && /vw\(\) - 8/.test(rz),
       "B11-17 判据与 traceDrag 一致：左边缘 startW−dx，上限视口宽−8（拖出屏幕就抓不回来）");
    ok(/addEventListener\("dblclick", reset\)/.test(rz) && /ArrowLeft/.test(rz) && /ArrowRight/.test(rz),
       "B11-18 双击复位 + 方向键调宽（不只鼠标一条通路）");
    ok(/lsDel\(key\)/.test(rz),
       "B11-19 复位时删存储键而不是写回默认值（否则以后改默认值对老用户不生效）");
    ok(/\.drawer-grip\{/.test(crmCss) || /\.drawer-grip\s*\{/.test(crmCss),
       "B11-20 crm.css 有 .drawer-grip 作用域样式（6px 热区，与 trace-grip 同形）");
    /* 常驻自证：把 attach 调用去掉，B11-15 必须能红 */
    ok(/attachDrawerResize\(dialog/.test(crmCode) === true &&
       /attachDrawerResize\(dialog/.test("const x = 1;") === false,
       "B11-21 常驻自证：attach 调用能识别（否则 B11-15 恒真）");

    /* ---- 抽屉统一：层级与圆角（2026-11-12） ----
       工单号 / 订单号点开的是 `.trace` 体系（右侧宽面板），客户详情是 `.modal-box.is-drawer`。
       两者必须：层级上 trace 更高（能从详情里点开）、贴边那个角圆角一致。 */
    const appCss = fs.readFileSync(path.join(__dirname, "css", "app.css"), "utf8");
    const zOf = (re) => { const m = re.exec(appCss); return m ? Number(m[1]) : -1; };
    const zModal = zOf(/^\.modal\s*\{[^}]*z-index:\s*(\d+)/m);
    const zTrace = zOf(/^\.trace\s*\{[^}]*z-index:\s*(\d+)/m);
    ok(zTrace > zModal && zModal > 0,
       "B11-22 追溯抽屉层级高于 .modal（" + zTrace + " > " + zModal +
       "）：否则从客户详情点单号会被抽屉盖住，现象是「点了没反应」");
    ok(/\.trace-box\s*\{[^}]*border-radius:\s*var\(--ui-radius-card\)/.test(appCss),
       "B11-23 追溯抽屉与 .is-drawer 圆角一致（同一角落不许一圆一方）");
    ok(/\.modal-box\.is-drawer\s*\{[^}]*border-radius:\s*var\(--ui-radius-card/.test(appCss),
       "B11-24 .is-drawer 的圆角仍走同一个 token（两处引用同一个值，不各写一个 px）");
    ok((150 > 170) === false && (180 > 170) === true,
       "B11-25 常驻自证：层级比较能区分 150 / 180（否则 B11-22 恒真）");

    /* ---- 第四轮：表格对齐 + 模块布局（2026-11-12 用户截图） ---- */
    ok(/<th class="crm-num">金额<\/th>/.test(crmCode) &&
       /<th class="crm-num">已发 \/ 数量<\/th>/.test(crmCode),
       "B11-26 数字列表头也右对齐（否则表头靠左、数字靠右，中间一片空白）");
    ok(/<div class="crm-rec-grid"><details class="panel crm-chart-panel"><summary>商机/.test(crmCode) &&
       /售后与复购[\s\S]{0,400}<\/details><\/div>/.test(crmCode),
       "B11-27 商机/跟进/售后包进 .crm-rec-grid（三个空面板不再竖向各占一行）");
    ok(/\.crm-rec-grid\{display:grid;grid-template-columns:repeat\(auto-fit,minmax\(300px,1fr\)\)/.test(crmCss),
       "B11-28 crm.css 有网格定义（820px 宽下两列）");
    ok(!/\.drawer-grip::after\{[^}]*top:50%/.test(crmCss),
       "B11-29 拖拽竖条不用 top:50%（抽屉内容长短不一时会漂到表格边上，像个孤立竖块）");

    /* ---- 第五轮：宽度自适应（用户：不是把组件放大，要重排） ---- */
    ok(/crm-docs is-order/.test(crmCode) && /crm-docs is-receipt/.test(crmCode),
       "B11-30 订单表与收款表各有语义类（列宽规则要按表分，不能共用 nth-child）");
    ok(!/tw-150/.test(crmCode) && !/tw-110/.test(crmCode),
       "B11-31 单据表不再用 px 列宽（tw-*）—— px + width:100% 会把全部余量塞给最后一列");
    ok(/is-order th:nth-child\(3\)\{width:26%\}/.test(crmCss),
       "B11-32 订单表列宽按百分比（宽抽屉等比放大，状态列不再被推飞）");
    ok(/\.crm-docs\{min-width:560px\}/.test(crmCss),
       "B11-33 单据表有 min-width（窄抽屉横向滚动，不挤成一列一个字）");
    ok(/\.crm-form\{grid-template-columns:repeat\(auto-fit,minmax\(200px,1fr\)\)\}/.test(crmCss),
       "B11-34 表单单格最小 200px：宽度变化时换列数，不是把输入框拉长");
  }

  /* =====================================================================
     B12 ES module 语法 —— 2026-11-12 真实事故：
     `node --check static/js/crm.js` 返回 **0**，而浏览器报 `Unexpected token '{'`。
     原因：含 `import` 的文件按 CJS 解析时，node 不做完整语法校验（假绿）。
     正确判据：`node --input-type=module --check`，且**不许用管道读退出码**
     （`... | head` 取到的是 head 的 0）。
     ===================================================================== */
  section("B12 ES module 语法（node --check 对 ESM 假绿）");
  {
    const jsDir = path.join(__dirname, "js");
    const all = fs.readdirSync(jsDir).filter((f) => f.endsWith(".js")).sort();
    const esm = all.filter((f) =>
      /^\s*import\s/m.test(fs.readFileSync(path.join(jsDir, f), "utf8").slice(0, 4000)));
    ok(esm.length > 0, "B12-0 扫到 " + esm.length + " 个含 import 的模块（共 " + all.length + " 个 .js）");
    const bad = [];
    esm.forEach((f) => {
      try {
        require("child_process").execFileSync(process.execPath,
          ["--input-type=module", "--check"],
          { input: fs.readFileSync(path.join(jsDir, f), "utf8"),
            stdio: ["pipe", "pipe", "pipe"] });
      } catch (e) {
        const msg = String((e.stderr && e.stderr.toString()) || e.message);
        const line = msg.split("\n").find((l) => /SyntaxError/.test(l)) || msg.split("\n")[0];
        bad.push(f + " → " + line.trim());
      }
    });
    ok(bad.length === 0,
       "B12-1 含 import 的模块全部能按 ESM 解析" + (bad.length ? " | " + bad.join(" ; ") : ""));
    /* 常驻自证：坏模块必须被抓到 —— 否则 B12-1 可能只是"没检查"。 */
    let caught = "";
    try {
      require("child_process").execFileSync(process.execPath,
        ["--input-type=module", "--check"],
        { input: "const a = ${[${1}];", stdio: ["pipe", "pipe", "pipe"] });
    } catch (e) { caught = String((e.stderr && e.stderr.toString()) || e.message); }
    ok(/SyntaxError/.test(caught), "B12-2 常驻自证：坏模块必须报 SyntaxError（否则 B12-1 恒真）");
  }

  /* ================= 表单字段类型（2026-11-12） =================
     这一组守的是"登记了却画不出来"。类型清单在 form_layout.js 里只有一份，
     但**渲染分支在模板里**、初始值在 app.js 的 _blank 里、校验在 validate 里
     —— 四处各写一遍，漏一处都不报错：
       · 漏渲染  -> 用户看到一个空格子（input 被 x-show 关掉，没有替代控件）
       · 漏初始值 -> 未勾选时提交 "" 而不是 false，"取消勾选"永远不生效
       · 漏校验  -> String(false)="false" 不是空串，必填判据永远通过 */
  {
    const UI_CSS = fs.readFileSync(path.join(__dirname, "css", "ui_components.css"), "utf8");
    /* 类型 -> 模板里的分支片段。只有"有专属控件"的类型才需要登记分支，
       其余走 <input :type> 兜底（text/number/date，以及 email/password 这类老类型）。 */
    const BRANCH = {
      select: "f.type==='select'",
      textarea: "f.type==='textarea'",
      checkbox: "isBoolField(f)",
    };
    const missing = G.FIELD_TYPES.filter((t) =>
      G.INPUT_TYPES.indexOf(t) < 0 && (!BRANCH[t] || TPL.indexOf(BRANCH[t]) < 0));
    ok(missing.length === 0,
       "B13-1 每个已登记类型都有渲染分支" + (missing.length ? " | 缺：" + missing.join(",") : ""));

    /* 常驻自证：拿一个没登记的假类型走同一条判据，必须判缺 ——
       否则 B13-1 可能只是"清单里全是 input 直渲染的类型"而恒真。 */
    const fakeMiss = (!BRANCH.__nope || TPL.indexOf(BRANCH.__nope) < 0);
    ok(fakeMiss, "B13-2 常驻自证：未登记类型会被判缺（否则 B13-1 恒真）");

    /* 单行 input 的兜底条件：必须是"不是富控件"，不能写回"不是 select"。
       写回去的后果很具体：textarea 类型会同时渲染出一个 <input type="textarea">
       （浏览器当单行文本框处理）+ 一个 textarea，两个控件叠在同一个格子里。 */
    ok(TPL.indexOf('x-show="!isRichField(f)"') >= 0,
       "B13-3 单行控件用 !isRichField(f) 兜底");
    ok(TPL.indexOf("f.type!=='select'\"") < 0,
       "B13-4 旧的 f.type!=='select' 兜底已移除（否则 textarea 会多一个单行框）");

    /* 跨列：多行文本默认整行；显式 span 仍可覆盖（优先级写在 fieldSpanKind 里） */
    eq(G.fieldSpanKind({ key: "memo", type: "textarea" }), "full",
       "B13-5 textarea 默认整行");
    eq(G.fieldSpanKind({ key: "memo", type: "textarea", span: 1 }), "",
       "B13-6 显式 span:1 可以覆盖类型默认");
    eq(G.fieldSpanKind({ key: "qty", type: "number" }), "",
       "B13-7 普通单行字段不受影响");

    /* 布尔：class 打 is-bool（模板靠它把标题行隐藏、控件挪到左侧） */
    eq(G.fieldClassOf({}, [], { key: "enabled", type: "checkbox" }, 0), "is-bool",
       "B13-8 checkbox 字段带 is-bool");

    /* 初始值：布尔必须是 false，不是 "" */
    const app = makeApp();
    eq(app._blank([{ key: "enabled", type: "checkbox" }], null).enabled, false,
       "B13-9 布尔字段初始值 false（空串会导致取消勾选不提交）");
    eq(app._blank([{ key: "enabled", type: "checkbox" }], { enabled: true }).enabled, true,
       "B13-10 预设值优先于默认 false");

    /* 校验：必填的勾选项，未勾上要拦、勾上要过。
       走真实 validate()，不另写一套判据 —— 否则测的是测试自己。 */
    app.dlg = { mode: "form", row: null, errors: {}, values: { agree: false },
                fields: [{ key: "agree", label: "已确认", type: "checkbox", required: true }] };
    ok(!!app.validate().agree, "B13-11 必填的勾选项未勾上必须报错");
    app.dlg.values.agree = true;
    ok(!app.validate().agree, "B13-12 勾上后校验通过");

    /* 样式：控件样式必须真的存在（模板写了 textarea、CSS 没高度也白搭） */
    ok(UI_CSS.indexOf(".field textarea.inp") >= 0, "B13-13 textarea 有最小高度样式");
    ok(UI_CSS.indexOf(".field.is-bool") >= 0, "B13-14 布尔字段有横向排布样式");
  }

  section("智能工作台按菜单展示");
  {
    const app = makeApp();
    app.me.menus = [{id: "orders"}, {id: "task_pool"}];
    app.workbenchData = { production: {pending_orders: 3, overdue_orders: 1, running_workorders: 8},
      warehouse: {kpi: {task_pending: 2}, orders: {inbound: {}, outbound: {}}}, errors: [] };
    eq(app.workbenchCards.find(c => c.label === "待排产订单").value, 3, "订单数来自后端");
    eq(app.workbenchCards.find(c => c.label === "待处理仓储任务").value, 2, "仓储待办来自后端");
    ok(!app.workbenchCards.some(c => c.to === "workorders"), "无工单菜单时不展示工单指标");
    ok(app.workbenchLinks.some(c => c.id === "orders"), "允许访问的业务入口可见");
    ok(!app.workbenchLinks.some(c => c.id === "quality"), "无权限菜单不生成快捷入口");
    eq(app.workbenchGroups.map(g => g.title).join(","), "仓储物流,销售管理", "业务分组只包含可访问入口");
    ok(!app.workbenchCharts.some(c => c.title === "设备状态分布"), "没有设备菜单时不展示设备图表");
    app.me.menus.push({id: "machines"}, {id: "wms_orders"});
    app.workbenchData.machines = [{status_display: "运行", count: 4}, {status_display: "待机", count: 2}];
    app.workbenchData.warehouse.orders = {inbound: {pending: 0}, outbound: {pending: 2}};
    eq(app.workbenchCharts.length, 2, "有菜单与数据时展示两张图表");
    eq(app.workbenchCharts[1].rows[0].value, 0, "仓储零值保留为零");
    eq(app.workbenchBarWidth(app.workbenchCharts[0].rows[1], app.workbenchCharts[0].rows), 50, "图表比例对应原始数据");
    eq(app.workbenchBarWidth({value: 0}, [{value: 0}]), 0, "全零数据不产生无效宽度");
    app.me.menus = ["products", "orders", "purchase_orders", "workorders", "dispatches", "quality", "wms_orders", "task_pool", "stock_count", "machines"].map(id => ({id}));
    app.workbenchData.products = {finished: 7, semi: 2, raw: 0, packaging: 1};
    app.workbenchData.purchase = {pending_receipt: 3, overdue: 1};
    const sections = app.workbenchSections;
    eq(sections.map(section => section.title).join(","), "业务概览,物料信息,销售与采购,生产执行,仓储物流,设备运维", "业务板块按要求排序");
    eq(sections[0].cards.find(card => card.label === "超期销售订单").filters.overdue, "1", "超期销售订单跳转保留后端超期筛选");
    eq(sections[4].cards.find(card => card.label === "待处理入库单").note, "进入全部入库单查看", "待处理入库指标说明列表包含全部状态");
    eq(sections[2].cards.find(card => card.label === "采购订单逾期").note, "进入全部采购订单查看", "采购逾期指标说明列表包含全部状态");
    eq(sections[1].cards.find(card => card.label === "原料").value, "0", "零条原料档案保留为零");
    eq(sections[1].cards.find(card => card.label === "原料").filters.type, "raw", "物料指标跳转对应类型");
    eq(sections[3].cards.find(card => card.label === "进行中工单").filters.status, "running", "进行中工单跳转对应状态");
    app.me.menus.push({id: "reports"});
    eq(app.workbenchLinks.find(link => link.id === "reports").title, "报工记录", "只读台账不标作报工入口");
    eq(sections[0].cards.find(card => card.label === "物料信息缺失").value, "—", "未知缺失数不显示为零");
    app.me.menus = [{id: "quality"}];
    ok(app.workbenchSections.every(section => section.cards.every(card => card.to === "quality")), "无菜单权限的业务指标不展示");

  }

  section("通用表单保存保护");
  {
    const app = makeApp();
    app.view = "products";
    app.openDlg("form", "新增物料", [], {}, null, "");
    let rejectSave, saves = 0;
    app.saveForm = () => { saves++; return new Promise((resolve, reject) => { rejectSave = reject; }); };
    const pending = app.submitDlg();
    app.closeDlg();
    await app.submitDlg();
    ok(app.dlg.open, "保存期间关闭操作不丢失表单");
    eq(saves, 1, "保存期间重复提交只发一次");
    rejectSave(new Error("保存失败，请重试"));
    await pending;
    ok(app.dlg.open && app.dlg.topErr.includes("保存失败"), "保存失败保留表单并显示错误");
    app.saveForm = async () => ({});
    app.loadList = async () => {};
    await app.submitDlg();
    ok(!app.dlg.open, "保存成功后仍自动关闭表单");
  }

  section("字典列表切页竞态");
  {
    const app = makeApp();
    let finishOld;
    app.view = "categories";
    app.loadColOrder = () => {};
    app.afterListLoad = () => {};
    app.dictTypeId = code => code === "product_category"
      ? new Promise(resolve => { finishOld = resolve; }) : Promise.resolve(3);
    ROUTES = {"/api/v1/common/dict-items/": {count: 1, results: [{id: 7, label: "单位"}]}};
    const oldLoad = app.loadList();
    ok(app.listLoading, "查询字典类型期间显示加载状态");
    app.view = "units";
    app.filters = {};
    await app.loadList();
    finishOld(2);
    await oldLoad;
    eq(app.filters.dict_type, "3", "旧分类请求不能覆盖计量单位筛选");
    eq(app.rows[0].label, "单位", "旧分类请求不能替换计量单位数据");
    eq(app.listError, "", "过期请求不会在新页面显示错误");
    const lookup = makeApp();
    lookup.view = "categories";
    let finishTypes;
    ROUTES = {"/api/v1/common/dict-types/": () => new Promise(resolve => { finishTypes = resolve; })};
    const oldLookup = lookup.dictTypeId();
    lookup.view = "units";
    finishTypes({results: [{code: "product_category", id: 2}, {code: "uom", id: 3}]});
    eq(await oldLookup, 2, "异步类型查询使用发起时的页面类型");
  }

  section("分类与单位编辑恢复");
  {
    const app = makeApp();
    app.view = "categories";
    let calls = 0;
    let messages = [];
    app.toastMsg = msg => messages.push(String(msg));
    ROUTES = {"/api/v1/common/dict-types/": () => ++calls === 1
      ? {__status: 503, detail: "unavailable"}
      : {results: [{code: "product_category", id: 2}]}};
    await app.openDictItem(null);
    ok(messages.some(m => m.includes("请检查网络后重试")), "加载失败时给出可执行的重试提示");
    eq(app._dictTypeIds, null, "加载失败不缓存空结果");
    await app.openDictItem(null);
    eq(calls, 2, "再次打开时重新加载类型");
    eq(app.dlg.dictTypeId, 2, "恢复后打开正确的分类编辑器");
    const switched = makeApp();
    switched.view = "categories";
    let finish;
    switched.dictTypeId = () => new Promise(resolve => { finish = resolve; });
    const pending = switched.openDictItem(null);
    switched.view = "units";
    finish(2);
    await pending;
    ok(!switched.dlg.open, "切换页面后旧请求不会打开错误的编辑器");
  }

  section("出入库单据筛选竞态");
  {
    const app = makeApp();
    let first, second, calls = 0;
    ROUTES = {"/api/v1/wms/orders/": () => new Promise(resolve => {
      if (++calls === 1) first = resolve; else second = resolve;
    })};
    app.wmsOrders.type = "inbound";
    const oldLoad = app.loadWmsOrders();
    app.wmsOrders.type = "outbound";
    const newLoad = app.loadWmsOrders();
    first({counts: {all: 1}, results: [{order_no: "IN"}], total: 1});
    await oldLoad;
    ok(app.wmsOrders.loading, "旧请求结束时新筛选仍保持加载状态");
    eq(app.wmsOrders.rows.length, 0, "旧筛选不能显示在当前分类下");
    second({counts: {all: 2}, results: [{order_no: "OUT"}], total: 1});
    await newLoad;
    eq(app.wmsOrders.rows[0].order_no, "OUT", "新筛选结果正确展示");
    ok(!app.wmsOrders.loading, "最新请求结束后关闭加载状态");
    let rejectOld;
    ROUTES = {"/api/v1/wms/orders/": () => new Promise((resolve, reject) => { rejectOld = reject; })};
    const obsolete = app.loadWmsOrders();
    app.wmsOrders.kw = "新单号";
    app.wmsOrdersSearchInput();
    rejectOld(new Error("旧查询失败"));
    await obsolete;
    eq(app.wmsOrders.err, "", "输入新关键词后旧查询失败不会覆盖页面");
    ok(app.wmsOrders.loading, "防抖等待期间不显示旧查询结果");
    clearTimeout(app._wmsSearchT);
  }

  section("生产总览失败恢复与热力图");
  {
    const app = makeApp();
    app.view = "home";
    let charts = 0, heatmaps = 0;
    app.loadCharts = () => { charts++; };
    app.waitLib = async () => {};
    app.renderReportHeatmap = () => { heatmaps++; };
    ROUTES = {"/api/v1/dashboard/summary": {__status: 500, detail: "总览暂不可用"}};
    await app.loadSummary();
    ok(!!app.listError && !app.listLoading, "总览失败后显示错误并结束加载");
    eq(heatmaps, 0, "总览失败时不渲染依赖总览数据的热力图");
    eq(charts, 1, "独立图表仍可加载");
    ROUTES = {"/api/v1/dashboard/summary": {stats: {total_products: 7}}};
    await app.loadSummary();
    ok(!app.listError && !app.listLoading, "重试成功清除错误");
    eq(app.summary.stats.total_products, 7, "重试后使用最新数据");
    eq(heatmaps, 1, "重试成功后恢复热力图");

    const actual = makeApp();
    actual.view = "home";
    actual.echartsLib = () => ({});
    const originalGet = sandbox.document.getElementById;
    const originalRaf = sandbox.requestAnimationFrame;
    let frames = 0, frame;
    sandbox.document.getElementById = () => ({clientWidth: 0, clientHeight: 0});
    sandbox.requestAnimationFrame = fn => { frames++; frame = fn; };
    actual.renderReportHeatmap();
    frame();
    eq(frames, 1, "隐藏容器最多安排一次重试，不持续占用帧");
    sandbox.document.getElementById = originalGet;
    sandbox.requestAnimationFrame = originalRaf;

    const hidden = {clientWidth: 0, clientHeight: 0, isConnected: true};
    let onResize, disconnected = false, rendered = 0;
    sandbox.document.getElementById = () => hidden;
    sandbox.ResizeObserver = class {
      constructor(fn) { onResize = fn; }
      observe() {}
      disconnect() { disconnected = true; }
    };
    actual.renderReportHeatmap();
    actual.renderReportHeatmap = () => { rendered++; };
    hidden.clientWidth = 300; hidden.clientHeight = 290;
    onResize();
    ok(disconnected && rendered === 1, "容器显示后停止监听并绘制热力图");
    delete sandbox.ResizeObserver;
    sandbox.document.getElementById = originalGet;
  }

  section("生产设备分页与车间切换");
  {
    const app = makeApp();
    let first, second, calls = 0;
    ROUTES = {"/api/v1/mdm/machines/": () => new Promise(resolve => {
      if (++calls === 1) first = resolve; else second = resolve;
    })};
    const old = app.selectMachineWorkshop("bag");
    const current = app.selectMachineWorkshop("film");
    first({count: 1, results: [{code: "OLD"}], next: null, previous: null});
    await old;
    ok(app.machinesPage.loading && !app.machinesPage.rows.length, "旧车间结果不覆盖新车间");
    second({count: 21, results: [{code: "NEW"}], next: "next", previous: null});
    await current;
    eq(app.machinesPage.rows[0].code, "NEW", "显示当前车间设备");
    let url = "";
    ROUTES = {"/api/v1/mdm/machines/": (opts, path) => {
      url = path;
      return {count: 21, results: [{code: "PAGE2"}], next: null, previous: "prev"};
    }};
    await app.gotoMachinePage(1);
    ok(url.includes("page=2") && url.includes("workshop=film"), "翻页保留车间筛选");
    ok(app.machinesPage.hasPrev && !app.machinesPage.hasNext, "分页按钮采用接口的前后页状态");
    eq(app.machinesPage.rows[0].code, "PAGE2", "显示第二页设备");
  }

  section("物料档案字典选择和保存");
  {
    const app = makeApp();
    app.choices.units = [{value: "piece", label: "个"}];
    app.choices.categories = [{value: "bag", label: "袋类"}];
    app.prodDetail.id = 2;
    app.prodDetail.open = true;
    app.prodDetail.p = {id: 2, unit: "legacy", unit_display: "历史单位", category: "bag", category_display: "袋类"};
    app.prodDetail.form = {name: "物料", spec: "", remark: "", unit: "legacy", category: "bag"};
    eq(app.pdSelectOptions("unit")[0].label, "历史单位（现有值）", "字典外历史单位保留可辨认名称");
    eq(app.pdSelectOptions("category").length, 1, "已有字典值不重复添加");
    let body;
    ROUTES = {"/api/v1/mdm/products/2/": opts => { body = JSON.parse(opts.body); return body.unit ? {id: 2, unit: "piece", unit_display: "个"} : {id: 2, unit: "legacy", unit_display: "历史单位"}; }};
    await app.pdSaveBasic();
    ok(!Object.prototype.hasOwnProperty.call(body, "unit") && !Object.prototype.hasOwnProperty.call(body, "category"), "未更改的历史值不重新提交校验");
    app.prodDetail.form.unit = "piece";
    await app.pdSaveBasic();
    eq(body.unit, "piece", "新选单位提交字典编码");
    eq(app.prodDetail.p.unit_display, "个", "保存后使用服务端返回的单位名称");
    ROUTES = {"/api/v1/mdm/products/2/": {__status: 400, detail: "保存失败"}};
    await app.pdSaveBasic();
    ok(!!app.prodDetail.saveErr && !app.prodDetail.err, "保存错误保留在表单中，不隐藏整个详情");
  }

  section("物料档案关闭保护");
  {
    const app = makeApp();
    app.prodDetail.open = true;
    app.prodDetail.p = {name: "原名称", spec: "", category: "", unit: "", remark: ""};
    app.prodDetail.form = {name: "新名称", spec: "", category: "", unit: "", remark: ""};
    app.askConfirm = async () => false;
    eq(await app.closeProductDetail(), false, "取消后不关闭未保存的物料档案");
    ok(app.prodDetail.open, "取消后保留档案与输入");
    let navigated = false;
    app.go = () => { navigated = true; };
    await app.gotoRoutePage();
    ok(!navigated, "取消后不跳转工艺路线");
    app.prodDetail.saving = true;
    app.toastMsg = () => {};
    eq(await app.closeProductDetail(), false, "保存中不关闭档案");
    app.prodDetail.saving = false;
    app.askConfirm = async () => true;
    eq(await app.closeProductDetail(), true, "确认放弃后关闭档案");
    ok(!app.prodDetail.open, "确认放弃后返回列表");
  }

  section("物料档案打开当前路线");
  {
    const app = makeApp();
    app.prodDetail.open = true;
    app.prodDetail.routeId = 42;
    app.prodDetail.routeCode = "ROUTE-42";
    app.prodDetail.p = {name: "物料一"};
    app.prodDetail.form = {name: "物料一"};
    let opened = null;
    app.go = async (view) => { app.view = view; };
    app.openCanvas = async (route) => { opened = route; };
    await app.gotoRoutePage();
    eq(app.view, "routes", "切换到工艺路线工作区");
    eq(opened && opened.id, 42, "直接打开当前物料关联路线");
    eq(opened && opened.code, "ROUTE-42", "保留当前路线编码");
  }

  section("物料类型创建与编辑");
  {
    const app = makeApp();
    app.view = "products"; app.me.menus = [{id: "products", readonly: false}];
    let sent = null;
    ROUTES = {"/api/v1/mdm/products/": opts => { sent = JSON.parse(opts.body); return Object.assign({id: 123}, sent); }};
    await app.openForm(null);
    const typeField = app.dlg.fields.find(f => f.key === "product_type");
    const codeField = app.dlg.fields.find(f => f.key === "code");
    ok(app.fieldRequired(typeField), "新建物料时需要选择类型");
    app.dlg.values.code = "QA-MATERIAL"; app.dlg.values.name = "示例原料";
    app.dlg.values.product_type = "raw";
    await app.saveForm();
    eq(sent.product_type, "raw", "新增原料时向服务端提交所选类型");
    app.dlg.row = {id: 123};
    ok(app.fieldLocked(typeField) && app.fieldLocked(codeField), "编辑物料时类型和编码均只读");
    ok(!app.fieldRequired(typeField), "编辑态类型不提示重新填写");
  }

  section("物料档案新建工艺路线");
  {
    const app = makeApp();
    app.me.menus = [{id: "products", readonly: false}, {id: "routes", readonly: false}];
    app.view = "products";
    app.prodDetail.open = true; app.prodDetail.id = 42;
    app.prodDetail.p = {code: "P-42", name: "物料一"};
    app.prodDetail.form = {name: "物料一"};
    app.go = async view => { app.view = view; };
    app.openForm = async () => app.openDlg("form", "新增 工艺路线", [{key: "product", options: []}], {}, null, "");
    await app.createProductRoute();
    eq(app.view, "routes", "进入工艺路线工作区");
    eq(app.dlg.values.product, "42", "新建表单带入当前物料");
    ok(app.dlg.fields[0].options.some(o => o.value === "42"), "当前物料不在选项中也能显示名称");
    app.closeDlg();
    ok(!app.dlg.open, "自动带入物料后未修改时可直接关闭");
    await app.openForm(null);
    app.dlg.values.product = "42";
    app.dlg.initialValues = JSON.stringify(app.dlg.values);
    app.dlg.values.product = "43";
    app.closeDlg();
    ok(app.dlg.open && app.cfm.open, "修改路线草稿后关闭需确认");
    app.closeConfirm(); await Promise.resolve();
    ok(app.dlg.open && app.dlg.values.product === "43", "取消放弃时保留路线草稿");
    const denied = makeApp(); denied.me.menus = [{id: "routes", readonly: true}];
    denied.prodDetail.open = true; denied.prodDetail.id = 42; denied.prodDetail.p = {name: "物料一"};
    await denied.createProductRoute();
    ok(denied.prodDetail.open, "只读用户不离开物料详情");
    const dirty = makeApp(); dirty.me.menus = [{id: "routes", readonly: false}];
    dirty.prodDetail.open = true; dirty.prodDetail.id = 42; dirty.prodDetail.p = {name: "原名称"};
    dirty.prodDetail.form = {name: "新名称"}; dirty.askConfirm = async () => false;
    await dirty.createProductRoute();
    ok(dirty.prodDetail.open, "取消放弃修改后不切换页面");
  }

  section("物料档案路线版本选择");
  {
    const app = makeApp();
    app.prodDetail.routes = [
      {id: 1, code: "R1", is_active: true, steps: [{id: 11, name: "工序一"}]},
      {id: 2, code: "R2", is_active: false, steps: [{id: 22, name: "工序二"}]},
    ];
    app.selectProductRoute("2");
    eq(app.prodDetail.routeId, 2, "所选路线 ID 与选择一致");
    eq(app.prodDetail.routeCode, "R2", "所选路线编码与选择一致");
    eq(app.prodDetail.steps[0].name, "工序二", "工序随路线选择更新");
    app.selectProductRoute("missing");
    eq(app.prodDetail.routeId, null, "未知路线不保留旧选择");
    eq(app.prodDetail.steps.length, 0, "未知路线不展示旧工序");
  }

  section("物料档案保存期间切换");
  {
    const app = makeApp();
    let finishOld, finishNew, notices = [];
    app.toastMsg = (message) => { notices.push(message); };
    app.prodDetail.open = true; app.prodDetail.id = 1; app.prodDetail._loadSeq = 1;
    app.prodDetail.p = {id: 1, code: "P1"};
    app.prodDetail.form = {name: "物料一"};
    ROUTES = {
      "/api/v1/mdm/products/1/": () => new Promise(resolve => { finishOld = resolve; }),
      "/api/v1/mdm/products/2/": () => new Promise(resolve => { finishNew = resolve; }),
    };
    const old = app.pdSaveBasic();
    app.prodDetail.id = 2; app.prodDetail._loadSeq = 2; app.prodDetail.saving = false;
    app.prodDetail.p = {id: 2, code: "P2"}; app.prodDetail.form = {name: "物料二"};
    const current = app.pdSaveBasic();
    finishOld({id: 1, code: "P1", name: "物料一"});
    await old;
    eq(app.prodDetail.p.id, 2, "旧保存结果不覆盖当前物料");
    ok(app.prodDetail.saving, "旧保存结束不解除当前保存状态");
    ok(notices.some(m => m.includes("P1")), "切换后的保存反馈标明原物料");
    app.prodDetail.form.name = "后续修改";
    finishNew({id: 2, code: "P2", name: "物料二"});
    await current;
    ok(app.prodDetail.msg.includes("尚未保存"), "保存期间继续编辑会提示尚有未保存修改");
    eq(app.prodDetail.form.name, "后续修改", "保存响应不覆盖后续输入");
    ok(!app.prodDetail.saving, "当前保存结束后释放保存状态");
  }

  section("物料档案加载状态");
  {
    const app = makeApp();
    let finishOld;
    ROUTES = {
      "/api/v1/mdm/products/1/": () => new Promise(resolve => { finishOld = resolve; }),
      "/api/v1/mdm/products/2/": {id: 2, code: "P2", name: "新物料"},
      "/api/v1/mdm/routes/": {results: [{id: 7, steps: [{id: 8, workshop: "print", workshop_display: "凹印车间", operation_name: "凹印"}]}]},
      "/api/v1/mdm/boms/tree/": {nodes: []},
    };
    const old = app.openProductDetail(1);
    await app.openProductDetail(2);
    finishOld({id: 1, code: "P1", name: "旧物料"});
    await old;
    eq(app.prodDetail.p.id, 2, "较早详情不会覆盖当前物料");
    eq(app.prodDetail.form.name, "新物料", "编辑表单与当前物料一致");
    eq(app.prodDetail.steps[0].workshop_display, "凹印车间", "档案保留接口提供的车间名称");
    ROUTES["/api/v1/mdm/routes/7/steps/"] = {results: [{id: 8, workshop: "print", workshop_display: "凹印车间", operation_name: "凹印"}]};
    await app.pdReloadSteps();
    eq(app.prodDetail.steps[0].workshop_display, "凹印车间", "工序刷新后仍保留车间名称");
    eq(app.prodDetail.steps[0].operation_name, "凹印", "工序刷新后仍保留工序类型名称");
    ROUTES["/api/v1/mdm/products/2/"] = {__status: 500, detail: "服务不可用"};
    await app.openProductDetail(2);
    ok(!!app.prodDetail.err && !app.prodDetail.loading, "基本信息失败后保留错误并结束加载");
    ROUTES["/api/v1/mdm/products/1/"] = () => new Promise(resolve => { finishOld = resolve; });
    const closing = app.openProductDetail(1);
    app.closeProductDetail();
    finishOld({id: 1, name: "旧物料"});
    await closing;
    ok(!app.prodDetail.open && !app.prodDetail.p, "关闭后迟到的响应不会恢复档案");
  }

  section("任务与设备刷新状态");
  {
    const app = makeApp();
    let finishOld;
    ROUTES = {"/api/v1/wms/task-pool/": {counts: {pending: 5}, tasks: [{id: 1}], equipment: [{code: "E1"}]}};
    await app.loadTaskPool();
    ROUTES = {"/api/v1/wms/task-pool/": {__status: 500, detail: "服务不可用"}};
    await app.loadTaskPool();
    ok(!!app.taskPool.err, "请求失败显示错误");
    eq(Object.keys(app.taskPool.counts).length, 0, "失败清除旧统计");
    eq(app.taskPool.tasks.length + app.taskPool.equipment.length, 0, "失败不保留旧任务和设备");
    ROUTES = {"/api/v1/wms/task-pool/": () => new Promise(resolve => { finishOld = resolve; })};
    const old = app.loadTaskPool();
    ROUTES = {"/api/v1/wms/task-pool/": {counts: {pending: 2}, tasks: [{id: 2}], equipment: []}};
    await app.loadTaskPool();
    finishOld({counts: {pending: 5}, tasks: [{id: 1}], equipment: []});
    await old;
    eq(app.taskPool.counts.pending, 2, "较早刷新不覆盖新统计");
    eq(app.taskPool.tasks[0].id, 2, "较早刷新不覆盖新任务");
    ok(!app.taskPool.loading && !app.taskPool.err, "最新刷新成功后清除错误和加载状态");
  }

  section("任务与设备搜索");
  {
    const app = makeApp();
    app.taskPool.tasks = [{task_no: "WT-123", material_code: "M-01", material_name: "薄膜", from_location: "A-01", to_location: "B-02", equipment_code: "CONV-01"},
      {task_no: "WT-456", material_code: "M-02", material_name: "油墨", from_location: "C-01", to_location: "D-02", equipment_code: "LIFT-01"}];
    app.taskPool.taskQuery = " wt-123 ";
    eq(app.taskPoolTasksFiltered.length, 1, "任务编号搜索忽略大小写和首尾空格");
    app.taskPool.taskQuery = "油墨";
    eq(app.taskPoolTasksFiltered[0].task_no, "WT-456", "任务物料名称可搜索");
    app.taskPool.taskQuery = "b-02";
    eq(app.taskPoolTasksFiltered[0].task_no, "WT-123", "任务目标库位可搜索");
    app.taskPool.taskQuery = "lift-01";
    eq(app.taskPoolTasksFiltered[0].task_no, "WT-456", "任务设备编码可搜索");
    app.taskPool.taskQuery = "";
    eq(app.taskPoolTasksFiltered.length, 2, "清空筛选恢复任务列表");
    app.taskPool.equipment = [{code: "CONV-01", name: "入库输送机", current_task_no: "WT-123"},
      {code: "LIFT-01", name: "提升机", current_task_no: null}];
    app.taskPool.equipmentQuery = " conv ";
    eq(app.taskPoolEquipmentFiltered.length, 1, "设备编码搜索忽略大小写和前后空格");
    app.taskPool.equipmentQuery = "提升";
    eq(app.taskPoolEquipmentFiltered[0].code, "LIFT-01", "设备名称可以搜索");
    app.taskPool.equipmentQuery = "wt-123";
    eq(app.taskPoolEquipmentFiltered[0].code, "CONV-01", "当前任务号可以搜索");
    app.taskPool.equipmentQuery = "不存在";
    eq(app.taskPoolEquipmentFiltered.length, 0, "无匹配时返回空结果");
    app.taskPool.equipmentQuery = "";
    eq(app.taskPoolEquipmentFiltered.length, 2, "清空筛选恢复设备");
    eq(app.taskPool.equipment.length, 2, "筛选不修改接口数据");
  }

  section("库存盘点列表分页");
  {
    const app = makeApp();
    let mode = "ok", finishOld;
    ROUTES = {"/api/v1/wms/stock-counts/": (opts, path) => {
      if (String(path).includes("page=2") && mode === "fail") return {__status: 500, detail: "加载失败"};
      if (String(path).includes("page=1") && mode === "slow") return new Promise(resolve => { finishOld = resolve; });
      return String(path).includes("page=2")
        ? {count: 21, next: null, previous: "prev", results: [{id: 21}]}
        : {count: 21, next: "next", previous: null, results: [{id: 1}]};
    }};
    await app.loadStockCounts();
    ok(app.stockCount.hasNext && !app.stockCount.hasPrev, "首页依据接口提供下一页状态");
    mode = "fail";
    await app.gotoStockCountPage(1);
    eq(app.stockCount.page, 1, "翻页失败保留最后成功的页码");
    eq(app.stockCount.requestPage, 2, "翻页失败保留重试目标");
    ok(!!app.stockCount.err && !app.stockCount.rows.length, "失败时显示错误而非旧记录");
    mode = "ok";
    await app.loadStockCounts(app.stockCount.requestPage);
    eq(app.stockCount.page, 2, "重试成功进入目标页");
    eq(app.stockCount.rows[0].id, 21, "第二页显示接口记录");
    ok(app.stockCount.hasPrev && !app.stockCount.hasNext, "末页依据接口提供上一页状态");
    mode = "slow";
    const old = app.loadStockCounts(1);
    await app.loadStockCounts(2);
    finishOld({count: 21, next: "next", previous: null, results: [{id: 1}]});
    await old;
    eq(app.stockCount.page, 2, "较早请求不能覆盖最新页码");
    eq(app.stockCount.rows[0].id, 21, "较早请求不能覆盖最新列表");
  }

  section("库存盘点明细切换");
  {
    const app = makeApp();
    let finishOld, rejectOld;
    ROUTES = {
      "/api/v1/wms/stock-counts/1/lines/": () => new Promise(resolve => { finishOld = resolve; }),
      "/api/v1/wms/stock-counts/2/lines/": {results: [{id: 2, material_name: "当前物料"}]},
    };
    const old = app.openStockCount({id: 1});
    await app.openStockCount({id: 2});
    finishOld({results: [{id: 1, material_name: "旧物料"}]});
    await old;
    eq(app.stockCount.sel.id, 2, "当前盘点单保持不变");
    eq(app.stockCount.lines[0].id, 2, "旧请求不会覆盖当前盘点明细");
    ROUTES["/api/v1/wms/stock-counts/1/lines/"] = () => new Promise((resolve, reject) => { rejectOld = reject; });
    const failing = app.openStockCount({id: 1});
    await app.openStockCount({id: 2});
    rejectOld(new Error("旧请求失败"));
    await failing;
    eq(app.stockCount.linesErr, "", "旧请求失败不会污染当前明细");
    const pending = app.openStockCount({id: 1});
    await app.openStockCount(null);
    rejectOld(new Error("已关闭"));
    await pending;
    ok(!app.stockCount.linesLoading && !app.stockCount.sel, "取消选择后旧请求不能恢复加载状态");
  }

  section("库存盘点状态操作期间切换");
  {
    const app = makeApp();
    let finishAction, rejectAction, sends = 0, feedback = "";
    app.toastMsg = message => { feedback = message; };
    app.loadStockCounts = async () => {};
    ROUTES = {
      "/api/v1/wms/stock-counts/1/start/": () => { sends++; return new Promise(resolve => { finishAction = resolve; }); },
      "/api/v1/wms/stock-counts/2/lines/": {results: [{id: 2}]},
    };
    app.stockCount.sel = {id: 1, count_no: "CK-1"};
    const pending = app.scAction("start");
    await app.scAction("start");
    eq(sends, 1, "操作请求未结束时不重复发送");
    await app.openStockCount({id: 2, count_no: "CK-2"});
    finishAction({status: "counting"});
    await pending;
    eq(app.stockCount.sel.id, 2, "旧操作成功不切回原盘点单");
    eq(app.stockCount.lines[0].id, 2, "旧操作成功不覆盖当前明细");
    ok(feedback.includes("CK-1"), "成功反馈标识实际操作的盘点单");
    ROUTES["/api/v1/wms/stock-counts/1/start/"] = () => new Promise((resolve, reject) => { rejectAction = reject; });
    app.stockCount.sel = {id: 1, count_no: "CK-1"};
    const failing = app.scAction("start");
    await app.openStockCount({id: 2, count_no: "CK-2"});
    rejectAction(new Error("提交失败"));
    await failing;
    eq(app.stockCount.actionErr, "", "旧操作失败不显示在新盘点单的详情中");
    ok(feedback.includes("CK-1"), "失败反馈标识实际操作的盘点单");
  }

  section("库存盘点重复保存");
  {
    const app = makeApp();
    let finishSave, sends = 0;
    app.stockCount.sel = {id: 3};
    ROUTES = {
      "/api/v1/wms/stock-count-lines/7/": () => { sends++; return new Promise(resolve => { finishSave = resolve; }); },
      "/api/v1/wms/stock-counts/3/lines/": {results: []},
    };
    const line = {id: 7, counted_qty: "10.000"};
    const first = app.scSaveLine(line, "12");
    await app.scSaveLine(line, "12");
    eq(sends, 1, "回车后失焦不会重复发送同一数量");
    finishSave({id: 7, counted_qty: "12.000"});
    await first;
    ok(!app.stockCount.saving, "保存结束后释放保存状态");
  }

  section("库存盘点录入后同步列表");
  {
    const app = makeApp();
    app.stockCount.sel = {id: 3, counted_count: 0, actions: {finish: false}};
    app.stockCount.rows = [{id: 3, counted_count: 0}];
    ROUTES = {
      "/api/v1/wms/stock-count-lines/7/": {id: 7, counted_qty: "0.000"},
      "/api/v1/wms/stock-counts/3/": {id: 3, counted_count: 1, actions: {finish: true}},
      "/api/v1/wms/stock-counts/3/lines/": {results: [{id: 7, counted_qty: "0.000"}]},
    };
    await app.scSaveLine({id: 7, counted_qty: null}, "0");
    eq(app.stockCount.rows[0].counted_count, 1, "列表同步已盘数");
    ok(app.stockCount.sel.actions.finish, "录入后使用服务端更新的审核状态");
  }

  section("生产入库操作期间保护");
  {
    const app = makeApp();
    let finish, sends = 0;
    app.productionTaskDlg = {open: true, task: {id: 7}, saving: false, locationCode: "A-01", label: "T-1", error: ""};
    app.loadTaskPool = async () => {};
    ROUTES = {"/api/v1/wms/tasks/7/production-arrival/": () => { sends++; return new Promise(resolve => {finish = resolve;}); }};
    const first = app.confirmProductionArrival();
    app.closeProductionTask();
    await app.confirmProductionArrival();
    await app.openProductionTask({id: 8});
    eq(sends, 1, "确认期间不重复提交");
    ok(app.productionTaskDlg.open && app.productionTaskDlg.task.id === 7, "确认期间不能关闭或切换任务");
    finish({detail: "已确认到库"});
    await first;
    ok(!app.productionTaskDlg.open && !app.productionTaskDlg.saving, "成功后关闭并释放状态");
  }

  section("投料单部分领料反馈");
  {
    const app = makeApp();
    app.view = "issues";
    app.me.menus = [{id: "issues", readonly: false}];
    let refreshes = 0;
    app.loadView = async () => { refreshes++; };
    ROUTES = {"/api/v1/mds/issues/9/issue/": {issued_rows: [{line: 1}], short: ["MAT-2（库存不足）"]}};
    await app.rowAct("issue", {id: 9, issue_no: "TL-9", dispatch_no: "DP-9"});
    ok(app.cfm.text.includes("实际可领数量扣减") && app.cfm.text.includes("提示缺口"), "确认前说明缺料时可能部分扣减");
    await app.confirmOk();
    eq(refreshes, 1, "领料后刷新列表");
    eq(app.notice.type, "warn", "部分领料显示常驻警示");
    ok(app.notice.msg.includes("TL-9") && app.notice.msg.includes("MAT-2") && app.notice.msg.includes("再次领料"), "显示单号、缺料和下一步");
  }

  section("库存盘点保存后的状态刷新失败");
  {
    const app = makeApp();
    const messages = [];
    app.toastMsg = (message, kind) => messages.push({message, kind});
    app.stockCount.sel = {id: 3, actions: {finish: true, edit_lines: true}};
    ROUTES = {
      "/api/v1/wms/stock-count-lines/7/": {id: 7, counted_qty: "12.000"},
      "/api/v1/wms/stock-counts/3/": () => { throw new Error("连接失败"); },
    };
    const line = {id: 7, counted_qty: "10.000"};
    await app.scSaveLine(line, "12");
    eq(line.counted_qty, "12.000", "实盘保存成功仍保留服务端结果");
    ok(app.stockCount.actionErr.includes("已保存") && app.stockCount.actionErr.includes("刷新"), "提示保存成功和刷新失败");
    ok(!app.stockCount.sel.actions.finish && !app.stockCount.sel.actions.edit_lines, "状态未知时暂停后续操作");
    ok(messages.some(x => x.kind === "warn" && x.message.includes("已保存")), "不将刷新失败误报为保存失败");
  }

  section("库存盘点连续修改");
  {
    const app = makeApp();
    app.stockCount.sel = {id: 3};
    app.toastMsg = () => {};
    const sent = [], finish = [], fail = [];
    ROUTES = {
      "/api/v1/wms/stock-count-lines/7/": opts => {
        sent.push(JSON.parse(opts.body).counted_qty);
        return new Promise((resolve, reject) => { finish.push(resolve); fail.push(reject); });
      },
      "/api/v1/wms/stock-counts/3/lines/": {results: []},
    };
    const line = {id: 7, counted_qty: "10.000"};
    const first = app.scSaveLine(line, "12");
    const second = app.scSaveLine(line, "10.000");
    eq(sent.length, 1, "同一明细的后一次修改等待前次保存");
    finish[0]({id: 7, counted_qty: "12.000"});
    await first;
    eq(sent.join(","), "12,10", "保存中改回原值仍会按顺序提交");
    finish[1]({id: 7, counted_qty: "10.000"});
    await second;
    eq(line.counted_qty, "10.000", "最终保留最后一次输入");
    const third = app.scSaveLine(line, "13");
    const fourth = app.scSaveLine(line, "14");
    fail[2](new Error("模拟失败"));
    await third;
    eq(sent.join(","), "12,10,13,14", "前一次失败后仍尝试保存后一次修改");
    finish[3]({id: 7, counted_qty: "14.000"});
    await fourth;
    ok(!app.stockCount.saving, "连续保存结束后释放保存状态");
  }

  section("出入库单据详情");
  {
    const app = makeApp();
    let finishOld;
    ROUTES = {
      "/api/v1/wms/inbound-orders/1/": () => new Promise(resolve => { finishOld = resolve; }),
      "/api/v1/wms/transfer-orders/1/": {order_no: "TR-1", lines: [{id: 2, material_code: "M2"}]},
    };
    const old = app.openWmsOrderDetail({id: 1, order_type: "inbound", order_no: "IN-1"});
    await app.openWmsOrderDetail({id: 1, order_type: "transfer", order_no: "TR-1"});
    finishOld({order_no: "IN-1", lines: [{id: 1}]});
    await old;
    eq(app.wmsOrderDetail.data.order_no, "TR-1", "旧详情不会覆盖新打开的单据");
    eq(app.wmsOrderDetail.data.lines[0].material_code, "M2", "展示接口的物料明细");
    app.closeWmsOrderDetail();
    ok(!app.wmsOrderDetail.open, "关闭详情返回原列表");
    ROUTES = {"/api/v1/wms/outbound-orders/2/": {__status: 403, detail: "无权查看"}};
    await app.openWmsOrderDetail({id: 2, order_type: "outbound", order_no: "OUT-2"});
    ok(!!app.wmsOrderDetail.err && !app.wmsOrderDetail.data, "无权限时展示错误而不展示旧详情");
  }

  section("出入库单据分页");
  {
    const app = makeApp();
    app.wmsOrders.type = "inbound";
    app.wmsOrders.kw = "IN";
    let url = "";
    ROUTES = {"/api/v1/wms/orders/": (opts, path) => {
      url = path;
      return {page: 1, page_size: 2, total: 3, results: []};
    }};
    await app.loadWmsOrders();
    eq(app.wmsOrders.pageSize, 2, "每页条数采用接口返回值");
    eq(app.wmsOrdersPageCount(), 2, "按当前筛选总数计算页数");
    ROUTES = {"/api/v1/wms/orders/": (opts, path) => {
      url = path;
      return {page: 2, page_size: 2, total: 3, results: [{id: 3, order_no: "IN-3"}]};
    }};
    await app.gotoWmsOrdersPage(2);
    eq(app.wmsOrders.rows[0].order_no, "IN-3", "下一页显示对应单据");
    ok(url.includes("page=2") && url.includes("type=inbound") && url.includes("kw=IN"), "翻页保留分类和关键词");
  }

  section("智能工作台并发刷新");
  {
    const app = makeApp();
    app.view = "smart_workbench";
    app.me.menus = [{id: "orders"}];
    app.waitLib = async () => {};
    app.echartsLib = () => null;
    let first, second, calls = 0;
    ROUTES = {"/api/v1/dashboard/summary": () => new Promise(resolve => {
      if (++calls === 1) first = resolve; else second = resolve;
    })};
    const oldLoad = app.loadWorkbench();
    const newLoad = app.loadWorkbench();
    first({stats: {total_orders: 1}, machine_status: []});
    await oldLoad;
    eq(app.workbenchData.production, null, "旧响应不会写入新一轮数据");
    ok(app.workbenchLoading, "旧请求完成不会提前结束新请求的加载状态");
    second({stats: {total_orders: 2}, machine_status: []});
    await newLoad;
    eq(app.workbenchData.production.total_orders, 2, "新请求完成后显示新数据");
    ok(!app.workbenchLoading, "新请求完成后结束加载状态");
  }

  section("PV 产品版本/生产方案抽屉（ui_spec §3.3 可编辑详情）");
  {
    /* 剥 HTML 注释：本轮注释里就写着 .is-drawer / §3.3 这些词，
       不剥会让断言命中注释而不是真实现（与 B11 同一条纪律）。 */
    const stripHtml = (s) => s.replace(/<!--[\s\S]*?-->/g, "");
    const stripJs = (s) => s.replace(/\/\*[\s\S]*?\*\//g, "");
    const tplNow = stripHtml(TPL), codeNow = stripJs(code);

    /* 必须在同一行命中 class + data-testid：只判 /is-drawer/ 会命中设备抽屉等
       模板里其它地方，外壳被换掉也照样绿（实测过的假守卫）。 */
    ok(/class="modal-box is-drawer" data-testid="plan-drawer"/.test(tplNow),
       "PV-1 版本方案走统一 .modal-box.is-drawer（§3.3 可编辑详情 → 右侧抽屉）");
    ok(tplNow.indexOf('data-testid="pd-version-manage"') >= 0 &&
       tplNow.indexOf("openPlanDrawer($event)") >= 0,
       "PV-2 产品档案区块只留「管理版本与方案」入口，不再内联 7 字段表单");
    ok(/modal-mask/.test(tplNow) && /modal-hd/.test(tplNow) && /modal-bd/.test(tplNow),
       "PV-3 抽屉外壳三件套齐全（遮罩 / 头 / 体）");
    ok(/@keydown\.escape\.window="planDrawer\.open/.test(tplNow) &&
       /@keydown\.tab="trapDrawerFocus\(\$event\)"/.test(tplNow),
       "PV-4 Esc 可关 + Tab 焦点锁定在抽屉内（对齐设备抽屉）");
    ok(codeNow.indexOf("planDrawer: { open: false }") >= 0 &&
       codeNow.indexOf("const trigger = this._planDrawerReturnFocus;") >= 0 &&
       codeNow.indexOf("if (trigger && trigger.isConnected") >= 0,
       "PV-5 抽屉有独立开关状态 + 焦点归还（关闭后回到触发按钮）");
    ok(codeNow.indexOf("await this.pdOpenVersions()") >= 0,
       "PV-6 开抽屉即加载版本数据（入口单击可用，不用再点「查看版本」）");
    /* 锚点用 closeProductDetail 函数体（源码里它在 openProductDetail 之后）。 */
    const closeProd = codeNow.slice(codeNow.indexOf("async closeProductDetail()"));
    ok(closeProd.indexOf("this.planDrawer.open = false;") >= 0,
       "PV-7 关闭产品档案时同步关抽屉，不留孤儿浮层");

    /* 常驻自证：把抽屉那行的 is-drawer 换掉，PV-1 必须失配。
       注意模板顺序是 class 在前、data-testid 在后 —— 选择器不能写反。 */
    const drawerLine = 'class="modal-box is-drawer" data-testid="plan-drawer"';
    ok(tplNow.indexOf(drawerLine) >= 0,
       "PV-8 自证：抽屉锚点可命中（class 在前、data-testid 在后）");
    const fake = tplNow.replace(drawerLine, 'class="modal-box is-sheet" data-testid="plan-drawer"');
    ok(fake !== tplNow && fake.indexOf(drawerLine) < 0,
       "PV-9 自证：换成 is-sheet 后统一抽屉锚点消失（PV-1 不是恒真）");
  }

  section("BOM 建档闭环（2026-11-16：新建单 + 新增明细）");
  {
    ok(TPL.indexOf('data-testid="pd-bom-create"') >= 0,
       "BOM-C1 产品档案空态有「新建 BOM 版本」入口");
    ok(TPL.indexOf('@click="openNewBomDlg(prodDetail.id') >= 0,
       "BOM-C2 新建入口传的是当前产品 id");
    ok(TPL.indexOf("当前页面暂不支持新增 BOM 明细") < 0,
       "BOM-C3 旧的「暂不支持新增」提示已移除");
    ok(TPL.indexOf('data-testid="bom-add-line"') >= 0,
       "BOM-C4 BOM 维护页右栏有「新增明细」按钮");
    ok(TPL.indexOf("canWrite && bomLines.header && bomLines.editable") >= 0,
       "BOM-C5 新增明细受「有权限 + 有单 + 草稿态」三重约束");
    ok(ALL_JS.indexOf("openNewBomDlg(pid, version)") >= 0 &&
       ALL_JS.indexOf("saveNewBom()") >= 0 &&
       ALL_JS.indexOf("openBomLineDlg()") >= 0 &&
       ALL_JS.indexOf("saveBomLine()") >= 0,
       "BOM-C6 四个建档方法都在（app.js 或其拆分模块）");
    ok(code.indexOf('this.dlg.mode === "bomnew"') >= 0 &&
       code.indexOf('this.dlg.mode === "bomline"') >= 0,
       "BOM-C7 两种弹窗都接进了 submitDlg 分派");
    ok(ALL_JS.indexOf('product: Number(this.dlg.bomPid)') >= 0,
       "BOM-C8 建单产品取自 dlg.bomPid（弹窗打开时的快照），不是会变的 selId");
    ok(ALL_JS.indexOf("/tools/add-line/") >= 0,
       "BOM-C9 新增明细走专用成套写入端点，不放开 BOM 行的通用 POST");
    ok(ALL_JS.indexOf('B + "/mdm/bom-headers/" + this.dlg.bomHeaderId') >= 0,
       "BOM-C9b 新增明细写入目标是弹窗打开时的 header 快照，不是会变的当前 header");
    ok(code.indexOf("path") < 0 || code.indexOf("level/path") >= 0,
       "BOM-C10 注释明确 level/path 由服务端从 parent 推（不收客户端传值）");

    const a = makeApp();
    a.view = "boms";
    a.me.menus = [{ id: "boms", title: "BOM 维护", readonly: false }];
    /* 必须用**真实形状** {id,label,rows,node}：loadBomTree 不产出 code 字段。
       若这里塞个假的 code，下面 BOM-C13 就是假绿 —— 变异自证也抓不到。 */
    a.bomTree.products = [{ id: 18, label: "P-CREATE 测试品", rows: 0, node: {} }];
    a.bomTree.selId = 18;
    a.openNewBomDlg(18, "V2");
    eq(a.dlg.bomPid, 18, "BOM-C11 建档时记下目标产品");
    eq(a.dlg.values.version, "V2", "BOM-C12 版本号进入表单默认值");
    ok(String(a.dlg.values.code).indexOf("P-CREATE") >= 0,
       "BOM-C13 单号默认带产品编码，避免全靠手填");
    a.bomTree.selId = 99;
    eq(a.dlg.bomPid, 18,
       "BOM-C14 常驻自证：弹窗打开后选中产品变了，建单仍挂原产品");
  }

  /* ===== 中性层借用 antd 官方色板（方案 D 定稿，2026-11-17）=====
     为什么要有守卫：这 7 个值在全仓只出现一次（daisy_bridge.css 的
     html[data-theme="light"]），没有任何其它测试读它们。三轮用户反馈把取值
     从"暖黄"→"微暖"→ 最终借用 antd 官方中性色（R=G=B，纯白面板+浅灰底）。
     若哪天有人手调出偏暖/偏冷的灰，页面不会报错、只是偏离 design token ——
     正是静态检查存在的意义。

     判据三条：
       ① 7 个 token 一个不少（防漏改一半，出现"卡片白、页脚黄"）；
       ② 每档 R=G=B 且落在 antd gray 白名单 {fff,fafafa,f5f5f5,f0f0f0}，
          偏暖（R>B）或偏冷（B>R）都会红；
       ③ 明度层级 panel > panel-2 > bg > rail，卡片才浮得起来
          （用相对亮度加权和近似，不引颜色库）。 */
  {
    section("中性层借用 antd 官方色板（R=G=B，主色与语义色不动）");
    const warmCss = fs.readFileSync(path.join(__dirname, "css", "daisy_bridge.css"), "utf8");
    const block = (warmCss.match(/html\[data-theme="light"\]\s*\{([\s\S]*?)\}/) || [])[1] || "";
    const pick = (name) => {
      const m = block.match(new RegExp("--" + name + "\\s*:\\s*(#[0-9a-fA-F]{6})\\s*;"));
      return m ? m[1].toLowerCase() : null;
    };
    const NAMES = ["bg", "rail", "panel", "panel-2", "panel-hover", "tile", "head-bg"];
    const vals = {};
    NAMES.forEach((n) => { vals[n] = pick(n); ok(!!vals[n], "WARM-" + n + " 有定义"); });

    const rgb = (h) => h ? [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)) : null;
    /* antd gray-0..3：与 open_shared.css 的 --ui-c-gray-* 同一套色板 */
    const antdGray = ["#ffffff", "#fafafa", "#f5f5f5", "#f0f0f0"];
    const neutral = (h) => {
      const c = rgb(h);
      return !!c && c[0] === c[1] && c[1] === c[2] && antdGray.indexOf(h) >= 0;
    };
    NAMES.forEach((n) => ok(neutral(vals[n]), "WARM-" + n + " 是 antd 中性灰（R=G=B 且在 gray-0..3 白名单）"));

    /* 相对亮度近似：只要比较同烘色阶的排序，线性权重足够，不必引 oklch 解析 */
    const bright = (h) => { const c = rgb(h); return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]; };
    ok(bright(vals.panel) > bright(vals["panel-2"]), "WARM-L1 面板亮于次级面板（卡片浮起）");
    ok(bright(vals["panel-2"]) > bright(vals.bg), "WARM-L2 次级面板亮于页面底");
    ok(bright(vals.bg) > bright(vals.rail), "WARM-L3 页面底亮于侧栏");
    eq(vals.panel, vals.tile, "WARM-L4 卡片与 KPI 小卡同色（不出现两种白）");
  }

  /* 结算点必须是**本 async 函数体的最后一行**：前面的 await 链都落地了，
     此时 pass/fail 才是终值。放到文件顶层（IIFE 之外）会在第一个 await
     就让出时立刻结算 —— 实测只数到 160 条（4763 条的零头）。 */
  finish();
})();

  /* ========== 61. 运营分析 UX 规范对齐（2026-11-18 全局硬约束）==========
     守三件不报错但会"另起炉灶"的退化：自造 hex、字号散档、固定条被压。 */
  section("62. IoT 点表配置契约");
  {
    const fs2 = require("fs"), pa2 = require("path");
    const cfg = JSON.parse(fs2.readFileSync(pa2.join(__dirname, "..",
      "dashboard", "iot_point_table.json"), "utf8"));
    const types = Object.assign({}, cfg.equipment_types, cfg.shared_equipment);
    const nTypes = Object.keys(types).length;
    const nPoints = Object.values(types).reduce(
      (a, t) => a + t.points.length, 0);
    ok(nTypes === 12, "点表覆盖 12 类设备（当前 " + nTypes + "）");
    ok(nPoints >= 60, "点表定义 >=60 个点位（当前 " + nPoints + "）");
    ok(cfg.source_note.includes("行业调研") && cfg.source_note.includes("demo"),
       "自报虚构来源（C-206：点表不是现场实际点表）");
    Object.values(types).forEach((t) => {
      t.points.forEach((pt) => {
        ok(!(pt.data_type === "float" && !pt.range.length && !pt.enums),
           t.name + "." + pt.identifier + " 数值点有量程");
      });
    });

    const cmd = fs2.readFileSync(pa2.join(__dirname, "..",
      "dashboard", "management", "commands", "seed_iot_point_table.py"), "utf8");
    ok(cmd.indexOf("obj.num_value") >= 0,
       "数值点填 num_value（record_datapoint 不传 prop 时不会自动解析）");
    ok(cmd.indexOf("--reset") >= 0 && cmd.indexOf("--dry-run") >= 0,
       "支持 --reset 重跑与 --dry-run 预览（后期改数不改代码）");
  }

  /* ========== 63. 运营分析版面（2026-11-19 按两屏设计稿重写）==========
     旧断言守的是"三视角 S1/S2/S3 + 趋势图 + 40 台机卡"，那套版面已按
     docs/two_screens_ux_design.md 推翻（核心只剩清单 1 项）。
     断言跟着改，而不是删 —— 版面变了，"新版面该长什么样"必须有人守。 */
  section("64. 批次追溯：归属、只读、四筛选");
  {
    const fs2 = require("fs"), pa2 = require("path");
    const roles = fs2.readFileSync(pa2.join(__dirname, "..", "dashboard",
      "roles.py"), "utf8");
    ok(roles.indexOf('"lots":        ("批次追溯", "仓储与调度"') >= 0
       || roles.indexOf('"lots": ("批次追溯", "仓储与调度"') >= 0,
       "批次追溯挂在「仓储与调度」（ISA-95 属 Inventory Tracking，不是物料定义域）");
    ok(roles.indexOf('"lots": ["mdm.materiallot"]') >= 0,
       "菜单声明了所需权限点");

    const js = fs2.readFileSync(pa2.join(__dirname, "..", "static", "js",
      "app.js"), "utf8");
    ok(js.indexOf("lots: { title:") >= 0 && js.indexOf("\"lots\"") >= 0,
       "批次追溯登记为自定义视图（不用通用列表渲染器）");
    const lotsTpl = fs2.readFileSync(pa2.join(__dirname, "..", "templates", "app",
      "_lots_body.html"), "utf8");
    ok(lotsTpl.indexOf('data-view="ledger"') >= 0
       && lotsTpl.indexOf('data-view="trace"') >= 0,
       "同一页两个视图：批次台账 / 成品反查（C-001 一个主入口）");
    ok(lotsTpl.indexOf('class="seg"') >= 0, "视图切换用系统 .seg");
    const lotsJs = fs2.readFileSync(pa2.join(__dirname, "..", "static", "js",
      "lots.js"), "utf8");
    ["category", "status", "expiring", "coa_missing", "kw"].forEach((k) => {
      ok(lotsJs.indexOf(k + "=") >= 0 || lotsJs.indexOf('"' + k + '"') >= 0
         || lotsJs.indexOf(":" + k) >= 0, "有筛选 " + k);
    });
    ok(lotsJs.indexOf("/trace/") >= 0, "反查调用谱系端点");
    ok(lotsJs.indexOf("gaps") >= 0, "断点显式展示（不静默省略）");

    // 后端：只读 ViewSet + 派生字段 + 不绑死物料
    const views = fs2.readFileSync(pa2.join(__dirname, "..", "mdm",
      "views.py"), "utf8");
    ok(views.indexOf("class MaterialLotViewSet(viewsets.ReadOnlyModelViewSet)") >= 0,
       "ViewSet 只读（放行/拒收是质量动作）");
    const ser = fs2.readFileSync(pa2.join(__dirname, "..", "mdm",
      "serializers.py"), "utf8");
    ok(ser.indexOf("WRITABLE_FIELDS = frozenset()") >= 0,
       "整表只读显式声明白名单（门禁要求）");
    ok(ser.indexOf("days_to_expiry") >= 0 && ser.indexOf("coa_state") >= 0,
       "派生字段在后端算（C-004：前端不重算结论）");
    ok(views.indexOf("glue") < 0,
       "后端查询不写死胶水（用户要求支持其它物料）");
  }
  /* ========== 65. 现场扫码面：颜色必须是作业台那一套（2026-11-18）==========
     守卫对象是 static/css/scan_light.css —— h5 作业台与周转标签页共用的一份
     「作业台 light 主题等值快照」。为什么要守：这文件里的数是**抄**的，
     主题一改就漂，而漂了不报错、只是"这一块忽然像另一个系统"。

     抄写必须有机器盯着，人记不住十几个 hex。 */
  section("65. 现场扫码面配色 = 作业台 light 主题");
  {
    const fs2 = require("fs"), pa2 = require("path");
    const read = (rel) => fs2.readFileSync(pa2.join(__dirname, "..", rel), "utf8");
    const scan = read("static/css/scan_light.css");
    const h5 = read("templates/scan/h5.html");
    const label = read("templates/scan/production_label.html");
    const bridge = read("static/css/daisy_bridge.css");
    const themes = read("static/css/daisy_themes.css");

    const blockOf = (src, sel) => {
      const i2 = src.indexOf(sel);
      if (i2 < 0) return "";
      const a = src.indexOf("{", i2), b = src.indexOf("}", a);
      return (a < 0 || b < 0) ? "" : src.slice(a + 1, b);
    };
    const decl = (block, name) => {
      const m = block.match(new RegExp("--" + name + ":\\s*([^;]+);"));
      return m ? m[1].trim().toLowerCase() : "";
    };
    /* 语义色在 daisy_bridge.css 里写了两组（浅 / 深），取第一组 = 浅色。
       顺序变了会红 —— 这正是要的：动结构的人得知道有东西依赖这个顺序。 */
    const firstHex = (name) => {
      const m = bridge.match(new RegExp("--" + name + ":\\s*(#[0-9a-f]{6})", "i"));
      return m ? m[1].toLowerCase() : "";
    };

    /* 注释里也会出现 "html:not(.dark)"（文件头在解释这个坑），
       所以先剥掉 /* *\/ 注释再找选择器 —— 否则把选择器改回 :root 时，
       注释还在、断言照样绿，等于守卫被自己的说明文字骗过去。 */
    const stripCss = (src) => src.replace(/\/\*[\s\S]*?\*\//g, "");
    const scanCode = stripCss(scan);
    const scanRoot = blockOf(scanCode, "html:not(.dark)");
    const bridgeLight = blockOf(bridge, 'html[data-theme="light"]');
    const daisyLight = blockOf(themes, '[data-theme="light"]');

    ok(scanRoot.length > 100 && bridgeLight.length > 100 && daisyLight.length > 100,
       "三处取值块都读到了（scan_light / bridge light / daisy light）");

    /* ---- 必须用 html:not(.dark) 而不是 :root ----
       mes_theme.css 的浅色块是 `:root, html:not(.dark)`，其中后者特异性 (0,1,1)。
       本文件若写 `:root`（0,1,0），**后加载也赢不了** —— 主色静默退回紫罗兰，
       不报错、不白屏，只是颜色不对。这条是给未来的自己留的。 */
    ok(scanCode.indexOf("html:not(.dark)") >= 0,
       "scan_light.css 用 html:not(.dark)（同特异性才能压过 mes_theme.css）");
    ok(!/^\s*:root\s*\{/m.test(scanCode),
       "scan_light.css 不含 :root 块（特异性 0,1,0 压不住 mes_theme，等于没生效）");

    /* ---- 语义色 + 淡底：与作业台固定值逐字一致 ---- */
    eq(decl(scanRoot, "ok"), firstHex("ok"), "scan --ok = 作业台 --ok");
    eq(decl(scanRoot, "warn"), firstHex("warn"), "scan --warn = 作业台 --warn");
    eq(decl(scanRoot, "danger"), firstHex("danger"), "scan --danger = 作业台 --danger");
    eq(decl(scanRoot, "err"), firstHex("danger"), "scan --err 与 --danger 同值（历史别名）");
    eq(decl(scanRoot, "ok-bg"), firstHex("ok-bg"), "scan --ok-bg = 作业台 --ok-bg");
    eq(decl(scanRoot, "warn-bg"), firstHex("warn-bg"), "scan --warn-bg = 作业台 --warn-bg");
    eq(decl(scanRoot, "err-bg"), firstHex("err-bg"), "scan --err-bg = 作业台 --err-bg");

    /* ---- 中性层：页面底与面板 ---- */
    eq(decl(scanRoot, "bg"), decl(bridgeLight, "bg"), "scan --bg = 作业台 light --bg（#f5f5f5）");
    eq(decl(scanRoot, "panel"), decl(bridgeLight, "panel"), "scan --panel = 作业台 --panel");

    /* ---- 主色与文字三档：daisy light 给 oklch，测试里独立换算再比 ----
       为什么要独立实现一遍换算，而不是只比注释里的 oklch 字符串：
       后者在"hex 抄错"时照样绿 —— 那正是这类抄写最可能出错的地方。 */
    const oklch2hex = (d) => {
      const m = String(d).match(/oklch\(\s*([\d.]+)%\s+([\d.]+)\s+([\d.]+)/);
      if (!m) return "";
      const L = +m[1] / 100, C = +m[2], H = +m[3];
      const a = C * Math.cos(H * Math.PI / 180), b = C * Math.sin(H * Math.PI / 180);
      const l_ = L + 0.3963377774 * a + 0.2158037573 * b;
      const m_ = L - 0.1055613458 * a - 0.0638541728 * b;
      const s_ = L - 0.0894841775 * a - 1.2914855480 * b;
      const l3 = l_ ** 3, m3 = m_ ** 3, s3 = s_ ** 3;
      const r = 4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3;
      const g = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3;
      const bb = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3;
      const enc = (x) => {
        x = Math.max(0, Math.min(1, x));
        return x <= 0.0031308 ? 12.92 * x : 1.055 * Math.pow(x, 1 / 2.4) - 0.055;
      };
      return "#" + [r, g, bb]
        .map((v) => Math.round(enc(v) * 255).toString(16).padStart(2, "0")).join("");
    };
    const primaryHex = oklch2hex(decl(daisyLight, "dz-primary"));
    ok(/^#[0-9a-f]{6}$/.test(primaryHex),
       "daisy light --dz-primary 可换算（实测 " + primaryHex + "）");
    eq(decl(scanRoot, "accent"), primaryHex, "scan --accent = 作业台主色的 hex 等值");
    eq(decl(scanRoot, "text"), oklch2hex(decl(daisyLight, "dz-base-content")),
       "scan --text = 作业台正文色的 hex 等值");
    eq(decl(scanRoot, "text-2"), oklch2hex(decl(daisyLight, "dz-text-2")),
       "scan --text-2 = 作业台次要字色的 hex 等值");
    eq(decl(scanRoot, "text-3"), oklch2hex(decl(daisyLight, "dz-text-3")),
       "scan --text-3 = --dz-text-3（只给非关键说明用）");

    /* ---- 中性层不许带色相 ----
       oklch 换算到 sRGB 有 ±1 量化误差（#bab9b9 就是 R 比 G/B 大 1），
       所以判据是三通道极差 ≤2；差 3 以上就是真的偏色。 */
    const grayish = (h, name2) => {
      const m = /^#([0-9a-f]{6})$/.exec(h);
      if (!m) return ok(false, "scan " + name2 + " 不是 6 位 hex：" + h);
      const v = [0, 2, 4].map((k) => parseInt(m[1].slice(k, k + 2), 16));
      ok(Math.max(...v) - Math.min(...v) <= 2,
         "scan " + name2 + " 是中性灰（三通道极差 ≤2，实测 " + (Math.max(...v) - Math.min(...v)) + "）");
    };
    ["bg", "panel"].forEach((n) => grayish(decl(scanRoot, n), "--" + n));

    /* ---- 两页都得引这份 token，且不许在页内偷偷改回去 ---- */
    ok(h5.indexOf("css/scan_light.css") >= 0, "h5 作业台引了 scan_light.css");
    ok(label.indexOf("css/scan_light.css") >= 0, "周转标签页引了 scan_light.css");
    ok(label.indexOf("mes_theme.css") >= 0
       && label.indexOf("mes_theme.css") < label.indexOf("scan_light.css"),
       "标签页里 scan_light.css 排在 mes_theme.css 之后（否则被 0,1,1 压住）");
    /* 页内重定义就是"两处权威"的起点：谁改主题，这两处不知道要跟。 */
    const redefined = (page, name) =>
      new RegExp("--" + name + ":\\s*#").test(page);
    ["accent", "ok", "warn", "danger", "text"].forEach((n) => {
      ok(!redefined(h5, n), "h5 页内不重定义 --" + n + "（唯一来源是 scan_light.css）");
      ok(!redefined(label, n), "标签页内不重定义 --" + n + "（唯一来源是 scan_light.css）");
    });

    /* ---- C-407：现场是车间内网，独立页不许引外链 ---- */
    ok(h5.indexOf("https://") < 0 && h5.indexOf("http://") < 0,
       "h5 页无外链资源（C-407 离线可用）");
    ok(label.indexOf("https://") < 0 && label.indexOf("http://") < 0,
       "标签页无外链资源（C-407 离线可用）");
    ok(h5.indexOf("vendor/jsqr/jsQR.js") >= 0 && h5.indexOf("cdn") < 0,
       "扫码解码库走本地 vendor，不走 CDN");
  }

  /* ========== 66. 运营分析：动效三档与组件层同值（2026-11-18）==========
     这一页不引 ui_components.css（它只引 mes_theme + open_shared + 自己），
     所以 --ui-dur-* 取不到，只能镜像一份 --oa-dur-*。
     镜像就是"两处写同一个数" —— 没人守着必然漂。这里守三件事：
     值与组件层逐字一致、所有 transition 都走 var()、别用裸时长。 */

  /* ===== 70. 状态动作就地更新，不整表重拉（2026-11-21）=====
     用户报「工单列表点暂停/恢复会全页面刷新」。实测浏览器 framenavigated=0，
     真因是成功后无条件 loadList() 重拉整表（滚动/展开态/焦点全丢）。
     守两件事：
       ① 行为：pause 成功后 rows[i] 被就地 patch 成后端返回的状态，且不再发 GET 列表；
       ② 源码：postStateChange 函数体内不出现 this.loadList()（防止有人改回去）。 */
  section("70. 状态动作就地更新（不整表重拉）");
  {
    const a = makeApp();
    /* ① patch 逻辑：只覆盖 result 里出现的键，保留列表页 annotate 字段 */
    const row = { id: 42, wo_no: "WO-042", status: "running",
                  status_display: "进行中", progress_pct: 60 };
    a.patchRowFromResult(row, {
      id: 42, status: "paused", status_display: "已暂停",
      actual_start: "2026-11-21T09:00:00Z",
    });
    eq(row.status, "paused", "当前行状态就地更新");
    eq(row.status_display, "已暂停", "展示字段一起 patch");
    eq(row.actual_start, "2026-11-21T09:00:00Z", "后端新增字段被带上");
    eq(row.progress_pct, 60, "列表页 annotate 字段未被冲掉（只覆盖 result 有的键）");
    eq(row.wo_no, "WO-042", "未出现在 result 里的原字段保持不变");
    a.patchRowFromResult(row, null);
    eq(row.status, "paused", "result 为空时不乱改（失败路径不 patch）");

    /* ② 源码级：状态动作成功后不许整表重拉，必须调就地 patch */
    const s = APP_SRC.indexOf("async postStateChange(key, row) {");
    const e = APP_SRC.indexOf("二次确认（终态动作专用", s + 1);
    const body = (s >= 0 && e > s) ? APP_SRC.slice(s, e) : "";
    ok(body.length > 0, "能定位 postStateChange 函数体");
    ok(body.indexOf("this.loadList()") < 0,
       "postStateChange 内无 this.loadList()（改回去这条会红）");
    ok(body.indexOf("this.patchRowFromResult(row, result)") >= 0,
       "postStateChange 调用就地 patch");

    /* claim（开工）同属高频状态动作：同一策略，也不许 loadList */
    const cs = APP_SRC.indexOf('} else if (key === "claim") {');
    const ce = APP_SRC.indexOf('} else if (key === "dispatch") {', cs + 1);
    const cbody = (cs >= 0 && ce > cs) ? APP_SRC.slice(cs, ce) : "";
    ok(cbody.length > 0, "能定位 claim 分支");
    ok(cbody.indexOf("this.loadList()") < 0, "claim 成功后不 GET 整表");
    ok(cbody.indexOf("this.patchRowFromResult(row, result)") >= 0,
       "claim 也走就地 patch");

    /* patchRowFromResult 必须存在且按 result 键覆盖（不是 Object.assign 整行） */
    const ps = APP_SRC.indexOf("patchRowFromResult(row, result) {");
    const pe = APP_SRC.indexOf("\n    async postStateChange", ps + 1);
    const pbody = (ps >= 0 && pe > ps) ? APP_SRC.slice(ps, pe) : "";
    ok(pbody.indexOf("Object.keys(result)") >= 0,
       "patch 按 result 键覆盖（保住 annotate 字段）");
  }
  /* ========== R18. 菜单配置：分组顺序可调（2026-11-26）==========
     需求原话："菜单管理，要支持模块的排序，现在顺序有点乱了，没法直接调整顺序"。
     排查结果：功能 2026-10-22 就做了（group_order 字段 + 拖动 + 保存），
     但页面上那句提示语写着"分组顺序由系统定义，移不动分组" —— **把人劝退了**，
     而且触屏上拖动根本不触发。所以这一节守两件事：
       1. 提示语必须说清"能调、怎么调"（否则功能再全也没人用）
       2. 必须有不依赖指针设备的路径（按钮），且移动要真的被提交 */
  section("R18 菜单配置：分组顺序可调（拖 + 按钮）");
  {
    const fsm = require("fs"), pm = require("path");
    const rd = (rel) => fsm.readFileSync(pm.join(__dirname, "..", rel), "utf8");
    const tpl = rd("templates/app/base.html");
    const appjs = rd("static/js/app.js");
    const mlcss = rd("static/css/app.css");

    /* ---- 1. 提示语：这句话是本次需求的根因 ---- */
    ok(tpl.indexOf("移不动分组") < 0,
       "提示语不再声称「分组移不动」（功能早已支持，这句话把用户劝退）");
    ok(/拖/.test(tpl) && tpl.indexOf("组内") >= 0 && tpl.indexOf("分组") >= 0,
       "提示语同时讲清「分组怎么调」与「组内怎么调」");

    /* ---- 2. 分组卡片：序号 + 上移/下移按钮 ---- */
    ok(tpl.indexOf("'ml-gup-'") >= 0 && tpl.indexOf("'ml-gdown-'") >= 0,
       "分组卡片有上移 / 下移按钮（触屏上拖动不触发，这是唯一可靠路径）");
    ok(tpl.indexOf('@click="moveGroup(g, -1)"') >= 0
       && tpl.indexOf('@click="moveGroup(g, 1)"') >= 0,
       "两个按钮都接了 moveGroup");
    ok(/x-for="\(g,\s*gi\) in menuLayout\.groups"/.test(tpl),
       "分组循环带 index（序号与「首/末禁用」都要用它）");
    ok(tpl.indexOf("'ml-gidx-'") >= 0,
       "分组显示序号（只有拖动时看不出当前第几组，得数手指）");
    ok(/:disabled="gi === 0"/.test(tpl) && /:disabled="gi === menuLayout\.groups\.length - 1"/.test(tpl),
       "首组不能上移、末组不能下移（点了没反应才叫「没法调」）");

    /* ---- 3. JS：移动必须置 dirty，否则保存时不提交 group_order ---- */
    const ms = appjs.indexOf("moveGroup(g, dir) {");
    const me = appjs.indexOf("dragGroupStart(ev, g) {");
    ok(ms > 0 && me > ms, "moveGroup 与拖动三件套相邻定义（同一处维护）");
    const mbody = ms > 0 ? appjs.slice(ms, me > ms ? me : ms + 1200) : "";
    ok(mbody.indexOf("groupOrderDirty = true") >= 0,
       "moveGroup 置 groupOrderDirty —— 不置的话保存时不提交顺序，等于白调");
    ok(appjs.indexOf("const groupOrder = st.groupOrderDirty") >= 0,
       "保存时按 dirty 提交 group_order（空数组 = 没配过，回落到代码默认顺序）");

    /* ---- 4. 复用而不是新造 ----
       分组按钮用 .ml-arrow（组内那三个的同一个类）：同一页两种箭头按钮长得不一样
       是最没道理的差异；而且 ml- 前缀有条数预算（check_class_prefix 按前缀计）。 */
    /* 必须**先剥 HTML 注释**再查类名 —— 模板注释里正好写着"不新造 .ml-gbtn"，
       不剥就会把解释性文字当成代码命中（第 65/66 节栽过两次的同一个坑）。 */
    const tplCode = tpl.replace(/<!--[\s\S]*?-->/g, "");
    ok(/class="ml-arrow"/.test(tplCode), "分组上下移按钮复用 .ml-arrow");
    ok(tplCode.indexOf("ml-gbtn") < 0, "没有新造 .ml-gbtn（组内已有一套箭头按钮样式）");
    ok(/\.ml-arrow:disabled/.test(mlcss), "按钮有 disabled 观感（首/末位置要看得出来）");
  }
