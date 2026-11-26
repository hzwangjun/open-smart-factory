/* 立库几何参数 —— **唯一来源**（2026-10-21）
   ==========================================================================
   ## 为什么单独一个文件

   同一批"巷道 / 列 / 层 / 库房长宽高"要用在**两处**：
     · 仓库大屏中间的 2.5D 模型（asrs_model.js，等轴测投影）
     · 数字孪生第三级的 2D 俯视平面（twin_zone.js，正交俯视）
   两处各自写一份，迟早会出现"大屏说 2 巷道、孪生说 3 巷道"——
   而且**都不会报错**，只会在评审会上被人发现。所以抽到这里，只此一份。

   ## ⚠ 两个"货位数"不是一回事（2026-10-22 澄清；2026-11-01 按新层数重写）

   · `slots` = **标称货位数**：设备清单/图纸上写的那个数，对外口径
     （报表、验收、合同附件）都用它。
   · `slotGrid()` 出的 `cells` = **几何格口数** = cols × levels × rows × depths，
     是"按格口排布能画出多少个格子"。要逐格画/逐格上色就用它。

   **两者天然可以不相等，而且不许为了"对上"去改 `slots`。**
   差出来的那些格子不是错误，是"确实算货位、但在规则网格里没有位置"的位置：
   端头位、拣选位、异常位，以及清单里那种"13.5 列"的半列。

   ## 当前三座库的标称值：**未知**（不是"等于几何"）

   这段沿革写下来，是因为它已经被问过两次：
     · 早期按清单写 A 库"13.5 列 × 17 层，4 排双深，1892 货位"，
       几何 1768，差 124（半列 68 + 非标 56）；
     · 后来按"成品袋属轻泡货、堆垛机库常见 3–5 层、库高 21~22m"把层数
       改成 5（四向库改 12）——**旧的 1892 / 24480 随旧层数一起作废**；
     · 现在三座库的 `slots` 恰好等于几何格口（520 / 320 / 6528），
       这是"暂时没有可靠的清单数字"的结果，**不是"标称与几何本来就相等"**。

   ⇒ 数据库 `wms.AsrsRackConfig.slots_nameplate` 三座库现在都是 null
     （= 清单口径未知）。拿到设备清单后填那一列，**不要动几何**。
   ⇒ 本文件里 `slots` 与几何相等只是当前巧合。要判断"有没有差异"读
     `slotGrid().delta`（= nominal − cells），不要假设它恒为 0。

   ## 每块参数的来源（客户一定会问"这个尺寸哪来的"）

   CAD 实测（2 项）：
     · 列距 0.78m —— CAD 图上货架单元标注「L780×W500 含箱」
       （清单里猜的是 0.7m，CAD 更准；四向车 68 列 = 53.0m 由此而来）
     · 布局 —— 用户按 1F 平面图确认：左生产 · 中立库 · 右组装 · 共 3 层

   结构参数（列 / 排 / 深）与库高：
     · 堆垛机库货架A：13 列，4 排双深，库高 21.7m
     · 堆垛机库货架B：16 列，2 排双深，库高 21.95m
     · 四向车库：68 列，4 排 × 2 深，库高 21m
       ⚠ 列数/排数/深数来自清单与 CAD；**层数 5 / 5 / 12 是行业取值**，
         清单原写的 17 / 22 / 45 层是早期估算（那时按"每层不到 1m"的
         极端密集库算），与 21~22m 的库高不自洽，已废。

   行业假设（4 项，图上角标会写出来）：
     车间宽度 / 车间进深 / 层高 7m / 库房间距 / 巷道净宽 1.5m
   ========================================================================= */
/* 车间层高与层数：这批几何的定义前提，跟着数组一起放在本文件。
   层高 7m 是行业假设（工业厂房常见 6~8m，取 7 使 3 层 ≈ 21m，
   与两个立库的实测库高 21~22m 吻合）；层数 3 是用户按 1F 平面确认的。 */
var FLOOR_H = 7;
var FLOORS = 3;

