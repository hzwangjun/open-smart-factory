import hashlib
import json
import os
import ipaddress
from urllib.parse import urlsplit
from django.db import transaction
from rest_framework.exceptions import ValidationError
from .http_client import request_json,IntegrationError
from .models import ThingModel,ThingProperty,Device,IotSource,NorthboundSystem


def simulator_base():
    base=os.environ.get('IOT_SIMULATOR_BASE_URL','http://127.0.0.1:8930').rstrip('/')
    try:
        p=urlsplit(base)
        if p.scheme!='http' or not ipaddress.ip_address(p.hostname).is_loopback or p.path or p.username or p.password:raise ValueError()
        return base
    except (ValueError,TypeError):raise ValidationError('模拟器地址必须为本机HTTP地址') from None


def catalog():
    base=simulator_base()
    try:
        _,definitions=request_json(base+'/api/definitions',method='GET',timeout=3)
        _,ports=request_json(base+'/api/config',method='GET',timeout=3)
        from .simulation_devices import validate
        validate(definitions['devices'])
    except (IntegrationError,ValueError,KeyError,TypeError):raise ValidationError('本机模拟器尚未就绪；请运行python manage.py iot_simulator，然后在控制台配置设备') from None
    return {'devices':definitions['devices'],'connection':ports,'base_url':base,'simulation':True}


@transaction.atomic
def prepare(user,kind,simulator_code=''):
    if kind not in ('modbus_tcp','opc_ua','mqtt','api'):raise ValidationError('模拟协议无效')
    data=catalog();definition=next((d for d in data['devices'] if d['code']==simulator_code),None) if simulator_code else data['devices'][0]
    if not definition:raise ValidationError('模拟设备已删除，请刷新清单')
    if kind not in definition['protocols']:raise ValidationError('此模拟设备未启用所选协议，请先在模拟器中启用')
    props=definition['properties'];signature=hashlib.sha256(json.dumps([{k:v for k,v in p.items() if k not in ('value','mode','min','max','step','period')} for p in props],sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:12]
    model,created=ThingModel.objects.get_or_create(code='SIM-TM-'+signature,defaults={'name':'[模拟] '+definition.get('category','自定义')+'物模型','category':definition.get('category','模拟设备'),'description':'simulation-only schema '+signature,'created_by':user,'updated_by':user})
    if created:
        for p in props:
            ThingProperty.objects.create(thing_model=model,identifier=p['identifier'],name=p.get('name') or p['identifier'],data_type=p['data_type'],unit=p.get('unit',''),
                byte_order=p.get('byte_order','ABCD'),min_value=p.get('limit_min'),max_value=p.get('limit_max'),enum_values=p.get('enum_values'),scale=p.get('scale',1))
    identity=hashlib.sha256((definition['code']+'/'+kind+'/'+signature).encode()).hexdigest()[:22]
    device,new_device=Device.objects.get_or_create(code='SIM-DEV-'+identity,defaults={'name':'[模拟] '+definition['name']+' · '+kind,'thing_model':model,'protocol_override':kind if kind!='api' else 'http','created_by':user,'updated_by':user})
    if device.thing_model_id!=model.pk:raise ValidationError('模拟设备标识已被其他配置占用')
    ports=data['connection'];system=None
    config={'host':ports['host'],'port':ports.get({'modbus_tcp':'modbus_port','opc_ua':'opc_port','mqtt':'mqtt_port'}.get(kind,''),0),'timeout_seconds':5}
    if kind=='modbus_tcp':config['unit_id']=definition['unit_id'];mapping={p['identifier']:p['address'] for p in props if p.get('address')}
    elif kind=='opc_ua':mapping={p['identifier']:p.get('node_id') or 'ns=2;s='+definition['code']+'.'+p['identifier'] for p in props}
    elif kind=='mqtt':config.update(topic=definition['topic'],timestamp_path='collected_at');mapping={p['identifier']:'values.'+p['identifier'] for p in props}
    else:
        system,_=NorthboundSystem.objects.get_or_create(code='SIMULATOR-LOCAL-API',defaults={'name':'模拟器本机API','base_url':data['base_url'],'created_by':user,'updated_by':user})
        if system.base_url.rstrip('/')!=data['base_url']:raise ValidationError('模拟器端口已改变，请先更新模拟系统连接地址')
        config={'path':'/api/devices','items_path':'items','filter_field':'code','filter_value':definition['code'],'timestamp_path':'collected_at','timeout_seconds':5}
        mapping={p['identifier']:'values.'+p['identifier'] for p in props}
    source,new=IotSource.objects.get_or_create(code='SIM-SRC-'+identity,defaults={'name':'[模拟] '+definition['name']+' · '+kind,'kind':kind,'device':device,'thing_model':model,'system':system,'config':config,'mappings':mapping,'enabled':False,'created_by':user,'updated_by':user})
    category=definition.get('category','');appearance='bag_machine' if '制袋' in category else 'cnc' if 'CNC' in category.upper() else 'laminator' if '淋膜' in category else 'sensor' if '传感' in category else 'box'
    return {'source_id':source.pk,'device_id':device.pk,'code':device.code,'appearance':appearance,'created':new,'simulation':True,'console_url':data['base_url']+'/'}
