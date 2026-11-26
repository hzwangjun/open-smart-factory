"""Small CRM API, shared read/write scopes, immutable stage and quotation history."""
from datetime import timedelta
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q, F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError, APIException
from rest_framework.permissions import IsAuthenticated, BasePermission
from rest_framework.response import Response
from common.units import uom_labels
from common.api import DenyReadonlyRoleWrites
from common.scope import scoped
from .models import Customer, SalesOrder, OrderStatus
from .crm_models import (CRMProfile, CRMContact, CRMOpportunity, CRMStageEvent, CRMActivity,
                         CRMQuotation, CRMQuoteLine, CRMTarget, CRMReceipt, CRMInvoice,
                         CRMRefund, CRMServiceCase, STAGES)

MONEY=Decimal('0.01')


def manager(user):
    return user.is_superuser or user.has_perm('om.view_all_crm_data') or user.groups.filter(name__in=['系统管理员','厂长']).exists()


class CRMAccess(BasePermission):
    def has_permission(self, request, view):
        u=request.user
        return u.is_authenticated and (manager(u) or u.has_perm('om.view_salesorder') or u.groups.filter(name='销售员').exists())


PERMS=[IsAuthenticated, DenyReadonlyRoleWrites, CRMAccess]


def customers(user):
    qs=Customer.objects.all()
    return qs if manager(user) else qs.filter(Q(crm__owner=user)|Q(crm__shared_with=user)).distinct()


def opportunities(user):
    qs=CRMOpportunity.objects.select_related('customer','owner')
    return qs if manager(user) else qs.filter(Q(owner=user)|Q(customer__in=customers(user))).distinct()


def orders(user):
    qs=scoped(SalesOrder,'product__workshop').select_related('customer','product','sales_owner')
    return qs if manager(user) else qs.filter(sales_owner=user)


def scope(model,user):
    if model is CRMProfile:return CRMProfile.objects.filter(customer__in=customers(user))
    if model is CRMContact:return CRMContact.objects.filter(customer__in=customers(user))
    if model is CRMOpportunity:return opportunities(user)
    if model is CRMQuotation:return CRMQuotation.objects.filter(opportunity__in=opportunities(user)).select_related('opportunity__customer').prefetch_related('lines__product','lines__order')
    if model is CRMReceipt:return CRMReceipt.objects.filter(order__in=orders(user)).select_related('order')
    if model is CRMInvoice:return CRMInvoice.objects.filter(order__in=orders(user)).select_related('order','customer')
    if model is CRMRefund:return CRMRefund.objects.filter(receipt__in=scope(CRMReceipt,user)).select_related('receipt__order')
    if model is CRMTarget:return CRMTarget.objects.all() if manager(user) else CRMTarget.objects.filter(owner=user)
    if model is CRMServiceCase:return CRMServiceCase.objects.filter(customer__in=customers(user))
    return CRMActivity.objects.filter(Q(owner=user)|Q(opportunity__in=opportunities(user))|Q(customer__in=customers(user))) if not manager(user) else CRMActivity.objects.all()


def ser(model, fields, readonly=()):
    meta=type('Meta',(),{'model':model,'fields':fields,'read_only_fields':readonly})
    return type(model.__name__+'Serializer',(serializers.ModelSerializer,),{'Meta':meta})


RESOURCES={
 'profiles':(CRMProfile,ser(CRMProfile,['id','customer','owner','industry','region','source','grade','shared_with'])),
 'contacts':(CRMContact,ser(CRMContact,['id','customer','name','position','phone','email','remark'])),
 'opportunities':(CRMOpportunity,ser(CRMOpportunity,['id','customer','prospect_name','title','owner','source','stage','expected_amount','expected_date','closed_at','loss_reason','remark','revision','created_at','updated_at'],['stage','closed_at','loss_reason','revision','created_at','updated_at'])),
 'activities':(CRMActivity,ser(CRMActivity,['id','customer','opportunity','owner','kind','content','due_at','completed_at','outcome'],['completed_at'])),
 'targets':(CRMTarget,ser(CRMTarget,['id','owner','month','amount'])),
 'receipts':(CRMReceipt,ser(CRMReceipt,['id','order','reference','kind','amount','received_on','remark','created_at','sync_status','synced_at'],['created_at','sync_status','synced_at'])),
 'invoices':(CRMInvoice,ser(CRMInvoice,['id','order','customer','invoice_no','amount','issued_on','status','remark','created_at','sync_status','synced_at'],['status','created_at','sync_status','synced_at'])),
 'refunds':(CRMRefund,ser(CRMRefund,['id','receipt','reference','amount','refunded_on','reason','created_at','sync_status','synced_at'],['created_at','sync_status','synced_at'])),
 'cases':(CRMServiceCase,ser(CRMServiceCase,['id','customer','order','owner','kind','content','resolution','resolved_at'],['resolved_at'])),
}


