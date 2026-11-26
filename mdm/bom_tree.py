"""BOM 展开树：把 ``Bom`` 的 ``parent``/``path`` 结构摊成一棵可渲染的 JSON 树。

契约：``report/bom_tree_contract.md``（任务 #7 重做版；取代作废的产品分类树那份）

    GET /api/v1/mdm/boms/tree/    一棵总树（成品袋 → 成品 → 半成品 → 原料）

## 这棵树的三类节点（契约 §0.1，别自己发明第四种）

| kind      | 是什么                       | 带用量 | 可展开 |
|-----------|------------------------------|--------|--------|
| ``group`` | 虚拟根（"成品袋"），不是表行 | 否     | 是     |
| ``product`` | 一个成品（``product_type=finished``） | 否 | 是 |
| ``bom``   | **一条 ``Bom`` 行**（子件 + 用量 + 损耗率） | 是 | 仅当挂了 ``material`` |

**为什么节点是 ``Bom`` 行而不是 ``Product``**：用量是"**某父下的用量**"。
1 个立体袋用 0.8 m 布、1 个背心袋用 0.45 m 布 —— 同一个布在两个父下用量不同。
把用量挂在 ``Product`` 上，全厂就只能有一个用量，物理上就是错的（契约 §0.1）。

## 五条不可动摇的规则

1. **用量只对它的父生效，永不跨层相加、永不汇总到上层。**
   ``counts`` 里只给条数，**一个数量字段都不给** —— 跨单位求和
   （个 + m + kg）和"跨 4 种计量单位算达成率 = 1.7%"是同一个错。
2. **同一个 ``product_id`` 在树里可能出现多次，``repeat_of`` 指向首次出现的
   ``path``**，且**仍然继续展开**（折叠掉的话"这个成品用了几种料"就数不出来）。
   ⚠ 合法的重复**只发生在跨产品**（布既在立体袋下、也在背心袋下）。
   **同一个产品内**同一物料出现两次是「父子双挂」，罚则见规则 5。
3. **环与深度两头挡**：DB 只能拦"自己引用自己"，``A→B→A`` 拦不住；
   展开时用 ``chain``（当前祖先链上的 product_id 集合）判断环，
   遇到环就停住、标 ``cycle``、出 ``bom_cycle`` 警告。
   坏法的后果不是报错，是**递归把进程打死**，在墙屏上表现为整块屏白了。
4. **两种现实不许压成一个值**：树按可见产品剪枝，但"只有 3 个成品"和
   "有 20 个成品你只能看 3 个"必须可区分 —— 所以有
   ``warnings.scope_filtered.hidden_products``；深度/节点撞上限时
   ``axis.truncated=true``，与"这就是全部"是两种可见状态。
5. **同一产品内同一物料只许出现一次**（父子双挂，契约 §2.3）。
   布在"淋膜"这一层已经被消耗掉，袋消耗的是淋膜布；若袋又直接吃一次布，
   同一批布被算两遍 —— **MRP 需求翻倍、采购照它下单**，而界面上只是多一条枝。
   树接口把这种情况报成 ``material_double_hang`` 错误，审计也单独扫一遍。

## 为什么一次全量给（不懒加载）

今天 4 行、补完演示数据约 100 行 ≈ 20 KB。懒加载不只是多几次往返：
前端要能画出 ``repeat_of`` 标注，那需要**同时**知道两个出现位置；
而且每次点击都会让"树上的数"和"列表里的数"来自不同时刻（空间树踩过这坑）。
换方案的触发条件写死：``bom_rows > 3000`` 或单树响应 > 600 KB（契约 §4）。

## SQL 条数

``build_payload()`` 固定 **3 条**：产品全量 / 可见产品 id / BOM 行。
不随节点数增长（T11）。权限只走 ``scoped()`` 这一处 —— 绝不在这里
自己写 ``workshop in shops``，否则 R0（``workshop=''`` 全厂共用）的语义
就出现了第二份实现，两边迟早各错一次。
"""

# ============================================================================
# ⚠ 唯一事实源声明
#
# 告警的 `severity` / `category` / `action` / `message` **只在本文件的
# `SEVERITY` 与 `CODE_MESSAGES` 两个字典里定义**。契约文档、前端映射表、
# 测试白名单都只能**引用**这里的字面量，不许复制一份自己维护 ——
# 本轮所有的漂移（种子数据、双挂判据、severity 两义、code 两种级别）
# 全部始于"同一个事实写两遍，然后改了一处"。
#
# 历史教训：本文件曾经在同一处**定义了两遍 `SEVERITY`**（旧版是字符串值、
# 新版是三元组），Python 后定义覆盖前定义，于是旧表成了**死码**：
# 读代码的人照旧表理解（以为 severity 有 boundary/defect），而运行时用的是
# 新表；真要有人在两处之间引用它，就会拿到字符串、在解包处崩在 300 行之外。
# 这就是为什么"只留一份"不是整洁癖，是**排障成本**。
# ============================================================================

import hashlib
import json
from collections import defaultdict
from decimal import Decimal

from common.enums import Workshop
from common.scope import scoped, visible_workshops
from mdm.models import (Bom, Machine, ProcessRoute, ProcessStep, Product,
                        ProductType)

# ---- 上限（契约 §3.3 硬规则 3）----
# 深度上限 8：用户说的"三级"是**当前业务深度**，不是结构约束（P4 裁决）；
# 但"允许任意层"不等于"允许无限层" —— 一个录入错误造成的 30 层链
# 会让响应体炸开，而责任方是数据不是接口。
MAX_DEPTH = 8
MAX_NODES = 5000

ROOT_LABEL = "成品袋"
# 只做缩进提示用；**数组长度没有任何含义**（契约 §3.2 的警告）：
# 立体袋是 4 层、背心袋是 3 层，同一页会出现不同深度。前端只能拿
# `level` 做缩进，不能按 level 去这里取标签 —— 4 层的产品会取到 undefined。
LEVEL_LABELS = ["成品", "半成品/组件", "半成品/原料", "原料"]

# 胶复合路线的标志物料前缀（规格 §5 陷阱 4）：淋膜用 **PE 粒子**，
# 胶复合用 **PE 薄膜 + 胶水**。同一个产品的 BOM 里两类同时出现，
# 说明料单挂错了工艺（现有 4 行正是这样，契约 §9 R6）。
COMPOSITE_CODE_PREFIXES = ("M-FILM", "M-GLUE")
# 淋膜级 PE 原料：走胶复合的产品不该直接吃它（A2 的反方向）
COATING_PE_CODE = "M-PE-01"

# **设计上不做**的产品（不是"漏配数据"）。
#
# 为什么必须单独一个名单：这类产品在数据上和"缺陷"长得**一模一样**
# （都是"没路线、没 BOM"）。混在 `route_missing` / `bom_missing` 里，
# 将来清缺陷的人会去清一个不该清的东西 —— 清错比漏清更难发现。
#
# ⚠ 措辞纪律：只描述**我方边界**，不替甲方下结论。
#   ❌ "吨袋不做" —— 我们不知道甲方做不做（无纺布吨袋确实存在）
#   ✅ "本系统工艺枚举无拉丝/圆织，无法表达其工艺"
# 要扩这个名单是**业务决策**，别在代码里顺手加 —— 加错就等于把真缺陷藏起来。
OUT_OF_SCOPE_REASON = ("吨袋类：基材是 PP 编织布（扁丝 → 圆织）+ 织带吊带，"
                       "本系统工艺枚举里没有拉丝/圆织，也没有「扁丝」这个半成品，"
                       "无法表达其工艺")
OUT_OF_SCOPE_NOTE = ("[需甲方确认] 本期演示范围不含；"
                     "若甲方也做无纺布吨袋，这批要改回 in-scope")
OUT_OF_SCOPE = {
    # 045 是业务最早点名的那款，109/110 同族同因（spec 都是吨级 FIBC 尺寸）
    "P-DD-005": OUT_OF_SCOPE_REASON,
    "P-DD-109": OUT_OF_SCOPE_REASON,
    "P-DD-110": OUT_OF_SCOPE_REASON,
}
OUT_OF_SCOPE_CODES = set(OUT_OF_SCOPE)

KIND_GROUP = "group"
KIND_PRODUCT = "product"
KIND_BOM = "bom"


