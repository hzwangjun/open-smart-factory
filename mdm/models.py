"""主数据管理（MDM）：产品 / 物料 / BOM / 工艺路线 / 机台 / 车间。

这是整个 MES 的地基——产品与工艺没配好，工单不许下达。
"""

from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.db import models, transaction
from django.db.models import TextChoices

from common.enums import Workshop as _Workshop
from common.models import TimestampMixin, OperatorMixin


# ==================== 枚举 ====================
# 车间枚举的权威定义在 common/enums.py（供 UserWorkshop 授权模型复用）
Workshop = _Workshop


class ProductCategory(models.TextChoices):
    """产品分类的**初始值**（一次性 seed 进数据字典，之后字典是唯一维护入口）。

    ⚠ 2026-10-19 修了一处**语义错位**：`sterilization`（灭菌）原来显示名是
    「立体袋」，而产品里 3 条正用着这个码 —— 一条是立体阀口袋（P-LT-001），
    两条是灭菌袋（P-MJ-116/117）。一个码同时表示两种袋型，统计和下拉都对不上。
    现在拆成两个：`sterilization` = 灭菌袋（码与名终于一致）、
    `threed` = 立体袋；历史数据按实际品名迁移（只有 P-LT-001 去 threed）。

    ⚠ 这些 choices **不再挂在 Product 字段上**（见 Product.category 的注释）：
    字典可增删后，choices 会变成第二份白名单 —— 从字典里新加的值，
    模型层会直接拒绝保存。枚举在这里只承担"初始值"职责。
    """

    STERILIZATION = "sterilization", "灭菌袋"
    THREED = "threed", "立体袋"
    VEST = "vest", "背心袋"
    FRESHNESS = "freshness", "保鲜袋"
    COMPOSITE = "composite", "复合手提袋"
    HANGING = "hanging", "吊带吨袋"
    ROLL = "roll", "连卷保鲜袋"
    ZIPLOCK = "ziplock", "自封骨袋"


class ProductType(models.TextChoices):
    """`Product` 的**四类**：成品 / 半成品 / 原料 / 包材。

    ⚠ 2026-10-18 变了：原来**刻意没有"原料"**，理由见下面"当初为什么不建"。
    用户裁决（敏捷清单 W1.7）要"给 12 个缺失物料建档案"，所以加了两个值。
    关键区别是：**加的是"档案"，不是"第二套身份"。**

    当初为什么不建（这段仍然成立，别删）
    ----------------------------------
    `wms.Inventory` / `wms.StockMovement` 的物料身份**已经是**字符串
    （`unique_together` 就建在 `material_code` 上）。给原料再建一条 `Product`，
    它立刻有两个身份，而没有任何约束能保证两者一致 —— 那正是契约 §9 R1
    要消灭的东西。

    所以现在的分工必须写死（三处守卫见下）
    ---------------------------------
    * **可生产物**（``finished`` / ``semi``）：身份是 **PK**，BOM 用
      ``Bom.material`` 外键引用它，树能继续展开；
    * **物料档案**（``raw`` / ``packaging``）：身份**仍然是
      ``material_code`` 字符串**。`Product` 这张表在这里只承担
      "给它一个可维护的名字/单位"的职责，**不接管身份**。

    三条守卫（缺一条，双身份就会悄悄回来）
    ---------------------------------
    1. ``Bom.material`` **不许**指向 raw/packaging —— 否则同一批料同时有
       FK 身份和字符串身份（`Bom.save()` 里 raise）；
    2. B2 审计只把"叶子编码命中 finished/semi 编码"当错误；命中 raw/packaging
       是**正常**（那正是"有档案的原料"）；
    3. 树里只会以 ``product`` 节点渲染 finished（`_Walk.build`），
       raw/packaging 不会变成树根，也不会进 `counts.products`。

    为什么用枚举值而不是另建一张 `Material` 表：本轮要的是"档案能查能改名"，
    而不是"物料也要挂 BOM、也要管库存批次"。真到那一步再分表 ——
    那时把 raw/packaging 搬过去，`Bom.material` 一个都不指向它们，搬起来是纯数据搬运。
    """

    FINISHED = "finished", "成品"
    SEMI = "semi", "半成品"
    # ↓ 物料档案（不是可生产物）。见类注释的三条守卫。
    RAW = "raw", "原料"
    PACKAGING = "packaging", "包材"

    @classmethod
    def tradable(cls):
        """可生产物的取值（树根、BOM.material 都只认这两类）。"""
        return {cls.FINISHED, cls.SEMI}


class PriceMode(models.TextChoices):
    """单价的**来源**（2026-10-27）。

    为什么需要一个开关，而不是"有 BOM 就卷积"：

      半成品的价应当由下级料算出来（材料成本卷积），但**采购进来直接用的半成品**
      （外协件、外购提手）没有自己的 BOM，只能人工定价。两种现实同时存在，
      所以必须显式选，不能靠"有没有 BOM"去猜 —— 猜错的表现是
      "我明明填了 12.40，界面显示 8.73"，而没有任何提示。

    `manual` 是默认值：现有 51 条物料档案的行为**一点不变**（人工价）。
    要把某个半成品切成卷积，是**一个显式动作**（档案里改，或跑 cost_rollup --set-mode）。
    """

    MANUAL = "manual", "人工标准单价"
    ROLLUP = "rollup", "按 BOM 卷积（材料成本）"


class MachineStatus(models.TextChoices):
    RUNNING = "running", "运行"
    STANDBY = "standby", "待机"
    FAULT = "fault", "故障"
    MAINTENANCE = "maintenance", "保养"
    #: 停用/退役（2026-10-22）。
    #: 存在的理由：派工单的 machine 是 PROTECT，**机台一旦有派工单就删不掉**。
    #: 这不是缺陷，是刻意的 —— 派工单是生产凭证，凭证上的"哪台机做的"
    #: 不该因为主数据被删而消失。所以"这台机不用了"必须有一个**不删除**的表达，
    #: 就是 retired。删不掉又没有停用态，现场就只能去改数据库。
    RETIRED = "retired", "停用"


class PosSource(models.TextChoices):
    """机台平面坐标的**来源标记**（A06）。

    为什么必须有这个字段
    --------------------
    130 台机台的 `pos_x/pos_y/pos_w/pos_h` 目前**全部是假设值**：125 台来自
    `seed_layout` 的网格摆放、5 台来自 `sim_machine_layout` 的示意布点。
    在加这个字段之前，"这条坐标是怎么来的"只活在两个命令的源码里，
    数据行上没有任何痕迹。后果是：将来 CAD 图纸解析或现场实测坐标进来时，
    没有人（也没有程序）分得清哪些**可以覆盖**、哪些**绝不能覆盖**。
    真实数据一旦被示意值盖掉，界面上没有任何变化——只是位置悄悄错了。

    所以规则是：**谁产生坐标，谁标注来源**。
    `seed_layout` 自动写 grid、`sim_machine_layout` 自动写 sim、
    导入/实测写 cad/field；历史数据用 `manage.py label_pos_src` 补一次。

    六个值只在这里定义一处（命令、后台、序列化器、前端都从这里取），
    避免出现"命令里写一份字符串列表、模型里写一份 choices"——
    两份清单一旦分叉，第三个值就会既写不进库、又不报错。
    """

    NONE = "none", "未标注"
    GRID = "grid", "按台数规划网格生成"
    SIM = "sim", "按区域尺寸模拟布点"
    CAD = "cad", "图纸解析/表格导入"
    FIELD = "field", "现场实测"
    ESTIMATED = "estimated", "按库区推算（仅供渲染，禁止落库）"

    @classmethod
    def trusted(cls):
        """**人工权威来源**：图纸与实测。这两个值一旦出现在某台机台上，
        自动化命令就不许再改它的坐标（见 `sim_machine_layout` 的默认跳过逻辑）。"""
        return {cls.CAD, cls.FIELD}

    @classmethod
    def storable(cls):
        """**可落库**的取值（5 档）—— 字段的 ``choices`` 只认这一份。

        为什么 `ESTIMATED` 不算，但要留在类上
        -----------------------------------
        ``ESTIMATED``（按库区推算的库前工位）是**渲染派生值**：它由库区几何现算，
        只为了让人在画面上看到"工位大概在这儿"。它一旦落库，就和 CAD 量出的真值
        长得一模一样（都是四个整数），将来没人知道该删哪一条，假值会永久留在主数据里。

        所以它**不该出现在表单的下拉里** —— 一个"选了必然报错"的选项，等于界面上
        提供了一条走不通的路，而且它还会让人以为这个值是可以存进库的。
        `choices` 是"这个字段能存什么"的**声明**；声明一个永远存不进去的值，
        声明本身就是假的。

        但它仍需作为**类常量**存在：渲染层、`twin_audit` 的来源白名单、`clean()`
        的兜底判断都要引用它。移出 `choices` 只是"不许选"，不是"不存在"。

        实现上直接列举，不用 ``set(cls) - {ESTIMATED}``：后者在新增档位时
        **自动**把新值放行，等于没人回答过"这个值允许落库吗"。
        """
        return [
            (cls.NONE.value, cls.NONE.label),
            (cls.GRID.value, cls.GRID.label),
            (cls.SIM.value, cls.SIM.label),
            (cls.CAD.value, cls.CAD.label),
            (cls.FIELD.value, cls.FIELD.label),
        ]


class Uom(models.TextChoices):
    PIECE = "piece", "个"
    WAN_PIECE = "wan_piece", "万个"
    METER = "meter", "米"
    WAN_METER = "wan_meter", "万米"
    TON = "ton", "吨"
    ROLL = "roll", "卷"
    # 2026-10-18 加：原料档案（`ProductType.RAW`）的真实计量单位就是 kg，
    # 而库存/流水里存的也一直是字符串 "kg"。不给这个值，12 条原料档案就只能
    # 塞一个假单位（"个"）或者塞一个枚举外的值 —— 前者是错的数据，
    # 后者是"存进去了但任何下拉都选不出来"。**这不是 Uom 完整建模**
    # （多单位换算、主辅单位、精度那套本轮仍不做），只是补一个已经在用的值。
    KG = "kg", "千克"


# ==================== 产品 ====================
class Product(TimestampMixin, OperatorMixin):
    """**可生产物**（成品 / 半成品）—— 注意不是"物料"。

    历史语义是"产品档案"，只有卖给客户的袋子；本轮 BOM 要做成可展开的树
    （成品 → 半成品 → 原料），半成品（布、提手、单淋膜…）必须能被外键引用，
    于是它进了这张表，用 `product_type` 区分。

    **原料仍然不在这张表里**（见 `ProductType` 的注释）。
    这条差别必须写在这里：三个月后有人看到"BOM 里能挂 Product 了"，
    第一反应就是把粒子也建进来 —— 那正是契约 §9 R1 的坑。
    """

    code = models.CharField("产品编码", max_length=64, unique=True)
    name = models.CharField("产品名称", max_length=128)
    # category 的**可空性**变了：从"人人必填"变成"只有成品必填"。
    # 不改的地方同样重要：类型、值域（7 个袋型）、显示名一个字都没动，
    # 所以报表/筛选/后台/前端下拉全都不用改（契约 §7.1）。
    #
    # 为什么不给半成品加枚举值（"布"/"膜"/"粒子"）：`ProductCategory` 是**袋型**，
    # 给布填一个袋型是语义污染；而新增"布/膜"枚举值等于把"物料大类"塞进
    # "产品袋型"，两个正交的维度混成一个值 —— 之后"按袋型统计产量"就会
    # 把布也算进去（`dashboard` 的达成率正是这么算的）。
    # ⚠ **刻意不加 choices**（2026-10-19 改）：
    # 产品分类已改成可维护的**数据字典**（`common.DictType("product_category")`），
    # 字典可以随时新增一项。如果这里还留着 choices，就出现"两份白名单"：
    # 从字典里新加的分类，下拉能选、提交后模型层却直接拒绝保存 ——
    # 而且报错发生在 save 那一刻，用户看到的是"服务器错误"。
    # 取值校验改由序列化器查字典完成（见 ProductSerializer.validate_category）。
    category = models.CharField("产品类别", max_length=32, blank=True)
    # 物料类型。db_index：BOM 树与产品列表都要按它过滤，而它只有两个值，
    # 索引成本低、命中率高。
    product_type = models.CharField("物料类型", max_length=16,
                                    choices=ProductType.choices,
                                    default=ProductType.FINISHED,
                                    db_index=True)
    spec = models.CharField("规格", max_length=256, blank=True)
    # 同上：单位也改成字典（`common.DictType("uom")`）驱动，不再挂 choices。
    unit = models.CharField("单位", max_length=16, default=Uom.PIECE)
    # ---------- 标准单价（2026-10-27，用户要「材料单价 / 材料成本」两列）----------
    # **挂在物料档案上，一个料一个价** —— 不挂在 BOM 行上。
    # 为什么：同一颗粒子会出现在多棵树、多张 BOM 单里；行上各存一份就是
    # "同一个料 N 个价"，改价时漏改一处 → 成本合计静默错，而两个数都"看起来正常"。
    # 挂在档案上，改价只改一处，所有引用它的 BOM 立刻同步。
    #
    # 覆盖范围：成品 / 半成品（S-*）/ 原料（M-*，`ProductType.RAW`）/
    # 包材（`PACKAGING`）四类档案都在本表（W1.7 已给 12 个缺失物料建了档案），
    # 所以"任意一行 BOM 的单价"都能按 `material` FK 或 `material_code` 查到。
    #
    # **null = 未维护**，刻意不用 0 当哨兵：
    #   0 元是"这颗料不要钱"（赠品/免费件），未维护是"我们还不知道多少钱"。
    #   合计里两者处理不同（前者算 0，后者跳过并报数）——把未维护当 0
    #   会让成本看起来更低、而且看不出来。
    #
    # 口径：**不含税**人民币、**元/本档案的 unit**。
    #   半成品填的是**标准成本**（它自己的 BOM 卷积结果，本版按工艺估算），
    #   不是对外采购价 —— 界面上统一标注"估算，未取甲方采购价"。
    unit_price = models.DecimalField(
        "标准单价", max_digits=14, decimal_places=4, null=True, blank=True,
        help_text="不含税人民币，元/本位单位；空=未维护（成本算不出来，界面不许当 0）")
    #: 单价从哪来（2026-10-27）。`rollup` 时 `unit_price` 只是"上次落地值"，
    #: 生效价由 `mdm.costing.resolve()` 按默认 BOM 实时卷积 —— 覆盖见 `PriceMode`。
    price_mode = models.CharField(
        "单价来源", max_length=8, choices=PriceMode.choices,
        default=PriceMode.MANUAL, db_index=True,
        help_text="人工=用本档案的标准单价；卷积=按自己的默认 BOM 算材料成本")
    # 该产品主要在哪个车间生产（用于车间维度统计）。
    # 对半成品来说，这个字段就是"它在哪道工序产出"（布→fabric、淋膜→coating），
    # 也就是用户在树上想看到的"二级按工序"（契约 §7.2）。**不新造字段**：
    # 成品上它已经是"主产车间"，语义一致。
    workshop = models.CharField("主产车间", max_length=32,
                                choices=Workshop.choices, blank=True)
    # 2026-11-18 搬运调度路由：物料存在哪个仓，决定搬运任务发给哪套 WMS。
    # 用字符串编码（与 material_code 的身份约定一致），空 = 未配置。
    # 未配置时派单**报错而不是猜默认仓** —— 料被搬到没库位的地方，代价远大于让人去配。
    default_warehouse_code = models.CharField(
        "默认存储仓库", max_length=64, blank=True,
        help_text="搬运任务按它决定目的地；多套 WMS 时再由该仓归属推出用哪套 WMS")
    # 超交允收率(%)：**产品级默认值**。
    # 三层继承顺序是 产品 → 订单 → 工单，取第一个非 0 的生效（见
    # common/models.py 的 effective_over_delivery_rate）。
    # 为什么放在产品档案：同一个客户对同一款产品的允收比例通常是固定的，
    # 挂在产品上，订单/工单就不用每张都填一遍。
    # 0 = 不表态，继续往订单/工单找；三层都是 0 就是严格不允许超交。
    over_delivery_rate = models.DecimalField(
        "超交允收率(%)", max_digits=5, decimal_places=2, default=Decimal("0"),
        help_text="产品级默认超交允收率，0 表示不表态（沿用订单/工单上的值）")
    #: 物料结构化属性（2026-11-20 P1-1）。按 `category` 取属性模板
    #: （见 `mdm/material_attributes.py`），当前只有胶粘剂有模板。
    #
    # 为什么用 JSON 而不是给每类物料建表/加列：
    #   · 胶水的固含量/VOC/软化点这类字段，对"包材""原料"毫无意义，
    #     给整张 Product 加二十个空列是拿所有人的表宽换一类的方便；
    #   · ISA-95 的 MaterialClass 是"类属性范围"，本质就是按类给一组键值，
    #     JSON 正是它的轻量形态（独立建表的成本收益见 isa95 评估 §5）。
    # 为什么默认 dict 而不是 None：None 需要每处读都防 None，dict 让 "没填"
    # 与 "填了一半" 同构，前端 render 也更省事。**"没填"不等于"值为 0"**。
    attributes = models.JSONField("物料属性", default=dict, blank=True,
                                  help_text="按物料分类的属性模板填写的键值；见属性模板定义")
    #: 虚拟件（phantom assembly，P1 / G4，2026-11-24）。
    #
    # 解决什么：像"包装组件包（含 5 个包材）"这种中间层，业务上要能一眼看到
    # 它由什么组成，但又**不该单独建工单、不该单独入库存**。设成虚拟件后：
    #   · BOM 展开/倒扣时**穿透**它，直接扣它的子件（用量按比例相乘）；
    #   · 成本卷积仍照常计入（穿透的是"计划"，不是"成本"）；
    #   · 它自己不出现在计划订单、工单与库存里。
    #
    # 为什么用布尔而不建"虚拟 BOM 表"：那会把"计划属性"变成"结构属性"，
    # 导致同一物料在不同 BOM 里一处虚拟一处不虚拟 —— 那是维护灾难。
    is_phantom = models.BooleanField(
        "虚拟件", default=False,
        help_text="勾选后不建工单/不入库，展开时穿透到它的子件；成本照常计入")
    remark = models.TextField("备注", blank=True)

    class Meta:
        verbose_name = "产品"
        verbose_name_plural = "产品"
        ordering = ["code"]
        constraints = [
            # 成品必须有袋型；半成品不许有（有也不影响，但填空是常态）。
            #
            # 为什么用数据库约束而不是只在序列化器里校验：序列化器只管 API，
            # **admin / shell / seed 脚本 / 将来的 Excel 导入都不经过它**。
            # 而"成品没袋型"的坏法是不报错的：它只是从所有按袋型的统计里
            # 静默消失（报表总数变小，没人知道少了谁）。
            # Django 5.1 起参数名是 condition（6.0 移除了 check），本项目跑 6.1：
            # 写 check= 会让整个 app 无法 import（连 manage.py test 都起不来）。
            models.CheckConstraint(
                condition=~models.Q(product_type="finished") | ~models.Q(category=""),
                name="product_finished_has_category"),
        ]

    def __str__(self):
        return f"{self.code} - {self.name}"


