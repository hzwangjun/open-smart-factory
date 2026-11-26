import uuid
from django.core.management.base import BaseCommand
from django.db import transaction
from twin.models import TwinModelAsset,TwinSceneDraft
from twin.scene_editor_geometry import TEMPLATES
from twin.scene_editor_views import validate_document

def node(kind,x=0,z=0,**params):
 s=TEMPLATES[kind]
 return {'id':uuid.uuid4().hex,'kind':kind,'name':s['name'],'position':[x,0,z],'rotation':0,'color':s['color'],'params':{**{k:v[0] for k,v in s['params'].items()},**params},'binding':None}
def documents():
 def floor(w,d):
  n=node('floor',width=w,depth=d);n['position'][1]=-.08;return n
 def workshop(kind):
  return [floor(42,30),node('wall',0,-15,width=42),*[node(kind,x,z) for x in (-12,-4,4,12) for z in (-7,3)],node('conveyor',0,10,length=24),node('cabinet',17,-6),*[node('column',x,-13) for x in (-18,-6,6,18)]]
 warehouse=[floor(40,30),*[node('rack',0,z,bays=6,layers=8) for z in (-7,-3,3,7)],*[node('stacker',0,z) for z in (-5,5)],node('conveyor',0,-11,length=24),node('cabinet',15,-11),node('forklift',-15,-11)]
 shipping=[floor(32,24),node('conveyor',0,0,length=15),node('forklift',-10,0),*[node('pallet',x,z) for x in (-9,-6,-3,0,3,6,9) for z in (-7,7)],node('cabinet',10,0)]
 return [('BAG','制袋生产车间',workshop('bag_machine')),('LAMINATION','淋膜复合车间',workshop('laminator')),('CNC','CNC机加工车间',workshop('cnc')),('ASRS','双巷道立体仓库',warehouse),('SHIPPING','仓储收发作业区',shipping)]
class Command(BaseCommand):
 help='安装生产车间与立库的参数化模板，保留已存在的用户修改'
 def handle(self,*args,**options):
  count=0
  for code,name,nodes in documents():
   document=validate_document({'schema':1,'name':name,'nodes':nodes})
   with transaction.atomic():
    asset,created=TwinModelAsset.objects.get_or_create(code='TEMPLATE-INDUSTRY-'+code,defaults={'name':name,'remark':'参数化布局示意；设备尺寸、工艺间距与安全要求需按现场校核'})
    if created:TwinSceneDraft.objects.create(asset=asset,is_template=True,revision=1,document=document);count+=1
  self.stdout.write(f'Installed {count} workshop templates; 5 available')
