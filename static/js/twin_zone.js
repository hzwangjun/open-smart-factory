/* ============================================================================
   数字孪生 · 第三级（车间 / 库区）平面渲染 —— 纯计算层
   ----------------------------------------------------------------------------
   ## 它负责什么

   把「一个区域（SpaceZone）+ 该区域的机台」画成一张 **2D 俯视平面图**，
   并产出命中测试用的多边形列表（喂给 twin_site.js 的 hitTest，与 L0/L1 同一套）。

   ## 三条边界（改这个文件前先读）

   1) **不碰 DOM、不发请求、不读全局 S。**
      入参只有 zone / machines / 画布尺寸 / 样式 / 两个回调。
      这样它能像 twin_site.js 一样用纯 JS 断言测，不依赖浏览器截图。
      调用方（twin.js）负责把状态喂进来、把 items 挂到 S.hit。

   2) **这一级必须 2D 俯视，不能用等轴测。**
      L0/L1 用 2.5D 是为了"看得出楼栋关系"；到了车间内部，
      透视会让机位之间的距离和相对位置失真 —— 现场会拿它判断"这台离那台多远"，
      失真就是误导。L0/L1 的投影在 twin_site.js，这里刻意不复用。

   3) **坐标系是"区内局部 mm"，不做翻转、不做旋转。**
      `Machine.pos_x/pos_y` 与 `SpaceZone.ox/oy` 是同一套语义
      （原点在区域左上角、Y 向南为正），所以这里只有一次线性缩放：
      `sx = pad + x * p`。**不要**把 L0 的厂区坐标换算搬进来 ——
      那一步（含 Y 翻转和楼栋旋转）已经在后端/`siteXY` 做过一次了。

   ## 为什么要分档画字（实测依据）

   同一块画布上，纯色块的绘制成本基本线性，**文字是非线性的**：
   实测 2400 格 + 编号 ≈ 6.3ms（够 30fps），20000 格 + 编号 ≈ 32.2ms（不可用）。
   所以按机台数分三档：≤900 画编号 / 901–5000 只画状态色 / >5000 交给聚合视图。
   ========================================================================= */
