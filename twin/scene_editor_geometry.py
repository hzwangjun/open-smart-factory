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
    'device': {'name': '通用生产设备', 'color': '#a3b1bc', 'params': {'width': [2,.2,20,.1], 'depth': [1.5,.2,20,.1], 'height': [2,.2,20,.1]}},
    'model': {'name': '已导入模型', 'color': '#a3b1bc', 'params': {'scale': [1,.01,100,.01]}},
    'map_feature': {'name':'地图图元','color':'#6387d8','params':{'height':[.05,.01,60,.01],'width':[.2,.02,10,.01]}},
}
from .industrial_geometry import SPECS, machine_shell, parts as industrial_parts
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
    if kind in ('floor','location','asrs_aisle'):
        box('body',[p['width'],p['height'],p['depth']],[0,p['height']/2,0])
        # The factory template reserves a five-metre perimeter for traffic.
        if kind == 'floor' and (node.get('navigation') or {}).get('role') == 'site' and min(p['width'], p['depth']) >= 24:
            w, d, h = p['width'], p['depth'], p['height']
            for side in (-1, 1):
                x, z = side*(w/2-3), side*(d/2-3)
                box(f'road_x_{side}', [w-2,.04,4], [0,h+.02,z], '#455c70')
                box(f'road_z_{side}', [4,.04,d-10], [x,h+.02,0], '#455c70')
                for axis, length in [('x', w), ('z', d)]:
                    count = min(24, int((length-10)/5))
                    for i in range(count):
                        a = ((i+.5)/count-.5)*(length-10)
                        size, pos = ([2,.03,.16], [a,h+.055,z]) if axis == 'x' else ([.16,.03,2], [x,h+.055,a])
                        box(f'lane_{axis}_{side}_{i}', size, pos, '#f7d283')
        if kind == 'floor' and (node.get('navigation') or {}).get('role') == 'workshop':
            w,d,h = p['width'],p['depth'],p['height']
            if min(w,d) >= 4:
                # Edge route, so a centre-line machine never blocks the marked walkway.
                stripe = min(.12, w*.014, d*.014)
                for side in (-1,1):
                    box(f'boundary_x_{side}',[w*.97,.008,stripe],[0,h+.004,side*d*.48],'#ffcb55')
                    box(f'boundary_z_{side}',[stripe,.008,d*.94],[side*w*.48,h+.004,0],'#ffcb55')
                path = min(1.2, w*.06)
                x = w*.48-path/2-stripe
                box('walkway',[path,.006,d*.93],[x,h+.003,0],'#367f85')
                for i in range(4):
                    box(f'crossing_{i}',[path*.87,.005,d*.015],[x,h+.0085,d*(.33+.033*i)],'#deedf0')
    elif kind == 'device':
        machine_shell(box,p['width'],p['depth'],p['height'])
    elif kind == 'asrs_gate':
        w,d,h = p['width'],p['depth'],p['height']
        # Leave the centre open for the generated infeed and outfeed lanes.
        for side in (-1,1):
            x = side*w*.455
            box(f'upright_{side}',[w*.09,h*.66,d],[x,h*.55,0],'#425f73')
            box(f'bollard_{side}',[w*.112,h*.22,d],[side*w*.444,h*.11,0])
            box(f'scanner_{side}',[w*.045,h*.085,d*.8],[side*w*.3875,h*.43,0],'#96d4de')
        box('header',[w,h*.12,d],[0,h*.94,0])
        for side in (-1,1):
            box(f'mark_{side}',[w*.13,h*.045,d],[side*w*.34,h*.835,0],'#e2eaf1')
    elif kind == 'building':
        w,d,h = p['width'],p['depth'],p['height']
        box('body',[w,h,d],[0,h/2,0])
        box('roof',[w+.2,.15,d+.2],[0,h+.075,0],'#385469')
        # The building outline including the eaves is shared with the 2D plan.
        strips = min(8,max(2,round(w/7)))
        span = w/strips
        for i in range(strips):
            x = (i+.5)*span-w/2
            box(f'panel_{i}',[span*.985,.09,d*.99],[x,h+.195,0],'#c0ced7')
            if i % 2 == 0:
                for side in (-1,1):
                    z = d*.245*side
                    box(f'curb_{i}_{side}',[span*.48,.085,d*.33],[x,h+.2825,z],'#415c73')
                    box(f'skylight_{i}_{side}',[span*.405,.065,d*.304],[x,h+.357,z],'#73afbc')
        # Louvered air handlers on the opaque roof strips. Avoid oversized ducts on small sheds.
        for i in range(1,strips,4):
            x = (i+.5)*span-w/2
            a, b = min(span*.62,3.6), min(d*.34,5.8)
            box(f'unit_{i}',[a,.52,b],[x,h+.5,0],'#7b95a8')
            box(f'intake_{i}',[a*.8,.04,b*.85],[x,h+.78,0],'#304d65')
            for j in range(4):
                box(f'louver_{i}_{j}',[a*.8,.06,b*.07],[x,h+.83,b*.17*(j-1.5)],'#acbdc9')
        # Keep loading doors human-scale even on multi-storey buildings.
        door_h, door_w = min(4.4,h*.51), min(4.5,w*.17)
        for side in (-1,1):
            box(f'plinth_{side}',[.06,min(.55,h*.14),d],[side*(w/2+.03),min(.275,h*.07),0],'#536d82')
            tiers = min(4,max(1,round(h/5)))
            for tier in range(tiers):
                y = h*(tier+.72)/tiers
                band = h*.21/tiers
                box(f'window_{side}_{tier}',[w*.94,band,.04],[0,y,side*(d/2+.02)],'#254d66')
                box(f'side_{side}_{tier}',[.04,band,d*.94],[side*(w/2+.02),y,0],'#376980')
            for j in range(1,6):
                offset = j/6-.5
                box(f'mullion_{side}_{j}',[min(.18,w*.015),h*.96,.05],
                    [offset*w,h*.48,side*(d/2+.025)],'#c9d8df')
                box(f'column_{side}_{j}',[.05,h*.96,min(.18,d*.015)],
                    [side*(w/2+.025),h*.48,offset*d],'#c9d8df')
        for i in range(3):
            x = (i-1)*w*.24
            box(f'dock_{i}',[door_w,door_h,.02],[x,door_h/2,d/2+.06],'#263f55')
            box(f'shutter_{i}',[door_w*.84,door_h*.92,.015],[x,door_h*.46,d/2+.0775],'#688398')
            for j in range(3):
                box(f'slat_{i}_{j}',[door_w*.84,door_h*.02,.01],
                    [x,door_h*(j+1)*.22,d/2+.09],'#3c5d75')
            box(f'lintel_{i}',[door_w*1.08,door_h*.09,.09],[x,door_h*1.045,d/2+.05],'#f2a339')
    elif kind == 'asrs':
        cols,rows,levels=p['cols'],p['rows'],p['levels']
        style=node.get('asrs_style') or {};beam_color=style.get('beam_color','#df9f46');thickness=style.get('beam_thickness',.08)
        width=cols*p['bay_width']; depth=p['row_depth']; height=levels*p['layer_height']+.2
        reach=(rows-1)*(depth+p['aisle_width'])+depth
        box('slab',[width,.09,reach],[0,.045,0],'#657784')
        for aisle in range(rows-1):
            center=(aisle+1-rows/2)*(depth+p['aisle_width'])
            for side in (-1,1):
                box(f'guide_{aisle}_{side}',[width,.04,.04],
                    [0,.11,center+side*p['aisle_width']*.38],'#ffc45c')
        for row in range(rows):
            z=(row-(rows-1)/2)*(depth+p['aisle_width'])
            for i in range(cols+1):
                x=i*p['bay_width']-width/2
                for side in (-1,1):box(f'post_{row}_{i}_{side}',[.07,height,.07],[x,height/2,z+side*depth/2])
            box(f'cap_{row}',[width,.12,depth],[0,height-.06,z],'#425e75')
            for level in range(levels):
                y=.15+level*p['layer_height']
                box(f'deck_{row}_{level}',[width,.045,depth*.98],[0,y,z],'#8196a6')
                for end in (-1,1):
                    box(f'tie_{row}_{level}_{end}',[.065,thickness,depth],[end*width/2,y,z],beam_color)
                for side in (-1,1):box(f'beam_{row}_{level}_{side}',[width,thickness,.065],[0,.15+level*p['layer_height'],z+side*depth/2],beam_color)
            # End guards and top rails remain inside the footprint of the outer posts.
            for side in (-1,1):
                box(f'rail_{row}_{side}',[width,.09,.06],[0,height+.045,z+side*depth*.46],color)
                box(f'guard_{row}_{side}',[.09,.14,depth*.9],
                    [side*(width/2-.05),.07,z],'#f2b544')
            # Alternate end braces between successive levels. A sheared rectangular
            # section keeps this inexpensive even on a 200-column rack.
            rise = p['layer_height']
            for level in range(levels):
                delta = rise*(1 if level%2==0 else -1)
                vertices = [[sx*.022, sy*.022+sz*delta/2, sz*depth/2]
                            for sz in (-1,1) for sx,sy in ((-1,-1),(1,-1),(1,1),(-1,1))]
                faces = [[0,2,1],[0,3,2],[4,5,6],[4,6,7]]
                for i in range(4):
                    j = (i+1)%4
                    faces.extend([[i,j,j+4],[i,j+4,i+4]])
                for side in (-1,1):
                    result.append({'id':f'brace_{row}_{level}_{side}','shape':'mesh',
                        'size':[.044,rise+.044,depth],'color':'#55758b',
                        'position':[side*width/2,.15+(level+.5)*rise,z],
                        'vertices':vertices,'faces':faces})
    elif kind == 'rack':
        b,l,w,d,g = p['bays'],p['layers'],p['bay_width'],p['depth'],p['layer_height']
        total=b*w; h=l*g+.2
        # Share uninterrupted rails and decks across bays. A generated warehouse
        # can contain 144 of these local storage racks in addition to its ASRS.
        for side in (-1,1):
            box(f'foot_{side}',[total+.18,.03,.18],[0,.015,side*d/2],'#5c6978')
        box('cap',[total,.06,d],[0,h-.03,0],'#5a788d')
        for i in range(b+1):
            x=i*w-total/2
            for side in (-1,1):
                box(f'post_{i}_{side}',[.07,h,.07],[x,h/2,side*d/2])
        for k in range(l):
            y=.15+k*g
            for side in (-1,1):
                box(f'beam_{k}_{side}',[total,.08,.06],[0,y,side*d/2],'#df9f46')
            box(f'deck_{k}',[total,.035,d*.96],[0,y+.025,0],'#8a9aa6')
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
        # Edge guides and a compact drive between the legs. They stay within the
        # existing plan outline so adjacent conveyor sections still line up.
        for side in (-1,1):
            box(f'guide_{side}',[length,.048,.04],[0,height+.015,side*width/2],'#efaf48')
        box('motor',[min(.52,length*.27),height*.31,width*.68],
            [-length*.29,height*.43,0],'#304b62')
        box('motor_end',[min(.23,length*.15),height*.24,width*.19],
            [-length*.29,height*.43,width*.43],'#5488a0')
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
