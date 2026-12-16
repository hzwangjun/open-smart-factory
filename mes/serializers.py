from decimal import Decimal

from django.db.models import DecimalField, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import serializers

from common.serializers import WhitelistModelSerializer
from wms.models import MovementType, StockMovement

from .models import (DispatchList, DispatchRedReason, InspectionMode,
                    QualityRecord, ReportRecord, ScheduleMode, TocRopeWarning,
                    WorkOrder)


class ReportRecordSerializer(serializers.ModelSerializer):
    # 派工单号：报工流水挂到派工单上后，前端要能直接显示是哪张派工单，
    # 不必再发一次请求去查（否则报工明细页会出现 N+1 请求）。
    dispatch_no = serializers.CharField(source="dispatch.dispatch_no",
                                        read_only=True, allow_null=True)
    # 生效单位：读模型上的 property（回落规则只实现一次，见 ReportRecord）。
    # 为什么要下发"生效值"而不是只给 raw unit：前端显示 `qty` 时必须带单位，
    # 而空字符串会显示成"300 "（少了单位）；让它自己回落，
    # 等于把"回落的规则"复制到前端 —— 又一份事实。
    # ⚠ 用 ReadOnlyField 而不是 CharField(source="effective_unit")：
    #   字段名与取值属性同名时，DRF 会断言"source 冗余"并直接 500
    #   （`It is redundant to specify source=... on field ...`）。
    #   ReadOnlyField 就是"读同名属性"，正好对上模型上的 property。
    effective_unit = serializers.ReadOnlyField()

    class Meta:
        model = ReportRecord
        fields = ["id", "work_order", "dispatch", "dispatch_no", "seq",
                  "step_name", "qty", "unit", "effective_unit", "good_qty",
                  "scrap_qty", "operator", "reported_at", "remark"]


def receipt_movements_subquery():
    from mdm.models import ProcessStep
    from common.scope import scoped
    terminal = ProcessStep.objects.filter(route_id=OuterRef('work_order__route_id')).order_by('-seq').values('pk')[:1]
    dispatches = (scoped(DispatchList, 'workshop', shared=False).filter(work_order_id=OuterRef(OuterRef('pk')))
        .annotate(terminal_id=Coalesce('work_order__frozen_terminal_step_id', Subquery(terminal)))
        .filter(Q(step_id__isnull=True) | Q(step_id=F('terminal_id'))).values('dispatch_no'))
    return scoped(StockMovement, shared=True).filter(mtype=MovementType.INBOUND).filter(
        Q(ref_type='work_order', ref_no=OuterRef('wo_no')) |
        Q(ref_type='dispatch_step', ref_no__in=Subquery(dispatches)))


def receipt_scope_complete_expression():
    from common.scope import scoped
    from django.db.models import Exists
    hidden_dispatch = DispatchList.objects.filter(work_order_id=OuterRef('pk')).exclude(
        pk__in=scoped(DispatchList, 'workshop', shared=False).values('pk'))
    hidden_direct = StockMovement.objects.filter(ref_type='work_order', ref_no=OuterRef('wo_no'),
        mtype=MovementType.INBOUND).exclude(pk__in=scoped(StockMovement, shared=True).values('pk'))
    return ~Exists(hidden_dispatch) & ~Exists(hidden_direct)


def receipt_qty_subquery():
    """"该工单的完工入库数量合计"子查询，供 WorkOrderSerializer 免 N+1 读取。

    为什么要 Subquery：工单列表页要给每一行显示"已入库 / 未入库"，
    在序列化器里写 `sum(m.quantity for m in obj.movements.all())`
    会让 20 条工单发 41 条 SQL（工单 1 + 流水 20 + ...），工单一多列表直接转圈。
    Subquery 会被编译进列表那条 SQL，每行一次标量子查询，总体仍是 1 次往返。

    关联方式是 ref_no=工单号（不是外键）：StockMovement 是通用流水表，
    用 ref_type='work_order' + ref_no 关联，好处是发货/移库也能共用一张表，
    代价就是这里必须走 Subquery 而不是简单的反向关系 annotate。
    """
    return (Subquery(
        receipt_movements_subquery()
        .annotate(group_key=Value(1)).values('group_key')
        .annotate(total=Sum("quantity"))
        .values("total")[:1],
        output_field=DecimalField(max_digits=12, decimal_places=2)))


def pending_receipts(queryset):
    """包括部分入库及范围不足的完工工单；数量来自真实入库流水。"""
    quantity_type = DecimalField(max_digits=14, decimal_places=3)
    return (queryset.annotate(receipt_scope_complete=receipt_scope_complete_expression(),
            pending_received_qty=Coalesce(receipt_qty_subquery(), Value(Decimal('0')), output_field=quantity_type))
            .filter(status='done').filter(Q(receipt_scope_complete=False) | Q(good_qty__gt=F('pending_received_qty'))))


