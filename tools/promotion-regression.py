#!/usr/bin/env python3
"""Replay a frozen public catalogue without network or database writes.
Metadata and observation flags are retained, not raw upstream responses.
Synthetic ingestion/notification/TTL tests remain separate.
"""
import argparse, base64, collections, gzip, hashlib, json, pathlib, sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import catalog_quality as cq
import registry

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--snapshot',type=pathlib.Path,default=ROOT/'verification/promotion-baseline.json.gz')
    ap.add_argument('--emit-gzip',action='store_true')
    ap.add_argument('--report',type=pathlib.Path,default=ROOT/'verification/promotion-regression.json')
    args=ap.parse_args()
    meta=json.loads((ROOT/'data/promotion-baseline.json').read_text())
    raw=args.snapshot.read_bytes()
    if args.snapshot.suffix=='.gz':raw=gzip.decompress(raw)
    if hashlib.sha256(raw).hexdigest()!=meta['sha256']:raise SystemExit('Frozen snapshot digest mismatch')
    data=json.loads(raw)
    rows=[dict(p,merchant=m['merchant']) for m in data['merchants'] for p in m['products']]
    ids=[p['id'] for p in rows]
    if len(ids)!=len(set(ids)):raise SystemExit('Duplicate frozen product IDs')
    if len(ids)!=meta['products']:raise SystemExit('Wrong frozen product count')
    special=[p for p in rows if p['is_special']]
    nverified=sum(bool(p.get('stock_verified')) for p in special)
    nreference=sum(not p.get('stock_verified') and bool(p.get('reference_stock')) for p in special)
    if (len(special),nverified,nreference)!=(meta['special'],meta['verified'],meta['reference']):raise SystemExit('Wrong frozen coverage counts')
    research=json.loads((ROOT/'data/promotion-research.json').read_text())['merchants']
    if set(research)!=set(registry.REGISTRY) or any(not x.get('sources') or not x.get('note') for x in research.values()):
        raise SystemExit('Missing merchant review evidence')
    changes=[];errors=[];after=[]
    for p in rows:
        q=cq.classify_promotion(p)
        if any(q.get(k)!=v for k,v in p.items() if k not in ('is_special','promotion_evidence')):
            errors.append(p['id']+': non-classification data changed')
        if q['is_special']!=p['is_special']:
            entry={'id':p['id'],'before':p['is_special'],'after':q['is_special'],'evidence':q.get('promotion_evidence')}
            changes.append(entry)
            allowed=meta['approved_changes'].get(p['id'])
            if not allowed or allowed.get('decision')!=q['is_special'] or not allowed.get('reason'):
                errors.append(p['id']+': unreviewed classification change')
        after.append(q)
    verified=sum(bool(p.get('stock_verified')) and p['is_special'] for p in after)
    reference=sum(bool(p.get('reference_stock')) and not p.get('stock_verified') and p['is_special'] for p in after)
    losses=[p for p,q in zip(rows,after) if p['is_special'] and not q['is_special'] and (p.get('stock_verified') or p.get('reference_stock'))]
    if any(p['id'] not in meta['approved_changes'] for p in losses):errors.append('Verified/reference coverage regression')
    leads=[x for p in after if (x:=cq.promotion_lead(p))]
    by_merchant=collections.defaultdict(list)
    for p in after:by_merchant[p['merchant']].append(p)
    gaps=[]
    for p in after:
        if not p['is_special'] or p.get('stock_verified') or p.get('reference_stock'):continue
        matches=[q['id'] for q in by_merchant[p['merchant']] if q['id']!=p['id'] and q.get('stock_verified') and ((p.get('pid') and str(p['pid'])==str(q.get('pid'))) or (p.get('url') and p['url']==q.get('url')) or str(p.get('name')).strip().casefold()==str(q.get('name')).strip().casefold())]
        gaps.append({'id':p['id'],'merchant':p['merchant'],'name':p['name'],'pid':p.get('pid'),'url':p.get('url'),'potential_matches':matches,'action':research[p['merchant']].get('baseline_inventory_gap',{}).get('action','require reviewed exact identity or existing authorized source')})
    result={'baseline':meta,'ruleset_revision':cq.PROMOTION_RULESET_REVISION,'products':len(rows),'special_after':sum(p['is_special'] for p in after),'verified_after':verified,'reference_after':reference,'changes':changes,'errors':errors,'leads':leads,'inventory_gaps':gaps}
    args.report.parent.mkdir(parents=True,exist_ok=True);args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print('FIXED_BASELINE '+json.dumps({k:v for k,v in result.items() if k not in ('leads','inventory_gaps','baseline')},ensure_ascii=False))
    if args.emit_gzip:
        encoded=base64.b64encode(gzip.compress(raw,compresslevel=9,mtime=0)).decode()
        for i in range(0,len(encoded),3000):print('BASELINE_CHUNK '+encoded[i:i+3000],flush=True)
    if errors:raise SystemExit('Fixed snapshot regression: '+str(len(errors)))

if __name__=='__main__':main()
