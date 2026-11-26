/* 立库 3D 渲染内核（ES module，**与页面无关**）
   ============================================================================
   ## 这是什么

   从 `/app/asrs-3d/`（`static/js/asrs_3d.js`）抽出来的渲染部分，供两处共用：
     · 立库 3D 视图（交互页：可转、可点、可切层）
     · 仓库大屏中间那块（挂墙常驻：只看不动，所以不挂交互）
   抽出来是为了**不要第二套真相**：同一个格口在两块屏上必须长得一样、配色一样、
   层隔离一样。复制一份渲染代码 = 改一处漏一处，而且不报错。

   ## 它不认页面

   内核只认三样东西：**一块 canvas + 数据 + 一两个回调**。
   判据（可机器验证，别靠自觉）：本文件里**没有任何 DOM 查询或读取**的 API，
   `grep -c "document\." static/js/asrs_scene.js` 的结果是 **0**。
   连"读主题色"都不在核心里：CSS 变量由页面壳的 `readToken` 回调读出来交给内核，
   内核只做**纯数学**的颜色解析（hex / rgb() / oklch() / oklab()）。
   这样它既能给页面用，也能在没有 DOM 的环境里跑（比如以后离屏渲染预览图）。
   内核里**不许**出现 `window.*` 赋值 —— `window.__asrs3d` 那个验收探针在壳里挂。

   ## API

     createAsrsScene({ canvas, interactive, colors, onPick, projection }) → scene

       canvas       必填，一块 <canvas>（尺寸由 CSS 决定，内核按 clientWidth 读）
       projection   默认 'persp'（透视相机，绕/转/缩都自由）。
                    'iso' = **2.5D 等轴测·层块级**：正交相机 + 固定角
                    （az=45°、俯角 30°），不按格口画、改成"每层一块板"叠起来。
                    为什么只到层块、不逐格 —— 见下面「2.5D 为什么是层块级」那节。
       interactive  默认 false。false = **一个监听都不挂**（大屏 7×24 挂着，
                    没必要为了"可能有人拖"长期养一个事件源）；true 才建 OrbitCam
       readToken    (name) => CSS 颜色字符串（壳从主题变量里读出来给它）；
                    不传就只用内置兜底色（明暗两套主题色就都不会跟着变）
       insets       {l,t,r,b} 取景内缩比例（0~0.5，默认全 0）。用于"画布边缘被
                    面板盖住"的页面：取景只按可见区算，被盖住的部分不再浪费。
                    之后可用 scene.setInsets() 更新（只记值，不抢用户的视角）。
       onPick       点击拾取回调：(cellOrNull, index, meta) => void
                    · persp：第一参数是格口对象（有 code/row/col/layer/state），
                      index = instanceId（≥0）。
                    · iso  ：**index 恒为 -1**，第一参数是**层块描述对象**
                      {layer, total, occupied, ratio, bucket, reason}
                      （有 layer 与 bucket，**没有** code），
                      meta.reason === 'layer-block'。
                      调用方用 meta.reason 区分这两种，不要靠"有没有 code"猜。

       scene.setData(cells, library)  喂数据（cells 顺序 = instanceId，见页面壳的 flatten）
                                      iso 下照收同一份 cells，内核自己聚合出每层占用率，
                                      **不要求调用方改数据形状**。
       scene.setLayer('all' | 1..N)   层过滤（只改 instanceColor / 矩阵，不重新取数）
                                      iso 下 = 高亮那一块板、其余板压暗（不是隐藏）
       scene.setSelected(index|-1)    视觉选中（框 + 高亮）。iso 下 index = 层序号-1
       scene.setHover(index|-1)       悬停高亮（iso 下同样按"层"理解）
       scene.cellAt(clientX, clientY) 指针位置 → 格口（壳用它出 tooltip）；
                                      **iso 下恒返回 null**（层块的中文文案是壳的事）
       scene.pickAt(clientX, clientY) 单纯拾取，不刷悬停。两种模式的返回形状**不同**：
                                      · persp：instanceId（数字，-1 = 没点到）
                                      · iso  ：{layer, reason:'layer-block'} 或 null
                                      为什么不做成同一种形状：格口与层块不是同一种东西，
                                      硬塞进一个形状（比如"层块的 index 也当 instanceId"），
                                      调用方就会拿 cells[index] 去读一个不存在的格口 ——
                                      这种错**不报错**，只是显示别人的数据。
       scene.setInteractive(bool)     见下面"三条裁决"
       scene.resize(w?, h?)           不传则按 canvas.clientWidth/Height
       scene.frameAll(reset?)         取景（reset=true 回默认方位/仰角）
       scene.applyTheme()             主题切换后重读 token、重刷颜色
       scene.dispose()                释放 geometry/material/renderer
       scene.getStats() / getDrawCalls()
       scene.probe                    验收探针（只读；页面壳负责挂到 window）

   ## 2.5D 为什么是「层块级」，不是「逐格」

   用户问过"是不是还缺 2.5D"。补之前先量了三件事，结论是**粒度只能到层块**：

   1. **像素预算不够**。A 库 520 格、四向库 6528 格。1400px 宽的画布上均分，
      每格只有 **5~8px**；而本项目自己的人眼可辨下限是 **9px**（wms_grid.js
      的格子最小边判据）。逐格的等轴测 = 一屏 6528 个低于下限的小方块，
      承载信息量 0，却占掉最贵的位置。
   2. **等轴测的俯角是固定的，后排被前排永久遮挡**。透视 3D 能转开，2.5D 不能 ——
      逐格画出来，后排柜格永远是"看不见也点不到"的死区。这与"能选一层看"
      这件事直接冲突：选择的前提是看得见。
   3. **2.5D 真正擅长的是"体量与层间关系"**，那正是逐格画法给不了的。
      每层一块板叠起来，A 库 5 层 = 5 块板，层间留缝 —— 高度方向的结构一眼可数。

   所以 iso 模式的**信息粒度是"层"**：板面按该层占用率分三档着色
   （空 / 半层 <50% / 满层 ≥50%），板面画 `rows × cols` 的**格线**（是线，不是
   格口几何）让人看出"这层有 4 排 13 列"，列数多时自动抽稀。
   要逐格、要精确距离与相邻关系 → 仍是 `wms_grid.js`（正交俯视）。

   口径不变的一条：**数据照旧是逐格来的**。`setData(cells, library)` 收的还是
   原来那份 cells（`asrs_3d.js::flatten` 的形状），占用率由内核自己聚合 ——
   不允许为了画法变化去改调用方的数据形状（那会让"换画法"变成"换接口"）。

   ## 三条裁决（team-lead 2026-10-31 准，改之前先读）

   1. `interactive=false` → **惰性创建**：`OrbitCam` 一个都不建，也就一个
      pointer 监听都不挂。
   2. 反向 `setInteractive(false)` → **只置禁用标志，不重建 canvas**。
      重建 canvas 会丢掉 WebGL 上下文与已上传的 instanceColor，
      等于把整库重新上传一次（四向库 6528 个实例）。
      代价：监听还挂在 canvas 上，只是进函数立刻 return。
   3. `setInteractive` **幂等**：`cam` 已存在就只开标志，绝不 new 第二个 ——
      两套监听会让拖动速度翻倍、tap 触发两次，而且**不报错**。

   ## 与页面壳的分工

     内核：几何 / 矩阵 / 配色 / 光照 / 取景 / 拾取 / 层隔离 / 主题重刷
     壳  ：下拉、电梯、右侧详情、统计条、提示、加载与错误态、数据整形（flatten）
   ============================================================================ */

import * as THREE from 'three';


/**
 * 建一个立库 3D 场景实例。
 * @param {{canvas: HTMLCanvasElement, interactive?: boolean,
 *          projection?: 'persp'|'iso',
 *          colors?: object|null, onPick?: function|null}} opts
 * @returns {object} 见文件头 API
 */
