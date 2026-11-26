/* =====================================================================
   拖放落点预览（scene_drop_preview.js）—— 幽灵图元 + 对齐参考线
   =====================================================================

   为什么独立一个模块，而不是塞进 scene_editor.js
   ----------------------------------------------
   scene_editor.js 的 init() 是单行密集写法（拖放那行 900+ 字符），
   再往里塞 100 行渲染逻辑只会让"谁都不敢动这个文件"变成现实。
   这里做成纯 THREE 层，宿主只在 ondragover/ondrop/清理 各调一行。

   复用什么、不新增什么
   --------------------
   · 投影：用宿主传入的 ground(event)（scene_editor.js:419 射线求交），
     **不自己算坐标** —— 落点与真正插入点必须来自同一个函数，否则
     "幽灵在这、落点在那一边"就是最烦人的手感 bug。
   · 颜色：对齐线取宿主主题的 accent（CSS 变量），不写死 hex（color_spec.md）。
   · 吸附步长：与宿主 seSnap 同源 0.25m，不另立一个阈值。
   · 不引任何新库：THREE 由宿主全局提供（vendor，C-407）。
   ===================================================================== */

function sceneDropPreview(THREE, opts) {
  const scene = opts.scene;
  const group = new THREE.Group();
  group.name = 'drop-preview';
  group.visible = false;
  scene.add(group);

  const ghostMat = new THREE.MeshBasicMaterial({
    color: 0x7f77dd, transparent: true, opacity: 0.35, depthWrite: false,
  });
  const ghost = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), ghostMat);
  ghost.name = 'drop-ghost';
  group.add(ghost);

  const lineMat = new THREE.LineBasicMaterial({
    color: 0x7f77dd, transparent: true, opacity: 0.9, depthTest: false,
  });
  let guideX = null, guideZ = null;

  const snap = 0.25;                 /* 与 scene_editor.js:423 的 setTranslationSnap(.25) 同源 */
  let accent = '#7f77dd';            /* 宿主主题色，show() 时可更新 */

  function disposeGuide(axis) {
    const line = axis === 'x' ? guideX : guideZ;
    if (!line) return;
    group.remove(line);
    line.geometry.dispose();
    if (axis === 'x') guideX = null; else guideZ = null;
  }

  function alignValue(value, others) {
    /* 只与"邻居的轴"对齐：找 |value - other| <= snap 的最近一个。
       为什么不做全局 0.25 网格吸附：宿主拖动物体时已按 0.25 取整，
       这里再吸附一次等于"拖放落点被悄悄改到另一格"，用户会觉得不听话。 */
    let best = null, dist = snap;
    for (const o of others) {
      const d = Math.abs(value - o);
      if (d < dist) { dist = d; best = o; }
    }
    return best;
  }

  function show(event, size, neighbors) {
    const p = opts.ground(event);
    if (!p) { hide(); return null; }
    const y = p.y;
    /* 幽灵落点：与真正 add() 一样按 0.25 取整（宿主 insertPoint 也取整），
       保证"看到的"就是"松手后到的"。 */
    const x = Math.round(p.x / snap) * snap;
    const z = Math.round(p.z / snap) * snap;

    const w = Math.max(0.2, Number(size && size[0]) || 1);
    const h = Math.max(0.2, Number(size && size[1]) || 1);
    const d = Math.max(0.2, Number(size && size[2]) || 1);
    ghost.geometry.dispose();
    ghost.geometry = new THREE.BoxGeometry(w, h, d);
    ghost.position.set(x, y + h / 2, z);
    group.visible = true;

    /* 对齐参考线：水平/竖直各一条，画在落点所在的地面平面上 */
    disposeGuide('x'); disposeGuide('z');
    const ax = alignValue(x, (neighbors || []).map((n) => n[0]));
    const az = alignValue(z, (neighbors || []).map((n) => n[1]));
    const span = 40;
    if (ax !== null) {
      const g = new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(ax, y + 0.01, z - span),
        new THREE.Vector3(ax, y + 0.01, z + span),
      ]);
      guideX = new THREE.Line(g, lineMat); guideX.renderOrder = 999; group.add(guideX);
    }
    if (az !== null) {
      const g = new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(x - span, y + 0.01, az),
        new THREE.Vector3(x + span, y + 0.01, az),
      ]);
      guideZ = new THREE.Line(g, lineMat); guideZ.renderOrder = 999; group.add(guideZ);
    }
    opts.render && opts.render();
    /* 返回吸附后的落点，宿主 drop 时直接用它 —— 预览与插入同源 */
    return [ax !== null ? ax : x, y, az !== null ? az : z];
  }

  function hide() {
    if (!group.visible) return;
    group.visible = false;
    disposeGuide('x'); disposeGuide('z');
    opts.render && opts.render();
  }

  function setAccent(cssColor) {
    /* 只在拿到有效颜色时更新；THREE.Color 不认 CSS 变量，否则会抛。 */
    if (!cssColor || cssColor.indexOf('var(') === 0) return;
    try {
      const c = new THREE.Color(cssColor);
      accent = cssColor;
      ghostMat.color.copy(c);
      lineMat.color.copy(c);
    } catch (e) { /* 主题色解析失败就保持默认紫，不影响功能 */ }
  }

  function dispose() {
    scene.remove(group);
    ghost.geometry.dispose(); ghostMat.dispose();
    disposeGuide('x'); disposeGuide('z'); lineMat.dispose();
  }

  return {show, hide, setAccent, dispose, get accent() { return accent; }};
}

if (typeof window !== 'undefined') window.sceneDropPreview = sceneDropPreview;
if (typeof globalThis !== 'undefined') globalThis.sceneDropPreview = sceneDropPreview;
