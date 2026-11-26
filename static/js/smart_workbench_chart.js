// Uses the application's vendored ECharts; the text rows remain available if it cannot load.
function color(name, fallback) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

export function mountWorkbenchChart(host, data) {
  if (!host || !window.echarts || !Array.isArray(data.rows) || !data.rows.length) return () => {};
  if (data.kind === "equipment" && !data.rows.some(row => Number(row.value) > 0)) return () => {};
  let instance, resizeObserver, themeObserver;
  let disposed = false;
  const resize = () => { if (!disposed && instance) instance.resize(); };
  try {
    host.hidden = false;
    instance = window.echarts.init(host, null, { renderer: "canvas" });
    const render = () => {
      if (disposed) return;
      const accent = color("--accent", "#6366f1");
      const ink = color("--text", "#20232a");
      const secondary = color("--text-2", "#64748b");
      const border = color("--line", "#d8dce5");
      const palette = [color("--info", "#3258ae"), color("--ok", "#16865b"), color("--warn", "#a76416"), color("--text-3", "#8390a6")];
      const rows = data.rows.map(row => ({ name: row.label, value: row.value }));
      const common = { animation: false, tooltip: { trigger: "item", confine: true }, color: palette };
      if (data.kind === "equipment") {
        instance.setOption({ ...common,
          title: { text: data.total == null ? "—" : Number(data.total).toLocaleString(), subtext: "设备总数 · 台", left: "center", top: "35%", textStyle: { color: ink, fontSize: 28, fontWeight: 700 }, subtextStyle: { color: secondary, fontSize: 12 }, itemGap: 5 },
          series: [{ type: "pie", radius: ["59%", "78%"], center: ["50%", "50%"], data: rows, avoidLabelOverlap: true, label: { show: false }, labelLine: { show: false }, itemStyle: { borderColor: color("--panel", "#fff"), borderWidth: 3 }, emphasis: { scale: true, scaleSize: 5 } }]
        }, true);
      } else {
        instance.setOption({ ...common,
          grid: { top: 20, right: 42, bottom: 30, left: 12, containLabel: true },
          xAxis: { type: "value", min: 0, minInterval: 1, splitNumber: 3, axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: secondary, fontSize: 12 }, splitLine: { lineStyle: { color: border } } },
          yAxis: { type: "category", inverse: true, data: rows.map(row => row.name), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: secondary, fontSize: 12 } },
          series: [{ type: "bar", data: rows.map(row => row.value), barMaxWidth: 22, showBackground: true, backgroundStyle: { color: border, borderRadius: 4 }, itemStyle: { color: color("--ok", "#16865b"), borderRadius: [0, 4, 4, 0] }, label: { show: true, position: "right", color: ink, fontSize: 13 } }]
        }, true);
      }
    };
    render();
    if (typeof ResizeObserver !== "undefined") { resizeObserver = new ResizeObserver(resize); resizeObserver.observe(host); }
    else window.addEventListener("resize", resize);
    themeObserver = new MutationObserver(render);
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["class", "data-theme", "data-accent"] });
    return () => {
      if (disposed) return;
      disposed = true;
      if (resizeObserver) resizeObserver.disconnect(); else window.removeEventListener("resize", resize);
      themeObserver.disconnect(); instance.dispose(); host.hidden = true;
    };
  } catch (error) {
    if (resizeObserver) resizeObserver.disconnect(); else window.removeEventListener("resize", resize);
    if (themeObserver) themeObserver.disconnect();
    if (instance) instance.dispose();
    host.hidden = true;
    return () => {};
  }
}
