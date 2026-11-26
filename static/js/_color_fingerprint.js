/* ============================================================================
   色值指纹 —— **唯一生成器**（全项目只此一份，验证方只许 require，不许实现第二份）
   ----------------------------------------------------------------------------
   跑法（不需要浏览器）：
     node -e "var f=require('./static/js/_color_fingerprint.js'); console.log(f.tokens()); console.log(f.fingerprint());"

   ## 为什么必须只有一份

   2026-10-21 晚上出现过一个"两个指纹并存"的场面：实现方算 `888c49a5063b`、验证方算
   `58e6aec64992`，**两个都自称"从文件读出来算的"、都能复算、都对** —— 差别只在令牌
   集合不同（网格线基色是否拆成 unbuilt/unbuilt-L、含不含 `GRID_GEOM.alpha`）。
   名字叫"色值指纹"，听起来像唯一真理，实际是两套私有口径。

   归属判据（比"哪套实现更好"更硬）：
   > **验证方持有生成器 = 让被验证物的一部分由验证方定义。**

   所以生成器归**被验证方（色板所有者）**实现；验证方只能 `require` 调用，另做敏感度自证。

   ## 三条硬要求

   1. **令牌一律从文件读出来拼，零字面量。** 手抄一次就是"复述即新增真值"：
      下次改色时手抄那份与文件各自漂，而且两边都自洽（本项目已踩过 4 次）。
   2. **`tokens()` 必须能单独打印**（不是只暴露 hash）。只有打印了，验证方才有东西可对；
      否则他只能**相信**一个 hash —— 而"只能相信"是今晚所有事故的共同点。
      可复算 > 可信。
   3. **令牌集合必须覆盖"改了会让画面变、但一个色值都不改"的东西**：
      状态枚举顺序、网格线透明度/图元、判定阈值、HATCH 的状态与适用范围、CSS 变量名映射。
      见 `TOKEN_LIST` 里每一项的 `why`。

   ## 边界（别把它当免检通行证）

   > **色值指纹只覆盖"颜色和阈值有没有变"，不覆盖"断言有没有变"。**

   把某条 `<` 改成 `<=`、把 ε 放宽，指纹**照样不变**，而"已验"必须作废。
   所以跑完要同时看**断言条数**（`ws_slots.test.js` 汇总行会打印）—— 那是"判据有没有动"
   的第一道信号。三层判据：
     色值指纹变                → 重验
     断言条数变 / 判据表达式变  → 重验（机检不了就人看 diff，但必须看一眼）
     只有注释/说明文字变        → 重新记录即可
   ========================================================================= */
"use strict";

var fs = require("fs");
var path = require("path");
var crypto = require("crypto");

var S = require("./ws_slots.js");

var CSS_PATH = path.join(__dirname, "..", "css", "ws_slots.css");

/* ---------------- CSS 解析（只看变量行，不引任何解析库） ----------------
   ⚠ 不通过 `legendFromCSS()` 取：那个函数吃的是浏览器的 `CSSStyleDeclaration`
     （需要 DOM）。本生成器要在 Node 里跑，所以自己解析**文件**。
     这也符合"令牌从文件读"的字面意思 —— 读的是文件，不是某个中间层。 */
