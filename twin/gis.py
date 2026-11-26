"""Bounded local-metre GIS documents shared by editing, GLB and publication."""
import copy
import math
import re

import numpy as np
from django.db.models import Q
from rest_framework.exceptions import ValidationError

# 图层（layer）的校验规则在 ``twin/layers.py``，与组态图（``twin/process.py``）共用一份。
#
# 为什么不是各写一份（这里原本就是各写一份）：两边说的其实是同一件事 ——
# 一个图层就是「显隐 / 锁定 / 观众可见（audience）/ 不透明度」这四个属性，
# 判据是**共用"没有单位、没有形态差异"的东西，不共用"带单位/带形状约定"的东西**。
# 分叉过一次的后果是：``gis`` 的白名单不收 ``audience``，而 ``process`` 收，
# 于是**同一份 layers 数组过两个校验器，一个过、一个 400**。
# 更糟的是旧 GIS 那句错误信息把"多了个键"和"id 不合法"压成同一句话
# （``图层标识须为唯一UUID``），于是报错**指着 id，而真正的原因是某个键**：
# 用户照着提示去改 id，改多少次都不会过。
# （现在"多了个键"与"id 不符合格式"分开报，两边都指着真正的原因。）
#
# 共用的是**三开关语义与额度**（32 层 / 至少一层未锁 / audience 缺省跟随 visible）；
# **不共用**的是两样东西，由下面两个参数显式声明：
#   · ``ident_re=IDENT``：GIS 的图层 id 还要当**底图校准的键**用
#     （``basemaps[i]['layer_id']`` 指着它，还要拼进前端 DOM selector），
#     所以仍然是 32 位十六进制串，这条校验**保留**；
#   · ``default_layer=GIS_DEFAULT_LAYER``：空 ``layers`` 补的那一层，
#     id 必须与前端的兜底常量一致（理由见 GIS_DEFAULT_LAYER 的注释）。
# 这两个参数都有测试钉住：``twin/tests_layers.py``。
from .layers import validate_layers

IDENT=re.compile(r'^[a-f0-9]{32}$')
COLOR=re.compile(r'^#[0-9a-fA-F]{6}$')

#: GIS 侧「空 ``layers``」时补的默认层。
#:
#: ⚠ id **必须**是 32 位十六进制串，而且**必须等于前端
#: ``static/js/scene_gis_shared.js:1`` 的 ``defaultLayer`` 常量
#: （``00000000000000000000000000000001``）。
#: 前端 ``layerFor(doc, id)`` 在 ``id`` 为空时就用那个常量兜底 ——
#: 如果后端补的是别的 id（比如组态图那层 ``default``），画面上就会出现
#: "后端说默认层叫 default、前端说默认层叫 0000…0001"：
#: 两边各自都对、合起来对不上，表现是**节点明明在，按图层过滤却找不到它**。
#: 所以这个 id 是**接口契约**，不是随手取的常量；改它必须同时改前端那个常量。
#:
#: name 取「模型」不是随手写的：前端 ``ensureGis(doc)`` 在没有 ``gis`` 时补的那一层
#: 就叫 ``{id: defaultLayer, name: '模型', visible: true, locked: false, opacity: 1}``。
#: 后端补出来的这一层要与**它**逐字段对得上（``audience`` 缺省跟随 visible=true，
#: 前端那一层没有这个键，读出来也是同一个值），否则"前端建的默认层"与
#: "后端建的默认层"会在同一个文档的两次生命周期里长得不一样。
GIS_DEFAULT_LAYER={'id':'00000000000000000000000000000001','name':'模型',
                   'visible':True,'locked':False,'audience':True,'opacity':1}


def number(value,limit=10000):
    return type(value) in (int,float) and math.isfinite(value) and abs(value)<=limit


def images_in_scope():
    from common.models import current_user
    from .models import TwinMapImage
    from .runtime_views import assets_in_scope
    return TwinMapImage.objects.filter(Q(created_by=current_user.get())|Q(drafts__asset__in=assets_in_scope())|Q(versions__asset__in=assets_in_scope())).distinct()


