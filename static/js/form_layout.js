/* =====================================================================
   表单网格排版规则（横向两列布局）—— 纯函数模块，无 Alpine / 无 DOM 依赖
   ---------------------------------------------------------------------
   为什么单独一个文件（V1.1 模块化第一步）：
     app.js 已经 3700+ 行，V1.2 还要加产品行业字段、派工字段、工序属性子表、
     BOM 编辑子表，必然破 4500。这一段是**纯计算**（字段定义 -> 每格占几列），
     输入输出都是普通对象，不碰 this / 不碰 document / 不引第三方库，
     搬出来风险最低，所以先拿它当模块化的第一块砖。
   加载方式：原生 <script> 顺序加载，**form_layout.js 必须在 app.js 之前**
     （见 templates/app/base.html 的 script 顺序注释）。
     不引 node/npm/打包链：这个项目刻意保持"打开浏览器就能跑"。
   对外符号：FIELD_FULL_KEYS / FIELD_WIDE_KEYS / FIELD_WIDE_PH_LEN /
     FORM_STRETCH_PUSHED / FIELD_TYPES / INPUT_TYPES / BOOL_TYPES / FULL_TYPES /
     fieldSpanKind() / formSpans() / fieldClassOf()
   ===================================================================== */

/* --- 跨列规则：谁该占 1 列 / 2 列 / 整行 ---------------------------------
   为什么不能一律等宽：字段的"内容长度"差异极大 ——
   「数量」填 3 个字符，「产品名称 / 规格 / 备注」往往要写半句话，
   「派工单」下拉的选项是"PD-0007 · 印刷 · 印刷一车间 · 进度 40%"这种长文案。
   等宽会让短字段浪费半行、长字段被挤成省略号。所以按内容分配 1 列 / 2 列 / 整行。

   三种跨度（对应 CSS 的 .field / .field.wide / .field.full）：
     ''     1 列 —— 编码、数量、状态、日期、普通下拉
     'wide' 2 列 —— 名称、规格、备注、派工单这类明显更长的单行字段
                   （CSS 里封顶 2 倍列宽 = 600px，不许滑成整行）
     'full' 整行 —— 描述/原因/地址这类"多句长文本"，独占一行才不会被压成两行
   （另外还有两个非跨度值：
     'rowstart' 强制从本行第 1 列起排，只由成对字段规则产生，见 (B)；
     'stretch'  拉宽但封顶 2 倍列宽，只在 FORM_STRETCH_PUSHED=true 时出现。）

   优先级（后者只在前面没命中时生效）：
     1. 字段自己声明的 span：span:"all" -> 整行，span:2 -> 两列，span:1 -> 强制 1 列。
        页面配置里想单独调某个字段，直接在 PAGES[*].form 上加 span 即可，
        不用改这里的规则表（例如质检单的「不良描述」写 span:"all"）。
     2. 按 key 查表（FIELD_FULL_KEYS / FIELD_WIDE_KEYS）——
        同名字段在不同表单里语义一致，例如所有表单的 remark 都是长字段。
     3. 占位文案很长（>= FIELD_WIDE_PH_LEN 字）说明要填的内容也长，
        例如"留空 = 剩余未入库全部（100）"。
     4. 成对字段（pair）优先于以上全部：同类口径的两个字段必须并排，
        排版时整组一起换行，不会被行尾拆开。
   ------------------------------------------------------------------------- */

/* 整行：多句长文本 */
const FIELD_FULL_KEYS = ["description", "desc", "content", "reason", "note", "memo",
                         "address", "addr"];
/* 两列：名称 / 规格 / 备注 / 派工单（选项文案长） */
const FIELD_WIDE_KEYS = ["name", "spec", "remark", "dispatch"];
/* 占位文案超过这个长度，就认为这个字段要填的东西也长 */
const FIELD_WIDE_PH_LEN = 16;

