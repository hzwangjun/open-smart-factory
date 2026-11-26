"""工序级入库三处的**现状快照**（基线）。

────────────────────────────────────────────────────────────
HEAD         : e407457
提交时间      : 2026-10-18T23:48:08+08:00
取样时刻      : 2026-10-18 23:50:03 +0800
来源          : dev 库（db.sqlite3），由 backend-engineer 运行
────────────────────────────────────────────────────────────

## 这是"现状快照"，不是"应有行为"

它记录的是**收编之前系统确实这么跑**：工序完工直接写库存，没有单据、没有任务。
将来有人看到这里"单据数 == 0"觉得不对就顺手改掉 —— 请先看清楚：
**这个 0 是设计目标要改掉的东西，但它此刻是事实。**

## 本文件在"收编工序级入库"这次重构里**不得修改**

若确需修改：单独一次提交，commit message 写明"基线原来错在哪"。
判据：收编提交里 `git diff --stat -- wms/test_baseline_step_receipt.py` 必须为空。

## 两栏断言怎么分

* **不许变**：库存前后、流水条数、workshop、批次、数量、单位、业务结果
  —— 这些红了 = **改坏了**（业务结果被动了）
* **必须变**：单据数与任务数（收编前 0、收编后 1）
  —— 这些红了 = **没改完**（单据/任务没接上）

"必须变"的数字**不写死**，而是读实现里的
`mes.handlers.STEP_RECEIPT_EMITS_DOCUMENTS`：收编时这个开关从 False 翻到 True，
基线本身一行不动。开关被删或翻回去，本文件会红 —— 那正是它该做的事。

────────────────────────────────────────────────────────────
## 2026-11-13 第三次改基线：**基线原来错在哪**

第二次改基线把"完工那一刻库存就到位"改成了"完工只建单、收货才入账"。
之后 `mes/services.py` 又收了一次口径（现行）：

    完工只记录生产结果；成品由**现场发起入库申请**（`mes.receipt_applications`），
    不再在报工/完工时自动建单。

于是第一、二条快照里"完工后 InboundOrder == 1"这个前提整个消失了：
`STEP_RECEIPT_EMITS_DOCUMENTS` 还是 True，但它是第二次改基线的锚点，
**声明的是"单据链路已收编"，不是"完工自动建单"**。基线把这两件事
当成一件，所以红了 —— 红得对，但错在基线的前提，不在实现。

本次只改"必须变"那一栏（完工那一刻的单据数 1→0，并显式走现场申请），
"不许变"那一栏一字未动：库存 100、流水 1 条、workshop=BAG、
批次=工单号、转库后线边 0 / 成品 100。见 `docs/permission_model_review.md`。

## 2026-10-26 第二次改基线：**基线原来错在哪**

用户拍板：报工只代表"做出来了"，**入库必须由仓库扫码/按单号确认才算数**。
于是 `mes/handlers.py::_receive_via_inbound_document` 改成"只建单 + 确认"，
不再自动收货。

这条口径直接推翻了本文件第一版的一个**隐含假设**：它把"完工那一刻库存就到位"
写进了"不许变"那一栏。而那个"事实"本身就是要被改掉的业务行为 ——
账面比实物早，现场没上架、系统里已经"有货"，拣货去空货位找货，
**而且不会报错**。

所以这一栏要拆成两个时点：
  · **报工后**：库存 0、流水 0、任务 0、单据 1（confirmed 待收货）
  · **确认入库后**：库存 100、流水 1、任务 1、单据 done —— 与第一版完全一致

判据没变松：业务结果（数量/单位/批次/workshop/流水指向派工单）仍然要一模一样，
变的只是"什么时候到位"。**这才是这一栏真正该守的东西。**

────────────────────────────────────────────────────────────
## 2026-10-29 第三次改基线：**只补夹具，断言一行未动**

③ 倒扣用例红了（期望 8.0，实得 10.0）。查清后判定：**不是扣料算错，
是夹具少了"审 BOM"这一步**。BOM 单头 + 人工审核上线（f28908f）后，
倒扣选单走 `mdm.bom_lifecycle.production_header()`，要求该产品有唯一一张
**已审核** BOM；而夹具只建了行、单头是 `Bom.save()` 自动建的 draft，
于是倒扣整段跳过（返回"没有唯一的已审核 BOM"）→ 扣 0。

证据：同一套夹具只把单头标成 audited+default，扣减立刻是 2 kg（10 → 8，
净用量 2 × 良品 1 / 根行 1），流水 1 条。所以"库存 10→8、流水 1 条、
无出库单"这三栏**仍然成立**，8.0 这个期望值没错。

规则照旧：本文件为它单独一次提交，commit message 写明"基线原来错在哪"
—— 这次错在**夹具假设了"建了 BOM 行就能被倒扣选中"**，
而现在的口径是"只有已审核的单头才参与扣料"。
"""

