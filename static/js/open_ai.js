/* AI 接入 —— 开放平台下的二级页（2026-10-22）
 * ============================================================================
 * 用户原话：「开放平台 增加二级菜单【AI 接入】和对应的功能，比如 MCP 配置、
 *            AI 密钥等基础配置功能」。
 *
 * 写法刻意与 static/js/open.js 保持一致（IIFE + window.openAiInit）：
 * SPA 每次切到这一页都会重建 DOM（x-if），DOMContentLoaded 不会再触发，
 * 所以由 base.html 的 x-init 每次调一次 openAiInit()。**函数必须幂等**。
 *
 * 三条不能改的约定：
 *   1. 密钥只写不读。列表接口回的是 `api_key_masked`（***cd12）与 `has_key`，
 *      前端**拿不到明文，也不许想办法拿** —— 想换就填新的，想清空点「清除密钥」。
 *   2. 保存失败要把后端的中文原因**原样显示**。后端已经写成"缺什么、该怎么填"，
 *      前端再包一层"保存失败"等于把那句话丢掉。
 *   3. 接口未就绪（404/网络错）时显示"接口未就绪"，**不许渲染成空列表** ——
 *      空列表的意思是"你还没配过"，那是另一件事。
 */
(function () {
  "use strict";

  var API = "/api/v1/open";
  var CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

  var state = {
    ai: [],
    mcp: [],
    mode: null,      // "ai" | "mcp"
    editId: null,    // null = 新增
    loaded: false,
    returnFocus: null,
  };

  function $(id) { return document.getElementById(id); }

  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  /* 统一请求：JSON + X-CSRFToken。返回 {ok, data, status} */
  function call(method, path, body) {
    var init = {
      method: method,
      credentials: "same-origin",
      headers: { "Accept": "application/json" },
    };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    if (method !== "GET") init.headers["X-CSRFToken"] = CSRF;
    return fetch(API + path, init).then(function (r) {
      return r.text().then(function (t) {
        var data = null;
        try { data = t ? JSON.parse(t) : null; } catch (e) { data = { detail: t }; }
        return { ok: r.ok, status: r.status, data: data };
      });
    });
  }

  function tip(el, text, kind) {
    if (!el) return;
    if (!text) { el.hidden = true; el.textContent = ""; return; }
    el.hidden = false;
    el.textContent = text;
    el.className = "ai-tip" + (kind ? " " + kind : "");
  }

  /* ==================== 渲染：AI 服务 ==================== */
  function renderAi() {
    var tb = $("aiRows");
    if (!tb) return;
    if (!state.ai.length) {
      tb.innerHTML = '<tr><td colspan="9" class="ai-empty">还没有配置 AI 服务。' +
        '点右上角「新增 AI 服务」加一个（例如云端主力，或本地 Ollama）。</td></tr>';
      return;
    }
    tb.innerHTML = state.ai.map(function (p) {
      return "<tr>" +
        "<td><b>" + esc(p.name) + "</b>" + (p.model_generation ? "<br><span class='ai-badge def'>"+esc(p.model_generation_display)+"</span>" : "") + "</td>" +
        "<td>" + esc(p.kind_display) + "</td>" +
        "<td class='ai-mono'>" + (p.base_url ? esc(p.base_url) : "<i class='ai-muted'>未填</i>") + "</td>" +
        "<td class='ai-mono'>" + (p.model_name ? esc(p.model_name) : "<i class='ai-muted'>未填</i>") + "</td>" +
        "<td>" + (p.has_key
          ? "<span class='ai-badge ok'>" + esc(p.api_key_masked) + "</span>"
          : "<span class='ai-badge warn'>未配置</span>") + "</td>" +
        "<td>" + (p.is_default ? "<span class='ai-badge def'>默认</span>" : "") + "</td>" +
        "<td>" + (p.enabled ? "是" : "<span class='ai-muted'>否</span>") + "</td>" +
        "<td class='ai-muted'>" + esc(p.updated_at) + "</td>" +
        "<td class='ai-ops'>" +
          "<a href='javascript:;' data-act='edit-ai' data-id='" + p.id + "'>编辑</a>" +
          "<a href='javascript:;' data-act='del-ai' data-id='" + p.id + "'>删除</a>" +
        "</td>" +
      "</tr>";
    }).join("");
  }

  /* ==================== 渲染：MCP ==================== */
  function renderMcp() {
    var tb = $("mcpRows");
    if (!tb) return;
    if (!state.mcp.length) {
      tb.innerHTML = '<tr><td colspan="6" class="ai-empty">还没有配置 MCP 服务器。' +
        'stdio 方式填启动命令，sse / http 方式填服务地址。</td></tr>';
      return;
    }
    tb.innerHTML = state.mcp.map(function (s) {
      var target = s.transport === "stdio"
        ? (s.command || "<i class='ai-muted'>未填命令</i>")
        : (s.url || "<i class='ai-muted'>未填地址</i>");
      return "<tr>" +
        "<td><b>" + esc(s.name) + "</b></td>" +
        "<td>" + esc(s.transport_display) + "</td>" +
        "<td class='ai-mono'>" + target + "</td>" +
        "<td>" + (s.enabled ? "是" : "<span class='ai-muted'>否</span>") + "</td>" +
        "<td class='ai-muted'>" + esc(s.updated_at) + "</td>" +
        "<td class='ai-ops'>" +
          "<a href='javascript:;' data-act='edit-mcp' data-id='" + s.id + "'>编辑</a>" +
          "<a href='javascript:;' data-act='del-mcp' data-id='" + s.id + "'>删除</a>" +
        "</td>" +
      "</tr>";
    }).join("");
  }

  /* ==================== 加载 ==================== */
  function loadAll() {
    tip($("aiTip"), "");
    tip($("mcpTip"), "");
    return Promise.all([
      call("GET", "/ai-providers/"),
      call("GET", "/mcp-servers/"),
    ]).then(function (rs) {
      var ai = rs[0], mcp = rs[1];
      if (!ai.ok) {
        $("aiRows").innerHTML = '<tr><td colspan="9" class="ai-empty">' + esc((ai.data && ai.data.detail) || "AI 服务列表暂不可用") + "</td></tr>";
      } else {
        state.ai = (ai.data && ai.data.items) || [];
        renderAi();
      }
      if (!mcp.ok) {
        $("mcpRows").innerHTML = '<tr><td colspan="6" class="ai-empty">' + esc((mcp.data && mcp.data.detail) || "MCP 服务列表暂不可用") + "</td></tr>";
      } else {
        state.mcp = (mcp.data && mcp.data.items) || [];
        renderMcp();
      }
      state.loaded = true;
    }).catch(function (e) {
      $("aiRows").innerHTML = '<tr><td colspan="9" class="ai-empty">网络错误：' + esc(e && e.message) + "</td></tr>";
      $("mcpRows").innerHTML = '<tr><td colspan="6" class="ai-empty">网络错误：' + esc(e && e.message) + "</td></tr>";
    });
  }

  /* ==================== 弹窗 ==================== */
  function openDialog(mode, row) {
    state.returnFocus = document.activeElement;
    state.mode = mode;
    state.editId = row ? row.id : null;
    $("aiErr").hidden = true;
    $("aiErr").textContent = "";
    $("aiForm").hidden = mode !== "ai";
    $("mcpForm").hidden = mode !== "mcp";
    $("aiDlgTitle").textContent = (row ? "编辑" : "新增") + (mode === "ai" ? " AI 服务" : " MCP 服务器");

    if (mode === "ai") {
      $("fName").value = row ? row.name : "";
      $("fKind").value = row ? row.kind : "openai";
      $("fBaseUrl").value = row ? row.base_url : "";
      $("fModel").value = row ? row.model_name : "";
      $("fKey").value = "";            // 永远不回填密钥，留空 = 不修改
      $("fKeyHint").textContent = row && row.has_key
        ? "已配置（" + row.api_key_masked + "）。留空＝保持不变；填新值＝替换。"
        : "密钥只写不读：保存后只能看到掩码。";
      $("fDefault").checked = !!(row && row.is_default);
      $("fEnabled").checked = row ? !!row.enabled : true;
      $("fRemark").value = row ? row.remark : "";
      $("fGeneration").value = row ? row.model_generation || '' : '';
      var config = row ? row.generation_config || {} : {};
      $("fDownloadHosts").value = (config.download_hosts || []).join(', ');
      $("fSubmitPath").value = config.submit_path || '';
      $("fStatusPath").value = config.status_path || '';
      syncGeneration(false);
    } else {
      $("mName").value = row ? row.name : "";
      $("mTransport").value = row ? row.transport : "stdio";
      $("mCommand").value = row ? row.command : "npx";
      $("mArgs").value = row ? row.args_json : "[]";
      $("mUrl").value = row ? row.url : "";
      $("mEnv").value = row ? row.env_json : "{}";
      $("mEnabled").checked = row ? !!row.enabled : true;
      $("mRemark").value = row ? row.remark : "";
      syncTransport();
    }
    $("aiMask").hidden = false;
    $(mode === "ai" ? "fName" : "mName").focus();
  }

  function closeDialog() {
    $("aiMask").hidden = true;
    state.mode = null;
    state.editId = null;
    var previous = state.returnFocus;
    state.returnFocus = null;
    if (previous && previous.isConnected && typeof previous.focus === "function") previous.focus();
  }

  function dialogKeydown(event) {
    if ($("aiMask").hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeDialog();
      return;
    }
    if (event.key !== "Tab") return;
    var items = Array.prototype.filter.call(
      $("aiMask").querySelectorAll('a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'),
      function (el) { return el.getClientRects().length > 0; }
    );
    if (!items.length) { event.preventDefault(); return; }
    var first = items[0], last = items[items.length - 1], active = document.activeElement;
    if (event.shiftKey && (active === first || items.indexOf(active) < 0)) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && (active === last || items.indexOf(active) < 0)) {
      event.preventDefault(); first.focus();
    }
  }

  function syncGeneration(changed) {
    var mode = $("fGeneration").value, direct = ['meshy','tripo','custom'].indexOf(mode) !== -1;
    $("fKindWrap").hidden = direct;
    $("fGenerationConfig").hidden = !direct;
    $("fCustomGeneration").hidden = mode !== 'custom';
    $("fGenerationHint").textContent = mode === 'skill' ? '支持各家兼容协议：AI 生成参数，内置工具构建分层 GLB，不执行 AI 返回的代码。' : mode === 'meshy' ? '生成几何预览模型并自动导入，服务商按其规则计费。' : mode === 'tripo' ? '生成可分组的几何模型并自动导入，服务商按其规则计费。' : mode === 'custom' ? '接入自建模型生成、建模工具或 Skill 服务，使用下方任务协议。' : '普通聊天服务也可通过内置建模工具生成组件模型。';
    if(changed){
      if(mode === 'meshy'){ $("fBaseUrl").value='https://api.meshy.ai'; $("fModel").value='latest'; $("fDownloadHosts").value='assets.meshy.ai, assets.meshy.cn'; }
      if(mode === 'tripo'){ $("fBaseUrl").value='https://openapi.tripo3d.ai/v3'; $("fModel").value='v3.1-20260211'; $("fDownloadHosts").value='cdn.tripo3d.ai'; }
      if(mode === 'custom'){ $("fSubmitPath").value='/generate'; $("fStatusPath").value='/tasks/{task_id}'; }
    }
  }

  /* 传输方式决定填命令还是填地址 —— 两者互斥，界面上只显示该填的那个 */
  function syncTransport() {
    var t = $("mTransport").value;
    $("mCommandWrap").hidden = t !== "stdio";
    $("mUrlWrap").hidden = t === "stdio";
  }

  function showErr(msg) {
    $("aiErr").hidden = false;
    $("aiErr").textContent = msg;
  }

  /* ==================== 保存 ==================== */
  function save() {
    var btn = $("aiSave");
    btn.disabled = true;
    var p;

    if (state.mode === "ai") {
      var body = {
        name: $("fName").value.trim(),
        kind: $("fKind").value,
        base_url: $("fBaseUrl").value.trim(),
        model_name: $("fModel").value.trim(),
        model_generation: $("fGeneration").value,
        generation_config: {},
        is_default: $("fDefault").checked,
        enabled: $("fEnabled").checked,
        remark: $("fRemark").value.trim(),
      };
      if(['meshy','tripo','custom'].indexOf(body.model_generation) !== -1) body.generation_config.download_hosts = $("fDownloadHosts").value.split(/[,，\s]+/).map(function(x){return x.trim().toLowerCase();}).filter(Boolean);
      if(body.model_generation === 'custom'){ body.generation_config.submit_path=$("fSubmitPath").value.trim(); body.generation_config.status_path=$("fStatusPath").value.trim(); }
      var key = $("fKey").value.trim();
      if (key) body.api_key = key;      // 留空＝不送这个字段＝不修改
      p = state.editId
        ? call("PATCH", "/ai-providers/" + state.editId + "/", body)
        : call("POST", "/ai-providers/", body);
    } else {
      var mbody = {
        name: $("mName").value.trim(),
        transport: $("mTransport").value,
        command: $("mCommand").value.trim(),
        args_json: $("mArgs").value,
        url: $("mUrl").value.trim(),
        env_json: $("mEnv").value,
        enabled: $("mEnabled").checked,
        remark: $("mRemark").value.trim(),
      };
      p = state.editId
        ? call("PATCH", "/mcp-servers/" + state.editId + "/", mbody)
        : call("POST", "/mcp-servers/", mbody);
    }

    p.then(function (r) {
      btn.disabled = false;
      if (!r.ok) {
        // 后端的中文原因原样显示（它已经写清"缺什么、该怎么填"）
        showErr((r.data && (r.data.detail || r.data.name || r.data.non_field_errors)) || ("保存失败（" + r.status + "）"));
        return;
      }
      closeDialog();
      loadAll();
    }).catch(function (e) {
      btn.disabled = false;
      showErr("网络错误：" + (e && e.message));
    });
  }

  function remove(mode, id) {
    var label = mode === "ai" ? "AI 服务" : "MCP 服务器";
    if (!window.confirm("确定删除这条" + label + "？删除后引用它的 AI 应用会失效。")) return;
    var path = (mode === "ai" ? "/ai-providers/" : "/mcp-servers/") + id + "/";
    call("DELETE", path).then(function (r) {
      if (!r.ok) {
        tip($(mode === "ai" ? "aiTip" : "mcpTip"),
            (r.data && r.data.detail) || ("删除失败（" + r.status + "）"), "err");
        return;
      }
      loadAll();
    });
  }

  /* ==================== 事件绑定（幂等：先移除旧的命名空间不适用 fetch 场景，
     这里用"标记属性"避免重复绑定） ==================== */
  function bind(id, evt, fn) {
    var el = $(id);
    if (!el || el.dataset.bound === "1") return;
    el.dataset.bound = "1";
    el.addEventListener(evt, fn);
  }

  function bindAll() {
    bind("aiRefresh", "click", loadAll);
    bind("aiAdd", "click", function () { openDialog("ai", null); });
    bind("mcpAdd", "click", function () { openDialog("mcp", null); });
    bind("aiCancel", "click", closeDialog);
    bind("aiClose", "click", closeDialog);
    bind("aiSave", "click", save);
    bind("mTransport", "change", syncTransport);
    bind("fGeneration", "change", function(){syncGeneration(true);});
    bind("aiMask", "click", function (e) {
      if (e.target && e.target.id === "aiMask") closeDialog();   // 点遮罩关闭
    });
    if ($("aiMask") && $("aiMask").dataset.keyBound !== "1") {
      $("aiMask").dataset.keyBound = "1";
      $("aiMask").addEventListener("keydown", dialogKeydown);
    }

    // 表格里的行内操作走事件委托：行是重新渲染的，直接绑会丢
    if ($("aiRows") && $("aiRows").dataset.bound !== "1") {
      $("aiRows").dataset.bound = "1";
      $("aiRows").addEventListener("click", function (e) {
        var a = e.target.closest("a[data-act]");
        if (!a) return;
        var id = parseInt(a.dataset.id, 10);
        var row = state.ai.filter(function (x) { return x.id === id; })[0];
        if (a.dataset.act === "edit-ai") openDialog("ai", row || null);
        if (a.dataset.act === "del-ai") remove("ai", id);
      });
    }
    if ($("mcpRows") && $("mcpRows").dataset.bound !== "1") {
      $("mcpRows").dataset.bound = "1";
      $("mcpRows").addEventListener("click", function (e) {
        var a = e.target.closest("a[data-act]");
        if (!a) return;
        var id = parseInt(a.dataset.id, 10);
        var row = state.mcp.filter(function (x) { return x.id === id; })[0];
        if (a.dataset.act === "edit-mcp") openDialog("mcp", row || null);
        if (a.dataset.act === "del-mcp") remove("mcp", id);
      });
    }
  }

  /* ==================== 入口（幂等） ==================== */
  window.openAiInit = function () {
    if (!$("openAiPage")) return;      // 页面不在（切到别处了）
    bindAll();
    loadAll();                         // 每次进入都重取：配置可能被别人改过
  };
})();

