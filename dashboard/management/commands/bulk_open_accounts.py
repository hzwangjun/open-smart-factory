"""给还没有账号的员工档案批量开号（2026-11-12）。

## 为什么**默认不写任何东西**

实测：`Employee.objects.filter(user=None)` 有 31 人，姓名全是「演示员工NN」，
工号 E1001～E1036。也就是说这不是一份"待入职名单"，是演示数据。
一次给 31 个人建可登录凭证，等于往系统里放 31 个新攻击面 ——
密码怎么定、哪些人先启用、要不要强制改密，都是业务决定，不能由脚本猜。

所以：**不带 `--apply` 就是一份只读清单**，带 `--apply` 才写，
且必须显式给 `--password`。没有默认密码、没有"随便生成一串"。

## 用户名为什么用工号，不用姓名

演示数据里姓名带中文且可能重名，拼音化要引第三方库、还会因同名加后缀。
`Employee.employee_no` 本来就是唯一且已存在的事实（E1001…），
拿它当登录名不会撞、也不用维护第二套编码。真实环境接入 HR 系统时，
这条规则可以换，但**换规则要改这一处**，不要在各处拼用户名。

## 车间授权为什么一行都不加

数据可见范围由 `UserWorkshop` + 角色 `workshops` 决定，且 `Employee` 模型
注释写明「授权必须显式授予」。开号顺手按部门派生车间范围 = 静默放权，
也会推翻 `common/middleware.resolve_workshops` 的现有口径。
新账号默认看不到任何车间数据，由管理员单独授权。

用法：
    python manage.py bulk_open_accounts                      # 只读清单
    python manage.py bulk_open_accounts --dept D-PROD       # 只看某个部门
    python manage.py bulk_open_accounts --apply --password 'Xxx-2026-xxxx'
"""

from django.core.management.base import BaseCommand
from django.db import transaction


class Command(BaseCommand):
    help = "给无账号的员工批量开号（默认只预览；--apply 才写）"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="真正写库；不给这个参数就只是打印清单")
        parser.add_argument("--password", default="",
                            help="初始密码（--apply 时必填，至少 8 位）")
        parser.add_argument("--dept", action="append", default=[],
                            metavar="CODE",
                            help="只处理该部门编码（可重复）；车间节点按其上级部门归")
        parser.add_argument("--inactive", action="store_true",
                            help="建出来的账号先停用（默认启用）")

    def handle(self, *args, **options):
        from django.contrib.auth import get_user_model

        from common.org_routing import to_dept
        from dashboard.roles import dept_role_template
        from mdm.models import Employee

        apply = options["apply"]
        pwd = options["password"]
        if apply and len(pwd) < 8:
            self.stderr.write(self.style.ERROR(
                "--apply 必须给 --password，且至少 8 位。没有默认密码。"))
            return

        User = get_user_model()
        wanted = set(options["dept"])
        rows = (Employee.objects.filter(user=None)
                .select_related("org_unit", "org_unit__parent")
                .order_by("employee_no"))
        picked, skipped = [], []
        for emp in rows:
            unit = emp.org_unit
            dept = to_dept(unit)
            code = dept.code if dept else ""
            if wanted and code not in wanted and (unit and unit.code) not in wanted:
                continue
            username = emp.employee_no
            if User.objects.filter(username=username).exists():
                skipped.append((emp, f"登录名 {username} 已被占用"))
                continue
            tpl = dept_role_template(code) if code else {"roles": []}
            picked.append((emp, dept, tpl["roles"] or []))

        self.stdout.write(self.style.SUCCESS(
            f"{'= 将创建 ' if apply else '= 预览（只读）'} "
            f"{len(picked)} 个账号 / 跳过 {len(skipped)} 个 "
            f"{'=' * 8}"))
        last_dept = None
        for emp, dept, roles in picked:
            if dept and dept.name != last_dept:
                self.stdout.write(f"\n  【{dept.name}】")
                last_dept = dept.name
            self.stdout.write(
                f"    {emp.employee_no:8s} {emp.name:12s} "
                f"部门={dept.name if dept else '—':10s} "
                f"默认角色={('、'.join(roles) if roles else '无模板，手工授权')}")
        for emp, why in skipped:
            self.stdout.write(self.style.WARNING(f"  跳过 {emp.employee_no}：{why}"))

        if not apply:
            self.stdout.write(self.style.WARNING(
                "\n以上只是清单，一个账号都没建。确认后加 "
                "--apply --password '<初始密码>' 执行。"))
            return

        done = 0
        with transaction.atomic():
            for emp, dept, roles in picked:
                user = User.objects.create_user(
                    username=emp.employee_no, password=pwd,
                    first_name="", last_name="",
                    is_active=not options["inactive"])
                # 姓名放 first_name：用户列表的 display_name 读的是它。
                user.first_name = emp.name
                user.save(update_fields=["first_name"])
                if roles:
                    from django.contrib.auth.models import Group
                    names = list(Group.objects.filter(
                        name__in=roles).values_list("name", flat=True))
                    user.groups.set(Group.objects.filter(name__in=names))
                emp.user = user
                emp.save(update_fields=["user"])
                done += 1
        self.stdout.write(self.style.SUCCESS(
            f"已创建 {done} 个账号（初始密码由 --password 指定）；"
            "UserWorkshop 授权一行未加，需单独授权才能看车间数据"))
