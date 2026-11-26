/* ============================================================
   unfold 配色风格切换
   通过改写 :root 上的 --color-primary-* CSS 变量实现换色，
   选择结果存 localStorage，刷新后保持。
   ============================================================ */
(function () {
  const PALETTES = {
    indigo:  { 50:"#eef2ff",100:"#e0e7ff",200:"#c7d2fe",300:"#a5b4fc",400:"#818cf8",500:"#6366f1",600:"#4f46e5",700:"#4338ca",800:"#3730a3",900:"#312e81",950:"#1e1b4b" },
    emerald: { 50:"#ecfdf5",100:"#d1fae5",200:"#a7f3d0",300:"#6ee7b7",400:"#34d399",500:"#10b981",600:"#059669",700:"#047857",800:"#065f46",900:"#064e3b",950:"#022c22" },
    amber:   { 50:"#fffbeb",100:"#fef3c7",200:"#fde68a",300:"#fcd34d",400:"#fbbf24",500:"#f59e0b",600:"#d97706",700:"#b45309",800:"#92400e",900:"#78350f",950:"#451a03" },
    rose:    { 50:"#fff1f2",100:"#ffe4e6",200:"#fecdd3",300:"#fda4af",400:"#fb7185",500:"#f43f5e",600:"#e11d48",700:"#be123c",800:"#9f1239",900:"#881337",950:"#4c0519" },
    cyan:    { 50:"#ecfeff",100:"#cffafe",200:"#a5f3fc",300:"#67e8f9",400:"#22d3ee",500:"#06b6d4",600:"#0891b2",700:"#0e7490",800:"#155e75",900:"#164e63",950:"#083344" },
    violet:  { 50:"#f5f3ff",100:"#ede9fe",200:"#ddd6fe",300:"#c4b5fd",400:"#a78bfa",500:"#8b5cf6",600:"#7c3aed",700:"#6d28d9",800:"#5b21b6",900:"#4c1d95",950:"#2e1065" },
  };
  /* antd 蓝：与 settings.UNFOLD["COLORS"].primary 的取值**完全一致**。
     加它是因为 2026-10-25 后台配色统一到 antd；这里给用户一个"显式选回默认"的入口。 */
  PALETTES.antd = { 50:"#f0f8ff",100:"#e6f4ff",200:"#bae0ff",300:"#91caff",400:"#69b1ff",
                    500:"#4096ff",600:"#1677ff",700:"#0958d9",800:"#003eb3",900:"#002c8c",950:"#001d66" };

  const KEY = "unfoldPalette";

  function apply(id) {
    /* ⚠ 没显式选过就**什么都不写**：把配色交回 settings.UNFOLD["COLORS"]。
       原来这里默认 indigo 并往 :root 写内联变量 —— 内联优先级最高，
       会把后台配置里的 antd 蓝整个压掉，表现为"settings 里改了颜色但不生效"。 */
    if (!id || !PALETTES[id]) return;
    const p = PALETTES[id];
    const root = document.documentElement;
    for (const w in p) {
      root.style.setProperty("--color-primary-" + w, p[w]);
    }
  }

  function current() {
    /* 返回 null = 用户没选过（跟随后台配置），不是"默认 indigo" */
    try { return localStorage.getItem(KEY); } catch (e) { return null; }
  }

  apply(current());

  // 等 Alpine 就绪后注册 store
  const register = () => {
    if (!window.Alpine) { setTimeout(register, 50); return; }
    if (window.Alpine.store("palette")) return;
    window.Alpine.store("palette", {
      current: current(),
      set(id) {
        if (!PALETTES[id]) return;
        this.current = id;
        try { localStorage.setItem(KEY, id); } catch (e) {}
        apply(id);
      },
    });
  };
  if (window.Alpine) {
    register();
  } else {
    // Alpine 尚未就位时，等 alpine:init 事件再注册
    document.addEventListener("alpine:init", register);
  }
})();