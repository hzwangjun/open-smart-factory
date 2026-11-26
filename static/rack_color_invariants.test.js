/* ============================================================================
   库位三维视图（#62）· 色板判据的「精度 / 边界 / 来源」测试（纯 node，无浏览器）
   ----------------------------------------------------------------------------
   跑法：node static/rack_color_invariants.test.js
   退出码：0 = 全部通过 / 1 = 有 FAIL / 2 = 判据未落地或导出契约不符（预期红）

   可选环境变量（变异自证用，平时都不设）：
     WS_SLOTS_PATH  覆盖被测判据文件（指向被改坏的副本，**不动产品原件**）
     WS_SLOTS_CSS   覆盖色值来源文件（同上）

   ----------------------------------------------------------------------------
   ## 2026-10-21 22:30 重写说明（前一版 38 条结果已作废，不再引用）

   作废原因不是断言写错了，是**规格变了**，而且变了三次：
     1) `SEP_MIN` 1.25（口头）→ 1.15（PM #3 定稿，team-lead 收回口头值）
     2) 日间占用 `#0369a1` → `#03608f`（为迁就 1.25 改的）→ 退回 `#0369a1`
     3) 日间未建网格线基色 `#94a3b8`@.60（实测 1.626，达不到 2.0）→ `rgb(100,116,139)`@.60
   旧快照里 `LEGEND_DAY.free=#8fa0b6`、`gridContrast 日=2.06 夜=2.42` 全是旧版残留，
   按旧快照跑出来的红/绿都不代表现状。**PM 明确要求旧结果不能当「已验」上报。**

   ## 这一版最大的结构改动：色值不再抄进测试，改为从 CSS 读

   上一版我在文件里手抄了一份 `LEGEND_*`，理由是「色值被悄悄改时我要能红一次」。
   这个理由仍然成立，但手抄有个更坏的副作用：**产品改色 → 我的快照过期 → 我红 →
   我以为是回归**。刚才就发生了三次（见上）。手抄的快照和产品会一起漂，只是漂得慢一点。

   现在改为：**测试自己解析 `static/css/ws_slots.css`**（不信产品方的解析器），
   两主题各取 6 个变量，直接用解析结果去跑不变式。这样：
     · 色值改了 → 不变式该红就红，不该红就绿，**不会因为「我的快照过期」而红**
     · 「色板是不是真的接上了」才测得到 —— 测的是**色源文件**，不是我的记忆
   代价是：颜色来源从「我抄的」变成「CSS 里的」，所以另加三条守卫防「色源本身没接」：
     ① 两主题 6 个变量必须齐全（缺一个 = 有档位没色）；
     ① 不许出现 `--w-slot-locked`（锁定已退出填充通道）；
     ① 跨文件：`ws_slots.js` 的 `GRID_GEOM.base/alpha` 必须与 CSS 的 `--w-slot-grid` 同值。
        （`quadGridOk` 只校验 alpha ∈ (0,1)，「钉在 .40/.60」这条只有跨文件比对才守得住）

   ## `scene.background` 是唯一还在「抄」的两个值 —— 原因是**通道够不着**，不是没人提供

   判据算对比度要背景色。3D 场景的 `scene.background`（夜 `#0b1220` / 日 `#f3f6fb`）
   **有**代码入口：`window.WsTwin3D.debug().bg`（`ws_twin3d.js:1132`；源值在 `:68`
   `PALETTE.dark.bg = 0x0b1220` / `:80` `PALETTE.light.bg = 0xf3f6fb`，我自己读到过，不是转述）。
   但本文件是**纯函数 + Node，调不到 `window.*`** —— 所以这两个值在这里只能按代码快照写，
   标 `[未取证]`；在浏览器段（`acceptance_rack_debug_contract.js` 读 `debug().bg`）它可以升级成 `[可重放]`。
   ⚠ 别顺手「统一配色」：`--w-bg`(#070d18/#eef2f8) 是面板底、`--w-stage`(#0a1526) 是舞台底、
   `PALETTE.*.bg` 是场景底，**三个不同的东西**，一统一全部对比度都要重算且没人知道为什么。

   ## 判据不在这里写第二份
   一律调 `seqInvariantColors()` / `themePairInvariant()` / `shapeInvariantOk()` /
   `hatchOverFillOk()` / `quadGridOk()` / `legendFromCSS()`。
   本文件只做两件事：**构造输入**、**核对判定**。

   ⚠ 「核定期望值必须来自独立实现」—— 这条是项目硬规矩，本文件里三处落实：
     · 造贴边样本要自己算对比度（不用 `S.contrastRatio`）
     · 网格线对比度自己合成（不用 `S.compositeOver`），再与它交叉校验一次
     · 「未建上限」cap 自己从 CSS 的空闲色 + `SEP_MIN` 推导，再与判据 detail 里报的数比
   反例（上一版犯过）：拿被测函数的返回值当期望值 → 偏差恒为 0 → 永远绿。

   ## 覆盖不到的四类，如实列出（不进通过数）
   见文件末尾 `[未取证]` 段。**按 #62 交付口径是 3 项**（每项都写了"哪个通道能清"），
   另有两类属于别人的层、单列在 3 项之外但同样不许当成通过。
   特别地：`gridContrast` 的**像素实测**至今为 0 条，全部走 `derived`（合成值）——
   这句话的意思是"我测的是合成值，不是屏幕值"，不是"我没测"。

   ## 变异自证怎么复现（两条命令，都可重放）
   `node _qa_mut_run.js` —— 7 个变异逐个写进**副本**（`_qa_mut_*.js/.css`），
   用 `WS_SLOTS_PATH` / `WS_SLOTS_CSS` 指过去跑，跑完删副本，产品原件一个字节不动。
   每个变异都带「落点校验」：改完必须从副本模块里**读回真实值**并打印。
   为什么需要这一步：`status: "pending"` 这类字串在文件里不止一处（有一处是注释），
   `String.replace(字串)` 只换第一处 —— 落到注释上时文件确实变了、断言照样绿，
   报告上看起来像「这条断言挡不住」，实际是变异没落到被测属性上。

   `node _qa_mechanism_proof.js` —— ⑭「机制断言三证」：① 换位不红 ② 取错方向红 ③ 写死常量红
   （③ 又分强弱两个：抄得一模一样 / 抄成四舍五入值）。锚点不唯一就 abort，不猜。
   为什么必须固化成脚本：一条「我跑过」的声明，三个月后和没有一样。
   ========================================================================= */
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");

const WS_PATH = process.env.WS_SLOTS_PATH || path.join(__dirname, "js", "ws_slots.js");
const CSS_PATH = process.env.WS_SLOTS_CSS || path.join(__dirname, "css", "ws_slots.css");

const out = [];
const ok = (n, c, x) => { out.push((c ? "PASS " : "FAIL ") + n + (x ? "  [" + x + "]" : "")); return c; };
const note = (s) => out.push("[未覆盖] " + s);
const hint = (s) => out.push("[提示] " + s);

/* 汇总行要用的四件东西，先声明后填 —— `finish` 可能在它们被填之前就被调（崩溃兜底）。 */
let FP_SUMMARY = "色值指纹 未取";
let WS_SUMMARY = "(未读)";
let CSS_SUMMARY = "(未读)";
let UV_ITEMS = null;   /* ⑮ 段填；null = 还没走到那一段，不许当成「0 项」 */
let DATA_N = null;     /* 待数据项数，同上 */

/* 源码里 ok() 调用点数 —— 预期条数**不写手写字面量**（那会变成一个新的 `18.8%`）。
   本套件有循环生成断言（2026-11-01 现状：67 处调用点 → 83 条），所以条数核对是**弱一致**：
   它只能证明"代码里有 M 处断言"，证明不了"每一处都跑到"。
   逐点靠两样：① 上面的分段条数表（某段少一条就在表里）② 变异自证（每条守卫都被演示过会红）。

   ## 单向判据（团队判据，原样照抄，不许当双向读）
   **实跑 < 调用点 ⇒ 一定有调用点一次都没执行。**（反方向不成立）
   `实跑 ≥ 调用点` **不等于**没有漏跑 —— 循环能凭空补数，漏掉的那一个调用点会被循环多出来的条数盖住。
   实测过：把一条 `ok()` 包进 `if(false)`，实跑 85 / 调用点 70，硬信号**不响**，
   只能从"总数 86→85"和分段表里看出来。所以汇总行打的是 `预期 ≥ 调用点 条（单向）`，
   **别读成 `预期 = 调用点`**。单向判据最大的风险就是被人当双向用。
   （上面那几个数字是 2026-10-22 的现场记录，**不是当前值** —— 当前值每轮从代码现算，
     见汇总行。写死一个"当前值"在这里，明天就会过期，而这正是本文件反复抓的那种漂。） */
function countOkSites(file) {
  const s = fs.readFileSync(file, "utf8");
  let i = 0, n = 0, line = 1, hit = 0;
  const lines = s.split("\n");
  const marks = [];   /* [{line, cond}]  @only-on-failure 标记处；cond === "" = 没写条件 */
  const segSrc = {};  /* {段token: 调用点数} —— 只用于"哪一段少了"，不参与总条数 */
  while (i < s.length) {
    const c = s[i];
    if (c === "\n") { line++; i++; continue; }
    if (c === "/" && s[i + 1] === "*") { const e = s.indexOf("*/", i + 2); const seg = s.slice(i, e < 0 ? s.length : e + 2); line += (seg.match(/\n/g) || []).length; i = e < 0 ? s.length : e + 2; continue; }
    if (c === "/" && s[i + 1] === "/") { const e = s.indexOf("\n", i + 2); i = e < 0 ? s.length : e; continue; }
    if (c === "\"" || c === "'" || c === "`") { i++; while (i < s.length && s[i] !== c) { if (s[i] === "\\") i++; if (s[i] === "\n") line++; i++; } i++; continue; }
    if (s.startsWith("ok(", i)) {
      n++;
      const _src = lines[line - 1] || "";
      /* 标记必须写成**同行块注释**、把标记名包在注释里，括号里写理由。
         为什么要求"在注释里"：第一次写这条时，我用的是"这一行里出现过这个字串"，
         于是 **⑰ 自己的断言名**（它正文里写着这个标记名）被当成了一个标记，
         ⑰ 当场红在自己身上 —— 假阳性，而且理由看起来很真。
         （顺带记一次自己踩的坑：上面这句我一开始写成了带结束符的字面例子，
           直接把本段注释提前闭合了，`node --check` 当场报错。注释里别写结束符。） */
      if (/\/\*[^\n]*@only-on-failure/.test(_src)) {
        const m = /@only-on-failure\s*\(([^)]*)\)/.exec(_src);
        marks.push({ line: line, cond: m ? m[1].trim() : "" });
      } else hit++;
      /* 段 token = 断言名的第一个词（`⓪` / `①b` / `⑯` …）。名字是变量时归 `(变量)`。 */
      const tk = nameTokenAt(s, i + 3);
      segSrc[tk] = (segSrc[tk] || 0) + 1;
    }
    i++;
  }
  return { total: n, counted: hit, marks: marks, seg: segSrc };
}
/* 名字锚点：**只为分段定位服务，不参与条数计算**。
   非字面量（`precise()` / `hatchOf()` 里的 `ok(name, ...)`）归到 `(变量)` 桶 ——
   那几段的段名由调用方决定，静态看不出来。这一栏是**已知盲区，不是 0**。 */
