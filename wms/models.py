"""仓储管理（WMS）：库位 / 库存 / 出入库。

铁律：任何库存变动都必须落一条流水，保证账实可追溯。
"""

from django.db import models, transaction
from django.utils import timezone

from common.models import TimestampMixin, OperatorMixin
from mdm.models import Workshop


# ==================== 仓库 / 库位 ====================
class StockOwner(models.TextChoices):
    """这个仓库的库存**真值**归谁管。

    先澄清一件事：本系统**自己就是一套完整的 WMS**（规划上还包含 WCS），
    所以这里不是"MES 该不该管仓库"的问题 —— 该管，而且能管全套。
    这个字段回答的是另一个问题：

        **这个仓的库存，谁是唯一的真值拥有者？**

    · self     = 本系统管：没有外部 WMS 时（线边库、自建立库）都走这个，
                 直接写 Inventory、扣减、记流水，全流程自管；
    · external = 外部 WMS 管：立库/成品仓已经接了厂家系统（各家厂商自带的
                 WMS/WCS），真值在对方那里，本系统只提交申请、接回执、存快照。

    两者**可以按仓混用**：线边库自己管、立库接外部，同厂并存很正常。

    为什么必须二选一、不能都写
    --------------------------
    两个系统同时写同一个仓的库存，账对不上时**没有任何人能判定谁对**，
    而且不会报错，只会慢慢错开。所以约束是"一个仓只有一个真值拥有者"，
    不是"本系统不许碰仓库"。
    """

    # 值保持 "local" 不变（只改显示名）：已有仓库全是这个值，
    # 改值要写数据迁移，属于不必要的churn。语义上 "local" = 本系统本地。
    LOCAL = "local", "本系统自管"
    EXTERNAL = "external", "外部 WMS 管"


class Warehouse(TimestampMixin, OperatorMixin):
    """仓库"""

    code = models.CharField("仓库编码", max_length=32, unique=True)
    name = models.CharField("仓库名称", max_length=128)
    wtype = models.CharField(
        "仓库类型", max_length=16, default="raw",
        choices=[("raw", "原料仓"), ("wip", "在制品仓"),
                 ("finished", "成品仓"), ("scrap", "废品仓"),
                 ("line_side", "线边仓"),
                 # 立库（自动化立体仓库）。为什么要和 raw/finished 并列成一种**仓型**
                 # 而不是一个布尔字段：立库不是"另一种成品仓"，它的作业方式不同
                 # （输送线/提升机/四向车入库，人不下库），WMS 派任务、WCS 执行。
                 # 建成仓型之后，"哪些仓要生成搬运任务"就只依赖这一个字段。
                 ("asrs", "立库")])
    # ⚠ 撞名警告（与 Inventory.workshop 同名，语义不同）：
    #   这里是**仓的位置归属**（这个仓在哪个车间旁边）；
    #   Inventory.workshop 是**这批货的账务归属**（这批货是哪条线产的/留给谁）。
    #
    # 两者**允许不一致，而且这是常态**：共用仓（本字段为空）里可以放
    # 某车间生产的货。实测最直接的一条：
    #   `P-ZF-007` 放在 WH-FIN（共用成品仓，仓无车间），
    #   但它的 Inventory.workshop='bag' —— 仓是全厂的、货是制袋车间产的，两边都对。
    # （实测基线：6 个仓 = 2 个全厂共用 WH-FIN/WH-RAW + 4 个线边仓 WH-LS-*；
    #   数据来源 settings.NAME = db.sqlite3）
    #
    # ⚠ 共用仓里"这批货谁能领"的口径**未定**（见 Inventory.workshop 的说明）：
    #   按仓库级 = 全厂可领；按库存行级 = 只有该车间可见。两种后果相反，
    #   属甲方确认项（清单第 10 条）。**在确认前不要按任何一边写死。**
    workshop = models.CharField(
        "仓所属车间", max_length=32, choices=Workshop.choices, blank=True,
        help_text="仓库的位置归属（仓在哪个车间旁）；空 = 全厂共用仓（成品仓/原料仓）。"
                  "注意：不是「这批货归谁」——那是 wms.Inventory.workshop。")

    # 线边仓按**车间**建（制布/淋膜/凹印/制袋各有自己的线边仓），
    # 仓内按**物料大类**分区 —— 分区落在 Location.zone 上，不单独建表。
    # 这样"淋膜车间领无纺布"能定位到 线边仓(淋膜) / 无纺布区，
    # 而不用给每个物料建一个仓（那会变成几百个仓）。
    stock_owner = models.CharField(
        "库存归属", max_length=16, choices=StockOwner.choices,
        default=StockOwner.LOCAL,
        help_text="本系统自管 = 线边库/自建立库；外部 WMS 管 = 已接厂家系统")
    external_code = models.CharField(
        "外部仓编码", max_length=64, blank=True,
        help_text="该仓在外部 WMS 里的仓编码（用于对接映射），本系统自管时留空")
    # 2026-11-18 多套 WMS：`stock_owner` 只区分"是不是外部"，
    # 多套外部 WMS 时还缺"具体哪一套"。本字段补这一层。
    # 空 = 内置 wms app（当前单套场景全部为空；上第二套时只填属于它的仓）。
    wms_system_code = models.CharField(
        "归属 WMS 系统", max_length=64, blank=True, db_index=True,
        help_text="空 = 内置仓储模块；填值 = 外部 WMS 的系统编码（NorthboundSystem.code）")
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "仓库"
        verbose_name_plural = "仓库"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.name}"

    @property
    def is_local(self):
        """库存真值是否在本系统。

        命名注意：这是"本系统"而不是"某个模块"。Open Smart-Factory 自己就包含
        完整的 WMS 能力，所以本系统自管的仓（线边库、自建立库）走本地写；
        只有已经接了外部 WMS 的仓才走申请+回执。
        """
        return self.stock_owner == StockOwner.LOCAL