# ==================== 取数（固定 5 条 SQL） ====================
def load_data():
    """一次拉齐"产品全量 + 可见产品 id + BOM 行 + 有路线的产品 + 有设备的车间"。

    共 5 条 SQL，**全部与节点数无关**（T11 保护的就是这一点）：

    * 产品**全量**：树上要显示子件的名字/车间（``bom`` 节点的 label 与
      ``workshop`` 都来自它的 ``material``），若只取可见产品，看不见的半成品
      会变成"没有名字的空标签" —— 那比显示名字更糟，因为看不出是自己没权限；
    * 可见 id 走 ``scoped()``：这是**唯一**的权限来源（规则 R0 与产品列表
      同一个函数算出来）。车间过滤在 Python 侧做，所以不增加 SQL 条数；
    * BOM 行全量：行数就是树的大小，本来就是必须读的；
    * **有工艺路线的产品 id**：给 ``route_missing`` 警告（覆盖率只有 7/35，
      "这个产品没工序"和"BOM 缺数据"长得一样，必须能区分）；
    * **有设备的车间**：给 ``workshop_no_machine`` 警告（``composite`` 车间
      0 台机，复合工艺排不了产 —— 这是设备台账的缺口，不是 BOM 的错，
      但它会让评审把两件事混成一件）。

    为什么这两项要一次查完而不是按产品循环查：那就变成 N 条 SQL 了，
    正是 T11 要挡的"N 个节点 N 次查询"。它们是**集合**，不是逐节点事实。
    """
    products = list(Product.objects.all())
    visible_ids = set(scoped(Product, "workshop").values_list("pk", flat=True))
    rows = list(Bom.objects.all())
    routed_ids = set(ProcessRoute.objects.values_list("product_id", flat=True))
    machine_workshops = set(
        Machine.objects.exclude(workshop="").values_list("workshop", flat=True))

    # 工艺路线的工序（按产品）：»料单和工艺对不对得上« 的判据。
    # 为什么要 ProcessStep 而不是 ProcessRoute：路线本身只是一张表头，
    # "这道产品走淋膜还是走复合"写在工序的 workshop 上。
    #
    # ⚠ **名字也要取**：`workshop` 只回答"这道工序在哪干"，回答不了
    # "有没有这道工序"。只读 workshop 的代码会把"淋膜工序的车间漏填"
    # 解释成"该产品不走淋膜"，然后静默放行 —— 所以这里把 name 一起取回来。
    steps_by_product = defaultdict(list)
    for row in (ProcessStep.objects
                .order_by("route__product__code", "seq")
                .values("route__product__code", "name", "workshop")):
        steps_by_product[row["route__product__code"]].append(
            (row["name"] or "", row["workshop"] or ""))

    return {
        "products": products,
        "visible_ids": visible_ids,
        "rows": rows,
        "routed_ids": routed_ids,
        "machine_workshops": machine_workshops,
        "steps_by_product": dict(steps_by_product),
    }


def _row_path(row):
    """行在树里的结构标识。

    ``path`` 为空说明这行没走过 ``save()``（历史数据未回填，或将来有人用
    ``bulk_create`` 绕过了它）。此时**兜底**给一个 ``B{id}/``，
    而不是让所有节点共用空串 —— 空串会让前端的"稳定 key"全撞在一起
    （React/Vue 的 key 重复，表现是节点乱跳，且没有任何报错）。

    兜底**不写库**：读接口不该有副作用，写库是 ``save()`` 与迁移的事。
    真存在这种行时，``check_bom_tree`` 会把它报成 I1 违规。
    """
    return row.path or f"B{row.pk:06d}/"


def _dec(value, places=3):
    """Decimal → 定长字符串。

    为什么用字符串下发而不是 float：``0.1 + 0.2 != 0.3``，用量是要拿去
    乘以产量的数字，前端也不该再做浮点运算（契约 §3.3 字段表要求 string）。
    """
    return f"{value:.{places}f}"


# ---------------------------------------------------------------
# warnings 的**统一信封**（每个 code 的形状必须一样）
#
# 为什么要有 severity：前端要么按语义排序，要么硬编码一张 code→等级的表 ——
# 后者是**第三份事实**（接口一份、契约一份、前端代码一份），而本轮已经因为
# "同一事实写两遍"漂移过两次。所以等级由接口给，前端只按 severity 排序。
#
# ---------------------------------------------------------------
# 告警的三个"人/机"字段（各管一件事，不许一个字段两种用途）
#
#   severity  机器用，**封闭集**：error / warn / info
#             —— CI 判红、UI 选颜色、排序，都只看它
#   category  人读的归类（封闭集）：缺陷 / 缺数据 / 主数据 / 不适用 / 范围外 / 诊断
#             —— 用来分组、写标签，不用来判红
#   action    人读的**动词短语**：该去动哪儿
#
# 为什么必须拆开：`severity` 被机器消费（"error 就红"），而"这不是缺陷、
# 别去改 BOM"是**给人的语义**。一个字段两种用途，最后一定会被合并成松的
# 那一种 —— 本轮已经因为同一个模式改过 7 次（A4 两义、M-PE-01 两牌号、
# `—` 四义、null/0、V1 两种单位结构、code 两种级别…）。
#
# 判据：**机器字段的取值必须是封闭清单**；一旦允许自由取值，就等于没有这个字段。
#
# 特别是 `action`：它是唯一能阻止"把本来正确的数据改成迁就错模板"的东西，
# 所以写明确的动词短语，不写"请检查"。
# 工艺里的凹印工序名，与油墨料编码前缀。
# 这两个字符串是审计判据的输入：工序名改了、油墨编码改了，都要同步这里，
# 否则这条检查会**静默变成永不命中**（列表为空 → 一条都不报）。
PRINT_STEP_NAME = "凹印"
INK_CODE_PREFIX = "M-INK"

SEVERITY = {
    # —— 缺陷：数据错了，要改数据（CI 应红）——
    "material_double_hang": ("error", "bom_defect",
                             "删掉重复的那一行（该物料在这一层之前已被消耗）"),
    "route_bom_mismatch": ("error", "bom_defect",
                           "把该物料改挂到走对应工艺的产品下，不要改路线去迁就料单"),
    "bom_cycle": ("error", "bom_defect", "拆掉环上的一条引用"),
    "multiple_bom_roots": ("error", "bom_defect", "删掉多余的根行，每个产品只保留一个"),
    "leaf_code_matches_product": ("error", "bom_defect",
                                 "给该物料建半成品 Product，并把这一行改挂 FK"),
    "bom_cross_product": ("error", "bom_defect", "把该行的父节点改回它自己所属的产品"),
    # 有凹印工序、BOM 里却没有油墨料：**报工倒扣时扣 0，而且不报错**。
    # 归到 bom_defect（不是 master_data）：工艺是对的，缺的是料单那一行。
    "print_without_ink": ("warn", "bom_defect",
                          "给该产品 BOM 补一条凹版油墨（M-INK-02）"),
    # —— 缺数据：逐条能补的待办 ——
    "bom_missing": ("warn", "missing_data", "给该产品录 BOM"),
    "route_missing": ("warn", "missing_data", "补该产品的工艺路线（不影响 BOM 查看）"),
    # —— 主数据：不是 BOM 的错，要动的是别处 ——
    "workshop_no_machine": ("warn", "master_data", "补设备台账，或明确该工序外协"),
    "route_template_mismatch": ("warn", "master_data",
                                "不要改 BOM；改工艺路线模板（补制布工序）"),
    # —— 缺料：业务状态，不是数据缺陷（**当前无生产者，见下方说明**）——
    "material_shortage": ("warn", "missing_data",
                          "补料或调整计划；若长期缺料请核对 BOM 用量"),
    # —— 不适用：这个产品本来就不过这道工序（正常）——
    # ⚠ 这个 category 曾经叫 `unknown_judgement`（"判不了"），而它唯一的成员
    # 是"**已知不适用**"—— 名字与成员相反。改名的理由：
    #   "不适用"= 我们知道它不需要判断，用户什么都不用做；
    #   "判不了"= 我们看不见，得先去补信息（那种情况归 `missing_data`，
    #            因为它的动作就是"补字段"）。
    # 为什么不新增第 7 个 category：那会留下一个**今天没有任何成员**的分类，
    # 而空分类就是死词汇 —— 和刚删掉的那份死 SEVERITY 表是同一类东西。
    "route_process_not_applicable": ("info", "not_applicable",
                                     "无需处理：该路线本来就不含淋膜/复合工序"),
    # —— 判不了：路线说要淋膜，但车间字段认不出（**数据缺陷**）——
    "route_process_unreadable": ("warn", "missing_data",
                                 "补齐该工序的车间字段（或确认该工序是否该存在）"),
    # —— 范围外：设计上不做 ——
    "product_out_of_scope": ("info", "out_of_scope", "无需处理"),
    # —— 结构诊断 ——
    "scope_filtered": ("info", "diagnostic", "无需处理"),
    "depth_limit": ("info", "diagnostic", "无需处理"),
    "node_limit": ("info", "diagnostic", "无需处理"),
}

