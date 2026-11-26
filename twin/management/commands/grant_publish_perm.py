"""`manage.py grant_publish_perm <username...> [--revoke]` —— 给**具体的人**授/撤
「发布场景到大屏」（`twin.publish_screen`）。

为什么需要单独一条命令（不是"顺手加的"）
--------------------------------------
team-lead 2026-10-31 裁决把"能不能改大屏"从 `IsAdminUser`（= `is_staff`，"能进后台"）
换成权限点。权限点方案的全部价值在于"**能授予**"—— 否则它就退化成 `is_superuser` 硬判。
而现有的 `grant_twin_perms` 补不上这个点，原因有两层（第二层是真陷阱）：

1. 它按**角色组**授予（`--group 生产主管`），不按人。演示要的是"给 zhuguan 这一个人开"，
   改组会连带影响同组所有人（也可能大于预期）。
2. 它的 `ACTIONS = ("view", "add", "change", "delete")` 是按 **codename 前缀**过滤的，
   而 `publish_screen` 的前缀是 `publish` —— **永远不在清单里**。
   于是"跑过 `grant_twin_perms --group 生产主管`"会给人一种"权限已经给过了"的错觉，
   实际仍然 403。这条陷阱现在已在 `grant_twin_perms` 里补掉（ACTIONS 加了 `publish`），
   但按人放权仍然只有这条命令能做。

幂等：已授再授（或未授再撤）= 无实际变更，打印"无需变更"，退出码仍为 0。
为什么幂等重要：演示脚本/部署脚本会反复跑，不幂等的授权命令第二次就报错，
于是有人开始"跳过它"——那正是权限状态悄悄漂移的开始。

打印内容：授予前后的**直接权限集合** + `publish_screen` 的**有效**状态。
为什么要分开说：直接授权是这条命令改的东西；有效权限还要算上角色组和超管，
两个数字都可能让现场误以为"给过了"。`is_superuser=True` 的账号天然有权限，
即使 `publish_screen` 从未授给他 —— 这时要说清楚，不能让人以为命令没生效。
"""

from django.contrib.auth.models import Permission, User
from django.core.management.base import BaseCommand, CommandError

#: 权限点 codename 与人类可读名（与 `TwinScreenPublish.Meta.permissions` 必须一致）
CODENAME = "publish_screen"
APP_LABEL = "twin"


class Command(BaseCommand):
    help = ("给指定用户授予/撤销 twin.publish_screen（发布场景到大屏）权限；"
            "幂等，打印授予前后的权限集合")

    def add_arguments(self, parser):
        parser.add_argument("usernames", nargs="+", metavar="username",
                            help="要操作的用户名（可写多个）")
        parser.add_argument("--revoke", action="store_true",
                            help="反向：撤销该权限（默认是授予）")

    def handle(self, *args, **options):
        names = options["usernames"]
        revoke = options["revoke"]

        perm = Permission.objects.filter(
            content_type__app_label=APP_LABEL, codename=CODENAME).first()
        if perm is None:
            # 静默通过是最坏的：命令"成功"了，但库里根本没有这个权限点，
            # 现场会以为已经授权，实际每次发布都 403。
            raise CommandError(
                f"库里找不到权限点 {APP_LABEL}.{CODENAME} —— "
                "先跑 `manage.py migrate twin`（0018 那条迁移会建它）")

        users = {u.username: u for u in User.objects.filter(username__in=names)}
        missing = [n for n in names if n not in users]
        if missing:
            raise CommandError(f"用户不存在：{', '.join(missing)}")

        action = "撤销" if revoke else "授予"
        for name in names:
            user = users[name]
            before_direct = self._direct_codenames(user)
            before_effective = self._effective(user)

            changed = self._apply(user, perm, revoke)
            after = User.objects.get(pk=user.pk)      # 重新取，避开 has_perm 的缓存
            after_direct = self._direct_codenames(after)
            after_effective = self._effective(after)

            self.stdout.write(f"{name}：直接权限 前={self._fmt(before_direct)} "
                              f"后={self._fmt(after_direct)}")
            self.stdout.write(
                f"{name}：{APP_LABEL}.{CODENAME} 有效 前={before_effective} "
                f"后={after_effective}（is_superuser={after.is_superuser}）")

            if not changed:
                self.stdout.write(self.style.WARNING(
                    f"  {name}：无需变更（已是目标状态），{action}动作未改动数据库"))
            elif after_effective or revoke:
                self.stdout.write(self.style.SUCCESS(f"  {name}：已{action}"))

        # 汇总一行给脚本抓：演示脚本/部署脚本用它判断"这条命令跑过没有"
        self.stdout.write(self.style.SUCCESS(
            f"完成：{action} {APP_LABEL}.{CODENAME}，共处理 {len(names)} 个用户"
            f"（--revoke={revoke}）"))

    # ---- 小工具 ----
    def _apply(self, user, perm, revoke):
        """返回 True 表示真的改动了数据库。"""
        had = user.user_permissions.filter(pk=perm.pk).exists()
        if revoke:
            if not had:
                return False
            user.user_permissions.remove(perm)
            return True
        if had:
            return False
        user.user_permissions.add(perm)
        return True

    @staticmethod
    def _direct_codenames(user):
        """**直接**授予的权限（不含角色组带来的）—— 幂等判断就看着它。"""
        return sorted(user.user_permissions.values_list("codename", flat=True))

    @staticmethod
    def _effective(user):
        """有效权限：超管天然通过；其余看 has_perm（含角色组）。"""
        return bool(user.is_superuser or user.has_perm(f"{APP_LABEL}.{CODENAME}"))

    @staticmethod
    def _fmt(codenames):
        return "{" + ", ".join(codenames) + "}" if codenames else "{}"
