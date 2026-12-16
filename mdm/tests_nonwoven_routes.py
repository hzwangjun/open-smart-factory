"""7 条 demo 工艺路线改成无纺布袋真实工艺（`mdm/0053_nonwoven_demo_routes`）的守卫。

为什么测试要自己造"迁移前"数据
------------------------------
7 条 demo 路线不是迁移 seed 出来的（是 `manage.py seed_demo` 灌的），所以测试库
（只跑 migrate）里**根本没有**这些路线。要验迁移本身，只能按 `_OLD` 表把
迁移前的 31 道塑料薄膜袋工序造出来，再直接调迁移函数 —— 这与
`mdm/tests.py` 里 `0025_route_category` 的验法（`import_module` + `apps`）一致。

守卫钉住四件事：
  1. 正向：7 条路线全部变成无纺布袋工艺、每道工序都挂上 Operation（0 空）、
     工序名 == Operation.name、车间与工序对得上、Operation 码只用 6 个合法值；
  2. 引用不断：除被删除的 LT-001「冲孔」（本就无引用）外，原工序**主键不变**
     —— 派工单 / FrozenRouteStep / 工单末道工序都按主键引用工序；
  3. 可逆 + 幂等：forward 两次结果一样；backward 能回到 31 道旧 demo 工序；
     不认识的中间态必须抛错，不猜；
  4. `toc.flow` 实测：basis 从 workshop 变成 operation，顺序是
     制布 → 分切 → 凹印 → 淋膜 → 制袋 → 质检入库（分切是制布后的支线，
     只在 BQ-003 有，按归一化位置排在制布之后、凹印之前）。
"""
from importlib import import_module
from decimal import Decimal

from django.apps import apps
from django.contrib.auth.models import User
from django.test import TestCase

from mdm.models import (Operation, ProcessRoute, ProcessStep, Product,
                        WorkCenter)

MIG = import_module("mdm.migrations.0053_nonwoven_demo_routes")
WC_MIG = import_module("mdm.migrations.0054_nonwoven_workcenter_names")

#: 塑料薄膜袋时代的机组词 —— 挂在无纺布袋工序上的机组名不得再出现这些词
BANNED_WC_WORDS = ("吹膜", "柔印", "复合", "塑料", "印刷")

ROUTE_CODES = [
    "PR-P-BQ-003", "PR-P-BX-002", "PR-P-DD-005", "PR-P-LJ-006",
    "PR-P-LT-001", "PR-P-RH-004", "PR-P-ZF-007",
]
LEGAL_OPS = {"FABRIC", "SPLIT", "PRINT", "COATING", "BAG", "QC"}
OP_WORKSHOP = {
    "FABRIC": "fabric", "SPLIT": "fabric", "PRINT": "print",
    "COATING": "coating", "BAG": "bag", "QC": "bag",
}
# 迁移后 7 条路线的目标工序序列（与 mes_demo 的无纺布袋真实路线一致）
EXPECTED_SEQ = {
    "PR-P-BQ-003": ["FABRIC", "SPLIT", "PRINT", "BAG", "QC"],
    "PR-P-BX-002": ["FABRIC", "PRINT", "BAG", "QC"],
    "PR-P-DD-005": ["FABRIC", "PRINT", "COATING", "BAG", "QC"],
    "PR-P-LJ-006": ["FABRIC", "BAG", "QC"],
    "PR-P-LT-001": ["FABRIC", "PRINT", "COATING", "BAG", "QC"],
    "PR-P-RH-004": ["FABRIC", "PRINT", "COATING", "BAG", "QC"],
    "PR-P-ZF-007": ["FABRIC", "PRINT", "COATING", "BAG", "QC"],
}
OLD_PLASTIC_NAMES = {
    "吹膜", "柔印", "印刷", "复合", "质检包装", "分切制袋", "热切背心",
    "热切制袋", "冲孔", "提手缝合", "分切卷筒", "缝合制袋", "切袋封口",
}


