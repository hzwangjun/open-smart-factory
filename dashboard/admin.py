"""Unfold 后台注册 + 自定义首页数据回调 + 菜单徽标。

越权修复说明
------------
dashboard_callback 与 badge_pending_orders 原来都是裸 `Model.objects`，
是车间数据泄露的**第二个入口**（第一个是 dashboard/views.py 的 dashboard_summary）。
车间主任进 /admin/ 首页，KPI 和"最近订单"列出来的全是全厂数据，
而且菜单上"销售订单"的待排产徽标数字也是全厂的 —— 用户会以为全厂都压在自己身上。

改法与 dashboard/views.py 完全一致：一律走 common.scope.scoped()。
WorkshopScopeMiddleware 已经把当前用户可见车间写进 ContextVar，
这里不需要再从 request 反推，直接 scoped() 即可，口径与 API 端一致。
"""

import logging
from types import SimpleNamespace

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import NON_FIELD_ERRORS
from django.db.models import Count, Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

# 2026-10-25 换回 unfold：基类用 unfold 的，后台才有它的筛选面板与 inline 行为。
from unfold.admin import ModelAdmin

logger = logging.getLogger(__name__)

from common.scope import scoped
# 达成率等"两处都要显示"的指标，算法只在 metrics.py 里写一份（见该文件头）
from dashboard.metrics import achievement_by_unit
from mes.models import (DispatchList, IllegalTransition, QualityRecord,
                        ReportRecord, WorkOrder)
from mdm.models import (Bom, BomSelectionRule, Characteristic, LotStatus,
                        Machine, MaterialLot, MaterialUom, ProcessRoute,
                        ProcessStep, Product, WorkCalendar, WorkCenter,
                        WorkshopMachineType)# 坐标校验**只有一份**（A05）：后台表单和将来的 CSV 导入命令（A07）都调它。
# 千万不要在本文件里再写一套 if 判断 —— 两份判据必然漂移，而漂移不报错。
from mdm.pos_validation import (FIELD_LABELS, format_problem, show_value,
                                split_by_severity, validate_pos)
from om.models import Customer, SalesOrder, Supplier


# ==================== 车间数据范围混入 ====================
class WorkshopScopedAdmin(ModelAdmin):
    """按当前用户可见车间过滤后台列表（越权修复第三层）。

    为什么后台列表也必须过滤
    ----------------------
    只改首页 KPI 是"半截修复"：车间主任进 /admin/ 后，
    首页 KPI 显示 3 张工单，点进「生产工单」列表却看到全厂 42 张 ——
    数据反而更容易泄露（列表带完整字段）。
    ModelAdmin.get_queryset() 是后台所有列表 + 字段自动补全 + 变更表单的唯一取数口，
    在这里统一收口，就不用去每个 Admin 里各写一遍。

    子类只需声明车间字段路径：
        scoped_workshop_path = "workshop"              # 模型自带 workshop
        scoped_workshop_path = "product__workshop"     # 经关联路径（销售订单）

    对超管/管理层无影响：scoped() 在可见车间为 None 时直接返回全量。
    """

    scoped_workshop_path = "workshop"

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if not self.scoped_workshop_path:
            # 子类自己收口（如报工/质检：经"工单是否可见"过滤，走子查询）。
            # 返回**未过滤**的 qs 是刻意的：基类不知道子类怎么过滤，
            # 随便挑一条路径（比如 model 自带的 workshop）会过滤错且不报错。
            return qs
        return scoped(qs.model, self.scoped_workshop_path)


# ==================== 内联 ====================
class ProcessStepInline(admin.TabularInline):
    model = ProcessStep
    extra = 1
    fields = ["seq", "name", "workshop", "work_center", "std_hours",
              "std_rate", "qc_required"]


class BomInline(admin.TabularInline):
    model = Bom

    # Bom 现在有**两个**指向 Product 的外键：product（所属产品）与
    # material（子件）。不指定 fk_name，admin 无法判断"从哪个 FK 反查本 inline"，
    # 直接报 admin.E202 并让 `manage.py check` 失败 —— 而 check 失败会连带
    # 让 `manage.py test` 起不来。所以这里必须钉死 "product"。
    fk_name = "product"

    extra = 1
    fields = ["material_code", "material_name", "quantity", "loss_rate",
              "unit", "level"]


class ReportInline(admin.TabularInline):
    model = ReportRecord
    extra = 0
    fields = ["seq", "step_name", "qty", "good_qty", "scrap_qty",
              "operator", "reported_at"]
    readonly_fields = ["reported_at"]


