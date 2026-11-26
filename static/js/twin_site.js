/* =====================================================================
   twin_site.js —— 厂区 2.5D 投影与命中测试（L1/L2 用）
   ---------------------------------------------------------------------
   为什么单独一个文件、而不是塞进 twin.js
   --------------------------------------
   twin.js 已经 1400+ 行，管的是"数据 + 状态 + L3 机位图"；这里管的是
   **纯数学**：一个毫米坐标怎么变成屏幕像素、一个屏幕点击怎么反查楼栋。
   数学和渲染混在一个闭包里，最直接的损失是**它没法被单测** —— 只能靠
   截图看"像不像"，而那恰好是最不可靠的验证方式。

   拆出来之后，`_twin_check.js` 里可以直接
       await p.evaluate(() => TwinSite.selfTest())
   跑断言，不需要截一张图去人眼看。这就是拆文件唯一的理由。

   ## 全局约定（本文件是整个项目里唯一允许的第二个全局）
   - 只暴露 `window.TwinSite`，且**只放纯函数**：同样的入参永远给同样的出参。
   - 不持有任何业务状态（没有 S.xxx），不碰 DOM，不发请求，不读 location。
   - 谁要改屏幕上的东西，调 twin.js 里的 render；这里只回答"点算在哪儿"。

   ## 坐标（与 mdm/models.py 的注释逐字对应，改之前先读那边）
   数据层：原点在厂区**西南角**，X 向东为正、Y 向北为正，单位 mm。
   楼层以下（SpaceZone.ox/oy、Machine.pos_x/pos_y）：原点在本层/本区
           **西北角**，Y **向南**为正 —— 与厂区系相反，所以只在 `siteXY` 里翻一次。
   屏幕层：Y 轴向下（canvas 与 CSS 都是）。

   ## 投影（标准等轴测 + 只夸张 z）
       u = (x − y) · cos30°
       v = (x + y) · sin30° − z · KZ
   为什么是 cos30/sin30：单位向量 x̂、ŷ、ẑ 投到屏幕后长度都是 1、互成 120°，
   这才是"等轴测"的定义（见 report/twin_l1_render_design.md §1.2）。
   为什么 KZ = 1.8：真实层高 8 m 对 70 m 宽的厂房只有 11%，画出来像贴在地上的
   纸。KZ 只放大 z，所以**高度不能用来比较**，层数必须另有文字标签。

   ## 三个"ρ=0 时不会出错"的坑（本项目最容易埋的静默 bug）
   1) 旋转式必须用「东/北」偏移，不能用「向南偏移」直接代：
      局部正北 (0,+1) 顺时针转 90° 应该到正东 (1,0)，用错了会到正西。
      （ρ=0 时两种写法结果完全相同 ⇒ 全量校验永远是绿的。）
   2) 可见侧面必须由「外法线 · 视点方向 > 0」**逐边筛**，不能写死面名。
      **当前投影（北朝上）视点在西南上方** ⇒ 判据是 `n·(−1,−1) > 0`
      （等价中点 `mx+my < 0`），可见面是「顶面 + 西侧面 + 南侧面」。
      ⚠ 这条方向**改过两次**：v1 东+南（凭直觉）→ v2 东+北（换投影后失效）→
         v3 南+西（用户 2026-10-18 拍板「北朝上」）。
      **投影与面判据必须一起改**：只翻投影不翻判据 = 把背面画在顶面上，
      截图里非常显眼、代码里只是一个符号。
   3) 遮挡排序键 `depthKey` 与投影**同号取反**：x+y 越大越远，取负后仍"升序 = 远→近"。
      换了投影方向而不改它，近处会被远处盖住 —— 画面立刻"塌"下去。
   上面三条都在 `selfTest()` 里带反例（含 ρ=90° 局部正北→正东、可见面朝西南、
   depthKey 随 z 单调）。
   ===================================================================== */
