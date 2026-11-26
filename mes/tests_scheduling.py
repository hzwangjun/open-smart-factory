"""排产止血回归：候选机台排序 / 车间主体机型过滤 / 缺工时的结构化上报。

## 这三条各钉住什么缺陷

实测缺陷（2026-10-22，用户批准"立即止血"）：

  ① **候选池按 ``-rated_speed`` 排序**，把"恰好有节拍的那台异类机型"顶到第 1 位。
     ``op_minutes(step, plan_qty)`` 没有 machine 参数 —— 8 个候选对 CP-SAT
     完全等价，求解器于是稳定地选中那台错机台，而且是**合法解、不报错**。
     实测：制袋车间的工序被排到圆织机（MC-BA-02）上。

  ② **候选池不区分机型**，同车间的异类机型照样能中选。
     止血判据用「车间机型众数」（没有「工序 × 机型」映射表可用）。

  ③ **缺工时静默跳过**：``minutes <= 0`` 就 ``break``，整单进 ``skipped``，
     ``apply`` 照样成功 → 现场看到"已应用"就以为排完了。
     实测 5 道「制袋」工序 ``std_hours = std_rate = 0``，影响 14 张工单。

## 这些用例的写法约定

· 断言的是**候选池/上报的结构**，不是"求解器选中了哪台"。
  "选中哪台"在等价解里是任意的（固定 seed 只保证可重放，不保证正确），
  拿它当断言会让用例变成"把当前行为抄一遍"。
· 机型过滤的用例**故意**让众数占比远离 50%，只在专门的边界用例里踩阈值 ——
  否则用例会因为多加一台机台就翻红，看起来像"过滤坏了"。
"""

from decimal import Decimal
from unittest import mock

from django.test import TestCase

from common.enums import Workshop
from common.tests import BAG, FLEXO, WorldMixin, make_work_order, make_user
from mes import scheduling
from mes.views import _machines_by_workshop


def make_machine(code, workshop, machine_type="", status="standby", speed="0"):
    """测试用机台（显式传机型：机型过滤的用例全靠它）。"""
    from mdm.models import Machine

    return Machine.objects.create(
        code=code, name=code, workshop=workshop, machine_type=machine_type,
        status=status, rated_speed=Decimal(str(speed)))


# ============================================================
# ① 候选池排序：按 code，不按 rated_speed
# ============================================================
class CandidatePoolOrderTests(WorldMixin, TestCase):
    """钉住"有节拍的异类机型不再被顶到第 1 位"这件事。

    ⚠ 本类**不**断言"求解器一定选中 01 号机"。排序只能去掉放大器：
    去掉之后，等价解里选哪台仍然是"任意但稳定"（见
    ``mes/scheduling.py`` 里 num_search_workers=1 + random_seed=42 的注释）。
    真正决定"这台机能不能做这道工序"的是机型过滤与将来的技能矩阵。
    """

    def setUp(self):
        # 故意让「编码顺序」与「节拍顺序」相反：
        #   旧实现 order_by("-rated_speed", "code") 会把 QA-ORD-02 排到第 1，
        #   新实现 order_by("code") 里它必须待在自己该待的位置（第 2 位之后）。
        make_machine("QA-ORD-01", BAG, "制袋机", speed="0")
        make_machine("QA-ORD-02", BAG, "制袋机", speed="99999")
        make_machine("QA-ORD-03", BAG, "制袋机", speed="0")

    def test_candidates_are_ordered_by_code(self):
        codes = [m.code for m in _machines_by_workshop()[BAG]]
        self.assertEqual(codes, sorted(codes),
                         f"候选池必须按 code 升序，实际：{codes}")

    def test_high_rated_speed_machine_is_not_first(self):
        """反向断言（这条在旧实现上必红）：高节拍机不许占据首位。"""
        pool = _machines_by_workshop()[BAG]
        self.assertNotEqual(
            pool[0].code, "QA-ORD-02",
            "有节拍的机台又被 rated_speed 顶到第 1 位了 —— "
            "求解器会把等价解都排在它身上，异类机型错排的缺陷会复发")

    def test_machine_sits_at_its_code_position(self):
        """正面断言：它就在 code 排序里该在的位置，没被挪到前面。"""
        codes = [m.code for m in _machines_by_workshop()[BAG]]
        self.assertEqual(codes.index("QA-ORD-02"),
                         codes.index("QA-ORD-01") + 1,
                         f"QA-ORD-02 的位置不对：{codes}")


