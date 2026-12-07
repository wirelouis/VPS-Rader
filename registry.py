"""Merchant registry and truthful per-provider coverage; local and upstream counts differ."""
import json
from collections import defaultdict
from pathlib import Path
ROOT=Path(__file__).resolve().parent
RETIRED=frozenset({'shlii','racknerd','rfchost','pqs','lisahost','evoxt','lightlayer','dedione'})
LOW_FREQUENCY=frozenset({'buhuole','spacevps','gap'})
REGISTRY={x['id']:x for x in json.loads((ROOT/'data/merchants.json').read_text()) if x['id'] not in RETIRED}

# StockPing/KunAI cover these merchants; do not duplicate stock polling.
# PPFlight's dedicated official API also exposes an authoritative sales state.
AGGREGATE_STOCK_ONLY=frozenset(k for k,v in REGISTRY.items() if v.get('aggregate') and k!='ppflight')
AGGREGATE_METADATA_ONLY=frozenset({'bwh','vps'})
DIRECT_STOCK_SOURCES=frozenset({'official','detail','whmcs','custom'})

def hosts_for(key):
    return set(REGISTRY.get(key,{}).get('hosts',[]))

def coverage(products, health, config):
    groups=defaultdict(list)
    for p in products:
        if p['merchant'] not in RETIRED:groups[p['merchant']].append(p)
    out=[]
    for key in sorted(set(REGISTRY)|set(groups)):
        entry=REGISTRY.get(key,{'id':key,'name':key,'adapter':'unregistered','aggregate':False,'pages':[]})
        rows=groups[key]; live=[p for p in rows if p['status'] in ('in','out') and p.get('stock_verified',p.get('inventory_state')=='fresh')]
        fast=[p for p in live if p.get('inventory_source') not in LOW_FREQUENCY]
        slow=[p for p in live if p.get('inventory_source') in LOW_FREQUENCY]
        direct=[p for p in live if any(o.get('fresh') and o.get('status') in ('in','out') and o['source'] not in {'stockping','kunai',*LOW_FREQUENCY} for o in p.get('sources',[]))]
        seen={o['source'] for p in rows for o in p.get('sources',[]) if o.get('fresh') and o.get('status') in ('in','out')}
        # Report actual relevant workers, not generic adapter labels. Aggregate
        # transport errors apply to its known merchants, even before any product exists.
        h=[x for x in health if x['name'].endswith('.'+key) or x['name']==key+'.snapshot']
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
        if fast:status='live'
        elif slow:status='low_frequency'
        elif rows:status='catalogued'
        else:status='pending'
        out.append(dict(id=key,name=entry['name'],target=key in REGISTRY,aggregate_reported=entry['aggregate'],adapter=entry['adapter'],
            official_pages=entry['pages'],products=len(rows),in_stock=sum(p['status']=='in' for p in rows),out_of_stock=sum(p['status']=='out' for p in rows),fresh=len(live),fast_fresh=len(fast),slow_fresh=len(slow),direct_fresh=len(direct),archived=sum(p['status']=='archived' for p in rows),fallback_out=sum(p['status']=='out' and not p.get('stock_verified',p.get('inventory_state')=='fresh') for p in rows),check_failed=sum(p.get('inventory_state')=='check_failed' for p in rows),stale=sum(p.get('inventory_state')=='stale' for p in rows),catalog_only=sum(p.get('inventory_state')=='unverified' for p in rows),
            special=sum(p.get('kind') in ('special','historical') for p in rows),with_pid=sum(bool(p.get('pid')) for p in rows),
            sources=sorted(seen),state=status,monitor_state=monitor,checks=h))
    return {'target_merchants':len(REGISTRY),'catalogued_merchants':sum(bool(x['products']) for x in out if x['target']),
            'live_merchants':sum(bool(x['fast_fresh']) for x in out if x['target']), 'observed_merchants':sum(bool(x['fresh']) for x in out if x['target']), 'low_frequency_merchants':sum(bool(x['slow_fresh']) and not x['fast_fresh'] for x in out if x['target']),'direct_live_merchants':sum(bool(x['direct_fresh']) for x in out if x['target']),
            'aggregate_reported':sum(x['aggregate'] for x in REGISTRY.values()),'merchants':out}