var ASRS_LIBRARIES = [
  /* ---- 左：生产车间（线框示意，不填实，避免挡住立库）---- */
  {
    name: "生产车间", short: "生产",
    /* 车间只画**窄条示意**（宽 12m）：真实车间宽度未知且远大于库房，
       按真实宽度画会把整排压成一条细线，反而看不出"中间是两个高库"。 */
    w: 12, d: 10, h: FLOOR_H * FLOORS,
    x: -14, y: -3,
    kind: "workshop", levels: FLOORS, slots: 0, aisles: 0,
  },

  /* ---- 中左：堆垛机立库（货架 A 与 B 都是 4 排 / 2 排双深、各 5 层）---- */
  {
    name: "堆垛机库 · 货架A", short: "A",
    /* `db` = **数据库里的库身份 token**（`wms.Location.library` 的 choices）。
       两套写法必须靠这一张表对上，**不许第三套**（2026-10-22，与
       `integration-architect-2` 的 `report/twin_asset_contract.md` §6.5 对齐）：
         交换格式（跨进程，records / grids 用）：`stacker_a` / `stacker_b` / `multishuttle`
         内部键（进程内，实例键与 slotStates 用）：`short` —— `A` / `B` / `四向`
       归一只发生在两处：`asrsLib()` 查表 与 `ws_twin3d.js::canonLibrary()` 解析。
       不归一的后果是**静默的**：`stacker_a|1,1,12,7` 与 `A|1,1,12,7` 会拼成两个键，
       数据来了但一格都不亮、也不报错 —— 与 10-22 修的 `r,c,l,d` 键顺序同一个缺陷。 */
    db: "stacker_a",
    /* 尺寸来源：13 列 × 1.3m / 4 排 × 2 深 × 1.2m / 库高 21.7m。
       ⚠ 清单原写"13.5 列"，几何格口只认整数 → 按 13 列画；那半个列在网格上
         没有位置，画不出来，只能留在**标称**口径里（当前标称未知，见文件头）。 */
    w: 17.6, d: 9.6, h: 21.7,          // 13列×1.3m / 4排×2深×1.2m / 库高
    x: 0, y: 0, cols: 13,
    /* 排 × 深：双深 4 排 = 每层每列 8 个货位（4 排，每排前后各一） */
    rows: 4, depths: 2,
    aisles: 2, levels: 5, slots: 520,
    kind: "stacker",
  },
  {
    name: "堆垛机库 · 货架B", short: "B", db: "stacker_b",
    w: 20.8, d: 4.0, h: 21.95,         // 16列×1.3m / 2排双深
    x: 19.5, y: 0, cols: 16,
    /* 2026-10-31：按用户口述改为**双深**（原单深）。
       ⚠ 那时同步把标称从 704 改成 1408（= 双深几何）；2026-11-01 复核时发现
         1408/704 都是**旧层数（22 层）时代**的数，层数改 5 后一并作废，
         标称已清成 null（见文件头）。⇒ 这张表的 `slots` 现在只用于展示，
         判断"有没有差异"要读 `slotGrid().delta`，不能假设它恒为 0。 */
    rows: 2, depths: 2,
    /* 特写区里 A/B 挨着画，两个标签会叠在一起 —— 只让 A 出标签，
       B 用 noLabel 跳过（俯视带仍按 name 显示，不受影响）。 */
    noLabel: true,
    aisles: 1, levels: 5, slots: 320,
    kind: "stacker",
  },

  /* ---- 中右：四向车立库（料箱多穿库）---- */
  {
    name: "四向车库（料箱多穿）", short: "四向", db: "multishuttle",
    /* 53.0m = 68 列 × 0.78m。
       ⚠ 0.78 来自 CAD 图上的货架单元标注「L780×W500 含箱」——
       原来按清单猜的是 0.7m（47.6m 库长），CAD 图更准。
       68 列 × 4 排 × 2 深 = 544 个/层；× 12 层 = 6528 个几何格口。 */
    w: 53.0, d: 3.84, h: 21,
    /* x = 40.6 = 堆垛机库末端 40.3 + **0.3m**。
       2026-10-22 用户校正：「两个立库是并排的，堆垛机库在左，四向车立库在右，
       两库中间几乎没距离，就是货架挨着货架了」——原来这里留了 3.7m，错了。
       ⚠ 0.3m 是**视觉可分辨缝，不是建筑间距**：真实是贴建（间距 0），
         但严格 0 会让两个体块的明暗面在等轴测图上糊成一片、看不出是两个库房。
         0.2~0.5 之间取值都行，取 0.3 是因为在 1600px 宽的画面里它已经能拉出
         一条看得见的分界，再宽就又像"两栋楼"了。 */
    x: 40.6, y: 0, cols: 68,
    /* 双深 4 排 = 每层每列 8 个货位（68 × 4 排 × 2 深 × 12 层 = 6528 格） */
    rows: 4, depths: 2,
    aisles: 2, levels: 12, slots: 6528,
    kind: "multi",
  },

  /* ---- 右：组装车间（线框示意）---- */
  {
    name: "组装车间", short: "组装",
    w: 12, d: 10, h: FLOOR_H * FLOORS,
    /* x = 95.6 = 四向库末端 93.6 + 2.0m —— 保持全场"车间↔库房 2.0m"的既有约定。
       为什么要跟着挪：只改四向库的话，我从左边省下的 3.4m 会原封不动地
       跑到右边、变成四向库与组装车间之间 5.4m 的空档 —— 那跟用户刚报的
       "两库离太远"是同一类问题，只是换了个位置。 */
    x: 95.6, y: -3,
    kind: "workshop", levels: FLOORS, slots: 0, aisles: 0,
  },
];;

