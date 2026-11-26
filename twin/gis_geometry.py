import math
import numpy as np
import trimesh


def vector_parts(node):
    from shapely.geometry import shape
    geometry=node.get('geometry',{'type':'Point','coordinates':[0,0]});kind=geometry['type'];height=node['params']['height'];width=node['params']['width']
    if kind=='Polygon':
        mesh=trimesh.creation.extrude_polygon(shape(geometry),height,engine='earcut')
        mesh.apply_transform(np.array([[1,0,0,0],[0,0,1,0],[0,1,0,0],[0,0,0,1]],dtype=float))
    elif kind=='LineString':
        pieces=[]
        for a,b in zip(geometry['coordinates'],geometry['coordinates'][1:]):
            dx,dz=b[0]-a[0],b[1]-a[1];length=math.hypot(dx,dz)
            if length<1e-8:continue
            part=trimesh.creation.box([length,height,width]);part.apply_transform(trimesh.transformations.rotation_matrix(-math.atan2(dz,dx),[0,1,0]));part.apply_translation([(a[0]+b[0])/2,height/2,(a[1]+b[1])/2]);pieces.append(part)
        mesh=trimesh.util.concatenate(pieces)
    else:
        x,z=geometry['coordinates'];mesh=trimesh.creation.cylinder(radius=width/2,height=height,sections=16);mesh.apply_transform(trimesh.transformations.rotation_matrix(math.pi/2,[1,0,0]));mesh.apply_translation([x,height/2,z])
    return [{'id':'vector','shape':'mesh','vertices':np.asarray(mesh.vertices).round(6).tolist(),'faces':np.asarray(mesh.faces).tolist(),'size':[0,0,0],'position':[0,0,0],'color':node['color']}]


def append_basemaps(scene,document,metadata,matrices):
    from PIL import Image
    from .gis import transform_point
    from .models import TwinMapImage
    from . import storage
    images={i.pk:i for i in TwinMapImage.objects.filter(pk__in=[b['image_id'] for b in document.get('gis',{}).get('basemaps',[])])}
    for item in document.get('gis',{}).get('basemaps',[]):
        image=images[item['image_id']];corners=[transform_point(item['transform'],p) for p in [[0,0],[image.width,0],[image.width,image.height],[0,image.height]]];y=item.get('elevation',0)
        vertices=[[x,y,z] for x,z in corners];mesh=trimesh.Trimesh(vertices=vertices,faces=[[0,2,1],[0,3,2]],process=False)
        with Image.open(storage.abs_path(image.preview_key)) as picture:texture=picture.copy()
        mesh.visual=trimesh.visual.TextureVisuals(uv=[[0,1],[1,1],[1,0],[0,0]],material=trimesh.visual.material.PBRMaterial(baseColorTexture=texture,metallicFactor=0,roughnessFactor=1,doubleSided=True))
        anchor='map_'+item['id'];parent=item.get('parent_id');matrix=np.linalg.inv(matrices[parent]) if parent else np.eye(4)
        scene.add_geometry(mesh,node_name=anchor,geom_name=anchor,parent_node_name='canvas_'+parent if parent else 'world',transform=matrix)
        metadata[anchor]={'cad_name':image.name,'map_image_id':item['id'],'canvas_layer_id':item['layer_id']}
