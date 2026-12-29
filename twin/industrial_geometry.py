"""Generic dimensioned industrial visualization components; not manufacturer CAD."""
SIZE={'width':[3,.5,20,.1],'depth':[1.5,.5,12,.1],'height':[2,.5,20,.1]}
SPECS={k:{'name':name,'color':color,'params':{**SIZE,**params}} for k,name,color,params in [
('cnc','CNC加工中心','#839ba9',{}),('bag_machine','制袋机','#a4bfc0',{'width':[5,2,15,.1]}),('laminator','淋膜复合机','#7ca6b2',{'width':[7,3,20,.1],'depth':[2.5,1,8,.1]}),('stacker','立库堆垛机','#e8b24d',{'width':[2,1,5,.1],'height':[10,3,20,.1]}),('forklift','叉车','#e8b24d',{'width':[2.5,1,5,.1]}),('pallet','托盘货物','#b3946b',{'width':[1.2,.5,3,.1],'depth':[1,.5,3,.1],'height':[1,.5,3,.1]}),('cabinet','PLC控制柜','#9eafb7',{'width':[1,.5,3,.1],'depth':[.6,.5,2,.1]}),('fence','设备围栏','#e2b252',{'width':[3,1,20,.1],'depth':[.1,.05,.3,.01]}),('wall','车间隔墙','#b8c8d0',{'width':[10,1,100,.1],'depth':[.15,.05,1,.01],'height':[4,1,15,.1]}),('column','厂房立柱','#a6b4bf',{'width':[.5,.2,2,.1],'depth':[.5,.2,2,.1],'height':[6,2,20,.1]})]}


def machine_shell(box, w, d, h, *, cnc=False):
    # The front panel accounts for the exact overhang in planFootprint().
    face = d / 2
    panel = .12 if cnc else .15
    steel, trim = '#344c60', '#183549'
    box('base', [w*.94, h*.12, d*.93], [0, h*.06, 0], steel)
    box('body', [w, h*.72, d], [0, h*.56, 0])
    box('trim', [w, h*.08, d], [0, h*.16, 0], trim)
    box('sill', [w*.65, h*.105, panel*.3], [-w*.15, h*.26, face+panel*.15], steel)
    box('frame', [w*.59, h*.48, panel*.23], [-w*.15, h*.59, face+panel*.12], trim)
    box('window' if cnc else 'glass', [w*.52, h*.40, panel*.08],
        [-w*.15, h*.59, face+panel*.27], '#376981')
    box('reflection', [w*.52, h*.06, panel*.08], [-w*.15, h*.72, face+panel*.35], '#588ba0')
    box('slide', [w*.022, h*.48, panel*.15], [-w*.15, h*.59, face+panel*.46], '#a4c2cf')
    box('panel' if cnc else 'cabinet', [w*.255, h*.57, panel*.86], [w*.31, h*.57, face+panel*.43], steel)
    box('display', [w*.19, h*.17, panel*.14], [w*.31, h*.71, face+panel*.93], '#72cad0')
    box('keypad', [w*.19, h*.10, panel*.14], [w*.31, h*.52, face+panel*.93], '#a8bece')
    box('emergency_stop', [w*.048, h*.05, panel*.14], [w*.24, h*.38, face+panel*.93], '#e85a42')
    box('cap', [w*.97, h*.05, d*.96], [0, h*.945, 0], steel)
    box('service_cover', [w*.49, h*.03, d*.82], [-w*.21, h*.985, 0], '#bfd1db')
    box('vent', [w*.32, h*.02, d*.65], [w*.26, h*.98, 0], trim)
    for i in range(3):
        box(f'fin_{i}', [w*.29, h*.01, d*.055], [w*.26, h*.995, (i-1)*d*.17], '#8da6b5')


