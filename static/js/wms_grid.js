/* 立库库位网格（2D）—— /app/wms-grid/
   ==========================================================================
   ## 一页 = 全部层，每层一个区块（2026-10-31 用户改的口径）

   用户原话：「不是一个页面一层，是一页分区块、每块标一层」。
   因为找货位的真实动作是**跨层比对**（"3 层满了没有，要不要放到 4 层"），
   每切一次下拉就丢一次上下文。所以：
     · 后端一次给全部层（`?all=1`，见 wms/views.py::asrs_grid）；
     · 前端**每层一个 canvas**，页面竖直排布，每块左上角标「第 N 层」。

   ## 为什么每层一个 canvas，而不是一个大 canvas 画完所有层
   ① 一个 canvas 画 6528 格（四向库 12 层）时，悬停高亮要整块重绘，
      鼠标一动就掉帧；分层后只重绘鼠标所在的那一块。
   ② 区块可以各自带标题（第 N 层 + 本层统计），排版交给 CSS，
      不用手算"第 3 层从哪个 y 开始"这种坐标。
   代价是画布变多（最多 12 个），显存/内存大一些 —— 所以层多时把 DPR 压到 1.5。

   ## 状态只有四种，颜色与文字一一对应
     free          空闲     中性色低透明度（**不用绿色**：空闲占九成，
                             铺成一片绿会把"哪里有货"淹没掉）
     used          占用     蓝（**只看库存**，不看 Location.status 的 used ——
                             那个是流水痕迹，出库不回滚，拿它算会一路爬向 100%）
     locked        锁定     橙（人为设定，可信）
     unregistered  未建档    灰斜纹（规格里有、库里没建 —— 缺口要可见，不能留白）

   ## 数据只有一个来源
   GET /api/v1/wms/asrs/grid/?library=&all=1 —— 几何来自 asrs_spec、
   状态来自 Location + Inventory。前端**不自己算格口数**（那是第二套真相）。
*/
(function () {
  "use strict";

  var API = "/api/v1/wms/asrs/grid/";
  var VEH_API = "/api/v1/wms/asrs/vehicles/";
  /* 库清单写在这里而不是从后端拉：它是**三座立库的固定身份**（与
     wms.Location.library 的 choices 一致）。做成接口会多一次往返，
     而这份清单一年也不会变。 */
  var LIBS = [
    { code: "stacker_a", label: "堆垛机库 · 货架A" },
    { code: "stacker_b", label: "堆垛机库 · 货架B" },
    { code: "multishuttle", label: "四向车库" }
  ];
  var STATE_LABEL = {
    free: "空闲", used: "占用", locked: "锁定", damaged: "损坏", unregistered: "未建档", absent: "不存在"
  };
  /* 一块里横向最多放多少个方块。为什么要有上限：四向库 68 列 × 2 深 = 136 个
     方块挤在一行，每块只剩 ~5px，整屏变成一条细线 + 一大片空白
     （用户反馈"屏幕很空"）。超了就换行，分成几块竖直堆叠。 */
  var MAX_SLOTS = 40;

  var state = {
    lib: "stacker_a",
    preview: false,        /* ?preview=1：场景画布的预览出口，只读 + 带数字横幅 */
    racks: [],             /* /asrs/racks/ 最近一次响应（横幅的 已建/应建/差异 来自这里） */
    data: null,            /* {library, layers:[{layer,cells,stats}], stats} */
    blocks: [],            /* 每个层块：{layer, data, idx, el, canvas, ctx, L, veh, sig} */
    hover: null,           /* {layer, code} —— 用 layer:code 定位，跨块不会串 */
    sel: null,             /* {layer, cell} —— 侧栏要显示排/列/深/层，只存 code 会全 undefined */
    /* 在途车辆（P2）。sim=true 表示后端没有真实在途任务、给的是演示数据 ——
       界面上必须标出来，否则"车在动"会被当成已经接上 WCS。 */
    veh: { sim: false, byLayer: {}, active: null },
    /* 路线种子：点"刷新"时 +1 → 换一条路线（后端按 seed 选目的地）。
       为什么不用随机：随机后同一张截图每次都不一样，没法复盘；
       seed 既能"换一条"，也能"用 ?seed=7 复现同一条"。 */
    seed: 0,
    dpr: 1
  };
  var vehTimer = null;
  var els = {};
  /* ⚠ 当前正在画的那一块的 2D 上下文。
     绘制辅助函数（drawCell / drawStations / drawVehicles）共用这个变量，
     省得把 ctx 一路往下传。安全性来自"单线程 + 每个块画完就结束"：
     JS 不会在绘制中途切到别的块，所以这是安全的（但**不许**在绘制里做异步）。 */
  var ctx = null;
  var colors = {};

  /* canvas 不认 CSS 变量，重绘前读一次真实颜色值。
     为什么每次都读：主题可切换（明/暗），缓存一次会在切主题后留旧色。 */
  function readColors() {
    var cs = getComputedStyle(document.documentElement);
    var pick = function (name, fallback) {
      var v = (cs.getPropertyValue(name) || "").trim();
      return v || fallback;
    };
    colors = {
      free: pick("--panel-2", "#f3f4f6"),
      used: pick("--info", "#3b82f6"),
      locked: pick("--error", "#dc2626"),
      absent: pick("--text-3", "#9ca3af"),
      unreg: pick("--panel-2", "#f3f4f6"),
      unregLine: pick("--line", "#d1d5db"),
      text: pick("--text", "#111827"),
      text2: pick("--text-2", "#6b7280"),
      line: pick("--line", "#e5e7eb"),
      panel: pick("--panel", "#ffffff")
    };
  }

  function fillSelect(sel, items, value) {
    sel.innerHTML = "";
    items.forEach(function (it) {
      var o = document.createElement("option");
      o.value = String(it.value);
      o.textContent = it.label;
      if (String(it.value) === String(value)) o.selected = true;
      sel.appendChild(o);
    });
  }

  function setHint(text) {
    els.hint.textContent = text;
  }

  /* ---------------- 取数 ---------------- */
  function load() {
    var url = API + "?library=" + encodeURIComponent(state.lib) + "&all=1";
    els.stat.textContent = "读取中…";
    fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json().then(function (body) {
          if (!r.ok) throw new Error((body && body.detail) || ("HTTP " + r.status));
          return body;
        });
      })
      .then(function (data) {
        document.getElementById('wgRefreshWarning').hidden = true;
        state.data = data;
        state.hover = null;
        state.sel = null;
        var lib = data.library || {};
        if (lib.code === "multishuttle") {
          setHint("四向车库（" + lib.cols + "列 × " + lib.rows + "排 × "
            + lib.depths + "深 × " + lib.levels + " 层）。该库**未落库位主数据**，"
            + "格子按规格生成、状态显示为「未建档」。");
        } else {
          setHint("一页按层分区，每块标一层。方块 = 一个格口，编号 "
            + (lib.zone || "") + "-排-列-层-深。巷道带左端的入=入库口、"
            + "右端出=出库口。点格口看详情，悬停看完整编号。");
        }
        buildBlocks();          /* 先按新数据把每层的画布搭出来 */
        renderStat();
        renderSide();
        loadVehicles();
        startVehicles();
      })
      .catch(function (e) {
        state.data = null;
        state.blocks = [];
        els.layers.innerHTML = "";
        els.stat.textContent = "";
        setHint("读取失败：" + (e && e.message ? e.message : e));
        showEmpty("加载失败 —— " + (e && e.message ? e.message : "未知错误"));
      });
  }

  function loadVehicles() {
    fetch(VEH_API + "?library=" + encodeURIComponent(state.lib) + "&all=1"
      + (state.seed ? "&seed=" + state.seed : ""),
      { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        /* 切库时旧请求可能后到 —— 只在库对得上时才采用 */
        if (d.library !== state.lib) return;
        var byLayer = {};
        (d.layers || []).forEach(function (x) {
          byLayer[x.layer] = x.vehicles || [];
        });
        state.veh = { sim: !!d.sim, byLayer: byLayer, active: d.active_layer || null };
        applyVehicles();
        renderStat();
      })
      .catch(function () { /* 车辆是增强信息，失败不影响网格本身 */ });
  }

  /* 车辆变了只重绘**受影响的块**（对比每块上一次的车辆 JSON 签名）。
     为什么算签名：12 个块全量重绘每 1.5 秒一次，四向库是 6528 个格子，
     风扇会响；而绝大多数时间是"车只在一层动"。 */
  function applyVehicles() {
    state.blocks.forEach(function (b) {
      var list = state.veh.byLayer[b.layer] || [];
      var sig = JSON.stringify(list);
      if (sig !== b.sig) {
        b.sig = sig;
        b.veh = list;
        drawBlock(b);
        renderBlockHead(b);
      }
    });
  }

  function startVehicles() {
    if (vehTimer) clearInterval(vehTimer);
    vehTimer = setInterval(function () {
      if (document.hidden) return;      /* 后台标签页不轮询，省请求 */
      loadVehicles();
    }, 1500);
  }

  function renderStat() {
    var d = state.data;
    if (!d) { els.stat.textContent = ""; return; }
    var s = d.stats || {};
    var v = state.veh || { sim: false, byLayer: {} };
    var nVeh = 0;
    Object.keys(v.byLayer || {}).forEach(function (k) {
      nVeh += (v.byLayer[k] || []).length;
    });
    var vehTxt = nVeh
      ? " ｜ 车 <b>" + nVeh + "</b>" + (v.sim ? ' <i class="wg-sim">演示</i>' : "")
      : "";
    /* 堆垛机库只有一层有车（一台设备一次只服务一层）。
       不解释一句，用户会以为"另外 4 层的车呢" —— 所以把当前作业层点出来。 */
    if (nVeh && v.active && d.library.code !== "multishuttle") {
      vehTxt += "（当前作业层 第 " + v.active + " 层）";
    }
    /* 外观来源（2026-11-12，契约 v1.12）：边框色可能来自库级配置，也可能来自旧的
       发布场景版本。两者改的地方不同（画布外观面板 / 整场景发布），界面必须说清，
       否则排障第一步就会问错人。 */
    var st = d.library.canvas_style;
    els.stat.innerHTML = "<b>" + (d.library.levels || 0) + "</b> 层 · 共 <b>"
      + (s.total || 0) + "</b> 格 ｜ 占用 <b>" + (s.used || 0)
      + "</b> · 锁定 <b>" + (s.locked || 0)
      + "</b> · 损坏 <b>" + (s.damaged || 0) + "</b> · 未建档 <b>" + (s.unregistered || 0) + "</b> · 不存在 <b>" + (s.absent || 0) + "</b>" + vehTxt
      + (st && st.structure_mismatch ? " ｜ 库参数已变更，外观需重新保存" : "")
      + (st && !st.structure_mismatch ? " ｜ 外观：" + (st.source === "rack" ? "库配置" : "场景发布") : "")
      + (st && !st.structure_mismatch && Object.keys(st.asrs_layout?.offsets || {}).length ? " ｜ 特殊位置请在立库 3D 中查看" : "");
    renderPreview();
  }

  /* ---------------- 预览态（?preview=1） ----------------
     场景画布把这一页当"新库参数的预览出口"：填完参数来看一眼，看完回画布改。
     所以预览态**只读**，且横幅必须带三个数：已建 / 应建 / 差异。

     数字取 `/asrs/racks/`（state.racks），不取 grid 响应的 stats —— 后者只讲
     "格口是什么状态"，不讲"库里建了多少行库位"。新库刚建时 stats 全是
     unregistered，看的人会以为"库坏了"，而真相是"还没重建库位"。 */
  function renderPreview() {
    var bar = document.getElementById("wgPreviewBar");
    if (!bar) return;
    if (!state.preview) { bar.hidden = true; return; }
    var rack = (state.racks || []).filter(function (r) { return r.library === state.lib; })[0];
    bar.hidden = false;
    if (!rack) { bar.textContent = "预览 · 参数已保存、库位未重建；这里只读。"; return; }
    var built = Number(rack.location_count || 0);
    var need = Number(rack.slot_count || 0);
    var diff = Number.isFinite(Number(rack.diff)) ? Number(rack.diff) : need - built;
    var s = (state.data && state.data.stats) || {};
    bar.textContent = "预览 · 参数已保存、库位未重建：已建 " + built + " / 应建 " + need
      + " 格口" + (diff ? "（差异 " + (diff > 0 ? "+" : "") + diff + "）" : "")
      + (s.used != null ? " · 占用 " + s.used : "")
      + "。这里只读；改参数请回场景画布。";
  }

  var stylePolling = false;
  function refreshCanvasStyle() {
    if (stylePolling || document.hidden || !state.data || !state.data.library) return;
    var lib = state.lib; stylePolling = true;
    fetch('/api/v1/wms/asrs/canvas-style/?library=' + encodeURIComponent(lib), {credentials:'same-origin',headers:{Accept:'application/json'}})
      .then(function(r){if(!r.ok)throw new Error('style');return r.json();})
      .then(function(body){if(lib!==state.lib || !state.data || !state.data.library)return;
        if(body.rack_revision != null && state.data.library.rack_revision != null && body.rack_revision !== state.data.library.rack_revision){load();return;}
        var next=body.canvas_style || null;
        if(JSON.stringify(next)===JSON.stringify(state.data.library.canvas_style || null))return;
        state.data.library.canvas_style=next;state.blocks.forEach(drawBlock);renderStat();
      }).catch(function(){}).finally(function(){stylePolling=false;});
  }

  var statusPolling = false;
  function refreshSlotStates() {
    if (statusPolling || document.hidden || !state.data || !state.data.library) return;
    var lib = state.lib, previous = state.data;
    statusPolling = true;
    var controller = new AbortController(), timeout = setTimeout(function(){controller.abort();}, 8000);
    fetch(API + '?library=' + encodeURIComponent(lib) + '&all=1', {credentials:'same-origin',headers:{Accept:'application/json'},signal:controller.signal})
      .then(function(r){if(!r.ok)throw new Error('grid');return r.json();})
      .then(function(data){
        if(lib!==state.lib || state.data!==previous)return;
        if(!data.library || !Array.isArray(data.layers))throw new Error('grid');
        document.getElementById('wgRefreshWarning').hidden=true;
        if(data.library.rack_revision!==previous.library.rack_revision || data.layers.length!==state.blocks.length){load();return;}
        if(JSON.stringify(data.layers)===JSON.stringify(previous.layers))return;
        var selected = state.sel;
        state.data=data;
        state.blocks.forEach(function(b){
          var layer=data.layers.find(function(x){return x.layer===b.layer;});
          if(!layer)return;
          b.data=layer; b.idx={};
          (layer.cells || []).forEach(function(c){b.idx[c.row+':'+c.col+':'+c.depth]=c;});
          if(selected && selected.layer===b.layer){var c=selected.cell;state.sel={layer:b.layer,cell:b.idx[c.row+':'+c.col+':'+c.depth] || null};if(!state.sel.cell)state.sel=null;}
          drawBlock(b);renderBlockHead(b);
        });
        renderStat();renderSide();
      }).catch(function(){if(lib===state.lib && state.data===previous)document.getElementById('wgRefreshWarning').hidden=false;})
      .finally(function(){clearTimeout(timeout);statusPolling=false;});
  }

  function showEmpty(text) {
    if (!els.empty) return;
    if (!text) { els.empty.hidden = true; return; }
    els.empty.hidden = false;
    els.empty.textContent = text;
  }

  /* ---------------- 布局（每块都算一次，宽度相同） ---------------- */
  /* 一层实际画在一块 canvas 里；同一座库的所有层几何相同，
     所以 L（布局）只算一次，各块共用一份引用。 */
  function layoutFor(width) {
    var lib = state.data.library;
    var cols = +lib.cols, rows = +lib.rows, depths = +lib.depths;
    var labelW = 52;          /* 左侧"第N排"标签占的宽度 */
    var gap = 8;              /* 列与列（方块组）之间的缝 */
    var axisH = 22;           /* 底部列号轴的高度 */

    var chunkCols = Math.min(cols, Math.max(1, Math.floor(MAX_SLOTS / depths)));
    var slots = chunkCols * depths;
    var usable = Math.max(200, width - labelW - 8);
    /* 由可用宽度反算格子边长（方块组 = depths 个格子 + 中间的缝）：
       总宽 = chunkCols*(cell*depths + gap*(depths-1)) + (chunkCols-1)*gap */
    var cellByW = (usable - (chunkCols - 1) * gap
                   - chunkCols * gap * (depths - 1)) / slots;
    var cell = Math.floor(cellByW);
    /* 上限 34：再大就变成"一屏看 3 个格子"，失去找货位的意义；
       下限 6：再小就画不出边框，等于没画。 */
    cell = Math.max(6, Math.min(34, cell));

    /* 格口形状（2026-11-12）：高度按"单排进深 / 每列跨度"的比例画，不再恒为正方形。
       两个数由后端 `/asrs/grid/` 的 library 下发（派生公式只在那里写一次）。
       夹在 [0.35, 2.2]：现场出现过 5m 进深配 0.8m 列距的参数（比例 6.25），
       照实画会把一层拉成 200px 高的长条，一屏看不下第二层。 */
    var ratio = 1;
    if (lib.row_depth > 0 && lib.bay_width > 0) {
      ratio = Math.min(2.2, Math.max(0.35, lib.row_depth / lib.bay_width));
    }
    var cellH = Math.max(6, Math.min(48, Math.round(cell * ratio)));

    var blockW = cell * depths + gap * (depths - 1);
    var aisleH = Math.max(10, Math.round(cellH * 0.55));
    var rowH = cellH + aisleH;
    var chunkW = chunkCols * (blockW + gap) - gap;
    var chunks = Math.ceil(cols / chunkCols);
    /* 多块时每块头顶要留一条"第 x–y 列"的标题带。
       不预留的话标题会直接压在"第1排"和第一行格子上（截图验过，四向库尤其明显）。
       单块时只留 6px 的上边距，与原来看不出差别。 */
    var titleH = chunks > 1 ? 16 : 6;
    var chunkH = titleH + rows * rowH + axisH;
    return {
      cols: cols, rows: rows, depths: depths, cell: cell, cellH: cellH, gap: gap,
      blockW: blockW, rowH: rowH, aisleH: aisleH, axisH: axisH, titleH: titleH,
      chunkCols: chunkCols, chunks: chunks, chunkW: chunkW, chunkH: chunkH,
      w: labelW + chunkW + 8, h: chunks * chunkH, labelW: labelW
    };
  }

  /* ---- 坐标换算：**只有这一份** ----
     绘制 / 命中 / 车辆全都调它。三处各算一遍必然漂移，
     而漂移的表现是"画在第二块、点却按第一块判"——不报错、只是点不准。 */
  function chunkOfCol(L, col) {
    return Math.floor((col - 1) / L.chunkCols);
  }
  /* 内容起点（已扣掉标题带）：画格子、画巷道、命中判定都用它 */
  function chunkTopY(L, chunk) {
    return chunk * L.chunkH + L.titleH;
  }
  /* 方向反转是自身的逆映射，绘制、点击和设备位置共用。 */
  function mapAxes(L, row, col, depth) {
    var style = state.data && state.data.library && state.data.library.canvas_style;
    var layout = style && !style.structure_mismatch && !style.ambiguous && style.asrs_layout || {};
    return {
      row: layout.row_reverse ? L.rows + 1 - row : row,
      col: layout.column_reverse ? L.cols + 1 - col : col,
      depth: layout.depth_reverse ? L.depths + 1 - depth : depth
    };
  }
  function cellRect(L, row, col, depth) {
    var chunk = chunkOfCol(L, col);
    var lc = (col - 1) % L.chunkCols;          /* 块内列号（0 起） */
    return {
      x: L.labelW + lc * (L.blockW + L.gap) + (depth - 1) * (L.cell + L.gap),
      y: chunkTopY(L, chunk) + (row - 1) * L.rowH + 6,
      w: L.cell, h: L.cellH
    };
  }

  /* ---------------- 搭层块 ---------------- */
  function buildBlocks() {
    var host = els.layers;
    host.innerHTML = "";
    state.blocks = [];
    var layers = (state.data && state.data.layers) || [];
    if (!layers.length) { showEmpty("这座库没有层（规格里也没有）"); return; }

    /* 层多时压 DPR：12 个块 × 每块 1000×500 CSS 像素 × DPR² 真的会吃掉上百 MB。
       1.5 在 1366 工控机上肉眼分不出差别，但内存少一半。 */
    state.dpr = Math.min(window.devicePixelRatio || 1, layers.length > 6 ? 1.5 : 2);

    /* ⚠ 容器设了 overflow-y:scroll（保证滚动条常驻），所以 clientWidth
       已经扣掉了滚动条 —— 这里再减 24 是容器自己的左右 padding。 */
    var L = layoutFor(host.clientWidth - 24);

    layers.forEach(function (ld) {
      var idx = {};
      (ld.cells || []).forEach(function (c) {
        idx[c.row + ":" + c.col + ":" + c.depth] = c;
      });

      var sec = document.createElement("section");
      sec.className = "wg-block";
      sec.setAttribute("data-layer", String(ld.layer));
      sec.setAttribute("data-testid", "wg-block-" + ld.layer);

      var hd = document.createElement("div");
      hd.className = "wg-block-hd";
      hd.innerHTML = '<span class="wg-block-name">第 ' + ld.layer + ' 层</span>'
        + '<span class="wg-block-stat" data-testid="wg-block-stat-' + ld.layer
        + '"></span>'
        + '<span class="wg-block-veh" data-testid="wg-block-veh-' + ld.layer
        + '"></span>';
      sec.appendChild(hd);

      var cvs = document.createElement("canvas");
      cvs.className = "wg-block-canvas";
      cvs.width = Math.round(L.w * state.dpr);
      cvs.height = Math.round(L.h * state.dpr);
      cvs.style.width = L.w + "px";
      cvs.style.height = L.h + "px";
      sec.appendChild(cvs);

      host.appendChild(sec);

      var b = {
        layer: ld.layer, data: ld, idx: idx, el: sec, canvas: cvs,
        ctx: cvs.getContext("2d"), L: L, veh: [], sig: "",
        /* 这一块在滚动容器里的纵向位置（缓存，滚动时不再读 DOM）。
           为什么缓存：scroll 事件里每帧调 12 次 getBoundingClientRect 会强制同步布局
           （本项目热路径纪律：滚动里不读布局）。 */
        top: 0
      };
      state.blocks.push(b);
      bindBlockEvents(b);
    });

    showEmpty("");
    readColors();
    state.blocks.forEach(function (b) { drawBlock(b); renderBlockHead(b); });
    ensureScrollableToEnd();
    /* 高度都定下来了才量位置：canvas 尺寸在上面那一步才写进 style */
    cacheBlockTops();
    buildLift();
  }

  /* 让**最后一层也能滚到顶部**。
     不补这一下的话，电梯点到第 4、5 层会"跳不到位"：内容只比视口高 465px，
     第 5 层永远到不了顶端，高亮也就跟着停在第 3 层 —— 用户看到的是"点了没反应"。
     补的是一段尾部留白（等于 视口高 − 最后一块高），滚到底时看到的是正常页尾空白。 */
  function ensureScrollableToEnd() {
    var host = els.layers;
    var last = state.blocks[state.blocks.length - 1];
    if (!host || !last) return;
    var h = last.el.getBoundingClientRect().height;
    var need = Math.round(host.clientHeight - h + 8);
    host.style.paddingBottom = Math.max(12, need) + "px";
  }

  /* 记录每块相对滚动容器内容原点的偏移。
     `base = 容器视口顶 - 当前 scrollTop` 与滚动位置无关，
     所以这条式子在任何滚动位置下都成立（换库/改窗口时重算一次即可）。 */
  function cacheBlockTops() {
    var host = els.layers;
    if (!host) return;
    var base = host.getBoundingClientRect().top - host.scrollTop;
    state.blocks.forEach(function (b) {
      b.top = b.el.getBoundingClientRect().top - base;
    });
  }

  /* ---------------- 楼层导航（"电梯"） ---------------- */
  function buildLift() {
    if (!els.lift) return;
    els.lift.innerHTML = "";
    state.blocks.forEach(function (b) {
      var s = b.data.stats || {};
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "wg-lift-btn";
      btn.setAttribute("data-testid", "wg-lift-" + b.layer);
      btn.title = "第 " + b.layer + " 层 · " + (s.total || 0) + " 格"
        + "（占用 " + (s.used || 0) + " · 锁定 " + (s.locked || 0) + "）";
      btn.innerHTML = "<span>" + b.layer + "</span><small>层</small>";
      btn.addEventListener("click", function () { scrollToLayer(b); });
      els.lift.appendChild(btn);
    });
    setActiveLayer(state.blocks.length ? state.blocks[0].layer : null);
  }

  function setActiveLayer(layer) {
    if (!els.lift) return;
    var btns = els.lift.children;
    for (var i = 0; i < btns.length && i < state.blocks.length; i++) {
      var on = state.blocks[i].layer === layer;
      btns[i].classList.toggle("is-on", on);
      /* aria-current 让读屏软件也知道"现在在第几层"，
         只靠配色的话色觉障碍用户读不出来。 */
      btns[i].setAttribute("aria-current", on ? "true" : "false");
    }
  }

  function scrollToLayer(b) {
    var host = els.layers;
    var reduce = window.matchMedia
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    /* 直接设 scrollTop，**不用 scrollIntoView**：
       scrollIntoView({block:'start'}) 会把容器的 padding-top 一起滚掉，
       目标块的标题会被切掉一截（本项目在别处踩过这个坑）。 */
    host.scrollTo({
      top: Math.max(0, b.top - 8),
      behavior: reduce ? "auto" : "smooth"
    });
    setActiveLayer(b.layer);
  }

  /* 滚动时高亮"当前层"：判定线放在视口上方 1/4 处。
     放正中会让两块交界处来回跳（滚到边界时上行下行都命中，按钮闪）。 */
  function syncLiftFromScroll() {
    var host = els.layers;
    if (!host || !state.blocks.length) return;
    var marker = host.scrollTop + host.clientHeight * 0.25;
    var cur = state.blocks[0].layer;
    state.blocks.forEach(function (b) {
      if (b.top <= marker) cur = b.layer;
    });
    setActiveLayer(cur);
  }

  /** 库区划分（2026-11-12）：来自库级外观；旧发布路径没有这个字段 → 空数组。 */
  function zoneList() {
    var style = state.data && state.data.library && state.data.library.canvas_style;
    if (!style || style.structure_mismatch || style.ambiguous) return [];
    if (!Array.isArray(style.zones)) return [];
    return style.zones.filter(function (zone) {
      return /^#[0-9a-f]{6}$/i.test(zone.color || "")
        && Number(zone.from_col) > 0 && Number(zone.to_col) >= Number(zone.from_col);
    });
  }

  function renderBlockHead(b) {
    var s = b.data.stats || {};
    var statEl = b.el.querySelector(".wg-block-stat");
    if (statEl) {
      statEl.textContent = (s.total || 0) + " 格 · 空闲 " + (s.free || 0)
        + " · 占用 " + (s.used || 0) + " · 锁定 " + (s.locked || 0)
        + " · 损坏 " + (s.damaged || 0) + " · 未建档 " + (s.unregistered || 0) + " · 不存在 " + (s.absent || 0);
    }
    /* 分区名写在**头部文字**里，不画进画布：单块时标题带只有 6px，
       段名画进画布一定会压住第一行格子。 */
    var statTxt = statEl ? statEl.textContent : "";
    var zones = zoneList();
    if (statEl && zones.length) {
      statEl.textContent = statTxt + " ｜ 分区 "
        + zones.map(function (zone) {
          return zone.name + " " + zone.from_col + "–" + zone.to_col + " 列";
        }).join(" · ");
    }
    var vehEl = b.el.querySelector(".wg-block-veh");
    if (vehEl) {
      var n = (b.veh || []).length;
      vehEl.innerHTML = n
        ? "车 " + n + (state.veh.sim ? ' <i class="wg-sim">演示</i>' : "")
        : "";
    }
  }

  /* ---------------- 绘制 ---------------- */
  function drawBlock(b) {
    var L = b.L, d = b.data;
    ctx = b.ctx;
    ctx.setTransform(state.dpr, 0, 0, state.dpr, 0, 0);
    ctx.clearRect(0, 0, L.w, L.h);
    ctx.font = "11px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";

    /* 按块绘制：每块内部都是一套完整的"排 + 巷道 + 列号轴" */
    for (var chunk = 0; chunk < L.chunks; chunk++) {
      var top = chunkTopY(L, chunk);
      var colFrom = chunk * L.chunkCols + 1;
      var colTo = Math.min(L.cols, colFrom + L.chunkCols - 1);
      var span = (colTo - colFrom + 1) * (L.blockW + L.gap) - L.gap;

      /* 块标题：多块时告诉人"这是哪几列"，否则会以为只画了一部分。
         画在标题带里（top 之上 titleH 的空间），不压格子。 */
      if (L.chunks > 1) {
        ctx.fillStyle = colors.text2;
        ctx.textAlign = "left";
        ctx.fillText("第 " + mapAxes(L, 1, colFrom, 1).col + "–" + mapAxes(L, 1, colTo, 1).col + " 列", L.labelW, top - 8);
        ctx.textAlign = "center";
      }

      /* 库区色带（2026-11-12）：底色 10% + 顶边 3px。
         为什么用低透明度而不是实色：格子本身还要靠填充色表达状态（占用/锁定），
         底色一浓就把状态盖掉了 —— 那时"有货的格子去哪儿了"会被当成数据丢失。
         方向反转时按**显示列**求交：mapAxes 是绘制与命中公用的映射，色带也走它，
         否则一反转色带就跑到别的列上去。 */
      zoneList().forEach(function (zone) {
        var ca = mapAxes(L, 1, Number(zone.from_col), 1).col;
        var cb = mapAxes(L, 1, Number(zone.to_col), 1).col;
        var a = Math.min(ca, cb), b = Math.max(ca, cb);
        a = Math.max(a, colFrom); b = Math.min(b, colTo);
        if (b < a) return;
        var x0 = L.labelW + (a - colFrom) * (L.blockW + L.gap);
        var x1 = L.labelW + (b - colFrom) * (L.blockW + L.gap) + L.blockW;
        ctx.globalAlpha = 0.10;
        ctx.fillStyle = zone.color;
        ctx.fillRect(x0, top, x1 - x0, L.rows * L.rowH);
        ctx.globalAlpha = 1;
        ctx.fillStyle = zone.color;
        ctx.fillRect(x0, top, x1 - x0, 3);
      });

      /* 巷道带（每块各自一条） */
      for (var lane = 1; lane <= Math.floor(L.rows / 2); lane++) {
        var ay = top + (2 * lane - 2) * L.rowH + 6 + L.cellH;
        ctx.fillStyle = colors.text;
        ctx.globalAlpha = 0.05;
        ctx.fillRect(L.labelW - 6, ay, span, L.aisleH);
        ctx.globalAlpha = 0.35;
        ctx.strokeStyle = colors.text;
        ctx.setLineDash([5, 5]);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(L.labelW - 6, ay + L.aisleH / 2);
        ctx.lineTo(L.labelW - 6 + span, ay + L.aisleH / 2);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
        /* 巷道名画在**巷道带里靠左四分之一处**：
           ① 不再挤在左边 52px 标签列（会和"第N排"、出入口方块三者互相遮挡）；
           ② 也不放正中 —— 正中是竖向通道的位置，字会压在通道线上（截图验过）。 */
        ctx.globalAlpha = 0.55;
        ctx.fillStyle = colors.text2;
        /* 位置夹一下：既别撞竖向通道，也别跑出这一块的实际列宽
           （最后一块列少，通道被拉到左边，25% 就会正好压在通道上）。 */
        var labelX = Math.min(L.labelW + L.chunkW * 0.25,
                              connectorX(L, chunk) - 30);
        ctx.fillText("巷道 " + lane, labelX, ay + L.aisleH / 2);
        ctx.globalAlpha = 1;
      }

      /* 竖向通道（块内）：连接各巷道的连通段，车要从这里换巷道 */
      var vx = connectorX(L, chunk);
      var vy0 = top + 6, vy1 = top + L.rows * L.rowH;
      ctx.globalAlpha = 0.08;
      ctx.fillStyle = colors.text;
      ctx.fillRect(vx - L.aisleH / 2, vy0, L.aisleH, vy1 - vy0);
      ctx.globalAlpha = 0.35;
      ctx.strokeStyle = colors.text;
      ctx.setLineDash([5, 5]);
      ctx.beginPath();
      ctx.moveTo(vx, vy0 + L.cellH / 2);
      ctx.lineTo(vx, vy1 - L.aisleH / 2);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;

      /* 格口 */
      for (var row = 1; row <= L.rows; row++) {
        var y0 = top + (row - 1) * L.rowH + 6;
        ctx.fillStyle = colors.text2;
        ctx.textAlign = "left";
        ctx.fillText("第" + mapAxes(L, row, 1, 1).row + "排", 2, y0 + L.cellH / 2 + 4);
        ctx.textAlign = "center";
        for (var col = colFrom; col <= colTo; col++) {
          for (var dep = 1; dep <= L.depths; dep++) {
            var logical = mapAxes(L, row, col, dep);
            var c = b.idx[logical.row + ":" + logical.col + ":" + logical.depth];
            var st = c ? c.state : "unregistered";
            var r = cellRect(L, row, col, dep);
            drawCell(r.x, r.y, r.w, r.h, st, c,
                     !!(c && state.sel && state.sel.layer === b.layer
                        && state.sel.cell.code === c.code),
                     !!(c && state.hover && state.hover.layer === b.layer
                        && state.hover.code === c.code));
          }
        }
      }

      /* 列号轴（每块一根，数字是真实列号） */
      if (L.blockW >= 18) {
        ctx.fillStyle = colors.text2;
        var axisY = top + L.rows * L.rowH + 14;
        for (var col2 = colFrom; col2 <= colTo; col2++) {
          var cellLeft = cellRect(L, 1, col2, 1).x;
          ctx.fillText(String(mapAxes(L, 1, col2, 1).col), cellLeft + L.blockW / 2, axisY);
        }
      }
    }

    drawStations(b);
    drawVehicles(b);
    if (!(d.cells || []).length) {
      ctx.fillStyle = colors.text2;
      ctx.textAlign = "left";
      ctx.fillText("这一层没有格口（规格里也没有）", L.labelW, 20);
    }
  }

  function drawCell(x, y, w, h, st, cell, selected, hovered) {
    if (st === "absent") {
      ctx.fillStyle = colors.absent;
      ctx.fillRect(x, y, w, h);
    } else if (st === "unregistered") {
      /* 未建档：灰底 + 斜纹，让人一眼看出"这里有位置但没建" */
      ctx.fillStyle = colors.unreg;
      ctx.fillRect(x, y, w, h);
      ctx.save();
      ctx.beginPath();
      ctx.rect(x, y, w, h);
      ctx.clip();
      ctx.strokeStyle = colors.unregLine;
      ctx.lineWidth = 1;
      /* 斜纹按**较长边**铺：格口不再是正方形，用 w 会把高格子的下半截空着。 */
      var span = Math.max(w, h);
      for (var i = -span; i < span; i += 6) {
        ctx.beginPath();
        ctx.moveTo(x + i, y + h);
        ctx.lineTo(x + i + span, y);
        ctx.stroke();
      }
      ctx.restore();
    } else if (st === "free") {
      /* 空闲格：用**文字色的低透明度**填，而不是 --panel-2 ——
         后者在暗色主题下与底色几乎一样，整屏会糊成一片黑（截图验过）。
         这样明暗两套主题都自动成立：暗色下是"淡白格"，亮色下是"淡灰格"。 */
      ctx.globalAlpha = 0.10;
      ctx.fillStyle = colors.text;
      ctx.fillRect(x, y, w, h);
      ctx.globalAlpha = 1;
    } else {
      ctx.fillStyle = (st === "locked" || st === "damaged") ? colors.locked : colors.used;
      ctx.fillRect(x, y, w, h);
    }
    /* 描边同理走"文字色 + 低透明度"，而不是写死 rgba(0,0,0,.10)：
       后者在暗色主题下等于没有边框。 */
    if (selected) {
      ctx.globalAlpha = 1; ctx.strokeStyle = "#111827"; ctx.lineWidth = 2;
    } else if (hovered) {
      ctx.globalAlpha = 1; ctx.strokeStyle = "#374151"; ctx.lineWidth = 1.5;
    } else {
      var style = state.data && state.data.library && state.data.library.canvas_style;
      var outline = style && !style.structure_mismatch && !style.ambiguous && /^#[0-9a-f]{6}$/i.test(style.color || '') ? style.color : colors.text;
      ctx.globalAlpha = 0.28; ctx.strokeStyle = outline; ctx.lineWidth = 1;
    }
    ctx.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
    ctx.globalAlpha = 1;
    if (selected) {
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1;
      ctx.strokeRect(x + 2.5, y + 2.5, w - 5, h - 5);
    }
    if (cell && w >= 18 && h >= 14) {
      /* 有货的格子写数量（4 位数以内写得下），没货不写 —— 满屏 0 反而看不清 */
      var q = Number(cell.qty || 0);
      /* 数量只写在**占用**格上：锁定格即使有货也拣不出来，
         在它上面写数字会让人以为"这格能用"。 */
      if (q > 0 && st === "used") {
        ctx.fillStyle = "#ffffff";
        ctx.font = "10px system-ui, sans-serif";
        ctx.fillText(q >= 10000 ? "1w+" : String(q), x + w / 2, y + h / 2);
      }
    }
  }

  /* ---------------- 车辆与轨迹 ---------------- */
  function cellCenter(L, node) {
    /* 一律走 cellRect：块内坐标 + 块偏移都在那一个函数里，别在这里重算。 */
    var p = mapAxes(L, node.row, node.col, node.depth || 1);
    var r = cellRect(L, p.row, p.col, p.depth);
    return { x: r.x + r.w / 2, y: r.y + r.h / 2 };
  }
  function aisleY(L, lane, chunk) {
    var top = chunkTopY(L, chunk || 0) + (2 * lane - 2) * L.rowH + 6;
    return top + L.cellH + L.aisleH / 2;
  }
  function stationX(L, side, chunk) {
    /* 出入口方块**落在巷道带里**（格子之间本来就是空的），
       不再往左边标签列里挤 —— 挤进去会压住"第N排"和"巷道 N"（截图验过）。
       右端要按**这一块实际有多少列**算：最后一块常常不满（68 列分 4 块，
       最后一块只有 8 列），按满宽算会把出库口甩到一片空白里。 */
    if (side === "left") return L.labelW + 12;
    var actual = Math.min(L.chunkCols, L.cols - (chunk || 0) * L.chunkCols);
    return L.labelW + actual * (L.blockW + L.gap) - L.gap - 12;
  }
  function connectorX(L, chunk) {
    /* 竖向通道画在**这一块实际有列的范围**里：最后一块常常不满
       （四向库 68 列分 4 块，最后一块只有 8 列），按 chunkCols 取中点
       会把它画到空白处去。 */
    var actual = Math.min(L.chunkCols, L.cols - chunk * L.chunkCols);
    var mid = Math.max(1, Math.floor(actual / 2));
    return L.labelW + mid * (L.blockW + L.gap) - L.gap / 2;
  }
  function aisleOfRow(L, row) {
    var lane = (row % 2 === 1) ? (row + 1) / 2 : row / 2;
    return Math.max(1, Math.min(Math.max(1, Math.floor(L.rows / 2) || 1), lane));
  }
  function displayLane(L, lane) {
    var visualRow = mapAxes(L, Math.max(1, Math.min(L.rows, lane * 2 - 1)), 1, 1).row;
    return aisleOfRow(L, visualRow);
  }

  /* 把一台车的行走路径算成折线（局部坐标）：
     · 模拟车（带 lane）：直接沿巷道直线；
     · 真实任务（from/to 两个库位）：出货位 → 所在巷道 → 目标巷道 → 入货位。
     为什么要折线：真实搬运不是从格子到格子的直线（会穿过货架），
     必须"先出到巷道、沿巷道走、再进位"。 */
  function vehPath(L, item) {
    /* 所有路径都在**目标格口所在的那一块**里画：块是独立的，
       跨块连线会在两块之间的空白里乱飘。 */
    var anchor = item.to || item.from;
    var chunk = anchor ? chunkOfCol(L, mapAxes(L, anchor.row, anchor.col, anchor.depth || 1).col) : 0;

    if (item.kind === "putaway" && item.to) {
      var ya1 = aisleY(L, displayLane(L, item.lane || 1), chunk);
      var c1 = cellCenter(L, item.to);
      return [{ x: stationX(L, "left", chunk), y: ya1 }, { x: c1.x, y: ya1 },
              { x: c1.x, y: c1.y }];
    }
    if (item.kind === "pick" && item.from) {
      var ya2 = aisleY(L, displayLane(L, item.lane || 1), chunk);
      var c2 = cellCenter(L, item.from);
      return [{ x: c2.x, y: c2.y }, { x: c2.x, y: ya2 },
              { x: stationX(L, "right", chunk), y: ya2 }];
    }
    if (item.lane) {
      var y = aisleY(L, displayLane(L, item.lane), chunk);
      var x1 = cellCenter(L, { row: 1, col: item.from_col, depth: 1 }).x;
      var x2 = cellCenter(L, { row: 1, col: item.to_col, depth: 1 }).x;
      return [{ x: x1, y: y }, { x: x2, y: y }];
    }
    var a = cellCenter(L, item.from);
    var b = cellCenter(L, item.to);
    var fromPos = mapAxes(L, item.from.row, item.from.col, item.from.depth || 1);
    var toPos = mapAxes(L, item.to.row, item.to.col, item.to.depth || 1);
    var fromChunk = chunkOfCol(L, fromPos.col), toChunk = chunkOfCol(L, toPos.col);
    var ya = aisleY(L, aisleOfRow(L, fromPos.row), fromChunk);
    var yb = aisleY(L, aisleOfRow(L, toPos.row), toChunk);
    var cxa = connectorX(L, fromChunk), cxb = connectorX(L, toChunk);
    return [{ x: a.x, y: a.y }, { x: a.x, y: ya }, { x: cxa, y: ya },
            { x: cxb, y: yb }, { x: b.x, y: yb }, { x: b.x, y: b.y }];
  }
  function alongPath(points, t) {
    var segs = [], total = 0;
    for (var i = 1; i < points.length; i++) {
      var len = Math.hypot(points[i].x - points[i - 1].x,
                           points[i].y - points[i - 1].y);
      segs.push(len); total += len;
    }
    var want = total * t, acc = 0, pos = points[0];
    for (var k = 0; k < segs.length; k++) {
      if (acc + segs[k] >= want) {
        var r = segs[k] ? (want - acc) / segs[k] : 0;
        pos = { x: points[k].x + (points[k + 1].x - points[k].x) * r,
                y: points[k].y + (points[k + 1].y - points[k].y) * r };
        return { pos: pos, done: k + r };
      }
      acc += segs[k];
    }
    return { pos: points[points.length - 1], done: segs.length };
  }

  /* 入库口 / 出库口：画成贴在巷道带两端的方块，块里写一个字（入/出）。
     为什么写字而不是在旁边标"入库口"：巷道带只有 10–18px 高，
     文字标不下，硬塞就会压到上一排格子；一个字 + 图例足够认。 */
  function drawStations(b) {
    var L = b.L;
    var list = [{ side: "left", tag: "入", color: "#22c55e" },
                { side: "right", tag: "出", color: "#f59e0b" }];
    var laneCount = Math.max(1, Math.floor(L.rows / 2));
    var w = Math.min(26, Math.max(18, Math.round(L.aisleH * 1.6)));
    var h = Math.max(10, L.aisleH);
    for (var chunk = 0; chunk < L.chunks; chunk++) {
      list.forEach(function (st) {
        for (var lane = 1; lane <= laneCount; lane++) {
          var y = aisleY(L, lane, chunk);
          var x = stationX(L, st.side, chunk);
          var bx = x - w / 2, by = y - h / 2;
          ctx.fillStyle = st.color;
          ctx.globalAlpha = 0.9;
          ctx.fillRect(bx, by, w, h);
          ctx.globalAlpha = 1;
          ctx.strokeStyle = "#ffffff";
          ctx.lineWidth = 1;
          ctx.strokeRect(bx, by, w, h);
          if (h >= 11 && w >= 14) {
            ctx.fillStyle = "#ffffff";
            ctx.fillText(st.tag, x, y + 0.5);
          }
        }
      });
    }
  }

  function drawVehicles(b) {
    var L = b.L;
    (b.veh || []).forEach(function (item) {
      var path = vehPath(L, item);
      if (!path || path.length < 2) return;
      var t = Math.max(0, Math.min(1, Number(item.progress) || 0));
      var walked = alongPath(path, t);
      var x = walked.pos.x, y = walked.pos.y;

      /* 路径分色 + 底色带 + 箭头：
         入库（putaway）绿、出库（pick）橙 —— 两类作业一眼分得清；
         底色先画一条粗的半透明线（"这条路在走"），再叠细实线与箭头。 */
      var kindColor = "#3b82f6";
      if (item.kind === "pick") kindColor = "#f59e0b";
      if (item.kind === "putaway") kindColor = "#22c55e";

      ctx.save();
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      /* ① 底色带 */
      ctx.beginPath();
      path.forEach(function (pt, i) {
        if (i === 0) ctx.moveTo(pt.x, pt.y); else ctx.lineTo(pt.x, pt.y);
      });
      ctx.strokeStyle = kindColor;
      ctx.globalAlpha = 0.22;
      ctx.lineWidth = Math.max(7, Math.min(12, L.aisleH * 0.5));
      ctx.stroke();
      /* ② 中心线（虚线表示"预定路线"；真实任务实线） */
      ctx.globalAlpha = 0.85;
      ctx.lineWidth = 1.5;
      ctx.setLineDash(item.source === "sim" ? [5, 4] : []);
      ctx.stroke();
      ctx.setLineDash([]);
      /* ③ 终点箭头 */
      var last = path[path.length - 1], prev = path[path.length - 2];
      var ang = Math.atan2(last.y - prev.y, last.x - prev.x);
      var ah = Math.max(6, Math.min(10, L.aisleH * 0.45));
      ctx.globalAlpha = 1;
      ctx.fillStyle = kindColor;
      ctx.beginPath();
      ctx.moveTo(last.x, last.y);
      ctx.lineTo(last.x - ah * Math.cos(ang - 0.4), last.y - ah * Math.sin(ang - 0.4));
      ctx.lineTo(last.x - ah * Math.cos(ang + 0.4), last.y - ah * Math.sin(ang + 0.4));
      ctx.closePath();
      ctx.fill();
      ctx.restore();

      /* 小车：实心圆 + 白边 + 编号 */
      ctx.beginPath();
      /* 圆点半径跟着巷道带宽走：原来 max(7, cell*0.42) 在 56px 格子上会到 23px，
         比巷道还宽、压住整排货架（用户反馈"点太大"）。 */
      ctx.arc(x, y, Math.max(4, Math.min(9, L.aisleH * 0.34)), 0, Math.PI * 2);
      ctx.fillStyle = kindColor;
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();
      ctx.fillStyle = "#ffffff";
      ctx.font = "10px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      var tag = (item.code || "").replace(/^SIM-L\d+-/, "");
      if (L.cell >= 22) ctx.fillText(tag.slice(-2), x, y);
    });
  }

  /* ---------------- 命中测试 ---------------- */
  function hitTest(ev, b) {
    var L = b.L;
    var rect = b.canvas.getBoundingClientRect();
    /* canvas 的 CSS 尺寸就是逻辑尺寸（1:1），所以不需要再除以缩放比 */
    var px = ev.clientX - rect.left;
    var py = ev.clientY - rect.top;
    if (px < 0 || py < 0) return null;

    /* 先定位"第几块"—— 这是分块布局里最容易写错的一步：
       漏掉它就会"点在第二块、命中第一块的格口"，而且不报错。 */
    var chunk = Math.floor(py / L.chunkH);
    if (chunk < 0 || chunk >= L.chunks) return null;
    var localY = py - chunkTopY(L, chunk);
    var row = Math.floor(localY / L.rowH) + 1;
    if (row < 1 || row > L.rows) return null;      /* 落在列号轴上 */

    var relX = px - L.labelW;
    if (relX < 0) return null;
    var lc = Math.floor(relX / (L.blockW + L.gap)) + 1;
    if (lc < 1 || lc > L.chunkCols) return null;
    var col = chunk * L.chunkCols + lc;
    if (col > L.cols) return null;

    var inBlock = relX - (lc - 1) * (L.blockW + L.gap);
    var dep = Math.floor(inBlock / (L.cell + L.gap)) + 1;
    /* 落在方块之间的缝隙上时吸附到最近的一格（缝隙 ~8px，点偏就落空） */
    if (dep < 1) dep = 1;
    if (dep > L.depths) dep = L.depths;
    var logical = mapAxes(L, row, col, dep);
    return b.idx[logical.row + ":" + logical.col + ":" + logical.depth] || null;
  }

  function renderSide() {
    var s = state.sel;
    if (!s || !s.cell) {
      els.side.innerHTML = '<h2>格口详情</h2>'
        + '<p class="wg-side-hint">点任意方块查看</p>';
      return;
    }
    var c = s.cell;
    var lib = state.data.library;
    var st = c.stock || null;
    /* 物料与来源单据来自接口下发的 cell.stock（有货才有）。
       为什么不在这里再发一次请求：一格一点就多一次往返，
       而全库格口数据本来就已经在手里了。 */
    var stockHtml = st
      ? '<dt>物料</dt><dd>' + esc(st.material_code
          + (st.material_name ? " · " + st.material_name : "")) + '</dd>'
        + '<dt>批次</dt><dd>' + (st.batch_no ? esc(st.batch_no) : "—") + '</dd>'
        + '<dt>数量</dt><dd>' + esc(Number(st.quantity)) + " "
          + esc(st.unit || "") + '</dd>'
        + '<dt>来源单据</dt><dd>' + (st.ref_no
            ? esc(st.ref_no) + (st.ref_name ? " · " + esc(st.ref_name) : "")
            : "—") + '</dd>'
        + (st.rows > 1
            ? '<dt>该位批次</dt><dd>' + st.rows + ' 批（此处显示数量最大的一批）</dd>'
            : "")
      : '<dt>物料</dt><dd>—</dd>';
    els.side.innerHTML = '<h2>格口详情</h2><dl>'
      + '<dt>编号</dt><dd>' + esc(c.code) + '</dd>'
      + '<dt>位置</dt><dd>第 ' + c.row + ' 排 · 第 ' + c.col + ' 列 · 第 '
      + s.layer + ' 层 · ' + c.depth + ' 深</dd>'
      + '<dt>状态</dt><dd><span class="tag ' + c.state + '">'
      + (STATE_LABEL[c.state] || c.state) + '</span></dd>'
      + (c.damage_reason ? '<dt>损坏原因</dt><dd>' + esc(c.damage_reason) + '</dd>' : '')
      + '<dt>库存</dt><dd>' + (Number(c.qty) > 0 ? esc(c.qty) : "—") + '</dd>'
      + stockHtml
      + '<dt>所属库</dt><dd>' + esc(lib.name || lib.code) + '</dd>'
      + '</dl>';
  }

  /* 侧栏内容来自接口，虽然不是用户输入，但物料名/单据名可能带 < > 等字符，
     直接拼进 innerHTML 会把布局打乱（真实数据里出现过「<临时>」这种备注）。 */
  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  /* ---------------- 事件 ---------------- */
  function bindBlockEvents(b) {
    b.canvas.addEventListener("mousemove", function (ev) {
      var c = hitTest(ev, b);
      var code = c ? c.code : null;
      var same = state.hover && state.hover.layer === b.layer
                 && state.hover.code === code;
      if (same) return;
      /* 只重绘鼠标所在的这一块：跨块全量重绘在四向库上会卡 */
      state.hover = code ? { layer: b.layer, code: code } : null;
      b.canvas.title = c ? c.code + "（" + (STATE_LABEL[c.state] || "") + "）" : "";
      drawBlock(b);
    });
    b.canvas.addEventListener("mouseleave", function () {
      if (state.hover && state.hover.layer === b.layer) {
        state.hover = null;
        drawBlock(b);
      }
    });
    b.canvas.addEventListener("click", function (ev) {
      var c = hitTest(ev, b);
      var prev = state.sel;
      /* 存**整条格口 + 层号**：侧栏要显示排/列/深/层/库存/状态，
         只存 code 的话 renderSide 里全是 undefined（本轮踩过）。 */
      state.sel = c ? { layer: b.layer, cell: c } : null;
      /* 只重绘受影响的两块（原来的选中块 + 现在的选中块） */
      if (prev && prev.layer !== b.layer) {
        var pb = blockOf(prev.layer);
        if (pb) drawBlock(pb);
      }
      drawBlock(b);
      renderSide();
    });
  }

  function blockOf(layer) {
    for (var i = 0; i < state.blocks.length; i++) {
      if (state.blocks[i].layer === layer) return state.blocks[i];
    }
    return null;
  }

  /* 骨架缺失时的**可见**报错。
     为什么不直接 return：2026-10-31 真实发生过 —— 改了页面模板但后端进程没重启
     （Django 6.1 的模板缓存在进程内存里，而静态 JS 是每次从磁盘读），
     浏览器拿到的是「新脚本 + 旧模板」，脚本找不到 #wgLayers 就静默退出，
     结果是**整页空白、控制台一条报错都没有**，用户只能看到一片白。
     静默失效比报错难查十倍，所以这里必须说话。 */
  function showSkeletonMismatch(missing) {
    var box = document.createElement("div");
    box.setAttribute("data-testid", "wg-skeleton-mismatch");
    box.style.cssText = "margin:24px;padding:16px 18px;max-width:760px;"
      + "border:1px solid #f59e0b;border-radius:8px;background:#fffbeb;"
      + "color:#92400e;font:14px/1.75 system-ui,sans-serif";
    box.innerHTML = "<b>页面骨架与脚本不是同一版</b><br>"
      + "脚本找不到 <code>" + missing + "</code>。最常见的原因是"
      + "<b>改了页面模板但后端进程没重启</b> —— Django 的模板缓存放在进程内存里，"
      + "而静态脚本是每次从磁盘读，于是浏览器拿到「新脚本 + 旧页面」。<br>"
      + "处理：重启后端进程，然后按 Ctrl+F5 强制刷新。";
    document.body.appendChild(box);
  }

  /* ---------------- 初始化 ---------------- */
  /* ---------------- 库清单 / 「新增仓库·编辑模板」（2026-11-12） ----------------
     为什么把 racks 的读取抽出来：编辑模板保存后要重读（差异、can_edit 可能变），
     而 init 里原来是一段内联 fetch，没法复用。抽出来只为一件事 —— 少一份。

     ## 权限：隐藏而不是禁用
     用户原话「编辑、新增 作为单独的权限需要管理员配置；不是所有用户都能看到」。
     所以按钮初始 hidden，只有 `can_add` / `can_edit` 为真才摘掉。
     隐藏与后端的闸同源（都读 `/asrs/racks/` 的出参），不会出现"界面能点、接口 403"。 */
  function currentRack() {
    var hit = null;
    (state.racks || []).forEach(function (rack) { if (rack.library === state.lib) hit = rack; });
    return hit;
  }

  function loadRacks(done) {
    fetch("/api/v1/wms/asrs/racks/", { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("读取立库失败"); return r.json(); })
      .then(function (body) {
        if (Array.isArray(body.data) && body.data.length) {
          state.racks = body.data;
          LIBS = body.data.map(function (r) { return { code: r.library, label: r.name }; });
          var requested = new URLSearchParams(location.search).get("library");
          if (LIBS.some(function (l) { return l.code === requested; })) state.lib = requested;
          else if (!LIBS.some(function (l) { return l.code === state.lib; })) state.lib = LIBS[0].code;
          fillSelect(els.lib, LIBS.map(function (l) { return { value: l.code, label: l.label }; }), state.lib);
        }
      })
      .catch(function () {})
      .finally(function () { syncRackActions(); if (done) done(); });
  }

  function syncRackActions() {
    var rack = currentRack();
    var add = document.getElementById("wgAddRack");
    var edit = document.getElementById("wgEditRack");
    /* can_add 是"这个人能不能新增"，与选哪座库无关；后端每行都带同一个值。 */
    var canAdd = !!(rack && rack.can_add);
    if (add) add.hidden = !canAdd;
    if (edit) edit.hidden = !(rack && rack.can_edit);
  }

  function bindRackActions() {
    var add = document.getElementById("wgAddRack");
    var edit = document.getElementById("wgEditRack");
    if (add) add.onclick = function () {
      var rack = currentRack();
      if (!rack || !window.AsrsRackForm) return;
      window.AsrsRackForm.openCreate({
        rack: rack,
        onDone: function (res) {
          /* 新库已生成：把视线切过去。不留在老库上，否则用户会以为"没成功"。 */
          var lib = (res.rack && res.rack.library) || "";
          if (lib) location.href = "/app/wms-grid/?library=" + encodeURIComponent(lib);
        }
      });
    };
    if (edit) edit.onclick = function () {
      var rack = currentRack();
      if (!rack || !window.AsrsRackForm) return;
      window.AsrsRackForm.openEdit({
        rack: rack,
        onDone: function () {
          /* 参数与外观都可能变：库清单（差异/can_edit）与格口一起重读。
             不刷新整页 —— 这一页常被单独开一个窗口贴在工位上。 */
          loadRacks(load);
        }
      });
    };
  }

  function init() {
    /* 预览态由 URL 决定，页面生命周期内不变 —— 不放进可切换的状态里，
       免得后来人以为有个按钮能切它。 */
    state.preview = new URLSearchParams(location.search).get("preview") === "1";
    els.lib = document.getElementById("wgLib");
    els.stat = document.getElementById("wgStat");
    els.hint = document.getElementById("wgHint");
    els.layers = document.getElementById("wgLayers");
    els.lift = document.getElementById("wgLift");
    els.side = document.getElementById("wgSide");
    els.empty = document.getElementById("wgEmpty");
    if (!els.lib || !els.layers) {
      showSkeletonMismatch(els.layers ? "#wgLib" : "#wgLayers");
      return;
    }

    /* 滚动同步"当前层"：用 rAF 合并，避免一次滚动触发十几次 class 切换。
       passive: true —— 这个监听不阻止默认行为，别让浏览器为它等主线程。 */
    var ticking = false;
    els.layers.addEventListener("scroll", function () {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(function () {
        ticking = false;
        syncLiftFromScroll();
      });
    }, { passive: true });

    fillSelect(els.lib, LIBS.map(function (l) {
      return { value: l.code, label: l.label };
    }), state.lib);

    els.lib.addEventListener("change", function () {
      state.seed = 0;
      state.lib = els.lib.value;
      syncRackActions();
      load();
    });
    var reload = document.getElementById("wgReload");
    if (reload) reload.addEventListener("click", function () {
      state.seed = (state.seed || 0) + 1;   /* 刷新 = 换一条路线 */
      load();
    });

    /* 窗口尺寸变化：格子大小要重算（工控机上常有人把窗口拖来拖去）。
       重建整页而不是只重设画布大小 —— 画布尺寸一变，之前画的就全清了，
       与其补一堆重绘逻辑，不如走同一条 buildBlocks 路径（单一入口少 bug）。 */
    var t = null;
    window.addEventListener("resize", function () {
      clearTimeout(t);
      t = setTimeout(function () {
        if (!state.data) return;
        buildBlocks();
        applyVehicles();
        renderSide();
      }, 160);
    });

    bindRackActions();
    loadRacks(load);
    setInterval(refreshCanvasStyle, 10000);
    setInterval(refreshSlotStates, 10000);
    window.addEventListener('focus', refreshCanvasStyle);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
