"""Add clearly marked, non-operative examples; never rewrite existing data."""
from decimal import Decimal
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from mdm.models import Bom, BomHeader, Operation, ProcessRoute, ProcessStep, Product

NOTE = '【示意】仅供演示；尺寸、配方、用量、损耗和工艺需现场确认'
SEMI = {
    # 2026-11-18：spec 只放规格本身。"颜色及幅宽待确认"是开发备注，
    # 直接显示在物料信息页的规格列会让用户以为数据坏了；该信息已在 remark
    # 的【示意】声明里覆盖，不必重复。
    'EXAMPLE-BU70': ('示意无纺布 70g/㎡', '70g/㎡'),
    'EXAMPLE-BU90': ('示意无纺布 90g/㎡', '90g/㎡'),
}
FINISHED = {
    # 每万个：双面矩形面积 × 克重；不含侧褶、封边和提手，损耗另计。
    'P-BX-101': ('S-BU-102', '131.040'),
    'P-BX-102': ('EXAMPLE-BU70', '210.000'),
    'P-BX-103': ('EXAMPLE-BU90', '299.520'),
}

class Command(BaseCommand):
    help = '补充独立的未审核 BOM 和停用工艺示例，不覆盖现有业务数据'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')

    @transaction.atomic
    def handle(self, *args, **options):
        required = ['M-PP-01', 'M-MB-01', 'M-INK-01', 'M-CTN-001', 'M-STRAP-001', 'S-BU-102', *FINISHED]
        missing = [c for c in required if not Product.objects.filter(code=c).exists()]
        if missing:
            raise CommandError('缺少基础物料：' + ', '.join(missing))
        ops = {o.code: o for o in Operation.objects.filter(code__in=['FABRIC', 'PRINT', 'BAG'])}
        if len(ops) != 3:
            raise CommandError('缺少制布、印刷或制袋工序主数据')
        ops['PACK'], _ = Operation.objects.get_or_create(code='PACK', defaults={'name': '包装', 'sort': 45, 'remark': '生产包装工序；质量检验及入库由相应模块处理'})
        stats = {'material': 0, 'bom': 0, 'route': 0}
        for code, (name, spec) in SEMI.items():
            p, created = Product.objects.get_or_create(code=code, defaults={'name': name, 'product_type': 'semi', 'unit': 'kg', 'spec': spec, 'workshop': 'fabric', 'remark': NOTE})
            if not created and (p.product_type != 'semi' or p.unit != 'kg'):
                raise CommandError(f'{code} 已存在但类型或单位不符')
            stats['material'] += created
            self._bom(p, [('M-PP-01', '970', '2', 'kg', 'FABRIC'), ('M-MB-01', '30', '2', 'kg', 'FABRIC')], ops, stats, base='1000', unit='kg')
            self._route(p, [('制布', 'FABRIC', 'fabric')], ops, stats)
        for code, (semi, quantity) in FINISHED.items():
            p = Product.objects.get(code=code)
            if p.unit != 'wan_piece':
                raise CommandError(f'{code} 单位不是万个，请人工确认')
            self._bom(p, [(semi, quantity, '6', 'kg', 'BAG'), ('M-INK-01', '1', '8', 'kg', 'PRINT'), ('M-CTN-001', '50', '0.5', 'piece', 'PACK'), ('M-STRAP-001', '150', '2', 'meter', 'PACK')], ops, stats, base='1', unit='wan_piece')
            self._route(p, [('印刷', 'PRINT', 'print'), ('制袋', 'BAG', 'bag'), ('包装', 'PACK', 'bag')], ops, stats)
        self.stdout.write(f"{'写入' if options['apply'] else '预览'}：新增物料 {stats['material']}，BOM {stats['bom']}，工艺路线 {stats['route']}；均为待确认示意数据")
        if not options['apply']:
            transaction.set_rollback(True)

    def _bom(self, p, lines, ops, stats, base, unit):
        code = f'EXAMPLE-{p.code}'
        if BomHeader.objects.filter(code=code).exists():
            return
        if BomHeader.objects.filter(product=p, version='DEMO1').exists():
            raise CommandError(f'{p.code} 的 DEMO1 已存在，未覆盖')
        h = BomHeader.objects.create(product=p, code=code, name=f'{p.name}（示意）', version='DEMO1', remark=NOTE)
        root = Bom.objects.create(product=p, header=h, quantity=Decimal(base), unit=unit, is_illustrative=True, remark=NOTE)
        for material, qty, loss, line_unit, op in lines:
            item = Product.objects.get(code=material)
            kwargs = {'material': item} if item.product_type == 'semi' else {'material_code': item.code, 'material_name': item.name}
            Bom.objects.create(product=p, header=h, parent=root, quantity=Decimal(qty), loss_rate=Decimal(loss), unit=line_unit, operation=ops[op], is_illustrative=True, remark=NOTE, **kwargs)
        stats['bom'] += 1

    def _route(self, p, steps, ops, stats):
        code = f'EXAMPLE-{p.code}'
        if ProcessRoute.objects.filter(code=code).exists():
            return
        route = ProcessRoute.objects.create(code=code, product=p, name=f'{p.name}示意工艺', version='DEMO1', is_active=False, category='semi' if p.product_type == 'semi' else 'finished', remark=NOTE)
        for seq, (name, op, workshop) in enumerate(steps, 1):
            ProcessStep.objects.create(route=route, seq=seq, name=name, operation=ops[op], workshop=workshop, remark=NOTE)
        stats['route'] += 1
