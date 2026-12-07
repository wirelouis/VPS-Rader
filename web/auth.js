/* Shared, cookie-based Telegram account state. No private data is cached. */
(()=>{'use strict';
let state={state:'checking'},inflight=null,revision=0,lastTouch=0;
const labels={checking:'Telegram · 检查中',connected:'Telegram · 已连接',disconnected:'连接 Telegram',expired:'Telegram · 已过期',unverified:'Telegram · 暂无法验证'};
function publish(data){state=data;const node=document.getElementById('telegram-account');if(node){node.textContent=labels[data.state]||labels.unverified;node.dataset.state=data.state}window.dispatchEvent(new CustomEvent('radar-auth',{detail:data}))}
function legacy(){try{return sessionStorage.getItem('radar-session')||''}catch{return ''}}
function clearLegacy(){try{sessionStorage.removeItem('radar-session')}catch{}}
async function raw(path,body,old=false){const c=new AbortController(),timer=setTimeout(()=>c.abort(),25000);try{const token=old?legacy():'';let r=await fetch(path,{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json',...(token?{'Authorization':'Bearer '+token}:{})},body:JSON.stringify(body),signal:c.signal});const d=await r.json();if(!r.ok){const e=new Error(d.error||'操作失败');e.status=r.status;throw e}return d}finally{clearTimeout(timer)}}
async function refresh(){if(inflight)return inflight;const rev=revision;inflight=(async()=>{try{const data=await raw('/api/subscriptions',{action:'session'},true);if(rev===revision){clearLegacy();publish(data)}return state}catch{if(rev===revision)publish({state:'unverified'});return state}finally{inflight=null}})();return inflight}
function broadcast(){revision++;clearLegacy();publish({state:'checking'});try{localStorage.setItem('radar.account.changed',Date.now()+':'+Math.random())}catch{};if(inflight)inflight.finally(refresh);else refresh()}
async function request(action,extra={}){if(legacy())await refresh();const rev=revision;try{const data=await raw('/api/subscriptions',{action,...extra});if(rev!==revision)throw new Error('账号连接已变化，请重试。');if(['logout','logout_all'].includes(action)||data.signed_out)broadcast();return data}catch(e){if(e.status===401){clearLegacy();publish({state:'expired'});refresh()}throw e}}
function touch(event){if(!event.isTrusted||document.hidden||state.state!=='connected'||Date.now()-lastTouch<3600000)return;lastTouch=Date.now();let rev=revision;raw('/api/subscriptions',{action:'touch'}).then(d=>{if(rev===revision)publish(d)}).catch(()=>{})}
window.addEventListener('storage',e=>{if(e.key==='radar.account.changed'){revision++;clearLegacy();publish({state:'checking'});if(inflight)inflight.finally(refresh);else refresh()}});
window.addEventListener('online',refresh);window.addEventListener('offline',()=>publish({state:'unverified'}));window.addEventListener('pageshow',refresh);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});
setInterval(()=>{if(!document.hidden&&state.state==='connected')refresh()},60000);
document.addEventListener('pointerdown',touch);document.addEventListener('keydown',touch);
window.RadarAuth={raw,request,refresh,broadcast,get state(){return state}};
})();
