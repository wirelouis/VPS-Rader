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
from gap_review import GapReview, dormant_identity_keys, name_key, compatible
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

def load_baseline():
    root=pathlib.Path(__file__).resolve().parents[1]
    meta=json.loads((root/'data/promotion-baseline.json').read_text())
    raw=gzip.decompress((root/'verification/promotion-baseline.json.gz').read_bytes())
    if hashlib.sha256(raw).hexdigest()!=meta['sha256']:raise ValueError('Frozen snapshot digest mismatch')
    return meta,json.loads(raw)


class ProbePlan:
    """Old observations guide HTTP selection only, never enter the audit database."""
    def __init__(self,before,initial_rows):
        self.old={p['id']:dict(p,merchant=m['merchant']) for m in before['merchants'] for p in m['products']}
        self.by_key=collections.defaultdict(list)
        for p in self.old.values():
            for key in dormant_identity_keys(p):self.by_key[key].append(p)
        self.aggregate_ids={p['id'] for p in initial_rows if p.get('stock_verified') and p.get('inventory_source') in ('stockping','kunai')}
        self.skips={};self.lock=threading.Lock()
        # Recheck a bounded sample where the stock parser changed. A fixed
        # sample is reproducible and does not grow with each candidate sweep.
        self.revisit=set()
        for merchant in ('cloudcone','hostdare'):
            candidates=sorted(k for k,p in self.old.items() if p['merchant']==merchant
                              and p.get('is_special') and p.get('inventory_reason')=='no_valid_signal'
                              and p.get('last_checked') and not p.get('reference_stock')
                              and not p.get('last_known_stock') and not p.get('stock_verified')
                              and p.get('kind')!='historical' and k not in self.aggregate_ids)
            self.revisit.update(candidates[:3])

    def match(self,p):
        old=self.old.get(p['id'])
        if old and name_key(old)==name_key(p) and compatible(old,p):return old
        matches={q['id']:q for key in dormant_identity_keys(p) for q in self.by_key.get(key,())
                 if name_key(q)==name_key(p) and compatible(q,p)}
        return next(iter(matches.values())) if len(matches)==1 else None

    def skip_reason(self,p):
        if p.get('stock_verified'):return 'already_verified_this_run'
        if p['id'] in self.aggregate_ids:return 'aggregate_observed_this_run'
        old=self.match(p)
        if p.get('last_known_stock') or old and (old.get('stock_verified') or old.get('last_known_stock')):return None
        if p.get('kind')=='historical' or p.get('inventory_observation')=='archive_only':return 'dormant_archive'
        if old and old.get('is_special') and old.get('inventory_reason')=='no_valid_signal' and old.get('last_checked') and not old.get('reference_stock'):
            if p['id']==old['id'] and p['id'] in self.revisit:return None
            return 'previously_inconclusive_special'
        return None

    def allows(self,p):
        reason=self.skip_reason(p)
        if reason:
            with self.lock:self.skips[p['id']]={'id':p['id'],'merchant':p['merchant'],'reason':reason}
        return reason is None

    def report(self):
        entries=sorted(self.skips.values(),key=lambda p:p['id'])
        return {'revisit_candidates':sorted(self.revisit),'skipped':entries,'counts':dict(collections.Counter(p['reason'] for p in entries)),
                'note':'Prior evidence selects requests only. Skipped/expired stock is never counted as verified.'}


