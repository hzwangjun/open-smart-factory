/* =====================================================================
   组织架构组件部件 —— 从 app.js 搬出的第三个业务域
   =====================================================================

   含：组织树（orgChildren / orgRows / orgToggle）、人员与岗位、
       部门模板（openDeptTemplate / toggleDeptRole / saveDeptTemplate）、
       管理者编组（openManagers / mgr 系列 / toggleManager / saveManagers）、
       单位与员工（openOrgUnitDlg / saveOrgUnit / delOrgUnit / openPositionDlg
       / savePosition / delPosition / openEmployeeDlg / saveEmployee / delEmployee）、
       写后刷新（afterOrgWrite）。

   约定与 app-sched.js / app-bom.js 相同：导出函数返回对象，由 mesApp()
   用 mergeComponentParts 合并；不要用 Object.assign（会丢 getter）。

   ⚠ 写注释时注意：块注释里出现 "星号+斜杠" 会提前闭合注释（本文件第一版
     就踩了 —— "mgr 星号斜杠 toggleManager" 把注释断在那里，node --check 报
     SyntaxError: Invalid or unexpected token，位置指向注释中间）。
   ===================================================================== */

function mesAppOrg() {
  return {
    /* ================= 组织架构（左树右列表） =================
       getter 全部带空判断：Alpine 对绑定无条件求值，模板里写 `x[0].y` 在空数组上
       会抛 TypeError 并**中断整轮渲染**（本项目真发生过：bomTree.flat[0].label）。
       所以模板只用这些函数，不直接下标访问。 */
    orgChildren(n) {
      return (n && Array.isArray(n.children)) ? n.children : [];
    },
    /* 树上人数用 counts.employees_total（含所有后代），不是 employees（本节点）。
       用错的话「生产部 3 人」会让人以为整个生产部只有 3 个人。 */
    orgPeople(n) {
      const c = (n && n.counts) || {};
      const total = Number(c.employees_total);
      if (isFinite(total)) return total;
      const own = Number(c.employees);
      return isFinite(own) ? own : 0;
    },
    orgPositionCount(n) {
      const c = (n && n.counts) || {};
      return Number(c.positions) || 0;
    },
    orgFind(id, list) {
      const walk = (ns) => {
        for (const n of (ns || [])) {
          if (String(n.id) === String(id)) return n;
          const hit = walk(this.orgChildren(n));
          if (hit) return hit;
        }
        return null;
      };
      return walk(list || this.org.tree);
    },
    /* 默认选中第一个部门（集团/厂区只是容器，右侧没内容可看） */
    orgDefaultNode() {
      const walk = (ns) => {
        for (const n of (ns || [])) {
          if (n.kind === "dept" || n.kind === "team") return n;
          const hit = walk(this.orgChildren(n));
          if (hit) return hit;
        }
        return null;
      };
      const hit = walk(this.org.tree);
      if (hit) return hit;
      const roots = this.org.tree || [];
      return roots.length ? roots[0] : null;
    },
    /* 可见行（已展开、且命中搜索的）——搜索时保留命中节点的祖先链，
       否则搜出来的节点没有上下文，看不出它在哪个部门下面。 */
    orgRows() {
      const st = this.org || {};
      const kw = String(st.kw || "").trim().toLowerCase();
      const hit = (n) => !kw ||
        String(n.name || "").toLowerCase().indexOf(kw) >= 0 ||
        String(n.code || "").toLowerCase().indexOf(kw) >= 0;
      const subHit = (n) => hit(n) || this.orgChildren(n).some(subHit);
      const out = [];
      const walk = (ns, depth) => {
        (ns || []).forEach((n) => {
          if (kw && !subHit(n)) return;
          /* 搜索时强制展开：否则命中的节点藏在折叠里，等于没搜到 */
          const open = kw ? true : !st.collapsed[n.id];
          out.push({ node: n, depth: depth, open: open,
                     hasChildren: this.orgChildren(n).length > 0,
                     matched: hit(n) });
          if (open) walk(this.orgChildren(n), depth + 1);
        });
      };
      walk(st.tree || [], 0);
      return out;
    },
    orgToggle(n) {
      if (!n || !this.orgChildren(n).length) return;
      const c = Object.assign({}, this.org.collapsed);
      if (c[n.id]) delete c[n.id]; else c[n.id] = true;
      this.org.collapsed = c;
    },
    /* 上级路径（面包屑）：只看「上级」一列是一串看不懂的关系，路径才说明位置 */
    orgPath(n) {
      if (!n) return "—";
      const names = [];
      let cur = n.parent ? this.orgFind(n.parent) : null;
      let guard = 0;
      while (cur && guard < 20) {
        names.unshift(cur.name || "");
        cur = cur.parent ? this.orgFind(cur.parent) : null;
        guard++;
      }
      return names.length ? names.join(" / ") : "（顶级）";
    },
    orgIcon(kind) {
      return { group: "corporate_fare", site: "factory", dept: "account_tree",
               team: "groups" }[kind] || "chevron_right";
    },

    /* ---------------- 部门负责人（2026-11-12） ----------------
       用户要的是「把这个账号设成研发部负责人，研发部的单就走他；设两个部门就走两边」。
       所以一个部门可以是**多人**（正/副），一个人也可以在多个部门出现 ——
       数据结构就是多对多，界面按"多选 + 一个主负责人"表达。 */

    /* ---------------- 部门默认角色（P2，2026-11-12） ----------------
       数据落在 `this.deptTemplates`（app 级，用户表单也读它）。
       组织页这边负责**编辑**，用户表单那边负责**消费**，两处共用一份状态：
       在组织页改完模板，不刷新整页再去建账号也能拿到新值。 */

    orgTemplateText(node) {
      const tpl = (this.deptTemplates.depts || [])
        .find((d) => d.org_code === (node && node.code));
      return (tpl && tpl.roles && tpl.roles.length)
        ? tpl.roles.join("、") : "暂无推荐角色";
    },
    async openDeptTemplate() {
      const node = this.org.sel;
      if (!node || node.kind !== "dept") return;
      /* 每次打开都重取：管理员可能在另一个窗口改过模板，用缓存里的旧值
         会让他把别人的改动覆盖掉，而且保存时不会有任何冲突提示。 */
      try {
        const t = await API.get(B + "/common/dept-templates/");
        this.deptTemplates = {
          depts: t.depts || [], unused_roles: t.unused_roles || [],
          known_roles: t.known_roles || [],
        };
      } catch (e) {
        this.toastMsg("读取部门模板失败：" + e.message, "err");
        return;
      }
      const tpl = (this.deptTemplates.depts || [])
        .find((d) => d.org_code === node.code);
      this.org.tplDraft = ((tpl && tpl.roles) || []).slice();
      this.org.tplErr = "";
      this.org.tplOpen = true;
    },
    toggleDeptRole(name) {
      const i = this.org.tplDraft.indexOf(name);
      /* 必须换一个新数组：Alpine 对数组原地 push/splice 的追踪不如整体赋值稳，
         出现"勾了框但计数不变"时最难查。 */
      this.org.tplDraft = i >= 0
        ? this.org.tplDraft.filter((x) => x !== name)
        : this.org.tplDraft.concat([name]);
    },
    async saveDeptTemplate() {
      const node = this.org.sel;
      if (!node || this.org.tplBusy) return;
      this.org.tplBusy = true;
      this.org.tplErr = "";
      try {
        await API.call(B + "/common/dept-templates/" + encodeURIComponent(node.code) + "/",
                       { method: "PUT", body: { roles: this.org.tplDraft.slice() } });
        this.org.tplOpen = false;
        /* 回读而不是本地拼一份：接口会去重、校验并给出 source，
           以它为准才不会出现"界面说已保存、下次打开又变回代码默认值"。 */
        const t = await API.get(B + "/common/dept-templates/");
        this.deptTemplates = {
          depts: t.depts || [], unused_roles: t.unused_roles || [],
          known_roles: t.known_roles || [],
        };
        this.toastMsg(this.org.tplDraft.length
          ? "已设置 " + this.org.tplDraft.length + " 个默认角色"
          : "已清空模板（新人需手工授权）", "ok");
      } catch (e) {
        this.org.tplErr = e.message;
      } finally {
        this.org.tplBusy = false;
      }
    },

    orgManagers(node) {
      return (node && this.org.managerMap[String(node.id)]) || [];
    },
    orgManagerText(node) {
      const rows = this.orgManagers(node);
      if (!rows.length) return "—";
      return rows.map((r) => r.name + (r.is_primary ? "（主）" : "")).join("、");
    },
    async openManagers() {
      const node = this.org.sel;
      if (!node) return;
      /* 账号清单只在第一次打开时取：这页通常是"配一个部门就关掉"，
         每次打开都拉 200 个账号没必要。取不到就报错，不给空列表 ——
         空列表会被误读成"系统里没有账号"。 */
      if (!this.org.mgrUsers.length) {
        try {
          const d = await API.get(B + "/common/users/?page_size=200");
          this.org.mgrUsers = pickList(d).items || [];
        } catch (e) {
          this.toastMsg("读取账号清单失败：" + e.message, "err");
          return;
        }
      }
      const draft = {};
      this.orgManagers(node).forEach((r) => { draft[r.user_id] = !!r.is_primary; });
      this.org.mgrDraft = draft;
      this.org.mgrErr = "";
      this.org.mgrOpen = true;
    },
    mgrPicked(uid) { return this.org.mgrDraft[uid] !== undefined; },
    mgrFiltered() {
      const q = (this.org.mgrKw || "").trim().toLowerCase();
      const rows = this.org.mgrUsers || [];
      if (!q) return rows;
      return rows.filter((u) => ((u.display_name || "") + " " + (u.username || ""))
        .toLowerCase().includes(q));
    },
    mgrIsPrimary(uid) { return !!this.org.mgrDraft[uid]; },
    toggleManager(uid) {
      const d = Object.assign({}, this.org.mgrDraft);
      if (d[uid] !== undefined) delete d[uid];
      else d[uid] = false;              // 新选的不自动当主，避免误把原主负责人顶掉
      this.org.mgrDraft = d;
    },
    setManagerPrimary(uid) {
      /* 主负责人是单选：设一个就清掉其它人的主标记。
         为什么不用 radio 的 name 分组：这些 checkbox 是动态渲染的，
         用状态重算比依赖浏览器分组更可控。 */
      const d = {};
      Object.keys(this.org.mgrDraft).forEach((k) => { d[k] = Number(k) === Number(uid); });
      this.org.mgrDraft = d;
    },
    async saveManagers() {
      const node = this.org.sel;
      if (!node || this.org.mgrBusy) return;
      this.org.mgrBusy = true;
      this.org.mgrErr = "";
      try {
        const users = Object.keys(this.org.mgrDraft).map((uid) => ({
          user_id: Number(uid), is_primary: !!this.org.mgrDraft[uid],
        }));
        await API.call(B + "/mdm/org-units/" + node.id + "/managers/",
                       { method: "PUT", body: { users } });
        this.org.mgrOpen = false;
        await this.loadOrg(true);       // 保留选中节点，刷新负责人显示
        this.toastMsg(users.length
          ? "已设置 " + users.length + " 名负责人"
          : "已清空负责人（审批会找上一级）", "ok");
      } catch (e) {
        this.org.mgrErr = e.message;
      } finally {
        this.org.mgrBusy = false;
      }
    },

    async loadOrg(keepState) {
      const st = this.org;
      st.loading = true; st.err = "";
      try {
        /* 负责人映射与组织树并行取：串行会让树先画出来、负责人那一栏晚一拍，
           看起来像"这个部门没负责人"。失败了不能让整页报错 —— 树是主体。 */
        const [d, mm] = await Promise.all([
          API.get(B + "/mdm/org/tree/"),
          API.get(B + "/mdm/org-units/manager-map/").catch(() => ({})),
        ]);
        st.tree = pickList(d).items || [];
        st.managerMap = mm || {};
        if (!keepState) {
          /* 默认展开到部门层：集团/厂区展开，部门与车间收起（车间默认看不见） */
          const c = {};
          const walk = (ns) => (ns || []).forEach((n) => {
            if (n.kind === "dept" || n.kind === "team") c[n.id] = true;
            walk(this.orgChildren(n));
          });
          walk(st.tree);
          st.collapsed = c;
          st.sel = null;
        }
        /* 改完名字/人数后要**保留选中节点并刷新右侧**，不要重置到第一个部门 ——
           否则用户改一个名字就被弹回树的顶部，等于丢了上下文。 */
        if (st.sel) st.sel = this.orgFind(st.sel.id);
        if (!st.sel) st.sel = this.orgDefaultNode();
        if (st.sel) await this.loadOrgRight();
        else { st.positions = []; st.employees = []; }
        /* 车间授权总览与组织树是**两个接口**，各报各的错：
           组织树挂了不该让车间授权也空白（反之亦然）—— 那会让人误以为
           "一个车间都没授权"，而其实是接口 500。所以它单独 try 在自己的方法里。 */
        await this.loadOrgAuth();
      } catch (e) {
        st.err = this.failMsg(e) || "组织树加载失败";
      } finally {
        st.loading = false;
      }
    },

    async selectOrg(n) {
      if (!n) return;
      this.org.sel = n;
      this.org.empKw = "";
      await this.loadOrgRight();
    },

    /* 右侧：岗位 + 员工（员工默认 include_children=1）。
       两个请求各自报错：岗位接口挂了不该让员工列表也空白 —— 那会让人误以为"这个部门没人"。 */
    async loadOrgRight() {
      const st = this.org;
      const node = st.sel;
      if (!node) { st.positions = []; st.employees = []; return; }
      st.posLoading = true; st.posErr = "";
      try {
        st.positions = pickList(await API.get(
          B + "/mdm/positions/?org_unit=" + node.id)).items;
      } catch (e) {
        st.positions = [];
        st.posErr = this.failMsg(e) || "岗位加载失败";
      } finally { st.posLoading = false; }

      st.empLoading = true; st.empErr = "";
      try {
        const kw = String(st.empKw || "").trim();
        st.employees = pickList(await API.get(
          B + "/mdm/employees/?org_unit=" + node.id +
          (st.includeChildren ? "&include_children=1" : "") +
          (kw ? "&kw=" + encodeURIComponent(kw) : ""))).items;
      } catch (e) {
        st.employees = [];
        st.empErr = this.failMsg(e) || "员工加载失败";
      } finally { st.empLoading = false; }
    },

    /* 「车间授权」总览（2026-10-19 并入组织架构页）。
       接口：GET /common/org/，由 common/sysviews.org_view 给出——
       已经是按"谁能看这个车间"算好的口径（管理层角色 workshops=None
       出现在每一行），这里只补 "（全车间）" 后缀，不重新聚合。
       与组织树、岗位、员工**三个接口各自报错**，否则一个挂掉就会让
       整个组织架构页变白。 */
    async loadOrgAuth() {
      const st = this.org;
      st.authLoading = true; st.authErr = "";
      try {
        const d = await API.get(B + "/common/org/");
        const all = (d && d.roles_all_workshops) || [];
        st.auth = ((d && d.workshops) || []).map((w) => Object.assign({}, w, {
          roles: (w.roles || []).map(
            (n) => (all.indexOf(n) >= 0 ? n + "（全车间）" : n)),
        }));
      } catch (e) {
        st.auth = [];
        st.authErr = this.failMsg(e) || "车间授权加载失败";
      } finally {
        st.authLoading = false;
      }
    },

    /* ---- 组织单元：新增 / 编辑 / 删除 ---- */
    orgUnitOptions(excludeId) {
      /* 上级下拉：把树拍平（带缩进），并排除自己与自己的后代（否则会成环）。
         传对象数组 —— 传字符串会得到 value="undefined"，下拉永远选不中、
         保存永远是最初值（本项目踩过这个坑）。 */
      const out = [];
      const walk = (ns, depth, blocked) => (ns || []).forEach((n) => {
        const isBlocked = blocked || String(n.id) === String(excludeId);
        if (!isBlocked) {
          out.push({ value: String(n.id),
                     label: "　".repeat(depth) + (n.name || n.code || ("#" + n.id)) });
        }
        walk(this.orgChildren(n), depth + 1, isBlocked);
      });
      walk(this.org.tree, 0, false);
      return out;
    },
    openOrgUnitDlg(row) {
      const st = this.org;
      const isNew = !row;
      const fields = ORGUNIT_FIELDS.map((f) => {
        if (f.key === "parent") {
          return Object.assign({}, f, { options: this.orgUnitOptions(row && row.id) });
        }
        if (f.key === "workshop") {
          return Object.assign({}, f, { options: this.choices.workshops || [] });
        }
        return f;
      });
      const preset = isNew
        ? { code: "", name: "", kind: "dept",
            parent: st.sel ? String(st.sel.id) : "",
            workshop: "", leader: "", sort: "", is_active: "1" }
        : { code: row.code || "", name: row.name || "", kind: row.kind || "dept",
            parent: row.parent ? String(row.parent) : "",
            workshop: row.workshop || "", leader: row.leader || "",
            sort: row.sort === null || row.sort === undefined ? "" : String(row.sort),
            is_active: row.is_active === false ? "0" : "1" };
      this.openDlg("orgunit",
        (isNew ? "新增下级组织 · " : "编辑组织 · ") +
        (isNew ? (st.sel ? st.sel.name : "顶级") : (row.name || "")),
        fields, preset, row || null, "");
    },
    async saveOrgUnit() {
      const v = this.dlg.values;
      const editing = !!this.dlg.row;
      const body = {
        name: String(v.name || "").trim(),
        kind: v.kind || "dept",
        leader: String(v.leader || "").trim(),
        is_active: String(v.is_active) !== "0",
      };
      body.parent = v.parent ? Number(v.parent) : null;
      if (v.workshop) body.workshop = v.workshop;
      if (String(v.sort || "").trim() !== "") body.sort = Number(v.sort);
      if (!editing) body.code = String(v.code || "").trim();
      const res = editing
        ? await API.patch(B + "/mdm/org-units/" + this.dlg.row.id + "/", body,
                          { idem: this.dlg.idem })
        : await API.post(B + "/mdm/org-units/", body, { idem: this.dlg.idem });
      await this.afterOrgWrite(res, editing ? "已保存" : "已新增");
      return res;
    },
    async delOrgUnit() {
      const n = this.org.sel;
      if (!n) return;
      try {
        await API.del(B + "/mdm/org-units/" + n.id + "/");
        this.org.sel = null;
        await this.loadOrg();
        this.toastMsg("已删除组织「" + (n.name || "") + "」", "ok");
      } catch (e) {
        /* 后端对"有子节点/有岗位/有员工"会拒绝并给中文原因 —— **原样显示**。
           吞成"操作失败"等于把"该先去哪清人"这条信息扔掉。 */
        this.toastMsg(this.failMsg(e) || "删除失败", "err");
      }
    },

    /* ---- 岗位 ---- */
    openPositionDlg(row) {
      const node = this.org.sel;
      if (!node) { this.toastMsg("请先在左侧选择一个组织", "warn"); return; }
      const isNew = !row;
      this.openDlg("position", (isNew ? "新增岗位 · " : "编辑岗位 · ") + (node.name || ""),
        POSITION_FIELDS,
        isNew ? { name: "", code: "", headcount: "", is_active: "1" }
              : { name: row.name || "", code: row.code || "",
                  headcount: (row.headcount === null || row.headcount === undefined)
                    ? "" : String(row.headcount),
                  is_active: row.is_active === false ? "0" : "1" },
        row || null, "");
    },
    async savePosition() {
      const v = this.dlg.values;
      const editing = !!this.dlg.row;
      const body = {
        org_unit: Number(this.org.sel.id),
        name: String(v.name || "").trim(),
        code: String(v.code || "").trim(),
        is_active: String(v.is_active) !== "0",
      };
      if (String(v.headcount || "").trim() !== "") body.headcount = Number(v.headcount);
      const res = editing
        ? await API.patch(B + "/mdm/positions/" + this.dlg.row.id + "/", body,
                          { idem: this.dlg.idem })
        : await API.post(B + "/mdm/positions/", body, { idem: this.dlg.idem });
      await this.afterOrgWrite(res, editing ? "已保存" : "已新增岗位");
      return res;
    },
    async delPosition(p) {
      try {
        await API.del(B + "/mdm/positions/" + p.id + "/");
        await this.afterOrgWrite(null, "已删除岗位");
      } catch (e) { this.toastMsg(this.failMsg(e) || "删除失败", "err"); }
    },

    /* ---- 员工 ---- */
    openEmployeeDlg(row) {
      const node = this.org.sel;
      if (!node) { this.toastMsg("请先在左侧选择一个组织", "warn"); return; }
      const isNew = !row;
      const unitId = (row && row.org_unit) ? String(row.org_unit) : String(node.id);
      const fields = EMPLOYEE_FIELDS.map((f) => {
        if (f.key === "org_unit") {
          return Object.assign({}, f, { options: this.orgUnitOptions(null) });
        }
        if (f.key === "position") {
          return Object.assign({}, f,
            { options: this.positionOptionsFor(unitId, row && row.position) });
        }
        return f;
      });
      this.openDlg("employee", (isNew ? "新增员工 · " : "编辑员工 · ") + (node.name || ""),
        fields,
        isNew ? { employee_no: "", name: "", org_unit: unitId, position: "",
                  phone: "", email: "", hire_date: "", is_active: "1" }
              : { employee_no: row.employee_no || "", name: row.name || "",
                  org_unit: unitId, position: row.position ? String(row.position) : "",
                  phone: row.phone || "", email: row.email || "",
                  hire_date: row.hire_date || "",
                  is_active: row.is_active === false ? "0" : "1" },
        row || null, "");
    },
    /* 岗位下拉按所选部门过滤（岗位必须属于该部门，跨部门挂岗是脏数据） */
    positionOptionsFor(unitId, selected) {
      const list = (this._orgPosCache && this._orgPosCache[String(unitId)]) || [];
      const opts = list.map((p) => ({ value: String(p.id),
                                      label: p.name || p.code || ("#" + p.id) }));
      if (selected && !opts.some((o) => o.value === String(selected))) {
        opts.push({ value: String(selected), label: "（当前岗位 #" + selected + "）" });
      }
      return opts;
    },
    async loadPositionOptionsFor(unitId) {
      this._orgPosCache = this._orgPosCache || {};
      try {
        const d = await API.get(B + "/mdm/positions/?org_unit=" + unitId);
        this._orgPosCache[String(unitId)] = pickList(d).items;
      } catch (e) { this._orgPosCache[String(unitId)] = []; }
      return this._orgPosCache[String(unitId)];
    },
    async onEmployeeUnitChange() {
      /* 换了部门 -> 岗位下拉换成新部门的（否则能选到别部门岗位，保存必 400） */
      const v = this.dlg.values;
      await this.loadPositionOptionsFor(v.org_unit);
      const opts = this.positionOptionsFor(v.org_unit, null);
      if (!opts.some((o) => o.value === String(v.position || ""))) v.position = "";
      this.dlg.fields = this.dlg.fields.map((f) =>
        f.key === "position" ? Object.assign({}, f, { options: opts }) : f);
    },
    async saveEmployee() {
      const v = this.dlg.values;
      const editing = !!this.dlg.row;
      const body = {
        name: String(v.name || "").trim(),
        org_unit: Number(v.org_unit),
        phone: String(v.phone || "").trim(),
        email: String(v.email || "").trim(),
        is_active: String(v.is_active) !== "0",
      };
      if (v.position) body.position = Number(v.position);
      if (String(v.hire_date || "").trim()) body.hire_date = v.hire_date;
      if (!editing) body.employee_no = String(v.employee_no || "").trim();
      const res = editing
        ? await API.patch(B + "/mdm/employees/" + this.dlg.row.id + "/", body,
                          { idem: this.dlg.idem })
        : await API.post(B + "/mdm/employees/", body, { idem: this.dlg.idem });
      await this.afterOrgWrite(res, editing ? "已保存" : "已新增员工");
      return res;
    },
    async delEmployee(e) {
      try {
        await API.del(B + "/mdm/employees/" + e.id + "/");
        await this.afterOrgWrite(null, "已删除员工");
      } catch (err) { this.toastMsg(this.failMsg(err) || "删除失败", "err"); }
    },

    /* 组织架构里任何写操作之后：**只重拉树与右侧**，不整页刷新 ——
       整页刷新会丢展开状态和滚动位置，现场核对时非常难受。 */
    async afterOrgWrite(res, okText) {
      /* skipReload：saveOrgUnit 等已经自己重拉了树与右侧；再让 submitDlg
         调一次 loadList 会走到"没有 endpoint 的页面"上，等于白跑一次且可能报错。 */
      this.dlg.skipReload = true;
      this.closeDlg(true);
      await this.loadOrg(true);
      this.toastMsg(okText + (res && res.name ? "：" + res.name : ""), "ok");
    },
  };
}
