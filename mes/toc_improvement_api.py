"""TOC M5 · 改善闭环（POOGI / 约束改善单）接口 —— 列表 / 新建 / 更新 / 关闭。

依据
====
`docs/toc_product_roadmap.md` §3 M5「改善闭环（POOGI / 约束改善单）」：
    「新增轻记录：问题→假设→动作→验收指标→复查日→结论。**必须挂到某条约束
     档案**。Thinking Processes 压缩成两个字段：『根因/假设』+『两难』，
     不建独立工作台。验收看『约束是否变化』，不看效率提升 X%。」
`docs/toc_metrics_framework.md` 首期规则 44（四项中 ≥3 项改善才算有效；
**禁止**用「效率提升 X%」作为改善验收依据）。

端点（DRF ViewSet，挂在 `/api/v1/mes/toc-improvements/`，与 M1 同风格）
=====================================================================
    GET   /api/v1/mes/toc-improvements/              列表（分页；可按 constraint /
                                                     status / workshop / overdue
                                                     筛选；顶层带 summary 计数）
    POST  /api/v1/mes/toc-improvements/              新建（必填 constraint, title,
                                                     hypothesis, action,
                                                     acceptance_metric, owner,
                                                     review_on；默认 open）
    GET   /api/v1/mes/toc-improvements/{id}/         单条
    PATCH /api/v1/mes/toc-improvements/{id}/         更新（部分字段；不可改挂约束；
                                                     PUT 同义，仅更新传入字段）
    POST  /api/v1/mes/toc-improvements/{id}/close/   关闭（必填 conclusion；
                                                     写 closed_at / closed_by）

不会退让的口径
==============
1. **必须挂在某条约束档案上**：`constraint` 必填（FK PROTECT）、创建后**不可改挂**
   （请求里带不同 constraint → 400 `constraint_immutable`）—— 跨约束迁移只随
   M6 约束转移（`POST /toc-constraints/{id}/transfer/`）迁移未完成（open）单。
   挂到已关闭档案 → 400；挂到不存在档案 → 400；挂到不可见车间的档案 → 403。
2. **验收看约束是否变化（规则 44）**：`acceptance_metric` 是文本，写可验证的约束
   变化读数（如「约束工序排队天数下降」）；API 显式拒绝「效率提升 X%」一类写法
   （`_EFFICIENCY_PCT_RE`），模型也不设「效率提升百分比」字段。
3. **关闭必须写结论**：`/close/` 必填 `conclusion`（API 400 + DB CHECK 兜底）；
   关闭是终态（已关闭不可再改 / 不可重复关闭）。
4. **状态机**：open（进行中）→ done（待复查）可经 PATCH 互转；closed 只能走
   `/close/`。过复查日仍未关闭 → 序列化 `review_overdue=true`（「逾期未验收」）。
5. **写权限沿用 M1 同套**：`IsAuthenticated + DenyReadonlyRoleWrites`（只读角色
   写请求一律 403），车间可见性走 `scoped(..., "constraint__workshop", shared=False)`
   + 写前 `assert_in_scope`；看不到的改善单详情/更新/关闭 → 404。
"""

import re

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.scope import assert_in_scope, scoped, visible_workshops
from mes.models import (TocConstraint, TocConstraintStatus, TocImprovement,
                        TocImprovementStatus)

_OPEN = TocImprovementStatus.OPEN
_DONE = TocImprovementStatus.DONE
_CLOSED = TocImprovementStatus.CLOSED

#: 规则 44：验收看「约束是否变化」，不看效率提升 X%。
#: 这里只拦最常见的「效率/产能利用率/OEE/稼动率 … 提升/提高 N%」写法，
#: 提示改成约束读数（约束负荷率 / 约束前在制 / 约束等待中位数 / 超期占比）。
_EFFICIENCY_PCT_RE = re.compile(
    r"(效率|产能利用率|OEE|稼动率)[^，。；;,]{0,6}(提升|提高|增加|上升)"
    r"[^，。；;,]{0,8}[%％]")

_METRIC_RULE44_MESSAGE = (
    "验收指标不能写成「效率提升 X%」：规则 44 要求验收看约束是否变化"
    "（约束负荷率 / 约束前在制 / 约束等待中位数 / 超期占比四项中 ≥3 项改善），"
    "请写成可验证的约束读数，例如「约束工序排队天数下降」「约束负荷率从 104% 降到 90% 以下」")


def _user_name(user):
    if user is None:
        return None
    return user.get_full_name() or user.username


