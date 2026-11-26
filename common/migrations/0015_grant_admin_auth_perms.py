"""给既有的「系统管理员」组补账号/角色写权限（2026-11-12）。

## 为什么必须是一条数据迁移，而不是"改完 roles.py 让大家跑 sync_roles"

`sync_roles()` **有意不覆盖已存在的角色**（管理员可能在页面上调过权限，
无条件重写会让那个页面变成摆设）。代价是：代码里给「系统管理员」加了
6 个 auth 权限，存量环境里的那个组**一条都没多**，而写口已经收紧 ——
管理员一登录，系统管理页里的保存全部 403，且不解释为什么。

这类"代码改了、存量没跟上"的故障最难受的地方是：全新环境完全正常，
只有真实环境坏。所以补权限要和改判据放在同一次 migrate 里。

## 为什么不反向删除

反向（回滚）时不删权限。这些权限可能同时被管理员在页面上单独授予过，
按 codename 批量 remove 会连那些一起抹掉，而迁移记录里看不出来。
回滚只撤判据代码，权限留着是安全的（多给的权限由下一轮管理员收回）。
"""

from django.conf import settings
from django.db import migrations

#: 与 `dashboard/roles.py::ROLES["系统管理员"]["perms"]` 里新增的那六项一致。
#: view_user / view_group 本来就有，这里不重复列。
ADMIN_AUTH_PERMS = (
    "add_user", "change_user", "delete_user",
    "add_group", "change_group", "delete_group",
)


def grant(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    group = Group.objects.filter(name="系统管理员").first()
    if group is None:
        # 还没跑过 sync_roles / seed_demo：等它建组时会按 ROLES 带上，无需补。
        return
    perms = Permission.objects.filter(
        content_type__app_label="auth", codename__in=ADMIN_AUTH_PERMS)
    group.permissions.add(*perms)


class Migration(migrations.Migration):
    dependencies = [
        ("common", "0014_deptroletemplate"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(grant, migrations.RunPython.noop),
    ]
