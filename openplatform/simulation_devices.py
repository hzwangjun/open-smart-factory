import json
import math
import random
import re
import threading
from datetime import datetime,timezone
from pathlib import Path

PROTOCOLS=('modbus_tcp','opc_ua','mqtt','api')


def bag_definition():
    return {'code':'SIM-BAG-001','name':'模拟制袋机 1','category':'制袋机','protocols':list(PROTOCOLS),'unit_id':1,'topic':'mes/simulator/SIM-BAG-001','properties':[
        {'identifier':'running','name':'运行','data_type':'bool','value':True,'mode':'fixed','address':'coil:0','byte_order':'ABCD'},
        {'identifier':'temperature','name':'封口温度','data_type':'float','unit':'℃','value':150,'mode':'sine','min':148,'max':152,'period':60,'limit_min':0,'limit_max':300,'address':'holding:0:float32','byte_order':'ABCD'},
        {'identifier':'speed','name':'制袋速度','data_type':'float','unit':'袋/分钟','value':120,'mode':'fixed','address':'holding:2:float32','byte_order':'ABCD'},
        {'identifier':'count','name':'累计产量','data_type':'int','unit':'袋','value':0,'mode':'counter','step':2,'address':'holding:4:uint32','byte_order':'ABCD'},
        {'identifier':'alarm','name':'报警码','data_type':'int','value':0,'mode':'fixed','address':'holding:6:uint16','byte_order':'ABCD'}]}


def validate(definitions):
    if not isinstance(definitions,list) or not 1<=len(definitions)<=50:raise ValueError('请配置1至50台模拟设备')
    codes=set();units=set();topics=set();nodes=set()
    for d in definitions:
        if not isinstance(d,dict) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}',d.get('code','')):raise ValueError('设备编码须为字母开头的1至64位字母、数字、下划线或短横线')
        if d['code'] in codes:raise ValueError('设备编码重复')
        codes.add(d['code'])
        for key in ('name','category'):
            if not isinstance(d.get(key,''),str) or len(d.get(key,''))>128:raise ValueError('设备名称/类型最长128字')
        if not d.get('name'):raise ValueError('设备名称必填')
        protocols=d.get('protocols',[])
        if not isinstance(protocols,list) or not protocols or set(protocols)-set(PROTOCOLS):raise ValueError('请选择支持的协议')
        if 'modbus_tcp' in protocols:
            unit=d.get('unit_id',1)
            if type(unit) is not int or not 1<=unit<=247 or unit in units:raise ValueError('Modbus Unit ID须为1至247且不能重复')
            units.add(unit)
        if 'mqtt' in protocols:
            topic=d.get('topic','')
            if not isinstance(topic,str) or not topic or len(topic)>256 or any(c in topic for c in ('#','+')) or topic in topics:raise ValueError('MQTT主题必填、不能重复且不能使用通配符')
            topics.add(topic)
        props=d.get('properties')
        if not isinstance(props,list) or not 1<=len(props)<=50:raise ValueError('每台设备请配置1至50个点位')
        keys=set();registers=set()
        for p in props:
            if not isinstance(p,dict):raise ValueError('点位配置须为对象')
            key=p.get('identifier','')
            if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',key) or key in keys:raise ValueError('点位标识须唯一且为字母开头的字母、数字或下划线')
            keys.add(key)
            typ=p.get('data_type')
            if typ not in ('bool','int','float','string','enum'):raise ValueError('点位类型无效')
            if p.get('mode','fixed') not in ('fixed','sine','ramp','counter','pulse','random'):raise ValueError('数值变化规则无效')
            if typ in ('bool','string','enum') and p.get('mode','fixed') not in (('fixed','pulse') if typ=='bool' else ('fixed',)):raise ValueError('布尔支持固定/脉冲，文本和枚举使用固定值')
            value=p.get('value',False if typ=='bool' else '' if typ in ('string','enum') else 0)
            if typ=='bool' and type(value) is not bool:raise ValueError('布尔初值须为true/false')
            if typ in ('float','int') and (type(value) not in (int,float) or not math.isfinite(value) or abs(value)>1e9):raise ValueError('数值初值须为有限数字')
            if typ=='int' and int(value)!=value:raise ValueError('整数初值不能有小数')
            if typ in ('string','enum') and (not isinstance(value,str) or len(value)>256):raise ValueError('文本初值最长256字')
            for k in ('min','max','step','period','limit_min','limit_max','scale'):
                if k in p and (type(p[k]) not in (int,float) or not math.isfinite(p[k]) or abs(p[k])>1e9):raise ValueError('变化参数须为有限数字')
            if p.get('period',60)<=0 or p.get('min',0)>p.get('max',100):raise ValueError('变化周期须大于0，最小值不能大于最大值')
            if p.get('limit_min') is not None and p.get('limit_max') is not None and p['limit_min']>p['limit_max']:raise ValueError('属性最小限值不能大于最大限值')
            if typ=='enum' and (not isinstance(p.get('enum_values'),list) or value not in p['enum_values']):raise ValueError('枚举须配置enum_values列表且包含初值')
            address=p.get('address','')
            if not isinstance(address,str):raise ValueError('寄存器地址须为字符串')
            if address:
                if typ in ('string','enum'):raise ValueError('文本/枚举暂不映射Modbus寄存器，请留空或使用整数编码')
                from .iot_drivers import modbus_address
                from types import SimpleNamespace
                func,offset,count,fmt=modbus_address(address,SimpleNamespace(data_type=typ))
                for n in range(offset,offset+count):
                    identity=(func,n)
                    if identity in registers:raise ValueError('Modbus寄存器范围重叠')
                    registers.add(identity)
            if p.get('byte_order','ABCD') not in ('ABCD','CDAB','BADC','DCBA'):raise ValueError('字序无效')
            node=p.get('node_id') or 'ns=2;s='+d['code']+'.'+key
            if not re.fullmatch(r'ns=2;s=.{1,200}',node) or node in nodes:raise ValueError('OPC节点须为唯一的ns=2;s=字符串节点')
            nodes.add(node)
        if 'modbus_tcp' in protocols and not registers:raise ValueError('启用Modbus时至少配置一个寄存器地址')
    return definitions