# ============================================================
# ② 候选池：排除与车间主体机型不符的机台（止血）
# ============================================================
class WorkshopMajorTypeFilterTests(WorldMixin, TestCase):
    """车间机型众数 **> 50%** → 候选池只留众数机型；不严格大于 → 不过滤 + 告警。

    ⚠ 阈值是 `>` 不是 `>=`：**众数 > 50% 时必然唯一；恰好 50% 可能并列，
    而并列时"谁是主体机型"没有定义**，只能靠 tie-break 临时决定 ——
    tie-break 没有业务依据时，宁可不收窄（过滤是不可逆的收窄，不过滤只是留下噪音）。

    为什么这些能被断言（而不是"看日志有没有 warning"）：用户看到的症状是
    "制袋工序排到圆织机"，所以最直接的断言就是**候选池里没有圆织机**。
    """

    def test_bag_pool_excludes_weaving_loom(self):
        """缺陷现场：bag 车间 3 台制袋机 + 1 台圆织机（圆织机还带 12000 节拍）。"""
        for i in (1, 2, 3):
            make_machine(f"QA-BGM-{i}", BAG, "制袋机")
        loom = make_machine("QA-LOOM-1", BAG, "圆织机", speed="12000")

        pool = _machines_by_workshop()[BAG]

        self.assertNotIn(loom, pool, "异类机型（圆织机）不该留在制袋车间的候选池里")
        self.assertEqual([m.code for m in pool if m.machine_type == "圆织机"], [],
                         f"候选池里仍有圆织机：{[m.code for m in pool]}")
        self.assertEqual(len([m for m in pool if m.machine_type == "制袋机"]), 3,
                         "主体机型的机台一台都不许丢")

    def test_blank_machine_type_is_not_treated_as_odd(self):
        """未填机型不当异类：缺失字段不是证据，不能拿它缩小候选池。"""
        for i in (1, 2, 3):
            make_machine(f"QA-BGM-{i}", BAG, "制袋机")
        make_machine("QA-LOOM-1", BAG, "圆织机")
        # WorldMixin 的 QA-M-B1 没填机型 —— 它必须还在池子里
        pool = _machines_by_workshop()[BAG]
        self.assertIn("QA-M-B1", [m.code for m in pool],
                      "没填机型的机台被当成异类排除了（等于用缺失数据做判断）")

    def test_mixed_workshop_is_not_filtered_and_warns(self):
        """众数占比不严格大于 50%（机型确实混杂）→ 不筛选，但要留告警。"""
        make_machine("QA-MIX-FLEXO", FLEXO, "柔印机")
        make_machine("QA-MIX-BAG", FLEXO, "制袋机")
        make_machine("QA-MIX-LAM", FLEXO, "复合机")
        # FLEXO 里还有 WorldMixin 的 QA-M-F1（未填机型）→ 众数占比 1/4 = 25%

        with self.assertLogs("mes.views", level="WARNING") as logs:
            pool = _machines_by_workshop()[FLEXO]

        self.assertIn("没有主体", "\n".join(logs.output),
                      "混杂车间必须留下告警，否则'排产只能靠人看'这件事没人知道")
        codes = {m.code for m in pool}
        self.assertTrue({"QA-MIX-FLEXO", "QA-MIX-BAG", "QA-MIX-LAM"} <= codes,
                        f"占比不足 50% 时不该过滤，实际候选：{sorted(codes)}")

    # ---------- 阈值边界：2:2 / 1:1 都不过滤，2:1 过滤 ----------

    def test_tie_two_to_two_does_not_filter(self):
        """4 台 2:2（50%）→ **不过滤**，池 = 4 台。

        为什么要特意写 4 台：2 台 1:1 会被"台数 ≤ 2 就不过滤"这种错误实现
        **侥幸通过** —— 那条用例分不清"因为并列所以不过滤"和"因为台数少所以不过滤"。
        """
        ws = Workshop.FABRIC.value
        for i in (1, 2):
            make_machine(f"QA-FAB-W{i}", ws, "制布机")
        for i in (1, 2):
            make_machine(f"QA-FAB-L{i}", ws, "复合机")

        pool = _machines_by_workshop()[ws]

        self.assertEqual(len(pool), 4, f"2:2 并列不该过滤，实际：{[m.code for m in pool]}")

    def test_tie_one_to_one_does_not_filter(self):
        """2 台 1:1（50%，blown 的真实形状）→ 不过滤，池 = 2 台。

        用 `>=` 时这里会命中过滤：并列按机型名（中文码点）裁决，保留"吹膜机"、
        把"柔印机"裁掉 —— **静默砍掉 50% 产能**。
        """
        ws = Workshop.BLOWN.value
        make_machine("QA-BL-01", ws, "吹膜机")
        make_machine("QA-BL-02", ws, "柔印机")

        pool = _machines_by_workshop()[ws]

        self.assertEqual({m.code for m in pool}, {"QA-BL-01", "QA-BL-02"},
                         f"1:1 并列不该过滤，实际：{[m.code for m in pool]}")

    def test_majority_over_half_filters(self):
        """3 台 2:1（66.7%）→ 过滤，池 = 2 台且只剩众数机型。"""
        ws = Workshop.PRINT.value
        for i in (1, 2):
            make_machine(f"QA-PRT-INK{i}", ws, "凹印机")
        make_machine("QA-PRT-LAM", ws, "复合机")

        pool = _machines_by_workshop()[ws]

        self.assertEqual({m.code for m in pool}, {"QA-PRT-INK1", "QA-PRT-INK2"},
                         f"过半应过滤掉复合机，实际：{[m.code for m in pool]}")

    def test_filtered_pool_has_no_wrong_type(self):
        """**成分检查**：过滤后池内每台必须满足 `machine_type == 众数 or == ''`。

        为什么不能只做"守恒检查"（过滤前台数 - 排除台数 == 过滤后台数）：
        守恒只查"漏掉"，查不出"错留" —— 若圆织机还在池里，`前=后、排除=0`，
        守恒完美通过。而"池里还有异类"才是用户看到的那个缺陷。
        """
        from mes.views import _candidate_pools

        ws = Workshop.PRINT.value
        for i in (1, 2, 3):
            make_machine(f"QA-PRT-INK{i}", ws, "凹印机")
        make_machine("QA-PRT-LAM", ws, "复合机")

        pools, report = _candidate_pools()
        pool = pools[ws]
        major = {r["workshop"]: r for r in report}[ws]["major_type"]

        self.assertEqual(major, "凹印机")
        self.assertEqual(
            [m.code for m in pool
             if (m.machine_type or "").strip() not in ("", major)], [],
            f"过滤后池里仍有非主体机型：{[(m.code, m.machine_type) for m in pool]}")

    def test_tie_reports_polluted_true(self):
        """并列/不达标 → `machine_type_polluted=True`（规则判定，不写死车间名）。"""
        from mes.views import _candidate_pools

        ws = Workshop.BLOWN.value
        make_machine("QA-BL-01", ws, "吹膜机")
        make_machine("QA-BL-02", ws, "柔印机")

        _, report = _candidate_pools()
        row = {r["workshop"]: r for r in report}[ws]

        self.assertIs(row["machine_type_polluted"], True)
        self.assertEqual(row["polluted_reason"], "majority_not_over_half")
        self.assertIs(row["filtered"], False)
        self.assertEqual(row["major_ratio"], 0.5)

    def test_zero_machine_workshop_reports_null(self):
        """0 台可用机台的车间 → `polluted=null` + `no_machines`。

        给 False 会被读成"查过了、很干净"，给 True 会被读成"有污染、要人工复核"——
        两个都是凭空造了一个观测结论。
        """
        from mes.views import _candidate_pools

        ws = Workshop.COMPOSITE.value        # 演示库里这个车间没有机台
        _, report = _candidate_pools()
        row = {r["workshop"]: r for r in report}[ws]

        self.assertEqual(row["machine_count"], 0)
        self.assertIsNone(row["machine_type_polluted"])
        self.assertEqual(row["polluted_reason"], "no_machines")

    def test_pool_falls_back_when_filter_would_empty_it(self):
        """过滤后一台不剩 → 退回未过滤池 + 告警（不许把在跑的机台藏起来）。

        为什么不干脆让池子空着：那样工单会被报成"车间没有可用机台"，
        而现场明明有机器在转 —— 那是比原缺陷更误导的错误播报。
        """
        ws = Workshop.COATING.value
        make_machine("QA-COAT-LAM", ws, "淋膜机", status="fault")
        weaving = make_machine("QA-COAT-WEAVE", ws, "圆织机", status="running")
        for i in (1, 2):
            make_machine(f"QA-COAT-LAM-{i}", ws, "淋膜机", status="maintenance")

        with self.assertLogs("mes.views", level="WARNING") as logs:
            pool = _machines_by_workshop()[ws]

        self.assertIn(weaving, pool, "过滤把池子清空了却没退回，车间会变成'没有可用机台'")
        self.assertIn("退回未过滤候选池", "\n".join(logs.output))


