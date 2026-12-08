"""Merchant registry and truthful per-provider coverage; local and upstream counts differ."""
import json
import radar_config as config_policy
from collections import defaultdict
from pathlib import Path
ROOT=Path(__file__).resolve().parent
ALL_MERCHANTS={x['id']:x for x in json.loads((ROOT/'data/merchants.json').read_text())}
RETIRED=frozenset(k for k,v in ALL_MERCHANTS.items() if v.get('retired'))
LOW_FREQUENCY=config_policy.LOW_FREQUENCY
REGISTRY={k:v for k,v in ALL_MERCHANTS.items() if k not in RETIRED}
ALIASES={}
for key,entry in ALL_MERCHANTS.items():
    for alias in (entry['name'],entry.get('display_name',key),*entry.get('aliases',[])):
        alias=alias.strip().casefold()
        if alias in ALIASES and ALIASES[alias]!=key:raise ValueError('duplicate merchant alias: '+alias)
        ALIASES[alias]=key

def canonical_merchant(value):
    if isinstance(value,dict):value=value.get('slug') or value.get('id') or value.get('name')
    key=str(value or '').strip().casefold()
    return ALIASES.get(key,key)

def public_merchants():
    return {k:{'id':k,'name':v['name'],'display_name':v.get('display_name',v['name']),
               'aliases':v.get('aliases',[]),'aggregate':bool(v.get('aggregate')),
               'adapter':v['adapter'],'metadata_only':bool(v.get('metadata_only'))}
            for k,v in REGISTRY.items()}

def link_hosts_for(key):
    entry=ALL_MERCHANTS.get(key,{})
    return set(entry.get('link_hosts',[]))|set(entry.get('hosts',[]))

# StockPing/KunAI cover these merchants; do not duplicate stock polling.
# PPFlight's dedicated official API also exposes an authoritative sales state.
AGGREGATE_STOCK_ONLY=frozenset(k for k,v in REGISTRY.items() if v.get('aggregate') and not v.get('official_stock'))
AGGREGATE_METADATA_ONLY=frozenset(k for k,v in REGISTRY.items() if v.get('metadata_only'))
DIRECT_STOCK_SOURCES=config_policy.DIRECT_STOCK_SOURCES

def hosts_for(key):
    return set(REGISTRY.get(key,{}).get('hosts',[]))

