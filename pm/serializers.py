"""PM 序列化器（**写字段白名单**）。

为什么用 ``WhitelistModelSerializer`` 而不是普通 ``ModelSerializer``
----------------------------------------------------------------
黑名单（``read_only_fields``）是"默认开放、逐个封堵"：每加一个字段就自动
多开一个洞，而且**不会报错** —— 只会"提交成功但值没变"或"提交成功但值被改了"。
白名单是反过来的：不列进 ``WRITABLE_FIELDS`` 的一律只读，
新字段默认安全，想开就得显式写一行。

两条刻意的"不放进白名单"
----------------------
1. ``status``：状态推进只能走 ``/transition/``（服务层校验状态机）。
   放进白名单就等于允许 ``PATCH {"status": "done"}`` 把一条待开始的任务
   直接标成完成 —— 绕过状态机且不留痕。
2. ``progress``：它能不能写，取决于**这条工作项挂没挂工单**（业务规则，
   不是字段规则）。放进白名单会让"挂了工单也能 PATCH 100"静默成立，
   而那正是"两个事实打架"的起点。所以它由视图显式调
   ``services.set_manual_progress()``，走不通就 400 并说清是哪张工单。
"""

from rest_framework import serializers

from common.serializers import WhitelistModelSerializer

from pm import services
from pm.models import (PmComment, PmDependency, PmLabel, PmProject,
                       PmProjectMember, PmRaci, PmWorkItem, Priority)


def work_order_visible(context, wo_id):
    """该工单对当前用户是否可见（决定要不要把工单号/产品名发出去）。

    正常情况下视图会用一次 ``__in`` 查询把"本页涉及的可见工单 id"放进
    ``context["visible_wo_ids"]``；这里保留单条兜底路径，是为了让
    "忘了预先算"退化成"慢一点"而不是"全部被掩成 null" ——
    掩成 null 是**静默**的，没人会去查为什么工单号不见了。
    """
    if not wo_id:
        return False
    ids = context.get("visible_wo_ids")
    if ids is not None:
        return wo_id in ids
    cache = context.setdefault("_wo_visible_cache", {})
    if wo_id not in cache:
        cache[wo_id] = bool(services.visible_work_order_ids([wo_id]))
    return cache[wo_id]


def _user_name(user):
    if user is None:
        return None
    return user.get_full_name() or user.get_username()


class PmLabelIdField(serializers.PrimaryKeyRelatedField):
    """标签 id 列表（写入口）。

    为什么不直接用 DRF 自带的 ``PrimaryKeyRelatedField``：
    它在 id 不存在时报的是英文的
    ``Invalid pk "999" - object does not exist.`` —— 用户看不懂，
    而且分不清是"标签写错了"还是"标签被删了"。这里覆盖成中文。
    """

    default_error_messages = {
        "does_not_exist": "标签不存在：{pk_value}",
        "incorrect_type": "标签 id 必须是数字：{pk_value}",
    }


# ==================== 项目 ====================
class PmProjectSerializer(WhitelistModelSerializer):
    """项目（列表 / 详情共用）。

    聚合字段（task_count / done_count / progress / delay_days）由视图预先算好
    放在 ``context["stats"]`` 里：放在序列化器里逐条算 = 每个项目一次全表扫描，
    列表 20 行就是 20 次 —— 页面上只是"慢"，所以永远不会有人报 bug。
    """

    customer_name = serializers.SerializerMethodField()
    owner_name = serializers.SerializerMethodField()
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)
    sales_order_nos = serializers.SerializerMethodField()

    # 聚合字段：值来自 context["stats"]（见类 docstring）
    task_count = serializers.SerializerMethodField()
    done_count = serializers.SerializerMethodField()
    progress = serializers.SerializerMethodField()
    delay_days = serializers.SerializerMethodField()

    class Meta:
        model = PmProject
        fields = ["id", "code", "name", "customer", "customer_name",
                  "status", "status_display",
                  "plan_start", "plan_finish", "actual_finish",
                  "owner", "owner_name", "remark",
                  "sales_orders", "sales_order_nos",
                  "task_count", "done_count", "progress", "delay_days",
                  "created_at", "updated_at"]

    # ⚠ 白名单必须写在**类体上**，不能写在 Meta 里：
    #   `WhitelistModelSerializer.__init_subclass__` 是在**类定义那一刻**读
    #   `cls.WRITABLE_FIELDS` 的（fail-fast），而 Meta 里的东西是 Meta 的属性，
    #   不在 serializer 类上 —— 写进 Meta 会直接抛 ImproperlyConfigured，
    #   连 manage.py 都起不来（这次就是踩在这里）。
    #
    # 新建时必须能填编码；改单时编码只读（改编码等于静默断链：
    # 别处按编码引用它的地方会指向一个不存在的项目）。
    CREATE_ONLY_FIELDS = {"code"}
    # 状态要能改（走服务层状态机校验），所以列进来。
    # ⚠ 列进来不代表"直接写"：视图里 status 会被摘出来先过
    #   transition_project()，过不了就 400。
    WRITABLE_FIELDS = {"code", "name", "customer", "status", "plan_start",
                       "plan_finish", "actual_finish", "owner", "remark",
                       "sales_orders"}

    def get_customer_name(self, obj):
        # 空客户显示"内部项目"，而不是一个破折号 ——
        # 破折号分不清"没有客户"和"客户字段没加载出来"。
        return obj.customer.name if obj.customer_id else None

    def get_owner_name(self, obj):
        return _user_name(obj.owner)

    def get_sales_order_nos(self, obj):
        return [so.order_no for so in obj.sales_orders.all()]

    def _stat(self, obj, key, default=None):
        stats = self.context.get("stats") or {}
        return stats.get(obj.pk, {}).get(key, default)

    def get_task_count(self, obj):
        return self._stat(obj, "task_count", 0)

    def get_done_count(self, obj):
        return self._stat(obj, "done_count", 0)

    def get_progress(self, obj):
        # None = 不可算（项目下还没有任务），前端显示 "—"，不画 0% 进度条
        return self._stat(obj, "progress")

    def get_delay_days(self, obj):
        return self._stat(obj, "delay_days", 0)


