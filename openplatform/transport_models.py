from django.db import models
from common.models import TimestampMixin


class TransportProfile(TimestampMixin):
    """关联同一南向系统的搬运协议配置；不复制凭据。"""
    system = models.OneToOneField('openplatform.NorthboundSystem', on_delete=models.PROTECT,
                                  related_name='transport_profile')
    protocol = models.CharField(max_length=16, choices=[('rcs_ref', 'RCS 参考协议'), ('generic', '通用 JSON')])
    mode = models.CharField(max_length=16, choices=[('simulation', '模拟')], default='simulation')
    task_path = models.CharField(max_length=256, default='/rcs/rtas/api/robot/controller/task/submit')
    mapping = models.JSONField(default=dict, blank=True)
    states = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=True)


class TransportSimulationTask(TimestampMixin):
    """模拟任务与实际 WMS 任务隔离，模拟结束不会修改业务库存。"""
    profile = models.ForeignKey(TransportProfile, on_delete=models.PROTECT, related_name='simulations')
    task_no = models.CharField(max_length=64)
    robot = models.CharField(max_length=16)
    source = models.CharField(max_length=128)
    destination = models.CharField(max_length=128)
    status = models.CharField(max_length=16, default='accepted')
    last_event = models.CharField(max_length=16, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['profile', 'task_no'], name='open_sim_task_profile_uniq')]
