"""TOC M1 · 约束档案（Constraint Registry）接口 —— 列表 / 建档 / 确认 / 关闭 / 设主。

依据
====
`docs/toc_product_roadmap.md` §3 M1（约束档案规格）、§2.1（识别约束的落点）、
§2.3（执行件与档案的依赖）、§6（M1 是改善 M5 与约束转移 M6 的宾语）；
`docs/toc_metrics_framework.md` §0（不知道就是不知道，不编数）。

端点（DRF ViewSet，挂在 `/api/v1/mes/toc-constraints/`，与 other mes ViewSet 同风格）
==============================================================================
    GET  /api/v1/mes/toc-constraints/                列表（分页；可按 status / type /
                                                     constraint_type / object_type /
                                                     workshop 筛选；按车间可见性过滤）
    POST /api/v1/mes/toc-constraints/                建档（必填：workshop, object_type,
                                                     object_ref, constraint_type,
                                                     rationale, review_on）
    POST /api/v1/mes/toc-constraints/{id}/confirm/   草稿 → 生效（人工确认）
    POST /api/v1/mes/toc-constraints/{id}/primary/   设为主约束（事务内先降旧主再升新主）
    POST /api/v1/mes/toc-constraints/{id}/close/     关闭（必填 close_reason）
    POST /api/v1/mes/toc-constraints/{id}/transfer/  M6 约束转移（管理层；事务内关旧档、
                                                     开新档、设新主、重挂 open 改善单）
    GET  /api/v1/mes/toc-constraints/transfer-hint/  M6 转移候选提示（只读；无按天快照
                                                     → 如实空态，不编候选，列 P2）
    GET  /api/v1/mes/toc-constraints/{id}/           单条

四条不会退让的口径
==================
1. **禁止自动生效**：新建默认 `status=draft`；只有请求里**显式** `status=active`
   （= 人工确认）或另调 `/confirm/` 才生效，并记 `confirmed_by/confirmed_at`。
   本模块**没有任何自动建档入口**；大屏（production-screen / toc-buffer）是只读
   观测，**禁止把「排队最长」候选自动写成约束**（上一轮已裁定队列不是负荷率）。
   DB 的 `active_requires_confirmation` 约束兜底：没有确认时间的 active 写不进去。
2. **只一条主约束**：DB 部分唯一索引 `mes_tocconstraint_one_primary`
   （`is_primary=True` 全表唯一）+ `primary_only_active`（主约束必须生效）。
   `/primary/` 在 `transaction.atomic()` + `select_for_update()` 里先把旧主降级
   再升级本档；并发撞唯一索引 → 409 `primary_conflict`，绝不出现两条主约束。
   **设主限管理层**：`is_primary` 是**全厂唯一**的，车间用户一设主就会降级别车间
   旧主 = 越权改全局状态。判据沿用项目现有的「管理层 = 不限车间」口径
   （`common.workshop_scope.resolve_user_workshops(user) is None`，与
   production-screen 的 `scope_full` 同一来源：超管或角色不限车间）；
   非管理层调 `/primary/` → 403 `primary_forbidden`（可读中文 message），旧主不动。
   建档时仍拒绝直接传 `is_primary=true`（只能走 `/primary/`）。
   **关闭主约束后不自动提拔新主**（避免任何自动生效）；「有生效却无主」的中间态
   在列表顶层 `summary.pending_primary` 可见（`active_count` / `primary_present` /
   `primary` / `pending_primary` / `note`），不必读单条才发现。
3. **关闭必须写原因**：`close_reason` 必填；DB 约束 `closed_requires_reason` 兜底。
   关闭时 `is_primary` 一并清 False（关闭后不能再占主约束）；关闭后可另建新档
   （M6 约束转移雏形：关旧档 → 开新档 → 人工确认 → 设新主）。已关闭档案不可重开。
4. **车间可见性**：读走 `common.scope.scoped(TocConstraint, "workshop", shared=False)`；
   写走 `assert_in_scope()`；`?workshop=` 传入不可见车间 → 403 `workshop_not_visible`
   （与 `/api/v1/dashboard/toc-buffer` 同一套码与文案）。车间字段不可为空：
   约束必须明确归属，不接受"全厂共用"逃避车间隔离。
   **首期限制（team-lead 2026-12-16 拍板接受现状）**：所有约束（含全厂级政策约束）
   都必须挂某一个车间；**不做 `workshop=''` 的全厂共享档案**（那需要另定权限与
   可见性，首期不放开）。

缓冲参数：初值 1.5 个班次（12h），下限 1 个班次（8h）；
班次有效工时取 `settings.WORK_CALENDAR["hours_per_shift"]`（与日历同一口径）。
⚠ **班制变更（如改三班倒 / 每班有效工时 ≠ 8h）必须复核**：DB 约束
`mes_tocconstraint_buffer_min_one_shift` 的 8 小时下限与模型常量
`TOC_BUFFER_MIN_HOURS` 需同步迁移。
4 周后按实测校准的逻辑后面做，本接口只存参数。
"""

