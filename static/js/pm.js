/* =====================================================================
   轻量项目管理（PM）—— 项目列表 / 项目详情 / 可拖拽甘特图
   =====================================================================
   依据（先读再改）：
     · report/pm_module_spec.md        §4.5 列表列定义 / §4.6 详情三段 /
                                       §4.7 甘特交互 / §4.8 状态与空态矩阵 / §8 接口契约
     · report/pm_workorder_anchor_contract.md §3
       结论：**PM 甘特不共用 sched_gantt.js 的渲染器**（行来源是阶段树、粒度是天），
       但"行/条"数据形状与它同构（lanes[{id,label,kind,parent_id}] +
       bars[{id,lane_id,start,end,label,status,kind}]），便于以后抽公共件。

   ## 为什么这一页不是 Alpine 模板，而是"静态骨架 + 本文件渲染 DOM"
   全站的列表页都是 `PAGES[x].cols` 驱动 Alpine 的 x-for。这一页不用，原因有两条，
   都是**能被验证的**，不是偏好：
     1) 甘特要支持**拖拽**。拖拽的每一帧只允许改"被拖那一根条的 transform"；
        走 Alpine 的 x-for 时，任何一次状态变化（包括拖动时更新的日期浮标）
        都会让整列 x-for 重新求值 —— 300 根条的差分就是每帧几毫秒起的白开销，
        而且 `:style` 绑定会把 transform 写成声明式值，抢走我们手写的行内样式。
     2) 列表 / 树 / 甘特**共用一个 state**。如果列表走 Alpine、甘特走原生，
        同一份数据就有两个写入方（本项目已经因为"两个真相"返工过三次）。
   所以：**动态内容全部由本文件生成**，`templates/app/_pm_body.html` 只留静态骨架
   （分段按钮 + 四个容器）。页面生命周期由 `PmPage.mount/unmount` 管，
   与 `wms_screen.js` 的形态一致（SPA 切页不重载文档，必须有人负责挂/卸）。

   ## 与 app.js 的关系（**单向依赖**）
   app.js 只做三件事：登记视图、`loadView` 里把活交给 `PmPage.mount(...)`、离开时
   `PmPage.unmount()`。以及把 `API`（带 CSRF / 401 跳登录 / 错误码分流的那一层）
   和 `toastMsg` **注入**进来 —— 本文件**不自己实现 fetch**，
   否则全站会出现第二套 401/CSRF 行为（那正是"一个系统两个入口"的经典裂缝）。

   ## 教学提示（给 PM / 前端新手）
   · 文件上半部分是**纯函数**（日期换算、刻度、布局、拖拽边界），不碰 DOM，
     因此能在 node 里直接跑（见 static/smoke.test.js 末尾新增的那一节）。
     "布局错了"于是变成"数字不对"，而不是"看起来有点怪"。
   · 下半部分是**控制器**（取数、渲染、拖拽）。它只在浏览器里跑。
   ===================================================================== */
