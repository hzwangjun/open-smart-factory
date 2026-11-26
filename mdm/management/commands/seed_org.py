"""组织架构造数（幂等）：集团 → 厂区 → 部门 → 车间，含岗位与员工。

## 为什么单独一条命令

组织架构是**主数据**，和产品/工艺同级：它不是"演示数据"，而是全站引用的底座
（授权映射、报表分组都用它）。所以造数必须可重复执行 —— 跑 3 次结果一样，
否则每调一次组织架构都要重建库。

幂等的做法：**按业务键 get_or_create**
  * 组织：`code`（G-XM / S-HZW / D-HR / T-FABRIC）
  * 岗位：`(org_unit, name)` —— 同部门下岗位名唯一，这正是模型上的约束
  * 员工：`employee_no`
已存在时保留名称、负责人和联系方式，不动主键，
所以历史引用（比如某个岗位下已经挂了员工）不会断。

## 车间码映射（重要）

用户给的部门清单里有「凹印车间」，而 `Workshop` 枚举里的码是 `print`。
用户已裁定工艺为「制布→凹印→淋膜→制袋→质检入库」，**没有吹膜工序**，
所以本系统里「凹印车间」= `print` 码。

2026-10-19 用户又裁定了**显示名**：`print` 从"印刷车间"改成"凹印车间"
（无纺布行业大部分是凹印，"印刷"是含凹印与复合印的统称）。
所以现在**码仍是 `print`、显示名是「凹印车间」**，本文件里的
`name="凹印车间"` 与 `workshop=print` 是同一件事的两种写法，天然一致。
"""

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction

from common.enums import Workshop
from mdm.models import Employee, OrgKind, OrgUnit, Position

# ---------- 组织（code, 名称, 层级, 上级 code, 车间码, 负责人, 排序）----------
ORG = [
    ("G-XM", "演示制造集团", OrgKind.GROUP, None, "", "演示员工01", 1),
    ("S-HZW", "演示工厂", OrgKind.SITE, "G-XM", "", "演示员工02", 1),

    ("D-GM", "总经办", OrgKind.DEPT, "S-HZW", "", "演示员工02", 10),
    ("D-STR", "战略部", OrgKind.DEPT, "S-HZW", "", "演示员工03", 20),
    ("D-HR", "人事部", OrgKind.DEPT, "S-HZW", "", "演示员工05", 30),
    ("D-ADM", "行政部", OrgKind.DEPT, "S-HZW", "", "演示员工08", 40),
    ("D-FIN", "财务部", OrgKind.DEPT, "S-HZW", "", "演示员工09", 50),
    ("D-PMC", "PMC/精益部", OrgKind.DEPT, "S-HZW", "", "演示员工12", 60),
    ("D-TECH", "工艺部/研发部", OrgKind.DEPT, "S-HZW", "", "演示员工16", 70),
    ("D-PROD", "生产部", OrgKind.DEPT, "S-HZW", "", "演示员工20", 80),
    ("D-WH", "仓储部", OrgKind.DEPT, "S-HZW", "", "演示员工30", 90),
    ("D-EQP", "设备部", OrgKind.DEPT, "S-HZW", "", "演示员工32", 100),
    ("D-IT", "IT部", OrgKind.DEPT, "S-HZW", "", "演示员工35", 110),

    # 生产部下的四个车间 —— workshop 必须填（授权映射靠它对齐）
    ("T-FABRIC", "制布车间", OrgKind.TEAM, "D-PROD", Workshop.FABRIC, "演示员工22", 81),
    ("T-PRINT", "凹印车间", OrgKind.TEAM, "D-PROD", Workshop.PRINT, "演示员工24", 82),
    ("T-COAT", "淋膜车间", OrgKind.TEAM, "D-PROD", Workshop.COATING, "演示员工26", 83),
    ("T-BAG", "制袋车间", OrgKind.TEAM, "D-PROD", Workshop.BAG, "演示员工28", 84),
]

