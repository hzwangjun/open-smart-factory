"""生成虚构厂区示例；不会覆盖已有厂区和现场机台。"""
from django.core.management.base import BaseCommand
from django.db import transaction
from mdm.models import Building, BuildingKind, FloorLevel, Machine, SpaceZone, ZoneKind

# 坐标仅供演示，单位毫米，与任何现场布局无关。
BUILDINGS = (
    ('DEMO-PROD', '演示生产楼', BuildingKind.PRODUCTION, 50000, 50000),
    ('DEMO-WH', '演示仓库', BuildingKind.WAREHOUSE, 150000, 50000),
    ('DEMO-ASRS', '演示立库', BuildingKind.ASRS, 100000, 140000),
)
ZONES = {
    'DEMO-PROD': (
        ('fabric', '演示制布', ZoneKind.MACHINE, 'fabric'),
        ('print', '演示印刷', ZoneKind.MACHINE, 'print'),
        ('coating', '演示淋膜', ZoneKind.MACHINE, 'coating'),
        ('bag', '演示制袋', ZoneKind.MACHINE, 'bag'),
        ('flexo', '演示柔印', ZoneKind.MACHINE, 'flexo'),
        ('blown', '演示吹膜', ZoneKind.MACHINE, 'blown'),
        ('composite', '演示复合', ZoneKind.MACHINE, 'composite'),
    ),
    'DEMO-WH': (('storage', '演示仓储区', ZoneKind.STORAGE, ''),),
    'DEMO-ASRS': (('asrs', '演示立库区', ZoneKind.ASRS, ''),),
}


class Command(BaseCommand):
    help = '创建虚构的演示厂区；仅关联尚未归属的演示机台。'

    @transaction.atomic
    def handle(self, *args, **options):
        made = 0
        for code, name, kind, cx, cy in BUILDINGS:
            building, created = Building.objects.get_or_create(
                code=code, defaults={'name': name, 'kind': kind, 'batch': '演示',
                                     'floor_count': 1, 'cx': cx, 'cy': cy,
                                     'width': 80000, 'depth': 60000})
            if not created and (building.name != name or building.batch != '演示'):
                from django.core.management.base import CommandError
                raise CommandError(f'演示楼栋编码 {code} 已被其他资料使用')
            floor, _ = FloorLevel.objects.get_or_create(building=building, level=0,
                                                         defaults={'name': '1F', 'height': 8000})
            for index, (zone_code, zone_name, zone_kind, workshop) in enumerate(ZONES[code]):
                zone, _ = SpaceZone.objects.get_or_create(
                    floor=floor, code=zone_code,
                    defaults={'name': zone_name, 'kind': zone_kind, 'workshop': workshop,
                              'ox': (index % 4) * 20000, 'oy': (index // 4) * 30000,
                              'w': 18000, 'h': 28000})
                if workshop:
                    made += Machine.objects.filter(code__startswith='DEMO-', workshop=workshop,
                                                   space_zone__isnull=True).update(space_zone=zone)
        self.stdout.write(self.style.SUCCESS(f'演示楼栋 {len(BUILDINGS)} 栋；本次关联演示机台 {made} 台。'))
