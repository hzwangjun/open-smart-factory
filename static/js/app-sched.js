/* =====================================================================
   排产（sched）组件部件 —— 从 app.js 搬出的第一个业务域
   =====================================================================

   ## 为什么有这个文件
   app.js 17,300 行 / 863 个方法全在一个对象里。业务方法没有连续成块
   （sched 的 41 个分散在 3874~16342），无法整块切割，只能按方法逐个搬。
   本文件是"第一个域"的试验：先搬 2 个方法验证机制，通过后再搬剩下的。

   ## 写法约定
   导出一个"返回对象"的函数，由 app.js 末尾的 mesApp() 用
   mergeComponentParts() 合并。**不要 import/export** —— 项目没有打包器，
   这些文件是普通 <script> 顺序加载的全局函数。

   ## 必须知道的坑
   mesApp 对象里有 62 个 getter。合并**只能**走 mergeComponentParts
   （内部用 Object.getOwnPropertyDescriptors）。用 Object.assign 或
   `{...a, ...b}` 会把 getter 求值成固定值 → 表现为"勾选数不跟着变"，
   而且不报错。理由见 app.js 里 mergeComponentParts 的注释。

   ## 方法里能不能用 this
   能。方法被复制到同一个合并后的对象上，`this.xxx` 仍指向它，
   跨域调用（此处调 this.toastMsg）与搬迁前完全一致。
   ===================================================================== */