def build_old_state():
    """按迁移里的 `_OLD` 表造出迁移前的 7 条路线 / 31 道工序（塑料薄膜袋 demo）。"""
    for idx, (code, spec) in enumerate(MIG._OLD.items(), start=1):
        product = Product.objects.create(
            code=f"QA-NW-P{idx}", name=f"无纺布测试品{idx}",
            workshop="bag", category="vest")
        route = ProcessRoute.objects.create(
            code=code, name=f"{product.name}标准工艺", product=product)
        for (seq, name, workshop, wc_name, hours, rate, qc, _src) in spec:
            center, _ = WorkCenter.objects.get_or_create(
                name=wc_name, defaults={"code": f"QA-WC-{wc_name}"})
            ProcessStep.objects.create(
                route=route, seq=seq, name=name, workshop=workshop,
                work_center=center, std_hours=Decimal(hours),
                std_rate=Decimal(rate), qc_required=qc)


def snapshot(include_wc=False):
    fields = ["route__code", "seq", "name", "workshop", "operation__code",
              "std_hours", "std_rate", "qc_required", "remark"]
    if include_wc:
        fields.append("work_center__name")
    return sorted(ProcessStep.objects.values_list(*fields))


class NonwovenRouteMigrationTests(TestCase):
    def test_forward_rewrites_7_routes_and_binds_operation(self):
        build_old_state()
        old_pks = {
            (s.route.code, s.name): s.pk
            for s in ProcessStep.objects.select_related("route")
        }
        self.assertEqual(ProcessStep.objects.count(), 31)
        self.assertEqual(ProcessStep.objects.exclude(operation=None).count(), 0)

        MIG.forward(apps, None)

        # ① Operation 主数据只有 6 个合法码，7 条路线 / 32 道工序全部挂上
        ops = set(Operation.objects.values_list("code", flat=True))
        self.assertEqual(ops, LEGAL_OPS)
        routes = ProcessRoute.objects.filter(code__in=ROUTE_CODES)
        self.assertEqual(routes.count(), 7)
        steps = ProcessStep.objects.filter(route__in=routes)
        self.assertEqual(steps.count(), 32,
                         "31 存量 + BQ-003 新增分切/凹印 2 道 − LT-001 冲孔并入制袋 1 道 = 32")
        self.assertEqual(steps.filter(operation=None).count(), 0)
        used = set(steps.values_list("operation__code", flat=True))
        self.assertTrue(used <= LEGAL_OPS, f"出现非法 Operation 码：{used - LEGAL_OPS}")
        self.assertEqual(used, LEGAL_OPS, "6 道工序类型都应被某条路线用到")

        # ② 逐步核对：seq 顺序、工序名 == Operation.name、车间与工序一致
        for code, expected_ops in EXPECTED_SEQ.items():
            rows = list(ProcessStep.objects.filter(route__code=code)
                        .select_related("operation").order_by("seq"))
            self.assertEqual([r.operation.code for r in rows], expected_ops, code)
            self.assertEqual([r.seq for r in rows],
                             list(range(1, len(expected_ops) + 1)), code)
            for r in rows:
                self.assertEqual(r.name, r.operation.name, f"{code} seq{r.seq}")
                self.assertEqual(r.workshop, OP_WORKSHOP[r.operation.code],
                                 f"{code} seq{r.seq} {r.name} 的车间与工序对不上")

        # ③ 旧塑料薄膜袋工序名一个不剩
        leftovers = set(steps.values_list("name", flat=True)) & OLD_PLASTIC_NAMES
        self.assertEqual(leftovers, set(), f"仍有旧 demo 工序名：{leftovers}")

        # ④ 只有「质检入库」需质检，共 7 道（每条路线最后一道）
        qc = steps.filter(qc_required=True)
        self.assertEqual(qc.count(), 7)
        self.assertFalse(qc.exclude(operation__code="QC").exists())

        # ⑤ 工时/节拍：1:1 改名沿用旧值；被合并的制袋与新增两道置 0 且标「待标定」
        bag_steps = steps.filter(operation__code="BAG")
        self.assertEqual(bag_steps.count(), 7)
        for s in bag_steps:
            self.assertEqual((s.std_hours, s.std_rate), (Decimal("0"), Decimal("0")),
                             f"{s.route.code} 制袋工时应置 0 待标定")
            self.assertIn("并入：", s.remark)
            self.assertIn("待标定", s.remark)
        for s in steps.filter(operation__code__in=["SPLIT", "PRINT"]).filter(
                route__code="PR-P-BQ-003"):
            self.assertEqual((s.std_hours, s.std_rate), (Decimal("0"), Decimal("0")))
            self.assertIn("待标定", s.remark)
        # 一对一改名保留旧标定值（例：BX-002 制布 2/6000、凹印 1.5/8000）
        bx = {s.operation.code: s for s in
              ProcessStep.objects.filter(route__code="PR-P-BX-002")
              .select_related("operation")}
        self.assertEqual((bx["FABRIC"].std_hours, bx["FABRIC"].std_rate),
                         (Decimal("2.00"), Decimal("6000.00")))
        self.assertEqual((bx["PRINT"].std_hours, bx["PRINT"].std_rate),
                         (Decimal("1.50"), Decimal("8000.00")))
        self.assertEqual((bx["QC"].std_hours, bx["QC"].std_rate),
                         (Decimal("0.80"), Decimal("15000.00")))

        # ⑥ 引用不断：除 LT-001「冲孔」（旧库无引用，并入制袋）外主键全部保留
        for (code, old_name), pk in old_pks.items():
            if (code, old_name) == ("PR-P-LT-001", "冲孔"):
                self.assertFalse(ProcessStep.objects.filter(pk=pk).exists(),
                                 "冲孔应已并入制袋并删行")
                continue
            row = ProcessStep.objects.filter(pk=pk).select_related("route").first()
            self.assertIsNotNone(row, f"{code} 旧工序「{old_name}」的主键 {pk} 丢了")
            self.assertEqual(row.route.code, code)
            self.assertIsNotNone(row.operation_id,
                                 f"{code}「{old_name}」改后的行没挂上 Operation")

    def test_forward_is_idempotent(self):
        build_old_state()
        MIG.forward(apps, None)
        first = snapshot()
        MIG.forward(apps, None)
        self.assertEqual(snapshot(), first, "forward 重跑改变了数据（不幂等）")
        self.assertEqual(ProcessStep.objects.count(), 32)

    def test_backward_restores_old_demo_routes(self):
        build_old_state()
        old_snapshot = snapshot(include_wc=True)
        MIG.forward(apps, None)
        self.assertEqual(ProcessStep.objects.count(), 32)

        MIG.backward(apps, None)

        self.assertEqual(ProcessStep.objects.count(), 31)
        self.assertEqual(ProcessStep.objects.exclude(operation=None).count(), 0)
        self.assertEqual(snapshot(include_wc=True), old_snapshot,
                         "backward 没有还原回旧的 31 道塑料薄膜袋 demo 工序")
        chong = ProcessStep.objects.get(route__code="PR-P-LT-001", name="冲孔")
        self.assertEqual(chong.pk, 20, "LT-001 冲孔应尽量恢复原主键（旧库无引用）")
        self.assertEqual(chong.work_center.name, "冲孔机组")
        self.assertEqual(chong.seq, 5)

        # 回滚后再正向 → 仍能到位（round-trip）
        MIG.forward(apps, None)
        self.assertEqual(ProcessStep.objects.count(), 32)
        self.assertEqual(ProcessStep.objects.filter(operation=None).count(), 0)

    def test_unknown_state_is_refused_not_guessed(self):
        build_old_state()
        row = ProcessStep.objects.get(route__code="PR-P-BX-002", seq=2)
        row.name = "未知工序"
        row.save(update_fields=["name"])
        with self.assertRaises(RuntimeError):
            MIG.forward(apps, None)
        # 抛错后不得半途改掉别的路线（事务里由调用方回滚；函数本身先判后改）
        self.assertEqual(ProcessStep.objects.get(pk=row.pk).name, "未知工序")