export function createAsrsScene(opts) {
  const o = opts || {};
  const canvas = o.canvas;
  if (!canvas) throw new Error('createAsrsScene: 需要 opts.canvas（一块 <canvas>）');
  let interactiveWanted = !!o.interactive;
  /* 投影模式**在实例创建时定死**，之后不切换。
     为什么不支持运行中切：透视用 PerspectiveCamera、等轴测用 OrthographicCamera，
     换相机要重建投影矩阵 + 重算取景距离 + 重算每个实例的可见性；而且"切了画法"
     在 UI 上不是一个动作，是两个页面（逐格看细节 / 看层块体量）。
     如实需要两个模式并存，就建两个实例（各自一块 canvas）。 */
  const projection = (o.projection === 'iso') ? 'iso' : 'persp';
  const isIso = () => projection === 'iso';
  const onPick = (typeof o.onPick === 'function')
    ? o.onPick
    : function () {};
  /* 读主题 token 是**页面**的事。内核只收一个函数：名字 → CSS 颜色字符串；
     不给就只用内置兜底色 —— 于是内核里没有任何 DOM 读取，能跑在非 DOM 环境。 */
  const readToken = (typeof o.readToken === 'function')
    ? o.readToken
    : function () { return ''; };

  /* 内核只认这一块画布。所有页面上别的东西（下拉/侧栏/提示）都在壳里。 */
  const els = { canvas };

  /* 实例状态。名字沿用页面壳里的 `state`，这样抽取是纯搬移、不改被抽的代码 ——
     "抽取不改逻辑"比"抽完看起来更整齐"重要。 */
  const state = {
    layer: 'all',        /* 'all' 或 '1'..'N'（字符串或数字都收，内部按字符串比） */
    cells: [],           /* 下标 = instanceId（顺序由壳的 flatten 决定，内核不排序） */
    selIndex: -1,
    hover: -1,
    /* 「整片未建档」模式：全库一个建档格口都没有（四向库 6528 格就是这样）。
       开启后**不再逐格画**，改成每层一块半透明灰板 —— 理由见文件头那节。
       判据写死在 setData 里：只有**全量**检测通过才置真，一格建档就退回逐格。 */
    wholeUnreg: false,
    /* iso 模式的分层聚合（每层 total / occupied / ratio / bucket）。
       由 setData 从**逐格 cells** 算出来 —— 调用方不需要改数据形状。
       persp 模式下这个数组也会算（成本是一次 520/6528 元素的遍历），
       但没人读它；留着是为了让 probe.layerBlocks() 在两种模式下都能回答
       "这层占了多少"，省得验收脚本自己再算一遍（第二套真相）。 */
    layerAgg: [],
  };

  /* 取景内缩比例（0~0.5）：把"可视区"从整块画布缩到中间那一列。
     仓库大屏左右各压着浮层面板，被盖住的那部分等于没画。 */
  const insets = (function normalizeInsets(v) {
    const d = { l: 0, t: 0, r: 0, b: 0 };
    if (!v) return d;
    const num = (x) => {
      const n = Number(x);
      return Number.isFinite(n) ? Math.min(0.45, Math.max(0, n)) : 0;
    };
    return { l: num(v.l), t: num(v.t), r: num(v.r), b: num(v.b) };
  }(o.insets));

  let colors = {};       /* CSS token → THREE.Color（初始化与换主题时重读） */
  let canvasStyle = null;
  function mappedCellPos(row, col, layer, depth) {
    const layout = canvasStyle?.asrs_layout || {};
    const offset = layout.offsets?.[`${row},${col},${layer},${depth}`] || [0, 0, 0];
    const mappedRow = layout.row_reverse ? geo.rows + 1 - row : row;
    const mappedCol = layout.column_reverse ? geo.cols + 1 - col : col;
    const mappedDepth = layout.depth_reverse ? geo.depths + 1 - depth : depth;
    return geo.cellPos(mappedRow, mappedCol, layer, mappedDepth)
      .add(new THREE.Vector3(offset[0], offset[1], offset[2]));
  }
  function frameColor() {
    const color = canvasStyle && canvasStyle.beam_color;
    return typeof color === 'string' && /^#[0-9a-f]{6}$/i.test(color)
      ? new THREE.Color(color) : mixSrgb(colors.line, colors.text, 0.45);
  }
  let geo = null;        /* 几何与 cellPos 的唯一持有者 */
  let renderer = null;   /* 实例只建一次（重建 WebGLRenderer 会泄漏 GL 上下文） */
  let camera = null;
  let R = null;          /* {scene, mesh, frame, ground, selBox} */
  let cam = null;        /* OrbitCam；interactive=false 时一直是 null */

  /* 相机姿态的**唯一**存放处。
     为什么要有它：仓库大屏（interactive:false）根本没有 OrbitCam，但取景、复位、
     探针都要能设姿态。如果这些函数直接写 cam.az / cam.dist，大屏上就会
     "Cannot set properties of null" —— 抽内核时实测踩到过一次。
     现在：有 cam 时 view 是它的镜像；没有 cam 时 view 直接驱动相机。 */
  const view = {
    /* ⚠ 初值先给 0，真正的默认方位/仰角在下面常量段之后赋值 ——
       AZ_DEG/EL_DEG 是 `const`，在同一函数作用域里**声明前引用会 TDZ 报错**。
       （抽内核时实测踩过：Cannot access 'AZ_DEG' before initialization） */
    az: 0,
    el: 0,
    dist: 30,
    minDist: 1,
    maxDist: 400,
    target: new THREE.Vector3(),
    /* iso（正交）专用：dist 在正交下**不等于**"离物体多远"，而是"画面上可见的
       世界半高"（见 applyView 的注释）。refDist 是取景时的那个半高，
       缩放比 = refDist / dist —— 滚轮改的仍是 dist，于是缩放逻辑与透视完全同构，
       OrbitCam 一行都不用分叉。 */
    refDist: 30,
  };

  /* ---------------- 正交（iso）的视锥守卫 ----------------
     iso 用 OrthographicCamera：frustum 的**半高**决定"看见多大的世界"，
     相机离物体多远**完全不影响大小**。于是这里有三个量，别混：
       orthoHalfH  视锥半高（世界单位）。只在取景/resize 时改，随 aspect 走
       view.dist   可见半高（= orthoHalfH / zoom）。滚轮改它
       orthoPull   相机沿视线后退的距离。定死成一个"远大于模型"的常数，
                   只为不穿近裁剪面 —— 它不参与取景计算，改它画面不变。
     ⚠ 为什么不能像透视那样拿 dist 当相机距离：透视里"拉近"= 变近 = 变大；
       正交里拉近根本不改变大小。若照抄，滚轮会完全失效（而且不报错，
       只是"滚了没反应"，最容易当成事件没挂上）。 */
  let orthoHalfH = 1;
  let orthoPull = 200;

  /** 按当前 aspect 与 orthoHalfH 设视锥（zoom 由 applyView / OrbitCam.apply 单独设） */
  function applyOrthoFrustum() {
    if (!camera || !camera.isOrthographicCamera) return;
    const a = (camera.aspect > 0) ? camera.aspect : 1;
    camera.top = orthoHalfH;
    camera.bottom = -orthoHalfH;
    camera.left = -orthoHalfH * a;
    camera.right = orthoHalfH * a;
    camera.updateProjectionMatrix();
  }

  /** 相机沿视线的后退距离：透视用 dist，正交用固定 pull */
  function pullDist() {
    return camera && camera.isOrthographicCamera ? orthoPull : view.dist;
  }

  /** 正交下的缩放比（透视下恒 1）。zoom 只体现在这里，不进 view.dist */
  function orthoZoom() {
    if (!camera || !camera.isOrthographicCamera) return 1;
    const ref = view.refDist > 0 ? view.refDist : view.dist;
    return (view.dist > 0) ? ref / view.dist : 1;
  }

  /** 把 view 应用到相机（无 OrbitCam 时的路径） */
  function applyView() {
    const d = pullDist();
    const ce = Math.cos(view.el);
    camera.position.set(
      view.target.x + d * ce * Math.cos(view.az),
      view.target.y + d * Math.sin(view.el),
      view.target.z + d * ce * Math.sin(view.az));
    camera.lookAt(view.target);
    if (camera.isOrthographicCamera) {
      camera.zoom = orthoZoom();
      camera.updateProjectionMatrix();
    }
    render();
  }

  /** 把 view.target 推给相机（有 cam 走 cam，没有就直接应用） */
  function pushView() {
    if (cam) {
      cam.target.copy(view.target);
      cam.apply();          /* 触发 onChange → 镜像回 view → render */
    } else {
      applyView();
    }
  }

  /**
   * 设姿态。有 OrbitCam 就让 cam 去夹取（它会回写 view 保持镜像一致），
   * 没有就自己夹取后直接应用。
   */
  function setViewCamera(target, az, el, dist, minD, maxD) {
    if (target) view.target.copy(target);
    view.az = az;
    view.el = el;
    view.dist = dist;
    if (minD !== undefined) view.minDist = minD;
    if (maxD !== undefined) view.maxDist = maxD;
    if (cam) {
      cam.minDist = view.minDist;
      cam.maxDist = view.maxDist;
      /* refDist 必须在 set() 之前给：set() 内部 apply() 立刻要用它算 zoom */
      cam.refDist = view.refDist;
      cam.pull = orthoPull;      /* 换库后模型尺寸变了，pull 会跟着重算 */
      cam.set(view.target, view.az, view.el, view.dist);
      view.az = cam.az;          /* cam.apply() 会夹取，回写保持镜像 */
      view.el = cam.el;
      view.dist = cam.dist;
    } else {
      view.el = Math.min(Math.PI / 2 - 0.02, Math.max(-10 * Math.PI / 180, view.el));
      view.dist = Math.min(view.maxDist, Math.max(view.minDist, view.dist));
      applyView();
    }
  }

/* ---------------- 米制尺寸（示意级；改它必须写清依据）----------------
   为什么写死、不从后端取：后端只给"多少个格子"（四个维度的**个数**），
   不给"一格多大"。格子的物理尺寸属于**布置级**信息，现在没有 CAD 总平面
   （只有列距那一处标注），所以按行业常规 + 已知标注定这几个数。
   判据来自 §1.6：格口的 (排,列,层,深) 四个**数字**是业务数据、必须精确；
   把四个数字换成米是**展示**，允许示意。 */

/* 列距 1.30m —— 有依据：清单「13.5 列 × 1.3m」+ asrs_params.js 的 w:17.6 / 13.5 列 */
const COL_PITCH = 1.30;
/* 每"深"1.20m —— 有依据：双深货架单深 1.2m（asrs_params.js: 9.6m / 4 排 / 2 深） */
const DEPTH_PITCH = 1.20;
/* 层距 1.80m —— **行业常规值**（托盘立库 1.6~2.0m），本项目没有实测数据。
   ⚠ 别拿 asrs_params.js 的 cellH（= h/levels = 21.7/5 = 4.34m）当层距：
      那是"库房体块高度 ÷ 层数"，用于 2.5D 体块，不是货架层距。 */
const LEVEL_PITCH = 1.80;
/* 巷道净宽 1.40m —— 纯示意（堆垛机巷道实际 1.2~1.6m），只为让排与排能分辨 */
const AISLE_W = 1.40;
/* 几排贴成一个双深块：A 库 4 排双深、2 巷道 ⇒ 每 2 排成一块，块间留巷道 */
const ROWS_PER_BLOCK = 2;

/* 货格外形：占格距的 86%，留缝，远看是一格一格的，不会糊成一堵墙。
   **所有形态共用同一个 footprint**（这条是硬约束，理由见下面"高度即语义"）。 */
const FOOTPRINT = 0.86;

/* ---------------- 尺寸即语义（2026-10-31 修，三个版本都记在这里）----------------

     有货 used/locked  ：占满自己格口的实心块，高 1.66m（层距 1.8 − 0.14 净空）
     未建档 unregistered：中号薄方片（0.45 footprint × 0.14m），深灰 —— 缺口要看得见
     空闲 free         ：小薄方片（0.30 footprint × 0.11m），中灰 —— 只是"这有个空位"的记号

   ## "货物被剜了一个洞"的**真正成因**（拾取实测，不是猜）

   初版空格画的是 0.62 footprint 的**整块薄板**、货物只有 1.12m 高。屏幕上看，
   货物顶面中间少了一块、块面上还横着几条灰条。用 `whoAt(x,y)`（射线反查）在
   缺口处取样，命中的是 **A-04-02-02-02（上一层、相邻列）那张空格薄板** ——
   也就是说：**遮挡关系是对的，锅在"用整块水平薄板表示空格"这个表达方式**。

   算一下就清楚（相机 el=27°、az=42°，屏幕"上"方向 = (-0.337, 0.891, -0.304)）：
     同格上一层底板：+1.8m×0.891 = 屏幕 +1.60m  → 正好落在货物顶面（1.12~1.66m）
     相邻列上一层底板：再加 -1.3m×0.337 = 屏幕 −0.44m → 落到货物**腰部**
   1.8m 的层距在斜视角下只把底板抬高"半个格宽"量级，而一块板的投影面积
   和货物顶面是同一量级 —— 于是它必然在货物身上切一刀。

   ## 判据（这次写清楚，别再靠"调小一点"）

   凡是**水平铺满整格**的东西放在货物上方，必然切碎它。所以：
     · 只有"有货"才铺满格口（它是实体，别人挡它才是对的遮挡）；
     · 空格/未建档用**小片**（0.30 / 0.45 footprint）：它落在货物身上只占
       不到 1/10 面积，读起来是"前面有个标记"，不是"缺了一块"；
     · 体量感改由**钢构线**承担（buildFrame 里加了每层的 Z 向格线）——
       线是 1px，不会切任何人。
   实测（`probe.scanSpan()` 沿货物腰部横扫，见本文件末尾"实测"）：
     修复后货物自身连续段 ≥ 97% 横扫长度，最大外来段 ≤ 8px。

   ⚠ 推论：**不许**给空格/未建档再加回大 footprint，也**不许**把货物高度
      压到"头顶留大缝"——那两条各自都会把洞请回来。 */
const CARGO_H = 0.92;        /* 货物高 / 层距 → 1.656m；与上一层净空 0.144m */
const EMPTY_FOOT = 0.30;     /* 空格标记 footprint / 格距 → 0.34m */
const UNREG_FOOT = 0.45;     /* 未建档标记 footprint / 格距 → 0.50m */
const EMPTY_H = 0.06;        /* 空格标记厚 / 层距 → 0.11m */
const UNREG_H = 0.08;        /* 未建档标记厚 / 层距 → 0.14m */

/* 未选中层向底色混合的比例（0.92）+ 同时缩小 footprint（0.38）与高度（0.35）。
   这三个数是一起调的，按截图实测：
     · 0.78 / 0.55 —— 被隔离的层还是浅灰一片，反而**比选中层更亮**
       （亮色主题的背景是白的，向背景混＝变亮，方向搞反了）；
     · 0.92 / 0.38 —— 被隔离的层退成几乎看不见的小点，选中层是画面上唯一的实体，
       区别一眼可辨；但仍留一点影子，不会让人以为"这库只有一层"。 */
const DIM_MIX = 0.92;

/* 光照基准强度。
   `useLegacyLights` 在 r160 默认 false ⇒ 光强按物理单位解释，且 Lambert 的
   反射率要除 π，所以"环境光强度 = π 时前表面渲成声明色"。这个 π 是**公式**，
   下面再乘一个实测校准系数 LIGHT_GAIN（默认 1.00，量出来再改，见文件末尾"实测"）。 */
const LIGHT_CAL = Math.PI;
const LIGHT_GAIN = 1.00;

/* 相机初始姿态（度）。选这两个角度的理由：
   · 方位 42°：X 是列方向（13 列、最长边），Z 是排/深方向（约 10.8m）。
     0° 只能看到一排货架的"正脸"、像 2D；90° 只看到端头。
     42° 让最长边在画面上斜着走、同时露出巷道 —— 体量感来自最长边。
   · 仰角 27°：低于"层高 / 平面进深"的比例，才能看到顶面又不至于变俯视
     （再高就跟 2D 页重复了）。 */
const AZ_DEG = 42;
const EL_DEG = 27;

/* ---------------- iso（2.5D 等轴测·层块级）的几个常数 ----------------

   角度取**标准等轴测投影**的那一对：方位 45°、俯角 30°。
   为什么是这两个数字、不是"调好看"：
     · 45° 方位 = 长方体两条水平轴在画面上以**同样的角度**向左右分开，
       屏幕上前进 1m 在两个方向上投影长度相等 —— 这是"看起来是等轴测"的判据；
     · 30° 俯角 = 三个轴在屏幕上**等长**（真等轴测的标准解），
       也是工程轴测图的惯例，看的人都熟。
   为什么不让它转：等轴测的意义就是"角度固定、方向一致" ——
   同一个人在两次看图之间、两个人之间，"上/下/前/后"必须是同一件事。
   所以 iso 下左键旋转被禁用（滚轮缩放、右键平移保留，那两个不改变朝向）。 */
const ISO_AZ_DEG = 45;
const ISO_EL_DEG = 30;

/* 板厚 = 层高的 12%（0.12 × 1.8m ≈ 0.216m）。
   为什么是这个量级：板厚 0 就是一张纸，斜看会与格线糊成一块；板太厚则吃掉层间缝。
   12% 是这条约束的上界 —— 5 层叠起来总厚 1.08m，而层间空档还剩 1.58m，
   缝比板厚 7 倍多，远看是一摞**分开的板**而不是一根柱子。 */
const ISO_PLANK_T = 0.12;

/* 非聚焦层向底色混合的比例（iso 专用）。
   为什么不用逐格那个 DIM_MIX(0.92)：0.92 会把板压到几乎看不见，
   读者会以为"这库只剩 2 层" —— 而层数恰恰是这张图要说的信息。
   0.78 的效果是"还在、但明显退后"，实测在明暗两套主题下都还看得见板缝。 */
const ISO_DIM = 0.78;

/* 板面格线的**抽稀上限**：一行/一列最多画这么多根线。
   为什么必须抽稀：四向库 68 列，在 1400px 画布上列距约 20px，
   若每列画一条线还算勉强，但 68 条线 × 12 层 = 816 段，视觉上会连成灰块
   （线与线间距小于线宽的两倍就开始糊）。上限 16 → 每 5 列一条，
   读出来是"很多列"，而不是"一片灰"。A 库 13 列 < 16，一根不少全画。 */
const ISO_GRID_MAX = 16;
/* 取景留白：算出的"刚好装下"距离再乘 1.03。取 1.00 时最外层货格会贴着
   画布边缘，看着像被裁掉；取 1.10 又明显显小。
   实测（1440×900、A 库）：1.03 时物体占画布 61%×65%（宽×高）。
   再大就只能换角度了 —— 斜视角下长方体的投影包围盒天生填不满矩形画面，
   四个角一定有空的三角区，这不是取景算错。 */
const FIT_MARGIN = 1.03;

  /* 常量区结束，这里才敢用 AZ_DEG/EL_DEG 初始化相机姿态（见 view 的注释）。
     iso 下初值直接就是固定角，之后 frameAll 也不会改它。 */
  view.az = (isIso() ? ISO_AZ_DEG : AZ_DEG) * Math.PI / 180;
  view.el = (isIso() ? ISO_EL_DEG : EL_DEG) * Math.PI / 180;

/* 复用的临时对象：每格都 new 一个 Matrix4/Vector3 会在 520 格上产生大量垃圾，
   切层过滤时尤其明显（每切一次重算全部矩阵）。 */
const _m4 = new THREE.Matrix4();
const _q = new THREE.Quaternion();
const _s = new THREE.Vector3();
const _c = new THREE.Color();

/* 实测数字的出口（Playwright 验收脚本直接读它，不靠"看起来差不多"）。
   ⚠ 这些是**验收探针**，不是功能：只读不写业务状态。
     为什么要把它们暴露出来：WebGL 的像素读回不可靠（未开 preserveDrawingBuffer 时
     readPixels/drawImage 会返回"稳定但错"的值，本项目 ws_twin3d.js 有实测记录），
     所以验收改用"读真正上传给 GPU 的 instanceColor / 矩阵"来做判断 —— 那是真相。 */
const probe = {
  cells: 0, drawCalls: 0, triangles: 0, buildMs: 0, firstRenderMs: 0,
  frameColor: () => R && (R.frame || R.grid) ? '#' + (R.frame || R.grid).material.color.getHexString(THREE.SRGBColorSpace) : null,
  frameGeometry: () => {
    if (!R?.frame) return null;
    if (!R.frame.isInstancedMesh) return {kind: 'line'};
    const matrix = new THREE.Matrix4(), position = new THREE.Vector3(), rotation = new THREE.Quaternion(), scale = new THREE.Vector3();
    R.frame.getMatrixAt(0, matrix); matrix.decompose(position, rotation, scale);
    return {kind: 'solid', thickness: scale.x, count: R.frame.count};
  },
  layerVisible: 0, selIndex: -1, selCode: '', tokens: {},
  /* 库区地面带的段数（2026-11-12）。探针据此判断"库区真的建了几段"——
     没有这个数，探针只能断言"代码里有函数"，那证明不了屏上有东西。 */
  zoneBands: 0,
  /* 当前是不是"整片未建档"模式（验收/排查用：一眼看出画法为什么变了） */
  wholeUnreg: false, instances: 0,
  /* 当前投影模式（'persp' | 'iso'）。验收脚本据此决定该读哪一组探针：
     persp 读 matrixOf/facePoints/scanSpan，iso 读 layerBlocks()。 */
  projection: 'persp',
  /* ---------- iso 专属：层块自证 ----------
     为什么不复用 matrixOf(code)：iso 下没有"某一格"的实例，矩阵是"某一层板"的。
     硬用 matrixOf 会按 code 找到 index，再去读一个**别的层**的矩阵 ——
     数字有、看着像真的、结论全错。所以另开一个入口，明确按"层"读。
     返回的 colorHex 直接读 instanceColor 缓冲（真正喂给 GPU 的值），
     不是"我们打算用的颜色" —— 后者证明不了配色逻辑跑过。 */
  layerBlocks() {
    /* iso 专属：persp 下返回 null（那里的实例是格口，报成"层块"是造假数据）。
       persp 想知道"每层占多少"就自己从 stateCounts 或页面统计条读。 */
    if (!isIso()) return null;
    if (!R || !geo) return null;
    const out = {
      projection,
      layers: state.layerAgg.map((a) => ({ ...a })),
      planks: [],
      plankT: +(geo ? plankThickness() : 0).toFixed(3),
      gridLines: R.grid ? Math.round(R.grid.geometry.attributes.position.count / 2) : 0,
    };
    /* iso 下实例数 = 层数；每块板的矩阵/颜色都读回来 */
    const n = paintCount();
    const m = new THREE.Matrix4();
    const p = new THREE.Vector3();
    const q = new THREE.Quaternion();
    const s = new THREE.Vector3();
    const col = new THREE.Color();
    for (let i = 0; i < n; i++) {
      R.mesh.getMatrixAt(i, m);
      m.decompose(p, q, s);
      let colorHex = '';
      if (R.mesh.instanceColor) R.mesh.getColorAt(i, col);
      if (R.mesh.instanceColor) colorHex = '#' + col.getHexString(THREE.SRGBColorSpace);
      out.planks.push({
        layer: i + 1,
        bucket: (state.layerAgg[i] || {}).bucket || '',
        ratio: Math.round(((state.layerAgg[i] || {}).ratio || 0) * 1000) / 1000,
        occupied: (state.layerAgg[i] || {}).occupied || 0,
        total: (state.layerAgg[i] || {}).total || 0,
        y: Math.round(p.y * 1000) / 1000,
        size: [Math.round(s.x * 1000) / 1000, Math.round(s.y * 1000) / 1000,
          Math.round(s.z * 1000) / 1000],
        color: colorHex,
      });
    }
    /* 层间缝：相邻两块板的**底面 y 之差**减去板厚。>0 才是"分开的板" */
    out.gaps = [];
    for (let i = 1; i < out.planks.length; i++) {
      out.gaps.push(Math.round((out.planks[i].y - out.planks[i - 1].y
        - out.planks[i - 1].size[1]) * 1000) / 1000);
    }
    return out;
  },
  /* 把一个格口投影成屏幕坐标（CSS 像素，含页面偏移）：
     让验收脚本能"点第 3 层第 2 排第 7 列"，而不是瞎点画布中间。 */
  project(row, col, layer, depth, yOff) {
    if (!R || !geo) return null;
    const v = mappedCellPos(row, col, layer, depth);
    /* 取"这一格实体的中心"，不取底面（底面在格缝里，射线会从缝里穿过去）。
       ⚠ 三种形态的高度差很大（货物 1.66m / 未建档 0.14m / 空格 0.11m），
         所以半高**必须按这一格自己的形态取**：
           不传 yOff 时按格口状态查 bodyOf()；
           传错的半高（比如对空格用 cargoH/2）会把取样点抬到半空中，
           射线穿过去打到背景或后面的格子 —— 表现为"点不中"，且不报错。 */
    if (yOff === undefined) {
      const cell = state.cells.find((x) => x.row === row && x.col === col
        && x.layer === layer && x.depth === depth);
      yOff = cell ? bodyOf(cell).h / 2 : geo.cargoH / 2;
    }
    v.y += yOff;
    v.project(camera);
    const rect = els.canvas.getBoundingClientRect();
    return {
      x: rect.left + ((v.x + 1) / 2) * rect.width,
      y: rect.top + ((1 - v.y) / 2) * rect.height,
    };
  },
  /* 读回每态实例数：验证"520 格全在"，以及层过滤真正生效（其余变灰不是靠 opacity） */
  stateCounts() {
    const out = { free: 0, used: 0, locked: 0, unregistered: 0 };
    state.cells.forEach((c) => { out[c.state] = (out[c.state] || 0) + 1; });
    return out;
  },
  /* 找一个**当前真的看得见**的某状态格口，并给出屏幕坐标：验收脚本据此在已知格口上
     取像素，而不是靠"画面上看起来最蓝的那块"。
     为什么要判可见：透视下这个格口可能被前面几层的格子挡住，取样会取到别人的颜色
     —— 那会得出"配色错了"的假结论。判据就用拾取本身（Raycaster 命中它自己）。
     iso 下返回 null：那模式下画的是整层板，"某个格口可见"不是它能回答的问题。 */
  findState(want) {
    if (isIso()) return null;
    for (let i = 0; i < state.cells.length; i++) {
      const c = state.cells[i];
      if (c.state !== want) continue;
      const p = probe.project(c.row, c.col, c.layer, c.depth, bodyOf(c).h / 2);
      if (!p) continue;
      if (pickAt(p.x, p.y) !== i) continue;          /* 被挡 → 换一个 */
      return {
        code: c.code, row: c.row, col: c.col, layer: c.layer, depth: c.depth,
        x: Math.round(p.x), y: Math.round(p.y),
      };
    }
    return null;
  },
  /* 指定方位/仰角重新取景（验收脚本用它扫"哪个角度铺得最满"；
     也让人工评审能复现某个角度）。
     ⚠ iso 下**故意返回 null**：等轴测的角度是"固定"这个设计本身的一部分，
     允许探针改角度 = 允许出一个"不是等轴测的等轴测截图"，那种通过没有意义。 */
  setView(azDeg, elDeg) {
    if (!geo || isIso()) return null;
    const a = azDeg * Math.PI / 180;
    const e = elDeg * Math.PI / 180;
    setViewCamera(new THREE.Vector3(0, 0, 0), a, e,
                  fitDistance(geo.size, a, e, camera));
    render();
    return probe.cameraInfo();
  },
  /* 相机现状（取景是否真的"铺满"要靠它量，不能靠看截图猜）。
     fillW/fillH = 520 个格口投影后的包围盒占画布的百分比。
     iso 下没有 fov（正交相机没有视场角这个概念），改报 halfH/zoom ——
     拿一个不存在的数糊过去，量的人就会当成"fov 丢了"，白跑一轮。 */
  cameraInfo() {
    if (!R || !camera) return null;
    const rect = els.canvas.getBoundingClientRect();
    let x0 = Infinity; let x1 = -Infinity; let y0 = Infinity; let y1 = -Infinity;
    state.cells.forEach((c) => {
      const p = probe.project(c.row, c.col, c.layer, c.depth);
      if (!p) return;
      x0 = Math.min(x0, p.x); x1 = Math.max(x1, p.x);
      y0 = Math.min(y0, p.y); y1 = Math.max(y1, p.y);
    });
    const out = {
      projection,
      dist: Math.round(view.dist * 100) / 100,
      minDist: Math.round(view.minDist * 100) / 100,
      maxDist: Math.round(view.maxDist * 100) / 100,
      azDeg: Math.round(view.az * 180 / Math.PI),
      elDeg: Math.round(view.el * 180 / Math.PI),
      aspect: Math.round(camera.aspect * 1000) / 1000,
      canvas: { w: Math.round(rect.width), h: Math.round(rect.height) },
      fillW: Math.round(((x1 - x0) / rect.width) * 1000) / 10,
      fillH: Math.round(((y1 - y0) / rect.height) * 1000) / 10,
    };
    if (camera.isOrthographicCamera) {
      out.halfH = Math.round(orthoHalfH * 100) / 100;      /* 视锥半高（世界单位） */
      out.zoom = Math.round(camera.zoom * 1000) / 1000;
      out.visibleHalfH = Math.round(view.dist * 100) / 100; /* = 画面上可见的世界半高 */
      out.refDist = Math.round(view.refDist * 100) / 100;
    } else {
      out.fov = camera.fov;
    }
    return out;
  },
  /* 读回某一状态**真正上传给 GPU** 的实例颜色（instanceColor 缓冲里的值）。
     为什么要这个通道：used/locked 全库只有 1~3 个格子，且都在货架内部被前面的
     空格挡住 —— 屏幕取样取不到（Raycaster 判定被遮挡）。而"实例色"是配色逻辑的
     最终产物，读它能把"配色对不对"和"这一格看不看得见"两件事分开验证。 */
  colorOfState(want) {
    /* iso 下返回 null：实例不再是格口，读第 i 个实例的颜色 = 读"第 i 层板"的颜色。
       这种"有数、看着像真的、答案全错"的通道比没有更危险 —— 所以直接堵死，
       iso 的配色自证走 layerBlocks()。 */
    if (isIso()) return null;
    if (!R || !R.mesh.instanceColor) return null;
    const i = state.cells.findIndex((c) => c.state === want);
    if (i < 0) return null;
    const a = R.mesh.instanceColor.array;
    /* instanceColor 里存的是**线性**值（working color space），
       转成 sRGB 十六进制才和 CSS token 可比。 */
    const col = new THREE.Color(a[i * 3], a[i * 3 + 1], a[i * 3 + 2]);
    return '#' + col.getHexString(THREE.SRGBColorSpace);
  },
  /* 把某个格口的**实例矩阵**拆成位置/缩放读回来。
     为什么要它：instanceColor 能证明"颜色对"，但证明不了"形状对" ——
     矩阵才是几何的真相。屏幕上看不对时，先读矩阵，能立刻分清是
     "矩阵算错"还是"矩阵对、被别的东西挡住了"。 */
    matrixOf(code) {
    /* iso：没有"某一格"的矩阵，按 code 找到的 index 会读到别的层 —— 堵死 */
    if (isIso()) return null;
    if (state.wholeUnreg) return null;
    if (!R || !R.mesh) return null;
    const i = state.cells.findIndex((c) => c.code === code);
    if (i < 0) return null;
    const m = new THREE.Matrix4();
    R.mesh.getMatrixAt(i, m);
    const p = new THREE.Vector3();
    const q = new THREE.Quaternion();
    const s = new THREE.Vector3();
    m.decompose(p, q, s);
    return {
      index: i, code,
      state: state.cells[i].state,
      pos: [+p.x.toFixed(3), +p.y.toFixed(3), +p.z.toFixed(3)],
      scale: [+s.x.toFixed(3), +s.y.toFixed(3), +s.z.toFixed(3)],
    };
  },
  /* 一个格口的实体尺寸（米）。验收脚本不该自己重算几何 —— 那会变成第二套真相，
     改了一处漏一处时，验收看起来"通过"但量的是错的东西。 */
  bodyAt(code) {
    if (isIso()) return null;      /* iso 不画格口，谈"这一格多大"没有意义 */
    const c = state.cells.filter((x) => x.code === code)[0];
    if (!c || !geo) return null;
    const b = bodyOf(c);
    return {
      foot: b.foot, h: +(b.h.toFixed(3)),
      w: +(geo.cellW * b.foot).toFixed(3), d: +(geo.cellD * b.foot).toFixed(3),
    };
  },
  /* 三个可见面的取样点（页坐标）：顶面 / +X 侧面 / +Z 正面 —— 用来量明暗。 */
    facePoints(code) {
    if (isIso()) return null;      /* 同上：没有格口实体，就没有"三个面" */
    if (state.wholeUnreg) return null;
    const c = state.cells.filter((x) => x.code === code)[0];
    if (!c || !geo) return null;
    const b = bodyOf(c);
    const base = mappedCellPos(c.row, c.col, c.layer, c.depth);
    const rect = els.canvas.getBoundingClientRect();
    const pick = (dx, dy, dz) => {
      const v = base.clone().add(new THREE.Vector3(dx, dy, dz));
      v.project(camera);
      return {
        x: Math.round(rect.left + ((v.x + 1) / 2) * rect.width),
        y: Math.round(rect.top + ((1 - v.y) / 2) * rect.height),
      };
    };
    return {
      /* 顶面取样点取**角上**而不是正中：正中会被自己那一格上一层的小标记压住
         （标记与格口同心），取正中会量到标记的颜色，得出"没有明暗"的假结论。
         角点位置 = 0.34 × 半格宽，既在顶面内、又在小标记之外。 */
      top: pick(geo.cellW * b.foot * 0.34, b.h - 0.02, geo.cellD * b.foot * 0.34),
      sideX: pick(geo.cellW * b.foot / 2 - 0.02, b.h * 0.5, 0),
      sideZ: pick(0, b.h * 0.5, geo.cellD * b.foot / 2 - 0.02),
    };
  },
  /* 沿实体高度横扫一条横线，返回"命中了谁、占多少像素"的连续段。
     这是"轮廓有没有被别的东西咬掉"的**机器判据**：
     格子自己那一段必须是连续的，中间不许插进别的 code。 */
    scanSpan(code, halfPx) {
    if (isIso()) return null;      /* 横扫线量的是格口轮廓，iso 没有格口轮廓 */
    if (state.wholeUnreg) return null;
    const c = state.cells.filter((x) => x.code === code)[0];
    if (!c || !geo) return null;
    const b = bodyOf(c);
    const half = halfPx || 90;
    const rect = els.canvas.getBoundingClientRect();
    const runs = [];
    const push = (who) => {
      const last = runs[runs.length - 1];
      if (last && last.code === who) last.px += 1;
      else runs.push({ code: who, px: 1 });
    };
    /* 三条线：实体高度的 25% / 50% / 75%（避开顶棱与底棱） */
    [0.25, 0.5, 0.75].forEach((t) => {
      const y0 = mappedCellPos(c.row, c.col, c.layer, c.depth);
      y0.y += b.h * t;
      y0.project(camera);
      const py = Math.round(rect.top + ((1 - y0.y) / 2) * rect.height);
      const runsAt = [];
      for (let dx = -half; dx <= half; dx += 1) {
        const i = pickAt(rect.left + ((y0.x + 1) / 2) * rect.width + dx, py);
        const who = i < 0 ? '—' : state.cells[i].code;
        const last = runsAt[runsAt.length - 1];
        if (last && last.code === who) last.px += 1;
        else runsAt.push({ code: who, px: 1 });
      }
      runs.push({ atH: t, y: py, runs: runsAt });
    });
    return runs;
  },
  /* 整库在屏幕上的包围盒（CSS 像素，页坐标）。验收"模型有没有被两侧面板盖住"
     只能用它量：模型是按可视区取景的，但到底落在哪几个像素上，得真投影一遍。 */
  modelBox() {
    if (!R || !geo) return null;
    const rect = els.canvas.getBoundingClientRect();
    /* iso 下被画出来的是"板栈"，不是 geo.size.y（那是顶格货物顶面）——
       量错了会得出"模型上方空了 1.4m"这种假结论。 */
    const m = isIso() ? isoMetrics() : null;
    const hx = geo.size.x / 2;
    const hy = m ? m.h / 2 : geo.size.y / 2;
    const hz = geo.size.z / 2;
    const cy = m ? m.cy : 0;
    let x0 = Infinity; let x1 = -Infinity; let y0 = Infinity; let y1 = -Infinity;
    for (const sx of [-1, 1]) {
      for (const sy of [-1, 1]) {
        for (const sz of [-1, 1]) {
          const v = new THREE.Vector3(hx * sx, cy + hy * sy, hz * sz).project(camera);
          const px = rect.left + ((v.x + 1) / 2) * rect.width;
          const py = rect.top + ((1 - v.y) / 2) * rect.height;
          x0 = Math.min(x0, px); x1 = Math.max(x1, px);
          y0 = Math.min(y0, py); y1 = Math.max(y1, py);
        }
      }
    }
    return { left: Math.round(x0), right: Math.round(x1), top: Math.round(y0), bottom: Math.round(y1) };
  },
  /* 按**面积**统计：在这个格口投影包围盒内做网格采样，谁占了多少像素。
     为什么要有面积口径：横扫线只能说明"某一条线上被插了几像素"，
     而"这一块到底被咬掉多少"要看面积。判据：own ≥ 80% 才算"读得出是一个整体"。 */
    scanArea(code, step) {
    if (isIso()) return null;      /* 面积口径量的也是"格口被咬掉多少"，与 iso 无关 */
    if (state.wholeUnreg) return null;
    const c = state.cells.filter((x) => x.code === code)[0];
    if (!c || !geo) return null;
    const b = bodyOf(c);
    const base = mappedCellPos(c.row, c.col, c.layer, c.depth);
    const rect = els.canvas.getBoundingClientRect();
    const proj = (dx, dy, dz) => {
      const v = base.clone().add(new THREE.Vector3(dx, dy, dz));
      v.project(camera);
      return {
        x: rect.left + ((v.x + 1) / 2) * rect.width,
        y: rect.top + ((1 - v.y) / 2) * rect.height,
      };
    };
    /* 取实体 8 个角点的屏幕包围盒 */
    const xs = [];
    const ys = [];
    [0, b.h].forEach((dy) => {
      [-1, 1].forEach((sx) => {
        [-1, 1].forEach((sz) => {
          const q = proj(sx * geo.cellW * b.foot / 2, dy, sz * geo.cellD * b.foot / 2);
          xs.push(q.x); ys.push(q.y);
        });
      });
    });
    const x0 = Math.min(...xs); const x1 = Math.max(...xs);
    const y0 = Math.min(...ys); const y1 = Math.max(...ys);
    const st = step || 4;
    const tally = {};
    let total = 0;
    for (let y = y0; y <= y1; y += st) {
      for (let x = x0; x <= x1; x += st) {
        const i = pickAt(x, y);
        const who = i < 0 ? '—' : state.cells[i].code;
        tally[who] = (tally[who] || 0) + 1;
        total += 1;
      }
    }
    const own = tally[code] || 0;
    const foreign = Object.entries(tally)
      .filter(([k]) => k !== code)
      .sort((a, b2) => b2[1] - a[1])
      .slice(0, 3)
      .map(([k, n]) => ({ code: k, pct: Math.round((n / total) * 100) }));
    return { ownPct: Math.round((own / total) * 100), samples: total, foreign };
  },
  /* 射线诊断：InstancedMesh 的包围球 + 从某点发出的射线是否与它相交。
     为什么要这个：拾取"莫名返回 -1"时，第一个要排除的就是包围球把射线整个拒掉
     （InstancedMesh.raycast 有一句 `ray.intersectsSphere(boundingSphere)` 的早退，
     球是按**当时的**实例矩阵算的，之后改矩阵它不会自动重算）。 */
  rayInfo(x, y) {
    if (!R || !R.mesh) return null;
    const rect = els.canvas.getBoundingClientRect();
    const ndc = new THREE.Vector2(
      ((x - rect.left) / rect.width) * 2 - 1,
      -((y - rect.top) / rect.height) * 2 + 1);
    const ray = new THREE.Raycaster();
    ray.setFromCamera(ndc, camera);
    if (!R.mesh.boundingSphere) R.mesh.computeBoundingSphere();
    const bs = R.mesh.boundingSphere;
    return {
      center: [+bs.center.x.toFixed(2), +bs.center.y.toFixed(2), +bs.center.z.toFixed(2)],
      radius: +bs.radius.toFixed(2),
      intersectsSphere: ray.ray.intersectsSphere(bs),
      hits: ray.intersectObject(R.mesh, false).length,
    };
  },
  /* 屏幕上某点当前命中谁（页坐标）。诊断"这块白色是哪来的"时用它 ——
     比看截图猜快得多，而且结论可复现。 */
  whoAt(x, y) {
    /* iso：命中返回的是**层**，形状与格口不同 —— 用 layerBlocks() 查那一层 */
    if (isIso()) return probe.pickLayerAt(x, y);
    const i = pickAt(x, y);
    if (i < 0) return null;
    const c = state.cells[i];
    return { code: c.code, state: c.state, layer: c.layer, row: c.row, col: c.col, depth: c.depth };
  },
  /* iso 专用拾取：屏幕上某点 → 那一层板（诊断用；页面走 pickAt）。
     为什么另起名字：whoAt 的返回里 code/row/col 都是"格口"语义，
     iso 下这些字段一个都不成立，硬塞空串会让人以为"格口没编号"。 */
  pickLayerAt(x, y) {
    if (!isIso()) return null;
    const i = pickAt(x, y);
    if (i < 0) return null;
    const layer = i + 1;
    const agg = state.layerAgg[i] || {};
    return {
      layer,
      reason: 'layer-block',
      bucket: agg.bucket || '',
      ratio: Math.round((agg.ratio || 0) * 1000) / 1000,
      occupied: agg.occupied || 0,
      total: agg.total || 0,
    };
  },
  /* 把相机对准某个格口并拉近（诊断/演示用：验证"到底是形状错还是被遮挡"）。
     iso 下返回 null：等轴测角度固定，本就没有"凑近看某一格"这个动作。 */
  focus(code, dist) {
    if (isIso()) return null;
    if (!geo) return null;
    const c = state.cells.filter((x) => x.code === code)[0];
    if (!c) return null;
    const p = mappedCellPos(c.row, c.col, c.layer, c.depth);
    p.y += bodyOf(c).h / 2;
    setViewCamera(p, view.az, view.el, dist || 6, 0.5, Math.max(view.maxDist, 400));
    render();
    return probe.cameraInfo();
  },
};

/* 探针自报投影模式：验收脚本不猜，直接读它。
   （上面那些逐格探针在 iso 下一律返回 null，见各自函数首行的 iso 判断） */
probe.projection = projection;

/* ==========================================================================
   一、CSS token → 可用的颜色值
   ========================================================================== */

/* ## 为什么这里自己解析颜色，而不是让浏览器解析

   内核**不许碰 DOM**（判据：本文件 grep 不到任何 DOM 查询/读取 API），
   所以不能像页面里那样"画进 1×1 canvas 再读像素"。
   而 `new THREE.Color('oklch(...)')` 在 r160 里直接抛 "Unknown color"，
   本项目主题底色恰恰是 oklch()（mes_theme.css 的 --color-base-*）。

   所以这里做**纯数学解析**：hex / rgb() / rgba() / oklch() / oklab()。
   oklab→线性 sRGB 用的是 Björn Ottosson 的官方矩阵，再用标准 sRGB 传输函数
   编码回 8 位码值 —— 与浏览器 canvas 那条路的结果对得上（实测见文件末尾）。
   token 字符串本身由**页面壳**通过 readToken 回调给（读 CSS 变量是页面的事）。 */

/** 线性 sRGB → 8 位码值（标准传输函数，与浏览器一致） */
function encodeSrgb(v) {
  const c = Math.max(0, Math.min(1, v));
  const s = c <= 0.0031308 ? c * 12.92 : 1.055 * Math.pow(c, 1 / 2.4) - 0.055;
  return Math.round(s * 255);
}

/** oklch(L C H) / oklab(L a b) → [r,g,b]（0-255），解析不了返回 null */
function parseOklabFamily(raw) {
  const isLch = /^oklch\(/i.test(raw);
  const isLab = /^oklab\(/i.test(raw);
  if (!isLch && !isLab) return null;
  const nums = String(raw).replace(/^[^(]*\(/, '').replace(/[),/]/g, ' ').trim().split(/\s+/);
  if (nums.length < 3) return null;
  const pick = (v) => (/%$/.test(v) ? parseFloat(v) / 100 : parseFloat(v));
  const L = pick(nums[0]);
  let a;
  let bb;
  if (isLch) {
    const C = parseFloat(nums[1]);
    const H = parseFloat(nums[2]) * Math.PI / 180;
    a = C * Math.cos(H);
    bb = C * Math.sin(H);
  } else {
    a = parseFloat(nums[1]);
    bb = parseFloat(nums[2]);
  }
  if (![L, a, bb].every((v) => Number.isFinite(v))) return null;
  /* Björn Ottosson, "A perceptual color space for image processing"（oklab → LMS'） */
  const l_ = L + 0.3963377774 * a + 0.2158037573 * bb;
  const m_ = L - 0.1055613458 * a - 0.0638541728 * bb;
  const s_ = L - 0.0894841775 * a - 1.2914855480 * bb;
  const l3 = l_ * l_ * l_;
  const m3 = m_ * m_ * m_;
  const s3 = s_ * s_ * s_;
  const r = 4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3;
  const g = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3;
  const b = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3;
  return [encodeSrgb(r), encodeSrgb(g), encodeSrgb(b)];
}

/** 任意 CSS 颜色字符串 → [r,g,b]（0-255）。只认本项目实际用到的四种写法。 */
function parseCssColor(raw) {
  if (!raw) return null;
  const s0 = String(raw).trim();
  let m = /^#([0-9a-f]{3})$/i.exec(s0);
  if (m) {
    const h = m[1];
    return [0, 1, 2].map((i) => parseInt(h[i] + h[i], 16));
  }
  m = /^#([0-9a-f]{6})$/i.exec(s0);
  if (m) {
    const h = m[1];
    return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
  }
  m = /^rgba?\(([^)]+)\)$/i.exec(s0);
  if (m) {
    const parts = m[1].split(/[,/\s]+/).filter(Boolean).map(parseFloat);
    if (parts.length >= 3) return parts.slice(0, 3).map((v) => Math.round(v));
    return null;
  }
  return parseOklabFamily(s0);
}

/** token 名 → THREE.Color。token 字符串由壳的 readToken 提供（内核不读 DOM）。 */
function tokenColor(name, fallbackHex) {
  const raw = (readToken(name) || '').trim() || fallbackHex;
  const rgb = parseCssColor(raw) || parseCssColor(fallbackHex);
  return new THREE.Color(`rgb(${rgb[0]},${rgb[1]},${rgb[2]})`);
}

/* 向底色混合 = "低透明度"的等价实现。
   为什么不用 material.transparent + opacity：InstancedMesh **共享一个材质**，
   改 opacity 会把 520 格一起改掉（任务书点名的坑）。
   混出来的实色看着仍然"淡"，且不必开混合、不掉帧。

   ⚠ **必须在 sRGB 空间混，不能用 THREE.Color.lerp**。
   three 的 Color 内部存的是**线性**值，lerp 在线性空间做插值，结果是
   "同一个 t 在明暗两套主题下观感完全不同"（实测：
     t=0.80 时，日间 free 渲成 #e7e7e8（白底几乎看不见），
              夜间 free 渲成 #77787c（深底上一大片中灰、压过占用色）。
   同一句"低透明"，两套主题给出两种对比 —— 这不是配色问题，是插值空间错了。
   按 sRGB 通道直接插值（与 CSS `color-mix(in srgb, …)` 等价），
   两套主题才得到**同等视觉强度**的"淡"。 */
function mixSrgb(a, b, tB) {
  const ha = a.getHex(THREE.SRGBColorSpace);
  const hb = b.getHex(THREE.SRGBColorSpace);
  const ch = (h, shift) => (h >> shift) & 255;
  const rgb = [16, 8, 0].map((shift) => (
    Math.round(ch(ha, shift) * (1 - tB) + ch(hb, shift) * tB)
  ));
  return new THREE.Color().setHex((rgb[0] << 16) | (rgb[1] << 8) | rgb[2],
                                  THREE.SRGBColorSpace);
}

function readColors() {
  /* 与 wms_grid.js::readColors 读同一批 token、同样带 fallback：
     两页的颜色语义必须一致，否则"蓝色=占用"这件事在两页上就不成立了。
     ⚠ --info 在 mes_theme.css 里**没有定义**（只有 daisy_bridge.css 定义了，
       而本页与 2D 页都不引那个文件），所以 fallback #3b82f6 是实际生效值 ——
       与 2D 页 canvas 里的占用色逐字节相同。 */
  const bg = tokenColor('--panel', '#ffffff');
  colors = {
    bg,
    used: tokenColor('--info', '#3b82f6'),
    locked: tokenColor('--error', '#dc2626'),
    text: tokenColor('--text', '#111827'),
    line: tokenColor('--line', '#e5e7eb'),
    accent: tokenColor('--accent', '#7c3aed'),
  };
  /* free：中性灰。**不用绿色** —— 空闲格占多数，铺成一片绿会把"哪里有货"淹掉
     （2D 页同一条理由）。
     混 0.62（= 82%→62%，比第一版压深一档）：第一版 #d4d5d8 铺在白底上，
     与 --panel 的 WCAG 对比度只有 **1.48:1**（算出「几乎看不见」是量出来的，不是感觉），
     压深后约 **2.5:1**（实测值见文件末尾）。没压到 3:1 是刻意的：
     空闲格是"什么都没有"的记号，而多数格都是空闲 —— 铺到 3:1 会变成一屏最抢眼的东西，
     且会与「未建档」的灰撞色。3:1 只给"有东西"的三态（占用/锁定/未建档）。 */
  colors.free = mixSrgb(colors.text, bg, 0.62);
  /* unregistered：明显更重的灰（缺口必须看得见）。混 0.40 → 日约 #70747a、
     夜约 #909499，两套主题下都在 4.4:1 以上（实测值见文件末尾）。 */
  colors.unregistered = mixSrgb(colors.text, bg, 0.40);
  colors.absent = mixSrgb(colors.text, bg, 0.62);
  colors.damaged = colors.locked.clone();
  /* 悬停提亮用白，选中用强调色：选中态必须在任何主题、任何底色上都跳得出来 */
  colors.hot = new THREE.Color('#ffffff');
  colors.sel = colors.accent;

  /* ---------------- iso 层块的三档板面色 ----------------
     三档 = 空层 / 半层(<50%) / 满层(≥50%)。**全部从已有 token 派生**，
     没有新增一个写死的色值 —— 这条是硬约束（换主题时板面必须跟着变）：
       empty = --text 向 --panel 混 0.78  → 极淡的中性灰（"这层没东西"）
       half  = --info 向 --panel 混 0.52  → 淡蓝（"有点货"）
       full  = --info 本身               → 与 2D 页的"占用蓝"逐字节同色
     为什么"空/半"都用混合、只有"满"用原色：混合比例就是**视觉强度**，
     而强度必须对应"信息重要性"。满层是全屏最该被看见的东西（哪层塞满了要爆仓），
     它用纯 token 色；空层是背景信息，混到接近底色；半层居中。
     三档在明暗两套主题下都能区分吗：能。混合方向永远朝当前底色，
     所以日间是"白→淡蓝→蓝"，夜间是"黑→暗蓝→亮蓝"，都是同一根明度轴。 */
  colors.layerEmpty = mixSrgb(colors.text, colors.bg, 0.78);
  colors.layerHalf = mixSrgb(colors.used, colors.bg, 0.52);
  colors.layerFull = colors.used.clone();

  /* 探针：把"最终喂给 GPU 的颜色"记下来（验收脚本用它证伪"颜色写死"）。
     例：日间 locked 应当等于主题的 --warn（#d97706）；夜间变成 #fbbf24。
     如果哪次看到它恒等于 #f59e0b（我们写在 fallback 里的值），
     说明 token 没读到、落回了兜底色 —— 换主题时货格颜色就不会跟着变。 */
  probe.tokens = {
    used: '#' + colors.used.getHexString(),
    locked: '#' + colors.locked.getHexString(),
    free: '#' + colors.free.getHexString(),
    unregistered: '#' + colors.unregistered.getHexString(),
    bg: '#' + colors.bg.getHexString(),
    /* iso 三档板面色也报出来：把 --info / --panel 改成别的色，
       这三个值必须跟着变 —— 否则就是"板面色写死了"，而截图上看不出来 */
    layerEmpty: '#' + colors.layerEmpty.getHexString(),
    layerHalf: '#' + colors.layerHalf.getHexString(),
    layerFull: '#' + colors.layerFull.getHexString(),
  };
}

/* ==========================================================================
   二、几何：坐标换算的**唯一**入口
   ========================================================================== */

/**
 * 按库规格建一套几何。返回对象里的 `cellPos()` 是全页唯一的坐标换算函数。
 *
 * 轴向约定（库内局部坐标，与 §1.6 坐标链同构）：
 *   X = 列（沿库长）      Y = 层（向上）      Z = 排 → 深（沿库深）
 *
 * Z 上的排布（**示意级**，写在这里免得被当实测）：
 *   每 ROWS_PER_BLOCK(=2) 排贴成一个双深块（块内两排背靠背、无巷道），
 *   块与块之间留 AISLE_W 宽的巷道。A 库 4 排 → 2 块 → 1 条巷道。
 */
function makeGeo(lib) {
  const cols = Math.max(1, Math.round(+lib.cols || 0));
  const rows = Math.max(1, Math.round(+lib.rows || 0));
  const depths = Math.max(1, Math.round(+lib.depths || 0));
  const levels = Math.max(1, Math.round(+lib.levels || 0));

  /* ---------------- 米制节距（2026-11-12） ----------------
     原来是三个写死的常量（1.30 / 1.20 / 1.80）。现在改读 `library` 下发的
     `bay_width / row_depth / layer_height / aisle_width` —— 它们由后端从
     "库房宽 ÷ 列数""单排进深""库房高 ÷ 层数"派生，**派生公式只在后端一处**。

     缺省回落原常量：常量回落路径（表空、迁移没跑）与老数据都要能画，
     且回落值等于原值 → "没配 = 老样子"，不会因为这次改动让已有库突然变形。

     为什么值得改：参数里的库房宽深高原先对 3D 完全无效（改完画面不动），
     用户会以为"保存失败"。现在格口形状（宽:深:层高的比例）跟着参数走。 */
  const bayW = Number.isFinite(+lib.bay_width) && +lib.bay_width > 0 ? +lib.bay_width : COL_PITCH;
  const rowD = Number.isFinite(+lib.row_depth) && +lib.row_depth > 0 ? +lib.row_depth : DEPTH_PITCH;
  const layerH = Number.isFinite(+lib.layer_height) && +lib.layer_height > 0 ? +lib.layer_height : LEVEL_PITCH;
  const aisleW = Number.isFinite(+lib.aisle_width) && +lib.aisle_width > 0 ? +lib.aisle_width : AISLE_W;

  const cellW = bayW * FOOTPRINT;      /* 一格宽（米） */
  const cellD = rowD * FOOTPRINT;      /* 一格深（米） */
  const blockSpan = depths * rowD;     /* 一排货架的进深（A 库 = 2×2.4 = 4.8m） */
  const blockPitch = ROWS_PER_BLOCK * blockSpan + aisleW;

  /* 未居中的原始坐标（左下后角为原点）。叫 raw 是提醒：**外部一律用 cellPos**。 */
  function rawPos(row, col, layer, depth) {
    const blk = Math.floor((row - 1) / ROWS_PER_BLOCK);
    const inBlk = (row - 1) % ROWS_PER_BLOCK;
    return {
      x: (col - 1) * bayW,
      y: (layer - 1) * layerH,
      z: blk * blockPitch + inBlk * blockSpan + (depth - 1) * rowD,
    };
  }

  const far = rawPos(rows, cols, levels, depths);
  const size = {
    x: far.x + cellW,
    y: (levels - 1) * layerH + layerH * CARGO_H,  /* 顶格货物的顶面 */
    z: far.z + cellD,
  };
  const center = { x: size.x / 2, y: size.y / 2, z: size.z / 2 };

  /* ★ 全页唯一的坐标换算。画 / 拾取 / 相机 / 选中框都调它。 */
  function cellPos(row, col, layer, depth) {
    const p = rawPos(row, col, layer, depth);
    return new THREE.Vector3(p.x - center.x, p.y - center.y, p.z - center.z);
  }

  return {
    cols, rows, depths, levels,
    cellW, cellD, center, size,
    /* 库区色带要用：一列的跨度与整库长 */
    bayW, rowD, layerH,
    cargoH: layerH * CARGO_H,
    emptyH: layerH * EMPTY_H,
    unregH: layerH * UNREG_H,
    blockSpan, blockPitch,
    cellPos,
  };
}

/* ==========================================================================
   三、相机控制器（OrbitCam）
   --------------------------------------------------------------------------
   为什么自己写：vendor 里没有 OrbitControls（见文件头"依赖"）。
   行为对齐 OrbitControls 默认手感：
     左键 / 单指拖   → 绕 target 旋转（球坐标 az / el）
     滚轮 / 双指捏   → 沿视线推拉（改 dist，不是改 fov —— 改 fov 会变透视强度）
     右键 / 中键 / 双指拖 → 平移 target
     方向键旋转、+/- 缩放、Home 复位、Esc 取消选中（键盘可达：鼠标坏了也能看）
   不加阻尼动画：阻尼需要常驻 rAF 循环，而本页刻意 on-demand 渲染。
   ========================================================================== */

class OrbitCam {
  constructor(camera3, dom) {
    this.camera = camera3;
    /* 交互总闸。为什么用标志而不是解绑监听：解绑要保存每个 handler 的引用，
       而重建 canvas 会丢 WebGL 上下文与已上传的 instanceColor（四向库 6528 个）。
       代价：禁用后监听仍在，只是进函数第一行就 return。 */
    this.enabled = true;
    this.dom = dom;
    this.target = new THREE.Vector3();
    this.az = (isIso() ? ISO_AZ_DEG : AZ_DEG) * Math.PI / 180;
    this.el = (isIso() ? ISO_EL_DEG : EL_DEG) * Math.PI / 180;
    this.dist = 30;
    this.minDist = 1;
    this.maxDist = 400;
    /* iso：**锁住旋转**。等轴测的全部价值在"角度固定、方向一致"——
       允许左键转，两张截图之间"哪边是前"就变了，读者得重新认一遍方向。
       注意只锁旋转：滚轮缩放/右键平移不改变朝向，保留（那两个是"看哪儿"，
       不是"从哪个方向看"）。 */
    this.lockRotate = isIso();
    /* 正交专用：视锥半高取景基准（缩放比 = refDist / dist）与相机后退常数 */
    this.refDist = 30;
    this.pull = 200;
    this.onChange = function () {};
    this.onTap = function () {};
    this.onReset = function () {};

    this._ptrs = new Map();     /* pointerId → 最近位置（多指） */
    this._mode = null;          /* 'rotate' | 'pan' | 'pinch' */
    this._last = { x: 0, y: 0 };
    this._down = null;          /* 按下点/时间/按钮，用来区分"点击"和"拖拽" */
    this._pinch = null;
    this._bind();
  }

  /** 设定姿态并画一帧（初次取景、复位按钮都走它） */
  set(target, az, el, dist) {
    if (target) this.target.copy(target);
    if (az !== undefined) this.az = az;
    if (el !== undefined) this.el = el;
    if (dist !== undefined) this.dist = dist;
    this.apply();
  }

  apply() {
    /* 极角夹在 (-10°, 89.9°]：越过 90° 相机翻到地板下面（up 反向会镜像），
       负角钻到地面以下。上限留 0.02rad 而不是 0，是为了不落在万向节死锁边界上。 */
    const elMax = Math.PI / 2 - 0.02;
    const elMin = -10 * Math.PI / 180;
    this.el = Math.min(elMax, Math.max(elMin, this.el));
    this.dist = Math.min(this.maxDist, Math.max(this.minDist, this.dist));
    /* ⚠ 正交相机的位置**不参与取景**：换成 this.dist 会把相机推到模型里，
       然后近裁剪面把模型切掉（画面表现为"模型少了一半"，且不报错）。
       所以正交一律用固定的 this.pull 后退，远近只由 zoom 表达。 */
    const d = this.camera.isOrthographicCamera ? this.pull : this.dist;
    const ce = Math.cos(this.el);
    this.camera.position.set(
      this.target.x + d * ce * Math.cos(this.az),
      this.target.y + d * Math.sin(this.el),
      this.target.z + d * ce * Math.sin(this.az),
    );
    this.camera.lookAt(this.target);
    if (this.camera.isOrthographicCamera) {
      /* zoom = 取景基准 / 当前值：滚轮改的仍是 dist，于是"缩放"在两套投影下
         是同一个变量、同一套夹取、同一份手感，只有最后一步映射不同。 */
      const ref = this.refDist > 0 ? this.refDist : this.dist;
      this.camera.zoom = (this.dist > 0) ? ref / this.dist : 1;
      this.camera.updateProjectionMatrix();
    }
    this.onChange();
  }

  rotate(daz, del) {
    /* iso：旋转被锁死（连键盘方向键也走这里，一起挡住）。
       为什么在这里挡而不是在调用处挡：旋转的入口有指针、键盘两处，
       在入口各挡一次就会漏一处 —— 而漏了的那处只在用键盘时显形。 */
    if (this.lockRotate) return;
    this.az += daz;
    this.el += del;
    this.apply();
  }

  dolly(factor) {
    this.dist *= factor;
    this.apply();
  }

  /** 平移：把屏幕像素位移换成世界位移（按当前"可见高度"算，手感恒定） */
  pan(dx, dy) {
    const h = this.dom.clientHeight || 1;
    /* 透视：可见半高 = tan(fov/2) × 距离；
       正交：可见半高**就是** dist（见文件头 view.refDist 的注释）。
       混用会让正交下的平移快得离谱（fov 在正交相机上是 undefined，
       算式变成 NaN，目标点直接飞走 —— 表现为"右键一拖，模型没了"）。 */
    const halfH = this.camera.isOrthographicCamera
      ? this.dist
      : Math.tan(this.camera.fov * Math.PI / 360) * this.dist;
    const worldPerPx = 2 * halfH / h;
    const right = new THREE.Vector3(1, 0, 0).applyQuaternion(this.camera.quaternion);
    const up = new THREE.Vector3(0, 1, 0).applyQuaternion(this.camera.quaternion);
    this.target.addScaledVector(right, -dx * worldPerPx);
    this.target.addScaledVector(up, dy * worldPerPx);
    this.apply();
  }

  _pinchInfo() {
    const pts = Array.from(this._ptrs.values());
    if (pts.length < 2) return null;
    const d = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) || 1;
    return { d, mx: (pts[0].x + pts[1].x) / 2, my: (pts[0].y + pts[1].y) / 2 };
  }

  _bind() {
    const d = this.dom;

    /* 右键拖拽要用来平移，不能弹出系统菜单 */
    d.addEventListener('contextmenu', (e) => e.preventDefault());

    d.addEventListener('pointerdown', (e) => {
      if (!this.enabled) return;
      d.focus({ preventScroll: true });     /* 点一下画布就能用方向键（键盘可达） */
      try { d.setPointerCapture(e.pointerId); } catch (err) { /* 老浏览器忽略 */ }
      this._ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (this._ptrs.size === 1) {
        /* 左键旋转；右键 / 中键 / shift+左键 平移（与 OrbitControls 默认一致）。
           ⚠ iso 下 lockRotate，左键**不做任何事**（mode = null），但仍然记 _down，
           否则松手时判不出"点击"—— 表现为"iso 下点层块没反应"。
           为什么不做成"左键改成平移"：等轴测里拖左键会平移，用户会以为图在飘；
           不如"按住不动"，让"这张图不能转"这件事从交互上直接说清楚。 */
        const wantPan = (e.button === 2 || e.button === 1 || e.shiftKey);
        this._mode = wantPan ? 'pan' : (this.lockRotate ? null : 'rotate');
        this._last = { x: e.clientX, y: e.clientY };
        this._down = {
          x: e.clientX, y: e.clientY, t: performance.now(),
          moved: 0, button: e.button,
        };
      } else if (this._ptrs.size === 2) {
        this._mode = 'pinch';
        this._pinch = this._pinchInfo();
        this._down = null;                  /* 双指不判定为点击 */
      }
    });

    d.addEventListener('pointermove', (e) => {
      if (!this.enabled) return;
      if (!this._ptrs.has(e.pointerId)) return;
      this._ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });

      if (this._mode === 'pinch') {
        const now = this._pinchInfo();
        if (now && this._pinch) {
          this.dolly(this._pinch.d / now.d);            /* 捏开 = 靠近 */
          this.pan(now.mx - this._pinch.mx, now.my - this._pinch.my);
          this._pinch = now;
        }
        return;
      }
      const dx = e.clientX - this._last.x;
      const dy = e.clientY - this._last.y;
      this._last = { x: e.clientX, y: e.clientY };
      if (this._down) this._down.moved += Math.abs(dx) + Math.abs(dy);
      if (this._mode === 'pan') {
        this.pan(dx, dy);
      } else if (this._mode === 'rotate') {
        /* 旋转量与画布高度成反比（OrbitControls 的默认手感）：整屏拖动一次转一圈。
           为什么不用固定 rad/px：1366 一体机与 2560 大屏上"拖同样距离"应该转同样的角度，
           固定系数会让大屏转得过慢、小屏转得飞起。
           ⚠ 必须是 else-if：iso 下 _mode 是 null，写成 else 就会在"角度锁定"的
             模式下照样转起来 —— 锁形同虚设，而且没有任何报错。 */
        const k = (2 * Math.PI) / Math.max(1, this.dom.clientHeight);
        this.rotate(-dx * k, -dy * k);
      }
    });

    const end = (e) => {
      if (!this.enabled) return;
      const was = this._down;
      this._ptrs.delete(e.pointerId);
      /* 点击判定：位移 < 6px、< 500ms、且是左键。
         触摸屏没有 hover，**点击是拾取的唯一入口** —— 这里判错就等于"点不动"。 */
      if (was && was.button === 0 && was.moved < 6
          && performance.now() - was.t < 500) {
        this.onTap(e.clientX, e.clientY);
      }
      this._down = null;
      if (this._ptrs.size === 0) { this._mode = null; this._pinch = null; }
      else if (this._ptrs.size === 1) {
        /* 双指松开一根后继续单指旋转，不要卡住 */
        this._mode = 'rotate';
        const p = Array.from(this._ptrs.values())[0];
        this._last = { x: p.x, y: p.y };
      }
    };
    d.addEventListener('pointerup', end);
    d.addEventListener('pointercancel', end);

    d.addEventListener('wheel', (e) => {
      if (!this.enabled) return;
      e.preventDefault();          /* 不让整页跟着滚 */
      /* 指数缩放：滚轮"一格"在触控板和高精度鼠标上差很多，
         指数把两者统一成"感觉一样快"。 */
      this.dolly(Math.exp(e.deltaY * 0.0012));
    }, { passive: false });

    d.addEventListener('keydown', (e) => {
      if (!this.enabled) return;
      const step = 0.08;
      switch (e.key) {
        case 'ArrowLeft': this.rotate(-step, 0); break;
        case 'ArrowRight': this.rotate(step, 0); break;
        case 'ArrowUp': this.rotate(0, step); break;
        case 'ArrowDown': this.rotate(0, -step); break;
        case '+': case '=': this.dolly(0.9); break;
        case '-': case '_': this.dolly(1.1); break;
        case 'Home': this.onReset(); break;
        case 'Escape': this.onTap(-1, -1); break;   /* 取消选中，同 2D 页"点空白取消" */
        default: return;
      }
      e.preventDefault();
    });
  }
}