import logging

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.enums import Workshop
from common.scope import assert_in_scope, scoped, visible_workshops
from common.workshop_scope import resolve_user_workshops
from mes.models import (TOC_BUFFER_DEFAULT_HOURS, TOC_BUFFER_MIN_HOURS,
                        TOC_SHIFT_HOURS, TocConstraint, TocConstraintStatus,
                        TocConstraintType, TocImprovement, TocImprovementStatus,
                        TocObjectType)

logger = logging.getLogger(__name__)

_ACTIVE = TocConstraintStatus.ACTIVE
_CLOSED = TocConstraintStatus.CLOSED
_DRAFT = TocConstraintStatus.DRAFT


def _user_name(user):
    if user is None:
        return None
    return user.get_full_name() or user.username


def _fail(message, code="bad_request", status_code=status.HTTP_400_BAD_REQUEST):
    """业务错误统一信封（与 common.api.exception_handler 同形）。"""
    return Response({"code": code, "message": message, "data": None,
                     "detail": message}, status=status_code)


def _shift_text(shift_hours):
    d = shift_hours.normalize()
    return format(d, "f") if d != d.to_integral_value() else str(int(d))


def _can_manage_primary(user):
    """能否设主约束：沿用项目「管理层 = 不限车间」的唯一判据。

    与 production-screen 的 `scope_full` / 中间件车间范围同一来源
    （`common.workshop_scope.resolve_user_workshops`）：超管或角色不限车间 → None。
    只读角色即使角色不限车间，也会先被 DenyReadonlyRoleWrites 挡在 403。
    """
    if not (user and getattr(user, "is_authenticated", False)):
        return False
    return resolve_user_workshops(user) is None


class TocConstraintSerializer(serializers.ModelSerializer):
    """读模型：把枚举的中文名、班次数、复核过期一并算好，前端不再自己推导。"""

    workshop_display = serializers.SerializerMethodField()
    object_type_display = serializers.SerializerMethodField()
    constraint_type_display = serializers.SerializerMethodField()
    status_display = serializers.SerializerMethodField()
    buffer_shifts = serializers.SerializerMethodField()
    buffer_min_hours = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()
    confirmed_by_name = serializers.SerializerMethodField()
    closed_by_name = serializers.SerializerMethodField()
    review_overdue = serializers.SerializerMethodField()

    class Meta:
        model = TocConstraint
        fields = [
            "id", "workshop", "workshop_display",
            "object_type", "object_type_display", "object_ref",
            "constraint_type", "constraint_type_display",
            "status", "status_display", "is_primary",
            "rationale", "review_on", "review_overdue",
            "buffer_hours", "buffer_shifts", "buffer_min_hours",
            "remark",
            "created_by", "created_by_name", "created_at",
            "confirmed_by", "confirmed_by_name", "confirmed_at", "activated_on",
            "closed_by", "closed_by_name", "closed_at", "close_reason",
        ]
        read_only_fields = fields

    def get_workshop_display(self, obj):
        return obj.get_workshop_display()

    def get_object_type_display(self, obj):
        return obj.get_object_type_display()

    def get_constraint_type_display(self, obj):
        return obj.get_constraint_type_display()

    def get_status_display(self, obj):
        return obj.get_status_display()

    def get_buffer_shifts(self, obj):
        shifts = obj.buffer_hours / TOC_SHIFT_HOURS
        return float(round(shifts, 2))

    def get_buffer_min_hours(self, obj):
        return float(TOC_BUFFER_MIN_HOURS)

    def get_created_by_name(self, obj):
        return _user_name(obj.created_by)

    def get_confirmed_by_name(self, obj):
        return _user_name(obj.confirmed_by)

    def get_closed_by_name(self, obj):
        return _user_name(obj.closed_by)

    def get_review_overdue(self, obj):
        """生效档案过了复核日还没复核 = 已过期（草稿/已关闭谈不上过期）。"""
        return obj.status == _ACTIVE and obj.review_on < timezone.localdate()