class MaterialUomInline(admin.TabularInline):
    """物料单位换算（2026-11-26 多单位）：在物料档案里直接加 N 行。

    放在这里而不是单独菜单：换算是物料的属性，分开维护会出现
    "物料改了基本单位、换算行没跟着改" —— 而换算错了不会报错，只是库存差 1000 倍。
    """
    model = MaterialUom
    fk_name = "product"
    extra = 1
    fields = ["unit", "factor", "sort", "is_active", "remark"]


# ==================== 主数据 ====================
@admin.register(Product)
class ProductAdmin(WorkshopScopedAdmin):
    # product_type 必须出现在列表与筛选里：产品表从 35 条成品变成
    # "成品 + 半成品"之后，管理员看不出哪条是半成品，就会把一个半成品
    # 当成品去下单（工单挂在布上）—— 而那不会报错（契约 §7.1）。
    list_display = ["code", "name", "product_type", "category", "workshop",
                    "unit", "created_at"]
    list_filter = ["product_type", "category", "workshop", "unit"]
    search_fields = ["code", "name", "spec"]
    inlines = [BomInline, MaterialUomInline]
    fieldsets = (
        ("基本信息", {"fields": (("code", "name"), "product_type", "category",
                               ("workshop", "unit"), "spec")}),
        # 物料属性（2026-11-20 P1-1）：JSON 键值，按分类模板填。
        # 低频维护（胶水 7 条），放后台够用；字段定义见 mdm/material_attributes.py。
        ("物料属性", {"fields": ("attributes",), "classes": ("collapse",),
                    "description": "按物料分类的属性模板填写（如胶粘剂的固含量/VOC/食品接触等级）。"
                                   "留空键不填即可，不要填 0 代替未维护。"}),
        ("其他", {"fields": ("remark",), "classes": ("collapse",)}),
    )


@admin.register(ProcessRoute)
class ProcessRouteAdmin(ModelAdmin):
    list_display = ["code", "name", "product", "version", "is_active",
                    "step_count"]
    list_filter = ["is_active", "version"]
    search_fields = ["code", "name", "product__name"]
    autocomplete_fields = ["product"]
    inlines = [ProcessStepInline]

    @admin.display(description="工序数")
    def step_count(self, obj):
        return obj.steps.count()