# ==================== BOM ====================
# BOM 是「一个可生产物由哪些东西组成」，天然是一棵树：成品 → 半成品 → 原料。
# 本轮把它做成可展开的树（契约：``report/bom_tree_contract.md``），
# 真正必须改的只有一处：子件从"只能写字符串编码"变成"可以指向另一个 Product"。
#
# 为什么必须加 ``material`` 外键（而不是继续用 ``material_code`` 字符串）
# --------------------------------------------------------------------
# 用户要看的是"淋膜的原材料是布、布的原材料是粒子"。这句话要求「布」同时
# 出现在两个位置：它是淋膜的**投入侧**，又有自己的**产出侧** BOM（布→粒子）。
# 字符串无法被外键引用，也就无法"从这一行找到布的那棵 BOM 树" —— 树在"布"
# 那一层就断了，而且断得**毫无提示**：界面上布就是一个叶子，用户以为布就是
# 最底层。这是本轮最危险的一类静默失败（契约 §9 R1）。
#
# 为什么原料仍然用字符串（不给粒子建 Product）
# --------------------------------------------
# 项目里物料的身份空间**已经**是字符串：``wms.Inventory.material_code`` 与
# ``wms.StockMovement.material_code``（``unique_together`` 就建在它上面）。
# 给"粒子"再建一条 Product，它立刻有两个身份，而没有任何约束能保证两者
# 一致 —— 这一轮要消灭的正是这种双身份，不能反过来制造一个。
#
# 所以 ``Bom`` 有**两套**"子件"表示法，必须一直满足下面两条（B1/B2）：
#   B1  ``material`` 非空  → 以 FK 为准；``material_code``/``material_name``
#                            不再参与展示（可以为空，留着只是为了兼容旧数据）
#   B2  ``material`` 为空  → 这行是**叶子（原料）**，``material_code`` 必有值，
#                            且**不得**等于任何已存在的 ``Product.code``
# B2 没法写成数据库约束（要跨表比较字符串与外键），所以由三处一起守：
# ``manage.py check_bom_tree`` 的审计、``mdm/test_bom_tree.py`` 的 T6、
# 以及树接口里现算的 ``warnings``。
class Operation(TimestampMixin):
    """工序（operation）—— **跨路线复用的工序主数据**。

    ## 为什么必须有这张表（2026-10-27）

    `ProcessStep` 是"**某条路线下的一步**"：演示库里「制布」在 **7 条路线里各有一份**
    （7 个不同的行）。而 BOM 行要回答的是"这个料在哪道**工序类型**被消耗"，
    这个问题跨产品是一样的 —— 粒子永远在制布吃、油墨永远在凹印吃。

    没有这层主数据会怎样（实测）：
      · 4 个半成品的路线只有一道「质检入库」，里面没有制布/淋膜，
        它们的粒子行/膜料行**无处可挂**；
      · `Bom.step` 指向某个具体工序行，只对"本产品路线里恰好存在的那道"有效 ——
        而ERP-A那种"一个产品多套 BOM、工艺路线共用"的玩法根本撑不住。

    ## 与 `ProcessStep.work_center` 不是一回事

    `work_center` 是**机组**（吹膜机组 / 柔印机组 / 印刷机组 / 淋膜机组 / 复合机组 /
    包装台）——那是"用哪台设备做"，比工序更细。
    `Operation` 是**工序类型**（制布 / 凹印 / 淋膜 / 制袋 / 质检入库）——那是"做什么工艺"。
    两者不能互相代替：一个工序可以换机组，但工序还是那道工序。
    """

    code = models.CharField("工序编码", max_length=32, unique=True)
    name = models.CharField("工序名称", max_length=64)
    #: 排产顺序的缺省值（同一路线里按它排序；`ProcessStep.seq` 可覆盖）
    sort = models.PositiveSmallIntegerField("默认序号", default=10)
    remark = models.CharField("备注", max_length=128, blank=True)

    class Meta:
        verbose_name = "工序"
        verbose_name_plural = "工序"
        ordering = ["sort", "code"]

    def __str__(self):
        return f"{self.name}({self.code})"


class WorkCenter(TimestampMixin):
    """工作中心（work center）—— **可跨路线复用的机组主数据**。

    ## 为什么必须是主数据（2026-11-20 用户拍板 P1-4）

    以前 ``ProcessStep.work_center`` 是一段自由字符串，实测（2026-11-20 db.sqlite3）
    86 道工序里 56 条有值、30 条空。坏处有两处，都**不报错**：
      · 同一个机组写成「印刷机组」「印刷机」「印刷机组1#」三种名字，
        按机组汇总产能/负荷时会算成三个中心；
      · 改名要逐条改工序，漏一处就出现"一个机组两个名字"，而界面看不出来。

    建主数据后，一个机组只有一份，改名一处同步；工序引用的是 FK，
    不再按字符串匹配（本项目已明令禁止按名字判断，见 Operation 注释）。

    ## 与 Operation / Machine 的粒度区别（三层，不能互替）

    - ``Operation``  工序类型：做什么工艺（制布 / 凹印 / 淋膜 / 制袋）；
    - ``WorkCenter`` 工作中心：用哪组机器做（吹膜机组 / 印刷机组 / 包装台）；
    - ``Machine``    机台：具体哪一台（1# 凹印机）。
    一道工序可以换工作中心，工序还是那道工序；一个工作中心有多台机台。

    ## name 唯一的理由

    序列化器用 SlugRelatedField(name) 让前端继续按名字提交（保持既有契约），
    这要求 name 唯一，否则"按名字反查"会有歧义。
    """
    code = models.CharField("工作中心编码", max_length=32, unique=True)
    name = models.CharField("工作中心名称", max_length=64, unique=True)
    workshop = models.CharField("所属车间", max_length=32,
                                choices=Workshop.choices, blank=True)
    sort = models.PositiveSmallIntegerField("排序", default=10)
    remark = models.CharField("备注", max_length=128, blank=True)

    class Meta:
        verbose_name = "工作中心"
        verbose_name_plural = "工作中心"
        ordering = ["sort", "code"]

    def __str__(self):
        return f"{self.name}({self.code})"


class BomStatus(TextChoices):
    """BOM 单的审核状态（2026-10-27 用户拍板："审核要人工点击"）。

    只有两态，刻意不做"审核中/反审核中"这些中间态 ——
    中间态需要一个"谁在处理"的锁，而我们没有审批流引擎；
    做一个假的中间态只会让"卡在审核中"的单没人能推。

    ``DRAFT`` 的单**不能被工单选用**（见 ``BomHeader.pickable``）。
    """

    DRAFT = "draft", "未审核"
    AUDITED = "audited", "已审核"


class BomUsage(TextChoices):
    """BOM 用途（2026-11-24 P1 / G5b，SAP `BOM usage`）。

    ## 为什么需要

    同一产品可能同时存在"生产用 BOM""成本核算用 BOM""工程设计用 BOM"。
    没有用途字段时，它们只能靠**版本号**区分（V1.0 / V2.0 / 成本V1），
    而版本号不表达"这套是干什么的" —— 选版时会把成本 BOM 当成生产 BOM 用。

    ## 边界（Less is better）

    只做"用途标签 + 选版默认只取生产用途"，**不做**按用途分别维护
    BOM 行的权限/审核流程。本项目只有一个厂、一套审核人，分流程是过度设计。

    `PRODUCTION` 是默认值：存量 18 张 BOM 全部落在生产用途，选版行为不变。
    """

    PRODUCTION = "production", "生产"
    COSTING = "costing", "成本"
    ENGINEERING = "engineering", "工程"


class BomHeader(TimestampMixin, OperatorMixin):
    """BOM 单头 —— 一个产品可以有**多套** BOM 共存。

    ## 为什么现在才加这一层（2026-10-27）

    用户拍板："要做同一产品多套 BOM，多套 BOM 共存，通过**默认值**这个配置项
    设置当前默认用哪个版本；同时其他版本也可以使用，需要手动变更/选择。"

    在此之前 `Bom` 是**纯行级结构**：一个产品的 BOM = 它名下所有行，
    没有单头，也就没有地方挂"审核状态 / 默认 / 版本"。所以那时做不了ERP-A那种
    BOM 维护列表 —— 不是 UI 没做，是底下没有可挂的载体。

    ## 三条硬规则（都有守卫，别只改文档）

    1. **同产品同版本唯一**：`unique_together(product, version)`。
       否则"默认 V1.0 是哪套"没有答案。
    2. **同产品最多一个默认**：条件唯一索引（`is_default=True`）。
       没有它，"默认"这个词就没意义。
    3. **默认的必须是已审核的**：`clean()` 里拦。
       否则会出现"工单按一套没人审过的 BOM 扣料" —— 而它不会报错。

    ## `is_default` 与"其他版本也能用"

    默认只是**新建工单时的缺省值**。已存在的工单不受影响：工单开工时把
    BOM 版本"冻"在自己身上（见 `mes.WorkOrder.bom_header`），
    之后谁把默认切到别的版本，都不会让在制工单的倒扣口径凭空变化。
    """

    product = models.ForeignKey("Product", on_delete=models.CASCADE,
                                related_name="bom_headers",
                                verbose_name="产品")
    code = models.CharField("BOM 编号", max_length=32, unique=True)
    name = models.CharField("BOM 名称", max_length=128, blank=True)
    version = models.CharField("版本", max_length=16, default="V1.0")

    #: 用途（2026-11-24 P1 / G5b）：选版**只认生产用途**，成本/工程 BOM
    #: 不参与投料与倒扣。默认 production，存量数据行为不变。
    usage = models.CharField("用途", max_length=16, choices=BomUsage.choices,
                             default=BomUsage.PRODUCTION, db_index=True)

    status = models.CharField("审核状态", max_length=16,
                              choices=BomStatus.choices,
                              default=BomStatus.DRAFT)
    audited_by = models.CharField("审核人", max_length=64, blank=True)
    audited_at = models.DateTimeField("审核时间", null=True, blank=True)
    #: 同一产品当前默认用哪套。切换走 `set_default()`，不要直接改字段 ——
    #: 那会绕过"默认的必须已审核"和"同产品只能一个默认"两条规则。
    is_default = models.BooleanField("默认BOM", default=False)

    # ---------- 有效期区间（2026-11-24 P0，ISA-95 ProductDefinition / SAP DATUV）----------
    #: 生效起 / 生效止（含）。**空 = 不限**，存量 18 张 BOM 全空，行为不变。
    #
    # 为什么必需（SAP 那条经验的原话）："改版本时不是直接改日期，而是新建一个备选
    # BOM 再把原有效期的结束日期填清楚，否则 MRP 会把两个版本同时展开，造成重复需求。"
    # 没有日期区间时，"从某天起用新版"只能靠人工记 —— 而记错不报错，只会多算料。
    #
    # 为什么不自动改旧版的 effective_to（看似贴心，实则危险）：
    # 那会在用户不知情时改**另一条记录**，而"哪一版该在哪天截止"是业务决定。
    # 本项目的做法是：区间重叠 + 多命中时**报错不猜**（见 `production_header`），
    # 让人显式填截止日，而不是系统替人猜一个。
    effective_from = models.DateField("生效起", null=True, blank=True)
    effective_to = models.DateField("生效止（含）", null=True, blank=True)

    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "BOM 单"
        verbose_name_plural = "BOM 单"
        ordering = ["product__code", "-is_default", "version"]
        constraints = [
            # 唯一键含 usage（2026-11-24 P1 / G5b）：同一产品可以有
            # "生产 V1.0" 与 "成本 V1.0" 两张 —— 少了 usage 就撞约束，
            # 表现为建单据时报"版本重复"，而真正的原因是用途没进唯一键。
            models.UniqueConstraint(fields=["product", "version", "usage"],
                                    name="uniq_bom_version_per_product"),
            # 条件唯一：只在 is_default=True 的那些行之间唯一。
            # 用 UniqueConstraint + condition 而不是"代码里保证"——
            # "代码里保证"在两个并发请求同时设默认时会同时通过校验，然后双双落库。
            models.UniqueConstraint(fields=["product"],
                                    condition=models.Q(is_default=True),
                                    name="uniq_default_bom_per_product"),
        ]

    def __str__(self):
        flag = " ★默认" if self.is_default else ""
        return f"{self.code} {self.product.code} {self.version}{flag}"

    @property
    def pickable(self):
        """能不能被工单选用：**已审核**才可。

        未审核的 BOM 也能录入、也能看，但工单不能拿它扣料 ——
        否则"人工审核"这道关卡等于不存在。
        """
        return self.status == BomStatus.AUDITED

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.is_default and self.status != BomStatus.AUDITED:
            raise ValidationError(
                {"is_default": "默认 BOM 必须是已审核的 —— "
                               "否则工单会按一套没人审过的 BOM 扣料，而且不会报错。"})
        # 有效期顺序（2026-11-24）：起 > 止 等于一个永远不生效的区间，
        # 而这种"填了但没用"的错不会报错，只会让工单莫名其妙选不到这版。
        if self.effective_from and self.effective_to \
                and self.effective_from > self.effective_to:
            raise ValidationError({"effective_to": "生效止不能早于生效起。"})

    @property
    def is_effective_on(self):
        """今天是否在有效期内（空 = 不限）。仅用于列表显示，选版逻辑见 bom_lifecycle。"""
        from django.utils import timezone

        today = timezone.localdate()
        if self.effective_from and today < self.effective_from:
            return False
        if self.effective_to and today > self.effective_to:
            return False
        return True

    def audit(self, actor=""):
        """人工审核通过（用户拍板：审核要人点，不自动过）。"""
        from django.utils import timezone

        self.status = BomStatus.AUDITED
        self.audited_by = actor or ""
        self.audited_at = timezone.now()
        self.save(update_fields=["status", "audited_by", "audited_at", "updated_at"])

    @transaction.atomic
    def revoke_audit(self, actor=""):
        """反审核：退回未审核，供修改。

        ⚠ 已审核的 BOM **不允许直接改行**（见 `Bom.save()`）。
        要改就反审核 → 改 → 再审核，改完的版本对**新**工单生效；
        在制工单早已冻住旧版本，不受影响。
        """
        from django.utils import timezone
        type(self).objects.filter(pk=self.pk).update(updated_at=timezone.now())
        if (self.production_plans.filter(state="confirmed").exists() or
                self.plan_bom_selections.filter(plan__state="confirmed").exists()):
            raise ValueError('该 BOM 已用于确认的生产方案，请复制新版本后修改')
        if self.production_orders.exists() or self.lines.filter(issue_lines__isnull=False).exists():
            raise ValueError('该 BOM 已被生产工单冻结使用，不能反审核；请复制为新版本后修改')
        self.status = BomStatus.DRAFT
        self.audited_by = ""
        self.audited_at = None
        fields = ["status", "audited_by", "audited_at", "updated_at"]
        # 反审核后不能再是默认 —— 否则违反"默认必须已审核"。
        if self.is_default:
            self.is_default = False
            fields.append("is_default")
        self.save(update_fields=fields)

    def set_default(self, actor=""):
        """把这一套设为该产品的默认（同一事务里把别的默认清掉）。"""
        from django.db import transaction

        # 用 ValueError 而不是 django 的 ValidationError：
        # 后者是给表单/`full_clean()` 用的，接口层捕获的是 DRF 的 ValidationError，
        # 名字一样但不是一个类 —— 抛错了会变成 500「服务器内部错误」，
        # 用户看到的是"系统坏了"而不是"这套 BOM 还没审核"。
        if not self.pickable:
            raise ValueError(f"{self.code} 还没审核，不能设为默认 BOM。")
        with transaction.atomic():
            (type(self).objects
             .filter(product_id=self.product_id, is_default=True)
             .exclude(pk=self.pk)
             .update(is_default=False))
            self.is_default = True
            self.save(update_fields=["is_default", "updated_at"])