/* ==========================================================================
   四、场景：一个 InstancedMesh + 一点钢构
   ========================================================================== */

/* 场景里的对象一律从这里回收：geometry / material 不 dispose，换库几次显存就满了
   （大屏跑一夜就崩，本项目踩过）。renderer 与 camera **不重建**，
   因为 WebGLRenderer 换一个就等于申请第二个 GL 上下文，老的那个不会自己释放。 */
function disposeScene() {
  if (!R) return;
  R.scene.traverse((o) => {
    if (o.geometry) o.geometry.dispose();
    if (o.material) o.material.dispose();
  });
  R.scene.clear();
  R = null;
}

function buildScene() {
  disposeScene();
  readColors();

  const scene = new THREE.Scene();
  /* 背景用 --panel：与 2D 页画布所在面板同底色，两页并排看是一个系统 */
  scene.background = colors.bg.clone();

  /* ---------------- 灯光 ----------------
     环境光给整体亮度，方向光给方向差（否则每个立方体都是纯色平面）。
     强度都乘 LIGHT_CAL（=π，r160 的物理光照单位）—— 不乘就会渲成声明色的
     约 1/π（ws_twin3d.js 实测传递比 0.2932）。
     环境光 / 方向光的**比例**决定"有没有明暗"，绝对值决定"颜色准不准"。
     第一版把太阳压到 0.14（为了让渲染色等于声明色），代价是三个可见面的
     亮度只差 3~5% —— 大色块看上去是一张纯色平面（复核时被当成"没明暗"）。
     现在按下面这套解出来（屏幕朝相机的面 ≈ 声明色，顶面更亮、背面更暗）：
         正面(normal +Z, NdotL≈0.50) = a + 0.50s ≈ 1.00  → 与声明色一致
         顶面(normal +Y, NdotL≈0.75) = a + 0.75s ≈ 1.25  → 亮 25%
         侧面(normal +X, NdotL≈0.37) = a + 0.37s ≈ 0.87  → 暗 13%
     解得 a = 0.50、s = 1.01（都乘 LIGHT_CAL=π 转成 r160 的物理单位）。 */
  scene.add(new THREE.AmbientLight(0xffffff, 0.50 * LIGHT_CAL * LIGHT_GAIN));
  const sun = new THREE.DirectionalLight(0xffffff, 1.01 * LIGHT_CAL * LIGHT_GAIN);
  sun.position.set(6, 12, 8);
  scene.add(sun);

  /* ---------------- 货格 / 层块：一个 InstancedMesh = 一次 draw call ---------------- */
  /* 几何 1×1×1 且**底面移到 y=0**：这样每格只要 scale.y = 货物高度，
     不必再为每格算一次"中心 y"。层块（iso）用的是同一个几何，scale.y = 板厚。 */
  const boxGeo = new THREE.BoxGeometry(1, 1, 1);
  boxGeo.translate(0, 0.5, 0);

  /* 实例数（口径唯一来源 = paintCount）：逐格模式 = 格口数；
     整片未建档模式 = 层数；iso = 层数。
     三种画法都只有这**一个** InstancedMesh，所以 draw call 不随格口数增长。 */
  const count = Math.max(1, paintCount());
  /* 整片模式要"半透明灰板"：薄板叠 12 层，透出下面的层线才看得出"这是一座库"。
     depthWrite:false 是必须的 —— 否则前面那层板会把后面全挡住，叠出来是一块实心砖。
     ⚠ iso 的层块**不走这条路**：那里的板是"不透明、分色、留缝"的三维实体，
       透明叠层会把它压回一片灰。 */
  const meshMat = (state.wholeUnreg && !isIso())
    ? new THREE.MeshLambertMaterial({ transparent: true, opacity: 0.30, depthWrite: false })
    : new THREE.MeshLambertMaterial();
  const mesh = new THREE.InstancedMesh(boxGeo, meshMat, count);
  mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);   /* 切层/换主题会重写 */
  /* 不开阴影贴图：520 个实例的阴影在集显上很贵，而这块屏不靠阴影读信息 */
  mesh.castShadow = false;
  mesh.receiveShadow = false;
  mesh.frustumCulled = false;      /* 包围盒由我们管，关掉省一次误剔除的风险 */
  scene.add(mesh);

  /* 货架钢构（线框，1 个 draw call）。
     为什么加：只有一堆彩色方块看不出"这是货架"，钢构给出层与进深的参照。
     为什么用 LineSegments 而不是细圆柱 Mesh：520 格已经吃掉一次 draw call 预算，
     再上几百个 Mesh 会翻五倍；线段一次绘制、零光照。
     ⚠ iso 下**不画钢构**，改画"板面格线 + 四角立柱"（同样是一个 LineSegments，
       同样一次 draw call）。为什么：层块视图里满屏的立柱/横梁是最大的视觉竞争者，
       会盖过"板面颜色"这条核心信息（哪层空、哪层满）。 */
  const frame = isIso() ? null : buildFrame();
  if (frame) scene.add(frame);
  const grid = isIso() ? buildIsoGrid() : null;
  if (grid) scene.add(grid);

  /* 地面（1 个 draw call）：有地，立方体才"站"在地上，不像浮着。
     iso 下落在地**最底层板的底**上：用 -geo.size.y/2 的话，那块地会浮在板栈下方
     1.4m 处（geo.size.y 算的是"顶格货物顶面"，比板栈高），一眼能看出悬空。 */
  const ground = new THREE.Mesh(
    new THREE.PlaneGeometry(geo.size.x * 1.5, geo.size.z * 2.1),
    new THREE.MeshBasicMaterial({ color: mixSrgb(colors.bg, colors.line, 0.55) }),
  );
  ground.rotation.x = -Math.PI / 2;
  ground.position.y = isIso() ? (isoMetrics().bottom - 0.001) : (-geo.size.y / 2);
  scene.add(ground);

  /* 选中框：比格子大一圈（1.12），贴着面时不会与自己的面打架。
     ⚠ iso 下**不用它**（恒隐藏）：那模式里"选中"由板面色阶表达
       （见 paintLayerBlock），多一个外框不仅多一次 draw call（3 → 4），
       而且在 5 块板叠着时，外框会与本板/邻板的棱线打架，看不出框住的是哪一层。 */
  const selBox = new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1).translate(0, 0.5, 0)),
    new THREE.LineBasicMaterial({ color: colors.sel }),
  );
  selBox.visible = false;
  scene.add(selBox);

  R = { scene, mesh, frame, grid, ground, selBox };
  renderer.setClearColor(colors.bg, 1);
}


