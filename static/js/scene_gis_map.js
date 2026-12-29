import {affine,mapGeometry,planFootprint,layerFor,locked,ruleVisual,worldPoint} from './scene_gis_shared.js';
let loading;
export function openLayers(){if(window.ol)return Promise.resolve(window.ol);if(!loading)loading=new Promise((resolve,reject)=>{const style=document.createElement('link');style.rel='stylesheet';style.href='/static/vendor/openlayers/ol.css';document.head.append(style);const script=document.createElement('script');script.src='/static/vendor/openlayers/ol.js';script.onload=()=>resolve(window.ol);script.onerror=()=>{loading=null;reject(Error('OpenLayers 未能加载，请刷新重试'));};document.head.append(script);});return loading;}

export async function mapCanvas(host,options={}){
 const ol=await openLayers(),format=new ol.format.GeoJSON(),source=new ol.source.Vector(),projection=new ol.proj.Projection({code:'FACTORY_METERS',units:'m',extent:[-10000,-10000,10000,10000]}),images=new Map();
 let documentData={nodes:[]},resources=[],visibleIds=null,states=new Map(),selected='',mode='select',drawing,modifying,translating,snap,disposed=false,suppressClickUntil=0;
 // Decorative strokes use the same local dimensions and transforms as the footprint.
 function planDetails(n,resolution,z,opacity){
  const p=n.params, lines=[], glass=[];
  const yard=n.kind==='floor'&&n.navigation?.role==='site'&&Math.min(p.width,p.depth)>=24;
  const room=n.kind==='floor'&&n.navigation?.role==='workshop';
  if(!resolution||(!room&&!yard&&!['building','device','cnc','conveyor','bag_machine','laminator','forklift','stacker'].includes(n.kind)))return [];
  const w=n.kind==='conveyor'?p.length:p.width,d=n.kind==='conveyor'?p.width:p.depth;
  if(!w||!d||Math.max(w,d)*(n.scale?.[0]||1)<resolution*19)return [];
  const line=(x1,y1,x2,y2,dest=lines)=>dest.push([[x1*w,y1*d],[x2*w,y2*d]].map(q=>{
   const [x,y]=worldPoint(n,q);return [x,-y];
  }));
  if(yard){
   for(const side of [-1,1]){
    const x=side*(.5-3/w),y=side*(.5-3/d);
    line(-Math.abs(x),y,Math.abs(x),y);
    line(x,-Math.abs(y),x,Math.abs(y));
   }
   const scale=(n.scale?.[0]||1)/resolution;
   return [false,true].map(marking=>new ol.style.Style({
    geometry:new ol.geom.MultiLineString(lines),zIndex:z,
    stroke:new ol.style.Stroke({color:marking?`rgba(247,210,131,${opacity})`:`rgba(69,92,112,${opacity})`,
     width:marking?Math.max(1,.16*scale):4*scale,lineCap:marking?'butt':'square',
     lineDash:marking?[2*scale,3*scale]:undefined})
   }));
  }
  if(room){
   for(const side of [-1,1]){
    line(-.48,.46*side,.48,.46*side);line(.48*side,-.46,.48*side,.46);
    line(.44*side,-.4,.44*side,.4,glass);
   }
  }else if(n.kind==='building'){
   const count=Math.min(10,Math.max(2,Math.round(w/6)));
   for(let i=1;i<count;i++)line(i/count-.5,-.49,i/count-.5,.49);
   for(let i=0;i<count;i+=2){
    const x=(i+.5)/count-.5;
    line(x,-.4,x,-.08,glass);line(x,.08,x,.4,glass);
   }
   for(const x of [-.24,0,.24])line(x-.08,.48,x+.08,.48,glass);
  }else if(n.kind==='conveyor'){
   for(let i=1;i<16;i++)line(i/16-.5,-.45,i/16-.5,.45);
   for(const x of [-.3,.3]){
    line(x-.04,-.25,x,0,glass);line(x,0,x-.04,.25,glass);
   }
  }else{
   for(const side of [-1,1]){
    line(-.43,.38*side,.41,.38*side);line(.42*side,-.38,.42*side,.38);
   }
   for(const x of [-.33,-.25,-.17])line(x,-.26,x,.26,glass);
   line(.15,-.4,.15,.4);line(.27,-.26,.27,-.02,glass);
  }
  return [lines,glass].filter(group=>group.length).map(group=>new ol.style.Style({
   geometry:new ol.geom.MultiLineString(group),zIndex:z,
   stroke:new ol.style.Stroke({color:group===lines?`rgba(255,255,255,${.52*opacity})`:`rgba(29,79,104,${.7*opacity})`,
    lineCap:'butt',width:group===lines?1:Math.min(8,Math.max(2,w/(32*resolution)))})
  }));
 }
 const styleFor=(feature,resolution)=>{const n=feature.get('node'),l=layerFor(documentData,n.layer_id),visual=ruleVisual(n,states.get(n.id));if(l?.visible===false||!visual.visible)return [];const footprint=options.editable&&selected===n.id?planFootprint(n):null,scale=n.scale||[1,1,1],size=footprint?`\n占地 ${Number((footprint.x*scale[0]).toFixed(2))} × ${Number((footprint.z*scale[2]).toFixed(2))} 米`:'',color=visual.color||'#6387d8',alpha=Math.round((l?.opacity??1)*255).toString(16).padStart(2,'0'),z=Math.max(0,documentData.nodes.findIndex(item=>item.id===n.id))*2;const outline=new ol.style.Style({fill:new ol.style.Fill({color:color+alpha}),stroke:new ol.style.Stroke({color:selected===n.id?'#ffb020':color,width:selected===n.id?3:1.5}),image:new ol.style.Circle({radius:selected===n.id?7:5,fill:new ol.style.Fill({color:color+alpha}),stroke:new ol.style.Stroke({color:'#fff',width:1})}),text:new ol.style.Text({text:n.name+size,offsetY:n.kind==='model'?-35:n.kind==='asrs'?-Math.min(85,Math.abs(feature.getGeometry().getExtent()[3]-feature.getGeometry().getExtent()[1])/(2*resolution)+18):0,font:'12px sans-serif',fill:new ol.style.Fill({color:'#243746'}),stroke:new ol.style.Stroke({color:'#ffffff',width:3}),overflow:!!size}),zIndex:z});const thumb=n.kind==='model'&&options.thumbnail?.(n.model_version_id);if(!thumb||!resolution){
   const details=planDetails(n,resolution,z,l?.opacity??1);
   const text=outline.getText(),extent=feature.getGeometry().getExtent();
   const height=Math.abs(extent[3]-extent[1])/resolution;
   if(n.navigation?.role==='workshop'&&height>56)text.setOffsetY(21-height/2);
   if(n.navigation?.role==='device'&&height>15){
    text.setOffsetY(-height/2-11);text.setOverflow(true);
   }
   if(!details.length)return outline;
   const label=outline.getText();outline.setText(null);
   return [outline,...details,new ol.style.Style({text:label,zIndex:z+1})];
  }const extent=feature.getGeometry().getExtent(),width=Math.min((extent[2]-extent[0])/resolution,(extent[3]-extent[1])/resolution)*.75;if(width<12)return outline;const icon=new ol.style.Style({geometry:new ol.geom.Point(ol.extent.getCenter(extent)),image:new ol.style.Icon({src:thumb,scale:Math.min(width,128)/192,opacity:l?.opacity??1}),zIndex:z+1});return [outline,icon];};const vector=new ol.layer.Vector({source,style:(f,r)=>!f.get('node').layer_id?styleFor(f,r):[]}),vectors=[vector];
 const map=new ol.Map({target:host,layers:[vector],view:new ol.View({projection,center:[0,0],resolution:.08,minResolution:.001,maxResolution:100}),controls:[new ol.control.ScaleLine({units:'metric'}),new ol.control.Zoom()],interactions:ol.interaction.defaults.defaults({doubleClickZoom:false})});
 // Flow arrows are a non-interactive overlay. Only draw links whose two
 // endpoints are visible on this level; do not change fit or hit testing.
 const flow=document.createElement('canvas');
 flow.className='se-plan-flow';flow.setAttribute('aria-hidden','true');
 Object.assign(flow.style,{position:'absolute',inset:'0',pointerEvents:'none'});
 map.getViewport().append(flow);
 map.on('postrender',()=>{
  const edges=documentData.process?.elements?.edges;
  if(!edges?.length){flow.hidden=true;return;}
  const [w,h]=map.getSize()||[];
  if(!w||!h)return;
  const ratio=Math.min(window.devicePixelRatio||1,2);
  if(flow.width!==Math.round(w*ratio)||flow.height!==Math.round(h*ratio)){
   flow.width=Math.round(w*ratio);flow.height=Math.round(h*ratio);
   flow.style.width=w+'px';flow.style.height=h+'px';
  }
  const ctx=flow.getContext('2d');
  ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
  const anchors=new Map();
  function anchor(key){
   if(!key.startsWith('canvas:'))return;
   if(anchors.has(key))return anchors.get(key);
   const f=source.getFeatureById(key.slice(7)),n=f?.get('node');
   if(!n||!ruleVisual(n,states.get(n.id)).visible||layerFor(documentData,n.layer_id)?.opacity===0)return;
   const p=map.getPixelFromCoordinate(ol.extent.getCenter(f.getGeometry().getExtent()));
   anchors.set(key,p);return p;
  }
  let count=0;
  for(const edge of edges){
   if(edge.src!=='manual'||!edge.id.startsWith('canvas:'))continue;
   const a=anchor(edge.source),b=anchor(edge.target);
   if(!a||!b)continue;
   const dx=b[0]-a[0],dy=b[1]-a[1],length=Math.hypot(dx,dy);
   if(length<48)continue;
   const vertical=Math.abs(dx)<Math.abs(dy);
   const gap=Math.min(length*.33,vertical?18:46);
   // Device labels sit above their footprints. Leave extra space on that side.
   const extra=vertical?Math.min(24,length-2*gap-14):0;
   const start=gap+(dy<0?extra:0),end=length-gap-(dy>0?extra:0);
   ctx.save();ctx.translate(...a);ctx.rotate(Math.atan2(dy,dx));
   ctx.beginPath();ctx.moveTo(start,0);ctx.lineTo(end,0);
   ctx.lineTo(end-7,-5);ctx.moveTo(end,0);ctx.lineTo(end-7,5);
   ctx.lineCap='round';ctx.lineJoin='round';
   ctx.lineWidth=5;ctx.strokeStyle='rgba(255,255,255,.9)';ctx.stroke();
   ctx.lineWidth=2.5;ctx.strokeStyle='#006a80';ctx.stroke();ctx.restore();
   count++;
  }
  flow.hidden=!count;
 });
 // The node array is the drawing order within each layer; it is already saved with the scene.
 const handles=document.createElement('div');handles.className='se-map-handles';host.append(handles);
 const menu=document.createElement('div');menu.className='se-map-context';menu.hidden=true;menu.setAttribute('role','menu');host.append(menu);
 let resizeDrag=null;
 function updateHandles(){
  const f=source.getFeatureById(selected),g=f?.getGeometry();
  if(!f||!g||!editable(f)||!['select','translate'].includes(mode)||g.getType()==='Point'){handles.replaceChildren();return;}
  const extent=g.getExtent(),corners=[[extent[0],extent[1]],[extent[0],extent[3]],[extent[2],extent[1]],[extent[2],extent[3]]];
  if(!handles.children.length)for(let i=0;i<4;i++){const b=document.createElement('button');b.type='button';b.dataset.seResizeHandle=String(i);b.setAttribute('aria-label','拖动缩放选中组件');b.title='拖动等比缩放';handles.append(b);}
  corners.forEach((point,i)=>{const p=map.getPixelFromCoordinate(point),b=handles.children[i];if(p){b.style.left=p[0]+'px';b.style.top=p[1]+'px';}});
 }
 handles.addEventListener('pointerdown',e=>{const b=e.target.closest('[data-se-resize-handle]'),f=source.getFeatureById(selected);if(!b||!f||!editable(f))return;e.preventDefault();e.stopPropagation();const geometry=f.getGeometry().clone(),center=[f.get('node').position[0],-f.get('node').position[2]],rect=host.getBoundingClientRect(),point=map.getCoordinateFromPixel([e.clientX-rect.left,e.clientY-rect.top]),distance=Math.hypot(point[0]-center[0],point[1]-center[1]);if(distance<1e-8)return;resizeDrag={f,geometry,center,distance,factor:1,id:selected};b.setPointerCapture(e.pointerId);});
 handles.addEventListener('pointermove',e=>{if(!resizeDrag)return;e.preventDefault();e.stopPropagation();const rect=host.getBoundingClientRect(),p=map.getCoordinateFromPixel([e.clientX-rect.left,e.clientY-rect.top]),s=resizeDrag.f.get('node').scale||[1,1,1],min=Math.max(...s.map(v=>.01/v)),max=Math.min(...s.map(v=>100/v));resizeDrag.factor=Math.max(min,Math.min(max,Math.hypot(p[0]-resizeDrag.center[0],p[1]-resizeDrag.center[1])/resizeDrag.distance));const g=resizeDrag.geometry.clone();g.scale(resizeDrag.factor,resizeDrag.factor,resizeDrag.center);resizeDrag.f.setGeometry(g);updateHandles();});
 function finishResize(e,cancel=false){if(!resizeDrag)return;e.preventDefault();e.stopPropagation();const drag=resizeDrag;resizeDrag=null;drag.f.setGeometry(drag.geometry);if(!cancel&&Math.abs(drag.factor-1)>.001)options.onResize?.(drag.id,drag.factor);else updateHandles();}
 handles.addEventListener('pointerup',e=>finishResize(e));handles.addEventListener('pointercancel',e=>finishResize(e,true));
 function closeMenu(){menu.hidden=true;menu.replaceChildren();}
 menu.addEventListener('pointerdown',e=>e.stopPropagation());
 menu.addEventListener('click',e=>e.stopPropagation());
 host.addEventListener('contextmenu',e=>{if(!options.editable||!['select','translate'].includes(mode))return;e.preventDefault();e.stopPropagation();const features=map.getFeaturesAtPixel(map.getEventPixel(e),{layerFilter:l=>vectors.includes(l),hitTolerance:3}),unique=[...new Map(features.map(f=>[f.getId(),f])).values()];if(!unique.length){closeMenu();return;}const chosen=unique.find(f=>f.getId()===selected)||unique[0];select(chosen.getId());options.onSelect?.(chosen.getId());menu.replaceChildren();const edit=document.createElement('button');edit.type='button';edit.setAttribute('role','menuitem');edit.textContent='编辑';edit.disabled=!editable(chosen);edit.onclick=()=>{closeMenu();options.onEdit?.(chosen.getId());};menu.append(edit);if(unique.length>1){const title=document.createElement('div');title.className='se-map-context-title';title.textContent='选择重叠组件';menu.append(title);for(const f of unique){const b=document.createElement('button');b.type='button';b.setAttribute('role','menuitem');b.textContent=(f.getId()===selected?'✓ ':'')+(f.get('node').name||'未命名组件');b.onclick=()=>{select(f.getId());options.onSelect?.(f.getId());closeMenu();};menu.append(b);}}for(const [label,delta] of [['上移一层',1],['下移一层',-1]]){const b=document.createElement('button');b.type='button';b.setAttribute('role','menuitem');b.textContent=label;b.disabled=!editable(chosen);b.onclick=()=>{options.onOrder?.(chosen.getId(),delta);closeMenu();};menu.append(b);}menu.hidden=false;const rect=host.getBoundingClientRect();menu.style.left=Math.max(0,Math.min(e.clientX-rect.left,rect.width-menu.offsetWidth))+'px';menu.style.top=Math.max(0,Math.min(e.clientY-rect.top,rect.height-menu.offsetHeight))+'px';});
 host.addEventListener('pointerdown',e=>{if(!menu.contains(e.target))closeMenu();});host.addEventListener('keydown',e=>{if(e.key==='Escape')closeMenu();});map.on('postrender',updateHandles);
 const selectedFeatures=new ol.Collection(),modifyFeatures=new ol.Collection();
 function editable(feature){return options.editable&&!locked(documentData,feature?.get('node'));}
 function clearTools(){for(const interaction of[drawing,modifying,translating,snap])if(interaction)map.removeInteraction(interaction);drawing=modifying=translating=snap=null;}
 function setTool(next){mode=next;clearTools();host.style.cursor=next==='calibrate'?'crosshair':'';if(!options.editable)return;
  if(['Point','LineString','Polygon','Rectangle'].includes(next)){drawing=new ol.interaction.Draw({type:next==='Rectangle'?'Circle':next,geometryFunction:next==='Rectangle'?ol.interaction.Draw.createBox():undefined});drawing.on('drawend',e=>{const geometry=format.writeGeometryObject(e.feature.getGeometry());options.onDraw?.(geometry);});map.addInteraction(drawing);}
  else if(next==='modify'){modifying=new ol.interaction.Modify({features:modifyFeatures});modifying.on('modifyend',e=>{for(const f of e.features.getArray())if(editable(f)&&f.get('node').kind==='map_feature')options.onGeometry?.(f.getId(),format.writeGeometryObject(f.getGeometry()));});map.addInteraction(modifying);}
  else if(next==='translate'||next==='select'){translating=new ol.interaction.Translate({features:selectedFeatures,filter:editable});let starts=new Map();translating.on('translatestart',e=>{starts=new Map(e.features.getArray().map(f=>[f.getId(),f.getGeometry().getExtent().slice()]));});translating.on('translateend',e=>{const moved=[];for(const f of e.features.getArray()){const a=starts.get(f.getId()),b=f.getGeometry().getExtent();if(a&&editable(f)&&(Math.abs(b[0]-a[0])>1e-8||Math.abs(b[1]-a[1])>1e-8)){moved.push(f.getId());options.onMove?.(f.getId(),b[0]-a[0],-(b[1]-a[1]));}}if(moved.length)suppressClickUntil=performance.now()+400;});map.addInteraction(translating);}
  snap=new ol.interaction.Snap({source});map.addInteraction(snap);
 }
 map.on('singleclick',e=>{const world=[e.coordinate[0],-e.coordinate[1]];options.onCoordinate?.(world);if(mode==='calibrate'){options.onCalibrationPick?.(world);return;}if(performance.now()<suppressClickUntil)return;if(!['select','translate','modify'].includes(mode))return;const feature=map.forEachFeatureAtPixel(e.pixel,f=>f,{layerFilter:l=>vectors.includes(l)});select(feature?.getId()||'');options.onSelect?.(selected);});
 map.on('dblclick',e=>{if(!['select','translate','modify'].includes(mode))return;const f=map.forEachFeatureAtPixel(e.pixel,f=>f,{layerFilter:l=>vectors.includes(l)});if(f){select(f.getId());options.onEdit?.(f.getId());e.preventDefault();}});
 map.on('pointermove',e=>options.onCoordinate?.([e.coordinate[0],-e.coordinate[1]]));
 function select(id){id=id||'';selected=id;selectedFeatures.clear();modifyFeatures.clear();const f=source.getFeatureById(id);if(f&&editable(f)){selectedFeatures.push(f);if(f.get('node').kind==='map_feature')modifyFeatures.push(f);}vectors.forEach(l=>l.changed());updateHandles();}
 function imageLayer(item,resource){const picture=new Image(),layer=new ol.layer.Image({opacity:1}),canvasSource=new ol.source.ImageCanvas({projection,ratio:1,canvasFunction:(extent,resolution,pixelRatio,size)=>{const canvas=document.createElement('canvas');canvas.width=size[0];canvas.height=size[1];if(picture.complete&&picture.naturalWidth){const sx=size[0]/(extent[2]-extent[0]),sy=size[1]/(extent[3]-extent[1]),m=item.transform,rx=resource.width/picture.naturalWidth,ry=resource.height/picture.naturalHeight,ctx=canvas.getContext('2d');ctx.setTransform(m[0]*rx*sx,m[2]*rx*sy,m[1]*ry*sx,m[3]*ry*sy,(m[4]-extent[0])*sx,(extent[3]+m[5])*sy);ctx.drawImage(picture,0,0);}return canvas;}});picture.onload=()=>canvasSource.changed();picture.onerror=()=>options.onError?.('底图读取失败，请重新导入');picture.src=resource.url;layer.setSource(canvasSource);return {layer,picture,item,resource};}
 function update(doc,metadata=[],ids=null,parentId=null){if(disposed)return;documentData=doc;resources=metadata;visibleIds=ids;rackSource.clear();for(const n of doc.nodes){if(n.kind!=='asrs'||(ids&&!ids.has(n.id))||layerFor(doc,n.layer_id)?.visible===false)continue;const p=n.params,depths=options.rackDepth?.(n.asrs_rack_id)||1,total=p.rows*p.cols*depths;if(!Number.isSafeInteger(total)||total<1||total>5000||total*p.levels>20000)continue;const polys=[];for(let row=1;row<=p.rows;row++)for(let col=1;col<=p.cols;col++)for(let depth=1;depth<=depths;depth++){const x=(col-.5-p.cols/2)*p.bay_width,z=(row-1-(p.rows-1)/2)*(p.row_depth+p.aisle_width)+((depth-.5)/depths-.5)*p.row_depth,hw=p.bay_width*.41,hd=p.row_depth/depths*.41,pts=[[x-hw,z-hd],[x+hw,z-hd],[x+hw,z+hd],[x-hw,z+hd],[x-hw,z-hd]].map(q=>{const v=worldPoint(n,q);return [v[0],-v[1]];});polys.push([pts]);}rackSource.addFeature(new ol.Feature({geometry:new ol.geom.MultiPolygon(polys)}));}const restore=selected;source.clear();for(const n of doc.nodes){if(ids&&!ids.has(n.id)||layerFor(doc,n.layer_id)?.visible===false)continue;const geometry=mapGeometry(n,options.getBounds?.(n.id));if(!geometry)continue;const feature=format.readFeature({type:'Feature',geometry,properties:{}},{featureProjection:projection,dataProjection:projection});feature.setId(n.id);feature.set('node',n);source.addFeature(feature);}select(restore);
  for(const image of images.values())map.removeLayer(image.layer);images.clear();for(const b of doc.gis?.basemaps||[]){const resource=resources.find(r=>r.id===b.image_id);if(!resource)continue;const entry=imageLayer(b,resource),l=layerFor(doc,b.layer_id);let valid=b.parent_id==null||b.parent_id===parentId;for(let n=doc.nodes.find(n=>n.id===parentId);n;n=doc.nodes.find(p=>p.id===n.parent_id))if(n.id===b.parent_id)valid=true;entry.layer.setVisible(valid&&l?.visible!==false);entry.layer.setOpacity(l?.opacity??1);entry.layer.setZIndex((doc.gis?.layers.findIndex(l=>l.id===b.layer_id)||0)*10);map.addLayer(entry.layer);images.set(b.id,entry);}for(const layer of vectors.slice(1))map.removeLayer(layer);vectors.length=1;vector.setZIndex(Math.max(0,doc.gis?.layers.findIndex(l=>l.id==='00000000000000000000000000000001')||0)*10);for(const [i,layer]of(doc.gis?.layers||[]).entries()){const vectorLayer=new ol.layer.Vector({source,style:(f,r)=>f.get('node').layer_id===layer.id?styleFor(f,r):[]});vectorLayer.setZIndex(i*10);map.addLayer(vectorLayer);vectors.push(vectorLayer);}map.updateSize();setTool(mode);
 }
 function fit(){map.updateSize();let extent=source.isEmpty()?null:source.getExtent().slice();{for(const {item,resource,layer}of images.values()){if(!layer.getVisible())continue;const points=[[0,0],[resource.width,0],[resource.width,resource.height],[0,resource.height]].map(p=>affine(item.transform,p)).map(p=>[p[0],-p[1]]),box=[Math.min(...points.map(p=>p[0])),Math.min(...points.map(p=>p[1])),Math.max(...points.map(p=>p[0])),Math.max(...points.map(p=>p[1]))];extent=extent?ol.extent.extend(extent,box):box;}}if(extent)map.getView().fit(extent,{padding:[45,60,45,60],maxZoom:20,duration:0});}
 const rackSource=new ol.source.Vector(),rackLayer=new ol.layer.Vector({source:rackSource,style:new ol.style.Style({stroke:new ol.style.Stroke({color:'rgba(27,70,98,.85)',width:1}),fill:new ol.style.Fill({color:'rgba(194,225,231,.68)'})})});rackLayer.setZIndex(9999);map.addLayer(rackLayer);
 const slotSource=new ol.source.Vector(),slotLayer=new ol.layer.Vector({source:slotSource,style:new ol.style.Style({image:new ol.style.Circle({radius:7,fill:new ol.style.Fill({color:'#f59e0b'}),stroke:new ol.style.Stroke({color:'#ffffff',width:2})})})});slotLayer.setZIndex(10001);map.addLayer(slotLayer);
 const controlSource=new ol.source.Vector(),controlLayer=new ol.layer.Vector({source:controlSource,style:f=>new ol.style.Style({image:new ol.style.Circle({radius:6,fill:new ol.style.Fill({color:'#ef4444'}),stroke:new ol.style.Stroke({color:'#fff',width:2})}),text:new ol.style.Text({text:String(f.get('number')),offsetY:-14,fill:new ol.style.Fill({color:'#dc2626'}),stroke:new ol.style.Stroke({color:'#fff',width:3})})})});controlLayer.setZIndex(10000);map.addLayer(controlLayer);setTool('select');return {slotPreview(point){slotSource.clear();if(point)slotSource.addFeature(new ol.Feature({geometry:new ol.geom.Point([point[0],-point[1]])}));},controlPoints(points){controlSource.clear();points.forEach((p,i)=>controlSource.addFeature(new ol.Feature({geometry:new ol.geom.Point([p[0],-p[1]]),number:i+1})));},update,select,setTool,fit,resize(){map.updateSize();},center(){const c=map.getView().getCenter();return [c[0],-c[1]];},coordinate(event){const c=map.getEventCoordinate(event);return [c[0],-c[1]];},values(rows){states=new Map(rows.map(r=>[r.editor_id||r.id,r]));vectors.forEach(l=>l.changed());},highResolution(id){const image=images.get(id);if(image)image.picture.src=image.resource.original_url;},dispose(){disposed=true;clearTools();map.setTarget(null);map.dispose();host.replaceChildren();}};
}
