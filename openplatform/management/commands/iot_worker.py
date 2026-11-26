import time
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from openplatform.models import IotCollectJob
from openplatform.iot_service import process_job,schedule_due
from openplatform.status_bridge import sweep_stale_equipment


class Command(BaseCommand):
    help='执行只读PLC / MQTT / WCS / SCADA采集任务；不下发设备指令'

    def add_arguments(self,parser):
        parser.add_argument('--once',action='store_true')
        parser.add_argument('--source',type=int)
        parser.add_argument('--no-schedule',action='store_true')
        parser.add_argument('--sweep-interval',type=int,default=30,
                            help='心跳超时横扫间隔（秒）；0 = 关闭，默认 30')

    def handle(self,*args,**options):
        self.stdout.write('IoT worker ready')
        last_sweep=0.0
        try:
            while True:
                close_old_connections()
                # 心跳超时横扫：把"关联了 IoT 但已超时"的在线设备回落成 offline。
                #
                # 为什么必须在 worker 里做而不是只靠 process_job：
                # 采集进程挂了、数据源被人停用、网络断了 —— 这几种情况下
                # **都不会再有 process_job 调用**，设备就会永远停在 online。
                # 只在"成功采集时写 online"是单向的，会留下永远绿色的假象。
                #
                # 每 30 秒一次而不是每轮：主循环是 1 秒级的，横扫是全表扫描，
                # 每轮都扫等于把 CPU 送给一个只在超时边界上才需要做的事。
                interval=options['sweep_interval']
                if interval>0 and time.monotonic()-last_sweep>=interval:
                    try:
                        fell=sweep_stale_equipment()
                        if fell:self.stdout.write(f'心跳超时回落 {fell} 台')
                    except Exception:
                        pass   # 横扫失败不能拖死采集主循环
                    last_sweep=time.monotonic()
                if not options['no_schedule'] and not options['source']:schedule_due()
                rows=IotCollectJob.objects.filter(status='queued')
                if options['source']:rows=rows.filter(source_id=options['source'])
                job=rows.order_by('id').first()
                if job:process_job(job.pk)
                elif options['once']:break
                else:time.sleep(1)
        except KeyboardInterrupt:pass
