/* 右侧抽屉的宽度拖拽 —— 纯函数模块，不依赖 Alpine、不依赖任何业务状态。
 *
 * 判据照抄 `app.js` 的 `traceDragStart/Move/End`（2026-10-26 的追溯抽屉）：
 *   ① 拖的是**左边缘**：鼠标往左（dx < 0）= 变宽，所以 `width = startW - dx`；
 *   ② clamp 到 `[min, 视口宽 - 8]` —— 拖出屏幕外就再也抓不回来，是最难自救的状态；
 *   ③ 松手才落 localStorage（拖动过程中每帧写一次会把主线程拖慢）；
 *   ④ 双击复位，并**删掉**存储键（不是写回默认值：写回会让"默认值改了"对老用户不生效）。
 *
 * 为什么没直接调 app.js 那三个方法：它们是 Alpine 组件方法，绑在 base.html 的模板上；
 * 客户详情抽屉由 `crm.js` 动态创建，不在 Alpine 作用域里。
 * **语义相同、位置不同**，合并条件写在 docs/ui_spec.md §3.3：
 * 「等 trace 抽屉也改成调用本模块」—— 在那之前不改别人的模板。
 *
 * 边界（写清，免得被当成"支持一切"）：
 *   · 只在打开时恢复上次宽度；用户拖完再把窗口缩小，抽屉可能比视口宽 ——
 *     下次打开 `clamp` 会拉回来。不做 resize 监听，是因为它会在拖动窗口时
 *     每帧改 DOM（热路径），而收益只有"当场就窄"。
 *   · 触屏没有实现（工控机是鼠标 + 键盘；触摸拖宽要处理 pointer events 与滚动冲突）。
 */

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const vw = () => window.innerWidth || document.documentElement.clientWidth || 0;
const lsGet = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* 隐私模式会抛 */ } };
const lsDel = (k) => { try { localStorage.removeItem(k); } catch (e) { /* 同上 */ } };

/**
 * 给抽屉接上左边缘拖拽。
 * @param {HTMLElement} box  抽屉盒子（`.modal-box.is-drawer`）
 * @param {object} opts      {min, defaultWidth, storageKey, step}
 * @returns {{width:()=>number, reset:()=>void}|null}
 */
export function attachDrawerResize(box, opts = {}) {
  if (!box) return null;
  const min = opts.min || 480;              /* 再窄表格就只剩一列，看不了 */
  const def = opts.defaultWidth || 820;
  const key = opts.storageKey || "mesDrawerW";
  const step = opts.step || 40;             /* 方向键一档 40px，Shift 三倍 */
  const grip = box.querySelector("[data-drawer-grip]");
  const max = () => Math.max(min, vw() - 8);

  const apply = (w) => {
    box.style.width = clamp(Math.round(w), min, max()) + "px";
    /* 以**浏览器算出来的**宽度为准，不以我们想设的值为准。
       实测（1080 视口）：这里算 1072，而 `.is-drawer` 自带 `max-width:94vw` = 1015，
       实际只到 1015。若内部状态记 1072，下一次拖动从 1072 起算 ——
       手感是"往左拖前 57px 没反应"，而且看起来像掉帧。
       两层约束谁更紧由 CSS 决定，代码只负责"不拖出屏幕"这一层。 */
    return Math.round(box.getBoundingClientRect().width);
  };

  /* 打开时恢复；越界（换了小屏 / 默认值改过）由 clamp 拉回，并把拉回后的值写回，
     否则下次打开还要再算一遍、而且用户看到的是"我上次存的"和"实际宽度"两个数。 */
  const saved = Number(lsGet(key) || 0);
  let width = apply(saved > 0 ? saved : def);
  if (saved > 0 && width !== saved) lsSet(key, String(width));

  const reset = () => { width = apply(def); lsDel(key); };

  if (!grip) return { width: () => width, reset };

  let drag = null;
  const move = (e) => {
    if (!drag) return;
    e.preventDefault();
    width = apply(drag.startW - (e.clientX - drag.startX));
  };
  const up = () => {
    if (!drag) return;
    window.removeEventListener("mousemove", move);
    window.removeEventListener("mouseup", up);
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
    drag = null;
    lsSet(key, String(width));
  };

  grip.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    drag = { startX: e.clientX, startW: box.getBoundingClientRect().width };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    /* 拖动中禁选文本：否则会选出一整片抽屉文字，松手后还留着蓝底 */
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  });
  grip.addEventListener("dblclick", reset);
  /* 键盘通路：手柄可 Tab 到（role=separator + tabindex=0），方向键调宽、Home 复位。
     工控机上鼠标坏了还得能改 —— 只做鼠标的拖拽在车间现场等于没有。 */
  grip.addEventListener("keydown", (e) => {
    const d = e.shiftKey ? step * 3 : step;
    if (e.key === "ArrowLeft") { e.preventDefault(); width = apply(width + d); lsSet(key, String(width)); }
    else if (e.key === "ArrowRight") { e.preventDefault(); width = apply(width - d); lsSet(key, String(width)); }
    else if (e.key === "Home") { e.preventDefault(); reset(); }
  });

  return { width: () => width, reset };
}