def _fail(message, code="bad_request", status_code=status.HTTP_400_BAD_REQUEST):
    """业务错误统一信封（与 common.api.exception_handler 同形）。"""
    return Response({"code": code, "message": message, "data": None,
                     "detail": message}, status=status_code)


def _validate_acceptance_metric(value):
    text = (value or "").strip()
    if _EFFICIENCY_PCT_RE.search(text):
        raise serializers.ValidationError(_METRIC_RULE44_MESSAGE)
    return value


def _resolve_constraint_for_create(raw_id):
    """新建时解析 constraint：必须存在、可见且未关闭。"""
    constraint = TocConstraint.objects.filter(pk=raw_id).first()
    if constraint is None:
        raise serializers.ValidationError(
            "约束档案不存在（改善单必须挂到某条约束档案上，挂不上的改善不属于 TOC 改善）")
    # 跨车间挂靠 → 403（与 M1 建档越权同一套 assert_in_scope 口径）
    assert_in_scope(constraint.workshop, "车间")
    if constraint.status == TocConstraintStatus.CLOSED:
        raise serializers.ValidationError(
            "该约束档案已关闭，不能在其上新建改善单；请挂到草稿或生效的约束档案上")
    return constraint


class TocImprovementSerializer(serializers.ModelSerializer):
    """读模型：把枚举中文名、约束摘要、逾期未验收一并算好。"""

    constraint_display = serializers.SerializerMethodField()
    constraint_summary = serializers.SerializerMethodField()
    workshop = serializers.SerializerMethodField()
    status_display = serializers.SerializerMethodField()
    review_overdue = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()
    closed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = TocImprovement
        fields = [
            "id", "constraint", "constraint_display", "constraint_summary",
            "workshop", "title", "problem", "hypothesis", "dilemma",
            "action", "acceptance_metric", "owner", "review_on",
            "review_overdue", "status", "status_display", "conclusion",
            "closed_at", "closed_by", "closed_by_name",
            "created_by", "created_by_name", "created_at",
        ]
        read_only_fields = fields

    def get_constraint_display(self, obj):
        c = obj.constraint
        return f"{c.object_ref}（{c.get_constraint_type_display()}）"

    def get_constraint_summary(self, obj):
        c = obj.constraint
        return {
            "id": c.id,
            "workshop": c.workshop,
            "object_type": c.object_type,
            "object_type_display": c.get_object_type_display(),
            "object_ref": c.object_ref,
            "constraint_type": c.constraint_type,
            "constraint_type_display": c.get_constraint_type_display(),
            "status": c.status,
            "status_display": c.get_status_display(),
        }

    def get_workshop(self, obj):
        return obj.constraint.workshop

    def get_status_display(self, obj):
        return obj.get_status_display()

    def get_review_overdue(self, obj):
        """复查日到期仍未关闭 = 逾期未验收（已关闭的不算）。"""
        return obj.status != _CLOSED and obj.review_on < timezone.localdate()

    def get_created_by_name(self, obj):
        return _user_name(obj.created_by)

    def get_closed_by_name(self, obj):
        return _user_name(obj.closed_by)


class TocImprovementCreateIn(serializers.Serializer):
    """新建入参：问题 → 假设 → 动作 → 验收指标 → 复查日。"""

    constraint = serializers.IntegerField(
        error_messages={
            "required": "必须选择挂靠的约束档案（constraint 必填；挂不上的改善不属于 TOC 改善）",
            "invalid": "constraint 必须是约束档案的数字 ID",
            "null": "必须选择挂靠的约束档案（constraint 必填）",
        })
    title = serializers.CharField(
        max_length=128, allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写问题（title）",
            "blank": "问题（title）不能为空",
            "max_length": "问题（title）最长 128 个字符",
        })
    problem = serializers.CharField(
        required=False, allow_blank=True, default="", trim_whitespace=True)
    hypothesis = serializers.CharField(
        allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写根因/假设（hypothesis）",
            "blank": "根因/假设（hypothesis）不能为空",
        })
    dilemma = serializers.CharField(
        required=False, allow_blank=True, default="", trim_whitespace=True)
    action = serializers.CharField(
        allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写改善动作（action）",
            "blank": "改善动作（action）不能为空",
        })
    acceptance_metric = serializers.CharField(
        allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写验收指标（acceptance_metric）：写「约束是否变化」的可验证读数",
            "blank": "验收指标（acceptance_metric）不能为空",
        })
    owner = serializers.CharField(
        max_length=64, allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "必须填写责任人（owner）",
            "blank": "责任人（owner）不能为空",
            "max_length": "责任人（owner）最长 64 个字符",
        })
    review_on = serializers.DateField(
        error_messages={
            "required": "必须填写复查日（review_on，YYYY-MM-DD）",
            "invalid": "复查日格式应为 YYYY-MM-DD",
            "null": "必须填写复查日（review_on，YYYY-MM-DD）",
        })

    def validate_constraint(self, value):
        return _resolve_constraint_for_create(value)

    def validate_acceptance_metric(self, value):
        return _validate_acceptance_metric(value)

    def create(self, validated_data):
        request = self.context["request"]
        user = request.user if getattr(request.user, "is_authenticated", False) else None
        # 新建一律 open；关闭只能走 /close/（必填 conclusion）
        return TocImprovement.objects.create(
            status=_OPEN, closed_at=None, closed_by=None, created_by=user,
            **validated_data)


