/* ============================================================================
   `ws_slots.js` 的纯函数单测 —— node 直接跑，不需要浏览器、不需要 Django
   ============================================================================
   用法：`node static/js/ws_slots.test.js`
       退出码 0 = 全部通过 / 1 = 有失败
       汇总行分三栏：**通过 / 失败 / 未取证**。「未取证」= 计划里有、这次没拿到，
       不计入通过，交付前必须清零（并写明为什么拿不到）。

   ## 这个文件在守什么

   1) 索引与键的恒等性（PM 断言 #1 的地基）
   2) **"数据是否存在"与"该不该展开"是两个判断** —— 有数据但格口 <9×9px 必须不展开
   3) 4 个填充档 + 2 个正交布尔（`locked` 叠斜纹、`hasInnerStock` 右下三角）
   4) 预警判据 E1/E2/E3 是闭集，且 `fault_code` 非空**不算**预警
   5) 三类深位的不交并 —— 并**自证会红**（伪造重叠 / 漏一个）
   6) 色板不变式：填充通道全序、两主题各跑一遍、**先断言主题真的切了**
   7) 网格线图元必须是 quad —— 静态扫描守"未来有人觉得 LineSegments 更简单"

   ## 关于期望值的纪律

   每一条自证都必须是**故意把输入改坏、然后断言它会红**。
   从没红过的守卫等于没有守卫 —— 这条在本项目里已经有实证：
   PM 的「5 档填充 ≥3:1」永远过不了（空闲必须低对比），而它写了三轮没人发现。

   ## ⚠ 2026-11-01：这份文件曾经是**死的**（第 1345 行起全部没跑过）

   它原样裸读 `ws_twin3d.js` 的源码来比对探针契约字段；那个模块在 `155e16c` 退役后
   （大屏中间那块换成 `asrs_scene` 内核 + 适配层 `ws_asrs_scene.js`），
   `node static/js/ws_slots.test.js` 直接 ENOENT **崩在第 1345 行** ——
   后面 700 多行、上百条断言**一次都没执行过**，而文件还躺在目录里，看起来像有覆盖。
   `tools/check.sh` 也没引用它，所以从那一刻起没有任何东西会发现这件事。

   现在的处理（每一处都写了"原来为什么那样写"）：
     · 读文件包 try/catch，缺文件 → 那一段进**「跳过」栏**（不算通过、也不算失败）；
     · 探针契约里 4 条「契约 === 实现」无从比对 → 跳过，接手方见那条明细；
     · `GRID_GEOM.segments` 与库几何漂了（64 vs 40）→ 跳过 + 报 owner（源码不归本套件改）；
     · 层数按行业值改 5/5/12、B 改双深（`b7d5ca7` / 用户口述）→ **oracle 更新、夹具重建**；
     · 标称 27,076 / 差额 124 = 56 + 68 那 7 条 → **删除**（`404203a` 把标称清成 null）；
     · `static/js/ws_slots.test.js` 已加入 `tools/check.sh`（与 `check.ps1` 同步），
       不加进去它会再死一次。
   ========================================================================= */
"use strict";

var fs = require("fs");
var path = require("path");
var S = require("./ws_slots.js");

var pass = 0, fail = 0, failures = [], pendings = [], skips = [];

function ok(name, cond, detail) {
  if (cond) { pass++; return; }
  fail++;
  failures.push(name + (detail ? "  → " + detail : ""));
}
function eq(name, got, want) {
  var g = JSON.stringify(got), w = JSON.stringify(want);
  ok(name, g === w, "got " + g + " want " + w);
}
function throws(name, fn, re) {
  try { fn(); } catch (e) {
    ok(name, re ? re.test(e.message) : true, "message = " + e.message);
    return;
  }
  ok(name, false, "应当抛错但没有抛");
}
/* 取"第一条"，**永不抛**。
   --------------------------------------------------------------------------
   为什么必须有它：`ok` / `eq` 失败**不会中止执行**，所以"上一条断言失败"之后
   代码还会照跑。此时若紧接着是 `arr[0].why`，而 `arr` 恰好是空的 →
   `TypeError` → **整个套件中断，连汇总行和已经红掉的清单都不打**。
   于是那条本该解释问题的红，被一次崩溃抹掉了，而**崩看起来像环境问题** ——
   环境问题是所有人都会先跳过的那一类（本项目的既有判据：
   **变异应该是「干净的红」，不是「崩」**）。

   ⚠ 静态检查里有一条：断言代码中不许出现 `[0].` 直接取值，一律走 `first()`。 */
function first(a) { return (a && a.length ? a[0] : null) || {}; }
/* 会计恒等式 —— **差额直接印出来**，读的人不用自己减。
   失败文案形如：`收到 8 条，已落户 0 + 未落户 7 = 7，差额 1 条去向不明`
   为什么不用 `eq`：`eq` 只会说 "got 7 want 8"，人要自己想"那是几条丢了"。
   **报一个数必须把它的算式一起写出来** —— 差额就是这个算式的答案。 */
function identity(name, total, resolvedN, unresolvedN) {
  var sum = resolvedN + unresolvedN, diff = total - sum;
  ok(name + "（收到 " + total + " 条，已落户 " + resolvedN + " + 未落户 " + unresolvedN +
    " = " + sum + "，差额 " + diff + "）", diff === 0,
    "差额 " + diff + " 条去向不明 —— 有条目被 splitRecords 吃掉，两边都没进");
}
/* 未取证：**明细是唯一真值，计数从明细派生**。
   今晚印过"未取证 1 项"而实际有 3 项没验 —— 物理原因是"计数"和"明细"两处维护，
   只要它们是两个数据源就一定会漂（跟"注释与常量分家""CSS 与注释分家"同一结构）。
   所以这里没有 `pending` 计数器，只有 `pendings` 数组；凡是要印"N 项"，一律 `pendings.length`。 */
function pendingItem(name, detail) {
  pendings.push(name + (detail ? "  → " + detail : ""));
}
/* 跳过：**被测对象已经不存在**（不是"这次没拿到"）。
   --------------------------------------------------------------------------
   为什么必须与「未取证」分成两栏：
     · 未取证 = 被测对象在、我该验但这次没拿到 → **我要再去验**；
     · 跳过   = 被测对象已经不在了（模块退役） → **谁也不用再验，但要有人接手那个契约**。
   合成一栏之后，"3 项未取证"里会混进"其实永远拿不到"的项，
   于是那个数重新失去意义 —— 这正是本文件当初把"数据缺口"从「未取证」里挑出去的同一条判据。
   计数同样**从明细派生**（`skips.length`），不另设计数器：两个数据源一定会漂。 */
function skipItem(name, detail) {
  skips.push(name + (detail ? "  → " + detail : ""));
}
function group(title) { console.log("\n── " + title); }

/* ==========================================================================
   夹具：**真实数据的形状**（写夹具时是 WH-ASRS-01 的 5 条有坐标库位）
   ==========================================================================
   ⚠⚠ 下面这份 `library: "A"` **是判据夹具的假设，不是归属结论。**
     真实数据里这几条**没有 library 字段**，而 `zone` / `code` 首段是**分区名**、
     不是库名（实证：code 首段与 zone 全部一致 → 两字段其实指同一件事）。
     所以正确处置是"未落户"，见本文件「未落户库位（R17）」那一组 —— 那组才是
     **对真实数据的形状的断言**，这一份只用来测判据（`classifySlot` / `keyOf` 等），
     **不构成"这些库位属于 A 库"的证据**。
     为什么不干脆把这里也改成 null：判据测试需要一个"已落户"的输入才能跑，
     而把它改成 null 会让 20 多条判据断言失去被测物。**测试输入可以假设，
     但假设必须写在输入旁边** —— 否则它会被下一个人读成事实。

   ⚠ **夹具里的条数不是"当前库里的条数"，这两件事必须分开。**
     写这份夹具时真实数据是 **5 条**；seed 加了 2 条锁定样本之后是 **7 条**。
     本文件里所有 `5` 都指**这份夹具的 5 条**，不是"库里有 5 条未落户"。
     判据：**夹具是输入（人人可见、可重放）；库里的计数是观测（会变）。**
     把观测写成断言字面量 = 明天必然红，而且红的原因跟"东西坏了"无关 ——
     它只是"数据多了一行"。所以凡是**按库位记录数算出来的量**
     （已建 / 未建 / unresolved / 三集合大小），断言必须是**关系式**，
     字面量只许出现在**几何派生**的量上（`cols×levels×rows×depths`，由常量算出）。
     这条规则的第二次考试就是 `5 → 7`：数变了，规则没变。
   ========================================================================== */
var L = "A";
var RECORDS = [
  { library: L, row: 1, col: 1, layer: 1, depth: 1, code: "A-01-01-01-01", status: "free", qty: 0 },
  { library: L, row: 1, col: 1, layer: 2, depth: 1, code: "A-01-01-02-01", status: "used", qty: 100 },
  { library: L, row: 1, col: 2, layer: 1, depth: 1, code: "A-01-02-01-01", status: "free", qty: 0 },
  { library: L, row: 2, col: 1, layer: 1, depth: 1, code: "B-02-01-01-01", status: "free", qty: 0 },
  { library: L, row: 2, col: 1, layer: 1, depth: 2, code: "B-02-01-01-02", status: "free", qty: 0 }
];

/* 三个库的几何 = **oracle**（不是第二份实现）。
   cols/levels 从 `ASRS_LIBRARIES` 读（唯一来源）；rows/depths 是派生：
     rows = aisles × 2（每个巷道两侧各一排）、depths = 双深 2 / 单深 1。
   等 `slotGrid(lib)` 交付后，第 13 组会拿它跟这份 oracle 比 —— 实现只允许一份。

   ⚠⚠ **2026-11-01 更新：层数与 B 库深数都换了，这份 oracle 跟着换。**
   --------------------------------------------------------------------------
   旧值 A 17 层 / B 22 层单深 / 四向 45 层，来自早期的"拍脑袋估算"。
   两次改动（都已在 `asrs_params.js` 注释里落了出处，**不是从实现里抄的**）：
     · `b7d5ca7`「立库层数按行业实际修正（A/B 5 层、四向 12 层）」——
       查了行业数据：重型铸件堆垛机 3–5 层、料箱四向车约 10–20 层。
       原 17/22/45 作废。格口数同步从 1768/1408/24480 → **520/320/6528**。
     · 2026-10-31 用户口述：B 库是**双深**（原按单深算）→ B 的 depths 1 → 2。

   **为什么这不算"抄实现"**：oracle 的意义是"独立于实现的第二份真值"，
   所以每个数都必须能指到实现之外的出处 —— 上面两条就是出处（一条是行业数据，
   一条是用户口述）。若是照着 `asrs_params.js` 的数字抄，这条断言会退化成同义反复：
   实现写错了它也跟着错，而且永远绿。**改这里之前先问：我这个数从哪来的？**

   ⚠ 连带影响（改层数不是改一个数）：B 从单深变双深之后，
     "B 库里 depth=2 一定越界"这个**当初用来造 rejected 样本的前提就没了**。
     本文件里三处 OOB 夹具因此改用 depth=3（见 7c / 7d 组的注释）——
     判据：**夹具依赖的前提变了，夹具本身要重建，不能只改期望值。** */
var GRIDS = [
  { library: "A", rows: 4, depths: 2, cols: 13, levels: 5, outerDepth: 1 },
  { library: "B", rows: 2, depths: 2, cols: 16, levels: 5, outerDepth: 1 },
  { library: "multi", rows: 4, depths: 2, cols: 68, levels: 12, outerDepth: 1 }
];

/* ==========================================================================
   定稿色值（第 5 轮，4 色 + 1 纹理）
   --------------------------------------------------------------------------
   ⚠ 下面这些对比度是**合成计算值**（`compositeOver` + WCAG 公式），
     **不是 readPixels 实测**。两者在 quad 上是同一个物理量（实心覆盖），
     但纪律要求终局必须由像素实测复核，所以每一处都标了 `gridSource`：
     渲染层就绪前只能传 "composite"，那一行会进「未取证」而不是「通过」。

   ## 日间网格线为什么换了基色（这一条是实测逼出来的，不是审美）
     原起点：`rgba(148,163,184,.60)` 压在 `#f3f6fb` 上 —— 实测 **1.62**，
     远低于 `未建 ≥ 2.0` 的下限。原因很朴素：`#94a3b8` 自己对 `#f3f6fb`
     只有 2.37，alpha 再乘一次就掉到 1.6 附近，**怎么调 alpha 都上不去**。
     所以日间基色必须换深一档：`rgb(100,116,139)` @ .60 = **2.22**（实测）。
     夜间保持 `rgb(148,163,184)` @ .40 = **2.16**（实测）。

   ## 日间空闲为什么从 #8fa0b6 抬到 #7d8fa9
     日间网格 2.22 与空闲 #8fa0b6(2.46) 只差 **1.11**，破分离度 1.15；
     而"未建 ≥ 2.0"不动的话，日间可行区间只有 [2.0, 2.14]（宽 0.14，等于没余量）。
     抬到 #7d8fa9 = **3.04** 后：与网格分离度 1.37、与预警 1.47，
     且与夜间空闲 3.09 **权重几乎相同** —— 同一格空闲在日/夜看起来一样重，这是好事。
   ========================================================================== */
var NIGHT_BG = "#0b1220";
var DAY_BG = "#f3f6fb";
var LEGEND_NIGHT = { free: "#55637d", warn: "#ef4444", busy: "#38bdf8" };
var LEGEND_DAY = { free: "#7d8fa9", warn: "#dc2626", busy: "#0369a1" };
var NIGHT_GRID = "rgba(148,163,184,0.40)";
var DAY_GRID = "rgba(100,116,139,0.60)";

function gridContrast(rgba, bgHex) {
  var bg = S.parseColor(bgHex);
  return S.contrastRatio(S.compositeOver(rgba, bg), bg);
}

/* ==========================================================================
   1. decodeSlots —— 长度/字符不符必须抛，绝不静默截断
   ========================================================================== */
group("decodeSlots");

var bytes = S.decodeSlots("AAECAw==", 4);
eq("正常 4 字节解码", Array.prototype.slice.call(bytes), [0, 1, 2, 3]);
ok("返回的是 Uint8Array", bytes instanceof Uint8Array, "got " + bytes.constructor.name);

throws("空串要抛（不是返回空数组）", function () { S.decodeSlots("", 4); }, /空串/);
throws("长度不是 4 的倍数要抛", function () { S.decodeSlots("AAECAw", 4); }, /4 的倍数/);
throws("非 base64 字符要抛（不许静默丢弃）", function () { S.decodeSlots("!!!!", 4); }, /非 base64/);
/* 关键一条：8 字节的串、期望 4 字节 —— 静默截断会让屏幕"少画 4 个格口"而不报错 */
throws("解出字节数 ≠ 期望长度要抛", function () { S.decodeSlots("AAECAwQFBgc=", 4); }, /期望 4/);
throws("expectedLen 非法要抛", function () { S.decodeSlots("AAECAw==", 0); }, /正整数/);

/* ==========================================================================
   2. 索引与键 —— 唯一性 + 往返恒等
   ========================================================================== */
group("索引与键");

var gA = GRIDS[0];
eq("gridSize(A) = 4×2×5×13 = rows×depths×levels×cols", S.gridSize(gA),
  gA.rows * gA.depths * gA.levels * gA.cols);
eq("索引约定", S.indexConvention(), "row(major) > depth > layer > col(minor)");

var roundTripOk = true, badAt = null;
for (var row = 1; row <= gA.rows; row++) {
  for (var d = 1; d <= gA.depths; d++) {
    for (var lv = 1; lv <= gA.levels; lv++) {
      for (var c = 1; c <= gA.cols; c++) {
        var i = S.slotToIndex(row, d, lv, c, gA);
        var back = S.indexToSlot(i, gA);
        if (back.row !== row || back.depth !== d || back.layer !== lv || back.col !== c) {
          roundTripOk = false; badAt = [row, d, lv, c, back];
        }
      }
    }
  }
}
ok("全网格 " + S.gridSize(gA) + " 个槽位索引往返一致", roundTripOk, badAt ? JSON.stringify(badAt) : "");

var seen = {};
var uniqOk = true;
for (var r2 = 1; r2 <= gA.rows; r2++) {
  for (var d2 = 1; d2 <= gA.depths; d2++) {
    for (var l2 = 1; l2 <= gA.levels; l2++) {
      for (var c2 = 1; c2 <= gA.cols; c2++) {
        var k = S.gridKey(r2, c2, l2, d2);
        if (seen[k]) uniqOk = false;
        seen[k] = 1;
      }
    }
  }
}
eq("四元组键唯一（" + S.gridSize(gA) + " 个不重复，条数由几何派生）",
  Object.keys(seen).length, S.gridSize(gA));
ok("同上：没有碰撞", uniqOk);

/* QA 明确要求：全局键必须含 warehouseId，否则两个仓的 (1,1,1,1) 会碰撞/被前缀掩盖 */
var kA = S.keyOf({ warehouseId: 3, library: "A", row: 1, col: 1, layer: 1, depth: 1 });
var kB = S.keyOf({ warehouseId: 9, library: "A", row: 1, col: 1, layer: 1, depth: 1 });
ok("两个仓的四元组相同 → 全局键必须不同", kA !== kB, kA + " vs " + kB);
eq("全局键格式", kA, "3|A|1,1,1,1");
throws("keyOf 缺 warehouseId 要抛", function () {
  S.keyOf({ library: "A", row: 1, col: 1, layer: 1, depth: 1 });
}, /warehouseId/);
throws("keyOf 缺 library 要抛", function () {
  S.keyOf({ warehouseId: 1, row: 1, col: 1, layer: 1, depth: 1 });
}, /library/);
throws("keyOf 四元组不完整要抛", function () {
  S.keyOf({ warehouseId: 1, library: "A", row: 1, col: 1, layer: 1 });
}, /四元组/);

/* ==========================================================================
   3. 展开决策 —— 格口数是算出来的；有数据但太小的排必须不展开
   ========================================================================== */
group("展开决策（数据存在性 ≠ 该不该展开）");

var A_ROWS = [1, 2];          // 已建库位所在排（数据驱动，不是常量）

/* 投影尺寸 —— ⚠ **pxW 是实测、pxH 是派生的**，两者证据等级不同，别混着引。
   --------------------------------------------------------------------------
   实测部分（仍然有效）：1600×900 视口、`pxPerUnit = 11.94 px/m`（正交相机，
   1 世界米 → 11.94 CSS px，单位 CSS px、没乘 dpr）；格口**宽度** 13.7 / 13.1 / 7.9px
   —— 宽度由「库长 / 列数」定，列数与库长这轮没变，所以这三个数今天仍然成立。

   ⚠ pxH **已作废**（2026-11-01）：它 = 单格世界高 × pxPerUnit × 轴向因子，
     而单格世界高 = 库高/层数。层数按行业值改掉之后（`b7d5ca7`：A 17→5、
     B 22→5、四向 45→12），单格高了 3.4~3.75 倍，pxH 跟着变大。
     所以下面 CELL_*.h 是**派生的**（新单格高 × 11.94 × 原实测轴向因子 0.9058），
     不是重新量的 —— 本套件是纯 node、没有浏览器，量不了。
     **这是「未取证」项，不是「已验」项**：见本组末尾那条 pendingItem（投影尺寸 pxH 需重测）。

   判据不变：测的是**规则**（`min(pxW,pxH) ≥ MIN_CELL_PX` 才展开），不是
   "B 库一定能展开"。而这三个库里**起决定作用的都是 pxW**（A 13.7 / B 13.1 / 四向 7.9），
   pxH 换了也不改变三条结论 —— 这就是"pxH 作废但断言仍成立"的理由，
   **不是**"反正结果没变所以不用改注释"。 */
var CELL_A = { w: 13.7, h: 46.9 };      // A：宽实测 13.7；高派生（4.34m）
var CELL_B = { w: 13.1, h: 47.5 };      // B：宽实测 13.1；高派生（4.39m，双深后单排变矮胖）
var CELL_MULTI = { w: 7.9, h: 18.7 };   // 四向：宽实测 7.9 → **仍是灰板**（决定边是宽）

var planA = S.visibilityPlan(gA, { lod: 0, rows: A_ROWS, cellPx: CELL_A });
eq("A 库可展开 → 2 排 × " + gA.levels + " 层 × " + gA.cols + " 列",
  planA.indices.length, A_ROWS.length * gA.levels * gA.cols);
ok("A 库：两排都判为可展开", planA.rows.filter(function (r) { return r.expand; }).length === 2);
eq("A 库：里层 depth=2 被跳过并给原因", planA.depthsSkipped.length, 1);
ok("跳过原因写明「遮挡」", /遮挡/.test(first(planA.depthsSkipped).reason), first(planA.depthsSkipped).reason);

var lod1 = S.visibilityPlan(gA, { lod: 1, rows: A_ROWS, cellPx: CELL_A }).indices;
var lod2 = S.visibilityPlan(gA, { lod: 2, rows: A_ROWS, cellPx: CELL_A }).indices;
/* LOD 取法是 `layer += step`（step = 1 / 2 / 4），所以层数是**向上取整**：
   5 层 → LOD1 取 1,3,5 = 3 层；LOD2 取 1,5 = 2 层。
   期望值按 `Math.ceil` 现算，不写 3 / 2 —— 层数再改一次就不用回来改这里。 */
eq("LOD1 = 隔层取一（" + Math.ceil(gA.levels / 2) + " 层）", lod1.length,
  A_ROWS.length * Math.ceil(gA.levels / 2) * gA.cols);
