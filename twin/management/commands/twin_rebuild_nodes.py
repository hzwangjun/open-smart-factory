"""`manage.py twin_rebuild_nodes` —— 由空间树/设备台账注册孪生节点（幂等）。

为什么要有这条命令（P0-a 的交付目标就是这 300 行）
----------------------------------------------
"300 台设备先有孪生身份"是 P0-a 的验收目标。这 300 行必须**由数据生成**，
不能手录：手录的 300 行在设备改名/换区/新增之后就会和台账对不上，
而对不上**不会报错** —— 只是图上少了一台、或者多了一个不存在的框。

幂等怎么保证
------------
见 `twin/services.py::rebuild_nodes` 的文档；命令层只负责"打印得让人看得懂"：

    第一次    created=300  updated=0    skipped_manual=0
    第二次    created=0    updated=300  skipped_manual=0   ← 这才是幂等
    有人改过  created=0    updated=298  skipped_manual=2   ← 人手改过的没被吃掉

⚠ 默认**会写库**。要看结果不落库就加 `--dry-run`（端点 A4 的默认相反，
  因为那里是"点一下按钮"，误点一次就写 300 行的代价比多看一眼大）。
"""

from django.core.management.base import BaseCommand, CommandError

from twin.services import rebuild_nodes


class Command(BaseCommand):
    help = "由空间树 + 设备台账注册/更新孪生节点（幂等）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="只统计不写库（看会新建/更新多少条）")
        parser.add_argument(
            "--skip-zones", action="store_true",
            help="不生成区域轮廓节点（group）")
        parser.add_argument(
            "--skip-machines", action="store_true",
            help="不生成/更新机台节点")
        parser.add_argument(
            "--skip-equipment", action="store_true",
            help="不生成/更新 WCS 设备节点")

    def handle(self, *args, **options):
        try:
            report = rebuild_nodes(
                dry_run=options["dry_run"],
                include_zones=not options["skip_zones"],
                include_machines=not options["skip_machines"],
                include_equipment=not options["skip_equipment"],
            )
        except ValueError as exc:
            # 编码冲突这类"数据本身有问题"的情况，用 CommandError 抛：
            # Django 会打成一行可读的错误并以非 0 退出，而不是甩一个 traceback
            # 让人以为是程序 bug。
            raise CommandError(str(exc)) from exc

        prefix = "[dry-run] " if report["dry_run"] else ""
        self.stdout.write(
            f"{prefix}新建 {report['created']} 条 / 更新 {report['updated']} 条 / "
            f"跳过（人工改过）{report['skipped_manual']} 条")

        # 把"幂等"这件事直接写进输出：第二次跑的人一眼能确认自己看到的是正常的
        # （created=0 不是"什么都没干"，而是"已经对齐了"）。
        if report["created"] == 0 and report["updated"] > 0:
            self.stdout.write(self.style.SUCCESS(
                "已对齐：没有新增，只刷新了已有节点（这是幂等的正常表现）"))
        if report["skipped_manual"]:
            self.stdout.write(
                f"⚠ {report['skipped_manual']} 条节点的 is_manual=True，本命令不覆盖它们"
                f"（人调过的位置不该被机器吃掉）")
        if report["dry_run"]:
            self.stdout.write("[dry-run] 未写库。去掉 --dry-run 才会真正写入。")