def money(value):return str(Decimal(value).quantize(MONEY))


# 账龄分档（accounts receivable aging bands）：区间闭开由 aging_of 统一判，别处不许再写一遍。
# 为什么把"逾期"和"账龄"合成一个量：docs/crm.md 第 20 行定的参考到期日 = 交期 + 客户账期，
# 业务上"这笔款拖了多久"就是今天减这个到期日，另起一个口径会和 overview.balances 对不上。
AGING_BANDS=[('0-30',0,30),('31-60',31,60),('61-90',61,90),('90+',91,None)]


def paid_amount(order):
    """这笔订单**已登记收款**（收款流水，业务口径）。

    为什么集中成一个函数：overview 的余额、账龄分档都要用它。
    写两遍的后果是"订单余额"在两个接口里慢慢变成两个数，而且不会报错
    （AGENTS §36：同一事实不要在两处各算一遍）。预收不冲减余额，见 docs/crm.md。
    """
    # 预收（kind='advance'）不冲减订单余额：它是客户先付、尚未核销到本单的钱，
    # 算进去会让"余额"偏小，而且没人会发现（docs/crm.md 明确两者不等同）。
    return sum((r.amount for r in order.crm_receipts.all() if r.kind=='receipt'),Decimal(0))


def aging_of(rows,customer,today):
    """应收账龄：仅供销售跟进的业务参考，**不等同财务应收**（docs/crm.md 第 20 行）。

    未计价订单不进账龄：没有价格的订单算不出余额，当 0 元计入会让人以为"不欠款"。
    逾期天数 = 今天 − (交期 + 客户账期)，≤0 记为 0（未逾期）。
    """
    buckets={key:{'name':key,'count':0,'amount':Decimal(0)} for key,_,_ in AGING_BANDS}
    details=[]
    for o in rows:
        if o.amount is None:continue
        paid=paid_amount(o)
        balance=o.amount-paid
        if balance<=0:continue
        due=o.delivery_date+timedelta(days=customer.payment_days)
        overdue=max(0,(today-due).days)
        band=next(k for k,lo,hi in AGING_BANDS if overdue>=lo and (hi is None or overdue<=hi))
        buckets[band]['count']+=1;buckets[band]['amount']+=balance
        details.append({'order_no':o.order_no,'balance':money(balance),'due_date':due,
                        'overdue_days':overdue,'band':band})
    total=sum((b['amount'] for b in buckets.values()),Decimal(0))
    return {'bands':[{**b,'amount':money(b['amount'])} for b in buckets.values()],
            'rows':details[:100],'total':money(total),
            'definition':'逾期天数=今天−(承诺交期+客户账期)；未计价订单不进账龄；仅供销售跟进，不等同财务应收。'}


def user_label(user):
    return f'{user.get_full_name()} ({user.username})' if user.get_full_name() else user.username


def row(obj):
    if isinstance(obj,CRMQuotation):
        return {'id':obj.pk,'opportunity':obj.opportunity_id,'title':obj.opportunity.title,'version':obj.version,'status':obj.status,'valid_until':obj.valid_until,'delivery_date':obj.delivery_date,'remark':obj.remark,'customer_name':obj.customer_name,'revision':obj.revision,'total':money(sum((line_total(l) for l in obj.lines.all()),Decimal(0))), 'lines':[{'id':l.pk,'product':l.product_id,'product_name':l.product_name,'quantity':str(l.quantity),'price':str(l.price),'discount_pct':str(l.discount_pct),'unit':l.unit,'order':l.order_id,'order_no':l.order.order_no if l.order_id else None} for l in obj.lines.all()]}
    key=next(k for k,(m,s) in RESOURCES.items() if isinstance(obj,m))
    data=RESOURCES[key][1](obj).data
    if isinstance(obj,CRMOpportunity):data={**data,'customer_name':obj.customer.name if obj.customer else obj.prospect_name,'owner_name':user_label(obj.owner)}
    return data


def line_total(line):return (line.quantity*(line.price*(100-line.discount_pct)/100).quantize(MONEY)).quantize(MONEY)


def validate_relations(data,user):
    if data.get('customer') and not customers(user).filter(pk=data['customer'].pk).exists():raise PermissionDenied('无权访问该客户，请先分配客户负责人')
    if data.get('opportunity') and not opportunities(user).filter(pk=data['opportunity'].pk).exists():raise PermissionDenied('无权访问该商机')
    if data.get('order') and not orders(user).filter(pk=data['order'].pk).exists():raise PermissionDenied('无权访问该订单')
    # 退款要验"原收款流水可见"：看不见这张收款单的人，不许拿它开退款（C-34 写入侧单独校验）。
    receipt=data.get('receipt')
    if receipt and not scope(CRMReceipt,user).filter(pk=receipt.pk).exists():raise PermissionDenied('无权访问该收款流水')
    if data.get('owner') and data['owner']!=user and not manager(user):raise PermissionDenied('只能分配给自己')
    if data.get('owner') and not data['owner'].is_active:raise ValidationError('负责人已停用')