eq("LOD2 = 隔四层取一（" + Math.ceil(gA.levels / 4) + " 层）", lod2.length,
  A_ROWS.length * Math.ceil(gA.levels / 4) * gA.cols);
ok("LOD 单调：lod2 ⊂ lod1 ⊂ lod0",
  lod2.every(function (x) { return lod1.indexOf(x) >= 0; }) &&
  lod1.every(function (x) { return planA.indices.indexOf(x) >= 0; }));

/* 关键一条：**有数据但格口太小 → 一律灰板 + 明细列表，不是"照画"** */
var planMulti = S.visibilityPlan(GRIDS[2], { lod: 0, rows: [1], cellPx: CELL_MULTI });
eq("四向库 " + CELL_MULTI.w + "×" + CELL_MULTI.h + "px（宽 7.9 < 9）→ 0 个格口（即使有数据）",
  planMulti.indices.length, 0);
ok("四向库：reason 写明「灰板 + 明细列表」", /灰板/.test(first(planMulti.rows).reason), first(planMulti.rows).reason);
ok("四向库：hasData 仍为 true（两个判断分开，没被合成）", first(planMulti.rows).hasData === true);
ok("四向库：expand 为 false", first(planMulti.rows).expand === false);

/* 刚好过线/刚好不过线 —— 9px 是硬门槛，不是"大概" */
eq("9.0px 刚好可展开", S.visibilityPlan(gA, { rows: [1], cellPx: { w: 9.0, h: 12 } }).indices.length,
  gA.levels * gA.cols);
eq("8.9px 不可展开", S.visibilityPlan(gA, { rows: [1], cellPx: { w: 8.9, h: 12 } }).indices.length, 0);

throws("缺 cellPx 要抛（未实测不许决定展开）", function () {
  S.visibilityPlan(gA, { rows: [1] });
}, /cellPx/);

var onlyOuter = planA.indices.every(function (idx) { return S.indexToSlot(idx, gA).depth === 1; });
ok("只返回外层深位（depth=1）", onlyOuter);
ok("所有索引在 [0, gridSize) 内",
  planA.indices.every(function (idx) { return idx >= 0 && idx < S.gridSize(gA); }));
eq("visibleSet 是 visibilityPlan 的薄封装（索引一致）",
  S.visibleSet(gA, { rows: A_ROWS, cellPx: CELL_A }).length, planA.indices.length);

/* 无数据排：有尺寸也不展开 */
var planNoData = S.visibilityPlan(gA, { rows: [1], cellPx: CELL_A });
ok("未列入 rows 的排 → expand=false 且 reason 写「无已建库位」",
  planNoData.rows.filter(function (r) { return r.row !== 1; })
    .every(function (r) { return r.expand === false && /无已建库位/.test(r.reason); }));

/* ==========================================================================
   3b. 投影尺寸门槛 —— [桩测] 三库样本：**只验规则，不验"某库一定能展开"**
   --------------------------------------------------------------------------
   ⚠⚠ **2026-11-01：这张表一半作废了，处理方式写在下面，请连同理由一起读。**
     层数按行业值改掉之后（A 17→5、B 22→5、四向 45→12，`b7d5ca7`），
     单格世界高变了 3.4~3.75 倍 → **pxH 必须是新值**。而 pxH 要实测需要浏览器。
     所以这张表现在是两个来源拼起来的，**每一列都标了来源**：
        cellW / pxW  —— [实测·仍有效]（单格宽 = 库长/列数，列数与库长这轮没动）
        cellH        —— [派生]（库高/层数，几何算式，可复算）
        pxH          —— [派生·不是实测]（cellH × 11.94 px/m × 原实测轴向因子 0.9058）
     **派生值不能当实测值引用。** 重测登记在文件末尾 pendingItem 里。

   ## 为什么 pxH 作废了这三条断言还留着
     门槛是 `min(pxW, pxH) ≥ 9`。三个库里**起决定作用的都是 pxW**
     （A 13.7 / B 13.1 / 四向 7.9），pxH 变大只会让 min 更像 pxW。
     所以「A/B 可展开、四向永远灰板」这三条结论不随层数变 ——
     **但"结论没变"不等于"数没变"**，所以表里的 pxH 全部换成了派生值，
     而不是留着旧数继续说"反正结果一样"。

   ## 只断两件不随取景漂的事
     ① **门槛规则**：`expand === (min(pxW,pxH) ≥ MIN_CELL_PX)`。规则是契约；
        "B 库能展开"不是契约（余量只剩几 px，画布一窄就翻）。
     ② **X 轴投影自洽**：`pxW / (cellW × pxPerUnit)` 在三个库上必须得到**同一个**因子
        —— 一台相机不可能给三个库三种压扁比例。这条抓"某个 px 值手抄错了"。

   ⚠ 上一版还有一条「Y 轴投影因子一致」。**它已删除**，原因是它现在会变成同义反复：
     pxH 是我用那同一个因子派生出来的，再去断言"三个库解出的因子一致"必然成立 ——
     **用结论去定义期望值**，正是本文件反复引用的那条判据要禁止的写法。
     要恢复它：先重测 pxH（像素级），再用实测值算因子。 */
group("[桩测] 投影尺寸门槛（三库样本 → 只验规则）");

var PX_PER_UNIT = 11.94;              // 1600×900 下的 px/m（实测，非估算）
var Y_AXIS_FACTOR = 0.9058;           // 原实测的 Y 轴向投影因子，本文件只用来**派生** pxH
var MEASURED = [
  { short: "A",   cellW: 1.354, cellH: 4.34,  pxW: 13.7, grid: gA },
  { short: "B",   cellW: 1.300, cellH: 4.39,  pxW: 13.1, grid: GRIDS[1] },
  { short: "四向", cellW: 0.779, cellH: 1.75,  pxW: 7.9,  grid: GRIDS[2] }
];
MEASURED.forEach(function (m) {
  m.pxH = Math.round(m.cellH * PX_PER_UNIT * Y_AXIS_FACTOR * 10) / 10;   // 派生
});

MEASURED.forEach(function (m) {
  var minPx = Math.min(m.pxW, m.pxH);
  var expectOk = minPx >= S.MIN_CELL_PX;
  var plan = S.visibilityPlan(m.grid, { lod: 0, rows: [1], cellPx: { w: m.pxW, h: m.pxH } });
  eq(m.short + " 库：expand = min(" + m.pxW + "," + m.pxH + ") ≥ " + S.MIN_CELL_PX + " → " + expectOk,
    first(plan.rows).expand, expectOk);
  eq(m.short + " 库：格口数 = 可展开 ? levels×cols : 0",
    plan.indices.length, expectOk ? m.grid.levels * m.grid.cols : 0);
  console.log("   " + m.short + " 库 单格 " + m.cellW + "×" + m.cellH + "m → " +
    m.pxW + "×" + m.pxH + "px（宽实测 / 高派生），最小边 " + minPx + "px，余量 " +
    px2(minPx - S.MIN_CELL_PX) + "px" + (expectOk ? "" : "（永远灰板）"));
});

/* ② X 轴投影自洽：三个库解出的轴向因子必须落在同一个窄带里。
   ⚠ 只对 X 成立的原因见上面：pxW 是实测、pxH 是派生。 */
var fXs = MEASURED.map(function (m) { return m.pxW / (m.cellW * PX_PER_UNIT); });
function spread(a) { return Math.max.apply(null, a) - Math.min.apply(null, a); }
console.log("   轴向投影因子 X: " + fXs.map(function (x) { return x.toFixed(4); }).join(" / ") +
  "（跨距 " + spread(fXs).toFixed(4) + "）");
ok("三库解出的 X 轴投影因子一致（跨距 ≤ 0.02，容差只为吸收 0.1px 取整）",
  spread(fXs) <= 0.02, "跨距 " + spread(fXs).toFixed(4));

/* ③ 薄余量：报出来。**不判红** —— 余量是事实，不是要求。
   ⚠ 提示必须**带触发条件**，否则三个月后它会被当成背景噪声。
   一条永远在响、又没说"什么时候该重新算"的警告，等于没有警告。
   ⚠⚠ **这条提示永远不许升级成断言。** 它守的是"快要掉了"，不是"掉了" ——
     一旦写成 `margin > 2`，相机每调一次就红，红两次之后就会被人调宽，
     最后变成一条 0 信息量的绿灯。**余量是观察，门槛才是契约。** */
MEASURED.forEach(function (m) {
  var margin = Math.min(m.pxW, m.pxH) - S.MIN_CELL_PX;
  if (margin < 2) {
    console.log("   ⚠ " + m.short + " 库最小边 " + Math.min(m.pxW, m.pxH) + "px，距 MIN_CELL_PX=" +
      S.MIN_CELL_PX + " 仅余 " + px2(margin) + "px。");
    console.log("     触发条件：相机 fill / 画布宽高比 / 视口高度 / **库层数** 任一变化时，此值必须重算。");
    console.log("     当前基准：1600×900 视口、pxPerUnit=" + PX_PER_UNIT + "、fill=0.97、" +
      "方位角 36.25°、仰角 25.50°。");
    console.log("     后果：掉到 " + S.MIN_CELL_PX + "px 以下时该库自动变灰板 + 明细列表，**不报错**。");
  }
});

function px2(x) { return Math.round(x * 100) / 100; }

/* ⚠ 这条是 3b 组欠下的账，落在它自己后面（而不是文末），读的人不会找不到。
   为什么必须登记：pxH 有 3/4 现在是派生的，而"派生"和"实测"在报告里长得一样。 */
pendingItem("投影尺寸 pxH 需重测（层数改 5/5/12 之后）：3b 组的 pxH 是用**原实测轴向因子**" +
  "派生的（cellH × 11.94 px/m × 0.9058），不是量出来的。pxW 仍有效（列数/库长未变）。" +
  "**影响面已核过**：三个库的门槛判定都由 pxW 决定（13.7 / 13.1 / 7.9），" +
  "所以结论不变；但「格口在屏幕上多高」这个数今天不能引用。重测通道 = 浏览器，" +
  "读 `WsAsrsScene.debug()` 之后补 `cellPx` 字段（现在也没有，见文末 bg 那条同源问题）");

/* ==========================================================================
   4. 网格图元契约 —— 必须是 quad，不许 LineSegments
   ========================================================================== */
group("网格图元（quad vs LineSegments）");

var gg = S.quadGridOk(S.GRID_GEOM);
ok("默认图元契约过", gg.ok, JSON.stringify(gg.failed));
eq("图元是 quad", S.GRID_GEOM.primitive, "quad");
eq("每段 2 个三角", S.GRID_GEOM.trianglesPerSegment, 2);
/* segments 原意"不是魔数，是算出来的"：A 库 2 排 × ((13+1) 竖 + (17+1) 横) = 64。
   --------------------------------------------------------------------------
   ⚠ **2026-11-01：这条已不能断言，改成登记跳过 + 报 owner。**
     它本来的写法是「测试现算 2×((cols+1)+(levels+1)) 与 `GRID_GEOM.segments` 比」，
     两侧都写死 A 库 = 17 层，所以一直绿。层数按行业值改成 **5** 之后，
     `GRID_GEOM.segments` 仍是 **64** —— 那是 17 层时代的数，它描述的网格今天不存在了。

   ⚠⚠ **我自己在这一条上错过一次，把错的那一版留着当教材：**
     我第一版写的是「层数 17→5 之后**应为 40**」。`ws_slots.js` 的 owner
     （`be-asrs-config`）复核后指出：**40 也是猜的。**
     40 = 2 排面 × ((13+1)+(5+1))，它默认"展开排面数 = 2"；
     而 A 库是 **4 排双深**，按 4 个排面算就是 **80**。
     "到底画几个排面"这件事**全项目从来没定过口径** —— 所以 40 和 80 是两个都说得通的猜。
     判据：**从常量能算出来 ≠ 那个常量有依据。** 我给了一个"看起来能自洽"的数，
     而它建立在一个没定义过的前提上；这种错比不写更危险（它有算式，所以像结论）。

     他们的处理（比我原来的建议对）：**不改数字**，在 `GRID_GEOM.segments` 上写明
     "过期值 + 无消费者 + 为什么现在填哪个都是猜"，并注明等口径定了再由那时的人
     把本文件的 skipItem 翻回真断言。本文件据此只登记"这条现在不可断言"，
     **不再断言"应该是几"** —— 那正是这条守卫当初的错法。 */
skipItem("`GRID_GEOM.segments` 与 A 库几何一致（原断言：2×((13+1)+(17+1)) = 64）",
  "**不可断言**：64 是 17 层时代的值，而当前该填几**没有定义** —— " +
  "40（按 2 个展开排面）与 80（按 4 排双深）都说得通，口径从未定过。" +
  "`ws_slots.js` owner 已把事实写在字段注释上（保留 64 + 标注过期 + 无消费者），" +
  "本套件不改判红也不改判绿。**口径定下来之后**：把这条翻成「现算 vs 声明值」的真断言，别只改数字");
console.log("   ⚠ 跳过：GRID_GEOM.segments = " + S.GRID_GEOM.segments +
  "（17 层时代的过期值；当前口径未定：2 个排面 → " + (2 * ((gA.cols + 1) + (gA.levels + 1))) +
  "，4 个排面 → " + (4 * ((gA.cols + 1) + (gA.levels + 1))) + "）");
/* ⚠ 「`segments` 无消费者」这句话**不能只写在注释里** —— 注释会静默变假。
   `be-asrs-config` 复核时给了硬证据（我原来只能说"grep 不到调用方"，那是弱结论）：
   `quadGridOk()` 的函数体只校验 primitive / trianglesPerSegment / worldWidth / alpha，
   **根本没读 `segments`**。所以"64 过期"不会让任何校验变红 —— 这才是它能一直躺着的原因。
   下面把它变成机器可查的：塞一个荒谬的 segments，校验器**仍应通过**。

   ⚠ 这条锁的是**校验器的范围**，不是"认可 64"。
     哪天有人让 quadGridOk 开始校验 segments，这条会红 —— 那一课的正确动作是：
     **先定"展开排面数"口径**（2 还是 4），再把上面那条 skipItem 一起翻成真断言，
     **不是把这条删掉**（删掉就没人知道范围变过）。
   ⚠ 它不可能是"永远绿"的空断言：上面那两条自证已经证明 `quadGridOk` 会红
     （`primitive: "LineSegments"` → 红、`trianglesPerSegment: 1` → 红），
     所以这里"通过"是**有信息的**（同一个函数、同一条取值路径）。 */
var ggSegIrrelevant = S.quadGridOk({
  primitive: "quad", trianglesPerSegment: 2, worldWidth: 0.068,
  alpha: { night: 0.4, day: 0.6 },
  segments: -12345                      // 荒谬值：校验器若读它必然红
});
ok("quadGridOk 的校验范围不含 segments（塞 -12345 仍通过）→ 64 过期不会导致任何校验失败",
  ggSegIrrelevant.ok === true, JSON.stringify(ggSegIrrelevant.failed));

/* 原「64 段 × 2 三角 = 128 三角」那条**已删除**：它两侧都等于 `segments × 2`，
   是同义反复（`trianglesPerSegment === 2` 上一行已单独断言），删掉不损失覆盖。 */
eq("夜间网格基色", S.GRID_GEOM.base.night, "rgb(148,163,184)");
eq("日间网格基色（必须深一档，见第 8 组自证八）", S.GRID_GEOM.base.day, "rgb(100,116,139)");

/* 自证：有人改用 LineSegments 必须红 */
var ggLine = S.quadGridOk({ primitive: "LineSegments", trianglesPerSegment: 1, worldWidth: 1, alpha: { night: .4, day: .6 } });
ok("自证：primitive=LineSegments → 必须红", ggLine.ok === false && ggLine.failed.indexOf("图元是 quad") >= 0,
  JSON.stringify(ggLine.failed));
ok("自证：报错里写清 linewidth 被钳到 1（告诉后来人为什么不行）",
  /钳到 1/.test(JSON.stringify(ggLine.checks)), JSON.stringify(first(ggLine.checks)));
var ggTri = S.quadGridOk({ primitive: "quad", trianglesPerSegment: 1, worldWidth: 1, alpha: { night: .4, day: .6 } });
ok("自证：每段 1 三角（三角带画法）→ 红", ggTri.ok === false);

/* ==========================================================================
   5. classifySlot —— 4 填充档 + 2 正交布尔
   ========================================================================== */
group("classifySlot 判据");

var cl = S.classifySlot;
eq("枚举只有 4 个填充档", S.STATE_VALUES.join(","), "unbuilt,warn,busy,free");
eq("locked 不在枚举里（它是斜纹层）", S.STATE_VALUES.indexOf("locked"), -1);
eq("occupied 这个旧名也不在（改名 busy）", S.STATE_VALUES.indexOf("occupied"), -1);
eq("短路顺序：未建 → 预警 → 占用 → 空闲", S.STATE_PRECEDENCE.join(">"), "unbuilt>warn>busy>free");

var cUnbuilt = cl({ hasLocation: false });
eq("未建档 → unbuilt", cUnbuilt.state, "unbuilt");
eq("未建 → locked 必为 false", cUnbuilt.locked, false);
eq("未建 → hasInnerStock 必为布尔 false", cUnbuilt.hasInnerStock, false);
eq("未建优先于一切（没记录就没有 status）",
  cl({ hasLocation: false, qty: 999, status: "locked", failed: [{}] }).state, "unbuilt");

var cStock = cl({ hasLocation: true, qty: 100, status: "used" });
eq("有货 → busy", cStock.state, "busy");
eq("有货子形态 = stock", cStock.sub, "stock");
eq("有货子形态 = stock（locked 默认 false）", cStock.locked, false);

eq("无货无任务 → free", cl({ hasLocation: true, qty: 0, status: "free" }).state, "free");

/* 预占 */
var reserved = cl({
  hasLocation: true, qty: 0, status: "free",
  pending: [{ type: "putaway", status: "pending", qty: 60, orderNo: "WT-20261018-0005", createdAt: "2026-10-21T09:00:00Z" }]
});
eq("无货但有未完成上架任务 → busy", reserved.state, "busy");
eq("同上，子形态 = reserved", reserved.sub, "reserved");
eq("预占任务被识别出 1 条", (reserved.pending || []).length, 1);
eq("移入(move)也算预占", cl({
  hasLocation: true, qty: 0, pending: [{ type: "move", status: "assigned", qty: 5 }]
}).state, "busy");
eq("已完成任务不算预占", cl({
  hasLocation: true, qty: 0, pending: [{ type: "putaway", status: "done", qty: 60 }]
}).state, "free");
eq("下架任务不算预占（它不占用目标位）", cl({
  hasLocation: true, qty: 0, pending: [{ type: "pick", status: "pending", qty: 60 }]
}).state, "free");
eq("多任务只算未完成的那几条", cl({
  hasLocation: true, qty: 0, pending: [
    { type: "putaway", status: "done", qty: 1 },
    { type: "putaway", status: "running", qty: 2 },
    { type: "move", status: "pending", qty: 3 }
  ]
}).pending.length, 2);
eq("预占合计量 = 60+5 = 65", S.reservedQty([
  { type: "putaway", status: "pending", qty: 60 },
  { type: "move", status: "pending", qty: 5 },
  { type: "putaway", status: "done", qty: 999 }
]), 65);

/* 锁定 = 正交布尔，不是状态 */
var cLockStock = cl({ hasLocation: true, qty: 100, status: "locked" });
eq("锁定且有货 → 仍是 busy（不丢「这格有货」）", cLockStock.state, "busy");
eq("锁定且有货 → locked=true（叠斜纹）", cLockStock.locked, true);
var cLockEmpty = cl({ hasLocation: true, qty: 0, status: "locked" });
eq("锁定且空 → free", cLockEmpty.state, "free");
eq("锁定且空 → locked=true", cLockEmpty.locked, true);
var cLockWarn = cl({ hasLocation: true, qty: 0, status: "locked", failed: [{ taskNo: "WT-1" }] });
eq("锁定且预警 → warn（预警色叠斜纹）", cLockWarn.state, "warn");
eq("锁定且预警 → locked 仍为 true", cLockWarn.locked, true);

/* 预警判据 E1/E2/E3 */
eq("E1 有 failed 任务 → warn", cl({ hasLocation: true, qty: 0, status: "free", failed: [{ taskNo: "WT-1" }] }).state, "warn");
eq("E1 的 code 是 E1", first(cl({ hasLocation: true, qty: 0, status: "free", failed: [{}] }).warn).code, "E1");
var cE2 = cl({ hasLocation: true, qty: 0, status: "used" });
eq("E2 status=used 但库存 0 → warn", cE2.state, "warn");
eq("E2 的 code 是 E2", first(cE2.warn).code, "E2");
var cE3 = cl({ hasLocation: true, qty: 100, status: "free" });
eq("E3 有货但 status=free → warn", cE3.state, "warn");
eq("E3 的 code 是 E3", first(cE3.warn).code, "E3");
eq("E3 不能丢掉「有货」这个事实（sub 仍为 stock）", cE3.sub, "stock");
eq("正常 used+有货 → 不是预警", cl({ hasLocation: true, qty: 100, status: "used" }).state, "busy");
eq("正常 free+无货 → 不是预警", cl({ hasLocation: true, qty: 0, status: "free" }).state, "free");