/* ============================================================================
   slotGrid(lib) —— **几何格口**（纯函数，无副作用，除入参解析外不读全局）
   ----------------------------------------------------------------------------
   用途：凡是"要逐格画/逐格上色/按格口统计"的地方都用它；
         凡是"对外报货位数"的地方都用 lib.slots（标称值）。

   ## 入参
     库对象（ASRS_LIBRARIES 的元素），**或**库标识字符串。
     字符串按 short / name / kind / **db（数据库 token）** 四种写法查，例如
     "A" / "堆垛机库 · 货架A" / "multi" / "stacker_a"。
     ⚠ 四种写法是**同一个库的四种叫法**，不是四套词表：它们都落回同一个对象。
       之所以收 db：后端下发的 `records[].library` 就是 `stacker_a` 这一套，
       如果这里不认，调用方就得在中间写一个翻译函数 —— 那就真出现两套词表了。
     查不到、或一个标识命中多个库（如 "workshop"/"stacker"）→ **throw**，不返回 null。

   ## 为什么是 throw 而不是返回 null（2026-10-22 改）
     `null` 在这个项目里已经有三义（没数据 / 没权限 / 参数错），调用方拿到 null
     之后要么崩在 `null.rows`，要么把 `undefined` 当"没数据"继续画 —— 静默错。
     所以：**参数错就大声报错**，返回 null 这条路直接堵死。

   ## 出参
     cols      列数（整数，已四舍五入）—— 沿库长方向（w）
     levels    层数（整数）           —— 沿高度（h）
     rows      排数（整数）           —— 沿库深方向（d）
     depths    每排的深数（双深=2、单深=1）
     cellW     单格宽度（米）= w / cols
     cellH     单格高度（米）= h / levels
     rowPitch  排间距（米，排中心到排中心）= d / rows
     depthPitch 同一排里前后两格的间距（米）= rowPitch / depths（A 库 = 1.2m，与双深 1.2m 吻合）
     perColLevel 每层每列货位数 = rows × depths
     cells     几何格口总数 = cols × levels × rows × depths（**不等于** lib.slots，见文件头）
     nominal   标称货位数（= lib.slots，原样带出，方便并排比较）
     delta     nominal - cells（A 库为 124，B/四向为 0）
     keys      **几何全集的格口键数组**，长度恒等于 rows×depths×levels×cols。
               生成顺序固定 row → depth → layer → col（各自升序，均 1 起），
               格式 `${row}.${depth}.${layer}.${col}`，例如 "2.1.12.7"。
               函数内部会校验"长度对"和"四元组唯一"，不符直接 throw。

   ## keys 里为什么没有"库"这一维（重要）
     键是**单库内**的坐标，库身份由"你调的是哪个 lib"承担。
     调用方拼全局键时必须带上库身份（`A|2.1.12.7`），否则补货架B 数据那天，
     货架A 与货架B 的 (1,1,1,1) 会撞成同一条 —— 那天两条都是 free 看不出来，
     哪天一个锁一个不锁就是"永远只显示一个、且不报错"。
     库身份**只能来自几何（本数组）**，不许从 Location.zone（那是巷道字母）
     或编码前缀反推。

   ## 为什么 rowPitch 用 d / rows 而不是 d / (rows×depths)
     `d` 是**整个库房进深**（含排与排之间的净空），不是"8 个托盘位的净宽度"。
     按 rows 等分才能让 4 排各自落在库深里；深数 depths 只影响"每排有几格"，
     不影响排的位置。（A 库 9.6 / 4 = 2.4m，正好等于双深 2×1.2m，可自检。）
   ========================================================================= */

