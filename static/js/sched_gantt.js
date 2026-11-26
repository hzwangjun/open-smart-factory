/* =====================================================================
   自动排产 · 甘特图布局引擎（纯函数，无 DOM / 无 Alpine 依赖）
   ---------------------------------------------------------------------
   为什么单独一个文件、且只算"几何"不碰 DOM：
     甘特图最容易错的地方不是画，是**坐标换算**（时间→像素、泳道→纵坐标、
     子行堆叠、刻度取整）。这些东西一旦和 DOM 混在一起，就只能靠肉眼截图
     判断对错，改一版要重新看一遍。抽成纯函数后：
       · node 里能直接跑（见 static/sched_gantt.test.js）；
       · 布局错了是"数字不对"，不是"看起来怪"。
     本文件只导出 computeLayout(detail, opts) -> model，
     DOM 由 base.html 里的 Alpine 模板声明式渲染（柱子/泳道/刻度都是 DOM），
     这样键盘可达（tabindex）、tooltip、sticky 表头全部免费，不需要自己实现。

   ## 输入契约（后端 GET /mes/scheduling/runs/<pk>/，由 be-fixes 提供）
     { run:{id,created_at,...},
       ops:[{wo_id,wo_no,step_seq,step_name,machine_id,machine_code,workshop,
             start,end,minutes}],
       machines:[{id,code,name,workshop}],
       range:{start,end}|null, skipped:N }
   ## 两处必须兼容的现实（接口未定稿前自己扛住，不猜）
     1. `start`/`end` 可能是**相对分钟**（现有 ScheduleRun.result 就是，
        实测 {"start":0,"end":48}），也可能是 ISO 绝对时刻。
        判据只看"值本身"：数字 → 相对分钟，用 base_time（缺则 run.created_at）
        当 0 点换算；字符串 → ISO，直接解析。两种都画得出来。
     2. `machines` 可能只含有活的机台，也可能给全量 130 台（大多数没活）。
        → 这里**以 ops 实际出现的机台为准**建泳道（空泳道对现场没用，
          130 条空行会把有活的 3 条挤出屏幕），machines 只用来补机台名与车间。
   ===================================================================== */
