import * as THREE from 'three';
import {GLTFLoader} from '../vendor/three/addons/loaders/GLTFLoader.js';

// Library navigation is a view preference; it never changes the scene document.
export function libraryWorkspace(root,options={}){
 const library=root.querySelector('.se-library'),scroll=library.querySelector('.se-lib-scroll'),search=root.querySelector('.se-lib-search');
 const tabs=document.createElement('div');tabs.className='se-library-tabs';tabs.setAttribute('role','tablist');tabs.setAttribute('aria-label','建模资源');
 const specs=[['components','组件','category'],['templates','模板','dashboard_customize'],['map','地图','map'],['process','组态','schema']],panes=new Map();
 for(const [id,label,icon]of specs){const b=document.createElement('button');b.type='button';b.id='seTab-'+id;b.dataset.libraryTab=id;b.setAttribute('role','tab');b.innerHTML=`<span class="material-symbols-outlined" aria-hidden="true">${icon}</span>${label}`;const pane=document.createElement('section');pane.id='sePane-'+id;pane.className='se-library-pane';pane.setAttribute('role','tabpanel');pane.setAttribute('aria-labelledby',b.id);b.setAttribute('aria-controls',pane.id);panes.set(id,pane);tabs.append(b);scroll.append(pane);}
 panes.get('components').append(search,...['basic','library','imported'].map(id=>root.querySelector(`[data-se-group="${id}"]`)));
 panes.get('templates').append(root.querySelector('[data-se-group="templates"]'));
 panes.get('map').append(root.querySelector('#seGisPanel'));
 /* 组态面板与地图面板同构：都是"左栏里一整块可滚动内容"。
    它在自己的 JS 里按 id 找 DOM（`seProcessPanel`），所以只要把节点搬进本页签即可，
    不需要这里再关心它内部怎么渲染。 */
 panes.get('process').append(root.querySelector('#seProcessPanel'));
 library.prepend(tabs);
 // 暂时不提供资源入口，保留内部编辑器接线，便于后续按需开放组件。
 tabs.style.display='none';
 search.style.display='none';
 for(const id of ['library','imported'])root.querySelector(`[data-se-group="${id}"]`).style.display='none';
 root.querySelector('[data-se-group="basic"]').open=true;
 const help=document.createElement('p');help.className='se-library-tip';help.textContent='拖入画布，选中后编辑尺寸与数据';panes.get('components').prepend(help);
 const templateSearch=document.createElement('input');templateSearch.type='search';templateSearch.className='se-template-search';templateSearch.placeholder='搜索场景模板…';templateSearch.setAttribute('aria-label','搜索场景模板');templateSearch.setAttribute('autocomplete','off');panes.get('templates').prepend(templateSearch);templateSearch.oninput=()=>{const query=templateSearch.value.trim().toLowerCase();root.querySelectorAll('.se-template-item').forEach(card=>card.hidden=!card.textContent.toLowerCase().includes(query));};
 function show(id){if(!panes.has(id))id='components';options.onTab?.(id);for(const [key,pane]of panes){pane.hidden=key!==id;const tab=tabs.querySelector(`[data-library-tab="${key}"]`);tab.setAttribute('aria-selected',String(key===id));tab.tabIndex=key===id?0:-1;}if(id==='templates')root.querySelector('[data-se-group="templates"]').open=true;try{localStorage.setItem('mesSeLibraryTab',id);}catch{}scroll.scrollTop=0;}
 tabs.onclick=e=>{const b=e.target.closest('[data-library-tab]');if(b)show(b.dataset.libraryTab);};
 tabs.onkeydown=e=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;e.preventDefault();const buttons=[...tabs.children],i=buttons.indexOf(document.activeElement),next=e.key==='Home'?0:e.key==='End'?buttons.length-1:(i+(e.key==='ArrowRight'?1:-1)+buttons.length)%buttons.length;show(buttons[next].dataset.libraryTab);buttons[next].focus();};
 show('components');
 // Actual GLB previews, rendered only when a resource card enters the scroll area.
 let renderer,scene,camera,disposed=false,working=false;const queue=[],cache=new Map(),requested=new Set(),loader=new GLTFLoader();
 function init(){renderer=new THREE.WebGLRenderer({alpha:true,antialias:true});renderer.setSize(192,128);renderer.setPixelRatio(1);scene=new THREE.Scene();scene.add(new THREE.HemisphereLight(0xffffff,0x667d94,2.7));const light=new THREE.DirectionalLight(0xffffff,3);light.position.set(5,10,7);scene.add(light);camera=new THREE.OrthographicCamera(-1,1,.67,-.67,.01,10000);}
 async function run(){if(working||disposed)return;working=true;while(queue.length&&!disposed){const card=queue.shift(),id=card.dataset.seVersion;if(!card.isConnected)continue;try{if(cache.has(id)){card.querySelector('img').src=cache.get(id);continue;}if(!renderer)init();const gltf=await loader.loadAsync('/api/v1/twin/versions/'+id+'/render/');if(disposed)break;const model=gltf.scene;scene.add(model);const box=new THREE.Box3().setFromObject(model),size=box.getSize(new THREE.Vector3()),center=box.getCenter(new THREE.Vector3()),radius=Math.max(size.x,size.y,size.z,.01)*.85;camera.left=-radius*1.5;camera.right=radius*1.5;camera.top=radius;camera.bottom=-radius;camera.near=.01;camera.far=radius*30+100;camera.position.copy(center).add(new THREE.Vector3(1,.8,1.1).multiplyScalar(radius*3));camera.lookAt(center);camera.updateProjectionMatrix();renderer.render(scene,camera);const url=renderer.domElement.toDataURL('image/png');cache.set(id,url);if(card.isConnected)card.querySelector('img').src=url;scene.remove(model);model.traverse(o=>{o.geometry?.dispose();for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[])){m.map?.dispose();m.dispose();}});}catch{card.classList.add('se-thumbnail-unavailable');if(card.dataset.synthetic)cache.set(id,null);}finally{if(card.dataset.synthetic){requested.delete(id);card.remove();if(!disposed&&cache.get(id))options.onThumbnail?.();}}}
 working=false;}
 const observer=new IntersectionObserver(entries=>{for(const entry of entries)if(entry.isIntersecting){observer.unobserve(entry.target);queue.push(entry.target);}run();},{root:scroll,rootMargin:'100px'});
 function previews(){root.querySelectorAll('#seIndustrialLibrary [data-se-version]').forEach(card=>{if(card.querySelector('img'))return;const img=document.createElement('img');img.alt='';img.className='se-model-thumbnail';img.width=96;img.height=64;card.prepend(img);if(cache.has(card.dataset.seVersion))img.src=cache.get(card.dataset.seVersion);else observer.observe(card);});}
 return {show,previews,thumbnail(id){id=String(id);if(cache.has(id))return cache.get(id);if(!disposed&&!requested.has(id)&&requested.size<64){requested.add(id);const card=document.createElement('button'),img=document.createElement('img');card.hidden=true;card.dataset.synthetic='1';card.dataset.seVersion=id;card.append(img);library.append(card);queue.push(card);run();}return null;},dispose(){disposed=true;observer.disconnect();queue.length=0;renderer?.dispose();cache.clear();}};
}