class QualityRecordSerializer(serializers.ModelSerializer):
    wo_no = serializers.CharField(source="work_order.wo_no", read_only=True)
    # 派工单：可写，但**只允许挂到本工单的派工单**（校验在 validate 里）。
    #
    # 为什么 dispatch 不设成全只读、由服务端自己填：
    # 质检员在车间是"按机台找活"的 —— 他点的那条待检项本来就知道是哪张派工单，
    # 这条信息必须由他带进来。服务端猜不出来（一张工单可能同时有多张派工单在跑）。
    dispatch = serializers.PrimaryKeyRelatedField(
        queryset=DispatchList.objects.all(), required=False, allow_null=True,
        help_text="这条质检挂到哪张派工单；不传=只挂工单的整批质检")
    # 派工单号：前端填完质检表要立刻显示"已同步到 DP-xxx"，不该再发一次请求。
    # ⚠ allow_null=True 是必须的：dispatch 为空时 getattr(None, 'dispatch_no')
    #   会抛 AttributeError，DRF 靠这个开关把它变成 null 而不是 500。
    dispatch_no = serializers.CharField(source="dispatch.dispatch_no",
                                        read_only=True, allow_null=True)
    qc_type_display = serializers.CharField(
        source="get_qc_type_display", read_only=True)
    result_display = serializers.CharField(
        source="get_result_display", read_only=True)

    class Meta:
        model = QualityRecord
        fields = ["id", "work_order", "wo_no", "dispatch", "dispatch_no",
                  "qc_type", "qc_type_display",
                  "result", "result_display", "defect_code", "defect_desc",
                  "qty_checked", "qty_defect", "inspector", "inspected_at"]

    def get_fields(self):
        fields = super().get_fields()
        if self.context.get("request") is not None:
            from common.scope import scoped
            from mes.scoping import visible_work_orders
            fields["work_order"].queryset = visible_work_orders()
            fields["dispatch"].queryset = scoped(DispatchList, "workshop", shared=False)
        return fields

    def validate(self, attrs):
        """校验 dispatch 与 work_order 属于同一张工单。

        为什么这里还要再拦一次（模型 create_quality_record 已经拦了）
        ------------------------------------------------------------
        因为两条路都能写进这张表：
          1. `POST /api/v1/mes/quality-records/`（ModelViewSet 直接调
             serializer.save()，**不经过** create_quality_record）；
          2. 服务层/种子/将来的工位机采集调 `create_quality_record`。
        只在模型里拦，等于接口这条路还是开的 —— 而且报出去的是 500
        （ValueError 没被映射），用户看到"系统错误"。这里拦完，
        DRF 会自动回 400 + 字段级中文原因，用户知道改哪。

        改单（PATCH）时 work_order / dispatch 有一个没传，就从实例上取现值，
        否则"只改 dispatch"这种请求会拿不到 work_order 而漏判。
        """
        from decimal import Decimal
        checked = attrs.get("qty_checked", self.instance.qty_checked if self.instance else Decimal("0"))
        defect = attrs.get("qty_defect", self.instance.qty_defect if self.instance else Decimal("0"))
        try:
            QualityRecord.validate_quantities(checked, defect)
        except ValueError as exc:
            raise serializers.ValidationError({"detail": str(exc)})
        work_order = attrs.get("work_order")
        dispatch = attrs.get("dispatch")
        if work_order is None and self.instance is not None:
            work_order = self.instance.work_order
        result = attrs.get("result", self.instance.result if self.instance else None)
        if work_order is not None:
            try:
                QualityRecord.validate_pass_quantity(work_order, result, checked, defect)
            except ValueError as exc:
                raise serializers.ValidationError({"detail": str(exc)})
        qc_type = attrs.get("qc_type", self.instance.qc_type if self.instance else None)
        if work_order is not None and qc_type == "fai":
            existing = QualityRecord.objects.filter(work_order=work_order, qc_type="fai")
            if self.instance is not None:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                raise serializers.ValidationError({"detail": "该工单已有首检记录，首检只能做一次"})
        if "dispatch" not in attrs and self.instance is not None:
            dispatch = self.instance.dispatch
        if dispatch is not None and work_order is not None \
                and dispatch.work_order_id != work_order.pk:
            raise serializers.ValidationError({
                "dispatch": f"派工单 {dispatch.dispatch_no} 属于工单"
                            f" {dispatch.work_order.wo_no}，不能挂到工单"
                            f" {work_order.wo_no} 的质检记录上"})
        return attrs


