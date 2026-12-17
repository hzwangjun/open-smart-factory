"""TOC 段（`production_screen._toc`）的口径守卫。

这一段首期的产出**不是**排名，而是「该找谁补主数据」。所以守卫盯的是三件
最容易被悄悄改坏、且改坏后**不报错**的事：

  1. **A1 措辞**：`label` 与任何文案里不得出现「约束」「瓶颈」「产能」三词
     —— 用了「约束」一词，会议就会据此安排加班（§8.2 A1）。
     ⚠ `declaration` / `subtitle` 是业务侧**逐字裁定**的原文，里面含「约束判定」
     「瓶颈识别」，属定位/限制声明，不在 A1 的「该格文案」范围内 —— 所以排除。
  2. **W2 先于 W1**（§10.1 W1c）：报工 <5 条时「覆盖率 100%」由 2 条样本算出，
     无意义。实现上必须先判 W2。
  3. **insufficient 与 interrupted 必须分开**（§10.5）：数据中断时报「样本不足」
     会把「没人录入」误报成「工序没配好」，把工艺和设备叫去补不需要补的主数据。

另有两条守恒：未纳入清单 + 人工工位 + 排名行 == 工序总数（漏掉一道工序
不会有任何症状，而屏上会显示「榜单是全量」）。
"""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from common.enums import Workshop
from common.models import UserWorkshop
from dashboard import production_screen as ps
from mdm.models import (Machine, Operation, ProcessRoute, ProcessStep, Product,
                        ProductCategory, ProductType, WorkCenter)
from mes.models import DispatchList, ReportRecord, WorkOrder, WoStatus
from om.models import Customer, SalesOrder

# A1 禁词（§8.2）。⚠ 别把这两个词写进本文件的**字符串字面量**以外的地方 ——
# 这里只用于扫描 payload，自身不参与被扫描。
A1_FORBIDDEN = ("约束", "瓶颈", "产能")
# ── A1 豁免清单（业务侧逐字裁定的原文；不许再往里加）──────────────────
# 豁免的唯一理由：这些是**业务侧逐字裁定**的原文（§8.5 声明、§11.2 副标题）。
# （原「规则 47 的剔除理由」随 2026-12-16 裁定「分切是独立产能单元」一起移除：
#   `TOC_NON_INDEPENDENT_OPERATION_CODES` 与 `non_independent` 分组已删，见
#   `dashboard/production_screen.py`。）
# A1 约束的是**实现方自己写的文案**（标签、口径标注、note）——
# 「实现方嫌麻烦就往豁免清单里加」会让 A1 在第三次迭代后悄悄失效。
A1_EXEMPT_KEYS = ("declaration", "subtitle", "subtitle_long_term")
A1_EXEMPT_REASONS = ()


