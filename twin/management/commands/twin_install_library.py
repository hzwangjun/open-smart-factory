"""Install the reviewed, bundled CC0 industrial component library, idempotently."""
import hashlib
import json
import tempfile
import uuid
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from twin import storage
from twin.conversion import convert
from twin.glb_inspect import inspect_glb
from twin.models import TwinModelAsset, TwinAssetVersion, TwinAssetComponent, TwinLightweightJob, TwinSceneDraft
from twin.scene_editor_geometry import TEMPLATES
from twin.scene_editor_views import sync_references


class Command(BaseCommand):
    help='安装随项目分发的 Kenney CC0 工业组件及三个场景模板；重复执行不会覆盖用户内容'

    def handle(self,*args,**options):
        root=Path(settings.BASE_DIR)/'twin_library'
        manifest=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
        installed={};added=0
        for item in manifest['models']:
            source=(root/item['file']).resolve()
            if not source.is_relative_to(root.resolve()) or hashlib.sha256(source.read_bytes()).hexdigest()!=item['sha256']:
                raise CommandError('组件源文件校验失败：'+item['name'])
            code='LIB-KENNEY-'+item['id']
            version=TwinAssetVersion.objects.filter(asset__code=code,status='published',file_sha256=item['sha256']).first()
            if version:
                installed[item['id']]=version
                continue
            with tempfile.TemporaryDirectory() as folder:
                output=Path(folder)/'render.glb';report=convert(source,output,target=30000,units='m')
                check=inspect_glb(output.read_bytes())
                if not check['ok']:raise CommandError(str(check['issues']))
                source_key=storage.object_key_for(item['sha256'],'.glb');storage.save_file(source,source_key)
                output_key=storage.object_key_for(storage.sha256_of(output),'.glb');storage.save_file(output,output_key)
            with transaction.atomic():
                asset,created=TwinModelAsset.objects.get_or_create(code=code,defaults={'name':item['name'],
                    'remark':'Kenney CC0 通用示意组件，尺寸与设备业务含义需按现场确认',
                    'properties':{'library':{'category':item['category'],'source':item['source'],'license':item['license'],'pack':item['pack']}}})
                if not created and asset.versions.exists():raise CommandError('已有同编码组件，请人工检查，未覆盖：'+code)
                version=TwinAssetVersion.objects.create(asset=asset,version_no='v1',status='published',import_confirmed=True,
                    object_key=source_key,file_sha256=item['sha256'],file_size_bytes=source.stat().st_size,
                    triangle_count=report['out_triangles'],vertex_count=report['vertices'],mesh_count=report['meshes'],
                    bbox_x=report['bbox_mm'][0],bbox_y=report['bbox_mm'][1],bbox_z=report['bbox_mm'][2],
                    published_at=timezone.now(),note='Kenney CC0 组件库；源链接与许可随项目保存')
                TwinLightweightJob.objects.create(asset_version=version,status='succeeded',output_object_key=output_key,
                    in_triangles=report['in_triangles'],out_triangles=report['out_triangles'],finished_at=timezone.now(),
                    params={'units':'m','target_triangles':30000,'model_scope':'device','report':report,'library_source':item['source']})
                rows={}
                for c in report['components']:
                    path=c['path'];anchor=hashlib.sha1((str(asset.pk)+'/'+path).encode()).hexdigest()
                    rows[c['node_index']]=TwinAssetComponent.objects.create(asset_version=version,name=c['name'],path=path,
                        path_hash=hashlib.sha1(path.encode()).hexdigest()[:16],comp_id='c_'+anchor[:12],
                        node_index=c['node_index'],mesh_index=c['mesh_index'],is_bindable=c['is_mesh'],identity_match='name')
                for c in report['components']:
                    if c['parent_index'] in rows:
                        row=rows[c['node_index']];row.parent=rows[c['parent_index']];row.save(update_fields=['parent'])
                installed[item['id']]=version;added+=1
        def base(kind,position,**params):
            spec=TEMPLATES[kind]
            return {'id':uuid.uuid4().hex,'kind':kind,'name':spec['name'],'position':position,'rotation':0,
                    'color':spec['color'],'params':{**{k:v[0] for k,v in spec['params'].items()},**params},'binding':None}
        def model(slug,position,width=2):
            version=installed[slug];node=base('model',position,scale=round(width/max(version.bbox_x/1000,.01),3))
            node.update(name=version.asset.name,model_version_id=version.pk)
            return node
        factory=[base('floor',[0,-.1,0],width=70,depth=45),
                 model('city-kit-industrial-building-n',[-15,0,-4],20),model('city-kit-industrial-building-b',[14,0,-5],18),
                 model('city-kit-industrial-water-tower',[24,0,12],5),model('city-kit-industrial-detail-tank',[-25,0,14],5)]
        warehouse=[base('floor',[0,-.1,0],width=26,depth=18),base('rack',[0,0,-3]),base('rack',[0,0,3]),
                   base('conveyor',[0,0,0],length=12),model('factory-kit-robot-arm-a',[7,0,0],2),
                   model('factory-kit-box-large',[-6,0,-5],1.4)]
        production=[base('floor',[0,-.1,0],width=24,depth=14),base('conveyor',[0,0,3],length=16),
                    *[model('factory-kit-machine-window',[x,0,-1],3) for x in (-6,0,6)],
                    model('factory-kit-robot-arm-b',[-6,0,3],2),model('factory-kit-scanner-high',[6,0,3],2)]
        templates=[('FACTORY','工业厂区布局',factory),('WAREHOUSE','标准仓储作业区',warehouse),('PRODUCTION','自动化产线布局',production)]
        for code,name,nodes in templates:
            with transaction.atomic():
                asset,created=TwinModelAsset.objects.get_or_create(code='TEMPLATE-BUILTIN-'+code,defaults={'name':name})
                if created:
                    draft=TwinSceneDraft.objects.create(asset=asset,is_template=True,revision=1,document={'schema':1,'name':name,'nodes':nodes})
                    sync_references(draft)
        self.stdout.write(self.style.SUCCESS(f'组件库就绪：{len(installed)} 个组件（新增 {added}），3 个预置模板。'))
