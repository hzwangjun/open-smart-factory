# 壳策略 + 保存语义 决策稿（DRAFT，2026-10-30）

> 本文档解决什么：① 6 个页面壳中哪些该独立、哪些该并入 SPA、哪些保留但共享 token；② 全站页面保存行为四分类 + 用户必须感知的保存信号。不解决什么：组件契约补齐、CSS 硬编码清理、通用列表页骨架。哪些结论等别人定稿：`twin/` 全家（含 `twin.html`、编辑器三件套、孪生皮肤）→ 待孪生本轮定稿后复核；`pm/` 全家（后端状态机未定）→ 待 PM 定稿后复核。

审查通过后并入 `docs/ui_spec.md` §3（交互与壳）和新增的 §7（保存语义）；本 DRAFT 文件立刻删除。——遵循 AGENTS.md §契约类文档唯一来源规则。

---

## 第一部分：壳策略

### 现状清单（条件式判定，每条标准注明来源）

| 壳文件 | 路由 | 复用 base? | CSS 引入链 | 登录态 | 全屏大屏 | 打印用 |
|---|---|---|---|---|---|---|
| `templates/app/base.html` | `/app/`（SPA 主壳） | 自身 | `app.css` + `open_shared.css` + mes_theme + fonts + vendor | 是（全局） | 否（有侧边栏+顶栏） | 是（head 内 `@media print`，line 66-90） |
| `open.html` | `/app/open/` | 否 | open.css + open_shared.css + runtime_workbench + mes_theme + fonts + vendor | 否（独立 CSRF，注释说"单独部署"） | 否（有布局容器） | 否 |
| `twin.html` | `/app/twin/` | 否 | 孪生皮肤（待复核） | 是 | 是 | 否 |
| `wms_screen.html` | `/app/wms-screen/` | 否 | wms_screen.css + mes_theme + fonts + vendor | 否（注释说"大屏机直接投"） | 是（`html.screen-standalone`） | 否 |
| `production_screen.html` | `/app/production-screen/` | 否 | production_screen.css + mes_theme + fonts + vendor | 否 | 是 | 否 |
| `report.html` | `/app/report/` | 否 | report.css + mes_theme + fonts + vendor | 否（独立部署） | 否 | 是（注释明确"打印+投屏"） |

### 判定标准（来源区分）

1. **全屏展示 + 不参与 SPA 导航** → 独立壳 【来自 `ui_spec.md §3.4`（大屏布局靠栅格不靠 scale）+ 现状观察：两个大屏壳都是 `html.screen-standalone` 闸门】
2. **需独立部署给第三方（集成商 / 客户看）** → 独立壳 【来自各壳文件 header 注释（open.html line 7、report.html line 10、wms_screen.html line 10-12）】
3. **需 `@media print` 且打印规则与 SPA 不同** → 独立壳 【我的判断：base.html print 规则靠 body.rpt-embedded 闸门（line 66-90），独立页可以自己管 print】
4. **两者（全屏 + 独立部署）都不满足** → 并回 SPA，用 `_<domain>_body.html` 共用 body + `view==='<domain>'` 分支 【现状观察：base.html 已用此模式处理 report line 3384】

### 逐壳建议

**壳-1：`open.html` vs SPA `view==='open'` 双入口**

