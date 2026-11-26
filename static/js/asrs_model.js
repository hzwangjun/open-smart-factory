/* 立库 2.5D 模型（仓库大屏中间那块）
   ==========================================================================
   ## 为什么是 Canvas 2D 等轴测，不是 Three.js
   要画的东西只有**两个库房体块 + 若干设备**。引 Three.js 会让这块屏多 600KB
   并且要处理 WebGL 降级（工控大屏的显卡驱动经常很老）。等轴测投影是纯数学，
   Canvas 2D 足够，而且与「数字孪生」L1/L2 的视角一致 —— 同一系统里两种倾斜角
   会显得像两个产品。

   ## 参数来源（务必与清单核对，不要凭印象改）

   结构参数**只有一份真值**：`static/js/asrs_params.js`。本文件不另存数字，
   只按 `ASRS_LIBRARIES` 的元素画。当前生效的是：
     - 堆垛机库货架 A：4 排双深 × 13 列 × 5 层，库高 21.7m
     - 堆垛机库货架 B：2 排双深 × 16 列 × 5 层，库高 21.95m
     - 多穿库：2 巷道 × 4 排 × 2 深 × 68 列 × 12 层，库高 21m

   ⚠ **旧层数与旧货位数都已作废**（2026-11）：清单原写的层数是按"每层不到 1m"
     的极端密集库估的，与 21~22m 库高不自洽；改成 5 / 5 / 12 层后，配套的
     那几个货位数同时不成立。具体旧值不再抄在这里 —— 抄一遍就多一处会过期的数字，
     沿革只记在 `asrs_params.js` 文件头一处。
     现在**标称货位数未知**（`wms.AsrsRackConfig.slots_nameplate` 三座库都是 null，
     等设备清单确认），所以这里一个货位数都不写 ——
     写"标称待清单确认"比编一个数好，编了就会被当成口径。

   清单**没有**给：列距、巷道净宽、库房平面尺寸 → 下面用行业常规反推，
   并在图上标「假设」，等 CAD 总平面图到了再校正。
   反推校验（与 asrs_params.js 的 w/d 对得上）：A 库 17.6m ÷ 13 列 ≈ 1.35m/列、
   B 库 20.8m ÷ 16 列 = 1.3m/列、多穿 68 列 × 0.78m(CAD L780×W500 含箱) = 53.0m。

   ## 为什么不全画
   三座库的**几何格口**合计 520 + 320 + 6528 = 7368 个，画出来远看就是一堵墙
   （而且会卡）。所以：
   体块 + **抽样层线** + 巷道 + 设备示意，信息量够判断"哪个库多高多长"。

   ⚠ 层线不是"每 N 层一条"的固定间隔，而是按 `drawLibrary` 里的
     `stepL = Math.ceil(levels / 9)` 抽（**最多约 9 条**，再多在 1600px 宽里
     就是一片噪点）：当前 5 / 5 / 12 层 → 每 1 / 1 / 2 层一条，
     分别画 5 / 5 / 6 条。改层数时这条注释不用跟着改，步长是算出来的。
     （2026-11 修：原注释写"每 4 层一条"，与代码里的 `ceil(levels/9)` 不符 ——
      17 层时代它是每 2 层一条。**注释与代码各说一套**比没有注释更坏，
       因为读的人会照注释去推层线位置。）
   ========================================================================== */
