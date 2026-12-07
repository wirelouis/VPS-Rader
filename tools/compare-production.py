#!/usr/bin/env python3
"""Compare two actual VPS Radar CSV exports, without network or DB writes."""
import argparse,csv,json,pathlib,sys
from collections import Counter,defaultdict

def summarize(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        rd=csv.DictReader(f)
        required={'id','merchant','status','observed','region','route','price_filter','inventory_state'}
        if not required<=set(rd.fieldnames or []):raise ValueError('missing columns: '+','.join(sorted(required-set(rd.fieldnames or []))))
        rows=list(rd)
    keys=Counter(r['id'] for r in rows)
    merchants=defaultdict(lambda:Counter(total=0,fresh=0,in_stock=0,out=0,region=0,route=0,price_filter=0))
    states=Counter();sources=Counter();invalid=0
    for r in rows:
        m=merchants[r['merchant']];m['total']+=1
        states[r['inventory_state']]+=1
        try:ts=int(r['observed'] or 0)
        except ValueError:ts=0;invalid+=1
        live=r['status'] in ('in','out') and r['inventory_state']=='fresh' and ts>0
        if live:
            m['fresh']+=1;m['in_stock' if r['status']=='in' else 'out']+=1;sources[r.get('inventory_source','')]+=1
            m['region']+=bool(r['region'].strip());m['route']+=bool(r['route'].strip())
            m['price_filter']+=r['price_filter'].strip() not in ('','{}','null','None')
        elif r['status'] in ('in','out'):invalid+=1
    fresh=sum(m['fresh'] for m in merchants.values())
    return {'products':len(rows),'catalogued_merchants':sum(bool(m['total']) for m in merchants.values()),
            'live_merchants':sum(bool(m['fresh']) for m in merchants.values()),'fresh_products':fresh,
            'fresh_rate':round(fresh/len(rows),4) if rows else 0,
            'fresh_with_region':sum(m['region'] for m in merchants.values()),'fresh_with_route':sum(m['route'] for m in merchants.values()),
            'fresh_with_price_filter':sum(m['price_filter'] for m in merchants.values()),
            'duplicate_id_rows':sum(n-1 for n in keys.values()),'invalid_stock_rows':invalid,
            'states':dict(states),'sources':dict(sources),'merchants':{k:dict(v) for k,v in sorted(merchants.items())}}

def compare(before,after):
    metrics=('products','catalogued_merchants','live_merchants','fresh_products','fresh_rate','fresh_with_region','fresh_with_route','fresh_with_price_filter')
    result={'before':before,'after':after,'delta':{k:round(after[k]-before[k],4) for k in metrics},
            'merchant_delta':{m:after['merchants'].get(m,{}).get('fresh',0)-before['merchants'].get(m,{}).get('fresh',0) for m in sorted(set(before['merchants'])|set(after['merchants']))}}
    result['quality_pass']=not after['duplicate_id_rows'] and not after['invalid_stock_rows']
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--before',type=pathlib.Path,required=True);p.add_argument('--after',type=pathlib.Path,required=True);p.add_argument('--report',type=pathlib.Path)
    a=p.parse_args();r=compare(summarize(a.before),summarize(a.after));raw=json.dumps(r,ensure_ascii=False,indent=2)
    if a.report:a.report.parent.mkdir(parents=True,exist_ok=True);a.report.write_text(raw+'\n')
    print(raw);return int(not r['quality_pass'])

if __name__=='__main__':sys.exit(main())
