/* =====================================================================
   AI 助手域部件（2026-11-21，P0）
   =====================================================================

   含两块，对应方案里的「1 + N」入口：
     · 顶栏 AI 助手抽屉 —— 跨模块自然语言查数（A1）
     · 质检录入弹窗里的「AI 建议不良代码」就地按钮（A2）

   为什么单独一个 app-ai.js（而不是塞进 app.js）：
     app.js 已经 14000+ 行，项目约定明确写着"新代码不要再往 mesAppCore 里塞"。
     独立域文件可单独回滚 —— 万一 AI 功能出问题，删一行 mesApp() 里的合并即可，
     不用在几万行里找改动。和 app-sched.js / app-wo.js 是同一套组织方式。

   ⚠ 与 Alpine 的边界：这里只放"状态 + 方法"，DOM 结构在 base.html。
   不在 JS 里拼 input/textarea —— 全站 autocomplete 守卫（smoke 第66节）
   扫的是模板与 createElement，拼字符串容易漏声明。
   ===================================================================== */

function mesAppAi() {
  return {
    /* ---------- A1 顶栏查数抽屉 ---------- */
    aiDrawer: { open: false, busy: false, question: "", result: null, err: "" },

    openAiDrawer() {
      this.aiDrawer.open = true;
      this.aiDrawer.err = "";
      // 焦点交给输入框：键盘用户按 Enter 打开后可以直接打字，不用再 Tab 一次。
      this.$nextTick(() => {
        const el = document.getElementById("ai-question");
        if (el && typeof el.focus === "function") el.focus();
      });
    },

    closeAiDrawer() {
      // 关闭时清问题与结果：下次打开是干净的一屏，
      // 不把上一问的答案留在屏幕上让人误以为是这次查的。
      this.aiDrawer.open = false;
      this.aiDrawer.question = "";
      this.aiDrawer.result = null;
      this.aiDrawer.err = "";
    },

    async askAi() {
      const d = this.aiDrawer;
      if (d.busy) return;
      const q = String(d.question || "").trim();
      if (!q) { d.err = "请先输入要查的内容"; return; }
      if (q.length > 500) { d.err = "问题最多 500 字"; return; }
      d.busy = true; d.err = ""; d.result = null;
      try {
        const res = await API.post(B + "/open/ai-assist/query/", {
          question: q,
          // 幂等键：手抖连点不会重复调用模型（后端 run_call 同款语义）
          request_id: idemKey("aiq-" + q),
        });
        d.result = res;
      } catch (e) {
        // 失败只影响 AI 面板，不碰列表页 —— 这就是方案的"失败降级"。
        d.err = (e && e.message) ? e.message : "查询失败，请稍后重试";
      } finally {
        d.busy = false;
      }
    },

    /* ---------- A2 质检就地建议 ---------- */
    aiQc: { busy: false, code: "", reason: "", candidates: [] },

    resetAiQc() {
      this.aiQc = { busy: false, code: "", reason: "", candidates: [] };
    },

    async suggestDefectCode() {
      const dlg = this.dlg;
      if (!dlg || this.aiQc.busy) return;
      const desc = String((dlg.values && dlg.values.defect_desc) || "").trim();
      if (!desc) {
        this.aiQc.code = "";
        this.aiQc.reason = "请先填写不良描述";
        return;
      }
      this.aiQc.busy = true;
      this.aiQc.code = "";
      this.aiQc.reason = "";
      try {
        const res = await API.post(B + "/open/ai-assist/qc-defect/", {
          description: desc,
          request_id: idemKey("qc-" + desc),
        });
        this.aiQc.code = res.code || "";
        this.aiQc.reason = res.reason || "";
        this.aiQc.candidates = res.candidates || [];
      } catch (e) {
        this.aiQc.code = "";
        this.aiQc.reason = (e && e.message) ? e.message : "建议暂不可用，请手动填写";
      } finally {
        this.aiQc.busy = false;
      }
    },

    /* 采纳才写入 defect_code —— AI 永远不自动改业务字段。
       为什么强调这一句：质检记录是质量事故的凭证，自动落库等于
       "模型说了算"，出了错没人能说清是模型错还是质检员确认过。 */
    adoptDefectCode() {
      if (!this.aiQc.code || !this.dlg) return;
      this.dlg.values.defect_code = this.aiQc.code;
      this.aiQc.reason = "已采纳，保存前可以再改";
      this.aiQc.code = "";
    },
  };
}