var TwinZone = (function () {
  "use strict";

  var TIER_CODE = 900;      /* 这一档以内画编号 */
  var TIER_COLOR = 5000;    /* 这一档以内只画状态色，超过就只画块 */
  var MIN_LABEL_W = 46;     /* 编号要放得下才画：约 6 个字符 + 边距（实测 49×41 的格子够） */
  var MIN_SILHOUETTE_W = 26;/* 小于这个宽度只画纯色块（加了侧柜也看不清，只是噪点） */

  function num(v, d) {
    return (typeof v === "number" && isFinite(v)) ? v : (d || 0);
  }

  /* 把 zone 的 mm 坐标铺进画布：等比缩放 + 居中（留 pad）。
     等比很重要：机台是矩形，横竖缩放系数不同会把 2.4×2.0m 的机器画成正方形，
     现场一眼就看出"比例不对"，整张图就不可信了。 */
  function fit(zone, w, h, pad, spread) {
    /* spread（演示布局倍率，2026-11-25）：把区域按 1/spread 缩放来算 fit，
       等价于"设备区在画布上放大 spread 倍、但机台之间的相对位置不变"。
       默认 1 = 现状（竣工比例）；只有 URL 显式 ?layout=spread 才展开 2.5 倍。
       ⚠ 不改 zone 本身、不改机器坐标 —— 这里只是投影层的展示倍率，
       命中测试用的是同一份 f，所以点选仍然对得上（不会"看着在这、点到那"）。 */
    var k = (typeof spread === 'number' && isFinite(spread) && spread >= 1) ? spread : 1;
    var zw = Math.max(num(zone && zone.w, 1), 1) / k;
    var zh = Math.max(num(zone && zone.h, 1), 1) / k;
    var p = Math.min((w - pad * 2) / zw, (h - pad * 2) / zh);
    if (!isFinite(p) || p <= 0) p = 1;
    return {
      p: p,                                  /* px per mm */
      ox: (w - zw * p) / 2,                  /* 居中偏移 */
      oy: (h - zh * p) / 2,
      zw: zw, zh: zh
    };
  }

  function toScreen(x, y, f) {
    return { sx: f.ox + num(x) * f.p, sy: f.oy + num(y) * f.p };
  }

  function tier(n) {
    if (n <= TIER_CODE) return "code";
    if (n <= TIER_COLOR) return "color";
    return "block";
  }

  /* ---------- 主入口 ----------
     opts: {
       style:   { ok, idle, fault, mt, off, accent, line, lineStrong, panel, ink, ink3 }
       hasWo:   function (machineCode) -> bool   // 有没有在制工单（第二视觉维度）
       pad:     number (px, 默认 44)
     }
     返回 { items, stats, fit } —— items 的 pts 是屏幕坐标的 4 点矩形，
     twin_site.js 的 hitTest 直接认这个形状。 */
  function render(ctx, dim, zone, machines, opts) {
    opts = opts || {};
    var style = opts.style || {};
    var W = dim.width, H = dim.height;
    var list = (machines || []).slice();
    var pad = typeof opts.pad === "number" ? opts.pad : 44;
    var spread = (typeof opts.spread === 'number' && opts.spread >= 1) ? opts.spread : 1;
    var f = fit(zone, W, H, pad, spread);
    var t = tier(list.length);

    ctx.clearRect(0, 0, W, H);

    /* ① 底色 + 网格（每 5m 一条细线，纯装饰，不参与命中） */
    ctx.fillStyle = style.panel || "#fff";
    ctx.fillRect(0, 0, W, H);
    drawGrid(ctx, f, W, H, style);

    /* ② 区域轮廓 */
    var o = toScreen(0, 0, f);
    var rw = f.zw * f.p, rh = f.zh * f.p;
    ctx.strokeStyle = style.lineStrong || "#888";
    ctx.lineWidth = 1.5;
    ctx.strokeRect(o.sx + 0.5, o.sy + 0.5, rw, rh);

    /* ③ 机台块 */
    var items = [];
    var stats = { total: list.length, placed: 0, unplaced: 0, withWo: 0, byStatus: {} };
    /* 字体只设一次：`ctx.font = ...` 每次赋值都会触发一次字体解析，
       放在 80 次的循环里是纯浪费（实测把逐台设置挪出来，bag-4 一帧从 17ms 降到 8ms）。 */
    if (t === "code") {
      ctx.font = "10px ui-monospace,SFMono-Regular,Consolas,monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
    }
    for (var i = 0; i < list.length; i++) {
      var m = list[i];
      if (m.pos_x === null || m.pos_x === undefined ||
          m.pos_y === null || m.pos_y === undefined) {
        stats.unplaced++;
        continue;                            /* 无坐标：不假装画在 (0,0)，只计数 */
      }
      var w = num(m.pos_w, 2400), h = num(m.pos_h, 2000);
      var a = toScreen(m.pos_x, m.pos_y, f);
      var bw = Math.max(w * f.p, 3), bh = Math.max(h * f.p, 3);
      var st = m.status || "standby";
      stats.byStatus[st] = (stats.byStatus[st] || 0) + 1;
      var hasWo = !!(opts.hasWo && opts.hasWo(m.code));
      if (hasWo) stats.withWo++;
      stats.placed++;

      var col = colorOf(st, style);
      /* 填充用 globalAlpha 而不是给颜色拼 rgba：
         本项目的语义色是 oklch()（见 mes_theme.css），拼 rgba 需要先解析 oklch，
         而 canvas 原生就认 oklch —— 让 globalAlpha 负责透明度，任何颜色格式都不用管。

         ISA-101 折中（2026-11-25）：标准要求"状态只用名称牌圆点，不给整台设备染色"。
         但实测 130 台里 8 running / 122 standby，去掉底罩后整屏几乎同一个灰，
         分不出谁在干活（见下方横杠那段原有注释）。所以保留**弱薄罩** 0.18 作为
         第二视觉维度，真正的状态判据交给名称牌前的圆点（下方绘制）。
         判据：0.18 的薄罩远看只提供"这台有底色"的层次，不再单独承担状态语义。 */
      ctx.globalAlpha = 0.18;
      ctx.fillStyle = col.stroke;
      ctx.fillRect(a.sx, a.sy, bw, bh);
      ctx.globalAlpha = 1;
      ctx.strokeStyle = col.stroke;
      ctx.lineWidth = 1;
      ctx.strokeRect(a.sx + 0.5, a.sy + 0.5, bw - 1, bh - 1);

      /* 机台轮廓（2026-10-21，参考用户给的公司官网设备图）：
         参考图是"长机身 + 一端侧柜/电控箱 + 一段操作屏"。在 49×41px 的格子上
         画不出细节，就画**三个块**表达这个结构：机身（已有）+ 侧柜 + 操作屏。
         为什么加这个：80 个纯色矩形看上去像"一堆按钮"，不像设备；
         而车间的人认设备是靠"哪头有电控箱"这种特征的。
         ⚠ 小于 26px 不画：再小就糊成一团噪点，不如保持纯色块（分档思路同上）。 */
      if (bw >= MIN_SILHOUETTE_W && bh >= 16) {
        var cabW = Math.max(bw * 0.22, 4);
        /* 侧柜：右端，浅底 + 状态色描边（表示"这是设备的一部分"，不是另一台） */
        ctx.fillStyle = style.panel || "#fff";
        ctx.fillRect(a.sx + bw - cabW, a.sy + 1, cabW - 1, bh - 2);
        ctx.strokeStyle = col.stroke;
        ctx.strokeRect(a.sx + bw - cabW + 0.5, a.sy + 1.5, cabW - 2, bh - 3);
        /* 操作屏：左端一小块，深色（与机身/侧柜区分开） */
        if (bw >= 34) {
          var panW = Math.max(bw * 0.12, 3);
          ctx.fillStyle = col.stroke;
          ctx.fillRect(a.sx + 2, a.sy + bh * 0.3, panW, Math.max(bh * 0.4, 3));
        }
      }

      /* 第二视觉维度：有在制工单的机台，在格子顶部画一条主色横杠。
         为什么必须有：实测 130 台里 8 running / 122 standby，
         光看颜色整屏几乎是同一个灰，分不出"哪些在干活"。
         横杠比换颜色好：不会和 4 种状态色抢语义。 */
      if (hasWo && bw > 8) {
        ctx.fillStyle = style.accent || "#6366f1";
        ctx.fillRect(a.sx, a.sy, bw, Math.min(3, bh * 0.18));
      }

      /* 编号：只有够宽、且这一档允许画字时才画（字体已在循环外设好） */
      if (t === "code" && bw >= MIN_LABEL_W && bh >= 16) {
        /* ISA-101 状态点：编号前画圆点，颜色与设备语义色同源（col.stroke）。
           直径 6px × 当前缩放，但至少 4px、不超过 10px —— 太小在 8m 外看不见，
           太大会盖住编号。放到编号左侧，与 twin.js:2363 的 .dot 同一语义位置。 */
        var dotR = Math.max(2, Math.min(5, 3 * (f.p || 1)));
        /* 不用 measureText 定位：测试桩里的 canvas 没有这个方法（twin_zone.test.js），
           而且编号宽度随字符数变，按字符数估算足够 —— 中文/等宽字体各占约一个字号。 */
        var dotX = a.sx + bw / 2 - shortCode(m.code).length * 3 - dotR - 3;
        /* 方形点而非圆点：twin_zone.test.js 的 canvas 桩只有 fillRect/fillText，
           没有 arc；而等轴测格子里方形点与格子语言一致，8m 外比 6px 圆更清楚。
           DOM 那侧（twin.js 的 .dot）仍是圆形，两处形状不同但语义都是"状态点"。 */
        ctx.fillStyle = col.stroke;
        ctx.fillRect(dotX, a.sy + bh / 2 + 1 - dotR, dotR * 2, dotR * 2);
        ctx.fillStyle = col.ink;
        ctx.fillText(shortCode(m.code), a.sx + bw / 2, a.sy + bh / 2 + 1);
      }

      items.push({
        code: m.code, title: m.code + "　" + (m.name || ""),
        kind: "machine", status: st, hasWo: hasWo,
        pts: [[a.sx, a.sy], [a.sx + bw, a.sy], [a.sx + bw, a.sy + bh], [a.sx, a.sy + bh]]
      });
    }

    /* ④ 标题 / 图例 / 比例尺 / 指北 */
    drawHead(ctx, dim, zone, stats, t, style);
    /* 比例尺不画在画布上：本项目的约定是「文字一律走 DOM」
       （楼栋卡 / 面包屑 / 比例尺 / 精度标记都走 DOM）。
       调用方用 fit.p*1000 去调 twin.js 的 drawScalebar —— 全局只有那一根。 */
    drawNorth(ctx, dim, style);

    return { items: items, stats: stats, fit: f, tier: t,
             note: tierNote(t, stats.placed)
                   + (spread > 1 ? ' · 演示布局 ×' + spread + '（非竣工比例）' : '') };
  }

  /* ---------- 立库（asrs）：货架排 + 巷道 + 堆垛机 ----------
     ## 数据从哪来（按优先级）

       ① `zone.props.asrs`  —— 按区下发的覆盖值（人工配过就以它为准）；
       ② `opts.params`      —— 调用方临时传入（截图/调试用）；
       ③ `asrs_params.js` 的 `ASRS_ZONE_PARAMS` —— **共享默认值**（从库定义派生）；
       ④ `resolveAsrsParams` 里的兜底常量 —— **最后一道保险**，正常路径走不到。

     ①/②/③ 缺哪个键就逐键回落，回落时 `assumed=true`，**图上必须标"示意"**
     （用户早前拍过板：缺失参数用行业假设 + 图上标注，可以接受）。
     ⚠ 不要悄悄用默认值就画 —— 现场会拿它估"这条巷道多宽"，伪装成实测是事故。

     历史（2026-10-21 那次实测）：当时库里没有货架几何表，只能从
     `wcs.WcsEquipment` 的 `equipment_type=rack` spec 里读一组**旧值**
     （4 排 / 13.5 列 / 早期估算的层数）和 `stacker` 的 `height_mm: 22175`。
     那组旧值的**层数是按"每层不到 1m"估的**，后来按轻泡货改成 5 层
     （A/B 5 层、四向 12 层，理由见 `asrs_params.js` 文件头），
     所以**不要再用 spec 里那组旧值反推任何东西**。
     **2026-11 起**：权威几何进了 `wms.AsrsRackConfig` 表（接口
     `GET /api/v1/wms/asrs/racks/`，画布编辑模式就写它）；
     `zone.props.asrs` 仍是"某个区想单独偏离整库参数"的覆盖通道。
     所以 ③④ 这两层只是**没拿到后端数据时的保底**，不是数据源。

     ## 为什么只画"排 × 列"，不画每一层

     5 层 × 13 列 × 每排也可能数百个格子（四向库 12 层 × 68 列更甚），
     画出来在墙屏上只是一片噪点；真正有用的是"几条巷道、每排多少货位、
     多少层"这三个数 —— 所以层数用文字标。
     这与 L2 分档规则一致：图元多了就聚合，不硬画。 */
  function renderAsrs(ctx, dim, zone, opts) {
    opts = opts || {};
    var style = opts.style || {};
    var W = dim.width, H = dim.height;
    var pr = resolveAsrsParams(zone, opts);
    var pad = typeof opts.pad === "number" ? opts.pad : 44;
    var zw = Math.max(num(zone && zone.w, 1), 1);
    var zh = Math.max(num(zone && zone.h, 1), 1);

    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = style.panel || "#fff";
    ctx.fillRect(0, 0, W, H);

    var f = { p: Math.min((W - pad * 2) / zw, (H - pad * 2) / zh), ox: 0, oy: 0, zw: zw, zh: zh };
    if (!isFinite(f.p) || f.p <= 0) f.p = 1;
    f.ox = (W - zw * f.p) / 2;
    f.oy = (H - zh * f.p) / 2;

    /* 巷道沿**长边**铺：立库的巷道总是顺着库房长边，
       反着画会让巷道数被短边卡死（asrs-4 短边只有 43.2m）。 */
    var alongX = zw >= zh;
    var across = alongX ? zh : zw;          /* 跨巷道方向的总长（mm） */
    var spanLen = alongX ? zw : zh;         /* 单条巷道长度（mm） */
    var need = pr.aisles * (2 * pr.rackDepth + pr.aisleWidth);
    /* 放不下就按比例压窄巷道与货架 —— 宁可压缩也不让几何溢出区域，
       溢出的图在这块屏上是"指到区外面去了"，比画得挤更误导。 */
    var k = need > across ? across / need : 1;

    var grids = [];
    var items = [];

    for (var a = 0; a < pr.aisles; a++) {
      /* 这一条巷道占据的横向区间 */
      var base = (a * (2 * pr.rackDepth + pr.aisleWidth)) * k;
      var rackD = pr.rackDepth * k;
      var aisleW = pr.aisleWidth * k;

      /* 两侧货架：每侧画 cols 个 bay（列），bay 与 bay 之间留 2% 缝 */
      for (var side = 0; side < 2; side++) {
        var off = base + (side === 0 ? 0 : rackD + aisleW);
        for (var c = 0; c < pr.cols; c++) {
          var cellLen = spanLen / pr.cols;
          var gx = alongX ? (c * cellLen) : off;
          var gy = alongX ? off : (c * cellLen);
          var gw = alongX ? cellLen : rackD;
          var gh = alongX ? rackD : cellLen;
          var p1 = toScreen(gx, gy, f);
          var w1 = gw * f.p, h1 = gh * f.p;
          ctx.fillStyle = style.rackFill || "rgba(148,163,184,.22)";
          ctx.fillRect(p1.sx + 0.5, p1.sy + 0.5, Math.max(w1 - 1, 1), Math.max(h1 - 1, 1));
          grids.push(p1);                        /* 只用于统计，不入命中列表 */
        }
        /* 整排货架作为一个可命中项（点一格货位没有意义，点一排才有） */
        var rp = alongX
          ? [[f.ox, f.oy + off * f.p], [f.ox + spanLen * f.p, f.oy + off * f.p],
             [f.ox + spanLen * f.p, f.oy + (off + rackD) * f.p], [f.ox, f.oy + (off + rackD) * f.p]]
          : [[f.ox + off * f.p, f.oy], [f.ox + (off + rackD) * f.p, f.oy],
             [f.ox + (off + rackD) * f.p, f.oy + spanLen * f.p], [f.ox + off * f.p, f.oy + spanLen * f.p]];
        items.push({
          code: (zone && zone.code ? zone.code : "asrs") + "-R" + (a + 1) + (side === 0 ? "A" : "B"),
          title: "第 " + (a + 1) + " 巷道" + (side === 0 ? "左" : "右") + "侧货架 · " +
                 pr.cols + " 列 × " + pr.levels + " 层",
          kind: "rack", status: "idle", hasWo: false, pts: rp
        });
      }

      /* 巷道：一条浅色带 + 中线（轨道） */
      var aOff = base + rackD;
      var ap = alongX
        ? { x: f.ox, y: f.oy + aOff * f.p, w: spanLen * f.p, h: aisleW * f.p }
        : { x: f.ox + aOff * f.p, y: f.oy, w: aisleW * f.p, h: spanLen * f.p };
      ctx.fillStyle = style.aisle || "rgba(96,165,250,.10)";
      ctx.fillRect(ap.x, ap.y, ap.w, ap.h);
      ctx.strokeStyle = style.accent || "#6366f1";
      ctx.lineWidth = 1;
      ctx.setLineDash && ctx.setLineDash([4, 4]);
      ctx.beginPath();
      if (alongX) { ctx.moveTo(ap.x, ap.y + ap.h / 2); ctx.lineTo(ap.x + ap.w, ap.y + ap.h / 2); }
      else { ctx.moveTo(ap.x + ap.w / 2, ap.y); ctx.lineTo(ap.x + ap.w / 2, ap.y + ap.h); }
      ctx.stroke();
      ctx.setLineDash && ctx.setLineDash([]);

      /* 堆垛机 / 穿梭车：画在巷道中心（每巷道一台，示意位置在 1/3 处） */
      var mx = alongX ? ap.x + ap.w * 0.34 : ap.x + ap.w / 2;
      var my = alongX ? ap.y + ap.h / 2 : ap.y + ap.h * 0.34;
      var mw = alongX ? 26 : Math.max(ap.w * 0.8, 10);
      var mh = alongX ? Math.max(ap.h * 0.8, 10) : 26;
      ctx.fillStyle = style.stacker || "#22d3ee";
      ctx.fillRect(mx - mw / 2, my - mh / 2, mw, mh);
      items.push({
        code: (zone && zone.code ? zone.code : "asrs") + "-S" + (a + 1),
        title: "第 " + (a + 1) + " 巷道 · 堆垛机/穿梭车（示意位置）",
        kind: "stacker", status: "running", hasWo: false,
        pts: [[mx - mw / 2, my - mh / 2], [mx + mw / 2, my - mh / 2],
              [mx + mw / 2, my + mh / 2], [mx - mw / 2, my + mh / 2]]
      });
    }

    /* 区域轮廓（画在最上层，保证边界清楚） */
    ctx.strokeStyle = style.lineStrong || "#888";
    ctx.lineWidth = 1.5;
    ctx.strokeRect(f.ox + 0.5, f.oy + 0.5, zw * f.p, zh * f.p);

    drawAsrsHead(ctx, dim, zone, pr, style, opts);
    /* 同上：比例尺走 DOM（twin.js::drawScalebar），画布上不再画第二根 */
    drawNorth(ctx, dim, style);

    return {
      items: items,
      stats: {
        aisles: pr.aisles, cols: pr.cols, levels: pr.levels,
        bays: pr.aisles * 2 * pr.cols,
        total: opts.total || null
      },
      fit: f, tier: "asrs",
      note: "货架 " + pr.aisles + " 巷道 × 2 排 × " + pr.cols + " 列 × " + pr.levels + " 层" +
            (pr.assumed ? " · 参数为示意（无货架几何数据）" : " · 参数取自设备清单")
    };
  }

  /* 立库参数解析：zone.props.asrs → opts.params → **asrs_params.js 的共享默认值**。
     优先级里"共享默认值"排在最后，但它不是"随手写的默认"——
     那份默认值是从仓库大屏用的同一批库定义（ASRS_LIBRARIES）派生出来的，
     所以大屏说 2 巷道 13 列 5 层，这里也一定是同一组数。
     `assumed` 标记"用的是默认值（不是这个区自己的数据）"，图上必须显示出来。 */
  function resolveAsrsParams(zone, opts) {
    var p = (zone && zone.props && zone.props.asrs) || (opts && opts.params) || {};
    var shared = (typeof ASRS_ZONE_PARAMS !== "undefined" && ASRS_ZONE_PARAMS) || null;
    var d = shared ? {
      aisles: shared.aisles, cols: shared.cols, levels: shared.levels,
      rackDepth: shared.rackDepth, aisleWidth: shared.aisleWidth
    } : {
      /* ── 兜底：`asrs_params.js` 根本没加载时也不崩（时序问题/脚本 404/单页调试）。
            这组值**必须与 `asrs_params.js` 的「堆垛机库 · 货架A」逐项一致**
            （= 与 `ASRS_ZONE_PARAMS` 相等）。**改一处必须改两处。**

            为什么这件事必须写在注释里、还被测试盯着（2026-11 修）：
            原来这里是 `levels: 17`，而 A 库早已按"轻泡货 3–5 层"改成 **5 层**。
            走兜底那条路时 L2 会按 17 层画、实际是 5 层 —— **不报错**，
            图上只是多出十几条细线，看起来像"扫描线特效"，能一直错到评审会上。
            守卫在 `static/twin_zone.test.js` 的「兜底值与共享默认值逐项一致」那一段：
            下次有人把 A 库改成 6 层却忘了改这里，测试会红。

            ⚠ `rackDepth` / `aisleWidth` 的**口径待确认**，本轮只保证"与共享值一致"，
              没有按库深反推：
                · `asrs_params.js` 里 A 库 `d: 9.6` = 4 排 × 2 深 × 1.2m（**不含巷道**）；
                · 下面 `renderAsrs` 的排布式是 `aisles × (2×rackDepth + aisleWidth)`
                  （隐含"库深包含巷道"）：2 × (2×2400 + 1500) = 12.6m > 9.6m，
                  于是触发按比例压缩 k ≈ 0.76。
              两个口径谁对要产品/图纸定"库深含不含巷道"，**在此之前不许瞎调数字** ——
              调一个"看起来更对"的值只会让压缩系数变化，而没有依据说它对。 */
      aisles: 2, cols: 13, levels: 5, rackDepth: 2400, aisleWidth: 1500
    };
    var out = {}, assumed = false;
    Object.keys(d).forEach(function (k) {
      if (typeof p[k] === "number" && isFinite(p[k]) && p[k] > 0) out[k] = Math.round(p[k]);
      else { out[k] = d[k]; assumed = true; }
    });
    out.assumed = assumed;
    return out;
  }

  function drawAsrsHead(ctx, dim, zone, pr, s, opts) {
    var name = (zone && (zone.name || zone.code)) || "立库";
    var y0 = 40;
    ctx.fillStyle = s.ink || "#111";
    ctx.font = "600 13px system-ui,'Noto Sans SC',sans-serif";
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillText(name, 12, y0);
    ctx.fillStyle = s.ink3 || "#666";
    ctx.font = "11px system-ui,'Noto Sans SC',sans-serif";
    var bits = [pr.aisles + " 巷道", pr.cols + " 列", pr.levels + " 层"];
    if (opts && opts.total) bits.push("货位 " + opts.total);
    ctx.fillText(bits.join(" · ") + (pr.assumed ? "（示意）" : ""), 12, y0 + 18);
  }


  function colorOf(status, s) {
    switch (status) {
      case "running":     return { stroke: s.ok || "#059669", ink: s.ink || "#111" };
      case "fault":       return { stroke: s.fault || "#dc2626", ink: s.ink || "#111" };
      case "maintenance": return { stroke: s.mt || "#d97706", ink: s.ink || "#111" };
      default:            return { stroke: s.idle || "#94a3b8", ink: s.ink2 || s.ink || "#111" };
    }
  }

  function shortCode(code) {
    /* "MC-BA-07" → "BA-07"：格子宽 49px 放不下完整编号，
       去掉公共前缀比截尾更好读（同一区里编码前缀几乎都一样）。 */
    var s = String(code || "");
    var parts = s.split("-");
    if (parts.length >= 3) return parts.slice(-2).join("-");
    return s.length > 8 ? s.slice(-8) : s;
  }

  function drawGrid(ctx, f, W, H, s) {
    var step = 5000 * f.p;                 /* 5m 一格 */
    if (step < 18) step *= 2;              /* 太密就退到 10m */
    if (step < 12) return;                 /* 再密就不画，免得糊成一片 */
    ctx.strokeStyle = s.line || "rgba(0,0,0,.08)";
    ctx.lineWidth = 1;
    for (var x = f.ox; x <= f.ox + f.zw * f.p; x += step) {
      ctx.beginPath(); ctx.moveTo(x, f.oy); ctx.lineTo(x, f.oy + f.zh * f.p); ctx.stroke();
    }
    for (var y = f.oy; y <= f.oy + f.zh * f.p; y += step) {
      ctx.beginPath(); ctx.moveTo(f.ox, y); ctx.lineTo(f.ox + f.zw * f.p, y); ctx.stroke();
    }
  }

  function drawHead(ctx, dim, zone, stats, t, s) {
    var name = (zone && (zone.name || zone.code)) || "区域";
    /* y 从 40 起：画布顶部 30px 左右是**面包屑**（HTML 覆盖层，在 canvas 之上），
       标题画在 10px 处会被它压住 —— 这一点截图一眼就能看出来，
       而只看代码"画在左上角"完全合理。 */
    var y0 = 40;
    ctx.fillStyle = s.ink || "#111";
    ctx.font = "600 13px system-ui,'Noto Sans SC',sans-serif";
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillText(name, 12, y0);

    var bits = [stats.placed + " 台"];
    if (stats.unplaced) bits.push("未布点 " + stats.unplaced);
    if (stats.withWo) bits.push("在制 " + stats.withWo);
    ctx.fillStyle = s.ink3 || "#666";
    ctx.font = "11px system-ui,'Noto Sans SC',sans-serif";
    ctx.fillText(bits.join(" · "), 12, y0 + 18);
    /* ⚠ 这里**不画**右下角的说明文字：
       ① 右下角是右侧数据面板的覆盖区，写了也看不见；
       ② 调用方已经把口径写进 DOM 的 #siteNote 了，画布上再写一遍就是两份。
       分档说明由 render() 返回，交给调用方拼进 siteNote —— 单一出口。 */
  }

  function tierNote(t, n) {
    return t === "code" ? "逐台编号"
         : t === "color" ? "机台过多（" + n + " 台），仅显示状态色"
         : "图元过多，已省略细节";
  }


  function drawNorth(ctx, dim, s) {
    /* 区内坐标 Y 向南为正 → 屏幕上方是"北" */
    var x = dim.width - 22, y = 22;
    ctx.strokeStyle = s.ink3 || "#666";
    ctx.fillStyle = s.ink3 || "#666";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, y + 10); ctx.lineTo(x, y - 6);
    ctx.moveTo(x - 4, y - 1); ctx.lineTo(x, y - 7); ctx.lineTo(x + 4, y - 1);
    ctx.stroke();
    ctx.font = "9px system-ui,sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText("N", x, y + 12);
  }

  return {
    render: render,
    renderAsrs: renderAsrs,
    resolveAsrsParams: resolveAsrsParams,
    fit: fit,
    toScreen: toScreen,
    tier: tier,
    tierNote: tierNote,
    shortCode: shortCode,
    _tiers: { CODE: TIER_CODE, COLOR: TIER_COLOR }
  };
})();

if (typeof module !== "undefined" && module.exports) { module.exports = TwinZone; }