class SimulatedDevice:
    def __init__(self,definition):
        self.definition=definition;self.code=definition['code'];self.name=definition['name'];self.unit_id=definition.get('unit_id',1)
        self.offline=False;self.frozen=False;self.running=True;self.alarm=0;self.tick_count=0;self.overrides={}
        self.values={p['identifier']:p.get('value',False if p['data_type']=='bool' else '' if p['data_type'] in ('string','enum') else 0) for p in definition['properties']}
        self.collected_at=datetime.now(timezone.utc).isoformat();self.lock=threading.RLock()
    def tick(self):
        with self.lock:
            if self.offline:return
            self.tick_count+=1
            for p in self.definition['properties']:
                k=p['identifier'];mode=p.get('mode','fixed');value=self.values[k];minimum=p.get('min',0);maximum=p.get('max',100);step=p.get('step',1);period=p.get('period',60)
                if not self.frozen:
                    if mode=='sine':value=(minimum+maximum)/2+(maximum-minimum)/2*math.sin(self.tick_count/period*2*math.pi)
                    elif mode=='counter' and self.running and not self.alarm:value+=step
                    elif mode=='ramp':value=minimum+((self.tick_count*step)%(maximum-minimum or 1))
                    elif mode=='random':value=random.uniform(minimum,maximum)
                    elif mode=='pulse':value=bool(int(self.tick_count/period)%2)
                if p['data_type']=='int':value=int(value)
                self.values[k]=value
            self.collected_at=datetime.now(timezone.utc).isoformat()
    def row(self):
        with self.lock:
            values={**self.values,**self.overrides}
            if 'running' in values and not self.running:values['running']=False
            if 'alarm' in values and self.alarm:values['alarm']=self.alarm
            return {'code':self.code,'name':self.name,'category':self.definition.get('category','自定义'),'simulation':True,'online':not self.offline,'collected_at':self.collected_at,'values':values}
    def control(self,data):
        with self.lock:
            scenario=data.get('scenario')
            if scenario=='run':self.running=True;self.alarm=0;self.offline=False;self.frozen=False;self.overrides={}
            elif scenario=='stop':self.running=False;self.offline=False
            elif scenario=='fault':self.running=False;self.alarm=1;self.offline=False
            elif scenario=='offline':self.offline=True
            elif scenario=='freeze':self.frozen=True
            elif scenario=='out_of_range':
                key=next((p['identifier'] for p in self.definition['properties'] if p['data_type'] in ('int','float')),None)
                if key:self.overrides[key]=1000000
            elif scenario=='set':
                values=data.get('values',{})
                if not isinstance(values,dict):raise ValueError('数值应为对象')
                props={p['identifier']:p for p in self.definition['properties']}
                for k,v in values.items():
                    if k not in props:raise ValueError('点位不存在')
                    p=props[k]
                    if p['data_type']=='bool' and type(v) is not bool:raise ValueError('布尔值无效')
                    if p['data_type'] in ('int','float') and (type(v) not in (int,float) or not math.isfinite(v) or abs(v)>1e9):raise ValueError('数值无效')
                    if p['data_type']=='int' and int(v)!=v:raise ValueError('整数点位不能输入小数')
                    if p['data_type']=='enum' and v not in p.get('enum_values',[]):raise ValueError('枚举值无效')
                    if p['data_type'] in ('string','enum') and (not isinstance(v,str) or len(v)>256):raise ValueError('文本无效')
                self.overrides.update(values)
            else:raise ValueError('未知模拟场景')