class WorkOrderSerializer(WhitelistModelSerializer):
    execution_route = serializers.SerializerMethodField()
    production_plan_display = serializers.SerializerMethodField()

    def get_production_plan_display(self, obj):
        snap = obj.production_plan_snapshot or {}
        if not snap:
            return "未指定方案"
        return "{} · {}".format(snap.get("revision_version", ""), snap.get("plan_name", ""))

    def get_execution_route(self, obj):
        snapshot = obj.route_snapshot
        if not snapshot:
            return None
        return {
            'code': snapshot.get('code', ''),
            'name': snapshot.get('name', ''),
            'version': snapshot.get('route_version', ''),
            'steps': [{'id': step['id'], 'seq': step['seq'], 'name': step['name'],
                       'workshop': step['workshop']}
                      for step in snapshot.get('steps', [])],
        }

    order_no = serializers.CharField(source="sales_order.order_no", read_only=True)
    # customer 在订单上是外键，这里要穿两层取名字（sales_order.customer.name）。
    # 只写 "sales_order.customer" 会返回外键 ID —— 前端会显示一串数字。
    customer = serializers.CharField(source="sales_order.customer.name",
                                     read_only=True)
    product_code = serializers.CharField(source="product.code", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)
    route_code = serializers.CharField(source="route.code", read_only=True)
    # 工单没有车间/机台字段了（派工才指定）。车间信息只能从派工单派生。
    #
    # ⚠ 这里**没有** dispatch_workshops 了（2026-10-19 移除）。
    # 它原来给列表页「派工车间」列提供"该工单派到了哪些车间"，
    # 实现是 `obj.dispatches.values_list("workshop")` —— 每行一次 SQL，
    # 20 行就是 20 个查询（正是 dispatch_count 那条注释点名的 N+1 形态：
    # 不是"循环里查数据库"，而是"每一行各查一次"，肉眼很难发现）。
    # 该列已被「派工状态」取代（车间明细下移到派工子表，子表接口本来就带
    # workshop_display），于是这个字段失去了唯一的调用方 —— 一起删掉，
    # 顺手消掉列表页的 20 条查询。要恢复请看 git 历史，**别再按行查库**。
    #
    # 为什么还要 dispatched_qty（已派计划量之和）而不只用 dispatch_count（张数）：
    # 张数答不了"派够了没有" —— 一张 50 的派工单和一张 322 的派工单都是一张。
    # 判"待派工 / 部分派工 / 完全派工"必须拿数量比，张数只能判"有没有"。
    dispatched_qty = serializers.SerializerMethodField()
    # 剩余派单量 = 计划产量 - 已派单量。
    #
    # 为什么必须把它单独下发、而不是让前端自己减
    # ----------------------------------------
    # 用户实测到的缺口：工单 322、派工单 322，开工前把派工单改成 300 之后，
    # 界面上**看不出还剩 22 没派** —— 于是这 22 就成了没人管的尾巴
    # （既不会再派、也不会被计划修掉）。三个数摆在一起才算闭环：
    #     计划产量 322 / 已派单量 300 / 剩余派单量 22
    # 负数 = 超派（异常），照实给负数，前端按需标红 ——
    # 夹成 0 会让"超了 20"和"刚好派完"长得一模一样。
    dispatch_remaining_qty = serializers.SerializerMethodField()
    # code 给前端配色/判断用，display 给人看。两个都给：
    # 只给中文会让前端为了上色去匹配字符串（改一个字配色就没了）。
    dispatch_status = serializers.SerializerMethodField()
    dispatch_status_display = serializers.SerializerMethodField()
    status_display = serializers.CharField(
        source="get_status_display", read_only=True)
    # AUTO 角标：这张工单**有没有**派工单的计划是算法排的。
    # 值来自 get_queryset 的 annotate（`has_auto_dispatch`），**不按行查库** ——
    # 20 行就是 20 条 SQL，正是本项目反复消除的 N+1 形态。
    # 与 schedule_mode 的区别：那是"允许自动排吗"（配置），
    # 这是"实际排过吗"（事实）—— 只看配置会在界面上骗人。
    is_auto_scheduled = serializers.SerializerMethodField()
    progress_pct = serializers.FloatField(read_only=True)
    good_rate = serializers.FloatField(read_only=True)
    achievement_rate = serializers.FloatField(read_only=True)
    remaining_qty = serializers.FloatField(read_only=True)
    report_count = serializers.IntegerField(source="reports.count", read_only=True)
    # dispatch_count 由列表接口 annotate 带出（见 mes/views.py 的注释）：
    # 前端父行靠它显示「派工 N 张」，并决定"展开"按钮是否可用。
    # 走 annotate 而不是 source="dispatches.count"：后者会让 20 行发 20 条 SQL。
    dispatch_count = serializers.SerializerMethodField()
    # 「历史遗留」派工单数（**只读计数，不是状态**）。
    #
    # 为什么要有这个数：2026-10-18 工艺重配后有 7 张工单多出 1~3 张旧派工单
    # （旧工艺时期的，有领料记录不能删，备注已标"历史遗留"）。只显示
    # 「派工 4 张」会让用户以为系统按 4 道工序派的 —— 而它其实只有 1 道工序。
    # 所以列表上要能显示成「派工 4 张（含 3 张历史）」。
    #
    # 判据是 `step 为空`：工序是 2026-10-18 之后才自动填的，为空的就是旧行。
    # **不用备注文本判**：文本会被改、会被翻译，而成"看起来有、实际没有"。
    legacy_dispatch_count = serializers.SerializerMethodField()
    # ---- 超交率：raw 是工单自己填的，effective 是继承后真正生效的 ----
    effective_over_delivery_rate = serializers.DecimalField(
        max_digits=5, decimal_places=2, read_only=True)
    max_plan_qty = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True)
    # ---- 完工入库情况（received_qty 由 Subquery annotate 带出，不查库）----
    received = serializers.SerializerMethodField()
    received_qty = serializers.SerializerMethodField()
    unreceived_qty = serializers.SerializerMethodField()
    receipt_status = serializers.SerializerMethodField()
    # ---- 质检方案（2026-10-19 落地 A8）----
    # 这三个字段是 WorkOrder 的"检验方式"维度：挂在工单上，与 qc_records
    # 的 qc_type（首检/巡检/终检/出货检，**检验阶段**）正交。改这里只影响
    # 报工时是否被 qc_gate_error 挡住，**不**改已经写入的质检记录。
    # 给前端：mode（用于下拉）+ requirement（用于工单页/质检页显示本单要求）。
    # 把 mode 与 requirement 都下发是因为 requirement 是算出来的（按 plan_qty /
    # sample_ratio / 巡检间隔），前端不要再算一遍。
    inspection_mode = serializers.ChoiceField(
        choices=InspectionMode.choices, required=False, default=InspectionMode.NONE)
    sample_ratio = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, default=0,
        min_value=0, max_value=100)
    patrol_interval_min = serializers.IntegerField(
        required=False, default=120, min_value=1)
    # inspection_mode_display 给前端 badge 显示中文用（不做颜色 —— 颜色靠
    # 前端 badgeCls 拿**英文 code**判定，"免检/全检/抽检/巡检"四字含
    # "巡检"/"抽检"会落 warn/info 但免检落 mute —— 这就是想要的语义：
    # 免检=没风险（mute）、抽检/全检=有要求（info）、巡检=有约束（warn））。
    inspection_mode_display = serializers.CharField(
        source="get_inspection_mode_display", read_only=True)
    # 排产方式（2026-10-19 语义修正，用户拍板）：
    #   **由事实派生，不再让人选**。
    #     · 有派工单的计划来自自动排产（带 schedule_run）→ 自动排产
    #     · 有派工单但都不是算法排的（手点【派工】选的机台）→ 人工排产
    #     · 一张派工单都没有 → 未排产
    # 为什么必须改成派生：原来它是"允许自动排吗"的配置，默认 auto。
    # 结果是一张**手工派工**的单照样显示「自动排产」—— 界面上写的和事实相反，
    # 而"这活到底是谁排的"正是排产复盘第一个要回答的问题。
    # 现在 code 也不再接受写入：想让这张单变「人工排产」，去手工派工，
    # 而不是在表单里改一个下拉框（改下拉框不会改变任何机台安排）。
    schedule_mode = serializers.SerializerMethodField()
    schedule_mode_display = serializers.SerializerMethodField()
    # 本单要求：免检返回 None；其它返回 {"mode","label",...} 详细字段见
    # WorkOrder.inspection_requirement()。质检记录页要拿这个数给现场看
    # "本单要求 N 次 / 已做 K 次 / 缺口 M 次"。
    inspection_requirement = serializers.SerializerMethodField()
    # 质检执行进度：要求 vs 实际。免检返回 None。
    # ⚠ 被豁免的历史单（qc_exempt=True）**也返回 None**：它没有质检义务，
    #   进度说"已满足"会让人以为检过了。要显示"这单被豁免了"，
    #   读下面两个字段（那才是真相）。
    qc_progress = serializers.SerializerMethodField()
    # 豁免标记（2026-10-31）：质检上线前开工的历史单，不参与门禁也不进待检清单。
    # 只读：这个位只能由「质量管理 → 质检设置 → 按开工日打豁免标记」写，
    # 或者后台改 —— 不允许走 PATCH 随手改（那等于给自己开后门免检）。
    qc_exempt = serializers.BooleanField(read_only=True)
    qc_exempt_reason = serializers.CharField(read_only=True)

    class Meta:
        model = WorkOrder
        fields = ["id", "wo_no", "sales_order", "order_no", "customer",
                  "product", "product_code", "product_name", "route", "production_plan", "production_plan_snapshot", "production_plan_display",
                  "route_code", "execution_route", "team", "plan_qty",
                  "finished_qty", "good_qty", "scrap_qty", "progress_pct",
                  "good_rate", "achievement_rate", "remaining_qty",
                  "over_delivery_rate", "effective_over_delivery_rate",
                  "max_plan_qty",
                  "received", "received_qty", "unreceived_qty",
                  "receipt_status",
                  "plan_start", "plan_end", "actual_start", "actual_end",
                  "status", "status_display", "priority", "remark",
                  "report_count", "dispatch_count", "legacy_dispatch_count",
                  "dispatched_qty", "dispatch_remaining_qty", "dispatch_status",
                  "dispatch_status_display",
                  # 检验方式（A8）：免检/全检/抽检/巡检 + 抽检比例 + 巡检间隔。
                  # inspection_requirement 是**派生**字段：按 plan_qty 与
                  # sample_ratio 算出本单要多少次质检，**不存库**。
                  "inspection_mode", "sample_ratio", "patrol_interval_min",
                  "inspection_mode_display", "inspection_requirement",
                  "schedule_mode", "schedule_mode_display",
                  "is_auto_scheduled",
                  "qc_progress",
                  # 豁免标记（只读，见字段声明处的注释）
                  "qc_exempt", "qc_exempt_reason",
                  "created_at"]
        # status 必须只读：状态只能由状态机（release/pause/finish/report）改。
        # 之前漏了它，DRF 的 PATCH 能直接写 status —— _move() 根本不执行，
        # 于是"PATCH 派工单成 done、产量 0"是可行的，这正是
        # "派了工一件没生产"被静默掩盖成完工的完整路径（叠加机台长已可写）。
        read_only_fields = ["wo_no", "status", "finished_qty", "good_qty",
                            "scrap_qty", "actual_start", "actual_end"]

    # ---- 写权限白名单（A14 根治）----
    # 只有这些字段允许客户端写，其余一律只读。
    #
    # 为什么用白名单而不是 read_only_fields（黑名单）
    # ------------------------------------------------
    # 黑名单是"默认开放、逐个封堵"：每加一个字段（比如后续要加的
    # dispatched_qty 冗余列）就自动多开一个洞，而且要记得回来补。
    # 本轮几乎所有 bug（全行覆盖 / status 旁路 / plan_qty 旁路 /
    # work_order 旁路）都是这一个模式的产物。
    #
    # 改白名单后：status / actual_* / 各种数量 / sales_order / product /
    # route / wo_no 全部默认只读，将来加字段也默认安全。
    WRITABLE_FIELDS = {"plan_qty", "plan_start", "plan_end", "priority",
                       "team", "remark",
                       # 检验方式（A8）：建单/编辑都能改；前端的"创建工单"
                       # 表单加了 inspection_mode 下拉，**改单**也能调整
                       # （比如"先按抽检跑 100，趋势不好再改全检"是合理操作）。
                       # 改值后存量已生成的报工流水不受影响 —— qc_gate_error
                       # 在每次报工前重算，存量的"门禁判定"与新值保持一致。
                       "inspection_mode", "sample_ratio", "patrol_interval_min"}

    def validate_team(self, value):
        """班组不能随便改：新值必须在组织架构班组主数据里。
        ⚠ 历史手填值（甲班 / 演示验证）与当前值相同时放行，绝不清洗存量。"""
        if self.instance is not None and getattr(self.instance, "team", None) == value:
            return value
        if not org_value_ok("team", value):
            raise serializers.ValidationError(org_field_error("team"))
        return value
                       # ⚠ "schedule_mode" 已从白名单移除（2026-10-19 语义修正）：
                       # 排产方式是**事实的结论**（算法排过 / 手工派过 / 还没派），
                       # 不是一个可以勾的选项。留着它可写，就等于允许
                       # "表单上写人工排产、实际一张派工单都没有"这种自相矛盾。

    # ---- 建单必填的外键，必须显式登记在 CREATE_ONLY ----
    #
    # 这是一处**被白名单误伤**的真实缺陷（2026-10-17 修复）：
    # product / sales_order 在模型上是 NOT NULL，但上一版加白名单时只写了
    # WRITABLE_FIELDS，没写 CREATE_ONLY_FIELDS —— 于是 POST 建单时这两个字段
    # **被静默丢弃**，插入时撞 `NOT NULL constraint failed: product_id`，
    # 而中间件把 IntegrityError 统一映射成 409「数据已存在或正在被使用」，
    # 用户看到的是"单号重复"，实际是服务端 schema 级 bug。
    #
    # 为什么测试没抓到：单元测试直接 `WorkOrder.objects.create(...)` 建对象，
    # 根本不走序列化器；只有"真发一次 POST"才会暴露。
    # 已补 API 级用例锁住（mes/tests.py::test_create_work_order_via_api）。
    #
    # 为什么放 CREATE_ONLY 而不是 WRITABLE：
    #   建单必须能选产品与来源订单；改单不能换 —— 换产品等于换一张工单，
    #   已排的工艺、已领的料、已报的工全部作废。
    # workshop 同理：工单归属车间是建单时定的，中途换车间会让
    #   历史派工单的车间归属对不上（数据范围过滤会突然看不到自己的活）。
    CREATE_ONLY_FIELDS = {"product", "sales_order", "workshop", "route", "production_plan"}

    def validate(self, attrs):
        attrs = super().validate(attrs)
        route = attrs.get('route')
        product = attrs.get('product')
        sales_order = attrs.get('sales_order')
        plan = attrs.get('production_plan')
        if plan and route and route.pk != plan.route_id:
            raise serializers.ValidationError({'route': '工艺路线必须与生产方案一致。'})
        if sales_order and product and sales_order.product_id != product.pk:
            raise serializers.ValidationError({
                'detail': '所选产品与销售订单的产品不一致，请核对后重新选择。'
            })
        if route and (not route.is_active or not product or route.product_id != product.pk):
            raise serializers.ValidationError({'route': '请选择该产品已启用的工艺路线。'})
        return attrs

    # ---------- 白名单内的值校验（A14-余）----------
    def validate_plan_qty(self, v):
        """已派工 / 已开工后不允许改计划数量。

        为什么必须挡：派工上限就是 plan_qty ——
        改小会让"已派量 > 计划量"（事实超派），改大等于放宽上限
        （绕过防超派校验）。

        ⚠ 2026-10-19 修：原来的文案是「请先撤回派工」，但
        **项目里没有"撤回派工"这个操作**（既没有按钮也没有接口），
        而且即使有也没用 —— 工单一旦不是 not_started，删派生单也解不开这个锁。
        一句指向不存在操作的提示，比不给提示更坏：用户会一直找那个按钮。

        所以现在按**真实原因**分三支，每支都给用户**能真的做**的动作。
        """
        wo = getattr(self, "instance", None)
        if wo is None:
            return v
        if float(v) == float(wo.plan_qty or 0):
            return v

        # ① 已完工：终态，计划数量是已发生的生产事实
        if wo.status == "done":
            raise serializers.ValidationError(
                f"工单 {wo.wo_no} 已完工，计划数量是已发生的生产事实，不能再修改。"
                f"如需调整，请新建一张工单")

        # ② 已开工（running / paused）：产量已产生，改计划量会让历史产量失真
        if wo.status != "not_started":
            raise serializers.ValidationError(
                f"工单 {wo.wo_no} 当前为「{wo.get_status_display()}」，开工后不能改计划数量。"
                f"如需调整，请与生产部门确认后新建工单")

        # 未开工且无派工：计划尚未进入执行，可调整。
        if not wo.dispatches.exists():
            return v

        # ③ 未开工但已派工：这才是"删掉派工单就能改"的场景
        #    给出派工单号 —— 用户要拿它去列表里找那几行点「删除」。
        nos = list(wo.dispatches.order_by("dispatch_no")
                   .values_list("dispatch_no", flat=True)[:3])
        more = "…" if wo.dispatches.count() > 3 else ""
        raise serializers.ValidationError(
            f"该工单已派工 {wo.dispatches.count()} 张（{'、'.join(nos)}{more}），"
            f"不能改计划数量。请先删除这些派工单后再改")

    # 原来这里有一条 validate_machine()：校验"机台必须属于该工单的车间"。
    # 工单不再有车间、也不再有 machine 字段，这条校验的**前提消失了**，
    # 整块删除。同类校验搬到了派工那一步（派工单同时带 workshop 与 machine）。

    def get_dispatch_count(self, obj):
        """已派工单数。优先用列表接口的 annotate，详情接口退化成一次 count。"""
        n = getattr(obj, "dispatch_count", None)
        return n if n is not None else obj.dispatches.count()

    # ---- 派工状态 ----
    # 四态而不是三态，多出来的那个是「超派」：
    #   none     一张派工单都没有
    #   partial  0 < 已派 < 计划
    #   full     已派 >= 计划（正常上限）
    #   over     已派 > 计划
    #
    # 「超派」为什么必须单列而不是并进 full
    # ------------------------------------
    # 正常流程里它不该出现（WorkOrder.dispatch_from_work_order 会当场拒绝超派），
    # 但它**可能出现**：历史数据、两个人同时派工、或有人直接改库。
    # 把它显示成「完全派工」等于把这个异常藏起来 —— 现场看列表会以为
    # "计划 322 / 已派 400"是正常的，而超出来的 78 会实打实地变成库存差异。
    # 宁可多一个红色状态。
    #
    # 为什么**不掺工单状态**（如"已完工""已取消"）
    # ------------------------------------------
    # 派工状态只回答"计划量派完了没有"。混进工单状态后，同一个人会在
    # 两个维度上都看到"完成"，分不清是"活干完了"还是"活派完了"；
    # 而且工单取消后派工单是否跟着作废是另一个业务决定，不能由展示层代答。
    DISPATCH_STATUS_LABEL = {
        "none": "待派工",
        "partial": "部分派工",
        "full": "完全派工",
        "over": "超派",
    }

    def get_dispatched_qty(self, obj):
        """已派单量（只算**计入工单产出**的派工单）。

        口径与 WorkOrderService.report_progress 的 counts_for_wo 一致：
        最后一道工序 + 没挂工序的历史派工。
        为什么不能把所有派工单求和：自动派工给每道工序都派整批
        （制布 322 / 凹印 322 / 制袋 322），求和 966 会让每张多工序工单
        都算出"剩余 -644"，全表变成超派。

        列表接口走 annotate（一次查询算完）；详情接口没有 annotate，
        才退回一次聚合 —— 两处口径必须相同，否则"列表说部分派工、
        详情说完全派工"。
        """
        v = getattr(obj, "dispatched_qty", None)
        if v is not None:
            return Decimal(str(v))
        from django.db.models import Q

        qs = obj.dispatches.all()
        # 报工与列表共用末道判定，避免路线调整后统计口径分叉。
        from .services import _last_step_id
        last = _last_step_id(obj)
        if last is not None:
            qs = qs.filter(Q(step__isnull=True) | Q(step_id=last))
        agg = qs.aggregate(s=Sum("plan_qty"))
        return agg.get("s") or Decimal("0")

    def get_dispatch_status(self, obj):
        if not self.get_dispatch_count(obj):
            return "none"
        plan = Decimal(str(obj.plan_qty or 0))
        done = self.get_dispatched_qty(obj)
        # plan_qty <= 0 的异常工单（不该存在，但库是允许的）：
        # 只要有派工单就算 full，不拿 0 去做除法或比较 —— 那会得出
        # "已派 0 > 计划 0" 的 over，把一个空工单标成超派。
        if plan <= 0:
            return "full"
        if done > plan:
            return "over"
        if done < plan:
            return "partial"
        return "full"

    def get_dispatch_status_display(self, obj):
        return self.DISPATCH_STATUS_LABEL.get(self.get_dispatch_status(obj), "—")

    def get_dispatch_remaining_qty(self, obj):
        """还没派出去的计划量。负数 = 超派（照实给，不夹成 0）。"""
        plan = Decimal(str(obj.plan_qty or 0))
        return plan - self.get_dispatched_qty(obj)

    def get_legacy_dispatch_count(self, obj):
        """没挂工序的派工单数。优先用列表接口的 annotate，详情退化成一次 count。"""
        n = getattr(obj, "legacy_dispatch_count", None)
        if n is not None:
            return n
        return obj.dispatches.filter(step__isnull=True).count()

    def get_received_qty(self, obj):
        """已入库数量。优先用 annotate 出来的值，缺失时才退回一次聚合查询。"""
        if not self._receipt_scope_complete(obj):
            return None
        v = getattr(obj, "received_qty", None)
        if v is not None:
            return Decimal(str(v))
        value = WorkOrder.objects.filter(pk=obj.pk).annotate(total=receipt_qty_subquery()).values_list('total', flat=True).first()
        return value or Decimal('0')

    def _receipt_scope_complete(self, obj):
        from common.scope import is_all_workshops
        return getattr(obj, 'receipt_scope_complete', is_all_workshops())

    def get_received(self, obj):
        if not self._receipt_scope_complete(obj):
            return None
        return bool(getattr(obj, 'received', False))

    def get_unreceived_qty(self, obj):
        """未入库数量 = 良品数量 − 已入库数量（不会小于 0）。

        用 good_qty（良品）而不是 finished_qty（含报废）：
        报废品永远不该入库，拿 finished_qty 去减，入库显示就会永远差一点，
        用户会以为漏入库了，反复点"补入库"。
        """
        received = self.get_received_qty(obj)
        if received is None:
            return None
        left = Decimal(str(obj.good_qty or 0)) - received
        return left if left > 0 else Decimal("0")

    def get_receipt_status(self, obj):
        """入库状态三态：none 未入库 / partial 部分入库 / full 全部入库。

        前端按钮显隐直接依赖它（未入库显示"补入库"，已入库显示流水号）。
        """
        left = self.get_unreceived_qty(obj)
        if left is None:
            return None
        if left > 0:
            return "partial" if self.get_received_qty(obj) > 0 else "none"
        return "full"

    def get_is_auto_scheduled(self, obj):
        """这张工单有没有派工单的计划是算法排的（AUTO 角标）。

        优先读 annotate 带出的 `has_auto_dispatch`；拿不到才按行查一次
        （详情接口 / 单条查询时会走兜底分支）。
        为什么不直接查：列表页 20 行就是 20 条 SQL，正是本项目反复
        消除的 N+1 形态（见 dispatch_workshops 被删掉的那段注释）。
        """
        v = getattr(obj, "has_auto_dispatch", None)
        if v is not None:
            return bool(v)
        return obj.dispatches.filter(schedule_run__isnull=False).exists()

    # ---- 排产方式：两条事实合成一个结论（2026-10-19 语义修正）----
    def _schedule_fact(self, obj):
        """返回 (code, 中文)。判据全部来自事实，不看 WorkOrder.schedule_mode。

        has_auto  : 有派工单带 schedule_run      → 算法排过
        has_any   : 有派工单（但都不是算法排的）  → 手工派工
        两个都没有                                → 未排产（还没派过工）

        ⚠ 优先级：只要有一张是算法排的就算「自动排产」。
        混合情况（一部分手工、一部分算法）在现实里会出现（排产认领了历史单），
        此时显示「自动排产」是因为**当前计划里有算法的成分**，
        而复盘要看的是"这张单的计划有没有被算法改过"。
        """
        has_auto = getattr(obj, "has_auto_dispatch", None)
        if has_auto is None:
            has_auto = obj.dispatches.filter(schedule_run__isnull=False).exists()
        if has_auto:
            return "auto", "自动排产"
        has_any = getattr(obj, "has_dispatch", None)
        if has_any is None:
            has_any = obj.dispatches.exists()
        if has_any:
            return "manual", "人工排产"
        return "", "未排产"

    def get_schedule_mode(self, obj):
        return self._schedule_fact(obj)[0]

    def get_schedule_mode_display(self, obj):
        return self._schedule_fact(obj)[1]

    def get_inspection_requirement(self, obj):
        """本工单质检要求（A8，2026-10-19 落地）。

        透传 WorkOrder.inspection_requirement() 的结果，但要把
        Decimal 显式转成 str —— DRF 的 JSONRenderer 对 Decimal 不报错，
        但前端拿到的不是 number 也不是 string，调 .toFixed() 会炸。
        免检（mode=NONE）返回 None，前端用 `!requirement ? '免检' : ...` 即可。
        """
        req = obj.inspection_requirement()
        if req is None:
            return None
        out = {}
        for k, v in req.items():
            out[k] = str(v) if isinstance(v, Decimal) else v
        return out

    def get_qc_progress(self, obj):
        """质检执行进度（A8）：把"要求"和"实际做了多少"并排给前端。

        为什么后端算而不是前端拿 qc_records 自己数：
        前端只有**当前页**的质检记录（分页 20 条），拿它去数"这张工单检了
        几次"必然错。这类"用当前页数据算全量"的错在本项目出现过，且
        结果看起来完全合理 —— 只有对着数据库才发现少算。

        2026-10-19 迁到模型 `WorkOrder.qc_progress()`：待检清单接口
        （/quality/pending/）也要用同一套判据，写在序列化器里就只有 API
        一处有规则，另一个调用方必然各写一遍、然后两边漂移。
        这里只负责**格式化**：Decimal 和 datetime 都要转成前端能直接用的形态。
        """
        progress = obj.qc_progress()
        if progress is None:
            return None
        out = {}
        for k, v in progress.items():
            if isinstance(v, Decimal):
                # DRF 对 Decimal 不报错，但前端拿到的既不是 number 也不是
                # string，调 toFixed() 会炸 —— 统一转 str，与 WorkOrderSerializer
                # 其它数量字段的口径一致（DRF DecimalField 默认也是 str）。
                out[k] = str(v)
            elif hasattr(v, "isoformat"):
                out[k] = v.isoformat()
            else:
                out[k] = v
        return out

    # 说明：原来这里有个 validate_over_delivery_rate()，做"有 change 权限才能改"
    # 的校验。A14 把 over_delivery_rate 改成只读之后，这个校验就成了**死代码**
    # （只读字段不会走 validate），留着会让人误以为"超交率有权限校验"。
    # 已删除。将来若要允许改超交率，正确做法是**独立 action**
    # （POST /work-orders/{id}/set-over-delivery-rate/），在 action 里校验
    # has_perm("mes.change_workorder") + 范围 0~100，而不是重新开放 serializer 字段。
        return v