class TocImprovementUpdateIn(serializers.Serializer):
    """更新入参（全部可选）：只改传入字段；关闭必须走 /close/。"""

    constraint = serializers.IntegerField(required=False)
    title = serializers.CharField(
        max_length=128, allow_blank=False, trim_whitespace=True, required=False,
        error_messages={
            "blank": "问题（title）不能为空",
            "max_length": "问题（title）最长 128 个字符",
        })
    problem = serializers.CharField(
        required=False, allow_blank=True, trim_whitespace=True)
    hypothesis = serializers.CharField(
        allow_blank=False, trim_whitespace=True, required=False,
        error_messages={"blank": "根因/假设（hypothesis）不能为空"})
    dilemma = serializers.CharField(
        required=False, allow_blank=True, trim_whitespace=True)
    action = serializers.CharField(
        allow_blank=False, trim_whitespace=True, required=False,
        error_messages={"blank": "改善动作（action）不能为空"})
    acceptance_metric = serializers.CharField(
        allow_blank=False, trim_whitespace=True, required=False,
        error_messages={"blank": "验收指标（acceptance_metric）不能为空"})
    owner = serializers.CharField(
        max_length=64, allow_blank=False, trim_whitespace=True, required=False,
        error_messages={
            "blank": "责任人（owner）不能为空",
            "max_length": "责任人（owner）最长 64 个字符",
        })
    review_on = serializers.DateField(
        required=False,
        error_messages={
            "invalid": "复查日格式应为 YYYY-MM-DD",
            "null": "复查日不能为空",
        })
    status = serializers.ChoiceField(
        choices=[_OPEN, _DONE], required=False,
        error_messages={
            "invalid_choice": (
                "状态只能是 open（进行中）或 done（待复查）；"
                "关闭（closed）请走 /close/ 并填写结论（conclusion）"),
            "null": "状态不能为空",
        })

    def validate_constraint(self, value):
        # 「不同约束不能串」：改善单创建后不能改挂到别的约束档案。
        if self.instance is not None and value != self.instance.constraint_id:
            raise serializers.ValidationError(
                "改善单不能改挂到别的约束档案（跨约束只随 M6 约束转移迁移 open 改善单）")
        return value

    def validate_acceptance_metric(self, value):
        return _validate_acceptance_metric(value)

    def validate(self, attrs):
        # 不把 constraint 放进更新字段（相同值也只是校验，不写库）
        attrs.pop("constraint", None)
        return attrs

    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


class TocImprovementCloseIn(serializers.Serializer):
    conclusion = serializers.CharField(
        allow_blank=False, trim_whitespace=True,
        error_messages={
            "required": "关闭改善单必须填写结论（conclusion）：有效 / 无效 / 约束已转移等",
            "blank": "关闭改善单必须填写结论（conclusion）：有效 / 无效 / 约束已转移等",
            "null": "关闭改善单必须填写结论（conclusion）",
        })