/* 从"库对象 / 库标识字符串"解析出库定义。解析失败一律 throw（见上）。 */
function asrsLib(ref) {
  if (ref && typeof ref === "object") return ref;
  var shown = (ref === null) ? "null" : (typeof ref === "string" ? JSON.stringify(ref) : typeof ref);
  if (typeof ref !== "string") {
    throw new TypeError("slotGrid(lib)：需要库对象（ASRS_LIBRARIES 的元素）或库标识字符串" +
      "（如 'A' / 'B' / 'multi'），收到 " + shown);
  }
  var hits = ASRS_LIBRARIES.filter(function (L) {
    return L.short === ref || L.name === ref || L.kind === ref || L.db === ref;
  });
  if (hits.length === 1) return hits[0];
  var all = ASRS_LIBRARIES.map(function (L) { return L.short + "(" + L.name + ")"; }).join(" / ");
  if (!hits.length) {
    throw new Error("slotGrid(lib)：找不到库 " + shown + "；可用的库标识：" + all);
  }
  throw new Error("slotGrid(lib)：标识 " + shown + " 同时命中 " + hits.length + " 个库（" +
    hits.map(function (L) { return L.name; }).join("、") + "），请用 short 或 name 精确指定");
}

function slotGrid(lib) {
  var L = asrsLib(lib);
  var cols = Math.max(Math.round(L.cols || 0), 0);
  var levels = Math.max(Math.round(L.levels || 0), 0);
  var rows = Math.max(Math.round(L.rows || 0), 0);
  var depths = Math.max(Math.round(L.depths || 0), 0);
  /* ⚠ 四个维度任一是 0 → **抛错**，不再返回一个"看起来合法"的空网格。
     2026-10-22 修（`frontend-visualizer-rack` 钉住的已知缺陷）：
       `slotGrid({name:"堆垛机库 · 货架A"})` 原来返回 `{cells:0, keys:[], nominal:0}`，不报错。
     为什么这比"返回空"更糟：空图最像"数据问题"，排查方向直接跑偏；
     而 `cells:0` 会被下游读成"这个库没有格口"，而不是"你传错了字段"。
     判据同 `setSlotStates`：**输入不完整必须报错，不许返回看起来合法的空值。** */
  if (!cols || !levels || !rows || !depths) {
    var miss = [];
    if (!cols) miss.push("cols");
    if (!levels) miss.push("levels");
    if (!rows) miss.push("rows");
    if (!depths) miss.push("depths");
    throw new Error("slotGrid(" + (L.short || L.name || "?") + ")：缺 " + miss.join(" / ")
      + "（或为 0）。入参给的是 " + (typeof lib === "string" ? JSON.stringify(lib) : "一个对象")
      + " —— 传对象时必须带上 cols/levels/rows/depths（或直接传库的 short/name，"
      + "由 asrsLib 去 ASRS_LIBRARIES 里查）。**不返回空网格**：空图最像数据问题。");
  }
  var w = +L.w || 0, d = +L.d || 0, h = +L.h || 0;
  var perColLevel = rows * depths;
  var cells = cols * levels * perColLevel;
  var nominal = +L.slots || 0;
  var rowPitch = rows ? d / rows : 0;

  /* 几何全集的键表。顺序固定 row → depth → layer → col，谁要按这个顺序画/传，
     不用再猜。（顺序本身是契约的一部分：改了顺序等于改了调用方的索引约定。） */
  var keys = [];
  var seen = {};
  for (var r = 1; r <= rows; r++) {
    for (var dp = 1; dp <= depths; dp++) {
      for (var l = 1; l <= levels; l++) {
        for (var c = 1; c <= cols; c++) {
          var k = r + "." + dp + "." + l + "." + c;
          if (seen[k]) {
            throw new Error("slotGrid(" + (L.short || L.name) + ") 键冲突：" + k +
              " 出现两次 —— rows/depths 的取值让两个格口叠到同一坐标了");
          }
          seen[k] = 1;
          keys.push(k);
        }
      }
    }
  }
  if (keys.length !== cells) {
    throw new Error("slotGrid(" + (L.short || L.name) + ") 键数与几何格口数不符：" +
      keys.length + " ≠ " + cells + "（rows×depths×levels×cols）");
  }

  return {
    cols: cols, levels: levels, rows: rows, depths: depths,
    cellW: cols ? w / cols : 0,
    cellH: levels ? h / levels : 0,
    rowPitch: rowPitch,
    depthPitch: depths ? rowPitch / depths : 0,
    perColLevel: perColLevel,
    cells: cells,
    nominal: nominal,
    delta: nominal - cells,
    keys: keys
  };
}

