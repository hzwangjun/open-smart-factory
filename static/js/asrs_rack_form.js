/* 立库参数配置表单（新增仓库 / 编辑模板）—— 库位网格与立库 3D 视图**共用一份**
   ============================================================================
   ## 为什么抽成共享组件（而不是两页各写一套）

   用户要求原话：「两个页面的交互与参数逻辑保持一致」。两页各写一套的后果不是"难看"，
   是**字段集合与校验迟早分叉**：这页能填单排进深、那页填不了；这页库区最多 6 段、
   那页 12 段。分叉不会报错，只会让同一个人在两个页面得到不同结果。

   所以：字段、默认值、校验、提交顺序（先参数后外观）只在这里写一次。

   ## 两种模式，步骤刻意不同

     create：以**当前库为模板**预填 → 改 → POST 新库 → PUT 外观 → 跳到新库
     edit  ：改当前库 → PATCH（带 revision）→ PUT 外观 → 本页刷新

   create 不能"边改边看当前页"：新库还不存在，当前页画的是老库。
   所以 create 的"实时"体现在——确认后立刻生成并**把视线切到新库**（闭环在页面级）。
   edit 的"实时"是保存后本页立即重画，不需要刷新整页、更不需要发布。

   ## 为什么不复用一个"通用表单"给其他实体

   这份表单的字段语义全是立库的：列/排/深/层决定格口数，库区按列区间分段，
   横梁色只影响 3D 框架。抽成"通用"会让它变成一个满是 if 的壳子。
   ============================================================================ */