class Location(TimestampMixin):
    """库位"""

    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE,
                                  verbose_name="所属仓库", related_name="locations")
    code = models.CharField(
        "库位编码", max_length=64,
        help_text="人读标签（扫码枪扫这列），不是定位依据。首段是**仓库内分区**"
                  "（= zone，实测 A-01→'A'、B-02→'B' 5/5 一致），**不含库信息**"
                  "—— 别拿它推 library（那是命名巧合，没有任何文档把它定义为库编码）")
    # ⚠ 撞号警告：这个 `zone` 是**仓库内部的巷道/分区**（实测取值 'A'/'B'/'C'、
    # '无纺布区'/'油墨区'/'膜区'），**不是** `mdm.SpaceZone`（厂区空间树的节点：
    # 楼栋 → 楼层 → 区域）。两者同名、无关，也**不能**用来互相匹配。
    #
    # 为什么要把这句话放在模型上（而不是只写进文档）：
    # 文档撞号伤读者，模型撞号伤实现者 —— 读文档的人会察觉"这两个不是一回事"，
    # 而**写代码的人不会问，他会直接 JOIN**。将来做"库位占用率落到空间区域"时，
    # 最自然的动作就是拿这个字段去匹配 SpaceZone，结果是一堆对不上的值、
    # 不报错，只算出一个偏小的占用率。
    # help_text 是写代码的人一定会看到的位置，所以防线放这里。
    zone = models.CharField(
        "区", max_length=32, blank=True,
        help_text="仓库内巷道/分区（如 A/B/C），不是 mdm.SpaceZone（厂区空间树节点）；"
                  "两者同名但无关，不可互相匹配")
    # ⚠ 语义已裁定（team-lead 2026-10-18）：**这是人为锁定/停用标记，不表示"有货"。**
    #   后续覆盖情况：2026-10-21 由 team-lead 补充了"按取值来源分层"（见下），
    #   **没有推翻"不表示有货"这一句**，本句仍然有效。
    #   （署名三项：谁裁的 = team-lead；何时 = 2026-10-18；是否被覆盖 = 未被覆盖、仅补充。）
    #
    #   ⚠ 2026-10-21 更正（team-lead）：**它不是"只由人改"** —— 上一版这里写着
    #   "只由人改（设备检修、该位不放货、临时封存）"，与代码事实相反：
    #     · 入库会顺手把它置成 `used`（`wms/services.py:99`）；
    #     · **出库不回滚**（没有对应的 `used → free`）。
    #   于是它只增不减：拿它算占用率会一路爬向 100% 且**不报错**。
    #   **注释与代码相反比没有注释更坏** —— 读的人会照注释做判断。
    #
    #   ⚠ 2026-10-21 再补一层（team-lead）：**三个取值来自两个不同的来源，
    #   可信度不同**，所以"要不要读它"不能一句话答：
    #
    #     · `used` / `free` —— **系统自动流转**（入库置 used、出库不回滚），
    #       只增不减 → **不可信**。
    #       ⇒ 统计口径（占用率 / 可用量 / 可拣量）一律只看 `Inventory.quantity`
    #         合计 > 0，**不许读它**。用它算占用率会一路爬向 100%，且不报错。
    #     · `locked` —— **人为设定**（盘点 / 待检 / 故障隔离）→ **可信**。
    #       ⇒ "这个位子现在能不能放货"**必须读它**。
    #
    #   判据一句话：**"系统顺手写的值"不能当事实，"人明确设的值"可以。**
    #   两边各留一句更短的：**`used`/`free` 是流水痕迹，`locked` 是业务决定。**
    #
    #   ⇒ 所以"能不能放货"的判据是：
    #       `status != 'locked'` **且** 该货位当前库存为 0。
    #     只查 status 会漏掉"已经放了货"；只查库存会漏掉"设备检修不能放"。
    #     **两个条件，任何时候都不许只用一个。**
    #   ⇒ 两条不矛盾的原因：它们读的**不是同一个东西** —— 统计读 `used`/`free`
    #     的自动流转（不可信），能否放货读 `locked` 的人为设定（可信）。
    #   （"若连能否放货也不许读 status，`locked` 就没有落点了" —— 这个反证成立，
    #     说明"任何判据都不许依赖 status"那句原话说宽了，不是 `locked` 要另开字段。）
    #
    # ⚠ help_text 有意不写"used/free 是流水痕迹"那层原因：
    #   help_text 面向操作员（怎么用），此处面向维护者（为什么）。
    #   若将来有人把原因搬进 help_text，它会变成给操作员看的噪音。
    #   **两处深浅不同是设计，不是漏同步 —— 不要"补齐"。**
    status = models.CharField(
        "状态", max_length=16, default="free",
        choices=[("free", "空闲"), ("used", "占用"), ("locked", "锁定")],
        help_text="人为锁定/停用标记（检修、暂不放货），不表示有货；"
                  "占用率与可用量只看库存。判断能否放货须同时看本字段与库存")
    # ---------- 库位属于哪一座立库 ----------
    #
    # **这一列不是"信息补充"，是唯一约束的前提。**
    # 三座立库（堆垛机库A / 堆垛机库B / 四向车库）各自的坐标系**都从 1-1-1-1
    # 起算**，坐标空间完全重叠。实测（2026-10-21 23:32，口径
    # `Location.objects.exclude(row=None)`：有坐标 7 条 / 全表 34 条）：
    #     A-01-01-01-01  row=1 col=1 layer=1 depth=1
    #     B-02-01-01-01  row=2 col=1 layer=1 depth=1
    # ⚠ 上面那个数**只是那一刻的样本量，不是论据**：这 7 条今天坐标恰好各不相同
    #   （同坐标组 0 组），所以没撞上 —— 那是"还没建到"，不是"模型是对的"。
    #   论据是下一句。
    # 排除掉 `code` / `zone` 之后剩下的结论是：**从 (row,col,layer,depth) 永远
    # 推不出它属于哪座库** —— 不是算法不够，是信息不在里面。
    #
    # 后果不是"显示不精确"，而是**合法的库位会被数据库拒掉**：三座库同属
    # `WH-ASRS-01`，五元组唯一约束会禁止 A 库和 B 库同时存在 (1,1,1,1)。
    # 今天没撞上，只因为每座库各建了 1~3 个库位 —— 数据量小掩盖了模型矛盾。
    # （时刻同上一段；坐标冲突 0 组这个数会随造数变，**变了不代表结论变**。）
    #
    # ## 为什么 `null=False`、用空串当"未知"
    # 唯一约束里含 NULL 的行**互相不冲突**（`NULL != NULL`），那样这条约束会在
    # 最该生效的行上悄悄失效，而且不会有任何报错。
    # 空串参与比较：两行都"未知"且坐标相同 → **仍然算重复**（这是对的：在没分清
    # 是哪座库之前，不该再造一个同坐标的位子）。
    #
    # ## 为什么不从 `zone` / `code` / 主数据自动回填
    # · `zone` 是**仓库内巷道/分区**（见上面那个撞号警告），恰好也取 'A'/'B'，
    #   和库名撞号 —— 按它回填等于把"在仓库哪个分区"写成"属于哪座立库"，
    #   两个概念合并，而**数据看起来完全合理**，不会有人发现。
    # · `code` 首段同理（实测 2026-10-21 23:32，有坐标库位 7/7 与 `zone` 一致）——
    #   那不是契约，是命名约定：首段**就是**分区，所以它和库名撞号纯属巧合。
    #   一旦有人按首段回填，`A-04-...`（分区 A、种子样本）会被写成"A 库"，
    #   而它到底是哪座库今天没人知道。
    # · `mdm.models.WCS_LIBRARY_KINDS` 只到**类型**级（stacker / multi），
    #   `stacker` 同时覆盖 A 库和 B 库 —— 填得出"这是堆垛机库"，
    #   填不出"A 还是 B"。
    #
    # ⇒ 迁移**不回填任何一行**，存量全部留 `""`（= 归属未知）。
    #   赋值路径是 admin / 独立命令，由人工填并留下依据（图纸 / 现场 / 分区主数据）。
    #   迁移里猜一个值 = 造假；人工填并留依据 = 记录判断。
    #   API 层把 `""` 转成 `null` 下发（前端读 null 表示未知、不读空串）——
    #   **那是表示层转换，DB 里不出现 NULL。**
    library = models.CharField(
        "所属库", max_length=16, blank=True, default="",
        help_text="三座立库的坐标空间互相重叠，库位归属只能由本字段决定，"
                  "不能从 row/col/layer/depth 推断，也不能从 zone/code 前缀推断。"
                  "取值词表与 mdm.models.WCS_LIBRARY_KINDS 对齐但**粒度更细**："
                  "主数据只能区分 stacker/multi，区分不出 A 库与 B 库，"
                  "只能人工指定。空串 = 归属未知（不等于四向车库）")
    # ---------- 立库货位的几何定位：排-列-层-深 ----------
    #
    # 为什么**定位只用这四列，不用 code**：
    #   扫码枪扫的是 `code`（人看得懂的 A-01-02-03），调度算的是这四列
    #   （四向车要的是"第几排第几列第几层第几深"）。两个用途，不要混：
    #   一旦有人拿 code 去算坐标，就得解析字符串 —— 而编码一旦改成
    #   "A1-2-3" 这种写法，解析不会报错，只是**算错位置**。
    #
    # 全部可空：平库/线边仓的库位没有排层概念，不该被迫填 0 或编一个。
    # 空 = "这个库位不参与立库几何"，不是一个有效坐标。
    row = models.PositiveIntegerField(
        "排", null=True, blank=True,
        help_text="排（也可当巷道号）。立库货位必填，平库/线边仓留空")
    col = models.PositiveIntegerField("列", null=True, blank=True)
    layer = models.PositiveIntegerField("层", null=True, blank=True)
    depth = models.PositiveIntegerField(
        "深", null=True, blank=True,
        help_text="1=单深，2=双深（双深位里外层挡住内层，取货顺序有讲究）")
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "库位"
        verbose_name_plural = "库位"
        ordering = ["warehouse", "code"]
        unique_together = [("warehouse", "code")]
        constraints = [
            # 同一仓库内，**四列都填了**的库位坐标不得重复。
            #
            # 为什么带条件（而不能直接唯一约束四列）：
            # 平库/线边仓的库位四列是空的，而无条件唯一会把"空"也拿去做比较 ——
            # SQLite 里 NULL 不参与唯一，换 PostgreSQL 也不冲突，但
            # MySQL/Oracle 会把多个 NULL 当重复直接拒。
            # **不能靠数据库方言兜底**：这条约束的语义本来就是
            # "只有真给了坐标的库位才要求坐标唯一"，条件写在约束上才对。
            #
            # ⚠ 2026-10-21 扩成六元组：加了 `library`（见字段注释）。
            #   不加它的后果不是"少一层校验"，而是**合法的库位被拒** ——
            #   三座立库同属 WH-ASRS-01、坐标空间完全重叠，五元组会禁止
            #   A 库与 B 库同时存在 (1,1,1,1)。第二个会被数据库拒绝，报一句
            #   从 SQL 里翻出来的 IntegrityError，而应用层毫无察觉。
            #
            #   **condition 一个字没动**，只把 `library` 加进字段列表：
            #   改条件会连带改变"哪些行参与约束"（比如把平库库位也拉进来），
            #   那是另一件事，必须单独迁移单独说。
            #
            #   退化行为：`library` 未填（空串）期间，六元组等价于原来的五元组
            #   （空串参与比较、且两行都空时算重复）。也就是说这条迁移**不放松
            #   任何现有约束**，只是在"已知归属"之后允许不同库使用同一组坐标。
            models.UniqueConstraint(
                fields=["warehouse", "library", "row", "col", "layer", "depth"],
                condition=models.Q(row__isnull=False, col__isnull=False,
                                   layer__isnull=False, depth__isnull=False),
                name="uniq_asrs_coord_per_warehouse"),
        ]

    def __str__(self):
        return f"{self.warehouse.code}/{self.code}"


# ==================== 立库几何参数（可写配置） ====================
#
# ## 为什么要有这张表（它解决的是"参数没地方存"）
#
# 立库的几何（列/排/深/层、库房长宽高）此前只有两份**只读**来源：
#   · `static/js/asrs_params.js` —— 前端渲染用的常量数组；
#   · `wms/asrs_spec.py::ASRS_SPEC` —— 后端生成库位用的常量（与前一份由测试逐库锁死）。
# 两份都是**代码**。用户要"在画布上改参数、生成/编辑/发布立库模型"，卡住的不是
# 画布，而是**改完的值没地方落**：落不了地就只能改代码再重启，现场没人做得到。
#
# ## 它和 ASRS_SPEC 的关系：**不是第二套，是同一套的可写副本**
#
# `iter_racks()` 变成先读本表、表里一行都没有才回落 `ASRS_SPEC` 常量
# （见 `wms/asrs_spec.py` 的说明）。`ASRS_SPEC` 常量**保留不动** ——
# `wms/tests_asrs_spec.py::SpecMatchesFrontendTests` 靠它逐库比对前端，
# 删了那条守卫就没了。所以两者的分工是：
#
#   ASRS_SPEC 常量 → **出厂默认值 / 前端一致性守卫的锚点**
#   本表            → **现场可改的实际参数**（迁移时用常量灌一份初值）
#
# 两边初值一致（由 `wms/tests_asrs_rack_config.py` 断言），所以刚装好时
# 两个来源给出同一个答案 —— 不存在"到底听谁的"这种模糊地带。
#
# ## 单位：表里存**毫米整数**，接口输出同时给**米**
#
# 与 `mdm` 的 `unit: mm` 口径一致（`SpaceZone.w/h`、`Machine.pos_*` 全是毫米整数）。
# 为什么存整数：毫米是这批设备的**最小标注单位**，用浮点存 21.95m 会得到
# 21.949999999999999 这类值，算柜体拼接时误差会累积成看得见的缝。
# 为什么又要给米：`asrs_params.js` / `asrs_scene.js` 全用米（w: 17.6），
# 前端不该为了画图再除一次 1000（那又是一处"两处各算一遍"）。
# 转换**只写在** `wms/asrs_spec.py::mm_to_m()` 一处。