@never_cache
@api_view(['GET','POST','PATCH'])
@permission_classes(PERMS)
def records(request,resource,pk=None):
    if resource not in RESOURCES:raise ValidationError('未知业务类型')
    model,serializer=RESOURCES[resource]
    qs=scope(model,request.user)
    if request.method=='GET':
        if pk:
            obj=get_object_or_404(qs,pk=pk);data=row(obj)
            if model is CRMOpportunity:data['history']=[{'stage':e.stage,'previous':e.previous,'at':e.occurred_at,'reason':e.reason} for e in obj.stage_events.all()]
            return Response(data)
        for key in ['customer','opportunity','owner']:
            if key in request.query_params and hasattr(model,key):
                val=serializers.IntegerField(min_value=1).run_validation(request.query_params[key]);qs=qs.filter(**{key+'_id':val})
        if resource=='opportunities' and request.query_params.get('stage'):qs=qs.filter(stage=request.query_params['stage'])
        q=request.query_params.get('q','').strip()
        if q and model is CRMOpportunity:qs=qs.filter(Q(title__icontains=q)|Q(customer__name__icontains=q)|Q(prospect_name__icontains=q))
        count=qs.count();page=serializers.IntegerField(min_value=1).run_validation(request.query_params.get('page',1))
        return Response({'items':[row(o) for o in qs.order_by('-pk')[(page-1)*50:page*50]],'count':count,'page':page,'page_size':50})
    if pk and model is CRMReceipt:raise ValidationError('收款流水不可修改；更正请联系财务核对原凭证')
    # 发票只允许"作废"这一个写操作：改金额/号码等于改账，和收款流水一样不许（事实留存）。
    void_invoice=False
    if pk and model is CRMInvoice:
        if set(request.data)!={'status'} or request.data.get('status')!='void':raise ValidationError('发票只可作废，不能修改号码或金额；更正请红冲后重开')
        void_invoice=True
    if model in (CRMProfile,CRMTarget) and not manager(request.user):raise PermissionDenied('客户分配和销售目标仅管理人员可维护')
    instance=get_object_or_404(qs,pk=pk) if pk else None
    data=serializer(instance,data=request.data,partial=bool(pk));data.is_valid(raise_exception=True)
    values=data.validated_data;validate_relations(values,request.user)
    merged={**({f.name:getattr(instance,f.name) for f in model._meta.fields} if instance else {}),**values}
    if model is CRMOpportunity:
        if not merged.get('customer') and not str(merged.get('prospect_name','')).strip():raise ValidationError('请选择客户或填写潜客名称')
        if merged.get('expected_amount',0)<0:raise ValidationError('预计金额不能为负')
        if instance and instance.stage in ['won','lost']:raise ValidationError('已结案商机不可修改；请新建后续商机')
    if model is CRMTarget and (merged['month'].day!=1 or merged['amount']<0):raise ValidationError('目标月份应为每月第一天，金额不能为负')
    if model is CRMActivity:
        if not merged.get('customer') and not merged.get('opportunity'):raise ValidationError('跟进需要关联客户或商机')
        if merged.get('opportunity') and merged.get('customer') and merged['opportunity'].customer_id!=merged['customer'].pk:raise ValidationError('商机与客户不一致')
    if model is CRMServiceCase and merged.get('order') and merged['order'].customer_id!=merged['customer'].pk:raise ValidationError('订单与客户不一致')
    if model is CRMReceipt and (values['amount']<=0 or values['received_on']>timezone.localdate()):raise ValidationError('请输入正数金额及不晚于今天的收款日期')
    # PATCH（发票作废）时 amounts 不在提交内容里，用 merged 取最终值；别拿缺省 0 误判。
    if model in (CRMInvoice,CRMRefund) and Decimal(merged['amount'])<=0:raise ValidationError('金额必须为正数')
    if model is CRMInvoice and values.get('issued_on') and values['issued_on']>timezone.localdate():raise ValidationError('开票日期不能晚于今天')
    if model is CRMRefund and values.get('refunded_on') and values['refunded_on']>timezone.localdate():raise ValidationError('退款日期不能晚于今天')
    with transaction.atomic():
        if model is CRMReceipt:
            order=values['order']
            if order.status=='cancelled' or order.amount is None:raise ValidationError('已取消或未计价订单不能登记收款')
            if not SalesOrder.objects.filter(pk=order.pk,updated_at=order.updated_at).update(updated_at=timezone.now()):raise Conflict()
            # 超额校验口径与 paid_amount 一致：只累加登记收款（预收不占订单额度）。
            paid=sum((r.amount for r in order.crm_receipts.all() if r.kind=='receipt'),Decimal(0))
            if merged.get('kind')=='advance':
                # 预收不冲减订单余额，也不受"≤订单金额"限制；超出部分照常登记，由 ERP 侧核销。
                pass
            elif paid+values['amount']>order.amount:raise ValidationError(f'登记收款超过订单金额：订单 {money(order.amount)} 元，已登记 {money(paid)} 元，本笔 {money(values["amount"])} 元；请核对凭证或改登记预收款')
        if model is CRMInvoice and not instance:
            # 累计开票（有效票）≤订单金额；作废票不计入，所以红冲后能重开。
            order=merged['order'];issued=sum((i.amount for i in order.crm_invoices.filter(status='valid')),Decimal(0))
            if issued+values['amount']>order.amount:raise ValidationError(f'累计开票将超过订单金额（已开 {money(issued)} 元），请先作废原票或核对金额')
        if model is CRMRefund and not instance:
            # 退款累计 ≤ 原收款金额，按 receipt 归集；原流水不可改（上面已拒 PATCH）。
            rec=merged['receipt'];refunded=sum((r.amount for r in rec.refunds.all()),Decimal(0))
            if refunded+values['amount']>rec.amount:raise ValidationError(f'退款累计超过原收款 {money(rec.amount)} 元，请核对原凭证')
        if model is CRMOpportunity and instance:
            revision=serializers.IntegerField(min_value=1).run_validation(request.data.get('revision'))
            if not qs.filter(pk=pk,revision=revision).update(revision=F('revision')+1):raise Conflict()
            instance.revision=revision+1
        extra={}
        if model is CRMInvoice and not instance:extra['customer']=merged['order'].customer  # 客户从订单带出，不让用户重复选
        if model in [CRMOpportunity,CRMActivity,CRMServiceCase] and not instance:extra['owner']=values.get('owner',request.user)
        audit_models=[CRMOpportunity,CRMReceipt,CRMInvoice,CRMRefund,CRMServiceCase]
        if model in audit_models:extra['updated_by']=request.user
        if model in audit_models and not instance:extra['created_by']=request.user
        # 作废票保留原行、只翻状态，红冲后可重开全额（累计校验只算 valid）。
        # status 在序列化器里只读，data.save() 不会写它 —— 必须改 instance 本身，
        # 否则 save() 用内存里的旧 status='valid' 整行写回，把作废覆盖掉（实测踩过）。
        if void_invoice:instance.status='void'
        obj=data.save(**extra)
        if model is CRMOpportunity and not instance:CRMStageEvent.objects.create(opportunity=obj,stage='lead',actor=request.user)
        obj.refresh_from_db()
    return Response(row(obj),status=200 if pk else 201)


