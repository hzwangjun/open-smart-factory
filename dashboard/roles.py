"""角色与权限的单一事实来源（按"车间"维度授权）。

设计要点
--------
1. 角色复用 Django Group，不新建模型 → 免 migration，Admin 里可直接改。
2. 每个角色声明三样东西：
   - menus    : 前端可见菜单 id
   - perms    : Django 模型权限 codename（后端 API 鉴权用）
   - workshops: 可见车间 code 集合；None = 全部车间（管理层）
3. 车间维度授权是本项目的核心：班组长/机台长只看本车间数据，
   由 common.repository.Repository 自动叠加过滤，业务代码无需关心。
"""

from django.contrib.auth.models import Group

# ==================== 菜单字典 ====================
# id -> (名称, 分组, 图标)
MENUS = {
    # ==================== 按业务域分组（8 组） ====================
    # 分组原则：**按用户要干的活分，不按代码里的 app 分**。
    # 一个车间主任打开系统，脑子里想的是"今天派工、报工、看设备"，
    # 而不是"mdm 还是 mes"。所以 app 边界只影响代码，
    # 菜单边界要跟着业务动作走。
    #
    # 几个刻意的归置：
    #   · 客户/供应商 放「销售管理」：业务人员在这里建档、下单选客户。
    #     （Odoo 把 res.partner 全塞进主数据，结果一个公司既是客户又是供应商，
    #      两个角色共享联系方式，改账期会互相污染 —— 这正是我们不抄的地方。）
    #   · 工艺路线 放「产品与工艺」而不是塞进「产品档案」的子页：
    #     一条路线服务 N 个产品（复用），它不是产品的从属物。
    #   · 物料搬运 放「仓储与调度」：它是 MES 与 WMS 的边界，
    #     既不属于纯生产也不属于纯仓储，单独成一格。
    #   · 工厂/厂区/车间/产品分类/计量单位 目前是**代码枚举**（不是数据表），
    #     所以「基础数据」里只放能看的东西；等 V1.2 组织模型表化后再补维护页。

    # ---------- 数据概览 ----------
    "home":       ("生产总览", "数据概览", "monitoring"),
    # 数字孪生大屏：目前是 demo（独立页 /app/twin/），归在「数据概览」下 ——
    # 它是总览的一种呈现形态，不是新的业务域。等它稳定后再考虑并进生产总览。
    "twin":       ("数字孪生", "数据概览", "dashboard"),
    # 仓库大屏（2026-10-19）：
    # ① 归到「数据概览」而不是「仓储与调度」—— 用户原话"放到数据概览菜单下"。
    #    语义上也对：它是**看板**（和数字孪生、生产总览同一类），
    #    不是仓库作业的操作入口。放在仓储组里会让人以为"点进去能办单"。
    # ② 交互方式也从"整页跳转"改成 **SPA 内页 + 右上角全屏按钮**
    #    （与数字孪生一起改）。理由见 static/js/app.js 里 PAGES.wms_screen 的注释：
    #    整页跳转会让侧边栏消失、主题/面包屑都换一套，与"一个系统不跳脱"相悖。
    # 立库库位网格（2026-10-31）：2D 找货位视图，独立页 /app/wms-grid/。
    # href 型菜单（与 twin / report 同）：点击整页跳转，不塞进 SPA 内容区 ——
    # 它要能单独开窗口贴工位屏。
    "wms_grid":    ("库位网格", "仓储与调度", "grid_on"),
    # 立库 3D 视图（P3）：与「库位网格」**同一份数据、不同投影**（透视 WebGL）。
    # 为什么和库位网格同组：它们回答的是同一个问题（"这座库有什么"），
    # 只是给两种人看 —— 仓管看 2D（精确）、厂长/客户看 3D（体量）。
    # 放到别的组会让人以为"3D 是另一种业务"。
    # 图标用 view_in_ar（material-symbols 里现成的"3D 立方体"符号）。
    "asrs_3d":     ("立库 3D 视图", "仓储与调度", "view_in_ar"),
    # 空间与设备主数据配置仍有画布未覆盖的操作，暂与模型资产归在同一组。
    "twin_config": ("设备与区域配置", "孪生配置", "schema"),
    "wms_screen":  ("仓库大屏", "数据概览", "monitoring"),
    # 生产仿真（2026-10-24，用户要求归到「数据概览」）：
    # 它是**看板/探针**，不是操作入口 —— 放制造执行里会让人以为"点进去能派工"。
    # 名字用「生产仿真」而不是「仿真」：与「数字孪生」区分清楚
    # （孪生回答"现场长什么样"，仿真回答"产能够不够"）。
    # TOC 大屏（2026-10-21）：与仓库大屏并列，归「数据概览」——
    # 它同样是**看板**（不是操作入口），放在制造执行里会让人以为"点进去能报工"。
    # 名字最终取「TOC 大屏」（用户拍板）：直接标出方法论来源，
    # 比单讲"瓶颈"更中性，也和"数据概览"这一组看板的命名风格一致。
    # 核心读法写在页面副标题上（约束理论 · 瓶颈与流动），菜单不必展开。
    # ⚠ 内部标识仍叫 production_screen：菜单名与代码 key 解耦，
    #   改 key 要动路由/PAGES/契约/测试，收益为零。
    "production_screen": ("TOC 大屏", "数据概览", "speed"),
    # 约束档案（TOC M1/M5/M6，2026-12-16）：与 TOC 大屏同属 TOC 约束管理闭环，
    # 紧挨大屏放在「数据概览」—— 看板回答"哪里堵"，约束档案登记"确认的约束 + 改善单"。
    # href 型菜单（与库位网格/立库 3D 同型）：独立页 /app/toc-constraints/，
    # 不与 TOC 大屏耦合，也不得从大屏正文里硬跳（用户 2026-12-16 反馈）。
    "toc_constraints": ("约束档案", "数据概览", "push_pin"),
    # 运营分析（2026-11-17 上线 / 2026-11-20 用户要求整页下线）：
    # 菜单、路由、模板、JS/CSS 已一并摘除。**数据层没跟着删** ——
    # MetricSnapshot 仍被 TOC 大屏读取、refresh_metrics 命令仍在写，
    # 见 dashboard/ops_analytics.py 的模块头。
    # 报表中心（2026-10-29）：仓储 / 生产两张可打印报表，独立页 /app/report/。
    # 归「数据概览」：它是**报表**（看数 + 打印/发链接），不是办单入口，
    # 与 TOC 大屏同一类；放进「制造执行」会让用户以为点进去能报工。
    # ⚠ href 型菜单：PAGES.report 带 href，点击整页跳转 ——
    #   报表要单独发链接/打印，塞进 SPA 反而要处理打印时侧栏与顶栏两套生命周期。
    "report": ("报表中心", "数据概览", "bar_chart"),

    # ---------- 销售管理 ----------
    "crm_overview": ("销售总览", "销售管理", "monitoring"),
    "crm_opportunities": ("销售机会", "销售管理", "trending_up"),
    "customers":  ("客户管理", "销售管理", "people"),
    "orders":     ("销售订单", "销售管理", "receipt_long"),

    # 供应商是采购/外协对象；仍复用原档案、权限及订单的指定供应商关系。
    "purchase_overview": ("采购总览", "采购与供应", "monitoring"),
    "purchase_demands": ("采购需求", "采购与供应", "assignment"),
    "purchase_orders": ("采购订单", "采购与供应", "receipt_long"),
    "suppliers":  ("供应商管理", "采购与供应", "local_shipping"),

    # ---------- 制造执行 ----------
    "workorders": ("生产工单", "制造执行", "assignment"),

    "dispatches": ("派工单", "制造执行", "task_alt"),
    "reports":    ("报工记录", "制造执行", "edit_note"),
    # 2026-10-19 改名：质检记录 → **质量管理**。
    # 改名理由：这一页现在不只"看记录"了 —— 它有「待检」清单（按工单/派工单
    # 列出还欠多少次检）和「质检」录入入口，是质检员的**工作台**。
    # 叫「质检记录」会让人以为只能查历史，找不到"去哪儿检"。
    "quality":    ("质量管理", "制造执行", "fact_check"),
    # 生产设备（2026-10-19 用户拍板并入制造执行）：它是生产要素
    # （派工单选机台、报工按机台统计），不是独立的资产域。
    # ⚠ 必须紧跟在制造执行组的其他成员之后 —— 若写到别处，
    #   api_nav 按"组首次出现"聚合会拆出**第二个「制造执行」组**（今天真踩到）。
    "machines":   ("生产设备", "制造执行", "precision_manufacturing"),
    # 自动排产（2026-10-19）：把工单按工艺路线排到机台与时间段上。
    # 为什么归「制造执行」而不是「产品与工艺」：它排的是**已下达的工单**
    # （执行层的事），工艺路线只是它的输入约束之一；放进工艺组会让人
    # 以为"排产是工艺设计的一部分"，而实际排产每天要跑很多次。
    # 排在「生产设备」之后：它俩是最相关的两格（排产结果直接决定哪台机做什么）。
    "scheduling": ("自动排产", "制造执行", "auto_awesome"),

    # ---------- 仓储与调度 ----------
    #
    # 2026-10-19 重构（用户拍板）：把原来分散在两组里的仓储菜单收成一条业务链。
    # 旧结构是「仓储与调度」(本组 4 项) + 前端 PAGES 注入的「仓储管理」(5 项：
    # 仓储作业/入库单/出库单/移库单/设备监控)，后者因为是在 nav 渲染后 append 的，
    # 永远排在侧边栏最后 —— 同一个业务域被拆成两截，用户看不出它们是一条链。
    #
    # 新结构（按「单据 → 库存 → 任务→设备 → 台账 → 库位」的业务顺序）：
    #   wms_orders   出入库管理 入库/出库/移库 合一，顶部按类型切换
    #   inventory    库存查询
    #   stock_count  盘点       新增（立库没有盘点就没有库存准确性）
    #   task_pool    任务与设备  WMS 任务池 → 派给 WCS 设备 → 执行状态（一页看完）
    #   alarms       设备报警   新增（无人值守立库的命门）
    #   movements    出入库流水
    #   warehouse    库位管理
    #   wms_report   报表       吞吐/呆滞/周转（P2，先空态）
    #
    # ⚠ 这些 key 只是**定义**，尚未加进各角色的 menus 白名单 ——
    #   页面还没做完，提前放出来用户会点进一片「功能开发中」。
    #   等 P0/P1 页面交付后，在 ROLES[*].menus 里一次性启用。
    "wms_orders":  ("出入库管理", "仓储与调度", "receipt_long"),
    "inventory":   ("库存查询", "仓储与调度", "inventory"),
    # 批次追溯（2026-11-18）：ISA-95 Part 3 把"批次谱系 + 有效期"归
    # Inventory Operations 的 Tracking，所以放「仓储与调度」而不是「物料与工艺」
    # （后者是 Definition 域，管"物料是什么"，不管"某批次现在什么状态"）。
    "lots":        ("批次追溯", "仓储与调度", "qr_code_2"),
    "task_pool":   ("任务与设备", "仓储与调度", "conveyor_belt"),
    # 仓储设备（2026-10-21）：设备**台账**（规格/位置/归属库区），
    # 与「任务与设备」不同 —— 那个看"任务派给了谁"，这个看"我有哪些设备"。
    # 台账来自设备清单导入，不是手录。
    "storage_equipments": ("仓储设备", "仓储与调度", "precision_manufacturing"),
    "stock_count": ("库存盘点", "仓储与调度", "fact_check"),
    "movements":   ("出入库流水", "仓储与调度", "sync_alt"),
    "warehouse":   ("库位管理", "仓储与调度", "warehouse"),
    # ⚠ 以下三项**故意先不放进来**：盘点 / 设备报警 / 仓储报表
    #   后端接口已就绪（C/D 已交付并验收），但**前端页面还没做**。
    #   而「系统管理员」用的是 ALL_MENUS，放进 MENUS 就会**立刻出现在他的菜单里**
    #   → 点进去是「功能开发中」。页面做完再往这里加，一行的事。
    #   "alarms":      ("设备报警", "仓储与调度", "notification_important"),
    #   "wms_report":  ("仓储报表", "仓储与调度", "bar_chart"),
    # 物料搬运：**暂时保留**。它将被并入 task_pool（任务与设备），但 4 个角色的
    # menus 白名单里还引用着 mds —— 删定义前必须先把引用清掉，否则菜单项查不到
    # title/group。等 task_pool 页面上线、白名单同步后，再删这一行。
        # 2026-11-18 按行业规范改名：MDS 不是标准术语，且实际做的是投料/领料单据。
    # 搬运调度（含自动/人工）是本模块要扩的方向 → 中文名取「物料搬运」，
    # 英文 MHS（Material Handling System；MCS 仅指其自动化子集）。
    # ⚠ 代码 app 名保留 mds：实测 21 文件 / 100 处引用，改名收益只有"好看"。
    "mds":         ("物料搬运", "仓储与调度", "swap_horiz"),
    # 搬运任务（2026-11-18）：与「物料搬运」同组相邻。
    # 为什么不单开一级：ISA-95 把搬运归 Inventory Operations，不是独立域；
    # 一线要的是"打开看到待办"，用待办徽标解决，不靠拆层级（评估文档 §0）。
    "move_tasks":  ("搬运任务", "仓储与调度", "local_shipping"),
    # 生产投料单（2026-10-27）：BOM 驱动的"应投"清单，与物料搬运（实领/实发）
    # 是两张单 —— ERP-A也是这么分的（生产投料单 / 生产领料单）。
    # 归「仓储与调度」而不是「制造执行」：它领的是仓库的料，动作发生在仓储侧。
    "issues":      ("投料单", "仓储与调度", "playlist_add_check"),

    # ---------- 产品与工艺（2026-10-19 合并：原「基础数据」的产品分类/计量单位并入本组）
    #
    # 为什么这样合：产品分类和计量单位不是"另一个域"，它们是**产品档案的字典**——
    # 产品档案里 category / unit 两个下拉取的正是它们。分成两组时，
    # 用户想在"物料与工艺"里维护分类，得先去另一个组找，等于同一件事放两个抽屉。
    #
    # 为什么整组排在「仓储与调度」之后：用户明确要求。他的阅读顺序是
    # 业务链（销售→制造→仓储）先走完，再看"支撑业务的主数据"，
    # 主数据放前面会占掉首屏最贵的几行。
    # 2026-10-27 用户拍板改名为「物料信息」并拆成三个菜单（方案 B，对齐ERP-A）：
    #   · 「物料信息」= 主数据本身（产品/半成品/原料/包材都在这一张表里，
    #     51 条中有 12 条是原料/包材 —— 所以叫"物料(material)"，不叫"产品/商品"）；
    #   · 「BOM 维护」= BOM 单（多版本，一个产品可以有多套，靠默认决定用哪套）；
    #   · 「工艺路线」= 路线与工序。
    # 组名也从「产品与工艺」改成「物料与工艺」：组里装的是物料，不是产品。
    "products":   ("物料信息", "物料与工艺", "inventory_2"),
    "boms":       ("BOM 维护", "物料与工艺", "account_tree"),
    "routes":     ("工艺路线", "物料与工艺", "route"),
    "categories": ("产品分类", "物料与工艺", "category"),
    "units":      ("计量单位", "物料与工艺", "straighten"),

    # ---------- 孪生配置（2026-10-22，用户要求优先）----------
    # 归组理由：这一组是"给客户配自己厂区"的入口，不是看板、也不是作业台。
    # 放在「产品与工艺」之后、「开放平台」之前：
    #   · 它和产品/工艺一样属于**要提前配好、之后天天用**的资料类入口；
    #   · 它不是看板（所以不跟三类大屏挤在「数据概览」），
    #     也不是作业台（所以不进「制造执行」—— 那一组里每一项点进去都要办单）。
    # ⚠ 只放"有页面的项"：侧边栏是按 MENUS 渲染的，加了没有页面的项点进去就是 404。
    #   本组现有 5 项，对应的 PAGES 定义都在 static/js/app.js（页面的唯一事实源）。
    #   后端接口已就绪
    #   （/api/v1/twin/assets/ 、/api/v1/twin/nodes/ 、/api/v1/twin/semantic-types/ 、
    #    /api/v1/twin/scenes/ 、/api/v1/twin/jobs/）。
    # 顺序按"配置一套孪生"的实际动作排（2026-10-22 用户要求）：
    #   ① 先有个模型文件（资产）→ ② 再定一个场景与精度级 → ③ 把设备/区域生成节点
    #   ④ 检查转码任务 → ⑤ 回头改字典
    # 之前是按"先做哪一页"的交付顺序排的，对用户没有意义。
    #
    # 「发布记录」(twin_releases) 已从这里下线（2026-11-01，用户要求"新孪生配置完善后
    # 去掉旧的孪生配置菜单"）。为什么只摘它一项：它的能力已被新孪生配置页顶栏的
    # 「发布到大屏」区完整覆盖 —— 那里能看当前指向哪个版本 + 发布流水历史
    # （TwinScreenPublish append-only，见 docs/twin_m5_publish.md §2.2）。
    # 其余 4 项（模型资产 / 场景管理 / 孪生节点 / 轻量化任务 / 语义类型）新页面只覆盖
    # 了部分能力，没有替代品，**一律不动**。
    # ⚠ 光删这一行不够：static/js/app.js 的 PAGES 里还留着 twin_releases 定义，
    #   那里的 `navGroup` 会被 injectNavPages() 自动补回菜单。那边已同步改成
    #   `navGroup: null` + `noMenu: true`（页面保留、可深链直达、但不进菜单）。
    "twin_assets":   ("场景画布", "孪生配置", "view_in_ar"),
    # 场景管理与轻量化任务此前只有前端 PAGES 定义、这里漏登记 ——
    # 后果是角色白名单里引用了 twin_scenes / twin_jobs，user_profile 会
    # `if m in MENUS` 静默丢掉它们：菜单不显示也不报错（dashboard/tests.py 的
    # test_every_menu_key_used_by_roles_is_defined 就是盯这个）。
    # 标题与图标取自 static/js/app.js 的 PAGES（那里是页面事实源），不要另起一套。
    "twin_scenes":   ("场景管理", "孪生配置", "schema"),
    "twin_nodes":    ("孪生节点", "孪生配置", "account_tree"),
    "twin_jobs":     ("轻量化任务", "孪生配置", "sync_alt"),
    "twin_semantic": ("语义类型", "孪生配置", "category"),

    # 开放平台：**独立一级菜单**（2026-10-19 用户拍板）。
    # 为什么它该单独成域而不是塞进设备管理：
    #   · 它管的是**两个方向的对接**——北向（API 供 ERP/WMS 调）与南向（IOT 设备接入），
    #     而"生产设备台账"只是南向要接的**对象之一**，不是同一件事；
    #   · 它跨所有业务域（销售/制造/仓储都要对外接口），不属于任何单一域；
    #   · 使用者是 IT/集成商，与技术栈绑定，不与车间业务同频。
    # 与「物料搬运」(mds) 的边界不变：mds 是业务级单点对接（领料/入库），
    # openplatform 是平台级多协议接入（物模型/协议/字段映射），两者不互相调用。
    "open":       ("开放平台", "开放平台", "hub"),
    # AI 接入（2026-10-22 用户要求）：
    # 挂在「开放平台」这一组下面做**二级菜单** —— 它配的是"这套系统能接哪些 AI 能力"
    # （模型密钥 / MCP 工具服务器），与网关/物模型同属平台级配置，不是日常作业。
    # ⚠ 加菜单必须同时有页面（PAGES + base.html 分支），否则超管点进去是 404。
    "open_ai":    ("AI 接入", "开放平台", "smart_toy"),

    # ---------- 系统管理 ----------
    # 原来的「后台管理」(/admin) 已从菜单移除：用户反馈那里太乱。
    # /admin 路由仍保留（排障/数据订正的后路），但不再作为日常入口。
    "users":      ("用户管理", "系统管理", "manage_accounts"),
    "roles":      ("角色权限", "系统管理", "admin_panel_settings"),
    "org":        ("组织架构", "系统管理", "lan"),
    # 数据字典（2026-10-19 反转：原计划删除，改为**扩展并真正用起来**）。
    # 删它的理由不成立 —— common/dicts.py 被 mdm/serializers.py（产品分类、
    # 计量单位下拉）、mes/handlers.py、dashboard/trace.py 实际调用，
    # 它不是"没用"，是"用得不够"。正确动作是把更多硬编码枚举搬进来，
    # 让业务方自己维护，而不是把唯一的维护入口关掉。
    "dicts":      ("数据字典", "系统管理", "book"),
    # 菜单配置：隐藏/排序。只影响"显示"，不影响权限 ——
    # 权限仍由 ROLES.menus 决定，隐藏菜单不等于收权（这条要写进模型注释，
    # 否则以后有人用它来"收权限"，就会得到"菜单看不见但接口还能调"的假安全）。
    "menulayout": ("菜单配置", "系统管理", "tune"),
    # 系统运维（2026-10-26 用户要求）：**只读**监控面板。
    # 面向运维工程师（网络 / Linux 系统 / 数据库），所以放在「系统管理」组，
    # 与用户/角色/组织并列 —— 它回答的是"这套系统本身健康吗"，
    # 与生产、仓储那些业务域不是一类东西。
    # 页面：一件四面板（硬件资源 / 服务自检 / 数据库 / 进程 TOP），
    # 接口：/api/v1/common/ops/{overview,processes,db-check}/（见 common/opsviews.py）
    "ops":        ("系统运维", "系统管理", "dns"),
    # 数据分析台（2026-10-28 用户要求）：Jupyter 入口 + 预置分析模板。
    # 定位是**分析沙盘**（取数复核 / 试算 / 一次性出图），不是 3D 预览器 ——
    # 看模型请走「模型资产」的 three.js 预览（真渲染、可点构件）。
    # 归「系统管理」而不是「数据概览」：它面向的是"想核对数的人"，
    # 不是每天上班第一眼要看的看板。
    "analytics":  ("数据分析", "系统管理", "science"),

    # ---------- 项目管理（2026-10-29 新增，独立一级分组）----------
    # 为什么单开一组、不塞进「制造执行」：
    #   「制造执行」下全是车间现场的东西（工单 / 派工 / 报工 / 质量 / 设备 / 排产），
    #   而 PM 里同时有销售（客户）、生产（工单）、采购（外协）——
    #   塞进去会让人按"生产"去找它，然后找不到"我负责的验收任务"。
    # 为什么排在最后（而不是放「数据概览」后面）：
    #   侧边栏的组顺序 = 本字典里各组**首次出现的顺序**。项目管理的使用者
    #   是项目经理/管理层，不是每个班组长每天第一眼要看的东西；
    #   放在业务链（销售→制造→仓储→…）之后、不抢首屏最贵的几行。
    # ⚠ 加菜单必须同时有页面（static/js/app.js 的 PAGES + base.html 分支），
    #   否则超管（走 ALL_MENUS）点进去是 404。
    #   ⚠ 本轮只登记后端这一处（前端页面由前端同事在同一批里加 PAGES）。
    "pm_projects": ("项目列表", "项目管理", "folder_open"),
    "pm_gantt":    ("项目甘特", "项目管理", "view_timeline"),
    "pm_my":       ("我的任务", "项目管理", "assignment_ind"),
}

