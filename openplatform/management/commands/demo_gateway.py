"""Provision explicitly labelled demo machines and a local Modbus collection path."""
import json
import time
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction, close_old_connections
from rest_framework.exceptions import ValidationError

from mdm.models import Machine
from openplatform.models import DataPoint, Device, Gateway, IotSource, ThingModel, ThingProperty
from openplatform.iot_service import enqueue, process_job, validate_source
from openplatform.simulation_devices import validate
from twin.models import TwinPointBinding

PREFIX = 'DEMO-IOT-'


def definitions():
    layout = json.loads((settings.BASE_DIR / 'static/data/factory_layout.json').read_text(encoding='utf-8'))
    result = []
    for index, machine in enumerate(layout['machines'], 1):
        result.append({'code': machine['code'], 'name': '[模拟] ' + machine['name'],
            'category': '模拟机台', 'protocols': ['modbus_tcp'], 'unit_id': index,
            'properties': [
                {'identifier': 'running', 'name': '模拟运行', 'data_type': 'bool', 'value': True, 'mode': 'fixed', 'address': 'coil:0'},
                {'identifier': 'temperature', 'name': '模拟温度', 'data_type': 'float', 'unit': '℃', 'value': 25,
                 'mode': 'sine', 'min': 24, 'max': 26, 'period': 60, 'address': 'holding:0:float32'},
            ]})
    return validate(result)


class Command(BaseCommand):
    help = '创建模拟网关、机台与只读采集源，或仅轮询这批模拟采集源。'

    def add_arguments(self, parser):
        parser.add_argument('--user', required=True, help='有采集管理权限的现有管理员账号')
        parser.add_argument('--config', default='.run/demo-iot.json')
        parser.add_argument('--port', type=int, default=15020)
        parser.add_argument('--poll', action='store_true')
        parser.add_argument('--once', action='store_true')

    def handle(self, *args, **opts):
        user = get_user_model().objects.filter(username=opts['user'], is_staff=True, is_active=True, is_superuser=True).first()
        if not user:
            raise CommandError('请指定有效的现有管理员账号')
        if opts['poll']:
            while True:
                close_old_connections()
                failures = []
                try:
                    sources = list(IotSource.objects.filter(code__startswith=PREFIX, enabled=True).select_related('device__gateway', 'thing_model'))
                    for source in sources:
                        try:
                            job = enqueue(source, user)
                            process_job(job.pk)
                            job.refresh_from_db()
                            if job.status != 'succeeded':
                                raise ValidationError(job.error or '采集任务未完成')
                            if source.device.machine_id and DataPoint.objects.filter(device=source.device, identifier='temperature').exists():
                                binding, created = TwinPointBinding.objects.get_or_create(
                                    machine=source.device.machine,
                                    defaults={'device': source.device, 'point': 'temperature', 'prop': 'value', 'created_by': user, 'updated_by': user})
                                if not created and (binding.device_id != source.device_id or binding.point != 'temperature'):
                                    raise ValidationError('已有不同的点位绑定，未覆盖')
                        except (DatabaseError, ValidationError) as error:
                            self.stderr.write(f'{source.code}: {error}')
                            failures.append(source.code)
                            close_old_connections()
                except DatabaseError as error:
                    self.stderr.write(f'读取模拟采集源失败：{error}')
                    failures.append('数据源')
                if opts['once']:
                    if failures:
                        raise CommandError('模拟采集失败：' + ', '.join(failures))
                    return
                time.sleep(30)
        defs = definitions()
        config = Path(opts['config'])
        if config.exists():
            if json.loads(config.read_text(encoding='utf-8')).get('devices') != defs:
                raise CommandError('模拟器配置文件已存在且内容不同，请使用独立路径')
        else:
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps({'revision': 1, 'devices': defs}, ensure_ascii=False, indent=2), encoding='utf-8')
        layout = json.loads((settings.BASE_DIR / 'static/data/factory_layout.json').read_text(encoding='utf-8'))
        with transaction.atomic():
            gateway, new = Gateway.objects.get_or_create(code='DEMO-GW-LOCAL', defaults={'name': '[模拟] 本机数采网关', 'gateway_type': 'edge', 'protocol': 'modbus_tcp', 'host': '127.0.0.1', 'port': opts['port'], 'remark': '仅用于模拟，非现场网关'})
            if not new and (gateway.name != '[模拟] 本机数采网关' or gateway.host != '127.0.0.1' or gateway.port != opts['port']):
                raise CommandError('模拟网关编码已被其他配置占用')
            model, created = ThingModel.objects.get_or_create(code='DEMO-TM-MACHINE', defaults={'name': '[模拟] 通用机台', 'category': '模拟机台', 'description': '仅用于模拟采集'})
            if created:
                ThingProperty.objects.create(thing_model=model, identifier='running', name='模拟运行', data_type='bool')
                ThingProperty.objects.create(thing_model=model, identifier='temperature', name='模拟温度', data_type='float', unit='℃')
            elif model.name != '[模拟] 通用机台' or set(model.properties.values_list('identifier', 'data_type')) != {('running', 'bool'), ('temperature', 'float')}:
                raise CommandError('模拟物模型编码已被其他配置占用')
            for number, row in enumerate(layout['machines'], 1):
                machine, new = Machine.objects.get_or_create(code=row['code'], defaults={'name': '[模拟] ' + row['name'], 'workshop': row['workshop'], 'remark': '模拟机台，非现场设备'})
                if not new and (machine.name != '[模拟] ' + row['name'] or machine.workshop != row['workshop']):
                    raise CommandError('机台编码已被其他数据占用：' + row['code'])
                code = PREFIX + row['code']
                device, new = Device.objects.get_or_create(code=code, defaults={'name': '[模拟] ' + row['name'], 'thing_model': model, 'machine': machine, 'gateway': gateway, 'address': str(number), 'created_by': user, 'updated_by': user})
                if not new and (device.machine_id != machine.pk or device.gateway_id != gateway.pk or device.thing_model_id != model.pk):
                    raise CommandError('设备编码已被其他配置占用：' + code)
                source, new = IotSource.objects.get_or_create(code=code, defaults={'name': '[模拟] ' + row['name'], 'kind': 'modbus_tcp', 'device': device, 'thing_model': model, 'workshop': row['workshop'], 'config': {'unit_id': number, 'timeout_seconds': 5}, 'mappings': {'running': 'coil:0', 'temperature': 'holding:0:float32'}, 'enabled': True, 'created_by': user, 'updated_by': user})
                if not new and (source.device_id != device.pk or source.kind != 'modbus_tcp' or source.config.get('unit_id') != number):
                    raise CommandError('采集源编码已被其他配置占用：' + code)
                validate_source(source)
        self.stdout.write(self.style.SUCCESS(f'已配置 {len(defs)} 台模拟机台和南向采集源。'))
