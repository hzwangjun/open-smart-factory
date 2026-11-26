from django.db import models
from common.models import TimestampMixin, OperatorMixin


class MaterialPlan(TimestampMixin, OperatorMixin):
    """A reviewable material calculation, never a supplier purchase order."""
    work_order = models.OneToOneField('mes.WorkOrder', on_delete=models.CASCADE, related_name='material_plan')
    workshop = models.CharField(max_length=32, blank=True)
    needed_on = models.DateField()
    quantity = models.DecimalField(max_digits=14, decimal_places=3)
    bom = models.JSONField(default=dict)
    messages = models.JSONField(default=list)
    calculation_errors = models.JSONField(null=True, default=None)
    status = models.CharField(max_length=16, default='pending', choices=[('pending', '待确认'), ('confirmed', '已推送'), ('blocked', '待完善BOM'), ('closed', '已结束')])
    revision = models.PositiveIntegerField(default=1)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-id']


class MaterialPlanLine(models.Model):
    plan = models.ForeignKey(MaterialPlan, on_delete=models.CASCADE, related_name='lines')
    material_code = models.CharField(max_length=64)
    material_name = models.CharField(max_length=128)
    unit = models.CharField(max_length=16)
    gross = models.DecimalField(max_digits=14, decimal_places=3)
    issued = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    stock = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    incoming = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    requested = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    shortage = models.DecimalField(max_digits=14, decimal_places=3)

    class Meta:
        ordering = ['material_code', 'id']
        constraints = [models.UniqueConstraint(fields=['plan', 'material_code', 'unit'], name='material_plan_line_unique')]