def validate_geometry(geometry):
    from shapely.geometry import shape
    if not isinstance(geometry,dict) or set(geometry)!={'type','coordinates'} or geometry['type'] not in ('Point','LineString','Polygon'):
        raise ValidationError('图元支持点、线和单外环多边形')
    coords=geometry['coordinates'];kind=geometry['type']
    if kind=='Polygon':
        if not isinstance(coords,list) or len(coords)!=1:raise ValidationError('当前多边形只支持一个外环')
        coords=coords[0]
    points=[coords] if kind=='Point' else coords
    if not isinstance(points,list) or not (1 if kind=='Point' else 2 if kind=='LineString' else 4)<=len(points)<=256:
        raise ValidationError('图元点数无效或超过256个点')
    if any(not isinstance(p,list) or len(p)!=2 or any(not number(v) for v in p) for p in points):raise ValidationError('坐标须为本地米制的有限数字，范围±10000米')
    try:obj=shape(geometry)
    except Exception:raise ValidationError('图元几何格式无效')
    if obj.is_empty or not obj.is_valid or (kind=='Polygon' and obj.area<.0001) or (kind=='LineString' and obj.length<.001):
        raise ValidationError('图元不能自相交、重叠退化或面积为零')
    if kind=='Polygon' and points[0]!=points[-1]:raise ValidationError('多边形外环必须闭合')
    return copy.deepcopy(geometry)


def transform_point(transform,p):
    a,b,c,d,x,z=transform;u,v=p
    return [a*u+b*v+x,c*u+d*v+z]


def validate_gis(value,nodes,asset=None):
    if value is None:raise ValidationError('地图配置须为对象')
    if not isinstance(value,dict) or set(value)-{'crs','origin','layers','basemaps'}:raise ValidationError('地图配置包含未知字段')
    result=copy.deepcopy(value)
    if result.get('crs','LOCAL_METERS')!='LOCAL_METERS':raise ValidationError('当前工程使用本地米制坐标')
    result['crs']='LOCAL_METERS'
    origin=result.get('origin')
    if origin is not None:
        if not isinstance(origin,dict) or set(origin)!={'longitude','latitude','bearing'} or not number(origin['longitude'],180) or not number(origin['latitude'],85) or not number(origin['bearing'],360):raise ValidationError('地理原点须包含有效经纬度和方向角')
    # 图层：共用规则 + GIS 自己的两份约定（id 形状仍是 32 位十六进制；空列表补
    # id 为 00000000000000000000000000000001 的「模型」层，与前端兜底常量对齐）。
    layers=validate_layers(result.get('layers'),where='gis',
                           default_layer=GIS_DEFAULT_LAYER,ident_re=IDENT)
    ids={layer['id'] for layer in layers}
    node_ids={n['id'] for n in nodes}
    for node in nodes:
        if node.get('layer_id') is not None and node['layer_id'] not in ids:raise ValidationError('组件所属图层不存在')
    basemaps=result.get('basemaps',[])
    if not isinstance(basemaps,list) or len(basemaps)>8:raise ValidationError('每个场景最多8张底图')
    seen=set();image_ids=[]
    for image in basemaps:
        if not isinstance(image,dict) or set(image)-{'id','image_id','layer_id','parent_id','transform','elevation','calibration'} or not IDENT.fullmatch(str(image.get('id',''))) or image['id'] in seen:raise ValidationError('底图配置无效')
        seen.add(image['id'])
        if type(image.get('image_id')) is not int:raise ValidationError('底图资源ID无效')
        if image.get('layer_id') not in ids or (image.get('parent_id') is not None and image['parent_id'] not in node_ids):raise ValidationError('底图所属图层或空间层级不存在')
        matrix=image.get('transform')
        if not isinstance(matrix,list) or len(matrix)!=6 or any(not number(v,100000) for v in matrix) or abs(matrix[0]*matrix[3]-matrix[1]*matrix[2])<1e-10:raise ValidationError('底图校准矩阵无效或不可逆')
        if not number(image.get('elevation',0)):raise ValidationError('底图标高无效')
        calibration=image.get('calibration')
        if calibration is not None:
            if not isinstance(calibration,dict) or set(calibration)-{'method','points','residual_m'} or calibration.get('method') not in ('distance','affine'):raise ValidationError('校准记录无效')
            if not number(calibration.get('residual_m',0),1000):raise ValidationError('校准残差无效')
            if not isinstance(calibration.get('points',[]),list) or len(calibration.get('points',[]))>20:raise ValidationError('校准控制点最多20个')
            for point in calibration.get('points',[]):
                if not isinstance(point,dict) or set(point)!={'pixel','world'} or any(not isinstance(point[k],list) or len(point[k])!=2 or any(not number(v,100000) for v in point[k]) for k in ('pixel','world')):raise ValidationError('校准控制点无效')
        image_ids.append(image['image_id'])
    allowed=images_in_scope()
    if asset is not None:
        from .models import TwinMapImage
        allowed=allowed|TwinMapImage.objects.filter(Q(drafts__asset=asset)|Q(versions__asset=asset)).distinct()
    available={i.pk:i for i in allowed.filter(pk__in=image_ids)}
    if set(image_ids)-set(available):raise ValidationError('底图资源不存在或不在可见范围内')
    for image in basemaps:
        resource=available[image['image_id']]
        if any(abs(v)>10000 for p in ([0,0],[resource.width,0],[resource.width,resource.height],[0,resource.height]) for v in transform_point(image['transform'],p)):
            raise ValidationError('校准后底图超出±10000米，请检查比例与坐标')
    result['layers']=layers;result['basemaps']=basemaps
    return result