/**
 * 一个格口的**实体形态**（footprint 系数 + 高度）。
 *
 * 为什么抽成一个函数：画（矩阵）、选中框（外框）、拾取探针（取面的中心点）
 * 三处都要知道"这格有多大、多高"。三处各写一遍，改一处漏两处 ——
 * 而漏掉的表现是"框套不上实体""探针点在实体外面射线打穿"，都不报错。
 */
function bodyOf(cell) {
  /* ⚠ 只有"有货"可以铺满格口（foot=1）。空格/未建档必须是小片，
     否则它们在货物上方会切碎货物轮廓 —— 这是本页最大的坑，判据见文件头
     "尺寸即语义"，别把这里的 foot 改回 1。 */
  if (cell.state === 'used' || cell.state === 'locked' || cell.state === 'damaged') {
    return { foot: 1, h: geo.cargoH };
  }
  if (cell.state === 'unregistered' || cell.state === 'absent') {
    return { foot: UNREG_FOOT, h: geo.unregH };
  }
  return { foot: EMPTY_FOOT, h: geo.emptyH };
}

/* ==========================================================================
   五、iso（2.5D 等轴测）的层块：几何 / 聚合 / 着色 / 格线
   --------------------------------------------------------------------------
   这一节的每个函数都只在 projection==='iso' 时被调用。放在这里（而不是另开文件）
   是因为它们必须复用同一套 `cellPos` / `colors` / `probe` —— 另开文件就等于
   第二套坐标与第二套配色，那正是本文件开头反对的事。
   ========================================================================== */

