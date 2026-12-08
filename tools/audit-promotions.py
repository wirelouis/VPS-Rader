#!/usr/bin/env python3
"""Read-only promotion catalogue evidence, using the existing authorized adapters.
No Telegram, no new stock sources, no requests to retired merchants or DMIT checkout.
Reports coverage gaps as such, not as successful observations.
"""
import argparse, collections, gzip, hashlib, json, os, pathlib, sys, tempfile, time, threading
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app, inventory as inv, registry, radar_config, catalog_quality, radar_contract
from discovery import OfficialStore, OVH, ProductDetails, product_link
from dmit_special import DmitSpecial
from gap_review import GapReview
from concurrent.futures import ThreadPoolExecutor, as_completed
from akile import Akile
from cubecloud import CubeCloud

def summarize(rows, baseline=None):
    research=json.loads((pathlib.Path(__file__).resolve().parents[1]/'data'/'promotion-research.json').read_text())['merchants']
    groups=collections.defaultdict(list)
    for p in rows:
        if p['merchant'] in registry.REGISTRY:groups[p['merchant']].append(p)
    merchants=[]
    for m, entry in sorted(registry.REGISTRY.items()):
        ps=groups[m]
        specials=[p for p in ps if p.get('is_special',p.get('kind')=='special')]
        categories=collections.Counter(str(p.get('category') or '') for p in ps)
        candidates=[{k:p.get(k) for k in ('id','pid','name','category','url','kind','is_special','promotion_evidence','source','archived_at','stock_verified','reference_stock','promotion_offer','inventory_source','inventory_state','inventory_reason','last_checked','last_known_stock','price','region','specs','spec_structured','status','stock_checked_at','stock_expires_at','inventory_observation')} for p in ps]
        merchants.append({'merchant':m,'adapter':entry['adapter'],'aggregate':entry['aggregate'],
          'catalogued':len(ps),'special':len(specials),'special_verified':sum(bool(p.get('stock_verified')) for p in specials),
          'special_reference':sum(bool(p.get('reference_stock')) and not p.get('stock_verified') for p in specials),
          'special_aggregate_verified':sum(bool(p.get('stock_verified')) and p.get('inventory_source') in ('stockping','kunai') for p in specials),
          'special_other_verified':sum(bool(p.get('stock_verified')) and p.get('inventory_source') not in ('stockping','kunai') for p in specials),
          'special_unobserved':sum(not p.get('stock_verified') and not p.get('reference_stock') for p in specials),
          'special_ever_observed':sum(bool(p.get('last_known_stock')) for p in specials),
          'promotion_counts':radar_contract.promotion_counts(ps),
          'discovery_leads':[lead for p in ps if (lead:=catalog_quality.promotion_lead(p))],
          'special_with_exact_url':sum(bool(product_link(p.get('url') or '',m,registry.hosts_for(m))) for p in specials),
          'historical_review':research.get(m,{'state':'historical_review_incomplete'}),
          'categories':dict(categories),'products':candidates})
    return merchants

def reassess_inventory(rows):
    """Read-only recovery assessment; identity leads are not automatic merges."""
    by_merchant=collections.defaultdict(list)
    for p in rows:by_merchant[p['merchant']].append(p)
    gaps=[]
    for p in rows:
        if not catalog_quality.is_special(p) or p.get('stock_verified') or p.get('reference_stock'):continue
        exact=[];name_only=[]
        for q in by_merchant[p['merchant']]:
            if q['id']==p['id'] or not q.get('stock_verified'):continue
            if ((p.get('pid') and str(p['pid'])==str(q.get('pid'))) or (p.get('url') and p['url']==q.get('url') and product_link(p['url'],p['merchant'],registry.hosts_for(p['merchant'])))):
                exact.append(q['id'])
            elif str(p.get('name') or '').strip().casefold()==str(q.get('name') or '').strip().casefold():
                name_only.append(q['id'])
        entry=registry.REGISTRY.get(p['merchant'],{})
        disabled=bool(entry.get('gap_disabled')) or p['merchant']=='dmit'
        gaps.append({'id':p['id'],'merchant':p['merchant'],'observation':radar_contract.observation_class(p),
                     'exact_identity_candidates':exact,'same_name_only':name_only,'direct_gap_disabled':disabled,
                     'action':'review_existing_source_identity' if exact else 'keep_catalogue_until_evidence'})
    return {'direct_requests':0,'gaps':gaps,'reassessment_candidates':[g for g in gaps if g['exact_identity_candidates']]}

