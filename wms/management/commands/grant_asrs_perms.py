"""`manage.py grant_asrs_perms` —— 给已有角色补齐立库参数的权限（幂等，带 --check）。

## 为什么需要这条命令（不是"顺手加的"）

`dashboard/roles.py::sync_roles()` 只给**新建**的角色写权限：

    if is_new:
        group.permissions.set(...)

这是**有意的**（否则用户在"角色权限"页调好的权限，下次跑种子就被覆盖，那个页面
就成了摆设）。代价是：`wms.AsrsRackConfig` 是后加的模型，它的四个权限是 migrate 时
才建出来的，而「系统管理员」等角色是**早就存在**的 —— 它们一个 `wms.*asrsrackconfig`
权限都没有。

后果不是"少个按钮"，而是（2026-11 权限收窄之后）：

    非超管的系统管理员打开立库参数页 → 看得到、改不了（`can_edit=false`、写操作 403）
    现场第一反应一定是"我明明是管理员，系统坏了"

`sync_roles()` **不会**覆盖手工补的权限（它只碰新建组），所以手工补一次是有效的；
但"手工补一次"在下一个环境要再手打一遍 —— 所以做成命令：可重放、可 `--check`、
进交付自检。这与 `twin/management/commands/grant_twin_perms.py` 是同一套模式。

## 与 `grant_twin_perms` 的两处**故意不同**

1. **权限点是逐个点名的**（`ACTIONS` × 一个模型），不是"按 app_label 全量"。
   为什么：`wms` 下有仓库/库位/库存/流水/任务/盘点…… 几十个模型。
   "给 wms 全 app 补权限"会顺带把**库存与库位的写权限**发给一堆角色 ——
   那是一片大得多的越权，而且命令看起来只是"补个立库参数权限"。
2. **不改 `sync_roles()`**：它的"只在新建时写"是**对的**（见上）。
   要改的是"新模型上线后老组怎么办"，那是这条命令的职责，不是 seed 的职责。
   把 seed 改成无条件 set，等于把角色权限页作废。

## 只加不减

`group.permissions.add(*lack)`，永远不 remove。理由：这条命令只回答
"缺什么补什么"；**收权**是另一个动作（该在角色权限页由人看着做）。
一个"补权限"的命令顺手减掉别人的权限，是最难解释的那类事故。

## 默认范围是"声明表"，不是"所有角色"（2026-11 补）

`DEFAULT_ROLES` 声明了"谁该有"（判据 = 菜单能进到立库参数页 + 非只读）。
不带参数时只处理这三个；`--all-groups` 才处理所有非只读角色。

为什么默认不做全量：给「计划员 / 销售员 / 设备维护」补这四项，等于把
"改库位几何"（会删/加 Location 行）发给不看这页的人 —— 权限放大器。
为什么不让 `--check` 对全量算缺口：那三个角色**永远**"缺 4 项"，
闸门就永远 exit 1，等于没有闸门。
"""

from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

#: 要补的权限 codename（**逐个点名**，理由见文件头第 1 条）。
#:
#: 为什么是这四个而不是只补 `change`：与其它模型在「系统管理员」里的一致口径
#: （`dashboard/roles.py` 也是 view/add/change/delete 四件一起给）。
#: 少给 add/delete 会造出"能改不能建"的半截状态，而删配置其实用不到 ——
#: 因为删除是**软删**（`is_active=False`），走的是 change。
PERMS = (
    "view_asrsrackconfig",
    "add_asrsrackconfig",
    "change_asrsrackconfig",
    "delete_asrsrackconfig",
)

#: 写权限的子集 —— `--check` 报"能不能改"时用它说人话。
WRITE_PERMS = ("add_asrsrackconfig", "change_asrsrackconfig",
               "delete_asrsrackconfig")

#: **该有**这四项的角色（= 声明，不是"所有角色"）。
#:
#: 为什么需要这份声明（2026-11 补）：`--check` 原来对**所有**非只读角色算缺口，
#: 于是「计划员」「销售员」「设备维护」永远被算成"缺 4 项" → 闸门永远 exit 1 →
#: 等于没有闸门。而它们**本来就不该有**：菜单里没有 `asrs_3d` / `twin_config`，
#: 进不到立库参数页，补给他们只是把"改库位几何"（会删/加 Location 行）
#: 发给不看这页的人 —— 权限放大器。
#:
#: 判据一句话：**菜单里能进到立库参数页（`asrs_3d` / `twin_config`）+ 非只读**。
#: 角色菜单改了、这张表要跟着改；两处不一致时 `--check` 会红（这正是它的作用）。
DEFAULT_ROLES = ("系统管理员", "生产主管", "仓管员")


