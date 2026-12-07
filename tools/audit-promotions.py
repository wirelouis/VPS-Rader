#!/usr/bin/env python3
"""Read-only promotion catalogue evidence, using the existing authorized adapters.
No Telegram, no new stock sources, no requests to retired merchants or DMIT checkout.
Reports coverage gaps as such, not as successful observations.
"""
import argparse, collections, json, os, pathlib, sys, tempfile, time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app, inventory as inv, registry, radar_config, catalog_quality
from discovery import OfficialStore, OVH
from akile import Akile
from cubecloud import CubeCloud

def summarize(rows, baseline=None):
    groups=collections.defaultdict(list)
    for p in rows:
        if p['merchant'] in registry.REGISTRY:groups[p['merchant']].append(p)
    merchants=[]
    for m, entry in sorted(registry.REGISTRY.items()):
        ps=groups[m]
        specials=[p for p in ps if p.get('is_special',p.get('kind')=='special')]
        categories=collections.Counter(str(p.get('category') or '') for p in ps)
        candidates=[{k:p.get(k) for k in ('id','pid','name','category','url','kind','is_special','promotion_evidence','source','archived_at','stock_verified','reference_stock')} for p in ps]
        merchants.append({'merchant':m,'adapter':entry['adapter'],'aggregate':entry['aggregate'],
          'catalogued':len(ps),'special':len(specials),'special_verified':sum(bool(p.get('stock_verified')) for p in specials),
          'special_reference':sum(bool(p.get('reference_stock')) and not p.get('stock_verified') for p in specials),
          'special_unobserved':sum(not p.get('stock_verified') and not p.get('reference_stock') for p in specials),
          'categories':dict(categories),'products':candidates})
    return merchants

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--report',type=pathlib.Path,default=pathlib.Path('verification/promotion-audit.json'))
    ap.add_argument('--mode',choices=('aggregate','direct','seed'),default='aggregate')
    ap.add_argument('--shard',type=int,choices=range(4),default=None,help='Optional direct audit shard')
    args=ap.parse_args(); app.TOKEN=''
    result={'mode':args.mode,'started_at':int(time.time()),'sources':[]}
    with tempfile.TemporaryDirectory() as d:
        app.DB=d+'/audit.db';app.init();e=app.ENGINE
        if args.mode=='aggregate':
            adapters=[inv.Aggregate(e,'stockping',radar_config.api_url('STOCKPING_API'),app.INTERVAL),
                       inv.Aggregate(e,'kunai',radar_config.api_url('KUNAI_API'),inv.env_int('KUNAI_INTERVAL'))]
        elif args.mode=='direct':
            adapters=[inv.PPFlight(e),inv.VMRack(e),OVH(e),Akile(e),CubeCloud(e)]
            adapters += [OfficialStore(e,k) for k,v in registry.REGISTRY.items()
                if k!='dmit' and k!='cubecloud' and (k not in registry.AGGREGATE_STOCK_ONLY or k in registry.AGGREGATE_METADATA_ONLY)
                and v['pages'] and (v['adapter'] in ('whmcs','links','table') or k=='vps')]
            if args.shard is not None:adapters=adapters[args.shard::4]
        else:adapters=[]
        for a in adapters:
            name=getattr(a,'health_name',a.name)
            try:
                entry={'source':name,'status':'completed','detail':str(a.snapshot())[:400]}
            except Exception as ex:
                entry={'source':name,'status':'unavailable','error':type(ex).__name__,'detail':str(ex)[:200]}
            result['sources'].append(entry);print('SOURCE '+json.dumps(entry,ensure_ascii=False),flush=True)
        result['merchants']=summarize(e.products())
        result['completed_at']=int(time.time())
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
        for m in result['merchants']:
            print('MERCHANT '+json.dumps({k:v for k,v in m.items() if k!='products'},ensure_ascii=False),flush=True)
            for p in m['products']:
                # Compact evidence leads only; the artifact contains the full catalogue.
                if p.get('is_special',p.get('kind')=='special') or (m['merchant']!='bwh' and any(s in (str(p.get('name') or '')+' '+str(p.get('category') or '')).casefold() for s in ('special','promo','black friday','black-friday','bf-','flash','anniversary','birthday','founder','9999','2222','1313','1212','1111','6666','8888','1010','特价','特惠','黑五','限量','周年','创始'))):
                    print('PROMOTION_LEAD '+json.dumps({k:p[k] for k in ('id','pid','name','category','url','kind','is_special','promotion_evidence','source')},ensure_ascii=False),flush=True)
        print('TOTAL '+json.dumps({'merchants':len(result['merchants']),'catalogued':sum(bool(m['catalogued']) for m in result['merchants']),'products':sum(m['catalogued'] for m in result['merchants']),'special':sum(m['special'] for m in result['merchants']),'verified_special':sum(m['special_verified'] for m in result['merchants']),'source_failures':[s['source'] for s in result['sources'] if s['status']!='completed']},ensure_ascii=False),flush=True)
if __name__=='__main__':main()