def live_comparison(rows,result):
    root=pathlib.Path(__file__).resolve().parents[1]
    meta=json.loads((root/'data/promotion-baseline.json').read_text())
    raw=gzip.decompress((root/'verification/promotion-baseline.json.gz').read_bytes())
    if hashlib.sha256(raw).hexdigest()!=meta['sha256']:raise ValueError('Frozen snapshot digest mismatch')
    before=json.loads(raw)
    old={p['id']:p for m in before['merchants'] for p in m['products']}
    current={p['id']:p for p in rows}
    old_verified={k for k,p in old.items() if p['is_special'] and p['stock_verified']}
    new_verified={k for k,p in current.items() if catalog_quality.is_special(p) and p.get('stock_verified')}
    return {'baseline_commit':meta['commit'],'new_verified_ids':sorted(new_verified-old_verified),
            'lost_verified_ids':sorted(old_verified-new_verified),'verified_delta':len(new_verified)-len(old_verified),
            'catalogue_delta':len(rows)-meta['products'],
            'direct_request_attempts_before':before.get('direct_request_attempts',{}),
            'direct_request_attempts_now':result['direct_request_attempts'],
            'note':'Live fluctuations and identity migrations are reported, not treated as deterministic code regressions.'}

def aggregate_adapters(e):
    return [inv.Aggregate(e,'stockping',radar_config.api_url('STOCKPING_API'),app.INTERVAL),
            inv.Aggregate(e,'kunai',radar_config.api_url('KUNAI_API'),inv.env_int('KUNAI_INTERVAL'))]

def official_adapters(e):
    return [OfficialStore(e,k) for k,v in registry.REGISTRY.items()
            if k not in ('dmit','cubecloud') and (k not in registry.AGGREGATE_STOCK_ONLY or k in registry.AGGREGATE_METADATA_ONLY or v.get('promotion_pages'))
            and v['pages'] and (v['adapter'] in ('whmcs','links','table') or k=='vps' or v.get('promotion_pages'))]

class SpecialGap(GapReview):
    """Acceptance only: exercise the existing bounded queue on special candidates."""
    def candidates(self):
        return [row for row in super().candidates() if catalog_quality.is_special(row[0]) and (row[3] or row[2]) not in self.last]

def bounded_sweeps(adapter,call,max_sweeps=4):
    reports=[]
    for _ in range(max_sweeps):
        reports.append(str(call()))
        if not adapter.backlog:break
        if adapter.e.stop.wait(inv.env_int('DISCOVERY_GAP')):break
    return ' | '.join(reports)


def run_sources(result, jobs, workers=6):
    def run(name,call):
        try:
            return {'source':name,'status':'completed','detail':str(call())[:400]}
        except Exception as ex:
            return {'source':name,'status':'unavailable','error':type(ex).__name__,'detail':str(ex)[:200]}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        tasks=[pool.submit(run,name,call) for name,call in jobs]
        for task in as_completed(tasks):
            entry=task.result()
            result['sources'].append(entry)
            print('SOURCE '+json.dumps(entry,ensure_ascii=False),flush=True)

def history_discovery(a):
    total=added=0;done=''
    for _ in range(8):
        n,h,done=a.promotion_history_batch(max_pages=8)
        total+=n;added+=h
        if done or a.e.stop.wait(1):break
    return f'{total} 条历史事件；{added} 个新增或补充证据的独立特价；{done or "bounded"}'


