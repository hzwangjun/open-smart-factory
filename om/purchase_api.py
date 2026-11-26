from decimal import Decimal
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.decorators import api_view,permission_classes
from rest_framework.permissions import IsAuthenticated,BasePermission
from rest_framework.exceptions import ValidationError,PermissionDenied
from rest_framework.response import Response
from common.api import DenyReadonlyRoleWrites
from common.models import next_no
from common.scope import scoped
from .models import Supplier,SalesOrder
from .purchase_models import PurchaseDemand,PurchaseOrder,PurchaseLine,PurchaseReceipt
from .crm_api import Conflict
from wms.models import Warehouse,Location,InboundOrderLine
from wms.services import create_inbound_order,confirm_inbound_order,receive_inbound_line


def buyer(u):return u.is_superuser or u.groups.filter(name__in=['系统管理员','采购员','生产主管']).exists()
class Access(BasePermission):
    def has_permission(self,request,view):
        u=request.user
        return u.is_authenticated and (buyer(u) or u.has_perm('om.view_supplier') or u.groups.filter(name__in=['仓管员','销售员','计划员']).exists())
PERMS=[IsAuthenticated,DenyReadonlyRoleWrites,Access]
def demands():return scoped(PurchaseDemand)
def purchases():return scoped(PurchaseOrder,'warehouse__workshop').select_related('supplier','warehouse','inbound').prefetch_related('lines__demand','lines__inbound_line','lines__receipts__task')
def material_choices():
    from mdm.models import Product,Bom
    items={p.code:{'code':p.code,'name':p.name,'unit':p.unit} for p in scoped(Product)}
    for b in scoped(Bom,'product__workshop').filter(material__isnull=True).exclude(material_code=''):
        row={'code':b.material_code,'name':b.material_name,'unit':b.unit}
        if b.material_code in items and items[b.material_code]['unit']!=b.unit:continue
        items.setdefault(b.material_code,row)
    return items
def demand_row(d):
    return {'id':d.pk,'demand_no':d.demand_no,'material_plan':d.material_plan_id,'source_wo':d.material_plan.work_order.wo_no if d.material_plan_id else '', 'sales_order':d.sales_order_id,'source_no':d.sales_order.order_no if d.sales_order_id else '', 'material_code':d.material_code,'material_name':d.material_name,'unit':d.unit,'quantity':str(d.quantity),'needed_on':d.needed_on,'status':d.status,'status_label':d.get_status_display(),'revision':d.revision,'remark':d.remark}
def order_row(o):
    rows=[]
    for l in o.lines.all():
        r=l.inbound_line;receipts=list(l.receipts.all());rows.append({'id':l.pk,'demand':demand_row(l.demand),'price':str(l.price),'received':str(r.received_qty if r else 0),'putaway':str(r.putaway_qty if r else 0),'rejected':str(sum((r.rejected for r in receipts),Decimal(0))),'receipts':[{'id':r.pk,'accepted':str(r.accepted),'rejected':str(r.rejected),'reason':r.reason,'batch_no':r.batch_no,'task_no':r.task.task_no if r.task_id else None,'task_status':r.task.status if r.task_id else None} for r in receipts]})
    complete=bool(rows) and all(Decimal(r['putaway'])>=Decimal(r['demand']['quantity']) for r in rows)
    return {'id':o.pk,'order_no':o.order_no,'supplier':o.supplier.name,'warehouse':o.warehouse.name,'warehouse_id':o.warehouse_id,'delivery_date':o.delivery_date,'status':o.status,'status_label':'已入库' if complete else o.get_status_display(),'revision':o.revision,'inbound_no':o.inbound.order_no if o.inbound_id else '', 'amount':str(sum((l.price*l.demand.quantity for l in o.lines.all()),Decimal(0)).quantize(Decimal('.01'))),'lines':rows,'remark':o.remark}
class DemandInput(serializers.Serializer):
    sales_order=serializers.IntegerField(required=False,allow_null=True,min_value=1)
    material_code=serializers.CharField(max_length=64)
    quantity=serializers.DecimalField(max_digits=14,decimal_places=3,min_value=Decimal('.001'))
    needed_on=serializers.DateField()
    remark=serializers.CharField(required=False,allow_blank=True,max_length=256)
class LineInput(serializers.Serializer):
    demand=serializers.IntegerField(min_value=1)
    price=serializers.DecimalField(max_digits=12,decimal_places=2,min_value=Decimal(0))
class OrderInput(serializers.Serializer):
    supplier=serializers.IntegerField(min_value=1)
    warehouse=serializers.IntegerField(min_value=1)
    delivery_date=serializers.DateField()
    lines=LineInput(many=True,allow_empty=False,max_length=100)
    remark=serializers.CharField(required=False,allow_blank=True,max_length=256)
