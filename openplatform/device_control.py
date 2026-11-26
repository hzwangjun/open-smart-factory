"""Explicit, bounded writes with immutable request IDs and real point readback."""
import copy
import hashlib
import json
import math
import secrets
import socket
import struct
import time
import re
from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import DeviceControlPolicy,DeviceCommand,Device,DataPoint
from .iot_drivers import endpoint,path_value,read_exact,modbus_address,FORMATS,read_modbus,secret
from .telemetry import coerce,ingest
from .http_client import IntegrationError


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,allow_nan=False,default=str).encode()).hexdigest()


#: 命令超过这个秒数还算 running，就当作"进程没回来"（2026-11-12 抽成常量）。
#: 原来是散在 command_row 里的字面量 60，而 `one_running_device_command` 约束
#: 是**数据库层**的 —— 展示层判 uncertain 不会改库，于是那条 running 永远堵着，
#: 这台设备再也派不了新工。所以 execute 也要用它把库里的 stale 洗掉。
COMMAND_TIMEOUT_SECONDS=60


def clear_stale_commands(device):
    """把超时仍为 running 的命令落成 uncertain，解开设备的"一设备一运行中"封锁。

    为什么是 uncertain 而不是 failed：我们只知道"没拿到结果"，
    不知道设备到底动了没。记成 failed 会让运维以为没执行而重发 ——
    重发一条可能已经生效的指令，是这类系统里最典型的重复动作事故。
    """
    cutoff=timezone.now()-timedelta(seconds=COMMAND_TIMEOUT_SECONDS)
    return DeviceCommand.objects.filter(device=device,status='running',created_at__lt=cutoff).update(status='uncertain',finished_at=timezone.now(),result={'message':'执行进程未确认结果，请核对现场；不会自动重试'})


def writable(device):return device.thing_model.leaf_properties().filter(access__in=['w','rw'])


def validate_policy(policy):
    if policy.mode not in ('modbus_tcp','api','mqtt') or type(policy.enabled) is not bool:raise ValidationError('控制通道或启用状态无效')
    allowed={p.identifier:p for p in writable(policy.device)}
    if not isinstance(policy.identifiers,list) or len(policy.identifiers)>20 or any(not isinstance(k,str) or k not in allowed for k in policy.identifiers):raise ValidationError('请选择物模型中允许写入的属性，最多20项')
    if not policy.enabled:return
    if not policy.device.is_active or not policy.device.thing_model.is_active:raise ValidationError('设备或物模型未启用')
    if not policy.identifiers:raise ValidationError('启用控制前至少选择一个可写属性')
    if policy.mode in ('modbus_tcp','mqtt'):
        source=policy.source
        if not source or source.device_id!=policy.device_id or source.kind!=policy.mode or not source.enabled:raise ValidationError('请选择此设备启用的%s数据源'%('Modbus TCP' if policy.mode=='modbus_tcp' else 'MQTT'))
        endpoint(source)
        if policy.mode=='mqtt':
            topic=str(source.config.get('command_topic') or '').strip()
            if not topic or len(topic)>128:raise ValidationError('MQTT 控制需要配置 1～128 字的命令 topic')
            ack_topic=str(source.config.get('ack_topic') or '').strip()
            if ack_topic and len(ack_topic)>128:raise ValidationError('MQTT 回执 topic 不能超过 128 字')
        for identifier in policy.identifiers:
            prop=allowed[identifier]
            if identifier not in source.mappings:raise ValidationError('控制属性尚未配置设备映射')
            if policy.mode=='modbus_tcp':
                func,_,_,_=modbus_address(source.mappings[identifier],prop)
                if func not in (1,3):raise ValidationError('仅允许写入holding寄存器或coil线圈')
                if not math.isfinite(prop.scale) or prop.scale==0:raise ValidationError('控制属性倍率不能为0')
    else:
        api=policy.api
        if not api or not api.enabled or not api.system.is_active or api.direction!='out' or api.method not in ('POST','PUT','PATCH'):raise ValidationError('请选择启用的出向POST／PUT／PATCH接口')
        if api.system.timeout_seconds>10:raise ValidationError('控制接口超时请配置为10秒以内')
        if not re.fullmatch(r'[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*',policy.api_ack_path) or len(policy.api_ack_path)>128:raise ValidationError('请配置外部接口受理回执字段，例如 success 或 data.accepted')
        if type(policy.api_ack_value) not in (bool,int,float,str) or len(str(policy.api_ack_value))>128:raise ValidationError('回执期望值须为布尔值、数字或短文本')