function stripComments(text) { return text.replace(/\/\*[\s\S]*?\*\//g, ""); }

function blockBody(code, head) {
  var i = code.indexOf(head);
  if (i < 0) return null;
  var open = code.indexOf("{", i), close = code.indexOf("}", open);
  if (open < 0 || close < 0) return null;
  return code.slice(open + 1, close);
}

function varsOf(code, head) {
  var body = blockBody(code, head);
  if (body === null) return {};
  var out = {};
  body.split(";").forEach(function (decl) {
    var m = /^\s*(--[\w-]+)\s*:\s*(.+)$/.exec(decl);
    if (m) out[m[1]] = m[2].replace(/\s+/g, "").toLowerCase();
  });
  return out;
}

function readCss() {
  var raw;
  try { raw = fs.readFileSync(CSS_PATH, "utf8"); }
  catch (e) { throw new Error("色值指纹：读不到 " + CSS_PATH + "（" + e.message + "）"); }
  var code = stripComments(raw);
  return { night: varsOf(code, "#wmsScreen"), day: varsOf(code, "#wmsScreen.is-light") };
}

/* ---------------- 令牌定义 ----------------
   每一项都要能回答："这一项变了，画面会变吗？" —— 会，才进这个清单。
   `key` 是打印用的名字（`-L` 后缀 = light/日间），`source` 是人可以去核的落点。

   ⚠ 为什么 `STATE_PRECEDENCE` 和 `CSS_VARS` 也在里面：它们**一个色值都不含**，
     但一个格子的最终颜色由"谁先命中"和"按哪个变量名取色"决定 —— 改了它们，
     色值表一个字都不用动，屏幕上的颜色就全变了。**这是最容易漏的一类。** */
var TOKEN_LIST = [
  /* ---- 两主题 × 6 项色值（唯一真源：ws_slots.css 的变量行） ---- */
  { key: "free", source: "ws_slots.css #wmsScreen :: --w-slot-free", kind: "css", block: "night", varname: "--w-slot-free" },
  { key: "busy", source: "ws_slots.css #wmsScreen :: --w-slot-busy（含预占）", kind: "css", block: "night", varname: "--w-slot-busy" },
  { key: "warn", source: "ws_slots.css #wmsScreen :: --w-slot-warn", kind: "css", block: "night", varname: "--w-slot-warn" },
  { key: "grid", source: "ws_slots.css #wmsScreen :: --w-slot-grid（rgba 整串，含 alpha）", kind: "css", block: "night", varname: "--w-slot-grid" },
  { key: "edge", source: "ws_slots.css #wmsScreen :: --w-slot-free-edge", kind: "css", block: "night", varname: "--w-slot-free-edge" },
  { key: "hatch", source: "ws_slots.css #wmsScreen :: --w-slot-hatch", kind: "css", block: "night", varname: "--w-slot-hatch" },
  { key: "free-L", source: "ws_slots.css #wmsScreen.is-light :: --w-slot-free", kind: "css", block: "day", varname: "--w-slot-free" },
  { key: "busy-L", source: "ws_slots.css #wmsScreen.is-light :: --w-slot-busy（含预占）", kind: "css", block: "day", varname: "--w-slot-busy" },
  { key: "warn-L", source: "ws_slots.css #wmsScreen.is-light :: --w-slot-warn", kind: "css", block: "day", varname: "--w-slot-warn" },
  { key: "grid-L", source: "ws_slots.css #wmsScreen.is-light :: --w-slot-grid（rgba 整串，含 alpha）", kind: "css", block: "day", varname: "--w-slot-grid" },
  { key: "edge-L", source: "ws_slots.css #wmsScreen.is-light :: --w-slot-free-edge", kind: "css", block: "day", varname: "--w-slot-free-edge" },
  { key: "hatch-L", source: "ws_slots.css #wmsScreen.is-light :: --w-slot-hatch", kind: "css", block: "day", varname: "--w-slot-hatch" },

  /* ---- 判定阈值（改一个数，画面上的"哪一档"就变，色值不用动） ---- */
  { key: "SEP_MIN", source: "ws_slots.js :: SEP_MIN（相邻档分离度下限）", kind: "const", why: "改它 = 改'哪些色够分得开'的判据" },
  { key: "UNBUILT_MIN", source: "ws_slots.js :: UNBUILT_MIN（未建下限）", kind: "const", why: "改它 = 改'看不见'的边界" },
  { key: "UNBUILT_MAX", source: "ws_slots.js :: UNBUILT_MAX（未建语义上限）", kind: "const", why: "改它 = 改'网格线会不会硬得像实体边框'" },
  { key: "MIN_CELL_PX", source: "ws_slots.js :: MIN_CELL_PX（9px 展开门槛）", kind: "const", why: "改它 = 改哪些排展开、哪些给灰板" },

  /* ---- 状态机（一个色值都不含，但决定"用哪个色"） ---- */
  { key: "STATES", source: "ws_slots.js :: STATES（4 个填充档的名字）", kind: "const", why: "枚举名/数量变了 → 配色映射就变" },
  { key: "STATE_PRECEDENCE", source: "ws_slots.js :: STATE_PRECEDENCE（短路顺序）", kind: "const", why: "同一格命中多条时谁先赢，由它决定 —— 改了色值表不动，屏幕颜色全变" },
  { key: "CSS_VARS", source: "ws_slots.js :: CSS_VARS（档位 → CSS 变量名映射）", kind: "const", why: "改映射 = 同一档取到另一个变量；与 CSS 改名不同步时 legendFromCSS 直接返回 null" },

  /* ---- 网格图元（宽/透明度/图元类型都不含"色值"，但都是观感） ---- */
  { key: "GRID.primitive", source: "ws_slots.js :: GRID_GEOM.primitive", kind: "const", why: "quad vs LineSegments 是两种画法（linewidth 被 ANGLE 钳到 1）" },
  { key: "GRID.worldWidth", source: "ws_slots.js :: GRID_GEOM.worldWidth", kind: "const", why: "线宽改了，线的视觉重量就变了（对比度不变）" },
  { key: "GRID.alpha-N", source: "ws_slots.js :: GRID_GEOM.alpha.night", kind: "const", why: "透明度是契约的一部分（曾被'调 alpha 凑对比度'绕过）" },
  { key: "GRID.alpha-D", source: "ws_slots.js :: GRID_GEOM.alpha.day", kind: "const", why: "同上" },

  /* ---- 斜纹（纹理层） ---- */
  { key: "HATCH.status", source: "ws_slots.js :: HATCH.status（pending / confirmed）", kind: "const", why: "'这一档验过没有'本身是契约状态，改它等于改结论" },
  { key: "HATCH.fills", source: "ws_slots.js :: HATCH.fills（斜纹必须在其上可辨的那几档）", kind: "const", why: "适用范围变了 = 要验的档位变了" }
];

function valueOf(tok, css) {
  if (tok.kind === "css") {
    var block = css[tok.block] || {};
    var v = block[tok.varname];
    /* 缺变量时给出可辨认的哨兵值：它会让指纹变化（而不是悄悄取到空串），
       且打印时一眼能看出"这个变量没定义"。 */
    return v === undefined ? "MISSING:" + tok.varname : v;
  }
  switch (tok.key) {
    case "SEP_MIN": return String(S.SEP_MIN);
    case "UNBUILT_MIN": return String(S.UNBUILT_MIN);
    case "UNBUILT_MAX": return String(S.UNBUILT_MAX);
    case "MIN_CELL_PX": return String(S.MIN_CELL_PX);
    case "STATES": return JSON.stringify(S.STATES);
    case "STATE_PRECEDENCE": return JSON.stringify(S.STATE_PRECEDENCE);
    case "CSS_VARS": return JSON.stringify(S.CSS_VARS);
    case "GRID.primitive": return String(S.GRID_GEOM.primitive);
    case "GRID.worldWidth": return String(S.GRID_GEOM.worldWidth);
    case "GRID.alpha-N": return String(S.GRID_GEOM.alpha.night);
    case "GRID.alpha-D": return String(S.GRID_GEOM.alpha.day);
    case "HATCH.status": return String(S.HATCH.status);
    case "HATCH.fills": return JSON.stringify(S.HATCH.fills);
    default: throw new Error("色值指纹：TOKEN_LIST 里有未实现的令牌 " + tok.key);
  }
}

/* 规范串：`key:value` 用 `|` 连接，顺序 = TOKEN_LIST 顺序（确定性）。
   ⚠ 顺序必须写死在 TOKEN_LIST 里，不许用 Object.keys 的枚举顺序 ——
     那受插入顺序影响，看起来稳定，实际上"谁先 push 谁在前"。
   `overrides`：给验证方做敏感度自证用的注入点。**不许让他改文件来自证**
   （今晚已经出过"replace 只换第一处、落到注释上"的事故）。 */
function tokens(overrides) {
  overrides = overrides || {};
  var css = readCss();
  /* overrides 允许覆盖 css 值（用 key）与常量（用常量名），两类同名空间不冲突 */
  Object.keys(overrides).forEach(function (k) {
    var known = TOKEN_LIST.some(function (t) { return t.key === k; });
    if (!known) {
      throw new Error("色值指纹：overrides 里有未登记的令牌 " + JSON.stringify(k) +
        "；可用令牌：" + TOKEN_LIST.map(function (t) { return t.key; }).join(", "));
    }
  });
  return TOKEN_LIST.map(function (t) {
    var v = Object.prototype.hasOwnProperty.call(overrides, t.key)
      ? overrides[t.key]
      : valueOf(t, css);
    return t.key + ":" + v;
  }).join("|");
}

function fingerprint(overrides) {
  return crypto.createHash("md5").update(tokens(overrides)).digest("hex").slice(0, 12);
}

module.exports = {
  TOKEN_LIST: TOKEN_LIST,
  CSS_PATH: CSS_PATH,
  tokens: tokens,
  fingerprint: fingerprint
};
