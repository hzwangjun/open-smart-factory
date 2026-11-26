"""公共层：请求上下文、通用混入、工具函数。

设计要点
--------
1. 所有跨 app 共享的基建放这里，业务 app 不互相 import。
2. ContextVar 承载"当前用户/可见车间"，供仓储做数据范围过滤。
   用 ContextVar 而非 threading.local：Django 的 async 视图与 Celery
   线程池下，threading.local 会串数据，ContextVar 不会。
"""

from contextvars import ContextVar

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from common.enums import Workshop, workshop_label

# ==================== 请求上下文 ====================
# 当前登录用户（None 表示匿名，如 Celery worker）
current_user: ContextVar = ContextVar("current_user", default=None)
# 当前用户可见的车间 code 集合；None = 不限（管理层），空集合 = 无任何车间
current_workshops: ContextVar = ContextVar("current_workshops", default=None)


class RequestContext:
    """一次请求的上下文快照，便于在 Celery 任务里显式重建"""

    def __init__(self, user=None, workshops=None):
        self.user = user
        self.workshops = workshops

    def apply(self):
        current_user.set(self.user)
        current_workshops.set(self.workshops)

    @classmethod
    def capture(cls):
        return cls(current_user.get(), current_workshops.get())


# ==================== 通用混入 ====================
class TimestampMixin(models.Model):
    """创建/更新时间戳"""

    created_at = models.DateTimeField("创建时间", auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        abstract = True


class OperatorMixin(models.Model):
    """记录创建人/最后修改人"""

    created_by = models.ForeignKey(
        "auth.User", verbose_name="创建人", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+")
    updated_by = models.ForeignKey(
        "auth.User", verbose_name="最后修改人", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+")

    class Meta:
        abstract = True


# ==================== 工具函数 ====================
def today():
    """本地日期（项目 TIME_ZONE = Asia/Shanghai）"""
    return timezone.localdate()


def now():
    return timezone.now()


def gen_no(prefix, last_no):
    """按前缀生成流水号：WO-20261016-0001

    last_no 为当前最大单号；为空时从 0001 开始。
    """
    d = today().strftime("%Y%m%d")
    if not last_no:
        seq = 1
    else:
        try:
            seq = int(str(last_no).rsplit("-", 1)[-1]) + 1
        except (ValueError, IndexError):
            seq = 1
    return f"{prefix}-{d}-{seq:04d}"


class NoSequence(models.Model):
    """单号序列表（单号并发安全的唯一依据）

    为什么必须有这张表（原缺陷）
    --------------------------
    原来的单号是 `SalesOrder.next_no()` 这样算的：
        last = 最大单号 → seq = last + 1 → 存库
    这是一个典型的 **check-then-act 竞态**：两个计划员同时点"新建订单"，
    都读到 last=SO-20261016-0003，都算出 0004，第二个人 insert 时撞 unique 约束，
    用户看到 500 "UNIQUE constraint failed"。
    单线程测试永远复现不了，一上线多人同时用就必炸。

    为什么"独立序列表"能解决
    ----------------------
    只靠 `select_for_update()` 锁业务表的最大单号是**锁不住的**：
    没有那一行时 select_for_update() 拿不到任何锁（间隙锁在 SQLite 上更是没有），
    两条 INSERT 依然是并发的。
    独立序列表的价值在于：保证 (prefix, day) 这一行**一定存在**
    （首次用 get_or_create 建出来），于是锁的是一个稳定的、确定存在的行。
    这就是所谓的"lock the gap row"—— 我们人为制造一行专门用来锁。

    next_seq() 必须在 transaction.atomic() 里调用（内部自带 atomic，
    嵌套是安全的 savepoint）。
    """

    prefix = models.CharField("前缀", max_length=16)
    day = models.CharField("日期", max_length=8)
    seq = models.PositiveIntegerField("当前序号", default=0)

    class Meta:
        verbose_name = "单号序列"
        verbose_name_plural = "单号序列"
        unique_together = [("prefix", "day")]
        ordering = ["prefix", "day"]

    def __str__(self):
        return f"{self.prefix}-{self.day}-{self.seq:04d}"

    @classmethod
    def next(cls, prefix):
        """原子地取下一个序号并返回格式化单号，如 WO-20261016-0001"""
        from django.db import IntegrityError, transaction

        day = today().strftime("%Y%m%d")

        def _bump():
            # get_or_create 先保证行存在（并发时 loser 会撞 IntegrityError），
            # 再 select_for_update 锁住它，读改写三步在同一个事务里完成。
            obj, _ = cls.objects.get_or_create(
                prefix=prefix, day=day, defaults={"seq": 0})
            locked = cls.objects.select_for_update().get(
                pk=obj.pk)
            locked.seq += 1
            locked.save(update_fields=["seq"])
            return locked.seq

        with transaction.atomic():
            try:
                seq = _bump()
            except IntegrityError:
                # 并发首次创建同一 (prefix, day)：让另一个事务创建，
                # 这里退到"再试一次"——此时行已存在，锁能正常拿到
                seq = _bump()
        return f"{prefix}-{day}-{seq:04d}"


def next_no(prefix):
    """并发安全的单号生成入口。业务代码一律用它，不要再自己 "最大单号+1"。"""
    return NoSequence.next(prefix)


def effective_over_delivery_rate(obj):
    """取「生效中的超交允收率(%)」，三级继承：工单 → 订单 → 产品 → 0。

    为什么需要继承（而不是每张单各填各的）
    -------------------------------------
    包装/薄膜行业的允收比例是**跟客户和产品走的**，不是跟某一张单走的：
      - 客户 A 长期允收 +5%，那 A 的每一张订单都该是 5；
      - 某张急单客户特批 +8%，只这一张特殊；
      - 产品档案里设 0，则默认严格按订单数量交付。
    如果三层各填各的，运维要维护几百个数字，且改一个客户的政策要改 N 张单。
    继承的语义就是"**从最具体的往回找，第一个非 0 的生效**"，
    0 表示"本层不表态、继续往上级找"，所以只有真正顶层（产品）才可能是 0。

    :param obj: SalesOrder / WorkOrder（任何带 over_delivery_rate 的对象）
    :return:    Decimal 百分比，0 表示完全不允许超交
    :raise ValueError: 上级属性不存在（只传了非单据对象时给出明确报错，
                       而不是静默返回 0 掩盖调用方写错对象的问题）

    为什么放在 common 而不是 om/services：
    R1（防超量转工单）在 om、R2（防超交发货）在 om、报表/序列化器在 om+mes 都要用。
    规则只有一份，所以放在谁都不依赖的 common 层。
    """
    from decimal import Decimal

    if obj is None:
        raise ValueError("effective_over_delivery_rate 需要传入单据对象")

    rate = getattr(obj, "over_delivery_rate", None)
    if rate is None:
        raise ValueError(
            f"{type(obj).__name__} 没有 over_delivery_rate 字段，无法计算超交率")
    if Decimal(str(rate)) > 0:
        return Decimal(str(rate))

    # 本层是 0（不表态）→ 沿归属链往上找：工单→订单→产品
    for field in ("sales_order", "product"):
        parent = getattr(obj, field, None)
        if parent is not None:
            return effective_over_delivery_rate(parent)

    return Decimal("0")


# ==================== 用户-车间 授权 ====================
class UserWorkshop(models.Model):
    """用户可见的车间（数据范围授权）

    为什么单独建表而不是把车间写死在角色里：
    现实中同一个人可能要管 2 个车间，且授权会随调岗变化。
    这张表让 Admin 可以直接维护，改完立即生效。
    """

    user = models.ForeignKey("auth.User", on_delete=models.CASCADE,
                             verbose_name="用户", related_name="workshop_scopes")
    workshop = models.CharField("车间", max_length=32,
                                   choices=Workshop.choices)

    class Meta:
        verbose_name = "用户车间授权"
        verbose_name_plural = "用户车间授权"
        unique_together = [("user", "workshop")]
        ordering = ["user", "workshop"]

    def __str__(self):
        return f"{self.user.username} → {workshop_label(self.workshop)}"


# ==================== 角色配置（菜单 / 车间范围 / 只读） ====================
class RoleProfile(TimestampMixin, OperatorMixin):
    """角色的**可维护部分**：菜单可见性、车间范围、是否只读（2026-11-12）。

    ## 为什么需要这张表 —— 一句话：`ROLES` 是代码字典，页面上建不出新角色

    角色的权限（`auth.Group.permissions`）本来就在数据库里，改起来没问题。
    但"这个角色能看到哪些菜单""能不能跨车间""是不是只读"，原先全部写在
    `dashboard/roles.py` 的 `ROLES` 字典里 —— 那是**代码**。于是页面上的
    「新增角色」只能是空壳：`ROLES.get("新角色名")` 返回 None，`user_profile()`
    里 `menus` 空 → 回落成 `["home"]`。**能建、能授权、但永远只看得见一个菜单**，
    而且不报错。这就是之前 `SysRoleViewSet.create` 被直接挡掉的真实原因。

    所以把这三样搬进数据库，`ROLES` 降级为「种子默认值」：
      · 表里有这一行 → **以行为准**（管理员在页面上改完立即生效）；
      · 表里没有     → 回落 `ROLES`，已有 11 个角色的行为一个字不变。

    这是和「立库外观下沉到库级」同一套口径（`AsrsRackAppearance`）：先有代码
    声明保证开箱可用，再由表记录覆盖，且**回落路径永不删**。

    ## 为什么按 name 关联，不建 Group 外键

    `ROLES` 的键是**角色名**，`UserWorkshop` 授权、演示账号的 role 参数、
    菜单白名单全按名字查。用外键就得先 `Group.objects.get(name=...)` 才能判定，
    而判据发生在**每个请求**（`resolve_workshops` 在中间件里跑）——
    多一次查询，还要处理"组被删了但配置行还在"的悬空态。
    名字本身就是这里的天然主键（`unique` 兜住重复）。

    ## 三个字段的语义（必须写清，否则会被误用）

    · `menus`      : 菜单 id 列表，取自 `dashboard.roles.MENUS`。空列表 = 什么都看不到
                     （比"不限"安全：新角色默认空，不会一建出来就能看全厂）。
    · `workshops`  : `None` = **不限车间**（管理层）；`[]` = 无任何车间；
                     `["w1"]` = 指定。⚠ 与 `ROLES` 同义，**存的是 code 不是名字**。
    · `readonly`   : 只读角色。写操作由服务端 `DenyReadonlyRoleWrites` 拦
                     （`READONLY_ROLES` 是代码里的固定集合，这里让它可配）。
    """

    name = models.CharField("角色名", max_length=64, unique=True)
    menus = models.JSONField("可见菜单", default=list, blank=True)
    # null=True 是语义的一部分：None 表示"不限车间"，与空列表（无车间）不同。
    # 不加 null 的话 JSONField 只能存 []，而 [] 在 ROLES 里恰恰是"什么车间都看不到" ——
    # 一存就变成"所有管理层被降级为无权限"，是静默的收权事故。
    workshops = models.JSONField("车间范围", null=True, blank=True, default=None)
    readonly = models.BooleanField("只读角色", default=False)
    note = models.CharField("说明", max_length=200, blank=True, default="")

    class Meta:
        verbose_name = "角色配置"
        verbose_name_plural = "角色配置"
        ordering = ["name"]

    def __str__(self):
        return self.name


# ==================== 部门 → 默认角色（预填模板） ====================
class DeptRoleTemplate(TimestampMixin, OperatorMixin):
    """某个部门的**默认角色**：新建账号时按部门一键预填（2026-11-12）。

    ## 它解决什么

    用户原话：「角色是手工新建，或者按部门自动新建默认角色（默认各个部门的人
    赋各个部门业务模块）」。前半句已经有了（`RoleProfile` 让角色可在页面新增）；
    后半句缺的是 **部门 → 该给哪几个角色** 这条知识 —— 它原先只存在人脑里。

    于是新建一个生产部的人，得先在脑子里过一遍"生产部该给哪几个角色"，
    再逐个去「追加角色」下拉里选。10 个部门 × 每次招人 = 反复抄同一份答案。

    ## 为什么按 `org_code` 关联，不建 OrgUnit 外键

    与 `RoleProfile` 按角色名关联同一条理由：`common` 是底座，`mdm` 在它之上
    （`mdm.models` 大量 import `common`）。建外键会让 `common` 反过来依赖 `mdm` ——
    迁移依赖链立刻成环，而依赖链成环的修法通常是"把表挪到 mdm"，
    那又会把"谁管理角色"这件事拆到两个 app 里。

    `OrgUnit.code`（如 `D-PROD`）是它自己的唯一锚点，且不会改名
    （改 code 等于断掉所有引用，界面上只会看到"部门没了"）。

    ## `roles` 存角色名，不存 Group 外键

    同 `RoleProfile`：角色名是 `ROLES` 的键、菜单白名单、演示账号参数的键。
    存名字还让"模板里写了一个不存在的角色"能在写入时校验出来，
    而不是变成一条指向已删组的悬空外键。

    ## 为什么空列表有意义

    `roles = []` 表示"这个部门确实没有对应的现成角色"（例如财务部、人事部 ——
    11 个角色里没有财务岗、人事岗）。这与"表里没这一行、回落到代码声明"
    是两回事：前者是**已知的缺口**，界面上该显示"暂无推荐角色"，
    而不是显示 `ROLES` 里可能存在的旧默认值。
    """

    org_code = models.CharField("部门编码", max_length=32, unique=True)
    roles = models.JSONField("默认角色", default=list, blank=True)
    note = models.CharField("说明", max_length=200, blank=True, default="")

    class Meta:
        verbose_name = "部门角色模板"
        verbose_name_plural = "部门角色模板"
        ordering = ["org_code"]

    def __str__(self):
        return f"{self.org_code} → {','.join(self.roles or [])}"


# ==================== 用户列表列顺序（个人偏好） ====================
class UserTablePref(models.Model):
    """用户在某页面保存的**列顺序 + 列宽**（个人偏好，跟着账号走）。

    用户原话："顺序是个人操作系统，应该存在服务端，跟着账号走。"
    （后来补了一句："列宽也跟账号走。"）

    ## 为什么列宽也要上服务端

    最初列宽存在浏览器 localStorage（`mesColW:<view>`），理由是"列宽是设备偏好"：
    这台电脑屏幕小、那台屏幕大，本来就该不一样。
    但实际用下来这条假设站不住 —— 用户调列宽调的是**信息密度**：
    「工单号」要能一眼看全、「备注」不想占半屏。这跟屏幕大小没关系，
    是这个人看这张表的方式。而且用户真实遇到的两个场景让 localStorage 很难受：
      · 换电脑 / 换浏览器 → 宽度全部回到默认，得重调一遍；
      · 清缓存 / 无痕窗口 / 前端发版换了 key → 同上，而且**没有任何提示**，
        用户只会觉得"这系统时好时坏"。
    所以列宽跟着账号走，和列顺序放在同一张表里。

    ## 为什么列宽和列顺序是**两个字段**，而不是一个复合对象

    看起来 `{"order": [...], "width": {...}}` 合成一个 dict 更"内聚"，
    但那会带来一个必然的并发 bug：
      · 用户可能只拖顺序不动宽度，也可能只调宽度不换顺序；
      · 合成一个对象后，任何一次保存都是**整体覆盖** ——
        前端必须先 GET 读回另一半再拼成完整对象提交；
      · 两个标签页（一个在拖顺序、一个在调宽度）同时保存时，
        后提交的那个会把另一半**覆盖成自己读到的旧值**，
        表现为"我刚调好的宽度自己变回去了"。
    分成两个字段后，每次保存只写自己那一半（SQL 的 UPDATE 只写指定列），
    两个标签页的写入互不干扰 —— 这与"col_order 不用 {view: order} 整行 JSON"
    是**同一个理由**：粒度和并发单元要对齐。

    ## 读取端怎么合并

    两个字段都可能为空（用户从没调过 / 只调过其中一个），读取时各自独立判断：
    `col_order` 为空 → 用代码里的默认顺序；`col_width` 为空 → 用 CSS 默认宽度。
    互不依赖，缺一个不影响另一个生效。

    ## 为什么存一个 prop 数组，而不是 (user, view, prop, seq) 明细表

    列是**代码里的常量**（前端 `PAGES[view].cols`），会随版本增删。
    明细表在"代码删了一列"时会留下孤儿行，在"代码加了一列"时又需要
    有人去补 seq —— 两边都得靠人工同步，而没人会记得同步。
    存一个有序的 prop 数组，读取时做交集补齐即可：
      · 数组里有、代码里没有的 → 丢掉（否则渲染出不存在的列）
      · 代码里有、数组里没有的 → 追加到末尾（否则新列永远不显示）
    这两条规则让"版本升级"变成纯前端逻辑，数据库完全不用管 ——
    生产上最常见的故障就是"升级后老用户的表格少了一列，且无法自愈"，
    这个设计从结构上排除了它。

    ## 为什么不用 JSONField 存整个 {view: order}

    那样一个用户一行，但**每改一个页面的顺序都要重写整行**：
    用户开了两个标签页（工单/派工单）各拖一次，后保存的会把先保存的覆盖掉，
    表现为"我刚调好的顺序自己变回去了"。
    一页一行的粒度才是正确的并发单元 —— 两个页面的写入互不干扰。

    ## 为什么不校验 prop 是否"真实存在"

    后端不知道前端每个页面有哪些列（那是 `static/js/app.js` 里的常量）。
    在后端再抄一份列清单 = 第二套事实来源，两边一定会不同步。
    所以后端只做**格式**校验（是字符串、不乱、不重复），
    语义上的"这列还在不在"交给读取方（前端）过滤。
    """

    user = models.ForeignKey("auth.User", on_delete=models.CASCADE,
                             related_name="table_prefs", verbose_name="用户")
    view = models.CharField("页面标识", max_length=32,
                            help_text="前端页面 key，取值同 dashboard/roles.py 的 MENUS")
    # default=list 而不是 default=dict：这里存的是**一列 prop 的顺序**，
    # 形状永远是数组。用 dict 会把"顺序"表达成"键的顺序"，
    # 而 JSON 对象的键顺序在 Python/浏览器里都不是契约（Python 3.7+ 保序，
    # 但 JS 对整数型键会重排），拿它当顺序用迟早出错。
    col_order = models.JSONField("列顺序", default=list, blank=True)
    # default=dict 而不是 list：列宽的形状是**映射** {"wo_no": 212, "product": 126}，
    # 键是列 prop、值是像素宽度。与 col_order 的差别不只是类型，
    # 是两者的语义：顺序是"一列一个位置"（有序数组），宽度是"一列一个值"（查表）。
    # 用数组存宽度就只能存 [212, 126, ...] 这种"靠下标对齐列"的形状，
    # 一旦代码里增删一列，所有下标整体错位、宽度全部串到别的列上 —— 且不会报错。
    col_width = models.JSONField("列宽", default=dict, blank=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "列表列顺序"
        verbose_name_plural = "列表列顺序"
        # 唯一约束是**最后一道防线**：upsert 走的是
        # "先 update，影响行数为 0 再 create" 的路径，两个请求同时到达时
        # 都可能判到"没有这一行"而各自 create —— 只有库上的唯一约束能挡住。
        # 应用层的 get_or_create 只能降低概率，挡不住并发。
        unique_together = [("user", "view")]
        ordering = ["user", "view"]

    def __str__(self):
        return (f"{self.user.username}@{self.view} "
                f"({len(self.col_order or [])} 列，"
                f"{len(self.col_width or {})} 个列宽)")


# ==================== 数据字典 ====================
# 为什么不直接用 enums.py 就够了
# ---------------------------
# enums.py 是**写死在代码里**的，改一个"单位"的显示名要改代码、重新部署；
# 而且枚举类无法被业务人员自助新增（比如客户临时要求加一个"万平方厘米"单位）。
# 数据字典把"可选值"从代码里搬进数据库：管理员在后台就能维护，
# 前端下拉框通过 GET /api/v1/common/dict/{code}/ 动态取，新增单位无需改代码。
#
# 为什么放在 common 而不是新建 app
# --------------------------------
# 字典是**全系统共享的基础配置**，与 UserWorkshop 属于同一层。
# 为两张小表单独开一个 app 反而增加 INSTALLED_APPS 与迁移的负担。

class DictType(models.Model):
    """字典类型（一类可选值的集合），如"单位""车间"

    is_system 的含义
    ----------------
    内置字典（seed_dicts 命令灌进来的那批）是**业务代码依赖**的：
    比如 workshop 字典删掉了，前端车间下拉框直接空白；
    movement_type 删掉了，新增流水时没有类型可选。
    所以内置字典**禁止删除**，只允许改显示名/排序/停用 ——
    停用（is_active=False）前端就取不到了，所以关键字典连停用都要慎用。
    业务方自建的字典不受此保护，可以随意增删。
    """

    code = models.CharField("字典编码", max_length=64, unique=True,
                            help_text="唯一标识，前端按它取数，如 workshop")
    name = models.CharField("字典名称", max_length=128)
    remark = models.CharField(max_length=256, blank=True)
    is_system = models.BooleanField("系统内置", default=False)

    class Meta:
        verbose_name = "字典类型"
        verbose_name_plural = "字典类型"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.name}"

    def active_items(self):
        """只返回启用中的字典项（前端下拉框用这个）。

        用方法而不是 property，是为了能在 Admin 的 list_display 里
        直接写成 active_items.count 而不会触发多余查询。
        """
        return self.items.filter(is_active=True)


class DictItem(models.Model):
    """字典项（一个具体的可选值）"""

    dict_type = models.ForeignKey(DictType, related_name="items",
                                  on_delete=models.CASCADE,
                                  verbose_name="字典类型")
    code = models.CharField("项编码", max_length=64)
    label = models.CharField("显示名", max_length=128)
    # 存库时用 value 还是用 code：留空表示"用 code"，
    # 适合 code 本身就是业务值的情况（枚举类基本都是这种）。
    # 单独留一列是为了应对"显示名和存储值不一样"的历史数据，
    # 比如某物料单位存 "1000PCS" 但显示 "千个"。
    value = models.CharField("存储值", max_length=256, blank=True)
    sort_no = models.PositiveIntegerField("排序", default=0)
    is_active = models.BooleanField(default=True)
    remark = models.CharField(max_length=256, blank=True)

    class Meta:
        verbose_name = "字典项"
        verbose_name_plural = "字典项"
        # 同一字典下项编码不能重复 —— 否则前端按 code 取值会有歧义
        unique_together = [("dict_type", "code")]
        ordering = ["dict_type", "sort_no", "id"]

    def __str__(self):
        return f"{self.dict_type.code}/{self.code} {self.label}"

    @property
    def real_value(self):
        """实际存储值：value 为空时退回 code。

        做成属性而不是在各处写 `item.value or item.code`，
        是为了让"空值回退"这条规则只存在一处，避免漏改。
        """
        return self.value or self.code


# ==================== 菜单布局 ====================
class MenuLayout(TimestampMixin, OperatorMixin):
    """全局菜单的**显示与排序**配置（单行，全系统一份）。

    ## ⚠ 它只影响"看得见 / 排在哪儿"，**不影响权限**

    这一句必须留着，因为拿它来收权是最自然也最危险的误用：
    把某个菜单 hidden 之后，接口依然可以被直接调用 —— 用户会得到
    "菜单看不见、但请求照样成功"的**假安全**。
    真正的权限边界仍然是 `dashboard/roles.py` 的 `ROLES[x]["menus"]`
    （决定这个角色有哪些菜单）与各 ViewSet 的 `permission_classes`。
    换句话说：
      * 删掉某角色的 menus 项  → 该角色真的没有这个功能（接口也会被拦）
      * 在菜单配置里 hidden   → 只是不在左侧栏显示（接口不受影响）

    ## 为什么是单行、不按用户/角色

    用户要的是"这套系统里哪些菜单现在用不上，先收起来"，
    是**全厂一套**的整理，不是每个人的个性化布局。
    按用户存会立刻产生"为什么我这里看得到、他看不到"的支持问题，
    而按角色存等于把权限配置拆成两份（这份还不生效）—— 那是最坏的一种。
    真要做个性化，应该新建模型并和权限体系一起设计，不是在这里加个 user 字段。

    ## 为什么 hidden / order 用 JSON 而不是多行表

    它们都是"菜单 key 的有序列表"，本质是一个数组；拆成多行需要
    position 字段 + 重排时全量更新（还容易重号）。JSON 一次读写，
    顺序天然保留。代价是"不能按 key 索引查询"—— 而这里从不按单个 key 查，
    永远是"取整份配置"，所以这个代价为零。
    """

    # 单行约束靠这个字段：它永远等于 1，且 unique。
    # 为什么不用"覆盖 save() 里把 pk 设成 1"那招：手动给 pk 赋值后 Django 会先
    # 按 UPDATE 走，库里没有这行时再退化成 INSERT —— 而那条插入路径不带
    # `auto_now_add` 的值，直接撞 `NOT NULL constraint failed: created_at`。
    # （第一版就是这么写的，`MenuLayout(...).save()` 当场报这个错。）
    # 用 unique 字段是数据库层兜底：谁想插第二行都会撞约束，**不会静默多出一份配置**。
    # 布尔 + unique = 真正只能有一行：第二行也是 True，必然撞唯一约束。
    # （用 unique 的整数字段不够：调用方写 slot=2 就能插进去第二行 —— 那正是
    #  "以为单行、其实可以多行"的典型漏洞，测试当场抓出来了。）
    singleton = models.BooleanField("单行标记", default=True, unique=True,
                                    editable=False)
    hidden = models.JSONField("隐藏的菜单", default=list, blank=True)
    order = models.JSONField("菜单顺序", default=list, blank=True)

    # ---- 改名（2026-10-22 用户要求）----
    # 只改**显示名**，菜单 id 一律不动。
    # ⚠ 这不是洁癖：id 是权限白名单（ROLES[x]["menus"]）、深链（#open_ai）、
    #   PAGES 键、以及各种断言的锚点。改名时动 id = 上面全部失效，
    #   而失效方式是"菜单消失"或"点进去空白"，不会报错。
    #
    # 键规则：
    #   "<菜单id>"        → 该二级菜单的显示名，例如 {"open_ai": "AI 接入配置"}
    #   "group:<原组名>"  → 该一级分组的显示名，例如 {"group:开放平台": "开放能力"}
    #   值留空 = 恢复该菜单/分组在代码里的原名（不存空字符串，直接删键）。
    titles = models.JSONField("名称覆盖", default=dict, blank=True)

    # ---- 一级分组顺序（2026-10-22 用户要求）----
    # 存**分组原名**的有序列表（不是 id：分组没有 id，它是 roles.py 里的字面量）。
    # 没列进来的分组按代码里的原始顺序排在后面 —— 这样新增分组不会凭空跑到最前。
    group_order = models.JSONField("分组顺序", default=list, blank=True)

    class Meta:
        verbose_name = "菜单布局"
        verbose_name_plural = "菜单布局"

    def __str__(self):
        return f"菜单布局(隐藏 {len(self.hidden)} 项)"

    @classmethod
    def load(cls):
        """取（必要时建）那一行配置。并发安全由 `slot` 的 unique 保证。"""
        obj, _ = cls.objects.get_or_create(
            singleton=True, defaults={"hidden": [], "order": []})
        return obj


# ==================== 品牌配置（单行） ====================
class SiteConfig(TimestampMixin):
    """品牌 / 版权信息（单行，全系统一份）。

    ## 为什么把它从模板里搬进数据库

    这一行文案原本**硬编码在三个地方**：`app/base.html` 的 `<title>`、
    侧边栏品牌块、页脚版权行。于是每次换品牌都要改模板 + 发版；
    更糟的是**漏改**：2026 年换品牌（旧名称 → Open Smart-Factory）时，
    `<title>` 改了、页脚漏了，页脚里那两个旧字一直留到这一轮
    （`dashboard/tests.py::test_app_renders_without_old_brand` 就是这次补的回归断言）。
    搬进数据库之后，"改品牌"是一次后台编辑，不是一次代码改动 ——
    没有改代码就没有漏改。

    ## 为什么是单行（而不是每个字段一张配置表 / 一个键值对表）

    品牌名和副标题、版权年份和后缀，是**一起读、一起显示**的一套东西。
    拆成 key-value 表（`name='brand_name'`）会带来两个问题：
      · 读取要 N 次查询或一次 IN 查询再拼字典，拼装逻辑会散到各处；
      · 后台编辑界面变成"一堆互不相干的输入框"，改的人不知道它们是一组。
    单行 + 明确字段，后台一屏就能改完，读取也是一次查询。

    ## 为什么 `save()` 里强写主键 = 1

    单例的经典做法是 `pk=1`：任何一次保存都落在同一行上，
    不存在"手滑新建了第二行"的可能（第二行的 pk 也是 1，会撞主键约束，
    数据库层直接拒绝）。这比"应用层判断有没有第二行"可靠 ——
    应用层的 check-then-act 在并发下挡不住。

    ⚠ `MenuLayout` 的注释里记过一条"手动给 pk 赋值会撞 created_at NOT NULL"，
    所以它改用了一个 unique 的布尔字段。**本轮在 Django 6.1 上实测那条不成立**：
    给 pk 赋值后走的是"先 UPDATE、影响 0 行再回退 INSERT"，
    回退的 INSERT 会给 auto_now_add 补上时间（实测 created_at 有值、行数 = 1）。
    既然最直接的写法能跑通，就不额外加一个只为凑唯一性的字段。

    ## 为什么不配 MEDIA_URL（logo 上传了怎么给浏览器看）

    `config/settings.py` 里**故意**没配 `MEDIA_URL`，原因是整个 media 目录里
    还有孪生场景的 .glb 模型文件，直接裸露成静态目录 = 任何人不登录就能拖走。
    但 logo 是**公开素材**（登录页未登录就要显示它），不能用带鉴权的接口。
    所以给它开了一个单独的、明确只服务 logo 的端点 `/brand/logo/`
    （见 `common/views.py::brand_logo`），并只放行图片扩展名。
    一句话：**不是"media 开门了"，是"brand/ 这一张图单独开了一扇小门"。**
    """

    # 单例主键：写死在模型上，避免各处再传 1 这个魔数
    SINGLETON_PK = 1

    brand_name = models.CharField("品牌名", max_length=64, default="Open Smart-Factory",
                                  help_text="出现在浏览器标题、侧边栏品牌块、页脚版权行")
    brand_subtitle = models.CharField("品牌副标题", max_length=64,
                                      default="智慧工厂平台",
                                      help_text="跟在品牌名后面的一句说明，如「智慧工厂平台」")
    copyright_year = models.PositiveSmallIntegerField("版权年份", default=2026)
    copyright_suffix = models.CharField(
        "版权后缀", max_length=64, default="智能制造一体化平台",
        help_text="版权行 = Copyright ©年份 品牌名 + 这一串后缀")
    # 用 FileField 而不是 ImageField：ImageField 会用 Pillow 校验"这是不是图片"，
    # 而 Pillow **不认 SVG** —— 本项目现有 logo（static/img/logo-mes.svg）就是 SVG，
    # 管理员上传同名格式会被表单直接拒掉（"Upload a valid image"），
    # 而 SVG 恰恰是这里最该支持的格式（矢量、深浅主题下都清晰）。
    # 代价是扩展名白名单要自己做：见 common/admin.py 的 SiteConfigForm.clean_logo
    # 和 common/views.py 的 _LOGO_TYPES（不白名单就可能被上传 .html 再被浏览器当网页执行）。
    logo = models.FileField("Logo 图", upload_to="brand/", blank=True, null=True,
                            help_text="留空则用内置的 static 图；支持 svg / png / jpg / webp / gif")
    logo_static = models.CharField(
        "内置 Logo 路径", max_length=128, default="/static/img/logo-mes.svg",
        help_text="没上传 logo 时用这张（相对站点根的静态路径，带 /static/ 前缀）")

    # ---- 报表口径（2026-10-30 加，不是品牌字段，但同样是"全厂一份的站点配置"）----
    #
    # 为什么把呆滞阈值放在 SiteConfig 而不是新开一张 ReportConfig 表：
    # 它是**单行、全厂一份、管理员改一次所有人可见**的配置 —— 与品牌信息同一类事物。
    # 为它单开一张只有一列的表，读写都要多一套 load()/权限/迁移，收益只在"归类好看"。
    # 代价是 SiteConfig 的 verbose_name 还叫「品牌配置」，字段多了之后名不副实；
    # 真要拆分时应该**整体**重命名（含后台菜单文案），而不是在这里先分叉出第二套配置表。
    #
    # 为什么上下限用 validators 而不是只在视图里夹取：
    # validators 会被 admin / 表单 / DRF 序列化器共同校验（一处声明、多处生效）；
    # 但 ⚠ **数据库层不校验**，`SiteConfig.objects.update(stale_days=0)` 照样能写进去，
    # 所以报表侧读出来还要自己夹一次（见 dashboard/reports.py::_site_stale_days）。
    # 两条防线都要有：validators 拦住"人填错"，报表侧夹取兜住"代码/脚本写错"。
    stale_days = models.PositiveSmallIntegerField(
        "呆滞天数阈值", default=30,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
        help_text="仓储报表判定'呆滞'的默认年龄：超过这几天没有出库算呆滞。"
                  "可被 URL 的 ?stale_days= 临时覆盖。")

    class Meta:
        verbose_name = "品牌配置"
        verbose_name_plural = "品牌配置"

    def __str__(self):
        return f"{self.brand_name} {self.brand_subtitle}".strip()

    @property
    def title(self):
        """浏览器标题 / 悬停提示用的一整串：品牌名 · 副标题"""
        return f"{self.brand_name} · {self.brand_subtitle}".strip(" ·")

    @property
    def copyright_text(self):
        """页脚版权行：Copyright ©2026 Open Smart-Factory 智能制造一体化平台

        为什么用 `©` 字符而不是 HTML 实体 `&copy;`：
        这个值会被模板 `{{ site.copyright_text }}` 输出，而 Django 的自动转义
        会把 `&` 转成 `&amp;` —— 页面上就会原样显示 "&copy;" 四个字。
        直接写 `©` 字符，自动转义对它无副作用，浏览器也不需要实体。
        （标题、副标题是用户填的，所以整行仍然过自动转义 —— 不能为了 © 关掉转义。）
        """
        parts = [f"Copyright ©{self.copyright_year}", self.brand_name,
                 self.copyright_suffix]
        return " ".join(p for p in parts if p)

    def save(self, *args, **kwargs):
        """强制单行：主键永远是 1（见类注释"为什么 save() 里强写主键"）。"""
        self.pk = self.SINGLETON_PK
        return super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        """取（库里没有就建默认）那一行。

        ⚠ 不要在各处写 `SiteConfig.objects.first()` / `.get(pk=1)`：
        空库时 first() 返回 None（模板里 `{{ site.brand_name }}` 静默变空字符串），
        get() 直接抛 DoesNotExist（页面 500）。空库一定会发生 ——
        新部署、测试库、误删之后第一次访问就是空库。
        所以唯一入口是这个方法：**取不到就建一条默认的**。
        """
        obj, _ = cls.objects.get_or_create(pk=cls.SINGLETON_PK)
        return obj


# ==================== 键值配置（SystemSetting）====================
class SystemSetting(TimestampMixin, OperatorMixin):
    """业务模块的键值配置（**不是**品牌那种"一屏一起读"的配置）。

    为什么另建一张表，而不塞进 ``SiteConfig``
    --------------------------------------
    ``SiteConfig`` 的类注释明确**反对** key-value：品牌名/副标题/版权
    是"一起读、一起显示"的一整套东西，拆成 key-value 会让读取要拼字典、
    后台变成一堆互不相干的输入框。这条判断对品牌成立，但对"彼此无关、
    会不断增加、由各业务模块自己读"的配置不成立 —— 比如
    "质检从哪一天开始执行"，它跟品牌没有任何关系，也不该为了它
    去改 ``SiteConfig`` 的字段（那是给展示层用的单行配置）。

    所以分工写清：
      · ``SiteConfig``    —— 站点级、单行、整屏一起编辑的**展示**配置；
      · ``SystemSetting`` —— 业务模块各自的开关/阈值/日期，按 key 取一次。

    ## key 必须带模块前缀

    如 ``mes.qc_go_live_date``。不带前缀的 key 半年后没人知道是谁在用、
    能不能删 —— 而删错的后果通常**不报错**：模块读不到 key 就走了默认值，
    页面看起来一切正常。

    ## value 统一存字符串

    日期存 ISO（``2026-10-31``）、布尔存 ``1``/``0``、数字存十进制文本。
    为什么不加 ``value_type`` 列：类型再存一份，读取方还得再解析一次，
    等于两份真相。类型信息放在 key 的常量定义处（见 ``mes/qc_config.py``），
    谁读谁负责转换，转不动就报错而不是静默取默认值。

    ## 为什么要有进程内缓存

    "质检上线日"在每次报工/每次渲染待检清单时都会被读（见
    ``mes/qc_config.go_live_date()``）。不缓存就是每次一次 SQL。
    缓存在写入/删除时清空（见下面的 ``save`` / ``delete``）——
    ⚠ 多进程部署（gunicorn 多 worker）下，别的进程的缓存要等一次写操作
    或重启才刷新；本项目是单进程 dev server，够用，但**别把这条当通用做法**。
    """

    key = models.CharField("配置键", max_length=64, unique=True)
    value = models.CharField("值", max_length=512, blank=True)
    label = models.CharField("名称", max_length=64, blank=True)
    remark = models.CharField("说明", max_length=200, blank=True)

    class Meta:
        verbose_name = "系统配置"
        verbose_name_plural = "系统配置"
        ordering = ["key"]

    def __str__(self):
        return f"{self.key}={self.value}"

    def save(self, *args, **kwargs):
        result = super().save(*args, **kwargs)
        clear_setting_cache()
        return result

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        clear_setting_cache()
        return result


# 进程内缓存：{key: value}。只在被读到/写过时增删（见 SystemSetting 的注释）
_SETTING_CACHE = {}


def clear_setting_cache():
    """清空配置缓存（写入/删除后必须调用；也用于测试之间互不影响）。"""
    _SETTING_CACHE.clear()


def get_setting(key, default=None):
    """读一个配置（字符串）。**库里没有或为空 → 返回 default**。

    为什么"空字符串"也当成没配：后台手滑存了个空串，读取方拿到 ""
    再去做日期解析会抛异常/变成 1970；而"没配"是**明确有默认值**的语义。
    """
    if key in _SETTING_CACHE:
        cached = _SETTING_CACHE[key]
        return default if cached in (None, "") else cached
    row = (SystemSetting.objects.filter(key=key)
           .values_list("value", flat=True).first())
    _SETTING_CACHE[key] = row
    return default if row in (None, "") else row


def set_setting(key, value, user=None, label=None, remark=None):
    """写一个配置（存在则改，不存在则建）。返回该行。

    ``value`` 一律转成字符串存；``None`` 存成空串（= 取消配置）。
    """
    defaults = {"value": "" if value is None else str(value)}
    if label is not None:
        defaults["label"] = label
    if remark is not None:
        defaults["remark"] = remark
    if user is not None and getattr(user, "pk", None):
        defaults["updated_by"] = user
    obj, created = SystemSetting.objects.update_or_create(
        key=key, defaults=defaults)
    if created and user is not None and getattr(user, "pk", None):
        obj.created_by = user
        obj.save(update_fields=["created_by"])
    return obj


class PermissionAuditEvent(models.Model):
    actor = models.CharField(max_length=150)
    action = models.CharField(max_length=16)
    target_type = models.CharField(max_length=24)
    target_id = models.CharField(max_length=64)
    target_name = models.CharField(max_length=150)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


# ==================== 指标定义与快照（2026-11-17；原「运营分析」页的数据层） ====================
#
# 运营分析页已于 2026-11-20 整页下线，但这两张表**不跟着删**：TOC 大屏
# （dashboard/production_screen.py）直接读 MetricSnapshot，`refresh_ops_metrics`
# 命令仍在写。表的来历与"为什么只留数据层"见 dashboard/ops_analytics.py 模块头。
#
# 为什么放 common 而不是 dashboard：
#   · dashboard/models.py 文件头明令「聚合层不定义任何业务模型」（早期孤儿模型的教训）；
#   · 指标定义是**平台级元数据**（跨 MES/WMS/WCS/RCS/设备/视觉/供胶 7 源共用），
#     放 common 才不会被某个业务 app 独占，也符合「common 放跨 app 基建」的定位。
#
# 为什么不存明细：工单/出入库/设备状态各读各的原表，这里只存**算好的指标**。
# 存明细会立刻变成"第二个事实来源"，两个口径对不上时没人能解释。

class MetricSource(models.TextChoices):
    """七源白名单。**一个指标只允许一个来源**（分母同源规则，契约 §4.1）。

    枚举写死在这里而不是让表单随便填：允许填多个源，就会出现
    「MES 产量 ÷ 视觉检测数」那种两个数都对、比值没意义的指标，且不报错。
    """
    MES = "mes", "制造执行系统（MES）"
    WMS = "wms", "仓储管理系统（WMS）"
    WCS = "wcs", "仓储控制系统（WCS）"
    RCS = "rcs", "机器人控制系统（RCS）"
    DEVICE = "device", "设备数采（Device acquisition）"
    VISION = "vision", "视觉系统（Vision inspection）"
    GLUE = "glue", "集中供胶（Central glue supply）"


class MetricTier(models.TextChoices):
    """三档：谁、站多远、能点到什么，见契约 §5。"""
    L1 = "L1", "实时态（工程师 0.5 m）"
    L2 = "L2", "班次态（车间主任 2 m）"
    L3 = "L3", "日周态（厂长 8 m）"


class MetricOrigin(models.TextChoices):
    """快照的数据来源（数据血缘）——**只为了能安全地删**。

    为什么必须有这一列（2026-11-18，真实缺陷）：
    `seed_ops_analytics_demo --reset` 原本用 `MetricSnapshot.objects.all().delete()`
    清旧演示数据。同一个函数往上 6 行，删设备/物模型时是用
    `filter(code__startswith="OPSA-")` 保护过的 —— 两种做法并存说明那是疏漏。
    后果：任何人在**有真实采集数据的库**上跑一次 `--reset`，会静默清空全部
    真实快照（不报错、事后回滚不了、日志只写"清理旧 demo"）。

    修法不是"小心一点"，是把"哪些行是我写的"变成模型里的事实：
    种子命令写 `seed`，采集写 `collect`，人工写 `manual`。reset 只准删 `seed`。
    这样"误删"从**依赖记性**变成**依赖 WHERE 条件** —— 记性会失效，WHERE 不会。

    ⚠ 存量行一律视为 `collect`（0018 迁移的 default）：迁移时库里已有的行
    分不清是谁写的，按"真实数据"对待是唯一安全的方向 —— 多留一行只是留脏数据，
    少留一行就是丢事实。

    ⚠⚠ 但 0018 把 `collect` 同时做成了**字段 default**，这是错的（2026-11-19 修）：
    字段 default 管的是"写入方没填时兜底填什么"，不是"存量行填什么"。两者被混成
    同一个值之后，种子命令漏写 `origin=` 时，34,416 条演示数据全部自称"真实采集"，
    于是 `data_mode` 报 `live`、质量告警照响、率值照算 —— **而且不报错**。
    默认值必须是 `unknown`：它只能表达"写入方没声明"，绝不能替数据断言"这是真的"。
    """
    SEED = "seed", "演示种子"
    ACCEPTANCE = "acceptance", "验收演示"
    COLLECT = "collect", "采集/真实"
    MANUAL = "manual", "人工录入"
    UNKNOWN = "unknown", "来源未确认"


class MetricDefinition(models.Model):
    """指标定义：口径的**唯一**落点。

    `formula` 存白名单标识（如 `ratio`、`duration`、`count`），**不存表达式**。
    与 `FieldMapping.transform` 同一条理由：存可求值表达式等于给能编辑这个字段
    的人服务端代码执行能力。真正的算法在 `dashboard/ops_analytics.py` 的
    `refresh_metric_snapshots()` 里按标识分派（同文件里供页面用的聚合函数
    已随页面下线删除）。
    """
    code = models.CharField("指标编码", max_length=64, unique=True,
                            help_text='如 vision.escape_rate；全局唯一，快照按它关联')
    name = models.CharField("指标名称", max_length=128)
    source_system = models.CharField("来源系统", max_length=32,
                                     choices=MetricSource.choices)
    formula = models.CharField("算法标识", max_length=32, default="ratio",
                               help_text="白名单：ratio / duration / count / throughput")
    unit = models.CharField("单位", max_length=16, blank=True)
    tier = models.CharField("档位", max_length=16, choices=MetricTier.choices,
                            default=MetricTier.L2)
    refresh_sec = models.PositiveIntegerField("刷新周期（秒）", default=300)
    owner = models.CharField("口径负责人", max_length=64, blank=True)
    description = models.TextField("口径说明", blank=True,
                                   help_text="分子/分母来源必须写清，否则两个数永远对不上")
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        verbose_name = "指标定义"
        verbose_name_plural = "指标定义"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} ({self.name})"


class MetricSnapshot(models.Model):
    """指标快照：分钟/小时粒度的一个数。

    `sample_count=0` 与 `value=0` **必须能区分**：
      · value=0         = 真的没发生（漏检率 0% 是好事）
      · sample_count=0  = 系统没上报（同样显示 0% 会得出完全错误的结论）
    界面据此显示「无数据」而不是「0」。这是本表最不能省的一列。
    """
    metric = models.ForeignKey(MetricDefinition, on_delete=models.CASCADE,
                               related_name="snapshots", verbose_name="指标")
    bucket_at = models.DateTimeField("时间桶起点", db_index=True)
    # scope_key 约定："ALL" 全厂 / "LINE-01" 产线 / "DEV-xxx" 机台 / "WO-xxx" 工单
    scope_key = models.CharField("范围键", max_length=64, db_index=True,
                                 help_text="ALL / LINE-xx / DEV-xxx / WO-xxx")
    value = models.DecimalField("数值", max_digits=18, decimal_places=4,
                                null=True, blank=True)
    sample_count = models.PositiveIntegerField("样本数", default=0)
    completeness = models.DecimalField("数据完整度", max_digits=5, decimal_places=4,
                                       default=1,
                                       validators=[MinValueValidator(0), MaxValueValidator(1)])
    # 数据血缘：见 MetricOrigin 的注释（这一列存在的**唯一**目的是让 reset 能安全删除）
    #
    # ⚠ default 为什么必须是 `unknown`，不能是 `collect`：
    #   默认值不是"合理的默认值"，是**写入方漏填时的兜底**。兜底只能兜到"不确定"，
    #   不能兜到"真实"。写成 `collect` 等于让模型替调用方断言"这数是真的"——
    #   漏一个 kwarg 就凭空造出一条"真实采集数据"，而且不抛异常、没有日志、
    #   事后也无从分辨（34,416 条演示数据就是这么变成 live 的）。
    #   兜到 `unknown` 的代价是：漏填的演示数据在界面上显示为"来源未确认"，
    #   看得见、查得出、改得动；兜到 `collect` 的代价是：假数据冒充真实数据进
    #   KPI 和告警，且**没有任何信号提示它不可信**。前者是可见的降级，后者是静默的污染。
    origin = models.CharField(
        max_length=16, default=MetricOrigin.UNKNOWN, choices=MetricOrigin.choices,
        db_index=True, verbose_name="数据来源",
        help_text="seed=种子命令写入；acceptance=验收演示；collect=真实采集；"
                  "manual=人工录入；unknown=写入方未声明来源。"
                  "默认值只能表达\"不知道\"，不能替数据断言真伪。reset 只允许删 seed")
    created_at = models.DateTimeField("写入时间", auto_now_add=True)

    class Meta:
        verbose_name = "指标快照"
        verbose_name_plural = "指标快照"
        ordering = ["-bucket_at", "metric_id", "scope_key"]
        constraints = [
            models.UniqueConstraint(
                fields=["metric", "bucket_at", "scope_key"],
                name="uniq_metric_bucket_scope"),
        ]
        indexes = [
            models.Index(fields=["scope_key", "bucket_at"]),
        ]

    def __str__(self):
        return f"{self.metric.code}@{self.scope_key} {self.bucket_at:%m-%d %H:%M}={self.value}"