def policy_fingerprint(policy):
    source=policy.source
    api=policy.api
    return digest({'enabled':policy.enabled,'mode':policy.mode,'identifiers':policy.identifiers,'ack':[policy.api_ack_path,policy.api_ack_value],'device_active':policy.device.is_active,
        'source':[source.pk,source.enabled,source.config,source.mappings] if source else None,
        'api':[api.pk,api.enabled,api.path,api.method,api.system.is_active,api.system.base_url] if api else None,
        'properties':list(writable(policy.device).values('identifier','data_type','scale','byte_order','min_value','max_value','enum_values'))})


def write_modbus(policy,prop,value):
    source=copy.copy(policy.source);source.config={**source.config,'timeout_seconds':min(source.config.get('timeout_seconds',5),5)};source.mappings={prop.identifier:source.mappings[prop.identifier]}
    func,offset,count,fmt=modbus_address(source.mappings[prop.identifier],prop);unit=source.config.get('unit_id',1);host,port=endpoint(source);timeout=source.config['timeout_seconds']
    if func==1:opcode=5;pdu=struct.pack('>BHH',opcode,offset,0xff00 if value else 0)
    else:
        opcode=16;raw_value=value/prop.scale if prop.data_type in ('int','float') else int(value) if prop.data_type=='enum' else value
        if fmt!='float32' and isinstance(raw_value,(int,float)) and int(raw_value)!=raw_value:raise ValidationError('目标值与PLC寄存器精度不匹配')
        try:raw=struct.pack('>'+FORMATS[fmt][0],raw_value if fmt=='float32' else int(raw_value))
        except (ValueError,struct.error,OverflowError):raise ValidationError('目标值超出PLC数据类型可表达范围')
        if len(raw)==4:raw=bytes(raw[i] for i in {'ABCD':(0,1,2,3),'CDAB':(2,3,0,1),'BADC':(1,0,3,2),'DCBA':(3,2,1,0)}[prop.byte_order])
        elif prop.byte_order in ('BADC','DCBA'):raw=raw[::-1]
        pdu=struct.pack('>BHHB',opcode,offset,count,len(raw))+raw
    tx=secrets.randbelow(65536);deadline=time.monotonic()+timeout
    with socket.create_connection((host,port),timeout=timeout) as connection:
        connection.sendall(struct.pack('>HHHB',tx,0,len(pdu)+1,unit)+pdu)
        response_tx,protocol,length,response_unit=struct.unpack('>HHHB',read_exact(connection,7,deadline))
        if response_tx!=tx or protocol!=0 or response_unit!=unit or length!=6:raise IntegrationError('PLC未返回有效写入回执')
        reply=read_exact(connection,length-1,deadline)
        expected=pdu if opcode==5 else struct.pack('>BHH',opcode,offset,count)
        if reply!=expected:raise IntegrationError('PLC写入回执不匹配')
    raw=read_modbus(source,{prop.identifier:prop})[0]['values'][prop.identifier]
    readback=raw*prop.scale if prop.data_type in ('int','float') else raw
    if isinstance(value,(int,float)) and not isinstance(value,bool):matched=math.isclose(float(readback),float(value),rel_tol=1e-5,abs_tol=1e-5)
    else:matched=str(readback)==str(value) or prop.data_type=='enum' and str(int(readback))==str(value)
    if not matched:raise IntegrationError('PLC回读值与目标值不一致')
    # A register readback is confirmed, not proof that the machine motion finished.
    return {'status':'confirmed','message':'PLC点位回读已确认','readback':readback}


