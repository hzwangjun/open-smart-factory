/* ============================================================================
   库位级槽位 —— 纯函数层
   ============================================================================
   ## 这个文件为什么存在

   库位三维视图要算三类东西：**几何槽位索引**、**数据 → 状态编码**、**色板不变式**。
   三样都必须能在**没有浏览器**的地方验：几何索引和状态判定是纯算术，
   色板也是纯算术，一律不该被绑在 three / DOM 上。
   所以抽到这里，`node static/js/ws_slots.test.js` 能跑。
   剩下的「往 GPU 塞颜色」「读渲染后的像素」才在 `ws_twin3d.js`（那需要真 WebGL）。

   ## 状态编码：**4 个填充档 + 2 个正交布尔**

       填充色通道  unbuilt / free / busy / warn     ← 只这 4 个，参与明度序
       斜纹通道    locked: bool                      ← 叠在任何填充之上
       角标通道    hasInnerStock: bool               ← 右下三角

   为什么锁定不给独立色档（这是第 4 轮口径收敛的关键）：
     原来「锁定」和「预警」抢同一个填充位，日间 `预警 4.46 > 锁定 4.39` 序反 0.07，
     三条调色路线全堵死（红→序反；橙 #f97316→分离度 1.05；浅红→预警变最淡）。
     把锁定**挪出**填充通道之后，填充只剩 4 个成员，两个主题全序自然成立，
     一个例外条款都不用写。例外条款是测试套件里最容易烂掉的东西。
     附带修掉一个现场问题：原来「有货且锁着」显示锁定色，把「这格有货」丢掉了；
     现在 = 占用色 + 斜纹，一格里两条信息都在。

   ## 范围声明（team-lead 裁定，写在这里比写在报告里活得久）

   本模块只决定颜色的**语义与取值**，不决定**绘制方式**：
     ✅ 定：哪一档是什么色、两主题各取什么值、档与档之间的明度关系、斜纹/角标是否叠。
     ❌ 不定：线宽、虚线样式、端点延长、几何形状、旋转、层级顺序。

   所以：
     · 网格线"能不能加粗"这件事**不在这里解决**（WebGL 把 `linewidth` 钳到 1，
       解法是换图元 —— 见 `GRID_GEOM`），本模块只规定"它必须是 quad"。
     · **暂停线（`<line>` 的 `stroke-width: 3.6` 语义）是例外，留在 `ws_twin3d.js` 原处。**
       把 `hex` 改写成 `rgba` 不叫"只换颜色"，它会把线宽语义一起丢掉 ——
       那是改父类的绘制约定，不在本模块范围内。

   ## 三条纪律

   1) **不依赖全局状态、不依赖 DOM、不依赖 three**。所有输入走参数，所有输出走返回值。
      理由不只是"好测"：只读探针 `window.RackView.debug()` 要**组合调用**这些函数，
      任何一处偷读全局，探针就必须在特定时机才能调 —— 那时它已经不是只读快照了。
   2) **算不出来给 null，不给近似值**。`null` 表示"这一次确实不知道"，
      `0` 表示"知道，值是 0"。断言里两者长得一样，语义差一个宇宙。

      ⚠ 但 `null` 本身**至少有三义**，对使用者的动作完全不同：
        ① 字段不存在        → "没做"        → 该补实现
        ② 存在但取不到      → "没验/降级"   → 该补取证
        ③ 取到了，值就是空  → "正常"        → 什么都不用做
        所以**光一个 `null` 不许上线**：每个可空数值必须带一个来源/状态位
        （本项目约定 `*_source ∈ {pixels, derived, unavailable}` 或等价的枚举）。
        `gridSource` 就是这个约定的第一个实例，照它的形状铺到其它可空字段。

        这个坑已经有实证：`seqInvariantColors` 曾经直接把字符串背景丢给 WCAG 公式，
        算出 `NaN`，而 **`NaN` 在 JSON 里序列化成 `null`** —— 报告里显示
        `{"free":null}`，看着像"还没测"，实际是算错了。
        看起来像缺失的值，实际可能是错的。看到 `null` 先问一句是哪种。
   3) **长度/范围不符一律抛可读错误，绝不静默截断**。截断的数组会让下游"少画几个格口"，
      而少画不报错 —— 这是本项目反复踩的同一类坑。

   ## 与 `asrs_params.js` 的关系

   `slotGrid(lib)` 由 `fv-rackscene` 在 `asrs_params.js` 里实现（**几何唯一来源**）。
   本文件不另写一份几何 —— 判据写两份必然漂移，这是本项目的老教训。
   本文件只定义"索引怎么算"这个契约，并在 `indexConvention()` 里把顺序写死成文档。
   ========================================================================= */