class PmProjectMemberSerializer(serializers.ModelSerializer):
    """项目成员（只读，增删走 admin 或后续的成员管理接口）。"""

    user_name = serializers.SerializerMethodField()
    role_display = serializers.CharField(source="get_role_display",
                                         read_only=True)

    class Meta:
        model = PmProjectMember
        fields = ["id", "project", "user", "user_name", "role", "role_display"]

    def get_user_name(self, obj):
        return _user_name(obj.user)


# ==================== 工作项 ====================
class PmWorkItemSerializer(WhitelistModelSerializer):
    """工作项：阶段 / 任务 / 子任务 / 里程碑。

    ``progress`` 是**展示值**（由 ``services.progress_map`` 算），不是库里的列。
    库里那一列只在"未挂工单的任务"上才有意义 —— 见 services 的模块注释。
    """

    kind_display = serializers.CharField(source="get_kind_display",
                                          read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                            read_only=True)
    project_code = serializers.CharField(source="project.code", read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    parent_title = serializers.SerializerMethodField()
    assignee_name = serializers.SerializerMethodField()

    progress = serializers.SerializerMethodField()
    progress_source = serializers.SerializerMethodField()
    progress_editable = serializers.SerializerMethodField()
    progress_hint = serializers.SerializerMethodField()
    inconsistent = serializers.SerializerMethodField()

    work_order_no = serializers.SerializerMethodField()
    work_order_product = serializers.SerializerMethodField()
    work_order_status = serializers.SerializerMethodField()
    work_order_visible = serializers.SerializerMethodField()
    step_name = serializers.SerializerMethodField()

    overdue_days = serializers.SerializerMethodField()

    # ---- 优先级 + 标签（P0 协作层）----
    # ⚠ ``priority`` 声明成普通 CharField（而不是 DRF 自动生成的 ChoiceField）：
    #   自动生成的那个在值非法时报的是英文的 "xxx is not a valid choice"，
    #   而本项目所有用户可见文案都是中文 —— 自己判一次，给中文。
    priority = serializers.CharField(required=False, allow_blank=True)
    priority_display = serializers.CharField(source="get_priority_display",
                                              read_only=True)
    # ``labels`` 是**读出口**（对象列表），``label_ids`` 是**写入口**（id 列表）。
    # 两者名字刻意不同：前端拿到 ``labels`` 后原样传回去会 400，
    # 而不是把读出口当成写入口用 —— 那样会静默改错东西。
    #
    # ⚠ ``label_ids`` 的 ``source="labels"``：写进来的就是 M2M 本身，
    #   于是它能复用 ``views._apply_validated`` 的既有 M2M 通道
    #   （那里按 ``_meta.many_to_many`` 的名字取字段做 ``.set()``），
    #   不必在视图里另写一套"设标签"的代码 —— 两套代码迟早会不一致。
    labels = serializers.SerializerMethodField()
    label_ids = PmLabelIdField(many=True, queryset=PmLabel.objects.all(),
                                source="labels", required=False,
                                write_only=True)

    class Meta:
        model = PmWorkItem
        fields = ["id", "project", "project_code", "project_name",
                  "parent", "parent_title", "kind", "kind_display",
                  "title", "description",
                  "status", "status_display",
                  "assignee", "assignee_name",
                  "priority", "priority_display",
                  "labels", "label_ids",
                  "plan_start", "plan_finish", "actual_start", "actual_finish",
                  "progress", "progress_source", "progress_editable",
                  "progress_hint", "inconsistent",
                  "work_order", "work_order_no", "work_order_product",
                  "work_order_status", "work_order_visible",
                  "sales_order", "step_seq", "step_name",
                  "sort", "closed_at", "block_reason", "overdue_days",
                  "created_at", "updated_at"]

    # ⚠ 白名单写在类体上（理由见 PmProjectSerializer 同一处注释）
    # project / kind 只在新建时可写：改 kind 等于把一条任务变成阶段
    # （或反过来），历史统计与已有子项全部错位，而错位不报错。
    CREATE_ONLY_FIELDS = {"project", "kind"}
    WRITABLE_FIELDS = {"project", "kind", "parent", "title", "description",
                       "assignee", "plan_start", "plan_finish",
                       "actual_start", "actual_finish", "work_order",
                       "sales_order", "step_seq", "sort", "block_reason",
                       "priority", "label_ids"}

    # ---------- 基础派生字段 ----------
    def get_parent_title(self, obj):
        return obj.parent.title if obj.parent_id else None

    def get_assignee_name(self, obj):
        return _user_name(obj.assignee)

    # ---------- 进度 ----------
    def _prog(self, obj):
        # 批量场景（整个项目的工作项）由视图预先算好，避免"每个阶段再查一次子项"
        pre = self.context.get("progress_map")
        if pre is not None and obj.pk in pre:
            return pre[obj.pk]
        cache = self.context.setdefault("_progress_cache", {})
        if obj.pk not in cache:
            cache[obj.pk] = services.item_progress(obj)
        return cache[obj.pk]

    def get_progress(self, obj):
        return self._prog(obj).value

    def get_progress_source(self, obj):
        return self._prog(obj).source

    def get_progress_editable(self, obj):
        return self._prog(obj).editable

    def get_progress_hint(self, obj):
        return self._prog(obj).hint

    def get_inconsistent(self, obj):
        """状态与进度矛盾时要显形（不许自动修正，见 services.item_inconsistent）"""
        return services.item_inconsistent(obj, self._prog(obj))

    # ---------- 工单信息（越权一律 null）----------
    def _wo(self, obj):
        return obj.work_order if obj.work_order_id else None

    def get_work_order_visible(self, obj):
        if not obj.work_order_id:
            return None
        return work_order_visible(self.context, obj.work_order_id)

    def get_work_order_no(self, obj):
        wo = self._wo(obj)
        if wo is None or not work_order_visible(self.context, wo.pk):
            return None
        return wo.wo_no

    def get_work_order_product(self, obj):
        wo = self._wo(obj)
        if wo is None or not work_order_visible(self.context, wo.pk):
            return None
        return f"{wo.product.code} {wo.product.name}" if wo.product_id else None

    def get_work_order_status(self, obj):
        wo = self._wo(obj)
        if wo is None or not work_order_visible(self.context, wo.pk):
            return None
        return wo.get_status_display()

    def get_step_name(self, obj):
        """工序名（弱引用，可能已失效）。

        失效时返回 ``"工序 #3（已失效）"`` 而不是空 —— 留空会被读成
        "这道任务没指定工序"，而它其实指定过，只是路线改版了。
        """
        if not obj.step_seq or not obj.work_order_id:
            return None
        route = obj.work_order.route if obj.work_order else None
        if route is None:
            return f"工序 #{obj.step_seq}（无工艺路线）"
        step = route.steps.filter(seq=obj.step_seq).first()
        if step is None:
            return f"工序 #{obj.step_seq}（已失效）"
        return step.name

    def get_overdue_days(self, obj):
        return services.delay_days(
            obj.plan_finish,
            finished=obj.status in services.FINAL_ITEM_STATUS)

    # ---------- 标签（读出口）----------
    def get_labels(self, obj):
        """标签列表（**对象**，不是 id）。

        为什么返回对象而不是 id 列表：前端要画 chip（名字 + 颜色），
        只给 id 就得再发一次请求去查 —— 而那个请求失败时，
        界面上只会出现一排没有文字的灰块（不报错）。
        """
        return [{"id": lb.pk, "name": lb.name, "color": lb.color}
                for lb in obj.labels.all()]

    def validate_priority(self, value):
        """优先级必须是合法档位（给中文，不给 DRF 的英文默认文案）。

        为什么在这里判而不在模型 ``clean()`` 里：模型层的 choices 拦的是
        "存进去的值"，而这里是"用户填的值" —— 前者拦不住手滑，
        后者能给出一句"优先级只能是：紧急 / 高 / 中 / 低 / 无"。
        """
        if value not in Priority.values:
            raise serializers.ValidationError(
                "优先级只能是：{}".format(
                    "、".join(dict(Priority.choices).values())))
        return value


# ==================== 协作层 ====================
class PmCommentSerializer(WhitelistModelSerializer):
    """评论。

    ``can_edit`` 由**后端**算（``author_id == request.user.id``）：
    前端自己比对也行，但后端算一份权威的，省得两处判断漂移 ——
    而漂移的表现是"按钮显示了，点下去报 403"。

    写入口只有 ``body``：``item`` 与 ``author`` 由服务端决定
    （工作项来自 URL，作者是当前用户）—— 让客户端能传这两样，
    等于允许它"替别人发评论"。
    """

    author_name = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = PmComment
        fields = ["id", "item", "author", "author_name", "body",
                  "created_at", "updated_at", "can_edit"]

    WRITABLE_FIELDS = {"body"}

    def get_author_name(self, obj):
        return _user_name(obj.author)

    def get_can_edit(self, obj):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        return obj.author_id == user.pk


class PmRaciSerializer(serializers.ModelSerializer):
    """分工记录（读出口）。写入口是 ``PUT /raci/``（整体覆盖）。"""

    user_name = serializers.SerializerMethodField()
    role_display = serializers.CharField(source="get_role_display",
                                          read_only=True)

    class Meta:
        model = PmRaci
        fields = ["id", "item", "user", "user_name", "role", "role_display"]

    def get_user_name(self, obj):
        return _user_name(obj.user)


class PmDependencySerializer(serializers.ModelSerializer):
    """依赖关系（读出口）。

    ``direction`` / ``other_item`` / ``violation`` 三个字段是**上下文相关**的
    （"另一端是谁"取决于当前看的是哪条工作项），所以由视图把
    ``item`` 放进 context，序列化器据此算 —— 而不是让视图拼 dict。
    """

    direction = serializers.SerializerMethodField()
    dep_type_display = serializers.CharField(source="get_dep_type_display",
                                              read_only=True)
    other_item = serializers.SerializerMethodField()
    other_plan_start = serializers.SerializerMethodField()
    other_plan_finish = serializers.SerializerMethodField()
    violation = serializers.SerializerMethodField()

    class Meta:
        model = PmDependency
        fields = ["id", "direction", "dep_type", "dep_type_display",
                  "other_item", "other_plan_start", "other_plan_finish",
                  "violation"]

    def _current_item(self):
        return self.context.get("item")

    def get_direction(self, obj):
        """``out`` = 我是前置（我完成后它才能开始）；``in`` = 我是后置。"""
        item = self._current_item()
        if item is None:
            return None
        return "out" if obj.from_item_id == item.pk else "in"

    def _other(self, obj):
        item = self._current_item()
        if item is None:
            return None
        return obj.to_item if obj.from_item_id == item.pk else obj.from_item

    def get_other_item(self, obj):
        other = self._other(obj)
        if other is None:
            return None
        return {"id": other.pk, "title": other.title,
                "kind": other.kind, "status": other.status}

    def get_other_plan_start(self, obj):
        other = self._other(obj)
        return other.plan_start if other else None

    def get_other_plan_finish(self, obj):
        other = self._other(obj)
        return other.plan_finish if other else None

    def get_violation(self, obj):
        """日期约束是否被违反（**只提示，不自动改期** —— 见 services）。"""
        return services.dependency_violation(obj)


class PmLabelSerializer(WhitelistModelSerializer):
    """标签（全局）。

    ``item_count`` = 该标签下的工作项数（**全局**统计）：
    用来避免"建了一堆没人用的标签"——那种标签会一直挂在选择器里，
    让人以为"这个分类有内容"，而实际一条都没用上。

    写入口只有 ``name`` 与 ``color``（``item_count`` 是派生值，不许传）。
    """

    item_count = serializers.SerializerMethodField()

    class Meta:
        model = PmLabel
        fields = ["id", "name", "color", "item_count"]

    WRITABLE_FIELDS = {"name", "color"}

    def get_item_count(self, obj):
        # 预取优先：一次 annotate 出来的数直接用，避免每行一次 COUNT
        if hasattr(obj, "item_count"):
            return obj.item_count
        return obj.items.count()
