export const $ = id => document.getElementById(id);
export const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export function notice(message, error=false) { $('notice').textContent=message; $('notice').classList.toggle('error',error); }
export async function call(path, method='GET', body) {
  const headers={'Accept':'application/json','X-CSRFToken':document.querySelector('meta[name="csrf-token"]').content};
  if (body && !(body instanceof FormData)) { headers['Content-Type']='application/json'; body=JSON.stringify(body); }
  const response=await fetch(path,{method,headers,body,credentials:'same-origin'});
  const raw=await response.text(); let data;
  try { data=raw?JSON.parse(raw):{}; } catch { throw Error('接口未返回有效 JSON，请检查登录状态'); }
  if (!response.ok) throw Error(data.message || data.detail || JSON.stringify(data));
  return data.data ?? data;
}
export function action(fn) { return async event => { const button=event?.currentTarget; try { if(button)button.disabled=true; await fn(event); } catch(error){notice(error.message,true);} finally{if(button)button.disabled=false;} }; }

export function ui(root) {
  const $ = id => root.querySelector('[id="'+id+'"]');
  const notice = (message,error=false) => {const el=$('notice');if(!el)return;el.textContent=message;el.classList.toggle('error',error);};
  const action = fn => async event => {const button=event?.currentTarget;try{if(button)button.disabled=true;await fn(event);}catch(error){notice(error.message,true);}finally{if(button)button.disabled=false;}};
  return {$,notice,action};
}
