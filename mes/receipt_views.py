"""周转标签与生产入库申请接口；仓储确认仍由 WMS 负责。"""
from django.db import DatabaseError
from django.conf import settings
from django.db.models import Q
from django.core import signing
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from common.api import DenyReadonlyRoleWrites
from common.dicts import label_of
from common.scope import scoped
from mes.models import DispatchList, ProductionTurnoverLabel
from mes.scoping import visible_work_orders
from mes.receipt_applications import (CancelledReceiptError, cancel_label_receipt,
                                      create_turnover_label, create_receipt_application,
                                      receipt_cancellation_blocker, validate_legacy_output)


def _label_path(label):
    token = signing.dumps({'label': label.pk}, salt='mes.turnover.label')
    return reverse('production-label-page', args=[token])


def _scan_url(label):
    """只信任管理员配置的手持端可达地址，不使用请求 Host。"""
    import ipaddress
    import os
    from urllib.parse import urlsplit
    base = str(getattr(settings, 'MES_TURNOVER_SCAN_BASE_URL', '') or
               os.environ.get('MES_TURNOVER_SCAN_BASE_URL', '')).strip().rstrip('/')
    try:
        parsed = urlsplit(base)
        host = parsed.hostname
        parsed.port  # reject invalid ports
        if (parsed.scheme not in ('http', 'https') or not host or parsed.username or parsed.password
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment or host.lower() == 'localhost'):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
            if address.is_loopback or address.is_unspecified:
                raise ValueError
        except ValueError:
            if host.lower() == 'localhost' or ':' in host or host.replace('.', '').isdigit():
                raise
        return base + _label_path(label)
    except (ValueError, TypeError):
        return ''


_SCAN_WARNING = '请管理员配置手持设备可访问的系统地址后再打印周转标签。'


def _can_prepare(user):
    return user.has_perm('mes.change_workorder') or user.has_perm('mes.change_dispatchlist')


def _can_cancel(label, user):
    from wms.models import InboundOrder
    if not _can_prepare(user):
        return False
    claim = (label.receipt_claims.filter(inbound_line__isnull=False,
             inbound_line__order__status='confirmed')
             .select_related('inbound_line__order').order_by('-pk').first())
    if not claim:
        return False
    order = claim.inbound_line.order
    return (scoped(InboundOrder, 'warehouse__workshop', shared=True).filter(pk=order.pk).exists()
            and not receipt_cancellation_blocker(order, label))


def _can_confirm_arrival(label, user, task_id):
    from wms.models import InboundStatus, Location, StockOwner, TaskStatus
    from wms.views import can_complete_manual_move, manual_move_authorized, scoped_tasks

    if not task_id or not manual_move_authorized(user):
        return False
    task = (scoped_tasks().select_related('to_location__warehouse', 'from_location__warehouse',
            'inbound_line__order', 'transfer_line__order').filter(pk=task_id).first())
    if not task or not task.to_location_id:
        return False
    visible = set(scoped(Location, 'warehouse__workshop', shared=True).filter(
        pk__in=[task.from_location_id, task.to_location_id]).values_list('pk', flat=True))
    if task.transfer_line_id:
        claim = getattr(task.transfer_line, 'production_claim', None)
        return bool(claim and claim.turnover_label_id == label.pk and
                    can_complete_manual_move(task, True, visible))
    if not task.inbound_line_id:
        return False
    line = task.inbound_line
    claim = getattr(line, 'production_claim', None)
    return bool(claim and claim.turnover_label_id == label.pk and
                task.source_type == 'production_request' and task.status == TaskStatus.PENDING and
                not task.executor and task.to_location_id in visible and
                task.to_location.warehouse.stock_owner == StockOwner.LOCAL and
                line.order.status in (InboundStatus.CONFIRMED, InboundStatus.RECEIVING))