class ReceiptInput(serializers.Serializer):
    line=serializers.IntegerField(min_value=1)
    request_key=serializers.UUIDField()
    accepted=serializers.DecimalField(max_digits=14,decimal_places=3,min_value=Decimal(0))
    rejected=serializers.DecimalField(max_digits=14,decimal_places=3,min_value=Decimal(0),default=0)
    reason=serializers.CharField(max_length=256,required=False,allow_blank=True)
    batch_no=serializers.CharField(max_length=64)
    target_location=serializers.IntegerField(required=False,allow_null=True,min_value=1)


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def options(request):
    return Response({'can_buy':buyer(request.user),'materials':list(material_choices().values()),'suppliers':list(Supplier.objects.filter(is_active=True).values('id','name','code')),'warehouses':list(scoped(Warehouse).values('id','name','code')),'locations':list(scoped(Location,'warehouse__workshop').values('id','code','warehouse_id')),'sales_orders':list(scoped(SalesOrder,'product__workshop').exclude(status__in=['done','cancelled']).values('id','order_no','delivery_date')[:1000]),'demands':[demand_row(d) for d in demands().filter(status='approved').select_related('sales_order')]})


@never_cache
@api_view(['GET','POST'])
@permission_classes(PERMS)
def demand_list(request):
    if request.method=='GET':return Response({'items':[demand_row(d) for d in demands().select_related('sales_order')[:500]]})
    s=DemandInput(data=request.data);s.is_valid(raise_exception=True);v=s.validated_data
    if v['needed_on']<timezone.localdate():raise ValidationError('需求日期不能早于今天')
    material=material_choices().get(v['material_code'])
    if not material:raise ValidationError('请选择已有物料主数据或BOM中的采购物料')
    order=get_object_or_404(scoped(SalesOrder,'product__workshop'),pk=v['sales_order']) if v.get('sales_order') else None
    if order and order.status in ['done','cancelled']:raise ValidationError('该销售订单已完成或取消')
    d=PurchaseDemand.objects.create(demand_no=next_no('PR'),sales_order=order,workshop=order.product.workshop if order else '',material_code=material['code'],material_name=material['name'],unit=material['unit'],quantity=v['quantity'],needed_on=v['needed_on'],remark=v.get('remark',''),created_by=request.user)
    return Response(demand_row(d),status=201)


@api_view(['POST'])
@permission_classes(PERMS)
def demand_action(request,pk,action):
    d=get_object_or_404(demands(),pk=pk)
    # 审批人 = 采购负责人(buyer) / **该部门负责人**（2026-11-12）。
    # 顺序有讲究：先取到单子再判，因为"它是哪个车间的需求"要读了才知道；
    # 而原来的写法在取单之前就拒掉，导致部门负责人永远进不来。
    # 部门口径优先用单据上的 workshop（这张单属于制袋车间），
    # 没有才回落到创建人现在所属部门 —— 后者会随调岗变化，前者不会。
    from common.org_routing import can_act
    if not (buyer(request.user) or can_act(request.user, owner=d.created_by,
                                          workshop=d.workshop,
                                          perm='om.approve_purchasedemand')):
        raise PermissionDenied(
            '没有采购需求审批权：既不是采购负责人，也不是该单据所属部门的负责人')
    rev=serializers.IntegerField(min_value=1).run_validation(request.data.get('revision'))
    if action=='approve' and d.status=='draft':new='approved'
    elif action=='cancel' and d.status in ['draft','approved']:new='cancelled'
    else:raise ValidationError('当前状态不支持此操作')
    if not demands().filter(pk=pk,revision=rev).update(status=new,revision=F('revision')+1,updated_by=request.user,updated_at=timezone.now()):raise Conflict()
    d.refresh_from_db();return Response(demand_row(d))


@never_cache
@api_view(['GET','POST'])
@permission_classes(PERMS)
def order_list(request):
    if request.method=='GET':return Response({'items':[order_row(o) for o in purchases()[:300]]})
    if not buyer(request.user):raise PermissionDenied('只有采购负责人可下采购订单')
    s=OrderInput(data=request.data);s.is_valid(raise_exception=True);v=s.validated_data
    if v['delivery_date']<timezone.localdate():raise ValidationError('交期不能早于今天')
    supplier=get_object_or_404(Supplier,pk=v['supplier'],is_active=True);warehouse=get_object_or_404(scoped(Warehouse),pk=v['warehouse'])
    ids=[x['demand'] for x in v['lines']]
    if len(set(ids))!=len(ids):raise ValidationError('同一采购需求不能重复添加')
    with transaction.atomic():
        o=PurchaseOrder.objects.create(order_no=next_no('PO'),supplier=supplier,warehouse=warehouse,delivery_date=v['delivery_date'],remark=v.get('remark',''),created_by=request.user)
        for row in v['lines']:
            d=get_object_or_404(demands(),pk=row['demand'])
            if d.sales_order_id and d.sales_order.supplier_id and d.sales_order.supplier_id!=supplier.pk:raise ValidationError('该销售订单指定了供应商，请按客户要求采购')
            if not demands().filter(pk=d.pk,status='approved',revision=d.revision).update(status='ordered',revision=F('revision')+1,updated_at=timezone.now()):raise Conflict()
            PurchaseLine.objects.create(order=o,demand=d,price=row['price'])
    return Response(order_row(o),status=201)


