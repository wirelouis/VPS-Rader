#!/usr/bin/env python3
"""Audit structured display fields in an existing CSV without changing it."""
import argparse,csv,json,pathlib,sys,collections,time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from catalog_display import decorate
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('csv',type=pathlib.Path);a=p.parse_args()
    start=time.monotonic();counts=collections.Counter();total=0
    with a.csv.open(encoding='utf-8-sig',newline='') as f:
        for r in csv.DictReader(f):
            if r.get('merchant')=='shlii':continue
            total+=1;d=decorate(r)['display'];s=d['specs']
            for k in ('cpu','ram_mb','disk_gb','bandwidth_mbps','traffic_gb'):
                if s[k] is not None:counts[k]+=1
            for k,v in [('traffic_unlimited',s['traffic_unlimited']),('location',bool(d['country'])),('route_labels',bool(d['route_labels']))]:
                if v:counts[k]+=1
    print(json.dumps({'total':total,'populated':counts,'elapsed_ms':round((time.monotonic()-start)*1000)},ensure_ascii=False,indent=2))
if __name__=='__main__':main()