class Bom(TimestampMixin, OperatorMixin):
    """物料清单（任意层：成品 → 半成品 → 原料）。

    结构用 **`parent` + `path` + `level` 三件套**表达任意层：

    * ``parent`` —— 邻接关系。给 FK 约束、给 ``children`` 直接查询；
    * ``path``   —— 物化路径（``000004/000012/``），一条 ``LIKE`` 前缀扫描
      就能取整棵子树。**用 pk 拼，不用 material_code**：编码是业务标识，
      甲方会改（本轮 P1 刚把前缀定成 S-/M-，将来还会调）；路径是结构标识，
      只在移动节点时由系统改写。两者混用的话，业务上一改编码，整棵子树就
      断链 —— 而断链不报错，只是查询里扫不到，界面表现是"这个成品下的
      料全没了"而总数没变（契约 §9 R1 的同款坏法）。
    * ``level``  —— 由 ``parent`` 推出（``save()`` 里算），**不接受手填**。
      历史上它是人手填的，于是"父在第 2 层、子在 1 层"这种数据能存进去，
      而它只影响缩进，没有任何地方会报错。
    """

    product = models.ForeignKey(Product, on_delete=models.CASCADE,
                                verbose_name="所属产品", related_name="bom_lines")
    parent = models.ForeignKey("self", null=True, blank=True,
                               on_delete=models.CASCADE,
                               verbose_name="上级节点", related_name="children")
    # 可展开的子件（半成品/成品）。为空 = 叶子（原料），此时看 material_code。
    # PROTECT：一个半成品被别的 BOM 用着时，不允许顺手把它的 Product 删掉 ——
    # 删了那些 BOM 行会变成"指向空气"，而树不会报错，只会少一枝。
    material = models.ForeignKey(Product, null=True, blank=True,
                                 on_delete=models.PROTECT,
                                 related_name="used_in_bom",
                                 verbose_name="子件（可生产物）",
                                 help_text="指向半成品/成品；为空表示原料，看 material_code")
    material_code = models.CharField("物料编码", max_length=64, blank=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    quantity = models.DecimalField("用量", max_digits=12, decimal_places=3, default=1)
    loss_rate = models.DecimalField("损耗率(%)", max_digits=5, decimal_places=2,
                                    default=Decimal("0"))
    # 这一行的用量/损耗率是不是**示意值**（行业区间中值/假设），而不是实测。
    #
    # ⚠ 默认 **True**（保守）：没有证据证明是实测，就按示意算。
    #   默认 False 会让"忘了标"变成"声称实测" —— 而演示时那个 4% 会被
    #   自然当成实测值讲出去，这是最难事后纠正的一类错。
    #   判据同"两种现实不许压成一个值"：**"没有证据"与"是实测"不能用同一个值表达**。
    #
    # 由 seed / 录入方逐行标死，**不要用业务逻辑推断**（推断出来的来源同样是假设）。
    is_illustrative = models.BooleanField(
        "含示意数据", default=True,
        help_text="用量/损耗率是否为示意值（行业区间中值或假设）；"
                  "默认 True —— 没有证据证明是实测就按示意算")
    unit = models.CharField("单位", max_length=16, default="个")
    # level 从"人手填"改成"由 parent 推出"：editable=False 让 admin 表单
    # 不再提供输入框（否则填了也不生效，是最坏的一种"看起来能改"）。
    level = models.PositiveSmallIntegerField("层级", default=1, editable=False)
    path = models.CharField("物化路径", max_length=512, editable=False,
                            db_index=True,
                            help_text="如 000004/000012/，由 save() 维护，勿手改")
    remark = models.CharField("备注", max_length=256, blank=True)

    # ---------- 多版本 + 工序归属（2026-10-27 用户拍板）----------
    header = models.ForeignKey(BomHeader, on_delete=models.CASCADE,
                               related_name="lines", verbose_name="BOM 单")
    #: 这一行在**哪道工序**被消耗（指向工序主数据，不是某个路线里的具体一步）。
    #
    # 为什么要它：改之前倒扣（`mes/handlers.py::_backflush_materials`）是
    # **按产品整体**扣「该产品 BOM 的全部采购料」，不分工序。于是：
    #   · 一条路线有两道「原位流转（不入库）」的工序时，两道会各扣一遍全料；
    #   · 「完工入库」的工序（制布/淋膜/制袋）**完全不扣料** ——
    #     演示库里粒子和膜从来没被扣过（`dispatch_step` 出库流水实测 0 条）。
    # 两者都不会报错，只是库存和成本悄悄错。
    #
    # ⚠ 曾经指向具体 `ProcessStep`，撤了：`ProcessStep` 是"某条路线下的一步"，
    # 「制布」在 7 条路线里各有一份，而 4 个半成品的路线里压根没有制布 ——
    # 它们的粒子行无处可挂。必须指向**工序主数据**（`Operation`）才跨得过去。
    operation = models.ForeignKey("Operation", null=True, blank=True,
                                  on_delete=models.PROTECT,
                                  related_name="bom_lines",
                                  verbose_name="消耗工序",
                                  help_text="这一行的料在哪道工序被消耗；"
                                            "留空表示未指定（审核时应清零）")

    # ---------- 行级选择条件（2026-11-24 P0 / G2，150% BOM）----------
    #: 这一行**在什么条件下才被选中**。空 dict = 永远选中（普通行，存量行为不变）。
    #
    # ## 为什么需要（用户 2026-11-24 拍板"按建议方案执行"）
    #
    # 补 G2 之前，`BomSelectionRule` 只能选"整张 BOM"。于是"客户 A 用 A 料、
    # 客户 B 用 B 料"只能建两张几乎相同的 BOM —— 改一处漏一处，且不报错。
    # 有了行条件，**一张 BOM 覆盖所有变体**（论文里的 150% BOM），
    # 展开时按上下文做减法，只留下命中的行。
    #
    # ## 格式（与 `BomSelectionRule.conditions` 刻意不同，别混）
    #
    # 规则用的是"`{维度: 值}` 全等子集匹配"；行条件还需要"范围/枚举"，
    # 所以用带操作符的结构：
    #
    #     {"op": "and", "items": [
    #         {"char": "customer", "op": "in",  "value": ["C001", "C002"]},
    #         {"char": "grammage", "op": "gte", "value": "80"}
    #     ]}
    #
    # 操作符：eq / ne / in / gte / lte。**不做数量运算**
    # （不做 `quantity = f(特征)`）—— 那是参数化 BOM，本项目没这个需求，
    # 做了就是过度设计（见设计文档 §4.2 的边界）。
    #
    # 缺维度 = 该条件不满足（不是通配）。与规则层同一个判据：
    # 否则一条只写 customer 的行会命中所有没有 customer 的订单，越写越宽。
    selection_condition = models.JSONField(
        "行选择条件", default=dict, blank=True,
        help_text='空=永远选中。如 {"op":"and","items":[{"char":"customer","op":"in","value":["C001"]}]}')

    # ---------- 替代组（2026-11-24 P1 / G3）----------
    #: 替代组名（组内互斥，只取一组）。空 = 普通行（永不与别的行互斥）。
    #
    # ## 解决什么
    #
    # 主料断供时，原来的做法是**改 BOM**（删一行、加一行）—— 那会影响所有订单，
    # 且已冻结的工单口径也会被质疑。有了替代组，切换只是改优先级，结构不动。
    #
    # ## 边界（与 SAP 一致）
    #
    # - 替代组只在**同一张 BOM 单内**成立，不做跨层级替代（SAP 也禁止）；
    # - 不做"按库存自动选"：库存查询在展开时是额外一次 IO，且"选哪个"是计划员的
    #   决定（可能因为批次质量/价格）。系统只保证"同组只用一个"，不替人挑；
    # - 不做比例替代（`alt_ratio`）：本项目没这个需求，加了就是过度设计。
    alt_group = models.CharField(
        "替代组", max_length=32, blank=True, db_index=True,
        help_text="同组内互斥，只取一组；留空=普通行，不参与替代")
    #: 组内优先级：**数字小的优先生效**，同值按 id 小的优先（结果确定）。
    #: 缺料时把主料调大、替代料调小即可切换，BOM 结构不动。
    alt_priority = models.PositiveSmallIntegerField(
        "替代优先级", default=1,
        help_text="同组内数字小的优先；1=主选。只在 alt_group 非空时有意义")

    class Meta:
        verbose_name = "BOM"
        verbose_name_plural = "BOM"
        ordering = ["level", "id"]
        constraints = [
            # 自环：A 的 BOM 里出现 A。这是树结构的头号事故，
            # 数据库能拦就拦（深环 A→B→A 拦不住，由展开时的 visited 兜）。
            # 注意 material 为 NULL 时 SQL 的三值逻辑会让这个 CHECK 通过，
            # 这正是我们要的：叶子行没有 material。
            models.CheckConstraint(condition=~models.Q(material=models.F("product")),
                                   name="bom_no_self_reference"),
        ]

    def __str__(self):
        # B1：material 非空时以 FK 为准。若这里仍读 material_name，
        # 子件行（FK 有值、material_name 通常为空）会显示成 "ROOT" ——
        # 而 ROOT 是"该产品 BOM 的头"的意思，两者混淆会让 admin 列表、
        # 报错信息、追溯面板里一行数据看起来是另一行。
        name = self.material.name if self.material_id else (self.material_name or "ROOT")
        return f"{self.product.code} L{self.level} {name}"

    # ---------- 树结构维护 ----------
    @staticmethod
    def _default_header_by_product(product):
        """取（或建）该产品的"当前该用"的 BOM 单。

        取法三级，顺序就是优先级：
          ① 标了默认的那张（人工选定的默认）；
          ② 没有默认时，取**已审核**的第一张（升级迁移建出来的存量单就是这种）；
          ③ 都没有 → 建一张**未审核**的 V1.0。

        ⚠ ③ 必须是 draft，不能图省事标 audited：
        标 audited 之后 "已审核不许直接改行" 会立刻把这个人自己锁在外面 ——
        seed、脚本、界面行内编辑全部报错，而报错文案看起来像"数据坏了"。

        `is_default` 在 ③ 里留 False：默认单按规则必须是已审核的（见 `clean()`），
        这里没审过就不该占默认位；而 ①② 的兜底保证"没有默认也能取到单"。
        """
        header = BomHeader.objects.filter(product=product,
                                          is_default=True).first()
        if header is not None:
            return header
        header = (BomHeader.objects.filter(product=product,
                                           status=BomStatus.AUDITED)
                  .order_by("id").first())
        if header is not None:
            return header
        header = BomHeader.objects.filter(product=product).order_by("id").first()
        if header is not None:
            return header
        return BomHeader.objects.create(
            product=product, code=f"BOM-{product.code}"[:32], name=product.name,
            version="V1.0", status=BomStatus.DRAFT, is_default=False)

    def _default_header(self):
        return Bom._default_header_by_product(self.product)

    @property
    def is_root(self):
        """根行 = 该产品 BOM 的头（material_code 为空，不代表任何物料）。"""
        return self.parent_id is None

    def net_quantity(self):
        """含损耗的实际需求用量 = 用量 × (1 + 损耗率/100)。

        这是**这棵树唯一允许出现的数量计算**：只对它的父生效。
        不同层的单位不同（个 / m / kg），任何"总用量"都是跨单位的假数，
        所以树接口的 ``counts`` 里只给条数、不给任何数量（契约 §3.3 硬规则 1）。

        ## ⚠ 算术前一律 ``Decimal(str(x))``：这是根因，不是特例

        同一个字段在两种时刻是**两种 Python 类型**：

        | 值从哪来 | ``quantity`` / ``loss_rate`` 的类型 |
        | --- | --- |
        | 从数据库回读 | ``Decimal`` |
        | 刚 ``Bom(...)`` 构造、还没 save/refresh | ``int``（字段 default 或调用方传的字面量） |

        而 ``1 + 0 / 100`` 在 Python 3 里是 **float**（``int / int`` 得到 float）。
        于是「Decimal 数量 × float 系数」直接
        ``TypeError: unsupported operand type(s) for *: 'decimal.Decimal' and 'float'``。

        现网不炸，只因为所有调用方都先经过了 DB；炸的是导入命令、测试夹具、
        将来的批量导入 —— 而报错原文里一个 BOM 字都没有，看不出跟这里有关。

        所以：字段 default 改成 ``Decimal("0")`` 只是**堵住源头**；
        调用方还能亲手传 int / float 进来（``Bom(quantity=1)``），
        那一路只能在这里兜。**两者缺一不可**，别只做一半。
        """
        quantity = Decimal(str(0 if self.quantity is None else self.quantity))
        loss_rate = Decimal(str(0 if self.loss_rate is None else self.loss_rate))
        return quantity * (1 + loss_rate / Decimal("100"))

    def material_cost(self, unit_price):
        """材料成本 = **净用量**（含损耗的实际领用量）× 单价。

        为什么乘净用量而不是用量：成本要按"真正从仓库领出去、也真正报废掉"的量算 ——
        损耗那部分也是花了钱的。用净用量还有一个好处：它和领料单/倒扣同源
        （`mes/handlers.py` 按净用量扣料），造价与扣料永远对得上。

        **单价必须由调用方传进来**（2026-10-27 定）：单价是**物料档案**上的属性
        （`Product.unit_price`，一个料一个价），BOM 行上**不存**第二份。
        为什么不存行上：同一颗粒子会出现在多棵树、多张单里，行上各存一份就是
        "同一个料 N 个价"，改价漏改一处 → 成本静默错，而两个数都"看起来正常"。

        单价为 None（未维护）时返回 **None**，不是 0：
        调用方必须把"算不出来"和"算出来是 0"分开处理（合计里跳过它并报数）。
        """
        if unit_price is None:
            return None
        return (self.net_quantity() * unit_price).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def _structure_prefix(self):
        """父路径 + 父层级；根节点是 ``("", 1)``。

        单独抽出来是为了让 ``save()`` 与 ``check_bom_tree`` 用**同一段**
        计算 —— 审计命令若自己再写一遍公式，两边就会悄悄分叉，
        而分叉的表现是"审计通过但树是坏的"。
        """
        parent = self.parent
        if parent is None:
            return "", 1
        return parent.path, parent.level + 1

    def _expected_structure(self):
        """(path, level)：永远由 parent 推出，与库里现有值无关。"""
        prefix, level = self._structure_prefix()
        return f"{prefix}{self.pk:06d}/", level

    def save(self, *args, **kwargs):
        """保存，并维护 ``path`` / ``level``；改了 ``parent`` 就重写整棵子树。

        为什么新增时要写两次
        --------------------
        ``path`` 用 pk 拼，而 pk 是**插入之后**才有的。所以第一步先落库拿到
        pk，第二步把算好的 path/level 写回去。两步都在调用方的事务里
        （Django 的 ``objects.create()`` 若在事务外，第一次插入已提交，
        第二次失败会留下一条 path='' 的孤儿行 —— 这正是
        ``check_bom_tree`` 要审计的 I1 违规，而不是靠"应该不会发生"）。

        为什么改 parent 要重写子树
        --------------------------
        这是**唯一**会破坏整棵树的操作，而且坏法不报错：后代 path 没跟着改，
        子树就从所有 ``path LIKE`` 查询里消失（数据还在库里），界面表现是
        "这个成品下的料没了"而列表总数没变。所以这里不靠调用方记得，
        由 ``save()`` 自己发现"path 变了"就重写后代。

        为什么这里要拦"material 指向物料档案"
        ------------------------------------
        ``raw`` / ``packaging`` 是**物料档案**，身份是 ``material_code`` 字符串
        （见 ``ProductType`` 类注释）。若 ``Bom.material`` 指向它们，同一批料
        就同时有 FK 身份和字符串身份 —— 契约 §9 R1 说的正是这种"两个身份、
        没有约束保证一致"。而它的坏法是**安静**的：树能画出来、名字也对，
        只是从这一刻起"BOM 里的膜"和"库存里的膜"要靠人记得是同一个。

        为什么不写成数据库约束：``CheckConstraint`` 不能跨表看
        ``material.product_type``。所以放在 ``save()``（唯一写入口：
        seed / admin / 脚本都要经过它），并在 ``check_bom_tree`` 里审计存量。
        """
        # ---- 没指定单头 → 挂该产品的默认单（2026-10-27）----
        # 为什么允许"不传 header"：业务上一条 BOM 行**必须**属于某张单，
        # 而"没指定"的自然含义就是"当前默认的那套"。有这个兜底，
        # seed / 脚本 / 测试里 20 多处 `Bom.objects.create(...)` 不用全部改一遍
        # —— 那些地方本来也不关心版本，逐个补 `header=` 只会制造 20 个出错机会。
        # 要指定版本（第二套 BOM）时显式传 `header=`。
        if self.header_id is None and self.product_id:
            self.header = self._default_header()
        if self._state.adding and self.header_id and self.header.production_orders.exists():
            raise ValueError('该BOM已被工单冻结使用，不能追加行；请复制新版本')

        # ---- 已审核的 BOM 不许直接改行（2026-10-27）----
        # 为什么：用户拍板"审核要人工点击"。如果审完还能随便改，
        # 这次审核就只是盖了个章 —— 而且盖章之后错的数据更难被怀疑。
        # 要改就"反审核 → 改 → 再审核"，这条路径本身也是留痕的。
        if not self._state.adding and self.header_id:
            prev = (type(self).objects.filter(pk=self.pk)
                    .values_list("header__status", flat=True).first())
            if prev == BomStatus.AUDITED:
                raise ValueError(
                    f"BOM 单 {self.header.code} 已审核，不能直接改行。"
                    f"请先反审核（改完再审核），否则这次审核等于没做。")
        # ---- 行必须与单头同产品、同单（多版本隔离）----
        # 不做的话：A 产品的行可以挂到 B 产品的单上，或者挂到另一个版本的单上 ——
        # 树能画出来、名字也对，只是这一行永远不属于当前版本。
        if self.header_id and self.product_id:
            if self.header.product_id != self.product_id:
                raise ValueError(
                    f"BOM 行的产品（{self.product.code}）与单头的产品"
                    f"（{self.header.product.code}）不一致。")
        if self.parent_id:
            parent = type(self).objects.filter(pk=self.parent_id).values(
                "header_id", "product_id").first()
            if parent and self.header_id and parent["header_id"] != self.header_id:
                raise ValueError(
                    "上级节点属于另一张 BOM 单 —— 不同版本的树不能混在一起，"
                    "否则展开时会画出跨版本的枝条。")
        if self.material_id and self.material is not None:
            if self.material.product_type not in ProductType.tradable():
                raise ValueError(
                    f"BOM 行 {self.pk} 的物料「{self.material.code}」是"
                    f"{self.material.get_product_type_display()}（物料档案），"
                    f"不能作为子件外键：原料/包材的身份是 material_code 字符串，"
                    f"身份只能有一个。要么改用 material_code='{self.material.code}'，"
                    f"要么把它建成半成品。")
        if self._state.adding:
            super().save(*args, **kwargs)          # 第一步：拿到 pk
            self.path, self.level = self._expected_structure()
            # 用 queryset.update 而不是再 save()：避免递归进来，
            # 也避免把 updated_at 从"插入时刻"改成"结构回填时刻"。
            type(self).objects.filter(pk=self.pk).update(
                path=self.path, level=self.level)
            return

        before = type(self).objects.filter(pk=self.pk).values(
            "path", "level").first() or {}
        old_path = before.get("path") or ""
        old_level = before.get("level") or self.level

        self.path, self.level = self._expected_structure()

        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = list(set(update_fields) | {"path", "level"})
        super().save(*args, **kwargs)

        if old_path != self.path:
            self.rewrite_subtree(old_path, self.level - old_level)

    def rewrite_subtree(self, old_path, delta_level):
        """``path`` 变了以后，按前缀替换改写所有后代（I3 不变式）。

        为什么逐个算、一次 bulk_update，而不是一条 ``UPDATE ... REPLACE()``：
        一条 SQL 更快，但字符串函数在 SQLite / PostgreSQL 上写法不同，
        而且**改错了不报错，只会静默断链**。这里 Python 侧算清楚、
        一次 bulk_update，有返回行数可断言，出问题一眼能定位。
        节点上千时再考虑数据库函数（触发条件写进契约 §2）。
        """
        if not old_path:
            return 0
        descendants = list(type(self).objects.filter(path__startswith=old_path)
                           .exclude(pk=self.pk))
        for node in descendants:
            node.path = self.path + node.path[len(old_path):]
            node.level = max(1, node.level + delta_level)
        if descendants:
            with transaction.atomic():
                type(self).objects.bulk_update(descendants, ["path", "level"])
        return len(descendants)

    def subtree_qs(self):
        """本节点及所有后代（含自己）—— 一条 LIKE 前缀扫描，走 path 索引。"""
        return type(self).objects.filter(path__startswith=self.path)

    def subtree_ids(self):
        return list(self.subtree_qs().values_list("pk", flat=True))


# ==================== 工艺路线 ====================
class RouteCategory(models.TextChoices):
    """工艺路线的**产出终点**分类（2026-10-27 用户拍板）。

    只有一条依据：**这条路线做到哪一步**（产出交到谁手里）。

    刻意**不按产品类别**（``Product.category``）分 —— 产品类别已经在物料档案里，
    路线再分一次就是两套口径，而两套口径必然有一天不一致、且不一致的时候
    没有任何地方会报错。产品是"马甲"，路线是"做法"，两件事分开记。

    ⚠「工序链未配全」**不是**这里的取值：那是**数据完整度**，是算出来的
    （见 ``ProcessRouteSerializer.get_chain_ok``），不是业务分类。
    把两者塞进一个字段，将来"把工序补齐了"还得回头改分类 —— 而那时候
    没人会记得还有这个字段要改。
    """

    FINISHED = "finished", "成品路线"
    SEMI = "semi", "半成品路线"
    SHARED = "shared", "通用路线"


class ProcessRoute(TimestampMixin, OperatorMixin):
    """工艺路线（一个产品可有多个版本）"""

    code = models.CharField("路线编码", max_length=64, unique=True)
    name = models.CharField("路线名称", max_length=128)
    product = models.ForeignKey(Product, on_delete=models.CASCADE,
                                verbose_name="产品", related_name="routes")
    version = models.CharField("版本", max_length=16, default="v1.0")
    is_active = models.BooleanField("是否启用", default=True)
    #: 路线分类。默认 ``finished``：演示库里 39 条路线有 35 条是给成品用的，
    #: 默认成"成品路线"比默认成空更接近现实（空值会让列表出现一片空白，
    #: 而空白会被读成"这个字段没接"，不是"这条还没分类"）。
    category = models.CharField(
        "路线分类", max_length=16, choices=RouteCategory.choices,
        default=RouteCategory.FINISHED, db_index=True,
        help_text="成品路线=产出可直接发货；半成品路线=产出交下游继续加工；"
                  "通用路线=不绑单一产品")
    # 工艺路线**可视化编辑器**（前端 AntV X6）保存的画布快照。
    #
    # 为什么单独存一个 JSONField，而不是每次由 steps 表反推生成：
    # 反推只能还原"工序顺序"，还原不了操作者**手动拖拽的布局**
    # （谁在左、谁在右、连线怎么绕）。而工艺路线的图示往往是车间墙上贴的
    # 作业指导书，布局本身是有信息的，不能丢。
    # null 表示"还没画过图"，前端打开时直接初始化一张空白画布。
    layout = models.JSONField("画布布局", null=True, blank=True)
    remark = models.TextField("备注", blank=True)

    class Meta:
        verbose_name = "工艺路线"
        verbose_name_plural = "工艺路线"
        ordering = ["-is_active", "code"]

    def __str__(self):
        return f"{self.code} ({self.version})"


class StepOutputMode(models.TextChoices):
    """工序完工后的产出怎么处理。**这是配置，不是代码**

    ``none``     原位流转：不产出、不入库（凹印就是这条 —— 印的还是那张外购膜）
    ``inbound``  入库：报工良品数进 ``output_warehouse``
    ``transfer`` 转库：从工序所在车间的线边仓转到 ``output_warehouse``

    为什么做成字段而不是在代码里 ``if step.name == "凹印"``：
    工艺会变（业务原话"很多业务需求会变"）。写成字段后，改工艺只改这一列数据，
    而写死名字的代码在改名/合并工序那天会**静默变成另一条分支** ——
    上一轮"柔印并入凹印"就是活例子：代码里三处按名字判断全部失效且不报错。
    """

    NONE = "none", "原位流转（不入库）"
    INBOUND = "inbound", "完工入库"
    TRANSFER = "transfer", "转库（线边→目标仓）"


class ProcessStep(TimestampMixin):
    """工序（隶属于工艺路线）"""

    # PROTECT（A1/A5b）：工序"属于"路线，CASCADE 语义本身没错 ——
    # 但 DispatchList.step 引用了它，删路线会连带删工序、进而让历史派工单
    # 的工序归属无处可指。所以"语义对、后果错"，必须 PROTECT。
    # 停用路线请用 is_active=False，不要物理删除。
    route = models.ForeignKey(ProcessRoute, on_delete=models.PROTECT,
                              verbose_name="工艺路线", related_name="steps")
    seq = models.PositiveSmallIntegerField("序号")
    name = models.CharField("工序名称", max_length=128)
    workshop = models.CharField("执行车间", max_length=32,
                                choices=Workshop.choices, blank=True)
    #: 这道工序用哪组机器做（工作中心主数据）。
    # 2026-11-20 从自由字符串改为 FK：原先 64 道工序里 9 条空、同名三种写法，
    # 按机组汇总会算错且不报错。改 FK 后改名一处同步、不再按字符串匹配。
    #
    # PROTECT：被工序引用的工作中心不许物理删除（同 default_machine 的理由）——
    # 停用走 remark 标注或新建替代中心，删掉会让历史工序的机组归属静默消失。
    # 可空：9 条存量本来就没填，迁移**不猜**（沿用 Operation 的"留空比挂错好"）。
    work_center = models.ForeignKey(
        "WorkCenter", null=True, blank=True, on_delete=models.PROTECT,
        related_name="steps", verbose_name="工作中心",
        help_text="用哪组机器做；留空表示未指定")
    #: 这道工序属于哪个**工序类型**（制布/凹印/淋膜/制袋/质检入库）。
    #
    # 为什么不是按 `name` 判断：本项目已经因为"代码里写死工序名"栽过一次
    # （「柔印并入凹印」时三处按名字判断全部失效且不报错）。要有 FK 才查得准。
    # 可空：演示库 64 道工序里有一些名字不在主数据里（提手/包装等），
    # 迁移时**不猜**，留空并由 `manage.py check_operations` 报出来。
    operation = models.ForeignKey("Operation", null=True, blank=True,
                                  on_delete=models.PROTECT,
                                  related_name="steps",
                                  verbose_name="工序类型")
    #: 这道工序的**默认机台**（组态图的"已绑机台"就来自这一列）。
    #
    # 为什么放工序上、而不是放进组态图那张 JSON 里
    # ----------------------------------------------
    # "这道工序在哪台机上做"是**工艺事实**，不是画图样式。放进 JSON 会变成
    # 第二份事实源：机台停用了/换车间了，图里那份值不会跟着变，而且不会报错，
    # 只会让图上画着一台不存在的机台。放外键，主数据一改，图跟着改。
    #
    # 为什么是 PROTECT 而不是 SET_NULL
    # ------------------------------
    # SET_NULL 的效果是"机台被删了就把绑定抹掉" —— 但机台根本**不该被删**：
    # 派工单的 machine 是 PROTECT，一台有历史派工单的机台删不掉。
    # 机台不用了走 `status=retired`（见 MachineStatus.RETIRED 的注释），
    # 那是一条**可查的历史**；PROTECT 保证"这道工序在哪台机做"这句话
    # 不会因为一次主数据删除而静默消失 —— 而静默消失没有任何界面能发现。
    #
    # 可空：不是每道工序都绑得死一台机。制袋车间的 80 台机是**互换**的，
    # 硬填一台会让组态图谎称"这道工序只在一台机上做"。空 = 用池（按车间的机台池）。
    default_machine = models.ForeignKey(
        "Machine", null=True, blank=True, on_delete=models.PROTECT,
        related_name="+", verbose_name="默认机台",
        help_text="留空 = 走车间机台池（组态图里画成一个池节点，不铺逐台）")

    std_hours = models.DecimalField("标准工时(h)", max_digits=6,
                                    decimal_places=2, default=Decimal("0"))
    std_rate = models.DecimalField("标准节拍(件/h)", max_digits=10,
                                   decimal_places=2, default=Decimal("0"),
                                   help_text="用于计算标产")
    qc_required = models.BooleanField("需质检", default=False)
    # ---------- 工序级入库的三列配置（唯一输入：工序产出物与入库仓配置.md）----------
    #
    # 为什么放在工序上而不是产品上：同一个产品在不同路线里同一道工序的产出物是一样的，
    # 但"入哪个仓"取决于工序所在车间（制布线边仓 ≠ 制袋线边仓）。挂在工序上，
    # 一条路线从别的产品复制过来时配置能跟着走。
    #
    # 三个字段都可空：**空表示"还没配"**，不等于"不入库"。所以
    # `output_mode` 单独有 `none` 值来表达"明确不入库"（凹印）。
    # 空值和 none 压成一个值的话，"没配"会被当成"设计如此"，从此没人补。
    output_product = models.ForeignKey(
        Product, on_delete=models.PROTECT, null=True, blank=True,
        related_name="output_of_steps", verbose_name="产出物",
        help_text="这道工序产出什么（成品编码 / 半成品）。凹印无产出物则留空")
    output_warehouse = models.ForeignKey(
        # 用字符串引用，避免 mdm 在导入期依赖 wms（wms.models 反过来 import 了
        # mdm 的 Workshop，模块级互相 import 会直接起不来）。
        "wms.Warehouse", on_delete=models.PROTECT, null=True, blank=True,
        related_name="input_steps", verbose_name="入库仓",
        help_text="入哪个仓。留空 = 未配置，不是'不入库'（不入库请选 output_mode=none）")
    output_mode = models.CharField(
        "产出处理方式", max_length=16, choices=StepOutputMode.choices,
        default=StepOutputMode.NONE,
        help_text="none=原位流转 / inbound=入库 / transfer=从线边仓转库")
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "工序"
        verbose_name_plural = "工序"
        ordering = ["route", "seq"]
        unique_together = [("route", "seq")]

    def __str__(self):
        return f"{self.route.code} #{self.seq} {self.name}"


# ==================== 机台 ====================
class Machine(TimestampMixin, OperatorMixin):
    """机台 / 设备台账"""

    code = models.CharField("机台编码", max_length=32, unique=True)
    name = models.CharField("机台名称", max_length=128)
    workshop = models.CharField("所属车间", max_length=32, choices=Workshop.choices)
    machine_type = models.CharField("设备类型", max_length=64, blank=True)
    status = models.CharField("运行状态", max_length=32,
                              choices=MachineStatus.choices,
                              default=MachineStatus.STANDBY)
    rated_speed = models.DecimalField("额定节拍(件/h)", max_digits=10,
                                      decimal_places=2, default=Decimal("0"),
                                      help_text="OEE 性能开动率的分母")
    utilization_rate = models.FloatField("利用率(%)", default=0)
    bought_at = models.DateField("投产日期", null=True, blank=True)
    remark = models.TextField("备注", blank=True)

    # ---------- 车间平面坐标（数字孪生/组态图用） ----------
    #
    # 为什么放在机台主数据上，而不是放一个 layout.json 静态文件
    # ------------------------------------------------------
    # 坐标和"这台设备叫什么、在哪个车间"一样，都是**设备自身的属性**。
    # 放 JSON 会变成第二份事实源：设备改了名、挪了位置，得同时改两处，
    # 而漏掉的时候不会报错，只会在图上画到一个不存在的位置。
    #
    # 更重要的一条：用户的真实 CAD（DXF）已经在手，将来要"把图纸坐标填进来"。
    # 填的只能是**字段值**——如果坐标在 JSON 里，就得写脚本改文件；
    # 在字段里，一条 UPDATE 或者 Excel 导入就完事。
    #
    # 单位用毫米(mm)，相对**本车间平面原点**（车间左上角），不搞全局坐标系：
    # 车间之间本来就没有可比的相对位置，用全局坐标只会让 CAD 导入时
    # 多一次坐标变换，多一次出错机会。
    #
    # 全部可为空：没坐标的设备不该被伪造一个位置（那会让图上出现
    # "看起来很正式但其实瞎编"的点）。没坐标就进"未布点"清单，
    # 由人去补——这比编一个坐标诚实。
    pos_x = models.IntegerField("平面X(mm)", null=True, blank=True,
                                help_text="相对车间平面原点，向右为正")
    pos_y = models.IntegerField("平面Y(mm)", null=True, blank=True,
                                help_text="相对车间平面原点，向下为正")
    pos_w = models.IntegerField("占地宽(mm)", null=True, blank=True)
    pos_h = models.IntegerField("占地深(mm)", null=True, blank=True)
    # 设备朝向：0/90/180/270。无级角度对组态图没有意义，
    # 而且会让 CAD 导入时的容差判断变得麻烦（89.9° 算不算 90°？）。
    pos_rot = models.IntegerField("朝向(度)", default=0,
                                  choices=[(0, "0°"), (90, "90°"),
                                           (180, "180°"), (270, "270°")])
    # ---------- 坐标来源标记（A06） ----------
    #
    # 只加一列、不动上面任何 pos_* 列：这是一次纯加法迁移。
    #
    # 默认 "none"（未标注）而不是"猜一个 grid"：默认值必须是**诚实的**。
    # 新建机台还没有坐标，把它标成 grid 会让"来源"从一开始就是假话，
    # 而这种假话没有任何界面能发现。none 表示"我没被任何命令摆过，
    # 我也不知道这条坐标是哪来的"，正好是危险的、需要人看一眼的那些行。
    #
    # 不设 null：可空枚举会逼着每处判断都写 `if x is None or x == ...`，
    # 而 "none" 已经把"没有来源"表达完了，多一档 null 只是多一个 bug 面。
    #
    # 索引：将来"Cad 导入时找出所有非 cad/field 的机台"要按这列过滤，
    # 但当前量级（130 行）加索引收益为零，且索引会让迁移不再是"纯加列"。
    # 等这一列真被当查询条件时再加。
    pos_src = models.CharField("坐标来源", max_length=12,
                               choices=PosSource.storable(),
                               default=PosSource.NONE,
                               blank=False, null=False,
                               help_text="谁产生的这条坐标（estimated 是渲染派生值，不进库）")

    # ---------- 所在空间（三级下钻：厂区 → 楼层 → 车间） ----------
    #
    # 上面的注释说"车间之间本来就没有可比的相对位置"，那是在**只有一张平面图**
    # 的前提下成立的。要做"厂区 → 楼栋 → 楼层 → 车间"四级下钻，就必须知道
    # 每台设备最终落在厂区的哪一栋、哪一层、哪个区域——否则第一级画不出来。
    #
    # 为什么不加 building/floor 两个字段，而是挂一个 zone 外键
    # ----------------------------------------------------
    # 实测发现：**同一个 workshop 枚举值会出现在多栋楼里**
    # （8#1F 有制布，10#1F 也有制布；4#2F 和 6# 都有立体袋）。
    # 只加 building 字段能解决"在哪栋"，但解决不了"在同一栋的两个同类车间
    # 里是哪一个"；而且楼栋/楼层/车间这三级的偏移关系会散落在三张表里，
    # 每次算全局坐标都要 join 三次。
    # 挂到 SpaceZone 上，一个外键就够：zone → floor → building 是一条链，
    # 而 zone 自己带着"在本层平面里的位置和尺寸"。
    #
    # 可空是刻意的：没分配空间的设备不该被伪造一个位置，
    # 它会进"待归属"清单，由人去点。和 pos_x 可空是同一个理由。
    space_zone = models.ForeignKey("mdm.SpaceZone", on_delete=models.SET_NULL,
                                   null=True, blank=True,
                                   related_name="machines",
                                   verbose_name="所属空间区域",
                                   help_text="为空表示尚未归属到楼层/车间")

    class Meta:
        verbose_name = "机台"
        verbose_name_plural = "机台"
        ordering = ["code"]

    # ---------- 不变式 ----------
    def clean(self):
        """`estimated` 禁止落库。

        为什么估算值只能活在渲染派生层
        ----------------------------
        "按库区推算的库前工位位置"是**临时镜头**：它由库区几何现算出来，
        只为了在画面上让工位看起来有位置。一旦把这种值写进 `pos_x`，
        它就和 CAD 量出的真值长得一模一样了——都是四个整数。
        将来 WCS/实测坐标接入时，**没有人知道该删哪一条**，假值会永久
        留在主数据里，而且每次盘点坐标都会把它当真值算进去。

        所以策略是：估算值可以算、可以画、可以标 estimated 传给前端，
        但**不许进数据库**。想要一个持久的坐标，就得有真来源（cad/field）。

        注意：Django 的 `save()` **不会**自动调用 `clean()`，这是框架行为，
        不是本方法的漏洞。这里的目的是让"带校验的写入口"
        （`full_clean()` / 表单 / 将来 A05 的保存校验）在源头拦下它；
        `manage.py` 命令一律不写 estimated，DB 层兜底留给后续迁移。
        """
        from django.core.exceptions import ValidationError

        if self.pos_src == PosSource.ESTIMATED:
            raise ValidationError({
                "pos_src": "「按库区推算」只是画图时的临时估算，不能存进主数据。"
                           "请改用图纸解析(cad)、现场实测(field)，"
                           "或由命令标注 grid/sim。"
            })

    # ---------- 派生属性 ----------
    @property
    def has_position(self):
        """是否已布点。数字孪生页靠它区分"已布点"和"待补坐标"。"""
        return self.pos_x is not None and self.pos_y is not None

    @property
    def is_protected_from_sim(self):
        """这台机台的坐标**不许被示意布点（sim_machine_layout）覆盖**吗？

        为什么不能只叫"来源可信"
        ------------------------
        判据里除了权威来源，还包含"`none` 且已有坐标"——而 `none` 的意思是
        "来源不明"，恰恰是最**不可信**的那一档。名字若叫 trusted，
        读代码的人会顺着名字推理出"不可信 → 可以覆盖"，结论正好反了。
        所以名字按**用途**取：protected from sim（是否受保护），
        而不是按**来源可信度**取。

        判据一行说清
        -----------
            pos_src ∈ {cad, field}                      → 保护（图纸/实测）
            pos_src == none 且已有坐标                   → 保护（来源不明，可能被人手工动过）
            pos_src == none 且没有坐标                   → **不保护**（新机台初始态，必须能布点）
            pos_src ∈ {grid, sim}                       → 不保护（命令自己摆的，重排无害）

        ⚠ 第二、三条的区别是这张表的关键，别把它简化成"`none` 一律保护"或
        "`none` 一律不保护"：
          · 一律保护 → `sim_machine_layout` 的默认跑法（只补 pos_x 为空的）
            一台都补不上，而它会打印"布点 0 台"，看起来像"没有需要补的"——
            静默空操作，正是本项目反复在治的病；
          · 一律不保护 → "有人手工微调过、忘了标来源"的那台会被 `--all`
            静默改写成 `sim`，"来源不明"这个信息就此消失且事后查不回来。
        一句话记法：**`none` 不是"一类机台"，是"一种不知道"**——
        不知道 + 已有数据要保护，不知道 + 没有数据必须让它填。

        注意 `PosSource.trusted()` 仍然只表示"人工权威来源（cad/field）"，
        两者不是一回事：`label_pos_src` 判"要不要跳过"用的是 trusted
        （它**必须**能处理 none+有坐标的那批，否则自己把自己排除掉了），
        而布点命令的护栏用本属性。
        """
        if self.pos_src in PosSource.trusted():
            return True
        return self.pos_src == PosSource.NONE and self.pos_x is not None

    def __str__(self):
        return f"[{self.code}] {self.name}"


# ==================== 厂区空间：厂区 → 楼栋 → 楼层 → 区域 ====================
#
# 为什么单独建这一组表，而不是给 Machine 加 building/floor 两个字段
# -------------------------------------------------------------------
# 三级下钻的每一级都要**画东西**：第一级画 12 个楼栋的体块，第二级画楼层
# 剖面，第三级才画机台。也就是说，楼栋和楼层本身是**要被渲染的实体**，
# 不是机台的附属属性——附属属性存不进"这栋楼有几层、这层有几个车间"。
#
# 单位统一毫米(mm)，和 Machine.pos_* 一致。混用米和毫米是这类图纸数据
# 最常见的一类 bug：差 1000 倍，界面上看起来只是"这张图怎么特别大"。
#
# 几何为什么存 cx/cy/w/d 而不是 GeoJSON
# -------------------------------------
# 我们只需要"矩形 + 旋转角"一种形状（楼栋、楼层、车间都是矩形）。四个数字
# 能让数据库直接比较和排序；要输出 GeoJSON 时由 `geom` property 现算——
# 存法保守、出口标准，将来换 PostGIS 不用改数据。
#
# 坐标原点：厂区西南角(左下)，X 向右、Y 向上。和数据孪生画布的 Y 轴方向相反，
# 转换只在渲染层做一次（`toScreenY`），不在数据层做。


class BuildingKind(models.TextChoices):
    PRODUCTION = "production", "生产楼"
    WAREHOUSE = "warehouse", "仓库"
    ASRS = "asrs", "立体库"
    UTILITY = "utility", "动力/辅助"
    OFFICE = "office", "办公"


class ZoneKind(models.TextChoices):
    MACHINE = "machine", "生产车间"
    ASRS = "asrs", "立体库区"
    STORAGE = "storage", "平库/货架库"
    RECEIVING = "receiving", "收货/发货区"
    OFFICE = "office", "办公/工艺"
    UTILITY = "utility", "辅助"


class Building(TimestampMixin, OperatorMixin):
    """厂区里的一栋楼。

    `cx/cy` 是**楼栋中心点**，不是左上角——因为 2.5D 等轴测投影是按中心
    算四个角再投影的，用中心点能让"楼栋高度"直接加在中心上；用左上角的话
    投影完还要再推一次中心，多一次算错的机会。
    """

    code = models.CharField("楼栋编号", max_length=16, unique=True,
                            help_text="如 8#（保留 #，因为现场口头和图纸都这么叫）")
    name = models.CharField("楼栋名称", max_length=64)
    kind = models.CharField("楼栋类型", max_length=16,
                            choices=BuildingKind.choices,
                            default=BuildingKind.PRODUCTION)
    batch = models.CharField("所属批次", max_length=16, blank=True,
                             help_text="一期 / 二期")
    floor_count = models.PositiveSmallIntegerField("层数", default=1)

    # ---- 厂区平面位置（mm，原点在厂区西南角）----
    cx = models.IntegerField("中心X(mm)", default=0)
    cy = models.IntegerField("中心Y(mm)", default=0)
    width = models.IntegerField("东西宽(mm)", default=60000)
    depth = models.IntegerField("南北深(mm)", default=30000)
    rotation = models.DecimalField("旋转角(度)", max_digits=6, decimal_places=2,
                                   default=Decimal("0"),
                                   help_text="顺时针为正；正放为 0")

    props = models.JSONField("扩展属性", default=dict, blank=True,
                             help_text="连廊、门、备注等不适合建列的字段")

    def _props_error_msg(self, problems):
        return props_error_message("Building", problems, ALLOWED_BUILDING_PROP_KEYS)

    def save(self, *args, **kwargs):
        """代码路径（脚本/seed）—— 抛自定义异常，在造数阶段就炸。"""
        problems = validate_building_props(self.props)
        if problems:
            raise BuildingPropsError(self._props_error_msg(problems))
        return super().save(*args, **kwargs)

    def clean(self):
        """表单路径（admin）—— 抛 ``ValidationError`` 才能渲染成字段错。"""
        from django.core.exceptions import ValidationError

        super().clean()
        problems = validate_building_props(self.props)
        if problems:
            raise ValidationError({"props": self._props_error_msg(problems)})

    class Meta:
        verbose_name = "楼栋"
        verbose_name_plural = "楼栋"
        ordering = ["code"]

    @property
    def geom(self):
        """输出中立 GeoJSON（Polygon）。不落库，只做出入口。"""
        hw, hd = self.width / 2, self.depth / 2
        return {
            "type": "Polygon",
            "coordinates": [[
                [self.cx - hw, self.cy - hd],
                [self.cx + hw, self.cy - hd],
                [self.cx + hw, self.cy + hd],
                [self.cx - hw, self.cy + hd],
                [self.cx - hw, self.cy - hd],
            ]],
            "rotation": float(self.rotation),
        }

    def __str__(self):
        return f"{self.code} {self.name}"


class FloorLevel(models.Model):
    """楼栋里的一层。

    `level` 用 0 表示 1F（而不是 1 表示 1F）：
    楼层数会参与算术（2F 的高度 = level × 层高），从 0 起算少一次 ±1。
    """

    building = models.ForeignKey(Building, on_delete=models.CASCADE,
                                 related_name="levels", verbose_name="楼栋")
    level = models.SmallIntegerField("层号", default=0,
                                     help_text="0 = 1F，1 = 2F")
    name = models.CharField("楼层名称", max_length=32, blank=True)
    height = models.IntegerField("层高(mm)", default=8000)
    plan_image = models.CharField("平面图", max_length=255, blank=True,
                                  help_text="预留：真实楼层平面图路径；为空则用矢量绘制")
    props = models.JSONField("扩展属性", default=dict, blank=True)

    class Meta:
        verbose_name = "楼层"
        verbose_name_plural = "楼层"
        unique_together = [("building", "level")]
        ordering = ["building__code", "level"]

    def __str__(self):
        return f"{self.building.code}{self.name or f'{self.level + 1}F'}"


class PropsError(ValueError):
    """``props`` 白名单违规的**基类**（区、楼栋共用一套机制）。"""


def props_error_message(label, problems, allowed):
    """**唯一**的错误文案构造 —— 区与楼栋都调它，不各写一遍。

    两份拼接逻辑就是两份口径：半年后改一处忘一处，而"文案不一致"不报错。
    """
    detail = "；".join(f"{k}: {why}" for k, why in problems)
    return (f"{label}.props 不合规 —— {detail}。"
            f"允许的键只有 {sorted(allowed)}；"
            f"它们会进 revision 哈希，高频变动会让 ETag 全站失效"
            f"（见 mdm/site_api.py::_revision 第 6 条）")


def unknown_key_problems(props, allowed, prefix=""):
    """**唯一**的"未知键"收集 —— 键路径格式（``asrs.aisles`` 那种点号）也在这里定。"""
    return [(f"{prefix}{k}" if prefix else k, "不允许的键")
            for k in sorted(set(props or {}) - allowed)]


class SpaceZonePropsError(PropsError):
    """``SpaceZone.props`` 里出现了不该有的键。

    为什么用自定义异常而不是 ``ValidationError``：见 ``OrgUnitProtected``
    的同款理由 —— 这不是"用户填错了"，而是**配置/造数写错了**，
    必须在开发/seed 阶段就炸得响亮，而不是伪装成一条 400 校验消息。

    触发它的真实风险：``props`` 进了 ``site_tree`` 的 ``revision`` 哈希，
    往里塞高频变动的键（占用率/状态/时间戳）会让 **ETag 每次请求都变**，
    症状是"接口变慢、304 不再命中"，**不报错、极难归因**。
    """


#: ``SpaceZone.props`` 允许的键（**静态挂点映射**，不放高频变动的东西）。
ALLOWED_ZONE_PROP_KEYS = frozenset({"asrs", "wcs_library"})

#: ``asrs`` 值必须**恰好**是这几个键（多键比少键更危险：它看起来配了）。
#: 数值型参数（正整数、可选）
ASRS_INT_KEYS = frozenset({
    "aisles", "cols", "levels", "rackDepth", "aisleWidth",
    # **清单标称货位数**（不叫 `slots`）：货架A 标称 1892、几何派生 1836、规则网格 1768。
    #   1892 − 1836 = 56 → 端头位/拣选位/异常位（**点货口径，推不出来**）
    #   1836 − 1768 = 68 → 半列（0.5 × 17 × 4 × 2，有位置但不在规则网格）
    # 两笔成因不同，**不许合成一个 124** —— 合成后会让人以为它们同源。
    # ⚠ 2026-10-21 更正：上一版把 56 归因于"13.5 列/半列"，**数字对、成因错**：
    #   半列是 68，而且它已经在 1836 里了；56 是点货口径里那些推不出来的位子。
    # 叫 `slots` 会让取用者以为它"系统可算/可校验"；名字里带 nameplate 才说明角色。
    "slots_nameplate",
})

#: 文本型参数（目前只有 `note`）：给"能解释的差异"一个**跟随数据**的落点。
#: 为什么需要它："不告警"与"不记录"是两件事 —— 3.1% 的口径差不该报警，
#: 但也不能只写在聊天记录里（下一个人要重新推一遍，还容易以为自己推错了）。
#: `SpaceZone` 没有 remark 字段，`props` 又是白名单，所以只能在这里开一格。
ASRS_STR_KEYS = frozenset({"note"})

#: 允许键全集（7 个）
ASRS_PARAM_KEYS = ASRS_INT_KEYS | ASRS_STR_KEYS

#: ``wcs_library`` 的合法取值（与 ``asrs_params.js`` 的 ``kind`` 对齐）。
WCS_LIBRARY_KINDS = frozenset({"stacker", "multi", "workshop"})


def validate_zone_props(props):
    """``props`` 的校验：**键 + 值形状**。返回 ``[(key, 中文原因), ...]``（空 = 合法）。

    纯函数：不查库、不看 request。三个调用点共用这一份判据，不要各写一遍：

    | 调用点 | 挡什么 |
    |---|---|
    | ``SpaceZone.save()`` | 脚本 / seed / 命令里走 save 的路径 |
    | ``SpaceZone.clean()`` | admin 表单（ModelForm 走 ``full_clean()``） |
    | A12 硬指标 ``props 合规 N/N`` | ``.update()`` / raw SQL 这类绕过 save 的路径 |

    **为什么要校验"值"，不只是"键"**
    ---------------------------------
    前端 ``resolveAsrsParams`` 的规则是：每个键必须是 ``number && isFinite && > 0``，
    否则**静默回落共享默认值**，只在图上标一句「（示意）」——**不会告诉你哪个键错了**。
    于是"配了但没生效"看起来和"没配"一样：配的人以为配好了，图上用的还是默认值。

    ``wcs_library`` 同理：写成 ``Multi``（大小写）或中文都会静默匹配不上。
    """
    problems = []

    problems.extend(unknown_key_problems(props, ALLOWED_ZONE_PROP_KEYS))

    asrs = (props or {}).get("asrs")
    if asrs is not None:
        if not isinstance(asrs, dict):
            problems.append(("asrs", "必须是对象"))
        else:
            # **缺键是合法的**：前端 `resolveAsrsParams` 逐键回落（缺哪个用默认值
            # 并置 `assumed=true`，图上标「示意」）。仓库主管可能只知道"13 列"、
            # 不知道"巷宽 1.5m" —— 部分配置是**有意支持**的。
            # 若在这里要求"恰好 5 键"，等于把唯一合法写入路径堵死，
            # 逼所有人用 `.update()` 绕过 —— 而那正是我们要消灭的那个口。
            for k in sorted(set(asrs) - ASRS_PARAM_KEYS):
                problems.append((f"asrs.{k}", "多余参数（多键比少键更危险：看起来配了）"))
            for k in sorted(ASRS_INT_KEYS & set(asrs)):
                v = asrs[k]
                # bool 是 int 的子类，必须单独挡：True 会被当成 1
                if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                    problems.append((f"asrs.{k}", "必须是正整数"))
            for k in sorted(ASRS_STR_KEYS & set(asrs)):
                v = asrs[k]
                # `note` 只校验类型与长度：不校验数值、不参与计算
                if not isinstance(v, str):
                    problems.append((f"asrs.{k}", "必须是字符串"))
                elif len(v) > 200:
                    problems.append((f"asrs.{k}", "长度不得超过 200"))

    lib = (props or {}).get("wcs_library")
    if lib is not None:
        if lib not in WCS_LIBRARY_KINDS:
            problems.append(("wcs_library",
                             f"必须是 {'/'.join(sorted(WCS_LIBRARY_KINDS))} 之一"))

    return problems


#: ``SpaceZone.props`` 允许的键（**静态挂点映射**，不放高频变动的东西）。
ALLOWED_ZONE_PROP_KEYS = frozenset({"asrs", "wcs_library"})


def illegal_prop_keys(props):
    """``props`` 里的**非法键**集合（纯函数：不查库、不看 request）。

    三个调用点共用这一份判据，**不要各写一遍**：

    | 调用点 | 挡什么 |
    |---|---|
    | ``SpaceZone.save()`` | 脚本/命令里走 save 的路径 |
    | ``SpaceZone.clean()`` | admin 表单（ModelForm 走 full_clean，save 挡不到校验阶段） |
    | A12 硬指标 `props 键集合规 N/N` | **`.update()` / raw SQL 这类绕过 save 的路径**（只能事后发现，但没有它就永远发现不了） |

    为什么高危：``props`` 进了 ``site_tree`` 的 ``revision`` 哈希，
    高频变动的键会让 ETag 每次请求都变 —— 症状是"接口变慢、304 不再命中"，
    **不报错、极难归因**。
    """
    return set(props or {}) - ALLOWED_ZONE_PROP_KEYS


#: ``Building.props`` 允许的键（连廊关系，同样是**静态**信息）。
ALLOWED_BUILDING_PROP_KEYS = frozenset({"linked_to", "link_kind"})


def validate_building_props(props):
    """``Building.props`` 的校验：返回 ``[(key, 中文原因), ...]``（空 = 合规）。

    **这是"同一套机制的第二份使用"，不是第二份实现**：

    * 键路径格式与未知键收集 → ``unknown_key_problems()``
    * 错误文案构造 → ``props_error_message()``
    * 返回形状 → ``[(key, 原因)]``（与 ``validate_zone_props`` 一致）

    为什么楼栋也要设防：``props`` 同样进 ``site_tree`` 的 ``revision`` 哈希，
    写进高频变动的键会造成同样的 ETag 全量失效（症状：接口变慢、304 不命中、
    **不报错、极难归因**）。今天写入方只有 ``seed_site`` 一处、4 栋全合法，
    但"现在没人写错"不是"不会有人写错"。

    **历史注记**：本白名单是后补的（曾经无白名单，因为那时写入方只有 ``seed_site``）。
    加它是因为 ``.update()`` 能绕过任何应用层校验 —— 与其相信"只有一处在写"，
    不如让 `save()`/`clean()` 两条路径都拒。
    """
    return unknown_key_problems(props, ALLOWED_BUILDING_PROP_KEYS)


class BuildingPropsError(PropsError):
    """``Building.props`` 里出现了不该有的键（与 ``SpaceZonePropsError`` 同一机制）。"""


class SpaceZone(models.Model):
    """楼层里的一个区域：车间 / 库区 / 收货区 / 办公。

    这是三级下钻的**第三级入口**，也是机台挂靠的地方。

    `kind` 决定第三级画什么：
      machine  → 机位图（现有实现，坐标来自 Machine.pos_*）
      asrs     → 货架排 + 巷道 + 堆垛机/四向车位置
      storage  → 库位网格 + 占用率
      receiving/office/utility → 简版：区域轮廓 + 说明

    也就是说"点进车间看到什么"由数据决定，不由代码里写死 if 判断——
    将来加一个"实验室"，只要在库里加一行 kind=office 就行。
    """

    floor = models.ForeignKey(FloorLevel, on_delete=models.CASCADE,
                              related_name="zones", verbose_name="楼层")
    code = models.CharField("区域编码", max_length=32)
    name = models.CharField("区域名称", max_length=64)
    kind = models.CharField("区域类型", max_length=16,
                            choices=ZoneKind.choices,
                            default=ZoneKind.MACHINE)
    workshop = models.CharField("对应车间", max_length=32,
                                choices=Workshop.choices, blank=True,
                                help_text="机台通过 workshop 与本区域关联；库区留空")

    # ---- 在本层平面里的位置（mm，原点在本层左上角）----
    ox = models.IntegerField("X偏移(mm)", default=0)
    oy = models.IntegerField("Y偏移(mm)", default=0)
    w = models.IntegerField("宽(mm)", default=40000)
    h = models.IntegerField("深(mm)", default=30000)

    #: ``props`` 里**只允许放静态挂点映射**。
    #:
    #: 为什么这是一道硬约束而不是注释：``props`` 进了 ``_revision`` 的哈希
    #: （见 ``mdm/site_api.py::_revision`` 第 6 条），**任何高频变动的键**
    #: （占用率、状态、时间戳）都会让 ETag 每次请求都变 → 缓存全站失效。
    #: 而它的症状是"接口变慢、304 不再命中"，**不报错、极难归因**。
    #: 所以把它做成 ``save()`` 的白名单校验，而不是靠下一个人记得。
    #: 兼容旧引用；真源是模块级 ``ALLOWED_ZONE_PROP_KEYS``。
    ALLOWED_PROP_KEYS = ALLOWED_ZONE_PROP_KEYS

    props = models.JSONField("扩展属性", default=dict, blank=True)

    def _props_error_msg(self, problems):
        return props_error_message("SpaceZone", problems, ALLOWED_ZONE_PROP_KEYS)

    def save(self, *args, **kwargs):
        """代码路径（脚本/命令/seed）走这里 —— 抛**自定义异常**（配置错误，要炸得响亮）。"""
        problems = validate_zone_props(self.props)
        if problems:
            raise SpaceZonePropsError(self._props_error_msg(problems))
        return super().save(*args, **kwargs)

    def clean(self):
        """表单路径（admin / ModelForm）走这里 —— 抛 ``ValidationError`` 才渲染成字段错。

        两类异常**是有意的**：``save()`` 是配置错误（500 也行，必须在造数阶段炸），
        ``clean()`` 是表单输入（要回到表单上给人看）。判据同一份（``illegal_prop_keys``）。
        """
        from django.core.exceptions import ValidationError

        super().clean()
        problems = validate_zone_props(self.props)
        if problems:
            raise ValidationError({"props": self._props_error_msg(problems)})

    class Meta:
        verbose_name = "空间区域"
        verbose_name_plural = "空间区域"
        unique_together = [("floor", "code")]
        ordering = ["floor__building__code", "floor__level", "ox"]

    def __str__(self):
        return f"{self.floor.building.code}{self.floor.level + 1}F · {self.name}"


# ==================== 组织架构 ====================
#
# 为什么放 mdm（主数据）而不是新建 app
# --------------------------------
# 组织架构是"谁在哪个部门、这个部门对应哪个车间"，属于**被所有人引用的基础数据**，
# 和产品、机台同级。新建一个 app 只会多一层 import 和一个空的 migrations 目录，
# 而它引用的东西（Workshop 枚举、User）都在 mdm/common 这边 —— 架构越简单越好。


class OrgKind(models.TextChoices):
    """组织层级。**固定 4 层**，不做任意层级。

    为什么不做任意层级：本项目的授权（UserWorkshop）和看板都按"车间"聚合，
    层级一旦自由组合，就会出现"部门下面挂车间、车间下面挂部门"这种
    谁也不知道该按哪个粒度统计的树。固定 4 层让"查哪个节点"没有歧义。
    """

    GROUP = "group", "集团"
    #: 工厂（Plant）—— **独立核算**的生产单位（用户 2026-11-24 确认：11 个工厂
    #: 各自独立核算）。显示名 2026-11-24 从「厂区」改为「工厂」：
    #: "厂区"是地理范围，"独立核算的工厂"才是 SAP 的 Plant 语义，且现场就把这 11 个
    #: 叫"工厂/基地"。
    #:
    #: 枚举值仍是 ``site``**不迁移**：`site` 在孪生场地树（`Building` 的上级、
    #: 坐标原点所在的物理范围）里另有含义，改值会撞上那条线；而改值对业务零收益。
    #: 判据：**组织树的 site = 工厂（核算单位）；孪生的"厂区" = 物理空间范围。**
    SITE = "site", "工厂"
    DEPT = "dept", "部门"
    TEAM = "team", "科室/车间"


class OrgUnitProtected(Exception):
    """组织单元被引用、不能删除。

    为什么用自定义异常而不是直接 `raise ValidationError`：
    模型层不该 import DRF（那是 API 层的事），而 Django 的 ValidationError
    在 DRF 里**不会被自动转成 400**（DRF 只处理它自己那套异常）——
    那样用户会看到 500，而真实原因是"这个部门下面还有人"，完全能自己处理。
    """


# 每一层允许的父层。写成表而不是 if 链：新增层级时"能挂在哪"会立刻成为
# 一个必须回答的问题，而不是默认落到"什么都能挂"。
_PARENT_KIND = {
    OrgKind.SITE: OrgKind.GROUP,
    OrgKind.DEPT: OrgKind.SITE,
    OrgKind.TEAM: OrgKind.DEPT,
}

_PARENT_KIND_LABEL = {
    OrgKind.SITE: "集团",
    # 工厂（Plant）的上级是集团；这里给报错文案用，随 2026-11-24 改名同步
    OrgKind.DEPT: "工厂",
    OrgKind.TEAM: "部门",
}


class OrgUnit(TimestampMixin, OperatorMixin):
    """组织单元（集团 / 工厂 / 部门 / 科室-车间）。

    四条不变式在 `clean()` 里校验（API 写入时由序列化器调用）：
      1. 层级匹配：集团无父；工厂挂集团；部门挂工厂；科室/车间挂部门
      2. 车间码唯一且只能出现在 `kind=team` 上
      3. 不许自引用父节点，也不许把父设成自己的后代（环）
      4. 有子节点 / 岗位 / 员工时不许删除

    ⚠ 本表 `kind=site` 的语义是**工厂（Plant，独立核算单位）**，不是地理"厂区"。
    地理范围的"厂区"在 `Building`/`FloorLevel`/`SpaceZone` 那套孪生空间树里，
    两者不能互相代入（2026-11-24 改名时专门区分）。
    """

    code = models.CharField("组织编码", max_length=32, unique=True,
                            help_text="如 G-XM / S-HZW / D-HR / T-FABRIC")
    name = models.CharField("组织名称", max_length=64)
    kind = models.CharField("层级", max_length=16, choices=OrgKind.choices)
    parent = models.ForeignKey("self", verbose_name="上级", null=True, blank=True,
                               on_delete=models.PROTECT, related_name="children")
    # 只有"科室/车间"这一层才有车间码。为什么不放在 Position/Employee 上：
    # 车间是**组织属性**（这个部门对应哪条产线），不是某个人的属性 ——
    # 放在人身上就会出现"同一个车间两个人填了不同的码"。
    workshop = models.CharField(
        "对应车间", max_length=32, blank=True, choices=Workshop.choices,
        help_text="仅 kind=team 的车间节点填写；一个车间码只能被一个组织单元占用")
    leader = models.CharField("负责人", max_length=64, blank=True,
                              help_text="暂存姓名，不建人员外键（避免与 Employee 循环依赖）")
    sort = models.IntegerField("排序", default=0)
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        verbose_name = "组织单元"
        verbose_name_plural = "组织单元"
        ordering = ["sort", "code"]

    def __str__(self):
        return f"{self.name}（{self.get_kind_display()}）"

    # ---------- 不变式 ----------
    def clean(self):
        from django.core.exceptions import ValidationError

        errors = {}
        # ① 层级匹配
        expected_parent = _PARENT_KIND.get(self.kind)
        if self.kind == OrgKind.GROUP:
            if self.parent_id is not None:
                errors["parent"] = "集团是最顶层，不能再挂上级"
        elif expected_parent:
            if self.parent_id is None:
                errors["parent"] = (
                    f"{OrgKind(self.kind).label}必须挂在"
                    f"{_PARENT_KIND_LABEL[self.kind]}下面，不能悬空")
            elif self.parent.kind != expected_parent:
                errors["parent"] = (
                    f"{OrgKind(self.kind).label}必须挂在"
                    f"{_PARENT_KIND_LABEL[self.kind]}下面，"
                    f"不能直接挂在{self.parent.get_kind_display()}下")

        # ② 车间码：只有 team 能填，且全表唯一
        if self.workshop:
            if self.kind != OrgKind.TEAM:
                errors["workshop"] = "只有「科室/车间」这一层能填车间码"
            else:
                same = OrgUnit.objects.filter(workshop=self.workshop)
                if self.pk:
                    same = same.exclude(pk=self.pk)
                occupied = same.first()
                if occupied is not None:
                    errors["workshop"] = (
                        f"车间「{self.get_workshop_display()}」已经被"
                        f"「{occupied.name}」占用，一个车间只能挂一个组织单元")
        elif self.kind == OrgKind.TEAM:
            # 车间节点必须填：授权映射（UserWorkshop）靠它对齐
            errors["workshop"] = "车间节点必须选择对应车间（授权映射要用）"

        # ③ 自引用 / 环
        if self.pk and self.parent_id == self.pk:
            errors["parent"] = "上级不能选自己"
        node = self.parent
        seen = set()
        while node is not None:
            if node.pk in seen:      # 数据已经成环（历史脏数据），别死循环
                break
            seen.add(node.pk)
            if self.pk and node.pk == self.pk:
                errors["parent"] = "上级不能选自己的下级（会形成环）"
                break
            node = node.parent

        if errors:
            raise ValidationError(errors)

    # ---------- 删除保护 ----------
    def delete(self, *args, **kwargs):
        """有下级 / 岗位 / 员工时不许删，且告诉用户**去哪儿处理**。

        为什么不用 CASCADE：级联删会把"人手和岗位"一起抹掉，而组织调整
        通常是"人还在、部门撤了"——需要先把人挪走，这是业务动作，不能由删除代劳。
        """
        blockers = []
        children = self.children.count()
        if children:
            blockers.append(f"{children} 个下级组织（先在下级节点上改「上级」把它移走）")
        positions = self.positions.count()
        if positions:
            blockers.append(f"{positions} 个岗位（先在岗位列表里改归属或停用）")
        employees = self.employees.count()
        if employees:
            blockers.append(f"{employees} 名员工（先把员工调到他部门）")
        if blockers:
            raise OrgUnitProtected(
                f"「{self.name}」不能删除，因为下面还有：" + "；".join(blockers))
        return super().delete(*args, **kwargs)


class OrgUnitManager(TimestampMixin, OperatorMixin):
    """组织单元负责人（2026-11-12）。

    ## 为什么是一张表，而不是 `OrgUnit` 上的一个字段

    `OrgUnit.leader` 是 `CharField`（人名文本），**全仓 0 次引用** ——
    它答不了"这个部门的单子该派给哪个账号"，也表达不了"一个人管两个部门"。
    用户要的正是后者：「把这个账号调整为研发部负责人，研发部的流程就走他；
    再调整为产品部负责人，产品部的流程也走他」。

    一张关系表同时解决两件事：
      · 一个人管 N 个部门 → N 条记录（`user` 反查 `managed_org_units`）
      · 一个部门有正/副 → 多条记录，`is_primary` 标出第一顺位

    ## 为什么 FK 到 `auth.User` 而不是 `Employee`

    `Employee` 与 `User` 是可为空的 OneToOne（实测 36 个员工只有 5 个有账号）。
    审批要的是**能登录的账号**；挂到 Employee 上每次都得 `employee.user` 再判空，
    而空值恰恰是最常见的情况。

    ## 为什么 `leader` 文本字段不删

    它可能在报表/纸质流程里被人当"部门负责人"读。删字段要迁移，而它的存在
    成本为零。**但必须在文档里说清：`leader` 不参与任何判断**，
    真正的负责人看这张表 —— 否则下一个人会去改那个 CharField，然后纳闷为什么没生效。
    """

    org_unit = models.ForeignKey(OrgUnit, verbose_name="组织单元",
                                 on_delete=models.CASCADE, related_name="managers")
    user = models.ForeignKey("auth.User", verbose_name="负责人账号",
                             on_delete=models.CASCADE,
                             related_name="managed_org_units")
    # 同一部门可以有多人（正/副）。前端按这个排序，路由取第一个。
    is_primary = models.BooleanField("主负责人", default=False)
    note = models.CharField("说明", max_length=100, blank=True, default="")

    class Meta:
        verbose_name = "组织负责人"
        verbose_name_plural = "组织负责人"
        unique_together = [("org_unit", "user")]
        ordering = ["org_unit", "-is_primary", "id"]

    def __str__(self):
        return f"{self.org_unit.name} → {self.user.get_username()}"

    def save(self, *args, **kwargs):
        """一个部门只留一个主负责人。

        为什么用 save() 而不是数据库约束：条件唯一约束
        （`UniqueConstraint(condition=Q(is_primary=True))`）在 SQLite 上要建
        partial index，迁移到别的库还得再来一遍；而这里的"只能一个"是**业务约定**
        不是数据完整性 —— 出现两个主的后果是"路由按 id 取第一个"，不会脏数据。
        用 save() 保证写入路径一致，比加约束更好维护。
        """
        super().save(*args, **kwargs)
        if self.is_primary:
            (OrgUnitManager.objects
             .filter(org_unit_id=self.org_unit_id, is_primary=True)
             .exclude(pk=self.pk)
             .update(is_primary=False))


class Position(TimestampMixin, OperatorMixin):
    """岗位（部门下的职位）。"""

    org_unit = models.ForeignKey(OrgUnit, verbose_name="所属组织", on_delete=models.PROTECT,
                                 related_name="positions")
    name = models.CharField("岗位名称", max_length=64,
                            help_text="用行业真实叫法：车间主任 / 工艺工程师 / PMC 计划员")
    code = models.CharField("岗位编码", max_length=32, blank=True)
    headcount = models.IntegerField("编制人数", default=0,
                                    help_text="0 表示未设编制（不是「没人」）")
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        verbose_name = "岗位"
        verbose_name_plural = "岗位"
        ordering = ["org_unit__sort", "org_unit__code", "name"]
        # 同一部门下不允许两个同名岗位：否则"该部门有几个工艺工程师"
        # 会变成两道一样的行，统计时被算成两个岗位。
        unique_together = [("org_unit", "name")]

    def __str__(self):
        return f"{self.org_unit.name} / {self.name}"


class Employee(TimestampMixin, OperatorMixin):
    """员工。

    ⚠ 数据范围（2026-11-13 用户裁定：调岗要真的影响可见范围）
    ------------------------------------------------
    本表**参与**车间数据范围派生，唯一判据在 `common/workshop_scope.py`：

      1. `UserWorkshop` 有该账号的显式授权行 → **特批例外优先**，
         调岗不会把它抹掉（现场确实存在"特批能看别的车间"）；
      2. 没有显式授权行 → 可见车间由 `Employee.org_unit` 派生：
         team 节点用它自己的车间码，dept 及以上收集子树下所有 team；
      3. 管理层角色（`workshops=None`）与超管不受组织影响，仍为"不限"。

    历史上这里写的是"改部门不改权限，授权必须显式授予"——那是改动前的
    口径。现在改成"显式授权是例外、组织是默认"，判据是**纯函数**、
    不存派生结果，所以组织一改、下一个请求就生效，没有缓存失效问题。

    排障时先看 `common.workshop_scope.scope_source(user)`：
    `explicit` / `org` / `role_unrestricted` / `none` 分别告诉你是哪一层
    在起作用。现场要整体回滚，把 settings 的
    `ORG_SCOPE_DERIVATION_ENABLED` 设为 False。
    """

    employee_no = models.CharField("工号", max_length=32, unique=True)
    name = models.CharField("姓名", max_length=64)
    org_unit = models.ForeignKey(OrgUnit, verbose_name="所属组织", on_delete=models.PROTECT,
                                 related_name="employees")
    position = models.ForeignKey(Position, verbose_name="岗位", null=True, blank=True,
                                 on_delete=models.PROTECT, related_name="employees")
    phone = models.CharField("电话", max_length=32, blank=True)
    email = models.CharField("邮箱", max_length=128, blank=True)
    hire_date = models.DateField("入职日期", null=True, blank=True)
    is_active = models.BooleanField("在职", default=True)
    # 可选：有账号的人才能操作系统；没有账号的人只是通讯录里的记录
    user = models.OneToOneField("auth.User", verbose_name="登录账号", null=True, blank=True,
                                on_delete=models.SET_NULL, related_name="employee")

    class Meta:
        verbose_name = "员工"
        verbose_name_plural = "员工"
        ordering = ["employee_no"]

    def __str__(self):
        return f"{self.employee_no} {self.name}"


class ProcessStepChange(TimestampMixin):
    """工序关键字段的变更日志（2026-10-19，用户要求"配置开放但留痕"）。

    为什么需要它
    ------------
    「执行车间」这类字段原本只能由开发改数据。用户要求自己改 ——
    但这类改动**会改变排产的可行域**（排产按工序车间的可用机台取候选），
    改错了不会报错，只会表现成"这张单排不出来"或"排到了别的车间"。
    所以配置开放必须配一条可追溯的记录：谁、什么时候、把哪道工序的
    哪个字段从什么改成了什么。

    为什么快照存路线编码与工序名
    ----------------------------
    step 是 SET_NULL：工序被删掉后这条日志还要能读（"上次谁把这个工序删了"）。
    只留一个 FK 的话，删完就只剩一串 id，日志等于失效。

    为什么只记关键字段（WATCH_FIELDS）
    ----------------------------------
    全字段记会把备注这类"天天改、改了不影响任何计算"的字段也写进来，
    日志被噪音填满 = 没人看 = 等于没记。只记会改变业务结论的那几个。
    """

    step = models.ForeignKey(ProcessStep, null=True, blank=True,
                             on_delete=models.SET_NULL,
                             verbose_name="工序", related_name="changes")
    route_code = models.CharField("路线编码", max_length=64, blank=True)
    step_name = models.CharField("工序名称", max_length=128, blank=True)
    step_seq = models.IntegerField("工序序号", null=True, blank=True)
    field = models.CharField("字段", max_length=32)
    field_label = models.CharField("字段名", max_length=32, blank=True)
    old_value = models.CharField("改前", max_length=255, blank=True)
    new_value = models.CharField("改后", max_length=255, blank=True)
    operator = models.CharField("操作人", max_length=64, blank=True)

    class Meta:
        verbose_name = "工序变更日志"
        verbose_name_plural = "工序变更日志"
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["step", "-created_at"])]

    def __str__(self):
        return (f"{self.step_name or self.step_id} {self.field_label or self.field}"
                f" {self.old_value}→{self.new_value}")


