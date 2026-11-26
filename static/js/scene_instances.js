import * as THREE from 'three';
import {GLTFLoader} from '../vendor/three/addons/loaders/GLTFLoader.js';
import {deviceShape} from './device_shapes.js';

export function placementObject(object){for(let o=object;o;o=o.parent)if(o.userData.twinPlacement)return o;return null;}
export function removePlacements(model){const roots=[];model.traverse(o=>{if(o.userData.twinPlacement)roots.push(o);});for(const object of roots){object.removeFromParent();object.traverse(o=>{o.geometry?.dispose();for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[]))m.dispose();});}}
export async function addPlacements(model,associations,components,items,baseZUp=false){
 const indexed=new Map();model.traverse(o=>{const i=associations.get(o)?.nodes;if(i!==undefined)indexed.set(i,o);});const cache=new Map(),roots=[];
 try{for(const item of items){let visual;
  if(item.render_url){if(!cache.has(item.render_url))cache.set(item.render_url,new GLTFLoader().loadAsync(item.render_url));const gltf=await cache.get(item.render_url);visual=gltf.scene.clone(true);visual.traverse(o=>{if(o.material)o.material=Array.isArray(o.material)?o.material.map(m=>m.clone()):o.material.clone();});}
  else{visual=deviceShape(item.appearance||'box');if(baseZUp)visual.rotation.x=Math.PI/2;}
  const wrapper=new THREE.Group();wrapper.name=item.name;wrapper.userData.twinPlacement=item;wrapper.userData.twinNavigation={role:'device',label:item.name};wrapper.add(visual);
  const sourceZUp=['step','stp','iges','igs'].includes(item.source_format);if(item.render_url&&sourceZUp!==baseZUp)visual.rotation.x=baseZUp?Math.PI/2:-Math.PI/2;
  const t=item.transform;wrapper.position.fromArray(t.position);wrapper.rotation.set(...t.rotation.map(v=>v*Math.PI/180));wrapper.scale.fromArray(t.scale);
  const component=components.find(c=>c.id===item.parent_component_id);const parent=component?indexed.get(component.node_index):model;if(!parent)throw Error('新增设备所属分组不存在');parent.add(wrapper);roots.push(wrapper);
 }}catch(error){for(const root of roots)root.removeFromParent();throw error;}
 return roots;
}
