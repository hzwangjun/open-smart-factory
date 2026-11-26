"""A bounded declarative modeling skill. Never evaluate AI-generated code."""
import json
import math
import re

SCHEMA = '''Return ONLY a JSON object {"nodes":[...]}. No markdown or executable code.
Each node: {"id":"unique_ascii_id","name":"human component name","parent":"earlier node id or world",
"shape":"group|box|cylinder|sphere","size":[width,height,depth],"position":[x,y,z],"color":"#RRGGBB"}.
Units: meters. Y is up. Node positions are local to parent. All size values positive <=10000,
coordinates within +/-10000. For cylinder use size[0]/2 radius and size[1] height; sphere size[0]/2 radius.
Use at most 256 nodes and 64 hierarchy levels. Group related parts under named groups.
Geometry is illustrative, never claim surveyed dimensions. Do not include URLs, files, scripts or tools.
'''


def build_model(recipe, path, mode='3d'):
    import numpy as np
    import trimesh
    if not isinstance(recipe, dict) or set(recipe) != {'nodes'} or not isinstance(recipe['nodes'], list) or not 1 <= len(recipe['nodes']) <= 256:
        raise ValueError('建模参数需包含1～256个组件')
    scene = trimesh.Scene()
    depths = {'world': 0}
    names = {}
    meshes = 0
    for row in recipe['nodes']:
        if not isinstance(row, dict) or set(row) - {'id', 'name', 'parent', 'shape', 'size', 'position', 'color'}:
            raise ValueError('建模参数包含不支持的字段')
        ident, parent = row.get('id'), row.get('parent', 'world')
        if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', ident) or ident in depths or parent not in depths or depths[parent] >= 64:
            raise ValueError('组件标识重复、父级不存在或层级过深')
        name = row.get('name', ident)
        if not isinstance(name, str) or not 1 <= len(name) <= 128:
            raise ValueError('组件名称需为1～128字')
        position = row.get('position', [0, 0, 0])
        size = row.get('size', [1, 1, 1])
        for vector, positive in ((position, False), (size, True)):
            if not isinstance(vector, list) or len(vector) != 3 or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or abs(x) > 10000 or (positive and x <= 0) for x in vector):
                raise ValueError('组件尺寸或位置无效，单位为米')
        color = row.get('color', '#82a9cf')
        if not isinstance(color, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
            raise ValueError('组件颜色须为 #RRGGBB')
        transform = np.eye(4)
        transform[:3, 3] = position
        shape = row.get('shape')
        if shape == 'group':
            scene.graph.update(frame_to=ident, frame_from=parent, matrix=transform, metadata={'cad_name': name})
        else:
            if shape == 'box':
                mesh = trimesh.creation.box(extents=size)
            elif shape == 'cylinder':
                mesh = trimesh.creation.cylinder(radius=size[0]/2, height=size[1], sections=16)
                mesh.apply_transform(trimesh.transformations.rotation_matrix(math.pi/2, [1, 0, 0]))
            elif shape == 'sphere':
                mesh = trimesh.creation.icosphere(subdivisions=1, radius=size[0]/2)
            else:
                raise ValueError('建模工具仅支持分组、长方体、圆柱体和球体')
            mesh.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
                baseColorFactor=[*bytes.fromhex(color[1:]), 255], metallicFactor=0., roughnessFactor=.8))
            scene.add_geometry(mesh, node_name=ident, parent_node_name=parent, transform=transform,
                               metadata={'cad_name': name})
            meshes += 1
        depths[ident] = depths[parent] + 1
        names[ident] = name
    if not meshes:
        raise ValueError('模型至少需要一个几何组件')
    if mode == '2.5d':
        # Low-relief geometry retains the same groups/data anchors as full 3D.
        scene.apply_transform(np.diag([1., .15, 1., 1.]))
    def retain_names(document):
        for node in document.get('nodes', []):
            if node.get('name') in names:
                node.setdefault('extras', {})['cad_name'] = names[node['name']]
    path.write_bytes(scene.export(file_type='glb', tree_postprocessor=retain_names))


def parse_recipe(text):
    text = text.strip()
    if text.startswith('```') and text.endswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text)[:-3].strip()
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        raise ValueError('大模型未返回有效建模 JSON，请调整描述后重试') from None