/* --- 字段类型登记表（2026-11-12）---------------------------------------
   为什么要有这张表，而不是散落在模板里判断：
   一个字段类型要在**四处**保持一致 —— ① 模板渲染哪个控件；② 初始值是什么
   （字符串 "" 还是布尔 false）；③ 校验怎么判（空字符串 vs 未勾选）；
   ④ 默认占几列。散着写就会出现"模板渲染了 checkbox、但初始值给了 ''"，
   于是未勾选时提交 `""` 而不是 `false`，后端把 null 存进去，界面上看着是
   "关"，实际是"未知"。

   所以清单只有一份，三处都从这里取：
     FIELD_TYPES  全部合法类型（渲染器必须都能画出来）
     INPUT_TYPES  由 <input :type> 直接渲染的类型（不需要额外分支）
     BOOL_TYPES   值是布尔（初始 false、必填 = 必须勾上）
     FULL_TYPES   默认整行（多行文本自己就占一整行才读得下）

   为什么没有 switch（开关样式）：本仓已有约定 —— 勾选类控件用**原生控件 +
   accent-color**，不自己画（见 app.css 列表选择列那条注释：自绘要接管
   checked / indeterminate / disabled / focus / 深色 五套状态）。
   在没有第二处真实需求之前，不为"看起来像 antd"造一个开关。
   注意：不在 FIELD_TYPES 里的 type 仍按 <input :type> 渲染（email / password /
   tel / url 在用），这是**刻意的**兼容，不是漏登记。 */
const FIELD_TYPES = ["text", "number", "date", "select", "textarea", "checkbox"];
const INPUT_TYPES = ["text", "number", "date"];
const BOOL_TYPES = ["checkbox"];
const FULL_TYPES = ["textarea"];

/* 被成对组挤开的前一个字段是否拉宽：false = 留 gutter（当前定稿），true = 拉宽封顶 2 倍。
   为什么默认 false：产品侧口径 —— 输入框宽度是"期望输入量"的隐式信号。
   把「客户款号」（实际只填 8~20 个字符）拉成整行，录入员第一反应是"这栏要填很多字"；
   反过来「高度(mm)」是半宽，会被误读成次要字段。而且 1366 工控机 + 手套触摸，
   光标横跨整屏的移动成本一天几百次。两种行为都有 smoke 断言覆盖，切换只改这一行。 */
const FORM_STRETCH_PUSHED = false;

/* 单个字段的"基础跨度"：'' = 1 列，'wide' = 2 列，'full' = 整行 */
function fieldSpanKind(f) {
  if (!f) return "";
  /* 1) 显式声明优先：页面配置可以直接覆盖这里的默认规则 */
  if (f.span === "all") return "full";
  if (f.span === 2) return "wide";
  if (f.span === 1) return "";
  /* 2) 由类型决定：多行文本自己就占一整行（半行宽的多行框只显出两行字，
        读起来比单行还挤），除非上面显式声明了别的跨度。 */
  if (FULL_TYPES.indexOf(f.type) >= 0) return "full";
  /* 3) 按 key 判定 */
  const k = String(f.key || "").toLowerCase();
  if (FIELD_FULL_KEYS.indexOf(k) >= 0) return "full";
  if (FIELD_WIDE_KEYS.indexOf(k) >= 0) return "wide";
  /* 4) 长占位文案 */
  if (String(f.ph || "").length >= FIELD_WIDE_PH_LEN) return "wide";
  return "";
}

/* 字段的 class 串：has-err（字段级报错）+ 跨列（full / wide / rowstart / stretch）。
   纯函数版 —— errors / spans 由调用方传入，不碰 this，可以直接单测。
   app.js 的 fieldCls(f, i) 只做一件事：把响应式的 this.dlg.errors / this.dlg.spans
   递进来。这样"class 怎么拼"这条规则只有一处实现，模板里也不用堆三目表达式。 */
function fieldClassOf(errors, spans, f, i) {
  const out = [];
  if (f && errors && errors[f.key]) out.push("has-err");
  /* 布尔字段（勾选 / 开关）整体是一句话：控件在左、文字在右，
     不能像普通字段那样"标题一行、控件一行"（见 form_fields.css 的 .field.is-bool）。 */
  if (f && BOOL_TYPES.indexOf(f.type) >= 0) out.push("is-bool");
  const sp = (spans || [])[i];
  if (sp === "full") out.push("full");
  else if (sp === "wide") out.push("wide");
  else if (sp === "rowstart") out.push("rowstart");
  else if (sp === "stretch") out.push("stretch");
  return out.join(" ");
}