# ---------- 岗位（部门 code → [(岗位名, 编制人数)]）----------
# 用行业真实叫法：写"岗位1/岗位2"的演示数据，用户第一眼就会觉得假，
# 而且评审时没法判断"这个部门配这几个岗位合不合理"。
POSITIONS = {
    "D-GM": [("总经理", 1), ("总经理助理", 1)],
    "D-STR": [("战略总监", 1), ("战略分析师", 2)],
    "D-HR": [("人事经理", 1), ("招聘专员", 2), ("薪酬绩效专员", 1)],
    "D-ADM": [("行政经理", 1), ("行政专员", 2), ("前台接待", 1)],
    "D-FIN": [("财务经理", 1), ("会计", 2), ("出纳", 1), ("成本会计", 1)],
    "D-PMC": [("PMC经理", 1), ("生产计划员", 2), ("物料计划员", 1),
              ("精益工程师", 1)],
    "D-TECH": [("研发经理", 1), ("工艺工程师", 3), ("产品工程师", 2),
               ("打样技师", 1)],
    "D-PROD": [("生产经理", 1), ("生产主管", 2), ("生产文员", 1)],
    "D-WH": [("仓储经理", 1), ("仓管员", 4), ("叉车工", 2)],
    "D-EQP": [("设备经理", 1), ("维修工程师", 3), ("电气工程师", 1)],
    "D-IT": [("IT经理", 1), ("系统管理员", 1), ("运维工程师", 1)],
    "T-FABRIC": [("车间主任", 1), ("班组长", 2), ("操作工", 12)],
    "T-PRINT": [("车间主任", 1), ("印刷机长", 2), ("调墨工", 2)],
    "T-COAT": [("车间主任", 1), ("淋膜机长", 2), ("操作工", 6)],
    "T-BAG": [("车间主任", 1), ("班组长", 3), ("操作工", 20), ("质检员", 2)],
}

# ---------- 员工（工号, 姓名, 部门 code, 岗位名, 电话, 关联登录账号）----------
# 账号只关联**确实对应得上**的既有用户，不为了"看起来完整"而新建账号 ——
# 账号是安全边界，不是演示物料。具体排除规则：
#   * `admin` —— 超级管理员账号。绑到某个员工上会让"谁改了组织架构"的留痕
#     变模糊（所有操作都显示成那个员工），审计价值大于通讯录价值。
#   * `guest` —— 公共演示/只读账号，它不对应任何一个真实的人。
#   * `qa_*`  —— 测试账号，由自动化用例创建和回收，随时可能被删。
# 只绑角色明确的业务账号：zhuguan / jihua / cang / chejian / jitai。
EMPLOYEES = [
    ("E1001", "演示员工01", "D-GM", "总经理", "", None),
    ("E1002", "演示员工02", "D-GM", "总经理助理", "", None),
    ("E1003", "演示员工03", "D-STR", "战略总监", "", None),
    ("E1004", "演示员工04", "D-STR", "战略分析师", "", None),
    ("E1005", "演示员工05", "D-HR", "人事经理", "", None),
    ("E1006", "演示员工06", "D-HR", "招聘专员", "", None),
    ("E1007", "演示员工07", "D-HR", "薪酬绩效专员", "", None),
    ("E1008", "演示员工08", "D-ADM", "行政经理", "", None),
    ("E1009", "演示员工09", "D-FIN", "财务经理", "", None),
    ("E1010", "演示员工10", "D-FIN", "会计", "", None),
    ("E1011", "演示员工11", "D-FIN", "成本会计", "", None),
    ("E1012", "演示员工12", "D-PMC", "PMC经理", "", None),
    # jihua（计划）对应生产计划员
    ("E1013", "演示员工13", "D-PMC", "生产计划员", "", "jihua"),
    ("E1014", "演示员工14", "D-PMC", "物料计划员", "", None),
    ("E1015", "演示员工15", "D-PMC", "精益工程师", "", None),
    ("E1016", "演示员工16", "D-TECH", "研发经理", "", None),
    ("E1017", "演示员工17", "D-TECH", "工艺工程师", "", None),
    ("E1018", "演示员工18", "D-TECH", "产品工程师", "", None),
    ("E1019", "演示员工19", "D-TECH", "打样技师", "", None),
    # zhuguan（主管）对应生产经理
    ("E1020", "演示员工20", "D-PROD", "生产经理", "", "zhuguan"),
    ("E1021", "演示员工21", "D-PROD", "生产主管", "", None),
    ("E1022", "演示员工22", "T-FABRIC", "车间主任", "", None),
    ("E1023", "演示员工23", "T-FABRIC", "操作工", "", None),
    ("E1024", "演示员工24", "T-PRINT", "车间主任", "", None),
    ("E1025", "演示员工25", "T-PRINT", "印刷机长", "", None),
    ("E1026", "演示员工26", "T-COAT", "车间主任", "", None),
    ("E1027", "演示员工27", "T-COAT", "淋膜机长", "", None),
    # chejian（车间）对应制袋车间主任；jitai（机台长）对应班组长
    ("E1028", "演示员工28", "T-BAG", "车间主任", "", "chejian"),
    ("E1029", "演示员工29", "T-BAG", "班组长", "", "jitai"),
    ("E1030", "演示员工30", "D-WH", "仓储经理", "", None),
    # cang（仓管）对应仓管员
    ("E1031", "演示员工31", "D-WH", "仓管员", "", "cang"),
    ("E1032", "演示员工32", "D-EQP", "设备经理", "", None),
    ("E1033", "演示员工33", "D-EQP", "维修工程师", "", None),
    ("E1034", "演示员工34", "D-EQP", "电气工程师", "", None),
    ("E1035", "演示员工35", "D-IT", "IT经理", "", None),
    ("E1036", "演示员工36", "D-IT", "运维工程师", "", None),
]


