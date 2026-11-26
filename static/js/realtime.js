/* =====================================================================
   大屏实时通道（SSE）—— 2026-10-25
   =====================================================================
   为什么单独一个文件
   ------------------
   三块大屏（仓库 / TOC / 孪生）都要用同一条通道。复制三份的后果不是"重复代码"
   这么轻 —— 是**三份行为会慢慢分叉**：一份加了退避、一份忘了节流、
   一份重连时机不一样，现场表现成"这块屏好了那块还没好"，最难查。

   职责只有两件
   ------------
     ① 连 /api/v1/events/stream/ 并接收事件；
     ② 连不上时**明确告诉调用方**，让它退回轮询。
   它**不碰任何页面状态**、不渲染、不缓存数据 —— 只做回调和状态通知。
   "什么时候该刷新"由各屏自己决定（它们的加载逻辑和节流策略不同）。

   为什么不直接用浏览器自带的自动重连
   ----------------------------------
   EventSource 确实会自己重连，但**间隔由浏览器定且不可控**。在"后端 500 /
   登录失效 302"这种持续性故障下，它会以固定频率一直撞，日志刷满而没人知道
   是哪个大屏在撞。这里改成自己关掉 + 指数退避，故障时安静，恢复后能自己回来。

   为什么 SSE 连上之后还要保留一个"安全刷新"
   ----------------------------------------
   推送是"有变化才发"。如果某一帧丢了（网络抖动、后端队列满丢弃 —— 见
   common/sse.py 的 256 帧上限），界面会一直停在旧值且**没有任何征兆**。
   所以各屏在连上后仍然保留一个很长的兜底间隔（SAFETY_MS = 5 分钟），
   这是"防漂移"，不是"为了更新"。

   用法
   ----
     var rt = MESRealtime.watch({
       topic: MESRealtime.TOPICS.equipment,
       onEvent: function (data) { ... },      // 收到事件
       onStatus: function (ok) { ... }        // ok=true 连上 / false 断了
     });
     ...
     rt.close();
   ===================================================================== */
(function () {
  "use strict";

  if (window.MESRealtime) return;   // 幂等：重复引入不覆盖

  /* topic 名要与后端白名单一致（common/sse.py 的 ALLOWED_TOPICS）。
     写成字典而不是散字符串：白名单改了，这里会一眼看到该改哪。 */
  var TOPICS = {
    equipment: "wcs.equipment",
    alarm: "wcs.alarm",
    telemetry: "wcs.telemetry",
    report: "mes.report",
    task: "wms.task",
    twin: "twin.runtime",
  };

  var URL_BASE = "/api/v1/events/stream/";

  function watch(opt) {
    opt = opt || {};
    var topic = opt.topic;
    var onEvent = typeof opt.onEvent === "function" ? opt.onEvent : function () {};
    var onStatus = typeof opt.onStatus === "function" ? opt.onStatus : function () {};

    var es = null;
    var closed = false;
    var retry = 0;
    var retryTimer = null;
    var lastOk = false;

    function notify(ok) {
      /* 只在状态真的变化时通知：调用方多半会重设定时器，
         每次 onerror 都通知会造成定时器反复重建。 */
      if (ok === lastOk) return;
      lastOk = ok;
      try { onStatus(ok); } catch (e) { /* 调用方异常不能带崩通道 */ }
    }

    function open() {
      if (closed) return;
      if (typeof window.EventSource !== "function") {
        /* 老工控机（IE/很旧的 Chromium）没有 EventSource。
           直接报不可用，让调用方按原来的轮询一直跑 —— 降级必须真的能用。 */
        notify(false);
        return;
      }
      try {
        es = new window.EventSource(URL_BASE + "?topic=" + encodeURIComponent(topic));
      } catch (e) {
        notify(false);
        scheduleRetry();
        return;
      }

      es.onopen = function () {
        retry = 0;
        notify(true);
      };

      es.onmessage = function (ev) {
        var data = null;
        try { data = JSON.parse(ev.data); } catch (e) { data = null; }
        /* 解析失败不当作断线：事件本身可能是不带 JSON 的心跳。
           把 null 传下去，调用方自己决定要不要因此刷新。 */
        try { onEvent(data, ev); } catch (e2) { /* 同上，不带崩通道 */ }
      };

      es.onerror = function () {
        notify(false);
        if (es) { try { es.close(); } catch (e) {} es = null; }
        /* 302（未登录）/ 500 / 断网都会走到这里。统一退避重连，
           不区分原因 —— 区分了也没有不同的处置动作。 */
        scheduleRetry();
      };
    }

    function scheduleRetry() {
      if (closed) return;
      if (retryTimer) clearTimeout(retryTimer);
      /* 5s → 10s → 20s → 40s → 60s 封顶。
         封顶很重要：登录失效时如果一直指数增长到几小时，人重新登录后
         屏也不会自己恢复，现场只能重启大屏。 */
      var delay = Math.min(60000, 5000 * Math.pow(2, Math.min(retry, 4)));
      retry += 1;
      retryTimer = setTimeout(open, delay);
    }

    open();

    return {
      close: function () {
        closed = true;
        if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
        if (es) { try { es.close(); } catch (e) {} es = null; }
      },
      isConnected: function () { return !!es && es.readyState === 1; },
      topic: topic,
    };
  }

  window.MESRealtime = { watch: watch, TOPICS: TOPICS };
})();
