"""Canonical, bounded procedural templates used by preview and GLB compilation."""
import math


TEMPLATES = {
    'floor': {'name': '地面 / 区域', 'color': '#8494a7', 'params': {'width': [20,.2,200,.1], 'depth': [12,.2,200,.1], 'height': [.08,.02,2,.01]}},
    'building': {'name': '厂房', 'color': '#9cb6ca', 'params': {'width': [12,1,100,.1], 'depth': [8,1,100,.1], 'height': [5,1,60,.1]}},
    'asrs_aisle': {'name':'立库巷道', 'color':'#607d8b', 'params':{'width':[2,.5,20,.1], 'depth':[12,1,200,.1], 'height':[.04,.02,.5,.01]}},
    'asrs_gate': {'name':'出入口标识', 'color':'#10a37f', 'params':{'width':[2,.3,20,.1], 'depth':[.3,.1,5,.1], 'height':[2.5,.5,10,.1]}},
    'asrs': {'name': '参数化立库', 'color': '#367d9b', 'params': {'cols': [68,1,200,1], 'rows': [4,1,8,1], 'levels': [12,1,30,1], 'bay_width': [1.2,.5,5,.1], 'row_depth': [1.2,.4,4,.1], 'layer_height': [1,.3,10,.1], 'aisle_width': [1.5,.5,8,.1]}},
    'rack': {'name': '货架', 'color': '#367d9b', 'params': {'bays': [4,1,16,1], 'layers': [5,1,16,1], 'bay_width': [2.4,.5,5,.1], 'depth': [1.2,.4,4,.1], 'layer_height': [1,.3,3,.1]}},
    'conveyor': {'name': '滚筒输送线', 'color': '#748c9e', 'params': {'length': [6,1,40,.1], 'width': [1,.3,3,.1], 'height': [.8,.3,2,.1], 'spacing': [.25,.12,.6,.01]}},
    'location': {'name': '库位', 'color': '#65aec0', 'params': {'width': [1.1,.2,5,.1], 'depth': [1.1,.2,5,.1], 'height': [.06,.02,2,.01]}},
    'device': {'name': '设备占位体', 'color': '#a3b1bc', 'params': {'width': [2,.2,20,.1], 'depth': [1.5,.2,20,.1], 'height': [2,.2,20,.1]}},
    'model': {'name': '已导入模型', 'color': '#a3b1bc', 'params': {'scale': [1,.01,100,.01]}},
    'map_feature': {'name':'地图图元','color':'#6387d8','params':{'height':[.05,.01,60,.01],'width':[.2,.02,10,.01]}},
}
from .industrial_geometry import SPECS, parts as industrial_parts
TEMPLATES.update(SPECS)

LABELS = {'cols':'列数','rows':'排数','levels':'层数','row_depth':'单排深度','aisle_width':'排间距','width':'宽度','depth':'深度','height':'高度','length':'长度','bays':'列数','layers':'层数',
          'bay_width':'每列跨度','layer_height':'层间距','spacing':'滚筒间距','scale':'比例'}


def parts(node):
    if node['kind']=='map_feature':
        from .gis_geometry import vector_parts
        return vector_parts(node)
    p = node['params']; kind = node['kind']; color = node['color']; result = []
    if kind in SPECS:return industrial_parts(node)
    def box(key, size, position, tone=color):
        result.append({'id':key,'shape':'box','size':size,'position':position,'color':tone})
    if kind in ('floor','location','device','asrs_aisle','asrs_gate'):
        box('body',[p['width'],p['height'],p['depth']],[0,p['height']/2,0])
        if kind == 'device':
            box('cabinet',[p['width']*.25,p['height']*.55,.15],[p['width']*.28,p['height']*.5,p['depth']/2+.075],'#426b87')
    elif kind == 'building':
        w,d,h = p['width'],p['depth'],p['height']
        box('body',[w,h,d],[0,h/2,0]); box('roof',[w+.2,.15,d+.2],[0,h+.075,0],'#637d93')
        for side in (-1,1):
            box('window'+str(side),[w*.8,.65,.04],[0,h*.65,side*(d/2+.025)],'#47728a')
        box('door',[w*.2,h*.55,.04],[0,h*.275,d/2+.03],'#526b7d')
    elif kind == 'asrs':
        cols,rows,levels=p['cols'],p['rows'],p['levels']
        style=node.get('asrs_style') or {};beam_color=style.get('beam_color','#df9f46');thickness=style.get('beam_thickness',.08)
        width=cols*p['bay_width']; depth=p['row_depth']; height=levels*p['layer_height']+.2
        for row in range(rows):
            z=(row-(rows-1)/2)*(depth+p['aisle_width'])
            for i in range(cols+1):
                x=i*p['bay_width']-width/2
                for side in (-1,1):box(f'post_{row}_{i}_{side}',[.07,height,.07],[x,height/2,z+side*depth/2])
            for level in range(levels):
                for side in (-1,1):box(f'beam_{row}_{level}_{side}',[width,thickness,.06],[0,.15+level*p['layer_height'],z+side*depth/2],beam_color)
    elif kind == 'rack':
        b,l,w,d,g = p['bays'],p['layers'],p['bay_width'],p['depth'],p['layer_height']
        total=b*w; h=l*g+.2
        for i in range(b+1):
            x=i*w-total/2
            for side in (-1,1):
                box(f'post_{i}_{side}',[.07,h,.07],[x,h/2,side*d/2])
                box(f'foot_{i}_{side}',[.18,.03,.18],[x,.015,side*d/2],'#5c6978')
            box(f'tie_{i}',[.05,.05,d],[x,h-.1,0])
        for k in range(l):
            y=.15+k*g
            for i in range(b):
                x=(i+.5)*w-total/2
                for side in (-1,1):box(f'beam_{i}_{k}_{side}',[w,.08,.06],[x,y,side*d/2],'#df9f46')
                for side in (-1,1):box(f'support_{i}_{k}_{side}',[.04,.035,d],[x+side*w*.25,y+.04,0],'#8a9aa6')
    elif kind == 'conveyor':
        length,width,height,spacing=p['length'],p['width'],p['height'],p['spacing']
        for side in (-1,1):box(f'rail_{side}',[length,.12,.06],[0,height-.08,side*width/2])
        for i in range(max(2,math.ceil(length/spacing))):
            x=-length/2+.1+i*(length-.2)/(max(2,math.ceil(length/spacing))-1)
            result.append({'id':f'roller_{i}','shape':'cylinder','size':[.045,width-.08,0],
                           'position':[x,height,0],'color':'#b4c0ca'})
        for i in range(max(2,math.ceil(length/2))):
            x=-length/2+.2+i*(length-.4)/(max(2,math.ceil(length/2))-1)
            for side in (-1,1):box(f'leg_{i}_{side}',[.06,height-.1,.06],[x,(height-.1)/2,side*width*.42])
    return result


def recipe(document):
    nodes=[]; triangles=0
    for node in document['nodes']:
        geometry=parts(node)
        triangles += sum(len(p['faces']) if p['shape']=='mesh' else 48 if p['shape']=='cylinder' else 12 for p in geometry)
        nodes.append({**node,'parts':geometry})
    if sum(len(n['parts'])+1 for n in nodes)>7500 or triangles>450000:
        raise ValueError('画布超过当前展示预算，请按车间或库区拆分')
    return {'nodes':nodes,'triangles':triangles,'units':'m','up_axis':'Y'}
