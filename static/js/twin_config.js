/* 孪生配置 —— 1 页 3 区（左树 / 中画布 / 右操作面板）
   ==========================================================================
   ## 数据来源（都读主数据，不另建树）
   · 楼/层/区：`GET /api/v1/mdm/site/tree/`（几何 ox/oy/w/h 单位毫米）
   · 设备：`GET /api/v1/mdm/machines/all/`（pos_x/pos_y/pos_w/pos_h + space_zone_code）
   · 区的写操作：`POST /api/v1/mdm/zones/`、`PATCH|DELETE /api/v1/mdm/zones/<pk>/`、
     `POST /zones/<pk>/machines/`、`DELETE /zones/<pk>/machines/<machine_id>/`
     （契约在 mdm/zone_views.py，五个端点的返回形状只有一个 `_zone_row()`）

   ## 为什么这一版不再是"只读"
   M1 只证明结构成立；M2（拖动改坐标）/ M3（绑定数据点）后来都上了；
   2026-11 补上 M4 的"区增删改 + 设备分配"，右栏才第一次能真正改东西。
   旧编辑器 /app/twin/ 继续保留（它承载 GIS/3D 那套 2600 行交互）。

   ## 坐标怎么算
   区坐标 (ox,oy) 相对**楼层**；设备 (pos_x,pos_y) 相对**所属区**。
   所以设备在画布上的位置 = 区原点 + 设备偏移（两级相加）。
   这一条与 `twin_site.js` 的链一致：全场 → 楼 → 层 → 区 → 设备。

   ## 右栏为什么从"只读属性"变成"可操作面板"（2026-11）
   用户报障原话：「右侧都是空白」。查清后不是没骨架，是骨架里只填了 3 类内容
   （属性 dl / 设备数据绑定 / notice），而**区的新建/改名/改尺寸/删除、设备分配**
   这两块 —— 后端 `mdm/zone_views.py` 五条接口早就写完、13 条测试全绿 ——
   前端 grep "mdm/zones" 命中 0，一次都没调过。这一版补的就是这条链路。

   ## 三条硬判据（改这个文件前后都要对着看）

   1. **能看见 ≠ 能改**。三种情况必须**禁用编辑并说明原因**，不能让人点了才吃 403：
      · `access="none"` 的区（后端只下发了几何，name/workshop 是空串 **不是**没填）；
      · 非本车间的区；
      · 有车间范围的账号动"全厂共用区"（`workshop=''`）——
        共用区是**不限车间**的账号才能管（7 个角色，见 shopsUnrestricted）。
      判据在 `zoneGuard()`，与 `mdm/zone_views.py::_can_edit()` 一一对应。
      ⚠ 区分"无权看"与"没填"**只看 zone.access**，不看值是否为空字符串。

   1b. **能管什么 = 能造什么**（2026-11 后端 93a4858 定下的第二条）。空车间
      （`workshop=''` 全厂共用）只有**不限车间的账号**能建/能改 —— 判据是
      `visible_workshops() is None`，**不是** `is_superuser`（有 7 个非超管角色
      属于这一类）。所以：有车间范围的账号在建区表单里**车间必填**、下拉里不给
      「全厂共用」项；判据一律走 `/auth/me` 的 `workshops_all`，**不推断**；
      PATCH **只提交 diff**（整对象提交会把共用的 `workshop=""` 原值带上，
      非超管改个名字就被 403，症状像"改名要权限"）。前端只做"必填"这一条约束，
      **不猜"谁有资格"** —— 那由后端 `_check_workshop` 判，403 的 message 原样上屏。

   2. **阻断 vs 警告**。结构性错误（重名 code、宽/深 ≤0、kind 非法、楼层不存在）
      后端回 400，前端**原样显示 message**、绝不自己编一句；
      几何问题（同层矩形相交、原点为负）只回 warnings，**保存其实已经成功** ——
      所以文案必须写"已保存，但有 N 处几何警告"，既不能当失败吞掉，也不能装作没发生。

   3. **有设备/孪生节点不许删区，且绝不 CASCADE**。删除被挡时后端回 409，
      前端把"还有 N 台设备 / N 个孪生节点"原样说清，并给出下一步（去分配设备）。

   ## 为什么不做"暂存 → 统一保存"的草稿层（设计决定，不是没做）
   区的 CRUD 是**即时生效**的：每次 PATCH 立刻落库。若引入草稿层，就会出现
   "画布上是新位置、库里是旧位置"的双状态，而这种不一致**不报错** ——
   只有别人刷新时才穿帮。所以：
   · 字段改动**不自动提交**（拖一下发十个请求不可接受），由「保存本区」一次 PATCH；
   · 「离开选中」时若还有未保存改动，提示一次，然后**丢弃**（不留幽灵草稿）。
   设备拖动位置仍走既有的 saveLayout()（POST machines/layout/），未改动。

   ## 拖动"整个区"改 ox/oy（M6，2026-11）—— 与设备拖动同一语义
   · **松手才 PATCH**（和 saveLayout 一样）：拖动中只改本地偏移，不发请求；
   · 拖动中画**虚线框 + 实时坐标读数（mm）+ 原位置淡色残影** —— 因为松手前没有
     任何东西落库，"我把它挪到哪了、原来在哪"只能靠画布说；
   · 落库只发 `{ox, oy}`（diff），相交仍**只警告不阻断**，warnings 上屏；
   · **手柄在区的标题条右上角**（18×18 六点块），不是整个矩形：整块可拖会让
     "点区内空白处选设备"变成"把车间挪走 20 米"，而且松手才落库，用户根本不知道；
   · 拖动期间**不把临时位置算进包围盒**（否则比例尺随拖动变化，读数会飘）；
   · 右侧正在编辑同一个区且未保存时**禁止拖**（两边都在写 ox/oy 会互相覆盖）。
*/
(function () {
  "use strict";

  var TREE = "/api/v1/mdm/site/tree/";
  var LAYOUT = "/api/v1/mdm/machines/layout/";
  /* M3：绑定存在草稿表 document['bindings']（不新建表） */
  var CFG = "/api/v1/twin/config/";
  var MACHINES = "/api/v1/mdm/machines/all/";
  /* 区（SpaceZone）的写入口，契约见 mdm/zone_views.py：
       POST   /zones/                         新建
       PATCH  /zones/<pk>/                    改（code 与 floor 后端静默丢弃，别做输入框）
       DELETE /zones/<pk>/                    删（有设备/节点 → 409）
       POST   /zones/<pk>/machines/           批量分配 {"machine_ids":[...]}
       DELETE /zones/<pk>/machines/<mid>/     移出（置空 space_zone，不删设备） */
  var ZONES = "/api/v1/mdm/zones/";
  /* ⚠ **只用于降级反查**（老的 site/tree payload 里没有 zone.id 时，从节点的
     space_zone 找 id）。不参与任何渲染。99adfd9 之后正常路径用不到它。 */
  var NODES = "/api/v1/twin/nodes/";
  /* 车间中文名（/mdm/enums?kind=workshops，7 个代码枚举，与权限无关）。
     ⚠ 只用于"显示名"；**能不能建共用区**的判据在 AUTH_ME 里，别混。 */
  var ENUMS = "/api/v1/mdm/enums";
  /* 当前用户档案：`workshops_all` 是 `visible_workshops() is None` 的直接翻译，
     也就是 `_check_workshop` / `_can_edit` 用的同一个判据（见 shopsUnrestricted）。
     路径末尾**没有**斜杠（dashboard/urls.py:69），加了会先吃一次 301。 */
  var AUTH_ME = "/api/v1/auth/me";

  /* 物料流全厂链路（右栏底部那一块）。契约见 wms/flow_views.py 的模块头：
     `?zone=<区 pk>` 可选；查不到 / 不可见一律 404（不泄露"存在但你看不到"）。
     为什么用 pk 而不是 code：code 只在同层唯一（`SpaceZone.unique_together=[(floor, code)]`），
     跨层同名会把两层的数混在一起，而且不报错。 */
  var FLOW = "/api/v1/wms/flow/";

  /* 区类型的中文名 —— 与 mdm/models.py 的 ZoneKind 同源（6 项）。
     为什么硬编码：`/api/v1/mdm/enums` 只下发 categories/units/workshops，
     **没有** kind 清单；为 6 行枚举多开一个端不值。
     加漏一项的表现是"下拉少一项"，而后端会以 400
     「区域类型「x」非法（可选：…）」把它喊出来 —— 不会静默。 */
  var ZONE_KINDS = [
    ["machine", "生产车间"], ["asrs", "立体库区"], ["storage", "平库/货架库"],
    ["receiving", "收货/发货区"], ["office", "办公/工艺"], ["utility", "辅助"]
  ];
  /* 区表单里"要提交的字段"（顺序即校验顺序）。code/floor 故意不在里面：
     后端 PATCH 会把它们静默丢掉 —— 做成输入框等于让人以为能改。 */
  var ZF_KEYS = ["name", "kind", "workshop", "ox", "oy", "w", "h"];
  var ZF_NUM = { ox: "X 坐标", oy: "Y 坐标", w: "宽", h: "深" };

  var state = {
    tree: null,
    machines: [],
    /* 当前选中：{kind:"floor"|"zone"|"machine", zone, floor, building, machine} */
    sel: null,
    hover: null,
    /* 拖动（M2）：drag 存起点与偏移（毫米），松手才提交。
       为什么不在 move 里提交：一次拖动几十个事件，每个都发请求 = 打爆后端 + 抖动。 */
    drag: null,
    saving: false,
    notice: "",
    /* M3 绑定：{"<machine_id>": {device, point, prop}}；
       edit 是"正在编辑的绑定"（null = 不在编辑态），避免直接改 bindings 造成半截状态 */
    bindings: {},
    props: {},
    devices: [],
    points: [],
    edit: null,
    /* M5 发布：target 是当前看的那块屏（warehouse / twin）。
       为什么 target 只存这一处：下拉、选项、状态行三处都从它派生，
       存两份就会出现"下拉是 twin、状态行是 warehouse"的错位。 */
    pub: { target: "warehouse", items: [], currentVersionId: null, posting: false, last: null },

    /* ================= 右栏「物料流」（2026-11） =================
       key           : 当前数据属于哪个区（`z<PK>` 或 `none:<原因>`）。**只有 key 变了才重拉**
                       —— renderSide 会被调用几十次（每次输入、每次保存），
                       每次重拉等于把右栏变成一个小型轮询器。
       noZoneReason  : 'floor' | 'unresolved' | ''（没带 zone 参数时，界面要说清为什么不高亮）。
       expanded      : 存储明细是否展开（展开时另外四个环节压成一行摘要）。
       seq           : 过期响应丢弃用。切区比响应快时，A 区的数字绝不能写到 B 区上
                       （与 loadPublishOptions 里 `target !== state.pub.target` 同一手法）。 */
    flow: { key: null, status: "idle", data: null, error: "", loading: false,
            noZoneReason: "", expanded: false, seq: 0 },

    /* ================= 右栏「区」操作面板（2026-11） =================
       zoneIds    : code → pk 的**降级缓存**。空间树从 99adfd9 起已下发 zone.id，
                    正常路径走 `zoneRef(z)=z.id`；这张表只为老 payload / 刚 POST
                    出来的区保留。⚠ code 只在同层唯一，别在这张表上加新依赖
                    （详见 zoneRef 上方长注释）。
       zoneForm   : 当前区的**编辑草稿**（数字字段存字符串，用户敲 "1", "12" 的中间态
                    不该被 parseInt 吃掉）。
       zoneOrig   : 草稿对应的"库里那版"快照，脏检查就是两边比一遍。
       zoneMsg    : 上次保存/删除的结果 {kind:'ok'|'warn'|'err', text}。
       delConfirm : 删除的页内二次确认态（**不用 window.confirm**：它会冻结整个
                    JS，连"保存中"这类状态都渲染不出来；而且移动端样式不可控）。
       pendingSel : "有未保存改动，等你决定要不要丢弃"时要跳去的目标选中。
       newZone    : 新建区草稿（null = 表单未打开）；touched 记录用户是否真敲过字。
       floorIds   : "<楼栋码>#<层>" → 楼层 pk（POST /zones/ 必填 floor）。
       assign     : 设备分配面板 {open, q, picked}。
       zoneDrag   : 正在拖动的区 {zone, startX, startY, dx, dy}（dx/dy 是**毫米**偏移）。
                    与设备拖动 state.drag 同一语义：拖动中不落库，pointerup 才 PATCH。*/
    zoneIds: {},
    pkLoading: null,
    zoneForm: null,
    zoneOrig: null,
    zoneMsg: null,
    delConfirm: false,
    savingZone: false,
    pendingSel: null,
    newZone: null,
    floorIds: {},
    assign: { open: false, q: "", picked: {} },
    zoneDrag: null,
    /* 拖动刚结束的那一次 click 要吞掉：否则松手瞬间会按"点选区/点设备"重新选中，
       出现"拖完区，右栏跳到某台设备"的错位。 */
    suppressClick: false,
    workshops: [],       /* [{code,label}] 车间下拉选项（enums 下发） */
    /* "我是不是不限车间" —— **权威来源**是 `GET /api/v1/auth/me` 的 `workshops_all`，
       它就是这个判据本身（`dashboard/roles.py:656`：`workshops is None`）。
       三态，别把它压成 bool：
         true  = 不限车间（超管 / 7 个声明 workshops:None 的角色）→ 能建/能改共用区
         false = 有车间范围 → 共用区不是他的事（后端 403）
         null  = 还没取到（或接口失败）→ **不知道**，不能当成 false 处理（见 shopsUnrestricted） */
    workshopsAll: null,
  };
  var els = {};
  var ctx = null;
  var colors = {};
  var layout = null;      /* 供命中测试复用，保证"画"和"点"用同一套坐标 */
  /* visibleWorkshops() 的缓存（见该函数注释）。只在 load()/renderTree() 里失效。 */
  var visWsCache = null;

  function readColors() {
    var cs = getComputedStyle(document.documentElement);
    var pick = function (n, f) { return (cs.getPropertyValue(n) || "").trim() || f; };
    colors = {
      zone: pick("--line", "#d1d5db"),
      zoneFill: pick("--panel-2", "#f3f4f6"),
      text: pick("--text", "#111827"),
      text2: pick("--text-2", "#6b7280"),
      running: pick("--ok", "#22c55e"),
      standby: pick("--text-2", "#9ca3af"),
      other: pick("--warn", "#f59e0b"),
      sel: pick("--info", "#3b82f6")
    };
  }

  function fetchJson(url) {
    return fetch(url, { credentials: "same-origin",
      headers: { Accept: "application/json" } })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      });
  }

  /* CSRF 走 <meta name="csrf-token">（与 saveBinding / saveLayout 同一套机制，
     不另起一套：Cookie 里那份在部分浏览器设置下读不到）。 */
  function csrfToken() {
    return (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  }

  /* 选项里的名称来自数据库，塞进 innerHTML 前必须转义 —— 否则一个带尖括号的
     资产名就能把下拉撕开（这类事在演示环境也可能被随手录入触发）。 */
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  /* ================================================================
     区的 pk 从哪来（2026-11 契约变更后：先读 id，再谈降级）
     ================================================================
     从提交 99adfd9 起，`GET /api/v1/mdm/site/tree/` 的 **zone 与 floor 都下发
     `id`**（整数 pk，含 `access="none"` 的不可见区，键集合完全一致）。
     所以正常路径就是 `z.id` —— `zoneRef(z)` 第一行就是它。

     下面这套"按 code 反查"是**降级路径**，只为两种情况保留：
       ① 浏览器里还是旧 payload（304 命中 / 老标签页没刷新）；
       ② 页面上刚 POST 出来的新区，id 来自响应体（记在 state.zoneIds）。

     ⚠⚠ 降级路径按 `code` 建映射，而 `SpaceZone.Meta.unique_together =
        [("floor", "code")]` —— **code 只在同层唯一，不是全局主键**。
        同层出现两个同名区、或跨层同名时，按 code 反查会**静默错配**
        （表现是"点 A 区、改了 B 区"，不报错）。
        所以：这条路上**不许再加新依赖**；能拿到 `z.id` 就先用 id，
        拿不到才兜一次，且兜到就把 id 回填到对象上（下一次不再走 code）。
        site_api 现在既然给了 id，这段的终局是删除，不是扩展。
     ================================================================= */
  function rememberZoneId(code, pk) {
    if (code && pk) state.zoneIds[code] = Number(pk);
  }

  /* 写接口要的 pk：**优先对象自带的 id**（空间树下发的那份），其次才降级反查。 */
  function zoneRef(z) {
    if (!z) return null;
    if (z.id) return Number(z.id);
    return zonePkByCode(z.code);
  }

  /* 降级反查：code → pk。只覆盖"有设备的区" + 已操作过的区 + （按需）节点索引。 */
  function zonePkByCode(code) {
    if (!code) return null;
    if (state.zoneIds[code]) return state.zoneIds[code];
    /* 兜底①：当前页已经拉过 machines —— 先在里面查一遍，避免多余请求 */
    for (var i = 0; i < state.machines.length; i++) {
      var m = state.machines[i];
      if (m.space_zone_code === code && m.space_zone) {
        rememberZoneId(code, m.space_zone);
        return state.zoneIds[code];
      }
    }
    return null;
  }

  function loadNodeZoneIndex() {
    if (state.pkLoading) return state.pkLoading;
    var fetchPage = function (page) {
      return fetchJson(NODES + "?page_size=200&page=" + page).then(function (d) {
        var items = (d && d.items) || [];
        items.forEach(function (it) {
          var z = it && it.space_zone;
          if (z && z.code) rememberZoneId(z.code, z.id);
        });
        var total = (d && d.total) || 0;
        /* 多翻一页的判据用 items.length（不是 total）：某一页空但 total 说还有，
           没有这条就会无限翻。page 上限 6 是护栏，不是设计。 */
        if (items.length && page * 200 < total && page < 6) return fetchPage(page + 1);
        return true;
      });
    };
    var p = fetchPage(1).catch(function () { return false; });
    state.pkLoading = p;
    p.then(function () { if (state.pkLoading === p) state.pkLoading = null; });
    return p;
  }

  /* 拿不到就 resolve 出 null：null = "这一版前端定位不到它的 id"，
     调用方要显示这句实话（而不是让保存按钮点了没反应）。
     兜到了就把 id 写回树对象 —— 之后这个区再也不走 code 反查。 */
  function ensureZoneRef(z) {
    var pk = zoneRef(z);
    if (pk) return Promise.resolve(pk);
    return loadNodeZoneIndex().then(function () {
      var got = zonePkByCode(z && z.code);
      if (got && z) z.id = got;
      return got;
    });
  }

  /* 取当前用户档案。带一次重试：这个值决定"能不能建共用区"，
     一次网络抖动就把它变成"未知"，用户看到的是权限忽有忽无。 */
  function fetchMe(tries) {
    return fetchJson(AUTH_ME).catch(function (e) {
      if (tries > 1) return fetchMe(tries - 1);
      throw e;
    }).catch(function () { return null; });
  }

  /* ---------------- 车间 / 权限判据 ---------------- */
  function wsLabel(code) {
    if (!code) return "（全厂共用）";
    var hit = state.workshops.filter(function (w) { return w.code === code; })[0];
    if (hit && hit.label) return hit.label;
    var m = state.machines.filter(function (x) { return x.workshop === code; })[0];
    return (m && m.workshop_display) || code;
  }

  /* 我能看到哪些车间 —— 从**已经下发到本页的数据**里反推：
     设备的 workshop 是 scoped 过的；access="full" 的区也带 workshop。
     为什么不在前端另拉一个"我的车间"接口：这页已经有这两份数据了，
     多一个接口就多一个"某天两边不一致"的机会。 */
  function visibleWorkshops() {
    /* 带缓存：draw() 要给每个区算"能不能改"（zoneGuard → 有车间范围时才走这里），
       40 个区 × 每次 pointermove 触发一次重绘 —— 不缓存就是每帧上万次字符串比较。
       失效点只有两处：load()（machines 变了）和 renderTree()（树变了），见 invalidateVisWs。 */
    if (visWsCache) return visWsCache;
    var set = {};
    state.machines.forEach(function (m) { if (m.workshop) set[m.workshop] = 1; });
    treeZones().forEach(function (z) {
      if (z.access === "full" && z.workshop) set[z.workshop] = 1;
    });
    visWsCache = Object.keys(set);
    return visWsCache;
  }

  /* "我是不是不限车间" —— 只认 `GET /api/v1/auth/me` 的 `workshops_all`。
     ## 为什么不再用推断（这是踩过的坑，别再改回去）
     上一版写的是 `visibleWorkshops().length >= state.workshops.length` —— 靠页面
     已下发的数据反推。它有两种错法，而且**都是静默的**：
       ① enums 请求失败 → state.workshops 为空 → 一律按"不是全量"处理；
       ② 某个车间暂时没设备也没区 → 可见车间数少一个 → 被当成"有范围"。
     错法的方向也一边倒：**降级到更严**。表现是"生产主管一会儿能建共用区、
     一会儿不能"（取决于网络），用户只会认为功能坏了。而真实口径是：
     `dashboard/roles.py` 里有 7 个角色声明 `workshops: None`（系统管理员 /
     生产主管 / 计划员 / 销售员 / 仓管员 / 设备维护 / 只读访客），他们都能建共用区。
     ⚠ 权限判据不许推断 —— 有权威字段就用权威字段。
     ⚠ null（还没取到）**不能当 false**：那是把"不知道"当成"没有权限"，
       正好重现上面那种静默降级。null 时的行为见各调用点。 */
  function shopsUnrestricted() {
    return state.workshopsAll === true;
  }

  /* false = 明确"有车间范围"；null = 还不知道。两者不能混。 */
  function shopsKnownRestricted() {
    return state.workshopsAll === false;
  }

  /* 显示给用户的名词：**"不限车间的账号"**，不写"管理员" ——
     实测有 7 个非超管角色是这个口径，写"管理员"会被读成"只有超管"。 */
  var SHOPS_ALL_WORD = "不限车间的账号（管理员 / 管理层）";

  /* 能不能改这个区 —— **UI 判据，不是权限的唯一判据**。
     服务端 `_can_edit()` 是权威（403 会原样显示）；这里做三道预判，
     目的只是"别让人点了才吃 403"。三条与 _can_edit() 一一对应，改那边要回来对一遍。 */
  function zoneGuard(z) {
    if (z.access === "none") {
      return { ok: false, why: "这个区不在你的可见范围内：后端只下发了它的几何，"
        + "名称 / 车间 / 台数一概没给（所以这里是空的，不是你没填），因此不能编辑。" };
    }
    if (shopsUnrestricted()) return { ok: true };
    /* 还不知道自己的范围 → **不拦**，让后端的 403 原文说话。
       这里如果保守地拦，就把"不知道"变成了"你没权限"，而那正是上一版的毛病。 */
    if (!shopsKnownRestricted()) return { ok: true };
    if (!z.workshop) {
      return { ok: false, why: "这是全厂共用区（不属于任何车间），只有" + SHOPS_ALL_WORD
        + "能改 —— 改一刀会影响全厂大屏。" };
    }
    if (visibleWorkshops().indexOf(z.workshop) < 0) {
      return { ok: false, why: "这个区属于「" + wsLabel(z.workshop) + "」，不在你的车间范围内。" };
    }
    return { ok: true };
  }

  /* ---------------- 树上的小工具（都从 state.tree 现算，不缓存副本） ---------------- */
  function treeZones() {
    var out = [];
    ((state.tree || {}).buildings || []).forEach(function (b) {
      (b.floors || []).forEach(function (f) {
        (f.zones || []).forEach(function (z) { out.push(z); });
      });
    });
    return out;
  }

  function floorOfZone(code) {
    var found = null;
    ((state.tree || {}).buildings || []).forEach(function (b) {
      (b.floors || []).forEach(function (f) {
        (f.zones || []).forEach(function (z) { if (z.code === code) found = { b: b, f: f, z: z }; });
      });
    });
    return found;
  }

  /* 选中比较 / 快照 / 还原：刷新数据后要"还在原来那个区上"。
     三件套分开写是为了让"刷新后选中丢失"这种回归一眼能看出来是哪一步断的。 */
  function sameSel(a, b) {
    if (!a || !b) return a === b;
    if (a.kind !== b.kind) return false;
    if (a.kind === "zone") return !!(a.zone && b.zone) && a.zone.code === b.zone.code;
    if (a.kind === "machine") return !!(a.machine && b.machine) && a.machine.id === b.machine.id;
    return !!(a.floor && b.floor) && a.floor.level === b.floor.level
      && !!(a.building && b.building) && a.building.code === b.building.code;
  }

  function snapshotSel(s) {
    if (!s) return null;
    return {
      kind: s.kind,
      building: s.building && s.building.code,
      level: s.floor ? s.floor.level : null,
      zone: s.zone && s.zone.code,
      machine: s.machine && s.machine.id
    };
  }

  function restoreSel(snap) {
    if (!snap) return null;
    var b = null, f = null;
    ((state.tree || {}).buildings || []).forEach(function (x) {
      if (x.code === snap.building) b = x;
    });
    if (!b) return null;
    if (snap.level != null) {
      (b.floors || []).forEach(function (x) { if (x.level === snap.level) f = x; });
    }
    if (!f) return null;
    if (snap.kind === "zone") {
      var z = (f.zones || []).filter(function (x) { return x.code === snap.zone; })[0];
      return z ? { kind: "zone", zone: z, floor: f, building: b } : null;
    }
    if (snap.kind === "machine") {
      var m = state.machines.filter(function (x) { return x.id === snap.machine; })[0];
      if (!m) return null;
      var zz = (f.zones || []).filter(function (x) { return x.code === m.space_zone_code; })[0];
      return { kind: "machine", machine: m, zone: zz, floor: f, building: b };
    }
    return { kind: "floor", floor: f, building: b };
  }

  function load(opts) {
    opts = opts || {};
    var keep = opts.keepSel ? snapshotSel(state.sel) : null;
    els.stat.textContent = "读取中…";
    return Promise.all([fetchJson(TREE), fetchJson(MACHINES)])
      .then(function (res) {
        state.tree = res[0];
        var mach = res[1];
        state.machines = mach.results || mach.data || mach || [];
        visWsCache = null;      /* machines 变了 → 同上 */
        /* 设备行里带 space_zone(pk) → 顺手把 code→pk 记下来（省掉节点索引那次请求）。 */
        state.machines.forEach(function (m) {
          if (m.space_zone && m.space_zone_code) rememberZoneId(m.space_zone_code, m.space_zone);
        });
        els.stat.textContent = (state.tree.buildings || []).length + " 栋 · "
          + state.machines.length + " 台设备";
        renderTree();
        loadConfig();
        /* 刷新/操作后要保持原来的选中：不保留的话，每存一次区就被踢回"第一栋第一层"，
           用户会以为保存失败（画布一跳，注意力就断了）。 */
        if (keep) {
          var back = restoreSel(keep);
          if (back) { setSel(back, true); return; }
        }
        /* 优先打开有设备的楼层，避免进入后只看到空办公区；刷新仍保留用户选中。 */
        var first = null, populated = null;
        (state.tree.buildings || []).forEach(function (building) {
          (building.floors || []).forEach(function (floor) {
            if (!first) first = { building: building, floor: floor };
            if (!populated && (floor.zones || []).some(function (zone) {
              return state.machines.some(function (machine) {
                return machine.space_zone != null && machine.space_zone === zone.id;
              });
            })) populated = { building: building, floor: floor };
          });
        });
        var initial = populated || first;
        if (initial) {
          selectFloor(initial.building, initial.floor);
        } else {
          showEmpty("空间主数据为空（mdm 里没有楼栋/楼层）");
        }
      })
      .catch(function (e) {
        els.stat.textContent = "";
        showEmpty("读取失败：" + (e && e.message ? e.message : e));
      });
  }

  function showEmpty(text) {
    if (!els.empty) return;
    els.empty.hidden = !text;
    if (text) els.empty.textContent = text;
  }

  /* ---------------- 左树 ---------------- */
  function renderTree() {
    visWsCache = null;          /* 树变了 → "我能看到哪些车间"可能变（见 visibleWorkshops） */
    var t = state.tree || {};
    var html = "";
    (t.buildings || []).forEach(function (b, bi) {
      html += '<div class="tc-node tc-b" data-b="' + bi + '">'
        + '<span class="material-symbols-outlined">apartment</span>'
        + '<span class="tc-nm">' + (b.name || b.code) + "</span></div>";
      (b.floors || []).forEach(function (f, fi) {
        html += '<div class="tc-node tc-f" data-b="' + bi + '" data-f="' + fi + '">'
          + '<span class="material-symbols-outlined">layers</span>'
          + '<span class="tc-nm">' + (f.name || (f.level + 1) + "F") + "</span>"
          + '<span class="tc-cnt">' + (f.zones || []).length + " 区</span></div>";
        (f.zones || []).forEach(function (z, zi) {
          /* 无权看的区（access="none"）：后端把 machine_count 置成 null 而不是 0
             —— 「0 台」是业务值，「不知道」不是。所以这里显式写"无权查看"，
             否则树上会出现一片"0 台"，看起来像"这些区都空着"（假事实）。 */
          var cnt = z.access === "none" ? "无权查看" : ((z.machine_count || 0) + " 台");
          html += '<div class="tc-node tc-z' + (z.access === "none" ? " is-locked" : "")
            + '" data-b="' + bi + '" data-f="' + fi + '" data-z="' + zi + '">'
            + '<span class="material-symbols-outlined">'
            + (z.access === "none" ? "lock" : "grid_view") + "</span>"
            + '<span class="tc-nm">' + esc(z.name || z.code) + "</span>"
            + '<span class="tc-cnt">' + cnt + "</span></div>";
        });
      });
    });
    els.tree.innerHTML = html || '<p class="tc-hint">没有楼栋数据</p>';
  }

  function nodeByIndex(bi, fi, zi) {
    var b = ((state.tree || {}).buildings || [])[bi];
    if (!b) return null;
    var f = fi == null ? null : (b.floors || [])[fi];
    if (fi == null) return { building: b };
    if (zi == null) return { building: b, floor: f };
    var z = f && (f.zones || [])[zi];
    return z ? { building: b, floor: f, zone: z } : null;
  }

  els.treeClick = function (ev) {
    var el = ev.target.closest(".tc-node");
    if (!el) return;
    var bi = Number(el.dataset.b);
    var fi = el.dataset.f == null ? null : Number(el.dataset.f);
    var zi = el.dataset.z == null ? null : Number(el.dataset.z);
    var hit = nodeByIndex(bi, fi, zi);
    if (!hit) return;
    if (zi != null) {
      selectSel({ kind: "zone", zone: hit.zone, floor: hit.floor, building: hit.building });
    } else if (fi != null) {
      selectFloor(hit.building, hit.floor);
    } else {
      var f0 = (hit.building.floors || [])[0];
      if (f0) selectFloor(hit.building, f0);
    }
  };

  function selectFloor(building, floor) {
    selectSel({ kind: "floor", floor: floor, building: building });
  }

  /* ---------------- 选中：唯一入口 ----------------
     `setSel` 是"真的换过去"，`selectSel` 是"用户想换过去"。
     所有入口（左树 / 画布 / 新建成功后 / 刷新还原）都必须走 selectSel，
     因为"有未保存改动要先问一句"只写在这一处 —— 分散写的话，漏掉的那条路径
     会**静默丢掉**用户刚敲的六个字段（不报错，最难查的一种）。 */
  function setSel(sel, keepMsg) {
    state.pendingSel = null;
    state.sel = sel;
    if (sel) state.floor = { building: sel.building, floor: sel.floor };
    initZoneForm(sel, keepMsg);
    draw();
    renderSide();
  }

  function selectSel(sel) {
    if (sameSel(state.sel, sel)) return;
    if (formDirty()) {
      /* 不直接换：把目标挂起来，右栏顶部出现"有未保存改动"的操作条。 */
      state.pendingSel = sel;
      renderSide();
      return;
    }
    setSel(sel);
  }

  /* ---------------- 画布 ---------------- */
  function machinesOfZone(zone) {
    var pk = zoneRef(zone);
    return state.machines.filter(function (m) {
      /* 有 pk 就用 pk 比。为什么不能只比 code：模型上区只有 (floor, code) 唯一，
         没有全局唯一 —— 跨楼层的同名区会把两层的设备混进同一张图，
         而且不报错（"这台机怎么从左半边跳到右半边了"就是这么来的）。 */
      if (pk && m.space_zone) return Number(m.space_zone) === Number(pk);
      return m.space_zone_code === zone.code;
    });
  }

  /* 区拖拽手柄：**画在区的标题条上**（右上角一小块），不是整个矩形内部。
     为什么不能整块拖：点区内空白处是用来选设备的，整块可拖会让"想选设备"变成
     "把整个车间挪了 20 米"，而且松手才落库 —— 用户根本不知道自己干了什么。
     太小的区（屏幕上 < 2 个手柄宽）不画手柄：画上去会盖住区名和设备。 */
  var GRIP = 18;

  function gripRect(x, y, w, h) {
    if (w < GRIP * 2 || h < GRIP * 2) return null;
    return { x: x + w - GRIP - 2, y: y + 2, w: GRIP, h: GRIP };
  }

  function isDraggedZone(z) {
    return !!(state.zoneDrag && state.zoneDrag.zone === z);
  }

  function draw() {
    readColors();
    var dpr = window.devicePixelRatio || 1;
    var wrap = els.canvas.parentElement;
    var W = Math.max(320, wrap.clientWidth - 24);
    var H = Math.max(240, wrap.clientHeight - 24);
    els.canvas.width = W * dpr;
    els.canvas.height = H * dpr;
    els.canvas.style.width = W + "px";
    els.canvas.style.height = H + "px";
    ctx = els.canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    var f = state.floor && state.floor.floor;
    var zones = (f && f.zones) || [];
    if (!zones.length) { showEmpty("这一层没有区域"); layout = null; return; }
    showEmpty("");

    /* 楼层包围盒（毫米）→ 等比缩放到画布。
       ⚠ 拖动中的区**不把临时位置算进包围盒**。为什么：算进去会形成反馈环 ——
         往右拖 → 包围盒变宽 → 比例尺 s 变小 → 同一段鼠标位移折算出的毫米数变大
         → 读数越拖越飘、松手时的落点和眼睛看到的不一致。
         拖动期间一律按"已落库的位置"定比例尺，松手后才按新位置重算。 */
    var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    zones.forEach(function (z) {
      minX = Math.min(minX, z.ox); minY = Math.min(minY, z.oy);
      maxX = Math.max(maxX, z.ox + z.w); maxY = Math.max(maxY, z.oy + z.h);
    });
    var pad = 24;
    var s = Math.min((W - pad * 2) / Math.max(1, maxX - minX),
                     (H - pad * 2) / Math.max(1, maxY - minY));
    var ox = pad - minX * s, oy = pad - minY * s;
    layout = { s: s, ox: ox, oy: oy };

    ctx.font = "12px system-ui, sans-serif";
    ctx.textBaseline = "top";
    var drawOne = function (z) {
      var dz = isDraggedZone(z) ? state.zoneDrag : null;
      var dxMm = dz ? dz.dx : 0;
      var dyMm = dz ? dz.dy : 0;
      var gx = ox + z.ox * s, gy = oy + z.oy * s;               /* 原位置 */
      var x = ox + (z.ox + dxMm) * s, y = oy + (z.oy + dyMm) * s; /* 当前位置 */
      var w = z.w * s, h = z.h * s;
      var selZone = state.sel && state.sel.kind === "zone"
        && state.sel.zone.code === z.code;

      if (dz) {
        /* 拖动中：原位置留**淡色残影**。这是"我从哪挪到哪"的唯一视觉依据 ——
           只画新位置的话，用户松手前根本不知道自己挪了多远（尤其滚轮缩放后）。
           透明度 0.35 是试出来的：0.18 在深色底上几乎看不见（第一版截图确认）。 */
        ctx.save();
        ctx.globalAlpha = 0.35;
        ctx.fillStyle = colors.text2;
        ctx.fillRect(gx, gy, w, h);
        ctx.globalAlpha = 0.75;
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = colors.text2;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(gx + 1, gy + 1, w - 2, h - 2);
        ctx.restore();
      }

      ctx.fillStyle = colors.zoneFill;
      ctx.globalAlpha = dz ? 0.7 : 0.55;
      ctx.fillRect(x, y, w, h);
      ctx.globalAlpha = 1;
      ctx.strokeStyle = selZone ? colors.sel : colors.zone;
      ctx.lineWidth = selZone ? 2 : 1;
      if (dz) {
        /* 拖动中用虚线边框：与"已落库的实线"区分开 —— 松手前它还不算数。 */
        ctx.save();
        ctx.setLineDash([6, 4]);
        ctx.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
        ctx.restore();
      } else {
        ctx.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
      }

      ctx.fillStyle = colors.text2;
      ctx.fillText(z.name || z.code, x + 4, y + 4);

      /* 拖拽手柄（只有"能改这个区"时才画：画出来却拖不动是最糟的暗示）。
         手柄 = 6 个点，比图标更省地方，也不会和区名抢位置。 */
      var canEditZone = zoneGuard(z).ok;
      var gr = gripRect(x, y, w, h);
      if (gr && canEditZone) {
        ctx.save();
        ctx.globalAlpha = 0.9;
        ctx.fillStyle = colors.zoneFill;
        ctx.strokeStyle = colors.zone;
        ctx.lineWidth = 1;
        ctx.fillRect(gr.x, gr.y, gr.w, gr.h);
        ctx.strokeRect(gr.x + 0.5, gr.y + 0.5, gr.w - 1, gr.h - 1);
        ctx.fillStyle = colors.text2;
        for (var r0 = 0; r0 < 3; r0++) {
          for (var c0 = 0; c0 < 2; c0++) {
            ctx.fillRect(gr.x + 6 + c0 * 4, gr.y + 5 + r0 * 4, 2, 2);
          }
        }
        ctx.restore();
      }

      /* 区内设备：坐标相对区原点，所以再叠加一次区偏移（拖动区时设备跟着走） */
      machinesOfZone(z).forEach(function (m) {
        /* 拖动中的机器用"原坐标 + 临时偏移"画：不写库、也不改源数据，
           松手才提交；提交失败就丢弃偏移（视觉立刻回到真实位置）。 */
        var dx = (state.drag && state.drag.id === m.id) ? state.drag.dx : 0;
        var dy = (state.drag && state.drag.id === m.id) ? state.drag.dy : 0;
        var mx = x + ((m.pos_x || 0) + dx) * s, my = y + ((m.pos_y || 0) + dy) * s;
        var mw = Math.max(3, (m.pos_w || 600) * s);
        var mh = Math.max(3, (m.pos_h || 600) * s);
        ctx.fillStyle = m.status === "running" ? colors.running
          : (m.status === "standby" ? colors.standby : colors.other);
        var isSel = state.sel && state.sel.kind === "machine"
          && state.sel.machine.id === m.id;
        var isHover = state.hover && state.hover.id === m.id;
        ctx.globalAlpha = isSel || isHover ? 1 : 0.85;
        ctx.fillRect(mx, my, mw, mh);
        ctx.globalAlpha = 1;
        if (isSel) {
          ctx.strokeStyle = colors.sel;
          ctx.lineWidth = 2;
          ctx.strokeRect(mx - 1, my - 1, mw + 2, mh + 2);
        }
        /* 设备编号只在方块够宽时才写：制袋车间 80 台，单块只有 ~20px，
           写上去会溢出到邻格、整屏变成一串糊掉的字（实测截图确认）。
           窄的时候靠 hover 的 title 看编号 —— 这比"挤满字"更有用。 */
        if (mw >= 48) {
          ctx.fillStyle = "#fff";
          ctx.font = "9px system-ui, sans-serif";
          ctx.fillText(m.code, mx + 2, my + 2);
          ctx.font = "12px system-ui, sans-serif";
        }
      });

      /* 拖动中的实时坐标读数：**毫米整数**，与右侧表单同一个单位、同一个字段。
         为什么要画：松手才落库，松手前用户唯一能判断"放到哪儿了"的依据就是它。
         ⚠ 位置必须**在矩形内部左下角**，不能画在矩形上方：区常常贴着画布顶边
         （pad 只有 24px），画在上方会被画布裁掉 —— 第一版就是这样，截图里只剩
         一条黑边、字看不见。 */
      if (dz) {
        var label = "x " + Math.round(z.ox + dxMm) + " / y " + Math.round(z.oy + dyMm) + " mm";
        ctx.save();
        ctx.font = "12px ui-monospace, Menlo, Consolas, monospace";
        ctx.textBaseline = "top";
        var tw = ctx.measureText(label).width + 12;
        var lx = x + 6;
        var lyy = y + h - 24;
        if (lyy < y + 2) lyy = y + 2;                 /* 区太矮时退到顶部内侧 */
        /* ⚠ 底色**不能跟主题走**：深色主题下 `--text` 是浅色，白字压上去等于没有字
           （第一版就是这样，截图里只剩一块白板）。固定深底 + 白字，两套主题都成立。 */
        ctx.globalAlpha = 0.94;
        ctx.fillStyle = "#111827";
        ctx.fillRect(lx, lyy, tw, 18);
        ctx.globalAlpha = 1;
        ctx.fillStyle = "#ffffff";
        ctx.fillText(label, lx + 6, lyy + 3);
        ctx.restore();
        ctx.font = "12px system-ui, sans-serif";
      }
    };

    /* 先画没在拖的区，再画正在拖的那个：拖动中的区必须盖在邻居上面，
       否则挪到别的区上时会被"压在底下"、看起来像消失了。 */
    zones.forEach(function (z) { if (!isDraggedZone(z)) drawOne(z); });
    zones.forEach(function (z) { if (isDraggedZone(z)) drawOne(z); });
  }

  /* 手柄命中：**必须先于设备命中**判断，否则一个正好压在右上角的设备会抢走手柄。
     优先级定成这样：设备 > 区手柄 > 区本体。理由：设备是最常点的对象，
     而且它是"实心块"，被手柄盖住会让人以为点不到设备。 */
  function pickGrip(ev) {
    if (!layout || !state.floor) return null;
    var rect = els.canvas.getBoundingClientRect();
    var px = ev.clientX - rect.left;
    var py = ev.clientY - rect.top;
    var zones = (state.floor.floor.zones || []);
    for (var i = 0; i < zones.length; i++) {
      var z = zones[i];
      if (isDraggedZone(z)) continue;        /* 正在拖的那个区不参与再次拾取 */
      var x = layout.ox + z.ox * layout.s, y = layout.oy + z.oy * layout.s;
      var w = z.w * layout.s, h = z.h * layout.s;
      var gr = gripRect(x, y, w, h);
      if (!gr || !zoneGuard(z).ok) continue;
      if (px >= gr.x && px <= gr.x + gr.w && py >= gr.y && py <= gr.y + gr.h) {
        /* 设备压在手柄上时，让设备赢（见函数头注释） */
        var ms = machinesOfZone(z);
        var covered = ms.some(function (m) {
          var mx = x + (m.pos_x || 0) * layout.s, my = y + (m.pos_y || 0) * layout.s;
          var mw = Math.max(3, (m.pos_w || 600) * layout.s);
          var mh = Math.max(3, (m.pos_h || 600) * layout.s);
          return px >= mx && px <= mx + mw && py >= my && py <= my + mh;
        });
        if (covered) continue;
        return z;
      }
    }
    return null;
  }

  /* ---------------- 命中 ---------------- */
  function pick(ev) {
    if (!layout || !state.floor) return null;
    var rect = els.canvas.getBoundingClientRect();
    var px = ev.clientX - rect.left;
    var py = ev.clientY - rect.top;
    var zones = (state.floor.floor.zones || []);
    for (var i = 0; i < zones.length; i++) {
      var z = zones[i];
      var ms = machinesOfZone(z);
      for (var k = 0; k < ms.length; k++) {
        var m = ms[k];
        var dx = (state.drag && state.drag.id === m.id) ? state.drag.dx : 0;
        var dy = (state.drag && state.drag.id === m.id) ? state.drag.dy : 0;
        var mx = layout.ox + (z.ox + (m.pos_x || 0) + dx) * layout.s;
        var my = layout.oy + (z.oy + (m.pos_y || 0) + dy) * layout.s;
        var mw = Math.max(3, (m.pos_w || 600) * layout.s);
        var mh = Math.max(3, (m.pos_h || 600) * layout.s);
        if (px >= mx && px <= mx + mw && py >= my && py <= my + mh) {
          return { kind: "machine", machine: m, zone: z };
        }
      }
      var zx = layout.ox + z.ox * layout.s, zy = layout.oy + z.oy * layout.s;
      if (px >= zx && px <= zx + z.w * layout.s
          && py >= zy && py <= zy + z.h * layout.s) {
        /* 点在区内但没打中设备方块 → 吸附到**最近**的设备（限 40px 内）。
           为什么：制袋车间 80 台设备，单块只有 ~29×24px，点偏 3px 就落空，
           用户会以为"点不动"（与报表步进按钮"点空隙"是同一类体验问题）。 */
        var best = null, bestD = 400;   /* 吸附半径放宽：设备块只有 ~29px，点偏常见 */
        ms.forEach(function (m) {
          var cx = zx + ((m.pos_x || 0) + Math.max(3, (m.pos_w || 600)) / 2) * layout.s;
          var cy = zy + ((m.pos_y || 0) + Math.max(3, (m.pos_h || 600)) / 2) * layout.s;
          var d = Math.hypot(px - cx, py - cy);
          if (d < bestD) { bestD = d; best = m; }
        });
        if (best) return { kind: "machine", machine: best, zone: z };
        return { kind: "zone", zone: z };
      }
    }
    return null;
  }

  /* ---------------- M3 数据绑定 ---------------- */
  function loadConfig() {
    fetch(CFG, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        state.bindings = d.bindings || {};
        state.props = d.props || {};
        draw();
        renderSide();
      })
      .catch(function () { /* 绑定拿不到不影响布局显示 */ });
  }

  function loadDevices() {
    fetch(CFG + "devices/", { credentials: "same-origin",
      headers: { Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (d) { state.devices = d.data || []; renderSide(); });
  }

  function loadPoints(deviceId) {
    if (!deviceId) { state.points = []; renderSide(); return; }
    fetch(CFG + "points/?device=" + encodeURIComponent(deviceId),
      { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (d) { state.points = d.data || []; renderSide(); });
  }

  function saveBinding(machineId, body) {
    var next = Object.assign({}, state.bindings);
    if (body) next[String(machineId)] = body;
    else delete next[String(machineId)];
    fetch(CFG, {
      method: "PUT", credentials: "same-origin",
      headers: { "Content-Type": "application/json",
                 "X-CSRFToken": (document.querySelector('meta[name="csrf-token"]') || {}).content || "" },
      body: JSON.stringify({ bindings: next })
    }).then(function (r) {
      return r.json().then(function (b) {
        if (!r.ok) throw new Error((b && b.detail) || ("HTTP " + r.status));
        return b;
      });
    }).then(function (b) {
      state.bindings = b.bindings || {};
      state.notice = "绑定已保存";
      state.edit = null;
      draw();
      renderSide();
    }).catch(function (e) {
      state.notice = "绑定保存失败：" + (e && e.message ? e.message : e);
      renderSide();
    });
  }

  function saveLayout(d) {
    var m = d.machine;
    state.saving = true;
    state.notice = "保存中…";
    renderSide();
    fetch(LAYOUT, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json",
                 "X-CSRFToken": (document.querySelector('meta[name="csrf-token"]') || {}).content || "" },
      body: JSON.stringify({ items: [{
        id: m.id,
        pos_x: Math.round((m.pos_x || 0) + d.dx),
        pos_y: Math.round((m.pos_y || 0) + d.dy)
      }] })
    }).then(function (r) {
      return r.json().then(function (body) {
        if (!r.ok) throw new Error((body && body.detail) || ("HTTP " + r.status));
        return body;
      });
    }).then(function (body) {
      var row = (body.items || [])[0] || {};
      /* 用服务端返回值覆盖本地：位置可能与提交值相差几毫米（取整），
         以服务端为准才能避免"下一次拖动从错的原点开始"的累积偏差。 */
      m.pos_x = row.pos_x; m.pos_y = row.pos_y;
      m.pos_src = row.pos_src; m.pos_src_display = "人工摆放";
      state.notice = "已保存（位置来源：人工摆放）"
        + ((body.warnings || []).length ? "；" + body.warnings.join("；") : "");
    }).catch(function (e) {
      state.notice = "保存失败：" + (e && e.message ? e.message : e);
    }).then(function () {
      state.saving = false;
      draw();
      renderSide();
    });
  }

  function machineBindingHtml(m) {
    var b = state.bindings[String(m.id)];
    if (state.edit && state.edit.machineId === m.id) {
      var devOpts = ['<option value="">选择设备…</option>'].concat(
        (state.devices || []).map(function (d) {
          return '<option value="' + d.id + '"'
            + (state.edit.device === d.id ? " selected" : "") + ">"
            + d.code + " " + (d.name || "") + "</option>";
        })).join("");
      var ptOpts = ['<option value="">先选设备…</option>'].concat(
        (state.points || []).map(function (p) {
          return '<option value="' + p.identifier + '"'
            + (state.edit.point === p.identifier ? " selected" : "") + ">"
            + p.identifier + (p.num_value != null ? "（" + p.num_value + "）" : "")
            + "</option>";
        })).join("");
      var propOpts = Object.keys(state.props || {}).map(function (k) {
        return '<option value="' + k + '"'
          + (state.edit.prop === k ? " selected" : "") + ">"
          + state.props[k] + "</option>";
      }).join("");
      return '<div class="tc-bind"><h3>数据绑定</h3>'
        + '<label>设备<select data-bind="device">' + devOpts + "</select></label>"
        + '<label>点位<select data-bind="point">' + ptOpts + "</select></label>"
        + '<label>属性<select data-bind="prop">' + propOpts + "</select></label>"
        + '<div class="tc-bind-btns"><button type="button" data-bind="save">保存</button>'
        + '<button type="button" data-bind="cancel">取消</button></div></div>';
    }
    if (!b) {
      return '<div class="tc-bind"><h3>数据绑定</h3>'
        + '<p class="tc-tip">未绑定数据源（这台机台目前只显示台账信息）。</p>'
        + '<button type="button" class="tc-btn" data-bind="new">绑定数据源</button></div>';
    }
    var dev = (state.devices || []).filter(function (d) { return d.id === b.device; })[0];
    return '<div class="tc-bind"><h3>数据绑定</h3><dl>'
      + "<dt>设备</dt><dd>" + (dev ? dev.code : ("#" + b.device)) + "</dd>"
      + "<dt>点位</dt><dd>" + b.point + "</dd>"
      + "<dt>驱动</dt><dd>" + ((state.props || {})[b.prop] || b.prop) + "</dd></dl>"
      + '<div class="tc-bind-btns"><button type="button" class="tc-btn" data-bind="edit">改绑</button>'
      + '<button type="button" class="tc-btn" data-bind="unbind">解除</button></div></div>';
  }

  /* ================================================================
     右栏：三个面板 + 操作
     ================================================================
     分工：
       machinePanelHtml —— 只读属性 + 数据绑定（M3 原有能力，未改语义）
       zonePanelHtml    —— 区的只读事实 + 可编辑表单 + 删除 + 设备分配（本轮新增）
       floorPanelHtml   —— 楼层事实 + "在本层新建区"（本轮新增）
     **所有"能不能改"的判断都过 zoneGuard()**，不在各处再写一遍 if。
     ================================================================ */
  function kindLabel(kind) {
    var hit = ZONE_KINDS.filter(function (k) { return k[0] === kind; })[0];
    return hit ? hit[1] : (kind || "—");
  }

  function countText(z) {
    /* null ≠ 0：backend 对无权看的区把 machine_count 置 null（0 是业务值）。 */
    return z.machine_count == null ? "无权查看" : (z.machine_count + " 台");
  }

  function floorLabel(sel) {
    var b = sel && sel.building, f = sel && sel.floor;
    var bn = b ? (b.code + (b.name ? " " + b.name : "")) : "";
    var fn = f ? (f.name || ((f.level + 1) + "F")) : "";
    return (bn ? bn + " · " : "") + fn;
  }

  function selName(sel) {
    if (!sel) return "";
    if (sel.kind === "zone") return sel.zone.name || sel.zone.code;
    if (sel.kind === "machine") return sel.machine.code;
    return sel.floor ? (sel.floor.name || ((sel.floor.level + 1) + "F")) : "";
  }

  /* `mid` = 物料流块（布局 B：属性 → 物料流 → 数据绑定）。
     由 renderSide 传进来，而不是在这里自己调 flowSectionHtml()：
     那样"插在哪"就散落在每个面板函数里，改顺序要改三处。 */
  function machinePanelHtml(m, mid) {
    var rows = [["设备编号", m.code], ["名称", m.name],
                ["车间", m.workshop_display || m.workshop || "—"],
                ["状态", m.status_display || m.status || "—"],
                ["所属区", m.space_zone_code || "—"],
                ["坐标来源", m.pos_src_display || m.pos_src || "—"],
                ["占地(mm)", (m.pos_w || "—") + " × " + (m.pos_h || "—")]];
    return "<h2>设备</h2><dl>"
      + rows.map(function (r) {
        return "<dt>" + r[0] + "</dt><dd>" + (r[1] == null ? "—" : esc(r[1])) + "</dd>";
      }).join("") + "</dl>"
      + (mid || "")
      + machineBindingHtml(m)
      + '<p class="tc-tip">拖动这个方块可以改位置（松手自动保存）。</p>'
      + (state.notice ? '<p class="tc-notice">' + esc(state.notice) + "</p>" : "");
  }

  /* ---------------- 区面板 ---------------- */
  function zonePanelHtml(z, sel, mid) {
    var guard = zoneGuard(z);
    var h = "<h2>区域</h2>";
    /* 只读三项：编码 / 楼层 / 设备数。
       为什么不做成输入框：
         · code 与 floor 被后端 PATCH **静默丢弃**（它们是孪生节点、任务、报表的引用锚点），
           做成输入框 = 让人敲完以为改了、刷新就变回去，且不报错；
         · 设备数由"谁挂在这个区"决定，不是填出来的。 */
    h += '<dl class="tc-ro">'
      + '<dt>编码</dt><dd><span class="tc-code">' + esc(z.code) + '</span>'
      + '<span class="tc-lock">不可改</span></dd>'
      + '<dt>楼层</dt><dd>' + esc(floorLabel(sel)) + '<span class="tc-lock">不可改</span></dd>'
      + '<dt>设备数</dt><dd data-testid="tc-zone-count">' + esc(countText(z)) + "</dd>"
      + "</dl>";

    if (z.access === "none") {
      /* 无权看：后端只给了几何。这里**不渲染表单**（渲染出来是一片空输入框，
         会让人以为"这个区没填名字"，而事实是"你没权看"）—— 这就是判据 1。 */
      h += '<div class="tc-guard" data-testid="tc-zone-guard">' + esc(guard.why) + "</div>";
      h += '<dl class="tc-ro"><dt>X / Y (mm)</dt><dd>' + z.ox + " / " + z.oy + "</dd>"
        + '<dt>宽 / 深 (mm)</dt><dd>' + z.w + " / " + z.h + "</dd></dl>";
      /* 无权看的区：表单不渲染，但物料流是**只读**的、照样有用
         （它能回答"这个区在链路哪一环"，而那与"你能不能改它"无关）。 */
      return h + msgHtml() + (mid || "");
    }
    if (!guard.ok) {
      h += '<div class="tc-guard" data-testid="tc-zone-guard">' + esc(guard.why) + "</div>";
    }
    h += zoneFormHtml(z, guard);
    h += msgHtml();
    /* 布局 B 的插入点：表单之后、本区设备之前 */
    h += (mid || "");
    h += zoneMachinesHtml(z, guard);
    h += assignHtml(z, guard);
    return h;
  }

  function fieldRow(label, control, hint) {
    return '<label class="tc-f"><span class="tc-f-l">' + esc(label) + "</span>"
      + control + (hint ? '<span class="tc-f-h">' + esc(hint) + "</span>" : "") + "</label>";
  }

  function numInput(key, dis) {
    return '<input type="text" inputmode="numeric" autocomplete="off" data-zf="' + key
      + '" data-testid="tc-zf-' + key + '" value="' + esc((state.zoneForm || {})[key])
      + '"' + dis + ">";
  }

  function zoneFormHtml(z, guard) {
    var f = state.zoneForm || {};
    var dis = guard.ok ? "" : " disabled";
    var h = '<div class="tc-zf" data-testid="tc-zone-form">';
    h += fieldRow("名称", '<input type="text" maxlength="64" autocomplete="off" data-zf="name"'
      + ' data-testid="tc-zf-name" value="' + esc(f.name) + '"' + dis + ">");
    h += fieldRow("类型", '<select data-zf="kind" data-testid="tc-zf-kind"' + dis + ">"
      + ZONE_KINDS.map(function (k) {
        return '<option value="' + k[0] + '"' + (f.kind === k[0] ? " selected" : "") + ">"
          + k[1] + "</option>";
      }).join("") + "</select>");
    h += fieldRow("车间", workshopSelect(f.workshop, dis));
    h += '<div class="tc-2col">'
      + '<label class="tc-f"><span class="tc-f-l">X 坐标 (mm)</span>' + numInput("ox", dis) + "</label>"
      + '<label class="tc-f"><span class="tc-f-l">Y 坐标 (mm)</span>' + numInput("oy", dis) + "</label>"
      + '<label class="tc-f"><span class="tc-f-l">宽 (mm)</span>' + numInput("w", dis) + "</label>"
      + '<label class="tc-f"><span class="tc-f-l">深 (mm)</span>' + numInput("h", dis) + "</label>"
      + "</div>";
    h += '<div class="tc-act-row">'
      + '<button type="button" class="tc-btn tc-act-primary" data-zact="save-zone"'
      + ' data-testid="tc-zone-save"' + (guard.ok && !state.savingZone ? "" : " disabled") + ">"
      + (state.savingZone ? "保存中…" : "保存本区") + "</button>"
      + '<button type="button" class="tc-btn" data-zact="revert-zone" data-testid="tc-zone-revert"'
      + (guard.ok && zoneDirty() ? "" : " disabled") + ">撤销改动</button>"
      + '<button type="button" class="tc-btn tc-act-danger" data-zact="ask-delete"'
      + ' data-testid="tc-zone-delete"' + (guard.ok ? "" : " disabled") + ">删除本区</button>"
      + "</div>";
    /* 脏标记必须是**独立元素**：输入时只改它的文字，不重渲染整个面板
       （重渲染会丢焦点和光标位置 —— 敲到一半跳走是最常见的"这表单没法用"）。 */
    h += '<p class="tc-dirty" data-testid="tc-zone-dirty">' + esc(dirtyText()) + "</p>";
    if (state.delConfirm) h += delConfirmHtml(z);
    return h + "</div>";
  }

  /* 下拉里能出现的车间。为什么不是"enums 全量"：
     有车间范围的账号只能把区归到**自己有权限的车间**（后端 `_check_workshop` 会 403），
     把 7 个都列出来等于请人点一个必然失败的选项。
     推不出自己的范围时（visibleWorkshops() 为空，比如刚授权还没数据）就退回全量：
     宁可让后端 403 说一句清楚的话，也不要给一个空下拉让人没法操作。 */
  function selectableWorkshops() {
    /* 只有"明确有车间范围"的账号才收窄；不限车间 / 未知 → 全量让用户选。 */
    if (!shopsKnownRestricted() || !state.workshops.length) return state.workshops;
    var mine = visibleWorkshops();
    if (!mine.length) return state.workshops;
    return state.workshops.filter(function (w) { return mine.indexOf(w.code) >= 0; });
  }

  function workshopOptions(cur) {
    var opts = [];
    /* 空值 = 全厂共用区。为什么明写"全厂共用"而不是"（不填）"：
       它是后端的真实语义（workshop='' 对所有车间可见、且之后只有他们能改），
       写成"不填"会让人以为是随便留空的普通字段。
       ⚠ 判定用**权威字段** workshops_all，不用推断：
         · true  → 给这一项；
         · false → 不给（后端会 403，列出来是请人点一个必然失败的选项）；
         · null  → 给（"不知道"不等于"没权限"，宁可让后端 403 说一句清楚的话，
                   也不能把本来能建的人挡在外面 —— 那是功能退化，且不会报错）。 */
    if (!shopsKnownRestricted()) {
      opts.push('<option value=""' + (cur ? "" : " selected") + ">全厂共用（不属于任何车间）</option>");
    }
    var codes = selectableWorkshops().map(function (w) { return w.code; });
    /* 当前值可能不在下拉清单里（老 payload / 别车间 / enums 没到手）—— 也要能显示，
       否则浏览器会静默显示第一项，让人以为"车间被改了"。 */
    if (cur && codes.indexOf(cur) < 0) codes.push(cur);
    codes.forEach(function (c) {
      opts.push('<option value="' + esc(c) + '"' + (c === cur ? " selected" : "") + ">"
        + esc(wsLabel(c)) + "</option>");
    });
    return opts;
  }

  function workshopSelect(cur, dis) {
    return '<select data-zf="workshop" data-testid="tc-zf-workshop"' + dis + ">"
      + workshopOptions(cur).join("") + "</select>";
  }

  /* "车间"必填只对**明确有车间范围**的账号成立：空车间 = 共用区，后端 403。
     条件写成 `=== false` 而不是 `!shopsUnrestricted()` —— null（未知）不算必填，
     否则接口一抖动、生产主管就"忽然只能建本车间的区"了。 */
  function workshopRequired() {
    return shopsKnownRestricted();
  }

  function dirtyText() {
    if (zoneDirty()) return "有未保存的改动 —— 不点「保存本区」就离开，这些改动会被丢弃。";
    return "改动不自动提交：点「保存本区」一次性落库。";
  }

  /* 输入时只改这两个地方（脏提示文字 + 撤销按钮可用性），不重渲染面板。 */
  function syncDirtyHint() {
    /* 一改字段就把上一次的"已保存"清掉。为什么必须清：
       绿色「区域已保存」和「有未保存的改动」同时挂在同一块面板上，是最容易
       让人误判的组合 —— 用户会以为刚改的已经存了，然后直接关页面（丢改动、不报错）。
       这里只 remove 那个节点，不重渲染（重渲染会丢焦点）。 */
    if (state.zoneMsg) {
      state.zoneMsg = null;
      var m = els.side.querySelector('[data-testid="tc-zone-msg"]');
      if (m && m.parentNode) m.parentNode.removeChild(m);
    }
    var el = els.side.querySelector('[data-testid="tc-zone-dirty"]');
    if (el) el.textContent = dirtyText();
    var rev = els.side.querySelector('[data-zact="revert-zone"]');
    if (rev) rev.disabled = !zoneDirty();
  }

  /* 候选搜索：直接切 DOM 行的 display，不重渲染（重渲染会让搜索框丢焦点）。 */
  function filterCandidates() {
    var q = (state.assign.q || "").trim().toLowerCase();
    var list = els.side.querySelectorAll(".tc-cand");
    for (var i = 0; i < list.length; i++) {
      var txt = list[i].getAttribute("data-txt") || "";
      list[i].style.display = (!q || txt.indexOf(q) >= 0) ? "" : "none";
    }
  }

  function delConfirmHtml(z) {
    return '<div class="tc-confirm" data-testid="tc-del-confirm">'
      + '<p>确定删除区「<b>' + esc(z.name || z.code) + "</b>」？</p>"
      + '<p class="tc-tip">删掉的是<b>区</b>本身，不会删设备；但如果这个区里还挂着设备或孪生节点，'
      + "后端会拒绝删除（并告诉你还剩几台）。</p>"
      + '<div class="tc-act-row">'
      + '<button type="button" class="tc-btn tc-act-danger" data-zact="do-delete"'
      + ' data-testid="tc-del-go">确定删除</button>'
      + '<button type="button" class="tc-btn" data-zact="cancel-delete" data-testid="tc-del-cancel">取消</button>'
      + "</div></div>";
  }

  function msgHtml() {
    var m = state.zoneMsg;
    if (!m) return "";
    return '<div class="tc-msg k-' + m.kind + '" data-testid="tc-zone-msg">'
      + '<span class="tc-msg-t">' + esc(m.text) + "</span>"
      + (m.action === "assign"
        ? '<button type="button" class="tc-btn tc-msg-act" data-zact="goto-assign"'
          + ' data-testid="tc-goto-assign">去分配设备</button>'
        : "")
      + "</div>";
  }

  function zoneMachinesHtml(z, guard) {
    var ms = machinesOfZone(z);
    var h = '<div class="tc-blk" data-testid="tc-zone-machines"><h3>本区设备（'
      + ms.length + " 台）</h3>";
    if (!ms.length) {
      h += '<p class="tc-tip">这个区还没有设备。用下面的「分配设备」把机台挂进来。</p>';
    } else {
      h += '<ul class="tc-mlist">';
      ms.slice(0, 200).forEach(function (m) {
        h += '<li><span class="tc-mcode">' + esc(m.code) + "</span>"
          + '<span class="tc-mnm">' + esc(m.name || "") + "</span>"
          + '<span class="tc-mst">' + esc(m.status_display || m.status || "—") + "</span>"
          + '<button type="button" class="tc-btn tc-btn-xs" data-zact="remove-machine"'
          + ' data-mid="' + m.id + '" data-testid="tc-remove-' + esc(m.code) + '"'
          + (guard.ok ? "" : " disabled") + ">移出</button></li>";
      });
      h += "</ul>";
      if (ms.length > 200) h += '<p class="tc-tip">（列表只显示前 200 台）</p>';
    }
    return h + "</div>";
  }

  /* 候选设备：**只列本车间的**。
     后端 zone_assign_machines 用的是 `scoped(Machine)`（按"我可见的车间"），
     并不按"这个区的车间"拦 —— 也就是说它放得过去一台跨车间的设备。
     但文档写的是"跨车间一律拒绝"，且跨车间搬设备会把工单归属算歪。
     所以 UI 这边收窄到本车间；真有人要跨车间，先去改设备车间。 */
  function assignCandidates(z) {
    var zonePkNow = zoneRef(z);
    return state.machines.filter(function (m) {
      var inThis = zonePkNow && m.space_zone
        ? Number(m.space_zone) === Number(zonePkNow)
        : m.space_zone_code === z.code;
      if (inThis) return false;                     /* 已在本区的不必再"分配" */
      if (z.workshop && m.workshop !== z.workshop) return false;
      return true;
    });
  }

  function assignHtml(z, guard) {
    var a = state.assign;
    var h = '<div class="tc-blk" data-testid="tc-assign">';
    if (!a.open) {
      h += '<button type="button" class="tc-btn" data-zact="assign-open"'
        + ' data-testid="tc-assign-open"' + (guard.ok ? "" : " disabled") + ">分配设备…</button>";
      return h + "</div>";
    }
    var cands = assignCandidates(z);
    var pickedN = Object.keys(a.picked).filter(function (k) { return a.picked[k]; }).length;
    h += "<h3>分配设备到本区</h3>";
    h += '<p class="tc-tip">候选只列'
      + (z.workshop ? "「" + esc(wsLabel(z.workshop)) + "」" : "全部可见")
      + "的设备。" + (cands.length ? "" : "（没有可分配的设备）") + "</p>";
    /* autocomplete="off" 是**全站硬约定**（smoke 第 66 节守卫）：不加，浏览器会把
       登录名/上次输入当成"筛选词"自动填进来，用户会以为筛选坏了。 */
    h += '<input type="search" class="tc-search" data-aq="1" data-testid="tc-assign-q"'
      + ' autocomplete="off" placeholder="搜编号 / 名称" value="' + esc(a.q) + '">';
    h += '<ul class="tc-cands" data-testid="tc-assign-list">';
    cands.slice(0, 200).forEach(function (m) {
      var txt = (m.code + " " + (m.name || "")).toLowerCase();
      h += '<li class="tc-cand" data-txt="' + esc(txt) + '">'
        + '<label><input type="checkbox" autocomplete="off" data-amid="' + m.id + '"'
        + (a.picked[m.id] ? " checked" : "") + ">"
        + '<span class="tc-mcode">' + esc(m.code) + "</span>"
        + '<span class="tc-mnm">' + esc(m.name || "") + "</span>"
        + '<span class="tc-mst">' + esc(m.space_zone_code || "未挂区") + "</span></label></li>";
    });
    h += "</ul>";
    if (cands.length > 200) h += '<p class="tc-tip">（只列前 200 台，用搜索收窄）</p>';
    h += '<p class="tc-tip">已选 <b data-testid="tc-assign-count">' + pickedN + "</b> 台</p>";
    h += '<div class="tc-act-row">'
      + '<button type="button" class="tc-btn tc-act-primary" data-zact="assign-submit"'
      + ' data-testid="tc-assign-submit">分配到本区</button>'
      + '<button type="button" class="tc-btn" data-zact="assign-close"'
      + ' data-testid="tc-assign-close">收起</button>'
      + "</div>";
    return h + "</div>";
  }

  /* ---------------- 新建区（挂在"选中楼层"上） ---------------- */
  function floorPanelHtml(f, b) {
    var h = "<h2>楼层</h2>"
      + '<dl class="tc-ro">'
      + '<dt>楼层</dt><dd>' + esc(f.name || ((f.level + 1) + "F")) + "</dd>"
      + '<dt>楼栋</dt><dd>' + esc((b && b.code ? b.code + " " + (b.name || "") : "—")) + "</dd>"
      + '<dt>层高(mm)</dt><dd>' + (f.height || "—") + "</dd>"
      + '<dt>区域数</dt><dd>' + ((f.zones || []).length) + "</dd>"
      + "</dl>";
    h += '<div class="tc-blk" data-testid="tc-new-zone">';
    if (!state.newZone) {
      h += '<p class="tc-tip">新建的区立刻落库（没有草稿层），建完自动选中它。</p>'
        + '<button type="button" class="tc-btn tc-act-primary" data-zact="new-zone-open"'
        + ' data-testid="tc-new-zone-open">+ 在本层新建区</button>';
    } else {
      h += newZoneFormHtml();
    }
    h += "</div>" + msgHtml();
    return h;
  }

  function newZoneFormHtml() {
    var nz = state.newZone;
    var dis = nz.posting ? " disabled" : "";
    var h = '<div class="tc-zf" data-testid="tc-new-zone-form">';
    h += '<p class="tc-tip">编码建完不能改（它是外部引用的锚点），想清楚再填。</p>';
    h += fieldRow("编码", '<input type="text" maxlength="32" autocomplete="off" data-nz="code"'
      + ' data-testid="tc-nz-code" value="' + esc(nz.code) + '"' + dis + ">");
    h += fieldRow("名称", '<input type="text" maxlength="64" autocomplete="off" data-nz="name"'
      + ' data-testid="tc-nz-name" value="' + esc(nz.name) + '"' + dis + ">");
    h += fieldRow("类型", '<select data-nz="kind" data-testid="tc-nz-kind"' + dis + ">"
      + ZONE_KINDS.map(function (k) {
        return '<option value="' + k[0] + '"' + (nz.kind === k[0] ? " selected" : "") + ">"
          + k[1] + "</option>";
      }).join("") + "</select>");
    /* 车间下拉与区表单共用同一个 options 生成器：
       共用区（workshop=''）只有"不限车间"的账号能选（后端 93a4858 的判据），
       别人选了就是 403 —— 所以干脆不列给他。 */
    h += fieldRow("车间" + (workshopRequired() ? "（必填）" : ""),
      '<select data-nz="workshop" data-testid="tc-nz-workshop"' + dis + ">"
      + (workshopRequired()
        ? '<option value="">选择车间…</option>' : "")
      + workshopOptions(nz.workshop).filter(function (o) {
        /* workshopOptions 里"全厂共用"那项对有车间范围的账号不生成；这里再兜一次，
           防止以后有人改 workshopOptions 时把这项漏给别人。 */
        return workshopRequired() ? o.indexOf('value=""') < 0 : true;
      }).join("") + "</select>"
      + (workshopRequired()
        ? '<span class="tc-f-h">「全厂共用」区对所有车间可见，只有不限车间的账号'
          + '（管理员 / 管理层）能建；你的账号只能建本车间的区。</span>' : ""));
    h += '<div class="tc-2col">';
    ["ox", "oy", "w", "h"].forEach(function (k) {
      h += '<label class="tc-f"><span class="tc-f-l">'
        + (k === "ox" ? "X 坐标 (mm)" : k === "oy" ? "Y 坐标 (mm)"
           : k === "w" ? "宽 (mm)" : "深 (mm)")
        + '</span><input type="text" inputmode="numeric" autocomplete="off" data-nz="' + k
        + '" data-testid="tc-nz-' + k + '" value="' + esc(nz[k]) + '"' + dis + "></label>";
    });
    h += "</div>";
    h += '<div class="tc-act-row">'
      + '<button type="button" class="tc-btn tc-act-primary" data-zact="new-zone-submit"'
      + ' data-testid="tc-new-zone-submit"' + (nz.posting ? " disabled" : "") + ">"
      + (nz.posting ? "创建中…" : "创建区") + "</button>"
      + '<button type="button" class="tc-btn" data-zact="new-zone-cancel"'
      + ' data-testid="tc-new-zone-cancel"' + dis + ">取消</button>"
      + "</div>";
    return h + "</div>";
  }

  /* ================================================================
     右栏「物料流 · 全链路」（2026-11）
     ================================================================
     ## 它回答什么
     五个环节现在各自的量：收货 → 上架 → 存储 → 拣选 → 发货。
     数字是**同一份汇总**（后端按你的车间可见范围算），高亮的是**当前选中的区**
     处在哪一环 —— 这两件事口径不同，所以后端专门下发一句 `scope_note`，
     而它必须显示（判据 3）。

     ## 四条判据（改这块之前先读，它们比排版重要）

     1. **`null ≠ 0`。** 判"能不能显示数字"只许看 `*_applicable`：
        存储没有"今日"这个维度（`today=null` + `today_applicable=false`），
        而收货今天真没单是 `today=0` + `today_applicable=true`。
        两种在屏上必须长得不一样（`—` vs `0`）。
        **不许**用 `value === null` 反推、**更不许** `|| 0` —— 一个 `|| 0`
        就把"这一环没这个概念"变成"这一环今天为 0"，而且不报错。
     2. **`by_unit` 不许求和。** 库存横跨 kg / 个 / 万个 / 米 等 7 种写法，
        加出来的数**物理上不存在**。`mixed_unit=true` 时后端把 `current` 给 null，
        界面必须显示"N 种单位"，不许显示一个合计数。
     3. **`scope_note` 必须显示，且原样显示。** 后端按账号算两句之一
        （不限车间 → 全厂口径；有车间范围 → 你的可见范围汇总）。
        前端**不许**写死"全厂"两个字 —— 那在车间主任眼里就是假话。
     4. **接口挂了不许渲染空面板。** 空面板会被读成"这个环节没数据"。
        要有原因 + 重试；404 要说"不在你的可见范围内"，不许静默隐藏。

     ## 为什么是"单行 × 5"而不是表格（实测，不是口味）
     右栏内容宽 **290px**（320 − 28 padding − 2 边框）；一张 4 列表的自然宽是
     **610px** —— 放进右栏要横滚 320px。所以五个环节各占一行（左标签右数字）。
     存储块默认收起（两行：库存 / 库位），**展开时把另外四个压成一行摘要**：
     右栏是**整块滚动容器**（`.tc-side{overflow:auto}`），让"设备分配""数据点绑定"
     被推到两屏外，用户会以为它们没了。宁可让他多点一次"明细"。

     ## 顺序
     `stages` 的顺序由后端 `STAGE_ORDER` 决定，这里**不排序** ——
     按 key 排会把"收货→上架→存储→拣选→发货"这条链的顺序打乱，
     而界面上看起来仍然"有条链"（错得很安静）。
     ================================================================ */

  /* 数字显示：0 是业务值，null 是"没有这个概念"。这是判据 1 的唯一出口。 */
  function flowNum(v) {
    if (v === null || v === undefined || v === "") return "—";
    var n = Number(v);
    if (!isFinite(n)) return String(v);
    return n.toLocaleString("zh-CN", { maximumFractionDigits: 3 });
  }

  /* 判据 1 的实现：只看 `*_applicable`，**不看值是不是 null**。
     返回 null = "这一环没有这个概念"（调用方写 `—`）；0 原样返回。 */
  function flowMetric(value, applicable) {
    if (applicable === false) return null;
    return value;
  }

  function flowToday(st) {
    var v = flowMetric(st.today, st.today_applicable);
    if (v === null) return "—";
    return flowNum(v) + (st.unit ? " " + st.unit : "");
  }

  /* 紧凑行用：只要数不要单位（"收货 0 · 上架 0 …"） */
  function flowTodayShort(st) {
    var v = flowMetric(st.today, st.today_applicable);
    return v === null ? "—" : flowNum(v);
  }

  /* 存储：存量口径，没有"今日/待办"，也**不给合计**（判据 2）。 */
  function flowStorageLine(st) {
    var bits = [];
    if (st.mixed_unit) {
      bits.push("库存 " + ((st.by_unit || []).length) + " 种单位");
    } else if (st.current === 0 && !st.unit) {
      /* 一行库存都没有：0 是**业务值**（仓库就是空的），但单位也是 null ——
         编一个"件"会让人以为有 0 件货。 */
      bits.push("库存 0（还没有库存行）");
    } else {
      bits.push("库存 " + flowNum(st.current) + (st.unit ? " " + st.unit : ""));
    }
    var slots = st.slots || {};
    if (slots.total) {
      bits.push("库位 " + flowNum(slots.used) + "/" + flowNum(slots.total)
                + "（" + (Number(st.occupancy || 0) * 100).toFixed(1) + "%）");
    } else {
      /* 后端在"还没建库位"时给 occupancy=0.0（为了屏不黑），所以这里必须
         自己判 total==0，否则会显示"占用 0%"，而那读起来像"库位都空着"。 */
      bits.push("尚未建库位");
    }
    return bits.join(" · ");
  }

  /* 一行环节：标签 + 数字 + （本区高亮｜存储的"明细"按钮）。
     高亮不只靠颜色：还加一个字标"本区" + aria-current —— 色弱与读屏都要能判。 */
  function flowRow(st, on, extra) {
    var isStore = st.key === "storage";
    var val = isStore ? flowStorageLine(st) : flowToday(st);
    var pending = isStore ? "" : (function () {
      var p = flowMetric(st.pending, st.pending_applicable);
      return p === null ? "" : "待 " + flowNum(p);
    })();
    return '<div class="tc-flow-row' + (on ? " is-on" : "") + '"'
      + ' data-testid="tc-flow-stage" data-stage="' + esc(st.key) + '"'
      + (on ? ' aria-current="step"' : "") + '>'
      + '<span class="tc-flow-k">' + esc(st.label || st.key) + "</span>"
      /* 「本区」标**放在标签外面**：放进 40px 的标签格里会把"存储"挤成两行
         （实测 290px 下就是这样），一行字被折开比没有高亮更难看。 */
      + (on ? '<span class="tc-flow-on">本区</span>' : "")
      + '<span class="tc-flow-v">' + esc(val)
      + (pending ? '<span class="tc-flow-p">' + esc(pending) + "</span>" : "")
      + "</span>"
      + (extra || "")
      + "</div>";
  }

  function flowStoreDetail(st) {
    var by = (st.by_unit || []);
    var h = '<div class="tc-flow-detail" data-testid="tc-flow-store-detail">';
    if (!by.length) {
      h += '<p class="tc-flow-hint">还没有任何库存行（0 是业务值，不是"没实现"）。</p>';
    } else {
      h += '<ul class="tc-flow-units">' + by.map(function (u) {
        return "<li><span>" + esc(u.unit_display || u.unit || "未标注") + "</span><b>"
          + flowNum(u.quantity) + "</b></li>";
      }).join("") + "</ul>";
      if (st.mixed_unit && st.null_reason && st.null_reason.current) {
        h += '<p class="tc-flow-hint">' + esc(st.null_reason.current) + "</p>";
      }
    }
    h += '<div class="tc-act-row"><button type="button" class="tc-btn tc-btn-xs"'
      + ' data-flow="expand" data-testid="tc-flow-collapse">收起明细</button></div>';
    return h + "</div>";
  }

  /* 「截至」只从后端字符串里抠，**不做时区换算**（同顶栏 fmtAt 的理由：
     后端给的是带 +08:00 的本地时间，用 new Date() 按浏览器时区重算，
     值班员看到的时间会和后台/日报对不上）。 */
  function flowAsOf(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(String(iso || ""));
    return m ? (m[2] + "-" + m[3] + " " + m[4] + ":" + m[5]) : (iso || "—");
  }

  function flowSectionHtml() {
    if (!state.sel) return "";
    var f = state.flow;
    var h = '<section class="tc-blk tc-flow" data-testid="tc-flow">'
      + "<h3>物料流 · 全链路</h3>";

    if (f.status === "loading" || f.status === "idle") {
      return h + '<p class="tc-flow-hint" data-testid="tc-flow-loading">正在读取物料流…</p></section>';
    }
    if (f.status === "forbidden") {
      return h + '<p class="tc-flow-err" data-testid="tc-flow-forbidden">'
        + "该区域不在你的可见范围内（接口 404）。换一个区，或找管理员开通这个车间的权限。"
        + "</p></section>";
    }
    if (f.status === "err") {
      /* 判据 4：绝不渲染空面板 —— 空白会被读成"这个环节没数据"。 */
      return h + '<p class="tc-flow-err" data-testid="tc-flow-err">物料流数据取不到：'
        + esc(f.error || "未知原因") + "</p>"
        + '<div class="tc-act-row"><button type="button" class="tc-btn tc-btn-xs"'
        + ' data-flow="retry" data-testid="tc-flow-retry">重试</button></div></section>';
    }

    var d = f.data || {};
    var stages = d.stages || [];

    /* 判据 3：scope_note 原样显示。它是后端按账号算的两句话之一，
       前端写死"全厂口径"在有车间范围的账号上就是假话。 */
    h += '<p class="tc-flow-note" data-testid="tc-flow-scope">' + esc(d.scope_note || "") + "</p>";

    if (!d.zone) {
      h += '<p class="tc-flow-hint" data-testid="tc-flow-nozone">'
        + (f.noZoneReason === "unresolved"
          ? "这个区的标识还没解析出来（老数据），不高亮任何环节；数字仍是同一份汇总。"
          : "当前选的是楼层（没有具体区），不高亮任何环节；数字仍是同一份汇总。")
        + "</p>";
    }

    if (!stages.length) {
      return h + '<p class="tc-flow-err">接口没有返回环节清单（stages 为空）。点「重试」看看。</p></section>';
    }

    if (f.expanded) {
      var docs = stages.filter(function (s2) { return s2.key !== "storage"; });
      var store = stages.filter(function (s2) { return s2.key === "storage"; })[0];
      h += '<p class="tc-flow-compact" data-testid="tc-flow-compact">'
        + docs.map(function (s2) { return esc(s2.label) + " " + flowTodayShort(s2); }).join(" · ")
        + "</p>";
      if (store) h += flowStoreDetail(store);
    } else {
      stages.forEach(function (s2) {
        h += flowRow(s2, d.stage === s2.key, s2.key === "storage"
          ? '<button type="button" class="tc-btn tc-btn-xs tc-flow-more" data-flow="expand"'
            + ' data-testid="tc-flow-expand">明细</button>'
          : "");
      });
    }

    /* `basis` 是"这个数怎么来的"（哪个模型、什么过滤、什么时间范围）。
       用户问"12 是怎么来的"时要能照着它去库里数出来。
       为什么折进 details：五段口径文字 ≈ 10 行，常驻会把下面两块面板推走；
       而 `title` 是悬停才出的 —— 触摸屏没有 hover，等于没有（判据同样适用）。 */
    h += '<details class="tc-flow-why"><summary>口径 · 截至 ' + esc(flowAsOf(d.as_of)) + "</summary>"
      + stages.map(function (s2) {
        return "<p><b>" + esc(s2.label) + "</b>：" + esc(s2.basis || "—") + "</p>";
      }).join("")
      + "</details>";
    return h + "</section>";
  }

  /* 选中的区 → pk。拿不到 pk 不算错：接口不带 zone 也照常返回五个数字，
     只是不高亮（floor 选中、老 payload 都属于这一类）。 */
  function flowZonePk() {
    var s = state.sel;
    if (!s) return null;
    if (s.kind === "zone" || s.kind === "machine") return zoneRef(s.zone);
    return null;
  }

  /* 拉一次物料流。key 变了才拉；同一 key 不重复拉（renderSide 会被调用很多次）。 */
  function ensureFlow() {
    var s = state.sel;
    if (!s) return;
    var pk = flowZonePk();
    var reason = "";
    if (!pk) reason = (s.kind === "zone" || s.kind === "machine") ? "unresolved" : "floor";
    var key = pk ? ("z" + pk) : ("none:" + reason);
    if (state.flow.key === key && state.flow.status !== "idle") return;
    if (state.flow.loading) return;

    state.flow.key = key;
    state.flow.noZoneReason = reason;
    state.flow.status = "loading";
    state.flow.loading = true;
    var seq = ++state.flow.seq;
    var url = FLOW + (pk ? "?zone=" + encodeURIComponent(pk) : "");

    /* 自己写 fetch 而不用 fetchJson()：要区分 404（区不可见）与其它失败
       （`fetchJson` 把一切都折成 "HTTP 404" 的字符串，分不出来就只能猜）。 */
    fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (body) {
          return { status: r.status, body: body || {} };
        });
      })
      .then(function (res) {
        if (seq !== state.flow.seq) return;          /* 过期响应，别把 A 区的数写到 B 区上 */
        if (res.status === 404) {
          state.flow.status = "forbidden";
          state.flow.data = null;
          state.flow.error = res.body.message || res.body.detail || "区域不存在或无权访问";
        } else if (res.status >= 400 || (res.body && res.body.data === undefined && !res.body.stages)) {
          state.flow.status = "err";
          state.flow.error = res.body.message || res.body.detail || ("HTTP " + res.status);
        } else {
          state.flow.status = "ok";
          state.flow.data = res.body.data || res.body;
          state.flow.error = "";
        }
      })
      .catch(function (e) {
        if (seq !== state.flow.seq) return;
        state.flow.status = "err";
        state.flow.error = (e && e.message) ? e.message : String(e);
        /* **必须把旧数据丢掉**：请求失败之后，`state.flow.data` 里还是上一个区的那份。
           界面本身不会显示它（err 分支只画错误块），但 read-only 探针/以后任何
           消费方读到"zone=fabric"而 key 已经是 z14 —— 那是两个区的数据拼在一起。
           失败就是没有数据，不许留一份"看起来还能用"的。 */
        state.flow.data = null;
      })
      .then(function () {
        state.flow.loading = false;
        if (seq === state.flow.seq) renderSide();
      });
  }

  /* 说明：原来的 `todoSectionsHtml()` 在这里返回 `<section data-todo="flow" hidden>`，
     再由 renderSide 追加到面板末尾。物料流落地后它被 `flowSectionHtml()` 取代，
     且**插入点由 renderSide 决定**（布局 B）—— 所以这个函数已删除，不要再加回来：
     一个"只返回一块面板"的包装函数，只会让人多跳一次才知道它画在哪。
     同样**不要**再出现 `data-todo="asset-drawer"`：素材抽屉已改成浮层
     （static/js/twin_asset_drawer.js），留个空占位会让下一个人以为它还没做。 */

  function pendingBarHtml() {
    return '<div class="tc-pending" data-testid="tc-pending">'
      + "<p>当前对象还有<b>未保存的改动</b>。离开就会丢弃（库里不会变）。</p>"
      + '<div class="tc-act-row">'
      + '<button type="button" class="tc-btn tc-act-danger" data-zact="discard-leave"'
      + ' data-testid="tc-discard-leave">丢弃改动，去「' + esc(selName(state.pendingSel)) + "」</button>"
      + '<button type="button" class="tc-btn" data-zact="stay" data-testid="tc-stay">留下继续编辑</button>'
      + "</div></div>";
  }

  function renderSide() {
    var s = state.sel;
    if (!s) {
      els.side.innerHTML = "<h2>属性</h2>"
        + '<p class="tc-hint">点左侧区域，或画布上的设备</p>';
      return;
    }
    /* 物料流：key 变了才发请求（内部自己判），回来之后会再调一次 renderSide。
       放在拼 html 之前：这样第一次渲染时就能把"正在读取"那行画出来。 */
    ensureFlow();
    var html = state.pendingSel ? pendingBarHtml() : "";
    /* -------- 物料流插在哪（布局 B，team-lead 2026-11-01 裁决） --------
       阅读顺序：**静态属性 → 动态状态 → 明细**
         区/设备属性（我是谁、多大、属于哪个车间）
         → 物料流（我在链路哪一环、流量多少）
         → 本区设备（具体有谁）
         → 数据点绑定（最技术）
       为什么不放在面板末尾（第一版就是那样）：实测"本区设备"有 10 台时，
       末尾的物料流落在首屏之下 **378px** —— 而设备多的区恰恰是最需要看
       "这区在哪个环节"的仓库/车间。一个要滚半屏才找得到的面板，等于没有。
       为什么不做"顶部摘要 + 末尾详情"：同一事实两处呈现，迟早不一致。 */
    var mid = flowSectionHtml();
    if (s.kind === "machine") html += machinePanelHtml(s.machine, mid);
    else if (s.kind === "zone") html += zonePanelHtml(s.zone, s, mid);
    else html += floorPanelHtml(s.floor, s.building) + mid;
    /* 机器面板里已经有 notice，其它面板的 notice 单独补一行（拖动保存结果要在任何选中下可见） */
    if (s.kind !== "machine" && state.notice) {
      html += '<p class="tc-notice">' + esc(state.notice) + "</p>";
    }
    els.side.innerHTML = html;
  }

  /* ================================================================
     区的写操作（PATCH / DELETE / 分配 / 移出 / 新建）
     ================================================================
     统一的三个约定：
       1. 所有请求都走 sendJson() —— CSRF 头、错误信封解析只写一处；
       2. 失败一律显示后端 message 原文（detailOf），**不在前端自造文案**：
          后端已经把"编码重复 / 宽必须>0 / 只有本车间能改 / 还有 N 台设备"写清了；
       3. 成功后就地更新本地状态并重绘，**不整页重拉**：
          重拉会重置右侧草稿（用户刚敲的东西会没），而且树带 ETag，
          一次 PATCH 之后就必然要重下 15KB。
     ================================================================ */
  function initZoneForm(sel, keepMsg) {
    state.delConfirm = false;
    if (!keepMsg) state.zoneMsg = null;
    state.newZone = null;
    state.assign = { open: false, q: "", picked: {} };
    if (!sel || sel.kind !== "zone" || sel.zone.access === "none") {
      state.zoneForm = null;
      state.zoneOrig = null;
      return;
    }
    var z = sel.zone;
    var base = {
      name: z.name || "", kind: z.kind || "machine", workshop: z.workshop || "",
      ox: String(z.ox), oy: String(z.oy), w: String(z.w), h: String(z.h)
    };
    state.zoneForm = Object.assign({}, base);
    state.zoneOrig = Object.assign({}, base);
    /* z.id 缺失（老 payload）→ 按需补一次（见 zonePkByCode 上方注释）。
       回来之后只重渲染一次，不改变选中。 */
    if (!zoneRef(z) && zoneGuard(z).ok) {
      ensureZoneRef(z).then(function (pk) {
        rememberZoneId(z.code, pk);
        if (state.sel && state.sel.kind === "zone" && state.sel.zone.code === z.code) renderSide();
      });
    }
  }

  function zfNorm(v) { return String(v == null ? "" : v).trim(); }

  function zoneDirty() {
    if (!state.zoneForm || !state.zoneOrig) return false;
    for (var i = 0; i < ZF_KEYS.length; i++) {
      var k = ZF_KEYS[i];
      if (zfNorm(state.zoneForm[k]) !== zfNorm(state.zoneOrig[k])) return true;
    }
    return false;
  }

  function newZoneDirty() {
    var nz = state.newZone;
    return !!(nz && nz.touched && (zfNorm(nz.code) || zfNorm(nz.name)));
  }

  function formDirty() { return zoneDirty() || newZoneDirty(); }

  /* 数字字段要**分开报错**：直接 Number("") = 0 会把"宽没填"变成后端的
     "宽必须大于 0"，用户就去改别的字段了。所以这里先按"是否整数"校验一遍。 */
  function readNums(src, keys) {
    var out = {}, bad = null;
    keys.forEach(function (k) {
      var raw = zfNorm(src[k]);
      if (!/^-?\d+$/.test(raw)) { bad = bad || (ZF_NUM[k] || k); return; }
      out[k] = parseInt(raw, 10);
    });
    return { ok: !bad, bad: bad, values: out };
  }

  function sendJson(url, method, body) {
    return fetch(url, {
      method: method,
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
      body: body == null ? undefined : JSON.stringify(body)
    }).then(function (r) {
      /* 先读 body 再判 ok：后端把处置办法写在 message 里，body 读不到才回退状态码。 */
      return r.json().catch(function () { return {}; }).then(function (b) {
        return { ok: r.ok, status: r.status, body: b || {} };
      });
    }, function (e) {
      return { ok: false, status: 0,
               body: { message: "网络错误：" + (e && e.message ? e.message : e) } };
    });
  }

  /* 后端 message 是用户唯一能照着处置的那句话 —— 原样显示，不翻译。
     `fail()` 同时给 message 与 detail 两个别名，任取其一。 */
  function detailOf(res) {
    var b = res.body || {};
    return b.message || b.detail || ("HTTP " + res.status);
  }

  function machineById(id) {
    var hit = state.machines.filter(function (m) { return Number(m.id) === Number(id); })[0];
    return hit || null;
  }

  function applyRowToZone(z, row) {
    ["name", "kind", "workshop", "ox", "oy", "w", "h", "machine_count"].forEach(function (k) {
      if (row[k] !== undefined) z[k] = row[k];
    });
    if (row.id) z.id = Number(row.id);     /* 回填主键：之后不再走 code 降级反查 */
    if (row.kind) z.kind_display = kindLabel(row.kind);
    return z;
  }

  /* 把新区的行拼成"树上的区"形状插进楼层，避免为了"建完立刻选中它"再拉一次全树
     （一次 PATCH/POST 之后 revision 就变了，重拉必然重下 15KB）。
     ⚠ 这里**故意**没复制 site_api 的全部字段：display_mode / visible_machine_count
       的语义只在大屏用；本页只读 code/name/几何/access。加字段时别把整行囫囵塞进来。 */
  function insertZoneLocal(row, floor) {
    if (!row || !row.code || !floor) return null;
    var zone = {
      /* id 必须带上：POST 响应就是 `_zone_row()`，里面一定有 id。
         少了它，新建完立刻改名/删除就得靠 code 降级反查（会错配，见上方长注释）。 */
      id: row.id != null ? Number(row.id) : null,
      code: row.code, name: row.name || "", display: row.code, workshop: row.workshop || "",
      machine_count: row.machine_count || 0,
      visible_machine_count: row.machine_count || 0,
      props: { asrs: null }, kind: row.kind || "machine",
      kind_display: kindLabel(row.kind), ox: row.ox, oy: row.oy, w: row.w, h: row.h,
      access: "full", display_mode: "production"
    };
    floor.zones = floor.zones || [];
    floor.zones.push(zone);
    /* 与后端一致按 ox 排序：不然新建的区永远排在末尾，左树顺序和画布叠放顺序会分叉。 */
    floor.zones.sort(function (a, b) { return a.ox - b.ox; });
    renderTree();
    return zone;
  }

  function removeZoneLocal(code) {
    ((state.tree || {}).buildings || []).forEach(function (b) {
      (b.floors || []).forEach(function (f) {
        if (!f.zones) return;
        f.zones = f.zones.filter(function (z) { return z.code !== code; });
      });
    });
    renderTree();
  }

  /* 楼层 pk：`POST /zones/` 必填 `floor`。
     正常路径 = `floor.id`（99adfd9 起 site/tree 下发，空楼层也有 → 「这一层还没有区」
     时也能建第一个区）。下面的降级只为老 payload（304 命中 / 老标签页）保留：
     拿本层任一"已知 pk 的区" GET 一次 `/zones/<pk>/`，返回行里有 floor 字段
     （`_zone_row()` 五端点共用，所以这个字段一定有）。
     ⚠ 某层一个区都没有**且** payload 没 floor.id 时无解 —— 这种情况必须显式
       报错并指路（见 openNewZone 的文案），不能瞎猜一个 floor 去 POST
       （猜错的后果是把区建到别人楼层上，而且成功、不报错）。 */
  function floorKey(building, floor) {
    return (building && building.code ? building.code : "?")
      + "#" + (floor && floor.level != null ? floor.level : "?");
  }

  function ensureFloorId(building, floor) {
    var k = floorKey(building, floor);
    if (state.floorIds[k]) return Promise.resolve(state.floorIds[k]);
    if (floor && floor.id) {           /* 正常路径（99adfd9 之后的所有 payload） */
      state.floorIds[k] = Number(floor.id);
      return Promise.resolve(state.floorIds[k]);
    }
    var zones = (floor && floor.zones) || [];
    if (!zones.length) return Promise.resolve(null);
    var tryOne = function (i) {
      if (i >= zones.length) return Promise.resolve(null);
      var z = zones[i];
      var step = zoneRef(z) ? Promise.resolve(zoneRef(z)) : ensureZoneRef(z);
      return step.then(function (pk) {
        if (!pk) return tryOne(i + 1);
        return fetchJson(ZONES + pk + "/").then(function (d) {
          var row = (d && d.data) || d || {};
          if (row.floor) { state.floorIds[k] = row.floor; return row.floor; }
          return tryOne(i + 1);
        }).catch(function () { return tryOne(i + 1); });
      });
    };
    return tryOne(0);
  }

  /* 拖动"整个区"松手后的落库。与设备拖动（saveLayout）同一语义：
     **拖动中不写库，松手才 PATCH**；差别只有一处 —— 这里只发 ox/oy 两个键。
     为什么不发整对象：拖一下会把没改过的 name/kind/workshop 一起重发，
     既没必要，也会让"车间归属"那一道判据无端参与进来（见 saveZone 的 diff 注释）。 */
  function saveZoneLayout(zone, dxMm, dyMm) {
    var pk = zoneRef(zone);
    if (!pk) {
      state.zoneDrag = null;
      state.notice = "区域信息未加载完成，位置未保存（拖动已放弃）。";
      draw(); renderSide(); return;
    }
    var nextOx = Math.round(zone.ox + dxMm);
    var nextOy = Math.round(zone.oy + dyMm);
    state.savingZone = true;
    state.zoneMsg = { kind: "ok", text: "保存区位置中…" };
    renderSide();
    sendJson(ZONES + pk + "/", "PATCH", { ox: nextOx, oy: nextOy }).then(function (res) {
      state.savingZone = false;
      if (!res.ok) {
        /* 失败就把视觉还回去：留在"看着挪了、其实没落库"的样子，刷新时会突然跳回，
           用户会以为系统在乱改他的数据。所以这里只提示，不保留偏移。 */
        state.zoneMsg = { kind: "err", text: "区位置保存失败（已还原）：" + detailOf(res) };
        draw(); renderSide(); return;
      }
      var row = res.body.data || {};
      applyRowToZone(zone, row);
      /* 右栏草稿里那份 ox/oy 也要跟着更新，否则下一次「保存本区」会把旧值写回去。 */
      if (state.zoneForm && state.sel && state.sel.kind === "zone"
          && state.sel.zone.code === zone.code) {
        state.zoneForm.ox = String(zone.ox);
        state.zoneForm.oy = String(zone.oy);
        if (state.zoneOrig) {
          state.zoneOrig.ox = String(zone.ox);
          state.zoneOrig.oy = String(zone.oy);
        }
      }
      var warns = res.body.warnings || [];
      /* 判据 2 同款：相交只警告不阻断，但必须说清"已经存了"+"有几处警告"。 */
      state.zoneMsg = warns.length
        ? { kind: "warn", text: "已保存位置（x " + zone.ox + " / y " + zone.oy
            + " mm），但有 " + warns.length + " 处几何警告：" + warns.join("；") }
        : { kind: "ok", text: "已保存位置（x " + zone.ox + " / y " + zone.oy + " mm）" };
      draw(); renderSide();
    });
  }

  /* ---------------- 保存 / 删除 / 分配 / 移出 / 新建 ---------------- */
  function saveZone() {
    var s = state.sel;
    if (!s || s.kind !== "zone" || state.savingZone) return;
    var z = s.zone;
    var pk = zoneRef(z);
    if (!pk) {
      /* 时序兜底：面板可能先渲染出来、pk 还在路上（ensureZonePk 是异步的）。
         这里等它一次，而不是直接甩一句"定位不到 id"给用户 —— 那是内部细节。 */
      state.zoneMsg = { kind: "warn", text: "正在加载区域信息…" };
      renderSide();
      ensureZoneRef(z).then(function (got) {
        rememberZoneId(z.code, got);
        if (got) { state.zoneMsg = null; saveZone(); }
        else {
          state.zoneMsg = { kind: "err", text: "区域信息缺失（该区域没有设备、"
            + "也没有孪生节点）。点右上「刷新」再试一次；若一直是这句，说明后端空间树没下发区的 id。" };
          renderSide();
        }
      });
      return;
    }
    if (!zfNorm(state.zoneForm.name)) {
      state.zoneMsg = { kind: "err", text: "「名称」不能为空" }; renderSide(); return;
    }
    var nums = readNums(state.zoneForm, ["ox", "oy", "w", "h"]);
    if (!nums.ok) {
      state.zoneMsg = { kind: "err", text: "「" + nums.bad + "」必须填整数（毫米）" };
      renderSide(); return;
    }
    if (nums.values.w <= 0 || nums.values.h <= 0) {
      state.zoneMsg = { kind: "err", text: "宽和深都必须大于 0（当前 "
        + nums.values.w + " × " + nums.values.h + "）" };
      renderSide(); return;
    }
    /* ===== 只提交**真正改动过的字段**（diff），不整对象提交 =====
       两个理由，都不是洁癖：
       ① 后端从 93a4858 起对 PATCH 里的 `workshop` 也要过 `_check_workshop` 闸。
          整对象提交会把原值一并带上 —— 共用区（workshop=''）的不限车间账号
          （scope=all 但不是超管）改个**名字**就会被 403 挡住，界面上看起来像
          "改名需要权限"，其实是 workshop 那一项被判据拦了。这种 bug 极难归因。
       ② 语义上也只有改过的字段该被写：diff 让响应里的几何 warnings 只反映
          这次真动过的矩形，不会被"原样重发一遍"刷出来。 */
    var body = {};
    ZF_KEYS.forEach(function (k) {
      var cur = zfNorm(state.zoneForm[k]);
      if (cur === zfNorm(state.zoneOrig[k])) return;      /* 没动就不发 */
      body[k] = ZF_NUM[k] ? Number(cur) : cur;
    });
    if (!Object.keys(body).length) {
      state.zoneMsg = { kind: "ok", text: "没有改动，不需要保存" };
      renderSide(); return;
    }
    if (body.workshop === "" && workshopRequired()) {
      /* 兜底一道：有车间范围的账号把车间清空 = 想改成全厂共用区，后端会 403。
         在这里先拦一次并说清是谁能改，比让用户读一句 403 更省事。 */
      state.zoneMsg = { kind: "err",
        text: "只有" + SHOPS_ALL_WORD + "能把区域设为「全厂共用」（不填车间）—— "
          + "共用区对所有车间可见，且之后只有他们能修改或删除它。" };
      renderSide(); return;
    }
    state.savingZone = true; state.zoneMsg = null; renderSide();
    sendJson(ZONES + pk + "/", "PATCH", body).then(function (res) {
      state.savingZone = false;
      if (!res.ok) {
        /* 400 结构错误 / 403 权限 —— 原样显示后端那句中文（它写清了是哪一条）。 */
        state.zoneMsg = { kind: "err", text: detailOf(res) };
        renderSide(); return;
      }
      var row = res.body.data || {};
      rememberZoneId(z.code, row.id || pk);
      applyRowToZone(z, row);
      /* 用服务端返回的行覆盖草稿与快照：取整、被校验改写都以服务端为准，
         否则"下一次改动从错的基准开始"会累积偏差。 */
      state.zoneForm = {
        name: row.name, kind: row.kind, workshop: row.workshop || "",
        ox: String(row.ox), oy: String(row.oy), w: String(row.w), h: String(row.h)
      };
      state.zoneOrig = Object.assign({}, state.zoneForm);
      var warns = res.body.warnings || [];
      /* 判据 2：warnings 存在 = **保存已经成功**。文案必须同时说清这两件事，
         否则要么被当成失败（用户重试 → 覆盖别人的改动），要么被忽略（现场互相压区）。 */
      state.zoneMsg = warns.length
        ? { kind: "warn", text: "已保存，但有 " + warns.length + " 处几何警告（不影响落库）："
            + warns.join("；") }
        : { kind: "ok", text: res.body.message || "已保存" };
      renderTree(); draw(); renderSide();
    });
  }

  function doDeleteZone() {
    var s = state.sel;
    if (!s || s.kind !== "zone") return;
    var z = s.zone;
    var pk = zoneRef(z);
    if (!pk) {
      state.delConfirm = false;
      state.zoneMsg = { kind: "warn", text: "正在加载区域信息…" };
      renderSide();
      ensureZoneRef(z).then(function (got) {
        rememberZoneId(z.code, got);
        if (got) { state.zoneMsg = null; doDeleteZone(); }
        else {
          state.zoneMsg = { kind: "err", text: "区域信息缺失，无法删除。" };
          renderSide();
        }
      });
      return;
    }
    state.delConfirm = false;
    state.savingZone = true;
    renderSide();
    sendJson(ZONES + pk + "/", "DELETE", null).then(function (res) {
      state.savingZone = false;
      if (!res.ok) {
        /* 409：后端把"还有 N 台设备 / N 个孪生节点"写清了 —— 原样显示。
           **绝不在前端自己数**：前端只有"我可见的"设备，后端数的是全部；
           前端报的数字会偏小，用户会以为删得掉，点了才发现不行。
           同时给出下一步（打开分配面板），而不是留一句死话。 */
        state.zoneMsg = {
          kind: "err", text: detailOf(res),
          action: res.status === 409 ? "assign" : ""
        };
        if (res.status === 409) state.assign = { open: true, q: "", picked: {} };
        renderSide(); return;
      }
      var back = { kind: "floor", floor: s.floor, building: s.building };
      rememberZoneId(z.code, null);
      removeZoneLocal(z.code);
      setSel(back);                     /* 区没了，选中退到楼层（不能停在一个不存在的区上） */
      state.zoneMsg = { kind: "ok", text: res.body.message || "区域已删除" };
      renderSide();
    });
  }

  function removeMachineFromZone(mid) {
    var s = state.sel;
    if (!s || s.kind !== "zone") return;
    var z = s.zone;
    var pk = zoneRef(z);
    if (!pk) {
      /* 与 saveZone 同一条时序兜底：pk 还在路上就等它一次，别让用户看内部错误。 */
      state.zoneMsg = { kind: "warn", text: "正在加载区域信息…" };
      renderSide();
      ensureZoneRef(z).then(function (got) {
        rememberZoneId(z.code, got);
        if (got) { state.zoneMsg = null; removeMachineFromZone(mid); }
        else {
          state.zoneMsg = { kind: "err", text: "区域信息缺失，无法移出设备。" };
          renderSide();
        }
      });
      return;
    }
    sendJson(ZONES + pk + "/machines/" + encodeURIComponent(mid) + "/", "DELETE", null)
      .then(function (res) {
        if (!res.ok) {
          state.zoneMsg = { kind: "err", text: detailOf(res) };
          renderSide(); return;
        }
        /* 后端做的是 `space_zone = NULL`（**不删设备**），本地照做一遍。
           然后 machine_count 减 1 —— 不重拉树，避免把右侧草稿冲掉。 */
        state.machines.forEach(function (m) {
          if (Number(m.id) === Number(mid)) { m.space_zone = null; m.space_zone_code = null; }
        });
        if (z.machine_count != null) z.machine_count = Math.max(0, z.machine_count - 1);
        state.zoneMsg = { kind: "ok", text: res.body.message || "已移出本区" };
        renderTree(); draw(); renderSide();
      });
  }

  function assignSubmit() {
    var s = state.sel;
    if (!s || s.kind !== "zone") return;
    var z = s.zone;
    var pk = zoneRef(z);
    if (!pk) {
      state.zoneMsg = { kind: "warn", text: "正在加载区域信息…" };
      renderSide();
      ensureZoneRef(z).then(function (got) {
        rememberZoneId(z.code, got);
        if (got) { state.zoneMsg = null; assignSubmit(); }
        else {
          state.zoneMsg = { kind: "err", text: "区域信息缺失，无法分配设备。" };
          renderSide();
        }
      });
      return;
    }
    var ids = Object.keys(state.assign.picked)
      .filter(function (k) { return state.assign.picked[k]; })
      .map(function (k) { return Number(k); });
    if (!ids.length) {
      state.zoneMsg = { kind: "err", text: "先勾选要分配的设备（上面列表的复选框）" };
      renderSide(); return;
    }
    state.zoneMsg = null;
    renderSide();
    sendJson(ZONES + pk + "/machines/", "POST", { machine_ids: ids }).then(function (res) {
      if (!res.ok) {
        state.zoneMsg = { kind: "err", text: detailOf(res) };
        renderSide(); return;
      }
      var d = res.body.data || {};
      var skipped = d.skipped || [];
      var movedIds = ids.filter(function (id) {
        return !skipped.some(function (x) { return Number(x.id) === Number(id); });
      });
      state.machines.forEach(function (m) {
        if (movedIds.indexOf(Number(m.id)) >= 0) {
          m.space_zone = pk;
          m.space_zone_code = z.code;
        }
      });
      if (z.machine_count != null) z.machine_count = z.machine_count + movedIds.length;
      state.assign = { open: false, q: "", picked: {} };
      var text = "已分配 " + (d.moved != null ? d.moved : movedIds.length) + " 台";
      if (skipped.length) {
        /* skipped 必须逐条给原因：静默丢掉的话，用户会以为"点了没反应"然后重复点。 */
        text += "；跳过 " + skipped.length + " 台：" + skipped.map(function (x) {
          var mm = machineById(x.id);
          return (mm ? mm.code : ("#" + x.id)) + "（" + (x.reason || "未说明原因") + "）";
        }).join("、");
      }
      state.zoneMsg = { kind: skipped.length ? "warn" : "ok", text: text };
      renderTree(); draw(); renderSide();
    });
  }

  function openNewZone() {
    var s = state.sel;
    if (!s || s.kind !== "floor") return;
    var f = s.floor;
    var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    (f.zones || []).forEach(function (z) {
      minX = Math.min(minX, z.ox); minY = Math.min(minY, z.oy);
      maxX = Math.max(maxX, z.ox + z.w); maxY = Math.max(maxY, z.oy + z.h);
    });
    var empty = !isFinite(minX);
    var w = 40000, hh = 30000;
    var ox = empty ? 0 : Math.round((minX + maxX) / 2 - w / 2);
    var oy = empty ? 0 : Math.round((minY + maxY) / 2 - hh / 2);
    /* 默认值的两条讲究（都是为了"新建完第一眼别看到一堆警告"）：
       ① 原点不落在负数上 —— 负原点必然带一条几何警告，一进来就带警告会让人
          以为系统在报错。贴不贴边是人的决定，不该是默认值的决定。
       ② 中央已经被别的区占满时（现场楼层通常是铺满的，实测 8#1F 中央压着 6 个区），
          **平移到最右侧区的右边 2m**。警告是真话，但那是"你放错了"的话，
          不该由默认值替用户说出来 —— 让用户自己决定放哪儿，而不是先替他犯错。 */
    ox = Math.max(0, ox); oy = Math.max(0, oy);
    var covers = function (x, y) {
      return (f.zones || []).some(function (z) {
        return x < z.ox + z.w && x + w > z.ox && y < z.oy + z.h && y + hh > z.oy;
      });
    };
    if (!empty && covers(ox, oy)) {
      ox = Math.max(0, Math.round(maxX) + 2000);
      oy = Math.max(0, Math.round(minY));
    }
    var defWs = "";
    (f.zones || []).some(function (z) {
      if (z.workshop) { defWs = z.workshop; return true; }
      return false;
    });
    var ws = selectableWorkshops();
    /* 只有一项可选就直接选上（少一次必填错误）；不限车间的账号留空，
       让他自己决定是不是要建共用区。 */
    if (!defWs && ws.length === 1) defWs = ws[0].code;
    state.zoneMsg = null;
    state.newZone = {
      code: "", name: "", kind: "machine", workshop: defWs,
      ox: String(ox), oy: String(oy), w: String(w), h: String(hh),
      touched: false, posting: false, floorId: null
    };
    renderSide();
    ensureFloorId(s.building, f).then(function (fid) {
      if (!state.newZone) return;         /* 期间用户已经取消了 */
      state.newZone.floorId = fid;
      if (!fid) {
        /* 显式指路，不写"操作失败"：这条分支只会在"老 payload 没有 floor.id
           且这一层一个区都没有"时走到（正常路径 floor.id 一定有）。
           说清缺什么、下一步做什么，别让人去猜。 */
        state.zoneMsg = { kind: "err",
          text: "无法确定该楼层的标识，因此不能在本层新建区。"
            + "请先点右上「刷新」（后端已下发楼层 id，刷新后就能建）；"
            + "若刷新后仍不行，请联系管理员。" };
      }
      renderSide();
    });
  }

  function submitNewZone() {
    var nz = state.newZone;
    if (!nz || nz.posting) return;
    var msg = null;
    if (!zfNorm(nz.code)) msg = "「编码」必填（它是外部引用的锚点，建完不能改）";
    else if (!zfNorm(nz.name)) msg = "「名称」必填";
    var nums = readNums(nz, ["ox", "oy", "w", "h"]);
    if (!msg && !nums.ok) msg = "「" + nums.bad + "」必须填整数（毫米）";
    if (!msg && nums.values.w <= 0) msg = "「宽」必须大于 0";
    if (!msg && nums.values.h <= 0) msg = "「深」必须大于 0";
    /* 车间必填只对"明确有车间范围"的账号成立：空车间 = 全厂共用区，
       后端 93a4858 的 `_check_workshop` 会 403。前端这一条只是提前拦住，
       真正判据仍在后端 —— 文案写"谁能建"，不写"你没有权限"。 */
    if (!msg && workshopRequired() && !zfNorm(nz.workshop)) {
      msg = "请选择车间：「全厂共用」区（对所有车间可见的那个）只有"
        + SHOPS_ALL_WORD + "能建；你的账号只能建本车间的区。";
    }
    if (!msg && !nz.floorId) {
      msg = "无法确定该楼层的标识，不能新建。请点右上「刷新」后重试；仍不行请联系管理员。";
    }
    if (msg) { state.zoneMsg = { kind: "err", text: msg }; renderSide(); return; }

    var s = state.sel;
    nz.posting = true; state.zoneMsg = null; renderSide();
    sendJson(ZONES, "POST", {
      floor: nz.floorId, code: zfNorm(nz.code), name: zfNorm(nz.name), kind: nz.kind,
      workshop: zfNorm(nz.workshop),
      ox: nums.values.ox, oy: nums.values.oy, w: nums.values.w, h: nums.values.h
    }).then(function (res) {
      nz.posting = false;
      if (!res.ok) {
        /* 400：编码重复 / 名称空 / 宽深≤0 —— 后端的话原样显示，不自己编。 */
        state.zoneMsg = { kind: "err", text: detailOf(res) };
        renderSide(); return;
      }
      var row = res.body.data || {};
      rememberZoneId(row.code, row.id);
      var warns = res.body.warnings || [];
      state.newZone = null;
      var zone = insertZoneLocal(row, s.floor);
      if (!zone) { renderSide(); return; }
      setSel({ kind: "zone", zone: zone, floor: s.floor, building: s.building });
      state.zoneMsg = warns.length
        ? { kind: "warn", text: "已创建，但有 " + warns.length + " 处几何警告（不影响落库）："
            + warns.join("；") }
        : { kind: "ok", text: res.body.message || "区域已创建" };
      renderSide();
    });
  }

  /* ---------------- M5 发布到大屏（docs/twin_m5_publish.md §2.2 / §2.4） ----------------
     这一页本身不持有"版本"：版本住在模型资产线（TwinAssetVersion）。
     所以发布 = 「选 target + 选一版 + 落一条流水」，三步都要走服务端，前端只做呈现。

     ## 版本清单从哪来（实测依据）
     `GET /api/v1/twin/screens/<target>/options/` 返回
       {items:[{id, asset_id, name, version_no, published_at}], current_version_id, can_manage}
     items 是**已经筛过可发布条件**的候选（published / import_confirmed / 非 staging /
     有转换成功的 job），与 POST 的校验条件同源 —— 有清单就不该让用户手抄 version_id，
     因此这里走「版本下拉 + 发布」两步，而不是"发布当前已选版本"的降级路线。

     ## 为什么不用 can_manage 提前灰掉按钮
     权限的**唯一判据在服务端**（POST 失败会回 detail）。前端按 can_manage 再判一次，
     等于把同一条规则写两遍；哪天后端放宽了，界面还会拦着人。宁可让用户点一下，
     读到后端那句"无权限"—— 那句话比一个灰按钮更有信息量。
  */
  var SCREENS = "/api/v1/twin/screens/";

  function screenUrl(target, tail) {
    return SCREENS + encodeURIComponent(target) + "/" + tail;
  }

  /* 直接从服务端字符串里抠 "MM-DD HH:mm"，**不做时区换算**：
     后端给的是带 +08:00 的时间；若用 new Date() 让浏览器按本地时区重算，
     值班员看到的时间会和后台/日报对不上（跨时区办公时尤其明显）。
     状态行是用来核对的，不是用来好看的 —— 原样呈现服务端那句话。 */
  function fmtAt(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(String(iso || ""));
    return m ? (m[2] + "-" + m[3] + " " + m[4] + ":" + m[5]) : (iso || "—");
  }

  function setPubMsg(kind, text) {
    if (!els.pubMsg) return;
    if (!text) {
      els.pubMsg.hidden = true;
      els.pubMsg.textContent = "";
      els.pubMsg.className = "tc-pub-msg";
      return;
    }
    els.pubMsg.hidden = false;
    els.pubMsg.className = "tc-pub-msg k-" + kind;
    els.pubMsg.textContent = text;
  }

  /* 状态行：`已发布 twin-R0003 · 10-31 20:30 · admin`；没有记录时 `尚未发布`。 */
  function renderPubState(payload) {
    var cur = payload && payload.current;
    if (!els.pubState) return;
    els.pubState.classList.remove("is-err");
    if (!cur) {
      /* `screen_version_id` = 大屏指针上配的那一版（后端专门多返回这个字段）。
         为什么不能只写"尚未发布"：仓库大屏明明在放一版场景，界面却说"尚未发布"，
         参观时客户问"这一版哪天发的"，这句话就变成了打自己脸。
         指针上有版本、流水里没有记录，是"配过但没走过发布流程"，得说清楚。 */
      var sid = payload && payload.screen_version_id;
      els.pubState.textContent = "尚无发布记录";
      if (sid) {
        /* 只写版本号、不写资产名：资产名可能很长（见下面的版本下拉，那里给全称），
           状态行是"一眼扫过去"的位置，长了就会把 .tc-stat 挤到第二行。 */
        els.pubState.textContent = "大屏当前使用 " + versionLabelOf(sid, true) + " · 尚无发布记录";
      }
      els.pubState.title = "";
      return;
    }
    els.pubState.textContent = "已发布 " + (cur.publish_no || "—")
      + " · " + fmtAt(cur.published_at)
      + " · " + (cur.published_by || "—");
    /* title 只是锦上添花（鼠标可见），不影响上面那句主文案 —— 触摸屏没有 hover，
       所以"哪一版"这个信息不能只放在 title 里，版本下拉里另有「· 大屏当前」标记。 */
    els.pubState.title = "当前版本 " + (cur.version_no || ("#" + cur.version_id));
  }

  /* 版本 id → 可读标签（用 options 那份清单，不另拉接口）。
     short=true 只给 version_no：状态行放不下资产名，全称在版本下拉里。 */
  function versionLabelOf(id, short) {
    var hit = (state.pub.items || []).filter(function (v) {
      return String(v.id) === String(id);
    })[0];
    if (!hit) return "#" + id;
    if (short) return hit.version_no || ("#" + hit.id);
    return (hit.version_no || ("#" + hit.id)) + (hit.name ? " " + hit.name : "");
  }

  /* keepValue：发布成功/刷新时保留用户已选的版本；切 target 时按最新重新选。 */
  function loadPublishOptions(keepValue) {
    var target = state.pub.target;
    var keep = keepValue ? (els.pubVersion && els.pubVersion.value) : "";
    els.pubVersion.disabled = true;
    els.pubVersion.innerHTML = '<option value="">读取中…</option>';
    fetchJson(screenUrl(target, "options/")).then(function (d) {
      if (target !== state.pub.target) return;   /* 期间切了屏 → 丢弃过期响应 */
      state.pub.items = (d && d.items) || [];
      state.pub.currentVersionId = d ? d.current_version_id : null;
      if (!state.pub.items.length) {
        els.pubVersion.innerHTML = '<option value="">（没有可发布版本）</option>';
        els.pubVersion.disabled = true;
        setPubMsg("warn", "没有可发布的版本：先去模型资产里选一版、完成转换并勾选「已确认导入」，再回来发布。");
        return;
      }
      els.pubVersion.innerHTML = state.pub.items.map(function (v) {
        return '<option value="' + Number(v.id) + '">'
          + esc((v.version_no || ("#" + v.id)) + (v.name ? " " + v.name : "")
                + (v.id === state.pub.currentVersionId ? " · 大屏当前" : ""))
          + "</option>";
      }).join("");
      els.pubVersion.disabled = false;
      /* 默认选最新发布的一版（options 已按 -published_at,-id 排序）：
         发新版是大屏配置页上最常见的动作，默认值就该指向它。
         "哪一版"不会靠猜 —— 下拉里同时标了「· 大屏当前」。 */
      var ok = keep && state.pub.items.some(function (v) {
        return String(v.id) === String(keep);
      });
      els.pubVersion.value = String(ok ? keep : state.pub.items[0].id);
      /* 状态行里那句"大屏当前指向 v1 …"要用版本号而不是 #id，
         所以清单到了之后再渲染一次（在此之前只能显示 #id）。 */
      if (state.pub.last) renderPubState(state.pub.last);
    }).catch(function (e) {
      if (target !== state.pub.target) return;
      state.pub.items = [];
      els.pubVersion.innerHTML = '<option value="">读取失败</option>';
      els.pubVersion.disabled = true;
      setPubMsg("err", "读不到可发布版本：" + (e && e.message ? e.message : e));
    });
  }

  function loadPublishStatus() {
    var target = state.pub.target;
    els.pubState.textContent = "读取中…";
    els.pubState.classList.remove("is-err");
    return fetch(screenUrl(target, "publish/"), { credentials: "same-origin",
      headers: { Accept: "application/json" } })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (d) {
        if (target !== state.pub.target) return;   /* 过期响应，别把 A 屏的状态写到 B 屏上 */
        state.pub.last = d;
        renderPubState(d);
      })
      .catch(function (e) {
        if (target !== state.pub.target) return;
        /* 读不到状态 ≠ 没有发布记录。写成"尚未发布"是撒谎 ——
           用户会以为要重发一遍，而那正好会多一条流水。所以显式报错 + 错误色。
           （这也让"后端还没上线"这件事在界面上一眼可见，而不是伪装成空状态。） */
        els.pubState.textContent = "状态读取失败（" + (e && e.message ? e.message : e) + "）";
        els.pubState.classList.add("is-err");
        els.pubState.title = "";
      });
  }

  function publishToScreen() {
    if (state.pub.posting) return;      /* 见下方"为什么必须禁止连点" */
    var vid = Number(els.pubVersion.value || 0);
    var target = state.pub.target;
    if (!vid) {
      setPubMsg("warn", "先选一版再发布：去模型资产里选一版，完成转换并确认导入后才会出现在上面的下拉里。");
      return;
    }
    /* 为什么请求期间必须 disabled + 改文案：
       发布是**只增不改**的写动作（append-only 流水），seq 由服务端递增。
       一次点击要跨两个往返，用户看不到任何反馈时最常见的反应就是再点一下；
       虽然后端对"同版本重复发"会回 unchanged 兜住，但换成"选了另一版"的连点
       就会实实在在地写进两条记录，历史立刻失真。所以这里在**前端就掐断**，
       而不是依赖后端去猜哪一次是手抖。 */
    state.pub.posting = true;
    els.pubGo.disabled = true;
    els.pubGo.textContent = "发布中…";
    setPubMsg("", "");
    fetch(screenUrl(target, "publish/"), {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
      body: JSON.stringify({ version_id: vid })
    }).then(function (r) {
      /* 先读 body 再判 ok：后端把"无权限 / 未转换 / 未确认导入"的处置办法写在
         detail 里，body 读不到才回退成 HTTP 状态码。 */
      return r.json().catch(function () { return {}; }).then(function (b) {
        if (!r.ok) throw new Error((b && b.detail) || ("HTTP " + r.status));
        return b || {};
      });
    }).then(function (b) {
      if (b.unchanged) {
        /* 为什么 unchanged 不能当成功显示：
           unchanged 的语义是"大屏已经在用这一版，什么都没变"——服务端**没有写流水**
           （见文档 §2.3，否则点两次就多两条记录）。这时报"发布成功"，用户会以为
           产生了一条新发布，回头在历史里找不到，就会怀疑流水丢了。
           所以要单独一句提示，且用提醒色而不是成功色。 */
        setPubMsg("warn", "内容未变化，无需重发（没有写入新的发布记录）。");
      } else {
        var okText = "已发布 " + (b.publish_no || "")
          + (b.version_no ? "（" + b.version_no + "）" : "");
        /* `root_component_reset` = 大屏入口组件被置空（后端在"旧入口属于上一版"时才置）。
           为什么必须说出来：这是**成功路径上的静默变更** —— 返回 201、流水也写了，
           但大屏的入口组件被清掉了。操作员看到"已发布"就会以为"跟原来一样，只是换了文件"，
           然后到现场发现大屏换了入口，而那时已经没人记得是哪次发布干的。
           与"失败要显示 detail 原文"是同一类要求：状态被动过，就得有人说。
           字段是后端多返回的可选值，不存在就不显示（后端回退时这里不会出错）。 */
        if (b.root_component_reset) {
          okText += "；大屏入口组件已重置（原入口属于上一版，需重新指定）";
        }
        setPubMsg("ok", okText);
        /* 成功后重拉选项：current_version_id 变了，下拉里的「· 大屏当前」标记
           也要跟着换，否则界面在指着上一版说"大屏当前"。保留用户已选的值。 */
        loadPublishOptions(true);
      }
      /* 状态行一律重新问后端，不用响应体自己拼：
         unchanged 时响应体里到底是"新记录"还是"被挡住的那条"，契约没保证。 */
      return loadPublishStatus();
    }).catch(function (e) {
      /* 后端 detail 原文照搬，不做翻译：它已经写清了是权限、未转换还是未确认导入，
         翻译成"发布失败"会把三种完全不同的处置办法抹平成一句废话。 */
      setPubMsg("err", (e && e.message ? e.message : String(e)));
    }).then(function () {
      state.pub.posting = false;
      els.pubGo.disabled = false;
      els.pubGo.textContent = "发布到大屏";
    });
  }

  /* ---------------- 只读探针（给自动化验收用） ----------------
     为什么要有它：区拖拽手柄是 canvas 里画的 18×18 像素小块，DOM 里**没有元素**，
     自动化脚本没法用选择器点它，只能靠"算坐标"——而坐标来自 canvas 内部的缩放
     (`layout`)，外部拿不到。没有这个只读出口，这条功能的验收就只能靠肉眼。
     约束（写在这里防止后来人扩坏）：
       · **只读**：不提供任何写方法，页面自身的交互仍然只走 DOM 事件；
       · 不改变渲染：调用它不触发重绘、不发请求；
       · 只给几何与状态快照，不给整份 state（避免有人拿它当第二套状态源）。 */
  window.__tcProbe = function () {
    var f = state.floor && state.floor.floor;
    var r = els.canvas ? els.canvas.getBoundingClientRect() : { x: 0, y: 0, width: 0, height: 0 };
    return {
      layout: layout ? { s: layout.s, ox: layout.ox, oy: layout.oy } : null,
      gripSize: GRIP,
      /* 权限判据的三个只读快照 —— 给"边界用例"证明"读的是权威字段、不是数设备"：
         · workshopsAll        : /auth/me 的 workshops_all（true/false/null）
         · visibleWorkshops    : 旧的推断法会用的那个集合（可能少车间）
         · allWorkshopsCount   : /mdm/enums 的车间总数（推断法就是拿它比长度） */
      workshopsAll: state.workshopsAll,
      visibleWorkshops: visibleWorkshops(),
      allWorkshopsCount: state.workshops.length,
      canvas: { x: r.x, y: r.y, w: r.width, h: r.height },
      sel: state.sel
        ? { kind: state.sel.kind, zone: state.sel.zone && state.sel.zone.code }
        : null,
      zoneDrag: state.zoneDrag
        ? { code: state.zoneDrag.zone.code,
            dx: Math.round(state.zoneDrag.dx), dy: Math.round(state.zoneDrag.dy) }
        : null,
      zones: ((f && f.zones) || []).map(function (z) {
        return { id: z.id, code: z.code, name: z.name, ox: z.ox, oy: z.oy,
                 w: z.w, h: z.h, machines: machinesOfZone(z).length };
      }),
      /* 素材抽屉的快照（它自己也是只读探针，这里只是并进来，
         免得验收脚本要记两个入口）。抽屉没挂上时为 null。 */
      drawer: (typeof window.__tcAssetDrawer === "object" && window.__tcAssetDrawer)
        ? window.__tcAssetDrawer.probe() : null,
      /* 右栏物料流的快照。只给"能不能对账"所需的字段：数值 + applicable +
         stage 高亮 + scope_note；**不给 basis 全文**（那是给人读的口径，
         自动化只需要知道它在不在）。 */
      flow: {
        key: state.flow.key,
        status: state.flow.status,
        error: state.flow.error,
        noZoneReason: state.flow.noZoneReason,
        expanded: state.flow.expanded,
        zone: (state.flow.data && state.flow.data.zone)
          ? { id: state.flow.data.zone.id, code: state.flow.data.zone.code,
              kind: state.flow.data.zone.kind } : null,
        stage: state.flow.data ? state.flow.data.stage : null,
        scopeNote: state.flow.data ? state.flow.data.scope_note : "",
        asOf: state.flow.data ? state.flow.data.as_of : "",
        stages: ((state.flow.data && state.flow.data.stages) || []).map(function (x) {
          return { key: x.key, label: x.label,
                   today: x.today, todayApplicable: x.today_applicable,
                   pending: x.pending, pendingApplicable: x.pending_applicable,
                   unit: x.unit, current: x.current, mixedUnit: !!x.mixed_unit,
                   byUnitCount: (x.by_unit || []).length,
                   slotsUsed: x.slots ? x.slots.used : null,
                   slotsTotal: x.slots ? x.slots.total : null,
                   occupancy: x.occupancy === undefined ? null : x.occupancy };
        })
      }
    };
  };

  /* ---------------- 初始化 ---------------- */
  function init() {
    els.tree = document.getElementById("tcTree");
    els.stat = document.getElementById("tcStat");
    els.canvas = document.getElementById("tcCanvas");
    els.empty = document.getElementById("tcEmpty");
    els.side = document.getElementById("tcSide");
    if (!els.canvas) return;

    /* M5 发布区（顶栏）。缺元素就整段跳过 —— 老页面/别的模板复用这份脚本时
       不该因为少一个下拉就把画布也搞崩。 */
    els.pubTarget = document.getElementById("tcPubTarget");
    els.pubVersion = document.getElementById("tcPubVersion");
    els.pubGo = document.getElementById("tcPubGo");
    els.pubState = document.getElementById("tcPubState");
    els.pubMsg = document.getElementById("tcPubMsg");
    if (els.pubTarget && els.pubGo) {
      state.pub.target = els.pubTarget.value || "warehouse";
      els.pubTarget.addEventListener("change", function () {
        state.pub.target = els.pubTarget.value || "warehouse";
        state.pub.last = null;      /* 换屏了，旧屏的状态不能再拿来渲染 */
        setPubMsg("", "");
        /* 两块屏的版本清单与发布记录各自独立，切屏必须两样都重拉 ——
           只拉一样会出现"仓库大屏的版本配着数字孪生大屏的状态"。 */
        loadPublishOptions(false);
        loadPublishStatus();
      });
      els.pubGo.addEventListener("click", publishToScreen);
      /* 素材抽屉里点完「审核发布」之后，这个下拉必须立刻跟着变 ——
         否则抽屉刚说"可以发布了"，顶栏还停在旧清单，用户会以为没生效。
         为什么走事件而不是直接调用：抽屉是独立 ES 模块，这份脚本是 IIFE、
         没有导出；事件是两套代码之间唯一不需要互相依赖的接口
         （派发方见 static/js/twin_asset_drawer.js::afterPublishChanged）。 */
      window.addEventListener("tc:publish-options-changed", function () {
        loadPublishOptions(true);      /* true：保留用户已选的版本 */
        loadPublishStatus();
      });
      loadPublishOptions(false);
      loadPublishStatus();
    }

    els.tree.addEventListener("click", els.treeClick);

    /* M3：右栏"数据绑定"的交互（事件委托到侧栏，重渲染不会丢监听） */
    els.side.addEventListener("click", function (ev) {
      var btn = ev.target.closest("[data-bind]");
      if (!btn) return;
      var act = btn.getAttribute("data-bind");
      var s2 = state.sel;
      if (!s2 || s2.kind !== "machine") return;
      var mid = s2.machine.id;
      if (act === "new" || act === "edit") {
        var cur = state.bindings[String(mid)] || {};
        state.edit = { machineId: mid, device: cur.device || null,
                       point: cur.point || "", prop: cur.prop || "value" };
        loadDevices();
        if (cur.device) loadPoints(cur.device);
        renderSide();
      } else if (act === "cancel") {
        state.edit = null;
        renderSide();
      } else if (act === "save") {
        if (!state.edit || !state.edit.device) {
          state.notice = "先选设备"; renderSide(); return;
        }
        if (!state.edit.point) {
          state.notice = "先选点位"; renderSide(); return;
        }
        saveBinding(mid, { device: state.edit.device, point: state.edit.point,
                           prop: state.edit.prop || "value" });
      } else if (act === "unbind") {
        saveBinding(mid, null);
      }
    });

    els.side.addEventListener("change", function (ev) {
      var sel = ev.target.closest("[data-bind]");
      if (!sel || !state.edit) return;
      var key = sel.getAttribute("data-bind");
      if (key === "device") {
        state.edit.device = sel.value ? Number(sel.value) : null;
        state.edit.point = "";
        state.points = [];
        loadPoints(state.edit.device);          /* 换设备 → 点位清单必须重拉 */
      } else if (key === "point") {
        state.edit.point = sel.value;
      } else if (key === "prop") {
        state.edit.prop = sel.value;
      }
    });

    /* ================= 右栏「物料流」的两个动作 =================
       为什么独立一个委托、不塞进 data-zact：那一组是「区」的写操作
       （保存/删除/分配），而这里是只读面板的两个纯前端开关 + 一次重拉。
       混在一起以后，改"保存区"的人会看到一堆与区无关的分支。
       约定：
         data-flow="expand"  展开/收起存储明细（纯前端，不发请求）
         data-flow="retry"   重拉一次（上一次失败时才有）
       展开/收起会整块重渲染，所以要自己保两样东西：
         · 滚动位置（不然点完"明细"右栏跳回顶部，用户刚看的设备列表没了）
         · 焦点（按钮在两种状态下都存在，不回焦的话键盘用户被丢回 body） */
    els.side.addEventListener("click", function (ev) {
      var el = ev.target.closest("[data-flow]");
      if (!el) return;
      var act = el.getAttribute("data-flow");
      if (act === "expand") {
        var top = els.side.scrollTop;
        state.flow.expanded = !state.flow.expanded;
        renderSide();
        els.side.scrollTop = top;
        var again = els.side.querySelector('[data-flow="expand"]');
        if (again && typeof again.focus === "function") again.focus();
        return;
      }
      if (act === "retry") {
        /* 把 key 清掉，让 ensureFlow 认为"这是一个新区" → 重新发请求。
           为什么不直接调 ensureFlow：它的第一道判据就是 key 相等就返回。 */
        state.flow.key = null;
        state.flow.status = "idle";
        state.flow.error = "";
        renderSide();
      }
    });

    /* ================= 右栏「区」操作面板的交互 =================
       为什么全部走**事件委托**：面板是 innerHTML 整块重渲染的，
       绑在具体元素上的监听会随重渲染一起丢掉（"第一次能点、保存一次就不能点了"
       这个经典 bug 就是这么来的）。委托到 #tcSide 上，重渲染多少次都还在。

       属性约定（也是探针的抓手）：
         data-zact  点击动作（保存/删除/分配/移出/新建…）
         data-zf    区表单字段（input/change 实时进草稿，**不发请求**）
         data-nz    新建区表单字段
         data-amid  分配候选的复选框
         data-aq    分配面板的搜索框
    */
    els.side.addEventListener("click", function (ev) {
      var el = ev.target.closest("[data-zact]");
      if (!el) return;
      var act = el.getAttribute("data-zact");

      if (act === "stay") { state.pendingSel = null; renderSide(); return; }
      if (act === "discard-leave") {
        var target = state.pendingSel;
        state.pendingSel = null;
        if (target) setSel(target);
        return;
      }
      if (act === "save-zone") { saveZone(); return; }
      if (act === "revert-zone") {
        if (state.zoneOrig) state.zoneForm = Object.assign({}, state.zoneOrig);
        state.zoneMsg = { kind: "ok", text: "已撤销到库里那一版（没有发出任何请求）" };
        renderSide(); return;
      }
      if (act === "ask-delete") {
        state.delConfirm = true; state.zoneMsg = null; renderSide(); return;
      }
      if (act === "cancel-delete") { state.delConfirm = false; renderSide(); return; }
      if (act === "do-delete") { doDeleteZone(); return; }
      if (act === "remove-machine") {
        removeMachineFromZone(el.getAttribute("data-mid")); return;
      }
      if (act === "assign-open") {
        state.assign = { open: true, q: "", picked: {} }; renderSide(); return;
      }
      if (act === "assign-close") {
        state.assign = { open: false, q: "", picked: {} }; renderSide(); return;
      }
      if (act === "assign-submit") { assignSubmit(); return; }
      if (act === "goto-assign") {
        state.assign = { open: true, q: "", picked: {} };
        renderSide();
        /* 滚到分配块：不滚的话按钮点完"看起来什么都没发生"（分配块在面板下方，
           右栏本身可滚动，用户不一定看得到）。 */
        var blk = els.side.querySelector('[data-testid="tc-assign"]');
        if (blk && blk.scrollIntoView) blk.scrollIntoView({ block: "nearest" });
        return;
      }
      if (act === "new-zone-open") { openNewZone(); return; }
      if (act === "new-zone-cancel") {
        state.newZone = null; state.zoneMsg = null; renderSide(); return;
      }
      if (act === "new-zone-submit") { submitNewZone(); return; }
    });

    /* 输入过程**只更新草稿 + 脏提示**，绝不重渲染整块面板 ——
       重渲染会把焦点和光标位置一起抹掉（"敲到一半跳走"是表单最难用的形态）。 */
    els.side.addEventListener("input", function (ev) {
      var t = ev.target;
      if (!t || !t.hasAttribute) return;
      if (t.hasAttribute("data-zf")) {
        if (!state.zoneForm) return;
        state.zoneForm[t.getAttribute("data-zf")] = t.value;
        syncDirtyHint();
        return;
      }
      if (t.hasAttribute("data-nz")) {
        if (!state.newZone) return;
        state.newZone[t.getAttribute("data-nz")] = t.value;
        state.newZone.touched = true;
        return;
      }
      if (t.hasAttribute("data-aq")) {
        state.assign.q = t.value;
        filterCandidates();
      }
    });

    els.side.addEventListener("change", function (ev) {
      var t = ev.target;
      if (!t || !t.hasAttribute) return;
      if (t.hasAttribute("data-zf")) {
        if (!state.zoneForm) return;
        state.zoneForm[t.getAttribute("data-zf")] = t.value;
        syncDirtyHint();
        return;
      }
      if (t.hasAttribute("data-nz")) {
        if (!state.newZone) return;
        state.newZone[t.getAttribute("data-nz")] = t.value;
        state.newZone.touched = true;
        return;
      }
      if (t.hasAttribute("data-amid")) {
        state.assign.picked[t.getAttribute("data-amid")] = !!t.checked;
        /* 只更新"已选 N 台"这一个数字，不重渲染（重渲染会丢掉滚动位置）。 */
        var cnt = els.side.querySelector('[data-testid="tc-assign-count"]');
        if (cnt) {
          cnt.textContent = String(Object.keys(state.assign.picked)
            .filter(function (k) { return state.assign.picked[k]; }).length);
        }
      }
    });
    var reload = document.getElementById("tcReload");
    /* 传包装函数而不是直接传 load：否则 click 的 Event 会被当成 opts，
       `opts.keepSel` 恒为 undefined —— 刷新一下就被踢回"第一栋第一层"。 */
    if (reload) reload.addEventListener("click", function () { load({ keepSel: true }); });

    els.canvas.addEventListener("mousemove", function (ev) {
      if (state.drag || state.zoneDrag) return;      /* 拖动中不做 hover，省一次重绘 */
      var gz = pickGrip(ev);
      var hit = pick(ev);
      var m = hit && hit.kind === "machine" ? hit.machine : null;
      var same = (state.hover && m && state.hover.id === m.id) || (!state.hover && !m);
      if (!same) { state.hover = m; draw(); }
      /* 手势提示：手柄上用 grab，其余保持默认。触摸屏没有 hover，所以
         "能拖"这件事还必须有个可见的手柄（见 draw() 里的六点手柄），
         不能只靠光标 —— 光标在触摸设备上等于不存在。 */
      els.canvas.style.cursor = gz ? "grab" : "";
      els.canvas.title = gz
        ? ("拖动「" + (gz.name || gz.code) + "」改 X/Y 坐标（松手保存）")
        : (m ? m.code + " " + (m.name || "") : "");
    });
    /* ---- 拖动设备（M2）---- */
    els.canvas.addEventListener("pointerdown", function (ev) {
      /* ---- 拖动整个区（M6）：手柄优先，且**松手才 PATCH** ----
         与设备拖动同一语义：拖动中只改本地偏移，不发请求。 */
      var gz = pickGrip(ev);
      if (gz) {
        /* 右侧正编辑同一个区且未保存时不许拖：拖动会 PATCH ox/oy，
           而草稿里那份 ox/oy 是旧的，保存时又把旧值写回去 —— 两处互相覆盖。 */
        if (zoneDirty() && state.sel && state.sel.kind === "zone"
            && state.sel.zone.code === gz.code) {
          state.notice = "右侧还有没保存的改动（含 X/Y 坐标），先「保存本区」或「撤销改动」，再拖画布上的区。";
          renderSide();
          return;
        }
        state.zoneDrag = { zone: gz, startX: ev.clientX, startY: ev.clientY, dx: 0, dy: 0 };
        els.canvas.setPointerCapture(ev.pointerId);
        els.canvas.style.cursor = "grabbing";
        draw();
        return;
      }
      var hit = pick(ev);
      if (!hit || hit.kind !== "machine") return;
      var m = hit.machine;
      if (m.pos_src === "cad" || m.pos_src === "field") {
        state.notice = "该机台坐标来源是「" + (m.pos_src_display || m.pos_src)
          + "」，图纸/实测坐标是保护级，不能在画布上拖动。";
        renderSide();
        return;
      }
      state.drag = { id: m.id, machine: m, zone: hit.zone,
                     startX: ev.clientX, startY: ev.clientY, dx: 0, dy: 0 };
      els.canvas.setPointerCapture(ev.pointerId);
      els.canvas.style.cursor = "grabbing";
    });

    els.canvas.addEventListener("pointermove", function (ev) {
      if (state.zoneDrag) {
        /* 拖动区：只更新**毫米**偏移，不写库。用毫米做单位是为了让读数
           与右侧表单/接口同一个刻度（屏幕像素会随缩放变，毫米不会）。 */
        var sz = (layout && layout.s) || 0.01;
        state.zoneDrag.dx = (ev.clientX - state.zoneDrag.startX) / sz;
        state.zoneDrag.dy = (ev.clientY - state.zoneDrag.startY) / sz;
        draw();
        return;
      }
      if (!state.drag) return;
      var s2 = (layout && layout.s) || 0.01;
      state.drag.dx = (ev.clientX - state.drag.startX) / s2;
      state.drag.dy = (ev.clientY - state.drag.startY) / s2;
      draw();
    });

    els.canvas.addEventListener("pointerup", function (ev) {
      if (state.zoneDrag) {
        var zd = state.zoneDrag;
        state.zoneDrag = null;
        els.canvas.style.cursor = "";
        state.suppressClick = true;      /* 松手后那次 click 不算"点选" */
        var movedZ = Math.abs(zd.dx) >= 5 || Math.abs(zd.dy) >= 5;   /* 5mm 以下算手抖 */
        if (!movedZ) { draw(); return; }
        saveZoneLayout(zd.zone, zd.dx, zd.dy);
        return;
      }
      if (!state.drag) return;
      var d = state.drag;
      state.drag = null;
      els.canvas.style.cursor = "";
      var moved = Math.abs(d.dx) >= 5 || Math.abs(d.dy) >= 5;   /* 5mm 以下算手抖 */
      if (!moved) { draw(); return; }
      saveLayout(d);
    });

    /* 指针被系统抢走（浏览器手势/触控笔离开）时，直接丢弃拖动，不落库 ——
       半截状态留在 state 里会让下一次 pointerdown 从错的起点开始。 */
    els.canvas.addEventListener("pointercancel", function () {
      if (state.zoneDrag) { state.zoneDrag = null; els.canvas.style.cursor = ""; draw(); }
      if (state.drag) { state.drag = null; els.canvas.style.cursor = ""; draw(); }
    });

    els.canvas.addEventListener("click", function (ev) {
      /* 拖动刚结束的那一次 click 丢掉：否则松手瞬间会重新"点选"光标下的对象，
         出现"拖完整个区，右栏却跳到某台设备"的错位（设备拖动同样会踩到）。 */
      if (state.suppressClick) { state.suppressClick = false; return; }
      var hit = pick(ev);
      if (!hit) {
        selectSel({ kind: "floor", floor: state.floor.floor,
                    building: state.floor.building });
      } else if (hit.kind === "machine") {
        selectSel({ kind: "machine", machine: hit.machine, zone: hit.zone,
                    floor: state.floor.floor, building: state.floor.building });
      } else {
        selectSel({ kind: "zone", zone: hit.zone, floor: state.floor.floor,
                    building: state.floor.building });
      }
    });

    var t = null;
    window.addEventListener("resize", function () {
      clearTimeout(t);
      t = setTimeout(draw, 120);
    });

    /* ---- 权限口径：`GET /api/v1/auth/me` 的 `workshops_all` ----
       为什么必须用这个接口、而不是从页面数据推断（上一版的教训）：
       推断会在网络抖动/某车间暂时没数据时**静默降级到更严**，表现是"生产主管
       一会儿能建共用区一会儿不能"，而这种错不报错、极难归因。
       路径不带尾斜杠（`dashboard/urls.py:69` 就是 `api/v1/auth/me`）：
       多一个斜杠会先吃一次 301，白跑一个往返。 */
    fetchMe(2).then(function (me) {
      if (!me) {
        /* 两次都取不到 → 保持 null（未知）。**不退回推断**：
           未知时 UI 按"不限制"处理（选项照给、共用区不禁用），
           真正的判据交给后端的 403 —— 这比把人挡在门外安全得多。 */
        state.workshopsAll = null;
      } else {
        state.workshopsAll = me.workshops_all === true;
        /* 刻意**不**存 is_superuser：存了就会有人拿它判"能不能建共用区"，
           而那个判据是 workshops_all（7 个非超管角色也为 true）。不留坑。 */
      }
      if (state.sel) renderSide();
    });

    /* 车间清单（7 个代码枚举，与权限无关）：只用于**下拉的显示名**。
       权限判据不靠它（见 shopsUnrestricted 的注释），所以拉不到也不影响能不能建。 */
    fetchJson(ENUMS + "?kind=workshops").then(function (d) {
      var rows = (d && (d.results || d.data)) || [];
      state.workshops = rows.map(function (r) { return { code: r.code, label: r.label }; });
      if (state.sel) renderSide();
    }).catch(function () { /* 只影响下拉显示名，用 code 兜底（wsLabel 里有兜底） */ });

    load();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