class NonwovenTocFlowTests(TestCase):
    """`toc.flow` 实测：basis=operation，流程条按无纺布袋工艺先后排序。"""

    @classmethod
    def setUpTestData(cls):
        build_old_state()
        MIG.forward(apps, None)
        cls.user = User.objects.create_superuser("qa_nw_toc", password="x")

    def setUp(self):
        self.client.force_login(self.user)

    def test_basis_is_operation_and_flow_order_is_nonwoven(self):
        r = self.client.get("/api/v1/dashboard/production-screen")
        self.assertEqual(r.status_code, 200, r.content[:400])
        toc = r.json()["toc"]
        self.assertEqual(toc["basis"], "operation",
                         "31 道工序都挂上 Operation 后，流程条不得再降级按 workshop")
        nodes = toc["flow"]["nodes"]
        self.assertEqual([n["code"] for n in nodes],
                         ["FABRIC", "SPLIT", "PRINT", "COATING", "BAG", "QC"])
        self.assertEqual([n["name"] for n in nodes],
                         ["制布", "分切", "凹印", "淋膜", "制袋", "质检入库"])
        self.assertEqual([n["seq"] for n in nodes], [1, 2, 3, 4, 5, 6])

        # 7 道「质检入库」都是人工工位，全部单列、不混进流程节点之外
        manual = toc["flow"]["manual_stations"]
        self.assertEqual(len(manual), 7)
        self.assertTrue(all(m["name"] == "质检入库" for m in manual))