/* **`fault_code` 非空不算预警** —— 改派过的任务会一直带旧故障码 */
var cFault = cl({
  hasLocation: true, qty: 0, status: "free",
  pending: [{ type: "putaway", status: "pending", qty: 60, faultCode: "E01", orderNo: "WT-20261018-0005" }]
});
eq("带 fault_code 的 pending 任务不算预警（它只是历史码）", cFault.state, "busy");
eq("但它仍算预占 → sub=reserved", cFault.sub, "reserved");
ok("历史码只出现在 tooltip", /上次失败码 E01（已重派）/.test(
  S.tooltipFor({ library: "A", row: 1, col: 1, layer: 1, depth: 1 }, cFault)), "tooltip 里没有历史码");

/* 里层角标 */
var cInner = cl({ hasLocation: true, qty: 0, status: "free", inner: { hasLocation: true, qty: 50 } });
eq("外层空 + 里层有货 → hasInnerStock=true", cInner.hasInnerStock, true);
eq("外层未建 + 里层有货 → hasInnerStock=true（双深库经典形态）",
  cl({ hasLocation: false, inner: { hasLocation: true, qty: 50 } }).hasInnerStock, true);
eq("外层有货 → hasInnerStock=false（不管里层）",
  cl({ hasLocation: true, qty: 10, inner: { hasLocation: true, qty: 50 } }).hasInnerStock, false);
eq("里层未建 → false（是「未知」不是「有货」）",
  cl({ hasLocation: true, qty: 0, inner: { hasLocation: false } }).hasInnerStock, false);

/* ==========================================================================
   6. tooltip —— 未建不许拼编码；预占必须写「暂无库存」；锁定是后缀
   ========================================================================== */
group("tooltip");

var metaUnbuilt = { library: "A", row: 1, col: 1, layer: 5, depth: 2 };
var tip = S.tooltipFor(metaUnbuilt, { state: "unbuilt" });
ok("未建 tooltip 不含库位编码（防编造记录）", !/[A-Z]-\d{2}-\d{2}-\d{2}-\d{2}/.test(tip), tip);
ok("未建 tooltip 用坐标表述", /R1 C1 L5 D2/.test(tip), tip);
ok("未建 tooltip 说明不能派任务", /不能派任务/.test(tip), tip);
ok("未建 tooltip 说明只有几何", /仅有设备清单几何/.test(tip), tip);

var metaOcc = { library: "A", row: 1, col: 1, layer: 2, depth: 1, qty: 100, unit: "kg", material: "PE粒子", batch: "FB2" };
var tipStock = S.tooltipFor(metaOcc, { state: "busy", sub: "stock", qty: 100 });
ok("占用(有货) 写明库存与批次", /库存 100kg/.test(tipStock) && /PE粒子/.test(tipStock) && /FB2/.test(tipStock), tipStock);

var metaRes = { library: "A", row: 1, col: 1, layer: 1, depth: 1, now: Date.parse("2026-10-21T10:12:00Z") };
var tipRes = S.tooltipFor(metaRes, {
  state: "busy", sub: "reserved",
  pending: [
    { type: "putaway", status: "pending", qty: 60, unit: "kg", orderNo: "WT-20261018-0005", createdAt: "2026-10-21T09:00:00Z" },
    { type: "move", status: "assigned", qty: 5, unit: "kg", orderNo: "WT-20261018-0011", createdAt: "2026-10-21T10:00:00Z" }
  ]
});
ok("预占 tooltip 必须写「占用（预占）」", /占用（预占）/.test(tipRes), tipRes);
ok("预占 tooltip 必须写「暂无库存」（否则拣货员扑空）", /暂无库存/.test(tipRes), tipRes);
ok("预占 tooltip 带单号与数量", /WT-20261018-0005/.test(tipRes) && /60 kg/.test(tipRes), tipRes);
ok("预占 tooltip 带待执行时长", /待执行 1h12m/.test(tipRes), tipRes);
/* ⚠ 不许写「合计」：它会被读成"这格库存合计 65kg"，而库存是 0。
   65kg 全是还没进来的（60 上架 + 5 移入）。两个数差一个数量级，仓管会跑去盘库。 */
ok("预占 tooltip 用「待入」不用「合计」", /待入 65 kg（2 条未完成任务）/.test(tipRes), tipRes);
ok("预占 tooltip 不许出现「合计」", !/合计/.test(tipRes), tipRes);

/* 锁定是**后缀**：占用且锁定必须同时说两件事 */
var tipLockStock = S.tooltipFor(metaOcc, { state: "busy", sub: "stock", qty: 100, locked: true });
ok("占用且锁定 → 同时含「占用」与「已锁定」",
  /占用/.test(tipLockStock) && /已锁定/.test(tipLockStock), tipLockStock);
ok("锁定后缀说明不可派任务", /不可派任务/.test(tipLockStock), tipLockStock);
ok("空闲且锁定 → 仍是「空闲」+ 锁定后缀",
  /空闲/.test(S.tooltipFor({ library: "B", row: 1, col: 1, layer: 1, depth: 1 }, { state: "free", locked: true })));

/* 预警 tooltip 必须说清是哪条判据 */
var tipWarn = S.tooltipFor(metaOcc, cl({ hasLocation: true, qty: 100, status: "free" }));
ok("预警 tooltip 写明「状态仍为空闲」", /货已放上但状态仍为空闲/.test(tipWarn), tipWarn);

var noteKnown = S.innerMarkNote({ library: "A", row: 2, col: 1, layer: 1, depth: 1 },
  { library: "A", row: 2, col: 1, layer: 1, depth: 2, hasLocation: true, qty: 50, unit: "kg", material: "PE粒子", batch: "FB2" });
ok("里层有货的说明含「需确认内层」", /需确认内层/.test(noteKnown), noteKnown);
ok("里层有货的说明含数量", /有货 50kg/.test(noteKnown), noteKnown);
var noteUnknown = S.innerMarkNote({ library: "A", row: 1, col: 1, layer: 1, depth: 1 }, { hasLocation: false });
ok("里层无主数据时必须说「状态未知」，不许省略", /状态未知/.test(noteUnknown), noteUnknown);

/* ==========================================================================
   7. 三类深位 —— 不交并（自证会红）
   ========================================================================== */
group("三类深位 / 不交并");

var sets = S.buildClassSets(GRIDS, RECORDS);

/* ⚠ 下面 `2` / `1` 是**对这份夹具**的期望，不是"库里有多少"。
   夹具没变它们才对；所以先加一条**看门狗**：夹具条数一变就先红在这里，
   并告诉你该改哪几条 —— 而不是让 `2`/`15` 这些数在别的断言里红得莫名其妙。
   判据：**夹具是输入（可重放）；库里的计数是观测（会变）。两者不许混。** */
ok("看门狗：夹具仍是 5 条（改了 RECORDS 就必须同时改下面三条的期望值）",
  RECORDS.length === 5, "RECORDS 现在 " + RECORDS.length + " 条");

eq("已展开外层深位 = 2（对这份夹具：row1d1、row2d1）", sets.expandedOuter.length, 2);
eq("里层有主数据深位 = 1（对这份夹具：只有 row2d2；row1d2 无记录）", sets.innerStocked.length, 1);
/* 深位全集 = Σ(rows × depths)。2026-11-01 之前是 8 + 2 + 8 = 18（B 那时单深），
   B 改成双深后是 4+4+8 = **20**。所以这里改成从 oracle 现算，
   并把两个数都写出来 —— 读者一眼能看出"变的是 B 那一项"，而不是以为我看错了。 */
var EXPECT_DEPTH_KEYS = GRIDS.reduce(function (n, g) { return n + g.rows * g.depths; }, 0);
eq("几何深位全集 = Σ(rows×depths) = " + EXPECT_DEPTH_KEYS +
  "（A " + gA.rows * gA.depths + " + B " + GRIDS[1].rows * GRIDS[1].depths +
  " + 四向 " + GRIDS[2].rows * GRIDS[2].depths + "；几何派生，由 oracle 算出）",
  sets.allDepthKeys.length, EXPECT_DEPTH_KEYS);
/* 灰板数**写成关系式**，不写字面量。
   理由（team-lead 判据）：这个数随库位记录变，写成 `15` 将来会红，
   而红的原因跟"东西坏了"无关，只是"数据变了一格"。关系式不随数据变。 */
eq("灰板 = 深位全集 − 外层 − 里层（关系式，不用字面量）",
  sets.grayBoard.length,
  sets.allDepthKeys.length - sets.expandedOuter.length - sets.innerStocked.length);

var du = S.disjointUnionOk(sets.allDepthKeys, {
  expandedOuter: sets.expandedOuter, innerStocked: sets.innerStocked, grayBoard: sets.grayBoard
});
ok("三集合构成全集的不交并", du.ok, JSON.stringify(du));
eq("不交并：无重叠", du.overlaps.length, 0);
eq("不交并：无遗漏", du.missing.length, 0);

/* 自证一：故意让一个深位同时进两个集合 —— 算术相加照样"等于全集数"，不交并必须报错。 */
var duBad = S.disjointUnionOk(sets.allDepthKeys, {
  expandedOuter: sets.expandedOuter.concat(["A|1|2"]),
  innerStocked: sets.innerStocked,
  grayBoard: sets.grayBoard
});
ok("自证：伪造重叠 → 必须报错（不许绿）", duBad.ok === false);
eq("自证：重叠被指出 1 处", duBad.overlaps.length, 1);
eq("自证：重叠的深位是 A|1|2", first(duBad.overlaps).key, "A|1|2");

/* 自证一之二（**最要命的那种**）：一个深位进了两个集合、另一个深位谁都没管，
   算术相加照样等于全集数 —— 所以"加起来对"不能证明任何事。 */
var duCover = S.disjointUnionOk(sets.allDepthKeys, {
  expandedOuter: sets.expandedOuter.concat(["A|1|2"]),                     // 重了一处（它本在灰板里）
  innerStocked: sets.innerStocked,
  grayBoard: sets.grayBoard.filter(function (k) { return k !== "A|3|1"; })  // 又漏了另一处
});
eq("自证：算术相加仍是 " + EXPECT_DEPTH_KEYS + "（一重一漏互相掩护）",
  sets.expandedOuter.length + 1 + sets.innerStocked.length + (sets.grayBoard.length - 1),
  EXPECT_DEPTH_KEYS);
ok("自证：但算术式看不出问题，不交并能（重叠 + 遗漏同时报）",
  duCover.ok === false && duCover.overlaps.length === 1 && duCover.missing.length === 1,
  JSON.stringify({ overlaps: duCover.overlaps, missing: duCover.missing }));

/* 自证二：漏掉一个深位（谁都没管） */
var duMiss = S.disjointUnionOk(sets.allDepthKeys, {
  expandedOuter: sets.expandedOuter, innerStocked: sets.innerStocked, grayBoard: sets.grayBoard.slice(1)
});
ok("自证：漏一个深位 → 必须报错", duMiss.ok === false);
eq("自证：遗漏被指出 1 处", duMiss.missing.length, 1);

/* ==========================================================================
   7b. 未落户库位（R17：`library` 未知就是未知，默认值也是未知）
   --------------------------------------------------------------------------
   真实数据里这些库位**没有 library 字段**（`library = ""`）。`zone` 与 `code` 首段是
   **分区名**、不是库名（实证：code 首段与 zone 完全一致，两字段指同一件事）。
   若默认成 A 库，后果很具体：三维视图会在 A 库那几格**点亮**它们，而其中
   depth=2 的那条可能在四向库 —— 屏幕上就断言了一件我们明知不确定的事实。
   **这比不显示更糟，因为它看起来像结论。**
   裁定：未落户 → 不进格口层、不进统计、单独进"待落户"清单、图上不显示。

   ⚠ **下面 RAW5 是 5 条，那只是夹具的条数，不是库里的条数。**
     库里现在是 **7 条**（seed 加了 2 条锁定样本之后）。夹具保持 5 条不变是**故意的**：
     它测的是**形状**（缺 library → 不进层、不进统计、单独清单、不带 library 键），
     形状不随条数变。**把夹具改成 7 条不会让任何结论更强，只会让"夹具=观测"的
     混淆多一处。** 库里那个 7 由探针 `slotLayer.unresolvedCount` 去报。
     判据：**夹具是输入（可重放）；库里的计数是观测（会变）。**
   ========================================================================== */
group("未落户库位（library 未知 → 不猜、不点亮、单独清单）");

var RAW5 = [
  { row: 1, col: 1, layer: 1, depth: 1, code: "A-01-01-01-01", zone: "A", status: "free", qty: 0 },
  { row: 1, col: 1, layer: 2, depth: 1, code: "A-01-01-02-01", zone: "A", status: "used", qty: 100 },
  { row: 1, col: 2, layer: 1, depth: 1, code: "A-01-02-01-01", zone: "A", status: "free", qty: 0 },
  { row: 2, col: 1, layer: 1, depth: 1, code: "B-02-01-01-01", zone: "B", status: "free", qty: 0 },
  { row: 2, col: 1, layer: 1, depth: 2, code: "B-02-01-01-02", zone: "B", status: "free", qty: 0 }
];
var sp5 = S.splitRecords(RAW5, GRIDS);
/* 期望值从夹具现算，不写 `[0, 5]` 这种字面量 —— 条数一变它就红，
   而红的原因会是"夹具改了"，跟"分类坏了"完全无关。 */
eq("夹具里每一条都**全部未落户**（不许默认 A 库）",
  [sp5.resolved.length, sp5.unresolved.length], [0, RAW5.length]);
ok("未落户清单保留 code/zone 供**人**去核，但 why 写明分区名≠库名",
  /分区名/.test(first(sp5.unresolved).why || ""), first(sp5.unresolved).why);
function hasOwn(o, k) { return Object.prototype.hasOwnProperty.call(o, k); }

/* 用 `Object.hasOwn`（等价于 `hasOwnProperty`）判，**不用 `!u.library`**：
   后者对 `{library: undefined}`、`{library: ""}`、`{}` 三种情况**答案完全一样**（都是 true），
   而它们在 JSON 里长得也一样 —— 下一个读报告的人会以为"这里查过了，是空的"。
   "没赋过值"和"赋了个空值"必须是两件事，否则查不出"偷偷赋了值"。 */
ok("未落户条目里不许出现 library 键（hasOwn 判，不是 !u.library）",
  sp5.unresolved.every(function (u) { return !hasOwn(u, "library"); }),
  JSON.stringify(Object.keys(first(sp5.unresolved))));

ok("自证：`!u.library` 判不出「有键但值为 undefined」—— 两种判法在这条上必须分叉",
  !({ library: undefined }).library === true && hasOwn({ library: undefined }, "library") === true);

/* ④ 会计恒等式：**已落户 + 未落户 = 收到多少条**。
   为什么单列一条：「挑出去」这个动作最容易造成的缺陷是**挑丢了** ——
   一条记录被 splitRecords 吃掉，既不进 resolved 也不进 unresolved，
   而上面每条断言仍然全绿（每条只看自己那一半，没人看总数）。
   恒等式不随数据变，加总不等就说明"分了，但没分完"。
   ⚠ **左边两项的期望值一律从输入现算，不许写字面量**
     （`=== 5` 这种写法在 seed 加了两条之后就会红，而红的原因跟"坏了"无关）。
   这条恒等式的**表达能力正好覆盖 `5 → 7` 那次变化**：它不变，两边的数变了。 */
identity("会计恒等式：已落户 + 未落户 = 收到条数（防「挑丢了」）",
  RAW5.length, sp5.resolved.length, sp5.unresolved.length);

/* 挑丢了最容易发生在**脏输入**上（null / undefined / 空对象）。
   它们不许被静默跳过，必须显式落进未落户清单。 */
var JUNK = [null, undefined, {}];
var spJunk = S.splitRecords(RAW5.concat(JUNK), GRIDS);
eq("数组里有 null / undefined / 空对象 → 不许静默丢弃（夹具条数+3 条全进未落户）",
  [spJunk.resolved.length, spJunk.unresolved.length], [0, RAW5.length + JUNK.length]);
identity("脏输入下恒等式仍成立",
  RAW5.length + JUNK.length, spJunk.resolved.length, spJunk.unresolved.length);

/* ==========================================================================
   7c. 四类分流（判据 30）：`没有` / `不知道` / `应该有但没有` 必须能区分
   --------------------------------------------------------------------------
   ⚠ 这一组是**真事故**逼出来的，不是设计洁癖。事故形状：
      真实数据里 7 条库位是 `library = ""`（**空字符串，不是 null**）。
      旧实现用 `r.library == null` 判缺失 —— 对 `""` 返回 false，
      于是它们被当成"已落户"放进 resolved，再在 buildClassSets 里
      匹配不到任何库 → **静默变成灰板**。
      屏幕上的表现是"那格没建"（一个完全正常的合法状态），
      真实情况是"归属未知，等现场确认"。
      **缺陷的表现是一个完全正常的状态 —— 这是最难查的一类。**

   四类与处置方向：
     ① resolved   已落户 + 坐标合法 → 进格口层
     ② unresolved 缺 library（未知） → 等现场确认，**不许修数据**
     ③ rejected   坐标越界 / 库不存在（非法） → **必须修数据**
     ④ grayBoard  合法的空位（不是记录，是几何里没被覆盖的深位）
   ①③ 的处置完全相反，合成一栏等于把"未知"变成"非法"——
   而混完之后唯一会发生的动作就是有人去改那条记录（用推测覆盖未知）。
   ========================================================================== */
group("四类分流（缺 library vs 坐标越界 vs 真正的未建）");

/* 先钉最要命的那一个：**空字符串算缺**，不是"已落户"。
   --------------------------------------------------------------------------
   ⚠ 这道夹具**自己也要被守**：「缺失」有四种面孔，少一种，守卫就少守一种情况，
     而它不会报（判据 39 的应用面②：**守卫的夹具用的是哪个面孔**）。
     本套件里其余守"缺 library"的地方（`id65AsB` 对照对、`buildClassSets` 的 throws）
     用的都是**字段整个不存在** —— 而真实数据是 `library: ""`。
     所以下面除了"每条都算缺"，还有一条**元断言**：夹具覆盖了哪几种面孔。 */
var BLANK = [
  { library: "", row: 1, col: 1, layer: 1, depth: 1, code: "A-01-01-01-01", zone: "A" },     /* 空字符串（真实数据的形状） */
  { library: "   ", row: 1, col: 1, layer: 2, depth: 1, code: "A-01-01-02-01", zone: "A" },  /* 全空白 */
  { library: null, row: 1, col: 2, layer: 1, depth: 1, code: "A-01-02-01-01", zone: "A" },   /* 显式 null */
  { row: 2, col: 1, layer: 1, depth: 1, code: "B-02-01-01-01", zone: "B" }                   /* 字段整个不存在 */
];
var spB = S.splitRecords(BLANK, GRIDS);
eq("`\"\" / \"   \" / null / 字段不存在` 四种都必须算缺（真实数据是 `\"\"`）",
  [spB.resolved.length, spB.unresolved.length], [0, BLANK.length]);
/* ⚠ 必须先断条数再断"每条"：`[].every()` 恒为 `true`，
   只写后者时"一条都没进 unresolved"会和"全都正确"长得一模一样（判据 41）。
   条数取 `BLANK.length`（从输入算），不写 4 —— 夹具加一条，这里自动跟上。 */
ok("这四种的 whyKind 都是 unknown-library（条数先对，再看每条）",
  spB.unresolved.length === BLANK.length &&
  spB.unresolved.every(function (u) { return u.whyKind === "unknown-library"; }),
  JSON.stringify(spB.unresolved.map(function (u) { return u.whyKind; })));

/* 元断言：夹具覆盖的"缺失面孔"必须等于规定的四种 —— 缺一种就红。
   为什么需要它：上面两条只能证明"进来的都算缺"，证明不了"该进来的四种都进来过"。
   **夹具是守卫的输入；输入少一种形状，守卫就少守一种情况，而它不会报。** */
function blankFace(v) {
  if (v === null) return "null";
  if (typeof v === "string" && v.trim() === "") return v === "" ? "empty" : "whitespace";
  return null;                                    /* 有值 —— 不算"缺" */
}
var REQUIRED_FACES = ["absent", "null", "empty", "whitespace"];
var fixtureFaces = BLANK.map(function (r) {
  return Object.hasOwn(r, "library") ? blankFace(r.library) : "absent";
});
eq("夹具覆盖四种缺失面孔（少一种 = 那种形状上没有守卫，而它不会报）",
  fixtureFaces.slice().sort(), REQUIRED_FACES.slice().sort());
ok("元断言自证：分类器不把「有值」算成缺失（否则上面那条会假绿）",
  blankFace("A") === null && blankFace(0) === null && blankFace(false) === null);

/* 四种面孔**逐条**断言，不只断合计。
   为什么：`[0, BLANK.length]` 是"四条里任何一条坏了都会红"，但**红在同一个名字上** ——
   那看不出坏的是哪种面孔，也就分不清"代码漏了一种"和"夹具少了一种"。
   逐条之后，每种面孔各有自己的名字：**变异必须红在它该红的那一条上**
   （红在别处 = 没覆盖，只是被别的断言顺手接住了）。 */
var FACE_CN = {
  empty: "空字符串（真实数据的形状）", whitespace: "全空白",
  "null": "显式 null", absent: "字段不存在"
};
BLANK.forEach(function (r, i) {
  var face = Object.hasOwn(r, "library") ? blankFace(r.library) : "absent";
  var one = S.splitRecords([r], GRIDS);
  eq("单条面孔「" + FACE_CN[face] + "」各自都必须算缺（第 " + (i + 1) + " 条，whyKind 也要对）",
    [one.resolved.length, one.unresolved.length, first(one.unresolved).whyKind],
    [0, 1, "unknown-library"]);
});
ok("why 里写明「缺一个字段就不能判另一个字段的对错」（未知 ≠ 非法）",
  /缺一个字段/.test(first(spB.unresolved).why || ""), first(spB.unresolved).why);