(function () {
  "use strict";

  var COS30 = Math.cos(Math.PI / 6);   // ≈0.866
  var SIN30 = Math.sin(Math.PI / 6);   // 0.5

  /* 整体布局（2026-10-21 用户按 1F 平面图确认）：
       左：生产车间  →  中左：堆垛机立库  →  中右：四向车立库  →  右：组装车间
     共 3 层；两个立库**贯通 3 层**（库高 21~22m ≈ 3×7m），两侧车间每层约 7m。

     ⚠ 长度单位米；**各块宽度是按平面图比例估的示意值**，不是实测：
       清单给了货架排/列/层与货位，但没给库房平面与车间宽度。
       真正精确值要等 CAD 的 DXF（PDF 里全是页面坐标，需要先标定比例尺）。
     assumed: 车间宽度、车间进深、层高、库房间距。 */
  /* FLOOR_H / FLOORS 已随几何一起移到 asrs_params.js（唯一来源），
     本文件直接使用那里的全局值。重复声明会变成两份常量、改一处漏一处。 */

  /* 几何参数已抽到 asrs_params.js（唯一来源，见该文件头）。
     这里只做**取用**；缺失时不静默画空 —— 由 draw() 画一行错误提示。 */
  var LIBRARIES = (typeof ASRS_LIBRARIES !== "undefined" && ASRS_LIBRARIES) || [];

  var COLORS = {
    dark: {
      top: "#2a3f63", front: "#1b2a45", side: "#152135",
      line: "rgba(148,163,184,.22)", edge: "rgba(148,163,184,.45)",
      aisle: "rgba(8,15,28,.55)", text: "#cbd5e1", sub: "#7d8fa9",
      dev: "#38bdf8", agv: "#22c55e",
      /* 车间线框：比库房更淡，只是"告诉你看这边是车间" */
      shopLine: "rgba(148,163,184,.30)", shopFill: "rgba(148,163,184,.06)",
      /* 钢构配色照用户给的参考图：立柱蓝、横梁橙、货物纸箱灰、穿梭车黄。
         这不是"随便上的颜色"——现场货架就是这个配色，看一眼就知道是立库。 */
      steel: "#3b82f6", beam: "#f59e0b", cargo: "#a8a29e", cargoAlt: "#8b8681",
      conveyor: "#64748b", shuttle: "#fbbf24", shaft: "#94a3b8",
      /* drawPlan 里库房矩形的底色。⚠ 这个键必须有：
         canvas 的 fillStyle 赋成 undefined 不会报错，而是**沿用上一次的值** ——
         上一笔刚画过白色文字，于是整个库房被填成白色方块（实测踩过）。 */
      panel: "#0d1626",
    },
    light: {
      top: "#dbe4ef", front: "#eef3f9", side: "#e2e8f0",
      line: "rgba(100,116,139,.18)", edge: "rgba(100,116,139,.4)",
      aisle: "rgba(148,163,184,.35)", text: "#1e293b", sub: "#64748b",
      dev: "#0284c7", agv: "#059669",
      shopLine: "rgba(100,116,139,.30)", shopFill: "rgba(100,116,139,.06)",
      steel: "#2563eb", beam: "#d97706", cargo: "#d6d3d1", cargoAlt: "#bab5b0",
      conveyor: "#94a3b8", shuttle: "#eab308", shaft: "#64748b",
      panel: "#f8fafc",
    },
  };

  /* 等轴测投影：世界(x 向右, y 向里, z 向上) → 屏幕 */
  function project(x, y, z, s, ox, oy) {
    return {
      X: ox + (x - y) * COS30 * s,
      Y: oy + (x + y) * SIN30 * s - z * s,
    };
  }

  function poly(ctx, pts, fill, stroke) {
    ctx.beginPath();
    pts.forEach(function (p, i) {
      if (i === 0) ctx.moveTo(p.X, p.Y); else ctx.lineTo(p.X, p.Y);
    });
    ctx.closePath();
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 1; ctx.stroke(); }
  }

  /* 立库结构式绘制（2026-10-21 按用户给的两张参考图重做）
     ======================================================================
     参考图的特征是：**蓝色立柱 + 橙色横梁 + 每层塞着纸箱 + 巷道里有真设备 +
     库前一条输送线**。原来那种"实心半透明体块"只能表达体量，说不出"这是货架"。

     抽样策略（画全了会糊成一团）：
       · 立柱最多 16 根、层最多 9 条 —— 再多在 1600px 宽里就是一片噪点
       · 货物只画"每层一排小方块"，不逐格画（四向库**几何格口** 6528 个，
         逐格画在屏上就是一堵墙；注意 6528 是几何格口数，**不是**标称货位数，
         标称当前未知，见文件头）
     视觉优先级：柱梁（骨架）> 货物（装没装满）> 设备（谁在干活）> 输送线。
     ====================================================================== */
  function drawLibrary(ctx, lib, C, s, ox, oy) {
    var x0 = lib.x, y0 = lib.y;
    var x1 = x0 + lib.w, y1 = y0 + lib.d, z1 = lib.h;
    var P = function (x, y, z) { return project(x, y, z, s, ox, oy); };

    // ---------- 车间：仍然只画线框（它只是"这边是车间"的注解）----------
    if (lib.kind === "workshop") {
      poly(ctx, [P(x0, y0, 0), P(x1, y0, 0), P(x1, y0, z1), P(x0, y0, z1)], C.shopFill, C.shopLine);
      poly(ctx, [P(x1, y0, 0), P(x1, y1, 0), P(x1, y1, z1), P(x1, y0, z1)], C.shopFill, C.shopLine);
      poly(ctx, [P(x0, y0, z1), P(x1, y0, z1), P(x1, y1, z1), P(x0, y1, z1)], C.shopFill, C.shopLine);
      // 楼层线（3 层）：远看能数出"这栋楼有几层"
      ctx.strokeStyle = C.shopLine; ctx.lineWidth = 1;
      for (var fl = 1; fl < FLOORS; fl++) {
        var fz = (fl / FLOORS) * z1;
        var a1 = P(x0, y0, fz), b1 = P(x1, y0, fz);
        ctx.beginPath(); ctx.moveTo(a1.X, a1.Y); ctx.lineTo(b1.X, b1.Y); ctx.stroke();
      }
      labelBlock(ctx, lib, C, P, x0, x1, y1, z1, FLOORS + " 层 · 示意");
      return;
    }

    var nCol = lib.cols || 12;
    var colPitch = lib.w / nCol;
    var lvH = lib.h / lib.levels;

    // ---------- ① 右端面（x = x1）：淡填充 + 竖柱，先画（在最后面）----------
    poly(ctx, [P(x1, y0, 0), P(x1, y1, 0), P(x1, y1, z1), P(x1, y0, z1)],
         C.side, C.edge);
    ctx.strokeStyle = C.steel; ctx.lineWidth = 1.2; ctx.globalAlpha = 0.55;
    for (var r = 0; r <= lib.d; r += 1.2) {
      var pa = P(x1, y0 + r, 0), pb = P(x1, y0 + r, z1);
      ctx.beginPath(); ctx.moveTo(pa.X, pa.Y); ctx.lineTo(pb.X, pb.Y); ctx.stroke();
    }
    ctx.globalAlpha = 1;

    // ---------- ② 前立面（y = y0）：货物 → 横梁 → 立柱 ----------
    var stepC = Math.max(1, Math.ceil(nCol / 16));
    var stepL = Math.max(1, Math.ceil(lib.levels / 9));

    // 货物：每层一排小方块（抽样）。有货的行用暖灰，隔行换一档，像参考图那样有层次
    for (var l = stepL; l <= lib.levels; l += stepL) {
      var zBase = (l - 1) * lvH;
      var hgt = lvH * 0.52;
      var shade = ((l / stepL) % 2 === 0) ? C.cargo : C.cargoAlt;
      for (var c = 0; c < nCol; c += stepC * 2) {
        var bx = x0 + c * colPitch + colPitch * 0.14;
        var bw = colPitch * 1.5;
        if (bx + bw > x1) bw = x1 - bx;
        if (bw <= 0.2) continue;
        poly(ctx, [P(bx, y0, zBase + lvH * 0.12), P(bx + bw, y0, zBase + lvH * 0.12),
                   P(bx + bw, y0, zBase + lvH * 0.12 + hgt), P(bx, y0, zBase + lvH * 0.12 + hgt)],
             shade, null);
      }
    }

    // 横梁（橙）：画在货物前面，形成"货架格子"的观感
    ctx.strokeStyle = C.beam; ctx.lineWidth = 1.8;
    for (var l2 = stepL; l2 <= lib.levels; l2 += stepL) {
      var z2 = (l2 - 1) * lvH;
      var q1 = P(x0, y0, z2), q2 = P(x1, y0, z2);
      ctx.beginPath(); ctx.moveTo(q1.X, q1.Y); ctx.lineTo(q2.X, q2.Y); ctx.stroke();
    }
    // 地脚梁
    var g1 = P(x0, y0, 0), g2 = P(x1, y0, 0);
    ctx.beginPath(); ctx.moveTo(g1.X, g1.Y); ctx.lineTo(g2.X, g2.Y); ctx.stroke();

    // 立柱（蓝）
    ctx.strokeStyle = C.steel; ctx.lineWidth = 2;
    for (var c2 = 0; c2 <= nCol; c2 += stepC) {
      var cx = x0 + c2 * colPitch;
      if (cx > x1) cx = x1;
      var a3 = P(cx, y0, 0), b3 = P(cx, y0, z1);
      ctx.beginPath(); ctx.moveTo(a3.X, a3.Y); ctx.lineTo(b3.X, b3.Y); ctx.stroke();
    }
    // 顶面轮廓（浅）
    poly(ctx, [P(x0, y0, z1), P(x1, y0, z1), P(x1, y1, z1), P(x0, y1, z1)], null, C.edge);

    // ---------- ③ 设备：堆垛机 / 四向车（画在最前，压在货架上也看得见）----------
    if (lib.kind === "stacker") {
      // 堆垛机：橙色立柱 + 载货台（横梁）。位置取第一巷道口，视觉上像站在库前进出
      var mx = x0 + lib.w * 0.52, my = y0 - 2.2;
      ctx.strokeStyle = C.beam; ctx.lineWidth = 4;
      var m0 = P(mx, my, 0), m1 = P(mx, my, lib.h * 0.97);
      ctx.beginPath(); ctx.moveTo(m0.X, m0.Y); ctx.lineTo(m1.X, m1.Y); ctx.stroke();
      // 载货台
      ctx.lineWidth = 5;
      var t0 = P(mx - 1.4, my, lib.h * 0.42), t1 = P(mx + 1.4, my, lib.h * 0.42);
      ctx.beginPath(); ctx.moveTo(t0.X, t0.Y); ctx.lineTo(t1.X, t1.Y); ctx.stroke();
      // 台上有托盘
      poly(ctx, [P(mx - 1.2, my, lib.h * 0.42), P(mx + 1.2, my, lib.h * 0.42),
                 P(mx + 1.2, my, lib.h * 0.42 + 1.1), P(mx - 1.2, my, lib.h * 0.42 + 1.1)],
           C.cargo, null);
    } else {
      // 四向车：黄色小车，画 3 台表示"层间在跑"
      ctx.fillStyle = C.shuttle;
      [0.28, 0.55, 0.78].forEach(function (t, i) {
        var sx = x0 + lib.w * t;
        var sz = lib.h * (0.22 + i * 0.16);
        var p = P(sx, y0 - 0.6, sz);
        ctx.fillRect(p.X - 7, p.Y - 4, 14, 7);
      });
    }

    // ---------- ④ 提升机 + 输送线（库端）----------
    if (lib.kind === "multi") {
      // 换层提升机：右端外侧一座塔（4 根柱 + 3 道横梁 + 顶部机房）
      var tx = x1 + 2.0, ty0 = y0 + lib.d * 0.2, ty1 = ty0 + 3.0;
      ctx.strokeStyle = C.shaft; ctx.lineWidth = 2;
      [[tx, ty0], [tx, ty1], [tx + 3.0, ty0], [tx + 3.0, ty1]].forEach(function (pt) {
        var a4 = P(pt[0], pt[1], 0), b4 = P(pt[0], pt[1], lib.h * 0.92);
        ctx.beginPath(); ctx.moveTo(a4.X, a4.Y); ctx.lineTo(b4.X, b4.Y); ctx.stroke();
      });
      ctx.strokeStyle = C.beam; ctx.lineWidth = 1.6;
      [0.3, 0.6, 0.88].forEach(function (t) {
        var za = lib.h * t;
        var e1 = P(tx, ty0, za), e2 = P(tx + 3.0, ty0, za);
        ctx.beginPath(); ctx.moveTo(e1.X, e1.Y); ctx.lineTo(e2.X, e2.Y); ctx.stroke();
      });
    }

    // 出入库输送线：库前一条带子（画成两条平行线 + 横档，示意"辊道"）
    var cy = y0 - 4.5;
    ctx.strokeStyle = C.conveyor; ctx.lineWidth = 1.2;
    var s1 = P(x0 + lib.w * 0.3, cy, 0.8), s2 = P(x1 + 6, cy, 0.8);
    ctx.beginPath(); ctx.moveTo(s1.X, s1.Y); ctx.lineTo(s2.X, s2.Y); ctx.stroke();
    var s3 = P(x0 + lib.w * 0.3, cy + 2.2, 0.8), s4 = P(x1 + 6, cy + 2.2, 0.8);
    ctx.beginPath(); ctx.moveTo(s3.X, s3.Y); ctx.lineTo(s4.X, s4.Y); ctx.stroke();
    ctx.lineWidth = 0.8; ctx.globalAlpha = 0.7;
    for (var t2 = 0; t2 <= 1; t2 += 0.04) {
      var ra = P(x0 + lib.w * 0.3 + (x1 + 6 - x0 - lib.w * 0.3) * t2, cy, 0.8);
      var rb = P(x0 + lib.w * 0.3 + (x1 + 6 - x0 - lib.w * 0.3) * t2, cy + 2.2, 0.8);
      ctx.beginPath(); ctx.moveTo(ra.X, ra.Y); ctx.lineTo(rb.X, rb.Y); ctx.stroke();
    }
    ctx.globalAlpha = 1;

    if (!lib.noLabel) {
      labelBlock(ctx, lib, C, P, x0, x1, y1, z1,
                 lib.h.toFixed(1) + "m · " + lib.levels + " 层 · " +
                 lib.slots.toLocaleString() + " 货位");
    }
  }

  /* 标注：名称 + 一行参数。相邻库房在等轴测下贴得近，
     所以按 LIBRARIES 里的序号交替抬高，避免文字叠在一起。 */
  function labelBlock(ctx, lib, C, P, x0, x1, y1, z1, sub) {
    var idx = LIBRARIES.indexOf(lib);
    var lift = (idx % 2 === 0) ? 16 : 34;
    var lp = P((x0 + x1) / 2, y1, z1);
    ctx.textAlign = "center";
    ctx.fillStyle = C.text;
    ctx.font = "600 12px -apple-system,'Microsoft YaHei',sans-serif";
    ctx.fillText(lib.name, lp.X, lp.Y - lift);
    ctx.fillStyle = C.sub;
    ctx.font = "11px -apple-system,'Microsoft YaHei',sans-serif";
    ctx.fillText(sub, lp.X, lp.Y - lift + 13);
  }

  /* 在指定矩形内对一组库做**局部 fit**。
     关键：坐标用库的绝对 x/y 算包围盒，再把缩放与平移折算到该矩形中心 ——
     这样每个区域各自方正，互不影响。 */
  function fitLibs(libs, box) {
    var pts = [];
    libs.forEach(function (lib) {
      [[0, 0, 0], [lib.w, 0, 0], [0, lib.d, 0], [lib.w, lib.d, 0],
       [0, 0, lib.h], [lib.w, 0, lib.h], [0, lib.d, lib.h],
       [lib.w, lib.d, lib.h]].forEach(function (c) {
        pts.push(project(c[0] + lib.x, c[1] + lib.y, c[2], 1, 0, 0));
      });
      // 库前输送线 / 堆垛机 / 提升机也算进包围盒，否则模型会偏、留下大片空白
      pts.push(project(lib.x + lib.w * 0.3, lib.y - 6, 0, 1, 0, 0));
      pts.push(project(lib.x + lib.w + 7, lib.y - 6, 0, 1, 0, 0));
      pts.push(project(lib.x + lib.w + 6, lib.y + lib.d, 0, 1, 0, 0));
    });
    var minX = Math.min.apply(null, pts.map(function (p) { return p.X; }));
    var maxX = Math.max.apply(null, pts.map(function (p) { return p.X; }));
    var minY = Math.min.apply(null, pts.map(function (p) { return p.Y; }));
    var maxY = Math.max.apply(null, pts.map(function (p) { return p.Y; }));
    var pad = 0.05;
    var s = Math.min(
      box.w * (1 - 2 * pad) / (maxX - minX || 1),
      box.h * (1 - 2 * pad) / (maxY - minY || 1));
    return {
      s: s,
      ox: box.x + box.w / 2 - ((minX + maxX) / 2) * s,
      oy: box.y + box.h / 2 - ((minY + maxY) / 2) * s,
    };
  }

  /* 在矩形内画一组库：局部 fit + 裁剪（防止溢出到相邻区域） */
  function drawArea(ctx, libs, box, C) {
    if (!libs.length) return;
    var f = fitLibs(libs, box);
    ctx.save();
    ctx.beginPath(); ctx.rect(box.x, box.y, box.w, box.h); ctx.clip();
    libs.slice().sort(function (a, b) { return b.y - a.y; })
      .forEach(function (lib) { drawLibrary(ctx, lib, C, f.s, f.ox, f.oy); });
    ctx.restore();
  }

  /* 俯视布局带：正交俯视（不做等轴测），只表达左右关系。
     为什么这里不用等轴测：布局关系是**平面**信息，用了透视反而看不清谁挨着谁。

     ## ⚠ 已知限制：这条带子里，"堆垛机库 B"与"四向车库"读成**一条连续带**
     2026-10-22 按用户要求把两库间距从 3.7m 收到 0.3m（"两库中间几乎没距离，
     就是货架挨着货架了"）之后的必然结果，实测（1600×900 视口）：

       纵向缩放 s = 6.658 px/m → 0.3m 的缝 = **2.0 px**
       沿行扫 alpha：该 2px 区间 clear=0（**没有一个透出背景的像素**），
       两库的描边（1.5px）在这里叠成一道 —— 读作"贴着"。
       同一行的对照组：生产|A 2.0m → clear=11px、A|B 1.9m → clear=10px、
       四向|组装 2.0m → clear=11px，都看得见。所以"clear=0"是这条视图的真实结论，
       不是量具失灵。

     **后果**：在这个视图下，"这是两座库"只能靠**标签**传达（B 与四向各有一个
     文字标签，落在各自矩形内、互不重叠）。3D 视图那边还有 2.89px 的暗缝可以靠
     明暗面区分，2D 没有。

     **不要"修"它**：看到 2D 与 3D 不一致就去拉开间距，正好违反用户这次的要求。
     要改只能改这条视图的表达方式（例如给两库之间加一条固定 1px 的分界线），
     间距本身是用户口径。 */
  function drawPlan(ctx, box, C) {
    var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    LIBRARIES.forEach(function (l) {
      minX = Math.min(minX, l.x); maxX = Math.max(maxX, l.x + l.w);
      minY = Math.min(minY, l.y); maxY = Math.max(maxY, l.y + l.d);
    });
    var pad = 0.08;
    // 顶部留 14px 给标题行
    var s = Math.min(box.w * (1 - 2 * pad) / (maxX - minX || 1),
                     (box.h - 18) * (1 - 2 * pad) / (maxY - minY || 1));
    var ox = box.x + box.w / 2 - ((minX + maxX) / 2) * s;
    var oy = box.y + 14 + (box.h - 14) / 2 - ((minY + maxY) / 2) * s;
    var T = function (x, y) { return { X: ox + x * s, Y: oy + y * s }; };

    LIBRARIES.forEach(function (lib) {
      var p0 = T(lib.x, lib.y), p1 = T(lib.x + lib.w, lib.y + lib.d);
      var w = p1.X - p0.X, h = p1.Y - p0.Y;
      var isShop = lib.kind === "workshop";
      ctx.fillStyle = isShop ? C.shopFill : C.panel;
      ctx.fillRect(p0.X, p0.Y, w, h);
      ctx.strokeStyle = isShop ? C.shopLine : C.steel;
      ctx.lineWidth = isShop ? 1 : 1.5;
      ctx.strokeRect(p0.X, p0.Y, w, h);
      // 库内货架排线（沿 x 的横线）：一眼看出"这是货架区，不是空地"
      if (!isShop) {
        var rows = Math.max(2, (lib.aisles || 1) * 2);
        ctx.strokeStyle = C.beam; ctx.globalAlpha = 0.4; ctx.lineWidth = 0.8;
        for (var r = 1; r < rows; r++) {
          var yy = p0.Y + h * r / rows;
          ctx.beginPath(); ctx.moveTo(p0.X + 2, yy); ctx.lineTo(p1.X - 2, yy); ctx.stroke();
        }
        ctx.globalAlpha = 1;
      }
      /* 名称放矩形内部：带子太扁，放外面会跟相邻块的字撞上。
         宽度不足 46px 时干脆不写 —— 半截文字比没有更糟（会被读成乱码）。 */
      if (w >= 46) {
        ctx.fillStyle = isShop ? C.sub : C.text;
        ctx.font = "600 10px -apple-system,'Microsoft YaHei',sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(lib.name, p0.X + w / 2, p0.Y + h / 2 + 3);
      }
    });

    ctx.fillStyle = C.sub;
    ctx.font = "10px -apple-system,'Microsoft YaHei',sans-serif";
    ctx.textAlign = "left";
    ctx.fillText("1F 平面布局（俯视）· 左生产车间 / 中立库 / 右组装车间 · 共 3 层",
                 box.x + 8, box.y + 10);
  }

  function draw(canvas, mode) {
    if (!canvas) return;
    var C = COLORS[mode === "light" ? "light" : "dark"];
    var dpr = window.devicePixelRatio || 1;
    var rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    var ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);

    /* ================= 两层布局（2026-10-21 用户选定 C 方案）=================
       为什么拆两层：整排真实跨度约 113m、高只有 21m，**一个等轴测视角**
       必然把五个体块压成一条斜线 —— 参考图之所以方正，是因为它只拍了单个库。
       所以：
         上 30%：俯视布局带（正交俯视，只表达"左生产 / 中立库 / 右组装"的关系）
         下 70%：两个库各自**独立缩放**的特写（堆垛机库 A+B ｜ 四向车库）
       两层各自 fit，谁都不用为对方将就。
       ==================================================================== */
    var W = rect.width, H = rect.height;
    /* ⚠ 绘制区 = 浮层的**中间那一列**，不是整块画布。
       两侧各约 19% 被半透明面板盖住，画在那里等于白画（而且模型看着永远偏小）。
       这两个比例必须与 wms_screen.css 的
       `grid-template-columns: 0.62fr | 2fr | 0.62fr` 一致：
         左列占比 = 0.62 / (0.62+2+0.62) = 19.1%
         中列占比 = 2    / (0.62+2+0.62) = 61.7%
       改一边不改另一边，模型就会被面板盖住（或缩在中间浪费画布）。 */
    var MID_X = W * 0.191, MID_W = W * 0.617;
    var planH = Math.round(H * 0.26);
    drawPlan(ctx, { x: MID_X, y: 0, w: MID_W, h: planH }, C);

    // 分隔线：让"布局带"与"特写"读成两层，而不是一块糊在一起
    ctx.strokeStyle = C.sub; ctx.globalAlpha = 0.22; ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(MID_X + 14, planH); ctx.lineTo(MID_X + MID_W - 14, planH);
    ctx.stroke();
    ctx.globalAlpha = 1;

    var lowY = planH, lowH = H - planH;
    var halfW = MID_W / 2;
    var stackerLibs = LIBRARIES.filter(function (l) { return l.kind === "stacker"; });
    var multiLibs = LIBRARIES.filter(function (l) { return l.kind === "multi"; });
    drawArea(ctx, stackerLibs,
             { x: MID_X + 6, y: lowY + 8, w: halfW - 12, h: lowH - 16 }, C);
    drawArea(ctx, multiLibs,
             { x: MID_X + halfW + 6, y: lowY + 8, w: halfW - 12, h: lowH - 16 }, C);

    // 左上角参数来源角标（客户一定会问"这个尺寸哪来的"）
    ctx.fillStyle = C.sub;
    ctx.font = "10px -apple-system,'Microsoft YaHei',sans-serif";
    /* 角标必须一直在：客户一定会问"这个尺寸哪来的"。
       2026-10-21 更新：列距已由 CAD 图实测（L780×W500），布局由用户按 1F 平面确认；
       剩下的假设是车间宽度/进深、层高、库房间距、巷道净宽。

       ⚠ 2026-10-22：原来钉在 (8,14) 左对齐，**与俯视带的标题行叠字**
          （俯视带标题从 x=306 起，这段角标有 ~430px 宽，正好压上去）。
          改成在俯视带内**右对齐**：两段文字一左一右同基线，中间留出 200px 以上空档。
          只动坐标与对齐，不动任何数据口径。 */
    ctx.textAlign = "right";
    ctx.fillText("布局：1F 平面图（左生产·中立库·右组装 · 3 层）· "
                 + "参数：CAD 实测 2 项 / 行业假设 4 项",
                 MID_X + MID_W - 8, 12);
    ctx.textAlign = "left";
  }

  /* 暴露给大屏脚本调用。theme: "dark" | "light" */
  window.AsrsModel = { draw: draw, libraries: LIBRARIES };
})();