def _label_data(label):
    claim = (label.receipt_claims.filter(Q(transfer_line__isnull=False) |
                (~Q(inbound_line__order__status='cancelled') & Q(inbound_line__isnull=False)) |
                Q(inbound_line__received_qty__gt=0)).select_related('inbound_line__order', 'transfer_line__order')
                .order_by('-pk').first())
    line = (claim.inbound_line or claim.transfer_line) if claim else None
    order = line.order if line else None
    task = line.tasks.order_by('-pk').first() if line else None
    return {'id': label.pk, 'label_no': label.label_no, 'work_order': label.work_order_id,
            'work_order_no': label.work_order.wo_no,
            'dispatch': label.dispatch_id, 'dispatch_no': label.dispatch.dispatch_no if label.dispatch_id else '',
            'quality_batch': label.quality_batch_id, 'batch_no': label.quality_batch.batch_no if label.quality_batch_id else '',
            'material_code': label.material_code, 'material_name': label.material_name,
            'unit': label.unit, 'quantity': str(label.quantity),
            'order_no': order.order_no if order else '', 'order_status': order.get_status_display() if order else '',
            'task_no': task.task_no if task else '', 'task_status': task.get_status_display() if task else '',
            'task_id': task.pk if task else None, 'task_type': task.task_type if task else '', 'location_code': task.to_location.code if task and task.to_location_id else ''}


def _visible_label(label_id):
    label = get_object_or_404(ProductionTurnoverLabel.objects.select_related(
        'work_order', 'dispatch', 'quality_batch'), pk=label_id, work_order__in=visible_work_orders())
    if label.dispatch_id:
        get_object_or_404(scoped(DispatchList, 'workshop', shared=False), pk=label.dispatch_id)
    return label


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def label_qr(request, label_id):
    from mes.scan import qr_svg
    label = _visible_label(label_id)
    url = _scan_url(label)
    if not url:
        return Response({'detail': _SCAN_WARNING}, status=503)
    return Response({**_label_data(label), 'url': url, 'svg': qr_svg(url)})


@login_required
def label_print(request, label_id):
    from mes.scan import qr_svg
    label = _visible_label(label_id)
    url = _scan_url(label)
    return render(request, 'scan/production_label_print.html',
                  {'info': _label_data(label), 'pc_url': _label_path(label), 'qr_svg': qr_svg(url) if url else '',
                   'scan_url': url, 'scan_warning': _SCAN_WARNING if not url else ''})