def write_mqtt(policy,prop,value,request_id):
    """把一条命令发布到设备订阅的 topic（2026-11-12）。

    与 Modbus 写的**本质差别**：没有点位回读。
    broker 收了不等于设备执行了 —— 所以状态最多到 `accepted`，
    除非策略里配了 `ack_topic`（设备回执 topic）且收到同一 request_id 的回执。
    把这两档混成一个"成功"，运维就会把"消息发出去了"当成"车动过了"。

    配置（都在 IotSource.config 里）：
      command_topic  必填，命令下发 topic
      ack_topic      选填，设备回执 topic；配了才会等回执
      ack_path       选填，回执里的结果字段路径，如 data.accepted
      ack_value      选填，期望的回执值，默认 true
    """
    try:import paho.mqtt.client as mqtt
    except ImportError:raise IntegrationError('未安装MQTT驱动，请安装requirements-iot.txt') from None
    source=policy.source;cfg=source.config;topic=cfg['command_topic']
    ack_topic=str(cfg.get('ack_topic') or '').strip();ack_path=str(cfg.get('ack_path') or '').strip();ack_value=cfg.get('ack_value',True)
    host,port=endpoint(source);timeout=min(cfg.get('timeout_seconds',5),5)
    payload=json.dumps({'request_id':request_id,'identifier':prop.identifier,'value':value,'ts':timezone.now().isoformat()},ensure_ascii=False)
    state={'connected':False,'acked':False};errors=[]
    client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id='mes-ctl-'+secrets.token_hex(8))
    user,password=secret(cfg,'username'),secret(cfg,'password')
    if user or password:
        if not cfg.get('tls'):raise IntegrationError('MQTT账号认证须启用TLS')
        client.username_pw_set(user,password)
    if cfg.get('tls'):client.tls_set(ca_certs=secret(cfg,'ca_certificate') or None)
    def on_connect(c,u,flags,reason,properties):
        if reason.is_failure:errors.append('MQTT连接被拒绝');return
        state['connected']=True
        if ack_topic:c.subscribe(ack_topic,qos=1)
        c.publish(topic,payload,qos=1)
    def on_message(c,u,msg):
        # 只认**同一 request_id** 的回执：设备会持续上报状态，
        # 把任意一条报文当回执，等于把上一条命令的结果记到这一条头上。
        if not ack_topic:return
        try:data=json.loads(msg.payload.decode('utf-8'))
        except (ValueError,UnicodeError):return
        if str(data.get('request_id') or '')!=request_id:return
        if ack_path and path_value(data,ack_path)!=ack_value:errors.append('设备回执与期望不一致');return
        state['acked']=True
    client.on_connect=on_connect;client.on_message=on_message
    try:
        client.connect_timeout=timeout;client.connect(host,port,keepalive=30);deadline=time.monotonic()+timeout
        while time.monotonic()<deadline and not errors:
            if state['acked'] or (state['connected'] and not ack_topic):break
            rc=client.loop(timeout=min(.25,max(.01,deadline-time.monotonic())))
            if rc!=mqtt.MQTT_ERR_SUCCESS:raise IntegrationError('MQTT连接中断')
        if errors:raise IntegrationError(errors[0])
        if not state['connected']:raise IntegrationError('MQTT连接超时')
        if ack_topic and not state['acked']:raise IntegrationError('命令已发布但时限内未收到设备回执')
    finally:client.disconnect()
    if state['acked']:return {'status':'confirmed','message':'设备已回执','readback':None}
    return {'status':'accepted','message':'已发布到命令 topic；未配置回执，执行结果需看设备状态','readback':None}


def command_row(command):
    stale=command.status=='running' and (timezone.now()-command.created_at).total_seconds()>COMMAND_TIMEOUT_SECONDS
    return {'id':command.pk,'request_id':command.request_id,'identifier':command.identifier,'value':command.value,'status':'uncertain' if stale else command.status,'result':{'message':'执行进程未确认结果，请核对现场；不会自动重试'} if stale else command.result,'created_at':command.created_at.isoformat(),'finished_at':command.finished_at.isoformat() if command.finished_at else None}


