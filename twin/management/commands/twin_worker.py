import time
from django.core.management.base import BaseCommand
from twin.import_service import process_job, reap_stuck_jobs
from twin.models import TwinLightweightJob
from twin.models import TwinGenerationJob
from twin.generation_service import process_generation, reap_generation_jobs
from django.utils import timezone


class Command(BaseCommand):
    help = '处理模型转换队列；--once 处理当前队列后退出，默认持续运行'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true')

    def handle(self, *args, **options):
        from twin.worker_autostart import worker_lock
        with worker_lock('running') as acquired:
            if not acquired:
                self.stderr.write('模型处理服务已在运行')
                return
            self._run_queue(options)

    def _run_queue(self, options):
        while True:
            reap_generation_jobs()
            generation_ids = list(TwinGenerationJob.objects.filter(status__in=['queued', 'remote'], next_poll_at__lte=timezone.now()).order_by('created_at').values_list('id', flat=True)[:5])
            for generation_id in generation_ids:
                self.stdout.write(f'generation {generation_id}: {process_generation(generation_id)}')
            reap_stuck_jobs()
            ids = list(TwinLightweightJob.objects.filter(status='queued').order_by('queued_at').values_list('id', flat=True)[:20])
            for job_id in ids:
                self.stdout.write(f'job {job_id}: {"succeeded" if process_job(job_id) else "failed/skipped"}')
            if options['once']:
                break
            time.sleep(2)