class TocImprovementViewSet(viewsets.ReadOnlyModelViewSet):
    """改善单的读 + 新建 / 更新 / 关闭（不提供 DELETE：关闭是终态保留历史）。"""

    serializer_class = TocImprovementSerializer
    # 写权限沿用 M1 同套：只读角色写请求在服务端 403
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def _scoped_qs(self):
        return scoped(TocImprovement, "constraint__workshop", shared=False)

    def _visible_qs(self):
        return (self._scoped_qs()
                .select_related("constraint", "created_by", "closed_by"))

    def _parse_filters(self):
        """解析 / 校验查询参数；返回 (constraint_obj_or_None, workshop_or_None, err)。"""
        params = self.request.query_params
        constraint_obj = None
        raw_constraint = params.get("constraint") or params.get("constraint_id")
        if raw_constraint:
            try:
                cid = int(raw_constraint)
            except (TypeError, ValueError):
                return None, None, _fail(
                    "constraint 必须是约束档案的数字 ID", code="bad_request")
            constraint_obj = (scoped(TocConstraint, "workshop", shared=False)
                              .filter(pk=cid).first())
            if constraint_obj is None:
                return None, None, _fail(
                    "约束档案不存在或不在你的可见范围内",
                    code="constraint_not_found",
                    status_code=status.HTTP_404_NOT_FOUND)
        workshop = params.get("workshop") or None
        if workshop:
            shops = visible_workshops()
            if shops is not None and workshop not in set(shops):
                return None, None, _fail(
                    f"你看不到车间 {workshop} 的数据",
                    code="workshop_not_visible",
                    status_code=status.HTTP_403_FORBIDDEN)
        return constraint_obj, workshop, None

    def get_queryset(self):
        qs = self._visible_qs()
        params = self.request.query_params
        raw_constraint = params.get("constraint") or params.get("constraint_id")
        if raw_constraint:
            try:
                qs = qs.filter(constraint_id=int(raw_constraint))
            except (TypeError, ValueError):
                return qs.none()
        status_value = params.get("status")
        if status_value:
            qs = qs.filter(status=status_value)
        workshop = params.get("workshop")
        if workshop:
            qs = qs.filter(constraint__workshop=workshop)
        if params.get("overdue") in ("1", "true", "True"):
            qs = qs.filter(status__in=[_OPEN, _DONE],
                           review_on__lt=timezone.localdate())
        return qs.order_by("-id")

    def _scope_summary(self, constraint_obj=None, workshop=None):
        base = self._scoped_qs()
        if constraint_obj is not None:
            base = base.filter(constraint=constraint_obj)
        if workshop:
            base = base.filter(constraint__workshop=workshop)
        today = timezone.localdate()
        overdue = base.filter(status__in=[_OPEN, _DONE],
                              review_on__lt=today).count()
        return {
            "total": base.count(),
            "open": base.filter(status=_OPEN).count(),
            "done": base.filter(status=_DONE).count(),
            "closed": base.filter(status=_CLOSED).count(),
            "overdue": overdue,
        }

    def list(self, request, *args, **kwargs):
        constraint_obj, workshop, err = self._parse_filters()
        if err is not None:
            return err
        response = super().list(request, *args, **kwargs)
        data = dict(response.data)
        data["summary"] = self._scope_summary(constraint_obj, workshop)
        response.data = data
        return response

    def create(self, request, *args, **kwargs):
        payload = TocImprovementCreateIn(
            data=request.data, context={"request": request})
        payload.is_valid(raise_exception=True)
        obj = payload.save()
        return Response(
            TocImprovementSerializer(
                obj, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        return self._update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        return self._update(request, *args, **kwargs)

    def _update(self, request, *args, **kwargs):
        pk = kwargs.get("pk")
        with transaction.atomic():
            obj = get_object_or_404(
                self._scoped_qs().select_for_update(), pk=pk)
            if obj.status == _CLOSED:
                return _fail("已关闭的改善单不能再修改（结论已定格）",
                             code="improvement_closed")
            payload = TocImprovementUpdateIn(
                instance=obj, data=request.data, partial=True,
                context={"request": request})
            payload.is_valid(raise_exception=True)
            payload.save()
        reloaded = self._visible_qs().get(pk=pk)
        return Response(self.get_serializer(reloaded).data)

    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        """关闭改善单（必填 conclusion）；关闭后不可再改 / 不可重复关闭。"""
        payload = TocImprovementCloseIn(data=request.data)
        payload.is_valid(raise_exception=True)
        conclusion = payload.validated_data["conclusion"]
        with transaction.atomic():
            obj = get_object_or_404(
                self._scoped_qs().select_for_update(), pk=pk)
            if obj.status == _CLOSED:
                return _fail("该改善单已经关闭，不能重复关闭",
                             code="improvement_already_closed")
            obj.status = _CLOSED
            obj.conclusion = conclusion
            obj.closed_at = timezone.now()
            obj.closed_by = request.user
            obj.save(update_fields=[
                "status", "conclusion", "closed_at", "closed_by"])
        reloaded = self._visible_qs().get(pk=pk)
        return Response(self.get_serializer(reloaded).data)