/* 自证：旧判法（== null）在这个夹具上必须出错 —— 不然这条断言是摆设 */
ok("自证：`library == null` 对 `\"\"` 返回 false → 旧判法会把 1 条判成已落户",
  ("" == null) === false && S.splitRecords([{ library: "", row: 1, col: 1, layer: 1, depth: 1 }],
    GRIDS).resolved.length === 0);

/* 坐标越界 → rejected（非法），且要报**哪一维越界、允许范围多少**
   --------------------------------------------------------------------------
   ⚠⚠ **2026-11-01 重建夹具：原来第一条是 `B 库 depth=2`，那时 B 是单深（depth ∈ 1..1），
     所以它越界。B 按用户口述改成双深之后（depths: 1 → 2），`depth=2` 在 B 里**合法**了 ——
     夹具依赖的前提消失，样本必须重建，不能只把期望值改成"不越界"。
     判据：**期望值跟着实现改成"不红"，等于把一条守卫拆掉还发了一张通过单。**
   重建方式是换一个**与深数无关**的越界维：`depth=3`（B 双深也只到 2）。
   为什么不用 row/layer/col 越界：那三维本来就有第二条（row=99）在守，
   而"深数越界"这一维在双深库上是**唯一能证明 depth 有上界**的样本 —— 换维就测不到了。 */
var OOB = [
  { library: "B", row: 2, col: 1, layer: 1, depth: 3, code: "B-02-01-01-03" },  // B 双深 → depth ∈ 1..2，3 越界
  { library: "A", row: 99, col: 1, layer: 1, depth: 1, code: "A-99-01-01-01" }, // row 越界
  { library: "Z", row: 1, col: 1, layer: 1, depth: 1, code: "Z-01-01-01-01" }   // 库不存在
];
var spO = S.splitRecords(OOB, GRIDS);
eq("三条全部 rejected，一条都不许进 resolved",
  [spO.resolved.length, spO.rejected.length], [0, OOB.length]);
eq("坐标越界记 out-of-range、库不存在记 unknown-library-id（机器可判）",
  spO.rejected.map(function (x) { return x.whyKind; }),
  ["out-of-range", "out-of-range", "unknown-library-id"]);
ok("B 库 depth=3 的 why 写明 depth ∈ 1..2（越界的是哪一维、允许多少；上界取自 B 的 depths=2）",
  /depth=3/.test(first(spO.rejected).why || "") &&
  new RegExp("1\\.\\." + GRIDS[1].depths).test(first(spO.rejected).why || ""),
  first(spO.rejected).why);
ok("越界条目写明「必须修数据」，未落户条目不许出现这句（处置方向相反）",
  /必须修数据/.test(first(spO.rejected).why || "") &&
  !spO.unresolved.concat(spB.unresolved).some(function (u) { return /必须修数据/.test(u.why); }));

/* 三段恒等式：比两段多一栏，多出来的那栏正是"静默降级"的藏身处 */
function identity3(name, total, a, b, c) {
  var sum = a + b + c, diff = total - sum;
  ok(name + "（收到 " + total + "，已落户 " + a + " + 未落户 " + b + " + 无法归位 " + c +
    " = " + sum + "，差额 " + diff + "）", diff === 0,
    "差额 " + diff + " 条去向不明");
}
identity3("三段恒等式：已落户 + 未落户 + 无法归位 = 收到条数",
  OOB.length, spO.resolved.length, spO.unresolved.length, spO.rejected.length);
identity3("夹具 RAW5 上三段恒等式同样成立",
  RAW5.length, sp5.resolved.length, sp5.unresolved.length, sp5.rejected.length);

/* ---- `id=65` 的真实形状：同一条记录，归属不同 → 结论完全不同 ----------------
   论证本意：**在"缺一个字段"的前提下去判"另一个字段"的对错，方向从一开始就是错的。**
       library = ""   → **未知**（等现场确认）→ **不许改数据**（改了就是用推测覆盖未知）
       library = "B"  → 合法/非法取决于 B 的几何 → 非法时 **必须改数据**

   ⚠⚠ **2026-11-01：这条记录的那一半结论变了，改这里的原因必须记住。**
     写这组断言时 B 是**单深**（depth ∈ 1..1），所以 `(2,1,1,2)` 认成 B 库 → 非法。
     B 按用户口述改成**双深**之后，同一条记录认成 B 库 → **合法**。
     于是"未知 vs 非法"这对照不能再拿 id=65 这条真实记录来演 ——
     它现在证明的是另一件同样重要的事：
       **那 7 条 `library=""` 的库位，风险等级下降了** ——
       它们不再"可能是非法数据"，只剩"归属未知"这一种可能（A/B 都装得下 (2,1,1,2)）。
     所以下面保留原记录（结论已翻转，见第 3 条），并**另造一条 depth=3** 来演"非法"那一侧。
     判据：**被测事实变了就改断言，但必须把"原来为什么那样写"留在注释里** ——
       否则下一个人会以为第 3 条本来就该是 resolved，而"翻转"这个动作没人看得见。 */
var id65Unknown = S.splitRecords(
  [{ row: 2, col: 1, layer: 1, depth: 2, code: "B-02-01-01-02", zone: "B" }], GRIDS);
/* ⚠ 上面那条是**字段不存在**（undefined），而真实数据是**空字符串**。
   两种面孔在这条记录上的结论必须一致，所以单独再跑一遍 `library: ""`。
   为什么不塞进同一个夹具：那样 `unresolved[0]` 指向哪一条就取决于数组顺序，
   **而顺序是夹具的内部实现细节，不该进断言的语义。** */
var id65Empty = S.splitRecords(
  [{ library: "", row: 2, col: 1, layer: 1, depth: 2, code: "B-02-01-01-02", zone: "B" }], GRIDS);
var id65AsB = S.splitRecords(
  [{ library: "B", row: 2, col: 1, layer: 1, depth: 2, code: "B-02-01-01-02", zone: "B" }], GRIDS);
/* "非法"那一侧的新演员：同一条记录的 depth 改成 3（B 双深也只到 2）。 */
var id65AsB3 = S.splitRecords(
  [{ library: "B", row: 2, col: 1, layer: 1, depth: 3, code: "B-02-01-01-03", zone: "B" }], GRIDS);
eq("同一条 `(2,1,1,2)`：library 为空 → 未知（unresolved），不是非法",
  [id65Unknown.unresolved.length, id65Unknown.rejected.length], [1, 0]);
eq("同一条 `(2,1,1,2)` 但 library 是**空字符串**（真实数据的形状）→ 同样是未知",
  [id65Empty.unresolved.length, id65Empty.rejected.length], [1, 0]);
/* ⚠ 这一条**相对旧版是翻转的**（旧版期望 [rejected 1, resolved 0]）。翻转的物理原因：
   B 的 depths 从 1 改成 2，`(2,1,1,2)` 落在 1..2 内。不是实现修好了，是**库变了**。 */
eq("同一条 `(2,1,1,2)`：若认定是 B 库 → **合法**（B 已改双深，depth ∈ 1..2）—— 旧版这里是'非法'",
  [id65AsB.resolved.length, id65AsB.rejected.length], [1, 0]);
eq("把 depth 改成 3 之后，认成 B 库 → 非法（rejected）—— 深数上界仍然只有 2",
  [id65AsB3.rejected.length, id65AsB3.resolved.length], [1, 0]);
/* ⚠ 取 `[0].why` 的两侧都带 `|| {}`：
   **断言失败不会中止执行**，所以上一条 eq 红了之后这一行还会照跑；
   若此时数组为空，`[0].why` 抛 TypeError → 整组中断 → **连汇总行都不打**，
   那条本来已经红了的 eq 反而永远不会被印出来。
   「崩」比「红」更危险：崩的表现更像环境问题，而环境问题是所有人都会先跳过的一类。 */
ok("两者处置方向相反：未知那条不许出现「必须修数据」，非法那条（depth=3）必须出现",
  !/必须修数据/.test(first(id65Unknown.unresolved).why || "") &&
  !/必须修数据/.test(first(id65Empty.unresolved).why || "") &&
  /必须修数据/.test(first(id65AsB3.rejected).why || ""));

/* 不给几何 → 必须抛错，不许"默认合法" */
throws("splitRecords 缺 grids 要抛（『无法判断』不许降级成『合法』）", function () {
  S.splitRecords(RAW5);
}, /grids/);

/* ==========================================================================
   7d. buildClassSets 里同一个坑：越界记录不许静默变成灰板
   --------------------------------------------------------------------------
   旧行为：记录到达 → 键对不上几何 → 当"没有记录" → 该深位落进灰板。
   于是"数据非法"和"这格没建"在屏幕上长得一模一样。
   现在：`rejected[]` 单独收，**不进灰板**，但必须能被读到。
   ========================================================================== */
group("buildClassSets：无法归位的记录不许静默落灰板");

/* ⚠ 与 7c 的 OOB 同源：**B 改双深之后 `B|2|2` 不再是越界键**，所以这里也换成 depth=3。
   同时补一条新断言 —— `B|2|2` 从"不存在"变成"合法空位"这件事本身要被记住，
   否则下一个人看旧注释会以为 B 还是单深。 */
var setsOOB = S.buildClassSets(GRIDS, [
  { library: "B", row: 2, col: 1, layer: 1, depth: 3, code: "B-02-01-01-03" }
]);
eq("越界记录被收进 rejected[]，不是被静静吃掉", setsOOB.rejected.length, 1);
ok("rejected 的 why 写明「无法归位」+ 缺的是哪一维",
  /无法归位/.test(first(setsOOB.rejected).why || ""), first(setsOOB.rejected).why);
eq("越界记录不许占用任何深位（三集合与不含它时完全一致）",
  [setsOOB.expandedOuter.length, setsOOB.innerStocked.length], [0, 0]);
ok("越界记录的深位键根本不在几何全集里（B 双深也只到 depth=2，`B|2|3` 不存在）—— 它连被画成灰板的资格都没有",
  setsOOB.allDepthKeys.indexOf("B|2|3"), -1);
ok("B|2|1 仍是灰板（确实没有合法记录覆盖它）—— 灰板 + rejected 并存才是诚实的：一格空着，一条数据坏了，是两件事",
  setsOOB.grayBoard.indexOf("B|2|1") >= 0 && setsOOB.rejected.length === 1);
/* 新增（2026-11-01）：B 单深→双深之后，`B|2|2` 由"不存在的键"变成"合法空位"。
   它必须是灰板 —— 灰板说的是"这格在几何里、但没主数据"，与"数据非法"是两件事。 */
ok("B|2|2 是灰板：B 改双深后它是**合法空位**（旧版这个键根本不存在，是越界键）",
  setsOOB.grayBoard.indexOf("B|2|2") >= 0 && setsOOB.allDepthKeys.indexOf("B|2|2") >= 0);

/* 关键不变式：灰板里的每一条，都必须能在几何全集里找到对应深位键。
   —— 防的正是"错误输入被降级成一个合法的空状态"。 */
var graySubsetOk = setsOOB.grayBoard.every(function (k) {
  return setsOOB.allDepthKeys.indexOf(k) >= 0;
});
ok("灰板 ⊆ 几何全集（灰板只描述『合法空位』，不描述『数据有问题』）", graySubsetOk);
ok("三集合 + rejected 四栏都能被数出来（合成一栏就再也查不出静默降级）",
  setsOOB.expandedOuter.length + setsOOB.innerStocked.length +
  setsOOB.grayBoard.length === setsOOB.allDepthKeys.length && setsOOB.rejected.length === 1);

throws("buildClassSets 收到缺 library 的记录 → 抛错（默认 A 库就是猜）",
  function () { S.buildClassSets(GRIDS, RAW5); }, /library/);
/* ⚠ 上面那个夹具是**字段不存在**。真实数据是 `library: ""` —— 而 `""` 在 `!x` / `x == null`
   两类判法下的行为**相反**（前者挡得住、后者放过），所以必须单独钉一遍。
   同族缺口：这一条如果没有，把 `isBlankLibrary` 退回 `== null` 时，
   `buildClassSets` 这条守卫**不会红**（它拿到 `""` 会照样往下走，把记录收进 rejected）。 */
throws("buildClassSets 收到 `library: \"\"` 的记录 → 同样抛（空字符串也算缺）",
  function () {
    S.buildClassSets(GRIDS, [{ library: "", row: 1, col: 1, layer: 1, depth: 1 }]);
  }, /library/);
throws("buildClassSets 收到 `library: null` 的记录 → 同样抛", function () {
  S.buildClassSets(GRIDS, [{ library: null, row: 1, col: 1, layer: 1, depth: 1 }]);
}, /library/);

/* 图上不点亮任何格口：0 条已落户 → 全部深位进灰板 */
var emptySets = S.buildClassSets(GRIDS, sp5.resolved);
eq("未落户不点亮任何格口（expandedOuter=0、innerStocked=0）",
  [emptySets.expandedOuter.length, emptySets.innerStocked.length], [0, 0]);
eq("未落户也不参与统计：全部深位落进灰板（条数由几何派生，不写字面量）",
  emptySets.grayBoard.length, emptySets.allDepthKeys.length);
eq("全灰板时三集合仍不交并（空数据也要成立）", S.disjointUnionOk(emptySets.allDepthKeys, {
  expandedOuter: emptySets.expandedOuter, innerStocked: emptySets.innerStocked, grayBoard: emptySets.grayBoard
}).ok, true);

/* 人工赋值是允许的 —— 一旦赋值，就必须能一路走到格口（"记录判断"与"造假"的差别
   不在结果，而在这条路走得通、且赋值人能说出依据）。 */
var assigned = RAW5.map(function (r) {
  /* `hasLocation: true` 是"这格已建档"的标记，与 library 无关；真实数据里它由
     Location 记录存在与否决定。这里补上，是为了让这条断言只测"赋值后能不能进格口层"。 */
  return Object.assign({}, r, { library: "A", hasLocation: true });
});
var spA = S.splitRecords(assigned, GRIDS);
eq("人工赋值后：夹具里每一条都已落户、未落户为 0",
  [spA.resolved.length, spA.unresolved.length], [assigned.length, 0]);
identity("人工赋值后恒等式不变（赋值只是搬家，不增不减）",
  assigned.length, spA.resolved.length, spA.unresolved.length);
eq("人工赋值后能进格口层（classifySlot 拿到 library 后才谈得上'画哪一格'）",
  S.classifySlot(first(spA.resolved)).state, "free");

/* ==========================================================================
   8. 色板不变式 —— 填充通道全序（SEP_MIN = 1.15），未建双向，两主题各跑一遍
   ========================================================================== */
group("色板不变式（4 填充档全序 · SEP_MIN=1.15 · 未建双向）");

var CR_NIGHT_GRID = gridContrast(NIGHT_GRID, NIGHT_BG);
var CR_DAY_GRID = gridContrast(DAY_GRID, DAY_BG);
console.log("   夜间网格 " + NIGHT_GRID + " → " + NIGHT_BG + " = " + CR_NIGHT_GRID.toFixed(3) +
  "（取样点：格子中央的 1px quad 覆盖区）");
console.log("   日间网格 " + DAY_GRID + " → " + DAY_BG + " = " + CR_DAY_GRID.toFixed(3) + "（同上）");

var pair = S.themePairInvariant({
  night: { legend: LEGEND_NIGHT, bg: NIGHT_BG, gridContrast: CR_NIGHT_GRID, gridSource: "composite" },
  day: { legend: LEGEND_DAY, bg: DAY_BG, gridContrast: CR_DAY_GRID, gridSource: "composite" }
});
ok("两主题 × 4 档全序全过", pair.ok, JSON.stringify(pair.failed));
ok("夜间 未建 < 空闲 < 预警 ≤ 占用",
  pair.night.contrasts.unbuilt < pair.night.contrasts.free &&
  pair.night.contrasts.free < pair.night.contrasts.warn &&
  pair.night.contrasts.warn <= pair.night.contrasts.busy,
  JSON.stringify(pair.night.contrasts));
ok("日间 未建 < 空闲 < 预警 ≤ 占用",
  pair.day.contrasts.unbuilt < pair.day.contrasts.free &&
  pair.day.contrasts.free < pair.day.contrasts.warn &&
  pair.day.contrasts.warn <= pair.day.contrasts.busy,
  JSON.stringify(pair.day.contrasts));
ok("「日间预警 4.46 > 锁定 4.39」那个序反**已经不存在**（锁定退出填充通道）",
  S.STATE_VALUES.indexOf("locked") < 0);
ok("网格线像素实测仍是未取证项（不许当已验过）",
  pair.pending.indexOf("网格线像素实测") >= 0, JSON.stringify(pair.pending));
/* ⚠ 上面这条只是"确认它在 pending 里"，**不等于它进了汇总的未取证清单**。
   这正是今晚被抓到的一处账目缺陷：`pending` 字段里有、汇总计数器里没有 ——
   报告于是显示"未取证 1 项"，而实际上网格线像素一次都没测过。
   **"某一层记着它没验"和"报告上说它没验"是两件事**，必须都做到。 */
pendingItem("网格线像素实测（`readPixels` 未做）：现在所有未建网格线的对比度都是" +
  "`compositeOver` 合成值 —— quad 上是实心覆盖、与像素同量，**但纪律要求终局必须像素复核**。" +
  "⚠ 清零通道 2026-11-01 已换：原文写的是「等 `ws_twin3d.js` 的 `buildSlots()` 可跑后」——" +
  "**那个模块已退役（155e16c），这条通道永远不会到**。新通道 = 新内核" +
  "（`asrs_scene.js` / 适配层 `ws_asrs_scene.js`）画出格口层 + 有 readPixels 取样点；" +
  "届时把 `gridSource` 传 \"pixels\"。**通道换过就必须改这里的条件，否则这条永远清不掉、而且看起来只是没到时候**");

/* 实测色表 + 分离度全表打印出来。**报告里的数必须来自这里**，
   不许从 CSS 常量抄一遍 —— 抄的那份不会跟着实现变。 */
function crTable(m) {
  return "未建 " + m.unbuilt.toFixed(3) + " / 空闲 " + m.free.toFixed(3) +
    " / 预警 " + m.warn.toFixed(3) + " / 占用 " + m.busy.toFixed(3);
}
console.log("   夜间对比度：" + crTable(pair.night.contrasts));
console.log("   日间对比度：" + crTable(pair.day.contrasts));

/* 6 对分离度逐对打印 —— **不只打"通过"**。
   哪天最紧的那对掉到阈值以下，要能一眼看出是哪一对掉的、余量多少。 */
var SEP_PAIRS = [
  { theme: "夜", name: "未建→空闲", a: "free", b: "unbuilt" },
  { theme: "夜", name: "空闲→预警", a: "warn", b: "free" },
  { theme: "夜", name: "预警→占用", a: "busy", b: "warn" },
  { theme: "日", name: "未建→空闲", a: "free", b: "unbuilt" },
  { theme: "日", name: "空闲→预警", a: "warn", b: "free" },
  { theme: "日", name: "预警→占用", a: "busy", b: "warn" }
];
var sepRows = SEP_PAIRS.map(function (p) {
  var m = p.theme === "夜" ? pair.night.contrasts : pair.day.contrasts;
  var r = m[p.a] / m[p.b];
  return { label: p.theme + "间 " + p.name, ratio: r, margin: r / S.SEP_MIN - 1 };
});
sepRows.forEach(function (r) {
  console.log("   分离度 " + r.label + " = " + r.ratio.toFixed(3) +
    "（阈值 " + S.SEP_MIN + "，余量 " + (r.margin * 100).toFixed(1) + "%）" +
    (r.ratio < S.SEP_MIN ? "  ← 不合格" : ""));
});
var tightest = sepRows.reduce(function (a, b) { return b.ratio < a.ratio ? b : a; });
console.log("   ▸ 最紧的一对：" + tightest.label + " " + tightest.ratio.toFixed(3) +
  "，余量 " + (tightest.margin * 100).toFixed(1) + "%");

ok("6 对分离度全部 ≥ SEP_MIN（=" + S.SEP_MIN + "）",
  sepRows.every(function (r) { return r.ratio >= S.SEP_MIN; }),
  JSON.stringify(sepRows.filter(function (r) { return r.ratio < S.SEP_MIN; })));

/* 「最紧的一对是谁」—— **事实，不是要求**，所以这里只提示、不判红。
   写成 `ok(tightest.label === "日间 预警→占用")` 会有个可预测的坏后果：
   将来有人把某一对拉得更开（一次真实改进），最紧换位 → 测试红 → 他去改断言。
   **一次改进把一个断言训练成"要改掉"，比漏测更贵。**
   但"重心移了要知道"这个需求是真的，所以保留打印：换位置时打一行 ⚠。
   知道 ≠ 拦住 —— 这两件事在测试里必须分开。 */
var TIGHTEST_BASELINE = "日间 预警→占用";
if (tightest.label !== TIGHTEST_BASELINE) {
  console.log("   ⚠ 最紧一对已变为「" + tightest.label + "」（原「" + TIGHTEST_BASELINE +
    "」），色板重心位移 —— 请确认是有意调整；若不是，先查那一对的两个色");
} else {
  console.log("   ▸ 最紧一对仍是「" + TIGHTEST_BASELINE + "」（与基线一致）");
}
/* 但基线本身要"存在且是 6 对之一" —— 否则改了 label 拼写就永远提示、永远没人看。 */
ok("「最紧一对」的基线名必须是 6 对之一（防拼写错导致 ⚠ 永远在响，久了没人看）",
  sepRows.some(function (r) { return r.label === TIGHTEST_BASELINE; }), TIGHTEST_BASELINE);

