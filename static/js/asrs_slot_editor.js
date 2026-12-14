/* A layer-at-a-time editor: selection is local until the owner saves the draft. */
export function mountSlotEditor(host, spec, exclusions, onChange, onSelect = () => {}) {
  const {rows, cols, levels, depths} = spec;
  if (![rows, cols, levels, depths].every(n => Number.isInteger(n) && n > 0)) {
    host.textContent = '立库参数不完整，请先关联立库。';
    return;
  }
  let layer = 1, depth = 1;
  const absent = new Set(exclusions.map(c => c.join(',')));
  const selected = new Set();
  const key = (r, c) => [r, c, layer, depth].join(',');
  function draw() {
    host.replaceChildren();
    const controls = document.createElement('div');
    controls.className = 'row';
    function selector(title, max, value, set) {
      const label = document.createElement('label'); label.textContent = title;
      const select = document.createElement('select'); select.setAttribute('aria-label', title);
      for (let i = 1; i <= max; i++) select.add(new Option(String(i), String(i)));
      select.value = String(value); select.onchange = () => { set(Number(select.value)); selected.clear(); onSelect(null); draw(); };
      label.append(select); controls.append(label);
    }
    selector('层', levels, layer, v => { layer = v; });
    selector('深', depths, depth, v => { depth = v; });
    host.append(controls);
    const hint = document.createElement('p'); hint.textContent = '点击多选格口，再批量设置；灰色表示物理不存在。'; host.append(hint);
    const grid = document.createElement('div'); grid.style.cssText = 'max-height:240px;overflow:auto;display:grid;gap:3px;';
    grid.setAttribute('aria-label', '分层格口网格');
    for (let r = 1; r <= rows; r++) {
      const row = document.createElement('div'); row.style.cssText = 'display:flex;gap:3px;align-items:center;';
      const name = document.createElement('span'); name.style.whiteSpace = 'nowrap'; name.textContent = r + '排'; row.append(name);
      for (let c = 1; c <= cols; c++) {
        const id = key(r, c), btn = document.createElement('button'); btn.type = 'button';
        btn.textContent = String(c); btn.setAttribute('aria-label', `${r}排 ${c}列 ${layer}层 ${depth}深 · ${absent.has(id) ? '不存在' : '存在'}`);
        btn.setAttribute('aria-pressed', String(selected.has(id)));
        btn.style.cssText = 'min-width:28px;padding:3px;border:1px solid var(--line);background:var(--panel-2);color:var(--text)';
        if (absent.has(id)) {
          btn.style.color = 'var(--text-3)';
          btn.style.textDecoration = 'line-through';
        }
        if (selected.has(id)) {
          btn.style.borderColor = 'var(--accent)';
          btn.style.boxShadow = 'inset 0 0 0 1px var(--accent)';
        }
        btn.onclick = () => { selected.has(id) ? selected.delete(id) : selected.add(id); onSelect(selected.size === 1 ? [...selected][0].split(',').map(Number) : null); draw(); };
        row.append(btn);
      }
      grid.append(row);
    }
    host.append(grid);
    const actions = document.createElement('div'); actions.className = 'row';
    for (const [label, missing] of [['设为不存在', true], ['设为存在', false]]) {
      const btn = document.createElement('button'); btn.type = 'button'; btn.textContent = label; btn.disabled = !selected.size;
      btn.onclick = () => { for (const id of selected) missing ? absent.add(id) : absent.delete(id); selected.clear(); onSelect(null); onChange([...absent].map(id => id.split(',').map(Number))); draw(); };
      actions.append(btn);
    }
    const all = document.createElement('button'); all.type = 'button'; all.textContent = '选择本层';
    all.onclick = () => { for (let r = 1; r <= rows; r++) for (let c = 1; c <= cols; c++) selected.add(key(r, c)); onSelect(null); draw(); };
    actions.append(all); host.append(actions);
  }
  draw();
}