/* 最外层绑定一个 var：IIFE 的返回值要能被下面 module.exports 拿到。 */
var TwinSite = (function () {
  "use strict";

  /* ---------- 投影常数（全文唯一来源，别处不许再写字面量） ---------- */
  var PROJ = {
    C30: 0.86602540378443871,   // cos30° —— 等轴测的横轴系数
    S30: 0.5,                   // sin30° —— 等轴测的纵轴系数
    KZ: 1.8,                    // z 的视觉放大（高度不是真实比例，见文件头）
    KEX: 1.7,                   // L2 楼层爆炸系数（分离距离，与 KZ 是两个概念）
    PAD: 40,                    // 画布四周留白 px（留给楼栋标签/比例尺）
    DPR_CAP: 2                  // devicePixelRatio 上限（4K 屏封在 2）
  };

  /* ---------------------------------------------------------------
     siteXY —— 千米一跳到毫米：把"楼层内局部坐标"叠成"厂区坐标"

     入参都是接口原样的普通对象（tree 的 building / floor / zone，
     machines/all 的 machine），字段可能缺，缺了当 0 处理：
       building: { cx, cy, width, depth, rotation }        mm / 度
       floor:    { level, height }                         level 0 = 1F
       zone:     { ox, oy }                                mm，y 向南
       machine:  { pos_x, pos_y }                          mm，y 向南（可为 null）
     出参: { x, y, z } 厂区毫米坐标（X 东 / Y 北 / Z 向上）

     为什么翻一次符号就够了：楼层以下 y 向南为正，厂区 y 向北为正，
     所以「北向偏移 = depth/2 − (oy + pos_y)」——一个减法同时完成
     "从楼栋中心量"和"把向南改成向北"两件事。
     --------------------------------------------------------------- */
  function siteXY(building, floor, zone, machine) {
    var b = building || {};
    var w = num(b.width), d = num(b.depth);
    var ex = num(zone && zone.ox) + num(machine && machine.pos_x) - w / 2;
    var ny = d / 2 - (num(zone && zone.oy) + num(machine && machine.pos_y));

    var rho = num(b.rotation) * Math.PI / 180;   // 顺时针为正
    var x, y;
    if (!rho) {
      // ρ=0 的退化式；与旋转情形保持相同的坐标约定。
      x = num(b.cx) + ex;
      y = num(b.cy) + ny;
    } else {
      var cs = Math.cos(rho), sn = Math.sin(rho);
      x = num(b.cx) + ex * cs + ny * sn;
      y = num(b.cy) - ex * sn + ny * cs;
    }
    return { x: x, y: y, z: num(floor && floor.level) * num(floor && floor.height) };
  }

  /* ---------------------------------------------------------------
     project —— 厂区毫米 → 投影中间量（单位 m，无量纲，还没缩放）
     返回 { u, v }：u 对应屏幕横向，v 对应屏幕纵向（v 越大越靠下 = 越近）。
     注意 v 里含 −z·KZ，所以**它不能直接当遮挡排序键**（见 depthKey）。
     --------------------------------------------------------------- */
  function project(xmm, ymm, zmm, kz) {
    var x = num(xmm) / 1000, y = num(ymm) / 1000, z = num(zmm) / 1000;
    var k = (kz == null) ? PROJ.KZ : kz;
    /* xy 部分**同时取反** = 视点从东北上方转到西南上方（绕垂直轴 180°）。
       只翻 v 是垂直镜像（手性反转），会让"近处跑到上方、远处跑到下方"，
       而且可见面判据会与实际遮挡矛盾 —— 这是 2026-10-18 用户拍板"北朝上"时定的。 */
    return { u: (y - x) * PROJ.C30, v: -(x + y) * PROJ.S30 - z * k };
  }

  /* ---------------------------------------------------------------
     depthKey —— 遮挡排序键（远 → 近升序）
     必须用**不含 z** 的水平量：用了含 −z·KZ 的 v，一栋 2 层楼会因为
     更高而 v 更小，被误判成"更远"，画到后面就盖住了本该在它前面的楼。
     这就是 2.5D 排序最常见的那个坑。
     --------------------------------------------------------------- */
  function depthKey(xmm, ymm) {
    /* 取负：屏幕 v = −(x+y)S30 − z，所以 x+y **越大**看起来**越高**、离视点越远。
       绘制要远者先画，于是排序键取负，仍然用"升序 = 远 → 近"。 */
    return -(num(xmm) + num(ymm)) * PROJ.S30 / 1000;
  }

  /* ---------------------------------------------------------------
     footprint —— 楼栋四个角（厂区毫米），含 rotation
     顺序固定：西-南 → 东-南 → 东-北 → 西-北（顺时针）。
     顺序固定很重要：后面拿它生成东北面/西北面时按下标取边，
     顺序一变就是"侧面画到了另一条边上"。
     --------------------------------------------------------------- */
  function footprint(building) {
    var b = building || {};
    var hw = num(b.width) / 2, hd = num(b.depth) / 2;
    var local = [[-hw, -hd], [hw, -hd], [hw, hd], [-hw, hd]];
    var rho = num(b.rotation) * Math.PI / 180;
    var cs = Math.cos(rho), sn = Math.sin(rho);
    return local.map(function (p) {
      var ex = p[0], ny = p[1];
      return {
        x: num(b.cx) + (rho ? ex * cs + ny * sn : ex),
        y: num(b.cy) + (rho ? -ex * sn + ny * cs : ny)
      };
    });
  }

  /* ---------------------------------------------------------------
     faces —— 一栋楼要画的多边形（顶面 + 可见侧面），全部在**厂区毫米**层
     返回 [{ kind:'top'|'side', key:边下标, pts:[{x,y,z}...] }, ...]

     可见侧面的判据：该边的外法线与视点方向 (+1,+1) 点积 > 0。
     为什么是这个方向：投影里 v 随 (x+y) 单调增，屏幕越靠下越靠近视点，
     所以视点方向就是 (+x,+y)。四个边里恰好有两条满足（矩形、且旋转不
     超过 45° 太多时），这就是"能看见的两个立面"。
     --------------------------------------------------------------- */
  function faces(building, zBase, zTop) {
    var fp = footprint(building);
    var z0 = num(zBase), z1 = (zTop == null) ? z0 + 1000 : num(zTop);
    var out = [];

    /* ---- 双坡屋顶（2026-10-21，参考用户给的厂区效果图）----
       参考图里是**长条厂房 + 双坡金属屋顶 + 一条脊线**；原来这里是
       一个平顶面，远看像"一排灰色盒子"，员工认不出哪栋是哪栋。

       做法：把"1 个顶面"换成"2 个斜面"，脊线沿**长边**、整体抬高 rise。
       · 脊线沿长边：短边跨度的 8% 作为抬高（38m 跨 → 约 3m），
         与参考图那种缓坡接近；小于 800mm 时取 800，避免小楼没有坡度。
       · 两个斜面**按视线远近排序后**再 push：视点在西南上方，
         檐口中点 x+y 较大的那个离视点更远 → 先画，后画的近坡压在上面。
         不排序的话，远坡会盖住近坡，看着像"屋顶翻过来了"。 */
    var top = fp.map(function (p) { return { x: p.x, y: p.y, z: z1 }; });
    var span = Math.min(num(building.width), num(building.depth));
    var rise = Math.max(span * 0.08, 800);
    var seg = function (a, b2) {
      return Math.sqrt((a.x - b2.x) * (a.x - b2.x) + (a.y - b2.y) * (a.y - b2.y));
    };
    var ridgeMid = function (a, b2) {
      return { x: (a.x + b2.x) / 2, y: (a.y + b2.y) / 2, z: z1 + rise };
    };
    var longIsFirst = seg(top[0], top[1]) >= seg(top[1], top[2]);
    /* 每个候选斜面：[檐口两端点, 脊线两端点] */
    var slopes = longIsFirst
      ? [
          { eave: [top[0], top[1]], pts: [top[0], top[1], ridgeMid(top[1], top[2]), ridgeMid(top[0], top[3])] },
          { eave: [top[2], top[3]], pts: [top[2], top[3], ridgeMid(top[3], top[0]), ridgeMid(top[2], top[1])] }
        ]
      : [
          { eave: [top[1], top[2]], pts: [top[1], top[2], ridgeMid(top[2], top[3]), ridgeMid(top[1], top[0])] },
          { eave: [top[3], top[0]], pts: [top[3], top[0], ridgeMid(top[0], top[1]), ridgeMid(top[3], top[2])] }
        ];
    slopes
      .map(function (s2) {
        return {
          pts: s2.pts,
          /* 檐口中点：用来判断"哪坡更远"。视点在西南 ⇒ x+y 越大越远。 */
          far: (s2.eave[0].x + s2.eave[1].x) / 2 + (s2.eave[0].y + s2.eave[1].y) / 2
        };
      })
      .sort(function (a, b2) { return b2.far - a.far; })   /* 远的先画 */
      .forEach(function (s2, k) {
        out.push({ kind: "roof", key: k === 0 ? "roofFar" : "roofNear", pts: s2.pts });
      });

    // 四条边：i → i+1，外法线取"边方向逆时针转 90°"再按 (cx,cy) 校正朝向
    for (var i = 0; i < 4; i++) {
      var a = fp[i], b2 = fp[(i + 1) % 4];
      var mx = (a.x + b2.x) / 2 - num(building.cx);
      var my = (a.y + b2.y) / 2 - num(building.cy);
      /* 该边中点相对楼栋中心的方向 = 这条边的外法线（矩形、正放时精确）。
         视点在西南上方 ⇒ 近角是西南角 ⇒ 可见面满足 n·(−1,−1) > 0。
         （原先是 n·(+1,+1) > 0，可见面为东+北；改向时这条必须一起改，
         否则会把背面画在顶面上 —— 看起来像"翻过来的盒子"。） */
      if (mx + my >= 0) continue;          // 背离视点的边：画了也看不见
      out.push({
        kind: "side",
        key: i,
        pts: [
          { x: a.x, y: a.y, z: z0 }, { x: b2.x, y: b2.y, z: z0 },
          { x: b2.x, y: b2.y, z: z1 }, { x: a.x, y: a.y, z: z1 }
        ]
      });
    }
    return out;
  }

  /* ---------------------------------------------------------------
     fit —— 由全部楼栋的包围盒反算缩放 s 与平移，让图铺满画布
     只依赖数据，不写死任何像素：换厂区（8 栋或 20 栋）自动适配。
     --------------------------------------------------------------- */
  function fit(buildings, view) {
    var bs = buildings || [];
    var uMin = Infinity, uMax = -Infinity, vMin = Infinity, vMax = -Infinity;
    for (var i = 0; i < bs.length; i++) {
      var b = bs[i];
      /* 爆炸视图的 z 跨度不是"层高之和"，而是 (层数-1)×分离距离 ——
         两者差 4 倍，用错了整栋楼会被裁掉一半。 */
      var h = b.exploded
        ? Math.max(0, ((b.floors || []).length - 1)) * floorStep(b)
        : buildingHeight(b);
      var fp = footprint(b);
      for (var j = 0; j < fp.length; j++) {
        var p2d = project(fp[j].x, fp[j].y, 0);
        var pTop = project(fp[j].x, fp[j].y, h);
        track(p2d); track(pTop);
      }
    }
    if (!isFinite(uMin)) { uMin = 0; uMax = 1; vMin = 0; vMax = 1; }

    var W = num(view && view.width) || 800, H = num(view && view.height) || 600;
    var pad = PROJ.PAD;
    var s = Math.min((W - pad * 2) / Math.max(uMax - uMin, 1e-6),
                     (H - pad * 2) / Math.max(vMax - vMin, 1e-6));
    if (!isFinite(s) || s <= 0) s = 1;
    /* 居中而不是靠左上：靠左上时窄长条的画面会把空白全甩到右下，看起来像"没画满"。
       居中之后同一张图在任何视口比例下都在正中间，评审截图之间也好比对。 */
    return {
      s: s,
      uMin: uMin, vMin: vMin, uMax: uMax, vMax: vMax,
      offX: (W - (uMax - uMin) * s) / 2 - uMin * s,
      offY: (H - (vMax - vMin) * s) / 2 - vMin * s
    };

    function track(p) {
      if (p.u < uMin) uMin = p.u;
      if (p.u > uMax) uMax = p.u;
      if (p.v < vMin) vMin = p.v;
      if (p.v > vMax) vMax = p.v;
    }
  }

  /* toScreen —— 投影中间量 → 画布像素（含 L1/L2 的缩放平移 view） */
  function toScreen(u, v, view) {
    return { sx: u * num(view && view.s) + num(view && view.offX),
             sy: v * num(view && view.s) + num(view && view.offY) };
  }

  /* ---------------------------------------------------------------
     楼层总高（L1 体量用）—— 各层 height 相加，不做"层数 × 缺省层高"
     这么写是因为 18 个 FloorLevel 全都有 height，缺省值那条分支永远
     走不到（契约也把 defaults.floor_height 删了）。
     --------------------------------------------------------------- */
  function buildingHeight(building) {
    var fs = (building && building.floors) || [];
    var h = 0;
    for (var i = 0; i < fs.length; i++) h += num(fs[i].height);
    return h || (num(building && building.floor_count) || 1) * 8000;
  }

  /* ---------------------------------------------------------------
     pointInPoly —— 射线交叉法。屏幕坐标（y 向下也无所谓，只要一致）
     --------------------------------------------------------------- */
  function pointInPoly(px, py, pts) {
    var inside = false;
    for (var i = 0, j = pts.length - 1; i < pts.length; j = i++) {
      var xi = pts[i][0], yi = pts[i][1], xj = pts[j][0], yj = pts[j][1];
      if ((yi > py) !== (yj > py) &&
          px < (xj - xi) * (py - yi) / ((yj - yi) || 1e-9) + xi) inside = !inside;
    }
    return inside;
  }

  /* ---------------------------------------------------------------
     hitTest —— 屏幕点 → 楼栋（并告诉调用方命中的是哪一类面）

     为什么不做矩阵反解：(x,y,z) → (sx,sy) 是 3→2 的降秩映射，一个屏幕点
     的原像是一条三维直线；侧面上的 z 还是连续变化的，反解直接失效。
     正投影测试没有这个问题：正投影是函数，我们只是问"这个点落不落在
     某个已知多边形的像里"。

     入参 polys: [{ code, level, kind, pts:[[sx,sy]...], depth }] 已按
                "近 → 远"排好序（调用方排，这里只按顺序取第一个命中）。
     返回: 命中的那一条，或 null。
     --------------------------------------------------------------- */
  function hitTest(px, py, polys, inflate) {
    var grow = num(inflate) || 0;
    for (var i = 0; i < (polys || []).length; i++) {
      var it = polys[i];
      var pts = it.pts;
      if (grow && !bboxHit(px, py, pts, grow)) continue;   // 触摸热区扩展后仍要精测
      if (pointInPoly(px, py, pts) || (grow && bboxHit(px, py, pts, grow) && nearPoly(px, py, pts, grow))) {
        return it;
      }
    }
    return null;
  }

  function bboxHit(px, py, pts, grow) {
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (var i = 0; i < pts.length; i++) {
      if (pts[i][0] < x0) x0 = pts[i][0];
      if (pts[i][0] > x1) x1 = pts[i][0];
      if (pts[i][1] < y0) y0 = pts[i][1];
      if (pts[i][1] > y1) y1 = pts[i][1];
    }
    return px >= x0 - grow && px <= x1 + grow && py >= y0 - grow && py <= y1 + grow;
  }

  /* nearPoly —— 触摸热区：点在多边形外但离某条边 <= grow 也算命中。
     为什么需要：1366 屏上最小楼栋投影约 87×50 px，手指按不准。
     只对"多边形外面 6px 内"生效，不会把相邻楼栋的命中抢走（最小
     中心距 101 px，扩 6 px 安全）。 */
  function nearPoly(px, py, pts, grow) {
    for (var i = 0, j = pts.length - 1; i < pts.length; j = i++) {
      if (segDist(px, py, pts[j][0], pts[j][1], pts[i][0], pts[i][1]) <= grow) return true;
    }
    return false;
  }

  function segDist(px, py, x1, y1, x2, y2) {
    var dx = x2 - x1, dy = y2 - y1;
    var L = dx * dx + dy * dy;
    var t = L ? ((px - x1) * dx + (py - y1) * dy) / L : 0;
    t = Math.max(0, Math.min(1, t));
    var qx = x1 + t * dx - px, qy = y1 + t * dy - py;
    return Math.sqrt(qx * qx + qy * qy);
  }

  /* ---------------------------------------------------------------
     selfTest —— 纯数学的自检（不碰 DOM，可在浏览器控制台/验收脚本里跑）
     每条都带一个"如果公式写错就会红"的反例，不是走过场。
     --------------------------------------------------------------- */
  function selfTest() {
    var out = [];
    function ok(name, pass, detail) { out.push({ name: name, pass: !!pass, detail: detail }); }
    function near(a, b, tol) { return Math.abs(a - b) <= (tol == null ? 0.5 : tol); }

    // ① 虚构厂区坐标：独立计算出的期望值用于验证变换。
    var B8 = { cx: 50000, cy: 50000, width: 80000, depth: 60000, rotation: 0 };
    var F0 = { level: 0, height: 8000 };
    var ZF = { ox: 2000, oy: 2000 };
    var p = siteXY(B8, F0, ZF, { pos_x: 5000, pos_y: 4000 });
    ok("siteXY 演示区域 = (17000, 74000, 0)",
       near(p.x, 17000) && near(p.y, 74000) && p.z === 0,
       p.x + "," + p.y + "," + p.z);

    // ② y 方向翻转：pos_y 增大（向南）→ ySite 必须**减小**
    var p2 = siteXY(B8, F0, ZF, { pos_x: 5000, pos_y: 5000 });
    ok("siteXY y 翻转：pos_y +1000 → ySite −1000", near(p2.y, p.y - 1000), p2.y);

    // ③ 楼层 offset：2F 的同一位置 z 应加 8000，其余不动
    var p3 = siteXY(B8, { level: 1, height: 8000 }, ZF, { pos_x: 5000, pos_y: 4000 });
    ok("siteXY 2F 只抬 z，不移动 xy", p3.z === 8000 && near(p3.x, p.x) && near(p3.y, p.y),
       p3.x + "," + p3.y + "," + p3.z);

    // ④ 旋转反例（这是 v1 公式会红的那条）：局部正北，顺时针 90° → 正东
    //    楼栋 2000×2000、中心为原点 → 层内中心在 (ox,oy)=(1000,1000)。
    //    取 ox=1000 让 ex=0；取 oy=0 让「向北偏移」ny = 1000 − 0 = +1000（正北 1 m）。
    var BX = { cx: 0, cy: 0, width: 2000, depth: 2000, rotation: 90 };
    var pN = siteXY(BX, { level: 0, height: 0 }, { ox: 1000, oy: 0 }, null);
    ok("rotation=90° 局部正北 → 正东（旧公式会得到正西）",
       near(pN.x, 1000) && near(pN.y, 0), pN.x + "," + pN.y);

    // ④b 方位（用户 2026-10-18 拍板"北朝上"的可执行判据）：
    //     只改变 y（向北）时屏幕 v 必须变小；只改变 x（向东）时 u 变小、v 也变小。
    //     注意"北在上"不等于"北面的楼一定在别的楼上面" —— 屏幕高度取决于 x+y，
    //     所以方位断言只能在**同 x** 的两点之间比，楼栋之间要按 (cx+cy) 排。
    ok("方位：向北（只变 y）→ 屏幕 v 变小（北在上）",
       project(0, 1000, 0).v < project(0, 0, 0).v,
       project(0, 1000, 0).v.toFixed(1) + " < " + project(0, 0, 0).v.toFixed(1));
    ok("方位：向东（只变 x）→ u 变小且 v 变小（东在左上）",
       project(1000, 0, 0).u < project(0, 0, 0).u && project(1000, 0, 0).v < project(0, 0, 0).v,
       "u=" + project(1000, 0, 0).u.toFixed(1) + " v=" + project(1000, 0, 0).v.toFixed(1));

    // ⑤ 投影：三轴屏幕长度均为 1（等轴测定义），且互成 120°
    var ox = project(0, 0, 0), ux = project(1000, 0, 0), uy = project(0, 1000, 0);
    var lx = Math.hypot(ux.u - ox.u, ux.v - ox.v);
    var ly = Math.hypot(uy.u - ox.u, uy.v - ox.v);
    ok("投影：水平两轴屏幕长度均为 1（等轴测）",
       near(lx, 1, 1e-9) && near(ly, 1, 1e-9), lx.toFixed(9) + "/" + ly.toFixed(9));

    // ⑥ 可见面：正放矩形恰好 2 个侧面，且都贴着东北角（x+y 最大那侧）
    var fs = faces(B8, 0, 16000);
    var sides = fs.filter(function (f) { return f.kind === "side"; });
    var roofs = fs.filter(function (f) { return f.kind === "roof"; });
    /* ⚠ 2026-10-21 契约变化：顶面由 1 个改成 2 个（双坡屋顶）。
       原来的断言是 `fs.length === 3`（1 顶 + 2 侧），现在应为 4（2 坡 + 2 侧）。
       这不是"把数字改到能过"——它是**需要被记录的接口变化**：
       任何按 `kind === "top"` 取楼栋顶面的调用方，现在都取不到了（改成 "roof"）。
       当前唯一的消费方是 buildHitList，它不筛 kind，所以没受影响（已核）。 */
    ok("faces：正放 2 层楼 = 2 个坡面 + 2 个侧面", fs.length === 4 && sides.length === 2 && roofs.length === 2,
       "共 " + fs.length + " 面，侧面 " + sides.length + "，坡面 " + roofs.length);
    /* 屋顶必须是**坡**而不是平顶：脊线两端点的 z 要高于檐口。
       只数面数的话，把两个平面四边形当"两坡"交上来也能过 —— 这条才是实质判据。 */
    var hasRidge = roofs.every(function (r) {
      var zs = r.pts.map(function (p) { return p.z; });
      return Math.max.apply(null, zs) > Math.min.apply(null, zs) + 100;
    });
    ok("faces：坡面确实有高差（脊线高于檐口，不是两个平面）", hasRidge);
    /* 两侧坡的先后顺序：远坡必须先画（视点在西南，x+y 大者更远） */
    ok("faces：远坡先入列（后画的近坡压在上面，否则屋顶像翻过来）",
       fs.indexOf(roofs[0]) < fs.indexOf(roofs[1]));
    /* 几何判据而不是写面名：视点在西南上方 ⇒ 每个可见侧面的所有顶点都满足
       (x−cx) + (y−cy) < 0（贴西南半区）。写死"东侧/北侧"这种名字，
       改朝向时会漏改，而漏改的表现是"背面画在顶面上"，很显眼但你不知道是哪来的。 */
    var allSW = sides.every(function (s) {
      var mx = 0, my = 0;
      s.pts.forEach(function (q) { mx += q.x; my += q.y; });
      mx = mx / s.pts.length - B8.cx;
      my = my / s.pts.length - B8.cy;
      return (mx + my) < 1;                  // 侧面中点朝西南 = 朝向视点
    });
    ok("faces：可见侧面朝西南（视点在西南上方）", allSW);
    var hasNorth = sides.some(function (s) {
      return s.pts.every(function (q) { return q.y > B8.cy + 1; });
    });
    ok("faces：不该出现纯北面（符号翻回去会红）", !hasNorth);

    // ⑦ 遮挡排序键不含 z：2 层楼不能因为更高而被判成更远
    var k1 = depthKey(B8.cx, B8.cy);
    var v1 = project(B8.cx, B8.cy, 0).v;
    var v2 = project(B8.cx, B8.cy, 16000).v;
    ok("depthKey 与 z 无关，且 z 越大 v 越小（更高 = 屏幕上更靠上）",
       v1 > v2 && near(k1, v1, 1e-9), "v(0)=" + v1.toFixed(2) + " v(16m)=" + v2.toFixed(2));

    // ⑧ fit：包围盒铺满画布，且四边不越界
    var fitv = fit([B8], { width: 1000, height: 600 });
    var corners = footprint(B8).map(function (q) {
      return toScreen(project(q.x, q.y, 0).u, project(q.x, q.y, 0).v, fitv);
    });
    var minX = Math.min.apply(null, corners.map(function (c) { return c.sx; }));
    var maxX = Math.max.apply(null, corners.map(function (c) { return c.sx; }));
    ok("fit：单栋铺满且不越过左留白", minX >= PROJ.PAD - 0.6 && maxX <= 1000 - PROJ.PAD + 0.6,
       minX.toFixed(1) + ".." + maxX.toFixed(1));

    // ⑨ 命中测试：楼栋顶面中心点必须命中自己
    var topPts = fs[0].pts.map(function (q) {
      var pr = project(q.x, q.y, q.z);
      return [pr.u, pr.v];
    });
    var cxv = topPts.reduce(function (a, c) { return a + c[0]; }, 0) / topPts.length;
    var cyv = topPts.reduce(function (a, c) { return a + c[1]; }, 0) / topPts.length;
    var hit = hitTest(cxv, cyv, [{ code: "8#", kind: "top", pts: topPts }]);
    ok("hitTest：顶面中心命中 8#", hit && hit.code === "8#", hit ? hit.code : "null");
    // 明显的外点必须不命中（防止 pointInPoly 写反成"永远 true"）
    var miss = hitTest(cxv + 100000, cyv, [{ code: "8#", kind: "top", pts: topPts }]);
    ok("hitTest：远处点不命中（防止恒真）", miss === null, String(miss));

    return out;
  }

  function num(v) { var n = Number(v); return isFinite(n) ? n : 0; }

  /* ---------- 导出：唯一允许的全局，只有纯函数 ---------- */
  /* =====================================================================
     §2 场景与绘制（L1 厂区 / L2 楼层爆炸）
     ---------------------------------------------------------------------
     分工：这里只把"数据 + 视图"变成"屏幕多边形"，然后照着画；
     **状态仍在 twin.js 的 S 里**（谁在哪一级、选了什么、数据到没到）。
     所以本节的函数都是"给什么画什么"，不含任何 if (过没过期) 之类的业务判断
     —— 那种判断散到绘制里，就会出现"某一张卡的颜色和它的数字不一致"。
     ===================================================================== */

  function tp(pts, view) {                 // 世界点数组 → 屏幕点数组
    return pts.map(function (q) {
      var pr = project(q.x, q.y, q.z);
      var s = toScreen(pr.u, pr.v, view);
      return [s.sx, s.sy];
    });
  }

  /* sceneSite —— L1 场景：底影 / 楼栋各层三面体 / 标签锚点
     返回的面已按**远 → 近**排好（绘制顺序）；命中测试反过来取。 */
  function sceneSite(buildings, view) {
    var bases = [], faces_ = [], labels = [];
    (buildings || []).forEach(function (b) {
      var fp = footprint(b);
      bases.push({ code: b.code, kind: "base", pts: tp(fp.map(function (q) {
        return { x: q.x, y: q.y, z: 0 };
      }), view) });

      var floors = (b.floors && b.floors.length) ? b.floors : [{ level: 0, height: 8000 }];
      var zAcc = 0;
      floors.forEach(function (f) {
        var z0 = zAcc, z1 = zAcc + num(f.height);
        zAcc = z1;
        faces(b, z0, z1).forEach(function (face) {
          faces_.push({
            code: b.code, level: f.level, kind: face.kind,
            depth: depthKey(b.cx, b.cy), z: z0, pts: tp(face.pts, view)
          });
        });
      });

      // 标签锚点：顶面中心（投影后），DOM 卡片挂在这里
      var h = zAcc || buildingHeight(b);
      var pr = project(num(b.cx), num(b.cy), h);
      var sc = toScreen(pr.u, pr.v, view);
      labels.push({ code: b.code, x: sc.sx, y: sc.sy, w: 0, h: 0 });
    });

    faces_.sort(function (p, q) {
      if (p.depth !== q.depth) return p.depth - q.depth;
      if (p.z !== q.z) return p.z - q.z;
      return p.code < q.code ? -1 : (p.code > q.code ? 1 : 0);
    });
    return { bases: bases, faces: faces_, labels: labels };
  }

  /* floorStep —— L2 两层之间的视觉分离距离（mm）
     以**板自身的投影高度**为基准，而不是层高：按层高算出来只有 13.6 m，
     而板的投影高度是 (w+d)·sin30 = 55 m，间距只有 1/4 板高，两层几乎贴合，
     读起来像"一张被斜切的平面图"。这是看截图才发现的 —— 算式本身没有错，
     错的是"用哪个量当基准"。 */
  function floorStep(building) {
    var b = building || {};
    var fph = (num(b.width) + num(b.depth)) * PROJ.S30 / 1000;   // 板投影高度(m)
    var h0 = num(((b.floors || [])[0] || {}).height) / 1000;      // 层高(m)
    return Math.max(h0 * PROJ.KEX, fph * 0.72) * 1000;
  }

  /* sceneFloors —— L2 场景：每层一块底板 + 层内区域色块
     楼层沿 z 分离（KEX），零水平错位 —— 这是"同一栋楼的几层"唯一的强信号。 */
  function sceneFloors(building, view) {
    var bases = [], faces_ = [], zones = [], labels = [];
    if (!building) return { bases: bases, faces: faces_, zones: zones, labels: labels };
    var fs = building.floors || [];
    var bw = num(building.width), bd = num(building.depth);
    var plate = 400;                       // 底板视觉厚度(mm)：读作"板"而不是"块"
    /* 分离距离不能按层高算。按"层高 × KEX"算出来只有 13.6 m，而这块板的投影高度
       是 (w+d)·sin30 = 55 m —— 间距只有板高的 1/4，两层几乎贴在一起，
       读起来像"一张被斜切的平面图"，而不是剖轴测。
       正确做法：**以板自身的投影高度为基准**（fph 的 0.72 倍），层高只在
       单层特别高的楼里才起作用。这条是看截图才发现的，算式本身 "没错"。 */
    var stepM = floorStep(building);      // mm（函数内部已经把 m 换成 mm 了）

    fs.forEach(function (f) {
      var z0 = num(f.level) * stepM;      // ⚠ 不要再 ×1000：stepM 已是毫米，
      var zTop = z0 + plate;              //    多乘一次就是 63.5 km，整层飞出画布
      var fake = { cx: building.cx, cy: building.cy, width: bw, depth: bd, rotation: building.rotation };
      faces(fake, z0, zTop).forEach(function (face) {
        faces_.push({
          code: building.code, level: f.level, kind: face.kind,
          depth: 0, z: z0, pts: tp(face.pts, view)
        });
      });
      // 层号标签锚在底板左（西）侧，屏幕 X 固定对左，视觉上"一条柱子的几层"
      var lp = project(num(building.cx) - bw / 2, num(building.cy), zTop);
      var ls = toScreen(lp.u, lp.v, view);
      labels.push({ code: building.code, level: f.level, x: ls.sx, y: ls.sy,
                    w: 0, h: 0, kind: "floor" });

      (f.zones || []).forEach(function (z) {
        var x0 = num(building.cx) - bw / 2 + num(z.ox);
        var y1 = num(building.cy) + bd / 2 - num(z.oy);        // 北边（层内 oy 向南）
        var x1 = x0 + num(z.w);
        var y0 = y1 - num(z.h);
        var quad = [{ x: x0, y: y0, z: zTop }, { x: x1, y: y0, z: zTop },
                    { x: x1, y: y1, z: zTop }, { x: x0, y: y1, z: zTop }];
        var pts = tp(quad, view);
        zones.push({ code: z.code, name: z.name, kind: z.kind,
                     display_mode: z.display_mode, access: z.access,
                     level: f.level, pts: pts, depth: 0, z: zTop });
        var c = project((x0 + x1) / 2, (y0 + y1) / 2, zTop);
        var cs = toScreen(c.u, c.v, view);
        labels.push({ code: z.code, level: f.level, x: cs.sx, y: cs.sy,
                      w: 0, h: 0, kind: "zone", name: z.name, zoneKind: z.kind });
      });
    });
    return { bases: bases, faces: faces_, zones: zones, labels: labels };
  }

  /* ---------- 绘制 ---------- */
  function pathPoly(ctx, pts) {
    ctx.beginPath();
    for (var i = 0; i < pts.length; i++) {
      if (i) ctx.lineTo(pts[i][0], pts[i][1]); else ctx.moveTo(pts[i][0], pts[i][1]);
    }
    ctx.closePath();
  }

  /* drawScene —— 照 scene 画。style 是算好的颜色表（twin.js 从 CSS 变量取），
     这样浅色/深色主题切换时只需要重新取值再画一次，绘制代码里不出现色值。 */
  function drawScene(ctx, scene, style) {
    var st = style || {};
    // 底影
    (scene.bases || []).forEach(function (p) {
      pathPoly(ctx, p.pts);
      ctx.fillStyle = st.base || "rgba(0,0,0,.08)";
      ctx.fill();
    });
    // 楼栋/底板三面体。允许调用方按"状态"覆盖填色（L1 靠它做异常楼栋变红），
    // 但绘制函数本身不知道什么是状态 —— 它只问 topOf(f)/sideOf(f)。
    (scene.faces || []).forEach(function (f) {
      pathPoly(ctx, f.pts);
      var fill = f.kind === "top"
        ? (st.topOf ? st.topOf(f) : st.top)
        : (f.kind === "side" ? (st.sideOf ? st.sideOf(f) : st.side)
                             : (st.topOf ? st.topOf(f) : st.top));
      ctx.fillStyle = fill;
      ctx.fill();
      /* 状态色只做"一层薄罩"（overlay），不改底色：
         12 栋里 5 栋异常时，整块屏不会变成一片红 —— 这与皮肤既有约定
         "发光/高饱和是稀缺资源"是同一件事。 */
      var ov = st.overlayOf && st.overlayOf(f);
      if (ov) { ctx.fillStyle = ov; ctx.fill(); }
      if (st.lineOf) {
        ctx.strokeStyle = st.lineOf(f);
        ctx.lineWidth = f.kind === "top" ? 1.4 : 1;
        ctx.stroke();
      } else if (st.line) {
        ctx.strokeStyle = st.line; ctx.lineWidth = 1; ctx.stroke();
      }
    });
    // 区域色块（L2）
    (scene.zones || []).forEach(function (z) {
      pathPoly(ctx, z.pts);
      ctx.fillStyle = (st.zoneFill && st.zoneFill(z)) || "rgba(120,160,200,.18)";
      ctx.fill();
      ctx.strokeStyle = st.line || "rgba(150,200,255,.35)";
      ctx.lineWidth = 1;
      ctx.stroke();
    });
  }

  /* 导出：既挂到 window（浏览器里 twin.js 直接用 TwinSite），
     也走 module.exports（node 里跑 selfTest 用）。
     原来第一行直接写 `window.TwinSite = {...}`，在 node 里 require 会
     抛 ReferenceError: window is not defined —— 所以必须先建对象再分别挂。 */
  var TwinSite = {
    PROJ: PROJ,
    siteXY: siteXY,
    project: project,
    depthKey: depthKey,
    footprint: footprint,
    faces: faces,
    fit: fit,
    toScreen: toScreen,
    buildingHeight: buildingHeight,
    floorStep: floorStep,
    hitTest: hitTest,
    pointInPoly: pointInPoly,
    sceneSite: sceneSite,
    sceneFloors: sceneFloors,
    drawScene: drawScene,
    selfTest: selfTest
  };
  if (typeof window !== "undefined") { window.TwinSite = TwinSite; }
  return TwinSite;
})();

/* 允许 node 里直接 require 跑自测（不碰 DOM，所以能这么用）。
   `typeof module` 判断是必须的：浏览器里没有 module，直接写会抛 ReferenceError。 */
if (typeof module !== "undefined" && module.exports) { module.exports = TwinSite; }