ALL_MENUS = list(MENUS)

# 只读角色：菜单只读（隐藏新增/编辑/删除按钮）
# 2026-10-17 机台长移出只读：派工单要机台「认领/报工/完工」，
# 机台长是执行层必须能写这些动作，否则派工闭环断在机台侧。
# 其余主数据（产品/机台档案）仍靠 scoped() 车间过滤 + 前端菜单收口，
# 机台长 menus 里没有的页面它在前端看不到。
# 2026-10-26 加入「运维工程师」：运维只读（这条同时也挡住了它对业务数据的写）。
#   ⚠ 副作用：`DenyReadonlyRoleWrites` 会拦掉**所有** POST。
#   所以运维页的"数据库完整性检查"做成了 GET（只读动作），
#   否则最该用这个功能的人会拿到 403（见 common/opsviews.py 头部注释）。
READONLY_ROLES = {"只读访客", "运维工程师"}


# ==================== 菜单 → 它实际读写的模型 ====================
# 这一张表是「菜单可见性」与「操作权限」之间的**唯一连接点**（2026-11-12）。
#
# ## 为什么需要它
#
# 抽屉里两组勾选原先互不相干：勾了「生产工单」菜单，但一条工单权限都不给，
# 点进去是一张空表加一串 403 —— 用户看不出问题出在哪，只报告"系统坏了"。
# 反过来，给了 `view_workorder` 却没勾菜单，是"有能力但没入口"。
# 两种不一致都不报错，只能靠人记，记不住。
#
# ## 语义
#
# 值 = 这个菜单**读取**的模型（`app_label.model`）。后端据此展开：
#   · 每个模型 → `view_<model>`：进这个页面**至少**要有的权限
#   · 每个模型 → `add_/change_/delete_<model>`：该页面里可能用到的写权限（提示用，不强制）
#
# ## 为什么写死在这里而不是从 endpoint 反推
#
# 反推看着聪明，实际不可靠：大屏与画布没有 endpoint（`href` 型或纯前端渲染），
# 一个页面常读写多个模型（仓库大屏读 warehouse + inventory），
# 而 `/mes/dispatches/` 与 `/mds/dispatches/` 是两个不同的东西。
# 一份人工维护、**能被校验**的表比一个猜出来的映射诚实：
# `common/test_role_profile.py::MenuRequirementTests` 校验每个写进来的模型真实存在。
#
# 留空的（`ops` / `analytics`）是**没有对应模型**的页面（运维页只做检查、
# 数据分析是聚合视图），它们的权限由 `can_view_ops` 这类专门判据管，不走模型权限。
MENU_MODELS = {
    # ---- 数据概览 ----
    "home": ["mes.workorder", "mes.reportrecord"],
    "twin": ["twin.twinscene"],
    "wms_screen": ["wms.warehouse", "wms.inventory"],
    "production_screen": ["mes.workorder"],
    "toc_constraints": ["mes.tocconstraint", "mes.tocimprovement"],
    "report": ["mes.workorder", "wms.inventory", "om.salesorder"],
    # ---- 仓储与调度 ----
    "wms_grid": ["wms.asrsrackconfig", "wms.location"],
    "asrs_3d": ["wms.asrsrackconfig"],
    "wms_orders": ["wms.inboundorder", "wms.outboundorder", "wms.transferorder"],
    "inventory": ["wms.inventory"],
    # 批次台账只读：权限点是 view_materiallot；放行/拒收走质量管理，不在此页
    "lots": ["mdm.materiallot"],
    "task_pool": ["wms.warehousetask"],
    "storage_equipments": ["wcs.wcsequipment"],
    "stock_count": ["wms.stockcount"],
    "movements": ["wms.stockmovement"],
    "warehouse": ["wms.warehouse"],
    "mds": ["mds.materialdispatch"],
    "move_tasks": ["mds.materialmovetask"],
    "issues": ["mds.materialissue"],
    # ---- 孪生配置 ----
    "twin_config": ["twin.twinmodelasset"],
    "twin_assets": ["twin.twinmodelasset"],
    "twin_scenes": ["twin.twinscene"],
    "twin_nodes": ["twin.twinassetnode"],
    "twin_jobs": ["twin.twinlightweightjob"],
    "twin_semantic": ["twin.twinsemantictype"],
    # ---- 销售管理 ----
    "crm_overview": ["om.salesorder", "om.customer"],
    "crm_opportunities": ["om.crmopportunity"],
    "customers": ["om.customer"],
    "orders": ["om.salesorder"],
    # ---- 采购与供应 ----
    "purchase_overview": ["om.purchasedemand", "om.purchaseorder"],
    "purchase_demands": ["om.purchasedemand"],
    "purchase_orders": ["om.purchaseorder"],
    "suppliers": ["om.supplier"],
    # ---- 制造执行 ----
    "workorders": ["mes.workorder"],
    "dispatches": ["mds.materialdispatch"],
    "reports": ["mes.reportrecord"],
    "quality": ["mes.qualityrecord"],
    "machines": ["mdm.machine"],
    "scheduling": ["mes.schedulerun", "mes.schedulingpolicy"],
    # ---- 物料与工艺 ----
    "products": ["mdm.product"],
    "boms": ["mdm.bomheader"],
    "routes": ["mdm.processroute"],
    "categories": ["common.dictitem"],
    "units": ["common.dictitem"],
    # ---- 开放平台 ----
    "open": ["openplatform.device"],
    "open_ai": ["openplatform.aiprovider"],
    # ---- 系统管理 ----
    # 用户管理页要选角色（role_ids），所以它同时依赖 auth.group。
    # 少了这一项，权限树里 users 的「写权限」提示只有 change_user，
    # 而写口实际判据是 change_group —— 用户按提示勾齐了还是 403。
    "users": ["auth.user", "auth.group"],
    "roles": ["auth.group", "common.roleprofile"],
    "org": ["common.userworkshop"],
    "dicts": ["common.dicttype", "common.dictitem"],
    "menulayout": ["common.menulayout"],
    # ---- 项目管理 ----
    "pm_projects": ["pm.pmproject"],
    "pm_gantt": ["pm.pmproject"],
    "pm_my": ["pm.pmworkitem"],
}

