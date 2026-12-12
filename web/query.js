/* Pure client counterpart of radar_contract.py. Data definitions arrive
 * from the server-generated contract script. No separate provider lists.
 */
(function(root){
'use strict';
const C=root.RadarContract;
function fold(value){return Array.from(String(value??'').normalize('NFKC'),c=>C.folds[c]??c.toLowerCase()).join('').trim()}
// One alternative group plus any mandatory terms maps to the existing
// keyword / keyword_all subscription contract, with no saved-rule rewrite.
function keywords(value){
  const q=fold(value);
  if(!q)return {};
  const terms=q.split(/\s+/),groups=terms.filter(t=>t.includes('|'));
  if(!groups.length)return {keyword_all:terms};
  if(groups.length===1&&!/\s\||\|\s/.test(q)){
    const choices=groups[0].split('|').filter(Boolean);
    const must=terms.filter(t=>!t.includes('|'));
    return {...(must.length?{keyword_all:must}:{}),...(choices.length?{keyword:choices}:{})};
  }
  const phrases=q.split('|').map(x=>x.trim()).filter(Boolean);
  return phrases.length?{keyword:phrases}:{};
}
function region(term,p){const q=fold(term),d=p.display||{},code=C.region_aliases[q];if(!q)return true;if(['EU','OTHER','UNKNOWN'].includes(code))return (d.region_group||'UNKNOWN')===code;if(code)return code===d.country||code===d.location_code;return (d.region_search||'').includes(q)}
function route(term,p){let q=fold(term);if(!q)return true;q=C.route_aliases[q]||q;const d=p.display||{};return C.route_keys.includes(q)?(d.route_keys||[]).includes(q):(d.route_search||'').includes(q)}
function isSpecial(p){return typeof p.is_special==='boolean'?p.is_special:p.kind==='special'}
function observationClass(p){if(p.stock_verified&&['in','out'].includes(p.status))return 'verified';if(p.reference_stock)return 'reference';if((p.kind==='historical'||p.archived_at)&&!p.last_known_stock)return 'archive_only';return 'unobserved'}
function promotionCounts(rows){const x={total:0,verified:0,reference:0,archive_only:0,unobserved:0};const merchants=new Set();for(const p of rows){if(!isSpecial(p))continue;x.total++;x[observationClass(p)]++;merchants.add(p.merchant)}x.merchants=merchants.size;x.coverage=x.total?x.verified/x.total:null;return x}
function kindMatches(values,p){const s=isSpecial(p);return (values.includes('special')&&s)||(values.includes('historical')&&p.kind==='historical')||(!s&&p.kind!=='special'&&values.includes(p.kind))}
function matches(rule,p){
  const d=p.display||{},price=p.price_filter||{},specs=d.specs||{};
  if('merchant' in rule&&!rule.merchant.includes(p.merchant))return false;
  if('kind' in rule&&!kindMatches(rule.kind,p))return false;
  if('region' in rule&&!rule.region.some(x=>region(x,p)))return false;
  if('route' in rule&&!rule.route.some(x=>route(x,p)))return false;
  const search=d.search_text||'';
  if('keyword' in rule&&!rule.keyword.some(x=>search.includes(fold(x))))return false;
  if('keyword_all' in rule&&!rule.keyword_all.every(x=>search.includes(fold(x))))return false;
  for(const [k,field] of Object.entries(C.resource_fields)){
    if(!(k in rule))continue;
    if(k==='min_traffic'&&specs.traffic_unlimited===true)continue;
    if(specs[field]==null||specs[field]<rule[k])return false;
  }
  if(['currency','cycle','max_price'].some(k=>k in rule)){
    if(!price.currency)return false;
    if('currency' in rule&&rule.currency!==price.currency)return false;
    if('cycle' in rule&&rule.cycle!==price.cycle)return false;
    if('max_price' in rule&&(!('currency' in rule&&'cycle' in rule)||price.amount==null||price.amount>rule.max_price))return false;
  }
  return true;
}
function state(p){if(!p.stock_verified&&p.reference_stock?.recent===false)return 'out';return Object.hasOwn(C.stock_labels,p.status)?p.status:'out'}
function count(rows){const x={total:0,in:0,out:0,verified:0,fast:0,slow:0,fallback_out:0};
for(const p of rows){const s=state(p);x.total++;x[s]++;if(p.stock_verified){x.verified++;x[C.sources[p.inventory_source]?.cadence==='slow'?'slow':'fast']++}else if(s==='out')x.fallback_out++}
x.active=x.in+x.out;x.coverage=x.active?x.verified/x.active:null;return x}
root.RadarQuery=Object.freeze({fold,keywords,region,route,isSpecial,observationClass,promotionCounts,kindMatches,matches,state,count});
})(globalThis);
