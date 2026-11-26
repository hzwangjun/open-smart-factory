"""把没有员工档案的演示/测试账号归到组织节点上（2026-11-12）。

## 为什么需要一条命令，而不是"随机分配"了事

实测（`manage.py shell`）：14 个账号里 **9 个没有 `Employee`**。审批按
`common/org_routing.py::dept_of()` 从 `Employee.org_unit` 找部门，这 9 个
账号一律 `None` —— 单据永远找不到部门负责人，而界面上没有任何提示。

更关键的是：**其中 4 个 `qa_*` 账号早就有 `UserWorkshop` 授权**，而且授权码
正好写在名字里（`qa_view_bag → bag`、`qa_flexo → flexo` …）。它们不是"随便
分配一个车间"的空白账号，是车间数据隔离的测试样本。按名字归位才是**恢复
本来意图**，随机分配反而会把测试数据打乱。

## 为什么先补 3 个车间节点

`common/enums.py::Workshop` 有 7 个车间码，但 `OrgUnit` 里只有 4 个 team
节点（bag / coating / fabric / print）。`flexo` / `composite` / `blown`
**没有对应组织节点** —— 不补的话 `qa_flexo`、`qa_composite` 就无处可归，
只能硬塞进别人的车间（那会让"这个人属于哪个车间"变成假数据）。

## 明确不动的东西

- `admin` 超级管理员：不绑。用户口径里 "admin 是管理员"，它不是某个部门
  的人；而且 `can_act()` 对超管第一条就直通，绑了也没有任何路由效果。
- `UserWorkshop` 授权：**一行都不改**。数据可见范围由它决定，与"属于哪个
  部门"是两件事。给一个测试账号顺手加车间 = 静默放权。
- 已经有档案的账号：跳过，不覆盖（管理员可能手工改过部门）。
- 只读 `--dry-run` 时什么都不写。

用法：
    python manage.py align_demo_accounts --dry-run
    python manage.py align_demo_accounts
"""

from django.core.management.base import BaseCommand
from django.db import transaction

#: 缺的车间节点：code → (组织 code, 显示名)
MISSING_TEAMS = {
    "flexo": ("T-FLEXO", "柔印车间"),
    "composite": ("T-COMP", "复合车间"),
    "blown": ("T-BLOWN", "吹膜车间"),
}

#: 账号 → (车间码 or 部门 code, 员工姓名, 理由)
#: 车间用 workshop 码查（不写死组织 code）：组织 code 是给人看的名字，
#: workshop 才是数据锚点（UserWorkshop 授权、机器、工序全用它）。
ASSIGNMENTS = (
    ("qa_view_bag", "ws:bag", "制袋车间·演示账号", "已有 bag 车间授权"),
    ("qa_view_print", "ws:print", "凹印车间·演示账号", "已有 print 车间授权"),
    ("qa_flexo", "ws:flexo", "柔印车间·演示账号", "已有 flexo 车间授权"),
    ("qa_composite", "ws:composite", "复合车间·演示账号", "已有 composite 车间授权"),
    ("xiaoshou", "dept:D-GM", "销售员", "组织架构没有销售部，演示销售直管总经办"),
    ("guest", "dept:D-IT", "只读访客", "演示账号由 IT 维护"),
    ("probe", "dept:D-IT", "浏览器探针账号", "探针账号由 IT 维护"),
    ("zz_probe", "dept:D-IT", "浏览器探针账号", "探针账号由 IT 维护"),
)

SKIP = {
    "admin": "超级管理员 = 系统管理员，不是某个部门的人；can_act 对超管直通，绑了也无效果",
}


class Command(BaseCommand):
    help = "把没有员工档案的演示/测试账号归到部门/车间（幂等，可 --dry-run）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印将要做的改动，不写库")

    @transaction.atomic
    def handle(self, *args, **options):
        from django.contrib.auth import get_user_model

        from mdm.models import Employee, OrgUnit

        dry = options["dry_run"]
        if dry:
            self.stdout.write(self.style.WARNING("== DRY RUN：以下改动不会写库 =="))

        # ---- ① 补车间节点 ----
        prod = OrgUnit.objects.filter(code="D-PROD", kind="dept").first()
        if prod is None:
            self.stderr.write(self.style.ERROR(
                "找不到生产部 D-PROD，无法补车间节点（请先跑 seed_demo）"))
            return
        # 计划新建的车间码 → 显示名。dry-run 时节点还没落库，下面归位阶段
        # 查不到它；不记下来的话预览会把 qa_flexo/qa_composite 报成
        # "找不到节点"—— 看着像失败，实际只是没建而已。
        planned_teams = {}
        for code, (unit_code, name) in MISSING_TEAMS.items():
            if OrgUnit.objects.filter(kind="team", workshop=code).exists():
                self.stdout.write(f"车间节点 {name}（{code}）已存在，跳过")
                continue
            self.stdout.write(self.style.SUCCESS(
                f"{'[预览] ' if dry else ''}补车间节点 {unit_code} {name}（{code}）"))
            if dry:
                planned_teams[code] = name
            else:
                OrgUnit.objects.create(code=unit_code, name=name, kind="team",
                                       parent=prod, workshop=code)

        # ---- ② 归位账号 ----
        User = get_user_model()
        done, skipped = 0, 0
        for username, target, person, reason in ASSIGNMENTS:
            user = User.objects.filter(username=username).first()
            if user is None:
                self.stdout.write(self.style.WARNING(f"账号 {username} 不存在，跳过"))
                continue
            if Employee.objects.filter(user=user).exists():
                self.stdout.write(f"账号 {username} 已有档案，跳过（不覆盖）")
                skipped += 1
                continue
            kind, _, key = target.partition(":")
            unit = (OrgUnit.objects.filter(kind="team", workshop=key).first()
                    if kind == "ws" else
                    OrgUnit.objects.filter(code=key, kind="dept").first())
            label = unit.name if unit else (
                planned_teams[key] + "（本次新建）" if kind == "ws"
                and key in planned_teams else None)
            if label is None:
                self.stderr.write(self.style.ERROR(
                    f"账号 {username} 找不到目标组织节点 {target}"))
                continue
            no = f"A-{username}"[:32]
            if Employee.objects.filter(employee_no=no).exists():
                self.stderr.write(self.style.ERROR(
                    f"账号 {username} 的工号 {no} 已被占用，跳过（不偷偷加后缀）"))
                continue
            self.stdout.write(self.style.SUCCESS(
                f"{'[预览] ' if dry else ''}{username:14s} → {label:12s} "
                f"工号 {no}｜{reason}"))
            if not dry:
                Employee.objects.create(employee_no=no, name=person,
                                        org_unit=unit, user=user)
            done += 1

        # ---- ③ 显式列出不绑的，避免看起来像"漏了一个" ----
        for username, reason in SKIP.items():
            self.stdout.write(self.style.WARNING(
                f"{username:14s} → 不绑定：{reason}"))
            skipped += 1

        self.stdout.write(self.style.SUCCESS(
            f"完成：{'预览 ' if dry else ''}归位 {done} 个账号，跳过 {skipped} 个；"
            "UserWorkshop 授权一行未动"))