class TocConstraintCreateIn(serializers.Serializer):
    """建档入参（必填校验在这里，错误由 exception_handler 压成字段级 message）。"""

    workshop = serializers.ChoiceField(
        choices=Workshop.choices,
        error_messages={
            "required": "必须选择车间",
            "invalid_choice": "车间不在可选范围内",
            "null": "必须选择车间",
        })
    object_type = serializers.ChoiceField(
        choices=TocObjectType.choices,
        error_messages={
            "required": "必须选择约束对象类型（机台 / 工位 / 班组 / 规则）",
            "invalid_choice": "约束对象类型只能是 machine / workstation / team / policy 之一",
            "null": "必须选择约束对象类型（机台 / 工位 / 班组 / 规则）",
        })
    object_ref = serializers.CharField(
        max_length=128, allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写约束对象（机台编号 / 工位名 / 班组名 / 规则名）",
            "blank": "约束对象不能为空",
            "max_length": "约束对象最长 128 个字符",
        })
    constraint_type = serializers.ChoiceField(
        choices=TocConstraintType.choices,
        error_messages={
            "required": "必须判定约束类型（产能 / 投料 / 政策 / 市场）；未判类型不得建档",
            "invalid_choice": "约束类型只能是 capacity / feeding / policy / market 之一；未判类型不得建档",
            "null": "必须判定约束类型（产能 / 投料 / 政策 / 市场）；未判类型不得建档",
        })
    rationale = serializers.CharField(
        allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写判定依据（负荷读数或队列读数，写明来源）；不设自动生效",
            "blank": "判定依据不能为空（必须写明读数来源）",
        })
    review_on = serializers.DateField(
        error_messages={
            "required": "必须填写复核日（YYYY-MM-DD）",
            "invalid": "复核日格式应为 YYYY-MM-DD",
            "null": "必须填写复核日（YYYY-MM-DD）",
        })
    buffer_hours = serializers.DecimalField(
        max_digits=8, decimal_places=2, required=False,
        default=TOC_BUFFER_DEFAULT_HOURS,
        min_value=TOC_BUFFER_MIN_HOURS,
        error_messages={
            "invalid": "缓冲标准工时必须是数字（单位：小时）",
            "min_value": (
                f"缓冲不得小于 1 个班次（{_shift_text(TOC_BUFFER_MIN_HOURS)} 小时）"),
            "max_digits": "缓冲标准工时数字过长",
            "max_decimal_places": "缓冲标准工时最多两位小数",
        })
    status = serializers.ChoiceField(
        choices=[_DRAFT, _ACTIVE], required=False, default=_DRAFT,
        error_messages={
            "invalid_choice": (
                "新建约束档案只能是 draft（草稿，等待人工确认）"
                "或 active（本次请求即人工确认生效）；closed 请走关闭接口"),
            "null": "新建约束档案只能是 draft 或 active",
        })
    remark = serializers.CharField(
        required=False, allow_blank=True, default="", trim_whitespace=True)

    def to_internal_value(self, data):
        # 主约束只能经 /primary/ 切换（旧主要自动降级，创建路径不走这套），
        # 避免有人以为 POST 里塞 is_primary=true 就能绕过"只一条主约束"。
        raw = data.get("is_primary") if hasattr(data, "get") else None
        if raw not in (None, False, 0, "", "0", "false", "False"):
            raise serializers.ValidationError({
                "is_primary": "主约束只能通过「设为主约束」接口（POST .../primary/）切换，建档时不能直接指定",
            })
        return super().to_internal_value(data)

    def create(self, validated_data):
        request = self.context["request"]
        user = request.user if getattr(request.user, "is_authenticated", False) else None
        status_value = validated_data.pop("status", _DRAFT)
        now = timezone.now()
        if status_value == _ACTIVE:
            # 显式 status=active = 人在这次请求里确认生效（记录确认人/时间）。
            return TocConstraint.objects.create(
                status=_ACTIVE, is_primary=False,
                created_by=user, confirmed_by=user, confirmed_at=now,
                activated_on=timezone.localdate(now), **validated_data)
        return TocConstraint.objects.create(
            status=_DRAFT, is_primary=False,
            created_by=user, confirmed_by=None, confirmed_at=None,
            activated_on=None, **validated_data)