#: 有菜单但没有模型可声明的页面。写在这里而不是"忘了填"，
#: 让 `menu_requirements()` 能区分"没声明"与"确实不需要"。
# 聚合视图（七源只读、没有单一业务模型）：权限由角色菜单可见性控制。
# 显式登记到白名单（而不是删掉空声明），守卫才能继续抓"真该有模型却拼错"的漏网页。
# 运营分析已于 2026-11-20 整页下线，名字从这里移除 —— 留着一个不存在的菜单，
# 守卫就再也抓不到"白名单里有、MENU 里没有"这种漂移。
MENUS_WITHOUT_MODEL = {"ops", "analytics"}


#: 标准动作权限的中文名。只有 4 个 —— 不是"要维护一份越来越长的表"，
#: 而是 Django 为每个模型自动生成的权限恰好只有这四类（add/change/delete/view）。
ACTION_LABELS = {"add": "新增", "change": "修改", "delete": "删除", "view": "查看"}

#: 组内排序：勾权限时人的顺序是"先看它是什么，再决定给不给写"，
#: 把 delete 排第一会让误勾概率上升。
ACTION_ORDER = {"view": 0, "add": 1, "change": 2, "delete": 3, "other": 4}


def permission_label(perm, model_label):
    """把 `view_salesorder` 翻成「查看销售订单」。

    ## 为什么必须自己拼（上一版注释在这里判断错了）

    上一版写的是"用 Django 自带的中文翻译（`permission.name`），自己拼必然漏"。
    实测推翻了它：**`Permission.name` 是英文常量**（`"Can view sales order"`），
    Django 只翻译模型的 `verbose_name`，不翻译 `Permission.name`。
    于是角色权限页上 551 条权限全是 "Can add group" 这种英文 ——
    中文界面上给业务人员看 551 行英文，等于这一页用不了。

    ## 拼不出来的怎么办

    codename 不是 `<动作>_<模型名>` 形式的（自定义权限，如 `export_xxx`、
    `approve_xxx`），**不硬猜**中文，直接给原始 `name`。猜错的后果是
    "我以为勾的是导出，实际勾的是别的"，比显示英文更难发现。

    ## 为什么放在 roles.py 而不是 sysviews.py

    权限的中文名是**权限语义**的一部分：角色抽屉的树、权限清单、契约文档都引用它。
    放在 `common/sysviews.py` 会让 `dashboard/roles.py` 反过来 import 视图层 ——
    而 roles.py 是"角色与权限的单一事实来源"，依赖关系应该指向它，不是反的。
    """
    action, _, rest = perm.codename.partition("_")
    zh = ACTION_LABELS.get(action)
    if zh and rest and rest == perm.content_type.model:
        return f"{zh}{model_label}"
    return perm.name


