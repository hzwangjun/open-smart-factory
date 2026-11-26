/* =====================================================================
   画布内就地配置浮层（scene_inline_panel.js）—— 高频 5 项
   =====================================================================

   为什么是"触发现有字段的 change 事件"，而不是自己改 document
   ------------------------------------------------------------
   右侧 seInspector 已经有一整套经过实战校验的 setter（scene_editor.js:657-666），
   统一走 change(fn) —— 它做事务备份、锁定图层拦截、异常回滚、重绘、保存排队。
   浮层如果自己 document.nodes[i].name = ... 就是**第二套写路径**，
   迟早出现"浮层改了、右侧没变、保存时覆盖回去"这类最难查的 bug。

   所以本模块的唯一写法是：
     设右侧字段的 value → dispatchEvent('change') → 走原有 setter
   **浮层与右侧面板同一数据源、同一校验器** —— 这是本方案的核心验收口径。

   高频 5 项 = 名称 / 位号 / 绑定设备 / 报警阈值 / 状态规则
   · 名称：#seNodeName（现有）
   · 位号：新建 #seInlineTag，写 node.tag（logic.ledger 的位号字段）
   · 绑定设备：#seBindingKind + #seBindingObject（现有 bindings() 流程）
   · 报警阈值：#seRuleThreshold（现有状态规则阈值字段，同一种"数字门槛"）
   · 状态规则：#seRuleKind（现有）
   其中位号需要走宿主提供的 setTag 回调（因为 node.tag 是本次新增字段，
   右侧面板还没有它），其余 4 项全部复用现有字段 onChange。

   不新增资源：DOM 拼装用 innerHTML（autocomplete="off" 全带），
   样式走主题变量与既有 .panel/.field 类（C-407，无构建链）。
   ===================================================================== */

