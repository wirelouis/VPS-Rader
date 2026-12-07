#!/usr/bin/env python3
"""Read the documented public API once; report counts only, not a republished dataset."""
import json,pathlib,sys,time
from collections import defaultdict,Counter
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app
from inventory import Client
from supplement import CATALOG,SNAPSHOT,parse,DEFAULT_TARGETS

def main():
    client=Client()
    code,_,cat=client.json(CATALOG)
    if code!=200:raise ValueError('supplemental catalogue unavailable')
    code,_,snap=client.json(SNAPSHOT)
    if code!=200:raise ValueError('supplemental stock unavailable')
    selected=set(DEFAULT_TARGETS)
    rows=parse(cat,snap,int(time.time()),app,selected)
    counts=defaultdict(Counter)
    for item,key,state,ts in rows:counts[item['merchant']][state]+=1
    result={m:{k:counts[m][k] for k in ('in','out','unknown')} for m in sorted(selected)}
    print(json.dumps({'source':'Buhuole public hourly snapshot','merchants':result,'observed_merchants':sum(x['in']+x['out']>0 for x in result.values()),'instant_alerts':False},ensure_ascii=False),flush=True)
    return 0 if all(result.get(m,{}).get('in',0)+result.get(m,{}).get('out',0)>0 for m in ('nosla','vmrack')) else 1

if __name__=='__main__':sys.exit(main())
