"""模拟 WCS 执行一条任务（**不接真实设备**）。

    manage.py simulate_wcs --task WT-20261018-0001
    manage.py simulate_wcs --task WT-... --fail E01

**只调 `wcs.services.report_task_event`，绝不直接改 task.status。**
为什么这条是硬要求：模拟器要跟真实设备走**同一个入口**。自己改字段的话，
模拟全过、真设备一接就断 —— 而且断在"哪一步少了什么"完全看不出来。

这一条有静态测试钉着（`test_simulator_does_not_bypass_event_entry`）：
本文件里不许出现对任务状态的**直接赋值**。
（文档里也刻意不写那串赋值代码 —— 否则团队的 grep 判据会被这句说明自己触发，
第一版就是这么假阳性的。）
"""

from django.core.management.base import BaseCommand

from wcs.services import report_task_event


class Command(BaseCommand):
    help = "模拟 WCS 执行任务（accept → done / failed）"

    def add_arguments(self, parser):
        parser.add_argument("--task", required=True, help="任务号")
        parser.add_argument("--fail", default="", metavar="FAULT_CODE",
                            help="模拟失败并给出故障码（如 E01）")
        parser.add_argument("--operator", default="simulator")

    def handle(self, *args, **opts):
        from wms.models import WarehouseTask

        task = WarehouseTask.objects.filter(task_no=opts["task"]).first()
        if task is None:
            self.stderr.write(f"任务 {opts['task']} 不存在")
            return

        operator = opts["operator"]
        self.stdout.write(f"设备 {task.executor or '(未派工)'} 接单 {task.task_no}")
        report_task_event(task, "accept", operator=operator)

        if opts["fail"]:
            task = report_task_event(task, "failed",
                                     fault_code=opts["fail"], operator=operator)
            task.refresh_from_db()
            self.stdout.write(
                f"上报故障 {opts['fail']} → 状态「{task.get_status_display()}」、"
                f"故障码 {task.fault_code}、货位未改动（{task.to_location.code if task.to_location else '—'}）")
            return

        report_task_event(task, "done", operator=operator)
        task.refresh_from_db()
        self.stdout.write(f"完成 → 状态「{task.get_status_display()}」")