/** 板厚（米）：层高 × 12%。层高用 LEVEL_PITCH（货架层距），不是 geo.size.y/levels */
function plankThickness() {
  return LEVEL_PITCH * ISO_PLANK_T;
}

/**
 * 第 layer 层的**板矩形**与该层底面的 y（世界坐标，已居中）。
 *
 * 为什么用两端格子的外沿算、不自己乘列距：`cellPos` 是唯一坐标换算处
 * （见文件头）。这里自己算一遍的话，哪天 COL_PITCH 或 ROWS_PER_BLOCK 变了，
 * 板与格口就会错位 —— 而错位的表现只是"板看起来偏了一点"，没人会当成 bug。
 */
function layerExtent(layer) {
  const pA = geo.cellPos(1, 1, layer, 1);                       /* 最小 x / 最小 z */
  const pB = geo.cellPos(geo.rows, geo.cols, layer, geo.depths); /* 最大 x / 最大 z */
  return {
    x0: pA.x - geo.cellW / 2,
    x1: pB.x + geo.cellW / 2,
    z0: pA.z - geo.cellD / 2,
    z1: pB.z + geo.cellD / 2,
    y: pA.y,
  };
}

/**
 * 板栈的**真实**包围盒（iso 取景/落地/探针都用它）。
 *
 * ⚠ 为什么不能直接用 `geo.size.y`：那是"顶格货物的顶面"高度
 * （= (levels-1)×层距 + 货物高）。iso 里最高的一块板比它低约 1.4m，
 * 照 size.y 取景，画面顶部会空出一大截，看着像"模型没居中"而不是"取景留白"。
 */
function isoMetrics() {
  const bottom = layerExtent(1).y;
  const top = layerExtent(geo.levels).y + plankThickness();
  return { bottom, top, h: top - bottom, cy: (top + bottom) / 2 };
}

/**
 * 把逐格 cells 聚合成"每层 occupancy"。
 *
 * 为什么聚合在**核心里**而不是让调用方算好再喂进来：`setData` 的入参形状是
 * 契约（`asrs_3d.js::flatten` 定的）。如果摘要要求调用方多传一个 stats，
 * 那就变成"换一种画法要换一种数据形状"—— 于是两套画法不能共用一个数据源，
 * 而它们本该共用（同一份 API 响应画两张图）。
 *
 * 口径：
 *   occupied = used + locked（三态里"有货"的两态；unregistered 不算占用，
 *              它表示"这格没建档"，不是"这格有货"）
 *   bucket   = 0 → empty / ratio < 0.5 → half / ≥ 0.5 → full
 * 三档的分界为什么是 50%：这是给"扫一眼"用的分档，不是精密仪表。
 * 两档（空/满）看不出"半满"这种最需要备货的状态；四档以上在 5 块板上
 * 分不清（相邻两档的色差要大于人眼在这块屏上的分辨力）。
 */
function aggregateLayers() {
  const n = geo ? geo.levels : 0;
  const agg = [];
  for (let layer = 1; layer <= n; layer++) {
    agg.push({ layer, total: 0, occupied: 0, ratio: 0, bucket: 'empty' });
  }
  state.cells.forEach((c) => {
    const a = agg[c.layer - 1];
    if (!a) return;                       /* 数据比几何多（不该发生）：忽略而不是越界写 */
    a.total += 1;
    if (c.state === 'used' || c.state === 'locked' || (c.state === 'damaged' && Number(c.qty) > 0)) a.occupied += 1;
  });
  agg.forEach((a) => {
    a.ratio = a.total ? (a.occupied / a.total) : 0;
    if (a.occupied === 0) a.bucket = 'empty';
    else if (a.ratio < 0.5) a.bucket = 'half';
    else a.bucket = 'full';
  });
  state.layerAgg = agg;
  return agg;
}