(function () {
  "use strict";

  var RACK_API = "/api/v1/wms/asrs/racks/";

  var INT_FIELDS = [
    { k: "cols", label: "列数", min: 1, def: 13 },
    { k: "rows", label: "排数", min: 1, def: 4, options: [1, 2, 4] },
    { k: "depths", label: "深数", min: 1, def: 2, options: [1, 2, 4] },
    { k: "levels", label: "层数", min: 1, def: 5 },
    { k: "aisles", label: "巷道数", min: 1, def: 1 }
  ];
  var METRE_FIELDS = [
    { k: "w", label: "库房宽（米）" },
    { k: "d", label: "库房深（米）" },
    { k: "h", label: "库房高（米）" }
  ];
  var MM_FIELDS = [
    { k: "rack_depth_mm", label: "单排进深（mm）" },
    { k: "aisle_width_mm", label: "巷道净宽（mm）" }
  ];

  function csrf() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  }

  function req(path, method, body) {
    var init = { method: method || "GET", credentials: "same-origin",
      headers: { Accept: "application/json" } };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.headers["X-CSRFToken"] = csrf();
      init.body = JSON.stringify(body);
    }
    return fetch(path, init).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (!resp.ok) {
          /* 后端的错误文案是写给人看的（"库区 A 与 B 重叠"），直接上屏；
             拿不到就退回状态码，别用一句"操作失败"把信息抹掉。 */
          var detail = data && (data.message || data.detail);
          throw new Error(detail || ("请求失败（HTTP " + resp.status + "）"));
        }
        return data;
      });
    });
  }

  function esc(text) {
    return String(text == null ? "" : text).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  var dialog = null;
  var state = null;

  function ensureDialog() {
    if (dialog) return dialog;
    dialog = document.createElement("dialog");
    dialog.className = "arf";
    dialog.setAttribute("aria-label", "立库参数配置");
    dialog.innerHTML = ''
      + '<form method="dialog" class="arf-form" novalidate>'
      + '  <header class="arf-hd">'
      + '    <strong id="arfTitle">新增仓库</strong>'
      + '    <span class="arf-sub" id="arfSub"></span>'
      + '    <button type="button" class="arf-x" id="arfClose" aria-label="关闭">关闭</button>'
      + '  </header>'
      + '  <div class="arf-body">'
      + '    <section class="arf-sec">'
      + '      <h3>身份</h3>'
      + '      <p class="arf-note" id="arfTplNote"></p>'
      + '      <div class="arf-grid">'
      + '        <label>库名称<input autocomplete="off" id="arfName" maxlength="64" required></label>'
      + '        <label>库身份（编码）<input autocomplete="off" id="arfLibrary" maxlength="16" placeholder="小写字母开头，如 rack_c"></label>'
      + '        <label>库位编码前缀<input autocomplete="off" id="arfZone" maxlength="8" placeholder="如 C"></label>'
      + '        <label>短名<input autocomplete="off" id="arfShort" maxlength="8" placeholder="如 C / 四向"></label>'
      + '      </div>'
      + '      <p class="arf-note" id="arfLibNote"></p>'
      + '    </section>'
      + '    <section class="arf-sec">'
      + '      <h3>格口排布<span class="arf-hint">决定能画多少格</span></h3>'
      + '      <div class="arf-grid" id="arfIntGrid"></div>'
      + '      <div class="arf-derived" id="arfDerived"></div>'
      + '    </section>'
      + '    <section class="arf-sec">'
      + '      <h3>库体尺寸<span class="arf-hint">格口形状按这里的比例画</span></h3>'
      + '      <div class="arf-grid" id="arfMetreGrid"></div>'
      + '      <div class="arf-grid" id="arfMmGrid"></div>'
      + '      <p class="arf-note">单排进深 / 巷道净宽 / 库房高决定 2D 格子的长宽比与 3D 体块比例，改完保存即可在两页看到。</p>'
      + '    </section>'
      + '    <section class="arf-sec">'
      + '      <h3>外观</h3>'
      + '      <div class="arf-grid">'
      + '        <label>格口边框色<input autocomplete="off" id="arfColor" type="color" value="#367d9b"></label>'
      + '        <label>横梁色<input autocomplete="off" id="arfBeam" type="color" value="#df9f46"></label>'
      + '        <label>横梁粗细（米）<input autocomplete="off" id="arfThick" type="number" min="0.03" max="0.4" step="0.01" value="0.08"></label>'
      + '      </div>'
      + '    </section>'
      + '    <section class="arf-sec">'
      + '      <h3>库区划分<span class="arf-hint">按列分段，纯展示，不动库位编号</span></h3>'
      + '      <p class="arf-note">留空 = 不分区。段之间可以有空隙，但**不许重叠**（重叠段在屏上会互相盖住，只能看到一个颜色）。</p>'
      + '      <div id="arfZones" class="arf-zones"></div>'
      + '      <button type="button" class="arf-btn" id="arfZoneAdd">加一段库区</button>'
      + '    </section>'
      + '  </div>'
      + '  <footer class="arf-ft">'
      + '    <p class="arf-err" id="arfErr" role="alert"></p>'
      + '    <button type="button" class="arf-btn" id="arfCancel">取消</button>'
      + '    <button type="button" class="arf-btn arf-primary" id="arfSave">保存并生成</button>'
      + '  </footer>'
      + '</form>';
    document.body.appendChild(dialog);

    dialog.querySelector("#arfClose").onclick = close;
    dialog.querySelector("#arfCancel").onclick = close;
    dialog.querySelector("#arfZoneAdd").onclick = function () {
      pushZone({ name: "", color: "#3b82f6", from_col: "", to_col: "" });
      renderZones();
    };
    dialog.querySelector("#arfSave").onclick = save;
    dialog.addEventListener("cancel", function (event) { event.preventDefault(); close(); });
    /* 表单是 method="dialog"，回车会触发 submit 并**关掉**对话框（还会丢掉已填内容）。
       这里直接拦掉：保存只认「保存」按钮 —— 一个动作一个入口。 */
    dialog.querySelector("form").addEventListener("submit", function (event) { event.preventDefault(); });
    return dialog;
  }

  function close() {
    if (dialog && dialog.open) dialog.close();
    state = null;
  }

  function fieldHtml(id, label, value, opts) {
    opts = opts || {};
    if (opts.options) {
      return '<label>' + label + '<select autocomplete="off" id="' + id + '">'
        + opts.options.map(function (v) {
          return '<option value="' + v + '"' + (Number(value) === Number(v) ? " selected" : "") + '>' + v + "</option>";
        }).join("")
        + "</select></label>";
    }
    return '<label>' + label + '<input autocomplete="off" id="' + id + '" type="number"'
      + ' step="' + (opts.dec ? "0.1" : "1") + '"'
      + (opts.min !== undefined ? ' min="' + opts.min + '"' : "")
      + ' value="' + esc(value) + '"></label>';
  }

  function renderZones() {
    var host = dialog.querySelector("#arfZones");
    host.innerHTML = state.zones.map(function (zone, index) {
      return '<div class="arf-zone" data-i="' + index + '">'
        + '<input autocomplete="off" data-k="name" maxlength="24" placeholder="区名，如 A 区" value="' + esc(zone.name || "") + '">'
        + '<input autocomplete="off" data-k="color" type="color" value="' + esc(zone.color || "#3b82f6") + '">'
        + '<input autocomplete="off" data-k="from_col" type="number" min="1" step="1" placeholder="起列" value="' + esc(zone.from_col || "") + '">'
        + '<span class="arf-dash">–</span>'
        + '<input autocomplete="off" data-k="to_col" type="number" min="1" step="1" placeholder="止列" value="' + esc(zone.to_col || "") + '">'
        + '<button type="button" class="arf-del" data-del="' + index + '" aria-label="删除这段库区">删</button>'
        + "</div>";
    }).join("") || '<p class="arf-note">还没有库区；整座库用统一底色。</p>';
    host.querySelectorAll("[data-del]").forEach(function (btn) {
      btn.onclick = function () {
        state.zones.splice(Number(btn.dataset.del), 1);
        renderZones();
        renderDerived();
      };
    });
    host.querySelectorAll("input").forEach(function (input) {
      input.oninput = function () {
        var row = input.closest(".arf-zone");
        var zone = state.zones[Number(row.dataset.i)];
        zone[input.dataset.k] = input.value;
        renderDerived();
      };
    });
  }

  function pushZone(zone) {
    if (state.zones.length >= 12) return;   /* 后端上限 12 段，前端同步挡一次 */
    state.zones.push(zone);
  }

  /** 派生数：格口数、单格尺寸、库区覆盖列数。改任何字段都重算 —— 这是"实时"的落点。 */
  function renderDerived() {
    var box = dialog.querySelector("#arfDerived");
    var label = dialog.querySelector("#arfLibNote");
    var g = readInts();
    var total = g.cols * g.rows * g.depths * g.levels;
    var bay = Number(dialog.querySelector("#arfW").value) / Math.max(1, g.cols) || 0;
    var depth = (Number(dialog.querySelector("#arfRackDepth").value) || 0) / 1000;
    var layer = Number(dialog.querySelector("#arfH").value) / Math.max(1, g.levels) || 0;
    box.textContent = "格口数 " + total + "（" + g.cols + " × " + g.rows + " × " + g.depths + " × " + g.levels + "）"
      + " ｜ 单格约 " + bay.toFixed(2) + " × " + depth.toFixed(2) + " × " + layer.toFixed(2) + " 米（宽×深×高）";
    if (total > 20000) {
      box.textContent += " ｜ 超过 20000 格：两个视图都不画格口，只画框架";
    }
    var covered = state.zones.reduce(function (sum, zone) {
      var a = Number(zone.from_col), b = Number(zone.to_col);
      return sum + (a > 0 && b >= a ? (b - a + 1) : 0);
    }, 0);
    if (label) {
      label.textContent = state.zones.length
        ? "库区覆盖 " + covered + " / " + g.cols + " 列" + (covered > g.cols ? "（超出列数，保存会被拒）" : "")
        : "";
    }
  }

  function readInts() {
    var out = {};
    INT_FIELDS.forEach(function (field) {
      var raw = Number((dialog.querySelector("#arf" + cap(field.k)).value || "").trim());
      out[field.k] = Number.isFinite(raw) && raw > 0 ? Math.round(raw) : field.def;
    });
    return out;
  }

  function cap(key) {
    return key.charAt(0).toUpperCase() + key.slice(1);
  }

  /** 打开表单。`mode` = create | edit；`rack` 是当前库那一行（模板）。 */
  function open(options) {
    options = options || {};
    var mode = options.mode === "edit" ? "edit" : "create";
    var rack = options.rack || null;
    if (!rack) return Promise.reject(new Error("缺少模板库"));

    ensureDialog();
    state = { mode: mode, rack: rack, zones: [], revision: rack.revision,
      busy: false, onDone: options.onDone || null };

    dialog.querySelector("#arfTitle").textContent = mode === "create" ? "新增仓库" : "编辑模板";
    dialog.querySelector("#arfSub").textContent = mode === "create"
      ? "以「" + (rack.name || rack.library) + "」为模板；改完确认即按新参数生成一座库"
      : "改「" + (rack.name || rack.library) + "」的参数与外观，保存后本页立即重画";
    dialog.querySelector("#arfSave").textContent = mode === "create" ? "保存并生成" : "保存";
    dialog.querySelector("#arfTplNote").textContent = mode === "create"
      ? "下面预填的是模板库的全部参数；库身份必须换一个新的，不能与已有库重复。"
      : "库身份（编码）不可修改：它关联着已建库位，改了那批库位就失去归属。";
    dialog.querySelector("#arfErr").textContent = "";

    dialog.querySelector("#arfName").value = rack.name || "";
    var libInput = dialog.querySelector("#arfLibrary");
    libInput.value = mode === "create" ? "" : (rack.library || "");
    libInput.readOnly = mode === "edit";
    dialog.querySelector("#arfZone").value = rack.zone || "";
    dialog.querySelector("#arfShort").value = rack.short || "";

    dialog.querySelector("#arfIntGrid").innerHTML = INT_FIELDS.map(function (field) {
      return fieldHtml("arf" + cap(field.k), field.label, rack[field.k] != null ? rack[field.k] : field.def, field);
    }).join("");
    dialog.querySelector("#arfMetreGrid").innerHTML = METRE_FIELDS.map(function (field) {
      return fieldHtml("arf" + cap(field.k), field.label, rack[field.k] != null ? rack[field.k] : 0, { dec: true, min: 0 });
    }).join("");
    dialog.querySelector("#arfMmGrid").innerHTML = MM_FIELDS.map(function (field) {
      var value = rack[field.k] != null ? rack[field.k]
        : (field.k === "rack_depth_mm" ? 2400 : 1500);
      return fieldHtml("arf" + (field.k === "rack_depth_mm" ? "RackDepth" : "AisleWidth"), field.label, value, { min: 1 });
    }).join("");

    dialog.querySelectorAll("input[type=number],select").forEach(function (input) {
      input.oninput = renderDerived;
      input.onchange = renderDerived;
    });

    return req(RACK_API + rack.id + "/appearance/").then(function (body) {
      var look = body.appearance || {};
      dialog.querySelector("#arfColor").value = look.color || rack.color || "#367d9b";
      dialog.querySelector("#arfBeam").value = look.beam_color || "#df9f46";
      dialog.querySelector("#arfThick").value = look.beam_thickness != null ? look.beam_thickness : 0.08;
      state.zones = (look.zones || []).map(function (zone) { return Object.assign({}, zone); });
      if (!state.zones.length) {
        /* 首次配外观的库给一个"整库一段"的草稿，省得用户从空列表开始加。
           这只是表单里的初值，用户删掉就不保存。 */
        state.zones = [];
      }
      renderZones();
      renderDerived();
      if (!dialog.open) dialog.showModal();
      requestAnimationFrame(function () { dialog.querySelector("#arfName").focus(); });
    }, function () {
      /* 外观读不到不该挡住参数编辑：用默认色，并在表单里说明一句。 */
      dialog.querySelector("#arfColor").value = rack.color || "#367d9b";
      renderZones();
      renderDerived();
      if (!dialog.open) dialog.showModal();
      dialog.querySelector("#arfErr").textContent = "外观读取失败，先用默认色；保存仍会写入你看到的这些值。";
    });
  }

  function collect() {
    var g = readInts();
    var payload = {
      name: dialog.querySelector("#arfName").value.trim(),
      zone: dialog.querySelector("#arfZone").value.trim(),
      short: dialog.querySelector("#arfShort").value.trim(),
      cols: g.cols, rows: g.rows, depths: g.depths, levels: g.levels, aisles: g.aisles,
      w: Number(dialog.querySelector("#arfW").value),
      d: Number(dialog.querySelector("#arfD").value),
      h: Number(dialog.querySelector("#arfH").value),
      rack_depth_mm: Math.round(Number(dialog.querySelector("#arfRackDepth").value)),
      aisle_width_mm: Math.round(Number(dialog.querySelector("#arfAisleWidth").value))
    };
    var errors = [];
    if (!payload.name) errors.push("请填写库名称");
    if (!payload.zone) errors.push("请填写库位编码前缀");
    if (!payload.short) errors.push("请填写短名");
    if (state.mode === "create") {
      var code = dialog.querySelector("#arfLibrary").value.trim();
      if (!/^[a-z][a-z0-9_]{0,15}$/.test(code)) {
        errors.push("库身份须 1～16 位小写字母/数字/下划线，且以字母开头");
      }
      payload.library = code;
      payload.kind = state.rack.kind;
      payload.type_code = state.rack.type_code || state.rack.kind;
    } else {
      payload.revision = state.revision;
    }
    ["w", "d", "h"].forEach(function (key) {
      if (!Number.isFinite(payload[key]) || payload[key] <= 0) errors.push("库体尺寸须为大于 0 的数字");
    });
    var look = {
      color: dialog.querySelector("#arfColor").value,
      beam_color: dialog.querySelector("#arfBeam").value,
      beam_thickness: Number(dialog.querySelector("#arfThick").value),
      zones: state.zones.filter(function (zone) {
        return String(zone.name || "").trim() && Number(zone.from_col) > 0 && Number(zone.to_col) > 0;
      }).map(function (zone) {
        return { name: String(zone.name).trim(), color: zone.color,
          from_col: Math.round(Number(zone.from_col)), to_col: Math.round(Number(zone.to_col)) };
      })
    };
    if (!(look.beam_thickness >= 0.03 && look.beam_thickness <= 0.4)) {
      errors.push("横梁粗细须在 0.03～0.4 米之间");
    }
    return { errors: errors, payload: payload, look: look };
  }

  function save() {
    if (!state || state.busy) return;
    var errBox = dialog.querySelector("#arfErr");
    var form = collect();
    if (form.errors.length) { errBox.textContent = form.errors.join("；"); return; }

    state.busy = true;
    var btn = dialog.querySelector("#arfSave");
    btn.disabled = true;
    btn.textContent = "正在保存…";
    errBox.textContent = "";

    var created = null;
    var step = state.mode === "create"
      ? req(RACK_API, "POST", form.payload).then(function (body) { created = body.data || body; })
      : req(RACK_API + state.rack.id + "/", "PATCH", form.payload).then(function (body) { created = body.data || body; });

    step
      .then(function () {
        var id = state.mode === "create" ? created.id : state.rack.id;
        return req(RACK_API + id + "/appearance/", "PUT", form.look);
      })
      .then(function (body) {
        var rackId = state.mode === "create" ? created.id : state.rack.id;
        var done = state.onDone;
        var mode = state.mode;
        close();
        if (done) done({ mode: mode, rack: created, rackId: rackId, appearance: (body && body.data && body.data.appearance) || form.look });
      })
      .catch(function (error) {
        /* 参数成功、外观失败是可能的（例如横梁粗细越界）。参数已经落库，
           所以文案必须说清"哪一步成了、哪一步没成"，否则用户会重复提交并撞 409。 */
        errBox.textContent = (created ? "参数已保存，但外观没存上：" : "") + error.message;
        btn.disabled = false;
        btn.textContent = state.mode === "create" ? "保存并生成" : "保存";
      })
      .finally(function () { if (state) state.busy = false; });
  }

  window.AsrsRackForm = {
    openCreate: function (options) { return open(Object.assign({}, options, { mode: "create" })); },
    openEdit: function (options) { return open(Object.assign({}, options, { mode: "edit" })); }
  };
})();
