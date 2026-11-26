/* =====================================================================
   追溯组件部件 —— 从 app.js 搬出的第五个业务域
   =====================================================================

   含：追溯抽屉宽度拖拽、追溯列表与时间轴、抽屉打开关闭。

   约定与其它 app-*.js 相同：导出函数返回对象，由 mesApp() 用
   mergeComponentParts 合并。
   ===================================================================== */

function mesAppTrace() {
  return {
    /* ---------- 追溯抽屉宽度（拖左边缘） ---------- */
    get traceStyle() {
      /* 0 = 不写内联宽度，交给 CSS 的 clamp(880px, 86vw, 1520px) */
      return this.traceW ? "width:" + this.traceW + "px" : "";
    },
    traceDragStart(ev) {
      if (!ev) return;
      if (ev.preventDefault) ev.preventDefault();
      const box = ev && ev.currentTarget && ev.currentTarget.parentElement;
      const rect = (box && box.getBoundingClientRect) ? box.getBoundingClientRect() : null;
      const startW = (rect && rect.width) || this.traceW || Math.min(vw() * 0.86, 1520);
      this._traceDrag = {
        startX: typeof ev.clientX === "number" ? ev.clientX : 0,
        startW: Math.round(startW),
      };
      const mv = (e) => this.traceDragMove(e);
      const up = () => this.traceDragEnd();
      this._traceDrag.mv = mv; this._traceDrag.up = up;
      try {
        window.addEventListener("mousemove", mv);
        window.addEventListener("mouseup", up);
      } catch (e) { /* 忽略 */ }
    },
    /* 拖的是左边缘：鼠标往左（dx < 0）-> 面板变宽，所以是 startW - dx */
    traceDragMove(ev) {
      const d = this._traceDrag;
      if (!d) return 0;
      if (ev && ev.preventDefault) ev.preventDefault();
      const x = (ev && typeof ev.clientX === "number") ? ev.clientX : d.startX;
      this.traceW = clampNum(Math.round(d.startW - (x - d.startX)),
                             TRACE_MIN_W, vw() - 8);
      return this.traceW;
    },
    traceDragEnd() {
      const d = this._traceDrag;
      if (d) {
        try {
          window.removeEventListener("mousemove", d.mv);
          window.removeEventListener("mouseup", d.up);
        } catch (e) { /* 忽略 */ }
      }
      this._traceDrag = null;
      if (this.traceW) lsSet(TRACE_W_KEY, String(this.traceW));
    },
    traceResetW() { this.traceW = 0; lsDel(TRACE_W_KEY); },
    /* 抽屉里的 stage 列：按实际数据裁剪过的定义 */
    traceCols(stage) {
      return traceRowCols(stage.key, stage.items);
    },
    /* 抽屉里 summary 是任意 key 的键值对（"客户"/"产品"/"订单数量"），
       统一渲染成 <label>: <value> 两列网格 */
    traceSummary() {
      const s = (this.trace.data && this.trace.data.summary) || null;
      if (!s) return [];
      return Object.keys(s).map((k) => ({ k: k, v: s[k] }));
    },
    get traceStages() {
      return (this.trace.data && this.trace.data.stages) || [];
    },
    /* 空 stage 也要占位：用户要能看到"这一步还没发生"，
       隐藏掉会让人以为系统没做这一步。 */
    stageEmpty(stage) {
      return !(stage.items && stage.items.length);
    },
    /* 追溯接口的订单/工单数量位于 summary；若顶层提供数值则优先使用。
       其他类型只读取已有字段，不猜测计划和完成数量。 */
    traceProgress() {
      const d = this.trace && this.trace.data;
      if (!d) return null;
      const spec = {
        sales_order: { planProp: "total_qty", doneProp: "delivered_qty", doneLabel: "已交付" },
        work_order: { planProp: "plan_qty", doneProp: "finished_qty", doneLabel: "已完工" },
        dispatch: { planProp: "plan_qty", doneProp: "done_qty", doneLabel: "已完成" },
      }[d.doc_type];
      if (!spec) return null;
      const labels = {
        sales_order: ["订单数量", "已交付"],
        work_order: ["计划数量", "已完工"],
      }[d.doc_type];
      const summary = d.summary || {};
      const values = Object.assign({}, d);
      if (labels) {
        if (values[spec.planProp] == null) values[spec.planProp] = summary[labels[0]];
        if (values[spec.doneProp] == null) values[spec.doneProp] = summary[labels[1]];
      }
      return this.dialogProgress(values, { progress: {
        planProp: spec.planProp, doneProp: spec.doneProp,
        pctProp: "progress_pct", doneLabel: spec.doneLabel } });
    },
  };
}