function mesAppSched() {
  return {

    schedGanttToggleLinks() {
      const g = this.scheduling.gantt;
      g.showLinks = !g.showLinks;
      if (g.model || g.detail) this.schedGanttRender();
    },

    /* "回到现在"：把横向滚动位置对到当前时刻（左侧留 80px 上下文）。
       为什么需要：判"现在"是这个图最常见的用法，而时间轴一旦滚远，
       找回来得靠拖滚动条 —— 触摸屏上拖 4000px 宽的内容很折磨。 */
    schedGanttScrollToNow() {
      const g = this.scheduling.gantt;
      const host = this.$refs && this.$refs.sgScroll;
      if (!host || !g.model) return;
      if (g.model.nowX == null) {
        this.toastMsg("当前时刻不在这次排产的方案区间内", "info");
        return;
      }
      host.scrollLeft = Math.max(0, g.model.gutter + g.model.nowX - 80);
    },
    /* 车间显示名：从 choices.workshops 取（后端字典给的标签），
       前端**不写死** 车间编码→中文 的映射 —— 那是数据字典的职责，
       复制到前端以后加一个车间就会有一处显示成编码。 */
    schedGanttWsLabels() {
      const out = {};
      ((this.choices && this.choices.workshops) || []).forEach((w) => {
        if (w && w.value) out[w.value] = w.label;
      });
      return out;
    },

    /* 工单交期（判超期用）：只取 readiness 里给的 delivery_date。
       拿不到就不标超期 —— 宁可少一个红标，也不要一个假的。 */
    schedGanttDueMap() {
      const out = {};
      const rows = (this.scheduling.readiness || {}).workorders || [];
      rows.forEach((w) => {
        if (w && w.id != null && w.delivery_date) out[String(w.id)] = w.delivery_date;
      });
      return out;
    },

    /* 把"排产接口直接回的结果"整成明细接口的形状。
       为什么在这里拼：POST /run 返回的是 {run_id, rows, base_time, ...}（扁平），
       而甘特引擎吃的是 {run, ops, machines, ...}。与其让引擎认两种形状，
       不如在入口处归一化一次 —— 引擎只有一条代码路径，测一次就够。 */
    schedGanttDetailFromRun(res) {
      const ops = (res && res.rows) || [];
      const seen = {};
      const machines = [];
      ops.forEach((o) => {
        const k = String(o.machine_id);
        if (seen[k]) return;
        seen[k] = true;
        machines.push({ id: o.machine_id, code: o.machine_code,
                        name: "", workshop: o.workshop });
      });
      return {
        run: {
          id: res.run_id, created_at: res.base_time,
          policy_name: (this.scheduling.data && (this.scheduling.data.policies || [])
            .filter((p) => String(p.id) === String(this.scheduling.policyId))
            .map((p) => p.name)[0]) || "",
          objective: res.objective, objective_value: res.objective_value,
          solver_status: res.solver_status, solve_ms: res.solve_ms,
          wo_count: res.wo_count, op_count: res.op_count,
        },
        ops, machines, range: null,
        skipped: res.skipped || 0,
        base_time: res.base_time,
      };
    },

    /* ---------- 取一次排产的明细（历史记录走这条） ---------- */
    async schedGanttLoad(runId) {
      const g = this.scheduling.gantt;
      if (!runId) {
        g.runId = ""; g.detail = null; g.model = null;
        g.emptyKind = "no-run"; g.err = ""; g.apiMissing = false;
        return;
      }
      g.runId = String(runId);
      g.loading = true; g.err = ""; g.apiMissing = false; g.notFoundMsg = "";
      g.detail = null; g.model = null; g.emptyKind = "";
      try {
        const d = await API.get(B + "/mes/scheduling/runs/" + runId + "/");
        /* 连点两条记录时，慢的那个响应可能后到 —— 丢掉过期结果，
           否则会把 A 的记录画在 B 的标题下面（追溯抽屉踩过同一个坑）。 */
        if (String(g.runId) !== String(runId)) return;
        g.detail = d;
        g.source = "api";
        g.emptyKind = ((d && d.ops) || []).length ? "" : "no-ops";
        g.fitPass = 0;      /* 换了数据：重新给"量→重算"3 轮 */
        if (g.emptyKind === "") this.schedGanttRender();
      } catch (e) {
        if (String(g.runId) !== String(runId)) return;
        /* 404 = 接口还没上线（be-fixes 并行开发中）。**不能说成"加载失败"**：
           加载失败会让用户点"重试"，而重试一百次也还是 404。
           要说清"缺什么能力、现在还能干什么"。 */
        /* 404 有两种，**必须分开**（be-fixes 2026-10-21 夜间实测口径）：
           ① 路由不存在：Django 自己返回 HTML 404 → body 解析不出 JSON
              → 这才是"明细接口未就绪"
           ② 记录不存在 / 你没有该车间的数据权限：DRF 返回
              application/json {"detail":"排产记录不存在"} → **接口是好的**，
              是这一条看不到（越权也返回 404 而不是 403：403 等于承认这个 id 存在）
           把 ② 说成"接口未就绪"有两个坏处：用户会去等一个已经上线的接口，
           下一个维护的人也会以为这个接口还没做。
           判据只看 body 能不能解出 detail —— API 层已经把非 JSON 兜成 {}，
           所以不需要再判 Content-Type（拿不到 header 时也不会误判）。 */
        const apiDetail = e && e.body && (e.body.detail || e.body.message);
        if (e && e.status === 404 && apiDetail) {
          g.emptyKind = "not-found";
          g.notFoundMsg = String(apiDetail);
          g.err = "";
          g.apiMissing = false;
        } else if (e && e.status === 404) {
          g.apiMissing = true;
          g.emptyKind = "api-missing";
          g.err = "";
        } else {
          g.err = this.failMsg(e) || "排产明细加载失败";
          g.emptyKind = "error";
        }
      } finally {
        g.loading = false;
      }
    },

    /* 下拉里换一条记录 */
    async schedGanttPickRun() {
      const g = this.scheduling.gantt;
      if (!g.runId) { g.detail = null; g.model = null; g.emptyKind = "no-run"; return; }
      await this.schedGanttLoad(g.runId);
    },

    /* 手动刷新（策略/交期/now 线都会变，给一个显式的刷新入口） */
    async schedGanttReload() {
      const g = this.scheduling.gantt;
      if (g.source === "run" && g.detail) {
        /* 由【跑一次排产】产生的视图没有明细接口可拉（可能还没上线），
           刷新 = 重算几何（"现在"竖线要跟着走）。 */
        this.schedGanttRender();
        return;
      }
      if (g.runId) await this.schedGanttLoad(g.runId);
      else await this.schedGanttEnsure();
    },

    /* ---------- 跑一次排产并立刻画出来（闭环） ---------- */
    async schedGanttRunNow() {
      const g = this.scheduling.gantt;
      if (g.running) return;
      g.running = true; g.err = ""; g.apiMissing = false; g.emptyKind = "";
      try {
        const body = this.scheduling.policyId
          ? { policy_id: Number(this.scheduling.policyId) } : {};
        const res = await API.post(B + "/mes/scheduling/run/", body,
                                   { idem: idemKey("sched-gantt-run") });
        const detail = this.schedGanttDetailFromRun(res);
        g.detail = detail;
        g.runId = String(res.run_id);
        g.source = "run";
        g.emptyKind = detail.ops.length ? "" : "no-ops";
        g.fitPass = 0;
        if (detail.ops.length) this.schedGanttRender();
        this.toastMsg(
          "排产完成：" + (res.solver_status || "") +
          " · 目标值 " + fmtNum(res.objective_value) +
          " · " + (res.wo_count || 0) + " 张工单 / " + (res.op_count || 0) + " 道工序" +
          " · " + res.solve_ms + "ms", "ok");
        /* 历史记录列表要跟着更新（新 run 已经进库了），
           但不重拉甘特（gantt.detail 已有，loadScheduling 里的守卫会跳过）。 */
        await this.loadScheduling();
      } catch (e) {
        g.err = this.failMsg(e) || "排产失败";
        g.emptyKind = "error";
        this.toastMsg(g.err, "err");
      } finally {
        g.running = false;
      }
    },

    /* ---------- 渲染（唯一的写 model 的地方） ---------- */
    schedGanttRender() {
      const g = this.scheduling.gantt;
      if (!window.SchedGantt) {
        g.err = "甘特图脚本未加载（static/js/sched_gantt.js）";
        g.emptyKind = "error";
        return;
      }
      const t0 = (window.performance && performance.now) ? performance.now() : 0;
      const baseOpts = {
        zoom: g.zoom,
        showLinks: g.showLinks,
        labels: this.schedGanttWsLabels(),
        dueByWo: this.schedGanttDueMap(),
        now: new Date(),
        availableW: g.availW,
        rowH: SG_ROW_H_MIN,
      };
      let model = window.SchedGantt.computeLayout(g.detail, baseOpts);
      /* ---------- 纵向撑满：把可用高度分给泳道 ----------
         为什么是"加高行"而不是"留白到底"：泳道下方留一块底色，看着像
         "数据没加载完"（这是上一版 height:auto 留下的老问题）。把行高从 40
         放到最多 56，柱子之间的呼吸变大，区域也真的被用起来了。
         为什么封顶 56：一行 40px 是"能看清两行小字"的下限，56 是"柱子两侧还有
         呼吸"的上限；再高同一屏能看到的机台就少了，值班时反而要多滚。
         这里允许算两遍（computeLayout 是纯函数，7 序 ~0.1ms / 600 序 ~1ms），
         因为"一行多高"要先知道"总共几行"，而总行数在 model 里。 */
      const rowH = this.schedGanttBestRowH(model);
      if (rowH !== SG_ROW_H_MIN) {
        model = window.SchedGantt.computeLayout(g.detail, Object.assign(
          {}, baseOpts, { rowH: rowH }));
      }
      g.model = model;
      g.rendered = model.stats ? model.stats.ops : 0;
      /* 依赖线必须用 DOM API 画，不能靠 x-for：
         SVG 命名空间里的 <template> 不是 HTML template，Alpine 的 x-for 在那里
         不生效（实测症状：path 被当成普通节点直接渲染，永远 1 条、开关无反应）。
         所以这里在 DOM 更新后自己往 <g> 里塞 path。 */
      this.$nextTick(() => {
        this.schedGanttPaintLinks();
        /* 画完立刻量一次容器：首帧密度用的是兜底宽度（availW 还没量过），
           量到真宽后必须重算才是"铺满"的。fitPass 封顶防止抖动。 */
        this.schedGanttFitBox();
        this.schedGanttObserve();
      });
      /* 首帧耗时用**双 rAF** 量：第一次 rAF 是"样式算完"、第二次才是
         "这一帧画上屏"。只量同步部分会把 DOM 提交与绘制漏掉，
         报出来的数字好看但没意义（性能必须实测，且量的是用户感受到的那一段）。 */
      const finish = () => {
        const t1 = (window.performance && performance.now) ? performance.now() : 0;
        g.renderMs = Math.round((t1 - t0) * 10) / 10;
        const host = document.getElementById("schedGantt");
        if (host) {
          host.dataset.renderMs = String(g.renderMs);
          host.dataset.bars = String(g.rendered);
          /* 把"这一版是怎么算出来的"钉在 DOM 上：密度、跨度、填充率、行高、夹取端。
             这样验收脚本与以后查 bug 的人**不用去猜 Alpine 的内部结构**
             （_x_dataStack 是私有字段，版本一换就读不到），
             量到的数字也就成了可复查的事实。 */
          try {
            /* 证据必须自带**测量时刻**：状态类结论（填充率 100% / 服务已关 /
               断言已绿 / 缺陷已修）只能由"发布结论同一轮"的测量证明 ——
               上一轮的测量只证明了上一刻。一份没有时刻的快照，到了下一个人
               手里就会被当成常量用（今晚三个 md5 与那个 55.9% 都是这个形状）。 */
            const sgNow = new Date();
            const sgP2 = (n) => String(n).padStart(2, "0");
            const sgOff = -sgNow.getTimezoneOffset();
            const sgAt = sgNow.getFullYear() + "-" + sgP2(sgNow.getMonth() + 1) + "-" +
              sgP2(sgNow.getDate()) + "T" + sgP2(sgNow.getHours()) + ":" +
              sgP2(sgNow.getMinutes()) + ":" + sgP2(sgNow.getSeconds()) + "." +
              String(sgNow.getMilliseconds()).padStart(3, "0") +
              (sgOff >= 0 ? "+" : "-") + sgP2(Math.floor(Math.abs(sgOff) / 60)) + ":" +
              sgP2(Math.abs(sgOff) % 60);
            host.dataset.sgMeta = JSON.stringify({
              /* at = 这次渲染发生的本地时刻（带时区偏移），只用于回答
                 "这个数是哪一刻量的"，不参与任何几何计算。 */
              at: sgAt,
              /* runId / source 必须一起报：填充率这类几何指标是**某一条排产**
                 的跨度算出来的，脱离 run 的百分比没有意义（换一条记录跨度就变，
                 同一视口的填充率却仍是 100% —— 分子分母同时变，看着没变）。 */
              runId: g.runId || "",
              source: g.source || "",
              zoom: model.zoom,
              pxPerMin: Math.round(model.pxPerMin * 10000) / 10000,
              width: Math.round(model.width),
              /* 两个跨度都报：真实跨度 vs 轴上实际表示的跨度。
                 两者只在"真实跨度 < 1 小时"时不等，而那个不等正是
                 SPAN_FLOOR_MIN（分母保护）存在的理由 —— 只报一个数的话，
                 "轴被拉长了"这件事在数据里查不出来，只能看截图猜。 */
              spanMin: model.fit ? model.fit.spanMin
                                 : Math.round((model.t1 - model.t0) / 60000),
              axisSpanMin: model.axisSpanMin,
              rowH: model.rowH,
              axisH: model.axisH,
              gutter: model.gutter,
              height: Math.round(model.height),
              lanes: model.stats ? model.stats.lanes : 0,
              ops: model.stats ? model.stats.ops : 0,
              availW: g.availW, availH: g.availH,
              fit: model.fit ? {
                spanMin: model.fit.spanMin, axisSpanMin: model.fit.axisSpanMin,
                pxPerMin: model.fit.pxPerMin,
                clamped: model.fit.clamped, fillRatio: model.fit.fillRatio,
                availableW: model.fit.availableW,
              } : null,
            });
          } catch (e) { /* JSON 失败不影响画图 */ }
        }
      };
      if (window.requestAnimationFrame) {
        requestAnimationFrame(() => requestAnimationFrame(finish));
      } else { finish(); }
    },

    /* ---------- 纵向：一行该多高（把可用高度分给泳道） ----------
       输入是第一遍算出来的 model（行数只取决于子行堆叠，与 rowH 无关，
       所以用 40px 的行高先算一遍拿行数，再决定要不要加高重算）。 */
    schedGanttBestRowH(model) {
      const g = this.scheduling.gantt;
      if (!model || !model.lanes || !model.lanes.length) return SG_ROW_H_MIN;
      if (!g.availH) return SG_ROW_H_MIN;          /* 还没量到高，先按最小值 */
      let rows = 0;
      for (let i = 0; i < model.lanes.length; i++) rows += model.lanes[i].rows || 1;
      if (!rows) return SG_ROW_H_MIN;
      const space = g.availH - model.axisH;
      const fit = Math.floor(space / rows);
      if (!isFinite(fit) || fit <= SG_ROW_H_MIN) return SG_ROW_H_MIN;
      return Math.min(SG_ROW_H_MAX, fit);
    },

    /* ---------- 量容器（fit 档的密度、纵向的可用高度都从这儿来） ----------
       为什么必须量：轨道宽 = 跨度 × 密度，而密度 = 可用宽 / 跨度。
       可用宽只有 DOM 知道 —— 写死 800px 就是"图只占 60% 宽"那个 bug 的来源。
       返回 true 表示"可用宽或可用高变了，需要重算一次"。 */
    schedGanttMeasure() {
      const g = this.scheduling.gantt;
      const el = this.$refs && this.$refs.sgScroll;
      if (!el || !el.getBoundingClientRect) return false;
      const rect = el.getBoundingClientRect();
      if (!rect.width || !rect.height) return false;   /* 面板隐藏 / 还没布局 */
      let changed = false;
      /* 可用高 = 窗口下沿 - 容器上边 - 容器之后的固定高度 - 页面底部留白 - 呼吸。
         三段都要**量**，一个都不能拍：
           ① tailInside：面板内、滚动容器之后的固定内容（实测是那行 hint，30px）。
              不扣它，容器就多长 30px，面板正好顶出页面。
           ② padSum：从本容器一路到 <html> 的所有祖先的 padding-bottom 之和
              （实测 .content 有 60px）。这里必须**求和**，不能"取第一个贴底的祖先"：
              第一个贴底的往往是紧邻的布局 wrapper（它的 padding 是 0），
              量出来就是 0 —— 这个坑让 30 条泳道那一轮把整页顶出去过 59px。
           ③ SG_BOTTOM_GAP：给眼睛留的呼吸。
         为什么不用"整页 scrollHeight - 容器下边"：页面不需要滚的时候
         document.scrollHeight 就等于窗口高，那个差值量到的是"还剩多少空白"，
         拿它当留白会让容器越算越矮（自激）。 */
      const panelEl = el.closest(".panel") || el.parentElement;
      const tailInside = panelEl
        ? Math.max(0, Math.round(panelEl.getBoundingClientRect().bottom - rect.bottom))
        : 0;
      let padSum = 0;
      let anc = el.parentElement;
      while (anc && anc !== document.documentElement) {
        padSum += parseFloat(window.getComputedStyle(anc).paddingBottom) || 0;
        anc = anc.parentElement;
      }
      const availH = Math.max(SG_MIN_H, Math.round(
        window.innerHeight - rect.top - tailInside - padSum - SG_BOTTOM_GAP));
      if (Math.abs(availH - g.availH) >= 1) { g.availH = availH; changed = true; }
      const gutter = (g.model && g.model.gutter) || 176;
      /* clientWidth 已扣掉纵向滚动条与边框。再减 1px：避免"轨道比可用宽多
         0.4px"这种舍入误差顶出一条横向滚动条 —— 那会让用户以为图还是宽的。 */
      const availW = Math.max(120, Math.round(el.clientWidth - gutter - 1));
      if (Math.abs(availW - g.availW) >= 1) { g.availW = availW; changed = true; }
      return changed;
    },

    /* 量到变化就重算。fitPass 封顶 3 轮：
       "改高度 → 出纵向滚动条 → 可用宽少 10px → 重算 → 高度又变"这种链式反应
       必须在第 3 轮停住，否则主线程会被自己的重排拖住。 */
    schedGanttFitBox() {
      const g = this.scheduling.gantt;
      if (!g.model || g.fitPass >= 3) return;
      if (!this.schedGanttMeasure()) return;
      g.fitPass += 1;
      this.schedGanttRender();
    },

    /* 窗口/侧栏变化时重新量（ResizeObserver 挂在滚动容器上：
       它的宽由父级决定，所以窗口缩放、左侧导航收起都会触发）。 */
    schedGanttObserve() {
      const g = this.scheduling.gantt;
      const el = this.$refs && this.$refs.sgScroll;
      if (!el || typeof ResizeObserver === "undefined") return;
      if (g.ro && g.roEl === el) return;            /* 同一个容器不重复挂 */
      if (g.ro) { try { g.ro.disconnect(); } catch (e) { /* 忽略 */ } }
      g.ro = new ResizeObserver(() => {
        g.fitPass = 0;      /* 真·尺寸变化：给足重算轮次 */
        this.schedGanttFitBox();
      });
      g.ro.observe(el);
      g.roEl = el;
    },

    /* 把依赖线画进 SVG（DOM API，不用 x-for —— 原因见模板里的注释）。
       为什么放在 DOM 更新之后：path 的坐标来自 model，而 <g> 本身是 Alpine
       条件渲染出来的（切到列表视角时整个面板不在 DOM 里），
       早一步执行会拿不到 x-ref。 */
    schedGanttPaintLinks() {
      const g = this.scheduling.gantt;
      /* x-ref 在某些浏览器里对 SVG 子节点不生效，加一条 DOM 兜底查询：
         拿不到 <g> 就静默不画线（图还能看），绝不抛错把整块渲染中断。 */
      const group = (this.$refs && this.$refs.sgLinksGroup)
        || document.querySelector("#schedGantt .sg-links g");
      if (!group) return;
      const NS = "http://www.w3.org/2000/svg";
      while (group.firstChild) group.removeChild(group.firstChild);
      if (!g.showLinks || !g.model) return;
      const links = g.model.links || [];
      for (let i = 0; i < links.length; i++) {
        const lk = links[i];
        const p = document.createElementNS(NS, "path");
        p.setAttribute("d", lk.d);
        p.setAttribute("class", "sg-link" + (lk.bad ? " is-bad" : ""));
        p.setAttribute("marker-end", "url(#sgArrow)");
        p.setAttribute("data-testid", "sg-link");
        if (lk.bad) p.setAttribute("data-bad", "1");
        group.appendChild(p);
      }
    },

    schedGanttZoom(level) {
      const g = this.scheduling.gantt;
      const z = (level === "fit" || level === "hour" || level === "day"
                 || level === "week") ? level : "fit";
      if (g.zoom === z) return;
      g.zoom = z;
      g.fitPass = 0;      /* 换档后重新给 3 轮"量→重算"机会（fit 档要用） */
      if (g.model || g.detail) this.schedGanttRender();
    },

    /* Ctrl + 滚轮切档：滚轮向上放大（更细），向下缩小（更粗）。
       普通滚轮**不拦截** —— 甘特图首先是可滚的，抢走滚轮等于不能滚。
       在 fit 档上滚轮 = "我想手动要更细/更粗"，所以直接跳到相邻的手动档
       （向上 → hour，向下 → week），而不是被 indexOf(-1) 算成 week。 */
    schedGanttWheel(ev) {
      if (!ev || !ev.ctrlKey) return;
      const order = ["week", "day", "hour"];
      const g = this.scheduling.gantt;
      const i = order.indexOf(g.zoom);
      const next = i < 0 ? (ev.deltaY < 0 ? order.length - 1 : 0)
                 : (ev.deltaY < 0 ? Math.min(order.length - 1, i + 1)
                                  : Math.max(0, i - 1));
      if (next !== i) this.schedGanttZoom(order[next]);
    },

    /* ---------- 柱子悬停 / 聚焦提示 ----------
       同一个函数服务鼠标与键盘：触摸屏没有 hover，柱子必须能聚焦（tabindex=0），
       聚焦与悬停给**同一份**信息，否则触摸屏等于没有 tooltip。 */
    schedGanttTipOn(op, ev) {
      const g = this.scheduling.gantt;
      let x = 0, y = 0;
      const el = ev && ev.currentTarget;
      const isPointer = ev && (ev.type === "mouseenter" || ev.type === "mousemove") &&
                        typeof ev.clientX === "number";
      if (isPointer) {
        x = ev.clientX + 14; y = ev.clientY + 14;
      } else if (el && el.getBoundingClientRect) {
        const r = el.getBoundingClientRect();
        x = r.left + 12; y = r.bottom + 8;
      }
      const vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
      x = Math.max(8, Math.min(x, vw - 320));
      y = Math.max(8, Math.min(y, vh - 200));
      g.tip = { show: true, x, y, op };
    },
    schedGanttTipOff() { this.scheduling.gantt.tip = { show: false, x: 0, y: 0, op: null }; },

    /* 数据太薄时的"说真话"提示（1 张工单 / 1~2 道工序）。
       行业现实：跑一次单工单排产只有 1~4 根柱子，用户第一反应是"图坏了"。
       阈值定在「1 张工单」或「≤2 道工序」：再往上（比如 2 张单 4 道工序）
       已经是一张能看出机台占用的图，还弹提示就成了噪音。 */
    schedGanttThinHint() {
      const g = this.scheduling.gantt;
      const s = g.model && g.model.stats;
      if (!s) return "";
      const bits = [];
      if (s.workorders <= 1) bits.push("本次排产只含 " + s.workorders + " 张工单");
      if (s.ops <= 2) bits.push("共 " + s.ops + " 道工序");
      if (!bits.length) return "";
      return bits.join(" · ") + " —— 柱子少是这次排产的真实范围，不是渲染丢了。"
        + "要看到成规模的甘特图，请点【跑一次排产】按当前策略排全部待排工单。";
    },

    /* 当前记录的摘要行（甘特面板顶部那句"你在看哪一次排产"） */
    schedGanttRunLine() {
      const g = this.scheduling.gantt;
      const r = (g.detail && g.detail.run) || null;
      if (!r) return "";
      const bits = [];
      if (r.id) bits.push("排产 #" + r.id);
      if (r.created_at) bits.push(fmtDT(r.created_at));
      if (r.policy_name) bits.push(r.policy_name);
      if (r.solver_status) bits.push(r.solver_status);
      if (r.solve_ms != null) bits.push(r.solve_ms + "ms");
      if (r.wo_count != null) bits.push(r.wo_count + " 张工单");
      if (r.op_count != null) bits.push(r.op_count + " 道工序");
      if (g.source === "run") bits.push("（刚排的结果，未落库）");
      return bits.join(" · ");
    },

    /* ---------- 模板用的小 getter ---------- */
    get schedGanttCanvasStyle() {
      const m = this.scheduling.gantt.model;
      if (!m) return "";
      return "--sg-head-w:" + Math.round(m.gutter) + "px;"
        + " --sg-track-w:" + Math.round(m.width) + "px;"
        + " --sg-step:" + Math.round(m.stepMs / 60000 * m.pxPerMin * 100) / 100 + "px;"
        + " width:" + Math.round(m.gutter + m.width) + "px;";
    },
    get schedGanttLinkStyle() {
      const m = this.scheduling.gantt.model;
      if (!m) return "";
      return "left:" + Math.round(m.gutter) + "px; top:" + Math.round(m.axisH) + "px;"
        + " width:" + Math.round(m.width) + "px; height:" + Math.round(m.height) + "px;";
    },
    /* 纵向可用高写到 CSS 变量上（.sg-scroll 的 max-height）。
       没量到之前返回空串，CSS 兜底 70vh —— 不会出现"高度 0 的图"。 */
    get schedGanttScrollStyle() {
      const h = this.scheduling.gantt.availH;
      return h > 0 ? "--sg-avail-h:" + Math.round(h) + "px;" : "";
    },
    /* ---------- 排产页待排工单的选择（单选/多选/全选） ---------- */
    schedSelHas(id) { return !!(this.scheduling.sel || {})[String(id)]; },
    schedSelToggle(id) {
      const k = String(id);
      const sel = Object.assign({}, this.scheduling.sel || {});
      if (sel[k]) delete sel[k]; else sel[k] = true;
      this.scheduling.sel = sel;
    },
    schedSelIdList() {
      return Object.keys(this.scheduling.sel || {}).map(Number).filter((n) => n > 0);
    },
    /* 全选本页 / 再点清空。口径与通用列表一致：**只选当前页**，
       因为"待排工单"这一屏本来就是"当前这一批要处理的活"。 */
    schedSelAllOn() {
      const rows = (this.scheduling.readiness || {}).workorders || [];
      return rows.length > 0 && rows.every((w) => this.schedSelHas(w.id));
    },
    schedSelIndet() {
      const rows = (this.scheduling.readiness || {}).workorders || [];
      const n = rows.filter((w) => this.schedSelHas(w.id)).length;
      return n > 0 && n < rows.length;
    },
    schedSelToggleAll() {
      const rows = (this.scheduling.readiness || {}).workorders || [];
      const sel = {};
      if (!this.schedSelAllOn()) rows.forEach((w) => { sel[String(w.id)] = true; });
      this.scheduling.sel = sel;
    },
    schedSelCount() { return this.schedSelIdList().length; },
    schedSelClear() { this.scheduling.sel = {}; },
    /* ---------- 排产弹窗：缩放 + 拖动（2026-10-19） ----------
       为什么缩放写 width/height 而不是 transform: scale ——
       scale 会把文字一起放大，12px 的表格文字在 1.4 倍下变成 17px，
       看着像另一个产品的界面；用户要的是"看到更多行"，不是"字更大"。
       移动用 transform: translate 而不是改 left/top ——
       弹窗是 `margin: 6vh auto 0` 的居中布局，改 left/top 要先把它变成
       absolute，会连带丢掉居中、还得自己算初始坐标；translate 是纯视觉偏移，
       不加任何定位约束就能动，复位时把它清零即可。 */
    get schedDlgStyle() {
      const d = this.schedDlg;
      const s = [];
      /* min-width 必须自己管，不能在 CSS 里写死：CSS 的 min-width 会
         **压过**行内 width —— 想缩到 700px 的人会发现拉不动，而且没报错。
         所以未拖过时给 820px 的内容底线（结果表 7 列），
         一旦用户拖过就完全交给行内像素值，下限由 schedDragMove 的 clamp 保证。 */
      if (d.w) {
        s.push("min-width:0");
        s.push("width:" + d.w + "px");
        s.push("max-width:none");
      } else {
        s.push("min-width:820px");
        s.push("max-width:min(1100px,94vw)");
      }
      if (d.h) { s.push("height:" + d.h + "px"); s.push("max-height:none"); }
      if (d.x || d.y) s.push("transform:translate(" + d.x + "px," + d.y + "px)");
      return s.join(";");
    },
    /* kind: "move"（拖标题栏）/ "resize"（拖右下角手柄） */
    schedDragStart(ev, kind) {
      if (!ev) return;
      if (ev.preventDefault) ev.preventDefault();
      const d = this.schedDlg;
      const el = ev.currentTarget;
      const box = (el && el.closest) ? el.closest(".modal-box") : null;
      const rect = (box && box.getBoundingClientRect) ? box.getBoundingClientRect() : null;
      this._schedDrag = {
        kind: kind === "resize" ? "resize" : "move",
        startX: typeof ev.clientX === "number" ? ev.clientX : 0,
        startY: typeof ev.clientY === "number" ? ev.clientY : 0,
        startW: Math.round((rect && rect.width) || d.w || SCHED_MIN_W),
        startH: Math.round((rect && rect.height) || d.h || SCHED_MIN_H),
        startTx: d.x || 0,
        startTy: d.y || 0,
      };
      const mv = (e) => this.schedDragMove(e);
      const up = () => this.schedDragEnd();
      this._schedDrag.mv = mv; this._schedDrag.up = up;
      try {
        window.addEventListener("mousemove", mv);
        window.addEventListener("mouseup", up);
      } catch (e) { /* 忽略 */ }
    },
    schedDragMove(ev) {
      const g = this._schedDrag;
      if (!g) return;
      if (ev && ev.preventDefault) ev.preventDefault();
      const d = this.schedDlg;
      const x = (ev && typeof ev.clientX === "number") ? ev.clientX : g.startX;
      const y = (ev && typeof ev.clientY === "number") ? ev.clientY : g.startY;
      const dx = x - g.startX;
      const dy = y - g.startY;
      if (g.kind === "resize") {
        d.w = clampNum(Math.round(g.startW + dx), SCHED_MIN_W,
                       Math.round(vw() * 0.96));
        d.h = clampNum(Math.round(g.startH + dy), SCHED_MIN_H,
                       Math.round(vh() * 0.92));
        return;
      }
      /* 移动的边界：允许挪出屏幕一点（方便往边上看底下的列表），
         但**标题栏必须留在屏幕里** —— 标题栏拖丢了就再也抓不回来，
         是最难自救的状态（和表单弹窗缩放的边界是同一个道理）。 */
      const maxX = Math.round(vw() * 0.4);
      const maxY = Math.round(vh() * 0.4);
      d.x = clampNum(Math.round(g.startTx + dx), -maxX, maxX);
      d.y = clampNum(Math.round(g.startTy + dy), -maxY, maxY);
    },
    schedDragEnd() {
      const g = this._schedDrag;
      if (g) {
        try {
          window.removeEventListener("mousemove", g.mv);
          window.removeEventListener("mouseup", g.up);
        } catch (e) { /* 忽略 */ }
      }
      this._schedDrag = null;
      const d = this.schedDlg;
      if (d.w) lsSet(SCHED_W_KEY, String(d.w));
      if (d.h) lsSet(SCHED_H_KEY, String(d.h));
      lsSet(SCHED_X_KEY, String(d.x || 0));
      lsSet(SCHED_Y_KEY, String(d.y || 0));
    },
    schedResetSize() {
      const d = this.schedDlg;
      d.w = 0; d.h = 0; d.x = 0; d.y = 0;
      lsDel(SCHED_W_KEY); lsDel(SCHED_H_KEY);
      lsDel(SCHED_X_KEY); lsDel(SCHED_Y_KEY);
    },
    /* ---------- 待排工单：「缺什么」→「去哪补」（2026-10-19）----------
       用户要求"排产待补充的信息，也可以超链接过去指定页面编辑补充"。
       目标页与定位单号都由后端给（readiness.workorders[].fix_page / fix_no），
       前端只负责翻译成一句人话 —— 为什么不在这里 if/else 自己判：
       "标准工时在工艺路线的工序上、交期在销售订单上"这是数据模型的知识，
       把它复制到前端，等于让同一件事有两份判据，迟早对不上。 */
    schedFixText(row) {
      const m = {
        routes: "去补工时",        /* 标准工时 / 节拍挂在 ProcessStep 上 */
        workorders: "去选路线",     /* 工单没挂工艺路线，只能在工单上改 */
        orders: "去补交期",         /* 交期是销售订单的属性，工单只是继承 */
        machines: "去维护机台",     /* 没有可用机台：状态要改回运行/待机 */
      };
      return m[(row && row.fix_page) || ""] || "去补充";
    },
    /* 带着单号跳过去：命中就高亮定位（见 applyDeepLink），
       没命中会静默退回原列表 —— 不会把用户留在"搜了个不存在的单号"的空页。 */
    async schedFixGo(row) {
      if (!row || !row.fix_page) return;
      await this.goNo(row.fix_page, row.fix_no || "");
    },
  };
}