def permission_index():
    """一次取全量权限，建三个索引。

    返回 `(by_code, by_model, known)`：
      · `by_code`  —— codename → {codename,label,raw,action,model_key}
      · `by_model` —— "app.model" → {key,label,perms:[...]}（组内已排序）
      · `known`    —— {(app_label, codename)}，用于判断这条权限真实存在

    为什么要两个索引：菜单树要"按模型分组"，权限清单要"按编码直查"，
    而它们必须来自**同一次**查询 —— 分两次取会在两次之间产生不一致
    （管理员刚加了一个权限，树里有、清单里没有）。
    """
    from django.contrib.auth.models import Permission

    by_code, by_model, known = {}, {}, set()
    rows = Permission.objects.select_related("content_type").order_by(
        "content_type__app_label", "content_type__model", "codename")
    for perm in rows:
        ct = perm.content_type
        model = ct.model_class()
        model_label = str(model._meta.verbose_name) if model else ct.model
        key = f"{ct.app_label}.{ct.model}"
        action = perm.codename.partition("_")[0]
        entry = {
            "codename": perm.codename,
            "label": permission_label(perm, model_label),
            "raw": perm.name,
            "action": action if action in ACTION_LABELS else "other",
            "model_key": key,
        }
        by_code[perm.codename] = entry
        known.add((ct.app_label, perm.codename))
        group = by_model.setdefault(key, {"key": key, "label": model_label,
                                          "perms": []})
        group["perms"].append(entry)
    for group in by_model.values():
        group["perms"].sort(key=lambda x: ACTION_ORDER[x["action"]])
    return by_code, by_model, known


