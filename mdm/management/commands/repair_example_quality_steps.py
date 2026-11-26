"""Correct the five DEMO1 examples introduced by seed_manufacturing_examples."""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from mdm.models import Bom, BomHeader, Operation, ProcessRoute
from mes.models import DispatchList, WorkOrder
from .seed_manufacturing_examples import FINISHED, SEMI


class Command(BaseCommand):
    help = '修正示意工艺中混入的质检工序；不修改已有业务工艺或历史记录'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')

    def _protection_reason(self, route, header):
        """这条示例是否已进入"不能自动改"的状态；返回原因，未保护返回空串。

        为什么单独抽一个方法：判据有 6 条，散在循环里既读不清也容易漏。
        """
        if route.is_active:
            return '工艺路线已启用'
        if route.layout is not None:
            return '工艺路线已有画布布局'
        if WorkOrder.objects.filter(route=route).exists():
            return '已被工单引用'
        if DispatchList.objects.filter(step__route=route).exists():
            return '已被派工单引用'
        if header.status != 'draft':
            return f'BOM 状态为 {header.status}（非草稿）'
        if header.production_orders.exists():
            return 'BOM 已被生产订单引用'
        return ''

    @transaction.atomic
    def handle(self, *args, **opts):
        pack, _ = Operation.objects.get_or_create(
            code='PACK',
            defaults={'name': '包装', 'sort': 45,
                      'remark': '生产包装工序；质检与入库由独立模块处理'},
        )
        fixed, skipped = 0, []

        for code in [*SEMI, *FINISHED]:
            try:
                route = ProcessRoute.objects.get(code='EXAMPLE-' + code)
                header = BomHeader.objects.get(code='EXAMPLE-' + code)
            except (ProcessRoute.DoesNotExist, BomHeader.DoesNotExist):
                skipped.append(f'{code}（示例不存在，可能未 seed）')
                continue

            qc_steps = list(route.steps.filter(operation__code='QC'))
            qc_bom_count = 0
            if code not in SEMI:
                qc_bom_count = Bom.objects.filter(
                    header=header,
                    material_code__in=['M-CTN-001', 'M-STRAP-001'],
                    operation__code='QC',
                ).count()

            # ── 关键修正（2026-11-17）：先判"要不要修"，再判"能不能修" ──
            # 原脚本顺序相反：先检查 6 条保护判据，命中就抛 CommandError。
            # 结果 BU70 的示意路线被人加过画布布局（layout 非空），但 QC 残留
            # 早已为 0 —— "没活可干"却报红退出 1，让人以为数据坏了。
            # 现在：没有 QC 残留就直接跳过，无论它是否被保护。
            if not qc_steps and not qc_bom_count:
                skipped.append(f'{code}（无需修复）')
                continue

            # 只有"确实要修"时，保护判据才有意义：不允许自动改被使用过的示例。
            reason = self._protection_reason(route, header)
            if reason:
                raise CommandError(f'{code} 需要修复但已被修改或使用（{reason}），停止自动修复')

            if code in SEMI:
                for step in qc_steps:
                    if step.frozen_work_orders.exists() or step.dispatches.exists():
                        raise CommandError(f'{code} 的工序已被引用')
                    step.delete()
            else:
                route.steps.filter(operation__code='QC').update(
                    name='包装', operation=pack, qc_required=False)
                Bom.objects.filter(
                    header=header,
                    material_code__in=['M-CTN-001', 'M-STRAP-001'],
                    operation__code='QC',
                ).update(operation=pack)
            fixed += 1

        verb = '已修正' if opts['apply'] else '预览：将修正'
        self.stdout.write(f'{verb} {fixed} 条示意路线及包装物料')
        if skipped:
            self.stdout.write('跳过：' + '、'.join(skipped))
        if not opts['apply']:
            transaction.set_rollback(True)
