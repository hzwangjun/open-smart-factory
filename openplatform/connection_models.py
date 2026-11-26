from django.db import models
from django.utils import timezone
from common.models import TimestampMixin, OperatorMixin


class IotSource(TimestampMixin, OperatorMixin):
    code = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=128)
    kind = models.CharField(max_length=16, choices=[('modbus_tcp','Modbus TCP'),('opc_ua','OPC UA'),('mqtt','MQTT'),('api','WCS / SCADA API')])
    device = models.ForeignKey('openplatform.Device', null=True, blank=True, on_delete=models.PROTECT, related_name='connections')
    system = models.ForeignKey('openplatform.NorthboundSystem', null=True, blank=True, on_delete=models.PROTECT)
    thing_model = models.ForeignKey('openplatform.ThingModel', null=True, blank=True, on_delete=models.PROTECT)
    workshop = models.CharField(max_length=32, blank=True)
    config = models.JSONField(default=dict)
    mappings = models.JSONField(default=dict)
    enabled = models.BooleanField(default=False)
    interval_seconds = models.PositiveIntegerField(default=30)
    next_poll_at = models.DateTimeField(default=timezone.now, db_index=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=256, blank=True)

    class Meta:
        ordering=['code']
        verbose_name=verbose_name_plural='IoT采集数据源'


class IotCollectJob(models.Model):
    source = models.ForeignKey(IotSource, on_delete=models.CASCADE, related_name='jobs')
    operation = models.CharField(max_length=16, default='collect')
    status = models.CharField(max_length=16, default='queued', db_index=True)
    requested_by = models.ForeignKey('auth.User', null=True, on_delete=models.SET_NULL)
    result = models.JSONField(default=dict)
    error = models.CharField(max_length=256, blank=True)
    fingerprint = models.CharField(max_length=64)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(default=timezone.now)
    claim = models.CharField(max_length=32, blank=True)

    class Meta:
        ordering=['-id']
        constraints=[models.UniqueConstraint(fields=['source'],condition=models.Q(status__in=['queued','running']),name='one_active_iot_job')]
        verbose_name=verbose_name_plural='IoT采集任务'


class ExternalCodeMap(TimestampMixin, OperatorMixin):
    """第三方编码 → 平台设备 的映射表（2026-10-26，四件事的第 4 条）。

    ## 为什么必须有这张表

    第三方系统（WCS / SCADA / MES）给设备编的号跟我们的 `Device.code` **一定不一样**：
      · WCS 可能叫 `SRM-01` / `CV-03`（堆垛机 / 输送线），
      · SCADA 可能叫 `CNC_01` / `LINE2_PRESS`，
      · 有的系统还会**改编码**（换版本、重编资产号）。

    如果把外部编码直接透传到上层（物模型、3D 绑定、告警规则），
    对方改一次编码，**整个孪生就找不到设备了**，而且不报错 —— 只表现为"设备一直是灰的"。
    所以：**上层只认 `Device.code`，外部编码在适配器这一层翻译**。

    ## 设计取舍

    · `system_code` 用字符串而不是外键指向 `NorthboundSystem`：
      有些对接方（如现场 WCS）根本没在"北向系统"里登记，只是给了一个接口地址。
      强行外键会逼人先建系统档案再对接，反而逼人去改表结构。
    · `device` **允许为空**：先批量导入外部编码、再逐条挂设备是常态；
      空 = "这个外部编码我见过，但还没对上我们的设备"，**比丢掉它更好排障**。
    · `unique_together(system_code, external_code)`：同一个系统里编码唯一。
      不加约束的话，同一编码能挂到两台设备上，翻译结果取决于查询顺序 —— 那种不确定性最难查。
    """

    system_code = models.CharField("来源系统编码", max_length=64, db_index=True,
                                   help_text="如 WCS-01 / SCADA-A / MES-ERP")
    external_code = models.CharField("第三方编码", max_length=128, db_index=True,
                                     help_text="对方系统里的设备标识，原样保存，不要改写")
    device = models.ForeignKey("openplatform.Device", null=True, blank=True,
                               on_delete=models.SET_NULL,
                               related_name="code_maps", verbose_name="平台设备")
    remark = models.CharField("备注", max_length=256, blank=True)
    is_active = models.BooleanField("是否启用", default=True)

    class Meta:
        verbose_name = "外部编码映射"
        verbose_name_plural = "外部编码映射"
        ordering = ["system_code", "external_code"]
        constraints = [
            models.UniqueConstraint(fields=["system_code", "external_code"],
                                    name="uniq_external_code_per_system"),
        ]

    def __str__(self):
        return f"{self.system_code}:{self.external_code} → {self.device_id or '未匹配'}"


def resolve_device(system_code, external_code):
    """外部编码 → 平台 `Device`。查不到返回 None（**不抛异常**）。

    为什么返回 None 而不是抛错：采集循环里一条对不上不该让整批采集中断；
    调用方据此把该点标记为"来源不可解析"，比整批失败好。
    """
    from openplatform.models import Device

    if not system_code or not external_code:
        return None
    row = (ExternalCodeMap.objects
           .filter(system_code=system_code, external_code=external_code,
                   is_active=True, device__isnull=False)
           .select_related("device").first())
    return row.device if row else None