@api_view(['POST'])
@permission_classes(PERMS)
def order_action(request,pk,action):
    if not buyer(request.user):raise PermissionDenied('只有采购负责人可确认或取消采购订单')
    with transaction.atomic():
        o=get_object_or_404(purchases(),pk=pk)
        if action=='issue' and o.status=='issued':return Response(order_row(o))
        if o.status!='draft' or action not in ['issue','cancel']:raise ValidationError('仅采购草稿可确认或取消；已确认订单请处理剩余交付')
        rev=serializers.IntegerField(min_value=1).run_validation(request.data.get('revision'))
        new='issued' if action=='issue' else 'cancelled'
        if not PurchaseOrder.objects.filter(pk=pk,revision=rev,status='draft').update(status=new,revision=F('revision')+1,updated_at=timezone.now(),updated_by=request.user):raise Conflict()
        if action=='cancel':
            # Keep historical procurement lines; a cancelled demand can be resubmitted as a new request.
            PurchaseDemand.objects.filter(purchase_line__order=o).update(status='cancelled',revision=F('revision')+1)
        else:
            if not o.supplier.is_active:raise ValidationError('供应商已停用')
            lines=list(o.lines.select_related('demand'))
            inbound=create_inbound_order(o.warehouse,[{'material_code':l.demand.material_code,'material_name':l.demand.material_name,'unit':l.demand.unit,'plan_qty':l.demand.quantity} for l in lines],source_no=o.order_no,actor=request.user.username)
            confirm_inbound_order(inbound,request.user.username)
            for l,r in zip(lines,inbound.lines.order_by('id')):l.inbound_line=r;l.save(update_fields=['inbound_line'])
            PurchaseOrder.objects.filter(pk=pk).update(inbound=inbound)
        o=get_object_or_404(purchases(),pk=pk)
    return Response(order_row(o))


@api_view(['POST'])
@permission_classes(PERMS)
def receive(request,pk):
    s=ReceiptInput(data=request.data);s.is_valid(raise_exception=True);v=s.validated_data
    if v['accepted']+v['rejected']<=0:raise ValidationError('本次验收数量必须大于0')
    if v['rejected'] and not v.get('reason','').strip():raise ValidationError('不合格品必须填写原因，不合格数量不计入库存')
    with transaction.atomic():
        o=get_object_or_404(purchases(),pk=pk);l=get_object_or_404(o.lines.select_related('demand','inbound_line'),pk=v['line'])
        old=PurchaseReceipt.objects.filter(request_key=v['request_key']).first()
        if old:
            if old.line_id!=l.pk or old.accepted!=v['accepted'] or old.rejected!=v['rejected'] or old.batch_no!=v['batch_no'] or old.reason!=v.get('reason',''):raise Conflict()
            return Response(order_row(get_object_or_404(purchases(),pk=pk)))
        if o.status!='issued' or not l.inbound_line_id:raise ValidationError('采购单尚未确认')
        if not PurchaseOrder.objects.filter(pk=pk,revision=o.revision).update(revision=F('revision')+1,updated_at=timezone.now()):raise Conflict()
        if v['accepted']+v['rejected']>l.demand.quantity-l.inbound_line.received_qty:raise ValidationError('本次到货数量超过采购待交数量')
        location=get_object_or_404(scoped(Location,'warehouse__workshop'),pk=v['target_location'],warehouse=o.warehouse) if v.get('target_location') else None
        if v['accepted'] and not location and o.warehouse.wtype!='asrs':raise ValidationError('普通仓合格品需要选择上架货位')
        receipt=PurchaseReceipt.objects.create(line=l,request_key=v['request_key'],accepted=v['accepted'],rejected=v['rejected'],reason=v.get('reason',''),batch_no=v['batch_no'],inspector=request.user,created_by=request.user)
        if v['accepted']:
            # One inbound line may contain multiple delivery batches; the generated task snapshots the batch.
            InboundOrderLine.objects.filter(pk=l.inbound_line_id).update(batch_no=v['batch_no'])
            l.inbound_line.refresh_from_db()
            try:_,task=receive_inbound_line(l.inbound_line,v['accepted'],actor=request.user.username,target_location=location)
            except ValueError as e:raise ValidationError(str(e))
            receipt.task=task;receipt.save(update_fields=['task'])
    return Response(order_row(get_object_or_404(purchases(),pk=pk)))


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def overview(request):
    data=[order_row(o) for o in purchases()]
    active=[o for o in data if o['status']=='issued'];today=timezone.localdate()
    return Response({'demand_pending':demands().filter(status='draft').count(),'demand_approved':demands().filter(status='approved').count(),'ordered_amount':str(sum((Decimal(o['amount']) for o in active),Decimal(0))),'pending_receipt':sum(any(Decimal(l['received'])<Decimal(l['demand']['quantity']) for l in o['lines']) for o in active),'overdue':sum(o['delivery_date']<today and any(Decimal(l['received'])<Decimal(l['demand']['quantity']) for l in o['lines']) for o in active),'pending_putaway':sum(any(Decimal(l['putaway'])<Decimal(l['received']) for l in o['lines']) for o in active),'recent':data[:20]})
