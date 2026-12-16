"""`seed_demo` 的可执行性守卫。

为什么需要这一条
----------------
2026-11-26 发现 `seed_demo` 已经跑不起来了，而它是 README「快速开始」的第 4 步 ——
也就是说按文档装环境的人，到这一步必然失败。它能坏掉并且没人发现，原因是
**没有任何测试跑过它**：3195 条测试都在别人的数据上跑，唯独这条"造数据"的命令没人执行。

坏掉的方式也不是一处，是三处叠在一起，每一处都只有真跑才会暴露：

1. `WorkOrder` 上早已删掉的 `machine` / `workshop` 还在传 → 第一次 `get_or_create`
   就抛 `FieldError`（模型改了，种子命令没跟着改）；
2. 机台按全表下标取，可能取到别的车间的机台 → 被派工的跨车间校验拒掉；
3. 机台编码前缀取 `wcode[:2]`，`coating` 与 `composite` 都是 `CO` →
   `get_or_create(code=...)` 让复合车间拿回淋膜车间的机台对象。

所以这里不是"断言种子数据好看"，而是断言**它能跑完，且跑完的结果不违反业务约束**。
这一条跑通了，README 的快速开始就至少走得到数据齐的那一步。
"""
from django.core.management import call_command
from django.test import TestCase

from mes.models import DispatchList, ReportRecord, SchedulingPolicy, WorkOrder
from om.models import SalesOrder


class SeedDemoRunsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        # 种子命令是本测试的被测对象，必须在类级只跑一次（一条 ~10s，方法级会翻倍）
        call_command('seed_demo', verbosity=0)

    def test_seed_creates_scheduling_policies(self):
        """自动排产的内置策略必须随 seed_demo 一起建出来。

        2026-11-26 报障「自动排产功能没了」的根因就是这里：策略表为空时
        overview 的 can_run=false、优化目标下拉空白、预览按钮灰 ——
        功能代码全在，页面看着像被删了。把断言放在 seed_demo 的守卫里，
        下次谁把 call_command 摘掉，这条会立刻变红。
        """
        self.assertGreaterEqual(SchedulingPolicy.objects.count(), 2,
                                'seed_demo 应建出至少 2 条内置排产策略')
        self.assertTrue(SchedulingPolicy.objects.filter(is_default=True).exists(),
                        '必须有一条默认策略，否则不指定策略的调用拿不到确定口径')

    def test_seed_creates_orders_and_work_orders(self):
        """订单与工单都要真的建出来 —— 空库能"跑完"不算跑通。"""
        self.assertGreaterEqual(SalesOrder.objects.count(), 6,
                                'seed_demo 应至少建出 6 张销售订单')
        self.assertGreaterEqual(WorkOrder.objects.count(), 6,
                                'seed_demo 应至少建出 6 张生产工单')

    def test_dispatch_machine_belongs_to_dispatch_workshop(self):
        """派工单上的机台必须与派工单同车间。

        这是跨车间校验（`DispatchList._dispatch_locked`）要守的不变量。
        种子数据曾经按"机台全表第 i 个"取，取到别的车间的机台，命令直接抛
        ValueError 中断；能跑到这里说明取机台的方式是对的。
        """
        bad = [
            f'{d.dispatch_no}: 车间 {d.workshop} / 机台 {d.machine.code}'
            f'（{d.machine.workshop}）'
            for d in DispatchList.objects.select_related('machine')
            if d.machine_id and d.machine.workshop != d.workshop
        ]
        self.assertEqual(bad, [], '派工单的机台与车间不一致：\n' + '\n'.join(bad))

    def test_machine_code_prefix_is_unique_per_workshop(self):
        """同一车间码前缀不能跨车间复用，否则 get_or_create 会静默换对象。

        判据：按机台编码前缀分组，每组只能对应一个车间。
        `coating` / `composite` 以前都是 `MC-CO`，两个车间共用同一批机台 ——
        `get_or_create(code=...)` 命中已存在的行，后者拿到的是前者的对象，
        全程不报错，只有后续校验才会以"机台不属于该车间"的形式炸出来。
        """
        from mdm.models import Machine

        by_prefix = {}
        for m in Machine.objects.all():
            prefix = m.code.rsplit('-', 1)[0]
            by_prefix.setdefault(prefix, set()).add(m.workshop)
        shared = {p: sorted(ws) for p, ws in by_prefix.items() if len(ws) > 1}
        self.assertEqual(shared, {}, f'机台编码前缀被多个车间共用：{shared}')

    def test_report_operator_uses_demo_naming(self):
        """报工人一律写成「演示员工 NN」，不许出现像真人的姓名。

        理由不是美观：演示数据会出现在公开仓库的截图里，读者无法判断
        一个常见中文姓名是虚构还是真员工。约定成句式，"随手编个名字"
        这件事就不可能发生 —— 这比维护一张姓名黑名单可靠。
        """
        bad = [
            f'{r.work_order.wo_no} 第 {r.seq} 次报工: {r.operator}'
            for r in ReportRecord.objects.select_related('work_order')
            if r.operator and not r.operator.startswith('演示员工')
        ]
        self.assertEqual(bad, [], '报工人未使用演示命名：\n' + '\n'.join(bad))

    def test_demo_routes_are_nonwoven_and_bound_to_operation(self):
        """7 条 demo 路线必须是无纺布袋工艺，且每道工序都挂上 Operation。

        2026-12-16 用户拍板「方案 A 根治」：demo 路线原来是塑料薄膜袋
        （吹膜/柔印/热切…），与 Operation 主数据（制布/分切/凹印/淋膜/制袋/
        质检入库）对不上，31 道工序 operation 全空、toc.flow 只能按车间降级。
        `seed_demo` 是这些路线的来源 —— 它退回去，全新库就还是塑料薄膜袋。
        """
        from mdm.models import Operation, ProcessRoute, ProcessStep

        codes = ["PR-P-BQ-003", "PR-P-BX-002", "PR-P-DD-005", "PR-P-LJ-006",
                 "PR-P-LT-001", "PR-P-RH-004", "PR-P-ZF-007"]
        routes = ProcessRoute.objects.filter(code__in=codes)
        self.assertEqual(routes.count(), 7)
        steps = ProcessStep.objects.filter(route__in=routes)
        self.assertEqual(steps.count(), 32)
        self.assertFalse(steps.filter(operation=None).exists(),
                         '有工序没挂 Operation：'
                         + str(list(steps.filter(operation=None)
                                    .values_list('route__code', 'seq', 'name'))))
        legal = {'FABRIC', 'SPLIT', 'PRINT', 'COATING', 'BAG', 'QC'}
        used = set(steps.values_list('operation__code', flat=True))
        self.assertTrue(used <= legal, f'出现非法 Operation 码：{used - legal}')
        allowed_names = set(Operation.objects.filter(code__in=legal)
                            .values_list('name', flat=True))
        bad_names = set(steps.values_list('name', flat=True)) - allowed_names
        self.assertEqual(bad_names, set(), f'仍有旧 demo 工序名：{bad_names}')
        # 机组名同样不得再是塑料薄膜袋机组（吹膜/柔印/复合/印刷…）
        banned_wc = ('吹膜', '柔印', '复合', '塑料', '印刷')
        for st in steps.select_related('work_center', 'operation'):
            if st.work_center is None:
                continue
            wname = st.work_center.name
            for bad in banned_wc:
                self.assertNotIn(bad, wname, f'{st.route.code}#{st.seq} 机组「{wname}」含「{bad}」')
            if st.operation.code == 'QC':
                self.assertIn(wname, {'包装台', '卷筒包装台'})
            else:
                self.assertTrue(wname.startswith(st.operation.name),
                                f'{st.route.code}#{st.seq} {st.name} 挂的机组叫「{wname}」')