class WorkCalendar(TimestampMixin, OperatorMixin):
    """工作日历 —— **只存例外**，不存常规工作日。

    为什么只存例外（这个设计决定了它能不能落地维护）：
    一年 365 天，如果每天都建一行，"正常上班"这一行 350 天都不变，
    但每次放假调休都要改一大片；现场没人愿意维护，于是日历半年后就过期，
    而**过期的日历比没有日历更危险** —— 它会给出一个看起来精确的产能数。

    所以：
      · 默认规则放在 `settings.WORK_CALENDAR`（两班 8 小时、周六日休息）；
      · 这张表只记**与默认不同的日子**：停产（shifts=0）、加班（shifts=3）、
        半天（hours_per_shift=4）、调休上班（周末但 shifts>0）。
    取某一天的可用工时统一走 `mdm/workcal.py`，不要在这里自己算。

    ⚠ 文件名叫 workcal 而不是 calendar：`calendar` 是 Python 标准库模块名，
      同目录下有同名文件会把标准库遮住（历史项目踩过这个坑，报错信息极具误导性）。
    """

    date = models.DateField("日期", unique=True)
    shifts = models.PositiveSmallIntegerField(
        "班次数", default=0,
        help_text="0 = 停产/停机；填 2 表示按两班生产。周末调休上班也用它表达。")
    hours_per_shift = models.DecimalField(
        "每班工时", max_digits=4, decimal_places=1, default=8)
    note = models.CharField("说明", max_length=64, blank=True,
                            help_text="例如：国庆停产 / 周六加班 / 设备大修")

    class Meta:
        verbose_name = "工作日历（例外）"
        verbose_name_plural = "工作日历（例外）"
        ordering = ["date"]

    def __str__(self):
        return f"{self.date} {self.shifts}班×{self.hours_per_shift}h {self.note}".strip()

    @property
    def available_hours(self):
        """当天可用工时 = 班次 × 每班工时。0 表示停产。"""
        return float(self.shifts) * float(self.hours_per_shift)


