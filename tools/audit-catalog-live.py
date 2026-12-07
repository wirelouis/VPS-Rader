#!/usr/bin/env python3
"""Isolated, read-only audit of current public source metadata. Never sends Telegram."""
import collections,json,pathlib,sys,tempfile,os
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app,inventory,catalog_display
def main():
    with tempfile.TemporaryDirectory() as tmp:
        app.DB=tmp+'/audit.db';app.init()
        e=app.ENGINE
        for adapter in (inventory.Aggregate(e,'stockping',app.API,app.INTERVAL),inventory.PPFlight(e)):
            try:print(adapter.name,adapter.snapshot(),flush=True)
            except Exception as ex:print(adapter.name,type(ex).__name__,str(ex)[:160],flush=True)
        rows=app.products();tri=collections.Counter();missing=collections.defaultdict(list);other=collections.Counter();labels=collections.Counter()
        for p in rows:
            d=p['display'];labels.update(d['route_labels'])
            if '三网优化' in d['route_labels']:tri[p['merchant']]+=1
            if not d['country']:missing[p['merchant']].append({k:p.get(k) for k in ('name','region','region_raw','route','route_raw','category','url','specs')})
            elif d['region_group']=='OTHER':other[d['country']]+=1
        print('CATALOG_AUDIT '+json.dumps({'total':len(rows),'tri':dict(tri),'routes':dict(labels),'other':dict(other),'missing':{k:len(v) for k,v in missing.items()}},ensure_ascii=False),flush=True)
        for m,items in sorted(missing.items(),key=lambda x:-len(x[1])):
            print('MISSING '+json.dumps({'merchant':m,'count':len(items),'examples':items[:4]},ensure_ascii=False),flush=True)
if __name__=='__main__':main()
