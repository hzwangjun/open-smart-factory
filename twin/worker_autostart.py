"""Start one local model worker per database, without an external queue service."""
import errno
import hashlib
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.db import connections


def _lock_path(name):
    database = str(connections['default'].settings_dict['NAME'])
    key = hashlib.sha256(database.encode('utf-8')).hexdigest()[:16]
    directory = Path(settings.BASE_DIR) / 'tmp' / 'twin_worker'
    directory.mkdir(parents=True, exist_ok=True)
    return directory / (key + '-' + name + '.lock')


@contextmanager
def worker_lock(name, wait=False):
    path = _lock_path(name)
    with path.open('a+b') as handle:
        handle.seek(0, os.SEEK_END)
        if not handle.tell():
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        acquired = False
        try:
            if os.name == 'nt':
                import msvcrt
                mode = msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK
                msvcrt.locking(handle.fileno(), mode, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            acquired = True
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
        try:
            yield acquired
        finally:
            if acquired:
                handle.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def worker_running():
    with worker_lock('running') as acquired:
        return not acquired


def ensure_worker():
    """Serialize launches and wait for the child to claim its lifetime lock."""
    with worker_lock('starting', wait=True) as acquired:
        if not acquired:
            raise RuntimeError('模型处理服务启动繁忙，请稍后重试')
        if worker_running():
            return
        env = os.environ.copy()
        env.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
        log_dir = Path(settings.BASE_DIR) / 'tmp' / 'twin_worker'
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / 'worker.log').open('ab') as log:
            child = subprocess.Popen(
                [sys.executable, str(Path(settings.BASE_DIR) / 'manage.py'), 'twin_worker'],
                cwd=str(settings.BASE_DIR), env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=log,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                close_fds=True,
            )
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if worker_running():
                return
            if child.poll() is not None:
                break
            time.sleep(.1)
        raise RuntimeError('模型处理服务未能启动，请稍后重试或联系管理员')


def recover_pending():
    """Recover the durable queue when the web application actually starts."""
    from django.db import close_old_connections
    try:
        from .models import TwinLightweightJob, TwinGenerationJob
        if (TwinLightweightJob.objects.filter(status__in=['queued', 'running']).exists()
                or TwinGenerationJob.objects.filter(status__in=['queued', 'remote', 'submitting', 'polling', 'importing']).exists()):
            ensure_worker()
    except Exception:
        import logging
        logging.getLogger(__name__).exception('模型任务恢复失败，进入场景画布时将重试')
    finally:
        close_old_connections()


def schedule_recovery():
    import threading
    threading.Thread(target=recover_pending, name='twin-worker-recovery', daemon=True).start()