/* ---- 阈值两侧：把 SEP_MIN 从**两边**钉住 ----
   为什么必须有"刚好合规→必须绿"这一半：如果阈值被悄悄改高，"1.10 必须红"照样过。
   只有两侧样本都在，阈值才是被钉死的。**样本由 S.SEP_MIN 现算，不许写字面量**。 */
var FREE_N = S.contrastRatio(S.parseColor(LEGEND_NIGHT.free), S.parseColor(NIGHT_BG));
var sidePass = S.seqInvariantColors(LEGEND_NIGHT,
  { bg: NIGHT_BG, gridContrast: FREE_N / (S.SEP_MIN + 0.01) });
ok("阈值上侧：分离度 " + (S.SEP_MIN + 0.01) + " → 必须绿", sidePass.ok, JSON.stringify(sidePass.failed));
var sideFail = S.seqInvariantColors(LEGEND_NIGHT,
  { bg: NIGHT_BG, gridContrast: FREE_N / (S.SEP_MIN - 0.01) });
/* ⚠ 这里必然同时红两条：「未建上限」的**推导界**就是 `空闲/SEP_MIN`，
   而它和「分离度·未建→空闲」是同一个不等式的两面 —— 不可能只红一条。
   （QA 提的"耦合对"性质，第二例；第一例是「占用最亮」与「灰阶序」。）
   「未建上限」只有在**语义界 3.0 更紧**时（空闲 ≥ 3.45）才可能单独红，见下一组。 */
ok("阈值下侧：分离度 " + (S.SEP_MIN - 0.01) + " → 必须红（未建上限与分离度是同一不等式的两面，必然一起红）",
  JSON.stringify(sideFail.failed) === JSON.stringify(["未建上限", "分离度·未建→空闲"]),
  JSON.stringify(sideFail.failed));
/* 再钉一次"阈值没被偷改"：把阈值假设成 1.30，上侧样本必须反过来破 ——
   如果实现里阈值其实是 1.30，上面那条"1.16 必须绿"就会红。 */
ok("阈值常量本身被断言守：SEP_MIN 恰为 1.15", S.SEP_MIN === 1.15, String(S.SEP_MIN));

/* ---- 未建上限的两侧 ----
   上限取 `min(空闲/SEP_MIN, 3.0)` 里更紧的那个。
   ⚠ **今天起作用的是推导界**（夜 3.09/1.15 = 2.687、日 3.042/1.15 = 2.645），
     而它和「分离度·未建→空闲」是**同一个不等式的两面** —— 所以正常输入下
     「未建上限」永远和分离度一起红，它今天不会单独出现。
     语义界 3.0 只在空闲 ≥ 3.45 时才成为实际约束（那之前它只是兜底）。
   为了证明它不是死代码，下面用"空闲抬到 3.93"的假设色造一组**只有上限会红**的输入：
     3.93/1.15 = 3.42 > 3.0 ⇒ 上限 = 3.0；网格给 3.05 → 分离度 3.93/3.05 = 1.29 仍绿。 */
var brightFree = { free: "#64748b", warn: "#ef4444", busy: "#38bdf8" };  // 夜间 3.934
var capOnly = S.seqInvariantColors(brightFree, { bg: NIGHT_BG, gridContrast: 3.05 });
ok("自证：空闲仰到 3.93 时，网格 3.05 只让「未建上限」红（证明兜底界不是死代码）",
  JSON.stringify(capOnly.failed) === JSON.stringify(["未建上限"]),
  JSON.stringify(capOnly.failed));
var capJustOk = S.seqInvariantColors(brightFree, { bg: NIGHT_BG, gridContrast: 2.95 });
ok("未建上限上侧：2.95 → 绿", capJustOk.ok, JSON.stringify(capJustOk.failed));

/* ---- 自证一：未建被调得比空闲还亮（"没数据的格子比有数据的实"这个错） ---- */
var bad1 = S.seqInvariantColors(LEGEND_NIGHT, { bg: NIGHT_BG, gridContrast: 3.5 });
ok("自证：未建 3.5 → 灰阶序 + 未建上限 + 分离度 三条都红",
  JSON.stringify(bad1.failed) === JSON.stringify(["灰阶序", "未建上限", "分离度·未建→空闲"]),
  JSON.stringify(bad1.failed));

/* ---- 自证二：空闲比未建暗（顺序整体反了） ---- */
var bad2 = S.seqInvariantColors({ free: "#1e293b", warn: "#ef4444", busy: "#38bdf8" },
  { bg: NIGHT_BG, gridContrast: 2.16 });
ok("自证：空闲 #1e293b 比未建暗 → 灰阶序 + 分离度·未建→空闲 红",
  !bad2.ok && bad2.failed.indexOf("灰阶序") >= 0 &&
  bad2.failed.indexOf("分离度·未建→空闲") >= 0, JSON.stringify(bad2.failed));

/* ---- 自证三：预警沉到比空闲暗 ---- */
var bad3 = S.seqInvariantColors({ free: "#55637d", warn: "#1e293b", busy: "#38bdf8" },
  { bg: NIGHT_BG, gridContrast: 2.16 });
ok("自证：预警比空闲暗 → 灰阶序 + 分离度·空闲→预警 + 占用最亮 红",
  !bad3.ok && bad3.failed.indexOf("灰阶序") >= 0 &&
  bad3.failed.indexOf("分离度·空闲→预警") >= 0, JSON.stringify(bad3.failed));

/* ---- 自证四：占用不是最亮（与「灰阶序」耦合，见注释） ---- */
var bad4 = S.seqInvariantColors({ free: "#55637d", warn: "#ef4444", busy: "#55637d" },
  { bg: NIGHT_BG, gridContrast: 2.16 });
/* ⚠ 这条**无法单点注入**：想让 busy >= max(...) 失败，warn 就得比 busy 亮，
   而那时「灰阶序」的 warn <= busy 也一起红。两者是耦合对，不当独立守卫看。
   （QA 提的，采纳） */
ok("自证：占用和空闲同色 → 「占用最亮」红（与灰阶序耦合）",
  !bad4.ok && bad4.failed.indexOf("占用最亮") >= 0, JSON.stringify(bad4.failed));

/* ---- 自证五：分离度单独破（顺序对，但两档挤在一起） ---- */
var bad5 = S.seqInvariantColors({ free: "#55637d", warn: "#5c6a82", busy: "#38bdf8" },
  { bg: NIGHT_BG, gridContrast: 2.16 });
ok("自证：顺序对（3.09 < 3.42）但空闲→预警只差 1.107 → 只红分离度这一条",
  JSON.stringify(bad5.failed) === JSON.stringify(["分离度·空闲→预警"]),
  JSON.stringify(bad5.failed));

/* ---- 自证六：没给像素实测值 → 必须红（不许 Skip / 不许猜） ---- */
var bad6 = S.seqInvariantColors(LEGEND_NIGHT, { bg: NIGHT_BG, gridContrast: null });
ok("自证：缺网格线实测值 → 四条与未建有关的全部红（不许放过）",
  JSON.stringify(bad6.failed) === JSON.stringify(
    ["灰阶序", "未建可见性", "未建上限", "分离度·未建→空闲"]),
  JSON.stringify(bad6.failed));

/* ---- 自证七：legend 里塞回 locked 必须抛（旧 5 档口径不许偷偷复活） ---- */
throws("自证：legend 带 locked 要抛", function () {
  S.seqInvariantColors({ free: "#55637d", locked: "#94a3b8", warn: "#ef4444", busy: "#38bdf8" },
    { bg: NIGHT_BG, gridContrast: 2.16 });
}, /locked/);

/* ---- 自证八：**日间原起点（#94a3b8 @.60）必须红** ----
   这一条证明日间换基色是实测逼出来的，不是审美偏好。 */
var CR_DAY_OLD_BASE = gridContrast("rgba(148,163,184,0.60)", DAY_BG);
var badDayGrid = S.seqInvariantColors(LEGEND_DAY, { bg: DAY_BG, gridContrast: CR_DAY_OLD_BASE });
ok("自证：日间 #94a3b8 @.60 实测 " + CR_DAY_OLD_BASE.toFixed(3) +
  " < 2.0 → **只**红「未建可见性」",
  JSON.stringify(badDayGrid.failed) === JSON.stringify(["未建可见性"]),
  JSON.stringify(badDayGrid.failed));

/* ---- 自证九：日间空闲退回 #8fa0b6(2.463) → 与网格 2.221 只差 1.109 → 分离度红 ---- */
var badDayFree = S.seqInvariantColors({ free: "#8fa0b6", warn: "#dc2626", busy: "#03608f" },
  { bg: DAY_BG, gridContrast: CR_DAY_GRID });
ok("自证：日间空闲退回 #8fa0b6 → 分离度·未建→空闲 红（" +
  (2.4628 / CR_DAY_GRID).toFixed(3) + " < " + S.SEP_MIN + "）",
  !badDayFree.ok && badDayFree.failed.indexOf("分离度·未建→空闲") >= 0, JSON.stringify(badDayFree.failed));

/* ---- 记录：为什么阈值必须是 1.15 而不是 1.25 ----
   这不是"自证会红"，是**把一次返工的原因钉在测试里**：
   日间 预警↔占用 只有 1.229，所以 1.25 这套色板过不了。当时为迁就 1.25 把日间占用
   改深到 #03608f，被驳回（"为拍错的常量去动业务色是本末倒置"），占用退回 #0369a1。
   谁再把阈值往 1.2 以上调，这条会立刻红，并告诉他"1.25 试过了，不行，原因在这里"。 */
var dayWarnBusy = pair.day.contrasts.busy / pair.day.contrasts.warn;
ok("记录：日间 预警↔占用 = " + dayWarnBusy.toFixed(3) +
  " ≥ 1.15 但 < 1.25 —— 这就是 1.25 被退回的原因",
  dayWarnBusy >= S.SEP_MIN && dayWarnBusy < 1.25, String(dayWarnBusy));

/* ---- 自证十一：**两次双跑其实是同一套**必须被抓住 ---- */
var badPair = S.themePairInvariant({
  night: { legend: LEGEND_NIGHT, bg: NIGHT_BG, gridContrast: CR_NIGHT_GRID },
  day: { legend: LEGEND_NIGHT, bg: NIGHT_BG, gridContrast: CR_NIGHT_GRID }
});
ok("自证：两主题给同一套色/底 → 「主题真的切了」必须红",
  !badPair.ok && badPair.failed.indexOf("主题真的切了·底色") >= 0,
  JSON.stringify(badPair.failed));
var halfPair = S.themePairInvariant({
  night: { legend: LEGEND_NIGHT, bg: NIGHT_BG, gridContrast: CR_NIGHT_GRID },
  day: { legend: LEGEND_NIGHT, bg: DAY_BG, gridContrast: CR_DAY_GRID }
});
ok("自证：只切了背景没切色 → 「主题真的切了·空闲色」红",
  !halfPair.ok && halfPair.failed.indexOf("主题真的切了·空闲色") >= 0, JSON.stringify(halfPair.failed));

/* ---- alpha 必须钉死，不能只断最终 CR ----
   理由：日间"把透明度调高"就能过 2.0（#94a3b8 @.85 = 2.052），但线的视觉重量全变了，
   而且会盖住填充档的层次。只断 CR 的话下一个人调到 .85 就绿灯。 */
group("网格线 alpha 与基色必须钉死（防「调透明度凑对比度」）");
eq("夜间 alpha 正好 0.40", S.GRID_GEOM.alpha.night, 0.40);
eq("日间 alpha 正好 0.60", S.GRID_GEOM.alpha.day, 0.60);
ok("自证：日间 #94a3b8 @.85 确实能过 2.0（所以只断 CR 会漏，必须钉 alpha）",
  gridContrast("rgba(148,163,184,0.85)", DAY_BG) >= 2.0,
  gridContrast("rgba(148,163,184,0.85)", DAY_BG).toFixed(3));

/* ---- 锁定斜纹：纹理层可辨度（压在它自己那个填充上） ---- */
group("锁定斜纹（纹理层，不是色档）");
var hatchN = S.hatchOverFillOk(S.HATCH.night, LEGEND_NIGHT);
var hatchD = S.hatchOverFillOk(S.HATCH.day, LEGEND_DAY);
ok("夜间斜纹压在空闲/预警/占用三档上都可辨", hatchN.ok, JSON.stringify(hatchN.failed));
ok("日间斜纹压在空闲/预警/占用三档上都可辨", hatchD.ok, JSON.stringify(hatchD.failed));

/* 结构断言：**一个 hex 通吃四档必然在某一端失效**，所以必须"与填充反向"。
   不做成"某个具体色值"的断言 —— 做的是方向断言：夜间斜纹比所有夜间填充都亮、
   日间斜纹比所有日间填充都暗。改色只要还保持反向就仍然过，反了就红。 */
function lumOf(hex) { return S.relLuminance(S.parseColor(hex)); }
var nightFills = S.HATCH.fills.map(function (k) { return lumOf(LEGEND_NIGHT[k]); });
var dayFills = S.HATCH.fills.map(function (k) { return lumOf(LEGEND_DAY[k]); });
ok("夜间斜纹比所有夜间填充都亮（浅条压在深填充上）",
  lumOf(S.HATCH.night) > Math.max.apply(null, nightFills),
  lumOf(S.HATCH.night).toFixed(4) + " vs max(fill) " + Math.max.apply(null, nightFills).toFixed(4));
ok("日间斜纹比所有日间填充都暗（深条压在浅填充上）",
  lumOf(S.HATCH.day) < Math.min.apply(null, dayFills),
  lumOf(S.HATCH.day).toFixed(4) + " vs min(fill) " + Math.min.apply(null, dayFills).toFixed(4));

/* 色值本身**待确认** —— 但"缺什么"已经变过一次，必须记对：
     之前：**缺样本**（全库 `locked=0`）→ 无从验证；
     现在：**有样本、缺渲染** —— seed 已给出 2 条真实 locked 库位（一条有货 200、
           一条零库存），但格口层还没有实例（`setSlotStates` 的 `applied` 恒为 0），
           "真实底色下的像素实测"仍做不了。性质已从**输入缺口**变成**实现缺口**。
   这一条极容易记错：**"样本到位了"不等于"这一档验过了"**。把 pending 改成
   confirmed，会把"实现没落地"混成"已经验过"。
   按 PM 口径：先锁行为，等渲染落地后用真实底色定值 + 补像素实测。
   不许造一个锁定库位来试色（会掩盖"这一档从没被真实数据穿过"）。
   **下面这条是「冻结值守卫」，不是普通断言**：它守的不是某个色值，是
   "这一档还没被验过"这件事本身。改成 `confirmed` 时，必须同时附上
   ≥1 条真实 locked 库位**在格口层渲染出来之后**的像素实测 —— 否则红的地方就是你对。 */
eq("斜纹色值状态 = pending（冻结值守卫：改 confirmed 必须同时附真实 locked 库位的像素实测）",
  S.HATCH.status, "pending");
if (S.HATCH.status === "pending") {
  pendingItem("锁定斜纹 **色值层已验 [桩测]**（见下面「[桩测]」组：3 档 × 2 主题，斜纹/填充 ≥ SEP_MIN）" +
    "· **真实库位观感仍做不到**：样本已有（2 条 locked 库位），但格口层无实例" +
    "（原判据是 `ws_twin3d.js::setSlotStates().applied === 0`，该模块已退役 155e16c；" +
    "新内核 `WsAsrsScene` 根本没有消费 `ws_slots` 的 slot 状态这条链路）" +
    "→ 缺的是渲染，不是样本。**实现缺口，不是输入缺口**；" +
    "⚠ 新内核要接上格口层，这一条才有落点 —— 现在连'没接'都不体现在任何数上");
}
function hatchCR(rgba, fillHex) {
  var f = S.parseColor(fillHex);
  return S.contrastRatio(S.compositeOver(rgba, f), f);
}
function minHatch(rgba, legend) {
  return Math.min.apply(null, S.HATCH.fills.map(function (k) { return hatchCR(rgba, legend[k]); }));
}
console.log("   夜间斜纹可辨度（空闲/预警/占用）：" + S.HATCH.fills.map(function (k) {
  return hatchCR(S.HATCH.night, LEGEND_NIGHT[k]).toFixed(3);
}).join(" / ") + "　最小 " + minHatch(S.HATCH.night, LEGEND_NIGHT).toFixed(3) + "（占用格）");
console.log("   日间斜纹可辨度：" + S.HATCH.fills.map(function (k) {
  return hatchCR(S.HATCH.day, LEGEND_DAY[k]).toFixed(3);
}).join(" / ") + "　最小 " + minHatch(S.HATCH.day, LEGEND_DAY).toFixed(3) + "（占用格）");

var hatchBad = S.hatchOverFillOk("rgba(85,99,125,0.90)", LEGEND_NIGHT);   // 与**空闲**填充同色
/* ⚠ 只在空闲档失效 —— 同一个色压在预警/占用上反而对比更强。
   这正是"必须逐档验"的理由：拿一档的结果推另外两档，会漏。 */
ok("自证：斜纹取与空闲同色 → **空闲档**红（另两档仍过，所以要逐档验）",
  hatchBad.ok === false && hatchBad.failed.length === 1 && /free/.test(String(first(hatchBad.failed))),
  JSON.stringify(hatchBad.failed));

/* 空闲描边：它表达"有主数据"（未建没有描边），所以必须压在自己的填充上看得见。 */
var EDGE_NIGHT = "rgba(203,213,225,0.55)";
var EDGE_DAY = "rgba(30,41,59,0.60)";
function edgeCR(rgba, fillHex) {
  var f = S.parseColor(fillHex);
  return S.contrastRatio(S.compositeOver(rgba, f), f);
}
ok("夜间空闲描边对空闲填充 ≥ SEP_MIN（实测 " + edgeCR(EDGE_NIGHT, LEGEND_NIGHT.free).toFixed(3) + "）",
  edgeCR(EDGE_NIGHT, LEGEND_NIGHT.free) >= S.SEP_MIN);
ok("日间空闲描边对空闲填充 ≥ SEP_MIN（实测 " + edgeCR(EDGE_DAY, LEGEND_DAY.free).toFixed(3) + "）",
  edgeCR(EDGE_DAY, LEGEND_DAY.free) >= S.SEP_MIN);
ok("两主题描边权重接近（2.34 vs 2.41，差 < 0.15）",
  Math.abs(edgeCR(EDGE_NIGHT, LEGEND_NIGHT.free) - edgeCR(EDGE_DAY, LEGEND_DAY.free)) < 0.15,
  edgeCR(EDGE_NIGHT, LEGEND_NIGHT.free).toFixed(3) + " vs " + edgeCR(EDGE_DAY, LEGEND_DAY.free).toFixed(3));

/* ==========================================================================
   [桩测] 锁定库位：从「分类」到「色值」整条链走一遍
   --------------------------------------------------------------------------
   ⚠ 为什么标 `[桩测]` 而不是 `[可重放]`：这一档**还没被真实数据穿过屏幕**——
     样本已有（2 条真实 locked 库位），但格口层无实例、颜色写不进去（`applied=0`）。
     但"色值够不够分辨"这件事**可以脱离样本验证** —— 输入是我们
     写在测试里的显式夹具（人人可见、可重放），不是往库里塞一行假数据。
     判据：**写在测试里的 fixture 是证据；悄悄塞进环境里的行是污染。**
     所以这一组证的是「色值层」，**不是**「真实库位上看着够不够」—— 后者等渲染。
   ⚠ 为什么不能只靠上面那 6 条 `hatchOverFillOk`：那 6 条直接喂 legend 的键，
     **绕过了 classifySlot**。哪天有人把 locked 分支接错档（或让 state 回到旧的
     "locked" 枚举），那 6 条仍然会全绿。这一组走的是
     `夹具 → classifySlot → legend[state] → 斜纹合成 → 对比度` 整条链。
   ========================================================================== */
group("[桩测] 锁定库位：分类 → 色值（输入是显式夹具，不是真实底色）");

var LOCK_FIXTURES = [
  { name: "锁定·空", rec: { hasLocation: true, qty: 0, status: "locked" }, expect: "free" },
  { name: "锁定·有货", rec: { hasLocation: true, qty: 100, status: "locked" }, expect: "busy" },
  { name: "锁定·预警", rec: { hasLocation: true, qty: 0, status: "locked", failed: [{ taskNo: "WT-1" }] }, expect: "warn" }
];
var LOCK_THEMES = [
  { name: "夜", legend: LEGEND_NIGHT, hatch: S.HATCH.night },
  { name: "日", legend: LEGEND_DAY, hatch: S.HATCH.day }
];
LOCK_FIXTURES.forEach(function (f) {
  var c = S.classifySlot(f.rec);
  eq("[桩测] " + f.name + " → state=" + f.expect + " 且 locked=true",
    [c.state, c.locked], [f.expect, true]);
  LOCK_THEMES.forEach(function (t) {
    var fill = t.legend[c.state];
    var cr = hatchCR(t.hatch, fill);
    ok("[桩测] " + t.name + "间 " + f.name + "：斜纹压在**它自己那一档**填充上 ≥ SEP_MIN（实测 " +
      cr.toFixed(3) + "，填充 " + fill + "）", cr >= S.SEP_MIN, fill);
  });
});
/* 夹具覆盖度：删掉一档就等于那档没验，而"没验"和"验过"在报告里长得一样。 */
eq("[桩测] 夹具覆盖全部 3 个非未建档（缩了夹具就等于缩了取证范围）",
  LOCK_FIXTURES.map(function (f) { return f.expect; }).sort(), ["busy", "free", "warn"]);
