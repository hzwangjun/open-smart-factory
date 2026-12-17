/* =====================================================================
   Open Smart-Factory 前端应用（Alpine.js）

   结构：
     api      —— fetch 封装（自动带 session cookie + CSRF）
     PAGES    —— 每个菜单 id 对应的页面配置（列/筛选项/表单/接口）
     mesApp() —— 根组件：菜单、路由、列表、表单、Toast

   设计约定
   --------
   1. 页面全部由 PAGES 配置驱动，新增一个列表页 = 加一段配置，不改 HTML。
   2. 权限来自 /api/v1/auth/me：menus 决定可见菜单，readonly 决定能否写。
   3. 车间维度由后端自动过滤，前端只负责展示。

   新增代码放哪（2026-11-20 起）
   -----------------------------
   这个文件已 17,300 行 / 863 个方法，**不要再往里加**。

   新功能写独立文件，导出一个"返回对象"的函数：

       // static/js/app-sched.js
       function mesAppSched() {
         return {
           schedOpen() { … },
           get schedRows() { … },   // getter 可以正常写
         };
       }

   然后在文件末尾的 mesApp() 里合并：

       function mesApp() {
         return mergeComponentParts(mesAppCore(), mesAppSched());
       }

   **必须走 mergeComponentParts，不能 Object.assign / {...}** ——
   后者会把 getter 求值成固定值（本文件有 62 个 getter），
   表现为"勾选数不跟着变"，且不报错。理由见该函数的注释。

   老代码按业务域逐步迁移，一次一个域、每次单独验证、可单独回滚。
   ===================================================================== */

/* 授权记录只展示受控字段；未知字段和无法识别的编码不直接上屏。 */
function permissionAuditLines(snapshot, labels, targetType) {
  if (snapshot == null) return ["无记录"];
  const out = [];
  const names = (values, map, unknown) => (values || []).map((value) => map[String(value)] || unknown).join("、") || "无";
  if (Object.prototype.hasOwnProperty.call(snapshot, "is_active")) out.push("账号状态：" + (snapshot.is_active ? "启用" : "停用"));
  if (Object.prototype.hasOwnProperty.call(snapshot, "is_superuser")) out.push("超级管理员：" + (snapshot.is_superuser ? "是" : "否"));
  if (Array.isArray(snapshot.roles)) out.push("角色：" + (snapshot.roles.join("、") || "无"));
  if (Object.prototype.hasOwnProperty.call(snapshot, "department_id")) out.push("所属部门：" + (snapshot.department_id == null ? "未设置" : (labels.departments[String(snapshot.department_id)] || "已设置（部门名称不可用）")));
  if (Object.prototype.hasOwnProperty.call(snapshot, "workshops")) out.push("车间范围：" + (snapshot.workshops === null ? "不限车间" : (targetType === "user" && !snapshot.workshops.length ? "未设置显式授权（范围按角色和组织确定）" : names(snapshot.workshops, labels.workshops, "未识别车间"))));
  if (Array.isArray(snapshot.menus)) out.push("菜单：" + names(snapshot.menus, labels.menus, "未识别菜单"));
  if (Array.isArray(snapshot.permissions)) out.push("操作权限：" + (snapshot.permissions.map((p) => labels.permissions[Array.isArray(p) ? p.join(".") : String(p)] || "未识别权限").join("、") || "无"));
  if (Object.prototype.hasOwnProperty.call(snapshot, "readonly")) out.push("只读：" + (snapshot.readonly ? "是" : "否"));
  if (targetType === "user" && snapshot.credential_reset === true) out.push("密码已重置");
  return out.length ? out : ["无可展示的授权信息"];
}

/* 每页条数：必须与后端 settings.REST_FRAMEWORK["PAGE_SIZE"] 保持一致（当前 20）。
   后端 PageNumberPagination **只认 page 参数**，前端传 size 无效，
   所以这里定义为常量，既用于计算总页数，也用于提示文案；改后端 PAGE_SIZE 时同步改这里。 */
const PAGE_SIZE = 20;

/* =====================================================================
   用户可调尺寸：列宽 / 追溯抽屉宽 / 表单弹窗大小
   ---------------------------------------------------------------------
   设计取舍（三处共用同一套模式）：
     1. **默认自适应**：列宽交给浏览器按内容算（工单号 12 位就宽、状态 2 个字就窄），
        抽屉/弹窗也按 clamp / fit-content 自适应。写死像素必然有一半列是浪费或截断。
     2. **用户可调**：自适应解决不了"这列我要更宽"的个人偏好，所以留拖拽手柄。
        拖动时把当前宽度**冻结成像素**（切 table-layout:fixed），否则每动一像素
        整表都会重新排版跳一下。
     3. **双击复位**：调到难看时要有一条无脑回退路径（不要求用户记住拖了多少）。
     4. **存 localStorage 而不是后端**：这是"这台机器上的阅读习惯"，
        1366×768 工控机的设置跟着跑到 4K 大屏上只会更难看。
   ===================================================================== */
const COLW_KEY_PREFIX = "mesColW:";   // mesColW:<页面 view> -> {prop: px}
const TRACE_W_KEY = "mesTraceW";      // 追溯抽屉宽度（px）
const MODAL_W_KEY = "mesModalW";      // 表单弹窗宽度（px）
const MODAL_H_KEY = "mesModalH";      // 表单弹窗高度（px）
/* 排产预览弹窗自己的尺寸与位置（px）。
   为什么和上面两个分开存：它们是两个不同的弹窗，共用一份尺寸的结果是
   "把报工弹窗拉大，排产弹窗跟着变形"，而且改回去还会互相打架。
   位置也存：用户把排产弹窗挪到右边，是为了左边能同时看工单列表 ——
   每次打开都回到居中等于是把那个工作姿势每次都拆掉一遍。 */
const SCHED_W_KEY = "mesSchedW";
const SCHED_H_KEY = "mesSchedH";
const SCHED_X_KEY = "mesSchedX";
const SCHED_Y_KEY = "mesSchedY";
const SCHED_MIN_W = 620;              // 再窄就装不下结果表的 7 列
const SCHED_MIN_H = 320;
/* 二级菜单折叠状态：**存被折叠的组名数组**，不是展开的组名数组。
   为什么存"折叠的"：菜单只会越加越多，存"展开的"等于每次新增分组都要
   先写进 localStorage 才可见 —— 新菜单一上线就是收起的，用户以为功能没加。
   存折叠的则相反：没记录的组 = 展开，新增分组默认就是可见的。
   值形如 ["基础数据","系统管理"]；只有一项的分组不参与折叠（见 canCollapseGroup）。

   ⚠ **key 带 V2 是故意的**（2026-10-26）：默认态从"手风琴（只展开当前组）"
   改成"全部展开"（用户原话：「每次只有 1 个菜单是展开的，不方便」）。
   V1 里存的是"被手风琴默认态收起的那 6~7 组"，升级后如果继续读它，
   老用户看到的**仍然只有一组展开** —— 改了半天，他看不出任何变化，
   还会以为没生效。换 key = 老记录自然失效，一次到位。
   代价是用户手选的折叠状态丢一次；折叠状态本来就是随手点出来的，
   比起"改了像没改"这个代价小得多。 */
const NAV_COLLAPSED_KEY = "mesNavCollapsedV2";
const COL_MIN_W = 60;                 // 列宽下限：再窄表头就断行/看不清
/* 表头两个"基础设施单元格"的固定宽度，与 app.css 的
   `.tbl th.sel-th`（36px）/ `.tbl th.tw-th`（26px）**必须一致**。
   为什么要在 JS 里也记一份：fixed 布局下表的 width 要等于各列宽度之和，
   漏掉这两列会让总宽算小 62px，浏览器于是把所有列按比例压缩 ——
   用户拖出来的宽度"看起来没生效"，而 CSS 里的像素值又是对的，极难查。
   改 CSS 宽度时必须同步改这里（前端 smoke 有断言守这对数值）。 */
const FIXED_SEL_W = 36;
const FIXED_TW_W = 26;
const TRACE_MIN_W = 480;              // 抽屉最窄：再窄时间轴里的表格读不了
const MODAL_MIN_W = 360;
const MODAL_MIN_H = 240;

/* 视口尺寸要带兜底：无 window 的环境（离线冒烟测试）拿不到 innerWidth，
   直接算会出现 NaN 宽度，把面板尺寸写成 "NaNpx"。 */
function vw() { try { return window.innerWidth || 1280; } catch (e) { return 1280; } }
function vh() { try { return window.innerHeight || 800; } catch (e) { return 800; } }
function clampNum(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }
/* localStorage 三件套：隐私模式 / 配额满都会抛异常，
   尺寸这种东西读不到就用默认值，绝不能让整个作业台起不来。 */
function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* 忽略 */ } }
function lsDel(k) { try { localStorage.removeItem(k); } catch (e) { /* 忽略 */ } }

/* 幂等键：所有写操作（报工 / 出入库 / 转工单 / 发货 / 补入库）都要带。
   后端按此做重复提交拦截，同一个 key 第二次提交返回 409。
   重复报工/重复入库 = 产量虚增、库存翻倍，是 MES 最难查的数据事故。 */
function idemKey(prefix) {
  try {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return prefix + "-" + window.crypto.randomUUID();
    }
  } catch (e) { /* 非安全上下文不支持 randomUUID，走下面的兜底 */ }
  return prefix + "-" + Date.now().toString(36) +
         "-" + Math.random().toString(36).slice(2, 10);
}

/* 统一响应信封（后端 S8 阶段会给所有接口包一层 {code,message,data,trace_id}）。
   后端保证：信封**永远同时带 code 与 data 两个键**（data 为 null 时也显式写）。
   识别条件：非数组对象 + 同时有 code/data + code 是字符串或数字。
   成功码定为字符串 "OK"（不是 0/200）——数值 0 在 JS 里是 falsy，
   `if (!body.code)` 会把成功判成失败，这类 bug 极难查。
   判断成功唯一方式：body.code === "OK"（下面保留数字码只为旧格式兜底）。 */
function unwrap(d) {
  if (!d || typeof d !== "object" || Array.isArray(d)) return null;
  if (!("code" in d) || !("data" in d)) return null;
  const c = d.code;
  if (typeof c !== "string" && typeof c !== "number") return null;
  const ok = c === "OK" || c === 0 || c === 200 || c === "0" || c === "200";
  return { ok: ok, msg: d.message, data: d.data, trace: d.trace_id };
}

/* 分页响应字段别名：S8 之后 results -> items、count -> total。
   后端承诺别名共存一期，这里两个都认，切换时前端零改动。 */
function pickList(d) {
  if (!d) return { items: [], total: 0 };
  const items = Array.isArray(d) ? d : (d.items || d.results || []);
  const total = Array.isArray(d) ? items.length
    : (d.total !== undefined ? d.total : (d.count || 0));
  return { items: items, total: total };
}

/* 多选字段的**降级取数**：'a, b ,,' -> ['a','b']
   ---------------------------------------------------------------------
   为什么需要它（这是本阶段最重要的一条折中）
   通用表单（templates/app/base.html）对每个字段只渲染两种控件：普通 input
   和单选 select，**没有多选控件**。而角色 / 授权车间 / 权限这三样，后端契约
   要的都是数组。改模板是正解，但模板由别人同时在改（菜单/导航区块），
   这一轮不允许碰。所以退一步：
     · 前端用「逗号分隔的文本框」收集，提交前在这一处转成数组；
     · 再配一个 select 型「追加」字段（见 appendMulti），选中一个值就追加进
       文本框并清空自己 —— 这样 112 个权限 codename 不用手打。
   转换规则刻意写成一个纯函数：中文逗号也认（工控机上中文输入法默认全角），
   空项丢掉，重复项去掉（重复的 id 会让后端 set() 报奇怪的错）。
   等允许改模板时，这里换成真正的多选控件即可，后端契约零改动。 */
function splitMulti(v, num) {
  let s = (v === null || v === undefined) ? "" : String(v);
  s = s.replace(/，/g, ",").replace(/、/g, ",");
  const out = [];
  s.split(",").forEach((raw) => {
    const t = raw.trim();
    if (!t) return;
    if (num) {
      const n = Number(t);
      if (isFinite(n) && out.indexOf(n) < 0) out.push(n);
      return;
    }
    if (out.indexOf(t) < 0) out.push(t);
  });
  return out;
}

/* 入库状态：none / partial / full -> 中文 + 统一语义色
   full=已入库(绿)，partial=部分入库(黄)，none=未入库(灰)。
   注意 none 不用红色：未开工的工单"未入库"是正常的，红色会满屏报警。 */
function receiptText(s) {
  return s === "full" ? "已入库" : (s === "partial" ? "部分入库" :
    (s === "none" ? "未入库" : "—"));
}
function receiptCls(s) {
  return s === "full" ? "ok" : (s === "partial" ? "warn" : "mute");
}

/* 全部写操作 action key 的**白名单单一来源**。
   两个用途：
     1. rowAct() 里做权限闸（只读角色一律拒绝）；
     2. 离线冒烟脚本断言"只读角色下所有写操作都被拦"。
   新增写操作必须登记到这里，否则既不会被权限拦，也不会被测试覆盖。
   注意 trace 不在此列表 —— 追溯是只读行为，只读角色也必须能看。 */
const WRITE_ACTIONS = [
  "purchaseDemand",
  "routeCopyVersion",
  "start", "pause", "resume", "finish",   // 工单状态机
  "report",                              // 报工
  "in", "out",                           // 出入库
  "turnover",                            // 创建周转标签
  "receive",                             // 完工补入库
  "retryOutput",                         // 补做工序产出
  "retryBackflush",                      // 补扣物料
  "convert", "ship",                     // 转工单 / 发货
  "dispatch", "claim",                   // 工单派工 / 派工单开工（接口仍叫 claim）
  "withdraw",                            // 派工单撤回（2026-10-26，冲销报工）
  /* 自动排产相关的 key（schedule / schedule_preview）**已从本白名单移除**
     （2026-10-19 用户拍板：排产只在【自动排产】菜单下发起）。
     它们不再是任何页面的 rowActions，留在白名单里就是一条没人读的登记。
     菜单页那两个按钮的只读拦截改由模板 `x-show="canWrite"` 负责 ——
     后端 scheduling_run 上的 DenyReadonlyRoleWrites 是第二道闸，两者都在。 */
  "edit",                                // 编辑主记录
  "saveLayout",                          // 保存工艺路线画布布局
  /* 工序（工艺路线下的道次）的增删改与排序。
     与主记录同等对待：工序被改会直接影响报工口径与排产顺序，
     权限上必须和"编辑路线"一样严格。
     key 必须与 rowAct() 里的分支一一对应，漏登记 = 既不拦权限也不被测试覆盖。 */
  "stepAdd", "stepEdit", "stepMoveUp", "stepMoveDown", "stepDel",
  /* BOM 单的审核 / 反审核 / 设为默认（2026-10-27）。
     三者都改的是"工单按哪套 BOM 扣料"这件事 —— 必须和"编辑物料"同级严。 */
  "audit", "revoke", "setdefault",
  /* 投料单：领料会真扣库存。生成由开工自动触发（后端钩子），不需要按钮。 */
  "issue", "rebuild_issue", "generate_issue",
  /* 删除记录（用户 / 数据字典 / 字典项）。
     删除是不可逆的，和"编辑"同等对待：只读角色一律不给入口。
     注意「字典项」跳转（key=items）**不在此列表** —— 它只切页面、不写库，
     属于只读也能用的导航动作。 */
  "del",
  /* 提交调度单（/mds/dispatches/{id}/submit/）。
     它改的是库存与 WMS 侧的执行状态，属于写操作，必须过权限闸。 */
  "submit",
  /* 改派工数量（POST /mes/dispatches/{id}/change-qty/）。
     为什么是独立动作而不是 PATCH：plan_qty 刻意不在序列化器白名单里 ——
     唯一写入口要能跑"同一工单下派工之和 ≤ 工单计划量"的校验。
     它是写操作，只读角色一律不给入口（readOnlyOk 也不加）。 */
  "qty",
];

const API = {
  /* 最近一次响应的 trace_id：报错时拼进提示里，用户报障直接念这串 */
  lastTrace: null,
  async call(url, opts = {}) {
    const h = { ...(opts.headers || {}) };
    if (opts.body) h["Content-Type"] = "application/json";
    const csrf = document.cookie.match(/csrftoken=([^;]+)/);
    if (csrf && (opts.method || "GET") !== "GET") h["X-CSRFToken"] = csrf[1];
    if (opts.idem) h["Idempotency-Key"] = opts.idem;

    let r;
    try {
      r = await fetch(url, {
        method: opts.method || "GET",
        headers: h,
        body: opts.body ? JSON.stringify(opts.body) : undefined,
        credentials: "same-origin",
        signal: opts.signal,
      });
    } catch (e) {
      // 被 AbortController 主动取消的请求不算错误，原样抛出由调用方忽略
      if (e && e.name === "AbortError") throw e;
      throw new Error("网络异常，请检查连接");
    }

    // 401 = 会话失效，回登录页是正确的；
    // 403 = 权限不足（如只读角色点了写操作），不能整页跳走，只提示。
    if (r.status === 401) {
      location.href = "/login/?next=" + encodeURIComponent(location.pathname);
      throw new Error("登录已失效，请重新登录");
    }
    const raw = await r.json().catch(() => ({}));
    this.lastTrace = (raw && raw.trace_id) || null;
    const env = unwrap(raw);
    if (env) {
      this.lastTrace = env.trace || this.lastTrace;
      // 信封格式：业务错误也可能走 200，必须看 code
      if (!env.ok || !r.ok) {
        /* 把 HTTP 状态码挂在 Error 上：调用方要按"业务拒绝(400/409) vs 加载失败(5xx)"
           分流，而**不能按文案猜**（后端文案会改，状态码不会）。
           这一条是 team-lead 在真浏览器里发现的：无机台的派工单点开工，
           后端 400「还没指定机台…请先选择机台」，界面却给了「重试」按钮 ——
           重试一百次结果一样，用户会以为系统坏了。 */
        const err = new Error(errText(env.msg) || "请求失败 " + r.status);
        err.status = r.status;
        err.body = raw;
        throw err;
      }
      return env.data === undefined ? raw : env.data;
    }
    // 裸格式（DRF 原生，S8 之前）
    /* 三个分支都要把**原始响应体**挂到 err.body 上（信封分支早就挂了）。
       为什么：调用方需要区分"接口没了"和"接口在、但这条看不到" —— 前者是 HTML 404
       页（body 解析不出 detail），后者是 DRF 的 {"detail": "..."}。只给 status
       的话二选一必然猜错（甘特的 404 分流就栽在这上面，实测抓到）。 */
    if (r.status === 403) {
      const err = new Error(errText(raw) || "无权限执行该操作（403）");
      err.status = r.status;
      err.body = raw;
      throw err;
    }
    if (r.status === 409) {
      // 幂等冲突：同一个 Idempotency-Key 已提交过
      const err = new Error(errText(raw) || "该操作已提交过，请勿重复提交");
      err.status = r.status;
      err.body = raw;
      throw err;
    }
    if (!r.ok) {
      const err = new Error(errText(raw) || "请求失败 " + r.status);
      err.status = r.status;
      err.body = raw;
      throw err;
    }
    return raw;
  },
  get(u, o) { return this.call(u, o); },
  post(u, b, o) { return this.call(u, { ...(o || {}), method: "POST", body: b }); },
  put(u, b, o) { return this.call(u, { ...(o || {}), method: "PUT", body: b }); },
  patch(u, b, o) { return this.call(u, { ...(o || {}), method: "PATCH", body: b }); },
  del(u, o) { return this.call(u, { ...(o || {}), method: "DELETE" }); },
};

function dictionaryActionAllowed(me, view, action, canWrite) {
  if (!canWrite) return false;
  const model = view === "dicts" ? "dicttype" :
    (["dict-items", "categories", "units"].includes(view) ? "dictitem" : null);
  if (!model) return true;
  if (me && me.is_superuser) return true;
  const verb = {create: "add", edit: "change", del: "delete"}[action];
  return !!(verb && me && Array.isArray(me.permissions) && me.permissions.includes("common." + verb + "_" + model));
}

const B = "/api/v1";

/* ===== 有专属渲染的页面（不走通用列表，也不该显示"功能开发中"占位） =====
   home  = 生产总览（独立 KPI + 图表）
   admin = 后台管理（iframe）
   org   = 组织架构（左树右列表）
   twin / open = 整页跳转型（有自己的 HTML 与主题），SPA 里不应渲染占位

   ⚠ **新增自定义页面时必须往这个数组里加**，否则 `!isListView && 不在表里`
   会命中底部的"功能开发中"兜底分支 —— 表现是页面内容正常，
   但下面挂一块"该模块正在开发"，等于自己否认已经做完的功能。
   （组织架构页就踩过这个：它有专属分支，却没登记，底部多了一块假占位。）
   smoke 里有一条守卫会遍历 PAGES 里所有没有 endpoint 的 key，漏登记就红。 */
const CUSTOM_VIEWS = ["lots", "smart_workbench", "purchase_overview", "purchase_demands", "purchase_orders", "wms_grid", "asrs_3d", "twin_config", "crm_overview", "crm_opportunities", "home", "admin", "org", "twin", "open", "menulayout",
                      /* 2026-10-27：BOM 维护改成「左产品BOM树 + 右BOM行信息」的分栏页
                         （用户参照ERP-A式布局拍的板）。它虽然**有** endpoint ——
                         那是给审核/删除动作和版本下拉用的（rowAct / deleteRow 依赖
                         cfg.endpoint）—— 但渲染走 base.html 里 view==='boms' 的专属
                         分支，不走通用列表。不登记的话 isListView 会判成 true，
                         页面上会叠一套"永远显示暂无数据"的通用列表
                         （生产设备页 2026-10-19 踩过一模一样的坑）。 */
                      "boms",
                      /* 2026-10-28：数据分析台也是自定义页（无通用列表）。 */
                      "analytics",
                      /* 2026-10-22：开放平台 → AI 接入（二级菜单页）。
                         它有专属模板分支（base.html 里 view==='open_ai'），
                         不登记的话会被兜底分支判成"功能开发中"，
                         页面下面挂一块假占位 —— smoke 的 missingCustomViews 守卫就是抓这个。 */
                      "open_ai",
                      "wms_orders", "task_pool", "stock_count", "machines",
                      /* 生产仿真（2026-10-24）：有专属模板分支 view==='sim_readiness'，
                         不登记会被兜底分支判成"功能开发中"，页面下面挂块假占位。 */
                      "sim_readiness",
                      /* 2026-10-19：仓库大屏改成 SPA 内嵌（原先是 href 整页跳转）。
                         必须登记在这里，否则会被 `isListView` 之外的兜底分支
                         判成"功能开发中"（org 页当初就踩过这个坑）。 */
                      "wms_screen", "scheduling",
                      /* 2026-10-21：生产大屏（精益×TOC）。与仓库大屏同一形态 ——
                         SPA 内嵌 + 独立页，没有 endpoint，必须登记在这里，
                         否则会挂"功能开发中"的假占位。 */
                      "production_screen", "toc_constraints",
                      /* 2026-10-29：报表中心（SPA 内嵌，有专属模板分支 view==='report'，
                         没有 endpoint）。不登记会被兜底分支判成"功能开发中"，
                         页面下面挂一块假占位。 */
                      "report",
                      /* 2026-10-26：系统运维。有专属模板分支 view==='ops'，
                         也没有 endpoint（三块数据来自 /common/ops/* 手动加载），
                         不登记就会被兜底分支判成"功能开发中"。 */
                      "ops",
                      /* 2026-10-31：轻量项目管理（PM）三页。它们**没有** endpoint
                         （列表/详情/甘特都走 /api/pm/… 自己的加载器，见 static/js/pm.js），
                         渲染走 base.html 里 view==='pm_*' 的专属分支（include
                         模板片段 app/_pm_body.html）。不登记的话会被兜底分支
                         判成"功能开发中"，页面下面挂一块假占位。
                         ⚠ 三个 key 与规格 §4.3 的菜单键一致（pm_projects/pm_gantt/pm_my），
                           后端 dashboard/roles.py::MENUS 一旦加上同名项，侧边栏就是真的
                           （在那之前由 PAGES 的 navGroup 兜底注入，见 injectNavPages）。 */
                      "pm_projects", "pm_gantt", "pm_my"];

/* =====================================================================
   PM 三个视图键（PM_VIEWS）
   ---------------------------------------------------------------------
   为什么单独抽一个数组：`loadView` 里要用它做三件事（派发加载器、
   离开时卸载、判断"是不是 PM 页"），三处各写一遍字符串数组必然走偏
   （本项目已经有"两套菜单源"的前车之鉴）。
   base.html 里仍写成 `view==='pm_projects' || …` 三个显式比较而不是引用这个
   常量 —— 模板里引用 JS 常量要在 x-data 上挂 getter，多一层间接；
   而 smoke 有一条断言要求"模板里的 view 字面量与 PAGES 的键一一对应"，
   显式写法正好能被它抓到。 */
const PM_VIEWS = ["pm_projects", "pm_gantt", "pm_my"];

/* =====================================================================
   hash 解析 —— **全项目唯一一处**
   ---------------------------------------------------------------------
   为什么必须只有一处：解析逻辑散成几份，就会出现"hashchange 那条对、
   init 那条不对"这种**同一件事两种结果**的 bug（本项目真实发生过：
   `#products?id=15` 从外部打开落到首页，而页内点进点出正常）。
   纯函数：输入 `#products?id=15` 或 `products?id=15`，输出
     { view: "products", query: {id:"15"}, no: "", id: "15", raw: "products?id=15" }
   query **永远是对象**（没有参数时是 {}，不是 undefined）——
   调用方可以放心 `q.workshop` 而不用先判空。
   关键：**view 只取 `?` 之前的部分**，query 不参与页面名匹配。
   ===================================================================== */
function parseHash(rawHash) {
  let raw = String(rawHash == null ? "" : rawHash);
  raw = raw.replace(/^#/, "");
  const qAt = raw.indexOf("?");
  const view = qAt < 0 ? raw : raw.slice(0, qAt);
  const qs = qAt < 0 ? "" : raw.slice(qAt + 1);
  const query = {};
  if (qs) {
    try {
      new URLSearchParams(qs).forEach((v, k) => { query[k] = v; });
    } catch (e) { /* 畸形 query：当作没有参数，不让它把页面名搞坏 */ }
  }
  return {
    raw: raw, view: view, query: query,
    no: query.no || "", id: query.id || "",
  };
}

/* 当前片段：**从 location.href 取**，不只读 location.hash。
   实测 init 阶段 location.hash 可能还是空串（片段在之后才可读），
   而 href 里 `#...` 一定在（浏览器解析 URL 时就带上了）。 */
function currentFragment() {
  try {
    const href = String(location.href || "");
    const at = href.indexOf("#");
    if (at >= 0) return href.slice(at + 1);
  } catch (e) {}
  try { return String(location.hash || "").replace(/^#/, ""); } catch (e) { return ""; }
}

/* 侧边栏「收成图标列」的偏好。
   为什么在**模块级同步读**、而不是 init() 里读：
   如果先按展开态渲染、再在 init 里收起来，用户会看到菜单"跳一下"
   （数据对象创建 → 首帧渲染 → 才收起）。这里在构造 data 时就把值算出来，
   首帧直接就是正确宽度。
   包 try/catch：隐私模式下 localStorage 可能抛异常，不能让整个应用起不来。 */
const LS_NAV_RAIL = "mesNavRail";
/* 排产页视角偏好（list / gantt）。与 navRail 同一套做法：
   模块级同步读，首帧就是正确视角，不会先渲染列表再"跳"到甘特。 */
const LS_SCHED_TAB = "mesSchedTab";
function readSchedTab() {
  try {
    const v = localStorage.getItem(LS_SCHED_TAB);
    return v === "gantt" ? "gantt" : "list";
  } catch (e) { return "list"; }
}
function readNavRail() {
  try { return localStorage.getItem(LS_NAV_RAIL) === "1"; } catch (e) { return false; }
}

/* ---------- 甘特图的三个人体工学常数（不是审美参数，改之前先读注释） ----------
   SG_ROW_H_MIN 40：一行 40px = 柱子 26 + 上下各 7，两行小字（机台编码 + 车间）
                    刚刚放得下。低于这个数泳道头会挤成一行。
   SG_ROW_H_MAX 56：纵向撑满时行高的上限。再高同一屏能看到的机台就少了，
                    值班时"哪几台机在跑"要多滚一次才能看全 —— 那是减分。
   SG_BOTTOM_GAP 32：图底到窗口下沿留的空白。要求 ≤40px，取 32 是因为
                    页面自身还有 padding，实测落点见验收报告。
   SG_MIN_H 180：极矮窗口（比如 1080×420）下的保底可视高度。低于这个数
                    连一根泳道都看不全，图就失去意义了；此时宁可整页滚一点。 */
const SG_ROW_H_MIN = 40;
const SG_ROW_H_MAX = 56;
const SG_BOTTOM_GAP = 32;
const SG_MIN_H = 180;

/* =====================================================================
   后台管理：模块入口定义
   ---------------------------------------------------------------------
   原来这块是一个 12 项的下拉选择器，把「用户/角色/授权/字典」和
   「产品/机台/订单」平铺在一起，用户（尤其是第一次用的 PM）
   根本不知道该点哪个 —— 看起来像一份文件目录，不像系统管理。

   现在改成**两段式**：
     1. 首屏是 5 个管理模块卡片（用户 / 权限 / 角色 / 车间授权 / 数据字典），
        每个卡片有图标、名称、一句话说明、进入按钮 —— 用户按"我要做什么"找，
        而不是按"哪个表"找；
     2. 下方折叠区放「全部后台页面」，把原来那 12 个链接原样保留，
        供熟手直达，避免重构后原有能力丢失。
   卡片与折叠区共用 adminGo()，iframe 逻辑与原来完全一致。 */
const ADMIN_MODULES = [
  { key: "users",
    icon: "group",
    name: "用户管理",
    desc: "系统账号的增删改查：登录账号、姓名、邮箱、是否启用、是否超级管理员。停用账号后该用户无法再登录。",
    admin: "/admin/auth/user/",
    pages: ["/admin/auth/user/"] },
  { key: "perms",
    icon: "lock",
    /* 名字必须说实话：这张卡进去是**只读清单**，原来叫「权限管理」
       会让人以为能在里面增删权限，进来却发现全是灰的 —— 认知落差就是缺陷。
       真正能改权限的地方是「角色管理」（勾选角色拥有哪些权限项），
       说明文字里直接把这条路指出来。 */
    name: "权限清单",
    desc: "只读：权限项由代码定义（app.action_model），不能在这里新增或删除。" +
          "要给某个角色分配权限，请到「角色管理」勾选。",
    admin: "/admin/auth/permission/",
    /* 这张卡只有一张表：卡片本身就是入口，再挂一个"明细表"链接
       只会让用户多犹豫一次（点哪个？）—— 直接清空。 */
    pages: [] },
  { key: "roles",
    icon: "badge",
    name: "角色管理",
    desc: "角色的增删改查与成员分配。一个角色 = 一组权限 + 一组可见菜单 + 一组可见车间，是本系统授权的骨架。",
    admin: "/admin/auth/group/",
    pages: ["/admin/auth/group/"] },
  /* 「车间数据授权」卡片已移除（2026-10-19）：
     同一个功能在「用户管理」页的表单里（workshop_codes 字段），
     这里再放一张卡片就是同一件事两个入口。模型与 /admin 注册保留
     （middleware 依赖它做数据隔离，/admin 直达是排障后路）。 */
  /* 数据字典（2026-10-19 反转：原计划删除，改为**扩展并真正用起来**）。
     它本来就在支撑产品档案的「产品分类」「计量单位」下拉（见 common/dicts.py
     的调用方 mdm/serializers.py、mes/handlers.py、dashboard/trace.py），
     不是"没用"而是"用得不够" —— 正确动作是把硬编码枚举搬进来，
     让业务方自己维护，而不是关掉唯一的维护入口。 */
  { key: "dict",
    icon: "dictionary",
    name: "数据字典",
    desc: "维护下拉框 / 单据上的枚举取值（字典类型 + 字典项），改一次全站生效，避免各页面各写一套。",
    admin: "/admin/common/dicttype/",
    /* 字典是两张表：类型与明细。卡片点进来先到类型，点下面两个小链接到明细。 */
    pages: ["/admin/common/dicttype/", "/admin/common/dictitem/"] },
];

/* 「全部后台页面」：保留原有 12 个入口，一个都不丢。
   这层是给熟手/排查问题用的快捷方式，不是主要导航，所以折叠起来。 */
const ADMIN_ALL_PAGES = [
  { admin: "/admin/", name: "后台首页总览", group: "总览" },
  { admin: "/admin/mdm/product/", name: "物料信息", group: "基础数据" },
  { admin: "/admin/mdm/processroute/", name: "工艺路线", group: "基础数据" },
  { admin: "/admin/mdm/machine/", name: "机台管理", group: "基础数据" },
  { admin: "/admin/om/salesorder/", name: "销售订单", group: "业务单据" },
  { admin: "/admin/mes/workorder/", name: "生产工单", group: "业务单据" },
  { admin: "/admin/wms/warehouse/", name: "仓库库位", group: "仓储管理" },
  { admin: "/admin/wms/inventory/", name: "库存查询", group: "仓储管理" },
  { admin: "/admin/wms/stockmovement/", name: "出入库流水", group: "仓储管理" },
  { admin: "/admin/auth/user/", name: "用户管理", group: "系统管理" },
  { admin: "/admin/auth/group/", name: "角色管理", group: "系统管理" },
  { admin: "/admin/auth/permission/", name: "权限清单", group: "系统管理" },
  /* 车间数据授权已移除（2026-10-19）：功能在「用户管理」页表单里。
     /admin 路由本身仍可达（模型注册保留），这里删的只是快捷入口。 */
  { admin: "/admin/common/dicttype/", name: "数据字典类型", group: "系统管理" },
  { admin: "/admin/common/dictitem/", name: "数据字典明细", group: "系统管理" },
];

/* 后台页面路径 -> 中文面包屑（loadAdmin / adminGo 复用） */
const ADMIN_TITLE_MAP = {
  "/admin/": "首页总览",
  "/admin/mdm/product/": "物料信息",
  "/admin/mdm/processroute/": "工艺路线",
  "/admin/mdm/machine/": "机台管理",
  "/admin/om/salesorder/": "销售订单",
  "/admin/mes/workorder/": "生产工单",
  "/admin/wms/warehouse/": "仓库库位",
  "/admin/wms/inventory/": "库存查询",
  "/admin/wms/stockmovement/": "出入库流水",
  "/admin/auth/user/": "用户管理",
  "/admin/auth/permission/": "权限清单",
  "/admin/auth/group/": "角色管理",
  /* 车间数据授权的面包屑映射随入口一起移除（功能在用户管理页）。 */
  "/admin/common/dicttype/": "数据字典类型",
  "/admin/common/dictitem/": "数据字典明细",
};

/* =====================================================================
   生产总览图表（ECharts）
   ---------------------------------------------------------------------
   后端 4 个图表接口返回的是**图表库直接能用的形状**：
       {"x": ["2025-10-01", ...], "series": [{"name": "报工量", "data": [1,2]}]}
   所以前端**不做任何数据整形**，只负责取主题色、组装 option。
   统一在这里声明，配色一律从 CSS 变量取（见 chartPalette()），
   严禁在各处写死颜色 —— 否则明暗模式切换后图表会与页面脱节。 */
/* =====================================================================
   生产总览的图表定义

   选型规则（写在这里是为了以后别"乱来"——图表型态要服从指标性质）
   ------------------------------------------------------------------
   1) **时间序列 → 折线图**（line）。看的是"随时间怎么变"：产量、交付、达成率趋势。
   2) **少量类别的排名比较 → 横向条形图**（barH）。类别少（≤10 个）且要排序比高低时，
      横向条形最优——中文标签能横着写不用旋转，条长直接对应数值大小。
   3) **饼/环形图 → 只用于"构成关系"且分类 ≤ 5 个**。超过 5 个扇区就读不出来了，
      而且扇区角度比长度难比较。**Top 10 排名绝对不能用饼图**，必须换条形。
   4) **双轴（dual）只在量纲真的不同、量级差一个数量级以上时才用**。
      量纲相同的两个指标共用一根轴才诚实；共用一根轴之外再强行拆双轴，
      会让两条线的相对高低失真，读图的人会得出错误结论。
   5) KPI 数字（总数、达成率）**不要画成图**，直接放数字卡——图是给人看趋势的，
      单个数值画成图是浪费版面还容易看错。
   ===================================================================== */
const CHART_DEFS = [
  /* 报工量与良品量：同量纲（都是"个/万个"）、同量级（良品量必然 ≤ 报工量）。
     这种关系用**单轴双折线**最诚实——读者能直接看出两条线之间的距离就是报废部分。
     曾经错用了双轴（dual:true），结果两条线的相对高低被两条独立刻度扭曲。 */
  { key: "trend", title: "生产趋势", sub: "近 14 天报工量与良品量",
    url: B + "/dashboard/charts/production-trend?days=14",
    opt: "line", height: 300, dual: false, area: true,
    /* areaStroke:false —— 数量两个系列**只留填充、不描边**。
       原来两条线都画 2px 描边，而「良品量」几乎贴着「报工量」走，
       绿色的那条正好压在紫色面积的上边缘，看上去就是一条**又粗又突兀的绿轮廓**。
       去掉描边后两者靠色块深浅区分，既保留了信息，也不再抢眼。 */
    areaStroke: false,
    /* 2026-11-11 用户第二次反馈：「线段 直接去掉吧」。
       先由 2px 收细到 1px，用户看图仍觉得线段多余 —— 于是这两张图
       **彻底不画连线**，只留数据点 + 面积填充（noLine=true）。
       为什么不是把图换成柱状：14 / 30 个点做柱状会挤成一片栅栏，
       而且这两张图要回答的是"走势"与"两条之间的差"，面积形状已经能读；
       去掉连线只是去掉那条"抢眼的外轮廓"，没有丢信息。
       范围仍锁在 trend / delivery，其它折线图（如排产甘特）不受影响。 */
    noLine: true },

  /* 7 个车间的达成率：类别少、要排序比较、中文标签要横着显示 → 横向条形图。
     这是四个图里选型最正确的一个。 */
  { key: "workshop", title: "各车间达成率", sub: "计划完成比例（%）",
    url: B + "/dashboard/charts/workshop-achievement",
    opt: "barH", height: 300, pct: true },

  /* 交付量（个数）与逾期单数（单）量纲不同、量级差一个数量级，
     必须双轴，否则逾期会被压成贴着底的一条线完全看不见。
     注释里早就写明了这一点，但 dual 当时没打开，属于"知道却没做"。 */
  { key: "delivery", title: "订单交付趋势", sub: "近 30 天交付量与逾期单数",
    url: B + "/dashboard/charts/order-delivery?days=30",
    opt: "line", height: 300, dual: true, area: true, noLine: true },

  /* 报废率 Top 10：是**排名比较**问题，不是构成问题 → 用横向条形图。
     饼图 Top10 会挤成一圈几乎等大的扇区，人眼比不出高低，等于白画。 */
  { key: "scrap", title: "报废率 Top 产品", sub: "报废占比最高的 10 个产品",
    url: B + "/dashboard/charts/scrap-rate",
    opt: "barH", height: 320, pct: true },
];

/* 图表库未就绪 / 某图 404 时的统一文案 —— 不允许出现空白图表，
   空白会被误解成"这段时间没有生产"，而真实原因常常是接口还没上线。 */
const CHART_LIB_MISSING = "图表组件未加载（CDN 不可达），请检查网络后刷新";

function cssVar(name, fb) {
  try {
    const v = getComputedStyle(document.documentElement)
      .getPropertyValue(name).trim();
    return v || fb;
  } catch (e) { return fb || "#888"; }
}

/* 从 mes_theme.css / app.css 的 CSS 变量取色板（明暗模式自动跟随）。
   语义色与全站徽标一致：--ok 绿 / --warn 黄 / --danger 红 / --accent 主色。

   ⚠ 别在这里加"oklch -> rgba"的转换：ECharts 5.5.1 支持 oklch（2026-10 用
   逐项对照实验验证过，数据在方案文档）；转成 sRGB 反而会裁掉广色域。
   柱子/折线"看不见"时先查柱宽与卡片高度，不要怀疑颜色。 */
function chartPalette() {
  return {
    text: cssVar("--text-2", "#94a3b8"),
    text3: cssVar("--text-3", "#64748b"),
    axis: cssVar("--line", "#1e293b"),
    split: cssVar("--line", "#1e293b"),
    accent: cssVar("--accent", "#6366f1"),
    /* 主色的浅档：热力图低档用它。独立取变量（--accent-glow 是 rgba 半透明），
       拿不到时退回 text-3 —— 宁可灰一点，也不要插值出黑块。 */
    accentGlow: cssVar("--accent-glow", "#94a3b8"),
    ok: cssVar("--ok", "#059669"),
    warn: cssVar("--warn", "#d97706"),
    danger: cssVar("--danger", "#dc2626"),
    panel: cssVar("--panel", "#0f172a"),
  };
}

/* CSS 变量里取到的可能是 #rrggbb、#rgb 或 oklch()。
   ECharts 的 areaStyle 渐变端点需要 rgba 字符串，只有十六进制能可靠转；
   遇到 oklch 这类现代色彩函数无法用正则解析 —— 返回 null，
   由调用方改用 cssRgba()（见下）交给 1×1 canvas 归一化。
   ⚠ 不许在这里加 "oklch -> rgba" 的手写转换：会裁掉广色域，
      而且 ECharts 5.5.1 本来就支持 oklch（chartPalette 上方有实测说明）。 */
function hexA(c, a) {
  if (typeof c !== "string") return null;
  const m = c.trim().match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (!m) return null;
  let h = m[1];
  if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  return "rgba(" + r + "," + g + "," + b + "," + a + ")";
}

/* 把任意 CSS 颜色归一化成带透明度的 rgba(...)。
   为什么需要：areaStyle 的渐变端点要交给 ECharts 画在 canvas 上，
   而 ui_spec.md:248 明禁把 color-mix() 直接传进去（会静默失效）。
   现代主题色是 oklch()，纯正则解析不了 —— 交给浏览器自己算：
   1×1 canvas 的 fillStyle 会解析任意 CSS Color 4 写法，再读回像素即可。
   这是 twin.js:260 同款做法，零新依赖，也不裁广色域函数本身的表达能力。
   ⚠ 拿不到 canvas（如离线冒烟测试的 stub）时返回 null，
      由调用方退化成「不给渐变」，绝不返回非法颜色串。 */
function cssRgba(c, alpha) {
  if (typeof c !== "string" || !c.trim()) return null;
  try {
    const cv = document.createElement("canvas");
    const ctx = cv.getContext && cv.getContext("2d");
    if (!ctx || typeof ctx.getImageData !== "function") return null;
    ctx.fillStyle = "#000";
    ctx.fillStyle = c.trim();
    ctx.fillRect(0, 0, 1, 1);
    const d = ctx.getImageData(0, 0, 1, 1).data;
    return "rgba(" + d[0] + "," + d[1] + "," + d[2] + "," + alpha + ")";
  } catch (e) { return null; }
}

/* =====================================================================
   工艺路线画布（AntV X6）
   ---------------------------------------------------------------------
   为什么用 X6 而不是自己用绝对定位画：工序是有向图（谁先谁后），
   需要自动连线、拖拽、增删点、吸附对齐，自研的 SVG 连线在这几个点上
   都会写出几百行且 bug 集中在 hit-test；X6 是专门做这个的。
   无构建约束下走 UMD 全局 window.X6。

   降级原则（必须做到）：接口 404 / 库里还没有 layout 数据时，
   **不能白屏**。此时用"只读列表 + 提示"顶上，用户至少还能看到工序顺序。 */
/* 两个第三方库的地址：**本地 vendor，不走 CDN**（2026-10-21 改）。
   原因：这块屏在厂区/车间内网用，连不上外网时图表与流程图会一起降级 ——
   用户当时看到的四个红框"图表组件未加载（CDN 不可达）"就是这个。
   文件在 `static/vendor/{echarts,x6}/`，由 base.html 的 <script> 标签直接引入。

   ⚠ 这两个常量**当前没有调用方**（历史遗留：早期是动态注入 script 的）。
   保留它们不是因为有用，而是为了**不再留一条指回 CDN 的地址** ——
   将来真要做懒加载时，照着这两个值用即可，不必再查一遍该用哪个源。 */
const X6_CDN = "vendor/x6/x6.min.js";
const ECHARTS_CDN = "vendor/echarts/echarts.min.js";

/* 画布节点尺寸：工业现场在 1366×768 的工控机上用，节点不能再小。

   为什么从 168×56 加宽到 200×64
   -----------------------------
   节点从"一行文字"改成了**卡片**（序号徽标 + 工序名 + 「车间 · 工时」副标题 +
   悬停操作按钮），168px 装不下"印刷一车间 · 2.00 h"，会折成两行把卡片撑破。
   200×64 是所有字段都能一行放下的最小尺寸。

   ⚠ 后端 mdm/views.py 的 NODE_W=168 / NODE_H=56 与这里的 200 / 64 **不一致，
   这是**故意的**，不是 bug，**不要去把任何一边改成另一边**：
     · 后端那两个常量只用于 `build_default_layout()` 生成**初始坐标**
       （`x = ORIGIN + i * (NODE_W + GAP_X)`），它**不校验**前端提交的宽高，
       所以 200 宽的节点照样能保存 —— 不存在"后端不认"的问题；
     · 前端 200 是卡片放得下文字的**下限**（168 会把"印刷一车间 · 2.00 h"
       挤成两行把卡片撑破）；后端 168 是"初始布局别排太散"的历史值。
     · 两者混用也不会重叠：200 < 168 + 90 = 258，间距只是从 90 缩到 58。
   要"对齐"只有一个正确做法：把后端 NODE_W 改成 200 并重新生成布局，
   那属于后端改动 + 需要重算既有坐标，**不是本次前端改造的范围**。
   换句话说：如果有人看到 168 vs 200 想"顺手修一下"，那才会真的把已布局的
   工艺路线坐标打散 —— 请把这条注释当护栏。 */
const NODE_W = 200, NODE_H = 64, GAP_X = 90, GAP_Y = 30;

/* 卡片节点的注册 shape 名。X6 内置的 HTML 节点（Shape.HTML），
   CDN 那份 @antv/x6@2.18.1 里 register('html') / register('html-view')
   都在，所以不需要引任何依赖。 */
const CARD_SHAPE = "mes-step-card";

/* =====================================================================
   单据追溯：各 stage 的条目列定义
   ---------------------------------------------------------------------
   追溯接口的 items 字段由后端固定（见 dashboard/trace.py），但**列是写死的
   就有坑**：后端加一个字段前端不会显示，删一个字段前端会多出一列"—"。
   这里给每个 stage 一份列定义（顺序即显示顺序），并由 traceRowCols()
   做一次"按实际数据裁剪"；接口新增字段须先补充业务列定义再展示。
   ===================================================================== */
const TRACE_STAGE_COLS = {
  order: [
    { prop: "doc_no", label: "订单号", link: { doc_type: "sales_order", no_prop: "doc_no" } },
    { prop: "customer", label: "客户" },
    { prop: "status_display", label: "状态", type: "badge" },
    { prop: "total_qty", label: "订单数量", align: "r" },
    { prop: "delivered_qty", label: "已交付", align: "r" },
    { prop: "progress_pct", label: "进度", type: "progress" },
    { prop: "delivery_date", label: "交期" },
  ],
  work_order: [
    { prop: "doc_no", label: "工单号", link: { doc_type: "work_order", no_prop: "doc_no" } },
    { prop: "workshop_display", label: "车间" },
    { prop: "machine_name", label: "机台" },
    { prop: "status_display", label: "状态", type: "badge" },
    /* 工单没有车间/机台：这两列原来写在这里，接口已不下发，留着就是两个恒空列
       （traceRowCols 虽然会按实际字段裁掉，但"留一份过期定义"迟早误导人）。 */
    { prop: "team", label: "班组" },
    { prop: "plan_qty", label: "计划", align: "r" },
    { prop: "finished_qty", label: "完工", align: "r" },
    { prop: "good_qty", label: "良品", align: "r" },
    { prop: "scrap_qty", label: "报废", align: "r" },
    { prop: "good_rate", label: "良品率", align: "r", suffix: "%" },
    { prop: "progress_pct", label: "进度", type: "progress" },
    { prop: "plan_start", label: "计划开工", type: "datetime" },
    { prop: "received", label: "入库", type: "receipt" },
  ],
  route_step: [
    { prop: "seq", label: "序号", align: "r" },
    { prop: "name", label: "工序名称" },
    { prop: "workshop_display", label: "车间" },
    { prop: "work_center", label: "工作中心" },
    { prop: "std_hours", label: "标准工时", align: "r", suffix: " h" },
    { prop: "qc_required", label: "需质检", type: "bool" },
  ],
  report: [
    { prop: "quality_batch_no", label: "质检批次" },
    { prop: "wo_no", label: "工单号", link: { doc_type: "work_order", no_prop: "wo_no" } },
    { prop: "step_name", label: "工序" },
    { prop: "status_display", label: "状态", type: "badge" },
    { prop: "qty", label: "报工数量", align: "r" },
    { prop: "unit", label: "单位" },
    { prop: "good_qty", label: "良品", align: "r" },
    { prop: "scrap_qty", label: "报废", align: "r" },
    { prop: "operator", label: "报工人" },
    { prop: "remark", label: "备注" },
    { prop: "reverse_reason", label: "冲销原因" },
    { prop: "reported_at", label: "报工时间", type: "datetime" },
  ],
  qc: [
    { prop: "wo_no", label: "工单号", link: { doc_type: "work_order", no_prop: "wo_no" } },
    { prop: "qc_type_display", label: "质检类型" },
    { prop: "result_display", label: "结果", type: "badge" },
    { prop: "qty_checked", label: "检验数量", align: "r" },
    { prop: "qty_defect", label: "不良数量", align: "r" },
    { prop: "defect_desc", label: "缺陷描述" },
    { prop: "inspector", label: "检验员" },
    { prop: "inspected_at", label: "检验时间", type: "datetime" },
  ],
  batch_qc: [
    { prop: "wo_no", label: "工单号" },
    { prop: "dispatch_no", label: "派工单" },
    { prop: "batch_no", label: "批次" },
    { prop: "quantity", label: "批次数量", align: "r" },
    { prop: "unit", label: "单位" },
    { prop: "uninspected", label: "未检", align: "r" },
    { prop: "good", label: "合格", align: "r" },
    { prop: "pending_defect", label: "待处理不良", align: "r" },
    { prop: "scrapped", label: "报废", align: "r" },
  ],
  batch_qc_event: [
    { prop: "wo_no", label: "工单号" }, { prop: "dispatch_no", label: "派工单" },
    { prop: "batch_no", label: "批次" }, { prop: "record_no", label: "记录" },
    { prop: "source_no", label: "来源记录" }, { prop: "kind_display", label: "类型" },
    { prop: "quantity", label: "数量", align: "r" }, { prop: "good_qty", label: "合格", align: "r" },
    { prop: "unit", label: "单位" }, { prop: "remark", label: "处理说明" },
    { prop: "actor", label: "操作人" }, { prop: "created_at", label: "时间", type: "datetime" },
  ],
  batch_source: [
    { prop: "source_dispatch", label: "来源派工" }, { prop: "source_batch", label: "来源批次" },
    { prop: "target_dispatch", label: "目标派工" }, { prop: "target_batch", label: "目标批次" },
    { prop: "quantity", label: "投入数量", align: "r" }, { prop: "unit", label: "来源单位" },
    { prop: "status_display", label: "状态" }, { prop: "revoke_reason", label: "撤销原因" },
    { prop: "revoked_by", label: "撤销人" }, { prop: "revoked_at", label: "撤销时间", type: "datetime" },
  ],
  stock_in: [
    { prop: "movement_no", label: "流水号" },
    { prop: "material_code", label: "物料编码" },
    { prop: "batch_no", label: "批次" },
    { prop: "quantity", label: "数量", align: "r" },
    { prop: "unit_display", label: "单位", align: "r" },
    { prop: "location_code", label: "库位" },
    { prop: "ref_no", label: "来源单号" },
    { prop: "operator", label: "操作人" },
    { prop: "created_at", label: "时间", type: "datetime" },
  ],
  ship: [
    { prop: "movement_no", label: "流水号" },
    { prop: "material_code", label: "物料编码" },
    { prop: "batch_no", label: "批次" },
    { prop: "quantity", label: "数量", align: "r" },
    { prop: "unit_display", label: "单位", align: "r" },
    { prop: "location_code", label: "库位" },
    { prop: "ref_no", label: "来源单号" },
    { prop: "operator", label: "操作人" },
    { prop: "created_at", label: "时间", type: "datetime" },
  ],
  bom: [
    { prop: "level", label: "层级", align: "r" },
    { prop: "material_code", label: "物料编码" },
    { prop: "material_name", label: "物料名称" },
    { prop: "quantity", label: "单位用量", align: "r" },
    { prop: "loss_rate", label: "损耗率", align: "r", suffix: "%" },
    { prop: "net_quantity", label: "净用量", align: "r" },
    { prop: "unit", label: "单位", align: "r" },
  ],
  inventory: [
    { prop: "batch_no", label: "批次" },
    { prop: "location_code", label: "库位" },
    { prop: "warehouse_name", label: "仓库" },
    { prop: "quantity", label: "数量", align: "r" },
    { prop: "unit_display", label: "单位", align: "r" },
    { prop: "updated_at", label: "更新时间", type: "datetime" },
  ],
  movement: [
    { prop: "movement_no", label: "流水号" },
    { prop: "mtype_display", label: "类型", type: "badge" },
    { prop: "material_code", label: "物料编码" },
    { prop: "batch_no", label: "批次" },
    { prop: "quantity", label: "数量", align: "r" },
    { prop: "unit_display", label: "单位", align: "r" },
    { prop: "location_code", label: "库位" },
    { prop: "ref_no", label: "来源单号" },
    { prop: "operator", label: "操作人" },
    { prop: "created_at", label: "时间", type: "datetime" },
  ],
  sales_order: [
    { prop: "doc_no", label: "订单号", link: { doc_type: "sales_order", no_prop: "doc_no" } },
    { prop: "customer", label: "客户" },
    { prop: "status_display", label: "状态", type: "badge" },
    { prop: "total_qty", label: "订单数量", align: "r" },
    { prop: "delivery_date", label: "交期" },
  ],
};

TRACE_STAGE_COLS.material_issue = [{ prop: "wo_no", label: "工单号", link: { doc_type: "work_order", no_prop: "wo_no" } }, ...TRACE_STAGE_COLS.movement];
TRACE_STAGE_COLS.material_return = TRACE_STAGE_COLS.material_issue;
TRACE_STAGE_COLS.step_output = [
  { prop: "wo_no", label: "工单号", link: { doc_type: "work_order", no_prop: "wo_no" } },
  { prop: "order_no", label: "单号" }, { prop: "source_no", label: "来源单号" },
  { prop: "kind", label: "业务" }, { prop: "status_display", label: "状态", type: "badge" },
  { prop: "material_code", label: "物料编码" }, { prop: "batch_no", label: "批次" },
  { prop: "plan_qty", label: "计划数量", align: "r" }, { prop: "received_qty", label: "实收数量", align: "r" },
  { prop: "putaway_qty", label: "已上架", align: "r" }, { prop: "moved_qty", label: "已移库", align: "r" },
  { prop: "unit_display", label: "单位" },
];

/* 按 stage 的实际 items 裁剪列定义：
   - 定义里有的键，按定义顺序显示（即使这一条记录该字段为空也保留列，
     因为同 stage 内不同记录字段可能不一致，列必须对齐才读得下去）
   - 数据里出现但定义里没有的内部键不作为表头显示 */
function traceRowCols(stageKey, items) {
  const def = TRACE_STAGE_COLS[stageKey] || [];
  const keys = {};
  (items || []).forEach((it) => {
    if (it && typeof it === "object") {
      Object.keys(it).forEach((k) => { keys[k] = true; });
    }
  });
  return def.filter((c) => keys[c.prop] !== undefined || c.always);
}

/* ---------- 通用工具 ---------- */
const fmt = (v) => (v === null || v === undefined || v === "" ? "—" : v);

/* DRF 的 DecimalField 默认序列化成字符串（COERCE_DECIMAL_TO_STRING=True），
   所以这里要同时兼容 number 与"纯数字字符串"，否则数量列既不格式化也不等宽。 */
function isNumLike(v) {
  if (typeof v === "number") return isFinite(v);
  if (typeof v !== "string") return false;
  const s = v.trim();
  return s !== "" && /^-?\d+(\.\d+)?$/.test(s) && isFinite(Number(s));
}
function fmtNum(v) {
  if (!isNumLike(v)) return fmt(v);
  return Number(v).toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}
const num = fmtNum;

/* 完工二次确认的文案（纯函数，方便单测 / 也避免模板里拼字符串）。
   规则（产品侧口径）：**必须写清后果，禁止"确定吗"** ——
     · 未达标：报"还差多少"，并点明后果是"不可撤销、无法继续报工"；
     · 达标/超额：报完成率（(done/plan) 四舍五入）。
   数字一律从行数据取，不写死：
     · 工单列表用 finished_qty，派工单列表用 done_qty —— 两个页面共用这一个
       "完工" 动作，所以两种字段名都要认（优先 done_qty）。
     · plan_qty 为 0 或缺失时不给百分比（除零会算出 Infinity/NaN，比不显示更糟）。 */
function finishConfirmText(row) {
  const r = row || {};
  const done = Number((r.done_qty !== undefined && r.done_qty !== null)
    ? r.done_qty : r.finished_qty) || 0;
  const plan = Number(r.plan_qty) || 0;
  const head = "确认完工？本单已完成 " + fmtNum(done) + " / 计划 " + fmtNum(plan);
  if (plan > 0 && done < plan) {
    return head + "，还差 " + fmtNum(plan - done) + " 个，完工后不可撤销、无法继续报工。";
  }
  const pct = plan > 0 ? Math.round((done / plan) * 100) : 0;
  return head + (plan > 0 ? "（" + pct + "%）" : "") + "，完工后不可撤销。";
}

/* 2025-10-17T00:43:12.123456+08:00 -> 2025-10-17 00:43 */
function fmtDT(v) {
  if (!v) return "—";
  const s = String(v);
  const m = s.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
  return m ? m[1] + " " + m[2] : s;
}

/* 纯日期。为什么要单独一个而不是复用 fmtDT：
   DRF 的 DateField 序列化出来是 "2026-11-25"，看着没事 —— 但只要模型上是
   DateTimeField（工单的 plan_start / plan_end 就是），字符串是
   "2026-11-25T00:00:00Z"，直接显示会得到 "2026-11-25 00:00"，
   整列都在喊零点，看不出"哪天"。（本轮实测踩到过。）
   列表上标 type:"date" 的列一律走这个，只留日期部分。 */
function fmtDate(v) {
  if (!v) return "—";
  const s = String(v);
  const m = s.match(/^(\d{4}-\d{2}-\d{2})/);
  return m ? m[1] : s;
}

/* 把后端返回的 detail / 字段级错误拍平成一句人话 */
function errText(data) {
  if (!data) return "";
  const d = data.detail !== undefined ? data.detail : data;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map(errText).join("；");
  if (typeof d === "object") {
    return Object.keys(d)
      .map((k) => (k === "detail" || k === "non_field_errors" ? "" : k + "：") + errText(d[k]))
      .join("；");
  }
  return String(d);
}

/* 取 unfold 的配色 store。
   注意：全局**不存在** window.$store —— unfold_palette.js 注册的是 Alpine store，
   只能通过 Alpine.store("palette") 取；Alpine 未就绪时返回 null。
   此前写成 `window.$store.palette` 会抛 TypeError，导致 mesApp.init() 整体失败、
   页面永远停在 loading（表现为"所有功能都显示不出来"）。 */
function paletteStore() {
  try {
    return window.Alpine && window.Alpine.store
      ? window.Alpine.store("palette")
      : null;
  } catch (e) {
    return null;
  }
}

/* 与 unfold_palette.js 共用同一个 localStorage key，
   保证 /app/ 与内嵌 /admin/ 的配色一致。
   ⚠ twin.js（数字孪生大屏，独立页）**逐字镜像**了下面 PALETTE_MAP 的色值表
   （它不加载 app.js，只能自己写一遍）。改这张表 = 必须同步 twin.js，
   否则主应用与大屏会出现两种主色。smoke 里有一条断言盯着这个一致性。 */
const PALETTE_KEY = "unfoldPalette";
/* 6 套配色 × [accent, primary-500, primary-400]。
   单独提成模块级常量（原来内联在 applyPaletteVars 里）是为了：
     1) twin.js 的镜像可以逐字对照；
     2) 冒烟测试能直接断言"每个值都是 hex、每套正好 3 个"，
        不用去 parse 函数体。

   ⚠ 已知的历史不一致（不是这次引入的，改动前就存在）：
   `--color-primary-500/400` 有**两个写入方** —— unfold_palette.js 写整套
   50~950 色阶，applyPaletteVars 又写这两个值。本表里的第 2/3 个色值其实
   是 unfold 色阶的 **400/300**（浅一档），所以谁后写谁生效：实测正常加载时
   是 unfold_palette.js 生效（500 拿到真 500），而 twin.js 上没有它，
   拿到的就是浅一档。要修需要一次把三方（app / unfold / twin 镜像）对齐，
   并接受全站浅色按钮变深半档 —— 不在本轮范围内。 */
const PALETTE_MAP = {
  indigo:  ["#6366f1", "#818cf8", "#a5b4fc"],
  emerald: ["#10b981", "#34d399", "#6ee7b7"],
  amber:   ["#f59e0b", "#fbbf24", "#fcd34d"],
  rose:    ["#f43f5e", "#fb7185", "#fda4af"],
  cyan:    ["#06b6d4", "#22d3ee", "#67e8f9"],
  violet:  ["#8b5cf6", "#a78bfa", "#c4b5fd"],
};

/* 状态 -> 徽标色（全系统统一语义色）
   绿系：运行/进行中/生产中/合格/已完成/正常
   黄系：待排产/未开始/暂停
   中性：待机（设备可用，但未运行）
   红系：故障/停机/不合格/已取消
   其余走 info / mute。布尔值单独处理（如"启用"列）。

   顺序很关键：**否定词必须先判**。
   "不合格"里包含"合格"，若先测正向词会命中绿色 —— 质检不合格的
   报工记录在总览里显示成一片绿，等于把最该报警的信息静音了。
   同理"已停用"含"启用"（这里不参与）、"不可用"这类也要留意。 */
function badgeCls(s) {
  if (s === true) return "ok";
  if (s === false) return "mute";
  if (!s) return "mute";
  /* 红系优先：把带否定前缀的词先摘出来判。
     「失败」也归红：调度单提交失败是**要人处理的异常**（缺料/仓库系统拒单），
     落在蓝色 info 里跟"待提交"一个颜色，等于没人会去点它。
     「超派」同理：正常流程后端会拒绝，真出现了就是必须人工处理的异常
     （多派的数量会实打实变成库存差异），不能落在蓝色里当普通状态。 */
  if (/不合格|不合格品|故障|停机|已取消|已报废|逾期|超期|异常|停用|驳回|失败|超派/.test(s)) return "err";
  /* 派工状态里「完全派工」要单独判：它含"完全"不含"完成"，
     ok 组那句 /完成/ 匹配不到它。用 ^...$ 锚定，避免误伤
     "部分完全"这类将来可能出现的组合词。 */
  if (/^完全派工$/.test(s)) return "ok";
  /* 「待派工」**不**在这里开特例：派工单自己的状态里也有「待派工」（未开工），
     两处必须是同一个颜色，否则同一个人在工单列表和派工单列表看到两种色，
     会以为它们不是同一件事。它走下面的兜底 -> info（中性待办），正合适。 */
  if (/^待机$/.test(s)) return "mute";
  if (/待排产|未开始|未入库|暂停|部分|让步/.test(s)) return "warn";
  /* 派工单终态「已完工」用 muted 降噪：现场要一眼看到的是执行中/暂停的活，
     已完工的单已经不需要动作，灰色既不抢眼也不误导。 */
  if (/已完工/.test(s)) return "mute";
  if (/运行|进行中|生产中|执行中|合格|已完成|完成|正常|启用|已启用/.test(s)) return "ok";
  return "info";
}
/* 布尔列的文案：true -> 启用，false -> 停用（统一走 badgeCls 配色） */
function boolText(v) { return v === true ? "启用" : (v === false ? "停用" : "—"); }

/* 模型资产行到底是哪一种东西（缺陷 5，2026-10-29 走查）。
   为什么需要它：这一页把四种**语义完全不同**的资产摊在同一张表里 ——
     · CANVAS-…        画布草稿（用户自己搭的场景）
     · TEMPLATE-…      模板（"我的模板"里一键新建副本用的）
     · LIB-KENNEY-…    组件库模型（Kenney CC0，内置资源）
     · 其它            导入的三维模型（真资产，有版本 / 转换记录）
   实测抽屉里 51 行、50 个「删除」按钮，title 与读屏名**全是同一个"删除"**：
   读屏用户按 Tab 过去听到 "删除 删除 删除"，鼠标用户要到确认框才知道删的是什么。
   判据只认编码前缀 —— 这是后端建资产时写死的（twin/scene_editor_views.py 里的
   'CANVAS-'/'TEMPLATE-'，twin_install_library.py 里的 'LIB-KENNEY-'），
   不猜 asset_type（那是业务分类，不是这几类的区分依据）。
   ⚠ 不新增后端字段、不改数据库：这一层纯粹是"把已有信息说清楚"。 */
const TWIN_ASSET_KINDS = [
  { prefix: "CANVAS-", label: "画布", tip: "画布草稿：删掉它会连同模型版本与组件配置一起消失" },
  { prefix: "TEMPLATE-", label: "模板", tip: "模板：删掉它不影响已经用它建出来的画布副本" },
  { prefix: "LIB-KENNEY-", label: "模型库", tip: "组件库内置模型（Kenney CC0）：删掉后左侧组件库里就没有它了" },
];
function twinAssetKindOf(row) {
  const code = String((row && (row.code || row.asset_code)) || "");
  const hit = TWIN_ASSET_KINDS.find((k) => code.indexOf(k.prefix) === 0);
  return hit || { label: "导入模型", tip: "导入的三维模型：删掉它会连同全部版本、转换记录与组件配置一起消失" };
}

/* =====================================================================
   模态表单字段定义
   ---------------------------------------------------------------------
   报工与出入库原本用 window.prompt() 输入，工业现场（戴手套/触屏/大屏）
   根本不可用，且无法做必填校验、无法展示后端 detail。改为统一模态表单。
   ===================================================================== */
const REPORT_FIELDS = [
  { key: "qty", label: "报工数量", type: "number", required: true, min: 0.01,
    ph: "本次完工数量，必填" },
  { key: "good_qty", label: "良品数量", type: "number", min: 0,
    ph: "留空则等于报工数量" },
  { key: "scrap_qty", label: "报废数量", type: "number", min: 0, ph: "默认 0" },
  { key: "step_name", label: "工序名称", ph: "如：印刷 / 复合 / 分切" },
  { key: "seq", label: "工序序号", type: "number", ph: "可留空" },
  /* 派工单：**不是**可选项的语义取决于工单有没有派工单 ——
     后端 mes/services.report_progress 的现行规则：
       · 工单已有派工单 → 报工必须指定是哪一张（否则 400：产量要落到具体
         车间/机台，不然那张派工单的进度永远是 0）
       · 工单没有任何派工单 → 仍允许整批报工
     所以标签由 loadDispatchOptions 按实际加载到的选项动态改写，
     这里只声明"是个下拉"，不写任何"留空 = 整批报工"的固定说法。 */
  { key: "dispatch", label: "派工单", type: "select", options: [] },
  { key: "operator", label: "报工人", required: true, ph: "默认当前登录人" },
  { key: "remark", label: "备注" },
];

/* ===== 组织架构：三类实体的表单字段 =====
   字段名对 mdm/serializers.py：
     OrgUnit  → code(仅新建) / name / kind / parent / workshop / leader / sort / is_active
     Position → org_unit / name / code / headcount / is_active
     Employee → employee_no(仅新建) / name / org_unit / position / phone / email /
                hire_date / is_active
   下拉一律传**对象数组**（{value,label}）：本项目的 options() 收对象，
   传字符串会生成 <option value="undefined">，表现为"下拉选不中、保存永远是最初值"。 */
const ORG_KIND_OPTIONS = [
  /* 2026-11-24：「厂区」改为「工厂（Plant）」—— 这一层是独立核算单位（11 个工厂各独立核算），
     不是地理厂区。孪生空间树那一套（TWIN_NODE_TYPE_OPTIONS）里的 site 才是"厂区"，两者不要混。 */
  { value: "group", label: "集团" }, { value: "site", label: "工厂" },
  { value: "dept", label: "部门" }, { value: "team", label: "科室/车间" },
];
const YESNO_OPTIONS = [{ value: "1", label: "启用" }, { value: "0", label: "停用" }];

const ORGUNIT_FIELDS = [
  { key: "code", label: "编码", requiredCreate: true, ph: "如 dept_prod（建后不可改）" },
  { key: "name", label: "名称", required: true, ph: "如 生产部" },
  { key: "kind", label: "类型", type: "select", required: true, options: ORG_KIND_OPTIONS },
  { key: "parent", label: "上级", type: "select", options: [] },
  { key: "workshop", label: "对应车间", type: "select", options: [] },
  { key: "leader", label: "负责人" },
  { key: "sort", label: "排序", type: "number", ph: "越小越靠前" },
  { key: "is_active", label: "状态", type: "select", options: YESNO_OPTIONS },
];

const POSITION_FIELDS = [
  { key: "name", label: "岗位名称", required: true, ph: "如 印刷机长" },
  { key: "code", label: "岗位编码", ph: "可留空" },
  { key: "headcount", label: "编制人数", type: "number", min: 0 },
  { key: "is_active", label: "状态", type: "select", options: YESNO_OPTIONS },
];

const EMPLOYEE_FIELDS = [
  { key: "employee_no", label: "工号", requiredCreate: true, ph: "如 E1001（建后不可改）" },
  { key: "name", label: "姓名", required: true },
  { key: "org_unit", label: "所属部门", type: "select", required: true, options: [] },
  { key: "position", label: "岗位", type: "select", options: [] },
  { key: "phone", label: "手机" },
  { key: "email", label: "邮箱", type: "email" },
  { key: "hire_date", label: "入职日期", type: "date" },
  { key: "is_active", label: "状态", type: "select", options: YESNO_OPTIONS },
];

/* BOM 行的可编辑列 —— 与后端 mdm/serializers.py 的 BomSerializer.WRITABLE_FIELDS
   一一对应：{quantity, loss_rate, unit, remark}。
   **不可写的**：product / parent / material / level / path（改了会让树层级错乱，
   后端会静默忽略 —— 那种"能点能填但存不上"比只读更糟，所以这几列在模板里
   连编辑入口都不给）。
   为什么单独一组而不是塞进 PAGES.products.WRITABLE_CELLS：
   产品列表与 BOM 明细是两张表、两个端点（/mdm/products/ vs /mdm/boms/），
   混在一起就得在每处判断"这是哪个表的行"。 */
const BOM_CELLS = [
  { prop: "quantity", label: "用量", type: "number", min: 0.000001 },
  { prop: "loss_rate", label: "损耗率(%)", type: "number", min: 0, max: 100 },
  { prop: "unit", label: "单位", type: "text" },
  { prop: "remark", label: "备注", type: "text" },
];
/* 模板里按 prop 取列对象用（Alpine 表达式里不能直接拿模块常量） */
const BOM_COL = {};
BOM_CELLS.forEach(function (c) { BOM_COL[c.prop] = c; });

/* 字典项（产品分类 / 计量单位）的表单字段 —— 字段名**照真接口**：
   GET /common/dict-items/ 返回 {id, dict_type, dict_type_code, code, label,
   value, sort_no, is_active, remark}。
   ⚠ 不是 type/type_id/sort（我先前按契约猜的三个都错），见提交说明。
   code 只在新建时可填：产品表/BOM/库存引用的都是 code，改 code 会让引用方变孤儿。 */
const DICT_ITEM_FIELDS = [
  { key: "code", label: "编码", requiredCreate: true, createOnly: true,
    /* lockedNote：模板默认给"需要编辑权限"，但 code 被锁**不是权限问题**，
       是引用锚点不能改 —— 写错原因会让人去申请权限（team-lead 实测到这点）。 */
    lockedNote: "编码建后不可改（产品/BOM/库存按它引用）",
    ph: "如 pouch / kg（建后不可改）" },
  { key: "label", label: "显示名", required: true, ph: "如 背心袋 / 千克" },
  { key: "value", label: "附加值", ph: "可留空（多数分类用不到）" },
  { key: "sort_no", label: "排序", type: "number", ph: "越小越靠前" },
  { key: "is_active", label: "状态", type: "select", options: [
    { value: "1", label: "启用" }, { value: "0", label: "停用" }] },
  { key: "remark", label: "备注", span: "all" },
];

const MOVE_FIELDS = [
  { key: "location", label: "库位", type: "select", required: true, options: [] },
  { key: "quantity", label: "数量", type: "number", required: true, min: 0.01 },
  { key: "batch_no", label: "批次号" },
  { key: "remark", label: "备注" },
];

/* 改派工数量：**只有一个字段**，因为它不是普通 PATCH。
   后端 POST /mes/dispatches/{id}/change-qty/ 会跑防超派校验，
   并把 work_order_plan / dispatched_total 一起返回（前端拿它直接更新父行）。
   单独一份字段定义而不是复用 PAGES.dispatches.editForm：
   派工数量在改单表单里**故意不存在**（那条路径写不进去，还会静默成功），
   混进同一个表单就会让人以为"在编辑弹窗里也能改数量"。 */
const DQTY_FIELDS = [
  { key: "plan_qty", label: "计划数量", type: "number", required: true, min: 0.01,
    ph: "本张派工单的计划量；改小到小于已完工量会被后端拒绝" },
];

/* 完工补入库：物料/批次/车间/ref_no 全部由后端从工单推导
   （batch_no 固定为 wo_no，是幂等与批次追溯的锚点，前端不得覆盖），
   前端只选库位与数量；两者都可留空由后端自动取。
   数量上限 = unreceived_qty，打开弹窗时按当前行写入 max。 */
const RECEIVE_FIELDS = [
  { key: "location", label: "入库库位（可留空自动分配）", type: "select", options: [] },
  { key: "qty", label: "入库数量", type: "number", min: 0.01,
    ph: "留空 = 剩余未入库全部" },
  { key: "remark", label: "备注" },
];

/* 发货：qty 必填且没有默认值（发货不该有"默认全发"），
   上限取 /shippable 返回的 shippable_qty，打开弹窗时写入 max。
   location（库位）由后端强制必填（缺了会 400「请选择发货库位」），
   所以这里也标 required，避免用户提交后才被拦。 */
const SHIP_FIELDS = [
  { key: "qty", label: "发货数量", type: "number", required: true, min: 0.01 },
  { key: "location", label: "出库库位（成品仓）",
    type: "select", required: true, options: [] },
  { key: "remark", label: "备注" },
];

/* 销售订单转工单：只有 plan_qty 必填，上限 = releasable_qty。
   **不再有车间 / 机台 / 班组** —— 单据层级是：
     销售订单 →（部门间单据转换，不指定车间机台）→ 生产工单 →（派工）→ 派工单
   工单属于生产部门，"在哪个车间、上哪台机"要到派工才成立；转单时指定它们
   是业务上不成立的东西。
   后端会 400 拒绝（不是静默忽略）：传 workshop / machine_id 会被拦，
   文案是"转工单不再接受…车间与机台已挪到「派工」这一步"。这比忽略好 ——
   忽略的话建单照样成功，用户以为车间设上了，是最忌讳的"200 但字段没生效"。
   注意不暴露 plan_start/plan_end —— 后端是 DateTimeField，
   日期输入框给的 "YYYY-MM-DD" 有解析失败风险，交给后端默认即可。 */
const CONVERT_FIELDS = [
  { key: "plan_qty", label: "计划数量", type: "number", required: true, min: 0.01 },
  { key: "production_plan", label: "生产方案", type: "select", options: [] },
];

/* 工单派工：一次提交单条 plans（防超派/工单行锁都在后端事务里做，
   前端不本地算"还能派多少"，只把计划数量送过去，超了由后端 400 原文拦截）。
   机台按所选车间联动加载，team 默认工单班组，workshop 默认工单车间。 */
const DISPATCH_FIELDS = [
  { key: "step_id", label: "工序", type: "select", required: true, options: [] },
  { key: "workshop", label: "执行车间", type: "select", required: true, options: [] },
  /* 机台必填：这个弹窗一次只提交**一条** plans（见 saveDispatch），不存在
     "按工序逐行填、有的行不需要机台"的结构；而"已派工但无机台"的单点开工必被后端拒
     （"还没指定机台"），事后能补的入口又只有这一条。所以统一必填。
     ⚠ 若将来真出现"不需要机台的工序"（如质检入库），正确做法是**按工序决定**必填，
     而不是把这一条改回可留空 —— 改回去等于重新制造"界面允许、开工时被拒"的死结。 */
  { key: "machine_id", label: "机台（按车间联动）", type: "select", required: true, options: [] },
  { key: "team", label: "班组" },
  { key: "plan_qty", label: "派工数量", type: "number", required: true, min: 0.01 },
  { key: "remark", label: "备注" },
];

/* =====================================================================
   工序（ProcessRoute 下的道次）表单字段
   ---------------------------------------------------------------------
   工序列表视图与流程图视图**共用这一份字段定义**：
   列表里的"编辑"和画布上双击节点改名弹的是同一个表单，
   字段不一致就会出现"从图上改完到列表里字段没了"这种错觉。

   seq 刻意**不在表单里**：顺序由"上移 / 下移"表达，
   让用户手填序号等于让两个人同时改顺序时打架（MES 里这是常事）。
   workshop 下拉的 options 在 openStepForm() 时从 choices.workshops 挂载。
   qc_required 用下拉而不是勾选框：手电/触屏场景下勾选框太难点，
   且"是/否"比"启用/停用"更符合"是否需要质检关卡"的语义。 */
const STEP_FIELDS = [
  { key: "name", label: "工序名称", required: true, ph: "如：印刷 / 复合 / 分切" },
  /* 工序类型（2026-10-27）：制布/凹印/淋膜/制袋/质检入库。
     为什么要它：倒扣按**工序类型**找"这道工序吃哪些料"（BOM 行的 `operation`）。
     没指定 = 这道工序不吃料、也不参与倒扣 —— 而这个后果**不会报错**，
     所以标签里必须写清"不指定就不扣料"，不能只写个空下拉。
     options 在 openStepForm() 时从 choices.operations 挂载。 */
  { key: "operation", label: "工序类型", type: "select", options: [],
    ph: "不指定 → 这道工序不扣料" },
  { key: "workshop", label: "执行车间", type: "select", options: [] },
  { key: "work_center", label: "工作中心", ph: "如：印刷机 1#" },
  { key: "std_hours", label: "标准工时", type: "number", min: 0, step: "0.01",
    suffix: "h", ph: "单件标准工时" },
  { key: "std_rate", label: "标准节拍", type: "number", min: 0, step: "0.01",
    suffix: "件/h", ph: "该工序的产能节拍" },
  { key: "qc_required", label: "需质检", type: "select", options: [
    { value: "false", label: "否（直通）" },
    { value: "true", label: "是（设质检关卡）" },
  ] },
  /* 工序产出四列（2026-11-20 P0-2）：以前只能靠迁移/命令写，业务无法自助改。
     它们决定"这道工序做完货去哪"——改错不会报错（入库去向悄悄变），
     所以必须给出可读的下拉而不是让人填 id。选项在 openStepForm 挂载。 */
  { key: "output_mode", label: "产出处理", type: "select", options: [] },
  { key: "output_product", label: "产出物", type: "select", options: [] },
  { key: "output_warehouse", label: "入库仓", type: "select", options: [] },
  { key: "default_machine", label: "默认机台", type: "select", options: [] },
  { key: "remark", label: "备注", ph: "工艺要求、检验标准等" },
];

/* 表单网格跨度规则已拆到 static/js/form_layout.js（纯函数、无 Alpine 依赖）：
   fieldSpanKind() / formSpans() / FIELD_FULL_KEYS / FIELD_WIDE_KEYS /
   FORM_STRETCH_PUSHED 都在那个文件里，本文件只调用，不重复定义。
   加载顺序见 templates/app/base.html：form_layout.js **必须在 app.js 之前**，
   否则 openDlg() 里调用 formSpans() 会报 undefined（打开任何表单弹窗都会炸）。
   规则说明（谁占 1 列 / 2 列 / 整行、成对字段为何不许拆行）也写在那边的注释里。 */

/* =====================================================================
   孪生配置（一级菜单）用到的三个口径常量
   ---------------------------------------------------------------------
   为什么单独提到 PAGES 外面：下拉选项的取值属于**接口契约**，不是页面装饰。
   它一旦和后端枚举不一致，前端不会报错，只会"选完变空表" —— 那种安静的错误
   最难查。所以三个常量集中在一处、写清出处，方便和后端对完之后一次改掉。

   ⚠ 契约现状（2026-10-22）：`twin/models.py` 还是空文件，NodeType 枚举尚未定稿。
     下面的值取自 twin/models.py 文件头那句「厂区 / 车间 / 产线 / 设备 / 库位」，
     zone 直接复用 common/enums.py::Workshop 的 7 个车间 code（本项目所有数据
     隔离都按 workshop 走，另造一套"区域"码等于给同一件事加第二个命名体系）。
     后端定稿后**只改这三张表**，页面代码一行都不用动。
   ===================================================================== */
const TWIN_NODE_TYPE_OPTIONS = [
  { value: "site", label: "厂区" },
  { value: "workshop", label: "车间" },
  { value: "line", label: "产线" },
  { value: "machine", label: "设备" },
  { value: "location", label: "库位" },
];
/* 与 common/enums.py::Workshop 逐项对应（码 -> 名）。
   label 写中文名而不是码，是因为下拉框给现场看：现场认「制布车间」，不认 fabric。 */
const TWIN_ZONE_OPTIONS = [
  { value: "fabric", label: "制布车间" },
  { value: "coating", label: "淋膜车间" },
  { value: "flexo", label: "柔印车间" },
  { value: "bag", label: "制袋车间" },
  { value: "blown", label: "吹膜车间" },
  { value: "print", label: "凹印车间" },
  { value: "composite", label: "复合车间" },
];

/* 取第一个「有值」的字段。为什么需要它：
   孪生三个接口的**字段名还没定稿**（twin/models.py 当前是空文件），契约只给了
   列的中文含义（编码/版本数/三角形数…）。后端落地时把 version_count 叫成
   versions_count 完全可能 —— 那不会报错，只会让整列静默变「—」，
   而「—」在表格里看起来就像"这条数据没有这个值"，是最难查的一类假数据。
   所以这里按同义字段宽进：有就用，没有就下一候选。
   ⚠ 这是**临时适配层**：后端字段定稿后应把候选数组收成一个名字，
     否则它会把"后端改名"这件事悄悄吃掉，以后没人知道契约到底叫什么。 */
function pickField(row, keys) {
  for (let i = 0; i < keys.length; i++) {
    const v = row ? row[keys[i]] : undefined;
    if (v !== undefined && v !== null && v !== "") return v;
  }
  return undefined;
}

/* 布尔字段归一：后端可能给 true/false、1/0、"true"/"false"，也可能压根不给
   （只给 model_count）。三种都要能落到 是 / 否 / 不知道 三个状态上 ——
   "不知道"必须是 null（模板显示「—」），不能兜成 false，
   否则"还没算出来"会被读成"没有模型"，那是两个相反的结论。 */
function normalizeBool(v, row) {
  if (v === true || v === false) return v;
  if (typeof v === "number") return v !== 0;
  if (typeof v === "string") {
    const s = v.trim().toLowerCase();
    if (["true", "1", "yes", "y", "是", "有", "可绑"].indexOf(s) >= 0) return true;
    if (["false", "0", "no", "n", "否", "无", "不可绑"].indexOf(s) >= 0) return false;
  }
  if (v === undefined || v === null) {
    if (row && typeof row.model_count === "number") return row.model_count > 0;
    return null;
  }
  return null;
}

/* =====================================================================
   页面配置
   ---------------------------------------------------------------------
   列定义（cols）里**刻意不再写 width**：
     · 默认由内容决定宽度（table-layout:auto）。原来每列硬编码 80/110/130px，
       看着整齐，实际"状态"占 90px 空一半、"工单号"被截断——两头都难受；
     · 少数需要更宽/更窄的列，由用户拖表头的拖拽手柄自己调，
       调完按页面存 localStorage（见 colDragStart / loadColW）。
   列上只保留"语义"：prop / label / align / type / link / suffix。
   ===================================================================== */
const PAGES = {
  smart_workbench: {title:"智能工作台", icon:"space_dashboard"},
  purchase_overview: {title:"采购总览",icon:"monitoring"},
  purchase_demands: {title:"采购需求",icon:"assignment"},
  purchase_orders: {title:"采购订单",icon:"receipt_long"},

  crm_overview: {title:"销售总览",icon:"monitoring"},
  crm_opportunities: {title:"销售机会",icon:"trending_up"},

  /* =====================================================================
     项目管理（PM，2026-10-31 新增）—— 三个视图，一份内容
     ---------------------------------------------------------------------
     规格：report/pm_module_spec.md §4.1（页面清单）/ §4.3（菜单落位）
     三个 id 与规格建议的菜单键**完全一致**（pm_projects / pm_gantt / pm_my），
     这样后端 dashboard/roles.py::MENUS 一旦加上同名项，侧边栏就是"后端下发"的
     真菜单；在那之前靠 navGroup 兜底注入（见 injectNavPages 的注释：
     作用是在后端改动落地之前，这三页就能被点开验收，不会出现
     "页面做完了但侧边栏看不见，只能手改 hash"的中间态）。

     ⚠ **三个都没有 endpoint**：它们不是 PAGES.cols 驱动的通用列表，
       内容全部由 static/js/pm.js 生成（理由见该文件头：甘特拖拽 + 单一 state）。
       所以三个都必须在 CUSTOM_VIEWS 里登记，否则页面底部会挂
       "该模块正在开发"的假占位（组织架构页当初就踩过这个坑）。

     为什么三页共用一个视图而不是三个：
       列表 → 详情 → 甘特是同一个人在同一个任务上连续走的路径
       （"这个项目卡在哪 → 打开详情 → 看它压在甘特的哪一段"）。
       切成三个独立视图，每次跳转都要重新取一遍项目和成员，
       而且"从甘特点条回到它所属的项目"这种反向路径会变成一次整页刷新。 */
  pm_projects: {
    title: "项目列表", icon: "assignment", navGroup: "项目管理",
    /* 为什么挂 navGroup（= 前端兜底注入菜单）而不是等后端：
       见上。后端一旦下发，注入分支按 id 去重自动跳过，分组名以后端为准。 */
  },
  pm_gantt: { title: "项目甘特", icon: "view_timeline", navGroup: "项目管理" },
  pm_my:    { title: "我的任务", icon: "pending_actions", navGroup: "项目管理" },

  /* ---------- 数字孪生大屏（外链型：整页跳转，不是 SPA 视图） ---------- */
  /* 为什么用 href 而不是 endpoint：
     这块屏是给车间大屏机全屏常驻的，不需要侧边栏和顶部工具栏。
     它会自己引 echarts/图标字体、自己管 30 秒轮询与 visibilitychange，
     塞进 base.html 的外壳里反而要处理两套生命周期。
     后端路由见 dashboard/urls.py 的 /app/twin/。 */
  twin: { title: "数字孪生", href: "/app/twin/" },
  /* 立库库位网格（2026-10-31）：href 型（整页跳转）。
     为什么不做成 SPA 内页：它是操作员的找货位工具，要能单独开窗口贴工位屏 ——
     与 twin / wms_screen 同一取舍。不登记会走进"功能开发中"的兜底分支。 */
  wms_grid: { title: "库位网格", href: "/app/wms-grid/" },
  /* 立库 3D 视图（P3）：与 wms_grid 同一份数据、不同投影（透视 WebGL）。
     同属 href 型（整页跳转）—— 理由同上：要能单独开窗口投到会议室屏上。
     ⚠ 它要引 three.js（importmap + ES module），塞进 SPA 只会让 base.html
       多背一套模块加载顺序，收益为零。不登记 PAGES 会走进"功能开发中"兜底分支。 */
  asrs_3d: { title: "立库 3D 视图", href: "/app/asrs-3d/" },
  /* 孪生配置（M1 新版，只读）：1 页 3 区。与旧版 twin_assets 并存，
     等 M2/M3 补齐编辑与绑定后再切换、下线旧版。 */
  twin_config: { title: "设备与区域配置", href: "/app/twin-config/" },
  /* 仓库大屏（2026-10-19）：与 twin 同一种 href 型（整页跳转）。
     为什么不做成 SPA 内页：大屏要**满屏无侧栏**，而 SPA 外壳天生带侧栏/顶栏；
     塞进去要么改外壳（影响所有页面），要么大屏上多一条侧边栏（难看且占宽）。
     ⚠ 有 href 的页面走 `go()` 里的 location.replace 分支，不会进 SPA 视图切换；
     所以**不需要**登记进 CUSTOM_VIEWS（smoke 的 missingCustomViews 判据里
     "整页跳转型（href）不需要登记"就是为这类页面写的）。 */
  /* 仓库大屏（2026-10-19 改为 **SPA 内页**，用户原话："正常嵌入网页显示，
     右上角加个全屏按钮，这样后台系统整体交互 UI 能保持一致"）。
     原先它是 href 型（整页跳转），代价是：侧边栏消失、面包屑换了、主题切换
     那套控件也不在 —— 同一套系统看起来像两个。现在：
       · 内容由 base.html 的 x-if="view==='wms_screen'" 分支渲染
         （与独立页 /app/wms-screen/ 共用 _wms_screen_body.html）；
       · 没有 endpoint → isListView 为 false，且已在 CUSTOM_VIEWS 里登记，
         不会挂"功能开发中"的假占位；
       · 主题**独立**于 html.dark（#wmsScreen.is-dark/.is-light，默认夜间）；
       · 切页时 app.js 调 WmsScreen.mount()/unmount() 起停轮询。 */
  wms_screen: { title: "仓库大屏" },
  /* 生产仿真（2026-10-24）：SPA 内页，没有 endpoint（不是列表页），
     走自己的 loadSimReadiness()。内容是**数据就绪度**，不产出任何预测日期。 */
  sim_readiness: { title: "生产仿真" },
  /* TOC 大屏（2026-10-21）：与仓库大屏同形态 ——
       · 内容由 base.html 的 x-if="view==='production_screen'" 渲染
         （与独立页 /app/production-screen/ 共用 _production_screen_body.html）
       · 没有 endpoint → isListView 为 false，已在 CUSTOM_VIEWS 登记
       · 切页时 app.js 调 ProductionScreen.mount()/unmount() 起停 30s 轮询
     首屏只放 3+1 个数（产量/延期/瓶颈/卡单），其余进分区 —— 一屏十几个数字
     互相打架，远看一个都记不住。 */
  production_screen: { title: "TOC 大屏" },
  toc_constraints: { title: "约束档案" },
  /* 运营分析（2026-11-18 用户要求：基于当前框架内开发，不新开页面）。
       由 href 型改为 **SPA 内嵌**：菜单点进来侧边栏/主题/面包屑都在（与仓库
       大屏 2026-10-19、报表中心同一取舍）；右上角【全屏】按钮把内容区全屏。
       独立页 /app/ops-analytics/ 保留给投屏/发链接，不占菜单。
       ⚠ 没有 endpoint 但渲染走 base.html 的 x-if 分支 → 必须登记 CUSTOM_VIEWS，
         否则 isListView 判 true，页面底部会挂一块"暂无数据"。 */
  /* 报表中心（2026-10-29）：**SPA 内嵌视图**（2026-10-29 第二轮由 href 型改为内嵌）。
     为什么改：菜单点进来要"不跳脱"（侧边栏/主题/面包屑都在）—— 与仓库大屏
     2026-10-19 的改造同一个理由；独立页 /app/report/ 保留给"发链接 + 打印"。
     两处共用 _report_body.html + report.js，切页时由 loadView 调
     MESReport.mount()/unmount() 管理 ECharts 实例与事件（不清会随切页累积）。
     ⚠ 没有 endpoint，但必须登记进 CUSTOM_VIEWS，否则兜底分支会挂"功能开发中"。 */
  report: { title: "报表中心" },
  /* 开放平台：与孪生同样走 **href 型**（整页跳转）。
     为什么不做成 SPA 视图：`open.html` 不 extends base.html，
     塞进 SPA 内容区会是一片空白 —— 那正是"功能在、入口不在"的另一面。
     ⚠ 后端 `/auth/nav` 本来就有 `open` 这一项（菜单里能看到），
     但 PAGES 里没有它 → 点了没反应 / `#open` 被判"不在菜单里"→ 回首页。
     补这一条同时修好两件事：菜单可点、URL 可直达；不新写跳转逻辑，
     复用 `go()` 与 `init()` 里已有的 `PAGES[want].href → location.replace` 分支。 */
  /* 开放平台：**SPA 内页面**（不再整页跳转）。
     用户要求"跟整体 UX/UI 规范一致"——原先 href 会让侧边栏点一下就整页跳走，
     离开主框架（没有侧边栏、主题切换、面包屑都不一样）。
     内容由 base.html 的 x-if="view==='open'" 分支渲染，
     片段与独立页 /app/open/ 共用 _open_body.html；样式是 open.css（作用域到 #openPage）。
     注意：没有 endpoint，所以 isListView=false；`open` 已在 CUSTOM_VIEWS 里登记，
     否则页面底部会挂一块假的"功能开发中"（组织架构页踩过，smoke 有守卫）。 */
  open: { title: "开放平台" },
  /* AI 接入（2026-10-22）：开放平台下的二级页。
     配的是"这套系统能接哪些 AI 能力"——模型密钥与 MCP 工具服务器。
     ⚠ 后端 dashboard/roles.py::MENUS 里已加 open_ai；**菜单与页面必须成对**，
       只加一边的结果是：超管侧边栏看得见、点进去空白。 */
  open_ai: { title: "AI 接入" },

  /* ---------- WMS：单据与任务 ----------
     字段名一律对 wms/serializers.py，不按描述猜：
     InboundOrder fields = id/order_no/biz_type/source_no/warehouse/warehouse_code/
       status/status_display/remark/confirmed_by/confirmed_at/lines/created_at
     任务（WarehouseTaskSerializer）**全部只读**（状态只能由派工动作或设备上报改）。 */
  /* =====================================================================
     以下 5 个页面（wms / inbound / outbound / transfer / wcs）**已无菜单入口**
     ---------------------------------------------------------------------
     2026-10-19 起功能被新结构覆盖：
       · 入库单 / 出库单 / 移库单 → 合进「出入库管理」（#wms_orders，分段切换）
       · 设备监控               → 合进「任务与设备」（#task_pool）
       · 仓储作业（本页，任务看板 /wms/tasks/）→ 与 #task_pool 的"任务池"重叠，
         现场已改用「任务与设备」一页看完（任务 + 设备 + 心跳）
     **但页面、路由、深链全部保留**，只是不挂在侧边栏：
       1) 书签/别人转的链接里可能还是 #inbound 这种；
       2) 出入库管理的行操作将来可能跳过来做对照；
       3) 出问题时需要留一条回退路径。
     要恢复入口：给其中任一项加回 `navGroup: "仓储与调度"` 即可
     （injectNavPages 会把缺的项补进该组，见该方法注释）。
     ===================================================================== */
  wms: {
    title: "仓储作业", noMenu: true, endpoint: B + "/wms/tasks/",
    subtitle: "任务看板（单据在下面三个 Tab 里）",
    cols: [
      { prop: "task_no", label: "任务号" },
      { prop: "task_type_display", label: "类型" },      /* 上架/下架/移库 由后端给 */
      { prop: "source_no", label: "来源单号" },
      { prop: "material_code", label: "物料" },
      { prop: "quantity", label: "数量", align: "r" },
      { prop: "to_location_code", label: "目标货位" },
      { prop: "executor", label: "执行者" },
      { prop: "status_display", label: "状态", type: "badge" },
      { prop: "fault_code", label: "故障码" },
    ],
    filters: [
      { key: "status", label: "状态", options: [
        { value: "pending", label: "待执行" }, { value: "assigned", label: "已分配" },
        { value: "running", label: "执行中" }, { value: "done", label: "已完成" },
        { value: "failed", label: "失败" }, { value: "cancelled", label: "已取消" }] },
      { key: "task_type", label: "类型", options: [
        { value: "putaway", label: "上架" }, { value: "pick", label: "下架" },
        { value: "move", label: "移库" }] },
    ],
    rowActions: [
      /* 只按后端 status 显示，不按前端推测（推测与后端校验不一致 = 能点但报错） */
      { key: "assign", label: "派给设备", show: (r) => r.status === "pending", readOnlyOk: true },
      { key: "reassign", label: "改派货位", show: (r) => r.status === "failed", readOnlyOk: true },
    ],
  },

  /* ---------- 入库单（F 块：先跑通一条闭环）----------
     字段对 wms/serializers.py 的 InboundOrderSerializer：
       id/order_no/biz_type/source_no/warehouse/warehouse_code/status/status_display/
       remark/confirmed_by/confirmed_at/lines/created_at
     lines[i] = id/material_code/material_name/unit/plan_qty/received_qty/putaway_qty/
                batch_no/target_location/target_location_code
     动作一律 POST 到动作端点，**不 PATCH status**（状态机在服务层）。 */
  inbound: {
    title: "入库单", noMenu: true, endpoint: B + "/wms/inbound-orders/",
    cols: [
      { prop: "order_no", label: "单号" },
      { prop: "biz_type", label: "业务类型" },
      { prop: "source_no", label: "来源单号" },
      { prop: "warehouse_code", label: "仓库" },
      { prop: "line_count", label: "行数", align: "r" },
      { prop: "status_display", label: "状态", type: "badge" },
      { prop: "confirmed_by", label: "确认人" },
      { prop: "created_at", label: "创建时间" },
    ],
    /* 建单第一版：**固定一行明细**（不做增删）。闭环价值在"能走完"，
       多行是表单操作、不改变任何后端契约，所以先砍掉。 */
    form: [
      { key: "warehouse", label: "仓库 ID", type: "number", required: true,
        hint: "填仓库主键（下拉要等 WMS 仓库接口进 choices）" },
      { key: "biz_type", label: "业务类型", type: "text", ph: "purchase / 其他" },
      { key: "source_no", label: "来源单号" },
      { key: "remark", label: "备注" },
      { key: "material_code", label: "物料编码", required: true },
      { key: "material_name", label: "物料名称" },
      { key: "unit", label: "单位", ph: "个" },
      { key: "plan_qty", label: "计划数量", type: "number", required: true, min: 0.01 },
      { key: "batch_no", label: "批次号" },
      { key: "target_location", label: "目标货位 ID", type: "number" },
    ],
    rowActions: [
      /* 按后端 status 出现，不做前端推测（前端推测与后端校验不一致 = 能点但报错） */
      { key: "confirm", label: "确认", show: (r) => r.status === "draft", readOnlyOk: true },
      { key: "receive", label: "收货", show: (r) => r.status === "confirmed", readOnlyOk: true },
    ],
  },

  /* ---------- 出库单（复用入库单那套已验框架：列表 + 确认 + 拣货） ----------
     字段对 OutboundOrderSerializer：order_no/biz_type/source_no/warehouse(_code)/
     status(_display)/remark/lines；行 = material_code/plan_qty/picked_qty/from_location。
     动作只打动作端点：confirm / pick（pick 无 body，生成拣货任务，不扣库存）。 */
  outbound: {
    title: "出库单", noMenu: true, endpoint: B + "/wms/outbound-orders/",
    cols: [
      { prop: "order_no", label: "单号" },
      { prop: "biz_type", label: "业务类型" },
      { prop: "source_no", label: "来源单号" },
      { prop: "warehouse_code", label: "仓库" },
      { prop: "status_display", label: "状态", type: "badge" },
      { prop: "confirmed_by", label: "确认人" },
      { prop: "created_at", label: "创建时间" },
    ],
    form: [
      { key: "warehouse", label: "仓库 ID", type: "number", required: true },
      { key: "biz_type", label: "业务类型", ph: "issue / 销售发货" },
      { key: "source_no", label: "来源单号" },
      { key: "remark", label: "备注" },
      { key: "material_code", label: "物料编码", required: true },
      { key: "material_name", label: "物料名称" },
      { key: "unit", label: "单位", ph: "个" },
      { key: "plan_qty", label: "计划数量", type: "number", required: true, min: 0.01 },
      { key: "batch_no", label: "批次号" },
      { key: "from_location", label: "发货货位 ID", type: "number" },
    ],
    rowActions: [
      { key: "ob-confirm", label: "确认", show: (r) => r.status === "draft", readOnlyOk: true },
      { key: "ob-pick", label: "拣货", show: (r) => r.status === "confirmed", readOnlyOk: true },
    ],
  },

  /* ---------- 移库单（同样复用：列表 + 确认 + 执行） ---------- */
  transfer: {
    title: "移库单", noMenu: true, endpoint: B + "/wms/transfer-orders/",
    cols: [
      { prop: "order_no", label: "单号" },
      { prop: "source_no", label: "来源单号" },
      { prop: "from_warehouse_code", label: "源仓" },
      { prop: "to_warehouse_code", label: "目标仓" },
      { prop: "status_display", label: "状态", type: "badge" },
      { prop: "created_at", label: "创建时间" },
    ],
    form: [
      { key: "from_warehouse", label: "源仓 ID", type: "number", required: true },
      { key: "to_warehouse", label: "目标仓 ID", type: "number", required: true },
      { key: "source_no", label: "来源单号" },
      { key: "remark", label: "备注" },
      { key: "material_code", label: "物料编码", required: true },
      { key: "material_name", label: "物料名称" },
      { key: "unit", label: "单位", ph: "个" },
      { key: "plan_qty", label: "计划数量", type: "number", required: true, min: 0.01 },
      { key: "batch_no", label: "批次号" },
      { key: "from_location", label: "源货位 ID", type: "number" },
      { key: "to_location", label: "目标货位 ID", type: "number" },
    ],
    rowActions: [
      { key: "tr-confirm", label: "确认", show: (r) => r.status === "draft", readOnlyOk: true },
      { key: "tr-execute", label: "执行", show: (r) => r.status === "confirmed", readOnlyOk: true },
    ],
  },

  /* ---------- WCS：设备监控 ----------
     三条语义必须分开（都是后端特意分的，界面上不许合并）：
     ① 急停 ≠ 故障：急停是人按的（要人复位），故障是设备坏的（要维修）
     ② 心跳三档：正常 / 超时 / 从未上报 —— "从未上报"是新装未接通，不是离线，
        不能显示成红色告警
     ③ 超时只影响显示，不改状态：显示成「在线（心跳超时）」这类组合，
        前端不许把状态改成离线
     字段对 wcs/serializers.py：heartbeat_state 是**计算值**（不入库）。 */
  wcs: {
    title: "设备监控", noMenu: true, endpoint: B + "/wcs/equipments/",
    cols: [
      { prop: "code", label: "设备编号" },
      { prop: "name", label: "名称" },
      { prop: "equipment_type_display", label: "类型" },
      { prop: "warehouse_code", label: "所属仓" },
      { prop: "serves_row", label: "服务排号" },
      { prop: "status_display", label: "状态", type: "wcsStatus" },
      { prop: "last_seen_at", label: "最后心跳", type: "time" },
      { prop: "heartbeat_state", label: "心跳", type: "wcsBeat" },
    ],
    /* 设备监控**本来就只读**：状态只能由设备上报或人改，后端 read_only_fields
       明确禁止经此接口写 status（急停未复位就上线是设备事故）。
       声明出来，是为了和"忘了做动作"区分开。 */
    readOnlyPage: "设备监控只读：状态只能由设备上报改（后端已禁止此处写状态）",
    rowActions: [],
  },

  /* ---------- 产品档案 ---------- */
  /* ---------- 生产投料单（material issue note，2026-10-27）----------
     和「物料搬运」（mds，实领/实发）是**两张单**：投料单说"应投多少"
     （BOM × 工序 × 计划量算出来，不扣库存），领料才扣。
     ERP-A也是这么分的（生产投料单 / 生产领料单），中间那张「领料差异表」
     就是拿这里的 应投 和 已领 对差。

     开工时会自动生成；「生成」按钮是补做入口（BOM 后配、或开工时 BOM 没审）。 */
  issues: {
    title: "投料单", endpoint: B + "/mds/issues/", searchDebounce: 300,
    note: "按 BOM × 工序 × 计划量算出的「应投」清单，开工时自动生成。" +
          "「领料」才扣库存 —— 已领过料的派工单，完工时不再倒扣（同一批料只扣一次）。",
    cols: [
      { prop: "issue_no", label: "投料单号", link: { action: "issue_detail" } },
      { prop: "status_display", label: "状态", type: "badge" },
      { prop: "dispatch_no", label: "派工单号" },
      { prop: "work_order_no", label: "工单号" },
      { prop: "workshop_display", label: "车间" },
      { prop: "plan_qty", label: "计划量", align: "r" },
      { prop: "created_at", label: "生成时间", type: "datetime" },
    ],
    filters: [{ key: "status", label: "状态", options: [
      { value: "draft", label: "草稿" },
      { value: "confirmed", label: "可领料" },
      { value: "issued", label: "已领料" },
      { value: "closed", label: "已关闭" }] }],
    rowActions: [
      /* 已领满就没有「领料」可点了 —— 置灰并说明，而不是让它消失：
         "这张单为什么不能领"是现场最常问的一句。 */
      { key: "issue", label: "领料", readOnlyOk: false,
        disabled: (r) => r.status === "issued" || r.status === "closed"
                         || r.has_pending_lines !== true,
        disabledTip: "这张单已经领完了（或已关闭），没有待领的量" },
      { key: "rebuild_issue", label: "重新生成", last: true, readOnlyOk: false },
    ],
    /* 不放「按派工单生成」按钮：它需要输入派工单号，得配一个表单弹窗；
       而正常路径是**开工自动生成**，补做是少数。宁可先不给按钮，
       也不给一个点了弹 window.prompt 的半成品（工业现场触屏用不了）。 */
  },

  /* ---------- BOM 维护（2026-10-27 二次改造：左产品BOM树 + 右BOM行信息）----------
     **这一页不再是通用列表**（已登记进 CUSTOM_VIEWS，渲染走 base.html 的
     view==='boms' 分支）。布局按用户给的参照：左边产品 BOM 树、右边这张单的行。
     为什么要改：上一版是"34 张单头的平表 + 点编号弹明细浮层"，
     看结构（这个产品层层用什么料）和看这版配得对不对，被拆成了两步。
     而这两件事是**同一个核对动作**的两面 —— 分栏之后一次就看完。

     审核仍是**人工点**（用户拍板），审核/反审核/设为默认/删除四个动作
     搬到右栏标题行；它们仍打 `endpoint`（rowAct / deleteRow 依赖 cfg.endpoint），
     所以这行 endpoint **不能删** —— 删了动作会静默失效（唯一的入口没了）。

     ⚠ 这里刻意不再声明 cols / rowActions / filters：本页用不着，
     留着会让人以为"改这里能改页面"，实际没有任何代码读它（第四份副本问题）。 */
  boms: {
    title: "BOM 维护", endpoint: B + "/mdm/bom-headers/",
    note: "选择物料并在右侧核对 BOM 版本；工单选用生产方案时使用方案固定的版本。修改已审核的 BOM 前请先反审核。",
  },

  products: {
    /* 2026-10-27 改名：这张表 51 条里 12 条是原料/包材，不是"产品"。
       叫「物料（material）」—— BOM 的全称就是 bill of **materials**，
       主语是物料；叫"产品"会让 BOM 这个名字自相矛盾。 */
    title: "物料信息", endpoint: B + "/mdm/products/", searchDebounce: 300,
    searchPlaceholder: "搜索编码、名称或规格",
    /* 列表要**全部类型**（成品 35 + 半成品 4 + 原料/包材 12）。
       不加这条，后端默认只给成品 —— 那 16 条半成品/原料档案在界面上看不到，
       而它们的标准单价正是 BOM 成本那两列的来源，改不了价成本就永远算不准。 */
    fixedParams: { type: "all" },
    cols: [
      /* link 的两种形态（2026-10-27 起）：
         · `{ action: "detail" }` —— 点这一格执行某个行内动作（这里是打开物料档案）。
           为什么要这样：用户原来抱怨"点编码弹的是关联单据、点右边【档案】才是档案，
           两块都重要，交互有点奇怪"。改成"编码→档案、按钮→关联单据"之后，
           用户点的是**同一件东西**（这个物料），看到的是主视图（档案），
           要看它牵动了哪些单据再点按钮。
         · `{ doc_type, no_prop }` —— 老形态，点这一格打开该单据的全生命周期追溯。
           no_prop 是"拿哪个字段当单据号"，可以是本列，也可以是同行别的字段
           （如工单列表的"订单号"列，值取 row.order_no）。
         两种都走 `cellLink()` 一个分发点，模板不各写一套判据。 */
      { prop: "code", label: "物料编码", link: { action: "detail" } },
      { prop: "name", label: "物料名称" },
      /* 物料类型（成品/半成品/原料/包材）：列表现在含全部类型，
         没有这一列就分不清"这个是卖的袋子还是采购的粒子"。 */
      { prop: "product_type_display", label: "物料类型" },
      { prop: "bom_status_display", label: "BOM 建档", type: "badge", minW: 110 },
      { prop: "category_display", label: "类别" },
      { prop: "spec", label: "规格" },
      { prop: "workshop_display", label: "主产车间" },
      { prop: "over_delivery_rate", label: "超交率",
        align: "r", suffix: "%" },
      { prop: "unit_display", label: "单位", align: "r" },
      /* 单价（2026-10-27）：列的是**生效单价** `unit_cost`，不是人工填的 `unit_price`。
         为什么要分两个字段：单价来源可以是"人工标准单价"或"按 BOM 卷积"，
         生效价才是真正进 BOM 成本的那个数。列表如果显示人工价，
         卷积型的半成品会出现"列表写 12.40、BOM 里却按 8.86 算"的两套数。
         decimals:2 —— 同一列里 "3.4 / 8.6 / 11.8" 看起来像三种精度。 */
      { prop: "unit_cost", label: "单价(元)", align: "r", decimals: 2 },
    ],
    filters: [
      /* 类型筛选：staticOptions 必须显式声明 —— 否则 loadChoices 会按字段名
         `type` 去找 choices，拿不到就留空；更糟的是像 routes 的 `category`
         那次被灌成"产品类别"，选哪个都筛出 0 条且不报错。 */
      { key: "type", label: "物料类型", staticOptions: true, options: [
        { value: "finished", label: "成品" },
        { value: "semi", label: "半成品" },
        { value: "raw", label: "原料" },
        { value: "packaging", label: "包材" }] },
      { key: "workshop", label: "车间", options: [] },
    ],
    /* 行操作只有三件，各自的取舍：
       · 「关联单据」= 原来的点编码行为（openTrace），只读。
         它和编码点击**分工**：编码看"这个物料是什么"，这里看"它牵动了哪些单"。
       · 「查看 BOM」不是跳到别的页面：BOM 行没有自己的菜单，而
         "这个产品用什么料、用多少"是看产品档案时**顺带**要确认的事。
         做成只读浮层（openBom）就能一屏看完再关掉，不丢列表位置。
         readOnlyOk：只读角色也必须能看 BOM —— 那是"这个产品怎么造"的基础信息，
         不是配置项。hide 掉它等于把只读做成"什么都看不到"。
         接口用 GET /mdm/boms/tree/（ProductViewSet 没有 bom action，
         mdm/serializers.py 注释提到的 /products/{id}/bom/ 实际不存在）。
       · 【档案】按钮**已删除**（2026-10-27）：它的内容挪到了编码点击上，
         两个入口指向同一份内容，留着就是重复。 */
    rowActions: [
      { key: "trace", label: "关联单据", readOnlyOk: true },
      { key: "bom", label: "查看 BOM", readOnlyOk: true,
        show: (r) => r.product_type === "finished" || r.product_type === "semi" },
      { key: "del", label: "删除", last: true },
    ],
    /* form 里的 over_delivery_rate 走 fieldPerm 权限位：
       没有 mdm.change_product 的角色输入框置灰（不是隐藏），
       让用户知道"有这个字段，但我改不了"，比直接消失更好解释。 */
    form: [
      { key: "code", label: "物料编码", required: true, createOnly: true, ph: "如 P-LT-001", lockedNote: "编码创建后不可修改" },
      { key: "name", label: "物料名称", required: true },
      { key: "product_type", label: "物料类型", type: "select", requiredCreate: true, createOnly: true,
        staticOptions: true, lockedNote: "类型创建后不可修改", options: [
          {value: "finished", label: "成品"}, {value: "semi", label: "半成品"},
          {value: "raw", label: "原料"}, {value: "packaging", label: "包材"}] },
      { key: "category", label: "产品类别", type: "select", options: [], hint: "成品必选" },
      { key: "spec", label: "规格" },
      /* ⚠ 产品级车间**不给任何编辑入口**（详情页不显示、弹窗里也没有）。
         为什么不是"隐藏但可改"：
         ① 改它改的是**可见范围**（其他车间用户会看不到这个产品及其 BOM/路线/工单），
            那是权限边界，不是普通字段；
         ② 没有入口就不需要确认框 —— 能用"不提供入口"消除的需求，不要靠确认框缓解，
            因为人会习惯性点确定。
         字段在库里保留（历史数据还在），只是前端不提供修改路径。
         车间只属于派工单：产品级再出现一次 = 两套车间口径。 */
      /* ⚠ 超交允收率**永久只读**：后端 `WRITABLE_FIELDS` 里没有它，
         提交会被 DRF **静默丢弃**（填 5.5 → 200 → 刷新回 0）。
         这是"能填但存不上"，比"只读"更糟 —— 用户会以为存上了。
         政策理由在后端：产品级允收率可写等于整体放宽"防超交发货"的上限。
         ⚠ 若后端决定开放写，去掉 `alwaysReadOnly` 即可，**不要连注释一起删**。 */
      { key: "over_delivery_rate", label: "超交允收率", type: "number",
        min: 0, max: 100, step: "0.01", suffix: "%",
        alwaysReadOnly: true,
        ph: "当前只读：产品级允收率政策未开放（后端不接受写入）" },
      { key: "unit", label: "单位", type: "select", options: [] },
      /* 标准单价（2026-10-27）：**物料档案是它唯一的维护入口** ——
         BOM 行上的「材料单价」只读，改价只能来这里（一个料一个价）。
         nullWhenBlank：留空 = 清成"未维护"（不要沿用"留空=不提交"，
         否则删掉价格点保存会提示成功、库里还是旧价）。
         step 0.0001：小额料（0.18 元/米的打包带）要能输到第 4 位。 */
      /* 生效单价 = 人工价（manual）或按 BOM 卷积（rollup）。两个字段一起给：
         · unit_price 是**人工**标准单价（原料/包材就靠它）；
         · price_mode 决定用哪个 —— 卷积型的半成品，人工价只是"上次落地值"，
           改了它不会影响生效价（这一点必须在字段助手里说清，否则会被当成 bug）。 */
      { key: "unit_price", label: "人工单价(元)", type: "number",
        min: 0, step: "0.0001", nullWhenBlank: true,
        ph: "不含税，元/本位单位；留空 = 未维护。卷积型物料此值不参与成本" },
      { key: "price_mode", label: "单价来源", type: "select",
        staticOptions: true,
        options: [{ value: "manual", label: "人工标准单价" },
                  { value: "rollup", label: "按 BOM 卷积（材料成本）" }] },
    ],
  },

  /* ---------- 机台管理 ---------- */
  machines: {
    title: "机台管理", endpoint: B + "/mdm/machines/",
    cols: [
      { prop: "code", label: "机台编码" },
      { prop: "name", label: "机台名称" },
      { prop: "workshop_display", label: "所属车间" },
      { prop: "machine_type", label: "类型" },
      /* 额定节拍：原来只在编辑弹窗里能看，但"这台机能不能吃下这单"是
         排产时最常问的一句话 —— 列在表里 + 可就地改（见 WRITABLE_CELLS）。 */
      { prop: "rated_speed", label: "节拍(件/h)", align: "r" },
      { prop: "status_display", label: "状态", type: "badge" },
      { prop: "utilization_rate", label: "利用率(%)", type: "progress", align: "r", suffix: "%" },
    ],
    /* 「查看工单」这里**刻意没有**：工单列表接口 /mes/work-orders/ 只认
       kw/status/workshop/unreceived，没有 machine 参数 —— 加一个跳过去
       但筛不出来的按钮，用户会以为"这台机没有活"。要这个入口需要后端
       先给 ?machine=<id>（本轮不改后端，已列进阻塞清单）。 */
    /* 「查看工单」：跳生产工单页并按机台预置筛选。
       后端 `/mes/work-orders/?machine=<id>` 已支持（get_queryset 里
       machine 与其他筛选同一风格、空值不过滤），所以这是真筛选、不是死按钮。
       为什么不做成一个只读浮层：工单详情本身有一整套操作（报工/派工/完工），
       用户看完基本一定要动手，跳过去比浮层里再开一套动作更省事。
       readOnlyOk：看这台机在干什么属于生产信息，只读角色也必须能看。 */
    rowActions: [
      { key: "machWo", label: "查看工单", readOnlyOk: true },
      { key: "del", label: "删除", last: true },
    ],
    /* 可就地编辑的单元格（Notion 式，见 cellBegin / cellCommit）。
       只放开**后端白名单里真的有**的字段：
       MachineSerializer.WRITABLE_FIELDS = {name, machine_type, rated_speed,
       utilization_rate, remark} —— 这三个都在里面，PATCH 一定生效。
       code / workshop 是 CREATE_ONLY，status 不在白名单，一律不做成可编辑：
       放开 = "改了但没生效且不报错"，这类静默失败本项目已经踩过三次。 */
    WRITABLE_CELLS: [
      { prop: "name", label: "机台名称", type: "text" },
      { prop: "rated_speed", label: "额定节拍(件/h)", type: "number" },
      { prop: "utilization_rate", label: "利用率", type: "number" },
    ],
    filters: [
      { key: "workshop", label: "车间", options: [] },
      { key: "status", label: "状态", options: [
        { value: "running", label: "运行" }, { value: "standby", label: "待机" },
        { value: "fault", label: "故障" }, { value: "maintenance", label: "保养" }] },
    ],
    form: [
      { key: "code", label: "机台编码", required: true, ph: "如 MC-FL-01" },
      { key: "name", label: "机台名称", required: true },
      { key: "workshop", label: "所属车间", type: "select", options: [] },
      { key: "machine_type", label: "设备类型" },
      { key: "rated_speed", label: "额定节拍(件/h)", type: "number" },
      { key: "status", label: "运行状态", type: "select", options: [
        { value: "running", label: "运行" }, { value: "standby", label: "待机" },
        { value: "fault", label: "故障" }, { value: "maintenance", label: "保养" }] },
    ],
  },

  /* ---------- 工艺路线 ---------- */
  routes: {
    title: "工艺路线", endpoint: B + "/mdm/routes/", searchDebounce: 300,
    searchPlaceholder: "搜索路线编码、名称或产品",
    note: "工艺路线定义工序顺序；工序配置状态仅表示是否已登记，不代表工艺完整。已用于派工的版本请复制新版本后调整。",
    cols: [
      /* 点编码 → 工序与流程图（2026-10-27）。原来这靠行操作里的
         「工序与流程图」按钮，用户的要求是"路线编码点开就是它" ——
         同一份内容两个入口，正是他抱怨的"交互有点奇怪"。 */
      { prop: "code", label: "路线编码", link: { action: "canvas" } },
      { prop: "name", label: "路线名称" },
      /* 分类是**业务属性**（人维护）：这条路线做到哪一步、产出交给谁。 */
      { prop: "category_display", label: "分类", type: "badge" },
      { prop: "product_name", label: "产品" },
      { prop: "version", label: "版本" },
      { prop: "step_count", label: "工序数", align: "r" },
      { prop: "terminal_step_name", label: "末道工序" },
      /* 仅表示是否登记工序，不判断工艺完整性。 */
      { prop: "chain_ok", label: "工序配置", type: "bool", labels: ["已登记", "未登记"] },
      { prop: "is_active", label: "启用", type: "bool" },
    ],
    /* ⚠ `staticOptions: true` 必须写：这个筛选的 key 也叫 `category`，
       而 loadChoices 的按名绑定会把 `category` 灌成**产品类别**
       （立体袋/背心袋…）。不标的话下拉里出现的是产品类别，
       选中任何一个都筛出 0 条，且不报错。 */
    filters: [{ key: "category", label: "分类", staticOptions: true, options: [
      { value: "finished", label: "成品路线" },
      { value: "semi", label: "半成品路线" },
      { value: "shared", label: "通用路线" }] }],
    /* 行操作只剩「删除」：进入路线的入口已经挪到编码上（见 cols[0]）。
       这里**不因 0 道工序而置灰**：空态页里有「新增工序」引导，
       置灰会让用户以为功能不存在（旧版就是这样，只能看不能建第一道工序）。 */
    rowActions: [
      { key: "routeCopyVersion", label: "复制新版本" },
      /* 有工序就置灰：ProcessRouteViewSet.perform_destroy 会抛
         "还有工序，且可能被派工单引用，不能删除"。先置灰 + 说明，
         比让用户点一下看红字好（工序要通过「工序与流程图」逐道删）。 */
      { key: "del", label: "删除", last: true,
        disabled: (r) => Number(r.step_count) > 0,
        disabledTip: "该路线已有工序，请先在「工序与流程图」里删除工序" },
    ],
    form: [
      { key: "code", label: "路线编码", required: true, ph: "如 PR-P-LT-001" },
      { key: "name", label: "路线名称", required: true },
      /* product 原来是 type:"number"（让人手填产品 ID），两个坑：
         1) 手填 ID 会填错，且填成别的产品不报错 —— 这条路线就挂在别人的产品上；
         2) **改单时后端只认 {name, remark, version}**（ProcessRouteSerializer
            的 product 是 CREATE_ONLY），手填了也保存不了，界面却不报错。
         所以：下拉选（options 由 loadChoices 按 key==="product" 自动挂）+ createOnly
         （编辑态置灰，前端和后端的可写字段第一次对齐）。
         下拉的 value 是字符串 pk，DRF PrimaryKeyRelatedField 接受字符串数字。 */
      { key: "product", label: "产品", type: "select", required: true,
        createOnly: true },
      { key: "version", label: "版本", ph: "v1.0" },
    ],
  },

  /* ---------- 销售订单 ---------- */
  orders: {
    title: "销售订单", endpoint: B + "/om/orders/", searchDebounce: 300,
    /* 详情弹窗顶部只读进度：计划=total_qty，完成=delivered_qty，百分比=progress_pct。
       三类单据字段名不同，所以每页各自声明，不在代码里 if/else 硬编码。 */
    progress: { planProp: "total_qty", doneProp: "delivered_qty", pctProp: "progress_pct",
                planLabel: "计划", doneLabel: "已交付" },
    cols: [
      { prop: "order_no", label: "订单号",
        link: { doc_type: "sales_order", no_prop: "order_no" } },
      /* customer 现在是外键，列表要显示 customer_name（后端从关联带出）；
         写 prop:"customer" 会显示一行外键 ID —— 数字，用户看不懂。 */
      { prop: "customer_name", label: "客户" },
      { prop: "supplier_name", label: "指定供应商" },
      { prop: "product_name", label: "产品" },
      { prop: "total_qty", label: "数量", align: "r" },
      { prop: "delivered_qty", label: "已交付", align: "r" },
      { prop: "releasable_qty", label: "可转数量", align: "r" },
      { prop: "progress_pct", label: "进度", type: "progress" },
      { prop: "delivery_date", label: "交期" },
      { prop: "status_display", label: "状态", type: "badge" },
    ],
    filters: [{ key: "status", label: "状态", options: [
      { value: "pending", label: "待排产" }, { value: "producing", label: "生产中" },
      { value: "done", label: "已完成" }, { value: "cancelled", label: "已取消" }] }],
    /* 转工单：已完工/已取消的订单没有可转数量，直接不显示入口。
       releasable_qty 为 0 时**仍然显示**但置灰（show 返回 true + disabled 标记），
       因为"点了才知道不能转"和"按钮消失"对用户是两种完全不同的信息：
       消失会让人以为订单页面坏了。 */
    rowActions: [
      {key:"purchaseDemand",label:"采购需求",show:r=>!["done","cancelled"].includes(r.status)},
      { key: "convert", label: "转工单", show: (r) => r.status !== "done" && r.status !== "cancelled",
        disabled: (r) => !(Number(r.releasable_qty) > 0),
        disabledTip: "已达排产上限" },
      { key: "ship", label: "发货", show: (r) => r.status !== "pending" && r.status !== "cancelled" },
      /* 删除订单：已有可转/已转数量、已发货的订单不该删 —— 后端会因 PROTECT
         拒绝，但那是 500 级的红色报错。这里按"有没有下游"提前置灰。 */
      { key: "del", label: "删除", last: true,
        disabled: (r) => Number(r.work_order_count) > 0
                       || Number(r.delivered_qty) > 0,
        disabledTip: "该订单已转工单或已发货，不能删除（请把状态置为已取消）" },
    ],
    /* 订单号**不在表单里**：它由后端按规则生成（SO-日期-序号，走 next_no）。
       放进表单只会让人以为能改，而它是唯一键。
       三个 createOnly（客户/供应商/产品）：建单时选，改单时置灰 —— 换客户
       等于换一张订单（对谁开票、往哪送货全变了），换产品同理。 */
    form: [
      { key: "customer", label: "客户", type: "select", required: true,
        createOnly: true },
      { key: "supplier", label: "客户指定供应商（可留空）", type: "select",
        createOnly: true },
      { key: "product", label: "产品", type: "select", required: true,
        createOnly: true },
      { key: "total_qty", label: "订单数量", type: "number", required: true, min: 0.01 },
      /* 下单单位（2026-11-26 多单位）：客户按"卷/桶"下单时选它。
         ⚠ 数量仍按**该单位**填 —— 后端在 validate 里折成产品基本单位存储，
         所以列表上看到的订单数量始终是基本单位口径（可直接对比工单计划量）。
         选项给全量单位字典（choices.units），后端再校验"该物料是否配了这个单位"：
         前端拿不到"选定产品的可用单位"（要发第二次请求），与其做一个会过期的
         联动下拉，不如让后端在保存时明确拒绝并说明。 */
      { key: "entry_unit", label: "下单单位（留空=基本单位）", type: "select",
        choices: "units", nullWhenBlank: true },
      { key: "price", label: "单价(元)", type: "number" },
      { key: "delivery_date", label: "交付日期", type: "date", required: true },
      { key: "over_delivery_rate", label: "超交允收率", type: "number",
        min: 0, max: 100, step: "0.01", suffix: "%",
        ph: "0 = 不表态，由产品/工单继承",
        perm: "om.change_salesorder" },
      /* 收货信息：选客户后自动带出（fillFromCustomer），允许改 ——
         客户经常让你送到中转仓/门店，联系人可能是那边的仓管。 */
      { key: "ship_to_contact", label: "收货联系人" },
      { key: "ship_to_phone", label: "收货电话" },
      { key: "ship_to_address", label: "收货地址", span: 2 },
      { key: "salesperson", label: "业务员" },
      { key: "sales_owner", label: "销售负责人账号", type:"select", choices:"sales_owners", nullWhenBlank:true },
      { key: "business_date", label: "订单业务日期", type:"date", nullWhenBlank:true },
      { key: "priority", label: "优先级", type: "select", options: [
        { value: "3", label: "低" }, { value: "5", label: "普通" },
        { value: "7", label: "高" }, { value: "9", label: "紧急" }] },
    ],
  },

  /* ---------- 客户档案 ---------- */
  customers: {
    title: "客户档案", endpoint: B + "/om/customers/", searchDebounce: 300,
    cols: [
      { prop: "code", label: "编码" },
      { prop: "name", label: "客户名称" },
      { prop: "short_name", label: "简称" },
      { prop: "contact", label: "联系人" },
      { prop: "phone", label: "电话" },
      { prop: "payment_days", label: "账期(天)", align: "r" },
      { prop: "credit_limit", label: "信用额度", align: "r" },
      { prop: "order_count", label: "订单数", align: "r" },
      { prop: "is_active", label: "启用", type: "bool" },
    ],
    filters: [{ key: "active", label: "状态", options: [
      { value: "1", label: "仅启用" }] }],
    rowActions: [
      {key:"crmCustomer",label:"客户详情",readOnlyOk:true},
      /* 有订单的客户不删：CustomerViewSet.perform_destroy 会拒绝
         （被订单引用）。order_count 正好是列表里已经带出来的那个数，
         不用额外请求就能判断。 */
      { key: "del", label: "删除", last: true,
        disabled: (r) => Number(r.order_count) > 0,
        disabledTip: "该客户已有订单，不能删除（请先停用）" },
    ],
    form: [
      /* 编码只在建档时可填：它是订单的引用键，也是与上游系统对齐的键，
         改一次历史订单就指向一个不存在的客户，而且没有任何外键会报错。 */
      { key: "code", label: "客户编码", required: true, createOnly: true,
        ph: "与上游系统编码一致，建后不可改" },
      { key: "name", label: "客户名称", required: true },
      { key: "short_name", label: "简称" },
      { key: "contact", label: "联系人" },
      { key: "phone", label: "电话" },
      { key: "tax_no", label: "税号" },
      { key: "payment_days", label: "账期(天)", type: "number", min: 0,
        ph: "0 = 现结" },
      { key: "credit_limit", label: "信用额度(元)", type: "number", min: 0 },
      { key: "is_active", label: "启用", type: "select", options: [
        { value: "true", label: "启用" }, { value: "false", label: "停用" }] },
      { key: "address", label: "地址", span: 2 },
      { key: "remark", label: "备注", span: "all" },
    ],
  },

  /* ---------- 供应商档案 ---------- */
  suppliers: {
    title: "供应商管理", endpoint: B + "/om/suppliers/", searchDebounce: 300,
    cols: [
      { prop: "code", label: "编码" },
      { prop: "name", label: "供应商名称" },
      { prop: "supply_type_display", label: "供应类别" },
      { prop: "contact", label: "联系人" },
      { prop: "phone", label: "电话" },
      { prop: "payment_days", label: "账期(天)", align: "r" },
      { prop: "order_count", label: "被指定次数", align: "r" },
      { prop: "is_active", label: "启用", type: "bool" },
    ],
    filters: [{ key: "supply_type", label: "供应类别", options: [] }],
    rowActions: [
      /* 被订单指定过的供应商不删：删掉会让那些订单的"指定供应商"变成
         一个指不到的引用。order_count 是列表已带出的"被指定次数"。 */
      { key: "del", label: "删除", last: true,
        disabled: (r) => Number(r.order_count) > 0,
        disabledTip: "该供应商已被订单指定，不能删除（请先停用）" },
    ],
    form: [
      { key: "code", label: "供应商编码", required: true, createOnly: true,
        ph: "与上游系统编码一致，建后不可改" },
      { key: "name", label: "供应商名称", required: true },
      { key: "short_name", label: "简称" },
      { key: "supply_type", label: "供应类别", type: "select", options: [] },
      { key: "contact", label: "联系人" },
      { key: "phone", label: "电话" },
      { key: "tax_no", label: "税号" },
      { key: "payment_days", label: "账期(天)", type: "number", min: 0 },
      { key: "is_active", label: "启用", type: "select", options: [
        { value: "true", label: "启用" }, { value: "false", label: "停用" }] },
      { key: "address", label: "地址", span: 2 },
      { key: "remark", label: "备注", span: "all" },
    ],
  },

  /* ---------- 生产工单 ---------- */
  /* ---------- 自动排产（2026-10-19 新增） ----------
     没有 endpoint：内容由 base.html 的 x-if="view==='scheduling'" 分支渲染。
     **当前是骨架版**：只做"排产输入是否齐备"的体检 + 待排工单清单，
     真正的求解器（OR-Tools CP-SAT / PyJobShop）还没接。
     为什么先做体检而不是先接算法：排产的输入是**工艺路线的标准工时**
     与**机台可用性**，这两样在演示数据里都不完整 —— 输入不齐就算出结果，
     那个结果没有任何意义，而界面上看起来完全正常（最危险的一种）。
     先让"缺什么"可见，再谈能不能算。 */
  scheduling: {
    title: "自动排产",
    /* 待排工单表的列数：选择 + 工单号 + 产品 + 计划产量 + **进度** + 优先级
       + 交期 + 工艺路线 + 工序数 + 可排 + 操作 = 11。
       派生子行（_wo_sub_row.html 的 td colspan）用它合并单元格 ——
       这张表是**自定义渲染**的，不走 cfg.cols，所以列数只能显式声明。 */
    subColspan: 11,
  },

  workorders: {
    title: "生产工单", endpoint: B + "/mes/work-orders/", searchDebounce: 300,
    /* 详情弹窗顶部只读进度：计划=plan_qty，完成=finished_qty */
    progress: { planProp: "plan_qty", doneProp: "finished_qty", pctProp: "progress_pct",
                planLabel: "计划", doneLabel: "已完工" },
    cols: [
      /* 标识列一律给 minW（2026-10-19）：单号是**对账时唯一的锚点**，
         宁可横向滚动也不要截断成「…」（用户看到省略号完全不知道那是什么）。
         工单号要装下：三角 18 + 单号 ~150 + 「N 张」注脚 ~30 ≈ 200。 */
      { prop: "wo_no", label: "工单号", minW: 200, autoTag: true,
        link: { doc_type: "work_order", no_prop: "wo_no" } },
      /* 订单号列：值取 row.order_no（后端从 sales_order 关联带出），
         为空说明是手工建的工单、没有上游订单，此时不渲染成链接。 */
      { prop: "order_no", label: "来源订单", minW: 150,
        link: { doc_type: "sales_order", no_prop: "order_no" } },
      { prop: "product_name", label: "产品", minW: 110,
        link: { doc_type: "product", no_prop: "product_code" } },
      { prop: "production_plan_display", label: "产品版本 / 方案", minW: 140 },
      /* 产品编码（2026-10-26 加回，用户要求）。
         为什么加：按产品编码找工单是现场常态（计划员手里拿的常常是物料编码，
         不是中文品名），而「产品」列只渲染名称。
         编码看不见的那几天里，搜「006」会命中产品编码 `P-LJ-006` 的工单，
         用户却在整个页面上找不到任何 006 —— 只能判定"搜索坏了"
         （判据见 common/search.py 模块头的铁律：搜索范围 = 看得见的东西）。
         加这一列，等于把那条口径**恢复**成"能搜是因为看得见"，
         而不是靠把字段从白名单里删掉来"修"搜索。 */
      { prop: "product_code", label: "产品编码", minW: 120 },
      /* 派工状态（替换原来的「派工车间」列，2026-10-19）。
         为什么换掉车间列：一张工单常常跨 2~4 个车间，那一列会撑成
         「已派：制布、淋膜、制袋、凹印」把整表挤宽；而现场盯列表真正要问的是
         "这单派完了没有"。车间明细在展开的派工子表里**逐行**看得更清楚
         （子表已加「派工车间」列）。
         四态：待派工 / 部分派工 / 完全派工 / 超派（异常，标红）。
         判据在后端 get_dispatch_status()：用**已派计划量之和 vs 计划量**比，
         不是数张数 —— 「派了 3 张」答不了"派够了没有"。 */
      { prop: "dispatch_status_display", label: "派工状态", type: "badge" },
      /* ⚠ 这里**故意没有「机台」列**：工单不持有车间/机台，两者都在派工单上。
         为什么不"换成派工机台"：一个工单可能是多张派工单、多台机，一列放不下；
         强放会变成「4#-制袋01、4#-制袋02…」的长串，与车间列内容重复。
         **要看具体机台，请从派工单看**（派工单行上有 machine_code/machine_name）。
         别再把它加回来 —— 加回来只会得到一列恒为「—」的死列（工单接口没有这个字段）。 */
      /* ---- 数量闭环三列（2026-10-19 用户实测缺口）----
         背景：工单 322 / 派工单 322，开工前把派工单改成 300 之后，
         界面看不出"还剩 22 没派" —— 这 22 既不会再派、也不会被计划修掉，
         成了没人管的尾巴。三个数并排摆出来，缺口才看得见：
             计划产量 322 / 已派单量 300 / 剩余派单量 22
         剩余量为负 = 超派（正常流程后端会拒绝），照实显示负数并标红，
         夹成 0 会让"超了 20"和"刚好派完"长得一样。
         读序是 计划 -> 已派 -> 剩余 -> 完工：前三个是"派工"维度，
         第四个是"执行"维度，中间不插别的列。 */
      { prop: "plan_qty", label: "计划产量", align: "r", tight: true },
      { prop: "dispatched_qty", label: "已派单", align: "r", tight: true },
      { prop: "dispatch_remaining_qty", label: "剩余派单", align: "r",
        tight: true, negativeDanger: true },
      { prop: "finished_qty", label: "完工", align: "r", tight: true },
      { prop: "progress_pct", label: "进度", type: "progress" },
      /* ⚠ 「达成率」列已删除（2026-10-19，为消除底部横向滚动条）。
         取舍依据（不是随手删）：
           · 进度 = 完工 / 计划；达成率 = **良品** / 计划。两者只在**有报废**时有差
             （实测某行 85.6% vs 85.8%，差 0.2%），信息高度重叠；
           · 进度列已经有进度条 + 百分比，是更强的表达；
           · 这一页 13 个数据列 + 选择列 + 操作列，在 1318px 容器里实测超宽 196px，
             不减列就必然出横向滚动条（用户明确要求"下部不出现滚动条"）。
         要查达成率：详情弹窗与报工记录里都能看到良品数，可自行对照。 */
      /* ⚠ 「检验方式」列也已从**列表**移除（2026-10-19）：
         它是本轮新加的管理维度，日常盯产线时并不需要每行看一次；
         要看请在「质量管理」页的待检清单（那里连"还差几次"一起给）。
         列定义里的 inspection_mode_display 字段仍在接口里，随时能加回来。 */
      /* 班组：原来只能在编辑弹窗里改，但它恰恰是"这单谁在做"——
         早会对着列表就要能改，所以提到列表里并做成就地编辑。
         为什么**只加这一列**、不把「计划完工 / 优先级 / 备注」都搬上来：
         工单页原本已经 10 列，加两列后 1600px 宽下「操作」列会被挤出可视区
         （实测截图验证过：按钮还在 DOM 里，但右边缘被裁掉，用户会以为
         操作列没了）。计划完工 / 优先级 / 备注在编辑弹窗里都能改，
         列上只留"每天要点开看"的那一个。
         日期类也刻意不搬：列表里显示成 2026-11-25 比 计划完工 这个
         宽表头更占地方，而且早会关心的是"谁在做"，不是"哪天交"。 */
      { prop: "team", label: "班组", tight: true },
      /* 排产方式（2026-10-19，**由派工事实派生**）：自动 / 人工 / 未排产。
         要能一眼看见，否则会有人问"为什么自动排产没排它"。
         ⚠ 值来自后端派生（有带 schedule_run 的派工单→自动；
         只有手工派工→人工；没有派工→未排产），**不是**可配置字段。 */
      { prop: "schedule_mode_display", label: "排产方式", type: "badge",
        tight: true },
      /* ⚠ 「检验方式」列已从**列表**移除（2026-10-19）。
         它是本轮新加的维度，但日常盯产线时不必每行看一次；要看请在
         「质量管理」页的待检清单（那里连"还差几次/差几件"一起给）。
         接口里的 inspection_mode_display 字段仍在，随时能加回来。
         删它的直接原因：这一页 13 列 + 选择列 + 操作列在 1318px 容器里
         实测超宽 196px，不减列必然出横向滚动条。 */
      { prop: "status_display", label: "状态", type: "badge", tight: true },
    ],
    filters: [
      /* 这个筛选**不是**"工单的车间"（工单没有车间），而是"派工的车间"：
         后端 ?workshop= 走的是 dispatch 关联的 Exists 子查询。
         写成「车间」会让人以为工单本身带车间，所以标签写「派工车间」。 */
      { key: "workshop", label: "派工车间", options: [] },
      { key: "status", label: "状态", options: [
        { value: "not_started", label: "未开始" }, { value: "running", label: "进行中" },
        { value: "paused", label: "暂停" }, { value: "done", label: "已完成" }] },
      /* 「已完工未入库」：后端 ?unreceived=1 走 Exists 子查询，
         前端只负责把这个开关塞进 query string，不做本地过滤。 */
      { key: "unreceived", label: "入库状态", options: [
        { value: "1", label: "已完工待核对入库" }] },
    ],
    rowActions: [
      /* 展开派工：把这张工单拆出的派工单**就地**列在父行下面。
         为什么不是"跳到派工单页 + 预置工单号筛选"：现场的问题是
         "这张工单拆了哪几张、拆到哪个机台、做完多少"，需要**对着看**；
         跳页要来回切、还会丢掉工单列表的页码与筛选条件。
         为什么 expand 不在 WRITE_ACTIONS 里：它只发一个 GET，不写库。
         readOnlyOk：只读角色也必须能看见派工结构（那是"这活怎么干的"，
         不是配置），所以给了这个例外，模板的可见性判断会自动放行。 */
      { key: "expand", label: "展开派工", expand: true, readOnlyOk: true },
      /* 二维码（2026-10-26）：贴在车间/随单流转用，只读，谁都能点。 */
      { key: "qr", label: "二维码", readOnlyOk: true },
      { key: "turnover", label: "周转标签", show: (r) => r.status === "done" },
      /* 派工：工单 -> 派工单（计划到执行的唯一断点）。已完工工单不可再派。 */
      /* 单张工单排产入口**已从本页移除**（2026-10-19 用户拍板）：
         「自动排产的操作只在【自动排产】菜单下」。
         为什么不在这里留一个"顺手排一下"的按钮：
         排产要看五项输入（路线/工时/机台/交期/待排范围）与优化目标，
         在工单列表里单点一张等于**绕过体检直接改计划** ——
         缺工时的单会被静默跳过，用户还以为排上了。统一入口之后，
         "排产"这件事有且只有一个地方能发起，口径不会再分叉。
         工单行仍保留「展开派工」：看计划是只读动作，不涉及发起排产。
         页面上的 AUTO 角标也保留 —— 它标的是"计划由算法定过"这个事实。 */
      { key: "dispatch", label: "派工", show: (r) => r.status !== "done" },
      { key: "start", label: "开始", show: (r) => r.status === "not_started" },
      { key: "pause", label: "暂停", show: (r) => r.status === "running" },
      { key: "resume", label: "恢复", show: (r) => r.status === "paused" },
      { key: "finish", label: "完工", show: (r) => r.status !== "done" },
      /* ⚠ 报工入口**已迁到派工单页**（2026-10-19 用户拍板）：
         工单页不再有「报工」按钮。产量必须落到具体派工单（车间/机台），
         从工单直接报工会让人以为"整批报一下就行"，而那一批的派工进度全是 0
         —— 现场看到的就是"工单在动、派工单不动"，对不上账。
         要报工请到「派工单」页，在那张单上点「报工」（弹窗会预选该张）。 */
      /* 补入库：只有"已完工且没入库"才有意义。
         received 缺失（后端未 annotate）时保守起见不显示 —— 宁可少一个
         入口，也不要让用户点了才发现重复入库。 */

      /* 删除工单：只有"从没开工、没有任何下游"的单能删
         （WorkOrderViewSet.perform_destroy 会因派工单/报工/质检的 PROTECT 拒绝）。
         用 dispatch_count 这个**列表已带出**的字段先挡一道，不用额外请求。
         注意不能只看 status：未开始但已派工的单也删不掉（派工单是事实记录）。 */
      { key: "del", label: "删除", last: true,
        disabled: (r) => Number(r.dispatch_count) > 0
                       || Number(r.finished_qty) > 0,
        disabledTip: "该工单已派工或已有报工，不能删除（请走「完工」收尾）" },
    ],
    /* 可就地编辑的单元格（Notion 式：点单元格 → 改 → Enter/失焦 → 弹确认）。
       这六个字段全部在 WorkOrderSerializer.WRITABLE_FIELDS 里
       = {plan_qty, plan_start, plan_end, priority, team, machine, remark}，
       PATCH 一定生效，不会出现"改了但没生效还不报错"。
       状态 / 单号 / 产品 / 订单 / 车间一律**不放开**：它们要么走状态机，
       要么是 CREATE_ONLY 外键（PATCH 传了会被静默忽略）。
       其中 plan_start / plan_end / priority / remark 列表里没有列，
       只做在编辑弹窗里改；WRITABLE_CELLS 只声明**表里真有这一列**的字段 ——
       声明了却没列，永远不会被触发，等于写了个假开关。 */
    /* 2026-11-11 BUG 修复：班组来自组织架构主数据，不许在列表里随手改。
       正式修改走编辑弹窗（后端会校验值域）；列表只保留计划数量一个可编辑列。 */
    WRITABLE_CELLS: [
      { prop: "plan_qty", label: "计划数量", type: "number" },
    ],
    form: [
      { key: "sales_order", label: "销售订单", type: "select", required: true,
        createOnly: true, options: [] },
      /* 与工艺路线同一个坑（见 PAGES.routes.form 的注释）：手填产品 ID 会填错，
         而且改单时后端是 CREATE_ONLY —— 改了不生效也不报错。 */
      { key: "product", label: "产品", type: "select", required: true,
        createOnly: true },
      { key: "production_plan", label: "生产方案", type: "select", createOnly: true, options: [] },
      { key: "route", label: "工艺路线", type: "select", required: true,
        createOnly: true, options: [] },
      /* ⚠ 这里**故意没有「车间」「机台」**：工单不带车间机台，
         两者都在派工单上（销售订单 ─1:N→ 工单 ─1:N→ 派工单）。
         要看具体车间/机台，请从派工单看。
         别再把它加回来 —— 模型里这两个字段已经删了，填了也存不下，
         后端要么忽略要么报错，而界面上会变成两个恒为「—」的死字段。 */
      { key: "plan_qty", label: "计划数量", type: "number", required: true, min: 0.01 },
      { key: "over_delivery_rate", label: "超交允收率", type: "number",
        min: 0, max: 100, step: "0.01", suffix: "%",
        ph: "0 = 不表态，由产品/订单继承",
        perm: "mes.change_workorder" },
      { key: "team", label: "班组", ph: "须与组织架构的班组名称一致" },
      /* 排产方式**不在表单里**（2026-10-19 用户拍板，语义修正）：
         它不是"选的"，是"看出来的" ——
           · 算法排到机台   → 自动排产
           · 手点【派工】选机台 → 人工排产
           · 一张派工单都没有 → 未排产
         所以这里没有下拉框。想让它变成「人工排产」，
         去做手工派工；改一个下拉框不会改变任何机台安排，
         只会让列表上的字和事实相反。 */
      /* ========== 检验方式（A8，2026-10-19 落地）==========
         与 qc_records.qc_type（首检/巡检/终检/出货检）是**正交**维度：
           · 检验方式（这里）= 这张工单多严：免检/全检/抽检/巡检
           · 检验阶段（质检记录）= 哪一道门：首检/巡检/终检/出货检
         一张工单可以是"抽检 + 终检"——本字段控制"多严"，下拉做
         多少条首检/终检记录控制"检几次"。
         options **暂时硬编码**（4 个值稳定）：字典 inspection_mode 已 seed
         （report/dict_enum_inventory.html 里有），等 loadChoices 那一层
         统一接字典后改 choices:"inspection_modes"。 */
      { key: "inspection_mode", label: "检验方式", type: "select", default: "none",
        options: [
          { value: "none", label: "免检" },
          { value: "full", label: "全检" },
          { value: "sampling", label: "抽检" },
          { value: "patrol", label: "巡检" }] },
      /* 抽检比例：只在 mode=sampling 时有意义；其它模式会被后端忽略。
         显示成"%"是给人看的判断口径：10 表示每完工 10% 抽一批，存库仍是数字。 */
      { key: "sample_ratio", label: "抽检比例", type: "number",
        min: 0, max: 100, step: "0.01", suffix: "%",
        ph: "mode=抽检 时启用（按计划产量百分比算应检次数）" },
      /* 巡检间隔：只在 mode=patrol 时有意义；默认 120 分钟。 */
      { key: "patrol_interval_min", label: "巡检间隔", type: "number",
        min: 1, step: "1", suffix: "分钟",
        ph: "mode=巡检 时启用（两次巡检的最大间隔）" },
    ],
  },

  /* ---------- 派工单 ----------
     派工单 = 工单到机台之间的执行单元（工单是计划，派工单是执行）。
     这里**不给 form**：创建只走「生产工单」页的「派工」入口批量生成，
     否则会绕过后端"防超派"的工单行锁与总量校验。
     本页只负责：查看 / 状态筛选 / 开工 / 暂停 / 恢复 / 完工（界面统一叫「开工」，
     对应动作 key 仍是 claim、接口仍是 /claim/）。

     ↑ 2026-10 修订：现在支持**改单**，但刻意**不是 form**，而是 editForm ——
     用户原话"派工单在详情页面上好像只是张截图，需要能直接编辑"。
        · `form` 在模板里绑的是「新增」按钮，给派工单加 form 就会出现一个
          "手工建派工单"的入口，绕过 dispatch_from_work_order 的工单行锁与
          防超派总量校验。所以新增入口保持一个都没有；
        · `editForm` 只参与「编辑」入口与表单字段，不产生「新增」。
          字段只声明后端白名单里真的可写的（team / operator_name /
          plan_start / plan_end / remark）。plan_qty **不在白名单**，
          也**不放进表单** —— 派工量唯一的写入口是
          POST /work-orders/{id}/dispatch/。 */
  dispatches: {
    title: "派工单", endpoint: B + "/mes/dispatches/", searchDebounce: 300,
    /* 详情弹窗顶部只读进度：计划=plan_qty，完成=done_qty */
    progress: { planProp: "plan_qty", doneProp: "done_qty", pctProp: "progress_pct",
                planLabel: "计划", doneLabel: "已完成" },
    note: "派工单由生产工单生成。调整派工数量请到生产工单；本页可维护班组、操作工、计划时间和备注。",
    cols: [
      /* 两列单号都设 minW（2026-10-19 修：用户实测这两列文字重叠）。
         派工单号形如 WO-20261019-0012-03（19 字符），工单号 16 字符，
         在全局下限 60px 下必然溢出；fixed 布局又不会自动撑开，
         文字就叠到隔壁列上。minW 只抬这两列的下限，不影响其它列。 */
      { prop: "dispatch_no", label: "派工单号", minW: 155, autoTag: true },
      { prop: "wo_no", label: "工单号", minW: 135,
        link: { doc_type: "work_order", no_prop: "wo_no" } },
      { prop: "product_name", label: "产品" },
      { prop: "workshop_display", label: "车间" },
      /* 机台：**空值必须是红色「未指派」**，不能是 — 或空白 ——
         "已派工但无机台"正是这些单点开工会被后端拒的原因（"还没指定机台"），
         扫一眼能看见比点进编辑才发现要好。
         有值时显示机台编码，悬停给机台名（编码用于对账，名字用于认机台）。 */
      { prop: "machine_code", label: "机台", type: "machine" },
      { prop: "team", label: "班组" },
      { prop: "operator_name", label: "操作工" },
      { prop: "plan_qty", label: "计划", align: "r" },
      { prop: "done_qty", label: "完工", align: "r" },
      { prop: "progress_pct", label: "进度", type: "progress" },
      { prop: "status_display", label: "状态", type: "badge" },
    ],
    filters: [
      { key: "workshop", label: "车间", options: [] },
      { key: "status", label: "状态", options: [
        { value: "pending", label: "待派工" },
        { value: "assigned", label: "已派工" },
        { value: "running", label: "执行中" },
        { value: "paused", label: "暂停" },
        { value: "done", label: "已完工" }] },
    ],
    rowActions: [
      { key: "turnover", label: "周转标签", show: (r) => r.status === "done" },
      /* 开工：机台/班组把单子接到自己名下（assigned -> running）。
         ⚠ 界面文案统一叫「开工」——同一个动作在工单页子行也叫「开工」。
         用户原话："派工单页的【认领】改成【开工】；在生产工单页面看到的派工单
         就是【开工】，统一一下。"
         **key 仍是 claim、接口仍是 POST /dispatches/{id}/claim/** —— 那是契约，
         改字面量会断；只有给人看的 label 统一。 */
      { key: "claim", label: "开工", show: (r) => r.status === "assigned" && !r.report_block_reason },

      { key: "retryBackflush", label: "补扣物料", show: (r) => r.can_retry_backflush === true },
      { key: "generate_issue", label: "补生成投料单", show: (r) => r.can_generate_issue === true },
      { key: "pause", label: "暂停", show: (r) => r.status === "running" },
      { key: "resume", label: "恢复", show: (r) => r.status === "paused" && !r.report_block_reason },
      /* 报工（2026-10-19 从工单页迁过来，用户要求）：
         派工单才是"这批活在这台机上做多少"的执行单元，报工落在这里，
         产量才会同时记到工单和派工单两个口径上；从工单报工只能记工单，
         派工进度永远是 0。
         ⚠ report 必须排在 del 之前 —— 否则"删除"会占掉 last 位置，
         报工被挤到最右边看不见。

         ---- 2026-10-26 修可见性（用户原话："只看到报工次数，没看到报工入口"）----
         原来 `show: running || paused`，看似严谨，实际两条都不对：
         ① **理由错了**：老注释说"assigned 报工等于跳过开工直接算产量"。查后端
            `mes/services.py::report_progress` 第 258 行：报工后会
            `if dispatch.status == ASSIGNED: dispatch.claim(...)` —— **后端自己会
            把单推到执行中**，根本不存在"跳过开工"。前端这条收紧是凭想象加的。
         ② **代价很大**：实测演示库 248 张派工单 = assigned 89 / done 127 /
            running 28 / pending 4。按老条件，**216 张单看不到这个按钮**，
            而其中 127 张 done 恰恰是最想看"为什么不能报"的那一批。

         现在：一律显示；不能报的置灰 + 说明原因。
         「按钮看得见点不动」还有人查，「按钮消失」没人查得出来。
         两个禁用态与后端真实判据一一对应：
           · pending → 后端 `DispatchList.assign()` 要求必须有机器
             （模型层抛 IllegalTransition，数据库有 CheckConstraint 兜底）
           · done    → 后端 `report_progress` 直接 raise「派工单已完工，不能继续报工」 */
      { key: "report", label: "报工",
        disabled: (r) => r.status === "done" || r.status === "pending" || !!r.report_block_reason,
        disabledTip: "所属工单或派工单已完工，或派工单尚待派工；请核对状态" },
      /* 完工只对已开工的单有效：assigned 直接完工后端会 400（该做的是取消派工） */
      { key: "finish", label: "完工",
        show: (r) => (r.status === "running" || r.status === "paused") && !r.report_block_reason },
      /* 删除派工单：已完工/已报工的单不能删（报工流水引用它）。
         用 report_count 这个列表已 annotate 的字段先挡一道。 */
      { key: "del", label: "删除", last: true,
        disabled: (r) => r.status === "done" || Number(r.report_count) > 0,
        disabledTip: "已完工或已报工的派工单一律不能删除（那是产量事实记录）" },
    ],
    /* 改单表单：**只放后端 WRITABLE_FIELDS 里的字段**。
       DispatchListSerializer.WRITABLE_FIELDS = {team, machine, operator_name,
       plan_start, plan_end, remark}。machine 故意不做成下拉 ——
       /mdm/choices 里没有机台清单（只有 /mdm/machines/all?workshop= 一次一问），
       给一个空下拉比不给更糟；换机台走「派工」重拆。
       命名成 editForm 而不是 form：见本节标题下的说明 —— form 会生成
       「新增」按钮，而派工单不该有手工新建入口。 */
    editForm: [
      /* 机台：**这一栏以前缺失**，于是"自动派工出来的无机台单"在界面上无路可补 ——
         而"重拆"对已报工/已完工的单是断的（删除按钮对 done / report_count>0 禁用）。
         结果只能靠命令行一次性补数据。选项在 openForm 里按该单车间动态注入
         （见 prepareDispatchEdit），这里只声明"是个下拉"。 */
      { key: "machine", label: "机台（按车间联动）", type: "select", options: [] },
      { key: "team", label: "班组", ph: "须与组织架构的班组名称一致" },
      { key: "operator_name", label: "操作工", ph: "须与在职人员姓名或工号一致" },
      { key: "plan_start", label: "计划开始", type: "date" },
      { key: "plan_end", label: "计划完工", type: "date" },
      { key: "remark", label: "备注", span: "all" },
    ],
    /* 2026-11-11 BUG 修复：班组 / 操作工都来自组织架构主数据，
       列表上不许「直接随便修改」；正式变更走编辑弹窗，且后端校验值域。
       留空数组而不是删掉这个键：框架层 cellDef 依赖它存在。 */
    WRITABLE_CELLS: [],
  },

  /* ---------- 质检记录 ----------
     质检是 MES 的独立业务对象：检验类型（首检/巡检/终检/出货检）
     与结果（合格/不合格/让步接收）。结果列用 badge 让"不合格"一眼可见，
     配色走 badgeCls 语义色：合格→ok、不合格→err、让步接收→warn。 */
  quality: {
    /* 2026-10-19 改名：质检记录 → 质量管理（菜单名同步在 dashboard/roles.py）。
       这一页现在有两块：上方「待检」（要干的活）+ 下方历史记录（干过的活）。 */
    title: "质量管理", endpoint: B + "/mes/quality-records/",
    /* 标记：本页有「待检」面板，模板据此在列表上方渲染那一块。
       不用 view==='quality' 硬编码在模板里 —— 页面改名/换 key 时要跟着改两处。 */
    pendingPanel: true,
    cols: [
      { prop: "wo_no", label: "工单号",
        link: { doc_type: "work_order", no_prop: "wo_no" } },
      { prop: "qc_type_display", label: "检验类型" },
      { prop: "result_display", label: "检验结果",
        type: "badge" },
      { prop: "qty_checked", label: "检验数", align: "r" },
      { prop: "qty_defect", label: "不良数", align: "r" },
      { prop: "defect_code", label: "不良代码" },
      { prop: "defect_desc", label: "不良描述" },
      { prop: "inspector", label: "检验员" },
      { prop: "inspected_at", label: "检验时间",
        type: "datetime" },
    ],
    filters: [
      { key: "qc_type", label: "检验类型", options: [
        { value: "fai", label: "首检" }, { value: "ipqc", label: "巡检" },
        { value: "fqc", label: "终检" }, { value: "oqc", label: "出货检" }] },
      { key: "result", label: "检验结果", options: [
        { value: "pass", label: "合格" }, { value: "fail", label: "不合格" },
        { value: "concession", label: "让步接收" }] },
    ],
    rowActions: [
      /* 质检记录是"质量事故的原始凭证"，删了就没法复盘。
         后端允许删（ModelViewSet），但 UI 上给明确后果说明再确认。 */
      { key: "del", label: "删除", last: true },
    ],
    form: [
      /* ⚠ 工单 / 派工单这两个字段**不建议手填**（它是主键）。
         正常路径是从上方「待检」清单点「质检」进来 —— 那时这两个字段
         会被预填并锁定。保留手填入口是为了"补录历史质检"（比如纸单转电子），
         但 `type: "text"` 而不是 number：主键长得像数字，用 number 会让人
         以为要算加减（现场真这么理解过）。 */
      { key: "work_order", label: "工单 ID", required: true,
        ph: "建议从上方「待检」清单点「质检」进入，自动带出" },
      /* 派工单（2026-10-19 新增）：留空 = 只挂工单的整批质检。
         填了它，这条质检就会同时出现在该派工单的详情里（"同步至派工单"）。 */
      { key: "dispatch", label: "派工单 ID",
        ph: "留空 = 整批质检（只挂工单）；填了则同步到该派工单" },
      { key: "qc_type", label: "检验类型", type: "select", options: [
        { value: "fai", label: "首检" }, { value: "ipqc", label: "巡检" },
        { value: "fqc", label: "终检" }, { value: "oqc", label: "出货检" }] },
      { key: "result", label: "检验结果", type: "select", options: [
        { value: "pass", label: "合格" }, { value: "fail", label: "不合格" },
        { value: "concession", label: "让步接收" }] },
      { key: "qty_checked", label: "检验数量", type: "number", min: 0 },
      { key: "qty_defect", label: "不良数量", type: "number", min: 0 },
      { key: "defect_code", label: "不良代码" },
      /* 显式跨列：不良描述是"半句话"级别的内容，给一整行才装得下。
         span 是**页面级**的排版覆盖（规则见 static/js/form_layout.js 里
         formSpans 的注释），不想改全局规则表时，就在具体字段上写
         span:"all" / span:2 / span:1。 */
      { key: "defect_desc", label: "不良描述", span: "all" },
      { key: "inspector", label: "检验员" },
    ],
  },

  /* ---------- 报工记录 ----------
     口径说明：后端没有"全量报工明细"列表接口，只有
     /api/v1/mes/work-orders/{id}/reports/（单工单明细，非分页）。
     所以本页沿用**工单维度**视图，但列全部换成报工口径字段，
     行内"报工"按钮写库落到 ReportRecord。 */
  reports: {
    title: "报工记录", endpoint: B + "/mes/work-orders/", searchDebounce: 300,
    note: "按工单汇总报工结果。点击工单号或报工次数，在关联单据中查看逐条报工记录。",
    cols: [
      { prop: "wo_no", label: "工单号",
        link: { doc_type: "work_order", no_prop: "wo_no" } },
      { prop: "order_no", label: "来源订单",
        link: { doc_type: "sales_order", no_prop: "order_no" } },
      { prop: "product_name", label: "产品",
        link: { doc_type: "product", no_prop: "product_code" } },
      { prop: "workshop_display", label: "车间" },
      { prop: "team", label: "班组" },
      { prop: "finished_qty", label: "已完工", align: "r" },
      { prop: "good_qty", label: "良品", align: "r" },
      { prop: "scrap_qty", label: "报废", align: "r" },
      { prop: "good_rate", label: "良品率", align: "r", suffix: "%" },
      { prop: "report_count", label: "报工次数", align: "r",
        link: { doc_type: "work_order", no_prop: "wo_no", stage: "report" } },
    ],
    filters: [
      { key: "workshop", label: "车间", options: [] },
      { key: "status", label: "状态", options: [
        { value: "not_started", label: "未开始" }, { value: "running", label: "进行中" },
        { value: "paused", label: "暂停" }, { value: "done", label: "已完成" }] },
    ],
    /* 报工记录是**只读台账**（2026-10-19 用户要求拿掉报工按钮）：
       这里看的是"已经报了多少"，不是"去报工"的地方 —— 报工入口在派工单页。
       在同一页既有"历史流水"又有"新建一条"，用户很容易在错误的一行上点报工，
       把产量记到别的派工单上（而报工流水本身不能改，只能再报一笔冲回来）。
       readOnlyPage 是项目约定（smoke 检查它必须有 ≥6 字原因），
       不写会被判成"忘了做动作"。 */
    readOnlyPage: "报工记录是只读台账，只查历史流水；要报工请到「派工单」页对应那张单上操作",
    rowActions: [],
  },

  /* ---------- 仓库库位 ---------- */
  warehouse: {
    title: "仓库库位", endpoint: B + "/wms/warehouses/",
    cols: [
      { prop: "code", label: "仓库编码" },
      { prop: "name", label: "仓库名称" },
      { prop: "wtype", label: "类型" },
      { prop: "workshop_display", label: "所属车间" },
      { prop: "location_count", label: "库位数", align: "r" },
    ],
    filters: [],
    rowActions: [
      /* 有库位的仓库不能删：删了仓库，库位/库存/流水全变成指不到的引用。
         location_count 是列表已带出的数，不用额外请求。 */
      { key: "del", label: "删除", last: true,
        disabled: (r) => Number(r.location_count) > 0,
        disabledTip: "该仓库下还有库位，请先删除库位" },
    ],
    form: [
      { key: "code", label: "仓库编码", required: true, ph: "如 WH-RAW" },
      { key: "name", label: "仓库名称", required: true },
      { key: "wtype", label: "仓库类型", type: "select", options: [
        { value: "raw", label: "原料仓" }, { value: "wip", label: "在制品仓" },
        { value: "finished", label: "成品仓" }, { value: "scrap", label: "废品仓" }] },
      { key: "workshop", label: "所属车间", type: "select", options: [] },
    ],
  },

  /* ---------- 库存查询 ---------- */
  inventory: {
    title: "库存查询", endpoint: B + "/wms/inventories/",
    cols: [
      { prop: "material_code", label: "物料编码", link: { action: "inventory_detail" } },
      { prop: "material_name", label: "物料名称" },
      { prop: "batch_no", label: "批次" },
      { prop: "location_code", label: "库位" },
      { prop: "warehouse_name", label: "仓库" },
      /* 数量与单位合并成一列（2026-11-26 多单位 P1）：后端下发
         "3090.6 米（3.091 卷）" —— 基本单位 + 替代单位一起给。
         为什么不拆两列：拆开就要前端自己做除法（C-004 禁止前端重算后端结论），
         而且"数量 3090.6 / 单位 米 / 替代 3.091 卷"三列读起来比一句话慢。
         数值仍可从接口的 quantity 字段拿到（导出/统计用它）。 */
      { prop: "quantity_display", label: "数量", align: "r" },
    ],
    filters: [],
    /* 库存查询**刻意没有**入库/出库入口（2026-10-19 用户拍板）：
       库存页是**只读台账**（这批货现在有多少、在哪），
       出入库是**单据动作**，走「出入库管理」新建单据 —— 那里有来源单号、
       批次、目标货位这些必填项，而库存页直接给你两个按钮会让人以为
       "在这儿点一下就出入库了"，绕开单据凭证。
       一句话：看账的地方不放记账的按钮。
       readOnlyPage 是项目约定（smoke 会检查它必须有 ≥6 字的原因文案），
       不写会被判成"忘了做动作"。 */
    readOnlyPage: "库存是只读台账，看账的地方不放记账按钮；出入库请到「出入库管理」新建单据",
    rowActions: [],
  },

  /* ---------- 搬运任务（MHS，2026-11-18）----------
     为什么放「仓储与调度」而不是独立一级：ISA-95 把搬运归
     Inventory Operations 的 Dispatching/Execution/Tracking，本身不是独立域。
     一线人员要的是"打开就看到待办"，用待办徽标解决，不用拆一级（见评估文档 §0）。
     状态只由动作推进，PATCH status 不开放 —— 与调度单同一取舍。 */
  move_tasks: {
    title: "搬运任务", endpoint: B + "/mds/move-tasks/",
    cols: [
      { prop: "task_no", label: "任务号" },
      { prop: "direction_display", label: "方向" },
      { prop: "executor_display", label: "执行方式", type: "badge" },
      { prop: "status_display", label: "状态", type: "badge" },
      { prop: "from_location_code", label: "起点" },
      { prop: "to_location_code", label: "终点" },
      { prop: "to_warehouse_code", label: "期望仓" },
      { prop: "actual_warehouse_code", label: "实际仓" },
      { prop: "carrier_code", label: "载具" },
      { prop: "duration_min", label: "时长(分)", align: "r" },
      { prop: "on_time", label: "准时", type: "badge" },
      { prop: "from_ref_no", label: "来源单号" },
    ],
    filters: [
      { key: "status", label: "状态", options: [
        { value: "draft", label: "草稿" },
        { value: "released", label: "已释放" },
        { value: "assigned", label: "已派单" },
        { value: "moving", label: "搬运中" },
        { value: "arrived", label: "已送达" },
        { value: "confirmed", label: "已确认" },
        { value: "cancelled", label: "已取消" },
        { value: "failed", label: "失败" }] },
      { key: "direction", label: "方向", options: [
        { value: "inbound", label: "仓→车间" },
        { value: "outbound", label: "车间→仓" }] },
      { key: "is_auto", label: "执行", options: [
        { value: "1", label: "仅自动" }] },
      { key: "is_manual", label: "人工", options: [
        { value: "1", label: "仅人工" }] },
    ],
    /* 新建表单：支持"单物料"与"多物料混装"两种填法。
       多物料用文本域（一行一条：物料,批次,数量,单位[,标签号]），
       因为通用表单是平铺字段、装不下子表；而这一页 80% 是单物料，
       为少数混装场景单独做一个弹窗式表单不划算（Less is better）。
       目的地不让人填：按物料的默认仓库自动解析（用户 2026-11-18 确认的路由链）。 */
    form: [
      { key: "direction", label: "方向", type: "select", required: true, options: [
        { value: "inbound", label: "仓→车间（领料/上料）" },
        { value: "outbound", label: "车间→仓（下料/入库）" }] },
      { key: "from_location_code", label: "起点库位编码", required: true,
        ph: "如 WH-AUX-01", hint: "填库位编码；目的地按物料默认仓库自动解析" },
      { key: "executor_type", label: "执行方式", type: "select", required: true, options: [
        { value: "manual_forklift", label: "人工叉车" },
        { value: "manual_person", label: "人工搬运" },
        { value: "auto_agv", label: "自动 AGV" },
        { value: "auto_rgv", label: "自动 RGV" },
        { value: "auto_conveyor", label: "自动输送线" },
        { value: "auto_forklift", label: "自动叉车（AGV 叉车）" }] },
      { key: "material_code", label: "物料编码", ph: "单物料时填这里" },
      { key: "batch_no", label: "批次号", hint: "搬运必须记批次，否则追溯断链" },
      { key: "qty", label: "数量", type: "number" },
      { key: "unit", label: "单位", ph: "kg / piece" },
      { key: "carrier_code", label: "载具号", ph: "托盘/料箱号（可空）" },
      { key: "lines_text", label: "多物料混装", type: "textarea",
        hint: "一行一条：物料编码,批次号,数量,单位[,标签号]。填了这里就以它为准" },
      { key: "promised_at", label: "承诺送达", type: "text",
        ph: "2026-11-18 17:00（可空）" },
      { key: "from_ref_no", label: "来源单号", ph: "投料单/报工单（可空）" },
    ],
    /* 动作只按后端 status 出现，不做前端推测
       （推测与后端状态机不一致 = 能点但报错） */
    rowActions: [
      { key: "release", label: "释放", show: (r) => r.status === "draft", readOnlyOk: true },
      { key: "dispatch", label: "派单",
        show: (r) => ["released", "failed"].indexOf(r.status) >= 0, readOnlyOk: true },
      { key: "start", label: "开始", show: (r) => r.status === "assigned", readOnlyOk: true },
      { key: "arrive", label: "送达", show: (r) => ["assigned", "moving"].indexOf(r.status) >= 0, readOnlyOk: true },
      { key: "confirm", label: "确认收货", show: (r) => r.status === "arrived", readOnlyOk: true },
      { key: "cancel", label: "取消",
        show: (r) => ["draft", "released", "assigned", "moving", "arrived"].indexOf(r.status) >= 0,
        readOnlyOk: true },
    ],
  },

  /* ---------- 批次追溯（2026-11-18，ISA-95 MaterialLot）----------
     为什么在「仓储与调度」而不是「物料与工艺」：
     ISA-95 Part 3 把"批次谱系 + 有效期"归 Inventory Operations 的 Tracking，
     物料与工艺是 Definition 域（管"物料是什么"，不管"某批次现在什么状态"）。
     四个筛选对应四类真实问题：哪类料 / 什么状态 / 快过期没 / COA 交了没。
     readOnlyPage：放行/拒收是质量动作，看账的地方不放改账的按钮。 */
  /* 批次追溯（2026-11-18）：**自定义视图**，不用通用列表渲染器。
     为什么：一页两视图（台账 / 成品反查），通用渲染器只支持"一个 endpoint
     + 筛选下拉"，装不下"输入成品 → 工单/投料单/物料三层树"。
     渲染走 base.html 的 x-if="view==='lots'" + static/js/lots.js。 */
  lots: { title: "批次追溯" },

  /* ---------- 出入库流水 ---------- */
  movements: {
    title: "出入库流水", endpoint: B + "/wms/movements/",
    cols: [
      { prop: "movement_no", label: "单号" },
      { prop: "created_at", label: "时间", type: "datetime" },
      { prop: "mtype_display", label: "类型", type: "badge" },
      { prop: "material_code", label: "物料编码",
        link: { doc_type: "product", no_prop: "material_code", soft: true } },
      { prop: "material_name", label: "物料名称" },
      { prop: "location_code", label: "库位" },
      { prop: "quantity", label: "数量", align: "r" },
      { prop: "unit_display", label: "单位" },
      { prop: "ref_no", label: "关联单号" },
      { prop: "operator", label: "操作人" },
    ],
    filters: [{ key: "mtype", label: "类型", options: [
      { value: "inbound", label: "入库" }, { value: "outbound", label: "出库" },
      { value: "transfer", label: "移库" }, { value: "adjust", label: "调整" }] }],
    /* 这一列原来是**整列不渲染**的：流水接口是 ReadOnlyModelViewSet、
       本页也没有 form，于是 visibleActions 恒为空 -> showActionCol 为 false。
       用户看到的就是"别的页有操作列，这页没有"。
       能做且真有用的是「查库存」：跳「库存查询」并按该物料编码预置筛选，
       走的是 /wms/inventories/?material_code= 这条真实存在的过滤条件。
       标 readOnlyOk：查库存是纯粹的读动作，只读角色必须能用。 */
    rowActions: [
      { key: "stock", label: "查库存", readOnlyOk: true },
    ],
  },

  /* =====================================================================
     系统管理（原生页面，替代原先"内嵌 /admin iframe"的做法）
     ---------------------------------------------------------------------
     为什么要把这四页做成原生页面，而不是继续用 Django admin：
       1. admin 是**按表组织**的：给一个人授权车间要跨
          「用户 → 组 → UserWorkshop」三张表跳三次，用户根本找不到；
       2. admin 的权限模型是 Django 的权限表，而本系统授权的真源是
          dashboard/roles.py 的 ROLES 声明 + UserWorkshop 两张表，
          在 admin 里改完常常"看起来改了，其实没生效"；
       3. admin 的界面语言/交互与作业台完全不同，车间用户每次都要重新学。
     所以这四页按"我要做什么"组织：用户 / 角色权限 / 组织架构 / 数据字典。

     字段名以 common/sysviews.py、common/views.py 为准，两个坑先记在这里：
       · 用户的授权车间**写读不同名**：写 workshop_codes（编码数组），
         读 workshops（编码）/ workshop_labels（中文名）；
       · 角色名 name 是后端只读字段（角色名是全系统引用键，改名会让
         相关账号突然看不到菜单），所以本页不提供新建。
     ===================================================================== */

  /* ---------- 用户管理 ---------- */
  users: {
    title: "用户管理", endpoint: B + "/common/users/", searchDebounce: 300,
    note: "登录名建后不可改（它同时是全库审计字段，历史单据上的「谁干的」存的就是它）；" +
          "未设置个人显式车间时，范围按角色和所属组织确定。配了「所属部门」之后，" +
          "这个部门单据的审批会优先走该部门负责人（组织架构页设置）。",
    cols: [
      { prop: "username", label: "登录名" },
      { prop: "display_name", label: "姓名" },
      /* 部门（2026-11-12）：来自员工档案，不是账号字段。空 = 没建档案，
         这类账号在审批路由里找不到部门负责人（实测 14 个账号里 9 个如此）。 */
      { prop: "department", label: "部门" },
      /* 数组字段（角色 / 授权车间）：由 cellText 用顿号连成一格。
         模板只认 badge/bool/progress 三种特殊单元格，加一种新的就要改模板，
         而"生产主管、车间主任"连在一格里已经够读。 */
      { prop: "roles", label: "角色" },
      { prop: "workshop_labels", label: "个人显式车间" },
      { prop: "effective_scope_label", label: "当前车间范围" },
      { prop: "scope_source_label", label: "范围来源" },
      { prop: "readonly_role_label", label: "只读限制" },
      { prop: "is_active", label: "启用", type: "bool" },
      { prop: "last_login", label: "最后登录", type: "datetime" },
    ],
    filters: [
      /* 值必须是字面量 "true"/"false"：后端 SysUserViewSet 只认这两个
         （sysviews.py: if active in ("true","false")），传 1/0 会被**静默忽略** ——
         表现为"下拉选了没反应"，比直接报错更难查。 */
      { key: "is_active", label: "状态", options: [
        { value: "true", label: "仅启用" },
        { value: "false", label: "仅停用" }] },
    ],
    rowActions: [
      /* 三条硬规则后端都会拦（删自己 / 删最后一个超管 / 非超管删超管），
         但"点了才知道"体验差，所以把明显不能删的直接置灰。
         selfGuard 见 actDisabled()：只有 app 实例知道"我是谁"，
         PAGES 里的箭头函数拿不到 this，不能在这里写判断。 */
      { key: "del", label: "删除", selfGuard: true, last: true,
        disabled: (r) => !!r.is_superuser,
        disabledTip: "超级管理员不能在这里删除" },
    ],
    form: [
      { key: "username", label: "登录名", required: true, createOnly: true,
        ph: "登录用，建后不可改" },
      { key: "display_name", label: "姓名", required: true },
      { key: "email", label: "邮箱", type: "email" },
      /* requiredCreate：新建必填、编辑可空（留空 = 不修改）。
         写 required:true 会让编辑态永远提交不了（校验一直报"不能为空"）；
         写 allow blank 又会让新建漏设密码（账号建出来登不进去）。 */
      { key: "password", label: "密码", type: "password",
        requiredCreate: true, minLen: 6,
        ph: "新建必填（≥6 位）；编辑时留空表示不修改原密码" },
      { key: "is_active", label: "启用", type: "select", options: [
        { value: "true", label: "启用" },
        { value: "false", label: "停用" }] },
      /* role_ids 是**写入键**。后端现在会回显它（当前组的 id 数组），所以正常
         情况下直接用它预填；from/fromChoices 是给"回显缺失"兜底的：
         用角色名 roles 经 /common/choices 映射回 id。
         为什么兜底不能省：预填失败 = 角色栏是空的，用户只"追加"一个新角色，
         PUT 的 role_ids 就是全量覆盖，原来那个角色被静默删掉。
         （后端还没回显角色的那版就是这样丢权的，踩过一次。） */
      { key: "role_ids", label: "角色（逗号填 id）", multi: true, multiNum: true,
        from: "roles", fromChoices: "roles", choices: "roles",
        ph: "留空=不修改；建议用下面的「追加角色」" },
      { key: "role_add", label: "追加角色", type: "select", action: true,
        addTo: "role_ids", multiNum: true, choices: "roles" },
      { key: "workshop_codes", from: "workshops",
        label: "授权车间（逗号填车间编码）", multi: true, choices: "workshops",
        span: "all",
        ph: "留空=不修改；未设置个人显式授权时，范围按角色和所属组织确定" },
      { key: "workshop_add", label: "追加车间", type: "select", action: true,
        addTo: "workshop_codes", choices: "workshops" },
      /* ---------------- 员工档案（2026-11-12） ----------------
         为什么要在这里配：审批按「创建人所属部门」找负责人，没档案的账号
         永远找不到 —— 而"这个账号是谁、在哪个部门"只有管理员知道。
         选一个部门就自动建档案（工号留空生成 A-<登录名>），不必先去组织架构
         建员工再回来绑账号（那是两次跳转）。
         清空下拉 = 解绑（档案保留，员工离职时工号与工龄还要用）。 */
      { key: "department_id", label: "所属部门", type: "select", span: "all",
        ph: "留空=不绑定（该账号不参与部门审批路由）" },
      { key: "employee_no", label: "工号",
        ph: "留空自动生成 A-登录名；已有档案可改，占用会报错" },
    ],
  },

  /* ---------- 角色权限 ---------- */
  roles: {
    title: "角色权限", endpoint: B + "/common/roles/",
    note: "角色 = 一组「能看哪些菜单」+「能调哪些接口」+「能看哪些车间」。" +
          "点「编辑」在右侧抽屉里勾选；新建角色后立即生效，不需要改代码。" +
          "角色名建后不可改 —— 它是菜单白名单、车间授权与演示账号的引用键。",
    /* 增/改都不走通用弹窗（2026-11-12）：一个角色要配 54 个菜单 + 551 条权限，
       居中弹窗塞不下，滚到底部时「保存」已经不在视野里。交给专用抽屉
       （static/js/role_perms.js，复用 .modal-box.is-drawer）。
       这里只声明"交给谁"，openForm 负责转交。 */
    customForm: "roles",
    toolbar: [{label: "授权变更记录", action: "openPermissionAudit", icon: "history", superuserOnly: true}],
    /* 写后校验：perms 是"读出来给你看 + 写进去改权限"的同一个字段名，
       后端曾经把它写成只读的 SerializerMethodField —— 请求 200、页面提示
       "保存成功"，权限却一个字没变。这种静默失败最难查（用户第二天才发现）。
       现在后端已改成可写（to_representation 补读 / validate+update 落库），
       但这类"出参与入参同名、模型上又没有这个属性"的字段很容易再被改坏，
       所以保留一次回读比对：不一致就明说"没生效"，绝不只报成功。 */
    verify: ["perms"],
    cols: [
      { prop: "name", label: "角色名" },
      { prop: "user_count", label: "人数", align: "r" },
      { prop: "perm_count", label: "权限数", align: "r" },
      /* 刻意不铺开 perms 数组：一个角色十几个 codename，整列会有两百多字符宽，
         把「人数/权限数」挤到屏幕外。权限原文在「编辑」弹窗里看。 */
    ],
    filters: [],
    form: [
      { key: "name", label: "角色名", required: true, createOnly: true,
        ph: "角色定义的键，建后不可改" },
      { key: "perms", label: "权限 codename", multi: true, span: "all",
        ph: "英文逗号分隔，如 view_product,add_product；留空=不修改" },
      /* 「追加」下拉是这一轮多选降级的关键：模板没有多选控件，
         112 个 codename 靠手打不现实，所以给一个可点的选择器 ——
         选中即追加到上一栏，自己清空。见 onFieldChange / appendMulti。 */
      { key: "perms_add", label: "追加权限（选一个自动加进上一栏）",
        type: "select", action: true, addTo: "perms", choices: "permissions",
        span: "all" },
    ],
  },

  /* ---------- 组织架构（只读总览） ----------
     车间是代码里的枚举（common/enums.py），不是数据表，所以这一页只能看，
     不能新增/改名。真要做"工厂→厂区→车间→产线"，得先把 Workshop 表化。
     接口返回的是 {workshops, roles, note}，**不是** DRF 分页结构，
     挂一个 listFrom 适配器就能复用整张列表页（表头/空态/列宽/搜索），
     不必为它单写一套渲染分支 —— 少一套分支 = 少一处会走偏的实现。 */
  /* 车间授权**已从侧边栏移除并入组织架构页**（2026-10-19）。
     上一版挪到独立 key 挂回「系统管理」分组，本轮用户反馈侧边栏还要再删：
     ① 给具体的人授权车间，本来就在「用户管理」页（workshop_codes 字段），
        这里只读总览（谁看得到哪个车间）只对排查问题有用，不是日常入口；
     ② 真正的"合并到组织架构"已在组织架构页里加了「车间授权」区块
        （见 base.html 员工 panel 之后 / org.auth + loadOrgAuth），
        侧边栏这一格是重复入口。
     ⚠ 页面本身保留：深链 #workshopRoles 仍可直达（按项目约定，
     不挂菜单的页面也留路由作为排障回退路径，参考 wms/inbound 等）。 */
  workshopRoles: {
    title: "车间授权", noMenu: true,
    endpoint: B + "/common/org/",
    listFrom: (d) => {
      /* 口径在后端（sysviews.org_view）：workshops[].roles 已经是
         "**谁能看到这个车间**"，管理层角色（workshops=None）出现在每一行。
         所以这里**不再自己聚合**（上一版前端把 workshops_all 的角色并进每一行，
         后端改口径后会重复计数）。
         只剩两件事：
           1) 补 id —— 模板 x-for 用 row.id 做 key，而车间只有 code；
           2) 给"不限车间"的角色名标上（全车间）—— 名单来自接口的
              roles_all_workshops，只是加个后缀，不重新聚合、不改顺序。 */
      const all = (d && d.roles_all_workshops) || [];
      const items = ((d && d.workshops) || []).map((w) => {
        const roles = (w.roles || []).map(
          (n) => (all.indexOf(n) >= 0 ? n + "（全车间）" : n));
        return Object.assign({ id: w.code }, w, { roles: roles });
      });
      return { items: items, total: items.length, note: d && d.note };
    },
    /* 兜底口径说明：接口正常时用接口返回的 note（见 pageNote），
       这里只在前端自己拼文案会走偏时保底。 */
    note: "车间是代码里的枚举，不支持在这里新增或改名。" +
          "「授权角色」= 谁能看到这个车间；「授权人数」= 实际授权记录（UserWorkshop）。" +
          "给具体的人授权车间请到「用户管理」。",
    cols: [
      { prop: "label", label: "车间" },
      { prop: "code", label: "编码" },
      { prop: "role_count", label: "授权角色数", align: "r" },
      { prop: "user_count", label: "授权人数", align: "r" },
      { prop: "roles", label: "角色" },
    ],
    filters: [],
  },

  /* ---------- 组织架构（左树右列表） ----------
     这一页**不设 endpoint**：isListView = !!cfg.endpoint，所以它不会走通用列表；
     内容由 base.html 里 x-if="view==='org'" 的分支渲染。
     数据来自三个接口（契约见 team-lead 的说明）：
       GET /mdm/org/tree/                    整棵树 + counts
       GET /mdm/positions/?org_unit=<id>     岗位
       GET /mdm/employees/?org_unit=<id>&include_children=1&kw=   员工
     字段名一律对 mdm/serializers.py，不猜。 */
  org: {
    title: "组织架构",
    note: "左侧是组织树（人数含所有下级），右侧是该节点的岗位与员工。" +
          "员工列表默认包含下级部门的人 —— 所以树上「40 人」和列表条数能对上，" +
          "只显示本节点时两者本来就不该相等。",
  },

  /* ---------- 菜单配置（系统管理） ----------
     没有 endpoint：内容由 base.html 的 x-if="view==='menulayout'" 分支渲染。
     数据契约（后端在做）：
       GET /api/v1/common/menu-layout/ → {hidden:[key], order:[key],
            menus:[{key,title,group,icon}]}   ← menus 是**该用户有权限看到的全部**（含被隐藏的）
       PUT 同路径（只允许超管）→ {hidden, order}
     ⚠ 接口 404 时必须说"接口未就绪"，不能渲染成"配置为空"：
     那会把"功能还没做"伪装成"你还没配过"。 */
  menulayout: {
    title: "菜单配置",
    note: "只调整**组内顺序**：分组顺序由系统定义（后端常量），这里移不动分组。" +
          "「菜单配置」自己不能隐藏 —— 隐藏了就再也进不来。" +
          "被隐藏的菜单仍会列在这里，取消隐藏即可恢复。" +
          "新上线的菜单默认排在所属分组**最末尾**（不插队）；" +
          "想把它挪到前面，用行首的「置顶」或「上移」，然后保存。",
  },

  /* ---------- 系统运维（2026-10-26）----------
     给运维工程师（网络 / Linux / DBA）用的**单机**面板：
     硬件资源 / 服务自检 / 数据库 / 进程 TOP。
     刻意不做：告警规则、历史曲线、日志检索、SNMP、容器监控 ——
     理由写在 docs/ops_module.md（一期是"看得见"，二期才"会告警"）。
     ⚠ 它不是业务看板：数据来自本机 psutil + 开放平台配置，
       与生产/仓储数据无关，所以挂在「系统管理」组而不是「数据概览」。 */
  /* 数据分析台（2026-10-28）：Jupyter 的入口 + 预置模板。
     ⚠ 它**不是 3D 预览器** —— 看模型去「模型资产」页（three.js 实时渲染）。
     这页是"想核对某个数字"时才去的分析沙盘：取数复核 / 试算 / 一次性出图。 */
  analytics: {
    title: "数据分析",
    note: "Jupyter 分析沙台：核对报表口径、试算成本与产能、做一次性分析图。" +
          "看 3D 模型请去「模型资产」。本页只做环境自检与模板管理，" +
          "不代管 Jupyter 进程（长驻进程由服务器侧的 nssm / systemd 托管）。",
  },

  ops: {
    title: "系统运维",
    note: "只读面板：本机 CPU/内存/磁盘/网络、本服务进程、数据库与外部依赖、" +
          "以及吃内存的进程 TOP。10 秒自动刷新一次（切走即停）。" +
          "外部依赖的地址取自「开放平台」配置，不在这里写死。",
  },

  /* ---------- 仓储设备台账（2026-10-21）----------
     示例设备清单包含（堆垛机 2 / 四向车 13 / 提升机 2 /
     RGV 4 / 输送线 62 / 行吊 8 / 液压平台 25 / AGV 2 / 货架 3 / 附件 48）。
     与「任务与设备」的分工：那页看"任务派给了谁"，这页看"我有哪些设备"。

     ⚠ library 与 equipment_type 的筛选参数名与 wcs/views.py 的 get_queryset
       一一对应（tp/lib/st/kw），改名要两边一起改。 */
  storage_equipments: {
    title: "仓储设备",
    endpoint: B + "/wcs/equipments/",
    /* 口径（2026-11-12 收敛）：这一页只回答"哪些设备我接得进来、控得住"。
       台账里 170 行有货架、行吊、液压升降平台、显示屏、触摸屏、称重模块 ——
       它们没有通讯口，WCS 不会给它们下任务，IoT 也采不到数。
       把这些资产卡片留在列表里，用户看到的"设备"有一半是不联网的。
       所以默认只取 control_access=wcs/iot 的 86 台；要看全部资产，
       走 /api/v1/wcs/equipments/?access=all 或后台「WCS 设备」。 */
    note: "这里只显示需要接入控制系统的设备；其余资产可在设备台账查看。" +
          "未标注作业环节的设备归为「通用/未标注」，接入数为 0 表示尚未采集。",
    cols: [
      { prop: "code", label: "设备编号", tight: true },
      { prop: "name", label: "名称" },
      { prop: "equipment_type_display", label: "类型", type: "badge", tight: true },
      { prop: "stage_display", label: "环节", type: "badge", tight: true },
      { prop: "control_access_display", label: "接入方式", type: "badge", tight: true },
      { prop: "iot_device_count", label: "南向接入", tight: true },
      { prop: "library_display", label: "库区", tight: true },
      { prop: "location_desc", label: "安装位置" },
      { prop: "model_no", label: "型号", tight: true },
      { prop: "spec_summary", label: "规格" },
      { prop: "status_display", label: "状态", type: "badge", tight: true },
      { prop: "last_seen_at", label: "最后心跳", type: "datetime", tight: true },
    ],
    filters: [
      /* 环节放第一位：现场是按"我这一段"找设备的（入库口的人只关心入库段+
         通用段），而不是先想"我要找输送机还是提升机"。 */
      { key: "stage", label: "环节", options: [
        { value: "inbound", label: "入库" },
        { value: "storage", label: "库内存储/调度" },
        { value: "outbound", label: "出库" },
        { value: "shared", label: "通用/未标注" }] },
      { key: "library", label: "库区", options: [
        { value: "stacker", label: "堆垛机库" },
        { value: "multi", label: "料箱多穿库" },
        { value: "workshop", label: "车间/库前接驳" }] },
      /* 类型选项只留能接入的 7 种。原来把「货架系统 / 其他附件 / KBK 行吊 /
         液压升降平台」也列在筛选里，选了必然 0 行 —— 选项本身就是口径的一部分，
         留着一个永远空的下拉，比不给更难解释。 */
      { key: "equipment_type", label: "类型", options: [
        { value: "stacker", label: "巷道堆垛机" }, { value: "shuttle", label: "四向穿梭车" },
        { value: "lift", label: "提升机" }, { value: "rgv", label: "有轨穿梭车" },
        { value: "conveyor", label: "输送机" }, { value: "agv", label: "自动导引车" },
        { value: "depalletizer", label: "码垛/拆垛机器人" },
        { value: "inspection", label: "检测与识别设备" }] },
      { key: "status", label: "状态", options: [
        { value: "online", label: "在线" }, { value: "offline", label: "离线" },
        { value: "fault", label: "故障" }, { value: "estop", label: "急停" }] },
    ],
    rowActions: [
      /* 详情只读：规格参数是按类型不同的键值对，列表里放不下，
         需要弹窗完整展示（见 openEquipDetail）。 */
      { key: "equip_detail", label: "详情", readOnlyOk: true },
    ],
  },

  /* ---------- 盘点（第一版：全盘 + 明细 + 实盘录入 + 三个状态动作） ----------
     接口：GET/POST /wms/stock-counts/，GET /{id}/lines/，
           PATCH /wms/stock-count-lines/{line_id}/（**只**接受 counted_qty / remark），
           POST /{id}/start|finish|post/。
     counted_qty 是 **decimal 字符串**（"1200.000"）—— 比较前必须 Number()，
     项目里因为 "200.00" !== 200 误报过一次。 */
  stock_count: {
    title: "库存盘点",
    note: "全盘建单后自动带出账面明细；逐行填实盘数 → 提交审核 → 过账。" +
          "未填实盘数量显示「未盘」（不是 0）；有差异的行会高亮。" +
          "过账后不可修改，差异会以盘点单为准落库存。",
  },

  /* ---------- 出入库管理（入库/出库/移库合一） ----------
     一个接口 + 顶部按类型分段：/wms/orders/?type=all|inbound|outbound|transfer
     counts 由接口给（分页只有 20 行，**不能自己数 results**）。
     深链 #wms_orders?type=inbound（下划线，与 MENUS key 一致）。 */
  wms_orders: {
    title: "出入库管理",
    note: "入库 / 出库 / 移库三种单据合一。顶部按类型切换，计数来自接口（不是当前页的行数）。" +
          "「来源/去向」按类型显示：入库看去向仓、出库看来源仓、移库两端都看。",
  },

  /* ---------- 任务与设备（一页两栏） ----------
     /wms/task-pool/ 同时给 tasks 与 equipment：一页看完"谁在等、谁在跑、设备死没死"。
     两件不编数据的事：priority 是 null（表里没这个字段）→ 显示「—」；
     heartbeat（ok/timeout/never）与 status 是**两件事**，都要显示 ——
     真实例子 CONV-01 status=online 但 heartbeat=timeout。 */
  task_pool: {
    title: "任务与设备",
    note: "左侧任务池、右侧设备状态，两边可互相定位（任务显示设备号、设备显示当前任务号）。" +
          "心跳（ok/timeout/never）与设备状态是两件事：状态在线但心跳超时，说明设备还" +
          "亮着灯但已经不报数了。",
  },

  /* ---------- 数据字典（类型） ---------- */
  dicts: {
    title: "数据字典", endpoint: B + "/common/dict-types/", searchDebounce: 300,
    note: "字典 = 字典类型 + 字典项，改一次全站下拉框与单据枚举同步生效。" +
          "系统内置类型不能删除（业务代码按 code 取数，删掉后下拉框直接空白且无法恢复），" +
          "只能改名称、加/改项。",
    cols: [
      { prop: "code", label: "字典编码" },
      { prop: "name", label: "名称" },
      { prop: "item_count", label: "项数", align: "r" },
      /* 这一列的语义不是"启用/停用"，用 labels 覆盖默认文案（见 cellText） */
      { prop: "is_system", label: "系统内置", type: "bool",
        labels: ["是", "否"] },
    ],
    filters: [],
    rowActions: [
      /* 字典项是主从结构。不单开一个菜单（菜单已经有四项了，再加一项会让人
         以为"字典项"是独立概念），而是从类型行进明细页。
         这个动作只切页面、不写库，所以标 readOnlyOk：只读角色也该能看明细。 */
      { key: "items", label: "字典项", readOnlyOk: true },
      { key: "del", label: "删除", last: true,
        disabled: (r) => !!r.is_system,
        disabledTip: "系统内置字典不能删除（只能改名称与项）" },
    ],
    form: [
      { key: "code", label: "字典编码", required: true, createOnly: true,
        ph: "全站唯一，如 workshop；业务代码按它取数，建后不可改" },
      { key: "name", label: "名称", required: true },
      { key: "remark", label: "备注" },
    ],
  },

  /* ---------- 字典项（隐藏子页，不挂菜单） ----------
     从「数据字典」行的「字典项」进来，父字典由 filters.dict_type 锁定。
     writeAs：它没有自己的菜单项，而 canWrite 是按"当前 view 对应的菜单"判的 ——
     找不到菜单就会恒判只读（新增按钮消失、行内编辑也不给）。写 writeAs 表示
     "权限继承父页"，不是绕过权限。 */
  "dict-items": {
    title: "字典项", endpoint: B + "/common/dict-items/",
    writeAs: "dicts",
    note: (app) => (app._dtName
      ? "当前字典：" + app._dtName
      : "未指定字典（从「数据字典」行的「字典项」进入可锁定父字典）") +
      "。value 留空 = 直接用 code（后端 real_value 兜底）；" +
      "code 一旦被单据引用就不要改。",
    cols: [
      { prop: "dict_type_code", label: "字典" },
      { prop: "code", label: "项编码" },
      { prop: "label", label: "显示名" },
      /* 标了"空=用编码"：内置字典的值大多留空（后端 real_value 兜底成 code），
         列表里那一列会全是"—"。不写清楚，用户会以为数据没存上。 */
      { prop: "value", label: "值（空=用编码）" },
      { prop: "sort_no", label: "排序", align: "r" },
      { prop: "is_active", label: "启用", type: "bool" },
      { prop: "remark", label: "备注" },
    ],
    filters: [],
    rowActions: [{ key: "del", label: "删除", last: true }],
    /* 表单里**故意没有 dict_type**：父字典由页面上下文决定，用户没有改错的入口。
       提交时用 formDefaults 注入（新建取 filters，编辑取记录本身的父级）。 */
    formDefaults: (app) => {
      const row = app.dlg && app.dlg.row;
      const dt = (row && row.dict_type) || Number(app.filters.dict_type) || 0;
      return dt ? { dict_type: Number(dt) } : {};
    },
    form: [
      { key: "code", label: "项编码", required: true, createOnly: true,
        ph: "同一字典内唯一，如 flexo" },
      { key: "label", label: "显示名", required: true, ph: "下拉框里显示的文字" },
      { key: "value", label: "值（留空=用编码）" },
      { key: "sort_no", label: "排序号", type: "number", min: 0,
        ph: "小的排前面" },
      { key: "is_active", label: "启用", type: "select", options: [
        { value: "true", label: "启用" },
        { value: "false", label: "停用" }] },
      { key: "remark", label: "备注" },
    ],
  },

  /* =====================================================================
     基础数据：产品分类 / 计量单位（**可维护**，字典表驱动）
     ---------------------------------------------------------------------
     2026-10-19 起这两个不再是 mdm/enums.py 的 TextChoices，而是**数据字典**
     （后端 977993f）：读接口仍是 /mdm/enums?kind=...（URL 与形状不变，走 listFrom），
     写接口是 /common/dict-items/ 的 POST/PATCH/DELETE，type 由
     /common/dict-types/ 里 code=product_category / uom 那条的 id 决定。
     ⚠ 这一段注释以前写的是"只读、改代码才会变"——那句话已经过期，
     留着会让运营以为改不了（页面上的 note 同理）。
     ===================================================================== */
  categories: {
    /* ⚠ 列表数据源是 /common/dict-items/，不是 /mdm/enums?kind=。
       注意：注释里别写连续星号加斜杠（那样会提前闭合注释，我刚刚就踩了）。       原因有两条，都是实测出来的：
       1) enums 只返回 {code,label,value} —— **没有 id**。之前 `id: x.code` 是把 code
          当主键用，于是删除打到 /dict-items/vest/ → 404（删除功能 100% 不可用）。
       2) enums 在后端带 is_active=True 过滤 —— **停用项会从列表里彻底消失**，
          用户再也改不回来（和"隐藏菜单恢复不了"同一类问题）。
       dict-items 两者都有：真 id + 全部（含停用）+ is_active。
       dict_type 由 loadList 用 cfg.dictTypeCode 现查后拼进 query。 */
    title: "产品分类", endpoint: B + "/common/dict-items/", searchDebounce: 300,
    searchPlaceholder: "搜索分类编码或名称",
    listFrom: (d) => {
      const rows = (d && d.results) || [];
      return {
        items: rows.map((x) => Object.assign({}, x)),   /* id 是真 id，直接用 */
        total: (d && d.count) || rows.length,
        note: d && d.note,
      };
    },
    /* 写能力（字典项）：读仍走 /mdm/enums?kind=categories（形状不变），
       写走 /common/dict-items/。dictTypeCode 用来在 /common/dict-types/ 里
       按 code 找 id —— **不写死 id**（换库就变）。 */
    dictTypeCode: "product_category",
    form: DICT_ITEM_FIELDS,
    rowActions: [
      { key: "edit", label: "编辑" },
      { key: "del", label: "删除", last: true },
    ],
    note: "可新增或修改分类名称。分类编码创建后不可修改；已被产品使用的分类不能删除。",
    cols: [
      { prop: "code", label: "编码" },
      { prop: "label", label: "名称" },
      /* 状态列：**停用项必须看得出来**（历史数据还引用着它，
         不能让它看起来像"消失了"）。is_active 来自 /common/dict-items/，
         由 afterListLoad() 里的 enrichDictActive() 补进来 ——
         读列表用的 /mdm/enums 不返回 is_active（实测只有 code/label/value）。 */
      { prop: "is_active", label: "状态", type: "bool", labels: ["启用", "停用"] },
    ],
    filters: [],
  },

  units: {
    title: "计量单位", endpoint: B + "/common/dict-items/", searchDebounce: 300,
    searchPlaceholder: "搜索单位编码或名称",
    listFrom: (d) => {
      const rows = (d && d.results) || [];
      return {
        items: rows.map((x) => Object.assign({}, x)),
        total: (d && d.count) || rows.length,
        note: d && d.note,
      };
    },
    dictTypeCode: "uom",
    form: DICT_ITEM_FIELDS,
    rowActions: [
      { key: "edit", label: "编辑" },
      { key: "del", label: "删除", last: true },
    ],
    note: "可新增或修改单位名称。单位编码创建后不可修改；已被业务数据使用的单位不能删除。",
    cols: [
      { prop: "code", label: "编码" },
      { prop: "label", label: "名称" },
      { prop: "is_active", label: "状态", type: "bool", labels: ["启用", "停用"] },
    ],
    filters: [],
  },

  /* ---------- 物料搬运（mds 调度单） ----------
     这一页是"看 + 推一把"：调度单由业务动作（领料/完工入库/发货/退料）
     发起后**自动拆单**生成，后端是 ReadOnlyModelViewSet —— 整表只读，
     写入只走 service（见 mds/serializers.py 的 WRITTEN 白名单是空集）。
     所以本页不配 form（也就不会有「新增」），也不给删除。

     唯一的写动作是「提交」：把单据推给仓库系统去执行。
     提交入口使用后端的 can_submit；已提交外部仓的单据等待回执。
     failed / done / cancelled 都是**终态**：后端把它们判成"已结束"。
     所以 failed 不能像"可重试"那样给个可点按钮 —— 那是一个必 400 的死按钮；
     要重试只能重新发起申请（后端设计如此：不自动补单，避免把对方系统打紧）。 */
  mds: {
    title: "物料搬运", endpoint: B + "/mds/dispatches/",
    note: "调度单由业务单据（领料 / 完工入库 / 销售发货 / 生产退料）发起后" +
          "按「线边优先」自动拆单生成，一单只对一个仓，用申请单号串起来；" +
          "本页不新建、不删除。提交失败的单不能重提，需要重新发起申请。",
    /* 没有 form 时「新增」按钮本来就不渲染（模板按 cfg.form 判断）。
       这里再写一份 noCreate 是给"以后有人给它加表单"的人看的：
       加了表单也请保留这句拦截，否则会绕过后端的拆单与库存校验。 */
    noCreate: "调度单不能在列表里新建：它由领料/入库/发货/退料动作自动拆单生成，" +
              "手工补单会绕过线边优先规则与库存校验。",
    cols: [
      { prop: "dispatch_no", label: "调度单号" },
      { prop: "request_no", label: "申请单号" },
      { prop: "biz_type_display", label: "业务类型" },
      { prop: "warehouse_name", label: "仓库" },
      { prop: "material_code", label: "物料编码" },
      { prop: "qty", label: "数量", align: "r" },
      { prop: "executed_qty", label: "已执行", align: "r" },
      { prop: "status_display", label: "状态", type: "badge" },
      { prop: "source_no", label: "来源单号" },
    ],
    filters: [
      { key: "biz_type", label: "业务类型", options: [
        { value: "issue", label: "领料" },
        { value: "receipt", label: "完工入库" },
        { value: "delivery", label: "销售发货" },
        { value: "return", label: "生产退料" }] },
      { key: "status", label: "状态", options: [
        { value: "pending", label: "待提交" },
        { value: "submitted", label: "已提交 WMS" },
        { value: "executing", label: "执行中" },
        { value: "done", label: "已完成" },
        { value: "failed", label: "失败" },
        { value: "cancelled", label: "已取消" }] },
    ],
    rowActions: [
      /* 查看：调度单的字段太多（申请号/业务类型/仓库/物料/数量/执行/来源单号…），
         列表列不下。retrieve 一单、只读浮层看全，比"再加五列、全表横向滚动"好。
         readOnlyOk：只读角色看调度单是正常需求（仓库要对着单子备料）。 */
      { key: "mdsView", label: "查看", readOnlyOk: true },
      /* 后端允许提交时才显示。终态（完成/失败/取消）连按钮都不出现 ——
         死按钮比没有按钮更让人困惑（用户会反复点，然后以为是系统坏了）。 */
      { key: "submit", label: "提交",
        show: (r) => r.can_submit === true },
    ],
  },

  /* =====================================================================
     孪生配置（一级菜单，2026-10-22 新增）—— 3 个**只读**核对页
     ---------------------------------------------------------------------
     为什么是"核对页"而不是"操作台"：
       这个菜单要回答的是"孪生体配齐了没有"，不是"今天生产得怎么样"。
       使用者是实施 / 工艺 / 设备工程师，动作是**看**：哪个节点还没挂模型、
       模型有多少面（会不会拖垮大屏）、语义字典允许绑什么。
       所以三页统一：无 form（也就不渲染「新增」）、无 rowActions（无编辑/删除）、
       只有搜索 + 筛选 + 翻页 + 人话错误态。写入口等 P1 再做 —— 只读先上线，
       能把"加了菜单没加页面"和"没数据不知道找谁"这两件事一次解决。

     三个 id 与后端 dashboard/roles.py::MENUS 一一对应，**改名要两边一起改**：
       twin_assets   模型资产   资产列表（模型文件 + 版本 + 面数）
       twin_nodes    孪生节点   节点列表（节点 + 是否已绑模型）
       twin_semantic 语义类型   9 行字典（节点能绑什么）

     为什么写 navGroup（这里要特别说明，不然容易被当成"绕过后端"）：
       侧边栏**真正的事实来源是后端 MENUS**（超管用 ALL_MENUS，加进去就显示）。
       navGroup 是既有的兜底机制（见 injectNavPages）：PAGES 声明了 navGroup、
       而后端导航还没下发的页，会被补进同一份 navGroups ——
       作用是在后端改动落地之前，这三页就能被点开验收，不会出现
       "页面做完了但侧边栏看不见，只能手改 hash"的中间态。
       后端 MENUS 一旦带上这三个 id，注入分支自动跳过（按 id 去重），
       分组名以后端下发的为准。smoke 里那条"菜单↔页面"守卫守着两边不漂移。
     ===================================================================== */
  twin_assets: {
    hideCreate: true,
    title: "场景画布",
    toolbar: [],
    /* 侧边栏图标用项目里**已经出现过**的符号（inventory_2 / lan / dictionary）：
       本地图标字体是子集，没打包进去的符号会显示成空白，等于少画一个图标。 */
    icon: "inventory_2",
    endpoint: B + "/twin/assets/",
    /* 2026-10-22 用户要求：新建就在**当前页**做，不要跳后台。
       所以这一页改成带表单的正常 CRUD（编码建后不可改：它是资产与版本、
       节点绑定、发布快照三处引用的键）。上传、预览和节点绑定在当前页管理。 */
    form: [
      { key: "code", label: "资产编码", required: true, createOnly: true,
        ph: "例如 EQ-BAG-01，建后不可改" },
      { key: "name", label: "资产名称", required: true },
      { key: "asset_type", label: "资产类型", type: "select", options: [
        { value: "equipment", label: "设备" },
        { value: "building", label: "建筑体块" },
        { value: "line", label: "产线" },
        { value: "floor", label: "楼层" }, { value: "zone", label: "区域" }, { value: "slots_container", label: "立库货架" }] },
      { key: "source_format", label: "源格式", type: "select", options: [
        { value: "glb", label: "glb" }, { value: "step", label: "STEP" }, { value: "stl", label: "STL" }, { value: "obj", label: "OBJ" }, { value: "iges", label: "IGES" }, { value: "ply", label: "PLY" }] },
      { key: "is_active", label: "启用", type: "select", options: [
        { value: "true", label: "启用" }, { value: "false", label: "停用" }] },
      { key: "remark", label: "备注", span: "all" },
    ],
    rowActions: [{ key: "twinModel", label: "模型管理", readOnlyOk: true }, { key: "edit", label: "编辑" },
      /* 删除按钮必须**点名删的是什么**（缺陷 5，2026-10-29 走查）。
         实测：这一页有 51 行、50 个「删除」按钮，title 与无障碍名全是同一个"删除"，
         而它们删的是三件完全不同的东西 —— CANVAS-… 删画布、TEMPLATE-… 删模板、
         LIB-KENNEY-… 删组件库模型。读屏用户按 Tab 过去只听到"删除 删除 删除"，
         鼠标用户要点了确认框才知道自己在删什么。
         label/ariaLabel 做成函数：文字随行变化，且**同一个函数同时供可见文案、
         title 与 aria-label**（三处一致，不会出现"看的和读的不是一件事"）。 */
      { key: "del", label: (r) => "删除" + twinAssetKindOf(r).label,
        ariaLabel: (r) => "删除" + twinAssetKindOf(r).label + " " + (r.name || r.code || ""),
        last: true }],
    emptyText: "暂无已导入模型。请在模型管理中转换并预览，再点击「导入模型」。",
    navGroup: "孪生配置",
    /* 每页 50 条：孪生资产是**配置数据**，量级在几十到几百，
       一次看全比翻 4 页强；而且这类页面常被拿来"从上往下扫一遍找没挂模型的"。
       （全站默认 20 是因为工单/流水是业务数据，量大且只看当前批次 —— 两种场景不同。）
       注意：page_size 是本接口契约里明确支持的参数，才会传；
       别的列表页后端只认 page，所以这个字段只在本页生效（见 loadList）。 */
    pageSize: 50,
    searchDebounce: 300,
    /* 口径说明放在页面上（而不是只写在注释里）：三角形数是**面数**，
       不是文件大小。工程师看到 30 万面会立刻知道"这台机器的模型要减面"，
       看到 MB 数则还得自己换算。 */
    note: "点击「模型管理」可在本页导入模型、轻量化、预览及配置属性与行为。" +
          "模型转换后须审核发布，并明确绑定到设备节点；上传新版本不会自动替换已有绑定。",
    cols: [
      /* 类型徽标放**第一列**（缺陷 5，2026-10-29）：这一页混装画布 / 模板 /
         模型库 / 导入模型四种东西，不标类型就只能靠编码前缀自己认。
         走文字徽标（不只靠颜色）—— 色盲用户与打印件都要能读出来。 */
      { prop: "kind_label", label: "类型", type: "badge", tight: true },
      { prop: "code", label: "编码" },
      { prop: "name", label: "名称" },
      /* 数量列右对齐：只有右对齐同位数才排得齐，扫一眼就能看出量级差 */
      { prop: "version_count", label: "版本数", align: "r", tight: true },
      { prop: "latest_version", label: "最新版本", tight: true },
      { prop: "triangle_count", label: "三角形数", align: "r" },
      /* 状态走 badge：颜色语义由 badgeCls 统一（成功绿 / 进行中黄 / 异常红），
         不在页面里自造色阶 */
      { prop: "status_display", label: "状态", type: "badge", tight: true },
      { prop: "updated_at", label: "更新时间", type: "datetime" },
    ],
    /* 只给搜索框：assets 接口支持 status 过滤，但资产状态枚举还没定稿，
       先摆一个"选项和后端不一致 -> 选完变空表"的下拉，比没有下拉更糟。 */
    filters: [],
    /* 字段名宽进（见 pickField 的注释）：契约只给了列的中文含义，字段名未定稿。 */
    listFrom: (d) => {
      const rows = (d && d.items) || [];
      return {
        items: rows.map((r) => Object.assign({}, r, {
          kind_label: twinAssetKindOf(r).label,
          code: pickField(r, ["code", "asset_code"]),
          name: pickField(r, ["name", "asset_name"]),
          version_count: pickField(r, ["version_count", "versions_count"]) !== undefined
            ? pickField(r, ["version_count", "versions_count"])
            : (Array.isArray(r.versions) ? r.versions.length : undefined),
          latest_version: pickField(r, ["latest_version", "latest_version_no",
                                        "latest_version_label"]),
          triangle_count: pickField(r, ["triangle_count", "triangles", "triangle_total"]),
          status_display: pickField(r, ["status_label", "status_display", "status"]),
          updated_at: pickField(r, ["updated_at", "modified_at", "updated"]),
        })),
        total: (d && typeof d.total === "number") ? d.total : rows.length,
      };
    },
  },

  /* =====================================================================
     孪生配置 · 孪生节点（twin_nodes）
     ---------------------------------------------------------------------
     这一页是整组里**最有用**的一页：它回答"还有多少节点是空壳"。
     三维场景里一个没有模型的节点只是一块占位方块 —— 现场看到的"孪生不准"，
     九成是这类节点。所以：
       · 顶部口径条（note）直接报 三个数：节点总数 / 有模型 / 缺模型，
         数字来自接口顶层字段，不看当前页行数（分页只有 50 行，数不出来）；
       · 「缺模型」做成一个下拉（全部 / 仅缺模型），点一下就是待办清单；
       · 「是否有模型」「可绑」两列用 bool 类型 + 自定义文案 ——
         "无"和"不可绑"是两种完全不同的状态，不能都显示成空白。

     筛选三个：类型 / 区域 / 缺模型。
       区域取车间 code（复用 common/enums.py::Workshop，理由见常量注释）。
     ===================================================================== */
  twin_nodes: {
    title: "孪生节点", icon: "account_tree", endpoint: B + "/twin/model-nodes/",
    navGroup: "孪生配置", pageSize: 50, searchDebounce: 300,
    note: "仅展示已导入模型的组件；每个资产显示最新已导入版本。选中模型后，在模型资产页配置组件数据。",
    readOnlyPage: "组件由模型文件解析生成，请在模型资产中维护绑定。",
    cols: [
      { prop: "asset_name", label: "模型资产" },
      { prop: "version_no", label: "版本", tight: true },
      { prop: "name", label: "组件名称" },
      { prop: "parent_name", label: "父组件" },
      { prop: "path", label: "模型层级路径" },
      { prop: "iot_device_code", label: "IoT设备" },
      { prop: "mapping_count", label: "数据映射", type: "num", tight: true },
    ],
    filters: [],
    rowActions: [{key:"twinModel",label:"配置模型",readOnlyOk:true}],
    listFrom: d => ({items:d.items||[],total:d.total||0}),
    emptyText: "暂无模型组件，请先在模型资产中导入模型。",
  },

  twin_semantic: {
    title: "语义类型",
    icon: "dictionary",
    endpoint: B + "/twin/semantic-types/",
    navGroup: "孪生配置",
    pageSize: 50,
    searchDebounce: 300,
    note: "本页定义节点可绑定的对象类型；修改会影响全部场景，因此仅提供查看。",
    cols: [
      { prop: "code", label: "编码", tight: true },
      { prop: "name", label: "名称" },
      { prop: "default_bindable", label: "默认可绑", type: "bool",
        labels: ["可绑", "不可绑"], tight: true },
      { prop: "description", label: "说明" },
    ],
    /* 无服务端筛选：这个接口只返回整张字典（9 行）。 */
    filters: [],
    listFrom: (d) => {
      const rows = (d && d.items) || [];
      return {
        items: rows.map((r) => Object.assign({}, r, {
          code: pickField(r, ["code"]),
          name: pickField(r, ["name", "label"]),
          /* ⚠ 后端字段叫 is_bindable_default。原来只找 default_bindable/bindable，
             两个都对不上 → 这一列恒显示"—"，而它恰恰是字典页唯一可操作的信息。 */
          default_bindable: normalizeBool(
            pickField(r, ["is_bindable_default", "default_bindable", "bindable"]), r),
          description: pickField(r, ["description", "desc", "remark"]),
        })),
        total: rows.length,
      };
    },
    /* 前端过滤。命中字段：编码 / 名称 / 说明 —— 用户搜"设备"时，
       说明里写着"设备"的那几行也该出来（字典的价值就在说明里）。 */
    clientFilter: (rows, kw) => {
      const k = String(kw || "").trim().toLowerCase();
      if (!k) return rows;
      return (rows || []).filter((r) => (String(r.code || "") + " " +
        String(r.name || "") + " " + String(r.description || ""))
        .toLowerCase().indexOf(k) >= 0);
    },
  },
  /* ---------- 孪生配置：场景 / 发布 / 轻量化任务（2026-10-22）----------
     这三页在菜单里挂了很久却没有接口 —— 点进去一片空白。
     现在补齐只读列表；写入口各归各处（场景在后台建，发布是动作，任务由上传产生）。 */
  twin_scenes: {
    title: "场景管理",
    icon: "schema",
    endpoint: B + "/twin/scenes/",
    navGroup: null,
    pageSize: 50,
    searchDebounce: 300,
    note: "场景是发布快照的容器：一个场景对应一套要上屏的东西。" +
          "「精度级」是成本闸门（决定面数预算与最小观看距离），不是画质档位 ——" +
          "定了 L4 就得按 L4 的预算交模型。节点数=0 表示还没往里放东西。",
    cols: [
      { prop: "code", label: "场景编码", tight: true },
      { prop: "name", label: "名称" },
      { prop: "precision_display", label: "精度级", tight: true },
      { prop: "building", label: "楼栋" },
      { prop: "floor", label: "楼层" },
      { prop: "node_count", label: "节点数", type: "num", tight: true },
      { prop: "latest_release", label: "最新发布", tight: true },
      { prop: "is_active", label: "启用", type: "bool", labels: ["启用", "停用"], tight: true },
    ],
    filters: [],
    /* 2026-10-22 用户要求：新建就在当前页做。场景只有 5 个字段，弹窗足够。 */
    form: [
      { key: "code", label: "场景编码", required: true, createOnly: true,
        ph: "例如 SCN-BAG-L2" },
      { key: "name", label: "场景名称", required: true },
      { key: "precision_level", label: "精度级", type: "select", options: [
        { value: "L1", label: "L1 城市级（3000m）" },
        { value: "L2", label: "L2 区域级" },
        { value: "L3", label: "L3 场景级（200m）" },
        { value: "L4", label: "L4 构件级（10m）" },
        { value: "L5", label: "L5 零件级（3m）" }] },
      { key: "is_active", label: "启用", type: "select", options: [
        { value: "true", label: "启用" }, { value: "false", label: "停用" }] },
      { key: "remark", label: "备注", span: "all" },
    ],
    rowActions: [{ key: "edit", label: "编辑" }, { key: "del", label: "删除", last: true }],
    emptyText: "还没有场景。点右上角「新增」建一个 —— " +
               "精度级是成本闸门，定了 L4 就按 L4 的面数预算交模型。",
  },

  /* 「发布记录」已于 2026-11-01 从**菜单**下线（用户要求"新的孪生配置完善后，
     原来的孪生配置菜单要去掉"）。只摘这一项：它的能力已被新孪生配置页顶栏的
     「发布到大屏」区完整覆盖（看当前指向哪个版本 + 发布流水历史，
     TwinScreenPublish append-only，见 docs/twin_m5_publish.md §2.2）。
     页面定义**保留**（旧书签/转发链接还能打开），靠两个互不替代的开关做到
     "不进菜单、但深链可达"：
       · `navGroup: null` —— injectNavPages() 的判据是
         `if (!p || !p.navGroup || have.has(id)) return;`，只要这里还写着
         "孪生配置"，即使后端 MENUS 里删掉了，前端也会把它自动补回侧边栏
         （那样"删后端一行"等于白删）。置 null 才是真正不进菜单。
       · `noMenu: true` —— resolveWantedView() 用它放行"菜单里没有、但页面还在"
         的 id；没有它，#twin_releases 会 fallback 到首页，用户以为系统坏了。
     两样缺一都不对：少 navGroup 会复活菜单，少 noMenu 会打死旧链接。
     ⚠ 反过来也别顺手删这一整块：删了页面会变成"深链也进不去"。 */
  twin_releases: {
    title: "发布记录",
    noMenu: true,
    icon: "fact_check",
    endpoint: B + "/twin/model-releases/",
    navGroup: null,
    pageSize: 50,
    searchDebounce: 300,
    note: "记录模型资产中实际审核发布的版本；与模型资产的版本记录共用同一数据来源。",
    cols: [
      { prop: "release_no", label: "发布单号", tight: true },
      { prop: "asset_name", label: "模型资产" },
      { prop: "version_no", label: "版本", tight: true },
      { prop: "status_display", label: "状态", tight: true },
      { prop: "node_count", label: "节点数", type: "num", tight: true },
      { prop: "triangle_total", label: "面数", type: "num", tight: true },
      { prop: "published_at", label: "发布时间" },
      { prop: "published_by", label: "发布人", tight: true },
    ],
    filters: [],
    readOnlyPage: "发布记录自动产生，请在模型资产中查看和配置版本。",
    emptyText: "暂无模型发布记录，请在模型资产中预览并审核发布。",
  },

  twin_jobs: {
    title: "轻量化任务",
    icon: "sync_alt",
    endpoint: B + "/twin/jobs/",
    navGroup: null,
    pageSize: 50,
    searchDebounce: 300,
    note: "这页的主要用途是**发现卡死**：状态「执行中」且开始时间明显偏早的那条，" +
          "会把同一版本永久锁住（不能再提交、也不会自己转失败）。" +
          "「发起方式」这一列是『客户自助 ≤5 分钟』的验收证据来源 —— " +
          "要看的是**各档占比与耗时分布**，不是某一单；人工那一档占比高，" +
          "说明还在靠人跑命令。",
    cols: [
      { prop: "id", label: "ID", type: "num", tight: true },
      { prop: "asset_code", label: "资产", tight: true },
      { prop: "version_no", label: "版本", tight: true },
      { prop: "mode_display", label: "模式", tight: true },
      { prop: "status_display", label: "状态", tight: true },
      { prop: "triggered_by_display", label: "发起方式", tight: true },
      { prop: "attempt_count", label: "第几次", type: "num", tight: true },
      { prop: "queued_at", label: "入队时间" },
      { prop: "finished_at", label: "结束时间" },
      { prop: "error", label: "失败原因" },
    ],
    filters: [],
    readOnlyPage: "只读：任务由上传模型时产生，后台能改就等于伪造执行证据",
    emptyText: "还没有轻量化任务。任务由上传模型时自动产生（P0-b）；这一页只读，不能在后台造一条。",
  },

};

/* =====================================================================
   根组件
   ===================================================================== */
/* ================= 生产仿真：近 30 天动态图 =================
   两条曲线回答的是同一个问题：「现在到底在动吗」。
   · 左：每天报工量（柱）+ 平均单件工时（线）—— 量在涨而工时在跌 = 效率在改善；
   · 右：各车间累计加工工时 —— 谁吃掉了最多时间，一眼看出瓶颈在哪个车间。

   为什么把实例放在模块级数组而不是 Alpine 数据里：
   和首页图表同一个理由 —— echarts.init 返回的对象内部字段多且有循环引用，
   挂到响应式数据上会被 Alpine 递归代理，轻则卡顿重则爆栈。 */
let SIM_CHARTS = [];

/* 渲染 + 重试。
   为什么不能只 `$nextTick` 一次：Alpine 的 `x-if="simReady.data"` 要等数据赋值后
   再渲染一拍，`$nextTick` 有时会在容器还没进 DOM 时执行 —— 那时
   `getElementById` 拿到 null，函数静默返回，**之后没有任何重试**，
   于是图表区永久空白（用户截图里那块空白就是它）。
   这里最多试 12 次 × 200ms ≈ 2.4s，覆盖"库/容器/页签"三种晚到。 */
function simRenderWithRetry(series, tries) {
  let left = tries || 12;
  (function tick() {
    const el = document.getElementById("simTrend") || document.getElementById("simWs");
    const ready = el && el.clientWidth > 0 && el.clientHeight > 0;
    if (ready) { simRenderCharts(series); return; }
    if (--left <= 0) return;         // 真的没容器（例如数据为空）→ 放弃，模板里有文字兜底
    setTimeout(tick, 200);
  })();
}

function simDisposeCharts() {
  SIM_CHARTS.forEach(function (c) { try { c.dispose(); } catch (e) { /* 已销毁 */ } });
  SIM_CHARTS = [];
}

function simCss(name, fallback) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

function simRenderCharts(series) {
  simDisposeCharts();
  const lib = window.echarts;
  if (!lib || !series) return;          // 库没加载 / 没数据 → 不画，模板里有文字兜底

  const text = simCss("--text", "#0f172a");
  const text3 = simCss("--text-3", "#64748b");
  const line = simCss("--line", "#e2e8f0");
  const accent = simCss("--accent", "#2563eb");
  const ok = simCss("--ok", "#0f6b3a");

  const trendEl = document.getElementById("simTrend");
  const daily = series.daily || [];
  /* ⚠ 容器在**隐藏的页签**里时（x-show 会 display:none），clientWidth/Height 是 0。
     ECharts 在 0 尺寸画布上 init，之后**不会自己重新 measure** —— 结果是一块永远空白的区域，
     而且不报错。用户截图里的"图表整块空白"就是这么来的。
     所以：宽或高为 0 就直接跳过，由 setSimTab 在切回该页签后重新调用本函数补画。 */
  const sized = (el) => !!el && el.clientWidth > 0 && el.clientHeight > 0;
  if (sized(trendEl) && daily.length) {
    const c1 = lib.init(trendEl);
    const dates = daily.map(function (d) { return d.date.slice(5); });   // MM-DD
    const qty = daily.map(function (d) { return d.qty; });
    /* 计划线：没有计划的那些天给 null，让线断开。
       补 0 会让"没有计划"看起来像"计划是 0 且完成 0"，那是一条永远贴地的假线。 */
    const plan = daily.map(function (d) { return d.plan ? d.plan : null; });
    /* 平均单件工时 = 当日良品 ÷ 当日有效加工工时。没有工时的那天给 null，
       让折线断开 —— 连成一条直线会看不出"这天没记账"。 */
    const perUnit = daily.map(function (d) {
      return d.good > 0 ? Number((1 / d.good * 60).toFixed(4)) : null;
    });
    c1.setOption({
      grid: { left: 46, right: 46, top: 34, bottom: 30 },
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: text3, fontSize: 11 },
                data: ["报工量", "计划", "单件工时(分/件)"] },
      xAxis: { type: "category", data: dates,
               axisLabel: { color: text3, fontSize: 10 },
               axisLine: { lineStyle: { color: line } } },
      yAxis: [
        { type: "value", name: "件", nameTextStyle: { color: text3, fontSize: 10 },
          axisLabel: { color: text3, fontSize: 10 },
          splitLine: { lineStyle: { color: line } } },
        { type: "value", name: "分/件", nameTextStyle: { color: text3, fontSize: 10 },
          axisLabel: { color: text3, fontSize: 10 }, splitLine: { show: false } },
      ],
      series: [
        { name: "报工量", type: "bar", data: qty, barMaxWidth: 16,
          itemStyle: { color: accent, borderRadius: [3, 3, 0, 0] } },
        { name: "计划", type: "line", data: plan, connectNulls: false, smooth: false,
          symbol: "none", lineStyle: { type: "dashed", width: 1.5,
                                      color: simCss("--warn", "#8a4a08") },
          itemStyle: { color: simCss("--warn", "#8a4a08") } },
        { name: "单件工时(分/件)", type: "line", yAxisIndex: 1, data: perUnit,
          connectNulls: false, smooth: false, symbolSize: 4,
          itemStyle: { color: ok }, lineStyle: { color: ok, width: 2 } },
      ],
    });
    SIM_CHARTS.push(c1);
  }

  const wsEl = document.getElementById("simWs");
  const ws = (series.by_workshop || []).slice(0, 8);
  if (sized(wsEl) && ws.length) {
    const c2 = lib.init(wsEl);
    const names = ws.map(function (w) { return w.workshop; });
    const hours = ws.map(function (w) { return w.hours; });
    c2.setOption({
      /* right 从 26 提到 56：数值标签是 position:"right"，画在网格区**外侧**，
         26px 装不下 "305.5h" 这种 6 字符标签，会被画布右边缘裁掉（实测被裁成 "05.5h"）。 */
      grid: { left: 66, right: 56, top: 14, bottom: 24 },
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
      xAxis: { type: "value", name: "小时", nameTextStyle: { color: text3, fontSize: 10 },
               axisLabel: { color: text3, fontSize: 10 },
               splitLine: { lineStyle: { color: line } } },
      yAxis: { type: "category", data: names, inverse: true,
               axisLabel: { color: text3, fontSize: 11 },
               axisLine: { lineStyle: { color: line } } },
      series: [{ type: "bar", data: hours, barMaxWidth: 14,
                 itemStyle: { color: accent, borderRadius: [0, 3, 3, 0] },
                 label: { show: true, position: "right", color: text3, fontSize: 10,
                          formatter: "{c}h" } }],
    });
    SIM_CHARTS.push(c2);
  }
}

let workbenchChartVersion = 0;
let workbenchChartDisposers = [];
function disposeWorkbenchCharts() {
  workbenchChartVersion++;
  workbenchChartDisposers.forEach(dispose => dispose());
  workbenchChartDisposers = [];
}

/* =====================================================================
   合并"组件部件"到一处 —— 2026-11-20 为增量拆分准备
   ---------------------------------------------------------------------
   ## 为什么不能用 Object.assign 或 {...a, ...b}

   mesApp 对象里有 **62 个 getter**（`get selCount()` 这类，每次访问重算）。
   `Object.assign` 和对象展开都会**求值** getter，把它变成一个普通属性 ——
   语义从"每次访问重算"变成"合并时算一次"。

   这个错**不会报错**，只在界面上表现为"勾选行数不跟着变"、
   "选中状态一直是 0"，而且极难查到根因（因为代码看起来完全正确）。

   所以必须走 property descriptor：原样复制 getter/setter 本身。

   ## 怎么用

       function mesApp() {
         return mergeComponentParts(
           mesAppCore(),      // 老的巨型对象（逐步搬空）
           mesAppSched(),     // 搬出来的业务域
           mesAppBom(),
         );
       }

   同名属性：**后面的覆盖前面的**（与对象展开一致），便于逐个域搬出时
   在过渡期做临时覆盖。
   ===================================================================== */
function mergeComponentParts() {
  var out = {};
  for (var i = 0; i < arguments.length; i += 1) {
    var part = arguments[i];
    if (!part) continue;
    Object.defineProperties(out, Object.getOwnPropertyDescriptors(part));
  }
  return out;
}

function mesAppCore() {
  return {
    /* =================================================================
       方法导航（2026-11-20 加，**纯注释，不改任何逻辑**）
       -----------------------------------------------------------------
       本对象 13,426 行、863 个方法定义、589 个唯一方法名。

       为什么只加索引不拆文件：方法**没有连续成块**。例如 sched 的 41 个方法
       分散在 3874 / 3902 / 5769 / … / 14296 / 16342 —— 要按业务域拆，
       只能逐个剪切 863 次，每次都要精确找方法的结束 `},`；
       切错一个括号全站白屏，而且没有编译期报错，只在运行时炸。
       所以：先加索引（零风险）→ 新代码走独立文件合并 → 老代码按域逐步迁。

       业务域（有明确归属，共 162 个）：
         排产     sched     41   schedOpen / schedSave / schedConfirm …
         BOM      bom       27   bomOpen / bomSave / bomDraft / bomLine …
         工单     wo        21   woOpen / woRelease / woReport / woList …
         组织     org       14   orgOpen / orgTree / orgSave …
         追溯     trace     11   traceOpen / traceLoad / traceTimeline …
         仓储     wms       10   wmsOpen / wmsMove / wmsCount …
         工作台   workbench  9   workbenchLoad / workbenchFilter …
         机台     machine    9   machineOpen / machineSave / machineStatus …
         系统管理 admin      8   adminUsers / adminRoles / adminPerms …
         孪生     twin       6   twinNodes / twinAssets / twinConfig …
         仿真     sim        6   simReady / simStart / simTab …

       通用逻辑（跨所有页面，共 427 个，**本来就该在一处**）：
         表格   cell 17 / col 10（列宽）/ sort / filter / rowCls
         选择   sel 12（selCount / selAllOn / selIndet …）
         弹窗   open 19 + close 21 / modal 7 / toggle 9
         导航   nav 10 / go() / route
         其它   is 7（布尔 getter）/ on 7（事件）/ set 8 / fmt* / cls*

       ⚠ 找方法用搜索，别通读：搜 `sched` 前缀能列出排产的 41 个。
       ⚠ 新功能**不要往这个对象里加**：见文件头"新增代码放哪"。
       ================================================================= */
    me: { menus: [], roles: [], workshops: null, workshops_all: true },
    /* 生产仿真 · 数据就绪度（只读）。data 里刻意**没有**任何预测日期字段，
       后端也不返回；想让页面出"预计完工日"必须改后端契约 + 越过测试断言。 */
    simReady: { loading: false, err: "", data: null },
    /* 生产仿真的页签：一屏只留一个视角。
       持久化到 localStorage —— 用户切到"产能与负荷"再离开，回来还在那一页；
       否则每次进来都回到总览，等于每次都要重新点一遍。 */
    simTab: "overview",
    /* 菜单待办徽标（2026-11-18）：{menuId: 数量}。
       只放"有活要干"的计数，没有数就不显示 —— 空圆点比没有更让人在意。
       取数失败时保持原值不清零：0 会被读成"今天没活"，与"没取到"是两回事。 */
    navBadges: {},
    /* 负荷推演（what-if）。参数留在前端，结果只来自后端 ——
       前端不许自己算任何工时，否则会出现"页面算 3 天、接口算 5 天"。 */
    simWhatif: {
      loading: false, err: "", data: null,
      days: 14, rushRoute: "", rushQty: 0, extraShifts: 0,
      extraWorkshop: "", extraMachines: 0,
    },

    navGroups: [],
    /* 当前是不是夜间（响应式）。
       为什么放在根组件、而不是工具栏那个局部 x-data 里自己存一份：
       局部那份是**初始化时抄的副本**，之后系统主题变了（auto 模式下跟随系统）、
       或者代码里别处调了 setMode，副本就不更新 —— 图标和实际主题对不上。
       放在根上由 applyMode 统一写，图标就永远等于真值。
       初值按 --theme_boot 已经定好的 <html> 类读，保证首帧一致。 */
    modeDark: document.documentElement.classList.contains("dark"),
    /* 当前模式原值："light" / "dark" / "auto"。
       写给调色板里那个「跟随系统」按钮判断选中态用。
       为什么不复用 modeDark：auto 模式下 modeDark 只知道"现在是深还是浅"，
       不知道"是不是在跟随系统"，两者不能互相替代。 */
    modeName: (function () {
      try { return localStorage.getItem("mesMode") || "dark"; } catch (e) { return "dark"; }
    })(),
    /* 侧边栏是否收成图标列（localStorage 记住；首帧就按这个值渲染，不闪） */
    navRail: readNavRail(),
    mobileNavOpen: false,
    /* 菜单配置（服务端存 hidden / order；这个页面负责编辑它） */
    /* 出入库管理（入库/出库/移库合一） */
    wmsOrders: {
      loading: false, err: "", type: "all", counts: {}, rows: [],
      page: 1, pageSize: 20, total: 0, kw: "", status: "",
    },
    wmsOrderDetail: { open: false, loading: false, err: "", row: null, data: null },
    _wmsOrderDetailSeq: 0,
    _wmsOrderDetailReturnFocus: null,
    /* 自动排产（2026-10-19 骨架版）：只做输入体检，不接求解器。
       为什么单独一个状态而不是塞进列表状态：这一页**没有 endpoint**，
       它的数据来自 /mes/scheduling/readiness/ 这一个聚合接口，
       与通用列表的 rows/total/分页完全不是一回事。 */
    /* 排产预览弹窗（2026-10-19：单工单 / 多选 / 全选都走它，都先预览再确认）。
       不复用 dlg：dlg 是"表单字段"驱动（fields/values/validate），
       这里要展示的是一张**结果表**（工单×工序×机台的计划明细），
       塞进 fields 就得发明一种假字段类型，不如单独一个小弹窗干净。 */
    schedDlg: {
      open: false, loading: false, applying: false,
      err: "", result: null, woIds: [],
      /* 应用成功后后端返回的凭据（created / updated / claimed / blocked / detail）。
         为什么留在这个弹窗里而不是关窗 + 一个 toast（2026-10-26 用户反馈）：
           · 原来成功后 `open=false` 且 `result=null`，用户看到的是"弹窗没了"，
             唯一反馈是一个几秒后自己消失的 toast —— 而这一下**改的是现场计划**，
             应该有"写了什么"的凭据留在屏幕上让人核对；
           · 标题也要跟着变，否则关得快一点的人只记得"排产预览（尚未写入）"。
         null = 还没应用过；有值 = 已应用（页脚收起「应用」，标题换成完成态）。 */
      applied: null,
      /* 两种打开方式（2026-10-19 用户要求把 1 个按钮拆成 2 个）：
         · "apply"   —— 【自动排产】：预览 + 底部【取消】【应用】
         · "preview" —— 【排产预览】：只读看结果，底部只有【关闭】

         为什么共用一个弹窗、不复制第二份：
         两者展示的内容（摘要 + 工单×工序×机台明细表）**完全一样**，
         差别只在页脚有没有「应用」。复制一份等于把这张结果表实现两遍，
         以后改一处忘一处，"预览看到的"和"自动排产弹的"就会不一致 ——
         而这类不一致在界面上看不出来，只会让人对着两个不同的数字吵架。
         所以用 mode 区分，页脚按 mode 渲染。 */
      mode: "apply",
      /* 尺寸与位置（2026-10-19 用户要求"弹窗要支持手动调整大小和移动位置"）。
         w/h = 0 表示"按 CSS 自适应"；x/y = 0 表示"居中"。
         拖标题栏 = 移动，拖右下角手柄 = 缩放，双击手柄 = 复位。 */
      w: 0, h: 0, x: 0, y: 0,
    },

    scheduling: {
      loading: false, err: "", data: null,      /* overview: 策略/待排/历史 */
      readiness: null,                           /* 输入体检（五项） */
      running: false, runErr: "",                /* 求解中 */
      result: null,                              /* 本次预览结果 */
      policyId: "",                              /* 选中的策略 id */
      acting: false,                             /* 应用/放弃进行中 */
      /* 排产页「待排工单」表的选择状态（2026-10-19）。
         为什么不复用通用列表的 selIds：那张表是**自定义渲染**的
         （不在 isListView 分支里），selToggle/selCount 都依赖 this.rows，
         复用会让两个页面的选中互相串。所以这里是一套独立的轻量选择。 */
      sel: {},
      /* ---------- 视角（2026-10-21 新增甘特视角）----------
         list = 原有的列表视角（体检 + 待排清单 + 排产记录）
         gantt = 甘特视角（泳道=机台的时间轴视图）
         为什么做成"同一页的两个视角"而不是两个顶级菜单：排产就是一件事，
         两个菜单会让人以为是两套数据/两次排产，而且从列表切到甘特时
         选中的策略、待排清单全都得重新理解一遍。
         默认 list（用户已经熟悉的那一屏），切过去记在 localStorage 里。 */
      tab: readSchedTab(),
      /* 甘特视角的状态（与列表数据分开放：
         列表状态描述"输入是否齐备"，甘特状态描述"某一次排产的方案"，
         它们的加载时机、失败原因、空态含义都不同，混在一起会互相清空）。 */
      gantt: {
        runId: "",            /* 当前看的是哪条排产记录（空 = 没选） */
        loading: false, err: "", running: false,
        /* apiMissing：明细接口 GET /scheduling/runs/<pk>/ 还没就绪（404）。
           这不是"加载失败"，要给一句人话而不是一个红条 —— 见模板 sg-api-missing。 */
        apiMissing: false,
        /* notFoundMsg：明细接口返回 404 且**是 JSON**（记录不存在 / 无该车间权限）。
           与 apiMissing 区分开，见 schedGanttLoad 里的注释。 */
        notFoundMsg: "",
        detail: null,         /* {run, ops, machines, range, skipped, base_time} */
        model: null,          /* SchedGantt.computeLayout() 的结果（纯几何） */
        source: "",           /* "api" = 明细接口 / "run" = 排产接口直接回的结果 */
        /* zoom：默认 "fit"（适应宽度）。
           为什么默认不是 hour：小时档 1.6px/分，一张 7 小时的计划只有 672px 宽，
           而面板可用宽是 900+ —— 右边那 250px 空白就是用户报的"图只占 60%"。
           fit 只改"像素/分钟"这一个系数，轨道宽的算法一个字没动（见 sched_gantt.js
           里 ZOOMS 上方那段注释）。用户点了 hour/day/week 就是明确表达"我要多细"，
           这时不再 fit，右侧留白也认。 */
        zoom: "fit",          /* fit | hour | day | week */
        showLinks: true,      /* 依赖线开关（工序一多会糊成蜘蛛网，必须能关） */
        emptyKind: "",        /* "" | no-run | no-ops | api-missing | error */
        renderMs: 0,          /* 首帧耗时（compute + 首次绘制，实测值） */
        rendered: 0,          /* 本次画了多少根柱子（断言用，也是给用户看的量级） */
        availW: 0,            /* 量出来的轨道可用宽（clientWidth - 泳道头） */
        availH: 0,            /* 量出来的纵向可用高（窗口下沿 - 容器上边 - 底部留白） */
        fitPass: 0,           /* "量→重算"轮次，封顶 3，防抖动 */
        ro: null, roEl: null, /* ResizeObserver（窗口/侧栏变化时重算密度） */
        tip: { show: false, x: 0, y: 0, op: null },
      },
    },

    /* 质量管理页的「待检」清单（2026-10-19 新增）。
       两张清单分开存：工单级（质量主管看"这单还差几次检"）与
       派工单级（质检员在车间按机台找活）—— 合成一张会丢掉后者要的上下文。
       数据来自 GET /mes/quality/pending/，判据在后端（用 qc_progress 算缺口），
       前端**不重算**。 */
    qcPending: {
      loading: false, err: "",
      workorders: [], dispatches: [],
      counts: { workorders: 0, dispatches: 0 },
    },
    qcBatch: { open: false, search: "", choices: [], dispatch: "", rows: [], selected: "",
      batchNo: "", quantity: "", unit: "", kind: "inspect", parent: "", eventQty: "",
      goodQty: "", remark: "", requestKey: "", err: "", busy: false, total: 0, page: 1,
      sourceChoices: [], sourceLinks: [], source: "", sourceQuantity: "" },
    async qcBatchSearch() {
      const q = this.qcBatch;
      if (!q.search.trim()) { q.err = "请输入派工单号或工单号"; return; }
      q.err = ""; q.busy = true;
      try {
        const data = await API.get(B + "/mes/dispatches/?kw=" + encodeURIComponent(q.search.trim()));
        q.choices = pickList(data).items;
        if (!q.choices.length) q.err = "未找到可见的派工单";
      } catch (e) { q.err = this.failMsg(e) || "查询派工单失败"; }
      finally { q.busy = false; }
    },
    async qcBatchLoad(page = 1) {
      const q = this.qcBatch; q.rows = []; q.selected = ""; q.err = ""; q.parent = "";
      q.page = Number(page) || 1;
      if (!q.dispatch) return;
      q.busy = true;
      try {
        const data = await API.get(B + "/mes/quality-batches/?dispatch=" + encodeURIComponent(q.dispatch) + "&page=" + q.page);
        const result = pickList(data); q.rows = result.items; q.total = result.total;
        if (q.rows.length) { q.selected = String(q.rows[0].id); await this.qcBatchSources(); }
      } catch (e) { q.err = this.failMsg(e) || "加载批次失败"; }
      finally { q.busy = false; }
    },
    qcBatchSelected() { return this.qcBatch.rows.find(x => String(x.id) === String(this.qcBatch.selected)) || null; },
    async qcBatchSources() {
      const q = this.qcBatch, id = String(q.selected || "");
      q.sourceChoices = []; q.sourceLinks = []; q.source = ""; q.sourceQuantity = "";
      if (!id) return;
      try {
        const data = await API.get(B + "/mes/quality-batches/" + encodeURIComponent(id) + "/sources/");
        if (String(q.selected) !== id) return;
        q.sourceChoices = data.candidates || []; q.sourceLinks = (data.links || []).map(x => ({...x, reason: ""}));
      } catch (e) { if (String(q.selected) === id) q.err = this.failMsg(e) || "来源批次加载失败"; }
    },
    async qcBatchLinkSource() {
      const q = this.qcBatch, id = String(q.selected || "");
      if (!id || !q.source || !q.sourceQuantity) { q.err = "请选择来源批次并填写实际投入数量"; return; }
      q.busy = true; q.err = "";
      try {
        await API.post(B + "/mes/quality-batches/" + encodeURIComponent(id) + "/sources/",
          {source: Number(q.source), quantity: q.sourceQuantity});
        if (String(q.selected) === id) await this.qcBatchSources();
        this.toastMsg("来源批次已登记", "ok");
      } catch (e) { q.err = this.failMsg(e) || "来源登记失败"; }
      finally { q.busy = false; }
    },
    async qcBatchRevokeSource(link) {
      const q = this.qcBatch, id = String(q.selected || "");
      if (!link.reason || !link.reason.trim()) { q.err = "请填写撤销原因"; return; }
      q.busy = true; q.err = "";
      try {
        await API.post(B + "/mes/quality-batches/" + encodeURIComponent(id) + "/sources/" + link.id + "/revoke/", {reason: link.reason.trim()});
        if (String(q.selected) === id) await this.qcBatchSources();
        this.toastMsg("来源记录已撤销", "ok");
      } catch (e) { q.err = this.failMsg(e) || "撤销失败，请核对报工"; }
      finally { q.busy = false; }
    },
    async qcBatchCreate() {
      const q = this.qcBatch, dispatch = q.choices.find(x => String(x.id) === String(q.dispatch));
      if (!dispatch || !q.batchNo.trim() || !q.quantity || !q.unit.trim()) { q.err = "请选择派工并填写批次号、数量和单位"; return; }
      q.busy = true; q.err = "";
      try {
        const row = await API.post(B + "/mes/quality-batches/", {work_order: dispatch.work_order,
          dispatch: dispatch.id, batch_no: q.batchNo.trim(), quantity: q.quantity, unit: q.unit.trim()});
        await this.qcBatchLoad(); q.selected = String(row.id); await this.qcBatchSources(); q.batchNo = ""; q.quantity = "";
        this.toastMsg("批次已建立", "ok");
      } catch (e) { q.err = this.failMsg(e) || "创建批次失败"; }
      finally { q.busy = false; }
    },
    async qcBatchRecord() {
      const q = this.qcBatch, batch = this.qcBatchSelected();
      if (!batch || !q.eventQty || (q.kind !== "inspect" && !q.parent)) { q.err = "请选择批次、处理数量及不良品来源"; return; }
      if (["inspect", "reinspect"].includes(q.kind) && q.goodQty === "") { q.err = "请填写合格数量；全部不合格时填 0"; return; }
      q.busy = true; q.err = ""; if (!q.requestKey) q.requestKey = idemKey("qc-batch");
      try {
        const result = await API.post(B + "/mes/quality-batches/" + batch.id + "/events/", {
          kind: q.kind, quantity: q.eventQty, good_qty: ["scrap", "rework"].includes(q.kind) ? "0" : (q.goodQty || "0"),
          parent: q.kind === "inspect" ? null : Number(q.parent), remark: q.remark.trim(), request_key: q.requestKey});
        q.rows = q.rows.map(x => x.id === batch.id ? result.batch : x);
        q.eventQty = ""; q.goodQty = ""; q.remark = ""; q.parent = ""; q.requestKey = "";
        this.toastMsg("检验处置已记录", "ok");
      } catch (e) { q.err = this.failMsg(e) || "记录失败，请核对后重试"; }
      finally { q.busy = false; }
    },
    /* 质检设置（2026-10-31）：质检从哪一天开始要求、历史单怎么豁免。
       为什么这几件事要放在页面上而不是只留命令行：它是**业务口径**
       （"我们厂从 10-31 起开始执行质检"），改这个值的人不该需要开终端。
       状态与方法都在这里成对出现，避免"半套"（有弹窗没保存/有保存没预览）。 */
    qcSet: {
      open: false,
      loading: false, saving: false, busy: false, err: "",
      goLive: "",            /* 上线日 YYYY-MM-DD */
      exemptCount: 0,        /* 已打豁免标记的工单数 */
      history: null,         /* 预览结果 {total, already, would_change, sample[]} */
      applied: "",           /* 上次执行的结果文案（成功提示） */
    },
    async openQcSettings() {
      this.qcSet.open = true;
      this.qcSet.err = "";
      this.qcSet.applied = "";
      this.qcSet.history = null;
      await this.loadQcSettings();
    },
    /* 预览结论一句话：把后端的四个数翻译成"会发生什么"。
       为什么不让模板自己拼：同一句话要出现在三处（预览前/预览后/执行后），
       拼三遍必然有一处忘了更新（本项目"两处各写一遍"的老毛病）。 */
    qcHistoryText() {
      const h = this.qcSet.history;
      if (!h) return "";
      if (!h.go_live) {
        return "还没有配置上线日：先保存一个日期，系统才能判断哪些是历史单。";
      }
      return "上线日 " + h.go_live + "：上线前开工 " + h.total + " 张，"
        + "其中已豁免 " + h.already + " 张，本次可标记 " + h.would_change + " 张。";
    },
    /* 名单被截断时要显形：后端只回前 20 行，不提示的话人会以为"就这 20 张"，
       而那个数是用来判断"要不要点执行"的依据。 */
    qcHistoryMore() {
      const h = this.qcSet.history;
      if (!h) return "";
      const shown = (h.sample || []).length;
      const total = Number(h.total || 0);
      if (total <= shown) return "";
      return "…… 还有 " + (total - shown) + " 张未列出（共 " + total + " 张）";
    },
    async loadQcSettings() {
      const st = this.qcSet;
      st.loading = true; st.err = "";
      try {
        const d = await API.get(B + "/mes/quality/settings/");
        st.goLive = (d && d.go_live_date) || "";
        st.exemptCount = (d && d.exempt_count) || 0;
        st.history = (d && d.history) || null;
      } catch (e) {
        st.err = this.failMsg(e) || "质检设置加载失败";
      } finally {
        st.loading = false;
      }
    },
    async saveQcGoLive() {
      const st = this.qcSet;
      if (st.saving) return;
      st.saving = true; st.err = ""; st.applied = "";
      try {
        const d = await API.put(B + "/mes/quality/settings/",
                                { go_live_date: st.goLive || "" });
        st.goLive = (d && d.go_live_date) || "";
        st.exemptCount = (d && d.exempt_count) || 0;
        st.history = (d && d.history) || null;
        /* 上线日一改，清单口径就变了 —— 立刻重拉，别让人对着旧数字做决定 */
        await this.loadQcPending();
        this.toastMsg("上线日已保存" + (st.goLive ? "：" + st.goLive : "（已清空）"), "ok");
      } catch (e) {
        st.err = this.failMsg(e) || "保存失败";
      } finally {
        st.saving = false;
      }
    },
    async previewQcExempt() {
      const st = this.qcSet;
      if (st.busy) return;
      st.busy = true; st.err = ""; st.applied = "";
      try {
        const d = await API.post(B + "/mes/quality/exempt-history/",
                                 { dry_run: true });
        st.history = (d && d.history) || null;
      } catch (e) {
        st.err = this.failMsg(e) || "预览失败";
      } finally {
        st.busy = false;
      }
    },
    async applyQcExempt() {
      const st = this.qcSet;
      const h = st.history || {};
      if (st.busy) return;
      /* 二次确认：这是批量改数据，而且**取消豁免是静默的**（门禁直接放行），
         点错了不会报错、只会"突然没人要求质检了"。所以必须复述将发生什么。 */
      const n = Number(h.would_change || 0);
      if (!n) {
        this.toastMsg("没有需要新标记的工单（上线前开工的单都已豁免）", "info");
        return;
      }
      if (!confirm("将给 " + n + " 张「质检上线前开工」的工单打上豁免标记。\n"
                   + "这些单此后不再受质检门禁约束、也不会出现在待检清单里。\n"
                   + "（可在命令行用 qc_exempt_history --clear 整批撤销）\n\n确定执行？")) {
        return;
      }
      st.busy = true; st.err = ""; st.applied = "";
      try {
        const d = await API.post(B + "/mes/quality/exempt-history/",
                                 { dry_run: false });
        const r = (d && d.result) || {};
        st.applied = "已标记 " + (r.exempted || 0) + " 张（原因："
          + (r.reason || "") + "）";
        st.exemptCount = (d && d.exempt_count) || 0;
        st.history = (d && d.history) || st.history;
        await this.loadQcPending();
        this.toastMsg("豁免标记完成：" + (r.exempted || 0) + " 张", "ok");
      } catch (e) {
        st.err = this.failMsg(e) || "执行失败";
      } finally {
        st.busy = false;
      }
    },
    /* 列顺序（2026-10-19，用户拍板"存在服务端，跟着账号走"）。
       结构：{ <view>: [prop, prop, ...] } —— 每页一份，换页不串。
       为什么不存 localStorage：用户原话"顺序是个人操作系统，应该存在服务端，
       跟着账号走"。换电脑/清缓存都该保留，而且多端要一致。
       服务端只存 prop 数组，不存下标：代码增删列后数组会"多一个/少一个"，
       由 colsOrdered 做交集补齐（见那个 getter 的注释）。 */
    colOrder: {},
    /* 正在被拖动的列 prop（仅用于给那一列加高亮样式）。
       不参与持久化 —— 拖完就清空。用 prop 而不是下标：
       下标在拖动过程中会因"实时预览换位"而变化，判断高亮会跳错列。 */
    colDragFrom: "",
    /* 生产设备：左车间树 + 右列表/详情（复用派工单树的视觉与做法） */
    machinesPage: {
      code: "",                 /* "" = 全部；"__none__" = 未归属；其余 = 车间码 */
      counts: {}, countLoading: false,
      rows: [], total: 0, page: 1, hasNext: false, hasPrev: false, loading: false, err: "",
      sel: null,                /* 右侧详情 */
    },
    _machinesListSeq: 0,
    /* 盘点：列表 + 当前选中的单（明细在右侧/下方展开） */
    stockCount: {
      loading: false, err: "", rows: [], total: 0, page: 1, requestPage: 1, hasNext: false, hasPrev: false,
      /* 明细 */
      sel: null, lines: [], linesLoading: false, linesErr: "",
      saving: false, actionErr: "",
    },
    /* 任务与设备（一页两栏） */
    taskPool: { loading: false, err: "", counts: {}, tasks: [], equipment: [], taskQuery: "", equipmentQuery: "" },
    productionTaskDlg: {open:false, task:null, locations:[], location:"", locationCode:"", label:"", error:"", saving:false},
    /* 车间树上的派工单数量徽标：code -> 数量，失败记 null（显示 "—"） */
    dispCounts: {},
    dispCountsLoading: false,
    menuLayout: {
      loading: false, saving: false, err: "", notReady: false,
      /* orderDirty：用户**真的**调过组内顺序吗？
         没动过就绝不能把"当前渲染顺序"写进 order —— 否则等于把后端 roles.py
         的顺序固化一份旧快照，以后后端调整菜单顺序前端不再跟随，
         而它看起来还像"用户特意排的"。 */
      orderDirty: false,
      /* 改名（2026-10-22）：
         titles 是**服务端已保存的覆盖表**，形如
             {"open_ai":"AI 接入配置", "group:开放平台":"开放能力"}
         groups[i].name / items[j].name 是**当前输入框里的值**（可以是刚改还没保存的）。
         保存时只提交"与原名不同"的键 —— 提交全量等于把每个菜单都钉成当时的名字，
         以后后端改名前端就不再跟随（和 orderDirty 要解决的是同一类问题）。 */
      titles: {},
      /* 分组顺序：只存下用户真的拖过的顺序（groupOrderDirty=false 时提交空数组） */
      groupOrder: [], groupOrderDirty: false,
      /* 拖动中的分组名（dragover 时只记这个，不放全局 dragImage） */
      dragGroup: "",
      /* groups: [{title, name, items:[{key,title,name,icon,hidden,locked}]}] */
      groups: [], hidden: [], order: [],
    },
    /* 侧边栏菜单搜索（2026-10-26 用户要求：菜单多了不好找）。
       只做**前端过滤**：菜单本身已经整份在 navGroups 里，不需要为搜索发请求。
       过滤规则：菜单名包含关键字（大小写不敏感）；另外**分组名命中时整组保留** ——
       用户记得"在仓储那组"，敲"仓储"就该看到那组的所有项。 */
    navSearch: "",

    /* 被折叠的菜单组名（存 localStorage，见 NAV_COLLAPSED_KEY 的注释）。
       默认 [] = **全部展开**（2026-10-26 改，原来默认只展开当前页那一组）。
       手风琴已取消：点开一组不再自动收起别的组，用户想看哪几组就留哪几组。 */
    navCollapsed: [],

    /* ---------- 系统运维（2026-10-26）----------
       四个面板的数据都在 data 里（硬件/服务/数据库一次请求取完），
       进程 TOP 单独一个接口（条数由前端控制）。
       为什么不合并：processes 的条数会变（8/12/20），合并会让每次刷新
       都按当前条数多算一遍；而 db-check 更慢（整库扫描），绝不能进刷新。
       _timer 是自动刷新句柄：**切走页面必须停**，否则一个人在运维页待过
       然后去报工，后台每 10 秒仍有 2 个请求（而这种泄漏没人会报 bug）。 */
    /* 生产设备详情抽屉（2026-10-26 用户要求：右侧弹出 + 字段可改）。
       为什么从"右侧内嵌面板"改成抽屉：
         · 内嵌面板会把列表挤窄，扫一眼设备就得左右横跳；
         · 抽屉盖在列表上方，关掉就回到原来的筛选/滚动位置，不动布局。
       字段分两类：**可改的**（名称/类型/节拍/备注）与**只读的**
       （编码是主键式标识、空间区域/定位/当前任务来自孪生与派工，不在这里改）。 */
    machineDrawer: { open: false, saving: false, err: "", draft: null },
    _machineDrawerReturnFocus: null,

    /* 产品版本 / 生产方案抽屉（ui_spec §3.3 可编辑详情）。
       ⚠ 只放开关与焦点，不放业务数据 —— 版本/方案/草稿字段全在 prodDetail.versions，
       抽屉和档案区块共用一份。两处各存一份的后果是「区块显示 1 版、抽屉显示 2 版」。 */
    planDrawer: { open: false },
    _planDrawerReturnFocus: null,

    /* 二维码弹窗（2026-10-26）：工单/派工单/报工共用一个小弹窗。
       只存 SVG 字符串 + 扫码链接 —— 二维码是后端用 qrcode 出的 SVG
       （离线可用、不需要前端引库），前端只负责塞进 innerHTML。 */
    qrDlg: { open: false, loading: false, err: "", svg: "", url: "", title: "" },
    turnoverDlg: {open:false, loading:false, saving:false, error:"", pools:[], labels:[], selected:"", quantity:"", woId:null, dispatchId:null, result:null, requestKey:""},

    /* 数据分析台（2026-10-28）。status 是后端自检结果，可能是 null（还没加载）。
     ⚠ 模板里所有取值都要 `analytics.status && ...` 判空：Alpine 对
     x-show=false 的元素照样求值，一次空引用会中断整轮渲染。 */
  analytics: { loading: false, err: "", status: null },

  ops: {
      loading: false, err: "", data: null,
      procLoading: false, procErr: "", procs: null, limit: 12,
      checking: false, checkErr: "", checkResult: null,
      _timer: null,
    },
    view: "home",
    /* 顶部多页签 · 已打开的页面 id 列表（2026-11-11 用户要求「加多页签方便快速切换」）。
       为什么首页常驻：它是唯一的"回退落点"——关掉最后一个页签必须有地方可去，
       否则会出现"一个页签都没有、内容区还停在上一页"的怪状态。
       **不做持久化**（不用 localStorage）：页签表达的是"这次干活打开了哪些页"，
       刷新/第二天进来还挂着一堆昨天的页签，反而要在关页签上花时间。
       这也和 Ant Design Pro 的默认行为一致。 */
    openTabs: ["home"],
    kw: "", page: 1, total: 0,
    /* 盘点单**明细表**的前端搜索词（2026-10-25）。它与上面的 kw 是两个独立变量：
       明细行在打开单据时就一次性加载完了，过滤在**本地**做（不发请求）；
       而 kw 是"整页列表"的**服务端**搜索。分成两个变量，才能做到
       "在明细里筛料号"不影响左边的盘点单列表，反之亦然 ——
       这是"两个搜索框互不干扰"的实现方式（不是靠 if 判断出来的）。 */
    lineKw: "",
    /* BOM 树右侧明细的本地搜索词（详情浮层里的子表）。三处搜索框各一个变量：
       kw（列表，服务端）/ lineKw（盘点明细，本地）/ detailLineKw（BOM 明细，本地）。
       名字不同不是啰嗦 —— 这就是"改一处不影响另外两处"的实现方式。 */
    detailLineKw: "",
    /* 「输入即搜」的防抖定时器 id（只有 PAGES 里写了 searchDebounce 的页会用）。
       放在 data 里而不是方法里的闭包变量：切页/重进页面时这个 id 要能被读出来
       清掉，否则关掉的定时器仍在内存里跑一次旧页的搜索。 */
    _searchT: null,
    /* 出入库管理页自己的防抖定时器：那页的加载器是 loadWmsOrders，
       不能复用 _searchT（那个定时器调的是 loadList，会打到错误的接口上）。 */
    _wmsSearchT: null,
    _wmsOrdersSeq: 0,
    rows: [], filters: {},
    /* 字典项页的"当前是哪本字典"标签：标题只能写「字典项」，
       不显示父字典名的话，用户改完才发现改错了字典（见 PAGES["dict-items"].note）。 */
    _dtName: "",
    /* 接口自带的口径说明（pageNote 优先用它，见 loadList / pageNote） */
    _listNote: "",
    /* ---------- 工单 → 派工单 的就地展开 ----------
       woSub  : { "<工单 id>": {open, loading, err, items, total} }  展开出来的子行数据
       dispatchCounts : { "<工单 id>": number }  每张工单有几张派工单
       为什么两个分开存：按钮文案（「派工 2 张」/「未派工」）要**在点开之前**
        就知道数量，否则"未派工"这个置灰态永远显示不出来；而子行明细只在
         展开后才需要。计数由 prefetchDispatchCounts 在列表加载后补齐。
       展开状态刻意**不持久化**（不写 localStorage、也不进 URL）：它是
         "我这会儿正在看这张单"的临时视角，跨刷新保留反而会让下次进页面
         莫名其妙多出一堆展开的行。这是有意的取舍，不引入全局状态机。 */
    woSub: {},
    dispatchCounts: {},
    _cntSeq: 0,
    /* 深链命中行（`#pageId?no=<单号>`）。只有一行，所以存对象而不是 map；
       行上另有一个 deepLink 标记（见 applyDeepLink），两边都命中才算高亮 ——
       列表重新加载后 deepLink 标记会随旧对象消失，高亮自动不再命中，
       不会出现"刷一次数据后某个 id 相同的新行莫名其妙被高亮"。 */
    hlRow: null,
    choices: { workshops: [], categories: [], units: [], machine_status: [] },
    /* 部门 → 默认角色模板（P2）。**不塞进 choices**：choices 装的是
       「下拉选项数组」，而这里是一份带 source/unused_roles 的结构化数据，
       混进去会让"按 f.choices 取选项"那条通用绑定把它当数组用。 */
    deptTemplates: { depts: [], unused_roles: [], known_roles: [] },
    menuDrift: "",              /* 两套菜单源漂移描述（空=一致） */
    /* 有专属渲染分支的页面（模板用它判"兜底占位"要不要显示）。
       见文件顶层 CUSTOM_VIEWS 的注释：新增自定义页面必须往里加。 */
    customViews: CUSTOM_VIEWS,
    twinWorkbenchOpen: true,
    twinAssetListOpen: false,
    twinWorkbenchAsset: "",
    /* 收货弹窗状态：模板里 `recv.open` 直接引用，**必须在这里声明** ——
       未声明时 Alpine 会报 "recv is not defined"，整个页面渲染中断
       （症状是列表变成"暂无数据"，看起来像没数据，其实是渲染挂了）。 */
    recv: { open: false, row: null, lines: [] },
    /* 按单号入库（2026-10-26）：完工不再自动收货之后，办公室侧把货推完的入口。
       现场侧是扫码（报工/派工单二维码），两者走同一条后端实现
       （`wms.services.receive_all_and_putaway`），口径只有一份。 */
    ibn: { open: false, order_no: "", pending: [], loading: false,
           saving: false, err: "", result: "" },
    /* 派工弹窗：设备下拉来自 /wcs/equipments/（含类型与所属仓，便于现场选对设备） */
    asg: { open: false, task: null, equipments: [], equipment: "", saving: false, err: "", reassign: false },
    /* 改派货位：改的是**目标货位**（换一条走法），不是换设备 —— 两者语义不同，
       所以单独一个弹窗，不复用派工弹窗。 */
    reasg: { open: false, task: null, locations: [], location: "", reason: "", saving: false, err: "", todo: false },
    /* 多行明细建单（入库/出库/移库共用）：一单只一行料在实际里用不了。
       **行数必须传到下游**：任务数 == 行数，否则拆单逻辑只覆盖第一行。 */
    ml: { open: false, kind: "", head: {}, lines: [], saving: false, err: "" },
    /* 组织架构（左树右列表）。tree 是接口原样的嵌套结构；**模板永远不直接下标
       访问 children[0]**，一律走 orgRows() / orgChildren() 这些带空判断的 getter
       —— 本项目曾因模板里 flat[0].label 在空数组上抛错，整轮渲染中断。 */
    org: {
      loading: false, err: "", tree: [], collapsed: {}, kw: "",
      sel: null,
      positions: [], posLoading: false, posErr: "",
      employees: [], empLoading: false, empErr: "", empKw: "",
      includeChildren: true,
      /* 部门负责人（2026-11-12）：一个部门可多人（正/副），一个人可管多部门。
         数据来自 GET /mdm/org-units/manager-map/（一次取全，避免逐节点请求）。 */
      managerMap: {}, mgrOpen: false, mgrBusy: false, mgrErr: "",
      mgrDraft: {}, mgrUsers: [], mgrKw: "",
      /* 部门默认角色（P2）：草稿是角色名数组，不是 id —— 后端契约按名字存，
         且模板里写的角色名在 ROLES 里能直接读到，不必先 sync 成 Group。 */
      tplOpen: false, tplBusy: false, tplErr: "", tplDraft: [],
      /* 「车间授权」区块：数据来自 GET /common/org/（sysviews.org_view）。
         2026-10-19 把它并进组织架构页 —— 侧边栏那个独立菜单已移除。
         为什么不复用 workshopRoles 页面的 listFrom：那是给"整页列表"用的，
         这里只要一个小表格，直接存数组更直白。 */
      auth: [], authLoading: false, authErr: "",
    },
    _lastHashId: "",            /* hashchange 幂等守卫 */
    summary: { stats: {}, workshop_rates: [], machine_status: [],
               recent_orders: [], recent_workorders: [] },
    bootLoading: true, bootError: "", listLoading: false, listError: "",
    /* 常驻提示条：承载后端返回的 message（如"已入库过，已跳过"），
       比 toast 停留久，避免用户以为没生效而连点 */
    notice: { msg: "", type: "ok" },
    saving: false,
    toast: { show: false, msg: "", type: "ok" },
    locations: [],
    PAGE_SIZE: PAGE_SIZE,

    /* ---------- 二次确认（只给不可逆动作） ----------
       为什么需要：派工单/工单的「完工」把状态推到 DONE，而 DONE 是**终态**，
       后端没有任何接口能退回。行内按钮小、间距密，工控机是触摸屏（戴手套更糟），
       误触一次就把"派了工一件没生产"永久记成完工 —— 这是数据准确性问题。
       为什么只给 finish：开工/开始/暂停/恢复都有回退路径（pause→resume），
       到处弹确认会让人条件反射地点掉，反而把真正危险的那个也点掉。
       为什么不用 window.confirm：原生 confirm 在触屏上按钮更小、样式跳出应用，
       和 44px 触摸目标的口径直接冲突；而且原生 confirm 排不了"已完成/计划/差额"。
       run 存的是确认后要执行的写请求（闭包），点"取消"只清掉不执行。 */
    /* resolve 是这个确认框的 Promise settle 句柄（见 askConfirm）：
       布尔式调用靠它拿到 true/false，回调式调用则始终是 null。 */
    cfm: { open: false, title: "", text: "", okText: "确认", run: null,
           resolve: null },

    /* 统一模态表单：mode = form（新增/编辑） | report（报工） | move（出入库）
       | receive（补入库） | ship（发货） | convert（转工单） | dispatch（派工）
       spans 与 fields 等长、一一对应：每格占几列（'' | 'wide' | 'full'）。
       在 openDlg 里按 fields 一次算好，模板只读不重算。 */
    /* 仓储设备详情浮层（2026-10-21）。
       独立一个状态而不是复用 dlg：dlg 是"表单字段"驱动（fields/values/validate），
       这里要展示的是**按设备类型变化的键值表**，塞进 fields 得发明一种假字段类型。 */
    equipDlg: { open: false, row: null },

    /* 工序变更日志（2026-10-19 用户要求"配置开放，记录修改日志就行"）。
       只读展示：谁在什么时候把哪个字段从什么改成了什么。
       单独一块而不是塞进字段里 —— 它是历史，不是可填的内容。 */
    stepLog: { rows: [], loading: false, err: "" },

    dlg: {
      open: false, mode: "form", title: "",
      fields: [], spans: [], values: {}, errors: {}, topErr: "", hint: "",
      row: null, kind: "",
      /* 顶部只读进度（工单/派工单/订单）。**不是**字段：不进 fields
         就不参与 validate/payload，比 disabled 彻底。
         质检要求（inspection）同理：它是本单的"应检要求"，只读展示。 */
      progress: null, inspection: null,
    },

    /* ---------- 单据追溯抽屉（全屏，非菜单页） ----------
       trace.data 为空 + trace.loading 为 true -> 骨架
       trace.err 非空 -> 404 / 无权限 / 网络错误的可读文案
       trace.data 有值 -> 时间轴渲染 stages */
    trace: {
      open: false, loading: false, err: "",
      docType: "", docNo: "", data: null,
    },

    /* ---------- 通用「明细浮层」（只读） ----------
       为什么不再新造一种弹窗：目前已经有 表单弹窗（dlg）/ 确认（cfm）/
       追溯抽屉（trace）/ 画布（canvas）四套浮层，再给 BOM、调度单详情各写一套
       就是六套。这里抽一个**列定义 + 行数据**驱动的只读浮层：
         · 产品「查看 BOM」     -> GET /mdm/boms/?product=<id>
         · 物料搬运「查看」     -> GET /mds/dispatches/<id>/
       两者都是"点一下看一眼就关掉"的信息，不需要编辑能力，
       所以只需要 cols + rows，不必碰 dlg 的字段校验那一套。 */
    sheet: {
      open: false, loading: false, err: "",
      title: "", sub: "", cols: [], rows: [], total: 0, empty: "",
    },
    /* 产品档案（全屏浮层，三 Block 竖向、不等高）
       为什么是浮层不是新路由：本应用路由只在 boot 解析一次，加页面要动模板与菜单；
       浮层已有统一的返回手感（面包屑/Esc），"一屏三段"正好等于视口高。 */
    prodDetail: {
      open: false, loading: false, err: "",
      id: null, p: null,
      steps: [], stepCount: 0, routeCode: "", routeErr: "",
      bomCount: null, bomErr: "",
      b2Open: true, b3Open: false,     /* B1 不折叠（13 字段不值得折） */
      /* 块内编辑：加载时把只读快照复制成可编辑副本，块级保存才回写 ——
         不做字段级自动保存：这里很多字段有关联校验（步长/唯一性），
         自动保存会产生"改了一半"的中间态。 */
      form: {}, steps: [], routeId: null, saving: false, msg: "", err: "",
      tab: "list",                     /* ② 内 tab：list | graph（graph 第二批） */
    },

    /* ---------- BOM 单明细（2026-10-27；同日下午改成 BOM 维护页的右栏）----------
       原来是一个全屏浮层（从 BOM 编号点进去）。二次改造后 **浮层退役**：
       行明细直接住进 BOM 维护页的右栏，和左树一起构成"看结构 + 看这一版"的核对动作。
       状态本身（`open` 除外）一字没改 —— 用法换了个地方，规则还是那两条：

       ① **只读单能看不能改**。已审核的 BOM 在 `Bom.save()` 里锁着改行，
          界面必须提前置灰并说明"先反审核"，而不是让人点一下看红字。
       ② 可编辑时只放 **4 个叶子属性**：用量 / 损耗率 / 单位 / 消耗工序（+备注）。
          结构（父节点 / 子件 / 层级 / 路径）**一律不给入口** ——
          换父节点会让 level/path 立刻失效，整棵树层级错乱且不报错。
          「新增行」同理先不做：它要连带重算 path/level，只能在服务层做。 */
    bomTools: {open:false,loading:false,error:'',data:null,mode:'check',code:'',version:'',other:''},
    bomLines: {
      open: false, loading: false, err: "",
      header: null,
      /* 每行都带 `__bom` / `__uid`（见 openBomLines），
         用量/单位/损耗率/备注的就地编辑直接复用列表页那套 cellBegin/patchCell ——
         所以这里**没有** editingId / form 这类状态：编辑态在全局的 `cellEdit` 里。 */
      lines: [],
      /* 根行：代表产品本身的那一行（基准量），单独显示，不进表格。 */
      root: null,
      editable: false, editableReason: "",
      /* 消耗工序下拉的选项。第一次打开时从 /mdm/choices 取一次并缓存 ——
         这是主数据，一个会话内不会变，每次开浮层都拉一遍纯属浪费。 */
      opsLoaded: false,
      /* ---------- 成本汇总（2026-10-27）----------
         数字**全部由后端给**（`cost_total` / `cost_rows` / `unpriced_rows`），
         前端只负责显示。为什么不自己加总：
           · 加总得知道"根行不算"（根行是'做多少'，不是'花多少钱'）；
           · 加总得跳过"未定价"的行并报数，而"跳过"这件事在界面上最容易漏。
         口径放在后端，两个界面（页面右栏 / 将来的成本报表）就不可能各算一套。 */
      costTotal: "",       /* 字符串（后端给 4 位小数）；空串 = 一行都算不出来 */
      costRows: 0,         /* 有价的行数 */
      unpricedRows: 0,     /* 未维护单价的行数（>0 时界面必须显形） */
      costNote: "",        /* 后端下发的口径说明（权威） */
      currency: "CNY",
    },

    /* ---------- BOM 维护页（左树 + 右行）自身的状态（2026-10-27）----------
       只有两样东西，其它都复用现成的：
         · 树          → bomTree（被两处共用：这里是页面左栏，产品档案里是浮层）
         · 行明细      → bomLines
       这里只放"浮层用不到、只有页面要"的东西。为什么要分开：它们是同一种数据
       在**两个场景**里的不同用法，合成一套状态的结果一定是两边互相牵制
       （改页面的展开态把浮层的也改了）。 */
    bomPage: {
      /* 当前产品的**全部 BOM 版本**（new：/mdm/bom-headers/?product=…）。
         为什么要单独存：右侧显示的是"某张单"，而"这个产品还有哪几张单"是
         另一个问题 —— 不知道有几张，就没法判断选中的是不是要审的那张。 */
      versions: [],
      /* 版本接口的错误。**必须与"这个产品没有 BOM"分开**：
         两者都表现为"右栏空着"，但一个是网络/后端问题（要重试），
         一个是正常态（根本没配，不用管）。混成一句就会去补一个不需要补的东西。 */
      verErr: "",
      /* 右栏行表的本地筛选（3 处搜索框各用一个状态名的约定）。
         纯前端过滤 loaded 后的行，不发请求 —— 一张单最多十几行。 */
      lineKw: "",
    },

    /* BOM 结构树（全屏浮层，左树 + 右明细）
       为什么不是"再开一个 openSheet"：BOM 的本质是**层级**，
       平铺表看不出"这个半成品下面还有什么"，而这正是用户要看的东西。
       实现方式沿用工艺路线画布那套（同一个 .canvas 浮层 + 面包屑返回），
       不引入新框架、不引入新库。 */
    bomTree: {
      open: false, loading: false, err: "",
      products: [],        /* [{id, label, rows, node}] —— 顶层 group 的 children */
      productQuery: "",
      selId: null,         /* 当前产品 product_id */
      flat: [],            /* 当前可见的树行（折叠后的线性化结果） */
      collapsed: {},       /* key -> true */
      selKey: null,        /* 选中行 key */
      detail: [],          /* 右侧：选中节点的下级 BOM 行 */
      detailTitle: "",
      detailEmpty: "",     /* 右侧空态要能区分"没配 BOM"和"没选中" */
      warnings: [],        /* 原样保留，渲染时按 severity 排序 */
      /* 提示区可收起。2026-10-25 默认改成**收起**：
         原注释自己就写了"6 条提示占的高度比树还多时，树就没地方了"，
         但默认值是 true —— 等于明知会挤还是每次都挤。
         收起后摘要行仍显示"缺陷 N / 待补 N / 说明 N"三档计数，
         信息不丢（这正是当初要求分档计数的原因），要看明细点"展开"。 */
      warnOpen: false,
      truncated: false,    /* axis.truncated —— 唯一权威 */
      hasCycle: false,     /* 当前选中的这棵树里有没有 cycle 节点 */
      outOfScope: [],      /* warnings 里 product_out_of_scope 的产品码（用于空态三态可辨） */
      illusKnown: false,   /* 响应里到底有没有 is_illustrative 这个键（"全是估算"≠"字段没接"） */
      dataNotes: [],       /* 后端下发的口径声明（有就显示，它是权威；本页另有自己的解释） */
      counts: null,
      asOf: "",
    },
    openSheet(o) {
      const opt = o || {};
      this.sheet = {
        open: true, loading: true, err: "",
        title: opt.title || "明细", sub: opt.sub || "",
        cols: opt.cols || [], rows: [], total: 0,
        empty: opt.empty || "没有数据",
      };
      return this.fillSheet(opt);
    },
    async fillSheet(o) {
      const opt = o || {};
      try {
        const d = await API.get(opt.url);
        /* 单条记录（retrieve）与分页列表两种形状都认：详情接口返回带 id 的对象，
           列表接口返回 {count, results}。用"有没有 cols 之外的分页字段"区分，
           比再加一个 mode 参数省事。 */
        const got = (d && typeof d === "object" && !Array.isArray(d)
                     && (d.items || d.results))
          ? pickList(d) : { items: [d], total: 1 };
        if (!this.sheet.open) return;
        this.sheet.loading = false;
        this.sheet.rows = (got.items || []).filter(Boolean);
        this.sheet.total = got.total || this.sheet.rows.length;
        this.sheet.err = "";
      } catch (e) {
        if (!this.sheet.open) return;
        this.sheet.loading = false;
        this.sheet.rows = [];
        this.sheet.err = this.failMsg(e) || "加载失败";
      }
    },
    closeSheet() {
      this.sheet = { open: false, loading: false, err: "", title: "", sub: "",
                     cols: [], rows: [], total: 0, empty: "" };
    },

    /* ---------- Notion 式就地编辑 ----------
       交互按用户原话定：「点单元格直接改，但改完要弹确认窗口，
       提示修改内容，用户确认后才生效」。
       状态只有一格：cellEdit = { on, id, prop, draft }。
       为什么不用 contenteditable：contenteditable 会把单元格本身的
       textContent 变成可改内容，一旦表格重渲染（列表刷新、行 highlight），
       用户的入力会被冲掉且不可恢复；而且它的"光标态"样式在深浅两套主题下
       各要调一遍。改成**绝对定位的 input 叠加层**后：
         · 单元格宽度不参与布局，不会因为放了个 input 把整列撑宽（行抖动=0）；
         · 取消 = 把叠加层卸掉，表格 DOM 一个字节都没动过。 */
    cellEdit: { on: false, id: null, prop: "", draft: "", lock: false },

    /* 某列是否**允许**就地编辑。判定顺序就是权限顺序，别调换：
       1) 页面必须在 PAGES[x].WRITABLE_CELLS 里显式声明该列（默认不放开）；
       2) 当前角色必须可写（只读角色连光标都不给）；
       3) 列上不能是链接/徽标/进度这类"非纯文本"渲染 —— 它们点下去
          本来就有别的语义（追溯、进度条），叠加编辑层会互相打架。 */
    cellDef(c, row) {
      if (!c) return null;
      /* BOM 明细行走自己那套可写列（端点也不同：/mdm/boms/）。
         行上带 __bom 标记，见 bomDetailRow()。 */
      if (row && row.__bom) {
        return BOM_CELLS.find((x) => x.prop === c.prop) || null;
      }
      const cfg = this.cfg;
      const list = (cfg && cfg.WRITABLE_CELLS) || [];
      return list.find((x) => x.prop === c.prop) || null;
    },
    /* 行标识：BOM 里**同一个 bom_id 可能出现多次**（同一物料挂在两个父下），
       用 id 当编辑态 key 会让两行同时进入编辑态。所以 BOM 行额外带 __uid。 */
    rowKey(row) {
      if (!row) return "";
      return (row.__uid !== undefined ? row.__uid : row.id);
    },
    /* 模板里取 BOM 列对象（含 null 兜底：Alpine 无条件求值） */
    bomCol(prop) { return BOM_COL[prop] || null; },
    cellEditable(row, c) {
      if (!row || !c) return false;
      if (!this.canWrite) return false;
      if (c.link) return false;
      if (["badge", "bool", "progress", "receipt", "datetime"].indexOf(c.type) >= 0) {
        return false;
      }
      /* BOM **行明细**里，单已审核时整表不能改行（`Bom.save()` 锁着）。
         `editable` 由后端下发（`/bom-headers/{id}/lines/`），不在这里按 status 猜 ——
         规则改了只改一处，前端不会出现"按钮亮着、点下去报错"。
         ⚠ 生效范围有两个：BOM 维护页的右栏（view==='boms'）+ 万一某处还留着
         bomLines 的状态。**BOM 树浮层的行明细不受这条约束**（它的编辑口径由
         cellDef + 后端 PATCH 各自判），所以这里不能只判 `row.__bom`
         —— 那会把产品档案里那个树浮层的编辑一起禁掉。 */
      if (row.__bom && (this.view === "boms" || this.bomLines.open)
          && !this.bomLines.editable) return false;
      return !!this.cellDef(c, row);
    },
    cellEditing(row, c) {
      return !!(this.cellEdit.on && row && c
                && String(this.cellEdit.id) === String(this.rowKey(row))
                && this.cellEdit.prop === c.prop);
    },
    cellInputType(c, row) {
      const d = this.cellDef(c, row);
      if (!d) return "text";
      if (d.type === "date" || (c && c.type === "date")) return "date";
      if (d.type === "number") return "number";
      return "text";
    },
    /* 旧值 -> 输入框初值。数字要转成不带千分位的原值（"1,500" 填进
       type=number 会被浏览器清空，用户看到空格会以为数据丢了）。 */
    cellRaw(row, c) {
      const v = row ? row[c.prop] : "";
      if (v === null || v === undefined) return "";
      return String(v);
    },
    cellBegin(row, c) {
      if (!this.cellEditable(row, c)) return;
      if (this.cellEditing(row, c)) return;
      this.cellEdit = { on: true, id: this.rowKey(row), prop: c.prop,
                        draft: this.cellRaw(row, c), lock: false };
    },
    /* 输入过程中只更新草稿，不弹任何东西（每敲一个字符弹一次确认会疯） */
    cellInput(ev) {
      this.cellEdit.draft = ev && ev.target ? ev.target.value : ev;
      /* 敲了字就解锁：上一次提交把 lock 置了 true，这里必须放掉，
         否则第二次编辑按 Enter 会被当成重复提交吃掉。 */
      this.cellEdit.lock = false;
    },
    /* 失焦 -> 提交。**延迟 30ms** 的原因：
       用户点另一个可编辑单元格时，事件顺序是 blur -> click。
       若在 blur 里同步弹确认框，紧接着的那次 click 可能落在刚出现的
       遮罩上把确认框点掉（或者被新单元格的 cellBegin 顶掉编辑态）。
       延迟一个任务后再判断"这一格是否还在编辑态"，两种情形都对：
         · 点了别的格子 -> 已经不在这格 -> 静默放弃（用户就是想换一格改）；
         · 点了空白处/别处 -> 仍在这格 -> 正常弹确认。 */
    cellBlur(row, c) {
      setTimeout(() => {
        if (!this.cellEditing(row, c)) return;
        this.cellCommit(row, c);
      }, 30);
    },
    cellCancel() {
      this.cellEdit = { on: false, id: null, prop: "", draft: "", lock: false };
    },
    /* Enter / 失焦 -> 弹确认。**这里不发请求**，只是把"要改什么"摆清楚。 */
    cellCommit(row, c) {
      if (!this.cellEditing(row, c)) return;
      if (this.cellEdit.lock) return;
      const def = this.cellDef(c, row);
      const oldRaw = this.cellRaw(row, c);
      const raw = String(this.cellEdit.draft === undefined
                        ? "" : this.cellEdit.draft).trim();
      /* 没变就静默收工：弹一个"旧值→新值"完全相同的确认框只会让人怀疑系统 */
      if (raw === oldRaw.trim()) { this.cellCancel(); return; }

      let val = raw;
      if (def && def.type === "number") {
        const n = Number(raw);
        if (raw === "" || !isFinite(n)) {
          this.cellCancel();
          this.toastMsg("「" + def.label + "」必须是数字", "err");
          return;
        }
        /* 本地先拦上下限：后端对 quantity=0 / loss_rate=101 一定 400，
           但**发出去再等它回一句**等于让用户白填一遍。
           文案要说出边界（"必须大于 0"），而不是只说"不合法"。 */
        if (def.min !== undefined && n < def.min) {
          this.cellCancel();
          this.toastMsg("「" + def.label + "」不能小于 " + def.min + "（当前 " + n + "）", "err");
          return;
        }
        if (def.max !== undefined && n > def.max) {
          this.cellCancel();
          this.toastMsg("「" + def.label + "」不能大于 " + def.max + "（当前 " + n + "）", "err");
          return;
        }
        val = n;
      }
      if (def && def.type === "text" && raw === "") {
        this.cellCancel();
        this.toastMsg("「" + def.label + "」不能为空", "err");
        return;
      }
      /* 日期列清空 = 不提交（后端是 allow_null 的日期，但"清空"这个意图
         值得单独走一次明确操作，避免误按成清空） */
      if (def && def.type === "date" && raw === "") {
        this.cellCancel();
        this.toastMsg("「" + def.label + "」不能清空", "err");
        return;
      }

      this.cellEdit.lock = true;
      const no = this.rowNoText(row);
      const extra = this.cellWarn(row, c, val);
      /* oldVal 单独留一份**原始类型**的值：失败回滚时不能把数字写成字符串
         （"150" vs 150 会让后面所有数值比较/进度计算错得很隐蔽）。 */
      const oldVal = row[c.prop];
      this.askConfirm({
        title: "修改「" + (def ? def.label : c.label) + "」",
        text: no + "：\n" +
              (def ? def.label : c.label) + "：" +
              (oldRaw === "" ? "（空）" : oldRaw) + " → " + val +
              extra +
              "\n\n确认后立即写入；点「取消」不会发出任何请求，单元格恢复原值。",
        okText: "确认修改",
        run: () => this.patchCell(row, c, oldRaw, val, oldVal),
      });
    },
    /* 单号：确认框必须带单号，否则一屏 20 行时点错行也看不出来 */
    rowNoText(row) {
      const keys = ["wo_no", "dispatch_no", "order_no", "code", "name",
                    "username", "movement_no", "dispatch_no", "label"];
      for (const k of keys) {
        if (row && row[k]) return String(row[k]);
      }
      return row && row.id !== undefined ? "#" + row.id : "";
    },
    /* 就地编辑的前置提醒：只有"改计划数量"这一种情况需要多说一句 ——
       后端 validate_plan_qty 会直接拒绝，先在确认框里说清楚，用户就不会以为是系统坏了。
       ⚠ 2026-10-19 修：原来这里只说"会被退回"，**没说怎么办**；
       而后端的旧文案说的"请先撤回派工"是个不存在的操作。
       现在前端按行上已有的事实分流，把**能真的做的动作**说出来 ——
       让用户在动手前就知道结果，比动手后被拒再找按钮好。 */
    cellWarn(row, c, val) {
      if (c.prop !== "plan_qty") return "";
      const n = Number(val);
      if (!isFinite(n) || n <= 0) {
        return "\n注意：计划数量必须大于 0，否则后端会拒绝。";
      }
      const st = String(row.status || "");
      if (st === "done") {
        return "\n注意：该工单已完工，计划数量是已发生的生产事实，不能再改。"
             + "\n如需调整，请新建一张工单。";
      }
      /* 只对**明确是**已开工的状态说"已开工"。
         为什么用正向枚举而不是 `st !== "not_started"`：
         状态字段缺失/后端加了新状态时，`!== "not_started"` 会把它当成"已开工"，
         于是给出一句**用户无法验证的断言**。拿不准就只说"会被拒"，不编原因。 */
      if (st === "running" || st === "paused") {
        return "\n注意：该工单已开工，计划数量不能再改（会让历史产量失真）。"
             + "\n如需调整，请与生产部门确认后新建工单。";
      }
      const cnt = this.woDispatchCount ? this.woDispatchCount(row) : 0;
      if (cnt > 0) {
        return `\n注意：该工单已派工 ${cnt} 张，后端会拒绝改计划数量（派工上限就是计划量）。`
             + "\n要改请先展开派工明细，把这几张派工单删除后再改。";
      }
      return "";
    },
    /* 真正发 PATCH：**只提交这一个字段**。
       为什么不是 PATCH 整行：整行覆盖会把界面上没显示的字段（priority /
       remark…）一起写回去，那些字段在别的终端上可能刚被改过 —— 典型丢失更新。
       只发一个键，后端校验也只针对这一个字段。
       成功后不回读整表（会丢滚动位置和展开状态），直接改这一行这一个属性。 */
    async patchCell(row, c, oldRaw, val, oldVal) {
      const cfg = this.cfg;
      /* c 为空说明调用方拿错了列（比如模板里 bomCol('xxx') 拼错）。
         不在这里挡一下的话，下面 c.prop 会抛 TypeError，而这条路径是在
         用户点「确认修改」之后 —— 表现成"点了确认什么都没发生"。 */
      if (!row || !c) return;
      const def = this.cellDef(c, row);
      /* BOM 明细行不是列表页的行：端点是 /mdm/boms/{id}/ */
      const base = row.__bom ? (B + "/mdm/boms/") : (cfg && cfg.endpoint);
      if (!base || row.id == null) return;
      const body = {};
      body[c.prop] = val;
      try {
        const res = await API.patch(base + row.id + "/", body,
                                    { idem: idemKey("cell-" + c.prop + "-" + row.id) });
        const got = (res && res[c.prop] !== undefined) ? res[c.prop] : val;
        row[c.prop] = got;
        this.cellCancel();
        /* 写后校验：后端可能 200 但**静默丢弃**（read_only 字段），
           此时 got 是库里的旧值。不能只回退界面还弹「已更新」——
           那会让用户以为存上了。见 cellVerify 的注释。 */
        const warn = this.cellVerify(c, body, res);
        if (warn) {
          this.setNotice(warn, "warn");
          return;
        }
        this.toastMsg("「" + (def ? def.label : c.label) + "」已更新", "ok");
        this.clearNotice();
        /* BOM：用量/损耗率一变，**父节点的结构量与领料量跟着变**，
           所以要重拉树；但只重拉树 + 恢复展开态与选中节点，不整页刷新
           （整页刷新会丢树的展开状态和滚动位置）。 */
        if (row.__bom) { await this.refreshBomAfterEdit(); return; }
        /* 计划量变了，工单的"已派/进度"口径也跟着变 —— 让外壳自己重算一次，
           但不整页重载（loadList 只刷当前页数据，保留页码/筛选/展开态）。 */
        if (c.prop === "plan_qty") this.afterListLoad();
      } catch (e) {
        /* 失败必须把单元格恢复旧值：界面上绝不能出现"看着改了、库里没改"。
           这也是用户明确要求的："后端报错 → 单元格恢复旧值且提示原因"。
           oldVal 是**原始类型**的值（不是字符串化的旧值），否则数字会被写成
           字符串，后续所有数值计算都会静默走偏。 */
        this.cellCancel();
        row[c.prop] = (oldVal === undefined) ? (oldRaw === "" ? null : oldRaw)
                                             : oldVal;
        const msg = this.failMsg(e) || "修改失败";
        if (row.__bom) {
          /* BOM 的 400 是**业务拒绝**（用量必须大于 0 / 损耗率 0~100 / 单位不能为空），
             重试一百次结果一样 —— 所以不挂"列表加载失败 + 重试"那条横幅，
             只把后端原文说清楚（见 isBusinessReject 的注释）。 */
          this.toastMsg("修改未生效，已恢复原值：" + msg, "err");
          return;
        }
        this.listError = msg;
        this.toastMsg("修改未生效，已恢复原值", "err");
      }
    },

    /* ---------- 后台管理内嵌 ----------
       adminOpen=false 时首屏显示 5 个模块卡片（管理入口），
       点了才展开 iframe —— 让用户按"我要做什么"找，而不是按"哪个表"找。
       showAll 展开「全部后台页面」，原有 12 个入口一个都不丢。 */
    adminPage: "/admin/",
    adminSrc: "/admin/",   // 真正给 iframe 用的地址（刷新时加时间戳）
    adminPath: ["后台管理", "首页总览"],
    adminOpen: false,
    showAllAdmin: false,
    adminModules: ADMIN_MODULES,
    adminAllPages: ADMIN_ALL_PAGES,
    /* ---------- 明暗与配色 ---------- */
    pal: "indigo",
    /* ---------- 表格行高（车间触屏用） ---------- */
    /* ---------- 配色风格（2026-10-25 恢复 unfold 时代的 7 套）----------
       只改 <html data-accent>，取值全在 css/theme_picker.css 里。
       **不写内联变量**：原来 applyPaletteVars 往 :root 写 --accent，
       内联优先级最高会压死 daisy_bridge 的主题变量，出现"一半跟主题、一半写死"。 */
    palette: [
      { id: "antd",    t: "经典蓝", c: "#1268e8" },
      { id: "indigo",  t: "靛蓝",    c: "#5b5ce6" },
      { id: "emerald", t: "翠绿",    c: "#047857" },
      { id: "amber",   t: "琥珀",    c: "#d97706" },
      { id: "rose",    t: "玫红",    c: "#e11d48" },
      { id: "cyan",    t: "青蓝",    c: "#0e7490" },
      { id: "violet",  t: "紫罗兰",  c: "#7c3aed" },
    ],
    pal: null,
    dense: false,

    /* ---------- 用户可调尺寸（列宽 / 追溯抽屉 / 表单弹窗） ----------
       都是"用户拖过才有值"：0 / 空对象 = 走 CSS 的默认自适应。
       拖动过程中的起止坐标放在 _colDrag / _traceDrag / _modalDrag 里，
       不参与渲染，避免每移动 1px 都触发一轮响应式更新。 */
    colW: {},
    colDragging: false,
    traceW: 0,
    modalW: 0,
    modalH: 0,
    _colDrag: null,
    _traceDrag: null,
    _modalDrag: null,
    /* 排产弹窗的拖动/缩放过程状态（move 与 resize 共用，靠 kind 区分） */
    _schedDrag: null,

    /* 菜单徽标：返回该菜单的待办数，0 表示不显示（模板用 x-if 判 >0）。 */
    navBadge(id) {
      const n = this.navBadges && this.navBadges[id];
      return Number(n) > 0 ? Number(n) : 0;
    },
    /* 拉待办数。只查有徽标需求的菜单，不遍历全部 ——
       每加一个菜单就多发一次请求，成本会随菜单数线性涨。 */
    async refreshNavBadges() {
      try {
        const d = await API.get("/api/v1/mds/move-tasks/summary/");
        this.navBadges = Object.assign({}, this.navBadges, {
          move_tasks: Number(d.pending) || 0,
        });
      } catch (e) {
        /* 取不到就保持上次的值：清零会被读成"活干完了"，与"没取到"相反 */
      }
    },
    async init() {
      try {
        // 先应用已保存的主题，避免首屏闪烁（FOUC）
        this.initTheme();
        /* DaisyUI 主题变化（data-theme 改动）时重绘图表。
           为什么必须挂这个：ECharts 的底色与轴色是在**初始化那一刻**从 CSS 变量
           读一次就固化的（见 lineOption 的 P.panel / chartPalette），
           切 data-theme 不会让它自动重读 —— 结果就是「外壳已经变浅绿、
           图表里还是深黑」，一块屏上两套配色，看起来像两个系统拼的。
           rethemeCharts() 本来就有（切明暗时在用），这里只是把它也挂到 data-theme 上。
           用 MutationObserver 而不是在切换函数里调用：主题可能由
           _theme_boot.html、工具栏、甚至外部脚本改，监听属性是唯一收口的地方。
           ⚠ 必须判存在性：冒烟测试在 **Node 环境**里跑这个 init（用最小 DOM 桩），
             Node 没有 MutationObserver —— 直接 new 会抛 "MutationObserver is not defined"，
             整个 init 中断，连带"深链能进对应页"那几条断言全红。
             这类错误看起来像"深链坏了"，其实是初始化挂了，很容易查错方向。 */
        if (typeof MutationObserver !== "undefined") {
          new MutationObserver(() => this.rethemeCharts())
            .observe(document.documentElement,
                     { attributes: true, attributeFilter: ["data-theme"] });
        }
        this.initDensity();
        this.initPanelSize();
        /* 菜单折叠状态：同步读 localStorage，必须在 loadNav 之前（loadNav 会剪掉
           已不存在的组名）。 */
        this.initNavCollapsed();
        /* 图表 resize：ECharts 在容器尺寸变化后不会自己重排，
           必须显式 resize（拖侧边栏、切换分屏、浏览器缩放都会变）。
           用 rAF 合并，避免拖拽过程中每帧都触发重排。 */
        window.addEventListener("resize", () => {
          if (this._chartResize) cancelAnimationFrame(this._chartResize);
          this._chartResize = requestAnimationFrame(() => this.refreshCharts());
        });
        /* Esc 关资产抽屉（2026-10-28）。挂在 **document 的捕获阶段**，理由是实测出来的：
           · 冒泡阶段会被别人先吃掉 —— 画布那边（twin_workbench.js）有
             `document.addEventListener("keydown", onEscape)`，全屏预览开着时
             Esc 是"退出全屏"；同一层里谁先注册谁先跑，行为随加载顺序变。
           · 捕获阶段我们先判断"抽屉开着吗"，开着就 close + stopPropagation，
             Esc 只关最上面那一层（抽屉是最上层），不会顺带把全屏预览也退了。
           只在抽屉开着时拦：其它时候这个监听什么都不做，不抢任何既有 Esc 行为。 */
        document.addEventListener("keydown", (e) => {
          if (e.key !== "Escape") return;
          if (this.view === "twin_assets" && this.twinAssetListOpen) {
            e.stopPropagation();
            this.closeAssetList();
          }
        }, true);
        this.me = await API.get(B + "/auth/me");
        await this.loadNav();
        await this.loadChoices();
        /* 待办徽标：首屏拉一次（菜单刚渲染出来），之后 60 秒一次。
           为什么 60 秒而不是 10 秒：这是"有多少活"的提示，不是实时看板；
           太频繁只会让侧边栏数字跳来跳去，反而干扰。 */
        this.refreshNavBadges();
        if (!this._navBadgeTimer) {
          this._navBadgeTimer = setInterval(() => this.refreshNavBadges(), 60000);
        }
        /* ---------- 解析 hash：`#pageId?no=<单据号>` ----------
           为什么要切 query：`menus.some(m => m.id === h)` 里的 h 如果直接是
           `"dispatches?no=WO-xxx"`，**永远匹配不到任何菜单项** → want 掉回
           "home"，症状是"带参数的链接一打开就跳回首页"，比不带参数更糟。
           所以 pageId 与 query 必须分开算，want 只用 pageId。
           `no` 是大屏（twin.js）抽屉里「编辑 ↗」带过来的单号：
           大屏那边的派工行已经链到 /app/#dispatches，补上这个参数才成真深链。
           URLSearchParams 只喂 query 部分，别喂整个 h（会把 pageId 当键）。 */
        /* 解析**统一走 parseHash**（全项目唯一实现）；片段从 href 取 ——
           init 阶段 location.hash 可能还是空串（代码里早有实测注释），
           而 href 里的 #... 一定在。这一步修的是"所有带 ? 的深链首次打开落首页"：
           以前 view 名是从整串 hash 里切出来的，一旦切分与读取时机不对，
           `products?id=15` 会被当成页面名 → 查不到 → 回 home。 */
        const frag = parseHash(currentFragment());
        const pageId = frag.view;
        const qs = frag.raw.indexOf("?") < 0
          ? "" : frag.raw.slice(frag.raw.indexOf("?") + 1);
        const deepNo = frag.no;
        const deepId = frag.id;
        if (deepId && pageId === "products") this._pendingProductId = Number(deepId);
        /* workshop 参数要在**进入视图之前**就校验掉：
           team-lead 实测到"列表回退到全部、但地址栏仍挂着 ?workshop=nosuch"——
           只把校验放在 loadView 里会漏（先后顺序一变就漏）。
           合法值这里不写 filters：loadView 里的 syncDispatchWorkshopFromHash 会统一设，
           **一处写状态**，避免两处各写一次。 */
        if (pageId === "dispatches") {
          let deepWs = "";
          try { deepWs = new URLSearchParams(qs).get("workshop") || ""; } catch (e) { deepWs = ""; }
          if (deepWs) {
            /* 同上：枚举还没到就**不清参数**（保留），等就绪后由
               revalidateDispatchWorkshop() 再判一次。 */
            const wsList = this.choices.workshops || [];
            const wsKnown = wsList.some((w) => String(w.value) === deepWs);
            if (wsList.length > 0 && !wsKnown) this.resetDispatchWorkshopParam(deepWs);
          }
        }
        /* 隐藏子页（如 dict-items）不在菜单里：直接刷新 / 分享链接进来时，
           退回它的父页（writeAs）—— 否则会打开一个"没有父字典"的字典项列表，
           在那一页点新增必然 400。 */
        const resolved = this.resolveWantedView(pageId, this.me.menus);
        /* 菜单没就绪导致的"暂定结论"要记下来：菜单到齐后必须**重新判一次**，
           否则要么停在 home（带参深链的现状），要么把真没权限的页面放行。 */
        if (resolved.pendingMenuCheck) this._menuPendingHash = true;
        let want = resolved.want;
        /* fallback **不许静默**：跳回首页的同时说一句为什么。
           静默 fallback 会让"没权限"和"链接写错了"看起来一模一样 ——
           而本项目已经因为"两种进入方式结果不同"吃过三次亏。 */
        if (resolved.fallback) {
          this.toastMsg("「" + pageId + "」不在你的菜单里（或页面不存在），已回到首页", "warn");
        }
        if (want === "home" && pageId && PAGES[pageId] && PAGES[pageId].writeAs) {
          want = PAGES[pageId].writeAs;
        }
        /* 外链型菜单（数字孪生大屏）：书签 / 手改地址 / 刷新落在 #twin 上时，
           直接整页转过去。不转的话 view 会停在一个"没有 PAGES 视图"的 id 上，
           渲染出来是一块空白内容区（用户只会觉得页面坏了）。
           用 replace 而不是 assign：返回键不该在"空白 SPA"和"大屏"之间反复弹。 */
        if (PAGES[want] && PAGES[want].href) {
          this.bootLoading = false;
          window.location.replace(PAGES[want].href);
          return;
        }
        this.view = want;
        if (want === "orders") this.filters = new URLSearchParams(qs).get("overdue") === "1" ? {overdue:"1"} : {};
        /* 刷新 / 分享链接直接落在某页时，这一页也要出现在页签栏里 ——
           否则会出现"正在看采购入库，页签栏却没有它"的错位。 */
        this.openTab(want);
        /* 从分享链接/刷新进来时，当前页所在的分组必须是展开的 ——
           否则高亮的菜单项藏在一个收起的组里，用户只会看到"菜单少了一项"。 */
        this.expandNavGroupForView(want);
        await this.loadView();
        if (this._pendingProductId != null) {
          const pid = this._pendingProductId;
          this._pendingProductId = null;
          await this.openProductDetail(pid);
        }
        /* ⚠ 深链兜底：实测 `init()` 执行时 `location.hash` **是空字符串**（组件状态埋点
           抓到 hash:"", pageId:""），浏览器把 `#products` 补上是在这之后 —— 所以
           "启动时读一次 hash"注定读不到。改成**监听 hashchange**：片段什么时候到位、
           什么时候补一次跳转；同时顺带支持浏览器前进/后退。
           为什么之前没有：原实现只依赖"启动时读一次"，而初次加载不会触发 hashchange 的
           假设是错的 —— 片段可能是**加载后被写入**的。 */
        if (!this._hashBound) {
          this._hashBound = true;
          window.addEventListener("hashchange", () => this.onHashChange());
        }
        /* **启动时强制解析一次当前 hash**（不看 hashchange 有没有触发）。
           为什么必须有这一步：首次加载时浏览器**不会**为"URL 里本来就有的片段"
           触发 hashchange；而 init 里那次解析可能读到空 hash
           （实测：init 阶段 location.hash 为空，片段在之后才可读）。
           两者叠加的结果就是：首次带 query 打开 `#dispatches?workshop=bag` 时
           view 停在 home —— 页面根本没进派工单视图，树当然不在（连 .disp-grid 都没有）。
           放在这里而不是更早：onHashChange 需要 me.menus（resolveWantedView）与
           已绑定的监听；且它内部有 `_lastHashId` 去重，重复调用无副作用。 */
        if (currentFragment()) this.onHashChange(currentFragment());
        /* 片段可能**晚于 init 可读**（代码里早有实测注释）：load 之后再补一次。
           幂等：onHashChange 有 _lastHashId 去重，同一串只处理一次。 */
        if (!this._hashLoadBound) {
          this._hashLoadBound = true;
          window.addEventListener("load", () => {
            if (currentFragment()) this.onHashChange(currentFragment());
          });
        }
        /* 参数消费完就清掉 hash 里的 query：
           不清的话切页后按浏览器返回会**再解析一次**、又定位一次。
           用 history.replaceState 而不是 location.replace —— 后者会重载整页。 */
        if (deepNo) {
          await this.applyDeepLink(want, deepNo);
          try {
            history.replaceState(null, "", "#" + want);
          } catch (e) { /* 沙箱/隐私模式下可能不支持，忽略 */ }
        }
      } catch (e) {
        // 启动失败必须给一块可读的错误面板，而不是白屏
        this.bootError = this.failMsg(e) || "初始化失败";
      } finally {
        this.bootLoading = false;
        if (this.view === "home" && !this.bootError && !this.listError) {
          this.$nextTick(() => this.renderReportHeatmap());
        }
      }
    },

    /* ---------- 深链定位（`#pageId?no=<单据号>`） ----------
       行为约定（与大屏那边对齐）：
         · 命中：切到该页 → 高亮那一行并滚到视野中间；
         · 找不到：**静默忽略**，退化成"只落在列表页"。
           不允许弹错、也不允许筛出一个空列表 —— 大屏可能链到一张刚被删的单，
           弹错会让人以为系统坏了。
       为什么要先看当前页、再问后端：
         · 当前页里有（最常见：用户就是从这一页复制出去的）→ 0 请求，直接高亮；
         · 当前页没有（比如该单在第 3 页）→ 用后端已有的 `kw` 单号搜索再找一次。
           两条路的判据都是**单号完全相等**，不是包含匹配 —— kw 是 icontains，
           用包含匹配会把 WO-...-011 认成 WO-...-01。 */
    async applyDeepLink(pageId, no) {
      /* 深链只用「单号」定位，所以每页必须声明"哪个字段是它的单号"。
         新增一页只是往这张表里加一行 —— 判据仍只有一处，不会出现
         "工单页能深链、工艺路线页跳过去只是打开列表"这种半截功能。 */
      const NO_PROP = {
        workorders: "wo_no",
        dispatches: "dispatch_no",
        /* 2026-10-19 新增：排产的"缺工时"要能一键跳到那条工艺路线去补
           （标准工时挂在 ProcessStep 上，改工单是补不出来的） */
        routes: "code",
        /* 排产的"缺交期"要能跳到销售订单 —— 交期是订单的属性，
           工单只是继承，改工单改不出交期。 */
        orders: "order_no",
      };
      const prop = NO_PROP[pageId];
      if (!prop || !no) return;
      const exact = (list) => (list || []).find(
        (r) => String(r[prop] || "") === String(no));
      let hit = exact(this.rows);
      if (!hit) {
        /* 后端按单号搜（work-orders 的 kw 是 wo_no__icontains，
           dispatches 的是 dispatch_no__icontains，两个页面都支持） */
        const prevKw = this.kw;
        this.kw = String(no);
        this.page = 1;
        await this.loadList();
        hit = exact(this.rows);
        if (!hit) {
          /* 没找到：把筛选恢复原样，静默退化。不恢复的话用户会看到
             一个"搜了某个不存在的单号"的空列表，比什么都不做更困惑。 */
          this.kw = prevKw;
          await this.loadList();
          return;
        }
      }
      hit.deepLink = true;
      this.hlRow = hit;
      /* 滚到视野中间：命中行可能在第 15 行，不滚等于没定位。
         $nextTick 等 x-for 把 class 渲上去再滚。 */
      const tick = this.$nextTick || ((fn) => setTimeout(fn, 0));
      tick(() => {
        try {
          const el = document.querySelector(".tbl tr.is-deeplink-hit");
          if (el && el.scrollIntoView) {
            el.scrollIntoView({ block: "center", behavior: "smooth" });
          }
        } catch (e) { /* 老浏览器不支持 options，忽略 */ }
      });
      this.setNotice("已定位到单据 " + no, "ok");
    },
    /* 模板用：这一行是不是深链命中的那行 */
    isDeepHit(row) {
      return !!(row && row.deepLink && this.hlRow
                && String(row.id) === String(this.hlRow.id));
    },

    /* ---------- 主题初始化 ---------- */
    initTheme() {
      /* 2026-10-23：配色方案从「6 套自定义主色」换成 **DaisyUI 的 7 套主题**。
         为什么换：原来主色由本文件往 :root 写内联 --accent 来控制，
         而换肤后 --accent 已经交给 DaisyUI 主题（--dz-primary）——
         两条路径同时存在就是用户看到的"一半一半、像拼的"。
         现在只保留一条路径：<html data-theme="...">，由 daisy_themes.css 决定全站配色。

         色点 c 取各主题自己的 --dz-primary（值见 daisy_themes.css），
         让弹层里的小圆点就是"这套主题做主色长什么样"。 */
      let mode = "dark";
      try { mode = localStorage.getItem("mesMode") || "dark"; } catch (_) {}
      this.applyMode(mode);
      this.bindSystemTheme();
      /* 配色：只认显式选过的；没选过就不加 data-accent，直接用主题自己的 primary */
      let accent = null;
      try { accent = localStorage.getItem("mesAccent"); } catch (e) { /* 忽略 */ }
      if (accent) {
        this.pal = accent;
        document.documentElement.setAttribute("data-accent", accent);
      }
      /* 当前生效的主题：显式选过就用它，否则跟随明暗 —— 这个值已经由
         _theme_boot.html 在首帧写进 data-theme 了，这里只是把弹层的选中态对上。
         ⚠ **不在这里写 localStorage**：默认态要继续跟随暗/亮按钮。
           一旦默认就写了 mesDaisyTheme，_theme_boot 的监听器会认为"用户已显式选择"
           而不再跟随明暗 —— 表现是"日/夜按钮按了没反应"。 */
    },

    /* 行高：紧凑模式方便车间触屏点选，宽松模式适合坐办公室看数 */
    initDensity() {
      try {
        this.dense = localStorage.getItem("mesRowDense") === "1";
      } catch (e) { this.dense = false; }
    },
    setDense(v) {
      this.dense = !!v;
      try { localStorage.setItem("mesRowDense", this.dense ? "1" : "0"); } catch (e) {}
    },

    /* =====================================================================
       列表多选（对齐 unfold / Django admin 的 changelist 习惯）
       ---------------------------------------------------------------------
       用 { "<id>": true } 而不是数组：
         Alpine 3 用 Proxy 追踪属性读写，对象增删 key 与数组 push/splice 都能追踪；
         但"这行选没选"是每帧每行都要问一次的判断，对象按 key 查是 O(1)，
         数组 includes 是 O(n)（20 行 × 每次重渲染 = 400 次比较）。
       按 id 存而不是按行对象存：
         刷新 / 翻页后 rows 会换成全新的对象，按引用存会全部失配。
         按 id 存才有"选择跟着单据走"的语义。
       但**换页就清空**（见 loadList）：
         表头那个全选框的语义是"全选本页"，不是"全选查询结果"。
         允许跨页累积的话，用户看到的是 20 行、实际提交 137 行，
         这是批量误操作最常见的来源。宁可少一个跨页能力，不要多一个误解。
       ===================================================================== */
    selIds: {},
    subBusy: false,

    get selPageIds() { return (this.rows || []).map((r) => String(r.id)); },
    selHas(row) { return !!(row && this.selIds[String(row.id)]); },
    /* 只数**当前页**的选中项：selIds 里若残留了不在本页的 id（理论上不会，
       但 rows 被别处改动时可能），计数会大于可见行数，
       于是"已选 3 项"但屏幕上只勾了 1 个 —— 这种对不上的数字最难解释。 */
    get selCount() {
      const ids = this.selPageIds;
      return ids.filter((id) => !!this.selIds[id]).length;
    },
    get selAllOn() {
      const ids = this.selPageIds;
      return ids.length > 0 && ids.every((id) => !!this.selIds[id]);
    },
    /* 部分选中：全选框要画成"横杠"而不是"空"。
       空态和部分态长得一样的话，用户点一下以为"全选"，其实是"取消"（或反过来）。 */
    get selIndet() { return this.selCount > 0 && !this.selAllOn; },

    selToggle(row) {
      if (!row) return;
      const k = String(row.id);
      /* 换引用而不是原地 delete：原地改也能被 Proxy 追踪，但换引用能保证
         即使某天换成非 Proxy 的实现（或 Alpine 版本变化）也一定重渲染。 */
      const next = Object.assign({}, this.selIds);
      if (next[k]) delete next[k]; else next[k] = true;
      this.selIds = next;
    },
    selToggleAll() {
      const ids = this.selPageIds;
      if (!ids.length) return;
      if (this.selAllOn) { this.selIds = {}; return; }
      const next = {};
      ids.forEach((id) => { next[id] = true; });
      this.selIds = next;
    },
    selClear() { this.selIds = {}; },

    /* ---------- 子表一键展开 / 收起 ----------
       只对 hasSubRows 的页面（生产工单）有意义，其它页按钮不出现。
       "全部收起"要求**所有**行都展开才判成已全开，否则按钮文案会在
       "全部展开"和"全部收起"之间反复横跳（展开一半时两个都不对）。 */
    get subAllOpen() {
      const rs = (this.rows || []).filter((r) => this.woSubState(r));
      return rs.length > 0 && rs.every((r) => this.isWoExpanded(r));
    },
    async subToggleAll() {
      if (!this.hasSubRows || this.subBusy) return;
      const rows = (this.rows || []).slice();
      if (!rows.length) return;
      this.subBusy = true;
      try {
        if (this.subAllOpen) {
          rows.forEach((r) => {
            const k = this._subKey(r);
            const st = this.woSub[k];
            if (st && st.open) {
              this.woSub[k] = Object.assign({}, st, { open: false, loading: false });
            }
          });
          return;
        }
        /* 分批 5 个：一页 20 行全并发的 20 个请求会在 SQLite 上互相排队，
           比 4 批还慢，而且半途失败时现场是一堆加载中的转圈，看不出进度。 */
        for (let i = 0; i < rows.length; i += 5) {
          const batch = rows.slice(i, i + 5).filter((r) => !this.isWoExpanded(r));
          await Promise.all(batch.map((r) => this.loadWoSub(r)));
        }
      } finally {
        this.subBusy = false;
      }
    },

    get tblCls() {
      /* cols-fixed：用户拖过列宽 -> 切 fixed 布局，宽度按像素生效；
         cols-drag：拖动中禁止选中文本（否则会选出一整片表头文字）。 */
      return "tbl " + (this.dense ? "dense" : "loose") +
        (this.colsFixed ? " cols-fixed" : "") +
        (this.colDragging ? " cols-drag" : "");
    },

    /* =====================================================================
       用户可调尺寸
       ---------------------------------------------------------------------
       三个对象（列宽 / 追溯抽屉 / 表单弹窗）共用同一套交互契约：
         拖动 -> 立即生效 + 松手存 localStorage；双击手柄 -> 回默认自适应。
       为什么默认都自适应：自适应永远"不会错得太离谱"，而一个猜出来的固定值
       （520px 弹窗、110px 列）总有一半场景是错的。用户的调整是**增量修正**，
       不是从零开始配置。
       ===================================================================== */

    /* 启动时读一次：只读 localStorage，不碰 DOM */
    initPanelSize() {
      this.colW = {};
      this.traceW = this._numOr0(lsGet(TRACE_W_KEY));
      this.modalW = this._numOr0(lsGet(MODAL_W_KEY));
      this.modalH = this._numOr0(lsGet(MODAL_H_KEY));
      /* 排产弹窗：尺寸/位移都可能来自一块**更小的屏幕**（换显示器、
         笔记本合盖后接回小屏）。所以恢复时按当前视口夹一次 ——
         不夹的话弹窗可能一打开就在屏幕外面，用户只会说"弹窗没了"。 */
      const d = this.schedDlg;
      d.w = clampNum(this._numOr0(lsGet(SCHED_W_KEY)), 0,
                     Math.round(vw() * 0.96));
      d.h = clampNum(this._numOr0(lsGet(SCHED_H_KEY)), 0,
                     Math.round(vh() * 0.92));
      d.x = clampNum(this._numOr0Signed(lsGet(SCHED_X_KEY)),
                     -Math.round(vw() * 0.4), Math.round(vw() * 0.4));
      d.y = clampNum(this._numOr0Signed(lsGet(SCHED_Y_KEY)),
                     -Math.round(vh() * 0.4), Math.round(vh() * 0.4));
    },
    _numOr0(v) {
      const n = parseFloat(v);
      return isFinite(n) && n > 0 ? Math.round(n) : 0;
    },
    /* 位移可以是负数（往左上挪），所以不能复用 _numOr0 的 ">0" 过滤 */
    _numOr0Signed(v) {
      const n = parseFloat(v);
      return isFinite(n) ? Math.round(n) : 0;
    },

    /* ---------- 列宽：按页面持久化 ---------- */
    colWKey(view) { return COLW_KEY_PREFIX + (view || this.view); },

    /* ---------- 列顺序：按用户存服务端（2026-10-19） ----------
       用户原话："顺序是个人操作系统，应该存在服务端，跟着账号走。"
       所以它和列宽不同：列宽存 localStorage（设备本地偏好），
       列顺序存服务端（跟着账号，换电脑也在）。 */

    /* 当前页的列，按用户保存的顺序排好。
       补全规则（版本升级时最关键）：
         · 服务端顺序里有、代码里已删的列 → 丢掉（否则会渲染不存在的 prop）
         · 代码里有、服务端顺序里没有的列 → **追加到末尾**
       第二条不能省：老用户存过顺序 → 某天代码新加一列 → 那列永远不显示，
       而界面上没有任何提示（"功能在、入口不在"这类 bug 项目里出过多次）。
       追加到末尾而不是插回原位：插回原位要记"它原本在哪"，
       而位置本身就是用户没表过态的东西，末尾是可预期且最容易发现的。 */
    get colsOrdered() {
      const cols = (this.cfg && this.cfg.cols) || [];
      const saved = (this.colOrder && this.colOrder[this.view]) || [];
      if (!saved.length) return cols;
      const byProp = {};
      cols.forEach((c) => { byProp[c.prop] = c; });
      const out = [];
      saved.forEach((p) => {
        if (byProp[p]) { out.push(byProp[p]); delete byProp[p]; }
      });
      cols.forEach((c) => { if (byProp[c.prop]) out.push(c); });
      return out;
    },

    /* 取本页保存的列顺序。取不到就保持代码顺序 —— 不阻塞页面。 */
    async loadColOrder() {
      if (!this.cfg || !this.view) return;
      if (this.colOrder && this.colOrder[this.view]) return;
      try {
        const d = await API.get(
          B + "/common/table-pref/?view=" + encodeURIComponent(this.view));
        const order = (d && d.col_order) || [];
        if (order.length) {
          this.colOrder = Object.assign({}, this.colOrder, { [this.view]: order });
        }
      } catch (e) { /* 取不到就用代码顺序；列顺序不该阻塞页面 */ }
    },

    /* 把 fromProp 那列移到 toProp 的位置，并保存到服务端。
       提交**完整的 prop 数组**而不是 "from/to 两个下标"：
       两个请求并发时下标会互相覆盖，而完整顺序至少结果确定
       （与项目里"工序 reorder 提交完整 id 列表"是同一条纪律）。 */
    async colMoveTo(fromProp, toProp) {
      if (!fromProp || !toProp || fromProp === toProp) return;
      const cols = this.colsOrdered.slice();
      const from = cols.findIndex((c) => c.prop === fromProp);
      const to = cols.findIndex((c) => c.prop === toProp);
      if (from < 0 || to < 0) return;
      const moved = cols.splice(from, 1)[0];
      cols.splice(to, 0, moved);
      const order = cols.map((c) => c.prop);
      /* 先改本地再发请求：用户刚松手就该看到列换位了 */
      this.colOrder = Object.assign({}, this.colOrder, { [this.view]: order });
      try {
        await API.put(B + "/common/table-pref/",
                      { view: this.view, col_order: order });
      } catch (e) {
        /* 保存失败**不回滚**本地顺序（回滚会让人以为"没拖动"），
           但必须说出来 —— 否则下次刷新顺序变回去，而那时没人记得是保存失败。 */
        this.toastMsg("列顺序保存失败（本次仅当前页面生效）：" +
                      (this.failMsg(e) || ""), "warn");
      }
    },
    get hasColW() { return Object.keys(this.colW || {}).length > 0; },
    /* 有用户保存过的列宽、**且覆盖了当前所有列**，才切 fixed。否则保持 auto。

    ⚠ 这里第二个条件（every）是 2026-10-19 修的一个真实 bug，别再改回只看 hasColW：

    `colW` 存在 localStorage 里，是用户**上一次拖列宽那个版本**的列宽快照。
    而 `cfg.cols` 是代码里的常量，会随版本增删 —— 本轮就新加了「检验方式」列。
    一旦 cols 比 colW 多一列，`tblStyle` 里 `this.colW[c.prop] || 0` 把新列算成
    **0 宽**，切到 `table-layout: fixed` 后浏览器就真把它压成 0：
      · 表头文字不可见 → 用户看到的是「第 4 列派工状态没有列名」；
      · 该列在视觉上消失 → 后面每一列**左移一格**，点「派工状态」实际点在
        「计划产量」上，弹出计划产量的就地编辑框（"点错列改错数"）。
    两个症状出自同一个 0 宽列，而界面上完全不报错。

    为什么不给缺失的列补一个默认宽度：补多少都是猜，猜大了整表又要横向滚动，
    猜小了表头断行。而且用户的旧快照本来就与当前列集合对不上，**强行沿用
    只会把错误延续下去**。整体退回自适应（内容重新分配宽度），用户重新拖一次
    即可 —— 代价远小于"点错列改错数"。

    补齐后要恢复用户的旧列宽？不需要：他拖一次 new 的 colW 就完整了。 */
    get colsFixed() {
      if (!this.hasColW) return false;
      const cols = (this.cfg && this.cfg.cols) || [];
      if (!cols.length) return false;
      return cols.every((c) => !!this.colW[c.prop]);
    },
    /* 切页 / 刷新 / 换页后恢复该页的列宽。
       每页独立存：产品档案调宽了"产品名称"，不该影响工单列表。

       **两级来源（2026-10-19 用户要求"列宽也跟账号走"）**：
         ① 先读 localStorage —— 同步、立刻可用，避免表头先按默认宽度画一遍
            再跳成用户宽度（那一下闪烁很难看）；
         ② 再异步拉服务端 —— 拉到了**以服务端为准**并回写本地缓存。
       为什么要留本地这一层：接口失败/断网时列宽不该突然全变默认；
       而且它是"同机同页"的最快路径。两份数据冲突时服务端赢（跟账号走是本意）。

       为什么把本地校验重复写了两遍（下面两个 forEach 长得一样）：
       两处都要 `>= COL_MIN_W` 过滤。抽一个 `_normColW(obj)` 更 DRY，
       但那段逻辑只有 6 行且与"脏数据保护"的注释强绑定，抽出去反而让
       两处调用都要跳一次才能看懂。这里选择重复一次换可读性。 */
    async loadColW() {
      let local = {};
      try {
        const raw = lsGet(this.colWKey());
        const o = raw ? JSON.parse(raw) : null;
        if (o && typeof o === "object") {
          Object.keys(o).forEach((k) => {
            const n = this._numOr0(o[k]);
            /* 小于下限的值不认：可能是旧版本写进去的脏数据，
               认了会让某一列缩成一条缝，用户只会觉得"表坏了" */
            if (n >= COL_MIN_W) local[k] = n;
          });
        }
      } catch (e) { local = {}; }
      this.colW = local;

      /* 服务端（跟账号走）。失败就用本地，不 toast —— 列宽取不到不是错误，
         顶多是"这台机器上的宽度"，没必要打断用户。 */
      try {
        const d = await API.get(
          B + "/common/table-pref/?view=" + encodeURIComponent(this.view));
        const o = d && d.col_width;
        if (o && typeof o === "object") {
          const w = {};
          Object.keys(o).forEach((k) => {
            const n = this._numOr0(o[k]);
            if (n >= COL_MIN_W) w[k] = n;
          });
          this.colW = w;
          lsSet(this.colWKey(), JSON.stringify(w));
        }
      } catch (e) { /* 用本地缓存 */ }
    },
    /* 保存列宽：本地 + 服务端**都写**。
       本地是"下次秒开"，服务端是"换电脑也在"（用户原话"列宽也跟账号走"）。
       服务端写失败要 toast：否则用户以为存上了，下次换机发现全变默认，
       而那时没人记得是保存失败（与列顺序同一条纪律）。 */
    saveColW() {
      const payload = this.colW || {};
      lsSet(this.colWKey(), JSON.stringify(payload));
      /* 空对象 = 恢复自适应：PUT 空 dict 让后端清掉这一项
         （若 col_order 也为空，后端会把整行删掉） */
      API.put(B + "/common/table-pref/", { view: this.view, col_width: payload })
        .catch((e) => this.toastMsg(
          "列宽保存失败（本次仅本机生效）：" + (this.failMsg(e) || ""), "warn"));
    },
    /* 表头单元格：没有用户宽度时只给 min-width（内容自适应，但不会被挤没） */
    thStyle(c) {
      const w = c && this.colW ? this.colW[c.prop] : 0;
      if (w) return "width:" + w + "px;min-width:" + w + "px";
      /* tight（短内容列）：宽度交给浏览器压到 min-content，见 cellCls 的注释 */
      if (c && c.tight) return "width:1%;min-width:0;white-space:nowrap";
      /* minW：长内容列的**自适应下限**。
         2026-10-19 用户实测：派工单页【派工单号】【工单号】两列文字重叠。
         根因是全局下限 COL_MIN_W=60px 对 `WO-20261019-0012-03`（19 个字符）
         远远不够 —— 切到 table-layout:fixed 后浏览器老老实实把列压到 60px，
         而 td 默认 overflow:visible，文字就叠到隔壁列上（看起来像两列并成一条）。
         给这类列在配置里写 minW 就能把下限抬到"够放一个单号"。
         为什么不统一把 COL_MIN_W 提到 140：那会让所有页面的所有列都变宽，
         "状态""班组"这类两字列会白占 140px（本次刚为消除横向滚动条做了 tight）。 */
      return "min-width:" + ((c && c.minW) || COL_MIN_W) + "px";
    },
    /* table 总宽 = 各列宽度之和。
       fixed 布局下如果仍写 width:100%，浏览器会把列按比例拉回容器宽度，
       用户拖出来的宽度看起来"没生效"。所以这里显式给总宽：
         · 总宽 < 容器 -> min-width:100% 兜底铺满（不留一块空白）；
         · 总宽 > 容器 -> 由 .tbl-wrap 横向滚动（该滚就滚，不压缩内容）。
       选择列 / twisty 列不是 cfg.cols 里的列（它们由模板固定渲染），
       但同样占宽度，必须记进总宽 —— 见 FIXED_SEL_W / FIXED_TW_W 的注释。 */
    get tblStyle() {
      if (!this.colsFixed) return "";
      /* 2026-10-19：行首 twisty 独立列已删除（三角并入工单号单元格），
         所以**不再**加 FIXED_TW_W —— 加了会让总宽比实际多 26px，
         fixed 布局下浏览器按这个多出来的宽度分配，右侧会平白多一条空白
         （看起来像"最后一列后面还有东西"）。 */
      let sum = FIXED_SEL_W;
      /* 兜底用 COL_MIN_W 而不是 0：`colsFixed` 已经保证 colW 覆盖所有列，
         所以走到这里理论上不会缺。但"理论上不会"正是上一版 0 宽列 bug 的
         成因 —— 留一个下限，即使将来谁放宽了 colsFixed 的判据，也不会再
         出现一列被压成 0（表头消失 + 后面列左移一格）。 */
      ((this.cfg && this.cfg.cols) || []).forEach((c) => {
        sum += this.colW[c.prop] || COL_MIN_W;
      });
      if (this.showActionCol) sum += (this.colW.acts || 170);
      /* 一列宽度都没量到（cols 全空）时返回空串，退回自适应 —— 
         给一个只有 62px 的固定宽会让整表塌成一条缝。 */
      const hasCols = ((this.cfg && this.cfg.cols) || [])
        .some((c) => !!this.colW[c.prop]);
      return hasCols ? "width:" + sum + "px;min-width:100%" : "";
    },
    /* 量出表头当前的像素宽。
       ⚠ 绝不能按"第 i 个 th -> cols[i]"来对应。表头最前面还有两列基础设施
       单元格（选择列 .sel-th / 行首 twisty .tw-th），操作列在最后：
           [sel-th] [tw-th] [cols...] [acts-th]
       按序号量会把 36px 的选择列记成"工单号"的宽度、把 26px 的 twisty
       记成"来源订单"的宽度，后面每一列的宽度都错位两格 —— 切到
       table-layout:fixed 后前几列被压成一条缝、文字互相重叠
       （2026-10-19 用户实测截图就是这个，拖动一次立刻复现）。
       所以改成按 **data-col 身份**对应，彻底不依赖列顺序：
       以后再加钩子列也不会把这件事悄悄弄坏。 */
    _colMeasure(th) {
      const out = {};
      const row = th && th.parentElement;
      if (!row) return out;
      const cells = [];
      for (let i = 0; i < row.children.length; i++) {
        const n = row.children[i];
        if (n && n.tagName === "TH") cells.push(n);
      }
      const measured = {};
      cells.forEach((cell) => {
        const key = cell.getAttribute("data-col");
        if (!key) return;               /* 没有身份标记的 th 不参与列宽（如 twisty 表头） */
        const px = cell.offsetWidth || cell.clientWidth || 0;
        if (px) measured[key] = Math.round(px);
      });
      /* 只回传 cfg.cols 里真实存在的列；操作列存成 acts
         （它不是 PAGES 里的列，由 rowActions 动态生成，但 fixed 布局下也要占位，
         否则切 fixed 时操作列会从实际宽度 229px 缩回 170px，按钮被挤出去）。
         仍然跟着 showActionCol 走：操作列隐藏时它的 th 是 display:none、
         offsetWidth 为 0，本来也量不到 —— 这一句是把这个前提写明。 */
      ((this.cfg && this.cfg.cols) || []).forEach((c) => {
        if (measured[c.prop]) out[c.prop] = measured[c.prop];
      });
      if (this.showActionCol && measured.__acts) out.acts = measured.__acts;
      return out;
    },
    /* 开始拖某列：
       1) 先把**所有列**此刻的像素宽量下来冻结（不冻结的话，切到 fixed 的
          那一瞬间浏览器会重排，整表"跳一下"，用户会以为拖错了列）；
       2) 再挂 window 上的 mousemove/mouseup —— 鼠标移出表头也继续拖。 */
    colDragStart(ev, c, th) {
      if (!c || !ev) return;
      if (ev.preventDefault) ev.preventDefault();
      const w = this._colMeasure(th);
      const startW = w[c.prop] || (th && th.offsetWidth) || 0;
      /* 量不到（如首次渲染未完成）就退回 120px：总比 0 宽好 */
      w[c.prop] = Math.round(startW || 120);
      this.colW = w;
      this.colDragging = true;
      this._colDrag = {
        prop: c.prop,
        startX: typeof ev.clientX === "number" ? ev.clientX : 0,
        startW: w[c.prop],
      };
      const mv = (e) => this.colDragMove(e);
      const up = () => this.colDragEnd();
      this._colDrag.mv = mv; this._colDrag.up = up;
      try {
        window.addEventListener("mousemove", mv);
        window.addEventListener("mouseup", up);
      } catch (e) { /* 无 window 的环境（离线测试）忽略 */ }
    },
    /* 键盘调列宽（←/→ 每次 16px）：表头手柄只有鼠标能拖的话，纯键盘用户
       就永远调不动列宽 —— 而"这列太窄看不清"恰恰是最需要调的场合。
       顺便把其余列一起冻结，避免 fixed 布局下只有一列有宽度、整表塌掉。 */
    colNudge(c, dx, th) {
      if (!c) return 0;
      const w = (this.colW && this.colW[c.prop])
        ? Object.assign({}, this.colW)
        : this._colMeasure(th);
      const cur = w[c.prop] || (th && th.offsetWidth) || 120;
      w[c.prop] = clampNum(Math.round(cur + dx), COL_MIN_W, vw() - 80);
      this.colW = w;
      this.saveColW();
      return w[c.prop];
    },
    colDragMove(ev) {
      const d = this._colDrag;
      if (!d || !d.prop) return 0;
      if (ev && ev.preventDefault) ev.preventDefault();
      const x = (ev && typeof ev.clientX === "number") ? ev.clientX : d.startX;
      /* 上限取"视口宽 - 80"：单列宽过整屏时，看到的就是一串空白，没有意义 */
      const w = clampNum(Math.round(d.startW + (x - d.startX)), COL_MIN_W, vw() - 80);
      this.colW = Object.assign({}, this.colW, { [d.prop]: w });
      return w;
    },
    colDragEnd() {
      const d = this._colDrag;
      if (d) {
        try {
          window.removeEventListener("mousemove", d.mv);
          window.removeEventListener("mouseup", d.up);
        } catch (e) { /* 同上 */ }
      }
      this._colDrag = null;
      if (this.colDragging) this.colDragging = false;
      if (this.hasColW) this.saveColW();
    },
    /* 双击手柄：只把这一列放回自适应（其它列保持用户设定） */
    colResetOne(c) {
      if (!c) return;
      const w = Object.assign({}, this.colW || {});
      delete w[c.prop];
      this.colW = w;
      if (Object.keys(w).length) this.saveColW(); else lsDel(this.colWKey());
    },
    /* 工具栏「重置列宽」：整页回到全自适应 */
    resetColW() {
      lsDel(this.colWKey());
      this.colW = {};
      this.toastMsg("已恢复列宽自适应", "ok");
    },


    /* ---------- 表单弹窗大小（拖右下角） ---------- */
    get modalStyle() {
      const s = [];
      if (this.modalW) s.push("width:" + this.modalW + "px");
      if (this.modalH) s.push("height:" + this.modalH + "px");
      return s.join(";");
    },
    modalDragStart(ev) {
      if (!ev) return;
      if (ev.preventDefault) ev.preventDefault();
      const box = ev.currentTarget && ev.currentTarget.parentElement;
      const rect = (box && box.getBoundingClientRect) ? box.getBoundingClientRect() : null;
      this._modalDrag = {
        startX: typeof ev.clientX === "number" ? ev.clientX : 0,
        startY: typeof ev.clientY === "number" ? ev.clientY : 0,
        startW: Math.round((rect && rect.width) || this.modalW || 480),
        startH: Math.round((rect && rect.height) || this.modalH || 420),
      };
      const mv = (e) => this.modalDragMove(e);
      const up = () => this.modalDragEnd();
      this._modalDrag.mv = mv; this._modalDrag.up = up;
      try {
        window.addEventListener("mousemove", mv);
        window.addEventListener("mouseup", up);
      } catch (e) { /* 忽略 */ }
    },
    modalDragMove(ev) {
      const d = this._modalDrag;
      if (!d) return;
      if (ev && ev.preventDefault) ev.preventDefault();
      const x = (ev && typeof ev.clientX === "number") ? ev.clientX : d.startX;
      const y = (ev && typeof ev.clientY === "number") ? ev.clientY : d.startY;
      /* 上限都留出视口边距：拖出屏幕外就再也抓不回来了，是最难自救的状态 */
      this.modalW = clampNum(Math.round(d.startW + (x - d.startX)),
                             MODAL_MIN_W, Math.round(vw() * 0.94));
      this.modalH = clampNum(Math.round(d.startH + (y - d.startY)),
                             MODAL_MIN_H, Math.round(vh() * 0.9));
    },
    modalDragEnd() {
      const d = this._modalDrag;
      if (d) {
        try {
          window.removeEventListener("mousemove", d.mv);
          window.removeEventListener("mouseup", d.up);
        } catch (e) { /* 忽略 */ }
      }
      this._modalDrag = null;
      if (this.modalW) lsSet(MODAL_W_KEY, String(this.modalW));
      if (this.modalH) lsSet(MODAL_H_KEY, String(this.modalH));
    },
    modalResetSize() {
      this.modalW = 0;
      this.modalH = 0;
      lsDel(MODAL_W_KEY);
      lsDel(MODAL_H_KEY);
    },


    applyPaletteVars(id) {
      /* 色值表在模块级 PALETTE_MAP（见文件头附近）：twin.js 有镜像，
         改表要同步那边，smoke 有断言盯着 */
      const c = PALETTE_MAP[id];
      if (!c) return;
      const r = document.documentElement.style;
      /* ⚠ 2026-10-23 换 DaisyUI 后**不再写 `--accent`**（原来第一行就是它）。
         原因：内联 style 的优先级高于任何 CSS 文件，写在这里会把
         daisy_bridge.css 里的 `--accent: var(--dz-primary)` 彻底压死 ——
         于是页面上出现「背景/卡片/文字是 DaisyUI 主题的、按钮和激活项还是旧配色」，
         看起来就是"一半一半、像拼的"。主色现在由 DaisyUI 主题统一提供。
         下面两个 --color-primary-* 仍保留：app.css 里还有极少数地方在读它们，
         等第 3 批把那些引用也迁到 --accent 之后再一起删。 */
      r.setProperty("--color-primary-500", c[1]);
      r.setProperty("--color-primary-400", c[2]);
      /* 品牌色变了，图表与画布也要跟着重新取色 */
      this.$nextTick(() => this.rethemeCharts());
    },

    /* PAGES 里声明了 `navGroup`、但后端 nav 没下发的页（如 WMS/WCS 新页），
       补进**同一份 navGroups**，并同步补进 me.menus ——
       两份一起补，才不会触发"两套菜单源漂移"（今天深链那个坑就是这么来的）。
       ⚠ 2026-11-11 B7 / P1-F：**只补后端白名单里确实有的页**。
         这些 key 早已在 dashboard/roles.py 的 MENUS 登记，"后端落地前的兜底"
         这个前提已消失。继续无条件注入，会让车间主任 / 仓管员 / 机台长
         各自凭空多出 6 个菜单（前端越权注入），而后端 nav 根本没下发它们。
         超管走 ALL_MENUS，menus 里天然全有，行为不变。 */
    injectNavPages() {
      const groups = this.navGroups || [];
      const menus = (this.me && this.me.menus) || [];
      const have = new Set(groups.reduce((a, g) => a.concat((g.items || []).map((i) => i.id)), []));
      Object.keys(PAGES).forEach((id) => {
        const p = PAGES[id];
        if (!p || !p.navGroup || have.has(id)) return;
        /* 白名单判据与 resolveWantedView() 同源：menus 里没有就不注入。
           ⚠ 必须放在下面「建组」之前，否则先造出空组再被过滤，
              41 节的「没有空组」断言会红。 */
        if (!menus.some((m) => m.id === id)) return;
        /* icon 也一起带上：不带的话侧边栏这一项只有文字、图标列是空的，
           和相邻菜单放一起看像"少画了一个图标"（后端 MENUS 下发时自带 icon，
           所以这条只影响"后端还没下发"的那段时间）。 */
        const item = { id: id, title: p.title, icon: p.icon, readonly: false };
        let g = groups.find((x) => x.title === p.navGroup);
        if (!g) { g = { title: p.navGroup, items: [] }; groups.push(g); }
        g.items.push(item);
        if (!menus.some((m) => m.id === id)) menus.push({ id: id, title: p.title, group: p.navGroup, readonly: false });
      });
      this.navGroups = groups;
      if (this.me) this.me.menus = menus;
    },

    /* ---- WCS 三档心跳 / 急停≠故障 的显示口径 ----
       心跳是**观察结果**，不是状态：后端明确不改 status，前端也不改。
       所以"在线但心跳超时"显示成「在线（心跳超时）」，而不是把状态改成离线。 */
    wcsBeatText(row) {
      const k = String((row && row.heartbeat_state) || "");
      if (k === "ok") return "正常";
      if (k === "timeout") return "超时";
      if (k === "never") return "尚未接通";     /* 新装未接通 ≠ 离线，不能报红 */
      return k || "—";
    },
    wcsBeatCls(row) {
      const k = String((row && row.heartbeat_state) || "");
      if (k === "ok") return "ok";
      if (k === "timeout") return "warn";       /* 观察结果用琥珀，不做红色告警 */
      return "mute";                            /* never / 未知：灰 */
    },
    /* 急停（人按的，要人复位）**必须与故障（设备坏的，要维修）分开**：
       两者处置不同、责任人不同，合并成一个"异常"现场就不知道该找谁。 */
    wcsStatusText(row) {
      const st = String((row && row.status) || "");
      const disp = (row && row.status_display) || st || "—";
      /* 只加"心跳超时"这一层组合信息，**不改状态本身** */
      if (row && row.heartbeat_state === "timeout" && st !== "offline") {
        return disp + "（心跳超时）";
      }
      if (row && row.heartbeat_state === "never") return disp + "（尚未接通）";
      return disp;
    },
    wcsStatusCls(row) {
      const st = String((row && row.status) || "");
      if (st === "estop") return "estop";       /* 急停：橙，与故障的红分开 */
      if (st === "fault") return "err";
      if (st === "offline") return "mute";
      if (st === "online" || st === "running") return "ok";
      return badgeCls((row && row.status_display) || st);
    },

    /* 两套菜单源（`/auth/me` 的 menus 与 `/auth/nav` 的 groups[].items）必须一致。
       判据：**比 id 集合，不比长度** —— 长度相等抓不到"换了一个不多不少"的漂移。 */
    menuIdSet(menus) {
      return (menus || []).map((m) => m && m.id).filter(Boolean).sort().join("|");
    },

    /* ================= 菜单配置（组内顺序 + 显示/隐藏） =================
       契约：GET/PUT /api/v1/common/menu-layout/，menus 是**该用户可见的全部菜单**
       （含被隐藏的）—— 否则隐藏了就再也显示不回来。
       ⚠ "接口 404" 与 "配置为空" 必须区分：前者是能力没上线，后者是还没配过。 */

    async loadMenuLayout(opts) {
      const st = this.menuLayout;
      const silent = !!(opts && opts.silent);
      if (!silent) st.loading = true;
      st.err = ""; st.notReady = false;
      try {
        const d = await API.get(B + "/common/menu-layout/");
        st.hidden = (d && d.hidden) || [];
        st.order = (d && d.order) || [];
        st.titles = (d && d.titles) || {};
        st.groupOrder = (d && d.group_order) || [];
        st.orderDirty = false;      /* 刚加载 = 还没动过 */
        st.groupOrderDirty = false;
        st.groups = this.buildMenuGroups((d && d.menus) || []);
        this.applyMenuLayout();
      } catch (e) {
        st.groups = [];
        const code = e && e.status;
        if (code === 404) {
          st.notReady = true;
          st.err = "菜单配置接口未就绪（GET /api/v1/common/menu-layout/ 返回 404）" +
                   "—— 后端还没上线这个能力，不是「你没有配置过」。";
        } else if (code === 403) {
          st.err = "只有超级管理员可以查看菜单配置";
        } else {
          st.err = this.failMsg(e) || "菜单配置加载失败";
        }
      } finally {
        /* 失败时保持**后端默认顺序**（不排序、不过滤），不要空白也不要闪全量 */
        this.applyMenuLayout();
        st.loading = false;
      }
    },

    /* 平铺 menus → 按 group 分组，并套上 order / hidden。
       order 只影响**组内**顺序；分组顺序由后端 roles.py 决定，这里不动。 */
    buildMenuGroups(menus) {
      const st = this.menuLayout;
      const order = st.order || [];
      const hidden = st.hidden || [];
      /* 未排项的兜底位置：用**后端给的原始顺序**（roles.py 的定义顺序），
         而不是 9999 + 标题字母序。
         为什么（2026-10-21 修）：order 为空（从未保存 / 点了「恢复默认」）时，
         所有项都是 9999，于是按标题 localeCompare 排 —— 拉丁字母开头的
         「TOC 大屏」会排到「仓库大屏」前面，看起来就像"顺序乱了"。
         而"恢复默认"的语义应该是**回到 roles.py 的顺序**。
         ⚠ 已有 order 时，新菜单仍然落在末尾（100000+ 一定大于任何已排下标）——
         这是用户拍板的规则：新增菜单默认在末尾，要挪去【菜单配置】。 */
      const rawIdx = {};
      (menus || []).forEach((m, i) => { if (m && m.id) rawIdx[String(m.id)] = i; });
      const idx = (k) => {
        const i = order.indexOf(k);
        if (i >= 0) return i;
        const r = rawIdx[k];
        return 100000 + (typeof r === "number" ? r : 9999);
      };
      const byGroup = {};
      const byGroupDisplay = {};   /* 分组原名 → 后端给的显示名（可能已改名） */
      (menus || []).forEach((m) => {
        /* ⚠ 接口字段是 **id**，不是 key（team-lead 的契约写成了 key，后端实现是 id）。
           这里把 id 映射成内部的 key，**边界只此一处**；内部（模板 / hidden / order）
           统一用 key，`applyMenuLayout` 比较的也是 navGroups 项的 id —— 两边都是"页面标识"，
           只是名字不同。
           上一版写成 `if (!m || !m.key) return;` → 24 个菜单全被跳过 →
           groups 为空 → 页面显示"没有可配置的菜单（该账号没有任何菜单权限）"，
           而用户其实有 24 个菜单：**这句话是误导性的**。 */
        if (!m || !m.id) return;
        /* 分组键用 **group_key（原名）**，显示名用 group（可能已被改名）。
           用 group 当键会出两个错：① 改了组名之后，覆盖表和 group_order 里的原键
           再也匹配不上 → 组名"变回去"、排序"乱掉"；② 两个组改成同名时会被合并。 */
        const g = m.group_key || m.group || "其他";
        const gDisplay = m.group || "其他";
        byGroupDisplay[g] = gDisplay;
        (byGroup[g] = byGroup[g] || []).push({
          key: String(m.id), title: m.title || m.id, icon: m.icon || "apps",
          /* name = 输入框里的值；初值优先取"服务端已保存的覆盖名"，
             没有就用原名。⚠ 保存时比对的是 `name !== title`，
             所以 title 必须保持**原名**不被覆盖，否则改回原名会被判成"没改"。 */
          name: (st.titles || {})[String(m.id)] || (m.title || m.id),
          hidden: hidden.indexOf(String(m.id)) >= 0,
          /* 自身不可隐藏：隐藏后用户就再也进不来（除非改库） */
          locked: String(m.id) === "menulayout",
        });
      });
      /* 分组顺序：先按已保存的 group_order 排，没配过的按代码原始顺序排在后面。
         与「组内顺序」同一套语义 —— 配过的听配置，没配过的听代码。 */
      const gOrder = st.groupOrder || [];
      const gIdx = (name) => {
        const i = gOrder.indexOf(name);
        return i >= 0 ? i : 100000 + Object.keys(byGroup).indexOf(name);
      };
      return Object.keys(byGroup)
        .sort((a, b) => gIdx(a) - gIdx(b))
        .map((g) => ({
          title: g,
          /* 分组显示名优先级：① 覆盖表（按原名）② 后端已改名的 group ③ 原名。
             第 ② 项是为了"刚保存完还没刷新"时输入框里显示的就是新名字。 */
          name: (st.titles || {})["group:" + g]
                || (byGroupDisplay[g] || g),
          items: byGroup[g].sort((a, b) =>
            (idx(a.key) - idx(b.key)) || String(a.title).localeCompare(String(b.title))),
        }));
    },

    /* 把配置**应用到侧边栏**：过滤 hidden + 组内按 order 排。
       配置没加载/加载失败时 hidden/order 都是空 → 原样返回（后端默认顺序）。 */
    applyMenuLayout() {
      const st = this.menuLayout || {};
      const hidden = st.hidden || [];
      const order = st.order || [];
      /* 未排项的兜底位置：后端给的原始下标（roles.py 顺序），
         且一定排在所有"已排项"之后 —— 于是得到用户拍板的规则：
           · order 有值：已排项按 order，**新增菜单落在本组末尾**；
           · order 为空（从未保存 / 恢复默认）：全部走兜底 → 回到 roles.py 顺序。
         ⚠ 2026-10-21 语义变更（用户明确要求）：
           旧实现是"order 没覆盖全组 → 整组退回后端顺序"，那是为了修
           "出入库管理被挤到组末"的历史问题。现在规则反过来 ——
           新增菜单放末尾，要挪到前面请在【菜单配置】用「置顶/上移」。
           为什么现在敢反过来：配置页已经有「一键置顶」，一步就能挪到首位；
           而"整组退回"会让用户在配置页排好的顺序在侧边栏失效（两处不一致）。 */
      const rawIdx = {};
      (this._navGroupsRaw || this.navGroups || []).forEach((g) => {
        (g.items || []).forEach((m, i) => { if (m && m.id) rawIdx[String(m.id)] = i; });
      });
      const idx = (k) => {
        const i = order.indexOf(k);
        if (i >= 0) return i;
        const r = rawIdx[k];
        return 100000 + (typeof r === "number" ? r : 9999);
      };
      /* 每次都从**原始导航**算（不是在上一次的结果上再过滤）：
         否则"隐藏 → 再取消隐藏"时，被隐藏的那项已经不在 this.navGroups 里了。 */
      const base = (this._navGroupsRaw && this._navGroupsRaw.length)
        ? this._navGroupsRaw : (this.navGroups || []);
      this.navGroups = base.map((g) => {
        const shown = (g.items || []).filter((m) => hidden.indexOf(m.id) < 0);
        const items = shown.slice().sort((a, b) => idx(a.id) - idx(b.id));
        return Object.assign({}, g, { items: items });
      }).filter((g) => (g.items || []).length);   /* 整组都被隐藏时不留空壳 */
      /* 滚动折叠不缓存几何，顺序/显隐变化后无需额外处理（下一帧滚动时自然按新位置判） */
    },

    toggleMenuHidden(key) {
      const st = this.menuLayout;
      if (key === "menulayout") {
        this.toastMsg("「菜单配置」不能被隐藏 —— 隐藏后就再也进不来了", "err");
        return;
      }
      const all = (st.groups || []).reduce((a, g) => a.concat(g.items || []), []);
      const it = all.find((x) => x.key === key);
      if (!it) return;
      it.hidden = !it.hidden;
      st.hidden = all.filter((x) => x.hidden && x.key !== "menulayout").map((x) => x.key);
      this.applyMenuLayout();
    },

    /* 组内上/下移。跨组不允许 —— 每一项的身份挂在它所属分组上，
       跨组移等于改分组语义；分组本身用 moveGroup / 拖动调。 */
    /* ==================== 一级分组拖动排序（2026-10-22）====================
       用原生 HTML5 drag 而不是引库：项目无构建链、不许加依赖，
       而"拖动几个块换位置"不需要库。
       三个方法各管一件事：
         dragGroupStart  记下拖的是哪个组
         dragGroupOver   允许放下（不 preventDefault 浏览器不让 drop）
         dropGroup       真正换位置，并把 groupOrderDirty 置真
       ⚠ 只有 drop 成功才算"用户改过顺序" —— dragover 不算。 */
    /* 分组上移 / 下移（2026-11-26 用户："模块的顺序有点乱，没法直接调整"）。
       ## 为什么除了拖动还要按钮
       拖动走 HTML5 drag-and-drop，**触屏设备上根本不触发**（没有 mouse 事件序列）。
       而组内的 ↑↓ 早就有 —— 同一个页面两套交互，触屏用户那一路等于没有。
       拖动继续留着（鼠标下更快），按钮是那条不依赖指针设备的可靠路径。

       ## 改的是什么
       `group_order`：**全厂一份**（MenuLayout 单行 + PUT 限超管），存分组原名。
       不是改 roles.py 的 MENU_GROUPS —— 那是默认值，改代码会把所有人的默认顺序都动掉；
       而"我习惯先看制造执行"是个人的事，所以走配置。

       ## 为什么不调 applyMenuLayout
       它只管组内的 hidden / order，**不排分组**（侧边栏分组顺序来自后端返回的
       数组顺序 + 保存后的整页 reload）。调了不会错，但会让人误以为它管这件事。 */
    moveGroup(g, dir) {
      const st = this.menuLayout;
      const arr = (st.groups || []).slice();
      const i = arr.findIndex((x) => x.title === g.title);
      const j = i + dir;
      if (i < 0 || j < 0 || j >= arr.length) return;   /* 到头了：按钮本就 disabled，双保险 */
      const [moved] = arr.splice(i, 1);
      arr.splice(j, 0, moved);
      st.groups = arr;
      /* 只有真换位才置 dirty —— 与组内 order 同一条纪律：
         无效果的点击不该把顺序"固化"成一份快照。 */
      st.groupOrderDirty = true;
    },

    dragGroupStart(ev, g) {
      this.menuLayout.dragGroup = g.title;
      try {
        ev.dataTransfer.effectAllowed = "move";
        ev.dataTransfer.setData("text/plain", g.title);
      } catch (e) { /* 某些浏览器在只读 dataTransfer 上会抛，忽略 */ }
    },
    dragGroupOver(ev) {
      ev.preventDefault();
      try { ev.dataTransfer.dropEffect = "move"; } catch (e) {}
    },
    dropGroup(ev, target) {
      ev.preventDefault();
      const st = this.menuLayout;
      const from = st.dragGroup;
      st.dragGroup = "";
      if (!from || from === target.title) return;
      const arr = st.groups.slice();
      const i = arr.findIndex((x) => x.title === from);
      const j = arr.findIndex((x) => x.title === target.title);
      if (i < 0 || j < 0) return;
      const [moved] = arr.splice(i, 1);
      arr.splice(j, 0, moved);          // 插到目标位置（不是交换）
      st.groups = arr;
      st.groupOrderDirty = true;
    },

    /* 改名输入框：只记值，不即时保存 —— 点「保存」才落库。
       为什么不做"失焦即保存"：改到一半误触会写进一份半成品名字，
       而名字是全厂共享的（侧边栏所有人看到）。 */
    onGroupNameInput(g, ev) { g.name = ev.target.value; },
    onMenuNameInput(it, ev) { it.name = ev.target.value; },

    moveMenu(key, dir) {
      const st = this.menuLayout;
      /* 注意：**不在这里**置 orderDirty —— 只有真正换位成功时才算动过 */

      for (const g of (st.groups || [])) {
        const i = (g.items || []).findIndex((x) => x.key === key);
        if (i < 0) continue;
        const j = i + dir;
        if (j < 0 || j >= g.items.length) return;
        const t = g.items[i]; g.items[i] = g.items[j]; g.items[j] = t;
        st.order = (st.groups || []).reduce(
          (a, gg) => a.concat((gg.items || []).map((x) => x.key)), []);
        st.orderDirty = true;      /* 真换位了：这时才允许把 order 写回去 */
        this.applyMenuLayout();
        return;
      }
    },

    /* 一键置顶（2026-10-21）：把某项移到**所属分组的第一位**。
       为什么不做"跨组置顶"：跨组会造出"用户看得见、但分组语义被打乱"的菜单，
       而且保存回去的 order 也无法表达跨组变化 —— 那种"看起来生效了、刷新就回去"
       的行为比不做更糟。（要调分组本身，用 moveGroup / 拖动卡片。）
       ⚠ 只有真的换了位置才置 orderDirty：否则一次无效果的点击也会把顺序固化。 */
    moveMenuTop(key) {
      const st = this.menuLayout;
      for (const g of (st.groups || [])) {
        const items = g.items || [];
        const i = items.findIndex((x) => x.key === key);
        if (i < 0) continue;
        if (i === 0) {
          this.toastMsg("「" + items[0].title + "」已经在分组最上方", "warn");
          return;
        }
        const [it] = items.splice(i, 1);
        items.unshift(it);
        st.order = (st.groups || []).reduce(
          (a, gg) => a.concat((gg.items || []).map((x) => x.key)), []);
        st.orderDirty = true;
        this.applyMenuLayout();
        this.toastMsg("「" + it.title + "」已置顶（本组第 1 位）", "ok");
        return;
      }
    },

    async saveMenuLayout() {
      const st = this.menuLayout;
      /* 保存前本地再剔除一次「菜单配置」自己：前端置灰是第一道，
         这里第二道 —— 有人绕过 UI 也不该把入口关掉。 */
      const hidden = (st.hidden || []).filter((k) => k !== "menulayout");
      /* **只在用户真调过顺序时才写 order**；否则发空数组。
         空数组 = "没有自定义顺序"，后端按 roles.py 的默认顺序排 ——
         这样以后后端调整菜单顺序，前端能跟随。
         （上一版无条件把当前渲染顺序序列化上去，等于每次保存都固化一份旧快照。） */
      const order = st.orderDirty
        ? (st.groups || []).reduce((a, g) => a.concat((g.items || []).map((x) => x.key)), [])
        : [];
      /* 改名：只提交"和原名不一样"的键（改回原名 = 不提交 = 恢复代码里的名字）。
         分组名用 "group:<原组名>" 作为键 —— 组没有 id，原名就是它的身份。 */
      const titles = {};
      (st.groups || []).forEach((g) => {
        const gname = (g.name || "").trim();
        if (gname && gname !== g.title) titles["group:" + g.title] = gname;
        (g.items || []).forEach((it) => {
          const nm = (it.name || "").trim();
          if (nm && nm !== it.title) titles[it.key] = nm;
        });
      });
      const groupOrder = st.groupOrderDirty
        ? (st.groups || []).map((g) => g.title)
        : [];
      st.saving = true; st.err = "";
      try {
        const resp = await API.put(B + "/common/menu-layout/",
          { hidden: hidden, order: order, titles: titles, group_order: groupOrder });
        st.hidden = hidden; st.order = order; st.orderDirty = false;
        st.titles = (resp && resp.titles) || titles;
        st.groupOrder = (resp && resp.group_order) || groupOrder;
        st.groupOrderDirty = false;
        /* 保存后重新拉一次 /api/me：改名要立刻反映到侧边栏与页面标题，
           而名字是服务端套用的（roles._apply_menu_layout）。 */
        if (typeof this.reloadMe === "function") { try { await this.reloadMe(); } catch (e) {} }
        this.applyMenuLayout();
        this.toastMsg("菜单配置已保存，正在刷新以应用新名称与顺序…", "ok");
        /* 为什么直接 reload：侧边栏、页签标题、面包屑都来自 /api/me 的 menus，
           而这里的组件没有"重建导航"的公开方法。就地改 navGroups 需要动 4 处内部结构，
           且容易漏一处 → 出现"侧边栏变了、页签没变"。改名是低频动作，
           一次整页刷新换来"处处一致"，这个代价是值得的。 */
        setTimeout(() => window.location.reload(), 700);
      } catch (e) {
        const code = e && e.status;
        if (code === 403) {
          st.err = "只有超级管理员可以改菜单配置";
        } else if (code === 404) {
          st.notReady = true;
          st.err = "菜单配置接口未就绪（PUT /api/v1/common/menu-layout/ 返回 404）" +
                   "—— 后端还没上线，改动没有保存";
        } else {
          st.err = this.failMsg(e) || "保存失败";
        }
        this.toastMsg(st.err, "err");
      } finally { st.saving = false; }
    },

    async resetMenuLayout() {
      const st = this.menuLayout;
      st.saving = true; st.err = "";
      try {
        /* 一个 reset 开关清四样（隐藏/组内顺序/改名/分组顺序）。
           不让前端分四次发空数组 —— 漏发一个字段会留下"半套配置"，
           而界面上看起来已经重置完了。 */
        await API.put(B + "/common/menu-layout/", { reset: true });
        this.menuLayout.orderDirty = false;
        this.menuLayout.groupOrderDirty = false;
        if (typeof this.reloadMe === "function") { try { await this.reloadMe(); } catch (e) {} }
        await this.loadMenuLayout({ silent: true });
        this.toastMsg("已恢复默认：名称、隐藏、组内顺序、分组顺序全部还原", "ok");
        setTimeout(() => window.location.reload(), 700);
      } catch (e) {
        const code = e && e.status;
        st.err = code === 403 ? "只有超级管理员可以改菜单配置"
          : (code === 404
              ? "菜单配置接口未就绪（PUT 返回 404）—— 后端还没上线，没有恢复任何东西"
              : (this.failMsg(e) || "恢复默认失败"));
        this.toastMsg(st.err, "err");
      } finally { st.saving = false; }
    },

    /* ---------- 系统运维（2026-10-26，只读） ----------
       三件事必须在代码里做对，否则这块面板会变成"看起来在监控"的摆设：

       ① **自动刷新只在这个页面跑**（10 秒）。切走必须 clearInterval ——
          否则用户在运维页待 1 分钟再去报工，后台每 10 秒仍挨 2 个请求，
          而这种泄漏没人会报 bug（页面看不出异常）。
       ② **第一次刷新没有速率**：磁盘/网络是"两次采样求差"，进程 CPU% 是
          "两次 cpu_times 求差"。后端在这种情况下返回 null，这里显示"——"，
          **绝不显示 0**：0 的含义是"完全空闲"，那是在编造结论。
       ③ **体检（db-check）不自动跑**：它要把整个库扫一遍，几十 MB 就要几秒。
          只有用户点按钮才发请求，且按钮期间禁用（连点会并发扫库）。 */
    async loadOps() {
      await Promise.all([this.loadOpsOverview(), this.loadOpsProcesses()]);
      this.startOpsTimer();
    },

    async loadOpsOverview(force) {
      const st = this.ops;
      st.loading = true; st.err = "";
      try {
        /* ?refresh=1：强制重探外部依赖（后端有 20 秒缓存）。
           用户刚把网关插上网线时，不该等缓存过期才看到变化。 */
        st.data = await API.get(B + "/common/ops/overview/" + (force ? "?refresh=1" : ""));
      } catch (e) {
        /* 503 = 后端缺依赖（psutil）—— 那句话已经带安装命令，原样显示即可，
           不要再包一层"加载失败"把它盖掉（本项目踩过"兜底文案抹掉原因"的坑）。 */
        st.err = this.failMsg(e) || "加载系统状态失败";
      } finally { st.loading = false; }
    },

    async loadOpsProcesses() {
      const st = this.ops;
      st.procLoading = true; st.procErr = "";
      try {
        st.procs = await API.get(B + "/common/ops/processes/?limit=" + st.limit);
      } catch (e) {
        st.procErr = this.failMsg(e) || "加载进程列表失败";
      } finally { st.procLoading = false; }
    },

    startOpsTimer() {
      this.stopOpsTimer();                  // 先清后起：重复进页面不会叠出两个定时器
      let tick = 0;
      this.ops._timer = setInterval(() => {
        if (this.view !== "ops") { this.stopOpsTimer(); return; }
        /* 正在做完整性检查时**跳过这一拍**：那次查询会独占数据库连接，
           再叠两个采集请求只会让面板更慢，还可能撞上 SQLite 的 busy。 */
        if (this.ops.checking) return;
        this.loadOpsOverview();
        /* 进程列表**每 3 拍（30 秒）才刷一次**，不是每拍。
           实测该接口在 Windows 上约 2.5 秒（700+ 个进程要逐个读内存），
           而"谁在吃内存"这件事 30 秒内的变化对值班判断没有影响；
           硬件指标（CPU/内存/磁盘）才是 10 秒要看的东西。
           一句话：贵的那个降频，便宜的那个保频。 */
        tick += 1;
        if (tick % 3 === 0) this.loadOpsProcesses();
      }, 10000);
    },

    stopOpsTimer() {
      if (this.ops._timer) {
        clearInterval(this.ops._timer);
        this.ops._timer = null;
      }
    },

    async runOpsDbCheck() {
      const st = this.ops;
      if (st.checking) return;              // 连点保护（扫库不能并发）
      st.checking = true; st.checkErr = ""; st.checkResult = null;
      try {
        st.checkResult = await API.get(B + "/common/ops/db-check/");
      } catch (e) {
        st.checkErr = this.failMsg(e) || "完整性检查失败";
      } finally { st.checking = false; }
    },

    /* 速率格式化：后端给的是 byte/s，null = "还没有第二次采样" */
    opsBps(v) {
      if (v === null || v === undefined) return "—";
      const n = Number(v) || 0;
      if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB/s";
      if (n >= 1024) return (n / 1024).toFixed(1) + " KB/s";
      return Math.round(n) + " B/s";
    },

    /* 秒 -> 人话。运维看 uptime 是"几天几小时"，不是 123456 秒 */
    opsSec(v) {
      if (v === null || v === undefined) return "—";
      let s = Math.max(0, Math.floor(Number(v) || 0));
      const d = Math.floor(s / 86400); s -= d * 86400;
      const h = Math.floor(s / 3600); s -= h * 3600;
      const m = Math.floor(s / 60);
      if (d) return d + " 天 " + h + " 小时";
      if (h) return h + " 小时 " + m + " 分";
      return m + " 分钟";
    },

    /* 百分比 / 数字的统一显示：null 一律"——"，不显示 0 */
    opsVal(v, suffix) {
      if (v === null || v === undefined || v === "") return "—";
      return (typeof v === "number" ? fmtNum(v) : v) + (suffix || "");
    },

    /* ---------- 生产仿真 · 数据就绪度（只读） ----------
       为什么单独一页而不是套 listCfg：它的内容是**分组 + 多张异构表**
       （缺口清单 / 算不出的单 / 判据巡检 / 立库占用），套列表配置会变成一堆特例；
       而且它有一条硬禁令（不许出现预测日期），单独一页更好守、也更好审。

       ⚠ 这个页面**永远不会**显示"预计完工日"。原因不是保守：
         真实节拍样本不足、班次日历缺失，任何日期都只是猜测，
         而一个带日期的数字，无论标多少"假设"，都会被拿去回客户。 */
    async loadSimReadiness() {
      const st = this.simReady;
      st.loading = true; st.err = "";
      try {
        st.data = await API.get(B + "/sim/readiness");
        /* ① 等 ECharts 库就位：`echarts` 是 defer 加载的，与本次 fetch 有竞速。
              不等的话 `simRenderCharts` 里 `if (!lib) return` 会**静默跳过**，
              而且此后**没有任何重试** —— 结果就是图表区永久空白。
              （首页那套图用 waitLib 等过，这里当初漏了；用户截图里的空白就是它。）
           ② 再等一拍让 x-if 分支把 #simTrend / #simWs 挂到 DOM。 */
        await this.waitLib(3000);
        await this.$nextTick();
        simRenderWithRetry(st.data && st.data.series);
      } catch (e) {
        st.err = this.failMsg(e) || "加载数据就绪度失败";
      } finally {
        st.loading = false;
      }
    },
    /* ---------- 负荷推演（what-if）----------
       只出**相对差异**：多要多少机时、折合多几个工作日、瓶颈换没换车间。
       **不出绝对完工日期** —— 真实节拍样本不足、班次是演示口径，
       任何日期都只是把假设包装得更可信。 */
    async runSimWhatif() {
      const w = this.simWhatif;
      w.loading = true; w.err = "";
      try {
        const q = [];
        q.push("days=" + (w.days || 14));
        if (w.extraShifts) q.push("extra_shifts=" + w.extraShifts);
        if (w.extraWorkshop && w.extraMachines) {
          q.push("extra_machines=" + encodeURIComponent(w.extraWorkshop + ":" + w.extraMachines));
        }
        if (w.rushRoute && w.rushQty) {
          q.push("rush_route=" + encodeURIComponent(w.rushRoute));
          q.push("rush_qty=" + w.rushQty);
        }
        w.data = await API.get(B + "/sim/whatif?" + q.join("&"));
      } catch (e) {
        w.err = this.failMsg(e) || "推演失败";
      } finally {
        w.loading = false;
      }
    },

    /* 页签切换。只认四个合法值，别的一律回 overview ——
       存进 localStorage 的值可能是旧版本留下的（那时只有两个页签），
       不校验的话会得到一个空页面，而且没有任何提示。 */
    /* 打开二维码弹窗。kind: "wo"（工单）/ "dp"（派工单）。 */
    async openQrDialog(kind, id, no) {
      const d = this.qrDlg;
      d.open = true; d.loading = true; d.err = ""; d.svg = ""; d.url = "";
      d.title = (kind === "dp" ? "派工单 " : "工单 ") + (no || "");
      const url = kind === "dp"
        ? B + "/mes/dispatches/" + id + "/qr/"
        : B + "/mes/work-orders/" + id + "/qr/";
      try {
        const r = await API.get(url);
        d.svg = r.svg || "";
        d.url = r.url || "";
      } catch (e) {
        d.err = this.failMsg(e) || "二维码生成失败";
      } finally { d.loading = false; }
    },
    async openTurnover(woId, dispatchId) {
      this.turnoverDlg = {open:true, loading:true, saving:false, error:"", pools:[], labels:[], selected:"", quantity:"", woId, dispatchId, result:null, requestKey:idemKey("turnover")};
      const d = this.turnoverDlg;
      try {
        const data = await API.get(B + "/mes/work-orders/" + woId + "/turnover-pools/" + (dispatchId ? "?dispatch=" + encodeURIComponent(dispatchId) : ""));
        d.pools = data.rows || []; if (d.pools.length) d.selected = "0";
        const labels = await API.get(B + "/mes/work-orders/" + woId + "/turnover-labels/" + (dispatchId ? "?dispatch=" + encodeURIComponent(dispatchId) : ""));
        d.labels = labels.items || [];
      } catch (e) { d.error = this.failMsg(e) || "获取可制签数量失败"; }
      finally { d.loading = false; }
    },
    async submitTurnover() {
      const d = this.turnoverDlg, pool = d.pools[Number(d.selected)];
      if (!pool || !(Number(d.quantity) > 0)) { d.error = "请选择产出并填写标签数量。"; return; }
      d.saving = true; d.error = "";
      try {
        d.result = await API.post(B + "/mes/work-orders/" + d.woId + "/turnover-labels/", {
          dispatch:pool.dispatch, quality_batch:pool.quality_batch, quantity:d.quantity, request_key:d.requestKey
        });
      } catch (e) { d.error = this.failMsg(e) || "制签失败，请核对后重试。"; }
      finally { d.saving = false; }
    },
    closeQrDlg() { this.qrDlg.open = false; },

    /* 把某块内容滚回顶部：只改**滚动容器**的 scrollTop，**不用 scrollIntoView**。
       ------------------------------------------------------------------
       2026-10-26 用户报障：生产仿真页从「总览」切到「数据就绪」，页面整体上移。
       实测拆出来是两段位移叠加，一共 39px：

         ① `.topbar` 被压掉 19px（见 app.css 里 .topbar 的注释：它少了 flex:0 0 auto）；
         ② `.content.scrollTop` 由 0 变 20px —— 就是这里 scrollIntoView 干的。

       为什么 scrollIntoView({block:'start'}) 会多滚 20px：
       它把元素的顶边对齐到滚动容器的**边框盒**顶边，而容器自己有 `padding-top: 20px`。
       于是"回到顶部"把内边距也一起滚没了 —— 视觉上就是内容整体上移。
       `scroll-padding-top` 能缓解，但那是给"锚点跳转"设计的，用来做"复位"太绕。

       正确做法：找最近的**真正可滚动**的祖先，把它的 scrollTop 设 0。
       既不动 padding，也不会顺带滚动外层文档（scrollIntoView 会）。
       `smooth` 只给"用户主动跳过去"的场景（如从别处进来定位到某块），
       切换页签/页面时用瞬时的——内容都换了，再加个滑动只会让人以为卡了。 */
    scrollToTopOf(el, smooth) {
      if (!el) return;
      let node = el.parentElement;
      while (node && node !== document.body) {
        const oy = getComputedStyle(node).overflowY;
        if ((oy === "auto" || oy === "scroll") && node.scrollHeight > node.clientHeight) {
          node.scrollTo({ top: 0, behavior: smooth ? "smooth" : "auto" });
          return;
        }
        node = node.parentElement;
      }
      /* 没有可滚动祖先 = 内容本来就没超出一屏，什么都不用做。
         不要去滚 window：那会把整个外壳（含侧边栏）带上去，
         在"内容不长的页面"上反而制造位移。 */
    },

    setSimTab(tab) {
      const ok = ["overview", "data", "capacity", "health"];
      /* 'next' / 'prev' 是**键盘专用**的移动指令（左右方向键）：
         页签是 roving tabindex 的 tablist，箭头键要在页签之间移动并切换，
         所以顺序表只能有一处 —— 放在这里，模板只写 setSimTab('next')。
         如果以后加页签，只改这个数组，模板里的方向键不用动。 */
      let next = tab;
      if (tab === "next" || tab === "prev") {
        const i = ok.indexOf(this.simTab);
        const d = tab === "next" ? 1 : -1;
        next = ok[(i + d + ok.length) % ok.length];
      }
      if (ok.indexOf(next) < 0) next = "overview";
      if (this.simTab === next) return;
      this.simTab = next;
      try { localStorage.setItem("mesSimTab", next); } catch (e) { /* 隐私模式 */ }
      /* 焦点跟着选中项走：键盘用户按右键切换后，焦点必须在新页签上，
         否则再按右键还是从旧页签算起（读屏也会念错当前项）。
         鼠标点击时移焦点不改变任何行为，无害。 */
      this.$nextTick(() => {
        const btn = document.getElementById("simTab-" + next);
        if (btn && btn.focus) btn.focus();
        /* 切页签后回到内容顶部。
           ⚠ 这里**不能**用 `el.scrollIntoView({block:'start'})`（原来是这么写的）。
           scrollIntoView 对齐的是滚动容器的**边框盒**，会把容器自己的内边距
           一起滚掉：`.content` 有 20px padding-top，"回到顶部"实际变成"上移 20px"。
           实测：切到「数据就绪」后 `.content.scrollTop` 由 0 变 20，页面整体上跳。
           正确做法是只设滚动容器的 scrollTop（见 scrollToTopOf）。 */
        this.scrollToTopOf(document.getElementById("simPageTop"));
      });
    },

    /* 占比显示：null 一律显示"—"而不是 0%。
       0% 会被读成"查过了、没问题"，而 null 才是"没有分母可算"。 */
    simPct(r) {
      if (r === null || r === undefined) return "—";
      const v = Number(r) * 100;
      if (v >= 10) {
        const rounded = Math.round(v);
        /* ⚠ 不许把 99.75% 显示成 100%：四舍五入会把"差一点达标"说成"刚好达标"，
           而这个数正好是达成率/负荷率这类要拿去判断的指标。
           实测踩过：571569 计划 / 570116 实际 = 99.75%，卡片上显示 "100%"。
           规则：四舍五入后到 100 但实际 <100 时，退回一位小数（99.8%）。 */
        if (rounded >= 100 && v < 100) return v.toFixed(1) + "%";
        return rounded + "%";
      }
      return v.toFixed(1) + "%";
    },
    /* 依据标签：四档，颜色只表达"这个数有多可信"，不表达好坏。 */
    simBasisCls(b) {
      return ({ measured: "ok", configured: "info", assumed: "warn",
                unavailable: "mute" })[b] || "mute";
    },
    simBasisText(b) {
      return ({ measured: "实测", configured: "声明值", assumed: "假设",
                unavailable: "不可得" })[b] || b || "—";
    },

    async loadNav() {
      const nav = await API.get(B + "/auth/nav");
      this.navGroups = (nav && nav.groups) || [];
      // 工作台是所有登录用户的公共入口，不改变角色的业务菜单和权限。
      const workbench = {id: "smart_workbench", title: "智能工作台", group: "智能工作台", group_key: "智能工作台", icon: "space_dashboard", readonly: false};
      if (!this.me.menus.some((m) => m.id === workbench.id)) this.me.menus.unshift(workbench);
      this.navGroups = this.navGroups.filter((g) => g.title !== workbench.group);
      this.navGroups.unshift({title: workbench.group, items: [workbench]});
      /* 漂移检测：两套菜单源不一致时记下来（不阻断，但要能看见）。
         为什么要有这条：深链读的是 me.menus、侧边栏读的是 navGroups ——
         两者漂移会造成"菜单点得进、URL 进不去"，而那种 bug 不会报错。 */
      this.injectNavPages();
      /* **保留一份未被过滤/未排序的原始导航**。
         为什么必须有：applyMenuLayout() 是"从原始数据算出当前显示"，
         如果直接对 this.navGroups 原地过滤，被隐藏的菜单项就**从内存里消失**了 ——
         之后即使把 hidden 清空，也再也加不回来（表现："取消隐藏后侧边栏不恢复，
         要刷新页面才回来"）。team-lead 实测到的正是这个。 */
      this._navGroupsRaw = (this.navGroups || []).map((g) => ({
        title: g.title,
        items: (g.items || []).slice(),
      }));
      /* 菜单到齐了：如果 init 时因为"菜单还没到"没敢下结论（pendingMenuCheck），
         现在重新解析一次。**必须先清 _lastHashId** —— 否则 init 那次基于空菜单的
         解析已经把同一串标记成"处理过"，这里会被去重挡掉（这正是带参深链
         永久停在 home 的原因：一次错判把后面的正确机会用掉了）。 */
      if (this._menuPendingHash) {
        this._lastHashId = "";
        this._menuPendingHash = false;
        if (currentFragment()) this.onHashChange(currentFragment());
      }
      /* 菜单配置要在导航渲染**之前**拿到（否则会先按后端默认顺序画一遍、再跳成配置顺序）。
         silent：失败不弹任何东西；404 时也不影响侧边栏（applyMenuLayout 用空配置=默认顺序）。 */
      await this.loadMenuLayout({ silent: true });
      const navIds = this.menuIdSet(
        (this.navGroups || []).reduce((a, g) => a.concat(g.items || []), []));
      const meIds = this.menuIdSet(this.me && this.me.menus);
      this.menuDrift = navIds === meIds ? "" : ("菜单源不一致：me=" + meIds.length + " / nav=" + navIds.length);
      /* 剪掉后端已经不存在的组名：菜单是按角色下发的，同一个浏览器换账号登录时
         上一个账号折叠过的组名会留在 localStorage 里 —— 留着不致命，但下次
         同名组被重新加回来时会"莫名其妙是收起的"，很难查。 */
      const titles = this.navGroups.map((g) => g.title);
      const pruned = this.navCollapsed.filter((t) => titles.indexOf(t) >= 0);
      if (pruned.length !== this.navCollapsed.length) {
        this.navCollapsed = pruned;
        this.navCollapsedSave();
      }
      /* 这里**不再**套"只展开当前组"的默认态（2026-10-26 删除）：
         默认态已经是"全部展开"，没有需要补的东西。
         删掉之后 loadNav 的收尾就只剩上面的 prune。 */
    },

    /* ---------- 二级菜单折叠 / 展开 ----------
       为什么要做：菜单已经 8 组 21 项，1366×768 的工控机上侧边栏一屏放不下，
       用户要滚半天才能看到「系统」；而车间用户 90% 的时间只用其中 1~2 组。
       取舍（**2026-10-26 用户反馈后改过一次，别按旧注释理解**）：
         · 折叠的是**一级分组**（二级菜单项本身不折叠，它们是导航的叶子）；
         · 只有一项的分组不给折叠按钮 —— 折起来还要再点一次才能回原状，
           除了多一次点击没有任何收益；
         · **默认全部展开**（用户原话：「当前左边导航栏 是只有点开的 一级菜单
           会展开，其他全折叠；也就是每次只有 1 个菜单是展开的，不方便用户使用」）。
           2026-10-24 曾经改成"默认只展开当前组"，理由是 768 高的屏要滚两屏；
           但实际用起来"每次想切到别的组都要先点一下"的摩擦**天天发生**，
           而滚动只在菜单真的长过一屏时才发生 —— 用一个天天付的成本去省一个
           偶尔付的成本，算不过来。所以退回全部展开。
         · **取消手风琴**：展开一组不再自动收起其它组。多开是用户的正常需求
           （比如"制造执行"和"仓储与调度"天天对着看）。
           手风琴的旧理由"留多开会滚两屏"同上 —— 滚动可以用整列收起
           （navRail）解决，不该拿"强制只开一组"换。 */
    initNavCollapsed() {
      let arr = [];
      try {
        const raw = lsGet(NAV_COLLAPSED_KEY);
        const o = raw ? JSON.parse(raw) : null;
        /* 只接受字符串数组：手工改坏 localStorage 时按"全部展开"处理，
           绝不能让一个畸形值把整个侧边栏渲染成空。 */
        if (Array.isArray(o)) {
          arr = o.filter((t) => typeof t === "string" && t);
        }
      } catch (e) { arr = []; }
      this.navCollapsed = arr;
    },
    navCollapsedSave() {
      lsSet(NAV_COLLAPSED_KEY, JSON.stringify(this.navCollapsed));
    },
    /* 只有一项的分组不参与折叠（见上面"取舍"第 2 条） */
    /* 是否处于"搜索中"（空白不算）。模板里多处要用，抽成一个方法避免各写一遍 trim。 */
    navSearchOn() {
      return String(this.navSearch || "").trim().length > 0;
    },

    /* 搜索时使用的分组列表：不搜索就原样返回，搜索就过滤。
       为什么不就地改 navGroups：它同时被"菜单配置"页与 injectNavPages 使用，
       就地过滤会让别的功能看到一份被搜索词缩过的菜单（静默错数据）。 */
    navMatchedGroups() {
      const groups = this.navGroups || [];
      if (!this.navSearchOn()) return groups;
      const kw = String(this.navSearch).trim().toLowerCase();
      const out = [];
      groups.forEach((g) => {
        const groupHit = String(g.title || "").toLowerCase().indexOf(kw) >= 0;
        const items = (g.items || []).filter((m) =>
          groupHit || String(m.title || "").toLowerCase().indexOf(kw) >= 0);
        if (items.length) out.push(Object.assign({}, g, { items }));
      });
      return out;
    },

    canCollapseGroup(g) {
      return !!(g && Array.isArray(g.items) && g.items.length > 1);
    },
    isNavCollapsed(g) {
      /* 搜索中一律展开：命中的菜单如果藏在收起的分组里，等于"搜了看不到"，
         而用户会以为搜索没生效（这类"静默无效"最难查）。 */
      if (this.navSearchOn()) return false;
      /* 单项组即使 localStorage 里有同名记录也一律按展开处理：
         存了也不生效，避免"折不起来却点不动"的死状态。 */
      if (!this.canCollapseGroup(g)) return false;
      return this.navCollapsed.indexOf(g.title) >= 0;
    },
    /* 整条侧边栏收起/展开（与"分组折叠"是两件事：
       分组折叠藏的是组内菜单，这里是整列窄成图标）。 */
    toggleNavRail() {
      this.navRail = !this.navRail;
      try { localStorage.setItem(LS_NAV_RAIL, this.navRail ? "1" : "0"); } catch (e) {}
      return this.navRail;
    },

    /* 点分组标题 = 只切换**这一组**，别的组一律不动（2026-10-26 取消手风琴）。
       换新数组而不是 push/splice 原数组：Alpine 的响应式对"替换整个引用"
       最可靠，也顺手保证不会把别处的引用带脏。 */
    toggleNavGroup(g) {
      if (!this.canCollapseGroup(g)) return;
      const isCollapsed = this.navCollapsed.indexOf(g.title) >= 0;
      this.navCollapsed = isCollapsed
        ? this.navCollapsed.filter((t) => t !== g.title)
        : this.navCollapsed.concat([g.title]);
      this.navCollapsedSave();
    },

    /* 某页面属于哪一组（隐藏子页按父页找：dict-items 由 writeAs 指向父页）。
       抽成独立方法是因为两处要用：进入页面时自动展开、以及将来的定位/高亮。 */
    navGroupOfView(view) {
      const id = (PAGES[view] && PAGES[view].writeAs) || view;
      return (this.navGroups || []).find(
        (x) => (x.items || []).some((m) => m.id === id)) || null;
    },

    /* 进入某页时，**只把该页所在分组展开**，其它组一律不动。
       为什么"只展开、不收起别的"（2026-10-26 改）：
       用户从别处跳进来，不能看到高亮的菜单项是收着的（那是硬需求）；
       但"顺手把别的组收起"就是他没要求过的副作用了 ——
       他可能刚点开「仓储与调度」准备对比着看，一次跳转就把它收掉了。
       **导航不是我改用户布局的时机。** */
    expandNavGroupForView(view) {
      const g = this.navGroupOfView(view);
      if (!g || !this.canCollapseGroup(g)) return;
      /* 已经展开 → 什么都不做（避免每次导航都写一次存储） */
      if (this.navCollapsed.indexOf(g.title) < 0) return;
      this.navCollapsed = this.navCollapsed.filter((t) => t !== g.title);
      this.navCollapsedSave();
    },

    async loadChoices() {
      try {
        /* 两处枚举合并：mdm 管主数据（车间/分类/单位/产品），
           om 管往来单位（客户/供应商）。
           为什么分两个接口：它们属于不同模块，后端不该为了"前端少发一个请求"
           把 om 的表塞进 mdm 的响应里（那会让 mdm 依赖 om）。
           但前端只需要一份 choices，所以在**前端**合并。 */
        const [mdm, om] = await Promise.all([
          API.get(B + "/mdm/choices"),
          API.get(B + "/om/choices"),
        ]);
        this.choices = Object.assign({}, mdm, om);

        /* 系统管理的选项（角色 / 车间编码 / 权限 codename）单独取、单独兜住。
           为什么要单独 try 而不能并进上面的 Promise.all：这个接口是后加的，
           一旦它 404/500，Promise.all 会一起拒掉 —— 车间 / 客户 / 产品这些
           **老页面的下拉全都会变空**，整站表单不可用。
           一个新页面的接口挂掉，绝不该拖垮已经能用的页面。 */
        try {
          const sys = await API.get(B + "/common/choices/");
          this.choices = Object.assign({}, this.choices, {
            roles: sys.roles || [],
            /* 部门（2026-11-12）：账号挂到组织架构的部门上 —— 审批按
               「创建人所属部门」路由，没部门的账号永远找不到负责人。
               只取 kind=dept：车间是"这个部门下面的一条产线"，
               人应该挂在部门上，不是挂在产线上。 */
            org_depts: [],
            /* 权限选项的 label 补上 codename：这一栏最终要填的是 codename，
               只显示"可以 查看 销售订单"用户不知道该输入什么（大小写/标点差
               一个字符就是 400）。 */
            permissions: (sys.permissions || []).map((p) => ({
              value: p.value,
              label: (p.label || p.value) + "（" + p.value + "）",
            })),
            /* 车间不用 sys.workshops：mdm/choices 的 workshops 已经是
               {value: 车间编码, label: 中文名}，值口径与 workshop_codes 一致，
               再并一份只会让"到底用哪一份"变成新的疑问。 */
          });
        } catch (e) { /* 系统管理页的多选会退化成"手填 id/编码"，其它页面不受影响 */ }

        /* 部门清单单独取：组织架构属于 mdm，与上面的系统管理选项不是一回事。
           失败也只是"部门下拉为空"，不影响其它页面 —— 所以单独 try。
           ⚠ 选项里必须带 `code`：部门模板是按**编码**（D-PROD）索引的，
           而表单的 department_id 是数字主键。只存 id/name 的话，
           "选了生产部"就查不到模板，且不报错 —— 表现是"点了没反应"。 */
        try {
          const d = await API.get(B + "/mdm/org-units/?kind=dept&page_size=200");
          this.choices.org_depts = (pickList(d).items || [])
            .map((u) => ({ value: u.id, label: u.name, code: u.code || "" }));
        } catch (e) { /* 部门下拉为空，其余照常 */ }

        /* 部门模板（P2）：与部门清单并行取，都是"没取到也不该挡住页面"的
           辅助数据。失败时置空 —— 界面退化为"选部门不预填角色"，不影响建账号。
           不能静默用一份硬编码的默认模板兜底：后端改了模板，界面会给出旧答案，
           而用户以为看到的就是当前配置。 */
        try {
          const t = await API.get(B + "/common/dept-templates/");
          this.deptTemplates = {
            depts: t.depts || [], unused_roles: t.unused_roles || [],
            known_roles: t.known_roles || [],
          };
        } catch (e) {
          this.deptTemplates = { depts: [], unused_roles: [], known_roles: [] };
        }

        /* 枚举刚就绪：如果当前停在派工单页且 hash 带了 workshop，
           这时才具备"判断合法/非法"的条件 —— 补一次校验与选中。 */
        this.revalidateDispatchWorkshop();

        const ws = this.choices.workshops || [];
        const apply = (f) => {
          /* `staticOptions` = 这个字段的选项**写死在 PAGES 里**，不许被枚举覆盖。
             为什么需要这个开关（2026-10-27 踩到）：下面的按 key 绑定是**按字段名**
             匹配的 —— 工艺路线的「分类」筛选也叫 `category`，而 `category`
             一直被绑到 `choices.categories`（那是**产品类别**：立体袋/背心袋…）。
             于是路线页的分类下拉会被灌成产品类别，选中任何一个都筛出 0 条，
             而且**不报错**：看起来只是"这个筛选没数据"。
             两件不同的事用同一个字段名，只能靠显式声明分开。 */
          if (f.staticOptions) return;
          if (f.key === "workshop") f.options = ws;
          if (f.key === "department_id") f.options = this.choices.org_depts || [];
          if (f.key === "category") f.options = this.choices.categories || [];
          if (f.key === "unit") f.options = this.choices.units || [];
          if (f.key === "customer") f.options = this.choices.customers || [];
          if (f.key === "supplier") f.options = this.choices.suppliers || [];
          /* 产品下拉：选项带 unit，选中后表单能把单位显示出来 ——
             单位不该让人手填（会填出"个/只/包"三种写法，最后没法汇总）。 */
          if (f.key === "product") f.options = this.choices.products || [];
          if (f.key === "supply_type") f.options = this.choices.supply_types || [];
          /* 通用选项绑定：f.choices 声明要哪一份（roles / permissions / workshops）。
             比继续按 key 硬编码好扩展 —— 老字段一律不动，命中不到就不赋 options。 */
          if (f.choices && this.choices[f.choices]) f.options = this.choices[f.choices];
        };
        for (const k of Object.keys(PAGES)) {
          (PAGES[k].filters || []).forEach(apply);
          (PAGES[k].form || []).forEach(apply);
          /* editForm（只改不建的页面，如派工单）的字段同样要挂下拉/枚举 */
          (PAGES[k].editForm || []).forEach(apply);
        }
      } catch (e) { /* 枚举失败不阻塞主流程 */ }
    },

    /* 库位下拉：后端 locations 只支持 warehouse 过滤且分页（PAGE_SIZE=20），
       所以先取仓库、再按仓库逐个取库位，避免只拿到第一页。
       同时记下每个库位所属仓库的 wtype，供"只选成品仓"这类场景过滤。 */
    async loadLocations() {
      if (this.locations.length) return this.locations;
      try {
        const wh = await API.get(B + "/wms/warehouses/?page=1");
        const wlist = pickList(wh).items;
        const out = [];
        for (const w of wlist) {
          const ls = await API.get(B + "/wms/locations/?page=1&warehouse=" + w.id);
          pickList(ls).items.forEach((l) => {
            out.push({ value: String(l.id), wtype: w.wtype || "",
                       label: (l.warehouse_code || w.code) + " / " + l.code });
          });
        }
        this.locations = out;
      } catch (e) { this.locations = []; }
      return this.locations;
    },
    /* 按仓库类型过滤库位；type 为空返回全部 */
    locationsOf(type) {
      if (!type) return this.locations;
      return this.locations.filter((l) => l.wtype === type);
    },

    /* ---------- 派生状态 ---------- */
    get cfg() {
      // 每个菜单 id 直接用 PAGES 的同名配置；此前 ALIAS={reports:"workorders"}
      // 会把 PAGES.reports（列/标题/口径说明）整段静默丢弃。
      return PAGES[this.view] || null;
    },
    /* 是否走「通用列表」渲染（base.html 的 x-if="isListView" 那一支）。
       判据不只是"有没有 endpoint"，还要排除 CUSTOM_VIEWS。
       ⚠ 2026-10-19 修：原来只判 endpoint，于是**生产设备页两套渲染同时生效** ——
       上面一个永远显示「暂无数据」的通用列表（带搜索框/三个筛选/新增按钮），
       下面才是真正的界面（左车间树 + 右设备列表）。
       用户原话："生产设备列表页上面的生产设备模块元素可以去掉，没用" ——
       他说的就是上面那套多余的通用列表。
       `machines` 在 CUSTOM_VIEWS 里（有自己的 x-if 分支），但它**确实**要
       endpoint 来取数 —— 只不过取数走自己的 loadMachinesList()，
       不经过通用列表的 loadList()。所以"有 endpoint"不能作为这条判据的唯一条件。
       其余 CUSTOM_VIEWS 成员（wms_orders / task_pool / stock_count）本来就没有
       endpoint，加这条排除对它们无影响，是纯粹的防御。 */
    get isListView() {
      if (!this.cfg || !this.cfg.endpoint) return false;
      return CUSTOM_VIEWS.indexOf(this.view) < 0;
    },
    get pageTitle() {
      if (this.view === "home") return "生产总览";
      const m = this.me.menus.find((x) => x.id === this.view);
      return m ? m.title : (this.cfg ? this.cfg.title : "功能开发中");
    },

    /* ---------- 顶部多页签 + 页面路径导航（2026-11-11 用户要求）----------
       两者解决的是两个不同的问题，所以都给：
         · 面包屑（crumbItems）回答"我在哪一层"；
         · 页签（openTabs）回答"我打开过哪些页、怎么一键回去"。
       侧边栏回答的是第三种问题（"系统里有哪些页"），替代不了上面任何一个。
       形态参照 Ant Design Pro 的 breadcrumb + tags-view。 */

    /* 在侧边栏菜单里找一项，返回 {group, item}；找不到返回 null。
       ⚠ **找不到是正常情况**，不是异常：字典项这类没挂菜单的页 PAGES 里有、
       navGroups 里没有。调用方必须接受 null，不能假设"每页都有分组"——
       否则面包屑会少一段，或者直接抛错把整条顶栏搞挂。 */
    _navHit(id) {
      const gs = this.navGroups || [];
      for (let i = 0; i < gs.length; i++) {
        const items = gs[i].items || [];
        for (let j = 0; j < items.length; j++) {
          if (items[j].id === id) return { group: gs[i].title, item: items[j] };
        }
      }
      return null;
    },

    /* 面包屑：首页 / 分组 / 当前页。
       · 首页在最前且**可点**（唯一能回退到已知位置的锚点）；
       · 分组**不给链接**——分组不是页面，点了没反应比没有链接更让人困惑；
       · 当前页不带链接（点自己等于没点）。
       生产总览本身就是首页，只显示一段，避免「首页 / 生产总览」这种自我指涉。 */
    get crumbItems() {
      const cur = this.pageTitle;
      if (this.view === "home") return [{ text: cur, to: null }];
      const out = [{ text: "首页", to: "home" }];
      const hit = this._navHit(this.view);
      if (hit && hit.group && hit.group !== cur) {
        out.push({ text: hit.group, to: null });
      }
      out.push({ text: cur, to: null });
      return out;
    },

    tabTitle(id) {
      if (id === "home") return "生产总览";
      const hit = this._navHit(id);
      if (hit) return hit.item.title;
      return (PAGES[id] && PAGES[id].title) || id;
    },

    tabIcon(id) {
      const hit = this._navHit(id);
      if (hit && hit.item.icon) return hit.item.icon;
      if (id === "home") return "dashboard";
      return (PAGES[id] && PAGES[id].icon) || "label";
    },

    /* 打开页签（幂等）。只认 PAGES 里真实存在的页：不存在的 id 只会得到
       一个"点开是空白"的页签，比没有更糟。
       外链型菜单（数字孪生大屏）在 go() 里就整页跳走了，走不到这里。 */
    openTab(id) {
      if (!id || (id !== "home" && !PAGES[id])) return;
      if (this.openTabs.indexOf(id) >= 0) return;
      this.openTabs.push(id);
    },

    /* 关掉 id 之后该停在哪个页签：优先右邻 → 其次左邻 → 最后首页。
       为什么先右邻：右边是"最近打开的"，左边是"更早看的"，
       关掉当前页后人的预期是接着往下看，而不是往回退。
       抽成独立方法是为了能被断言 —— closeTab 要调 go()，
       Node 桩里跑不通（go 会发网络请求）。 */
    nextTabAfter(id) {
      const i = this.openTabs.indexOf(id);
      const rest = this.openTabs.filter((x) => x !== id);
      return rest[i] || rest[i - 1] || "home";
    },

    closeTab(id) {
      /* 首页不许关：它是唯一的回退落点（见 openTabs 的注释）。
         模板里首页那一格也不画关闭按钮 —— 点了没反应会被当成卡住。 */
      if (id === "home") return;
      const i = this.openTabs.indexOf(id);
      if (i < 0) return;
      const wasCur = this.view === id;
      const next = this.nextTabAfter(id);
      this.openTabs.splice(i, 1);
      /* 关的不是当前页就**不动视线**：否则"顺手清理几个页签"会把正在看的页换掉。 */
      if (wasCur) this.go(next);
    },
    /* 页面口径说明。两级来源：
       1) 接口返回的 note（listFrom 带出来的）**优先** —— 枚举页"这是代码枚举、
          改代码才会变"这种话应该由后端说，前端照抄就会和后端说法走偏；
       2) 没有就让 PAGES 的静态 note 兜底（接口还没回来的首屏、请求失败时）。
       也允许写成函数：字典项页要显示"当前是哪一本字典"，那是随 filters 变的
       运行时信息，静态字符串表达不了。 */
    get pageNote() {
      if (this._listNote) return this._listNote;
      const c = this.cfg;
      if (!c || !c.note) return "";
      return (typeof c.note === "function") ? c.note(this) : c.note;
    },
    /* 页面级工具按钮：PAGES[x].toolbar = [{label, action, icon?, title?}]
       action 是本组件上的方法名（字符串）—— 不传函数，是为了让 PAGES 保持"纯配置"，
       否则 PAGES 里出现闭包，热改配置时容易抓不到旧闭包。 */
    /* 空态文案：cfg.emptyText 优先；否则按"能不能写"给默认句。
       ⚠ 默认句里"点击右上角「新增」"只在**页面真的有新增按钮**时成立。 */
    get pageEmptyText() {
      const c = this.cfg || {};
      if (c.emptyText) return c.emptyText;
      return this.canWrite
        ? "还没有记录，点击右上角「新增」创建第一条。"
        : "该模块当前没有任何记录。";
    },

    get pageToolbar() {
      const c = this.cfg || {};
      return Array.isArray(c.toolbar) ? c.toolbar.filter((t) => !t.superuserOnly || !!this.me.is_superuser) : [];
    },
    async openPermissionAudit() {
      if (!this.me.is_superuser) { this.toastMsg("仅超级管理员可以查看授权变更记录", "err"); return; }
      if (this._permissionAuditLoading || document.querySelector("[data-permission-audit]")) return;
      this._permissionAuditLoading = true;
      const opener = document.activeElement;
      try {
        const [events, options, permissionData] = await Promise.all([
          API.get(B + "/common/permission-audit/"), API.get(B + "/common/role-options/"), API.get(B + "/common/permissions/")
        ]);
        if (this.view !== "roles") return;
        if (!Array.isArray(events)) throw new Error("记录格式异常，请稍后重试");
        const labels = {menus: {}, permissions: {}, workshops: {}, departments: {}};
        (options.menus || []).forEach((x) => { labels.menus[String(x.id)] = x.title; });
        (this.choices.workshops || []).forEach((x) => { labels.workshops[String(x.value)] = x.label; });
        (this.choices.org_depts || []).forEach((x) => { labels.departments[String(x.value)] = x.label; });
        (permissionData.groups || []).forEach((group) => (group.items || []).forEach((item) => {
          labels.permissions[String(item.model_key || "").split(".")[0] + "." + item.codename] = /[\u4e00-\u9fff]/.test(item.label || "") ? item.label : "未识别权限";
        }));
        const modal = document.createElement("div");
        modal.className = "modal"; modal.dataset.permissionAudit = "1"; modal.style.display = "block";
        modal.innerHTML = '<div class="modal-mask" data-close></div><div class="modal-box is-drawer" role="dialog" aria-modal="true" aria-label="授权变更记录"><div class="modal-hd"><h3>授权变更记录</h3><button type="button" class="iconbtn" data-close aria-label="关闭">×</button></div><div class="modal-bd"><p>仅记录工作台中的用户、角色和部门默认角色变更；后台管理、命令及组织变动导致的范围变化不在此记录。</p><div data-records></div></div></div>';
        const records = modal.querySelector("[data-records]");
        const actions = {create: "新增", update: "修改", delete: "删除"};
        const kinds = {user: "用户", role: "角色", department_template: "部门默认角色"};
        if (!events.length) records.textContent = "暂无授权变更记录";
        events.forEach((event) => {
          const section = document.createElement("details");
          const summary = document.createElement("summary");
          const time = new Date(event.created_at);
          summary.textContent = (Number.isNaN(time.getTime()) ? "时间不可用" : time.toLocaleString("zh-CN")) + " · " + (event.actor || "未知操作人") + " · " + (actions[event.action] || "其他操作") + " · " + (kinds[event.target_type] || "其他对象") + "：" + (event.target_name || "未命名");
          section.appendChild(summary);
          [["变更前", event.before], ["变更后", event.after]].forEach(([heading, snapshot]) => {
            const label = document.createElement("strong"); label.textContent = heading; section.appendChild(label);
            const list = document.createElement("ul");
            permissionAuditLines(snapshot, labels, event.target_type).forEach((line) => { const item = document.createElement("li"); item.textContent = line; list.appendChild(item); });
            section.appendChild(list);
          });
          records.appendChild(section);
        });
        const close = () => { document.removeEventListener("keydown", onKey); modal.remove(); if (opener && opener.focus) opener.focus(); };
        const onKey = (event) => { if (event.key === "Escape") close(); };
        modal.querySelectorAll("[data-close]").forEach((element) => element.addEventListener("click", close));
        document.addEventListener("keydown", onKey); document.body.appendChild(modal); modal.querySelector("button").focus();
      } catch (e) { this.toastMsg(this.failMsg(e) || "授权变更记录读取失败", "err"); }
      finally { this._permissionAuditLoading = false; }
    },

    /* 同步孪生节点：调 rebuild 接口，然后重新取列表。
       ⚠ 提示语必须区分"新增"与"仅刷新" —— 两者对用户的含义不同：
         created>0  → 有新设备被纳入（主数据确实变了）
         created=0  → 已是最新，只是重算了一遍（用户不必再找"为什么没变化") */
    async twinSyncNodes() {
      try {
        const st = await API.post(B + "/twin/nodes/rebuild/", {});
        const created = (st && st.created) || 0;
        const updated = (st && st.updated) || 0;
        const skipped = (st && st.skipped) || 0;
        await this.reload();
        this.toastMsg(
          created > 0
            ? ("已同步：" + created + " 个新节点，更新 " + updated + " 个" +
               (skipped ? "，跳过 " + skipped + " 个" : ""))
            : ("节点已是最新（更新 " + updated + " 个" +
               (skipped ? "，跳过 " + skipped + " 个" : "") + "）"),
          "ok");
      } catch (e) {
        this.toastMsg(this.failMsg(e) || "同步失败：请检查空间树与设备台账", "err");
      }
    },

    /* 模型资产：跳到后台登记（新窗口，不打断当前页） */
    twinOpenAssetAdmin() {
      window.open("/admin/twin/twinmodelasset/", "_blank", "noopener");
    },
    twinOpenWorkbench(row) {
      const modelId=row ? (row.asset_id || row.id) : null;
      this.twinWorkbenchAsset = modelId ? String(modelId) : this.twinWorkbenchAsset;
      this.twinWorkbenchOpen = true;
      if(this.view!=='twin_assets'){this.go('twin_assets');return;}
      this.$nextTick(() => {
        const root=document.getElementById('twinAssetManager');
        if(root && root.selectAsset && row) root.selectAsset(modelId);
        if(root && root.showStage && !row) root.showStage('import');
        /* 同 setSimTab：回到顶部只设**滚动容器**的 scrollTop，不用 scrollIntoView
           （它会把容器内边距一起滚掉，页面看起来上跳）。 */
        this.scrollToTopOf(root, true);
      });
    },
    async twinMountWorkbench(root) {
      try {
        const script=document.querySelector('script[src*="/js/app.js"]');
        const version=script?.src ? new URL(script.src,location.href).search : '';
        const module=await import('/static/js/twin_workbench.js'+version);
        if(root.isConnected)await module.mount(root,this.twinWorkbenchAsset);
      } catch(error) { this.toastMsg(error.message,'err'); }
    },

    async purchaseMount(root) {
      try {const module=await import('/static/js/purchase.js?v='+encodeURIComponent(root.dataset.version||'1'));if(root.isConnected)await module.mount(root);}
      catch(error){this.toastMsg(error.message,'err');}
    },
    async crmMount(root) {
      try {
        const module = await import('/static/js/crm.js?v=' + encodeURIComponent(root.dataset.version || '1'));
        if (root.isConnected) await module.mount(root);
      } catch (error) { this.toastMsg(error.message, 'err'); }
    },

    /* ---------- 模型资产：右侧抽屉（2026-10-28 用户要求）----------
       用户原话：「资产管理 这个页面，交互改为 右侧抽屉弹出吧」。
       形态完全由 CSS 决定（`.panel.twin-asset-list`），这里只负责三件**行为**的事：
       开合状态、数据新鲜度、焦点。

       为什么开合不做成"纯 toggle 表达式"（原来模板里那句
       `twinAssetListOpen=!twinAssetListOpen;if(twinAssetListOpen)reload()`）：
       抽屉有四种关闭途径（× / Esc / 点遮罩 / 再点按钮），其中 Esc 和遮罩在
       模板表达式管不到的地方触发；而"关闭后焦点要回到工具栏按钮"这件事
       必须有唯一的收口。三处各写一遍必然有一处忘了回焦 ——
       键盘用户会莫名其妙被丢回 body。 */
    toggleAssetList() {
      if (this.view !== "twin_assets") { this.go("twin_assets"); return; }
      if (this.twinAssetListOpen) { this.closeAssetList(); return; }
      this.openAssetList();
    },
    openAssetList() {
      this.twinAssetListOpen = true;
      /* 每次打开都刷一次数据：资产可能在画布那边刚被"生成并预览/确认导入"动过
         （adoptPrepared 会往库里写 staging 资产，而不经过这个列表的加载路径）。
         抽屉里看到一份过期的资产列表，比慢 200ms 糟得多。 */
      if (typeof this.reload === "function") this.reload();
      /* 焦点进抽屉：取第一个可聚焦元素（就是标题栏最右那个关闭按钮）——
         焦点留在触发按钮上的话，读屏用户根本不知道"多了一块"。
         `typeof el.focus === "function"` 是给 smoke 的 Node 桩用的：
         桩元素没有 focus，直接调用会抛，整个 init 后的断言会连带变红。 */
      this.$nextTick(() => {
        const box = this.assetListEl();
        this.initAssetDrawerResize(box);
        const first = box && box.querySelector("button, [href], input, select, textarea");
        if (first && typeof first.focus === "function") first.focus();
      });
    },
    initAssetDrawerResize(box) {
      const grip=box&&box.querySelector('.asset-drawer-grip');if(!grip||grip.dataset.ready)return;grip.dataset.ready='1';
      const apply=w=>{const width=Math.max(Math.min(400,innerWidth*.95),Math.min(innerWidth*.95,w));box.style.setProperty('--asset-drawer-width',width+'px');grip.setAttribute('aria-valuenow',String(Math.round(width)));return width;};
      try{const w=Number(localStorage.getItem('mesAssetDrawerWidth'));if(w>0)apply(w);}catch{}
      let drag=null;grip.onpointerdown=e=>{if(e.button!==0)return;e.preventDefault();drag={x:e.clientX,width:box.getBoundingClientRect().width};grip.setPointerCapture(e.pointerId);};
      grip.onpointermove=e=>{if(drag)apply(drag.width+drag.x-e.clientX);};
      grip.onpointerup=()=>{if(!drag)return;drag=null;try{localStorage.setItem('mesAssetDrawerWidth',String(box.getBoundingClientRect().width));}catch{}};
      grip.onpointercancel=()=>{drag=null;};grip.ondblclick=()=>{apply(720);try{localStorage.removeItem('mesAssetDrawerWidth');}catch{}};
      grip.onkeydown=e=>{if(!['ArrowLeft','ArrowRight'].includes(e.key))return;e.preventDefault();apply(box.getBoundingClientRect().width+(e.key==='ArrowLeft'?40:-40));};
    },
    closeAssetList() {
      if (!this.twinAssetListOpen) return;
      this.twinAssetListOpen = false;
      /* 焦点回到「资产管理」按钮：从哪开的就回哪。不回焦的话键盘用户
         要按几十下 Tab 才能再碰到它（抽屉里的表格有几十个可聚焦元素）。 */
      const back = typeof document !== "undefined"
        ? document.getElementById("seAssetList") : null;
      if (back && typeof back.focus === "function") back.focus();
    },
    /* 抽屉根节点。用 data-testid 而不是类名：`.panel` 全站都是，
       `.twin-asset-list` 是动态挂的，只有 testid 是稳定身份。 */
    assetListEl() {
      if (typeof document === "undefined") return null;
      return document.querySelector('[data-testid="asset-list-panel"]');
    },

    /* 场景：跳到后台新建（场景要设精度级与楼栋楼层，后台表单比 SPA 弹窗省事） */
    twinOpenSceneAdmin() {
      window.open("/admin/twin/twinscene/", "_blank", "noopener");
    },

    runPageToolbar(t) {
      if (!t || !t.action) return;
      const fn = this[t.action];
      if (typeof fn !== "function") {
        this.toastMsg("这个按钮还没有实现：" + t.action, "err");
        return;
      }
      try { fn.call(this); }
      catch (e) { this.toastMsg((e && e.message) || "操作失败", "err"); }
    },

    get canWrite() {
      /* writeAs：隐藏子页（字典项）没有自己的菜单项，权限继承父页。
         不这么写的话 canWrite 恒为 false（menus.find 找不到就判只读），
         表现为"进了字典项页，新增按钮和行内编辑全都不见了" ——
         用户会以为这功能没做。继承的是**父页的 readonly 标记**，不是绕过权限。 */
      const id = (this.cfg && this.cfg.writeAs) || this.view;
      const m = this.me.menus.find((x) => x.id === id);
      return !!(m && !m.readonly);
    },
    dictActionAllowed(action) {
      return dictionaryActionAllowed(this.me, this.view, action, this.canWrite);
    },
    get canCreate() { return this.dictActionAllowed("create"); },
    /* hash 里的 pageId → 实际要打开的视图。
       **只在"该页面确实不在这个角色的菜单里"时才 fallback**，并且把 fallback 的事实
       返回给调用方（调用方负责给用户一句可见提示，不许静默）。
       为什么抽成纯函数：这样可以对**每一个菜单 id** 做遍历断言，
       而不是"手工测一个 products 就宣布修好了"。 */
    resolveWantedView(pageId, menus) {
      const id = String(pageId || "");
      const list = menus || [];
      if (!id) return { want: "home", fallback: false };
      /* ⚠ **菜单没就绪时不许下结论**。
         init 阶段 me.menus 可能还是空数组（异步），这时按"不在菜单里"判 fallback
         会把带参深链永久打到首页 —— 而 pageId 本身是对的
         （所以 `#products?id=15` 会出现"详情打开了、view 还停在 home"这种怪现象）。
         空菜单时只判"页面有没有注册"，权限留给菜单到齐后再判（pendingMenuCheck）。 */
      if (!list.length) {
        if (PAGES[id]) return { want: id, fallback: false, pendingMenuCheck: true };
        return { want: "home", fallback: false, pendingMenuCheck: true };
      }
      if (list.some((m) => m.id === id)) return { want: id, fallback: false };
      /* 已移除菜单入口、但页面与路由仍在的页（反例：入库单/出库单/移库单/设备监控/仓储作业）。
         它们的功能已并进「出入库管理」「任务与设备」，侧边栏不再出现；
         但**书签与别人转的链接可能还是 #inbound 这种**，所以要允许直达 ——
         否则用户点开旧链接会落首页，还以为系统坏了。
         权限仍由后端接口保证（不在这里放行任何写操作）。 */
      if (PAGES[id] && PAGES[id].noMenu) {
        return { want: id, fallback: false, noMenu: true };
      }
      /* 隐藏子页（如 dict-items）退到父页 —— 它们本来就不在菜单里，不算 fallback */
      if (PAGES[id] && PAGES[id].writeAs) return { want: PAGES[id].writeAs, fallback: false };
      return { want: "home", fallback: true };
    },

    /* hash 变化 → 切视图。**必须幂等**：
       若 hash 在 init 未完成时就被写入，本方法会被触发一次，init 末尾还会 set 一次；
       没有守卫就会出现"同一页 loadView 跑两次"（列表闪一下、请求翻倍）。
       守卫两层：① 同一个 hash 串只处理一次；② 目标视图等于当前视图就不动。 */
    async onHashChange(rawHash) {
      const parsed = parseHash(rawHash == null ? currentFragment() : rawHash);
      const raw = parsed.raw;
      if (!raw) return false;
      /* ⚠ 守卫比的是**整段 hash（含 query）**，不是 pageId：
         `#products?id=12` 与 `#products?id=13` 是两个不同的 hash，
         只比 pageId 会让"从 A 产品直接跳到 B 产品"被守卫挡住、毫无反应。 */
      if (raw === this._lastHashId) return false;
      this._lastHashId = raw;
      const id = parsed.view;
      const qs = raw.indexOf("?") < 0 ? "" : raw.slice(raw.indexOf("?") + 1);
      const qid = parsed.id;
      /* 二级页：`#products?id=<pk>` —— 在列表页上打开该产品详情 */
      if (qid && id === "products") {
        /* ⚠ **先切视图，再开详情**。
           这两步的顺序是被真实 bug 逼出来的：从外部首次进入时 view 还是 home，
           旧代码直接 openProductDetail() 就 return —— 结果"详情开了、页面停在首页"
           （dbg 里 viewBefore="home" 就是证据）。内页点进来时 view 已经是 products，
           所以这个缺陷只在"外部粘贴地址首次打开"时暴露。
           反过来（先开详情再 go）也不行：go() 里的 loadView 会把刚开的详情冲掉。 */
        if (this.view !== id) await this.go(id);
        if (!this.prodDetail.open || String((this.prodDetail.p || {}).id) !== String(qid)) {
          await this.openProductDetail(Number(qid));
        }
        /* 这里假设视图已经切到 products —— 若将来有人把上面那行 go() 挪走/删掉，
           就会变成"详情开了、页面停在原页"（2026-10-19 的真实 bug）。 */
        return true;
      }
      const want = this.resolveWantedView(id, this.me && this.me.menus);
      if (want.fallback) return false;
      /* 派工单页的 ?workshop= 要在 hashchange 时生效：
         · 同页只换车间 → 直接 selectDispatchWorkshop（不重建视图，保住展开态与滚动）
         · 跨页进派工单 → 作为 preset 传给 go，go 会把参数写回 hash */
      let ws = "";
      try { ws = new URLSearchParams(qs).get("workshop") || ""; } catch (e) { ws = ""; }
      /* 出入库管理：?type= 与 ?workshop= 同形状 ——
         同页只换类型时直接 setWmsOrderType（不重建视图）；跨页则随 go 传下去。 */
      let wt = "";
      try { wt = new URLSearchParams(qs).get("type") || ""; } catch (e) { wt = ""; }
      if (want.want === "wms_orders") {
        if (wt && !["all", "inbound", "outbound", "transfer"].includes(wt)) {
          this.toastMsg("URL 里的单据类型「" + wt + "」不存在，已回到「全部」", "warn");
          wt = "";
          this.writeWmsOrderTypeHash("all");
        }
        /* 不带 type 代表全部，不能沿用上一次的筛选。 */
        const type = wt || "all";
        if (this.view !== "wms_orders") await this.go("wms_orders", { type });
        else await this.setWmsOrderType(type);
        return true;
      }

      /* 自动排产的视角参数 ?tab=gantt（2026-10-21）。
         与上面两个同形状：跨页进排产 → 先把视角定下来再 go（go 会把
         tab 写回 hash，否则 loadView 里读到的还是旧视角）；已在排产页 →
         只切视角，不重建视图（保住甘特已加载的记录与滚动位置）。 */
      let stab = "";
      try { stab = new URLSearchParams(qs).get("tab") || ""; } catch (e) { stab = ""; }
      if (want.want === "scheduling" && (stab === "gantt" || stab === "list")) {
        if (this.view !== "scheduling") {
          this.scheduling.tab = stab;
          await this.go("scheduling");
        } else {
          this.setSchedTab(stab);
        }
        return true;
      }

      if (want.want === "dispatches" && ws) {
        /* 同样的问题：从外部首次进入时 view 还是 home，
           旧代码只换 filters 就返回 → "车间选了、页面停在首页"。
           已在派工单页时才走"只换车间"（不重建视图，保住展开态与滚动）。 */
        if (this.view !== "dispatches") await this.go("dispatches", { workshop: ws });
        else if (ws !== this.filters.workshop) await this.selectDispatchWorkshop(ws);
        /* 同上：这里假设视图已经切到 dispatches。删掉上面的 go() 就会退回那个 bug。 */
        return true;
      }
      if (want.want === "orders") {
        const overdue = new URLSearchParams(qs).get("overdue") === "1";
        if (this.view !== "orders" || (!!this.filters.overdue) !== overdue) await this.go("orders", overdue ? {overdue:"1"} : {});
        return true;
      }
      if (want.want === this.view) return false;
      this.go(want.want, (want.want === "dispatches" && ws) ? { workshop: ws } : undefined);
      return true;
    },

    /* 字段级权限：me.permissions 是 Django 的 "app.action_model" 全集。
       hasPerm('om.change_salesorder') —— 超级用户拿的是全集，所以恒真。
       没有权限时**置灰而不是隐藏**：用户要知道"有这个字段但我改不了"，
       隐藏会让人以为系统没这个概念。 */
    hasPerm(p) {
      if (!p) return true;
      const list = this.me.permissions || [];
      if (this.me.is_superuser) return true;
      return list.indexOf(p) >= 0;
    },
    /* 表单字段是否可编辑：只读角色 / 无字段权限 -> 置灰 */
    fieldLocked(f) {
      /* 永久只读：**不是权限问题，是写侧不接受**（后端 WRITABLE_FIELDS 没有它，
         DRF 对只读字段静默丢弃：填 5.5 → 200 → 刷新回 0）。
         必须由前端表现为"改不了"，否则就是"能填但存不上"——比只读更糟。 */
      if (f && f.alwaysReadOnly) return true;
      if (f && f.perm && !this.hasPerm(f.perm)) return true;
      /* 仅创建可写（编码类 / 客户 / 产品 / 供应商）：
         改单时置灰。后端 serializer 对这些字段是 CREATE_ONLY —— 改单传了
         也会被静默忽略。前端如果还能改，用户会以为改成功了，
         这种"静默失败"比直接报错难查得多。
         dlg.row 非空 = 编辑已有记录（openForm(row) 里 row||null）。 */
      if (f && f.createOnly && this.dlg && this.dlg.row) return true;
      /* 由**数据**决定的置灰（不是权限）：例如报工弹窗的派工单 ——
         工单没有派工单时这一栏没有可选项，置灰并配一句 lockedNote 说明原因。
         与权限置灰分开，是因为提示语不同："需要编辑权限"会让人去申请权限，
         而这里其实是"没有可选项"。 */
      if (f && f.locked) return true;
      return false;
    },

    /* 下拉字段变化后的联动，集中一处。
       以前这段是写在 base.html 的 @change 属性里的三元表达式：
       每加一种联动就嵌深一层，而且新增联动必须改 HTML（模板没有测试盯着）。
       挪到 JS 里之后，联动规则和字段配置（PAGES）在同一个文件，改一处就够。 */
    onFieldChange(f) {
      /* 用户表单选「所属部门」→ 按部门模板预填角色（P2，2026-11-12）。
         只挂在 onFieldChange 而不另加 @change：通用表单已经把 select 的
         change 统一转到这里，再加一个监听就是"同一动作两个入口"。 */
      if (this.view === "users" && this.dlg && this.dlg.mode === "form"
          && f && f.key === "department_id") {
        this.applyDeptTemplate();
        return;
      }
      if (f && f.key === "dispatch" && this.dlg && this.dlg.mode === "report") {
        this.onFieldInput({key: "qty"});
        this.loadReportBatches();
      }
      if (f && f.key === "quality_batch" && this.dlg && this.dlg.mode === "report") {
        this.onFieldInput({key: "qty"});
      }
      if (this.dlg && this.dlg.mode === "form" && this.view === "workorders"
          && !this.dlg.row && f && f.key === "sales_order") {
        const order = (this.dlg.workOrderSalesOrders || []).find(
          (o) => String(o.id) === String(this.dlg.values.sales_order));
        this.dlg.values.product = order ? String(order.product) : "";
        this.dlg.fields = this.dlg.fields.map((field) => field.key === "product"
          ? Object.assign({}, field, { locked: !!order,
              lockedNote: order ? "产品由销售订单确定" : "" }) : field);
        this.loadWorkOrderRoutes();
        return;
      }
      if (this.dlg && this.dlg.mode === "form" && this.view === "workorders"
          && !this.dlg.row && f && f.key === "product") {
        this.loadWorkOrderRoutes();
        return;
      }
      if (this.dlg && this.dlg.mode === "form" && this.view === "workorders"
          && !this.dlg.row && f && f.key === "production_plan") {
        const plan = (this.dlg.productionPlans || []).find((p) => String(p.id) === String(this.dlg.values.production_plan));
        if (plan) this.dlg.values.route = String(plan.route);
        this.dlg.fields = this.dlg.fields.map((field) => field.key === "route"
          ? Object.assign({}, field, {locked: !!plan, lockedNote: plan ? "工艺路线由生产方案确定" : ""}) : field);
        return;
      }
      /* 派工单编辑：机台清空/改动后刷新"不能开工"的提示 */
      if (this.dlg && this.dlg.mode === "form" && this.view === "dispatches"
          && f && f.key === "machine") {
        this.setDispatchMachineHint();
        return;
      }
      /* 组织架构·员工：换部门要换岗位下拉（岗位必须属于该部门） */
      if (this.dlg && this.dlg.mode === "employee" && f && f.key === "org_unit") {
        this.onEmployeeUnitChange();
        return;
      }
      /* 「追加」型下拉（addTo）：这一栏是**动作**，不是值。
         选中一项 -> 追加到目标字段 -> 自己立刻清空。
         为什么这么绕：模板里的 select 只能单选，没有多选控件，而角色的
         112 个权限 codename 靠手打不现实。用"选一个加一个"的交互，
         在不改模板的前提下把可选值变成可点的 —— 这是本轮多选的降级方案，
         等允许改模板时整块换成真正的多选控件（后端契约不用动）。 */
      if (f && f.addTo) {
        this.appendMulti(f);
        return;
      }
      if (f.key === "workshop" && this.dlg.mode === "dispatch") {
        /* 只剩派工弹窗有车间联动。转单弹窗已经没有车间字段了（单据层级使然）。 */
        this.onConvertWorkshop();
      } else if (f.key === "machine_id") {
        this.syncMachineOptions();
      } else if (f.key === "customer") {
        this.fillFromCustomer();
      } else if (f.key === "product") {
        this.syncEntryUnitOptions();
      }
    },

    /* 下单单位联动（2026-11-30）：只给**当前产品能用**的单位。
       根因：下拉原来绑全量 uom 字典（7 项），用户给"自封骨袋（万个）"选了"米"，
       后端按物料可用单位校验必然拒绝 —— 报错还让用户"去配换算"，而米/万个
       根本不是同一维度，配不出来。可用单位由 /mdm/choices 的 products[].available_units
       下发（后端校验同一份口径），这里只做显示过滤，不发第二次请求（C-004）。
       编辑态：产品是 createOnly 不会变；仍按现值初始化一次，且永不自动改值。 */
    syncEntryUnitOptions() {
      const dlg = this.dlg;
      if (!dlg || dlg.mode !== "form" || this.view !== "orders") return;
      const eu = (dlg.fields || []).find(f => f.key === "entry_unit");
      if (!eu) return;
      const pid = String(dlg.values.product || "");
      const product = (this.choices.products || []).find(p => String(p.value) === pid);
      const units = (product && product.available_units) || [];
      const labelOf = (code) => {
        const hit = (this.choices.units || []).find(u => u.value === code || u.code === code);
        return hit ? (hit.label || hit.value) : code;
      };
      // 空选项 = 基本单位（后端 nullWhenBlank 处理），保留"留空=基本单位"语义。
      const options = [{value: "", label: "留空 = 基本单位"}]
        .concat(units.filter(Boolean).map(code => ({value: code, label: labelOf(code)})));
      dlg.fields = dlg.fields.map(f => f.key === "entry_unit"
        ? Object.assign({}, f, {options}) : f);
      // 新建态：已选单位若不在新产品的可用集合里就清空 —— 留着必被后端拒（C-37 不给人必错的路）。
      // 编辑态不动值：历史单据的录入单位可能已停用换算，但它是事实，不擅自改（只让下拉显示不全时仍能读）。
      const current = String(dlg.values.entry_unit || "");
      if (!dlg.row && current && units.length && !units.includes(current)) {
        dlg.values.entry_unit = "";
        if (dlg.hint !== undefined) dlg.hint = "产品已更换：原下单单位不适用于新产品，已清空，请重新选择";
      }
    },

    async loadWorkOrderRoutes() {
      const dialog = this.dlg;
      const product = String(this.dlg.values.product || "");
      this.dlg.values.route = "";
      this.dlg.values.production_plan = "";
      this.dlg.productionPlans = [];
      this.dlg.fields = this.dlg.fields.map((f) => f.key === "route"
        ? Object.assign({}, f, { options: [], locked: false }) : f.key === "production_plan"
          ? Object.assign({}, f, {options: []}) : f);
      if (!product) return;
      try {
        let url = B + "/mdm/routes/?product=" + encodeURIComponent(product);
        const allRoutes = [];
        while (url) {
          const result = await API.get(url);
          allRoutes.push(...pickList(result).items);
          url = result.next || "";
        }
        if (this.dlg !== dialog || this.view !== "workorders" ||
            String(this.dlg.values.product || "") !== product) return;
        const routes = allRoutes.filter((r) => r.is_active);
        this.dlg.fields = this.dlg.fields.map((f) => f.key === "route"
          ? Object.assign({}, f, { options: routes.map((r) => ({
              value: String(r.id), label: r.name + " · " + r.version,
            })) }) : f);
        if (!routes.length) this.dlg.topErr = "该产品没有启用的工艺路线，请先维护工艺路线。";
        else this.dlg.topErr = "";
        const plans = await this.pdVersionPages(B + "/mdm/production-plans/?product=" + encodeURIComponent(product) + "&state=confirmed");
        if (this.dlg !== dialog || String(this.dlg.values.product || "") !== product) return;
        this.dlg.productionPlans = plans;
        this.dlg.fields = this.dlg.fields.map((f) => f.key === "production_plan"
          ? Object.assign({}, f, {options: plans.map((p) => ({value: String(p.id), label: p.name + " · " + p.revision_version + " · " + p.code}))}) : f);
      } catch (e) {
        if (this.dlg === dialog && this.view === "workorders" &&
            String(this.dlg.values.product || "") === product)
          this.dlg.topErr = this.failMsg(e) || "工艺路线加载失败，请重新选择产品。";
      }
    },

    async loadWorkOrderSalesOrders() {
      const dialog = this.dlg;
      const keyword = String(dialog.values._order_search || "").trim();
      const request = dialog.orderSearchRequest = (dialog.orderSearchRequest || 0) + 1;
      try {
        const result = await API.get(B + "/om/orders/?kw=" + encodeURIComponent(keyword));
        if (this.dlg !== dialog || this.view !== "workorders" ||
            request !== dialog.orderSearchRequest ||
            String(dialog.values._order_search || "").trim() !== keyword) return;
        const list = pickList(result);
        const orders = list.items.slice();
        const selected = (dialog.workOrderSalesOrders || []).find(
          (o) => String(o.id) === String(dialog.values.sales_order));
        if (selected && !orders.some((o) => o.id === selected.id)) orders.unshift(selected);
        dialog.workOrderSalesOrders = orders;
        if (dialog.topErr === "销售订单加载失败，请修改搜索条件重试。") dialog.topErr = "";
        dialog.fields = dialog.fields.map((f) => f.key === "sales_order"
          ? Object.assign({}, f, {options: orders.map((o) => ({
              value: String(o.id), label: o.order_no + " · " + o.product_name,
            }))}) : f);
        dialog.hint = list.total > list.items.length
          ? "显示前 " + list.items.length + " 条，请输入订单号或产品名称缩小范围。"
          : (list.total ? "" : "未找到销售订单，请调整搜索条件。 ");
      } catch (e) {
        if (this.dlg === dialog && request === dialog.orderSearchRequest)
          dialog.topErr = "销售订单加载失败，请修改搜索条件重试。";
      }
    },

    /* ---------------- 部门模板预填（P2，2026-11-12） ----------------
       选了部门之后，把该部门的默认角色带进 role_ids。

       ## 为什么只在**新建**态覆盖，编辑态只给提示

       `role_ids` 是全量覆盖语义（PUT 一次空数组 = 静默清权，项目里踩过一次）。
       编辑态换部门是**调岗**，不是改权限：自动覆盖会把这个人在原部门攒下的
       角色一笔勾掉，而用户只是想改个部门。所以编辑态只显示"该部门默认角色
       是 X、Y，需要请手工追加"，不动已有值。

       ## 为什么用 code 反查，不用部门名

       部门名带斜杠且会改（"工艺部/研发部"），模板的键是 `OrgUnit.code`。
       按名字查的后果是改一次名字，模板静默失效且没人报错。 */
    applyDeptTemplate() {
      if (!this.dlg || !this.dlg.values) return;
      const id = this.dlg.values.department_id;
      if (id === "" || id === null || id === undefined) return;
      const opt = (this.choices.org_depts || [])
        .find((x) => String(x.value) === String(id));
      if (!opt) return;
      const tpl = (this.deptTemplates.depts || [])
        .find((d) => d.org_code === opt.code);
      if (!tpl || !tpl.roles || !tpl.roles.length) {
        this.dlg.hint = tpl && tpl.source === "none"
          ? `「${opt.label}」还没配默认角色，可在组织架构页设置；也可直接在下方手工追加`
          : `「${opt.label}」暂无对应岗位角色（可在角色权限页新建一个再回这里配模板）`;
        return;
      }
      const roleOpts = this.choices.roles || [];
      const ids = tpl.roles.map((name) => {
        const hit = roleOpts.find((x) => x.label === name
                                      || String(x.value) === String(name));
        return hit ? String(hit.value) : "";
      }).filter(Boolean);
      if (!ids.length) {
        this.dlg.hint = `「${opt.label}」的默认角色没能在角色清单里找到 id，请手工选择`;
        return;
      }
      if (this.dlg.row) {
        /* 编辑态：只提示，不覆盖。见方法头注释。 */
        this.dlg.hint = `「${opt.label}」默认角色：${tpl.roles.join("、")}`
          + "。编辑态不自动改角色，需要请在上方手工追加";
        return;
      }
      this.dlg.values.role_ids = ids.join(",");
      this.dlg.hint = `已按「${opt.label}」模板带入 ${ids.length} 个角色：`
        + tpl.roles.join("、") + "（可修改）";
    },

    /* 把「追加」下拉选中的值并入目标多选字段（逗号串），然后清空自己。
       清空是必须的：不清空的话再次选中同一个值不会触发 change，
       用户会以为"点了没反应"。 */
    appendMulti(f) {
      const raw = this.dlg.values[f.key];
      if (raw === "" || raw === undefined || raw === null) return;
      const num = !!f.multiNum;
      const add = splitMulti(raw, num);
      const cur = splitMulti(this.dlg.values[f.addTo], num);
      add.forEach((x) => { if (cur.indexOf(x) < 0) cur.push(x); });
      this.dlg.values[f.addTo] = cur.join(",");
      this.dlg.values[f.key] = "";
      /* 提示条回显"现在有哪些"：文本框里是一串 id/codename，
         光看数字不知道自己加对没加对。 */
      const opts = f.options || [];
      const names = cur.map((v) => {
        const o = opts.find((x) => String(x.value) === String(v));
        return o ? o.label : String(v);
      });
      this.dlg.hint = cur.length
        ? "已选 " + cur.length + " 项：" + names.join("、")
        : "尚未选择任何项";
    },

    /* 选客户 → 自动带出收货信息（联系人/电话/地址）。

       为什么换客户要**整组覆盖**，而不是"只填空字段"：
       收货地址属于客户，换了客户却留着上一家的地址，是最危险的一种残留——
       用户以为已经跟着变了，结果货发到旧地址。
       已手动改过也覆盖：改单时不会触发（customer 是 createOnly，
       编辑态被 fieldLocked 置灰），所以只影响"新建时换客户"这一种情形。

       数据来源与后端 create() 是同一份口径（SalesOrder.ship_to_defaults_from）：
       前端带出来给用户看，后端在客户没指定时兜底 —— 两边不会打架。 */
    fillFromCustomer() {
      const id = String(this.dlg.values.customer || "");
      const opt = (this.choices.customers || [])
        .find((c) => String(c.value) === id);
      if (!opt) return;
      this.dlg.values.ship_to_address = opt.address || "";
      this.dlg.values.ship_to_contact = opt.contact || "";
      this.dlg.values.ship_to_phone = opt.phone || "";
      const days = Number(opt.payment_days || 0);
      this.dlg.hint = days > 0
        ? "客户「" + opt.name + "」账期 " + days + " 天，收货信息已带出"
        : "客户「" + opt.name + "」现结，收货信息已带出";
    },
    get scopeText() {
      if (this.me.workshops_all) return "数据范围：全部车间";
      const n = (this.me.workshops || []).length;
      return n ? "数据范围：" + n + " 个车间" : "数据范围：未授权车间";
    },
    /* 车间范围不能推断全局资料的访问权限；空列表只提示核对数据范围。 */
    get noWorkshopScope() {
      return !this.me.workshops_all && (this.me.workshops || []).length === 0;
    },
    get hasFilter() {
      return !!this.kw || Object.keys(this.filters).some((k) =>
        !(k === "dict_type" && (this.view === "dict-items" || (this.cfg && this.cfg.dictTypeCode))) && this.filters[k]);
    },
    get emptyKind() {
      if (this.hasFilter) return "filtered";
      if (this.noWorkshopScope) return "unauth";
      return "nodata";
    },
    /* 本页每页条数。**默认 20 是全站口径**（后端 DRF PAGE_SIZE=20，只认 page 参数）；
       个别页可以在 PAGES 里写 `pageSize: 50` 覆盖，前提是那个接口**自己支持
       page_size 参数**（孪生三个接口就是，见 PAGES.twin_assets 注释）。
       为什么不直接把 PAGE_SIZE 改成 50：全站列表接口都靠 page 翻页，
       改了 pageSize 而接口不认 page_size，会让"第 2 页"从第 21 条变成第 51 条 ——
       中间 30 条永远看不到，而且不报错。所以改成"按页覆盖"，默认行为零变化。 */
    get pageSize() { return (this.cfg && this.cfg.pageSize) || PAGE_SIZE; },
    get pageCount() { return Math.max(1, Math.ceil(this.total / this.pageSize)); },
    /* 行操作：先按 show() 过滤，再按只读角色屏蔽写操作。
       注意顺序 —— 原来是"先 push 编辑、再判只读"，虽然结果一样（只读时整个
       返回 []），但 `edit` 会在 canWrite 为 false 时被 push 进临时数组，
       一旦以后有人把 return [] 挪到 push 之前就会漏出编辑入口。
       现在改为**先判权限再拼装**，权限判断只有一处出口。 */
    visibleActions(row) {
      const c = this.cfg;
      if (!c) return [];
      /* expand 不渲染成操作列按钮：它改由**行首的线框小三角**承担
         （对齐 unfold 的 changelist —— 用户原话「这个用户很好理解，不需要文案」）。
         但它仍保留在 cfg.rowActions 里，因为：
           · hasSubRows 靠"存在 expand 动作"判定本页有没有子表；
           · WRITE_ACTIONS 白名单与只读角色的 readOnlyOk 判定都还认这个 key。
         删掉定义 = 把子行机制一起关掉，不是"只去掉一个按钮"。 */
      const acts = (c.rowActions || [])
        .filter((a) => !a.expand)
        .filter((a) => !a.show || a.show(row));
      /* 只读角色：一律不给写操作入口。
         例外是 readOnlyOk 的动作（如工艺路线画布的只读查看）——
         只读用户也应该能看到工序图，只是不能保存。隐藏它等于把
         "只读"做成"什么都看不到"，用户会误以为系统没有这个功能。 */
      if (!this.canWrite) return acts.filter((a) => a.readOnlyOk);
      /* 有表单配置时自动补一个"编辑"入口（原先根本没法改已有记录）。
         editForm：**只改单、不给新增**的页面（派工单）用这个键 ——
         模板的「新增」按钮只认 cfg.form，所以 editForm 不会造出一个
         "手工建派工单"的绕过口（那会跳过防超派的行锁与总量校验）。 */
      /* 2026-11-10 F4：配置层若已显式声明 edit（categories / units /
         twin_assets / twin_scenes 等），这里再 push 一次就会产出两个
         key="edit" 的动作；base.html:1513 用 x-for :key="a.key" 渲染，
         重复 key 会让 Alpine 复用错 DOM 节点，点了「编辑」可能落到另一行。
         ⚠ 判重放在框架层，不靠「把那几页的显式声明删掉」：
         以后新增页面照样会踩，而且删声明会连带改掉按钮顺序。 */
      if ((c.form || c.editForm) && !acts.some((a) => a.key === "edit")) {
        acts.push({ key: "edit", label: "编辑" });
      }
      const permittedActs = acts.filter((a) => !["edit", "del"].includes(a.key) || this.dictActionAllowed(a.key));
      /* last：不可逆动作（删除）一律排到最后。
         删除按钮排在「编辑」左边时，车间触屏上误触一次就真删了；
         排序规则放在这里，各页面不用自己小心"别把删除写前面"。 */
      return permittedActs.filter((a) => !a.last).concat(permittedActs.filter((a) => a.last));
    },
    /* 按钮是否置灰：PAGES 里 action.disabled(row) 返回 true 即置灰。
       置灰 + title 说明原因，比直接隐藏友好（用户知道功能存在只是现在不能点）。 */
    actDisabled(a, row) {
      /* selfGuard：删除类动作必须挡住「删自己」。
         后端也会 400（sysviews: 不能删除自己的账号），但让按钮直接置灰
         比点一下再看到红字好。这个判断需要 me.id，而 PAGES 里的
         disabled 箭头函数拿不到 this（它是普通对象字面量），所以只能放这儿。 */
      if (a && a.selfGuard && this.me && row && row.id === this.me.id) return true;
      return !!(a && a.disabled && a.disabled(row));
    },
    hasActions(row) { return this.visibleActions(row).length > 0; },
    get showActionCol() {
      const c = this.cfg;
      /* ⚠ 判据不能只看 `cfg.rowActions`：`visibleActions()` 在"有 form"的页面会
         **自动补一个编辑入口**，于是 roles / organization 这类"有表单、没写 rowActions"
         的页明明有点得进去的动作，这里却早退成 false —— 结果操作列被藏起来，
         用户报的正是"选中角色后没有按钮能进去改权限"。
         判据只留一个：**本页对当前角色确实有可见动作**（由 visibleActions 统一算）。 */
      if (!c) return false;
      /* 操作列什么时候出现：**本页确实有对当前角色可见的入口**。
         两种情况要分开看，混成一个 `ops.length > 0` 是不够的（也不安全）：
           · 可写角色：只要有可见动作就出列；
           · 只读角色：只有 readOnlyOk 的动作（如工序图、展开派工）才该露出。
             如果写成"有 ops 就出列"，一旦 visibleActions 以后不再按权限
             过滤，只读角色就会在每个可写页面看到一个**一个按钮都没有的空
             「操作」列** —— 看起来像页面坏了。
         visibleActions() 里已经做过权限过滤，所以这里的 readOnlyOk 判断是
         第二道显式表达（防的是"以后有人把过滤挪走"），不是重复逻辑。 */
      const canWrite = this.canWrite;
      return this.rows.some((r) => {
        const ops = this.visibleActions(r);
        return ops.length > 0 &&
          (canWrite || ops.some((o) => o.readOnlyOk));
      });
    },

    /* preset：跳转时预置筛选条件（首页 KPI 点进去要带筛选，如「待入库」） */
    async go(id, preset) {
      if (id !== "smart_workbench") disposeWorkbenchCharts();
      /* 外链型菜单：PAGES 里只声明 `href`、不声明 endpoint 的项
         （目前只有 `twin` 数字孪生大屏 —— 它是独立页 /app/twin/，
         不 extends base.html，因为它是给大屏机全屏用的，不需要侧边栏）。
         这类菜单直接整页跳转，不进 SPA 的视图切换流程。 */
      const target = PAGES[id];
      if (target && target.href) {
        window.location.href = target.href;
        return;
      }
      const same = this.view === id;
      this.abortList();
      /* 离开「系统运维」就停掉 10 秒自动刷新。
         为什么放在这里而不是各页的加载函数里：定时器不认页面，
         没有这一行它会一直打请求 —— 而这种泄漏在界面上完全看不出来。 */
      if (id !== "ops") this.stopOpsTimer();
      if (id === "twin_assets") this.twinWorkbenchOpen = true;
      this.view = id;
      /* 切到哪一页就把哪一页的页签补上（已存在则不动）。放在 view 赋值之后：
         页签的选中态是按 view 判的，先建页签再改 view 会有一次空闪。 */
      this.openTab(id);
      /* 跳到哪一页就把那一页所在的分组展开（见 expandNavGroupForView 的注释） */
      this.expandNavGroupForView(id);
      this.page = 1; this.kw = "";
      this.filters = preset ? Object.assign({}, preset) : {};
      this.listError = "";
      /* 上一页接口给的口径说明不能跟着过来（切到 home 这种不发列表请求的页面时
         没有 loadList 帮我们清，就会一直挂着别人的 note）。 */
      this._listNote = "";
      this.clearNotice();
      /* 派工单页：hash 里要带上车间参数，否则切页/回退后"选中的车间"就丢了
         （原来无条件写 "#"+id，是 B 场景参数被清的根因之一）。 */
      /* 写 hash 时**保留已知页面的查询参数**。
         为什么必须逐个列：go() 原来只拼 "#"+id，参数一律丢；
         而 init 早期的"菜单到齐后补解析"会调 go()（那时 view 还是 home），
         于是 #wms_orders?type=transfer 被改写成 #wms_orders —— 合法参数被清掉。
         （team-lead 实测到的那条就是这条路，不是"校验判了非法"。） */
      let suffix = "";
      if (id === "dispatches") {
        const wsKeep = (preset && preset.workshop) || this.filters.workshop || "";
        if (wsKeep) suffix = "?workshop=" + encodeURIComponent(wsKeep);
      } else if (id === "wms_orders") {
        const tKeep = (preset && preset.type) || this.wmsOrders.type || "";
        if (tKeep && tKeep !== "all") suffix = "?type=" + encodeURIComponent(tKeep);
      } else if (id === "orders" && preset && preset.overdue === "1") {
        suffix = "?overdue=1";
      } else if (id === "scheduling") {
        /* 排产页的视角也要留在 hash 里（2026-10-21）：
           刷新 / 后退 / 从别页跳回来都该落在同一个视角。
           默认 list 不写参数，保持 `#scheduling` 这个既有深链不变。 */
        const tabKeep = this.scheduling.tab || "";
        if (tabKeep === "gantt") suffix = "?tab=gantt";
      }
      /* replaceState 不触发 hashchange：跨页时清除上一页的去重标记，
         否则返回之前相同的深链会被误当成重复事件。 */
      if (this._lastHashId && parseHash(this._lastHashId).view !== id) this._lastHashId = "";
      history.replaceState(null, "", "#" + id + suffix);
      if (id === "orders") this._lastHashId = id + suffix;
      if (same) await this.loadView(); // 同页跳转也要按新筛选重新拉
      else await this.loadView();
    },
    async reload() { await this.loadView(); },

    /* 跳到指定页面并**定位到某张单**（2026-10-19：排产页的「工单号」「去补」都用它）。

       ⚠ 不要用 go(id, {no}) —— go 的第二个参数是**列表筛选条件**，
       传 {no: ...} 只会变成 filters.no 发给后端（后端不认识这个参数，静默忽略），
       单号定位点根本不会触发。实测症状：点了工单号，确实跳到了生产工单页，
       但列表没定位、也没高亮，看起来像"链接只是跳页，没起作用"。
       这里显式走 applyDeepLink —— 与手输 `#workorders?no=<单号>` 是同一条路。

       先把 hash 写上再消费：刷新页面 / 浏览器后退仍能复现这次定位。
       消费完再把 query 抹掉，避免下次进页面又定位一次（与 init 的做法一致）。 */
    async goNo(pageId, no) {
      await this.go(pageId);
      if (!no) return;
      try {
        history.replaceState(
          null, "", "#" + pageId + "?no=" + encodeURIComponent(no));
      } catch (e) { /* 沙箱/隐私模式下可能不支持，忽略 */ }
      await this.applyDeepLink(pageId, no);
      try { history.replaceState(null, "", "#" + pageId); } catch (e) { /* 忽略 */ }
    },

    /* ---------- 菜单项的两个小判定（模板直接用） ----------
       外链型菜单：PAGES 里只写 href、不写 endpoint（目前只有 twin 数字孪生大屏）。
       为什么要单独判：这类页是**独立整页**（自己的主题、ECharts、30s 轮询），
       不属于 SPA 的视图切换，点了必须整页跳转；如果按普通菜单塞进 view，
       会得到一块空白内容区（PAGES 里没有对应的列表/表单可渲染）。 */
    menuHref(m) {
      const p = m && PAGES[m.id];
      return (p && p.href) ? p.href : "#";
    },
    menuExternal(m) {
      const p = m && PAGES[m.id];
      return !!(p && p.href);
    },

    /* ================= 单据追溯抽屉 =================
       为什么用抽屉而不是新页面：追溯是"在当前上下文里看一眼这张单子怎么来的"，
       跳走再跳回来会丢列表的页码和筛选条件（车间现场经常要反复核对）。 */

    /* 打开追溯。soft=true 用于"不确定这个编码是不是产品"的场景
       （库存/流水的 material_code）：404 静默返回不打扰用户。 */
    async openTrace(docType, docNo, soft, stageKey) {
      if (!docType || !docNo) return;
      const body = document.querySelector(".trace-box .trace-bd");
      if (body) body.scrollTop = 0;
      this.trace = {
        open: true, loading: true, err: "",
        docType: docType, docNo: String(docNo), data: null,
      };
      try {
        const d = await API.get(B + "/trace/" + docType + "/" +
                                encodeURIComponent(String(docNo)) + "/");
        /* 同一时刻可能已经打开了别的单据（连点两行），
           丢弃过期响应，否则会把 A 单据的数据显示在 B 的标题下。 */
        if (this.trace.docNo !== String(docNo) || !this.trace.open) return;
        this.trace.data = d;
        this.trace.err = "";
        if (stageKey) {
          const stageIndex = (d.stages || []).findIndex(stage => stage.key === stageKey);
          if (stageIndex >= 0) this.$nextTick(() => {
            if (!this.trace.open || this.trace.docType !== docType || this.trace.docNo !== String(docNo)) return;
            const body = document.querySelector(".trace-box .trace-bd");
            const target = body && body.querySelectorAll(".tl > .tl-node")[stageIndex];
            if (target) body.scrollTop += target.getBoundingClientRect().top - body.getBoundingClientRect().top;
          });
        }
      } catch (e) {
        if (this.trace.docNo !== String(docNo) || !this.trace.open) return;
        if (soft && e && e.status === 404) {
          this.trace = { open: false, loading: false, err: "",
                         docType: "", docNo: "", data: null };
          this.toastMsg("未找到可查看的产品追溯信息", "warn");
          return;
        }
        this.trace.err = this.failMsg(e) ||
          "单据不存在，或不在你的数据范围内";
      } finally {
        if (this.trace.docNo === String(docNo)) this.trace.loading = false;
      }
    },
    async reloadTrace() {
      if (!this.trace.docNo) return;
      return this.openTrace(this.trace.docType, this.trace.docNo, false);
    },
    closeTrace() {
      this.trace = { open: false, loading: false, err: "",
                     docType: "", docNo: "", data: null };
    },

    async loadView() {
      if (this.view === "wms_orders") this.syncWmsOrderTypeFromHash();
      /* 切到哪一页就恢复哪一页的列宽（每页独立存，互不影响）。
         放在唯一入口 loadView 里，go() / 首屏 / 刷新 / hash 变化都覆盖到。 */
      this.loadColW();

      /* 离开 BOM 维护页就把行明细状态清掉（2026-10-27）。
         为什么必须清：那份状态里带着"这张单能不能改"（bomLines.editable）。
         SPA 不重载文档，留着旧值会出现两种静默错误：
           · 在产品档案的 BOM 树浮层里改行，被"已审核不能改"的旧状态挡住；
           · 反过来，已审核的单被放行一次，点了才红。
         判据用 view 而不是"从哪来"：从任何一页进来都幂等。 */
      if (this.view !== "boms" && this.bomLines.open) this.closeBomLines();

      /* 仓库大屏的轮询挂在**页面生命周期**上（2026-10-19）。
         SPA 切页不刷新浏览器，所以：
           · 进大屏 → mount() 起 30 秒轮询；
           · 离开大屏 → unmount() 停掉。不停的话每进一次就多一个定时器，
             来回切十次就是十个并发请求，而且用户在别的页面也在被刷。
         mount 必须等 Alpine 把 x-if 分支渲染出来（$nextTick）——
         否则 #wmsScreen 还不存在，$("wmsScreen") 返回 null，整块屏空白。
         判据用"当前 view 是不是它"而不是"从哪来"：这样从任何页进来都先
         unmount 一遍，幂等且不用记上一个 view。 */
      if (window.WmsScreen) {
        if (this.view === "wms_screen") {
          this.$nextTick(function () { window.WmsScreen.mount(); });
        } else {
          window.WmsScreen.unmount();
        }
      }
      /* 生产大屏同理（2026-10-21）：进来起 30s 轮询、离开停。
         不这么写的话，来回切十次就是十个定时器同时打接口。 */
      if (window.ProductionScreen) {
        if (this.view === "production_screen") {
          this.$nextTick(function () { window.ProductionScreen.mount(); });
        } else {
          window.ProductionScreen.unmount();
        }
      }
      if (this.view === "toc_constraints") {
        this.$nextTick(() => {
          if (this.view !== "toc_constraints") return;
          window.TocConstraints.mount({
            workshops: (this.choices.workshops || [])
              .filter(w => this.me.workshops_all || (this.me.workshops || []).includes(w.value))
              .map(w => ({code: w.value, label: w.label})),
            scopeFull: this.me.workshops_all, canWrite: this.canWrite,
            canManagePrimary: this.canWrite && this.me.workshops_all
          });
        });
      }
      /* 批次追溯（2026-11-18）：视图切换与筛选都在页面内，切走不需要清理
         定时器（无轮询），但必须等 x-if 渲染出 #lotsPage 再 mount。 */
      if (window.LotsPage) {
        if (this.view === "lots") {
          this.$nextTick(function () { window.LotsPage.mount(); });
        }
      }
      /* 报表中心（2026-10-29）：与仓库/生产大屏同一套**页面生命周期**。
         为什么必须 unmount：报表里是 ECharts 实例 + ResizeObserver + 打印/
         主题/visibility 监听；SPA 切页不重载文档，不销毁就会随切页次数累积
         （内存只涨不落，最终表现为"切几次后卡顿"）。
         为什么 mount 放在 $nextTick：x-if 分支要先渲染出 #reportPage，
         否则 getElementById 返回 null，mount 静默 no-op（页面永远空白）。
         初始 code/days/stale 从 hash query 取（#report?r=production&days=90&stale=60），
         取不到回落契约默认；内嵌模式不写 URL，切页签不污染地址栏。 */
      if (window.MESReport) {
        if (this.view === "report") {
          var rq = parseHash(currentFragment()).query || {};
          var rCode = (rq.r === "production" || rq.r === "warehouse") ? rq.r : "warehouse";
          var rDays = Number(rq.days) > 0 ? Math.round(Number(rq.days)) : 30;
          var rStale = Number(rq.stale) > 0 ? Math.round(Number(rq.stale)) : 30;
          this.$nextTick(function () {
            window.MESReport.mount(document.getElementById("reportPage"), {
              standalone: false, code: rCode, days: rDays, staleDays: rStale,
            });
          });
        } else if (typeof window.MESReport.unmount === "function") {
          window.MESReport.unmount();
        }
      }
      /* 生产仿真：离开就要销毁图表实例 —— SPA 切页不重载文档，
         不销毁的话每进一次多两个 canvas，内存只涨不落。 */
      if (this.view !== "sim_readiness") { simDisposeCharts(); }
      /* 项目管理（PM）：与仓库大屏同一形态 —— 页面模块自己管 DOM，
         所以"离开"必须显式通知它。不通知的后果不是内存涨，
         而是**拖拽锁不会释放**：切走时若正好有一次改期在途，
         state.gantt.lock 永远是 true，回来之后所有条都拖不动
         （而且界面上没有任何提示，只有"点了没反应"）。 */
      if (window.PmPage && PM_VIEWS.indexOf(this.view) < 0) window.PmPage.unmount();
      if (this.view === "smart_workbench") { await this.loadWorkbench(); return; }
      if (this.view === "home") { await this.loadSummary(); return; }
      /* 自动排产：没有 endpoint，走自己的聚合接口（输入体检）。
         放在 admin/org 之前，与其它自定义视图一起在处理链头部返回。 */
      if (this.view === "scheduling") { await this.loadScheduling(); return; }
      /* 生产仿真：只读探针页，没有 endpoint 配置，必须显式加载。 */
      if (this.view === "sim_readiness") {
        /* 恢复上次看的那一页（只认合法值，见 setSimTab 的注释） */
        try {
          const saved = localStorage.getItem("mesSimTab");
          if (saved && ["overview", "data", "capacity", "health"].indexOf(saved) >= 0) {
            this.simTab = saved;
          }
        } catch (e) { /* 隐私模式：用默认页签 */ }
        await this.loadSimReadiness();
        return;
      }
      // 后台管理是 iframe 页：切进来看一次 loadAdmin()，确保面包屑已初始化、
      // iframe 指向正确地址（直接敲 #admin 地址进来时不会经过 go()）。
      // silent=true：保持"首屏是模块宫格"，不自动展开 iframe。
      if (this.view === "admin") { this.loadAdmin(false, true); return; }
      /* 组织架构：左树右列表，不是列表页（cfg 里没有 endpoint）。
         必须走自己的加载函数，否则会得到一块空白内容区。 */
      if (this.view === "org") { await this.loadOrg(); return; }
      if (this.view === "menulayout") { await this.loadMenuLayout(); return; }
      /* 系统运维：自加载 + 起 10 秒定时器（见 loadOps 的注释） */
      if (this.view === "ops") { await this.loadOps(); return; }
      if (this.view === "wms_orders") {
        this.syncWmsOrderTypeFromHash();
        await this.loadWmsOrders();
        return;
      }
      if (this.view === "task_pool") { await this.loadTaskPool(); return; }
      if (this.view === "stock_count") { await this.loadStockCounts(); return; }
      if (this.view === "machines") {
        await this.loadMachinesList();
        this.loadMachineCounts();          /* 计数失败不影响列表（allSettled） */
        return;
      }
      /* BOM 维护：左产品BOM树 + 右BOM行信息（2026-10-27 二次改造）。
         没有通用列表，必须走自己的加载器 —— 否则会得到一块空白内容区
         （org 页当初就吃过这个：cfg 里没有 endpoint，落到了 "return" 之外）。 */
      if (this.view === "boms") { await this.loadBomPage(); return; }
      /* 数据分析台：纯自检页，没有列表，走自己的加载器 */
      if (this.view === "analytics") { await this.loadAnalytics(); return; }
      /* 项目管理（PM）：三个视图键共用一个页面模块。
         放在 isListView 之前 —— 它们没有 endpoint，落到下面会拿到一块空白。 */
      if (PM_VIEWS.indexOf(this.view) >= 0) { await this.loadPm(); return; }
      /* 派工单页：先按 hash 恢复车间选中，再拉列表 —— 顺序反了会先按旧条件发一次请求 */
      if (this.view === "dispatches") {
        this.syncDispatchWorkshopFromHash();
        /* 只在进页/刷新时算计数（切换车间不重算，避免每次点树打 8 个请求） */
        this.loadDispatchCounts();
      }
      if (this.isListView) { await this.loadList(); return; }
    },

    /* ---------- 项目管理（PM）----------
       与仓库大屏/生产大屏同一形态：页面逻辑在独立模块里（static/js/pm.js），
       本方法只做**接线**，并且把它需要的三样东西注入进去：
         api    —— 全站**唯一**的 fetch 层（CSRF / 401 跳登录 / 403·409 分流）。
                   不注入的话 pm.js 会自己写一套 fetch，于是同一个系统里
                   "会话过期"这一个场景会有两种行为（这正是"一个系统两个入口"
                   的经典裂缝，本项目已因同类问题返工过）。
         toast  —— 提示走全站同一个 toast，不自己 new 一个浮层。
         view / query —— 由 URL 决定初始页签：`#pm_projects?id=12` 直接进详情，
                   刷新后仍在原处（深链要能分享给同事）。
       ⚠ 必须 `await $nextTick()`：x-if 分支是在下一帧才被 Alpine 插进 DOM 的，
         此时直接 getElementById("pmPage") 拿到 null —— 页面会一片空白，
         而控制台不报错（wms_screen 早期就是这个症状）。 */
    async loadPm() {
      await this.$nextTick();
      const host = document.getElementById("pmPage");
      if (!host) {
        this.toastMsg("PM 页面未渲染（模板片段缺失？）", "err");
        return;
      }
      if (!window.PmPage) {
        /* 脚本没加载（离线/缓存了旧版 HTML）：**说出来**而不是留一块空白 ——
           空白会被读成"这个项目没有内容"。 */
        host.innerHTML = '<div class="banner err"><span>PM 前端脚本未加载（static/js/pm.js），' +
          "请刷新页面；若仍不行请联系管理员检查静态资源。</span></div>";
        return;
      }
      const q = parseHash(currentFragment()).query;
      await window.PmPage.mount({
        host: host,
        view: this.view,
        query: q,
        readonly: !!this.isReadonly,
        api: {
          get: (u) => API.get(u),
          post: (u, b) => API.post(u, b),
          patch: (u, b) => API.patch(u, b),
          // 2026-10-30 补：协作层需要这两个动词，缺了它们前端会在
          // "保存分工 / 删评论"时直接抛 TypeError（`api.put is not a function`），
          // 而页面只是静默不反应 —— 典型"不报错的失效"。
          // 仍然走同一个 API 层：401 跳登录、403/409 分流全站只有一份。
          put: (u, b) => API.put(u, b),
          del: (u) => API.del(u),
        },
        toast: (m, k) => this.toastMsg(m, k),
      });
    },

    /* ---------- 数据分析台（Jupyter）---------- */
    async loadAnalytics() {
      const st = this.analytics;
      st.loading = true;
      st.err = "";
      try {
        st.status = await API.get(B + "/common/analytics/status/");
      } catch (e) {
        /* 405/403 会说人话：这页只给管理员，普通角色看到 403 是设计如此 */
        st.err = this.failMsg(e) || "环境自检失败";
      } finally {
        st.loading = false;
      }
    },

    /* 复制启动命令：不代管进程，所以"能复制走"是这页最主要的可用性。
       navigator.clipboard 在非 https（厂区内网很常见）下会拒绝，
       所以留 execCommand 兜底 —— 否则点了没反应，用户以为按钮坏了。 */
    copyAnalyticsCommand() {
      const text = (this.analytics.status && this.analytics.status.command) || "";
      if (!text) return;
      const done = () => this.toastMsg("启动命令已复制", "ok");
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(() => this._copyFallback(text, done));
        return;
      }
      this._copyFallback(text, done);
    },
    _copyFallback(text, done) {
      const ta = document.createElement("textarea");
      /* 离屏剪贴板中转站，用户看不见也不该被自动填充；
         但它是 document.body 下真实存在的 textarea，不声明就是给密码管理器留了个门。
         全站约定见 AGENTS.md「输入框 autocomplete」。 */
      ta.setAttribute("autocomplete", "off");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      if (ok) done();
      else this.toastMsg("复制失败，请手动选择命令复制", "warn");
    },

    workbenchData: { production: null, machines: null, warehouse: null, quality: null, products: null, purchase: null, errors: [] },
    workbenchLoading: false,
    workbenchHas(id) {
      return (this.me.menus || []).some((m) => m.id === id);
    },
    get workbenchLinks() {
      const entries = [
        ["dispatches", "派工单", "assignment"], ["reports", "报工记录", "edit_note"],
        ["scheduling", "生产排程", "calendar_month"], ["workorders", "生产工单", "factory"],
        ["quality", "质量管理", "fact_check"], ["wms_orders", "出入库管理", "local_shipping"],
        ["task_pool", "仓储任务", "move_to_inbox"], ["inventory", "库存查询", "inventory_2"],
        ["purchase_demands", "采购需求", "shopping_cart"], ["purchase_orders", "采购订单", "receipt_long"],
        ["crm_opportunities", "销售机会", "handshake"], ["orders", "销售订单", "receipt_long"],
        ["machines", "生产设备", "precision_manufacturing"], ["pm_my", "我的任务", "task_alt"]
      ];
      return entries.filter((e) => this.workbenchHas(e[0])).map((e) => ({id:e[0], title:e[1], icon:e[2]}));
    },
    get workbenchGroups() {
      const groups = [
        ["生产执行", ["scheduling", "workorders", "dispatches", "reports"]],
        ["质量管理", ["quality"]],
        ["仓储物流", ["wms_orders", "task_pool", "inventory"]],
        ["设备管理", ["machines"]],
        ["采购与供应", ["purchase_demands", "purchase_orders"]],
        ["销售管理", ["crm_opportunities", "orders"]],
        ["协同任务", ["pm_my"]]
      ];
      const links = this.workbenchLinks;
      return groups.map(([title, ids]) => ({title, items: ids.map(id => links.find(link => link.id === id)).filter(Boolean)}))
        .filter(group => group.items.length);
    },
    get workbenchCharts() {
      const charts = [];
      if (this.workbenchHas("machines") && Array.isArray(this.workbenchData.machines)) {
        charts.push({kind: "equipment", total: this.workbenchData.production && this.workbenchData.production.total_machines, title: "设备状态分布", note: "当前可见车间 · 台", rows: this.workbenchData.machines.map(r => ({label: r.status_display, value: r.count}))});
      }
      const w = this.workbenchData.warehouse;
      if (this.workbenchHas("wms_orders") && w && w.orders) {
        charts.push({kind: "orders", title: "待处理出入库单", note: "当前可见范围 · 单", rows: [
          {label: "待处理入库单", value: w.orders.inbound.pending},
          {label: "待处理出库单", value: w.orders.outbound.pending}
        ]});
      }
      return charts;
    },
    workbenchBarWidth(row, rows) {
      const max = Math.max(0, ...rows.map(r => Number(r.value) || 0));
      return max > 0 ? Math.max(0, Number(row.value) || 0) / max * 100 : 0;
    },
    get workbenchCards() {
      const out = [], p = this.workbenchData.production, w = this.workbenchData.warehouse, q = this.workbenchData.quality;
      const add = (section, label, value, to, filters) => {
        if (this.workbenchHas(to) && value !== null && value !== undefined)
          out.push({section, label, value, to, filters: filters || {}});
      };
      if (p) {
        add("待办任务", "待排产订单", p.pending_orders, "orders");
        add("待办任务", "待核对入库工单", p.unreceived_wo_count, "workorders", {unreceived:"1"});
        add("阻塞与风险", "超期订单", p.overdue_orders, "orders");
        add("关键数据", "进行中工单", p.running_workorders, "workorders");
        add("关键数据", "运行中机台", p.running_machines, "machines");
      }
      if (q) add("待办任务", "待检工单", q.workorders, "quality");
      if (w) {
        add("待办任务", "待处理仓储任务", w.kpi.task_pending, "task_pool");
        add("待办任务", "待处理入库单", w.orders.inbound.pending, "wms_orders", {type:"inbound"});
        add("待办任务", "待处理出库单", w.orders.outbound.pending, "wms_orders", {type:"outbound"});
        add("阻塞与风险", "库位状态待核对", w.kpi.location_status_conflict, "inventory");
        add("关键数据", "可用库位", w.kpi.location_available, "inventory");
      }
      return out;
    },
    get workbenchSections() {
      const p = this.workbenchData.production, w = this.workbenchData.warehouse, q = this.workbenchData.quality;
      const products = this.workbenchData.products || {}, purchase = this.workbenchData.purchase;
      const sections = ["业务概览", "物料信息", "销售与采购", "生产执行", "仓储物流", "设备运维"].map(title => ({title, cards: []}));
      const add = (i, label, value, to, note, filters) => {
        if (!this.workbenchHas(to)) return;
        sections[i].cards.push({label, value: value == null ? "—" : num(value), to, note: value == null ? (note || "暂无汇总，请进入查看") : (note || "查看详情"), filters: filters || {}});
      };
      add(0, "物料信息缺失", null, "products", "暂无统一汇总，请进入核对");
      add(0, "超期销售订单", p && p.overdue_orders, "orders", "未完成且超过交期", {overdue: "1"});
      [["成品", "finished"], ["半成品", "semi"], ["原料", "raw"], ["包材", "packaging"]].forEach(([label, type]) => add(1, label, products[type], "products", "物料档案数", {type}));
      add(2, "销售订单", p && p.total_orders, "orders");
      add(2, "交付情况", null, "orders", "请进入订单查看交付进度");
      add(2, "待收货采购订单", purchase && purchase.pending_receipt, "purchase_orders", "进入全部采购订单查看");
      add(2, "采购订单逾期", purchase && purchase.overdue, "purchase_orders", "进入全部采购订单查看");
      add(3, "生产工单", p && p.total_workorders, "workorders");
      add(3, "进行中工单", p && p.running_workorders, "workorders", "查看详情", {status: "running"});
      add(3, "派工单", null, "dispatches", "请进入派工单查看");
      add(3, "返工工单", null, "workorders", "暂无统一汇总，请进入查看");
      add(3, "待检工单", q && q.workorders, "quality");
      add(4, "待处理入库单", w && w.orders.inbound.pending, "wms_orders", "进入全部入库单查看", {type: "inbound"});
      add(4, "待处理出库单", w && w.orders.outbound.pending, "wms_orders", "进入全部出库单查看", {type: "outbound"});
      add(4, "滞留单", null, "task_pool", "暂无统一汇总，请进入查看");
      add(4, "库存对账", null, "stock_count", "请进入库存盘点查看");
      add(5, "设备总数", p && p.total_machines, "machines");
      add(5, "运行中设备", p && p.running_machines, "machines");
      const fault = (this.workbenchData.machines || []).find(row => row.status === "fault");
      add(5, "故障设备", fault ? fault.count : null, "machines", fault ? "当前故障状态" : "无故障状态汇总，请进入查看");
      return sections.filter(section => section.cards.length);
    },
    async loadWorkbench() {
      disposeWorkbenchCharts();
      const chartVersion = workbenchChartVersion;
      this.workbenchLoading = true;
      this.workbenchData = { production: null, machines: null, warehouse: null, quality: null, products: null, purchase: null, errors: [] };
      const data = this.workbenchData;
      const jobs = [];
      if (["orders", "workorders", "machines"].some((id) => this.workbenchHas(id))) {
        jobs.push(API.get(B + "/dashboard/summary").then((r) => { data.production = r.stats; data.machines = r.machine_status; })
          .catch(() => { data.errors.push("生产数据暂时无法读取"); }));
      }
      if (["wms_orders", "task_pool", "inventory"].some((id) => this.workbenchHas(id))) {
        jobs.push(API.get(B + "/wms/dashboard/").then((r) => { data.warehouse = r; })
          .catch(() => { data.errors.push("仓储数据暂时无法读取"); }));
      }
      if (this.workbenchHas("quality")) {
        jobs.push(API.get(B + "/mes/quality/pending/").then((r) => { data.quality = r.counts; })
          .catch(() => { data.errors.push("质检数据暂时无法读取"); }));
      }
      if (this.workbenchHas("products")) {
        jobs.push(Promise.all(["finished", "semi", "raw", "packaging"].map(type => API.get(B + "/mdm/products/?type=" + type).then(r => [type, r.count])))
          .then(rows => { data.products = Object.fromEntries(rows); })
          .catch(() => { data.errors.push("物料数据暂时无法读取"); }));
      }
      if (this.workbenchHas("purchase_orders")) {
        jobs.push(API.get(B + "/om/purchase/overview/").then(r => { data.purchase = r; })
          .catch(() => { data.errors.push("采购数据暂时无法读取"); }));
      }
      await Promise.all(jobs);
      if (chartVersion !== workbenchChartVersion || this.view !== "smart_workbench") return;
      this.workbenchLoading = false;
      await this.$nextTick();
      if (chartVersion !== workbenchChartVersion || this.view !== "smart_workbench") return;
      try {
        await this.waitLib(3000);
        if (!this.echartsLib()) return;
        const module = await import("/static/js/smart_workbench_chart.js?v=2");
        if (chartVersion !== workbenchChartVersion || this.view !== "smart_workbench") return;
        const charts = this.workbenchCharts;
        document.querySelectorAll("#smartWorkbench [data-workbench-chart]").forEach((host) => {
          const chart = charts.find(item => item.title === host.dataset.chartTitle);
          if (chart) workbenchChartDisposers.push(module.mountWorkbenchChart(host, chart));
        });
      } catch (error) { /* 图表组件不可用时仍保留文字和数据条。 */ }
    },

    async loadSummary() {
      this.listLoading = true;
      this.listError = "";
      try {
        this.summary = await API.get(B + "/dashboard/summary");
      } catch (e) {
        this.listError = this.failMsg(e) || "总览数据加载失败";
      } finally {
        this.listLoading = false;
      }
      /* 图表与 KPI 并行加载，互不阻塞：图表接口全部 404 时，
         KPI 与表格仍然可用，用户不会以为整个总览挂了。 */
      this.loadCharts();
      if (this.view !== "home" || this.listError) return;
      /* 热力图的数据在 summary 里（不是独立图表接口），所以单独一个渲染入口；
         它和 loadCharts 一样"失败不影响 KPI"：容器/库缺失时静默跳过，面板显示空态。 */
      await this.$nextTick();
      /* ECharts 是 CDN + defer，可能还没就位。loadCharts 里已有 waitLib，
         热力图是独立入口，必须自己等一次 —— 否则首次进页会静默不出图
         （实测：直接调用时 echartsLib() 还是 null，画布压根没 init）。 */
      await this.waitLib(2500);
      if (this.view !== "home" || this.listError || this.listLoading) return;
      this.renderReportHeatmap();
    },

    /* ---------- 生产总览：报工热力图（车间 × 日期，2026-10-28）----------
       为什么用热力图替掉原来的「机台状态」四张数字卡：
       那四张卡只说"现在有多少台待机/运行"，答不出"哪个车间哪几天在干活"——
       而后者才是计划员每天要看的。数据用**报工笔数**而不是良品量：
       良品量的单位混着 万个/kg/米，跨车间相加没有意义（项目硬规则）。 */
    renderReportHeatmap() {
      if (this.view !== "home" || this.listLoading || this.listError) return null;
      const E = this.echartsLib();
      const el = document.getElementById("chart-report-heatmap");
      if (!el) return null;
      if (!E) {
        /* 离线/CDN 失败：不要留一块空白面板让人以为"没数据" */
        el.innerHTML = '<div class="empty sm">图表库未加载（离线）：报工热力图暂不可用</div>';
        return null;
      }
      /* 容器尺寸为 0 时不 init（ECharts 会得到 0×0 空画布，resize 也救不回来）。
         但**不能就此放弃**：首次进页时这块面板刚被 x-if 插进 DOM，尺寸还没结算，
         实测此时 clientWidth/clientHeight 都是 0，于是热力图静默不出图。
         优先等待容器获得尺寸；没有 ResizeObserver 时下一帧只重试一次。 */
      if (!el.clientWidth || !el.clientHeight) {
        if (typeof ResizeObserver === "function") {
          if (!el.__heatObserver) {
            const self = this;
            const observer = new ResizeObserver(function () {
              if (!el.isConnected || (el.clientWidth && el.clientHeight)) {
                observer.disconnect();
                el.__heatObserver = null;
                if (el.isConnected) self.renderReportHeatmap();
              }
            });
            el.__heatObserver = observer;
            observer.observe(el);
          }
          return null;
        }
        if (!el.__heatRetry) {
          el.__heatRetry = true;
          const self = this;
          requestAnimationFrame(function () {
            el.__heatRetry = false;
            if (el.clientWidth && el.clientHeight) self.renderReportHeatmap();
          });
        }
        return null;
      }
      if (el.__heatObserver) { el.__heatObserver.disconnect(); el.__heatObserver = null; }
      const old = this._chartInsts["report_heatmap"];
      if (old && !old.isDisposed()) old.dispose();
      const inst = E.init(el, null, { renderer: "canvas" });
      this._chartInsts["report_heatmap"] = inst;
      const P = chartPalette();
      const d = (this.summary && this.summary.report_heatmap) || {};
      const x = d.x || [];
      const y = (d.y || []).map(function (v) { return v.name; });
      const cells = d.cells || [];
      if (!cells.length) {
        /* 空态自己画一句，而不是留一张空白网格 —— 空白网格会被当成"加载失败" */
        inst.setOption({
          backgroundColor: "transparent",
          title: { text: "近 7 天没有报工记录", left: "center", top: "middle",
                   textStyle: { color: P.text3, fontSize: 13, fontWeight: "normal" } },
        });
        return inst;
      }
      inst.setOption({
        backgroundColor: "transparent",
        grid: { left: 74, right: 18, top: 8, bottom: 44 },
        tooltip: {
          formatter: function (p) {
            const v = p.value || [];
            return y[v[1]] + " · " + x[v[0]] + "<br/>报工 <b>" + v[2] + "</b> 笔";
          },
          textStyle: { fontSize: 12 },
        },
        /* ⚠ splitArea 必须关：它会按类别刷出整片交替色带，实测看起来像"整张图
           都有数据"，而其实只有两列有值。空格子就该是空的。 */
        xAxis: { type: "category", data: x, splitArea: { show: false },
                 axisLabel: { fontSize: 11, color: P.text3 }, axisLine: { lineStyle: { color: P.axis } } },
        yAxis: { type: "category", data: y, splitArea: { show: false },
                 axisLabel: { fontSize: 11, color: P.text3 }, axisLine: { lineStyle: { color: P.axis } } },
        /* ⚠ 这里**不能用连续 visualMap（inRange 两极色）**：ECharts 会在两色之间
           做插值，而我们的色是 CSS 变量（可能是 oklch），插值结果退化成黑色 ——
           实测格子全黑、数字也是黑的。改成分段（piecewise）：每段给一个**实心**
           颜色字符串，不做插值，和折线/柱状图取色方式一致，实测正常。
           两档就够：这套数据一位数（笔数），深浅两档 + 格内数字已经能读。 */
        visualMap: {
          type: "piecewise", orient: "horizontal", left: "center", bottom: 0,
          itemWidth: 12, itemHeight: 10, itemGap: 6,
          textStyle: { fontSize: 11, color: P.text3 },
          pieces: [
            { min: 1, max: 2, label: "1-2 笔", color: P.accentGlow },
            { min: 3, label: "≥3 笔", color: P.accent },
          ],
          outOfRange: { color: "transparent" },
        },
        series: [{
          type: "heatmap", data: cells,
          label: { show: true, fontSize: 11, color: P.text },
          itemStyle: { borderColor: P.panel, borderWidth: 2 },
          emphasis: { itemStyle: { borderColor: P.accent, borderWidth: 1 } },
        }],
      }, true);
      return inst;
    },

    get kpis() {
      const s = this.summary.stats || {};
      return [
        { t: "物料", v: num(s.total_products), icon: "inventory_2", to: "products" },
        { t: "销售订单", v: num(s.total_orders), icon: "receipt_long", to: "orders" },
        { t: "生产工单", v: num(s.total_workorders), icon: "assignment", to: "workorders" },
        /* 待入库工单：已完工但没入成品仓。点进去直接落到工单页的
           「已完工未入库」筛选上 —— 这是最容易漏的环节（完工≠已入库，
           未入库就不计入可发货量），必须能从总览一眼看到并直达处理。 */
        { t: "待核对入库工单", v: num(s.unreceived_wo_count), icon: "move_to_inbox",
          to: "workorders", filters: { unreceived: "1" },
          sub: s.unreceived_wo_qty_reason || (s.unreceived_wo_scope_unknown_count ? "含范围不足工单 " + num(s.unreceived_wo_scope_unknown_count) + " 单" :
            (s.unreceived_wo_qty != null ? "待入库 " + num(s.unreceived_wo_qty) : "")) },
        /* 车间达成率：跨单位**不给百分数**（2026-10-21）。
           工单的计划/良品跨 4 种计量单位（万个/个/米/卷），把 4 种相加再相除
           得 30.8% —— 这个数没有业务含义，而它以前就挂在这张卡上。
           判据用后端给的 achievement_rate_units（分组数，不是"非空单位个数"）：
             · ≤1 种 → 后端已给真实百分比，直接显示
             · >1 种 → 显示「—」，副标题写明原因
           为什么不在这里自己挑一个单位来算：分数和分母必须同源，
           前端重算会长出第二个口径（本项目产量指标出过 6 倍错误就是这么来的）。
           算法只有一份：dashboard/metrics.py::achievement_by_unit。 */
        (() => {
          const units = s.achievement_rate_units || 0;
          const multi = units > 1;
          const hasRate = !multi && s.achievement_rate !== null && s.achievement_rate !== undefined;
          return {
            t: "车间达成率",
            v: hasRate ? s.achievement_rate + "%" : "—",
            icon: "trending_up",
            to: null,
            sub: multi ? ("跨 " + units + " 种单位，不可相加") : (hasRate ? "" : "暂无计划量"),
          };
        })(),
        { t: "在线机台", v: (s.running_machines || 0) + "/" + (s.total_machines || 0), icon: "precision_manufacturing", to: "machines" },
        { t: "待排产订单", v: num(s.pending_orders), icon: "pending_actions", to: "orders" },
        { t: "超期订单", v: num(s.overdue_orders), icon: "event_busy", to: "orders" },
        { t: "今日报工", v: num(s.today_reported), icon: "edit_note", to: "reports" },
      ];
    },

    /* ================= 生产总览图表（ECharts） =================
       注意：ECharts 实例**不放在 Alpine 响应式数据里**。
       原因：echarts.init 返回的是一个庞大的可变对象，若挂在 this 上，
       Alpine 的响应式代理会递归遍历它的全部属性（几十个内部字段、
       循环引用），轻则卡顿、重则直接爆栈。正确做法是放进闭包里的
       普通 Map，Alpine 完全感知不到它。 */

    charts: {},          // key -> {loading, err, empty}
    _lastChartData: {},  // key -> 归一化后的数据，供换明暗时重新取色渲染
    _echarts: null,      // ECharts 库实例
    _chartInsts: {},     // key -> chart 实例（不进响应式）
    _chartResize: null,  // resize 防抖句柄

    async loadCharts() {
      this.charts = {};
      CHART_DEFS.forEach((d) => { this.charts[d.key] = { loading: true, err: "", empty: false }; });
      // 等 DOM 里的容器已挂载（Alpine x-if 渲染完）再取
      await this.$nextTick();
      /* CDN 脚本带 defer，与 Alpine 的 DOMContentLoaded 竞争。
         这里最多等 3 秒再判定"库没加载"，避免慢网下误报"组件未加载"。 */
      await this.waitLib(3000);
      if (!this.echartsLib()) {
        CHART_DEFS.forEach((d) => {
          this.charts[d.key] = { loading: false, err: CHART_LIB_MISSING, empty: false };
        });
        return;
      }
      /* 4 张图并发拉取。这里刻意**不**用 AbortController：
         总览页没有"翻页"式的竞态，用户停留时加载完成即渲染即可。
         每张图独立 catch，一张 404 不影响其它三张 —— 后端图表接口是
         并行实现的，任意一个缺失都不该让整个报表区挂掉。 */
      await Promise.all(CHART_DEFS.map((d) => this.loadOneChart(d)));
    },

    /* 轮询等待全局库就位（最多 ms 毫秒）。CDN 失败时不死等。 */
    waitLib(ms) {
      const self = this;
      const t0 = Date.now();
      return new Promise(function (res) {
        (function tick() {
          if (self.echartsLib() || (Date.now() - t0) > ms) return res();
          setTimeout(tick, 80);
        })();
      });
    },

    /* 取 ECharts 库：CDN 没加载成功时返回 null，调用方负责降级文案 */
    echartsLib() {
      if (this._echarts) return this._echarts;
      const e = (typeof window !== "undefined") ? window.echarts : null;
      if (e && typeof e.init === "function") { this._echarts = e; }
      return this._echarts;
    },

    async loadOneChart(d) {
      try {
        const raw = await API.get(d.url);
        const data = this.normChart(raw);
        /* 空数据：**必须显示"暂无数据"占位**，不能渲染一张空坐标系。
           空坐标系在车间现场会被读成"这段时间完全没生产"，是误导。 */
        if (!data.x.length || !data.series.length) {
this.charts[d.key] = { loading: false, err: "", empty: true };
        this._chartInsts[d.key] = null;
        delete this._lastChartData[d.key];
        return;
      }
      /* 缓存一份，供 rethemeCharts() 在切换明暗时重新取色渲染，
         避免为了一次换色再去打一次后端。 */
      this._lastChartData[d.key] = data;
        this.charts[d.key] = { loading: false, err: "", empty: false };
        this.$nextTick(() => this.renderChart(d, data));
      } catch (e) {
        this.charts[d.key] = {
          loading: false, empty: false,
          err: this.failMsg(e) || "图表数据加载失败",
        };
        this._chartInsts[d.key] = null;
        delete this._lastChartData[d.key];
      }
    },

    /* 宽容解析：后端可能返回 {x, series} 也可能裹一层 data 或信封。
       只做"取到数组"这一件事，绝不做数值/结构变换。 */
    normChart(raw) {
      let d = raw;
      if (d && d.data && !Array.isArray(d.data) && (d.data.x || d.data.series)) d = d.data;
      const x = (d && Array.isArray(d.x)) ? d.x : [];
      let series = (d && Array.isArray(d.series)) ? d.series : [];
      /* ⚠ 这里曾把后端给的 `type` / `axis` **丢掉**，只留 name + data。
         后果很隐蔽（2026-10-24 发现）：
           · `type`（bar/line）是"数量还是比率"的语义标记，丢了之后折线图只能
             按**下标**猜哪条该填面积 —— "良品量"于是被画成一条压在紫色面积边缘的
             粗绿描边（用户投诉的就是这个）；
           · `axis`（0 左 / 1 右）丢了之后，订单交付图的双轴设置**整体失效**，
             两条不同量级的线被挤在同一根轴上 —— 而代码里 2026-10-19 明明"修过"。
         这种"接口返回了、中间层吃掉了"的缺陷不报错、不白屏，只能靠比对原始
         响应才能发现。所以这里按**白名单显式透传**，新增字段时必须同步这里。 */
      series = series.map((s) => ({
        name: s.name || "系列",
        data: Array.isArray(s.data) ? s.data : (Array.isArray(s.values) ? s.values : []),
        type: s.type || "",        /* bar / line —— 决定"是否数量类" */
        axis: s.axis,              /* 0 = 左轴，1 = 右轴；undefined = 跟左边 */
      }));
      return { x: x, series: series };
    },

    /* 组装 option：统一从这里取色，保证 4 张图与全站语义色一致 */
    renderChart(d, data) {
      const E = this.echartsLib();
      const el = document.getElementById("chart-" + d.key);
      if (!E || !el) return;
      let inst = this._chartInsts[d.key];
      /* 容器尺寸在 v-if 切换时可能为 0，此时 init 会得到空画布且
         resize 也救不回来（ECharts 不会自己重新 measure）。
         宽度为 0 就跳过这一轮，由 resize 监听补上。 */
      if (!el.clientWidth || !el.clientHeight) return;
      if (inst && !inst.isDisposed()) inst.dispose();
      inst = E.init(el, null, { renderer: "canvas" });
      this._chartInsts[d.key] = inst;
      inst.setOption(this.chartOption(d, data));
      return inst;
    },

    chartOption(d, data) {
      const P = chartPalette();
      /* 系列色按语义分配：达成率/良品走绿，超交/报废走黄红，其余走主色。
         不做"彩虹配色" —— 工业看板的颜色必须能读出含义。
         直接用 CSS 变量的值：ECharts 5.5.1 能解析 oklch（实测见
         chartPalette 的注释），不要在这里再加一层颜色转换。 */
      const SEMANTIC = ["--accent", "--ok", "--warn", "--danger", "--text-3"];
      const colors = SEMANTIC.map((v) => cssVar(v, "#6366f1"));
      const base = {
        /* 背景用面板色而不是 transparent（2026-10-21 修）。
           用户报"日间模式下图表底图是黑的"：ECharts 把背景与轴线颜色
           在 setOption 时就画进 canvas 了，切主题后不重建就还是旧色。
           用面板色（--panel）能让图表底色永远与所在卡片一致：
           日间白、夜间深，不会再出现"白卡片里的黑方块"。 */
        backgroundColor: P.panel,
        grid: { left: 8, right: 16, top: 28, bottom: 6, containLabel: true },
        tooltip: {
          trigger: "axis",
          backgroundColor: P.panel,
          borderColor: P.axis,
          textStyle: { color: P.text, fontSize: 12 },
          axisPointer: { type: "line", lineStyle: { color: P.axis } },
        },
        legend: {
          top: 0, left: 0, itemWidth: 10, itemHeight: 10,
          textStyle: { color: P.text3, fontSize: 12 },
        },
        textStyle: { fontFamily: "Inter, 'Noto Sans SC', sans-serif" },
      };
      if (d.opt === "pie") return this.pieOption(d, data, P, base);
      if (d.opt === "barH") return this.barHOption(d, data, P, base, colors);
      return this.lineOption(d, data, P, base, colors);
    },

    lineOption(d, data, P, base, colors) {
      return Object.assign({}, base, {
        /* 双轴：报工量/良品量量级相近，但订单交付与逾期可能差一个数量级，
           强行同轴会把小的那条压成一条直线。dual=true 时给第 2 个系列
           单独一条 y 轴（靠右）。 */
        yAxis: d.dual
          ? [
            { type: "value", axisLabel: { color: P.text3 },
              splitLine: { lineStyle: { color: P.split } } },
            { type: "value", axisLabel: { color: P.text3 },
              splitLine: { show: false } },
          ]
          : { type: "value", axisLabel: { color: P.text3 },
              splitLine: { lineStyle: { color: P.split } } },
        xAxis: { type: "category", data: data.x, boundaryGap: false,
                 axisLabel: { color: P.text3 },
                 axisLine: { lineStyle: { color: P.axis } } },
        series: data.series.map((s, i) => {
          /* 「是不是数量类」由**后端给出的 type 决定**（数量是 bar，比率/单数是 line）。
             不用下标猜：series 顺序一变就会把"良品率"也画成面积，而它贴着 0 走，
             填出来是一块几乎全屏的色块。 */
          const isQty = s.type === "bar";
          return ({
          name: s.name,
          /* ⚠ 2026-10-23 修：这里原来**漏了 data 字段**。
             后果不是报错，而是「生产趋势 / 订单交付趋势」两个图**只有坐标轴、没有线** ——
             接口明明返回了 data（[0,0,…,116.0,50200.0]），但组装 series 时没带进去，
             ECharts 收到空 series 就什么都不画。
             这种缺陷极难查：接口 200、控制台零错误、canvas 也在、
             getOption() 里 series 存在只是 data.length === 0。
             判据：图表有轴无图时，先比对「接口返回的 data 条数」与
                   「getOption().series[n].data.length」，不等就是这里断了。 */
          data: s.data || [],
          type: "line",
          smooth: true,
          symbol: "circle",
          /* 去掉连线时点就是唯一的读数依据，但要**小而清**：
             2026-11-11 用户第三轮「数据点调小一点」→ 4px 收到 3px。 */
          symbolSize: d.noLine ? 3 : (d.lineWidth ? 3 : 5),
          /* 点的显示规则分两种图：
             · 普通折线：点多到挤不下（>32）就自动隐藏，靠线读趋势；
             · noLine 图（生产趋势/订单交付趋势）：**点必须永远显示** ——
               没有线、又没有点，ECharts 画出来是一张空图（有轴无图），
               而"天数从 30 调到 36"就能触发，属于典型静默失效。
               所以这里不能用同一个条件，必须先判 noLine。 */
          showSymbol: d.noLine ? true : data.x.length <= 32,
          /* 单点数据 ECharts 不画线；connectNulls 防止缺口把线断开 */
          connectNulls: true,
          /* 用哪个 y 轴**由后端说了算**（s.axis: 0 左 / 1 右）。
             ⚠ 2026-10-19 修：原来是 `(d.dual && i === 1) ? 1 : 0` ——
             按**下标**猜语义，于是订单交付图把「实交」拆到了右轴，
             而「应交」还在左轴：两条线不在同一把尺子上，
             **"欠交多少"这张图唯一的核心信息直接看不见了**，
             量级小的「逾期」反倒留在左轴被压成贴底线。
             按位置猜语义的约定，只要 series 顺序变一次就会安静地画错。
             没给 s.axis 时统一走左轴（保守：同轴至少可比，异轴一定不可比）。 */
          yAxisIndex: (d.dual && s.axis === 1) ? 1 : 0,
          itemStyle: { color: colors[i % colors.length] },
          /* areaStroke:false 时，数量类系列的描边宽度为 0（只留填充）。
             2026-11-11 起 noLine 的两张图**所有系列都不描边**（含良品率、逾期单数
             这类非数量系列）——width:0 之外再加 opacity:0 兜底：某些渲染器对
             宽度 0 会退化成 1px 发丝线，opacity 不会。 */
          lineStyle: d.noLine
            ? { width: 0, opacity: 0, color: colors[i % colors.length] }
            : {
              width: (d.areaStroke === false && isQty) ? 0 : (d.lineWidth || 2),
              color: colors[i % colors.length],
            },
          areaStyle: d.area && isQty
            ? {
              /* 渐变两端：顶部 20%/28% 透明度 -> 底部 2%。
                 十六进制走 hexA（精确、不用浏览器）；oklch() 等现代色彩
                 走 cssRgba 用 1×1 canvas 归一化成 rgba。
                 ⚠ 2026-11-10 F3：不许再把 color-mix() 写进 colorStops ——
                   ui_spec.md:248 明禁（画在 canvas 上会静默失效），
                   而旧夹具把颜色全 stub 成 hex，这条分支 3955 条断言
                   一次都没进过，属于典型的「夹具假绿」。
                 两种写法都拿不到就退化为无渐变，绝不抛错。 */
              color: (function (base) {
                /* 无描边时两条面积会互相叠加，各自 0.28 会糊成一片深色；
                   降到 0.20 才看得清"两条曲线之间的差就是报废"。 */
                const topA = (d.areaStroke === false) ? 0.20 : 0.28;
                let a = hexA(base, topA), b2 = hexA(base, 0.02);
                if (!a || !b2) {
                  a = cssRgba(base, topA);
                  b2 = cssRgba(base, 0.02);
                }
                if (!a || !b2) return undefined;
                return {
                  type: "linear", x: 0, y: 0, x2: 0, y2: 1,
                  colorStops: [{ offset: 0, color: a }, { offset: 1, color: b2 }],
                };
              })(colors[i % colors.length]),
            } : undefined,
          });
        }),
      });
    },

    barHOption(d, data, P, base, colors) {
      const s0 = data.series[0];
      const rows = data.x.map((x, i) => ({
        name: String(x),
        value: Number((s0.data || [])[i] || 0),
      }));
      /* 横向柱状图：车间名是中文标签，纵向排会挤在一起；横向最易读。
         值降序 —— 达成率天然要"从高到低"看才好定位问题车间。 */
      rows.sort((a, b) => a.value - b.value);
      const maxV = Math.max.apply(null, rows.map((r) => r.value).concat([100]));
      return Object.assign({}, base, {
        grid: { left: 8, right: 44, top: 16, bottom: 6, containLabel: true },
        legend: { show: false },
        /* tooltip：条形图默认只显示裸数字。达成率/报废率这类百分比指标
           必须补上 %，否则现场读数会少单位、容易被当成"0.98"理解。
           （这个 % 之前只加在饼图上，改用条形图后就漏了。） */
        tooltip: Object.assign({}, base.tooltip, {
          trigger: "item",
          formatter: (p) => p.name + "：" + p.value + (d.pct ? "%" : ""),
        }),
        /* x 轴固定从 0 起、最大到 100（达成率是百分比，有天然上界）。
           不设的话 ECharts 会按数据范围自动缩放，"98% 和 61%"
           会被画成几乎等长的两根柱，最该看的差距反而看不出来。 */
        xAxis: { type: "value", min: 0, max: Math.max(maxV, 100),
                 axisLabel: { color: P.text3 },
                 splitLine: { lineStyle: { color: P.split } } },
        yAxis: { type: "category",
                 data: rows.map((r) => r.name),
                 axisLabel: { color: P.text3 }, axisLine: { lineStyle: { color: P.axis } } },
        series: [{
          type: "bar",
          data: rows.map((r) => ({
            value: r.value,
            /* 单条按达成率着色：达标绿、临界黄、不达标红。
               这样不读数字也能一眼看出问题车间。 */
            itemStyle: { color: r.value >= 95 ? P.ok : (r.value >= 80 ? P.warn : P.danger) },
          })),
          barMaxWidth: 22,
          label: { show: true, position: "right", formatter: (p) => (p.value + "%"),
                   color: P.text, fontSize: 11 },
        }],
      });
    },

    pieOption(d, data, P, base) {
      /* 报废率 Top：饼图比柱状图更适合"占比构成"的语义，
         且 Top N 本来就是排行，标签直接放外圈。 */
      const s0 = data.series[0];
      const rows = data.x.map((x, i) => ({
        name: String(x),
        value: Number((s0.data || [])[i] || 0),
      })).filter((r) => r.value > 0);
      /* 环状 + 中心总量，比实心饼更好读（中心可放总量文字） */
      return Object.assign({}, base, {
        legend: Object.assign({}, base.legend, {
          orient: "vertical", right: 0, top: "middle",
        }),
        tooltip: Object.assign({}, base.tooltip, {
          trigger: "item",
          formatter: (p) => p.name + "：" + p.value + (d.pct ? "%" : ""),
        }),
        series: [{
          type: "pie",
          radius: ["46%", "72%"],
          center: ["38%", "50%"],
          avoidLabelOverlap: true,
          itemStyle: { borderColor: P.panel, borderWidth: 2 },
          label: { show: false },
          emphasis: { label: { show: true, fontSize: 13, fontWeight: 700,
                                color: P.text, formatter: "{b}" } },
          data: rows,
        }],
      });
    },

    /* 全部图表重绘 + resize。明暗模式切换会改变 CSS 变量，
       ECharts 不会自动跟随，必须用新主题色重新 setOption。 */
    refreshCharts() {
      if (!this.echartsLib()) return;
      for (const k in this._chartInsts) {
        const inst = this._chartInsts[k];
        if (inst && !inst.isDisposed()) { inst.resize(); }
      }
    },
    /* 主题切换后重新取色重绘（loadCharts 会重拉数据，这里只重绘更省） */
    rethemeCharts() {
      if (!this.echartsLib()) return;
      const last = this._lastChartData || {};
      for (const d of CHART_DEFS) {
        if (!last[d.key]) continue;
        const el = document.getElementById("chart-" + d.key);
        const inst = this._chartInsts[d.key];
        if (!el || !inst || inst.isDisposed()) continue;
        inst.setOption(this.chartOption(d, last[d.key]), true);
      }
      /* 热力图不在 CHART_DEFS 里（数据来自 summary），但换主题同样要重取色，
         否则深色主题下会留着一块浅色格子。 */
      this.renderReportHeatmap();
    },

    /* ---------- 列表加载 ----------
       竞态兜底：每次请求自增序号 + AbortController。
       快速切页时旧请求返回晚于新请求，会把旧数据覆盖回去（表现为"翻页后
       内容又跳回去"），这里用序号丢弃过期响应。 */
    _seq: 0,
    _ctrl: null,
    abortList() {
      if (this._ctrl) { try { this._ctrl.abort(); } catch (e) {} }
      this._ctrl = null;
    },

    /* ================= 派工单页：左侧车间树 =================
       用户原话："以车间的维度管理所有派工单"。
       只有**一层**（全部 + 车间）：机台层会让树变成 130 个叶子、240px 里挤成一堆，
       而机台的操作本来就在右侧编辑弹窗里（machine 下拉，见 prepareDispatchEdit）。

       选中态就是 filters.workshop —— 不另立一份状态：
       列表请求本来就按 filters 拼 query，多存一份必然会漂移。 */
    /* ================= 生产设备：左车间树 + 右列表 ================= */
    /* 树节点：全部 + 车间枚举 + **未归属**。
       未归属必须有：Machine.workshop 为空的设备否则在任何车间下都看不到，等于"消失了"。 */
    machineWorkshopNodes() {
      const list = (this.choices && this.choices.workshops) || [];
      return [{ code: "", label: "全部" }]
        .concat(list.map((w) => ({ code: String(w.value), label: w.label || w.value })))
        .concat([{ code: "__none__", label: "未归属" }]);
    },
    machineNodeIs(code) { return String(this.machinesPage.code || "") === String(code || ""); },
    /* 计数：**用接口 count**，不数分页里的行（一页只有 20，数出来必然是错的）。
       「全部」单独取自己的 count（不相加：相加会漏掉未归属与车间不在枚举里的设备）。 */
    async loadMachineCounts() {
      const st = this.machinesPage;
      st.countLoading = true;
      const req = (code) => {
        if (code === "__none__") {
          /* 未归属没有专门的 query 参数：用不分页的 /all/ 数 —— 它一次给全部 130 台，
             这是本页唯一"本地数"的地方，且数据源本身不分页，不会少数。 */
          return API.get(B + "/mdm/machines/all/")
            .then((d) => (pickList(d).items || []).filter((m) => !m.workshop).length)
            .catch(() => null);
        }
        const q = code ? ("?workshop=" + encodeURIComponent(code) + "&page_size=1") : "?page_size=1";
        return API.get(B + "/mdm/machines/" + q)
          .then((d) => (d && typeof d.count === "number") ? d.count : null)
          .catch(() => null);
      };
      const nodes = this.machineWorkshopNodes();
      const settled = await Promise.allSettled(nodes.map((n) => req(n.code)));
      const next = {};
      settled.forEach((r, i) => {
        next[nodes[i].code] = (r.status === "fulfilled") ? r.value : null;
      });
      st.counts = next;
      st.countLoading = false;
      return st.counts;
    },
    /* 徽标三态：加载中 "…" / 取不到 "—" / 数字（与派工单树同一口径） */
    machineCountText(code) {
      const st = this.machinesPage;
      const k = String(code || "");
      if (st.countLoading && !(k in st.counts)) return "…";
      if (!(k in st.counts)) return "—";
      const v = st.counts[k];
      return (v === null || v === undefined) ? "—" : String(v);
    },
    async loadMachinesList() {
      const st = this.machinesPage;
      const seq = ++this._machinesListSeq;
      const code = st.code;
      st.loading = true; st.err = "";
      try {
        if (code === "__none__") {
          /* 未归属：后端没有"车间为空"的过滤参数，用不分页的 /all/ 本地筛 */
          const d = await API.get(B + "/mdm/machines/all/");
          if (seq !== this._machinesListSeq) return;
          const items = (pickList(d).items || []).filter((m) => !m.workshop);
          st.rows = items;
          st.total = items.length;
          st.hasNext = false; st.hasPrev = false;
        } else {
          const q = "?page=" + (st.page || 1) + (code ? "&workshop=" + encodeURIComponent(code) : "");
          const d = await API.get(B + "/mdm/machines/" + q);
          if (seq !== this._machinesListSeq) return;
          st.rows = (d && d.results) || [];
          st.total = (d && typeof d.count === "number") ? d.count : st.rows.length;
          st.hasNext = !!(d && d.next); st.hasPrev = !!(d && d.previous);
        }
      } catch (e) {
        if (seq !== this._machinesListSeq) return;
        st.err = this.failMsg(e) || "设备列表加载失败";
        st.rows = [];
      } finally { if (seq === this._machinesListSeq) st.loading = false; }
    },
    gotoMachinePage(direction) {
      const st = this.machinesPage;
      if (st.loading || (direction === 1 && !st.hasNext) || (direction === -1 && !st.hasPrev) || ![1, -1].includes(direction)) return;
      st.page += direction;
      return this.loadMachinesList();
    },
    async selectMachineWorkshop(code) {
      const st = this.machinesPage;
      st.code = String(code || "");
      st.page = 1; st.sel = null;
      await this.loadMachinesList();
    },
    /* 点行 → 右侧详情。关联任务这里没有接口（任务池在其他页），
       有就显示、没有就**如实说"空闲"**，不留空串。 */
    openMachineDetail(row, trigger) {
      const d = this.machineDrawer;
      if (d.saving) return;
      this.machinesPage.sel = row || null;      // 列表行高亮仍用它
      if (!row) { d.open = false; return; }
      this._machineDrawerReturnFocus = trigger || null;
      d.open = true; d.saving = false; d.err = "";
      // 只拷**可改字段**，不要把整行塞进去：整行里有 status_display 这类
      // 只读派生值，改了也提交不上去，反而让人以为"改了没生效"。
      d.draft = {
        id: row.id,
        code: row.code || "",
        name: row.name || "",
        workshop: row.workshop || "",
        machine_type: row.machine_type || "",
        status: row.status || "",
        rated_speed: row.rated_speed === null || row.rated_speed === undefined
                     ? "" : String(row.rated_speed),
        remark: row.remark || "",
      };
      this.$nextTick(() => {
        if (!d.open || !d.draft || d.draft.id !== row.id) return;
        const close = document.getElementById("machine-drawer-close");
        if (close && typeof close.focus === "function") close.focus();
      });
    },

    /* 从 machineDetailFields 里取某一项的显示值。
       为什么不再拼一份：空间区域/厂区定位/当前任务的**文案规则**（未定位怎么说、
       未归属怎么说）已经在那里了，抽屉里再写一遍必然漂移。 */
    machineDetailOf(label) {
      const hit = this.machineDetailFields(this.machinesPage.sel)
        .find((kv) => kv[0] === label);
      return hit ? hit[1] : "—";
    },

    closeMachineDrawer() {
      if (!this.machineDrawer.open || this.machineDrawer.saving) return;
      this.machineDrawer.open = false;
      const trigger = this._machineDrawerReturnFocus;
      this._machineDrawerReturnFocus = null;
      if (trigger && trigger.isConnected && typeof trigger.focus === "function") trigger.focus();
    },

    /* 保存设备档案仅提交本页可写字段；车间及状态不由此表单更新。 */
    async saveMachineDrawer() {
      const d = this.machineDrawer;
      if (d.saving) return;
      const draft = d.draft || {};
      if (!draft.id) return;
      const payload = {};
      ["name", "machine_type", "remark"].forEach((k) => {
        if (draft[k] !== undefined) payload[k] = draft[k];
      });
      // 节拍：空串表示"没填"，提交 null（后端是 Decimal(null=True)）
      if (draft.rated_speed !== "" && draft.rated_speed !== undefined) {
        payload.rated_speed = Number(draft.rated_speed);
      }
      d.saving = true; d.err = "";
      try {
        await API.patch(PAGES.machines.endpoint + draft.id + "/", payload);
        this.toastMsg("已保存设备 " + (draft.code || "") + " 的档案", "ok");
        d.open = false;
        await this.loadMachinesList();          // 列表要跟着变（名称/状态都在列上）
      } catch (e) {
        d.err = this.failMsg(e) || "保存失败";
      } finally { d.saving = false; }
    },
    machineDetailFields(row) {
      const r = row || {};
      /* 「空间区域」用 **space_zone_code**（bag-4 这种，人能读）。
         ⚠ 不要用 space_zone：那是 **id（数字）**，界面上会出来一个"6"。
         （我之前按 zone/area 猜的，两个都不存在，所以一直显「—」。） */
      const zone = r.space_zone_code || "—";
      /* 定位：has_position=false 说明这台机还没在厂区图上摆过。
         详情里给一句实话，比显示 pos_x=0,pos_y=0,pos_w=2400 诚实 ——
         那组坐标看起来像"在原点有个 2.4m 的机台"，其实是没定位。 */
      const placed = r.has_position === true
        ? ("已定位（" + (r.pos_w || 0) + "×" + (r.pos_h || 0) + "）")
        : "未在厂区图定位";
      return [
        ["机台编码", r.code || "—"],
        ["机台名称", r.name || "—"],
        ["所属车间", r.workshop_display || r.workshop || "未归属"],
        ["设备类型", r.machine_type || "—"],
        ["状态", r.status_display || r.status || "—"],
        ["空间区域", zone],
        ["厂区定位", placed],
        ["当前任务", r.current_task_no || "空闲"],
      ];
    },

    /* ================= 盘点（第一版：全盘） ================= */
    /* 仓库下拉：**只能用 /wms/warehouses/**（/mdm/choices 里没有 warehouses，
       已确认）。显示 name（code）· N 个货位 —— 盘点前用户要知道这仓有多大。 */
    _warehouses: null,
    async loadWarehouses() {
      if (this._warehouses) return this._warehouses;
      const d = await API.get(B + "/wms/warehouses/");
      this._warehouses = pickList(d).items || [];
      return this._warehouses;
    },
    warehouseOptions() {
      return (this._warehouses || []).map((w) => ({
        value: String(w.id),
        label: (w.name || w.code || ("#" + w.id)) + "（" + (w.code || "") + "）" +
               (w.location_count == null ? "" : " · " + w.location_count + " 个货位"),
      }));
    },
    /* wtype 徽标：盘立库和盘线边仓是两种活，选仓库时先分类 */
    wtypeText(t) {
      return { asrs: "立库", finished: "成品仓", line_side: "线边仓", raw: "原料仓" }[t] || (t || "—");
    },
    async openStockCountDlg() {
      try { await this.loadWarehouses(); }
      catch (e) { this.toastMsg(this.failMsg(e) || "仓库列表加载失败", "err"); return; }
      const opts = this.warehouseOptions();
      if (!opts.length) { this.toastMsg("没有可用仓库（/wms/warehouses/ 返回空）", "warn"); return; }
      const fields = [{
        key: "warehouse", label: "仓库", type: "select", required: true, options: opts,
      }];
      this.openDlg("newsc", "新建盘点（全盘）", fields,
                   { warehouse: opts[0].value }, null, "");
      this.dlg.hint = "建单会自动带出该仓库的账面明细；抽盘 / 动碰盘（按货位范围）留第二版。";
    },
    async saveStockCount() {
      const v = this.dlg.values;
      const res = await API.post(B + "/wms/stock-counts/",
                                 { warehouse: Number(v.warehouse), scope: "full" },
                                 { idem: this.dlg.idem });
      return res;
    },

    /* ================= 盘点（第一版：全盘） ================= */
    async loadStockCounts(page) {
      const st = this.stockCount;
      const targetPage = page || st.page || 1;
      const seq = (st._listSeq || 0) + 1;
      st._listSeq = seq;
      st.requestPage = targetPage;
      st.loading = true; st.err = "";
      try {
        const d = await API.get(B + "/wms/stock-counts/?page=" + targetPage);
        if (st._listSeq !== seq) return;
        st.rows = (d && d.results) || [];
        st.total = (d && typeof d.count === "number") ? d.count : st.rows.length;
        st.page = targetPage;
        st.hasNext = !!(d && d.next); st.hasPrev = !!(d && d.previous);
      } catch (e) {
        if (st._listSeq !== seq) return;
        st.err = this.failMsg(e) || "盘点单加载失败";
        st.rows = [];
      } finally { if (st._listSeq === seq) st.loading = false; }
    },

    async gotoStockCountPage(delta) {
      const st = this.stockCount;
      if (st.loading || (delta === -1 && !st.hasPrev) || (delta === 1 && !st.hasNext) || ![-1, 1].includes(delta)) return;
      await this.loadStockCounts(st.page + delta);
    },

    async openStockCount(row) {
      const st = this.stockCount;
      const seq = (st._linesSeq || 0) + 1;
      st._linesSeq = seq;
      st.sel = row;
      st.lines = []; st.linesErr = ""; st.actionErr = "";
      if (!row) { st.linesLoading = false; return; }
      st.linesLoading = true;
      try {
        const d = await API.get(B + "/wms/stock-counts/" + row.id + "/lines/");
        if (st._linesSeq === seq) st.lines = (d && d.results) || [];
      } catch (e) {
        if (st._linesSeq === seq) st.linesErr = this.failMsg(e) || "明细加载失败";
      } finally { if (st._linesSeq === seq) st.linesLoading = false; }
    },

    /* counted_qty 是 **decimal 字符串**（"1200.000"）；比较前必须 Number()，
       否则 "200.00" !== 200。这里统一给一个"是否有差异"的判据，
       模板不各自比较。 */
    scHasDiff(line) {
      if (!line) return false;
      if (line.counted_qty === null || line.counted_qty === undefined || line.counted_qty === "") return false;
      const d = Number(line.diff_qty);
      return isFinite(d) && d !== 0;
    },
    /* 未填实盘 → 「未盘」，**不是 0**（0 是"盘了但确实是 0"，两件事不能混） */
    scCountedText(line) {
      if (!line) return "—";
      const v = line.counted_qty;
      if (v === null || v === undefined || v === "") return "未盘";
      return String(v);
    },
    /* 已盘 N / 共 M：优先用后端 counted_count / line_count，缺失再自己数 */
    scProgress(head) {
      const h = head || {};
      const total = (typeof h.line_count === "number") ? h.line_count
        : (this.stockCount.lines || []).length;
      let done = (typeof h.counted_count === "number") ? h.counted_count : null;
      if (done === null) {
        done = (this.stockCount.lines || []).filter((l) => l && l.is_counted).length;
      }
      return done + " / " + total;
    },
    /* 三个状态动作：错误一律**原样显示后端原文**（三条硬约束都写得很完整，
       用"操作失败"覆盖等于把"下一步该做什么"扔掉）。 */
    async scAction(action) {
      const st = this.stockCount;
      const row = st.sel;
      if (!row || st.saving) return;
      const selectionSeq = st._linesSeq;
      st.saving = true; st._actionSaving = true; st.actionErr = "";
      try {
        const res = await API.post(B + "/wms/stock-counts/" + row.id + "/" + action + "/", {},
                                  { idem: idemKey("sc-" + action + "-" + row.id) });
        if (st._linesSeq === selectionSeq && st.sel && st.sel.id === row.id) {
          st.sel = Object.assign({}, row, res || {});
          await this.openStockCount(st.sel);        // 重拉明细（过账后行会变）
        }
        await this.loadStockCounts();
        const result = { start: "已开始盘点", finish: "已提交审核", post: "已过账" }[action] || "已执行";
        this.toastMsg((row.count_no ? row.count_no + "：" : "") + result, "ok");
      } catch (e) {
        const message = this.failMsg(e) || "操作失败";
        if (st._linesSeq === selectionSeq && st.sel && st.sel.id === row.id) st.actionErr = message;
        this.toastMsg((row.count_no ? row.count_no + "：" : "") + message, "err");
      } finally { st._actionSaving = false; st.saving = Object.keys(st._linePending || {}).length > 0; }
    },

    /* 录实盘：PATCH 只发 counted_qty / remark（后端只接受这两个）。
       空输入 = 清空实盘（发 null），不是发 0 —— 0 是"盘出来是 0"。 */
    async scSaveLine(line, rawQty, rawRemark) {
      if (!line) return;
      const st = this.stockCount;
      const body = {};
      const q = String(rawQty === undefined || rawQty === null ? "" : rawQty).trim();
      if (q === "") body.counted_qty = null;
      else {
        const n = Number(q);
        if (!isFinite(n)) { this.toastMsg("实盘数量必须是数字", "err"); return; }
        body.counted_qty = n;
      }
      if (rawRemark !== undefined) body.remark = String(rawRemark || "").trim();
      const pending = st._linePending || (st._linePending = {});
      const lineKey = String(line.id);
      const pendingKey = JSON.stringify([body.counted_qty, body.remark]);
      const prior = pending[lineKey];
      if (prior && prior.key === pendingKey) return;
      const unchanged = () => rawRemark === undefined && line.counted_qty !== undefined &&
        q === (line.counted_qty === null ? "" : String(line.counted_qty).trim());
      if (!prior && unchanged()) return;
      const entry = {key: pendingKey, promise: null};
      pending[lineKey] = entry;
      const selectionSeq = st._linesSeq;
      st.saving = true;
      entry.promise = (async () => {
        if (prior) { try { await prior.promise; } catch (_) { /* A later edit can still be saved. */ } }
        if (unchanged()) return;
        const res = await API.patch(B + "/wms/stock-count-lines/" + line.id + "/", body,
                                    { idem: idemKey("scline-" + line.id) });
        Object.assign(line, res || {});
        /* diff_qty 由后端算；这里重拉一次明细，避免前端自己算 diff 与后端口径不一致 */
        if (pending[lineKey] === entry && st._linesSeq === selectionSeq && st.sel) {
          const selectedId = st.sel.id;
          let fresh;
          try {
            fresh = await API.get(B + "/wms/stock-counts/" + selectedId + "/");
          } catch (e) {
            if (pending[lineKey] === entry && st._linesSeq === selectionSeq && st.sel && st.sel.id === selectedId) {
              st.sel.actions = {};
              st.actionErr = "实盘数量已保存，但单据状态刷新失败。请刷新页面并重新选择盘点单。";
              this.toastMsg(st.actionErr, "warn");
            }
            return;
          }
          if (pending[lineKey] === entry && st._linesSeq === selectionSeq && st.sel && st.sel.id === selectedId) {
            const listRow = (st.rows || []).find((item) => item.id === selectedId);
            if (listRow) Object.assign(listRow, fresh);
            await this.openStockCount(fresh);
          }
        }
      })();
      try {
        await entry.promise;
      } catch (e) {
        this.toastMsg(this.failMsg(e) || "保存失败", "err");
      } finally {
        if (pending[lineKey] === entry) delete pending[lineKey];
        st.saving = !!st._actionSaving || Object.keys(pending).length > 0;
      }
    },

    /* ================= 出入库管理 ================= */
    /* 接口带时区的时间按工厂配置时区展示；无法识别的值保留原文，避免编造时间。 */
    wmsOrderTime(value) {
      if (!value) return "—";
      const raw = String(value);
      if (!/[T ]\d{2}:\d{2}.*(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw)) return raw;
      const date = new Date(raw);
      if (Number.isNaN(date.getTime())) return raw;
      return new Intl.DateTimeFormat("zh-CN", {
        timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hourCycle: "h23"
      }).format(date);
    },
    inventoryDetail: { open: false, loading: false, err: "", row: null, data: null },
    _inventoryDetailSeq: 0,
    _inventoryDetailReturnFocus: null,
    openInventoryDetail(row, trigger) {
      if (!row || !Number.isInteger(Number(row.id)) || Number(row.id) < 1) return;
      this._inventoryDetailReturnFocus = trigger || null;
      this.inventoryDetail = { open: true, loading: false, err: "", row, data: null };
      const opened = this.inventoryDetail;
      this.$nextTick(() => {
        if (this.inventoryDetail !== opened || !opened.open) return;
        const close = document.getElementById("inventory-detail-close");
        if (close) close.focus();
      });
      return this.loadInventoryDetail();
    },
    async loadInventoryDetail() {
      const st = this.inventoryDetail;
      if (!st.open || !st.row) return;
      const seq = ++this._inventoryDetailSeq;
      st.loading = true; st.err = ""; st.data = null;
      try {
        const data = await API.get(B + "/wms/inventories/" + encodeURIComponent(st.row.id) + "/");
        if (seq === this._inventoryDetailSeq && this.inventoryDetail === st) st.data = data;
      } catch (e) {
        if (seq === this._inventoryDetailSeq && this.inventoryDetail === st) st.err = this.failMsg(e) || "库存详情加载失败";
      } finally {
        if (seq === this._inventoryDetailSeq && this.inventoryDetail === st) st.loading = false;
      }
    },
    closeInventoryDetail() {
      ++this._inventoryDetailSeq;
      this.inventoryDetail.open = false;
      const trigger = this._inventoryDetailReturnFocus;
      this._inventoryDetailReturnFocus = null;
      if (trigger && trigger.isConnected && typeof trigger.focus === "function") trigger.focus();
    },
    issueDetail: { open: false, loading: false, err: "", row: null, data: null },
    _issueDetailSeq: 0,
    _issueDetailReturnFocus: null,
    openIssueDetail(row, trigger) {
      if (!row || !Number.isInteger(Number(row.id)) || Number(row.id) < 1) return;
      this._issueDetailReturnFocus = trigger || null;
      this.issueDetail = { open: true, loading: false, err: "", row, data: null };
      const opened = this.issueDetail;
      this.$nextTick(() => {
        if (this.issueDetail !== opened || !opened.open) return;
        const close = document.getElementById("issue-detail-close");
        if (close) close.focus();
      });
      return this.loadIssueDetail();
    },
    async loadIssueDetail() {
      const st = this.issueDetail;
      if (!st.open || !st.row) return;
      const seq = ++this._issueDetailSeq;
      st.loading = true; st.err = ""; st.data = null;
      try {
        const data = await API.get(B + "/mds/issues/" + encodeURIComponent(st.row.id) + "/");
        if (seq === this._issueDetailSeq && this.issueDetail === st) st.data = data;
      } catch (e) {
        if (seq === this._issueDetailSeq && this.issueDetail === st) st.err = this.failMsg(e) || "投料单加载失败";
      } finally {
        if (seq === this._issueDetailSeq && this.issueDetail === st) st.loading = false;
      }
    },
    closeIssueDetail() {
      ++this._issueDetailSeq;
      this.issueDetail.open = false;
      const trigger = this._issueDetailReturnFocus;
      this._issueDetailReturnFocus = null;
      if (trigger && trigger.isConnected && typeof trigger.focus === "function") trigger.focus();
    },
    openWmsOrderDetail(row, trigger) {
      if (!row || !["inbound", "outbound", "transfer"].includes(row.order_type) || !Number.isInteger(Number(row.id)) || Number(row.id) < 1) return;
      this._wmsOrderDetailReturnFocus = trigger || null;
      this.wmsOrderDetail = { open: true, loading: false, err: "", row: row, data: null };
      const opened = this.wmsOrderDetail;
      this.$nextTick(() => {
        if (this.wmsOrderDetail !== opened || !opened.open) return;
        const close = document.getElementById("wms-order-detail-close");
        if (close && typeof close.focus === "function") close.focus();
      });
      return this.loadWmsOrderDetail();
    },
    async loadWmsOrderDetail() {
      const st = this.wmsOrderDetail;
      if (!st.open || !st.row) return;
      const seq = ++this._wmsOrderDetailSeq;
      const path = { inbound: "inbound-orders", outbound: "outbound-orders", transfer: "transfer-orders" }[st.row.order_type];
      st.loading = true; st.err = ""; st.data = null;
      try {
        const data = await API.get(B + "/wms/" + path + "/" + encodeURIComponent(st.row.id) + "/");
        if (seq === this._wmsOrderDetailSeq && this.wmsOrderDetail === st) st.data = data;
      } catch (e) {
        if (seq === this._wmsOrderDetailSeq && this.wmsOrderDetail === st) st.err = this.failMsg(e) || "单据详情加载失败";
      } finally {
        if (seq === this._wmsOrderDetailSeq && this.wmsOrderDetail === st) st.loading = false;
      }
    },
    closeWmsOrderDetail() {
      ++this._wmsOrderDetailSeq;
      this.wmsOrderDetail.open = false;
      const trigger = this._wmsOrderDetailReturnFocus;
      this._wmsOrderDetailReturnFocus = null;
      if (trigger && trigger.isConnected && typeof trigger.focus === "function") trigger.focus();
    },

    /* ================= 质量管理：待检清单 =================
       数据来自 GET /mes/quality/pending/，判据在后端（用 qc_progress 算缺口），
       前端只渲染 —— 缺口/次数两边各算一遍迟早对不上。 */
    async loadQcPending() {
      const st = this.qcPending;
      st.loading = true; st.err = "";
      try {
        const d = await API.get(B + "/mes/quality/pending/");
        st.workorders = (d && d.workorders) || [];
        st.dispatches = (d && d.dispatches) || [];
        st.counts = (d && d.counts) || { workorders: 0, dispatches: 0 };
      } catch (e) {
        /* 与列表各自报错：待检接口挂了不该让历史记录也空白，
           反之亦然。清空 + 显示 err，不假装"没有待检"（那会让人以为活干完了）。 */
        st.workorders = []; st.dispatches = [];
        st.err = this.failMsg(e) || "待检清单加载失败";
      } finally {
        st.loading = false;
      }
    },

    /* 自动排产页：加载输入体检数据。
       失败时**不清空**已有结果（与仓库大屏同一条纪律）：
       排产页的"上次体检结果"比"一片空白"有用得多。 */
    async loadScheduling() {
      const st = this.scheduling;
      st.loading = true; st.err = "";
      /* 两个接口各自 try：体检挂了不该让策略列表也空（反之亦然）。
         体检是"能不能排"的前置，策略是"怎么排"的选择，缺一个页面都不可用，
         但错误要能分别提示 —— 否则用户不知道该去修什么。 */
      try {
        st.data = await API.get(B + "/mes/scheduling/overview/");
        if (!st.policyId) {
          const def = (st.data.policies || []).find((p) => p.is_default)
                   || (st.data.policies || [])[0];
          if (def) st.policyId = String(def.id);
        }
      } catch (e) {
        st.err = this.failMsg(e) || "排产概览加载失败";
      }
      try {
        st.readiness = await API.get(B + "/mes/scheduling/readiness/");
      } catch (e) {
        st.readiness = null;
      }
      st.loading = false;

      /* 视角在数据到位之后才落（放在前面落的话，甘特那边还要再等一次渲染）。
         深链 `#scheduling?tab=gantt` 由 onHashChange 先写进 scheduling.tab；
         这里只处理"凭什么默认值"：hash 没带就用 localStorage 记住的偏好。 */
      this.applySchedTabFromHash();
      if (st.tab === "gantt") await this.schedGanttEnsure();
    },

    /* =====================================================================
       自动排产 · 甘特视角（2026-10-21 新增）
       ---------------------------------------------------------------------
       数据来源两条路，**都必须能用**：
         ① 明细接口 GET /mes/scheduling/runs/<pk>/  —— 看历史记录用
            （be-fixes 并行开发中；未就绪时返回 404，界面给"接口未就绪"而不是白屏）
         ② 排产接口 POST /mes/scheduling/run/ 的响应里本来就带 rows + base_time
            —— 点【跑一次排产】之后直接拿它画，**不依赖 ①**
            这条很关键：闭环（选策略 → 排 → 看甘特）今天就能用，
            而看历史记录的能力等接口上线后自动补上。
       ===================================================================== */

    /* ---------- 视角切换 ---------- */
    setSchedTab(tab) {
      const st = this.scheduling;
      const next = tab === "gantt" ? "gantt" : "list";
      if (st.tab === next) return;
      st.tab = next;
      if (next !== "gantt") this.schedGanttTipOff();
      try { localStorage.setItem(LS_SCHED_TAB, next); } catch (e) { /* 隐私模式忽略 */ }
      /* 写回 hash 而不是 location.hash：replaceState 不触发 hashchange，
         否则每切一次视角都会走一遍 onHashChange → loadView → 重拉接口。 */
      try {
        history.replaceState(null, "", "#scheduling" + (next === "gantt" ? "?tab=gantt" : ""));
      } catch (e) { /* 沙箱下可能不支持 */ }
      if (next === "gantt") this.$nextTick(() => this.schedGanttEnsure());
    },

    /* hash 里带 ?tab=gantt 时以 hash 为准（深链优先于记住的偏好）。 */
    applySchedTabFromHash() {
      let tab = "";
      try { tab = parseHash(currentFragment()).query.tab || ""; } catch (e) { tab = ""; }
      if (tab === "gantt" || tab === "list") this.scheduling.tab = tab;
      return this.scheduling.tab;
    },

    /* 进甘特视角时保证"有东西可看"：已有 model 就重算（刷"现在"竖线），
       否则按 当前记录 → 最近一条记录 → 空态 的顺序降级。 */
    async schedGanttEnsure() {
      const g = this.scheduling.gantt;
      if (g.detail && !g.loading) { this.schedGanttRender(); return; }
      if (g.loading) return;
      const runs = (this.scheduling.data && this.scheduling.data.runs) || [];
      if (g.runId) { await this.schedGanttLoad(g.runId); return; }
      if (runs.length) { await this.schedGanttLoad(String(runs[0].id)); return; }
      g.emptyKind = "no-run";
      g.model = null;
      g.detail = null;
    },




    /* 排产页顶部那两个按钮（2026-10-19 拆成【排产预览】【自动排产】）：
       有选中就只算选中的，没选中才排全部。这个"有选中优先"的语义
       要在界面上写清楚（按钮文案随之变），否则用户选了两张却排了 18 张，
       会觉得系统不听使唤。

       mode 由按钮传进来：
         "preview" = 排产预览（弹窗只读，底部只有【关闭】）
         "apply"   = 自动排产（弹窗底部【取消】【应用】） */
    async runSchedulingPicked(mode) {
      const ids = this.schedSelIdList();
      await this.openSchedDlg(ids, mode);   // 空数组 = 全部未开始工单
    },

    /* 执行排产（**只生成预览，不改任何派工单**）。
       用户拍板"先预览、再确认"，所以这里成功之后不刷新列表、
       不动派工单，只把结果摆出来等确认。 */
    async runScheduling() {
      const st = this.scheduling;
      st.running = true; st.runErr = "";
      try {
        const body = st.policyId ? { policy_id: Number(st.policyId) } : {};
        st.result = await API.post(
          B + "/mes/scheduling/run/", body, { idem: idemKey("sched-run") });
        this.toastMsg(
          "排产完成：" + st.result.solver_status +
          /* ⚠ 这里必须用模块级函数 fmtNum，不能写 numFmt ——
             numFmt 是**组件方法**（app 对象上的），在方法内部直接调用会
             ReferenceError（不是 this 上下文里的作用域）。实测报错
             "numFmt is not defined"，页面顶部红条。 */
          " · 目标值 " + fmtNum(st.result.objective_value) +
          " · " + st.result.solve_ms + "ms", "ok");
      } catch (e) {
        st.runErr = this.failMsg(e) || "排产失败";
      } finally {
        st.running = false;
      }
    },

    /* 本次预览里有"已排产"的工单 → 【应用】必须置灰（2026-10-26 用户要求）。
       后端在 apply 里也拦了（400），前端置灰是为了**别让人点了才被拒** ——
       "点了没反应/报错"和"一眼看到为什么不能点"是两种体验。
       为什么整次排产都不能应用，而不是跳过这几张：
       用户点的是"应用这次排产结果"，悄悄少写几张，他拿到的是半个计划，
       而界面显示"应用成功"，那比直接拒绝更危险。 */
    schedApplyBlocked() {
      const r = this.schedDlg && this.schedDlg.result;
      if (!r || !Array.isArray(r.scheduled_wo) || !r.scheduled_wo.length) return "";
      const total = r.scheduled_wo.length;
      const inProd = r.scheduled_wo.filter((w) => (w.in_progress || 0) > 0).length;
      const names = r.scheduled_wo.slice(0, 3).map((w) => w.wo_no).join("、");
      return total + " 张工单已经排过产（" + names + (total > 3 ? "…" : "") + "），"
             + "已排产的只能预览、不能再次应用"
             + (inProd ? "；其中 " + inProd + " 张已开工/完工，属于既成事实"
                       : "；未开工的可在「派工单」页删除后再重排");
    },

    /* 某张工单已有派工单的概况文案（预览表格/提示里用） */
    schedExistingText(w) {
      if (!w) return "";
      const parts = w.count + " 张派工单";
      if (w.in_progress) parts += " · " + w.in_progress + " 张在产";
      return parts;
    },

    /* 选中的行 id 数组（selIds 是 {id:true} 的集合） */
    selIdList() {
      return Object.keys(this.selIds || {}).map(Number).filter((n) => n > 0);
    },

    /* 「为什么现在不能排产」—— 一句人话，按钮 tooltip 与提示条共用。
       为什么收成一个方法而不是在模板里写嵌套三元：
         1. 三种原因（没求解器 / 没策略 / 没待排）**补数动作完全不同**，
            合成一句"无法排产"等于让用户自己猜该去干什么；
         2. 模板里写成嵌套三元之后，加第四种原因时没人愿意去动它，
            最后会退化成"只报第一种原因，其余静默"。
       判据全部取自后端 overview（与 can_run 的组成一一对应），
       前端不自己推算 —— 两边各算一遍必然出现"按钮亮着但排不了"。 */
    schedBlockReason() {
      const d = this.scheduling.data;
      if (!d) return "排产体检还没加载完";
      if (d.solver_available === false) {
        return "排产求解器（OR-Tools）未安装，无法排产。请在运行本服务的那个 Python 下执行：" +
               (d.solver_install_hint || "pip install ortools");
      }
      if (!(d.policies || []).length) {
        return "还没有排产策略：请先建一条（或运行 seed_scheduling_policies 灌入内置策略）";
      }
      if (!(d.pending > 0)) {
        return "没有待排工单（只有「未开始」的工单参与排产）";
      }
      return "按当前策略算一遍，结果先预览、确认后才写派工单";
    },

    /* 打开排产预览弹窗。woIds 为空 = 全部未开始工单。
       mode: "apply"（默认，底部有【取消】【应用】）
             "preview"（只读，底部只有【关闭】） */
    async openSchedDlg(woIds, mode) {
      const d = this.schedDlg;
      d.open = true; d.loading = true; d.err = ""; d.result = null;
      /* 每次打开都清掉上一次的"已应用"凭据：
         不清的话第二次打开会直接显示上一轮的"已完成"横幅，
         看起来像这次还没算就已经应用了。 */
      d.applied = null;
      d.mode = (mode === "preview") ? "preview" : "apply";
      d.woIds = (woIds || []).slice();
      try {
        const body = { wo_ids: d.woIds };
        if (this.scheduling.policyId) {
          body.policy_id = Number(this.scheduling.policyId);
        }
        d.result = await API.post(
          B + "/mes/scheduling/run/", body, { idem: idemKey("sched-run") });
      } catch (e) {
        d.err = this.failMsg(e) || "排产失败";
      } finally {
        d.loading = false;
      }
    },

    /* 确认应用（这一步才写派工单）。二次确认：不可撤销。 */
    async applySchedDlg() {
      const d = this.schedDlg;
      if (!d.result || d.applying) return;
      /* 预览模式没有「应用」按钮，但函数本身也要挡住：
         模板里 x-show 只是隐藏，键盘/脚本仍可能调到 —— 这不是理论风险，
         项目里已经踩过"看着没有的按钮其实能被触发"的坑。 */
      if (d.mode !== "apply") return;
      const ok = await this.askConfirm({
        title: "应用排产结果",
        text: "将把这次排产的机台与计划起止写入派工单。应用后无法撤销" +
              "（只能重新排产覆盖）。确认应用？",
        okText: "确认应用",
      });
      if (!ok) return;
      d.applying = true;
      try {
        const res = await API.post(
          B + "/mes/scheduling/runs/" + d.result.run_id + "/apply/", {},
          { idem: idemKey("sched-apply") });
        /* **不关窗**（2026-10-26 用户反馈）：`d.applied` 一赋值，标题就变
           「排产已应用（已写入派工单）」、页脚收起【应用】、顶部出现结果横幅
           （新建 / 更新 / 跳过几张）。原来这里是 `open=false` + `result=null`，
           等于把唯一凭据当场清空，只留一个几秒后自动消失的 toast ——
           而这一下**改的是现场计划**，用户既没法核对写了什么，
           也容易以为没生效、再排一次。 */
        d.applied = res;
        this.toastMsg(res.detail || "已应用", "ok");
        if (this.isListView) await this.reload();
        /* 在「自动排产」页里应用后必须就地重拉：待排清单、体检、排产记录
           三块都变了（工单可能因为刚派了工而不再"待排"）。
           只刷列表页（isListView）会让这一页停在应用前的样子 ——
           用户会以为没生效，然后再排一次。 */
        if (this.view === "scheduling") await this.loadScheduling();
      } catch (e) {
        this.toastMsg(this.failMsg(e) || "应用失败", "err");
      } finally {
        d.applying = false;
      }
    },

    /* 关闭 = 放弃（留痕但不删记录）。 */
    closeSchedDlg() {
      const d = this.schedDlg;
      /* 已应用过的记录**不能**再发 discard：
         后端对非 preview 状态会回 400「已应用的记录不能放弃」，
         前端 catch 掉之后什么也不会发生 —— 但那是"发一个必然失败的请求"，
         日志里会留一条误导性的 400。判据在本地，发请求前就该拦住。 */
      if (!d.applied && d.result && d.result.run_id) {
        API.post(B + "/mes/scheduling/runs/" + d.result.run_id + "/discard/",
                 {}, { idem: idemKey("sched-discard") }).catch(() => {});
      }
      d.open = false; d.result = null; d.woIds = []; d.applied = null;
    },

    /* 应用预览结果到派工单（这一步才写库）。
       要二次确认：它会改掉现场的机台与计划时间，
       而且没有撤销入口（只能再排一次覆盖）。 */
    async applyRun(runId) {
      const st = this.scheduling;
      if (!runId) return;
      const ok = await this.askConfirm({
        title: "应用排产结果",
        text: "将把这次排产的机台与计划起止写入派工单（已开工的工单会被跳过）。" +
              "应用后无法撤销 —— 只能重新排产覆盖。确认应用？",
        okText: "确认应用",
      });
      if (!ok) return;
      st.acting = true;
      try {
        const res = await API.post(
          B + "/mes/scheduling/runs/" + runId + "/apply/", {},
          { idem: idemKey("sched-apply") });
        this.toastMsg(res.detail || "已应用", "ok");
        st.result = null;
        await this.loadScheduling();
      } catch (e) {
        this.toastMsg(this.failMsg(e) || "应用失败", "err");
      } finally {
        st.acting = false;
      }
    },

    async discardRun(runId) {
      const st = this.scheduling;
      if (!runId) return;
      st.acting = true;
      try {
        const res = await API.post(
          B + "/mes/scheduling/runs/" + runId + "/discard/", {},
          { idem: idemKey("sched-discard") });
        this.toastMsg(res.detail || "已放弃", "info");
        st.result = null;
        await this.loadScheduling();
      } catch (e) {
        this.toastMsg(this.failMsg(e) || "放弃失败", "err");
      } finally {
        st.acting = false;
      }
    },

    /* 从待检行打开「质检」录入弹窗。
       为什么必须锁定工单/派工单：它们是主键，用户不知道也背不下来；
       手填错一个不报错 —— 质检记录就挂到别的工单上了，而它是质量事故的
       追责凭证（改不回来，因为 PROTECT 且是审计依据）。
       正常路径就该是"点那一行 → 表里已经填好是哪张单"。 */
    async openQcFromPending(row, fromDispatch) {
      const woId = fromDispatch ? row.work_order : row.id;
      const woNo = row.wo_no || "";
      const fields = (PAGES.quality.form || []).map((f) => {
        if (f.key === "work_order") {
          return Object.assign({}, f, {
            locked: true,
            lockedNote: "来自待检清单：" + (woNo || woId),
          });
        }
        if (f.key === "dispatch") {
          return Object.assign({}, f,
            fromDispatch
              ? { locked: true, lockedNote: "来自待检清单：" + (row.dispatch_no || row.id) }
              : { locked: true, lockedNote: "本次按整批质检（不挂派工单）" });
        }
        return f;
      });
      const preset = {
        work_order: String(woId),
        dispatch: fromDispatch ? String(row.id) : "",
        /* qc_type 默认「巡检」：待检清单里最常见的就是"该巡检了"。
           首检/终检由质检员按实际选。 */
        qc_type: "ipqc",
        result: "pass",
        qty_checked: "",
        qty_defect: "",
        defect_code: "", defect_desc: "",
        inspector: this.me.display_name || this.me.username || "",
      };
      /* 检验数量**预填**（2026-10-30）：
         抽检 → 填一个批次（如 30.5），全检 → 填还差的量。
         为什么预填：这张单的判定按"记录条数"（抽检）或"检验量合计"（全检），
         而这一栏原来默认空、默认 0 —— 实测某单 7 条合格记录里 5 条是 0，
         既证明不了检过货，也把门禁刷成了摆设。预填一个**有意义**的默认值，
         质检员只要确认数字对不对，而不是从"不知道填什么"开始。
         巡检不预填：巡检按时钟判，现场"走一圈看一眼"未必记数量。 */
      const mode = row.inspection_mode || (row.inspection_requirement || {}).mode;
      const req = row.inspection_requirement || {};
      const prog = row.qc_progress || {};
      if (mode === "sampling" && req.lot) {
        /* 后端下发的是 Decimal 的字符串形（"30.5000"）——
           直接塞进 number 输入框会显示成 30.5000。用 Number() 归一，
           不用 fmtNum：后者会加千分位（3,000），在 number 输入框里是非法的。 */
        preset.qty_checked = String(Number(req.lot));
      } else if (mode === "full" && Number(prog.gap_qty) > 0) {
        preset.qty_checked = String(Number(prog.gap_qty));
      }
      this.openDlg("form",
                   "质检 · " + (fromDispatch ? (row.dispatch_no || row.id) : (woNo || woId)),
                   fields, preset, null, "");
      /* 标记"这次录入的合格记录必须填检验数量"（抽检/全检），
         提交前先拦一道 —— 后端也会拦（同一判据），但前端这一道能省一次往返，
         更重要的是：不让用户填完一整张表才被打回。 */
      this.dlg.qcRequireQty = (mode === "sampling" || mode === "full");
      /* 提示本单要求，让质检员知道"这一检要覆盖多少" */
      this.dlg.hint = row.inspection_mode_display
        ? "本单检验方式：" + row.inspection_mode_display +
          (req.lot ? "（每批 " + fmtNum(req.lot) + " 抽 1 次）" : "") +
          (prog.gap_qty !== undefined ? "，还差 " + fmtNum(prog.gap_qty) + " 件" : "") +
          (prog.gap_times !== undefined ? "，还差 " + prog.gap_times + " 次" : "")
        : "";
    },
    /* 出入库管理「+ 入库单 / + 出库单」：跳到对应单据页并**自动打开新增弹窗**。
       为什么跳页而不是在当前页弹同一个表单：
         · 那两页的 form 已经写好（含物料/单位/批次/目标货位），
           在这里复制一份 → 两份必然走偏（本项目"两处各算一遍"踩过多次）；
         · 建完单用户正好落在那页的列表里，能立刻看到刚建的这张，
           不用再切回来找。
       为什么用 await go() 再 openForm()：go() 是 async 且会 await 列表加载，
       不等它跑完就 openForm，pageTitle / cfg 还是上一页的 —— 弹窗标题会写错
       （"新增 出入库管理"），form 字段也会取错页面的定义。 */
    async newWmsOrder(type) {
      if (this.view !== "wms_orders" || !["inbound", "outbound"].includes(type)) return;
      const actor = this.me && this.me.id;
      const allowed = () => {
        const me = this.me;
        const menu = me && Array.isArray(me.menus) && me.menus.find(m => m.id === "wms_orders");
        return actor != null && me && me.id === actor && !!menu && menu.readonly === false;
      };
      if (!allowed()) {
        this.toastMsg("当前角色只能查看，不能新建单据", "info");
        return;
      }
      const page = type === "inbound" ? "inbound" : "outbound";
      await this.go(page);
      /* 跳转期间可能换账号或收权；必须仍在目标页且原菜单仍可写。 */
      if (this.view !== page || !allowed()) {
        this.toastMsg("权限或页面已变化，不能新建单据", "info");
        return;
      }
      await this.openForm(null);
    },

    /* ================= 任务与设备 ================= */
    get taskPoolTasksFiltered() {
      const st = this.taskPool;
      const q = String(st.taskQuery || "").trim().toLocaleLowerCase();
      if (!q) return st.tasks;
      return st.tasks.filter(t => [t.task_no, t.material_code, t.material_name, t.from_location, t.to_location, t.equipment_code].some(v =>
        String(v == null ? "" : v).toLocaleLowerCase().includes(q)));
    },
    get taskPoolEquipmentFiltered() {
      const st = this.taskPool;
      const q = String(st.equipmentQuery || "").trim().toLocaleLowerCase();
      if (!q) return st.equipment;
      return st.equipment.filter(e => [e.code, e.name, e.current_task_no].some(v =>
        String(v == null ? "" : v).toLocaleLowerCase().includes(q)));
    },
    async loadTaskPool() {
      const st = this.taskPool;
      const seq = (st._loadSeq || 0) + 1;
      st._loadSeq = seq;
      st.loading = true; st.err = "";
      try {
        const d = await API.get(B + "/wms/task-pool/");
        if (st._loadSeq !== seq) return;
        st.counts = (d && d.counts) || {};
        st.tasks = (d && d.tasks) || [];
        st.equipment = (d && d.equipment) || [];
      } catch (e) {
        if (st._loadSeq !== seq) return;
        st.err = this.failMsg(e) || "任务池加载失败";
        st.counts = {}; st.tasks = []; st.equipment = [];
      } finally {
        if (st._loadSeq === seq) st.loading = false;
      }
    },
    async openProductionTask(task, trigger) {
      if (this.productionTaskDlg.open && this.productionTaskDlg.saving) return;
      this._productionTaskReturnFocus = trigger || null;
      this.productionTaskDlg = {open:true, task, locations:[], location:"", locationCode:"", label:"", error:"", saving:false};
      const d = this.productionTaskDlg;
      this.$nextTick(() => {
        if (this.productionTaskDlg !== d || !d.open) return;
        const box = document.getElementById("production-task-dialog");
        if (box && typeof box.focus === "function") box.focus();
      });
      if (task.production_transfer) return;
      if (!task.production_warehouse) { d.error = "未找到申请的目标仓库，请刷新任务后重试。"; return; }
      d.saving = true;
      try {
        let page = 1, result;
        do {
          result = await API.get(B + "/wms/locations/?warehouse=" + encodeURIComponent(task.production_warehouse) + "&page=" + page);
          pickList(result).items.forEach(l => d.locations.push({value:String(l.id), label:(l.warehouse_code || "") + " / " + l.code}));
          page++;
        } while (result && result.next);
        if (!d.locations.length) d.error = "目标仓库没有可选库位，请先维护库位。";
      } catch (e) { d.locations = []; d.error = this.failMsg(e) || "加载库位失败，请重试。"; }
      finally { d.saving = false; }
    },
    closeProductionTask() {
      const d = this.productionTaskDlg;
      if (d.saving) return;
      d.open = false;
      const trigger = this._productionTaskReturnFocus;
      this._productionTaskReturnFocus = null;
      if (trigger && trigger.isConnected && typeof trigger.focus === "function") trigger.focus();
    },
    async assignProductionDestination() {
      const d = this.productionTaskDlg;
      if (!d.open || !d.task || d.saving || !d.location) return;
      d.saving=true; d.error="";
      try {
        const result = await API.post(B + "/wms/tasks/" + d.task.id + "/production-destination/", {location:d.location});
        d.locationCode = ""; d.task.to_location = result.location;
      } catch (e) { d.error = this.failMsg(e) || "库位分配失败"; }
      finally { d.saving=false; }
    },
    async confirmProductionArrival() {
      const d = this.productionTaskDlg;
      if (!d.open || !d.task || d.saving) return;
      d.saving=true; d.error="";
      try {
        const result = await API.post(B + "/wms/tasks/" + d.task.id + (d.task.production_transfer ? "/manual-complete/" : "/production-arrival/"), {location_code:d.locationCode, label_no:d.label});
        d.open=false; this.setNotice(result.detail || "已确认到库", "ok"); await this.loadTaskPool();
      } catch (e) { d.error = this.failMsg(e) || "确认失败"; }
      finally { d.saving=false; }
    },
    async confirmManualMove(task, trigger) {
      if (task.production_transfer) { await this.openProductionTask(task, trigger); return; }
      const confirmed = await this.askConfirm({
        title: "确认人工移库 · " + task.task_no,
        text: "请确认现场已完成搬运。确认后将更新来源和目标库位的库存。",
        okText: "确认完成",
      });
      if (!confirmed) return;
      try {
        const result = await API.post(B + "/wms/tasks/" + task.id + "/manual-complete/", {});
        this.setNotice(result.detail || "移库已完成", "ok");
      } catch (e) {
        this.setNotice(this.failMsg(e) || "移库未完成，请核对后重试。", "warn");
      }
      await this.loadTaskPool();
    },
    /* priority：接口是 **null**（表里没这个字段）→ 显示「—」。
       **绝不能显示 0**：0 会被读成"最低优先级"，那是编出来的等级。 */
    taskPriorityText(t) {
      const v = t ? t.priority : null;
      return (v === null || v === undefined) ? "—" : String(v);
    },
    /* 心跳三态：ok 绿 / timeout 黄 / never 灰。
       与 status 是**两件事**：在线但心跳超时 = 灯亮着但不报数了。 */
    beatCls(b) {
      return b === "ok" ? "ok" : (b === "timeout" ? "warn" : "mute");
    },
    beatText(b) {
      return b === "ok" ? "心跳正常" : (b === "timeout" ? "心跳超时" : "从未上报");
    },
    equipStatusCls(e2) {
      return e2 && e2.status === "fault" ? "err"
        : (e2 && e2.status === "online" ? "ok" : "mute");
    },
    /* 两边互相定位：任务行 → 设备；设备行 → 任务号。
       找不到对应项时**如实说没有**，不要静默返回空串（用户会以为绑定丢了）。 */
    taskEquipText(t) {
      if (!t || !t.equipment_code) return "未派设备";
      return t.equipment_code + (t.equipment_name ? " · " + t.equipment_name : "");
    },
    equipTaskText(e2) {
      if (!e2 || !e2.current_task_no) return "无当前任务";
      return e2.current_task_no;
    },

    dispWorkshopNodes() {
      /* ⚠ 两处形状要分清：
         · this.choices.workshops 的项是 {value,label}（**没有 code**）
         · 本函数返回的节点是 {code,label}
         所以这里把 value 映射成 code。别在别处直接读 choices.workshops[i].code
         （会拿到 undefined —— 上一版就是这么差点写出 bug 的）。
         choices 可能还没到（异步）甚至整个对象为空：全部走兜底，绝不抛 ——
         Alpine 对绑定无条件求值，这里抛一次整棵子树就没了。 */
      const c = this.choices || {};
      const list = Array.isArray(c.workshops) ? c.workshops : [];
      return [{ code: "", label: "全部" }].concat(list.map((w) => ({
        code: String((w && w.value) != null ? w.value : ""),
        label: (w && (w.label || w.value)) || "",
      })));
    },
    /* 树上每个车间（含「全部」）的派工单数量。
       三个要点都来自 team-lead 的约束：
       1) 「全部」用自己的请求取 count，**不拿各车间相加** —— 相加会漏掉
          "车间不在枚举里"的单（今天刚清过一张 composite 历史单，全库没有该车间机台）；
       2) 每个车间各一次 ?page_size=1（只读返回的 count，不拉行）；
       3) 并发用 **allSettled**：某个失败只让那个徽标显示 "—"，其余照常。
          用 all 的话一个失败全灭，树上全是 "—"，看起来像权限问题。
       调用时机：只在**进页 / 手动刷新**时算（loadView / reload），
       切换车间时不重算 —— 否则每点一次就打 8 个请求。 */
    async loadDispatchCounts() {
      if (this.dispCountsLoading) return;
      this.dispCountsLoading = true;
      const codes = [""].concat((this.choices.workshops || [])
        .map((w) => String((w && w.value) != null ? w.value : "")));
      const uniq = [];
      codes.forEach((c) => { if (c !== undefined && uniq.indexOf(c) < 0) uniq.push(c); });
      const req = (code) => API.get(B + "/mes/dispatches/?page_size=1" +
        (code ? "&workshop=" + encodeURIComponent(code) : ""))
        .then((d) => (d && typeof d.count === "number") ? d.count : null)
        .catch(() => null);
      try {
        const settled = await Promise.allSettled(uniq.map((c) => req(c)));
        const next = {};
        settled.forEach((r, i) => {
          next[uniq[i]] = (r.status === "fulfilled") ? r.value : null;
        });
        this.dispCounts = next;
      } finally {
        this.dispCountsLoading = false;
      }
      return this.dispCounts;
    },
    /* 徽标文案：加载中是 "…"，失败是 "—"，成功是数字。
       三者必须能区分 —— 用 0 当"取不到"会把"这个车间没有单"和"接口失败"混成一件事。 */
    dispCountText(code) {
      const k = String(code || "");
      if (this.dispCountsLoading && !(k in this.dispCounts)) return "…";
      if (!(k in this.dispCounts)) return "—";
      const v = this.dispCounts[k];
      return (v === null || v === undefined) ? "—" : String(v);
    },

    dispWorkshopIs(code) {
      return String(this.filters.workshop || "") === String(code || "");
    },
    /* 切换车间：设 filters → 写 hash → 重拉列表。
       **不先清空 rows**：loadList 只在成功回调里替换 rows，所以旧数据会留到新数据到达，
       现场网络慢时不会出现"清空 → 空白 2 秒 → 出现"（那会被当成"这个车间没数据"）。 */
    async selectDispatchWorkshop(code) {
      const c = String(code || "");
      if (this.filters.workshop === c) return;
      this.filters.workshop = c;
      this.page = 1;
      this.writeDispatchWorkshopHash(c);
      await this.loadList();
    },
    /* hash 里只带 workshop，**不带 page**：翻页不该污染分享链接 */
    /* 纯函数：hash 形状只有这一处生成（便于单测，也避免两处拼得不一样） */
    dispatchWorkshopHash(code) {
      return "#dispatches" + (code ? "?workshop=" + encodeURIComponent(code) : "");
    },
    writeDispatchWorkshopHash(code) {
      const want = this.dispatchWorkshopHash(code);
      /* replaceState 而不是 push：点十个车间不该产生十条历史，
         否则浏览器后退要按十次才回得去（team-lead 明确要求）。 */
      try {
        if (location.hash !== want) history.replaceState(null, "", want);
      } catch (e) {}
      return want;
    },
    /* choices（车间枚举）就绪后补一次校验。
       为什么需要：init 里解析 hash 时枚举可能还没到（异步），那时**不做判断**；
       等它到了再判一次，才既不会误清合法参数、也不会漏掉真的非法参数。 */
    revalidateDispatchWorkshop() {
      const h = String(location.hash || "").replace("#", "");
      const q = h.indexOf("?");
      let ws = "";
      try { ws = q < 0 ? "" : (new URLSearchParams(h.slice(q + 1)).get("workshop") || ""); }
      catch (e) { ws = ""; }
      if (!ws) return;
      const wsList = this.choices.workshops || [];
      if (!wsList.length) return;                 /* 还没到：保持现状 */
      const known = wsList.some((w) => String(w.value) === ws);
      if (!known) { this.resetDispatchWorkshopParam(ws); return; }
      /* 合法：如果正停在派工单页且还没选中它，补上选中并重拉列表 */
      if (this.view === "dispatches" && this.filters.workshop !== ws) {
        this.filters.workshop = ws;
        this.page = 1;
        this.loadList();
      }
    },

    /* 非法/已不存在的车间参数：**清掉地址栏里的参数**并说明原因。
       为什么必须清：
         1) 用户手改地址后刷新，地址栏还挂着非法参数，他看不出哪里错；
         2) 这个链接分享给别人/存成书签，下次打开还是错的；
         3) 现场最常见："别人发我个链接，我打开是空的" —— 而链接看起来合法。
       返回实际写入的 hash（测试用）。 */
    resetDispatchWorkshopParam(code) {
      this.toastMsg("URL 里的车间「" + code + "」不在车间枚举里，已回到「全部」", "warn");
      const want = this.writeDispatchWorkshopHash("");
      /* replaceState 可能被隐私模式/沙箱拒绝：那就退一步直接改 hash。
         直接改 hash 会触发一次 hashchange → onHashChange → 重新进本页，
         但那时参数已经干净了，不会循环。 */
      try {
        if (String(location.hash || "") !== want) location.hash = want;
      } catch (e) {}
      return want;
    },

    /* 进页面时按 hash 恢复选中。
       车间码不在枚举里（数据里删了 / 链接拼错）→ 回退「全部」**并清掉参数**，
       不停在一个永远空的列表上，也不静默留着错参数。 */
    syncDispatchWorkshopFromHash() {
      const h = String(location.hash || "").replace("#", "");
      const q = h.indexOf("?");
      let code = "";
      try { code = q < 0 ? "" : (new URLSearchParams(h.slice(q + 1)).get("workshop") || ""); }
      catch (e) { code = ""; }
      if (code) {
        /* **判据反过来**：只有在"已知集合非空"且"确实不在里面"时才判非法。
           集合为空 = 车间枚举还没到（异步），这时**保留参数、不做任何判断**。
           为什么：上一版写的是"不在已知集合里就清"，而 init 阶段 choices 可能是空的，
           于是合法车间（bag/print）被当成非法清掉 —— 校验的时机早于它依赖的数据。
           反过来的写法让"数据没到"变成**安全状态**，以后复用人也不会踩。 */
        const wsList = this.choices.workshops || [];
        const known = wsList.some((w) => String(w.value) === code);
        if (wsList.length > 0 && !known) {
          this.resetDispatchWorkshopParam(code);
          code = "";
        }
      }
      this.filters.workshop = code;
      return code;
    },

    async loadList(retry) {
      const c = this.cfg;
      if (!c) return;
      this.abortList();
      const seq = ++this._seq;
      const view = this.view;
      const ctrl = new AbortController();
      this._ctrl = ctrl;
      this.listLoading = true;
      this.listError = "";
      /* 字典页（分类/单位）：列表来自 /common/dict-items/，必须带 dict_type 过滤，
         否则会把所有字典项（含机器状态、权限之类）拉进这一页。
         dict_type 由 cfg.dictTypeCode 现查，不写死；查不到就报错，**不静默拉全量**。
         ⚠ 这段必须放在 loadList 里 —— 我上一版误插进了 loadSummary()，
         那里没有 c，init 阶段调用它直接 ReferenceError('c is not defined')，
         init 抛异常 → view 停在默认 home → **所有深链全挂**。 */
      if (c.dictTypeCode) {
        try {
          const tid = await this.dictTypeId(c.dictTypeCode);
          if (seq !== this._seq || view !== this.view) return;
          this.filters = Object.assign({}, this.filters, { dict_type: String(tid) });
        } catch (e) {
          if (seq !== this._seq || view !== this.view) return;
          this.listLoading = false;
          this.listError = this.failMsg(e);
          return;
        }
      }
      /* 质量管理页：**待检清单**与下方的历史记录是两个接口、两种口径，
         一起拉但互不阻塞 —— 待检接口挂了不该让历史记录也空白（反之亦然）。
         这里不 await：它是页面上方的一块附带信息，列表本身才是主内容。 */
      if (this.view === "quality") this.loadQcPending();
      /* 列顺序（服务端，跟账号走）：切页时取一次，已取过就跳过 */
      this.loadColOrder();
      /* 接口自带的口径说明（note）随每次请求重置：
         不然切到别的页面还会挂着上一页的说明，比没有说明更误导。 */
      this._listNote = "";
      try {
        // 只发 page：后端 PageNumberPagination 不认 size，PAGE_SIZE 固定 20
        // 例外：PAGES 里声明了 pageSize 的页面（孪生三页）—— 那些接口契约里
        // 明确支持 page_size，不传就会拿到 20 条却按 50 条算页数，翻页错位。
        const p = new URLSearchParams();
        p.set("page", String(this.page));
        if (c.pageSize) p.set("page_size", String(c.pageSize));
        /* 关键词原样发（`=` 前缀的精确匹配也走这一个参数）：
           后端 common/search.py 解析 "="，前端不需要知道"精确/模糊"的区别，
           也就不存在"前端把 = 删掉了"这种静默失效。
           白名单决定后端去哪些列找 —— 前端不传 kw_field。 */
        if (this.kw) p.set("kw", this.kw);
        /* fixedParams：页面级**固定**参数（不随筛选变的那些）。
           典型：物料信息要 `type=all` —— 它列的是「物料」（含原料/包材），
           不只是成品；不传这条，51 条里那 12 条原料档案在界面上根本看不到，
           而"改单价"恰恰要在它们身上做。
           为什么不直接写进 endpoint：`ep + row.id + "/"` 会把 id 拼到 query 后面
           （/products/?type=all5/），新增/改单全废 —— 这种"给请求加了参数、
           顺手把写路径弄坏"的改法最难查。
           顺序：**先 fixedParams、后 filters** —— 用户在下拉里选了类型就以他选的为准，
           没选才落在 fixedParams 的默认值上。 */
        if (c.fixedParams) {
          Object.keys(c.fixedParams).forEach((k) => p.set(k, String(c.fixedParams[k])));
        }
        for (const k of Object.keys(this.filters)) {
          if (this.filters[k]) p.set(k, this.filters[k]);
        }
        /* endpoint 自己带 query 的页面（如 "/mdm/enums?kind=units"）不能再拼 "?"，
           否则会变成 enums?kind=units?page=1 —— kind 的值被污染成 "units?page=1"，
           后端按 kind 找不到就直接报错或返回空。有 "?" 就用 "&"。 */
        const sep = c.endpoint.indexOf("?") >= 0 ? "&" : "?";
        const d = await API.get(c.endpoint + sep + p.toString(),
                                { signal: ctrl.signal });
        if (seq !== this._seq) return; // 过期响应，丢弃
        /* 兼容 results/items、count/total 两套字段名。
           listFrom：给"不是 DRF 分页结构"的接口挂一个适配器
           （如 /common/org/ 返回 {workshops, roles, note}、
             /mdm/enums 返回 {count, results, note}），
           就能整段复用列表页的表头 / 空态 / 搜索 / 列宽 / 翻页，
           不必为它单写一套渲染分支 —— 少一套分支 = 少一处会走偏的实现。
           适配器返回的 note 会被 pageNote 优先使用：口径说明跟着接口走，
           后端改了说法前端不用跟着改文案。 */
        const got = (typeof c.listFrom === "function") ? c.listFrom(d) : pickList(d);
        /* 前端过滤（clientFilter）：给"接口一次返回全量、但用户还是想搜"的页面用
           （目前只有语义类型那 9 行字典）。为什么放在这里而不是各页面自己写：
           搜索框、空态、清空条件的交互都在通用列表里，过滤若放在别处，
           就会出现"输入了、空态说没有符合条件、表里却还是全量"这种自相矛盾。
           注意是就地改 got（listFrom/pickList 造出来的局部对象），
           这样下面的 `this.rows = got.items` 一行不用动 —— 少一处会走偏的写法。 */
        if (typeof c.clientFilter === "function") {
          got.items = c.clientFilter(got.items, this.kw) || [];
          /* 分页条印的是"共 N 条"：过滤后 total 必须跟着变成过滤后的条数，
             否则搜出 2 行却显示"共 9 条"，用户会以为搜索没生效。 */
          got.total = got.items.length;
        }
        this.rows = got.items;
        this.total = got.total;
        /* 换了一页数据 -> 清空选择。
           全选框的语义是"全选本页"，选择范围就必须与本页严格同步；
           让旧选择跨页残留，屏幕上只勾了 20 行、实际持有 137 个 id，
           用户按"批量"时的心理预期和实际作用对象会完全对不上。 */
        this.selIds = {};
        if (got.note) this._listNote = String(got.note);
        /* 工单页：补每张工单的派工数量 + 刷新仍在展开的子行。
           不 await —— 列表本身已经可以看了，这些是"补齐"不是"前置条件"，
           让 20 个计数请求把首屏拖慢是本末倒置。 */
        this.afterListLoad();
        // 筛选后总数变少，当前页可能已越界 -> 回退到最后一页重新取
        if (this.page > this.pageCount && this.pageCount >= 1) {
          this.page = this.pageCount;
          await this.loadList(true);
          return;
        }
      } catch (e) {
        if (e && e.name === "AbortError") return;
        if (seq !== this._seq) return;
        // 越界页码（后端返回 404 Invalid page）只重试一次，回退到第 1 页
        if (!retry && this.page > 1 && e && e.status === 404) {
          this.page = 1;
          await this.loadList(true);
          return;
        }
        this.rows = [];
        this.total = 0;
        /* 404 在这里只有一个含义：**这个接口还不存在**（后端没上线 / 路径改了）。
           越界页码那种 404 已经在上面被"回退第 1 页"吃掉，走不到这一行。
           为什么要单独给人话：「请求失败 404」对 PM 等于"系统坏了"，
           而这实际是"功能还没接上"——两件事的下一步动作完全不同
           （前者报障、后者等版本）。文案里带上 endpoint，排查时能直接对。 */
        if (e && e.status === 404) {
          this.listError = "数据接口未就绪（" + c.endpoint + "）：" +
                           "后端接口还没上线或路径已变更，本页暂时没有数据。" +
                           "接口接入后点「重试」即可，无需刷新整页。";
        } else {
          this.listError = this.failMsg(e) || "列表加载失败";
        }
      } finally {
        if (seq === this._seq) this.listLoading = false;
      }
    },

    /* ---------- 搜索 / 筛选 / 翻页 ---------- */
    doSearch() {
      this.page = 1;
      this.clearNotice();
      if (this.view === "dispatches") this.writeDispatchWorkshopHash(this.filters.workshop || "");
      return this.loadList();
    },
    clearListFilters() {
      const dictType = this.view === "dict-items" ? this.filters.dict_type : null;
      this.kw = "";
      this.filters = dictType ? { dict_type: dictType } : {};
      return this.doSearch();
    },


    /* 明细表**实际渲染**的行：有搜索词就在已加载的行里筛，没有就原样返回。
       三个设计点，都不是随手写的：
       ① 只搜表头看得见的三个文本列（货位 / 物料名或编码 / 批次）；
          数量列不参与 —— 用户在"筛明细"里输入 12 想要的是"12 号货位"，
          不是"账面 12 的行"。
       ② 支持 `=` 前缀精确匹配，与列表页那个搜索框**同一套语法**
          （同一个组件、同一句 title；两处行为不一致才是最难解释的）。
       ③ 大小写不敏感：编码里有大写也有小写，用户不会去想这个。 */
    get scLines() {
      const rows = this.stockCount.lines || [];
      let kw = String(this.lineKw || "").trim();
      if (!kw) return rows;
      const exact = kw.indexOf("=") === 0;
      if (exact) kw = kw.slice(1).trim();
      if (!kw) return rows;                      // 只打了一个 "="：等同没搜
      const needle = kw.toLowerCase();
      return rows.filter((l) => {
        const cells = [l.location_code, l.material_name, l.material_code, l.batch_no];
        return cells.some((v) => {
          const text = String(v == null ? "" : v).toLowerCase();
          return exact ? text === needle : text.indexOf(needle) >= 0;
        });
      });
    },

    /* 「已筛 3/12 行」：两个数必须都给。
       只显示"3 行"的话，用户分不清是筛出来的还是这张单本来就只有 3 行 ——
       盘点场景下这个误会会让人以为账实数量不对。没搜索词时不显示。 */
    get lineHitText() {
      if (!String(this.lineKw || "").trim()) return "";
      const all = (this.stockCount.lines || []).length;
      return "已筛 " + this.scLines.length + " / " + all + " 行";
    },

    /* 输入即搜（防抖 300ms）—— **只有 PAGES 里写了 searchDebounce 的页生效**。
       为什么不做成全站行为：不少页面的搜索词会传给不支持 q 的后端接口
       （静默忽略），输入即搜会让用户"每打一个字都在转圈、结果还不变"，
       那比"按回车才搜"更让人怀疑系统。
       300ms 的取值理由：中文输入法一次拼写常打出 2~3 个字符，短于 200ms 会
       把半截拼音也发出去；长于 500ms 用户已经觉得"没反应"了。 */
    onSearchInput() {
      const c = this.cfg;
      if (!c || !c.searchDebounce) return;
      if (this._searchT) clearTimeout(this._searchT);
      /* 记住发起搜索时的页面：300ms 内用户可能已经切走了，
         定时器不能把上一页的关键字打到新页面上（会莫名其妙多一次请求）。 */
      const vid = this.view;
      this._searchT = setTimeout(() => {
        this._searchT = null;
        if (this.view !== vid) return;
        this.doSearch();
      }, c.searchDebounce);
    },
    onFilter() { return this.doSearch(); },
    gotoPage(p) {
      const n = Math.min(Math.max(1, parseInt(p, 10) || 1), this.pageCount);
      if (n === this.page) return;
      this.page = n;
      return this.loadList();
    },

    /* ---------- 工单 → 派工单（就地展开） ----------
       问题：工单与派工单原来是两个互不相干的页面，用户看不出"这张工单拆了
       哪几张派工单、拆到哪个机台、各做完多少"。派工单号本身已经带父子关系
       （工单 WO-20261017-0001 → 派工单 WO-20261017-0001-01/02/03），
       但光看编号还得自己拼，不如直接列出来。

       数据来源：GET /api/v1/mes/work-orders/{id}/dispatches/
       与报工弹窗的「派工单」下拉用的是**同一个接口**（见 loadDispatchOptions），
       所以字段口径只有一份，不会两处走偏。它返回 DRF 分页结构
       （count/next/previous/results），用 pickList 适配，与本项目其它列表一致。 */

    /* 当前页是否支持"父行带子行"。模板用它决定要不要渲染子行（其它页面
       不会多出一个空 <tbody>/<tr>）。 */
    get hasSubRows() {
      const c = this.cfg;
      return !!(c && (c.rowActions || []).some((a) => a.expand));
    },
    /* 子行 <td> 的 colspan：父行有多少个真实单元格，它就要跨多少列。
       操作列是条件渲染的（只读角色下也可能出现只读入口），所以跟着
       showActionCol 走，而不是写死 cfg.cols.length。
       **选择列 +1 是唯一固定加项**（2026-10-19 起）：
       原来的行首 twisty 独立列已删除（三角并入工单号单元格，见 base.html），
       所以这里从 `+2` 改成 `+1`。不改的话子表右边缘比父行多出一格（26px），
       看起来像"子表没对齐"，实际是 colspan 算多了。
       这也是改模板时必须同步的一处 —— 它与模板结构是**同一个事实**的两种表达。 */
    get subColspan() {
      const c = this.cfg;
      /* 自定义渲染的页面（如「自动排产」的待排工单表）没有 cfg.cols，
         列数由页面自己声明。不声明就会算出 1，子行被压成一条竖线。 */
      if (c && typeof c.subColspan === "number") return c.subColspan;
      return (c && c.cols ? c.cols.length : 0) + 1 + (this.showActionCol ? 1 : 0);
    },


    /* ---------- 产品档案（三 Block） ---------- */
    async openProductDetail(id) {
      const st = this.prodDetail;
      const seq = (st._loadSeq || 0) + 1;
      st._loadSeq = seq;
      st.open = true; st.loading = true; st.err = "";
      /* 二级页 = 可分享的 URL：`#products?id=<pk>`（**不是** `#product/<id>`：
         路由按整段 hash 匹配菜单 id，`product/12` 会被判 fallback→home）。
         用 replaceState 而不是改 hash —— 改 hash 会触发 hashchange，
         再走一遍 onHashChange，形成"打开→跳转→再打开"的循环。 */
      try {
        const wantHash = "#products?id=" + id;
        if (String(location.hash) !== wantHash) {
          history.replaceState(null, "", wantHash);
        }
        this._lastHashId = "products?id=" + id;
      } catch (e) { /* 沙箱下不支持，忽略 */ }
      st.id = id; st.p = null; st.steps = []; st.stepsRaw = []; st.stepCount = 0;
      st.versions = {open: false, loading: false, saving: false, error: '', revisions: [],
        boms: [], plans: [], selected: '', version: '', specification: '', planCode: '', planName: '', bom: '', route: '', plant: '', seq: 0};
      st.routeCode = ""; st.routeId = null; st.routes = []; st.routeErr = ""; st.bomCount = null; st.bomErr = "";
      try {
        /* 三块**各自独立**取数：一块挂了不影响另外两块（架构要求的块级降级）。
           ⚠ 每一块都要按"请求结果"判失败，不能按内容判 ——
           `steps.length === 0` 是合法的"没路线"，不是接口挂了。 */
        const [prod, route, boms] = await Promise.all([
          API.get(B + "/mdm/products/" + id + "/").catch((e) => ({ __err: e })),
          this.loadProductRoutes(id).catch((e) => ({ __err: e })),
          /* ⚠ 不要用 `/boms/?product=` 的 count 当"已配行数"：
             它只数**这个产品自己的** BOM 行（P-RH-004 是 6），
             而树上会展开半成品的下级（同一棵树 11 行）。
             摘要上的数必须和点开后的明细对得上，所以这里数**树**。 */
          API.get(B + "/mdm/boms/tree/").catch((e) => ({ __err: e })),
        ]);
        if (st._loadSeq !== seq || !st.open) return;
        if (prod && prod.__err) {
          const msg = this.failMsg(prod.__err) || "";
          /* 404 有两种含义，必须分开说：
             · 真不存在 → 去列表核对；
             · 存在但不在**可见范围**（实测：半成品的详情接口 404，列表默认只给成品）。
             后者不是"数据没维护"，而是"接口这一层没开放"，混说会让人去补一个不存在的东西。 */
          st.err = (msg.indexOf("No Product") >= 0 || (prod.__err && prod.__err.status === 404))
            ? "打不开这个物料：它不存在，或不在当前接口的可见范围（物料详情接口目前只提供成品；半成品请从 BOM 树进入）。"
            : (msg || "产品基本信息取不到");
        } else st.p = prod || null;

        if (route && route.__err) {
          st.routeErr = this.failMsg(route.__err) || "取不到";
        } else {
          st.routes = route;
          this.selectProductRoute(route.length ? route[0].id : null);
        }

        if (boms && boms.__err) {
          st.bomErr = this.failMsg(boms.__err) || "取不到";
        } else {
          st.bomCount = this.countBomNodesOf(boms.nodes, id);
        }
      } catch (e) {
        if (st._loadSeq !== seq || !st.open) return;
        st.err = this.failMsg(e) || "物料信息加载失败";
      }
      /* 编辑副本：code / over_delivery_rate 是只读的（后端 CREATE_ONLY / NEVER_WRITABLE），
         不复制进副本，避免"看起来能改"。 */
      const p0 = st.p || {};
      st.form = { name: p0.name || "", spec: p0.spec || "", category: p0.category || "",
                  unit: p0.unit || "", remark: p0.remark || "",
                  /* 物料属性（P1-1）：拷一份可编辑副本；键名照后端模板。
                     用 {...} 深拷，避免改副本污染 st.p.attributes。 */
                  attributes: Object.assign({}, p0.attributes || {}) };
      st.saving = false; st.msg = ""; st.saveErr = "";
      st.loading = false;
    },

    async pdVersionPages(url) {
      const rows = [];
      while (url) { const data = await API.get(url); rows.push(...pickList(data).items); url = data.next || ''; }
      return rows;
    },

    /* 打开版本方案抽屉。先记下触发元素、再异步加载 ——
       焦点归还要在关闭时用，而 await 之后 event.target 可能已不在 DOM。 */
    async openPlanDrawer(event) {
      if (this.planDrawer.open) return;
      try { this._planDrawerReturnFocus = document.activeElement || (event && event.target) || null; }
      catch (e) { this._planDrawerReturnFocus = null; }
      this.planDrawer.open = true;
      await this.pdOpenVersions();
    },

    closePlanDrawer() {
      if (!this.planDrawer.open) return;
      const v = this.prodDetail && this.prodDetail.versions;
      /* 保存中不许关：关闭后 saving 结束会写回一份看不见的状态，
         用户还以为没保存上，重复点保存 → 两次请求（幂等键也救不了，因为换了弹窗）。 */
      if (v && v.saving) return;
      this.planDrawer.open = false;
      const trigger = this._planDrawerReturnFocus;
      this._planDrawerReturnFocus = null;
      if (trigger && trigger.isConnected && typeof trigger.focus === "function") trigger.focus();
    },

    async pdOpenVersions() {
      const st = this.prodDetail, v = st.versions, product = st.id;
      if (!v || v.loading) return;
      v.open = true; v.loading = true; v.error = '';
      const seq = ++v.seq;
      try {
        const [revisions, boms] = await Promise.all([
          this.pdVersionPages(B + '/mdm/product-revisions/?product=' + encodeURIComponent(product)),
          this.pdVersionPages(B + '/mdm/bom-headers/?product=' + encodeURIComponent(product))]);
        if (!st.open || st.versions !== v || v.seq !== seq) return;
        v.revisions = revisions; v.boms = boms;
        const selected = revisions.find(r => String(r.id) === String(v.selected)) || revisions[0];
        v.selected = selected ? String(selected.id) : '';
        v.plans = v.selected ? await this.pdVersionPages(B + '/mdm/production-plans/?revision=' + encodeURIComponent(v.selected)) : [];
      } catch (e) {
        if (st.open && st.versions === v && v.seq === seq) v.error = this.failMsg(e) || '版本信息读取失败';
      } finally { if (st.versions === v && v.seq === seq) v.loading = false; }
    },

    async pdSelectRevision(id, afterSave) {
      const st = this.prodDetail, v = st.versions;
      if (!v || (v.saving && !afterSave)) return;
      v.selected = String(id || ''); v.plans = []; v.error = ''; v.loading = true;
      const seq = ++v.seq;
      try {
        const rows = v.selected ? await this.pdVersionPages(B + '/mdm/production-plans/?revision=' + encodeURIComponent(v.selected)) : [];
        if (st.open && st.versions === v && v.seq === seq) v.plans = rows;
      } catch (e) { if (st.open && st.versions === v && v.seq === seq) v.error = this.failMsg(e) || '生产方案读取失败'; }
      finally { if (st.versions === v && v.seq === seq) v.loading = false; }
    },

    async pdCreateRevision() {
      const st = this.prodDetail, v = st.versions;
      if (!v || v.saving || !v.version.trim()) return;
      v.saving = true; v.error = '';
      try {
        const row = await API.post(B + '/mdm/product-revisions/', {product: st.id, version: v.version.trim(), specification: v.specification.trim()});
        if (!st.open || st.versions !== v) return;
        v.version = ''; v.specification = ''; v.selected = String(row.id); await this.pdOpenVersions();
      } catch (e) { if (st.versions === v) v.error = this.failMsg(e) || '产品版本保存失败'; }
      finally { if (st.versions === v) v.saving = false; }
    },

    async pdCreatePlan() {
      const st = this.prodDetail, v = st.versions;
      if (!v || v.saving || !v.selected || !v.planCode.trim() || !v.planName.trim() || !v.bom || !v.route) return;
      v.saving = true; v.error = '';
      try {
        const payload = {revision: Number(v.selected), code: v.planCode.trim(), name: v.planName.trim(), bom: Number(v.bom), route: Number(v.route)};
        /* 工厂可选：留空不发（后端 null=不限工厂），避免把 "" 当 id 提交。 */
        if (v.plant) payload.plant = Number(v.plant);
        await API.post(B + '/mdm/production-plans/', payload);
        if (!st.open || st.versions !== v) return;
        v.planCode = ''; v.planName = ''; v.bom = ''; v.route = ''; v.plant = ''; await this.pdSelectRevision(v.selected, true);
      } catch (e) { if (st.versions === v) v.error = this.failMsg(e) || '生产方案保存失败'; }
      finally { if (st.versions === v) v.saving = false; }
    },

    async pdConfirmPlan(plan) {
      const st = this.prodDetail, v = st.versions;
      if (!v || v.saving || !plan || plan.state !== 'draft') return;
      const yes = await this.askConfirm({title: '确认生产方案', text: '确认后方案和引用版本不能直接修改；创建工单时可选择该方案。', okText: '确认方案'});
      if (!yes || !st.open || st.versions !== v || v.saving) return;
      v.saving = true; v.error = '';
      try {
        await API.post(B + '/mdm/production-plans/' + plan.id + '/confirm/', {});
        if (st.open && st.versions === v) await this.pdSelectRevision(v.selected, true);
      } catch (e) { if (st.versions === v) v.error = this.failMsg(e) || '确认方案失败'; }
      finally { if (st.versions === v) v.saving = false; }
    },

    async loadProductRoutes(id) {
      let url = B + "/mdm/routes/?product=" + encodeURIComponent(id);
      const routes = [];
      while (url) {
        const result = await API.get(url);
        routes.push(...pickList(result).items);
        url = result.next || "";
      }
      return routes;
    },

    selectProductRoute(id) {
      const st = this.prodDetail;
      const route = (st.routes || []).find(r => String(r.id) === String(id)) || null;
      st.routeId = route ? route.id : null;
      st.routeCode = route ? (route.code || "") : "";
      st.stepsRaw = route && Array.isArray(route.steps) ? route.steps.slice() : [];
      st.steps = st.stepsRaw.map((x, i) => ({ id: x.id, seq: x.seq, name: x.name || "",
        workshop: x.workshop || "", workshop_display: x.workshop_display || "",
        operation: x.operation || null, operation_name: x.operation_name || "",
        qc_required: !!x.qc_required, _dirty: false, _idx: i }));
      st.stepCount = route && route.step_count != null ? route.step_count : st.steps.length;
    },

    /* 只读的块不放"灰按钮"，给一个真能走的链接：工艺路线有自己的编辑页
       （那里有 layout 结构校验，详情页内联会绕过它）。 */
    async gotoRoutePage() {
      const route = { id: this.prodDetail.routeId, code: this.prodDetail.routeCode,
                      product_name: (this.prodDetail.p || {}).name || "" };
      if (!await this.closeProductDetail()) return;
      if (!this.go) { location.hash = "#routes"; return; }
      await this.go("routes");
      if (route.id && this.view === "routes") await this.openCanvas(route);
    },

    get canCreateProductRoute() {
      return (this.me.menus || []).some(m => m.id === "routes" && !m.readonly);
    },

    async createProductRoute() {
      if (!this.canCreateProductRoute || !this.prodDetail.p || this.prodDetail.routeId) return;
      const product = {id: this.prodDetail.id, code: this.prodDetail.p.code || "", name: this.prodDetail.p.name || ""};
      if (product.id == null || !await this.closeProductDetail()) return;
      await this.go("routes");
      if (this.view !== "routes" || !this.canCreate) return;
      await this.openForm(null);
      if (this.view !== "routes" || !this.dlg.open || this.dlg.mode !== "form" || this.dlg.row) return;
      this.dlg.fields = this.dlg.fields.map(f => {
        if (f.key !== "product") return f;
        const options = (f.options || []).slice();
        if (!options.some(o => String(o.value) === String(product.id))) {
          options.push({value: String(product.id), label: [product.code, product.name].filter(Boolean).join(" · ")});
        }
        return Object.assign({}, f, {options});
      });
      this.dlg.values.product = String(product.id);
      this.dlg.initialValues = JSON.stringify(this.dlg.values);
    },

    /* 数"树里这个产品能看到的 bom 行"：与点开浮层后数到的行数一致。
       为什么不用 `/boms/?product=` 的 count：那只数本产品自己的行，
       半成品的下级不在里面，会让摘要比明细少一大截。 */
    countBomNodesOf(nodes, productId) {
      let n = 0, found = false;
      (function scan(ns) {
        (ns || []).forEach(function (node) {
          if (node.kind === "product" && String(node.product_id) === String(productId)) {
            found = true;
            (function walk(nn) {
              (nn || []).forEach(function (x) {
                if (x.kind === "bom") n += 1;
                walk(x.children);
              });
            })(node.children);
          }
          if (!found) scan(node.children);
        });
      })(nodes || []);
      return found ? n : 0;
    },

    /* ---------- 二级页：块内编辑（块级保存，不做字段级自动保存） ---------- */
    pdSelectOptions(field) {
      const key = field === "unit" ? "units" : "categories";
      const opts = (this.choices[key] || []).slice();
      const p = this.prodDetail.p || {};
      const value = p[field];
      if (value && !opts.some(o => String(o.value) === String(value))) {
        const label = p[field + "_display"];
        opts.unshift({value, label: label && label !== value ? label + "（现有值）" : "现有值（待核对）"});
      }
      return opts;
    },
    pdMap() {
      const st = this.prodDetail;
      const errs = {};
      if (!String(st.form.name || "").trim()) errs.name = "产品名称不能为空";
      st.saveErr = Object.keys(errs).length ? "请先修正：" + Object.keys(errs).map((k) => errs[k]).join("；") : "";
      return { errs: errs, ok: !Object.keys(errs).length };
    },

    /* ① 保存基本信息。**只发白名单字段**：
       code 是 CREATE_ONLY（后端静默忽略），over_delivery_rate 在 NEVER_WRITABLE ——
       这两个如果也发出去，就是"看起来改成功、刷新回去"的假保存。 */
    async pdSaveBasic() {
      const st = this.prodDetail;
      if (st.saving || !st.p) return;
      if (!this.pdMap().ok) { this.toastMsg(st.saveErr, "err"); return; }
      const id = st.id, seq = st._loadSeq, code = st.p.code || "";
      const token = (st._saveSeq || 0) + 1;
      st._saveSeq = token;
      const current = () => st.open && st.id === id && st._loadSeq === seq && st._saveSeq === token;
      const submitted = Object.assign({}, st.form);
      st.saving = true; st.msg = ""; st.saveErr = "";
      try {
        /* ⚠ 这些字段后端 **不接受 null**（serializer allow_null=False），
           空值必须发空字符串。发 null 会 400「该字段不能为 null」——
           实测踩过：spec/remark 为空时整次保存失败。 */
        const body = {
          name: String(st.form.name || "").trim(),
          spec: String(st.form.spec || "").trim(),
          remark: String(st.form.remark || "").trim(),
        };
        for (const field of ["category", "unit"]) {
          const value = String(st.form[field] || "").trim();
          if (value !== String((st.p || {})[field] || "").trim()) body[field] = value;
        }
        /* 物料属性（P1-1）：只有该分类有模板时才提交，且只发非空值，
           避免把空字符串写进 JSON（空 = 没填，不等于填了 ""）。 */
        if (st.p && Array.isArray(st.p.attribute_template) && st.p.attribute_template.length) {
          const attrs = {};
          for (const t of st.p.attribute_template) {
            const v = st.form.attributes ? st.form.attributes[t.key] : "";
            if (v !== "" && v !== null && v !== undefined) attrs[t.key] = v;
          }
          body.attributes = attrs;
        }
        const saved = await API.patch(B + "/mdm/products/" + id + "/", body);
        if (current()) {
          st.p = Object.assign({}, st.p, body, saved || {});
          st.msg = ["name", "spec", "category", "unit", "remark"].some(k => st.form[k] !== submitted[k])
            ? "已保存提交时的内容；当前修改尚未保存" : "基本信息已保存";
        } else this.toastMsg((code ? code + "：" : "") + "基本信息已保存", "ok");
      } catch (e) {
        const message = this.failMsg(e) || "保存失败";
        if (current()) st.saveErr = message;
        this.toastMsg((code ? code + "：" : "") + message, "err");
      } finally { if (current()) st.saving = false; }
    },

    async pdReloadSteps() {
      const st = this.prodDetail;
      if (!st.routeId) return;
      const d = await API.get(B + "/mdm/routes/" + st.routeId + "/steps/");
      st.stepsRaw = pickList(d).items || [];
      st.steps = (st.stepsRaw || []).map(function (x, i) {
        return { id: x.id, seq: x.seq, name: x.name || "", workshop: x.workshop || "", workshop_display: x.workshop_display || "",
                 operation: x.operation || null, operation_name: x.operation_name || "",
                 qc_required: !!x.qc_required, _dirty: false, _idx: i };
      });
      st.stepCount = st.steps.length;
    },

    /* ---------- 工序只读：编辑入口**唯一**在「工艺路线」菜单 ----------
       2026-10-27 收口。这里原来有 pdAddStep / pdDelStep / pdMoveStep /
       pdStepEdit / pdSaveSteps 五件套，和「工艺路线 → 工序与流程图」并行存在。

       为什么删掉而不是"两边都留着"：
         · 那边有 DAG 环形校验、整表重排、流程图三件事；这边只能改名字。
           两个入口必然有一天口径不同 —— 这边存得进、那边报环，而**都不报错**。
         · 工序属于**工艺路线**，不属于某一个物料。在物料详情里改工序，
           会让人以为"这是这个物料的私有配置"。
       要改就点上方的「打开工艺路线页 ↗」—— 它本来就在标题栏里。
       读取仍走 `pdReloadSteps()`（保留），表格只读渲染 `prodDetail.steps`。 */
    /* ---------- 二级页路由：`#products?id=<pk>` ---------- */
    goProduct(id) {
      if (id == null) return;
      this.openProductDetail(id);
    },

    async closeProductDetail() {
      const st = this.prodDetail;
      if (st.saving || (st.versions && st.versions.saving)) { this.toastMsg("正在保存，请稍候", "warn"); return false; }
      if (this.cfm && this.cfm.open) return false;
      const v = st.versions;
      if (v && ['version', 'specification', 'planCode', 'planName', 'bom', 'route', 'plant'].some(key => String(v[key] || '').trim()) &&
          !await this.askConfirm({title: '放弃未保存的版本草稿？', text: '关闭后当前输入会丢失。', okText: '放弃修改'})) return false;
      const changed = st.p && ["name", "spec", "category", "unit", "remark"].some(
        key => String(st.form[key] || "") !== String(st.p[key] || ""));
      if (changed && !await this.askConfirm({
        title: "放弃未保存的修改？", text: "物料基本信息尚未保存，关闭后修改会丢失。", okText: "放弃修改"
      })) return false;
      /* 关掉就回到一级页（列表），并让 URL 跟上 —— 否则刷新会又打开二级页 */
      try {
        history.replaceState(null, "", "#products");
        this._lastHashId = "products";
      } catch (e) { /* 忽略 */ }
      this.prodDetail.open = false;
      /* 抽屉是档案的二级浮层：档案关了它还留着，就成了"没有来源的孤儿抽屉"，
         里面的版本属于哪个物料也说不清。这里直接清状态（草稿已在上游确认放弃）。 */
      this.planDrawer.open = false;
      this._planDrawerReturnFocus = null;
      this.prodDetail._loadSeq = (this.prodDetail._loadSeq || 0) + 1;
      this.prodDetail.p = null;
      this.prodDetail.steps = [];
      return true;
    },

    toggleProdBlock(which) {
      if (which === "b2") this.prodDetail.b2Open = !this.prodDetail.b2Open;
      if (which === "b3") this.prodDetail.b3Open = !this.prodDetail.b3Open;
    },

    /* 一句话工艺指纹：**能拼几个要素就拼几个**，缺的不留空壳。
       判据（业务）：不看下面任何内容，也能判断它和另一个产品的区别。 */
    get prodFingerprint() {
      const st = this.prodDetail, p = st.p || {};
      const parts = [];
      if (p.name) parts.push(p.name);
      if (p.spec) parts.push(p.spec);
      const names = (st.steps || []).map((x) => x.name).filter(Boolean);
      if (names.length) {
        parts.push(names.slice(0, 3).join("+") +
                   (names.length > 3 ? " 等 " + names.length + " 道" : ""));
      }
      if (p.category_display || p.category) parts.push(p.category_display || p.category);
      return parts.join(" · ");
    },

    /* 档案完整度：只说**缺什么**（体检），不重复块标题的状态词。
       措辞与 B3 折叠条分开：顶部说"缺什么"，块标题说"这一块是什么"。 */
    get prodCompleteness() {
      const st = this.prodDetail, p = st.p || {};
      if (!p.code) return { text: "", missing: 0 };
      const miss = [], unknown = [], pending = [];
      if (p.product_type !== "raw" && p.product_type !== "packaging") {
        if (st.routeErr) unknown.push("工艺路线");
        else if (!st.routeId) miss.push("工艺路线");
        else if (!st.stepCount) miss.push("路线工序");
        if (st.bomErr) unknown.push("BOM");
        else if (st.bomCount === 0) pending.push("BOM 明细");
      }
      if (!p.spec) miss.push("规格");
      const parts = [];
      if (miss.length) parts.push("档案缺 " + miss.length + " 项：" + miss.join("、"));
      if (unknown.length) parts.push("读取失败，待核对：" + unknown.join("、"));
      if (pending.length) parts.push("树中未显示，待核对：" + pending.join("、"));
      return { missing: miss.length, unknown: unknown.length + pending.length,
        text: parts.length ? parts.join("；") : "档案完整" };

    },

    /* 「算得出」的行业属性：**值 + 括号依据**（业务要求依据 inline，不能只放 tooltip ——
       tooltip 在截图/大屏/导出/读屏四种场合全丢）。
       ⚠ "否" 和 "不知道" 必须分开：路线没维护 → "—（路线未维护）"，**不是"否"**。 */
    get prodAttrs() {
      const st = this.prodDetail;
      if (st.p && ["raw", "packaging"].includes(st.p.product_type)) return [];
      const names = (st.steps || []).map((x) => String(x.name || ""));
      const has = (kw) => names.some((n) => n.indexOf(kw) >= 0);
      const known = !st.routeErr && names.length > 0;
      const mk = (label, kw, kwLabel) => {
        if (!known) return { label: label, value: "—", basis: st.routeErr ? "路线读取失败" : (st.routeId ? "路线未登记工序" : "路线未维护") };
        return has(kw)
          ? { label: label, value: "是", basis: "路线含" + kwLabel + "工序" }
          : { label: label, value: "否", basis: "路线无" + kwLabel + "工序" };
      };
      return [
        mk("是否需要印刷", "印", "印刷"),
        mk("是否需要淋膜", "淋膜", "淋膜"),
        mk("是否需要复合", "复合", "复合"),
      ];
    },

    get prodStepHint() {
      const st = this.prodDetail;
      if (st.routeErr || st.stepCount !== 1) return "";
      return "该路线已登记 1 道工序，请结合实际生产流程核对。";
    },

    get prodStepsShown() {
      const st = this.prodDetail;
      /* >6 道折起（与 B3 同一交互语言：条上是计数，点开是全貌）。
         "12 道"和"前 6 道"在界面上看起来一样，所以不做"显示前 N"。 */
      return st.b2Open ? (st.steps || []).slice(0, 6) : [];
    },

    /* 产品 → BOM 结构树（全屏浮层）。
       以前这里是平铺的 openSheet：只能看到"用哪些料"，看不到"料又是怎么做出来的"。
       用户明确要求"要看到 BOM 树"，所以入口不变、内容换成树。
       仍然只读；编辑 BOM 仍走产品档案的接口。 */
    async openBom(row) {
      return this.openBomTree(row && (row.id != null ? row.id : row.product_id));
    },

    /* ---------- BOM 结构树 ----------
       拆成两个方法（2026-10-27）：
         · `loadBomTree(pid)` —— 只管**把数据取回来并选中产品**，不碰浮层的开关；
         · `openBomTree(pid)` —— 浮层入口 = 开浮层 + 上面那件事。
       拆分的原因：BOM 维护页的左栏用的就是这棵树的数据与状态，
       如果加载函数里写死 `open = true`，页面一进就将浮层也点亮
       （浮层 DOM 是全局渲染的），屏幕上会同时出现两个一模一样的分栏。 */
    async openBomTree(pid) {
      this.bomTree.open = true;
      await this.loadBomTree(pid);
    },

    /* keepSelection=true：调用方自己恢复展开/选中（改完一行后的局部刷新）。
       默认 false = 按 pid 重新选产品，顺带把树恢复成"只展开第一层"。 */
    async loadBomTree(pid, keepSelection) {
      const st = this.bomTree;
      st.loading = true; st.err = "";
      st.flat = []; st.detail = []; st.detailTitle = "";
      try {
        /* 一次全量（契约 §4：今天 62 节点/16 KB，换懒加载的触发条件是 >3000 行或 >600 KB）。
           ⚠ 不要给这里加 ?product= —— 实测该参数被后端忽略（四个取值返回同一个 16 KB 响应），
           加上了只会让人以为在省流量。切子树在前端做，是纯本地操作。 */
        const d = await API.get(B + "/mdm/boms/tree/" + (this.view === "boms" ? "?include_semi=1" : ""));
        const group = (d.nodes || [])[0] || null;
        const products = ((group && group.children) || []);
        st.products = products.map(function (p) {
          let n = 0;
          (function walk(ns) {
            (ns || []).forEach(function (x) { n += 1; walk(x.children); });
          })(p.children);
          return { id: p.product_id, label: p.label, rows: n, node: p };
        });
        st.warnings = d.warnings || [];
        /* axis.truncated 是唯一权威；depth_limit / node_limit 只当"为什么被截断"的原因，
           不参与判断（契约 §3.3）。 */
        /* ⚠「数据说全是估算」和「数据没说」必须能区分开：
           前者正常（等甲方给实测值），后者是后端还没接（要催）。
           两者在界面上都表现为"每行标行业"，所以必须显式探一次键存不存在。 */
        st.illusKnown = this.bomHasIllus(d.nodes);
        /* 后端下发的 data_notes 是**权威口径**，有就显示在最上面；
           本页自己的那句只解释"净用量 vs 领料量"的分工，两者不重复、也不互相覆盖。 */
        st.dataNotes = Array.isArray(d.data_notes) ? d.data_notes.slice() : [];
        st.truncated = !!(d.axis && d.axis.truncated);
        st.counts = d.counts || null;
        st.asOf = d.as_of || "";
        /* 「不在本期范围」是**设计决策**，不是缺数据：从 warnings 里取那批产品码，
           空态据此换一句话。不这么做会出现"点开吨袋看到空树 → 提示未配 BOM →
           去催一个我们决定不做的东西"（业务验收标准第 4 条）。 */
        st.outOfScope = [];
        (st.warnings || []).forEach(function (w) {
          if (w.code === "product_out_of_scope" && w.products) {
            st.outOfScope = st.outOfScope.concat(w.products);
          }
        });
        st.loading = false;
        let want = null;
        if (pid != null) {
          want = st.products.find(function (p) { return String(p.id) === String(pid); }) || null;
        }
        if (!want) {
          want = st.products.find(function (p) { return p.rows > 0; }) || st.products[0] || null;
        }
        /* keepSelection=true：调用方（改完一行的局部刷新）自己恢复展开态与选中节点 ——
           这里**不许**再 pick 一次：pick 会把 collapsed 清空并顺带重新拉行明细，
           结果是"改完一行，树自己收起、右栏闪一下"。 */
        if (!keepSelection) await this.pickBomProduct(want ? want.id : null);
      } catch (e) {
        st.loading = false;
        st.err = this.failMsg(e) || "BOM 结构树加载失败";
      }
    },

    closeBomTree() {
      this.bomTree.open = false;
      this.bomTree.products = [];
      this.bomTree.flat = [];
      this.bomTree.detail = [];
      this.bomTree.warnings = [];
      this.bomTree.err = "";
    },

    /* ---------- BOM 维护页（左树 + 右行）的加载（2026-10-27）----------
       一个页面两块数据，口径分开说：
         · 左树 = **结构**，一次全量（/mdm/boms/tree/），产品不算多，不懒加载；
         · 右栏 = **某一张单**，按"产品 → 该产品的版本 → 默认那张"两步取。
       为什么不把两块合成一个接口：结构树是主数据视角（谁在哪层），
       BOM 单是单据视角（这一版的用量/损耗/审核状态）。合成一个接口的话，
       只要有一边改口径，另一个页面就得跟着改 —— 而它们的读法根本不同。 */
    async loadBomPage() {
      const st = this.bomTree;
      st.err = "";
      try {
        if (!st.products.length) {
          /* 首次进页（或上次加载失败）：拉全量树。
             末尾的 pickBomProduct 会顺手把右栏的版本与行也拉出来。 */
          await this.loadBomTree(st.selId);
          return;
        }
        /* 树已缓存：只重拉右栏。为什么每次都重拉行 ——
           单头的状态（审没审、是不是默认）和行数可能被别的入口改过，
           页面上显示"未审核"而库里已审核，人就会去做一次无用功。
           树的展开态与选中节点**不动**（那是用户的当前位置）。 */
        if (st.selId == null && st.products.length) {
          const want = st.products.find(function (p) { return p.rows > 0; }) || st.products[0];
          this.pickBomProduct(want ? want.id : null);
          return;
        }
        await this.bomLoadVersions(st.selId);
      } catch (e) {
        st.err = this.failMsg(e) || "BOM 维护页加载失败";
      }
    },


    /* 调度单详情（只读浮层） */
    async openMdsView(row) {
      const cols = [
        { prop: "dispatch_no", label: "调度单号" },
        { prop: "request_no", label: "申请单号" },
        { prop: "biz_type_display", label: "业务类型" },
        { prop: "warehouse_name", label: "仓库" },
        { prop: "material_code", label: "物料编码" },
        { prop: "qty", label: "数量", align: "r" },
        { prop: "executed_qty", label: "已执行", align: "r" },
        { prop: "status_display", label: "状态", type: "badge" },
        { prop: "source_no", label: "来源单号" },
        { prop: "fail_reason", label: "失败原因" },
      ];
      await this.openSheet({
        title: "调度单 " + (row.dispatch_no || row.id),
        sub: "调度单由业务动作自动拆单生成，一单只对一个仓。",
        cols: cols,
        empty: "该调度单没有明细",
        /* retrieve 单条：openSheet 会自动把它当成一行数据显示 */
        url: B + "/mds/dispatches/" + row.id + "/",
      });
    },

    /* 页面加载后补两件事（只对"可展开"的列表页，其它页直接返回）：
       1) 仍在展开状态的行，数据跟着列表一起刷新（状态/完工数可能变了）；
       2) 仅当列表接口**没带** dispatch_count 时，才回退去逐行补计数。
       正常路径下 dispatch_count 由后端 annotate 一次查询带出，这里零额外请求。 */
    afterListLoad() {
      if (!this.hasSubRows) return;
      this.syncWoSub();
      if ((this.rows || []).some((r) => typeof r.dispatch_count !== "number")) {
        this.prefetchDispatchCounts();
      }
    },
    /* 丢掉已经不在当前页的行（翻页/筛选后），其余展开行静默重拉 */
    syncWoSub() {
      const alive = {};
      (this.rows || []).forEach((r) => { alive[String(r.id)] = r; });
      Object.keys(this.woSub).forEach((k) => {
        if (!alive[k]) delete this.woSub[k];
      });
      Object.keys(this.dispatchCounts).forEach((k) => {
        if (!alive[k]) delete this.dispatchCounts[k];
      });
      Object.keys(alive).forEach((k) => {
        const st = this.woSub[k];
        if (st && st.open) this.loadWoSub(alive[k]);
      });
    },
    /* 【降级路径，不常用】列表接口没带 dispatch_count 时，逐单问子资源接口补数量。
       背景：这条路径曾经是主路径 —— 工单列表接口不返回派工数，而「未派工（置灰）」
       必须在点开**之前**就能显示，所以一页 20 行要发 20 个 GET（实测 2.3s）。
       现在后端在 WorkOrderSerializer 里 annotate 了 dispatch_count，主路径一次
       请求就够；这里保留为老接口/桩数据的兜底，仍然：
         · 只补缺字段的行（有 dispatch_count 的行一个请求都不发）；
         · 并发限 4，避免打满浏览器连接池；
         · 失败静默（注脚不显示，点开时再试一次）；
         · 用 _cntSeq 作废：切页/筛选时旧批次的结果一律丢弃，不会串页。 */
    async prefetchDispatchCounts() {
      const rows = (this.rows || []).slice();
      if (!rows.length) return;
      const token = ++this._cntSeq;
      const queue = rows
        .filter((r) => typeof r.dispatch_count !== "number")
        .filter((r) => !this.isWoExpanded(r))
        .map((r) => r.id);
      if (!queue.length) return;
      const take = async () => {
        while (queue.length) {
          const id = queue.shift();
          try {
            const d = await API.get(B + "/mes/work-orders/" + id + "/dispatches/");
            /* 切页/筛选已经开了新批次：把队列清空，别让 3 个并发 worker
               继续为一张已经不显示的列表发请求。 */
            if (token !== this._cntSeq) { queue.length = 0; return; }
            this.dispatchCounts[String(id)] = pickList(d).total;
          } catch (e) {
            /* 计数失败不打扰用户：按钮显示「展开派工」，点开还有一次机会 */
          }
        }
      };
      await Promise.all([take(), take(), take(), take()]);
    },

    /* ---------- 行操作 ---------- */
    async rowAct(key, row, guard) {
      if (key === "crmCustomer") {
        try {
          const version = document.querySelector('script[src*="/js/app.js"]')?.src.split('?')[1] || '';
          const module = await import('/static/js/crm.js?' + version);
          await module.openCustomer(row.id);
        } catch (error) { this.toastMsg(error.message, 'err'); }
        return;
      }
      if (key === "twinModel") { this.twinOpenWorkbench(row); return; }
      const c = this.cfg;
      if (!c) return;
      /* 写操作入口的第二道闸：UI 已按 canWrite 隐藏按钮，但 rowAct 是
         可被模板直接调用的（x-on:click），不能只依赖"按钮不显示"。
         这里是权限校验的**唯一出口**，任何新增的写操作都会自动被覆盖。 */
      if (WRITE_ACTIONS.indexOf(key) >= 0 && !this.canWrite) {
        this.toastMsg("当前角色为只读，无法执行写操作", "err");
        return;
      }
      if (["edit", "del"].includes(key) && !this.dictActionAllowed(key)) {
        this.toastMsg("没有执行此操作的权限", "err");
        return;
      }
      const ep = c.endpoint;
      try {
        if (key === "routeCopyVersion") {
          const copied = await API.post(ep + row.id + "/copy-version/", {});
          await this.loadList();
          this.setNotice("已复制并启用新版本 " + copied.version + "（" + copied.code + "），可搜索编码后编辑。" +
            (copied.layout_reset ? "原流程图布局无法复用，已为新版本重新生成。" : ""), copied.layout_reset ? "warn" : "ok");
          return;
        }
        if (key === "purchaseDemand") {
          sessionStorage.setItem("purchaseSalesOrder",String(row.id));await this.go("purchase_demands");return;
        }
        if (key === "audit" || key === "revoke" || key === "setdefault") {
          /* BOM 单的三个管理动作（2026-10-27，用户拍板"审核要人工点击"）。
             三者都只改**单头状态**，不改行数据 —— 但都影响"工单按哪套 BOM 扣料"：
               · audit     未审核 → 已审核（从此可被工单选用）
               · revoke    已审核 → 未审核（为了能改行；改完要再审）
               · setdefault 把另一套设为默认（影响之后所有新工单）
             所以后两个要二次确认，audit 不用（它只放宽、不改变现有口径）。 */
          const path = key === "setdefault" ? "set-default" : key;
          const doIt = async () => {
            await API.post(ep + row.id + "/" + path + "/", {});
            const tip = {
              audit: "已审核 " + row.code,
              revoke: "已反审核 " + row.code + "，现在可以改行了",
              setdefault: row.product_code + " 的默认 BOM 已切到 " + row.version,
            }[key];
            this.toastMsg(tip, "ok");
            await this.loadView();
          };
          if (key === "audit") { await doIt(); return; }
          this.askConfirm({
            title: (key === "revoke" ? "反审核 · " : "设为默认 · ") + row.code,
            text: key === "revoke"
              ? ("反审核后这套 BOM 变成「未审核」，工单将不再拿它扣料。"
                 + "改完行记得再审核一次。")
              : ("之后新建的工单会按 " + row.version + " 扣料。"
                 + "已经在制/已完工的工单不受影响（它们的 BOM 版本已冻结）。"),
            okText: key === "revoke" ? "确认反审核" : "确认设为默认",
            run: doIt,
          });
          return;
        }
        if (key === "generate_issue") {
          const result = await API.post(B + "/mds/issues/generate/", {dispatch_no: row.dispatch_no});
          this.toastMsg(result.message || "投料单已生成", "ok");
          await this.loadView();
          return;
        }
        if (key === "rebuild_issue") {
          this.askConfirm({
            title: "重新生成 · " + row.issue_no,
            text: "按工单使用的 BOM 和当前工序重新生成明细。仅未领料且没有相关库存业务的投料单可操作。",
            okText: "确认重新生成",
            run: async () => {
              try {
                await API.post(ep + row.id + "/rebuild/", {});
                this.toastMsg("投料明细已重新生成", "ok");
                await this.loadView();
              } catch (error) {
                this.toastMsg(error.message || "重新生成失败，请稍后重试", "err");
              }
            },
          });
          return;
        }
        if (key === "issue") {
          /* 按投料单领料 → 真扣库存。
             要二次确认：它改的是库存账，而且现场会连点。
             返回体里的 short 是"没领到的行"——不阻断整单，但必须让人看见，
             否则他以为料都领到了，实际只领了一半。 */
          this.askConfirm({
            title: "领料 · " + row.issue_no,
            text: ("将按「应投 − 已领」逐行扣库存（派工单 " + row.dispatch_no
                   + "）。库存不足时按实际可领数量扣减，并提示缺口；其他行继续处理。"),
            okText: "确认领料",
            run: async () => {
              const d = await API.post(ep + row.id + "/issue/", {});
              const n = ((d && d.issued_rows) || []).length;
              const short = (d && d.short) || [];
              const message = row.issue_no + "：" + (short.length
                ? ("已领 " + n + " 行；未领到：" + short.join("、") + "。请核对未领原因后再次领料。")
                : ("已领 " + n + " 行"));
              if (this.view === "issues") {
                this.setNotice(message, short.length ? "warn" : "ok");
                await this.loadView();
              } else {
                this.toastMsg(message, short.length ? "warn" : "ok");
              }
            },
          });
          return;
        }
        if (["start", "pause", "resume", "finish"].indexOf(key) >= 0) {
          /* 只有 finish 走二次确认：DONE 是终态，后端没有回退接口，
             误触一次就是永久错数据。开工/开始/暂停/恢复都能回退，
             一律不确认 —— 到处弹确认会让人条件反射点掉，反而更危险。 */
          if (key === "finish") {
            this.askConfirm({
              title: "完工 · " + (row.wo_no || row.dispatch_no || row.id),
              text: finishConfirmText(row),
              okText: "确认完工",
              run: () => this.postStateChange(key, row),
            });
            return;
          }
          await this.postStateChange(key, row);
        } else if (key === "claim") {
          /* 开工不需要弹窗：操作人就是当前登录人，直接提交后刷新 */
          const result = await API.post(ep + row.id + "/claim/",
                         { operator_name: this.me.display_name || this.me.username || "" },
                         { idem: idemKey("claim-" + row.id) });
          if (result && result.issue_warning) this.setNotice(result.issue_warning, "warn");
          else this.toastMsg("开工成功，已开始执行", "ok");
          this.patchRowFromResult(row, result);
        } else if (key === "dispatch") {
          await this.openDispatch(row);
        } else if (key === "report") {
          await this.openReport(row);
        } else if (key === "in" || key === "out") {
          await this.openMove(key, row);
        } else if (key === "receive") {
          await this.openReceive(row);
        } else if (key === "retryBackflush") {
          this.askConfirm({
            title: "补扣物料 · " + row.dispatch_no,
            text: "将核对库存流水并扣除尚未扣减的物料。",
            okText: "确认补扣",
            run: async () => {
              try {
                const result = await API.post(ep + row.id + "/retry-backflush/", {});
                this.setNotice(result.detail, result.complete ? "ok" : "warn");
                await this.loadList();
              } catch (e) { this.setNotice(this.failMsg(e) || "补扣失败，请核对后重试。", "warn"); }
            },
          });
        } else if (key === "retryOutput") {
          this.askConfirm({
            title: "补做产出 · " + row.dispatch_no,
            text: "将重新处理本工序产出；如尚未扣料，系统会按配置处理物料。请先核对报工与库存。",
            okText: "确认补做",
            run: async () => {
              try {
                const result = await API.post(ep + row.id + "/retry-output/", {});
                const warning = !result.output.ok || (result.backflush.attempted && !result.backflush.ok);
                this.setNotice(result.detail, warning ? "warn" : "ok");
                await this.loadList();
              } catch (e) { this.setNotice(this.failMsg(e) || "补做失败，请检查后重试。", "warn"); }
            },
          });
        } else if (this.view === "move_tasks"
                   && (key === "release" || key === "dispatch" || key === "start"
                       || key === "arrive" || key === "confirm" || key === "cancel")) {
          /* 搬运任务六个动作同构：POST /mds/move-tasks/{id}/{action}/。
             状态机在后端校验（非法流转返回 400 带原因），前端只按 status
             决定显示哪个按钮 —— 不在前端复述一遍状态机，否则两处判据迟早不一致。 */
          const path = ep + row.id + "/" + key + "/";
          if (key === "cancel") {
            if (!confirm("确定取消任务 " + row.task_no + "？")) return;
          }
          try {
            await API.post(path, {});
            this.setNotice("已" + ({release: "释放", dispatch: "派单", start: "开始",
              arrive: "登记送达", confirm: "确认收货", cancel: "取消"}[key]) +
              "：" + row.task_no, "ok");
            await this.loadList();
          } catch (e) {
            this.setNotice(this.failMsg(e) || "操作失败（状态可能已变化，请刷新）", "warn");
          }
        } else if (key === "convert") {
          await this.openConvert(row);
        } else if (key === "ship") {
          await this.openShip(row, guard);
        } else if (key === "edit") {
          this.openForm(row,guard);
        } else if (key === "items") {
          /* 主从跳转：字典类型 -> 字典项。把父字典塞进 filters，
             子页的新增就自动锁定这本字典（见 PAGES["dict-items"].formDefaults）。
             _dtName 只是一条给人看的标签缓存 —— 子页标题只能显示"字典项"，
             不写清楚"这是哪本字典"，用户改完才发现改错了字典。 */
          this._dtName = (row.name || "") + "（" + (row.code || "") + "）";
          await this.go("dict-items", { dict_type: String(row.id) });
        } else if (key === "submit") {
          /* 提交调度单。pending 是正常动作，直接发；
             已提交/执行中的单重提 = 再向仓库系统发一次请求（可能重复执行），
             所以要多一步确认 —— 这不是"顺手点一下"的动作。 */
          if (row.status === "pending") {
            await this.postSubmit(row);
          } else {
            this.askConfirm({
              title: "重新提交 · " + (row.dispatch_no || row.id),
              text: "该单当前状态是「" + (row.status_display || row.status) +
                    "」，重新提交会再向仓库系统发一次请求，可能重复执行。" +
                    "确认要重提吗？",
              okText: "确认重提",
              run: () => this.postSubmit(row),
            });
          }
        } else if (key === "del") {
          /* 删除不可逆，必须二次确认。后端还会拦"删自己 / 最后一个超管 /
             内置字典"，但那些要等点了才知道；明显不能删的按钮已在
             actDisabled 里置灰。 */
          /* 模型资产页的确认文案必须**点名类型与名称**（缺陷 5，2026-10-29）。
             改前这句话是四类资产共用的："将删除此模型及其全部版本、组件配置和转换记录"
             —— 而用户点的那一行可能是画布、模板或组件库模型，三者后果完全不同
             （模板被删不影响已有画布副本；组件库模型被删会从左侧组件库里消失）。
             确认框是**最后一处能纠正误解的地方**，这里说错就等于没确认。 */
          const delKind = this.view === "twin_assets" ? twinAssetKindOf(row) : null;
          this.askConfirm({
            title: "删除 · " + this.rowNoText(row),
            text: delKind
              ? "即将删除" + delKind.label + "「" + (row.name || row.code || "") + "」。" +
                delKind.tip + "。正在被大屏、孪生节点或其他模型引用时，会提示先解除关联。"
              : "删除后不可恢复。若该记录已被其他数据引用" +
                  "（例如内置字典、正在被使用的字典项、已报工的工单），" +
                  "后端会拒绝并说明原因。",
            okText: "确认删除",
            run: () => (typeof guard === "function" && !guard()) ? undefined : this.deleteRow(row),
          });
        } else if (key === "ob-confirm") { await this.obConfirm(row); }
        else if (key === "ob-pick") { await this.obPick(row); }
        else if (key === "tr-confirm") { await this.trConfirm(row); }
        else if (key === "tr-execute") { await this.trExecute(row); }
        else if (key === "assign" && this.view === "wms") {
          await this.openAssignDlg(row, false);
        } else if (key === "reassign" && this.view === "wms") {
          await this.openReassignDlg(row);
        } else if (key === "confirm" && this.view === "inbound") {
          await this.inboundConfirm(row);
        } else if (key === "receive" && this.view === "inbound") {
          this.openReceiveDlg(row);
        } else if (key === "detail") {
          await this.openProductDetail(row.id);
        } else if (key === "trace") {
          /* 关联单据（2026-10-27）：原来挂在「产品编码」单元格上，
             现在编码点开的是**物料档案**，关联单据挪到这里。
             只读操作，不进 WRITE_ACTIONS —— 只读角色也必须能看
             "这个物料牵动了哪些单"。
             soft=false：物料在本接口里一定存在（这一行就是从列表点过来的），
             打不开是真错误，要给红字而不是静默降级。 */
          await this.openTrace("product", row.code, false);
        } else if (key === "bom") {
          /* 产品 → BOM 明细（只读浮层）。product 是外键过滤参数，
             后端 BomViewSet.get_queryset 认它。 */
          await this.openBom(row);
        } else if (key === "stock") {
          /* 出入库流水 → 库存查询（按物料编码预置筛选）。
             这是**真实请求**：/wms/inventories/ 的 get_queryset 认
             material_code，预置进 filters 后 loadList 会把它塞进 query string。
             为什么要跳页而不是弹浮层：查库存之后用户通常还要看出入库/库位，
             停在库存查询页比看一个不能再往下点的浮层有用。
             ⚠ 提示条必须在 go() **之后**设：go() 里有 clearNotice()，
             先设会被立刻清掉（写完立刻被自己抹掉，表现为"提示不出现"）。 */
          await this.go("inventory", { material_code: row.material_code || "" });
          this.setNotice("已按物料「" + (row.material_code || "") +
                         "」筛选库存；点表格上方的「清空条件」可看全部", "ok");
        } else if (key === "mdsView") {
          await this.openMdsView(row);
        } else if (key === "machWo") {
          /* 机台 -> 生产工单（按 machine 预置筛选）。
             预置值直接进 this.filters，loadList 会把它拼进 query string，
             所以这是后端真过滤（`?machine=<id>`），不是前端假筛。
             页面上没有「机台」这个筛选控件，用户看不到筛选条件，
             所以必须给一条常驻提示说明"现在只看这台机"，并告诉他怎么退出。 */
          await this.go("workorders", { machine: String(row.id) });
          this.setNotice("已按机台「" + (row.name || row.code || "") +
                         "」筛选工单；点表格上方的「清空条件」可看全部", "ok");
        } else if (key === "turnover") {
          await this.openTurnover(this.view === "dispatches" ? row.work_order : row.id, this.view === "dispatches" ? row.id : null);
        } else if (key === "qr") {
          /* 只读：工单二维码（扫码看订单/产品/进度/派工与入库概况）。 */
          this.openQrDialog("wo", row.id, row.wo_no || "");
        } else if (key === "expand") {
          /* 只读操作：展开/收起这张工单的派工单。不写库，所以不在
             WRITE_ACTIONS 里，也不该被"只读角色"闸拦住。 */
          await this.toggleWoExpand(row);
        } else if (key === "equip_detail") {
          /* 仓储设备详情（2026-10-21）：只读浮层。
             为什么不做成编辑表单：规格参数来自采购清单，现场不该改；
             要改状态走设备状态接口（那里有急停复位的约束）。 */
          this.openEquipDetail(row);
        } else if (key === "canvas") {
          /* 双视图浮层：默认工序列表，可切流程图。只读角色也可进入（只读查看） */
          await this.openCanvas(row);
        } else if (key === "stepEdit") {
          /* 行操作用的是 dlg.mode="form"，这里直接转调工序表单 */
          this.openStepForm(row);
        } else if (key === "stepMoveUp") {
          await this.moveStep(row, -1);
        } else if (key === "stepMoveDown") {
          await this.moveStep(row, 1);
        } else if (key === "stepDel") {
          await this.delStep(row);
        }
      } catch (e) {
        this.listError = this.failMsg(e) || "操作失败";
      }
    },

    /* 删除一条记录（系统管理页共用）。
       为什么单独一个方法：它是在 askConfirm 的确认回调里跑的，不在 rowAct 的
       try/catch 里 —— 不自己兜住就会变成未捕获的 Promise 拒绝，用户只看到
       "按钮点了没反应"。失败原因（内置字典 / 最后一个超管 / 被引用）必须
       原文显示在错误条上，不能一闪而过。 */
    async deleteRow(row) {
      if (this.cfg && this.cfg.dictTypeCode) return this.delDictItem(row);
      const c = this.cfg;
      if (!c || !row) return;
      const originView = this.view;
      try {
        await API.del(c.endpoint + row.id + "/",
                      { idem: idemKey("del-" + row.id) });
        if (originView === "twin_assets" && this.view === originView) {
          if (String(this.twinWorkbenchAsset) === String(row.id)) this.twinWorkbenchAsset = "";
          this.twinWorkbenchOpen = true;
          this.twinAssetListOpen = true;
          document.dispatchEvent(new CustomEvent("twinassetdeleted", {detail:{assetId:row.id,source:'asset-list'}}));
          if (this.rows.length === 1 && this.page > 1) this.page--;
          await this.loadList();
          this.toastMsg("已删除", "ok");
          return;
        }
        this.toastMsg("已删除", "ok");
        /* 走 loadView 而不是 loadList（2026-10-27）：删除也可能来自
           **非列表页**（BOM 维护页右栏删的是一张 BOM 单，那页没有通用列表）。
           loadList 在这类页面里不会做任何有用的事（cfg 有 endpoint 但没有行），
           而 loadView 会按 view 分发到该页自己的加载器 —— 对列表页行为完全一致。 */
        await this.loadView();
      } catch (e) {
        this.listError = this.failMsg(e) || "删除失败";
      }
    },

    /* 提交一条调度单（POST /mds/dispatches/{id}/submit/，空 body）。
       两件容易漏的事：
         1) 它可能在**200**里带回失败：service 层刻意不把 WMS 错误抛给上层
            （一条单失败不该让同批其他单回滚），而是把单据置成 FAILED 并在
            fail_reason 里写原因。所以必须看返回的 status，不能看见 200 就报成功；
         2) 已结束的单后端返回 400「已结束，不能重复提交」，原文要显示出来。 */
    async postSubmit(row) {
      const c = this.cfg;
      if (!c || !row) return;
      try {
        const res = await API.post(c.endpoint + row.id + "/submit/", {},
                                   { idem: idemKey("mds-submit-" + row.id) });
        const st = (res && res.status) || "";
        const no = (res && res.dispatch_no) || row.dispatch_no || row.id;
        if (res && res.fail_reason) {
          this.setNotice("调度单 " + no + "：" + res.fail_reason, "warn");
        } else if (st === "failed") {
          this.setNotice("调度单 " + no + " 提交失败：仓库系统未给出原因",
                         "warn");
        } else {
          this.setNotice("调度单 " + no + " 已提交，状态：" +
                         ((res && res.status_display) || st) +
                         "（执行 " + fmtNum(res && res.executed_qty) + " / " +
                         fmtNum(res && res.qty) + "）", "ok");
        }
        await this.loadList();
      } catch (e) {
        this.listError = this.failMsg(e) || "提交失败";
      }
    },

    /* 工单 / 派工单状态机的写请求（start / pause / resume / finish 共用）。
       单独抽出来是因为 finish 现在要经过二次确认：确认回调在 rowAct 的
       try/catch 之外执行，必须自己兜住错误，否则会变成未捕获的 Promise 拒绝。
       幂等键按 "wo-<动作>-<id>" 生成：同一动作重复点也只算一次（后端 409）。 */
    /* 业务拒绝 vs 加载失败 —— 按 **HTTP 状态码**分，不按文案猜。
       400 参数/业务规则不成立、409 幂等/冲突、422 DRF 校验：重试都没用，
       正确处置是"改输入"或"补配置"（如先给派工单选机台）。
       5xx / 网络错误（没有 state 属性）/ 0：是"这次没拿到"，重试有意义。
       两者用不同的呈现：业务拒绝 -> toast（和删除被拒一致）；
       加载失败 -> 保留 banner + 重试按钮。 */
    isBusinessReject(e) {
      const st = e && e.status;
      return st === 400 || st === 409 || st === 422;
    },

    /* 状态动作成功后，把后端返回的实体就地覆盖到当前行 —— **不整表重拉**。
       为什么不再 loadList（2026-11-21）：用户实测点「暂停/恢复」整个列表会重绘一次
       （滚动位置、展开的派工子行、当前页筛选的焦点全丢），视觉上就是"全页面刷新"。
       后端 _transition / WorkOrderViewSet 的状态动作都返回**完整序列化实体**
       （mes/views.py:694 get_serializer(obj).data），字段已够，无需再发一次 GET。
       只覆盖 result 里出现的键：列表页的 annotate 字段（progress_pct/report_count
       等）后端详情接口不一定带，整行替换会把它们冲成 undefined。 */
    patchRowFromResult(row, result) {
      if (!row || !result || typeof result !== "object") return;
      Object.keys(result).forEach((k) => { row[k] = result[k]; });
    },

    async postStateChange(key, row) {
      try {
        const result = await API.post(this.cfg.endpoint + row.id + "/" + key + "/", { reason: "" },
                       { idem: idemKey("wo-" + key + "-" + row.id) });
        if (result && result.finish_processing && !result.finish_processing.ok)
          this.setNotice("派工单已完工，但后续处理未完成：" + result.finish_processing.detail, "warn");
        else this.toastMsg("操作成功", "ok");
        this.patchRowFromResult(row, result);
      } catch (e) {
        const msg = this.failMsg(e) || "操作失败";
        /* 业务拒绝（400/409/422）走 toast，**不写 listError**：
           那条横幅带「重试」按钮，而"还没指定机台"这类原因重试一百次结果一样。
           见 isBusinessReject 的注释。 */
        if (this.isBusinessReject(e)) {
          this.listError = "";
          this.toastMsg(msg, "err");
          return;
        }
        this.listError = msg;
      }
    },

    /* ---------- 二次确认（终态动作专用，见 cfm 的注释） ----------
       **两种用法都要支持**，因为历史上先后出现过两种写法，混用是必然的：

         a) 回调式（7 处）：`this.askConfirm({ ..., run: () => this.xxx() })`
            —— 确认后由 confirmOk() 调 run，调用方不关心返回值。
         b) 布尔式（2 处，两个「应用排产」）：`const ok = await this.askConfirm(...);
            if (!ok) return;`

       ⚠ 2026-10-26 事故：这个函数原来**不返回任何东西**（`undefined`），
       于是 (b) 的 `if (!ok) return;` 永远成立 —— 用户点「应用」、再点
       「确认应用」，**一个 /apply/ 请求都不发**，弹窗不关、标题不变、
       也没有任何报错，看起来像"点了没反应"。
       排查靠的是浏览器 network 日志：只有 POST /run/，没有 POST /apply/。
       这类"点了没反应且不报错"的缺陷，静态断言和单测都抓不到 ——
       所以这里既修返回值，也留 smoke 守卫（见第 39 节）。

       返回 Promise<boolean>：确认 true / 取消（含 Esc、点遮罩、点 X）false。
       同时保留 run 回调 —— 两种写法都能用，才不会有人为了"顺手"再改一遍。 */
    askConfirm(opts) {
      const o = opts || {};
      /* 上一次确认框还挂着就再问一次：先把旧的 resolve 成 false，
         否则那个 await 永远不落地（挂着不报错，是内存与逻辑双重泄漏）。 */
      if (this.cfm && this.cfm.resolve) {
        const prev = this.cfm.resolve;
        this.cfm.resolve = null;
        prev(false);
      }
      return new Promise((resolve) => {
        this.cfm = {
          open: true,
          title: o.title || "确认操作",
          text: o.text || "",
          okText: o.okText || "确认",
          run: typeof o.run === "function" ? o.run : null,
          /* 不放进入参、只挂在状态上：模板不认识它，也不用认识 */
          resolve: resolve,
        };
      });
    },
    /* 取消：把回调一并清掉 —— 留着闭包会让"取消后误点确认"仍能提交。
       同时撤掉就地编辑的叠加层：单元格确认框点「取消」必须让单元格
       回到旧值，而且**一个请求都不发**（这是用户明确要求的验收点）。
       cellEdit 关着的时候这一行是空操作，所以对完工/删除确认没有副作用。 */
    closeConfirm() {
      this.cellCancel();
      const r = this.cfm && this.cfm.resolve;
      this.cfm = { open: false, title: "", text: "", okText: "确认", run: null,
                   resolve: null };
      /* 取消 = false（不是 undefined）：调用方拿到的必须是明确的"没确认" */
      if (r) r(false);
    },
    async confirmOk() {
      const c = this.cfm || {};
      const fn = c.run;
      const r = c.resolve;
      /* 先把 resolve 摘下来再关窗：closeConfirm 会 resolve(false)，
         摘晚了 promise 已经被 settle 成"取消"，点了确认等于没点。
         ——这正是上面事故的镜像，两条路都要盯着。 */
      c.resolve = null;
      /* 先关弹窗再执行：用户连点两下也只会提交一次 */
      this.closeConfirm();
      if (r) r(true);
      if (fn) await fn();
    },

    /* ---------- 统一模态表单 ---------- */
    /* 表单初值。三件事必须在这里做掉，否则各页面会各写一套：
         1) from：**读的键与写的键不同名**时（用户的车间：读 workshops，
            写 workshop_codes），初值要从 from 指定的属性取，
            否则编辑时那一栏永远是空的；
         2) multi：数组初值要转成逗号串才能落进普通文本框；
         3) 布尔值落到 select 上会"选不中"：x-model 比的是字符串，
            is_active=true 与 option value="true" 永远不相等，下拉会显示
            "请选择…"，用户以为没启用，一保存又什么都没改。 */
    _blank(fields, preset) {
      const v = {};
      fields.forEach((f) => {
        const src = (f.from && preset) ? preset[f.from] : null;
        let val = (preset && preset[f.key] !== undefined) ? preset[f.key] : "";
        if (f.from && (val === "" || val === undefined || val === null)) {
          val = (src === undefined || src === null) ? "" : src;
        }
        /* fromChoices：读的是"名字数组"，写的却是"id 数组"。
           用户的 role_ids 是 write_only（响应里只有角色名 roles），
           不把名字映射回 id，编辑时那一栏就是空的 —— 而空栏一旦被用户
           "追加"一个角色，PUT 的 role_ids 就是**全量覆盖**，原来那个角色
           被静默删掉。这是最典型的一类静默丢数据，必须在这里堵住。 */
        if (f.fromChoices && Array.isArray(val)) {
          const opts = this.choices[f.fromChoices] || [];
          val = val.map((n) => {
            const o = opts.find((x) => x.label === n
                                     || String(x.value) === String(n));
            return o ? o.value : n;
          });
        }
        /* 布尔字段的初始值必须是 false，不是 ""（2026-11-12）。
           差一个空串的后果：未勾选时提交 `""` 而不是 `false`，后端
           BooleanField 收到空串会当 null 存，界面上看着是"关"、库里是"未知"。
           而 saveForm 的空值判断是 `v !== ""` —— 空串会被**整个跳过不提交**，
           于是"取消勾选"这个动作在编辑态永远不生效。 */
        if (f && BOOL_TYPES.indexOf(f.type) >= 0
            && (val === "" || val === undefined || val === null)) {
          val = false;
        }
        if (f.multi && Array.isArray(val)) val = val.join(",");
        if (typeof val === "boolean" && f.type === "select") {
          val = val ? "true" : "false";
        }
        v[f.key] = val;
      });
      return v;
    },
    openDlg(mode, title, fields, preset, row, kind) {
      /* 2026-11-11 B3：记下是谁打开了弹窗，关掉时把焦点还回去。
         键盘用户按 Enter 打开、Esc 关闭后，焦点如果落在 body 上，
         要重新 Tab 一整圈才能回到原来那一行 —— 这是「Tab 能走通」之外的
         另一半闭环。离线冒烟桩里没有 activeElement，所以整段用 try/catch
         + typeof 保护，绝不因为缺浏览器 API 而抛错。 */
      try { this.dlgReturnFocus = document.activeElement || null; }
      catch (e) { this.dlgReturnFocus = null; }
      // 幂等键在「打开弹窗」时生成一次：同一弹窗内的重复提交（网络重试、
      // 手抖连点）复用同一个 key，后端可拦截成 409，避免产量/库存翻倍。
      const idem = idemKey(mode + "-" + ((row && row.id) || "new"));
      this.dlg = {
        open: true, mode: mode, title: title,
        fields: fields, spans: formSpans(fields), values: this._blank(fields, preset),
        errors: {}, topErr: "", hint: "", row: row || null, kind: kind || "",
        /* 顶部只读进度（计划/完成/百分比）。默认 null = 该页不显示 ——
           必须在这里重置，否则会带着上一个弹窗的进度串台。 */
        progress: null,
        idem: idem,
      };
      if (mode === "dictitem" || mode === "step" || (mode === "form" && ["products", "routes"].includes(this.view))) {
        this.dlg.initialValues = JSON.stringify(this.dlg.values);
      }
      /* 下单单位联动：打开销售订单弹窗就按当前产品的可用单位初始化下拉。
         必须在 dlg 赋值后 —— 方法读 dlg.values.product；编辑态产品是 createOnly，
         这里只是重算选项、不会改值（见 syncEntryUnitOptions 注释）。 */
      this.syncEntryUnitOptions();
      if (this.standardFormDrawer) {
        const openedIdem = this.dlg.idem;
        this.$nextTick(() => {
          const focusClose = () => {
            if (!this.dlg.open || this.dlg.idem !== openedIdem) return;
            const close = document.getElementById("form-dialog-close");
            if (close && typeof close.focus === "function") close.focus();
          };
          if (typeof window.requestAnimationFrame === "function") window.requestAnimationFrame(focusClose);
          else focusClose();
        });
      }
    },
    get standardFormDrawer() {
      return !!(this.dlg && this.dlg.mode);
    },
    trapStandardFormFocus(event) {
      if (!this.standardFormDrawer) return;
      this.trapDrawerFocus(event);
    },
    trapDrawerFocus(event) {
      const box = event.currentTarget;
      const nodes = Array.from(box.querySelectorAll('button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'))
        .filter(el => el.getClientRects().length > 0);
      if (!nodes.length) { event.preventDefault(); return; }
      const active = document.activeElement;
      if (event.shiftKey && (active === nodes[0] || active === box || !box.contains(active))) {
        event.preventDefault(); nodes[nodes.length - 1].focus();
      } else if (!event.shiftKey && (active === nodes[nodes.length - 1] || active === box || !box.contains(active))) {
        event.preventDefault(); nodes[0].focus();
      }
    },
    closeDlg(force) {
      if (!this.dlg.open || (this.saving && force !== true)) return;
      if (force !== true && this.cfm && this.cfm.open) return;
      if (force !== true && this.dlg.initialValues != null &&
          this.dlg.initialValues !== JSON.stringify(this.dlg.values)) {
        const openedIdem = this.dlg.idem;
        this.askConfirm({title: "放弃未保存的修改？", text: "关闭后当前修改会丢失。", okText: "放弃修改"})
          .then(confirmed => {
            if (confirmed && this.dlg.open && this.dlg.idem === openedIdem) this.closeDlg(true);
          });
        return;
      }
      this.dlg.open = false; this.dlg.topErr = "";
      /* AI 建议是"弹窗级临时态"，跟着弹窗关掉一起清。
         不清会串台：上一次的建议留在下一次录入里，让人以为是这次查的。
         用 typeof 保护：旧测试桩里可能没加载 app-ai.js 域。 */
      if (typeof this.resetAiQc === "function") this.resetAiQc();
      /* 焦点归还：只在当初真的记下了触发元素、且它还有 focus() 时才调。
         取完立刻清空，避免下次关闭把焦点还给上一个早已卸载的 DOM 节点。 */
      const el = this.dlgReturnFocus;
      this.dlgReturnFocus = null;
      if (el && typeof el.focus === "function") {
        try { el.focus(); } catch (e) { /* 节点已卸载，忽略 */ }
      }
    },

    /* 字段的 class 串：has-err（字段级报错）+ 跨列样式（wide / full / rowstart）。
       拼接规则在 static/js/form_layout.js 的 fieldClassOf() 里（纯函数、可单测），
       这里只负责把响应式数据（this.dlg）递进去 —— 组件方法必须碰 this，
       而"怎么拼"属于排版规则，跟着 formSpans 放在一起才不会两处走偏。 */
    fieldCls(f, i) {
      return fieldClassOf(this.dlg.errors, this.dlg.spans, f, i);
    },

    /* 布尔字段判定（2026-11-12）。放在组件方法里而不是让模板写
       `f.type==='checkbox'`：模板里出现类型名，就等于把"哪些类型是布尔"
       这件事写了两遍（另一份在 form_layout.js 的 BOOL_TYPES），
       以后加第二种布尔控件时必漏一处 —— 漏了不报错，只是初始值成了 ""。 */
    isBoolField(f) {
      return !!f && BOOL_TYPES.indexOf(f.type) >= 0;
    },
    /* 有专属控件的类型：下拉 / 多行 / 布尔。
       单行 <input> 用 !isRichField(f) 兜底，于是 email / password / tel
       这些**没登记在 FIELD_TYPES 里**的老类型仍然能渲染 —— 它们一直靠
       `<input :type>` 工作，不该因为这次登记而失效。 */
    isRichField(f) {
      if (!f) return false;
      return f.type === "select" || f.type === "textarea" || this.isBoolField(f);
    },

    /* 新增 / 编辑主记录 */
    /* async：派工单编辑要**先拉全量机台**再注入下拉选项（见 prepareDispatchEdit）。
       弹窗仍然第一时间打开（同步部分先跑完），只是选项稍后补上 ——
       所以模板里的 @click="openForm(...)" 不需要 await。 */
    /* 角色权限抽屉（2026-11-12）。动态 import 同 crmCustomer：
       551 条权限的渲染逻辑只在打开时才需要，塞进 app.js 会让首屏多下载一份用不到的代码。 */
    async openRolePerms(row) {
      try {
        const version = document.querySelector('script[src*="/js/app.js"]')?.src.split('?')[1] || '';
        const module = await import('/static/js/role_perms.js?' + version);
        await module.openRoleDrawer(row, {
          onSaved: (saved) => {
            /* 保存后刷新列表：人数/权限数/来源标记都可能变。
               不刷新整页 —— 后台常把这一页开着，刷新会丢掉搜索条件与位置。 */
            this.loadList();
            const name = (saved && saved.name) || (row && row.name) || '';
            this.toastMsg(row ? ('已保存「' + name + '」的权限') : ('已创建角色「' + name + '」'), 'ok');
          },
        });
      } catch (error) {
        this.toastMsg(error.message, 'err');
      }
    },

    async openForm(row, guard) {
      if (typeof guard === "function" && !guard()) return;
      if (["dicts", "dict-items", "categories", "units"].includes(this.view) && !this.dictActionAllowed(row ? "edit" : "create")) {
        this.toastMsg("没有执行此操作的权限", "err");
        return;
      }
      /* 字典页（产品分类 / 计量单位）：读写不是同一个端点 ——
         读 /mdm/enums?kind=xxx，写 /common/dict-items/。
         交给专用弹窗，否则通用的 saveForm 会把 PATCH 打到 enums 读接口上。 */
      if (this.cfg && this.cfg.dictTypeCode) { await this.openDictItem(row); return; }
      /* 角色权限：表单不在居中弹窗里（551 条权限 + 54 个菜单），见 cfg.customForm 的注释。
         row 为空 = 新增；有 row = 编辑。两者同一张抽屉，避免"新增和编辑长得不一样"。 */
      if (this.cfg && this.cfg.customForm === "roles") {
        await this.openRolePerms(row || null);
        return;
      }
      /* 入库/出库/移库：建单改走多行弹窗（可增删行）。编辑仍走标准弹窗。 */
      if (!row && ["inbound", "outbound", "transfer"].indexOf(this.view) >= 0) {
        this.openMultiDlg(this.view);
        return;
      }
      const c = this.cfg;
      /* editForm：只允许改、不允许建的页面（派工单）。
         编辑走 editForm，新建（row 为空）直接返回 —— 连提示都不需要，
         因为模板的「新增」按钮只按 cfg.form 渲染，本来就点不到这里。 */
      const fs = (row && c && c.editForm) ? c.editForm : (c && c.form);
      if (!c || !fs) return;
      /* noCreate：后端不允许新建的记录（如角色 —— name 是只读字段，
         POST 建出来会是一张空名字的组）。模板的「新增」按钮是按 cfg.form
         显示的，改不了模板，那就让点击给出**一句人话**，
         而不是打开一张"填完必然失败"的表单。 */
      if (!row && c.noCreate) {
        this.toastMsg(c.noCreate, "info");
        return;
      }
      const formFields = (!row && this.view === "workorders")
        ? [{key: "_order_search", label: "查找销售订单", type: "text", action: true,
            ph: "输入订单号或产品名称"}, ...fs] : fs;
      this.openDlg("form", (row ? "编辑" : "新增") + " " + this.pageTitle,
                   formFields, row || {}, row || null, "");
      if (typeof guard === "function") this.dlg.bridgeGuard = guard;
      /* 详情/编辑弹窗顶部补一条**只读**进度（计划 / 完成 / 百分比）。
         为什么不放进字段列表：它是概览，不是可填项；放进 feilds 还会被
         validate()/payload 当成可提交字段（那种"看起来能改"最贵）。
         三类单据的字段名不同，所以由 PAGES[key].progress 声明，不硬编码。 */
      this.dlg.progress = this.dialogProgress(row, c);
      /* 质检进度（A8）：工单行上带 qc_progress（后端算好的"要求 vs 实际"），
         直接透传到弹窗顶部展示"本单要求 / 已完成 / 缺口"。
         为什么不用 inspection_requirement：那个只有"要求"，没有"已做多少"，
         而现场要看的恰恰是**缺口**（差几次 / 差几件）。
         为什么不在前端算：应检次数依赖 plan_qty×sample_ratio、巡检依赖时间窗，
         两边各算一遍迟早对不上（本项目已因"两处各算一遍"出过多次不一致）。
         非工单页没有这个字段 → null，模板 x-show 自动隐藏。 */
      this.dlg.inspection = (row && row.qc_progress) || null;
      if (this.view === "workorders") {
        if (!row) await this.loadWorkOrderSalesOrders();
        else {
          this.dlg.values.production_plan = row.production_plan ? String(row.production_plan) : "";
          this.dlg.values.route = row.route ? String(row.route) : "";
          this.dlg.fields = this.dlg.fields.map((f) => {
          if (f.key === "sales_order") return Object.assign({}, f, {options: [{value: String(row.sales_order), label: row.order_no || "销售订单"}]});
          if (f.key === "production_plan") return Object.assign({}, f, {
            options: row.production_plan ? [{value: String(row.production_plan), label: row.production_plan_display || "已固定方案"}] : [],
            hint: row.production_plan ? "工单创建时已固定" : "该工单未指定生产方案",
          });
          if (f.key === "route" && row.route) return Object.assign({}, f, {options: [{
            value: String(row.route), label: (row.execution_route && row.execution_route.name) || row.route_code || "已固定路线",
          }]});
          return f;
          });
        }
      }
      /* 派工单编辑：机台下拉按**该单所属车间**注入（选项来自 /machines/all/ 全量，
         不是分页的 machines 接口 —— 那个只给 20 条，制袋 80 台会缺大半）。
         ⚠ 放在 progress 之后：这样"不 await openForm 的调用方"也能先拿到
         同步部分（弹窗内容、进度行），只有下拉选项是稍后补上的。 */
      if (row && this.view === "dispatches") await this.prepareDispatchEdit(row);
    },

    /* 派工单编辑弹窗：机台下拉按该单车间注入，并说明"清空后不能开工"。
       允许清空（null 是合法中间态：自动派工出来就是空的），
       但必须告诉用户后果 —— 否则他清空后点开工会被后端拒，却不知道为什么。 */
    async prepareDispatchEdit(row) {
      const dialog = this.dlg;
      await this.loadAllMachines();
      if (this.dlg !== dialog || !dialog.open) return;
      const opts = this.machinesOfWorkshop(row && row.workshop);
      this.dlg.fields = this.dlg.fields.map((f) => (f.key === "machine"
        ? Object.assign({}, f, { options: opts })
        : f));
      this.dlg.values.machine = row && row.machine != null ? String(row.machine) : "";
      this.setDispatchMachineHint();
    },
    /* 机台为空时的后果提示（清空 / 本来就没派机台 都走这里） */
    setDispatchMachineHint() {
      if (!this.dlg || this.view !== "dispatches") return;
      const mid = this.dlg.values ? this.dlg.values.machine : "";
      this.dlg.hint = mid
        ? ""
        : "这张派工单还没有机台 —— 没有机台不能开工（后端会拒绝）。" +
          "选一台本车间的机台后再保存。";
    },
    /* 机台归属校验：本地先拦一次，口径与后端一致（机台 X 属于 Y 车间） */
    dispatchMachineErr() {
      const d = this.dlg;
      if (!d || d.mode !== "form" || this.view !== "dispatches" || !d.row) return "";
      const mid = d.values ? String(d.values.machine || "") : "";
      if (!mid) return "";                     /* 允许清空，后果由 hint 说明 */
      const m = (this._machinesAll || []).find((x) => String(x.id) === mid);
      if (!m) return "";                       /* 列表没拉到时不误报 */
      const w = d.row.workshop;
      if (w && String(m.workshop) !== String(w)) {
        return "机台 " + (m.code || m.id) + " 属于 " + (m.workshop_display || m.workshop) +
               " 车间，不能派给 " + (d.row.workshop_display || w) + " 车间的单";
      }
      return "";
    },

    /* ================= 字典项（产品分类 / 计量单位）增删改 =================
       字段名照真接口：dict_type（FK id）/ code / label / value / sort_no /
       is_active / remark。**不写死 dict_type 的 id**（换库就变）——
       每次按 cfg.dictTypeCode 去 /common/dict-types/ 里找。 */
    _dictTypeIds: null,
    async dictTypeId(typeCode) {
      const code = typeCode || (this.cfg && this.cfg.dictTypeCode) || "";
      if (!this._dictTypeIds) {
        try {
          const d = await API.get(B + "/common/dict-types/");
          const map = {};
          (pickList(d).items || []).forEach((t) => {
            if (t && t.code) map[String(t.code)] = t.id;
          });
          this._dictTypeIds = map;
        } catch (e) {
          throw new Error("分类或单位信息加载失败，请检查网络后重试。");
        }
      }
      const id = this._dictTypeIds[code];
      if (id == null) {
        throw new Error("找不到字典类型「" + code + "」（/common/dict-types/ 里没有它）");
      }
      return id;
    },

    async openDictItem(row) {
      const originView = this.view;
      let typeId = null;
      try { typeId = await this.dictTypeId(); }
      catch (e) { if (this.view === originView) this.toastMsg(this.failMsg(e), "err"); return; }
      if (this.view !== originView) return;
      const isNew = !row;
      this.openDlg("dictitem", (isNew ? "新增" : "编辑") + " " + this.pageTitle,
        DICT_ITEM_FIELDS,
        isNew ? { code: "", label: "", value: "", sort_no: "", is_active: "1", remark: "" }
              : { code: row.code || "", label: row.label || "",
                  value: row.value || "",
                  sort_no: row.sort_no == null ? "" : String(row.sort_no),
                  is_active: row.is_active === false ? "0" : "1",
                  remark: row.remark || "" },
        row || null, "");
      this.dlg.dictTypeId = typeId;
      /* 编辑态把"编码不可改"的原因说清楚（不是权限问题，是引用锚点） */
      this.dlg.hint = isNew
        ? "编码建好之后不能再改：产品 / BOM / 库存引用的都是编码。"
        : "编码不可修改：已有数据按它引用本项；改名请改「显示名」。";
    },

    async saveDictItem() {
      const v = this.dlg.values;
      const editing = !!this.dlg.row;
      const body = {
        dict_type: this.dlg.dictTypeId != null ? this.dlg.dictTypeId
          : await this.dictTypeId(),
        label: String(v.label || "").trim(),
        value: String(v.value || "").trim(),
        is_active: String(v.is_active) !== "0",
        remark: String(v.remark || "").trim(),
      };
      if (String(v.sort_no || "").trim() !== "") body.sort_no = Number(v.sort_no);
      /* code 只在新建时提交：编辑时即便有人绕过置灰改了输入框，也不发上去
         （后端对只读字段是静默忽略，但"发了却被忽略"更该在前端就挡住）。 */
      if (!editing) body.code = String(v.code || "").trim();
      const res = editing
        ? await API.patch(B + "/common/dict-items/" + this.dlg.row.id + "/", body,
                         { idem: this.dlg.idem })
        : await API.post(B + "/common/dict-items/", body, { idem: this.dlg.idem });
      return res;
    },

    /* 删除被拒要把后端原文**原样**显示：它写得很完整（点名哪个产品在用 + 建议改成停用），
       用"操作失败"覆盖等于把"下一步该做什么"扔掉。 */
    async delDictItem(row) {
      try {
        await API.del(B + "/common/dict-items/" + row.id + "/");
        this.toastMsg("已删除「" + (row.label || row.code) + "」", "ok");
        await this.loadList();
      } catch (e) {
        this.toastMsg(this.failMsg(e) || "删除失败", "err");
      }
    },

    /* 详情弹窗的顶部进度：plan/done/pct 三个数都从**记录本身**取，
       不做任何写入（提交 payload 里不会出现它们）。

       `progress_pct` 可能缺失（历史数据 / 只读接口没带）：这时按 done/plan 现算，
       而不是显示 0 —— 0% 会被读成"一件没做"，而事实可能是"没算过"。
       计划为 0 时百分比显示「—」：0 作分母没有意义，写 0% 同样是误导。
       返回值里的 `pct` 为 null 表示"算不出来"，由模板统一渲染成「—」。 */
    dialogProgress(row, cfg) {
      const spec = cfg && cfg.progress;
      if (!spec || !row) return null;
      const num = (x) => {
        const n = Number(x);
        return (x === null || x === undefined || String(x).trim() === "" || !isFinite(n))
          ? null : n;
      };
      const plan = num(row[spec.planProp]);
      const done = num(row[spec.doneProp]);
      let pct = num(row[spec.pctProp]);
      /* 缺失才现算：**有值就尊重后端**（百分比口径可能比 done/plan 更复杂，
         比如排除报废），只在没有的时候兜底。 */
      if (pct === null) {
        pct = (plan !== null && plan > 0 && done !== null) ? (done / plan) * 100 : null;
      }
      return {
        plan: plan, done: done,
        pct: pct === null ? null : Math.round(pct * 10) / 10,   /* 与列表一致：1 位小数 */
        zeroPlan: plan === 0,
        planLabel: spec.planLabel || "计划",
        doneLabel: spec.doneLabel || "完成",
      };
    },


    /* 模板里能用的数字格式化：fmtNum 是模块级函数，Alpine 表达式看不见它，
       所以包一层方法（顺便把 null/空串统一成「—」）。 */
    numFmt(x) {
      if (x === null || x === undefined || String(x).trim() === "") return "—";
      return fmtNum(x);
    },

    /* 进度文案：算不出来就是「—」，绝不写 0%（0% 会被读成"一件没做"）。 */
    progressText(p) {
      if (!p || p.pct === null || p.pct === undefined) return "—";
      return p.pct.toFixed(1) + "%";
    },
    /* 排产结果的「分钟偏移」→ 时刻字符串。
       基准 base_time 由后端在**求解那一刻**下发，绝不能前端自己 new Date()：
       求解本身要几十毫秒到几秒，两边各取一次 now 会让整套计划悄悄错开，
       而且错得很小、没人会发现 —— 这种偏差最难查。 */
    schedTime(baseTime, minutes) {
      if (!baseTime) return "—";
      const t0 = new Date(baseTime).getTime();
      if (!isFinite(t0)) return "—";
      const d = new Date(t0 + Number(minutes || 0) * 60000);
      const p = (x) => (x < 10 ? "0" + x : "" + x);
      return p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " +
             p(d.getHours()) + ":" + p(d.getMinutes());
    },

    /* 质检进度文案（A8）：把后端下发的 qc_progress 翻成一句人话。
       三种模式答的**不是同一个问题**，所以文案分支写：
         full     → 需检 N 件 / 已检 K 件 / 还差 M 件   （约束数量）
         sampling → 应抽 N 次 / 已抽 K 次 / 还差 M 次   （约束次数）
         patrol   → 每 N 分钟一次 / X 分钟前巡检过       （约束时间）
       前端只做"翻译"，**不重算** need/done/gap —— 后端已算好，
       两边各算一遍迟早对不上（本项目已因此类问题出过多次不一致）。 */
    inspectionQcText(q) {
      if (!q) return "";
      if (q.mode === "full") {
        const gap = Number(q.gap_qty);
        /* ⚠ 与 runScheduling 同一个坑：方法内部不能用裸 numFmt
           （它是组件方法），必须用模块级 fmtNum。
           这处在质检弹窗里，报错时整个「本单要求」那一行都渲染不出来。 */
        return "计划 " + fmtNum(q.need_qty) + " · 检验合格 " + fmtNum(q.done_qty)
          + (gap > 0 ? " · 距计划 " + fmtNum(q.gap_qty) + " 件" : " · 已满足");
      }
      if (q.mode === "sampling") {
        return "每 " + fmtNum(q.lot) + " 抽 1 次 · 应抽 "
          + (q.need_times || 0) + " 次 · 已抽 " + (q.done_times || 0) + " 次"
          + ((q.gap_times || 0) > 0
              ? " · 还差 " + q.gap_times + " 次" : " · 已满足");
      }
      if (q.mode !== "patrol") return "";
      /* patrol：没有巡检记录时 minutes_ago 是 null —— 必须说"还没有"，
         不能说"0 分钟前"（那会让现场以为刚检过）。 */
      if (q.minutes_ago === null || q.minutes_ago === undefined) {
        return "每 " + q.interval_min + " 分钟一次 · 本单还没有合格巡检";
      }
      const late = q.minutes_ago > q.interval_min;
      return "每 " + q.interval_min + " 分钟一次 · " + q.minutes_ago
        + " 分钟前巡检过" + (late ? "（已超时）" : "");
    },

    /* ===== 报工弹窗的质检预检（2026-10-30）=====
       用户实报：填完数量点报工，才被告知"应有 9 次质检，当前只有 7 次"。
       那次他**没法判断**要补几次 —— 因为待检清单说的是"缺口 0"（按已完工量算），
       而门禁算的是"报完这批之后的量"。让他在**填数量时**就看到结论，
       是这个问题唯一能让人不白跑的修法。

       判据一律来自后端 `GET /mes/work-orders/<id>/qc-gate/?qty=`，
       前端只显示 `message`，**绝不自己算** need/gap ——
       "两处各算一遍"正是这次事故的根因（清单与门禁各算了一份）。 */
    _qcTimer: null,
    /* 输入框变化（模板对所有 input 都挂了 onFieldInput，这里只认报工弹窗的 qty） */
    onFieldInput(f) {
      if (f && f.key === "_order_search" && this.dlg && this.dlg.mode === "form"
          && this.view === "workorders" && !this.dlg.row) {
        const dialog = this.dlg;
        dialog.orderSearchRequest = (dialog.orderSearchRequest || 0) + 1;
        clearTimeout(this._workOrderSearchTimer);
        this._workOrderSearchTimer = setTimeout(() => {
          if (this.dlg === dialog && this.view === "workorders") this.loadWorkOrderSalesOrders();
        }, 300);
        return;
      }
      if (!f || !["qty", "good_qty", "scrap_qty"].includes(f.key) || !this.dlg || this.dlg.mode !== "report") return;
      const qty = Number(this.dlg.values.qty || 0);
      clearTimeout(this._qcTimer);
      /* 400ms 去抖：输入 50 会先触发 "5" 再触发 "50"，
         不去抖就是两次请求，而且先回来的那次可能覆盖后回来的（乱序）。 */
      this._qcTimer = setTimeout(() => this.previewQcGate(qty), 400);
    },
    async previewQcGate(qty) {
      const row = this.dlg && this.dlg.row;
      if (!row || row.id == null) return;
      const wid = row.id;
      const q = Number(qty || 0);
      const value = this.dlg.values.good_qty;
      const good = value === "" || value == null ? q : Number(value);
      const dispatch = String(this.dlg.values.dispatch || "");
      const batch = String(this.dlg.values.quality_batch || "");
      const scrap = Number(this.dlg.values.scrap_qty || 0);
      if (!Number.isFinite(q) || !Number.isFinite(good) || !Number.isFinite(scrap) || good < 0 || good > q || scrap < 0 || scrap > q) return;
      try {
        const r = await API.get(B + "/mes/work-orders/" + wid
          + "/qc-gate/?qty=" + encodeURIComponent(q) + "&good_qty=" + encodeURIComponent(good)
          + "&scrap_qty=" + encodeURIComponent(scrap)
          + (dispatch ? "&dispatch=" + encodeURIComponent(dispatch) : "")
          + (batch ? "&quality_batch=" + encodeURIComponent(batch) : ""));
        /* 请求回来时弹窗可能已经关掉/换了一条单 —— 那样**不能**把旧结果
           填进去（会出现"改的是 A 单、提示是 B 单的缺口"这种看不见的错）。
           这与本项目"异步回来先核对上下文"的既有做法一致。 */
        if (!this.dlg || this.dlg.mode !== "report" || !this.dlg.row
            || String(this.dlg.row.id) !== String(wid)) return;
        const currentQty = Number(this.dlg.values.qty || 0);
        const currentValue = this.dlg.values.good_qty;
        const currentGood = currentValue === "" || currentValue == null ? currentQty : Number(currentValue);
        if (currentQty !== q || currentGood !== good || Number(this.dlg.values.scrap_qty || 0) !== scrap
            || String(this.dlg.values.dispatch || "") !== dispatch || String(this.dlg.values.quality_batch || "") !== batch) return;
        const gate = (r && r.qc_gate) || null;
        this.dlg.qcGate = gate;
        /* 质检要求块只给"真有义务"的单看：
           豁免单的 gate 里没有 lot / need_times（它压根不该算次数），
           如果照原样塞给 inspectionQcText()，会渲染成
           「每 — 抽 1 次 · 应抽 0 次 · 已满足」——那是一句**假话**
           （看起来"检够了"，实际是"不要求检"）。所以豁免时清空该块，
           改用下面那句豁免说明。 */
        this.dlg.inspection = (gate && !gate.exempt && gate.mode !== "intermediate" && gate.mode !== "none") ? gate : null;
        this.dlg.qcExemptNote = (gate && gate.exempt) ? (gate.note || "") : "";
      } catch (e) {
        /* 预检失败**不阻塞报工**：它只是提前告知，真正的门禁在提交时
           还会再判一次（同一方法）。所以这里不弹 toast（那会让用户以为
           报工坏了），但也不静默 —— 留一条 console.warn 供排障。 */
        console.warn("[报工预检] 取质检门禁失败，提交时后端仍会校验：", e);
      }
    },

    /* 报工 */
    async openReport(row) {
      /* 2026-10-19 报工入口**迁到派工单页**（用户要求）：工单页 / 报工记录页
         不再有「报工」按钮 —— 产量只有落到具体派工单（车间/机台）才有意义，
         从工单直接报工会让人以为"整批报一下就行"，而那些单的派工进度永远 0。
         但工单页作为入口也不能废：这里**兼容两种 row**：
           · 工单行（原路径）：有 remaining_qty / finished_qty
           · 派工单行（新路径）：有 dispatch_no + work_order（工单 id）
         统一转成"以工单为主体"的上下文，因为后端报工接口是
         POST /mes/work-orders/{wo_id}/report/，而 dispatch_id 是它的参数。 */
      const isDispatchRow = !!row.dispatch_no && row.work_order != null;
      const woId = isDispatchRow ? row.work_order : row.id;
      const woNo = row.wo_no || "";
      const preset = {
        qty: "", good_qty: "", scrap_qty: "", step_name: "", seq: "",
        /* 从派工单进来时预选**这一张**；从工单进来到下面按末道工序补 */
        dispatch: isDispatchRow ? String(row.id) : "",
        operator: this.me.display_name || this.me.username || "",
        remark: "",
      };
      const hint = isDispatchRow
        ? "派工单 " + row.dispatch_no +
          (row.workshop_display ? "（" + row.workshop_display + "）" : "") +
          "：计划 " + fmtNum(row.plan_qty) +
          "，已完成 " + fmtNum(row.done_qty) +
          "，剩余 " + fmtNum(Number(row.plan_qty || 0) - Number(row.done_qty || 0))
        : (row.remaining_qty !== undefined
            ? "工单 " + woNo + "：计划 " + fmtNum(row.plan_qty) +
              "，已完工 " + fmtNum(row.finished_qty) +
              "，剩余 " + fmtNum(row.remaining_qty)
            : "");
      /* dlg.row 必须是**工单行形状**：saveReport 用 dlg.row.id 拼
         /work-orders/{id}/report/，传派工单 id 会打到别的工单上（且不报错）。 */
      const woRow = isDispatchRow
        ? Object.assign({}, row, {
            id: woId, plan_qty: row.plan_qty, finished_qty: row.done_qty,
            remaining_qty: Number(row.plan_qty || 0) - Number(row.done_qty || 0),
          })
        : row;
      this.openDlg("report", "报工 · " + (isDispatchRow ? row.dispatch_no : (woNo || woId)),
                   REPORT_FIELDS, preset, woRow, "");
      this.dlg.hint = hint;
      /* 质检门禁预检：先清空（换单时不能留着上一张单的结论），
         再按 qty=0 拉一次基础信息（= "按当前完工量检够了吗"）。
         不 await：拉不到也不该阻塞弹窗打开。 */
      this.dlg.qcGate = null;
      this.dlg.inspection = null;
      this.dlg.qcExemptNote = "";       /* 换单时不能留着上一张单的豁免说明 */
      this.previewQcGate(0);
      /* 记录"打开时预选的那张"，loadDispatchOptions 会优先用它而不是末道 */
      this.dlg.presetDispatch = preset.dispatch;
      /* 打开弹窗后异步挂载该工单的派工单下拉；拉不到也不阻塞整批报工。
         ⚠ 必须把**整行**带过去（`Object.assign({}, row, {id: woId})`），不能只传
         {id, wo_no}：`pickLastStepDispatch` 要靠 `row.route` 查路线步骤的 seq
         才能判定"哪张是末道"，少了 route 就会退化成"按 step id 最大" ——
         选错派工单比不选更糟（用户以为默认是对的，直接报工就记到别的单上）。
         派工单行本身没有 route 字段，这里补一次工单的 route 也没用，
         所以只在"工单行进来"时保留原对象的 route。 */
      await this.loadDispatchOptions(
        isDispatchRow ? { id: woId, wo_no: woNo } : Object.assign({}, row, { id: woId }));
      await this.loadReportBatches();
    },
    async loadReportBatches() {
      const dialog = this.dlg;
      if (!dialog || dialog.mode !== "report") return;
      const dispatch = String(dialog.values.dispatch || "");
      dialog.fields = dialog.fields.filter(f => f.key !== "quality_batch");
      dialog.values.quality_batch = "";
      if (!dispatch) return;
      try {
        const data = await API.get(B + "/mes/dispatches/" + encodeURIComponent(dispatch) + "/report-batches/");
        if (this.dlg !== dialog || String(dialog.values.dispatch || "") !== dispatch) return;
        const batches = pickList(data);
        if (batches.items.length) {
          dialog.fields.push({key: "quality_batch", label: "质检批次（必选）", type: "select", required: true,
            options: batches.items.map(b => ({value: String(b.id), label: b.batch_no + " · " + b.unit}))});
        }
        this.onFieldInput({key: "qty"});
      } catch (e) {
        if (this.dlg === dialog) this.setNotice("无法读取报工批次，请刷新后重试。", "warn");
      }
    },

    /* 报工弹窗：拉取该工单的派工单作为「派工单」下拉选项。
       只允许挂 assigned / running / paused 的单（已完工不可再挂报工）。

       **这一步同时决定"要不要必选"**（不靠猜，靠实际加载到的选项长度）：
         · 有选项 → 标签「派工单（必选）」+ 默认选中末道工序那张
         · 无选项 → 标签「派工单（本工单无派工，可整批报工）」+ 置灰，
                    并给一句为什么置灰（否则用户以为漏填了）
       子列表接口失败也归到"无选项"，但要说明是"取不到"而不是"没有" —— 见下面 err 分支。 */
    async loadDispatchOptions(row) {
      const field = this.dlg.fields.find((x) => x.key === "dispatch");
      if (!field) return;
      let opts = [];
      let fetchFailed = false;
      try {
        const d = await API.get(B + "/mes/work-orders/" + row.id + "/dispatches/");
        opts = pickList(d).items
          .filter((x) => ["assigned", "running", "paused"].indexOf(x.status) >= 0)
          .map((x) => ({
            value: String(x.id),
            step: x.step,
            label: (x.dispatch_no || "") +
              (x.step_name ? " · " + x.step_name : "") +
              (x.workshop_display ? " · " + x.workshop_display : "") +
              " · 进度 " + fmtNum(x.progress_pct) + "%",
          }));
      } catch (e) {
        fetchFailed = true;
        opts = [];
      }

      const hasDispatch = opts.length > 0;
      this.dlg.dispatchRequired = hasDispatch;
      this.dlg.fields = this.dlg.fields.map((x) => (x.key === "dispatch"
        ? Object.assign({}, x, hasDispatch
            ? { options: opts, label: "派工单（必选）", required: true,
                locked: false, lockedNote: "" }
            : { options: [], label: "派工单（本工单无派工，可整批报工）", required: false,
                locked: true,
                lockedNote: fetchFailed
                  ? "取不到派工单列表，本次按整批报工提交"
                  : "本工单没有派工单，本次为整批报工" })
        : x));

      /* 有派工单就默认选中：**优先用打开弹窗时预选的那张**（从派工单行点
         「报工」进来的场景 —— 用户点的就是那张，再改成别的等于替他改主意），
         没有预选时才退到"末道工序那张"。
         为什么末道是默认：只有末道工序的报工计入工单产出（后端 counts_for_wo），
         默认选它就是最常见且最正确的路径。 */
      if (hasDispatch) {
        const pre = this.dlg.presetDispatch;
        const preOk = pre && opts.some((o) => String(o.value) === String(pre));
        this.dlg.values.dispatch = preOk
          ? String(pre)
          : await this.pickLastStepDispatch(row, opts);
      } else {
        this.dlg.values.dispatch = "";
      }
    },

    /* 选"末道工序那张派工单"的依据：
       路线步骤表里 seq 最大的 step → 找 step 等于它的那张派工单。
       拿不到路线（工单没有路线 / 接口失败）时，退化为"派工单里 step 最大的那张"，
       依据是 step 建表顺序与工序顺序一致 —— 这是兜底，**不是硬编码 id**。
       为什么要这么绕：派工单列表接口只给 step（id）和 step_name，没有 seq，
       而"哪张是末道"必须靠 seq 判，所以只能回路线步骤表拿一次。 */
    async pickLastStepDispatch(row, opts) {
      let lastStepId = "";
      try {
        if (row && row.route) {
          const sd = pickList(await API.get(B + "/mdm/routes/" + row.route + "/steps/")).items;
          let best = -Infinity;
          (sd || []).forEach((st) => {
            const q = Number(st.seq);
            if (isFinite(q) && q >= best) { best = q; lastStepId = String(st.id); }
          });
        }
      } catch (e) { lastStepId = ""; }
      let hit = null;
      if (lastStepId) hit = opts.find((x) => String(x.step) === String(lastStepId));
      if (!hit) {
        hit = opts.slice().sort((a, b) => Number(b.step || 0) - Number(a.step || 0))[0];
      }
      return hit ? String(hit.value) : String(opts[0].value);
    },

    /* 出入库 */
    async openMove(kind, row) {
      const locs = await this.loadLocations();
      const f = MOVE_FIELDS.map((x) => (x.key === "location"
        ? Object.assign({}, x, { options: locs }) : x));
      const hint = "物料：" + (row.material_name || row.material_code || "") +
        "　当前库存：" + fmtNum(row.quantity) + (row.unit || "");
      this.openDlg("move", (kind === "in" ? "入库" : "出库") +
        " · " + (row.material_code || ""), f,
        { location: String(row.location || ""), quantity: "",
          batch_no: row.batch_no || "", remark: "" }, row, kind);
      this.dlg.hint = hint;
    },

    /* 完工补入库（工单维度） */
    async openReceive(row) {
      const finLocs = this.locationsOf("finished");
      if (!finLocs.length) await this.loadLocations();
      const f = RECEIVE_FIELDS.map((x) => {
        if (x.key === "location") {
          return Object.assign({}, x, { options: this.locationsOf("finished") });
        }
        if (x.key === "qty" && Number(row.unreceived_qty) > 0) {
          return Object.assign({}, x, {
            max: Number(row.unreceived_qty),
            ph: "留空 = 剩余未入库全部（" + fmtNum(row.unreceived_qty) + "）",
          });
        }
        return x;
      });
      const hint = "工单 " + (row.wo_no || "") + "：良品 " +
        fmtNum(row.good_qty) + "，已入库 " + fmtNum(row.received_qty) +
        "，待入库 " + fmtNum(row.unreceived_qty) +
        "　（生产完工 ≠ 已入库，未入库不计入可发货）";
      this.openDlg("receive", "完工入库 · " + (row.wo_no || row.id), f,
                   { location: "", qty: "", remark: "" }, row, "");
      this.dlg.hint = hint;
      /* 成品仓没配库位时后端会 400「未找到成品库位…」，提前说明，
         比让用户填完一整张表才报错好。 */
      if (!this.locationsOf("finished").length) {
        /* 原来这里会拼「XX车间」的成品仓库位 —— 工单已经没有车间了，
           那个分支永远是假，等于一句写死的提示里藏了个死条件。 */
        this.dlg.topErr = "未找到成品仓库位，请先在「仓库库位」中配置成品仓库位";
      }
    },

    /* 发货：先查 /shippable 拿上限与卡点原因，再开弹窗 */
    async openShip(row, guard) {
      const valid = () => typeof guard !== "function" || guard() === true;
      /* 库位只列成品仓：发货是从成品仓出，发原材料库位一定是操作员选错了。
         必须在 loadLocations() 之后取，否则 this.locations 还是空数组，
         下拉会一个选项都没有。 */
      await this.loadLocations();
      if (!valid()) return;
      const finLocs = this.locationsOf("finished");
      let cap = null;
      try {
        cap = await API.get(B + "/om/orders/" + row.id + "/shippable/");
      } catch (e) {
        if (!valid()) return;
        this.listError = this.failMsg(e) || "查询可发数量失败";
        if (typeof guard === "function") this.toastMsg(this.listError, "err");
        cap = null;
      }
      if (!valid()) return;
      /* limit_by 口径（后端 om/views.py shippable）：
           stock -> 受成品库存限制；order -> 受订单量限制；none -> 无可发数量。
         注意这里必须严格按 "stock" 判断 —— 早前写的是 "on_hand"，
         与后端枚举对不上，导致永远走进 else 分支显示"无可发数量"，
         用户以为订单不能发。 */
      const limitTxt = !cap ? ""
        : (cap.limit_by === "stock"
            ? "　受成品库存限制（成品仓可用 " + fmtNum(cap.stock_available) + "）"
            : (cap.limit_by === "order"
                ? "　受订单量限制（订单剩余可发 " + fmtNum(cap.order_remaining_qty) + "）"
                : "　无可发数量（订单已发完，或成品仓无库存）"));
      const f = SHIP_FIELDS.map((x) => {
        if (x.key === "location") {
          return Object.assign({}, x, { options: finLocs });
        }
        if (x.key === "qty" && cap && Number(cap.shippable_qty) > 0) {
          return Object.assign({}, x, {
            max: Number(cap.shippable_qty),
            ph: "本次最多可发 " + fmtNum(cap.shippable_qty),
          });
        }
        return x;
      });
      this.openDlg("ship", "发货 · " + (row.order_no || row.id), f,
                   { qty: "", location: "", remark: "" }, row, "");
      /* 提示必须点明"受什么限制"，否则仓管只会看到数字变小却不知道为什么 */
      this.dlg.hint = "订单 " + (row.order_no || "") + "：总量 " +
        fmtNum(cap ? cap.total_qty : row.total_qty) +
        "，已发 " + fmtNum(cap ? cap.delivered_qty : row.delivered_qty) +
        "，本次最多可发 " + fmtNum(cap ? cap.shippable_qty : 0) + limitTxt;
      /* 成品仓没配库位时必须明确告诉用户去配置，而不是提交后才报后端错 */
      if (!finLocs.length) {
        this.dlg.topErr = "未找到成品仓库位，请先在「仓库库位」中配置成品仓的库位";
      }
    },

    /* 销售订单转工单：上限 = releasable_qty（已在列表行里，无需额外请求） */
    async openConvert(row) {
      /* 已达排产上限就不该能点开提交。UI 会置灰按钮，这里再兜一道：
         置灰可能被样式绕过（键盘 tab + enter、或者模板手滑），
         而且"点了弹出填数量、提交才报错"体验很差。 */
      if (!(Number(row.releasable_qty) > 0)) {
        this.toastMsg("已达排产上限，无可转数量", "err");
        return;
      }
      let plans;
      try {
        plans = await this.pdVersionPages(B + "/mdm/production-plans/?product=" + encodeURIComponent(row.product) + "&state=confirmed");
      } catch (e) {
        this.toastMsg(this.failMsg(e) || "生产方案加载失败，请重试", "err");
        return;
      }
      const f = CONVERT_FIELDS.map((x) => {
        if (x.key === "production_plan") return Object.assign({}, x, {options: plans.map((p) => ({
          value: String(p.id), label: p.name + " · " + p.revision_version + " · " + p.code,
        }))});
        if (x.key === "plan_qty") {
          return Object.assign({}, x, {
            max: Number(row.releasable_qty),
            ph: "最多可转 " + fmtNum(row.releasable_qty),
          });
        }
        return x;
      });
      this.openDlg("convert", "转工单 · " + (row.order_no || row.id), f,
                   { plan_qty: "", production_plan: "" }, row, "");
      this.dlg.hint = "订单 " + (row.order_no || "") + "：总量 " +
        fmtNum(row.total_qty) + "，已转 " + fmtNum(row.released_qty) +
        "，可转 " + fmtNum(row.releasable_qty) +
        "　｜　未选方案时沿用原有工艺选择；车间与机台在派工时指定";
    },

    /* 工单派工：一次派一条计划，复用转工单那套机台缓存与联动。
       防超派不在前端算 —— 超了由后端 400 返回中文 detail 原文展示。 */
    async openDispatch(row) {
      let steps = [];
      let stepsError = "";
      try {
        steps = row.execution_route ? row.execution_route.steps :
          (row.route ? pickList(await API.get(B + "/mdm/routes/" + row.route + "/steps/")).items : []);
      } catch (e) { stepsError = this.failMsg(e) || "工序加载失败"; }
      const f = DISPATCH_FIELDS.map((x) => {
        if (x.key === "step_id") {
          return Object.assign({}, x, { options: (steps || []).map((s) => ({
            value: String(s.id), label: s.seq + " · " + s.name,
          })) });
        }
        if (x.key === "workshop") {
          return Object.assign({}, x, { options: this.choices.workshops || [] });
        }
        if (x.key === "machine_id") {
          return Object.assign({}, x, { options: [] });
        }
        return x;
      });
      this.openDlg("dispatch", "派工 · " + (row.wo_no || row.id), f,
                   { step_id: "", workshop: row.workshop || "",
                     machine_id: "", team: row.team || "",
                     plan_qty: "", remark: "" }, row, "");
      this.dlg.hint = "工单 " + (row.wo_no || "") + "：计划 " + fmtNum(row.plan_qty) +
        "，已完工 " + fmtNum(row.finished_qty) + "，剩余 " + fmtNum(row.remaining_qty);
      if (stepsError || !steps.length) this.dlg.topErr = stepsError || "该工单没有可派工序，请先维护工艺路线。";
      /* 打开弹窗就按默认车间（工单车间）加载机台，避免机台下拉一开始是空的。 */
      await this.loadMachines(this.dlg.values.workshop);
      this.syncMachineOptions();
    },

    /* 转工单 / 派工弹窗内：车间变了要重刷机台选项。
       切换车间会把已选机台清空 —— 留着一个不属于新车间的机台ID 提交，
       后端必报错（"机台 X 属于 A 车间，不能派给 B 车间"）。 */
    async onConvertWorkshop() {
      this.dlg.values.machine_id = "";
      await this.loadMachines(this.dlg.values.workshop);
      this.syncMachineOptions();
    },
    /* 把机台 options 写进 dlg.fields（Alpine 里字段是配置对象，改它即可）。
       convert 与 dispatch 两个弹窗都有"车间联动加载机台"这同一个需求。 */
    syncMachineOptions() {
      if (this.dlg.mode !== "convert" && this.dlg.mode !== "dispatch") return;
      const opts = this.machineOptions(this.dlg.values.workshop);
      this.dlg.fields = this.dlg.fields.map((x) => (
        x.key === "machine_id" ? Object.assign({}, x, { options: opts }) : x));
    },
    /* 全量机台（**不分页**）。
       为什么不用 /mdm/machines/?workshop=x：那个接口分页只给 20 条，
       而制袋车间有 80 台 —— 下拉会缺大半，而用户只会以为"没有那台机"
       （"选项不全"是这类缺陷里最难发现的一种：界面上一切正常）。
       /mdm/machines/all/ 一次返回全部（约 130 台），前端自己按 workshop 过滤 + 按 code 排。 */
    _machinesAll: null,
    async loadAllMachines() {
      if (this._machinesAll) return this._machinesAll;
      try {
        const d = await API.get(B + "/mdm/machines/all/");
        this._machinesAll = pickList(d).items || [];
      } catch (e) {
        this._machinesAll = [];
      }
      return this._machinesAll;
    },
    machinesOfWorkshop(workshop) {
      const list = (this._machinesAll || []).filter(
        (m) => !workshop || String(m.workshop) === String(workshop));
      return list.slice().sort((a, b) => String(a.code || "").localeCompare(String(b.code || "")))
        .map((m) => ({ value: String(m.id),
                       label: (m.code || "") + " · " + (m.name || "") }));
    },
    /* 机台缓存：同一批常用车间没必要反复请求 */
    _machines: {},
    async loadMachines(workshop) {
      if (!workshop) return [];
      if (this._machines[workshop]) return this._machines[workshop];
      try {
        /* 按车间过滤（后端 mdm/views.py 支持 ?workshop=），取全部页。
           机台数量不多，page=1 就够，但仍做一次分页兜底以防后端 PAGE_SIZE 变小。 */
        const d = await API.get(B + "/mdm/machines/?page=1" +
                                (workshop ? "&workshop=" +
                                  encodeURIComponent(workshop) : ""));
        const items = pickList(d).items;
        this._machines[workshop] = items.map((m) => ({
          value: String(m.id),
          label: (m.code || "") + " · " + (m.name || ""),
        }));
      } catch (e) {
        this._machines[workshop] = [];
      }
      return this._machines[workshop];
    },
    /* 纯读：不触发请求。同步用于模板渲染与 submit 前的取值校验 */
    machineOptions(workshop) {
      return this._machines[workshop] || [];
    },

    /* 标记与校验共用必填规则：新建必填、编辑可选及只读字段要一致。 */
    fieldRequired(f) {
      return !!f && !f.action && !this.fieldLocked(f) &&
        !!(f.required || (f.requiredCreate && !this.dlg.row));
    },

    /* 必填 / 数值校验，返回错误字典 */
    validate() {
      const errs = {};
      this.dlg.fields.forEach((f) => {
        /* 无权限的字段**跳过校验**：值没填不代表输入错误，
           若照样报"不能为空"，只读用户根本没法提交表单。 */
        if (this.fieldLocked(f)) return;
        /* action 字段是"按钮型下拉"（追加权限/追加角色），它不提交、不该校验 */
        if (f.action) return;
        const raw = this.dlg.values[f.key];
        const s = (raw === null || raw === undefined) ? "" : String(raw).trim();
        /* requiredCreate：只在**新建**时必填，编辑时留空表示"不修改"。
           典型场景是用户密码：写 required:true 会让编辑态永远提交不了，
           写允许为空又会让新建漏设密码（账号建出来登不进去）。 */
        const must = this.fieldRequired(f);
        /* 布尔字段的"必填"= 必须勾上，不是"不是空串"（2026-11-12）。
           直接走下面那条 s === "" 的判据会永远通过 —— String(false) 是 "false"，
           长度 5，不是空串。于是"必须同意"变成"随便点一下就过"，
           而且这类字段多半是开关/确认类，漏判的代价是流程走了但没人确认过。 */
        if (this.isBoolField(f)) {
          const on = raw === true || raw === "true" || raw === 1 || raw === "1";
          if (must && !on) { errs[f.key] = "请勾选「" + f.label + "」"; }
          return;                       // 布尔不做长度/数字校验
        }
        if (must && s === "") { errs[f.key] = f.label + "不能为空"; return; }
        if (s === "") return;
        /* 字符串最小长度（密码 ≥6 位是后端 serializers 的硬约束，
           前端先拦一次，省一轮往返）。 */
        if (f.minLen && s.length < f.minLen) {
          errs[f.key] = f.label + "至少 " + f.minLen + " 位";
          return;
        }
        if (f.type === "number") {
          const n = Number(s);
          if (!isFinite(n)) { errs[f.key] = f.label + "必须是数字"; return; }
          if (f.min !== undefined && n < f.min) {
            errs[f.key] = f.label + "不能小于 " + f.min;
          }
          if (f.max !== undefined && n > f.max) {
            errs[f.key] = f.label + "不能大于 " + f.max;
          }
        }
      });
      // 报工业务校验：良品 + 报废 不能超过报工数量
      if (this.dlg.mode === "report" && !errs.qty) {
        const q = Number(this.dlg.values.qty);
        const g = this.dlg.values.good_qty === "" ? q : Number(this.dlg.values.good_qty);
        const sc = this.dlg.values.scrap_qty === "" ? 0 : Number(this.dlg.values.scrap_qty);
        if (!isFinite(g) || g < 0) errs.good_qty = "良品数量必须是非负数字";
        if (!isFinite(sc) || sc < 0) errs.scrap_qty = "报废数量必须是非负数字";
        if (!errs.good_qty && !errs.scrap_qty && g + sc > q) {
          errs.good_qty = "良品 + 报废（" + (g + sc) + "）不能超过报工数量（" + q + "）";
        }
      }
      /* 派工单编辑：机台必须属于该单车间（后端有同样的守卫，本地先拦一次） */
      if (this.view === "dispatches" && this.dlg.mode === "form") {
        const mErr = this.dispatchMachineErr();
        if (mErr) errs.machine = mErr;
      }
      /* 报工的业务校验：工单已派工就必须选一张派工单（后端同样会 400）。
         这里覆盖通用文案「XX 不能为空」—— 因为用户真正需要知道的是
         **为什么**必须选（产量要落到具体车间/机台），而不是"少填一格"。 */
      if (this.dlg.mode === "report" && this.dlg.dispatchRequired &&
          !String(this.dlg.values.dispatch || "").trim()) {
        errs.dispatch = "请选择派工单（这张工单已派工，产量要落到具体车间/机台）";
      }
      return errs;
    },

    async submitDlg() {
      if (this.saving) return;
      if (typeof this.dlg.bridgeGuard === "function" && !this.dlg.bridgeGuard()) { this.dlg.topErr = "页面或权限已变化，请返回原页面重新操作。"; return; }
      const originView = this.view;
      const errs = this.validate();
      this.dlg.errors = errs;
      this.dlg.topErr = "";
      if (Object.keys(errs).length) {
        this.dlg.topErr = "请修正 " + Object.keys(errs).length + " 处填写错误";
        if (errs.dispatch && this.dlg.mode === "report") {
          this.toastMsg("请选择派工单", "warn");
        }
        return;
      }
      this.saving = true;
      try {
        let res = null;
        if (this.dlg.mode === "form") res = await this.saveForm();
        else if (this.dlg.mode === "report") res = await this.saveReport();
        else if (this.dlg.mode === "move") res = await this.saveMove();
        else if (this.dlg.mode === "receive") res = await this.saveReceive();
        else if (this.dlg.mode === "ship") res = await this.saveShip();
        else if (this.dlg.mode === "convert") res = await this.saveConvert();
        else if (this.dlg.mode === "dispatch") res = await this.saveDispatch();
        /* 改派工数量：独立动作 POST /{id}/change-qty/（不是 PATCH）。
           失败时 four 种拒绝都走 catch，把后端 detail 原文显示在弹窗顶部。 */
        else if (this.dlg.mode === "dqty") res = await this.saveDispatchQty();
        else if (this.dlg.mode === "step") res = await this.saveStep();
        /* 组织架构三类实体：写完后由 afterOrgWrite() 自己重拉树与右侧 */
        else if (this.dlg.mode === "orgunit") res = await this.saveOrgUnit();
        else if (this.dlg.mode === "position") res = await this.savePosition();
        else if (this.dlg.mode === "employee") res = await this.saveEmployee();
        else if (this.dlg.mode === "dictitem") res = await this.saveDictItem();
        else if (this.dlg.mode === "newsc") {
          res = await this.saveStockCount();
          /* 建完单下一步一定是录数 —— 直接把明细打开，别让用户再点一次 */
          this.closeDlg(true);
          await this.loadStockCounts(1);
          if (res && res.id != null) await this.openStockCount(res);
          this.toastMsg("已建盘点单 " + (res && res.count_no ? res.count_no : ""), "ok");
          this.dlg.skipReload = true;
          return;
        }
        /* BOM 建档（2026-11-16）：新建单 / 新增明细。
           两者都自己刷新"当前上下文"，不能走通用的整页 loadView ——
           那会丢掉树的展开状态与选中节点，现场核对时非常难受。 */
        else if (this.dlg.mode === "bomnew") {
          res = await this.saveNewBom();
          this.dlg.skipReload = true;
          const pid = this.dlg.bomPid;
          this.dlg.afterSave = async (r) => {
            if (this.view === "boms") {
              await this.loadBomTree(pid, true);
              await this.bomLoadVersions(pid);
              if (r && r.id != null) await this.openBomLines({ id: r.id });
            } else if (typeof this.openProductDetail === "function") {
              await this.openProductDetail(pid);
            }
          };
        }
        else if (this.dlg.mode === "bomline") {
          res = await this.saveBomLine();
          this.dlg.skipReload = true;
          this.dlg.afterSave = async () => {
            if (this.view === "boms" && this.bomTree.selId != null) {
              await this.loadBomTree(this.bomTree.selId, true);
            }
            if (this.bomLines.header && this.bomLines.header.id != null) {
              await this.openBomLines({ id: this.bomLines.header.id });
            }
          };
        }
        /* 两个钩子在 closeDlg 之前取出来：closeDlg 只把 open 置 false，
           其余字段还在，但显式取出来读起来更清楚（也不怕以后 closeDlg 改成
           真清空对象）。skipReload 见 openDispatchDlg：
           派工子行编辑后不能整页刷，否则展开态和滚动位置会跳。 */
        const afterSave = this.dlg.afterSave;
        const skipReload = !!this.dlg.skipReload;
        /* 存一份 mode：closeDlg 之后有些分支还要按"刚才做的是哪个动作"
           决定该不该给出某种提示（见下面的 received===false 分支）。 */
        const doneMode = this.dlg.mode;
        this.closeDlg(true);
        /* 后端只要带 message，就**原文**展示在常驻提示条上，不许静默。
           典型场景：补入库时该工单已入库过 -> {"received":false,"skipped":true,
           "message":"工单 WO-x 已于…入库，已跳过，未重复入库"}。
           静默会让用户以为没生效 -> 连点 -> 人工绕过幂等保护。 */
        /* 写后校验失败**优先于**"保存成功"：只报成功等于骗人。
           见 verifySaved —— 后端把字段设成只读时请求会 200 但值没变，
           这是最危险的一类静默失败。 */
        /* 2026-11-10 F7（P0-7）：报工成功 ≠ 库存动了。
           后端 mes/views.py 会为「倒扣（backflush）未执行 / 产出入库未执行」
           专门附加 backflush / output 两个键，里面带 ok=false 和 reason。
           以前这条四分支一处都不读，于是接口 200、库存没动、页面却弹
           2.6 秒「保存成功」—— 用户只能自己发现数不对（踩 ui_spec.md:231）。
           优先级放在最前：message / __verifyWarn 都可能把它盖掉。 */
        const bfFail = !!(res && res.backflush && res.backflush.ok === false);
        const outFail = !!(res && res.output && res.output.ok === false);
        if (bfFail || outFail) {
          const parts = [];
          if (bfFail) parts.push("倒扣（backflush）未执行：" +
                                (res.backflush.reason || "原因未提供"));
          if (outFail) parts.push("产出入库未执行：" +
                                 (res.output.reason || "原因未提供"));
          this.setNotice(parts.join("；"), "warn");
        } else if (res && res.__verifyWarn) {
          this.setNotice(res.__verifyWarn, "warn");
        } else if (res && res.message) {
          this.setNotice(res.message,
            (res.skipped || res.received === false) ? "warn" : "ok");
        } else if (res && res.received === false && doneMode === "receive") {
          /* ⚠ 只对**补入库**动作提示"未入库"（2026-10-19 修误报）。
             这行原来没有 doneMode 限定，于是**报工**成功后也会命中：
             报工接口返回的是整张工单的序列化数据，其中的 `received`
             来自"这张工单有没有入库流水"—— 刚报工（甚至工单还没完工）
             当然是 false，但那**不是失败**：
               · 报工本身已经成功落库（HTTP 200）；
               · 入库走 transaction.on_commit，是报工提交之后才发生的事；
               · 工单没完工时本来就不该入库。
             用户实测到的现象就是"提示没有入库，但实际已经报工成功了"。
             补入库（receive）是唯一该在 received=false 时报警的动作 ——
             点它就是奔着入库去的，没入上必须说。 */
          this.setNotice("未执行入库，请确认该工单是否已入库", "warn");
        } else {
          /* 转工单 / 发货必须回显关键结果：
             转工单返回 converted[]，用户要知道生成了哪几张工单号（否则只能
             自己去工单页找）；发货返回 shipped / remaining_qty。 */
          const txt = this.actionResultText(this.dlg.mode, res);
          if (txt) {
            /* 转工单做了用料核算时，把纯文本指引升级成可点跳转（P1-H）。
               只在有 material_plan 时挂 —— 没有用料核算就不该把人带去空页面。 */
            const link = (doneMode === "convert" && res && res.material_plan)
              ? { id: "purchase_demands", label: "查看工单缺料" }
              : null;
            this.setNotice(txt, "ok", link);
          } else this.toastMsg("保存成功", "ok");
        }
        /* 子行（派工单）编辑：就地联动，不整页重载。
           钩子里发的是**真实请求**（子列表 + 父行详情），不是改本地 state。 */
        if (skipReload && typeof afterSave === "function") {
          await afterSave(res);
        } else {
          await this.loadList();
          if (typeof afterSave === "function") await afterSave(res);
        }
      } catch (e) {
        // 后端 detail（含字段级错误）必须可见，不能只靠一闪而过的 toast
        this.dlg.topErr = this.failMsg(e) || "保存失败";
      } finally {
        this.saving = false;
      }
    },

    /* link 可选：{ id, label, preset } —— 常驻提示条上挂一个可点跳转，
       让「结果回显」和「下一步去哪」在同一条 banner 里，不用跨菜单找。 */
    setNotice(msg, type, link) {
      this.notice = { msg: msg, type: type || "ok", link: link || null };
    },
    clearNotice() { this.notice = { msg: "", type: "ok", link: null }; },

    /* 2026-11-11 B7 / P1-H：转工单回显的「请在采购需求的『工单缺料』中查看
       并确认」原来只是一句纯文本，用户要跨 2 个菜单组、点 ≥3 次才能到。
       ⚠ go() 内部无条件 clearNotice()，所以先取出 link 再跳；
          也别在跳转前另设提示条（app.js:12011 的纪律：先 go 后 setNotice）。 */
    async followNotice() {
      const link = this.notice && this.notice.link;
      if (!link || !link.id) return;
      await this.go(link.id, link.preset || null);
    },

    /* 统一错误文案：把后端 message/detail 拍平，并附上 trace_id 方便报障 */
    failMsg(e) {
      const base = errText(e && e.message ? e.message : e);
      const t = API.lastTrace;
      return base ? (base + (t ? "（trace_id: " + t + "）" : "")) : "";
    },

    /* 写操作成功后的结果文案：转工单 / 发货 必须回显可核对的单号与数量，
       其余操作返回空串（走通用"保存成功"）。 */
    actionResultText(mode, res) {
      if (!res) return "";
      if (mode === "convert") {
        const list = res.converted || [];
        if (!list.length) return "转工单完成";
        const nos = list.map((w) => w.wo_no).filter(Boolean).join("、");
        const qty = list.reduce((s, w) => s + (Number(w.plan_qty) || 0), 0);
        return "已生成 " + list.length + " 张工单：" + nos +
               "（合计 " + fmtNum(qty) + "），订单状态：" +
               (res.order_status_display || "—") +
               (res.material_plan ? "。用料核算：" + res.material_plan.status_label +
                (res.material_plan.shortage_count ? "，缺料 " + res.material_plan.shortage_count + " 项" : "") +
                "；请在采购需求的「工单缺料」中查看并确认。" : "");
      }
      if (mode === "dispatch") {
        /* 派工成功要回显派工单号，否则调度员只能自己去派工单页一张张找 */
        const list = res.created || [];
        if (!list.length) return "派工完成";
        const nos = list.map((d) => d.dispatch_no).filter(Boolean).join("、");
        const qty = list.reduce((s, d) => s + (Number(d.plan_qty) || 0), 0);
        return "已生成 " + list.length + " 张派工单：" + nos +
               "（合计 " + fmtNum(qty) + "）";
      }
      if (mode === "ship") {
        const left = res.remaining_qty;
        const parts = ["已发货 " + fmtNum(res.shipped_qty)];
        if (left !== undefined && left !== null) {
          parts.push("订单剩余 " + fmtNum(left));
        }
        if (res.batches && res.batches.length > 1) {
          parts.push("跨 " + res.batches.length + " 个批次");
        }
        if (res.order_status_display) parts.push("订单状态：" + res.order_status_display);
        return parts.join("，");
      }
      if (mode === "receive") {
        return "已入库 " + fmtNum(res.received_qty || res.quantity);
      }
      return "";
    },

    /* ---------- 改派货位（改目标货位 → 任务回 pending 重新执行） ---------- */
    async openReassignDlg(task) {
      if (!task) { this.toastMsg("任务不存在，请刷新后重试", "warn"); return; }
      this.reasg = { open: true, task: task, locations: [], location: "",
                     reason: "", saving: false, err: "", todo: false };
      try {
        const d = await API.get(B + "/wms/locations/");
        const all = pickList(d).items || [];
        /* 只列同仓货位；并把当前货位置灰（改到同一个位置等于没改） */
        const cur = task.to_location_code || "";
        this.reasg.locations = all
          .filter(function (l) { return !task.to_location_code || l.warehouse_code === (task.warehouse_code || l.warehouse_code); })
          .map(function (l) { return { id: l.id, code: l.code, wh: l.warehouse_code, cur: l.code === cur }; });
      } catch (e) { this.reasg.err = this.failMsg(e) || "货位列表取不到"; }
    },
    closeReassignDlg() { this.reasg = { open: false, task: null, locations: [], location: "", reason: "" }; },

    async submitReassign() {
      const r = this.reasg;
      if (!r.location) { r.err = "请选择新货位"; return; }
      if (!String(r.reason || "").trim()) { r.err = "请填写改派原因（留痕要能回答「为什么换位置」）"; return; }
      r.saving = true; r.err = "";
      try {
        /* 契约（待后端提供）：POST /wms/tasks/{id}/reassign/  { to_location, reason }
           → 服务层 reassign_warehouse_task：改货位 + 退回 pending + 写 TaskReassignLog */
        await API.post(B + "/wms/tasks/" + r.task.id + "/reassign/",
                       { to_location: Number(r.location), reason: String(r.reason).trim() });
        const no = r.task.task_no || "";
        this.closeReassignDlg();
        this.toastMsg("已改派：" + no + " → 新货位", "ok");
        await this.loadView();
      } catch (e) {
        const msg = this.failMsg(e) || "";
        /* 404 不是"操作失败"，是"这个能力后端还没有" —— 两句话分开说，
           否则用户会以为是自己填错了。 */
        if (msg.indexOf("404") >= 0 || msg.indexOf("请求失败") >= 0) {
          r.err = "后端还没有改派接口（POST /wms/tasks/{id}/reassign/）—— 界面已就绪，等接口上线即可用";
          r.todo = true;
        } else { r.err = msg || "改派失败"; }
      } finally { r.saving = false; }
    },

    /* ---------- 任务派工（只打 /wcs/equipments/{id}/assign/，绝不 PATCH status） ---------- */
    async openAssignDlg(task, reassign) {
      if (!task) { this.toastMsg("任务不存在，请刷新后再试", "warn"); return; }
      this.asg = { open: true, task: task, equipments: [], equipment: "",
                   saving: false, err: "", reassign: !!reassign };
      try {
        this.asg.equipments = pickList(await API.get(B + "/wcs/equipments/")).items || [];
      } catch (e) { this.asg.err = this.failMsg(e) || "设备列表取不到"; }
    },
    closeAssignDlg() { if (this.asg.saving) return; this.asg = { open: false, task: null, equipments: [], equipment: "", saving: false, err: "", reassign: false }; },

    async submitAssign() {
      const a = this.asg;
      if (!a.equipment) { a.err = "请选择设备"; return; }
      a.saving = true; a.err = "";
      try {
        /* 契约：POST /wcs/equipments/{id}/assign/，body { task: <任务 id> }
           任务状态由服务层推进（已分配 / 执行者 wcs:<编号>），前端不改状态。
           响应里多一个 dispatch：派工是**记账 + 下发**两件事（2026-11-12），
           只报「已派给设备」会让人以为设备收到了指令，而实际可能只记了账。 */
        const resp = await API.post(B + "/wcs/equipments/" + a.equipment + "/assign/", { task: a.task.id });
        const no = a.task.task_no || "";
        const d = (resp && resp.dispatch) || null;
        a.saving = false;
        this.closeAssignDlg();
        /* 四档分开说，不合并成"成功/失败"：
           confirmed 设备已回执 / accepted 已发布但没回执（要人看设备）
           skipped 只记账没下发（没接采集或没启用控制）—— 这是进度，不是错误
           failed|uncertain 下发报错或没拿到可靠回执，需要人处理 */
        if (!d || d.status === "confirmed") {
          this.toastMsg("已派给设备：" + no, "ok");
        } else if (d.status === "accepted") {
          this.toastMsg("已派给 " + no + "，指令已发布；执行结果请看设备状态", "warn");
        } else if (d.status === "skipped") {
          this.toastMsg("任务已记账，未下发：" + (d.message || "设备未接入"), "warn");
        } else {
          this.toastMsg("任务已记账，下发未确认：" + (d.message || d.status), "err");
        }
        await this.loadView();
      } catch (e) { a.err = this.failMsg(e) || "派工失败"; }
      finally { a.saving = false; }
    },

    /* ---------- 多行明细建单 ---------- */
    openMultiDlg(kind) {
      const head = kind === "transfer"
        ? { from_warehouse: "", to_warehouse: "", source_no: "", remark: "" }
        : { warehouse: "", biz_type: kind === "inbound" ? "purchase" : "issue", source_no: "", remark: "" };
      this.ml = { open: true, kind: kind, head: head, lines: [this.blankLine()], saving: false, err: "" };
    },
    blankLine() { return { material_code: "", material_name: "", unit: "", plan_qty: 1, batch_no: "", loc1: "", loc2: "" }; },
    addMlLine() { this.ml.lines.push(this.blankLine()); },
    delMlLine(i) { this.ml.lines.splice(i, 1); if (!this.ml.lines.length) this.ml.lines.push(this.blankLine()); },
    closeMultiDlg() { this.ml.open = false; },

    async submitMulti() {
      const m = this.ml, errs = [];
      const need = m.kind === "transfer" ? [["from_warehouse", "源仓 ID"], ["to_warehouse", "目标仓 ID"]]
                                        : [["warehouse", "仓库 ID"]];
      need.forEach(function (p) { if (!String(m.head[p[0]] || "").trim()) errs.push("请填" + p[1]); });
      const rows = (m.lines || []).filter(function (l) { return String(l.material_code || "").trim(); });
      if (!rows.length) errs.push("至少要有 1 行填了物料编码");
      rows.forEach(function (l, i) { if (!(Number(l.plan_qty) > 0)) errs.push("第 " + (i + 1) + " 行数量必须 > 0"); });
      if (errs.length) { m.err = errs.join("；"); return; }

      /* 每行按单据类型映射到后端行字段 —— 界面的 loc1/loc2 不许直接发出去 */
      const lines = rows.map(function (l) {
        const o = { material_code: String(l.material_code).trim(),
                    material_name: String(l.material_name || "").trim(),
                    unit: String(l.unit || "").trim() || "个",
                    plan_qty: Number(l.plan_qty),
                    batch_no: String(l.batch_no || "").trim() };
        if (m.kind === "inbound" && String(l.loc1 || "").trim()) o.target_location = Number(l.loc1);
        if (m.kind === "outbound" && String(l.loc1 || "").trim()) o.from_location = Number(l.loc1);
        if (m.kind === "transfer") {
          if (String(l.loc1 || "").trim()) o.from_location = Number(l.loc1);
          if (String(l.loc2 || "").trim()) o.to_location = Number(l.loc2);
        }
        return o;
      });
      const body = m.kind === "transfer"
        ? { from_warehouse: Number(m.head.from_warehouse), to_warehouse: Number(m.head.to_warehouse),
            source_no: String(m.head.source_no || "").trim(), remark: String(m.head.remark || "").trim(), lines: lines }
        : { warehouse: Number(m.head.warehouse), biz_type: String(m.head.biz_type || "").trim(),
            source_no: String(m.head.source_no || "").trim(), remark: String(m.head.remark || "").trim(), lines: lines };
      const url = { inbound: "/wms/inbound-orders/", outbound: "/wms/outbound-orders/", transfer: "/wms/transfer-orders/" }[m.kind];

      m.saving = true; m.err = "";
      try {
        const d = await API.post(B + url, body);
        const no = (d && d.order_no) || "";
        const n = ((d && d.lines) || []).length;
        this.ml.open = false;
        this.toastMsg("已建单" + (no ? " " + no : "") + "（" + n + " 行）", "ok");
        await this.loadView();
      } catch (e) { m.err = this.failMsg(e) || "建单失败"; }
      finally { m.saving = false; }
    },

    /* ---------- 出库 / 移库动作（只打动作端点） ---------- */
    async _act(url, okText) {
      try {
        const d = await API.post(B + url, {});
        const n = (d && d.tasks || []).length;
        this.toastMsg(okText + (n ? "（生成 " + n + " 条任务）" : ""), "ok");
        await this.loadView();
        return d;
      } catch (e) {
        /* 业务拒绝（如无可用库存/货位）原样显示后端 detail —— 它能告诉人下一步做什么 */
        this.toastMsg(this.failMsg(e) || "操作失败", "err");
        return null;
      }
    },
    obConfirm(row) { return this._act("/wms/outbound-orders/" + row.id + "/confirm/", "已确认 " + row.order_no); },
    obPick(row) { return this._act("/wms/outbound-orders/" + row.id + "/pick/", "已生成拣货任务"); },
    trConfirm(row) { return this._act("/wms/transfer-orders/" + row.id + "/confirm/", "已确认 " + row.order_no); },
    trExecute(row) { return this._act("/wms/transfer-orders/" + row.id + "/execute/", "已生成移库任务"); },

    /* ---------- 入库单动作（只打动作端点，不 PATCH status） ---------- */
    async inboundConfirm(row) {
      try {
        await API.post(B + "/wms/inbound-orders/" + row.id + "/confirm/", {});
        this.toastMsg("已确认 " + row.order_no, "ok");
        await this.loadView();
      } catch (e) { this.toastMsg(this.failMsg(e) || "确认失败", "err"); }
    },

    openReceiveDlg(row) {
      /* 取不到行要给提示，**不许抛 undefined**：确认后列表会重载，
         调用方手里的行引用可能已经失效 —— 这是实测暴露出来的真实路径，
         不是假想的防御。 */
      if (!row) { this.toastMsg("单据状态已变化，请刷新后再操作", "warn"); return; }
      this.recv = { open: true, row: row,
        lines: (row.lines || []).map(function (l) {
          return { id: l.id, material: l.material_name || l.material_code, unit: l.unit || "",
                   plan: l.plan_qty,
                   /* 默认"计划−已收"，但**可改**：短装/破损的差异正是收货要记的东西 */
                   qty: Number(l.plan_qty) - Number(l.received_qty || 0),
                   /* 逐卷称重（2026-11-26）：空串=不启用。必须显式初始化，
                      否则 Alpine 的 x-model 绑到 undefined 上，第一次输入
                      可能不触发更新（用户填了数但提交时说"都为 0"）。 */
                   weights: "" };
        }) };
    },

    closeReceiveDlg() { this.recv = { open: false, row: null, lines: [] }; },

    async submitReceive() {
      const r = this.recv;
      if (!r.row) return;
      /* 逐卷称重（2026-11-26）：填了「逐卷实重」的行走 weights 通道，
         qty 由后端按卷数推导（收几卷就传几个数）—— 两个来源一起传一定对不上。
         没填的行保持原样，存量调用零影响。 */
      const parseWeights = function (raw) {
        return String(raw || "")
          .split(/[,，\s]+/)
          .map(function (x) { return Number(x); })
          .filter(function (x) { return !isNaN(x) && x > 0; });
      };
      const todo = (r.lines || []).filter(function (l) {
        return parseWeights(l.weights).length > 0 || Number(l.qty) > 0;
      });
      if (!todo.length) { this.toastMsg("实收都为 0，没有可收货的行", "warn"); return; }
      let weighed = 0;
      try {
        for (const l of todo) {   /* 一行一次 POST：后端入参是 {line, qty|weights} */
          const weights = parseWeights(l.weights);
          const body = weights.length
            ? { line: l.id, weights: weights }
            : { line: l.id, qty: Number(l.qty) };
          const res = await API.post(B + "/wms/inbound-orders/" + r.row.id + "/receive/", body);
          if (weights.length && res && res.actual_qty) weighed += 1;
        }
        this.closeReceiveDlg();
        const tail = weighed ? ("，其中 " + weighed + " 行按逐卷实称计") : "";
        this.toastMsg("已收货 " + todo.length + " 行（上架任务已生成）" + tail, "ok");
        await this.loadView();
      } catch (e) { this.toastMsg(this.failMsg(e) || "收货失败", "err"); }
    },

    /* ---------- 按单号入库 ---------- */
    async openInboundByNo() {
      if (this.ibn && this.ibn.saving) return;
      this.ibn = { open: true, order_no: "", pending: [], loading: false,
                   saving: false, err: "", pendingErr: "", result: "", pendingSeq: 0 };
      await this.refreshInboundPending(B + "/mes/inbound/pending/");
    },
    async refreshInboundPending(endpoint = B + "/mes/inbound/pending/") {
      const st = this.ibn;
      if (!st || !st.open) return;
      const seq = ++st.pendingSeq;
      st.loading = true; st.pendingErr = "";
      try {
        const data = await API.get(endpoint);
        if (this.ibn === st && st.open && st.pendingSeq === seq) st.pending = (data && data.rows) || [];
      } catch (e) {
        if (this.ibn === st && st.open && st.pendingSeq === seq) {
          st.pending = [];
          st.pendingErr = "待入库清单刷新失败，请重试。";
        }
      } finally {
        if (this.ibn === st && st.open && st.pendingSeq === seq) st.loading = false;
      }
    },
    closeInboundByNo() { if (!this.ibn.saving) this.ibn.open = false; },

    async submitInboundByNo() {
      const st = this.ibn;
      if (!st || !st.open || st.saving) return;
      const no = String(st.order_no || "").trim();
      if (!no) { st.err = "请填写入库单号"; return; }
      st.saving = true; st.err = ""; st.result = "";
      let d;
      try {
        d = await API.post(B + "/mes/inbound/confirm/", { order_no: no });
      } catch (e) {
        if (this.ibn === st) { st.err = this.failMsg(e) || "入库失败"; st.saving = false; }
        return;
      }
      if (this.ibn !== st) return;
      st.result = (d && d.message) || "已入库";
      this.toastMsg(st.result, d && d.already ? "warn" : "ok");
      st.order_no = "";
      try {
        await this.refreshInboundPending(B + "/mes/inbound/pending/");
        await this.loadWmsOrders();
      } finally {
        if (this.ibn === st) st.saving = false;
      }
    },

    async saveForm() {
      /* 质检录入的前置校验（2026-10-30）。
         抽检/全检的"合格"记录必须填检验数量：抽检按条数计数、全检按数量合计，
         0 数量的记录既证明不了检过货，也会把门禁刷成摆设。
         后端 `create_quality_record` 同样会拒（同一判据），这里只是让用户
         不必填完一整张表再被打回。巡检不拦（按时钟判，未必记数量）。 */
      if (this.view === "quality" && this.dlg && this.dlg.qcRequireQty
          && String((this.dlg.values || {}).result || "") === "pass"
          && !(Number((this.dlg.values || {}).qty_checked) > 0)) {
        throw new Error("本单是抽检/全检：合格的质检必须填写大于 0 的检验数量。");
      }
      /* 入库单：后端要的是嵌套结构（head + lines[]），而标准弹窗给的是扁平字段。
         这里就地拼一次 —— 不新写一套表单，也不让后端接受扁平 body。 */
      /* 出库 / 移库：同样是"扁平表单 → 嵌套 body"，各一行明细 */
      if ((this.view === "outbound" || this.view === "transfer") && this.dlg && !this.dlg.row) {
        const v = this.dlg.values || {};
        const line = {
          material_code: String(v.material_code || "").trim(),
          material_name: String(v.material_name || "").trim(),
          unit: String(v.unit || "").trim() || "个",
          plan_qty: Number(v.plan_qty),
          batch_no: String(v.batch_no || "").trim(),
        };
        if (String(v.from_location || "").trim() !== "") line.from_location = Number(v.from_location);
        if (String(v.to_location || "").trim() !== "") line.to_location = Number(v.to_location);
        const body = this.view === "outbound"
          ? { warehouse: Number(v.warehouse), biz_type: String(v.biz_type || "issue").trim(),
              source_no: String(v.source_no || "").trim(), remark: String(v.remark || "").trim(),
              lines: [line] }
          : { from_warehouse: Number(v.from_warehouse), to_warehouse: Number(v.to_warehouse),
              source_no: String(v.source_no || "").trim(), remark: String(v.remark || "").trim(),
              lines: [line] };
        const url = this.view === "outbound" ? "/wms/outbound-orders/" : "/wms/transfer-orders/";
        const d = await API.post(B + url, body, { idem: this.dlg.idem });
        this.closeDlg(true);
        this.toastMsg("已建单" + (d && d.order_no ? " " + d.order_no : ""), "ok");
        await this.loadView();
        return;
      }
      if (this.view === "inbound" && this.dlg && !this.dlg.row) {
        const v = this.dlg.values || {};
        const line = {
          material_code: String(v.material_code || "").trim(),
          material_name: String(v.material_name || "").trim(),
          unit: String(v.unit || "").trim() || "个",
          plan_qty: Number(v.plan_qty),
          batch_no: String(v.batch_no || "").trim(),
        };
        if (String(v.target_location || "").trim() !== "") {
          line.target_location = Number(v.target_location);
        }
        const body = {
          warehouse: Number(v.warehouse),
          biz_type: String(v.biz_type || "purchase").trim(),
          source_no: String(v.source_no || "").trim(),
          remark: String(v.remark || "").trim(),
          lines: [line],
        };
        const d = await API.post(B + "/wms/inbound-orders/", body, { idem: this.dlg.idem });
        this.closeDlg(true);
        this.toastMsg("已建单" + (d && d.order_no ? " " + d.order_no : ""), "ok");
        await this.loadView();
        return;
      }
      const c = this.cfg;
      if (!c) return;
      /* 提交地址：默认当前页，但**子行编辑**（派工单）必须打到它自己的
         接口上 —— 否则在「生产工单」页改派工单会把 PATCH 发到工单上，
         后端因为字段不在白名单而静默忽略，用户看到"保存成功"但什么都没变。
         这类跨页写是"改了没生效"的经典来源，所以把地址显式放进 dlg.ep。 */
      const ep = this.dlg.ep || c.endpoint;
      /* 字段来源同理：用弹窗自己的 fields 而不是 cfg.form。
         正常情况下 openForm 传进来就是 c.form（完全等价），
         但派工单用的是 PAGES.dispatches.form —— 遍历 c.form 会把工单的
         plan_qty/over_delivery_rate 一起发到派工单接口上。 */
      const fields = (this.dlg.fields && this.dlg.fields.length)
        ? this.dlg.fields : (c.form || []);
      const body = {};
      fields.forEach((f) => {
        /* action 字段（追加权限/追加角色）只是往别的字段里加值，
           本身不是要提交的数据 —— 漏掉这一行就会往后端发一个 unknown field。 */
        if (f.action) return;
        const v = this.dlg.values[f.key];
        /* nullWhenBlank：留空 = **明确置空**（发 null），而不是"不提交"。
           用于可空列（物料标准单价：清空 = 未维护）。
           为什么不能沿用默认的"空 = 不提交"：那样用户在界面上删掉价格、
           点保存、提示成功，库里却还是旧价 —— 最典型的静默不生效。
           （默认的"空 = 不提交"是为 multi 授权设计的：PUT 一次空数组 = 静默清权，
             两件事的取向相反，所以必须用开关分开，不能一刀切。） */
        if (f.nullWhenBlank && (v === "" || v === undefined || v === null)) {
          body[f.key] = null;
          return;
        }
        if (v !== "" && v !== undefined && v !== null) {
          /* multi：逗号串 -> 数组（后端契约要数组：role_ids / workshop_codes /
             perms）。转换只在这一处做，PAGES 里只写 multi:true。
             注意"留空"在上面的 if 里已经被跳过了 —— 这是**故意的**：
             空 = 不提交 = 不修改。宁可让用户改不了"清空全部授权"这件事，
             也不能因为编辑一次姓名就把那个人的角色/车间全部抹掉
             （PUT 一次空数组就是一次静默清权，出了事很难查到是谁干的）。 */
          if (f.multi) {
            body[f.key] = splitMulti(v, !!f.multiNum);
            return;
          }
          body[f.key] = (f.type === "number") ? Number(v) : v;
        }
      });
      /* 页面级默认值：主从页面的「父键」（字典项的 dict_type）不该让用户选，
         表单里干脆没有这个字段，提交时注入 —— 用户就没有改错的入口。 */
      if (typeof c.formDefaults === "function") {
        Object.assign(body, c.formDefaults(this) || {});
      }
      const o = { idem: this.dlg.idem };
      const res = (this.dlg.row && this.dlg.row.id)
        ? await API.put(ep + this.dlg.row.id + "/", body, o)
        : await API.post(ep, body, o);
      const warn = this.verifySaved(c, body, res);
      /* 把警告挂在返回值上：submitDlg 要按它决定"报成功"还是"报没生效"。
         res 是后端返回的普通对象，挂一个 __ 前缀的临时键不会污染契约。 */
      if (warn && res && typeof res === "object") res.__verifyWarn = warn;
      return res;
    },

    /* 写后校验（只对 PAGES 里配了 verify 的页面跑）。
       为什么需要：后端把某个字段设成只读时（当前角色的 perms 就是
       SerializerMethodField），请求会 200、界面也会提示"保存成功"，
       但值一个字都没变 —— 用户第二天才发现权限没生效，
       中间所有排查都是空的。这里拿提交值和**回读值**比一次，
       不一致就明说"没生效"，并把线索指到后端序列化器。 */
    verifySaved(c, body, res) {
      const keys = (c && c.verify) || [];
      if (!keys.length || !res || typeof res !== "object") return "";
      const bad = [];
      keys.forEach((k) => {
        if (body[k] === undefined) return;   // 没提交就谈不上"生效与否"
        const want = [].concat(body[k]).map(String).sort().join(",");
        const got = [].concat(res[k] || []).map(String).sort().join(",");
        if (want !== got) bad.push(k);
      });
      if (!bad.length) return "";
      return "已提交，但后端回读的「" + bad.join(" / ") + "」与提交值不一致，" +
             "改动可能没有生效（该字段在后端可能仍是只读字段，" +
             "见 common/sysviews.py 的序列化器）。";
    },

    /* 就地编辑的"写后校验"：只比**一个字段**。
       为什么不直接复用上面的 verifySaved：
         1) 它只校验 `c.verify` 里显式声明的键（那是弹窗表单的声明），
            单元格列没有那份声明；
         2) 它把两边一律 `String()` 后比 —— 而 DRF 回读 decimal 是
            "200.00" 字符串、提交的是数字 200，按字符串比会 **每次保存都误报**。
            一条每次都响的警告等于没有警告（用户会直接无视它）。
       所以这里按"数值优先"的语义比：两边都能当数字且非空 -> 按数字比。

       为什么必须有这一步：后端对 read_only 字段是**静默忽略** ——
       PATCH 返回 200，响应体里是库里的旧值。不校验的话，单元格会
       回退成旧值、却弹「已更新」，用户以为改成功了（今晚最贵的一类 bug）。 */
    cellVerify(c, body, res) {
      if (!res || typeof res !== "object") return "";
      const k = c && c.prop;
      if (!k || body[k] === undefined) return "";
      if (res[k] === undefined) return "";   // 后端没回这个字段 -> 无法判断，不误报
      const eqv = (a, b) => {
        if (a === b) return true;
        const sa = (a === null || a === undefined) ? "" : String(a).trim();
        const sb = (b === null || b === undefined) ? "" : String(b).trim();
        if (sa === sb) return true;
        if (sa !== "" && sb !== "") {
          const na = Number(sa), nb = Number(sb);
          if (isFinite(na) && isFinite(nb)) return na === nb;
        }
        return false;
      };
      if (eqv(body[k], res[k])) return "";
      return "「" + (c.label || k) + "」已提交，但后端回读的是「" + res[k] +
             "」，改动可能没有生效（该字段在后端可能仍是只读）。请刷新确认。";
    },

    async saveReport() {
      const row = this.dlg.row;
      const v = this.dlg.values;
      const qty = Number(v.qty);
      const payload = {
        qty: qty,
        good_qty: v.good_qty === "" ? qty : Number(v.good_qty),
        scrap_qty: v.scrap_qty === "" ? 0 : Number(v.scrap_qty),
        operator: v.operator || this.me.display_name || this.me.username || "",
        step_name: v.step_name || "",
        remark: v.remark || "",
      };
      if (v.quality_batch) payload.quality_batch_id = Number(v.quality_batch);
      if (v.seq !== "") payload.seq = Number(v.seq);

      /* 派工单必选校验（后端 mes/services.report_progress 的现行规则）：
         工单已有派工单而这里没选 → 后端一定 400。**在发出请求前就挡住**，
         否则用户白填一遍数量、还要读一段后端报错。
         注意 this.dlg.dispatchRequired 是 loadDispatchOptions 按"实际加载到的选项"
         算出来的，不是前端猜的 —— 工单真没有派工单时它才是 false。 */
      if (this.dlg.dispatchRequired && (v.dispatch === "" || v.dispatch === undefined ||
                                        v.dispatch === null)) {
        /* 第二道防线：正常路径由 validate() 拦住（更早、文案更清楚），
           这里保证"哪怕有人绕过校验直接调 saveReport"也不会把没派工单的
           报工发出去 —— 发生后端 400 时用户已经白填了一遍数量。
           抛出会被 submitDlg 的 catch 接住：顶部常驻提示 + 弹窗不关。 */
        throw new Error("请选择派工单 —— 这张工单已派工，产量要落到具体车间/机台，" +
                        "否则那张派工单的进度永远是 0");
      }
      /* 只在**真的选了**的时候才带 dispatch_id：工单没有派工单时是整批报工，
         此时带上一个空值反而会被后端当成非法派工单。 */
      if (v.dispatch !== "" && v.dispatch !== undefined && v.dispatch !== null) {
        payload.dispatch_id = Number(v.dispatch);
      }
      return await API.post(B + "/mes/work-orders/" + row.id + "/report/", payload,
                            { idem: this.dlg.idem });
    },

    async saveMove() {
      const row = this.dlg.row;
      const v = this.dlg.values;
      const payload = {
        material_code: row.material_code,
        material_name: row.material_name || "",
        location: Number(v.location),
        quantity: Number(v.quantity),
        batch_no: v.batch_no || "",
        workshop: row.workshop || "",
        operator: this.me.display_name || this.me.username || "",
        remark: v.remark || "",
      };
      return await API.post(
        B + "/wms/" + (this.dlg.kind === "in" ? "inbound" : "outbound"),
        payload, { idem: this.dlg.idem });
    },

    /* 完工补入库：只传库位 + 数量 + 备注（都可省），
       material_code / batch_no / workshop / ref_no 一律由后端从工单推导。 */
    async saveReceive() {
      const row = this.dlg.row;
      const v = this.dlg.values;
      const payload = { remark: v.remark || "" };
      if (v.location) payload.location = Number(v.location);
      if (v.qty !== "" && v.qty !== undefined && v.qty !== null) {
        payload.qty = Number(v.qty);
      }
      return await API.post(
        B + "/mes/work-orders/" + row.id + "/receive/",
        payload, { idem: this.dlg.idem });
    },

    /* 发货：qty 必填、库位必填（后端 400「请选择发货库位」）；
       跨批次 FIFO 由后端拆成多条流水，出参 movements 是数组。
       入参字段名是 location_id —— 后端优先读 location_id，
       早期前端只发 location，虽然后端做了兜底但语义不明确，这里对齐契约。 */
    async saveShip() {
      const row = this.dlg.row;
      const v = this.dlg.values;
      const payload = {
        qty: Number(v.qty),
        location_id: Number(v.location),
        operator: this.me.display_name || this.me.username || "",
        remark: v.remark || "",
      };
      return await API.post(B + "/om/orders/" + row.id + "/ship/",
                            payload, { idem: this.dlg.idem });
    },

    /* 销售订单转工单：机台字段用 machine_id（与后端 convert 契约一致，
       原先发的是 machine，后端 p.get("machine_id") 收不到，
       表现为"选了机台但工单还是没机台"——静默失败，最难查的一类 bug）。
       workshop 必须与所选机台同车间；不填机台就完全不传该键。 */
    async saveConvert() {
      const row = this.dlg.row;
      const v = this.dlg.values;
      /* 只发 plan_qty（+ 可选 remark）。**不要再拼 workshop / machine_id**：
         后端会对它们返回 400。这里不是"顺手删"，而是"删干净"——留一个空键
         都会被判成 legacy 字段（后端判的是 `is not None`，空串也算传了）。 */
      const payload = { plan_qty: Number(v.plan_qty) };
      if (v.production_plan) payload.production_plan = Number(v.production_plan);
      return await API.post(B + "/om/orders/" + row.id + "/convert/",
                            payload, { idem: this.dlg.idem });
    },

    /* 工单派工提交：{plans:[{workshop,machine_id?,team?,plan_qty}]}。
       后端批量接口，但前端这里一次只发单条 —— 多车间/多机台拆分交给
       调度员自己分多次派，防超派校验由后端事务统一把关。 */
    async saveDispatch() {
      const row = this.dlg.row;
      const v = this.dlg.values;
      const plan = { plan_qty: Number(v.plan_qty) };
      if (v.step_id !== "" && v.step_id !== undefined && v.step_id !== null) plan.step_id = Number(v.step_id);
      ["workshop", "team", "remark"].forEach((k) => {
        if (v[k] !== "" && v[k] !== undefined && v[k] !== null) plan[k] = v[k];
      });
      if (v.machine_id !== "" && v.machine_id !== undefined && v.machine_id !== null) {
        plan.machine_id = Number(v.machine_id);
      }
      return await API.post(B + "/mes/work-orders/" + row.id + "/dispatch/",
                            { plans: [plan] }, { idem: this.dlg.idem });
    },

    /* ---------- 后台管理内嵌 ---------- */
    /* refresh=true 时给 URL 追加时间戳强制重载。
       原来这里用的是"先把 src 摘成 about:blank 再挂回去"的技巧，两个问题：
         1) 会闪一下白；
         2) src 是 Alpine 的 :src 绑定，手动改 DOM 会被 Alpine 下一次响应式更新覆盖。
       改成换地址（加时间戳）最简单，也不跟绑定打架。 */
    loadAdmin(refresh, silent) {
      const p = this.adminPage;
      this.adminPath = ["后台管理",
                        ADMIN_TITLE_MAP[p] ? ADMIN_TITLE_MAP[p] : "自定义页面"];
      this.adminSrc = refresh ? p + (p.indexOf("?") >= 0 ? "&" : "?") + "_r=" + Date.now() : p;
      /* silent=true：只同步面包屑与 iframe 地址，**不**切换"宫格 / iframe"的显隐。
         loadView() 必须走 silent —— 用户从菜单点进「后台管理」时应该看到 5 张
         模块卡片（这就是它们存在的意义），而不是被直接丢进 /admin/ 的 iframe。
         之前两个用途共用一个函数，导致卡片首屏永远看不到，只剩返回按钮能到。 */
      if (!silent) this.adminOpen = true;
    },
    /* 模块卡片的进入按钮 / 折叠区里的链接都走这里 */
    adminGo(path) {
      if (!path) return;
      this.adminPage = path;
      this.loadAdmin();
    },
    /* 返回管理入口宫格（不销毁 iframe，只是收起来 —— 切回时秒开） */
    adminHome() {
      this.adminOpen = false;
      this.adminPath = ["后台管理"];
    },
    toggleAllAdmin() { this.showAllAdmin = !this.showAllAdmin; },

    /* ================= 工艺路线：工序列表 + 流程图（双视图） =================
       一条工艺路线有两种等价表达，用户按任务选：
         · 工序列表视图（默认）—— 改字段、排序、补备注，眼睛盯着数字用这个；
         · 流程图视图（X6）—— 看流转顺序、找质检关卡、给新同事讲工艺用这个。
       两者**共用同一份数据** canvas.steps：任何一侧改动都只改这份数据，
       然后重新拉 layout 重画。绝不允许出现"列表改了名字、图上还是旧名字"。 */

    canvas: {
      open: false, loading: false, saving: false,
      route: null, err: "", notice: "", degraded: false,
      /* noLib = X6 脚本没加载成功；noLayout = 库里没有布局数据 */
      noLib: false, noLayout: false,
      /* empty = 这条路线 0 道工序 —— 画布上要给"添加第一道"的引导，
         而不是一块空白（0 工序时后端返回的是 {nodes:[],edges:[]}） */
      empty: false,
      dirty: false, selId: "",
      /* insertAfterId = "点 + 在这道工序之后插入"的目标 id。
         表单打开时记下目标，保存成功后用它把新工序从末尾挪到目标后面
         （后端的新增接口只能追加到末尾，没有"插入到指定位置"的入参）。 */
      insertAfterId: "",
      /* genLayout = 这份布局是后端按 seq 自动生成的（用户还没手动编排过） */
      genLayout: false,
      /* view = "list"（工序列表，默认）| "graph"（流程图） */
      view: "list",
      /* 工序列表：两个视图唯一的数据源，按 seq 升序存放 */
      steps: [],
      /* steps 接口的错误原文（404 / 500 等）与降级提示分开：
         err 是"完全拿不到数据"，warn 是"拿到了但可能是旧的" */
      stepsErr: "", stepsWarn: "", stepsLoading: false,
      /* 工序顺序/名称变过 -> 回到流程图必须重拉 layout（后端会把 layout 置空） */
      layoutStale: false,
    },

    /* X6 实例与模型放进闭包 Map —— 同 charts 的理由：
       画布对象含大量循环引用，绝不能进 Alpine 响应式代理。 */
    _x6: {},

    x6Lib() {
      if (this._x6.graph) return this._x6.graph;
      const X = (typeof window !== "undefined") ? window.X6 : null;
      if (X && X.Graph) { this._x6.X = X; this._x6.graph = X; }
      return this._x6.graph;
    },

    /* 工艺路线列表行内「工序与流程图」：打开双视图浮层。
       默认落在工序列表视图 —— 多数任务是"改字段"而不是"看图"，
       让用户每次进来都要多点一下才能改数据是倒退。 */
    async openCanvas(row) {
      this.canvas = {
        open: true, loading: true, saving: false,
        route: { id: row.id, code: row.code, name: row.name,
                 version: row.version, product_name: row.product_name },
        err: "", notice: "", degraded: false,
        noLib: false, noLayout: false, empty: false,
        dirty: false, selId: "", insertAfterId: "", genLayout: false,
        view: "list",
        steps: [], stepsErr: "", stepsWarn: "", stepsLoading: false,
        layoutStale: false,
      };
      /* 工序清单是主数据，先拿它：拿不到就没有任何可显示的东西。
         路线详情里的 steps 只作为**兜底**（新接口未上线时不至于白屏）。 */
      await this.loadSteps(true);
      /* 路线详情只用于补全**表头**（版本号 / 产品名）。
         它失败而工序清单已拿到时**绝不报红条** ——
         数据是全的，只是表头少几个字，报错等于让车间用户以为
         "这条工艺路线打不开"，进而放弃编排。
         实测后端两个端点的车间可见性口径并不总一致：
         /routes/{id}/ 可能 404，而 /routes/{id}/steps/ 照样 200，
         这个组合一定会发生，所以必须容忍。 */
      try {
        const full = await API.get(B + "/mdm/routes/" + row.id + "/");
        this.canvas.route = Object.assign({}, this.canvas.route, full);
        if (!(this.canvas.steps || []).length && (full.steps || []).length) {
          this.canvas.steps = this.sortSteps(full.steps);
          this.canvas.stepsWarn = "工序接口暂不可用，当前显示路线详情中的工序";
        }
      } catch (e) {
        /* 两个接口都拿不到时才用详情接口的错，且**不能覆盖工序接口的错**：
           工序接口的报错才是用户要解决的那个（"工序服务不可用"），
           详情接口 404 只是"顺带也挂了"。覆盖掉的话用户会去查错方向。 */
        if (!(this.canvas.steps || []).length && !this.canvas.stepsErr) {
          this.canvas.stepsErr = this.failMsg(e) || "工艺路线加载失败";
        }
      }
      this.canvas.loading = false;
    },

    /* GET /routes/{id}/steps/ —— 工序清单（双视图唯一数据源）。
       失败必须给可见错误条并原文带出后端 detail，绝不白屏。 */
    async loadSteps(silent) {
      const id = this.canvas.route ? this.canvas.route.id : null;
      if (!id) return;
      if (!silent) this.canvas.stepsLoading = true;
      this.canvas.stepsErr = "";
      try {
        const d = await API.get(B + "/mdm/routes/" + id + "/steps/");
        /* 三种形状都认：裸数组 / 信封 items|results / {steps:[...]}。
           后端把工序内联在 {steps:[...]} 里也是常见做法，
           形状认不出来就当空 = 用户看到"这条路线没有工序"，比报错更难查。 */
        const list = Array.isArray(d) ? d
          : (d && Array.isArray(d.steps) ? d.steps : pickList(d).items);
        this.canvas.steps = this.sortSteps(list);
        this.canvas.stepsWarn = "";
      } catch (e) {
        this.canvas.stepsErr = this.failMsg(e) || "工序清单加载失败";
        /* 保留上一次拿到的 steps：报错时清空会让用户"手滑点一下就丢数据"，
           正确做法是显示旧数据 + 顶部错误条提示数据可能不是最新的。 */
        if (!silent) {
          this.toastMsg(this.canvas.stepsErr, "err");
        }
      } finally {
        this.canvas.stepsLoading = false;
      }
    },

    /* 工序永远按 seq 升序：列表的显示顺序、上移/下移、画布连线
       三者必须用**同一个**排序，否则"列表第 2 行"和"图上第 2 个"会打架。 */
    sortSteps(list) {
      return (list || []).slice().sort((a, b) => {
        const x = Number(a && a.seq), y = Number(b && b.seq);
        if (!isFinite(x) && !isFinite(y)) return 0;
        if (!isFinite(x)) return 1;
        if (!isFinite(y)) return -1;
        return x - y;
      });
    },

    /* ---------- 双视图切换 ---------- */
    /* 只有切到流程图时才真正拉 layout / 建图 —— 列表视图不需要画布，
       用户不点就不建，省一次请求也省一次 X6 初始化开销。 */
    async setCanvasView(v) {
      if (v !== "list" && v !== "graph") return;
      if (this.canvas.view === v) return;
      const prev = this.canvas.view;
      this.canvas.view = v;
      if (v !== "graph") return;
      /* 从列表切过来：工序可能刚被改过（顺序/名称），
         必须重拉 layout，否则图上还是旧连线 —— 这是双视图最容易出的错。
         注意 layoutStale 是**成功后才清**：先清再拉的话，拉取失败时
         脏标记已经没了，下一次切换就不会重试，图会一直停在旧数据上。 */
      if (prev === "list" || this.canvas.layoutStale) {
        await this.ensureGraph();
        this.canvas.layoutStale = false;
      }
    },
    /* 确保流程图可用：等 X6 脚本 -> 拉 layout -> 建图 */
    async ensureGraph() {
      await this.$nextTick();
      await this.waitX6(3000);
      this.canvas.noLib = !this.x6Lib();
      await this.buildCanvas();
    },


    waitX6(ms) {
      const self = this;
      const t0 = Date.now();
      return new Promise(function (res) {
        (function tick() {
          if (self.x6Lib() || (Date.now() - t0) > ms) return res();
          setTimeout(tick, 80);
        })();
      });
    },

    /* 关闭浮层前先确认未保存的布局改动。
       工序的增删改已经落库了（不走画布 dirty），但**节点位置**仍是本地改动，
       所以这里要问的是"画布布局要不要保存"，不能一概当已保存。 */
    async closeCanvas() {
      if (this.canvas.dirty &&
          !window.confirm("流程图布局有未保存的修改（节点位置/连线），确定关闭吗？\n" +
                          "工序本身的增删改已经保存，不受影响。")) return;
      this.disposeCanvas();
      this.canvas.open = false;
      /* 浮层里增删过工序 -> 列表上的「工序数」列已过期，
         必须重拉一次，否则用户看到的是进入浮层之前的数字，
         会以为"我明明加了工序，工序数怎么没变"。 */
      if (this.view === "routes") await this.loadList();
    },

    disposeCanvas() {
      /* 待落库的自动保存必须一起取消：图都销毁了再去 canvasContent()
         会拿到空节点集，把用户刚存好的布局改成 0 个节点。 */
      if (this._x6.saveTimer) {
        clearTimeout(this._x6.saveTimer);
        this._x6.saveTimer = null;
      }
      const g = this._x6.g;
      /* ⚠ 别写 `if (g && !g.isDisposed && !g.isDisposed())`。
         X6 2.x 的 Graph 只有 **getter `disposed`**，没有 `isDisposed()` 方法
         （`isDisposed()` 是 ECharts 的 API，这里曾经抄混了）。
         写成那样时 `!g.isDisposed` 是 `true`（undefined 取反），
         于是 `!g.isDisposed()` 一定抛 "g.isDisposed is not a function"，
         整个 disposeCanvas **一次都没成功过** —— 后果不是报错这么轻：
         `paintCanvas` 在旧图层还挂在容器里时又 new 了一个 Graph，
         两张图叠在同一个 #x6-host 上，删掉的工序"还在"、加的工序重复出现。
         实测：删掉一道工序后 canvas.steps 已经是 4 条，DOM 里仍有 5 张卡片。 */
      const disposed = !g ? true
        : (typeof g.isDisposed === "function" ? g.isDisposed() : !!g.disposed);
      if (g && !disposed) {
        try { g.dispose(); } catch (e) {}
      }
      this._x6.g = null;
    },

    /* 从 GET /layout/ 读布局；404 = 尚未保存过，走降级只读展示 */
    async buildCanvas() {
      const G = this.x6Lib();
      const route = this.canvas.route;
      if (!route) return;
      if (!G) {
        this.canvas.noLib = true;
        this.canvas.degraded = true;
        return;
      }
      let layout = null;
      let genLayout = false;
      try {
        const d = await API.get(B + "/mdm/routes/" + route.id + "/layout/");
        /* 三种形状都认：{nodes,edges} 顶层 / 藏在 layout 里 / 直接是数组。
           后端已把 nodes/edges 同时放顶层，但读法放宽一点更抗后端调整。 */
        if (Array.isArray(d)) layout = { nodes: d, edges: [] };
        else if (d && !Array.isArray(d)) {
          const src = (d.nodes || d.edges) ? d : (d.layout || null);
          if (src) layout = { nodes: src.nodes || [], edges: src.edges || [] };
          /* generated=true = 这份布局是后端按 seq 自动排的，用户没调过。
             必须如实告诉用户，否则一条笔直的链会被当成"已经编排好了"，
             没人再去拖动它 —— 而它其实只是默认值。 */
          genLayout = !!(d && d.generated);
        }
      } catch (e) {
        /* 404 / 接口未上线：一律降级，绝不白屏 */
        layout = null;
      }

      const steps = this.canvas.steps || [];
      /* 0 道工序：画布上什么都没有，用户会以为"功能坏了"。
         必须给一条明确的下一步动作（模板里的空态引导块），
         但**画布本身照建**（空图）：双击空白处新增这条通路要留着，
         否则用户连"点一下就加第一道"的机会都没有。 */
      this.canvas.empty = !steps.length;
      if (this.canvas.empty && !layout) layout = { nodes: [], edges: [] };
      if (!layout) {
        /* 降级：**只读列表 + 提示**。
           工序顺序来自 steps（后端保证），所以即便没有画布布局，
           用户依然能看到"这条路线有哪些工序、什么顺序"。 */
        this.canvas.noLayout = true;
        this.canvas.degraded = true;
        return;
      }
      this.canvas.noLayout = false;
      this.canvas.degraded = false;
      this.canvas.genLayout = genLayout;
      this.paintCanvas(layout, steps);
    },


    /* 把 layout 画到画布上。
       layout 只负责**坐标**，节点集合永远以 steps 为准 ——
       这样"layout 里只有一部分节点"（后端自动生成后工序又变过）也不会少画工序。

       ⚠ 调用方只允许 buildCanvas()（它内部会 zoomToFit 重设视野）。
         只改颜色 → rethemeCanvas()；只改属性 → refreshNodes()。
         这两个都不重建图，所以都不会动用户的平移/缩放。
         （曾经 setMode 也调这里，导致"切个明暗，视野就跳回去"，已改为 rethemeCanvas。） */
    paintCanvas(layout, steps) {
      const G = this.x6Lib();
      if (!G) return;
      this.disposeCanvas();
      const P = this.canvasTheme();
      /* 兜底清场：dispose 之后容器里理论上已经没有 X6 的节点了，
         但只要有**任何一次** dispose 失败（见 disposeCanvas 的注释），
         旧图就会留在原地并和新图叠在一起。
         这里把残留的 x6 根节点删掉，保证"一张容器只有一张图"。 */
      const host = document.getElementById("x6-host");
      try {
        if (host && host.querySelectorAll) {
          host.querySelectorAll(".x6-graph").forEach(function (n) {
            if (n.parentNode) n.parentNode.removeChild(n);
          });
        }
      } catch (e) {}
      const graph = new G.Graph({
        container: host,
        autoResize: true,
        /* 网格交给 .canvas-host 的 CSS 底纹画（明暗两套主题各调一次变量就够），
           X6 自己的网格关掉，否则两套网格叠在一起会出现摩尔纹。 */
        grid: { size: 16, visible: false },
        panning: { enabled: true, eventTypes: ["leftMouseDown"] },
        mousewheel: { enabled: true, zoomAtMousePosition: true, minScale: 0.3, maxScale: 2.5 },
        connecting: {
          allowBlank: false, allowLoop: false, allowMulti: false,
          /* ⚠ 这里原来写的是 `connectionPoint: { anchor: 0.5 }` —— 这是错的，
             而且**会静默毁掉整条连线**：X6 的 connectionPoint 只认
             `{name, args}` 或注册表里的名字（boundary / bbox / rect / anchor）。
             传 `{anchor: 0.5}` 时 registry 查不到名字，X6 在拼"你是不是想写…"
             的候选时自己抛 `Cannot read properties of undefined (reading 'length')`，
             EdgeView.render 整个中断 —— 结果就是**大部分连线根本不画、一个箭头都没有**。
             实测：4 道工序 3 条边，DOM 里只剩 1 条 `.x6-edge`、0 个 marker。
             不写就是默认的 "boundary"（连到节点边框），正是我们要的效果。 */
          snap: { radius: 40 },
          createEdge: () => this._x6.Edge && this._x6.Edge ? this._x6.Edge.new() : undefined,
        },
        highlighting: {
          magnetAvailable: { name: "stroke", args: { padding: 3, attrs: { strokeDasharray: "4 3" } } },
        },
      });
      this._x6.g = graph;
      this._x6.Edge = G.Edge;
      /* 卡片节点（HTML 形状）。库不支持时返回 ""，退回默认矩形 + 文字标签。 */
      const cardShape = this.ensureCardShape(G);

      /* ---------- 节点 ---------- */
      const list = (steps || []).slice()
        .sort((a, b) => (Number(a.seq) || 0) - (Number(b.seq) || 0));
      const posMap = {};
      ((layout && layout.nodes) || []).forEach((n) => {
        if (!n || n.id === undefined || n.id === null) return;
        posMap[String(n.id)] = n;
      });
      const drawn = [];
      list.forEach((s, i) => {
        const p = posMap[String(s.id)];
        const x = (p && isFinite(Number(p.x))) ? Number(p.x) : 60 + i * (NODE_W + GAP_X);
        const y = (p && isFinite(Number(p.y))) ? Number(p.y) : 120;
        const tone = this.nodeTone(s);
        const attrs = {
          /* body 在卡片形状里是**卡片的边框/底色**（HTML 内容画在它上面），
             在回退的默认矩形里就是矩形本身 —— 两种形状都能用同一份 attrs。 */
          body: { fill: tone.fill, stroke: tone.stroke,
                  strokeWidth: tone.strokeWidth, rx: 10, ry: 10 },
          /* label.text 保留（节点数据的可读快照：序号 + 名称 + 车间）。
             卡片形状另有 DOM 标题，所以用 display:none 藏掉这一层文字，
             否则会和卡片标题重影。 */
          label: { text: this.nodeLabel(s), fill: P.text, fontSize: 12.5 },
        };
        const cfg = {
          id: String(s.id), x: x, y: y,
          width: NODE_W, height: NODE_H,
          data: { step: this.stepData(s) },
          attrs: attrs,
        };
        if (cardShape) {
          cfg.shape = cardShape;
          attrs.label.display = "none";
        } else {
          /* 回退形状要保留出入端口，否则连线无处可挂 */
          cfg.ports = {
            groups: {
              in: { position: "left", attrs: { circle: { r: 4, fill: P.port, stroke: "none" } } },
              out: { position: "right", attrs: { circle: { r: 4, fill: P.port, stroke: "none" } } },
            },
            items: [{ id: "in", type: "in", group: "in" },
                    { id: "out", type: "out", group: "out" }],
          };
        }
        graph.addNode(cfg);
        drawn.push(String(s.id));
      });

      /* ---------- 连线 ---------- */
      const known = {};
      drawn.forEach((id) => { known[id] = true; });
      const seen = {};
      /* 连线统一走 edgeCfg()：**必须带方向箭头**（见 edgeCfg 的注释）。
         不挂 port：卡片形状没有端口，用 boundary 连接点把线接到节点边框，
         配合 orth 路由自然避开节点。 */
      const mkEdge = (e) => {
        const cfg = this.edgeCfg(P);
        if (!e) return cfg;
        cfg.source = { cell: String(e.source) };
        cfg.target = { cell: String(e.target) };
        if (e.id) cfg.id = String(e.id);
        if (e.label) cfg.labels = [{ attrs: { text: e.label, fill: P.text3 } }];
        return cfg;
      };
      const layoutEdges = (layout && layout.edges) || [];
      layoutEdges.forEach((e) => {
        if (!e || e.source === undefined || e.target === undefined) return;
        const a = String(e.source), b = String(e.target);
        if (!known[a] || !known[b] || a === b) return;
        if (seen[a + ">" + b]) return;
        seen[a + ">" + b] = true;
        graph.addEdge(mkEdge({ source: a, target: b, label: e.label }));
      });
      /* 兜底补链：**这不是可选项**。
         新路线（layout 为 null）和后端自动生成的布局都可能有缺口，
         没有这一步用户看到的就是"几个孤立的方块、一根箭头都没有"——
         正是用户报的那个 bug。凡相邻两道工序之间没有边就补一条。 */
      for (let i = 0; i < list.length - 1; i++) {
        const a = String(list[i].id), b = String(list[i + 1].id);
        if (a === b || seen[a + ">" + b]) continue;
        seen[a + ">" + b] = true;
        graph.addEdge(mkEdge({ source: a, target: b }));
      }

      /* ---------- 选中态 / 悬停态 ---------- */
      const findStep = (id) => (steps || []).find((s) => String(s.id) === String(id)) || null;
      const paintNode = (id, mode) => {
        const n = graph.getCellById(String(id));
        if (!n || typeof n.attr !== "function") return;
        const tone = this.nodeTone(findStep(id));
        const on = mode === "sel";
        const hot = mode === "hot";
        try {
          n.attr("body/stroke", (on || hot) ? P.accent : tone.stroke);
          n.attr("body/strokeWidth", on ? 2.5 : (hot ? 2 : tone.strokeWidth));
        } catch (e) {}
      };
      const repaintSelection = () => {
        drawn.forEach((id) => {
          paintNode(id, String(this.canvas.selId) === id ? "sel" : "");
        });
      };

      /* ---------- 直接编辑：双击 / F2 / 空白处新增 ----------
         双击节点 = 改这道工序的全部字段（走统一模态，和列表"编辑"完全一致）。
         只改名字会让"车间/工时/质检"在两个视图里各改各的，最后必然对不上。 */
      const canEdit = this.canWrite;
      graph.on("node:dblclick", (e) => {
        const id = (e && e.node && e.node.id) ? String(e.node.id) : "";
        this.canvas.selId = id;
        repaintSelection();
        if (!canEdit) { this.toastMsg("当前角色为只读，无法修改工序", "err"); return; }
        this.editStepById(id);
      });
      /* F2 = 编辑选中节点（工控机上没有鼠标时的键盘通路）。
         节点事件只在节点拿到焦点时才发，所以下面还有一层
         浮层级的 window 监听（onCanvasKey）兜底 ——
         "选中后按 F2 就能改名"这句话必须真的成立，不能只在
         节点恰好获得焦点时才成立。 */
      graph.on("node:keydown", (e) => {
        const ev = (e && (e.originalEvent || e.domEvent || e.event)) || e;
        if (ev && ev.key === "F2" && e && e.node) {
          if (ev.preventDefault) ev.preventDefault();
          this.canvas.selId = String(e.node.id);
          if (canEdit) this.editStepById(this.canvas.selId);
        }
      });
      /* 点空白 = 新增工序。落点就用鼠标位置，省得用户新增完再拖过去 */
      graph.on("blank:dblclick", (e) => {
        if (!canEdit) { this.toastMsg("当前角色为只读，无法新增工序", "err"); return; }
        const p = (e && (e.x !== undefined ? { x: e.x, y: e.y } : null)) ||
                  (e && e.data && { x: 0, y: 0 }) || { x: 0, y: 0 };
        this.openStepForm(null, { x: Math.round(p.x), y: Math.round(p.y) });
      });
      /* 拖动落库：node:moved 只在拖动结束时发一次，
         但程序化 position()（自动排版/明暗重画）也会触发，
         所以统一走 debounce 的 scheduleAutoSave，避免连点保存按钮前被覆盖。 */
      graph.on("node:moved", () => { this.canvas.dirty = true; this.scheduleAutoSave(); });
      graph.on("edge:connected", () => { this.canvas.dirty = true; this.scheduleAutoSave(); });
      graph.on("edge:removed", () => { this.canvas.dirty = true; this.scheduleAutoSave(); });
      graph.on("node:mouseenter", (e) => {
        const id = (e && e.node && e.node.id) ? String(e.node.id) : "";
        if (id && String(this.canvas.selId) !== id) paintNode(id, "hot");
      });
      graph.on("node:mouseleave", (e) => {
        const id = (e && e.node && e.node.id) ? String(e.node.id) : "";
        if (id) paintNode(id, String(this.canvas.selId) === id ? "sel" : "");
      });
      graph.on("node:click", (e) => {
        this.canvas.selId = (e && e.node && e.node.id) ? String(e.node.id) : "";
        repaintSelection();
      });
      /* 空白处点击 = 取消选中，配合右侧属性面板显示"未选中" */
      /* 卡片上的「+」「×」是真实 DOM 按钮（X6 每次重渲染都会重建它们），
         所以监听必须挂在宿主容器上做事件委托，绑一次就够。
         **必须排在 render 之前**：X6 2.x 的 Graph 在构造时就渲染了，
         没有 render() 方法（原来那行 `graph.render()` 每次都会抛
         "graph.render is not a function"，把它后面的代码全部打断）。 */
      this.bindCardEvents();
      /* 视野自适应：工序多了横向会超出视口，一进来就该看到整条链。
         zoomToFit 在 2.x 里是可选能力，加 typeof 兜底免得换版本就炸。
         再 centerContent 一次：zoomToFit 受 maxScale 限制（最多 1 倍）
         时内容会贴在上方，留一大片空白，看起来像"图没画完"。 */
      if (typeof graph.zoomToFit === "function") {
        try { graph.zoomToFit({ padding: 32, maxScale: 1 }); } catch (e) {}
      }
      if (typeof graph.centerContent === "function") {
        try { graph.centerContent(); } catch (e) {}
      }
      if (typeof graph.render === "function") {
        try { graph.render(); } catch (e) {}
      }
    },

    /* ---------- 卡片节点（X6 内置 HTML 形状） ----------
       为什么用 HTML 节点而不是纯 SVG attrs：
       卡片需要"悬停才出现的小按钮"、"序号徽标"、"质检小旗"，
       这些在 SVG 里要么画不出来（hover 态），要么点不中（没有 DOM 事件）。
       Shape.HTML 是 X6 2.x 内置的（CDN 那份 bundle 里 register('html')
       和 register('html-view') 都在），不需要新增任何依赖。 */
    ensureCardShape(G) {
      if (this._x6.cardShape !== undefined) return this._x6.cardShape;
      const H = (G && G.Shape && G.Shape.HTML) || null;
      if (!H || typeof H.register !== "function") {
        /* 旧版 X6 / 被裁剪的构建：回退默认矩形节点，功能不降级（只是不好看） */
        this._x6.cardShape = "";
        return "";
      }
      const self = this;
      try {
        H.register({
          shape: CARD_SHAPE,
          width: NODE_W, height: NODE_H,
          /* data 变了就重渲染卡片内容（改名/改工时后不用整幅重画） */
          effect: ["data"],
          html: function (cell) { return self.stepCardHtml(cell); },
        });
        this._x6.cardShape = CARD_SHAPE;
      } catch (e) {
        this._x6.cardShape = "";
      }
      return this._x6.cardShape;
    },

    /* 工序数据的纯对象快照。**必须快照**：canvas.steps 是 Alpine 的响应式
       代理，直接塞进 X6 会让 X6 的深拷贝把它展开成 Proxy 嵌套，
       改名时不触发重渲染（而且性能很差）。 */
    stepData(s) {
      const x = s || {};
      return {
        id: x.id, seq: x.seq, name: x.name || "",
        workshop_display: x.workshop_display || "",
        work_center: x.work_center || "",
        std_hours: (x.std_hours === undefined) ? null : x.std_hours,
        std_rate: (x.std_rate === undefined) ? null : x.std_rate,
        qc_required: !!x.qc_required,
        remark: x.remark || "",
      };
    },

    /* 「车间 · 工时」副标题 */
    stepSub(s) {
      const ws = (s && s.workshop_display) || "未指定车间";
      const h = (s && s.std_hours !== null && s.std_hours !== undefined && s.std_hours !== "")
        ? (String(s.std_hours) + " h") : "工时未定";
      return ws + " · " + h;
    },

    /* 卡片的 DOM。返回元素而不是 HTML 字符串：
       字符串要靠内联样式表达 hover，而 hover 只能用 CSS 做。 */
    stepCardHtml(cell) {
      const d = (cell && typeof cell.getData === "function" && cell.getData()) || {};
      const s = d.step || null;
      const id = (s && s.id !== undefined && s.id !== null) ? String(s.id) : "";
      const qc = !!(s && s.qc_required);
      const el = document.createElement("div");
      el.className = "mes-card" + (qc ? " is-qc" : "");
      el.setAttribute("data-step-id", id);

      const bar = document.createElement("i");
      bar.className = "mc-bar";
      el.appendChild(bar);

      const body = document.createElement("div");
      body.className = "mc-body";
      const seqNo = document.createElement("span");
      seqNo.className = "mc-seq";
      seqNo.textContent = (s && s.seq !== undefined && s.seq !== null)
        ? String(s.seq) : "?";
      const title = document.createElement("div");
      title.className = "mc-title";
      title.textContent = (s && s.name) || "未命名工序";
      const sub = document.createElement("div");
      sub.className = "mc-sub";
      sub.textContent = this.stepSub(s);
      body.appendChild(seqNo);
      const txt = document.createElement("div");
      txt.className = "mc-txt";
      txt.appendChild(title);
      txt.appendChild(sub);
      body.appendChild(txt);
      el.appendChild(body);

      if (qc) {
        const flag = document.createElement("span");
        flag.className = "mc-qc";
        flag.textContent = "质检";
        flag.title = "这道工序是质检关卡";
        el.appendChild(flag);
      }

      /* 卡片上**只留「+」**（在其后插入）：非破坏性、高频、需要就近操作。
         删除**不放卡片上** —— 操作条（工具栏 + 选中条）本来就有
         「删除选中的工序」且带完整禁用逻辑，两个删除入口等于两套确认流程
         永远要同步；而且 20px 的破坏性按钮在鼠标下同样会误触。
         谁想"让卡片更完整"而把「×」加回来，请先读这段：那不是补全，
         是加第二个入口。（smoke 里有一条否定断言专门挡这件事。） */
      if (this.canWrite && id) {
        el.className += " has-acts";
        const acts = document.createElement("div");
        acts.className = "mc-acts";
        acts.appendChild(this.mkCardBtn("add", id, "+", "在它后面插入一道工序"));
        el.appendChild(acts);
      }
      return el;
    },

    mkCardBtn(act, id, text, title) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "mc-btn " + act;
      /* data-act / data-id 是事件委托的唯一凭据（见 bindCardEvents） */
      b.setAttribute("data-act", act);
      b.setAttribute("data-id", id);
      b.title = title;
      b.setAttribute("aria-label", title);
      b.textContent = text;
      return b;
    },

    /* 卡片按钮的事件委托。挂在 #x6-host 上而不是按钮身上：
       卡片每次重渲染都会重建 DOM，绑在按钮上会全部失效。 */
    bindCardEvents() {
      const host = document.getElementById("x6-host");
      if (!host || host.__mesCardBound) return;
      host.__mesCardBound = true;
      const self = this;
      const pick = (t) => (t && typeof t.closest === "function") ? t.closest("[data-act]") : null;
      /* capture 阶段拦 mousedown：否则 X6 会把它当成"开始拖节点"，
         用户点 × 的时候节点跟着鼠标跑。 */
      host.addEventListener("mousedown", (e) => {
        if (pick(e.target)) { e.stopPropagation(); }
      }, true);
      host.addEventListener("dblclick", (e) => {
        /* 双击按钮不能同时触发"双击节点编辑"，否则一次双击开两个弹窗 */
        if (pick(e.target)) { e.stopPropagation(); }
      }, true);
      host.addEventListener("click", (e) => {
        const b = pick(e.target);
        if (!b) return;
        e.stopPropagation();
        if (e.preventDefault) e.preventDefault();
        const act = b.getAttribute("data-act");
        const id = b.getAttribute("data-id");
        /* 卡片上只有 add 一种动作。删除统一走操作条（removeNode），
           所以这里不再有 del 分支 —— 少一个入口就少一套要同步的确认流程。 */
        if (act === "add") self.insertStepAfter(id);
      });
    },

    /* 拖动 / 连线后自动落库。
       为什么必须自动存：用户的心智模型是"拖完就好了"，
       不会想到还要再点一次「保存布局」。以前 node:moved 只置 dirty，
       刷新一次位置就回到后端存的旧坐标 —— 用户会认为拖拽功能是假��。
       走的是既有 saveCanvas（PUT /layout/），不新增接口。 */
    scheduleAutoSave() {
      const self = this;
      if (this._x6.noAutoSave) return;
      if (this._x6.saveTimer) clearTimeout(this._x6.saveTimer);
      this._x6.saveTimer = setTimeout(function () {
        self._x6.saveTimer = null;
        if (!self.canvas.open || self.canvas.view !== "graph") return;
        if (self.canvas.saving) { self.scheduleAutoSave(); return; }
        Promise.resolve(self.saveCanvas(true)).catch(function () {});
      }, 700);
    },

    /* 节点集合变了（新增/删除/重排）→ **必须重画整幅图**。
       只改属性（改名/改工时/改质检）用 refreshNodes() 就够，
       但集合变化只更新属性的话会出现"加了工序图上没有、删了工序图上还在、
       重排后箭头还连着老顺序"—— 这正是双视图最容易出的错。
       buildCanvas 会重新 GET /layout/：后端在工序增删改序时已经把 layout
       置空，所以这次拿到的就是按新 seq 生成的新图。 */
    async rebuildGraph() {
      if (!this.canvas.open || this.canvas.view !== "graph") return;
      if (!this._x6.g) return;
      await this.buildCanvas();
      this.canvas.layoutStale = false;
    },

    /* 工序改了之后**就地刷新节点**（标题/车间/工时/质检标记），
       不等整页刷新也不重建整幅图 —— 重建会丢掉用户对好的视野和缩放。 */
    refreshNodes() {
      const g = this._x6.g;
      if (!g || typeof g.getCellById !== "function") return;
      (this.canvas.steps || []).forEach((s) => {
        const n = g.getCellById(String(s.id));
        if (!n) return;
        const tone = this.nodeTone(s);
        try {
          if (typeof n.attr === "function") {
            n.attr("body/fill", tone.fill);
            n.attr("body/stroke", tone.stroke);
            n.attr("body/strokeWidth", tone.strokeWidth);
            n.attr("label/text", this.nodeLabel(s));
          }
          /* setData 触发 change:data -> 卡片 effect 里含 data -> 重渲染 DOM */
          if (typeof n.setData === "function") n.setData({ step: this.stepData(s) });
        } catch (e) {}
      });
    },

    /* 明暗 / 配色切换：**只换色，不重建图**。
       卡片是 X6 的 HTML 节点、颜色全走 CSS 变量，切主题时自己就跟上了；
       真正要改的只有 X6 用「属性快照」画的那几处：节点边框/底色、连线颜色。
       逐格改 attrs 就够，代价是 O(节点数) 次属性写入。

       为什么不用 paintCanvas()：它会 dispose 整张图再新建 ——
       用户的平移/缩放/选中态全部丢失。纯视觉切换付这个代价没有道理。
       也正因为这里不重建，"什么时候该重置视野"这件事就只剩两档：
         · buildCanvas（首次进图 / 从列表切回 / 增删重排后）→ 重置；
         · rethemeCanvas / refreshNodes → 不重置。 */
    rethemeCanvas() {
      const g = this._x6.g;
      if (!g || typeof g.getCellById !== "function") return;
      const P = this.canvasTheme();
      (this.canvas.steps || []).forEach((s) => {
        const n = g.getCellById(String(s.id));
        if (!n) return;
        const tone = this.nodeTone(s);
        try {
          if (typeof n.attr === "function") {
            n.attr("body/fill", tone.fill);
            n.attr("body/stroke", tone.stroke);
            n.attr("body/strokeWidth", tone.strokeWidth);
            /* setData 让卡片 DOM 重渲染 —— 卡片里用的是 CSS 变量，
               理论上不重渲染也跟得上；但选中的描边高亮是行内属性，
               重渲染一次最省心（O(n)，不是重建整图）。 */
          }
          if (typeof n.setData === "function") n.setData({ step: this.stepData(s) });
        } catch (e) {}
      });
      if (typeof g.getEdges === "function") {
        g.getEdges().forEach((e) => {
          try {
            if (typeof e.attr === "function") e.attr("line/stroke", P.edge);
          } catch (x) {}
        });
      }
    },

    canvasTheme() {
      return {
        nodeBg: cssVar("--panel-2", "#0f172a"),
        nodeLine: cssVar("--line-strong", "#334155"),
        edge: cssVar("--accent", "#6366f1"),
        port: cssVar("--accent", "#6366f1"),
        text: cssVar("--text", "#e2e8f0"),
        text3: cssVar("--text-3", "#64748b"),
        /* 需质检节点的警示底色：取 --warn 的半透明版。
           半透明而不是纯色，是为了让上面的深色文字仍然可读；
           用纯橙底 + 黑字在明暗两套主题下都会有一版看不清。 */
        qcBg: hexA(cssVar("--warn", "#d97706"), 0.18) || "rgba(217,119,6,0.18)",
        qcLine: cssVar("--warn", "#d97706"),
        accent: cssVar("--accent", "#6366f1"),
      };
    },

    /* 连线的统一样式：**方向箭头是硬要求**。
       工序图的核心信息就是"谁先谁后"，没有箭头的连线只能靠
       读节点序号来推断，而序号在横向长图里极易看漏。

       ⚠ 箭头 marker 的名字必须是 X6 认识的那几个
       ------------------------------------------
       X6 2.x 的 marker 注册表只有：
           block / circle / circlePlus / classic / cross / diamond /
           ellipse / path （+ async）
       这里原来写的是 `name: "arrow"` —— 那是 **JointJS** 的叫法，
       X6 里根本没有这个名字。查不到 preset 时 X6 **不报错**，
       直接不生成 marker 元素，于是"边画出来了，但一根箭头都没有"，
       和用户报的现象完全一致（下载 @antv/x6@2.18.1/dist/index.js
       全文检索 "arrow" 命中 0 次可复核）。
       箭头用 block（实心三角）：在深色画布上比细线更好的可见性，
       尺寸也给足，缩到 0.5 倍仍然看得出方向。 */
    edgeCfg(P) {
      const T = P || this.canvasTheme();
      return {
        /* rounded + orth：正交路由保证连线不穿过节点，
           rounded 把直角磨圆，符合工业流程图惯例。 */
        connector: { name: "rounded", args: { radius: 12 } },
        router: { name: "orth", args: { padding: 18 } },
        /* 不写 connectionPoint：X6 默认 "boundary"（连到节点边框）。
           显式写 `{name:"boundary", args:{offset:4}}` 也可以，但没必要多一层
           可能写错的东西 —— 上面 connecting 里那个 `{anchor:0.5}` 就是这么翻车的。 */
        zIndex: 0,
        attrs: {
          line: {
            stroke: T.edge, strokeWidth: 2, strokeLinecap: "round",
            targetMarker: { name: "block", width: 13, height: 13, offset: 0 },
          },
        },
      };
    },

    /* 节点配色：需质检的工序用警示色系，让质检关卡在一眼扫过时就能定位。
       判据只用 qc_required 这一个字段，不看工序名 —— 靠名字匹配
       （含"检"字就变黄）会在工序叫"检验包装"时给出错误暗示。 */
    nodeTone(s) {
      const P = this.canvasTheme();
      if (s && s.qc_required) {
        return { fill: P.qcBg, stroke: P.qcLine, strokeWidth: 2 };
      }
      return { fill: P.nodeBg, stroke: P.nodeLine, strokeWidth: 1.5 };
    },

    /* 节点标题：**两行**，第一行是 "序号. 工序名"，第二行是车间。
       seq 必须在第一行且带分隔符：连成一条 10 道工序的长图时，
       用户是靠第一行的序号判断先后，光有名字看不出顺序。 */
    nodeLabel(s) {
      const nm = (s && (s.name || s.label)) || "未命名工序";
      const seq = s && s.seq !== undefined && s.seq !== null ? (s.seq + ". ") : "";
      const ws = s && s.workshop_display ? ("\n" + s.workshop_display) : "";
      return seq + nm + ws;
    },

    /* ---------- 画布侧操作条（选中节点后可用） ---------- */

    /* 当前选中的工序对象；选中的节点可能已被删除，这里要能安全返回 null */
    selStep() {
      const id = this.canvas.selId;
      if (!id) return null;
      return (this.canvas.steps || []).find((s) => String(s.id) === String(id)) || null;
    },    /* 选中项在工序序列里的下标：上移/下移按钮据此置灰
       （第一道不能上移、最后一道不能下移，置灰比点了没反应好）。 */
    selIndex() {
      const s = this.selStep();
      if (!s) return -1;
      return (this.canvas.steps || []).findIndex((x) => String(x.id) === String(s.id));
    },

    /* 浮层级键盘兜底：F2 = 编辑选中工序。
       必须判 view 与 open —— 不加判断的话，在模态表单里按 F2
       会去改画布节点，把用户正在填的表搞乱。 */
    onCanvasKey(e) {
      if (!this.canvas.open || this.canvas.view !== "graph") return;
      if (!e || e.key !== "F2") return;
      if (!this.canvas.selId) return;
      if (e.preventDefault) e.preventDefault();
      this.renameNode();
    },

    /* ---------- 工序增删改（列表视图与流程图视图共用） ---------- */

    /* 新增/编辑工序的表单。kind = "step"。
       preset 里的 x/y 只对"在画布空白处双击新增"有意义：
       工序先落库拿到真 id，布局由后端按 seq 生成，前端不强求坐标。 */
    openStepForm(row, preset) {
      if (!this.canWrite) {
        this.toastMsg("当前角色为只读，无法修改工序", "err");
        return;
      }
      const isNew = !row;
      const f = STEP_FIELDS.map((x) => {
        if (x.key === "workshop") {
          return Object.assign({}, x, { options: this.choices.workshops || [] });
        }
        if (x.key === "operation") {
          /* 空选项必须排在第一个且 value=""：工序类型允许不指定（历史数据就有），
             给一个选不掉的必填下拉会让编辑工时卡死在这。 */
          return Object.assign({}, x, { options: [{ value: "", label: "未指定（不扣料）" }]
            .concat((this.choices.operations || []).map((o) => ({
              value: String(o.value), label: o.label }))) });
        }
        /* 产出四列（2026-11-20 P0-2）：都给"不指定"空选项在首位。
           output_product 用 choices.products（含成品+半成品）；
           output_warehouse / default_machine 用 choices 里新下的两项。
           空选项 = 未配置，不等于"不入库"（不入库是 output_mode=none）。 */
        if (x.key === "output_mode") {
          return Object.assign({}, x, { options: this.choices.output_modes || [] });
        }
        if (x.key === "output_product") {
          return Object.assign({}, x, { options: [{ value: "", label: "未指定" }]
            .concat((this.choices.products || []).map((p) => ({
              value: String(p.value), label: p.label }))) });
        }
        if (x.key === "output_warehouse") {
          return Object.assign({}, x, { options: [{ value: "", label: "未配置" }]
            .concat((this.choices.warehouses || []).map((w) => ({
              value: String(w.value), label: w.label }))) });
        }
        if (x.key === "default_machine") {
          return Object.assign({}, x, { options: [{ value: "", label: "不绑（走车间机台池）" }]
            .concat((this.choices.machines || []).map((m) => ({
              value: String(m.value), label: m.label }))) });
        }
        return x;
      });
      const presetVals = isNew
        ? { name: "", operation: "", workshop: "", work_center: "", std_hours: "",
            std_rate: "", qc_required: "false", output_mode: "none",
            output_product: "", output_warehouse: "", default_machine: "", remark: "" }
        : {
            name: row.name || "",
            operation: row.operation ? String(row.operation) : "",
            workshop: row.workshop || "",
            work_center: row.work_center || "",
            std_hours: row.std_hours === null || row.std_hours === undefined
                        ? "" : String(row.std_hours),
            std_rate: row.std_rate === null || row.std_rate === undefined
                      ? "" : String(row.std_rate),
            qc_required: row.qc_required ? "true" : "false",
            output_mode: row.output_mode || "none",
            output_product: row.output_product ? String(row.output_product) : "",
            output_warehouse: row.output_warehouse ? String(row.output_warehouse) : "",
            default_machine: row.default_machine ? String(row.default_machine) : "",
            remark: row.remark || "",
          };
      this.openDlg("step", (isNew ? "新增工序 · " : "编辑工序 · ") +
                   (this.canvas.route ? this.canvas.route.code : ""),
                   f, presetVals, row || null, "step");
      /* 编辑已有工序时把变更记录拉进来（新增没有历史，清空即可）。
         不 await：弹窗先出来，日志后到 —— 让用户等一个只读区块才看到表单，
         是本末倒置。 */
      this.stepLog = { rows: [], loading: !isNew, err: "" };
      if (!isNew && row && row.id) this.loadStepChanges(row.id);
      this.dlg.hint = isNew
        ? "新增的工序会自动接在当前最后一道之后（第 " +
          ((this.canvas.steps || []).length + 1) + " 道）。若要插到中间，" +
          "保存后在列表里用「上移」调整顺序。"
        : "正在编辑第 " + (row.seq || "?") + " 道工序：" +
          (row.name || "") + "（保存后两个视图会同步刷新）";
    },

    /* 拉某道工序的变更记录（只读）。失败不阻塞表单：给一条错误文案即可 ——
       日志读不到不该妨碍"改工时"这件正事。 */
    async loadStepChanges(stepId) {
      const st = this.stepLog;
      st.loading = true; st.err = "";
      try {
        const d = await API.get(B + "/mdm/steps/" + stepId + "/changes/");
        st.rows = pickList(d).items;
      } catch (e) {
        st.err = this.failMsg(e) || "变更记录读取失败";
      } finally {
        st.loading = false;
      }
    },
    /* 日志里的值：编码要翻成中文，否则车间存的是 bag / print 这种码，
       看日志的人还得自己查一遍字典才知道改成了哪个车间。 */
    stepLogVal(field, v) {
      if (v === "" || v === null || v === undefined) return "（空）";
      if (field === "workshop") return this.choiceLabel("workshops", v);
      if (field === "qc_required") return v === "1" ? "是" : "否";
      return String(v);
    },

    openEquipDetail(row) {
      this.equipDlg = { open: true, row: row || null };
    },

    /* spec 的键是英文（load_kg/slots/levels…），详情页给人看必须翻中文。
       为什么不改后端存中文键：spec 要给模型渲染、要给将来的统计用，
       英文键是稳定标识；中文化只发生在展示层。
       未知键原样显示（漏翻译时能立刻看出来，而不是显示空白）。 */
    equipSpecLabel(k) {
      const M = {
        load_kg: "载重 (kg)", levels: "层数", slots: "货位数", aisles: "巷道数",
        depth: "深位", rows: "排数", cols: "列数", speed_mps: "速度 (m/s)",
        height_mm: "高度 (mm)", length_mm: "长 (mm)", width_mm: "宽 (mm)",
        box_w_mm: "箱宽 (mm)", box_h_mm: "箱高 (mm)",
        endurance_h: "续航 (h)", raw: "清单原文",
      };
      return M[k] || k;
    },
    /* 详情页的规格行：过滤掉空值，raw 放最后 */
    equipSpecRows(row) {
      const spec = (row && row.spec) || {};
      const keys = Object.keys(spec).filter((k) => k !== "raw"
        && spec[k] !== null && spec[k] !== "");
      keys.sort((a, b) => (a === "raw" ? 1 : 0) - (b === "raw" ? 1 : 0));
      const out = keys.map((k) => ({ k: this.equipSpecLabel(k), v: String(spec[k]) }));
      if (spec.raw) out.push({ k: "清单原文", v: String(spec.raw) });
      return out;
    },

    /* 画布上双击节点 -> 编辑该工序 */
    editStepById(id) {
      const s = (this.canvas.steps || []).find((x) => String(x.id) === String(id));
      if (!s) { this.toastMsg("该节点没有对应工序（可能已被删除）", "err"); return; }
      this.openStepForm(s);
    },

    /* 提交：POST 新增 / PATCH 修改。
       成功后必须重拉 steps 并把 layout 标记为过期 —— 后端在 seq/name
       变化后会把 layout 置空，下一次进流程图会拿到按新顺序生成的布局。

       空值发 null = "用户把这个格子清空了"
       -----------------------------------
       曾经这里发的是 ""/0（因为模型是 NOT NULL，DRF 会拒 null）。
       后端已在 ProcessStepSerializer.to_internal_value 里把 null 归一化成
       模型认的空值（_NULL_AS_EMPTY），所以原样发 null 是对的，而且语义更准：
       ""/0 无法区分"清空"和"真的填了 0"，null 可以。
       实测两种写法落库结果**完全一致**（workshop='' / std_hours=0.00 ...）。
       依赖：后端那个归一化。若将来它被去掉，这里要改回 ""/0，
       否则会退回"该字段不能为 null"的 400。 */
    async saveStep() {
      const row = this.dlg.row;
      const v = this.dlg.values;
      /* 数值字段：空 -> null（表示清空）；有值 -> Number（去掉 "" 与字符串两种形态） */
      const numOrNull = (x) =>
        (x === "" || x === null || x === undefined) ? null : Number(x);
      const body = {
        name: String(v.name || "").trim(),
        /* 工序类型：空串 → null（不指定）。**必须显式发 null** ——
           不发的话 PATCH 不会改它，用户"改成未指定"就会静默失败。 */
        operation: v.operation ? Number(v.operation) : null,
        workshop: v.workshop || null,
        work_center: String(v.work_center || "").trim() || null,
        std_hours: numOrNull(v.std_hours),
        std_rate: numOrNull(v.std_rate),
        qc_required: v.qc_required === "true" || v.qc_required === true,
        /* 产出四列（2026-11-20 P0-2）：空串→null（不指定/不配置）；
           output_mode 空则落 none（后端 _NULL_AS_EMPTY 兜底）。 */
        output_mode: v.output_mode || "none",
        output_product: v.output_product ? Number(v.output_product) : null,
        output_warehouse: v.output_warehouse ? Number(v.output_warehouse) : null,
        default_machine: v.default_machine ? Number(v.default_machine) : null,
        remark: String(v.remark || "").trim() || null,
      };
      const rid = this.canvas.route ? this.canvas.route.id : null;
      /* 记下"新增之前有哪些工序"：新增接口只能追加到末尾，
         要插到中间就得知道哪一个是**这次刚生出来的**（见下面的 insertAfterId）。 */
      const beforeIds = (this.canvas.steps || []).map((s) => String(s.id));
      const insertAfter = (row && row.id) ? "" : String(this.canvas.insertAfterId || "");
      if (row && row.id) {
        await API.patch(B + "/mdm/steps/" + row.id + "/", body, { idem: this.dlg.idem });
      } else {
        if (!rid) throw new Error("缺少工艺路线，无法新增工序");
        await API.post(B + "/mdm/routes/" + rid + "/steps/", body, { idem: this.dlg.idem });
      }
      this.canvas.insertAfterId = "";
      await this.loadSteps();
      /* 插入到指定位置：后端 POST 一律追加到末尾，所以这里再调一次 reorder
         把新工序挪到目标后面。**只在新工序真的被创建出来时才动**，
         否则会拿着一个不存在的 id 去 reorder，后端直接 400。 */
      let inserted = false;
      if (insertAfter) {
        const fresh = (this.canvas.steps || []).filter(
          (s) => beforeIds.indexOf(String(s.id)) < 0);
        if (fresh.length) {
          inserted = await this.reorderInsert(
            String(fresh[fresh.length - 1].id), insertAfter);
        }
      }
      /* 只在**工序名真的变了**时标 layoutStale，与后端 invalidate_layout
         的口径（仅 seq/name 变化才置空 layout）严格一致。
         若一律置空：用户改个标准工时 -> 切回流程图就重建一次 X6，
         代价是**平移/缩放位置被重置**（用户刚对好的视野没了）。
         新增/删除/重排则一定要置空 —— 那确实改变了节点集合。 */
      if (!row || row.name !== body.name || inserted) this.canvas.layoutStale = true;
      /* 标题/车间/工时改完必须**立刻**反映到节点上。
         等下次切视图才更新的效果是"我改完名字，图上还是旧名字"，
         用户会以为没保存成功。 */
      this.refreshNodes();
      /* 新增（含"在其后插入"）改变了节点集合，图必须重建 */
      if (!row) await this.rebuildGraph();
      return { message: row
        ? ("工序「" + body.name + "」已更新")
        : (inserted ? ("已在第 " + (this._insertSeq || "?") + " 道后插入工序「" +
                       body.name + "」")
                    : ("已新增工序「" + body.name + "」")) };
    },

    /* 把 newId 插到 targetId 之后：提交完整有序 id 列表，
       与上移/下移走同一个 reorder 接口（顺序的唯一真值仍在后端）。 */
    async reorderInsert(newId, targetId) {
      const ids = (this.canvas.steps || [])
        .map((s) => String(s.id))
        .filter((id) => id !== String(newId));
      const ti = ids.findIndex((id) => id === String(targetId));
      if (ti < 0) return false;
      /* 目标工序原来的 seq 之后就是新工序的位置 —— 提示文案要用到 */
      const target = (this.canvas.steps || []).find((s) => String(s.id) === String(targetId));
      this._insertSeq = target ? (Number(target.seq) || ti + 1) : ti + 1;
      ids.splice(ti + 1, 0, String(newId));
      this.canvas.saving = true;
      try {
        const r = await API.post(
          B + "/mdm/routes/" + (this.canvas.route ? this.canvas.route.id : "") +
          "/steps/reorder/", { ordered_ids: ids }, { idem: idemKey("reorder-step") });
        const back = Array.isArray(r) ? r
          : (r && Array.isArray(r.steps) ? r.steps : null);
        if (back && back.length) this.canvas.steps = this.sortSteps(back);
        else await this.loadSteps();
        this.canvas.selId = String(newId);
        this.canvas.notice = "工序顺序已更新为：" +
          this.canvas.steps.map((s) => s.name).join(" → ");
        return true;
      } catch (e) {
        /* 插到中间失败不影响工序本身（它已经在末尾存好了），
           所以只提示顺序没调成，不要报成"新增失败"。 */
        const msg = this.failMsg(e) || "调整工序顺序失败";
        await this.loadSteps();
        this.toastMsg(msg + "（工序已新增在最后一道，请手动上移）", "warn");
        return false;
      } finally {
        this.canvas.saving = false;
      }
    },

    /* 上移 / 下移：调 reorder 接口提交**完整的有序 id 列表**。
       不做本地乐观更新 —— 顺序错了会直接影响报工口径，
       必须以后端返回的 seq 为准。 */
    async moveStep(step, dir) {
      if (!step || !step.id) {
        this.toastMsg("请先选中一道工序", "err");
        return;
      }
      if (!this.canWrite) {
        this.toastMsg("当前角色为只读，无法调整工序顺序", "err");
        return;
      }
      const list = this.canvas.steps || [];
      const i = list.findIndex((s) => String(s.id) === String(step.id));
      const j = i + dir;
      /* 首尾越界：直接返回，不发请求（后端会 400，白白弹一个错误） */
      if (i < 0 || j < 0 || j >= list.length) return;
      const ids = list.map((s) => s.id);
      const tmp = ids[i]; ids[i] = ids[j]; ids[j] = tmp;
      this.canvas.saving = true;
      try {
        const r = await API.post(
          B + "/mdm/routes/" + (this.canvas.route ? this.canvas.route.id : "") +
          "/steps/reorder/", { ordered_ids: ids }, { idem: idemKey("reorder-step") });
        /* 后端返回重排后的工序列表，直接采信（它是 seq 的唯一真值来源） */
        const back = Array.isArray(r) ? r
          : (r && Array.isArray(r.steps) ? r.steps : null);
        if (back && back.length) {
          this.canvas.steps = this.sortSteps(back);
        } else {
          await this.loadSteps();
        }
        /* 顺序变了 -> 布局置空，回到流程图必须重画 */
        this.canvas.layoutStale = true;
        this.canvas.notice = "工序顺序已更新为：" +
          this.canvas.steps.map((s) => s.name).join(" → ");
        this.canvas.selId = String(step.id);
        /* 顺序变了但没重画的话，箭头仍连着老顺序 —— 图会"看起来能用但是错的"，
           比空白更糟（后端 invalidate_layout 的注释也是这个口径）。 */
        await this.rebuildGraph();
      } catch (e) {
        /* reorder 的 400 是业务校验（长度不符/集合不一致），
           后端给的中文原因必须原文展示，不要自己改写成通用文案。
           注意顺序：loadSteps() 开头会把 stepsErr 清空（那是"重新拉"的语义），
           所以必须**先取文案、重拉、再写回**，否则错误信息会被自己擦掉 ——
           用户只看到"顺序没变"，完全不知道为什么。 */
        const msg = this.failMsg(e) || "工序顺序调整失败";
        await this.loadSteps();
        this.canvas.stepsErr = msg;
        this.toastMsg(msg, "err");
      } finally {
        this.canvas.saving = false;
      }
    },

    /* 删除后把剩余工序的 seq 压成 1..N。
       为什么需要这一步：后端的 DELETE /mdm/steps/{pk}/ 只删那一行，
       **不会把后面的 seq 前移**。删掉中间某道工序后序号就变成 1,3,4,5 ——
       而"序号决定工艺流转先后"是全站的读法：
         · 工序列表的序号列出现空档，用户会以为"还有一道没显示出来"；
         · 流程图按 seq 排序，空档本身不影响画图，但和列表对不上时最难解释。
       走的是同一个 reorder 接口（提交完整有序 id 列表，后端重排成 1..N），
       不新增任何后端契约。失败就静默保留空档，不阻断删除这件事本身。

       分界线（改之前先读）：后端 DELETE 不重排 seq 是**有意的** ——
       批量 / 用户主动重排必须走 reorder 的 DAG 校验，DELETE 里顺手改 seq
       等于绕过校验。所以：
         · **单条删除后的序号整理由前端补**（就是本函数）；
         · 凡是"用户明确重排"的场景（拖拽、在其后插入、上移/下移、批量）
           仍必须调后端 reorder（moveStep / reorderInsert 都是直接打 reorder），
           不许改走这里 —— 那样会跳过 DAG 校验。 */
    async renumberSteps() {
      const list = this.canvas.steps || [];
      if (!list.length) return false;
      const hasGap = list.some((s, i) => Number(s.seq) !== i + 1);
      if (!hasGap) return false;
      try {
        const r = await API.post(
          B + "/mdm/routes/" + (this.canvas.route ? this.canvas.route.id : "") +
          "/steps/reorder/",
          { ordered_ids: list.map((s) => s.id) },
          { idem: idemKey("reorder-step") });
        const back = Array.isArray(r) ? r
          : (r && Array.isArray(r.steps) ? r.steps : null);
        if (back && back.length) this.canvas.steps = this.sortSteps(back);
        return true;
      } catch (e) {
        return false;
      }
    },

    /* 删除：工业系统里误删工序的代价很高（报工口径、排产顺序全变），
       所以必须二次确认，并把影响说清楚。

       为什么从 window.confirm 换成 askConfirm
       --------------------------------------
       window.confirm 是浏览器原生框：深色主题下是一块刺眼的白底、
       文案不能排版、"不可撤销"这种关键警告淹没在一段灰字里，
       而且它会**阻塞主线程**（工控机上点一下整页卡住）。
       askConfirm 是全站统一的确认弹窗，标题/正文/按钮文案都可控，
       和"完工""入库"这些终态动作观感一致。
       注意：delStep 现在只负责**弹确认**，真正的删除在 _deleteStep 里，
       由确认按钮的回调触发 —— 所以它是同步返回的。 */
    delStep(step) {
      /* 防御：step 可能为 null（选中态在重拉数据后失效）。
         这些方法都能被 X6 事件直接触达，不能假设调用方一定检查过 ——
         一个 TypeError 会连带把整个 Alpine 响应式链打断，页面白屏。 */
      if (!step || !step.id) {
        this.toastMsg("请先选中一道工序", "err");
        return;
      }
      if (!this.canWrite) {
        this.toastMsg("当前角色为只读，无法删除工序", "err");
        return;
      }
      this.confirmDeleteStep(step);
    },

    /* 画布节点上的「×」：同样的确认，入口是节点 id 而不是工序对象 */
    /* 删除工序的二次确认。文案必须点明三件事：
       删的是哪一道、会影响什么、不可撤销。 */
    confirmDeleteStep(step) {
      const self = this;
      const name = step.name || "";
      this.askConfirm({
        title: "删除工序",
        text: "确定删除工序「" + name + "」（第 " + (step.seq || "?") + " 道）吗？\n\n" +
              "· 该路线的工序数 -1，它后面所有工序的序号会前移一位\n" +
              "· 流程图上这一关和它的连线会一起消失\n" +
              "· 已按此工序报工的历史记录不受影响\n\n" +
              "此操作不可撤销。",
        okText: "确认删除",
        run: function () { return self._deleteStep(step); },
      });
    },

    /* 真正的删除（已经被确认过了，这里不再问第二遍） */
    async _deleteStep(step) {
      if (!step || !step.id) return;
      const name = step.name || "";
      this.canvas.saving = true;
      try {
        await API.del(B + "/mdm/steps/" + step.id + "/");
        this.canvas.selId = "";
        await this.loadSteps();
        /* 删掉中间某道后序号会留下空档（后端不自动前移），压成 1..N */
        await this.renumberSteps();
        this.canvas.layoutStale = true;
        this.canvas.notice = "已删除工序「" + name + "」";
        /* 节点必须立刻消失，否则用户会以为没删掉 */
        await this.rebuildGraph();
      } catch (e) {
        this.canvas.stepsErr = this.failMsg(e) || "删除工序失败";
        this.toastMsg(this.canvas.stepsErr, "err");
      } finally {
        this.canvas.saving = false;
      }
    },

    /* 画布空白处新增：走同一个表单，落库后由后端生成布局 */
    addNode() {
      this.canvas.insertAfterId = "";
      this.openStepForm(null);
    },
    /* 节点右上角的「+」：**在这道工序之后**插入一道新工序。
       后端的新增接口只会追加到末尾，所以要记下目标 id，
       保存成功后再用 reorder 把它挪到目标后面（见 saveStep）。
       不另写一套表单 —— 复用的还是 openStepForm。 */
    insertStepAfter(id) {
      if (!this.canWrite) {
        this.toastMsg("当前角色为只读，无法新增工序", "err");
        return;
      }
      const s = (this.canvas.steps || []).find((x) => String(x.id) === String(id));
      if (!s) { this.toastMsg("该节点没有对应工序（可能已被删除）", "err"); return; }
      this.canvas.insertAfterId = String(s.id);
      this.openStepForm(null);
      this.dlg.hint = "新工序会插到第 " + (s.seq || "?") + " 道「" + (s.name || "") +
        "」之后，它和后面所有工序的序号会自动重排。";
    },
    /* 选中节点的编辑 / 上移 / 下移 / 删除（浮动操作条与工具栏共用） */
    renameNode() {
      if (!this.canvas.selId) {
        this.toastMsg("请先在流程图上选中一道工序", "err");
        return;
      }
      this.editStepById(this.canvas.selId);
    },
    /* 画布上的删除 = 删工序（不是只删节点）。
       旧实现只删画布节点、保存时才同步，导致"图上没了、列表还在"，
       两个视图数据不一致 —— 现在统一走工序删除接口。 */
    removeNode() {
      const s = this.selStep();
      if (!s) {
        this.toastMsg("请先在流程图上选中一道工序", "err");
        return;
      }
      return this.delStep(s);
    },
    moveSelStep(dir) {
      const s = this.selStep();
      if (!s) {
        this.toastMsg("请先在流程图上选中一道工序", "err");
        return;
      }
      return this.moveStep(s, dir);
    },

    canvasContent() {
      const g = this._x6.g;
      if (!g) return { nodes: [], edges: [] };
      const nodes = [];
      const edges = [];
      const sel = g.getNodes();
      sel.forEach((n) => {
        const p = n.getPosition();
        nodes.push({ id: String(n.id), x: Math.round(p.x), y: Math.round(p.y) });
      });
      g.getEdges().forEach((e) => {
        const s = e.getSource(), t = e.getTarget();
        if (!s || !t || s.cell === undefined || t.cell === undefined) return;
        edges.push({ source: String(s.cell), target: String(t.cell),
                     sourcePort: String(s.port || "out"), targetPort: String(t.port || "in") });
      });
      return { nodes: nodes, edges: edges };
    },

    /* 保存：PUT /layout/。带节点名称时后端按 id 更新工序名。
       silent = 自动保存（拖动松手后触发）：不刷"已保存"提示条，
       否则用户每拖一次屏上就闪一条绿条，比不提示还烦；
       但**失败必须报**（canvas.err 红条），不能让用户以为位置存住了。 */
    async saveCanvas(silent) {
      const g = this._x6.g;
      if (!g) return;
      this.canvas.saving = true;
      this.canvas.err = "";
      try {
        const content = this.canvasContent();
        const names = {};
        /* 工序名以 canvas.steps 为准（列表视图改过的名字在这里），
           不再读 route.steps —— 那是进浮层时的旧快照。 */
        (this.canvas.steps || []).forEach((s) => { names[String(s.id)] = s.name; });
        await API.put(B + "/mdm/routes/" + this.canvas.route.id + "/layout/",
                      { nodes: content.nodes, edges: content.edges, names: names });
        this.canvas.dirty = false;
        if (!silent) {
          this.canvas.notice = "画布布局已保存（" + content.nodes.length + " 个节点 / " +
                               content.edges.length + " 条连线）";
        }
      } catch (e) {
        this.canvas.err = this.failMsg(e) || "画布布局保存失败";
      } finally {
        this.canvas.saving = false;
      }
    },

    /* 自动排版：按 seq 顺序横向重排，用于"我拖乱了想恢复" */
    autoLayout() {
      const g = this._x6.g;
      const steps = (this.canvas.steps || [])
        .slice().sort((a, b) => (a.seq || 0) - (b.seq || 0));
      if (!g) return;
      g.getNodes().forEach((n) => {
        const idx = steps.findIndex((s) => String(s.id) === String(n.id));
        n.position(idx < 0 ? 60 : 60 + idx * (NODE_W + GAP_X), 120);
      });
      this.canvas.dirty = true;
      this.canvas.notice = "已按工序顺序重新排版（还要落库，正在自动保存…）";
      /* 自动排版也是一次位置变更，和手动拖动一视同仁地落库 ——
         否则"排好了、刷新又乱了"会显得这个按钮是坏的。 */
      this.scheduleAutoSave();
    },

    /* 降级只读视图用的工序顺序列表（与列表视图同源，保证顺序一致） */
    canvasStepList() {
      return this.sortSteps(this.canvas.steps || []);
    },

    /* ---------- 明暗模式：light / dark / auto ---------- */
    setMode(mode) {
      try { localStorage.setItem("mesMode", mode); } catch (_) {}
      this.applyMode(mode);
      /* 明暗切换后 CSS 变量变了，图表 / 画布要重新取色。
         ECharts 与 X6 都不会自动跟随 CSS 变量，不重绘就会
         "深色页面 + 浅色图表" 这种明显错色。 */
      this.$nextTick(() => {
        this.rethemeCharts();
        /* 画布：**只换色，不重画**。
           以前这里是 paintCanvas()，它会 dispose 整张图再新建，
           用户的平移/缩放/选中态全部丢失 —— 纯视觉切换不该付这个代价。
           卡片是 X6 的 HTML 节点、颜色走 CSS 变量，本来就跟得上；
           真正需要改的只有 X6 画的几处快照（节点边框/底色、连线颜色）。 */
        this.rethemeCanvas();
      });

      this.bindSystemTheme();
    },

    bindSystemTheme() {
      if (this._mql) return;
      this._mql = window.matchMedia("(prefers-color-scheme: dark)");
      this._mql.addEventListener("change", () => {
        if (this.modeName === "auto") {
          this.applyMode("auto");
          this.rethemeCharts();
          this.rethemeCanvas();
        }
      });
    },

    /* ---------- 配色 ---------- */
    setPalette(id) {
      this.pal = id;
      try { localStorage.setItem("mesAccent", id); } catch (e) { /* 隐私模式忽略 */ }
      document.documentElement.setAttribute("data-accent", id);
      this.$nextTick(() => { this.rethemeCharts(); this.rethemeCanvas(); });
      /* 图表颜色是画进 canvas 的像素、不是 CSS，切配色必须重绘，
         否则会出现"卡片变色了、折线还是旧色"。切配色是低频操作，重拉一次可接受。 */
      if (this.view === "home" && typeof this.loadCharts === "function") {
        const tick = this.$nextTick || ((fn) => setTimeout(fn, 0));
        tick(() => { this.loadCharts(); });
      }
    },

    applyMode(mode) {
      const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
      const dark = mode === "dark" ? true : (mode === "auto" ? prefersDark : false);
      document.documentElement.classList.toggle("dark", dark);
      /* 工具栏那个日/夜按钮的图标靠这个字段（响应式），
         不靠各自的副本 —— 见 mesApp() 里 modeDark 的注释。 */
      this.modeDark = dark;
      /* 原始模式也记下来：调色板里的「跟随系统」按钮要靠它判断选中态，
         auto 模式下光看 modeDark 是分不出"手动深色"和"跟随系统且系统是深色"的。 */
      this.modeName = mode;
      this.syncFrame((w, d) => {
        d.documentElement.classList.toggle("dark", dark);
        try { w.localStorage.setItem("unfoldTheme", dark ? "dark" : "light"); } catch (e) {}
      });
      /* ⚠ 主题切换后必须重画图表（2026-10-21 修）。
         ECharts 的底色/轴线/文字色是**画进 canvas 的像素**，不是 CSS ——
         只切 html.dark 的话，日间模式下图表区还留着夜间的深色底，
         看起来就是"白卡片里嵌了一块黑图"。
         这里重新拉一次图表数据（切主题是低频操作，多一次请求可接受），
         顺便让图表按新的 CSS 变量重新取色。 */
      if (this.view === "home" && typeof this.loadCharts === "function") {
        const tick = this.$nextTick || ((fn) => setTimeout(fn, 0));
        tick(() => { this.loadCharts(); });
      }
    },


    syncFrame(fn) {
      const f = document.querySelector(".admin-frame");
      if (f === null) return;
      if (f.contentWindow === null) return;
      if (f.contentDocument === null) return;
      try { fn(f.contentWindow, f.contentDocument); } catch (e) { /* 跨域忽略 */ }
    },

    toastMsg(msg, type) {
      this.toast = { show: true, msg: msg, type: type || "ok" };
      clearTimeout(this._tt);
      this._tt = setTimeout(() => { this.toast.show = false; }, 2600);
    },

    /* ---------- 模板辅助 ---------- */
    fmt, num, badgeCls, boolText, fmtDT,
    /* 图表定义（模板用 x-for 渲染容器，避免 4 段重复 HTML） */
    chartDefs: CHART_DEFS,
    /* 入库状态文案/配色（复用全屏表格的语义色口径） */
    receiptText, receiptCls,
    /* 单元格 class：数量类右对齐 + 等宽数字（tabular-nums） */
    cellCls(c, row) {
      const v = row ? row[c.prop] : null;
      let s = c.align === "r" ? "r" : "";
      if (c.align === "r" && isNumLike(v)) s += " num";
      /* tight：短内容列（状态徽标 / 百分比 / 班组）压到**内容最小宽度**。
         实现是 CSS `.tbl .tight { width:1%; white-space:nowrap }` ——
         `width:1%` 是表格布局里让列"尽量窄"的标准写法（百分比小到浏览器
         只会给内容宽度），配合 nowrap 保证表头不断行。
         为什么需要它：工单页 14 个数据列 + 选择列 + twisty + 操作列，
         在 1440/1600 屏下总宽超容器 → 底部出横向滚动条。让短列只占自己
         需要的那点宽度，把省下来的空间全给"产品名/工单号"这类长列，
         就不必滚动（用户原话：目标就是下部不出现滚动条）。 */
      if (c.tight) s += " tight";
      /* negativeDanger：负数要标红（目前只有「剩余派单量」用）。
         为什么用数值判而不是配色规则表：这一列的语义就是"不能为负"，
         为负即超派 —— 是必须人工处理的异常，不是"数值偏小"。
         比写一串 if 更稳；也避免把"完工 0"这种正常值染红。 */
      if (c.negativeDanger && isNumLike(v) && Number(v) < 0) s += " neg";
      return s;
    },
    /* 该单元格是不是可点的追溯链接。
       返回链接目标单据号；不是链接（或没值）返回 null。
       判定逻辑集中在这里，模板只管 x-show，避免各页面各写一套。 */
    linkNo(c, row) {
      if (!c || !c.link || !row) return null;
      const no = row[c.link.no_prop || c.prop];
      if (no === null || no === undefined || no === "") return null;
      return String(no);
    },
    /* 单元格链接的**唯一分发点**（2026-10-27）。
       列上 `link.action` 有值 → 交给 rowAct 执行那个动作
       （detail 打开物料档案 / canvas 打开工序与流程图）；
       没有 action → 老行为，打开该单据的追溯抽屉（关联业务单据）。

       ⚠ 原来的 `bomLines`（BOM 编号 → 单明细浮层）已随 BOM 维护页改成
       分栏布局而**退役**：行明细现在就在页面右栏，不再需要浮层入口。
       留着一个没人调的 action 名，下一个人会以为它还能用。

       为什么必须只有一个分发点：模板里有两处表格（主表 + 画布里的子表）
       各写了一个 @click，两边各写一套判据必然有一天不一致 ——
       而"某个页面的编码点了没反应"这种毛病，排查成本高、现象又不明显。 */
    cellLink(c, row, trigger) {
      const lk = (c && c.link) || null;
      if (!lk) return;
      if (lk.action === "issue_detail") { this.openIssueDetail(row, trigger); return; }
      if (lk.action === "inventory_detail") { this.openInventoryDetail(row, trigger); return; }
      if (lk.action) { this.rowAct(lk.action, row); return; }
      this.openTrace(lk.doc_type, this.linkNo(c, row), lk.soft, lk.stage);
    },
    /* 枚举码 → 中文名（选项来自 choices）。
       找不到就把码原样返回：**宁可显示 `flexo`，也不显示空白** ——
       空白会被读成"没派工/没这个字段"，而事实是"有值、只是这张表没翻译"。 */
    choiceLabel(key, code) {
      const arr = (this.choices && this.choices[key]) || [];
      const hit = arr.find((o) => String(o.value) === String(code));
      return hit ? (hit.label || String(code)) : String(code === null || code === undefined ? "" : code);
    },
    cellText(row, c) {
      const v = row[c.prop];
      /* 机台：空值是「未指派」（有语义的一句话），不是空串 ——
         空串在表格里看起来像"这一列不适用"，而实际是"缺配置、开不了工"。 */
      if (c.type === "machine") return v ? String(v) : "未指派";
      if (c.type === "datetime") return fmtDT(v);
      if (c.type === "date") return fmtDate(v);
      if (c.type === "bool") {
        /* 个别布尔列的语义不是"启用/停用"（如字典的"系统内置"），
           列上写 labels: ["是","否"] 就能覆盖默认文案 —— 换个文案不必改模板，
           也不必为它新造一种单元格类型。 */
        if (c.labels && c.labels.length >= 2) {
          if (v === null || v === undefined) return "—";
          return v ? c.labels[0] : c.labels[1];
        }
        return boolText(v);
      }
      if (c.type === "receipt") {
        const status = Object.prototype.hasOwnProperty.call(row, "receipt_status") ? row.receipt_status :
          (v === true ? "full" : (v === false ? "none" : null));
        return status == null ? "范围不足" : receiptText(status);
      }
      /* 数组字段（角色 / 授权车间 / 角色清单 / 权限列表）：用顿号连成一格。
         为什么不渲染成多个徽标：模板只认 badge/bool/receipt/progress 四种特殊
         单元格，多一种就得改模板；而"生产主管、车间主任"连在一起已经够读。
         空数组必须显示"—"而不是空串 —— 空单元格会被当成"没加载出来"。
         （原 `type: "workshops"` 分支已随「派工车间」列移除：
         那是唯一的使用方，留着只会让人以为还有列在用。） */
      if (Array.isArray(v)) return v.length ? v.join("、") : "—";
      if (v === null || v === undefined || v === "") return "—";
      if (c.align === "r" && isNumLike(v)) {
        /* decimals：**固定**小数位（3.4 → 3.40）。金额/单价列用。
           为什么不直接改 fmtNum：它对所有数字列都生效，而"最多 2 位"对数量类
           更合适 —— 数量显示 12.00 是噪声，价格显示 3.4 才是噪声。
           两个诉求相反，所以用列级开关分开。 */
        if (c.decimals != null) return Number(v).toFixed(c.decimals) + (c.suffix || "");
        return fmtNum(v) + (c.suffix || "");
      }
      return String(v);
    },
    /* receipt 类型单元格的徽标色 */
    cellBadge(c, row) {
      if (c.prop === "bom_status_display") return ["missing", "empty"].includes(row.bom_status) ? "warn" : "mute";
      if (c.type === "machine") return row.machine_code ? "badge mute" : "badge err";
      if (c.type === "receipt") {
        const status = Object.prototype.hasOwnProperty.call(row, "receipt_status") ? row.receipt_status :
          (row[c.prop] === true ? "full" : (row[c.prop] === false ? "none" : null));
        return receiptCls(status);
      }
      /* 「工序链未配全」用 warn（橙）而不是 bool 默认的 mute（灰）：
         它是**待补的数据**，不是"已停用"这种中性状态。灰色会让那 28 条
         占位路线看起来"没问题"，而它们实际是一道工序都没有的空壳。 */
      if (c.prop === "chain_ok") return row[c.prop] ? "ok" : "warn";
      return badgeCls(row[c.prop]);
    },
    rateCls(r) { return r >= 95 ? "ok" : (r >= 80 ? "warn" : "err"); },
    orderCls(s) { return badgeCls(s); },
    woCls(s) { return badgeCls(s); },
  };
}

/* =====================================================================
   对外入口 —— 模板里 `x-data="mesApp()"` 调的就是它
   ---------------------------------------------------------------------
   新增业务域时，在这里加一行：

       function mesApp() {
         return mergeComponentParts(
           mesAppCore(),      // 存量（逐步搬空）
           mesAppSched(),     // 从 app-sched.js 来
         );
       }

   新增代码**不要**再往 mesAppCore 里塞。拿一个域试水（比如排产 41 个方法），
   验证通过后再搬下一个 —— 一次搬一个，每次都能单独回滚。
   ===================================================================== */
function mesApp() {
  return mergeComponentParts(
    mesAppCore(),
    mesAppSched(),      // 排产域，来自 js/app-sched.js
    mesAppBom(),        // BOM 域，来自 js/app-bom.js
    mesAppOrg(),        // 组织架构域，来自 js/app-org.js
    mesAppWms(),        // 仓储域，来自 js/app-wms.js
    mesAppTrace(),      // 追溯域，来自 js/app-trace.js
    mesAppWo(),         // 工单域，来自 js/app-wo.js
    mesAppAi()          // AI 助手域，来自 js/app-ai.js（2026-11-21）
  );
}