def menu_requirements():
    """把 `MENU_MODELS` 展开成**两级树**需要的结构。

    返回 `{menu_id: {"view": [...], "write": [...], "models": [...]}}`：

      · `view`   —— 进这个页面**至少**要有的权限（缺了就是空表 + 部分接口 403）
      · `write`  —— 这个页面里可能用到的写权限，**只作提示**，不自动勾
      · `models` —— 按模型分组的完整权限，抽屉的树直接渲染它：
                    `[{key, label, perms: [{codename, label, action}]}]`

    ## 为什么 `models` 要带 label

    前端要画"菜单 → 生产工单 → 查看/新增/修改/删除"。只给 codename 的话，
    前端得自己按 `permissions/` 的 groups 反查中文名 —— 那是把同一份语义
    在两端各算一遍（本项目出过多次"两处各算一遍"的不一致）。后端算一次。

    ## 为什么写权限不自动勾

    勾一个菜单顺手给出 `delete_workorder` 是最不该发生的授权 ——
    用户想的是"让他看工单"，结果是"他能删工单"。
    """
    by_code, by_model, known = permission_index()

    out = {}
    for mid, models in MENU_MODELS.items():
        view, write, tree = [], [], []
        for spec in models:
            app, _, model = spec.partition(".")
            group = by_model.get(spec)
            if not group:
                # 模型存在但一条权限都没有（未跑 migrate / 新模型没同步）：
                # 如实跳过，不编一个空组 —— 空组会让"需 0 项"看起来像配好了。
                continue
            perms = []
            for item in group["perms"]:
                if item["codename"] == f"view_{model}" and (app, item["codename"]) in known:
                    view.append(item["codename"])
                if item["action"] in ("add", "change", "delete"):
                    write.append(item["codename"])
                perms.append(item)
            tree.append({"key": spec, "label": group["label"], "perms": perms})
        out[mid] = {"view": view, "write": write, "models": tree}
    return out