def parts(n):
    p = n['params']
    w, d, h = p['width'], p['depth'], p['height']
    k = n['kind']
    out = []

    def b(key, size, pos, tone=None):
        out.append({'id': key, 'shape': 'box', 'size': size, 'position': pos, 'color': tone or n['color']})

    def r(key, x, y, z, length, radius, tone='#9babb7'):
        out.append({'id': key, 'shape': 'cylinder', 'size': [radius, length, 0],
                    'position': [x, y, z], 'color': tone})

    steel, graphite = '#536e80', '#21394c'
    if k in ('wall', 'column'):
        b('body', [w,h,d], [0,h/2,0])
    elif k == 'fence':
        for s in (-1,1):
            b('post'+str(s), [.06,h,.06], [s*w/2,h/2,0])
        for i in range(1,9):
            b('mesh'+str(i), [.015,h,.015], [-w/2+i*w/9,h/2,0], '#667e88')
        for y in (.1,h*.5,h-.1):
            b('rail'+str(y), [w,.03,d], [0,y,0])
    elif k == 'pallet':
        for i in range(5):
            b('deck'+str(i), [w,.08,d/6], [0,.14,-d/2+(i+.5)*d/5])
        for x in (-w*.35,0,w*.35):
            b('foot'+str(x), [w*.12,.1,d], [x,.05,0])
        b('load', [w*.9,h-.2,d*.9], [0,(h+.2)/2,0], '#cbb187')
        for s in (-1,1):
            b(f'strap_{s}', [w*.035,h-.19,d*.91], [w*.25*s,(h+.19)/2,0], steel)
        b('label', [w*.21,h*.15,d*.01], [0,h*.65,d*.455], '#ecede4')
    elif k == 'stacker':
        # Rails, drive unit and fork carriage travel as one WCS device.
        b('base', [w,.15,d], [0,.17,0])
        b('track', [w,.095,d*.39], [0,.0475,0], graphite)
        b('top', [w,.15,d*.38], [0,h-.075,0])
        for s in (-1,1):
            x = w*.4*s
            b(f'mast_{s}', [w*.08,h-.15,d*.19], [x,(h-.15)/2,0])
            b(f'slide_{s}', [w*.025,h-.3,d*.05], [x,h/2,d*.11], steel)
            b(f'guide_{s}', [w*.12,h*.12,d*.25], [x,h*.35,0], graphite)
            b(f'fork_{s}', [w*.065,.06,d*1.4], [s*w*.2,h*.35+.105,d*.2], graphite)
            b(f'tip_{s}', [w*.067,.065,d*.07], [s*w*.2,h*.35+.105,d*.865], '#ffb12b')
        b('carriage', [w*.8,.15,d], [0,h*.35,0], steel)
        b('drive', [w*.34,.22,d*.32], [w*.18,.355,d*.25], graphite)
        b('enclosure', [w*.16,.36,d*.42], [-w*.35,.425,-d*.27], '#a4bdcd')
    elif k == 'forklift':
        b('chassis', [w*.65,h*.34,d*.8], [w*.1,h*.29,0])
        b('counterweight', [w*.19,h*.15,d*.93], [w*.32,h*.535,0])
        b('grille', [w*.02,h*.11,d*.68], [w*.415,h*.53,0], graphite)
        b('roof', [w*.45,h*.056,d], [w*.06,h*.972,0], graphite)
        b('seat', [w*.18,h*.06,d*.51], [w*.09,h*.505,0], steel)
        b('seatback', [w*.04,h*.21,d*.51], [w*.16,h*.62,0], graphite)
        radius = min(w*.13, h*.15)
        for s in (-1,1):
            for i,x in enumerate((-.15*w,.25*w)):
                b(f'cabin_{s}_{i}', [w*.03,h*.52,d*.045], [x,h*.72,s*d*.41], graphite)
            for i,x in enumerate((-.21*w,.28*w)):
                r(f'wheel_{s}_{i}', x,radius,s*d*.417,d*.164,radius, '#26343f')
                r(f'hub_{s}_{i}', x,radius,s*d*.495,d*.01,radius*.55, '#a5bbc8')
            b(f'fork_{s}', [w*.45,h*.035,d*.09], [-w*.57,h*.07,s*d*.27], steel)
            b(f'mast_{s}', [w*.055,h,d*.065], [-w*.33,h*.5,s*d*.29], graphite)
        for i,y in enumerate((.12,.42,.95)):
            b(f'tie_{i}', [w*.05,h*.05,d*.6], [-w*.33,h*y,0], steel)
    elif k == 'cnc':
        machine_shell(b, w, d, h, cnc=True)
    elif k == 'cabinet':
        b('body', [w,h,d], [0,h/2,0])
        b('window', [w*.5,h*.3,.03], [-w*.1,h*.65,d/2+.02], '#47768a')
        b('panel', [w*.18,h*.4,.1], [w*.35,h*.5,d/2+.07], '#28495b')
    else:
        b('bed', [w,h*.25,d], [0,h*.25,0])
        count = 6 if k=='laminator' else 4
        for i in range(count):
            x = -w*.4+i*w*.8/(count-1)
            for s in (-1,1):
                b(f'support_{i}_{s}', [.06,h*.55,.06], [x,h*.55,s*d*.45])
            r('roller'+str(i), x,h*.78,0,d*.9,min(h*.1,.22))
        b('control', [w*.13,h*.5,.15], [w*.35,h*.55,d*.6], '#345568')
        if k=='bag_machine':
            b('outfeed', [w*.22,.08,d*.8], [w*.5,h*.4,0], '#658492')
    return out
