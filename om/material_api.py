from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from common.scope import scoped
from .material_models import MaterialPlan
from .material_planning import recalculate, confirm_plan, plan_row
from .purchase_api import PERMS, buyer


def planner(user):
    return buyer(user) or user.groups.filter(name='计划员').exists()


def plans():
    return scoped(MaterialPlan).select_related('work_order__sales_order','work_order__product').prefetch_related('lines','demands')


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def plan_list(request):
    return Response({'can_plan': planner(request.user), 'items': [plan_row(p) for p in plans()[:500]]})


@api_view(['POST'])
@permission_classes(PERMS)
def plan_action(request, pk, action):
    if not planner(request.user):
        raise PermissionDenied('仅计划员或采购负责人可确认工单缺料')
    plan = get_object_or_404(plans(), pk=pk)
    if action == 'recalculate':
        if plan.status == 'closed':
            raise ValidationError('已结束的工单不能重新核算')
        recalculate()
        plan = get_object_or_404(plans(), pk=pk)
    elif action == 'confirm':
        revision = serializers.IntegerField(min_value=1).run_validation(request.data.get('revision'))
        try:
            plan, stale = confirm_plan(pk, revision, request.user)
        except ValueError as e:
            raise ValidationError(str(e))
        if stale:
            return Response({'detail':'库存、工单或采购信息已变化，已更新缺料明细，请核对后再次确认', 'plan':plan_row(plan)}, status=409)
    else:
        raise ValidationError('不支持的缺料操作')
    return Response(plan_row(plan))