LOCK_THEMES.forEach(function (t) {
  console.log("   " + t.name + "间 锁定格斜纹/填充：" + LOCK_FIXTURES.map(function (f) {
    return f.expect + " " + hatchCR(t.hatch, t.legend[f.expect]).toFixed(3);
  }).join(" / "));
});

/* 形态不变式 */
group("形态不变式");
var shapeOk = S.shapeInvariantOk({
  unbuiltHasFill: false, unbuiltHasStroke: false,
  freeHasFill: true, freeHasStroke: true,
  lockedHasOwnColor: false, legendRows: { color: 4, hatch: 1 }
});
ok("形态：未建无填充无描边 + 空闲有填充有描边 + 锁定无色档 → 过", shapeOk.ok, JSON.stringify(shapeOk.failed));
var shapeBad = S.shapeInvariantOk({
  unbuiltHasFill: true, unbuiltHasStroke: false,
  freeHasFill: true, freeHasStroke: true,
  lockedHasOwnColor: false, legendRows: { color: 4, hatch: 1 }
});
ok("自证：未建被加了填充 → 形态断言必须红",
  !shapeBad.ok && shapeBad.failed.indexOf("未建无填充") >= 0);
var shapeBad2 = S.shapeInvariantOk({
  unbuiltHasFill: false, unbuiltHasStroke: false,
  freeHasFill: true, freeHasStroke: true,
  lockedHasOwnColor: true, legendRows: { color: 5, hatch: 1 }
});
ok("自证：锁定又被做成第 5 个色档 → 两条都红",
  !shapeBad2.ok && shapeBad2.failed.indexOf("锁定是纹理层不是色档") >= 0 &&
  shapeBad2.failed.indexOf("图例仍是 5 行 = 4 色片 + 1 纹理样片") >= 0,
  JSON.stringify(shapeBad2.failed));

/* ==========================================================================
   9. 颜色与合成
   ========================================================================== */
group("颜色");
eq("parseColor #rrggbb", S.parseColor("#55637d"), [0x55, 0x63, 0x7d]);
eq("parseColor #rgb", S.parseColor("#fff"), [255, 255, 255]);
eq("parseColor rgb()", S.parseColor("rgb(85, 99, 125)"), [85, 99, 125]);
var cWhite = S.parseColor("#ffffff"), cBlack = S.parseColor("#000000");
ok("黑白对比 = 21:1", Math.abs(S.contrastRatio(cWhite, cBlack) - 21) < 0.01,
  String(S.contrastRatio(cWhite, cBlack)));
/* rgba 必须合成后再比 —— 直接拿 alpha 当"更淡的颜色"会算高 */
var comp = S.compositeOver("rgba(148,163,184,0.45)", S.parseColor(NIGHT_BG));
var crGrid = S.contrastRatio(comp, S.parseColor(NIGHT_BG));
ok("rgba .45 合成到夜间底 → 2.42（与手算一致）", Math.abs(crGrid - 2.4172) < 0.01, String(crGrid));
ok("夜间起点 .40 实测 2.16 ∈ [2.0, 空闲 3.09)",
  CR_NIGHT_GRID >= 2.0 && CR_NIGHT_GRID < 3.09, String(CR_NIGHT_GRID));
ok("日间 .60 + rgb(100,116,139) 实测 2.22 ∈ [2.0, 空闲 3.04)",
  CR_DAY_GRID >= 2.0 && CR_DAY_GRID < 3.05, String(CR_DAY_GRID));

/* ==========================================================================
   10. CSS 变量读取
   ========================================================================== */
group("legendFromCSS");

function fakeStyle(map) {
  return { getPropertyValue: function (k) { return map[k] === undefined ? "" : map[k]; } };
}
var fullStyle = fakeStyle({
  "--w-slot-free": "#55637d", "--w-slot-busy": "#38bdf8", "--w-slot-warn": "#ef4444",
  "--w-slot-grid": NIGHT_GRID, "--w-slot-free-edge": "#64748b", "--w-slot-hatch": "#94a3b8"
});
var lg = S.legendFromCSS(fullStyle);
ok("6 个变量都在 → ok", lg && lg.ok === true, JSON.stringify(lg && lg.missing));
eq("读到空闲色", lg.free, "#55637d");
eq("没有 locked 变量（锁定不是色档）", Object.keys(S.CSS_VARS).indexOf("locked"), -1);

var partial = S.legendFromCSS(fakeStyle({ "--w-slot-free": "#55637d" }));
ok("缺变量 → ok=false 且列出缺失（不给默认色）", partial.ok === false && partial.missing.length === 5,
  JSON.stringify(partial.missing));
ok("缺变量时缺失项为 null（不是空串/默认色）", partial.busy === null);
eq("没有 style 对象 → null", S.legendFromCSS(null), null);

/* ==========================================================================
   11. 探针契约（QA 的断言靠它）
   ========================================================================== */
/* ⚠⚠ **契约的字段清单由实现生成，不在 `ws_slots.js` 里手写。**
   历史：那里原来手写 10 个字段（`viewport/camera/slotGrid/keyOf/slots/
   materialColors/classSets/rendererInfo/disposed/raf`），而 `WsTwin3D.debug()`
   真实返回另外 15 个 —— **两个集合完全不相交、没有任何实现返回那 10 个**。
   后果不是"少校验几个字段"，是照它写的断言会在 `undefined` 上**静默通过**，
   得到一串永远绿的断言。
   判据：**没有实现者的契约，比没有契约更坏。**

   ⚠⚠ **它当天就红过一次 —— 下面是原始输出，这是"为什么必须从实现比对"的唯一实证。**

   改完第一遍跑：**15 字段、全绿**（`契约字段 === 实现字段` 通过）。接着跑变异测试时突然红：

   ```
   2) 契约字段 === 实现字段（顺序也一致；static/js/ws_twin3d.js → WsTwin3D.debug()）
      → got  ["dark","bg",…,"slotLayer","perf","frame"]
        want ["dark","bg",…,"slotLayer","light","perf","frame"]
   3) 实现里也没有漏声明的字段（防『实现了但契约不知道』）  → 没声明的：light
   ```

   原因：`fv-rackscene` 在这中间给 `debug()` 加了 `light`（光照校准三个数）。
   **没有任何人通知我，检查器自己红的，而且直接说出少了谁。**

   对照一下"手抄清单"在这个场景下的两种结局：
     · **只抄不比对** → 校验器绿、内容少一项，**永远不报警**（本文件改造前的状态）；
     · **抄 + 每次跟源码比对** → 一漂就红，并指出少了哪一项（现状）。

   ⚠ **键的清单从实现来；类型和可空性只能人来声明。** 这不是偷懒，是分工：
     源码里 `bg: cond ? a : b`、`slotLayer: slotLayerInfo()` 这类表达式
     推不出 `string|null` 还是 `object`，硬推会得到一个假精确的结论。
     所以规则是：**键集合每次跟实现比（漂了必红）；类型由人声明（错了靠样本自证）。**
     `qa-polish` 说"这份仍是手抄副本"——**在键这一维不成立**（每次比对），
     在类型这一维成立，而那一维恰恰是推不出来的。

   下面这条断言就是那个"唯一真值 = 实现"的检查器：直接从 `ws_twin3d.js` 源码里
   解析 `debug()` 返回对象的键，与 `S.PROBE_FIELDS` 逐项比对。
   漂了会红，且红的信息写着**哪一边少了谁**。 */
group("探针契约（字段清单由实现生成）");

var fsMod = require("fs");
var pathMod = require("path");
/* ⚠⚠ **2026-11-01 救活记录：这份文件从 2026-10-31 起就是死的。**
   --------------------------------------------------------------------------
   `ws_twin3d.js` 在提交 `155e16c`（"chore: 退役旧参数化 3D（ws_twin3d.js）与 5 个针对它的探针"）
   里被删除 —— 大屏中间那块换成 `asrs_scene` 内核，适配层是 `ws_asrs_scene.js`。
   而本行原来是**裸的 `fs.readFileSync`**：文件没了 → `ENOENT` → **本文件在第 1345 行整个崩掉**，
   后面 700 多行、上百条断言一次都没跑过。`tools/check.sh` 也不引用本文件，
   所以它从那一刻起是"文件在、无人执行、看着有覆盖"的状态。

   判据（这一条比"修好"更重要）：**死测试比没有测试更糟。**
   它在目录里，新人会以为这块有保护网；而它其实一条都没跑过。

   修法：**只把"读文件"这一步包起来**，读不到就明确报"该段跳过"，
   其余断言照常跑。不允许为了让它变绿而删断言 —— 每一段删掉都要能说出
   "它测的东西已经不存在了"或"它已被 X 覆盖"。 */
var TWIN_SRC_NAME = "ws_twin3d.js";
var twinSrc = null, twinSrcErr = null;
try {
  twinSrc = fsMod.readFileSync(pathMod.join(__dirname, TWIN_SRC_NAME), "utf8");
} catch (e) {
  twinSrcErr = (e && e.code) || String(e && e.message);
}
if (twinSrc === null) {
  skipItem("探针契约的「唯一真值 = 实现」那 4 条（解析 " + TWIN_SRC_NAME + " → debug() 字段）",
    "被测实现已退役（提交 155e16c 删除了 `" + TWIN_SRC_NAME + "`，readFileSync 报 " + twinSrcErr +
    "）。它守的契约是「`ws_slots.js::PROBE_FIELDS` 的键集合必须等于某个真实 `debug()` 的返回键集」——" +
    "**现在没有任何实现返回那一组字段**（新内核 `ws_asrs_scene.js::WsAsrsScene.debug()` 返回的是 " +
    "lib/name/cells/left/why/drawCalls/camera/modelBox/wholeUnreg/tokens/instances/insets，集合完全不相交），" +
    "所以这 4 条**无处可比**，只能跳过。⚠ 接手方：新内核的探针契约目前**没有任何断言在守** —— 这是本文件退役后暴露出的真实空缺，不是本文件能补的");
  console.log("   ⚠ 跳过：`" + TWIN_SRC_NAME + "` 不存在（" + twinSrcErr +
    "）→ 本组 4 条「契约 === 实现」断言无从比对，其余断言继续");
}
var di = twinSrc === null ? -1 : twinSrc.indexOf("debug: function () {");
var dj = twinSrc === null ? -1 : twinSrc.indexOf("frameStats: frameStats,", di);
var debugBlock = (di >= 0 && dj > di) ? twinSrc.slice(di, dj) : "";
var implKeys = [], kRe = /\n\s{6}([A-Za-z_$][\w$]*):/g, kM;
while ((kM = kRe.exec(debugBlock))) implKeys.push(kM[1]);
var declaredKeys = S.PROBE_FIELDS.map(function (f) { return f.name; });

/* 类型是契约的另一半：**只写名字的声明，等于没说这个字段长什么样**。
   ⚠ 本轮的实例，写在这里免得下一个人重犯：
     `disposed` 活着的时候是 `false`、dispose 之后是 `true` —— **始终是 boolean**；
     变成对象的是 `debug()` 的**返回值**（`{disposed:true, viewport:null, camera:null, classSets:null}`），
     不是 `disposed` 这个字段。两句话一混，下一个人就会按对象去断言，
     然后红在类型上 —— 而红的原因与被测行为**无关**（判据：那条失败是"东西坏了"还是"说法错了"）。
   白名单是"能写出来的类型"，不是"实现里有什么" —— 后者会让这条断言变成同义反复。 */
var PROBE_TYPES = ["string", "number", "boolean", "object", "array"];
var badType = S.PROBE_FIELDS.filter(function (f) {
  return PROBE_TYPES.indexOf(f.type) < 0;
}).map(function (f) { return f.name + ":" + (f.type === undefined ? "(缺 type)" : f.type); });
eq("每一项声明都带合法 type（只写名字 = 契约少一半）", badType, []);

if (twinSrc !== null) {
ok("能从源码解析出 debug() 的字段（解析失败要先红在这条，而不是让下面几条空跑）",
  implKeys.length >= 10, "解析到 " + implKeys.length + " 个：" + implKeys.join(","));
eq("契约字段 === 实现字段（顺序也一致；" + S.PROBE_SOURCE + "）", declaredKeys, implKeys);
ok("契约里剩下的每一项都真的在实现里（防『声明了但没人实现』）",
  declaredKeys.every(function (n) { return implKeys.indexOf(n) >= 0; }),
  "多出来的声明：" + declaredKeys.filter(function (n) { return implKeys.indexOf(n) < 0; }).join(","));
ok("实现里也没有漏声明的字段（防『实现了但契约不知道』）",
  implKeys.every(function (n) { return declaredKeys.indexOf(n) >= 0; }),
  "没声明的：" + implKeys.filter(function (n) { return declaredKeys.indexOf(n) < 0; }).join(","));
}

/* 一份**形状正确的样本**（值只是样本：颜色会换主题、尺寸会随窗口变，
   所以 `probeContract` 只校验类型与可空性，不校验值）。 */
var goodProbe = {
  dark: false,
  bg: "f3f6fb",
  steel: "2563eb", beam: "d97706", stacker: "0891b2",
  conveyor: "94a3b8", led: "d97706",
  ground: "e8eef6",
  fogColor: null,                       // 雾默认关 —— 实测决定，不是缺陷
  size: [1562, 701],
  zoom: 1.0,
  pickables: 0,
  slotLayer: { visible: true, objects: 0, capacity: 0, states: 0, statesVisible: true },
  light: {
    space: "linear", cal: "measured", gainDay: 1.164,
    dayDeclared: "#e8eef6", dayRendered: "#e8eef6"
  },
  perf: { calls: 0, triangles: 0, geometries: 0 },
  frame: { pxPerUnit: 11.94 },
  /* 2026-10-22 补：实现方新增的四个顶层字段（他声明停止编辑的 `fd8076480a6a` 那一版）。
     ⚠ 合成探针是**手写的**，所以它会漂 —— 加字段的人要同时加这里与 `PROBE_FIELDS`。
     `disposed` 这里给 `false`（活探针的形态）；dispose 后是对象，由浏览器段断言。 */
  viewport: { w: 1600, h: 900, dpr: 1, bw: 1600, bh: 900 },
  camera: { azimuthDeg: 36.25, elevationDeg: 25.5, fill: 0.97, radiusFactor: 2.061 },
  classSets: { expandedOuter: 0, innerStocked: 0, grey: 0, hatchShown: 0, unresolved: null },
  disposed: false
};
ok("完整探针 → 契约过", S.probeContract(goodProbe).ok, JSON.stringify(S.probeContract(goodProbe).problems));

var missProbe = Object.assign({}, goodProbe);
delete missProbe.bg;
var pc = S.probeContract(missProbe);
ok("自证：缺字段 → 必须红", pc.ok === false && pc.problems.join().indexOf("缺字段 bg") >= 0,
  JSON.stringify(pc.problems));
var nullProbe = Object.assign({}, goodProbe, { dark: null });
ok("自证：不可为 null 的字段给了 null → 红", S.probeContract(nullProbe).ok === false);
var nullOk = Object.assign({}, goodProbe, { bg: null, ground: null, fogColor: null, perf: null });
ok("可为 null 的字段给 null → 过（表示「确实不知道」/「这一层没开」）", S.probeContract(nullOk).ok,
  JSON.stringify(S.probeContract(nullOk).problems));
var extra = Object.assign({}, goodProbe, { extraDiag: 123 });
ok("多字段允许（加诊断信息不算破坏契约）", S.probeContract(extra).ok);
eq("没有探针对象 → 明确报错", S.probeContract(null).ok, false);

/* 自证：如果契约还留着旧的 10 个字段，上面「契约 === 实现」那条必须红。
   这条不复制旧清单（那就是第二份真值），而是证明**旧清单确实与实现不相交** ——
   用一条"交集为空"的计算说明当年那份契约一个字都对不上。

   ⚠ 2026-10-22 **这条断言已删除**，原因是它断言的是一个"历史事实"，而历史事实会随时间变假：
   实现方新增的四个字段恰好复用了旧幻想清单里的名字（`viewport` / `camera` /
   `classSets` / `disposed`），于是"交集为空"变成了假 —— 而**名字相同 ≠ 同一件东西**：
   旧的 `viewport` 是当年那份没有实现者的契约里凭空写的，新的 `viewport` 是实现真的返回。

   为什么不能改成"交集 = 这 4 个名字"：那会变成一条**同义反复**（用当前结果去定义期望值），
   下次再加字段它还会红，而红的原因与被测对象无关。
   正确的替代是**按来源**判（"旧清单有没有实现者"），而那件事机器判不了 ——
   它属于人工记录，见 `PROBE_SOURCE` 与本文档头部。这跟判据"断言历史会随时间变假"是同一条。

   旧清单保留在此仅作历史记录，**不参与任何断言**： */
var OLD_10_HISTORICAL = ["viewport", "camera", "slotGrid", "keyOf", "slots",
  "materialColors", "classSets", "rendererInfo", "disposed", "raf"];

/* ⏳ 探针待补两个字段（**不计入「未取证」**，见下）：
     slotLayer.unresolvedCount : number
     slotLayer.unresolved      : [{ code, zone, why }]   ← 不含 library 键
   为什么必须有：`slots[]` 里只会有**已落户**的格口，那 5 条未落户根本不会出现
   → 报告上看不见"5 格待落户"这件事，R17 的"待落户必须可见"就落不了地。

   ⚠ 为什么**不**进「未取证」计数：这是**输入缺口**（等业务方确认归属），
     不是**证据缺口**（等一个验证动作）。两者混在一起会让"3 项未取证"那个数
     重新失去意义 —— 它本来是"我该验但还没验"的清单，不是"世界还没给我数据"。

   字段到位后要加的四条（顺序别换，第四条最容易被漏，第一条**不许写字面量**）：
     ① unresolvedCount === 「输入里 library 为空的记录」条数   ← **不是 `=== 5` / `=== 7`**
        为什么：这个数随 seed 变。`=== 5` 那条在 seed 加 2 条锁定样本之后就必然红，
        而**红的原因跟"东西坏了"完全无关**，只是"数据多了一行"。
        判据：**这条失败时是"东西坏了"还是"东西变了"？答"变了"的不许是字面量断言。**
        记录（不是断言）：截至 PM 核库那次，34 条库位 / 7 条有坐标 / `library` 全为空
        → 当时应为 **7**。这个 7 写在这里只是"截至那一刻的观测"，**不许进断言**。
     ② unresolved[] 每个元素不含 library 键（`Object.hasOwn` 判，不是 `!u.library`）
     ③ slots[] 里不出现未落户的坐标
     ④ unresolvedCount + 已落户格口数 === 应落户总数   ← 防"挑出去之后没人管了"
        这条是**关系式**，`5 → 7` 那次变化它不变 —— 这就是它该是主断言的理由。 */
console.log("   ⏳ 待补探针字段：slotLayer.unresolvedCount / slotLayer.unresolved[]" +
  "（数据缺口，不计入未取证；到位后补 4 条断言，①用关系式不用字面量，④是会计恒等式）");

group("slots[] 元素契约（4 档 + 2 布尔）");
var goodSlot = { state: "busy", locked: false, hasInnerStock: true };
ok("合法元素 → 过", S.slotContract(goodSlot).ok, JSON.stringify(S.slotContract(goodSlot).problems));
ok("locked=true 叠在 busy 上 → 过（正交）",
  S.slotContract({ state: "busy", locked: true, hasInnerStock: false }).ok);
var oldState = S.slotContract({ state: "locked", locked: true, hasInnerStock: false });
ok("自证：state='locked'（旧 5 档值）→ 必须红且写明已废止",
  oldState.ok === false && /已废止/.test(oldState.problems.join()), JSON.stringify(oldState.problems));
ok("自证：state='occupied'（旧名）→ 必须红",
  S.slotContract({ state: "occupied", locked: false, hasInnerStock: false }).ok === false);
ok("自证：locked 用 0/1 代替布尔 → 红",
  S.slotContract({ state: "free", locked: 1, hasInnerStock: false }).ok === false);
ok("自证：hasInnerStock 缺失 → 红",
  S.slotContract({ state: "free", locked: false }).ok === false);
ok("自证：unbuilt 却 locked=true → 红（无记录就没有 status）",
  S.slotContract({ state: "unbuilt", locked: true, hasInnerStock: false }).ok === false);

/* ==========================================================================
   12. humanAge 的时间必须可钉死（否则断言会随运行时刻漂）
   ========================================================================== */
group("humanAge");
eq("72 分钟", S.humanAge("2026-10-21T09:00:00Z", Date.parse("2026-10-21T10:12:00Z")), "1h12m");
eq("45 秒", S.humanAge("2026-10-21T10:11:15Z", Date.parse("2026-10-21T10:12:00Z")), "45s");
eq("未来时间不出现负数", S.humanAge("2026-10-21T11:00:00Z", Date.parse("2026-10-21T10:12:00Z")), "0s");
eq("空值给 —", S.humanAge(null, Date.now()), "—");

/* ==========================================================================
   13. 静态检查（守"未来有人觉得换个写法更简单"）
   ========================================================================== */