/** 档位 → 颜色。三档全部来自 readColors 里由 token 派生的 colors.layer* */
function bucketColor(bucket) {
  if (bucket === 'full') return colors.layerFull;
  if (bucket === 'half') return colors.layerHalf;
  return colors.layerEmpty;
}

/**
 * iso 的线：**板面格线 + 四角立柱**，一个 LineSegments、一次 draw call。
 *
 * 为什么要格线：板面是纯色的一大片，看不出"这层是 4 排 13 列"还是"1 排 52 列"；
 * 格线给的是**密度**这件事（同一层里多少列），而不是每一格的状态。
 * 为什么是线不是格口几何：逐格几何就是本文开头否掉的那条路（5~8px/格）。
 * 为什么抽稀：四向库 68 列，全画会在 1400px 上连成灰块（见 ISO_GRID_MAX 注释）。
 *
 * 为什么把立柱也塞进同一个 LineSegments：4 根柱子单独建一个对象就多一次
 * draw call，而它们在语义上与格线是同一件事（"给层块一个体积参照"）。
 */
function buildIsoGrid() {
  const pts = [];
  const T = plankThickness();
  /* 抽稀步长：A 库 13 列 → 步长 1（一根不少）；四向库 68 列 → 步长 5（14 根） */
  const colStep = Math.max(1, Math.ceil(geo.cols / ISO_GRID_MAX));
  const rowStep = Math.max(1, Math.ceil(geo.rows / ISO_GRID_MAX));

  for (let layer = 1; layer <= geo.levels; layer++) {
    const e = layerExtent(layer);
    /* 格线画在板的**上表面**再抬 2mm：抬 0 会与板面 z-fighting（线时隐时现，
       像是"闪"），抬太多看着像浮在空中。2mm 在 17m 的模型上是千分之一。 */
    const yTop = e.y + T + 0.002;

    /* 沿进深方向的线（X 向的每个列边界） */
    for (let col = 1; col <= geo.cols; col += colStep) {
      const x = geo.cellPos(1, col, layer, 1).x - geo.cellW / 2;
      pts.push(x, yTop, e.z0, x, yTop, e.z1);
    }
    /* 右端补一条：抽稀后最后一根线不一定落在板边上，不补就"板比线框宽一截" */
    if (geo.cols % colStep !== 0) {
      pts.push(e.x1, yTop, e.z0, e.x1, yTop, e.z1);
    }

    /* 沿库长方向的线（每个排/深的边界） */
    for (let row = 1; row <= geo.rows; row += rowStep) {
      for (let depth = 1; depth <= geo.depths; depth++) {
        const z = geo.cellPos(row, 1, layer, depth).z - geo.cellD / 2;
        pts.push(e.x0, yTop, z, e.x1, yTop, z);
      }
    }
    if (geo.rows % rowStep !== 0) {
      const z = geo.cellPos(geo.rows, 1, layer, geo.depths).z + geo.cellD / 2;
      pts.push(e.x0, yTop, z, e.x1, yTop, z);
    }

    /* 板的外框（4 条）：给"板"一条看得见的边。没有它，浅色层的板与浅色背景
       之间只有色差、没有边界，"这层板到哪儿为止"要靠猜。 */
    pts.push(e.x0, yTop, e.z0, e.x1, yTop, e.z0);
    pts.push(e.x0, yTop, e.z1, e.x1, yTop, e.z1);
    pts.push(e.x0, yTop, e.z0, e.x0, yTop, e.z1);
    pts.push(e.x1, yTop, e.z0, e.x1, yTop, e.z1);
  }

  /* 四角立柱：从最底层板底到最顶层板顶。体积感全靠这 4 条线 ——
     没有它们，5 块板在斜视角下是 5 片飘着的色块，"这是一座 7m 高的库"
     这件事就丢了。 */
  const m = isoMetrics();
  const lo = layerExtent(1);
  const hi = layerExtent(geo.levels);
  [[lo.x0, lo.z0], [hi.x1, lo.z0], [lo.x0, hi.z1], [hi.x1, hi.z1]].forEach(([x, z]) => {
    pts.push(x, m.bottom, z, x, m.top, z);
  });

  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
  const mat = new THREE.LineBasicMaterial({
    color: frameColor(),
    transparent: true, opacity: 0.5,
  });
  return new THREE.LineSegments(g, mat);
}

/** 货架钢构：每排每个列边界一根立柱 + 每层每列一根横梁（只画靠巷道那一面） */
function buildFrame() {
  const pts = [];
  const yBottom = -geo.size.y / 2;
  const yTop = geo.size.y / 2;
  /* 钢构密度。
     · 逐格模式：长库（四向库 68 列 × 12 层）格线会叠成"网点"，所以超过 30 列隔列画；
     · 整片未建档模式：**12 层半透明板叠在一起**，每一根柱/梁都会在 12 层里各出现一次，
       视觉效果是一层网纹 —— 所以按"整库只留 8 根柱"的密度画（68 列 → 每 8 列一根）。
       钢构在这里的职责只有"看得出这是一座立着的库"，不需要逐列精度。 */
  const colStep = state.wholeUnreg
    ? Math.max(1, Math.round(geo.cols / 8))
    : (geo.cols > 30 ? 2 : 1);

  for (let row = 1; row <= geo.rows; row++) {
    for (let col = 1; col <= geo.cols; col++) {
      /* ★ 坐标一律走 cellPos，**不在这里重算**（见文件头"坐标只有一处换算"） */
      const p = geo.cellPos(row, col, 1, 1);
      const zFace = p.z - geo.cellD / 2;              /* 该排靠巷道侧的那一面 */
      if (col === 1) {
        /* 每排最左侧立柱 */
        pts.push(p.x - geo.cellW / 2, yBottom, zFace, p.x - geo.cellW / 2, yTop, zFace);
      }
      /* 每列右边界立柱：整排就是一串立柱，远看即"货架" */
      pts.push(p.x + geo.cellW / 2, yBottom, zFace, p.x + geo.cellW / 2, yTop, zFace);
      /* 每层一根横梁（沿 X），把这一层的底面勾出来 */
      if (col % colStep === 1) {
        for (let layer = 1; layer <= geo.levels; layer++) {
          const yb = geo.cellPos(row, col, layer, 1).y;   /* 已居中，不要再减半高 */
          pts.push(p.x - geo.cellW / 2, yb, zFace, p.x + geo.cellW / 2, yb, zFace);
        }
      }
      /* 每层每个列边界再加一根**沿 Z（进深）的格线**。
         为什么需要：空格改成小片之后，再没有"铺满格口的水平面"给人看体量，
         体积感全靠钢构。横梁只画 X 向，读者只看到一层层的横线、看不出格子有多深；
         补上 Z 向格线，每层就闭合成一张"格栅"，5 层叠起来就是货架。
         为什么是线不是面：1px 的线不会遮挡任何实体（面会，且会把货物切碎 ——
         见文件头"尺寸即语义"）。代价是线段多了 2×(13+1)×5×4 ≈ 560 段，
         仍然是一个 LineSegments、一次 draw call（实测 draw call 未变）。 */
      if (col % colStep === 1) {
        for (let layer = 1; layer <= geo.levels; layer++) {
          const yb = geo.cellPos(row, col, layer, 1).y;
          const zBack = p.z + geo.cellD / 2 + (geo.blockSpan - geo.cellD) * 0.5;
          pts.push(p.x + geo.cellW / 2, yb, zFace, p.x + geo.cellW / 2, yb, zBack);
        }
      }
    }
  }

  const thickness = canvasStyle?.beam_thickness;
  if (Number.isFinite(thickness) && thickness >= 0.03 && thickness <= 0.4) {
    // WebGL lines are typically one pixel wide. Instanced boxes preserve the
    // published physical thickness without adding a draw call per beam.
    const mesh = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 1, 1),
      new THREE.MeshBasicMaterial({color: frameColor(), transparent: true, opacity: 0.6}), pts.length / 6);
    const a = new THREE.Vector3(), b = new THREE.Vector3(), direction = new THREE.Vector3();
    const up = new THREE.Vector3(0, 1, 0), rotation = new THREE.Quaternion(), scale = new THREE.Vector3(), matrix = new THREE.Matrix4();
    for (let i = 0; i < pts.length; i += 6) {
      a.fromArray(pts, i); b.fromArray(pts, i + 3); direction.subVectors(b, a);
      const length = direction.length();
      rotation.setFromUnitVectors(up, direction.normalize());
      scale.set(thickness, length, thickness);
      matrix.compose(a.add(b).multiplyScalar(0.5), rotation, scale);
      mesh.setMatrixAt(i / 6, matrix);
    }
    mesh.instanceMatrix.needsUpdate = true;
    mesh.frustumCulled = false;
    return mesh;
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
  const m = new THREE.LineBasicMaterial({color: frameColor(), transparent: true, opacity: 0.6});
  return new THREE.LineSegments(g, m);
}

/* 换主题：只重刷颜色，不重建场景（颜色是"属性"，几何没变）。
   为什么要显式刷：WebGL 的颜色在初始化时就写进 GPU 了，不像 canvas 2D
   每次绘制重新解析 CSS 变量 —— 不刷就会在暗色主题下留一套亮色。 */
function applyTheme() {
  readColors();
  if (!R) return;
  R.scene.background = colors.bg.clone();
  renderer.setClearColor(colors.bg, 1);
  R.ground.material.color.copy(mixSrgb(colors.bg, colors.line, 0.55));
  /* ⚠ iso 下没有钢构（frame = null），有 grid。两处都要判空：
     直接写 R.frame.material 会在 iso 下抛 TypeError（换主题时白屏），
     而主题切换是用户在设置里点的动作 —— 报出来的现象是"一切暗色就崩"。 */
  if (R.frame) R.frame.material.color.copy(frameColor());
  if (R.grid) R.grid.material.color.copy(frameColor());
  R.selBox.material.color.copy(colors.sel);
  repaintAll();
}

/* ---------------- 一个实例的矩阵与颜色：只在这一处 ---------------- */

function paintInstance(i) {
  /* iso 优先进自己的分支：那里的"第 i 个实例"是**第 i 层板**，
     与格口索引不是同一件事。放在 wholeUnreg 之前判断，是因为四向库
     （全库未建档）在 iso 下也要按层块画，而不是退回半透明灰板。 */
  if (isIso()) { paintLayerBlock(i); return; }
  if (state.wholeUnreg) { paintSlab(i); return; }
  const c = state.cells[i];
  const visible = (state.layer === 'all' || Number(state.layer) === c.layer);

  const pos = mappedCellPos(c.row, c.col, c.layer, c.depth);
  const hasCargo = (c.state === 'used' || c.state === 'locked' || c.state === 'damaged');
  /* 形态（大/中/小）由 bodyOf 给：有货占满格口、未建档中号方片、空闲小点。
     见文件头"尺寸即语义"。 */
  const body = bodyOf(c);
  let sx = geo.cellW * body.foot;
  let sz = geo.cellD * body.foot;
  let sy = body.h;

  const filterOn = (state.layer !== 'all');
  let base = colors[c.state] || colors.unregistered;
  if (filterOn && visible && !hasCargo) {
    /* 单层视图里，选中层的**空格**要压重一档。
       为什么：亮色主题下"淡出"= 变白，被隔离的层一淡出就比选中层还亮，
       于是选中的那一层反而成了"暗的一块"（第一版实测就是这个观感）。
       把选中层的空格向文字色混 0.42，画面里就只有一个中灰实体，其余全是浅点，
       主次立刻成立。占用/锁定不放重：它们本来就有色，放重会糊掉色相。 */
    base = mixSrgb(base, colors.text, 0.42);
  }

  _c.copy(base);
  if (!visible) {
    /* 层隔离：**不改材质 opacity**（InstancedMesh 共享材质，会把 520 格全改掉），
       改为"向底色混合 + 缩小 footprint" —— 缩成一层灰影，既保留"它在哪一层"
       的空间参照，又让选中的层跳出来。混合同样走 sRGB（与 free 色同一套算法）。 */
    _c.copy(mixSrgb(colors[c.state] || colors.unregistered, colors.bg, DIM_MIX));
    sx *= 0.38;
    sz *= 0.38;
    sy = Math.max(sy * 0.35, 0.04);
  }
  if (state.hover === i) _c.lerp(colors.hot, 0.35);
  if (state.selIndex === i) _c.copy(colors.sel);

  _m4.compose(pos, _q, _s.set(sx, sy, sz));
  R.mesh.setMatrixAt(i, _m4);
  R.mesh.setColorAt(i, _c);
}

/**
 * 整片未建档模式：第 i 个实例 = 第 (i+1) 层的一块**整板**（覆盖该层可见 footprint）。
 *
 * 为什么是"一块板"而不是"一堆小片"：6528 个小片全是同色同态，画出来只是噪点；
 * 而"这座库 12 层、整片没建档"是**一条事实**，一块板正好表达一条事实。
 * 板是半透明的（材质在 buildScene 里配了 opacity .42 + depthWrite:false），
 * 12 层叠起来能透出下面的层线与钢构，才看得出"这是一座库"而不是一摞灰砖。
 */
function paintSlab(i) {
  const layer = i + 1;
  const visible = (state.layer === 'all' || Number(state.layer) === layer);

  /* 板的位置用 cellPos 算"两端格子的外沿"，再取中点 —— 不在这里重算几何。 */
  const pA = geo.cellPos(1, 1, layer, 1);
  const pB = geo.cellPos(geo.rows, geo.cols, layer, geo.depths);
  const x0 = pA.x - geo.cellW / 2;
  const x1 = pB.x + geo.cellW / 2;
  const z0 = pA.z - geo.cellD / 2;
  const z1 = pB.z + geo.cellD / 2;
  const sy = Math.max(0.06, geo.emptyH);      /* 薄板：厚了会挡下面那层 */
  const pos = new THREE.Vector3((x0 + x1) / 2, pA.y, (z0 + z1) / 2);
  const sx = Math.abs(x1 - x0);
  const sz = Math.abs(z1 - z0);

  _c.copy(colors.unregistered);
  if (!visible) {
    /* 层过滤时其余层退成更淡的影子（与逐格模式同一套 DIM_MIX 口径） */
    _c.copy(mixSrgb(colors.unregistered, colors.bg, DIM_MIX));
  }
  _m4.compose(pos, _q, _s.set(sx, sy, sz));
  R.mesh.setMatrixAt(i, _m4);
  R.mesh.setColorAt(i, _c);
}

/**
 * iso：第 i 个实例 = 第 (i+1) 层的一块**板**。
 *
 * ## 为什么"层块"就是这一块板
 * 这一层所有格口（rows × cols × depths 个）共用一块板与一个颜色，因为
 * 这一级要回答的问题是"**哪层空、哪层满**"，而不是"第 7 列第 3 深那一格是什么"。
 * 后者在 5~8px/格 的画布上答不准（见文件头那节），该去 2D 库位网格看。
 *
 * ## 三个视觉决定，各自有理由
 * 1. **板厚 = 层高 12%、板间留缝**。5 块板叠在 7.2m 里，板 0.216m、缝 1.58m：
 *    缝是板厚的 7 倍多，远看是"一摞分开的板"，不是一根柱子。板厚取 0 会与格线糊成一片；
 * 2. **颜色按占用率分三档**（见 aggregateLayers / bucketColor）：
 *    这是层块级的**唯一核心信息**，也是它比"缩小的逐格图"更值得做的地方；
 * 3. **层隔离/选中用"向底色混合"而不是 material.opacity**：
 *    InstancedMesh 共享一个材质，改 opacity 会把 5 块板一起改（本文件反复强调的坑）。
 */
function paintLayerBlock(i) {
  const layer = i + 1;
  const e = layerExtent(layer);
  const T = plankThickness();
  const agg = state.layerAgg[i] || { layer, total: 0, occupied: 0, ratio: 0, bucket: 'empty' };

  /* "聚焦层"：设了层过滤就是那一层；没设过滤但选中了某层，就是选中的那层；
     两个都没设（0）= 全部同等对待。 */
  const filterOn = (state.layer !== 'all');
  const focusLayer = filterOn
    ? Number(state.layer)
    : (state.selIndex >= 0 ? state.selIndex + 1 : 0);
  const isFocus = (focusLayer === 0) || (focusLayer === layer);

  const pos = new THREE.Vector3((e.x0 + e.x1) / 2, e.y, (e.z0 + e.z1) / 2);
  const sx = Math.abs(e.x1 - e.x0);
  const sz = Math.abs(e.z1 - e.z0);

  _c.copy(bucketColor(agg.bucket));
  if (!isFocus) {
    /* 非聚焦层压暗：混 0.78 而**不是** 0.92（逐格模式那个值）。
       理由：逐格模式下非聚焦层退成小点是好事（选中层是唯一实体）；
       层块模式下把板压到几乎看不见，读者会以为"这库只有 2 层" ——
       层数本身就是这张图要说的信息，不能压没。 */
    _c.copy(mixSrgb(bucketColor(agg.bucket), colors.bg, ISO_DIM));
  }
  if (state.hover === i) _c.lerp(colors.hot, 0.18);
  /* 选中的那一块板向强调色偏：iso 下"选中"的语义是"我正在看这一层"，
     用强调色而不是提亮 —— 提亮在浅色主题下会与"满层蓝"撞在一起。 */
  if (state.selIndex === i) _c.lerp(colors.sel, 0.55);

  _m4.compose(pos, _q, _s.set(sx, T, sz));
  R.mesh.setMatrixAt(i, _m4);
  R.mesh.setColorAt(i, _c);
}

