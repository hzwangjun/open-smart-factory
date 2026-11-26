"""Bounded read-only protocol clients. No PLC writes or AI supplied code."""
import ipaddress
import json
import os
import re
import secrets
import socket
import struct
import time
from datetime import timezone as dt_timezone
from urllib.parse import urlsplit
from django.utils import timezone
from .http_client import IntegrationError, request_json


def secret(config,key):
    name=config.get(key+'_env','')
    if not name:return ''
    if not isinstance(name,str) or not re.fullmatch(r'IOT_[A-Z0-9_]{1,96}',name):raise IntegrationError('凭据引用必须是IOT_开头的环境变量名')
    value=os.environ.get(name)
    if value is None:raise IntegrationError('采集进程未配置所需的凭据环境变量')
    return value


def ip_host(host):
    try:
        ip=ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast:raise ValueError()
        return str(ip)
    except ValueError:raise IntegrationError('PLC / MQTT主机请填写有效IP地址，禁止链路本地、组播及未指定地址') from None


def path_value(obj,path):
    if not path:return obj
    if not isinstance(path,str) or len(path)>256:raise IntegrationError('字段路径无效')
    try:
        for part in path.split('.'):
            obj=obj[int(part)] if isinstance(obj,list) and part.isdigit() else obj[part]
        return obj
    except (KeyError,TypeError,IndexError):raise IntegrationError('响应缺少配置的字段：'+path) from None


def endpoint(source):
    cfg=source.config
    gateway=source.device.gateway if source.device_id and source.device.gateway_id else None
    host=cfg.get('host') or (gateway.host if gateway else '')
    port=cfg.get('port') or (gateway.port if gateway else None) or {'modbus_tcp':502,'opc_ua':4840,'mqtt':1883}.get(source.kind)
    return ip_host(host),int(port)


def read_exact(sock,count,deadline):
    chunks=b''
    while len(chunks)<count:
        remaining=deadline-time.monotonic()
        if remaining<=0:raise IntegrationError('采集总时限已到')
        sock.settimeout(remaining)
        block=sock.recv(count-len(chunks))
        if not block:raise IntegrationError('PLC提前关闭连接')
        chunks+=block
    return chunks


FORMATS={'uint16':('H',1),'int16':('h',1),'uint32':('I',2),'int32':('i',2),'float32':('f',2),'bool':('H',1)}


def modbus_address(text,prop):
    if re.fullmatch(r'[34]\d{4}',text):
        reference=int(text);text=('holding:' if reference>=40001 else 'input:')+str(reference-(40001 if reference>=40001 else 30001))
    parts=text.split(':')
    if len(parts) not in (2,3) or parts[0] not in ('holding','input','coil','discrete') or not parts[1].isdigit():raise IntegrationError('Modbus地址使用 holding:0:float32 / input:0:uint16 / coil:0 / discrete:0（偏移从0开始）')
    func={'holding':3,'input':4,'coil':1,'discrete':2}[parts[0]]
    fmt=parts[2] if len(parts)==3 else ('float32' if prop.data_type=='float' else 'bool' if prop.data_type=='bool' else 'uint16')
    if fmt not in FORMATS:raise IntegrationError('不支持的Modbus数值格式')
    count=1 if func<3 else FORMATS[fmt][1]
    address=int(parts[1])
    if address+count>65536:raise IntegrationError('Modbus寄存器偏移超限')
    if func<3 and prop.data_type!='bool':raise IntegrationError('线圈/离散量必须绑定布尔属性')
    return func,address,count,fmt