#: 库身份 token（与 `Location.library` 的 choices **必须一致**，
#: 由 `wms/tests_asrs_rack_config.py::LibraryVocabularyTests` 断言）。
#:
#: 为什么复用同一套词表而不是另起一套：`Location.library` 是"这条库位属于哪座库"
#: 的唯一区分器（三座库坐标空间完全重叠，见上面那段长注释）。配置表如果另用一套
#: 命名（比如 `A库` / `B库`），两张表就再也对不上 —— 而**对不上不会报错**，
#: 只会出现"改了配置、库位没动"这种没人查得出来的现象。
ASRS_LIBRARY_CHOICES = [
    ("stacker_a", "堆垛机库A"),
    ("stacker_b", "堆垛机库B"),
    ("multishuttle", "四向车库"),
]

#: 库类型（与 `asrs_params.js` 的 `kind`、`mdm.models.WCS_LIBRARY_KINDS` 对齐）。
#: 注意 `WCS_LIBRARY_KINDS` 还多一个 `workshop` —— 那是"车间示意块"，
#: 它没有货架也没有库位，**不进本表**（本表一行 = 一座真库）。
ASRS_RACK_KIND_CHOICES = [
    ("stacker", "堆垛机库"),
    ("multi", "四向车库（料箱多穿）"),
]


class AsrsRackConfig(models.Model):
    """一座立库的几何参数（**一行 = 一座库**，库身份由 `library` 说）。

    ## 为什么库身份是 `library` 而不是新建一个 Warehouse
    ##
    `Location.library` 已经是"哪座立库"的区分器（三座库同属 `WH-ASRS-01`、
    坐标空间完全重叠，见 `Location.library` 的长注释）。再建一条 Warehouse 表示
    某一座库，就出现了**两套"哪座库"的表达**，而两套表达必然分叉、且分叉不报错。
    `wms/tests_asrs_spec.py::test_apply_creates_3176_in_one_warehouse` 已经钉死
    "只能有一个 asrs 仓"。所以本表也**不存 warehouse 字段** —— 仓库归属是常量事实。

    ## 为什么 `slots_nameplate` 和几何派生值是两个字段
    ##
    `slot_count`（= cols×rows×depths×levels）是**按格口排布能画出多少个格子**；
    `slots_nameplate` 是**设备清单/图纸上写着的货位数**。两者在 A 库上对不上，
    而且这是正常的（清单里"13.5 列"的半列、端头位、拣选位、异常位都在标称里，
    但它们在规则网格上没有位置，画不出来）。
    ⇒ **不许**为了让两个数相等去改 `slots_nameplate`：它是对外口径（报表、验收、标称），
    改了会全线失真。这个字段名带 `nameplate`（铭牌）就是为了让人一眼看出
    "这是抄来的数，不是算出来的"。（同 `mdm/models.py::ASRS_INT_KEYS` 的注释。）
    """

    # ---------- 身份 ----------
    library = models.CharField(
        "库身份", max_length=16, unique=True,
        help_text="与 wms.Location.library 同一套词表（stacker_a / stacker_b / "
                  "multishuttle）。这是「哪一座库」的唯一区分器，改它等于把已建库位"
                  "整批变成孤儿，所以接口层明令禁止修改")
    zone = models.CharField(
        "库位编码前缀", max_length=8,
        help_text="库位 code 首段（如 A / B / F），见 asrs_spec.location_code")
    short = models.CharField(
        "短名", max_length=8,
        help_text="界面上标的那个字（A / B / 四向），与 asrs_params.js 的 short 一致")
    name = models.CharField("库名称", max_length=64)
    kind = models.CharField(
        "库类型", max_length=16, choices=ASRS_RACK_KIND_CHOICES,
        default="stacker",
        help_text="stacker = 堆垛机库（一台机器沿巷道走）；"
                  "multi = 四向车库（按层作业的多穿库）")
    type_code = models.CharField("立库类型编码", max_length=64, default="")

    def save(self, *args, **kwargs):
        if not self.type_code:
            self.type_code = self.kind
        super().save(*args, **kwargs)

    # ---------- 几何（决定格口数） ----------
    cols = models.PositiveIntegerField("列数", help_text="沿库长方向")
    rows = models.PositiveIntegerField("排数", help_text="沿库深方向；货架实际取 1/2/4")
    depths = models.PositiveIntegerField(
        "深数", help_text="1=单深，2=双深（双深位里外层挡住内层）；实际取 1/2/4")
    levels = models.PositiveIntegerField("层数", help_text="高度方向")
    aisles = models.PositiveIntegerField(
        "巷道数", default=1, help_text="堆垛机/四向车的行走通道条数")

    # ---------- 物理尺寸（毫米整数） ----------
    # 为什么是 IntegerField 而不是 FloatField：见模块上方"单位"那段 ——
    # 毫米是最小标注单位，浮点会带出 21.949999999999999 这种值。
    aisle_width_mm = models.IntegerField("巷道净宽(mm)", default=1500)
    rack_depth_mm = models.IntegerField(
        "单排进深(mm)", default=2400,
        help_text="一排货架的进深（A 库 9.6m ÷ 4 排 = 2400，与双深 2×1200 吻合）")
    w_mm = models.IntegerField("库房宽(mm)", help_text="沿库长方向（前端 w，米）")
    d_mm = models.IntegerField("库房深(mm)", help_text="沿库深方向（前端 d，米）")
    h_mm = models.IntegerField("库房高(mm)", help_text="高度方向（前端 h，米）")
    x_mm = models.IntegerField("原点X(mm)", default=0,
                               help_text="在场区坐标里的位置（前端 x，米）")
    y_mm = models.IntegerField("原点Y(mm)", default=0,
                               help_text="在场区坐标里的位置（前端 y，米）")

    # ---------- 标称货位 ----------
    #
    # ⚠ **null 的语义是"设备清单口径未知"，不是"等于几何"**（2026-11，team-lead 裁决）。
    #   这两种"空"必须能分开，否则没人能区分"还没问到"和"问到了、正好等于几何"：
    #
    #     填数字 → 清单/图纸上写的那个数（对外口径：报表、验收、标称都对它）
    #     null   → **还没拿到清单口径**，此库的标称值未知
    #
    #   为什么三座库当前全是 null：原来注释里那套"1892 vs 1768 差 124"是
    #   **17 层时代**的论证（`levels: 17`、几何 1768、清单标称 1892）；
    #   `levels` 后来按"成品袋属轻泡货、堆垛机库常见 3–5 层"改成 5，
    #   **1892 这个数随 17 层一起作废**（四向库的 24480 是 45 层时代，同理作废）。
    #   把当时留下的 520/320/6528 填进来更糟：它们恰好等于 `cols×rows×depths×levels`，
    #   于是这一列会变成"几何的副本"—— 字段存在的唯一意义（记录推不出来的点货口径）
    #   就被填没了，而下一个人会以为"标称和几何本来就是一回事"。
    slots_nameplate = models.PositiveIntegerField(
        "标称货位数", null=True, blank=True,
        help_text="设备清单/图纸上的货位数（点货口径，推不出来）。"
                  "与几何派生值 slot_count **不是一回事**，不许为了对齐去改它；"
                  "留空(null) = 清单口径未知（**不等于**等于几何格口数，"
                  "两者恰好相等只是巧合，不能拿来做判断）")

    note = models.TextField("备注", blank=True)

    # ---------- 与其他模块的挂点 ----------
    space_zone = models.ForeignKey(
        "mdm.SpaceZone", verbose_name="所属空间区域", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="asrs_racks",
        help_text="孪生/厂区平面里的那个区（可选）。SET_NULL 而不是 CASCADE："
                  "删区不能连带删掉立库参数 —— 那是配置，不是区的附属品")

    is_active = models.BooleanField(
        "启用", default=True,
        help_text="软删除标记。不物理删：删掉的配置无法复盘"
                  "'当时参数是多少'，而排障第一个要问的就是这个")

    # ---------- 乐观锁 ----------
    revision = models.PositiveIntegerField(
        "版本号", default=1,
        help_text="乐观锁。PATCH 必须带上来时的 revision，不匹配就 409 —— "
                  "两个人同时改一座库的参数，后写的会静默覆盖前一个（不报错）")
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "立库几何参数"
        verbose_name_plural = "立库几何参数"
        # 按 zone 排 → A / B / F，与 asrs_params.js 的数组顺序一致。
        # 排序不许依赖插入顺序：SQLite 不保证行序，换个库就变，
        # 而"列表顺序变了"不会有人报 bug，只会在演示时觉得怪。
        ordering = ["zone"]
        indexes = [
            # 列表接口每次都按 is_active 过滤 + 按 zone 排，建一条复合索引。
            models.Index(fields=["is_active", "zone"],
                         name="idx_asrs_rack_active_zone"),
        ]

    def __str__(self):
        return f"{self.name}（{self.library}）"

    @property
    def slot_count(self):
        """几何派生格口数 = 列 × 排 × 深 × 层。

        **只在这里算一次**（视图/接口/测试都读它）。散在几处各乘一遍的话，
        改公式时漏掉一处不会报错 —— 只会让两个界面上的格口总数不一样。
        """
        return (int(self.cols) * int(self.rows)
                * int(self.depths) * int(self.levels))