# 每个 code 的**人话文案**（前端直接用，不必自己维护一张 15 条的映射表）
#
# ⚠ `message` 里**已经含真数**（"26 个产品尚未维护…"）。
#   所以 UI 正文不要再插 count（会变成"26 个…（26）"）；
#   `count` 只用于短徽标 / 排序 / 阈值判断 —— 两者分工，不要互相插值。
CODE_MESSAGES = {
    # —— 缺陷 ——
    "material_double_hang":
        "同一物料在同一棵 BOM 里出现了两次（父子双挂），会让采购需求翻倍",
    "route_bom_mismatch":
        "料单里的物料与产品的工艺路线不符（这一行挂错了工艺）",
    "bom_cycle": "BOM 存在循环引用（A 用 B、B 又用 A），展开已在该节点停止",
    "bom_missing": ("{count} 个产品有工艺路线但本期未配 BOM"
                    "（点开是空树，属正常，不是加载失败）"),
    "multiple_bom_roots": "{count} 个产品有多个 BOM 根行，页面只画得出其中一棵",
    "leaf_code_matches_product":
        "叶子物料的编码与某个产品编码相同（该建半成品却只写了字符串，树会在这里停止展开）",
    "bom_cross_product": "BOM 行挂到了别的产品的父节点下（这棵树长出了别人的料）",
    "print_without_ink":
        "{count} 个产品有凹印工序，但 BOM 里没有油墨料 —— 完工倒扣时扣 0，"
        "油墨会只进不出",
    # —— 缺料（默认关闭，见 settings.BOM_MATERIAL_SHORTAGE_ENABLED）——
    "material_shortage": "{count} 项物料预计缺料（按在手库存与计划量对比）",
    # —— 缺数据 / 主数据 ——
    "route_missing": "{count} 个产品尚未维护工艺路线（不影响 BOM 查看）",
    "workshop_no_machine": "{count} 个产品的工序所在车间没有任何设备，排不了产",
    "route_template_mismatch":
        "多条工艺路线均以吹膜起步、无制布工序（模板疑似错配，属主数据问题）",
    # —— 不适用（正常）——
    "route_process_not_applicable":
        "{count} 个产品的路线本来就不含淋膜/复合工序，无需判断料单是否错工艺",
    # —— 判不了（数据缺陷，文案必须说"判不了"而不是"无需判断"）——
    "route_process_unreadable":
        "{count} 个产品的路线里写了淋膜/复合工序，但该工序的车间字段认不出，"
        "料单是否正确判不了（这不是「没问题」，是「看不见」）",
    # —— 范围外 ——
    "product_out_of_scope":
        "{count} 个产品不在本期演示范围（系统工艺枚举无法表达其工艺）",
    # —— 结构诊断 ——
    "scope_filtered": "部分产品不在你的车间授权范围内，已隐藏",
    "depth_limit": "层级超过上限，结构未完整展开",
    "node_limit": "节点数超过上限，结构未完整展开",
}

# 判定结果四态（原来是三态，缺了"看不懂"这一态）
# ⚠ 关于 `material_shortage`：**只登记了码，没有生产者**，这是刻意的。
#
# 为什么不在树上算缺料：
#   · 树上的用量是"每 1 万个成品 / 每 1 吨半成品"的**基准量**，库存是**绝对量**；
#   · 两者要能比，必须先乘上计划量 —— 而计划量在**订单/工单**上，不在树里；
#   · 硬在树上算，就得假设一个产量（比如"每万个"），算出的是"按 1 万个袋算缺多少料"，
#     那不是任何人的真实需求，而是一个**看起来像缺料、实际没人用的数**。
#
# 所以：码与级别先登记好（前端/契约的码表不用再改一次），
# 生产者放到真正有"计划量"的链路（领料申请 / 排产），由那边产生这个码。
# 开关见 `settings.BOM_MATERIAL_SHORTAGE_ENABLED`（默认关，前置条件写在 settings 注释里）。

MISMATCH_OK = "ok"                       # 料单与工艺一致
MISMATCH_BAD = "mismatch"                # 判错了 → error
MISMATCH_NOT_APPLICABLE = "not_applicable"   # 不适用（这个产品本来就不过这道工序）→ info
MISMATCH_UNREADABLE = "unreadable"       # **判不了**（路线说要淋膜，但系统不知道在哪做）→ warn
MISMATCH_SKIP = "skip"                   # 没有路线 → 不判（route_missing 已表达）

# 工序**名字**里的工艺关键词。为什么要看名字而不只看 workshop：
#   "工序叫什么" 和 "这道工序在哪干" 是**两个字段**，任何一个缺失，
#   都不能被解释成"这道工序不存在"。
# 而代码原来只读 workshop —— 于是"淋膜工序的车间漏填"会被判成"该产品不走淋膜"，
# 进而**静默放行**（还显示"无需处理"）。这是本模块最后一处会静默的地方。
PROCESS_KEYWORDS = ("淋膜", "复合", "涂覆")


def judge_process(product_code, direct_rows, p_by_id, steps):
    """判"料单和工艺路线对不对得上"，返回 ``(status, detail)``。

    四态的意义（"判不了"与"判错了"与"不适用"必须是三件事）：

      * **无路线** → ``SKIP``：不判（``route_missing`` 已经表达"还不知道"）；
      * **路线里确实没有淋膜/复合工序**（如背心袋）→ ``NOT_APPLICABLE`` → **info**，
        文案是"无需判断"——这**是正常的**；
      * **路线里写了"淋膜"，但该工序的车间字段认不出**（漏填/填错）→
        ``UNREADABLE`` → **warn**，文案是"判不了"——这**是数据缺陷**；
      * **判出工艺且料单违反** → ``BAD`` → **error**。

    为什么 ②③ 必须分成两个 code（各自的 severity 也不同）：
    同一句话"无需判断"套在两种情况上，一种对一种错 ——
    而错的那种（③）恰好会静默。用同一个 code 加两种级别，早晚会被合并成松的
    那一档（info），从此没人看。判据：**名字里要带级别**。

    依据（规格 §5 陷阱 4）：淋膜的投入是 **PE 粒子**（熔融挤出直接压合），
    胶复合的投入才是 **PE 薄膜 + 胶水**。

    ⚠ 只判**直接子件**，不往下钻：`M-PE-01` 出现在淋膜布（S-LM-201）下面
    是**正确的**（那是淋膜工序自己的投入）。拿整棵树判会把合法的料判红。

    ⚠ **作用域（务必读，2026-10-18 变窄了）**：只覆盖"膜工艺选择"
    （淋膜 ``coating``），**胶复合那一支已经没了**。

    为什么变窄：裁决 3 把「复合/覆膜」并入「淋膜」（一道工序），于是全库
    工序里再没有 ``workshop=composite`` 的行（实测 0 条），下面的
    ``has_composite`` 分支**永远不会命中**。而这两支的判据本来是**相反**的：
      · 淋膜的投入是 **PE 粒子**（熔融挤出直接压合）；
      · 胶复合的投入是 **PE 薄膜 + 胶水**。
    合并之后，"料单挂了 PE 薄膜+胶水"这件事**不再被判出来了** ——
    它不是"判对了"，是"这条判据没了"。

    因此：**A2 全绿 ≠ BOM 与工艺一致**。现在它只等于"走了淋膜的产品，
    那一层没挂错"。没写作用域的断言会被当成万能证明，而它只是局部证明 ——
    断言的可信度取决于它声明的作用域。要把胶复合那一支拿回来，
    得先有一道独立的「胶复合」工序（触发条件：出现一款真用胶复合的产品）。

    :param steps: 该产品的工序 ``[(name, workshop), …]``；``None`` = 没有工艺路线
    """
    if steps is None:
        return MISMATCH_SKIP, {}

    workshops = {ws for _name, ws in steps if ws}
    has_coating = Workshop.COATING in workshops
    has_composite = Workshop.COMPOSITE in workshops

    if not (has_coating or has_composite):
        # 名字里提到淋膜/复合，但车间字段认不出 → 判不了（别再当成"不适用"）
        named = [name for name, _ws in steps
                 if any(k in (name or "") for k in PROCESS_KEYWORDS)]
        if named:
            return MISMATCH_UNREADABLE, {
                "product": product_code,
                "reason": f"路线里有工序「{named[0]}」，但该工序的车间字段不是"
                          f"淋膜/复合车间（或为空），无法判断料单是否正确",
                "step_name": named[0]}
        return MISMATCH_NOT_APPLICABLE, {
            "product": product_code,
            "reason": "路线里没有淋膜/复合工序，无需判断料单是否错工艺"}

    if has_coating:
        for row in direct_rows:
            code = (row.material_code or "").strip()
            if row.material_id is None and code.startswith(COMPOSITE_CODE_PREFIXES):
                return MISMATCH_BAD, {
                    "product": product_code, "bom_id": row.pk,
                    "material_code": code,
                    "material_name": row.material_name or code,
                    "reason": "走淋膜（PE 粒子熔融）的产品下挂了胶复合的料（膜/胶）"}
    if has_composite:
        for row in direct_rows:
            if row.material_id is None and \
                    (row.material_code or "").strip() == COATING_PE_CODE:
                return MISMATCH_BAD, {
                    "product": product_code, "bom_id": row.pk,
                    "material_code": row.material_code,
                    "material_name": row.material_name or "",
                    "reason": "走胶复合（PE 薄膜 + 胶）的产品下直接挂了淋膜级 PE 粒子"}
    return MISMATCH_OK, {}


def tree_rows_of(product_id, root_of, children_of, chain=(), depth=0):
    """某个产品**整棵 BOM 树**上的全部子件行（递归进各层半成品）。

    抽成公共函数是因为它被两处用，而这两处必须给出**同一个答案**：

    * ``check_bom_tree`` 的双挂审计（全库扫）；
    * 树接口的 ``material_double_hang`` 警告（只看当前用户可见的那些）。

    如果两边各写一遍走查，迟早分叉 —— 分叉的表现是"审计通过、树里有问题"，
    而这类问题的坏法恰恰是**不报错**。

    ``chain`` 是当前祖先链上的 product_id，用来在深环 ``A→B→A`` 时停住；
    ``depth`` 是最后一道保险（数据被手工改坏时不要递归到爆栈）。
    """
    root = root_of.get(product_id)
    if root is None or depth > 64:
        return []
    out = []
    for row in children_of.get(root.pk, []):
        out.append(row)
        if row.material_id and row.material_id not in chain:
            out.extend(tree_rows_of(row.material_id, root_of, children_of,
                                    chain + (row.material_id,), depth + 1))
    return out