class WorkshopMachineType(TimestampMixin, OperatorMixin):
    """车间可用机型（**配置**，不是从台账猜）。

    为什么需要它：排产候选池原来按"车间众数机型"过滤 —— 也就是**从数据猜**。
    猜法在两种情况下必错：
      · 车间有两种机型各占一半（并列）→ 谁是主体没有定义，按码点裁决；
      · 台账里有台机机型填错/为空 → 众数被一个错误值带偏。
    而"这个车间能做哪些机型"是**业务事实**，应该由人配置，不该由统计推断。

    语义：
      · 本表某车间**有行** → 该车间的可用机型 = 这些行；台账里不在表内的机型
        视为**台账与配置不一致**（值得清理，但不是代码能替人决定的）；
      · 某车间**没有行** → 未配置，排产回退到"众数机型"并如实标注 `filter_source=majority`。
    空集合与未配置必须区分：空集合 = "一台都不许用"（会把池子清空），
    未配置 = "还没定，先按老办法"。所以不要在未配置时写空行。
    """

    workshop = models.CharField("车间", max_length=32, choices=Workshop.choices)
    machine_type = models.CharField("机型", max_length=32,
                                    help_text="与 Machine.machine_type 同一套写法")
    note = models.CharField("说明", max_length=128, blank=True)

    class Meta:
        verbose_name = "车间可用机型"
        verbose_name_plural = "车间可用机型"
        unique_together = [("workshop", "machine_type")]
        ordering = ["workshop", "machine_type"]

    def __str__(self):
        return f"{self.workshop} / {self.machine_type}"