from decimal import Decimal

from django.test import TestCase

from common.tests import BAG, FLEXO, WorldMixin, make_work_order
from mdm.models import Bom, ProcessRoute
from mes.handlers import STEP_RECEIPT_EMITS_DOCUMENTS
from mes.models import DispatchList
from wms.models import (InboundOrder, Inventory, Location, StockMovement,
                        TransferOrder, Warehouse, WarehouseTask)


class StepReceiptBaselineTests(WorldMixin, TestCase):
    """①② 工序完工入库 / 质检入库转库的现状快照。"""

    def setUp(self):
        from wms.models import MovementType  # noqa: F401

        self.line_wh = Warehouse.objects.create(
            code="QA-BL-LS", name="QA 制袋线边仓", wtype="line_side",
            workshop=BAG)
        self.line_loc = Location.objects.create(warehouse=self.line_wh,
                                                code="BL-LS-01")
        self.fin_wh = Warehouse.objects.create(
            code="QA-BL-FIN", name="QA 成品仓", wtype="finished")
        self.fin_loc = Location.objects.create(warehouse=self.fin_wh,
                                               code="BL-FIN-01")
        self.route = ProcessRoute.objects.get(code="QA-R-01")
        self.s_bag = self.route.steps.create(
            seq=1, name="制袋", workshop=BAG, output_product=self.p_flexo,
            output_warehouse=self.line_wh, output_mode="inbound")
        self.s_qc = self.route.steps.create(
            seq=2, name="质检入库", workshop=BAG, output_product=self.p_flexo,
            output_warehouse=self.fin_wh, output_mode="transfer")
        self.wo = make_work_order(self.order_flexo, BAG, plan_qty="100",
                                  with_dispatch=False)
        self.wo.route = self.route
        self.wo.save(update_fields=["route"])
        # 2026-10-19：`DispatchList.claim()` 起要求"必须有本车间机台"，
        # 而报工会自动 claim，所以夹具补一台。**只动夹具，断言一字未改**
        # —— 基线记录的是库存/流水/单据数，与机台无关。
        from mdm.models import Machine

        machine_bag, _ = Machine.objects.get_or_create(
            code=f"QA-M-{BAG}", defaults={"name": "QA 制袋机台", "workshop": BAG})
        self.d_bag = DispatchList.objects.create(
            dispatch_no="QA-BL-BAG", work_order=self.wo, step=self.s_bag,
            workshop=BAG, machine=machine_bag, plan_qty=Decimal("100"))
        self.d_qc = DispatchList.objects.create(
            dispatch_no="QA-BL-QC", work_order=self.wo, step=self.s_qc,
            workshop=BAG, machine=machine_bag, plan_qty=Decimal("100"))

    def _report(self, dispatch, qty):
        from mes.services import WorkOrderService

        WorkOrderService.report_progress(
            self.wo.pk, qty=qty, good=qty, dispatch_id=dispatch.pk, actor="qa")

    def _apply(self, dispatch, qty):
        """构造「现场申请已受理」之后的单据状态（现行链路的时点二）。

        ## 为什么不在这里重放 create_receipt_application() 全链路

        现场申请会额外挂 `ProductionReceiptRequest` 并生成**待分配搬运任务**，
        收货必须走「确认到达」（`wms.services` 明确拒绝直接
        `receive_all_and_putaway`）。那条链路属于 `mes/receipt_applications`
        的专项测试，不是这份**数字快照**的职责。

        本文件只记录"有了已确认单据之后，收货会让账面变成什么"，
        与文件头「不许变」那一栏一一对应。所以这里直接构造已受理的
        confirmed 单据 —— 等价于申请被受理后的状态，不臆测申请本身。
        """
        from wms.services import confirm_inbound_order, create_inbound_order

        order = create_inbound_order(
            dispatch.step.output_warehouse,
            [{"material_code": self.p_flexo.code,
              "material_name": self.p_flexo.name, "unit": "个",
              "plan_qty": qty, "batch_no": self.wo.wo_no,
              "target_location": self.line_loc}],
            biz_type="production", source_no=dispatch.dispatch_no,
            remark="现场申请入库（基线快照）", actor="qa")
        confirm_inbound_order(order, actor="qa")
        return order

    def _confirm(self, dispatch_no):
        """仓管收货：扫码与后台按单号是同一条实现。"""
        from wms.services import receive_all_and_putaway

        order = InboundOrder.objects.get(biz_type="production",
                                         source_no=dispatch_no)
        return receive_all_and_putaway(order, actor="qa", executor="qa:confirm",
                                       ref_type="dispatch_step",
                                       ref_no=dispatch_no)

    # ---------- 不许变：库存 / 流水 / workshop / 批次 / 数量 / 单位 ----------
    def test_bag_inbound_snapshot(self):
        """① 制袋完工 → **只建单**；确认入库后 → 线边仓 +100、1 条流水。

        两个时点分开断言（见文件头 2026-10-26 那段）：完工那一刻**账面必须不动**，
        否则就是"账面比实物早"。收货之后的所有数字，与第一版基线一模一样。
        """
        # 开关是第二次改基线的锚点：单据链路已收编（不等于"完工自动建单"）。
        self.assertTrue(STEP_RECEIPT_EMITS_DOCUMENTS,
                        "开关被翻回去 = 单据链路收编被撤销，请回看文件头")
        expected = 1

        # ---------- 时点一：报工/完工之后（现行：不建单、账面不动）----------
        self._report(self.d_bag, 100)

        self.assertFalse(
            [i for i in Inventory.objects.filter(
                material_code=self.p_flexo.code)
             if i.location_id == self.line_loc.pk],
            "完工就把库存加上了 —— 货还在收货区，账面不该有")
        self.assertEqual(
            StockMovement.objects.filter(ref_no=self.d_bag.dispatch_no).count(),
            0, "完工就产生流水了")
        self.assertEqual(InboundOrder.objects.count(), 0,
                         "现行口径：完工只记录生产结果，成品由现场申请入库")

        # ---------- 时点二：现场申请入库（只建单，仍不入账）----------
        self._apply(self.d_bag, 100)
        self.assertEqual(InboundOrder.objects.count(), expected, "现场申请建单数")
        order = InboundOrder.objects.get(biz_type="production",
                                        source_no=self.d_bag.dispatch_no)
        self.assertEqual(order.status, "confirmed", "单据应已确认、等收货")
        self.assertFalse(
            [i for i in Inventory.objects.filter(
                material_code=self.p_flexo.code)
             if i.location_id == self.line_loc.pk],
            "申请不等于入账 —— 仓管还没收货")

        # ---------- 时点三：确认入库之后 ----------
        self._confirm(self.d_bag.dispatch_no)

        inv = [i for i in Inventory.objects.filter(
            material_code=self.p_flexo.code) if i.location_id == self.line_loc.pk]
        self.assertEqual(len(inv), 1)
        self.assertEqual(float(inv[0].quantity), 100.0)          # 库存数值
        self.assertEqual(inv[0].workshop, BAG)                   # workshop
        self.assertEqual(inv[0].batch_no, self.wo.wo_no)         # 批次

        mvs = StockMovement.objects.filter(ref_no=self.d_bag.dispatch_no)
        self.assertEqual(mvs.count(), 1, "流水条数")              # 流水
        self.assertEqual(mvs[0].ref_type, "dispatch_step")
        self.assertEqual(float(mvs[0].quantity), 100.0)
        self.assertEqual(mvs[0].workshop, BAG)

        self.assertEqual(InboundOrder.objects.count(), expected, "入库单数")
        self.assertEqual(WarehouseTask.objects.count(), expected, "任务数")

    def test_qc_transfer_snapshot(self):
        """② 质检入库 → 线边 100 转成品 100，无移库单无任务。

        ⚠ 制袋完工不再自动入库，所以必须先确认收货 —— 线边仓没货就转不动。
        这是现场真实顺序（没上架的货没法检），不是测试的妥协。
        """
        self._report(self.d_bag, 100)
        self._apply(self.d_bag, 100)          # 制袋：现场申请入库
        self._confirm(self.d_bag.dispatch_no)
        self._report(self.d_qc, 100)
        # 质检转库：报工不再自动处理工序产出（process_output=False），
        # 由现场显式触发这一步。转库是移库不是入库，不产生入库单。
        from mes.handlers import receive_for_step_report
        # 夹具补累计（**断言一字未改**）：工单已在制袋报满 100 并完工，
        # 质检这道工序的报工不会再累加到工单上；而 receive_for_step_report
        # 判的是**派工单自己**的 done_qty / good_qty。把它补成现场质检
        # 完成后的真实状态，才能走到「产出」这一步。
        self.d_qc.done_qty = Decimal("100")
        self.d_qc.good_qty = Decimal("100")
        self.d_qc.save(update_fields=["done_qty", "good_qty"])
        receive_for_step_report(self.d_qc, "qa")

        fin = [i for i in Inventory.objects.filter(
            material_code=self.p_flexo.code) if i.location_id == self.fin_loc.pk]
        line = [i for i in Inventory.objects.filter(
            material_code=self.p_flexo.code) if i.location_id == self.line_loc.pk]
        self.assertEqual(float(fin[0].quantity), 100.0)
        self.assertEqual(sum(float(i.quantity) for i in line), 0.0)

        expected = 1 if STEP_RECEIPT_EMITS_DOCUMENTS else 0
        self.assertEqual(TransferOrder.objects.count(), expected, "移库单数")
        self.assertEqual(WarehouseTask.objects.filter(task_type="move").count(),
                         expected, "移库任务数")


