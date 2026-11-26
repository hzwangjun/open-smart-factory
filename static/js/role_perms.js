/* 角色权限抽屉（2026-11-12）—— 「新增角色」与「编辑」共用一张表单。
 *
 * ## 为什么是抽屉，不是弹窗
 *
 * 一个角色要配两样东西：菜单可见性（54 项，8 组）和操作权限（551 项，130+ 模型）。
 * 居中弹窗塞不下，只能滚动 —— 而滚动到底部时「保存」已经不在视野里，
 * 用户会以为没保存按钮。右侧抽屉高度等于视口，页脚常驻，且能拖宽（同客户详情）。
 * 组件复用 `.modal-box.is-drawer`（不是新起一套 drawer），遮罩/层级/Esc/关闭
 * 的行为与全站一致。
 *
 * ## 判据与后端同源
 *
 * 菜单清单、权限清单、车间清单全部来自接口，前端**不硬编码**任何一项：
 * 后端加一个菜单（`dashboard/roles.py::MENUS`）或一个模型权限（新 Model），
 * 这里的勾选项自动出现。硬编码的后果是"新功能上线了，但角色配不了它"，
 * 而且没人会报这个 bug。
 *
 * ## 保存后必须回读
 *
 * `perms` 曾经被写成只读字段：请求 200、页面提示"保存成功"，权限一个字没变，
 * 用户第二天才发现。所以这里保存完 GET 回来逐项比对，不一致就明说"没生效"，
 * 绝不只报成功。
 */

import {call, esc} from './runtime_client.js';
import {attachDrawerResize} from './drawer_resize.js';

const BASE = '/api/v1/common/';

/* 防重复打开：连点两次「编辑」会叠出两个抽屉，关掉上面那个下面那个还在，
   用户看到的是"关不掉"。用一个自增序号作废在途的打开动作。 */
let opening = 0;