(function (global) {
  "use strict";

  /* ---------- 三档固定缩放：像素/分钟 ----------
     取值不是"好看"，是按"1 小时 / 1 天 / 1 周在屏上占多宽"定的：
       hour ≈ 96px/时  → 能看清同一机台相邻两道工序的缝
       day  ≈ 25px/时  → 一屏装下约 2 天（24 小时跨度 1008px）
       week ≈ 5px/时   → 一屏装下约 1 周（7 天 1008px）
     三档之间约 4 倍，滚轮切档时跨度变化明显，不会"切了看不出区别"。

     ## 第四个档 fit（适应宽度）—— 只改"密度系数"，不改模型
     **"时间跨度 × 像素密度 = 轨道宽度"这个模型不动。**
     fit 只输出一个 pxPerMin（= 可用宽 / 总跨度），其余全部照旧走
     `((t1-t0)/MINUTE) * pxPerMin`，一行都没变。
     为什么不把 .sg-track 改成 width:100%（那是修这个 bug 最直觉的做法）：
     百分比会让**同一张计划在窗口变宽时刻度跟着变** —— 1 分钟不再是固定长度，
     用户看到的不是甘特图，是一张会自己变形的画。容器宽度只能参与算系数。

     ## 为什么只有下限、没有上限
     FIT_MIN 取「week 档」的值，是从 ZOOMS 派生的**唯一一个界**，而且是会被
     撞到的那个：计划太长（总跨度 > 可用宽 / 0.10）→ 夹到 0.10 → 横向滚动。
     不上设上限，是因为"过度稀疏"的唯一后果就是**右侧留白** —— 那正是本次
     要修的缺陷（用户报的"图只占 60% 宽"）。为了保留一个等价的坏结果去设上界，
     等于修了一半。
     另外"放大到失真怎么办"这个必然会被问的问题不存在：甘特图的参照物是时间
     刻度，而刻度由 pickStepMs(pxPerMin, MIN_TICK_PX) 自适应 —— 放大时刻度自己
     会变细，所以只会有"右侧空空如也"，不会有"刻度失真"。 */
  var ZOOMS = {
    hour: { key: "hour", label: "小时", pxPerMin: 1.6 },
    day:  { key: "day",  label: "日",   pxPerMin: 0.42 },
    week: { key: "week", label: "周",   pxPerMin: 0.10 },
  };
  /* fit 不进 ZOOMS：它的密度是算出来的，不是一个常数。
     放进 ZOOMS 会让 `ZOOMS[key].pxPerMin` 这种写法在 fit 档拿到 null，
     而 null 会被 Number() 变成 0 → 除以 0 → 整个宽度 NaN（静默白图）。 */
  var FIT_META = { key: "fit", label: "适应" };
  /* 真正的界：fit 出来的密度不许低于 week 档，否则 1px 一根柱子没有意义。 */
  var FIT_MIN = ZOOMS.week.pxPerMin;

  /* 分母保护（**这四个字是这个常数的全部理由，改它之前先读完**）：
     fit 的密度 = 可用宽 / 总跨度(min)。总跨度 → 0 时密度发散到 Infinity。
     这不是理论风险：solve_schedule 的 start/end 是**分钟偏移**，单工序的 run
     完全可能 start === end（接口的 range 由 min(start)/max(end) 算，单条 op 时
     上下界相等）。
     为什么恰好 60 分钟：**语义的，不是视觉的** —— 一张计划至少按小时看。
     取 1 分钟会把 2 分钟的计划放大到 1200px（三个巨大色块，看不出是计划）；
     取 1 天会把 3 小时的计划压成一小条（明明很短却看不清缝隙）。
     60 分钟是"比它更短的计划不构成一张甘特图"的分界。
     ⚠ 这不是审美参数，改它会直接决定极端小数据下的 px/min。 */
  var SPAN_FLOOR_MIN = 60;

  /* 档位顺序（模板照这个顺序出按钮）：fit 在最左，因为它是默认档。 */
  var ZOOM_KEYS = ["fit", "hour", "day", "week"];

  var MINUTE = 60000;
  /* 刻度候选步长（分钟）：15 分 / 30 分 / 1 时 / 2 时 / 3 时 / 6 时 /
     12 时 / 1 天 / 2 天 / 3 天 / 5 天 / 7 天 / 14 天。
     选法见 pickStepMs：**哪个步长在屏上不小于 78px 就用哪个** ——
     刻度密到标签互相压住，比少几个刻度有害得多（远看一片墨点）。 */
  var STEP_CANDIDATES = [15, 30, 60, 120, 180, 360, 720,
                         1440, 2880, 4320, 7200, 10080, 20160];
  var MIN_TICK_PX = 78;

  var WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

  function pad2(n) { return n < 10 ? "0" + n : "" + n; }

  /* 时间格式一律自己拼，不用 toLocaleString：
     后者受浏览器 locale 影响（同一份数据在两台机器上可能一个 24 小时制、
     一个 12 小时制），排产对账时"时间显示不一致"是最难解释的一类问题。 */
  function fmtHM(ms) {
    var d = new Date(ms);
    return pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }
  function fmtMD(ms) {
    var d = new Date(ms);
    return pad2(d.getMonth() + 1) + "-" + pad2(d.getDate());
  }
  function fmtFull(ms) { return fmtMD(ms) + " " + fmtHM(ms); }

  /* 时长：给现场看"多久"，不给"多少分钟"才算完 —— 2880 分钟没人能一眼读出是两天。 */
  function fmtDur(min) {
    var m = Math.max(0, Math.round(Number(min) || 0));
    if (m < 60) return m + "分";
    var h = Math.floor(m / 60), rm = m % 60;
    if (h < 24) return h + "小时" + (rm ? rm + "分" : "");
    var d = Math.floor(h / 24), rh = h % 24;
    return d + "天" + (rh ? rh + "小时" : "");
  }

  /* 值 → 毫秒时间戳。numRel = 数字按"相对分钟"解释（基准 baseMs）。 */
  function toMs(v, baseMs) {
    if (v === null || v === undefined || v === "") return null;
    if (typeof v === "number" && isFinite(v)) return baseMs + v * MINUTE;
    if (typeof v === "string") {
      var s = v.trim();
      if (!s) return null;
      /* 纯数字字符串（"121"）也按相对分钟 —— 有些序列化会走字符串 */
      if (/^-?\d+(\.\d+)?$/.test(s)) return baseMs + Number(s) * MINUTE;
      var t = Date.parse(s);
      return isNaN(t) ? null : t;
    }
    return null;
  }

  function pickStepMs(pxPerMin, minPx) {
    var want = minPx || MIN_TICK_PX;
    for (var i = 0; i < STEP_CANDIDATES.length; i++) {
      if (STEP_CANDIDATES[i] * pxPerMin >= want) return STEP_CANDIDATES[i] * MINUTE;
    }
    return STEP_CANDIDATES[STEP_CANDIDATES.length - 1] * MINUTE;
  }

  /* 刻度标签：**两行**。上一行日期、下一行时间/星期。
    为什么两行而不是一行 "MM-DD HH:mm"：一行 11 个字在 78px 的刻度间距里
     一定被挤断；两行各占一半宽度，字号还能保持 11px（大屏远看的下限）。
     日期只在"换天的那一格"写 —— 每格都写日期等于把 80% 的像素花在重复信息上。 */
  function tickLabel(ms, stepMs, prevMs) {
    var d = new Date(ms);
    var dayStart = new Date(ms); dayStart.setHours(0, 0, 0, 0);
    var prevDay = prevMs == null ? null : (function () {
      var p = new Date(prevMs); p.setHours(0, 0, 0, 0); return p.getTime();
    })();
    var isNewDay = prevDay === null || prevDay !== dayStart.getTime();
    if (stepMs >= 1440 * MINUTE) {
      /* 日/周档：上行日期，下行星期几（现场排班是按星期说话的） */
      return { label: fmtMD(ms), sub: WEEKDAYS[d.getDay()], newDay: isNewDay };
    }
    /* 小时档：上行日期（换天时才显），下行时间 */
    return { label: isNewDay ? fmtMD(ms) : "", sub: fmtHM(ms), newDay: isNewDay };
  }

  /* 工单号在柱子里的短形态。
     完整 "WO-20261019-0003" 17 个字符 ≈ 95px，小时档一根 48 分钟的柱子
     只有 77px，装不下。取**后 9 位**（"1019-0003" 含日期与流水号），
     前缀省略号提示"被截了"。柱子够宽时用 CSS 走"完整两行"（见模板）。 */
  function shortWo(no) {
    var s = String(no || "");
    if (s.length <= 11) return s;
    return "…" + s.slice(-9);
  }

  /* 中等宽度柱子（64~132px）用**不带省略号**的后 9 位（"1019-0003"）：
     实测 78px 宽的柱子里 "…1019-0003" 会被截成 "…1019-00…"，
     中间那个省略号让"哪张工单"完全不可读；去掉前导省略号刚好放得下。
     再短（后 8 位 "019-0003"）会把年份/月份切掉，反而更像另一个单号。
     完整单号在 tooltip 与 aria-label 里。 */
  function midWo(no) {
    var s = String(no || "");
    return s.length > 9 ? s.slice(-9) : s;
  }

  /* =====================================================================
     主函数
     opts:
       zoom       "fit"|"hour"|"day"|"week"  （默认 fit：按可用宽反算密度）
       availableW number  轨道可用的像素宽 = 滚动容器 clientWidth - 泳道头宽
                          （**只有 fit 档用它**；三档固定档位传什么都无所谓）
       now        Date|ms  当前时刻（画"现在"竖线，默认 Date.now()）
       labels     { workshopCode: "制布车间" }  车间中文名（来自 choices.workshops）
       dueByWo    { woId: isoOrMs }            工单交期（判超期用，可缺）
       showLinks  bool                         是否生成依赖线（默认 true）
       rowH/barH/gutter/axisH                  尺寸覆盖（测试与"纵向撑满"用）
     ===================================================================== */
  function computeLayout(detail, opts) {
    opts = opts || {};
    var zoomKey = (opts.zoom === "fit" || ZOOMS[opts.zoom]) ? opts.zoom : "fit";
    /* pxPerMin = 0 在这里表示"还没算"（fit 档要等 rawT0/rawT1 出来才反算，
       见第 6 步）。固定档位直接给值，行为与改版前**一个字都没变**。 */
    var pxPerMin = Number(opts.pxPerMin) > 0 ? Number(opts.pxPerMin)
               : (zoomKey === "fit" ? 0 : ZOOMS[zoomKey].pxPerMin);
    var availableW = Number(opts.availableW) > 0 ? Number(opts.availableW) : 0;
    var rowH = opts.rowH || 40;          /* 一个子行的高度（含上下留白） */
    var barH = opts.barH || 26;          /* 柱子本体高度 */
    var gutter = opts.gutter || 176;     /* 左侧泳道头宽度 */
    var axisH = opts.axisH || 48;        /* 顶部时间轴高度 */
    var labels = opts.labels || {};
    var dueByWo = opts.dueByWo || {};
    var showLinks = opts.showLinks !== false;
    var nowMs = opts.now instanceof Date ? opts.now.getTime()
              : (typeof opts.now === "number" ? opts.now : Date.now());

    var out = {
      zoom: zoomKey,
      zoomLabel: zoomKey === "fit" ? FIT_META.label : ZOOMS[zoomKey].label,
      pxPerMin: pxPerMin,
      rowH: rowH, barH: barH, gutter: gutter, axisH: axisH,
      t0: 0, t1: 0, stepMs: 0, width: 0, height: 0, axisSpanMin: 0,
      lanes: [], ticks: [], links: [], nowX: null, nowInRange: false,
      empty: true, emptyReason: "", timeMode: "absolute", baseMs: 0,
      stats: null,
      /* fit 档的"为什么是这个密度"——全部是给人看的数字，不是内部状态。
         报实测时要能一眼说清"总跨度多少分钟、反算出多少 px/min、被哪个界夹到"。 */
      fit: zoomKey === "fit" ? {
        availableW: availableW, spanMin: 0, pxPerMin: 0,
        clamped: "",          /* "" | "min" */
        fillRatio: 0,         /* 轨道宽 / 可用宽 */
      } : null,
    };

    var rawOps = (detail && detail.ops) || [];
    if (!rawOps.length) {
      out.emptyReason = "no-ops";     /* 有 run 但排出来 0 道工序 */
      return out;
    }
    var run = (detail && detail.run) || {};
    var baseMs = toMs(detail && detail.base_time, 0);
    if (baseMs == null) baseMs = toMs(run.created_at, 0);
    if (baseMs == null) baseMs = Date.now();
    out.baseMs = baseMs;

    /* ---------- 1. 归一化：统一成绝对毫秒 ----------
       ⚠ 时间口径（与后端 be-fixes 对齐过，别自作聪明改）：
         ops[].start / end 是**相对求解时刻的分钟偏移**（"690" 不是 690 毫秒，
         也不是时间），绝对时刻用 ops[].start_at / end_at。
       所以：**优先用 start_at/end_at**（后端算好的绝对时刻，无歧义），
       缺失时退回 start/end + base_time（POST /run 的响应只有后者）。
       两条路结果相同（start_at 就是 base_time + start 分钟），但优先用后端给的，
       是因为 base_time 是**重建**出来的（= run.created_at - solve_ms），
       误差上限是求解耗时；能不用重建值就不用。 */
    var ops = [];
    for (var i = 0; i < rawOps.length; i++) {
      var o = rawOps[i] || {};
      var s = toMs(o.start_at, 0);
      if (s == null) s = toMs(o.start, baseMs);
      var e = toMs(o.end_at, 0);
      if (e == null) e = toMs(o.end, baseMs);
      var mins = Number(o.minutes);
      if (s == null) continue;                        /* 没有开始时间画不了，跳过 */
      if (e == null || e < s) {
        e = s + (isFinite(mins) && mins > 0 ? mins * MINUTE : 0);
      }
      /* 时长以**两个端点为准**：minutes 是派生量（后端也这么算），
         万一历史数据里 minutes 与 end-start 不一致，画出来会"柱子左端对、
         宽度不对"，那是最难查的一类错。端点 > 派生量。 */
      mins = e > s ? (e - s) / MINUTE : 0;
      ops.push({
        idx: ops.length,
        wo_id: o.wo_id, wo_no: o.wo_no || "", woShort: shortWo(o.wo_no),
        woMid: midWo(o.wo_no),
        step_seq: Number(o.step_seq) || 0,
        step_name: o.step_name || "",
        machine_id: o.machine_id, machine_code: o.machine_code || "",
        workshop: o.workshop || "",
        minutes: mins, startMs: s, endMs: e,
        overdue: false, conflict: false,
        left: 0, width: 0, top: 0, y: 0, subRow: 0,
      });
    }
    if (!ops.length) { out.emptyReason = "no-times"; return out; }

    /* ---------- 2. 泳道：以 ops 实际用到的机台为准 ---------- */
    var machineMeta = {};
    ((detail && detail.machines) || []).forEach(function (m) {
      if (m && m.id != null) machineMeta[m.id] = m;
    });
    var laneMap = {};
    var laneOrder = [];
    ops.forEach(function (op) {
      var key = String(op.machine_id != null ? op.machine_id : ("code:" + op.machine_code));
      var lane = laneMap[key];
      if (!lane) {
        var meta = machineMeta[op.machine_id] || {};
        lane = laneMap[key] = {
          key: key, id: op.machine_id,
          code: meta.code || op.machine_code || "未指定机台",
          name: meta.name || "",
          workshop: meta.workshop || op.workshop || "",
          ops: [], rows: 1, top: 0, height: 0,
        };
        laneOrder.push(lane);
      }
      lane.ops.push(op);
    });

    /* 泳道排序：先车间（同一车间的机台要挨着，现场是按车间站位的），
       再机台编码。车间之间的顺序取 labels 的定义顺序不可靠，
       所以按**编码字典序**（bag < blown < coating < fabric < print），
       稳定且不依赖后端下发顺序 —— 换一次排产泳道顺序不会乱跳。 */
    laneOrder.sort(function (a, b) {
      if (a.workshop !== b.workshop) return a.workshop < b.workshop ? -1 : 1;
      return a.code < b.code ? -1 : (a.code > b.code ? 1 : 0);
    });

    /* 车间色：同一车间的所有机台共用一个色相（图例里只出现一次），
       色相从车间编码稳定散列出来，不写死字典 —— 车间是字典表，
       以后加一个"复合车间"不该要求同时改前端。 */
    var wsSeen = [];
    laneOrder.forEach(function (l) {
      if (wsSeen.indexOf(l.workshop) < 0) wsSeen.push(l.workshop);
    });
    laneOrder.forEach(function (l) {
      l.workshopLabel = labels[l.workshop] || l.workshop || "未分车间";
      l.workshopIndex = wsSeen.indexOf(l.workshop);
      /* 车间色只用**类名**给（.sg-c0…），不在 JS 里拼颜色 ——
         颜色必须跟着 html.dark 与 design token 走，一旦这里是内联色值，
         深色模式下就会有一批"看不见的柱子"，而代码里查不出原因。 */
      l.colorClass = "sg-c" + (l.workshopIndex % 6);
      l.ops.sort(function (a, b) {
        if (a.startMs !== b.startMs) return a.startMs - b.startMs;
        if (a.wo_no !== b.wo_no) return a.wo_no < b.wo_no ? -1 : 1;
        return a.step_seq - b.step_seq;
      });
      /* ---------- 3. 子行堆叠（同一机台时间重叠时不许叠在一根线上） ----------
         正常排产同一机台不会重叠（求解器约束就是不重叠），但数据可能来自
         历史快照 / 手工改过的记录 / 求解器超时后的部分解。重叠时若硬叠在
         一行，后画的柱子会盖住先画的 —— 用户看到"少了一道工序"，且无任何提示。
         这里按"最早可用子行"贪心分配：重叠的工序换到下一子行。 */
      var rowEnd = [];
      l.ops.forEach(function (op) {
        var r = 0;
        while (rowEnd[r] !== undefined && rowEnd[r] > op.startMs) r++;
        op.subRow = r;
        rowEnd[r] = op.endMs;
      });
      l.rows = Math.max(1, rowEnd.length);
    });

    /* ---------- 4. 冲突：同机台时间重叠 ---------- */
    var conflictCount = 0;
    laneOrder.forEach(function (l) {
      for (var a = 0; a < l.ops.length; a++) {
        for (var b = a + 1; b < l.ops.length; b++) {
          var A = l.ops[a], B = l.ops[b];
          if (B.startMs >= A.endMs) break;   /* 已按开始时间排序，后面不会更早 */
          if (A.startMs < B.endMs) {
            if (!A.conflict) { A.conflict = true; conflictCount++; }
            if (!B.conflict) { B.conflict = true; conflictCount++; }
          }
        }
      }
    });

    /* ---------- 5. 超期：本工序结束晚于工单交期 ----------
       判据只用**后端给得出来的事实**：工期（ops.end）+ 交期（readiness 的
       delivery_date）。不用 plan_end —— 那是"计划完工"，拿它当基准等于
       "和计划比计划"，永远不超期。判据拿不到交期时**不标**超期，
       不猜（宁可少一个红标，也不要一个假的）。 */
    var overdueCount = 0;
    ops.forEach(function (op) {
      var due = toMs(dueByWo[String(op.wo_id)], 0);
      if (due != null && op.endMs > due) { op.overdue = true; overdueCount++; }
    });

    /* ---------- 6. 时间范围 + 刻度 ----------
       把 t0 向下取整到步长、t1 向上取整到步长：刻度标签才能落在整点/整日上。
       不取整的结果是刻度出现 "09:37 / 10:37" 这种数，看的人得自己换算。 */
    var rawT0 = Infinity, rawT1 = -Infinity;
    ops.forEach(function (op) {
      if (op.startMs < rawT0) rawT0 = op.startMs;
      if (op.endMs > rawT1) rawT1 = op.endMs;
    });
    var rawSpanMin = (rawT1 - rawT0) / MINUTE;
    /* fit 档的右边界：跨度不足 SPAN_FLOOR_MIN 时，把**轴**拉到 1 小时（补在右端）。
       ---------------------------------------------------------------------
       ⚠ 这条修的是一个很容易再犯的错，写成条文放在这里：
       **任何保护性夹取，都要检查它夹的是不是"被显示的那把尺子"。
         只夹分母的话，保护动作本身会变成新的失真源。**
       反面例子（第一版就是这个）：密度用 `availW / max(实际跨度, 60)` 算出来，
       但轴仍按实际跨度画 → 20 分钟的计划：密度 = 可用宽/60，轨道宽 =
       20 × 密度 = 可用宽/3，**右边 2/3 空白** —— 用户报的"没铺满"换了个原因
       又出现了，而且只在跨度 < 60 分钟时才现身，正常跨度的用例全绿。
       正确的顺序是「先定轴长 → 轴长决定密度 → 密度决定刻度」。
       为什么补在右端而不是居中：居中的话任务浮在中间、两边各一片空白，
       读起来像"没对齐"；补在右端读起来是"这之后暂时没有活"——**诚实的空白**。
       手动三档完全不受影响（rangeEnd === rawT1）。 */
    var rangeEnd = (zoomKey === "fit")
      ? Math.max(rawT1, rawT0 + SPAN_FLOOR_MIN * MINUTE) : rawT1;

    /* fit 档：pxPerMin = 可用宽 / 时间跨度。
       但 t0/t1 要向下/向上取整到刻度步长，取整后跨度会变 —— 而步长又由 pxPerMin
       决定（步长 × 密度 ≥ 78px）。这是个互锁：密度→步长→跨度→密度。
       解法是**迭代到不动点**（最多 4 轮，实测 2 轮收敛）：第 1 轮用原始跨度算
       密度，之后每轮用"取整后的跨度"重算。收敛后 width ≈ 可用宽，不多不少。
       只迭代一次的后果：跨度 7 小时时 t1 向上取整到 8 小时 → 轨道比可用宽多
       1/7 ≈ 14% → 右边多出一条横向滚动条，用户看着还是"没适配"。 */
    if (zoomKey === "fit") {
      var spanFloor = Math.max(rawSpanMin, SPAN_FLOOR_MIN);
      var availW = availableW > 0 ? availableW : 800;
      var pxTry = availW / spanFloor;
      for (var it = 0; it < 4; it++) {
        pxTry = Math.max(pxTry, FIT_MIN);                 /* 唯一的界，见 FIT_MIN */
        var stepTry = pickStepMs(pxTry, MIN_TICK_PX);
        var b0 = Math.floor(rawT0 / stepTry) * stepTry;
        var b1 = Math.ceil(rangeEnd / stepTry) * stepTry;
        if (b1 <= b0) b1 = b0 + stepTry;
        var nextPx = Math.max(availW / Math.max((b1 - b0) / MINUTE, SPAN_FLOOR_MIN),
                              FIT_MIN);
        if (Math.abs(nextPx - pxTry) < 0.001) break;
        pxTry = nextPx;
      }
      pxPerMin = pxTry;
      out.pxPerMin = pxTry;
      out.fit.spanMin = Math.round(rawSpanMin);
      out.fit.pxPerMin = Math.round(pxTry * 1000) / 1000;
      out.fit.clamped = (availW / spanFloor) < FIT_MIN ? "min" : "";
    }

    var stepMs = pickStepMs(pxPerMin, MIN_TICK_PX);
    var t0 = Math.floor(rawT0 / stepMs) * stepMs;
    var t1 = Math.ceil(rangeEnd / stepMs) * stepMs;
    if (t1 <= t0) t1 = t0 + stepMs;
    /* 轴上实际表示的跨度（对齐到刻度后）。与 rawSpanMin 只在**跨度 < 1 小时**
       时不等 —— 而那个不等正是 SPAN_FLOOR_MIN 存在的理由，所以必须报出来：
       只报一个数的话，"轴被拉长了"这件事在数据里查不出来，只能靠看截图。 */
    out.axisSpanMin = Math.round((t1 - t0) / MINUTE);
    if (out.fit) out.fit.axisSpanMin = out.axisSpanMin;

    var width = Math.max(120, ((t1 - t0) / MINUTE) * pxPerMin);
    if (out.fit) {
      out.fit.fillRatio = out.fit.availableW > 0
        ? Math.round(width / out.fit.availableW * 1000) / 1000 : 0;
    }
    var ticks = [];
    for (var t = t0, guard = 0; t <= t1 + 1 && guard < 400; t += stepMs, guard++) {
      var prev = ticks.length ? ticks[ticks.length - 1].ms : null;
      var lab = tickLabel(t, stepMs, prev);
      ticks.push({
        ms: t, x: Math.round(((t - t0) / MINUTE) * pxPerMin * 100) / 100,
        label: lab.label, sub: lab.sub, newDay: lab.newDay,
        isNow: false,
      });
    }

    /* ---------- 7. 几何：泳道纵坐标 + 柱子矩形 ---------- */
    var top = 0;
    laneOrder.forEach(function (l) {
      l.top = top;
      l.height = l.rows * rowH;
      top += l.height;
      l.ops.forEach(function (op) {
        op.left = Math.round(((op.startMs - t0) / MINUTE) * pxPerMin * 100) / 100;
        op.width = Math.max(2, Math.round(op.minutes * pxPerMin * 100) / 100);
        op.top = l.top + op.subRow * rowH + Math.round((rowH - barH) / 2);
        op.y = l.top + op.subRow * rowH + rowH / 2;
        /* 展示用文案在这里一次算好，模板只做 x-text。
           为什么不让模板里调 fmtFull(op.startMs)：Alpine 表达式每次求值都会
           重算一遍，100 根柱子 × 3 个字段 = 300 次 Date 构造 + 字符串拼接，
           而且每帧都会重来（悬停时 tip 变化会触发整块重算）。 */
        op.startText = fmtFull(op.startMs);
        op.endText = fmtFull(op.endMs);
        op.durText = fmtDur(op.minutes);
        /* 柱子里的字放不放得下：宽 < 64px 时把字挪到柱子右侧（见模板 .sg-bar-tag），
           否则字被裁成两三个字符，比不显示更误导。 */
        op.narrow = op.width < 64;
        op.mid = op.width >= 64 && op.width < 132;
        /* 类名在引擎里拼成一个字符串，**不交给模板的 :class 数组**。
           实测踩到：Alpine 的 :class 对"数组里放对象"的写法在这个版本里会把对象
           直接 String() 掉，DOM 上得到 `class="sg-bar sg-c0 [object Object]"` ——
           于是 is-conflict / is-overdue 两个状态类根本没加上，
           界面看起来"一切正常"、只是冲突与超期**没有任何视觉区分**。
           这种 bug 靠截图永远看不出来，只能靠断言 data 属性与计算样式。 */
        op.cls = [l.colorClass,
                  op.narrow ? "is-narrow" : "",
                  op.mid ? "is-mid" : "",
                  op.conflict ? "is-conflict" : "",
                  op.overdue ? "is-overdue" : ""].filter(Boolean).join(" ");
        /* 入场动画的序号上限 28：不封顶的话 100 根柱子每根 +8ms 就是 800ms，
           超出"不做作"的阈值（客户要求动效要有节制）。封顶后总时长 ≤ 224+260ms。 */
        op.animIdx = Math.min(op.idx, 28);
      });
    });

    /* ---------- 8. 依赖线：同一工单相邻工序 ----------
       为什么不连"跨工单"的线：机器抢占关系不是工序依赖，
       画出来就是蜘蛛网，且用户会以为那是"必须等"的约束。 */
    var links = [];
    if (showLinks) {
      var byWo = {};
      ops.forEach(function (op) {
        var k = String(op.wo_id != null ? op.wo_id : op.wo_no);
        (byWo[k] = byWo[k] || []).push(op);
      });
      Object.keys(byWo).forEach(function (k) {
        var arr = byWo[k].slice().sort(function (a, b) {
          if (a.step_seq !== b.step_seq) return a.step_seq - b.step_seq;
          return a.startMs - b.startMs;
        });
        for (var n = 1; n < arr.length; n++) {
          var f = arr[n - 1], s2 = arr[n];
          var x1 = f.left + f.width, y1 = f.y;
          var x2 = s2.left, y2 = s2.y;
          var back = x2 < x1 + 2;          /* 后道工序排在前道结束之前（数据异常） */
          var d;
          if (!back) {
            var mid = x1 + Math.max(6, Math.min(18, (x2 - x1) / 2));
            d = "M" + x1 + "," + y1 + " H" + mid + " V" + y2 + " H" + (x2 - 5);
          } else {
            /* 回头路：从柱子右侧绕出去，免得压在两根柱子上 */
            d = "M" + x1 + "," + y1 + " H" + (x1 + 8) + " V" + (y2 + (y2 > y1 ? -10 : 10)) +
                " H" + (x2 - 10) + " V" + y2 + " H" + (x2 - 5);
          }
          links.push({
            wo_no: f.wo_no, from: f.idx, to: s2.idx,
            x1: x1, y1: y1, x2: x2, y2: y2, d: d, bad: back,
          });
        }
      });
    }

    /* ---------- 9. 现在竖线 ---------- */
    var nowX = ((nowMs - t0) / MINUTE) * pxPerMin;
    var inRange = nowX >= 0 && nowX <= width;
    out.nowX = inRange ? Math.round(nowX * 100) / 100 : null;
    out.nowInRange = inRange;
    /* "现在"的具体时刻放在统计条里，不贴在竖线上：
       贴在线上的小标签会正好压住那一刻的刻度文字（实测把「10-21」盖掉了），
       而且它只写"现在"两个字、不给时间 —— 对账时看的人还是要问"现在几点"。
       线本身只留一个顶部小箭头，不承担文字。 */
    out.nowText = fmtHM(nowMs);

    /* ---------- 10. 统计（统计条用，都是"一眼要的量级"） ---------- */
    var woSet = {}, longest = null;
    ops.forEach(function (op) {
      woSet[String(op.wo_id != null ? op.wo_id : op.wo_no)] = true;
      if (!longest || op.minutes > longest.minutes) longest = op;
    });
    out.stats = {
      lanes: laneOrder.length,
      ops: ops.length,
      workorders: Object.keys(woSet).length,
      workshops: wsSeen.length,
      spanMs: rawT1 - rawT0,
      spanText: fmtDur((rawT1 - rawT0) / MINUTE),
      longest: longest ? {
        minutes: Math.round(longest.minutes),
        text: fmtDur(longest.minutes),
        wo_no: longest.wo_no, step_name: longest.step_name,
        machine_code: longest.machine_code,
      } : null,
      overdue: overdueCount,
      conflict: conflictCount,
      skipped: (detail && detail.skipped) || 0,
      rangeStart: fmtFull(rawT0),
      rangeEnd: fmtFull(rawT1),
    };

    out.lanes = laneOrder;
    out.ticks = ticks;
    out.links = links;
    /* 图例：只列**本屏实际出现的车间**，不列全厂车间。
       列全厂会让图例里一半颜色在图上找不到对应柱子，用户会去找"那根柱子去哪了"。 */
    out.legend = wsSeen.map(function (w, i) {
      return { key: w, label: labels[w] || w || "未分车间",
               cls: "sg-c" + (i % 6) };
    });
    out.t0 = t0;
    out.t1 = t1;
    out.stepMs = stepMs;
    out.width = width;
    out.height = top;
    out.empty = false;
    out.timeMode = "absolute";
    return out;
  }

  var api = {
    ZOOMS: ZOOMS, ZOOM_KEYS: ZOOM_KEYS, FIT_META: FIT_META,
    FIT_MIN: FIT_MIN, SPAN_FLOOR_MIN: SPAN_FLOOR_MIN,
    computeLayout: computeLayout,
    fmtHM: fmtHM, fmtMD: fmtMD, fmtFull: fmtFull, fmtDur: fmtDur,
    shortWo: shortWo, toMs: toMs, pickStepMs: pickStepMs, tickLabel: tickLabel,
  };
  if (typeof module === "object" && module.exports) module.exports = api;
  global.SchedGantt = api;
})(typeof window !== "undefined" ? window : globalThis);
