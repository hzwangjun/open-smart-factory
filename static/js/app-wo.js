/* =====================================================================
   工单组件部件 —— 从 app.js 搬出的第六个业务域
   =====================================================================

   含：工单子表展开（woSubState / isWoExpanded / woSubItems / woSubTotal /
       woSubLoading / woSubErr）、派工数量与文案（woDispatchCount /
       woCountText / woDispatchedQty / woQtyText / woOver）、
       展开与加载（toggleWoExpand / loadWoSub / reloadWoSub）、
       子行派工动作（subDispatchActions / subDispatchAct / postDispatchState /
       doDeleteDispatch）、派工弹窗（openDispatchDlg / openDispatchQty /
       saveDispatchQty）、联动刷新（refreshWoLink）。
   辅助：_subKey（子表行的稳定 key，只被本域使用）。

   约定与其它 app-*.js 相同：导出函数返回对象，由 mesApp() 用
   mergeComponentParts 合并。
   ===================================================================== */

function mesAppWo() {
  return {
    _subKey(row) { return String(row && row.id); },
    woSubState(row) { return this.woSub[this._subKey(row)] || null; },
    isWoExpanded(row) {
      const st = this.woSubState(row);
      return !!(st && st.open);
    },
    woSubItems(row) {
      const st = this.woSubState(row);
      return (st && st.items) || [];
    },
    woSubTotal(row) {
      const st = this.woSubState(row);
      return (st && typeof st.total === "number") ? st.total : 0;
    },
    woSubLoading(row) {
      const st = this.woSubState(row);
      return !!(st && st.loading);
    },
    woSubErr(row) {
      const st = this.woSubState(row);
      return (st && st.err) || "";
    },
    /* 这张工单有几张派工单。
       优先用**列表接口带出来的 dispatch_count**（后端 annotate，一次查询算完
       20 行）；只有该字段缺失（老接口 / 降级 / 桩数据）时，才看预取表
       dispatchCounts。null = 确实还不知道（不显示"派工 ? 张"这种占位）。 */
    woDispatchCount(row) {
      if (row && typeof row.dispatch_count === "number") return row.dispatch_count;
      const n = this.dispatchCounts[this._subKey(row)];
      return (typeof n === "number") ? n : null;
    },
    /* 行首 twisty 的**文字**（只给读屏和 tooltip，视觉上没有文案）。
       对齐 unfold 的 changelist：一个线框小三角就够了，用户一看就懂 ——
       用户原话「这个用户很好理解，不需要文案」。
       但 aria-label 必须有：纯图标按钮如果不给可读名称，
       读屏只会念"按钮"，键盘用户也看不出点下去是展开还是收起。
       数量不进来（「展开派工 · 2 张」会把按钮撑宽）；
       数量另有位置：工单号后面的 woCountText 注脚。 */
    expandActionLabel(row) {
      return this.isWoExpanded(row) ? "收起派工" : "展开派工";
    },
    /* 操作列按钮的文案。expand 已经不在操作列里（改由行首 twisty 承担），
       所以这里就是 a.label —— 保留这层间接是为了模板只认 actLabel 一个入口。 */
    actLabel(a, row) {
      /* label 可以是函数（缺陷 5）：模型资产那 50 个删除按钮必须各说各的
         （"删除画布" / "删除模板" / "删除模型库"），而不是清一色"删除"。
         函数形式只在需要时写，字符串形式全部照旧 —— 其它页不需要改一行。 */
      if (a && typeof a.label === "function") return a.label(row);
      return a && a.label ? a.label : "";
    },
    /* 父行上的"派工几张"：0 张 = 「未派工」（置灰），未知（还没取到）返回空串，
       不显示"派工 ? 张"这种让人猜的占位。 */
    woCountText(row) {
      const n = this.woDispatchCount(row);
      if (n === null) return "";
      /* 2026-10-19 紧凑化：原来是「派工 3 张」，现在是「3 张」。
         为什么改：这个注脚挂在工单号右边，是「工单号」列 236px 的主要成因
         （单号本身约 150px），而这一列宽直接决定底部有没有横向滚动条。
         「派工」两个字省掉不丢信息 —— 它就在「派工状态」列旁边，
         而且悬停有完整说明（模板的 title 写的是"这张工单已拆成 N 张派工单"）。
         0 张保留「未派工」三个字：那是**异常态**（派了才能开工），
         不能缩成一个 0 —— 0 会被读成"没有数据"。 */
      return n === 0 ? "未派工" : n + " 张";
    },

    async toggleWoExpand(row) {
      const key = this._subKey(row);
      const st = this.woSub[key];
      if (st && st.open) {
        /* 收起：保留已取到的数据（再展开时先显示旧数据、后台刷新），
           只把 open 关掉 —— 收起不该触发一次重新请求。 */
        this.woSub[key] = Object.assign({}, st, { open: false, loading: false });
        return;
      }
      await this.loadWoSub(row);
    },

    /* 拉取并展开某张工单的派工单。row 必须至少带 id。 */
    async loadWoSub(row) {
      const key = this._subKey(row);
      const prev = this.woSub[key] || {};
      this.woSub[key] = {
        open: true, loading: true, err: "",
        items: prev.items || [], total: typeof prev.total === "number" ? prev.total : 0,
      };
      try {
        const d = await API.get(B + "/mes/work-orders/" + row.id + "/dispatches/");
        const got = pickList(d);
        /* 请求回来时用户可能已经收起了这一行（甚至连点了别的行）：
           不要再把数据写回去，否则收起状态下会有一份"看不见但已加载"的
           状态，下次展开时新旧数据混在一起。 */
        const cur = this.woSub[key];
        if (!cur || !cur.open) return;
        this.woSub[key] = { open: true, loading: false, err: "",
                            items: got.items, total: got.total };
        this.dispatchCounts[key] = got.total;
      } catch (e) {
        const cur = this.woSub[key];
        if (!cur || !cur.open) return;
        this.woSub[key] = { open: true, loading: false,
                            err: this.failMsg(e) || "派工单加载失败",
                            items: [], total: 0 };
      }
    },
    /* 子行里的「刷新」：这张单可能刚在别处被派工/报工，重拉一次最省事 */
    reloadWoSub(row) { return this.loadWoSub(row); },

    /* ---------- 派工子行：放大 + 可编辑 + 父行联动 ----------
       用户原话：「派工单在详情页面上好像只是张截图啊，需要能直接编辑，
       编辑数据要联动」「派工单需要再拉大一点，太小了」。
       所以子行不再是"只读小表挤在一行"：
         · 列数从 7 增到 10（多出 操作工 / 进度 / 操作），字号与父行同级；
         · 每行直接带 开工 / 暂停 / 恢复 / 完工 / 编辑 / 删除；
         · 编辑走 PAGES.dispatches.form（只含后端白名单字段），
           保存后先就地替换这一行，再**发真实请求**重拉子列表 + 父行。 */

    /* 子行可写的动作：和后端 DispatchListViewSet 的 action 一一对应。
       这里按状态给"能点的"，不搞一堆必 400 的死按钮（状态机的合法转移
       见 mes/models.py 的 _DISPATCH_TRANSITIONS）。 */
    subDispatchActions(d) {
      if (!d) return [];
      const out = [];
      if (d.status === "assigned" && !d.report_block_reason) out.push({ key: "claim", label: "开工" });
      if (d.status === "running") out.push({ key: "pause", label: "暂停" });
      if (d.status === "paused" && !d.report_block_reason) out.push({ key: "resume", label: "恢复" });
      if ((d.status === "running" || d.status === "paused") && !d.report_block_reason) {
        out.push({ key: "finish", label: "完工" });
      }
      if (!this.canWrite) return out.filter((a) => a.readOnlyOk);
      if (d.can_generate_issue === true) out.push({ key: "generate_issue", label: "补生成投料单" });
      /* 改数量：只给"还能改"的状态，且用**白名单**而不是 `!== "done"`。
         黑名单是"默认开放、逐个封堵"：状态枚举一长（cancelled / closed 之类
         一旦加入），新状态会自动落进"可改数量"这一侧，而"已完工不给改"
         那条断言照样绿 —— 因为它只测 done。这和序列化器那边吃过的亏
         是同一个模式（注释见 mes/serializers.py）：默认拒绝，要开就显式列。
         走的是 POST /mes/dispatches/{id}/change-qty/（带防超派校验），
         **不是** PATCH：plan_qty 不在序列化器白名单里，PATCH 会静默无视。 */
      const QTY_EDITABLE = ["assigned", "running", "paused"];
      if (QTY_EDITABLE.includes(d.status)) {
        out.push({ key: "qty", label: "改数量" });
      }
      /* 撤回（2026-10-26 用户口径：撤回=取消，回到「待派工/待分配」）。
         只给能回退的状态；已完工是既成事实，不给这个入口
         —— 给了就是让人点一个必然 400 的按钮。 */
      if (["assigned", "running", "paused"].indexOf(d.status) >= 0) {
        out.push({ key: "withdraw", label: "撤回" });
      }
      /* 二维码：任何状态都能看（贴单/追溯），只读。 */
      out.push({ key: "qr", label: "二维码", readOnlyOk: true });
      if (d.status === "done") out.push({ key: "turnover", label: "周转标签" });
      out.push({ key: "edit", label: "编辑" });
      if (d.status !== "done" && !(Number(d.report_count) > 0)) {
        out.push({ key: "del", label: "删除", last: true });
      }
      return out.filter((a) => !a.last).concat(out.filter((a) => a.last));
    },
    /* 子行动作分发。全部真发请求，且每次成功后都重拉**子列表 + 父行**：
       只改本地 state 的"假联动"会让人以为改成功了 —— 用户明确要求
       「请用真实请求验证，不要只改本地 state 假装联动」。 */
    async subDispatchAct(key, d, parentRow) {
      if (WRITE_ACTIONS.indexOf(key) >= 0 && !this.canWrite) {
        this.toastMsg("当前角色为只读，无法执行写操作", "err");
        return;
      }
      const ep = PAGES.dispatches.endpoint;
      const woId = (parentRow && parentRow.id) || d.work_order;
      try {
        if (key === "generate_issue") {
          const result = await API.post(B + "/mds/issues/generate/", {dispatch_no: d.dispatch_no});
          this.toastMsg(result.message || "投料单已生成", "ok");
          await this.refreshWoLink(woId);
          return;
        }
        if (key === "qr") { this.openQrDialog("dp", d.id, d.dispatch_no || ""); return; }
        if (key === "turnover") { await this.openTurnover(woId, d.id); return; }
        if (key === "edit") { this.openDispatchDlg(d, parentRow); return; }
        if (key === "qty") { this.openDispatchQty(d, parentRow); return; }
        if (key === "del") {
          this.askConfirm({
            title: "删除派工单 · " + (d.dispatch_no || d.id),
            text: "删除后不可恢复。已报工的派工单是产量事实记录，后端会拒绝删除；" +
                  "只想停掉这张单请用「完工」收尾。",
            okText: "确认删除",
            run: () => this.doDeleteDispatch(d, woId),
          });
          return;
        }
        if (key === "withdraw") {
          /* 撤回会**冲销已报工的产量**，必须让人看清后果再点。 */
          const hasReport = Number(d.report_count || d.done_qty || 0) > 0;
          this.askConfirm({
            title: "撤回派工单 · " + (d.dispatch_no || d.id),
            text: "撤回后这张派工单回到「待派工」，机台清空，重新排产时会被重新分配。"
                  + (hasReport
                     ? "已报工的 " + (d.done_qty || "相关") + " 产量会被**冲销**"
                       + "（报工记录保留并标记为已冲销，工单产量同步退回）。"
                     : "这张单还没有报工，撤回不影响产量。")
                  + "已完工或已入库的派工单不能撤回。",
            okText: "确认撤回",
            run: () => this.postDispatchState("withdraw", d, woId),
          });
          return;
        }
        if (key === "finish") {
          this.askConfirm({
            title: "完工 · " + (d.dispatch_no || d.id),
            text: finishConfirmText(d),
            okText: "确认完工",
            run: () => this.postDispatchState(key, d, woId),
          });
          return;
        }
        await this.postDispatchState(key, d, woId);
      } catch (e) {
        const msg = this.failMsg(e) || "操作失败";
        if (this.isBusinessReject(e)) {
          /* 业务规则拒绝：**不写 listError**（那条横幅带「重试」按钮）。
             重试一百次结果一样 —— 给按钮会引导用户做无效操作，
             然后他会认为系统坏了。把后端原话讲清楚就够了。 */
          this.listError = "";
          this.toastMsg(msg, "err");
          return;
        }
        this.listError = msg;
      }
    },
    async postDispatchState(key, d, woId) {
      try {
        let result;
        if (key === "claim") {
          result = await API.post(PAGES.dispatches.endpoint + d.id + "/claim/",
                         { operator_name: this.me.display_name
                                          || this.me.username || "" },
                         { idem: idemKey("dclaim-" + d.id) });
        } else {
          await API.post(PAGES.dispatches.endpoint + d.id + "/" + key + "/",
                         { reason: "" },
                         { idem: idemKey("d-" + key + "-" + d.id) });
        }
        if (result && result.issue_warning) this.setNotice(result.issue_warning, "warn");
        else this.toastMsg("操作成功", "ok");
        await this.refreshWoLink(woId);
      } catch (e) {
        this.listError = this.failMsg(e) || "操作失败";
      }
    },
    async doDeleteDispatch(d, woId) {
      try {
        await API.del(PAGES.dispatches.endpoint + d.id + "/",
                      { idem: idemKey("ddel-" + d.id) });
        this.toastMsg("已删除", "ok");
        await this.refreshWoLink(woId);
      } catch (e) {
        this.listError = this.failMsg(e) || "删除失败";
      }
    },

    /* 打开派工单编辑弹窗。
       两个必须单独处理的点：
         1) **提交地址不是当前页**：this.cfg 是「生产工单」页，
            endpoint 会是 /mes/work-orders/ —— 直接复用 saveForm 会把
            PATCH 打到工单上。所以把目标 endpoint 塞进 dlg.ep，
            saveForm 优先用它。
         2) 保存后**不能 loadList 整页刷**，否则展开态/滚动位置会跳。
            改成 skipReload + afterSave：就地替换子行对象，再发两个真实请求
            （子列表 + 父行详情）对齐后端口径。 */
    async openDispatchDlg(d, parentRow) {
      const cfg = PAGES.dispatches;
      this.openDlg("form", "编辑派工单 " + (d.dispatch_no || ""),
                   cfg.editForm, d, d, "");
      this.dlg.ep = cfg.endpoint;
      this.dlg.skipReload = true;
      this.dlg.afterSave = () => this.refreshWoLink(
        (parentRow && parentRow.id) || d.work_order, d);
      const plan = Number((parentRow && parentRow.plan_qty) || 0);
      const dispatched = this.woDispatchedQty(parentRow);
      this.dlg.hint = (d.dispatch_no || "") +
        (parentRow ? "　工单 " + (parentRow.wo_no || "") : "") +
        (dispatched === null ? "" :
          "　工单计划 " + fmtNum(plan) + "，已派 " + fmtNum(dispatched) +
          "，差额 " + fmtNum(parentRow.dispatch_remaining_qty)) +
        "　（派工数量不能在改单里改：那是防超派的唯一入口）";
      await this.prepareDispatchEdit(d);
    },

    /* 打「改数量」弹窗。
       为什么单独一个弹窗、不塞进「编辑」弹窗：
       后端把"改派工量"做成了独立动作 POST /{id}/change-qty/（带防超派校验），
       而 plan_qty **不在** 改单的白名单里 —— 塞进编辑表单会让用户以为
       在那里也能改数量，实际是"提交成功但没生效"。
       两个入口两种语义，界面上就必须是两个按钮。 */
    openDispatchQty(d, parentRow) {
      const cfg = PAGES.dispatches;
      this.openDlg("dqty", "改派工数量 · " + (d.dispatch_no || ""),
                   DQTY_FIELDS, { plan_qty: d.plan_qty }, d, "");
      this.dlg.ep = cfg.endpoint;
      this.dlg.skipReload = true;
      this.dlg.afterSave = async (res) => {
        this.setNotice("派工单 " + (res.dispatch_no || d.dispatch_no || "") +
          " 计划量 " + fmtNum(res.old_qty) + " → " + fmtNum(res.plan_qty), "ok");
        await this.refreshWoLink((parentRow && parentRow.id) || d.work_order, {id: d.id, plan_qty: res.plan_qty});
      };
      this.dlg.hint = (d.dispatch_no || "") + "　本张计划 " + fmtNum(d.plan_qty) +
        "　（同一工序的派工总量不能超过工单计划；已有投料单时不能直接修改）";
    },
    /* 提交改数量。错误原文（四种拒绝）一律原样上抛给 submitDlg 的 catch，
       由它显示在弹窗顶部 —— 不能让用户只看到"保存失败"。 */
    async saveDispatchQty() {
      const v = this.dlg.values.plan_qty;
      const ep = this.dlg.ep || PAGES.dispatches.endpoint;
      return API.post(ep + this.dlg.row.id + "/change-qty/",
                      { plan_qty: String(v) },
                      { idem: idemKey("dqty-" + this.dlg.row.id) });
    },
    /* 工序不能跨行相加；使用工单接口返回的已派数量。 */
    woDispatchedQty(row) {
      return row && row.dispatched_qty != null ? Number(row.dispatched_qty) : null;
    },
    /* 已派 / 计划 的关系文案。差额为负 = 超派（后端会拦，但先把话说在前面）。 */
    woQtyText(row) {
      const plan = Number((row && row.plan_qty) || 0);
      const d = this.woDispatchedQty(row);
      if (d === null) return "";
      if (row.dispatch_remaining_qty == null) return "";
      return "计划 " + fmtNum(plan) + "　已派 " + fmtNum(d) +
             "　差额 " + fmtNum(row.dispatch_remaining_qty);
    },
    woOver(row) {
      const d = this.woDispatchedQty(row);
      return d !== null && row.dispatch_remaining_qty != null && Number(row.dispatch_remaining_qty) < 0;
    },

    /* 联动刷新（子行编辑 / 子行动作 / 子行删除共用）。
       三步都是**真实请求**：
         1) 就地替换子行对象（先用 PATCH 的响应，界面立刻对上）；
         2) GET /mes/work-orders/{id}/dispatches/ 重算子行与派工数量；
         3) GET /mes/work-orders/{id}/ 重取父行（dispatch_count / progress
            由后端 annotate 与模型属性给出，前端不自己算）。
       parentRow 可能已不在当前页（翻页了），此时只刷新 woSub，不动 rows。 */
    async refreshWoLink(woId, patched) {
      if (!woId) return;
      const key = String(woId);
      const st = this.woSub[key];
      if (patched && st && Array.isArray(st.items)) {
        this.woSub[key] = Object.assign({}, st, {
          items: st.items.map((x) => (String(x.id) === String(patched.id)
            ? Object.assign({}, x, patched) : x)),
        });
      }
      const row = (this.rows || []).find((r) => String(r.id) === key);
      if (row) await this.loadWoSub(row);
      try {
        const wo = await API.get(B + "/mes/work-orders/" + key + "/");
        if (row && wo && typeof wo === "object") {
          /* 只覆盖"由派工影响"的字段，其余原样保留（不整行覆盖，
             避免把刚就地编辑过的本地值冲掉） */
          ["dispatch_count", "progress_pct", "status", "status_display",
           "achievement_rate", "plan_qty", "finished_qty",
           "remaining_qty", "dispatched_qty", "dispatch_remaining_qty", "dispatch_status"].forEach((k) => {
            if (wo[k] !== undefined) row[k] = wo[k];
          });
        }
        if (typeof wo.dispatch_count === "number") {
          this.dispatchCounts[key] = wo.dispatch_count;
        }
      } catch (e) {
        /* 父行重取失败**不能静默**：子列表已经刷新，父行的「已派 / 进度」
           还是旧值，用户会以为"联动没生效"——而"数据没联动"正是用户抱怨的点。
           用轻量常驻提示（不弹模态框：用户刚改完一件小事，不该被打断）；
           下次刷新会自愈，所以只需要说明现状，不需要拦着他。 */
        this.setNotice(
          "子行已更新，但工单的已派数量 / 进度可能未刷新（网络或服务异常），请稍后重试或刷新页面",
          "warn");
      }
    },
  };
}