/** 当前模式下要画多少个实例（逐格 = 格口数；整片 = 层数；iso = 层数） */
function paintCount() {
  if (!geo) return 0;
  /* iso 恒等于层数：5 层就是 5 块板、12 层就是 12 块板，
     **与 520 / 6528 个格口无关** —— 这就是"draw call 不随格口增长"的来源。 */
  if (isIso()) return geo.levels;
  return state.wholeUnreg ? geo.levels : state.cells.length;
}

function repaintAll() {
  if (!R) return;
  /* 统计口径仍按**格口**（"这层有多少格"与画法无关）；
     绘制按**实例数**（整片模式下 12 个）。两个数别混。 */
  let visible = 0;
  for (let i = 0; i < state.cells.length; i++) {
    if (state.layer === 'all' || Number(state.layer) === state.cells[i].layer) visible += 1;
  }
  probe.layerVisible = visible;
  const n = paintCount();
  for (let i = 0; i < n; i++) paintInstance(i);
  /* 钢构也要跟着"退"：单层视图里满屏的立柱/横梁是最大的视觉竞争者，
     不压下去的话，人会先看到线框、再看到那一层货格。
     ⚠ iso 下没有钢构（frame = null），改成压格线 —— 同一件事：
       单层视图里，别的层的格线也是视觉竞争者。 */
  if (R.frame) {
    R.frame.material.opacity = (state.layer === 'all') ? 0.6 : 0.22;
  }
  if (R.grid) {
    R.grid.material.opacity = (state.layer === 'all') ? 0.5 : 0.34;
  }
  /* ⚠ 实例矩阵改了，**必须把包围球置空**让下一次 raycast 重算。
     InstancedMesh.raycast 第一句就是"射线与 boundingSphere 不相交 → return"，
     而 boundingSphere 是**懒计算且只算一次**的：
       一旦它是在实例还没摆好（全在原点）时算出来的（r≈0.87，只有几何那么大），
       之后所有射线都会先被这颗小球拒掉 —— 表现是"画面中间的格子点得中、
       边角上的格子怎么点都没反应"，而且**不报错**。
     本项目实测踩到过：中心区能点、A-01-01-02-01（远角）永远 pickAt = -1。
     置 null 而不是立刻 computeBoundingSphere()：等真有拾取时再算，省一次遍历。 */
  R.mesh.boundingSphere = null;
  R.mesh.instanceMatrix.needsUpdate = true;
  if (R.mesh.instanceColor) R.mesh.instanceColor.needsUpdate = true;
  updateSelBox();
  render();
}

function updateSelBox() {
  if (!R) return;
  /* iso 不画选中框（见 buildScene 里 selBox 的注释）：那模式里"选中哪一层"
     由板面色阶表达，框只会与本板/邻板的棱线打架，还多一次 draw call。 */
  if (isIso()) { R.selBox.visible = false; return; }
  /* 整片模式不选格口（拾取返回 -1），选中框必须藏起来 */
  const c = (!state.wholeUnreg && state.selIndex >= 0) ? state.cells[state.selIndex] : null;
  if (!c) { R.selBox.visible = false; return; }
  const pos = mappedCellPos(c.row, c.col, c.layer, c.depth);
  R.selBox.position.copy(pos);
  /* 外框按实体形态放大 1.12 倍（空格是小点，框也是小框 —— 才不会"框套空气"） */
  const body = bodyOf(c);
  R.selBox.scale.set(
    geo.cellW * body.foot * 1.12,
    body.h * 1.12,
    geo.cellD * body.foot * 1.12,
  );
  R.selBox.visible = true;
}

/* ---------------- 取景：按包围盒算距离，不写死数字 ---------------- */

/**
 * 求"整座库刚好进画面"的相机距离。
 *
 * 为什么不用"包围球半径 / sin(半视角)"：球是盒的保守近似，A 库这种
 * 16.7×8.3×10.8 的长方体按球算会多留约 25% 空白（画面上就是"又小又空"）。
 * 这里对 8 个角点逐个算所需距离再取最大值 —— 对长方体是**紧的**。
 */
function fitDistance(size, az, el, camera3) {
  /* 可视窗 = 整块画布**扣掉 insets**（左右/上下按比例内缩）。
     NDC 半宽 = 1-l-r、半高 = 1-t-b；换算成"有效切平面半宽"就是乘这个系数。
     仓库大屏左右压着浮层面板，被盖住的部分等于没画 —— 所以取景要按可见区算。 */
  const winW = Math.max(0.1, 1 - insets.l - insets.r);
  const winH = Math.max(0.1, 1 - insets.t - insets.b);
  const tanV = Math.tan(camera3.fov * Math.PI / 360) * winH;
  const tanH = Math.tan(camera3.fov * Math.PI / 360) * camera3.aspect * winW;
  /* 与 OrbitCam.apply() 同一套球坐标 → 相机方向 */
  const dir = new THREE.Vector3(
    Math.cos(el) * Math.cos(az), Math.sin(el), Math.cos(el) * Math.sin(az),
  );
  /* lookAt 的逆：相机在 dir*D 处看原点时，屏幕右/上是哪两个世界向量 */
  const m = new THREE.Matrix4().lookAt(dir, new THREE.Vector3(0, 0, 0),
                                       new THREE.Vector3(0, 1, 0));
  const right = new THREE.Vector3().setFromMatrixColumn(m, 0);
  const up = new THREE.Vector3().setFromMatrixColumn(m, 1);
  const back = new THREE.Vector3().setFromMatrixColumn(m, 2);   /* 原点 → 相机 */

  const hx = size.x / 2;
  const hy = size.y / 2;
  const hz = size.z / 2;
  let need = 0;
  for (const sx of [-1, 1]) {
    for (const sy of [-1, 1]) {
      for (const sz of [-1, 1]) {
        const c = new THREE.Vector3(hx * sx, hy * sy, hz * sz);
        /* 沿视深的偏移 + 该方向半宽所需距离；两个方向都要满足 */
        need = Math.max(
          need,
          c.dot(back) + Math.abs(c.dot(right)) / tanH,
          c.dot(back) + Math.abs(c.dot(up)) / tanV,
        );
      }
    }
  }
  return need * FIT_MARGIN;
}

/**
 * 正交（iso）的取景：求"刚好装下"的**视锥半高**（世界单位）。
 *
 * 为什么不能复用 fitDistance：那个函数求的是"相机距离"，靠
 * `tan(fov/2) × 距离 = 半高` 把半高换算回来。正交相机没有 fov，
 * 这条换算不成立 —— 硬套会让 `tan(NaN)` 传播，取景距离变成 NaN，
 * 画面表现为**全白**（相机在 NaN 位置，什么都裁掉），而且控制台不报错。
 *
 * 正交下就一步：把 8 个角点分别投影到屏幕的 right / up 轴上，
 * 各自的绝对值最大值就是"至少要看到多大"；再除以可视窗比例（insets）取大者。
 */
function fitOrthoHalfHeight(size, az, el, camera3) {
  const winW = Math.max(0.1, 1 - insets.l - insets.r);
  const winH = Math.max(0.1, 1 - insets.t - insets.b);
  const dir = new THREE.Vector3(
    Math.cos(el) * Math.cos(az), Math.sin(el), Math.cos(el) * Math.sin(az),
  );
  const m = new THREE.Matrix4().lookAt(dir, new THREE.Vector3(0, 0, 0),
                                       new THREE.Vector3(0, 1, 0));
  const right = new THREE.Vector3().setFromMatrixColumn(m, 0);
  const up = new THREE.Vector3().setFromMatrixColumn(m, 1);
  const hx = size.x / 2;
  const hy = size.y / 2;
  const hz = size.z / 2;
  let needH = 0;
  let needW = 0;
  for (const sx of [-1, 1]) {
    for (const sy of [-1, 1]) {
      for (const sz of [-1, 1]) {
        const c = new THREE.Vector3(hx * sx, hy * sy, hz * sz);
        needH = Math.max(needH, Math.abs(c.dot(up)));
        needW = Math.max(needW, Math.abs(c.dot(right)));
      }
    }
  }
  const aspect = (camera3 && camera3.aspect > 0) ? camera3.aspect : 1;
  /* 半高要同时满足"高度装得下"和"宽度装得下"（后者换算成半高要除 aspect） */
  return Math.max(needH / winH, needW / (winW * aspect)) * FIT_MARGIN;
}

/* 包围盒 8 个角点投影后的**画面中心偏差**（NDC，±1 为画布边缘）。
   为什么需要：透视相机的"看向包围盒中心"不等于"包围盒在画面里居中" ——
   离镜头近的那半截投影更大，视觉重心会偏。实测 az42/el27 时物体在画面里
   偏下约 0.16 NDC（顶部留一条白、底部几乎贴边），这就是"看着不居中"的来源。 */
function boxNdcCenter(size, az, el, dist, camera3, target) {
  const tanV = Math.tan(camera3.fov * Math.PI / 360);
  const tanH = tanV * camera3.aspect;
  const dir = new THREE.Vector3(
    Math.cos(el) * Math.cos(az), Math.sin(el), Math.cos(el) * Math.sin(az),
  );
  const m = new THREE.Matrix4().lookAt(dir, new THREE.Vector3(0, 0, 0),
                                       new THREE.Vector3(0, 1, 0));
  const right = new THREE.Vector3().setFromMatrixColumn(m, 0);
  const up = new THREE.Vector3().setFromMatrixColumn(m, 1);
  const back = new THREE.Vector3().setFromMatrixColumn(m, 2);
  const hx = size.x / 2;
  const hy = size.y / 2;
  const hz = size.z / 2;
  let x0 = Infinity; let x1 = -Infinity; let y0 = Infinity; let y1 = -Infinity;
  for (const sx of [-1, 1]) {
    for (const sy of [-1, 1]) {
      for (const sz of [-1, 1]) {
        /* 角点要相对**当前 target**算：第二次迭代时 target 已经挪过了，
           再拿原点当中心会把同一个修正量重复应用（第一版就这么过冲了 90px）。 */
        const c = new THREE.Vector3(hx * sx - target.x, hy * sy - target.y, hz * sz - target.z);
        const depth = dist - c.dot(back);
        if (depth <= 0.01) return null;
        const nx = (c.dot(right) / depth) / tanH;
        const ny = (c.dot(up) / depth) / tanV;
        x0 = Math.min(x0, nx); x1 = Math.max(x1, nx);
        y0 = Math.min(y0, ny); y1 = Math.max(y1, ny);
      }
    }
  }
  return { cx: (x0 + x1) / 2, cy: (y0 + y1) / 2, spanX: x1 - x0, spanY: y1 - y0 };
}

/** 该库的默认方位角（度）。
 *  长条形库（四向库 53m×3.8m）按 42° 看，长边会在画面上摊成一条横带、
 *  完全看不出纵深（实测截图：像一块灰板子）。把方位角推到 62°，长边往画面里走，
 *  才看得出"这是一座 68 列的库"。
 *  判据用 x/z 之比而不是写死库编码：以后加新库不用再回来改这里。 */
function defaultAz() {
  const ratio = geo ? (geo.size.x / Math.max(0.001, geo.size.z)) : 1;
  return ratio > 2.5 ? 62 : AZ_DEG;
}

function frameAll(resetAngle) {
  if (!R || !geo) return;

  /* ---------------- iso：正交取景，角度恒定 ----------------
     与透视那条路的区别不只是"换个相机"：
       · 角度不跟着 resetAngle 变 —— 等轴测只有一对角度，`defaultAz()`（长库推 62°）
         在这里**故意不用**。用了就不再是等轴测投影，"三轴等长"的判据也不成立；
       · 距离换成"视锥半高"（fitOrthoHalfHeight）；
       · 取景中心用板栈的真实包围盒（isoMetrics），不是 geo.size（理由见该函数）。 */
  if (isIso()) {
    const az = ISO_AZ_DEG * Math.PI / 180;
    const el = ISO_EL_DEG * Math.PI / 180;
    const m = isoMetrics();
    const box = { x: geo.size.x, y: m.h, z: geo.size.z };
    const H = fitOrthoHalfHeight(box, az, el, camera);
    orthoHalfH = H;
    /* 相机后退常数：只要"远大于模型半对角线"就够。取 2.2 倍对角线余量，
       缩放到最近（H×0.15）也不会穿近裁剪面。 */
    orthoPull = 2.2 * (Math.hypot(geo.size.x, m.h, geo.size.z) + 10);
    applyOrthoFrustum();
    view.refDist = H;
    /* dist 在正交下 = 可见半高。最近：放大到 6.7 倍（H×0.15）；
       最远：缩到能看见整库还有 6 倍余量。 */
    setViewCamera(new THREE.Vector3(0, m.cy, 0), az, el, H, H * 0.15, H * 6);

    /* 有 insets 时把板栈挪到**可见窗**中心（仓库大屏那种左右压面板的场景）。
       正交下盒心投影恒在 NDC 原点（没有透视近大远小的偏心），所以偏移量
       只需要按可视窗中心算一次，不需要像透视那样迭代收敛。 */
    if (insets.l || insets.r || insets.t || insets.b) {
      const cxWin = insets.l - insets.r;
      const cyWin = insets.b - insets.t;
      const visH = 2 * view.dist;
      const visW = visH * camera.aspect;
      const right = new THREE.Vector3(1, 0, 0).applyQuaternion(camera.quaternion);
      const up = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
      view.target.addScaledVector(right, -cxWin * visW / 2);
      view.target.addScaledVector(up, -cyWin * visH / 2);
      pushView();
    }
    return;
  }

  const az = resetAngle ? defaultAz() * Math.PI / 180 : view.az;
  const el = resetAngle ? EL_DEG * Math.PI / 180 : view.el;
  const dist = fitDistance(geo.size, az, el, camera);
  /* 最近：贴进一格看细节；最远：拉到能看见整库还有余量 */
  setViewCamera(new THREE.Vector3(0, 0, 0), az, el, dist, dist * 0.12, dist * 6);

  /* 把视觉重心挪到**可视窗中心**（没有 inset 时就是画面中心）。
     两轮迭代足够：第一次修正后偏差已小于 1%，第二轮只是收尾。
     ⚠ 只在取景时做；拖拽旋转/缩放**不重套** —— 那是用户的视角选择，别抢。 */
  const cxWin = insets.l - insets.r;    /* 可视窗中心（NDC） */
  const cyWin = insets.b - insets.t;
  for (let k = 0; k < 2; k++) {
    const off = boxNdcCenter(geo.size, az, el, view.dist, camera, view.target);
    if (!off) return;
    const visH = 2 * Math.tan(camera.fov * Math.PI / 360) * view.dist;
    const visW = visH * camera.aspect;
    const right = new THREE.Vector3(1, 0, 0).applyQuaternion(camera.quaternion);
    const up = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
    /* 相机沿 +right 平移 d，物体在 NDC 上反向移 d/(visW/2)；
       要让物体从 cx 移到 cxWin，就沿 +right 移 (cx - cxWin)*visW/2。 */
    view.target.addScaledVector(right, (off.cx - cxWin) * visW / 2);
    view.target.addScaledVector(up, (off.cy - cyWin) * visH / 2);
    pushView();
  }
}

/* ---------------- 渲染（on-demand，不跑 rAF 循环）---------------- */

let _renderCount = 0;
let _firstRenderMs = 0;

function render() {
  if (!R || !renderer) return;
  const t0 = performance.now();
  renderer.render(R.scene, camera);
  const dt = performance.now() - t0;
  _renderCount += 1;
  if (_renderCount === 1) _firstRenderMs = dt;
  /* 数字直接从 renderer.info 读（它自己数的，不是估的），Playwright 验收脚本读它 */
  probe.cells = state.cells.length;
  probe.wholeUnreg = state.wholeUnreg;
  probe.projection = projection;
  probe.instances = paintCount();
  probe.drawCalls = renderer.info.render.calls;
  probe.triangles = renderer.info.render.triangles;
  probe.firstRenderMs = Math.round(_firstRenderMs * 100) / 100;
  probe.renderCount = _renderCount;
  /* ⚠ 这里**不写** window.__asrs3d —— 挂探针是页面壳的事，内核不碰 window */
}

/* ==========================================================================
   六、拾取
   ========================================================================== */

const _ray = new THREE.Raycaster();
const _ndc = new THREE.Vector2();

/** 屏幕坐标 → instanceId（-1 = 没点到）。点空白 = 取消选中。
 *
 *  ⚠ 这个函数返回的**永远是数字**（instanceId）；两种模式下它的含义不同：
 *    persp：格口下标；iso：层序号 - 1（第 1 层 = 0）。
 *  对外的 scene.pickAt 会在 iso 下把它翻译成 {layer, reason} —— 翻译只做一次，
 *  在导出的那一层做（见文件末尾 return {...}），内核内部继续用数字，
 *  这样"画"与"拾取"仍然共用同一套 instanceId（否则会出现"画的是第 3 块、
 *  点出来是第 5 块"这种只有肉眼能发现的错）。 */
