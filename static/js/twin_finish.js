import * as THREE from 'three';

// A small linear-light panorama of an indoor skylight and three softboxes.
// Three prefilters it once into the scene's environment, never the background.
function studio(zUp) {
 const w=256,h=128,pixels=new Uint8Array(w*h*4);
 for(let j=0;j<h;j++){
  const lat=Math.PI*((j+.5)/h-.5),v=Math.sin(lat);
  for(let i=0;i<w;i++){
   const lon=2*Math.PI*((i+.5)/w-.5),x=Math.cos(lon)*Math.cos(lat);
   const y=zUp?Math.sin(lon)*Math.cos(lat):v,z=zUp?v:Math.sin(lon)*Math.cos(lat);
   const strip=y>-.08&&y<.72&&((x<-.75&&Math.abs(z)<.26)||(z>.7&&Math.abs(x-.3)<.18)||(z<-.65&&x>.24));
   const sky=.12+.15*Math.max(0,y)+.09*Math.max(0,-y);
   const level=strip||y>.92?1:sky;
   pixels.set([222*level,239*level,255*level,255],4*(j*w+i));
  }
 }
 const tex=new THREE.DataTexture(pixels,w,h);
 tex.mapping=THREE.EquirectangularReflectionMapping;
 tex.magFilter=tex.minFilter=THREE.LinearFilter;
 tex.needsUpdate=true;
 return tex;
}

// Matte slab joints on generated floors. All scenes use metres, so changing
// the size of a workshop does not stretch the joints. Mipmaps suppress moire.
function concrete(){
 const n=128,pixels=new Uint8Array(n*n*4);
 for(let y=0;y<n;y++)for(let x=0;x<n;x++){
  const c=x===0||y===0?116:184+((x*31^y*71^x*y)%17);
  pixels.set([c,c,c,255],(y*n+x)*4);
 }
 const map=new THREE.DataTexture(pixels,n,n);
 map.wrapS=map.wrapT=THREE.RepeatWrapping;
 map.generateMipmaps=true;map.minFilter=THREE.LinearMipmapLinearFilter;map.magFilter=THREE.LinearFilter;
 map.needsUpdate=true;
 return map;
}

function floorGeometry(source){
 const g=source.clone(),pos=g.attributes.position,uv=[];
 for(let i=0;i<pos.count;i++)uv.push(pos.getX(i)/3,pos.getZ(i)/3);
 g.setAttribute('uv',new THREE.Float32BufferAttribute(uv,2));
 return g;
}

// Narrow rounded highlights on *generated* machine casings only. Keep the
// original centre and outer dimensions, including every attachment plane.
function casing(source){
 if(source.attributes.position.count!==8||source.index?.count!==36)return source;
 if(!source.boundingBox)source.computeBoundingBox();
 const half=source.boundingBox.getSize(new THREE.Vector3()).multiplyScalar(.5);
 const r=Math.min(.045,half.x*.14,half.y*.14,half.z*.14);
 if(r<.003)return source;
 const g=new THREE.BoxGeometry(2,2,2,3,3,3),{position,normal}=g.attributes;
 const q=new THREE.Vector3(),dir=new THREE.Vector3();
 for(let i=0;i<position.count;i++){
  q.fromBufferAttribute(position,i);
  dir.set(Math.round(q.x),Math.round(q.y),Math.round(q.z)).normalize();
  q.set(Math.sign(q.x)*(half.x-r),Math.sign(q.y)*(half.y-r),Math.sign(q.z)*(half.z-r)).addScaledVector(dir,r);
  position.setXYZ(i,q.x,q.y,q.z);normal.setXYZ(i,dir.x,dir.y,dir.z);
 }
 const center=source.boundingBox.getCenter(new THREE.Vector3());
 return g.translate(center.x,center.y,center.z);
}

function surface(part,kind){
 if(part==='slab'||kind==='floor'&&part==='body')return 'floor';
 if(/^(window|glass|skylight|display|reflection|side_)/.test(part))return 'glass';
 if(/^(roller|slide|shaft|rail|track|fork|guide|mullion|slat|fin|vent)/.test(part))return 'steel';
 if(/^(post|beam|brace|cap|column|support|tie|mast|guard|bed|deck)/.test(part))return 'frame';
 if(/^(road|boundary|crossing|lane|walkway|curb)/.test(part))return 'ground';
 return 'paint';
}

const finishes={
 floor:[.03,.82],ground:[.02,.88],glass:[.36,.18],
 steel:[.72,.29],frame:[.42,.42],paint:[.16,.4]
};