export async function openRoleDrawer(role, options = {}) {
  const seq = ++opening;
  document.querySelector('.modal[data-role-perms]')?.remove();

  const [data, perms] = await Promise.all([
    call(BASE + 'role-options/'),
    call(BASE + 'permissions/'),
  ]);
  if (seq !== opening) return;   // 期间又点了一次，这次作废

  const isNew = !role;
  const state = {
    menus: new Set(isNew ? ['home'] : (role.menus || [])),
    perms: new Set(isNew ? [] : (role.perms || [])),
    /* workshops 的三态：null = 不限车间；[] = 一个都不授权；["w1"] = 指定。
       表单上用 radio 表达三选一，「指定」时再展开多选 —— 单选比"空数组=不限"
       这种隐式约定好懂。 */
    scope: (isNew || role.workshops == null) ? 'all'
      : (Array.isArray(role.workshops) && role.workshops.length ? 'pick' : 'none'),
    picked: new Set(!isNew && Array.isArray(role.workshops) ? role.workshops : []),
    readonly: isNew ? false : !!role.readonly,
  };

  const opener = document.activeElement;
  const dialog = document.createElement('div');
  dialog.className = 'modal';
  dialog.dataset.rolePerms = '1';
  dialog.style.display = 'block';
  dialog.innerHTML = `
    <div class="modal-mask" data-close></div>
    <div class="modal-box is-drawer" data-role-drawer role="dialog" aria-modal="true"
         aria-label="${isNew ? '新增角色' : '编辑角色 · ' + esc(role.name)}">
      <div class="drawer-grip" data-drawer-grip tabindex="0" role="separator"
           aria-orientation="vertical" aria-label="拖动调整抽屉宽度（双击恢复默认）"
           title="拖动调整宽度，双击恢复默认"></div>
      <div class="modal-hd">
        <h3>${isNew ? '新增角色' : '编辑角色 · ' + esc(role.name)}</h3>
        <button class="iconbtn" type="button" data-close aria-label="关闭">
          <span class="material-symbols-outlined">close</span></button>
      </div>
      <div class="modal-bd">
        <section class="rp-basic">
          ${isNew
            ? `<label>角色名<input autocomplete="off" class="inp" id="rpName"
                     maxlength="64" placeholder="例如：质检员" required></label>`
            : `<p class="rp-meta">${esc(role.name)} ·
                 ${role.user_count || 0} 人 · ${role.perm_count || 0} 项权限
                 <span class="rp-src">${role.source === 'db' ? '配置来自页面' : '配置来自代码声明'}</span></p>`}
          <label class="rp-check">
            <input autocomplete="off" type="checkbox" id="rpReadonly"> 只读角色（不能执行任何写操作）
          </label>
          <fieldset class="rp-scope">
            <legend>车间范围（决定这个人能看哪些车间的数据）</legend>
            <label class="rp-check"><input autocomplete="off" type="radio" name="rpScope" value="all"> 不限车间（管理层）</label>
            <label class="rp-check"><input autocomplete="off" type="radio" name="rpScope" value="none"> 不授权任何车间</label>
            <label class="rp-check"><input autocomplete="off" type="radio" name="rpScope" value="pick"> 指定车间</label>
            <div class="rp-picked" hidden>
              ${data.workshops.map((w) => `<label class="rp-check">
                <input autocomplete="off" type="checkbox" value="${esc(w.value)}"
                       data-workshop> ${esc(w.label)}</label>`).join('')}
            </div>
          </fieldset>
          <label>说明（选填）<input autocomplete="off" class="inp" id="rpNote"
                 maxlength="200" value="${esc(isNew ? '' : (role.note || ''))}"></label>
        </section>

        <div class="rp-link" data-link role="status"></div>
        <p class="rp-flash" data-flash aria-live="polite"></p>

        <details class="rp-group" open>
          <summary>菜单与权限 <span class="rp-count" data-count="tree"></span></summary>
          <p class="rp-hint">菜单是这个人的页面入口；展开后勾「进这个页面能做什么」。
            勾菜单会自动带上查看权限，写权限（新增/修改/删除）要自己勾。</p>
          <div class="rp-search"><input autocomplete="off" class="inp" data-search="tree"
               placeholder="搜菜单、模型或权限（如 工单 / 删除）"></div>
          <div data-tree></div>
        </details>

        <details class="rp-group">
          <summary>其他操作权限 <span class="rp-count" data-count="perms"></span></summary>
          <p class="rp-hint">这些权限没有对应菜单（子表、审批、平台类），
            需要单独勾选。勾了不会让任何页面出现。</p>
          <div class="rp-search"><input autocomplete="off" class="inp" data-search="perms"
               placeholder="搜权限或模型（如 报价 / 审核）"></div>
          <div data-perms></div>
        </details>
      </div>
      <div class="modal-ft">
        <span class="rp-error" data-error role="alert"></span>
        <button class="btn" type="button" data-close>取消</button>
        <button class="btn primary" type="button" data-save>${isNew ? '创建角色' : '保存'}</button>
      </div>
    </div>`;
  /* prepend 同客户详情：追溯浮层与抽屉同层级，后出现的盖前面的。
     放最前 → 追溯盖抽屉 → 关掉追溯回到抽屉。 */
  document.body.prepend(dialog);

  const $ = (sel) => dialog.querySelector(sel);
  const box = $('[data-role-drawer]');
  attachDrawerResize(box, {storageKey: 'mesRoleDrawerW', defaultWidth: 860, min: 560});

  /* ---------------- 菜单 ↔ 权限的关联（2026-11-12） ----------------
     两组勾选不是并列的两张清单，是**同一个意图的两面**：

       菜单 = 这个人要进哪些页面
       权限 = 这个人能读写的哪些数据

     勾了「生产工单」却不给 `view_workorder`，点进去就是空表加 403；
     给了 `view_workorder` 却没勾菜单，是"有能力但没入口"。
     两种不一致都不会报错，只能靠人记 —— 记不住，所以让界面算。

     自动补的**只有查看权限**：勾菜单顺手给出 delete_workorder 是最不该发生的
     授权（用户想的是"让他看工单"）。写权限一律手动勾。 */

  const menuIndex = {};
  const covered = new Set();      /* 被任何菜单声明过的权限编码 */
  data.menus.forEach((m) => {
    menuIndex[m.id] = m;
    (m.requires || []).forEach((c) => covered.add(c));
    (m.models || []).forEach((g) => (g.perms || []).forEach((x) => covered.add(x.codename)));
  });
  /* 「其他操作权限」= 555 条里没挂到任何菜单上的那 379 条
     （子表、审批、平台类）。**不能省**：不渲染它们等于让这些权限在界面上
     凭空消失 —— 勾不了就是配不了，而且没人会发现。 */
  const otherGroups = perms.groups
    .map((g) => ({...g, items: g.items.filter((x) => !covered.has(x.codename))}))
    .filter((g) => g.items.length);

  function badgeOf(m) {
    if (m.no_model) {
      return '<span class="rp-need is-na" data-badge title="这个页面没有对应模型，权限由专门判据管">专门判据</span>';
    }
    const req = m.requires || [];
    if (!req.length) return '';
    if (!state.menus.has(m.id)) {
      return `<span class="rp-need" data-badge title="需要：${esc(req.join(' '))}">需 ${req.length} 项</span>`;
    }
    const miss = req.filter((c) => !state.perms.has(c));
    return miss.length
      ? `<span class="rp-need is-miss" data-badge title="缺：${esc(miss.join(' '))}">缺 ${miss.length} 项</span>`
      : `<span class="rp-need is-ok" data-badge title="${esc(req.join(' '))}">权限就绪</span>`;
  }

  /** 勾了菜单、但查看权限不齐的菜单。保存前拦它，保存后也要报出来。 */
  function missingMenus() {
    const out = [];
    data.menus.forEach((m) => {
      if (!state.menus.has(m.id) || m.no_model) return;
      const miss = (m.requires || []).filter((c) => !state.perms.has(c));
      if (miss.length) out.push({ menu: m, miss });
    });
    return out;
  }

  /** 给了查看权限、但用到它的菜单一个都没勾 —— 有能力没入口。 */
  function orphanPerms() {
    const byCode = {};
    data.menus.forEach((m) => (m.requires || []).forEach((c) => {
      (byCode[c] = byCode[c] || []).push(m.id);
    }));
    return Object.keys(byCode).filter((code) => state.perms.has(code)
      && !byCode[code].some((id) => state.menus.has(id)));
  }

  function refreshMenuBadges() {
    dialog.querySelectorAll('[data-menu]').forEach((box) => {
      const m = menuIndex[box.dataset.menu];
      const host = box.closest('.rp-menu') || box.closest('.rp-item');
      if (!m || !host) return;
      const old = host.querySelector('[data-badge]');
      const next = badgeOf(m);
      if (old) {
        if (next) old.outerHTML = next;
        else old.remove();
      } else if (next) {
        host.insertAdjacentHTML('beforeend', next);
      }
    });
  }

  function refreshLink() {
    const host = $('[data-link]');
    const missing = missingMenus();
    const orphan = orphanPerms();
    if (!missing.length && !orphan.length) {
      host.className = 'rp-link is-ok';
      host.innerHTML = `<b>菜单与权限已对齐</b><span>${state.menus.size} 个菜单都能读到数据</span>`;
      return;
    }
    const rows = [];
    if (missing.length) {
      /* 后果因模块而异，不要一律说"403"：读接口多数只查登录，页面打得开；
         但有专门判据的（采购 / CRM / 质量 / 入库、以及所有保存动作）会拒。
         写成"点进去就 403"是吓人且不准的。 */
      rows.push(`<div class="rp-link-row is-miss">
        <b>${missing.length} 个菜单缺查看权限</b>
        <span>${esc(missing.map((x) => x.menu.title).join('、'))}
          —— 页面多半打得开，但里面的保存/审核/入库会被拒（少数模块进页面即 403）</span>
        <button class="btn rp-mini" type="button" data-fix-missing>一键补齐</button>
      </div>`);
    }
    if (orphan.length) {
      rows.push(`<div class="rp-link-row is-warn">
        <b>${orphan.length} 项查看权限没有对应菜单</b>
        <span>有数据能力但看不到入口；不影响使用，可保留</span>
      </div>`);
    }
    host.className = 'rp-link' + (missing.length ? ' is-bad' : ' is-warn');
    host.innerHTML = rows.join('');
  }

  /** state.perms → DOM。自动补权限后必须调它，否则 checkbox 与状态不一致，
   *  用户看到"计数变了但框没勾"。 */
  function syncPermDom() {
    dialog.querySelectorAll('[data-perm]').forEach((box) => {
      box.checked = state.perms.has(box.dataset.perm);
    });
    syncCounts();
  }

  let flashTimer = null;
  function flash(message) {
    const el = $('[data-flash]');
    if (!el) return;
    el.textContent = message;
    el.classList.add('is-on');
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => el.classList.remove('is-on'), 2600);
  }

  /* ---------------- 渲染：菜单树 ----------------
     一级 = 菜单（页面入口），二级 = 这个页面用到的**模型**，三级 = 查/改/删。
     为什么二级必须按模型分组、不能压成一组"查改删"：
     一个菜单常对应多个模型（库位网格 → 立库参数 + 库位），压成一组会漏掉一半，
     而且漏了不报错 —— 用户只会觉得"勾了也没用"。 */

  function permChecks(group) {
    return `<div class="rp-mod">
        <div class="rp-modhd">${esc(group.label)}</div>
        <div class="rp-perms">${(group.perms || []).map((x) => `
          <label class="rp-item" data-key="${esc((x.label + ' ' + x.codename + ' ' + (x.raw || '')).toLowerCase())}"
                 title="${esc(x.codename)}（${esc(x.raw || '')}）">
            <input autocomplete="off" type="checkbox" data-perm="${esc(x.codename)}"
                   data-action="${esc(x.action || '')}"
                   ${state.perms.has(x.codename) ? 'checked' : ''}> ${esc(x.label)}
          </label>`).join('')}</div>
      </div>`;
  }

  function renderTree() {
    const groups = new Map();
    data.menus.forEach((m) => {
      if (!groups.has(m.group)) groups.set(m.group, []);
      groups.get(m.group).push(m);
    });
    $('[data-tree]').innerHTML = [...groups.entries()].map(([group, items]) => `
      <div class="rp-block" data-group="${esc(group)}">
        <div class="rp-blockhd">
          <b>${esc(group)}</b>
          <button class="btn rp-mini" type="button" data-all="menus" data-group="${esc(group)}">全选 / 反选</button>
        </div>
        ${items.map((m) => `
          <div class="rp-node" data-node="${esc(m.id)}">
            <div class="rp-nodehd">
              <button class="rp-tri" type="button" data-fold="${esc(m.id)}"
                      aria-label="展开或收起这个菜单的权限"></button>
              <label class="rp-item rp-menu" data-key="${esc((m.title + ' ' + m.id).toLowerCase())}">
                <input autocomplete="off" type="checkbox" data-menu="${esc(m.id)}"
                       ${state.menus.has(m.id) ? 'checked' : ''}>
                <span class="rp-item-t">${esc(m.title)}</span>${badgeOf(m)}
              </label>
            </div>
            <div class="rp-nodebd" ${state.menus.has(m.id) ? '' : 'hidden'}>
              ${m.no_model
                ? '<p class="rp-hint">这个页面没有对应模型，权限由专门判据管，无需勾选。</p>'
                : (m.models || []).map(permChecks).join('')}
            </div>
          </div>`).join('')}
      </div>`).join('');
  }

  function renderOther() {
    if (!otherGroups.length) {
      $('[data-perms]').innerHTML = '<p class="rp-hint">没有额外的操作权限。</p>';
      return;
    }
    $('[data-perms]').innerHTML = otherGroups.map((g) => `
      <details class="rp-block" data-group="${esc(g.app)}">
        <summary><b>${esc(g.app)}</b>
          <span class="rp-count">${g.items.length} 项</span>
          <button class="btn rp-mini" type="button" data-all="perms" data-group="${esc(g.app)}">全选 / 反选</button>
        </summary>
        <div class="rp-perms">${g.items.map((x) => `
          <label class="rp-item" data-key="${esc((x.label + ' ' + x.codename + ' ' + (x.raw || '')).toLowerCase())}"
                 title="${esc(x.codename)}（${esc(x.raw || '')}）">
            <input autocomplete="off" type="checkbox" data-perm="${esc(x.codename)}"
                   data-action="${esc(x.action || '')}"
                   ${state.perms.has(x.codename) ? 'checked' : ''}> ${esc(x.label)}
          </label>`).join('')}</div>
      </details>`).join('');
  }

  function syncCounts() {
    const tree = $('[data-count="tree"]');
    const other = $('[data-count="perms"]');
    if (tree) tree.textContent = `已选 ${state.menus.size} / ${data.menus.length} 个菜单`;
    if (other) {
      const total = otherGroups.reduce((n, g) => n + g.items.length, 0);
      /* 只数「其他权限」里的项：树里的权限已经在菜单下勾过，
         混在一起数会重复（同一个 codename 可能出现在多个菜单下）。 */
      let picked = 0;
      otherGroups.forEach((g) => g.items.forEach((x) => {
        if (state.perms.has(x.codename)) picked += 1;
      }));
      other.textContent = `已选 ${picked} / ${total} 项`;
    }
  }

  /* ---------------- 交互 ---------------- */

  dialog.addEventListener('change', (event) => {
    const el = event.target;
    if (el.dataset.menu) {
      const on = el.checked;
      const m = menuIndex[el.dataset.menu];
      on ? state.menus.add(el.dataset.menu) : state.menus.delete(el.dataset.menu);
      /* 勾上就展开它下面的权限：用户的下一步一定是"这个页面里他能做什么"，
         再让他点一次三角是多余的一步。取消时不折回，避免闪。 */
      const node = el.closest('.rp-node');
      if (node && on) node.querySelector('.rp-nodebd').hidden = false;
      if (on && m) {
        /* 勾菜单 → 带上它要读的查看权限。不带的后果是"页面在、点进去空"，
           而用户会报"菜单点了没反应"。只补 view，写权限一律手动。 */
        const added = (m.requires || []).filter((c) => !state.perms.has(c));
        added.forEach((c) => state.perms.add(c));
        if (added.length) {
          syncPermDom();
          flash(`「${m.title}」需要 ${added.length} 项查看权限，已自动带上`);
        }
      }
      syncCounts();
      refreshMenuBadges();
      refreshLink();
    } else if (el.dataset.perm) {
      el.checked ? state.perms.add(el.dataset.perm) : state.perms.delete(el.dataset.perm);
      syncCounts();
      /* 权限变了 → 菜单的"权限就绪 / 缺 N 项"跟着变。不刷新会留下过期的徽标，
         用户按徽标判断，实际状态已经变了。 */
      refreshMenuBadges();
      refreshLink();
    } else if (el.dataset.workshop) {
      el.checked ? state.picked.add(el.value) : state.picked.delete(el.value);
    } else if (el.name === 'rpScope') {
      state.scope = el.value;
      $('.rp-picked').hidden = el.value !== 'pick';
    }
  });

  dialog.addEventListener('click', (event) => {
    /* 三角：只开关这一支，不动勾选。用户要能"先看看这个页面有哪些权限"
       再决定勾不勾 —— 否则只能靠勾了才知道里面有什么。 */
    const fold = event.target.closest('[data-fold]');
    if (fold) {
      const body = fold.closest('.rp-node').querySelector('.rp-nodebd');
      body.hidden = !body.hidden;
      fold.setAttribute('aria-expanded', String(!body.hidden));
      return;
    }
    const fix = event.target.closest('[data-fix-missing]');
    if (fix) {
      const missing = missingMenus();
      let n = 0;
      missing.forEach((x) => x.miss.forEach((c) => {
        if (!state.perms.has(c)) { state.perms.add(c); n += 1; }
      }));
      syncPermDom();
      refreshMenuBadges();
      refreshLink();
      flash(`已补齐 ${n} 项查看权限`);
      return;
    }
    const all = event.target.closest('[data-all]');
    if (!all) return;
    /* 组内全选/反选：以"这一组当前是否全选"为准，全选则全部取消、否则全部勾上。
       为什么不给两个按钮（全选 / 清空）：三个以上按钮在每组里会把组标题挤成两行，
       而"反选"是多选列表里最常见的诉求。 */
    const kind = all.dataset.all;
    const block = all.closest('.rp-block');
    const boxes = [...block.querySelectorAll(kind === 'menus' ? '[data-menu]' : '[data-perm]')];
    const target = !boxes.every((b) => b.checked);
    boxes.forEach((b) => {
      b.checked = target;
      if (kind === 'menus') {
        target ? state.menus.add(b.dataset.menu) : state.menus.delete(b.dataset.menu);
        const node = b.closest('.rp-node');
        if (node) node.querySelector('.rp-nodebd').hidden = !target;
      } else {
        target ? state.perms.add(b.dataset.perm) : state.perms.delete(b.dataset.perm);
      }
    });
    syncPermDom();
    refreshMenuBadges();
    refreshLink();
  });

  /* 搜索：只过滤，不改勾选。命中项自动展开 —— 否则搜到了却在折叠里，
     用户会以为"没有这个权限"。 */
  dialog.addEventListener('input', (event) => {
    const kind = event.target.dataset.search;
    if (!kind) return;
    const q = event.target.value.trim().toLowerCase();
    const host = kind === 'tree' ? $('[data-tree]') : $('[data-perms]');
    host.querySelectorAll('.rp-block').forEach((block) => {
      let hit = 0;
      if (kind === 'tree') {
        /* 树里要同时看菜单标题与它下面的权限：搜「删除」应该留下
           "菜单里面有删除权限"的那些。**菜单节点本身不隐藏** —— 藏了用户
           就不知道自己是在哪个页面下勾的。 */
        block.querySelectorAll('.rp-menu').forEach((menu) => {
          const node = menu.closest('.rp-node');
          const keyword = menu.dataset.key || '';
          let inner = 0;
          node.querySelectorAll('[data-perm]').forEach((box) => {
            const item = box.closest('.rp-item');
            const show = !q || (item.dataset.key || '').includes(q);
            item.hidden = !show;
            if (show) inner += 1;
          });
          const menuHit = !q || keyword.includes(q) || inner > 0;
          node.hidden = !menuHit;
          if (menuHit) hit += 1;
          if (q) node.querySelector('.rp-nodebd').hidden = false;
        });
        block.hidden = hit === 0;
      } else {
        block.querySelectorAll('.rp-item').forEach((item) => {
          const show = !q || (item.dataset.key || '').includes(q);
          item.hidden = !show;
          if (show) hit += 1;
        });
        block.hidden = hit === 0;
        if (q && hit && block.tagName === 'DETAILS') block.open = true;
      }
    });
  });

  /* 关闭语义：.modal 壳不像原生 dialog 那样代管 Esc 与焦点，不补就是
     "按 Esc 关不掉" + "关掉后焦点掉到 body、键盘用户从头 Tab"。 */
  function close() {
    document.removeEventListener('keydown', onKey);
    dialog.remove();
    if (opener && opener.focus) opener.focus();
  }
  function onKey(event) {
    if (event.key === 'Escape') { event.stopPropagation(); close(); }
  }
  document.addEventListener('keydown', onKey);
  dialog.querySelectorAll('[data-close]').forEach((el) => el.addEventListener('click', close));

  /* ---------------- 保存 ---------------- */
  $('[data-save]').addEventListener('click', async (event) => {
    const btn = event.currentTarget;
    const err = $('[data-error]');
    err.textContent = '';
    const name = isNew ? ($('#rpName').value || '').trim() : role.name;

    /* 前端先拦三道，都是"保存了也不会生效"或"生效了会出事"的：
       ① 没名字 → 建出一个空名组（历史上真的发生过）；
       ② 新建没菜单 → 这个人登录后只看得见「生产总览」，会被当成系统坏了；
       ③ 选「指定车间」但一个都没勾 → 与「不授权任何车间」等价，
          却让人以为自己配了范围。 */
    if (isNew && !name) { err.textContent = '请填角色名'; $('#rpName').focus(); return; }
    if (isNew && !state.menus.size) { err.textContent = '新建角色至少勾一个菜单，否则登录后只看得见生产总览'; return; }
    if (state.scope === 'pick' && !state.picked.size) {
      err.textContent = '选了「指定车间」但一个都没勾；若本意是不授权，请选「不授权任何车间」'; return;
    }

    const body = {
      menus: [...state.menus],
      perms: [...state.perms],
      readonly: $('#rpReadonly').checked,
      note: ($('#rpNote').value || '').trim(),
      workshops: state.scope === 'all' ? null
        : (state.scope === 'none' ? [] : [...state.picked]),
    };
    btn.disabled = true;
    btn.textContent = '保存中…';
    try {
      let saved;
      if (isNew) {
        saved = await call(BASE + 'roles/', 'POST', { ...body, name });
      } else {
        saved = await call(BASE + 'roles/' + role.id + '/', 'PATCH', body);
        await verify(role.id, body);
      }
      close();
      options.onSaved && options.onSaved(saved);
    } catch (error) {
      err.textContent = error.message;
      btn.disabled = false;
      btn.textContent = isNew ? '创建角色' : '保存';
    }
  });

  /* 回读校验：`perms` 出过"提示保存成功、权限一个字没变"的事故。
     这里不再信任写接口的返回，直接 GET 回来逐项比对。 */
  async function verify(id, want) {
    const got = await call(BASE + 'roles/' + id + '/');
    const same = (a, b) => a.length === b.length && a.every((x) => b.includes(x));
    const bad = [];
    if (!same(want.perms.slice().sort(), (got.perms || []).slice().sort())) bad.push('操作权限');
    if (!same(want.menus.slice().sort(), (got.menus || []).slice().sort())) bad.push('菜单可见性');
    if (!!want.readonly !== !!got.readonly) bad.push('只读标记');
    const ws = want.workshops == null ? null : want.workshops;
    const gotWs = got.workshops == null ? null : got.workshops;
    if (JSON.stringify(ws) !== JSON.stringify(gotWs)) bad.push('车间范围');
    if (bad.length) throw new Error(`${bad.join('、')}没有真正保存（接口返回成功但值没变），请联系管理员`);
  }

  /* ---------------- 初值回填 ---------------- */
  $('#rpReadonly').checked = state.readonly;
  const scopeEl = dialog.querySelector(`input[name="rpScope"][value="${state.scope}"]`);
  if (scopeEl) scopeEl.checked = true;
  $('.rp-picked').hidden = state.scope !== 'pick';
  dialog.querySelectorAll('[data-workshop]').forEach((el) => {
    el.checked = state.picked.has(el.value);
  });
  renderTree();
  renderOther();
  syncCounts();
  refreshLink();

  if (isNew) $('#rpName').focus();
}