function pickAt(clientX, clientY) {
  if (!R || !state.cells.length) return -1;
  /* 整片未建档模式：格子是**画的整板**，没有"某一格"可点 —— 返回 -1，
     调用方据 reason 提示"该库未落库位主数据"（比让用户点出一块灰板却什么也不显示好）。
     ⚠ iso 例外：那里画的本来就是层块，"点中一块板"是**正确**的拾取结果。
       这里若照抄 -1，四向库（全库未建档）在 iso 下就点不动任何东西。 */
  if (state.wholeUnreg && !isIso()) return -1;
  const rect = els.canvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return -1;
  /* NDC：x/y ∈ [-1,1]，y 轴要翻（屏幕向下 +y，NDC 向上 +y） */
  _ndc.x = ((clientX - rect.left) / rect.width) * 2 - 1;
  _ndc.y = -((clientY - rect.top) / rect.height) * 2 + 1;
  if (Math.abs(_ndc.x) > 1 || Math.abs(_ndc.y) > 1) return -1;
  _ray.setFromCamera(_ndc, camera);
  /* InstancedMesh 的 raycast 自带 {instanceId}：这就是"拾取不用手写"的原因。
     它用的是每格的矩阵，而矩阵是我们用 cellPos 摆的 —— 画与拾取天然同一套坐标。 */
  const hits = _ray.intersectObject(R.mesh, false);
  return (hits.length && hits[0].instanceId !== undefined) ? hits[0].instanceId : -1;
}

function repaintInstances(list) {
  if (!R) return;
  list.forEach((i) => { if (i >= 0) paintInstance(i); });
  R.mesh.instanceMatrix.needsUpdate = true;
  if (R.mesh.instanceColor) R.mesh.instanceColor.needsUpdate = true;
}


  /* ==========================================================================
     实例初始化：渲染器 / 相机 / （按需）交互
     ========================================================================== */

  renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  readColors();
  renderer.setClearColor(colors.bg, 1);
  /* 投影模式在实例创建时定死（见文件头 createAsrsScene 的 projection 说明）。
     正交相机没有 fov/aspect 这两个"透视概念"，视锥由 left/right/top/bottom 给，
     所以 resize() 里会走另一条分支 —— 那边**不能**再写 camera.aspect = ...，
     写了不报错但也不生效，表现为"画布变宽，模型却没跟着变宽"。 */
  camera = isIso()
    ? new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 20000)
    : new THREE.PerspectiveCamera(38, 1, 0.1, 2000);

  /** 建 OrbitCam（幂等：已存在就只开标志，绝不建第二个 —— 见文件头裁决 3） */
  function attachOrbit() {
    if (cam) { cam.enabled = true; return; }
    cam = new OrbitCam(camera, canvas);
    /* 正交专用参数要在 set() 之前接上：set → apply 立刻要用它们算 zoom / 相机位置 */
    cam.refDist = view.refDist;
    cam.pull = orthoPull;
    cam.set(view.target, view.az, view.el, view.dist);   /* 接上当前姿态 */
    cam.minDist = view.minDist;
    cam.maxDist = view.maxDist;
    /* cam 是"驱动者"，view 才是真相：每次交互后镜像回来，
       这样 setInteractive(false) 之后再用 view 设姿态不会跳变。 */
    cam.onChange = () => {
      view.az = cam.az;
      view.el = cam.el;
      view.dist = cam.dist;
      view.target.copy(cam.target);
      render();
    };
    cam.onTap = (x, y) => handleTap(x, y);
    cam.onReset = () => { if (geo) frameAll(true); };
    cam.enabled = true;
  }

  if (interactiveWanted) attachOrbit();

  /* ---------------- 选中：内核只管"视觉选中" ----------------
     抽内核前这里叫 selectAt()，末尾直接调了页面的 renderSide()（唯一一处内核摸页面）。
     现在只做视觉（实例配色 + 选中框 + 重画），详情面板由壳的 onPick 处理。 */
  function applySelection(id) {
    const prev = state.selIndex;
    state.selIndex = id;
    probe.selIndex = id;
    /* iso 下 id 是**层序号 - 1**，没有格口编号可回填。这里若照抄
       state.cells[id].code，探针会报出一个真实存在但**不是选中对象**的格口编号
       —— "点第 3 层、探针说 A-01-01-03-01"，比没有探针更糟。 */
    probe.selCode = isIso()
      ? (id >= 0 ? ('layer-' + (id + 1)) : '')
      : ((id >= 0 && state.cells[id]) ? state.cells[id].code : '');
    /* ⚠ iso 下必须**全量重绘**，不能只重绘 prev/id：
       逐格模式里"选中"只改变那一个实例的颜色（其余不动），所以只重绘两个即可；
       层块模式里"选中某层"会**改变其它所有层的明暗**（非聚焦层压暗，见
       paintLayerBlock 的 focusLayer）—— 只重绘两块的话，画面会停在
       "上一层的压暗状态"上，表现为"点了没反应，再点才动"，而且不报错。 */
    if (isIso()) {
      repaintAll();
    } else {
      repaintInstances([prev, id]);
    }
    updateSelBox();
    render();
  }

  /** 点击（OrbitCam 的 tap 判定）→ 拾取 → 视觉选中 → 通知壳 */
  function handleTap(clientX, clientY) {
    const id = (clientX < 0) ? -1 : pickAt(clientX, clientY);
    applySelection(id);
    const meta = { x: clientX, y: clientY };
    /* ---- iso：拾到的是"层块"，回调形状必须让壳能区分 ----
       为什么 index 传 -1：壳里 `state.cells[index]` 是个真数组访问，
       传 layer-1 会读到**一个真实但无关的格口**，然后把它当选中格显示详情。
       那种错在界面上看着完全正常（有编号、有状态），只有懂业务的人能发现不对。
       所以 index 一律 -1，层信息走第一参数与 meta，由 meta.reason 区分。 */
    if (isIso()) {
      if (id >= 0) {
        const agg = state.layerAgg[id] || {};
        meta.reason = 'layer-block';
        meta.layer = id + 1;
        onPick({
          layer: id + 1,
          total: agg.total || 0,
          occupied: agg.occupied || 0,
          ratio: Math.round((agg.ratio || 0) * 1000) / 1000,
          bucket: agg.bucket || '',
          reason: 'layer-block',
        }, -1, meta);
      } else {
        meta.reason = 'blank';
        onPick(null, -1, meta);
      }
      return;
    }
    /* 整片未建档时"点空了"不是用户点错，而是**这个库没有格口数据可点**：
       把原因带出去，页面才能给一句有用的话而不是沉默。 */
    if (state.wholeUnreg) meta.reason = 'unregistered';
    onPick(id >= 0 ? state.cells[id] : null, id, meta);
  }

  /* ==========================================================================
     对外 API（页面壳只通过这些函数动场景）
     ========================================================================== */

  /** 喂数据并重建场景。cells 的顺序是 instanceId，调用方保证（见壳的 flatten）。 */
  function setData(cells, library) {
    canvasStyle = library?.canvas_style && !library.canvas_style.structure_mismatch && !library.canvas_style.ambiguous ? library.canvas_style : null;
    state.cells = Array.isArray(cells) ? cells : [];
    state.selIndex = -1;
    state.hover = -1;
    probe.selIndex = -1;
    probe.selCode = '';
    probe.cells = state.cells.length;
    probe.projection = projection;
    if (!state.cells.length) {
      state.layerAgg = [];
      disposeScene();
      renderer.clear();
      return;
    }
    /* 判「整片未建档」：**全量**检测，一格建档就为 false（A/B 库永远走逐格路径）。
       为什么要有这个模式：四向库 6528 格全是 unregistered（主数据一行没有），
       逐格画的 6528 个小片在 1600×900 上是噪点 —— 承载信息量 0，却占掉最贵的位置，
       而"整座库未建档"这个**事实**反而看不出来。改成每层一块整板后，
       "12 层、整片没建档"一眼可见。 */
    state.wholeUnreg = state.cells.length > 0
      && state.cells.every((c) => c.state === 'unregistered');

    const t0 = performance.now();
    geo = makeGeo(library || {});
    /* 分层聚合必须在 buildScene **之前**：iso 的板面色是"这一层的占用档位"，
       场景建好、第一次 paint 时就要用到它。放后面画出来会全是空层色，
       直到下一次 setLayer 才"自己好起来" —— 那种"刷新一下才对"的 bug
       最难查。persp 模式下也算（成本一次 520/6528 遍历），给探针用。 */
    aggregateLayers();
    buildScene();
    /* 顺序有讲究：先把画布尺寸/投影比例定下来，取景距离才算得准
       （aspect 还是 1 的时候算出的距离，放到 16:9 画布上会装不下）。 */
    resize();
    repaintAll();
    rebuildZoneBands();
    frameAll(true);
    render();
    probe.buildMs = Math.round((performance.now() - t0) * 10) / 10;
  }

  /* ---------------- 库区地面带（2026-11-12） ----------------
     为什么落在**地面**：格口本身已经用颜色表达状态（占用/锁定/未建档），
     再给格口上色就等于两套语义抢同一个通道；而地面在真实仓库里本来就刷分区线。
     于是"哪几列是 A 区"看地面，"这一格有没有货"看格子，两条信息不打架。

     为什么要 depthWrite:false 且 renderOrder：半透明平面与地面共面时会 z-fighting
     （闪烁的横向条纹）。抬高 0.03m + 不写深度，两层都稳定。 */
  let zoneGroup = null;
  function rebuildZoneBands() {
    if (zoneGroup) {
      if (zoneGroup.parent) zoneGroup.parent.remove(zoneGroup);
      zoneGroup.traverse((o) => {
        if (o.geometry) o.geometry.dispose();
        if (o.material) o.material.dispose();
      });
      zoneGroup = null;
    }
    probe.zoneBands = 0;
    if (!R || !geo) return;
    const raw = (canvasStyle && Array.isArray(canvasStyle.zones)) ? canvasStyle.zones : [];
    const valid = raw.filter((z) => /^#[0-9a-f]{6}$/i.test(z.color || '')
      && +z.from_col > 0 && +z.to_col >= +z.from_col);
    if (!valid.length) return;
    const group = new THREE.Group();
    group.name = 'asrs-zones';
    valid.forEach((zone) => {
      const a = Math.max(1, Math.min(geo.cols, Math.round(+zone.from_col)));
      const b = Math.max(1, Math.min(geo.cols, Math.round(+zone.to_col)));
      if (b < a) return;
      const w = (b - a + 1) * geo.bayW;
      const x = (a - 1) * geo.bayW + w / 2 - geo.size.x / 2;
      const depth = Math.max(1, geo.size.z);
      const mesh = new THREE.Mesh(
        new THREE.PlaneGeometry(w, depth),
        new THREE.MeshBasicMaterial({color: zone.color, transparent: true,
          opacity: 0.22, depthWrite: false}));
      mesh.rotation.x = -Math.PI / 2;
      /* y 必须用**库底**，不是世界 0：cellPos 已把整个几何居中（-size.y/2 才是底）。
         第一版写 0.03 时色带落在中间层板上，看起来像"给某一层铺了块蓝布"——
         截图复核才发现，代码里"y=0 是地面"的直觉在这里是错的。 */
      mesh.position.set(x, -geo.size.y / 2 + 0.03, 0);
      mesh.renderOrder = 1;
      group.add(mesh);
    });
    if (!group.children.length) { probe.zoneBands = 0; return; }
    R.scene.add(group);
    zoneGroup = group;
    probe.zoneBands = group.children.length;
  }

  function setCanvasStyle(style) {
    canvasStyle = style && !style.structure_mismatch && !style.ambiguous ? style : null;
    if (!R) return;
    if (R.frame) {
      const old = R.frame;
      R.scene.remove(old);
      R.frame = buildFrame();
      R.frame.material.opacity = state.layer === 'all' ? 0.6 : 0.22;
      R.scene.add(R.frame);
      old.geometry.dispose();
      old.material.dispose();
    }
    if (R.grid) R.grid.material.color.copy(frameColor());
    rebuildZoneBands();
    repaintAll();
  }

  /* Keep camera and selection while refreshing WMS states for the same grid. */
  function updateCells(cells) {
    if (!R || !Array.isArray(cells) || cells.length !== state.cells.length ||
        cells.some((c, i) => ['row', 'col', 'layer', 'depth'].some(k => c[k] !== state.cells[i][k]))) return false;
    const wasWhole = state.wholeUnreg;
    state.cells = cells;
    state.wholeUnreg = cells.length > 0 && cells.every(c => c.state === 'unregistered');
    aggregateLayers();
    if (wasWhole !== state.wholeUnreg) buildScene();
    repaintAll();
    return true;
  }

  /** 层过滤：'all' 或 1..N。只改实例矩阵/颜色，不重新取数。 */
  function setLayer(v) {
    state.layer = (v === undefined || v === null) ? 'all' : String(v);
    repaintAll();
  }

  function setSelected(id) { applySelection((id === undefined || id === null) ? -1 : id); }

  function setHover(id) {
    const next = (id === undefined || id === null) ? -1 : id;
    if (next === state.hover) return;
    const prev = state.hover;
    state.hover = next;
    repaintInstances([prev, next]);
    render();
  }

  /** 指针位置 → 格口（壳用它出 tooltip）；顺手刷悬停高亮。
   *  iso 下恒返回 null：那模式里指针下是"一层板"，而层块的中文文案
   *  （"第 3 层 · 满层 62%"）属于壳 —— 内核不造中文，也不猜壳要什么格式。
   *  悬停高亮本身仍可用 setHover(层序号-1) 驱动（壳可以自己做命中提示）。 */
  function cellAt(clientX, clientY) {
    if (isIso()) return null;
    const id = pickAt(clientX, clientY);
    setHover(id);
    return id >= 0 ? state.cells[id] : null;
  }

  /**
   * 开关交互。
   * · false→true：首次建 OrbitCam（此前一个监听都没挂）
   * · true→false：只置禁用标志（OrbitCam 内部每个 handler 首行 return），
   *   **不重建 canvas** —— 重建会丢 WebGL 上下文与已上传的 instanceColor。
   * · 重复调 true：幂等，不会建第二个（双份监听会让拖动速度翻倍、tap 触发两次）。
   */
  function setInteractive(on) {
    interactiveWanted = !!on;
    if (interactiveWanted) {
      attachOrbit();
    } else if (cam) {
      cam.enabled = false;
    }
  }

  /** 尺寸：不传则按 canvas 的 CSS 尺寸；只重设投影，**不重算取景距离**
      （否则用户刚调好的缩放会被窗口拖动重置）。 */
  function resize(w, h) {
    if (!renderer) return;
    const cw = Math.round(w || canvas.clientWidth || 0);
    const ch = Math.round(h || canvas.clientHeight || 0);
    if (!cw || !ch) return;
    renderer.setSize(cw, ch, false);   /* false：不改 inline style，尺寸由 CSS 决定 */
    if (camera.isOrthographicCamera) {
      /* 正交：比例进 left/right，不叫 aspect（OrthographicCamera 上那个属性
         只是个备注字段，写它不会改投影矩阵）。 */
      camera.aspect = cw / ch;         /* 仍然记下来：探针与 fit 要用 */
      applyOrthoFrustum();
    } else {
      camera.aspect = cw / ch;
      camera.updateProjectionMatrix();
    }
    render();
  }

  function getStats() {
    const out = {
      projection,
      cells: state.cells.length,
      layer: state.layer,
      layerVisible: probe.layerVisible,
      drawCalls: probe.drawCalls,
      triangles: probe.triangles,
      buildMs: probe.buildMs,
      firstRenderMs: probe.firstRenderMs,
      selIndex: state.selIndex,
      selCode: probe.selCode,
    };
    /* iso：把"画了几块板、几层是什么档"一并报出来。
       验收要回答的三个问题（块数 / 层间缝 / 三档色）都在这里，不用再去翻截图数。 */
    if (isIso()) {
      out.instances = paintCount();
      out.layers = state.layerAgg.map((a) => ({
        layer: a.layer, bucket: a.bucket,
        occupied: a.occupied, total: a.total,
        ratio: Math.round(a.ratio * 1000) / 1000,
      }));
      out.plankT = +plankThickness().toFixed(3);
    }
    return out;
  }

  /**
   * 更新取景内缩（0~0.5）。**只记值、不立即重取景**：
   * 重取景会把用户刚调好的缩放/角度重置掉，而 inset 只在 frameAll 时才有意义
   * （下一次换库/复位会用到新值）。容器尺寸变了但用户没动过视角时，
   * 调用方可以自己再 frameAll(true)。
   */
  function setInsets(v) {
    const next = v || {};
    const num = (x) => {
      const n = Number(x);
      return Number.isFinite(n) ? Math.min(0.45, Math.max(0, n)) : 0;
    };
    insets.l = num(next.l);
    insets.t = num(next.t);
    insets.r = num(next.r);
    insets.b = num(next.b);
  }

  function getDrawCalls() { return probe.drawCalls; }

  function dispose() {
    disposeScene();
    if (renderer) { renderer.dispose(); renderer = null; }
  }

  return {
    setCanvasStyle,
    updateCells,
    setData,
    setLayer,
    setSelected,
    setHover,
    setInteractive,
    resize,
    frameAll: (reset) => frameAll(!!reset),
    focusCell: (code) => probe.focus(code),
    applyTheme,
    dispose,
    getStats,
    getDrawCalls,
    cellAt,
    /* 对外的 pickAt **按模式翻译返回形状**（见文件头 API 说明）：
         persp → instanceId（数字，-1 = 没点到）
         iso   → {layer, reason:'layer-block'} 或 null
       翻译只在这一处做；内核内部（paint / 探针）继续用数字 instanceId，
       这样"画的"与"点的"永远是同一个编号。 */
    pickAt: (x, y) => {
      if (!isIso()) return pickAt(x, y);
      const id = pickAt(x, y);
      if (id < 0) return null;
      const agg = state.layerAgg[id] || {};
      return {
        layer: id + 1,
        total: agg.total || 0,
        occupied: agg.occupied || 0,
        ratio: Math.round((agg.ratio || 0) * 1000) / 1000,
        bucket: agg.bucket || '',
        reason: 'layer-block',
      };
    },
    setInsets,
    probe,
  };
}