class ReportIn(serializers.Serializer):
    """报工入参"""
    qty = serializers.DecimalField(max_digits=12, decimal_places=2)
    good_qty = serializers.DecimalField(max_digits=12, decimal_places=2,
                                        required=False, allow_null=True)
    scrap_qty = serializers.DecimalField(max_digits=12, decimal_places=2,
                                         required=False, default=0)
    # 关联派工单。**不传就是整批报工**（老前端不会传这个字段，必须保持兼容）。
    dispatch_id = serializers.IntegerField(required=False, allow_null=True)
    quality_batch_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    seq = serializers.IntegerField(required=False, allow_null=True)
    step_name = serializers.CharField(required=False, allow_blank=True, default="")
    # 报工单位：不传就留空（= 沿用产品单位），保持老前端兼容
    unit = serializers.CharField(required=False, allow_blank=True, default="",
                                 max_length=16)
    operator = serializers.CharField(required=False, allow_blank=True, default="")
    remark = serializers.CharField(required=False, allow_blank=True, default="")


class WoActionIn(serializers.Serializer):
    """工单动作入参（开始/暂停/恢复/完工）"""
    reason = serializers.CharField(required=False, allow_blank=True, default="")


# ==================== 派工单 ====================
class DispatchListSerializer(WhitelistModelSerializer):
    """派工单输出。

    注意所有 *_display 都是 `source="get_xxx_display"`：
    Django 的 choices 字段自带这个方法，直接把中文标签带给前端，
    前端就不用自己维护一份 code→中文 的映射表（那份表一定会和后端不同步）。
    """

    workshop_display = serializers.CharField(
        source="get_workshop_display", read_only=True)
    status_display = serializers.CharField(
        source="get_status_display", read_only=True)
    # AUTO 角标：这张派工单的计划是不是来自自动排产（schedule_run 非空）。
    # 直接读外键 id，不查库（Django 加载行时 schedule_run_id 已经在手）。
    is_auto_scheduled = serializers.SerializerMethodField()
    wo_no = serializers.CharField(source="work_order.wo_no", read_only=True)
    product_name = serializers.CharField(
        source="work_order.product.name", read_only=True)
    step_name = serializers.SerializerMethodField()
    machine_code = serializers.CharField(source="machine.code", read_only=True,
                                         allow_null=True)
    machine_name = serializers.CharField(source="machine.name", read_only=True,
                                         allow_null=True)
    # 红单/黑单原因码（TOC M2a）：可写字段只有 red_reason / red_reason_note；
    # 显示标签与填写人/填写时间只读，由后端按当前登录人自动记。
    red_reason = serializers.ChoiceField(
        choices=DispatchRedReason.choices, allow_null=True, required=False,
        error_messages={
            "invalid_choice": (
                "红单原因只能是：缺料 / 故障 / 换型 / 待料 / 无单 / 计划停机"),
            "blank": (
                "红单原因不能为空串；清空原因请传 null，填写须选六类之一"),
            "null": "红单原因可留空（传 null 清空原因）；填写时须选六类之一",
        })
    red_reason_display = serializers.SerializerMethodField()
    red_reason_by_name = serializers.SerializerMethodField()
    progress_pct = serializers.FloatField(read_only=True)
    good_rate = serializers.FloatField(read_only=True)
    remaining_qty = serializers.FloatField(read_only=True)
    # report_count 由视图 annotate 带出（免 N+1），不是模型属性
    report_count = serializers.IntegerField(read_only=True, default=0)
    can_retry_output = serializers.SerializerMethodField()
    can_retry_backflush = serializers.SerializerMethodField()
    can_generate_issue = serializers.SerializerMethodField()
    report_block_reason = serializers.SerializerMethodField()

    def get_report_block_reason(self, obj):
        from mes.services import work_order_report_block_reason
        return work_order_report_block_reason(obj.work_order)

    def get_can_retry_backflush(self, obj):
        from django.db.models import F
        from mes.models import BackflushFailure, BackflushPlanLine, DispatchStatus
        request = self.context.get('request')
        if not request or not (request.user.has_perm('mes.change_dispatchlist') and
                               request.user.has_perm('wms.add_stockmovement')):
            return False
        if hasattr(obj, 'has_backflush_failure') and hasattr(obj, 'has_backflush_shortage'):
            return obj.status == DispatchStatus.DONE and (obj.has_backflush_failure or obj.has_backflush_shortage)
        return (obj.status == DispatchStatus.DONE and
                (BackflushFailure.objects.filter(dispatch=obj).exists() or
                 BackflushPlanLine.objects.filter(plan__dispatch=obj,
                     deducted_qty__lt=F('required_qty')).exists()))

    def get_can_generate_issue(self, obj):
        from mes.models import DispatchStatus
        from mes.services import work_order_report_block_reason
        if work_order_report_block_reason(obj.work_order):
            return False
        if obj.status not in (DispatchStatus.RUNNING, DispatchStatus.PAUSED) or not obj.step_id:
            return False
        exists = getattr(obj, "has_issue", None)
        if exists is None:
            from mds.models import MaterialIssue
            exists = MaterialIssue.objects.filter(dispatch_no=obj.dispatch_no).exists()
        return not exists

    def get_can_retry_output(self, obj):
        # 工序产出统一通过周转标签申请；旧补做接口已停用。
        return False

    def get_red_reason_display(self, obj):
        return obj.get_red_reason_display() if obj.red_reason else None

    def get_red_reason_by_name(self, obj):
        user = obj.red_reason_by if obj.red_reason_by_id else None
        if user is None:
            return None
        return user.get_full_name() or user.username

    def get_step_name(self, obj):
        if not obj.step_id:
            return None
        snapshot = obj.work_order.route_snapshot
        if snapshot:
            step = next((s for s in snapshot.get('steps', []) if s['id'] == obj.step_id), None)
            return step['name'] if step else None
        return obj.step.name

    def get_is_auto_scheduled(self, obj):
        """这张派工单的计划是不是来自自动排产。

        读 `schedule_run_id` 而不是 `obj.schedule_run`：前者是行上已有的列，
        后者会触发一次 JOIN/查询。列表页 20 行就多 20 条 SQL。
        """
        return obj.schedule_run_id is not None

    class Meta:
        model = DispatchList
        fields = ["id", "dispatch_no", "work_order", "wo_no", "product_name",
                  "step", "step_name", "workshop", "workshop_display",
                  "machine", "machine_code", "machine_name", "team",
                  "operator_name",
                  "plan_qty", "done_qty", "good_qty", "scrap_qty",
                  "progress_pct", "good_rate", "remaining_qty",
                  "plan_start", "plan_end", "actual_start", "actual_end",
                  "released_at",
                  "toc_priority", "toc_priority_applied_at",
                  "red_reason", "red_reason_display", "red_reason_note",
                  "red_reason_by", "red_reason_by_name", "red_reason_at",
                  "status", "status_display", "is_auto_scheduled", "remark",
                  "report_count", "can_retry_output", "can_retry_backflush", "can_generate_issue", "report_block_reason", "created_at"]
        # status 同上：PATCH 能改状态就等于绕过状态机。
        read_only_fields = ["dispatch_no", "status", "done_qty", "good_qty",
                            "scrap_qty", "actual_start", "actual_end"]

    # ---- 写权限白名单（A14 根治，同 WorkOrderSerializer）----
    # 注意 plan_qty 刻意**不在**白名单里：
    #   派工量的唯一写入口是 POST /work-orders/{id}/dispatch/（走
    #   dispatch_from_work_order 的防超派校验）。如果允许 PATCH plan_qty，
    #   就等于绕过防超派 —— 冗余列和 CAS 都挡不住这一条。
    # work_order 同样不在白名单：改挂工单会让两张工单的已派总量同时失真。
    # toc_priority（TOC 派工优先序）故意开写：规划 M2a 要求写回后现场能按它做，
    # 而"手调/清空"的唯一入口就是这条既有派工单编辑口（不另造第二个改序位的按钮）。
    # 写回值（1 = 最先做）仍由 POST /api/v1/dashboard/toc-buffer/apply/ 批量写；
    # 这里手工写/清空时由 update() 把 toc_priority_applied_at 清零，表示不再是写回值。
    # red_reason / red_reason_note（TOC M2a 红单原因）同样故意开写：任何派工单
    # 都能通过既有派工编辑口填写/修改原因（填了但当前不红也不拦、不报错），
    # 谁填何时由 update() 按当前登录账号/时刻自动写入 red_reason_by/at。
    WRITABLE_FIELDS = {"team", "machine", "operator_name",
                       "plan_start", "plan_end", "remark", "toc_priority",
                       "red_reason", "red_reason_note"}

    def validate_toc_priority(self, value):
        """TOC 优先序只收 ≥1 的整数或 null（null = 清空）。

        0/负数不是合法序位（写回从 1 起）；DRF IntegerField 已挡住非数字，
        这里补方向/下界的人话提示，避免 0 被写进排序把单插到最前。
        """
        if value is not None and value < 1:
            raise serializers.ValidationError(
                "TOC 优先序须为 ≥1 的整数（1 = 最先做）；清空请传 null")
        return value

    def update(self, instance, validated_data):
        if "toc_priority" in validated_data:
            # 人工手调/清空：这个值不再来自 TOC 写回，写回时刻清零。
            instance.toc_priority_applied_at = None
        if "red_reason" in validated_data or "red_reason_note" in validated_data:
            # 谁填何时由服务端补，不接受客户端伪造；
            # 「清空原因/说明」（两者都空）时把 attribution 一并清零，
            # 避免留下「原因已清空但还写着上次填写人」的假痕迹。
            reason = validated_data.get("red_reason", instance.red_reason)
            note = validated_data.get(
                "red_reason_note", instance.red_reason_note)
            has_content = bool(reason) or bool((note or "").strip())
            request = self.context.get("request")
            user = getattr(request, "user", None) if request is not None else None
            if not (user and getattr(user, "is_authenticated", False)):
                user = None
            validated_data["red_reason_by"] = user if has_content else None
            validated_data["red_reason_at"] = (
                timezone.now() if has_content else None)
        return super().update(instance, validated_data)

    def validate_team(self, value):
        if self.instance is not None and getattr(self.instance, "team", None) == value:
            return value
        if not org_value_ok("team", value):
            raise serializers.ValidationError(org_field_error("team"))
        return value

    def validate_operator_name(self, value):
        if self.instance is not None and getattr(self.instance, "operator_name", None) == value:
            return value
        if not org_value_ok("operator_name", value):
            raise serializers.ValidationError(org_field_error("operator_name"))
        return value

    def get_fields(self):
        fields = super().get_fields()
        for name, f in fields.items():
            if name not in self.WRITABLE_FIELDS:
                f.read_only = True
        return fields

    # 「已派工之后」的状态集合：一旦进入这些状态，机台就不许为空。
    # 与 mes/models.py 的 CheckConstraint、fix_dispatch_without_machine.py
    # 是同一份口径 —— 三处必须一致（两处是守卫，一处是清洗命令）。
    _MACHINE_REQUIRED_STATUSES = {"assigned", "running", "paused", "done"}

    def validate(self, attrs):
        """不许把「已派工及之后」的派工单的机台**清空**（2026-10-22）。

        为什么这里要单独拦一道（数据库已有 CheckConstraint）：
        machine 在 WRITABLE_FIELDS 里（改机台是正当操作），所以
        `PATCH {"machine": null}` 是能打到库的。没有这层校验的话，
        数据库约束会抛 IntegrityError —— DRF 不认这个异常，用户看到的是
        **500 系统错误**，而真正的原因是"这张单已经派工了，不能把机台清掉"。
        约束负责"绝不允许发生"，这里负责"用中文说清楚为什么不允许"。
        """
        if ("machine" in attrs and attrs["machine"] is None
                and self.instance is not None
                and self.instance.status in self._MACHINE_REQUIRED_STATUSES):
            raise serializers.ValidationError({
                "machine": (
                    f"派工单 {self.instance.dispatch_no} 是"
                    f"「{self.instance.get_status_display()}」，不能清空机台："
                    f"已派工必须有设备。若确实要重新分配机台，请直接改成另一台；"
                    f"若这张单还没落实到机台，应先把状态退回「待派工」。")
            })
        machine = attrs.get('machine')
        if machine is not None and self.instance is not None and machine.workshop != self.instance.workshop:
            raise serializers.ValidationError({'machine': '所选机台不属于派工车间，请选择该车间的机台。'})
        return attrs


