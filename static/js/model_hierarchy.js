export function hierarchy(container,model,render,onSelect=()=>{},includeRoot=false,semanticOnly=false){
 container.replaceChildren();let selected=null;const rows=[];
 const tools=document.createElement('div');tools.className='hierarchy-tools';
 const search=document.createElement('input');search.placeholder='查找楼层、分组或组件';search.setAttribute('aria-label','查找模型组件');search.setAttribute('autocomplete','off');
 const all=document.createElement('button');all.type='button';all.textContent='显示全部';
 const isolate=document.createElement('button');isolate.type='button';isolate.textContent='仅显示选中';isolate.disabled=true;
 tools.append(search,all,isolate);container.append(tools);
 const tree=document.createElement('div');tree.className='hierarchy-tree';tree.setAttribute('aria-label','模型层级');container.append(tree);
 function add(object,parent,depth){
  if(semanticOnly&&!object.userData.canvas_id){let owner=object.parent;while(owner&&!owner.userData.canvas_id)owner=owner.parent;if(owner?.userData.canvas_kind!=='model'){object.children.forEach(child=>add(child,parent,depth));return;}}
  const details=document.createElement('details');details.open=depth<2;details.className='hierarchy-node';
  const row=document.createElement('summary');const check=document.createElement('input');check.type='checkbox';check.checked=object.visible;check.setAttribute('autocomplete','off');
  const title=object.userData.twinNavigation?.label||object.userData.cad_name||object.name||'未命名分组';check.setAttribute('aria-label','显示 '+title);
  const button=document.createElement('button');button.type='button';button.textContent=title+(object.userData.cad_layers?.length?' ['+object.userData.cad_layers.join(', ')+']':'');button.title=button.textContent;
  row.append(check,button);details.append(row);parent.append(details);rows.push({object,details,check,title});
  check.onclick=e=>{e.stopPropagation();object.visible=check.checked;object.userData.userHidden=!check.checked;render();};button.onclick=e=>{e.preventDefault();if(onSelect(object)===false)return;selected=object;isolate.disabled=false;container.querySelectorAll('.is-selected').forEach(el=>el.classList.remove('is-selected'));row.classList.add('is-selected');};
  object.children.forEach(child=>add(child,details,depth+1));
 }
 if(includeRoot)add(model,tree,0);else model.children.forEach(child=>add(child,tree,0));
 if(!rows.length)add(model,tree,0);
 search.oninput=()=>{const q=search.value.toLowerCase();for(const {details,title} of rows){details.hidden=!!q&&!details.textContent.toLowerCase().includes(q);if(q)details.open=true;}};
 all.onclick=()=>{model.traverse(o=>{o.visible=true;o.userData.userHidden=false;});rows.forEach(r=>r.check.checked=true);render();};
 isolate.onclick=()=>{if(!selected)return;const keep=new Set();selected.traverse(o=>keep.add(o));for(let p=selected;p;p=p.parent)keep.add(p);model.traverse(o=>{o.visible=keep.has(o);o.userData.userHidden=!o.visible;});rows.forEach(r=>r.check.checked=r.object.visible);render();};
 return {clearSelection(){selected=null;isolate.disabled=true;container.querySelectorAll('.is-selected').forEach(el=>el.classList.remove('is-selected'));},select:object=>{const row=rows.find(r=>r.object===object);if(row){for(let p=row.details.parentElement;p&&p!==tree;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;row.details.querySelector('button').click();row.details.scrollIntoView({block:'nearest'});}},count:rows.length};
}