class TocConstraintCloseIn(serializers.Serializer):
    close_reason = serializers.CharField(
        allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "关闭约束档案必须填写关闭原因（被打破 / 转移 / 重判 / 数据修正等）",
            "blank": "关闭约束档案必须填写关闭原因（被打破 / 转移 / 重判 / 数据修正等）",
        })


class TocConstraintTransferIn(serializers.Serializer):
    """M6 约束转移入参：旧档必填关闭原因；新档字段齐全（不生成默认/假数据）。"""

    new_object_type = serializers.ChoiceField(
        choices=TocObjectType.choices,
        error_messages={
            "required": "必须选择新约束对象类型（机台 / 工位 / 班组 / 规则）",
            "invalid_choice": "新约束对象类型只能是 machine / workstation / team / policy 之一",
            "null": "必须选择新约束对象类型（机台 / 工位 / 班组 / 规则）",
        })
    new_object_ref = serializers.CharField(
        max_length=128, allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写新约束对象（机台编号 / 工位名 / 班组名 / 规则名）",
            "blank": "新约束对象不能为空",
            "max_length": "新约束对象最长 128 个字符",
        })
    new_constraint_type = serializers.ChoiceField(
        choices=TocConstraintType.choices,
        error_messages={
            "required": "必须判定新约束类型（产能 / 投料 / 政策 / 市场）；未判类型不得开新档",
            "invalid_choice": "新约束类型只能是 capacity / feeding / policy / market 之一",
            "null": "必须判定新约束类型（产能 / 投料 / 政策 / 市场）",
        })
    rationale = serializers.CharField(
        allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写新约束的判定依据（负荷读数或队列读数，写明来源）",
            "blank": "新约束判定依据不能为空（必须写明读数来源）",
        })
    review_on = serializers.DateField(
        error_messages={
            "required": "必须填写新约束的复核日（review_on，YYYY-MM-DD）",
            "invalid": "复核日格式应为 YYYY-MM-DD",
            "null": "必须填写新约束的复核日（YYYY-MM-DD）",
        })
    # 缓冲重设：不传时按初值 1.5 个班次（12h）给新档（新约束从头校准，不继承旧档）
    buffer_hours = serializers.DecimalField(
        max_digits=8, decimal_places=2, required=False,
        min_value=TOC_BUFFER_MIN_HOURS,
        error_messages={
            "invalid": "缓冲标准工时必须是数字（单位：小时）",
            "min_value": (
                f"缓冲不得小于 1 个班次（{_shift_text(TOC_BUFFER_MIN_HOURS)} 小时）"),
            "max_digits": "缓冲标准工时数字过长",
            "max_decimal_places": "缓冲标准工时最多两位小数",
        })
    # 新档状态：默认 active（转移本身就是「人确认」：记确认人/时间并设为主）；
    # 传 draft 则新档只是草稿（不设主，需另走 /confirm/ + /primary/）。
    status = serializers.ChoiceField(
        choices=[_DRAFT, _ACTIVE], required=False, default=_ACTIVE,
        error_messages={
            "invalid_choice": (
                "新档案状态只能是 active（默认：人工确认生效并设为主）"
                "或 draft（草稿，暂不设主）"),
            "null": "新档案状态只能是 active 或 draft",
        })
    remark = serializers.CharField(
        required=False, allow_blank=True, default="", trim_whitespace=True)
    close_reason = serializers.CharField(
        allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": ("约束转移必须填写关闭旧档的原因（close_reason）："
                         "旧约束为什么不再是约束（被打破 / 转移 / 重判 / 数据修正）"),
            "blank": ("约束转移必须填写关闭旧档的原因（close_reason）："
                      "旧约束为什么不再是约束（被打破 / 转移 / 重判 / 数据修正）"),
            "null": "约束转移必须填写关闭旧档的原因（close_reason）",
        })