class NonwovenWorkCenterRenameTests(TestCase):
    """0054：挂在无纺布袋工序上的工作中心改名为对应工艺（只改 name/remark，不换 FK）。

    造法：先按 `_OLD` 造 31 道旧工序（旧机组名 吹膜机组/柔印机组/…）→ 跑 0053
    把工序改成无纺布袋工艺（此时机组名还是旧的、与工序矛盾）→ 再验 0054。

    ⚠ 测试库是"跑完所有迁移"的：0036 预置的 5 个机组（吹膜/柔印/印刷/淋膜/复合）
    在 0054 里已被改名成 制布机组/凹印机组N#/淋膜机组N#。所以这里先把它们还原成
    旧名（只动 name/remark），再造 31 道旧工序 —— 否则 `build_old_state` 的
    get_or_create("吹膜机组") 会造出一个重复的「吹膜机组」，和新名同时存在。
    """

    def setUp(self):
        for old, new in WC_MIG.RENAMES:
            wc = WorkCenter.objects.filter(name=new).first()
            if wc is not None:
                wc.name = old
                wc.remark = WC_MIG._strip_note(wc.remark, WC_MIG._note(old))
                wc.save(update_fields=["name", "remark"])
        build_old_state()
        MIG.forward(apps, None)

    def test_forward_renames_workcenters_and_keeps_step_fk(self):
        steps_before = sorted(ProcessStep.objects.values_list("pk", "work_center_id"))
        wc_before = {wc.name: (wc.pk, wc.code) for wc in WorkCenter.objects.all()}

        WC_MIG.forward(apps, None)

        # ① 只改名字：工序→机组的外键（机组分组）一行没动
        self.assertEqual(
            sorted(ProcessStep.objects.values_list("pk", "work_center_id")),
            steps_before, "0054 只该改机组名，不得改 ProcessStep.work_center 外键")
        # ② 新名在、旧名不在；主键与 code 不变（只改 name/remark）
        names = set(WorkCenter.objects.values_list("name", flat=True))
        self.assertFalse(names & {old for old, _ in WC_MIG.RENAMES},
                         f"旧塑料薄膜袋机组名仍存在：{names & {o for o, _ in WC_MIG.RENAMES}}")
        for old, new in WC_MIG.RENAMES:
            wc = WorkCenter.objects.get(name=new)
            self.assertEqual((wc.pk, wc.code), wc_before[old],
                             f"「{old}」→「{new}」不该换行/换 code")
            self.assertIn(old, wc.remark, "remark 要留原机组名，别丢设备类型可追溯性")
        # ③ 每条挂了机组的工序：名称不含塑料薄膜袋词；非质检工序以工序名开头
        for s in ProcessStep.objects.select_related("work_center", "operation"):
            if s.work_center is None:
                continue
            name = s.work_center.name
            for bad in BANNED_WC_WORDS:
                self.assertNotIn(bad, name, f"{s.route.code}#{s.seq} {s.name} 的机组「{name}」含「{bad}」")
            if s.operation.code == "QC":
                self.assertIn(name, {"包装台", "卷筒包装台"},
                              "质检/人工工位维持现状")
            else:
                self.assertTrue(
                    name.startswith(s.operation.name),
                    f"{s.route.code}#{s.seq} 工序「{s.name}」挂的机组却叫「{name}」")
        # 未被任何工序引用的「冲孔机组」不在本次改名范围（保持原样）
        self.assertTrue(WorkCenter.objects.filter(name="冲孔机组").exists())

    def test_forward_is_idempotent(self):
        WC_MIG.forward(apps, None)
        first = sorted(WorkCenter.objects.values_list("pk", "name", "code", "remark"))
        WC_MIG.forward(apps, None)
        self.assertEqual(
            sorted(WorkCenter.objects.values_list("pk", "name", "code", "remark")),
            first, "0054 forward 重跑改变了数据（不幂等）")

    def test_backward_restores_old_workcenter_names_and_remarks(self):
        before = sorted(WorkCenter.objects.values_list("pk", "name", "code", "remark"))
        WC_MIG.forward(apps, None)
        self.assertNotEqual(
            sorted(WorkCenter.objects.values_list("pk", "name", "code", "remark")),
            before)
        WC_MIG.backward(apps, None)
        self.assertEqual(
            sorted(WorkCenter.objects.values_list("pk", "name", "code", "remark")),
            before, "0054 backward 没把机组名/备注还原回旧态")

    def test_conflicting_names_are_refused_not_guessed(self):
        WorkCenter.objects.create(code="QA-CONFLICT", name="制布机组")
        with self.assertRaises(RuntimeError):
            WC_MIG.forward(apps, None)
        self.assertTrue(WorkCenter.objects.filter(name="吹膜机组").exists(),
                        "冲突时应报错且不改旧机组")


