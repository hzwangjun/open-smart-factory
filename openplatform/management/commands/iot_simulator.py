import asyncio
from django.core.management.base import BaseCommand,CommandError
from openplatform.simulator import Simulator


class Command(BaseCommand):
    help='独立启动本机模拟制袋机：真实Modbus TCP / OPC UA / MQTT / HTTP API；不写业务数据库'
    def add_arguments(self,parser):
        parser.add_argument('--host',default='127.0.0.1')
        parser.add_argument('--devices',type=int,default=1)
        parser.add_argument('--config-path',default='.run/iot-simulator.json')
        for key,port in [('http',8930),('modbus',15020),('opc',14840),('mqtt',11883)]:parser.add_argument('--'+key+'-port',type=int,default=port)
    def handle(self,*args,**options):
        if not 1<=options['devices']<=20:raise CommandError('模拟设备数量应为1至20')
        kwargs={k:options[k] for k in ('host','devices','http_port','modbus_port','opc_port','mqtt_port','config_path')}
        try:
            simulator=Simulator(**kwargs)
            asyncio.run(simulator.run(ready=lambda:self.stdout.write(self.style.SUCCESS(f"Simulator ready: http://{options['host']}:{options['http_port']}/ (simulation only)"))))
        except KeyboardInterrupt:pass
        except ImportError:raise CommandError('请先安装requirements-simulator.txt')
        except (ValueError,OSError) as error:raise CommandError(str(error))
