/* =====================================================================
   仓储（wms）组件部件 —— 从 app.js 搬出的第四个业务域
   =====================================================================

   含：派工单订单页（wmsOrdersSearchInput / wmsOrdersSearchNow /
       loadWmsOrders / wmsOrdersPageCount / gotoWmsOrdersPage）、
       订单类型与 URL hash 同步（setWmsOrderType / wmsOrderHash /
       writeWmsOrderTypeHash / syncWmsOrderTypeFromHash）、
       订单流与物料（wmsOrderFlow / wmsTypeCls / wmsOrderMaterials）。

   约定与 app-sched/app-bom/app-org 相同：导出函数返回对象，
   由 mesApp() 用 mergeComponentParts 合并。
   ===================================================================== */

function mesAppWms() {
  return {
    /* 输入即搜（300ms 防抖）。为什么不复用 onSearchInput()：
       那一个从 PAGES 配置里读 searchDebounce、并调 loadList()；
       这一页既没有 cfg.endpoint，加载器也是 loadWmsOrders —— 复用会打到错的地方。
       防抖值同样取 300ms（理由见 onSearchInput 的注释：中文输入法一次拼写 2~3 字符）。 */
    wmsOrdersSearchInput() {
      if (this._wmsSearchT) clearTimeout(this._wmsSearchT);
      ++this._wmsOrdersSeq;
      this.wmsOrders.loading = true;
      this._wmsSearchT = setTimeout(() => {
        this._wmsSearchT = null;
        this.wmsOrdersSearchNow();
      }, 300);
    },
    /* 立即搜：点「搜索」/ 回车 / Esc / × 都走这里。
       先清掉待执行的防抖，避免"刚点完按钮，300ms 后又发一次同样的请求"。 */
    wmsOrdersSearchNow() {
      if (this._wmsSearchT) { clearTimeout(this._wmsSearchT); this._wmsSearchT = null; }
      this.wmsOrders.page = 1;
      return this.loadWmsOrders();
    },
    async loadWmsOrders() {
      const st = this.wmsOrders;
      const seq = ++this._wmsOrdersSeq;
      st.loading = true; st.err = "";
      try {
        const p = new URLSearchParams();
        p.set("type", st.type || "all");
        p.set("page", String(st.page || 1));
        if (st.kw) p.set("kw", st.kw);
        if (st.status) p.set("status", st.status);
        const d = await API.get(B + "/wms/orders/?" + p.toString());
        if (seq !== this._wmsOrdersSeq) return;
        st.counts = (d && d.counts) || {};
        st.rows = (d && d.results) || [];
        /* total 用接口的 total（不是 results.length）：分页只有 20 条 */
        st.total = (d && typeof d.total === "number") ? d.total : st.rows.length;
        if (d && Number.isInteger(d.page_size) && d.page_size > 0) st.pageSize = d.page_size;
        if (d && typeof d.page === "number") st.page = d.page;
      } catch (e) {
        if (seq !== this._wmsOrdersSeq) return;
        st.err = this.failMsg(e) || "单据加载失败";
        st.rows = [];
      } finally {
        if (seq === this._wmsOrdersSeq) st.loading = false;
      }
    },
    wmsOrdersPageCount() {
      return Math.max(1, Math.ceil(this.wmsOrders.total / this.wmsOrders.pageSize));
    },
    gotoWmsOrdersPage(page) {
      const target = Math.max(1, Math.min(this.wmsOrdersPageCount(), page));
      if (this.wmsOrders.loading || target === this.wmsOrders.page) return;
      this.wmsOrders.page = target;
      return this.loadWmsOrders();
    },
    /* 分段切换：改 type → 回第 1 页 → 写 hash → 重拉。
       **不动 counts**：计数是全量口径，切类型时若清零，用户会看到数字闪一下变 0。 */
    async setWmsOrderType(t) {
      const type = String(t || "all");
      if (this.wmsOrders.type === type) return;
      this.wmsOrders.type = type;
      this.wmsOrders.page = 1;
      this.writeWmsOrderTypeHash(type);
      await this.loadWmsOrders();
    },
    wmsOrderHash(type) {
      return "#wms_orders" + (type && type !== "all" ? "?type=" + encodeURIComponent(type) : "");
    },
    writeWmsOrderTypeHash(type) {
      const want = this.wmsOrderHash(type);
      try {
        if (location.hash !== want) history.replaceState(null, "", want);
        this._lastHashId = parseHash(want).raw;
      } catch (e) {}
      return want;
    },
    /* 深链：type 只认四种合法值；其它值回退 all **并清参数**（与 #dispatches 同口径） */
    syncWmsOrderTypeFromHash() {
      const h = String(location.hash || "").replace("#", "");
      const q = h.indexOf("?");
      let t = "";
      try { t = q < 0 ? "" : (new URLSearchParams(h.slice(q + 1)).get("type") || ""); }
      catch (e) { t = ""; }
      const ok = ["all", "inbound", "outbound", "transfer"];
      if (t && ok.indexOf(t) < 0) {
        this.toastMsg("URL 里的单据类型「" + t + "」不存在，已回到「全部」", "warn");
        t = "";
        this.writeWmsOrderTypeHash("all");
      }
      this.wmsOrders.type = t || "all";
      return this.wmsOrders.type;
    },
    /* 「来源/去向」合成一列：入库只看to、出库只看from、移库两端都看。
       三种类型的列语义不同，**不能只显示一个字段然后让别人猜**。 */
    wmsOrderFlow(row) {
      if (!row) return "—";
      const from = row.from_warehouse_name || "";
      const to = row.to_warehouse_name || "";
      if (row.order_type === "inbound") return to ? "← " + to : "—";
      if (row.order_type === "outbound") return from ? from + " →" : "—";
      if (row.order_type === "transfer") {
        if (from && to) return from + " → " + to;
        return from ? from + " →" : (to ? "← " + to : "—");
      }
      /* 未知类型：有什么显示什么，不猜方向 */
      return (from && to) ? from + " → " + to : (from || to || "—");
    },
    /* 类型徽标配色：三种单据一眼分开（本项目既定：入库绿 / 出库蓝 / 移库黄） */
    wmsTypeCls(row) {
      const t = row && row.order_type;
      return t === "inbound" ? "ok" : (t === "outbound" ? "info" : (t === "transfer" ? "warn" : "mute"));
    },
    /* 单据级「物料」摘要：一张单可能多行多物料，列表只占一列。
       显示前 2 个 + 等N种 —— 全列出来会把表撑宽（"派工车间"列当初就是
       因为"已派：制布、淋膜、制袋、凹印"太长被换成「派工状态」的）。
       完整明细点开单据看行。 */
    wmsOrderMaterials(o) {
      const arr = (o && o.material_labels) || [];
      if (!arr.length) return "—";
      if (arr.length <= 2) return arr.join("、");
      return arr.slice(0, 2).join("、") + " 等 " + arr.length + " 种";
    },
  };
}
