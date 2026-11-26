import socketserver
import struct
import threading
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import ThingModel,ThingProperty,Device,IotSource,NorthboundSystem,NorthboundApi,DeviceControlPolicy,DeviceCommand,DataPoint


class ModbusHandler(socketserver.BaseRequestHandler):
    def handle(self):
        def receive(size):
            data=b''
            while len(data)<size:
                part=self.request.recv(size-len(data))
                if not part:raise EOFError()
                data+=part
            return data
        try:
            tx,protocol,length,unit=struct.unpack('>HHHB',receive(7));pdu=receive(length-1);function=pdu[0]
            if function==16:
                address,count,length=struct.unpack('>HHB',pdu[1:6]);self.server.writes+=1
                for index in range(count):self.server.words[address+index]=pdu[6+index*2:8+index*2]
                reply=struct.pack('>BHH',16,address,count)
            elif function==3:
                address,count=struct.unpack('>HH',pdu[1:]);raw=b''.join(self.server.words.get(address+i,b'\0\0') for i in range(count));reply=bytes([3,len(raw)])+raw
            else:reply=bytes([function|128,1])
            self.request.sendall(struct.pack('>HHHB',tx,0,len(reply)+1,unit)+reply)
        except EOFError:pass


class DeviceControlTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser('control-admin',password='test');self.client=APIClient();self.client.force_login(self.user)
        self.model=ThingModel.objects.create(code='CTRL',name='可控制设备');self.property=ThingProperty.objects.create(thing_model=self.model,identifier='speed',name='速度',data_type='float',access='rw',min_value=0,max_value=200,scale=1)
        self.device=Device.objects.create(code='CTRL-DEVICE',name='测试制袋机',thing_model=self.model)
        self.server=socketserver.ThreadingTCPServer(('127.0.0.1',0),ModbusHandler);self.server.words={};self.server.writes=0
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
        self.source=IotSource.objects.create(code='CTRL-SOURCE',name='本机测试PLC',kind='modbus_tcp',device=self.device,thing_model=self.model,enabled=True,config={'host':'127.0.0.1','port':self.server.server_address[1],'unit_id':1,'timeout_seconds':2},mappings={'speed':'holding:0:float32'})
        self.url='/api/v1/open/iot/control/'+self.device.code+'/'

    def enable(self):
        response=self.client.put(self.url,{'enabled':True,'mode':'modbus_tcp','source_id':self.source.pk,'identifiers':['speed']},format='json');self.assertEqual(response.status_code,200,response.data)

    def test_real_modbus_write_readback_ingest_and_replay(self):
        self.enable();payload={'confirmed':True,'request_id':'control-test-001','identifier':'speed','value':42.5}
        response=self.client.post(self.url,payload,format='json');self.assertEqual(response.status_code,200,response.data);self.assertEqual(response.data['status'],'confirmed',response.data);self.assertEqual(response.data['result']['readback'],42.5)
        again=self.client.post(self.url,payload,format='json');self.assertEqual(again.data['id'],response.data['id']);self.assertEqual(self.server.writes,1)
        self.assertEqual(DataPoint.objects.get(device=self.device,identifier='speed').num_value,42.5)
        self.assertEqual(DeviceCommand.objects.get().requested_by,self.user)
        payload['value']=10;self.assertEqual(self.client.post(self.url,payload,format='json').status_code,400);self.assertEqual(self.server.writes,1)

    def test_disabled_readonly_property_range_and_permission_are_enforced(self):
        payload={'confirmed':True,'request_id':'control-test-002','identifier':'speed','value':50}
        self.assertEqual(self.client.post(self.url,payload,format='json').status_code,400)
        self.enable();payload['value']=201;self.assertEqual(self.client.post(self.url,payload,format='json').status_code,400)
        self.property.access='r';self.property.save();self.assertEqual(self.client.post(self.url,payload,format='json').status_code,400)
        reader=get_user_model().objects.create_user('control-reader',password='test');self.client.force_login(reader)
        self.assertIn(self.client.post(self.url,payload,format='json').status_code,(403,404));self.assertEqual(self.server.writes,0)

    def test_api_requires_business_ack_and_never_retries_uncertain_delivery(self):
        system=NorthboundSystem.objects.create(code='CTRL-API',name='测试WCS',base_url='http://127.0.0.1:9999',timeout_seconds=2)
        api=NorthboundApi.objects.create(system=system,code='WRITE',name='写设备值',path='/control',method='POST',direction='out',enabled=True)
        response=self.client.put(self.url,{'enabled':True,'mode':'api','api_id':api.pk,'identifiers':['speed'],'api_ack_path':'accepted','api_ack_value':True},format='json');self.assertEqual(response.status_code,200,response.data)
        payload={'confirmed':True,'request_id':'control-test-003','identifier':'speed','value':50}
        with patch('openplatform.adapters.execute_northbound',return_value={'accepted':False}) as sender:
            response=self.client.post(self.url,payload,format='json');self.assertEqual(response.data['status'],'uncertain');self.client.post(self.url,payload,format='json');self.assertEqual(sender.call_count,1)
        payload['request_id']='control-test-004'
        with patch('openplatform.adapters.execute_northbound',return_value={'accepted':True}):self.assertEqual(self.client.post(self.url,payload,format='json').data['status'],'accepted')


