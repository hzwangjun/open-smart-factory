"""WIP 派生服务的口径回归（业务方 2026-10-20 那六条）。

每一条都对应一种"看起来对、其实没人认"的错法，所以逐条钉：
  1. 不出跨单位合计
  2. running / waiting 双列分开
  3. waiting 里按 plan_start 三分，**只有 overdue 是异常**
  4. 数量只能 plan_qty - done_qty
  5. 没有趋势就不返回趋势（不许编）
  6. 与大屏 K8 同一份状态集合（防止两个在制数）
"""

from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from common.enums import Workshop
from common.models import UserWorkshop
from mdm.models import Machine, Product, ProductCategory, ProductType
from mes.models import DispatchList, WorkOrder, WoStatus
from om.models import Customer, SalesOrder
from wms.wip import wip_by_unit


class WipFixture(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        from common.models import current_workshops

        self.user = User.objects.create_user("qa_wip", password="x", is_staff=True)
        UserWorkshop.objects.create(user=self.user, workshop=Workshop.BAG)
        # 服务层读的是 ContextVar（由中间件设置）；单测里直接设
        current_workshops.set([Workshop.BAG])

        # ⚠ 夹具刻意用**中文标签**建产品（模拟 help_text 教出来的历史写法），
        # 用来验证服务层会把它归一成字典码。断言的 unit 一律是码。
        self.p_piece = self._product("QA-WIP-P1", "个")
        self.p_wan = self._product("QA-WIP-P2", "万个")
        self.customer = Customer.objects.create(code="QA-WIP-C1", name="WIP客户")
        self.order = SalesOrder.objects.create(
            order_no="QA-WIP-SO1", customer=self.customer, product=self.p_piece,
            total_qty=Decimal("1000"), unit="个",
            delivery_date=timezone.localdate())
        self.machine, _ = Machine.objects.get_or_create(
            code="QA-WIP-M1", defaults={"name": "WIP机台",
                                        "workshop": Workshop.BAG})

    def tearDown(self):
        from common.models import current_workshops

        current_workshops.set(None)

    def _product(self, code, unit):
        return Product.objects.create(
            code=code, name=f"WIP成品{code}", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit=unit,
            workshop=Workshop.BAG)

    def _dispatch(self, product, plan, done="0", status="assigned",
                  plan_start=None, no=1):
        wo = WorkOrder.objects.create(
            wo_no=f"QA-WIP-WO-{product.code}-{no}", sales_order=self.order,
            product=product, plan_qty=Decimal(str(plan)), status=WoStatus.RUNNING)
        return DispatchList.objects.create(
            dispatch_no=f"QA-WIP-DP-{product.code}-{no}", work_order=wo,
            workshop=Workshop.BAG, machine=self.machine,
            plan_qty=Decimal(str(plan)), done_qty=Decimal(str(done)),
            status=status, plan_start=plan_start)


class _RawDispatchMixin:
    """造单助手：可以指定**机台 / 车间 / 产品**（`_dispatch` 写死了 bag+机台）。

    ⚠ 默认 `status="assigned"` + `machine=None` 是**非法组合**（2026-10-22 起）：
    数据库约束 `dispatch_machine_required_after_assigned` 要求「已派工及之后必须有机器」。
    想造"没机台"的单，必须显式传 `status="pending"`（待派工）——
    这是唯一合法的「还没有机台」状态。忘了传会拿到 IntegrityError，
    而不是一个看起来正常的对象，这一点是刻意的（宁可造数当场报错，
    也不要造出一条线上根本不可能存在的数据来当断言依据）。
    """

    def _raw(self, product=None, plan="10", status="assigned",
             workshop=None, machine=None, no=1):
        product = product or self.p_piece
        wo = WorkOrder.objects.create(
            wo_no=f"QA-WIP-RAW-{WorkOrder.objects.count() + 1}",
            sales_order=self.order, product=product,
            plan_qty=Decimal(str(plan)), status=WoStatus.RUNNING)
        return DispatchList.objects.create(
            dispatch_no=f"QA-WIP-RAW-DP-{DispatchList.objects.count() + 1}",
            work_order=wo, workshop=workshop or Workshop.BAG,
            machine=machine, plan_qty=Decimal(str(plan)),
            status=status, done_qty=Decimal("0"))


class WipServiceTests(WipFixture):

    def test_no_cross_unit_total(self):
        """① 不出任何跨单位合计 —— 出了就是"物理上不存在的数"。"""
        self._dispatch(self.p_piece, 100, status="running", no=1)
        self._dispatch(self.p_wan, 5, status="running", no=2)

        data = wip_by_unit()
        units = {u["unit"] for u in data["by_unit"]}
        # 归一化后 unit 是**字典码**（中文标签 个/万个 已被折算）
        self.assertEqual(units, {"piece", "wan_piece"}, "应按单位各成一行")
        # 顶层不许出现任何跨单位合计
        for forbidden in ("total", "all", "sum", "total_qty", "wip_total"):
            self.assertNotIn(forbidden, data,
                             f"出现了跨单位合计字段 {forbidden}")

    def test_running_and_waiting_are_separate_columns(self):
        """② 双列：已开工在制 vs 已派未开工，必须分开。"""
        self._dispatch(self.p_piece, 100, status="running", no=1)
        self._dispatch(self.p_piece, 50, status="assigned", no=2)

        row = next(u for u in wip_by_unit()["by_unit"] if u["unit"] == "piece")
        self.assertEqual(row["running"]["dispatches"], 1)
        self.assertEqual(row["waiting"]["dispatches"], 1)
        self.assertNotEqual(
            row["running"], row["waiting"],
            "两列被合并了 —— 车间主任没法区分'在做的'和'压着没动的'")

    def test_waiting_split_by_plan_start_overdue_is_the_only_exception(self):
        """③ plan_start 三分；**only overdue is abnormal**。"""
        now = timezone.now()
        self._dispatch(self.p_piece, 10, status="assigned", no=1,
                       plan_start=now + timezone.timedelta(days=3))   # future
        self._dispatch(self.p_piece, 20, status="assigned", no=2,
                       plan_start=None)                                # missing
        self._dispatch(self.p_piece, 30, status="assigned", no=3,
                       plan_start=now - timezone.timedelta(days=2))    # overdue

        row = next(u for u in wip_by_unit()["by_unit"] if u["unit"] == "piece")
        split = row["waiting_plan_start"]
        self.assertEqual(split["future"]["dispatches"], 1)
        self.assertEqual(split["missing"]["dispatches"], 1)
        self.assertEqual(split["overdue"]["dispatches"], 1)
        # 关键：异常只有 overdue 那一格，不是 waiting 总数（3）
        self.assertEqual(row["waiting"]["dispatches"], 3)
        self.assertEqual(split["overdue"]["dispatches"], 1,
                         "把计划还没到的也算成异常 → 看板会写'3 张未开工'，现场会否掉")

    def test_qty_is_plan_minus_done(self):
        """④ 数量 = plan_qty - done_qty（都在派工单上）。"""
        self._dispatch(self.p_piece, 100, done="30", status="running", no=1)
        row = next(u for u in wip_by_unit()["by_unit"] if u["unit"] == "piece")
        self.assertEqual(row["running"]["qty"], "70.000")

    def test_no_fake_trend(self):
        """⑤ 没有快照表就不给趋势（不许编一个"涨/跌"）。"""
        data = wip_by_unit()
        self.assertIsNone(data["trend"])
        self.assertIn("快照", data["trend_unavailable_reason"])

    def test_open_statuses_match_production_screen(self):
        """⑥ 与大屏同一份状态集合 —— 否则大屏 117、孪生 118，一定被追问。"""
        from dashboard.production_screen import OPEN_DISPATCH_STATUSES

        self._dispatch(self.p_piece, 10, status="running", no=1)
        self._dispatch(self.p_piece, 10, status="assigned", no=2)
        self._dispatch(self.p_piece, 10, status="pending", no=3)

        data = wip_by_unit()
        self.assertEqual(data["checks"]["open_statuses"],
                         list(OPEN_DISPATCH_STATUSES))
        # pending 不计入在制，但必须单独可见
        self.assertEqual(data["checks"]["open_dispatches"], 2)
        row = data["by_unit"][0]
        self.assertEqual(row["unassigned"]["dispatches"], 1)

    def test_respects_workshop_scope(self):
        """走了 scoped()：别的车间的派工单不该出现。"""
        other = Product.objects.create(
            code="QA-WIP-P9", name="别车间成品", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit="个",
            workshop=Workshop.FLEXO)
        m2, _ = Machine.objects.get_or_create(
            code="QA-WIP-M9", defaults={"name": "柔印机",
                                        "workshop": Workshop.FLEXO})
        wo = WorkOrder.objects.create(
            wo_no="QA-WIP-WO-FLEXO", sales_order=self.order, product=other,
            plan_qty=Decimal("10"), status=WoStatus.RUNNING)
        DispatchList.objects.create(
            dispatch_no="QA-WIP-DP-FLEXO", work_order=wo,
            workshop=Workshop.FLEXO, machine=m2,
            plan_qty=Decimal("10"), status="running")

        data = wip_by_unit()
        total_running = sum(u["running"]["dispatches"] for u in data["by_unit"])
        self.assertEqual(total_running, 0,
                         "看不到 flexo，但它的派工单被算进来了（scoped 没生效）")


class WipPendingOverdueTests(WipFixture):
    """业务方 2026-10-20 的第二轮验收意见：
    **"不进在制合计" ≠ "不参与超期判定"**。

    库里那 2 张 pending 的 plan_start 已经过了两天，还压在全厂积压第一的机台上。
    把它们从超期里摘掉，主任就看不见最该看的两张 —— 所以超期基数必须是
    assigned + pending，同时在 unassigned 块里单列 pending 的超期数。
    """

    def test_pending_overdue_counts_in_overdue_basis(self):
        now = timezone.now()
        # 1 张 assigned 超期 + 1 张 pending 超期
        self._dispatch(self.p_piece, 10, status="assigned", no=1,
                       plan_start=now - timezone.timedelta(days=2))
        self._dispatch(self.p_piece, 20, status="pending", no=2,
                       plan_start=now - timezone.timedelta(days=1))

        row = next(u for u in wip_by_unit()["by_unit"] if u["unit"] == "piece")
        self.assertEqual(row["waiting_plan_start"]["scope_basis"],
                         "assigned+pending",
                         "超期基数必须写明含 pending，否则读的人会拿它和 waiting 对不上")
        self.assertEqual(
            row["waiting_plan_start"]["overdue"]["dispatches"], 2,
            "pending 的超期被漏掉了 —— 主任看不见最该看的那两张")
        # 同时在 unassigned 块里单列 pending 的超期数
        self.assertEqual(row["unassigned"]["overdue_of_unassigned"], 1)
        # 但 pending 仍然**不算在制**
        self.assertEqual(row["waiting"]["dispatches"], 1,
                         "pending 混进了 waiting —— 又变成两套在制数")

    def test_machine_block_includes_pending(self):
        """机台级必须一张不漏（含 pending）：主任问的是"这台机压了几张"。"""
        now = timezone.now()
        self._dispatch(self.p_piece, 10, status="running", no=1)
        self._dispatch(self.p_piece, 10, status="assigned", no=2,
                       plan_start=now - timezone.timedelta(days=1))
        self._dispatch(self.p_piece, 10, status="pending", no=3,
                       plan_start=now - timezone.timedelta(days=1))

        data = wip_by_unit()
        m = next(x for x in data["by_machine"]
                 if x["machine_code"] == self.machine.code)
        self.assertEqual(m["running"], 1)
        self.assertEqual(m["waiting"], 1)
        self.assertEqual(m["unassigned"], 1)
        self.assertEqual(m["unfinished"], 3,
                         "机台未完成数漏了 pending —— 主任会问'还有两张哪去了'")
        self.assertEqual(m["overdue"], 2, "机台超期也只该算未开工的两张")

    def test_machine_total_reconciles_with_open_plus_pending(self):
        """机台合计必须 = 在制(117 口径) + pending，否则就是漏单。"""
        self._dispatch(self.p_piece, 10, status="running", no=1)
        self._dispatch(self.p_piece, 10, status="assigned", no=2)
        self._dispatch(self.p_piece, 10, status="pending", no=3)

        data = wip_by_unit()
        pending = sum(u["unassigned"]["dispatches"] for u in data["by_unit"])
        self.assertEqual(
            data["checks"]["machine_unfinished_total"],
            data["checks"]["open_dispatches"] + pending,
            "机台口径和在制口径对不上 —— 一定有单没落到机台上")


class WipMachineAttributionTests(WipFixture):
    """业务方 2026-10-20 第三轮：机台的**空间归属必须来自设备主数据**。

    实测问题：按单据车间分组时，一台制袋机被拆进 3 个车间组
    （2 张单据车间为空、1 张填成 fabric、3 张 bag）——
    主任在 bag 车间看不到这台机，在 fabric 车间又看到一台制袋机。
    单据车间是"责任归口"（会空、会填错、会随调拨变），不能拿来做空间归属。
    """

    def test_machine_workshop_comes_from_master_data(self):
        now = timezone.now()
        # 同一台机（bag）上挂一张"单据车间=fabric"的单（模拟填错）
        self._dispatch(self.p_piece, 10, status="assigned", no=1,
                       plan_start=now - timezone.timedelta(days=1))
        d = DispatchList.objects.get(dispatch_no="QA-WIP-DP-QA-WIP-P1-1")
        d.workshop = Workshop.FLEXO
        d.save(update_fields=["workshop"])

        data = wip_by_unit()
        m = next(x for x in data["by_machine"]
                 if x["machine_code"] == self.machine.code)
        self.assertEqual(m["workshop"], Workshop.BAG,
                         "空间归属取了单据车间 —— 这台机会同时出现在两个车间里")
        self.assertEqual(m["responsibility_workshops"], [Workshop.FLEXO],
                         "责任归口没单独给出来 —— 填错的单据就查不到了")

    def test_idle_machines_are_counted_not_silently_dropped(self):
        """没单的机台不在 by_machine 里，但必须有计数提示（孪生要 LEFT JOIN）。"""
        from mdm.models import Machine

        Machine.objects.create(code="QA-WIP-IDLE", name="闲置机",
                               workshop=Workshop.BAG)
        self._dispatch(self.p_piece, 10, status="running", no=1)

        data = wip_by_unit()
        checks = data["checks"]
        self.assertEqual(checks["machines_idle"],
                         checks["machines_in_scope"]
                         - checks["machines_with_unfinished"])
        self.assertGreaterEqual(checks["machines_idle"], 1,
                                "闲置机台没被算出来 —— 孪生少画几台没人知道")
        codes = [x["machine_code"] for x in data["by_machine"]]
        self.assertNotIn("QA-WIP-IDLE", codes,
                         "闲置机台不该出现在 by_machine（它会由 LEFT JOIN 补上）")


class WipUnitNormalizationTests(WipFixture):
    """单位写法归一（2026-10-20 team-lead 裁决）。

    同一个物理单位有两种写法：字典码 `wan_piece` 与中文标签 `万个`
    （`mes/models.py` 的 help_text 曾经教人填中文）。不归一就被拆成两个桶，
    而**屏上完全正常**，只是某个单位的数偏小。

    ⚠ 注意：**留空是设计**（沿用 `Product.unit`），不是缺陷 ——
    所以空单位不补数据、不改默认值，只把它从"单位分组"里拿出来单列。
    """

    def _product_with_unit(self, code, unit):
        return Product.objects.create(
            code=code, name=f"单位测试{code}", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit=unit,
            workshop=Workshop.BAG)

    def test_code_and_label_merge_into_one_group(self):
        """`wan_piece` 与 `万个` 必须合并成一组，并打印合并自证。"""
        p_code = self._product_with_unit("QA-UNIT-CODE", "wan_piece")
        p_label = self._product_with_unit("QA-UNIT-LABEL", "万个")
        self._dispatch(p_code, 10, status="running", no=1)
        self._dispatch(p_label, 20, status="running", no=2)

        data = wip_by_unit()
        units = [u["unit"] for u in data["by_unit"]]
        self.assertIn("wan_piece", units)
        self.assertNotIn("万个", units,
                         "中文标签自成了一组 —— 同一单位被拆成两个桶")

        row = next(u for u in data["by_unit"] if u["unit"] == "wan_piece")
        self.assertEqual(row["unit_display"], "万个", "前端要显示的是中文")
        self.assertEqual(row["running"]["dispatches"], 2,
                         "合并后应包含两种写法的单")

        norm = data["units_normalization"]
        self.assertEqual(norm["before_groups"], norm["after_groups"] + 1,
                         f"合并前后组数没体现出差异：{norm}")
        self.assertEqual(len(norm["merges"]), 1, f"合并自证缺失：{norm}")
        self.assertEqual(norm["merges"][0]["to"], "wan_piece")
        self.assertIn("万个", norm["merges"][0]["from"])

    def test_empty_unit_goes_to_undetermined_bucket_with_product_codes(self):
        """单位为空 → 不进单位分组，单列并点名产品编码（可修的数据）。"""
        p_empty = self._product_with_unit("QA-UNIT-EMPTY", "")
        d = self._dispatch(p_empty, 50000, status="assigned", no=1)

        data = wip_by_unit()
        self.assertNotIn("", [u["unit"] for u in data["by_unit"]],
                         "空单位混进了单位分组 —— 读者会当成'第五种单位'")
        und = data["unit_undetermined"]
        self.assertEqual(und["dispatches"], 1)
        self.assertEqual(float(und["qty"]), 50000.0)
        self.assertEqual(und["products"], ["QA-UNIT-EMPTY"],
                         "没点名产品 —— 它就成了一条没法修的数据")
        self.assertIn("回落", und["reason"],
                      "reason 必须说明'回落也取不到值'，否则下一个人会去填派工单的单位（没用）")
        self.assertTrue(d.dispatch_no)

    def test_no_data_change_on_report_unit(self):
        """留空是设计：本服务**不许**顺手回填 ReportRecord.unit / DispatchList.unit。"""
        from mes.models import ReportRecord

        before = list(ReportRecord.objects.values_list("unit", flat=True))
        wip_by_unit()
        after = list(ReportRecord.objects.values_list("unit", flat=True))
        self.assertEqual(before, after, "服务层改动了报工单位数据")


class WipWorkshopFilterTests(_RawDispatchMixin, WipFixture):
    """显式筛选必须与可见性**同口径**（按机台），并对 SET_NULL 有兜底。

    背景（2026-10-20 team-lead 实测）：未完成单按单据车间 fabric=26、按机台车间 fabric=24。
    差的 2 张是"单据车间填 fabric、机台其实是 print/bag"。同一个键两个入口给出不同集合，
    主任点两次会看到两个数，然后得出"这屏的数每次都不一样" —— 比算错更糟：
    算错还能对账，不一致会被当成"系统随机"。
    """

    def test_filter_by_machine_workshop_returns_only_that_workshop(self):
        """按 fabric 筛 → 返回集合里的机台必须**全部**是 fabric（集合断言，不是数对上）。"""
        from mdm.models import Machine
        from common.models import current_workshops

        # 该用户要能看到 flexo 才谈得上"筛 flexo"（服务层假定入参在可见集内）
        current_workshops.set([Workshop.BAG, Workshop.FLEXO])
        m_fab, _ = Machine.objects.get_or_create(
            code="QA-WIP-MFAB", defaults={"name": "制布机",
                                          "workshop": Workshop.FLEXO})
        self._raw(workshop=Workshop.FLEXO, machine=m_fab, no=1)
        # 一张"单据填 flexo、机台是 bag"的错归口单：按机台筛时**不该**出现在 flexo 里
        self._raw(workshop=Workshop.FLEXO, machine=self.machine, no=2)

        data = wip_by_unit(workshop=Workshop.FLEXO)
        shops = {m["workshop"] for m in data["by_machine"]}
        self.assertTrue(shops, "按车间筛后一台机都没有，场景不成立")
        self.assertEqual(shops, {Workshop.FLEXO},
                         f"筛 flexo 却带出了别车间的机台：{shops}")
        codes = {m["machine_code"] for m in data["by_machine"]}
        self.assertNotIn(self.machine.code, codes,
                         "按机台车间筛，不该出现 bag 的机台（它是单据车间填错的单）")

    def test_filter_falls_back_to_dispatch_workshop_when_machine_null(self):
        """兜底路径：没有机台的单，按**单据车间**进组（否则它哪个车间都不属于）。

        ⚠ 造的是 `pending`（待派工）而不是 `assigned`（2026-10-22 改）。
        因为数据库约束 `dispatch_machine_required_after_assigned` 规定
        「已派工及之后必须有机器」—— 「已派工但没机台」在新规则下是**非法数据**，
        ORM 根本造不出来，就算测了也不代表线上能出现。

        而「待派工、还没机台」恰恰是最常见的合法场景（单刚开、还没分到机台），
        所以这条用例改成测它，比原来更贴近真实：
        这种单必须按单据车间进组，否则待派工的单会从所有车间视图里同时消失。
        """
        self._raw(workshop=Workshop.BAG, machine=None, status="pending")

        data = wip_by_unit()
        # ⚠ 断的是 **unassigned** 块，不是 waiting：
        # 本模块把 pending 归到 `unassigned`（待派工）、assigned 归到 `waiting`（待开工），
        # 两者故意分块 —— 混在一起会让"待派工有多少"这个数消失。
        # 兜底分支（按单据车间判可见性）对两者是同一段代码，所以测哪个都覆盖得到。
        pending_total = sum(u["unassigned"]["dispatches"] for u in data["by_unit"])
        self.assertEqual(pending_total, 1,
                         "没机台的待派工单被过滤掉了 —— 兜底分支没生效")
        self.assertEqual(data["checks"]["open_without_machine"], 1,
                         "无机器计数没跟上，这条单会静默消失")
        self.assertEqual(data["unassigned_machine"]["dispatches"], 1,
                         "unassigned_machine 没给出，前端看不到这 1 张")

    def test_machine_with_dispatch_cannot_be_deleted(self):
        """有机台历史凭证的机台**删不掉**（PROTECT），所以"不用了"只能走停用。

        这条守的是两个互相依赖的决定（2026-10-22）：
          ① 派工单的 machine 是 PROTECT，不是 SET_NULL；
          ② 机台状态多了一个 retired（停用）。
        只做 ① 不做 ②，删除按钮会变成 500，而现场唯一的出路是去改数据库 ——
        所以两条必须一起在，这条用例就是它们的合体守卫。

        为什么不能退回 SET_NULL：SET_NULL 与「已派工必须有机器」的 CHECK 约束
        直接对立 —— 删机台那一刻的 UPDATE 自己就违反约束。
        而且就算让那条 UPDATE 过去，"这台活是哪台机做的"也会永久消失，
        而派工单是生产凭证，恰恰要长期可查。
        """
        from django.db.models import ProtectedError
        from mdm.models import Machine, MachineStatus

        m2, _ = Machine.objects.get_or_create(
            code="QA-WIP-MDEL", defaults={"name": "待停用机台",
                                          "workshop": Workshop.BAG})
        d = self._raw(workshop=Workshop.BAG, machine=m2)

        # ① 有派工单时删除必须被拒绝
        with self.assertRaises(ProtectedError, msg="机台连派工单一起被删掉了 —— PROTECT 没生效"):
            m2.delete()

        # ② 拒绝之后数据必须原样：机台还在、单还挂着机台
        self.assertTrue(Machine.objects.filter(pk=m2.pk).exists())
        d.refresh_from_db()
        self.assertEqual(d.machine_id, m2.pk,
                         "删除被拒了但派工单的机台却被置空了 —— 半截状态")

        # ③ 停用是可用的替代出口，且不影响单据与在制统计
        m2.status = MachineStatus.RETIRED
        m2.save(update_fields=["status"])
        m2.refresh_from_db()
        self.assertEqual(m2.status, MachineStatus.RETIRED)

        data = wip_by_unit()
        waiting = sum(u["waiting"]["dispatches"] for u in data["by_unit"])
        self.assertEqual(waiting, 1, "机台停用后这张单从车间视图里消失了")
        self.assertEqual(data["checks"]["open_without_machine"], 0,
                         "机台还在，不该被算成 open_without_machine")


class SharedUnitNormalizationTests(TestCase):
    """归一化只有**一处实现**（`common/units.py`），且自证能挡住两种写法。

    为什么单独立一条：`wms/wip.py` 与 `mdm/site_api.py` 的分桶都会用到它。
    各写一份会长出第二套语义，而且两边都不会报错 ——
    这正是"单位写成两种、屏上看着正常"那个 bug 的成因。
    """

    def test_normalize_is_shared_and_handles_both_spellings(self):
        import pathlib

        from common.units import normalize_unit

        self.assertEqual(normalize_unit("万个")[0], "wan_piece")
        self.assertTrue(normalize_unit("万个")[1], "中文标签应被标记为已归一")
        self.assertEqual(normalize_unit("wan_piece"), ("wan_piece", False))
        self.assertEqual(normalize_unit(" 万个 ")[0], "wan_piece",
                         "前后空格要 strip（最常见的脏值）")
        self.assertEqual(normalize_unit(""), ("", False),
                         "空串**不猜不回落**，由调用方决定（留空是设计）")
        self.assertEqual(normalize_unit("吨吨吨"), ("吨吨吨", False),
                         "不认识的写法原样保留 —— 猜错比留着更糟")

        # 只在 common/units.py 定义一次（源码扫描，防复制）
        root = pathlib.Path(__file__).resolve().parent.parent
        defs = []
        for path in root.rglob("*.py"):
            # 2026-11-12：`tmp/` 里是历史备份与隔离副本（route_snapshot_backup_*、
            # gitee_clean_verify/），它们是**代码快照**不是源码。扫进去会让
            # "全项目只定义一次"的断言数到 3～10 个额外副本，而源码其实没变。
            # 排除的是"非源码目录"，不是放宽规则 —— 真正的源码重复仍会被抓到。
            if ({"tmp", ".venv", ".git", "node_modules", "__pycache__", "migrations"}
                    & set(path.parts)):
                continue
            if path.name.startswith("test") or path.name == "tests_wip.py":
                continue
            if "def normalize_unit(" in path.read_text(encoding="utf-8",
                                                       errors="ignore"):
                defs.append(path.relative_to(root).as_posix())
        self.assertEqual(defs, ["common/units.py"],
                         f"归一化被实现了不止一处：{defs}")