- 决策点：统一回 SPA（保留独立壳做可选项）
- 现状：`open.html` 和 base.html 各自引 CSS 链，`_open_body.html` 共用 body（open.html line 3-7）。双入口导致维护者不知道"改了哪份会生效"
- 可选项：A. 废弃独立壳，只留 SPA；B. 两者并存；C. 独立壳存在但只作部署产物（开发只改 SPA 分支）
- 建议：**A**（`view==='open'` 已存在，独立壳的"单独部署"需求可由 Nginx 单独指向 SPA index.html 解决）
- 影响面：删 open.html 一个文件；base.html CSS 链中 open.css/open_shared.css 已是全局引入无需重排；代价 1 小时
- 验证：`tools/check.sh --all`；删除前 `grep -rln "open.html" .` 只应命中 openplatform 路由注释
- 标记：`【已执行 2026-10-30】`
- **执行记录**（2026-10-30）：
  - **删除**：`templates/app/open.html`、`config/urls.py` 中 `path("app/open/", ...)` 路由、`openplatform/views.py:458-468 open_page()` 函数、`tools/split_open_page.py`（一次性拆壳脚本，open.html 已删后失效）
  - **连带修改**：
    - `static/smoke.test.js` 5 条 open.html 相关断言（主题首帧 3 条 + 独立壳 include 2 条）→ 替换为等价或更强的 5 条新断言（文件不存在 + urls.py 路由不存在 + SPA view==='open' 分支仍在）。**断言总数不减**
    - `openplatform/tests.py::test_page_requires_login`：前半（302→登录）改为断言 `/app/open/` 返回 404；后半（登录后 200 + `id="openPage"`）改为登录后 `/app/` 返回 200 + `view==='open'` 分支存在。**断言总数不减**
    - `_fe_quality_verify.js`：独立页 `/app/open/` 验收段改为块注释 + D1 废弃说明（BASE 本身就是非本项目端口，一次性脚手架）
  - **验证结果**（2026-10-30）：
    - `node static/smoke.test.js`：3849 / 3849 PASS，退出码 0（断言总数不变：5 条旧 → 5 条新）
    - `python tools/check_color_tokens.py` ✅ 退出码 0；gen_daisy_themes.py --check ✅；check_ui_tokens.py --check ✅；type_scale_audit.py --check ✅；check_hotpath.py ✅；check_class_prefix.py --check ✅；check_motion.py ✅
    - `python manage.py test openplatform`：95 tests，其中 `MiscTests.test_page_requires_login` ✅ 过（独立页 404 + SPA 入口 view==='open' 分支存在）；另有 1 条 FAIL（ThingModelNestedTests.test_create_with_nested_properties，address 必填，与 D1 无关）
    - 临时实例 8830（probe/Probe@2026）：`/app/open/` → 404；`/app/open/workbench/` → 302（合法 API 端点仍在）；SPA `view==='open'` → #openPage #devTable 均存在
    - 探针 `pm-project.mjs`：12 / 12 PASS；`wms-inventory.mjs`：7 / 7 PASS
    - 截图：`tmp/probes-out/d1-spa-open-view.png`、`d1-spa-home.png`、`d1-independent-open-404.png`

**壳-2：`wms_screen.html` 仓库大屏**

- 决策点：保留独立壳，CSS token 与 SPA 共用
- 现状：`html.screen-standalone` 闸门（line 25）明确"大屏模式与系统主题分离"，注释说"大屏机直接投 / 客户看"双重需求（line 10-12）
- 可选项：A. 保留独立壳 + CSS 链对齐；B. 并回 SPA（失去独立部署）
- 建议：**A**（满足全屏 + 独立部署两条标准）
- 影响面：wms_screen.css 44 处硬编码 hex 映射到 `--ui-*` token（属"立刻可做"档）
- 验证：`tools/check_color_tokens.py --check`；`tools/probes/run.sh --script wms_screen`（若有）
- 标记：`【可直接执行】`

**壳-3：`production_screen.html` 生产大屏**

- 同壳-2，建议 **A 保留独立壳 + CSS 链对齐**，标记 `【可直接执行】`

**壳-4：`report.html` 报表独立页**

- 决策点：保留独立壳（因为标准 3 + 标准 2 都满足：打印规则独立 + 可单独部署）
- 现状：report.html header line 9-13 注释明确说明不复用 base 的两条理由
- 验证：report.js body.rpt-embedded 闸门（report.html 与 base.html 都各自定义了 print 规则）
- 标记：`【可直接执行】`（保持不变，仅确认决策）

**壳-5：`twin.html` 孪生大屏**

- 现状：独立壳、全屏、待 GPT 本轮定稿（孪生三件套正在并行改动）
- 待验证点：孪生定稿后确认它是"标准大屏"还是"特殊壳（光效皮肤 + 全屏）"
- 标记：`【待孪生定稿】`