class AsrsRackSlotLayout(models.Model):
    """Applied physical gaps; scene drafts remain separate until explicitly applied."""
    rack = models.OneToOneField(AsrsRackConfig, on_delete=models.CASCADE,
                                related_name='slot_layout')
    excluded_slots = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)


class AsrsRackAppearance(models.Model):
    """一座库的**展示外观**：2D 边框色、3D 横梁色与粗细、方向与特殊位偏移。

    ## 为什么要单独一张表（2026-11，v1.12）

    外观原本只能从"已发布到仓库大屏的场景版本"里读（`twin/asrs_published.py`）。
    后果是改一个横梁颜色要走：画布改色 → 生成 GLB → 转换 → 确认导入 → 审核发布
    → 两页 10 秒轮询。而颜色与 GLB 没有任何关系 —— 它是 2D/3D 两个**参数化视图**
    的画法配置，那两页根本不读 GLB。

    所以外观下沉到库级：谁读参数，谁就顺手读外观，一步到位。
    旧路径**保留为兼容层**（`published_rack_style`），原因有两层：
      ① 已经发布过的现场数据不能丢，回退要能看到原来的颜色；
      ② 同一座库在两个场景里出现时，旧路径给 `ambiguous` 并回退默认色，
         新路径没有这个矛盾（外观属于库，不属于场景）。

    ## 为什么存 `geometry` 与 `excluded_slots`

    外观要能说清"它是对哪一版几何配的色"。库从 13 列改成 14 列之后，
    旧配色仍然合法（颜色不依赖列数），但**方向与特殊位偏移**是按老几何标的，
    直接套到新几何上会错位。存下基准后就能回一句 `structure_mismatch`，
    让视图提示"重新载入参数后保存外观"，而不是安静地画错一排格子。
    """
    rack = models.OneToOneField(AsrsRackConfig, on_delete=models.CASCADE,
                                related_name='appearance')
    #: 2D 格口边框色。允许空串 = "不改边框，用默认文字色"（前端已有该分支）。
    color = models.CharField("格口边框色", max_length=7, blank=True, default='')
    beam_color = models.CharField("横梁色", max_length=7, default='#df9f46')
    beam_thickness = models.FloatField("横梁粗细(米)", default=0.08,
                                       help_text="0.03～0.4；3D 视图按它画实体框架")
    asrs_layout = models.JSONField("方向与特殊位", default=dict, blank=True)
    #: 库区划分（2026-11-12，v1.13）：按**列区间**分段，纯展示，不动库位身份。
    #: `[{"name": "A区", "color": "#3b82f6", "from_col": 1, "to_col": 6}, …]`
    #:
    #: ## 为什么按列而不是按"排/层"
    #: 找货位的真实动作是沿库长走（"第 7 列在哪个区"），现场的区牌也挂在列端
    #: （A 区 1–6 列、B 区 7–13 列）。按层分会让同一块货架出现两种颜色叠在一起，
    #: 在 2D 俯视图上根本表达不出来。
    #:
    #: ## 为什么放在外观而不是参数
    #: 改分区不增删任何库位、不改编码，只换画法 —— 与颜色同类。放进参数会触发
    #: `revision` 递增，让"只想改个区名"变成"参数变更、要重新载入、可能提示重建库位"。
    zones = models.JSONField("库区划分", default=list, blank=True)
    geometry = models.JSONField("保存时的几何", default=dict, blank=True)
    excluded_slots = models.JSONField("保存时的格口缺口", default=list, blank=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "立库外观配置"
        verbose_name_plural = "立库外观配置"

    def __str__(self):
        return f"{self.rack.name} 外观"


class AsrsLocationDamage(models.Model):
    """Damage detail for a physical location; the WMS lock stays authoritative."""
    location = models.OneToOneField(Location, on_delete=models.PROTECT,
                                    related_name='asrs_damage')
    reason = models.CharField(max_length=256, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)


# ==================== 单位（UoM）====================
# 「未标注单位」的**唯一**表示。**不是** `"个"`、也不是 `"piece"`。
#
# 为什么必须有一个专门的哨兵值（2026-10-22 实测缺陷）
# ------------------------------------------------
# 原来 `Inventory.unit` 是 `default="个"`，服务层还有一句
# `if unit and inv.unit in (None, "", "个"): inv.unit = unit` ——
# 把中文量词 `"个"` 当成"还没设置"。后果不是报错，是**账面上两个物理单位被
# 当成一个**：`loc40 / P-BX-002` 的库存是 `100000 wan_piece`，而流水是
# `50000 wan_piece` + `50000 个` —— 那 `50000 个` 被直接加进了"万个"那一行。
# 全程没有任何断言会红。
#
# 所以：
#   · 没有单位 → 落 `"unknown"`（对账报告里单独可见，会被人处理）；
#   · 有单位   → 原样保留，**不做量纲归一**（`万个` 与 `wan_piece` 是两个值，
#                系统不替业务决定它们等价 —— 那是一次业务判定，不是代码的事）。
UNIT_UNKNOWN = "unknown"


def unit_or_unknown(unit):
    """``None`` / 空串 / 纯空白 → ``UNIT_UNKNOWN``；其余**原样返回**。

    ## 它和 `common.units.normalize_unit` 不是一回事（**别合并**）

    · `common.units.normalize_unit(raw)` 解决"**两种写法**是同一个单位"
      （`万个` → `wan_piece`，返回 `(码, 是否归一过)`），用在按单位**分桶/展示**
      的地方（`wms/wip.py`、`mdm/site_api.py`）。
    · 本函数解决"**这个值到底填了没有**"（`""` → `unknown`），
      用在**写入与约束**这一侧：库存行的单位是这个值，唯一键就建在它上面。

    为什么不能共用：把两者合成一个，就意味着"入库时 `万个` 与 `wan_piece`
    会被改写成同一个值"—— 那是一次**静默改写业务填的数据**，
    而本轮的口径是保留原样（是否等价属业务判定）。
    守卫在 `wms/tests_wip.SharedUnitNormalizationTests`（防的是"写法归一被实现
    两份"），本函数**不做写法归一**，所以不撞它，但名字必须能一眼分开。

    为什么不 `strip()` 非空值：单位是主数据填进来的字符串，去掉空格会改掉
    调用方明确给了的值 —— 同样是一次不报错的改写。这里只回答一个问题：
    **"这个值算不算没给"**。
    """
    if unit is None:
        return UNIT_UNKNOWN
    if isinstance(unit, str) and not unit.strip():
        return UNIT_UNKNOWN
    return unit


# ==================== 库存 ====================
class Inventory(TimestampMixin):
    """库存（按物料 + 批次 + 库位 + **单位**）

    ⚠ 单位是唯一键的一部分（2026-10-22 修）：不含 `unit` 的唯一键会让
    "同一库位放两种单位的同一种料"变成**一行**，而入库用 `F()+` 直接相加 ——
    于是 `50000 个` 被加进 `50000 万个`，账面 100000、实物 50000。
    """

    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    batch_no = models.CharField("批次号", max_length=64, blank=True, db_index=True)
    location = models.ForeignKey(Location, on_delete=models.PROTECT,
                                 verbose_name="库位", related_name="inventories")
    quantity = models.DecimalField("数量", max_digits=12, decimal_places=2, default=0)
    unit = models.CharField(
        "单位", max_length=16, default=UNIT_UNKNOWN,
        help_text="本行数量的单位。没有就是 unknown（不是「个」——把「个」当"
                  "未设置会把两种单位的数量加在一起且不报错）。"
                  "单位原样保存，不做量纲归一（万个 ≠ wan_piece，是业务判定）")
    # ⚠ 撞名警告（与 Warehouse.workshop 同名，语义不同）：
    #   这里是**这批货是谁产的（产出车间 / 来源）**；
    #   Warehouse.workshop 是**这个仓在哪个车间旁边**（位置）。
    #
    # ⚠ 它**不构成任何权限**（三条链路各按各的判据）：
    #   · **能不能领**（领料）→ 按**仓库级**：`mds.services.available_stock`
    #     只看 `Warehouse.workshop`，货在共用仓就是全厂能领 —— 物理事实；
    #   · **能不能看到**（库存列表 / 在手量 / 追溯 / admin）→ 也按**仓库级**
    #     （`scoped(Inventory, "location__warehouse__workshop")`），与物理事实一致；
    #   · **能不能发货**（业务动作，不是物理动作）→ **按本字段**
    #     （`om.services.finished_stock_available`），并下发
    #     `InventorySerializer.shippable_by_me`，界面标注「其他车间产出，不可发货」。
    #
    # 于是会出现"看得见、发不了、但知道为什么" —— 三种形态里最好的：
    #   看不见但能发（最坏：货走了没人知道）> 看得见又能发（权限过宽）
    #   > **看得见、发不了、且有说明**（状态透明 + 权限不放大）。
    #
    # 为什么"产出车间"不能当权限：货放在共用仓，物理上谁都能走过去拿；
    # 按"谁产的"过滤会造出「看不见却能领」的假隔离（报表说只有印刷能领，
    # 现场谁都能拿）。**隔离是物理的（东西放在哪），不是标签的（标签写归谁）。**
    workshop = models.CharField(
        "产出车间", max_length=32, choices=Workshop.choices, blank=True,
        db_index=True,
        help_text="这批货的产出车间（谁产的 / 来源留痕）；空 = 未标注。"
                  "注意：不是「仓在哪个车间」——那是 wms.Warehouse.workshop。"
                  "⚠ 不构成领用/可见限制：领料与可见性都按仓库级判（货在共用仓"
                  "则全厂可领可见）；只有「能不能发货」按本字段，"
                  "并以 shippable_by_me 标注在接口里。")

    # ---------- 这格货是"哪张单"送进来的（2026-10-31 用户要求）----------
    #
    # 用户原话：「每个库位需要留字段 存放 WMS 传的 物料信息、订单信息；
    # 比如 物料编码、物料名称、订单名称等」。
    #
    # ## 为什么加在库存行、不加在 Location
    # 库位是**位置**，不是**东西**。"这个格口现在放着 P-LT-001、来自 SO-2026-0012"
    # 是库存行的事实；同一格口先后放过三批货，位置从来不变。
    # 若把物料/订单字段挂到 Location 上，出库后就得记得清空 —— 而"忘了清空"
    # 不会报错，只会让库位网格显示一批**早就不在的货**。本项目已经因为
    # "两处各算一遍"栽过（进度、占用率），所以这里只留一处真相。
    #
    # ## 与 StockMovement.ref_type/ref_no 的关系（谁是权威）
    # **流水是权威**（历史事实，写下不变）；库存行这三个字段是
    # **最后一次入账来源的快照**，只为了让"库位网格"这类高频读场景
    # 不必按 (物料,批次,库位) 反查流水。快照可以重建：
    #   `manage.py shell` 里按流水回填即可，所以它不是第二套账。
    ref_type = models.CharField(
        "来源类型", max_length=32, blank=True,
        help_text="如 work_order / sales_order / purchase_order；空 = 未标注")
    ref_no = models.CharField(
        "来源单号", max_length=64, blank=True, db_index=True,
        help_text="订单/工单/采购单号；与流水同名字段同义")
    ref_name = models.CharField(
        "来源名称", max_length=128, blank=True,
        help_text="单据的人可读名称（客户名 / 产品名 / 供应商）；"
                  "给库位网格直接显示用，避免界面再翻译一次单号")

    class Meta:
        verbose_name = "库存"
        verbose_name_plural = "库存"
        ordering = ["material_code", "batch_no"]
        constraints = [
            # 一个(物料, 批次, 库位, **单位**)只有一行库存。
            #
            # ⚠ 2026-10-22 把 `unit` 加进来（原来是 unique_together 的三元组）。
            # 不加的后果实测过：`50000 个` 和 `50000 万个` 落在同一行，
            # `quantity = F("quantity") + qty` 直接相加，账面翻倍而**不报错**。
            #
            # ⚠ 这条约束**拦不住"同一库位混两种单位"** —— 它只保证
            # "同一个单位不会出现两行"。防混放必须在入库路径上做
            # （`wms.services.WmsService.inbound`：发现同 (物料,批次,库位)
            # 已存在别的单位就先抛错）。**不要以为加了单位就等于有了防混放**：
            # 数据库允许两种单位并存，它只是各记各的账。
            #
            # 为什么不用 unique_together：约束带名字才能在迁移/报错里被认出来，
            # 也才能在文档里被指到（`uniq_inventory_per_material_batch_loc_unit`）。
            models.UniqueConstraint(
                fields=["material_code", "batch_no", "location", "unit"],
                name="uniq_inventory_per_material_batch_loc_unit"),
        ]

    def save(self, *args, **kwargs):
        """落库前把"没给单位"归一成 ``unknown``。

        为什么放在模型上而不是只放在 `wms_service.inbound`：
        库存行还有别的写入路径（admin、数据命令、将来的接口）。
        每个入口各判一次，早晚漏一个 —— 而漏掉的那个入口写进去的是空串，
        与 `unknown` 在唯一键上**是两个值**，于是同一库位会出现两行"没单位"。
        归一放在模型上，任何 `save()` 都过这一关。
        （`bulk_create` 绕过 `save()`；WMS 内没有对 `Inventory` 用 bulk_create。）
        """
        self.unit = unit_or_unknown(self.unit)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.material_code}@{self.location.code} {self.quantity}"