# ==================== 角色定义 ====================
# workshops: None = 不限；[] = 无（需在 Admin 里单独授权）
ROLES = {
    "采购员": {
        "menus": ["home","purchase_overview","purchase_demands","purchase_orders","suppliers","orders","products","wms_orders","inventory","task_pool"],
        "workshops": None,
        "perms": ["view_supplier","add_supplier","change_supplier","view_salesorder","view_product","view_inventory","view_warehouse","view_location","view_stockmovement"],
    },

    "系统管理员": {
        "menus": ALL_MENUS,
        "workshops": None,
        "perms": [
            "view_product", "add_product", "change_product", "delete_product",
            "view_machine", "add_machine", "change_machine", "delete_machine",
            "view_processroute", "add_processroute", "change_processroute",
            "delete_processroute",
            "view_salesorder", "add_salesorder", "change_salesorder",
            "delete_salesorder",
            "view_customer", "add_customer", "change_customer",
            "delete_customer",
            "view_supplier", "add_supplier", "change_supplier",
            "delete_supplier",
            "view_materialdispatch", "add_materialdispatch",
            "change_materialdispatch", "delete_materialdispatch",
            "view_workorder", "add_workorder", "change_workorder",
            "delete_workorder",
            "view_warehouse", "add_warehouse", "change_warehouse",
            "delete_warehouse",
            "view_location", "add_location", "change_location",
            "delete_location",
            # 立库几何参数（2026-11）：改它会**增删库位行**（apply 重建），
            # 属结构性变更，所以单独一项权限，不与"改仓库/库位"合并 ——
            # 给某人开"维护库位"不该顺带把整座立库的几何也交出去。
            "view_asrsrackconfig", "add_asrsrackconfig",
            "change_asrsrackconfig", "delete_asrsrackconfig",
            "view_inventory", "view_stockmovement", "add_stockmovement",
            "view_user", "view_group",
            # 账号与角色的**写**权限（2026-11-12 安全收紧）。
            # 之前只有 view_*：系统管理页能看、能改，但服务端判据只查登录，
            # 于是"看得见"被当成了"被授权"。现在 `RequireAccountAdminWrites`
            # 要 `auth.change_group`，而这一组权限是它的**声明来源** ——
            # 只给写口加闸、不给管理员发钥匙，等于把系统管理页直接锁死。
            # 六项一起给：add/change/delete 各有对应动作，缺一个就会出现
            # "能改不能删"这类界面上点得动、接口 403 的半截状态。
            "add_user", "change_user", "delete_user",
            "add_group", "change_group", "delete_group",
        ],
    },
    "生产主管": {
        "menus": ["purchase_overview","purchase_demands","purchase_orders", "home", "twin", "report",
                  "customers", "suppliers", "orders",
                  "workorders", "dispatches", "reports", "quality", "machines",
                  "wms_orders", "task_pool", "warehouse", "inventory", "movements", "mds",
                  # 立库 3D 视图（P3）：生产主管要回答"这座库还装得下吗"，
                  # 体量看 3D 比看 2D 网格快。同组菜单写在一起，见「仓管员」那条注释。
                  "asrs_3d",
                  "products", "routes",
                  "open", "open_ai",
                  # 孪生配置（2026-10-22）：给能管配置的角色，不只超管
                  "twin_config", "twin_assets", "twin_nodes", "twin_semantic",
                  "twin_scenes", "twin_jobs",
                  # 项目管理（2026-10-29）：生产主管要盯"哪张单卡在哪个阶段"，
                  # 这是他的"周会视角"。三个菜单一起给，缺一个都会让
                  # 侧边栏出现半截分组（同组菜单必须相邻，见「仓管员」的注释）。
                  "pm_projects", "pm_gantt", "pm_my",
                  # 2026-11-11 TOC 裁决3：管理者要能看见瓶颈屏（此前 ROLES 里 0 处引用，只有超管可见）
                  "production_screen", "toc_constraints", "lots", "move_tasks"],
        "workshops": None,
        "perms": [
            "view_product", "view_machine", "view_processroute",
            "view_salesorder", "add_salesorder", "change_salesorder",
            "view_customer", "view_supplier",
            "view_materialdispatch", "add_materialdispatch",
            "change_materialdispatch",
            "view_workorder", "add_workorder", "change_workorder",
            "view_dispatchlist", "add_dispatchlist", "change_dispatchlist",
            "view_qualityrecord", "add_qualityrecord", "change_qualityrecord",
            "view_warehouse", "view_location", "view_inventory",
            "view_stockmovement",
            # 立库几何参数（2026-11）：本角色的菜单里有 `asrs_3d` 与 `twin_config`
            # —— 立库编辑模式就长在那两页上。不给这四项 → 能进页面、按钮全灰，
            # 而现场只会说"我明明是主管，系统坏了"。
            # 判据：**能进到那一页的角色**才有；计划员/销售员/设备维护没有 asrs 菜单，
            # 补给他们等于把"改库位几何"（会删/加 Location 行）发给不看这页的人。
            "view_asrsrackconfig", "add_asrsrackconfig",
            "change_asrsrackconfig", "delete_asrsrackconfig",
        ],
    },
    "车间主任": {
        "menus": ["home", "twin", "report", "workorders", "scheduling", "dispatches", "reports",
                  "quality", "machines", "products", "production_screen", "toc_constraints",
                  "lots", "move_tasks"],
        "workshops": [],
        "perms": [
            "view_product", "view_machine", "view_processroute",
            "view_workorder", "change_workorder", "view_salesorder",
            "view_dispatchlist", "change_dispatchlist",
            "view_qualityrecord", "add_qualityrecord", "change_qualityrecord",
        ],
    },
    "计划员": {
        "menus": ["home", "report", "orders", "workorders", "dispatches",
                  "quality", "reports", "machines",
                  "wms_orders", "task_pool", "mds",
                  "products", "routes", "purchase_demands",
                  # 项目管理（2026-10-29）：计划员要按项目排产/盯交期
                  "pm_projects", "pm_gantt", "pm_my",
                  # 2026-11-11 TOC 裁决3：管理者要能看见瓶颈屏（此前 ROLES 里 0 处引用，只有超管可见）
                  "production_screen", "toc_constraints", "lots", "move_tasks"],
        "workshops": None,
        "perms": [
            "view_product", "view_machine", "view_processroute",
            "add_processroute", "change_processroute",
            "view_salesorder", "add_salesorder", "change_salesorder",
            "view_workorder", "add_workorder", "change_workorder",
            "view_dispatchlist", "add_dispatchlist", "change_dispatchlist",
            "view_qualityrecord",
            "view_materialdispatch", "add_materialdispatch",
            "change_materialdispatch",
        ],
    },
    "销售员": {
        "menus": ["purchase_demands", "home", "crm_overview", "crm_opportunities", "customers",
                  "suppliers", "orders", "products",
                  # 项目管理（2026-10-29）：客户年度项目常由销售发起
                  "pm_projects", "pm_gantt"],
        "workshops": None,
        "perms": [
            "view_product", "view_salesorder", "add_salesorder",
            "change_salesorder",
            # 销售员是录客户的人：能建、能改联系方式，但**不能删**——
            # 客户被订单引用后删不掉（PROTECT），给删除权限只会让用户
            # 反复撞到外键错误。停用走 is_active=False。
            "view_customer", "add_customer", "change_customer",
            "view_supplier",
        ],
    },
    "机台长": {
        "menus": ["home", "workorders", "dispatches", "reports", "machines", "mds"],
        "workshops": [],
        "perms": [
            "view_product", "view_machine", "view_workorder",
            "change_workorder",
            "view_dispatchlist", "change_dispatchlist",
            "view_materialdispatch", "add_materialdispatch",
        ],
    },
    "仓管员": {
        # ⚠ 同组菜单必须写在一起：api_nav 是按"组首次出现"聚合的，
        #   若把 products（产品与工艺）夹在 movements 和 mds（仓储与调度）之间，
        #   同一个组会被拆成两处，mds 被甩到 products 之后 ——
        #   于是 me.menus 与 nav.groups 顺序不一致（集合相同、顺序不同）。
        # 2026-10-21 加 storage_equipments（用户要求仓管员能看设备台账）：
        # 仓管每天要对着立库设备安排出入库，不知道"哪台提升机在哪"就只能靠问人。
        "menus": ["purchase_orders", "home", "report", "wms_orders", "inventory", "task_pool", "movements",
                  "warehouse", "wms_grid", "asrs_3d", "storage_equipments", "mds", "products", "lots", "move_tasks"],
        "workshops": None,
        "perms": [
            "view_product", "view_warehouse", "add_warehouse",
            "change_warehouse", "view_location", "add_location",
            "change_location", "view_inventory", "view_stockmovement",
            "add_stockmovement",
            "view_materialdispatch", "add_materialdispatch",
            "change_materialdispatch",
            # 立库配置（2026-11-12 用户裁定）：
            #   · view   —— 仓管要能看参数与两个仓库视图；
            #   · change —— **保留**：库位损坏/锁定、以及 3D 页「编辑参数」都走它，
            #               这是仓管每天要做的运维动作（拿掉会挡住"标记某格坏了"）；
            #   · delete —— 保留（软删一座空库，属仓管能判断的事）；
            #   · add    —— **收回**。用户原话：「新增作为单独的权限，需要管理员配置；
            #               不是所有用户都能看到」。新增一座库是规划动作，不是日常运维：
            #               新建即出现在两个菜单的下拉里，且会带一套空库位等着建。
            #               现场要放开，由管理员在「角色权限」里勾 add_asrsrackconfig。
            #
            # ⚠ 只改这里对**已存在**的角色不生效（sync_roles 有意不覆盖既有角色，
            #   见该函数注释）。存量环境要执行一次：
            #     manage.py sync_roles --revoke 仓管员:add_asrsrackconfig
            "view_asrsrackconfig",
            "change_asrsrackconfig", "delete_asrsrackconfig",
        ],
    },
    # 2026-10-21 新增（用户要求"设备维护要能看台账"）。
    # 原来没有这个角色，设备维护的活只能挂在「机台长」下 —— 但机台长是
    # **生产**角色（报工、开工），把"设备维修"塞进去等于让同一批人对
    # 设备状态和自己报的产量同时负责，追责时分不清。
    # 这个角色只给三样：设备台账（看+改规格）、任务与设备、总览。
    # 不给生产菜单：维修工不需要报工，给了反而会误报。
    "设备维护": {
        "menus": ["home", "storage_equipments", "task_pool"],
        "workshops": None,        # 设备不按车间授权：一台坏机全厂都要知道
        "perms": [
            "view_wcsequipment", "change_wcsequipment",
            "view_equipmentalarm", "view_warehouse", "view_location",
        ],
    },
    "只读访客": {
        "menus": ["home", "twin", "report",
                  "customers", "suppliers", "orders",
                  "workorders", "machines",
                  "inventory",
                  # 立库 3D 视图（P3）：3D 这一路的**主要观众就是客户/来访者**
                  # （§1.7："厂长/客户 对外展示"）。只读角色看得见、改不了任何东西。
                  "asrs_3d",
                  "products",
                  "open", "open_ai",
                  # 孪生配置（2026-10-22）：给能管配置的角色，不只超管
                  "twin_config", "twin_assets", "twin_nodes", "twin_semantic",
                  "twin_scenes", "twin_jobs",
                  # 项目管理（2026-10-29）：只读访客能看项目与甘特；
                  # 写操作由 READONLY_ROLES 在**服务端**挡（前端藏按钮不算）。
                  "pm_projects", "pm_gantt"],
        "workshops": None,
        "perms": ["view_product", "view_machine", "view_salesorder",
                  "view_customer", "view_supplier", "view_materialdispatch",
                  "view_workorder", "view_inventory", "view_warehouse",
                  "view_location", "view_stockmovement"],
    },
    # 运维工程师（2026-10-26 用户要求）：只干"这套系统本身"的活。
    #
    # menus 只有 home + ops（首页 + 系统运维）：运维要看的是主机、服务、数据库，
    #   不是工单和库存。**刻意不给**任何业务菜单 —— 给了就会有人用它顺手查生产数据，
    #   而那个账号本该只属于 IT。
    # workshops: **[]（无）**而不是 None。None 在 `visible_workshops()` 里表示
    #   "不限车间"，等于这套账号通过 API 能看到全厂业务数据；[] 才是"一个车间都看不到"。
    #   菜单藏起来只是 UI 行为，接口层必须自己挡住（本项目一直这么要求）。
    # perms: 空 —— 运维对业务模型没有任何权限。
    "运维工程师": {
        "menus": ["home", "ops"],
        "workshops": [],
        "perms": [],
    },
}