@login_required
@ensure_csrf_cookie
def label_page(request, token):
    from mes.scan import qr_svg
    try:
        data = signing.loads(token, salt='mes.turnover.label')
        label_id = int(data['label'])
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        from django.http import Http404
        raise Http404('标签无效。')
    label = _visible_label(label_id)
    info = _label_data(label)
    info['can_confirm_arrival'] = _can_confirm_arrival(label, request.user, info['task_id'])
    info['can_cancel'] = _can_cancel(label, request.user)
    url = _scan_url(label)
    return render(request, 'scan/production_label.html', {
        'label_info': info, 'qr_svg': qr_svg(url) if url else '',
        'qr_available': bool(url), 'print_url': reverse('production-label-print', args=[label.pk]),
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def label_pools(request, work_order_id):
    from decimal import Decimal
    from django.db.models import Sum
    from mes.models import ProductionReceiptClaim, WoStatus
    from mes.receipt_applications import _dispatch_output, _pools, _unlabelled_claimed
    wo = get_object_or_404(visible_work_orders().select_related('product', 'route'), pk=work_order_id)
    dispatch_id = request.query_params.get('dispatch')
    dispatch = None
    product = wo.product
    try:
        if dispatch_id:
            dispatch = get_object_or_404(scoped(DispatchList, 'workshop', shared=False), pk=dispatch_id, work_order=wo)
            product, _ = _dispatch_output(wo, dispatch)
        elif wo.status != WoStatus.DONE:
            raise ValueError('工单尚未完工，请选择已完工的派工单。')
        rows = []
        allowed_dispatch_ids = set(scoped(DispatchList, 'workshop', shared=False).filter(
            work_order=wo).values_list('pk', flat=True))
        validate_legacy_output(wo)
        for pool in _pools(wo, dispatch, product):
            dp = pool['dispatch']; batch = pool['batch']
            if dp and dp.pk not in allowed_dispatch_ids:
                continue
            labelled = ProductionTurnoverLabel.objects.filter(work_order=wo, dispatch=dp,
                quality_batch=batch).aggregate(s=Sum('quantity'))['s'] or Decimal(0)
            unlabelled = _unlabelled_claimed(wo, dp.pk if dp else None, batch.pk if batch else None)
            available = max(pool['total'] - labelled - unlabelled, Decimal(0))
            if available:
                rows.append({'dispatch': dp.pk if dp else None, 'dispatch_no': dp.dispatch_no if dp else '',
                    'quality_batch': batch.pk if batch else None, 'batch_no': batch.batch_no if batch else '',
                    'available': str(available), 'unit': label_of('uom', product.unit)})
        return Response({'rows': rows})
    except ValueError as exc:
        return Response({'detail': str(exc)}, status=400)


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def create_label(request, work_order_id):
    wo = get_object_or_404(visible_work_orders(), pk=work_order_id)
    if request.method == 'GET':
        allowed = scoped(DispatchList, 'workshop', shared=False).filter(work_order=wo).values('pk')
        labels = ProductionTurnoverLabel.objects.filter(work_order=wo).filter(
            Q(dispatch__isnull=True) | Q(dispatch_id__in=allowed)).select_related('work_order', 'dispatch', 'quality_batch')
        dispatch_filter = request.query_params.get('dispatch')
        if dispatch_filter:
            labels = labels.filter(dispatch_id=dispatch_filter)
        return Response({'items': [_label_data(label) for label in labels.order_by('-id')[:100]]})
    if not _can_prepare(request.user):
        return Response({'detail': '没有生产单据操作权限。'}, status=403)
    dispatch_id = request.data.get('dispatch') or None
    if dispatch_id:
        get_object_or_404(scoped(DispatchList, 'workshop', shared=False), pk=dispatch_id, work_order=wo)
    if not request.data.get('request_key'):
        return Response({'detail': '缺少制签请求标识。'}, status=400)
    try:
        label = create_turnover_label(wo.pk, dispatch_id=int(dispatch_id) if dispatch_id else None,
            batch_id=int(request.data['quality_batch']) if request.data.get('quality_batch') else None,
            quantity=request.data.get('quantity'), actor=request.user.username, request_key=request.data.get('request_key'))
    except (TypeError, ValueError) as exc:
        return Response({'detail': str(exc)}, status=400)
    except DatabaseError:
        return Response({'detail': '标签暂未生成，请刷新后重试。'}, status=503)
    return Response(_label_data(label), status=201)


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def label_application(request, label_id):
    label = _visible_label(label_id)
    if request.method == 'GET':
        return Response(_label_data(label))
    if not _can_prepare(request.user):
        return Response({'detail': '没有生产单据操作权限。'}, status=403)
    if not str(request.data.get('source_station') or '').strip():
        return Response({'detail': '请填写取货位置。'}, status=400)
    try:
        order = create_receipt_application(label.work_order_id, dispatch_id=label.dispatch_id,
            turnover_label_id=label.pk, quantity=label.quantity,
            request_key=request.data.get('request_key'), actor=request.user.username,
            source_station=request.data.get('source_station', ''))
    except CancelledReceiptError as exc:
        return Response({'detail': str(exc), 'code': 'application_cancelled'}, status=409)
    except (TypeError, ValueError) as exc:
        return Response({'detail': str(exc)}, status=400)
    except DatabaseError:
        return Response({'detail': '申请暂未完成，请刷新后核对并重试。'}, status=503)
    info = _label_data(label)
    return Response({'order_no': order.order_no, 'status': order.status,
                     'task_no': info['task_no'], 'task_status': info['task_status'],
                     'can_cancel': _can_cancel(label, request.user),
                     'detail': '已提交入库申请，请安排搬运。'})


@api_view(['POST'])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def cancel_label_application(request, label_id):
    from wms.models import InboundOrder
    label = _visible_label(label_id)
    if not _can_prepare(request.user):
        return Response({'detail': '没有生产单据操作权限。'}, status=403)
    order_no = str(request.data.get('order_no') or '').strip()
    if not order_no:
        return Response({'detail': '请提供要取消的入库单号。'}, status=400)
    claim = (label.receipt_claims.filter(inbound_line__order__order_no=order_no)
             .select_related('inbound_line__order').order_by('-pk').first())
    if not claim or not scoped(InboundOrder, 'warehouse__workshop', shared=True).filter(pk=claim.inbound_line.order_id).exists():
        return Response({'detail': '未找到可操作的入库申请。'}, status=404)
    try:
        order, already = cancel_label_receipt(label, request.user.get_username(), order_no)
    except ValueError as exc:
        return Response({'detail': str(exc)}, status=400)
    except DatabaseError:
        return Response({'detail': '取消未完成，请刷新后核对。'}, status=409)
    return Response({'order_no': order.order_no, 'already': already,
                     'detail': '该申请已取消。' if already else '已取消入库申请，可以重新申请。'})