(function () {
  "use strict";

  /* ---------------- 枚举 ---------------- */

  /* 填充通道的 4 个成员。**顺序即判据短路顺序**：
       未建 → 预警 → 占用 → 空闲
     为什么顺序要写在这里而不是散落在 if 里：同一格可能同时满足多条判据
     （典型：qty>0 且 status='free'，既"占用"又"预警"），谁先谁后决定屏幕上是什么颜色。
     顺序只写一处，改的时候只有一处会改。

     ⚠ 锁定**不在**这个枚举里。它是 `locked` 布尔，叠在填充之上。
       别把 locked 编进枚举值 —— 那样 `warn + locked` 就需要第 5 个枚举值，
       而它本质上只是"预警色叠斜纹"。 */
  var STATES = {
    UNBUILT: "unbuilt",
    WARN: "warn",
    BUSY: "busy",
    FREE: "free"
  };
  var STATE_PRECEDENCE = [STATES.UNBUILT, STATES.WARN, STATES.BUSY, STATES.FREE];
  var STATE_VALUES = [STATES.UNBUILT, STATES.WARN, STATES.BUSY, STATES.FREE];

  /* 计入"预占"的任务类型与状态。
     ⚠ 这两个集合的出处是 `wms/models.py:520-523` 的注释原话：
       "占用的判据本来就是'有一条未完成的任务指向它'"。
     渲染层另立一套口径就是和模型打架，所以只抄这两个集合，不自己加
     （cancel/exception 不算、assigned 算，都是模型那边定的）。 */
  var RESERVE_TASK_TYPES = ["putaway", "move"];
  var RESERVE_TASK_STATES = ["pending", "assigned", "running"];

  /* 预警判据 E1/E2/E3 —— **闭集，任一命中即预警**。
     今天立库内 0 命中、全厂 1 命中（`WH-RAW/B-01`，E2，平库无坐标不上 3D），
     所以"立库里预警全灭"是正确状态，不是判据缺失。
     **不许造 failed 任务让它亮。**

     ⚠ `fault_code` 非空**不算预警**：改派过的任务会一直带着旧故障码
       （`WT-20261018-0005` 是 pending 但带 E01，属"失败后已改派"的历史码），
       标红会让每个改派过的任务常亮 —— 报警色变背景，真出事没人看。
       它只进 tooltip：`上次失败码 E01（已重派）`。 */
  var WARN_CODES = {
    E1: "E1 有失败任务（to_location 或 from_location = 本位）",
    E2: "E2 status=used 但 SUM(quantity)=0（登记占用、账上无货）",
    E3: "E3 SUM(quantity)>0 但 status=free（货已放上、状态没跟）"
  };

  /* 展开判据：格口屏幕投影最小边。低于这条就**不许展开**，一律灰板 + 侧栏明细。
     实测参考：A 库 9.8×10.4px（扣 52px 仪表带后）→ 可展开；
               四向库 5.7×3.8px → 永远灰板，就算主数据补全也不展开。
     这条不是优化，是**防噪点**：把"有数据"和"该展开"合成一个判断，
     就会出现"有数据 → 展开 → 一片读不清"，而且不报错。 */
  var MIN_CELL_PX = 9;

  /* 库标签。**这是显示名的唯一来源**，不许在 tooltip 里各拼一份。
     key 必须与 `ASRS_LIBRARIES` 的几何身份一致（`A` / `B` / `multi`），
     不是 `Location.zone`（那是巷道字母）、也不是 `code.split("-")[0]`。 */
  var LIBRARY_LABEL = { A: "A 库", B: "B 库", multi: "四向车库" };
  function libraryLabel(lib) {
    return LIBRARY_LABEL[lib] || String(lib) + " 库";
  }

  /* ---------------- 网格图元契约 ---------------- */

  /* 网格线**必须是 quad（细长矩形），不许是 LineSegments**。
     理由不是审美：WebGL 规范只要求 `LineBasicMaterial.linewidth` 支持 1.0，
     ANGLE/大多数驱动直接把 >1 钳到 1 —— 所以"加粗"这个直觉从来没生效过。
     更糟的是 1px 斜线抗锯齿会跨两像素各 50% 覆盖，**等效 alpha 减半**，
     于是所有基于线宽 1.5px 的 alpha 算术全部建在假前提上（这个坑本项目踩过三轮）。
     改成世界宽 0.068m 的 quad 后是实心覆盖，alpha 就是 alpha。

     `segments` **目前没有消费者**（`quadGridOk` 只校验 primitive /
     trianglesPerSegment / worldWidth / alpha），而且它的推导前提
     「展开排面数」从来没定过口径 —— 它的旧值 64 是 **17 层时代**算的
     （2×((13+1)+(17+1))）。层数按轻泡货改成 5 之后，这个数无论填多少都是猜：
     A 库是 4 排双深，「2 个排面」和「4 个排面」都说得通，分别是
     2×((13+1)+(5+1)) = 40 与 4×((13+1)+(5+1)) = 80。
     ⇒ **本轮有意不改数字**（改 40 也只是换一个没依据的猜测），
       见下面 `segments` 字段上的注释与 `ws_slots.test.js` 里对应的 skipItem。
       在"到底画几个排面"定下来之前，**谁也不要拿它当几何校验的期望值**。 */
  var GRID_GEOM = {
    primitive: "quad",
    trianglesPerSegment: 2,
    worldWidth: 0.068,                 // m
    /* ⚠ **这是过期值，且无消费者 —— 不要引用它做断言**（2026-11 复核）。
       64 = 2×((13+1)+(17+1))，来自**层数还是 17** 的时代；现在 A 库是 5 层。
       为什么不直接改成 40：40 的前提是"展开排面数 = 2"，而 A 库 4 排双深
       算 2 个还是 4 个排面，全项目没有定义过（4 个就是 80）。
       一个没定口径的数，填哪个都是猜 —— 所以保留原值 + 这条说明，
       等口径定了再改，并由那时的人把 `ws_slots.test.js` 的 skipItem 翻回真断言。 */
    segments: 64,
    /* 起点值。**起点用参数、终局用像素**：quad 是实心覆盖，和"1px 线抗锯齿后
       alpha 减半"不是同一个物理量，所以 .40 在 quad 上可能等效于原来线的 .8。
       终局由渲染后 readPixels 实测的有效对比度 ∈ [2.0, 2.6] 定，报测量值和取样点。

       ⚠ 日间不能沿用 `rgba(148,163,184,.60)`：实测只有 1.62（低于 2.0 下限），
         因为 #94a3b8 自己对 #f3f6fb 只有 2.37，alpha 再乘一次就掉下来了，
         **怎么调 alpha 都上不去**。日间基色必须换深一档 rgb(100,116,139) → 2.22。 */
    alpha: { night: 0.40, day: 0.60 },
    base: { night: "rgb(148,163,184)", day: "rgb(100,116,139)" }
  };

  /* 校验图元契约。`{primitive:'LineSegments'}` 必须红 —— 守的是
     "未来有人觉得用 LineSegments 更简单"。 */
  function quadGridOk(spec) {
    var s = spec || {};
    var checks = [];
    function add(n, ok, d) { checks.push({ name: n, ok: !!ok, detail: d || "" }); }
    add("图元是 quad", s.primitive === "quad",
      "primitive=" + s.primitive + (s.primitive === "LineSegments"
        ? "（linewidth 被 ANGLE 钳到 1，加粗无效；斜线抗锯齿还会让等效 alpha 减半）" : ""));
    add("每段 2 三角", s.trianglesPerSegment === 2, "trianglesPerSegment=" + s.trianglesPerSegment);
    add("世界宽 > 0", typeof s.worldWidth === "number" && s.worldWidth > 0, "worldWidth=" + s.worldWidth);
    var a = s.alpha || {};
    add("两主题各有 alpha", isNum(a.night) && isNum(a.day) && a.night > 0 && a.night < 1 && a.day > 0 && a.day < 1,
      "alpha=" + JSON.stringify(a));
    var bad = checks.filter(function (x) { return !x.ok; });
    return { ok: bad.length === 0, checks: checks, failed: bad.map(function (x) { return x.name; }) };
  }

  /* ---------------- 键 ---------------- */

  /* 库内唯一键：四元组。PM 的 #1 断言就是断它（"每个已建库位唯一命中"）。 */
  function gridKey(row, col, layer, depth) {
    return row + "," + col + "," + layer + "," + depth;
  }

  /* 全局唯一键：**必须带 warehouseId**。
     为什么不能只用四元组：两个仓都有 (1,1,1,1) 时，全局槽位表要么碰撞、
     要么靠前缀掩盖 —— 两种都是错的，而且碰撞不会报错，只会让一个库位
     悄悄覆盖另一个（表现出"少了一个库位"，没人查得出来）。 */
  function keyOf(slot) {
    if (!slot) return null;
    need(slot.warehouseId != null, "keyOf: slot.warehouseId 缺失（不允许用 library 代替）");
    need(slot.library != null, "keyOf: slot.library 缺失（不许从 zone/code 反推）");
    need(slot.row != null && slot.col != null && slot.layer != null && slot.depth != null,
      "keyOf: 四元组不完整（缺任何一维都不是有效槽位）");
    return slot.warehouseId + "|" + slot.library + "|" +
      gridKey(slot.row, slot.col, slot.layer, slot.depth);
  }

  /* ---------------- 索引 ---------------- */

  /* 索引顺序的**唯一约定**（`slotGrid().keys` 已交付，两边**必须一致**，且有断言核）：
       row 1..rows → depth 1..depths → layer 1..levels → col 1..cols
     比对方式（`ws_slots.test.js` 第 13 组）：**全量比对内容，不是只比长度** ——
     逐 i 解析 `keys[i]` 的 `row.depth.layer.col` 与 `indexToSlot(i, g)` 四元组相等。
     ⚠ 为什么强调"不只比长度"：长度对得上而顺序换了，是这条约定最坏的错法 ——
       它会让"第 100 个格口"画到另一个物理位置上，而两边任何自检都不会响。
     历史：这句话一度被删过，因为当时 `keys` 没交付、那句话**无人能验**；
     "不可校验的契约比没有契约更坏"。现在 `keys` 到了，条款恢复并带核对。
     为什么先 row 再 depth：外层（depth=1）与里层（depth=2）在同一条"排"上，
     把 depth 放在第二维，同一排的所有外层槽位索引是**连续的一段**，
     取外层就是取连续区间。反过来把 depth 放最后一维，外层就是"每隔 N 个取一个"，
     切起来全是碎片。 */
  function indexConvention() {
    return "row(major) > depth > layer > col(minor)";
  }

  function gridSize(g) {
    return g.rows * g.depths * g.levels * g.cols;
  }

  function slotToIndex(row, depth, layer, col, g) {
    need(g, "slotToIndex: 缺 grid");
    inRange(row, 1, g.rows, "row"); inRange(depth, 1, g.depths, "depth");
    inRange(layer, 1, g.levels, "layer"); inRange(col, 1, g.cols, "col");
    return (((row - 1) * g.depths + (depth - 1)) * g.levels + (layer - 1)) * g.cols + (col - 1);
  }

  function indexToSlot(i, g) {
    need(g, "indexToSlot: 缺 grid");
    var n = gridSize(g);
    need(Number.isInteger(i) && i >= 0 && i < n,
      "indexToSlot: 索引 " + i + " 越界（合法范围 0.." + (n - 1) + "）");
    var col = i % g.cols; i = (i - col) / g.cols;
    var layer = i % g.levels; i = (i - layer) / g.levels;
    var depth = i % g.depths;
    var row = (i - depth) / g.depths;
    return { row: row + 1, depth: depth + 1, layer: layer + 1, col: col + 1 };
  }

  /* ---------------- 展开决策（两个独立判断） ---------------- */

  /* **"数据是否存在"与"该不该展开"是两个判断，不许合成一个。**
     展开条件 = 该排有已建库位 **且** 该排格口投影 ≥ 9×9px。
     不满足后者的排，即使有数据也给灰板，数据走侧栏明细列表。

     为什么要 `cellPx` 必填：没有实测投影尺寸就决定展开，等于"凭感觉放大"。
     四向库格口 5.7×3.8px 展开后就是一片噪点，而且**不会报错** —— 只会有人说
     "看不清"。所以缺实测值直接抛，不接受"先展开看看"。

     返回：
       indices      要画的槽位索引（只含展开成功的排）
       rows         每排一条决策 {row, hasData, cellPx, expand, reason}
       depthsSkipped 被跳过的深位（里层，完全遮挡） */
  function visibilityPlan(g, opts) {
    need(g, "visibilityPlan: 缺 grid");
    opts = opts || {};
    var cellPx = opts.cellPx;
    need(cellPx != null, "visibilityPlan: 缺 cellPx（未实测投影尺寸不许决定展开）");
    var minEdge = isNum(cellPx) ? Number(cellPx) : Math.min(Number(cellPx.w), Number(cellPx.h));
    need(isNum(minEdge), "visibilityPlan: cellPx 解析不出最小边");

    var lod = opts.lod || 0;
    var step = lod === 0 ? 1 : (lod === 1 ? 2 : 4);
    var dataRows = opts.rows || range(1, g.rows);
    var depths = opts.depths || [g.outerDepth || 1];
    var sizeOk = minEdge >= MIN_CELL_PX;

    var rows = [], indices = [], skippedDepths = [];
    for (var ri = 1; ri <= g.rows; ri++) {
      var hasData = dataRows.indexOf(ri) >= 0;
      var expand = hasData && sizeOk;
      rows.push({
        row: ri, hasData: hasData, cellPx: round2(minEdge), expand: expand,
        reason: !hasData ? "无已建库位" :
          (!sizeOk ? "投影 " + round2(minEdge) + "px < " + MIN_CELL_PX + "px，给灰板 + 明细列表" : "可展开")
      });
      if (!expand) continue;
      for (var di = 0; di < depths.length; di++) {
        for (var layer = 1; layer <= g.levels; layer += step) {
          for (var col = 1; col <= g.cols; col++) {
            indices.push(slotToIndex(ri, depths[di], layer, col, g));
          }
        }
      }
    }
    /* 里层：即使有数据也不展开 —— 外层实体挡住绝大部分高度。
       实测推导（相机回退后的**现役**取景：方位角 36.25°、仰角 25.50°、fill 0.97）：
         · 抬升  = depthPitch × sin(仰角) = 1.2 × sin(25.50°) = 1.2 × 0.430515 = 0.5166 m
         · 格高  = cellH = 库高/层数 = 21.7/17 = 1.2765 m（A 库）
         · 抬升 0.5166 < 格高 1.2765 ⇒ 后一层的"露出带"（高 0.5166m）完全落在
           前一层**上一层**那个格子的覆盖面内 ⇒ 只有最顶一层的露出带无遮挡。
         · 可见   = 2 排 × 13 列 × 1 层 = 26 格
         · 完全遮挡 = 442 − 26 = 416 格（442 = 2排 × 17层 × 13列）
         · 遮挡率 = 416 / 442 = 94.1%（反向验算：100 − 26/442 = 100 − 5.9 = 94.1%）
       ⚠ **百分比是从 26/416 算出来的，不是手写的。** 26 和 416 是可复数的量，
         百分比只是它的商 —— 要改这个数先改 26/416，别单独调百分比。
       ⚠ 相机参数（fill / 仰角 / 画布宽高比）任一变化都必须重算本节，
         因为 sin(仰角) 直接进算式。
         **旧版本这里写的是 `sin(27.05°)=0.5458m` / 遮挡 `97.5%`** —— 27.05° 是
         **已撤回**的相机角度，而 97.5% 复算不上来（26/416 只对应 94.1%）。
         两处都是"手写的数与算出的数混排"留下的残留，读数的人会以为它跟 26/416
         一样是算出来的。这类残留最大的危害是：**它长得像实测值。**
       ⚠ 这还是**推导值不是断言值**，测试里不许当常量比 —— 期望值由被测代码自己算
         就恒为 0 偏差，永远绿。 */
    for (var d = 1; d <= g.depths; d++) {
      if (depths.indexOf(d) >= 0) continue;
      /* 文案里**不带百分比**：一个数只在一处维护（上面那段注释）。
         对看板的人来说"被外层挡住"是可行动的，"94.1%"不是。 */
      skippedDepths.push({ depth: d, reason: "里层，被外层实体遮挡（仅最顶一层部分可见）" });
    }
    return { indices: indices, rows: rows, depthsSkipped: skippedDepths, minCellPx: round2(minEdge), sizeOk: sizeOk };
  }

  /* 只要索引时的薄封装 —— 判断逻辑只有 `visibilityPlan` 一份，不许在这里重写。 */
  function visibleSet(g, opts) {
    return visibilityPlan(g, opts).indices;
  }

  /* ---------------- 状态解码（服务端位图 → 数组） ---------------- */

  /* 为什么是位图不是 JSON 数组：26952 格的明细 JSON ≈ 1.5MB/次；
     每格 1 字节的 base64 ≈ 25~32KB，gzip 后（大片同状态）通常 1~3KB。
     30 秒一轮、7×24 挂墙，这是唯一能接受的量级。

     ⚠ 三处**必须抛错**而不是"尽力而为"的地方：
       ① 非 base64 字符：`atob` 会抛，但 `Buffer.from(s,'base64')` **会静默丢字符**，
          两条路径行为不一致 —— 所以先自己正则校验，不靠底层实现。
       ② 长度不整除 4：说明上游拼串出错，解出来会短一截。
       ③ 解出字节数 ≠ 期望长度：这是最危险的一种，直接对应"少画/多画几个格口"。
          静默截断/补零都不会报错，只会让屏幕上的占用率看着差一点点。 */
  var B64_RE = /^[A-Za-z0-9+/]*={0,2}$/;

  function decodeSlots(b64, expectedLen) {
    need(typeof b64 === "string", "decodeSlots: 入参必须是字符串");
    need(Number.isInteger(expectedLen) && expectedLen > 0,
      "decodeSlots: expectedLen 必须是正整数（不知道期望长度就无法校验，不允许）");
    if (b64.length === 0) throw new Error("decodeSlots: 空串（期望 " + expectedLen + " 字节）");
    if (b64.length % 4 !== 0) {
      throw new Error("decodeSlots: base64 长度 " + b64.length + " 不是 4 的倍数，上游拼串有误");
    }
    if (!B64_RE.test(b64)) {
      throw new Error("decodeSlots: 含非 base64 字符（不允许静默丢弃）");
    }
    var bytes = _b64ToBytes(b64);
    if (bytes.length !== expectedLen) {
      throw new Error("decodeSlots: 解出 " + bytes.length + " 字节，期望 " + expectedLen +
        "（不允许截断或补零）");
    }
    return bytes;
  }

  function _b64ToBytes(b64) {
    if (typeof Buffer !== "undefined" && Buffer.from) {
      var buf = Buffer.from(b64, "base64");
      return new Uint8Array(buf.buffer, buf.byteOffset, buf.length);
    }
    var bin = atob(b64);          // 浏览器路径
    var out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  /* ---------------- 数据 → 状态编码 ---------------- */

  /* 预警判据（闭集）。入参是**已经取好的这一格的原始事实**，不做任何查询：
     查库是服务层的事，这里只做判据。
     rec.failed 的来源约定（后端契约）：
       `WarehouseTask.status='failed'` 且 (`to_location`=本位 或 `from_location`=本位)。
     注意 E1 **只看 status='failed'**，不看 `fault_code` 非空。 */
  function warnFlags(rec) {
    var out = [];
    if (!rec || !rec.hasLocation) return out;
    var failed = rec.failed || [];
    if (failed.length) {
      out.push({ code: "E1", detail: "失败任务 " + failed.length + " 条", tasks: failed });
    }
    var qty = num(rec.qty), st = rec.status;
    if (st === "used" && qty <= 0) {
      out.push({ code: "E2", detail: "登记占用但账上无货（status=used，库存 0）" });
    }
    if (qty > 0 && st === "free") {
      out.push({ code: "E3", detail: "货已放上但状态仍为空闲（库存 " + qty + "）" });
    }
    return out;
  }

  /* 单格判定。输出**只描述这一格**，不碰颜色也不碰几何：
     {
       state: 'unbuilt'|'warn'|'busy'|'free',
       sub:   'stock'|'reserved'|null,     // busy 的两个子形态（同色，tooltip 区分）
       locked: bool,                        // 正交：叠斜纹
       hasInnerStock: bool,                 // 正交：右下三角
       warn: [{code,detail}],               // 命中的预警判据（空数组 = 没命中）
       pending: [tasks],                    // 构成预占的那些任务
       reason: string
     } */
  function classifySlot(rec) {
    rec = rec || {};
    var inner = rec.inner;
    var hasInnerStock = inner ? innerMark(rec, inner) : false;

    /* ① 未建：没有 Location 记录。**优先级最高**，因为后面的判据全都依赖
       "这一格已经被建档"这个前提 —— 没建档的格子没有 status、没有库存、
       也不可能有任务指向它（有任务指向它的前提是它是个合法目标位）。
       顺带：未建格的 `locked` 必然是 false（没有记录就没有 status），
       但 `hasInnerStock` 可以是 true（外层未建、里层有货，双深库的经典形态）。 */
    if (!rec.hasLocation) {
      return {
        state: STATES.UNBUILT, sub: null, locked: false, hasInnerStock: hasInnerStock,
        warn: [], pending: [], reason: "无 Location 记录"
      };
    }

    var locked = rec.status === "locked";
    var qty = num(rec.qty);
    var warns = warnFlags(rec);
    var pend = reserveTasks(rec.pending);

    /* ② 预警：E1/E2/E3 任一命中。**优先于占用**，因为 E3 本身就可能带着 qty>0，
       而"状态没跟"这件事必须盖过"这格有货" —— 否则这批货在账上永远是错的。
       tooltip 里两者都会写出来（见 tooltipFor）。 */
    if (warns.length) {
      return {
        state: STATES.WARN, sub: qty > 0 ? "stock" : (pend.length ? "reserved" : null),
        locked: locked, hasInnerStock: hasInnerStock,
        warn: warns, pending: pend, qty: qty,
        reason: warns.map(function (w) { return w.code; }).join("+")
      };
    }

    /* ③ 占用：两个子形态，**同档同色同形状**，靠 tooltip 区分。
       这不是偷懒，是因为"有货"和"预占"在**决策上等价**（都不能再放货），
       而在**动作上不同**（一个去取、一个是任务要来）。颜色只编码"能不能放"，
       工具提示编码"为什么不能放"。
       为什么必须区分：拣货员看到"占用"会去那一格找货，若其实是预占
       （货还没到），他会扑空一趟 —— 这个代价比多读一行提示大。 */
    if (qty > 0) {
      return {
        state: STATES.BUSY, sub: "stock", locked: locked, hasInnerStock: hasInnerStock,
        warn: [], pending: pend, qty: qty, reason: "库存 " + qty + " > 0"
      };
    }
    if (pend.length) {
      return {
        state: STATES.BUSY, sub: "reserved", locked: locked, hasInnerStock: hasInnerStock,
        warn: [], pending: pend, qty: 0,
        reason: "无库存，但有 " + pend.length + " 条未完成上架/移入任务"
      };
    }
    return {
      state: STATES.FREE, sub: null, locked: locked, hasInnerStock: hasInnerStock,
      warn: [], pending: [], qty: 0,
      reason: locked ? "无库存、未锁定为假但人为锁定为真" : "无库存、无未完成任务、未锁定"
    };
  }

  /* 什么算"预占"。两个条件**都要**：类型在 putaway/move 里、状态未完成。
     逐个列出而不是一个正则，是为了让"漏了哪个状态"这件事一眼可见。 */
  function reserveTasks(pending) {
    if (!pending || !pending.length) return [];
    var out = [];
    for (var i = 0; i < pending.length; i++) {
      var t = pending[i] || {};
      if (RESERVE_TASK_TYPES.indexOf(t.type) < 0) continue;
      if (RESERVE_TASK_STATES.indexOf(t.status) < 0) continue;
      out.push(t);
    }
    return out;
  }

  /* 预占总量。用来在 tooltip 里说"预占 65kg"而不是"预占 2 条"——
     现场问的是"还会来多少货"，不是"有几张单"。 */
  function reservedQty(pending) {
    var list = reserveTasks(pending), s = 0;
    for (var i = 0; i < list.length; i++) s += num(list[i].qty);
    return s;
  }

  /* 里层标记：外层无货（或未建）**且**同 (row,col,layer) 的里层有货。
     ⚠ 不含"里层锁定""里层预警"—— 那不是这个角标的语义。
     一旦允许第二种语义，就需要第二种形状/第二种位置，那就是第 6 档，
     而"图例只有 5 行"是这套设计的地基（PM 砍掉"高占用"的同一理由）。 */
  function innerMark(outer, inner) {
    var o = outer || {}, i = inner || {};
    var outerEmpty = !o.hasLocation || num(o.qty) <= 0;
    return !!(outerEmpty && i.hasLocation && num(i.qty) > 0);
  }

  /* ---------------- tooltip ---------------- */

  /* tooltip 模板的唯一来源。**不许在别处再拼一份** —— 两份文案迟早不一致，
     而且不一致不报错，只在客户面前露出来。

     ⚠ 未建格口**不许拼库位编码**。上一版我按规则拼过 `A-01-01-05-01`，
       那是一条库里不存在的记录 —— 编一个出来会让读者以为它有主数据。
       未建只能用坐标表述：`A 库 R1 C1 L1 D2`。

     锁定不是状态，是**后缀**：`base + " · 已锁定（…）"`。
     这样"占用且锁定"能同时说清两件事。 */
  function tooltipFor(meta, cls) {
    meta = meta || {}; cls = cls || {};
    var where = libraryLabel(meta.library) +
      " R" + meta.row + " C" + meta.col + " L" + meta.layer + " D" + meta.depth;
    var lockSuffix = cls.locked ? " · 已锁定（人为锁定，不可派任务）" : "";
    var faultNote = faultCodeNote(cls.pending);

    if (cls.state === STATES.UNBUILT) {
      return where + " · 未建库位主数据 · 仅有设备清单几何，不能派任务";
    }
    if (cls.state === STATES.WARN) {
      var w = (cls.warn && cls.warn.length) ? cls.warn : [{ code: "?", detail: "判据未命中却标了预警" }];
      return where + " · 预警 · " + w.map(function (x) { return x.detail; }).join("；") +
        lockSuffix + faultNote;
    }
    if (cls.state === STATES.BUSY) {
      if (cls.sub === "stock") {
        var m = meta.material ? "（" + meta.material + "）" : "";
        var b = meta.batch ? "，批 " + meta.batch : "";
        return where + " · 占用 · 库存 " + num(meta.qty != null ? meta.qty : cls.qty) +
          (meta.unit || "") + m + b + lockSuffix + faultNote;
      }
      var p = (cls.pending && cls.pending[0]) || {};
      var typeLabel = p.type === "move" ? "移入" : "上架";
      var wait = p.createdAt ? "，待执行 " + humanAge(p.createdAt, meta.now) : "";
      var total = reservedQty(cls.pending);
      /* ⚠ 不能写"合计"。**「合计」会被读成"这格库存合计 65kg"，而库存是 0**，
         那 65kg 全是还没进来的（60 上架 + 5 移入）。这两个数在同一行里差着一个
         数量级，仓管按"合计"理解会跑去盘库。所以写"待入"。 */
      return where + " · 占用（预占）· 暂无库存 · 待入 " + total + " " + (p.unit || "") +
        "（" + (cls.pending || []).length + " 条未完成任务）：" +
        typeLabel + " " + (p.orderNo || "—") + " " + num(p.qty) + " " + (p.unit || "") +
        wait + lockSuffix + faultNote;
    }
    return where + " · 空闲 · 可放货" + lockSuffix + faultNote;
  }

  /* `fault_code` 非空的**历史码**只进 tooltip，不进预警判据（见 WARN_CODES 注释）。 */
  function faultCodeNote(pending) {
    if (!pending || !pending.length) return "";
    for (var i = 0; i < pending.length; i++) {
      var fc = pending[i] && pending[i].faultCode;
      if (fc) return " · 上次失败码 " + fc + "（已重派）";
    }
    return "";
  }

  /* 里层角标的附加句。**位置固定一句**，不许被别的分支吞掉：
     "里层状态未知"是必须说出口的信息 —— 省略会被读成"里层空着"，
     而双深库最经典的错就是照外层空位派任务，堆垛机到了才发现里层堵着。 */
  function innerMarkNote(outerMeta, innerMeta) {
    outerMeta = outerMeta || {};
    var where = libraryLabel(outerMeta.library) +
      " R" + outerMeta.row + " C" + outerMeta.col + " L" + outerMeta.layer;
    if (!innerMeta || !innerMeta.hasLocation) {
      return "里层 " + where + " D" + ((outerMeta.depth || 1) + 1) + " 状态未知（无主数据）";
    }
    if (num(innerMeta.qty) > 0) {
      return "里层 " + where + " D" + innerMeta.depth + " 有货 " + num(innerMeta.qty) +
        (innerMeta.unit || "") + "（" + (innerMeta.material || "物料未知") +
        "，批 " + (innerMeta.batch || "—") + "）· 双深位，上架前需确认内层";
    }
    return "里层 " + where + " D" + innerMeta.depth + " 空闲";
  }

  /* ---------------- 三类深位（灰板 / 已展开 / 里层有货） ---------------- */

  /* 为什么要有这个函数：灰板数量在这个项目里被三个人算出过 18 / 16 / 14 / 15 四个数。
     四个数都"有道理"，说明它**不该由人算** —— 必须由几何 + 实际记录算出。
     所以这里只给规则，不给数字。**任何"当前核对值是 N"都只作备注、不进断言**，
     而且 N 会随数据变 —— 断言只写三集合不交并（数字写进文档就会过期，而没人会
     想到回来改它）。

     分类规则（按深位 = 排 × 深）：
       该深位上**有记录** 且 depth 是外层 → 已展开外层（画格口）
       该深位上**有记录** 且 depth 是内层 → 里层有主数据（只有角标，不画格口）
       该深位上**没有记录**            → 灰板（一块盖住整个深位）

     ⚠ 一个容易漏的事实：某深位上"只有内层有记录"时，外层是**没记录**的，
       所以外层那一条要算灰板，而里层那一条算"里层有主数据"。两者不冲突，
       因为它们本来就是两个深位。
     ⚠ **"数据存在性"和"渲染必要性"是两件事**：`A|1|2` 这种深位必须出现在分类
       结果里（否则并集凑不满全集），但渲染层可以不画（完全遮挡且无主数据）。
       别把两件事合成一个判断 —— 合了将来数灰板对不上时会有人以为算错了。 */
  /* 未落户库位：**`library` 未知就是未知，默认值也是未知。**
     R17 的裁定，理由很具体：若默认成 A 库，三维视图会在 A 库那几格**点亮**它们，
     而其中 `depth=2` 的那条可能在四向库 —— 屏幕上就断言了一件我们明确知道不确定的
     事实。**这比不显示更糟：它会看起来像结论。**
     所以未落户的处置是：不进任何库的格口层、不参与任何库的统计、单独进"待落户"清单、
     图上不显示。人工赋值可以，但赋值人要能说出依据（图纸 / 现场 / 分区主数据）——
     **迁移里猜 = 造假；人工填并留依据 = 记录判断。**
     ⚠ 为什么不拿 `zone` / `code` 首段去推：它们能帮**人**去现场核，但推不出归属。
       实证：5 条记录的 `code` 首段与 `zone` **全部一致**，说明两个字段其实指同一件事
       （`zone` 是"仓库内部巷道/分区"），所以 code 首段是**分区名，不是库名**。 */
  /* 缺 `library` 的判定 —— **空字符串也算缺**。
     ⚠ 真实数据里这 7 条是 `library = ""`，不是 `null`。用 `== null` 判会漏掉它们：
       漏掉的后果不是"少判一条"，而是它们被当成**已落户**放进 resolved，
       然后在 `buildClassSets` 里匹配不到任何库 → **静默变成灰板**。
       屏幕上显示"那格没建"（一个完全正常的合法状态），真实情况是"归属未知"。
       这正是判据 30：**"没有"、"不知道"、"应该有但没有"必须能区分。**
       同类事故的形状都一样：**静默通过比抛错危险** —— 空图最像"数据问题"，
       排查方向直接跑偏。 */
  function isBlankLibrary(v) {
    return v == null || String(v).trim() === "";
  }

  /* 坐标是否落在该库几何内。返回 null（合法）或 {text, allow}。
     为什么要单独一步：不校验就放进 resolved，`buildClassSets` 拿
     `library|row|depth` 去对几何键，对不上就当"没有记录"→ 灰板 → 静默降级。
     **越界是"非法"，缺 library 是"未知"，两者处置相反**（未知不许修数据，非法必须修）。 */
  function outOfRange(r, g) {
    var dims = [
      { name: "row", v: r.row, max: g.rows },
      { name: "col", v: r.col, max: g.cols },
      { name: "layer", v: r.layer, max: g.levels },
      { name: "depth", v: r.depth, max: g.depths }
    ];
    for (var i = 0; i < dims.length; i++) {
      var d = dims[i], n = Number(d.v);
      if (!isFinite(n) || n < 1 || n > d.max || Math.floor(n) !== n) {
        return { text: d.name + "=" + JSON.stringify(d.v) + "（该库 " + d.name + " ∈ 1.." + d.max + "）",
          allow: "1.." + d.max };
      }
    }
    return null;
  }

  /* 把记录分成**四类**，不是两类（判据 30）。
     ------------------------------------------------------------------------
       ① resolved   已落户且坐标合法      → 才能进格口层
       ② unresolved **缺 library（未知）** → 归属未定，等客户/现场确认；
                                            **不许修数据**（改了就是用推测覆盖未知）
       ③ rejected   **坐标越界 / 库不存在（非法）** → 必须修数据
       ④ （灰板）   **合法的空位** —— 不是记录，是几何全集里没有被覆盖的深位

     ⚠ 为什么必须分四类而不是"有记录 / 没记录"两类：
       当只有两栏时，「未知」**没有位置可放**，于是它自动变成「非法」——
       `id=65` 就是这样被误判成"数据错"的。**分类缺一栏，结论就错一个方向。**
       `unresolved[].why` 与 `rejected[].why` 是**两句话**，处置方向相反。

     ⚠ `grids` 是**必填**。不给几何就无法判断坐标是否越界，而"无法判断"
       不许降级成"合法" —— 那等于把一个未知量默认成通过。

     `whyKind` 取值：`unknown-library`（①）/ `unknown-library-id`、`out-of-range`（③）。
     机器判据看 `whyKind`，人看 `why`。 */
  function splitRecords(records, grids) {
    need(Array.isArray(records), "splitRecords: records 必须是数组");
    need(Array.isArray(grids) && grids.length > 0,
      "splitRecords: 缺 grids —— 不给几何就无法判断坐标是否越界，" +
      "而『无法判断』不许降级成『合法』。调用方必须显式传几何（判据 30）。");

    var byLib = {};
    for (var gi = 0; gi < grids.length; gi++) byLib[grids[gi].library] = grids[gi];

    var resolved = [], unresolved = [], rejected = [];

    for (var i = 0; i < records.length; i++) {
      var r = records[i] || {};
      /* 公共字段：**不含 library** —— 未落户条目里出现 library 键就等于赋了值。
         （"有条目但没值"和"有条目且偷偷赋了值"必须是两件事。） */
      var base = {
        row: r.row, col: r.col, layer: r.layer, depth: r.depth,
        code: r.code == null ? null : r.code,
        zone: r.zone == null ? null : r.zone,
        status: r.status == null ? null : r.status,
        qty: num(r.qty)
      };

      if (isBlankLibrary(r.library)) {
        base.whyKind = "unknown-library";
        base.why = "缺 library（null / undefined / 空字符串都算缺）：分区名 ≠ 库名" +
          "（code 首段与 zone 同义），无法确定归属。" +
          "**缺一个字段就不能去判另一个字段的对错** —— 此条既不能判合法也不能判非法，等现场确认。";
        unresolved.push(base);
        continue;
      }

      var g = byLib[String(r.library)];
      if (!g) {
        base.library = r.library;
        base.whyKind = "unknown-library-id";
        base.why = "库不存在：几何里没有 library=" + JSON.stringify(r.library) +
          " 这个库（可用：" + Object.keys(byLib).join(" / ") + "）";
        rejected.push(base);
        continue;
      }

      var bad = outOfRange(r, g);
      if (bad) {
        base.library = r.library;
        base.whyKind = "out-of-range";
        base.why = "坐标越界：该库几何里不存在 " + bad.text + " —— 必须修数据";
        rejected.push(base);
        continue;
      }

      resolved.push(r);
    }
    return { resolved: resolved, unresolved: unresolved, rejected: rejected };
  }

  function buildClassSets(grids, records) {
    need(Array.isArray(grids), "buildClassSets: grids 必须是数组");
    records = records || [];

    var byLib = {};
    for (var gi = 0; gi < grids.length; gi++) byLib[grids[gi].library] = grids[gi];

    var have = {};                      // "lib|row|depth" → true
    var rejected = [];                  // **到达了但无法归位** —— 不许静默降级成灰板
    for (var i = 0; i < records.length; i++) {
      var r = records[i];
      need(r && !isBlankLibrary(r.library),
        "buildClassSets: 记录缺 library（`null` / `undefined` / **空字符串** 都算缺 —— " +
        "真实数据里就是 `library = \"\"`）。不许从 zone/code 反推，也不许默认成 A 库 —— " +
        "先用 splitRecords(records, grids) 把未落户 / 无法归位的挑出去，它们不进任何库的格口层");

      var g = byLib[String(r.library)];
      var bad = g ? outOfRange(r, g)
        : { text: "library=" + JSON.stringify(r.library) + "（grids 里没有这个库）" };
      if (bad) {
        /* 关键：**不写进 have**，并且**单独收进 rejected**。
           旧版这里是"对不上就当没有记录"，于是越界记录 → 该深位落进灰板 →
           屏幕显示"那格没建"（合法状态），真实情况是"数据非法"。
           **缺陷的表现是一个完全正常的状态**，这是最难查的一类。 */
        rejected.push({
          library: r.library, row: r.row, col: r.col, layer: r.layer, depth: r.depth,
          code: r.code == null ? null : r.code,
          why: "无法归位：" + bad.text
        });
        continue;
      }
      have[r.library + "|" + r.row + "|" + r.depth] = true;
    }
    var expandedOuter = [], innerStocked = [], grayBoard = [], all = [];
    for (var gj = 0; gj < grids.length; gj++) {
      var gg = grids[gj];
      var outer = gg.outerDepth || 1;
      for (var row = 1; row <= gg.rows; row++) {
        for (var d = 1; d <= gg.depths; d++) {
          var k = gg.library + "|" + row + "|" + d;
          all.push(k);
          if (!have[k]) grayBoard.push(k);
          else if (d === outer) expandedOuter.push(k);
          else innerStocked.push(k);
        }
      }
    }
    /* 三段恒等式的第三项在这里暴露：调用方必须能读到「到达了但无法归位」。
       判据：**"没有"（灰板）、"不知道"（unresolved）、"应该有但没有"（rejected）
       三者能被分别数出来** —— 合成一个数就再也查不出"静默降级"。 */
    return {
      expandedOuter: expandedOuter, innerStocked: innerStocked,
      grayBoard: grayBoard, allDepthKeys: all, rejected: rejected
    };
  }

  /* 不交并：并集 = 全集、两两交集为空。
     **不用算术相加（a+b+c = 总数）**：那个式子允许"某深位同时进了两个集合、
     另一个深位谁都没管"，加出来照样等于总数，但错得毫无提示。
     不交并能同时抓住"漏"和"重"两种错。 */
  function disjointUnionOk(allKeys, sets) {
    var owner = {}, overlaps = [], missing = [];
    var names = Object.keys(sets);
    for (var ni = 0; ni < names.length; ni++) {
      var list = sets[names[ni]] || [];
      for (var i = 0; i < list.length; i++) {
        var k = list[i];
        if (owner[k] === undefined) owner[k] = names[ni];
        else overlaps.push({ key: k, in: [owner[k], names[ni]] });
      }
    }
    for (var ai = 0; ai < allKeys.length; ai++) {
      if (owner[allKeys[ai]] === undefined) missing.push(allKeys[ai]);
    }
    var extra = Object.keys(owner).filter(function (k) { return allKeys.indexOf(k) < 0; });
    return {
      ok: !overlaps.length && !missing.length && !extra.length,
      overlaps: overlaps, missing: missing, extra: extra
    };
  }

  /* ---------------- 色板不变式 ---------------- */

  /* 为什么用「不变式」而不是「写死的对比度区间」：
     色值一定会被调（这个项目四轮里改了 11 个色值）。写死区间的后果是可预测的：
     有人调色 → 测试红 → 他去改断言里的数字 → 没人知道当初为什么是那个数。
     不变式描述的是**关系**（谁比谁亮、隔多远），色值怎么改都成立。

     唯一保留的绝对数是「未建网格线 ∈ [2.0, 3.0)」——因为"看不见"是缺陷，
     **"太清楚"也是缺陷**（见 UNBUILT_MAX），"不够好看"不是缺陷。 */

  /* 相邻档分离度下限。**全工程只此一处定义**，测试只引 `S.SEP_MIN`，不许再写字面量
     （否则又是三处真值，改一处忘两处）。

     ⚠ 这个值中途被口头改成 1.25，随后**退回 1.15**。教训不是"1.25 太严"，
       而是：**一条比规格更严的断言，会让测试代替规格做决定。** 将来有人按 1.15
       调出一组合规色（比如某对 1.18），测试红、文档说合格 —— 他到底改测试还是
       改色？没人答得上来。这种"两边都对、结果冲突"的局面，比任何单个数字更贵。
       （1.25 在这套色板上也确实过不了：日间「预警↔占用」是 6 对里最薄的一对。
       当时为迁就它把日间占用改深，被驳回 —— 那个色本身不坏，但**理由不能拴在
       一个被收回的阈值上**：将来有人一查 1.25 已作废，就会推出"那个色也能退回去"。）

     ⚠ 六对的具体比值**不写在这里**。理由刚踩过：数字写进注释就会跟常量各自漂移，
       而注释不会跟着报警。要数值就看测试输出 —— 它每次跑都打印 6 对＋余量。
       「最紧的一对是谁」也只**打印 + 换位置时打 ⚠**，**不判红**：那是事实、不是要求，
       世界里某一对被拉得更开时，测试不该红（那会训练人去改断言）。 */
  var SEP_MIN = 1.15;

  /* 未建可见性的**双向**边界。
     下限 2.0：看不见就是缺陷（观众得能看出"这里有个格子但没建"）。
     **上限不写死一个数，用两个界里更紧的那个**：
       · 推导界 `空闲 / SEP_MIN`（夜间 2.687 / 日间 2.645）—— 它保证"未建"永远比
         "空闲"淡一档，且**跟着空闲色自动走**，改了空闲不用回来改这里；
       · 语义界 3.0 —— 「未建」的语义是"这一格不存在"，它必须刻意低于可辨识填充的观感。
         画得太清楚，观众会把"不存在的格口"读成"空着的格口"，会有人去那儿派任务。
         那不是配色问题，是把业务语义画错了。
     今天推导界更紧（2.687 < 3.0），所以 3.0 是**兜底**；将来抬空闲色之后（空闲 > 3.45）
     就轮到语义界起作用。两个都保留，详情里把两个界都打出来。
     ⚠ 这是本项目第一条「要求某色不许够清晰」的断言。
       半年后一定有人把它当 bug 修掉，所以理由必须写在断言旁边，不能只写在报告里。 */
  var UNBUILT_MIN = 2.0;
  var UNBUILT_MAX = 3.0;

  /* 锁定斜纹的符号色。**与填充反向**：夜间浅条、日间深条。
     为什么反向：斜纹压在填充之上，同色同向等于没画。**一个 hex 通吃四档必然在某一端失效**
     —— 亮填充上需要深斜纹、暗填充上同一个深色就没了。所以这是**结构问题不是调色问题**，
     按主题分两支，两支都必须过 `hatchOverFillOk`。

     ⚠ `status: "pending"` —— **色值待确认**，而且"缺什么"已经变过一次，必须记对：
         之前：**缺样本**（全库 `locked` 0 条）→ 无从验证；
         现在：**有样本、缺渲染** —— seed 已有 2 条真实 locked 库位（一条有货 200、
               一条零库存），但格口层还没有实例（`setSlotStates` 的 `applied` 恒为 0），
               颜色写不进去，所以"真实底色下的像素实测"仍做不了。
               **性质已从「输入缺口」变成「实现缺口」。**
       这一条极容易记错：**"样本到位了"不等于"这一档验过了"。** 现在把它改成
       `confirmed`，等于把"实现没落地"混成"已经验过"。
       按 PM 的口径：先用不变式锁住行为（≥ `SEP_MIN`），等渲染落地后用
       **它的真实底色**定值并补像素实测；在那之前不许"造一个锁定库位来试色"
       （造出来的用例会掩盖"这一档从没被真实数据穿过"这件事）。
       判据层把这一条单列进「未取证」，不计入通过。 */
  var HATCH = {
    night: "rgba(241,245,249,0.50)",
    day: "rgba(15,23,42,0.35)",
    status: "pending",
    /* 斜纹只会落在"有记录"的格子上；未建没有记录，`locked` 对它恒为 false
       （见 slotContract：unbuilt 却 locked=true 直接判非法）。
       所以这里只需验 free / warn / busy 三档。 */
    fills: ["free", "warn", "busy"]
  };

  /* 填充通道**全序**（4 个成员，两主题都必须成立）：
       未建 < 空闲 < 预警 ≤ 占用
     为什么现在能写全序而上一版不能：上一版「锁定」和「预警」抢同一个填充位，
     日间 `预警 4.46 > 锁定 4.39` 序反 0.07，怎么调色都堵不住。
     锁定挪到斜纹通道之后冲突的**根源**不存在了，所以不需要例外条款。
     （例外条款是测试套件里最容易烂掉的东西：三个月后没人记得它为什么在那儿。）

     未建的对比度**没有填充色可算** —— 它是一条 quad 网格线，
     有效对比度只能靠渲染后取像素实测。所以要求调用方把实测值传进来；
     传 null 就是"还没测"，那这一条必须 **FAIL 而不是 Skip**。
     理由：Skip 会在报告里长得像 PASS，而这正是"未建档根本看不见"
     这类缺陷最容易被放过去的地方。

     ## `measured.gridContrast` 必须带来源（`gridSource`）

     它是个**标量**，判据本身分不出它是 `readPixels` 量出来的，还是某人用 alpha
     推出来的。而这两者的差别是实质的：夜间 alpha `.45` 推得 2.42、`.40` 推得 2.16、
     日间用错基色推得 1.62 —— **三个数都"过"或"不过"不同，但他们都长得像"实测"**。

     所以契约是：
       · 真实渲染侧调用点**必须**传 `gridSource: "pixels"`，且值是 `readPixels` 量的；
       · `"derived"` = 用公式/alpha 推出来的（**合法但要进「未取证」**，不许当通过）；
       · 不声明 / 其它任何值 → 按"来源不明"处理，同样进「未取证」；
       · **不许**把推导值填进去再标 `pixels`（那等于给判据发假证）。

     合法值只有这三个词：`pixels` / `derived` / 缺省。要加新来源（`offscreen`、
     `screenshot` 之类）必须先告诉 QA —— 否则他会当成"未取证"，而你以为是漏验。

     反过来说：判据层不改、也不会去猜来源 —— 标量进来就出不去了，历史丢了就找不回。 */
  function seqInvariantColors(legend, measured) {
    need(legend, "seqInvariantColors: 缺 legend");
    measured = measured || {};
    var bg = measured.bg;
    need(bg, "seqInvariantColors: 缺 measured.bg（没有背景色就算不出对比度）");
    /* bg 允许传字符串或 [r,g,b]。**必须在这里统一解析**：上一版直接用了入参，
       调用方传字符串时 relLuminance 拿到 "#0b1220" 会算出 NaN，
       而 NaN 在 JSON 里序列化成 null —— 报告里看着像"没测"，实际是算错了。
       （这条是单测第 8 组抓出来的，记在这里免得再犯。） */
    bg = parseColor(bg);
    need(legend.locked === undefined,
      "seqInvariantColors: legend 里不该有 locked —— 锁定是斜纹层不是填充档" +
      "（`#94a3b8` 这一档已取消，见文件头注释）");

    var c = {};
    ["free", "busy", "warn"].forEach(function (k) {
      need(legend[k], "seqInvariantColors: legend 缺 " + k);
      c[k] = contrastRatio(parseColor(legend[k]), bg);
    });
    var gv = measured.gridContrast;
    c.unbuilt = (isNum(gv) && isFinite(gv)) ? Number(gv) : null;

    var checks = [];
    function add(name, ok, detail) { checks.push({ name: name, ok: !!ok, detail: detail || "" }); }
    /* "软检查"= 记录但不算失败。目前只有一处：网格线的**像素实测**还没做
       （要等渲染层能 readPixels）。用合成值代跑时必须留下这一行，
       否则报告里"双主题全绿"会让人以为像素也验过了 —— 那正是
       "Skip 长得像 PASS" 的变种。软检查会被汇总到「未取证」里，不会被吞掉。
       用词：**「未取证」= 计划里有、这次没拿到**（要写清为什么拿不到）；
       「未覆盖」读起来像"计划里没有"，那是另一回事，别混用。 */
    function soft(name, pending, detail) { checks.push({ name: name, ok: !pending, soft: !!pending, detail: detail || "" }); }

    if (c.unbuilt === null) {
      add("灰阶序", false, "缺未建网格线的像素实测值（measured.gridContrast）");
      add("未建可见性", false, "缺未建网格线的像素实测值（不允许用公式代替实测）");
      add("未建上限", false, "缺未建网格线的像素实测值（不允许用公式代替实测）");
      add("分离度·未建→空闲", false, "缺未建网格线的像素实测值");
    } else {
      add("灰阶序",
        c.unbuilt < c.free && c.free < c.warn && c.warn <= c.busy,
        "未建 " + fix(c.unbuilt) + " < 空闲 " + fix(c.free) + " < 预警 " + fix(c.warn) +
        " <= 占用 " + fix(c.busy));
      /* 双向边界拆成两条 check，不合并成一条区间式断言 ——
         合并之后"太淡"和"太清楚"报同一个名字，看报告的人得回去猜是哪种。 */
      add("未建可见性", c.unbuilt >= UNBUILT_MIN,
        "实测 " + fix(c.unbuilt) + " >= " + fix(UNBUILT_MIN) + "（低于此值看不见）");
      /* 未建上限 = 推导界与语义界里更紧的那个（见 UNBUILT_MAX 的注释）。
         两个界都打进 detail，否则"红了"的时候看不出是哪个界起的作用。 */
      var capDerived = c.free / SEP_MIN;
      var cap = Math.min(capDerived, UNBUILT_MAX);
      add("未建上限", c.unbuilt < cap,
        "实测 " + fix(c.unbuilt) + " < " + fix(cap) + "（推导界 空闲/SEP_MIN = " +
        fix(capDerived) + "，语义界 " + fix(UNBUILT_MAX) + "；取更紧的那个。" +
        "超了会把'不存在的格口'画成'空着的格口'—— 语义画错）");
      add("分离度·未建→空闲", c.free / c.unbuilt >= SEP_MIN,
        fix(c.free / c.unbuilt) + " >= " + SEP_MIN);
    }
    add("分离度·空闲→预警", c.warn / c.free >= SEP_MIN, fix(c.warn / c.free) + " >= " + SEP_MIN);
    /* ⚠ 这一对（预警↔占用）是**最容易变薄**的一对：它是全套里唯一"看错有后果"的
       相邻档 —— 左边是故障、右边是有货，混了会派人去错的库位。所以任何一次调色
       都可能先把它压到阈值边。
       **改占用色或预警色之前必须先跑这条**，否则会同时破「占用最亮」和「分离度」。
       余量具体是多少不写死在这儿：见 detail 与测试输出（写进注释的数会漂）。 */
    add("分离度·预警→占用", c.busy / c.warn >= SEP_MIN,
      fix(c.busy / c.warn) + " >= " + SEP_MIN + "（日间余量薄，改色前先跑）");
    add("占用最亮", c.busy >= Math.max(c.free, c.warn) && (c.unbuilt === null || c.busy >= c.unbuilt),
      "占用 " + fix(c.busy) + " >= max(空闲,预警" + (c.unbuilt === null ? "" : ",未建") + ")");
    soft("网格线像素实测", measured.gridSource !== "pixels",
      measured.gridSource === "pixels"
        ? "readPixels 实测值"
        : (measured.gridSource == null
          ? "调用方**未声明** gridSource（缺省按未取证处理）；" +
            "当前值 " + (c.unbuilt === null ? "—" : fix(c.unbuilt)) + " 来源不明"
          : "调用方声明来源为 «" + measured.gridSource + "»，不是 readPixels；" +
            "当前用该值 " + (c.unbuilt === null ? "—" : fix(c.unbuilt)) + " 代跑"));

    var bad = checks.filter(function (x) { return !x.ok && !x.soft; });
    var softList = checks.filter(function (x) { return x.soft; });
    return {
      ok: bad.length === 0, checks: checks, contrasts: c,
      failed: bad.map(function (x) { return x.name; }),
      pending: softList.map(function (x) { return x.name; })
    };
  }

  /* 两主题各跑一遍，**且先断言"主题真的切了"**。
     不这么做的后果：两次都在同一主题上跑、两次都过，报告里看起来"双主题已验证"。
     抓法有三条：底色必须不同、空闲色必须不同、网格线实测值必须不同（至少一条成立。
     这里要求前两条**同时**成立 —— 底色相同 = 根本没切主题；空闲色相同 = 只切了背景）。 */
  function themePairInvariant(pair) {
    need(pair && pair.night && pair.day, "themePairInvariant: 需要 night / day 两套");
    var night = seqInvariantColors(pair.night.legend,
      { bg: pair.night.bg, gridContrast: pair.night.gridContrast, gridSource: pair.night.gridSource });
    var day = seqInvariantColors(pair.day.legend,
      { bg: pair.day.bg, gridContrast: pair.day.gridContrast, gridSource: pair.day.gridSource });

    var checks = [];
    function add(n, ok, d) { checks.push({ name: n, ok: !!ok, detail: d || "" }); }
    var bgN = parseColor(pair.night.bg), bgD = parseColor(pair.day.bg);
    var sameBg = bgN[0] === bgD[0] && bgN[1] === bgD[1] && bgN[2] === bgD[2];
    add("主题真的切了·底色", !sameBg,
      sameBg ? "两次跑的底色相同（" + fixNum(bgN) + "）—— 双跑其实是同一套" : "底色不同");
    add("主题真的切了·空闲色", pair.night.legend.free !== pair.day.legend.free,
      night.contrasts.free === day.contrasts.free
        ? "空闲色对比度相同（" + fix(night.contrasts.free) + "）—— 可能只切了背景"
        : "空闲色不同");
    add("夜间全序", night.ok, JSON.stringify(night.failed));
    add("日间全序", day.ok, JSON.stringify(day.failed));

    var bad = checks.filter(function (x) { return !x.ok; });
    return {
      ok: bad.length === 0, checks: checks, night: night, day: day,
      failed: bad.map(function (x) { return x.name; }),
      pending: night.pending.concat(day.pending).filter(function (v, i, a) { return a.indexOf(v) === i; })
    };
  }

  /* 斜纹可辨度：斜纹压在**它自己的那个填充**上，要跟那个填充拉开。
     为什么不能只算"斜纹对底色"：斜纹画在填充之上，底色早被填充盖住了 ——
     拿底色当参照会算出一个屏幕上根本不存在的对比度。 */
  function hatchOverFillOk(hatchRGBA, legend) {
    need(legend, "hatchOverFillOk: 缺 legend");
    var checks = [];
    function add(n, ok, d) { checks.push({ name: n, ok: !!ok, detail: d || "" }); }
    HATCH.fills.forEach(function (k) {
      need(legend[k], "hatchOverFillOk: legend 缺 " + k);
      var fill = parseColor(legend[k]);
      var striped = compositeOver(hatchRGBA, fill);
      var cr = contrastRatio(striped, fill);
      add("斜纹压在「" + k + "」上可辨", cr >= SEP_MIN,
        fix(cr) + " >= " + SEP_MIN + "（斜纹 " + hatchRGBA + " 压在 " + legend[k] + " 上）");
    });
    var bad = checks.filter(function (x) { return !x.ok; });
    return { ok: bad.length === 0, checks: checks, failed: bad.map(function (x) { return x.name; }) };
  }

  /* 形态不变式单独一个函数：它验的是"有没有填充/有没有描边/有几个色片"，
     与颜色数值无关，混进 seqInvariantColors 会让那个函数的入参变成两种东西。 */
  function shapeInvariantOk(shape) {
    shape = shape || {};
    var checks = [];
    function add(n, ok, d) { checks.push({ name: n, ok: !!ok, detail: d || "" }); }
    add("未建无填充", shape.unbuiltHasFill === false, "unbuiltHasFill=" + shape.unbuiltHasFill);
    add("未建无描边", shape.unbuiltHasStroke === false, "unbuiltHasStroke=" + shape.unbuiltHasStroke);
    add("空闲有填充", shape.freeHasFill === true, "freeHasFill=" + shape.freeHasFill);
    add("空闲有描边", shape.freeHasStroke === true, "freeHasStroke=" + shape.freeHasStroke);
    /* "填充 + 描边"是"有主数据"的**唯一视觉 token**。
       图例一旦需要写"除了…"，五档就守不住了。 */
    add("锁定是纹理层不是色档", shape.lockedHasOwnColor === false,
      "lockedHasOwnColor=" + shape.lockedHasOwnColor + "（#94a3b8 那一档已取消）");
    var lr = shape.legendRows || {};
    add("图例仍是 5 行 = 4 色片 + 1 纹理样片",
      lr.color === 4 && lr.hatch === 1,
      "color=" + lr.color + " hatch=" + lr.hatch);
    var bad = checks.filter(function (x) { return !x.ok; });
    return { ok: bad.length === 0, checks: checks, failed: bad.map(function (x) { return x.name; }) };
  }

  /* ---------------- 颜色 / 对比度 ---------------- */

  function parseColor(v) {
    if (Array.isArray(v)) return v.slice(0, 3);
    need(typeof v === "string", "parseColor: 只接受字符串或数组");
    var s = v.trim();
    var m = /^#([0-9a-fA-F]{3})$/.exec(s);
    if (m) {
      var h3 = m[1];
      return [parseInt(h3[0] + h3[0], 16), parseInt(h3[1] + h3[1], 16), parseInt(h3[2] + h3[2], 16)];
    }
    m = /^#([0-9a-fA-F]{6})$/.exec(s);
    if (m) {
      var h = m[1];
      return [parseInt(h.substr(0, 2), 16), parseInt(h.substr(2, 2), 16), parseInt(h.substr(4, 2), 16)];
    }
    m = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/.exec(s);
    if (m) return [Number(m[1]), Number(m[2]), Number(m[3])];
    throw new Error("parseColor: 认不出的颜色 " + JSON.stringify(v));
  }

  function relLuminance(rgb) {
    function ch(x) {
      x = x / 255;
      return x <= 0.04045 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
    }
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2]);
  }

  function contrastRatio(a, b) {
    var x = relLuminance(a), y = relLuminance(b);
    var hi = Math.max(x, y), lo = Math.min(x, y);
    return (hi + 0.05) / (lo + 0.05);
  }

  /* 半透明色合成到背景上。**斜纹和网格线的对比度必须走这一步**：
     `rgba(148,163,184,.45)` 本身不是颜色，合成后才是屏幕上真正看到的那一色。
     直接拿 alpha 当"更淡的颜色"去算对比度，会算出偏高的数。 */
  function compositeOver(rgbaStr, bg) {
    var m = /^rgba\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*\)$/.exec(String(rgbaStr).trim());
    if (!m) return parseColor(rgbaStr);
    var a = Number(m[4]);
    return [
      a * Number(m[1]) + (1 - a) * bg[0],
      a * Number(m[2]) + (1 - a) * bg[1],
      a * Number(m[3]) + (1 - a) * bg[2]
    ];
  }

  /* ---------------- CSS 变量读取 ---------------- */

  /* 色值只从 CSS 变量读，不在 JS 里再存一份。
     为什么：主题切换是 CSS 变量的事，JS 里存一份就会"切了日间、3D 还是夜间的色"，
     而且不报错（这个坑在 `setTheme()` 里已经踩过一次）。
     变量名契约（`#wmsScreen` 上定义）：
       --w-slot-free / --w-slot-busy / --w-slot-warn
       --w-slot-grid（rgba）/ --w-slot-free-edge / --w-slot-hatch
     缺任何一个返回 null 并列出缺失项 —— 不给默认色。
     给默认色的后果是"色板没接上也照样画"，那比画错更难发现。 */
  var CSS_VARS = {
    free: "--w-slot-free",
    busy: "--w-slot-busy",
    warn: "--w-slot-warn",
    grid: "--w-slot-grid",
    freeEdge: "--w-slot-free-edge",
    hatch: "--w-slot-hatch"
  };

  function legendFromCSS(style) {
    if (!style || typeof style.getPropertyValue !== "function") return null;
    var out = {}, missing = [];
    Object.keys(CSS_VARS).forEach(function (k) {
      var v = style.getPropertyValue(CSS_VARS[k]);
      v = v ? v.trim() : "";
      if (!v) { missing.push(CSS_VARS[k]); out[k] = null; }
      else out[k] = v;
    });
    out.missing = missing;
    out.ok = missing.length === 0;
    return out;
  }

  /* ---------------- 探针契约 ---------------- */

  /* QA 的断言全靠只读探针。这里把"探针必须有哪些字段"写成数据，
     由 `probeContract()` 校验。
     为什么允许"多字段"却不允许"少字段"：少字段 = 断言没依据（必须红）；
     多字段 = 实现方后来加了诊断信息，没有破坏契约，不该红。
     `nullable` 的字段：未知时必须给 null。给 0 / 空数组会让
     "没实现"和"实现正确但值是 0"无法区分 —— 这是探针最容易犯的错。 */
  /* ------------------------------------------------------------------------
     探针契约：**字段清单由实现生成，不在这里手写。**

     ⚠ 历史教训（2026-10-22，`qa-polish` 实测）：这里原来手写了 10 个字段
       （viewport / camera / slotGrid / keyOf / slots / materialColors / classSets /
        rendererInfo / disposed / raf），而 `WsTwin3D.debug()` 真实返回 15 个，
       **两个集合完全不相交、没有任何实现返回那 10 个**。
       后果不是"少校验几个字段"，是照它写的断言会在 `undefined` 上**静默通过**，
       得到一串永远绿的断言 —— 等你三个月后加字段时，没人会发现当年那些一条都没跑。

       判据：**没有实现者的契约，比没有契约更坏。**
       没有契约时人会去看实现；有契约时人会相信契约。

     ⚠ 2026-11 复核：**这条契约今天没有实现者。**
       `ws_twin3d.js` 已在 `155e16c` 退役（文件已删），而接手的新内核
       `ws_asrs_scene.js::WsAsrsScene.debug()` 返回的是
       lib/name/cells/left/why/drawCalls/camera/modelBox/wholeUnreg/tokens/instances/insets，
       与下表**集合完全不相交**。也就是说下面这些字段现在**没有任何 debug() 返回它们**。

       按本文件自己写的判据「没有实现者的契约，比没有契约更坏」，
       这份清单此刻应该是"待重建"状态而不是"生效契约"。但**删不删是契约 owner 的决定**
       （删掉 18 个字段会让依赖它的探针套件一起塌），所以这一轮只把事实写在这里，
       并把 `source` 改成实话。谁要重建这条契约：以新内核 `debug()` 的真实返回为准，
       重写下表 + 让测试从源码解析后**双向**比对（漂了要红在那个"哪边少了谁"上）。
       在那之前**不要照这张表写新断言** —— 会在 `undefined` 上静默通过。

     字段形状（来自**旧实现**，2026-10-22 实测，现无实现者）：
       dark: boolean · bg: string|null · steel/beam/stacker/conveyor/led: string
       ground: string|null · fogColor: string|null · size: [w,h] · zoom: number
       pickables: number · slotLayer: object · perf: object|null · frame: object */
  var PROBE_SOURCE = "（无实现者）原 static/js/ws_twin3d.js → WsTwin3D.debug()，" +
    "该文件已于 155e16c 退役；新内核 ws_asrs_scene.js::WsAsrsScene.debug() " +
    "返回的字段与下表不相交 —— 重建前不要照此表写断言";
  var PROBE_FIELDS = [
    { name: "dark", type: "boolean" },
    { name: "bg", type: "string", nullable: true },
    { name: "steel", type: "string" },
    { name: "beam", type: "string" },
    { name: "stacker", type: "string" },
    { name: "conveyor", type: "string" },
    { name: "led", type: "string" },
    { name: "ground", type: "string", nullable: true },
    { name: "fogColor", type: "string", nullable: true },
    { name: "size", type: "array" },
    { name: "zoom", type: "number" },
    { name: "pickables", type: "number" },
    { name: "slotLayer", type: "object" },
    /* 光照校准三个数（`fv-rackscene` 2026-10-22 加）：`space` / `cal` / `gainDay` /
       `dayDeclared` / `dayRendered`。色板改了而实测值没重量 ⇒
       `dayDeclared ≠ ground`，这条由验收侧断言。**本套件只做类型校验** ——
       它是浏览器真值，Node 里拿不到。 */
    { name: "light", type: "object" },
    { name: "perf", type: "object", nullable: true },
    { name: "frame", type: "object" },
    /* 下面四个由 `fv-rackscene` 2026-10-22 加（他声明停止编辑那一版 `fd8076480a6a`）。
       ⚠ 这份清单是**声明**，唯一真值是实现的返回 —— 测试从源码解析键名双向比对，
       实现加了字段而这里没加，会红在「实现里也没有漏声明的字段」那一条上。
       所以：**加字段的人要顺手加这里**，否则你会在别人的套件里看到一条与你无关的红。 */
    { name: "viewport", type: "object" },   /* { w, h, dpr, bw, bh } 视口与像素比 */
    { name: "camera", type: "object" },     /* { azimuthDeg, elevationDeg, fill, radiusFactor } 声明值 */
    { name: "classSets", type: "object" },  /* { expandedOuter, innerStocked, grey, hatchShown, unresolved } */
    /* ⚠ `disposed` 是**两态**：活的时候是 `false`（boolean），dispose 之后是对象
       `{ disposed: true, viewport: null, camera: null, classSets: null }`。
       这里按"活探针"声明为 boolean —— 契约的类型校验只对活探针有意义；
       释放后的形状由验收侧（浏览器段）断言，Node 里拿不到。 */
    { name: "disposed", type: "boolean" }
  ];

  function probeContract(probe) {
    var problems = [];
    if (!probe || typeof probe !== "object") {
      return { ok: false, problems: ["探针不存在或不是对象"] };
    }
    PROBE_FIELDS.forEach(function (f) {
      if (!(f.name in probe)) { problems.push("缺字段 " + f.name); return; }
      var v = probe[f.name];
      if (v === null) {
        if (!f.nullable) problems.push(f.name + " 为 null，但该字段不允许 null");
        return;
      }
      var t = f.type === "array" ? (Array.isArray(v) ? "array" : typeof v) : typeof v;
      if (t !== f.type) problems.push(f.name + " 类型应为 " + f.type + "，实际 " + t);
    });
    return { ok: problems.length === 0, problems: problems };
  }

  /* 探针里每个 `slots[]` 元素的契约。
     守两件事：① state 只有 4 个取值 —— `locked` / `occupied` 这两个**旧枚举值**
     必须被拒（否则前端按旧口径写的代码能一直跑，直到有人看颜色发现不对）；
     ② locked / hasInnerStock 必须是布尔，不许用 0/1 或 undefined 蒙过去。
     规则：`state==='unbuilt'` 时 locked 必须为 false（没记录就没有 status）。 */
  function slotContract(slot) {
    var problems = [];
    if (!slot || typeof slot !== "object") return { ok: false, problems: ["slot 不是对象"] };
    var st = slot.state;
    if (STATE_VALUES.indexOf(st) < 0) {
      problems.push("state=" + JSON.stringify(st) + " 不在 " + JSON.stringify(STATE_VALUES) +
        (st === "locked" || st === "occupied" ? "（旧 5 档枚举，已废止：锁定是斜纹层）" : ""));
    }
    if (typeof slot.locked !== "boolean") problems.push("locked 必须是布尔，实际 " + typeof slot.locked);
    if (typeof slot.hasInnerStock !== "boolean") problems.push("hasInnerStock 必须是布尔，实际 " + typeof slot.hasInnerStock);
    if (st === "unbuilt" && slot.locked === true) problems.push("unbuilt 却 locked=true（无记录就没有 status）");
    return { ok: problems.length === 0, problems: problems };
  }

  /* ---------------- 小工具 ---------------- */

  function need(cond, msg) { if (!cond) throw new Error(msg); }
  function num(v) { var n = Number(v); return isFinite(n) ? n : 0; }
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function fix(x) { return (Math.round(x * 100) / 100).toFixed(2); }
  function fixNum(a) { return a.map(function (x) { return Math.round(x); }).join(","); }
  function round2(x) { return Math.round(x * 100) / 100; }
  function range(a, b) { var o = []; for (var i = a; i <= b; i++) o.push(i); return o; }
  function inRange(v, lo, hi, name) {
    need(Number.isInteger(v) && v >= lo && v <= hi,
      name + "=" + v + " 越界（合法 " + lo + ".." + hi + "）");
  }

  /* 相对时间。为什么不用 Date.now() 直接算：测试要能钉死时间，
     否则"1h12m"这类断言在跑测试的那一刻就漂了。 */
  function humanAge(iso, nowMs) {
    if (!iso) return "—";
    var t = (iso instanceof Date) ? iso.getTime() : Date.parse(iso);
    if (!isFinite(t)) return "—";
    var now = isNum(nowMs) ? nowMs : Date.now();
    var s = Math.max(0, Math.round((now - t) / 1000));
    if (s < 60) return s + "s";
    var m = Math.floor(s / 60);
    if (m < 60) return m + "m";
    return Math.floor(m / 60) + "h" + (m % 60 ? (m % 60) + "m" : "");
  }

  var API = {
    STATES: STATES,
    STATE_PRECEDENCE: STATE_PRECEDENCE,
    STATE_VALUES: STATE_VALUES,
    RESERVE_TASK_TYPES: RESERVE_TASK_TYPES,
    RESERVE_TASK_STATES: RESERVE_TASK_STATES,
    WARN_CODES: WARN_CODES,
    CSS_VARS: CSS_VARS,
    GRID_GEOM: GRID_GEOM,
    HATCH: HATCH,
    SEP_MIN: SEP_MIN,
    UNBUILT_MIN: UNBUILT_MIN,
    UNBUILT_MAX: UNBUILT_MAX,
    MIN_CELL_PX: MIN_CELL_PX,
    /* 键与索引 */
    gridKey: gridKey, keyOf: keyOf, indexConvention: indexConvention,
    gridSize: gridSize, slotToIndex: slotToIndex, indexToSlot: indexToSlot,
    /* 展开决策 */
    visibilityPlan: visibilityPlan, visibleSet: visibleSet,
    /* 网格图元 */
    quadGridOk: quadGridOk,
    /* 数据 → 状态 */
    decodeSlots: decodeSlots, classifySlot: classifySlot, warnFlags: warnFlags,
    reserveTasks: reserveTasks, reservedQty: reservedQty,
    innerMark: innerMark, tooltipFor: tooltipFor, innerMarkNote: innerMarkNote,
    /* 三类深位 */
    buildClassSets: buildClassSets, disjointUnionOk: disjointUnionOk,
    splitRecords: splitRecords,
    /* 色板不变式 */
    seqInvariantColors: seqInvariantColors, themePairInvariant: themePairInvariant,
    shapeInvariantOk: shapeInvariantOk, hatchOverFillOk: hatchOverFillOk,
    legendFromCSS: legendFromCSS,
    /* 颜色 */
    parseColor: parseColor, relLuminance: relLuminance,
    contrastRatio: contrastRatio, compositeOver: compositeOver,
    /* 探针 */
    probeContract: probeContract, slotContract: slotContract,
    PROBE_FIELDS: PROBE_FIELDS, PROBE_SOURCE: PROBE_SOURCE, isBlankLibrary: isBlankLibrary,
    /* 杂项 */
    humanAge: humanAge, libraryLabel: libraryLabel
  };

  if (typeof module !== "undefined" && module.exports) module.exports = API;
  if (typeof window !== "undefined") window.WsSlots = API;
})();
