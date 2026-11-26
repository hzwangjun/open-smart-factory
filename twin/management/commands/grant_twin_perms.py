"""`manage.py grant_twin_perms` —— 给已有角色补齐 `twin.*` 权限（幂等，带 --check）。

为什么需要这条命令（不是"顺手加的"）
--------------------------------
`dashboard/roles.py::sync_roles()` 只给**新建**的角色写权限（有意如此：否则用户在
页面上调好的权限，下次跑种子就被覆盖，那个页面就成了摆设）。

于是 `migrate` 之后：twin 的模型权限是**新建**的，而「系统管理员」等角色是**已存在**的，
它们一个 `twin.*` 权限都没有。后果不是"少个按钮"，而是：

    超管之外的业务管理员进 /admin/twin/ 能看见菜单项、点进去 403，
    现场的第一反应一定是"我明明是管理员，系统坏了"。

`--check` 是给 CI / 交付前自检用的：只打印差异并以 **exit 1** 退出，
不写库。这样"权限没补"在流水线上是红的，而不是等客户点的时候才发现。

两条安全护栏（2026-10-31 加，前端实测挖出来的）
--------------------------------------------
① `ACTIONS` 原来只有 view/add/change/delete 四个 **CRUD 前缀**，而 `publish_screen`
   的前缀是 `publish` —— 它**永远不在授予清单里**。后果：跑完 `--group 生产主管`，
   人家补了 76 项，发布大屏仍然 403，而现场会认为"权限已经给过了"（比没给更糟）。
   现在 `ACTIONS` 加了 `publish`，并且**新增非 CRUD 权限点时必须同步加进来**。
② 不带 `--group` 时原来会处理**所有**角色组，包括「只读访客」「销售员」。
   一次手滑就把 twin 的 add/change/delete 发给只读账号 —— 而这条命令看起来"只是补权限"。
   现在：写模式下必须显式 `--all-groups` 才允许全量，且全量/检查模式都**自动跳过只读角色**
   （它们本来就该缺这些权限，把它们算进缺口会让 `--check` 永远 exit 1，闸门就废了）。
"""

from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand

# 授予的动作。为什么是这几个：Django 的模型权限是 add/change/delete/view，
# 而 twin 在 P0-a 的"维护入口"是 admin —— 四个都要，少一个就会出现
# "能改不能删"这种半截状态，而删除恰恰是运维最常用（清理重复节点）。
# `publish` 不是 CRUD：它是 `TwinScreenPublish.Meta.permissions` 里声明的业务权限点
# （`publish_screen` = 发布场景到大屏，2026-10-31 裁决）。**加新权限点时必须同步加这里**，
# 否则它会静默地永远授不出去。
ACTIONS = ("view", "add", "change", "delete", "publish")


class Command(BaseCommand):
    help = "给现有角色组补齐 twin 的 view/add/change/delete/publish 权限（幂等）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--check", action="store_true",
            help="只检查并打印差异；有缺失时 exit 1（不写库）")
        parser.add_argument(
            "--group", action="append", default=None,
            help="只处理指定角色（可重复）；不给就必须加 --all-groups（见护栏②）")
        parser.add_argument(
            "--all-groups", action="store_true",
            help="显式确认处理所有角色组（写模式必需；只读角色会被自动跳过）")

    def handle(self, *args, **options):
        wanted = self._wanted_permissions()
        if not wanted:
            # twin 的 ContentType 不存在 = 迁移没跑。必须炸，不能静默通过：
            # 静默通过会让 --check 在"根本没建表"的库上返回 0，看起来一切正常。
            self.stderr.write(self.style.ERROR(
                "找不到 twin 的模型权限 —— 先跑 `manage.py migrate twin`"))
            raise SystemExit(2)

        groups = Group.objects.all().order_by("name")
        if options["group"]:
            names = options["group"]
            missing_groups = set(names) - set(groups.values_list("name", flat=True))
            if missing_groups:
                self.stderr.write(self.style.ERROR(
                    f"角色不存在：{sorted(missing_groups)}"))
                raise SystemExit(2)
            groups = groups.filter(name__in=names)
        else:
            # 护栏②：全量模式（写）必须由人显式确认。`--check` 只读，允许不加。
            if not options["check"] and not options["all_groups"]:
                self.stderr.write(self.style.ERROR(
                    "拒绝执行：不带 --group 会处理**所有**角色组（含「只读访客」「销售员」），\n"
                    "  等于把 twin 的写权限发给只读账号。请二选一：\n"
                    "    指定角色：manage.py grant_twin_perms --group 生产主管\n"
                    "    真要对全部：manage.py grant_twin_perms --all-groups "
                    "（只读角色会被跳过）"))
                raise SystemExit(2)
            # 只读角色本来就该缺这些权限。把它们算进缺口，`--check` 会永远 exit 1，
            # 这道闸门就废了 —— 所以全量与检查模式都跳过，并明说跳过谁。
            from dashboard.roles import READONLY_ROLES

            skipped = list(groups.filter(name__in=READONLY_ROLES)
                           .values_list("name", flat=True))
            groups = groups.exclude(name__in=READONLY_ROLES)
            if skipped:
                self.stdout.write(self.style.WARNING(
                    f"  跳过只读角色（按设计不该有写权限）：{skipped}"))

        if not groups:
            self.stdout.write("没有角色组，无需处理。")
            return

        total_added, has_shortage = 0, False
        for group in groups:
            have = set(group.permissions.values_list("id", flat=True))
            lack = [p for p in wanted if p.pk not in have]
            if not lack:
                self.stdout.write(f"  {group.name}：已齐（{len(wanted)} 项）")
                continue

            has_shortage = True
            codes = sorted(p.codename for p in lack)
            if options["check"]:
                self.stdout.write(self.style.WARNING(
                    f"  {group.name}：缺 {len(lack)} 项 → {', '.join(codes)}"))
            else:
                group.permissions.add(*lack)
                total_added += len(lack)
                self.stdout.write(f"  {group.name}：+{len(lack)} 项")

        if options["check"]:
            if has_shortage:
                self.stderr.write(self.style.ERROR(
                    "权限不齐 —— 跑 `manage.py grant_twin_perms` 补齐（不带 --check）"))
                raise SystemExit(1)
            self.stdout.write(self.style.SUCCESS("权限齐备。"))
            return

        self.stdout.write(self.style.SUCCESS(
            f"完成：共授予 {total_added} 项 twin 权限。"))

    def _wanted_permissions(self):
        """twin 下所有模型的动作权限（CRUD 四个 + 业务权限点如 `publish`），
        按 ContentType 取、按 `ACTIONS` 前缀过滤。

        为什么不用 `codename__in=["view_twinassetnode", ...]` 手写清单：
            那种清单在**每加一张表时都要改**，改漏一个不会报错 ——
            只是新表在后台"能看不能改"，而没人会想到是权限清单没更新。
            按 app_label 取，新表自动包含进来。
        """
        types = ContentType.objects.filter(app_label="twin")
        perms = Permission.objects.filter(content_type__in=types).order_by("codename")
        # 用 Python 过滤而不是 `codename__regex`：正则函数在不同数据库上要额外注册
        # （SQLite 靠 Django 自己造一个 REGEXP），换库时容易变成"查不到 = 已齐"的假绿。
        return [p for p in perms if p.codename.split("_", 1)[0] in ACTIONS]
