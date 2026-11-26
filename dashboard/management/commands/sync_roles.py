from django.core.management.base import BaseCommand
from django.contrib.auth.models import Permission, User, Group

from dashboard import roles

DEMO_USERS = [
    ("admin", "系统管理员", "admin123"),
    ("zhuguan", "生产主管", "demo1234"),
    ("chejiang", "车间主任", "demo1234"),
    ("jihua", "计划员", "demo1234"),
    ("xiaoshou", "销售员", "demo1234"),
    ("jitai", "机台长", "demo1234"),
    ("guest", "只读访客", "demo1234"),
]


class Command(BaseCommand):
    help = "sync roles from dashboard/roles.py and optionally create demo users"

    def add_arguments(self, parser):
        parser.add_argument("--users", action="store_true",
                            help="create/reset demo accounts")
        parser.add_argument("--revoke", action="append", default=[],
                            metavar="角色:权限",
                            help="从已存在的角色收回一项权限，可重复，例如 "
                                 "--revoke 仓管员:add_asrsrackconfig")

    def handle(self, *args, **options):
        created = roles.sync_roles()
        self.stdout.write(self.style.SUCCESS(
            "roles synced: %s (%d total)" % (
                "created " + ", ".join(created) if created else "all exist",
                len(roles.ROLES))))

        # ---- 定向收回（2026-11-12）----
        # 为什么需要它：`sync_roles()` 有意**不覆盖**已存在的角色（管理员可能在页面上
        # 调过权限，无条件重写会让那个页面变成摆设）。代价是"改了 roles.py 里的默认
        # 权限，存量环境不生效"—— 用户会看到按钮还在，然后以为代码没改。
        # 所以给一个只动一项权限的动作：可重复执行、只删不增、每次都打印结果。
        for item in options["revoke"]:
            name, _, codename = item.partition(":")
            if not name or not codename:
                self.stderr.write(self.style.ERROR(
                    f"格式应为 角色:权限（收到 {item!r}）"))
                continue
            group = Group.objects.filter(name=name).first()
            if group is None:
                self.stderr.write(self.style.WARNING(f"角色「{name}」不存在，跳过"))
                continue
            perm = Permission.objects.filter(codename=codename).first()
            if perm is None:
                self.stderr.write(self.style.ERROR(f"权限 {codename} 不存在，跳过"))
                continue
            if group.permissions.filter(pk=perm.pk).exists():
                group.permissions.remove(perm)
                self.stdout.write(self.style.SUCCESS(
                    f"已从「{name}」收回 {codename}"))
            else:
                self.stdout.write(f"「{name}」本来就没有 {codename}（无需改动）")

        if not options["users"]:
            return

        for uname, role, pwd in DEMO_USERS:
            user, _ = User.objects.get_or_create(
                username=uname,
                defaults={"is_staff": True,
                          "is_superuser": uname == "admin"})
            user.set_password(pwd)
            user.save()
            user.groups.set([Group.objects.get(name=role)])
            self.stdout.write("  %-9s %-8s / %s" % (uname, role, pwd))

        self.stdout.write(self.style.SUCCESS("demo accounts ready"))
