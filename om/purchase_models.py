from django.conf import settings
from django.db import models
from django.db.models import Q
from common.models import TimestampMixin, OperatorMixin


class PurchaseDemand(TimestampMixin, OperatorMixin):
    material_plan = models.ForeignKey('om.MaterialPlan',null=True,blank=True,on_delete=models.PROTECT,related_name='demands')
    demand_no=models.CharField(max_length=64,unique=True)
    sales_order=models.ForeignKey('om.SalesOrder',null=True,blank=True,on_delete=models.PROTECT,related_name='purchase_demands')
    workshop=models.CharField(max_length=32,blank=True)
    material_code=models.CharField(max_length=64)
    material_name=models.CharField(max_length=128)
    unit=models.CharField(max_length=16)
    quantity=models.DecimalField(max_digits=14,decimal_places=3)
    needed_on=models.DateField()
    status=models.CharField(max_length=16,choices=[('draft','待审批'),('approved','已批准'),('ordered','已采购'),('cancelled','已取消')],default='draft')
    remark=models.CharField(max_length=256,blank=True)
    revision=models.PositiveIntegerField(default=1)
    class Meta:
        ordering=['-id']
        constraints=[models.CheckConstraint(condition=Q(quantity__gt=0),name='purchase_demand_qty_positive')]


class PurchaseOrder(TimestampMixin, OperatorMixin):
    order_no=models.CharField(max_length=64,unique=True)
    supplier=models.ForeignKey('om.Supplier',on_delete=models.PROTECT,related_name='purchase_orders')
    warehouse=models.ForeignKey('wms.Warehouse',on_delete=models.PROTECT)
    delivery_date=models.DateField()
    status=models.CharField(max_length=16,choices=[('draft','草稿'),('issued','已确认'),('cancelled','已取消')],default='draft')
    inbound=models.OneToOneField('wms.InboundOrder',null=True,blank=True,on_delete=models.PROTECT,related_name='purchase_order')
    revision=models.PositiveIntegerField(default=1)
    remark=models.CharField(max_length=256,blank=True)
    class Meta:
        ordering=['-id']


class PurchaseLine(models.Model):
    order=models.ForeignKey(PurchaseOrder,on_delete=models.CASCADE,related_name='lines')
    demand=models.OneToOneField(PurchaseDemand,on_delete=models.PROTECT,related_name='purchase_line')
    price=models.DecimalField(max_digits=12,decimal_places=2)
    inbound_line=models.OneToOneField('wms.InboundOrderLine',null=True,blank=True,on_delete=models.PROTECT,related_name='purchase_line')
    class Meta:
        ordering=['id']
        constraints=[models.CheckConstraint(condition=Q(price__gte=0),name='purchase_price_nonnegative')]


class PurchaseReceipt(TimestampMixin, OperatorMixin):
    line=models.ForeignKey(PurchaseLine,on_delete=models.PROTECT,related_name='receipts')
    request_key=models.UUIDField(unique=True)
    accepted=models.DecimalField(max_digits=14,decimal_places=3,default=0)
    rejected=models.DecimalField(max_digits=14,decimal_places=3,default=0)
    reason=models.CharField(max_length=256,blank=True)
    batch_no=models.CharField(max_length=64)
    task=models.OneToOneField('wms.WarehouseTask',null=True,blank=True,on_delete=models.PROTECT)
    inspector=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    class Meta:
        ordering=['-id']
        constraints=[models.CheckConstraint(condition=Q(accepted__gte=0)&Q(rejected__gte=0)&(Q(accepted__gt=0)|Q(rejected__gt=0)),name='purchase_receipt_valid')]