class Conflict(APIException):
    status_code=409
    default_detail='数据已被修改，请刷新后重试'


@api_view(['POST'])
@permission_classes(PERMS)
def transition(request,pk):
    target=request.data.get('stage');reason=str(request.data.get('reason','')).strip()
    if target not in dict(STAGES):raise ValidationError('无效的销售阶段')
    with transaction.atomic():
        obj=get_object_or_404(opportunities(request.user),pk=pk)
        rev=serializers.IntegerField(min_value=1).run_validation(request.data.get('revision'))
        if target==obj.stage:return Response(row(obj))
        if obj.stage in ['won','lost']:raise ValidationError('已结案商机不可改阶段')
        if target=='lost' and not reason:raise ValidationError('请填写输单原因')
        if target=='won' and not obj.customer_id:raise ValidationError('赢单前请关联正式客户')
        if target=='won':raise ValidationError('请从审核通过的报价转订单，系统自动标记赢单')
        updates={'stage':target,'revision':F('revision')+1,'updated_at':timezone.now(),'updated_by':request.user}
        if target=='lost':updates.update(closed_at=timezone.now(),loss_reason=reason)
        if not CRMOpportunity.objects.filter(pk=pk,revision=rev).update(**updates):raise Conflict()
        CRMStageEvent.objects.create(opportunity=obj,previous=obj.stage,stage=target,actor=request.user,reason=reason)
        obj.refresh_from_db()
    return Response(row(obj))