def coverage(products, health, config):
    from radar_contract import stock_counts,verified,promotion_counts
    from catalog_quality import is_special
    groups=defaultdict(list)
    for p in products:
        if p['merchant'] not in RETIRED:groups[p['merchant']].append(p)
    out=[]
    for key in sorted(set(REGISTRY)|set(groups)):
        entry=REGISTRY.get(key,{'id':key,'name':key,'adapter':'unregistered','aggregate':False,'pages':[]})
        rows=groups[key]; stats=stock_counts(rows);promo=promotion_counts(rows);live=[p for p in rows if verified(p)]
        fast=[p for p in live if p.get('inventory_source') not in LOW_FREQUENCY]
        slow=[p for p in live if p.get('inventory_source') in LOW_FREQUENCY]
        direct=[p for p in live if any(o.get('fresh') and o.get('status') in ('in','out') and o['source'] not in {'stockping','kunai',*config_policy.DMIT_SPECIAL_SOURCES,*LOW_FREQUENCY} for o in p.get('sources',[]))]
        seen={o['source'] for p in live for o in p.get('sources',[]) if o.get('fresh') and o.get('status') in ('in','out')}
        seen.update(p['reference_stock']['source'] for p in rows if p.get('reference_stock'))
        # Report actual relevant workers, not generic adapter labels. Aggregate
        # transport errors apply to its known merchants, even before any product exists.
        h=[x for x in health if x['name'].endswith('.'+key) or x['name']==key+'.snapshot']
        if key=='dmit':h += [x for x in health if x['name'].split('.')[0] in config_policy.DMIT_SPECIAL_SOURCES]
        if entry['aggregate']:
            h += [x for x in health if x['name'] in ('stockping.snapshot','kunai.snapshot')]
        h=list({x['name']:x for x in h}.values())
        active=[x for x in h if x['status']!='disabled']
        # Preserve the API's existing coverage state for scripts. Operational
        # status is a separate field; never call an unconnected catalogue live.
        if key in config.get('disabled_merchants',[]):monitor='disabled'
        elif fast:monitor='live'
        elif slow:monitor='low_frequency'
        elif any(x['status']=='starting' for x in active):monitor='starting'
        elif any(x['status'] in ('error','stale') for x in active):monitor='error'
        elif h and not active:monitor='disabled'
        elif rows:monitor='catalogued'
        else:monitor='pending' 
        specific=[x for x in active if x['name'].endswith('.'+key) or x['name']==key+'.snapshot' or key=='dmit' and x['name'].split('.')[0] in config_policy.DMIT_SPECIAL_SOURCES]
        relevant=specific or active
        if monitor=='disabled':operation='disabled'
        elif any(x['status'] in ('error','stale') for x in relevant):operation='degraded' if any(x['status']=='ok' for x in relevant) else 'error'
        elif any(x['status']=='ok' for x in relevant):operation='ok'
        elif any(x['status']=='starting' for x in relevant):operation='starting'
        else:operation='idle'
        if fast:status='live'
        elif slow:status='low_frequency'
        elif rows:status='catalogued'
        else:status='pending'
        out.append(dict(id=key,name=entry['name'],target=key in REGISTRY,aggregate_reported=entry['aggregate'],adapter=entry['adapter'],
            official_pages=entry['pages'],products=stats['total'],in_stock=stats['in'],out_of_stock=stats['out'],fresh=stats['verified'],fast_fresh=stats['fast'],slow_fresh=stats['slow'],direct_fresh=len(direct),fallback_out=stats['fallback_out'],active_products=stats['active'],inventory_coverage=stats['coverage'],check_failed=sum(p.get('inventory_state')=='check_failed' for p in rows),stale=sum(p.get('inventory_state')=='stale' for p in rows),catalog_only=sum(p.get('inventory_state')=='unverified' for p in rows),
            special=promo['total'],special_verified=promo['verified'],special_reference=promo['reference'],special_unobserved=promo['archive_only']+promo['unobserved'],special_archive_only=promo['archive_only'],special_no_current_observation=promo['unobserved'],promotion_counts=promo,reference_recent=sum(bool(p.get('reference_stock',{}).get('recent')) for p in rows if p.get('reference_stock') and not verified(p)),with_pid=sum(bool(p.get('pid')) for p in rows),
            sources=sorted(seen),state=status,monitor_state=monitor,operation_state=operation,last_stock_checked_at=max((p.get('stock_checked_at') or 0 for p in live),default=0) or None,checks=h))
    enabled=[x for x in out if x['target'] and x['monitor_state']!='disabled']
    enabled_ids={x['id'] for x in enabled};active_stats=stock_counts(p for p in products if p['merchant'] in enabled_ids)
    return {'target_merchants':len(REGISTRY),'enabled_merchants':len(enabled),'enabled_stock_counts':active_stats,'promotion_counts':promotion_counts(p for p in products if p['merchant'] in REGISTRY),'enabled_promotion_counts':promotion_counts(p for p in products if p['merchant'] in enabled_ids),'enabled_observed_merchants':sum(bool(x['fresh']) for x in enabled),'enabled_fast_merchants':sum(bool(x['fast_fresh']) for x in enabled),'catalogued_merchants':sum(bool(x['products']) for x in out if x['target']),
            'live_merchants':sum(bool(x['fast_fresh']) for x in out if x['target']), 'observed_merchants':sum(bool(x['fresh']) for x in out if x['target']), 'low_frequency_merchants':sum(bool(x['slow_fresh']) and not x['fast_fresh'] for x in out if x['target']),'direct_live_merchants':sum(bool(x['direct_fresh']) for x in out if x['target']),
            'aggregate_reported':sum(x['aggregate'] for x in REGISTRY.values()),'merchants':out}