# ==================== 出入库 ====================
class MovementType(models.TextChoices):
    INBOUND = "inbound", "入库"
    OUTBOUND = "outbound", "出库"
    TRANSFER = "transfer", "移库"
    ADJUST = "adjust", "调整"


class StockMovement(TimestampMixin, OperatorMixin):
    """库存流水（库存变动的唯一凭据）"""

    movement_no = models.CharField("单号", max_length=64, unique=True)
    mtype = models.CharField("类型", max_length=16, choices=MovementType.choices)
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    batch_no = models.CharField("批次号", max_length=64, blank=True)
    location = models.ForeignKey(Location, on_delete=models.PROTECT,
                                 verbose_name="库位", related_name="movements")
    # ⚠ 符号约定（2026-10-22 补）：`adjust` 的 quantity **可以是负数**。
    # 单位更正就是一对 `adjust`：`-50000 个` + `+50000 万个`，库存数量一点没动，
    # 但"按 unit 分组求和"从此与库存行对得上。inbound/outbound 的 quantity
    # 一律为正（方向由 mtype 表达），只有 adjust 自带符号 —— 因为
    # `MovementType` 里没有"调整出/调整入"两档，硬拆成两档就得同时改历史数据。
    quantity = models.DecimalField("数量", max_digits=12, decimal_places=2)
    unit = models.CharField(
        "单位", max_length=16, default=UNIT_UNKNOWN,
        help_text="本笔流水的单位。空 = unknown（不是「个」）")
    # ⚠ 语义：**经办车间** —— 这笔出入库业务**当时是谁办的**（单据留痕）。
    # 它既不是 `Warehouse.workshop`（仓在哪个车间旁），
    # 也不是 `Inventory.workshop`（这批货是谁产的/留给谁）。
    #
    # 为什么流水要单独记一个：库存行的 workshop 会被后续操作改写（调仓、补录），
    # 而流水是**历史事实**，写下就不能变。年底对账问"这批货当初是谁经手的"，
    # 只有这里答得出来。
    #
    # ⚠ 不要拿它做"当前状态"的过滤（比如"我现在能看到哪些货"）：
    # 那是库存行与仓库的事，用流水字段过滤会把历史操作算成当前库存。
    workshop = models.CharField("经办车间", max_length=32,
                                choices=Workshop.choices, blank=True, db_index=True)
    # 关联单据：工单完工入库 / 订单发货
    ref_type = models.CharField("关联类型", max_length=32, blank=True,
                                help_text="如 work_order / sales_order")
    ref_no = models.CharField("关联单号", max_length=64, blank=True, db_index=True)
    operator = models.CharField("操作人", max_length=64, blank=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "库存流水"
        verbose_name_plural = "库存流水"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["material_code", "-created_at"])]

    def __str__(self):
        return f"{self.movement_no} {self.get_mtype_display()} {self.quantity}"


# ==================== 入库单（B1）====================
class InboundBizType(models.TextChoices):
    """入库的业务来源。**不做成自由文本**：它是后续"该不该质检、算不算成本"的判据。"""

    PURCHASE = "purchase", "采购入库"
    PRODUCTION = "production", "完工入库"
    RETURN = "return", "退料入库"
    ADJUST = "adjust", "盘盈入库"


class InboundStatus(models.TextChoices):
    DRAFT = "draft", "草稿"
    CONFIRMED = "confirmed", "已确认"
    RECEIVING = "receiving", "收货中"
    DONE = "done", "已完成"
    CANCELLED = "cancelled", "已取消"


# 合法流转。**只有这几条**（team-lead 2026-10-18 裁定：不做多级审批、不做驳回）。
# 写成表而不是散在各处的 if：状态机一旦散开，早晚出现"某条路径能跳级"，
# 而跳级不会报错，只是单据卡在一个没人处理的中间态。
INBOUND_TRANSITIONS = {
    InboundStatus.DRAFT: {InboundStatus.CONFIRMED, InboundStatus.CANCELLED},
    InboundStatus.CONFIRMED: {InboundStatus.RECEIVING, InboundStatus.CANCELLED},
    InboundStatus.RECEIVING: {InboundStatus.DONE, InboundStatus.CANCELLED},
    InboundStatus.DONE: set(),
    InboundStatus.CANCELLED: set(),
}


