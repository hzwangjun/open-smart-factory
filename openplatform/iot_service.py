import hashlib
import importlib.util
import json
import re
import uuid
from datetime import timedelta
from urllib.parse import urlsplit
from django.db import transaction, IntegrityError
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError
from common.enums import Workshop
from .models import IotSource, IotCollectJob, Device
from .iot_drivers import read_source, ip_host, modbus_address, secret
from .http_client import IntegrationError
from .telemetry import coerce, ingest
from .status_bridge import bridge_reachability


def capabilities():
    def installed(name):
        try:return importlib.util.find_spec(name) is not None
        except (ImportError,ModuleNotFoundError):return False
    return {'modbus_tcp':True,'opc_ua':installed('asyncua'),'mqtt':installed('paho.mqtt.client'),'api':True}


def fingerprint(source):
    raw={'kind':source.kind,'device':source.device_id,'system':source.system_id,'thing_model':source.thing_model_id,
        'workshop':source.workshop,'config':source.config,'mappings':source.mappings,'enabled':source.enabled}
    if source.system_id:
        system=source.system
        raw['endpoint']=[system.base_url,system.auth_type,system.auth_config,system.is_active]
    model=source.device.thing_model if source.device_id else source.thing_model
    raw['schema']=list(model.leaf_properties().order_by('identifier').values('identifier','data_type','byte_order','scale','min_value','max_value','enum_values')) if model else []
    if source.device_id:
        raw['device_active']=source.device.is_active
        raw['gateway']=source.device.gateway.endpoint if source.device.gateway_id else ''
    return hashlib.sha256(json.dumps(raw,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()


def validate_source(source):
    if source.kind not in ('modbus_tcp','opc_ua','mqtt','api'):raise ValidationError('不支持的数据源类型')
    if not source.code or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',source.code):raise ValidationError('源编码仅限字母、数字、下划线及短横线')
    if not source.name or len(source.name)>128:raise ValidationError('请填写最长128字的数据源名称')
    if source.workshop and source.workshop not in Workshop.values:raise ValidationError('归属车间无效')
    if not 5<=source.interval_seconds<=86400:raise ValidationError('采集周期应为5至86400秒')
    cfg=source.config;mapping=source.mappings
    if not isinstance(cfg,dict) or not isinstance(mapping,dict) or not 1<=len(mapping)<=100:raise ValidationError('请配置1至100项属性映射')
    keys={'host','port','unit_id','timeout_seconds','endpoint_path','security','username_env','password_env','certificate_env','private_key_env','server_certificate_env','topic','tls','ca_certificate_env','path','items_path','id_path','name_path','timestamp_path','filter_field','filter_value'}
    if set(cfg)-keys:raise ValidationError('包含不支持的连接参数；口令请使用IOT_环境变量引用')
    if type(cfg.get('timeout_seconds',5)) is not int or not 1<=cfg.get('timeout_seconds',5)<=20:raise ValidationError('单次采集时限应为1至20秒')
    if cfg.get('port') is not None and (type(cfg['port']) is not int or not 1<=cfg['port']<=65535):raise ValidationError('端口应为1至65535的整数')
    for k,v in cfg.items():
        if k.endswith('_env'):
            if not isinstance(v,str) or (v and not re.fullmatch(r'IOT_[A-Z0-9_]{1,96}',v)):raise ValidationError('凭据引用须为IOT_开头的环境变量名')
        elif k not in ('port','unit_id','timeout_seconds','tls') and (not isinstance(v,str) or len(v)>256):raise ValidationError('连接参数应为不超过256字的字符串')
    if type(cfg.get('tls',False)) is not bool:raise ValidationError('tls应为布尔值')
    if any(not isinstance(k,str) or not isinstance(v,str) or not v.strip() or len(v)>256 for k,v in mapping.items()):raise ValidationError('属性映射应为物模型标识符到源地址/字段路径的对象')
    if source.device_id:
        source.thing_model=source.device.thing_model
        if not source.device.is_active:raise ValidationError('设备未启用')
    elif source.kind!='api' or not source.thing_model_id:raise ValidationError('协议采集须选择设备；API目录须选择物模型')
    if not source.thing_model.is_active:raise ValidationError('物模型未启用')
    props={p.identifier:p for p in source.thing_model.leaf_properties()}
    if set(mapping)-props.keys():raise ValidationError('映射中包含物模型未定义的属性')
    if source.pk and source.imported_devices.exists() and source.imported_devices.exclude(thing_model=source.thing_model).exists():raise ValidationError('已有同步设备，结构性变更请创建新的源及物模型版本')
    if source.kind=='api':
        if not source.system_id or not source.system.is_active:raise ValidationError('请选择已启用的外部系统')
        path=cfg.get('path','');parsed=urlsplit(path)
        if not path or parsed.scheme or parsed.netloc or parsed.fragment or '..' in parsed.path.split('/') or '\\' in path:raise ValidationError('API路径须为相对路径，不能覆盖系统主机')
        if not source.device_id and not cfg.get('id_path'):raise ValidationError('设备目录须配置外部设备编码字段id_path')
    else:
        from .iot_drivers import endpoint
        try:endpoint(source)
        except (IntegrationError,ValueError) as error:raise ValidationError(str(error))
        if source.kind=='modbus_tcp':
            if type(cfg.get('unit_id',1)) is not int or not 0<=cfg.get('unit_id',1)<=255:raise ValidationError('Modbus unit_id应为0至255')
            try:
                for k,v in mapping.items():modbus_address(v,props[k])
            except IntegrationError as error:raise ValidationError(str(error))
        if source.kind=='opc_ua':
            if cfg.get('security','') not in ('','Basic256Sha256,SignAndEncrypt'):raise ValidationError('OPC UA安全模式支持Basic256Sha256,SignAndEncrypt')
            for address in mapping.values():
                if not re.fullmatch(r'(?:ns=\d+;)?[isgb]=.{1,240}',address):raise ValidationError('OPC UA地址须为明确的NodeId，例如ns=2;s=Temperature')
        if source.kind=='mqtt':
            if not cfg.get('topic') or any(c in cfg['topic'] for c in ('#','+')):raise ValidationError('MQTT使用设备的明确主题，不允许全局通配符')
            if not cfg.get('timestamp_path'):raise ValidationError('MQTT须指定采样时间字段，避免将保留消息误判为新数据')
    if source.enabled and source.device_id:
        owners=IotSource.objects.filter(enabled=True).filter(Q(device_id=source.device_id)|Q(pk=source.device.external_source_id)).exclude(pk=source.pk)
        conflicts=set().union(*(set(o.mappings) for o in owners)) if owners else set()
        if set(mapping)&conflicts:raise ValidationError('属性已由其他启用的数据源采集，请先明确每个属性的唯一来源')
    return source


def job_row(job):
    return {'id':job.pk,'source_id':job.source_id,'operation':job.operation,'status':job.status,'result':job.result,
        'error':job.error,'demo_mode':False,'created_at':job.created_at.isoformat()}


def enqueue(source,user,operation='collect'):
    if operation not in ('probe','preview','collect','sync'):raise ValidationError('任务操作无效')
    validate_source(source)
    if operation in ('collect','sync') and not source.enabled:raise ValidationError('请先启用数据源')
    with transaction.atomic():
        source=IotSource.objects.select_for_update().get(pk=source.pk)
        existing=source.jobs.filter(status__in=['queued','running']).first()
        if existing:
            if existing.operation!=operation:raise ValidationError('该数据源有正在执行的任务，请稍后重试')
            return existing
        return IotCollectJob.objects.create(source=source,requested_by=user,operation=operation,fingerprint=fingerprint(source))


def validate_readings(source,readings):
    props={p.identifier:p for p in source.thing_model.leaf_properties()}
    for row in readings:
        for k,value in row['values'].items():coerce(props[k],value)
        when=row['collected_at'];when=parse_datetime(when) if isinstance(when,str) else None
        if when is None or timezone.is_naive(when) or not timezone.now()-timedelta(days=30)<=when<=timezone.now()+timedelta(minutes=5):raise ValidationError('采样时间须为最近30天、最多超前5分钟的带时区ISO8601时间')


def process_job(pk):
    claim=uuid.uuid4().hex
    if not IotCollectJob.objects.filter(pk=pk,status='queued').update(status='running',claim=claim,started_at=timezone.now()):return False
    job=IotCollectJob.objects.select_related('source__device__gateway','source__device__thing_model','source__thing_model','source__system','requested_by').get(pk=pk)
    source=job.source
    try:
        if not job.requested_by or not job.requested_by.is_active or not job.requested_by.is_staff:raise ValidationError('请求人已无采集管理权限')
        from common.api import DenyReadonlyRoleWrites
        from types import SimpleNamespace
        if not DenyReadonlyRoleWrites().has_permission(SimpleNamespace(user=job.requested_by,method='POST'),None):raise ValidationError('请求人已变为只读角色')
        validate_source(source)
        if job.fingerprint!=fingerprint(source):raise ValidationError('数据源配置已变化，请重新提交任务')
        readings=read_source(source);validate_readings(source,readings)
        result={'read_devices':len(readings),'created':0,'updated':0,'skipped_new':0,'items':[]}
        with transaction.atomic():
            # A disable/edit while a network call was in flight must prevent ingestion.
            current=IotSource.objects.select_for_update().get(pk=source.pk)
            job.requested_by.refresh_from_db()
            if not job.requested_by.is_active or not job.requested_by.is_staff or not DenyReadonlyRoleWrites().has_permission(SimpleNamespace(user=job.requested_by,method='POST'),None):raise ValidationError('采集期间请求人权限已变化，本次未入库')
            if fingerprint(current)!=job.fingerprint:raise ValidationError('采集期间配置已变化，本次未入库')
            for row in readings:
                device=source.device if source.device_id else Device.objects.filter(external_source=source,external_id=row['external_id']).first()
                item={'external_id':row['external_id'],'name':row['name'],'device_code':device.code if device else '', 'properties':list(row['values'])}
                result['items'].append(item)
                if job.operation in ('probe','preview'):continue
                if not device:
                    if job.operation!='sync':result['skipped_new']+=1;continue
                    code='EXT-'+hashlib.sha256((str(source.pk)+'/'+row['external_id']).encode()).hexdigest()[:24]
                    device=Device.objects.create(code=code,name=row['name'],thing_model=source.thing_model,scope_workshop=source.workshop,
                        external_source=source,external_id=row['external_id'],protocol_override='http',created_by=job.requested_by,updated_by=job.requested_by)
                    result['created']+=1;item['device_code']=code
                if not device.is_active:continue
                if device.external_source_id==source.pk and device.name!=row['name']:
                    device.name=row['name'];device.save(update_fields=['name','updated_at'])
                message={'message_id':f'iot:{source.pk}:{job.pk}:{device.pk}','collected_at':row['collected_at'],'values':row['values']}
                result['updated']+=ingest(device,message,source=source)['updated']
                # 能读到这台设备的数据 = 它确实可达（这是**事实**，不是推测），
                # 反写到业务台账。只动 online/offline，fault/manual/estop 保留人工。
                bridge_reachability(device, True)
            IotCollectJob.objects.filter(pk=pk,claim=claim,status='running').update(status='succeeded',result=result,finished_at=timezone.now())
            IotSource.objects.filter(pk=source.pk).update(last_success_at=timezone.now(),last_error='')
        return True
    except Exception as error:
        if isinstance(error,(ValidationError,IntegrationError)):
            message=str(getattr(error,'detail',error))[:256]
        else:message='采集未完成，请检查驱动配置、网络及服务端运行环境'
        # 只有**驱动/通信层**失败才说明设备不可达（IntegrationError）。
        # 权限失效、配置校验失败、或我们自己的 bug 都不代表设备离线 ——
        # 那些情况反写 offline 就是误判，一次误判会让大屏上的正常设备变红。
        # 真正的"采集进程挂了"由 status_bridge.sweep_stale_equipment 按超时兜底，
        # 那条路径会标记 source=timeout，一眼看得出不是人判的。
        if isinstance(error,IntegrationError) and source.device_id:
            try:bridge_reachability(source.device,False)
            except Exception:pass   # 反写失败不能盖掉本次采集的真实错误
        IotCollectJob.objects.filter(pk=pk,claim=claim,status='running').update(status='failed',error=message,finished_at=timezone.now())
        IotSource.objects.filter(pk=source.pk).update(last_error=message)
        return False


def schedule_due():
    now=timezone.now()
    IotCollectJob.objects.filter(status='running',started_at__lt=now-timedelta(minutes=5)).update(status='failed',error='采集进程中断，请重试',finished_at=now)
    for source in IotSource.objects.filter(enabled=True,next_poll_at__lte=now).select_related('updated_by','created_by')[:100]:
        try:
            user=source.updated_by or source.created_by
            if not user or not user.is_staff or not user.is_active:continue
            enqueue(source,user,'collect')
        except (ValidationError,IntegrityError):pass
        finally:IotSource.objects.filter(pk=source.pk).update(next_poll_at=now+timedelta(seconds=source.interval_seconds))