class ProductRevision(TimestampMixin, OperatorMixin):
    """产品工程版本；沿用物料档案身份，不复制物料主档。"""

    product = models.ForeignKey(Product, on_delete=models.PROTECT,
                                related_name="revisions", verbose_name="生产物料")
    version = models.CharField("版本", max_length=32)
    specification = models.TextField("版本要求", blank=True)
    remark = models.CharField("说明", max_length=256, blank=True)

    class Meta:
        verbose_name = "产品版本"
        verbose_name_plural = "产品版本"
        ordering = ["product__code", "version"]
        constraints = [models.UniqueConstraint(fields=["product", "version"],
                                               name="uniq_product_revision")]

    def __str__(self):
        return f"{self.product.code} / {self.version}"

    def save(self, *args, **kwargs):
        if self.pk and self.production_plans.filter(state="confirmed").exists():
            old = type(self).objects.get(pk=self.pk)
            if any(getattr(old, field) != getattr(self, field) for field in
                   ("product_id", "version", "specification", "remark")):
                from django.core.exceptions import ValidationError
                raise ValidationError("该版本已用于确认的生产方案，请新建版本后修改。")
        return super().save(*args, **kwargs)


class ProductionPlan(TimestampMixin, OperatorMixin):
    """产品版本的一套 BOM 与工艺路线组合，暂不自动投入生产。"""

    revision = models.ForeignKey(ProductRevision, on_delete=models.PROTECT,
                                 related_name="production_plans", verbose_name="产品版本")
    code = models.CharField("方案编码", max_length=64, unique=True)
    name = models.CharField("方案名称", max_length=128)
    bom = models.ForeignKey(BomHeader, on_delete=models.PROTECT,
                            related_name="production_plans", verbose_name="BOM 版本")
    route = models.ForeignKey(ProcessRoute, on_delete=models.PROTECT,
                              related_name="production_plans", verbose_name="工艺路线版本")
    #: 工厂（Plant）—— 这套 BOM+路线在哪个**独立核算的工厂**投产。
    #
    # 2026-11-24 用户确认："11 个基地 = 11 个独立核算的工厂"，并要求统一叫
    # **行业标准术语「工厂（Plant）」**，不再叫"基地/厂区"。
    #
    # 为什么复用 `OrgUnit(kind='site')` 而不新建 Plant 表：
    #   系统里已经有集团 → 工厂 → 部门 → 车间的组织树（`OrgUnit.kind` 有
    #   `group/site/dept/team`），这一层就是独立核算单位。再建一张 Plant 表 =
    #   同一概念两个身份（本项目的"双身份"老问题），而且组织树里已有的
    #   负责人/可见范围/汇报线全部要重做一遍。
    #
    # 为什么挂在"生产方案"上、而不是 BomHeader / ProcessRoute：
    #   同一产品的 BOM 与路线分属"定义层"，可以跨工厂共用；**这套组合
    #   在哪个工厂投产**才是生产方案要回答的（SAP 的 production version
    #   也是按 plant 限定的）。给 BOM/路线本身加 plant 会让所有现存数据都要
    #   回填、查询处处带 plant 过滤，成本高而收益只是"更纯"。
    #
    # 可空：现有方案与单工厂场景不填（空 = 不限工厂/未标注），不强制回填。
    plant = models.ForeignKey(
        "OrgUnit", null=True, blank=True, on_delete=models.PROTECT,
        related_name="production_plans", verbose_name="工厂",
        limit_choices_to={"kind": "site"},
        help_text="这套 BOM+路线在哪个工厂投产；留空表示未标注（不限工厂）")
    remark = models.CharField("说明", max_length=256, blank=True)
    state = models.CharField("状态", max_length=16, choices=[("draft", "草稿"), ("confirmed", "已确认")], default="draft")
    confirmed_at = models.DateTimeField("确认时间", null=True, blank=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+", verbose_name="确认人")
    bom_fingerprint = models.CharField("BOM 指纹", max_length=64, blank=True)
    route_fingerprint = models.CharField("路线指纹", max_length=64, blank=True)
    revision_fingerprint = models.CharField("版本指纹", max_length=64, blank=True)

    class Meta:
        verbose_name = "生产方案"
        verbose_name_plural = "生产方案"
        ordering = ["code"]

    def clean(self):
        from django.core.exceptions import ValidationError

        super().clean()
        if not self.revision_id:
            return
        product_id = self.revision.product_id
        errors = {}
        if self.bom_id and self.bom.product_id != product_id:
            errors["bom"] = "BOM 必须属于产品版本对应的物料。"
        if self.route_id and self.route.product_id != product_id:
            errors["route"] = "工艺路线必须属于产品版本对应的物料。"
        # 工厂必须是 kind=site（独立核算单位），不能误选部门/车间 ——
        # limit_choices_to 只管 admin 下拉，接口/脚本不经过它，这里兜底。
        if self.plant_id and self.plant.kind != "site":
            errors["plant"] = "工厂必须是「工厂」层级（kind=site）的节点，不能选部门或车间。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            old = type(self).objects.get(pk=self.pk)
            if old.state == "confirmed" and any(getattr(old, field) != getattr(self, field) for field in
                    ("revision_id", "code", "name", "bom_id", "route_id", "plant_id", "remark", "state",
                     "confirmed_at", "confirmed_by_id", "bom_fingerprint", "route_fingerprint", "revision_fingerprint")):
                from django.core.exceptions import ValidationError
                raise ValidationError("已确认的生产方案不能直接修改，请新建方案。")
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.code} - {self.name}"