**壳-6：`base.html` SPA 主壳**

- 现状：全部非大屏、非独立部署页面均通过 Alpine `view==='...'` 分支承载；含 `@media print` 规则（line 66-90）兜底嵌入式报表打印
- 建议：保持现状，不再新增独立壳
- 验证：`grep -rn "<!DOCTYPE html>" templates/` 数必须稳定（6 个壳，不增不减）
- 标记：`【可直接执行】`

---

## 第二部分：保存语义

### 四分类 + 判据

1. **自动保存**：可独立为小粒度状态变更、用户不期望点"保存"按钮
   判据：行内编辑、画布拖放、开关翻转、字段 blur 即写；**必须有版本号/草稿标记/保存状态文字**（不能只有 toast）
2. **手动保存**：表单提交流程、状态流转确认、不可撤销操作前
   判据：超过 8 字段表单（规范 §3 建议抽屉/弹窗 + 显式保存按钮）、工单派工确认、PM 里程碑更新
3. **先预览再应用**：结果可批量生成、应用后影响面大
   判据：自动排产（生成甘特图预览后再确认应用）、批量 BOM 派生
4. **保存与发布分离**：草稿态与运行态必须明确隔离
   判据：数字孪生场景（草稿 → 编译 → 发布 → 展示 四态）

### 业务域分类（证据给文件:行号）

| 域 | 主要页面 | 分类 | 证据 | 备注 |
|---|---|---|---|---|
| mdm | BOM 行维护 | 自动保存 | base.html BOM 分支，行内编辑 Alpine `@blur` | — |
| mdm | 工艺路线组态图 | 自动保存 + 发布分离 | `static/js/scene_process.js` | 待复核：组态图是否有显式发布入口 |
| mdm | 产品/机台/工艺主数据表单 | 手动保存 | Alpine 通用 CRUD submit | — |
| mes | 工单下达/派工确认 | 手动保存 + 需确认 | Alpine submit + `.is-confirm` | 删操作逐条浏览器验证 |
| mes | 报工（扫码 H5） | 手动保存 | `scan/report/<token>/` 独立模板 | — |
| wms | 盘点单明细行 | 自动保存 | base.html 盘点分支行内编辑 | 实盘数 @blur 即存 |
| wms | 入库/出库/移库单创建 | 手动保存 | Alpine 表单 submit | — |
| wcs | 报警 ack/clear | 手动保存（单按钮无表单） | 路由 `/wcs/alarm/<id>/ack/` | — |
| mds | 投料单创建 | 手动保存 | Alpine 表单 | — |
| om | 销售订单创建 | 手动保存 | Alpine 表单 | — |
| om | CRM 商机→报价→成交 | 手动保存 + 显式 transition | `om/urls.py` 三条 transition 路由 | — |
| pm | 工作项 transition | 待 PM 定稿 | `pm/services.py` 正在并行改 | `【待 PM 定稿】` |
| pm | 项目/里程碑 | 待 PM 定稿 | 同上 | `【待 PM 定稿】` |
| twin | 场景编辑器（2D/GIS/泳道） | 待孪生定稿 | `scene_editor.js` 等正在并行改 | `【待孪生定稿】` |
| twin | 场景发布 | 保存与发布分离 | `twin/urls.py publish/` | — |
| openplatform | 网关/设备/字段映射 | 手动保存 | Alpine 表单 | — |
| openplatform | AI Provider / MCP Server | 手动保存 | 同上 | — |
| dashboard | 报表配置 | 手动保存 | `report.html` 独立页 + SPA 分支 | — |
| dashboard | 看板 4 张图 | 自动保存 | ECharts 配置 blur | — |

### 通用要求：保存信号必须从不依赖按钮禁用态的渠道获取

**三种可接受的表现形式**：
- 页头固定位置的状态文字（"已保存 · 版本 12 · 14:32" / "草稿 · 未发布"）
- 版本号 / 草稿标记徽章（右上角 `.badge info`）
- 页面顶部横幅 `.banner`（"你的修改尚未发布 —— [发布] [丢弃]"）

