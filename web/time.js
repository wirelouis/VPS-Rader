/* Single clock for inventory, cache expiry, history and diagnostics.
 * No browser wall-clock input is used to claim fresh inventory.
 */
(function(root){
  'use strict';
  let anchor=null;
  const formatter=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  function absolute(ts,dateOnly=false){
    if(!Number.isFinite(ts)||ts<=0)return '—';
    const p=Object.fromEntries(formatter.formatToParts(new Date(ts*1000)).map(x=>[x.type,x.value]));
    const day=p.year+'-'+p.month+'-'+p.day;
    return dateOnly?day:day+' '+p.hour+':'+p.minute+':'+p.second;
  }
  function calibrate(serverMs,elapsedMs=0){
    if(!Number.isFinite(serverMs)||serverMs<=0)return false;
    anchor={epoch:serverMs/1000+Math.max(0,elapsedMs)/2000,mono:performance.now()};
    return true;
  }
  function now(){return anchor?anchor.epoch+(performance.now()-anchor.mono)/1000:null}
  function relative(ts){
    const current=now();
    if(!Number.isFinite(ts)||ts<=0)return '—';
    if(current===null)return absolute(ts);
    const s=Math.max(0,Math.floor(current-ts));
    return s<1?'刚刚':s<60?s+' 秒前':s<3600?Math.floor(s/60)+' 分钟前':s<86400?Math.floor(s/3600)+' 小时前':s<604800?Math.floor(s/86400)+' 天前':absolute(ts,true);
  }
  function countdown(ts){
    if(!Number.isFinite(ts)||ts<=0||now()===null)return '—';
    const s=Math.max(0,Math.ceil(ts-now()));
    return s===0?'即将执行':s<60?s+' 秒后':s<3600?Math.ceil(s/60)+' 分钟后':Math.ceil(s/3600)+' 小时后';
  }
  function label(ts,mode='relative',prefix='',tag='small'){
    const el=document.createElement(tag);
    el.dataset.radarTime=String(ts??'');el.dataset.timeMode=mode;el.dataset.timePrefix=prefix;
    if(Number.isFinite(ts)&&ts>0){el.title=absolute(ts)+' UTC+8';if(tag==='time')el.dateTime=new Date(ts*1000).toISOString()}
    update(el);return el;
  }
  function update(el){
    const ts=Number(el.dataset.radarTime),mode=el.dataset.timeMode;
    el.textContent=(el.dataset.timePrefix||'')+(mode==='absolute'?absolute(ts):mode==='date'?absolute(ts,true):mode==='countdown'?countdown(ts):relative(ts));
  }
  function tick(){document.querySelectorAll('[data-radar-time]').forEach(update)}
  root.RadarTime=Object.freeze({absolute,relative,countdown,calibrate,now,label,tick});
})(globalThis);