def live_comparison(rows,result):
    meta,before=load_baseline()
    old={p['id']:p for m in before['merchants'] for p in m['products']}
    current={p['id']:p for p in rows}
    old_verified={k for k,p in old.items() if p['is_special'] and p['stock_verified']}
    new_verified={k for k,p in current.items() if catalog_quality.is_special(p) and p.get('stock_verified')}
    target={}
    for merchant in ('cloudcone','hostdare','ppflight','lowendrack'):
        subset=[p for p in rows if p['merchant']==merchant]
        target[merchant]={'products':len(subset),'verified':sum(bool(p.get('stock_verified')) for p in subset),
            'attempts':result['direct_request_attempts'].get(merchant,0),
            'gaps':[{'id':p['id'],'pid':p.get('pid'),'evidence':radar_contract.observation_class(p),
                     'reason':p.get('inventory_reason'),'last_checked':p.get('last_checked')}
                    for p in subset if not p.get('stock_verified')]}
    return {'targeted_coverage':target,
            'source_changes':sorted(k for k in old_verified&new_verified if old[k].get('inventory_source')!=current[k].get('inventory_source')),
            'baseline_commit':meta['commit'],'new_verified_ids':sorted(new_verified-old_verified),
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
    """Acceptance only: exercise known useful and newly discovered exact SKUs."""
    def __init__(self,e,merchant,plan):
        super().__init__(e,merchant)
        self.plan=plan
    def candidates(self):
        return [row for row in super().candidates() if catalog_quality.is_special(row[0]) and (row[3] or row[2]) not in self.last and self.plan.allows(row[0])]

def bounded_sweeps(adapter,call,max_sweeps=4):
    reports=[]
    for _ in range(max_sweeps):
        reports.append(str(call()))
        if not adapter.backlog:break
        if adapter.e.stop.is_set():break
        # The shared merchant_get gate already enforces the per-merchant gap.
    return ' | '.join(reports)


def run_source(name,call):
    start=time.monotonic()
    print('START '+name,flush=True)
    try:
        entry={'source':name,'status':'completed','detail':str(call())[:400]}
    except Exception as ex:
        entry={'source':name,'status':'unavailable','error':type(ex).__name__,'detail':str(ex)[:200]}
    entry['elapsed_s']=round(time.monotonic()-start,3)
    print('SOURCE '+json.dumps(entry,ensure_ascii=False),flush=True)
    return entry


def run_pipelines(result,pipelines,workers=8):
    """Each merchant's adapters run serially, unrelated merchants concurrently.
    The production merchant lock, request gap and global HTTP semaphore are
    unchanged; extra worker slots merely let other merchants use idle gaps.
    """
    def run(jobs):
        return [run_source(name,call) for name,call in jobs]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        tasks=[pool.submit(run,jobs) for jobs in pipelines if jobs]
        for task in as_completed(tasks):result['sources'].extend(task.result())


def run_sources(result,jobs,workers=6):
    run_pipelines(result,[[job] for job in jobs],workers)


def source_fresh(e,source,margin=15):
    """Reuse only explicit, unexpired current-run observations, never the fixture."""
    now=int(time.time())
    with e.core.db() as c:
        obs=c.execute("SELECT observed,ttl FROM observations WHERE source=? AND status IN ('in','out')",(source,)).fetchall()
    return bool(obs) and all(inv.fresh(o['observed'],now+margin,o['ttl']) for o in obs)


def refresh_if_needed(result,e,adapter,name):
    if source_fresh(e,adapter.name):
        entry={'source':name,'status':'reused','detail':'本轮有效观测仍在有效期内；未重复请求','elapsed_s':0}
        result['sources'].append(entry)
        print('SOURCE '+json.dumps(entry,ensure_ascii=False),flush=True)
    else:
        run_sources(result,[(name,adapter.snapshot)],workers=1)


def unified(result,e):
    # Frozen catalogue only supplies the selection/coverage comparison, not stock.
    _,before=load_baseline()
    agg=aggregate_adapters(e)
    def jobs(adapters):return [(getattr(a,'health_name',a.name),a.snapshot) for a in adapters]
    phase=time.monotonic()
    run_sources(result,jobs(agg),workers=2)
    result['phase_timings']={'aggregate_first':round(time.monotonic()-phase,3)}
    initial=e.products()
    result['aggregate_first']={'products':sum(bool(p.get('stock_verified')) and p.get('inventory_source') in ('stockping','kunai') for p in initial),'special':sum(catalog_quality.is_special(p) and bool(p.get('stock_verified')) and p.get('inventory_source') in ('stockping','kunai') for p in initial)}
    plan=ProbePlan(before,initial)
    # Start the longest independent merchant pipelines first. Each keeps its
    # own official catalogue -> detail/gap -> checkout order. No global barrier
    # between these stages, and never duplicate a product check in this run.
    by_merchant=collections.defaultdict(list)
    attempted=collections.defaultdict(set)
    for a in official_adapters(e):
        by_merchant[a.merchant].append((a.health_name,a.snapshot))
    def detail(a):
        try:return bounded_sweeps(a,lambda:a.snapshot(special_only=True,candidate_filter=plan.allows))
        finally:attempted[a.merchant].update(a.last_attempt)
    for k,v in registry.REGISTRY.items():
        if v.get('check_product_pages') and k not in registry.AGGREGATE_STOCK_ONLY and k not in ('dmit','cubecloud'):
            a=ProductDetails(e,k)
            by_merchant[k].append((a.health_name,lambda a=a:detail(a)))
    gaps=[SpecialGap(e,k,plan) for k in sorted(registry.AGGREGATE_STOCK_ONLY-{'dmit'})
          if not registry.REGISTRY[k].get('gap_disabled') and registry.hosts_for(k) and (registry.REGISTRY[k]['adapter'] in ('whmcs','links') or k=='vps')]
    for a in gaps:by_merchant[a.merchant].append((a.health_name,lambda a=a:bounded_sweeps(a,a.snapshot)))
    configured=set(e.config.get('whmcs_merchants',['buyvm','spartanhost','hostdare']))
    for m in sorted(configured&set(registry.REGISTRY)-registry.AGGREGATE_STOCK_ONLY):
        # Separate WHMCS instance per pipeline, with the same global engine gate.
        wh=inv.WHMCS(e)
        by_merchant[m].append(('whmcs.merchant.'+m,lambda m=m,wh=wh:wh.snapshot(m,candidate_filter=lambda p:p['id'] not in attempted[m] and plan.allows(p))))
    vm=inv.VMRack(e)
    by_merchant['vmrack'].append(('vmrack',vm.snapshot))
    weights=before.get('direct_request_attempts',{})
    pipelines=[by_merchant[m] for m in sorted(by_merchant,key=lambda m:(-weights.get(m,0),m))]
    phase=time.monotonic()
    run_pipelines(result,pipelines)
    result['phase_timings']['merchant_pipelines']=round(time.monotonic()-phase,3)
    # Reuse the same VMRack adapter. If its regular SKU observations expired,
    # refresh the regular page only, not the previously checked flash archive.
    phase=time.monotonic()
    vm_initial=next((s for s in result['sources'] if s['source']=='vmrack'),{})
    vm_first_report=dict(vm.last_report)
    if vm_initial.get('status')=='completed':
        vm.flash_due=float('inf')  # CI-only; runtime adapter cadence stays unchanged.
        refresh_if_needed(result,e,vm,'final.vmrack')
    # Fetch short-lived sources once, near the reporting cutoff.
    dmit=[DmitSpecial(e,'dmitqixi'),DmitSpecial(e,'dmitding')]
    short=[inv.PPFlight(e),Akile(e),OVH(e),CubeCloud(e)]+dmit
    run_sources(result,[('final.'+n,f) for n,f in jobs(short)])
    # Refresh each aggregate only if its accepted observations are expiring.
    # Reconcile identities added by the official catalogues on an actual refresh.
    final_agg=[]
    for adapter in agg:
        adapter._last_gap_reconcile=-1e12
        if source_fresh(e,adapter.name):
            entry={'source':'final.'+adapter.name,'status':'reused','detail':'本轮有效库存仍未过期','elapsed_s':0}
            result['sources'].append(entry);print('SOURCE '+json.dumps(entry,ensure_ascii=False),flush=True)
        else:final_agg.append(('final.'+adapter.name,adapter.snapshot))
    if final_agg:run_sources(result,final_agg,workers=2)
    result['phase_timings']['final_refresh']=round(time.monotonic()-phase,3)
    result['probe_plan']=plan.report()
    result['specialized']={'vmrack':dict(vm.last_report,flash=vm_first_report.get('flash',[])),
                           'dmit':{a.name:a.last_report for a in dmit}}
    with e.core.db() as c:
        result['specialized']['dmit_first_snapshot_alerts']=c.execute("SELECT count(*) FROM events WHERE kind='reference_restock'").fetchone()[0]
    print('TIMING '+json.dumps(result['phase_timings'],ensure_ascii=False),flush=True)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--report',type=pathlib.Path,default=pathlib.Path('verification/promotion-audit.json'))
    ap.add_argument('--mode',choices=('aggregate','direct','seed','unified'),default='aggregate')
    ap.add_argument('--shard',type=int,choices=range(4),default=None,help='Optional direct audit shard')
    args=ap.parse_args(); app.TOKEN=''
    start=time.monotonic()
    result={'mode':args.mode,'source_sha':os.environ.get('AUDIT_SOURCE_SHA') or os.environ.get('GITHUB_SHA'),'started_at':int(time.time()),'sources':[]}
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
        if args.mode=='unified':
            comparison=result['live_comparison']=live_comparison(rows,result)
            for merchant,stats in comparison['targeted_coverage'].items():
                counts={k:v for k,v in stats.items() if k!='gaps'}
                for field in ('new_verified_ids','lost_verified_ids'):
                    counts[field]=[k for k in comparison[field] if k.startswith(merchant+':')]
                print('TARGET '+json.dumps(dict(merchant=merchant,**counts)),flush=True)
            revisit=set(result['probe_plan']['revisit_candidates'])
            print('REVISIT '+json.dumps([{'id':p['id'],'checked':bool(p.get('last_checked')),
                'verified':bool(p.get('stock_verified')),'reason':p.get('inventory_reason')}
                for p in rows if p['id'] in revisit]),flush=True)
        result['completed_at']=int(time.time())
        result['elapsed_s']=round(time.monotonic()-start,3)
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
        for m in result['merchants']:
            print('MERCHANT '+json.dumps({k:v for k,v in m.items() if k!='products'},ensure_ascii=False),flush=True)
            for p in m['products']:
                # Compact evidence leads only; the artifact contains the full catalogue.
                if p.get('is_special',p.get('kind')=='special') or (m['merchant']!='bwh' and any(s in (str(p.get('name') or '')+' '+str(p.get('category') or '')).casefold() for s in ('special','promo','black friday','black-friday','bf-','flash','anniversary','birthday','founder','9999','2222','1313','1212','1111','6666','8888','1010','特价','特惠','黑五','限量','周年','创始'))):
                    print('PROMOTION_LEAD '+json.dumps({k:p[k] for k in ('id','pid','name','category','url','kind','is_special','promotion_evidence','source')},ensure_ascii=False),flush=True)
        print('TOTAL '+json.dumps({'merchants':len(result['merchants']),'catalogued':sum(bool(m['catalogued']) for m in result['merchants']),'products':sum(m['catalogued'] for m in result['merchants']),'special':sum(m['special'] for m in result['merchants']),'special_merchants':sum(bool(m['special']) for m in result['merchants']),'verified_special':sum(m['special_verified'] for m in result['merchants']),'reference_special':sum(m['special_reference'] for m in result['merchants']),'aggregate_verified_special':sum(m['special_aggregate_verified'] for m in result['merchants']),'other_verified_special':sum(m['special_other_verified'] for m in result['merchants']),'unobserved_special':sum(m['special_unobserved'] for m in result['merchants']),'ever_observed_special':sum(m['special_ever_observed'] for m in result['merchants']),'source_failures':[s['source'] for s in result['sources'] if s['status'] not in ('completed','reused')]},ensure_ascii=False),flush=True)
        if result.get('policy_violations'):raise SystemExit('Unexpected merchant direct requests: '+', '.join(result['policy_violations']))
        if args.mode=='unified':
            sources={x['source']:x['status'] for x in result['sources']}
            if not any(sources.get('final.'+name) in ('completed','reused') for name in ('stockping','kunai')):
                raise SystemExit('Neither final aggregate snapshot completed')
            if not any(p.get('stock_verified') and p.get('inventory_source') in ('stockping','kunai') for p in rows):
                raise SystemExit('No verified aggregate inventory; live acceptance inconclusive')
            if not result['promotion_counts']['verified']:
                raise SystemExit('No verified special inventory; live acceptance inconclusive')
            special=result['specialized'];vm=special['vmrack'];regular=vm.get('regular',[])
            if sources.get('vmrack')!='completed' or sources.get('final.vmrack') not in ('completed','reused') or len(regular)<18 or vm.get('regular_verified')!=len(regular) or len({r['id'] for r in regular})!=len(regular):
                raise SystemExit('VMRack specialized acceptance inconclusive')
            if len([p for p in rows if p['merchant']=='vmrack' and p.get('stock_verified') and p.get('inventory_source')=='vmrack'])<len(regular):raise SystemExit('VMRack regular observations expired before report')
            if len([p for p in rows if p['merchant']=='dmit' and p.get('kind')=='special'])!=15 or special['dmit_first_snapshot_alerts']!=0 or any(sources.get('final.'+n)!='completed' or not special['dmit'].get(n,{}).get('pids') for n in ('dmitqixi','dmitding')):
                raise SystemExit('DMIT specialized acceptance inconclusive')
if __name__=='__main__':main()
