// Shared by authoring and published screens; navigation changes the view only.
export function levelNavigator(host,onSelect){
 if(!document.querySelector('link[data-level-navigation]')){const css=document.createElement('link');css.rel='stylesheet';css.href='/static/css/level_navigator.css'+new URL(import.meta.url).search;css.dataset.levelNavigation='1';document.head.append(css);}
 const rail=document.createElement('nav');rail.className='twin-level-rail';rail.setAttribute('aria-label','楼栋和楼层切换');rail.hidden=true;host.append(rail);
 rail.onclick=e=>{const button=e.target.closest('button[data-level]');if(button)onSelect(button.dataset.level);};
 return {update(items,active){rail.replaceChildren();rail.hidden=!items.length;if(!items.length)return;const sorted=[...items].sort((a,b)=>a.elevation!=null&&b.elevation!=null?b.elevation-a.elevation:a.name.localeCompare(b.name,'zh-CN',{numeric:true}));for(const row of [{id:'',name:'厂区'},...sorted]){const button=document.createElement('button');button.type='button';button.dataset.level=row.id;button.textContent=row.name;button.title=row.name+(row.elevation==null?'':' · 标高 '+Number(row.elevation).toFixed(2)+'米');button.setAttribute('aria-pressed',String(row.id===active));rail.append(button);}},dispose(){rail.remove();}};
}