class Command(BaseCommand):
    help = "给现有角色组补齐 wms.AsrsRackConfig 的 view/add/change/delete 权限（幂等）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--check", action="store_true",
            help="只检查并打印差异；有缺失时 exit 1（不写库）")
        parser.add_argument(
            "--group", action="append", default=None,
            help="只处理指定角色（可重复），如 --group 系统管理员")
        parser.add_argument(
            "--all-groups", action="store_true",
            help="处理**所有**非只读角色（默认只处理 DEFAULT_ROLES 声明的 3 个）")

    def handle(self, *args, **options):
        wanted = self._wanted_permissions()
        if not wanted:
            # 权限对象不存在 = 迁移没跑（Django 的权限是 post_migrate 建的）。
            # 必须炸：静默通过会让 --check 在"根本没建表"的库上 exit 0，闸门就废了。
            self.stderr.write(self.style.ERROR(
                "找不到 wms.AsrsRackConfig 的权限对象 —— 先跑 "
                "`manage.py migrate wms`"))
            raise SystemExit(2)

        groups = Group.objects.all().order_by("name")
        if options["group"]:
            names = options["group"]
            unknown = set(names) - set(groups.values_list("name", flat=True))
            if unknown:
                self.stderr.write(self.style.ERROR(
                    f"角色不存在：{sorted(unknown)}"))
                raise SystemExit(2)
            groups = groups.filter(name__in=names)
        elif options["all_groups"]:
            # 显式全量：处理所有非只读角色（只读角色按设计跳过）。
            from dashboard.roles import READONLY_ROLES

            skipped = list(groups.filter(name__in=READONLY_ROLES)
                           .values_list("name", flat=True))
            groups = groups.exclude(name__in=READONLY_ROLES)
            if skipped:
                self.stdout.write(self.style.WARNING(
                    f"  跳过只读角色（按设计不该有写权限）：{skipped}"))
        else:
            # 默认只处理**声明表**里的角色（见 DEFAULT_ROLES）。
            #
            # 历史：原来"不带 --group 就必须加 --all-groups"，是为了防止
            # 一次手滑把写权限发给「只读访客」。那个风险现在没了 ——
            # 默认范围已经是"声明该有的 3 个角色"，所以那条硬拒绝可以撤。
            # ⚠ 但**不能**反过来把默认做成全量：那就是又回到手滑模式。
            groups = groups.filter(name__in=DEFAULT_ROLES)
            if not groups:
                self.stdout.write(
                    f"没有角色组，无需处理（声明表：{list(DEFAULT_ROLES)}）。")
                return

        total_added, shortage = 0, False
        for group in groups:
            have = set(group.permissions.values_list("codename", flat=True))
            lack = [p for p in wanted if p.codename not in have]
            if not lack:
                self.stdout.write(f"  {group.name}：已齐（{len(wanted)} 项）")
                continue

            shortage = True
            codes = sorted(p.codename for p in lack)
            if options["check"]:
                self.stdout.write(self.style.WARNING(
                    f"  {group.name}：缺 {len(lack)} 项 → {', '.join(codes)}"))
            else:
                # 只加不减（见文件头）
                group.permissions.add(*lack)
                total_added += len(lack)
                self.stdout.write(f"  {group.name}：+{len(lack)} 项 → {', '.join(codes)}")

        if options["check"]:
            if shortage:
                self.stderr.write(self.style.ERROR(
                    "权限不齐 —— 跑 `manage.py grant_asrs_perms --group <角色>` 补齐"
                    "（不带 --check）"))
                raise SystemExit(1)
            self.stdout.write(self.style.SUCCESS("权限齐备。"))
            return

        self.stdout.write(self.style.SUCCESS(
            f"完成：共授予 {total_added} 项立库参数权限。"))

    def _wanted_permissions(self):
        """这 4 个权限对象（按 codename + app_label 精确取）。

        为什么不按 `content_type__app_label="wms"` 全量取：那会把 wms 下
        仓库/库位/库存/任务的权限一起补出去（见文件头"与 twin 命令的不同"）。
        这里精确到**一个模型**的 4 个动作，多一个都不会给。
        """
        from django.contrib.contenttypes.models import ContentType

        ct = ContentType.objects.filter(
            app_label="wms", model="asrsrackconfig").first()
        if ct is None:
            return []
        return list(Permission.objects.filter(
            content_type=ct, codename__in=PERMS).order_by("codename"))