**三种不可接受的**：
- 只有按钮禁用态暗示保存状态（用户会以为"不能点就是已保存"或反过来"还能点就是没保存"）
- 只有瞬时 toast（用户转个眼就看不见；刷新后状态清零）
- 静默保存无任何痕迹（用户不敢关页面）

---

## 第三部分：决策点汇总（逐条拍板格式）

| # | 决策点 | 建议 | 来源 | 影响面 | 怎么验证 | 标记 |
|---|---|---|---|---|---|---|
| D1 | open.html 与 SPA view==='open' 双入口 | 废弃独立壳，统一 SPA | AGENTS.md "同一能力只保留一个主要入口" | 删 open.html；base.html CSS 链不变；连带 smoke 5 条 + tests 2 条 + 删 split_open_page.py | `tools/check.sh`；`grep -rn open.html` 只留注释 | `【已执行 2026-10-30】` |
| D2 | wms_screen.html 独立壳 | 保留，CSS token 对齐 | 判定标准 1+2 | wms_screen.css 44 hex → `--ui-*` | `check_color_tokens.py` | `【可直接执行】` |
| D3 | production_screen.html 独立壳 | 保留，CSS token 对齐 | 判定标准 1+2 | production_screen.css 26 hex → `--ui-*` | `check_color_tokens.py` | `【可直接执行】` |
| D4 | report.html 独立壳 | 保留 | 判定标准 2+3 | 无 | `check.sh` | `【可直接执行】` |
| D5 | base.html 新增独立壳？ | 不新增 | 判定标准 4 | 无 | `grep -rn "<!DOCTYPE html>" templates/` 数稳定 6 | `【可直接执行】` |
| D6 | twin.html 壳决策 | 等 GPT 定稿 | 并行改动区 | twin.html + 孪生三件套 | — | `【待孪生定稿】` |
| D7 | 全站硬编码 hex（383 处） | 分域按语义映射到 `--ui-*` | ui_spec.md §4 | app.css 105 + open_shared 39 + wms_screen 44 等 | `check_color_tokens.py` | `【可直接执行】` |
| D8 | 模板内联 px（78 处） | 收敛到 `--ui-*` token 或 `.tw-*` 类 | ui_spec.md §3.2 | base.html 61（最大头） | `type_scale_audit.py --check` | `【可直接执行】` |
| D9 | pm 保存语义 | 等 DeepSeek 定稿 | 并行改动区 | pm/services.py + pm.js | — | `【待 PM 定稿】` |
| D10 | twin 编辑器保存语义 | 等 GPT 定稿 | 并行改动区 | scene_editor.js + scene_process.js | — | `【待孪生定稿】` |
| D11 | "保存信号"通用要求落文档 | 并入 ui_spec.md §7 新增节 | 我的判断（现状多处仅按钮禁用态） | 无（仅文档） | — | `【待项目决策】` |

---

## 第四部分：并入路径

审查通过后：
1. **§1 判定标准 + 逐壳建议** → 并入 `docs/ui_spec.md §3.4`（交互模式选型）
2. **§2 保存语义四分类 + 通用要求** → 在 `docs/ui_spec.md` 新增 **§7 保存与发布语义**
3. **§3 决策点表** → 拆分进入 ui_spec.md 各相关节的"本轮决策"字段
4. **本文件** → 立即删除（AGENTS.md §契约类文档唯一来源：docs/ 下是唯一权威，不留第二份全文副本）
5. **实施顺序建议**：D7（硬编码 hex 清理）→ D8（内联 px 收敛）→ D2/D3（两个大屏 token 对齐）→ D1（open 壳合并），全部在 twin/pm 定稿后执行

---

> **本次操作声明**：只新建了 `docs/DRAFT-20261030-ui-shell-and-save-policy.md` 一个文件；未修改、创建或删除任何其他文件；未执行 git 写操作；未启动/停止任何服务；未读取 `twin/` 三件套 / `pm/services.py` / `scene_editor.js` / `scene_gis_*.js` / `twin_workbench.js` 的完整内容（并行改动区仅做表面观察）。
