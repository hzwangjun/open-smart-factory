"""轻量项目管理（PM）：项目 / 项目成员 / 工作项。

这个模块只回答一个问题：**周会上谁卡在哪。**
（所以它宁可少表达，也不做"看起来齐全但每个字段都空"的表。）

三张表（不是四张、也不是六张）
==============================
    PmProject        项目      容器：编码 / 名称 / 客户 / 整体起止 / 负责人
    PmProjectMember  项目成员  谁能看、谁能改
    PmWorkItem       工作项    阶段 / 任务 / 子任务 / 里程碑，靠 kind + parent 区分

协作层（P0，四张表，见 ``docs/pm_p0_spec.md``）
===============================================
    PmComment        评论      工作项下的讨论（作者才能改/删自己的）
    PmRaci           分工      R/A/C/I 四档，**一条工作项最多一个 A**
    PmDependency     依赖      FS / SS / FF 三种 + 不成环
    PmLabel          标签      **全局**标签（跨项目共用）

为什么「里程碑」不单独建表
------------------------
"里程碑"在项目管理里就是"一个日期 + 一个名字"。单独建一张表之后，
负责人 / 状态 / 优先级 / 进度 这四个字段在里程碑行上必然全空 ——
空字段不等于"灵活"，它只是让每一次读取都要先判断"这个字段对它有没有意义"。
用 ``kind='milestone'`` 表达，零工期由**数据库约束**保证
（见 ``Meta.constraints`` 里的 ``pm_item_milestone_same_day``）：
里程碑被填成 3 天，甘特上就会多出一条"横条"，而那条横条背后没有任何人做过事。

为什么「阶段」也不单独建表
------------------------
同上：阶段有自己的子项，用 ``parent`` 自关联就能表达；它的进度由子项平均
（见 ``pm/services.py::progress_map``），不需要自己的列。

为什么要单独一张成员表，而不复用车间授权（``common.scope.scoped()``）
------------------------------------------------------------------
项目常常**跨车间**（打样在研发、淋膜在淋膜车间、制袋在制袋车间）。
按车间过滤会让"跨车间项目"在一半人眼里只剩一半任务 —— 而那是 PM 最常见的形态。
人的归属是"被拉进这个项目"，不是"被车间划进来"，两者是**不同维度**。
裁决见 ``report/pm_module_spec.md`` §4.2。

    ⚠ 因此：PM 模块的 queryset **不使用** ``common.scope.scoped()``。
      只有在"展示工单信息"那一步，才复用 ``mes.scoping.visible_work_orders()``
      （工单可见性是车间维度的事，那是它的正确归属）。

时间一律用 ``DateField``（天），不用 ``DateTimeField``
--------------------------------------------------
理由：项目经理的心智是"这周做完"，不是"下午 3 点开始"。代价是与排产的
分钟级粒度要换算一次，而那一步只在**展示**时做，不落库。
附带好处：``DateField`` 不含时间，也就不存在"跨时区/夏令时错一天"这类问题。

与 MES 的关系：只读，绝不回写
---------------------------
PM 的时间是**意图**（PM 自己排的），排产的时间是**分配**（算法排的）。
意图不写进分配，分配不写进意图。本模块的任何 ``save()`` 都不会碰
``mes.WorkOrder`` / ``mes.DispatchList`` 的 ``plan_start/plan_end``。
契约见 ``report/pm_workorder_anchor_contract.md`` §2.3。
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import TextChoices

from common.models import OperatorMixin, TimestampMixin


# ==================== 常量 ====================
# 评论正文上限（字）。为什么有上限：一条评论超过 5000 字就不是"讨论"了，
# 而是"文档"（那应该写进工作项描述或附件）。没有上限的话，
# 一条粘贴进来的日志会把整个评论区撑爆，而这种输入几乎总是误操作。
COMMENT_MAX_LENGTH = 5000

# 标签颜色的有限白名单。理由见 ``PmLabel`` 类注释：
# 前端把它拼进 class 名和 style，自由字符串 = XSS 与样式注入。
LABEL_COLORS = ("blue", "green", "yellow", "orange", "red", "purple", "gray")


# ==================== 枚举 ====================
# 全部用 TextChoices（与 mes.WoStatus / om.OrderStatus 同风格）：
# 值存字符串而不是 1/2/3，好处是直接查库、看日志、看接口都能读懂，
# 不会出现"3 到底是暂停还是作废"要靠翻 choices 猜的情况。
class ProjectStatus(TextChoices):
    """项目状态机（6 个值）。

    合法转移定义在 ``pm/services.py::PROJECT_TRANSITIONS`` —— **不放在模型上**，
    因为它是业务规则、要返回中文文案，且必须由服务层统一拦（前端可以绕过）。
    """

    PLANNING = "planning", "规划中"
    ACTIVE = "active", "进行中"
    PAUSED = "paused", "已暂停"
    CLOSING = "closing", "收尾中"
    CLOSED = "closed", "已关闭"
    CANCELLED = "cancelled", "已取消"


class ItemStatus(TextChoices):
    """工作项状态机（5 个值）。

    ⚠ 与 ``ProjectStatus`` **刻意分开**：项目"收尾中"和任务"阻塞"是两套语义，
    共用一套枚举会让两边的合法转移互相污染（"任务能不能 paused"这种问题
    本来不该存在）。
    """

    TODO = "todo", "待开始"
    DOING = "doing", "进行中"
    BLOCKED = "blocked", "阻塞"
    DONE = "done", "已完成"
    CANCELLED = "cancelled", "已取消"


class WorkItemKind(TextChoices):
    """工作项的三种形态。

    · ``stage``     阶段：项目下的一级条目，**进度由子项平均**，不能有 parent；
    · ``task``      任务：真正要干的活，可以有 parent（阶段或任务）；
    · ``milestone`` 里程碑：零工期（start == finish），只能挂在项目或阶段下。
    """

    STAGE = "stage", "阶段"
    TASK = "task", "任务"
    MILESTONE = "milestone", "里程碑"


class MemberRole(TextChoices):
    """项目角色：决定"能看"还是"能改"。

    viewer 只读、member 能改**自己负责的**任务、owner 能改整个项目。
    粒度这么定的理由：PM 的权限是"按项目"的，不是"按模型"的，
    所以不用 Django 的 object-level permission（那要引入新的依赖），
    一张成员表就够，而且界面上能直接展示"谁在这个项目里"。
    """

    OWNER = "owner", "负责人"
    MEMBER = "member", "成员"
    VIEWER = "viewer", "只读"


class Priority(TextChoices):
    """工作项优先级。

    为什么要有优先级：工作项一旦超过 20 条，"我的任务"就变成一堆待办，
    而 PM 每天真正要看的只有"最上面那几条"。优先级是给这个队列排序用的
    **唯一**信号（不加"紧急度"之类的第二个维度 —— 两个维度就会互相打架）。

    ⚠ ``default="none"`` 而不是"medium"：默认值应该表达"没填"，
    而不是替人做一个中等优先级的决定（那会让"高"看起来像常态）。
    """

    URGENT = "urgent", "紧急"
    HIGH = "high", "高"
    MEDIUM = "medium", "中"
    LOW = "low", "低"
    NONE = "none", "无"


class RaciRole(TextChoices):
    """RACI 四档（谁参与、谁拍板）。

    · ``r`` 执行人 —— 干活的人；
    · ``a`` 责任人 —— **唯一对结果负责的人**，一条工作项最多一个；
    · ``c`` 咨询   —— 事前要问他的人；
    · ``i`` 知会   —— 事后告诉他的人。

    为什么要有 ``a`` 且只允许一个：多负责人 = 责任稀释。
    三个人的任务，出事时三个人都说"我以为是他"（见 ``docs/pm_plane_gap.md`` 判断二）。
    """

    R = "r", "执行人"
    A = "a", "责任人"
    C = "c", "咨询"
    I = "i", "知会"


class DependencyType(TextChoices):
    """依赖的三种类型。

    为什么**不做** SF（开始-完成）：SF 在工程交付里几乎没有真实用例
    （"B 开始后才能结束 A"），而它会让环检测的复杂度翻倍（见
    ``docs/pm_plane_gap.md`` 判断三）。真出现时用 FS 反着建即可。
    """

    FS = "fs", "完成-开始"
    SS = "ss", "开始-开始"
    FF = "ff", "完成-完成"


# ==================== 项目 ====================
class PmProject(TimestampMixin, OperatorMixin):
    """项目。

    为什么继承两个 Mixin 而不是自己写 created_at/created_by：
    与 ``SalesOrder`` / ``WorkOrder`` 保持同一套审计口径。全项目只有一套，
    报表、导出、排障都按这两个字段说话；再造一套就会出现"PM 的创建时间和
    别的地方不一样"这种没人能解释的偏差。
    """

    code = models.CharField(
        "项目编码", max_length=32, unique=True,
        help_text="人要拿它口头沟通，所以必填且唯一")
    name = models.CharField("项目名称", max_length=128)

    # 可空 = 内部项目（没有客户）。PROTECT 与 om.SalesOrder.customer 一致：
    # 客户一旦被项目引用就不许删，只能停用（is_active=False）——
    # 删掉客户会让项目页上的"客户"变成空白，而空白看起来只是"忘了填"。
    customer = models.ForeignKey(
        "om.Customer", verbose_name="客户", null=True, blank=True,
        on_delete=models.PROTECT, related_name="pm_projects")

    status = models.CharField(
        "项目状态", max_length=16, choices=ProjectStatus.choices,
        default=ProjectStatus.PLANNING, db_index=True)

    # 天级计划（见模块头"时间一律用 DateField"）。可空是因为签合同前
    # 常常只有"大概三季度"这种信息，逼着填一个精确日期等于造数据。
    plan_start = models.DateField("计划开始", null=True, blank=True)
    plan_finish = models.DateField("计划完成", null=True, blank=True,
                                   db_index=True)
    actual_finish = models.DateField("实际完成", null=True, blank=True)

    # 可空 = 未指派。**刻意不给默认值**（不自动填当前用户）：
    # 默认填人等于造一个假的责任人 —— 界面上看不出"这是系统替我填的"。
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="项目负责人",
        null=True, blank=True, on_delete=models.PROTECT,
        related_name="pm_projects_owned")

    remark = models.TextField("备注", blank=True)

    # 项目 ↔ 销售订单是**多对多**（用户已拍板"一项目多订单"）：
    # 一个客户的年度项目常含 5 张订单，把订单做成一对多会让第 2 张订单
    # 无处安放。这张 M2M 只用来"生成交付里程碑"和"详情页列关联订单"，
    # 它不是一个权限维度，也不会把订单的金额摊进项目。
    sales_orders = models.ManyToManyField(
        "om.SalesOrder", verbose_name="关联销售订单", blank=True,
        related_name="pm_projects")

    class Meta:
        verbose_name = "项目"
        verbose_name_plural = "项目"
        ordering = ["-created_at"]
        indexes = [
            # 列表默认按状态分组 / 甘特按 plan_finish 取区间 —— 两种查询形状
            # 不同，所以建两个单列索引，而不是一个 (status, plan_finish)
            # 复合索引（复合索引对"只有 plan_finish 范围"的查询用不上）。
            models.Index(fields=["status"]),
            models.Index(fields=["plan_finish"]),
        ]

    def __str__(self):
        return f"{self.code} {self.name}"

    def clean(self):
        """保存前不变式：计划完成不得早于计划开始。

        为什么这条要放模型层而不是序列化器：admin、shell、seed 脚本、
        将来的 Excel 导入**都不经过序列化器**。而"负工期"的坏法是不报错的 ——
        甘特上它画成一条反向条，多数渲染器干脆不画，界面上看起来像任务消失。
        """
        if self.plan_start and self.plan_finish \
                and self.plan_finish < self.plan_start:
            raise ValidationError({
                "plan_finish": "计划完成不能早于计划开始",
            })

    def save(self, *args, **kwargs):
        """先跑不变式再落库。

        为什么 ``save()`` 里调 ``clean()``：Django 的约定是 ``full_clean()``
        由调用方自己决定要不要跑，而"调用方"在本项目里包括十几个入口。
        把不变式钉在 ``save()`` 上，就没有任何一个入口能绕过去 ——
        这正是"静默写入非法数据"最有效的堵法。
        """
        self.clean()
        return super().save(*args, **kwargs)


# ==================== 项目成员 ====================
class PmProjectMember(TimestampMixin):
    """项目成员（谁能看 / 谁能改）。

    ``(project, user)`` 唯一：一个人在一个项目里只能有一个角色。
    不给多角色叠加 —— 叠加之后"他是 owner 还是 viewer"要靠优先级表判断，
    而优先级表一旦写错，表现是"该能改的人改不了"或"该只读的人能改"。
    """

    project = models.ForeignKey(
        PmProject, verbose_name="项目", on_delete=models.CASCADE,
        related_name="members")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="成员",
        on_delete=models.CASCADE, related_name="pm_memberships")
    role = models.CharField(
        "项目角色", max_length=16, choices=MemberRole.choices,
        default=MemberRole.MEMBER)

    class Meta:
        verbose_name = "项目成员"
        verbose_name_plural = "项目成员"
        ordering = ["project", "role", "id"]
        constraints = [
            models.UniqueConstraint(fields=["project", "user"],
                                    name="pm_member_unique_per_project"),
        ]
        indexes = [models.Index(fields=["user", "project"])]

    def __str__(self):
        return f"{self.project_id}:{self.user_id}:{self.role}"


# ==================== 工作项 ====================
class PmWorkItem(TimestampMixin, OperatorMixin):
    """工作项：阶段 / 任务 / 子任务 / 里程碑。

    层级上限：``项目 → 阶段 → 任务 → 子任务``（子任务不再有子任务）。
    理由不是"数据库做不到"，而是再深一层，人在界面上找东西的成本就超过
    用它管理带来的收益；真要更细，应该用任务清单（检查项）而不是继续分层。
    这条由 ``clean()`` 里的第 4 条不变式守住。
    """

    project = models.ForeignKey(
        PmProject, verbose_name="所属项目", on_delete=models.PROTECT,
        related_name="items")
    # 空 = 项目下的一级条目（阶段，或直接挂在项目下的任务）
    parent = models.ForeignKey(
        "self", verbose_name="上级工作项", null=True, blank=True,
        on_delete=models.CASCADE, related_name="children")

    kind = models.CharField(
        "类型", max_length=12, choices=WorkItemKind.choices,
        default=WorkItemKind.TASK)

    title = models.CharField("标题", max_length=160)
    description = models.TextField("描述", blank=True)

    status = models.CharField(
        "状态", max_length=16, choices=ItemStatus.choices,
        default=ItemStatus.TODO, db_index=True)

    # ---- 优先级（P0 协作层）----
    # db_index=True：「我的任务」按优先级排序是高频查询，
    # 而"我的任务"本来就是这个模块最常打开的页面。
    priority = models.CharField(
        "优先级", max_length=8, choices=Priority.choices,
        default=Priority.NONE, db_index=True)

    # 标签是**全局**的（不按项目隔离）—— 理由见 PmLabel 的类注释。
    labels = models.ManyToManyField(
        "PmLabel", verbose_name="标签", blank=True, related_name="items")

    # 空 = 未指派（显形为"未指派"，不默认填项目经理 —— 见 PmProject.owner 注释）
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="负责人", null=True, blank=True,
        on_delete=models.PROTECT, related_name="pm_items")

    # ---- 计划 / 实际时间：天级（见模块头说明）----
    # ``actual_*`` 由**人**填（"这件事做完了"），不从 MES 自动推：
    # 实测 126 张派工单里 actual_start 空 94 张，用它补 PM 的实际时间
    # 等于用 1/4 的样本伪造全量 —— 而缺的那 3/4 看起来只是"还没开始"。
    plan_start = models.DateField("计划开始", null=True, blank=True)
    plan_finish = models.DateField("计划完成", null=True, blank=True)
    actual_start = models.DateField("实际开始", null=True, blank=True)
    actual_finish = models.DateField("实际完成", null=True, blank=True)

    # ---- 进度：**唯一来源**，见 services.progress_map ----
    # 这里存的是**手工值**。挂了工单时它不参与展示（改为由工单派生并只读），
    # 之所以还留着这一列而不是删掉：任务可能先手工填、后来才挂上工单，
    # 或者反过来（工单被作废后回到手工）。删列会让"摘掉工单"这个动作
    # 顺手把历史进度清零。
    progress = models.PositiveSmallIntegerField(
        "进度(%)", default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text="0–100。挂了工单时该项只读，由工单完工数量派生")

    # ---- 工单点（双 FK，互斥）----
    #
    # 强引用用 FK：任务的存在意义就是"跟踪这张单"，所以单据被删时必须**阻止**
    # （PROTECT），而不是级联删掉项目计划，更不是留一个悬空引用 ——
    # 悬空引用的表现是甘特上一条没有名字的条，且不会报任何错。
    #
    # work_order：仅 task 用（一次生产的最小完整单位，也是 PM 与 MES 唯一的稳定接点）
    # sales_order：仅 milestone 用（交付里程碑 = "某张订单在某天要交付"）
    #
    # ⚠ 两者**不得同时非空**（数据库约束 pm_item_single_anchor + clean()）：
    #   "任务属于 A 单，却挂在 B 单的工单上" 会让界面上两个地方各显示一半，
    #   而且都不报错。
    work_order = models.ForeignKey(
        "mes.WorkOrder", verbose_name="关联生产工单", null=True, blank=True,
        on_delete=models.PROTECT, related_name="pm_items")
    sales_order = models.ForeignKey(
        "om.SalesOrder", verbose_name="关联销售订单", null=True, blank=True,
        on_delete=models.PROTECT, related_name="pm_items")

    # 工序级锚点：**弱引用**，故意不建 FK。
    # 判据：强引用用在"删了它任务就没有意义"的对象上（单据）；
    # 弱引用用在"删了它任务仍然成立"的对象上（工序模板会被改版/重排）。
    # 工艺路线改版后这个号可能指向别的工序，所以展示时要拿
    # (work_order.route, step_seq) 去核名字，核不上显示「工序 #3（已失效）」，
    # 而不是留空 —— 留空会被读成"这道任务没指定工序"。
    step_seq = models.PositiveIntegerField(
        "工序序号", null=True, blank=True,
        help_text="弱引用：工序模板改版后可能失效，展示时需核对名称")

    sort = models.PositiveIntegerField(
        "排序", default=0, help_text="同层手工顺序（PM 会说'这条放前面'）")

    # 关闭时间用 DateTime（**审计时间，不是业务日期**）：业务日期是天级，
    # 但"什么时候点的完成"必须精确到秒，否则两个同一天完成的任务没法排序。
    closed_at = models.DateTimeField("关闭时间", null=True, blank=True)

    block_reason = models.CharField(
        "阻塞原因", max_length=200, blank=True,
        help_text="status=blocked 时必填：没有原因的阻塞在周会上解释不清")

    class Meta:
        verbose_name = "工作项"
        verbose_name_plural = "工作项"
        ordering = ["sort", "id"]
        indexes = [
            # 渲染树的唯一查询形状
            models.Index(fields=["project", "parent", "sort"]),
            # 我的工作台（跨项目看"我要做的 / 快超期的"）
            models.Index(fields=["status", "plan_finish"]),
        ]
        constraints = [
            # ① 里程碑不占工期：起止必须同一天。
            #    为什么用数据库约束而不是只在前端校验：里程碑被填成 3 天，
            #    甘特上会多出一条横条，而那条横条背后没有任何人做过事。
            models.CheckConstraint(
                condition=(~models.Q(kind="milestone")
                           | models.Q(plan_start__isnull=True)
                           | models.Q(plan_finish__isnull=True)
                           | models.Q(plan_start=models.F("plan_finish"))),
                name="pm_item_milestone_same_day",
                violation_error_message="里程碑不能跨天：起止必须是同一天",
            ),
            # ② 进度必须落在 0–100（PositiveSmallInteger 只挡了负数）。
            models.CheckConstraint(
                condition=(models.Q(progress__gte=0)
                           & models.Q(progress__lte=100)),
                name="pm_item_progress_0_100",
                violation_error_message="进度必须在 0 到 100 之间",
            ),
            # ③ 双 FK 互斥：工单点只能有一个来源。
            models.CheckConstraint(
                condition=~(models.Q(work_order__isnull=False)
                            & models.Q(sales_order__isnull=False)),
                name="pm_item_single_anchor",
                violation_error_message=(
                    "不能同时关联生产工单和销售订单：一条工作项只有一个工单点"),
            ),
            # ④ 工序序号必须有工单：有工序没工单 = 甘特上无处安放的孤儿任务。
            models.CheckConstraint(
                condition=(~models.Q(step_seq__isnull=False)
                           | models.Q(work_order__isnull=False)),
                name="pm_item_step_requires_wo",
                violation_error_message=(
                    "填了工序序号就必须关联生产工单，否则这条任务对不上任何工序"),
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()}:{self.title}"

    # ---------- 不变式 ----------
    def clean(self):
        """四条保存不变式（违反一律 ``ValidationError`` + 中文原因）。

        为什么是四条而不是更多：这四条对应四种"不报错但会被看错"的坏数据。
        其余校验（必填、长度）交给字段定义与序列化器，不在这里重复 ——
        重复的校验最后一定会分叉（一处改了另一处忘改）。

        1. ``work_order`` / ``sales_order`` 不得同时非空；``step_seq`` 非空
           必须有 ``work_order`` —— 见字段注释；
        2. ``kind=milestone`` 必须有 ``sales_order`` 或至少有 ``plan_start``，
           且**起止必须同一天**（里程碑不占工期）；
        3. 有 ``parent`` 时必须与子项**同项目**（跨项目的父子会让
           "这个项目有哪些任务"永远算不全，而且不报错）；
        4. ``parent`` 的层级规则：task 的 parent 只能是 stage / task，
           stage 不得有 parent，里程碑不能有下级，最多三层。
        """
        errors = {}

        # ① 双 FK 互斥
        if self.work_order_id and self.sales_order_id:
            errors["sales_order"] = (
                "不能同时关联生产工单和销售订单：一条工作项只有一个工单点")

        # ①bis 工序序号必须有工单
        # 数据库也有同名约束（pm_item_step_requires_wo），但那抛的是
        # IntegrityError → 前端只能看到"数据已存在或正在被使用"，
        # 完全对不上"我填了个工序号"这件事。所以这里先判一次，给中文。
        if self.step_seq is not None and not self.work_order_id:
            errors["step_seq"] = (
                "填了工序序号就必须关联生产工单，否则这条任务对不上任何工序")

        # ② 里程碑必须有锚点，且**不能跨天**
        if self.kind == WorkItemKind.MILESTONE:
            if not self.sales_order_id and not self.plan_start:
                errors["plan_start"] = (
                    "里程碑必须关联销售订单或填写计划开始日期，"
                    "否则它在甘特上没有位置")
            if (self.plan_start and self.plan_finish
                    and self.plan_start != self.plan_finish):
                # 这一条数据库也有约束（pm_item_milestone_same_day），
                # 但走数据库抛的是 IntegrityError，翻译出来只有一句
                # "数据已存在或正在被使用" —— 用户完全看不懂。
                # 所以在模型层再判一次，给的是能直接显示的中文。
                errors["plan_finish"] = "里程碑不能跨天"

        # ③ 父子必须同项目
        if self.parent_id and self.parent.project_id != self.project_id:
            errors["parent"] = "上级工作项必须属于同一个项目"

        # ④ 层级规则
        if self.kind == WorkItemKind.STAGE and self.parent_id:
            errors["parent"] = "阶段是项目下的一级条目，不能再有上级工作项"
        if self.parent_id and self.kind != WorkItemKind.STAGE:
            parent_kind = self.parent.kind
            if parent_kind == WorkItemKind.MILESTONE:
                errors["parent"] = "里程碑不能有下级工作项"
            elif parent_kind == WorkItemKind.TASK:
                # task → task 只允许一层（子任务不再有子任务）
                if self.parent.parent_id:
                    errors["parent"] = (
                        "层级最多到「项目 → 阶段 → 任务 → 子任务」，"
                        "子任务不能再有下级")

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self._state.adding and self.status == ItemStatus.DONE \
                and not self.closed_at:
            # 补关闭时间：审计列不能靠调用方记得填（忘了就是永久空值，
            # 而空值在报表上是"没关闭"，与实际相反）。
            from django.utils import timezone as _tz
            self.closed_at = _tz.now()
        self.clean()
        return super().save(*args, **kwargs)


# ==================== 协作层：评论 / 分工 / 依赖 / 标签 ====================
class PmComment(TimestampMixin):
    """工作项下的评论。

    为什么**不建** ``is_deleted`` 软删：Plane 的删除是真删。
    软删会让"评论数"和"实际可见评论数"两个数不一致 ——
    而这种不一致在页面上看不出来（列表照常渲染，只有某个角标差 1）。
    改为"作者可删自己的，非作者不可删"，删了就是没了。
    评论不是审计对象，内容不值得留痕。

    ``item`` CASCADE / ``author`` PROTECT 的理由**分开写**：
    · item CASCADE —— 工作项删了，评论留着没有意义
      （它是这条工作的上下文，没有上下文的评论只是几句悬空的话）；
    · author PROTECT —— 人员离职不等于评论作废，
      更不该让"删人"变成"级联删掉他写过的所有讨论"。
    """

    item = models.ForeignKey(
        PmWorkItem, verbose_name="工作项", on_delete=models.CASCADE,
        related_name="comments")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="作者",
        on_delete=models.PROTECT, related_name="pm_comments")
    body = models.TextField(
        "正文",
        validators=[MaxLengthValidator(COMMENT_MAX_LENGTH,
                                       message=f"评论内容不能超过 {COMMENT_MAX_LENGTH} 字")])

    class Meta:
        verbose_name = "评论"
        verbose_name_plural = "评论"
        # 严格按时间升序：讨论是线性的，倒序会让"谁先说的"变成要靠猜的
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["item", "created_at"])]

    def __str__(self):
        return f"{self.item_id}:{self.author_id}"

    def clean(self):
        """正文去空白后不能为空、且不能超长。

        为什么钉在模型层而不是只靠序列化器：admin、shell、seed 脚本、
        将来的 Excel 导入**都不经过序列化器**。而空评论的坏法是不报错的 ——
        列表上多一行空白，点进去什么都没有。

        ⚠ 长度为什么要在这里再判一次：字段上的 ``MaxLengthValidator``
        只在 ``full_clean()`` 时跑，而本项目把不变式钉在 ``save()`` 上
        （``save()`` 只调 ``clean()``，不调 ``full_clean()``）——
        所以只在字段上挂校验器的话，超长正文会**静悄悄地存进去**。
        两处用同一个常量，不会分叉。
        """
        errors = {}
        text = self.body or ""
        if not text.strip():
            errors["body"] = "评论内容不能为空"
        elif len(text) > COMMENT_MAX_LENGTH:
            errors["body"] = f"评论内容不能超过 {COMMENT_MAX_LENGTH} 字"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)


class PmRaci(TimestampMixin):
    """工作项的角色分工（R / A / C / I）。

    为什么用 ``unique(item, user, role)`` 而不是 ``unique(item, user)``：
    这是**数据库能表达的最小约束**（"一个人在一个工作项的同一个角色只能一条"）。
    "一个人在一个工作项只能有一个角色"（规则 R3）是**跨行**规则，
    数据库表达不了 → 放服务层（见 ``pm/services.py::set_raci``）。
    分两层是因为数据库约束挡得住并发，服务层挡得住"半套分工"。

    ⚠ ``pm_raci_single_accountable``（最多一个 A）是**部分唯一索引**：
    为什么必须放 DB 而不是只靠服务层"先查再插"——两个并发请求各插一个 A 时，
    服务层的"先查再插"会双双通过，出现两个 A。
    而"两个 A"= 没有责任人 = 这正是我们要防的那件事。
    """

    item = models.ForeignKey(
        PmWorkItem, verbose_name="工作项", on_delete=models.CASCADE,
        related_name="raci")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="成员",
        on_delete=models.PROTECT, related_name="pm_raci")
    role = models.CharField("角色", max_length=8, choices=RaciRole.choices)

    class Meta:
        verbose_name = "分工"
        verbose_name_plural = "分工"
        ordering = ["item", "id"]
        constraints = [
            models.UniqueConstraint(fields=["item", "user", "role"],
                                    name="pm_raci_unique_per_item_user_role"),
            # 最多一个 A（条件唯一索引）。name 必须 ≤ 30 字符（Oracle 限制）
            models.UniqueConstraint(fields=["item"], condition=models.Q(role="a"),
                                    name="pm_raci_single_accountable"),
        ]
        indexes = [models.Index(fields=["item", "role"])]

    def __str__(self):
        return f"{self.item_id}:{self.user_id}:{self.role}"


class PmDependency(TimestampMixin):
    """工作项之间的依赖（FS / SS / FF）。

    方向语义（前端按这个画箭头）：
    · ``from_item`` 完成/开始 → ``to_item`` 才能开始/完成；
    · 界面上"被我依赖" = ``from_item`` 是别人（这条是 ``to_item``）；
    · 界面上"依赖我"   = ``to_item`` 是别人（这条是 ``from_item``）。

    两个 FK 都是 CASCADE：工作项没了，依赖关系也就没有意义了
    （留着就是一条悬空引用，而悬空引用不会报错，只会让甘特少画一根线）。
    """

    from_item = models.ForeignKey(
        PmWorkItem, verbose_name="前置工作项", on_delete=models.CASCADE,
        related_name="deps_out")
    to_item = models.ForeignKey(
        PmWorkItem, verbose_name="后置工作项", on_delete=models.CASCADE,
        related_name="deps_in")
    dep_type = models.CharField(
        "依赖类型", max_length=8, choices=DependencyType.choices,
        default=DependencyType.FS)

    class Meta:
        verbose_name = "依赖"
        verbose_name_plural = "依赖"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["from_item", "to_item", "dep_type"],
                                    name="pm_dependency_unique_triple"),
        ]
        indexes = [
            models.Index(fields=["from_item", "dep_type"]),
            models.Index(fields=["to_item", "dep_type"]),
        ]

    def __str__(self):
        return f"{self.from_item_id}->{self.to_item_id}:{self.dep_type}"


class PmLabel(TimestampMixin):
    """标签（**全局**，不按项目隔离）。

    为什么全局而不是项目级：用户会跨项目看"我的任务"（``/api/pm/my/`` 已存在），
    如果标签按项目隔离，同一个"外协"标签在 5 个项目里是 5 个不同的标签，
    跨项目统计"哪些标签的任务积压最多"就做不了。
    全局标签 + 项目内使用，既保证跨项目聚合，
    又不需要"全局标签管理员"这套额外权限。

    ``color`` 用**有限白名单**（blue/green/yellow/orange/red/purple/gray），
    不允许自由字符串 —— 前端要把它拼进 class 名和 style，
    自由字符串 = XSS 与样式注入。白名单在模型层 ``clean()`` 校验。
    """

    name = models.CharField("标签名", max_length=32, unique=True)
    color = models.CharField("颜色", max_length=16, default="blue")

    class Meta:
        verbose_name = "标签"
        verbose_name_plural = "标签"
        ordering = ["name"]

    def __str__(self):
        return self.name

    def clean(self):
        """颜色必须在白名单内。

        为什么放模型层：admin 与将来的导入脚本都不经过序列化器，
        而一个 ``color="red; background:url(...)"`` 会在前端被拼进 style。
        """
        errors = {}
        if self.color not in LABEL_COLORS:
            errors["color"] = "颜色只能是：{}".format("、".join(LABEL_COLORS))
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