class DeviceStore:
    def __init__(self,path):
        self.path=Path(path);self.lock=threading.RLock();self.revision=0
        if self.path.exists():
            data=json.loads(self.path.read_text(encoding='utf-8'));definitions=validate(data['devices']);self.revision=data.get('revision',0)
        else:definitions=[bag_definition()]
        self.definitions=definitions;self.machines=[SimulatedDevice(d) for d in definitions]
    def payload(self):
        with self.lock:return {'revision':self.revision,'devices':self.definitions}
    def update(self,data):
        with self.lock:
            if data.get('revision')!=self.revision:raise ValueError('模拟配置已变化，请刷新后重试')
            definitions=json.loads(json.dumps(self.definitions))
            action=data.get('action','save')
            if action=='delete':definitions=[d for d in definitions if d['code']!=data.get('code')]
            elif action=='import':
                incoming=validate(data.get('devices'))
                merged={d['code']:d for d in definitions};merged.update({d['code']:d for d in incoming});definitions=list(merged.values())
            elif action=='save':
                device=data.get('device');validate([device]);original=data.get('original_code')
                if original and original!=device['code']:raise ValueError('既有设备编码不能修改，请新增设备')
                if not original and any(d['code']==device['code'] for d in definitions):raise ValueError('设备编码已存在')
                definitions=[d for d in definitions if d['code']!=original]+[device]
            else:raise ValueError('未知操作')
            validate(definitions)
            self.path.parent.mkdir(parents=True,exist_ok=True);temporary=self.path.with_suffix('.tmp')
            revision=self.revision+1;temporary.write_text(json.dumps({'revision':revision,'devices':definitions},ensure_ascii=False,indent=2),encoding='utf-8');temporary.replace(self.path)
            old={m.code:m for m in self.machines};self.machines=[old[d['code']] if d['code'] in old and old[d['code']].definition==d else SimulatedDevice(d) for d in definitions]
            self.definitions=definitions;self.revision=revision
            return self.payload()