# ============================================================
# ③ 缺工时不再静默：skipped 结构化 + 可读汇总
# ============================================================
class SkippedReasonTests(WorldMixin, TestCase):
    """``skipped`` 必须有 reason_code / step_name，并且有一句人话汇总。"""

    def setUp(self):
        self.machine = make_machine("QA-SK-FLEXO", FLEXO, "柔印机")
        self.pool = {FLEXO: [self.machine]}
        self._seq = 0

    def _wo(self, steps, *, wo_no="QA-WO-SK-0001", qty="100"):
        """造一张带工艺路线的工单。steps = [(name, workshop, std_hours, std_rate)]"""
        from mdm.models import ProcessRoute, ProcessStep

        self._seq += 1
        route = ProcessRoute.objects.create(
            code=f"QA-RT-SK-{self._seq:02d}", name="QA 止血路线",
            product=self.p_flexo)
        for i, (name, ws, hours, rate) in enumerate(steps, start=1):
            ProcessStep.objects.create(
                route=route, seq=i, name=name, workshop=ws,
                std_hours=Decimal(str(hours)), std_rate=Decimal(str(rate)))
        return make_work_order(self.order_flexo, FLEXO, plan_qty=qty,
                               wo_no=wo_no, route=route, with_dispatch=False)

    def test_missing_std_time_reports_code_and_step_name(self):
        """缺工时：reason_code=missing_std_time，step_name 指到具体工序。"""
        wo = self._wo([("印刷", FLEXO, "1", "100"), ("制袋", FLEXO, "0", "0")])

        jobs, skipped = scheduling.collect_jobs([wo], self.pool)

        self.assertEqual(jobs, [], "缺工时的工单不该进求解（不能编一个时长）")
        self.assertEqual(len(skipped), 1)
        s = skipped[0]
        self.assertEqual(s["wo_no"], wo.wo_no)
        self.assertEqual(s["reason_code"], "missing_std_time")
        self.assertEqual(s["step_name"], "制袋",
                         "必须点名是哪道工序，否则补工时的要去翻工艺路线")
        # 原有中文文案保持可读（前端弹窗读的就是这个键）
        self.assertEqual(s["reason"], "工序「制袋」缺标准工时/节拍")

    def test_no_route_reports_its_own_code(self):
        """没有工艺路线 ≠ 缺工时 —— 两种原因的补数动作完全不同，码不能混。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                             wo_no="QA-WO-SK-NOROUTE", with_dispatch=False)

        _, skipped = scheduling.collect_jobs([wo], self.pool)

        self.assertEqual(skipped[0]["reason_code"], "no_route")
        self.assertEqual(skipped[0]["step_name"], "")
        self.assertIn("工艺路线", skipped[0]["reason"])

    def test_no_machine_in_workshop_reports_its_own_code(self):
        """车间没机台：第三条原因，同样要能区分。"""
        wo = self._wo([("复合", Workshop.FABRIC.value, "1", "100")])

        _, skipped = scheduling.collect_jobs([wo], self.pool)

        self.assertEqual(skipped[0]["reason_code"], "no_machine_in_workshop")
        self.assertEqual(skipped[0]["step_name"], "复合")

    def test_summary_groups_same_reason_and_step(self):
        """汇总按「原因 + 工序」分组计数，不是逐张罗列。"""
        fake = type("FakeWo", (), {"wo_no": "QA-WO-FAKE"})
        items = [scheduling._skip(fake, scheduling.SKIP_MISSING_STD_TIME,
                                  "x", "制袋") for _ in range(3)]

        summary = scheduling.summarize_skipped(items)

        self.assertEqual(summary,
                         "3 张工单未参与排产：缺「制袋」标准工时（3 张）")
        self.assertEqual(scheduling.summarize_skipped([]), "",
                         "没有未排的工单就别显示一句空话")

    def test_shortage_is_not_swallowed_by_solve_schedule(self):
        """整链路：全部工单都缺工时 → status 不是 OPTIMAL 而是明确的"没排出"，且带汇总。

        这是本次缺陷的核心：``skipped`` 有人看、``skipped_summary`` 一眼能懂，
        才不会被当成"排完了"。
        """
        from mes.models import SchedulingPolicy

        policy = SchedulingPolicy.objects.create(
            name="QA 止血策略", objective="total_tardiness", is_default=True)
        wo = self._wo([("制袋", FLEXO, "0", "0")])

        res = scheduling.solve_schedule(
            policy=policy, workorders=[wo], machines_by_workshop=self.pool)

        self.assertEqual(res["rows"], [])
        self.assertEqual(res["status"], "INFEASIBLE")
        self.assertEqual(res["skipped"][0]["reason_code"], "missing_std_time")
        self.assertIn("缺「制袋」标准工时", res["skipped_summary"])


class RunResponseExposesSkippedTests(WorldMixin, TestCase):
    """接口层：``POST /scheduling/run/`` 必须把结构化 skipped 原样透出。

    只测服务层不够 —— 前端拿的是**响应**。"服务层有字段、响应里没有"
    正是这类缺陷最容易藏身的地方（改了一半，界面照旧看不见）。
    """

    def setUp(self):
        from mdm.models import ProcessRoute, ProcessStep
        from mes.models import SchedulingPolicy

        self.client.force_login(make_user(username="qa_sched_skip", role="生产主管"))
        SchedulingPolicy.objects.create(
            name="QA 响应策略", objective="total_tardiness", is_default=True)
        make_machine("QA-RESP-FLEXO", FLEXO, "柔印机")
        route = ProcessRoute.objects.create(
            code="QA-RT-RESP", name="QA 响应路线", product=self.p_flexo)
        ProcessStep.objects.create(route=route, seq=1, name="制袋",
                                   workshop=FLEXO, std_hours=Decimal("0"),
                                   std_rate=Decimal("0"))
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  wo_no="QA-WO-RESP-0001", route=route,
                                  with_dispatch=False)

    def test_run_response_carries_reason_code_and_summary(self):
        r = self.client.post("/api/v1/mes/scheduling/run/",
                             {"wo_ids": [self.wo.id]}, content_type="application/json")

        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(len(body["skipped"]), 1, body)
        s = body["skipped"][0]
        self.assertEqual(s["reason_code"], "missing_std_time")
        self.assertEqual(s["step_name"], "制袋")
        self.assertEqual(s["wo_no"], "QA-WO-RESP-0001")
        self.assertIn("缺「制袋」标准工时", body["skipped_summary"])
        # note 进的是排产记录列表，同样要能读出"少排了几张、为什么"
        self.assertIn("未参与排产", body["note"])


# ============================================================
# ④ 机台等价性：三个字段（machine_assignment_basis /
#    workshop_ambiguous[].same_pair_ratio / capacity_truncated）
# ============================================================
class AssignmentBasisTests(TestCase):
    """`machine_assignment_basis` 只能是 `arbitrary_stable`，且**不许**叫 `deterministic`。

    为什么专门钉这个词：`deterministic` 会被读成"分配有依据、且可复现"，
    而真实含义是"没有依据、只是每次结果相同"。这是**读的人结论相反**的差别，
    不是措辞偏好 —— 所以用断言钉住，不靠 code review。
    """

    def test_basis_is_arbitrary_stable(self):
        self.assertEqual(scheduling.machine_assignment_basis(), "arbitrary_stable")

    def test_basis_is_never_called_deterministic(self):
        basis = scheduling.machine_assignment_basis()
        self.assertNotEqual(basis, "deterministic")
        self.assertNotIn("deterministic", basis)


class WorkshopAmbiguityTests(TestCase):
    """`same_pair_ratio` 与 `capacity_truncated` 的判定（纯函数，不碰库）。"""

    @staticmethod
    def _m(code, mtype, speed="0"):
        from types import SimpleNamespace

        return SimpleNamespace(code=code, machine_type=mtype,
                               rated_speed=Decimal(str(speed)))

    def _ratio(self, machines):
        """取该车间条目的 same_pair_ratio；车间不在列表里返回 "absent"。"""
        ambiguous, _ = scheduling.workshop_ambiguity({"w": machines})
        hit = [a for a in ambiguous if a["workshop"] == "w"]
        return hit[0]["same_pair_ratio"] if hit else "absent"

    # ---------- same_pair_ratio ----------

    def test_ratio_is_null_when_denominator_is_zero(self):
        """分母 0（同机型凑不齐一对）→ **null**，不是 0.0。

        这条是 lead 特别点出的"实现时最容易漏掉的分支"：
        0.0 的含义是"观测到没有差异"，而这里是"没有观测"。
        写成 0.0 等于替现场保证了一件我们没看过的事。
        """
        self.assertIsNone(self._ratio([self._m("M1", "制袋机")]))
        # 两台机但机型不同 → 同机型配对数为 0，仍然是无观测
        self.assertIsNone(self._ratio([self._m("M1", "制袋机"),
                                       self._m("M2", "圆织机")]))
        # 全是未填机型 → 不进统计，同样无观测
        self.assertIsNone(self._ratio([self._m("M1", ""), self._m("M2", "")]))

    def test_ratio_zero_means_provably_harmless_and_is_omitted(self):
        """同机型同节拍 → 模型内等价 == 现实等价，可证无害，不进清单（免噪声）。"""
        machines = [self._m("M1", "制袋机", "100"), self._m("M2", "制袋机", "100.00")]
        self.assertEqual(self._ratio(machines), "absent")

    def test_ratio_counts_same_type_different_speed_pairs(self):
        """同机型异节拍 → 1.0；一个车间里三台不同节拍 → 全部配对都是差异。"""
        self.assertEqual(
            self._ratio([self._m("M1", "制袋机", "100"),
                         self._m("M2", "制袋机", "200")]), 1.0)
        self.assertEqual(
            self._ratio([self._m("M1", "制袋机", "100"),
                         self._m("M2", "制袋机", "200"),
                         self._m("M3", "制袋机", "300")]), 1.0)

    def test_ratio_is_fraction_of_pairs(self):
        """3 台同机型里 2 台同节拍、1 台不同 → 差异对数 2 / 总对数 3 = 2/3。"""
        ratio = self._ratio([self._m("M1", "制袋机", "100"),
                             self._m("M2", "制袋机", "100"),
                             self._m("M3", "制袋机", "200")])
        self.assertAlmostEqual(ratio, 2 / 3)

    def test_ratio_ignores_untyped_machines(self):
        """未填机型的机台不进配对统计（机型未知时谈不上"同机型"）。"""
        ratio = self._ratio([self._m("M1", "制袋机", "100"),
                             self._m("M2", "制袋机", "200"),
                             self._m("M3", "", "999")])
        self.assertEqual(ratio, 1.0, "只应计 制袋机 那一对")

    # ---------- capacity_truncated ----------

    def _truncated(self, machines):
        _, truncated = scheduling.workshop_ambiguity({"w": machines})
        return truncated

    def test_truncated_true_when_dropped_machine_same_type_other_speed(self):
        """截掉的那台与保留的同机型、但节拍不同 → True（模型看到的比车间少，且不等价）。"""
        kept = [self._m(f"M{i}", "制袋机", "100") for i in range(8)]
        dropped = [self._m("M9", "制袋机", "200"), self._m("M10", "制袋机", "200")]
        self.assertTrue(self._truncated(kept + dropped))

    def test_truncated_false_when_over_the_limit_but_equivalent(self):
        """超过 8 台但节拍全同 → 截断不构成偏差（同机型同节拍在模型里就是等价的）。"""
        machines = [self._m(f"M{i}", "制袋机", "100") for i in range(12)]
        self.assertFalse(self._truncated(machines))

    def test_truncated_false_when_only_untyped_machines_dropped(self):
        """只截掉未填机型的，不计入（机型未知，说不了"同机型"）。"""
        kept = [self._m(f"M{i}", "制袋机", "100") for i in range(8)]
        dropped = [self._m(f"M{i}", "", "200") for i in range(9, 13)]
        self.assertFalse(self._truncated(kept + dropped))

    def test_truncated_false_without_truncation(self):
        machines = [self._m("M1", "制袋机", "100"), self._m("M2", "制袋机", "200")]
        self.assertFalse(self._truncated(machines))

    def test_truncated_is_a_fact_not_an_error(self):
        """它必须是 bool，不是错误/异常 —— 它不拦排产，只是陈述"模型看到的比车间少"。"""
        kept = [self._m(f"M{i}", "制袋机", "100") for i in range(8)]
        self.assertIsInstance(self._truncated(kept + [self._m("M9", "制袋机", "200")]),
                              bool)


class EquivalenceExposedTests(WorldMixin, TestCase):
    """三个字段必须**同时**出现在响应和 ScheduleRun 快照里（只给一处等于没给）。"""

    def setUp(self):
        from mdm.models import ProcessRoute, ProcessStep
        from mes.models import SchedulingPolicy

        self.client.force_login(make_user(username="qa_sched_equiv", role="生产主管"))
        SchedulingPolicy.objects.create(
            name="QA 等价性策略", objective="total_tardiness", is_default=True)
        # 两台同机型、节拍不同 → 该车间 same_pair_ratio 应是 1.0
        make_machine("QA-EQ-F1", FLEXO, "柔印机", speed="600")
        make_machine("QA-EQ-F2", FLEXO, "柔印机", speed="900")
        route = ProcessRoute.objects.create(
            code="QA-RT-EQ", name="QA 等价性路线", product=self.p_flexo)
        ProcessStep.objects.create(route=route, seq=1, name="柔印", workshop=FLEXO,
                                   std_hours=Decimal("1"), std_rate=Decimal("100"))
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  wo_no="QA-WO-EQ-0001", route=route,
                                  with_dispatch=False)

    def test_response_and_snapshot_carry_all_three_fields(self):
        from mes.models import ScheduleRun

        r = self.client.post("/api/v1/mes/scheduling/run/",
                             {"wo_ids": [self.wo.id]}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()

        self.assertEqual(body["machine_assignment_basis"], "arbitrary_stable")
        self.assertIn("workshop_ambiguous", body)
        self.assertIsInstance(body["capacity_truncated"], bool)

        flexo = [a for a in body["workshop_ambiguous"] if a["workshop"] == FLEXO]
        self.assertEqual(len(flexo), 1, body["workshop_ambiguous"])
        self.assertEqual(flexo[0]["same_pair_ratio"], 1.0,
                         "两台同机型异节拍 → 唯一一对就是差异对")

        run = ScheduleRun.objects.get(pk=body["run_id"])
        self.assertEqual(run.equivalence["machine_assignment_basis"],
                         "arbitrary_stable")
        self.assertEqual(run.equivalence["workshop_ambiguous"],
                         body["workshop_ambiguous"])
        self.assertEqual(run.equivalence["capacity_truncated"],
                         body["capacity_truncated"])
        # 机型纯度两个字段也随快照落库：只给响应等于"三个月后翻记录查不到"
        self.assertEqual(run.equivalence["machine_type_polluted"],
                         body["machine_type_polluted"])
        self.assertEqual(run.equivalence["workshop_majority"],
                         body["workshop_majority"])

    def test_response_reports_type_pollution_of_small_workshops(self):
        """flexo 保持"不排除任何机台，只报 polluted" —— 不给它开排除特例。

        两个要点：
        1. 空机型的 `MD-FLEXO-01`（真实库里名字是"柔印机1#"）**必须留在池里** ——
           空 `machine_type` 只构成缺失证据，不构成否定证据；
        2. 分母是**车间总台数（含未填机型）**，所以本夹具是 2/4 = 50%，
           不严格大于阈值 → 不触发过滤。这正是设计要的结果：
           小车间退化为止血前的行为（不过滤），只如实上报"没有主体机型"。
        """
        from mdm.models import Machine
        from mes.views import _candidate_pools

        # 复刻真实形态：两台有标注 + 一台空串但名字是柔印机
        Machine.objects.create(code="QA-EQ-BLANK", name="柔印机1#", workshop=FLEXO,
                               machine_type="", status="standby",
                               rated_speed=Decimal("0"))

        pools, report = _candidate_pools()
        codes = {m.code for m in pools[FLEXO]}
        row = {r["workshop"]: r for r in report}[FLEXO]

        self.assertIn("QA-EQ-BLANK", codes,
                      "空机型被排除了 —— 那是把「不知道」当成「不是」")
        self.assertEqual(row["major_ratio"], 0.5, "分母含未填机型：2 台柔印机 / 4 台")
        self.assertIs(row["machine_type_polluted"], True)
        self.assertIs(row["filtered"], False,
                      "没有异类机型可丢，filtered 应为 False（它是'真的少了台数'）")

    def test_history_without_snapshot_still_readable(self):
        """0015 迁移之前的老记录 equivalence 是 {}，明细接口不许因此 500/404。"""
        from mes.models import ScheduleRun, SchedulingPolicy

        run = ScheduleRun.objects.create(
            policy=SchedulingPolicy.objects.first(), status="preview",
            objective="total_tardiness", solver_status="OPTIMAL",
            wo_count=1, op_count=1, equivalence={},
            result=[{"wo_id": self.wo.id, "wo_no": self.wo.wo_no,
                     "step_seq": 1, "step_name": "柔印",
                     "machine_id": None, "machine_code": "",
                     "workshop": FLEXO, "start": 0, "end": 60, "minutes": 60}])

        r = self.client.get(f"/api/v1/mes/scheduling/runs/{run.id}/")

        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(r.json()["run"]["equivalence"], {},
                         "老记录给空 dict，不给 null（null 会被读成「记了，值是空」）")


# ============================================================
# ⑤ 求解器缺失：必须回 503 + 可操作文案，不许退化成 500
# ============================================================
class SolverMissingTests(WorldMixin, TestCase):
    """2026-10-26 事故的守卫：缺 ortools 时**说清楚**，别只说"请联系管理员"。

    ## 事故事实链

        8000 端口的服务跑在 `C:\\Python314` 下（agent 跑的是项目 `.venv`）
        → 那套环境里没装 ortools（.venv 里有 9.15.6755）
        → solve_schedule 里裸 `from ortools... import` 抛 ModuleNotFoundError
        → common/api.py 的统一兜底把它改成"服务器内部错误，请联系管理员"
        → 用户唯一的动作变成"等管理员"，而真实修复是一条 pip 命令。

    **代码一行都没错**，所以单测、门禁、code review 全绿 ——
    这类缺陷只能靠"把环境状态变成可注入的输入"来守。

    ## 三条断言分别守什么

      ① 接口回 503（不是 500），文案里读得到 ortools 与安装命令；
      ② overview 的 can_run 跟着变 False（按钮不许亮着等人踩）；
      ③ 启动自检会报 Warning（换个环境启动时就能看见，不用点开功能）。
    """

    def setUp(self):
        from mdm.models import ProcessRoute, ProcessStep
        from mes.models import SchedulingPolicy

        self.client.force_login(
            make_user(username="qa_sched_nosolver", role="生产主管"))
        SchedulingPolicy.objects.create(
            name="QA 无求解器策略", objective="total_tardiness", is_default=True)
        make_machine("QA-NOSOL-FLEXO", FLEXO, "柔印机")
        route = ProcessRoute.objects.create(
            code="QA-RT-NOSOL", name="QA 无求解器路线", product=self.p_flexo)
        # 工时要齐：让它一路走到求解那一步，而不是提前被"缺工时"挡掉 ——
        # 否则断言 503 会变成断言 200（被跳过的工单不进模型）。
        ProcessStep.objects.create(route=route, seq=1, name="柔印",
                                   workshop=FLEXO, std_hours=Decimal("1"),
                                   std_rate=Decimal("10"))
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  wo_no="QA-WO-NOSOL-0001", route=route,
                                  with_dispatch=False)

    @staticmethod
    def _solver_missing():
        """让 `import ortools` 失败 —— 与"那套解释器没装"完全等价。

        为什么不直接 mock `scheduling.load_cp_model`：
        那样只证明了"视图会转发一个异常"，**没证明 load_cp_model 真的把
        ModuleNotFoundError 翻译成了可操作文案** —— 而后者才是这次修的根因。
        拦 `builtins.__import__` 走的是真实代码路径。
        """
        import builtins

        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "ortools" or name.startswith("ortools."):
                raise ImportError("No module named 'ortools'")
            return real_import(name, *args, **kwargs)

        return mock.patch("builtins.__import__", fake_import)

    def test_run_returns_503_with_actionable_message(self):
        """缺依赖 → 503，且文案里必须能读到"装什么"。"""
        with self._solver_missing():
            r = self.client.post(
                "/api/v1/mes/scheduling/run/",
                {"wo_ids": [self.wo.id]}, content_type="application/json")

        self.assertEqual(r.status_code, 503, r.content[:500])
        body = r.json()
        self.assertIn("ortools", body["message"])
        self.assertIn("pip install", body["message"])
        self.assertNotIn(
            "服务器内部错误", body["message"],
            "缺依赖被说成『服务器内部错误，请联系管理员』—— 用户除了等没有动作可做")

    def test_overview_turns_can_run_off(self):
        """求解器不可用时 can_run 必须 False，否则按钮亮着等人踩。"""
        with self._solver_missing():
            r = self.client.get("/api/v1/mes/scheduling/overview/")

        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertIs(body["solver_available"], False, body)
        self.assertIs(body["can_run"], False,
                      "求解器没了 can_run 还是 True —— 前端会把按钮放出来")
        self.assertIn("ortools", body["solver_install_hint"])

    def test_overview_says_solver_is_available_in_this_env(self):
        """反向断言：本环境（.venv）装了 ortools，别把探针写成永远 False。

        永远 False 会让功能在所有环境里都不可用，而症状是"按钮一直是灰的"，
        比报错更难查 —— 所以两个方向都要钉。
        """
        r = self.client.get("/api/v1/mes/scheduling/overview/")

        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertIs(r.json()["solver_available"], True, r.content[:400])

    def test_system_check_covers_ortools(self):
        """启动自检的清单里必须有 ortools。

        为什么单独断言这一条：检查机制的代码在不在、报不报，都能从
        `test_system_check_reports_missing_dep` 看出来；但只要有人把
        OPTIONAL_DEPS 里的 ortools 删掉，那两条照样全绿，而**这个依赖
        正好就是本次事故的原因**。清单被删是无声的失效。
        """
        from common import checks

        modules = [m for m, _feature, _install in checks.OPTIONAL_DEPS]
        self.assertIn("ortools", modules,
                      "启动自检不再覆盖 ortools —— 换环境启动时又只能靠踩坑发现")

    def test_system_check_reports_missing_dep(self):
        """缺依赖时 system check 要真的报一条 Warning（带 id 与 hint）。"""
        from common import checks

        broken = (("qa_no_such_module_xyz", "测试功能", "pip install qa_no_such"),)
        with mock.patch.object(checks, "OPTIONAL_DEPS", broken):
            issues = checks.check_optional_deps(None)

        self.assertEqual(len(issues), 1, issues)
        self.assertEqual(issues[0].id, "common.W001")
        self.assertIn("qa_no_such_module_xyz", issues[0].msg)
        self.assertIn("pip install qa_no_such", issues[0].hint)

    def test_only_one_module_imports_ortools(self):
        """全仓只许 `mes/scheduling.py` 的 load_cp_model 里 import ortools。

        为什么要这条：求解器是**延迟导入**的（`solve_schedule` 内部），
        所以任何视图只要自己再写一句 `from ortools...`，就会绕开
        load_cp_model 的那层翻译，直接退化成"服务器内部错误"。
        2026-10-26 排查时就发现 `_solver_available` 曾经自己 import 了一遍 ——
        两处各写一份的后果是"体检说可用、点下去照样炸"。
        """
        import pathlib
        import re

        root = pathlib.Path(__file__).resolve().parent.parent
        pattern = re.compile(r"^\s*(?:from|import)\s+ortools\b", re.MULTILINE)
        allowed = {root / "mes" / "scheduling.py"}
        offenders = []
        for path in root.rglob("*.py"):
            parts = set(path.parts)
            if parts & {".venv", "staticfiles", "tmp", "media"}:
                continue
            if path.name.startswith("test") or path.name == "tests.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if pattern.search(text) and path not in allowed:
                offenders.append(str(path.relative_to(root)))

        self.assertEqual(
            offenders, [],
            f"这些文件绕开了 load_cp_model 直接 import ortools：{offenders}"
            "（缺依赖时会退化成 500「服务器内部错误」）")


class ApplyBlockedWhenAlreadyScheduledTests(WorldMixin, TestCase):
    """已排产的工单**只能预览**，不许再次应用（2026-10-26 用户要求）。

    事故：一张排过产的工单再点「自动排产 → 应用」，原有派工单被悄悄改机台/改时间，
    而车间可能已按原计划开工 —— 现场与系统对不上，且没有任何提示。

    这里钉三件事：
      ① 第一次 apply 正常（首次排产是允许的）；
      ② 同一张工单第二次 apply → **400**，文案里必须出现"只能预览"；
      ③ 预览（run）本身仍然 200，并在响应里带出"这单已有派工单"的事实 ——
         只拦应用不拦预览，用户才能在预览里看清现场已经派成什么样。
    """

    def setUp(self):
        from mdm.models import ProcessRoute, ProcessStep
        from mes.models import SchedulingPolicy

        self.client.force_login(
            make_user(username="qa_sched_apply_twice", role="生产主管"))
        SchedulingPolicy.objects.create(
            name="QA 重复应用策略", objective="total_tardiness", is_default=True)
        make_machine("QA-REAPPLY-FLEXO", FLEXO, "柔印机")
        route = ProcessRoute.objects.create(
            code="QA-RT-REAPPLY", name="QA 重复应用路线", product=self.p_flexo)
        ProcessStep.objects.create(route=route, seq=1, name="柔印",
                                   workshop=FLEXO, std_hours=Decimal("1"),
                                   std_rate=Decimal("10"))
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  wo_no="QA-WO-REAPPLY-1", route=route,
                                  with_dispatch=False)

    def _run(self):
        r = self.client.post("/api/v1/mes/scheduling/run/",
                             {"wo_ids": [self.wo.id]},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def test_preview_signature_detects_changed_step_parameters(self):
        from mes.models import ScheduleRun

        preview = self._run()
        run = ScheduleRun.objects.get(pk=preview['run_id'])
        self.assertTrue(run.result[0].get('route_signature'))
        step = self.wo.route.steps.get(seq=1)
        step.std_hours = Decimal('3')
        step.save(update_fields=['std_hours'])
        response = self.client.post(
            f'/api/v1/mes/scheduling/runs/{run.pk}/apply/', {},
            content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:400])
        self.assertIn('重新生成排产预览', response.json()['blocked'][0]['reason'])
        self.assertFalse(self.wo.dispatches.exists())

    def test_first_apply_ok_then_second_apply_is_rejected(self):
        first = self._run()
        r1 = self.client.post(
            f"/api/v1/mes/scheduling/runs/{first['run_id']}/apply/", {},
            content_type="application/json")
        self.assertEqual(r1.status_code, 200, r1.content[:400])

        second = self._run()      # 预览仍然可用
        r2 = self.client.post(
            f"/api/v1/mes/scheduling/runs/{second['run_id']}/apply/", {},
            content_type="application/json")

        self.assertEqual(r2.status_code, 400, r2.content[:400])
        body = r2.json()
        self.assertIn("只能预览", body["detail"])
        self.assertTrue(body["blocked_wo"], "要告诉前端是哪几张单被挡住")

    def test_preview_reports_existing_dispatches(self):
        """预览是**允许**的，而且必须把"已有派工单"这件事说出来。"""
        first = self._run()
        self.client.post(f"/api/v1/mes/scheduling/runs/{first['run_id']}/apply/",
                         {}, content_type="application/json")

        preview = self._run()
        self.assertIn(str(self.wo.id), preview["existing"])
        info = preview["existing"][str(self.wo.id)]
        self.assertEqual(info["count"], 1)
        # 刚派出去还没开工 → in_progress 为 0（只有 running/paused/done 才算在产）
        self.assertEqual(info["in_progress"], 0)
        self.assertEqual(preview["scheduled_wo"][0]["wo_no"], "QA-WO-REAPPLY-1")

    def test_old_preview_becomes_stale_after_wo_is_scheduled(self):
        """旧预览记录要跟着事实刷新成「已失效」。

        用户报障：历史单据里一排"待确认"，看着随时能点应用，
        实际覆盖的工单早被排过了（点应用必被 400）。

        这里造出这个局面：先跑一条预览（不应用），再跑一条并应用，
        然后看概览 —— 第一条必须显示"已失效"，并给出原因。
        """
        old = self._run()                     # 只预览，不应用
        new = self._run()
        r = self.client.post(f"/api/v1/mes/scheduling/runs/{new['run_id']}/apply/",
                             {}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])

        overview = self.client.get("/api/v1/mes/scheduling/overview/")
        self.assertEqual(overview.status_code, 200, overview.content[:300])
        runs = {row["id"]: row for row in overview.json()["runs"]}

        stale = runs[old["run_id"]]
        self.assertTrue(stale["stale"], stale)
        self.assertEqual(stale["status_display"], "已失效")
        self.assertIn("已经排过产", stale["stale_reason"])

        # 刚应用的那条是 applied，不该被误标成失效
        applied = runs[new["run_id"]]
        self.assertEqual(applied["status"], "applied")
        self.assertFalse(applied["stale"], applied)
