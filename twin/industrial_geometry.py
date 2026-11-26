"""Generic dimensioned industrial visualization components; not manufacturer CAD."""
SIZE={'width':[3,.5,20,.1],'depth':[1.5,.5,12,.1],'height':[2,.5,20,.1]}
SPECS={k:{'name':name,'color':color,'params':{**SIZE,**params}} for k,name,color,params in [
('cnc','CNC加工中心','#839ba9',{}),('bag_machine','制袋机','#a4bfc0',{'width':[5,2,15,.1]}),('laminator','淋膜复合机','#7ca6b2',{'width':[7,3,20,.1],'depth':[2.5,1,8,.1]}),('stacker','立库堆垛机','#e8b24d',{'width':[2,1,5,.1],'height':[10,3,20,.1]}),('forklift','叉车','#e8b24d',{'width':[2.5,1,5,.1]}),('pallet','托盘货物','#b3946b',{'width':[1.2,.5,3,.1],'depth':[1,.5,3,.1],'height':[1,.5,3,.1]}),('cabinet','PLC控制柜','#9eafb7',{'width':[1,.5,3,.1],'depth':[.6,.5,2,.1]}),('fence','设备围栏','#e2b252',{'width':[3,1,20,.1],'depth':[.1,.05,.3,.01]}),('wall','车间隔墙','#b8c8d0',{'width':[10,1,100,.1],'depth':[.15,.05,1,.01],'height':[4,1,15,.1]}),('column','厂房立柱','#a6b4bf',{'width':[.5,.2,2,.1],'depth':[.5,.2,2,.1],'height':[6,2,20,.1]})]}
def parts(n):
 p=n['params'];w,d,h=p['width'],p['depth'],p['height'];k=n['kind'];out=[]
 def b(key,size,pos,tone=None):out.append({'id':key,'shape':'box','size':size,'position':pos,'color':tone or n['color']})
 def r(key,x,y,z,length,radius=.18):out.append({'id':key,'shape':'cylinder','size':[radius,length,0],'position':[x,y,z],'color':'#9babb7'})
 if k in ('wall','column'):b('body',[w,h,d],[0,h/2,0])
 elif k=='fence':
  for s in (-1,1):b('post'+str(s),[.06,h,.06],[s*w/2,h/2,0])
  for i in range(1,9):b('mesh'+str(i),[.015,h,.015],[-w/2+i*w/9,h/2,0],'#667e88')
  for y in (.1,h*.5,h-.1):b('rail'+str(y),[w,.03,d],[0,y,0])
 elif k=='pallet':
  for i in range(5):b('deck'+str(i),[w,.08,d/6],[0,.14,-d/2+(i+.5)*d/5])
  for x in (-w*.35,0,w*.35):b('foot'+str(x),[w*.12,.1,d],[x,.05,0])
  b('load',[w*.9,h-.2,d*.9],[0,(h+.2)/2,0],'#cbb187')
 elif k=='stacker':
  for x in (-w*.4,w*.4):b('mast'+str(x),[w*.08,h,.12],[x,h/2,0])
  b('base',[w,.15,d],[0,.15,0]);b('top',[w,.15,.2],[0,h,0]);b('carriage',[w*.8,.15,d],[0,h*.35,0],'#668599')
  for x in (-w*.2,w*.2):b('fork'+str(x),[.09,.06,d*1.4],[x,h*.35+.1,d*.2],'#5a7381')
 elif k=='forklift':
  b('chassis',[w*.65,h*.4,d],[w*.1,h*.25,0]);b('roof',[w*.45,.08,d],[w*.15,h,0])
  for z in (-d*.4,d*.4):
   b('cabin'+str(z),[.06,h*.6,.06],[w*.3,h*.7,z])
   for x in (-w*.25,w*.3):r('wheel'+str((x,z)),x,h*.12,z,.12,h*.13)
   b('fork'+str(z),[w*.45,.06,.1],[-w*.57,.15,z],'#526a79')
  b('mast',[.12,h*1.1,d*.7],[-w*.36,h*.55,0],'#4b606d')
 elif k in ('cabinet','cnc'):
  b('body',[w,h,d],[0,h/2,0]);b('window',[w*.5,h*.3,.03],[-w*.1,h*.65,d/2+.02],'#47768a');b('panel',[w*.18,h*.4,.1],[w*.35,h*.5,d/2+.07],'#28495b')
  if k=='cnc':b('base',[w,.15,d],[0,.075,0],'#526b7b')
 else:
  b('bed',[w,h*.25,d],[0,h*.25,0])
  for i in range(6 if k=='laminator' else 4):
   x=-w*.4+i*w*.8/(5 if k=='laminator' else 3)
   for s in (-1,1):b('support'+str((i,s)),[.06,h*.55,.06],[x,h*.55,s*d*.45])
   r('roller'+str(i),x,h*.78,0,d*.9,min(h*.1,.22))
  b('control',[w*.13,h*.5,.15],[w*.35,h*.55,d*.6],'#345568')
  if k=='bag_machine':b('outfeed',[w*.22,.08,d*.8],[w*.5,h*.4,0],'#658492')
 return out
