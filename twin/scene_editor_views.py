"""Editable engineering JSON is authoritative; GLB is a versioned build artifact."""
import copy
import hashlib
import json
import math
import re
import tempfile
import uuid
from pathlib import Path

from django.core.files import File
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated

from .runtime_views import PERMS, assets_in_scope, version_row, job_row
from .models import TwinModelAsset, TwinAssetVersion, TwinSceneDraft, TwinSceneDraftReference, TwinComponentBinding
from .scene_editor_geometry import TEMPLATES, LABELS, recipe
from .component_sources import objects, source_fields


# Recompile old procedural geometry on demand. Published versions are immutable.
GEOMETRY_VERSION = 2


class RevisionConflict(APIException):
    status_code=409
    default_code='editor_revision_conflict'


def validate_document(data, asset=None):
    # 顶层键白名单。`process`（组态图）与 `gis`（底图配置）是兄弟键：
    # 两者都必须**随场景一起发布**，所以只能住在 document 里，不能单独一张表。
    #
    # ⚠ 加键必须同时加这里：这份白名单是"默认拒绝"，漏加的表现不是报错而是
    # 整个文档 400 + 一句"画布工程格式无效"—— 前端第一次存组态图就失败，
    # 而错误信息指不出是哪个键的问题。所以下面每个键都应该能对上一条校验函数。
    if not isinstance(data,dict) or set(data)-{'schema','name','nodes','gis','process','logic'} or data.get('schema')!=1:
        raise ValidationError('画布工程格式无效')
    try:
        if len(json.dumps(data,allow_nan=False))>1024*1024:raise ValueError()
    except (ValueError,TypeError):raise ValidationError('画布数据无效或超过1MB')
    name=data.get('name','')
    if not isinstance(name,str) or not 1<=len(name.strip())<=128:raise ValidationError('请填写1～128字的模型名称')
    nodes=data.get('nodes')
    if not isinstance(nodes,list) or len(nodes)>256:raise ValidationError('一个画布最多256个元素')
    result={'schema':1,'name':name.strip(),'nodes':[]}; seen=set()
    from common.scope import scoped, is_all_workshops
    from mdm.models import SpaceZone, FloorLevel, Building
    requested={key:{n[key] for n in nodes if isinstance(n,dict) and type(n.get(key)) is int} for key in ('zone_ref','floor_ref','building_ref')}
    visible=scoped(SpaceZone,'workshop')
    allowed={
        'zone_ref':set(visible.filter(pk__in=requested['zone_ref']).values_list('pk',flat=True)),
        'floor_ref':set(visible.filter(floor_id__in=requested['floor_ref']).values_list('floor_id',flat=True)),
        'building_ref':set(visible.filter(floor__building_id__in=requested['building_ref']).values_list('floor__building_id',flat=True)),
    }
    if is_all_workshops():
        allowed['floor_ref']=set(FloorLevel.objects.filter(pk__in=requested['floor_ref']).values_list('pk',flat=True))
        allowed['building_ref']=set(Building.objects.filter(pk__in=requested['building_ref']).values_list('pk',flat=True))
    for raw in nodes:
        if not isinstance(raw,dict) or set(raw)-{'id','name','kind','position','rotation','scale','params','color','binding','model_version_id','behaviors','parent_id','navigation','layer_id','geometry','zone_ref','floor_ref','building_ref','detached_machine_id','asrs_rack_id','asrs_revision','asrs_style','asrs_layout','position_mapping','excluded_slots'}:
            raise ValidationError('元素包含不支持的字段')
        n=copy.deepcopy(raw); ident=n.get('id','');kind=n.get('kind')
        for key in allowed:
            if key in n and (type(n[key]) is not int or n[key] not in allowed[key]):raise ValidationError('关联空间不存在或不在可见范围内')
        if not isinstance(ident,str) or not re.fullmatch(r'[a-f0-9]{32}',ident) or ident in seen:raise ValidationError('元素标识须为唯一UUID')
        seen.add(ident)
        if kind not in TEMPLATES:raise ValidationError('不支持的元素类型')
        style=n.get('asrs_style')
        if style is not None:
            if kind!='asrs' or not isinstance(style,dict) or set(style)!={'beam_color','beam_thickness'} or not isinstance(style['beam_color'],str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',style['beam_color']) or type(style['beam_thickness']) not in (int,float) or not math.isfinite(style['beam_thickness']) or not .03<=style['beam_thickness']<=.4:raise ValidationError('立库横梁样式无效')
        if not isinstance(n.get('name'),str) or not 1<=len(n['name'].strip())<=128:raise ValidationError('元素名称最长128字')
        position=n.get('position')
        if not isinstance(position,list) or len(position)!=3 or any(type(v) not in (int,float) or not math.isfinite(v) or abs(v)>10000 for v in position):raise ValidationError('位置应为三个有限数字，单位米')
        if type(n.get('rotation')) not in (int,float) or not math.isfinite(n['rotation']) or abs(n['rotation'])>36000:raise ValidationError('旋转角度无效')
        scale=n.get('scale',[1,1,1])
        if not isinstance(scale,list) or len(scale)!=3 or any(type(v) not in (int,float) or not math.isfinite(v) or not .01<=v<=100 for v in scale):raise ValidationError('缩放比例应为三个0.01～100的数字')
        if 'scale' in n:n['scale']=scale
        if not isinstance(n.get('color'),str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',n['color']):raise ValidationError('颜色须为#RRGGBB')
        params=n.get('params');spec=TEMPLATES[kind]['params']
        if not isinstance(params,dict) or set(params)!=set(spec):raise ValidationError('模板参数不完整或包含未知参数')
        for key,(_,low,high,step) in spec.items():
            v=params[key]
            if type(v) not in (int,float) or not math.isfinite(v) or not low<=v<=high or (key in ('bays','layers','cols','rows','levels') and type(v) is not int):raise ValidationError('模板尺寸或数量超出允许范围')
        binding=n.get('binding')
        if binding:
            if not isinstance(binding,dict) or set(binding)!={'kind','id'} or binding['kind'] not in ('device','location','machine','equipment') or type(binding['id']) is not int:raise ValidationError('数据关联无效')
            if not objects(binding['kind']).filter(pk=binding['id']).exists():raise ValidationError('关联对象不存在或不在可见范围内')
        n['binding']=binding or None
        mapping=n.get('position_mapping')
        if 'position_mapping' in n:
            if not isinstance(mapping,dict) or set(mapping)!={'enabled','source','offset'} or mapping.get('enabled') is not True or not binding or binding.get('kind')!='equipment':raise ValidationError('设备位置映射必须关联 WCS 设备并明确启用')
            source=mapping.get('source')
            if not isinstance(source,str) or not 1<=len(source.strip())<=64 or any(ord(c)<32 or ord(c)==127 for c in source):raise ValidationError('位置上报来源须填写 1 至 64 个有效字符')
            offset=mapping.get('offset')
            if not isinstance(offset,list) or len(offset)!=3 or any(type(v) not in (int,float) or not math.isfinite(v) or abs(v)>10000 for v in offset):raise ValidationError('位置偏移须为三个 -10000 至 10000 米的数字')
            mapping['source']=source.strip()
        if 'asrs_rack_id' in n:
            from wms.models import AsrsRackConfig
            if kind!='asrs' or type(n['asrs_rack_id']) is not int or ('asrs_revision' in n and type(n['asrs_revision']) is not int) or not AsrsRackConfig.objects.filter(pk=n['asrs_rack_id'],is_active=True).exists():raise ValidationError('所选立库不存在、已停用或版本无效')
        elif 'asrs_revision' in n:raise ValidationError('立库版本缺少对应立库')
        if 'excluded_slots' in n:
            from wms.asrs_slot_exclusions import validate_exclusions
            rack = AsrsRackConfig.objects.filter(pk=n.get('asrs_rack_id'), is_active=True).first() if n.get('asrs_rack_id') else None
            if kind != 'asrs' or rack is None:raise ValidationError('请先关联立库再编辑格口')
            try:n['excluded_slots']=validate_exclusions(n['excluded_slots'],rack.rows,rack.cols,rack.levels,rack.depths)
            except ValueError as e:raise ValidationError(str(e)) from e
        layout=n.get('asrs_layout')
        if layout is not None:
            if kind!='asrs' or not isinstance(layout,dict) or set(layout)!={'column_reverse','row_reverse','depth_reverse','offsets'} or any(type(layout[k]) is not bool for k in ('column_reverse','row_reverse','depth_reverse')):raise ValidationError('立库方向配置无效')
            offsets=layout['offsets']
            if not isinstance(offsets,dict) or len(offsets)>200:raise ValidationError('特殊库位位置最多配置200个')
            rack=AsrsRackConfig.objects.filter(pk=n.get('asrs_rack_id'),is_active=True).first() if n.get('asrs_rack_id') else None
            if offsets and not rack:raise ValidationError('请先关联立库再调整库位位置')
            for key,offset in offsets.items():
                if not isinstance(key,str) or not re.fullmatch(r'[1-9]\d{0,5},[1-9]\d{0,5},[1-9]\d{0,5},[1-9]\d{0,5}',key):raise ValidationError('库位坐标无效')
                coord=tuple(map(int,key.split(',')))
                if any(v>limit for v,limit in zip(coord,(rack.rows,rack.cols,rack.levels,rack.depths))):raise ValidationError('库位坐标超出立库范围')
                if not isinstance(offset,list) or len(offset)!=3 or any(type(v) not in (int,float) or not math.isfinite(v) or abs(v)>10 for v in offset):raise ValidationError('相对偏移须为三个 -10 至 10 米的数字')
        detached=n.get('detached_machine_id')
        if detached is not None:
            if type(detached) is not int or binding or not objects('machine').filter(pk=detached).exists():raise ValidationError('原设备不存在、不可见或已关联其他对象')
        if kind=='map_feature':
            from .gis import validate_geometry
            n['geometry']=validate_geometry(n.get('geometry',{'type':'Point','coordinates':[0,0]}))
        elif 'geometry' in n:raise ValidationError('只有地图图元可以包含矢量几何')
        if 'navigation' in n:
            from .component_sources import validate_navigation
            n['navigation'],_=validate_navigation({'navigation':n['navigation']})
        if 'behaviors' in n:
            from .runtime_views import validate_profile
            validate_profile({'behaviors':n['behaviors']})
        if kind=='model':
            pk=n.get('model_version_id')
            if type(pk) is not int:raise ValidationError('请选择已发布模型')
            model=TwinAssetVersion.objects.filter(pk=pk,asset__in=assets_in_scope(),asset__is_active=True,status__in=('published','pending_review'),import_confirmed=True).first()
            if not model or (asset and model.asset_id==asset.pk) or not model.jobs.filter(status='succeeded').exists():raise ValidationError('模型不可用或不能引用当前资产自身')
        elif n.get('model_version_id') is not None:raise ValidationError('只有导入元素可以引用模型版本')
        result['nodes'].append(n)
    by_id={n['id']:n for n in result['nodes']}
    parents={n.get('parent_id') for n in result['nodes'] if isinstance(n.get('parent_id'),str)}
    for node in result['nodes']:
        scale=node.get('scale',[1,1,1])
        if node['id'] in parents and max(scale)-min(scale)>1e-6:
            raise ValidationError('包含子层级的对象请等比缩放；长宽高请使用尺寸参数调整')
    for node in result['nodes']:
        parent=node.get('parent_id')
        if parent is not None and (not isinstance(parent,str) or parent not in by_id):
            raise ValidationError('所属层级不存在，请重新选择')
    for node in result['nodes']:
        parent=node.get('parent_id')
        chain={node['id']}
        while parent is not None:
            if parent in chain:raise ValidationError('所属层级不能形成循环')
            chain.add(parent)
            if len(chain)>16:raise ValidationError('画布层级最多16级，请拆分精细模型')
            parent=by_id[parent].get('parent_id')
    from .gis import validate_gis
    if 'gis' in data:result['gis']=validate_gis(data['gis'],result['nodes'],asset)
    elif any(n.get('layer_id') for n in result['nodes']):raise ValidationError('请先创建图层')
    # 组态图（按工艺路线生成的 2D 骨架）：
    # 只在**传了**这个键时校验。老文档没有 process，补一个空键只会让"有没有画过组态图"
    # 这件事失去区分度（空 dict 与"没画过"在界面上长得一样）。
    if 'process' in data:
        from .process import validate_process
        result['process']=validate_process(data['process'])
    # 工艺逻辑（台账/阈值/联锁/事件）：与 process 一样**传了才校验**。
    # 老画布没有 logic，补空键会让"有没有配置过逻辑"失去区分度。
    # 校验器在 twin/logic.py，规则解释执行在前端 scene_logic.js —— 后端只管
    # "存进来的规则是不是安全、能不能读回来"，不在这里推演（三层分离见设计方案 §4.1）。
    if 'logic' in data:
        from .logic import validate_logic
        result['logic']=validate_logic(data['logic'])
    try:recipe(result)
    except ValueError as error:raise ValidationError(str(error))
    return result


def draft_row(draft):
    return {'asset_id':draft.asset_id,'revision':draft.revision,'document':draft.document,
            'compiled_revision':draft.compiled_revision,'compiled_version_id':draft.compiled_version_id}


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def site_draft(request):
    """Generate a disposable editor document from one accessible floor; never write MDM."""
    from common.scope import scoped, is_all_workshops
    from mdm.models import SpaceZone, FloorLevel
    if request.query_params.get('factory') == '1':
        return factory_site_draft()
    raw=request.query_params.get('floor_id','')
    if not raw.isdigit():raise ValidationError('请选择楼层')
    zones=list(scoped(SpaceZone,'workshop').filter(floor_id=int(raw)).select_related('floor__building').order_by('id'))
    if not zones:
        floor=FloorLevel.objects.select_related('building').filter(pk=int(raw)).first() if is_all_workshops() else None
        if not floor:raise ValidationError('该楼层没有可访问的区域')
        width=floor.building.width/1000; depth=floor.building.depth/1000
        if not .2<=width<=200 or not .2<=depth<=200:raise ValidationError('楼层尺寸超出画布支持范围')
        name=(floor.building.name+' · '+(floor.name or str(floor.level+1)+'F'))[:128]
        node={'id':uuid.uuid4().hex,'name':name,'kind':'floor','position':[width/2,0,depth/2],'rotation':0,'color':TEMPLATES['floor']['color'],'params':{'width':width,'depth':depth,'height':.08},'parent_id':None,'navigation':{'role':'site'},'binding':None,'floor_ref':floor.pk,'building_ref':floor.building_id}
        return Response({'document':validate_document({'schema':1,'name':name,'nodes':[node]}),'warnings':['该楼层尚无区域，选中楼层后可创建区域。']})
    machines=list(objects('machine').filter(space_zone_id__in=[z.pk for z in zones]).order_by('id'))
    if 1+len(zones)+len(machines)>256:raise ValidationError('该楼层元素超过256个，请分区处理')
    x0=min(z.ox for z in zones);z0=min(z.oy for z in zones)
    width=(max(z.ox+z.w for z in zones)-x0)/1000;depth=(max(z.oy+z.h for z in zones)-z0)/1000
    if width>200 or depth>200:raise ValidationError('楼层范围超过画布支持的尺寸，请分区处理')
    warnings=[];nodes=[]
    def add(kind,name,role,parent,position,params,binding=None):
        spec=TEMPLATES[kind];node={'id':uuid.uuid4().hex,'name':name[:128],'kind':kind,'position':position,'rotation':0,'color':spec['color'],'params':params,'parent_id':parent,'navigation':{'role':role},'binding':binding};nodes.append(node);return node
    floor=zones[0].floor;name=(floor.building.name+' · '+(floor.name or str(floor.level+1)+'F'))[:128]
    root=add('floor',name,'site',None,[width/2,0,depth/2],{'width':max(.2,width),'depth':max(.2,depth),'height':.08})
    root['floor_ref']=floor.pk;root['building_ref']=floor.building_id
    for zone in zones:
        w=zone.w/1000;h=zone.h/1000
        if not .2<=w<=200 or not .2<=h<=200:raise ValidationError('区域尺寸超出画布支持范围，请先调整区域')
        x=(zone.ox-x0)/1000;y=(zone.oy-z0)/1000
        parent=add('floor',zone.name,'workshop',root['id'],[x+w/2,.1,y+h/2],{'width':w,'depth':h,'height':.08})
        parent['zone_ref']=zone.pk
        for m in [m for m in machines if m.space_zone_id==zone.pk]:
            if m.pos_x is None or m.pos_y is None:warnings.append('部分设备没有位置，已使用区域中心作为示意')
            if (m.pos_w and not 200<=m.pos_w<=20000) or (m.pos_h and not 200<=m.pos_h<=20000):warnings.append('部分设备尺寸超出画布范围，已调整为示意尺寸')
            mw=max(.2,min(20,(m.pos_w or 2000)/1000));mh=max(.2,min(20,(m.pos_h or 1500)/1000))
            px=x+(m.pos_x/1000+mw/2 if m.pos_x is not None else w/2);py=y+(m.pos_y/1000+mh/2 if m.pos_y is not None else h/2)
            add('device',m.name,'device',parent['id'],[px,.2,py],{'width':mw,'depth':mh,'height':2},{'kind':'machine','id':m.pk})
    return Response({'document':validate_document({'schema':1,'name':name,'nodes':nodes}),'warnings':list(dict.fromkeys(warnings))})


def factory_site_draft():
    from common.scope import scoped
    from mdm.models import SpaceZone
    zones=list(scoped(SpaceZone,'workshop').select_related('floor__building').order_by('floor__building_id','floor__level','id'))
    if not zones: raise ValidationError('没有可访问的区域')
    machines=list(objects('machine').filter(space_zone_id__in=[z.pk for z in zones]).order_by('id'))
    buildings={z.floor.building_id:z.floor.building for z in zones}; floors={z.floor_id:z.floor for z in zones}
    if 1+len(buildings)+len(floors)+len(zones)+len(machines)>256: raise ValidationError('厂区元素超过256个，请按楼层生成')
    bounds=[]
    for b in buildings.values():
        angle=math.radians(float(b.rotation));c=math.cos(angle);s=math.sin(angle)
        for x in (-b.width/2,b.width/2):
            for y in (-b.depth/2,b.depth/2):bounds.append(((b.cx+x*c+y*s)/1000,(-b.cy+x*s-y*c)/1000))
    xmin=min(p[0] for p in bounds);xmax=max(p[0] for p in bounds)
    zmin=min(p[1] for p in bounds);zmax=max(p[1] for p in bounds)
    site_scale=max(1,(xmax-xmin)/200,(zmax-zmin)/200)
    if site_scale>100: raise ValidationError('厂区范围超过画布支持尺寸，请按楼层生成')
    nodes=[];warnings=[]
    def add(kind,name,role,parent,pos,params,binding=None,rotation=0):
        n={'id':uuid.uuid4().hex,'name':str(name)[:128],'kind':kind,'position':pos,'rotation':rotation,'color':TEMPLATES[kind]['color'],'params':params,'parent_id':parent,'navigation':{'role':role},'binding':binding};nodes.append(n);return n
    root=add('floor','厂区','site',None,[(xmax-xmin)/2,-.1,(zmax-zmin)/2],{'width':max(.2,(xmax-xmin)/site_scale),'depth':max(.2,(zmax-zmin)/site_scale),'height':.08})
    if site_scale>1:root['scale']=[site_scale,site_scale,site_scale]
    for b in buildings.values():
        w=b.width/1000;d=b.depth/1000
        if not 1<=w<=100 or not 1<=d<=100:raise ValidationError('楼栋尺寸超出画布支持范围，请按楼层生成')
        bx=b.cx/1000-xmin;bz=-b.cy/1000-zmin;rotation=float(b.rotation);angle=math.radians(rotation)
        bf=[f for f in floors.values() if f.building_id==b.pk];height=max(1,min(60,max((f.level+1)*f.height/1000 for f in bf)))
        bn=add('building',b.name,'building',root['id'],[bx,0,bz],{'width':w,'depth':d,'height':height},rotation=rotation)
        bn['building_ref']=b.pk
        for f in bf:
            y=f.level*f.height/1000; fn=add('floor',f.name or str(f.level+1)+'F','floor',bn['id'],[bx,y,bz],{'width':w,'depth':d,'height':.08},rotation=rotation)
            fn['floor_ref']=f.pk
            for z in (z for z in zones if z.floor_id==f.pk):
                zw=z.w/1000;zd=z.h/1000
                if not .2<=zw<=200 or not .2<=zd<=200:raise ValidationError('区域尺寸超出画布支持范围，请按楼层处理')
                def position(x,zv):
                    ex=x-w/2; ny=d/2-zv;return [bx+ex*math.cos(angle)+ny*math.sin(angle),-(-bz+(-ex*math.sin(angle)+ny*math.cos(angle)))]
                zx,zz=position(z.ox/1000+zw/2,z.oy/1000+zd/2)
                zn=add('floor',z.name,'workshop',fn['id'],[zx,y+.1,zz],{'width':zw,'depth':zd,'height':.08},rotation=rotation)
                zn['zone_ref']=z.pk
                for m in (m for m in machines if m.space_zone_id==z.pk):
                    if m.pos_x is None or m.pos_y is None:warnings.append('部分设备没有位置，已使用区域中心作为示意')
                    mw=max(.2,min(20,(m.pos_w or 2000)/1000));md=max(.2,min(20,(m.pos_h or 1500)/1000))
                    mx,mz=position(z.ox/1000+(m.pos_x/1000+mw/2 if m.pos_x is not None else zw/2),z.oy/1000+(m.pos_y/1000+md/2 if m.pos_y is not None else zd/2))
                    add('device',m.name,'device',zn['id'],[mx,y+.2,mz],{'width':mw,'depth':md,'height':2},{'kind':'machine','id':m.pk},rotation)
    return Response({'document':validate_document({'schema':1,'name':'厂区','nodes':nodes}),'warnings':list(dict.fromkeys(warnings))})


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def templates(request):
    return Response({'templates':TEMPLATES,'labels':LABELS,'schema':1})


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def model_options(request):
    rows=TwinAssetVersion.objects.filter(asset__in=assets_in_scope(),asset__is_active=True,
        status__in=('published','pending_review'),import_confirmed=True,jobs__status='succeeded').select_related('asset').distinct().order_by('-id')[:250]
    return Response({'items':[{'id':v.pk,'name':v.asset.name,'version_no':v.version_no,
                             'default_scale':round(min(100,max(.01,(12 if v.asset.properties.get('library',{}).get('category')=='厂房与建筑' else 2)/max(v.bbox_x,v.bbox_y,v.bbox_z,1)*1000)),4),
                             'library':v.asset.properties.get('library')} for v in rows]})


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def projects(request):
    rows=assets_in_scope().filter(is_active=True).exclude(editor_draft__is_template=True).exclude(code__startswith='LIB-KENNEY-').order_by('-updated_at')[:200]
    return Response({'items':[{'id':a.pk,'name':a.name,'is_staging':a.is_staging} for a in rows]})


@never_cache
@api_view(['GET','POST'])
@permission_classes(PERMS)
def scene_templates(request):
    if request.method=='GET':
        rows=TwinSceneDraft.objects.filter(is_template=True,asset__in=assets_in_scope(),asset__is_active=True).select_related('asset').order_by('-updated_at')[:100]
        return Response({'items':[{'id':d.pk,'name':d.document['name'],'elements':len(d.document['nodes']),
                                  'asset_id':d.asset_id} for d in rows]})
    document=validate_document(request.data.get('document'))
    if not document['nodes'] and not document.get('gis',{}).get('basemaps'):raise ValidationError('空画布不能保存为模板')
    # Templates carry visual configuration; real equipment links are chosen per instance.
    for node in document['nodes']:
        node['binding']=None
        for key in ('zone_ref','floor_ref','building_ref','detached_machine_id','asrs_rack_id','asrs_revision','position_mapping','excluded_slots'):node.pop(key,None)
        if node.get('asrs_layout'):node['asrs_layout']['offsets']={}
    with transaction.atomic():
        asset=TwinModelAsset.objects.create(code='TEMPLATE-'+uuid.uuid4().hex[:20],name=document['name'],is_staging=True,created_by=request.user)
        draft=TwinSceneDraft.objects.create(asset=asset,document=document,revision=1,is_template=True,created_by=request.user,updated_by=request.user)
        sync_references(draft)
    return Response({'id':draft.pk,'name':document['name'],'elements':len(document['nodes'])},status=201)


@never_cache
@api_view(['GET','DELETE'])
@permission_classes(PERMS)
def scene_template_detail(request,pk):
    draft=get_object_or_404(TwinSceneDraft,pk=pk,is_template=True,asset__in=assets_in_scope(),asset__is_active=True)
    if request.method=='DELETE':
        from .deletion import delete_asset
        delete_asset(draft.asset)
        return Response(status=204)
    return Response({'id':draft.pk,'name':draft.document['name'],'document':draft.document})


@never_cache
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def preview(request):
    pk=request.data.get('asset_id')
    if pk is not None and (isinstance(pk,bool) or not str(pk).isdigit()):
        raise ValidationError('资产ID无效')
    asset=get_object_or_404(assets_in_scope(),pk=pk,is_active=True) if pk is not None else None
    document=validate_document(request.data.get('document'),asset)
    result=recipe(document)
    for node in result['nodes']:
        if node['kind']=='model':
            job=TwinAssetVersion.objects.get(pk=node['model_version_id']).jobs.filter(status='succeeded').order_by('-id').first()
            node['source_z_up']=job.params.get('report',{}).get('source_format') in ('step','stp','iges','igs')
    return Response(result)


@never_cache
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def preview_values(request):
    from .component_sources import BusinessContext
    from .component_views import validate_binding
    from openplatform import quality
    document=validate_document(request.data.get('document'))
    rows=[]; pending=[]
    for node in document['nodes']:
        ref=node.get('binding')
        if not ref:continue
        obj=objects(ref['kind']).get(pk=ref['id'])
        config={'device_code':obj.code} if ref['kind']=='device' else {'business':ref}
        binding=TwinComponentBinding(**validate_binding(config))
        pending.append((node,ref,obj,binding))
    context=BusinessContext([item[3] for item in pending])
    for node,ref,obj,binding in pending:
        if ref['kind']=='device':
            values={p.identifier:quality.point_payload(obj,p) for p in obj.datapoints.all()}
        else:
            _,data=context.read(binding)
            values={k:{'value':v,'stale':False} for k,v in data.items()}
            for key,value in context.point_values(binding).items():
                values.setdefault(key,value)
        rows.append({'id':node['id'],'values':values})
    return Response({'nodes':rows})


@api_view(['POST'])
@permission_classes(PERMS)
def create(request):
    document=validate_document(request.data.get('document'))
    with transaction.atomic():
        asset=TwinModelAsset.objects.create(code='CANVAS-'+uuid.uuid4().hex[:20],name=document['name'],is_staging=True,created_by=request.user)
        draft=TwinSceneDraft.objects.create(asset=asset,document=document,revision=1,created_by=request.user,updated_by=request.user)
        sync_references(draft)
    return Response(draft_row(draft),status=201)


def sync_references(draft):
    ids={n['model_version_id'] for n in draft.document['nodes'] if n['kind']=='model'}
    draft.model_references.exclude(version_id__in=ids).delete()
    existing=set(draft.model_references.values_list('version_id',flat=True))
    TwinSceneDraftReference.objects.bulk_create([TwinSceneDraftReference(draft=draft,version_id=pk) for pk in ids-existing])
    draft.map_images.set({b['image_id'] for b in draft.document.get('gis',{}).get('basemaps',[])})


@never_cache
@api_view(['GET','PUT'])
@permission_classes(PERMS)
def draft_detail(request,pk):
    asset=get_object_or_404(assets_in_scope(),pk=pk,is_active=True)
    if request.method=='GET':
        draft=TwinSceneDraft.objects.filter(asset=asset).first()
        if draft:
            if draft.is_template:return Response({**draft_row(draft),'asset_id':None,'forked':True,'revision':0})
            return Response(draft_row(draft))
        base=asset.versions.filter(status__in=('published','pending_review'),import_confirmed=True,jobs__status='succeeded').order_by('-id').first()
        document={'schema':1,'name':asset.name,'nodes':[]}
        if base:
            document['name']=(asset.name[:120]+' · 场景')[:128]
            document['nodes']=[{'id':uuid.uuid4().hex,'name':asset.name,'kind':'model','position':[0,0,0],
                               'rotation':0,'color':TEMPLATES['model']['color'],'params':{'scale':1},'binding':None,'model_version_id':base.pk}]
        return Response({'asset_id':None if base else pk,'forked':bool(base),'revision':0,'compiled_revision':0,'compiled_version_id':None,'document':document})
    with transaction.atomic():
        TwinModelAsset.objects.filter(pk=pk).update(updated_at=F('updated_at'))
        TwinModelAsset.objects.select_for_update().get(pk=pk)
        draft,_=TwinSceneDraft.objects.get_or_create(asset=asset,defaults={'created_by':request.user})
        draft=TwinSceneDraft.objects.select_for_update().get(pk=draft.pk)
        if type(request.data.get('revision')) is not int or request.data['revision']!=draft.revision:raise RevisionConflict('画布已被其他操作修改，请重新打开后再编辑')
        draft.document=validate_document(request.data.get('document'),asset)
        draft.revision+=1;draft.updated_by=request.user;draft.save();sync_references(draft)
        if asset.name!=draft.document['name']:
            asset.name=draft.document['name'];asset.save(update_fields=['name','updated_at'])
    return Response(draft_row(draft))


def build_glb(document,path):
    import numpy as np
    import trimesh
    from . import storage
    scene=trimesh.Scene(); metadata={}; cache={}; imports={}; placed_faces=0; placed_nodes=0; source_bytes=0
    matrices={}
    for node in document['nodes']:
        matrix=trimesh.transformations.rotation_matrix(math.radians(node['rotation']),[0,1,0]);matrix[:3,3]=node['position']
        matrix[:3,:3]=matrix[:3,:3]@np.diag(node.get('scale',[1,1,1]))
        matrices[node['id']]=matrix
    for node in recipe(document)['nodes']:
        anchor='canvas_'+node['id'];parent=node.get('parent_id');matrix=matrices[node['id']]
        # Editor coordinates remain world-space; reparenting must preserve placement.
        local=np.linalg.inv(matrices[parent])@matrix if parent else matrix
        scene.graph.update(frame_to=anchor,frame_from='canvas_'+parent if parent else 'world',matrix=local)
        metadata[anchor]={'cad_name':node['name'],'canvas_id':node['id'],'canvas_kind':node['kind'],'canvas_elevation':node['position'][1]}
        if node.get('asrs_rack_id'):metadata[anchor]['asrs_rack_id']=node['asrs_rack_id'];metadata[anchor]['asrs_revision']=node['asrs_revision']
        if node['kind']=='model':
            version=TwinAssetVersion.objects.get(pk=node['model_version_id']);job=version.jobs.filter(status='succeeded').order_by('-id').first()
            if version.pk not in imports:
                source=storage.abs_path(job.output_object_key)
                source_bytes+=source.stat().st_size
                if source_bytes>100*1024*1024:raise ValidationError('引用模型合计超过100MB，请先轻量化或分区建模')
                imported=trimesh.load_scene(source,file_type='glb',resolver={},process=False)
                imports[version.pk]=imported
            imported=imports[version.pk]
            placed_faces+=sum(len(imported.geometry[imported.graph.get(n)[1]].faces) for n in imported.graph.nodes_geometry)
            placed_nodes+=len(imported.graph.nodes)
            if placed_faces>500000 or placed_nodes>7500:raise ValidationError('引用模型实例超过展示预算，请分区生成')
            correction=np.diag([node['params']['scale']]*3+[1.])
            if job.params.get('report',{}).get('source_format') in ('step','stp','iges','igs'):correction=correction@trimesh.transformations.rotation_matrix(-math.pi/2,[1,0,0])
            import_root=anchor+'_source'
            scene.graph.update(frame_to=import_root,frame_from=anchor,matrix=correction)
            frames={name:anchor+'_import_'+hashlib.sha1(str(name).encode()).hexdigest()[:16] for name in imported.graph.nodes}
            frames[imported.graph.base_frame]=import_root
            for parent,name,attributes in imported.graph.to_edgelist():
                geometry=attributes.get('geometry');kwargs={}
                if geometry:
                    shared=f'import_{version.pk}_{geometry}'
                    if shared not in scene.geometry:scene.geometry[shared]=imported.geometry[geometry]
                    kwargs['geometry']=shared
                frame=frames[name]
                scene.graph.update(frame_to=frame,frame_from=frames[parent],matrix=attributes.get('matrix',np.eye(4)),**kwargs)
                metadata[frame]={'cad_name':imported.graph.transforms.node_data.get(name,{}).get('metadata',{}).get('cad_name',str(name))}
        else:
            for part in node['parts']:
                shape=part['shape'];size=part['size'];key=(shape,json.dumps([part.get('vertices'),part.get('faces')]) if shape=='mesh' else tuple(size),part['color'])
                if key not in cache:
                    mesh=trimesh.Trimesh(vertices=part['vertices'],faces=part['faces'],process=False) if shape=='mesh' else trimesh.creation.box(size) if shape=='box' else trimesh.creation.cylinder(radius=size[0],height=size[1],sections=12)
                    mesh.visual=trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(baseColorFactor=[*bytes.fromhex(part['color'][1:]),255],metallicFactor=.15,roughnessFactor=.65))
                    geom='shared_'+str(len(cache));scene.geometry[geom]=mesh;cache[key]=geom
                frame=anchor+'_'+part['id'];scene.graph.update(frame_to=frame,frame_from=anchor,matrix=trimesh.transformations.translation_matrix(part['position']),geometry=cache[key])
                metadata[frame]={'cad_name':part['id']}
    from .gis_geometry import append_basemaps
    append_basemaps(scene,document,metadata,matrices)
    if not scene.geometry:raise ValidationError('请先拖入元素、绘制图元或导入底图')
    triangles=sum(len(scene.geometry[scene.graph.get(n)[1]].faces) for n in scene.graph.nodes_geometry)
    if triangles>500000 or len(scene.graph.nodes)>9500:raise ValidationError('生成场景超过50万面或9500节点，请分区生成')
    def annotate(tree):
        tree.setdefault('extras',{})['editor_document_sha256']=hashlib.sha256(json.dumps(document,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        for n in tree.get('nodes',[]):n.setdefault('extras',{}).update(metadata.get(n.get('name'),{}))
    raw=scene.export(file_type='glb',tree_postprocessor=annotate)
    if len(raw)>100*1024*1024:raise ValidationError('生成文件超过100MB，请分区生成')
    path.write_bytes(raw)
    return triangles


@api_view(['POST'])
@permission_classes(PERMS)
def compile_draft(request,pk):
    from .import_service import upload_model
    from django.utils import timezone
    asset=get_object_or_404(assets_in_scope(),pk=pk,is_active=True)
    draft=get_object_or_404(TwinSceneDraft,asset=asset)
    expected=request.data.get('revision')
    if type(expected) is not int or expected!=draft.revision:
        raise RevisionConflict('画布已变化，请保存最新版本后再生成')
    document=validate_document(draft.document,asset)
    from wms.models import AsrsRackConfig
    from .asrs_component import snapshot_for_node
    asrs_snapshots={}
    for node in document['nodes']:
        if node.get('asrs_rack_id'):
            rack=AsrsRackConfig.objects.get(pk=node['asrs_rack_id'],is_active=True)
            if rack.revision!=node.get('asrs_revision'):raise RevisionConflict('立库参数已变化，请在画布中重新载入立库参数后生成')
            try:asrs_snapshots[node['id']]=snapshot_for_node(rack,node)
            except ValueError as e:raise RevisionConflict(str(e)) from e
    def response(version,status=200):
        return Response({'version':version_row(version),'job':job_row(version.jobs.order_by('-id').first())},status=status)
    if draft.compiled_version_id and draft.compiled_revision==expected:
        last = draft.compiled_version.jobs.order_by('-id').first()
        if (last and last.params.get('geometry_version') == GEOMETRY_VERSION
                and last.params.get('asrs_snapshots', {}) == asrs_snapshots):
            return response(draft.compiled_version)
    # Geometry generation must not hold a database read transaction. SQLite cannot
    # upgrade a stale reader while the conversion worker is writing another job.
    with tempfile.TemporaryDirectory() as folder:
        path=Path(folder)/'canvas.glb';build_glb(document,path)
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        with transaction.atomic():
            # Start with a write, then recheck the revision under the write lock.
            if not TwinSceneDraft.objects.filter(pk=draft.pk,revision=expected).update(updated_at=timezone.now()):
                raise RevisionConflict('生成期间画布已修改，请保存后重新生成')
            draft=TwinSceneDraft.objects.select_for_update().get(pk=draft.pk)
            asset=TwinModelAsset.objects.select_for_update().get(pk=asset.pk)
            for snapshot in asrs_snapshots.values():
                if not AsrsRackConfig.objects.select_for_update().filter(pk=snapshot['rack_id'],revision=snapshot['revision'],is_active=True).exists():raise RevisionConflict('生成期间立库参数已变化，请重新载入')
            existing=asset.versions.filter(file_sha256=digest).exclude(status='deprecated').first()
            if existing:
                draft.compiled_revision=expected;draft.compiled_version=existing;draft.save()
                return response(existing)
            number=1
            while asset.versions.filter(version_no=f'v{number}').exists():number+=1
            with path.open('rb') as stream:
                version,job=upload_model(asset,File(stream,name='canvas.glb'),f'v{number}',request.user,{'units':'m','model_scope':'scene','target_triangles':500000,'defer_import':True})
            job.params={**job.params,'geometry_version':GEOMETRY_VERSION,'editor_document':document,'editor_revision':expected,'asrs_snapshots':asrs_snapshots};job.save(update_fields=['params','updated_at'])
            version.map_images.set(draft.map_images.all())
            draft.compiled_revision=expected;draft.compiled_version=version;draft.save()
        return response(version,status=201)


def apply_bindings(version,job,user):
    from .component_views import validate_binding
    document=job.params.get('editor_document')
    if not document:return
    validate_document(document,version.asset)
    components={c.path.rsplit('/',1)[-1]:c for c in version.components.all()}
    for node in document['nodes']:
        binding=node.get('binding')
        navigation=node.get('navigation',{})
        if not binding and not navigation:continue
        component=components.get('canvas_'+node['id'])
        if not component:raise ValidationError('生成后绑定锚点缺失，请重新生成')
        config={'navigation':navigation}
        obj=objects(binding['kind']).get(pk=binding['id']) if binding else None
        if binding and binding['kind']=='device':
            config.update({'device_code':obj.code,'mappings':{p.identifier:p.identifier for p in obj.thing_model.leaf_properties()}})
        elif binding:config.update({'business':binding,'mappings':{f['identifier'].removeprefix('business.'):f['identifier'] for f in source_fields(binding['kind'])}})
        config['behaviors']=node.get('behaviors',[])
        TwinComponentBinding.objects.update_or_create(component=component,defaults={**validate_binding(config,component),'created_by':user,'updated_by':user})