function nameTokenAt(s, idx) {
  let i = idx;
  while (i < s.length && /\s/.test(s[i])) i++;
  const q = s[i];
  if (q !== '"' && q !== "'" && q !== "`") return "(变量)";
  let out = "", j = i + 1;
  while (j < s.length && s[j] !== q) {
    if (s[j] === "\\") { out += s[j + 1] || ""; j += 2; continue; }
    out += s[j]; j++;
  }
  const m = /^\s*(\S+)/.exec(out);
  return m ? m[1] : "(空名)";
}
const finish = (code) => {
  const tally = {};
  out.forEach((l) => {
    if (!/^(PASS|FAIL)/.test(l)) return;
    const m = /^(?:PASS|FAIL) (\S+)/.exec(l);
    const k = m ? m[1] : "?";
    tally[k] = (tally[k] || 0) + 1;
  });
  console.log(out.join("\n"));
  const n = out.filter((l) => /^(PASS|FAIL)/.test(l)).length;
  const f = out.filter((l) => l.startsWith("FAIL")).length;
  /* 跑了多少条 / 预期多少条 —— **两个数必须一起打**。只有实跑数时，
     "某条断言因为分支没走到而根本没执行"永远不可见：少跑 1 条和全部执行，
     在报告上都是同一句"合计 86 条"。 */
  let _sites = null;
  try { _sites = countOkSites(__filename); } catch (e) { _sites = null; }

  /* ---- 分段表 = **实际 / 预期下限 / 差** ----
     只打实际数时，某段少一条只能靠"总数少 1"看出来；加上预期（= 该段的源码 ok() 调用点，
     **从代码结构算，不写字面量**）之后，少的那条会落在**它自己的段名**上 ——
     从"看得见"升成"能定位"。成本很低，收益是定位速度（团队建议，照做）。
     差为正 = 循环生成（正常）；差为负 = **该段有调用点没执行**（红）。
     `(变量)` 一栏是已知盲区：`ok(name, ...)` 的段名由调用方给，静态归不了段，**不是 0**。 */
  console.log("\n--- 分段条数（实际 / 预期下限 / 差）---");
  const _segSrc = (_sites && _sites.seg) || {};
  const _keys = Object.keys(tally).concat(Object.keys(_segSrc).filter((k) => !(k in tally)));
  const _shortSegs = [];
  _keys.forEach((k) => {
    const a = tally[k] || 0;
    const has = k in _segSrc;
    const e = has ? _segSrc[k] : 0;
    const d = a - e;
    let tail = "";
    if (k === "(变量)") tail = "   ← 已知盲区：段名由调用方给，静态归不了段（不是 0）";
    else if (has && d < 0) { tail = "   ← **该段有 " + (-d) + " 处调用点没执行**"; _shortSegs.push(k); }
    else if (d > 0) tail = "   （循环生成）";
    else if (!has) tail = "   （静态定位不到段名）";
    console.log(k + "  " + a + " / " + (has ? e : "—") + " / " + (d >= 0 ? "+" + d : String(d)) + tail);
  });
  if (_shortSegs.length) {
    console.log("\n[条数] 段 " + _shortSegs.join(" / ") + " 的**实跑数 < 源码调用点** ⇒ 这几段有断言没执行，不是通过。");
    code = code === 0 ? 1 : code;
  }

  const _short = _sites && n < _sites.counted;
  if (_short) {
    console.log("\n[条数] 实跑 " + n + " 条 < 源码 ok() 调用点 " + _sites.counted +
      " 处 ⇒ **一定有调用点一次都没执行**，不是通过。");
    code = code === 0 ? 1 : code;
  }
  console.log("\n合计 " + n + " 条（PASS " + (n - f) + " / FAIL " + f + "）" +
    (_sites ? " ｜ 预期 ≥ " + _sites.counted + " 条（**单向**：实跑 < 调用点 才是漏跑，反方向不成立）" +
      " ｜ 源码调用点 " + _sites.total + " 处（含 " + _sites.marks.length + " 处 @only-on-failure）" +
      "，超出调用点 " + (n - _sites.counted) + " 条是循环生成" : ""));
  /* 汇总行：**三层信号写在同一行**，缺一层就等于少一层。
       色值指纹  = 颜色/阈值有没有变（变了才作废「已验」）
       断言条数  = 判据有没有变（色值指纹**覆盖不到** `<`→`<=`、放宽 ε 这类改动）
       未取证项  = **现在还有几项验不了**（不是历史总数；已清的不进这一栏）
       待数据项  = 没法验、必须有人提供事实的那几项（与上一栏不合并）
     为什么条数必须和指纹并排打：只打指纹，读的人会以为"指纹没变 = 什么都没变"，
     然后拿一份判据已经放松过的结果去签字。 */
  /* `md5@mtime` 成对登记的两句语义（团队定，照抄，省得下一个人自己解释）：
       **md5 决定「内容是什么」；mtime 只决定「我量的是哪一刻」。**
     两者冲突时（`touch` / 同内容重写）以 md5 判内容、以 mtime 记时刻，**不判「变了」**。
     成对登记的目的从来不是"证明内容变过"，而是"证明我量的是**哪一刻的那份**内容" ——
     所以 mtime 漂移只产生"记录更新"，不产生"失效"。 */
  console.log("\n[汇总] " + FP_SUMMARY +
    " ｜ 断言 " + n + " 条（PASS " + (n - f) + " / FAIL " + f + "）" +
    " ｜ 未取证 " + (UV_ITEMS ? UV_ITEMS.filter((u) => !u.cleared).length + " 项" : "未登记（本次未跑到 ⑮ 段）") +
    (UV_ITEMS && UV_ITEMS.some((u) => u.cleared) ? "（另 " + UV_ITEMS.filter((u) => u.cleared).length + " 项已清，不计）" : "") +
    " ｜ 待数据 " + (DATA_N === null ? "未登记" : DATA_N + " 项") +
    " ｜ 被测 ws_slots.js " + WS_SUMMARY +
    " ｜ 色源 ws_slots.css " + CSS_SUMMARY);
  console.log(code === 0 ? "ALL PASS" : (code === 2 ? "未实现（非缺陷）" : "HAS FAIL"));
  process.exit(code);
};

/* 指纹里的时间必须打**本地时间**。
   原来用 `mtime.toISOString()`，它是 UTC：本地 22:31 在报告里显示成 14:31，
   谁拿 `ls -l` 对一遍都以为跑的是另一个版本。差 8 小时正好够造成一次误判。 */
const localTime = (d) => {
  const p = (n) => String(n).padStart(2, "0");
  return p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds()) + "（本地）";
};
const fp = (p) => {
  const b = fs.readFileSync(p);
  return b.length + "B md5=" + crypto.createHash("md5").update(b).digest("hex").slice(0, 12) +
    " mtime=" + localTime(fs.statSync(p).mtime);
};

/* 兜底：中途崩溃也必须把**已经跑完的**结论打出来。
   为什么需要：本文件专门测「缺变量/缺字段」，而当色源真的缺一个变量时，
   后续块会拿到 undefined 并抛错。不做兜底的话，`out` 里已收集的 FAIL 一条都打不出来 ——
   「守卫把自己崩掉了」，报告上只剩一个 stack trace，看起来像测试坏了而不是色源坏了。
   （实测过一次：删掉 `--w-slot-hatch`，整份报告 0 行输出，exit=1。） */
process.on("uncaughtException", (e) => {
  out.push("FAIL [崩溃] 测试自身抛错（已执行的部分见上；这条不是被测对象的结论）：" + (e && e.message));
  finish(1);
});

/* ---- 门禁：被判据文件是否存在 ---- */
if (!fs.existsSync(WS_PATH)) {
  out.push("[未实现] static/js/ws_slots.js 不存在 —— #62 色板判据尚未落地（预期红）");
  finish(2);
}
out.push("[被测判据] ws_slots.js " + fp(WS_PATH));
WS_SUMMARY = fp(WS_PATH);
if (!fs.existsSync(CSS_PATH)) {
  out.push("[未实现] static/css/ws_slots.css 不存在 —— 色值唯一来源未落地（预期红）");
  finish(2);
}
out.push("[被测色源] ws_slots.css " + fp(CSS_PATH));
CSS_SUMMARY = fp(CSS_PATH);

let S;
try { S = require(WS_PATH); } catch (e) {
  out.push("[未实现] ws_slots.js 加载失败：" + (e && e.message));
  finish(2);
}
const missExp = [
  typeof S.seqInvariantColors === "function" ? null : "seqInvariantColors()",
  typeof S.themePairInvariant === "function" ? null : "themePairInvariant()",
  typeof S.shapeInvariantOk === "function" ? null : "shapeInvariantOk()",
  typeof S.hatchOverFillOk === "function" ? null : "hatchOverFillOk()",
  typeof S.quadGridOk === "function" ? null : "quadGridOk()",
  typeof S.legendFromCSS === "function" ? null : "legendFromCSS()",
  typeof S.parseColor === "function" ? null : "parseColor()",
  typeof S.contrastRatio === "function" ? null : "contrastRatio()",
  typeof S.compositeOver === "function" ? null : "compositeOver()",
  typeof S.SEP_MIN === "number" ? null : "SEP_MIN",
  typeof S.UNBUILT_MIN === "number" ? null : "UNBUILT_MIN",
  S.GRID_GEOM && typeof S.GRID_GEOM === "object" ? null : "GRID_GEOM",
  S.HATCH && typeof S.HATCH === "object" ? null : "HATCH",
  S.CSS_VARS && typeof S.CSS_VARS === "object" ? null : "CSS_VARS",
].filter(Boolean);
if (missExp.length) {
  out.push("[契约不符] ws_slots.js 缺导出：" + missExp.join(" / "));
  finish(2);
}

