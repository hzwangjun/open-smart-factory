"""Portable relational CRM records. Money is CNY Decimal; timestamps are timezone aware."""
from django.conf import settings
from django.db import models
from django.db.models import Q
from common.models import TimestampMixin, OperatorMixin


class CRMProfile(TimestampMixin):
    customer = models.OneToOneField('om.Customer', on_delete=models.CASCADE, related_name='crm')
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    industry = models.CharField(max_length=80, blank=True)
    region = models.CharField(max_length=80, blank=True)
    source = models.CharField(max_length=80, blank=True)
    grade = models.CharField(max_length=16, default='普通')
    shared_with = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name='shared_crm_customers')


class CRMContact(TimestampMixin):
    customer = models.ForeignKey('om.Customer', on_delete=models.PROTECT, related_name='crm_contacts')
    name = models.CharField(max_length=64)
    position = models.CharField(max_length=64, blank=True)
    phone = models.CharField(max_length=64, blank=True)
    email = models.EmailField(blank=True)
    remark = models.TextField(blank=True)


STAGES = [('lead','待确认'),('qualified','需求确认'),('quoted','报价'),('sample','打样验证'),('negotiating','商务谈判'),('won','赢单'),('lost','输单')]


class ERPSyncMixin(models.Model):
    """ERP 同步状态字段（抽象基类，不建表）。

    为什么用 mixin：开票 / 收款 / 退款三张表都要同一组同步字段。
    写三遍的后果是改了第一张忘了后两张，三处的"同步失败"慢慢变成三个含义
    （AGENTS §36：同一事实不要在两处各算一遍）。

    幂等键 = 各表自己的 reference（发票号 / 收款凭证号 / 退款流水号），
    每张表上已经 unique —— 不需要再建一张同步流水表，Less is better（C-001）。
    """
    SYNC_PENDING='pending';SYNC_SYNCED='synced';SYNC_FAILED='failed'
    SYNC_CHOICES=[(SYNC_PENDING,'待同步'),(SYNC_SYNCED,'已同步'),(SYNC_FAILED,'同步失败')]
    sync_status=models.CharField(max_length=10,choices=SYNC_CHOICES,default=SYNC_PENDING)
    synced_at=models.DateTimeField(null=True,blank=True)
    sync_attempts=models.PositiveIntegerField(default=0)
    last_sync_error=models.TextField(blank=True)

    class Meta:
        abstract=True


class CRMOpportunity(TimestampMixin, OperatorMixin):
    customer = models.ForeignKey('om.Customer', null=True, blank=True, on_delete=models.PROTECT, related_name='crm_opportunities')
    prospect_name = models.CharField(max_length=128, blank=True)
    title = models.CharField(max_length=160)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='crm_opportunities')
    source = models.CharField(max_length=80, blank=True)
    stage = models.CharField(max_length=20, choices=STAGES, default='lead')
    expected_amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    expected_date = models.DateField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    loss_reason = models.CharField(max_length=256, blank=True)
    revision = models.PositiveIntegerField(default=1)
    remark = models.TextField(blank=True)

    class Meta:
        ordering = ['-updated_at','-id']
        indexes = [models.Index(fields=['owner','stage']), models.Index(fields=['closed_at'])]
        constraints = [models.CheckConstraint(condition=Q(expected_amount__gte=0), name='crm_opportunity_amount_positive')]
        permissions = [('view_all_crm_data','查看全体销售数据')]


class CRMStageEvent(models.Model):
    opportunity = models.ForeignKey(CRMOpportunity, on_delete=models.PROTECT, related_name='stage_events')
    previous = models.CharField(max_length=20, blank=True)
    stage = models.CharField(max_length=20, choices=STAGES)
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.CharField(max_length=256, blank=True)

    class Meta:
        ordering = ['occurred_at','id']


class CRMActivity(TimestampMixin):
    customer = models.ForeignKey('om.Customer', null=True, blank=True, on_delete=models.PROTECT, related_name='crm_activities')
    opportunity = models.ForeignKey(CRMOpportunity, null=True, blank=True, on_delete=models.PROTECT, related_name='activities')
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=16, choices=[('call','电话'),('visit','拜访'),('sample','打样'),('task','待办')], default='task')
    content = models.TextField()
    due_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    outcome = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at','-id']


