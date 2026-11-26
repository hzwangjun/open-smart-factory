from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from openplatform.models import Device, TelemetryMessage


class Command(BaseCommand):
    help = '标记长时间无上报的设备离线；可选清理历史采样（幂等键保留）'

    def add_arguments(self, parser):
        parser.add_argument('--offline-seconds', type=int, default=120)
        parser.add_argument('--prune-days', type=int, default=0)

    def handle(self, *args, **options):
        seconds = max(30, options['offline_seconds'])
        count = Device.objects.filter(status='online', last_seen_at__lt=timezone.now()-timedelta(seconds=seconds)).update(status='offline')
        self.stdout.write(f'offline: {count}')
        days = options['prune_days']
        if days >= 1:
            # Retain message receipt hashes to prevent replay after history retention expires.
            from openplatform.models import TelemetrySample
            count, _ = TelemetrySample.objects.filter(message__received_at__lt=timezone.now()-timedelta(days=days)).delete()
            self.stdout.write(f'pruned samples: {count}')
