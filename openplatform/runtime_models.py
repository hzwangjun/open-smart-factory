"""Durable runtime records; imported by models.py for Django discovery."""
from django.db import models
from django.utils import timezone


class TelemetryMessage(models.Model):
    device = models.ForeignKey('openplatform.Device', on_delete=models.CASCADE)
    message_id = models.CharField(max_length=128)
    collected_at = models.DateTimeField()
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    payload_hash = models.CharField(max_length=64)
    source = models.ForeignKey('openplatform.IotSource', on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['device', 'message_id'], name='uniq_telemetry_message')]
        verbose_name = verbose_name_plural = 'IoT 上报记录'


class TelemetrySample(models.Model):
    message = models.ForeignKey(TelemetryMessage, on_delete=models.CASCADE, related_name='samples')
    identifier = models.CharField(max_length=64)
    value = models.CharField(max_length=256, blank=True)
    num_value = models.FloatField(null=True)

    class Meta:
        verbose_name = verbose_name_plural = 'IoT 历史采样'


class IntegrationCall(models.Model):
    kind = models.CharField(max_length=16)  # northbound / inbound / ai
    target_id = models.PositiveIntegerField()
    request_id = models.CharField(max_length=128)
    payload_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=16, default='running')
    http_status = models.PositiveSmallIntegerField(null=True)
    duration_ms = models.PositiveIntegerField(default=0)
    error_message = models.CharField(max_length=256, blank=True)
    created_by = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    # Only inbound normalized receipts are retained; outbound/AI payloads may contain secrets.
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['kind', 'target_id', 'request_id'], name='uniq_integration_call')]
        ordering = ['-id']
        verbose_name = verbose_name_plural = '平台调用记录'