def unified(result,e):
    # Aggregate identity first; all following adapters share this same database.
    agg=aggregate_adapters(e)
    def jobs(adapters):return [(getattr(a,'health_name',a.name),a.snapshot) for a in adapters]
    run_sources(result,jobs(agg),workers=2)
    # Previous 1,600-event replay yielded no additional identified promotions.
    # Runtime performs only its bounded once-per-database backfill; do not repeat it in every acceptance run.
    result['aggregate_first']={'products':sum(bool(p.get('stock_verified')) and p.get('inventory_source') in ('stockping','kunai') for p in e.products()),'special':sum(catalog_quality.is_special(p) and bool(p.get('stock_verified')) and p.get('inventory_source') in ('stockping','kunai') for p in e.products())}
    direct=[inv.PPFlight(e),inv.VMRack(e),OVH(e),Akile(e),CubeCloud(e),DmitSpecial(e,'dmitqixi'),DmitSpecial(e,'dmitding')]+official_adapters(e)
    run_sources(result,jobs(direct))
    # Reconcile new exact catalogue IDs with the aggregate before checking gaps.
    for a in agg:a._last_gap_reconcile=-1e12
    run_sources(result,[('refresh.'+n,f) for n,f in jobs(agg)],workers=2)
    details=[ProductDetails(e,k) for k,v in registry.REGISTRY.items()
             if v.get('check_product_pages') and k not in registry.AGGREGATE_STOCK_ONLY and k not in ('dmit','cubecloud')]
    gaps=[SpecialGap(e,k) for k in sorted(registry.AGGREGATE_STOCK_ONLY-{'dmit'})
          if not registry.REGISTRY[k].get('gap_disabled') and registry.hosts_for(k) and (registry.REGISTRY[k]['adapter'] in ('whmcs','links') or k=='vps')]
    wh=inv.WHMCS(e)
    configured=set(e.config.get('whmcs_merchants',['buyvm','spartanhost','hostdare']))
    run_sources(result,[(a.health_name,lambda a=a:bounded_sweeps(a,lambda:a.snapshot(special_only=True))) for a in details]
                +[(a.health_name,lambda a=a:bounded_sweeps(a,a.snapshot)) for a in gaps]
                +[('whmcs.merchant.'+m,lambda m=m:wh.snapshot(m))
                 for m in sorted(configured&set(registry.REGISTRY)-registry.AGGREGATE_STOCK_ONLY)])
    # Short-TTL sources can expire during the slower catalogue/detail sweep.
    short=[inv.PPFlight(e),inv.VMRack(e),Akile(e),DmitSpecial(e,'dmitqixi'),DmitSpecial(e,'dmitding')]
    run_sources(result,[('final.'+n,f) for n,f in jobs(agg+short)])

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--report',type=pathlib.Path,default=pathlib.Path('verification/promotion-audit.json'))
    ap.add_argument('--mode',choices=('aggregate','direct','seed','unified'),default='aggregate')
    ap.add_argument('--shard',type=int,choices=range(4),default=None,help='Optional direct audit shard')
    args=ap.parse_args(); app.TOKEN=''
    result={'mode':args.mode,'started_at':int(time.time()),'sources':[]}
    with tempfile.TemporaryDirectory() as d:
        app.DB=d+'/audit.db';app.init();e=app.ENGINE
        attempts=collections.Counter();request_lock=threading.Lock();original=e.merchant_get
        def counted(merchant,*a,**kw):
            with request_lock:attempts[merchant]+=1
            return original(merchant,*a,**kw)
        e.merchant_get=counted
        if args.mode=='unified':
            unified(result,e);adapters=[]
        elif args.mode=='aggregate':
            adapters=[inv.Aggregate(e,'stockping',radar_config.api_url('STOCKPING_API'),app.INTERVAL),
                       inv.Aggregate(e,'kunai',radar_config.api_url('KUNAI_API'),inv.env_int('KUNAI_INTERVAL'))]
        elif args.mode=='direct':
            adapters=[inv.PPFlight(e),inv.VMRack(e),OVH(e),Akile(e),CubeCloud(e)]
            adapters += [OfficialStore(e,k) for k,v in registry.REGISTRY.items()
                if k!='dmit' and k!='cubecloud' and (k not in registry.AGGREGATE_STOCK_ONLY or k in registry.AGGREGATE_METADATA_ONLY or v.get('promotion_pages'))
                and v['pages'] and (v['adapter'] in ('whmcs','links','table') or k=='vps' or v.get('promotion_pages'))]
            if args.shard is not None:adapters=adapters[args.shard::4]
        else:adapters=[]
        for a in adapters:
            name=getattr(a,'health_name',a.name)
            try:
                entry={'source':name,'status':'completed','detail':str(a.snapshot())[:400]}
            except Exception as ex:
                entry={'source':name,'status':'unavailable','error':type(ex).__name__,'detail':str(ex)[:200]}
            result['sources'].append(entry);print('SOURCE '+json.dumps(entry,ensure_ascii=False),flush=True)
        rows=e.products()
        result['merchants']=summarize(rows)
        result['promotion_counts']=radar_contract.promotion_counts(rows)
        result['ruleset_revision']=catalog_quality.PROMOTION_RULESET_REVISION
        result['direct_request_attempts']=dict(attempts)
        result['gap_workers']=[k for k in sorted(registry.AGGREGATE_STOCK_ONLY-{'dmit'}) if not registry.REGISTRY[k].get('gap_disabled') and registry.hosts_for(k) and (registry.REGISTRY[k]['adapter'] in ('whmcs','links') or k=='vps')]
        result['aggregate_reclassified']=[{'id':p['id'],'name':p['name'],'source':p['inventory_source'],'rule':(p.get('promotion_evidence') or {}).get('rule')} for m in result['merchants'] for p in m['products'] if p.get('is_special') and p.get('stock_verified') and p.get('inventory_source') in ('stockping','kunai') and (p.get('promotion_evidence') or {}).get('rule') in ('panstar-depro-festival-stock','panstar-hkpro-festival-stock','panstar-festival','vps-frankfurt-nano-bf','vps-amsterdam-nano-bf','flawlessnode-special-model','ppflight-scrap-collector')]
        print('POLICY '+json.dumps({'gap_workers':result['gap_workers'],'direct_request_attempts':result['direct_request_attempts'],'aggregate_first':result.get('aggregate_first'),'aggregate_reclassified':result['aggregate_reclassified']},ensure_ascii=False),flush=True)
        if args.mode=='unified':
            # No merchant direct requests for the reviewed aggregate-only providers.
            prohibited={'akkocloud','gomami','greencloud','saltyfish','bytevirt','flawlessnode','dmit'}
            result['policy_violations']=sorted(k for k in prohibited if attempts[k])
        result['inventory_reassessment']=reassess_inventory(rows)
        if args.mode=='unified':result['live_comparison']=live_comparison(rows,result)
        result['completed_at']=int(time.time())
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
        for m in result['merchants']:
            print('MERCHANT '+json.dumps({k:v for k,v in m.items() if k!='products'},ensure_ascii=False),flush=True)
            for p in m['products']:
                # Compact evidence leads only; the artifact contains the full catalogue.
                if p.get('is_special',p.get('kind')=='special') or (m['merchant']!='bwh' and any(s in (str(p.get('name') or '')+' '+str(p.get('category') or '')).casefold() for s in ('special','promo','black friday','black-friday','bf-','flash','anniversary','birthday','founder','9999','2222','1313','1212','1111','6666','8888','1010','特价','特惠','黑五','限量','周年','创始'))):
                    print('PROMOTION_LEAD '+json.dumps({k:p[k] for k in ('id','pid','name','category','url','kind','is_special','promotion_evidence','source')},ensure_ascii=False),flush=True)
        print('TOTAL '+json.dumps({'merchants':len(result['merchants']),'catalogued':sum(bool(m['catalogued']) for m in result['merchants']),'products':sum(m['catalogued'] for m in result['merchants']),'special':sum(m['special'] for m in result['merchants']),'special_merchants':sum(bool(m['special']) for m in result['merchants']),'verified_special':sum(m['special_verified'] for m in result['merchants']),'reference_special':sum(m['special_reference'] for m in result['merchants']),'aggregate_verified_special':sum(m['special_aggregate_verified'] for m in result['merchants']),'other_verified_special':sum(m['special_other_verified'] for m in result['merchants']),'unobserved_special':sum(m['special_unobserved'] for m in result['merchants']),'ever_observed_special':sum(m['special_ever_observed'] for m in result['merchants']),'source_failures':[s['source'] for s in result['sources'] if s['status']!='completed']},ensure_ascii=False),flush=True)
        if result.get('policy_violations'):raise SystemExit('Unexpected merchant direct requests: '+', '.join(result['policy_violations']))
        if args.mode=='unified':
            sources={x['source']:x['status'] for x in result['sources']}
            if not any(sources.get('final.'+name)=='completed' for name in ('stockping','kunai')):
                raise SystemExit('Neither final aggregate snapshot completed')
            if not any(p.get('stock_verified') and p.get('inventory_source') in ('stockping','kunai') for p in rows):
                raise SystemExit('No verified aggregate inventory; live acceptance inconclusive')
            if not result['promotion_counts']['verified']:
                raise SystemExit('No verified special inventory; live acceptance inconclusive')
if __name__=='__main__':main()