function sceneInlinePanel(root, ctx) {
  const panel = document.createElement('div');
  panel.className = 'se-inline-panel panel field-compact-scope';
  panel.hidden = true;
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', '画布内就地配置');
  panel.innerHTML =
    '<div class="se-inline-head"><strong data-ilp="title">未选中</strong>' +
    '<button type="button" data-ilp="close" aria-label="关闭就地配置">×</button></div>' +
    '<div class="two"><label>名称<input autocomplete="off" data-ilp="name" maxlength="128"></label>' +
    '<label>位号<input autocomplete="off" data-ilp="tag" maxlength="64" placeholder="例如 P101-A"></label></div>' +
    '<div class="two"><label>绑定设备<select data-ilp="binding"><option value="">暂不关联</option></select></label>' +
    '<label>状态规则<select data-ilp="kind"><option value="">不设置</option>' +
    '<option value="highlight">条件高亮</option><option value="visibility">条件显示</option></select></label></div>' +
    '<label>报警阈值<input autocomplete="off" data-ilp="threshold" type="number" step="any"></label>' +
    '<div class="row"><button type="button" data-ilp="detail">详细配置 →</button>' +
    '<button type="button" data-ilp="process">查看工序关系 →</button>' +
    '<button type="button" data-ilp="logic">工艺逻辑 →</button></div>';
  root.appendChild(panel);

  const q = (name) => panel.querySelector('[data-ilp="' + name + '"]');
  let currentId = null;
  let disposed = false;

  function field(id) { return root.querySelector('#' + id); }

  /** 触发右侧现有字段的 change，走统一 setter（change(fn)）。 */
  function trigger(id, value) {
    const el = field(id);
    if (!el) return false;
    el.value = value;
    el.dispatchEvent(new Event('change', {bubbles: true}));
    return true;
  }

  function render() {
    const node = ctx.getNode && ctx.getNode();
    if (!node) { hide(); return; }
    currentId = node.id;
    q('title').textContent = node.name || '未命名组件';
    q('name').value = node.name || '';
    q('tag').value = node.tag || '';
    /* 绑定设备下拉：从右侧 seBindingObject 的选项复制（同一份可见设备清单） */
    const src = field('seBindingObject');
    const dest = q('binding');
    if (src) {
      dest.replaceChildren.apply(dest, Array.from(src.options).map((o) => new Option(o.text, o.value)));
      const kind = node.binding ? String(node.binding.id) : '';
      dest.value = kind;
    }
    const behavior = (node.behaviors || [])[0];
    q('kind').value = behavior ? behavior.kind : '';
    q('threshold').value = behavior && behavior.threshold !== undefined ? behavior.threshold : '';
    panel.hidden = false;
  }

  function hide() { panel.hidden = true; currentId = null; }

  function commit(name) {
    const node = ctx.getNode && ctx.getNode();
    if (!node || node.id !== currentId || disposed) return;
    if (name === 'name') {
      trigger('seNodeName', q('name').value || node.name);
      q('title').textContent = q('name').value || node.name;
    } else if (name === 'tag') {
      /* 位号是本次新增字段，宿主没有现成 setter —— 走显式回调，
         但仍由宿主的 change(fn) 包装（ctx.setTag 内部调用），不绕过事务。 */
      ctx.setTag && ctx.setTag(node.id, q('tag').value.trim());
    } else if (name === 'binding') {
      const id = q('binding').value;
      /* 先设 kind 再设 object：现有 bindings() 依赖 kind 来拉选项，顺序反了会空。 */
      if (id) {
        trigger('seBindingKind', 'machine');
        /* 等 bindings() 异步填充完选项后再选具体设备 */
        setTimeout(() => trigger('seBindingObject', id), 0);
      } else {
        trigger('seBindingKind', '');
      }
    } else if (name === 'kind') {
      const threshold = q('threshold').value === '' ? NaN : Number(q('threshold').value);
      trigger('seRuleKind', q('kind').value);
      /* seRuleSave 不是 change 而是 click —— 直接触发它，复用其校验与写入 */
      if (q('kind').value && !isFinite(threshold)) {
        ctx.notice && ctx.notice('请填写数值阈值', true);
        return;
      }
      trigger('seRuleField', behaviorField(node));
      trigger('seRuleOperator', 'gte');
      trigger('seRuleThreshold', String(threshold));
      const btn = field('seRuleSave');
      if (btn) btn.click();
    } else if (name === 'threshold') {
      const v = q('threshold').value;
      if (v === '' || !isFinite(Number(v))) return;
      trigger('seRuleKind', q('kind').value || 'highlight');
      trigger('seRuleField', behaviorField(node));
      trigger('seRuleThreshold', v);
      const btn = field('seRuleSave');
      if (btn) btn.click();
    }
  }

  function behaviorField(node) {
    /* 复用现有状态规则的属性字段：优先节点上已有的 behavior.property，
       其次取右侧 seRuleField 当前值，最后用缺省 'fault'（与 properties() 同款）。 */
    const b = (node.behaviors || [])[0];
    return (b && b.property) || (field('seRuleField') && field('seRuleField').value) || 'fault';
  }

  panel.addEventListener('change', (e) => {
    const el = e.target.closest('[data-ilp]');
    if (el) commit(el.getAttribute('data-ilp'));
  });
  q('close').addEventListener('click', hide);
  q('detail').addEventListener('click', () => { ctx.openDetail && ctx.openDetail(); });
  q('process').addEventListener('click', () => { ctx.openProcess && ctx.openProcess(); });
  q('logic').addEventListener('click', () => { ctx.openLogic && ctx.openLogic(); });

  /* 点画布空白 / Esc 收起；不拦截画布自身的 pointerdown */
  document.addEventListener('keydown', onKey);
  function onKey(e) { if (e.key === 'Escape' && !panel.hidden) hide(); }

  return {show: render, hide, dispose() {
    disposed = true;
    document.removeEventListener('keydown', onKey);
    panel.remove();
  }};
}

if (typeof window !== 'undefined') window.sceneInlinePanel = sceneInlinePanel;
if (typeof globalThis !== 'undefined') globalThis.sceneInlinePanel = sceneInlinePanel;