def execute(device,user,data):
    """下发一条命令。

    两种调用方、两套门槛（2026-11-12）：
      · 人（user 不为空）：必须显式 confirmed，防误点；
      · 系统（user 为空，如 WCS 派工）：必须带 ref（业务单据号），
        否则事后无法回答"这条指令是为哪张任务发的"。
    幂等命名空间见 DeviceCommand.namespace 的注释：
    用 (requested_by, request_id) 做唯一键时，NULL user 会让约束失效。
    """
    if user is not None and data.get('confirmed') is not True:raise ValidationError('请确认目标设备、属性和目标值后下发')
    request_id=data.get('request_id');identifier=data.get('identifier');value=data.get('value')
    if not isinstance(request_id,str) or not 8<=len(request_id)<=64:raise ValidationError('请提供8～64字的唯一请求ID')
    namespace='system' if user is None else f'user:{user.pk}'
    purpose=str(data.get('purpose') or ('manual' if user is not None else 'wcs_dispatch'))
    ref=str(data.get('ref') or '')[:64]
    if purpose not in ('manual','wcs_dispatch'):raise ValidationError('未知的下发用途')
    if user is None and not ref:raise ValidationError('系统下发必须带业务单据号（ref），否则事后无法对账')
    request_hash=digest({'device':device.pk,'identifier':identifier,'value':value})
    with transaction.atomic():
        Device.objects.filter(pk=device.pk).update(updated_at=F('updated_at'))
        # 先洗掉超时的 running，否则 one_running_device_command 会让这台设备
        # 永久派不了新工 —— 而现场看到的只是"怎么点都提示有指令待确认"。
        clear_stale_commands(device)
        previous=DeviceCommand.objects.filter(namespace=namespace,request_id=request_id).first()
        if previous:
            if previous.request_hash!=request_hash:raise ValidationError('请求ID已用于其他指令')
            return previous
        policy=DeviceControlPolicy.objects.select_related('source__device__gateway','api__system','device__thing_model').filter(device=device).first()
        if not policy or not policy.enabled or not device.is_active:raise ValidationError('此设备尚未启用控制')
        validate_policy(policy)
        if identifier not in policy.identifiers:raise ValidationError('此属性未授权下发')
        prop=writable(device).get(identifier=identifier);validation=copy.copy(prop);validation.scale=1;coerce(validation,value)
        if DeviceCommand.objects.filter(device=device,status='running').exists():raise ValidationError('此设备有结果待确认的指令，请先查看记录')
        command=DeviceCommand.objects.create(device=device,requested_by=user,namespace=namespace,purpose=purpose,ref=ref,request_id=request_id,identifier=identifier,value=value,request_hash=request_hash,policy_hash=policy_fingerprint(policy))
    try:
        policy.refresh_from_db();validate_policy(policy)
        if policy_fingerprint(policy)!=command.policy_hash:raise ValidationError('控制配置已变化，请重新核对')
        if policy.mode=='modbus_tcp':
            result=write_modbus(policy,prop,value)
            raw=result['readback']/prop.scale if prop.data_type in ('int','float') else result['readback']
            ingest(device,{'message_id':'control:'+str(command.pk)+':'+request_id,'collected_at':timezone.now().isoformat(),'values':{identifier:raw}},source=policy.source)
        elif policy.mode=='mqtt':
            # MQTT 不落 ingest：没有回读值可采，硬写一条只会让历史数据里多出
            # 一个“看着像采集、实际是命令回显”的点位，后续统计会把它当真实运行数据。
            result=write_mqtt(policy,prop,value,request_id)
        else:
            from .adapters import execute_northbound
            from .iot_drivers import path_value
            response=execute_northbound(policy.api,{'device_code':device.code,'external_id':device.external_id,'identifier':identifier,'value':value},request_id)
            acknowledgement=path_value(response,policy.api_ack_path)
            if type(acknowledgement) is not type(policy.api_ack_value) or acknowledgement!=policy.api_ack_value:raise IntegrationError('外部系统没有返回配置的受理回执')
            result={'status':'accepted','message':'外部系统已受理，请查看设备实时状态确认执行结果'}
        command.status=result.pop('status');command.result=result
    except ValidationError as error:command.status='failed';command.result={'message':str(error.detail)}
    except Exception:command.status='uncertain';command.result={'message':'未获得可靠回执，请核对设备状态；系统不会自动重试'}
    command.finished_at=timezone.now();command.save(update_fields=['status','result','finished_at'])
    return command