class TocConstraintViewSet(viewsets.ReadOnlyModelViewSet):
    """约束档案的读 + 四个受控写动作（建档 / 确认 / 设主 / 关闭）。

    为什么继承 ReadOnlyModelViewSet 而自己写 create：
      不给通用 PUT / PATCH / DELETE —— 档案一旦生效只能「关闭」不能随手改字/删掉，
      否则"约束从何时起、为何关"的留痕会被改没（M1 是 M5/M6 的宾语）。
    """

    serializer_class = TocConstraintSerializer
    # 读放行只读角色（与 toc-buffer 一致）；写由 DenyReadonlyRoleWrites 在服务端挡。
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def _visible_qs(self, lock=False):
        qs = scoped(TocConstraint, "workshop", shared=False)
        if lock:
            # 加锁时不 select_related：可空外键是 LEFT OUTER JOIN，Postgres 上
            # 会报「FOR UPDATE cannot be applied to the nullable side of an outer join」。
            return qs.select_for_update()
        return qs.select_related("created_by", "confirmed_by", "closed_by")

    def get_queryset(self):
        qs = self._visible_qs()
        params = self.request.query_params
        status_value = params.get("status")
        # `type` 与 `constraint_type` 都认：规划/前端口语里「类型」常写作 type。
        constraint_type = params.get("constraint_type") or params.get("type")
        object_type = params.get("object_type")
        workshop = params.get("workshop")
        if status_value:
            qs = qs.filter(status=status_value)
        if constraint_type:
            qs = qs.filter(constraint_type=constraint_type)
        if object_type:
            qs = qs.filter(object_type=object_type)
        if workshop:
            qs = qs.filter(workshop=workshop)
        keyword = params.get("q", "").strip()
        if keyword:
            qs = qs.filter(Q(object_ref__icontains=keyword) | Q(rationale__icontains=keyword)
                           | Q(remark__icontains=keyword))
        if params.get("overdue") == "1":
            qs = qs.filter(self._overdue())
        return qs.order_by("-id")

    @staticmethod
    def _overdue():
        return Q(status=_ACTIVE, review_on__lt=timezone.localdate())

    def _scope_summary(self, shop=None):
        """当前可见范围（可按 ?workshop= 收窄）的主约束状态 —— 让「有生效却无主」看得见。"""
        qs = scoped(TocConstraint, "workshop", shared=False)
        if shop:
            qs = qs.filter(workshop=shop)
        counts = qs.aggregate(
            total_count=Count("pk"), draft_count=Count("pk", filter=Q(status=_DRAFT)),
            active_count=Count("pk", filter=Q(status=_ACTIVE)),
            overdue_count=Count("pk", filter=self._overdue()),
        )
        active_count = counts["active_count"]
        # 主约束只能是 active（DB 约束 primary_only_active），存在即生效主约束。
        primary_obj = qs.filter(is_primary=True).order_by("pk").first()
        primary_present = primary_obj is not None
        # 主约束对象随 summary 下发：列表筛选/翻页后主档案不在当前页时，
        # 前端仍能显示「当前主约束：xxx」，不必退回「已指定（不在本页）」。
        primary = None
        if primary_obj is not None:
            primary = {
                "id": primary_obj.id,
                "object_type": primary_obj.object_type,
                "object_ref": primary_obj.object_ref,
                "constraint_type": primary_obj.constraint_type,
                "is_primary": True,
            }
        pending_primary = active_count > 0 and not primary_present
        note = None
        if pending_primary:
            note = (f"当前范围内有 {active_count} 条生效约束但没有主约束；"
                    "主约束须由管理层人工确认指定（系统不会自动提拔）。")
        return {
            **counts,
            "primary_present": primary_present,
            "primary": primary,
            "pending_primary": pending_primary,
            "note": note,
        }

    def list(self, request, *args, **kwargs):
        """列表 + 顶层 `summary`（pending_primary 等）；显式 `?workshop=` 不可见 → 403。"""
        shop = request.query_params.get("workshop") or None
        shops = visible_workshops()
        if shop and shops is not None and shop not in set(shops):
            return _fail(f"你看不到车间 {shop} 的数据", code="workshop_not_visible",
                         status_code=status.HTTP_403_FORBIDDEN)
        response = super().list(request, *args, **kwargs)
        data = dict(response.data)
        data["summary"] = self._scope_summary(shop)
        response.data = data
        return response

    def create(self, request, *args, **kwargs):
        payload = TocConstraintCreateIn(data=request.data, context={"request": request})
        payload.is_valid(raise_exception=True)
        values = payload.validated_data
        # 写前车间鉴权：车间用户只能给本车间建档（越权 → 403，不是静默改车间）。
        assert_in_scope(values["workshop"], "车间")
        obj = payload.save()
        return Response(
            TocConstraintSerializer(obj, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED)

    def _reload(self, pk):
        return self._visible_qs().get(pk=pk)

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        """人工确认草稿生效（draft → active），记录确认人与确认时间。"""
        with transaction.atomic():
            obj = get_object_or_404(self._visible_qs(lock=True), pk=pk)
            if obj.status == _ACTIVE:
                return _fail("该约束档案已生效，无需重复确认", code="already_active")
            if obj.status == _CLOSED:
                return _fail("已关闭的约束档案不能重新确认生效；请另建新档",
                             code="constraint_closed")
            now = timezone.now()
            TocConstraint.objects.filter(pk=obj.pk, status=_DRAFT).update(
                status=_ACTIVE, confirmed_by=request.user, confirmed_at=now,
                activated_on=timezone.localdate(now))
        obj = self._reload(pk)
        return Response(self.get_serializer(obj).data)

    @action(detail=True, methods=["post"])
    def primary(self, request, pk=None):
        """设为主约束（全厂唯一，仅管理层）：事务内先降旧主、再升本档。

        权限：只有管理层（不限车间的角色/超管）可调用；非管理层 → 403
        `primary_forbidden`（旧主与目标档都不动，绝不允许车间用户越权改全厂状态）。
        只有生效（active）档案能当主；草稿/已关闭 → 400。
        已经是主约束 → 幂等返回 200（`demoted=False`）。
        并发下若撞唯一索引 → 409 `primary_conflict`（DB 是最终防线）。
        """
        if not _can_manage_primary(request.user):
            return _fail(
                "设主约束会修改全厂唯一的主约束，只有管理层（不限车间的角色）可以操作",
                code="primary_forbidden",
                status_code=status.HTTP_403_FORBIDDEN)
        demoted = False
        try:
            with transaction.atomic():
                obj = get_object_or_404(self._visible_qs(lock=True), pk=pk)
                if obj.status == _DRAFT:
                    return _fail("草稿尚未确认生效，不能设为主约束；请先确认生效",
                                 code="constraint_not_active")
                if obj.status == _CLOSED:
                    return _fail("已关闭的约束档案不能设为主约束；请另开新档",
                                 code="constraint_closed")
                previous = (TocConstraint.objects.select_for_update()
                            .filter(is_primary=True).exclude(pk=obj.pk)
                            .order_by("pk").first())
                if previous is not None:
                    TocConstraint.objects.filter(pk=previous.pk).update(is_primary=False)
                    demoted = True
                if not obj.is_primary:
                    TocConstraint.objects.filter(pk=obj.pk).update(is_primary=True)
        except IntegrityError:
            logger.warning("TOC 主约束切换撞唯一索引 pk=%s", pk)
            return _fail("主约束已被其他操作占用，请刷新后重试",
                         code="primary_conflict", status_code=status.HTTP_409_CONFLICT)
        obj = self._reload(pk)
        data = self.get_serializer(obj).data
        data["demoted"] = demoted
        return Response(data)

    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        """关闭档案（必填 close_reason）；若原为主约束，一并清掉主标记。"""
        payload = TocConstraintCloseIn(data=request.data)
        payload.is_valid(raise_exception=True)
        reason = payload.validated_data["close_reason"]
        with transaction.atomic():
            obj = get_object_or_404(self._visible_qs(lock=True), pk=pk)
            if obj.status == _CLOSED:
                return _fail("该约束档案已经关闭，不能重复关闭",
                             code="constraint_already_closed")
            was_primary = obj.is_primary
            obj.is_primary = False
            obj.status = _CLOSED
            obj.close_reason = reason
            obj.closed_at = timezone.now()
            obj.closed_by = request.user
            obj.save(update_fields=[
                "is_primary", "status", "close_reason", "closed_at", "closed_by"])
        obj = self._reload(pk)
        data = self.get_serializer(obj).data
        data["was_primary"] = was_primary
        return Response(data)

    @action(detail=True, methods=["post"])
    def transfer(self, request, pk=None):
        """M6 约束转移（管理层）：事务内关旧档 → 开新档 → 设新主 → 重挂 open 改善单。

        依据规划 §3 M6「约束转移」：
          · 「由人确认后关旧档、开新档。关闭必填原因」—— 本动作是人工触发，
            **不做自动检测、不自动生效**；
          · 「转移后必须联动：缓冲大小按新约束重设、绳上限重算、改善单重新挂靠」
            —— 缓冲：新档 `buffer_hours` 显式重设（缺省按初值 1.5 班次=12h，
            不继承旧档）；改善单：旧档下 status=open 的单子改挂新档（`moved_improvements`）；
            绳上限/绳 A1 不用落库（`toc_rope.py` 按工单路线的 PB 计算，读取的是
            新档的 `buffer_hours`，所以「重设缓冲」即已联动）。
        事务与权限：
          · 仅管理层（同 `/primary/` 的 `_can_manage_primary`）可调用；
            非管理层 → 403 `transfer_forbidden`，不产生任何变更；
          · 旧档必须可见（跨车间 → 404）；已关闭 → 400 `constraint_closed`；
          · 新档 `status` 默认 active（本次请求即人工确认：confirmed_by/at、
            activated_on 记人，并设为主）；传 `status=draft` 则只开草稿、不设主
            （旧主已随旧档关闭清掉，summary.pending_primary 可见，不自动提拔）；
          · 若当前另有主约束（旧档不是主时可能出现），事务内先降其为非主再升新主，
            返回 `demoted_primary_ids`；撞唯一索引 → 409 `primary_conflict` 并整体回滚；
          · 失败/异常整个事务回滚（旧档仍生效、改善单仍挂旧档）。
        """
        if not _can_manage_primary(request.user):
            return _fail(
                "约束转移会关闭旧档案并新建约束档案（改全厂主约束），"
                "只有管理层（不限车间的角色）可以操作",
                code="transfer_forbidden",
                status_code=status.HTTP_403_FORBIDDEN)
        payload = TocConstraintTransferIn(data=request.data)
        payload.is_valid(raise_exception=True)
        values = payload.validated_data
        close_reason = values["close_reason"]
        new_status = values.get("status", _ACTIVE)
        buffer_hours = values.get("buffer_hours") or TOC_BUFFER_DEFAULT_HOURS
        remark = values.get("remark", "")
        demoted_primary_ids = []
        try:
            with transaction.atomic():
                old = get_object_or_404(self._visible_qs(lock=True), pk=pk)
                if old.status == _CLOSED:
                    return _fail(
                        "旧约束档案已关闭，不能重复转移；请直接新建约束档案并设主",
                        code="constraint_closed")
                if (old.object_type == values["new_object_type"]
                        and old.object_ref == values["new_object_ref"]
                        and old.constraint_type == values["new_constraint_type"]):
                    return _fail("新旧约束的对象与类型完全相同，无需转移",
                                 code="same_constraint")
                now = timezone.now()
                today = timezone.localdate(now)
                user = request.user
                old_was_primary = old.is_primary
                # 主约束全表唯一：先锁并降级其它主（旧主随下面关旧档清掉）
                others = (TocConstraint.objects.select_for_update()
                          .filter(is_primary=True).exclude(pk=old.pk)
                          .order_by("pk"))
                demoted_primary_ids = list(others.values_list("pk", flat=True))
                if demoted_primary_ids:
                    TocConstraint.objects.filter(
                        pk__in=demoted_primary_ids).update(is_primary=False)
                # 1) 关旧档（必填 close_reason；清主标记），旧档保留可查
                old.is_primary = False
                old.status = _CLOSED
                old.close_reason = close_reason
                old.closed_at = now
                old.closed_by = user
                old.save(update_fields=[
                    "is_primary", "status", "close_reason",
                    "closed_at", "closed_by"])
                # 2) 开新档（同一车间；active = 本次人工确认生效并设为主）
                new_kwargs = dict(
                    workshop=old.workshop,
                    object_type=values["new_object_type"],
                    object_ref=values["new_object_ref"],
                    constraint_type=values["new_constraint_type"],
                    rationale=values["rationale"],
                    review_on=values["review_on"],
                    buffer_hours=buffer_hours,
                    remark=remark,
                    created_by=user,
                )
                if new_status == _ACTIVE:
                    new = TocConstraint.objects.create(
                        status=_ACTIVE, is_primary=True,
                        confirmed_by=user, confirmed_at=now,
                        activated_on=today, **new_kwargs)
                else:
                    new = TocConstraint.objects.create(
                        status=_DRAFT, is_primary=False,
                        confirmed_by=None, confirmed_at=None,
                        activated_on=None, **new_kwargs)
                # 3) 改善单重新挂靠：旧档下未完成（open）的改善单改挂新档
                moved = (TocImprovement.objects
                         .filter(constraint=old,
                                 status=TocImprovementStatus.OPEN)
                         .update(constraint=new))
        except IntegrityError:
            logger.warning("TOC 约束转移撞唯一索引 old_pk=%s", pk)
            return _fail("主约束已被其他操作占用，请刷新后重试",
                         code="primary_conflict",
                         status_code=status.HTTP_409_CONFLICT)
        old_data = self.get_serializer(old).data
        new_data = self.get_serializer(new).data
        if new_status == _DRAFT:
            warning = ("新档案为草稿、尚未生效，未自动设为主约束；"
                       "请人工确认生效后再设主（系统不会自动提拔主约束）")
        else:
            warning = None
        return Response({
            "old": old_data,
            "new": new_data,
            "moved_improvements": moved,
            "old_was_primary": old_was_primary,
            "new_is_primary": new.is_primary,
            "demoted_primary_ids": demoted_primary_ids,
            "warning": warning,
        })

    @action(detail=False, methods=["get"], url_path="transfer-hint")
    def transfer_hint(self, request):
        """M6 候选转移提示（只读）。

        规划 §3 M6：候选约束**连续 3 日为最高** → 提示「约束可能已转移」，
        由人确认后关旧档、开新档。
        ⚠ 当前**不实现候选判定**：它依赖按天负荷率历史快照，而系统目前没有
        按天快照（负荷率口径也未成立）→ 如实返回 `available=false`、空候选，
        **不编造候选数据**；列 P2（等按天快照落地后再填 candidates）。
        不自动生效：本接口只读；即使将来有候选，也只是提示，转移必须人工调用
        `POST /api/v1/mes/toc-constraints/{id}/transfer/`。
        """
        return Response({
            "available": False,
            "rule": (
                "候选约束连续 3 日为最高（负荷率第 1）→ 提示「约束可能已转移」；"
                "由人确认后调用 POST /api/v1/mes/toc-constraints/{id}/transfer/ "
                "关旧档开新档"),
            "required_days": 3,
            "candidates": [],
            "reason": (
                "候选判定依赖按天负荷率快照（连续 3 日最高）；当前系统无按天历史"
                "快照，不计算候选、不编造数据（列 P2）"),
            "note": (
                "不自动生效：本接口只读；即使将来有候选，也只是提示，"
                "关旧档/开新档必须人工调用 transfer。"),
            "source": "none",
        })