class CRMQuotation(TimestampMixin, OperatorMixin):
    opportunity = models.ForeignKey(CRMOpportunity, on_delete=models.PROTECT, related_name='quotations')
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=[('draft','草稿'),('submitted','待审核'),('approved','已审核'),('converted','已转订单')], default='draft')
    valid_until = models.DateField()
    delivery_date = models.DateField()
    remark = models.TextField(blank=True)
    customer_name = models.CharField(max_length=128)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ['-created_at','-id']
        constraints = [models.UniqueConstraint(fields=['opportunity','version'], name='crm_quote_version_unique')]
        permissions = [('approve_crmquotation','审核销售报价')]


class CRMQuoteLine(models.Model):
    quotation = models.ForeignKey(CRMQuotation, on_delete=models.CASCADE, related_name='lines')
    product = models.ForeignKey('mdm.Product', on_delete=models.PROTECT)
    product_name = models.CharField(max_length=128)
    unit = models.CharField(max_length=16)
    quantity = models.DecimalField(max_digits=12, decimal_places=2)
    price = models.DecimalField(max_digits=12, decimal_places=2)
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    order = models.OneToOneField('om.SalesOrder', null=True, blank=True, on_delete=models.PROTECT, related_name='crm_quote_line')

    class Meta:
        ordering = ['id']
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0)&Q(price__gte=0)&Q(discount_pct__gte=0)&Q(discount_pct__lte=100), name='crm_quote_line_valid')]


class CRMTarget(TimestampMixin):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    month = models.DateField(help_text='目标月份第一天')
    amount = models.DecimalField(max_digits=16, decimal_places=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['owner','month'], name='crm_month_target_unique'), models.CheckConstraint(condition=Q(amount__gte=0), name='crm_target_positive')]


class CRMReceipt(TimestampMixin, OperatorMixin, ERPSyncMixin):
    order = models.ForeignKey('om.SalesOrder', on_delete=models.PROTECT, related_name='crm_receipts')
    reference = models.CharField(max_length=100, unique=True, help_text='收款凭证号／ERP流水号，禁止重复')
    # 收款 vs 预收：预收是客户先付、尚未核销到这笔订单的钱。
    # 为什么加字段而不是新表：两者都是"钱进来"的凭证流水，字段98%相同；
    # 用 kind 区分即可，且 reference 唯一约束继续覆盖两者（流水号不会撞）。
    # 预收**不冲减订单余额**（docs/crm.md）——paid_amount() 只累加 receipt。
    kind = models.CharField(max_length=10,choices=[('receipt','登记收款'),('advance','预收款')],default='receipt')
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    received_on = models.DateField()
    remark = models.TextField(blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name='crm_receipt_positive')]


class CRMInvoice(TimestampMixin, OperatorMixin, ERPSyncMixin):
    """开票登记。只登记发票号与金额，不算税、不对接金税、不确认收入（财务域留给 ERP）。"""
    order = models.ForeignKey('om.SalesOrder', on_delete=models.PROTECT, related_name='crm_invoices')
    # customer 可空：创建时从订单带出（发票是对着订单开的，客户不该让人再选一遍）。
    customer = models.ForeignKey('om.Customer', null=True, blank=True, on_delete=models.PROTECT, related_name='crm_invoices')
    invoice_no = models.CharField(max_length=100, unique=True, help_text='发票代码+号码，禁止重复（幂等键）')
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    issued_on = models.DateField()
    # 作废保留原行、只改状态：发票是事实，删行会让累计对账失去痕迹。
    status = models.CharField(max_length=10,choices=[('valid','有效'),('void','已作废')],default='valid')
    remark = models.TextField(blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name='crm_invoice_positive')]
        indexes = [models.Index(fields=['customer','issued_on'])]


class CRMRefund(TimestampMixin, OperatorMixin, ERPSyncMixin):
    """退款单。引用原收款流水，原流水不可改；本单另行登记，不冲改原凭证。"""
    receipt = models.ForeignKey(CRMReceipt, on_delete=models.PROTECT, related_name='refunds')
    reference = models.CharField(max_length=100, unique=True, help_text='退款流水号／ERP流水号，禁止重复（幂等键）')
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    refunded_on = models.DateField()
    reason = models.TextField(blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name='crm_refund_positive')]


class CRMServiceCase(TimestampMixin, OperatorMixin):
    customer = models.ForeignKey('om.Customer', on_delete=models.PROTECT, related_name='crm_cases')
    order = models.ForeignKey('om.SalesOrder', null=True, blank=True, on_delete=models.PROTECT)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=16, choices=[('complaint','投诉'),('return','退换货申请'),('reorder','复购跟进')], default='complaint')
    content = models.TextField()
    resolution = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