(function (global) {
  "use strict";

  /* =====================================================================
     一、纯函数层（无 DOM）
     ===================================================================== */

  var DAY_MS = 86400000;

  /* 三档缩放 = 每天占多少像素。
     数字来源不是审美：`8px/天` 时一个 5 天的任务只有 40px，刚好放得下
     "试模确…"（实测：11px 字号下每字约 11px，40px 只够 3 个字 + 省略号），
     再稀一点（4px/天）就只能靠 tooltip 了；再密一点（16px/天）一屏装不下两个月。
     所以"周/月/季"三档对应的不是"周/月/季 刻度"，而是**三个密度**：
       周档 8px/天 → 一屏（约 1100px 轨道）≈ 19 周，看细节
       月档 4px/天 → ≈ 39 周，看叠放
       季档 2px/天 → ≈ 78 周，看全年
     （档位名沿用规格 §4.7 的"日/周/月"叫法里的周/月/季，别被名字骗：
       真正变的是密度，刻度步长是按密度算出来的，见 pickStep。） */
  var ZOOMS = [
    { key: "week", label: "周", pxPerDay: 8 },
    { key: "month", label: "月", pxPerDay: 4 },
    { key: "quarter", label: "季", pxPerDay: 2 }
  ];

  /* 刻度候选步长（天）。选法见 pickStep：**哪个步长在屏上不小于 56px 就用哪个**。
     56px 的来历：11px 字号的 "03-18" 约 34px，两侧各留 11px 呼吸空间 ——
     低于这个数刻度文字会互相压住，远看一片墨点（比少几个刻度有害得多）。 */
  var STEP_DAYS = [1, 2, 7, 14, 28, 56];
  var MIN_TICK_PX = 56;

  /* 拖拽边缘热区：条两端各这么宽的一段是"改单边"，中间是"整体平移"。
     上限 8 是为了 40px 宽的短条中间还能留 24px 抓取区；
     下限 5 是手指能点准的物理下限（比这更窄，触摸屏上等于点不到）。
     触摸屏没有 hover，所以**不靠光标形状**提示热区（见 CSS 的 ::before 说明）。 */
  var EDGE_MAX = 8;
  var EDGE_MIN = 5;

  /* 行高 / 条高：34 / 22 → 上下各 6px 留白。
     为什么不是 40：一个阶段里 30 个任务会叠成 5~8 个子行，行高 40 时
     10 个阶段就是 2000px+ 的纵向滚动 —— 值班看"这个月哪些活叠在一起"要滚三屏。
     22px 的条放 11px 文字仍然清楚（大屏上这条不用于远距离判读，判读靠颜色和位置）。 */
  var ROW_H = 34;
  var BAR_H = 22;

  /* 左侧行标签列宽。⚠ **必须与 pm.css 的 `--pmg-hd` 完全一致**：
     它是 JS 算条宽（轨道 = 容器宽 - 行标签宽）与 CSS 排版共用的同一个数。
     两处漂移的症状是"横向滚到底时右端差几像素"或者"今天线压住行标签"，
     都属于"看起来只是有点歪"，很难查。smoke 里有一条断言把两个数钉在一起。 */
  var LANE_HD_W = 236;

  /* 接口前缀。契约（team-lead 下发）写的是 `/api/pm/...`，而本仓库现有全部接口
     都在 `/api/v1/...` 下 —— 两种都可能。所以**只在第一次请求时探测一次**：
     先按契约打，404 再试 `/api/v1` 前缀，成功后缓存。
     为什么不一直两个都试：那会让每个失败请求翻倍，且 404 混进真实业务 404
     （比如项目被删）时无法区分。缓存之后 404 就是真 404。 */
  var API_BASES = ["/api/pm", "/api/v1/pm"];

  /* 状态字典（中文一律照 §2.5 / §2.10，不自己造词） */
  var ITEM_STATUS = {
    todo: "待开始", doing: "进行中", blocked: "阻塞", done: "已完成", cancelled: "已取消"
  };
  var PROJECT_STATUS = {
    planning: "规划中", active: "进行中", paused: "已暂停",
    closing: "收尾中", closed: "已关闭", cancelled: "已取消"
  };
  var ITEM_KIND = { stage: "阶段", task: "任务", milestone: "里程碑" };

  /* 合法状态转移（§2.5）。**前端只用来决定"给哪几个按钮"**，
     真正的裁判是服务端（§2.9：前端可以绕过，状态机必须在服务端）。
     所以这里少一条、多一条都不会造成脏数据，最坏情况是点了收到 400 —— 
     而那个 400 的中文原因会被原样显示出来（不翻译、不吞掉）。 */
  var TRANSITIONS = {
    todo: ["doing", "cancelled"],
    doing: ["blocked", "done", "cancelled"],
    blocked: ["doing", "cancelled"],
    done: ["doing"],
    cancelled: ["todo"]
  };

  function pad2(n) { return n < 10 ? "0" + n : "" + n; }

  /* 值 → **天序号**（1970-01-01 为 0）。
     为什么全模块只用整数天，不用 Date 对象：
       · Date 参与运算就会带上本地时区，跨夏令时那天 `+86400000` 会变成 23 或 25 小时，
         于是"加 1 天"偶尔变成"加 0.958 天" → Math.round 后偶发差一天；
       · 整数天做加法/比较/吸附（Math.round）都是精确的，
         只有"显示"这一步才需要转成字符串。
     ⚠ **先按 "YYYY-MM-DD" 前缀正则解析**，再退回 Date.parse：
       后端给的可能是 `2026-03-18` 或 `2026-03-18T00:00:00+08:00`。
       后者走 Date.parse 会得到 UTC 的 2026-03-17T16:00，"取日期"就少一天；
       正则先截到日，这个问题在入口处就消掉了。 */
  function dayNum(v) {
    if (v === null || v === undefined || v === "") return null;
    if (typeof v === "number" && isFinite(v)) return Math.round(v);
    var s = String(v).trim();
    if (!s) return null;
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
    if (m) return Math.round(Date.UTC(+m[1], +m[2] - 1, +m[3]) / DAY_MS);
    var t = Date.parse(s);
    return isNaN(t) ? null : Math.floor(t / DAY_MS);
  }

  /* 天序号 → "YYYY-MM-DD"（写接口用） */
  function dayStr(n) {
    if (n === null || n === undefined || !isFinite(n)) return "";
    var d = new Date(Math.round(n) * DAY_MS);
    return d.getUTCFullYear() + "-" + pad2(d.getUTCMonth() + 1) + "-" + pad2(d.getUTCDate());
  }

  /* 天序号 → "MM-DD"（刻度 / 条上浮标用）。跨年时带年份，见 fmtSpan */
  function dayMD(n) {
    var d = new Date(Math.round(n) * DAY_MS);
    return pad2(d.getUTCMonth() + 1) + "-" + pad2(d.getUTCDate());
  }

  /* 本地"今天"→ 天序号。
     注意是**本地**年月日（用户在中国看的是中国的今天），
     但换算用 Date.UTC —— 只借用它的"整数天"刻度，不让时区参与运算。 */
  function dayOfToday() {
    var d = new Date();
    return Math.round(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / DAY_MS);
  }

  /* 拖拽浮标文案："03-18 → 03-22"。
     跨年时补年份（"12-28 → 2027-01-04"），否则跨年的拖拽在浮标上看不出年份变了 —— 
     而"跨年"恰好是最容易拖错一格的时候。 */
  function fmtSpan(a, b) {
    var ya = new Date(Math.round(a) * DAY_MS).getUTCFullYear();
    var yb = new Date(Math.round(b) * DAY_MS).getUTCFullYear();
    if (ya === yb) return dayMD(a) + " → " + dayMD(b);
    return a + "" === "" ? "" : (ya + "-" + dayMD(a) + " → " + yb + "-" + dayMD(b));
  }

  /* 选刻度步长：第一个"在屏上不小于 MIN_TICK_PX"的候选。
     步长只由密度决定，不由时间跨度决定 —— 好处是横向滚动时刻度不会忽密忽疏。 */
  function pickStep(pxPerDay) {
    var px = Number(pxPerDay) > 0 ? Number(pxPerDay) : 8;
    for (var i = 0; i < STEP_DAYS.length; i++) {
      if (STEP_DAYS[i] * px >= MIN_TICK_PX) return STEP_DAYS[i];
    }
    return STEP_DAYS[STEP_DAYS.length - 1];
  }

  /* 第一个刻度落在哪天：
     · 周/双周/四周档 → **对齐到周一**（day%7===4 是周一：1970-01-01 是周四）；
       现场说话按"这周"，刻度钉在周一起伏比钉在随机一天好读得多。
     · 1/2 天档 → 对齐到步长的整数倍。
     JS 的 % 对负数返回负数，所以两处都做了 `+7 %7` 的归一。 */
  function firstTickDay(fromDay, step) {
    if (step >= 7) {
      var r = ((fromDay % 7) + 7) % 7;
      return fromDay + (((4 - r) % 7) + 7) % 7;
    }
    return Math.ceil(fromDay / step) * step;
  }

  /* 时间轴：输入日期区间与密度，输出"刻度 + 月份带 + 轨道像素宽"。
     一个函数算完，是因为这三件事互为因果（步长→刻度→宽度）。
     分开算最典型的错法是"刻度按 step 对齐了、但宽度按未对齐的跨度算"，
     结果最后一格刻度悬在轨道外面（看着像少画了一段）。 */
  function buildScale(fromDay, toDay, pxPerDay) {
    var px = Number(pxPerDay) > 0 ? Number(pxPerDay) : 8;
    var from = Math.round(fromDay);
    var to = Math.round(toDay);
    if (!(to >= from)) to = from;                       /* 区间反了：当成一天，不产生负宽度 */
    var days = to - from + 1;
    var step = pickStep(px);
    var x = function (d) { return (d - from) * px; };

    var ticks = [];
    var first = firstTickDay(from, step);
    /* 上限保护：区间被拖到 10 年（3650 天）+ 步长 1 天时，5000 个刻度会拖垮渲染。
       3000 个刻度远超一屏能读的量，所以直接截断并记录 truncated（不静默截断）。 */
    var guard = 0, truncated = false;
    for (var d = first; d <= to; d += step) {
      if (guard++ > 3000) { truncated = true; break; }
      var dt = new Date(d * DAY_MS);
      ticks.push({
        day: d, x: x(d),
        label: dayMD(d),
        isMonthStart: dt.getUTCDate() === 1,
        /* 每月第一天加粗一格：没有这个，"3 个月"在图上没有分界，只能靠数格子 */
        major: dt.getUTCDate() === 1 || step >= 28
      });
    }

    /* 月份带：每个月一个标签，位置取"该月与区间交集的第一天"。
       为什么不做成按月的等宽格子：2 月只有 28 天，等宽会让日刻度与月份带错位。 */
    var months = [];
    var cur = new Date(from * DAY_MS);
    var y = cur.getUTCFullYear(), mo = cur.getUTCMonth();
    for (var g2 = 0; g2 < 240; g2++) {
      var startOfMonth = Math.round(Date.UTC(y, mo, 1) / DAY_MS);
      var nextMonth = Math.round(Date.UTC(mo === 11 ? y + 1 : y, (mo + 1) % 12, 1) / DAY_MS);
      if (startOfMonth > to) break;
      months.push({
        day: Math.max(startOfMonth, from),
        x: x(Math.max(startOfMonth, from)),
        label: y + "-" + pad2(mo + 1)
      });
      if (nextMonth > to) break;
      mo = (mo + 1) % 12; if (mo === 0) y += 1;
    }

    return {
      from: from, to: to, days: days, pxPerDay: px, step: step,
      width: days * px, ticks: ticks, months: months, truncated: truncated
    };
  }

  /* 拖拽吸附：像素 → 整天。Math.round 是"最近的一格"，
     用 Math.floor 会让向右拖 7px（不足一天）没反应而向左拖 7px 直接跳一格 —— 不顺手。 */
  function snapDays(dxPx, pxPerDay) {
    var px = Number(pxPerDay) > 0 ? Number(pxPerDay) : 8;
    return Math.round((Number(dxPx) || 0) / px);
  }

  /* 拖拽后的新起止。三种模式：
       move          整体平移，工期不变
       resize-start  只动开始（结束不动），且**不许越过结束**（工期最少 1 天）
       resize-end    只动结束，同理
     为什么"最少 1 天"而不是 0 天：0 工期在甘特上是一条看不见的线，
     点下去就"没了"——而里程碑才是零工期，任务不该变成里程碑。 */
  function dragBounds(mode, origStart, origEnd, deltaDays) {
    var s = Math.round(origStart), e = Math.round(origEnd), d = Math.round(deltaDays) || 0;
    if (e < s) e = s;
    if (mode === "resize-start") {
      var d1 = Math.min(d, e - s);              /* 往右最多到"和结束同一天" */
      return { start: s + d1, end: e };
    }
    if (mode === "resize-end") {
      var d2 = Math.max(d, -(e - s));           /* 往左最多到"和开始同一天" */
      return { start: s, end: e + d2 };
    }
    return { start: s + d, end: e + d };
  }

  /* reschedule 的请求体。
     `expected_updated_at` 的来源**只能是后端给过的值**（§8 契约）：
       bar.expected_updated_at（甘特行自带）→ bar.updated_at（列表接口给的）→ 不发这个字段。
     为什么绝不自己 `new Date().toISOString()`：
       那不是"乐观锁"，那是**伪装成乐观锁的空校验** —— 后端拿它比对会永远成功，
       于是"这条任务刚被别人改过"这个提示永远不会出现，而代码里看起来是有的。
       （本项目对"守卫永远绿"有明确禁令，这是同一类。） */
  function reschedulePayload(bar, startDay, endDay) {
    var out = { start: dayStr(startDay), end: dayStr(endDay) };
    var exp = (bar && (bar.expected_updated_at || bar.updated_at)) || "";
    if (exp) out.expected_updated_at = String(exp);
    return out;
  }

  function statusCls(status) {
    return "is-" + (ITEM_STATUS[status] ? status : "todo");
  }
  function projectStatusCls(status) {
    return "is-p-" + (PROJECT_STATUS[status] ? status : "planning");
  }

  /* 甘特布局：给泳道（行）与条（bar）算几何。
     **与 sched_gantt 的 computeLayout 同构**（行/条两段），但这里没有冲突概念、
     没有依赖线、没有分钟刻度 —— 所以是"同构不同款"，不是复制。
     一项额外工作：**同泳道时间重叠的条要换子行**。
     项目阶段里的任务本来就可以并行（没有机台互斥），如果硬叠在一行，
     后画的会盖住先画的，用户看到的是"阶段里少了两个任务"且没有任何提示。
     算法与排产甘特一致：按开始时间贪心找"最早可用的子行"。 */
  function layoutGantt(lanes, bars, scale, opt) {
    opt = opt || {};
    var rowH = opt.rowH || ROW_H;
    var barH = opt.barH || BAR_H;
    var gap = Math.max(0, Math.round((rowH - barH) / 2));
    var byLane = {};
    /* 两种"没画出来"要分开计数：
         noDate  任务没填日期（数据问题，人要去补）
         outside 有日期但整条落在当前窗口外（**视图问题**，换个区间就能看到）
       合成一个数会让人去补一个其实有日期的任务 —— 两个数字给两个不同的动作。 */
    var noDate = 0, outside = 0;

    (bars || []).forEach(function (b) {
      var s = dayNum(b.start), e = dayNum(b.end);
      if (s === null) { noDate++; return; }
      if (e === null || e < s) e = s;
      /* 区间外：裁到边界。整条落在区间外的不参与占行（它不画） */
      var vs = Math.max(s, scale.from), ve = Math.min(e, scale.to);
      if (ve < vs) { b.visible = false; outside++; return; }
      b.visible = true;
      b.startD = s; b.endD = e;
      b.canvasStart = vs;
      b.left = (vs - scale.from) * scale.pxPerDay;
      b.width = Math.max(2, (ve - vs + 1) * scale.pxPerDay);
      b.isMile = (b.kind === "milestone");
      byLane[String(b.lane_id)] = byLane[String(b.lane_id)] || [];
      byLane[String(b.lane_id)].push(b);
    });

    var out = { lanes: [], bars: [], height: 0, noDate: noDate, outside: outside };
    var top = 0;
    (lanes || []).forEach(function (l) {
      var arr = (byLane[String(l.id)] || []).slice();
      /* 排序：先开始时间，再长条在前（长条先占行，短条更容易找到空位，
         视觉上也不会出现"一根短线把一整行顶掉"） */
      arr.sort(function (a, b) {
        if (a.startD !== b.startD) return a.startD - b.startD;
        return (b.endD - b.startD) - (a.endD - a.startD);
      });
      var rowEnd = [];
      arr.forEach(function (b) {
        var r = 0;
        /* `>=` 而不是 `>`：end 是**含当天**的（计划完成日当天还在做），
           所以前一条占 [3..5]、后一条从 5 开始，是同一天，必须换行。 */
        while (rowEnd[r] !== undefined && rowEnd[r] >= b.startD) r++;
        b.subRow = r;
        rowEnd[r] = b.endD;
      });
      var rows = Math.max(1, rowEnd.length);
      l.top = top;
      l.rows = rows;
      l.height = rows * rowH;
      l.count = arr.length;
      top += l.height;
      out.lanes.push(l);
      arr.forEach(function (b) {
        b.top = l.top + b.subRow * rowH + gap;
        out.bars.push(b);
      });
    });
    out.height = top;
    return out;
  }

  /* 折叠父行时，子行一起收起来（纯函数便于断言：折叠态与"该显示哪些行"是两件事） */
  function visibleLanes(lanes, collapsed) {
    var hiddenParents = {};
    (lanes || []).forEach(function (l) {
      if (l.parent_id != null && collapsed[String(l.parent_id)]) hiddenParents[String(l.parent_id)] = true;
    });
    return (lanes || []).filter(function (l) {
      return !(l.parent_id != null && hiddenParents[String(l.parent_id)]);
    });
  }

  /* 收起来的那一行要告诉人"下面还有几条" —— 否则折叠 = 任务消失（看起来像没数据）。
     返回 { laneId: 被隐藏的条数 } */
  function hiddenCountByParent(lanes, bars, collapsed) {
    var parentOf = {};
    (lanes || []).forEach(function (l) { parentOf[String(l.id)] = l.parent_id; });
    var out = {};
    (bars || []).forEach(function (b) {
      var p = parentOf[String(b.lane_id)];
      if (p != null && collapsed[String(p)]) {
        out[String(p)] = (out[String(p)] || 0) + 1;
      }
    });
    return out;
  }

  /* 超期条尾段宽度：**只染条尾那一小段**，不是整条变红（§4.7）。
     整条变红会让人看不出它原本有多长 —— 而"原本多长"是判断"是不是排得太乐观"的唯一依据。
     上限取条宽的 60%：超期天数 ≥ 本身工期时（很常见的"计划 2 天做了 6 天"），
     若按实际天数染会溢出到条外或盖住任务名。 */
  function lateTailWidth(bar, pxPerDay) {
    var od = Number(bar && bar.overdue_days) || 0;
    if (od <= 0) return 0;
    var want = od * pxPerDay;
    var cap = Math.max(2, (Number(bar.width) || 0) * 0.6);
    return Math.min(want, cap);
  }

  /* =====================================================================
     一·2 协作层纯函数（评论 / 分工 / 依赖 / 优先级 / 标签）
     =====================================================================
     为什么这一组也放在纯函数层：它们是**判据**，不是渲染细节 ——
     「谁能看到编辑按钮」「分工合不合法」「依赖往哪一边分组」
     「优先级怎么排」这四条，恰恰就是后端会 400 的那几条。
     判据写在渲染函数里就没法在 node 里单测（smoke 的 ⑭A 段就是这么做的），
     而这几条判据写错的症状是"界面说可以、接口说不行"——
     用户看到的是两个互相打架的界面，不是报错。

     顺带把协作区的 HTML 也做成纯字符串拼接（pmCollabHtml）：
     这样 smoke 能在**没有 DOM 的沙箱**里断言
     「非作者看不到编辑/删除按钮」这类交互约束，
     而不是只能对着源码猜（源码断言证明不了"按钮真的没渲染"）。
     ===================================================================== */

  /* 五档优先级。键序即排序序（urgent 在前，none 最后）。
     中文一律照后端 Priority.choices（紧急/高/中/低/无）——
     前端自己造词 = 同一个东西两种叫法，筛选和展示会对不上。 */
  var PRIORITY_KEYS = ["urgent", "high", "medium", "low", "none"];
  var PRIORITY_LABEL = { urgent: "紧急", high: "高", medium: "中", low: "低", none: "无" };
  var PRIORITY_CLS = { urgent: "pm-prio-urgent", high: "pm-prio-high",
                       medium: "pm-prio-medium", low: "pm-prio-low", none: "pm-prio-none" };
  var PRIORITY_RANK = { urgent: 0, high: 1, medium: 2, low: 3, none: 4 };

  /* 未知/缺失的优先级一律当"无"。
     为什么不是当"中"：默认值应该表达"没填"，而不是替人做一个中等优先级的决定
     （与后端 Priority.default="none" 同一理由）。 */
  function pmPrioKey(v) {
    var k = String(v == null ? "" : v);
    return PRIORITY_RANK[k] === undefined ? "none" : k;
  }
  function pmPrioLabel(v) { return PRIORITY_LABEL[pmPrioKey(v)]; }
  function pmPrioCls(v) { return PRIORITY_CLS[pmPrioKey(v)]; }
  function pmPrioRank(v) { return PRIORITY_RANK[pmPrioKey(v)]; }

  /* 优先级单元格：颜色点 + 可见文字 + title，三者缺一不可。
     为什么不能只有颜色：红/橙/黄在色觉障碍下几乎同色（WCAG 1.4.1），
     光靠颜色点等于让人猜；
     为什么 title 之外还要**可见文字**：触摸屏没有 hover，
     只靠 title 的信息在触摸设备上等于不存在。 */
  function pmPrioHtml(v) {
    var k = pmPrioKey(v);
    return '<span class="pm-prio" title="优先级：' + PRIORITY_LABEL[k] + '">' +
           '<i class="pm-prio-dot ' + PRIORITY_CLS[k] + '" aria-hidden="true"></i>' +
           '<span class="pm-prio-t">' + PRIORITY_LABEL[k] + "</span></span>";
  }

  /* 只有颜色点的版本（"我的任务"页用）。
     为什么单独一个：那一列窄（标题已经占了大部分宽度），
     塞进文字会把表挤到横着滚。但**title 必须留着** ——
     颜色点是唯一的视觉编码，没有 title 的话它就退化成"只有颜色区分"，
     正好踩中无障碍那条线。 */
  function pmPrioDotHtml(v) {
    var k = pmPrioKey(v);
    return '<i class="pm-prio-dot ' + PRIORITY_CLS[k] + '" title="优先级：' +
           PRIORITY_LABEL[k] + '" aria-label="优先级：' + PRIORITY_LABEL[k] + '"></i>';
  }

  /* 四档角色。展示顺序：责任人 → 执行人 → 咨询 → 知会（spec §4.2）。
     为什么 A 排第一：唯一对结果负责的人是最该先被看见的那个。 */
  var RACI_ROLES = [
    { key: "a", label: "责任人 (A)" },
    { key: "r", label: "执行人 (R)" },
    { key: "c", label: "咨询 (C)" },
    { key: "i", label: "知会 (I)" }
  ];

  /* RACI 的两条判据文案 —— **必须与后端 spec §2.3 R2 逐字一致**。
     前端先拦一道（省一次往返），后端再判一道（防绕过）；
     两处文案不同 = 用户看到两种说法 = 不知道该信谁。 */
  var RACI_MSG_NO_A = "这条任务还没有指定责任人（只能有 1 个 A）";
  var RACI_MSG_MULTI_A = "一条工作项只能有 1 个责任人";

  /* RACI 提交前的判据（与后端 R2 同一判据）。
     sel = {r:[userId...], a:[...], c:[...], i:[...]}（**数组**，与上送形状一致）
     规则（spec §2.3 R2）：
       · 全部为空 → **允许**（清空分工 = "这条任务还没分工"，不是错误）；
       · 有记录但一个 A 都没有 → 报 RACI_MSG_NO_A；
       · A 多于一个 → 报 RACI_MSG_MULTI_A。
     为什么要区分"全空"和"有 R 没 A"：
       全空是合法的"撤掉分工"，而"有 R 没 A"是**半套分工**——
       责任人不明确比完全没有分工更危险（出事时没人认领）。
     ⚠ 入参**必须**是数组（上送形状）。选择器内部存的是 {uid: 1} 映射，
       调用方要先转成数组再进这里 —— 否则 `[].length` 取不到数，
       三条判据全部落空，**守卫会静默变绿**（本轮实测踩过：
       传映射对象时 n/a 都是 NaN，函数照样返回 ok）。 */
  function pmRaciGuard(sel) {
    sel = sel || {};
    function of(k) {
      var v = sel[k];
      if (Array.isArray(v)) return v;
      /* 传错了形状就明确报出来，不做"猜你想要什么"的兜底 ——
         兜底会让上面的注释变成谎话（调用方永远不知道自己在传错）。 */
      if (v && typeof v === "object") {
        throw new Error("pmRaciGuard 需要数组（{a:[uid…]}），收到的是对象；" +
                        "先用 pmRaciSelToArrays() 转一次");
      }
      return [];
    }
    var n = 0;
    RACI_ROLES.forEach(function (r) { n += of(r.key).length; });
    if (n === 0) return { ok: true, msg: "" };
    var a = of("a").length;
    if (a === 0) return { ok: false, msg: RACI_MSG_NO_A };
    if (a > 1) return { ok: false, msg: RACI_MSG_MULTI_A };
    return { ok: true, msg: "" };
  }

  /* 选择器草稿 {role:{uid:1}} → 上送数组 {role:[uid]}。
     为什么要转：守卫与请求体都用数组，只有选择器内部用映射（按 uid 判在不在最快）。
     两个形状之间必须**只有这一个转换点**，否则"守卫看到 A 组为空、实际发出去不空"
     这类分叉迟早出现。 */
  function pmRaciSelToArrays(sel) {
    sel = sel || {};
    var out = { r: [], a: [], c: [], i: [] };
    RACI_ROLES.forEach(function (ro) {
      var box = sel[ro.key] || {};
      out[ro.key] = Object.keys(box).filter(function (uid) {
        return box[uid];
      }).map(function (uid) { return Number(uid); })
        .filter(function (uid) { return isFinite(uid); });
    });
    return out;
  }

  /* 一条评论当前用户能不能改/删。
     判据用**后端算的 can_edit**（spec §3.1 由后端算，省得两处判断漂移）；
     字段缺失时一律当"不能改"——
     宁可少给一个按钮，也不要给一个点下去只会 403 的按钮。 */
  function pmCanEditComment(c) {
    if (!c) return false;
    var v = c.can_edit;
    return v === true || v === 1 || v === "true";
  }

  /* 评论排序键：created_at + id。
     为什么按**时间升序**（spec §2.1）：讨论是线性的，
     倒序会让"谁先说的"变成要靠猜的。
     为什么要带 id：同一秒发的两条评论要有个稳定顺序，
     否则每次重渲染顺序可能变（用户会以为内容跳了）。 */
  function pmCommentKey(c) {
    return String((c && c.created_at) || "") + "#" + String((c && c.id) || "");
  }
  function pmSortComments(rows) {
    return (rows || []).slice().sort(function (a, b) {
      var ka = pmCommentKey(a), kb = pmCommentKey(b);
      return ka < kb ? -1 : (ka > kb ? 1 : 0);
    });
  }

  /* 提交评论后把新评论并进列表（不刷新页面）。
     为什么本地并而不是重新拉一遍：刚发出去的评论在列表里"闪一下再出现"
     会让人怀疑没发成功；而且多一次往返没有必要。
     顺带把同 id 的旧记录顶掉（编辑保存后走同一条路）。 */
  function pmUpsertComment(rows, c) {
    var out = (rows || []).filter(function (x) {
      return !x || !c || String(x.id) !== String(c.id);
    });
    out.push(c);
    return pmSortComments(out);
  }

  /* 依赖方向 → 分组。
     out = 本项是 from_item（我是前置）→ 对方是后继 → 「→ 依赖我」（对方依赖我）
     in  = 本项是 to_item（我是后继）→ 对方是前置 → 「← 被我依赖」（我依赖对方）
     判据来自 pm/models.py 的 deps_out / deps_in 与 spec §3.3 的方向语义。
     为什么不能靠"看谁的日期在前"来分组：FS/SS/FF 三种类型的先后关系
     不同，只有 from/to 这条边是确定的。 */
  function pmDepGroup(direction) {
    return String(direction || "").toLowerCase() === "out" ? "onMe" : "onIt";
  }

  /* 依赖类型的中文名（spec §1.3 的三种）。
     写在这里而不是各渲染点各写一遍：后端也会给 dep_type_display，
     但**前端不能假设它存在**（老数据/别的实现可能没有），
     所以两边都要有一份 —— 同一份。 */
  var DEP_TYPE_LABEL = { fs: "完成-开始", ss: "开始-开始", ff: "完成-完成" };

  /* 能不能发评论：去空白后还有内容。
     前端这一道是为了省一次往返（少发一个必然 400 的请求），
     后端 C1 仍然会再判一次 —— 两道都要，不是二选一。 */
  function pmCanSend(draft) {
    return String(draft == null ? "" : draft).trim().length > 0;
  }

  /* 拼查询串：空值不拼、数组用逗号连（priority=urgent,high / labels=3,7）。
     为什么在这里统一拼而不是各调用点各写一遍：
     参数名拼错是**静默失效**——后端不认就当没传，
     界面表现为"筛了没反应"，不报错。 */
  function pmBuildQuery(params) {
    var out = [];
    Object.keys(params || {}).forEach(function (k) {
      var v = params[k];
      if (v === null || v === undefined || v === "") return;
      if (Object.prototype.toString.call(v) === "[object Array]") {
        if (!v.length) return;
        out.push(k + "=" + enc(v.join(",")));
      } else {
        out.push(k + "=" + enc(v));
      }
    });
    return out.join("&");
  }

  /* 显示用时间："10-28 14:03"。
     为什么用 Date 而不是字符串切片：后端给的是带时区的 ISO
     （USE_TZ=True 时是 UTC），切片拿到的是 UTC 时刻，
     车间的人会看到"差 8 小时"的时间。
     日期**算术**仍然走 dayNum 的整数天（不受时区影响），
     这里只做"显示"，所以用 Date 是安全的。 */
  function pmFmtTime(v) {
    if (!v) return "";
    var d = new Date(v);
    if (isNaN(d.getTime())) return String(v);
    return pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) + " " +
           pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }

  /* 分工里的一行人：把后端可能给的几种形状归一。
     GET /raci/ 里的元素可能是**用户 id**，也可能是用户对象 ——
     归一在入口处做一次，比在每个渲染点各判一次便宜。 */
  function pmRaciUsers(list, members) {
    var byId = {};
    (members || []).forEach(function (m) {
      if (!m) return;
      var uid = m.user != null ? m.user : m.id;
      byId[String(uid)] = m.user_name || m.username || "";
    });
    return (list || []).map(function (x) {
      if (x === null || x === undefined) return null;
      if (typeof x === "object") {
        var uid = x.user != null ? x.user : (x.user_id != null ? x.user_id : x.id);
        return { user: uid, name: x.user_name || x.name || byId[String(uid)] || "" };
      }
      return { user: x, name: byId[String(x)] || "" };
    }).filter(Boolean);
  }

  /* =====================================================================
     一·3 协作区 HTML 构造（纯字符串，不碰 DOM）
     =====================================================================
     为什么"渲染"也放纯函数层：下面这些约束全是**分支可见性**——
       非作者看不到编辑/删除按钮、空输入时发送按钮 disabled、
       A 组为空必须拦提交、violation 要有红字、优先级点要有 title…
     它们在没有 DOM 的沙箱里只能靠"**真的生成一次 HTML 再看结果**"来证明。
     直接 grep 源码是不行的：`pmCanEditComment` 出现在源码里，
     不等于按钮真的没渲染出来（本项目已经因为匹配到注释里的词假绿过多次）。
     ===================================================================== */

  /* 四档角色的中文名（spec §4.2 的展示顺序 责任人→执行人→咨询→知会） */
  function pmRoleLabel(key) {
    for (var i = 0; i < RACI_ROLES.length; i++) {
      if (RACI_ROLES[i].key === key) return RACI_ROLES[i].label;
    }
    return key || "";
  }

  /* 评论列表。opts = {editId, editDraft}
     `editId` 命中的那条把正文换成 textarea +「保存/取消」（spec §4.1）。 */
  function pmCommentsHtml(rows, opts) {
    opts = opts || {};
    var list = pmSortComments(rows);
    if (!list.length) return '<div class="pm-cmt-empty">还没有评论</div>';
    var h = [];
    list.forEach(function (c) {
      var editing = opts.editId != null && String(opts.editId) === String(c.id);
      h.push('<div class="pm-cmt" data-cmt="' + esc(c.id) + '">');
      h.push('<div class="pm-cmt-hd"><b>' + esc(c.author_name || "—") + "</b>" +
             '<span class="pm-cmt-t num">' + esc(pmFmtTime(c.created_at)) + "</span></div>");
      if (editing) {
        h.push('<textarea class="pm-cmt-edit" rows="3" autocomplete="off" data-pm-field="cmt-edit">' +
               esc(opts.editDraft == null ? c.body : opts.editDraft) + "</textarea>");
        h.push('<div class="pm-cmt-ft">' +
               '<button type="button" class="btn xs pm-hit" data-pm-act="cmt-save" data-id="' + esc(c.id) + '">保存</button>' +
               '<button type="button" class="btn xs ghost pm-hit" data-pm-act="cmt-cancel">取消</button></div>');
      } else {
        h.push('<div class="pm-cmt-bd">' + esc(c.body) + "</div>");
        /* 只有作者本人才有这两个按钮。判据来自后端算的 can_edit ——
           不给"点下去只会 403"的按钮，那不是权限提示，是误导。 */
        if (pmCanEditComment(c)) {
          h.push('<div class="pm-cmt-ft">' +
                 '<button type="button" class="btn xs pm-hit" data-pm-act="cmt-edit" data-id="' + esc(c.id) + '">编辑</button>' +
                 '<button type="button" class="btn xs ghost pm-hit" data-pm-act="cmt-del" data-id="' + esc(c.id) + '">删除</button></div>');
        }
      }
      h.push("</div>");
    });
    return h.join("");
  }

  /* 评论输入区。opts = {sending, readonly}
     空正文时发送按钮 **disabled**：前端这一道是为了省一次必然 400 的往返，
     后端 C1 仍然会再判 —— 两道都要，不是二选一。 */
  function pmCommentComposerHtml(draft, opts) {
    opts = opts || {};
    var can = pmCanSend(draft) && !opts.sending && !opts.readonly;
    return '<div class="pm-cmt-new">' +
      '<textarea class="pm-cmt-input" rows="3" autocomplete="off" data-pm-field="cmt-body" ' +
      'placeholder="写点什么…（Ctrl+Enter 发送）">' + esc(draft == null ? "" : draft) + "</textarea>" +
      '<button type="button" class="btn sm pm-hit pm-cmt-send" data-pm-act="cmt-send"' +
      (can ? "" : " disabled") + ">" + (opts.sending ? "发送中…" : "发送") + "</button></div>";
  }

  /* 分工（RACI）四组。groups = {r:[],a:[],c:[],i:[]}，元素来自后端。
     opts = {members, folded, readonly}
     折叠只收起**人名**，行本身（角色名 + 「改」）始终在 ——
     连入口都收起来的话，"这里能改分工"这件事就没有任何视觉线索了。 */
  function pmRaciHtml(groups, opts) {
    opts = opts || {};
    var members = opts.members || [];
    var folded = opts.folded || {};
    var h = ['<div class="pm-collab-sec" data-testid="pm-raci">'];
    h.push('<div class="pm-collab-hd"><b>分工</b>' +
           '<span class="pm-muted">一条工作项恰好一个责任人（A）</span></div>');
    RACI_ROLES.forEach(function (role) {
      var users = pmRaciUsers((groups || {})[role.key], members);
      var isFold = !!folded[role.key];
      var names = users.length
        ? users.map(function (u) { return esc(u.name || ("#" + u.user)); }).join("、")
        : '<i class="pm-muted">—</i>';
      h.push('<div class="pm-raci-row" data-role="' + role.key + '">');
      h.push('<span class="pm-raci-lb">' + role.label + "</span>");
      h.push('<span class="pm-raci-vals">' +
        (isFold && users.length ? '<i class="pm-muted">' + users.length + " 人（已收起）</i>" : names) +
        "</span>");
      h.push('<span class="pm-raci-acts">');
      if (users.length) {
        h.push('<button type="button" class="btn xs ghost pm-hit" data-pm-act="raci-fold" data-role="' +
               role.key + '" aria-expanded="' + (isFold ? "false" : "true") + '">' + (isFold ? "展开" : "收起") + "</button>");
      }
      if (!opts.readonly) {
        h.push('<button type="button" class="btn xs pm-hit" data-pm-act="raci-pick" data-role="' +
               role.key + '">改</button>');
      }
      h.push("</span></div>");
    });
    h.push("</div>");
    return h.join("");
  }

  /* 成员选择器。按角色分四个 tab，勾选。
     ⚠ 整个 submit 是 **整体覆盖**（spec §3.2）：选中的全集就是最终分工。
     所以选择器内部必须同时持有四个角色的选择，切 tab 不能丢另一组的意图 ——
     只在"当前 tab"上加人、提交时只发当前 tab，会把另外三组静默清空。 */
  function pmRaciPickerHtml(sel, opts) {
    opts = opts || {};
    sel = sel || {};
    var tab = opts.tab || "r";
    var members = opts.members || [];
    var h = ['<div class="pm-raci-pick" data-testid="pm-raci-pick">'];
    h.push('<div class="seg pm-raci-tabs" role="tablist">');
    RACI_ROLES.forEach(function (role) {
      var on = tab === role.key;
      var nSel = Object.keys(sel[role.key] || {}).filter(function (k) {
        return sel[role.key][k];
      }).length;
      /* pm-hit：角色 tab 是新增的可点元素里最窄的一类（四个并排），
         触摸屏上少这 44px 就会点错角色 —— 而点错角色 = 分工存错。 */
      h.push('<button type="button" class="seg-btn pm-hit' + (on ? " is-on" : "") +
             '" role="tab" aria-selected="' + (on ? "true" : "false") +
             '" data-pm-act="raci-tab" data-role="' + role.key + '">' +
             esc(role.label) + " (" + nSel + ")</button>");
    });
    h.push("</div>");
    h.push('<div class="pm-raci-mem">');
    if (!members.length) {
      /* 空态说真话：没有成员是"没有可勾的人"，不是"加载失败" */
      h.push('<div class="pm-muted">这个项目还没有成员，先在项目里加人</div>');
    }
    members.forEach(function (m) {
      var uid = m.user != null ? m.user : m.id;
      var checked = !!(sel[tab] && sel[tab][String(uid)]);
      h.push('<label class="pm-raci-mrow"><input type="checkbox" autocomplete="off" ' +
             'data-pm-field="raci-user" data-role="' + tab + '" data-user="' + esc(uid) + '"' +
             (checked ? " checked" : "") + "><span>" +
             esc(m.user_name || m.username || ("#" + uid)) + "</span></label>");
    });
    h.push("</div>");
    if (opts.err) h.push('<div class="pm-err" data-testid="pm-raci-err">' + esc(opts.err) + "</div>");
    h.push('<div class="pm-raci-ft">' +
           '<button type="button" class="btn sm pm-hit" data-pm-act="raci-save"' +
           (opts.saving ? " disabled" : "") + ">" + (opts.saving ? "保存中…" : "保存") + "</button>" +
           '<button type="button" class="btn sm ghost pm-hit" data-pm-act="raci-cancel">取消</button></div>');
    h.push("</div>");
    return h.join("");
  }

  /* 依赖两组的标签。顺序照 §4.3 的示意图：「← 被我依赖」在上、「→ 依赖我」在下。 */
  var DEP_GROUP_LABEL = {
    onIt: "← 被我依赖",   /* direction=in：对方是前置，我必须等它 */
    onMe: "→ 依赖我"      /* direction=out：我是前置，对方等我 */
  };

  /* 依赖区。opts = {items, form:{open,to,type,err,saving}, readonly}
     `items` 是同项目的其它工作项（下拉候选），由调用方给（它懂树结构，这里不懂）。 */
  function pmDepsHtml(deps, opts) {
    opts = opts || {};
    var groups = { onIt: [], onMe: [] };
    (deps || []).forEach(function (d) {
      var k = pmDepGroup(d.direction);
      (groups[k] || groups.onIt).push(d);
    });
    var h = ['<div class="pm-collab-sec" data-testid="pm-deps">'];
    h.push('<div class="pm-collab-hd"><b>依赖</b>' +
           '<span class="pm-muted">只会提示冲突，不自动改日期</span></div>');
    ["onIt", "onMe"].forEach(function (g) {
      var arr = groups[g] || [];
      h.push('<div class="pm-dep-grp" data-group="' + g + '">');
      h.push('<b class="pm-dep-hd">' + DEP_GROUP_LABEL[g] + " (" + arr.length + ")</b>");
      if (!arr.length) h.push('<div class="pm-dep-none pm-muted">—</div>');
      arr.forEach(function (d) {
        var other = d.other_item || {};
        var typeTxt = d.dep_type_display || DEP_TYPE_LABEL[d.dep_type] || d.dep_type || "";
        h.push('<div class="pm-dep-row" data-dep="' + esc(d.id) + '">');
        h.push('<span class="pm-dep-t" title="' + esc(other.title || "") + '">' +
               esc(other.title || "—") + "</span>");
        h.push('<span class="pm-badge mute pm-dep-type">' + esc(typeTxt) + "</span>");
        /* violation 非空 = 当前日期不满足约束。**不许静默**：
           这一格是"这条依赖排不通"的唯一提示，颜色走 --danger token。 */
        if (d.violation) {
          h.push('<span class="pm-dep-bad" data-testid="pm-dep-bad-' + esc(d.id) + '">⚠ ' +
                 esc(d.violation) + "</span>");
        }
        if (!opts.readonly) {
          h.push('<button type="button" class="btn xs ghost pm-hit pm-dep-del" data-pm-act="dep-del" ' +
                 'data-id="' + esc(d.id) + '" title="删除这条依赖" aria-label="删除依赖 ' +
                 esc(other.title || "") + '">×</button>');
        }
        h.push("</div>");
      });
      h.push("</div>");
    });

    if (!opts.readonly) {
      var f = opts.form || {};
      if (!f.open) {
        h.push('<div class="pm-dep-add"><button type="button" class="btn sm pm-hit" ' +
               'data-pm-act="dep-add-open" data-testid="pm-dep-add-open">+ 添加依赖</button></div>');
      } else {
        var items = opts.items || [];
        h.push('<div class="pm-dep-form" data-testid="pm-dep-form">');
        h.push('<label class="pm-fld"><span>前置工作项</span><select data-pm-field="dep-to" autocomplete="off">' +
               '<option value="">（选择…）</option>' +
               items.map(function (it) {
                 return '<option value="' + esc(it.id) + '"' +
                        (String(f.to) === String(it.id) ? " selected" : "") + ">" +
                        esc(it.title || ("#" + it.id)) + "</option>";
               }).join("") + "</select></label>");
        h.push('<label class="pm-fld"><span>类型</span><select data-pm-field="dep-type" autocomplete="off">' +
               ["fs", "ss", "ff"].map(function (t) {
                 return '<option value="' + t + '"' + ((f.type || "fs") === t ? " selected" : "") + ">" +
                        esc(DEP_TYPE_LABEL[t]) + "</option>";
               }).join("") + "</select></label>");
        h.push('<button type="button" class="btn sm pm-hit" data-pm-act="dep-add"' +
               (f.saving ? " disabled" : "") + ">" + (f.saving ? "添加中…" : "添加") + "</button>");
        h.push('<button type="button" class="btn sm ghost pm-hit" data-pm-act="dep-add-cancel">取消</button>');
        if (f.err) h.push('<div class="pm-err">' + esc(f.err) + "</div>");
        h.push("</div>");
      }
    }
    h.push("</div>");
    return h.join("");
  }

  /* 优先级下拉（编辑表单用）。值必须是后端 choices 的原值（urgent/high/…）。 */
  function pmPrioritySelectHtml(cur) {
    var k = pmPrioKey(cur);
    return '<select data-pm-field="priority" autocomplete="off">' +
      PRIORITY_KEYS.map(function (p) {
        return '<option value="' + p + '"' + (p === k ? " selected" : "") + ">" +
               PRIORITY_LABEL[p] + "</option>";
      }).join("") + "</select>";
  }

  /* 标签多选 chip。ids 是**要提交的 label_ids**（写入口），不是 labels（读出口）。
     两个通道分开是刻意的（spec §3.5）：把读出口原样传回去会 400。 */
  function pmLabelChipsHtml(labels, ids) {
    var on = {};
    (ids || []).forEach(function (i) { on[String(i)] = 1; });
    var list = labels || [];
    if (!list.length) return '<span class="pm-muted">还没有标签（点右边新建）</span>';
    return list.map(function (l) {
      var sel = !!on[String(l.id)];
      return '<button type="button" class="pm-chip pm-label-chip pm-label-' + esc(l.color || "gray") +
        (sel ? " is-on" : "") + '" data-pm-act="label-toggle" data-id="' + esc(l.id) +
        '" aria-pressed="' + (sel ? "true" : "false") + '">' + esc(l.name) + "</button>";
    }).join("");
  }

  var Pure = {
    DAY_MS: DAY_MS, ZOOMS: ZOOMS, STEP_DAYS: STEP_DAYS, MIN_TICK_PX: MIN_TICK_PX,
    EDGE_MAX: EDGE_MAX, EDGE_MIN: EDGE_MIN, ROW_H: ROW_H, BAR_H: BAR_H,
    LANE_HD_W: LANE_HD_W, API_BASES: API_BASES,
    ITEM_STATUS: ITEM_STATUS, PROJECT_STATUS: PROJECT_STATUS, ITEM_KIND: ITEM_KIND,
    TRANSITIONS: TRANSITIONS,
    PRIORITY_KEYS: PRIORITY_KEYS, PRIORITY_LABEL: PRIORITY_LABEL, RACI_ROLES: RACI_ROLES,
    RACI_MSG_NO_A: RACI_MSG_NO_A, RACI_MSG_MULTI_A: RACI_MSG_MULTI_A,
    dayNum: dayNum, dayStr: dayStr, dayMD: dayMD, dayOfToday: dayOfToday,
    fmtSpan: fmtSpan, pickStep: pickStep, firstTickDay: firstTickDay,
    buildScale: buildScale, snapDays: snapDays, dragBounds: dragBounds,
    reschedulePayload: reschedulePayload, statusCls: statusCls,
    projectStatusCls: projectStatusCls, layoutGantt: layoutGantt,
    visibleLanes: visibleLanes, hiddenCountByParent: hiddenCountByParent,
    lateTailWidth: lateTailWidth,
    pmPrioKey: pmPrioKey, pmPrioLabel: pmPrioLabel, pmPrioCls: pmPrioCls,
    pmPrioRank: pmPrioRank, pmPrioHtml: pmPrioHtml, pmPrioDotHtml: pmPrioDotHtml,
    pmRaciGuard: pmRaciGuard, pmCanEditComment: pmCanEditComment,
    pmRaciSelToArrays: pmRaciSelToArrays,
    pmCommentKey: pmCommentKey, pmSortComments: pmSortComments,
    pmUpsertComment: pmUpsertComment, pmDepGroup: pmDepGroup,
    pmBuildQuery: pmBuildQuery, pmFmtTime: pmFmtTime, pmRaciUsers: pmRaciUsers,
    pmCanSend: pmCanSend, pmRoleLabel: pmRoleLabel,
    DEP_TYPE_LABEL: DEP_TYPE_LABEL, DEP_GROUP_LABEL: DEP_GROUP_LABEL,
    pmCommentsHtml: pmCommentsHtml, pmCommentComposerHtml: pmCommentComposerHtml,
    pmRaciHtml: pmRaciHtml, pmRaciPickerHtml: pmRaciPickerHtml,
    pmDepsHtml: pmDepsHtml, pmPrioritySelectHtml: pmPrioritySelectHtml,
    pmLabelChipsHtml: pmLabelChipsHtml
  };
  /* node 里只测纯函数（见 static/smoke.test.js 末节） */
  global.PmGantt = Pure;

  /* =====================================================================
     二、控制器层（只在浏览器里跑）
     ===================================================================== */
  if (typeof document === "undefined") return;

  /* 页面状态：一个对象，只这一个来源。
     （列表 / 树 / 甘特都读写它，避免"两个写入方"） */
  var state = {
    host: null, api: null, toast: null, readonly: false,
    view: "", tab: "list",
    base: null,                        /* 探测出来的接口前缀，见 API_BASES */
    list: { loading: false, err: "", rows: [], total: 0, orderBy: "plan_finish", orderDir: "",
            f: { status: "", owner: "", kw: "", overdue: false } },
    detail: { loading: false, err: "", forbidden: false, id: 0, p: null,
              items: [], milestones: [], orders: [], workOrders: [], members: [],
              collapsed: {}, editing: 0, draft: null, saveErr: "", saving: false,
              /* 保存信号（ui_spec §3.6）：dirty = 有未保存改动，savedAt = 上次成功保存时刻，
                 error = 最近一次失败原因；status 枚举 idle|dirty|saving|saved|error */
              saveStatus: { dirty: false, savedAt: null, error: "", status: "idle" },
              /* 里程碑同步中：按钮要变成"生成中…"并禁用（连点会重复打接口，
                 虽然接口幂等，但用户会以为"点了两次是不是建了两份"）。 */
              syncing: false,
              wo: { open: false, kw: "", loading: false, rows: [], itemId: 0, err: "" },
              /* ---------- P0 协作层（spec §4.1–§4.4）----------
                 为什么全塞在 state.detail 里而不是另起一个 state.collab：
                 协作区的一切都是"**当前项目下的某条工作项**"的附属信息，
                 离开项目/离开工作项就没有意义。另起平行对象必然出现
                 "切了项目但合作区还挂着上一条任务"这类漂移（本项目已因两个真相返工过三次）。
                 以 `itemId` 为唯一锚点：它变了就整块重置，渲染时只认它。 */
              collab: {
                itemId: 0,          /* 当前展开协作区的工作项 id（0 = 未展开） */
                loading: false, err: "",
                comments: [],       /* 升序（后端已按 created_at 排，前端再过一遍 pmSortComments） */
                commentsErr: "",
                draft: "",          /* 评论输入框内容 */
                sending: false,
                editingId: 0,       /* 正在编辑的评论 id */
                editDraft: "",
                /* 分工：GET 回来的四组原样存（{r,a,c,i}），元素是后端序列化对象 */
                raci: { r: [], a: [], c: [], i: [] },
                raciErr: "",
                /* 选择器：sel 是**四组的全量草稿**（{r:{uid:1},...}），
                   PUT 是整体覆盖，所以必须同时持有四组，不能只存当前 tab。 */
                picker: { open: false, tab: "r", sel: { r: {}, a: {}, c: {}, i: {} } },
                raciSaving: false,
                raciFolded: {},     /* 哪些角色组被收起（纯视图状态，按工作项重置） */
                deps: [], depsErr: "",
                depForm: { open: false, to: "", type: "fs", err: "", saving: false },
                labels: [],         /* 全局标签（编辑表单的 chip 用） */
                labelsErr: "",
                /* 标签表的取数状态（整页取一次就够，见 ensureLabels） */
                __labelsLoaded: false, __labelsLoading: false,
                /* 新建标签的小表单（就地展开，不做弹窗：建一个标签不值得让整页变暗） */
                newLabelOpen: false, newLabelName: "", newLabelColor: "blue",
                labelErr: "", labelSaving: false
              } },
    gantt: { loading: false, err: "", group: "stage", zoom: "week",
             from: "", to: "", data: null, lanes: [], bars: [], layout: null,
             collapsed: {}, lock: false, drag: null, scale: null, nowX: null,
             stats: { bars: 0, lanes: 0, builds: 0 } },
    my: { loading: false, err: "", rows: [], onlyOverdue: false },
    create: { open: false, saving: false, err: "", code: "", name: "", start: "", end: "", remark: "" },
    itemForm: { open: false, saving: false, err: "", kind: "stage", title: "", start: "", end: "", parent: "" }
  };

  /* ---------- 保存信号小工具（ui_spec §3.6）----------
     状态机：idle → 输入 → dirty → 点保存 → saving → 成功 → saved → 2s 后 idle
                                                       ↘ 失败 → error（等用户再试）
     为什么用 setStatus() 而不是三处保存入口各自改 saveStatus：
       1. "saved → 2s 后回到 idle" 这个定时器只应该有一个来源，三处各写一份会互相覆盖；
       2. "dirty 只在 editable 字段变化时置 true" 的判据也要集中在 setDirty 里，
          否则列表过滤器（search/筛状态）每次输入都亮脏状态，会让人以为"列表也要保存"。 */
  var _savedTimer = null;
  function setStatus(patch) {
    var S = state.detail.saveStatus;
    Object.assign(S, patch);
    if (_savedTimer) { clearTimeout(_savedTimer); _savedTimer = null; }
    if (S.status === "saved") {
      _savedTimer = setTimeout(function () {
        /* dirty 置 false 的时机：**保存成功后**，不是"输入就置 dirty"的反义。
           用户在 saved 后再改一个字 → onInput 置 dirty，saved 被覆盖（正常）；
           用户在 saved 后没改 → 2s 后自动回到 idle，savedAt 还在，下次保存成功会覆盖。 */
        S.status = S.dirty ? "dirty" : "idle";
        renderSaveStatus();
      }, 2000);
    }
    renderSaveStatus();
  }
  /* 哪些 editable 字段算"未保存改动"：
     draft（工作项编辑）、collab 全量（评论/分工/依赖/标签，都是协作区内的写操作）、
     create（新建项目）、itemForm（新建工作项）。列表过滤器（state.list.f.*）
     /甘特过滤器（state.gantt.from/to）不算——那是查询条件，不是"要保存的东西"。 */
  var EDITABLE_FIELDS = {
    /* 详情页 editable */
    "plan-start": true, "plan-end": true, "progress": true, "block-reason": true,
    /* 协作区 */
    "cmt-body": true, "cmt-edit": true,
    "dep-to": true, "dep-type": true, "dep-name": true,
    "label-name": true, "label-color": true,
    "raci-user": true,
    /* 新建项目 / 新建工作项 */
    "c-code": true, "c-name": true, "c-start": true, "c-end": true, "c-remark": true,
    "i-kind": true, "i-title": true, "i-start": true, "i-end": true, "i-parent": true,
    /* 工单关联面板的 kw 是查询条件，不算（见 EDITABLE_FIELDS 反义） */
  };
  function markDirty() { setStatus({ dirty: true, status: "dirty", error: "" }); }

  /* 根据 saveStatus 渲染 #pmSaveStatus span。
     pm list / gantt / my 视图没开详情时 DOM 目标不存在，静默跳过。
     时间格式沿用 pad2 + getHours/getMinutes（项目约定，见 pad2 定义）。 */
  function renderSaveStatus() {
    var S = state.detail.saveStatus;
    var node = document.getElementById ? document.getElementById("pmSaveStatus") : null;
    if (!node) return;
    var t = "";
    var cls = "pm-save-status pm-muted";
    var attr = "idle";
    if (S.status === "dirty")    { t = "有未保存改动";          cls = "pm-save-status pm-warn";   attr = "dirty"; }
    else if (S.status === "saving") { t = "保存中…";              cls = "pm-save-status pm-muted";   attr = "saving"; }
    else if (S.status === "saved") {
      var d = S.savedAt ? new Date(S.savedAt) : new Date();
      t = "已保存 · " + pad2(d.getHours()) + ":" + pad2(d.getMinutes());
      cls = "pm-save-status pm-muted"; attr = "saved";
    }
    else if (S.status === "error") {
      t = "保存失败：" + (S.error || "未知错误");
      cls = "pm-save-status pm-err"; attr = "error";
    }
    node.className = cls;
    node.setAttribute("data-save-status", attr);
    node.textContent = t;
  }

  /* ---------- 小工具 ---------- */
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }
  /* HTML 转义。本文件用字符串拼 HTML（列表/树的行数多、模板更直观），
     所以**每个插值都必须过这里**。项目标题、负责人姓名、工单号都来自后端，
     里面出现一个 `<` 就会把后面的标签结构吃掉 —— 那是最难查的一类"样式突然坏了"。 */
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function enc(v) { return encodeURIComponent(String(v == null ? "" : v)); }
  function num(v) { var n = Number(v); return isFinite(n) ? n : null; }

  function toast(msg, kind) {
    if (typeof state.toast === "function") state.toast(msg, kind || "warn");
  }

  function debounce(fn, ms) {
    var t = null;
    return function () {
      var args = arguments, self = this;
      if (t) clearTimeout(t);
      t = setTimeout(function () { t = null; fn.apply(self, args); }, ms);
    };
  }

  /* ---------- 统一取数 ----------
     注入的 api 就是 app.js 里那个 `API`（带 CSRF、401 跳登录、409/403 分流）。
     本文件不自己 fetch：那会造出第二套鉴权与错误行为。

     五种动词：GET / POST / PATCH / PUT / DELETE，全部直接委托注入面。
     ⚠ PUT（RACI 整体覆盖）与 DELETE（评论/依赖/标签删除）依赖
     **app.js 的 loadPm 把 put/del 一并注入**（已于 2026-10-30 补上）。
     这里**不做"缺了方法就降级"的兜底**：降级会把"存不进去"伪装成"存进去了"。
     注入面的完整性由 smoke 的一条跨文件断言守（断言 loadPm 的 api 字面量里
     有 put 与 del 两个键）—— 守卫放在测试里，比运行期分支更难被绕过。 */
  function request(method, path, body) {
    var bases = state.base ? [state.base] : API_BASES;
    var M = String(method || "GET").toUpperCase();
    var i = 0;
    function one() {
      var base = bases[i];
      var url = base + path;
      var p;
      if (M === "POST") p = state.api.post(url, body || {});
      else if (M === "PATCH") p = state.api.patch(url, body || {});
      else if (M === "PUT") p = state.api.put(url, body || {});
      else if (M === "DELETE") p = state.api.del(url);   /* del 不带 body */
      else p = state.api.get(url);
      return Promise.resolve(p).then(function (r) {
        if (!state.base) state.base = base;             /* 基准定下来就不再探测 */
        return r;
      }, function (e) {
        /* 只有"基准还没定"时才换下一个前缀；定下来之后 404 就是真 404 */
        if (!state.base && e && e.status === 404 && i < bases.length - 1) { i++; return one(); }
        throw e;
      });
    }
    return one();
  }

  function errText(e) {
    if (!e) return "请求失败";
    return String(e.message || e.detail || e || "请求失败");
  }
  /* 把后端列表响应的三种可能形状（{items}/{results}/裸数组）归一。
     §8 契约写的是 items，但现有多数接口是 DRF 的 results —— 兼容两种即可，
     不做"猜"：三种之外的形状按"响应格式不认识"报出来，不静默成空列表。 */
  function rowsOf(r) {
    if (!r) return [];
    if (Array.isArray(r)) return r;
    if (Array.isArray(r.items)) return r.items;
    if (Array.isArray(r.results)) return r.results;
    return null;
  }
  function totalOf(r, fallback) {
    if (r && typeof r.total === "number") return r.total;
    if (r && typeof r.count === "number") return r.count;
    return fallback;
  }

  /* =====================================================================
     壳：mount / unmount / 分段切换
     ===================================================================== */
  function mount(opts) {
    opts = opts || {};
    state.host = opts.host || $("#pmPage");
    if (!state.host) return Promise.resolve();
    state.api = opts.api;
    state.toast = opts.toast;
    state.readonly = !!opts.readonly;
    state.view = opts.view || "";

    bindOnce(state.host);

    /* 视图 → 初始页签；带 ?id= 的深链直接进详情（刷新后仍在原处） */
    var q = opts.query || {};
    var tab = "list";
    if (state.view === "pm_gantt") tab = "gantt";
    else if (state.view === "pm_my") tab = "my";
    if (q.id) tab = "detail";

    return setTab(tab, { id: q.id ? Number(q.id) : 0, silent: true });
  }

  function unmount() {
    /* 拖拽中切页：把指针状态清掉，否则回来时 lock 还是 true（所有条都拖不动）。
       这类"锁没释放"的 bug 只在切页后出现，最常见的表现是"拖一次之后就拖不动了"。 */
    state.gantt.drag = null;
    state.gantt.lock = false;
    state.host = null;
  }

  /* 事件一律**委托**到 #pmPage 上：
     行/条是渲染出来的，给每个元素单独挂 listener 会在每次重渲染时泄漏一批。
     `__pmBound` 守卫防"同一页 mount 两次 → 请求翻倍"（SPA 里切页会再调 mount）。 */
  function bindOnce(root) {
    if (root.__pmBound) return;
    root.__pmBound = true;
    root.addEventListener("click", onClick);
    root.addEventListener("input", onInput);
    root.addEventListener("change", onChange);
    root.addEventListener("keydown", onKeyDown);
    root.addEventListener("pointerdown", onPointerDown);
  }

  /* 只切"看得见哪一块"，不取数。单独抽出来是为了让性能自测能
     不经网络直接进入甘特（否则 bench 会被一个在途请求覆盖掉）。
     隐藏用 CSS 的 `#pmPage[data-tab=...]` 规则，不用 x-if：
     四块容器常驻，切页签不会重建 DOM（甘特的滚动位置也就不会丢）。 */
  function showTabOnly(tab) {
    state.tab = tab;
    var root = state.host;
    if (root) root.dataset.tab = tab;
    $all("[data-pm-go]", root).forEach(function (b) {
      var on = b.getAttribute("data-pm-go") === tab ||
               (tab === "detail" && b.getAttribute("data-pm-go") === "list");
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  function setTab(tab, opt) {
    opt = opt || {};
    showTabOnly(tab);
    if (tab === "list") return loadList(opt);
    if (tab === "gantt") return loadGantt(opt);
    if (tab === "my") return loadMy(opt);
    if (tab === "detail") return openDetail(opt.id || state.detail.id || 0, opt);
    return Promise.resolve();
  }

  /* =====================================================================
     二·1 项目列表（列定义照 §4.5，一字不改）
     ===================================================================== */
  var sortTitle = { plan_finish: "计划完成", code: "项目编码", name: "项目名称",
                    status: "状态", progress: "进度", delay_days: "延误" };

  function loadList(opt) {
    opt = opt || {};
    var L = state.list;
    L.loading = true; L.err = "";
    renderList();
    var f = L.f;
    var qs = ["page_size=200"];
    /* ① 排序**在页内做**（见 renderList 的 sortRows），不发给服务端。
         原因（不是偷懒）：后端的 ordering 白名单只认 code/name/status/plan_finish
         这几个真列，而"进度 / 延误"是聚合出来的派生列 —— 发过去会被**静默忽略**，
         表现为"点表头没反应"。而这一页一次最多 200 行、已经全在内存里，
         页内排序既即时又没有"服务端不认"的风险。
         仍然带 `ordering=`：它是首屏的默认顺序提示（服务端没收到也按自己默认走，
         两边都合理，不构成两个真相）。 */
    qs.push("ordering=plan_finish");
    /* ② 状态/关键字也交给服务端（标准 DRF 风格），但**页内仍会再过一遍**
          —— 见 refine()。为什么两遍不算"两个真相"：
          过滤不是派生，它只是"少显示几行"；服务端先滤、前端再滤，结果幂等。
          好处是后端若不认识这两个参数名，界面不会静默显示全部（那会让人以为没筛）。 */
    if (f.status) qs.push("status=" + enc(f.status));
    if (f.kw) qs.push("kw=" + enc(f.kw));
    return request("GET", "/projects/?" + qs.join("&")).then(function (r) {
      var rows = rowsOf(r);
      if (rows === null) throw new Error("项目列表响应格式不认识（缺 items/results）");
      L.rows = rows;
      /* 总数：接口的信封里带 count，但共用的 API 层只透出 data（它被
         "谁都不该关心信封"这条约定约束着）。所以这里用行数当总数，
         并在达到单页上限时**显形**提示（不假装"就这么多"）。 */
      L.total = rows.length;
      L.capped = rows.length >= 200;
      L.loading = false;
      renderList();
    }, function (e) {
      L.loading = false;
      /* 加载失败**不许显示"暂无数据"**（§4.8）：两者的处置完全不同 —— 
         一个是去找人建项目，一个是点重试。 */
      L.err = errText(e);
      renderList();
    });
  }

  /* 页内细化：只做服务端不一定支持的那几项（负责人 / 只看超期），
     外加对 status/kw 的幂等复筛。返回 {rows, total}。 */
  function refine(rows, f) {
    var out = (rows || []).filter(function (r) {
      if (f.status && r.status !== f.status) return false;
      if (f.owner) {
        var own = String(r.owner_name || "");
        if (f.owner === "__none__" ? own !== "" : own !== f.owner) return false;
      }
      if (f.overdue && !(Number(r.delay_days) > 0)) return false;
      if (f.kw) {
        var hay = [r.code, r.name, r.owner_name, (r.customer_names || []).join(" ")]
          .join(" ").toLowerCase();
        if (hay.indexOf(String(f.kw).toLowerCase()) < 0) return false;
      }
      return true;
    });
    return out;
  }

  function ownerChoices(rows) {
    var seen = {}, out = [];
    (rows || []).forEach(function (r) {
      var o = String(r.owner_name || "");
      if (!o || seen[o]) return;
      seen[o] = 1; out.push(o);
    });
    out.sort();
    return out;
  }

  /* 页内排序。数值列（进度/延误/任务数）按数字比，日期列按字符串比（YYYY-MM-DD
     的字典序就是时间序）—— 两件事分开，是因为用字符串比数字会出现 "9" > "12"。
     空值一律排最后：空的"计划完成"不该抢在"下周就要交"的那几行前面。 */
  var NUM_COLS = { progress: 1, delay_days: 1, task_count: 1, done_count: 1 };
  function sortRows(rows, key, dir) {
    if (!key) return rows;
    var sign = dir === "-" ? -1 : 1;
    return rows.slice().sort(function (a, b) {
      var va = a ? a[key] : null, vb = b ? b[key] : null;
      var ea = (va === null || va === undefined || va === ""), eb = (vb === null || vb === undefined || vb === "");
      if (ea && eb) return 0;
      if (ea) return 1;                     /* 空值永远在最后（不随方向翻转） */
      if (eb) return -1;
      if (NUM_COLS[key]) return (Number(va) - Number(vb)) * sign;
      return String(va) === String(vb) ? 0 : (String(va) < String(vb) ? -sign : sign);
    });
  }

  function progressCell(pct, extraCls) {
    var p = num(pct);
    if (p === null) return '<span class="pm-muted">—</span>';
    p = Math.max(0, Math.min(100, Math.round(p)));
    return '<span class="pm-prog' + (extraCls ? " " + extraCls : "") + '" title="' + p + '%">' +
           '<i style="width:' + p + '%"></i></span><b class="pm-pct num">' + p + '%</b>';
  }

  function renderList() {
    var box = $("#pmListBox", state.host);
    if (!box) return;
    var L = state.list;
    var rows = sortRows(refine(L.rows, L.f), L.orderBy, L.orderDir);
    var owners = ownerChoices(L.rows);

    var h = [];
    h.push('<div class="pm-toolbar">');
    h.push('<label class="pm-fld"><span>状态</span><select data-pm-field="status">' +
      '<option value="">全部</option>' +
      Object.keys(PROJECT_STATUS).map(function (k) {
        return '<option value="' + k + '"' + (L.f.status === k ? " selected" : "") + ">" +
               PROJECT_STATUS[k] + "</option>";
      }).join("") + "</select></label>");
    h.push('<label class="pm-fld"><span>负责人</span><select data-pm-field="owner">' +
      '<option value="">全部</option><option value="__none__"' +
      (L.f.owner === "__none__" ? " selected" : "") + ">未指派</option>" +
      owners.map(function (o) {
        return '<option value="' + esc(o) + '"' + (L.f.owner === o ? " selected" : "") + ">" +
               esc(o) + "</option>";
      }).join("") + "</select></label>");
    h.push('<label class="pm-fld pm-fld-kw"><span>关键字</span>' +
      '<input type="search" data-pm-field="kw" autocomplete="off" ' +
      'placeholder="项目编码 / 名称 / 客户" value="' + esc(L.f.kw) + '"></label>');
    h.push('<label class="pm-chk"><input type="checkbox" data-pm-field="overdue" autocomplete="off"' +
      (L.f.overdue ? " checked" : "") + "><span>只看超期</span></label>");
    h.push('<span class="pm-spacer"></span>');
    h.push('<span class="pm-count">' + (L.loading ? "加载中…" :
      ("显示 " + rows.length + " / 共 " + L.total + " 条" + (L.capped ? "（已达单页上限 200）" : ""))) + "</span>");
    h.push('<button type="button" class="btn sm" data-pm-act="new-project" data-testid="pm-new-project">+ 新建项目</button>');
    h.push("</div>");

    if (state.create.open) h.push(renderCreateForm());

    if (L.err) {
      h.push('<div class="banner err" data-testid="pm-list-err"><span class="material-symbols-outlined">error</span>' +
        "<span>" + esc(L.err) + "</span>" +
        '<button type="button" class="btn" data-pm-act="retry-list">重试</button></div>');
    }

    if (!L.err && !L.loading && !rows.length) {
      /* 三种空态三句话（§4.8 明令）：0 个项目 / 被筛掉 / 加载失败
         这里前两种就够 —— 失败那条在上面单独渲染，绝不落到"暂无数据"。 */
      var filtered = !!(L.f.status || L.f.owner || L.f.kw || L.f.overdue);
      /* 空态文案（§4.8 要求区分"没有项目"与"看不到项目"）：
         ⚠ 接口**没法区分**这两种 —— `visible_projects()` 在服务端就把不可见的项目滤掉了，
         返回空数组时前端拿不到"全库有几个项目"这个数。
         所以这里不编两个数，而是给一句**同时为真**的话（并说清可见性规则），
         把缺口留在汇报里，而不是猜一个看起来更贴心的文案。
         （"还没有项目"这句话在"你还没被拉进任何项目"时是错的，会让人去找人建项目。） */
      h.push('<div class="empty-cell" data-testid="pm-list-empty">' +
        (filtered
          ? "当前筛选条件下没有项目（清空筛选看看）"
          : "没有可显示的项目：可能还没建，也可能是你还没被加入任何项目（可见性由项目成员决定，不按车间划分）") +
        "</div>");
    }

    if (!L.err && rows.length) {
      /* 表头：可排序列带 data-pm-sort；排序状态显示箭头（↑/↓），
         默认按"计划完成"升序 —— 项目经理最先要知道"最近要交的是哪几个"。 */
      var th = function (prop, label, extra) {
        var on = L.orderBy === prop;
        var mark = on ? (L.orderDir === "-" ? " ↓" : " ↑") : "";
        return '<th class="pm-th-sort' + (extra ? " " + extra : "") + '" data-pm-sort="' + prop +
               '" title="按' + esc(label) + "排序" + '"' + (on ? ' aria-sort="' + (L.orderDir === "-" ? "descending" : "ascending") + '"' : "") + ">" +
               esc(label) + '<i class="pm-sort-mark">' + mark + "</i></th>";
      };
      h.push('<table class="tbl loose pm-tbl" data-testid="pm-list"><thead><tr>');
      h.push(th("code", "项目编码"));
      h.push(th("name", "项目名称"));
      h.push("<th>客户</th>");
      h.push(th("status", "状态"));
      h.push(th("plan_finish", "计划完成"));
      h.push(th("delay_days", "延误", "r"));
      h.push(th("progress", "进度"));
      h.push('<th class="r">任务数 / 完成</th>');
      h.push("<th>负责人</th>");
      h.push("</tr></thead><tbody>");
      rows.forEach(function (r) {
        /* 延误：**只显示后端给的事实**。后端 delay_days = max(0, today - plan_finish)，
           所以"0"的含义是"没超期"，不是"还剩几天"（那是另一个字段，接口没给）。
           早期这里写过一个 `余 N 天` 分支 —— 它永远不会被走到（后端不会返回负数），
           属于"看起来支持、实际不支持"的死代码，删掉。 */
        var delay = num(r.delay_days);
        var delayCell = delay === null ? '<span class="pm-muted">—</span>'
          : (delay > 0 ? '<span class="pm-late num">超期 ' + delay + " 天</span>"
                       : '<span class="pm-ok num">未超期</span>');
        /* 客户为空 = 内部项目（§4.5 明令：显示"内部项目"，不显示 —）。
           字段名照后端 serializers.py：`customer_name`（单个名字串），
           不是 customer_names 数组 —— 早期按数组写会渲染成空。 */
        var cust = r.customer_name || "内部项目";
        var tc = num(r.task_count) || 0, dc = num(r.done_count) || 0;
        h.push('<tr class="pm-row" data-pm-project="' + esc(r.id) + '" tabindex="0" data-testid="pm-row-' + esc(r.id) + '">');
        h.push('<td class="num">' + esc(r.code) + "</td>");
        h.push('<td class="pm-name">' + esc(r.name) + "</td>");
        h.push("<td>" + esc(cust) + "</td>");
        h.push('<td><span class="pm-badge ' + projectStatusCls(r.status) + '">' +
               esc(r.status_display || PROJECT_STATUS[r.status] || r.status || "—") + "</span></td>");
        h.push('<td class="num">' + esc(r.plan_finish || "—") + "</td>");
        h.push('<td class="r">' + delayCell + "</td>");
        h.push("<td>" + progressCell(r.progress) + "</td>");
        /* 分母为 0 时显示 0/0（§4.5 明令），**不显示 100%** —— 
           "没有任务"和"全部完成"在进度条上长得一样，是会误导人的。 */
        h.push('<td class="r num" title="已完成 ' + dc + " 条，共 " + tc + ' 条">' + dc + "/" + tc + "</td>");
        h.push("<td>" + (r.owner_name ? esc(r.owner_name) : '<span class="pm-muted">未指派</span>') + "</td>");
        h.push("</tr>");
      });
      h.push("</tbody></table>");
    }

    box.innerHTML = h.join("");
    box.hidden = false;
  }

  function renderCreateForm() {
    var c = state.create;
    return '<div class="pm-form" data-testid="pm-create-form">' +
      '<div class="pm-form-hd"><b>新建项目</b><span class="pm-muted">客户与负责人在详情页头部的「编辑」里指派</span></div>' +
      '<div class="pm-form-grid">' +
      fld("项目编码", '<input data-pm-field="c-code" autocomplete="off" placeholder="例如 P-2026-01" value="' + esc(c.code) + '">') +
      fld("项目名称", '<input data-pm-field="c-name" autocomplete="off" value="' + esc(c.name) + '">') +
      fld("计划开始", '<input type="date" data-pm-field="c-start" autocomplete="off" value="' + esc(c.start) + '">') +
      fld("计划完成", '<input type="date" data-pm-field="c-end" autocomplete="off" value="' + esc(c.end) + '">') +
      fld("备注", '<input data-pm-field="c-remark" autocomplete="off" value="' + esc(c.remark) + '">') +
      "</div>" +
      (c.err ? '<div class="pm-err">' + esc(c.err) + "</div>" : "") +
      '<div class="pm-form-ft"><button type="button" class="btn sm" data-pm-act="create-project"' +
      (c.saving ? " disabled" : "") + ">" + (c.saving ? "保存中…" : "保存") + "</button>" +
      '<button type="button" class="btn sm ghost" data-pm-act="cancel-create">取消</button></div></div>';
  }

  function fld(label, inner) {
    return '<label class="pm-fld"><span>' + esc(label) + "</span>" + inner + "</label>";
  }

  /* =====================================================================
     二·2 项目详情（三段竖向，§4.6）
     ===================================================================== */
  function openDetail(id, opt) {
    opt = opt || {};
    if (!id) { return setTab("list"); }
    /* 切页签放在这里而不是只放在调用方：详情有**三条进入路径**
       （列表行点击 / 我的任务行点击 / URL 深链 ?id=），
       只在其中一处切，另外两条会"数据加载了但界面还停在列表上"——
       这次实测就是这样：DOM 有内容，但它所在容器 display:none，
       表现是"点了行没反应"。 */
    showTabOnly("detail");
    var D = state.detail;
    /* 换项目时把协作区整块收掉：`collab.itemId` 是**跨项目可能撞号**的
       纯数字 id（项目 1 的任务 5 和项目 2 的任务 5 都存在）。不清它，
       进了新项目会看到"上一条任务的评论"——这会被当成数据串了。 */
    if (Number(D.id) !== Number(id)) {
      var CC = D.collab;
      CC.itemId = 0; CC.comments = []; CC.commentsErr = "";
      CC.raci = { r: [], a: [], c: [], i: [] }; CC.raciErr = "";
      CC.picker = { open: false, tab: "r", sel: { r: {}, a: {}, c: {}, i: {} } };
      CC.deps = []; CC.depsErr = "";
      CC.newLabelOpen = false; CC.labelErr = "";
    }
    D.id = Number(id);
    D.editing = 0; D.draft = null;
    /* 切项目/详情时把保存状态重置：上一条任务的 dirty / savedAt 不能串过来。
       刷新页面后状态本来就该是 idle（因为确实没存）。 */
    D.saveStatus = { dirty: false, savedAt: null, error: "", status: "idle" };
    D.loading = true; D.err = ""; D.forbidden = false;
    renderDetail();
    return request("GET", "/projects/" + D.id + "/").then(function (r) {
      D.p = r || {};
      D.items = buildTree(r.items || r.work_items || []);
      D.milestones = r.milestones || collectMilestones(D.items);
      D.orders = r.linked_sales_orders || [];
      D.workOrders = r.linked_work_orders || [];
      D.members = r.members || [];
      D.loading = false;
      loadCollapsed(D.id);
      renderDetail();
    }, function (e) {
      D.loading = false;
      /* 403 不是"加载失败"（§4.8 明令：403 要出 403 页，不是空白页）。
         两者的补救动作不同：403 去找项目 owner 把自己加进去，5xx 点重试。 */
      if (e && e.status === 403) { D.forbidden = true; D.err = ""; }
      else D.err = errText(e);
      renderDetail();
    });
  }

  /* 树：后端可能给嵌套（children）也可能给平表（parent）。两种都收。
     为什么不"就按契约写嵌套"：`?flat=1` 是同一个接口的另一个形状（§8），
     详情页与甘特迟早会拿到同一种行；在入口处归一一次，比每个渲染函数里判一次便宜。 */
  function buildTree(items) {
    var list = (items || []).map(function (x) { return Object.assign({}, x); });
    var nested = list.some(function (x) { return Array.isArray(x.children) && x.children.length; });
    var roots;
    if (nested) {
      roots = list;
    } else {
      var byId = {}, out = [];
      list.forEach(function (x) { x.children = []; byId[String(x.id)] = x; });
      list.forEach(function (x) {
        var pid = x.parent_id != null ? String(x.parent_id)
                : (x.parent != null ? String(x.parent) : "");
        if (pid && byId[pid]) byId[pid].children.push(x);
        else out.push(x);
      });
      roots = out;
    }
    var sortRec = function (arr, depth) {
      arr.sort(function (a, b) {
        var sa = num(a.sort) || 0, sb = num(b.sort) || 0;
        if (sa !== sb) return sa - sb;
        return (num(a.id) || 0) - (num(b.id) || 0);
      });
      arr.forEach(function (x) {
        x.__depth = depth;
        x.children = Array.isArray(x.children) ? x.children : [];
        sortRec(x.children, depth + 1);
      });
    };
    sortRec(roots, 0);
    return roots;
  }

  function walk(items, fn, depth) {
    (items || []).forEach(function (x) {
      fn(x, depth || 0);
      walk(x.children, fn, (depth || 0) + 1);
    });
  }

  function collectMilestones(items) {
    var out = [];
    walk(items, function (x) { if (x.kind === "milestone") out.push(x); });
    return out;
  }

  /* 折叠状态按项目存 localStorage（§4.6 明令）：
     项目经理每天打开同一个项目，不希望每次重新展开。
     默认只展开"阶段"这一层（任务可见），子任务与阶段下的第三条以后收起。 */
  function collapsedKey(id) { return "mesPmTree:" + id; }
  function loadCollapsed(id) {
    var D = state.detail;
    D.collapsed = {};
    try {
      var raw = localStorage.getItem(collapsedKey(id));
      if (raw) D.collapsed = JSON.parse(raw) || {};
    } catch (e) { D.collapsed = {}; }     /* 隐私模式：用默认展开态 */
  }
  function saveCollapsed() {
    try { localStorage.setItem(collapsedKey(state.detail.id), JSON.stringify(state.detail.collapsed)); }
    catch (e) { /* 存不了不影响使用 */ }
  }

  function renderDetail() {
    var box = $("#pmDetailBox", state.host);
    if (!box) return;
    var D = state.detail;
    var h = [];

    h.push('<div class="pm-detail-hd">' +
      '<button type="button" class="btn sm ghost" data-pm-act="back" data-testid="pm-back">← 返回列表</button>' +
      '<span class="pm-crumb">项目' + (D.p ? " / " + esc(D.p.code || "") : "") + "</span></div>");

    if (D.forbidden) {
      h.push('<div class="pm-403" data-testid="pm-403"><b>403 · 你不是该项目成员</b>' +
        "<p>项目可见性由「项目成员」决定，不按车间划分。请联系项目负责人（owner）把你加入成员后刷新。</p>" +
        '<button type="button" class="btn sm" data-pm-act="back">返回列表</button></div>');
    } else if (D.err) {
      h.push('<div class="banner err"><span class="material-symbols-outlined">error</span><span>' +
        esc(D.err) + '</span><button type="button" class="btn" data-pm-act="retry-detail">重试</button></div>');
    } else if (D.loading && !D.p) {
      h.push('<div class="loading"><span class="material-symbols-outlined spin">progress_activity</span>加载中…</div>');
    } else if (D.p) {
      h.push(renderDetailHead(D));
      h.push(renderTree(D));
      h.push(renderDetailSide(D));
    }
    box.innerHTML = h.join("");
    box.hidden = false;
    renderSaveStatus();
  }

  function renderDetailHead(D) {
    var p = D.p;
    var delay = num(p.delay_days);
    /* 同上：0 = 未超期（后端的 delay_days 已 max(0, …)，没有"剩余天数"这个口径） */
    var delayHtml = delay === null ? '<span class="pm-muted">—</span>'
      : (delay > 0 ? '<b class="pm-late num">超期 ' + delay + " 天</b>"
                   : '<b class="pm-ok num">未超期</b>');
    var cust = p.customer_name || "内部项目";
    return '<div class="pm-head panel" data-testid="pm-detail-head">' +
      '<div class="pm-head-main">' +
        '<div class="pm-head-t"><b class="num">' + esc(p.code || "—") + "</b>" +
        "<h3>" + esc(p.name || "（未命名项目）") + "</h3>" +
        '<span class="pm-badge ' + projectStatusCls(p.status) + '">' +
        esc(PROJECT_STATUS[p.status] || p.status || "—") + "</span>" +
        (num(p.inconsistent) ? '<span class="pm-warn" title="状态与进度不一致（不自动修正）">⚠</span>' : "") +
        "</div>" +
        '<div class="pm-head-kv">' +
          "<span>客户 <b>" + esc(cust) + "</b></span>" +
          "<span>计划 <b class=\"num\">" + esc(p.plan_start || "—") + " → " + esc(p.plan_finish || "—") + "</b></span>" +
          "<span>负责人 <b>" + (p.owner_name ? esc(p.owner_name) : '<i class="pm-muted">未指派</i>') + "</b></span>" +
          "<span>延误 " + delayHtml + "</span>" +
          "<span>进度 " + progressCell(p.progress) + "</span>" +
          /* 成员的显形（规格 §4.2：可见性由 ProjectMember 决定）——
             403 时用户第一句会问"谁在这个项目里"，这里直接答。 */
          "<span>成员 <b>" + ((D.members && D.members.length)
            ? D.members.map(function (m) { return esc(m.user_name || m.username || m.user); }).join("、")
            : '<i class="pm-muted">—</i>') + "</b></span>" +
        "</div>" +
      "</div>" +
      /* 绑定订单：项目常跨多张订单（§3.1），所以这里是 N 个 chip 而不是一个字段 */
      '<div class="pm-head-orders">' +
        '<span class="pm-muted">绑定订单</span>' +
        ((D.orders && D.orders.length)
          ? D.orders.map(function (o) {
              return '<span class="pm-chip num" title="' + esc(o.status_display || o.status || "") + '">' +
                     esc(o.order_no || o.code || o.id) +
                     (o.delivery_date ? " · 交期 " + esc(o.delivery_date) : "") + "</span>";
            }).join("")
          : '<span class="pm-muted">未绑定销售订单</span>') +
      "</div></div>";
  }

  function hasChildren(n) { return Array.isArray(n.children) && n.children.length > 0; }

  function renderTree(D) {
    /* 树里**只放阶段/任务**；里程碑单独在第三段列（§4.6）。
       否则同一个里程碑会出现两次，人第一眼会以为建重了。 */
    var h = ['<div class="panel pm-tree-panel" data-testid="pm-tree">'];
    h.push('<div class="panel-hd"><h3>阶段与任务</h3><div class="tools">' +
      '<button type="button" class="btn sm" data-pm-act="new-item" data-testid="pm-new-item">+ 添加阶段 / 任务</button>' +
      "</div></div>");
    if (state.itemForm.open) h.push(renderItemForm());

    var visibleCount = 0;
    walk(D.items, function (n) { if (n.kind !== "milestone") visibleCount++; });
    if (!visibleCount) {
      /* 空态文案照 §4.8："本项目还没有阶段" + 添加入口（不写"暂无数据"） */
      h.push('<div class="empty-cell" data-testid="pm-tree-empty">本项目还没有阶段</div>');
    } else {
      h.push('<div class="pm-tree">');
      var rows = [];
      var pushNode = function (n, depth) {
        if (n.kind === "milestone") return;             /* 见上：里程碑不进树 */
        rows.push(renderNode(n, depth));
        if (!D.collapsed[String(n.id)]) {
          (n.children || []).forEach(function (c) { pushNode(c, depth + 1); });
        }
        if (D.editing === Number(n.id) && D.draft) rows.push(renderEditor(n));
        /* 协作区**就地展开在那条工作项下面**（与编辑面板同一套位置逻辑）：
           人始终看得见"这条工作的上下文在哪一行"，不用再回一个侧栏去找。 */
        if (Number(D.collab.itemId) === Number(n.id)) rows.push(renderCollab(n));
      };
      (D.items || []).forEach(function (n) { pushNode(n, 0); });
      h.push(rows.join(""));
      h.push("</div>");
    }
    h.push("</div>");
    return h.join("");
  }

  function renderNode(n, depth) {
    var D = state.detail;
    var kids = (n.children || []).filter(function (c) { return c.kind !== "milestone"; });
    var closed = !!D.collapsed[String(n.id)];
    var isStage = n.kind === "stage";
    /* 阶段行的汇总进度：优先用后端给的 progress（唯一来源，§2.4）；
       缺失时才按子项条数平均**兜底**，并在 title 里说明这是前端兜底值 —— 
       不说明的话，两个来源会各算一套而没人知道哪个是真的。 */
    var pct = num(n.progress), derived = false;
    if (pct === null && kids.length) {
      var done = kids.filter(function (c) { return c.status === "done"; }).length;
      pct = Math.round(done / kids.length * 100);
      derived = true;
    }
    /* 工单列：后端给三件东西 —— work_order（不可见时是 null）、work_order_no
       （**不可见时也是 null**，见 services 的 _linked_work_orders 注释：宁可整行藏
       也不留空号）、work_order_visible（布尔）。
       需求明令"工单不可见时显示 —，不许编造"，所以这里的判据是
       **work_order_visible && work_order_no**，两个都成立才显示单号。
       为什么不用 `n.work_order` 判：它在不可见时也是 null，但可见时是主键数字，
       直接在界面上会显示成 "17" 这种毫无意义的数字。 */
    var woNo = (n.work_order_visible && n.work_order_no) ? String(n.work_order_no) : "";
    var woCell = woNo
      ? '<span class="pm-wo num" title="' + esc(n.work_order_product || "") + '">' + esc(woNo) + "</span>"
      : '<span class="pm-muted" title="无关联工单，或该工单不在你的可见范围">—</span>';
    var late = num(n.overdue_days);
    /* 数据不一致要看得出（§4.4）：done 但 progress<100。**不许自动修正**。
       判据优先用后端给的 inconsistent（它同时懂"progress=100 但没结单"那一半），
       没有该字段时才退回本地这条简单判据。 */
    var bad = (n.inconsistent === true) || (n.status === "done" && pct !== null && pct < 100);
    var h = [];
    h.push('<div class="pm-node' + (isStage ? " is-stage" : "") + '" data-node="' + esc(n.id) + '"' +
      ' style="--pm-ind:' + (depth * 16) + 'px" data-testid="pm-node-' + esc(n.id) + '">');
    h.push('<span class="pm-caret' + (kids.length ? "" : " is-empty") + '"' +
      (kids.length ? ' data-pm-act="toggle-node" data-id="' + esc(n.id) + '" role="button" tabindex="0"' : "") +
      ' aria-expanded="' + (kids.length ? (closed ? "false" : "true") : "false") + '">' +
      (kids.length ? (closed ? "▸" : "▾") : "·") + "</span>");
    h.push('<span class="pm-kind is-' + esc(n.kind || "task") + '">' + esc(ITEM_KIND[n.kind] || "任务") + "</span>");
    /* 子项条数跟在标题后面（而不是塞进操作列）：
       操作列要放「编辑」「协作」两个按钮，而触摸规范要求它们是 44×44 ——
       1366 下这两颗就吃掉 94px，"3 条"再挤进去会把按钮压出可视区
       （实测：操作列 104px 时按钮被裁 18px）。计数属于"这一行是什么"，
       跟标题放一起语义也更顺。 */
    h.push('<span class="pm-title">' + esc(n.title || "（未命名）") +
      (kids.length ? '<i class="pm-kids num" title="直接子项条数"> ' + kids.length + " 条</i>" : "") +
      "</span>");
    h.push('<span class="pm-badge ' + statusCls(n.status) + '">' + esc(ITEM_STATUS[n.status] || n.status || "—") + "</span>");
    /* 优先级（spec §4.6 的勘误替代位：项目没有 priority 字段，
       所以"优先级列"落在**任务行**上）。颜色点 + 文字 + title 三者齐全
       —— 只靠颜色区分对色觉障碍用户等于没有这个信息。 */
    h.push('<span class="pm-cell-prio">' + pmPrioHtml(n.priority) + "</span>");
    h.push('<span class="pm-assignee">' + (n.assignee_name ? esc(n.assignee_name) : '<i class="pm-muted">未指派</i>') + "</span>");
    h.push('<span class="pm-dates num">' + esc(n.plan_start || "—") + " → " + esc(n.plan_finish || n.plan_end || "—") + "</span>");
    h.push('<span class="pm-cell-prog" title="' + (derived ? "前端兜底：按子项条数平均（后端未给 progress）" : "进度") + '">' +
      (pct === null ? '<span class="pm-muted">—</span>' : progressCell(pct)) + "</span>");
    h.push('<span class="pm-cell-wo">' + woCell + "</span>");
    h.push('<span class="pm-cell-flag">' +
      (late > 0 ? '<i class="pm-late num" title="计划完成已过 ' + late + ' 天">超' + late + "</i>" : "") +
      (bad ? '<i class="pm-warn" title="状态已完成但进度 ' + pct + "%，不一致（不自动修正）\">⚠</i>" : "") +
      "</span>");
    var collabOn = Number(D.collab.itemId) === Number(n.id);
    /* 操作列**只放按钮**（子项条数已挪到标题里，见上）：
       列宽 104 = 编辑(~40) + 间距 6 + 协作(~40) + 内边距。触摸规范把两颗按钮
       撑到 44×44 之后，"3 条"就再也塞不进来了 —— 两轮实测的结论。 */
    h.push('<span class="pm-cell-act">' +
      '<button type="button" class="btn xs" data-pm-act="edit-item" data-id="' + esc(n.id) + '">编辑</button>' +
      /* 协作入口：**每条工作项各自一份**评论/分工/依赖。
         为什么不放在侧栏一个"全局协作区"里：那三样都是"这条工作的上下文"，
         脱离具体工作项的评论区等于一堆无法定位的对话。 */
      '<button type="button" class="btn xs' + (collabOn ? "" : " ghost") + ' pm-hit" ' +
      'data-pm-act="open-collab" data-id="' + esc(n.id) + '" data-testid="pm-collab-btn-' + esc(n.id) + '" ' +
      'aria-expanded="' + (collabOn ? "true" : "false") + '">协作</button></span>');
    h.push("</div>");
    return h.join("");
  }

  /* 任务编辑（就地展开，不做弹窗）：
     弹窗要处理焦点陷阱/Esc/遮罩，而这里改的是一行任务 —— 就地编辑让人
     始终能看见"这一行在树的哪个位置"，也是 §4.6 "移动任务用更多→移动到，不做拖拽" 的同一个理由。 */
  function renderEditor(n) {
    var D = state.detail, d = D.draft || {};
    var locked = !!(n.work_order_visible && n.work_order_no) || n.progress_editable === false;
    var trans = TRANSITIONS[n.status] || [];
    /* 工单号的判据与 renderNode 一致（见那里的注释）：
       两个字段都成立才显示，否则显示"未关联"。 */
    var woNo = (n.work_order_visible && n.work_order_no) ? String(n.work_order_no) : "";
    var h = ['<div class="pm-edit" data-testid="pm-edit">'];
    h.push('<div class="pm-edit-row"><span class="pm-edit-lb">状态推进</span><span class="pm-acts">');
    h.push('<b class="pm-badge ' + statusCls(n.status) + '">' + esc(ITEM_STATUS[n.status] || n.status) + "</b>");
    trans.forEach(function (t) {
      h.push('<button type="button" class="btn xs" data-pm-act="transition" data-id="' + esc(n.id) +
        '" data-to="' + esc(t) + '">→ ' + esc(ITEM_STATUS[t]) + "</button>");
    });
    if (!trans.length) h.push('<i class="pm-muted">终态，无可用转移</i>');
    h.push("</span></div>");

    if (d.needBlock) {
      h.push('<div class="pm-edit-row"><span class="pm-edit-lb">阻塞原因</span>' +
        '<input data-pm-field="block-reason" autocomplete="off" placeholder="必填：周会上要能讲清楚卡在哪" value="' + esc(d.block_reason || "") + '">' +
        '<button type="button" class="btn xs" data-pm-act="transition" data-id="' + esc(n.id) + '" data-to="blocked">确认阻塞</button></div>');
    }

    h.push('<div class="pm-edit-row"><span class="pm-edit-lb">计划</span>' +
      '<input type="date" data-pm-field="plan-start" autocomplete="off" value="' + esc(d.start || n.plan_start || "") + '">' +
      '<span class="pm-muted">→</span>' +
      '<input type="date" data-pm-field="plan-end" autocomplete="off" value="' + esc(d.end || n.plan_finish || n.plan_end || "") + '">' +
      (n.kind === "milestone" ? '<i class="pm-warn" title="里程碑不能跨天">里程碑须同一天</i>' : "") +
      "</div>");

    h.push('<div class="pm-edit-row"><span class="pm-edit-lb">进度</span>' +
      (locked
        ? '<b class="num">' + (num(n.progress) === null ? "—" : num(n.progress) + "%") + "</b>" +
          /* progress_hint 是后端给的中文口径说明（"由工单 WO-xxx 派生" /
             "计划量未填" / "阶段由子项平均"）—— **原样显示**，
             不自己拼一句话：两处拼就会有两套说法。 */
          '<i class="pm-muted">' + esc(n.progress_hint || "该进度不可手改") + "</i>"
        : '<input type="number" min="0" max="100" step="5" autocomplete="off" data-pm-field="progress" value="' +
          (num(n.progress) === null ? 0 : num(n.progress)) + '">' +
          '<i class="pm-muted">手工填写（0–100）' + (n.progress_source === "manual" ? "" : "") + "</i>") +
      "</div>");

    h.push('<div class="pm-edit-row"><span class="pm-edit-lb">关联工单</span>' +
      '<span class="pm-wo num">' + (woNo ? esc(woNo + (n.work_order_product ? " · " + n.work_order_product : ""))
        : '<i class="pm-muted">未关联</i>') + "</span>" +
      '<button type="button" class="btn xs" data-pm-act="pick-wo" data-id="' + esc(n.id) + '">选择工单</button>' +
      (woNo ? '<button type="button" class="btn xs ghost" data-pm-act="clear-wo" data-id="' + esc(n.id) + '">取消关联</button>' : "") +
      "</div>");
    if (D.wo.open && D.wo.itemId === Number(n.id)) h.push(renderWoPicker(n));

    /* ---------- 优先级 + 标签（spec §4.4）----------
       为什么放在编辑面板里而不是行内直接改：优先级/标签会改"我的任务"的排序与
       筛选结果，属于**改一条工作的属性**，与改日期同级 —— 就地编辑面板是它的同类位置。 */
    h.push('<div class="pm-edit-row"><span class="pm-edit-lb">优先级</span>' +
      pmPrioritySelectHtml(d.priority != null ? d.priority : n.priority) +
      '<i class="pm-muted">"无" = 还没排，不是"中"</i></div>');
    var C = D.collab;
    h.push('<div class="pm-edit-row"><span class="pm-edit-lb">标签</span>' +
      '<span class="pm-labels">' +
      (C.labelsErr ? '<i class="pm-err">' + esc(C.labelsErr) + "</i>"
        : pmLabelChipsHtml(C.labels, d.labelIds || [])) +
      "</span>" +
      '<button type="button" class="btn xs ghost pm-hit" data-pm-act="label-new" ' +
      'data-testid="pm-label-new">+ 新建标签</button></div>');
    if (C.newLabelOpen) {
      h.push('<div class="pm-edit-row"><span class="pm-edit-lb">新标签</span>' +
        '<input data-pm-field="label-name" autocomplete="off" placeholder="标签名（≤32 字）" value="' +
        esc(C.newLabelName || "") + '">' +
        '<select data-pm-field="label-color" autocomplete="off">' +
        ["blue", "green", "yellow", "orange", "red", "purple", "gray"].map(function (c) {
          return '<option value="' + c + '"' + ((C.newLabelColor || "blue") === c ? " selected" : "") + ">" +
                 esc({ blue: "蓝", green: "绿", yellow: "黄", orange: "橙", red: "红", purple: "紫", gray: "灰" }[c]) +
                 "</option>";
        }).join("") + "</select>" +
        '<button type="button" class="btn xs" data-pm-act="label-create"' +
        (C.labelSaving ? " disabled" : "") + ">" + (C.labelSaving ? "创建中…" : "创建") + "</button>" +
        '<button type="button" class="btn xs ghost" data-pm-act="label-cancel">取消</button>' +
        (C.labelErr ? '<i class="pm-err">' + esc(C.labelErr) + "</i>" : "") +
        "</div>");
    }

    if (D.saveErr) h.push('<div class="pm-err">' + esc(D.saveErr) + "</div>");
    h.push('<div class="pm-edit-ft">' +
      '<button type="button" class="btn sm" data-pm-act="save-item" data-id="' + esc(n.id) + '"' +
      (D.saving ? " disabled" : "") + ">" + (D.saving ? "保存中…" : "保存") + "</button>" +
      '<button type="button" class="btn sm ghost" data-pm-act="cancel-edit">取消</button>' +
      "</div></div>");
    return h.join("");
  }

  /* =====================================================================
     二·2b 协作区（评论 / 分工 / 依赖）—— spec §4.1–§4.3
     ---------------------------------------------------------------------
     三块共用一条纪律：**只在 itemId 对得上时渲染**。
     切工作项时整块重置（见 openCollab），不留上一条的残影 ——
     "评论还挂着上一条任务"这种错，用户会当成数据串了，而实际只是没清状态。
     ===================================================================== */
  function renderCollab(n) {
    var D = state.detail, C = D.collab, ro = state.readonly;
    var h = ['<div class="pm-collab" data-testid="pm-collab" data-item="' + esc(n.id) + '">'];

    h.push('<div class="pm-collab-bar"><b>协作 · ' + esc(n.title || "（未命名）") + "</b>" +
      '<span class="pm-spacer"></span>' +
      '<button type="button" class="btn xs ghost pm-hit" data-pm-act="close-collab">收起</button></div>');

    if (C.err) {
      h.push('<div class="banner err"><span class="material-symbols-outlined">error</span><span>' +
        esc(C.err) + '</span><button type="button" class="btn sm" data-pm-act="retry-collab">重试</button></div>');
    }

    /* ---------- ① 评论（§4.1）---------- */
    h.push('<div class="pm-collab-sec" data-testid="pm-comments">');
    h.push('<div class="pm-collab-hd"><b>评论 (' + (C.comments || []).length + ")</b>" +
      '<span class="pm-muted">按时间升序，讨论是线性的</span></div>');
    if (C.commentsErr) h.push('<div class="pm-err">' + esc(C.commentsErr) + "</div>");
    h.push('<div class="pm-cmt-list" data-testid="pm-cmt-list">' +
      pmCommentsHtml(C.comments, { editId: C.editingId, editDraft: C.editDraft }) + "</div>");
    if (!ro) {
      h.push(pmCommentComposerHtml(C.draft, { sending: C.sending, readonly: ro }));
    } else {
      h.push('<p class="pm-note">只读角色不能发评论。</p>');
    }
    h.push("</div>");

    /* ---------- ② 分工（§4.2）---------- */
    h.push(pmRaciHtml(C.raci, {
      members: D.members || [], folded: C.raciFolded, readonly: ro
    }));
    if (C.raciErr && !C.picker.open) h.push('<div class="pm-err">' + esc(C.raciErr) + "</div>");
    if (C.picker.open && !ro) {
      h.push(pmRaciPickerHtml(C.picker.sel, {
        tab: C.picker.tab, members: D.members || [],
        err: C.raciErr, saving: C.raciSaving
      }));
    }

    /* ---------- ③ 依赖（§4.3）---------- */
    var candidates = [];
    walk(D.items, function (x) {
      /* 候选 = 同项目的其它工作项（**排除自己**：D1 明确不许自依赖，
         把它留在下拉里等于故意让人点出一个 400）。 */
      if (x && String(x.id) !== String(n.id)) {
        candidates.push({ id: x.id, title: (ITEM_KIND[x.kind] || "") + " · " + (x.title || "") });
      }
    });
    h.push(pmDepsHtml(C.deps, {
      items: candidates, form: C.depForm, readonly: ro
    }));
    if (C.depsErr) h.push('<div class="pm-err">' + esc(C.depsErr) + "</div>");

    h.push("</div>");
    return h.join("");
  }

  /* 展开某条工作项的协作区：**整块重置 + 三个接口并行**。
     为什么三路并行而不是串行：它们互不依赖，串行会让"打开协作"多等两个往返；
     而任一路失败只影响自己那一块（三块各自有 err 槽），不让一个 500 把三块全打死。 */
  function openCollab(id) {
    var D = state.detail;
    var C = D.collab;
    var iid = Number(id);
    if (!iid) return Promise.resolve();
    /* 再点一次同一个按钮 = 收起（同一个入口开/关，不用记两个按钮在哪） */
    if (Number(C.itemId) === iid) { C.itemId = 0; renderDetail(); return Promise.resolve(); }

    C.itemId = iid;
    C.err = ""; C.loading = true;
    C.comments = []; C.commentsErr = "";
    C.draft = ""; C.editingId = 0; C.editDraft = ""; C.sending = false;
    C.raci = { r: [], a: [], c: [], i: [] }; C.raciErr = "";
    C.picker = { open: false, tab: "r", sel: { r: {}, a: {}, c: {}, i: {} } };
    C.raciSaving = false; C.raciFolded = {};
    C.deps = []; C.depsErr = "";
    C.depForm = { open: false, to: "", type: "fs", err: "", saving: false };
    renderDetail();

    return Promise.all([
      loadComments(iid), loadRaci(iid), loadDeps(iid)
    ]).then(function () {
      C.loading = false;
      renderDetail();
    });
  }

  function loadComments(iid) {
    var C = state.detail.collab;
    return request("GET", "/items/" + enc(iid) + "/comments/").then(function (r) {
      /* 后端已按 created_at 升序给了（spec §2.1），前端再过一遍 pmSortComments ——
         不是为了"防后端错"，而是本地新插入一条评论后必须保持同一排序规则，
         两处用同一个排序函数才不会出现"刚发的那条跳到最上面"。 */
      if (Number(C.itemId) !== Number(iid)) return;      /* 切走了：丢掉过期响应 */
      C.comments = pmSortComments(rowsOf(r) || []);
      C.commentsErr = "";
    }, function (e) {
      if (Number(C.itemId) !== Number(iid)) return;
      C.comments = []; C.commentsErr = errText(e);
    });
  }

  function loadRaci(iid) {
    var C = state.detail.collab;
    return request("GET", "/items/" + enc(iid) + "/raci/").then(function (r) {
      if (Number(C.itemId) !== Number(iid)) return;
      var g = r || {};
      C.raci = {
        r: Array.isArray(g.r) ? g.r : [],
        a: Array.isArray(g.a) ? g.a : [],
        c: Array.isArray(g.c) ? g.c : [],
        i: Array.isArray(g.i) ? g.i : []
      };
      C.raciErr = "";
    }, function (e) {
      if (Number(C.itemId) !== Number(iid)) return;
      C.raci = { r: [], a: [], c: [], i: [] };
      C.raciErr = errText(e);
    });
  }

  function loadDeps(iid) {
    var C = state.detail.collab;
    return request("GET", "/items/" + enc(iid) + "/dependencies/").then(function (r) {
      if (Number(C.itemId) !== Number(iid)) return;
      C.deps = rowsOf(r) || [];
      C.depsErr = "";
    }, function (e) {
      if (Number(C.itemId) !== Number(iid)) return;
      C.deps = []; C.depsErr = errText(e);
    });
  }

  /* ---------- 评论动作 ---------- */
  function sendComment() {
    var C = state.detail.collab;
    if (!C.itemId || C.sending) return;
    var body = String(C.draft || "").trim();
    /* 前端这一道拦在**发请求之前**：空评论必然被后端 C1 拒，
       发出去只是白等一个往返，还会让用户以为"点了但没成"。 */
    if (!pmCanSend(body)) return;
    C.sending = true;
    renderDetail();
    request("POST", "/items/" + enc(C.itemId) + "/comments/", { body: body }).then(function (r) {
      C.sending = false;
      C.draft = "";
      /* **就地并入，不重拉列表**（spec §4.1）：刚发的评论"闪一下再出现"
         会让人怀疑到底发没发成功；而且本地并入是 0 往返的。 */
      if (r) C.comments = pmUpsertComment(C.comments, r);
      renderDetail();
      toast("评论已发布", "ok");
    }, function (e) {
      C.sending = false;
      C.commentsErr = errText(e);
      renderDetail();
    });
  }

  function startEditComment(id) {
    var C = state.detail.collab;
    var found = null;
    (C.comments || []).forEach(function (c) { if (String(c.id) === String(id)) found = c; });
    if (!found) return;
    C.editingId = Number(id);
    C.editDraft = found.body || "";
    renderDetail();
  }

  function saveComment(id) {
    var C = state.detail.collab;
    var body = String(C.editDraft || "").trim();
    if (!pmCanSend(body)) {
      /* 与发送同一条判据：空正文不提交（后端也会 400，但这里能立刻给反馈） */
      C.commentsErr = "评论内容不能为空";
      renderDetail();
      return;
    }
    setStatus({ status: "saving", dirty: true, error: "" });
    request("PATCH", "/comments/" + enc(id) + "/", { body: body }).then(function (r) {
      C.editingId = 0; C.editDraft = ""; C.commentsErr = "";
      setStatus({ status: "saved", dirty: false, savedAt: new Date() });
      if (r) C.comments = pmUpsertComment(C.comments, r);
      renderDetail();
    }, function (e) {
      setStatus({ status: "error", dirty: true, error: errText(e) });
      C.commentsErr = errText(e);
      renderDetail();
    });
  }

  function deleteComment(id) {
    var C = state.detail.collab;
    /* 文案逐字照 spec §4.1 —— 二次确认是为了防误点，不是为了免责，所以要说清"找不回来"。 */
    if (typeof confirm === "function" && !confirm("删了就找不回来了，确定？")) return;
    request("DELETE", "/comments/" + enc(id) + "/").then(function () {
      C.comments = (C.comments || []).filter(function (c) { return String(c.id) !== String(id); });
      C.commentsErr = "";
      renderDetail();
      toast("评论已删除", "ok");
    }, function (e) {
      C.commentsErr = errText(e);
      renderDetail();
    });
  }

  /* ---------- 分工动作 ---------- */
  /* 打开选择器：把当前四组分工**抄成全量草稿**（{role:{uid:1}}）。
     PUT 是整体覆盖，所以草稿必须同时持有四组；只带当前 tab 会把另外三组清空。 */
  function openRaciPicker(role) {
    var C = state.detail.collab;
    var sel = { r: {}, a: {}, c: {}, i: {} };
    RACI_ROLES.forEach(function (ro) {
      (C.raci[ro.key] || []).forEach(function (x) {
        var uid = x && x.user != null ? x.user : (x && x.user_id != null ? x.user_id : x);
        if (uid != null) sel[ro.key][String(uid)] = 1;
      });
    });
    C.picker = { open: true, tab: role || "r", sel: sel };
    C.raciErr = "";
    renderDetail();
  }

  function toggleRaciUser(role, uid, on) {
    var C = state.detail.collab;
    if (!C.picker.open) return;
    var box = C.picker.sel[role] || (C.picker.sel[role] = {});
    /* R3（spec §2.3）：同一人同一条工作项只能一个角色。
       前端在勾选的这一刻就把他从别组摘掉 ——
       否则用户能配出一个后端必然 400 的组合，而报错在保存时才出现。 */
    RACI_ROLES.forEach(function (ro) {
      if (ro.key !== role) delete C.picker.sel[ro.key][String(uid)];
    });
    if (on) box[String(uid)] = 1; else delete box[String(uid)];
  }

  function saveRaci() {
    var C = state.detail.collab;
    if (!C.itemId || C.raciSaving) return;
    /* 先转成上送形状（数组），守卫与请求体**看同一份数据** ——
       两处各转一次就会出现"守卫通过了但发出去的是另一套"的分叉。 */
    var asArrays = pmRaciSelToArrays(C.picker.sel);
    /* ⚠ **A 组为空必须在这里拦住**（spec §4.2 明令：前端拦一道、后端同判据再拦一道）。
       文案逐字用 RACI_MSG_NO_A / RACI_MSG_MULTI_A —— 与后端 R2 同一句话，
       两处文案不同会让用户不知道该信哪一条。 */
    var guard = pmRaciGuard(asArrays);
    if (!guard.ok) {
      C.raciErr = guard.msg;
      renderDetail();
      return;
    }
    var entries = [];
    RACI_ROLES.forEach(function (ro) {
      (asArrays[ro.key] || []).forEach(function (uid) {
        entries.push({ user: uid, role: ro.key });
      });
    });
    C.raciSaving = true; C.raciErr = "";
    setStatus({ status: "saving", dirty: true, error: "" });
    renderDetail();
    request("PUT", "/items/" + enc(C.itemId) + "/raci/", { raci: entries }).then(function (r) {
      C.raciSaving = false;
      var g = r || {};
      C.raci = {
        r: Array.isArray(g.r) ? g.r : [], a: Array.isArray(g.a) ? g.a : [],
        c: Array.isArray(g.c) ? g.c : [], i: Array.isArray(g.i) ? g.i : []
      };
      C.picker.open = false;
      setStatus({ status: "saved", dirty: false, savedAt: new Date() });
      renderDetail();
      toast("分工已保存", "ok");
    }, function (e) {
      C.raciSaving = false;
      setStatus({ status: "error", dirty: true, error: errText(e) });
      /* 后端的中文原因原样显示（R2 的两句、R3 的"只能一个角色"都在这里出现） */
      C.raciErr = errText(e);
      renderDetail();
    });
  }

  /* ---------- 依赖动作 ---------- */
  function addDependency() {
    var C = state.detail.collab;
    var f = C.depForm || {};
    if (!C.itemId || f.saving) return Promise.resolve();
    if (!f.to) { C.depForm.err = "先选一个前置工作项"; renderDetail(); return Promise.resolve(); }
    C.depForm.saving = true; C.depForm.err = "";
    renderDetail();
    /* **返回 promise**：验收脚本/自测要能 await 到"落库之后"的状态。
       不返回的话测试只能靠 sleep 猜，而"猜晚了"会读到一个看起来正确的旧值
       （本轮探针就踩到了：depForm 还停在 saving=true，却被当成写成功了）。 */
    return request("POST", "/items/" + enc(C.itemId) + "/dependencies/",
            { to_item: Number(f.to), dep_type: f.type || "fs" }).then(function (r) {
      C.depForm = { open: false, to: "", type: "fs", err: "", saving: false };
      if (r) C.deps = (C.deps || []).concat([r]);
      renderDetail();
      toast("依赖已添加", "ok");
    }, function (e) {
      C.depForm.saving = false;
      /* D1–D4 的中文原因原样显示（不能依赖自己 / 会形成循环 / 已经存在 …） */
      C.depForm.err = errText(e);
      renderDetail();
    });
  }

  function deleteDependency(id) {
    var C = state.detail.collab;
    if (typeof confirm === "function" && !confirm("删掉这条依赖？删了就找不回来了。")) return Promise.resolve();
    /* 返回 promise：理由同 addDependency（验收要 await 到落库后的状态） */
    return request("DELETE", "/dependencies/" + enc(id) + "/").then(function () {
      C.deps = (C.deps || []).filter(function (x) { return String(x.id) !== String(id); });
      C.depsErr = "";
      renderDetail();
      toast("依赖已删除", "ok");
    }, function (e) {
      C.depsErr = errText(e);
      renderDetail();
    });
  }

  /* ---------- 标签动作 ---------- */
  function toggleLabel(id) {
    var D = state.detail;
    if (!D.draft) return;
    var ids = (D.draft.labelIds || []).slice();
    var n = Number(id);
    var at = ids.indexOf(n);
    if (at >= 0) ids.splice(at, 1); else ids.push(n);
    D.draft.labelIds = ids;
    renderDetail();
  }

  function createLabel() {
    var C = state.detail.collab;
    var name = String(C.newLabelName || "").trim();
    if (!name) { C.labelErr = "标签名必填"; renderDetail(); return; }
    C.labelSaving = true; C.labelErr = "";
    renderDetail();
    request("POST", "/labels/", { name: name, color: C.newLabelColor || "blue" }).then(function (r) {
      C.labelSaving = false;
      C.newLabelOpen = false; C.newLabelName = "";
      if (r && r.id != null) {
        C.labels = (C.labels || []).concat([r]);
        /* 新建完顺手勾上：建标签的动机**几乎总是"我要用它"**，
           建完还要再点一次才生效，等于让人多点一次没必要的一步。 */
        if (state.detail.draft) {
          var ids = (state.detail.draft.labelIds || []).slice();
          if (ids.indexOf(Number(r.id)) < 0) ids.push(Number(r.id));
          state.detail.draft.labelIds = ids;
        }
      }
      renderDetail();
      toast("标签已创建", "ok");
    }, function (e) {
      C.labelSaving = false;
      C.labelErr = errText(e);
      renderDetail();
    });
  }


  /* 工单的显示名。**字段名以后端为准**，这里只做"多键兜底 + 缺失不编造"：
     契约只写了"工单号 + 产品 + 计划量"，没定字段名；写死一个键的结果是
     上线后整列空白，而空白会被读成"没有工单"。取不到就显示 —。 */
  function woLabel(o) {
    if (!o) return "";
    if (typeof o === "string") return o;
    var no = o.wo_no || o.code || o.no || o.id || "";
    var prod = o.product_name || o.product || o.material_name || o.material_code || "";
    var qty = o.plan_qty != null ? o.plan_qty : o.qty;
    var parts = [no];
    if (prod) parts.push(prod);
    if (qty != null) parts.push("计划 " + qty);
    return parts.filter(Boolean).join(" · ");
  }

  function renderWoPicker(n) {
    var w = state.detail.wo;
    var h = ['<div class="pm-wo-pick" data-testid="pm-wo-pick">'];
    h.push('<div class="pm-wo-hd">' +
      '<input type="search" data-pm-field="wo-kw" autocomplete="off" placeholder="输入工单号 / 产品搜索" value="' + esc(w.kw) + '">' +
      '<span class="pm-muted">只列出你有权看到的工单</span></div>');
    if (w.loading) h.push('<div class="pm-muted">搜索中…</div>');
    if (w.err) h.push('<div class="pm-err">' + esc(w.err) + "</div>");
    if (!w.loading && !w.rows.length) {
      h.push('<div class="pm-muted">没有匹配的工单' + (w.kw ? "" : "（先输入关键字）") + "</div>");
    }
    h.push('<div class="pm-wo-list">');
    (w.rows || []).forEach(function (o) {
      h.push('<button type="button" class="pm-wo-item" data-pm-act="choose-wo" data-id="' + esc(n.id) +
        '" data-wo="' + esc(o.id) + '"><b class="num">' + esc(woLabel(o)) + "</b>" +
        (o.status_display ? '<span class="pm-badge mute">' + esc(o.status_display) + "</span>" : "") +
        "</button>");
    });
    h.push("</div>");
    h.push('<div class="pm-wo-ft"><button type="button" class="btn xs ghost" data-pm-act="close-wo">收起</button></div>');
    h.push("</div>");
    return h.join("");
  }

  function renderItemForm() {
    var f = state.itemForm;
    return '<div class="pm-form" data-testid="pm-item-form">' +
      '<div class="pm-form-hd"><b>添加工作项</b><span class="pm-muted">层级上限：项目 → 阶段 → 任务 → 子任务</span></div>' +
      '<div class="pm-form-grid">' +
      fld("类型", '<select data-pm-field="i-kind">' +
        '<option value="stage"' + (f.kind === "stage" ? " selected" : "") + ">阶段</option>" +
        '<option value="task"' + (f.kind === "task" ? " selected" : "") + ">任务</option>" +
        '<option value="milestone"' + (f.kind === "milestone" ? " selected" : "") + ">里程碑</option></select>") +
      fld("上级（可空）", '<select data-pm-field="i-parent"><option value="">（一级条目）</option>' +
        stageOptions(state.detail.items, f.parent) + "</select>") +
      fld("标题", '<input data-pm-field="i-title" autocomplete="off" value="' + esc(f.title) + '">') +
      fld("计划开始", '<input type="date" data-pm-field="i-start" autocomplete="off" value="' + esc(f.start) + '">') +
      fld("计划完成", '<input type="date" data-pm-field="i-end" autocomplete="off" value="' + esc(f.end) + '">') +
      "</div>" + (f.err ? '<div class="pm-err">' + esc(f.err) + "</div>" : "") +
      '<div class="pm-form-ft"><button type="button" class="btn sm" data-pm-act="create-item"' +
      (f.saving ? " disabled" : "") + ">" + (f.saving ? "保存中…" : "保存") + "</button>" +
      '<button type="button" class="btn sm ghost" data-pm-act="cancel-item">取消</button></div></div>';
  }

  function stageOptions(items, cur) {
    var out = [];
    walk(items, function (n, depth) {
      if (n.kind !== "stage") return;
      out.push('<option value="' + esc(n.id) + '"' + (String(cur) === String(n.id) ? " selected" : "") + ">" +
        new Array(depth + 1).join("　") + esc(n.title || "") + "</option>");
    });
    return out.join("");
  }

  function renderDetailSide(D) {
    var h = ['<div class="pm-side">'];
    /* ③-1 里程碑 */
    h.push('<div class="panel pm-mile-panel" data-testid="pm-milestones">');
    h.push('<div class="panel-hd"><h3>里程碑</h3><div class="tools">' +
      '<button type="button" class="btn sm" data-pm-act="sync-milestones" data-testid="pm-sync-miles"' +
      (D.syncing ? " disabled" : "") + ">" + (D.syncing ? "生成中…" : "从绑定订单交期生成") + "</button></div></div>");
    if (!(D.milestones || []).length) {
      h.push('<div class="empty-cell">还没有里程碑。绑定销售订单后点「从绑定订单交期生成」。</div>');
    } else {
      h.push('<ul class="pm-miles">');
      D.milestones.forEach(function (m) {
        var st = m.status || "todo";
        h.push('<li><i class="pm-mile-dot ' + statusCls(st) + '"></i>' +
          '<b class="pm-mile-t">' + esc(m.title || "（未命名）") + "</b>" +
          '<span class="pm-mile-d num">' + esc(m.plan_finish || m.plan_end || "—") + "</span>" +
          '<span class="pm-badge ' + statusCls(st) + '">' + esc(ITEM_STATUS[st] || st) + "</span></li>");
      });
      h.push("</ul>");
    }
    h.push("</div>");

    /* ③-2 关联单据：这是"证据"不是"结构"（§4.6），所以放侧栏且只读 */
    h.push('<div class="panel pm-link-panel" data-testid="pm-links">');
    h.push('<div class="panel-hd"><h3>关联单据（只读）</h3></div>');
    h.push('<div class="pm-link"><span class="pm-muted">生产工单</span>' +
      ((D.workOrders || []).length
        ? D.workOrders.map(function (w) {
            return '<span class="pm-chip num">' + esc(w.wo_no || w.code || "—") +
              (w.status_display ? " · " + esc(w.status_display) : "") + "</span>";
          }).join("")
        : '<span class="pm-muted">—</span>') + "</div>");
    h.push('<div class="pm-link"><span class="pm-muted">销售订单</span>' +
      ((D.orders || []).length
        ? D.orders.map(function (o) {
            return '<span class="pm-chip num">' + esc(o.order_no || o.code || "—") +
              (o.delivery_date ? " · 交期 " + esc(o.delivery_date) : "") + "</span>";
          }).join("")
        : '<span class="pm-muted">—</span>') + "</div>");
    h.push('<p class="pm-note">排产结果只在这里只读展示（PM 不回写 MES 的计划时间）。</p>');
    h.push("</div>");
    h.push("</div>");
    return h.join("");
  }

  /* =====================================================================
     二·3 甘特（天刻度 + 拖拽）
     ===================================================================== */
  function defaultRange() {
    var t = dayOfToday();
    /* 默认看"过去两周 + 未来三个月"：
       过去留 14 天是为了看见"刚过去的那批活到底压了多久"，
       未来 90 天是这个厂一个交付周期的量级。 */
    return { from: dayStr(t - 14), to: dayStr(t + 90) };
  }

  function loadGantt(opt) {
    opt = opt || {};
    var G = state.gantt;
    if (!G.from || !G.to) {
      var d = defaultRange();
      G.from = G.from || d.from; G.to = G.to || d.to;
    }
    G.loading = true; G.err = "";
    renderGanttShell();
    var qs = "?from=" + enc(G.from) + "&to=" + enc(G.to) + "&group=" + enc(G.group);
    return request("GET", "/gantt/" + qs).then(function (r) {
      G.data = r || {};
      G.lanes = (r && r.lanes) || [];
      G.bars = (r && r.bars) || [];
      G.loading = false;
      paintGantt();
      /* 版本号（updated_at）的预取：**甘特接口不返回它**，而拖拽改期需要它做
         乐观锁（否则每次都被判冲突，见 ensureExpected 的注释）。
         来源用 §8 里那条"工作项平表"接口 `/projects/<pk>/items/?flat=1` ——
         它返回的就是完整序列化（含 updated_at）。项目 pk 从行 id 里取
         （`p12` / `p12-s34` 两种形态）。
         为什么预取而不是拖的时候再查：拖的那一下要多等一个往返（手感变差），
         而且 `GET /items/<pk>/` 根本不存在（后端只实现了 PATCH，实测 405）。
         为什么可以并行不 await：先出图要紧；拖拽路径会等这个 promise
         （见 ensureExpected），所以"图已出来但版本号还没到"不会造成冲突。 */
      G.expectedReady = fetchExpectedMap(G.lanes).then(function (map) {
        (G.bars || []).forEach(function (b) {
          var v = map[String(b.item_id)];
          if (v && !b.expected_updated_at) b.expected_updated_at = v;
        });
        G.expectedCount = Object.keys(map).length;
        return map;
      });
      /* 进页/换区间后把视口挪到"今天"：90 天的图打开时落在最左边，
         而人关心的是"从现在开始"——不滚过去就得每次手动拖。 */
      if (opt.scrollToday !== false) scrollToToday();
    }, function (e) {
      G.loading = false;
      G.err = errText(e);
      renderGanttShell();
    });
  }

  function currentZoom() {
    var k = state.gantt.zoom;
    for (var i = 0; i < ZOOMS.length; i++) if (ZOOMS[i].key === k) return ZOOMS[i];
    return ZOOMS[0];
  }

  /* 预取"每条任务当前的 updated_at"（乐观锁要的版本号）。
     实现在这里而不是 ensureExpected 里，是因为它**一次覆盖整屏**：
     甘特不返回版本号（见 loadGantt 的注释），但项目级平表接口会带上。
     失败一律降级成空 map（不抛）：拖拽路径会因此拒绝提交并如实说明，
     而不是发一个必然 409 的请求把责任推给"别人改过"。 */
  function fetchExpectedMap(lanes) {
    var pks = [];
    (lanes || []).forEach(function (l) {
      var m = /^p(\d+)$/.exec(String(l.id));
      if (m && pks.indexOf(m[1]) < 0) pks.push(m[1]);
    });
    if (!pks.length) return Promise.resolve({});
    return Promise.all(pks.map(function (pk) {
      return request("GET", "/projects/" + pk + "/items/?flat=1").then(function (r) {
        var rows = rowsOf(r) || [];
        var map = {};
        rows.forEach(function (x) { if (x && x.id != null && x.updated_at) map[String(x.id)] = x.updated_at; });
        return map;
      }, function () { return {}; });
    })).then(function (list) {
      var out = {};
      list.forEach(function (m) {
        Object.keys(m).forEach(function (k) { out[k] = m[k]; });
      });
      return out;
    });
  }

  /* 甘特外壳（工具条 + 图例 + 空态）。与"条"分开渲染：
     拖拽期间会频繁调 paintGantt 的布局部分，但外壳一辈子只重建一次。 */
  function renderGanttShell() {
    var box = $("#pmGanttBox", state.host);
    if (!box) return;
    var G = state.gantt;
    var h = [];
    h.push('<div class="pm-toolbar pmg-tools">');
    h.push('<span class="pmg-seg-lb">密度</span>');
    h.push('<span class="seg pmg-seg">');
    ZOOMS.forEach(function (z) {
      h.push('<button type="button" class="seg-btn' + (G.zoom === z.key ? " is-on" : "") +
        '" data-pm-act="zoom" data-key="' + z.key + '" data-testid="pm-zoom-' + z.key +
        '" title="每天 ' + z.pxPerDay + ' 像素">' + z.label + "</button>");
    });
    h.push("</span>");
    h.push('<span class="pmg-seg-lb">分组</span>');
    h.push('<span class="seg pmg-seg">');
    [["stage", "项目 → 阶段"], ["project", "只看项目"]].forEach(function (g) {
      h.push('<button type="button" class="seg-btn' + (G.group === g[0] ? " is-on" : "") +
        '" data-pm-act="group" data-key="' + g[0] + '" data-testid="pm-group-' + g[0] + '">' + g[1] + "</button>");
    });
    h.push("</span>");
    h.push('<label class="pm-fld"><span>从</span><input type="date" data-pm-field="g-from" autocomplete="off" value="' + esc(G.from) + '"></label>');
    h.push('<label class="pm-fld"><span>到</span><input type="date" data-pm-field="g-to" autocomplete="off" value="' + esc(G.to) + '"></label>');
    h.push('<button type="button" class="btn sm" data-pm-act="today" data-testid="pm-today">回到今天</button>');
    h.push('<span class="pm-spacer"></span>');
    h.push('<span class="pm-count" data-testid="pmg-count">' +
      (G.loading ? "加载中…" : (G.stats.bars + " 条 · " + G.stats.lanes + " 行" +
        /* 两种"没画出来"分开说，因为它们要人做不同的事：
           没日期 → 去补日期；不在窗口 → 改区间（不是数据缺失）。 */
        (G.stats.noDate ? " · " + G.stats.noDate + " 条无日期未上表" : "") +
        (G.stats.outside ? " · " + G.stats.outside + " 条在窗口外" : ""))) + "</span>");
    h.push("</div>");

    /* 图例：颜色语义与状态一一对应（§4.7 色表）。图例只列**本屏出现过的**状态，
       列全量会让一半颜色在图上找不到对应条。
       ⚠ 内容由 fillLegend() 在**画完条之后**再填：外壳渲染时数据还在路上，
       在这里直接拼会得到一个只有"超期/里程碑/今天"三项的空图例（本轮实测抓到的）。 */
    h.push('<div class="pmg-legend" id="pmgLegend" data-testid="pmg-legend"></div>');

    if (G.err) {
      h.push('<div class="banner err" data-testid="pmg-err"><span class="material-symbols-outlined">error</span>' +
        "<span>" + esc(G.err) + '</span><button type="button" class="btn" data-pm-act="retry-gantt">重试</button></div>');
    }
    h.push('<div class="pmg-scroll" id="pmgScroll" data-testid="pm-gantt">');
    h.push('<div class="pmg-canvas" id="pmgCanvas"></div>');
    h.push("</div>");
    /* 拖拽浮标：显示"松手后会变成什么"，拖动中不写数据、不弹 toast。
       放在 body 上（fixed 定位）而不是条内部：条只有 22px 高，
       浮标在条里会被裁掉，且向左拖时会跑到行标签下面去。 */
    h.push('<div class="pmg-tip" id="pmgTip" hidden></div>');
    box.innerHTML = h.join("");
    box.hidden = false;
  }

  /* 真正画图：一次建 DOM（建完就只改样式，不再重建 —— 这是 300 条能稳住的唯一原因） */
  function paintGantt() {
    var G = state.gantt;
    var canvas = $("#pmgCanvas");
    if (!canvas) return;
    var z = currentZoom();
    var scale = buildScale(dayNum(G.from), dayNum(G.to), z.pxPerDay);
    G.scale = scale;

    var lanes = visibleLanes(G.lanes, G.collapsed);
    var hidden = hiddenCountByParent(G.lanes, G.bars, G.collapsed);
    /* 用 map 过滤而不是"每根条都去 lanes 里 some() 一遍"：
       300 条 × 20 行 = 6000 次比较，每帧都做就是白白烧帧预算（拖拽时要重排布局）。 */
    var laneIds = {};
    lanes.forEach(function (l) { laneIds[String(l.id)] = 1; });
    var bars = G.bars.filter(function (b) { return laneIds[String(b.lane_id)]; });
    var lay = layoutGantt(lanes, bars, scale, { rowH: ROW_H, barH: BAR_H });
    G.layout = lay;
    G.stats = { bars: lay.bars.length, lanes: lay.lanes.length,
                noDate: lay.noDate, outside: lay.outside,
                builds: (G.stats.builds || 0) + 1 };

    if (!G.bars.length) {
      /* 空态（§4.8）：**不显示空白坐标轴** —— 空白坐标轴会被读成"加载失败" */
      G.nowX = null;
      canvas.innerHTML = '<div class="pmg-empty" data-testid="pmg-empty"><b>还没有带日期的任务</b>' +
        "<p>给任务填上计划开始/完成日期就会出现这里；也可以先去项目页把阶段建起来。</p>" +
        '<button type="button" class="btn sm" data-pm-act="go-list">去项目列表</button></div>';
      updateGanttCount();
      fillLegend();
      return;
    }

    var nowD = dayOfToday();
    var nowX = (nowD - scale.from) * scale.pxPerDay + scale.pxPerDay / 2;
    G.nowX = (nowX >= 0 && nowX <= scale.width) ? nowX : null;

    var h = [];
    /* ---------- 时间轴（sticky top） ---------- */
    h.push('<div class="pmg-axis">');
    h.push('<div class="pmg-axis-corner"><b>阶段 / 任务</b><i>' + scale.days + " 天 · " +
      (scale.step === 1 ? "每天" : "每 " + scale.step + " 天") + "一格</i>" +
      /* 今天的具体日期放在**固定角**里，不贴在线上。
         为什么不是贴在线旁边（第一版就是那样，被截图否掉了）：
           ① 一个"今天 10-29"的小胶囊宽约 70px，按 8px/天折算等于盖住 9 天，
              正好压掉那一刻的刻度文字（实测压掉了「10-22」）；
           ② 甘特最常做的动作是横向滚动，"今天"滚出视口后标签也跟着走，
              人看到一条紫线却不知道它是什么 —— 日期必须在**任何滚动位置**都读得到。
         所以：线上只留一条竖线（带 title），日期钉在 sticky 角落里。 */
      (G.nowX != null ? '<i class="pmg-today-lb">今天 ' + dayMD(nowD) + "</i>" : "") +
      (scale.truncated ? '<i class="pm-warn" title="刻度超过 3000 个已截断">刻度已截断</i>' : "") + "</div>");
    h.push('<div class="pmg-axis-track" style="width:' + scale.width + "px\">");
    h.push('<div class="pmg-months">');
    scale.months.forEach(function (m) {
      h.push('<i class="pmg-month" style="left:' + m.x + 'px">' + esc(m.label) + "</i>");
    });
    h.push("</div>");
    h.push('<div class="pmg-ticks">');
    scale.ticks.forEach(function (t) {
      h.push('<i class="pmg-tick' + (t.major ? " is-major" : "") + '" style="left:' + t.x + 'px">' +
        esc(t.label) + "</i>");
    });
    h.push("</div>");
    h.push("</div></div>");

    /* ---------- 行 ---------- */
    h.push('<div class="pmg-lanes">');
    lay.lanes.forEach(function (l) {
      var depth = l.parent_id != null ? 1 : 0;
      var isProject = (l.kind === "project") || !l.parent_id;
      var closed = !!G.collapsed[String(l.id)];
      var hid = hidden[String(l.id)] || 0;
      h.push('<div class="pmg-lane' + (isProject ? " is-project" : " is-stage") + '" data-lane="' +
        esc(l.id) + '" style="height:' + l.height + "px\">");
      h.push('<div class="pmg-hd" style="padding-left:' + (10 + depth * 14) + 'px">');
      /* 折叠按钮只给"有子行"的行：给了没有子行的行，点了没反应 = 死控件 */
      if (isProject && G.group === "stage") {
        h.push('<span class="pmg-caret" data-pm-act="toggle-lane" data-id="' + esc(l.id) +
          '" role="button" tabindex="0" aria-expanded="' + (closed ? "false" : "true") + '">' +
          (closed ? "▸" : "▾") + "</span>");
      } else {
        h.push('<span class="pmg-caret is-empty"></span>');
      }
      h.push('<b class="pmg-hd-t" title="' + esc(l.label || "") + '">' + esc(l.label || "—") + "</b>");
      h.push('<i class="pmg-hd-c num">' + (l.count || 0) + " 条" +
        (closed && hid ? "（收 " + hid + "）" : "") + "</i>");
      h.push("</div>");
      h.push('<div class="pmg-track" style="width:' + scale.width + "px\">");
      if (G.nowX != null) {
        h.push('<i class="pmg-today" style="left:' + G.nowX + 'px" title="今天 ' + dayMD(nowD) + '"' +
          ' aria-label="今天 ' + dayMD(nowD) + '"></i>');
      }
      h.push("</div></div>");
    });
    h.push("</div>");

    canvas.innerHTML = h.join("");
    canvas.style.width = (LANE_HD_W + scale.width) + "px";
    /* 网格步长交给 CSS 变量（轨道背景是 repeating 渐变画的，不生成 DOM：
       90 天 × 每行一条线 = 上千个节点，纯装饰不值得）。
       一个变量在 canvas 上设一次，所有轨道继承 —— 也就不会出现"某一行网格错开"。 */
    canvas.style.setProperty("--pmg-step", (scale.step * scale.pxPerDay) + "px");

    /* ---------- 条（DOM 一次建完，之后只改 style） ---------- */
    lay.bars.forEach(function (b) {
      var track = $('.pmg-lane[data-lane="' + cssEsc(b.lane_id) + '"] .pmg-track', canvas);
      if (!track) return;
      var node = el("div", "pmg-bar " + statusCls(b.status) + (b.isMile ? " is-mile" : ""));
      node.setAttribute("data-pm-bar", String(b.id));
      node.setAttribute("data-start", dayStr(b.startD));
      node.setAttribute("data-end", dayStr(b.endD));
      /* tabindex：键盘可达（车间大屏可能没鼠标，见需求第 4 条第 6 点） */
      node.setAttribute("tabindex", "0");
      node.setAttribute("role", "button");
      node.setAttribute("aria-label",
        (b.label || "任务") + "，" + dayStr(b.startD) + " 至 " + dayStr(b.endD) +
        "，" + (ITEM_STATUS[b.status] || b.status || "") +
        "。左右方向键平移 1 天，按住 Shift 平移 7 天。");
      if (b.isMile) {
        var dia = el("i", "pmg-mile-dia");
        node.appendChild(dia);
      } else {
        var label = el("span", "pmg-bar-t");
        label.textContent = b.label || "";
        node.appendChild(label);
      }
      /* 超期段：只染条尾（§4.7）。宽度在 applyLayout 里算，因为拖拽时条宽会变。 */
      var late = el("i", "pmg-bar-late");
      if (!(num(b.overdue_days) > 0)) late.hidden = true;
      node.appendChild(late);
      var hl = el("i", "pmg-handle is-l"), hr = el("i", "pmg-handle is-r");
      if (b.isMile) { hl.hidden = true; hr.hidden = true; }   /* 里程碑零工期：只能整体平移 */
      node.appendChild(hl); node.appendChild(hr);
      track.appendChild(node);
      /* **节点引用挂在模型上**：applyLayout 每帧要改 300 根条的 style，
         每次 `querySelector('[data-pm-bar="…"]')` 是一次全文档扫描 —— 
         300 次就是每帧几十毫秒，正好把 30fps 的预算吃光。
         缓存引用之后 applyLayout 是纯属性赋值（实测见汇报里的数字）。 */
      b.__node = node;
    });

    applyLayout();
    updateGanttCount();
    fillLegend();
  }

  /* 只改样式、不建 DOM。拖拽松手后 / 改期成功后 / 折叠切换后都调它。 */
  function applyLayout() {
    var G = state.gantt, lay = G.layout;
    if (!lay) return;
    var px = (G.scale && G.scale.pxPerDay) || 8;
    (lay.bars || []).forEach(function (b) {
      var node = b.__node || $('[data-pm-bar="' + cssEsc(b.id) + '"]');
      if (!node) return;
      b.__node = node;
      node.style.left = b.left + "px";
      node.style.top = (b.top - (laneTopOf(b.lane_id))) + "px";
      node.style.width = b.width + "px";
      /* 条上文字放不下时**整体隐藏**（只留省略号会更糟：
         40px 里一个"…"占 8px，剩下 32px 全是空白，读的人不知道是被截了还是没名字）。
         完整名称在 title 与 aria-label 里。判据 24px ≈ "…"+1 字。 */
      node.classList.toggle("is-tight", b.width < 24);
      var late = $(".pmg-bar-late", node);
      if (late) {
        var w = lateTailWidth(b, px);
        late.hidden = !(w > 0);
        late.style.width = w + "px";
        late.title = "超期 " + (num(b.overdue_days) || 0) + " 天";
      }
      node.title = (b.label || "") + "  " + dayStr(b.startD) + " → " + dayStr(b.endD) +
        (num(b.overdue_days) > 0 ? "（超期 " + b.overdue_days + " 天）" : "");
    });
  }

  function laneTopOf(laneId) {
    var lay = state.gantt.layout;
    if (!lay) return 0;
    for (var i = 0; i < lay.lanes.length; i++) {
      if (String(lay.lanes[i].id) === String(laneId)) return lay.lanes[i].top;
    }
    return 0;
  }

  /* CSS 选择器里的属性值转义：id 可能带引号或空格（后端给的 lane_id 是字符串） */
  function cssEsc(v) {
    return String(v == null ? "" : v).replace(/["\\]/g, "\\$&");
  }

  /* 图例内容：只列本屏真正出现的状态 + 三个固定项（超期段/里程碑/今天）。
     "只列出现过的"是刻意的：列全 5 种状态的后果是用户会去找"
     那个紫色在哪"——图上没有，于是怀疑自己看漏了。 */
  function fillLegend() {
    var box = $("#pmgLegend", state.host);
    if (!box) return;
    var G = state.gantt;
    var seen = {};
    (G.layout ? G.layout.bars : G.bars || []).forEach(function (b) { seen[b.status || "todo"] = 1; });
    var h = [];
    ["todo", "doing", "blocked", "done", "cancelled"].forEach(function (s) {
      if (!seen[s]) return;
      h.push('<span class="pmg-lg"><i class="pmg-sw ' + statusCls(s) + '"></i>' + esc(ITEM_STATUS[s]) + "</span>");
    });
    h.push('<span class="pmg-lg"><i class="pmg-sw is-overdue"></i>超期段</span>');
    /* 里程碑按 kind 判（它不是状态值，别混进 seen 里） */
    if ((G.bars || []).some(function (b) { return b.kind === "milestone"; })) {
      h.push('<span class="pmg-lg"><i class="pmg-sw is-mile"></i>里程碑</span>');
    }
    h.push('<span class="pmg-lg"><i class="pmg-sw is-today"></i>今天</span>');
    box.innerHTML = h.join("");
  }

  /* 统计条（"N 条 · M 行"）在画完之后才准：renderGanttShell 里那次是"加载中…"。
     只改一个文本节点，不重渲染整块 —— 重渲染会把刚建好的 300 个条节点全丢掉。 */
  function updateGanttCount() {
    var node = $("[data-testid=pmg-count]", state.host);
    if (!node) return;
    var G = state.gantt;
    if (G.loading) { node.textContent = "加载中…"; return; }
    node.textContent = G.stats.bars + " 条 · " + G.stats.lanes + " 行" +
      (G.stats.noDate ? " · " + G.stats.noDate + " 条无日期未上表" : "") +
      (G.stats.outside ? " · " + G.stats.outside + " 条在窗口外" : "");
  }

  function scrollToToday() {
    var sc = $("#pmgScroll");
    var G = state.gantt;
    if (!sc || G.nowX == null) return;
    /* 让"今天"落在视口左侧 1/3 处 —— 居中会让过去 14 天占掉一半屏幕，
       而这一页更常看的是"接下来要交的活"。 */
    var want = LANE_HD_W + G.nowX - (sc.clientWidth - LANE_HD_W) / 3;
    sc.scrollLeft = Math.max(0, want);
  }

  /* =====================================================================
     二·4 我的任务
     ---------------------------------------------------------------------
     这一页的价值在**顺序**，不在条数：PM 每天真正要看的只有最上面几条。
     所以默认 `ordering=priority`（spec §4.5）——
     服务端按 urgent→low 排、同优先级再按 plan_finish 升序，
     前端**不再自己排一遍**（两处排序必然出现"看起来没按优先级"的争议）。
     ===================================================================== */
  function loadMy(opt) {
    opt = opt || {};
    var M = state.my;
    M.loading = true; M.err = "";
    renderMy();
    /* 用 pmBuildQuery 而不是手拼：参数名拼错是静默失效（筛了没反应但不报错），
       而 pmBuildQuery 有单测盯着"空值不拼、数组逗号连"这两条。
       `ordering=priority` 是 default —— 也是这一页唯一的排序口径。 */
    var qs = "?" + pmBuildQuery({
      page_size: 200,
      ordering: "priority",
      overdue: M.onlyOverdue ? 1 : ""
    });
    return request("GET", "/my/" + qs).then(function (r) {
      var rows = rowsOf(r);
      if (rows === null) throw new Error("我的任务响应格式不认识（缺 items/results）");
      M.rows = rows; M.loading = false; renderMy();
    }, function (e) {
      M.loading = false; M.err = errText(e); renderMy();
    });
  }

  function renderMy() {
    var box = $("#pmMyBox", state.host);
    if (!box) return;
    var M = state.my;
    var h = ['<div class="pm-toolbar"><label class="pm-chk"><input type="checkbox" data-pm-field="only-overdue" autocomplete="off"' +
      (M.onlyOverdue ? " checked" : "") + "><span>只看超期</span></label>" +
      '<span class="pm-muted">按优先级排（紧急 → 无），同优先级按计划完成升序</span>' +
      '<span class="pm-spacer"></span><span class="pm-count">' +
      (M.loading ? "加载中…" : M.rows.length + " 条") + "</span></div>"];
    if (M.err) {
      h.push('<div class="banner err"><span class="material-symbols-outlined">error</span><span>' +
        esc(M.err) + '</span><button type="button" class="btn" data-pm-act="retry-my">重试</button></div>');
    } else if (!M.loading && !M.rows.length) {
      h.push('<div class="empty-cell" data-testid="pm-my-empty">你目前没有分配到的任务</div>');
    } else if (M.rows.length) {
      h.push('<table class="tbl loose pm-tbl" data-testid="pm-my"><thead><tr>' +
        "<th>优先级</th><th>项目 / 阶段</th><th>任务标题</th>" +
        "<th>计划完成</th><th>状态</th><th>进度</th></tr></thead><tbody>");
      M.rows.forEach(function (r) {
        /* 超期用后端给的 overdue_days（工作项序列化器里就是这个名，
           不是项目列表的 delay_days）—— 前端不自己按今天减。 */
        var late = num(r.overdue_days) > 0;
        /* 项目名必须在前（§4.5：同名任务分不清） */
        var crumb = [r.project_name || r.project_code || "—", r.stage_title].filter(Boolean).join(" / ");
        h.push('<tr class="pm-row' + (late ? " is-late-row" : "") + '" data-pm-project="' +
          esc(r.project_id || r.project || "") + '" tabindex="0">');
        /* 优先级：颜色点 + title 文本。**不能只用颜色** ——
           色觉障碍用户看不出红/橙/黄的差别，而这一列就是给"先做哪个"排序用的。
           title 在触摸屏上没有 hover，所以点本身还带 aria-label（读屏可用）。 */
        h.push('<td class="pm-cell-prio">' + pmPrioDotHtml(r.priority) +
               '<span class="pm-prio-t">' + esc(pmPrioLabel(r.priority)) + "</span></td>");
        h.push("<td>" + esc(crumb) + "</td>");
        h.push("<td>" + esc(r.title || "—") + "</td>");
        h.push('<td class="num">' + esc(r.plan_finish || r.plan_end || "—") + "</td>");
        h.push('<td><span class="pm-badge ' + statusCls(r.status) + '">' +
          esc(ITEM_STATUS[r.status] || r.status || "—") + "</span></td>");
        h.push("<td>" + progressCell(r.progress) + "</td>");
        h.push("</tr>");
      });
      h.push("</tbody></table>");
    }
    box.innerHTML = h.join("");
    box.hidden = false;
  }

  /* =====================================================================
     二·5 拖拽改期（本轮核心交互）
     ---------------------------------------------------------------------
     三条纪律（每一条都是为了不让"看起来成功"发生）：
       1) 拖动只改被拖那一条的 transform + width，**绝不重建 DOM**；
       2) 松手才发请求，且请求带 expected_updated_at（后端给的，不自造）；
       3) 409 不许静默：显示后端原文 + 重新拉甘特（让条回到服务端事实）。
     ===================================================================== */
  function edgeWidth(width) {
    return Math.max(EDGE_MIN, Math.min(EDGE_MAX, Math.round(width * 0.25)));
  }

  function onPointerDown(ev) {
    var barEl = ev.target && ev.target.closest ? ev.target.closest("[data-pm-bar]") : null;
    if (!barEl) return;
    var G = state.gantt;
    /* 「拖拽期间禁止 Edit 其它条」：lock 在 pointerdown 就置上，
       到请求落地才释放。这样两个条不可能同时改写同一行（也就没有"谁赢"的问题）。 */
    if (G.lock) { toast("上一条改期还没落库，等一下再拖（避免两个请求抢同一行）", "warn"); return; }
    if (ev.button != null && ev.button !== 0) return;      /* 右键/中键不参与 */
    var rect = barEl.getBoundingClientRect();
    var offX = ev.clientX - rect.left;
    var ew = edgeWidth(rect.width);
    var isMile = barEl.classList.contains("is-mile");
    var mode = "move";
    if (!isMile) {
      if (offX <= ew) mode = "resize-start";
      else if (offX >= rect.width - ew) mode = "resize-end";
    }
    var bar = findBar(barEl.getAttribute("data-pm-bar"));
    if (!bar) return;

    G.drag = {
      el: barEl, bar: bar, mode: mode, startX: ev.clientX,
      origStart: dayNum(barEl.getAttribute("data-start")),
      origEnd: dayNum(barEl.getAttribute("data-end")),
      origW: rect.width, delta: 0, pid: ev.pointerId
    };
    G.lock = true;
    barEl.classList.add("is-dragging");
    barEl.focus({ preventScroll: true });
    /* setPointerCapture：手指/鼠标移出条外（甚至移出窗口）也继续收到 move/up。
       没有它，拖快一点就会"松手没反应"且 lock 永远不释放（条再也拖不动）。 */
    try { barEl.setPointerCapture(ev.pointerId); } catch (e) { /* 老浏览器：退回 window 监听 */ }
    barEl.addEventListener("pointermove", onPointerMove);
    barEl.addEventListener("pointerup", onPointerUp);
    barEl.addEventListener("pointercancel", onPointerCancel);
    /* 一开始就把浮标打出来：按住不动时用户也要能确认"我抓的是哪一条、现在是什么日期"。 */
    showTip(ev.clientX, ev.clientY, bar, { start: G.drag.origStart, end: G.drag.origEnd });
    ev.preventDefault();
  }

  function findBar(id) {
    var bars = state.gantt.bars || [];
    for (var i = 0; i < bars.length; i++) if (String(bars[i].id) === String(id)) return bars[i];
    return null;
  }

  function onPointerMove(ev) {
    var d = state.gantt.drag;
    if (!d) return;
    var px = (state.gantt.scale && state.gantt.scale.pxPerDay) || 8;
    var dx = ev.clientX - d.startX;
    var delta = snapDays(dx, px);                       /* 按天吸附（Math.round 到整天） */
    if (delta === d.delta) return;                      /* 没跨格就不动样式：省掉无意义的重排 */
    d.delta = delta;
    applyDragVisual(d.delta);
    var b = dragBounds(d.mode, d.origStart, d.origEnd, d.delta);
    showTip(ev.clientX, ev.clientY, d.bar, b);
  }

  /* 拖动时的视觉：只动这一条。三个属性各自负责一件事：
       translate3d  整体平移（走合成层，不触发重排）
       width        单边改期时的长度
       不动 left    因为 left 会触发重排；平移用 transform 代替 */
  function applyDragVisual(delta) {
    var d = state.gantt.drag;
    if (!d) return;
    var px = (state.gantt.scale && state.gantt.scale.pxPerDay) || 8;
    var shift = delta * px;
    var b = dragBounds(d.mode, d.origStart, d.origEnd, delta);
    if (d.mode === "move") {
      d.el.style.transform = "translate3d(" + shift + "px,0,0)";
    } else if (d.mode === "resize-start") {
      /* 左边缘右移 shift = 位移 +shift 且宽度 -shift。
         ⚠ 走到"最少 1 天"的钳制后，**位移必须跟着夹**：
         宽度已经停住了，位移还在跟着手指走，条就会"看起来在动、松手却不动"，
         而用户已经按看到的日期做了判断。所以位移取 `origW - 实际宽`。 */
      var w = Math.max(px, d.origW - shift);
      d.el.style.transform = "translate3d(" + (d.origW - w) + "px,0,0)";
      d.el.style.width = w + "px";
    } else {
      d.el.style.width = Math.max(px, d.origW + shift) + "px";
    }
    if (b.start !== null) {
      d.el.setAttribute("data-drag-start", dayStr(b.start));
      d.el.setAttribute("data-drag-end", dayStr(b.end));
    }
  }

  function showTip(x, y, bar, bounds) {
    var tip = $("#pmgTip");
    if (!tip) return;
    var a = bounds ? bounds.start : null, b2 = bounds ? bounds.end : null;
    if (a == null) { a = dayNum(bar.start); b2 = dayNum(bar.end); }
    tip.textContent = fmtSpan(a, b2) + " · 共 " + (b2 - a + 1) + " 天";
    tip.hidden = false;
    /* 浮标跟着指针走，但要**夹在窗口内**：拖到屏幕右边缘时浮标跑出视口，
       用户就看不到自己正在改成哪一天了。 */
    var w = tip.offsetWidth || 140, hgt = tip.offsetHeight || 24;
    var left = Math.min(Math.max(8, x + 14), (window.innerWidth || 1280) - w - 8);
    var top = Math.max(8, y - hgt - 12);
    tip.style.transform = "translate(" + left + "px," + top + "px)";
  }

  function hideTip() {
    var tip = $("#pmgTip");
    if (tip) tip.hidden = true;
  }

  function onPointerCancel() { endDrag(true); }

  function onPointerUp() {
    var d = state.gantt.drag;
    if (!d) return;
    if (!d.delta) { endDrag(true); return; }            /* 没跨格：什么都不发 */
    var b = dragBounds(d.mode, d.origStart, d.origEnd, d.delta);
    commitReschedule(d.bar, b.start, b.end, d);
  }

  /* 收尾：清样式、放锁。keepTransform=true 表示"回滚"（失败或取消）。
     为什么成功路径也先清 transform：成功后我们会用服务端事实重画这一条，
     留着 transform 会让它在"已经改过的位置"上再叠一次偏移（差一天的经典症状）。 */
  function endDrag(revert, keepLock) {
    var G = state.gantt, d = G.drag;
    hideTip();
    if (!d) { if (!keepLock) G.lock = false; return; }
    var node = d.el;
    try { node.releasePointerCapture(d.pid); } catch (e) { }
    node.removeEventListener("pointermove", onPointerMove);
    node.removeEventListener("pointerup", onPointerUp);
    node.removeEventListener("pointercancel", onPointerCancel);
    node.classList.remove("is-dragging");
    node.style.transform = "";
    node.removeAttribute("data-drag-start");
    node.removeAttribute("data-drag-end");
    if (revert) {
      /* 宽度也还原：单边改期时我们动过 width */
      node.style.width = d.origW + "px";
      G.drag = null;
      if (!keepLock) G.lock = false;
      applyLayout();
    }
  }

  /* 提交改期：**松手后一个 POST**。三种结局都要显形：
       成功 → 提示新日期 + 校准 local model（下一次拖拽带的是新时间戳）
       409  → 后端 detail 原文 + 重拉甘特（条回到服务端事实）
       其它 → 后端原文 + 回滚（条回到拖动前的位置） */
  /* 松手 → 提交。这里有一个**必须显形**的契约缺口（与后端实现对齐时实测到的）：
       `/api/pm/gantt/` 的每条 bar 只有 `{id:"i17", item_id:17, start, end, …}`，
       **不带 updated_at / expected_updated_at**；而 `/items/<pk>/` 只有 PATCH，
       `GET` 会拿到 **405「方法 GET 不被允许」**（本轮实测抓到的第一现场）。
       而 `/items/<pk>/reschedule/` 的乐观锁要求 expected_updated_at，
       缺了它后端 `_parse_expected(None)` → None → 判 StaleItem → **每次都 409**。
     三条错误做法（都别选）：
       ① 自己 new Date()：那不是乐观锁，是伪装成乐观锁的空校验（永远通过）；
       ② 不带这个字段硬发：每次 409，用户看到"这条任务刚被别人改过"——
          而真相是我们自己没带版本号，等于把系统的错说成别人的错；
       ③ 每帧去查一次版本号：拖拽期间打 N 次接口。
     采用的做法：**进甘特页时按项目预取一次平表**（`?flat=1` 带 updated_at，
     见 fetchExpectedMap），把版本号挂到每条 bar 上；拖动/⌨ 改期时直接用，
     拿不到就**不提交**并如实说明原因 + 锚定"刷新"。 */
  function ensureExpected(bar) {
    if (bar.expected_updated_at) return Promise.resolve(bar.expected_updated_at);
    var G = state.gantt;
    /* 版本号是预取的（见 fetchExpectedMap）。还没到就等一下 —— 
       但它**绝不自己造一个时间**（那是"冒充乐观锁"，永远通过，等于没锁）。 */
    return Promise.resolve(G.expectedReady).then(function (map) {
      if (bar.expected_updated_at) return bar.expected_updated_at;
      var v = map && map[String(bar.item_id)];
      if (v) { bar.expected_updated_at = v; return v; }
      return "";
    });
  }

  function commitReschedule(bar, startDay, endDay, dragState) {
    var G = state.gantt;
    /* 先按"已改"显示（乐观），但**锁不放**：请求没回来之前不允许再拖第二条。 */
    if (dragState && dragState.el) {
      dragState.el.classList.remove("is-dragging");
      dragState.el.style.transform = "";
      dragState.el.style.width = ((endDay - startDay + 1) * ((G.scale && G.scale.pxPerDay) || 8)) + "px";
    }
    return ensureExpected(bar).then(function (exp) {
      if (!exp) {
        /* 拿不到版本号：**不提交**。提交了必然 409，而那条文案会把责任推给"别人改过"。
           这里说清是"我们没拿到版本信息"，并刷新一次重取（动作与原因一致）。 */
        throw Object.assign(
          new Error("没拿到这条任务的版本号，本次未提交（避免把失败误报成「别人改过」）；已重新加载，请再试一次"),
          { status: -1, noPayload: true });
      }
      var payload = reschedulePayload(bar, startDay, endDay);
      var pk = bar.item_id != null ? bar.item_id : bar.id;
      return request("POST", "/items/" + enc(pk) + "/reschedule/", payload).then(function (r) {
        /* 时间戳校准：后端在响应里专门回传了 expected_update_at（本地时区格式），
           下一次拖拽必须用它 —— 用 DRF 的 updated_at 也能用（后端解析宽容），
           但契约里点名了前者，优先按契约来。 */
        var upd = r && (r.expected_update_at || r.expected_updated_at || r.updated_at);
        bar.start = dayStr(startDay);
        bar.end = dayStr(endDay);
        if (upd) bar.expected_updated_at = String(upd);
        state.gantt.drag = null;
        state.gantt.lock = false;
        toast("已改期 " + fmtSpan(startDay, endDay), "ok");
        repaintBar(bar);
      });
    }).catch(function (e) {
      state.gantt.drag = null;
      state.gantt.lock = false;
      var msg = errText(e);
      if (e && e.status === 409) {
        /* 409 = 仅拖拽冲突（§8）。文案用后端 detail，不翻译：
           "这条任务刚被别人改过，请刷新后再试" 这句话比任何自造文案都准。 */
        toast(msg || "这条任务刚被别人改过，请刷新后再试", "err");
        loadGantt({ scrollToday: false });       /* 让界面回到服务端事实 */
      } else if (e && e.noPayload) {
        toast(msg, "warn");
        loadGantt({ scrollToday: false });
      } else {
        toast(msg, "err");
        applyLayout();                            /* 回滚到原位置 */
      }
    });
  }

  /* 单条重画：改期成功后只动这一条的几何，不重排整张图（其它条没变）。
     为什么要重算 left：条移动后 canvas 上的像素位置变了，而 transform 已经清空。 */
  function repaintBar(bar) {
    var G = state.gantt;
    if (!G.scale) return;
    var lay = layoutGantt(G.layout ? G.layout.lanes : [], G.bars, G.scale, { rowH: ROW_H, barH: BAR_H });
    G.layout = lay;
    /* 行高可能变（子行分配变了），所以行容器也要跟着改 —— 但仍然只改样式 */
    lay.lanes.forEach(function (l) {
      var laneEl = $('.pmg-lane[data-lane="' + cssEsc(l.id) + '"]');
      if (laneEl) laneEl.style.height = l.height + "px";
      var c = $(".pmg-hd-c", laneEl);
      if (c) c.textContent = (l.count || 0) + " 条";
    });
    applyLayout();
    var node = $('[data-pm-bar="' + cssEsc(bar.id) + '"]');
    if (node) {
      node.setAttribute("data-start", bar.start);
      node.setAttribute("data-end", bar.end);
    }
  }

  /* 键盘可达：选中条后 ←/→ 平移 1 天，Shift+←/→ 平移 7 天（需求第 4 条第 6 点）。
     与拖拽走**同一条提交路径**（commitReschedule），所以 409/回滚行为完全一致 —— 
     两套实现的话，键盘路径迟早会漏掉某个分支。 */
  function onBarKey(ev) {
    var barEl = ev.target && ev.target.closest ? ev.target.closest("[data-pm-bar]") : null;
    if (!barEl) return false;
    var key = ev.key;
    if (key !== "ArrowLeft" && key !== "ArrowRight") return false;
    ev.preventDefault();
    if (state.gantt.lock) { toast("上一条改期还没落库，等一下", "warn"); return true; }
    var bar = findBar(barEl.getAttribute("data-pm-bar"));
    if (!bar) return true;
    var step = ev.shiftKey ? 7 : 1;
    if (key === "ArrowLeft") step = -step;
    var s = dayNum(barEl.getAttribute("data-start"));
    var e2 = dayNum(barEl.getAttribute("data-end"));
    var b = dragBounds("move", s, e2, step);
    state.gantt.lock = true;
    barEl.classList.add("is-dragging");
    /* 键盘操作没有"拖动过程"，直接把浮标打在条上方，让人看见改成了哪天 */
    var rect = barEl.getBoundingClientRect();
    showTip(rect.left + rect.width / 2, rect.top, bar, b);
    commitReschedule(bar, b.start, b.end, { el: barEl });
    return true;
  }

  /* =====================================================================
     二·6 事件分发
     ===================================================================== */
  function closestAct(node) {
    return node && node.closest ? node.closest("[data-pm-act]") : null;
  }

  function onClick(ev) {
    var t = ev.target;
    /* ① 行/条的点击：项目行下钻 */
    var row = t.closest ? t.closest("[data-pm-project]") : null;
    var act = closestAct(t);
    if (act) {
      var a = act.getAttribute("data-pm-act");
      var id = act.getAttribute("data-id");
      if (a === "back") { setTab("list"); return; }
      if (a === "retry-list") { loadList(); return; }
      if (a === "retry-detail") { openDetail(state.detail.id); return; }
      if (a === "retry-gantt") { loadGantt(); return; }
      if (a === "retry-my") { loadMy(); return; }
      if (a === "go-list") { setTab("list"); return; }
      if (a === "new-project") { state.create.open = true; state.create.err = ""; setStatus({ status:"idle", dirty:false, error:"" }); renderList(); return; }
      if (a === "cancel-create") { state.create.open = false; setStatus({ status:"idle", dirty:false, error:"" }); renderList(); return; }
      if (a === "create-project") { createProject(); return; }
      if (a === "toggle-node") { toggleNode(id); return; }
      if (a === "toggle-lane") { toggleLane(id); return; }
      if (a === "edit-item") { startEdit(id); return; }
      if (a === "cancel-edit") { state.detail.editing = 0; state.detail.draft = null; state.detail.wo.open = false; renderDetail(); return; }
      if (a === "save-item") { saveItem(id); return; }
      if (a === "transition") { doTransition(id, act.getAttribute("data-to")); return; }
      if (a === "new-item") { state.itemForm.open = true; state.itemForm.err = ""; setStatus({ status:"idle", dirty:false, error:"" }); renderDetail(); return; }
      if (a === "cancel-item") { state.itemForm.open = false; setStatus({ status:"idle", dirty:false, error:"" }); renderDetail(); return; }
      if (a === "create-item") { createItem(); return; }
      if (a === "pick-wo") { openWoPicker(id); return; }
      if (a === "close-wo") { state.detail.wo.open = false; renderDetail(); return; }
      if (a === "choose-wo") { chooseWo(id, act.getAttribute("data-wo")); return; }
      if (a === "clear-wo") { patchItem(id, { work_order: null }); return; }
      if (a === "sync-milestones") { syncMilestones(); return; }
      /* ---------- 协作区（§4.1–§4.3）---------- */
      if (a === "open-collab") { openCollab(id); return; }
      if (a === "close-collab") { state.detail.collab.itemId = 0; renderDetail(); return; }
      if (a === "retry-collab") { openCollab(state.detail.collab.itemId); return; }
      if (a === "cmt-send") { sendComment(); return; }
      if (a === "cmt-edit") { startEditComment(id); return; }
      if (a === "cmt-cancel") { state.detail.collab.editingId = 0; state.detail.collab.editDraft = ""; renderDetail(); return; }
      if (a === "cmt-save") { saveComment(id); return; }
      if (a === "cmt-del") { deleteComment(id); return; }
      if (a === "raci-pick") { openRaciPicker(act.getAttribute("data-role")); return; }
      if (a === "raci-tab") { state.detail.collab.picker.tab = act.getAttribute("data-role"); renderDetail(); return; }
      if (a === "raci-fold") {
        var rf = act.getAttribute("data-role");
        var F = state.detail.collab.raciFolded;
        if (F[rf]) delete F[rf]; else F[rf] = 1;
        renderDetail(); return;
      }
      if (a === "raci-save") { saveRaci(); return; }
      if (a === "raci-cancel") { state.detail.collab.picker.open = false; state.detail.collab.raciErr = ""; renderDetail(); return; }
      if (a === "dep-add-open") { state.detail.collab.depForm = { open: true, to: "", type: "fs", err: "", saving: false }; renderDetail(); return; }
      if (a === "dep-add-cancel") { state.detail.collab.depForm.open = false; renderDetail(); return; }
      if (a === "dep-add") { addDependency(); return; }
      if (a === "dep-del") { deleteDependency(id); return; }
      if (a === "label-toggle") { toggleLabel(id); return; }
      if (a === "label-new") { state.detail.collab.newLabelOpen = true; state.detail.collab.labelErr = ""; renderDetail(); return; }
      if (a === "label-cancel") { state.detail.collab.newLabelOpen = false; state.detail.collab.labelErr = ""; state.detail.collab.newLabelName = ""; renderDetail(); return; }
      if (a === "label-create") { createLabel(); return; }
      if (a === "zoom") { state.gantt.zoom = act.getAttribute("data-key"); renderGanttShell(); paintGantt(); return; }
      if (a === "group") { state.gantt.group = act.getAttribute("data-key"); loadGantt(); return; }
      if (a === "today") { state.gantt.from = ""; state.gantt.to = ""; loadGantt(); return; }
      return;
    }
    /* 顶部分段按钮 */
    var seg = t.closest ? t.closest("[data-pm-go]") : null;
    if (seg) { setTab(seg.getAttribute("data-pm-go")); return; }
    /* 排序表头：页内排序，所以**不重新取数**（只重渲染）。
       一次 200 行以内，重渲染 < 10ms；反过来每点一次表头打一次接口，
       在网络慢的车间里会让人以为"点不动"而反复点。 */
    var th = t.closest ? t.closest("[data-pm-sort]") : null;
    if (th) {
      var prop = th.getAttribute("data-pm-sort");
      var L = state.list;
      if (L.orderBy === prop) L.orderDir = L.orderDir === "-" ? "" : "-";
      else { L.orderBy = prop; L.orderDir = ""; }
      renderList();
      return;
    }
    /* 项目行下钻（放在最后：行内有按钮时不该触发下钻） */
    if (row) {
      var pid = row.getAttribute("data-pm-project");
      if (pid) openDetail(Number(pid));
    }
  }

  function onInput(ev) {
    var t = ev.target;
    if (!t || !t.getAttribute) return;
    var f = t.getAttribute("data-pm-field");
    if (!f) return;
    var v = t.value;
    if (f === "kw") { state.list.f.kw = v; debouncedList(); return; }
    if (f === "wo-kw") { state.detail.wo.kw = v; debouncedWo(); return; }
    if (f === "c-code") { markDirty(); state.create.code = v; return; }
    if (f === "c-name") { markDirty(); state.create.name = v; return; }
    if (f === "c-start") { markDirty(); state.create.start = v; return; }
    if (f === "c-end") { markDirty(); state.create.end = v; return; }
    if (f === "c-remark") { markDirty(); state.create.remark = v; return; }
    if (f === "i-title") { markDirty(); state.itemForm.title = v; return; }
    if (f === "i-start") { markDirty(); state.itemForm.start = v; return; }
    if (f === "i-end") { markDirty(); state.itemForm.end = v; return; }
    /* 编辑草稿 */
    var D = state.detail;
    if (D.draft) {
      if (f === "plan-start") { markDirty(); D.draft.start = v; return; }
      if (f === "plan-end") { markDirty(); D.draft.end = v; return; }
      if (f === "progress") { markDirty(); D.draft.progress = v; return; }
      if (f === "block-reason") { markDirty(); D.draft.block_reason = v; return; }
    }
    /* ---------- 协作区输入 ---------- */
    var C = D.collab;
    if (f === "cmt-body") {
      markDirty();
      C.draft = v;
      /* **不重渲染**，只改那一个按钮的 disabled：
         重渲染会把 textarea 的 DOM 换掉 → 光标跳到开头，边打字边跳没法用。
         这一条是"空输入时发送禁用"这个需求能成立的前提。 */
      var btn = $('[data-pm-act="cmt-send"]', state.host);
      if (btn) btn.disabled = !pmCanSend(v);
      return;
    }
    if (f === "cmt-edit") { markDirty(); C.editDraft = v; return; }
    if (f === "label-name") { markDirty(); C.newLabelName = v; return; }
  }

  function onChange(ev) {
    var t = ev.target;
    if (!t || !t.getAttribute) return;
    var f = t.getAttribute("data-pm-field");
    if (!f) return;
    if (f === "status") { state.list.f.status = t.value; loadList(); return; }
    if (f === "owner") { state.list.f.owner = t.value; loadList(); return; }
    if (f === "overdue") { state.list.f.overdue = !!t.checked; loadList(); return; }
    if (f === "only-overdue") { state.my.onlyOverdue = !!t.checked; loadMy(); return; }
    if (f === "g-from") { state.gantt.from = t.value; loadGantt(); return; }
    if (f === "g-to") { state.gantt.to = t.value; loadGantt(); return; }
    if (f === "i-kind") { markDirty(); state.itemForm.kind = t.value; renderDetail(); return; }
    if (f === "i-parent") { markDirty(); state.itemForm.parent = t.value; return; }
    /* ---------- 协作区下拉 / 勾选 ---------- */
    var D = state.detail, C = D.collab;
    if (f === "priority") {
      markDirty();
      if (D.draft) D.draft.priority = pmPrioKey(t.value);
      return;
    }
    if (f === "dep-to") { markDirty(); C.depForm.to = t.value; return; }
    if (f === "dep-type") { markDirty(); C.depForm.type = t.value; return; }
    if (f === "label-color") { markDirty(); C.newLabelColor = t.value; return; }
    if (f === "raci-user") {
      /* 勾选**不重渲染**：重渲染会把滚动位置和刚勾的那一行弄丢。
         跨角色的互斥（R3）在 toggleRaciUser 里处理，但被摘掉那个勾
         在别的 tab 上（当前不可见），所以不需要同步 DOM。 */
      markDirty();
      toggleRaciUser(t.getAttribute("data-role"), t.getAttribute("data-user"), !!t.checked);
      return;
    }
  }

  function onKeyDown(ev) {
    /* 条的键盘改期优先（否则方向键会被下面的树折叠吃掉） */
    if (onBarKey(ev)) return;
    /* 评论框里 Ctrl/⌘+Enter = 发送（spec 的 placeholder 是这么写的）。
       为什么不用单独一个 keydown 监听：事件已经委托在 #pmPage 上，
       多挂一个就是第二个分发点，迟早漏掉某个分支。 */
    var tf = ev.target && ev.target.getAttribute ? ev.target.getAttribute("data-pm-field") : "";
    if (tf === "cmt-body" && ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
      ev.preventDefault();
      sendComment();
      return;
    }
    /* 行/折叠按钮上按 Enter/Space 等于点击（div/span 不是原生按钮） */
    if (ev.key === "Enter" || ev.key === " ") {
      var act = closestAct(ev.target);
      if (act && (act.tagName === "SPAN" || act.tagName === "I")) {
        ev.preventDefault();
        act.click();
        return;
      }
      var row = ev.target && ev.target.closest ? ev.target.closest("[data-pm-project]") : null;
      if (row && ev.target === row) {
        ev.preventDefault();
        row.click();
      }
    }
    /* Esc 关掉工单选择器 / 取消编辑 / 收起协作面板（无鼠标场景要能退出）。
       顺序是"最内层先关"：协作面板在最外层，所以放最后。 */
    if (ev.key === "Escape") {
      var C = state.detail.collab;
      if (state.detail.wo.open) { state.detail.wo.open = false; renderDetail(); }
      else if (C.picker.open) { C.picker.open = false; C.raciErr = ""; renderDetail(); }
      else if (C.newLabelOpen) { C.newLabelOpen = false; C.labelErr = ""; renderDetail(); }
      else if (C.editingId) { C.editingId = 0; C.editDraft = ""; renderDetail(); }
      else if (state.detail.editing) { state.detail.editing = 0; state.detail.draft = null; renderDetail(); }
      else if (C.itemId) { C.itemId = 0; renderDetail(); }
      else if (state.gantt.drag) { endDrag(true); }
    }
  }

  var debouncedList = debounce(function () { loadList(); }, 300);
  var debouncedWo = debounce(function () { searchWo(); }, 300);

  /* ---------- 详情页动作 ---------- */
  function toggleNode(id) {
    var D = state.detail;
    var k = String(id);
    if (D.collapsed[k]) delete D.collapsed[k]; else D.collapsed[k] = 1;
    saveCollapsed();
    renderDetail();
  }

  function findItem(items, id) {
    var found = null;
    walk(items, function (n) { if (!found && String(n.id) === String(id)) found = n; });
    return found;
  }

  function startEdit(id) {
    var D = state.detail;
    var n = findItem(D.items, id);
    if (!n) return;
    D.editing = Number(id);
    D.draft = { start: n.plan_start || "", end: n.plan_finish || n.plan_end || "",
                progress: num(n.progress) === null ? 0 : num(n.progress),
                block_reason: n.block_reason || "",
                /* 优先级与标签（spec §4.4）。
                   priority 缺失时按 "none" —— 与后端 default=Priority.NONE 一致；
                   缺失不是"加载失败"，不该显示成空白项。 */
                priority: pmPrioKey(n.priority),
                /* ⚠ 用 `labels`（读出口，对象数组）反推 id 列表存进草稿，
                   提交时走 `label_ids`（写入口）。把 labels 原样传回去会 400 ——
                   这是 spec §3.5 刻意让两个通道不同名的原因。 */
                labelIds: (n.labels || []).map(function (l) { return num(l && l.id); })
                            .filter(function (x) { return x != null; }) };
    D.saveErr = "";
    D.wo.open = false;
    ensureLabels();          /* 要渲染 chip 就得先有全局标签表，取一次缓存住 */
    renderDetail();
  }

  function draftOf(id) {
    /* 表单值优先用草稿；草稿可能因为重渲染丢了（切折叠会重建 DOM）——
       所以读取时**先草稿、后节点原值**，保证"填了一半再折叠展开"不丢输入。 */
    var D = state.detail;
    var n = findItem(D.items, id) || {};
    var d = D.draft || {};
    return {
      start: d.start != null && d.start !== "" ? d.start : (n.plan_start || ""),
      end: d.end != null && d.end !== "" ? d.end : (n.plan_finish || n.plan_end || ""),
      progress: d.progress != null ? d.progress : (num(n.progress) || 0),
      block_reason: d.block_reason || "",
      priority: d.priority != null ? pmPrioKey(d.priority) : pmPrioKey(n.priority),
      labelIds: d.labelIds || []
    };
  }

  /* 全局标签表：整页取一次、缓存在协作槽里。
     为什么不在每次打开编辑表单时都拉：标签是**全局低频**数据，
     而"改一条任务"是高频动作 —— 每次都拉一遍等于给高频动作加一个往返。 */
  function ensureLabels() {
    var C = state.detail.collab;
    if (C.__labelsLoaded || C.__labelsLoading) return;
    C.__labelsLoading = true;
    request("GET", "/labels/").then(function (r) {
      C.labels = rowsOf(r) || [];
      C.labelsErr = "";
      C.__labelsLoaded = true;
      C.__labelsLoading = false;
      renderDetail();
    }, function (e) {
      C.labelsErr = errText(e);
      C.__labelsLoading = false;
      renderDetail();
    });
  }

  function saveItem(id) {
    var D = state.detail;
    var n = findItem(D.items, id);
    if (!n) return;
    var d = draftOf(id);
    var body = { plan_start: d.start || null, plan_finish: d.end || null,
                 priority: d.priority,
                 /* 写入口是 label_ids（spec §3.5）。空数组是合法的
                    "清空标签"，不发的话标签改不动。 */
                 label_ids: (d.labelIds || []).slice() };
    /* 挂了工单的任务进度是派生的（§2.4）：**不提交 progress** —— 
       提交了后端会 400「由工单 WO-xxx 派生，不能手改」，那是个正确但没必要的报错。 */
    var locked = !!(n.work_order_visible && n.work_order_no) || n.progress_editable === false;
    if (!locked) body.progress = Math.max(0, Math.min(100, Number(d.progress) || 0));
    D.saving = true; D.saveErr = "";
    setStatus({ status: "saving", dirty: true, error: "" });
    renderDetail();
    patchItemRows(id, body);
  }

  function patchItem(id, body) { return patchItemRows(id, body); }

  function patchItemRows(id, body) {
    var D = state.detail;
    return request("PATCH", "/items/" + enc(id) + "/", body).then(function (r) {
      D.saving = false;
      D.editing = 0; D.draft = null;
      toast("已保存", "ok");
      /* 保存后重拉详情：进度/阶段汇总/不一致标记都是派生值，
         只改本地那一行会让"阶段 67%"停在旧数上（那正是"两个真相"的开头）。 */
      /* ⚠ setStatus 必须在 openDetail 之后 —— openDetail 会把 saveStatus 重置成 idle，
         所以 saved 状态要等它跑完再设，否则刚 saved 就被冲回 idle。 */
      return openDetail(D.id).then(function () {
        setStatus({ status: "saved", dirty: false, savedAt: new Date() });
      });
    }, function (e) {
      D.saving = false;
      setStatus({ status: "error", dirty: true, error: errText(e) });
      /* 400 的中文原因直接显示（"里程碑不能跨天"/"由工单派生，不能手改"） */
      D.saveErr = errText(e);
      renderDetail();
    });
  }

  function doTransition(id, to) {
    var D = state.detail;
    var n = findItem(D.items, id);
    if (!n) return;
    if (to === "blocked") {
      /* 阻塞必须写原因（§2.5）：没有原因的"阻塞"在周会上解释不清，
         而"周会上能讲清楚卡在哪"就是这个模块的全部价值。 */
      var d = D.draft || (D.draft = { start: n.plan_start, end: n.plan_finish, progress: num(n.progress) || 0 });
      if (!d.needBlock) { d.needBlock = true; renderDetail(); return; }
      var reason = String(d.block_reason || "").trim();
      if (!reason) { D.saveErr = "阻塞必须填写原因"; renderDetail(); return; }
      return transition(id, to, reason);
    }
    return transition(id, to);
  }

  function transition(id, to, reason) {
    var D = state.detail;
    D.saving = true; D.saveErr = "";
    setStatus({ status: "saving", dirty: true, error: "" });
    renderDetail();
    var body = { to: to };
    if (reason) body.block_reason = reason;
    return request("POST", "/items/" + enc(id) + "/transition/", body).then(function () {
      D.saving = false; D.editing = 0; D.draft = null;
      toast("已推进到「" + (ITEM_STATUS[to] || to) + "」", "ok");
      return openDetail(D.id).then(function () {
        setStatus({ status: "saved", dirty: false, savedAt: new Date() });
      });
    }, function (e) {
      D.saving = false;
      setStatus({ status: "error", dirty: true, error: errText(e) });
      D.saveErr = errText(e);      /* 非法转移（400）的中文原因原样显示 */
      renderDetail();
    });
  }

  function openWoPicker(id) {
    var D = state.detail;
    D.wo.open = true; D.wo.itemId = Number(id); D.wo.rows = []; D.wo.kw = "";
    renderDetail();
    searchWo();                    /* 先给一批默认列表，省掉"必须先打字"这一步 */
  }

  function searchWo() {
    var w = state.detail.wo;
    w.loading = true;
    renderDetail();
    return request("GET", "/work-orders/?kw=" + enc(w.kw || "")).then(function (r) {
      var rows = rowsOf(r) || [];
      w.rows = rows.slice(0, 50);
      w.loading = false;
      renderDetail();
    }, function (e) {
      w.loading = false;
      w.rows = [];
      w.err = errText(e);
      renderDetail();
    });
  }

  function chooseWo(itemId, woId) {
    var D = state.detail;
    /* 同一张工单可被多条任务挂（§2.7 明确允许），但界面上要显形"已被 N 条关联"，
       防重复计划。这里能做到的是：选中的工单若已被本项目的其它任务关联，
       先提示一次（不拦），把决定权留给人。 */
    var n = findItem(D.items, itemId);
    var dup = 0;
    walk(D.items, function (x) {
      var w = x.work_order;
      if (!w) return;
      if (String(w.id || w) === String(woId) && String(x.id) !== String(itemId)) dup++;
    });
    if (dup > 0) toast("该工单已被本项目另外 " + dup + " 条任务关联（仍可保存）", "warn");
    D.wo.open = false;
    return patchItemRows(itemId, { work_order: Number(woId) });
  }

  function syncMilestones() {
    var D = state.detail;
    D.syncing = true;
    renderDetail();
    /* 幂等（§8）：重复点不会生成一堆重复里程碑 —— 所以这里不做"二次确认"。 */
    return request("POST", "/projects/" + D.id + "/sync-milestones/", {}).then(function (r) {
      D.syncing = false;
      var n = r && (num(r.created) != null ? num(r.created) : null);
      toast(n ? ("已生成 " + n + " 条交付里程碑") : "已同步交付里程碑", "ok");
      return openDetail(D.id);
    }, function (e) {
      D.syncing = false;
      toast(errText(e), "err");
      renderDetail();
    });
  }

  function createProject() {
    var c = state.create;
    if (!c.code.trim() || !c.name.trim()) { c.err = "项目编码与名称必填"; renderList(); return; }
    c.saving = true; c.err = "";
    setStatus({ status: "saving", dirty: true, error: "" });
    renderList();
    request("POST", "/projects/", {
      code: c.code.trim(), name: c.name.trim(),
      plan_start: c.start || null, plan_finish: c.end || null, remark: c.remark || ""
    }).then(function (r) {
      c.saving = false; c.open = false;
      c.code = c.name = c.start = c.end = c.remark = "";
      toast("项目已创建", "ok");
      var id = r && (r.id || (r.item && r.item.id));
      if (id) {
        return openDetail(id).then(function () {
          setStatus({ status: "saved", dirty: false, savedAt: new Date() });
        });
      }
      /* 极端情况：后端没返回 id（不可能，但防一手） */
      setStatus({ status: "saved", dirty: false, savedAt: new Date() });
    }, function (e) {
      c.saving = false; c.err = errText(e);
      setStatus({ status: "error", dirty: true, error: errText(e) });
      renderList();
    });
  }

  function createItem() {
    var f = state.itemForm, D = state.detail;
    if (!f.title.trim()) { f.err = "标题必填"; renderDetail(); return; }
    /* 里程碑必须同一天（§2.3 的 CheckConstraint）：
       前端先拦一次是为了少一次往返，但**服务端仍是裁判** —— 
       它给的 400"里程碑不能跨天"会原样显示出来。 */
    if (f.kind === "milestone" && f.start && f.end && f.start !== f.end) {
      f.err = "里程碑不能跨天（零工期）";
      renderDetail();
      return;
    }
    f.saving = true; f.err = "";
    setStatus({ status: "saving", dirty: true, error: "" });
    renderDetail();
    var body = {
      project: D.id, kind: f.kind, title: f.title.trim(),
      parent: f.parent ? Number(f.parent) : null,
      plan_start: f.start || null,
      plan_finish: f.end || f.start || null
    };
    request("POST", "/items/", body).then(function () {
      f.saving = false; f.open = false;
      f.title = f.start = f.end = "";
      toast("已添加", "ok");
      return openDetail(D.id).then(function () {
        setStatus({ status: "saved", dirty: false, savedAt: new Date() });
      });
    }, function (e) {
      f.saving = false; f.err = errText(e);
      setStatus({ status: "error", dirty: true, error: errText(e) });
      renderDetail();
    });
  }

  function toggleLane(id) {
    var G = state.gantt;
    var k = String(id);
    if (G.collapsed[k]) delete G.collapsed[k]; else G.collapsed[k] = 1;
    paintGantt();           /* 折叠只是少画几行：重建一次 DOM 是对的（行结构变了） */
  }

  /* =====================================================================
     二·7 自测入口（性能实测量的是**同一条代码路径**，不是另写一套）
     ===================================================================== */
  function benchDrag(nBars, nLanes, frames) {
    nBars = nBars || 300; nLanes = nLanes || 10; frames = frames || 60;
    var G = state.gantt;
    /* 造数据：先让界面进入甘特页签，再用**真实布局函数**建 DOM。
       不另写一套"简化渲染"，否则测的是别的东西。
       ⚠ 用 showTabOnly 而不是 setTab：setTab 会去打接口，
         而在途响应回来后会把 bench 造的数据覆盖掉（测出来的帧率是另一张图的）。 */
    showTabOnly("gantt");
    var t0 = dayOfToday() - 30;
    var bars = [], lanes = [];
    /* 行数**就是 nLanes**（需求写的是"300 个条、10 个泳道"）。
       组织成"2 个项目行 + (nLanes-2) 个阶段行"：既像真实的两级结构，
       又不会因为"每个阶段配一个项目行"把行数翻倍（那会测成 20 行）。
       条只落在阶段行上（真实数据也是这样）。 */
    var nProj = Math.max(1, Math.min(2, Math.floor(nLanes / 5) || 1));
    var nStage = Math.max(1, nLanes - nProj);
    for (var i = 0; i < nProj; i++) {
      lanes.push({ id: "bench-p" + i, label: "项目 " + (i + 1), kind: "project" });
    }
    for (var k = 0; k < nStage; k++) {
      lanes.push({ id: "bench-l" + k, label: "阶段 " + (k + 1), kind: "stage",
                   parent_id: "bench-p" + (k % nProj) });
    }
    for (var j = 0; j < nBars; j++) {
      var s = t0 + (j % 60);
      bars.push({
        id: "bench-b" + j, item_id: 900000 + j,
        lane_id: "bench-l" + (j % nStage),
        start: dayStr(s), end: dayStr(s + 2 + (j % 7)),
        label: "任务 " + j, status: ["todo", "doing", "blocked", "done"][j % 4],
        kind: "task", overdue_days: j % 11 === 0 ? 3 : 0
      });
    }
    G.from = dayStr(t0); G.to = dayStr(t0 + 120);
    G.lanes = lanes; G.bars = bars; G.group = "stage";
    renderGanttShell();
    paintGantt();
    var buildsBefore = G.stats.builds;
    var nodeCount = document.querySelectorAll("#pmgCanvas [data-pm-bar]").length;

    /* 模拟拖动：直接走 onPointerMove 用的那条 applyDragVisual 路径。 */
    var barEl = document.querySelector("#pmgCanvas [data-pm-bar]");
    var bar = findBar(barEl.getAttribute("data-pm-bar"));
    G.drag = { el: barEl, bar: bar, mode: "move", startX: 0,
               origStart: dayNum(barEl.getAttribute("data-start")),
               origEnd: dayNum(barEl.getAttribute("data-end")),
               origW: barEl.getBoundingClientRect().width, delta: 0, pid: 1 };
    var px = G.scale.pxPerDay;
    var spent = [];
    var done = 0;
    var t0ms = 0;
    return new Promise(function (resolve) {
      function step(ts) {
        if (!t0ms) t0ms = ts;
        var a = performance.now();
        var delta = Math.round((done / frames) * 20) - 10;      /* -10..+10 天来回拖 */
        G.drag.delta = delta;
        applyDragVisual(delta);
        spent.push(performance.now() - a);
        done++;
        if (done < frames) requestAnimationFrame(step);
        else {
          var el = (performance.now() - t0ms);
          var fps = frames / (el / 1000);
          var avg = spent.reduce(function (x, y) { return x + y; }, 0) / spent.length;
          var max = Math.max.apply(null, spent);
          var out = {
            bars: nodeCount, lanes: G.lanes.length, frames: frames,
            wallMs: Math.round(el), fps: Math.round(fps * 10) / 10,
            applyAvgMs: Math.round(avg * 100) / 100,
            applyMaxMs: Math.round(max * 100) / 100,
            domRebuildDuringDrag: G.stats.builds - buildsBefore,   /* 必须是 0 */
            pxPerDay: px
          };
          /* 结果同时写到 DOM 上：Playwright 直接读文本，不用翻 console。
             这也让人在浏览器里手动复测时能看到数（而不是"我记得是 60fps"）。 */
          var node = document.getElementById("pmBenchOut");
          if (node) node.textContent = JSON.stringify(out);
          endDrag(true);
          G.lanes = []; G.bars = []; G.layout = null;
          loadGantt({ scrollToday: false });
          resolve(out);
        }
      }
      requestAnimationFrame(step);
    });
  }

  global.PmPage = {
    mount: mount, unmount: unmount, setTab: setTab,
    benchDrag: benchDrag,
    state: state,
    /* 下面几个导出只为验收脚本能断言"这条路径存在"，不参与业务 */
    _internals: { loadList: loadList, loadGantt: loadGantt, openDetail: openDetail,
                  commitReschedule: commitReschedule, applyDragVisual: applyDragVisual,
                  /* 协作层：验收要看"点发送之后 state 里多了哪条"，
                     而不是只看源码里有没有调用 —— 后者证明不了真的并进去了。 */
                  openCollab: openCollab, sendComment: sendComment,
                  saveRaci: saveRaci, openRaciPicker: openRaciPicker,
                  addDependency: addDependency, sendCommentDraft: function (t) {
                    state.detail.collab.draft = t; return sendComment();
                  } }
  };
})(typeof window !== "undefined" ? window : globalThis);
