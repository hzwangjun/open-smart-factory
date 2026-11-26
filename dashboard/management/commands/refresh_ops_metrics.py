"""定时刷新运营分析指标快照 —— 后端评估方案 A（不新增 app、不新增表）。

用法
----
    python manage.py refresh_ops_metrics --once              # cron 调这个
    python manage.py refresh_ops_metrics --once --tier L3    # 只刷 L3
    python manage.py refresh_ops_metrics --once --source wms # 只刷一个源

## 为什么是 management command + 系统 cron，不是 Celery
后端评估 `docs/backend_module_assessment.md` §6：
  · Celery 有效代码 **0 命中**，现在引它要多一个进程 + 一个 broker；
  · 当前只有 1 类任务、单机部署，cron 足够；
  · 触发门槛：源系统 >10 或峰值 >1000 条/秒才重估。

cron 示例（每 5 分钟）：
    */5 * * * * cd /path/to/project && .venv/Scripts/python.exe manage.py refresh_ops_metrics --once >> tmp/refresh.log 2>&1

## 只读边界
本命令只写 `MetricSnapshot`，绝不写工单/库存/设备业务表。
分析系统反向下发业务数据 = 一次错误归因就可能停线（契约 §3.1）。
"""

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from common.models import MetricSource, MetricTier
from dashboard.ops_analytics import refresh_metric_snapshots


class Command(BaseCommand):
    help = "从业务原表刷新运营分析指标快照（只读业务表，只写快照）"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true",
                            help="刷新一次就退出（cron 用；不加则每 60 秒循环）")
        parser.add_argument("--tier", choices=[t.value for t in MetricTier],
                            help="只刷指定档位 L1/L2/L3")
        parser.add_argument("--source", choices=[s.value for s in MetricSource],
                            help="只刷指定源系统")
        parser.add_argument("--interval", type=int, default=60,
                            help="循环模式的间隔秒数（默认 60）")

    def handle(self, *args, **opts):
        tier = opts.get("tier")
        sources = [opts["source"]] if opts.get("source") else None
        loop = not opts.get("once")

        self.stdout.write("运营指标刷新启动（只读业务表 / 只写快照）")
        try:
            while True:
                # 照 iot_worker 的纪律：长驻进程每轮先清旧连接，
                # 否则数据库重启后连接全断，任务静默失败（不报错、只是没数据）。
                close_old_connections()
                n = refresh_metric_snapshots(tier=tier, only_sources=sources)
                self.stdout.write(f"  {n} 条指标快照已刷新")
                if not loop:
                    break
                import time
                time.sleep(max(1, opts["interval"]))
        except KeyboardInterrupt:
            self.stdout.write("已停止")