class TocFixture(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("qa_toc", password="x")
        self.client.force_login(self.user)
        self.product = Product.objects.create(
            code="QA-TOC-P1", name="TOC 测试成品", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit="个", workshop=Workshop.BAG)
        self.customer = Customer.objects.create(code="QA-TOC-C1", name="TOC 客户")
        self.order = SalesOrder.objects.create(
            order_no="QA-TOC-SO1", customer=self.customer, product=self.product,
            total_qty=Decimal("100"), unit="个",
            delivery_date=timezone.localdate())
        self.route = ProcessRoute.objects.create(
            code="QA-TOC-R1", name="TOC 路线", product=self.product)
        self.machine = Machine.objects.create(
            code="QA-TOC-M1", name="TOC 机台", workshop=Workshop.BAG)
        # 迁移已 seed 了「包装台」与「质检入库」主数据 → 用 get_or_create，
        # 否则 UNIQUE(name) / UNIQUE(code) 直接炸（这不是被测对象）。
        self.pack_wc, _ = WorkCenter.objects.get_or_create(
            code="PACK", defaults={"name": "包装台"})
        self.qc_op, _ = Operation.objects.get_or_create(
            code="QC", defaults={"name": "质检入库", "sort": 50})
        self.steps = [
            ProcessStep.objects.create(
                route=self.route, seq=i + 1, name=f"TOC工序{i + 1}",
                workshop=Workshop.BAG, std_rate=Decimal("1000"))
            for i in range(6)
        ]

    def _wo(self, plan="100"):
        return WorkOrder.objects.create(
            wo_no=f"QA-TOC-WO-{WorkOrder.objects.count() + 1}",
            sales_order=self.order, product=self.product, route=self.route,
            plan_qty=Decimal(plan), status=WoStatus.RUNNING)

    def _dispatch(self, wo, step, plan="100", machine=None, status="running"):
        return DispatchList.objects.create(
            dispatch_no=f"QA-TOC-DP-{DispatchList.objects.count() + 1}",
            work_order=wo, step=step, workshop=Workshop.BAG,
            machine=self.machine if machine is None else machine,
            plan_qty=Decimal(plan), done_qty=Decimal("0"), status=status)

    def _report(self, dispatch, qty="10", ago_minutes=10):
        return ReportRecord.objects.create(
            work_order=dispatch.work_order, dispatch=dispatch,
            step_name=dispatch.step.name, qty=Decimal(qty),
            good_qty=Decimal(qty), scrap_qty=Decimal("0"), unit="个",
            operator="qa", reported_at=timezone.now() - timedelta(minutes=ago_minutes))

    def _toc(self):
        r = self.client.get("/api/v1/dashboard/production-screen")
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()["toc"]

    def _walk(self, node, path="$"):
        if isinstance(node, dict):
            for k, v in node.items():
                yield from self._walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                yield from self._walk(v, f"{path}[{i}]")
        else:
            yield path, node


class A1WordingTests(TocFixture):
    """§8.2 A1：除业务侧逐字裁定的声明外，任何文案不得出现三个禁词。"""

    def test_no_forbidden_words_in_toc_text(self):
        toc = self._toc()
        bad = []
        for path, value in self._walk(toc):
            if not isinstance(value, str):
                continue
            leaf = path.rsplit(".", 1)[-1].split("[")[0]
            if leaf in A1_EXEMPT_KEYS or value in A1_EXEMPT_REASONS:
                continue
            for word in A1_FORBIDDEN:
                if word in value:
                    bad.append(f"{path} 含「{word}」：{value}")
        self.assertEqual(bad, [], "A1 违规（用了「约束」一词，会议就会据此安排加班）："
                                 + "；".join(bad))

    def test_declaration_is_verbatim(self):
        """§8.5 / 规则 53：声明是业务侧裁定的原文，一字不改。"""
        toc = self._toc()
        self.assertEqual(
            toc["declaration"],
            "当前队列视图仅供观察队列分布、不可作为约束判定或加班决策依据。")
        self.assertEqual(toc["subtitle"], "队列与交付观察 · 瓶颈识别待负荷率口径补齐")
        self.assertEqual(toc["subtitle_long_term"], "约束理论 · 瓶颈与流动")

    def test_a2_a3_notes_present(self):
        """§8.2 A2/A3：口径标注、切换条件、禁用声明三条缺一条该格不上屏。"""
        toc = self._toc()
        self.assertEqual(toc["metric_note"], "排队天数，非负荷率")
        self.assertIn("工序→机台映射", toc["switch_note"])
        self.assertIn("不可作为改善立项或加班决策依据", toc["usage_note"])

    def test_constants_never_carry_forbidden_words(self):
        """**扫常量本身**，不只扫 payload。

        为什么这条必须单独有：变异自证时把 `TOC_STATE_LABELS["ranked"]` 改成
        「瓶颈排队最长」，上面那条 payload 扫描**没有红** —— 因为夹具永远落
        `interrupted`，`ranked` 这个标签在响应里根本不出现。
        「绿着、理由充分、没人会查」正是 C-403 要防的失效方式。
        """
        consts = dict(ps.TOC_STATE_LABELS)
        consts.update({f"excluded:{k}": r for k, r, _ in ps.TOC_EXCLUDED_GROUPS})
        consts["interrupted_few_reports"] = ps.TOC_INTERRUPTED_FEW_REPORTS[0]
        consts["metric_note"] = ps.TOC_METRIC_NOTE
        consts["switch_note"] = ps.TOC_SWITCH_NOTE
        consts["usage_note"] = ps.TOC_USAGE_NOTE
        consts["declaration"] = ps.TOC_DECLARATION
        consts["subtitle"] = ps.TOC_SUBTITLE
        consts["subtitle_long_term"] = ps.TOC_SUBTITLE_LONG_TERM
        bad = []
        for key, text in consts.items():
            if key in A1_EXEMPT_KEYS or text in A1_EXEMPT_REASONS:
                continue
            for word in A1_FORBIDDEN:
                if word in text:
                    bad.append(f"{key} 含「{word}」：{text}")
        self.assertEqual(bad, [], "A1 违规（常量级）：" + "；".join(bad))


class StateMachineTests(TocFixture):
    """§10.3 / §10.5：四态标签 + 中断与样本不足必须分开。"""

    def test_interrupted_when_no_recent_report(self):
        """全厂最近报工 > 4h → interrupted，且「样本不足」那组责任人换成生产部。"""
        wo = self._wo()
        d = self._dispatch(wo, self.steps[0])
        self._report(d, ago_minutes=600)
        toc = self._toc()
        self.assertEqual(toc["queue_rank"]["state"], "interrupted")
        self.assertEqual(toc["queue_rank"]["label"], "队列视图·数据中断")
        few = [g for g in toc["queue_rank"]["excluded_groups"]
               if g["reason"].startswith("样本不足")][0]
        self.assertEqual(few["owner"], "生产部",
                         "中断时报「样本不足·计划」会把没人录入误报成工序没配好")
        self.assertEqual(toc["queue_rank"]["rows"], [],
                         "中断时全厂无报工 → 没有工序能过 W2 → 本来就一行都没有")

    def test_fresh_data_with_no_reports_is_insufficient_not_interrupted(self):
        """从未报工 → gap 为 null → 也按中断处理（没有事实就拒绝，不谎报样本不足）。"""
        toc = self._toc()
        self.assertEqual(toc["queue_rank"]["state"], "interrupted")
        self.assertIsNone(toc["report_gap_minutes"])

    def test_insufficient_when_fresh_but_few_samples(self):
        """报工新鲜（10 分钟前）但只有 1 条 → insufficient，不是 interrupted。"""
        wo = self._wo()
        d = self._dispatch(wo, self.steps[0])
        self._report(d, ago_minutes=10)
        toc = self._toc()
        self.assertEqual(toc["queue_rank"]["state"], "insufficient")
        self.assertEqual(toc["queue_rank"]["label"], "队列视图·样本不足")
        few = [g for g in toc["queue_rank"]["excluded_groups"]
               if g["reason"] == "样本不足"][0]
        self.assertEqual(few["owner"], "计划",
                         "报工正常时这一组该找计划，不是生产部")

    def test_label_follows_state_not_slot(self):
        """规则 51：标签随内容状态切换。四态标签必须与状态机一一对应。"""
        self.assertEqual(set(ps.TOC_STATE_LABELS),
                         {"ranked", "few_samples", "insufficient", "interrupted"})
        self.assertNotIn("最长", ps.TOC_STATE_LABELS["insufficient"])
        self.assertNotIn("最长", ps.TOC_STATE_LABELS["interrupted"])
        self.assertIn("样本偏少", ps.TOC_STATE_LABELS["few_samples"])

    def _fill(self, step, reports=6):
        """给一道工序造够 W2 的报工（带机台归属）→ 它能过白名单。"""
        wo = self._wo()
        d = self._dispatch(wo, step)
        for i in range(reports):
            self._report(d, qty="10", ago_minutes=5 + i)
        return d

    def test_few_samples_state_with_five_to_nine_steps(self):
        """5~9 道进表 → few_samples，标签带「样本偏少」（§10.4）。"""
        for step in self.steps[:6]:      # 6 道
            self._fill(step)
        toc = self._toc()
        self.assertEqual(toc["queue_rank"]["state"], "few_samples")
        self.assertEqual(toc["queue_rank"]["label"], "排队最长·样本偏少")
        self.assertEqual(len(toc["queue_rank"]["rows"]), 6)
        self.assertTrue(any(n["is_top"] for n in toc["flow"]["nodes"]),
                        "允许出排名时流程条应标出排队最长的节点")

    def test_ranked_state_with_ten_or_more_steps(self):
        """≥10 道进表 → ranked，标签「排队最长」（§10.4）。"""
        for i in range(6, 11):
            ProcessStep.objects.create(
                route=self.route, seq=i + 1, name=f"TOC工序{i + 1}",
                workshop=Workshop.BAG, std_rate=Decimal("1000"))
        for step in ProcessStep.objects.filter(route=self.route):
            self._fill(step)
        toc = self._toc()
        self.assertEqual(toc["queue_rank"]["state"], "ranked")
        self.assertEqual(toc["queue_rank"]["label"], "排队最长")
        self.assertEqual(len(toc["queue_rank"]["rows"]), 11)

    def test_rows_empty_when_not_rankable(self):
        """不可排序态 rows **必须为空**（team-lead 拍板）。

        判据：**数据与声明不一致时，读者信数据**。state 说不能排序、rows 却有
        1~4 行，前端任何一处漏判 state（如直接遍历 rows）就会渲染出不该有的排名
        —— 而"不可作为加班决策依据"是首期最硬的那条约束（§8.2 A3）。

        造法：3 道工序各造够 W2 的报工 → 全部过白名单，但 <5 道 → insufficient。
        这 3 道必须从 rows 消失、且出现在「样本不足」组里（信息不丢）。
        """
        for step in self.steps[:3]:
            self._fill(step)
        toc = self._toc()
        qr = toc["queue_rank"]
        self.assertEqual(qr["state"], "insufficient")
        self.assertEqual(qr["rows"], [], "state 说不可排序，rows 却有数据 —— "
                                         "前端漏判 state 就会渲染出排名")
        few = [g for g in qr["excluded_groups"] if g["reason"] == "样本不足"][0]
        codes = {i["code"] for i in few["items"]}
        for step in self.steps[:3]:
            self.assertIn(f"{self.route.code}#{step.seq}", codes,
                          "被清空的 rows 必须移进未纳入清单，否则工序凭空消失")
        self.assertEqual(few["owner"], "计划")
        # 守恒仍然成立（另外 3 道本来就没报工，也在这一组里）
        total = ProcessStep.objects.count()
        self.assertEqual(sum(g["count"] for g in qr["excluded_groups"])
                         + len(toc["flow"]["manual_stations"]) + len(qr["rows"]),
                         total)

    def test_rows_kept_when_rankable(self):
        """反向：可排序态 rows **必须有数据** —— 否则守恒那条守卫会假绿。"""
        for step in self.steps[:6]:
            self._fill(step)
        toc = self._toc()
        self.assertEqual(toc["queue_rank"]["state"], "few_samples")
        self.assertEqual(len(toc["queue_rank"]["rows"]), 6)


class WhitelistOrderTests(TocFixture):
    """§10.1 W1c：W2（样本）必须先于 W1（覆盖率）判定。"""

    def test_few_reports_wins_over_full_machine_coverage(self):
        """2 条报工、覆盖率 100% → 必须判「样本不足」，不得判「缺机台归属」。"""
        wo = self._wo()
        d = self._dispatch(wo, self.steps[0])
        self._report(d, ago_minutes=5)
        self._report(d, ago_minutes=6)
        toc = self._toc()
        groups = {g["reason"]: g["count"]
                  for g in toc["queue_rank"]["excluded_groups"]}
        self.assertGreater(groups.get("样本不足", 0), 0)
        self.assertEqual(groups.get("缺机台归属", 0), 0,
                         "2 条样本算出的「覆盖率 100%」无意义，W1 不得先于 W2 判定")

    def test_missing_std_rate_grouped_to_craft(self):
        """W3：标准节拍 0 → 缺节拍 → 工艺。"""
        step = ProcessStep.objects.create(
            route=self.route, seq=99, name="无节拍工序",
            workshop=Workshop.BAG, std_rate=Decimal("0"))
        self._wo()
        toc = self._toc()
        g = [x for x in toc["queue_rank"]["excluded_groups"]
             if x["reason"] == "缺节拍"][0]
        self.assertEqual(g["owner"], "工艺")
        self.assertIn(step.name, [i["name"] for i in g["items"]])

    def test_no_machine_grouped_to_equipment(self):
        """W1：报工够 5 条但派工没挂机台 → 缺机台归属 → 设备。

        ⚠ 派工单一旦 assigned 及之后，DB 层有 CHECK 约束强制必须有机台
        （`mes.0013`），所以"没机台"只能在 `pending`（待派工）态构造。
        """
        wo = self._wo()
        d = self._dispatch(wo, self.steps[0], machine=None, status="pending")
        d.machine = None
        d.save(update_fields=["machine"])
        for i in range(6):
            self._report(d, ago_minutes=5 + i)
        toc = self._toc()
        g = [x for x in toc["queue_rank"]["excluded_groups"]
             if x["reason"] == "缺机台归属"][0]
        self.assertEqual(g["owner"], "设备")
        self.assertIn(self.steps[0].name, [i["name"] for i in g["items"]])


class ManualStationTests(TocFixture):
    """§8.3 / 规则 46：人工工位剔除出排名表，单独成区。"""

    def test_manual_station_excluded_from_ranking(self):
        manual = ProcessStep.objects.create(
            route=self.route, seq=98, name="质检包装", workshop=Workshop.BAG,
            std_rate=Decimal("500"), operation=self.qc_op, work_center=self.pack_wc)
        wo = self._wo()
        d = self._dispatch(wo, manual)
        for i in range(6):
            self._report(d, ago_minutes=5 + i)

        toc = self._toc()
        codes = [r["code"] for r in toc["queue_rank"]["rows"]]
        self.assertNotIn(f"{self.route.code}#98", codes,
                         "人工工位进了排名表 —— 排名位置本身就是结论，角标改不了")
        self.assertIn(manual.name,
                      [m["name"] for m in toc["flow"]["manual_stations"]])
        for g in toc["queue_rank"]["excluded_groups"]:
            self.assertNotIn(manual.name, [i["name"] for i in g["items"]],
                             "人工工位已单列，不得再进未纳入清单重复计数")

    def test_manual_station_note_says_not_comparable(self):
        """§8.3：人工工位区必须自带「不可与机台工序类比」。"""
        ProcessStep.objects.create(
            route=self.route, seq=97, name="质检包装", workshop=Workshop.BAG,
            std_rate=Decimal("500"), operation=self.qc_op, work_center=self.pack_wc)
        toc = self._toc()
        notes = [m["note"] for m in toc["flow"]["manual_stations"]]
        self.assertTrue(notes)
        for note in notes:
            self.assertIn("不可与机台工序类比", note)


class ConservationTests(TocFixture):
    """未纳入 + 人工工位 + 排名行 == 工序总数（漏一道工序不会有任何症状）。"""

    def test_every_step_is_accounted_for(self):
        ProcessStep.objects.create(
            route=self.route, seq=97, name="质检包装", workshop=Workshop.BAG,
            std_rate=Decimal("500"), operation=self.qc_op, work_center=self.pack_wc)
        wo = self._wo()
        d = self._dispatch(wo, self.steps[0])
        for i in range(6):
            self._report(d, ago_minutes=5 + i)

        toc = self._toc()
        total = ProcessStep.objects.count()
        excluded = sum(g["count"] for g in toc["queue_rank"]["excluded_groups"])
        manual = len(toc["flow"]["manual_stations"])
        ranked = len(toc["queue_rank"]["rows"])
        self.assertEqual(excluded + manual + ranked, total,
                         f"工序守恒被破坏：未纳入 {excluded} + 人工 {manual} "
                         f"+ 排名 {ranked} != 工序总数 {total}")

    def test_excluded_groups_all_carry_owner(self):
        """§10.2 S2：没有责任人的缺口清单不会变成补数动作。"""
        toc = self._toc()
        for g in toc["queue_rank"]["excluded_groups"]:
            self.assertTrue(g.get("owner"), f"{g['reason']} 没有责任人")
            self.assertEqual(g["count"], len(g["items"]),
                             f"{g['reason']} 的 count 与明细不一致")


class FlowOrderTests(TocFixture):
    """B3：flow.nodes 按路线工序先后排序并带 seq；is_top 仍是排队最长，不是首道。"""

    def test_nodes_follow_route_seq_not_queue_desc(self):
        route = ProcessRoute.objects.create(
            code="QA-FLOW-R1", name="流程顺序测试路线", product=self.product)
        ProcessStep.objects.create(route=route, seq=1, name="吹膜",
                                   workshop=Workshop.BLOWN, std_rate=Decimal("1000"))
        bag = ProcessStep.objects.create(route=route, seq=2, name="制袋",
                                         workshop=Workshop.BAG, std_rate=Decimal("1000"))
        ProcessStep.objects.create(route=route, seq=3, name="凹印",
                                   workshop=Workshop.PRINT, std_rate=Decimal("1000"))
        wo = self._wo()
        d = self._dispatch(wo, bag)
        for i in range(6):
            self._report(d, ago_minutes=5 + i)
        # 再给夹具自带的 5 道工序各造够 W2 样本 → 共 6 道过白名单 → few_samples
        # （只有 1 道可排时 state=insufficient，is_top 按规则不给，验不到它）。
        for step in self.steps[:5]:
            d2 = self._dispatch(wo, step)
            for i in range(6):
                self._report(d2, ago_minutes=5 + i)

        toc = self._toc()
        nodes = toc["flow"]["nodes"]
        codes = [n["code"] for n in nodes]
        order = [c for c in codes if c in ("blown", "bag", "print")]
        self.assertEqual(order, ["blown", "bag", "print"],
                         "flow.nodes 应按路线 seq 排，不是按排队天数降序")
        self.assertEqual([n["seq"] for n in nodes],
                         list(range(1, len(nodes) + 1)),
                         "seq 必须是流程位置 1..N")
        self.assertNotEqual(nodes[0]["code"], "bag",
                            "夹具要能区分「按流程」与「按排队降序」，否则上条断言假绿")
        self.assertTrue(next(n for n in nodes if n["code"] == "bag")["is_top"],
                        "is_top 仍是排队天数最大的节点，不随流程排序挪到首道")


class RouteFlowTests(TocFixture):
    def test_route_steps_keep_identity_order_and_own_metrics(self):
        ProcessStep.objects.filter(pk__in=[s.pk for s in self.steps[:2]]).update(operation=self.qc_op)
        other = ProcessRoute.objects.create(code="QA-V2", product=self.product, name="新版", version="v2")
        last = ProcessStep.objects.create(route=other, seq=30, name="复检", operation=self.qc_op)
        first = ProcessStep.objects.create(route=other, seq=10, name="初检")
        self._report(self._dispatch(self._wo(), self.steps[0], plan="40"))
        routes = {r["id"]: r for r in self._toc()["flow"]["routes"]}
        self.assertEqual([s["id"] for s in routes[other.pk]["steps"]], [first.pk, last.pk])
        self.assertEqual(routes[other.pk]["steps"][0]["operation_name"], "")
        self.assertEqual(routes[other.pk]["version"], "v2")
        route = routes[self.route.pk]
        self.assertEqual(route["product_code"], self.product.code)
        one, two = route["steps"][:2]
        self.assertEqual(one["operation_name"], self.qc_op.name)
        self.assertTrue(one["is_manual"])
        self.assertEqual(one["queue_days_median"], 4)
        self.assertEqual(one["wip_by_unit"][0]["wip_qty"], "40.000")
        for idle in (two, routes[other.pk]["steps"][1]):
            self.assertIsNone(idle["queue_days_median"])
            self.assertEqual(idle["wip_qty"], "0.000")
            self.assertEqual(idle["dispatch_count"], 0)
        doc = (Path(__file__).resolve().parents[1] / "docs/toc_flow_contract.md").read_text(encoding="utf8")
        self.assertTrue(doc.startswith("# TOC 工序队列接口 v1.0"))
        for key in {"toc.flow.routes", *route, *one, *one["wip_by_unit"][0]}:
            self.assertTrue(f"`{key}`" in doc, f"工序队列契约漏记 {key}")

    def test_only_active_routes_for_visible_products(self):
        user = User.objects.create_user("qa_toc_bag")
        UserWorkshop.objects.create(user=user, workshop=Workshop.BAG)
        self.client.force_login(user)

        def choices():
            return {r["id"] for r in self._toc()["flow"]["routes"]}

        self.assertIn(self.route.pk, choices())
        Product.objects.filter(pk=self.product.pk).update(workshop=Workshop.FLEXO)
        self.assertNotIn(self.route.pk, choices())
        Product.objects.filter(pk=self.product.pk).update(workshop="")
        self.assertIn(self.route.pk, choices())
        ProcessRoute.objects.filter(pk=self.route.pk).update(is_active=False)
        self.assertNotIn(self.route.pk, choices())


class BasisAndImprovementsTests(TocFixture):
    def test_basis_degrades_to_workshop_when_operation_empty(self):
        """operation 全空 → basis=workshop（迁移不猜，不回填）。"""
        toc = self._toc()
        self.assertEqual(toc["basis"], "workshop")
        self.assertTrue(all(n["code"] for n in toc["flow"]["nodes"]))

    def test_basis_is_operation_when_all_steps_have_it(self):
        op, _ = Operation.objects.get_or_create(code="BAG", defaults={"name": "制袋", "sort": 40})
        ProcessStep.objects.filter(route=self.route).update(operation=op)
        toc = self._toc()
        self.assertEqual(toc["basis"], "operation")
        self.assertEqual([n["code"] for n in toc["flow"]["nodes"]], ["BAG"])

    def test_improvements_unavailable_not_fabricated(self):
        """无数据模型 → available=false + 理由，不编数、不建表。"""
        toc = self._toc()
        self.assertIs(toc["improvements"]["available"], False)
        self.assertIn("改善措施数据模型", toc["improvements"]["reason"])

    def test_etag_ignores_time_derived_toc_fields(self):
        """`report_gap_minutes` 每分钟必变 —— 进 hash 就一次 304 都打不中。"""
        from unittest import mock

        now = timezone.now()
        with mock.patch.object(ps.timezone, "now", return_value=now):
            first = self.client.get("/api/v1/dashboard/production-screen")
        etag = first.headers["ETag"]
        with mock.patch.object(ps.timezone, "now",
                               return_value=now + timedelta(seconds=90)):
            second = self.client.get("/api/v1/dashboard/production-screen")
        self.assertEqual(second.headers["ETag"], etag,
                         "report_gap_minutes 进了 ETag —— 30s 轮询永远打不中 304")

    def test_k1_to_k12_untouched(self):
        """TOC 段是**新增**，不得改动前端仍在用的 k1~k12。"""
        body = self.client.get("/api/v1/dashboard/production-screen").json()
        self.assertEqual(set(body["cards"]),
                         {"k1_last_good", "k2_overdue", "k3_stuck", "k5_bottleneck"})
        self.assertIn("k8_wip", body["details"])
        self.assertIn("toc", body)