def read_modbus(source,props):
    host,port=endpoint(source);timeout=source.config.get('timeout_seconds',5);deadline=time.monotonic()+timeout
    unit=source.config.get('unit_id',1);values={}
    with socket.create_connection((host,port),timeout=timeout) as sock:
        for key,address in source.mappings.items():
            prop=props[key];func,offset,count,fmt=modbus_address(address,prop);tx=secrets.randbelow(65536)
            sock.sendall(struct.pack('>HHHBBHH',tx,0,6,unit,func,offset,count))
            rtx,proto,length,runit=struct.unpack('>HHHB',read_exact(sock,7,deadline))
            if rtx!=tx or proto!=0 or runit!=unit or not 2<=length<=254:raise IntegrationError('Modbus响应头不匹配')
            pdu=read_exact(sock,length-1,deadline)
            if pdu[0]==func|0x80:raise IntegrationError('PLC返回Modbus异常码 '+str(pdu[1]))
            expected=1 if func<3 else count*2
            if pdu[0]!=func or pdu[1]!=expected or len(pdu)!=expected+2:raise IntegrationError('Modbus返回功能码或数据长度无效')
            raw=pdu[2:]
            if func<3:value=bool(raw[0]&1)
            else:
                if len(raw)==4:
                    raw=bytes(raw[i] for i in {'ABCD':(0,1,2,3),'CDAB':(2,3,0,1),'BADC':(1,0,3,2),'DCBA':(3,2,1,0)}[prop.byte_order])
                elif prop.byte_order in ('BADC','DCBA'):raw=raw[::-1]
                value=struct.unpack('>'+FORMATS[fmt][0],raw)[0]
                if prop.data_type=='bool':value=bool(value)
            values[key]=value
    return [{'external_id':'','name':source.device.name,'values':values,'collected_at':timezone.now().isoformat()}]


def read_opcua(source,props):
    import asyncio
    try:from asyncua import Client
    except ImportError:raise IntegrationError('未安装OPC UA驱动，请安装requirements-iot.txt') from None
    host,port=endpoint(source);cfg=source.config;timeout=cfg.get('timeout_seconds',5)
    async def read():
        endpoint_url='opc.tcp://'+('['+host+']' if ':' in host else host)+':'+str(port)+'/'+cfg.get('endpoint_path','').lstrip('/')
        client=Client(endpoint_url,timeout=timeout)
        security=cfg.get('security','')
        if security:
            certificate=secret(cfg,'certificate');private_key=secret(cfg,'private_key');server_certificate=secret(cfg,'server_certificate')
            if not all((certificate,private_key,server_certificate)):raise IntegrationError('安全OPC UA连接须配置客户端证书、私钥和服务端证书引用')
            await client.set_security_string(security+','+certificate+','+private_key+','+server_certificate)
        username,password=secret(cfg,'username'),secret(cfg,'password')
        if (username or password) and not security:raise IntegrationError('用户名认证须配置OPC UA签名加密和证书')
        if username:client.set_user(username)
        if password:client.set_password(password)
        values={};times=[]
        async with client:
            for key,address in source.mappings.items():
                value=await client.get_node(address).read_data_value();value.StatusCode.check()
                values[key]=value.Value.Value
                if value.SourceTimestamp:times.append(value.SourceTimestamp.replace(tzinfo=dt_timezone.utc) if value.SourceTimestamp.tzinfo is None else value.SourceTimestamp)
        return [{'external_id':'','name':source.device.name,'values':values,'collected_at':(min(times) if times else timezone.now()).isoformat()}]
    async def bounded():return await asyncio.wait_for(read(),timeout=timeout)
    try:return asyncio.run(bounded())
    except IntegrationError:raise
    except Exception:raise IntegrationError('OPC UA读取失败，请检查端点、证书、权限及NodeId') from None


def system_headers(system):
    import base64
    cfg=system.auth_config or {};headers={}
    if not system.is_active:raise IntegrationError('外部系统未启用')
    if system.auth_type=='token':
        token=cfg.get('token') or cfg.get('api_key')
        if not token:raise IntegrationError('外部系统未配置令牌')
        headers[cfg.get('header','Authorization')]=cfg.get('prefix','Bearer ')+token
    elif system.auth_type=='basic':headers['Authorization']='Basic '+base64.b64encode((str(cfg.get('username',''))+':'+str(cfg.get('password',''))).encode()).decode()
    elif system.auth_type=='oauth2':raise IntegrationError('请由网关刷新令牌并使用Token鉴权')
    return headers


