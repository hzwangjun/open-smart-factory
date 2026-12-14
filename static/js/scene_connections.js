// Canvas IDs stay stable when a workshop or machine is renamed. Only manage
// connections drawn here. Route imports and their layer assignments stay intact.
const key=n=>'canvas:'+n.id;
const owned=item=>item.src==='manual'&&item.id.startsWith('canvas:');

function scopes(doc){
 const rooms=doc.nodes.filter(n=>n.navigation?.role==='workshop');
 const groups=[{id:'plant',name:'车间之间',nodes:rooms}];
 rooms.forEach((room,i)=>{
  const nodes=doc.nodes.filter(n=>n.parent_id===room.id&&['device','rack'].includes(n.navigation?.role));
  groups.push({id:room.id,name:room.name.slice(0,45)+' · 设备工序 '+(i+1),nodes});
 });
 return groups;
}

// Longest path on the acyclic part puts parallel devices in separate rows.
// A feedback loop is valid for rework. Keep its members in stable model order.
function layout(ids,lines){
 const state=new Map([...ids].map(id=>[id,{column:0,incoming:0,next:[]}]));
 for(const edge of lines){
  state.get(edge.source).next.push(edge.target);
  state.get(edge.target).incoming++;
 }
 const queue=[...state.values()].filter(n=>n.incoming===0);
 for(const n of queue)for(const id of n.next){
  const child=state.get(id);
  child.column=Math.max(child.column,n.column+1);
  if(--child.incoming===0)queue.push(child);
 }
 const rows=new Map();
 let tail=Math.max(...[...state.values()].map(n=>n.column));
 for(const n of state.values()){
  if(n.incoming)n.column=++tail;
  n.row=rows.get(n.column)||0;
  rows.set(n.column,n.row+1);
 }
 return state;
}

export function syncConnections(doc){
 const items=doc.process?.elements;
 if(!items?.edges?.some(owned)&&!items?.nodes?.some(owned))return;
 const nodes=items.nodes.filter(n=>!owned(n)),edges=items.edges.filter(e=>!owned(e));
 const manual=items.edges.filter(owned);
 for(const group of scopes(doc)){
  const ids=new Set(group.nodes.map(key));
  const lines=manual.filter(e=>ids.has(e.source)&&ids.has(e.target));
  if(!lines.length)continue;
  const used=new Set(lines.flatMap(e=>[e.source,e.target]));
  const diagram_id=group.name;
  const positions=layout(used,lines);
  for(const n of group.nodes){
   if(!used.has(key(n)))continue;
   const {column,row}=positions.get(key(n));
   nodes.push({id:key(n),type:group.id==='plant'?'step':'machine',label:n.name,
    x:40+column*240,y:60+row*100,w:168,h:64,diagram_id,src:'manual'});
  }
  for(const line of lines)edges.push({...line,diagram_id});
 }
 if(nodes.length>200||edges.length>400)throw Error('组态图最多有 200 个节点、400 条连线，请减少连线。');
 items.nodes=nodes;items.edges=edges;
}

export function connectPanel($,{documentData,canWrite,change,uuid}){
 const panel=$('seConnections'),scope=$('seScope'),board=$('seFlowBoard'),message=$('seFlowMessage');
 let source='';
 function button(text,action){
  const b=document.createElement('button');
  b.type='button';b.textContent=text;b.title=text;b.disabled=!canWrite;b.onclick=action;
  return b;
 }
 function draw(){
  if(panel.hidden)return;
  const doc=documentData(),groups=scopes(doc),previous=scope.value;
  scope.replaceChildren(...groups.map(g=>new Option(g.name,g.id)));
  const group=groups.find(g=>g.id===previous)||groups[0];
  scope.value=group.id;
  const ids=new Map(group.nodes.map((n,i)=>[key(n),i]));
  if(!ids.has(source))source='';
  const lines=(doc.process?.elements?.edges||[]).filter(e=>owned(e)&&ids.has(e.source)&&ids.has(e.target));
  board.replaceChildren();$('seFlowList').replaceChildren();
  const enough=group.nodes.length>1;
  message.textContent=!enough?(group.id==='plant'?'需至少两个车间。可切换到车间内配置设备工序。':'当前车间至少需要两台设备。'):
   source?'请选择右侧的下一道工序。':'先点左侧起点，再点右侧终点。连线仅用于展示。';
  if(!enough)return;
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 160 '+group.nodes.length*52);
  svg.setAttribute('preserveAspectRatio','none');
  svg.innerHTML='<defs><marker id="seFlowHead" viewBox="0 0 8 8" refX="8" refY="4" markerWidth="5" markerHeight="5" orient="auto"><path d="M0 0L8 4L0 8Z" fill="currentColor"/></marker></defs>';
  board.append(svg);
  for(const n of group.nodes){
   const id=key(n);
   const start=button(n.name,()=>{source=source===id?'':id;draw();});
   start.dataset.from=n.id;start.setAttribute('aria-pressed',String(source===id));
   const end=button(n.name,()=>{
    const edge={id:'canvas:'+uuid(),source,target:id,type:'material',src:'manual',diagram_id:group.name};
    source='';
    change(()=>{
     doc.process??={layers:[],elements:{nodes:[],edges:[]}};
     doc.process.elements.edges.push(edge);
    });
   });
   end.dataset.to=n.id;
   end.disabled=!canWrite||!source||source===id||lines.some(e=>e.source===source&&e.target===id);
   board.append(start,end);
  }
  for(const edge of lines){
   const a=ids.get(edge.source),b=ids.get(edge.target),y=a*52+26,z=b*52+26;
   const path=document.createElementNS(svg.namespaceURI,'path');
   path.setAttribute('d','M0 '+y+' C80 '+y+',80 '+z+',159 '+z);
   path.setAttribute('stroke','currentColor');path.setAttribute('fill','none');
   path.setAttribute('stroke-width','2');path.setAttribute('marker-end','url(#seFlowHead)');
   svg.append(path);
   const label=group.nodes[a].name+' → '+group.nodes[b].name;
   const remove=button(label+' ×',()=>change(()=>{
    const items=doc.process.elements;
    items.edges=items.edges.filter(e=>e.id!==edge.id);
   }));
   remove.setAttribute('aria-label','删除连线 '+label);
   $('seFlowList').append(remove);
  }
 }
 function show(open){
  panel.hidden=!open;source='';
  $('seConnect').setAttribute('aria-pressed',String(open));
  if(open)draw();
 }
 scope.onchange=()=>{source='';draw();};
 $('seConnect').onclick=()=>show(panel.hidden);
 $('seFlowClose').onclick=()=>show(false);
 return {draw,close:()=>show(false)};
}
