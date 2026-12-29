const assert=require('node:assert/strict');
const {test}=require('node:test');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');

const three=import('data:text/javascript;base64,'+
 readFileSync(join(__dirname,'../vendor/three/three.module.min.js')).toString('base64'));
const source=readFileSync(join(__dirname,'twin_finish.js'),'utf8');
const load=new Function('THREE',source.replace("import * as THREE from 'three';",'')
 .replace('export function createFinish','return function createFinish'));

async function fixture(float=true){
 const T=await three,scene=new T.Scene();
 const renderer={capabilities:{maxTextureSize:4096},getPixelRatio:()=>1,
  shadowMap:{enabled:false,type:T.BasicShadowMap},extensions:{has:()=>float}};
 const fx=load(T)({scene,renderer});
 const model=new T.Group(),material=new T.MeshStandardMaterial({color:0x63798f,flatShading:true});
 scene.add(model);
 // Same indexed box format emitted by the canvas exporter. No UVs or normals.
 const shape=new T.BufferGeometry();
 shape.setAttribute('position',new T.Float32BufferAttribute([
  -3,0,-1, 3,0,-1, 3,2,-1, -3,2,-1, -3,0,1, 3,0,1, 3,2,1, -3,2,1
 ],3));
 shape.setIndex([0,2,1,0,3,2,4,5,6,4,6,7,0,4,7,0,7,3,1,2,6,1,6,5,3,7,6,3,6,2,0,1,5,0,5,4]);
 function part(kind,name){
  const anchor=new T.Group(),mesh=new T.Mesh(shape,material);
  anchor.userData.canvas_kind=kind;mesh.userData.cad_name=name;
  anchor.add(mesh);model.add(anchor);return mesh;
 }
 return {T,scene,renderer,fx,model,material,part};
}

test('同一底色的玻璃、机壳、金属辊和地坪单独着色，原贴图及实例色保留',async()=>{
 const {T,model,material,part,fx}=await fixture();
 const glass=part('building','window_1_1'),body=part('cnc','body'),roller=part('laminator','roller1');
 const floor=part('floor','body'),imported=part('model','window'),textured=part('cnc','panel');
 const texture=new T.Texture(),custom=new T.MeshStandardMaterial({map:texture,roughness:.81});
 textured.material=custom;
 const slots=new T.InstancedMesh(body.geometry,material,3);
 slots.setColorAt(1,new T.Color(0xf00b40));model.add(slots);
 fx.apply(model);
 assert.ok(glass.material.roughness<body.material.roughness);
 assert.ok(roller.material.metalness>body.material.metalness);
 assert.ok(floor.material.roughness>body.material.roughness);
 assert.equal(floor.material.map.wrapS,T.RepeatWrapping);
 assert.equal(floor.geometry.attributes.uv.getX(1)-floor.geometry.attributes.uv.getX(0),2);
 for(const mesh of [glass,body,roller,floor])assert.ok(mesh.material.color.equals(material.color));
 assert.equal(textured.material,custom);assert.equal(custom.map,texture);
 assert.equal(imported.material,material);assert.equal(material.map,null);
 assert.equal(slots.material,material);assert.equal(slots.castShadow,false);
 const c=new T.Color();slots.getColorAt(1,c);assert.equal(c.getHex(),0xf00b40);
 fx.dispose();
});

test('机壳圆角不改变安装位置尺寸，缺失法线时仍能接收阴影',async()=>{
 const {model,part,fx}=await fixture();
 const body=part('cnc','body'),box=part('floor','body'),roller=part('laminator','roller0');
 const original=body.geometry;
 original.computeBoundingBox();
 fx.apply(model);
 assert.ok(body.geometry.attributes.position.count>8);
 assert.equal(body.material.flatShading,false);
 body.geometry.computeBoundingBox();
 assert.ok(body.geometry.boundingBox.equals(original.boundingBox));
 assert.equal(box.receiveShadow,true);assert.equal(box.castShadow,false);
 assert.equal(roller.castShadow,true);assert.equal(roller.material.flatShading,true);
 for(const m of [box,roller,body]){
  const n=m.geometry.attributes.normal;
  assert.ok(n&&n.count===m.geometry.attributes.position.count);
  assert.ok(n.array.every(Number.isFinite));
 }
 fx.dispose();
});

test('立库细杆件和大批重复组件的投影开销受限',async()=>{
 const {model,part,fx}=await fixture();
 const brace=part('asrs','brace_1'),deck=part('asrs','deck_1');
 const members=Array.from({length:500},()=>part('model','column'));
 fx.apply(model);
 assert.equal(brace.castShadow,false);assert.equal(deck.castShadow,true);
 assert.equal(members.filter(m=>m.castShadow).length,319);
 fx.dispose();
});

test('阴影相机随取景变化，切换 CAD 朝上轴及释放场景时清理环境资源',async()=>{
 const {T,model,fx,renderer,scene}=await fixture();
 fx.apply(model,false);
 const env=scene.environment,rig=scene.children.find(o=>o!==model),light=rig.children.find(o=>o.castShadow);
 assert.ok(env.isDataTexture);assert.equal(scene.background,null);
 let releases=0;
 env.addEventListener('dispose',()=>releases++);
 const c=new T.Vector3(34,-20,90);
 fx.frame(c,45);
 assert.ok(light.target.position.equals(c));assert.ok(light.position.y>c.y+45);
 const camera=light.shadow.camera;
 const width=camera.right-camera.left;
 fx.apply(model,true);fx.frame(c,12);
 assert.equal(releases,1);assert.ok(light.position.z>c.z+12);
 assert.ok(camera.right-camera.left<width);
 assert.ok(camera.far>camera.near&&camera.near>0);
 assert.equal(renderer.shadowMap.enabled,true);
 scene.environment.addEventListener('dispose',()=>releases++);
 fx.dispose();fx.dispose();
 assert.equal(releases,2);assert.deepEqual(scene.children,[model]);
 assert.equal(scene.environment,null);assert.equal(renderer.shadowMap.enabled,false);
 assert.equal(renderer.shadowMap.type,T.BasicShadowMap);
});

test('缺少半浮点渲染扩展时照明依旧可用，已有环境贴图不被替换',async()=>{
 const {T,fx,model,scene}=await fixture(false);
 fx.apply(model);assert.equal(scene.environment,null);
 let lights=0;scene.traverse(o=>{if(o.isLight)lights++;});
 assert.equal(lights,3);fx.dispose();
 const env=new T.Texture();scene.environment=env;
 const {renderer}=await fixture();
 const next=load(T)({scene,renderer});
 next.apply(model);assert.equal(scene.environment,env);
 next.dispose();assert.equal(scene.environment,env);
});
