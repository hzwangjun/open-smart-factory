/* =====================================================================
   BOM 组件部件 —— 从 app.js 搬出的第二个业务域
   =====================================================================

   ## 与 app-sched.js 同一套约定
   - 导出 mesAppBom()，返回一个对象；由 app.js 末尾的 mesApp() 用
     mergeComponentParts() 合并。
   - 普通 <script> 顺序加载的全局函数，不走 import/export（项目无打包器）。
   - 方法里的 this 仍指向合并后的对象，跨域调用（this.toastMsg 等）不变。

   ## 必须知道的坑（与 app-sched.js 相同，再写一遍因为这里也有 getter）
   mesApp 里有 62 个 getter。合并只能走 mergeComponentParts
   （Object.getOwnPropertyDescriptors）。用 Object.assign 或 `{...}` 会把
   getter 求值成固定值 → 表现为"该变的数不跟着变"，而且不报错。

   ## BOM 方法的分布（为什么分多批搬）
   27 个 bom* 方法分 5 个不连续区块：
     10835~10947   8 个（明细行筛选、金额、价格提示、成本合计）
     11985~12155   6 个（版本加载、工具、复制、差异、子件）
     12325~12360   3 个（物料匹配、切版本、页树）
     12500~12710   9 个（单位选项、树焦点、展开、告警、空态）
     4725          1 个（bomCol，孤立在文件前部）
   每批独立搬、独立验证。
   ===================================================================== */

