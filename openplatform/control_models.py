from django.conf import settings
from django.db import models
from common.models import TimestampMixin,OperatorMixin

def accepted_default():return True


class DeviceControlPolicy(TimestampMixin,OperatorMixin):
    device=models.OneToOneField('openplatform.Device',on_delete=models.CASCADE,related_name='control_policy')
    enabled=models.BooleanField(default=False)
    mode=models.CharField(max_length=16,default='modbus_tcp')
    source=models.ForeignKey('openplatform.IotSource',null=True,blank=True,on_delete=models.PROTECT)
    api=models.ForeignKey('openplatform.NorthboundApi',null=True,blank=True,on_delete=models.PROTECT)
    identifiers=models.JSONField(default=list)
    api_ack_path=models.CharField(max_length=128,blank=True)
    api_ack_value=models.JSONField(default=accepted_default)


class DeviceCommand(models.Model):
    device=models.ForeignKey('openplatform.Device',on_delete=models.PROTECT,related_name='commands')
    requested_by=models.ForeignKey(settings.AUTH_USER_MODEL,null=True,on_delete=models.SET_NULL)
    # 幂等命名空间（2026-11-12）。
    #
    # 为什么不能继续用 (requested_by, request_id) 做唯一键：SQLite 与 PostgreSQL
    # 的唯一索引里 **NULL 不参与比较**，而 WCS 自动下发没有登录用户
    # （requested_by 为空）。于是同一张任务重试两次，两条 command 都能插进去 ——
    # 唯一约束看起来在，实际对系统任务完全失效，表现为"设备收到两条一样的指令"。
    # 所以把"谁发的"显式物化成字符串：'user:3' / 'system'。
    namespace=models.CharField(max_length=32,default='system',db_index=True)
    # 用途与业务引用：手工下发还是 WCS 派工；ref 填任务号，便于事后对账
    # （"这条指令是为哪张任务发的"）。
    purpose=models.CharField(max_length=24,default='manual',db_index=True)
    ref=models.CharField(max_length=64,blank=True,db_index=True)
    request_id=models.CharField(max_length=64)
    identifier=models.CharField(max_length=64)
    value=models.JSONField()
    request_hash=models.CharField(max_length=64)
    policy_hash=models.CharField(max_length=64)
    status=models.CharField(max_length=16,default='running',db_index=True)
    result=models.JSONField(default=dict)
    created_at=models.DateTimeField(auto_now_add=True)
    finished_at=models.DateTimeField(null=True)

    class Meta:
        ordering=['-id']
        constraints=[models.UniqueConstraint(fields=['namespace','request_id'],name='unique_device_command_request'),models.UniqueConstraint(fields=['device'],condition=models.Q(status='running'),name='one_running_device_command')]