class MachinePosForm(forms.ModelForm):
    """机台后台表单 —— 把 `mdm/pos_validation.py` 的判据接成"字段红框 + 警告消息"。

    本类**不做判断，只做翻译**
    ------------------------
    | 校验结果 | 本类怎么处理 |
    |---|---|
    | `blocking` | 抛成**归到字段**的 `ValidationError`（能归字段必须归字段） |
    | `warning`  | 攒进 `self.pos_warnings`，由 `save_model()` 逐条发消息，**保存照常成功** |

    为什么不在表单里再写一遍坐标规则
    ------------------------------
    A07 的批量导入命令必须用同一份判据（理由见 `mdm/pos_validation.py` 模块头）。
    两份判据一定会漂移，而漂移不报错：后台拦住了、导入放过去了，
    库里就出现"表单上根本提交不出来"的值，等图上画到墙外面才有人发现。

    为什么警告不在 `clean()` 里发
    ---------------------------
    两个理由，都很实际：
      1. `clean()` 没有 `request`，而 `messages` 必须挂到 request 上；
         硬塞（把 request 存成表单属性）会让这个表单无法在别处复用。
      2. 放到 `save_model()` 才发，等于**只有真的保存了才提示**。
         否则表单因为别的字段报错时，会先把 3 条"越界/重叠"糊在屏幕顶上，
         操作员第一反应是"那我把坐标改了吧"——而真正该改的是另一个字段。
    """

    class Meta:
        model = Machine
        fields = "__all__"

    #: `clean()` 攒下的警告文本，`save_model()` 逐条发出去（**不是只发最后一条**）。
    #: 写成类属性而不是只在 `__init__` 里设：Django 会多次实例化表单，
    #: 类属性给了一个永远存在的空兜底，省掉调用处一句 getattr。
    pos_warnings = ()

    def clean(self):
        cleaned = super().clean()          # 必调：BaseModelForm.clean 会置唯一性校验开关
        candidate = self._candidate(cleaned)
        # `old` 取 `self.instance`：此刻 `_post_clean()` 还没跑，instance 上一格都没被覆盖，
        # 正好是**数据库里的原值**（规则 8「坐标改了但来源没改」就靠它）。
        # 新增时 pk 为空，"改动前"无从谈起，传 None。
        old = self.instance if self.instance.pk else None
        blocking, warnings_ = split_by_severity(
            validate_pos(candidate, candidate.space_zone, old=old))
        self.pos_warnings = tuple(
            f"坐标校验｜{format_problem(p)}" for p in warnings_)
        if blocking:
            raise forms.ValidationError(self._as_field_errors(blocking))
        return cleaned

    def _candidate(self, cleaned):
        """把"表单这次将要保存的值"拼成一个只读对象，交给 `validate_pos()`。

        为什么不直接校验 `self.instance`
        ------------------------------
        在 `clean()` 里，`instance` 还是**旧值**（Django 要等 `_post_clean()` 才把
        cleaned_data 写进去）。拿旧值校验等于"你改完了，我检查你改之前的样子"：
        越界、半个坐标、负坐标**一条都查不出来**，而且不会有任何报错。

        也不能先把值写进 instance 再校验：校验失败时 instance 已被污染，
        表单重绘时可能显示"用户从没提交过的值"，比不校验更误导人。

        用 `SimpleNamespace` 而不是真 `Machine()`：不需要建库、不需要 `save()`，
        也**绝不会**因为校验逻辑手滑把半个对象写进数据库。
        """
        inst = self.instance

        def pick(name):
            # 用 `name in cleaned` 而不是 `.get(name, 默认值)`，是一个关键区别：
            #   · 用户把格子清空 → cleaned 里**有**这条键、值是 None → 必须当成"清空"；
            #   · 字段本身校验失败（X 里填了字母）→ cleaned 里**没有**这条键 →
            #     回落到旧值，避免把"没提交成功"误判成 None 而多报一条"半个坐标"。
            return cleaned[name] if name in cleaned else getattr(inst, name, None)

        zone = pick("space_zone")
        return SimpleNamespace(
            pk=inst.pk,
            code=pick("code") or "",
            name=pick("name") or "",
            pos_x=pick("pos_x"),
            pos_y=pick("pos_y"),
            pos_w=pick("pos_w"),
            pos_h=pick("pos_h"),
            pos_rot=pick("pos_rot"),
            pos_src=pick("pos_src"),
            space_zone=zone,
            space_zone_id=getattr(zone, "pk", None),
        )

    def _as_field_errors(self, blocking):
        """`[PosProblem]` → `{字段名: [原因, ...]}`（`ValidationError` 的字典形态）。

        能归字段的**必须**归字段。只挂一条表单级错误时，操作员看到的是横幅
        "保存失败"，却不知道哪一格错了 —— 他唯一的出路是把整张表重填一遍，
        而重填的过程里，本来填对的格子很容易被改成错的。

        `field` 不在本表单里（或为空）时才退到表单级错误：
        Django 的 `add_error()` 遇到表单里不存在的字段名会直接抛 `ValueError`，
        一个拼错的字段名会把"一条红字"变成"500 白屏"。
        """
        errors = {}
        for p in blocking:
            key = p.field if p.field in self.fields else NON_FIELD_ERRORS
            errors.setdefault(key, []).append(p.reason)
        return errors