/* `splitRecords(records, grids)` 要的 `grids` —— **唯一构造入口**（2026-10-22）。
   ------------------------------------------------------------------------
   为什么需要这个函数、而不是"给 slotGrid 的返回加一个 library 键"：
     `slotGrid()` 的出参形状是**被冻结断言的**（rack 的 oracle 逐项比对三库字段 +
     `keys[]` 26,952 条逐项相等）。往那个对象里加键，会让他那套红，而红的原因
     跟被测行为无关 —— 这类"红得没意义"正是今晚一直在躲的东西。
     所以做成**纯增量**：`slotGrid()` 保持纯几何，库身份由这里补，
     每个调用点不用各自记得包一层（"每个调用点都要记得"在这个项目里已经出过很多次事）。

   出参：每个非车间库一条，`library` 用**数据库 token**（跨进程交换格式）：
     { library, short, name, kind, rows, cols, levels, depths, cells, nominal }
   ⚠ 不含 `keys[]`：那是 26,952 条字符串，给每条 grid 都拷一份纯属浪费；
     要 key 表就 `slotGrid(lib).keys` 单独取。
   ⚠ 缺 `db` 的库直接 throw —— 三库之外若再加一座库却没定 token，
     它会在 `splitRecords` 里变成"库不存在"，把数据全判成非法。 */
function asrsGrids() {
  var out = [];
  for (var i = 0; i < ASRS_LIBRARIES.length; i++) {
    var L = ASRS_LIBRARIES[i];
    if (L.kind === "workshop") continue;
    if (!L.db) {
      throw new Error("asrsGrids()：库 " + (L.short || L.name) + " 没有 db（数据库 token）——" +
        " 新增库必须同时定 token（stacker_a / stacker_b / multishuttle 这套），" +
        "否则它的库位记录会在 splitRecords 里被判成『库不存在』（非法，要人修数据）");
    }
    var g = slotGrid(L);                       /* 几何从 slotGrid 派生，不另存一份数 */
    out.push({
      library: L.db, short: L.short, name: L.name, kind: L.kind,
      rows: g.rows, cols: g.cols, levels: g.levels, depths: g.depths,
      cells: g.cells, nominal: g.nominal
    });
  }
  return out;
}

/* 给「数字孪生第三级（区域平面）」用的默认参数。
   **从上面的库定义派生**，不另写一套数 —— 改库定义这里自动跟着变。
   取"堆垛机库·货架A"作为默认展示单元（它是最典型的双深库：4 排 × 2 深 / 5 层）。
   巷道的**净宽**在清单里没有，属行业假设（堆垛机行走 + 检修 1.5m）。 */
var ASRS_ZONE_PARAMS = (function () {
  var A = null;
  for (var i = 0; i < ASRS_LIBRARIES.length; i++) {
    var it = ASRS_LIBRARIES[i];
    if (it.kind === "stacker" && !it.noLabel) { A = it; break; }
  }
  /* 兜底值取 A 库的当前实际（13 列 / 2 巷道 / 5 层）。
     ⚠ 原来这里是 17 层 —— 那是旧层数，改层数时漏了这处兜底。
       它不会报错（A 库存在，兜底分支永不执行），但会误导下一个读代码的人。 */
  if (!A) A = { cols: 13, aisles: 2, levels: 5 };
  return {
    aisles: A.aisles || 2,
    cols: Math.round(A.cols || 13),
    levels: A.levels || 5,
    /* 单排进深：货架A 库深 9.6m ÷ 4 排 ≈ 2400mm，与"双深 2×1200mm"一致 */
    rackDepth: 2400,
    aisleWidth: 1500
  };
})();

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    ASRS_LIBRARIES: ASRS_LIBRARIES,
    ASRS_ZONE_PARAMS: ASRS_ZONE_PARAMS,
    slotGrid: slotGrid,
    asrsLib: asrsLib,
    asrsGrids: asrsGrids
  };
}