@api_view(['POST'])
@permission_classes(PERMS)
def sync_to_erp(request,resource,pk):
    """把一条收款/开票/退款推给 ERP。

    业务层职责仅三件：找记录（可见性）→ 调 openplatform.service → 统一落库状态。
    **不碰 HTTP、不 import vendor SDK**（C-301/302）。vendor 未配置时 service 抛
    DependencyUnavailable，由 common.api 统一回 503（约束38）。
    """
    model_map={'receipts':CRMReceipt,'invoices':CRMInvoice,'refunds':CRMRefund}
    if resource not in model_map:raise ValidationError('该业务类型不支持 ERP 同步')
    model=model_map[resource]
    obj=get_object_or_404(scope(model,request.user),pk=pk)
    vendor=str(request.data.get('vendor','')).strip()
    if not vendor:raise ValidationError('请选择要同步的 ERP 系统')
    kind={'receipts':'receipt','invoices':'invoice','refunds':'refund'}[resource]
    # 每个资源给出幂等键与金额字段：收款用 reference，开票用 invoice_no，退款用 reference。
    reference=obj.invoice_no if model is CRMInvoice else obj.reference
    if model is CRMRefund:
        business_date=obj.refunded_on;customer_code=obj.receipt.order.customer.code
    elif model is CRMInvoice:
        business_date=obj.issued_on;customer_code=obj.customer.code if obj.customer_id else obj.order.customer.code
    else:
        business_date=obj.received_on;customer_code=obj.order.customer.code
    from openplatform.erp_sync import sync_record
    status,attempts=sync_record(obj,kind=kind,vendor=vendor,reference=reference,
                                amount=obj.amount,business_date=business_date,
                                customer_code=customer_code)
    # 统一在这里落库，service 只改内存字段 —— 写状态只有这一处。
    obj.save(update_fields=['sync_status','sync_attempts','synced_at','last_sync_error'])
    return Response({'status':status,'attempts':attempts,'sync_status':obj.sync_status,
                     'synced_at':obj.synced_at,'message':'已同步（演示模式，未连接真实 ERP）' if status=='synced' else obj.last_sync_error})


@api_view(['POST'])
@permission_classes(PERMS)
def complete(request,resource,pk):
    if resource not in ['activities','cases']:raise ValidationError('不支持的操作')
    model=RESOURCES[resource][0];obj=get_object_or_404(scope(model,request.user),pk=pk)
    field='completed_at' if resource=='activities' else 'resolved_at'
    note='outcome' if resource=='activities' else 'resolution'
    if not str(request.data.get(note,'')).strip():raise ValidationError('请填写处理结果')
    scope(model,request.user).filter(pk=pk,**{field+'__isnull':True}).update(**{field:timezone.now(),note:str(request.data[note])[:10000]})
    obj.refresh_from_db();return Response(row(obj))


class QuoteItem(serializers.Serializer):
    product=serializers.IntegerField(min_value=1)
    quantity=serializers.DecimalField(max_digits=12,decimal_places=2,min_value=Decimal('.01'))
    price=serializers.DecimalField(max_digits=12,decimal_places=2,min_value=Decimal('0'))
    discount_pct=serializers.DecimalField(max_digits=5,decimal_places=2,min_value=Decimal('0'),max_value=Decimal('100'),default=0)


class QuoteInput(serializers.Serializer):
    opportunity=serializers.IntegerField(min_value=1)
    valid_until=serializers.DateField()
    delivery_date=serializers.DateField()
    remark=serializers.CharField(max_length=10000,allow_blank=True,required=False)
    lines=QuoteItem(many=True,allow_empty=False,max_length=100)


@api_view(['GET','POST'])
@permission_classes(PERMS)
def quotes(request):
    if request.method=='GET':
        qs=scope(CRMQuotation,request.user)
        if request.query_params.get('opportunity'):qs=qs.filter(opportunity_id=serializers.IntegerField(min_value=1).run_validation(request.query_params['opportunity']))
        return Response({'items':[row(o) for o in qs.order_by('-id')[:100]],'count':qs.count()})
    data=QuoteInput(data=request.data);data.is_valid(raise_exception=True);v=data.validated_data
    with transaction.atomic():
        opp=get_object_or_404(opportunities(request.user),pk=v['opportunity'])
        if opp.stage in ['won','lost']:raise ValidationError('商机已结案')
        if not opp.customer_id:raise ValidationError('报价前请关联正式客户')
        if v['valid_until']<timezone.localdate() or v['delivery_date']<timezone.localdate():raise ValidationError('报价有效期及交期不能早于今天')
        # CAS works on SQLite too; a unique constraint additionally protects version allocation.
        if not CRMOpportunity.objects.filter(pk=opp.pk,revision=opp.revision).update(revision=F('revision')+1):raise Conflict()
        latest=opp.quotations.order_by('-version').first()
        obj=CRMQuotation.objects.create(opportunity=opp,version=latest.version+1 if latest else 1,valid_until=v['valid_until'],delivery_date=v['delivery_date'],remark=v.get('remark',''),customer_name=opp.customer.name,created_by=request.user,updated_by=request.user)
        from mdm.models import Product
        for item in v['lines']:
            product=get_object_or_404(scoped(Product),pk=item['product'])
            CRMQuoteLine.objects.create(quotation=obj,product=product,product_name=product.name,unit=product.unit,quantity=item['quantity'],price=item['price'],discount_pct=item['discount_pct'])
    return Response(row(obj),status=201)