# ==================== 同步与查询 ====================
def sync_roles():
    """把角色定义同步到 Group（幂等，可反复执行）"""
    from django.contrib.auth.models import Permission

    created = []
    for name, cfg in ROLES.items():
        group, is_new = Group.objects.get_or_create(name=name)
        if is_new:
            created.append(name)
        # 只给**新建**的角色写权限，已存在的不动。
        #
        # 为什么改（原来是无条件 set）：
        # 系统管理页现在可以编辑角色权限。如果这里每次 seed 都无条件覆盖，
        # 用户在页面上调好的权限下次跑种子就没了 —— 那个页面就成了摆设，
        # 而且用户会以为"我改的没保存"，比没有这个页面更糟。
        #
        # 代价：改了 ROLES 里的权限声明后，已存在的角色不会自动跟进。
        # 这是有意的取舍 —— 显式重置比"悄悄覆盖"安全。
        if is_new:
            group.permissions.set(
                Permission.objects.filter(codename__in=cfg["perms"]))
    return created


def role_config(name):
    """一个角色的**有效配置**：数据库行 → 代码声明 → None（2026-11-12）。

    返回值固定四键：`menus` / `workshops` / `readonly` / `source`。
    `source` 只用于排查（"我改了菜单为什么不生效" → 看它来自 db 还是 code）。

    ## 为什么要有这一层

    在这之前，"角色能看哪些菜单"只写在下面的 `ROLES` 字典里 —— 那是代码。
    页面上新建的角色查不到自己的条目，菜单回落成 `["home"]`，于是
    「能建、能授权、但只看得见一个菜单」，且**不报错**。
    改成"表优先、代码兜底"之后，新增角色才可能真的可用，而已有 11 个角色
    在没有表行时读到的东西与改动前逐字一致（`source == "code"`）。

    ## 为什么每次调用都可能查库

    这个函数在中间件里被调（每个请求），看上去该缓存。实测不值：
    角色名数量在 1～3 之间（`user.groups` 通常只有一个），一次
    `RoleProfile.objects.filter(name=...)` 走 unique 索引；而缓存要处理
    "管理员刚在页面上改完，别人刷新生效"的失效时机，做错的代价是
    **改了菜单不生效且查不出来**——比一次索引查询贵得多。
    """

    if not name:
        return None

    declared = ROLES.get(name)
    from common.models import RoleProfile

    row = RoleProfile.objects.filter(name=name).first()
    if row is not None:
        return {
            "menus": list(row.menus or []),
            "workshops": row.workshops,
            "readonly": bool(row.readonly),
            "source": "db",
        }
    if declared is not None:
        return {
            "menus": list(declared.get("menus") or []),
            "workshops": declared.get("workshops"),
            "readonly": name in READONLY_ROLES,
            "source": "code",
        }
    # 既没表行、也不在代码声明里：这是一个"只在 Django admin 里手建过"的组。
    # 不返回默认权限 —— 默认给什么都是猜的，而"猜成不限车间"是放权事故。
    return None


# ==================== 部门 → 默认角色（预填模板） ====================
#
#: 新建账号时按部门预填的角色名。**这是种子默认值，不是唯一来源** ——
#: 页面上改过就以 `DeptRoleTemplate` 表行为准（与 `ROLES` / `RoleProfile`
#: 同一套"表优先、代码兜底"口径）。
#:
#: ## 为什么用**部门编码**做键，不用部门名
#:
#: 部门名会改（"工艺部/研发部" 这个名字就带了一个斜杠，说明它改过至少一次），
#: 而 `OrgUnit.code` 是锚点。用名字做键的后果是：改一次部门名，模板静默失效，
#: 而界面上只会看到"这个部门没有默认角色"。
#:
#: ## 为什么有 6 个部门是空列表
#:
#: 因为 11 个角色里**真的没有**财务岗、人事岗、行政岗、工艺岗。
#: 显式写 `[]` 而不是不写：写下来才能和"这个部门还没配过模板"区分开 ——
#: 前者是**已知的业务缺口**（界面显示"暂无推荐角色，请先在角色权限里建一个"），
#: 后者是"还没人填"。
#:
#: ## 反向看：哪几个角色没有任何部门默认给
#:
#: 销售员、采购员、系统管理员、只读访客 —— 前两个对应组织架构里
#: **没有销售部/采购部**；系统管理员是超管级角色（不该随部门默认下发），
#: 只读访客是演示/审计用，也不该自动给一个部门的每个新人。
#: `dept_template_overview()` 会把这份清单算出来给界面提示。
DEPT_ROLE_TEMPLATES = {
    # 生产部管 4 个车间：主管看全局、主任管现场、机台长管单机
    "D-PROD": ["生产主管", "车间主任", "机台长"],
    "D-WH": ["仓管员"],
    "D-PMC": ["计划员"],
    "D-EQP": ["设备维护"],
    # IT 部给「运维工程师」而不是「系统管理员」：后者能改角色、能删库，
    # 属于"要单独点名授予"的权限，不能因为"这个人在 IT 部"就自动给。
    "D-IT": ["运维工程师"],
    # 以下 6 个部门暂无对应岗位角色（见上面注释）
    "D-TECH": [],
    "D-GM": [],
    "D-FIN": [],
    "D-HR": [],
    "D-ADM": [],
    "D-STR": [],
}


def dept_role_template(code):
    """一个部门的**有效默认角色**：数据库行 → 代码声明 → 空（2026-11-12）。

    返回固定三键：`roles`（角色名列表）/ `source`（db|code|none）/ `note`。

    ## 为什么 `[]` 也要带 source

    界面上"这个部门没有默认角色"有两种成因，处理方式完全不同：

      · `source="code"` 且 `roles=[]` → **业务缺口**：这个部门确实没有现成岗位角色，
        该去角色权限页建一个。界面要给这个引导。
      · `source="none"`              → **还没配**：组织架构新加了部门，没人填模板。
        界面要给"去设置"的引导。

    两种都返回 `[]` 的话，界面只能说"无"，用户不知道下一步做什么。
    """
    if not code:
        return {"roles": [], "source": "none", "note": ""}

    from common.models import DeptRoleTemplate

    row = DeptRoleTemplate.objects.filter(org_code=code).first()
    if row is not None:
        return {"roles": list(row.roles or []), "source": "db",
                "note": row.note or ""}
    if code in DEPT_ROLE_TEMPLATES:
        return {"roles": list(DEPT_ROLE_TEMPLATES[code]), "source": "code",
                "note": ""}
    return {"roles": [], "source": "none", "note": ""}