class Command(BaseCommand):
    help = "造组织架构（集团/厂区/部门/车间 + 岗位 + 员工），幂等可重跑"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        created = {"org": 0, "pos": 0, "emp": 0}
        updated = {"org": 0, "pos": 0, "emp": 0}

        with transaction.atomic():
            # ① 组织：**先建上级**（ORG 表的顺序保证父在前），否则 parent 找不到
            code_to_unit = {}
            for code, name, kind, parent_code, workshop, leader, sort in ORG:
                parent = code_to_unit.get(parent_code)
                unit, is_new = OrgUnit.objects.get_or_create(
                    code=code,
                    defaults={"name": name, "kind": kind, "parent": parent,
                              "workshop": workshop, "leader": leader,
                              "sort": sort})
                if is_new:
                    created["org"] += 1
                else:
                    changed = []
                    for field, value in (("kind", kind),
                                         ("parent", parent), ("workshop", workshop),
                                         ("sort", sort)):
                        if getattr(unit, field) != value:
                            setattr(unit, field, value)
                            changed.append(field)
                    if changed:
                        updated["org"] += 1
                        if not dry:
                            unit.save(update_fields=changed + ["updated_at"])
                code_to_unit[code] = unit

            # ② 岗位：按 (部门, 岗位名) 幂等
            pos_by_unit_name = {}
            for dept_code, rows in POSITIONS.items():
                unit = code_to_unit[dept_code]
                for pos_name, headcount in rows:
                    pos, is_new = Position.objects.get_or_create(
                        org_unit=unit, name=pos_name,
                        defaults={"headcount": headcount})
                    if is_new:
                        created["pos"] += 1
                    elif pos.headcount != headcount:
                        pos.headcount = headcount
                        updated["pos"] += 1
                        if not dry:
                            pos.save(update_fields=["headcount", "updated_at"])
                    pos_by_unit_name[(dept_code, pos_name)] = pos

            # ③ 员工：按工号幂等；账号只关联"用户名对得上"的既有账号
            users = {u.username: u for u in User.objects.all()}
            for emp_no, name, dept_code, pos_name, phone, username in EMPLOYEES:
                unit = code_to_unit[dept_code]
                pos = pos_by_unit_name[(dept_code, pos_name)]
                user = users.get(username) if username else None
                emp, is_new = Employee.objects.get_or_create(
                    employee_no=emp_no,
                    defaults={"name": name, "org_unit": unit, "position": pos,
                              "phone": phone, "user": user})
                if is_new:
                    created["emp"] += 1
                else:
                    changed = []
                    for field, value in (("org_unit", unit),
                                         ("position", pos),
                                         ("user", user)):
                        if getattr(emp, field) != value:
                            setattr(emp, field, value)
                            changed.append(field)
                    if changed:
                        updated["emp"] += 1
                        if not dry:
                            emp.save(update_fields=changed + ["updated_at"])

            # 报告必须在**回滚之前**读库：dry-run 放到事务外会读到回滚后的空表，
            # 输出"组织 0 个"—— 那是假数（本项目已经因此栽过一次）。
            self._report(created, updated, dry)
            if dry:
                transaction.set_rollback(True)

    def _report(self, created, updated, dry):
        prefix = "[dry-run] " if dry else ""
        # 三个数分别报：新增 / 更新 / 已存在跳过。
        # 只报"总数"看不出幂等 —— 总数一样也可能是"删了又建"。
        org_total = OrgUnit.objects.count()
        pos_total = Position.objects.count()
        emp_total = Employee.objects.count()
        self.stdout.write(
            f"{prefix}组织 {org_total} 个（新增 {created['org']}、更新 "
            f"{updated['org']}、已存在跳过 "
            f"{org_total - created['org'] - updated['org']}）")
        self.stdout.write(
            f"{prefix}岗位 {pos_total} 个（新增 {created['pos']}、更新 "
            f"{updated['pos']}、已存在跳过 "
            f"{pos_total - created['pos'] - updated['pos']}）")
        self.stdout.write(
            f"{prefix}员工 {emp_total} 名（新增 {created['emp']}、更新 "
            f"{updated['emp']}、已存在跳过 "
            f"{emp_total - created['emp'] - updated['emp']}）")
        linked = Employee.objects.filter(user__isnull=False).count()
        self.stdout.write(f"{prefix}已关联登录账号的员工：{linked} 名")