class InboundOrder(TimestampMixin, OperatorMixin):
    """入库单（单据头）。

    **收货不写库存**（本轮最要紧的一条）：
    收货只登记"实收多少"，同时生成一条上架任务；**库存只在任务完成时增加**。
    否则收货即入账，上架一失败就是"账上有货、货还在收货区" —— 而账面不会报错。
    """

    order_no = models.CharField("入库单号", max_length=64, unique=True)
    biz_type = models.CharField("业务类型", max_length=16,
                                choices=InboundBizType.choices,
                                default=InboundBizType.PURCHASE)
    source_no = models.CharField(
        "来源单号", max_length=64, blank=True, db_index=True,
        help_text="采购单号 / 工单号；手工入库可留空")
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, verbose_name="目标仓",
        related_name="inbound_orders")
    status = models.CharField("状态", max_length=16,
                              choices=InboundStatus.choices,
                              default=InboundStatus.DRAFT, db_index=True)
    remark = models.CharField("备注", max_length=256, blank=True)
    confirmed_by = models.CharField("确认人", max_length=64, blank=True)
    confirmed_at = models.DateTimeField("确认时间", null=True, blank=True)

    class Meta:
        verbose_name = "入库单"
        verbose_name_plural = "入库单"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.order_no}（{self.get_status_display()}）"

    def can_move_to(self, target):
        return target in INBOUND_TRANSITIONS.get(self.status, set())

    def move_to(self, target, actor=""):
        if not self.can_move_to(target):
            raise ValueError(
                f"入库单 {self.order_no} 不能从「{self.get_status_display()}」"
                f"变成「{InboundStatus(target).label}」")
        self.status = target
        if target == InboundStatus.CONFIRMED:
            self.confirmed_by = actor or ""
            self.confirmed_at = timezone.now()
        self.save(update_fields=["status", "confirmed_by", "confirmed_at",
                                 "updated_at"])


class InboundOrderLine(TimestampMixin):
    """入库单行。

    ``received_qty`` 是**实收**，``putaway_qty`` 是**已上架**。
    两个数必须分开：收货 100、上架 60 时，那 40 件在哪里是"在收货区等上架"，
    而不是"已经能用了"。压成一个数，拣货就会去空货位找货。
    """

    order = models.ForeignKey(InboundOrder, on_delete=models.CASCADE,
                              verbose_name="入库单", related_name="lines")
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    unit = models.CharField("单位", max_length=16, default="个")
    plan_qty = models.DecimalField("应收数量", max_digits=14, decimal_places=3,
                                   default=0)
    received_qty = models.DecimalField("实收数量", max_digits=14, decimal_places=3,
                                       default=0)
    putaway_qty = models.DecimalField("已上架数量", max_digits=14, decimal_places=3,
                                      default=0)
    batch_no = models.CharField("批次号", max_length=64, blank=True)
    target_location = models.ForeignKey(
        Location, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="目标货位", related_name="inbound_lines",
        help_text="立库货位可留空，由 WCS 上架时分配")

    class Meta:
        verbose_name = "入库单行"
        verbose_name_plural = "入库单行"
        ordering = ["id"]

    def __str__(self):
        return f"{self.order.order_no}/{self.material_code}"


# ==================== 作业任务（C1 最小片，WCS 交界）====================
class TaskType(models.TextChoices):
    PUTAWAY = "putaway", "上架"
    PICK = "pick", "下架"
    MOVE = "move", "移库"
    REPLENISH = "replenish", "补货"


class TaskStatus(models.TextChoices):
    PENDING = "pending", "待执行"
    ASSIGNED = "assigned", "已分配"
    RUNNING = "running", "执行中"
    DONE = "done", "已完成"
    FAILED = "failed", "失败"
    CANCELLED = "cancelled", "已取消"


# ==================== 「预占」的两个维度（唯一来源）====================
#
# 下面两个常量同时被 **数据库唯一约束**（WarehouseTask.Meta.constraints）和
# **服务层前置校验**（wms.services.assert_inbound_slot_free）使用。
#
# 为什么必须是同一份、不能各写一份：
#   约束条件和服务层判断一旦分叉，会表现为"应用层放行了、数据库拒绝" ——
#   用户看到的是一句从 SQL 里翻出来的 409，而不是"这个位子被哪条任务占着"。
#   分叉不会报错，只会让 400 和 409 随机出现。所以只写一份，两边都引用它。

# 入库方向的任务类型 —— 这类任务的 `to_location` 构成"预占"。
#
# 这个名字（`OPEN_INBOUND_TASK_TYPES`）由产品和架构共同定稿：**三处引用同一份**
#   · 数据库唯一约束 `uniq_open_inbound_task_per_location` 的 condition
#   · 服务层前置校验 `wms.services.assert_inbound_slot_free`
#   · 接口下发的"未完成"判据（`dashboard.asrs.task_rules`，前端 tooltip 直接读）
# ⚠ 约束在迁移里是**求值后固化的 SQL**：以后改这个常量必须配一条新迁移，
#   只改这里不会让已经建好的索引跟着变 —— 而且不会报错，只会"常量说三种、
#   数据库只管一种"，于是应用层放行、数据库拒绝。
#
# 为什么 `pick` 不在里面：拣货是从货位往外拿，`to_location` 本来就是空的
# （出库发到哪里由发运决定，不占库位）。把它算进来的后果是把整仓库位标成
# "不可放货"，而且不报错 —— 只是整个立库全红。
#
# 为什么 `replenish` 必须在里面：补货是把货从储备位移到拣选位，拣选位从此
# 不能再放别的货 —— 和上架占位的后果完全一样。
# ⚠ 今天（2026-10-21 实测）库里 `replenish` 未完成任务 **0 条**，所以漏掉它
#   **不会报任何错**；等真有补货单那天，那个格子会在三维视图里显示"空闲"，
#   而实际上放不进去。白名单必须一次写全，不许等出错再补。
OPEN_INBOUND_TASK_TYPES = ("putaway", "move", "replenish")

# "未完成" = 还占着这个位子。
#   pending / assigned / running → 货还没落地，位子被锁定
#   done      → 货已落地，占用改由 Inventory.quantity 体现（不再算预占）
#   failed    → 执行失败、货没进去；但它**可以退回 pending 重试**，届时重新占位
#   cancelled → 人明确放弃
#
# ⚠ `running` **在**这个集合里，这一条是踩过坑才写下来的：
#   曾经有人建议"迁移前把冲突任务推到 running 就可以过约束了" —— 而 running
#   恰恰仍在条件内。实测（在存量数据上直接建索引）：
#       [assigned] 失败   [running] 失败   [done] 成功
#   把状态往前推一步是解除不了预占的，只有 done/failed/cancelled 才会释放。
OPEN_TASK_STATUSES = ("pending", "assigned", "running")


# 任务的状态流转。**这张表要回答"下一步该干什么"**，不只是记录到哪一步：
#   pending  → 还没人领，可以分配/执行/取消
#   failed   → **可以退回 pending 重派**（WMS 改货位后重试），这是"换货位"唯一的入口
#   其它终态 → 没有出口
# 写死成表而不是散在各处 if：状态机散开之后，早晚出现某条路径悄悄跳级，
# 而跳级不报错，任务会卡在一个谁也不处理的中间态。
TASK_TRANSITIONS = {
    TaskStatus.PENDING: {TaskStatus.ASSIGNED, TaskStatus.RUNNING,
                         TaskStatus.FAILED, TaskStatus.CANCELLED},
    TaskStatus.ASSIGNED: {TaskStatus.RUNNING, TaskStatus.FAILED,
                          TaskStatus.CANCELLED},
    TaskStatus.RUNNING: {TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED},
    TaskStatus.FAILED: {TaskStatus.PENDING, TaskStatus.CANCELLED},
    TaskStatus.DONE: set(),
    TaskStatus.CANCELLED: set(),
}