class ProductionPlanBom(models.Model):
    """One confirmed BOM selection per material, including intermediate products."""

    plan = models.ForeignKey(ProductionPlan, on_delete=models.CASCADE, related_name="bom_selections")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="plan_bom_selections")
    bom = models.ForeignKey(BomHeader, on_delete=models.PROTECT, related_name="plan_bom_selections")
    fingerprint = models.CharField(max_length=64)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["plan", "product"], name="uniq_plan_bom_per_material")]


# ==================== 物料批次（ISA-95 MaterialLot，2026-11-18）====================

class LotStatus(models.TextChoices):
    """批次状态 —— 照 ISA-95 MaterialLot.Status 的语义收敛成 6 态。

    为什么不用「合格/不合格」两态：来料要经过"收货待检→合格放行"，
    这两步之间物料在库里但从合规上不可用。两态模型会把待检料当可用料，
    食品接触包装（GB 4806）审计时这就是个漏洞。
    """
    RECEIVED = "received", "收货"
    QUARANTINE = "quarantine", "待检"
    RELEASED = "released", "放行"
    CONSUMED = "consumed", "已耗用"
    EXPIRED = "expired", "已过期"
    REJECTED = "rejected", "拒收"


class MaterialLot(TimestampMixin, OperatorMixin):
    """物料批次（ISA-95 / IEC 62264 Part 2 §5.4 的 MaterialLot）。

    ## 为什么需要它（2026-11-18 ISA-95 评估的 P0-1）
    在此之前，批次只是 `wms.Inventory.batch_no` 一个字符串 —— 它能回答
    "这一行库存是哪个批次"，但答不出 ISA-95 要求批次承载的四件事：
      **哪家供应商 / 什么时候生产 / 什么时候过期 / COA 合不合格**。
    食品接触包装要做批次追溯（GB 4806 系列），这四问答不出就是合规缺口。

    ## 为什么 material_code 是字符串，不做外键
    与 `ProductType` 的既有约定一致：`raw` / `packaging` 的**身份仍是
    material_code 字符串**，`Product` 只提供"可维护的名字/单位"。
    这里若改成外键，同一批料会立刻有两个身份（FK 身份 + 库存里的字符串身份），
    正是契约 §9 R1 要消灭的东西。挂在 `Product` 上的是**档案**，不是身份。

    ## 为什么带 category
    用户要求"胶水只是物料之一，功能要支持其它物料的供应链监控"。
    有了 category，`aux.*` 指标可以按分类聚合（胶粘剂/油墨/薄膜/包材），
    不必为每种物料各建一套表。取值与 `Product.category` 同源（字典）。
    """

    lot_no = models.CharField("批次号", max_length=64, unique=True)
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    category = models.CharField("物料分类", max_length=32, blank=True, db_index=True,
                                help_text="胶粘剂 / 油墨 / 薄膜 / 包材 …（与物料信息同源）")
    supplier_code = models.CharField("供应商编码", max_length=64, blank=True)
    supplier_name = models.CharField("供应商名称", max_length=128, blank=True)
    produced_at = models.DateField("生产日期", null=True, blank=True)
    expiry_at = models.DateField("有效期至", null=True, blank=True, db_index=True)
    coa_no = models.CharField("COA 编号", max_length=64, blank=True)
    coa_ok = models.BooleanField("COA 合格", default=False)
    status = models.CharField("状态", max_length=16, choices=LotStatus.choices,
                              default=LotStatus.RECEIVED, db_index=True)
    qty = models.DecimalField("数量", max_digits=12, decimal_places=2, default=0)
    unit = models.CharField("单位", max_length=16, default="kg")

    # ---------- 批次级浮动换算（2026-11-26，用户"每卷都要称重"）----------
    #: 这个批次在**替代单位**下的数量（如 1 卷）；空 = 只有基本单位口径。
    #:
    # # 解决什么（catch weight / variable UoM）
    #
    # 物料级的 `MaterialUom.factor` 是**固定**换算率（1 卷=1000 米）。但原纸/膜卷
    # 每卷重量不同，用户明确"每卷都要称重" —— 固定换算率在这里是错的：
    # 按 1000 记会让账面的米数与实称严重不符，越积越偏。
    #
    # 所以真实重量记在**批次**上：`qty`（基本单位，实称）+ `uom_qty`（卷数）。
    # 一车卷料就是 N 个批次（每卷一个 lot），每卷各自记自己的实重。
    # `actual_factor` 由此反算，任何需要"这一卷多少米"的地方都用它，而不是主数据的 factor。
    #
    # 为什么不做"库存同时记两个数"（SAP dual UoM）：两个数会漂移，对账翻倍。
    # `Inventory` 仍只存基本单位，替代单位在批次上有依据、可反查。
    uom_qty = models.DecimalField(
        "替代单位数量", max_digits=12, decimal_places=3, null=True, blank=True,
        help_text="本批次对应几个替代单位（如 1 卷）；留空=只有基本单位口径")
    uom_unit = models.CharField(
        "替代单位", max_length=16, blank=True,
        help_text="与 uom_qty 配对，如 roll")

    remark = models.TextField("备注", blank=True)

    @property
    def actual_factor(self):
        """本批次的**实际换算率** = 基本单位数量 ÷ 替代单位数量。

        这就是"每卷称重"的落点：1 卷 287.5 kg 的批次返回 287.5，
        而主数据里的 1000 只是**计划/默认**值。两者不同是正常的，
        不是数据错 —— 因为卷重本来就不一样。
        """
        if not self.uom_qty or not self.uom_unit:
            return None
        try:
            return self.qty / self.uom_qty
        except Exception:
            return None

    class Meta:
        verbose_name = verbose_name_plural = "物料批次"
        ordering = ["-produced_at", "material_code"]
        indexes = [models.Index(fields=["material_code", "status"])]

    def __str__(self):
        return f"{self.lot_no} ({self.material_code})"