function dressModel(model){
 const variants=new Map(),shapes=new Map();
 let floorMap,casters=0,bevels=0;
 model.traverse(o=>{
  if(!o.isMesh||o.isInstancedMesh||o.isSkinnedMesh||o.userData.map_image_id)return;
  let owner=o;
  while(owner&&!owner.userData.canvas_kind)owner=owner.parent;
  const part=o.userData.cad_name||'',kind=owner?.userData.canvas_kind;
  const generated=!!kind&&kind!=='model'&&!!part;
  const finish=generated?surface(part,kind):null;
  // Let sunlight enter the aisles. Casting thousands of thin diagonal braces
  // costs a second pass per member and aliases at the scale of a whole site.
  const major=kind==='asrs'?/^(cap|deck)_/.test(part):finish!=='floor'&&finish!=='ground';
  const mats=Array.isArray(o.material)?o.material:[o.material];
  if(mats.every(m=>m.transparent||m.isMeshBasicMaterial))return;
  // GLB flat-shaded parts can omit normals. The vertex shadow bias still
  // uses transformed normals, so leave flatShading on but provide its input.
  if(!o.geometry.attributes.normal)o.geometry.computeVertexNormals();
  o.receiveShadow=true;
  if(major&&casters<320){o.castShadow=true;casters++;}
  if(!generated||mats.length!==1)return;
  const mat=mats[0];
  if(!mat.isMeshStandardMaterial||mat.map||mat.normalMap||mat.roughnessMap||mat.metalnessMap||mat.isMeshPhysicalMaterial)return;
  let shape=finish==='floor'?'tile':'';
  if(!shape&&bevels<240&&kind!=='building'&&/^(body|panel|cabinet|control|enclosure|base|bed|carriage|drive|chassis|plinth)$/.test(part)){
   shape='round';bevels++;
  }
  if(shape){
   const key=shape+o.geometry.uuid;
   if(!shapes.has(key))shapes.set(key,shape==='round'?casing(o.geometry):floorGeometry(o.geometry));
   o.geometry=shapes.get(key);
  }
  const smooth=shape==='round'&&!!o.geometry.attributes.normal;
  const key=mat.uuid+finish+smooth;
  if(!variants.has(key)){
   const m=mat.clone();
   [m.metalness,m.roughness]=finishes[finish];
   if(smooth)m.flatShading=false;
   if(finish==='floor')m.map=floorMap??=concrete();
   variants.set(key,m);
  }
  o.material=variants.get(key);
 });
 // Materials and geometries now belong to the model and are released with it.
}

export function createFinish({renderer,scene}){
 const previous={enabled:renderer.shadowMap.enabled,type:renderer.shadowMap.type,environment:scene.environment};
 const sky=new THREE.HemisphereLight(0xdceeff,0xacb6c4,1.02);
 const key=new THREE.DirectionalLight(0xfff1da,2.18);
 const rim=new THREE.DirectionalLight(0xb6dcff,1.08);
 const rig=new THREE.Group();
 rig.name='厂区环境光';rig.add(sky,key,key.target,rim,rim.target);scene.add(rig);
 const limit=renderer.capabilities.maxTextureSize;
 const resolution=Math.min(limit,renderer.getPixelRatio()>1.5?1024:2048);
 key.castShadow=renderer.shadowMap.enabled=resolution>=512;
 renderer.shadowMap.type=THREE.PCFSoftShadowMap;
 key.shadow.mapSize.set(resolution,resolution);
 key.shadow.bias=-.00022;
 let environment,zUp=false,disposed=false;
 function apply(model,up=false){
  if(disposed)return;
  zUp=up;
  sky.position.set(0,up?0:1,up?1:0);
  // Half float render targets are required by the vendored PMREM pass.
  if(!previous.environment&&(renderer.extensions.has('EXT_color_buffer_float')||renderer.extensions.has('EXT_color_buffer_half_float'))){
   environment?.dispose();
   scene.environment=environment=studio(up);
  }
  dressModel(model);
 }
 function frame(center,distance){
  if(disposed||!Number.isFinite(distance)||distance<=0)return;
  const d=distance,r=d*.92;
  key.target.position.copy(center);rim.target.position.copy(center);
  key.position.set(-.82,zUp ? .76 : 1.52,zUp ? 1.52 : .76).multiplyScalar(d).add(center);
  rim.position.set(1,zUp ? -1.2 : .57,zUp ? .57 : -1.2).multiplyScalar(d).add(center);
  const camera=key.shadow.camera;
  Object.assign(camera,{left:-r,right:r,top:r,bottom:-r,near:.01*d,far:4*d});
  camera.updateProjectionMatrix();
  key.shadow.normalBias=r*1.5/resolution;
 }
 function dispose(){
  if(disposed)return;
  disposed=true;
  scene.remove(rig);key.dispose();rim.dispose();sky.dispose();
  renderer.shadowMap.enabled=previous.enabled;renderer.shadowMap.type=previous.type;
  if(scene.environment===environment)scene.environment=previous.environment;
  environment?.dispose();
 }
 return {apply,frame,dispose};
}