def dept_template_overview():
    """全量部门模板 + 反向清单，给配置界面用（一次算完，避免前端自己汇总）。

    返回 `{"depts": [...], "unused_roles": [...], "known_roles": [...]}`：

      · `depts`        —— 每个部门的有效模板（含 `source`）
      · `unused_roles` —— 没有被**任何**部门默认引用的角色
      · `known_roles`  —— 存在的角色名（前端勾选清单，来自 Group ∪ ROLES，
                          不能只读一边：页面新建的角色只在 Group 里，
                          代码声明的角色可能还没 sync 成组）

    ## 为什么 `unused_roles` 值得算

    它是一份**组织与角色的缺口清单**：销售员与采购员没被任何部门引用，
    因为组织架构里没有销售部、采购部。这个信息放在这一页，
    管理员一眼就能看出"要么建部门、要么这些角色靠手工给"。
    """
    from django.contrib.auth.models import Group

    from mdm.models import OrgUnit

    depts = []
    used = set()
    for unit in OrgUnit.objects.filter(kind="dept").order_by("code"):
        tpl = dept_role_template(unit.code)
        used |= set(tpl["roles"])
        depts.append({
            "org_code": unit.code,
            "name": unit.name,
            "roles": tpl["roles"],
            "source": tpl["source"],
            "note": tpl["note"],
        })

    known = sorted(set(ROLES.keys()) | set(
        Group.objects.values_list("name", flat=True)))
    return {
        "depts": depts,
        "unused_roles": [r for r in known if r not in used],
        "known_roles": known,
    }


def visible_workshops(user):
    """当前用户可见车间 code 集合；None = 不限（管理层）。

    ## 2026-11-13：与中间件共用**同一份**判据

    以前这里会把角色里硬编码的 `workshops` 并进 `UserWorkshop` 的结果，
    而 `common/middleware.resolve_workshops()` 只读授权表 —— 两处口径
    不一致时，界面与数据过滤会各说一套且不报错。现在统一委托
    `common.workshop_scope.resolve_user_workshops()`：

      超管 / 管理层 -> None；显式授权行 -> 例外覆盖；
      无授权行 -> 从 `Employee.org_unit` 派生（调岗即改范围）；
      最后回落角色声明。

    `user_profile()` 的 `workshops` 出参也走这里，所以前端车间下拉
    和 `scoped()` 过滤看到的是同一组车间。
    """
    from common.workshop_scope import resolve_user_workshops

    return resolve_user_workshops(user)


def can_edit(user, menu_id):
    """该用户能否在指定菜单做写操作"""
    if user.is_superuser:
        return True
    names = set(user.groups.values_list("name", flat=True))
    if names & READONLY_ROLES:
        return False
    return any(menu_id in ROLES.get(n, {}).get("menus", []) for n in names)


def _all_perms():
    """所有业务模型权限 codename（供超管）

    ⚠ app 列表必须与 `user_profile()` 里那一份**同步**（2026-10-22 加了 "twin"，
      2026-10-29 加了 "pm"）。
      超管走的是 ALL_MENUS + 本函数这条路径，**不是** ROLES：
      少一个 app ⇒ 超管登录后 permissions 里没有 `twin.*` ⇒
      /admin/twin/ 的按钮全灰、孪生接口 403 —— 而菜单**看得见**，
      现场的第一反应一定是"我明明是管理员，系统坏了"。
    """
    from django.contrib.auth.models import Permission

    return list(Permission.objects.filter(
        content_type__app_label__in=["mdm", "om", "mes", "wms", "twin", "pm"]
    ).values_list("codename", flat=True))


def _apply_menu_layout(menu_list):
    """把「菜单配置」里的**改名**与**一级分组顺序**应用到菜单清单上。

    为什么在 `user_profile()` 里做，而不是让前端自己套：
      侧边栏、页面标题、面包屑、页签标题都从 `/api/me/` 的 menus 取名字。
      让前端套等于每个消费方都要记得套一次 —— 而"记得"这个前提在本项目
      已经失效过很多次（菜单 5 处同步、hint 两处拼接）。
      在这里套一次，全部下游自动一致。

    ⚠ **只改显示名，不动 id**：id 是权限白名单、深链、PAGES 键的锚点。
    ⚠ 读一次单行配置 = 每个请求多一次查询。可接受（单行、无 join），
      但不要再往里加"按用户"的个性化 —— 那会变成 N 次。

    分组顺序的规则（与「组内顺序」同一套语义）：
      配过的按配置排；**没配过的按代码里的原始顺序排在后面**。
      这样新增一个分组不会凭空插到菜单最前，用户不会以为"顺序又乱了"。
    """
    try:
        from common.models import MenuLayout
        cfg = MenuLayout.load()
    except Exception:
        return menu_list          # 表还没迁移完时不要让登录直接 500

    titles = cfg.titles or {}
    group_order = cfg.group_order or []

    if titles:
        gmap = {k[len("group:"):]: v for k, v in titles.items()
                if isinstance(k, str) and k.startswith("group:") and v}
        for item in menu_list:
            new_title = titles.get(item["id"])
            if isinstance(new_title, str) and new_title.strip():
                item["title"] = new_title.strip()
            k = item.get("group_key") or item["group"]
            if k in gmap:
                item["group"] = gmap[k]

    if group_order:
        rank = {g: i for i, g in enumerate(group_order)}
        # 稳定排序：同组保持原顺序；没配过的组用 100000+原始下标（排在最后）
        # ⚠ 用 group_key 排序，不用 group —— group 可能已被改名，
        #    而 group_order 里存的是原名；用 group 会导致"改名的组永远排到最后"。
        raw = {}
        for i, item in enumerate(menu_list):
            raw.setdefault(item.get("group_key") or item["group"], i)
        menu_list.sort(key=lambda it: rank.get(
            it.get("group_key") or it["group"],
            100000 + raw.get(it.get("group_key") or it["group"], 0)))

    return menu_list


def user_profile(user):
    """生成 /api/me/ 的响应体：角色 / 权限 / 菜单 / 可见车间"""
    names = list(user.groups.values_list("name", flat=True))
    is_super = user.is_superuser

    if is_super:
        menus = list(ALL_MENUS)
        # app 列表与 _all_perms() 的 filter 必须一致（两处都加了 "twin"，2026-10-22；
        # 2026-10-29 两处同时加了 "pm"）
        perms = sorted({f"{app}.{c}"
                        for app in ("mdm", "om", "mes", "wms", "twin", "pm")
                        for c in _all_perms()})
        readonly, workshops = [], None
    else:
        menus, perms, readonly = [], set(user.get_all_permissions()), []
        is_readonly = False
        for n in names:
            # 走 role_config：库里有角色配置行时以行为准，否则回落 ROLES。
            # 页面新建的角色没有 ROLES 条目，只有这条路能拿到它的菜单。
            cfg = role_config(n)
            if not cfg:
                continue
            menus += [m for m in cfg["menus"] if m not in menus]
            is_readonly = is_readonly or cfg["readonly"]
        if not menus:
            # 一个菜单都没有的人（新角色的初始状态）给「生产总览」当落地页：
            # 直接给空白侧边栏会让人以为登录失败；给全部菜单等于默认放权。
            menus = ["home"]
        if is_readonly:
            readonly = list(menus)
        workshops = visible_workshops(user)

    menu_list = [
        {"id": m, "title": MENUS[m][0], "group": MENUS[m][1],
         # group_key = **分组原名**（永不被改名覆盖）。
         # 为什么必须单独给一个字段：分组改名之后 `group` 里已经是新名字，
         # 而"分组顺序"和"分组改名覆盖表"用的键都是原名 —— 前端没有原名就没法对账，
         # 表现为"改了组名，刷新后顺序乱了 / 组名又变回去了"。
         "group_key": MENUS[m][1],
         "icon": MENUS[m][2], "readonly": m in readonly}
        for m in menus if m in MENUS and m != 'twin_config'
    ]

    menu_list = _apply_menu_layout(menu_list)

    return {
        "id": user.pk,
        "username": user.get_username(),
        "display_name": user.get_full_name() or user.get_username(),
        "email": user.email,
        "is_superuser": is_super,
        "is_staff": user.is_staff,
        "roles": names,
        "permissions": perms,
        "menus": menu_list,
        "workshops": sorted(workshops) if workshops is not None else None,
        "workshops_all": workshops is None,
    }