/* ============================ 我自己的实现（造输入 + 独立期望值） ============================ */
const lin = (c) => { const v = c / 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
const rgbOf = (h) => {
  const s = String(h).replace("#", "");
  return [parseInt(s.substr(0, 2), 16), parseInt(s.substr(2, 2), 16), parseInt(s.substr(4, 2), 16)];
};
const lumOf = (rgb) => 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2]);
const crOf = (a, b) => {
  const x = lumOf(Array.isArray(a) ? a : rgbOf(a)), y = lumOf(Array.isArray(b) ? b : rgbOf(b));
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
};
const hex = (rgb) => "#" + rgb.map((v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0")).join("");
const grayHex = (v) => hex([v, v, v]);

/* 我自己的合成（rgba 压在底色上）。**不用 S.compositeOver** —— 期望值不能由被测代码给。 */
function myOver(rgbaStr, bgHex) {
  const m = /rgba?\(([^)]+)\)/i.exec(String(rgbaStr));
  if (!m) throw new Error("myOver: 不是 rgb()/rgba()：" + rgbaStr);
  const p = m[1].split(",").map((x) => parseFloat(x.trim()));
  const a = p.length > 3 ? p[3] : 1;
  const b = rgbOf(bgHex);
  return hex([0, 1, 2].map((i) => p[i] * a + b[i] * (1 - a)));
}

/* ============================ 解析色源（CSS） ============================ */
const cssText = fs.readFileSync(CSS_PATH, "utf8");
/* 先匹配 is-light，再匹配裸 #wmsScreen —— 否则 is-light 块会被前缀吃进夜间块 */
function cssBlock(sel) {
  const re = new RegExp(sel.replace(/[.#]/g, "\\$&") + "\\s*\\{([^}]*)\\}");
  const m = re.exec(cssText);
  return m ? m[1] : null;
}
function cssVars(body) {
  const vars = {};
  if (!body) return vars;
  const re = /--w-slot-([a-z-]+)\s*:\s*([^;]+);/g;
  let m;
  while ((m = re.exec(body))) vars[m[1]] = m[2].trim();
  return vars;
}
const DAY_BLOCK = cssBlock("#wmsScreen.is-light");
const NIGHT_BLOCK = cssBlock("#wmsScreen");
const V_DAY = cssVars(DAY_BLOCK);
const V_NIGHT = cssVars(NIGHT_BLOCK);
const NEED_VARS = ["free", "busy", "warn", "grid", "free-edge", "hatch"];

/* 场景底色：唯一还在抄的两个值（见文件头） */
const BG_NIGHT = "#0b1220";
const BG_DAY = "#f3f6fb";
const bgOf = (theme) => S.parseColor(theme === "day" ? BG_DAY : BG_NIGHT);

/* ============================ 色值指纹（主档）：只 require，不实现第二份 ============================
   【归属】生成器 `static/js/_color_fingerprint.js` 由**实现方**（色板所有者）编写与维护；
   本文件只 `require` 调用。裁定理由一句话：

       验证方持有生成器 = 让被验证物的一部分由验证方定义。

   这跟「验的人必须与被验的人隔开」直接冲突。两个历史值 `58e6aec64992`（我算的）/
   `888c49a5063b`（实现方算的）**均作废** —— 它们各自内部自洽、都能复算、都对，
   差别只在令牌集合不同（网格线基色是否拆开、含不含 `GRID_GEOM.alpha`）。
   名字叫「色值指纹」听起来像唯一真理，实际是两套私有口径。**两套都对的数，等于没有数。**

   【我的独立职责】不再是"算得对不对"（那是同一份实现自证），而是**敏感度自证**：
   生成器有没有**漏字段**？用它的注入点 `fingerprint(overrides)` 逐个令牌注入假值，
   指纹必须都变。只测一个 hex 是不够的 —— 最容易漏的恰恰是 `STATES` / `STATE_PRECEDENCE` /
   `CSS_VARS` / `alpha-*` 这类「一个色值都不改、画面全变」的东西。
   注入点由实现方提供且**不动文件**（今晚用 `String.replace` 改副本，改到注释上的事故出过一次）。

   【两层协议】色值指纹（主：只有它变才作废「已验」）+ 文件 md5（辅：只记录版本）。
   色值指纹**不覆盖判据表达式** —— 把 `<` 改成 `<=`、把 ε 放宽，指纹照样不变，
   而「已验」必须作废。所以汇总行同时打**断言条数**，那是"判据有没有动"的第二道信号。

   【已知局限，写在这里免得下一个人踩】生成器固定读 `static/css/ws_slots.css` 与
   `./ws_slots.js`，**不认** `WS_SLOTS_PATH` / `WS_SLOTS_CSS`。所以变异跑（读被改坏的副本）时
   主档指纹**不适用**：这时打出来的会是**原件**的指纹。本文件在这种情形下显式打「不适用」，
   绝不打一个描述原件的 hash —— 那会是最坏的一种绿（"指纹没变 = 这次变异没影响"）。 */
const FP_MOD = (() => {
  try { return require("./js/_color_fingerprint.js"); } catch (e) { return null; }
})();
const FP_INPUTS_OVERRIDDEN = !!(process.env.WS_SLOTS_PATH || process.env.WS_SLOTS_CSS);
let COLOR_FP = "(不适用)";

/* 我**独立持有**的必含令牌清单（来源：规格里「画面会变但一个色值都不改」那一类，
   加上两主题 × 6 个色值与 5 个判定常量）。**不是**从他的 `TOKEN_LIST` 反抄回来的 ——
   反抄就等于用被验物给自己出题，缺项永远发现不了。 */
const FP_REQUIRED = [
  "free", "busy", "warn", "grid", "edge", "hatch",
  "free-L", "busy-L", "warn-L", "grid-L", "edge-L", "hatch-L",
  "SEP_MIN", "UNBUILT_MIN", "UNBUILT_MAX", "MIN_CELL_PX",
  "STATES", "STATE_PRECEDENCE", "CSS_VARS",
  "GRID.primitive", "GRID.worldWidth", "GRID.alpha-N", "GRID.alpha-D",
  "HATCH.status", "HATCH.fills",
];

if (!FP_MOD) {
  out.push("[未实现] static/js/_color_fingerprint.js 不存在 —— 主档指纹取不到。");
  out.push("        生成器归实现方，本文件不许自建；文件指纹（辅）照常打，但它**不作失效判据**。");
  FP_SUMMARY = "色值指纹 未取（生成器未交付）";
} else if (FP_INPUTS_OVERRIDDEN) {
  out.push("[色值指纹(主)] **不适用** —— 本次跑的是被改坏的副本（WS_SLOTS_PATH/WS_SLOTS_CSS 已覆盖），" +
    "而生成器固定读原件。这里故意不打原件的指纹：打出来会让一次变异跑看起来「指纹没变 = 没影响」。");
  FP_SUMMARY = "色值指纹 不适用(副本跑)";
} else {
  const toks = FP_MOD.tokens();
  COLOR_FP = FP_MOD.fingerprint();
  FP_SUMMARY = "色值指纹 " + COLOR_FP;
  out.push("[色值指纹(主)] " + COLOR_FP + "（只有它变才作废「已验」；文件 md5 变而它不变 = 纯注释/重构）");
  out.push("[色值令牌] " + toks);

  /* ① 证据必须能重算出结论。否则"打印令牌串"只是装饰，装饰会让人以为有东西可对。 */
  const recomputed = crypto.createHash("md5").update(toks).digest("hex").slice(0, 12);
  ok("⓪ 指纹可由**打印出来的**令牌串复算（hash 是结论，令牌串是证据 —— 证据必须能重算出结论）",
    recomputed === COLOR_FP, "打印 " + COLOR_FP + " / 用打印串复算 " + recomputed);

  /* ② 确定性：连调两次必须一样，否则"变没变"无从判起 */
  ok("⓪ 生成器确定性：连调两次 tokens()/fingerprint() 完全一致",
    FP_MOD.tokens() === toks && FP_MOD.fingerprint() === COLOR_FP,
    "两次一致");

  /* ③ 必含令牌（清单见上，我这边独立持有） */
  const fpKeys = FP_MOD.TOKEN_LIST.map((t) => t.key);
  const fpLack = FP_REQUIRED.filter((k) => fpKeys.indexOf(k) < 0);
  ok("⓪ 生成器令牌集合覆盖我在规格里认下的必含项（" + FP_REQUIRED.length + " 项；缺一项 = 那一类改动永远不会被发现）",
    fpLack.length === 0,
    fpLack.length ? "缺 " + fpLack.join(",") : "全含；他实际登记 " + fpKeys.length + " 个令牌");

  /* ④ 敏感度自证：**逐个**令牌注入假值，指纹每次都必须变。 */
  const fpBlind = [];
  FP_REQUIRED.forEach((k) => {
    let f;
    try { f = FP_MOD.fingerprint({ [k]: "__QA_INJECT__" }); }
    catch (e) { f = "THROW:" + (e && e.message ? e.message.slice(0, 40) : ""); }
    if (f === COLOR_FP) fpBlind.push(k);
  });
  ok("⓪ 敏感度自证：" + FP_REQUIRED.length + " 个令牌**逐个**注入假值，指纹每次都必须变（不变的那一项 = 生成器漏了它）",
    fpBlind.length === 0,
    fpBlind.length ? "盲点 " + fpBlind.join(",") : FP_REQUIRED.length + " 次注入全部改变指纹");

  /* ⑤ 注入点必须拒绝未登记的名字。否则一个拼错的令牌名会表现为"注入成功、指纹不变"，
        而那看起来正好像"这条断言没用"。 */
  let fpThrew = "";
  try { FP_MOD.fingerprint({ not_a_token: "x" }); } catch (e) { fpThrew = (e && e.message) || ""; }
  ok("⓪ 注入点拒绝未登记令牌（否则拼错名字会伪装成「注入成功但指纹不变」）",
    /未登记/.test(fpThrew), fpThrew ? fpThrew.slice(0, 96) : "没抛错 —— 注入点不设防");

  /* ⑥ 缺变量必须留痕：生成器用 `MISSING:` 哨兵。令牌串里出现它说明色源缺变量，
        那时指纹虽然也会变，但那是「缺色」不是「改色」，两件事不能混。 */
  ok("⓪ 令牌串里不含 MISSING: 哨兵（出现 = 色源缺变量，属「缺色」，不能当「改色」混过去）",
    toks.indexOf("MISSING:") < 0,
    toks.indexOf("MISSING:") < 0 ? "无" : "含 " + toks.split("|").filter((s) => s.indexOf("MISSING:") >= 0).join(","));
}

/* ============================ ⓪ 阈值与常量（作为数据核一遍） ============================ */
ok("⓪ SEP_MIN === 1.15（PM #3 定稿；team-lead 收回过口头 1.25）", S.SEP_MIN === 1.15, "SEP_MIN=" + S.SEP_MIN);
ok("⓪ UNBUILT_MIN === 2.0（看不见即缺陷，下限不可放宽）", S.UNBUILT_MIN === 2.0, "UNBUILT_MIN=" + S.UNBUILT_MIN);
ok("⓪ UNBUILT_MAX === 3.0（本项目唯一「不许够清晰」的兜底界）", S.UNBUILT_MAX === 3.0, "UNBUILT_MAX=" + S.UNBUILT_MAX);
ok("⓪ MIN_CELL_PX === 9（投影 < 9×9px 一律不展开）", S.MIN_CELL_PX === 9, "MIN_CELL_PX=" + S.MIN_CELL_PX);
/* 色值指纹的自证已经并到上面（逐个令牌注入，见 ④）—— 这里不再留第二份"只改一个 hex"的弱版自证：
   两条都在，读者会以为弱的那条也是全部证据。 */

/* ---- ⓪ 两套 WCAG 实现交叉校验：差 > 0.01 说明公式有人写错 ---- */
{
  let worst = 0, at = "";
  for (let v = 0; v <= 255; v += 5) {
    const d = Math.abs(crOf(grayHex(v), BG_NIGHT) - S.contrastRatio(S.parseColor(grayHex(v)), S.parseColor(BG_NIGHT)));
    if (d > worst) { worst = d; at = grayHex(v); }
  }
  ok("⓪ 对比度实现交叉校验：我的实现 vs 判据实现（|差| < 0.01）", worst < 0.01,
    worst === 0 ? "256 档灰阶逐一比对，偏差全为 0（两套公式完全一致）" : "最大偏差 " + worst.toFixed(6) + " @" + at);
}
/* ---- ⓪ 合成实现交叉校验（rgba 压在底色上）----
   ⚠ 我这条最初是红的（偏差 5.14），红得很有说服力 —— 看起来像「判据的合成公式写错了」。
     实际是**我传错了参数**：`compositeOver(rgbaStr, bgArray)` 的第一个参数要**原始字符串**，
     我传了 `parseColor(rgba)` 的数组，而 `parseColor` 对 rgba 是 `slice(0,3)` —— alpha 被静默丢掉，
     于是「半透明压底」退化成「不透明原色」，对比度从 2.16 跳到 7.30。

   这条留在这里，原因有两个：
     1) 它是本文件唯一一次「测试自身的错伪装成被测对象的错」，而且伪装得完全成立；
     2) `parseColor` 丢 alpha 是**有意设计**（填充色只关心 rgb），但对 rgba 就用错了工具 ——
        下一个写测试的人会踩同一脚。
   正确写法：`S.compositeOver(rgbaStr, S.parseColor(bgHex))`。 */
{
  const cases = [["rgba(148,163,184,0.40)", BG_NIGHT], ["rgba(100,116,139,0.60)", BG_DAY], ["rgba(241,245,249,0.50)", "#55637d"]];
  let worst = 0, at = "";
  for (const [rgba, bg] of cases) {
    const mine = myOver(rgba, bg);
    const theirs = hex(S.compositeOver(rgba, S.parseColor(bg)));
    const d = Math.abs(crOf(mine, bg) - crOf(theirs, bg));
    if (d > worst) { worst = d; at = rgba + " over " + bg; }
  }
  ok("⓪ 合成实现交叉校验：myOver vs 判据 compositeOver（|对比度差| < 0.01）", worst < 0.01, "最大偏差 " + worst.toFixed(6) + " @" + at);
}
/* ---- ⓪ 上面那一脚的守卫：给 compositeOver 传数组会静默丢 alpha ---- */
{
  const asArr = hex(S.compositeOver(S.parseColor("rgba(148,163,184,0.40)"), S.parseColor(BG_NIGHT)));
  const asStr = hex(S.compositeOver("rgba(148,163,184,0.40)", S.parseColor(BG_NIGHT)));
  ok("⓪ compositeOver 传数组 vs 传字符串结果不同（提醒后来人：alpha 会被 parseColor 丢掉，别传数组）",
    asArr !== asStr, "传数组 → " + asArr + "（= 原色，alpha 丢了）/ 传字符串 → " + asStr);
}

/* ============================ ① 色源完整性 ============================ */
for (const [theme, V] of [["夜间", V_NIGHT], ["日间", V_DAY]]) {
  const missing = NEED_VARS.filter((k) => !V[k]);
  ok("① " + theme + "色源 6 个变量齐全（缺一个 = 有档位没色，legendFromCSS 会拒绝画）",
    missing.length === 0, missing.length ? "缺 " + missing.join(",") : NEED_VARS.join(","));
}
{
  const allNames = Object.keys(V_NIGHT).concat(Object.keys(V_DAY));
  ok("① 色源里不许有 --w-slot-locked（锁定已退出填充通道，加回来判据会抛错）",
    allNames.indexOf("locked") < 0, "实际变量: " + [...new Set(allNames)].join(","));
}
{
  const bad = [];
  for (const [theme, V] of [["夜", V_NIGHT], ["日", V_DAY]]) {
    for (const k of ["free", "busy", "warn"]) {
      if (!/^#[0-9a-fA-F]{6}$/.test(V[k] || "")) bad.push(theme + "." + k + "=" + V[k]);
    }
  }
  ok("① 填充三档必须是 6 位 hex（rgba 填充会让对比度算法口径含糊）",
    bad.length === 0, bad.length ? bad.join(" ") : "free/busy/warn 两主题全为 hex");
}
{
  const same = ["free", "busy", "warn"].filter((k) => V_NIGHT[k] === V_DAY[k]);
  ok("① 两主题的填充三档必须都不同（只切背景不切填充 = 日间沿用亮色，白底上直接不达标）",
    same.length === 0, same.length ? "相同的是 " + same.join(",") : "三档均不同");
}

/* ============================ ①b 用色源真值跑判据 ============================ */
/* gridContrast 三档来源，本文件只能用第二档，且必须显式声明：
     pixels   —— readPixels 实测（**本文件没有，也造不出来**，需要渲染层）
     derived  —— 用 base+alpha 合成算的（合法，但进「未取证」）
     缺省      —— 来源不明，同样进「未取证」
   我自己合成算，再交给判据 —— 判据只收标量，它猜不出来源，所以来源必须由调用方声明。 */
const GRID_NIGHT_DERIVED = +(crOf(myOver(V_NIGHT.grid, BG_NIGHT), BG_NIGHT)).toFixed(4);
const GRID_DAY_DERIVED = +(crOf(myOver(V_DAY.grid, BG_DAY), BG_DAY)).toFixed(4);
const LEGEND_CSS_N = { free: V_NIGHT.free, busy: V_NIGHT.busy, warn: V_NIGHT.warn };
const LEGEND_CSS_D = { free: V_DAY.free, busy: V_DAY.busy, warn: V_DAY.warn };

const judge = (legend, measured) => {
  const r = S.seqInvariantColors(legend, measured);
  if (!r || !Array.isArray(r.checks) || !Array.isArray(r.failed) || !Array.isArray(r.pending)) {
    throw new Error("seqInvariantColors 返回不符契约：需要 { ok, checks, failed, pending }");
  }
  return r;
};
const fmt = (r) => "failed={" + (r.failed.join(",") || "无") + "} pending={" + (r.pending.join(",") || "无") + "}";

const baseN = judge(LEGEND_CSS_N, { bg: bgOf("night"), gridContrast: GRID_NIGHT_DERIVED, gridSource: "derived" });
const baseD = judge(LEGEND_CSS_D, { bg: bgOf("day"), gridContrast: GRID_DAY_DERIVED, gridSource: "derived" });
ok("①b 夜间（色源真值 / gridContrast=derived " + GRID_NIGHT_DERIVED + "）通过全部硬检查",
  baseN.ok, fmt(baseN) + " 对比度 " + JSON.stringify(baseN.contrasts));
ok("①b 日间（色源真值 / gridContrast=derived " + GRID_DAY_DERIVED + "）通过全部硬检查",
  baseD.ok, fmt(baseD) + " 对比度 " + JSON.stringify(baseD.contrasts));

/* ---- ①b legend 里有 locked 必须抛错（而不是静默忽略）---- */
{
  let threw = null;
  try { S.seqInvariantColors({ free: "#55637d", busy: "#38bdf8", warn: "#ef4444", locked: "#94a3b8" }, { bg: bgOf("night"), gridContrast: 2.16 }); }
  catch (e) { threw = e; }
  ok("①b legend 里出现 locked → 必须抛错（旧 5 档枚举已废止；静默忽略会让旧调用方以为还能用）",
    !!threw && /locked/.test(String(threw.message)), threw ? "抛了: " + threw.message.slice(0, 60) : "没抛，返回了结果");
}

/* ---- ①b 检查集本身是契约：变了要单独红一次 ---- */
const SEL = [
  ["order", "灰阶序", /^灰阶序/],
  ["unbuiltVis", "未建可见性（下限）", /^未建可见性/],
  ["unbuiltCeil", "未建上限", /^未建上限/],
  ["sepUnbuilt", "分离度·未建→空闲", /^分离度·未建/],
  ["sepFreeWarn", "分离度·空闲→预警", /^分离度·空闲→预警/],
  ["sepWarnBusy", "分离度·预警→占用", /^分离度·预警→占用/],
  ["brightest", "占用最亮", /^占用最亮/],
  ["gridPix", "网格线像素实测（soft / 未取证通道）", /^网格线像素实测/],
];
const ACTUAL_CHECKS = baseN.checks.map((c) => c.name);
const selMissing = SEL.filter((s) => !ACTUAL_CHECKS.some((n) => s[2].test(n)));
ok("①b 判据检查集与验收侧对齐（出现新检查名 = 有语义没被断言覆盖，必须显式对齐一次）",
  selMissing.length === 0 && ACTUAL_CHECKS.length === SEL.length,
  selMissing.length ? "验收侧未覆盖: " + selMissing.map((s) => s[1]).join(",")
    : "实际 " + ACTUAL_CHECKS.length + " 条: " + ACTUAL_CHECKS.join(" / "));
const nameOf = (key) => {
  const s = SEL.filter((x) => x[0] === key)[0];
  return ACTUAL_CHECKS.filter((n) => s[2].test(n))[0];
};

/* ---- ①b 「未建上限」的 cap 必须等于我自己推的那个界 ----
   cap = min(空闲 / SEP_MIN, UNBUILT_MAX)。两个输入一个来自色源、一个来自常量，
   都不是「判据算给我的」。detail 里必须把它报出来，否则红了看不出是哪个界起作用。 */
{
  const myCap = Math.min(baseN.contrasts.free / S.SEP_MIN, S.UNBUILT_MAX);
  const c = baseN.checks.filter((x) => /^未建上限/.test(x.name))[0];
  const m = c && /<\s*([\d.]+)/.exec(c.detail || "");
  const got = m ? parseFloat(m[1]) : NaN;
  ok("①b 判据报出的 cap 与我独立推导的 min(空闲/SEP_MIN, 3.0) 一致（差 < 0.01）",
    !!m && Math.abs(got - myCap) < 0.01,
    "我推 " + myCap.toFixed(4) + " / 判据 " + (m ? got : "读不到") + " ｜ detail: " + (c ? c.detail.slice(0, 80) : "无"));
}

/* ============================ ①c 跨文件：GRID_GEOM ↔ CSS ============================ */
/* quadGridOk 只校验 alpha ∈ (0,1)，「钉在 .40/.60」它守不住 ——
   只有把 JS 常量和 CSS 变量逐位比一次，才能抓到「只改了一处 alpha」。 */
for (const [theme, V, bgHex] of [["夜间", V_NIGHT, BG_NIGHT], ["日间", V_DAY, BG_DAY]]) {
  const key = theme === "日间" ? "day" : "night";
  const jsBase = S.GRID_GEOM.base && S.GRID_GEOM.base[key];
  const jsAlpha = S.GRID_GEOM.alpha && S.GRID_GEOM.alpha[key];
  const m = /rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([\d.]+)\s*\)/i.exec(V.grid || "");
  const same = !!m && jsBase === ("rgb(" + m[1] + "," + m[2] + "," + m[3] + ")") &&
    Math.abs(parseFloat(m[4]) - jsAlpha) < 1e-9;
  ok("①c " + theme + "：GRID_GEOM.base/alpha 与 CSS --w-slot-grid 同值（防「只改一处 alpha」）",
    same, "JS base=" + jsBase + " alpha=" + jsAlpha + " ｜ CSS " + V.grid +
    (m ? "（解析 rgb(" + m[1] + "," + m[2] + "," + m[3] + ")/" + m[4] + "）" : "（CSS 解析失败）"));
}
{
  const r = S.quadGridOk(S.GRID_GEOM);
  ok("①c 网格图元契约：quad / 2 三角 / 世界宽 > 0 / 两主题 alpha 在 (0,1)", r.ok, JSON.stringify(r.failed));
  const bad = Object.assign({}, S.GRID_GEOM, { primitive: "LineSegments" });
  const rb = S.quadGridOk(bad);
  ok("①c 注入 primitive=LineSegments → 恰好只「图元是 quad」红（linewidth 被 ANGLE 钳到 1，加粗无效）",
    rb.failed.length === 1 && rb.failed[0] === "图元是 quad", JSON.stringify(rb.failed));
}

/* ============================ ② 阈值两侧钉住 ============================ */
/* 「改坏→必须红」只能证明断言会红，证明不了 θ 是 1.15 还是 1.30。
   补另一侧：刚好合规的样本必须绿。θ 取实现常量（它是产品常量，⓪ 单独核规格），
   所以本段测的是「θ 有没有被从两侧钉住」，不是「θ 该是几」。 */
function closest(theta, anchorHex, bgHex, side) {
  const cAnchor = crOf(anchorHex, bgHex);
  let best = null;
  for (let v = 0; v <= 255; v++) {
    const c = crOf(grayHex(v), bgHex), r = c / cAnchor;
    if (side === "above" ? r > theta : r < theta) {
      if (best === null || (side === "above" ? r < best.r : r > best.r)) best = { hex: grayHex(v), c, r };
    }
  }
  return best;
}
function boundaryPair(label, pick) {
  const bgHex = BG_NIGHT, theta = S.SEP_MIN;
  const up = closest(theta, pick.anchor, bgHex, "above");
  const down = closest(theta, pick.anchor, bgHex, "below");
  ok("② 构造自查（" + label + "）：上侧样本 > θ 且余量 ≤ 0.02（贴不住边是我的问题，不是判据的）",
    !!up && up.r > theta && up.r - theta <= 0.02, up ? up.hex + " → " + up.r.toFixed(4) + " vs θ=" + theta : "无可达灰阶");
  ok("② 构造自查（" + label + "）：下侧样本 < θ 且缺口 ≤ 0.02",
    !!down && down.r < theta && theta - down.r <= 0.02, down ? down.hex + " → " + down.r.toFixed(4) + " vs θ=" + theta : "无可达灰阶");
  if (!up || !down) return;
  const g = judge(pick.make(up.hex), { bg: bgOf("night"), gridContrast: GRID_NIGHT_DERIVED, gridSource: "derived" });
  ok("② " + label + " 比值 " + up.r.toFixed(4) + "（> θ " + theta + "）→「" + nameOf(pick.selKey) + "」必须绿（防 θ 被悄悄调高）",
    g.failed.indexOf(nameOf(pick.selKey)) < 0, fmt(g));
  const b = judge(pick.make(down.hex), { bg: bgOf("night"), gridContrast: GRID_NIGHT_DERIVED, gridSource: "derived" });
  ok("② " + label + " 比值 " + down.r.toFixed(4) + "（< θ " + theta + "）→「" + nameOf(pick.selKey) + "」必须红（防 θ 被悄悄调低）",
    b.failed.indexOf(nameOf(pick.selKey)) >= 0, fmt(b));
}
boundaryPair("空闲→预警", {
  anchor: LEGEND_CSS_N.free, selKey: "sepFreeWarn",
  make: (warnHex) => ({ free: LEGEND_CSS_N.free, warn: warnHex, busy: LEGEND_CSS_N.busy }),
});
boundaryPair("预警→占用", {
  anchor: LEGEND_CSS_N.warn, selKey: "sepWarnBusy",
  make: (busyHex) => ({ free: LEGEND_CSS_N.free, warn: LEGEND_CSS_N.warn, busy: busyHex }),
});

/* ============================ ③ 精准性矩阵 ============================ */
/* 只断言「必须红」会放过「全判红」的实现；只断言「必须绿」会放过「从不红」的实现。
   本段两条都核。入参用语义 key，改名不把精准性带红。
   soft 项（未取证通道）既不算通过也不算失败，排除在两集合之外。 */
function precise(name, legend, measured, mustRedKeys) {
  let r;
  try { r = judge(legend, measured); } catch (e) { return ok(name, false, "判据抛错: " + e.message); }
  const mustRed = mustRedKeys.map(nameOf).filter(Boolean);
  const mustGreen = ACTUAL_CHECKS.filter((n) => mustRed.indexOf(n) < 0 && !/^网格线像素实测/.test(n));
  const redMissed = mustRed.filter((c) => r.failed.indexOf(c) < 0);
  const greenBroken = mustGreen.filter((c) => r.failed.indexOf(c) >= 0);
  ok(name, redMissed.length === 0 && greenBroken.length === 0,
    (redMissed.length ? "漏报 [" + redMissed.join(",") + "] " : "") +
    (greenBroken.length ? "误报 [" + greenBroken.join(",") + "] " : "") +
    (redMissed.length || greenBroken.length ? "| " + fmt(r) : "应红 " + mustRed.length + " / 应绿 " + mustGreen.length));
}
const NN = () => bgOf("night");
const nightL = (o) => Object.assign({}, LEGEND_CSS_N, o);
const nightM = (g) => ({ bg: NN(), gridContrast: g, gridSource: "derived" });

precise("③ 未建实测 3.5：越上限且亮过空闲 → 灰阶序 / 未建上限 / 未建→空闲 三条必须红",
  nightL({}), nightM(3.5), ["order", "unbuiltCeil", "sepUnbuilt"]);
precise("④ 未建实测 1.5：低于可见下限 → 只有「未建可见性」红（灰阶序与分离度应仍成立）",
  nightL({}), nightM(1.5), ["unbuiltVis"]);
/* ⑤ 与 ⑤b 是「未建上限」的两侧。**注意它不是独立守卫**：
   cap = 空闲/SEP_MIN，而「分离度·未建→空闲」判 free/unbuilt ≥ SEP_MIN，
   两者在 cap < UNBUILT_MAX（今天夜 2.69 / 日 2.65 < 3.0）时**恒同真同假**。
   如实按耦合对断言 —— 编一个「只红一条」的用例是做不到的，写宽范围让它变绿更是自欺。 */
precise("⑤ 未建实测 2.75：刚好越出夜间推导界 → 「未建上限」与「分离度·未建→空闲」必须同时红（二者耦合）",
  nightL({}), nightM(2.75), ["unbuiltCeil", "sepUnbuilt"]);
const inside = judge(nightL({}), nightM(2.65));
ok("⑤b 未建实测 2.65：刚好在夜间推导界内侧（" + (baseN.contrasts.free / S.SEP_MIN).toFixed(3) + "）→ 必须一条不红",
  inside.ok, fmt(inside));
/* ⚠ 两侧样本必须**按主题分开**：cap 夜 2.688 / 日 2.645，而 2.65 在日间**已经越界**。
   FV 提醒过这一点，我照做 —— 拿同一对数字套两个主题，日间那条会假红，
   而假红第三次之后没人再看。 */
const dayL = (o) => Object.assign({}, LEGEND_CSS_D, o);
/* ⚠ 这一行我写错过一次：`gridContrast` 里直接把 `g` 漏掉、硬写成 GRID_DAY_DERIVED，
   于是 ⑤c/⑤d 两个样本**都在 2.2215 上跑**。⑤c 靠运气绿，⑤d 报「漏报」
   —— 报告上看起来完全像"判据在日间不判未建上限"，实际是我的构造把样本吃了。
   同一类错今晚第二次（前一次是 compositeOver 传数组丢 alpha）。
   所以：**构造函数的参数必须是"用了"的，不是"写着"的** —— 造完样本先把它回读打印出来。 */
const dayM = (g) => ({ bg: bgOf("day"), gridContrast: g, gridSource: "derived" });
/* 构造自查：把样本**回读**一遍。参数被吞掉的构造，会让断言在一个根本不是它的样本上变绿。 */
ok("⑤ 构造自查：nightM / dayM 真的把样本值传进去了（回读 = 2.75 / 2.70）",
  nightM(2.75).gridContrast === 2.75 && dayM(2.70).gridContrast === 2.70,
  "nightM(2.75)→" + nightM(2.75).gridContrast + " / dayM(2.70)→" + dayM(2.70).gridContrast);
const dayInside = judge(dayL({}), dayM(2.60));
ok("⑤c 未建实测 2.60：在日间推导界内侧（" + (baseD.contrasts.free / S.SEP_MIN).toFixed(3) +
   "）→ 必须一条不红（日间 cap 比夜间低 0.043，同一对样本不能通用）", dayInside.ok, fmt(dayInside));
precise("⑤d 未建实测 2.70：刚好越出日间推导界 → 「未建上限」与「分离度·未建→空闲」必须同时红",
  dayL({}), dayM(2.70), ["unbuiltCeil", "sepUnbuilt"]);
precise("⑥ 预警暗于空闲 → 灰阶序 / 空闲→预警 红（占用最亮应仍成立）",
  nightL({ warn: "#1e293b" }), nightM(GRID_NIGHT_DERIVED), ["order", "sepFreeWarn"]);
precise("⑦ 预警与占用同色 → 只「分离度·预警→占用」红（这一对是全套余量最薄的：日间 1.229）",
  nightL({ warn: LEGEND_CSS_N.busy }), nightM(GRID_NIGHT_DERIVED), ["sepWarnBusy"]);
/* `占用最亮` 无法单点注入：要让它失败，warn 必须比 busy 亮，那时灰阶序也一起红。
   两者耦合，如实按耦合对断言，不伪装成独立守卫。 */
precise("⑧ 预警亮过占用（warn=#ffffff）→ 灰阶序 / 预警→占用 / 占用最亮 三条红（后者与灰阶序耦合）",
  nightL({ warn: "#ffffff" }), nightM(GRID_NIGHT_DERIVED), ["order", "sepWarnBusy", "brightest"]);
precise("⑨ 未建实测缺值(null) → 灰阶序 / 未建可见性 / 未建上限 / 未建→空闲 四条必须红（不许当 skip 放过）",
  nightL({}), nightM(null), ["order", "unbuiltVis", "unbuiltCeil", "sepUnbuilt"]);

/* ============================ ③b gridContrast 的三档来源 ============================ */
/* 这是判据里唯一允许「不知道」的地方，也是最容易被滥用的地方：
   拿公式算个数冒充实测，check 就绿了，而屏幕上一个格口都没画出来。 */
{
  const noSrc = judge(LEGEND_CSS_N, { bg: NN(), gridContrast: GRID_NIGHT_DERIVED });
  ok("③b 未声明来源（gridSource 缺省）→「网格线像素实测」必须进 pending，其余照常判定",
    noSrc.pending.some((n) => /网格线像素实测/.test(n)) && noSrc.ok, fmt(noSrc));

  const der = judge(LEGEND_CSS_N, { bg: NN(), gridContrast: GRID_NIGHT_DERIVED, gridSource: "derived" });
  ok("③b 声明 gridSource=derived → 仍必须在 pending（推导值合法，但不是实测，不许算通过）",
    der.pending.some((n) => /网格线像素实测/.test(n)), fmt(der));

  const fake = judge(LEGEND_CSS_N, { bg: NN(), gridContrast: GRID_NIGHT_DERIVED, gridSource: "formula" });
  ok("③b 非法来源（gridSource=formula）→ 也必须在 pending（口径未约定的来源一律按未取证）",
    fake.pending.some((n) => /网格线像素实测/.test(n)), fmt(fake));

  const pix = judge(LEGEND_CSS_N, { bg: NN(), gridContrast: GRID_NIGHT_DERIVED, gridSource: "pixels" });
  ok("③b 声明 gridSource=pixels → pending 必须清空（真取了证就不该再挂着）",
    pix.pending.length === 0, fmt(pix));

  /* FV 补的第五种，我认：**来源声明不是免罪符**。
     值都没有（null），却声明"来源=derived" —— 这时若因为"来源合法"就转 pending，
     等于用一句声明把"没测"洗成"未取证"。所以：值 null 就必须照常判红，
     pending 与 failed 可以同时存在（没测 + 因此判定失败），这才是诚实状态。 */
  const nullDerived = judge(LEGEND_CSS_N, { bg: NN(), gridContrast: null, gridSource: "derived" });
  ok("③b gridContrast=null 且声明 derived → 必须仍判红 4 条（来源声明不能把「没测」洗成「未取证」）",
    !nullDerived.ok && nullDerived.failed.length === 4 &&
    nullDerived.pending.some((n) => /网格线像素实测/.test(n)),
    fmt(nullDerived));

  ok("③b soft 项永远不进 failed（「未取证」与「失败」是两件事，混了就会把没测的说成坏了）",
    [noSrc, der, fake, pix].every((r) => r.failed.every((n) => !/网格线像素实测/.test(n))),
    [noSrc, der, fake, pix].map((r) => r.failed.length).join("/") + " 条 failed 中无 soft 项");
}

/* ============================ ⑩ 形态不变式（与颜色数值无关，单独一个函数） ============================ */
{
  const good = {
    unbuiltHasFill: false, unbuiltHasStroke: false,
    freeHasFill: true, freeHasStroke: true,
    lockedHasOwnColor: false, legendRows: { color: 4, hatch: 1 },
  };
  const r0 = S.shapeInvariantOk(good);
  ok("⑩ 形态基线（未建无填充无描边 / 空闲有填充有描边 / 锁定无独立色档 / 图例 4 色片+1 纹理样片）通过",
    r0.ok, JSON.stringify(r0.failed));
  const cases = [
    ["unbuiltHasFill", true, "未建无填充"],
    ["unbuiltHasStroke", true, "未建无描边"],
    ["freeHasFill", false, "空闲有填充"],
    ["freeHasStroke", false, "空闲有描边"],
    ["lockedHasOwnColor", true, "锁定是纹理层不是色档"],
  ];
  for (const [k, v, expect] of cases) {
    const s = Object.assign({}, good); s[k] = v;
    const r = S.shapeInvariantOk(s);
    ok("⑩ 形态单点注入 " + k + "=" + v + " → 恰好只「" + expect + "」红",
      r.failed.length === 1 && r.failed[0] === expect, JSON.stringify(r.failed));
  }
  const fewer = Object.assign({}, good, { legendRows: { color: 3, hatch: 1 } });
  ok("⑩ 图例色片变 3 片 →「图例仍是 5 行」必须红（防「少一档没人发现」）",
    S.shapeInvariantOk(fewer).failed.indexOf("图例仍是 5 行 = 4 色片 + 1 纹理样片") >= 0,
    JSON.stringify(S.shapeInvariantOk(fewer).failed));
  const noHatch = Object.assign({}, good, { legendRows: { color: 4, hatch: 0 } });
  ok("⑩ 纹理样片被删（hatch=0）→ 必须红（锁定靠它可见，删了等于取消这一档）",
    S.shapeInvariantOk(noHatch).failed.indexOf("图例仍是 5 行 = 4 色片 + 1 纹理样片") >= 0,
    JSON.stringify(S.shapeInvariantOk(noHatch).failed));
}

/* ============================ ⑩b 斜纹压在填充上（全部 [待确认]） ============================ */
/* 为什么不能算「斜纹对底色」：斜纹画在填充之上，底色早被填充盖住 ——
   拿底色当参照会算出一个屏幕上根本不存在的对比度。

   ⚠ 卡点在这 1 小时内**换过一次性质，但没换数量**：
     之前：全库 `locked` 库位 0 条 → **缺样本**，无从验证。
     现在：有 2 条真实 locked 样本（seed，我自己查库核过：id=66 `(4,1,1,1)`、id=67 `(4,1,2,1)`，
           一条零库存、一条有货 200）→ **有样本，缺渲染与像素实测**。
     格口层仍是 0 实例、`setSlotStates().applied` 恒 0，所以这 2 条样本**没穿过斜纹**。
   两句话不一样：「缺样本」等人给数据，「缺渲染」等实现填层。**计数不变，性质变了。**
   所以这 6 条即使全绿也只证明「不变式成立」，不证明「这一档在真机上看得见」。
   报告里这 6 条一律进「未取证」，不计入通过。

   另：这 2 条样本可能落在**不同填充档**上（锁定+零库存 → free 底；锁定+有货 → busy 底），
   只测一条就下结论会错 —— 这正是下面三条充分条件里第 3 条存在的原因。 */
{
  /* 色源缺 hatch 时不许崩：崩掉会把上面已经跑完的 FAIL 一起吞掉（实测过一次）。
     这里显式转成「按失败报，不当通过」—— 缺一个颜色和这个颜色不达标是两件事，
     但对「这一档能不能画」是同一个结论。 */
  const hatchOf = (themeName, V, legend) => {
    const name = "⑩b " + themeName + "斜纹压 free/warn/busy 三档，全部 ≥ SEP_MIN（[待确认]：有样本但格口层 0 实例）";
    if (!/^rgba?\(/i.test(V.hatch || "")) {
      return ok(name, false, "色源缺 --w-slot-hatch（① 已单独报），本块无法验 —— 按失败报，不当通过");
    }
    const r = S.hatchOverFillOk(V.hatch, legend);
    return ok(name, r.ok, (r.checks || []).map((c) => c.detail).filter(Boolean).join(" ｜ "));
  };
  hatchOf("夜间", V_NIGHT, LEGEND_CSS_N);
  hatchOf("日间", V_DAY, LEGEND_CSS_D);
  ok("⑩b 斜纹检查覆盖 fill 档位 = free/warn/busy，且**不含 unbuilt**（未建无记录 → locked 恒 false）",
    JSON.stringify(S.HATCH.fills) === JSON.stringify(["free", "warn", "busy"]), "HATCH.fills=" + JSON.stringify(S.HATCH.fills));
  /* 这条守的是「别把 pending 改成 confirmed 交差」。改它的**充分条件**现在是三条同时成立，
     缺一条就还是 pending（实现方已把这三条写进注释，我把它固化成断言文案，
     免得下次有人只满足其中一条就宣布"验过了"）。 */
  ok("⑩b HATCH.status 仍是 pending —— 改 confirmed 要三条同时成立：" +
    "① 格口层有实例且 applied>0 ② 至少 1 条真实 locked 库位**渲染后**的像素实测（非合成值）" +
    " ③ 那条库位的 qty 与 state 一起写进报告（两条样本可能落在不同填充档）",
    S.HATCH.status === "pending", "status=" + S.HATCH.status);

  /* 变异自证 1：斜纹与被压填充同色 → 三条必须全红 */
  const m1 = S.hatchOverFillOk(V_NIGHT.free, { free: V_NIGHT.free, warn: V_NIGHT.free, busy: V_NIGHT.free });
  ok("⑩b 变异：斜纹取与被压填充同色 → 恰 3 条全红（证明这组断言不是永远绿的）",
    m1.failed.length === 3, JSON.stringify(m1.failed));
  /* 变异自证 2：斜纹全透明 → 合成后等于填充本身，对比度 = 1 → 也必须全红 */
  const m2 = S.hatchOverFillOk("rgba(0,0,0,0)", LEGEND_CSS_N);
  ok("⑩b 变异：斜纹 alpha=0（等于没画）→ 必须全红（这条守住「斜纹存在」本身）",
    m2.failed.length === 3, JSON.stringify(m2.failed));
}

/* ============================ ⑪ 双主题：先证明「主题真的切了」 ============================ */
{
  const pair = {
    night: { legend: LEGEND_CSS_N, bg: BG_NIGHT, gridContrast: GRID_NIGHT_DERIVED, gridSource: "derived" },
    day: { legend: LEGEND_CSS_D, bg: BG_DAY, gridContrast: GRID_DAY_DERIVED, gridSource: "derived" },
  };
  const tp = S.themePairInvariant(pair);
  ok("⑪ 双主题基线：色源真实两套 → 全部守卫通过", tp.ok, JSON.stringify(tp.failed));
  ok("⑪ 双主题基线：夜/日各自的全序都真的跑过（不是同一套跑两遍）",
    !!tp.night && !!tp.day && tp.night.contrasts.free !== tp.day.contrasts.free,
    "夜 free=" + (tp.night && tp.night.contrasts.free.toFixed(3)) + " / 日 free=" + (tp.day && tp.day.contrasts.free.toFixed(3)));
  const sameBg = { night: pair.night, day: Object.assign({}, pair.day, { bg: BG_NIGHT }) };
  ok("⑪ 注入「两套同底色」→「主题真的切了·底色」必须红",
    S.themePairInvariant(sameBg).failed.indexOf("主题真的切了·底色") >= 0,
    JSON.stringify(S.themePairInvariant(sameBg).failed));
  const sameFree = { night: pair.night, day: Object.assign({}, pair.day, { legend: Object.assign({}, LEGEND_CSS_D, { free: LEGEND_CSS_N.free }) }) };
  ok("⑪ 注入「只切背景没切空闲色」→「主题真的切了·空闲色」必须红",
    S.themePairInvariant(sameFree).failed.indexOf("主题真的切了·空闲色") >= 0,
    JSON.stringify(S.themePairInvariant(sameFree).failed));
}

/* ============================ ⑫ 纯度 ============================ */
{
  const legend = nightL({}), measured = nightM(GRID_NIGHT_DERIVED);
  const before = JSON.stringify(legend) + JSON.stringify(measured);
  try { judge(legend, measured); } catch (e) { /* 抛不抛都不影响这条 */ }
  ok("⑫ 判据不修改传入的 legend / measured（纯函数；后处理会让缺陷永久隐身）",
    JSON.stringify(legend) + JSON.stringify(measured) === before, "入参未被修改");
}

/* ============================ ⑬ legendFromCSS（缺变量必须拒绝画，不许给默认色） ============================ */
{
  const real = {};
  for (const k of ["free", "busy", "warn", "grid", "free-edge", "hatch"]) real["--w-slot-" + k] = V_NIGHT[k];
  const fakeStyle = { getPropertyValue: (k) => (k in real ? real[k] : "") };
  const got = S.legendFromCSS(fakeStyle);
  ok("⑬ 传入完整 style（从真实 CSS 解析出的 6 个值）→ ok=true 且 missing 为空",
    !!got && got.ok === true && got.missing.length === 0, got ? "missing=" + JSON.stringify(got.missing) : "返回 null");

  const partial = Object.assign({}, real); delete partial["--w-slot-hatch"];
  const pStyle = { getPropertyValue: (k) => (k in partial ? partial[k] : "") };
  const gp = S.legendFromCSS(pStyle);
  ok("⑬ 少一个变量（缺 --w-slot-hatch）→ ok=false 且 missing 里点出名字（缺色必须拒绝画）",
    !!gp && gp.ok === false && gp.missing.indexOf("--w-slot-hatch") >= 0,
    gp ? "ok=" + gp.ok + " missing=" + JSON.stringify(gp.missing) : "返回 null");
  ok("⑬ 缺的那个值是 null，不是任何默认色（给默认色 = 用错误颜色画完再报绿）",
    !!gp && gp.hatch === null, gp ? "hatch=" + JSON.stringify(gp.hatch) : "返回 null");
  ok("⑬ 非法入参（没有 getPropertyValue）→ 返回 null，不抛错也不猜",
    S.legendFromCSS({}) === null && S.legendFromCSS(null) === null, "{} → null, null → null");
}

/* ============================ ⑭ 六对分离度：断言「怎么算出来的」，输出「是多少」 ============================
   ⚠ 这一段我改过一次形态，改的原因值得留着：

   上一版我把「最紧的一对是日间 预警↔占用」写成了**值断言**。team-lead 和 PM 都驳了，
   理由一致 —— 这条会在**世界变好**时红：谁把某对拉开到 1.6、最紧换了位，六对全合规、
   最薄余量从 6.8% 升到 23%，而这条断言红。然后它一定会被人改成恒绿。
   （本轮已经用 `#03608f` 实测出这个过程：六对 1.369/1.466/1.415 全 ≥1.15，旧断言红。）

   > **一条会因为「世界变好」而变红的断言，最终一定会被人改成恒绿。**
   > **断言管边界，输出管观察。把观察写成断言，等于用红灯代替眼睛。**

   所以现在拆成三层：
     · **硬断言**：六对各自 ≥ SEP_MIN（边界）；
     · **硬断言（机制）**：报出来的「最紧对」必须由六对**实时算出**——用两条独立推导
       （reduce-argmin 与 sort-取首）核对，且名字必须是六对之一。它守的是
       「报告里那句话不能是抄来的」，**永远不会因色板改进而红**；
     · **输出**：六对 + 各余量 + 最紧是谁，每次全量打印；与基线位置不同只打 ⚠，不判红。
   一句话：**断言「这个数是怎么来的」，输出「这个数是多少」。** */
{
  const nRatios = [
    baseN.contrasts.free / baseN.contrasts.unbuilt,
    baseN.contrasts.warn / baseN.contrasts.free,
    baseN.contrasts.busy / baseN.contrasts.warn,
  ];
  const dRatios = [
    baseD.contrasts.free / baseD.contrasts.unbuilt,
    baseD.contrasts.warn / baseD.contrasts.free,
    baseD.contrasts.busy / baseD.contrasts.warn,
  ];
  const names = ["未建→空闲", "空闲→预警", "预警→占用"];
  const six = nRatios.map((r, i) => ["夜 " + names[i], r]).concat(dRatios.map((r, i) => ["日 " + names[i], r]));
  const LEGAL = names.map((n) => "夜 " + n).concat(names.map((n) => "日 " + n));

  /* 边界：六对各自 ≥ SEP_MIN。这是本段唯一的「好坏」判据。 */
  const below = six.filter(([, v]) => v < S.SEP_MIN).map(([k, v]) => k + "=" + v.toFixed(4));
  ok("⑭ 六对相邻分离度全部 ≥ SEP_MIN（" + S.SEP_MIN + "）—— 这是本段唯一的边界判据",
    six.length === 6 && below.length === 0,
    "六对凑出 " + six.length + " 对" + (six.length !== 6 ? "（分母不对 → 下面这些数不代表达标）" : "") + " ｜ " +
    (below.length ? "低于阈值: " + below.join(",") : six.map(([k, v]) => k + " " + v.toFixed(3)).join(" / ")));

  /* 机制：最紧对由六对实时算出，两条独立推导必须一致。
     ⚠ 最后一个子句 `byReduce === bySort` 是**对象同一性**，不是值相等 ——
       我第一版只比了「名字相同 + 值差 < 1e-12」，变异自证时发现它挡不住一种抄法：
       把值抄成全精度常量，名字相同、值也相同，两条比较**全过**。
       「写死常量红」这条之所以成立，靠的必须是"它是不是从 six 里走出去的那个对象"，
       而不是"它的值碰巧对不对"。值相等是事实，同一性是结构。 */
  const byReduce = six.reduce((a, b) => (b[1] < a[1] ? b : a));
  const bySort = six.slice().sort((a, b) => a[1] - b[1])[0];
  ok("⑭ 最紧对被实时算出且两种独立推导一致（reduce-argmin vs sort-首），不是硬编码常量",
    byReduce[0] === bySort[0] && Math.abs(byReduce[1] - bySort[1]) < 1e-12 && byReduce === bySort,
    "reduce → " + byReduce[0] + " " + byReduce[1].toFixed(4) + " / sort → " + bySort[0] + " " + bySort[1].toFixed(4) +
    " / 同一对象=" + (byReduce === bySort));
  ok("⑭ 最紧对的名字是六个基线名之一（防拼写错让下面的「重心位移」提示永远在响）",
    LEGAL.indexOf(byReduce[0]) >= 0, byReduce[0] + " ∈ 六对之一");

  /* 输出：全量打印，不挑着打。 */
  const sorted = six.slice().sort((a, b) => a[1] - b[1]);
  hint("六对分离度（每次全打，不挑着打）与余量：" +
    sorted.map(([k, v]) => k + "=" + v.toFixed(4) + "（余量 " + ((v / S.SEP_MIN - 1) * 100).toFixed(1) + "%）").join(" ｜ "));
  hint("当前最紧：" + byReduce[0] + " = " + byReduce[1].toFixed(4) + "，距 " + S.SEP_MIN + " 线 " +
    (byReduce[1] - S.SEP_MIN).toFixed(4) + "（余量 " + ((byReduce[1] / S.SEP_MIN - 1) * 100).toFixed(1) + "%）");

  /* 重心位移：只提示，不判红。基线只是「上次记的是哪一对」，供比对，不是要求。 */
  const BASELINE_TIGHTEST = "日 预警→占用";
  if (byReduce[0] !== BASELINE_TIGHTEST) {
    hint("⚠ 重心位移：最紧一对已变为「" + byReduce[0] + "」（基线「" + BASELINE_TIGHTEST +
      "」）—— **不判红**：色板改进导致换位是好事，报告里的「最紧」必须跟着改，但测试不该红。" +
      "若这次换位是因为某对被压窄了，那是另一回事，看上面六对余量。");
  }

  /* 14b. 「未建→空闲」这一对是「线 vs 面」，与另两对的「面 vs 面」不是同一个尺度。 */
  note("「未建→空闲」是**网格线 vs 填充**，不是「填充 vs 填充」：PM #3 说的「四个实心档」按实现是 " +
    "4 个填充档，其中未建无填充。所以这一对的分离度**不能与另两对直接比大小**，措辞应改。");

  /* 14c. 未建上限的两个界：定位措辞按 team-lead/PM 裁定 ——
     不是「两条独立守卫」，而是「一条生效约束 + 一条未生效兜底，今天两者等价」。 */
  const capDerived = baseN.contrasts.free / S.SEP_MIN;
  note("「未建上限」= min(空闲/SEP_MIN, " + S.UNBUILT_MAX + ")：今日推导界 夜 " + capDerived.toFixed(3) +
    " / 日 " + (baseD.contrasts.free / S.SEP_MIN).toFixed(3) + "，都小于语义界 " + S.UNBUILT_MAX +
    "。定位：**一条生效约束（分离度·未建→空闲）+ 一条未生效兜底（未建上限的 3.0），今天两者等价**" +
    "（因为 unbuilt > 空闲/SEP_MIN ⟺ 空闲/unbuilt < SEP_MIN）。" +
    "UNBUILT_MAX 标为「当前不可达的兜底，空闲对比度 > " + (S.SEP_MIN * S.UNBUILT_MAX).toFixed(2) +
    " 时开始生效」。存活性证明「空闲 3.934 + 网格 3.05 → 只红未建上限」是**人工构造**，" +
    "它证明「若可达则能独立起作用」，**不证明它被真实数据触发过** —— 两句话不许混说。");

  /* 14d. 分离度是「对比度之比」，不是明度差、不是 ΔE。 */
  note("分离度 = 两档**对比度之比**（非明度差、非 ΔE）。建议 PM 在 #3 里写死这句，" +
    "否则下一个人按差值实现 —— 而差值实现在「日间两档明度只差 0.06」的地方结论完全相反。");
}

/* ============================ ⑯ 附：几何口径（不属于色板层，单列计数）============================
   为什么放进色板套件：规格 R16/R17 要求「差额 124 必须拆成 56 + 68」，而这条只能拿几何数核。
   它跟配色无关，但它**照样是一个会被写成错数的口径**（本项目已经错过一次：27076−32 连错两处）。

   单列的意义：**不许用色板层的绿去替几何层的绿。** 两层的分母、来源、可证伪方式都不同。 */
{
  let AP = null;
  try { AP = require("./js/asrs_params.js"); } catch (e) { AP = null; }
  if (!AP || typeof AP.slotGrid !== "function") {
    note("[未取证] asrs_params.js 取不到（或没有 slotGrid）→ ⑯ 这一段的断言**一条都没跑**，" +
      "不许当成通过；也不许说「色板全绿所以几何没问题」。");
  } else {
    const A = AP.slotGrid("A"), B = AP.slotGrid("B"), M = AP.slotGrid("四向");

    /* keys[] 已交付（team-lead 22:44 通知），原来那条「钉住的已知缺口」可以解钉了。 */
    /* ⚠ 2026-10-22（实现方提醒，我回头审的）**空集合的 every() 恒为 true**：
       new Set([]).size === [].length 是 0 === 0 → 这条会变成「没有键所以没有重复键」。
       下面把 g.keys.length > 0 写进条件里 —— 不靠外面那条 keys.length === cells 兜，
       因为靠外部关联兜住的守卫，读到的人不知道它其实依赖外部那一条。 */
    const uniqOk = [A, B, M].every((g) => g.keys.length > 0 && new Set(g.keys).size === g.keys.length);
    ok("⑯ keys.length 恒等于几何格口数，且键本身不重复（A/B/四向三个库）",
      uniqOk && A.keys.length === A.cells && B.keys.length === B.cells && M.keys.length === M.cells,
      "A " + A.keys.length + "/" + A.cells + " ｜ B " + B.keys.length + "/" + B.cells +
      " ｜ 四向 " + M.keys.length + "/" + M.cells);

    /* ⚠ 口径规矩（team-lead 23:5x）：断言里出现数字之前先问一句
         **它失败时是「东西坏了」还是「东西变了」？** 答「变了」的不许写字面量。
       ⚠⚠ **这条规矩原来在这里被误用过，2026-11-01 更正，过程留着当教材：**
         当时把 1768 / 704 / 24480 判成"不随库位数据变 → 可以留字面量"。
         但"不随**库位数据**变"和"不随**库定义**变"是两件事 ——
         真正该问的是：**这个数会不会因为一次与缺陷无关的业务变更而变？**
         会。`b7d5ca7` 把层数按行业实际改成 5/5/12，三个字面量当天全部作废
         （1768/704/24480 → 520/320/6528），而**没有一行代码坏掉**。
         所以规矩补一句：**"常量派生"只说明它可复算，不说明它稳定。**
       结论：下面只留**关系式**（cells === 四维乘积），不留字面量 —— 关系断了才是真缺陷。 */
    const dimOk = [["A", A], ["B", B], ["四向", M]].map(([n, g]) => {
      const prod = g.cols * g.levels * g.rows * g.depths;
      return { n: n, cells: g.cells, prod: prod, ok: g.cells === prod && g.keys.length === prod };
    });
    ok("⑯ 每个库的格口数 === cols×levels×rows×depths（关系式；这条断了才是真缺陷）",
      dimOk.length === 3 && dimOk.every((x) => x.ok),
      dimOk.map((x) => x.n + " " + x.cells + "=" + x.cells + " vs 乘积 " + x.prod).join(" ｜ "));

    /* ---- 原来这里有 4 条断言：三库合计 26,952 / 差额 delta=124 / 半列 68 / 半列推不出 124。
       **2026-11-01 全部删除**，理由如下（逐条说清"为什么是删不是改"，因为删测试最可疑）：
       --------------------------------------------------------------------------
       ① **它们断言的数字已经全部作废，不是"算错了"**：
          · `b7d5ca7` 层数 17/22/45 → 5/5/12 ⇒ 26,952 变 **7,368**、1768/704/24480 变 520/320/6528；
          · `404203a`（team-lead 裁决）把三座库标称**清成 null** ⇒ 124 / 56 / 68 这一整条
            "标称 − 几何 = 两笔差额"的故事线**今天没有真值**（实测 A 的 delta = 520 − 520 = **0**）。
          换句话说：这三条不是"红了要去修"，是**它们描述的那个库已经不存在了**。
       ② **为什么不能改成新数（7,368 / delta 0）**：
          · 断 `cellsSum === 7368` 是同义反复 —— 520+320+6528 就是三个库定义直接相加，
            断了只能说明库定义改了，而那**恰恰是允许发生的业务变更**（判据：失败时答"东西变了"的不许写字面量）；
          · 断 `delta === 0` 更糟：delta 恒等于 `nominal − cells`，而 `ASRS_LIBRARIES[].slots`
            现在是几何的副本（520/320/6528），所以 delta 恒为 0 —— 这条**永远绿**，
            而它守的"标称 ≠ 几何"这件事恰恰**已经不成立了**（那正是 404203a 在纠的缺陷）。
            在这种状态下断 delta=0 = 把一个未修的缺陷写成规范。
       ③ **为什么放在这个文件里本身就是错的**：这个文件叫 `rack_color_invariants`，
          而这一段自己在文件头写着「不属于色板层」「跟配色无关」。
          几何口径的唯一归属是 `asrs_params.js` + `static/js/ws_slots.test.js`
          （那边已按**关系式**覆盖：三库 cells 合计 === Σ cols×levels×rows×depths，
           且逐库的 keys 全量比对 `indexToSlot`）。
          **同一件事维护两份，一定会漂 —— 本次就是实证：它红了，而没人知道（这个文件当时不在门禁里）。**
       ④ **谁来接手**：几何口径 → `static/js/ws_slots.test.js`（已在 check.sh 里，每次门禁都跑）；
          "标称 ≠ 几何、差额要拆两笔"这条业务口径 → **等人给真标称数**
          （`404203a` 说得很清楚："今天没有任何可信标称数，正确值是 null"）。
          **不要**在新内核的说明行重写时拿 7,368 硬套那三句话 —— 那只是把旧故事换个数字讲。
       --------------------------------------------------------------------------
       保留的三条都**不含任何格口数字面量**（见下）：关系式 2 条 + 入参行为 2 条。 */

    /* 两条入参路径必须给同一组数 —— 否则调用方换个写法就换了一套格口。 */
    const byObj = AP.slotGrid(AP.asrsLib("A"));
    ok("⑯ 入参两条路径（字符串 'A' vs 库对象）给出同一组数（否则换个写法就换了套格口）",
      byObj.cells === A.cells && byObj.keys.length === A.keys.length && byObj.nominal === A.nominal,
      "字符串 " + A.cells + " / 对象 " + byObj.cells);

    /* 参数校验：找不到的标识必须抛错并**列出可用标识**，不许静默返回空网格。 */
    let badMsg = "";
    try { AP.slotGrid("ZZZ"); } catch (e) { badMsg = (e && e.message) || ""; }
    ok("⑯ 未知库标识抛错且列出可用标识（静默返回空网格 = 调用方拿到一张空图还以为是数据问题）",
      /找不到库/.test(badMsg) && /A\(/.test(badMsg), badMsg ? badMsg.slice(0, 120) : "没抛错");

    /* ⚠ 这里原来留着一条 `note`，说 `slotGrid({name:…})` "不解析、不抛错，直接返回 cells=0"，
       并把它标成"陷阱"。**2026-11-01 删除这条 note**，因为那个缺陷已经修掉了（实测现在抛错）：

         slotGrid(堆垛机库 · 货架A)：缺 cols / levels / rows / depths（或为 0）。
         入参给的是 一个对象 —— 传对象时必须带上 cols/levels/rows/depths…

       为什么"修好了就把记录删掉"而不是留着当历史：
         **一条说"这里有陷阱"的注释，会让人按已修的行为去写绕行代码** ——
         它的危害方向和"死测试"是同一个（看起来在提醒你，实际在骗你）。
       这条行为的守卫现在在 `static/js/ws_slots.test.js`：
         `ok("slotGrid({name}) → 抛错（入参形状不完整；不返回 cells=0 的空网格）", …)`
       翻法也照那边注释里写的做了：从"钉住已知缺陷"翻成"钉住正确行为"。 */
  }
}

/* ============================ ⑮ [未取证] / [待数据]：两栏，都不进通过数 ============================
   **为什么必须单列**：「这一层记着它没验」和「报告上说它没验」是两件事。
   上一轮我在代码里记了 8 类、报告上只写了 1 项 —— 中间那 7 类等于没记账。

   **为什么分成两栏**（team-lead 的判据，我照抄不改写）：
     · `未覆盖`：**验不了** —— 归验证方，等通道或样本。多跑一次、多开一个通道就可能变绿。
     · `待数据`：**没法验** —— 归客户/现场，必须有人提供事实。再跑一万次也不会变。
   混成一栏的后果：「等客户确认」和「我还没跑」会被同一个进度条表示，看起来一样。
   （第三类：**缺口**，比如 `library` 回填。它只因为"加了字段/改了代码"而消失，不因为验证而消失。
     我在附录里单说，不混进这两栏。）

   ⚠ 汇总只回答一个问题：**现在还有几项验不了。** 已清的留在正文当记录、不进汇总。
     一个"早就清了但还挂在总数里"的项，会让整个计数失去意义。 */
UV_ITEMS = [
  {
    item: "scene.background 的取值来源",
    why: "本套件是纯函数 + Node，**调不到 `window.*`**。这个值有代码入口（`window.WsTwin3D.debug().bg`，" +
      "落点 `ws_twin3d.js:1132`；源值在 `:68` `PALETTE.dark.bg=0x0b1220` / `:80` `PALETTE.light.bg=0xf3f6fb`），" +
      "但入口在浏览器里。所以本文件只能按代码快照写，证据等级给不了 [可重放]。",
    channel: "浏览器段可清 → 可升级成 [可重放]",
    how: "在 `/app/#wms_screen` 读 `WsTwin3D.debug().bg`，切主题再读一次；夜 `0b1220` / 日 `f3f6fb` 都必须对上。" +
      "**对不上不许改断言迁就代码 —— 那是缺陷。**",
    /* 已清：写进数据里，而不是靠我在报告里记得提一句。
       「某一层记着它没验」和「报告上说它没验」是两件事，反过来也一样。 */
    cleared: "已清（2026-10-21 23:2x，`acceptance_rack_debug_contract.js` ③ 四条）：浅色 `f3f6fb` / 暗色 `0b1220` 实测对上，" +
      "且两者都与 `--w-bg`(面板底) / `--w-stage`(舞台底) 不同 → 升 [可重放]。本文件仍不把它算进通过数：**那一层我没有通道。**",
  },
  {
    item: "网格线对比度的**像素实测**（`gridSource: \"pixels\"`）",
    why: "本文件全部走 derived（我用 base+alpha 自己合成）。像素档要么有 readPixels 取样点、要么有探针给出的实测值，" +
      "两者现在都没有。注意它**不是**「没测」——是「测的是合成值，不是屏幕值」，两句话结论不同。" +
      "**卡点已换过两次，现在是第三个，且与前两个都不同**：① 曾以为缺通道；② 曾以为要等光照修复 —— " +
      "光照那条已消解（`LIGHT_CAL = 3.40` 已落地 `ws_twin3d.js:174`，实测地面渲成声明色、**0/255 零差**，" +
      "『等修复再测』的说法作废）；③ **现在真正的卡点是：要测的那个东西还没被画出来** —— " +
      "格口层 `objects=0`、`capacity=0`、`setSlotStates().applied` 恒 0，**画面上根本没有格口网格线**。" +
      "没有对象，取样点取到的是地面或背景，测出来的不是网格线。",
    channel: "**不是通道问题，是对象不存在** —— 等格口层填充（与「锁定斜纹观感」同一个卡点，但两件事）",
    how: "取样法已校准好（`acceptance_rack_debug_contract.js` ⑨，≥4 点 + `elementFromPoint` 命中 canvas + " +
      "扣掉半透明浮层，实测与声明色 0 差）。格口层有实例那天，把取样点从「地面/背景」换到「格口网格线」即可，" +
      "方法与基线都已就位。",
  },
  {
    item: "锁定斜纹的**真实观感**",
    why: "**卡点换了性质，没换数量。** 之前是缺样本（`locked` 0 条），现在有 2 条真实 locked 样本" +
      "（我自己查库核过：id=66 `(4,1,1,1)` 零库存、id=67 `(4,1,2,1)` 有货 200，`status='locked'`）→ " +
      "**有样本、缺渲染与像素实测**：格口层 0 实例、`applied` 恒 0，这 2 条样本没穿过斜纹。" +
      "⑩b 的 6 条即使全绿也只证明「不变式成立」。`HATCH.status` 因此必须停在 pending：**不变式通过 ≠ 这一档验过。**",
    channel: "**不是通道问题** —— 缺的是实现（格口层实例）+ 像素实测，两样都在别人手里",
    how: "改 confirmed 要三条同时成立：① 格口层有实例且 `applied>0`；② 至少 1 条真实 locked 库位**渲染后**的像素实测" +
      "（非合成值）；③ 那条库位的 `qty` 与 `state` 一起写进报告 —— 两条样本可能落在不同填充档（零库存→free 底 / 有货→busy 底），" +
      "只测一条就下结论会错。",
  },
];

/* 待数据：不是我还没跑，是**没人能跑** —— 必须有人提供事实。 */
const DATA_ITEMS = [
  {
    item: "`wms_location.library` 回填（立库 7 条全为空串 `''`）",
    why: "migration 0020 已应用（列存在），但 7 条有坐标的立库库位 `library` 全是 `''`（sentinel，不是 NULL —— 这点是对的，" +
      "NULL 会让唯一约束失效）。库归属是**物理事实**（哪台堆垛机服务哪几排），不是能从坐标推的：三库坐标空间重叠，" +
      "`(1,1,1,1)` 在 A / B / 四向都合法。",
    owner: "客户 / 现场（要图纸）+ 后端回填",
    effect: "跨库唯一约束因此**实际退化为仓库内五元组唯一**；`buildClassSets` 收到这 7 条会抛错、`splitRecords` 全是 unresolved。",
  },
];

UV_ITEMS.forEach((u, i) => {
  out.push("[未取证 " + (i + 1) + "/" + UV_ITEMS.length + "·#62] " + u.item);
  out.push("        为什么验不了：" + u.why);
  out.push("        哪个通道能清：" + u.channel);
  out.push("        怎么清：" + u.how);
  if (u.cleared) out.push("        状态：" + u.cleared + "（**不进汇总**）");
});
DATA_ITEMS.forEach((d, i) => {
  out.push("[待数据 " + (i + 1) + "/" + DATA_ITEMS.length + "] " + d.item);
  out.push("        为什么没法验：" + d.why);
  out.push("        归谁：" + d.owner);
  out.push("        影响面：" + d.effect);
});

const UV_LEFT = UV_ITEMS.filter((u) => !u.cleared).length;
DATA_N = DATA_ITEMS.length;
out.push("[未取证·现状] 「验不了」现存 **" + UV_LEFT + " 项**（历史记录 " + UV_ITEMS.length +
  " 项中已清 " + (UV_ITEMS.length - UV_LEFT) + " 项）｜「没法验」待数据 **" + DATA_ITEMS.length + " 项**。" +
  "两栏不合并：前者会因为多开一个通道而变绿，后者再跑一万次也不会。");

/* ---- 不在这两栏里、但同样不许当成通过的两类（属于别人的层，不是我的层） ----
   写在这里的原因：它们最容易被「我这层全绿」顺手带过去。 */
note("（不计入两栏 ①）**「色板是否真的接上了渲染」的答复在 B 套件，不在这里**：本文件只证明**色源文件**通过不变式，" +
  "不证明某个 mesh 真的用上了这几个变量。`debug()` 暴露的 `steel/beam/stacker/conveyor/led/ground/fogColor` " +
  "是**场景设备**材质，不是格口色 —— 所以本文件到不了「屏幕上是这个色」。" +
  "⚠ 这里原来写着「格口层 `applied` 恒为 0（层里没有实例）」，**这句是错的，已撤**：" +
  "`applied=0` 的成因是「传了空 map」，`capacity=442` 说明实例一直在位；" +
  "`acceptance_rack_debug_contract.js` + `_qa_slot_render_isolate.js` 已给出像素证据（真跳变后 23295 px、色值 3,105,161 = 日间 busy 声明色）。" +
  "**别把那条证据记到本文件头上**：本文件一个像素都没量。");
note("（不计入两栏 ②）**9×9px 投影断言、遮挡率断言不在纯函数层**：它们要相机矩阵与实际投影，" +
  "归属 fv-rackscene 的 `visibilityPlan` / 截图通道。本文件不含，**不要当成已验，也不要用本文件的结果替它**。");

/* ---------------- 附录：口径与留档（不是未取证项，不进任何计数） ---------------- */

/* R16/R17：差额 124 是**两笔**，不是一笔。 */
note("**差额 124 = 56 + 68，不许写成一个数**（规格 R16/R17）：" +
  "`56 = 1892 − 1836`（端头位/拣选位/异常位，**点货口径，任何几何算式都推不出来**，" +
  "出处 `mdm/models.py:939`，且那里的旧注释把两笔合成一笔「差 56 是因为 13.5 列」——数字对、成因错，已派更正）；" +
  "`68 = 1836 − 1768`（半列，**可算**：0.5 × 17 层 × 4 排 × 2 深）。" +
  "**只写 124 不拆 = 无法判定**：你没法说清哪一半能被几何推翻、哪一半只能去点货。");

/* ⚠ 下面这几段是本文件唯一会随**数据**变的地方。规矩（team-lead 2026-10-21 23:5x 立的）：
     **这条断言/这句话失败时，是「东西坏了」还是「东西变了」？答「变了」的，不许写字面量。**
   数据 1 小时内就变过一次（已建 5→7，seed 加了 2 条 locked 样本），所以下面一律写**关系**，
   数只作为「截至某时刻的单点观测」附在后面 —— 谁拿它当断言，明天就得再改一次。 */

/* PM R14 第 2 条：分母必须带范围后缀。 */
note("**分母必须带范围后缀**（PM R14 第 2 条）：`全厂 N`（KPI/环）与 `立库 M`（三维视图）是两个界面元素的分母，" +
  "都对，但**不许互相代用**；N、M 都随库位数据变，所以**不许写成常数**。本文件不写占用率断言，" +
  "正因为这条口径不在纯函数层 —— 写成任何一个数都会有一半场景是错的。" +
  "另外环的 `location_used` 回正**尚未落地**（`wms/views.py` 仍是 `usage[\"unavailable\"]`），" +
  "所以「账面占用 x/34 ≈ 20.6%」只能标 **定稿值·未落地**，不许写成当前实测。");

/* 预期图景：几乎全是灰的是设计预期。关系式 + 单点观测。 */
note("三维视图的预期图景：**未建格口 = 几何格口总数 − 已建**（`26952 − 7 = 26945`，**截至 2026-10-21 23:5x 的单点**；" +
  "这个数会随 seed 变，所以它在这里只是观测、不是断言）。" +
  "几何格口总数可重算：A `cols×levels×rows×depths = 13×17×4×2 = 1768` + B `16×22×2×1 = 704` + " +
  "四向 `68×45×4×2 = 24480` = 26952（三库都是**由库定义常量算出**，不随库位数据变）。" +
  "标称 1892 / 704 / 24480 = 27076 是设备清单口径，与格口口径差 124（只在 A 库）。" +
  "换句话说图上**绝大多数格口本来就该是网格线（未建）** —— 不是加载失败、不是配色问题。" +
  "⚠ 三个数各有定义、禁止互相减：标称是设备清单口径、几何是格口口径、已建是主数据口径。");

/* R17：「已建」不等于「画面上有已建格口」。 */
note("**「已建 N 条」不等于「画面上有 N 个已建格口」**（R17）：主数据里那些有坐标的立库库位" +
  "**`library` 全是空串**（7 条，我自己查库核过），`zone` 与 `code` 首段都是分区名（同一件事），" +
  "所以 `buildClassSets` 收到它们会**抛错**、`splitRecords` 是 `{resolved: 0, unresolved: <全部>}` —— " +
  "未落户的不进格口层、不进统计。因此「未建占比」是**主数据口径的记账**，不是画面口径；" +
  "画面口径要等落户之后才谈得上。我上一轮若写过「这些记录落在 A 库」，那个期望只成立于「人工赋值后」，" +
  "**不是真实数据结论**。");

/* library 是需求缺口，不是本轮未取证项。 */
note("**跨库唯一：这是需求缺口，不是「未取证」**。`library` 判不出来（三库坐标空间重叠，(1,1,1,1) 在 A/B/四向都合法），" +
  "team-lead 已裁定加 `Location.library` 并把唯一约束扩成 `(warehouse, library, row, col, layer, depth)`；" +
  "字段落地前库层约束退化为**仓库内五元组唯一**（`uniq_asrs_coord_per_warehouse`，已确认在 `sqlite_master` 里存在）。" +
  "两类的区别要守住：**未取证项会因为多跑一次而变绿，缺口只会因为加了字段而消失。**");

/* 「改在注释里」这条病，本轮实测到过一次，留档。 */
note("「两份文档两个真相」实测记录（22:21~22:28）：`ws_slots.js` 已写 `SEP_MIN=1.15` + 日间占用退回 `#0369a1`，" +
  "而 `ws_slots.css`（`legendFromCSS()` 真正读的色源）仍是 `1.25` + `#03608f`。" +
  "**那几分钟屏幕上画出来的是 `#03608f`** —— 代码说一套、屏幕画另一套，两边各自内部自洽、都不报错。" +
  "定式（规格 R11-3）：**CSS 是渲染真值**，注释与常量只是声明；色值只改 CSS 变量，常量只改 JS 常量，注释最后写。");

/* ============================ ⑰ 例外数量上限：`@only-on-failure` 的封口 ============================
   这个标记的意思是"这条允许在某些条件下不执行"。它必然的结局是：
   **当条数核对红了、而人又不想查的时候，最便宜的动作就是给漏跑那条盖上这个章。**
   盖一次谁都不觉得多，三次之后"漏跑"就从事故变成常态，而且每一次都有一句听起来合理的理由。

   团队判据（原话）：**任何"允许例外"的机制，都要有一个"例外数量的上限"**。
   同构的一次教训：`|| vh < 500` 那个环境豁免 —— 一个不显眼，三个之后就是
   "断言在最该验的环境里全部免检"。

   所以这里断两件事**并且写成一条**：① 标记数 ≤ 2 ② 每处都写出了"什么条件下不执行"。
   为什么并成一条：标记数为 0 时"每处都写了条件"是**空集合上的 every()，恒为真** ——
   分开写就是一条永远绿、且绿在"被守卫的东西根本不存在"时的断言。
   上限值 2 是**判据值不是实测值**，实测现值由下面打印；它必须比现值松一档，
   否则退化成"每次加标记都要改常量"，人们改的就是常量而不是去想这条例外该不该存在。 */
{
  const _mk = countOkSites(__filename).marks;
  const MARK_CAP = 2;
  const _mkOk = _mk.length <= MARK_CAP && _mk.every((m) => m.cond.length > 0);
  ok("⑰ `@only-on-failure` 例外数 ≤ " + MARK_CAP + " 处，且每处都写了「什么条件下不执行」（不带条件的章 = 隐形的永久跳过）",
    _mkOk,
    "实测 " + _mk.length + " 处" + (_mk.length
      ? "（" + _mk.map((m) => "行" + m.line + "：" + (m.cond || "**没写条件**")).join(" ｜ ") + "）"
      : "，本套件今天没有例外"));
}

finish(out.some((l) => l.startsWith("FAIL")) ? 1 : 0);