@admin.register(Machine)
class MachineAdmin(WorkshopScopedAdmin):
    """机台台账。

    ⚠ 这里**故意没有**"批量改坐标"的 `@admin.action`：
    admin action 走 `queryset.update()`，会同时绕开表单校验（A05）与
    `save_model()` 的留痕日志 —— 等于给坐标校验开一个后门，
    而这个后门**不会报错**，只会在某天发现图上有一批位置来历不明的机台。
    批量补坐标只走 A07 的导入命令（它调用同一个 `validate_pos`，并且逐行留痕）。
    """

    form = MachinePosForm
    list_display = ["code", "name", "workshop", "machine_type", "status",
                    "utilization_rate", "rated_speed"]
    list_filter = ["workshop", "status", "machine_type"]
    search_fields = ["code", "name"]
    actions = ["set_running", "set_standby", "set_retired"]

    #: 一次保存后要写日志的坐标字段（含 pos_src：来源变了必须能查到是谁改的，
    #: 它是"这条坐标可不可信"的唯一依据）。标签统一从 pos_validation 取，
    #: 免得日志里叫"平面X"、警告里叫"X 坐标"，同一个人看到两套说法。
    pos_log_fields = ("pos_x", "pos_y", "pos_w", "pos_h", "pos_rot", "pos_src")

    @admin.action(description="标记为运行")
    def set_running(self, request, queryset):
        # updated_at 显式写（.update() 绕过 auto_now，B13）
        n = queryset.update(status="running", updated_at=timezone.now())
        # 批量改设备状态既无单据也无需审批，必须留日志：
        # "谁在何时把哪几台机改成运行"是事后唯一可查的痕迹。
        logger.info("设备状态 → 运行：%s 台，操作人 %s",
                    n, request.user.get_username())

    @admin.action(description="标记为待机")
    def set_standby(self, request, queryset):
        n = queryset.update(status="standby", updated_at=timezone.now())
        logger.info("设备状态 → 待机：%s 台，操作人 %s",
                    n, request.user.get_username())

    @admin.action(description="标记为停用（机台不再使用，但保留历史）")
    def set_retired(self, request, queryset):
        """机台不用了走这里，**不要删除**（2026-10-22）。

        为什么必须有这个动作：派工单的 `machine` 是 PROTECT ——
        有机台历史凭证的机台**在数据库层就删不掉**（Django 会抛 ProtectedError）。
        这是刻意的：派工单是生产凭证，"哪台机做的"不该因为主数据被删而消失。

        但一个"删不掉又没法标记"的主数据，现场唯一的出路就是去改数据库。
        所以停用不是可选项，是 PROTECT 能落地的前提条件 ——
        两个改动必须一起上，只上 PROTECT 等于把删除按钮变成 500。
        """
        n = queryset.update(status="retired", updated_at=timezone.now())
        # 停用会改变"可用机台数"，进而影响排产可选机台与 OEE 分母 ——
        # 和改坐标一样属于"没有单据但要能追到人"的变更。
        logger.info("设备状态 → 停用：%s 台，操作人 %s",
                    n, request.user.get_username())

    def save_model(self, request, obj, form, change):
        """机台**换区/换栋**与**改坐标**都要留痕 —— 这是"不会被记录的事件"里最典型的两种。

        为什么只记 `space_zone` 而不记全量字段：改了区，两栋楼的
        「运行/总台数」都会变，而**全程没有单据、没有审批**，改的人也不认为
        这需要通报（和"这批布薄一点，改个克重"一模一样）。

        为什么不能只靠读侧的 `site_tree revision` 日志：读侧只回答"结构变过没有"，
        回答不了"**谁把哪台机从哪挪到哪**"。写侧这条自带 actor 与前后值。

        坐标为什么要一起记（A05）：坐标是"这台设备在哪"的唯一事实，
        改一格数字，图上、点选、将来的 WCS 取放位置全跟着变，**没有任何单据**。
        `pos_src` 也一起记 —— 它是"这条坐标可不可信"的唯一依据，
        悄悄从 `field` 改成 `none`（或反过来）比改坐标本身更需要能追到人。

        边界：**只加日志行，不给 Model 加审计字段、不挂信号量** ——
        把一次简单改动做成重型流程，反而会促使大家绕过系统改库。

        ⚠ **这条只覆盖"单条保存"**。若将来给本类加"批量换区/批量改坐标"的
        `@admin.action`（它会用 `queryset.update(...)` 绕过 `save_model` 和表单校验），
        **这条日志会静默漏掉、坐标校验也一起被绕过** ——
        届时必须在该 action 里补一行同类日志，并自己调 `validate_pos`。
        更省事的做法是根本不加（见类头说明：批量只走 A07 导入命令）。
        """
        old = None
        if change and obj.pk:
            # 一次查询同时供"换区日志""坐标日志"和规则 8 使用（原值只需要读一次）。
            old = Machine.objects.filter(pk=obj.pk).values(
                "space_zone_id", *self.pos_log_fields).first()
        super().save_model(request, obj, form, change)

        # 警告**逐条**发：同一台机 3 条警告就要显示 3 条。
        # 如果只把最后一条（或拼成一句）发出去，前两条等于没发生 ——
        # 而"重叠"和"越界"是两件要去现场看两次的事。
        for text in getattr(form, "pos_warnings", ()):
            messages.warning(request, f"{obj.code} {text}")

        if not change or not old:
            return
        if old["space_zone_id"] != obj.space_zone_id:
            logger.info("机台换区：%s 区 %s → %s，操作人 %s",
                        obj.code, old["space_zone_id"], obj.space_zone_id,
                        request.user.get_username())
        pos_changes = [
            f"{FIELD_LABELS.get(name, name)} {show_value(old[name])} → {show_value(getattr(obj, name))}"
            for name in self.pos_log_fields
            if old[name] != getattr(obj, name)
        ]
        if pos_changes:
            logger.info("机台坐标变更：%s %s，操作人 %s",
                        obj.code, "，".join(pos_changes),
                        request.user.get_username())


