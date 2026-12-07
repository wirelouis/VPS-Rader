"""Merchant registry and truthful per-provider coverage; local and upstream counts differ."""
import json
from collections import defaultdict
from pathlib import Path
ROOT=Path(__file__).resolve().parent
REGISTRY={x['id']:x for x in json.loads((ROOT/'data/merchants.json').read_text())}

def hosts_for(key):
    return set(REGISTRY.get(key,{}).get('hosts',[]))

def coverage(products, health, config):
    groups=defaultdict(list)
    for p in products:groups[p['merchant']].append(p)
    out=[]
    for key in sorted(set(REGISTRY)|set(groups)):
        entry=REGISTRY.get(key,{'id':key,'name':key,'adapter':'unregistered','aggregate':False,'pages':[]})
        rows=groups[key]; live=[p for p in rows if p['status'] in ('in','out')]
        fast=[p for p in live if p.get('inventory_source')!='buhuole']
        slow=[p for p in live if p.get('inventory_source')=='buhuole']
        direct=[p for p in rows if any(o.get('fresh') and o.get('status') in ('in','out') and o['source'] not in ('stockping','kunai','buhuole') for o in p.get('sources',[]))]
        seen={o['source'] for p in rows for o in p.get('sources',[]) if o.get('fresh') and o.get('status') in ('in','out')}
        h=[x for x in health if x['name'].endswith('.'+key) or x['name']==key+'.snapshot']
        if fast:status='live'
        elif slow:status='low_frequency'
        elif rows:status='catalogued'
        else:status='pending'
        out.append(dict(id=key,name=entry['name'],target=key in REGISTRY,aggregate_reported=entry['aggregate'],adapter=entry['adapter'],
            official_pages=entry['pages'],products=len(rows),fresh=len(live),fast_fresh=len(fast),slow_fresh=len(slow),direct_fresh=len(direct),unknown=len(rows)-len(live),
            special=sum(p.get('kind') in ('special','historical') for p in rows),with_pid=sum(bool(p.get('pid')) for p in rows),
            sources=sorted(seen),state=status,checks=h))
    return {'target_merchants':len(REGISTRY),'catalogued_merchants':sum(bool(x['products']) for x in out if x['target']),
            'live_merchants':sum(bool(x['fast_fresh']) for x in out if x['target']), 'observed_merchants':sum(bool(x['fresh']) for x in out if x['target']), 'low_frequency_merchants':sum(bool(x['slow_fresh']) and not x['fast_fresh'] for x in out if x['target']),'direct_live_merchants':sum(bool(x['direct_fresh']) for x in out if x['target']),
            'aggregate_reported':sum(x['aggregate'] for x in REGISTRY.values()),'merchants':out}