class MqttControlPolicyTests(TestCase):
    """MQTT 控制策略的配置校验（2026-11-12）。

    只测"能不能启用"，不测真发一条：真发要连 broker，CI 里没有。
    而配置校验就是启用的唯一门禁 —— 它漏了，现场会在启用之后才发现
    命令 topic 没填，那时设备已经被系统当成"可下发"了。

    MQTT 与 Modbus 的本质差别也在这组里体现：**没有点位回读**。
    所以 `write_mqtt` 的最终状态最多到 `accepted`，除非策略里配了回执 topic。
    """

    def _policy(self):
        from .device_control import validate_policy
        from rest_framework.exceptions import ValidationError
        return validate_policy, ValidationError

    def setUp(self):
        self.model=ThingModel.objects.create(code='MQ-MODEL',name='MQTT 设备')
        ThingProperty.objects.create(thing_model=self.model,identifier='wcs_task',name='下发任务序号',data_type='int',access='rw')
        self.device=Device.objects.create(code='MQ-DEVICE',name='测试MQTT设备',thing_model=self.model)
        self.source=IotSource.objects.create(code='MQ-SOURCE',name='测试broker',kind='mqtt',device=self.device,enabled=True,config={'host':'127.0.0.1','port':1883},mappings={'wcs_task':'payload.task'})
        self.policy=DeviceControlPolicy.objects.create(device=self.device,enabled=True,mode='mqtt',source=self.source,identifiers=['wcs_task'])

    def test_command_topic_is_required(self):
        validate_policy,_=self._policy()
        with self.assertRaises(Exception):
            validate_policy(self.policy)

    def test_command_topic_enables_policy(self):
        validate_policy,_=self._policy()
        self.source.config={**self.source.config,'command_topic':'mes/dev/cmd'};self.source.save(update_fields=['config'])
        validate_policy(self.policy)   # 不抛即通过

    def test_ack_value_mismatch_is_reported(self):
        """回执字段不匹配时必须报错，不能把"设备说不行"记成成功。

        用桩替掉 paho：这里验的是"比对逻辑"，不是网络。
        """
        from .device_control import write_mqtt
        self.source.config={**self.source.config,'command_topic':'mes/dev/cmd','ack_topic':'mes/dev/ack','ack_path':'accepted','ack_value':True};self.source.save(update_fields=['config'])
        prop=ThingProperty.objects.get(thing_model=self.model,identifier='wcs_task')
        fake=patching_paho({'accepted':False})
        with patch.dict('sys.modules',{'paho':fake,'paho.mqtt':fake.mqtt,'paho.mqtt.client':fake.mqtt.client}):
            with self.assertRaises(Exception):
                write_mqtt(self.policy,prop,7,'wcs-WT-1')


class _FakeMessage:
    def __init__(self,payload):self.payload=payload


class patching_paho:
    """最小 paho 替身：连上就 publish，并立刻回一条带同 request_id 的 ack。

    ⚠ 只在测试里用。真 paho 的行为（QoS、重连、遗嘱）不在这里模拟 ——
    模拟得越像，越容易让人以为"测过网络了"。
    """
    def __init__(self,ack_payload):
        import types,json as _json
        self.mqtt=types.SimpleNamespace(client=types.SimpleNamespace())
        self.ack=_json.dumps({'request_id':'wcs-WT-1',**ack_payload}).encode()
        ack=self.ack
        class Client:
            def __init__(self,*a,**k):pass
            def username_pw_set(self,*a,**k):pass
            def tls_set(self,*a,**k):pass
            def connect(self,*a,**k):self.on_connect(self,None,None,types.SimpleNamespace(is_failure=False),None)
            def subscribe(self,*a,**k):pass
            def publish(self,*a,**k):self.on_message(self,None,_FakeMessage(ack))
            def loop(self,*a,**k):return 0
            def disconnect(self):pass
        Client.CallbackAPIVersion=types.SimpleNamespace(VERSION2=2)
        self.mqtt.client.Client=Client