group("静态检查：网格线不许用 LineSegments");

var JS_DIR = path.join(__dirname);
var files = fs.readdirSync(JS_DIR).filter(function (f) { return /\.js$/.test(f); });
var wsFiles = files.filter(function (f) { return /^ws_.*\.js$/.test(f) && !/\.test\.js$/.test(f); });
ok("扫到了 ws_*.js 文件（否则这条检查是空跑）", wsFiles.length >= 1, wsFiles.join(","));

/* 只扫 `ws_*` 这一族（仓库大屏/孪生的本特性范围），避免误伤别处的辅助线。
   扫的是**剥掉注释后的代码**：注释里当然会提到 LineSegments（那是在解释为什么不用），
   把注释也扫进去会逼着后来人不敢写解释 —— 那是把守卫变成敌人。
   `allow-line` 注释是**逃生口**：真有正当用途时在同一行或上一行写明理由，
   这条检查就放过 —— 要求写理由比一律禁止更耐久。 */
function stripComments(src) {
  /* 块注释按等长空白替换（保留换行），行号才不会错位 */
  var out = src.replace(/\/\*[\s\S]*?\*\//g, function (m) {
    return m.replace(/[^\n]/g, " ");
  }).replace(/\/\/[^\n]*/g, function (m) {
    return m.replace(/[^\n]/g, " ");
  });
  return out;
}
var lineHits = [];
/* 匹配的是**用法**，不是"这个词出现过"。只在字符串/注释里提到 LineSegments 是
   正当的（那是在解释为什么不用它），禁掉会逼人不敢写解释。 */
var BAD_PRIMITIVE = /new\s+(?:THREE\.)?LineSegments|new\s+(?:THREE\.)?LineBasicMaterial|\.linewidth\s*=/;
wsFiles.forEach(function (f) {
  var raw = fs.readFileSync(path.join(JS_DIR, f), "utf8").split(/\r?\n/);
  var code = stripComments(raw.join("\n")).split(/\r?\n/);
  code.forEach(function (ln, idx) {
    if (!BAD_PRIMITIVE.test(ln)) return;
    var prevRaw = idx > 0 ? raw[idx - 1] : "";
    var curRaw = raw[idx] || "";
    if (/allow-line/.test(curRaw) || /allow-line/.test(prevRaw)) return;
    lineHits.push(f + ":" + (idx + 1) + "  " + ln.trim().slice(0, 90));
  });
});
ok("ws_*.js 的代码（剥注释后）没有实例化 LineSegments / LineBasicMaterial / 设 linewidth",
  lineHits.length === 0, lineHits.join(" | "));

/* 这条检查自己也要能红：拿一段真实代码喂给它，必须被抓出来。
   否则"扫了但没命中"和"压根没扫"在报告里长得一样。 */
ok("自证：扫描器能抓到 `new THREE.LineSegments(...)`",
  BAD_PRIMITIVE.test(stripComments("var g = new THREE.LineSegments(geo, mat);")));
ok("自证：扫描器能抓到 `mat.linewidth = 1.5`",
  BAD_PRIMITIVE.test(stripComments("mat.linewidth = 1.5;")));
ok("自证：注释里的 LineSegments 不算违规（否则没人敢写解释）",
  !BAD_PRIMITIVE.test(stripComments("/* 不要用 LineSegments，用 quad */")));
ok("自证：错误提示文字里提到 LineSegments 不算违规",
  !BAD_PRIMITIVE.test(stripComments('msg = "primitive=" + p + (p === "LineSegments" ? "不许" : "");')));

/* ==========================================================================
   13b. 断言里不许 `[0].` 直接取值 —— 一律走 `first()`
   --------------------------------------------------------------------------
   这条守的不是风格，是**崩**：`ok`/`eq` 失败不会中止执行，所以上一条红了之后
   代码照跑；此时 `arr[0].why` 若赶上 `arr` 为空 → TypeError →
   **整组中断、连汇总行和已红的清单都不打**，而崩看起来像环境问题。
   本轮实证：坐标校验整体失效时，`id65AsB.rejected[0].why` 就把整个套件崩掉了，
   那次运行**一条汇总行都没有**（见 `_fv_mut_webslots.pre.log`）。
   扫的是**剥掉注释后的代码** —— 注释里当然会写 `[0]`（那是在解释为什么不用）。 */
group("静态检查：断言里不许 `[0].` 直接取值（崩会抹掉已经红掉的清单）");

var selfPath = path.join(__dirname, "ws_slots.test.js");
var selfRaw = fs.readFileSync(selfPath, "utf8").split(/\r?\n/);
/* 先剥注释、再**逐行**剥字符串字面量：
   断言名里写一句「不许 `[0].` 取值」本身就会命中，而那只是文案，不是取值 ——
   不剥字符串的话，这条守卫第一件事就是红它自己。
   ⚠ 为什么是"逐行"而不是整车：本文件里到处是含引号的正则（`/'(?:…)/`），
   整车剥会让一条字符串跨行吞掉后面的代码，行号错位、结论作废。 */
function stripStrings(src) {
  return src.replace(/"(?:[^"\\]|\\.)*"/g, '""').replace(/'(?:[^'\\]|\\.)*'/g, "''");
}
var selfCode = stripComments(selfRaw.join("\n")).split(/\r?\n/).map(stripStrings);
/* 只禁 `[0].`：**"数组可能为空"只对第一个元素意味着"没有"**。
   `[1].` 的空缺属于另一类（结构不对），由解析器自己的自证守，不在这里一刀切。 */
var BAD_INDEX = /\[\s*0\s*\]\s*[\)\.]/;
var indexHits = [];
selfCode.forEach(function (ln, idx) {
  if (BAD_INDEX.test(ln)) indexHits.push("第 " + (idx + 1) + " 行  " + selfRaw[idx].trim().slice(0, 80));
});
ok("断言代码里没有 `[0].` 直接取值（有的话：空数组时会把整组崩掉）",
  indexHits.length === 0, indexHits.join(" | "));
/* 自证：扫描器真的抓得住 —— 否则"扫了没命中"和"压根没扫"在报告里长得一样 */
ok("自证：扫描器能抓到 `arr[0].why`", BAD_INDEX.test(stripComments('var x = arr[0].why;')));
ok("自证：`arr[0]` 本身（不取属性）不算违规 —— 取值不等于取值后再取属性",
  !BAD_INDEX.test(stripComments("var k = parts[0];")));
ok("自证：注释里写 `[0].why` 不算违规（否则没人敢写解释）",
  !BAD_INDEX.test(stripComments("/* 不要写 arr[0].why，用 first(arr).why */")));

group("slotGrid 只有一个实现 + 出参与 oracle 一致");

var slotGridDefs = [];
files.forEach(function (f) {
  if (/\.test\.js$/.test(f)) return;
  var src = fs.readFileSync(path.join(JS_DIR, f), "utf8");
  var re = /function\s+slotGrid\b|slotGrid\s*[:=]\s*function|\bslotGrid\s*=\s*function/g;
  var m;
  while ((m = re.exec(src))) slotGridDefs.push(f);
});
if (slotGridDefs.length === 0) {
  pendingItem("slotGrid(lib) 尚未交付（fv-rackscene 在 asrs_params.js 里实现，等交回后本组会比对 oracle）");
} else {
  eq("slotGrid 定义只允许出现在 1 个文件里", slotGridDefs.length, 1);
  eq("slotGrid 定义在 asrs_params.js（几何唯一来源）", slotGridDefs[0], "asrs_params.js");
}

/* 出参必须与这里的 oracle 一致。
   ⚠ 这里**不接受任何形式的"调不通就跳过"**：`slotGrid` 交付后若入参签名或返回值形状
     变了，必须硬红并说清哪一处不一致 —— 否则"没比上"和"比上了且一致"在报告里长得一样。
     ⚠ 所有调用都包 try/catch：断言抛异常会中断整个文件，后面几十条就跑不到，
       那又变成"看着有测试实际没跑"（旧版就是这么翻车的）。 */
var AP = null;
try { AP = require("./asrs_params.js"); } catch (e) { AP = null; }

var SHORT2LIB = { "A": "A", "B": "B", "四向": "multi" };
function libOf(libraryKey) {
  for (var i = 0; i < (AP && AP.ASRS_LIBRARIES || []).length; i++) {
    if (SHORT2LIB[AP.ASRS_LIBRARIES[i].short] === libraryKey) return AP.ASRS_LIBRARIES[i];
  }
  return null;
}

if (!AP) {
  pendingItem("asrs_params.js 读不到（require 失败）—— oracle 一致性没法比");
} else {
  /* ---- 与 slotGrid 无关的一半：ASRS_LIBRARIES 自己的几何 ---- */
  GRIDS.forEach(function (g) {
    var hit = libOf(g.library);
    ok("ASRS_LIBRARIES 有 " + g.library + "，且 cols/levels/rows/depths 与 oracle 一致",
      !!hit && hit.cols === g.cols && hit.levels === g.levels &&
      hit.rows === g.rows && hit.depths === g.depths,
      hit ? JSON.stringify({ cols: hit.cols, levels: hit.levels, rows: hit.rows, depths: hit.depths })
        : "没找到");
  });

  if (typeof AP.slotGrid !== "function") {
    pendingItem("asrs_params.js 没有导出 slotGrid —— 索引约定与几何的唯一来源还没接上");
  } else {
    /* ---- 逐库比出参 ----
       ⚠ 入参：库对象**或**库标识字符串（fv-rackscene 这版两者都收）。
         曾经这里钉着一个缺陷：传字符串**静默返回 null**（null 三义里最坏的一种 ——
         "入参不对"伪装成"没这个库"）。**缺陷已修，本组断言随之翻转**：
           · 合法字符串 → 返回对象（不是 null）；
           · 不认识的库标识 → **抛错**并列出可用标识；
           · 类型不对（null / 数字） → **抛错**且说明要什么。
         这就是当初写"修好后请改成断言抛错，别顺手删掉"的用处 —— 它逼我们回来翻转，
         而不是让"静默 null"悄悄留在那里。 */
    var sgA = AP.slotGrid("A");
    ok("slotGrid('A')（合法字符串）→ 返回对象，不再静默 null",
      !!sgA && typeof sgA === "object" && sgA.cells > 0, String(sgA));
    throws("slotGrid('ZZZ')（不认识的库）→ 抛错并列出可用标识",
      function () { AP.slotGrid("ZZZ"); }, /找不到库|可用的库标识/);
    throws("slotGrid(null) → 抛错并说明要什么（不许把类型错伪装成'没这个库'）",
      function () { AP.slotGrid(null); }, /需要库对象/);
    throws("slotGrid(123) → 抛错（同上，类型错必须与'没这个库'分开）",
      function () { AP.slotGrid(123); }, /需要库对象/);

    /* ⚠ **钉住一个已知缺陷（不是认可它的行为）。**
       手搓对象（`{name: "…"}`，没有 cols/levels）会被原样采信，
       缺的字段当 0 → 返回 `cells: 0, keys: [], nominal: 0`，**不抛错**。
       调用方拿到一张空网格且没有任何报错 —— 屏幕上的表现是"这个库没有格口"，
       排查方向直接跑偏。**空图最像"数据问题"，而它其实是"入参不完整"。**
       这和 `id=65` 是同一类：**"不知道"被降级成一个合法的正常状态**（判据 30）。

       为什么钉住而不判红：
         · 修它要动 `asrs_params.js`，那不是我的文件（`fv-rackscene` 的）；
         · 但**不能因此不记录** —— 一条没人钉的缺陷，下一个人会以为是设计。
       修好之后这条会红，红的时候请把它翻成：
         `throws("slotGrid({name}) → 抛错（入参形状不完整）", …, /cols|字段/)`
         —— 翻法参考本文件 13 组里 `slotGrid('A')` 那次（曾经返 null，交付后翻成三条抛错断言）。 */
    /* 2026-10-22 已修：`asrs_params.js::slotGrid()` 现在对"入参形状不完整"抛错
       （缺 cols/levels/rows/depths 或为 0 都不返回空网格）。按上面留的翻法翻成抛错断言 ——
       从"钉住缺陷"变成"钉住正确行为"。修改由 `fv-rackscene` 按其注释执行，owner 复核即可。 */
    var bareErr = null;
    try { AP.slotGrid({ name: "堆垛机库 · 货架A" }); } catch (e) { bareErr = e && e.message; }
    ok("slotGrid({name}) → 抛错（入参形状不完整；不返回 cells=0 的空网格）",
      !!bareErr && /cols|levels|rows|depths/.test(bareErr), String(bareErr).slice(0, 130));

    /* ---- 库身份的四种叫法必须落回**同一个**库（2026-11-01 新增，补一个真实空缺）----
       `asrs_params.js` 的注释写着：「字符串按 short / name / kind / **db（数据库 token）**
       四种写法查……四种写法是**同一个库的四种叫法**，不是四套词表」，
       并写清了不这么做的后果 —— 而且后果是**静默的**：
         `stacker_a|1,1,12,7` 与 `A|1,1,12,7` 会拼成两个键，数据来了但一格都不亮、也不报错。

       ⚠ 为什么必须在这里补：那条归一原来还有第二个落点 `ws_twin3d.js::canonLibrary()`，
         该模块 `155e16c` 退役后 **`grep canonLibrary` 全库只剩一句注释** ——
         也就是说「四种叫法」这条契约**今天既没有代码守、也没有测试守**，
         而它的失败方式是"数据到了屏幕上没反应"。本文件是它唯一的合适落点。

       ⚠ 断言写成**关系式**（db 写法 === short 写法），不写字面量 cells：
         层数再改一次、格口数再变一次，这条仍然成立。 */
    var SPELLINGS = [
      { lib: "A", db: "stacker_a", name: "堆垛机库 · 货架A" },
      { lib: "B", db: "stacker_b", name: "堆垛机库 · 货架B" },
      { lib: "multi", db: "multishuttle", name: "四向车库（料箱多穿）" }
    ];
    SPELLINGS.forEach(function (sp) {
      var hit = libOf(sp.lib);
      if (!hit) { skipItem(sp.lib + " 的四种叫法", "oracle 里找不到这个库，无法比对"); return; }
      var base = null;
      try { base = AP.slotGrid(hit); } catch (e) { base = null; }
      if (!base) { skipItem(sp.lib + " 的四种叫法", "以库对象调用 slotGrid 就抛错了，见上一条"); return; }
      ["short", "db", "name"].forEach(function (how) {
        var key = how === "short" ? sp.lib : sp[how];
        var got = null, err = null;
        try { got = AP.slotGrid(key); } catch (e) { err = e && e.message; }
        ok(sp.lib + " 用 " + how + " 写法（" + key + "）→ 与库对象给出同一组格口",
          !!got && got.cells === base.cells && got.keys.length === base.keys.length,
          err ? ("抛错：" + String(err).slice(0, 100))
              : ("cells " + (got && got.cells) + " vs " + base.cells));
      });
      /* 反证：拼错一个字母必须**抛错**，不许静默返回空网格 ——
         "没这个库"和"库名写错了"在屏幕上长得一样（都是空图），必须由抛错分开。 */
      var bad = null;
      try { AP.slotGrid(sp.db + "_x"); } catch (e) { bad = e && e.message; }
      ok(sp.lib + " 的 db 写法拼错（" + sp.db + "_x）→ 抛错而不是返回空网格",
        !!bad, "没有抛错 —— 调用方会拿到一张空图，还以为是数据问题");
    });

    GRIDS.forEach(function (g) {
      var hit = libOf(g.library);
      if (!hit) return;
      var sg = null, err = null;
      try { sg = AP.slotGrid(hit); } catch (e) { err = e.message; }
      ok(g.library + " 的 slotGrid 调用不抛异常", !err, String(err));
      if (!sg) { ok(g.library + " 的 slotGrid 返回了对象", false, "返回 " + String(sg)); return; }

      eq(g.library + "：rows/depths/cols/levels 与 oracle 一致",
        [sg.rows, sg.depths, sg.cols, sg.levels], [g.rows, g.depths, g.cols, g.levels]);
      eq(g.library + "：cells = rows×depths×levels×cols = gridSize(oracle)",
        sg.cells, S.gridSize(g));
      eq(g.library + "：perColLevel = rows×depths", sg.perColLevel, g.rows * g.depths);
      /* rowPitch 用 d/rows（不是 d/(rows×depths)）—— A 库 9.6/4 = 2.4m = 双深 2×1.2m，可自检 */
      var expectPitch = Math.round(hit.d / hit.rows * 1e6) / 1e6;
      ok(g.library + "：rowPitch = 库深/排数（" + expectPitch.toFixed(3) + "m）",
        Math.abs(sg.rowPitch - expectPitch) < 1e-6,
        String(sg.rowPitch) + " vs " + expectPitch);
      /* 单格尺寸 —— 这两个数决定我 9px 门槛里的"格口世界尺寸"，不许和几何漂 */
      ok(g.library + "：cellW = 库长/列数", Math.abs(sg.cellW - hit.w / hit.cols) < 1e-9, String(sg.cellW));
      ok(g.library + "：cellH = 库高/层数（A 库 21.7/17 = 1.2765m）",
        Math.abs(sg.cellH - hit.h / hit.levels) < 1e-9, String(sg.cellH));
      /* 标称 vs 几何：**两个数都在**。界面口径见下（R16/R17：标称报设备清单、
         26,952 只在带限定词时报、差额必须拆成 56 + 68）。 */
      eq(g.library + "：nominal 原样带出（= lib.slots）", sg.nominal, hit.slots);
      eq(g.library + "：delta = nominal - cells", sg.delta, sg.nominal - sg.cells);

      /* keys 内容**全量比对**，不是只比长度。
         只比长度会漏掉最坏的一种错：长度对得上、顺序换了 —— 于是"第 100 个格口"
         被画到另一个物理位置上，而两边的自检都不会响。 */
      if (!Array.isArray(sg.keys)) {
        ok(g.library + "：keys 已交付（数组）", false, "实际 " + typeof sg.keys);
      } else {
        eq(g.library + "：keys 数量 = rows×depths×levels×cols", sg.keys.length, S.gridSize(g));
        var mismatch = null;
        for (var ki = 0; ki < sg.keys.length && !mismatch; ki++) {
          var parts = sg.keys[ki].split(".");
          var want = S.indexToSlot(ki, g);
          if (+parts[0] !== want.row || +parts[1] !== want.depth ||
            +parts[2] !== want.layer || +parts[3] !== want.col) {
            mismatch = { i: ki, key: sg.keys[ki], want: want };
          }
        }
        ok(g.library + "：keys[" + sg.keys.length + "] 与 indexToSlot 逐项相等（全量，非抽样）",
          mismatch === null, JSON.stringify(mismatch));
      }
    });

    /* ---- 原来这里有一组「四套数」：标称 27,076 / 几何派生 27,020 / 规则网格 26,952 /
       半列 68 / 差额 124 = 56 + 68。**这 7 条已全部删除**，理由如下，请连同出处一起读。
       --------------------------------------------------------------------------
       ⚠ 删除不是"跑不过就删"，是**它断言的那个口径已经被项目裁决作废了**，两处证据：
         1) `b7d5ca7` 把层数按行业实际改成 5/5/12 之后，26,952 这个"规则网格合计"
            **不再描述任何东西**（当前几何合计是 7,368）。它不是"算错了"，是"那个库没有了"。
         2) `404203a`（team-lead 裁决）把三座库的标称货位数**清成 null**：
            「真正有据的旧数（A 1892 / B 704、1408 / 四向 24480）全是旧层数时代的口径，
             层数改成 5/5/12 后一并作废。今天没有任何可信标称数，正确值是 null。」
            也就是说 **27,076 / 124 / 56 / 68 这一整条故事线今天没有真值可断言** ——
            A 库现在的 `nominal` 是 520（= 几何的副本），差额恒为 0。
       ⚠ 为什么不能"改成新数继续断"：
         · 断 `sumNominal === 7368` 是同义反复（nominal 就是 cells 的副本，`404203a` 正在纠这件事）；
         · 断 `delta === 124` 会红，但红的原因是"世界变了"不是"东西坏了" ——
           判据：**答"会变"的数不许当断言的字面量**，而 124 已经变成 0；
         · 断"差额必须拆两笔"在差额为 0 时无意义。
       ⚠ 删掉之后**少守了什么**（必须写明，否则就是无声删除）：
         「标称 ≠ 几何，且差额必须拆成可算/不可算两笔」这条业务口径，本套件不再守。
         它现在的落点是 `rack_color_invariants.test.js` ⑯ 与 `asrs_params.js` 的注释 ——
         而 ⑯ 那三条**今天也是红的**（同一批旧数字），已单独报 team-lead。
       ⚠ 保留下面这条**关系式**（不涉及任何字面量），它守的是"键集合与格口数必须自洽"：
       它是这组里唯一今天仍然为真的东西。 */
    var sumCellsRel = 0, sumProductRel = 0;
    GRIDS.forEach(function (g) {
      var hit = libOf(g.library), sg = hit && AP.slotGrid(hit);
      if (!sg) return;
      sumCellsRel += sg.cells;
      sumProductRel += g.cols * g.levels * g.rows * g.depths;
    });
    eq("三库 cells 合计 === 三库 cols×levels×rows×depths 合计（关系式，不写字面量）",
      sumCellsRel, sumProductRel);
    /* nominal 现在的状态必须**被记录**，因为它是 `404203a` 正在纠的那个问题：
       JS 层 `ASRS_LIBRARIES[].slots` 还等于几何（520/320/6528），而库里那列已清成 null。
       写进输出而不是断言 —— 断言它等于几何会把这个缺陷洗成规范。 */
    var nominalIsGeometryCopy = GRIDS.every(function (g) {
      var hit = libOf(g.library), sg = hit && AP.slotGrid(hit);
      return sg && sg.nominal === g.cols * g.levels * g.rows * g.depths;
    });
    console.log("   ℹ 三库 nominal 合计 " + sumCellsRel + "：JS 层 `slots` " +
      (nominalIsGeometryCopy ? "**仍等于几何格口数**（库里那列已按 404203a 清成 null）" :
        "与几何不等（标称口径已有人填过真值）") + "；本套件不对此下断言，见删除说明");
  }
}