def calibrate(data):
    method=data.get('method');points=data.get('points',[])
    if not isinstance(points,list) or not 2<=len(points)<=20:raise ValidationError('请提供2～20个控制点')
    for point in points:
        if not isinstance(point,dict) or set(point)!={'pixel','world'} or any(not isinstance(point[k],list) or len(point[k])!=2 or any(not number(v,100000) for v in point[k]) for k in ('pixel','world')):raise ValidationError('控制点须包含像素坐标和目标米制坐标')
    source=np.array([p['pixel'] for p in points],dtype=float);target=np.array([p['world'] for p in points],dtype=float)
    if method=='distance':
        if len(points)!=2:raise ValidationError('两点校准须恰好两个控制点')
        u=source[1]-source[0];v=target[1]-target[0]
        if np.linalg.norm(u)<1 or np.linalg.norm(v)<.001:raise ValidationError('两点距离过短，无法校准')
        a=float(np.dot(u,v)/np.dot(u,u));c=float((u[0]*v[1]-u[1]*v[0])/np.dot(u,u));matrix=np.array([[a,-c],[c,a]]);offset=target[0]-matrix@source[0]
    elif method=='affine':
        if len(points)<3:raise ValidationError('仿射校准至少需要3个不共线控制点')
        design=np.column_stack([source,np.ones(len(source))])
        if np.linalg.matrix_rank(design)<3 or np.linalg.cond(design)>1e10:raise ValidationError('控制点共线或过于集中，请重新选点')
        coefficients,_,_,_=np.linalg.lstsq(design,target,rcond=None);matrix=coefficients[:2].T;offset=coefficients[2]
        if abs(np.linalg.det(matrix))<1e-10:raise ValidationError('目标控制点不能共线')
    else:raise ValidationError('不支持的校准方式')
    transform=[float(matrix[0,0]),float(matrix[0,1]),float(matrix[1,0]),float(matrix[1,1]),float(offset[0]),float(offset[1])]
    residual=float(np.sqrt(np.mean(np.sum((source@matrix.T+offset-target)**2,axis=1))))
    return {'transform':transform,'calibration':{'method':method,'points':points,'residual_m':residual}}


def public_document(document):
    result=copy.deepcopy(document)
    for node in result.get('nodes',[]):node.pop('binding',None)
    return result


def image_row(image):
    return {'id':image.pk,'name':image.name,'width':image.width,'height':image.height,'size':image.size,
            'url':f'/api/v1/twin/editor/map-images/{image.pk}/file/','original_url':f'/api/v1/twin/editor/map-images/{image.pk}/file/?original=1'}
