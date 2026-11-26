import * as THREE from 'three';
// Small schematic defaults in metres; replace with imported geometry when available.
export function deviceShape(kind='box'){
 const group=new THREE.Group();const base=new THREE.MeshStandardMaterial({color:0x94a3b8,roughness:.7}),accent=new THREE.MeshStandardMaterial({color:0x6366f1,roughness:.6}),dark=new THREE.MeshStandardMaterial({color:0x334155,roughness:.75});
 function box(name,size,pos,material=base){const m=new THREE.Mesh(new THREE.BoxGeometry(...size),material.clone());m.name=name;m.position.set(...pos);group.add(m);return m;}
 function roller(name,radius,length,pos){const m=new THREE.Mesh(new THREE.CylinderGeometry(radius,radius,length,12),dark.clone());m.name=name;m.rotation.z=Math.PI/2;m.position.set(...pos);group.add(m);}
 if(kind==='bag_machine'){box('机架',[2.5,.7,1],[0,.45,0]);box('封切机构',[.45,.5,1],[.6,1.05,0],accent);box('控制箱',[.3,.9,.3],[1.1,1.3,-.55],dark);roller('放卷辊',.32,1.1,[-1,1.1,0]);roller('牵引辊',.12,1.05,[.1,1,0]);}
 else if(kind==='cnc'){box('底座',[2,.35,1.7],[0,.2,0],dark);box('机床罩壳',[1.9,1.5,1.6],[0,1.1,0]);box('观察窗',[.9,.8,.04],[0,1.2,.82],accent);box('操作台',[.45,.55,.3],[1.1,1.15,.45],dark);}
 else if(kind==='laminator'){box('涂布机架',[3,.9,1.4],[0,.55,0]);box('挤出单元',[1.3,.65,1],[0,1.3,0],accent);for(const x of [-1,0,1])roller('复合辊',.2,1.6,[x,1.05,0]);}
 else if(kind==='conveyor'){box('输送带',[3,.15,.8],[0,.85,0],dark);for(const x of [-1.1,1.1])for(const z of [-.3,.3])box('支脚',[.1,.8,.1],[x,.4,z]);}
 else if(kind==='rack'){for(const x of [-.95,.95])for(const z of [-.45,.45])box('立柱',[.08,2.4,.08],[x,1.2,z],accent);for(const y of [.2,1.2,2.2])box('层板',[2,.08,1],[0,y,0]);}
 else if(kind==='sensor'){box('支架',[.15,1,.15],[0,.5,0],dark);box('传感器',[.35,.3,.2],[0,1.1,0],accent);}
 else box('设备占位',[1,1,1],[0,.5,0]);
 base.dispose();accent.dispose();dark.dispose();return group;
}