/* ==========================================================================
   13b. 说明行的数字口径 —— ⚠ 只剩规则③，另外三条随数字一起作废
   --------------------------------------------------------------------------
   原来这里有 8 条断言，守的是 PM R16 裁定的四条文案规则：
     ① 26,952 不许出现在"货位数 / 货位总数"位置；
     ② 26,952 可以出现，但必须带限定词「可逐格定位」/「含里层」；
     ③ **不许**出现"本屏 N 格口"这类固定数字 —— 可展开格口数随 LOD 变，
        写死的数在某个缩放级别就是假话，而且**不会报错**；
     ④ 差额 124 必须拆成 56 + 68（56 点货口径推不出来、68 半列可算）。

   ⚠⚠ **①②④ 已删除**（连同它们的样本与负控共 6 条），两个原因叠加：
     · 被守的数字作废了：层数改 5/5/12（`b7d5ca7`）让 26,952 变成 7,368；
       标称清成 null（`404203a`）让 124 / 56 / 68 全部失去真值。**规则还在，但它守的东西没了。**
     · 规则要守的那段**文案**也已经不存在了：它住在 `ws_twin3d.js` 的模板字符串里，
       该模块 `155e16c` 退役。而且这个 lint（`noteLineProblems`）是**本文件内的局部函数**，
       生产代码里没有任何调用方（`grep 可逐格定位` 全库零命中）——
       拿它去验一段不存在的文案，等于**测试自己的测试**。
     判据：**规则作废 ≠ 规则错了。** ①②④ 的道理（可逐格定位数不是货位数、一笔差额要拆成
     两笔成因不同的数）仍然成立，但它们现在没有落点；等新内核的说明行重写时，
     按当时的**真数**重写这三条，别拿 7,368 硬套 —— 那样只是把旧故事换个数字讲。

   ✅ **③ 保留**：它不依赖任何具体数字（"随 LOD 变的数不许写死"本身就是全部内容），
      所以层数怎么改它都成立。这是这一组里唯一今天还能守的东西。
   ========================================================================== */
group("[桩测] 说明行：本屏可展开格口数不许写死（R16 规则③）");

function noteLineProblems(text) {
  var p = [];
  if (/本屏\s*[0-9,]+\s*格口?/.test(text)) {
    p.push("出现「本屏 N 格口」这类随 LOD 变的固定数（规则③）");
  }
  return p;
}

eq("[桩测] 合规样本：只描述「随缩放变」而不给数 → 过",
  noteLineProblems("可点击的格口数随缩放级别变化，当前视角下部分灰板"), []);
/* 负控用的数是 **999**，故意不用任何一个"曾经真实过"的数（442 / 130 / 7,368）：
   用一个真实过的数，下一个人会以为那就是当前值。**假数据要长得像假数据。** */
eq("[桩测] 负控：写死「本屏 999 格口」→ 必须红（这个数随缩放变，写死就是假话）",
  noteLineProblems("本屏 999 格口可点击").length >= 1, true);
eq("[桩测] 负控：写死的数带千分位也抓得住（防只写死小数目才被拦）",
  noteLineProblems("本屏 1,024 格口").length >= 1, true);


/* ==========================================================================
   14. CSS 与 JS 必须一致（两处各存一份色值是本项目已经踩过的坑）
   ==========================================================================
   `ws_slots.css` 是色值的唯一来源，JS 只按变量名读。这条检查守的是：
     · CSS 漏了一个变量 → `legendFromCSS()` 返回 null → 渲染层拒绝画
       （设计如此，但"拒绝画"和"没接上"在报告里长得一样，所以要在测试里先拦）；
     · CSS 的数和测试里的夹具**漂了** → 上面所有对比度断言都是在验一个屏幕上不存在的色。
   这是纯文本检查，不需要浏览器。
   ========================================================================== */
group("CSS 与 JS 色值一致");

var CSS_PATH = path.join(__dirname, "..", "css", "ws_slots.css");
var cssSrc = fs.readFileSync(CSS_PATH, "utf8");
var cssCode = cssSrc.replace(/\/\*[\s\S]*?\*\//g, "");

function cssBlock(head) {
  var i = cssCode.indexOf(head);
  if (i < 0) return null;
  var open = cssCode.indexOf("{", i), close = cssCode.indexOf("}", open);
  if (open < 0 || close < 0) return null;
  return cssCode.slice(open + 1, close);
}
function norm(v) { return String(v).replace(/\s+/g, "").toLowerCase(); }
function varsOf(head) {
  var body = cssBlock(head);
  if (body === null) return null;
  var out = {};
  body.split(";").forEach(function (decl) {
    var m = /^\s*(--[\w-]+)\s*:\s*(.+)$/.exec(decl);
    if (m) out[m[1]] = norm(m[2]);
  });
  return out;
}

var cssNight = varsOf("#wmsScreen");
var cssDay = varsOf("#wmsScreen.is-light");
ok("解析到夜间块", !!cssNight && Object.keys(cssNight).length > 0);
ok("解析到日间块", !!cssDay && Object.keys(cssDay).length > 0);

/* 两个块都必须定义 JS 要的全部变量 —— 少一个渲染层就整个不画 */
var wantVars = Object.keys(S.CSS_VARS).map(function (k) { return S.CSS_VARS[k]; });
[["夜间", cssNight], ["日间", cssDay]].forEach(function (t) {
  var miss = wantVars.filter(function (v) { return !t[1] || t[1][v] === undefined; });
  eq(t[0] + "块定义了 JS 要的 " + wantVars.length + " 个变量", miss, []);
});

/* ==========================================================================
   色值指纹（冻结协议的主档）—— **调唯一生成器，本文件不实现第二份**
   --------------------------------------------------------------------------
   为什么需要它：单文件 md5 对"纯注释改动"过敏 —— 一次只加注释的建议就让 CSS 的
   md5 变了，于是"已验"被无谓作废，QA 得整轮重跑。所以主档只认**色值和常量本身**：
   它没变 → 已验仍然有效；它变了 → 已验作废（不论文件 md5 变没变）。

   ⚠ 生成器只有一份：`static/js/_color_fingerprint.js`（归属：色板所有者）。
     验证方只许 `require` 调用 + 做敏感度自证，**不许自己实现第二份**。
     归属判据：**验证方持有生成器 = 让被验证物的一部分由验证方定义。**
     今晚就出过两个指纹并存（`888c49a5063b` / `58e6aec64992`）—— 两个都"从文件算的"、
     都能复算、都对，只是令牌集合不同。名字像唯一真理，实际是两套私有口径。
   ========================================================================== */
var FP = require("./_color_fingerprint.js");

var FP_TOKENS = FP.tokens();
var COLOR_FP = FP.fingerprint();

ok("色值指纹格式合法（12 位 hex）", /^[0-9a-f]{12}$/.test(COLOR_FP), COLOR_FP);
eq("指纹由 tokens() 派生（不是另算一份）：md5(tokens) 前 12 位",
  require("crypto").createHash("md5").update(FP_TOKENS).digest("hex").slice(0, 12), COLOR_FP);

/* 令牌串必须**可打印、可复算**：验证方只有拿到这一行才有东西可对，
   否则他只能"相信"一个 hash —— 而"只能相信"是今晚所有事故的共同点。 */
eq("令牌串按 TOKEN_LIST 顺序逐项出现（顺序写死，不依赖 Object.keys 的枚举序）",
  FP.TOKEN_LIST.map(function (t) { return t.key; }).join(","),
  FP_TOKENS.split("|").map(function (kv) { return kv.slice(0, kv.indexOf(":")); }).join(","));
ok("令牌串里没有 MISSING（有一个变量没读到）",
  FP_TOKENS.indexOf("MISSING:") < 0,
  (FP_TOKENS.match(/MISSING:[^|]+/g) || []).join(", "));

/* 敏感度自证：**用注入，不改文件**。
   今晚出过"replace 只换第一处、落到注释上"的事故，所以生成器必须给一个不碰文件的注入点。 */
ok("自证：注入 free-L=#123456 → 指纹必须变（否则它只是装饰）",
  FP.fingerprint({ "free-L": "#123456" }) !== COLOR_FP, FP.fingerprint({ "free-L": "#123456" }));
ok("自证：注入 SEP_MIN=1.25 → 指纹必须变（阈值也在令牌集里）",
  FP.fingerprint({ "SEP_MIN": 1.25 }) !== COLOR_FP, FP.fingerprint({ "SEP_MIN": 1.25 }));
ok("自证：注入 GRID.alpha-D=0.85 → 指纹必须变（'调 alpha 凑对比度'挡得住）",
  FP.fingerprint({ "GRID.alpha-D": 0.85 }) !== COLOR_FP, FP.fingerprint({ "GRID.alpha-D": 0.85 }));
ok("自证：注入 STATE_PRECEDENCE 换序 → 指纹必须变（一个色值都没动，画面全变）",
  FP.fingerprint({ "STATE_PRECEDENCE": '["free","busy","warn","unbuilt"]' }) !== COLOR_FP,
  FP.fingerprint({ "STATE_PRECEDENCE": '["free","busy","warn","unbuilt"]' }));
throws("自证：注入未登记的令牌 → 抛错（防'注入了却没生效'被当成'不敏感'）",
  function () { FP.fingerprint({ "no-such-token": "x" }); }, /未登记的令牌/);

/* ⚠ 边界：色值指纹**不覆盖"断言有没有变"**。
   把某条 `<` 改成 `<=`、把 ε 放宽，指纹照样不变，而"已验"必须作废。
   所以汇总行会同时打印「断言条数」—— 那是"判据有没有动"的第一道信号。 */

/* 值必须与夹具一致：CSS 改了而测试没改，等于在验一个屏幕上不存在的色 */
eq("夜间 free 与 CSS 一致", cssNight["--w-slot-free"], norm(LEGEND_NIGHT.free));
eq("夜间 busy 与 CSS 一致", cssNight["--w-slot-busy"], norm(LEGEND_NIGHT.busy));
eq("夜间 warn 与 CSS 一致", cssNight["--w-slot-warn"], norm(LEGEND_NIGHT.warn));
eq("夜间 grid 与 CSS 一致（alpha 也是契约的一部分）", cssNight["--w-slot-grid"], norm(NIGHT_GRID));
eq("日间 free 与 CSS 一致", cssDay["--w-slot-free"], norm(LEGEND_DAY.free));
eq("日间 busy 与 CSS 一致", cssDay["--w-slot-busy"], norm(LEGEND_DAY.busy));
eq("日间 warn 与 CSS 一致", cssDay["--w-slot-warn"], norm(LEGEND_DAY.warn));
eq("日间 grid 与 CSS 一致", cssDay["--w-slot-grid"], norm(DAY_GRID));
eq("夜间 hatch 与 JS 常量一致", cssNight["--w-slot-hatch"], norm(S.HATCH.night));
eq("日间 hatch 与 JS 常量一致", cssDay["--w-slot-hatch"], norm(S.HATCH.day));

/* 锁定不许再有自己的填充变量（第 3 轮就取消了，怕它被"顺手加回来"） */
ok("CSS 里没有 --w-slot-locked", cssCode.indexOf("--w-slot-locked") < 0);

/* **双向**：不只查"CSS 少了"，还要查"CSS 多了"。
   为什么"多了"也是错：旧档位的变量会静静地留在 CSS 里，将来有人 grep 到它，
   就会以为"这一档还在"。变量名就是文档 —— 文件里有的名字，读者会当成现状。
   `--w-slot-locked` 是这个方向的第一例，这里把结构做全。 */
var cssSlotVars = (cssCode.match(/--w-slot-[a-z-]+/g) || [])
  .filter(function (v, i, a) { return a.indexOf(v) === i; }).sort();
eq("CSS 的 --w-slot-* 变量名集合 == JS 要的 " + wantVars.length + " 个（多一个也红）",
  cssSlotVars, wantVars.slice().sort());
/* 自证：多塞一个旧档位变量，上面那条必须红 —— 否则"集合比对"只是装饰 */
ok("自证：CSS 里多出 --w-slot-locked 会让上面的集合比对红",
  JSON.stringify(cssSlotVars.concat("--w-slot-locked").sort()) !== JSON.stringify(wantVars.slice().sort()),
  "这条要是绿了，说明集合比对根本没比对");

/* 自证：缺失检测逻辑本身有效 —— 否则"没缺"和"检测写错了"在报告里长得一样 */
var fakeVars = { "--w-slot-free": "#000000" };
eq("自证：少 5 个变量的块会被逐条列出",
  wantVars.filter(function (v) { return fakeVars[v] === undefined; }).length, wantVars.length - 1);

/* ==========================================================================
   15. 底色参照 —— 网格线的对比度算在**哪个底**上
   ==========================================================================
   格口画在 WebGL 画布上，背后是 `scene.background`（`ws_twin3d.js` 的 PALETTE），
   **不是** CSS 的 `--w-stage` / `--w-bg`。这两组值故意不同：
     夜 3D #0b1220  vs  --w-stage #0a1526
     日 3D #f3f6fb  vs  --w-bg   #eef2f8
   如果没人记下这个差，将来"统一配色"的人会把它们对齐 —— 然后所有对比度
   都要重算，而且没人知道为什么要重算。所以这里断"它们**不同**"。
   ========================================================================== */
group("底色参照（3D 场景底 ≠ CSS 舞台底）");

eq("夜间参照底色 = 3D 场景底 #0b1220（不是 --w-stage）", NIGHT_BG, "#0b1220");
eq("日间参照底色 = 3D 场景底 #f3f6fb（不是 --w-bg）", DAY_BG, "#f3f6fb");

var wmsCss = fs.readFileSync(path.join(__dirname, "..", "css", "wms_screen.css"), "utf8")
  .replace(/\/\*[\s\S]*?\*\//g, "");
function allVars(text, name) {
  var re = new RegExp(name + "\\s*:\\s*([^;]+)", "g"), out = [], m;
  while ((m = re.exec(text))) out.push(m[1].trim());
  return out;
}
var stageVals = allVars(wmsCss, "--w-stage");
var bgVals = allVars(wmsCss, "--w-bg");
ok("读到 wms_screen.css 的两组底色（否则这条检查是空跑）",
  stageVals.length >= 2 && bgVals.length >= 2, stageVals.join(",") + " | " + bgVals.join(","));
ok("夜间：3D 场景底 #0b1220 ≠ --w-stage " + stageVals[0] + "（故意不同，别统一）",
  stageVals[0] !== "#0b1220", "两者相同了 —— 有人把它们对齐了，请先看这条注释");
ok("日间：3D 场景底 #f3f6fb ≠ --w-bg " + bgVals[1] + "（故意不同，别统一）",
  bgVals[1] !== "#f3f6fb", "两者相同了 —— 有人把它们对齐了，请先看这条注释");
console.log("   夜：3D " + NIGHT_BG + " vs --w-stage " + stageVals[0] + "（差 1 档）");
console.log("   日：3D " + DAY_BG + " vs --w-bg " + bgVals[1] + "（差 1 档）");

/* ⚠ 这两个值现在是**手抄常量**，不是从渲染器读出来的。
   出处：`ws_twin3d.js` 的 `PALETTE.dark.bg / PALETTE.light.bg`（源码字面量）+ CSS 文件头。
   为什么必须登记成未取证：判据算对比度要"格口背后那个颜色"，而它属于**渲染器状态**。
   按定义（"计划里有、这次没拿到"）它就是未取证 —— 不能因为"我们抄得对"就免登记。
   反例很具体：抄错一个字符，**所有对比度都会稳定地算错，而且每条断言都自洽**。
   等 `window.RackView.debug()`（或 `WsTwin3D.frameStats()`）能带出 `scene.background`，
   改成从探针读，这一条自动清零。 */
pendingItem("`scene.background` 夜 " + NIGHT_BG + " / 日 " + DAY_BG + " 在本套件里是**手抄常量** —— " +
  "本套件纯函数 + Node、无浏览器，取不到运行时真值。" +
  "⚠ 原文写的通道「探针已交付，`ws_twin3d.js` 的 `debug()` 会给 `bg`」**已作废**（模块 155e16c 退役）；" +
  "新内核 `ws_asrs_scene.js::WsAsrsScene.debug()` 返回 lib/name/cells/left/why/drawCalls/" +
  "camera/modelBox/wholeUnreg/tokens/instances/insets —— **没有 bg**。所以这条今天的状态是" +
  "「通道不存在」，不是「通道在、我还没读」；要清零得先给新 `debug()` 加 `bg` 字段（实现方任务）。" +
  "⚠ 危险在于：抄错一个字符会让所有对比度稳定算错，且每条断言自洽");

/* ==========================================================================
   16. gridSource 来源声明（`null` 三义的落地）
   ==========================================================================
   `gridContrast` 是裸标量，判据分不出"像素实测"还是"某人推的"。所以来源必须由
   调用方声明。合法值只有三个词：`pixels` / `derived` / 缺省（= 来源不明）。
   后两者都进「未取证」，**不计入通过**。
   ========================================================================== */
group("gridSource 来源声明");

function gridCheck(src) {
  var r = S.seqInvariantColors(LEGEND_NIGHT,
    { bg: NIGHT_BG, gridContrast: CR_NIGHT_GRID, gridSource: src });
  var c = r.checks.filter(function (x) { return x.name === "网格线像素实测"; })[0];
  return { ok: r.ok, pending: r.pending.indexOf("网格线像素实测") >= 0, detail: c ? c.detail : "" };
}
var gPixels = gridCheck("pixels");
ok("gridSource='pixels' → 不是未取证项", gPixels.ok && gPixels.pending === false, JSON.stringify(gPixels));
ok("gridSource='pixels' 的 detail 写明是 readPixels", /readPixels/.test(gPixels.detail), gPixels.detail);

var gDerived = gridCheck("derived");
ok("gridSource='derived' → 合法但不计入通过（进未取证）",
  gDerived.ok && gDerived.pending === true, JSON.stringify(gDerived));
ok("derived 的 detail 里带原样来源名", /derived/.test(gDerived.detail), gDerived.detail);

var gMissing = gridCheck(undefined);
ok("不声明 gridSource → 进未取证，且 detail 写明「未声明」",
  gMissing.pending === true && /未声明/.test(gMissing.detail), gMissing.detail);

var gFormula = gridCheck("formula");   // 将来可能的别名，未登记
ok("未登记的来源名（如 'formula'）→ 当未取证处理，并原样回显",
  gFormula.pending === true && /formula/.test(gFormula.detail), gFormula.detail);

/* 但"完全没给值"是另一回事：那是缺陷，必须 FAIL，不许借来源声明混过去 */
var noValue = S.seqInvariantColors(LEGEND_NIGHT,
  { bg: NIGHT_BG, gridContrast: null, gridSource: "derived" });
ok("自证：gridContrast=null（压根没测）→ 必须 FAIL，不许用 gridSource 洗成未取证",
  !noValue.ok && noValue.failed.indexOf("未建可见性") >= 0, JSON.stringify(noValue.failed));

/* ==========================================================================
   汇总
   ========================================================================== */
console.log("\n" + "=".repeat(64));
/* 三行必须一起看（team-lead 的三层判据）：
     令牌/指纹变              → 重验
     断言条数变 / 判据变       → 重验（机检不了就人看 diff，但必须看一眼）
     只有注释/说明文字变       → 重新记录即可 */
console.log("[色值令牌] " + FP_TOKENS);
console.log("[色值指纹] " + COLOR_FP + "（12 位 md5(tokens) 前缀；只有它变才作废「已验」）");
console.log("[断言条数] " + (pass + fail) + "（判据有没有动的第一道信号 —— 色值指纹不覆盖它）");
console.log("通过 " + pass + " 项，失败 " + fail + " 项，未取证 " + pendings.length +
  " 项，跳过 " + skips.length + " 项（计数由明细派生）");
if (skips.length) {
  console.log("\n跳过（被测对象已退役 —— **不算通过**，也**不算失败**；接手方见每项说明）：");
  skips.forEach(function (s, i) { console.log("  " + (i + 1) + ") " + s); });
}
if (pendings.length) {
  console.log("\n未取证（计划里有、这次没拿到；不计入通过，交付前必须清零）：");
  pendings.forEach(function (p, i) { console.log("  " + (i + 1) + ") " + p); });
}
if (fail) {
  console.log("\n失败清单：");
  failures.forEach(function (f, i) { console.log("  " + (i + 1) + ") " + f); });
  process.exit(1);
}
/* **不许在还有未取证项时印"全部通过"** —— 那和"Skip 长得像 PASS"是同一个病。
   跳过项同理：它不进通过数，所以也不能被一句"全部通过"盖过去。 */
if (pendings.length || skips.length) {
  console.log("没有失败项，但仍有 " + pendings.length + " 项未取证、 " + skips.length +
    " 项因被测对象退役跳过（见上，均不计入通过）");
  process.exit(0);
}
console.log("全部通过");
process.exit(0);