class WarehouseTask(TimestampMixin, OperatorMixin):
    """仓库作业任务 —— **WMS 与 WCS 的唯一交界**。

    ``executor`` 是这张表的核心
    --------------------------
    现在填 ``human:1``（人点"完成"），WCS 接上后填 ``wcs:CONV-01``（输送线执行）。
    **流程不变，只换执行者** —— 所以这里存的是"谁执行"的字符串协议，
    不给 WCS 单独建一套表，也不在代码里写死"这一步由人做"。

    ::

        human:<用户id>    人执行的（本轮只有这一种）
        wcs:<设备组/设备号>  设备执行（WCS 接上后才有）

    为什么 `from_location` 可空：上架没有起点（货在收货区，不在任何货位上）。
    给它编一个"收货区虚拟货位"会让库存落到一个假位置上，而账面看起来正常。

    为什么带 `inbound_line` 外键（比只有 source_no 多一个字段）
    --------------------------------------------------------
    上架是**按行**做的：一张入库单三行料，会生成三条任务，各自独立完成。
    只靠 ``source_no``（入库单号）回查不到"这条任务对应哪一行"，
    而回写"已上架数量"必须精确到行 —— 拿单号反查只能猜（取第一条？取数量相等的？）。
    所以宁可多一个外键：**能约束的关系，不要靠字符串匹配**。
    """

    task_no = models.CharField("任务号", max_length=64, unique=True)
    task_type = models.CharField("任务类型", max_length=16,
                                 choices=TaskType.choices,
                                 default=TaskType.PUTAWAY, db_index=True)
    source_type = models.CharField(
        "来源类型", max_length=32, blank=True,
        help_text="inbound_order / outbound_order / transfer_order")
    source_no = models.CharField("来源单号", max_length=64, blank=True,
                                 db_index=True)
    # 精确到行（见类注释：字符串指不到行）。
    # 入库/出库各一个外键，但**只有一个是非空的**：任务类型决定它挂在哪边。
    # 不为"通用单据行"再造一张中间表 —— 本轮只有两种，多一层抽象只会让
    # 查询多一次 join，而"哪个非空"是能一眼看懂的。
    inbound_line = models.ForeignKey(
        InboundOrderLine, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="入库单行", related_name="tasks")
    outbound_line = models.ForeignKey(
        "OutboundOrderLine", on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="出库单行", related_name="tasks")
    transfer_line = models.ForeignKey(
        "TransferOrderLine", on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="移库单行", related_name="tasks")

    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    quantity = models.DecimalField("数量", max_digits=14, decimal_places=3)
    unit = models.CharField("单位", max_length=16, default="个")
    batch_no = models.CharField("批次号", max_length=64, blank=True)
    #: 实称数量（2026-11-26 逐卷称重）：按替代单位收货时的**实际基本单位数量**。
    #
    # 为什么不能只用 `quantity` 表达：`quantity` 必须与单据单位同口径（"1 卷"），
    # 否则入库单行的 `putaway_qty`（已上架卷数）与 `received_qty`（已收卷数）
    # 就对不平，界面会显示"收了 3 卷、上架 287.5"。实重另存一列，两边各记各的。
    #
    # 库存落库时（`complete_warehouse_task`）优先用它，而不是按主数据换算率折算 ——
    # 因为每卷重量不同（catch weight），`MaterialUom.factor` 只是计划值。
    actual_qty = models.DecimalField(
        "实称数量", max_digits=14, decimal_places=3, null=True, blank=True,
        help_text="逐卷称重时的实际基本单位数量（如 1 卷实称 287.5 米）；空=按换算率折算")
    #: 逐卷实重明细（2026-11-26）：如 [287.5, 280, 291.5]，与数量是**总量**关系。
    #
    # 为什么不给每卷生成一条任务：`uniq_open_inbound_task_per_location` 约束
    # 规定"同一货位未完成的入库任务只能一条"（货位预占）。3 卷上同一个货位
    # 物理上也是排队搬，系统里就必须排队执行 —— 一次生成 3 条会当场撞约束。
    #
    # 所以：一个任务搬 N 卷（`quantity` = N 卷），`actual_qty` = 实称合计，
    # 每卷各自的重量记在这里。追溯"第 2 卷多重"查这个列表，不查任务条数。
    weights = models.JSONField(
        "逐卷实重", default=list, blank=True,
        help_text='如 [287.5, 280, 291.5]；空=未逐卷称重')

    from_location = models.ForeignKey(
        Location, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="起点货位", related_name="tasks_from")
    to_location = models.ForeignKey(
        Location, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="目标货位", related_name="tasks_to")

    status = models.CharField("状态", max_length=16, choices=TaskStatus.choices,
                              default=TaskStatus.PENDING, db_index=True)
    executor = models.CharField(
        "执行者", max_length=64, blank=True,
        help_text="human:<用户id> 或 wcs:<设备号>；空 = 还没分配。"
                  "WCS 接上时只换这个值，不改流程")
    started_at = models.DateTimeField("开始时间", null=True, blank=True)
    finished_at = models.DateTimeField("完成时间", null=True, blank=True)
    # 最近一次失败的故障码（WCS 上报）。为什么不只写在 remark 里：
    # 改派留痕要记"这次为什么改" —— 从一段中文备注里正则抠故障码，
    # 抠不到时不报错，只会留一条没有故障码的痕迹。
    fault_code = models.CharField("最近故障码", max_length=64, blank=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "仓库作业任务"
        verbose_name_plural = "仓库作业任务"
        ordering = ["-created_at"]
        constraints = [
            # ② 同一个目标货位上，**未完成的入库方向任务只能有一条**。
            #
            # 这就是"预占"，但**不新增一张预占表**：占用的判据本来就是"有一条
            # 未完成的任务指向它"。完成/取消时状态一变，条件不再命中，自动释放。
            # 一个机制办两件事（预占 + 并发保护），再造一张表就要保证两边同步 ——
            # 而同步失败不会报错，只会出现"表里没占、实际两条任务抢同一格"。
            #
            # ⚠ 2026-10-21 修：条件原来写死 `task_type="putaway"`，**漏了 move
            # 和 replenish**。后果实测：同一个货位上两条 pending 的 `move` 能
            # 同时存在（`putaway` 会被拦，`move` 不会）—— 而这个位子只会进一批货。
            #
            # 缺口是怎么暴露的：立库 `A-01-01-01-01` 上今天同时挂着
            #   WT-20261018-0005 putaway 60kg 与 WT-20261019-0002 move 5kg
            # 两条都是 pending。把条件扩成三类之后，这个存量冲突会让迁移当场
            # IntegrityError（已实测），所以迁移里必须先解冲突再加约束，
            # 不能靠人工改某一行 —— 换台机器冲突行不一定是它、也可能一条都没有。
            #
            # 为什么用常量而不是字面量：条件和服务层校验必须同一份，见
            # OPEN_INBOUND_TASK_TYPES / OPEN_TASK_STATUSES 的注释。
            models.UniqueConstraint(
                fields=["to_location"],
                condition=models.Q(task_type__in=OPEN_INBOUND_TASK_TYPES,
                                   status__in=OPEN_TASK_STATUSES),
                name="uniq_open_inbound_task_per_location"),
        ]

    def __str__(self):
        return f"{self.task_no} {self.get_task_type_display()} {self.status}"

    # ---------- 状态机 ----------
    def can_move_to(self, target):
        return target in TASK_TRANSITIONS.get(self.status, set())

    def move_to(self, target, actor="", save=True):
        """按状态机流转。非法流转直接抛，**不静默改成别处**。"""
        if not self.can_move_to(target):
            raise ValueError(
                f"任务 {self.task_no} 不能从「{self.get_status_display()}」"
                f"变成「{TaskStatus(target).label}」")
        self.status = target
        if target == TaskStatus.RUNNING and not self.started_at:
            self.started_at = timezone.now()
        if target == TaskStatus.DONE and not self.finished_at:
            self.finished_at = timezone.now()
        if save:
            self.save(update_fields=["status", "started_at", "finished_at",
                                     "updated_at"])
        return self


class TaskReassignLog(models.Model):
    """任务改派留痕（换货位 / 重派）。

    为什么单独一张表而不是在任务上存"上一次货位"：
    重派上限是 2 次、每次都要能回答"谁改的、为什么、从哪到哪" ——
    单字段只能存最后一次，而**第 1 次为什么改**恰恰是判断"这个货位是不是有问题"
    的依据。没有留痕的重派等于没发生，事后查不出这批货为什么换了位置。

    这是**事实记录**，只增不改：删任务时 PROTECT（CASCADE 会把证据一起删掉）。
    """

    task = models.ForeignKey(WarehouseTask, on_delete=models.PROTECT,
                             verbose_name="任务", related_name="reassign_logs")
    attempt = models.PositiveSmallIntegerField("第几次改派", default=1)
    old_location = models.ForeignKey(
        Location, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="原货位", related_name="+")
    new_location = models.ForeignKey(
        Location, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="新货位", related_name="+")
    reason = models.CharField("原因", max_length=256, blank=True)
    fault_code = models.CharField(
        "故障码", max_length=64, blank=True,
        help_text="WCS 上报的设备故障码；人改派时留空")
    created_by = models.ForeignKey("auth.User", null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField("时间", auto_now_add=True)

    class Meta:
        verbose_name = "任务改派留痕"
        verbose_name_plural = "任务改派留痕"
        ordering = ["task", "attempt"]

    def __str__(self):
        return f"{self.task.task_no}#{self.attempt}"


# ==================== 出库单（B2）====================
class OutboundBizType(models.TextChoices):
    SALES = "sales", "销售发货"
    ISSUE = "issue", "生产领料"
    RETURN_SUPPLIER = "return_supplier", "退供"
    ADJUST = "adjust", "盘亏"


class OutboundStatus(models.TextChoices):
    DRAFT = "draft", "草稿"
    CONFIRMED = "confirmed", "已确认"
    PICKING = "picking", "拣货中"
    DONE = "done", "已完成"
    CANCELLED = "cancelled", "已取消"


OUTBOUND_TRANSITIONS = {
    OutboundStatus.DRAFT: {OutboundStatus.CONFIRMED, OutboundStatus.CANCELLED},
    OutboundStatus.CONFIRMED: {OutboundStatus.PICKING, OutboundStatus.CANCELLED},
    OutboundStatus.PICKING: {OutboundStatus.DONE, OutboundStatus.CANCELLED},
    OutboundStatus.DONE: set(),
    OutboundStatus.CANCELLED: set(),
}


class OutboundOrder(TimestampMixin, OperatorMixin):
    """出库单（单据头）。

    和入库单对称，但**多一条更硬的校验**：出库不能出成负库存。
    入库多收只是多一笔；出库超发是**货没了账还在**，而且后续发货会一直
    "看起来有货" —— 这和"未检品不能进可用量"是同一类问题：
    账面对了、实物没有，且不报错。
    """

    order_no = models.CharField("出库单号", max_length=64, unique=True)
    biz_type = models.CharField("业务类型", max_length=16,
                                choices=OutboundBizType.choices,
                                default=OutboundBizType.ISSUE)
    source_no = models.CharField(
        "来源单号", max_length=64, blank=True, db_index=True,
        help_text="销售订单号 / 工单号；手工出库可留空")
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, verbose_name="出库仓",
        related_name="outbound_orders")
    status = models.CharField("状态", max_length=16,
                              choices=OutboundStatus.choices,
                              default=OutboundStatus.DRAFT, db_index=True)
    remark = models.CharField("备注", max_length=256, blank=True)
    confirmed_by = models.CharField("确认人", max_length=64, blank=True)
    confirmed_at = models.DateTimeField("确认时间", null=True, blank=True)

    class Meta:
        verbose_name = "出库单"
        verbose_name_plural = "出库单"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.order_no}（{self.get_status_display()}）"

    def can_move_to(self, target):
        return target in OUTBOUND_TRANSITIONS.get(self.status, set())

    def move_to(self, target, actor=""):
        if not self.can_move_to(target):
            raise ValueError(
                f"出库单 {self.order_no} 不能从「{self.get_status_display()}」"
                f"变成「{OutboundStatus(target).label}」")
        self.status = target
        if target == OutboundStatus.CONFIRMED:
            self.confirmed_by = actor or ""
            self.confirmed_at = timezone.now()
        self.save(update_fields=["status", "confirmed_by", "confirmed_at",
                                 "updated_at"])