def read_api(source,props):
    cfg=source.config;system=source.system
    _,data=request_json(system.base_url.rstrip('/')+'/'+cfg['path'].lstrip('/'),method='GET',headers=system_headers(system),timeout=cfg.get('timeout_seconds',5))
    directory=not source.device_id
    content=path_value(data,cfg.get('items_path',''))
    if cfg.get('filter_field'):
        if not isinstance(content,list):raise IntegrationError('配置设备过滤时，响应路径应指向设备数组')
        content=[r for r in content if str(path_value(r,cfg['filter_field']))==str(cfg.get('filter_value',''))]
        if not directory:
            if len(content)!=1:raise IntegrationError('设备过滤结果必须恰好一项')
            content=content[0]
    rows=content if directory else [content]
    if not isinstance(rows,list) or len(rows)>500:raise IntegrationError('目录响应必须是最多500项的数组，请按库区或车间拆分源')
    results=[];ids=set()
    for row in rows:
        external_id=str(path_value(row,cfg['id_path'])) if directory else ''
        if directory and (not external_id or len(external_id)>128 or external_id in ids):raise IntegrationError('外部设备编码为空、重复或超过128字')
        ids.add(external_id)
        name=str(path_value(row,cfg.get('name_path',cfg.get('id_path','')))) if directory else source.device.name
        if not name or len(name)>128:raise IntegrationError('外部设备名称为空或超过128字')
        results.append({'external_id':external_id,'name':name,'values':{key:path_value(row,path) for key,path in source.mappings.items()},
            'collected_at':path_value(row,cfg['timestamp_path']) if cfg.get('timestamp_path') else timezone.now().isoformat()})
    return results


def read_mqtt(source,props):
    try:import paho.mqtt.client as mqtt
    except ImportError:raise IntegrationError('未安装MQTT驱动，请安装requirements-iot.txt') from None
    cfg=source.config;host,port=endpoint(source);timeout=cfg.get('timeout_seconds',5);result=[];errors=[];connected=False
    client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id='mes-'+secrets.token_hex(8))
    user,password=secret(cfg,'username'),secret(cfg,'password')
    if user or password:
        if not cfg.get('tls'):raise IntegrationError('MQTT账号认证须启用TLS')
        client.username_pw_set(user,password)
    if cfg.get('tls'):client.tls_set(ca_certs=secret(cfg,'ca_certificate') or None)
    def on_connect(c,u,flags,reason,properties):
        nonlocal connected
        if reason.is_failure:errors.append('MQTT连接被拒绝');return
        connected=True;c.subscribe(cfg['topic'],qos=1)
    def on_message(c,u,msg):
        if len(msg.payload)>65536:errors.append('MQTT消息超过64KB');return
        try:
            data=json.loads(msg.payload.decode('utf-8'))
            result.append({'external_id':'','name':source.device.name,'values':{k:path_value(data,p) for k,p in source.mappings.items()},'collected_at':path_value(data,cfg['timestamp_path'])})
        except (ValueError,UnicodeError,IntegrationError):errors.append('MQTT消息字段、时间或JSON无效')
    client.on_connect=on_connect;client.on_message=on_message
    try:
        client.connect_timeout=timeout;client.connect(host,port,keepalive=30);deadline=time.monotonic()+timeout
        while time.monotonic()<deadline and not result and not errors:
            rc=client.loop(timeout=min(.25,max(.01,deadline-time.monotonic())))
            if rc!=mqtt.MQTT_ERR_SUCCESS:raise IntegrationError('MQTT连接中断')
        if errors:raise IntegrationError(errors[0])
        if not result:raise IntegrationError('MQTT已连接但时限内没有有效采样' if connected else 'MQTT连接超时')
        return result
    finally:client.disconnect()


def read_source(source):
    model=source.device.thing_model if source.device_id else source.thing_model
    props={p.identifier:p for p in model.leaf_properties()}
    if set(source.mappings)-props.keys():raise IntegrationError('物模型已变更，请重新检查源字段映射')
    try:return {'modbus_tcp':read_modbus,'opc_ua':read_opcua,'mqtt':read_mqtt,'api':read_api}[source.kind](source,props)
    except (OSError,TimeoutError):raise IntegrationError('采集连接失败或超时，请检查采集进程到设备的网络') from None