def material_key(row):
    """物料身份：FK 优先，叶子用编码（与契约 §2.3 的判据一致）。

    为什么两种身份不能混成一个字符串：``material_id=42`` 与
    ``material_code="S-BU-101"`` 描述的可能是同一个物料，也可能是两个。
    这里**只做形式上的统一**（元组），真正的"两者冲突"由 B2 审计
    （``leaf_code_is_product``）单独报。
    """
    if row.material_id:
        return ("material", row.material_id)
    if row.parent_id is None:
        return None                     # 根行不是物料
    code = (row.material_code or "").strip()
    return ("code", code) if code else None


# ==================== 展开 ====================
class _Walk:
    """一次展开的临时状态。

    做成一个类而不是一串函数参数：``first_path`` / ``visited`` / 上限计数
    这些东西要在递归里共享，塞进参数列表会变成 6 个位置参数，
    调用处一改就错位。
    """

    def __init__(self, products, visible_ids, rows, routed_ids=None,
                 machine_workshops=None, steps_by_product=None):
        self.products = products
        self.visible_ids = visible_ids
        self.rows = rows
        self.p_by_id = {p.pk: p for p in products}
        # 只有**可生产物**的编码算"该建 FK 却没建"（B2）。
        # `raw` / `packaging` 是物料档案，它们的编码出现在叶子行上是**正常**的
        # —— 那正是"有档案的原料"。见 ProductType 类注释。
        self.code_set = {p.code for p in products
                         if p.product_type in ProductType.tradable()}
        # 有工艺路线的产品（用于 route_missing 警告）
        self.routed_ids = routed_ids if routed_ids is not None else set()
        # 有设备的车间（用于 workshop_no_machine 警告）
        self.machine_workshops = (machine_workshops
                                  if machine_workshops is not None else set())
        # 工艺路线的工序（product.code → [(name, workshop)]），见 judge_process
        self.steps_by_product = (steps_by_product
                                 if steps_by_product is not None else {})

        # 每个产品的 BOM 根行。同一产品**可能有多条根行**（历史数据/两次录入），
        # 取 pk 最小的那条当根 —— 必须是确定性的选择，否则两次请求画出的树不一样，
        # 而 ETag 会跟着天天变（304 永远命不中）。这种情况进 warnings。
        self.roots = {}
        root_counts = defaultdict(int)
        for row in rows:
            if row.parent_id is None:
                root_counts[row.product_id] += 1
                cur = self.roots.get(row.product_id)
                if cur is None or row.pk < cur.pk:
                    self.roots[row.product_id] = row
        self.multi_root = [pid for pid, n in root_counts.items() if n > 1]

        self.children = defaultdict(list)
        for row in rows:
            if row.parent_id is not None:
                self.children[row.parent_id].append(row)
        for lst in self.children.values():
            lst.sort(key=lambda r: r.pk)

        # 按产品分组（同一个产品的全部行属于同一棵 BOM，I4）：
        # 用于"双挂"与"工艺混挂"这两项检查 —— 它们的判据都是
        # "**同一个产品**的行之间"的关系，不能跨产品看。
        self.rows_by_product = defaultdict(list)
        for row in rows:
            self.rows_by_product[row.product_id].append(row)

        self.node_count = 0
        # 树上画出的每个 bom 节点对应的行 id（**同一个 bom_id 可能出现多次**：
        # 一个半成品被两个产品各引用一次时，它下面那几行会被展开两遍）。
        # 只用于 counts，长度上限 = MAX_NODES。
        self.shown_bom_ids = []
        self.truncated_reasons = []
        self.warnings = []
        self.first_path = {}        # product_id -> 首次出现的 path
        self._acc = {}              # code -> {count, products, detail}
        # 树里出现过的车间（用于 workshop_no_machine）与缺路线/缺 BOM 的成品
        self._ws_products = defaultdict(list)
        self._no_machine_workshops = []
        self._missing_route = []
        self._missing_bom = []
        self._out_of_scope = []

    # ---------- 小工具 ----------
    def _flag(self, code, product=None, detail=None, amount=1):
        """登记一条告警（**累加**，最后统一成同一种形状再下发）。

        为什么要累加而不是一条条发：
        同一个 code 往往命中多个产品（28 个产品没路线、3 个产品判不了工艺），
        一条条发会把数组撑爆、而且前端还得自己合并。这里按 code 归并成
        **一条**：`count` 是真数，`products` 是前 5 个示例，`products_truncated`
        明确告诉前端"是不是抽样"。

        ⚠ 前端不许"数数组长度判语义"：`products` 最多 5 个，真数在 `count` 里。
        这是本轮踩过的坑（评审看到 5 个名字，以为"只有 5 个产品有问题"）。
        """
        a = self._acc.setdefault(code, {"count": 0, "products": [], "detail": None})
        a["count"] += amount
        if product and product not in a["products"]:
            a["products"].append(product)
        if detail is not None and a["detail"] is None:
            a["detail"] = detail

    def _truncate(self, code, detail):
        self._flag(code, detail=detail)
        if code not in self.truncated_reasons:
            self.truncated_reasons.append(code)

    def _finalize_warnings(self):
        """把累加结果统一成**同一种信封**再下发。

        每个元素固定有：``code`` / ``severity`` / ``count``；
        有产品归属时再加 ``products``（≤5）与 ``products_truncated``；
        其余业务细节（bom_id / reason / workshops …）原样带上。

        为什么必须统一：前端按 code 建映射表，只要有一种码形状不同，
        它要么崩、要么落到"未知告警"默认分支 —— 而落到默认分支的那个，
        可能正好是最该被看见的缺陷。
        """
        out = []
        for code, a in self._acc.items():
            if a["count"] <= 0:
                # **count 为 0 的告警一律不发**：一条"0 个产品…"的提示会让人
                # 去找一个不存在的问题，还会长期占着提示区、稀释别的告警 ——
                # 那就是"空告警把报警通道的信用花光"。
                # 这条保证放在出口（而不是依赖每个调用点都记得判空）：
                # 调用点会加，出口只有一个。
                continue
            sev, cat, action = SEVERITY.get(
                code, ("info", "diagnostic", "无需处理"))
            item = {"code": code, "severity": sev, "category": cat,
                    "action": action, "count": a["count"]}
            # 文案随码下发：前端不必为了一个新 code 发一版
            template = CODE_MESSAGES.get(code, "")
            item["message"] = (template.format(count=a["count"])
                               if template else f"未知告警（{code}）")
            prods = a["products"]
            if prods:
                item["products"] = prods[:5]
                item["products_truncated"] = len(prods) > 5
            if a["detail"]:
                item.update({k: v for k, v in a["detail"].items()
                             if k not in ("product", "count")})
            out.append(item)
        return out

    def _register(self, product_id, path, node):
        """登记"这条物料第一次出现在哪"，顺手给重复出现打 repeat_of。"""
        first = self.first_path.get(product_id)
        if first is None:
            self.first_path[product_id] = path
        else:
            node["repeat_of"] = first

    def _label(self, row, material):
        """``bom`` 节点的显示名。

        B1（``Bom`` 的注释）：``material`` 非空时**以 FK 为准**，
        ``material_name`` 不参与展示 —— 否则同一个子件有两个名字来源，
        改名之后一边新一边旧，而界面上看不出哪个才是真的。
        """
        if material is not None:
            return material.name
        return row.material_name or row.material_code or "（未命名物料）"

    # ---------- 三类节点 ----------
    def build(self, include_semi=False):
        """返回 ``nodes`` 数组（只有根 group 一个元素）。

        每个节点都带 ``node_key``：**树内唯一**，供前端做节点 key / 展开状态 /
        选中态。为什么不能直接用 ``path`` —— 它不是唯一的：

        实测（dev 库）同一个响应里出现过 **2 组 path 完全相同**的 bom 节点
        （bom_id 93/94，父分别是 100 与 103，两处 path 都是 ``000092/000093/``）。
        原因是 ``path`` 取的是**行自身的物化路径**（挂在布根行 92 下），
        而半成品被两个产品各引用一次时，它下面那些行会被渲染两遍 ——
        渲染位置变了，``path`` 不变。

        任何用 path 当 key 的客户端会**静默丢一枝**：Vue/React 不会报错，
        只是后一个覆盖前一个，界面看起来"这棵树就这么多"。

        两者的分工（别再合并成一个字段）：
          * ``path``     —— **库内结构标识**，由 ``Bom.save()`` 维护，
                            移动节点时才变；同一条行不管渲染几次都一样；
          * ``node_key`` —— **树内位置标识**，父键 + 自身 id，
                            同一行渲染两次就有两个不同的键。

        它是渲染期算出来的，不进库 —— 存进库就会成为第三份事实源
        （与 path / parent 三者迟早分叉，而分叉不报错）。
        """
        group = {
            "kind": KIND_GROUP,
            # 树内唯一键（为什么不能用 path：见 build() 的 docstring）。
            "node_key": "root",
            "id": None,
            "label": "生产物料" if include_semi else ROOT_LABEL,
            "product_id": None,
            "bom_id": None,
            # group 的 workshop/category 给 **null 而不是省略键**：
            # 省略会让前端 `node.workshop === undefined` 永远为真
            # （serializers.py 里 space_zone_code 的注释记过同一个坑）。
            "workshop": None,
            "category": None,
            "level": 1,
            "path": "",
            "repeat_of": None,
            "children": [],
        }
        self.node_count += 1

        finished = [p for p in self.products
                    if p.product_type == ProductType.FINISHED]
        visible = sorted([p for p in finished if p.pk in self.visible_ids],
                         key=lambda p: p.code)
        hidden = len(finished) - len(visible)
        if hidden:
            # "只有 3 个成品" vs "有 20 个成品你只能看 3 个" —— 不许压成一个值
            self._flag("scope_filtered", amount=hidden,
                       detail={"hidden_products": hidden})

        for product in visible:
            if self.node_count >= MAX_NODES:
                self._truncate("node_limit", {"max_nodes": MAX_NODES})
                break
            group["children"].append(
                self._product_node(product, 2, group["node_key"]))

        if include_semi:
            semi = sorted((p for p in self.products if p.product_type == ProductType.SEMI
                           and p.pk in self.visible_ids), key=lambda p: p.code)
            for product in semi:
                if self.node_count >= MAX_NODES:
                    self._truncate("node_limit", {"max_nodes": MAX_NODES})
                    break
                # Each selectable root is its own expansion context.
                self.first_path.clear()
                group["children"].append(self._product_node(product, 2, group["node_key"]))

        # 按产品做的结构检查 + 两项"跨模块"检查（不改变节点，只出警告）
        for product in visible:
            self._check_process_mix(product)
            self._check_double_hang(product)
            self._check_route_missing(product)

        # 车间 → 用到它的成品：前端要做**行内标记**就必须知道"标给谁"，
        # 否则它得自己从树里反推业务归属，一遇到 truncated 就会漏。
        for product in visible:
            for row in tree_rows_of(product.pk, self.roots, self.children):
                if not row.material_id:
                    continue
                material = self.p_by_id.get(row.material_id)
                if material and material.workshop:
                    if product.code not in self._ws_products[material.workshop]:
                        self._ws_products[material.workshop].append(product.code)
        for ws in sorted(self._ws_products):
            if ws not in self.machine_workshops:
                self._no_machine_workshops.append(ws)

        # 系统性错配只发**一行汇总**，不逐产品发 7 条：
        #
        #   "缺口"是"个别产品少了数据" → 逐条提示，一条条能补；
        #   "模板错配"是"整批路线抄错了来源" → **一个结论覆盖 7 个产品**。
        #
        # 7/7 全红恰恰是证据（证明这不是漏配、是模板问题），
        # 而丢进逐条提示里，这份证据就被 7 条噪声稀释掉了。
        routed_visible = [p for p in visible if p.pk in self.routed_ids]
        no_fabric = [p.code for p in routed_visible
                     if Workshop.FABRIC not in {
                         ws for _name, ws in self.steps_by_product.get(p.code, ())}]
        if routed_visible and len(no_fabric) == len(routed_visible):
            self._flag("route_template_mismatch", amount=len(no_fabric),
                       detail={"total": len(routed_visible),
                               "note": "全部有路线的产品均无制布工序；"
                                       "制布车间的投入（PP 粒子）按路线永远扣不到"})

        # 三个"看起来都像空树"的桶必须分开报（见 _check_route_missing）。
        # 每个桶都走 _flag：count 是真数、products 是前 5 个示例、
        # products_truncated 说明"是不是抽样" —— 形状与其它 code 完全一致。
        for code in self._out_of_scope:
            self._flag("product_out_of_scope", product=code)
        if self._out_of_scope:
            self._acc["product_out_of_scope"]["detail"] = {
                "reason": OUT_OF_SCOPE_REASON,
                # `note` 只放人话；"待甲方确认"是**行动项**，用布尔字段表达，
                # 别让人去正则解析散文里的方括号（措辞一改，标记就静默消失）
                "note": OUT_OF_SCOPE_NOTE,
                "needs_confirmation": True,
            }
        for code, bucket in (("route_missing", self._missing_route),
                             ("bom_missing", self._missing_bom)):
            for code_ in bucket:
                self._flag(code, product=code_)
        if self._no_machine_workshops:
            affected = sorted({p for ws in self._no_machine_workshops
                               for p in self._ws_products.get(ws, [])})
            for code in affected:
                self._flag("workshop_no_machine", product=code)
            self._acc["workshop_no_machine"]["detail"] = {
                "workshops": self._no_machine_workshops,
                # 逐车间给产品：行内标记即使 products 被截断也能定位
                "workshop_products": {ws: self._ws_products.get(ws, [])
                                      for ws in self._no_machine_workshops},
            }
        return [group]

    def _check_double_hang(self, product):
        """同一产品整棵树里，同一物料出现两次 → ``material_double_hang``。

        这就是契约 §2.3 说的「父子双挂」：袋 → 布 且 袋 → 淋膜布 → 布。
        布在淋膜那一层已经被消耗掉，袋消耗的是淋膜布；再让袋直接吃一次布，
        同一批布被算两遍 —— **MRP 需求翻倍、采购照它下单**，
        而界面上树很整齐，只是多了一条枝。

        注意判据**不是**"同一 product 的行去重"：布那一行的 ``product``
        是半成品（淋膜布），不是成品袋。所以必须**沿树走**（``tree_rows_of``），
        这是契约 §2.3 那段示例代码的简化版漏掉的一点。
        """
        seen = {}
        for row in tree_rows_of(product.pk, self.roots, self.children):
            key = material_key(row)
            if key is None:
                continue
            if key in seen:
                # 带上 material_name：告警的全部价值是"让人知道该去改哪一行"，
                # 而 code 对人没有意义（前端要在提示条里写人话，
                # 从树上反查 name 在 truncated 时查不到，所以后端直接给）
                self._flag("material_double_hang", product=product.code,
                           detail={"bom_id": row.pk, "first_bom_id": seen[key],
                                   "material": key[1],
                                   "material_name": self._label(
                                       row, self.p_by_id.get(row.material_id)
                                       if row.material_id else None)})
                return
            seen[key] = row.pk

    def _check_process_mix(self, product):
        """把 ``judge_process`` 的结论搬进 payload 的 ``warnings``。

        四态各有自己的码（**判不了 ≠ 不适用 ≠ 判错了**）：
          * ``BAD``            → ``route_bom_mismatch``（error，缺陷）
          * ``UNREADABLE``     → ``route_process_unreadable``（warn，数据缺陷：车间字段认不出）
          * ``NOT_APPLICABLE`` → ``route_process_not_applicable``（info，正常）
          * ``SKIP``/``OK``    → 不发
        用同一个码承载两种级别，早晚会被合并成松的那一档（info）—— 从此没人看。
        """
        if product.pk not in self.routed_ids:
            # 无路线 → 不判（`route_missing` 已经表达了"还不知道"）
            return
        rows = self.rows_by_product.get(product.pk, [])
        status, detail = judge_process(
            product.code, rows, self.p_by_id,
            self.steps_by_product.get(product.code))
        payload = {k: v for k, v in detail.items() if k != "product"}
        if status == MISMATCH_BAD:
            self._flag("route_bom_mismatch", product=product.code, detail=payload)
        elif status == MISMATCH_UNREADABLE:
            self._flag("route_process_unreadable", product=product.code,
                       detail=payload)
        elif status == MISMATCH_NOT_APPLICABLE:
            self._flag("route_process_not_applicable", product=product.code,
                       detail=payload)

    def _check_route_missing(self, product):
        """把每个成品分进**且仅进一个**桶：out_of_scope / 缺路线 / 缺 BOM / 正常。

        为什么分桶而不是各自独立判断：这三个状态在界面上都表现为"展开是空的"，
        但责任方完全不同 ——
          * `product_out_of_scope`：设计上不做（吨袋类），**不是缺陷**；
          * `route_missing`：树里有、工艺路线没有 → 去补路线；
          * `bom_missing`：路线有、BOM 没有 → 去补 BOM。
        混成一个症状，就会有人去改 BOM 来"修"路线缺失。
        分桶还有一个好处：Σ各桶 == 成品总数，可断言（下面 build 里就这么做）。
        """
        if product.code in OUT_OF_SCOPE_CODES:
            self._out_of_scope.append(product.code)
            return
        if product.pk not in self.routed_ids:
            self._missing_route.append(product.code)
            return
        if product.pk not in self.roots:
            self._missing_bom.append(product.code)

    def _product_node(self, product, level, parent_key):
        """成品节点。它不是数据库行，所以 ``id`` 为 null、``bom_id`` 指向 BOM 根行。

        没建 BOM 的成品**也要出现**（``bom_id=null``、``children=[]``）：
        它是"这个成品还没录 BOM"的唯一可见证据。藏起来的话，用户以为
        自己的产品不在系统里，于是去重建一条同编码的产品（唯一约束会拦住他），
        或者更糟——去建第二条 BOM。
        """
        root = self.roots.get(product.pk)
        path = _row_path(root) if root is not None else f"p{product.pk:06d}/"
        node = {
            "kind": KIND_PRODUCT,
            "node_key": f"{parent_key}/p{product.pk}",
            "id": None,
            "label": f"{product.code} {product.name}",
            "product_id": product.pk,
            "bom_id": root.pk if root is not None else None,
            "workshop": product.workshop or None,
            "category": product.category or None,
            "level": level,
            "path": path,
            "repeat_of": None,
            "children": [],
        }
        self._register(product.pk, path, node)
        if root is not None:
            node["children"] = self._expand(root, level + 1, (product.pk,),
                                            product.code, node["node_key"])
        return node

    def _expand(self, parent_row, level, chain, owner, parent_key):
        """把 ``parent_row`` 的直接子件展开成 ``bom`` 节点列表。

        ``chain`` = 从这条枝的根到当前节点的 product_id 元组，专门用于查环。
        **不能用"全局 visited"**：同一个布在不同成品下重复出现是正常的、
        必须展开的（T4），用全局 visited 会把第二个父下的子树砍掉。
        """
        out = []
        if level > MAX_DEPTH:
            self._truncate("depth_limit", {"max_depth": MAX_DEPTH,
                                           "bom_id": parent_row.pk})
            return out
        for row in self.children.get(parent_row.pk, []):
            # I4：跨产品的行**永不**当子节点。混进来的原因只可能是有人手写了
            # parent 指向别的产品的行 —— 那样一棵树会"长出别人的料"，
            # 而且看起来完全正常。
            if row.product_id != parent_row.product_id:
                self._flag("bom_cross_product", product=owner,
                           detail={"bom_id": row.pk, "parent_id": parent_row.pk})
                continue
            if self.node_count >= MAX_NODES:
                self._truncate("node_limit", {"max_nodes": MAX_NODES})
                break
            out.append(self._bom_node(row, level, chain, owner, parent_key))
        return out

    def _bom_node(self, row, level, chain, owner, parent_key):
        self.node_count += 1
        # 数"树上到底画出了哪些 bom 行"。**实测，不用算术推**：
        # `shown_rows = bom_rows - root_rows + 二次渲染数` 这一步看起来对，
        # 但"二次渲染数"没有任何字段直接给，推出来的数无法被别人验。
        # 而"总数与明细数不等时把差额也报出来"要求每个数都是**被数出来的**。
        self.shown_bom_ids.append(row.pk)
        material = self.p_by_id.get(row.material_id) if row.material_id else None
        path = _row_path(row)
        node = {
            "kind": KIND_BOM,
            # 树内位置键：父键 + 本行 id。**不能用 path**（见 build() 的 docstring）。
            "node_key": f"{parent_key}/b{row.pk}",
            "id": row.pk,
            "label": self._label(row, material),
            "product_id": row.material_id,
            "bom_id": row.pk,
            "quantity": _dec(row.quantity),
            "unit": row.unit or "",
            "loss_rate": _dec(row.loss_rate, 2),
            # 复用模型已有的方法，而不是在这里再写一遍 quantity*(1+loss/100)：
            # 两处实现迟早就分叉，而分叉出来的"实际需求"没人会对账。
            "net_quantity": _dec(row.net_quantity()),
            # 叶子的身份键（契约 §3.3 硬规则 4/5 / T17）：
            # 原料叶子的 product_id 是 null，若再不给 material_code，
            # "这种料还出现在哪些产品下"就永远算不出来 —— 而它们占树上一半的行。
            # 两条不变式：① product_id 与 material_code 至少一个非空；
            #            ② 有 product_id 时 material_code 必须为 null（FK 为准，B1）。
            "material_code": (None if row.material_id
                              else ((row.material_code or "").strip() or None)),
            # 用量/损耗率是不是示意值（默认 true，见 Bom.is_illustrative 注释）。
            # 前端据此标「含损耗（行业区间）」，避免把 4% 当成实测讲出去。
            "is_illustrative": bool(row.is_illustrative),
            # 子件的产出工序（布→fabric、淋膜→coating）。原料没有产出工序 → null
            "workshop": (material.workshop or None) if material else None,
            "category": (material.category or None) if material else None,
            "level": level,
            "path": path,
            "repeat_of": None,
            "cycle": False,
            "children": [],
        }

        if material is None:
            # B2 审计（契约 §9 R1）：叶子行的编码若命中了某个 Product.code，
            # 说明"本该建 FK 却没建" —— 展开会在这一点**静默停止**，
            # 用户以为这就是最底层。这条没法写成 DB 约束（要跨表比较），
            # 所以在树接口里现算一遍，让它至少在 warnings 里露头。
            code = (row.material_code or "").strip()
            if code and code in self.code_set:
                self._flag("leaf_code_matches_product", product=owner,
                           detail={"bom_id": row.pk, "material_code": code})
            return node

        self._register(material.pk, path, node)

        if material.pk in chain:
            # 深环 A→B→A。停住是**唯一**正确选择：继续展开会无限递归。
            node["cycle"] = True
            self._flag("bom_cycle", product=owner,
                       detail={"material": material.code, "bom_id": row.pk})
            return node

        sub_root = self.roots.get(material.pk)
        if sub_root is not None:
            node["children"] = self._expand(sub_root, level + 1,
                                            chain + (material.pk,), owner,
                                            node["node_key"])
        return node

    # ---------- 计数 ----------
    def counts(self):
        """``counts`` 只给**条数**，一个数量字段都不给（契约 §3.3 硬规则 1）。

        口径与 ``nodes`` 完全一致（都是"本用户可见"），否则会出现
        "counts 说 35 个成品、树上只有 3 个节点"这种没法解释的差；
        "被藏起来多少"放在 ``warnings.scope_filtered.hidden_products`` 里，
        那是**另一个数**，不许和可见数压成一个。

        为什么"BOM 行数"要拆成三个数（2026-10-18，QA 对账对出来的）
        ------------------------------------------------------------
        库里 32 行、树上数到 26 个 bom 节点。只报 32：用户在树上数到 26，
        会以为**少了 6 行**；只报 26：库里那 32 行的事实没了，差额去哪了没人知道。
        而 32 − 26 的 6 不是误差，是**两种行**：

        * ``root_rows`` —— 产品根行（``parent=NULL``，一个产品一条，无物料、qty=1）。
          它是"这个产品自身"，渲染成 ``product`` 节点的 ``bom_id``，
          **不是"用掉的料"**，所以不该被数进"树上有几行料"。
          ⚠ 命名刻意不叫 ``orphan_rows``：orphan 暗示"该有父节点却缺"，
          会引下一个人去"修"一个不是问题的问题。
        * 二次渲染 —— 同一个 bom 行被展开两遍（半成品被两个产品各引用一次）。
          这是**设计**（T4：重复出现必须展开），不是重复计数。

        三个数的关系（任何人一减就能验，不信就用一条 SQL + 一次接口对一遍）::

            bom_rows - root_rows == unique_shown_rows     # 非根行是否都上了树
            shown_rows - unique_shown_rows == 二次渲染次数

        第二个等式左右都能从接口与库直接数出来 —— 这正是**加**
        ``unique_shown_rows`` 的原因：只给前两个数，第二个等式没人能验。
        """
        visible = [p for p in self.products if p.pk in self.visible_ids]
        rows = [r for r in self.rows if r.product_id in self.visible_ids]
        raw_codes = {(r.material_code or "").strip() for r in rows
                     if r.material_id is None and (r.material_code or "").strip()}
        return {
            "products": sum(1 for p in visible
                            if p.product_type == ProductType.FINISHED),
            "semi": sum(1 for p in visible
                        if p.product_type == ProductType.SEMI),
            # 库表记录数（**含**产品根行）—— "库里有几行"这个事实
            "bom_rows": len(rows),
            # 其中产品根行（渲染为 product 节点，不是料行）
            "root_rows": sum(1 for r in rows if r.parent_id is None),
            # 树上去重后的 bom 行数（一片半成品只算一行）
            "unique_shown_rows": len(set(self.shown_bom_ids)),
            # 树上 bom 节点数（含二次渲染）—— 前端摘要显示用这个，
            # 用 bom_rows 会印"已配 32 行"而树上只有 26 行
            "shown_rows": len(self.shown_bom_ids),
            # 去重编码数：原料没有 Product，它们"有几种"只能靠编码数回答
            "raw_codes": len(raw_codes),
        }