class NonwovenSeedDemoTests(TestCase):
    """`seed_demo` 的路线规格必须与迁移后的无纺布袋目标一致（否则重跑 seed 会写回塑料薄膜袋）。"""

    def test_seed_specs_match_migration_targets(self):
        from dashboard.management.commands.seed_demo import ROUTE_SPECS

        self.assertEqual(set(ROUTE_SPECS), {c.removeprefix("PR-")
                                            for c in ROUTE_CODES})
        wc_rename = dict(WC_MIG.RENAMES)
        for route_code in ROUTE_CODES:
            product_code = route_code.removeprefix("PR-")
            spec = ROUTE_SPECS[product_code]
            target = MIG._AFTER[route_code]
            old_wc_by_name = {s[1]: s[3] for s in MIG._OLD[route_code]}
            self.assertEqual(len(spec), len(target), route_code)
            for got, want in zip(spec, target):
                # got: (name, workshop, wc, hours, rate, op, remark)
                # want: (seq, name, workshop, op, hours, rate, qc, remark, src)
                self.assertEqual(got[0], want[1], route_code)
                self.assertEqual(got[1], want[2], route_code)
                self.assertEqual(got[5], want[3], route_code)
                self.assertEqual(Decimal(str(got[3])), Decimal(want[4]), route_code)
                self.assertEqual(Decimal(str(got[4])), Decimal(want[5]), route_code)
                if want[3] == "BAG":
                    self.assertTrue(want[6] is False)
                self.assertEqual(got[6], want[7], route_code)
                # 工作中心名：新工序为 None；沿用的旧工序要跟 0054 的改名一致
                src = want[8]
                expected_wc = None
                if src is not None:
                    old_wc = old_wc_by_name[src]
                    expected_wc = wc_rename.get(old_wc, old_wc)
                self.assertEqual(got[2], expected_wc,
                                 f"{route_code} {want[1]} 的机组名与 0054 目标不一致")
                if got[2]:
                    for bad in BANNED_WC_WORDS:
                        self.assertNotIn(bad, got[2], route_code)
