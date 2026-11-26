/* 字体加载完成后刷新 ECharts（2026-10-22）
 * ============================================================================
 * 为什么必须有这一步：
 *   图表里的坐标轴标签、图例、数据标签，是在 `setOption` 那一刻**按当时的字体
 *   度量把文字画进 canvas** 的。而字体是异步加载的 —— 图表往往先画完，字体后到。
 *   结果：数字用了系统字体的宽度排版，字体到了之后 canvas 里的字**不会自己变**。
 *   看起来像"字体没生效"，其实是"画完了才换的字体"。
 *
 * 做法：
 *   1. 等 `document.fonts.ready`（所有已声明的字体加载完成）。
 *      ⚠ 加 3 秒超时兜底：字体文件缺失/网络挂住时 `ready` 可能迟迟不 resolve，
 *        不能让图表永远停在旧度量上 —— 超时也刷一次。
 *   2. 遍历页面上所有已初始化的 ECharts 实例（它们带 `_echarts_instance_` 属性），
 *      调 `resize()` 触发一次完整重排重绘（会按当前字体重新量文字）。
 *   3. 再监听 `loadingdone`：中文字体是按 unicode-range 切子集的，
 *      滚动/切页时才用到的那一批是**后加载**的，那时也要再刷一次。
 *
 * 回退：字体加载失败时 `document.fonts.ready` 同样会 resolve（失败也是"结束"），
 *      刷新照常发生，只是文字回到系统字体 —— 不报错、不白屏。
 */
(function () {
  "use strict";

  function refreshCharts(reason) {
    if (!window.echarts) return 0;
    var nodes = document.querySelectorAll("[_echarts_instance_]");
    var n = 0;
    Array.prototype.forEach.call(nodes, function (el) {
      try {
        var inst = window.echarts.getInstanceByDom(el);
        if (!inst) return;
        inst.resize();      // resize 会重算布局，包括文字宽度
        n++;
      } catch (e) {
        /* 单个图表坏了不能影响其它图表刷新 */
      }
    });
    // 给业务代码一个钩子：需要重画非 ECharts 的 canvas 时可以监听它
    try { window.dispatchEvent(new CustomEvent("fonts:ready", { detail: { reason: reason, charts: n } })); } catch (e) {}
    return n;
  }

  function start() {
    var done = false;
    var timer = setTimeout(function () {
      if (done) return;
      done = true;
      refreshCharts("timeout");
    }, 3000);

    if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === "function") {
      document.fonts.ready.then(function () {
        if (done) return;
        done = true;
        clearTimeout(timer);
        refreshCharts("ready");
      }).catch(function () {
        if (done) return;
        done = true;
        clearTimeout(timer);
        refreshCharts("error");
      });
    } else {
      done = true;
      clearTimeout(timer);
      refreshCharts("no-font-api");
    }

    // 懒加载的中文子集到达时再刷一次（不设上限，但每次只做 resize，成本很低）
    if (document.fonts && document.fonts.addEventListener) {
      document.fonts.addEventListener("loadingdone", function () {
        refreshCharts("loadingdone");
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
})();