/* 把整张表单算成"每格占几列"，同时处理三件事：
   ---------------------------------------------------------------------
   (A) 消掉中段空洞：两列网格里，若某个 wide 字段正好落在右列（它前面已经
       有 1 个 1 列字段），它会被挤到下一行、在左侧空出一个格子 ——
       表单中间出现一个 200px 的窟窿，比"这个字段窄一点"难看得多。
       此时把它退成 1 列、和左边那个字段配对。
       只有两种跨列会真正生效：落在左列的 wide（正好铺满一行）、full（整行）。

   (B) 成对字段不许拆行（无纺布袋行业口径，V1.2 起大量出现）：
       「正宽 + 侧宽」「每扎只数 + 每箱只数」「上机长 + 上机宽」
       「印刷方式 + 印刷面数」这类字段要**并排在同一行**才有意义 ——
       1366 工控机上如果正宽在第一行、侧宽掉到第二行，录入时视线来回扫，
       错行填错规格是现场真实会发生的错误。
       声明方式：两个字段写同一个 pair 值即可，例如
         { key: "width",  label: "正宽(mm)",  pair: "size" },
         { key: "width_side", label: "侧宽(mm)", pair: "size" },
       排版时这一对被视为**一个不可拆分的单元**：当前行剩下 1 格放不下，
       就整组换到下一行、从行首起排，这一对绝不会被行尾拆开。
       限制：成对只支持 2 个字段 —— 网格是两列，"三个一组"本身就排不下一行，
       组内超过 2 个时自动退化成普通排布（不报错，只是不再保证同排）。

   (C) 被成对组挤开时，前一个字段**默认不拉宽**（留一道 gutter）——
       理由见上面 FORM_STRETCH_PUSHED 的注释；留白由 .form-grid 的
       justify-content:flex-start 自然吸收，不加占位元素。

   注意：这里按"2 列"做排版决策 —— 弹窗默认宽度下一定是 2 列
   （见 app.css 里 .modal-bd .form-grid 的 max-width 收口）；
   用户把弹窗拖得更宽时列会变宽/变多，但不会重叠错位。

   返回值与 fields 等长，每项是 '' | 'wide' | 'full' | 'rowstart' | 'stretch'。 */
function formSpans(fields, stretch) {
  const list = fields || [];
  const out = new Array(list.length).fill("");
  /* 第二个参数只为测试/特殊页面预留：不传就用全局默认 */
  const allowStretch = (stretch === undefined) ? FORM_STRETCH_PUSHED : !!stretch;
  let cells = 0;   // 当前行已占几列（0 或 1；满一行立即归零）
  let i = 0;
  while (i < list.length) {
    /* 1) 收集一个"排版单元"：pair 相同的连续字段合成一组，否则就一个字段 */
    const gname = list[i].pair || "";
    let j = i + 1;
    if (gname) { while (j < list.length && list[j].pair === gname) j++; }
    const ganged = (j - i) === 2;      // 成对（两列网格只认 2 个）
    /* 2) 单元宽度：成对字段每个占 1 列；单字段按内容长度定 */
    let kind = ganged ? "" : fieldSpanKind(list[i]);
    if (kind === "full") { out[i] = "full"; cells = 0; i = j; continue; }
    if (kind === "wide" && cells === 1) kind = "";   // (A) 落在右列 -> 退 1 列配对
    const w = ganged ? 2 : (kind === "wide" ? 2 : 1);
    /* 3) 本行放不下 -> 换行。成对单元整体换行，绝不拆开 */
    let rowstart = false;
    if (cells > 0 && cells + w > 2) {
      /* (C) 上一行只占了 1 格：默认留白（不拉宽），可选拉宽封顶 2 倍列宽 */
      if (allowStretch) out[i - 1] = "stretch";
      cells = 0;
      rowstart = ganged;         // (B) 成对字段从行首起排
    }
    out[i] = rowstart ? "rowstart" : kind;
    cells = (cells + w) % 2;
    i = j;
  }
  return out;
}