function mesAppBom() {
  return {
    /* BOM 明细（右侧子表）实际渲染的行：有关键词就在已加载的行里筛。
       只搜三个**只读展示列**（物料名 / 产出工序=车间 / 备注），
       不碰数量、损耗率这类数字列 —— 在"筛明细"里输入 12 想要的是"12 号物料"，
       不是"用量 12 的行"。
       过滤只影响显示：就地编辑用的是行对象 d 本身，不是下标，所以编辑不会错行。 */
    get bomDetailRows() {
      const rows = (this.bomTree && this.bomTree.detail) || [];
      let kw = String(this.detailLineKw || "").trim();
      if (!kw) return rows;
      const exact = kw.indexOf("=") === 0;
      if (exact) kw = kw.slice(1).trim();
      if (!kw) return rows;
      const needle = kw.toLowerCase();
      return rows.filter((d) => {
        const cells = [d.label, d.workshop, d.remark];
        return cells.some((v) => {
          const text = String(v == null ? "" : v).toLowerCase();
          return exact ? text === needle : text.indexOf(needle) >= 0;
        });
      });
    },

    /* 「已筛 N/M 行」：两个数都给，用户才分得清"筛出来 3 行"和"本来只有 3 行"。 */
    get bomHitText() {
      if (!String(this.detailLineKw || "").trim()) return "";
      const all = ((this.bomTree && this.bomTree.detail) || []).length;
      return "已筛 " + this.bomDetailRows.length + " / " + all + " 行";
    },

    /* ---------- BOM 维护页右栏：行表的本地筛选（2026-10-27）----------
       与 `bomDetailRows`（左边那棵树浮层的明细）**不是同一份数据**：
       那个筛的是"选中节点的下级行"，这里筛的是"整张 BOM 单的行"。
       两处各自一个状态名（detailLineKw / bomPage.lineKw），互不干扰 ——
       这是本项目"三个搜索框三个状态"的同一约定。 */
    get bomPageLineRows() {
      const rows = (this.bomLines && this.bomLines.lines) || [];
      let kw = String(this.bomPage.lineKw || "").trim();
      if (!kw) return rows;
      const exact = kw.indexOf("=") === 0;
      if (exact) kw = kw.slice(1).trim();
      if (!kw) return rows;
      const needle = kw.toLowerCase();
      return rows.filter(function (l) {
        const cells = [l.material_code, l.material_name, l.operation_name, l.remark];
        return cells.some(function (v) {
          const text = String(v == null ? "" : v).toLowerCase();
          return exact ? text === needle : text.indexOf(needle) >= 0;
        });
      });
    },

    get bomPageLineHint() {
      if (!String(this.bomPage.lineKw || "").trim()) return "";
      const all = ((this.bomLines && this.bomLines.lines) || []).length;
      return "已筛 " + this.bomPageLineRows.length + " / " + all + " 行";
    },

    /* 金额/单价格式化（2026-10-27）。
       为什么不统一 `toFixed(2)`：原料里有 0.18 元/米的打包带、也有 8.6000 元/kg 的
       粒子。≥1 元给 2 位（8.60 够了，8.6000 太吵）；<1 元给 4 位（小额料的精度
       只在第 3~4 位才看得出来，round 成 0.00 等于把价格抹平）。
       缺失值（空串/null）返回 "—"，**绝不返回 0** —— 0 会被读成"这颗料不要钱"。 */
    bomMoney(v, dp) {
      if (v === null || v === undefined || v === "") return "—";
      const n = Number(v);
      if (!isFinite(n)) return "—";
      const digits = (dp == null) ? (Math.abs(n) >= 1 ? 2 : 4) : dp;
      return n.toFixed(digits);
    },

    /* 单价"算不出来"的原因短文案（2026-10-27 卷积）。
       四种原因的处理动作**完全不同**，所以文案必须分开：
         无默认 BOM → 去 BOM 维护设一套默认
         BOM 有环   → 修数据（补价格没用）
         缺单位     → 去物料档案填 kg/吨/个
         子件无价   → 去物料档案补单价
       混成一句"待维护"的后果是：用户按提示补了价格，问题依旧。 */
    bomPriceReason(line) {
      const r = (line && line.price_reason) || "";
      return ({ no_default_bom: "无默认BOM", cycle: "有环",
                unit_missing: "缺单位", unit_mismatch: "单位不符",
                unpriced: "子件无价", no_archive: "无档案" })[r] || "待维护";
    },

    bomPriceTip(line) {
      if (!line) return "";
      if (!line.priced) {
        return ({
          no_default_bom: "这个物料没有默认 BOM —— 去「BOM 维护」给它设一套默认",
          cycle: "它的 BOM 绕回了自己（数据缺陷，要修 BOM；补价格没用）",
          unit_missing: "物料档案或 BOM 根行没有单位 —— 去「物料信息」填 kg/吨/个/万个",
          unit_mismatch: "BOM 根行单位与档案单位量纲不同（如 吨 vs 个）—— 先核单位",
          unpriced: "它的子件一个价都没有 —— 去「物料信息」补单价",
          no_archive: "物料档案不存在 —— 先建档案",
        })[line.price_reason] || "单价未维护";
      }
      if (line.price_src === "rollup") {
        let tip = "按它自己的默认 BOM 卷积出来的**材料成本**（不含加工费/人工/能耗）";
        if (line.price_partial_rows) {
          tip += "；⚠ 有 " + line.price_partial_rows + " 行子件算不出价，这个单价少算了";
        }
        return tip;
      }
      return "来自「物料信息」的人工标准单价";
    },

    /* 成本合计的显示文本。数字来自后端的 `cost_total`，这里只做格式 ——
       空串（一行都算不出来）显示 "—"，不显示 ¥0.00。 */
    get bomCostHeadline() {
      const st = this.bomLines;
      if (!st.costTotal) return "—";
      return "¥ " + this.bomMoney(st.costTotal);
    },
    /* 取某个产品的全部 BOM 版本，并默认打开**后端排在第一的那张**。
       为什么默认单就是第一条：接口按 `-is_default, version` 排序
       （见 BomHeaderViewSet.get_queryset），默认单必然在最前；
       前端再排一遍等于把这条口径复制成两份，迟早不一致。 */
    async bomLoadVersions(pid) {
      if (pid === null || pid === undefined || pid === "") return;
      const pg = this.bomPage;
      if (this.view !== "boms" || String(this.bomTree.selId) !== String(pid)) return;
      const seq = pg._versionSeq = (pg._versionSeq || 0) + 1;
      const current = () => pg._versionSeq === seq && this.view === "boms" &&
        String(this.bomTree.selId) === String(pid);
      this.closeBomLines();
      this.bomLines.open = true; this.bomLines.loading = true;
      pg.versions = []; pg.verErr = "";
      let rows = [];
      try {
        let url = B + "/mdm/bom-headers/?product=" + encodeURIComponent(pid);
        while (url) {
          const d = await API.get(url);
          if (!current()) return;
          const batch = (d && (d.results || d)) || [];
          if (!Array.isArray(batch)) throw new Error("BOM 版本数据格式异常");
          rows.push(...batch);
          url = d && d.next || "";
        }
      } catch (e) {
        /* 拿不到版本 ≠ 这个产品没有 BOM。两者的界面表现如果一样
           （右栏空着 + "尚未配置 BOM"），用户会去补一个本来存在的单。
           所以这里单独记一个 verErr，右栏据此显示"加载失败 + 重试"。 */
        if (!current()) return;
        rows = [];
        pg.verErr = this.failMsg(e) || "BOM 版本列表加载失败";
      }
      if (!current()) return;
      pg.versions = rows;
      if (rows.length) {
        await this.openBomLines(rows[0]);
      } else {
        /* 一张单都没有（正常态：还没配 BOM），或版本接口失败（verErr 非空）。
           两种都清空右栏 —— 但界面文案由 verErr 分流，不混成一句。 */
        this.closeBomLines();
      }
    },

    /* ---------- BOM 单明细（2026-10-27）----------
       数据全来自 `GET /mdm/bom-headers/{id}/lines/`，一次拿全（单头 + 行 + 能不能改）。
       为什么"能不能改"由后端给（`editable` / `editable_reason`）而不是前端看 status：
       规则分别在 `Bom.save()`（已审核拒改行）和 `BomHeader.status` 两处，
       前端再拼一遍必然有一天两边不一致 —— 表现是按钮亮着、点下去报错。 */
    async openBomLines(row) {
      this.bomTools.open = false;
      const st = this.bomLines;
      const seq = st._loadSeq = (st._loadSeq || 0) + 1;
      const current = () => st._loadSeq === seq && st.open && this.view === "boms";
      st.open = true; st.loading = true; st.err = "";
      st.header = null; st.lines = [];
      try {
        const d = await API.get(B + "/mdm/bom-headers/" + row.id + "/lines/");
        if (!current()) return;
        st.header = d.header || null;
        /* 给每一行打两个标记，用来**复用列表页那套就地编辑**（cellBegin /
           cellInput / cellCommit / patchCell）：
             · `__bom: true` —— patchCell 据此把端点换成 /mdm/boms/，
               而不是当前页面的 endpoint（这个浮层没有自己的列表页）。
             · `__uid`      —— 行标识。BOM 里同一个 bom_id 可能出现在两个父节点下，
               只按 id 当编辑态 key 会让两行同时进入编辑态。
           不另写一套"改行"表单的原因：那套要重做校验、写后校验（后端 200 但
           静默丢弃）、失败回滚旧值三件事，而这三件在 patchCell 里已经有了。 */
        st.lines = (d.lines || []).map(function (x, i) {
          const o = Object.assign({}, x);
          o.__bom = true;
          o.__uid = "bl-" + x.id + "-" + i;
          return o;
        });
        /* 根行（代表产品本身的那一行）**不进表格**：
           它不是"用多少料"的行，而是"这批做多少"的基准。
           混在物料行里会出现两个后果：
             ① 让人以为可以改它的用量（改了不影响任何扣料）；
             ② 明细第一行是"物料编码 —"，看着像一行坏数据。
           所以摘出来单独放在表头下方当基准量显示。 */
        st.root = st.lines.find(function (x) { return x.is_root; }) || null;
        st.lines = st.lines.filter(function (x) { return !x.is_root; });
        st.editable = !!d.editable;
        st.editableReason = d.editable_reason || "";
        /* 成本汇总：后端算好的，原样存（`_dec` 给的是字符串）。
           空串表示"一行都算不出来"（全部未定价），显示成"—"而不是 ¥0.00。 */
        st.costTotal = d.cost_total == null ? "" : String(d.cost_total);
        st.costRows = Number(d.cost_rows || 0);
        st.unpricedRows = Number(d.unpriced_rows || 0);
        st.costNote = d.cost_note || "";
        st.currency = d.cost_currency || "CNY";
        /* 工序选项：只拉一次。拿不到**不阻断**整个浮层 ——
           下拉空着只影响"改工序"这一个字段，而"看明细"是主任务。
           所以这里 catch 掉并且不改 st.err（那是整页级的红条）。 */
        if (!st.opsLoaded) await this.blLoadOps();
      } catch (e) {
        if (current()) st.err = this.failMsg(e) || "BOM 单明细加载失败";
      } finally {
        if (current()) st.loading = false;
      }
    },

    async bomTool(mode) {
      const st=this.bomTools, header=this.bomLines.header;
      if(!header)return;
      st.open=true;st.loading=true;st.error='';st.mode=mode;st.data=null;
      try {
        if(mode==='compare') {
          if(!st.other){st.data=null;return;}
          st.data=await API.get(B+'/mdm/bom-headers/'+header.id+'/tools/compare/?other='+encodeURIComponent(st.other));
        } else st.data=await API.get(B+'/mdm/bom-headers/'+header.id+'/tools/check/');
      } catch(e){st.error=this.failMsg(e)||'BOM检查失败';}finally{st.loading=false;}
    },
    async bomCopyVersion() {
      const st=this.bomTools,header=this.bomLines.header;
      if(!header||!st.data||st.loading)return;
      st.loading=true;st.error='';
      try {
        const copy=await API.post(B+'/mdm/bom-headers/'+header.id+'/tools/copy/',{code:st.code,version:st.version,fingerprint:st.data.fingerprint});
        if (this.view === "boms" && String(this.bomTree.selId) === String(header.product)) {
          await this.bomLoadVersions(header.product);
          if (this.view === "boms" && String(this.bomTree.selId) === String(header.product)) await this.openBomLines(copy);
        }
        st.code='';st.version='';this.toastMsg('已复制为未审核的新版本，原BOM保持不变','ok');
      }catch(e){st.error=this.failMsg(e)||'复制失败';}finally{st.loading=false;}
    },
    bomDifference(row) {
      const describe=x=>x?('用量 '+x.quantity+' '+x.unit+'；损耗 '+x.loss_rate+'%；工序 '+((this.choices.operations||[]).find(o=>String(o.value)===String(x.operation))?.label||'未配置')+'；'+(x.is_illustrative?'示意':'实测')):'—';
      return describe(row.before)+' → '+describe(row.after);
    },
    async blLoadOps() {
      const st = this.bomLines;
      try {
        const d = await API.get(B + "/mdm/choices");
        /* 键名是 **operations**（复数），与 `loadChoices()` 和
           `openStepForm()` 里用的是同一个。写成 operation 会静默拿到空数组 ——
           下拉框打开是空的，不报错，看起来像"这个工序类型不让选"。 */
        this.choices = Object.assign({}, this.choices, {
          operations: d.operations || (this.choices && this.choices.operations) || [],
        });
        st.opsLoaded = true;
      } catch (e) {
        /* 静默：见 openBomLines 的注释。下一次打开会再试。 */
      }
    },

    closeBomLines() {
      const st = this.bomLines;
      st._loadSeq = (st._loadSeq || 0) + 1;
      st.open = false; st.loading = false;
      st.header = null; st.lines = []; st.root = null;
      st.err = "";
    },

    /* 该行现在能不能删：只有**叶子行**能删。
       删有子件的行会连带删整枝（FK 是 CASCADE），而用户点的是那一行，
       他心里想的是"去掉这个料"，不是"去掉它下面所有东西"。
       置灰 + 说明，比让他点一下看结果再后悔便宜得多。 */
    blCanDel(line) {
      return this.canWrite && this.bomLines.editable && !(Number(line.child_count) > 0);
    },

    bomChildAvailable(line) {
      return !!(line && line.material && (this.bomTree.products || [])
        .some(p => String(p.id) === String(line.material)));
    },

    async bomOpenChild(line) {
      if (!this.bomChildAvailable(line)) return;
      if (this.cellEdit && (this.cellEdit.on || this.cellEdit.lock)) {
        this.toastMsg("请先完成或取消当前行编辑", "warn");
        return;
      }
      const id = String(line.material);
      this.bomTree.productQuery = "";
      await this.pickBomProduct(id);
      if (this.view !== "boms" || String(this.bomTree.selId) !== id) return;
      this.$nextTick(() => {
        const tree = document.querySelector('[data-testid="bom-page-tree"]');
        const root = tree && Array.from(tree.querySelectorAll('[data-product-id]')).find(el =>
          el.getAttribute('data-product-id') === id && el.getClientRects().length);
        if (root) root.focus();
      });
    },

    blDelTip(line) {
      if (!this.canWrite) return "没有修改权限";
      if (!this.bomLines.editable) return this.bomLines.editableReason || "已审核，不能改";
      const n = Number(line.child_count);
      if (n > 0) return "这一行下面还有 " + n + " 个子件，删除会连带删掉整枝";
      return "删除这一行（不可恢复）";
    },

    /* 改「消耗工序」：单独一个下拉，不走 cellBegin 那套就地编辑。
       为什么不复用：那套只渲染 text/number/date 三种输入，没有 select；
       而工序是**主数据 FK**，让用户手打一个 id 比不改更糟。
       这是"多写一个方法"和"多造一种通用输入类型"之间的取舍，
       只有一个使用方，选前者。 */
    async blSetOperation(line, ev) {
      const st = this.bomLines;
      if (!this.canWrite || !st.editable) return;
      const el = ev && ev.target;
      const raw = el ? el.value : "";
      const oldPk = line.operation;
      try {
        await API.patch(B + "/mdm/boms/" + line.id + "/",
                        { operation: raw === "" ? null : Number(raw) },
                        { idem: idemKey("blop-" + line.id) });
        await this.openBomLines({ id: st.header.id });
        this.toastMsg("消耗工序已更新", "ok");
      } catch (e) {
        /* 失败必须把下拉**恢复原值**：界面上绝不能出现"看着改了、库里没改"。
           这是本项目反复强调的一条（见 patchCell 的同款处理）。 */
        if (el) el.value = oldPk == null ? "" : String(oldPk);
        this.toastMsg("修改未生效，已恢复原值：" + (this.failMsg(e) || ""), "err");
      }
    },

    /* ===== BOM 建档（2026-11-16）=====
       这两支填补的是「没有源版本可复制」的空白：复制版本只能从已有单开始，
       而 32/40 个产品根本没有 BOM。新建走 POST /bom-headers/，根行由后端
       perform_create 自动生成（见 mdm/views.py 的注释），前端不碰 level/path。 */
    openNewBomDlg(pid, version) {
      const id = pid != null ? pid : this.bomTree.selId;
      if (id == null) { this.toastMsg("请先选择一个物料", "warn"); return; }
      if (!this.canWrite) { this.toastMsg("没有修改权限", "err"); return; }
      const p = (this.bomTree.products || []).find(x => String(x.id) === String(id));
      /* `st.products` 的形状是 {id, label, rows, node}，没有 code 字段 ——
         编码只在 `node.label` 里（后端拼成 "编码 名称"，见 bom_tree.py）。
         直接读 p.code 会永远是 undefined，默认单号退化成 "BOM-18-V1.0"：
         能用，但用户认不出是哪座库、哪只产品，而接口 200、控制台零报错。 */
      const label = (p && p.label) ? String(p.label) : "";
      const code = label.split(/\s+/)[0] || String(id);
      const ver = version || "V1.0";
      this.openDlg("bomnew", "新建 BOM 版本 · " + ((p && p.label) || code), [
        { key: "version", label: "版本", type: "text", required: true },
        { key: "name", label: "BOM 名称", type: "text", required: true },
        { key: "code", label: "BOM 编号", type: "text", required: true },
        /* 用途（2026-11-24 P1 / G5b）：选版只认「生产」，成本/工程 BOM 不参与投料。
           默认生产 —— 绝大多数单都是生产用，不该让人每次都选。 */
        { key: "usage", label: "用途", type: "select", options: [
          { value: "production", label: "生产（参与投料/倒扣）" },
          { value: "costing", label: "成本（只用于核算）" },
          { value: "engineering", label: "工程（设计参考）" },
        ] },
        /* 生效起（2026-11-24 P0）：留空 = 不限（立即/长期有效）。
           为什么建单就要填：这正是"从哪天起用新版"的唯一维护入口；
           不填的话新旧两版同时有效，选版时命中多个会报错不猜（防双算）。 */
        { key: "effective_from", label: "生效起（可选）", type: "date" },
      ], {
        version: ver,
        name: (p && p.label) ? p.label : "BOM " + ver,
        code: ("BOM-" + code + "-" + ver).slice(0, 32),
        usage: "production",
        effective_from: "",
      }, null, "");
      /* 记住给哪个物料建：弹窗关掉后 this.bomTree.selId 可能已经变了，
         不能到提交时再读一次 —— 那会把新单挂到别的物料上。 */
      this.dlg.bomPid = id;
      this.dlg.hint = "建单会自动生成一条产品基准行（用量 1，不填物料）。之后在明细里逐行添加用料；未审核前可改，审核后需复制新版本。生效起留空表示不限时间。";
    },

    async saveNewBom() {
      const v = this.dlg.values;
      const body = {
        product: Number(this.dlg.bomPid),
        version: String(v.version || "").trim(),
        name: String(v.name || "").trim(),
        code: String(v.code || "").trim(),
        /* 用途：默认生产（后端默认也是 production，这里显式传，语义更清楚） */
        usage: String(v.usage || "production").trim(),
      };
      /* 生效起留空就不发字段（后端 null = 不限），避免把 "" 当日期解析失败。 */
      if (String(v.effective_from || "").trim()) {
        body.effective_from = String(v.effective_from).trim();
      }
      return await API.post(B + "/mdm/bom-headers/", body, { idem: this.dlg.idem });
    },

    /* 新增明细。父节点默认选中根行 —— 第一批用料就是直接挂在产品基准下的。
       不提供"新增根行"：一张单有且仅有一条根行，由建单时自动生成。 */
    openBomLineDlg() {
      const st = this.bomLines;
      if (!this.canWrite || !st.editable) {
        this.toastMsg(this.bomLines.editableReason || "没有修改权限", "err");
        return;
      }
      if (!st.header) { this.toastMsg("请先选择 BOM 版本", "warn"); return; }
      if (this.cellEdit && (this.cellEdit.on || this.cellEdit.lock)) {
        this.toastMsg("请先完成或取消当前行编辑", "warn");
        return;
      }
      const opts = [];
      if (st.root) opts.push({ value: st.root.id, label: "产品基准（根行）" });
      (st.lines || []).forEach(l => {
        opts.push({
          value: l.id,
          label: "L" + (l.level || 1) + " · " +
                 (l.material_code || l.material_name || ("行 " + l.id)) +
                 " · " + l.quantity + (l.unit || ""),
        });
      });
      if (!opts.length) { this.toastMsg("这张单还没有可选的上级行，请刷新后重试", "err"); return; }
      this.openDlg("bomline", "新增明细 · " + (st.header.code || ""), [
        { key: "parent", label: "上级行", type: "select", required: true,
          options: opts },
        { key: "material_code", label: "物料编码", type: "text", required: true },
        { key: "material_name", label: "物料名称", type: "text" },
        { key: "quantity", label: "用量", type: "number", required: true },
        { key: "unit", label: "单位", type: "text", required: true },
        { key: "loss_rate", label: "损耗率(%)", type: "number" },
      ], {
        parent: String(st.root ? st.root.id : opts[0].value),
        quantity: "1", unit: "kg", loss_rate: "0",
      }, null, "");
      this.dlg.hint = "物料编码必须先在物料档案里存在；层级与路径由系统按上级行自动计算，不在这里填写。";
      /* 与建档弹窗的 bomPid 同理：弹窗开着时右栏可能被异步刷新换成另一张单，
         提交时才读 header.id 会把明细写到用户没看着的那张单上 —— 静默错数据。 */
      this.dlg.bomHeaderId = st.header.id;
    },

    async saveBomLine() {
      const v = this.dlg.values;
      return await API.post(
        B + "/mdm/bom-headers/" + this.dlg.bomHeaderId + "/tools/add-line/", {
          parent: v.parent === "" || v.parent == null ? null : Number(v.parent),
          material_code: String(v.material_code || "").trim(),
          material_name: String(v.material_name || "").trim(),
          quantity: Number(v.quantity),
          unit: String(v.unit || "").trim(),
          loss_rate: Number(v.loss_rate || 0),
          is_illustrative: true,
        }, { idem: this.dlg.idem });
    },

    blDelLine(line) {
      const st = this.bomLines;
      if (!this.blCanDel(line)) { this.toastMsg(this.blDelTip(line), "err"); return; }
      this.askConfirm({
        title: "删除明细行 · " + (line.material_code || line.material_name || ""),
        text: "将从这张 BOM 单里删掉这一行（用量 " + line.quantity + line.unit +
              "）。删除后不可恢复，工单今后不再按这行扣料。",
        okText: "确认删除",
        run: async () => {
          try {
            await API.del(B + "/mdm/boms/" + line.id + "/");
            await this.openBomLines({ id: st.header.id });
            this.toastMsg("已删除该行", "ok");
          } catch (e) {
            this.toastMsg(this.failMsg(e) || "删除失败", "err");
          }
        },
      });
    },

    /* 明细行的缩进：按 level 递进。为什么不按 path 深度算 ——
       level 是结构化字段（由 parent 推出），path 是拼接串，
       两者应当一致，但真不一致时按 level 显示至少不会把行缩到屏幕外。 */
    blIndent(line) {
      const n = Math.max(0, Number(line.level || 1) - 1);
      return "padding-left:" + (8 + n * 18) + "px";
    },

    get bomProductMatches() {
      const q = String(this.bomTree.productQuery || "").trim().toLocaleLowerCase();
      return (this.bomTree.products || []).filter(p => !q || String(p.label || "").toLocaleLowerCase().includes(q));
    },

    bomChangeVersion(event) {
      const el = event && event.target;
      if (!el) return;
      if (this.cellEdit && (this.cellEdit.on || this.cellEdit.lock)) {
        el.value = this.bomLines.header ? String(this.bomLines.header.id) : "";
        this.toastMsg("请先完成或取消当前行编辑", "warn");
        return;
      }
      return this.openBomLines({ id: el.value });
    },

    pickBomTreeProduct(id, event) {
      if (this.cellEdit && (this.cellEdit.on || this.cellEdit.lock)) {
        this.toastMsg("请先完成或取消当前行编辑", "warn");
        return;
      }
      const tree = event.currentTarget.closest('[role="tree"]');
      const pending = this.pickBomProduct(id);
      this.$nextTick(() => {
        if (!tree) return;
        const root = Array.from(tree.querySelectorAll('[data-product-id]')).find(el =>
          el.getAttribute('data-product-id') === String(id) && el.getClientRects().length);
        if (root) root.focus();
      });
      return pending;
    },

    bomPageTreeKey(event) {
      if (event.defaultPrevented || !["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
      const items = Array.from(event.currentTarget.querySelectorAll('[role="treeitem"]'))
        .filter(el => el.getClientRects().length);
      const index = items.indexOf(event.target.closest('[role="treeitem"]'));
      if (index < 0) return;
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 :
        event.key === "ArrowDown" ? Math.min(index + 1, items.length - 1) : Math.max(index - 1, 0);
      items[next].focus();
    },

    pickBomProduct(id) {
      const st = this.bomTree;
      st.selId = id;
      /* **默认只展开第一层**：展开是用户的主动动作。
         为什么要展开第一层而不是全收起：车间主任停在第 2 层就是为了拿一份领料单，
         全收起会让他每次都要多点一下；而全展开在 4 层树上第一眼全是噪声。 */
      st.collapsed = {};
      const prod = st.products.find(function (x) { return String(x.id) === String(id); });
      if (prod) {
        /* 从**产品的一级子件**开始收：根节点（产品）保持展开，其余凡有下级的都收起来。
           ⚠ 之前在递归里判断"父深度 >= 1"是差一层：判断发生在父的循环里，
           结果一级子件没被收，默认展开到了第 3 层。 */
        (prod.node.children || []).forEach(function (c) {
          (function walk(n) {
            if (n.children && n.children.length && !n.repeat_of && !n.cycle) {
              st.collapsed[n.path || ""] = true;
            }
            (n.children || []).forEach(walk);
          })(c);
        });
      }
      st.selKey = null;
      st.detail = [];
      st.detailTitle = "";
      this.rebuildBomFlat();
      /* 默认选中该产品节点 → 右侧立刻出现第一层 BOM 行（打开就能看到东西） */
      const first = st.flat[0];
      if (first) this.selectBomNode(first);
      /* BOM 维护页（左树右行）里，选中产品必须让**右栏**跟着换单。
         浮层（产品档案 → 查看BOM）没有右栏，所以按 view 分流 ——
         不加这个判断的话，浮层里每换一个产品都会白拉一次版本和行明细。
         返回 Promise 是为了让 loadBomTree 能 await 到"行也加载完"再收工，
         否则首屏会先闪一下空表。 */
      if (this.view === "boms") return this.bomLoadVersions(id);
      return null;
    },

    /* 把树线性化成"当前可见的行"。
       三条规则都来自契约/用户要求：
       1) `repeat_of != null` 的节点**照常显示**（否则数不出"这个成品用了几种料"），
          但**不再展开它的子树**（否则同一棵子树会出现两遍，视觉重复且越长越长）；
       2) 折叠状态按 `path` 记（path 是稳定 key，不要解析它）；
       3) `level` 只用于缩进深度，不拿来查 level_labels（那个数组长度没有含义）。 */
    rebuildBomFlat() {
      const st = this.bomTree;
      const out = [];
      const p = st.products.find(function (x) { return String(x.id) === String(st.selId); });
      if (!p) { st.flat = out; return; }
      const collapsed = st.collapsed || {};
      const baseLevel = p.node.level || 2;
      let cycleHit = false;
      (function push(node, depth, ancestors, last) {
        const key = node.path || ("root:" + String(node.product_id));
        if (node.cycle) cycleHit = true;
        const branches = depth ? ancestors.concat([last]) : [];
        out.push({
          key: key, depth: depth, kind: node.kind, label: node.label || "",
          guides: branches.map((isLast, i) => ({level: i, last: isLast,
            current: i === branches.length - 1, visible: i === branches.length - 1 || !isLast})),
          quantity: node.quantity, unit: node.unit,
          loss_rate: node.loss_rate, net_quantity: node.net_quantity,
          workshop: node.workshop, repeatOf: node.repeat_of || "",
          cycle: !!node.cycle,
          /* 树行**不显示**「行业」标（业务第 1 条：一行只放一个数），
             但要把它带在 data 属性上 —— 验收脚本据此断言"标在明细对不对"，
             不用去猜 DOM 结构。 */
          illus: node.is_illustrative !== false,
          hasChildren: !!(node.children && node.children.length),
          isCollapsed: !!collapsed[key], node: node,
        });
        if (!node.children || !node.children.length) return;
        if (node.repeat_of) return;              /* 规则 1：重复出现的不二次展开 */
        /* 环：**禁止再展开**。展开要么无限递归，要么静默截断。
           环与"深度截断"是两件事：一个是数据错，一个是显示限制，不许混。 */
        if (node.cycle) return;
        if (collapsed[key]) return;              /* 规则 2 */
        node.children.forEach(function (c, i) {
          push(c, depth + 1, branches, i === node.children.length - 1);
        });
      })(p.node, 0, [], true);
      st.hasCycle = cycleHit;
      st.flat = out;
    },

    /* 改完一行 BOM 之后：重拉树，但**保留展开状态与选中节点**。
       为什么必须重拉：用量/损耗率改了，父节点的结构量与领料量跟着变 ——
       不重拉的话树上还是旧数，而明细已经是新数，同一屏两个值。
       为什么不整页刷新：会丢树的展开状态与滚动位置（现场核对时非常难受）。 */
    async refreshBomAfterEdit() {
      /* 改行这套实现现在有**两个**使用现场，改完必须刷当前看着的那个：
         · BOM 维护页（view==='boms'）：右栏行表 + 左树都要刷（树上结构量跟着变）；
         · BOM 树浮层（产品档案 → 查看BOM）：重拉整棵树并恢复展开/选中/滚动。

         判据用 **view** 而不是 `bomLines.open`（2026-10-27 改）：
         从维护页切走后 open 可能还是 true（SPA 不重载文档），
         按 open 判会把"页面上的改行"刷成浮层的树刷新，反之亦然 ——
         表现是"改完值回到旧数"，而且不报错。 */
      if (this.view === "boms") {
        const st = this.bomTree;
        const pid = st.selId;
        const key = st.selKey;
        const collapsed = Object.assign({}, st.collapsed);
        /* 先刷行：右栏是**人刚改的地方**，先让它对上库里的值；
           再刷树：树是参照物，晚 0.2 秒没人在意。
           顺序反了会出现"树已更新、行还是旧值"的瞬间 —— 那才是容易被截图记住的。 */
        if (this.bomLines.header) await this.openBomLines({ id: this.bomLines.header.id });
        await this.loadBomTree(pid, true);
        st.collapsed = collapsed;
        this.rebuildBomFlat();
        const row = st.flat.find(function (r) { return r.key === key; });
        if (row) this.selectBomNode(row);
        else if (st.flat.length) this.selectBomNode(st.flat[0]);
        return;
      }
      const st = this.bomTree;
      const pid = st.selId;
      const key = st.selKey;
      const collapsed = Object.assign({}, st.collapsed);
      const scrollTop = this._bomScrollTop || 0;
      await this.openBomTree(pid);
      st.collapsed = collapsed;
      this.rebuildBomFlat();
      const row = st.flat.find(function (r) { return r.key === key; });
      if (row) this.selectBomNode(row);
      else if (st.flat.length) this.selectBomNode(st.flat[0]);
      const wrap = document.querySelector(".bomtree-tree .tbl-wrap");
      if (wrap) wrap.scrollTop = scrollTop;
    },

    /* 单位下拉的选项：**不写死一份新列表**（那是第四份副本）。
       取值来源：现有 BOM 树里出现过的 unit 去重（存量数据里 kg/个/米/吨/万个 混用，
       后端不强制 Uom 枚举），再补上当前值，保证"改回原值"也能选中。 */
    bomUnitOptions(cur) {
      const seen = {};
      const out = [];
      const push = function (u) {
        const v = (u === null || u === undefined) ? "" : String(u).trim();
        if (!v || seen[v]) return;
        seen[v] = 1;
        out.push({ value: v, label: v });
      };
      (function walk(ns) {
        (ns || []).forEach(function (n) {
          if (n.unit) push(n.unit);
          walk(n.children);
        });
      })((this.bomTree.products || []).map(function (p) { return p.node; }));
      push(cur);
      return out;
    },

    get bomTreeFocusKey() {
      const rows = this.bomTree.flat || [];
      return rows.some(r => r.key === this.bomTree.selKey) ? this.bomTree.selKey : (rows[0] && rows[0].key);
    },

    bomTreeKey(event, row) {
      if (event.target !== event.currentTarget || !row) return;
      const key = event.key, rows = this.bomTree.flat || [];
      if (this.view === "boms" && ["ArrowUp", "ArrowDown", "Home", "End"].includes(key)) return;
      const index = rows.findIndex(r => r.key === row.key);
      if (index < 0 || !["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "Enter", " "].includes(key)) return;
      event.preventDefault();
      let target = null;
      if (key === "Enter" || key === " ") this.selectBomNode(row);
      else if (key === "ArrowDown") target = rows[Math.min(index + 1, rows.length - 1)];
      else if (key === "ArrowUp") target = rows[Math.max(index - 1, 0)];
      else if (key === "Home") target = rows[0];
      else if (key === "End") target = rows[rows.length - 1];
      else if (key === "ArrowRight" && row.hasChildren && !row.repeatOf && !row.cycle) {
        if (row.isCollapsed) this.toggleBomNode(row);
        else if (rows[index + 1] && rows[index + 1].depth > row.depth) target = rows[index + 1];
      } else if (key === "ArrowLeft") {
        if (row.hasChildren && !row.isCollapsed && !row.repeatOf && !row.cycle) this.toggleBomNode(row);
        else for (let i = index - 1; i >= 0; i--) {
          if (rows[i].depth < row.depth) { target = rows[i]; break; }
        }
      }
      if (target) {
        this.selectBomNode(target);
        const tree = event.currentTarget.parentElement;
        this.$nextTick(() => {
          const node = Array.from(tree.querySelectorAll('[role="treeitem"]')).find(el => el.dataset.path === String(target.key));
          if (node) node.focus();
        });
      }
    },

    toggleBomNode(row) {
      if (!row || !row.hasChildren || row.repeatOf || row.cycle) return;
      const c = Object.assign({}, this.bomTree.collapsed);
      if (c[row.key]) delete c[row.key]; else c[row.key] = true;
      this.bomTree.collapsed = c;
      this.rebuildBomFlat();
      if (!this.bomTree.flat.some(r => r.key === this.bomTree.selKey)) {
        this.selectBomNode(this.bomTree.flat.find(r => r.key === row.key) || this.bomTree.flat[0]);
      }
    },

    /* 展开全部 / 收起全部：收起时把**所有**有子节点的节点都收起来。
       ⚠ 收起必须从**选中产品的根节点**开始走，不能从 `flat[0]`：
       一来 flat 在"还没渲染"时是空的（此时会一个都收不到，表现成"点了没反应"），
       二来 flat 是折叠后的结果，用它当遍历起点等于"只能收到当前看得见的"，
       展开过的深层节点下次展开还是开着。 */
    bomSetAll(expand) {
      const st = this.bomTree;
      if (expand) {
        st.collapsed = {};
      } else {
        const p = st.products.find(function (x) { return String(x.id) === String(st.selId); });
        const c = {};
        (function walk(node) {
          if (!node) return;
          if (node.children && node.children.length && !node.repeat_of && !node.cycle) {
            c[node.path || ("root:" + String(node.product_id))] = true;
          }
          (node.children || []).forEach(walk);
        })(p ? p.node : null);
        st.collapsed = c;
      }
      this.rebuildBomFlat();
      if (!st.flat.some(r => r.key === st.selKey)) this.selectBomNode(st.flat[0]);
    },

    selectBomNode(row) {
      if (!row) return;
      const st = this.bomTree;
      st.selKey = row.key;
      const kids = (row.node && row.node.children) || [];
      st.detailTitle = row.label +
        (row.kind === "product" ? " · 第一层 BOM" : (kids.length ? " · 下级 BOM" : " · 叶子物料"));
      st.detail = kids.map(function (k) {
        return { key: k.path || k.label, level: k.level, label: k.label,
                 quantity: k.quantity, unit: k.unit, loss_rate: k.loss_rate,
                 net_quantity: k.net_quantity, workshop: k.workshop,
                 remark: k.remark,
                 /* 行内编辑需要三样东西：
                    id=bom_id（PATCH /mdm/boms/{id}/ 的行主键）；
                    __bom 标记（决定用 BOM 的可写列与端点）；
                    __uid 编辑态 key（**同一个 bom_id 可能出现多次**，
                      用 id 会让两行同时进入编辑态）。 */
                 id: (k.bom_id == null ? null : k.bom_id),
                 __bom: true, __uid: "bom:" + (k.path || k.label),
                 kind: k.kind, repeat: !!k.repeat_of, cycle: !!k.cycle,
                 /* `is_illustrative`：true=损耗率是行业区间中值（**缺省按 true**）/
                    false=不是示意。⚠ `false` **不等于"已实测"**，所以 false 时
                    什么都不标 —— 标"实测"会把"未标注/未知"这个第三态挤掉。 */
                 illus: k.is_illustrative !== false };
      });
      /* 空态必须三态可辨：未配 BOM（该补）/ 不在本期范围（补了也白干）/ 加载失败（重试）。
         混成一句"数据待补"，用户会去催一个我们决定不做的东西（业务验收标准第 4 条）。 */
      const code = String(row.label || "").split(/\s+/)[0];
      const isOut = (this.bomTree.outOfScope || []).indexOf(code) >= 0;
      st.detailEmpty = row.kind === "product"
        ? (isOut
            ? "该产品不在本期范围（系统工艺枚举无法表达其工艺）：本来就不做，补它没有意义。"
            : "当前 BOM 树未显示该产品的明细，请联系管理员核对。")
        : "该物料没有下级 BOM（叶子）。";
      /* 叶子：把**它自己这一行**的用量显示出来 —— 点一个叶子却看到空白，
         用户会以为"这个物料没有用量"（契约硬规则 1：用量只对父生效，
         但"这一行对父的用量"是存在的，不是没有）。 */
      if (!st.detail.length && row.quantity != null) {
        st.detail = [{ key: row.key, level: row.node && row.node.level, label: row.label,
                       quantity: row.quantity, unit: row.unit, loss_rate: row.loss_rate,
                       net_quantity: row.net_quantity, workshop: row.workshop,
                       remark: row.node && row.node.remark,
                       id: (row.node && row.node.bom_id != null) ? row.node.bom_id : null,
                       __bom: true, __uid: "bom:" + row.key,
                       kind: "bom", self: true,
                       illus: (row.node && row.node.is_illustrative) !== false }];
      }
    },

    /* warnings 的渲染行：**按 severity 排序**（error → warn → info），
       并且**每条都把 action 显示出来** —— 业务专家说它是"唯一能阻止评审
       去改本来正确的料单"的东西。
       未知 severity 不许静默落到 error 色、也不许过滤：显式当 warn 处理并把原值露出来。 */
    get bomWarnRows() {
      const rank = { error: 0, warn: 1, info: 2 };
      const meta = {
        error: { cls: "err", icon: "report", label: "缺陷" },
        warn: { cls: "warn", icon: "warning", label: "待补" },
        info: { cls: "", icon: "info", label: "说明" },
      };
      return (this.bomTree.warnings || []).slice().sort(function (a, b) {
        const x = rank[a.severity] == null ? 3 : rank[a.severity];
        const y = rank[b.severity] == null ? 3 : rank[b.severity];
        return x - y;
      }).map(function (w) {
        const m = meta[w.severity] || { cls: "warn", icon: "help", label: "未知(" + w.severity + ")" };
        return {
          code: w.code, cls: m.cls, icon: m.icon, sevLabel: m.label,
          /* message 由后端下发且**已含真数**，这里不再拼 count（否则会出现"26 个…（26）"） */
          text: w.message || w.code,
          action: w.action || "",
          needsConfirm: !!w.needs_confirmation,
        };
      });
    },

    /* 提示区标题：条数与分档一眼可见。分开数"缺陷/待补/说明"而不是只报总数 ——
       "6 条提示"和"6 条里有 0 条缺陷"是两个不同的判断。 */
    get bomWarnSummary() {
      const rows = this.bomWarnRows;
      const n = (cls) => rows.filter((r) => r.cls === cls).length;
      return { total: rows.length, err: n("err"), warn: n("warn"), info: n("") };
    },

    /* 响应里到底有没有下发 `is_illustrative`。
       为什么要单独探：缺键时每一行都会被标成「行业」（缺省 true），
       于是"数据说全是估算"和"数据没说"在界面上长得一模一样 ——
       而前者该等甲方，后者该催后端。探到有键，才敢说"这是数据说的"。 */
    bomHasIllus(nodes) {
      let hit = false;
      (function scan(ns) {
        (ns || []).forEach(function (n) {
          if (Object.prototype.hasOwnProperty.call(n, "is_illustrative")) hit = true;
          if (!hit) scan(n.children);
        });
      })(nodes);
      return hit;
    },

    /* 树空态：把判断从模板挪到 JS。
       模板里写 `flat[0].xxx` 有两个风险（都真实发生过）：
       ① `flat` 为空时 undefined.xxx 抛错 → Alpine 中断整轮渲染，连带同页其它区域消失；
       ② 逻辑散在模板里不可单测。
       这里一次判清楚：kind（missing / out_of_scope）+ 该说的话。 */
    get bomTreeEmptyKind() {
      const st = this.bomTree;
      if (!st.flat || st.flat.length !== 1) return "";
      const root = st.flat[0];
      if (!root || root.hasChildren) return "";
      const code = String(root.label || "").split(/\s+/)[0];
      return (st.outOfScope || []).indexOf(code) >= 0 ? "out_of_scope" : "missing";
    },

    bomKindLabel(kind) {
      return kind === "product" ? "成品/半成品" : (kind === "group" ? "分组" : "物料行");
    },
  };
}