class DispatchCreatedSerializer(serializers.Serializer):
    """派工成功后的返回结构 —— 字段名与前端约定一致，不要改。

    注意这里必须显式写 source：这是个**普通 Serializer**（不是
    ModelSerializer），不会自动去调get_xxx_display，
    所以中文标签要自己映射成 get_workshop_display。
    """

    id = serializers.IntegerField()
    dispatch_no = serializers.CharField()
    workshop = serializers.CharField()
    workshop_display = serializers.CharField(source="get_workshop_display")
    machine_name = serializers.CharField(source="machine.name",
                                         allow_null=True)
    team = serializers.CharField()
    plan_qty = serializers.DecimalField(max_digits=12, decimal_places=2)


def org_value_ok(field, value):
    """班组 / 操作工的值必须命中组织架构主数据（2026-11-11 BUG 修复）。

    为什么放在 serializer 而不是模型层：模型要保留历史手填值（CharField），
    不能改 FK、不能清空；约束只加在「写入」这一刻。
    ⚠ 主数据表为空时放行：seed_org 目前没有编排调用（全仓 0 命中），
      演示库可能压根没有组织数据；这时若一律拒绝，所有派工/认领会直接瘫痪。
      等组织架构维护页灌入数据后，校验自动生效 —— 这是数据前提，不是放宽判据。
    历史值兼容由调用方的 serializer 处理（值与 instance 原值相同则放行）。
    """
    if not value:
        return True
    from mdm.models import OrgUnit, Employee, OrgKind
    if field == "team":
        # 降级判据必须看**整张主数据表**，不能看 kind=TEAM 子集：
        # 只建了部门、没配班组时，子集为空但主数据其实已灌 ——
        # 若按子集判空就会全部放行，等于给自由文本留了后门。
        if not OrgUnit.objects.exists():
            return True
        return OrgUnit.objects.filter(
            kind=OrgKind.TEAM, is_active=True, name=value).exists()
    if not Employee.objects.exists():
        return True
    qs = Employee.objects.filter(is_active=True)
    return qs.filter(name=value).exists() or qs.filter(employee_no=value).exists()