# ==================== BOM 选版规则（P2-1，2026-11-20）====================

class BomSelectionRule(TimestampMixin, OperatorMixin):
    """BOM 选版规则 —— 按"特性（维度）+ 值"从同产品的多张已审核 BOM 里挑一张。

    ## 为什么要有它（用户 2026-11-20 拍板 P2-1）

    客户提过"同一产品多套 BOM，按客户/克重自动选版"。但**不能把客户、克重
    写死成字段** —— 明天客户再提"按厚度""按订单量"，就要改表、改代码、改迁移。
    所以抽象成两样东西：

      · **维度（dimension）**：一个字符串键，如 ``customer`` / ``grammage``；
      · **条件（conditions）**：``{维度: 值}`` 的字典，全部命中才算匹配。

    客户、克重只是 ``conditions`` 里的两个键，不是两列字段。
    新增维度 = 配一条规则，不改模型。

    ## 匹配语义（宁可报错，不猜）

    - 只认**已审核**的 BOM（``header.status == AUDITED``）；
    - 工单已冻结 BOM 时**不查规则**（冻结优先，见 `bom_lifecycle`）；
    - 命中多条**同优先级**的规则 → 报错，不替人选；
    - 无规则命中 → 回落原有"默认 / 唯一已审核"逻辑（不改变既有行为）；
    - 生效期过滤：``effective_from <= 上下文日期 <= effective_to``（空=不限）。

    ## 不做什么

    不生成"订单专属 BOM"（那会复制 BOM 行，破坏"同一信息一处改"）；
    只从**已存在**的版本里选一张。选版结果仍走 `ProductionPlan` 确认与工单冻结。
    """

    product = models.ForeignKey(
        "Product", on_delete=models.CASCADE, related_name="bom_selection_rules",
        verbose_name="产品")
    header = models.ForeignKey(
        "BomHeader", on_delete=models.CASCADE, related_name="selection_rules",
        verbose_name="目标 BOM 单",
        help_text="命中本规则时选用的 BOM；必须是本产品的已审核 BOM")
    #: 条件：{维度: 值}。值为字符串；数字维度（如克重）也按字符串比，
    #: 避免 "80" 与 80 两种类型导致匹配不上。
    conditions = models.JSONField(
        "选版条件", default=dict,
        help_text='如 {"customer": "C001", "grammage": "80"}；全部命中才匹配')
    priority = models.PositiveSmallIntegerField(
        "优先级", default=100, help_text="数字越小越优先；同优先级命中多条会报错不猜")
    effective_from = models.DateField("生效起", null=True, blank=True)
    effective_to = models.DateField("生效止", null=True, blank=True)
    is_active = models.BooleanField("启用", default=True, db_index=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "BOM 选版规则"
        verbose_name_plural = "BOM 选版规则"
        ordering = ["product__code", "priority", "id"]

    def __str__(self):
        return f"{self.product.code} → {self.header.version} ({self.conditions})"

    def clean(self):
        from django.core.exceptions import ValidationError

        if not isinstance(self.conditions, dict) or not self.conditions:
            raise ValidationError({"conditions": "选版条件不能为空，至少给一个维度。"})
        if self.header_id and self.product_id \
                and self.header.product_id != self.product_id:
            raise ValidationError({"header": "目标 BOM 必须属于本产品。"})
        if self.header_id and self.header.status != BomStatus.AUDITED:
            raise ValidationError({"header": "目标 BOM 必须已审核。"})
        if self.effective_from and self.effective_to \
                and self.effective_from > self.effective_to:
            raise ValidationError({"effective_to": "生效止不能早于生效起。"})


# ==================== 选版特性（P0 / G1，2026-11-24）====================

class Characteristic(TimestampMixin, OperatorMixin):
    """选版特性 —— "按什么维度选 BOM"的可配置定义。

    ## 为什么需要它（用户 2026-11-24 拍板"按建议方案执行"）

    补 G1 之前，`bom_selection.build_context()` 里**硬编码**三个键：

        ctx["customer"] = ...   # 改代码
        ctx["grammage"] = ...   # 改代码
        ctx["plant"]    = ...   # 改代码

    业务明天提"按厚度/按订单量选 BOM"，就得改 Python 并发版。
    本表把"维度"本身变成数据：`code` 是规则里引用的键，`source` 告诉系统
    "这个维度的值从工单的哪条路径取"。

    ## `source` 的写法（受限点号路径，不做 eval）

    形如 ``order.customer.code`` / ``product.attributes.grammage`` / ``plan.plant.code``。
    根对象白名单：``work_order`` / ``order`` / ``product`` / ``plan``，其余一律拒绝。
    解析时只做 ``getattr`` 与 dict 取值，**不执行任何表达式** ——
    否则等于把"执行任意 Python"的能力放进数据库。

    ## code 为什么用小写

    存量 `BomSelectionRule.conditions` 里已经写着 ``{"customer": ...}`` /
    ``{"grammage": ...}`` / ``{"plant": ...}``。特性 code 沿用同一写法，
    存量规则零迁移即可继续命中。
    """

    DATA_TYPES = [
        ("text", "文本"),
        ("number", "数值"),
        ("select", "枚举"),
    ]

    code = models.CharField(
        "特性编码", max_length=32, unique=True,
        help_text="规则 conditions 里引用的键，如 customer / grammage；建议小写")
    name = models.CharField("特性名称", max_length=64,
                            help_text="给人看的名字，如 客户 / 克重")
    data_type = models.CharField("数据类型", max_length=16, choices=DATA_TYPES,
                                 default="text")
    options = models.JSONField(
        "可选值", default=list, blank=True,
        help_text='枚举型填 ["0.02","0.03"]；其它类型留空')
    unit = models.CharField("单位", max_length=16, blank=True)
    source = models.CharField(
        "取值路径", max_length=128,
        help_text="如 order.customer.code / product.attributes.grammage / plan.plant.code；"
                  "根只许 work_order/order/product/plan")
    sort = models.PositiveSmallIntegerField("排序", default=10)
    is_active = models.BooleanField("启用", default=True, db_index=True)
    remark = models.CharField("备注", max_length=128, blank=True)

    class Meta:
        verbose_name = "选版特性"
        verbose_name_plural = "选版特性"
        ordering = ["sort", "code"]

    def __str__(self):
        return f"{self.code}（{self.name}）"

    def clean(self):
        from django.core.exceptions import ValidationError

        from .bom_selection import ROOT_RESOLVERS

        src = (self.source or "").strip()
        if not src:
            raise ValidationError({"source": "取值路径不能为空。"})
        root = src.split(".", 1)[0]
        if root not in ROOT_RESOLVERS:
            raise ValidationError(
                {"source": "取值路径必须以 work_order/order/product/plan 开头，"
                           "如 product.attributes.grammage。"})
        if self.data_type == "select" and not (self.options or []):
            raise ValidationError({"options": "枚举型特性必须给出可选值。"})


# ==================== 物料单位换算（多单位，2026-11-26）====================

def _uom_dimension(unit):
    """单位所属"维度"（个 / 米 / kg / 卷 …）。

    为什么需要：`万个` 与 `个` 是**同一维度的整数倍**，走全局倍数表；
    `卷` 与 `米` 是**不同维度**，只能靠物料级换算率。
    两者混用会让同一换算有两条路径 —— 改一处漏一处，而且不报错。
    维度取自 `common.uom.BASE_OF_UNIT`，与换算服务共用一份，不另写一张表。
    """
    from common.uom import base_of

    return base_of(unit)


class MaterialUom(TimestampMixin, OperatorMixin):
    """物料单位换算 —— 一个物料可配 **N 个**替代单位（2026-11-26 用户要求）。

    ## 解决什么

    采购按"卷"、库存按"kg"、BOM 按"米"。改之前只能：
      · 把同一个东西建两个物料档案（实测：`M-STRAP-001` 按米、
        `PACK-STR-01` 按卷，其实是同一条打包带）；
      · 或者干脆不换算，出入库时人工乘 —— 乘错没人发现。
    本表让"1 卷 = 1000 米"这类换算变成**数据**，每个物料各配各的。

    ## 与 `_UNIT_BASE` 的分工（关键，别混）

    | | 作用域 | 例子 | 载体 |
    |---|---|---|---|
    | **倍数** | 全局，所有物料一样 | 1 万个 = 10000 个 | `common.uom` 的常量表 |
    | **换算率** | 物料级，因物料而异 | 1 卷 = 1000 米 | **本表** |

    所以 `unit` 必须是**不同维度**的单位：配 `万个` 会被 `clean()` 拒绝，
    提示你直接用"万个"这个写法 —— 那是全局倍数，不需要每个物料配一遍。

    ## 只做"到基本单位"的一跳

    `factor` 恒表示"1 个本行单位 = N 个**基本单位**"，不支持"1 托盘 = 20 箱"
    这种中间跳。多级换算链要解方程，而本项目没有这种需求（反判据见设计文档 §6）。
    """

    product = models.ForeignKey(Product, on_delete=models.CASCADE,
                                related_name="uoms", verbose_name="物料")
    unit = models.CharField("替代单位", max_length=16,
                            help_text="uom 字典里的枚举值，如 roll / ton")
    #: 1 个本行单位 = N 个基本单位。如 1000 表示 1 卷 = 1000 米。
    #: 为什么方向是"→基本"：采购入库时人填替代单位（"2 卷"），乘法无舍入。
    factor = models.DecimalField("换算率", max_digits=16, decimal_places=6,
                                 help_text="1 个该单位 = N 个基本单位；如 1 卷=1000 米填 1000")
    sort = models.PositiveSmallIntegerField("排序", default=10)
    is_active = models.BooleanField("启用", default=True, db_index=True)
    remark = models.CharField("备注", max_length=128, blank=True)

    class Meta:
        verbose_name = "物料单位换算"
        verbose_name_plural = "物料单位换算"
        ordering = ["product__code", "sort", "unit"]
        constraints = [
            models.UniqueConstraint(fields=["product", "unit"],
                                    name="uniq_material_uom_per_product"),
        ]

    def __str__(self):
        return f"{self.product.code} 1{self.unit}={self.factor}{self.product.unit}"

    def clean(self):
        from django.core.exceptions import ValidationError

        errors = {}
        if self.factor is not None and self.factor <= 0:
            errors["factor"] = "换算率必须大于 0 —— 填 0 会让换算结果全是 0，库存凭空清零。"
        if not self.unit:
            errors["unit"] = "替代单位不能为空。"
        elif self.product_id:
            base = self.product.unit
            if self.unit == base:
                errors["unit"] = "替代单位不能等于基本单位（那等于没配）。"
            elif _uom_dimension(self.unit) == _uom_dimension(base):
                # 同维度 → 是"倍数"关系，该直接用全局倍数，不该配物料级换算率
                errors["unit"] = (
                    f"「{self.unit}」与基本单位「{base}」是同一维度的倍数关系，"
                    f"请直接在单据里选这个单位（全局倍数已支持），不要配换算率。")
        if errors:
            raise ValidationError(errors)