# ==================== 工作中心主数据 ====================
@admin.register(WorkCenter)
class WorkCenterAdmin(admin.ModelAdmin):
    """工作中心（可跨路线复用的机组）。

    维护入口放后台即可：全库 7 条，不像物料/工序那样天天录入。
    工序表单里按**名字**引用它，所以 name 改一处，所有工序跟着变 —— 这正是
    从自由字符串改成主数据要解决的问题（以前改一处漏三处且不报错）。
    """
    list_display = ["code", "name", "workshop", "sort", "step_count"]
    list_filter = ["workshop"]
    search_fields = ["code", "name"]
    readonly_fields = ["created_at", "updated_at"]

    @admin.display(description="引用工序数")
    def step_count(self, obj):
        return obj.steps.count()


# ==================== 客户 / 供应商 ====================
@admin.register(Characteristic)
class CharacteristicAdmin(admin.ModelAdmin):
    """选版特性（P0 / G1）：**新增一个变体维度 = 在这里加一条 = 0 代码 0 迁移**。

    `source` 是取值路径，根只许 `work_order / order / product / plan`，
    例如 `product.attributes.thickness`。只做属性读取，不执行表达式（安全边界）。
    code 用小写，与存量规则的 conditions 键一致。
    """
    list_display = ["code", "name", "data_type", "source", "unit",
                    "is_active", "sort"]
    list_filter = ["is_active", "data_type"]
    search_fields = ["code", "name", "source"]
    ordering = ["sort", "code"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(BomSelectionRule)
class BomSelectionRuleAdmin(admin.ModelAdmin):
    """BOM 选版规则（P2-1）：按"维度=值"从同产品多张已审核 BOM 里选一张。

    条件用 JSON 写，如 {"customer": "C001", "grammage": "80"}。维度是自由键，
    新增维度不用改代码。同优先级命中多条会报错不猜 —— 配规则时留意优先级。
    """
    list_display = ["product", "header", "conditions", "priority",
                    "effective_from", "effective_to", "is_active"]
    list_filter = ["is_active", "product"]
    search_fields = ["product__code", "header__code"]
    ordering = ["product__code", "priority"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(WorkshopMachineType)
class WorkshopMachineTypeAdmin(admin.ModelAdmin):
    """车间可用机型 —— 排产候选池的**业务依据**。

    这张表存在的理由：原来候选池按"车间众数机型"过滤，那是从数据猜 ——
    机型并列时按中文码点裁决（实测 flexo 取了"复合机"，而它其实是柔印车间），
    台账有脏值时又被带偏。人工配一次，比每周解释一次"为什么排到复合机上"便宜。

    维护建议：一个车间几行就是几个机型，通常 1~3 行，不要写成 20 行。
    """
    list_display = ["workshop", "machine_type", "note"]
    list_filter = ["workshop"]
    search_fields = ["machine_type", "note"]
    ordering = ["workshop", "machine_type"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(WorkCalendar)
class WorkCalendarAdmin(admin.ModelAdmin):
    """工作日历（**只管例外**）。

    这里**不建常规工作日**：默认规则在 settings.WORK_CALENDAR（两班 8h、周六日休息）。
    只在这里登记与默认不同的日子 —— 停产、加班、调休上班、半天。
    为什么不逐日建行：365 天里 350 天都是"正常上班"，逐日维护没人做得下去，
    而**过期的日历比没有日历更危险**（它仍会给出一个看起来精确的产能数）。

    列表页支持直接改班次与工时（现场调班当天就变），所以放了 list_editable ——
    但**日期不许改**（它是唯一键，改日期等于换一条记录，该删了重建）。
    """
    list_display = ["date", "shifts", "hours_per_shift", "available_hours_display", "note"]
    list_editable = ["shifts", "hours_per_shift", "note"]
    list_filter = ["shifts"]
    date_hierarchy = "date"
    ordering = ["-date"]
    readonly_fields = ["created_at", "updated_at"]

    @admin.display(description="可用工时")
    def available_hours_display(self, obj):
        return f"{obj.available_hours:g} h"


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    """客户档案。

    不做车间数据范围过滤：客户是全厂共用主数据（见 CustomerViewSet 的说明）。
    编程接口走 om/serializers 的白名单，这里的 read_only 只是为了后台不误操作，
    **不是**安全边界 —— 真正的边界在 API 层。
    """
    list_display = ["code", "name", "short_name", "contact", "phone",
                    "payment_days", "credit_limit", "is_active"]
    list_filter = ["is_active", "payment_days"]
    search_fields = ["code", "name", "contact", "phone", "tax_no"]
    ordering = ["code"]
    # code 建完就冻结：它是订单的引用键，后台下拉框里能改的话，
    # 改一次历史订单就指向一个不存在的客户，而且不会报错。
    readonly_fields = ["created_at", "updated_at"]


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "supply_type", "contact", "phone",
                    "payment_days", "is_active"]
    list_filter = ["is_active", "supply_type"]
    search_fields = ["code", "name", "contact", "phone", "tax_no"]
    ordering = ["code"]
    readonly_fields = ["created_at", "updated_at"]


# ==================== 订单 / 工单 ====================
@admin.register(SalesOrder)
class SalesOrderAdmin(WorkshopScopedAdmin):
    # 销售订单自身没有 workshop，走「产品主产车间」
    scoped_workshop_path = "product__workshop"
    list_display = ["order_no", "customer", "supplier", "product", "total_qty",
                    "delivered_qty", "delivery_date", "status", "is_overdue"]
    list_filter = ["status", "priority", "delivery_date"]
    # customer 现在是外键：search_fields 要写 customer__name，
    # 写 "customer" 会退化成按外键 ID 转字符串匹配，搜客户名搜不到。
    search_fields = ["order_no", "customer__name", "customer__code",
                     "product__name"]
    date_hierarchy = "created_at"
    readonly_fields = ["order_no"]
    autocomplete_fields = ["customer", "supplier", "product"]


@admin.register(WorkOrder)
class WorkOrderAdmin(WorkshopScopedAdmin):
    # workshop / machine 已从 WorkOrder 删除（派工才指定车间与机台）。
    # 后台改成展示派工单的车间（只读方法），否则管理员看不出这张单在哪做。
    list_display = ["wo_no", "product", "dispatch_workshops_display",
                    "plan_qty", "finished_qty", "progress_pct",
                    "achievement_rate", "status", "plan_start"]
    list_filter = ["status", "team", "plan_start"]
    search_fields = ["wo_no", "product__name", "sales_order__order_no"]
    date_hierarchy = "plan_start"
    autocomplete_fields = ["sales_order", "product", "route"]

    @admin.display(description="车间（派工）")
    def dispatch_workshops_display(self, obj):
        """车间从派工单来。跨车间时原样列出，不要挑一个 —— 挑就是猜。"""
        codes = sorted({d.workshop for d in obj.dispatches.all() if d.workshop})
        if not codes:
            return "未派工"
        from common.enums import workshop_label

        return "、".join(workshop_label(c) for c in codes)
    # status 必须只读：状态是全系统最重要的一条事实（产量统计、绩效、
    # 计件工资都按它判断），只能由状态机改（action 或 API 的 start/pause/finish）。
    # 之前漏了它，管理员在后台下拉框里就能：
    #   ① 把 DONE 改回 RUNNING —— "终态不可逆"的承诺在后台是假的；
    #   ② 把 NOT_STARTED 直接改成 DONE —— 而 actual_start/actual_end 是 readonly
    #      不会跟着写，结果就是"已完工但实际完工时间为空"。
    readonly_fields = ["wo_no", "status", "finished_qty", "good_qty",
                       "scrap_qty", "actual_start", "actual_end"]
    inlines = [ReportInline]
    actions = ["action_start", "action_pause", "action_finish"]

    @admin.action(description="开始生产")
    def action_start(self, request, queryset):
        n = 0
        for wo in queryset.filter(status="not_started"):
            wo.release(); wo.save(); n += 1
        self.message_user(request, f"已开始 {n} 张工单")

    @admin.action(description="暂停")
    def action_pause(self, request, queryset):
        n = 0
        for wo in queryset.filter(status="running"):
            wo.pause(); wo.save(); n += 1
        self.message_user(request, f"已暂停 {n} 张工单")

    @admin.action(description="强制完工")
    def action_finish(self, request, queryset):
        """强制完工 —— 只对已开工（running / paused）的工单生效。

        原实现用 ``exclude(status="done")``，把 not_started 也算进来了：
        未开工的工单走 ``_move(DONE)`` 会抛 IllegalTransition，而这个 action
        没有 try/except —— 只要勾选里混进一张未开工的单，整个批量操作就 500，
        用户看到"服务器错误"，却不知道到底成了几张。

        未开工的单本来就不该完工：它一件没生产，标完工会把"派了工但没生产"
        合法掩盖成完工，产量与计件工资全对不上。这类单的正确处置是取消派工。
        """
        n = 0
        skipped = 0
        qc_blocked = 0
        for wo in queryset.filter(status__in=["running", "paused"]):
            try:
                wo.finish()
                wo.save()
                n += 1
            except IllegalTransition as e:
                # 2026-10-30：完工现在也要过质检门禁（带着质检缺口不许收尾）。
                # 两种原因分开报 —— 都说"状态不允许"会让用户去查状态机，
                # 而他真正要补的是质检记录。
                if "质检" in str(e):
                    qc_blocked += 1
                else:
                    skipped += 1
        msg = f"已完工 {n} 张工单"
        if skipped:
            msg += f"，{skipped} 张因当前状态不允许被跳过"
        if qc_blocked:
            msg += f"，{qc_blocked} 张因质检缺口未补齐被跳过（先补质检记录）"
        self.message_user(request, msg)


@admin.register(DispatchList)
class DispatchListAdmin(WorkshopScopedAdmin):
    """派工单 —— 工单下的执行单元，车间过滤默认走 workshop 字段"""

    list_display = ["dispatch_no", "work_order", "step", "workshop", "machine",
                    "team", "operator_name", "plan_qty", "done_qty",
                    "progress_pct", "good_rate", "status"]
    list_filter = ["status", "workshop", "team"]
    search_fields = ["dispatch_no", "work_order__wo_no", "team",
                     "operator_name"]
    # 注意：step 不放进 autocomplete_fields ——
    # autocomplete 要求目标模型也注册了 Admin，而 ProcessStep 目前只在
    # ProcessRoute 里做内联（工序天然依附路线，单独列一个后台页面没意义）。
    # 工序改用 raw_id_fields 弹窗选，不额外注册一个 ProcessStepAdmin。
    autocomplete_fields = ["work_order", "machine"]
    raw_id_fields = ["step"]
    # done/good/scrap 与两个时间戳都是**报工与状态机的产物**，
    # 手工在后台改会让"数量对不上流水"，所以只读。
    # 单号同理：next_no()/_no_series() 负责发号，人工改号会造成重号。
    readonly_fields = ["dispatch_no", "done_qty", "good_qty", "scrap_qty",
                       "actual_start", "actual_end"]

    @admin.display(description="进度")
    def progress_pct(self, obj):
        return f"{obj.progress_pct}%"

    @admin.display(description="良率")
    def good_rate(self, obj):
        return f"{obj.good_rate}%"


@admin.register(ReportRecord)
class ReportRecordAdmin(WorkshopScopedAdmin):
    # 报工记录自身没有 workshop，工单也没有了 —— 走 mes/scoping 的
    # scope_by_work_order()（按"工单是否对我可见"过滤，子查询不乘行）。
    scoped_workshop_path = None

    def get_queryset(self, request):
        from mes.scoping import scope_by_work_order

        return scope_by_work_order(ReportRecord,
                                   queryset=super().get_queryset(request))
    list_display = ["work_order", "dispatch", "seq", "step_name", "qty",
                    "good_qty", "scrap_qty", "operator", "reported_at"]
    list_filter = ["reported_at", "operator"]
    search_fields = ["work_order__wo_no", "operator"]


@admin.register(QualityRecord)
class QualityRecordAdmin(WorkshopScopedAdmin):
    scoped_workshop_path = None

    def get_queryset(self, request):
        from mes.scoping import scope_by_work_order

        return scope_by_work_order(QualityRecord,
                                   queryset=super().get_queryset(request))
    list_display = ["work_order", "qc_type", "result", "qty_checked",
                    "qty_defect", "inspector", "inspected_at"]
    list_filter = ["qc_type", "result", "inspected_at"]
    search_fields = ["work_order__wo_no", "defect_desc"]


# ==================== 自定义首页数据回调 ====================
def dashboard_callback(request, context):
    """算后台首页的 KPI，合并进首页模板的 context

    ⚠ 调用方变过两次，现在的状态是**由 UNFOLD["DASHBOARD_CALLBACK"] 自动调用**：
      · 2026-10-23 换成 django-daisy 时，那条配置随 unfold 一起删了，
        改由模板显式调 `{% load dash_kpi %}{% dash_kpi %}`（实现在 dashboard/templatetags/dash_kpi.py）。
      · 2026-10-25 换回 unfold，配置块整块取回，自动调用恢复；
        `dash_kpi` 那个模板标签**暂时没人用了**（留着没删，删它要另开一次改动并跑全量）。
      **改这里要注意**：函数签名仍是 (request, context) -> dict，别改成别的形状，
      否则模板里那些 kpi_* 全部走 `|default:0`，数字显示成 0，
      看起来像"系统里没数据"——不报错，最难查。

    车间过滤：与 dashboard/views.py 的 dashboard_summary 同一套 scoped()，
    保证 /app/ 首页和 /admin/ 首页数字一致（同一账号两个首页不能有两套口径）。
    """
    from mes.scoping import visible_work_orders

    # 工单没有 workshop 字段了：可见性 = "它有没有我可见车间的派工单"。
    # 走 Exists 子查询而不是 join —— join 会让一张多派工的工单一变多行，
    # 后台的计数与汇总随后全部偏大（且不报错）。
    wo_qs = visible_work_orders()
    so_qs = scoped(SalesOrder, "product__workshop")
    machine_qs = scoped(Machine, "workshop")

    agg = wo_qs.aggregate(plan=Sum("plan_qty"), good=Sum("good_qty"))
    plan = float(agg["plan"] or 0)
    good = float(agg["good"] or 0)
    # 这两个合计是**跨单位相加**（米 + 个 + 卷 + 万个），只能当"量级参考"，
    # 不当业务结论用。真正要读的量请看 kpi_rate_by_unit 的分单位明细。
    by_unit, rate, units = achievement_by_unit(wo_qs)

    context.update({
        "dash_title": "生产总览",
        "dash_subtitle": "Open Smart-Factory 智慧工厂平台 · 实时运营指标",
        "kpi_total_products": scoped(Product, "workshop").count(),
        "kpi_total_machines": machine_qs.count(),
        "kpi_running_machines": machine_qs.filter(status="running").count(),
        "kpi_pending_orders": so_qs.filter(status="pending").count(),
        "kpi_active_wos": wo_qs.exclude(status="done").count(),
        "kpi_plan_qty": plan,
        "kpi_finished_qty": good,
        # 达成率：算法与 /api/v1/dashboard/summary 共用 dashboard/metrics.py，
        # **不在这里就地算**。跨单位时它是 None（模板显示「—」+ 原因），
        # 而不是一个把米/卷/万个相加相除出来的百分数。
        "kpi_workshop_rate": rate,
        "kpi_rate_units": units,
        "kpi_rate_by_unit": by_unit,
        "machine_status_rows": [
            {"status": dict(Machine._meta.get_field("status").choices).get(
                r["status"], r["status"]), "count": r["n"]}
            for r in (machine_qs.values("status")
                      .annotate(n=Count("id")).order_by("-n"))],
        "recent_orders": so_qs.select_related(
            "product").order_by("-created_at")[:5],
        "recent_wos": wo_qs.select_related(
            "product").order_by("-plan_start")[:5],
    })
    return context


# ==================== 菜单徽标 ====================
def badge_pending_orders(request):
    """侧边栏「销售订单」上的待排产数量。

    必须过滤：否则车间主任会在侧边栏看到一个全厂待排产数字，
    点进去列表却只有本车间的几条 —— 用户会以为数据丢了。
    """
    return scoped(SalesOrder, "product__workshop").filter(status="pending").count()


badge_pending_orders.__name__ = "badge_pending_orders"


@admin.register(MaterialLot)
class MaterialLotAdmin(admin.ModelAdmin):
    """物料批次（ISA-95 / IEC 62264 Part 2 §5.4 的 MaterialLot，2026-11-18）。

    为什么单独建模型而不是继续用 Inventory.batch_no 字符串：
    批次要承接"哪家供应商 / 何时生产 / 何时过期 / COA 是否合格"四件事，
    食品接触包装（GB 4806）的批次追溯靠它。字符串存不下这四问。
    默认按有效期倒序：先看到期的，符合仓储先到期先出（FEFO）的作业习惯。
    """
    list_display = ("lot_no", "material_code", "material_name", "category",
                    "supplier_name", "produced_at", "expiry_at",
                    "coa_no", "status", "qty", "unit")
    list_filter = ("category", "status", "coa_ok")
    search_fields = ("lot_no", "material_code", "material_name",
                     "supplier_name", "coa_no")
    ordering = ("-expiry_at",)
    list_select_related = False
    autocomplete_fields = ()