def org_field_error(field):
    if field == "team":
        return "班组须取自组织架构的班组（OrgUnit.kind=TEAM）主数据，不能随意填写"
    return "操作工须取自组织架构的在职人员（Employee）主数据，不能随意填写"


class DispatchIn(serializers.Serializer):
    """派工入参：{"plans": [...]}"""

    plans = serializers.ListField(child=serializers.DictField(), allow_empty=False)

    def validate_plans(self, v):
        """逐条校验派工计划，把错误定位到**第几条**，而不是笼统地说"参数错误"。

        为什么前端需要这个精度：派工是批量操作，一次提交 4~6 条计划很常见。
        只说"参数错误"的话，前端只能整单标红，用户得自己一条条试。
        """
        seen_ws = set()
        for i, p in enumerate(v):
            if not p.get("workshop"):
                raise serializers.ValidationError(f"第 {i + 1} 条缺少 workshop（车间）")
            qty = p.get("plan_qty")
            try:
                qty = float(qty)
            except (TypeError, ValueError):
                raise serializers.ValidationError(f"第 {i + 1} 条 plan_qty 不是数字")
            if qty <= 0:
                raise serializers.ValidationError(f"第 {i + 1} 条 plan_qty 必须大于 0")
            seen_ws.add(p["workshop"])
            t = p.get("team")
            if t and not org_value_ok("team", t):
                raise serializers.ValidationError(
                    "第 %d 条班组「%s」不在组织架构班组主数据中" % (i + 1, t))
        return v