# ==================== 版本 / 缓存 ====================
def _scope_tag():
    """权限域指纹。ETag 必须含它 —— 同一个人换了授权，树就该失效。

    与 ``mdm/site_api.py`` 的同名函数算法一致（那边是私有函数，本模块不 import
    它：site_api 反向依赖 mes.models，import 会把整条依赖链拖进来）。
    两处算法必须一致，改一处就要改另一处；将来收敛时一起抽到 common。
    """
    shops = visible_workshops()
    if shops is None:
        return "all"
    return hashlib.sha1(",".join(sorted(shops)).encode("utf-8")).hexdigest()[:8]


def etag_hit(request, etag):
    """``If-None-Match`` 是否命中。必须剥引号与 ``W/`` 前缀。

    直接拿原串比较是最常见的"ETag 从来没命中过"：浏览器发的是带引号的。
    """
    raw = request.headers.get("If-None-Match", "") or ""
    if not raw:
        return False
    want = etag.strip('"')
    for part in raw.split(","):
        token = part.strip()
        if token.startswith("W/"):
            token = token[2:]
        if token.strip('"') == want:
            return True
    return False


def _revision(body):
    """结构 + 计数的内容哈希（16 位）。

    直接哈希"要发出去的那份内容"（除去 ``as_of``）：这样
    **ETag 变化 ≡ 响应体变化**，不会出现"数改了但哈希没改"（304 命中旧树，
    屏幕上永远是旧数据）或"什么都没改但哈希天天变"（304 永远打不中）。

    三条约束：``sort_keys``（dict 键序不能影响哈希）、
    ``ensure_ascii=False``（中文标签稳定）、``default=str``（万一混进 Decimal）。
    """
    raw = json.dumps(body, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _illustrative_rows(nodes, acc=None):
    """收集树上的 bom 行 → {bom_id: is_illustrative}。**按行去重**。

    为什么要去重：同一个行可能被二次渲染（半成品被两个产品各引用一次），
    不去重的话分母会把同一行数两遍，"25/26 行是示意值"这种话就成了假话
    （实际是 23 行里有 23 行示意 —— 分子分母都虚高）。
    """
    if acc is None:
        acc = {}
    for node in nodes:
        if node.get("kind") == KIND_BOM:
            acc[node["bom_id"]] = bool(node.get("is_illustrative"))
        _illustrative_rows(node.get("children") or [], acc)
    return acc


def build_payload(include_semi=False):
    """构建整棵树。**不含** ``as_of``（那是响应时刻，不能参与哈希）。"""
    data = load_data()
    walk = _Walk(data["products"], data["visible_ids"], data["rows"],
                 routed_ids=data["routed_ids"],
                 machine_workshops=data["machine_workshops"],
                 steps_by_product=data["steps_by_product"])
    nodes = walk.build(include_semi=include_semi)

    for pid in sorted(walk.multi_root):
        product = walk.p_by_id.get(pid)
        walk._flag("multiple_bom_roots",
                   product=product.code if product else str(pid))

    body = {
        "axis": {
            "root_label": ROOT_LABEL,
            "level_labels": list(LEVEL_LABELS),
            "max_depth": MAX_DEPTH,
            # 撞上限 ≠ 这就是全部（契约 §3.3 硬规则 3）。
            #
            # **`axis.truncated` 是权威字段**（恒定存在、只看这一个）：
            # `depth_limit` / `node_limit` 两条 warning 只是**补充原因**，
            # 不做判断依据 —— 同一个事实有两处来源，迟早会各说一遍。
            "truncated": bool(walk.truncated_reasons),
        },
        "counts": walk.counts(),
        "nodes": nodes,
        "warnings": walk._finalize_warnings(),
    }
    # 顶层说明：把"树里有示意值"从行级提升到一眼可见。
    #
    # 比例必须**现算**，不能写死"部分行"：25/26 的时候"部分行"是真的，
    # 等哪天标注全改成 false，这句话就变成假话 —— 而它是**数据性质声明**，
    # 变假的时候没有任何检查会发现（没有断言盯着一段自然语言）。
    # 写死一个词，等于让一句会过期的话永远不过期。
    ill = _illustrative_rows(nodes)
    n_ill = sum(1 for v in ill.values() if v)
    notes = []
    if n_ill:
        notes.append(
            f"本树 {n_ill}/{len(ill)} 行的用量/损耗率为行业区间中值（未实测）；"
            "标记为「含示意数据」的行不可用于报价结算")
    # n_ill == 0 时**不发**这条 note，也不改发"全部为实测值"：
    #   · 全部是 false 只说明"被标成实测"，不等于真的测过 ——
    #     说"全部为实测值"是我们替业务下一个我们没证据的结论；
    #   · 树里 0 行 BOM 时（产品都没配 BOM）也不存在"全部"，那句话没有主语。
    # 沉默在这里是准确的：没有声明 ≠ 声明没有。
    body["data_notes"] = notes
    return {"revision": _revision(body), **body}


# ==================== 审计（check_bom_tree 命令与测试共用） ====================
def audit():
    """扫全库验 I1–I4 + B1/B2 + 环 + 双挂，返回 ``{"errors": [...], "warnings": [...]}``。

    为什么审计要和接口**分开**：接口只报"当前用户看得见的那部分"（权限），
    而审计是给运维/CI 跑的，必须扫全库。两者用同一份 ``Bom._expected_structure``
    与同一个 ``tree_rows_of`` 走查，否则会出现"审计通过但树是坏的"。

    每条都对应一种**不报错**的坏法：
      I1/I2  路径与层级不是由 parent 推出（有人手改了库 / 用 bulk_create 绕过 save）
      I3     子树 path 前缀断了 → 子树从所有查询里消失（数据还在）
      I4     父行属于别的产品 → 一棵树"长出别人的料"
      多根   同一产品两棵 BOM 混在一起 → 树只画得出其中一棵，另一棵静默消失
      B2     叶子行的编码命中了 Product.code → 该展开而没展开，静默停止
      环     A→B→A → 展开时无限递归（接口已挡，但数据本身仍是错的）
      双挂   同一物料在同一棵树里出现两次 → MRP 需求翻倍（采购照它下单）
      A3     半成品没人引用 → 孤儿节点（`S-LM-202` 就是）
      A4     半成品根行用计件单位（万个/个）→ "1 万个布 = 950 kg 布"是循环定义
      A6     半成品父行净用量 ≠ Σ子行（容差 0.001）→ 漏挂子件
    同码两义  同一个 material_code 两个 material_name → 采购分不清买哪种
    凹印无油墨 有凹印工序、BOM 里一条油墨都没有 → 报工倒扣时扣 0，且不报错
    """
    products = list(Product.objects.all())
    rows = list(Bom.objects.all())
    by_id = {r.pk: r for r in rows}
    p_by_id = {p.pk: p for p in products}
    codes = {p.code for p in products
             if p.product_type in ProductType.tradable()}

    errors, warns = [], []

    def err(code, **kw):
        errors.append({"code": code, **kw})

    def warn(code, **kw):
        warns.append({"code": code, **kw})

    roots_per_product = defaultdict(int)
    for row in rows:
        if row.parent_id is None:
            roots_per_product[row.product_id] += 1

        # ---- I1 / I2 ----
        parent = by_id.get(row.parent_id) if row.parent_id else None
        if row.parent_id and parent is None:
            # parent 指向不存在的行：FK 在 SQLite 上默认**不开**级联检查的旧库里
            # 可能存在，这里一并报出来
            err("parent_missing", bom_id=row.pk, parent_id=row.parent_id)
            continue
        if parent is not None:
            expect_path = f"{parent.path}{row.pk:06d}/"
            expect_level = parent.level + 1
        else:
            expect_path, expect_level = f"{row.pk:06d}/", 1
        if not row.path:
            err("path_missing", bom_id=row.pk)
        elif row.path != expect_path:
            err("path_mismatch", bom_id=row.pk, expected=expect_path,
                actual=row.path)
        if row.level != expect_level:
            err("level_mismatch", bom_id=row.pk, expected=expect_level,
                actual=row.level)

        # ---- I3（父路径前缀必须承住子路径）----
        if parent is not None and row.path and not row.path.startswith(parent.path):
            err("path_prefix_broken", bom_id=row.pk, actual=row.path,
                parent_path=parent.path)

        # ---- I4（同一棵 BOM 的行必须同属一个产品）----
        if parent is not None and parent.product_id != row.product_id:
            err("cross_product_parent", bom_id=row.pk,
                row_product_id=row.product_id, parent_product_id=parent.product_id)

        # ---- B1 / B2 ----
        if row.material_id:
            if row.material_code and row.material_code != row.material.code:
                # 不是错误（FK 为准），但这是"改名后一边新一边旧"的现场
                warn("material_code_stale", bom_id=row.pk,
                     material_code=row.material_code,
                     material=row.material.code)
        else:
            code = (row.material_code or "").strip()
            if row.parent_id is not None and not code:
                warn("leaf_without_code", bom_id=row.pk)
            if code and code in codes:
                err("leaf_code_is_product", bom_id=row.pk, material_code=code)

    for pid, n in roots_per_product.items():
        if n > 1:
            # **error 而不是 warning**：同一产品两个根行会把"树"变成"林"，
            # 而树接口只画得出其中一棵（pk 最小的那棵），另一棵**静默消失**。
            # 这属于数据错误，不是"提醒一下就好"的事。
            product = p_by_id.get(pid)
            err("multiple_bom_roots", product=product.code if product else pid,
                root_count=n)

    # ---- 有凹印工序，BOM 里却没有油墨料 ----
    #
    # 为什么这条必须是**审计项**而不是"实现里兜一下"：凹印的 output_mode=none，
    # 它的料耗全靠报工时按 BOM 倒扣。BOM 里没有油墨 → 扣 0 → 油墨只进不出，
    # 而**没有任何一处会报错**。实测就是这么发生的：P-DD-005 / P-ZF-007 补数据前
    # 一条油墨都没有，跑完凹印油墨库存一点没动。
    #
    # 判据用**工序名**（这里只有这一种办法：工序名就是工艺的语言），
    # 但只读不写 —— 修复动作写在 SEVERITY 的 action 里，指向补 BOM 行。
    from mdm.models import ProcessStep

    print_products = set(ProcessStep.objects
                         .filter(name=PRINT_STEP_NAME)
                         .values_list("route__product__code", flat=True))
    ink_codes = set(Bom.objects.filter(material_code__startswith=INK_CODE_PREFIX)
                    .values_list("product__code", flat=True))
    for code in sorted(print_products - ink_codes):
        warn("print_without_ink", product=code)

    # ---- 同一 material_code 必须始终对应同一个 material_name（规格 §6 规则 11）----
    # 为什么这是错误而不是警告：`M-PE-01` 曾经被当成"淋膜级"和"吹膜级"两种料用，
    # 而采购按 code 下单 —— 同一个码两个含义，采购单就分不清该买哪种，
    # 而且**没有任何界面会显示这个矛盾**（两行各自看起来都对）。
    code_names = defaultdict(set)
    for row in rows:
        if row.material_id is None:
            code = (row.material_code or "").strip()
            if code:
                code_names[code].add((row.material_name or "").strip())
    for code, names in code_names.items():
        if len(names) > 1:
            err("material_name_inconsistent", material_code=code,
                names=sorted(names))

    # ---- 父子双挂（契约 §2.3 / 规格 §5 陷阱 1）----
    # 判据：从每个产品出发**走完整棵树**，同一物料身份（material_id；
    # 叶子用 material_code）只许出现一次。重复 = 同一物料被算了两遍。
    #
    # ⚠ 不能只用"同一 product 的行去重"：布那一行的 `product` 是**半成品**
    # （淋膜布），不是成品袋 —— 那样查会把最典型的双挂漏掉。必须沿树展开。
    #
    # 为什么这条比"环检测"更早生效：双挂（A→B 且 A→C→B）**不构成环**，
    # 任何环检测都抓不到它；而它的后果（MRP 需求翻倍）比环更隐蔽 ——
    # 环会把接口打死（能被发现），双挂只是让采购量多一倍。
    children_of = defaultdict(list)
    for row in rows:
        if row.parent_id is not None:
            children_of[row.parent_id].append(row)
    root_of = {}
    for row in rows:
        if row.parent_id is None:
            root_of.setdefault(row.product_id, row)

    for pid in root_of:
        seen = {}
        for row in tree_rows_of(pid, root_of, children_of):
            key = material_key(row)
            if key is None:
                continue
            if key in seen:
                product = p_by_id.get(pid)
                err("material_double_hang",
                    product=product.code if product else pid,
                    bom_id=row.pk, first_bom_id=seen[key], material=key[1])
            else:
                seen[key] = row.pk

    # ---- A3 / A4 / A6：半成品的结构纪律 ----
    #
    # A4 拦的是**基准错**而不是数字错：半成品根行若写 `unit=万个`，
    # "1 万个布 = 950 kg 布"就是个循环定义（布不按"个"计量），
    # 而下面每个数字看起来都很正常 —— 比数字错更难被肉眼发现。
    #
    # A6 的容差是 **0.001（只吸收 3 位小数舍入），不是百分比**。
    # 为什么不能用 ±0.5%：1 吨布里的助剂正好 5 kg = 0.5%，
    # 用百分比容差的话"漏挂助剂这一行"照样通过 —— 而漏挂子件
    # 正是这两轮所有错误的共性（漏布、漏胶水、漏助剂）。
    #
    # 只对**半成品**根行跑 A6：成品根行是 `万个`、子件是 kg/个/米，
    # 单位不同，求和没有业务含义（对成品跑会得到 "1 vs 341.4" 这种假红，
    # 而假红最后一定被大家学会忽略）。
    referenced = {r.material_id for r in rows if r.material_id}
    for product in products:
        if product.product_type != ProductType.SEMI:
            continue
        if product.pk not in referenced:
            err("orphan_semi", product=product.code,
                detail="没有任何 BOM 行引用它（孤儿半成品：要么接线漏了，要么该删）")
        root = root_of.get(product.pk)
        if root is None:
            err("semi_root_missing", product=product.code,
                detail="半成品没有根行，无法承载子件")
            continue
        if root.unit not in ("吨", "kg"):
            err("semi_root_unit_invalid", product=product.code,
                unit=root.unit,
                detail="半成品根行用计件单位会变成循环定义（不存在「1 万个布」）")
            # 基准错了就不做闭合校验，但要**显式记录跳过了** —— 静默跳过
            # 是这类断言最常见的失效方式（看起来全过，其实一条没跑）
            warn("v1_skipped", product=product.code, reason="根行单位不是吨/kg")
            continue
        total = sum((row.quantity for row in children_of.get(root.pk, [])),
                    Decimal("0"))
        expected = root.quantity * 1000
        if abs(total - expected) > Decimal("0.001"):
            err("semi_bom_not_closed", product=product.code,
                parent=root.quantity, unit=root.unit,
                children_sum=f"{total:.3f}", expected=f"{expected:.3f}",
                detail="父行净用量 != Σ子行（很可能是漏挂了一个子件）")

    # ---- A2：料单与工艺路线是否匹配（唯一能机器抓"错物料挂错工艺"的断言）----
    # 级别三分（见 judge_process）：
    #   无路线      → 不判（route_missing 已表达"还不知道"）
    #   判不了      → warn
    #   判错了      → **error**（CI 红）
    # ⚠ 把它降级成 warn 等于这条断言不存在：它存在的唯一理由就是抓
    # "立体袋下挂着复合胶水"这类错，而那类错回到库里时 CI 必须红。
    steps_by_product = defaultdict(list)
    for r in (ProcessStep.objects.order_by("route__product__code", "seq")
              .values("route__product__code", "name", "workshop")):
        steps_by_product[r["route__product__code"]].append(
            (r["name"] or "", r["workshop"] or ""))
    routed_codes = set(ProcessRoute.objects.values_list("product__code", flat=True))
    direct_rows = defaultdict(list)
    for row in rows:
        if row.parent_id is not None:
            direct_rows[row.product_id].append(row)
    for pid in root_of:
        product = p_by_id.get(pid)
        if product is None or product.code not in routed_codes:
            continue
        status, detail = judge_process(
            product.code, direct_rows.get(pid, []), p_by_id,
            steps_by_product.get(product.code))
        if status == MISMATCH_BAD:
            err("route_bom_mismatch", **detail)
        elif status == MISMATCH_UNREADABLE:
            # warn：判不了（数据缺陷），不是判错了
            warn("route_process_unreadable", **detail)
        # NOT_APPLICABLE 不进审计：审计是给"要不要修数据"用的，
        # "本来就不适用"不需要任何人做事

    # ---- S7-③：节点数必须能由 parent 图递归得出，且等于库内该产品的行数 ----
    # 为什么单独要这一条：**S6（父=Σ子）只能证明"内部一致"，不能证明"结构正确"**。
    # 业务把 32 行报成 45 行那次，45 行也是闭合的 —— 每棵树各自闭合到一个
    # 错误的结构上。真正能发现"结构错位"的，是"从根能不能走到每一行"。
    #
    # ⚠ 不能写死 `== 32`：那是把断言钉在今天的需求上，下次加一棵树就得改断言，
    # 而**改了断言的断言就不再是防线**。这里比的是"图 vs 库"，两边都从数据算。
    for pid, root in root_of.items():
        product = p_by_id.get(pid)
        actual = len(direct_rows.get(pid, [])) + 1          # +1 是根行
        seen, stack, visited = 0, [root], set()
        while stack:
            node = stack.pop()
            if node.pk in visited:
                continue
            visited.add(node.pk)
            seen += 1
            for child in children_of.get(node.pk, []):
                if child.product_id == pid:                 # 不跨产品（跨产品是 I4 的错）
                    stack.append(child)
        if seen != actual:
            err("tree_incomplete", product=product.code if product else pid,
                reachable=seen, actual=actual,
                detail="有行从根走不到（parent 链断了或参与了环），前端会画不全")

    # ---- 环扫描（在产品图上 DFS）----
    # 注意：环是在"产品"这个粒度上检的（A 的 BOM 用 B、B 的 BOM 用 A），
    # 行与行的 parent 关系本身是树（每行只有一个 parent），成不了环。
    uses = defaultdict(list)
    for row in rows:
        if row.material_id:
            uses[row.product_id].append(row.material_id)

    WHITE, GREY, BLACK = 0, 1, 2
    color = defaultdict(int)

    def dfs(pid, stack):
        color[pid] = GREY
        for mid in uses.get(pid, []):
            if mid == pid:
                continue          # 自环由 DB 约束拦，这里不重复报
            if color[mid] == GREY:
                cycle = stack[stack.index(mid):] + [mid] if mid in stack else [pid, mid]
                err("bom_cycle",
                    products=[p_by_id[c].code for c in cycle if c in p_by_id])
                continue
            if color[mid] == WHITE:
                dfs(mid, stack + [mid])
        color[pid] = BLACK

    for pid in list(uses.keys()):
        if color[pid] == WHITE:
            dfs(pid, [pid])

    return {"errors": errors, "warnings": warns}