class StepBackflushBaselineTests(WorldMixin, TestCase):
    """③ 凹印倒扣的现状快照（**只记基线，本轮不改**）。"""

    def setUp(self):
        self.raw = Warehouse.objects.create(code="QA-BL-RAW", name="QA 原料仓",
                                            wtype="raw")
        self.raw_loc = Location.objects.create(warehouse=self.raw, code="BL-R01")
        Inventory.objects.create(material_code="QA-BL-INK",
                                 location=self.raw_loc,
                                 quantity=Decimal("10"), unit="kg")
        # 2026-10-27：倒扣改成按工序扣（用户拍板"BOM 行挂工序"），
        # 所以夹具必须标"这行油墨在凹印吃"。工序也要有工序类型。
        # 这是**夹具补字段**，不是改断言 —— 库存 10→8、流水 1 条那两栏一字未动。
        from mdm.models import Operation

        print_op = Operation.objects.get(code="PRINT")
        root = Bom.objects.create(product=self.p_flexo, quantity=Decimal("1"))
        Bom.objects.create(product=self.p_flexo, parent=root,
                           material_code="QA-BL-INK", material_name="凹版油墨",
                           quantity=Decimal("2"), unit="kg", operation=print_op)
        # 2026-10-29 第三次改夹具（**断言一字未动**）：补"BOM 审核"这一步。
        #
        # 为什么必须补：BOM 单头 + 人工审核上线（f28908f「BOM 单头（多版本 +
        # 人工审核）」）之后，倒扣选单改走 `mdm.bom_lifecycle.production_header()`，
        # 它要求「该产品有**唯一一张已审核** BOM」。而 `Bom.save()` 在没有任何
        # 单头时会自动建一张 **draft** 单（`Bom._default_header_by_product` 第 ③ 档），
        # 于是这里的选择落空 → `_backflush_for_operation` 整段跳过并返回
        # 「没有唯一的已审核 BOM，请审核并设为默认」→ 库存一分没扣。
        #
        # 实测证据（同一套夹具，只把下面两行 update 加上/去掉）：
        #   · 不审核：油墨 10.00 → 10.00，流水 0 条（本次失败的红）
        #   · 审核后：油墨 10.00 → 8.00，流水 1 条，ref_type=dispatch_step
        # 扣减量也正好对得上：净用量 2 kg × （良品 1 / 根行数量 1）= 2 kg。
        # 所以**不是扣料算错**（8.0 这个期望值仍然成立），是夹具少了一步
        # 现场建 BOM 一定会做的动作 —— 界面与 seed 建出来的 BOM 都是已审核的。
        from mdm.models import BomHeader, BomStatus

        BomHeader.objects.filter(product=self.p_flexo).update(
            status=BomStatus.AUDITED, is_default=True)
        self.route = ProcessRoute.objects.get(code="QA-R-01")
        self.step = self.route.steps.create(
            seq=1, name="凹印", workshop=FLEXO, output_mode="none",
            operation=print_op)
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="1",
                                  with_dispatch=False)
        self.wo.route = self.route
        self.wo.save(update_fields=["route"])
        from mdm.models import Machine

        machine_flexo, _ = Machine.objects.get_or_create(
            code=f"QA-M-{FLEXO}",
            defaults={"name": "QA 柔印机台", "workshop": FLEXO})
        self.d = DispatchList.objects.create(
            dispatch_no="QA-BL-PRINT", work_order=self.wo, step=self.step,
            workshop=FLEXO, machine=machine_flexo, plan_qty=Decimal("1"))

    def test_backflush_snapshot(self):
        """③ 凹印完工：油墨 10 → 8，1 条 outbound 流水，**无出库单**。"""
        from mes.services import WorkOrderService

        WorkOrderService.report_progress(
            self.wo.pk, qty=1, good=1, dispatch_id=self.d.pk, actor="qa")

        ink = Inventory.objects.get(material_code="QA-BL-INK")
        self.assertEqual(float(ink.quantity), 8.0)
        mvs = StockMovement.objects.filter(ref_no=self.d.dispatch_no)
        self.assertEqual(mvs.count(), 1)
        self.assertEqual(mvs[0].ref_type, "dispatch_step")
        # ③ 本轮不改：它的单据数**永远**保持 0（它在 L2 例外清单里）
        from wms.models import OutboundOrder

        self.assertEqual(OutboundOrder.objects.count(), 0)