/* ============================================================================
 * 第三块面板：对外 MCP 服务（本系统作为服务端）
 * ---------------------------------------------------------------------------
 * 单独一个 IIFE，不去改上面那段（那段已经在跑、也用得对）。
 * 通过包装 window.openAiInit 挂进来：base.html 每进一次页面调一次 openAiInit，
 * 包装后等价于「原逻辑 + 对外服务面板」各初始化一次。
 *
 * ⚠ 这段的所有写操作都走 /api/v1/open/mcp-exposure/，与上面两块（我们连别人）无关。
 * ========================================================================== */
(function () {
  "use strict";

  var API = "/api/v1/open";
  var CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  var expState = { data: null, tokenOnce: "" };

  function $(id) { return document.getElementById(id); }
  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function tip(text, kind) {
    var el = $("expTip");
    if (!el) return;
    if (!text) { el.hidden = true; el.textContent = ""; return; }
    el.hidden = false;
    el.textContent = text;
    el.className = "ai-tip" + (kind ? " " + kind : "");
  }
  function call(method, path, body) {
    var init = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    if (method !== "GET") init.headers["X-CSRFToken"] = CSRF;
    return fetch(API + path, init).then(function (r) {
      return r.text().then(function (t) {
        var d = null;
        try { d = t ? JSON.parse(t) : null; } catch (e) { d = { detail: t }; }
        return { ok: r.ok, status: r.status, data: d };
      });
    });
  }

  /* 客户端配置片段：MCP 客户端通用写法（mcpServers + http + headers） */
  function snippet(row, token) {
    return JSON.stringify({
      mcpServers: {
        "open-smart-factory": {
          type: "http",
          url: row.endpoint_url || "http://<本机地址>/mcp/",
          headers: { Authorization: "Bearer " + (token || "<生成令牌后填入>") }
        }
      }
    }, null, 2);
  }

  function render() {
    var r = expState.data;
    if (!r) return;
    $("expEnabled").checked = !!r.enabled;
    $("expReadonly").checked = !!r.readonly;
    $("expRate").value = r.rate_limit_per_min;
    $("expRemark").value = r.remark || "";
    $("expUrl").textContent = r.endpoint_url || "—";
    $("expToken").textContent = r.has_token ? r.token_masked : "未生成";

    var allow = [];
    try { allow = JSON.parse(r.allowed_tools || "[]"); } catch (e) { allow = []; }
    var active = r.active_tools || [];
    $("expTools").innerHTML = (r.all_tools || []).map(function (t) {
      var checked = allow.length ? allow.indexOf(t.name) >= 0 : active.indexOf(t.name) >= 0;
      // 只读模式下写工具**被后端摘掉**，这里也要呈现为不可勾选 —— 否则用户勾了却无效
      var disabled = !t.readonly && r.readonly;
      return '<label class="' + (disabled ? "ai-off" : "") + '">' +
        '<input autocomplete="off" type="checkbox" data-tool="' + esc(t.name) + '"' +
        (checked ? " checked" : "") + (disabled ? " disabled" : "") + ">" +
        esc(t.title || t.name) +
        (t.readonly ? '<i class="ai-ro">读</i>' : '<i class="ai-wr">写</i>') +
        "</label>";
    }).join("");
    $("expSnippet").value = snippet(r, expState.tokenOnce);
  }

  function load() {
    return call("GET", "/mcp-exposure/").then(function (res) {
      if (!res.ok) {
        $("expTools").innerHTML = esc((res.data && res.data.detail) || "对外服务配置暂不可用");
        return;
      }
      expState.data = res.data;
      render();
    });
  }

  function collect() {
    var tools = [];
    Array.prototype.forEach.call(
      document.querySelectorAll("#expTools input[data-tool]"),
      function (cb) { if (cb.checked) tools.push(cb.dataset.tool); });
    // 注意：全部勾上等于"没限制"，但这里**照实发送**——
    // 不替用户折叠成空数组，否则界面上看不出他到底选了哪些。
    return {
      enabled: $("expEnabled").checked,
      readonly: $("expReadonly").checked,
      rate_limit_per_min: parseInt($("expRate").value || "0", 10),
      allowed_tools: tools,
      remark: $("expRemark").value.trim(),
    };
  }

  function save() {
    tip("");
    call("PATCH", "/mcp-exposure/", collect()).then(function (res) {
      if (!res.ok) {
        tip((res.data && res.data.detail) || ("保存失败（" + res.status + "）"), "err");
        return;
      }
      expState.data = res.data;
      render();
      tip("已保存。工具与只读模式改动立即生效（下一次 tools/list 就会变）。", "ok");
    }).catch(function (e) { tip("网络错误：" + (e && e.message), "err"); });
  }

  function rotate() {
    if (!window.confirm("生成新令牌会让**现有客户端立刻失效**，确定继续？")) return;
    tip("");
    call("POST", "/mcp-exposure/rotate/").then(function (res) {
      if (!res.ok) { tip((res.data && res.data.detail) || "生成失败", "err"); return; }
      expState.data = res.data;
      expState.tokenOnce = res.data.token_plain_once || "";
      render();
      tip(res.data.notice || "令牌已生成，请立刻复制。", "ok");
    });
  }

  function clearToken() {
    if (!window.confirm("清除令牌后所有客户端将无法调用，确定继续？")) return;
    call("POST", "/mcp-exposure/clear-token/").then(function (res) {
      if (!res.ok) { tip("清除失败", "err"); return; }
      expState.data = res.data;
      expState.tokenOnce = "";
      render();
      tip("令牌已清除。", "ok");
    });
  }

  function copyText(text, okMsg) {
    if (!text) { tip("没有可复制的内容", "err"); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { tip(okMsg, "ok"); },
        function () { tip("复制失败，请手动选中复制", "err"); });
    } else {
      // 老浏览器/非安全上下文（http + 非 localhost）没有 clipboard API
      var ta = $("expSnippet");
      ta.removeAttribute("readonly");
      ta.select();
      try { document.execCommand("copy"); tip(okMsg, "ok"); }
      catch (e) { tip("复制失败，请手动选中复制", "err"); }
      ta.setAttribute("readonly", "readonly");
    }
  }

  function bind(id, evt, fn) {
    var el = $(id);
    if (!el || el.dataset.bound === "1") return;
    el.dataset.bound = "1";
    el.addEventListener(evt, fn);
  }

  function bindAll() {
    bind("expSave", "click", save);
    bind("expRotate", "click", rotate);
    bind("expClear", "click", clearToken);
    bind("expCopyUrl", "click", function () {
      copyText(expState.data && expState.data.endpoint_url, "服务地址已复制");
    });
    bind("expCopySnippet", "click", function () {
      copyText($("expSnippet").value, "客户端配置已复制");
    });
    // 只读模式切换后立刻重画工具清单（写工具的禁用态要跟着变）
    var ro = $("expReadonly");
    if (ro && ro.dataset.bound !== "1") {
      ro.dataset.bound = "1";
      ro.addEventListener("change", function () {
        expState.data.readonly = ro.checked;
        render();
      });
    }
  }

  var prevInit = window.openAiInit;
  window.openAiInit = function () {
    if (!document.getElementById("openAiPage")) return;
    if (prevInit) prevInit();
    bindAll();
    load();
  };
})();