class DispatchClaimIn(serializers.Serializer):
    """认领入参：{"operator_name": "张三"}"""

    operator_name = serializers.CharField(max_length=64, allow_blank=True,
                                          default="")


class TocRopeWarningSerializer(serializers.ModelSerializer):
    """绳 A1 提前放行记录（只读列表）。

    输出里带上派工单号 / 车间 / 操作人姓名与中文事件名，看板/主管列表
    不必再逐行回查派工单或用户表（避免 N+1）。
    """

    dispatch_no = serializers.CharField(source="dispatch.dispatch_no",
                                        read_only=True)
    workshop = serializers.CharField(source="dispatch.workshop", read_only=True)
    workshop_display = serializers.SerializerMethodField()
    event_type_display = serializers.CharField(source="get_event_type_display",
                                              read_only=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = TocRopeWarning
        fields = [
            "id", "dispatch", "dispatch_no", "workshop", "workshop_display",
            "event_type", "event_type_display",
            "released_at", "earliest_release_at",
            "pb_hours", "early_hours", "early_ratio_of_pb",
            "warning_text",
            "created_by", "created_by_name", "created_at",
        ]
        read_only_fields = fields

    def get_workshop_display(self, obj):
        return obj.dispatch.get_workshop_display()

    def get_created_by_name(self, obj):
        user = obj.created_by if obj.created_by_id else None
        if user is None:
            return None
        return user.get_full_name() or user.username
