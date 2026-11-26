"""Local bag-machine test bench built on independent open-source protocol servers."""
import asyncio
import json
import math
import struct
import threading
from datetime import datetime,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path


class Simulator:
    def __init__(self,*,host='127.0.0.1',http_port=8930,modbus_port=15020,opc_port=14840,mqtt_port=11883,devices=1,config_path='.run/iot-simulator.json'):
        import ipaddress
        if not ipaddress.ip_address(host).is_loopback:raise ValueError('调试模拟器仅允许绑定本机回环IP')
        self.host=host;self.http_port=http_port;self.modbus_port=modbus_port;self.opc_port=opc_port;self.mqtt_port=mqtt_port
        from .simulation_devices import DeviceStore,bag_definition
        self.store=DeviceStore(config_path);self.http=None
        if devices>1 and not self.store.path.exists():
            definitions=[]
            for n in range(devices):
                d=bag_definition();d.update(code=f'SIM-BAG-{n+1:03d}',name=f'模拟制袋机 {n+1}',unit_id=n+1,topic=f'mes/simulator/SIM-BAG-{n+1:03d}');definitions.append(d)
            self.store.update({'action':'import','revision':0,'devices':definitions})

    @property
    def machines(self):
        with self.store.lock:return list(self.store.machines)

    def start_http(self):
        simulator=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def send_json(self,value,status=200):
                raw=json.dumps(value,ensure_ascii=False,allow_nan=False).encode();self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            def do_GET(self):
                if self.path=='/':
                    raw=(Path(__file__).parent/'simulator_console.html').read_bytes();self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
                elif self.path=='/api/devices':self.send_json({'simulation':True,'items':[m.row() for m in simulator.machines if 'api' in m.definition['protocols']]})
                elif self.path=='/api/definitions':self.send_json(simulator.store.payload())
                elif self.path=='/simulator_ui.js':
                    raw=(Path(__file__).parent/'simulator_ui.js').read_bytes();self.send_response(200);self.send_header('Content-Type','text/javascript; charset=utf-8');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
                elif self.path=='/api/config':self.send_json({'host':simulator.host,'modbus_port':simulator.modbus_port,'opc_port':simulator.opc_port,'mqtt_port':simulator.mqtt_port,'http_port':simulator.http_port})
                else:self.send_json({'error':'not found'},404)
            def do_POST(self):
                origin=self.headers.get('Origin')
                if origin and origin!=f'http://{simulator.host}:{simulator.http_port}':self.send_json({'error':'仅允许本机控制台操作'},403);return
                if self.path not in ('/api/control','/api/definitions') or not self.headers.get('Content-Type','').startswith('application/json'):self.send_json({'error':'unsupported'},400);return
                try:
                    length=int(self.headers.get('Content-Length','0'))
                    if not 0<length<=(2*1024*1024 if self.path=='/api/definitions' else 4096):raise ValueError()
                    data=json.loads(self.rfile.read(length))
                    if self.path=='/api/definitions':self.send_json(simulator.store.update(data));return
                    machine=next(m for m in simulator.machines if m.code==data.get('code'));machine.control(data);self.send_json(machine.row())
                except (ValueError,StopIteration,AttributeError,TypeError) as error:self.send_json({'error':str(error) or '设备或参数无效'},400)
        self.http=ThreadingHTTPServer((self.host,self.http_port),Handler)
        threading.Thread(target=self.http.serve_forever,daemon=True).start()

    async def run(self,ready=None):
        import logging
        for logger in ('asyncua','amqtt','pymodbus','transitions'):logging.getLogger(logger).setLevel(logging.WARNING)
        from asyncua import Server,ua
        from amqtt.broker import Broker
        from pymodbus.datastore import ModbusSparseDataBlock,ModbusDeviceContext,ModbusServerContext
        from pymodbus.constants import ExcCodes
        from pymodbus.server import ModbusTcpServer
        import paho.mqtt.client as mqtt
        contexts={}
        class Block(ModbusSparseDataBlock):
            def __init__(self,machine):super().__init__({0:0});self.machine=machine;self.bad=False
            def getValues(self,address,count=1):
                if self.machine.offline or self.bad:return ExcCodes.DEVICE_FAILURE
                return super().getValues(address,count)
        context=ModbusServerContext(devices={},single=False)
        opc=Server();await opc.init();opc.set_endpoint(f'opc.tcp://{self.host}:{self.opc_port}/');opc.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        namespace=await opc.register_namespace('urn:mes-demo:device-simulator');opc_nodes={};opc_groups=[];configuration_revision=-1
        async def configure():
            nonlocal configuration_revision
            for unit in list(context.device_ids()):del context[unit]
            for group in opc_groups:await group.delete(recursive=True)
            opc_groups.clear();opc_nodes.clear()
            for m in self.machines:
                if 'modbus_tcp' in m.definition['protocols']:context[m.unit_id]=ModbusDeviceContext(hr=Block(m),ir=Block(m),co=Block(m),di=Block(m))
                if 'opc_ua' not in m.definition['protocols']:continue
                group=await opc.nodes.objects.add_object(namespace,m.code);opc_groups.append(group);opc_nodes[m.code]={}
                for prop in m.definition['properties']:
                    key=prop['identifier'];value=m.values[key]
                    typ=prop['data_type'];variant=ua.VariantType.Boolean if typ=='bool' else ua.VariantType.Int64 if typ=='int' else ua.VariantType.Double if typ=='float' else ua.VariantType.String
                    initial=ua.Variant(float(value) if typ=='float' else value,variant)
                    opc_nodes[m.code][key]=await group.add_variable(ua.NodeId.from_string(prop.get('node_id') or 'ns=2;s='+m.code+'.'+key),key,initial)
            configuration_revision=self.store.revision
        await configure()
        broker=Broker({'listeners':{'default':{'type':'tcp','bind':f'{self.host}:{self.mqtt_port}'}},'sys_interval':0,
            'plugins':{'amqtt.plugins.authentication.AnonymousAuthPlugin':{'allow_anonymous':True}}})
        modbus=None;publisher=None
        try:
            await broker.start();await opc.start();self.start_http()
            modbus=ModbusTcpServer(context,address=(self.host,self.modbus_port));await modbus.serve_forever(background=True)
            publisher=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id='mes-sim-publisher')
            publisher.connect(self.host,self.mqtt_port);publisher.loop_start()
            if ready:ready()
            while True:
                if configuration_revision!=self.store.revision:await configure()
                from .iot_drivers import modbus_address,FORMATS
                from types import SimpleNamespace
                for m in self.machines:
                    m.tick();row=m.row();values=row['values']
                    if 'modbus_tcp' in m.definition['protocols']:
                        for block in context[m.unit_id].store.values():block.bad=False
                    for prop in m.definition['properties']:
                        key=prop['identifier'];value=values[key]
                        if 'modbus_tcp' in m.definition['protocols'] and prop.get('address'):
                            func,offset,count,fmt=modbus_address(prop['address'],SimpleNamespace(data_type=prop['data_type']))
                            try:
                                if func<3:registers=[bool(value)]
                                else:
                                    raw=struct.pack('>'+FORMATS[fmt][0],float(value) if fmt=='float32' else int(value))
                                    order=prop.get('byte_order','ABCD')
                                    if len(raw)==4:raw=bytes(raw[i] for i in {'ABCD':(0,1,2,3),'CDAB':(2,3,0,1),'BADC':(1,0,3,2),'DCBA':(3,2,1,0)}[order])
                                    elif order in ('BADC','DCBA'):raw=raw[::-1]
                                    registers=list(struct.unpack('>'+'H'*count,raw))
                                context[m.unit_id].setValues(func,offset,registers)
                            except (ValueError,OverflowError,struct.error):context[m.unit_id].store[context[m.unit_id].decode(func)].bad=True
                        if key in opc_nodes.get(m.code,{}):
                            typ=prop['data_type'];variant=ua.VariantType.Boolean if typ=='bool' else ua.VariantType.Int64 if typ=='int' else ua.VariantType.Double if typ=='float' else ua.VariantType.String
                            numeric=float(value) if typ=='float' else value
                            datum=ua.DataValue(ua.Variant(numeric,variant),SourceTimestamp=datetime.fromisoformat(row['collected_at']),StatusCode=ua.StatusCode(ua.StatusCodes.BadCommunicationError if m.offline else ua.StatusCodes.Good))
                            await opc_nodes[m.code][key].write_value(datum)
                    if not m.offline and 'mqtt' in m.definition['protocols']:publisher.publish(m.definition['topic'],json.dumps(row),qos=1,retain=False)
                await asyncio.sleep(1)
        finally:
            if self.http:self.http.shutdown();self.http.server_close()
            if publisher:publisher.disconnect();publisher.loop_stop()
            if modbus:await modbus.shutdown()
            await opc.stop();await broker.shutdown()