class OutboundOrderLine(TimestampMixin):
    """出库单行。

    ``batch_no`` 留空 = **不指定批次**，拣货时按最简 FIFO 挑（见 wms/services.py）。
    ``from_location`` 留空 = 拣货时定。两个都留空是最常见的用法：
    开单的人不该知道货在哪个货位，那是仓储的事。
    """

    order = models.ForeignKey(OutboundOrder, on_delete=models.CASCADE,
                              verbose_name="出库单", related_name="lines")
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    unit = models.CharField("单位", max_length=16, default="个")
    plan_qty = models.DecimalField("计划出库", max_digits=14, decimal_places=3,
                                   default=0)
    picked_qty = models.DecimalField("已拣数量", max_digits=14, decimal_places=3,
                                     default=0)
    batch_no = models.CharField(
        "指定批次", max_length=64, blank=True,
        help_text="留空 = 不指定，拣货时按先进先出挑")
    from_location = models.ForeignKey(
        Location, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="来源货位", related_name="outbound_lines",
        help_text="留空 = 拣货时定")

    class Meta:
        verbose_name = "出库单行"
        verbose_name_plural = "出库单行"
        ordering = ["id"]

    def __str__(self):
        return f"{self.order.order_no}/{self.material_code}"


# ==================== 移库单（B3）====================
class TransferStatus(models.TextChoices):
    DRAFT = "draft", "草稿"
    CONFIRMED = "confirmed", "已确认"
    MOVING = "moving", "移库中"
    DONE = "done", "已完成"
    CANCELLED = "cancelled", "已取消"


TRANSFER_TRANSITIONS = {
    TransferStatus.DRAFT: {TransferStatus.CONFIRMED, TransferStatus.CANCELLED},
    TransferStatus.CONFIRMED: {TransferStatus.MOVING, TransferStatus.CANCELLED},
    TransferStatus.MOVING: {TransferStatus.DONE, TransferStatus.CANCELLED},
    TransferStatus.DONE: set(),
    TransferStatus.CANCELLED: set(),
}


class TransferOrder(TimestampMixin, OperatorMixin):
    """移库单：仓内/跨仓移位（线边 ↔ 立库、平库 ↔ 立库）。

    与入库/出库的区别：**两端都由人指定**。所以它不撞"自动找空位"那件事 ——
    上架要 WMS 选位置、移库不用，这也是它能排在 D 块之前做的原因。
    """

    order_no = models.CharField("移库单号", max_length=64, unique=True)
    source_no = models.CharField("来源单号", max_length=64, blank=True,
                                 db_index=True)
    from_warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, verbose_name="移出仓",
        related_name="transfer_outs")
    to_warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, verbose_name="移入仓",
        related_name="transfer_ins")
    status = models.CharField("状态", max_length=16,
                              choices=TransferStatus.choices,
                              default=TransferStatus.DRAFT, db_index=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "移库单"
        verbose_name_plural = "移库单"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.order_no}（{self.get_status_display()}）"

    def can_move_to(self, target):
        return target in TRANSFER_TRANSITIONS.get(self.status, set())

    def move_to(self, target, actor=""):
        if not self.can_move_to(target):
            raise ValueError(
                f"移库单 {self.order_no} 不能从「{self.get_status_display()}」"
                f"变成「{TransferStatus(target).label}」")
        self.status = target
        self.save(update_fields=["status", "updated_at"])


class TransferOrderLine(TimestampMixin):
    """移库单行。两端货位**都必填**（移库是"从 A 搬到 B"，人已经知道在哪）。"""

    order = models.ForeignKey(TransferOrder, on_delete=models.CASCADE,
                              verbose_name="移库单", related_name="lines")
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    unit = models.CharField("单位", max_length=16, default="个")
    plan_qty = models.DecimalField("计划移库", max_digits=14, decimal_places=3,
                                   default=0)
    moved_qty = models.DecimalField("已移库", max_digits=14, decimal_places=3,
                                    default=0)
    batch_no = models.CharField("批次号", max_length=64, blank=True)
    from_location = models.ForeignKey(
        Location, on_delete=models.PROTECT, verbose_name="移出货位",
        related_name="transfer_out_lines")
    to_location = models.ForeignKey(
        Location, on_delete=models.PROTECT, verbose_name="移入货位",
        related_name="transfer_in_lines")

    class Meta:
        verbose_name = "移库单行"
        verbose_name_plural = "移库单行"
        ordering = ["id"]

    def __str__(self):
        return f"{self.order.order_no}/{self.material_code}"


# ==================== 盘点 ====================
class CountScope(models.TextChoices):
    FULL = "full", "全盘"
    SAMPLE = "sample", "抽盘"
    CYCLE = "cycle", "动碰盘"


class CountStatus(models.TextChoices):
    DRAFT = "draft", "草稿"
    COUNTING = "counting", "盘点中"
    REVIEW = "review", "待审核"
    POSTED = "posted", "已过账"
    CANCELLED = "cancelled", "已取消"


# 盘点单的状态流转。**过账只能从"待审核"进**：
# 盘点是"把账改成实物"的动作，中间必须有一次**人对差异的确认**。
# 允许 draft/counting 直接过账，等于让"刚点开还没盘完的单"一次点击改掉全仓库存，
# 而它改完不报错、账面立刻变成新数 —— 事后连"当时盘的是多少"都查不到。
COUNT_TRANSITIONS = {
    CountStatus.DRAFT: {CountStatus.COUNTING, CountStatus.CANCELLED},
    CountStatus.COUNTING: {CountStatus.REVIEW, CountStatus.CANCELLED},
    CountStatus.REVIEW: {CountStatus.POSTED, CountStatus.COUNTING,
                         CountStatus.CANCELLED},
    CountStatus.POSTED: set(),          # 过账后是终态，不可再改
    CountStatus.CANCELLED: set(),
}


class StockCount(TimestampMixin, OperatorMixin):
    """盘点单（表头）。

    盘点与其它单据的根本区别：**它是唯一会直接改账面库存的单据**。
    入库/出库/移库都有"另一头"（供应商、客户、另一个库位）可以互相印证，
    而盘点的依据只有"人数出来的数" —— 所以它必须有：
      1. 明确的**范围**（全盘/抽盘/动碰盘），而不是"随便挑几行"；
      2. 过账前的人工确认（stats == REVIEW）；
      3. 过账后的不可改（POSTED 是终态），否则"改了什么"无从追溯。
    """

    count_no = models.CharField("盘点单号", max_length=64, unique=True)
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, verbose_name="盘点仓库",
        related_name="stock_counts")
    scope = models.CharField("盘点范围", max_length=16,
                             choices=CountScope.choices,
                             default=CountScope.FULL)
    status = models.CharField("状态", max_length=16,
                              choices=CountStatus.choices,
                              default=CountStatus.DRAFT, db_index=True)
    started_at = models.DateTimeField("开始时间", null=True, blank=True)
    finished_at = models.DateTimeField("完成时间", null=True, blank=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "盘点单"
        verbose_name_plural = "盘点单"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.count_no}（{self.get_status_display()}）"

    def can_move_to(self, target):
        return target in COUNT_TRANSITIONS.get(self.status, set())

    def move_to(self, target, actor=""):
        if not self.can_move_to(target):
            raise ValueError(
                f"盘点单 {self.count_no} 不能从「{self.get_status_display()}」"
                f"变成「{CountStatus(target).label}」")
        self.status = target
        self.save(update_fields=["status", "updated_at", "updated_by"])


class StockCountLine(TimestampMixin):
    """盘点明细（一行 = 一个货位上的一个批次）。

    ⚠ `batch_no` 必须在这一行里（比用户给的字段表多一个），理由：
    `Inventory` 的唯一键是 `(material_code, batch_no, location)`。
    同一货位上同物料可能有两个批次，只按 `(货位, 物料)` 出行会把它们并成一行，
    过账时按差异调整就会**改错批次** —— 而两个批次的实物是分开堆的。
    """

    count = models.ForeignKey(StockCount, on_delete=models.CASCADE,
                              verbose_name="盘点单", related_name="lines")
    location = models.ForeignKey(Location, on_delete=models.PROTECT,
                                 verbose_name="货位")
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    batch_no = models.CharField("批次号", max_length=64, blank=True)
    book_qty = models.DecimalField("账面数量", max_digits=14, decimal_places=3,
                                   default=0)
    # 空 = 还没盘。**不用 0 代替**：0 是"盘了，一件都没有"，
    # 两者在过账时完全不同（未盘的行不参与调整）。
    counted_qty = models.DecimalField("实盘数量", max_digits=14, decimal_places=3,
                                      null=True, blank=True)
    diff_qty = models.DecimalField("差异", max_digits=14, decimal_places=3,
                                   null=True, blank=True)
    unit = models.CharField("单位", max_length=16, default="个")
    counted_at = models.DateTimeField("盘点时间", null=True, blank=True)
    counted_by = models.CharField("盘点人", max_length=64, blank=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "盘点明细"
        verbose_name_plural = "盘点明细"
        ordering = ["location__code", "material_code", "batch_no"]

    def __str__(self):
        return f"{self.count.count_no}/{self.location.code}/{self.material_code}"

    @property
    def is_counted(self):
        return self.counted_qty is not None