@api_view(['POST'])
@permission_classes(PERMS)
def quote_action(request,pk,action):
    with transaction.atomic():
        q=get_object_or_404(scope(CRMQuotation,request.user),pk=pk)
        if action=='convert' and q.status=='converted':return Response(row(q))
        if q.opportunity.stage in ['won','lost']:raise ValidationError('商机已结案')
        if q.opportunity.quotations.filter(version__gt=q.version).exists():raise ValidationError('已有更新的报价版本，请使用最新版')
        if action=='submit' and q.status=='draft':new='submitted'
        elif action=='approve' and q.status=='submitted':
            # 审批人 = 销售负责人(manager) / **商机所属部门负责人** / 显式权限（2026-11-12）。
            # owner 取商机负责人：报价单本身没有归属人字段，谁的机会谁的单。
            from common.org_routing import can_act
            if not (manager(request.user) or can_act(request.user,
                                                     owner=q.opportunity.owner,
                                                     perm='om.approve_crmquotation')):
                raise PermissionDenied(
                    '没有报价审核权：既不是销售负责人，也不是该商机所属部门的负责人')
            new='approved'
        elif action=='convert' and q.status=='approved':new='converted'
        else:raise ValidationError('当前报价状态不支持该操作')
        if q.valid_until<timezone.localdate():raise ValidationError('报价已过有效期，请新建版本')
        rev=serializers.IntegerField(min_value=1).run_validation(request.data.get('revision'))
        values={'status':new,'revision':F('revision')+1,'updated_by':request.user,'updated_at':timezone.now()}
        if new=='approved':values.update(approved_by=request.user,approved_at=timezone.now())
        if not CRMQuotation.objects.filter(pk=pk,revision=rev,status=q.status).update(**values):raise Conflict()
        if new=='submitted' and q.opportunity.stage in ['lead','qualified']:
            opp=q.opportunity
            if not CRMOpportunity.objects.filter(pk=opp.pk,revision=opp.revision).update(stage='quoted',revision=F('revision')+1,updated_at=timezone.now()):raise Conflict()
            CRMStageEvent.objects.create(opportunity=opp,previous=opp.stage,stage='quoted',actor=request.user,reason='提交报价')
        if new=='converted':
            opp=q.opportunity
            if not opp.customer.is_active:raise ValidationError('客户已停用')
            if q.delivery_date<timezone.localdate():raise ValidationError('交期已过，请更新报价')
            if not CRMOpportunity.objects.filter(pk=opp.pk,revision=opp.revision).update(stage='won',closed_at=timezone.now(),revision=F('revision')+1):raise Conflict()
            # Keep the existing MES single-product order contract: one quote -> a linked order batch.
            from mdm.models import Product
            for line in q.lines.all():
                get_object_or_404(scoped(Product),pk=line.product_id)
                price=(line.price*(100-line.discount_pct)/100).quantize(MONEY)
                line.order=SalesOrder.objects.create(order_no=SalesOrder.next_no(),customer=opp.customer,product=line.product,total_qty=line.quantity,price=price,unit=line.unit,delivery_date=q.delivery_date,sales_owner=opp.owner,salesperson=opp.owner.get_full_name() or opp.owner.username,business_date=timezone.localdate(),created_by=request.user,**SalesOrder.ship_to_defaults_from(opp.customer))
                line.save(update_fields=['order'])
            CRMStageEvent.objects.create(opportunity=opp,previous=opp.stage,stage='won',actor=request.user,reason='报价转订单')
        q.refresh_from_db()
    return Response(row(q))


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def options(request):
    from mdm.models import Product
    u=request.user
    users=get_user_model().objects.filter(is_active=True)
    if not manager(u):users=users.filter(pk=u.pk)
    from dashboard.roles import READONLY_ROLES
    can_write=u.is_superuser or not u.groups.filter(name__in=READONLY_ROLES).exists()
    # 退款表单要选"哪张收款流水"：带出订单号与可退余额（原收款−已退），让前端显示而不自己算（C-004）。
    receipt_options=[]
    for r in scope(CRMReceipt,u).select_related('order').order_by('-id')[:1000]:
        already=sum((x.amount for x in r.refunds.all()),Decimal(0))
        receipt_options.append({'id':r.pk,'reference':r.reference,'order_no':r.order.order_no,
                                 'amount':money(r.amount),'refundable':money(r.amount-already),
                                 'kind':r.kind})
    return Response({'current_user_id':u.pk,'manager':manager(u),'can_write':can_write,'can_approve':manager(u) or u.has_perm('om.approve_crmquotation'),'stages':STAGES,
      'users':[{'id':v.pk,'name':user_label(v)} for v in users.order_by('username')[:500]],
      'customers':list(customers(u).filter(is_active=True).values('id','code','name')[:1000]),
      'products':list(scoped(Product).values('id','name','code','unit')[:1000]),
      'opportunities':list(opportunities(u).exclude(stage__in=['won','lost']).values('id','title','customer_id')[:1000]),
      'orders':list(orders(u).exclude(status='cancelled').values('id','order_no','customer_id')[:1000]),
      'receipts':receipt_options})


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def customer_detail(request,pk):
    c=get_object_or_404(customers(request.user),pk=pk)
    profile=CRMProfile.objects.filter(customer=c).first()
    visible_orders=orders(request.user).filter(customer=c).exclude(status='cancelled').prefetch_related('crm_receipts')
    # 账龄只算"有金额、未结清"的订单；金额、到期日、分档全部后端算，前端只显示（C-004）。
    aging=aging_of(list(visible_orders),c,timezone.localdate())
    # 单位在**出接口时**就翻译成中文：`Product.unit` 存的是字典码（wan_piece），
    # 前端再建一份映射就是第二套语义（common/units.py 的模块注释专门警告过这件事）。
    uom=uom_labels()
    return Response({'id':c.pk,'name':c.name,'contact':c.contact,'phone':c.phone,'payment_days':c.payment_days,'credit_limit':str(c.credit_limit),
      'profile':row(profile) if profile else None,'contacts':[row(o) for o in c.crm_contacts.all()],
      'opportunities':[row(o) for o in opportunities(request.user).filter(customer=c)[:100]],
      'activities':[row(o) for o in scope(CRMActivity,request.user).filter(customer=c).order_by('-id')[:100]],
      'cases':[row(o) for o in scope(CRMServiceCase,request.user).filter(customer=c).order_by('-id')[:100]],
      'orders':[{'id':o.pk,'order_no':o.order_no,'amount':money(o.amount) if o.amount is not None else None,'delivered_qty':str(o.delivered_qty),'quantity':str(o.total_qty),'unit':uom.get(o.unit,o.unit),'delivery_date':o.delivery_date,'status':o.get_status_display()} for o in visible_orders[:100]],
      'aging':aging,
      'receipts':[row(o) for o in scope(CRMReceipt,request.user).filter(order__customer=c).order_by('-id')[:100]]})


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def overview(request):
    today=timezone.localdate();start=serializers.DateField().run_validation(request.query_params.get('start',today.replace(day=1).isoformat()));end=serializers.DateField().run_validation(request.query_params.get('end',today.isoformat()))
    if start>end or (end-start).days>1095:raise ValidationError('请选择不超过三年的有效日期范围')
    u=request.user;owner=request.query_params.get('owner')
    visible_orders=orders(u).exclude(status='cancelled').prefetch_related('crm_receipts')
    opps=opportunities(u).prefetch_related('stage_events')
    targets=scope(CRMTarget,u)
    if owner:
        owner=serializers.IntegerField(min_value=1).run_validation(owner)
        visible_orders=visible_orders.filter(sales_owner_id=owner);opps=opps.filter(owner_id=owner);targets=targets.filter(owner_id=owner)
    all_orders=list(visible_orders);period=[o for o in all_orders if start<=(o.business_date or timezone.localtime(o.created_at).date())<=end]
    amount=Decimal(0);unpriced=0;trend={};customer_totals={};product_totals={};performance={};statuses={};units={};first_order={};balances=[];receipts_total=Decimal(0)
    for o in all_orders:
        d=o.business_date or timezone.localtime(o.created_at).date();first_order[o.customer_id]=min(d,first_order.get(o.customer_id,d))
        paid=sum((r.amount for r in o.crm_receipts.all()),Decimal(0))
        receipts_total+=sum((r.amount for r in o.crm_receipts.all() if start<=r.received_on<=end),Decimal(0))
        if o.amount is not None and o.amount>paid:
            due=o.delivery_date+timedelta(days=o.customer.payment_days)
            balances.append({'order_id':o.pk,'order_no':o.order_no,'customer':o.customer.name,'balance':money(o.amount-paid),'estimated_due':due,'overdue_days':max(0,(today-due).days)})
    for o in period:
        d=o.business_date or timezone.localtime(o.created_at).date();key=d.strftime('%Y-%m');statuses[o.get_status_display()]=statuses.get(o.get_status_display(),0)+1
        units[o.unit]=units.get(o.unit,Decimal(0))+o.total_qty
        if o.amount is None:unpriced+=1;continue
        amount+=o.amount;trend[key]=trend.get(key,Decimal(0))+o.amount
        customer_totals[o.customer_id]=customer_totals.get(o.customer_id,Decimal(0))+o.amount
        product_totals[o.product.name]=product_totals.get(o.product.name,Decimal(0))+o.amount
        name=user_label(o.sales_owner) if o.sales_owner_id else '未关联账号'
        performance[name]=performance.get(name,Decimal(0))+o.amount
    # Chart gaps are zero-filled; the prior period uses exactly the same number of days.
    day=start.replace(day=1)
    while day<=end:
        trend.setdefault(day.strftime('%Y-%m'),Decimal(0));day=(day.replace(day=28)+timedelta(days=4)).replace(day=1)
    previous_end=start-timedelta(days=1);previous_start=previous_end-timedelta(days=(end-start).days)
    previous=sum((o.amount for o in all_orders if o.amount is not None and previous_start<=(o.business_date or timezone.localtime(o.created_at).date())<=previous_end),Decimal(0))
    cohort=[o for o in opps if start<=timezone.localtime(o.created_at).date()<=end]
    closed=[o for o in opps if o.closed_at and start<=timezone.localtime(o.closed_at).date()<=end]
    won=sum(o.stage=='won' for o in closed);lost=sum(o.stage=='lost' for o in closed)
    funnel=[{'stage':key,'name':label,'count':sum(o.stage==key for o in opps),'amount':money(sum((o.expected_amount for o in opps if o.stage==key),Decimal(0)))} for key,label in STAGES if key not in ['won','lost']]
    qualified=sum(any(e.stage not in ['lead','lost'] for e in o.stage_events.all()) for o in cohort)
    rates=[{'name':'线索有效率（建档批次）','numerator':qualified,'denominator':len(cohort),'rate':round(qualified/len(cohort)*100,1) if cohort else None}, {'name':'赢单率（结案批次）','numerator':won,'denominator':won+lost,'rate':round(won/(won+lost)*100,1) if won+lost else None}]
    cycles=[(o.closed_at-o.created_at).total_seconds()/86400 for o in closed if o.stage=='won']
    target=sum((t.amount for t in targets.filter(month__gte=start.replace(day=1),month__lte=end.replace(day=1))),Decimal(0))
    target_by_owner={}
    for t in targets.filter(month__gte=start.replace(day=1),month__lte=end.replace(day=1)).select_related('owner'):
        name=user_label(t.owner);target_by_owner[name]=target_by_owner.get(name,Decimal(0))+t.amount
    current_customers={o.customer_id for o in period};new=sum(first_order[c]>=start for c in current_customers)
    amounts=[{'id':i,'name':next(o.customer.name for o in period if o.customer_id==i),'value':money(v)} for i,v in sorted(customer_totals.items(),key=lambda x:x[1],reverse=True)[:10]]
    activities=scope(CRMActivity,u).filter(completed_at__isnull=True).order_by('due_at','id')
    if owner:activities=activities.filter(owner_id=owner)
    return Response({'period':{'start':start,'end':end},'kpis':{'order_amount':money(amount),'order_count':len(period),'active_customers':len(current_customers),'receipt_amount':money(receipts_total),'target':money(target),'attainment':round(amount/target*100,1) if target else None,'win_rate':rates[1]['rate'],'average_cycle_days':round(sum(cycles)/len(cycles),1) if cycles else None,'previous_amount':money(previous),'change_pct':round((amount-previous)/previous*100,1) if previous else None},
      'trend':[{'name':k,'value':money(v)} for k,v in sorted(trend.items())],'funnel':funnel,'conversion':rates,
      'performance':[{'name':n,'actual':money(performance.get(n,0)),'target':money(target_by_owner.get(n,0))} for n in sorted(set(performance)|set(target_by_owner))],
      'customer_top':amounts,'product_top':[{'name':n,'value':money(v)} for n,v in sorted(product_totals.items(),key=lambda x:x[1],reverse=True)[:10]],
      'customer_mix':[{'name':'新成交客户','value':new},{'name':'老客户','value':len(current_customers)-new}],
      'order_status':[{'name':k,'value':v} for k,v in statuses.items()],'quantities':[{'unit':k,'value':str(v)} for k,v in units.items()],
      'todo':[row(o) for o in activities[:20]],'balances':balances[:100],
      'warnings':{'unpriced_orders':unpriced,'unassigned_orders':sum(not o.sales_owner_id for o in period),'legacy_date_orders':sum(o.business_date is None for o in period)},
      'definitions':['金额单位：人民币元；订单额排除取消订单，未计价订单不按零元统计。','历史订单缺少业务日期时按建单日期统计；订单额不等同营业收入。','漏斗为当前阶段存量；有效率追踪所选期间建档批次；赢单率按所选期间结案批次。','目标按所选范围涉及的月份合计，不按天折算；订单余额按订单金额减登记收款，仅供销售跟进，不替代财务应收。']})
