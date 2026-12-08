/* HttpOnly Cookie is the login credential. The random browser identifier is
 * non-authorizing, used only for account-scoped device reuse after approval. */
(()=>{'use strict';
let state={state:'checking'},inflight=null,revision=0,lastAttempt=-Infinity;
const labels={checking:'Telegram · 检查中',connected:'Telegram · 已连接',disconnected:'连接 Telegram',expired:'Telegram · 已过期',unverified:'Telegram · 连接恢复中'};
function publish(data){state=data;const node=document.getElementById('telegram-account');if(node){node.textContent=labels[data.state]||labels.unverified;node.dataset.state=data.state}window.dispatchEvent(new CustomEvent('radar-auth',{detail:data}))}
function legacy(){try{return sessionStorage.getItem('radar-session')||''}catch{return ''}}
function clearLegacy(){try{sessionStorage.removeItem('radar-session')}catch{}}
function browserId(){try{let id=localStorage.getItem('radar.browser.v1');if(!/^[0-9a-f]{64}$/.test(id||'')){const bytes=crypto.getRandomValues(new Uint8Array(32));id=Array.from(bytes,x=>x.toString(16).padStart(2,'0')).join('');localStorage.setItem('radar.browser.v1',id);id=localStorage.getItem('radar.browser.v1')}return /^[0-9a-f]{64}$/.test(id||'')?id:''}catch{return ''}}
async function raw(path,body,old=false,expectedRevision=null){
 const work=async()=>{if(expectedRevision!==null&&expectedRevision!==revision)throw Error('账号连接已变化，请重试。');
 const c=new AbortController(),timer=setTimeout(()=>c.abort(),25000);
 try{const token=old?legacy():'',device=browserId();let r=await fetch(path,{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json',...(token?{'Authorization':'Bearer '+token}:{}),...(device?{'X-Radar-Device':device}:{})},body:JSON.stringify(body),signal:c.signal});const d=await r.json();if(!r.ok){const e=new Error(d.error||'操作失败');e.status=r.status;throw e}return d}finally{clearTimeout(timer)}};
 // Serialize cookie-changing requests across tabs when Web Locks is available.
 return navigator.locks?.request?navigator.locks.request('radar-auth-v1',work):work()
}
function refresh(){
 const rev=revision;
 if(inflight){return inflight.rev===rev?inflight.promise:inflight.promise.then(()=>refresh())}
 lastAttempt=performance.now();
 const entry={rev,promise:null};inflight=entry;
 entry.promise=(async()=>{try{const data=await raw('/api/subscriptions',{action:'session',active:!document.hidden},true,rev);if(rev===revision){clearLegacy();publish(data)}}catch{if(rev===revision)publish({state:'unverified'})}finally{if(inflight===entry)inflight=null}return state})();
 return entry.promise
}
function invalidate(){revision++;clearLegacy();publish({state:'checking'});return refresh()}
function broadcast(){try{localStorage.setItem('radar.account.changed',Date.now()+':'+Math.random())}catch{}return invalidate()}
async function request(action,extra={}){
 if(legacy())await refresh();
 if(state.state!=='connected')throw Error('正在确认账号连接，请稍后重试。');
 const rev=revision,device=state.device;
 try{const data=await raw('/api/subscriptions',{action,...extra,...(device?{expected_device:device}:{})},false,rev);
 if(rev!==revision)throw Error('账号连接已变化，请重试。');
 if(['logout','logout_all'].includes(action)||data.signed_out)broadcast();
 return data
 }catch(e){if(e.status===401||e.status===409)refresh();throw e}
}
function touch(event){if(!event.isTrusted||document.hidden||performance.now()-lastAttempt<60000)return;refresh()}
window.addEventListener('storage',e=>{if(e.key==='radar.account.changed')invalidate()});
window.addEventListener('online',refresh);window.addEventListener('offline',()=>publish({state:'unverified'}));window.addEventListener('pageshow',refresh);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});
// Retry failures while visible, including a temporarily unavailable backend.
// Normal foreground use renews the session; the server throttles writes.
setInterval(()=>{if(document.hidden||!['checking','connected','unverified'].includes(state.state))return;
 if(performance.now()-lastAttempt>=(state.state==='connected'?60000:5000))refresh()},5000);
document.addEventListener('pointerdown',touch);document.addEventListener('keydown',touch);
window.RadarAuth={raw,request,refresh,broadcast,get state(){return state}};
})();
