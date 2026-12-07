#!/usr/bin/env python3
"""Read-only live acceptance. Isolated temporary DB, no subscription or Telegram delivery.
Exit nonzero for missing valid inventory, failed requested event checks or coverage threshold.
"""
import argparse,json,os,pathlib,sys,tempfile,time,urllib.parse
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app
import inventory as inv
from discovery import OfficialStore, OVH, ProductDetails, CustomJSON
from registry import REGISTRY, coverage, AGGREGATE_STOCK_ONLY
from supplement import Buhuole
from akile import Akile
from cubecloud import CubeCloud
from http_evidence import EvidenceClient, error_class

def write_report(path,report):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');tmp.replace(path)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('sources',nargs='*',help='ppflight, stockping, kunai, vmrack, whmcs, ovh, buhuole, akile, cubecloud, official:MERCHANT, details:MERCHANT')
    p.add_argument('--all',action='store_true',help='Probe every configured official adapter, including experimental ones')
    p.add_argument('--http-evidence',action='store_true',help='Record bounded public HTTP response shapes and failure categories, not raw bodies or cookies')
    p.add_argument('--events',action='store_true',help='Check aggregate cursor and SSE handshake after a valid snapshot')
    p.add_argument('--report',type=pathlib.Path,help='Write a JSON report; never contains bot tokens or raw response bodies')
    p.add_argument('--require-all-merchants',action='store_true',help='Fail unless all target merchants have fresh observations at report time')
    p.add_argument('--require-direct-merchant',choices=sorted(REGISTRY),help='Require fresh official/detail stock for this merchant; individual source failures remain visible')
    p.add_argument('--telegram',action='store_true',help='Optionally check getMe with configured token; sends no messages')
    a=p.parse_args();names=a.sources or ['ppflight','stockping','kunai','ovh','akile','cubecloud']
    if a.all:
        names=list(dict.fromkeys(names+['whmcs']+['official:'+k for k,v in REGISTRY.items() if k not in AGGREGATE_STOCK_ONLY and v['adapter'] in ('whmcs','links','table') and v['pages']]+['details:'+k for k,v in REGISTRY.items() if k not in AGGREGATE_STOCK_ONLY and v.get('check_product_pages')]))
    for n in names:
        if n not in ('ppflight','stockping','kunai','vmrack','whmcs','ovh','buhuole','akile','cubecloud') and not (n.startswith(('official:','details:')) and n.split(':',1)[1] in REGISTRY):p.error('unknown source '+n)
    report={'version':2,'mode':'live_http','started_at':int(time.time()),'sources':[],'limitations':['One snapshot per adapter; no actual restock event or Telegram message required/claimed. Coverage is evaluated at report time, so early observations can expire during a long sweep.']}
    if a.require_direct_merchant in AGGREGATE_STOCK_ONLY:p.error('merchant uses aggregate inventory; no redundant direct stock acceptance')
    if a.require_direct_merchant and any(n not in ('official:'+a.require_direct_merchant,'details:'+a.require_direct_merchant) for n in names):p.error('--require-direct-merchant requires only that merchant official/detail sources')
    failures=False
    with tempfile.TemporaryDirectory() as d:
        app.DB=os.path.join(d,'check.db');app.init();e=app.ENGINE
        evidence=EvidenceClient() if a.http_evidence else None
        if evidence is not None:e.client=evidence
        adapters={'ppflight':inv.PPFlight(e),'stockping':inv.Aggregate(e,'stockping',app.API,app.INTERVAL),'kunai':inv.Aggregate(e,'kunai',os.getenv('KUNAI_API','https://ai.ikunl.net/v1'),60),'vmrack':inv.VMRack(e),'whmcs':inv.WHMCS(e),'ovh':OVH(e),'buhuole':Buhuole(e),'akile':Akile(e),'cubecloud':CubeCloud(e)}
        for n in names:
            if n.startswith('official:'):adapters[n]=OfficialStore(e,n.split(':',1)[1])
            elif n.startswith('details:'):adapters[n]=ProductDetails(e,n.split(':',1)[1])
        for n in names:
            if evidence is not None:evidence.label=n
            print('\n=== '+n+' ===',flush=True);start=time.monotonic();adapter=adapters[n];entry={'name':n,'status':'failed'}
            try:
                entry['detail']=adapter.snapshot()
                now=int(time.time());m=n.split(':',1)[1] if ':' in n else None
                with app.db() as c:
                    observations=[(json.loads(r['payload'])['merchant'],r['product']) for r in c.execute("SELECT o.product,p.payload FROM observations o JOIN products p ON p.id=o.product WHERE o.source=? AND o.status IN ('in','out') AND o.observed<=? AND o.observed+o.ttl>=?",(adapter.name,now+5,now))]
                observed=[(merchant,key) for merchant,key in observations if not m or merchant==m]
                entry.update(fresh_products=len(observed),fresh_merchants=sorted({merchant for merchant,_ in observed}),status='passed' if observed else 'catalogue_only')
                if a.events and isinstance(adapter,inv.Aggregate):
                    count,handled,initial=adapter.poll_events(0);entry['events']={'status':'cursor_parsed','rows':count,'bootstrap':initial}
                    if inv.env_bool('SSE_ENABLED',True):
                        with e.client.open(adapter.base+'/stream',{'Accept':'text/event-stream','Cache-Control':'no-cache'},timeout=12,allowed_hosts={urllib.parse.urlsplit(adapter.base).hostname}) as response:
                            if 'text/event-stream' not in response.headers.get('Content-Type','').lower():raise ValueError('not an SSE response')
                            entry['sse']='handshake_passed'
            except Exception as ex:
                # Public endpoints only; errors are bounded and token-free.
                entry.update(status='failed',error_class=error_class(ex),error=f'{type(ex).__name__}: {ex}'[:300])
            entry['elapsed_seconds']=round(time.monotonic()-start,2);report['sources'].append(entry)
            print(json.dumps(entry,ensure_ascii=False),flush=True);failures |= entry['status']!='passed'
            if evidence is not None:
                report['http_evidence']=evidence.entries;report['http_evidence_omitted']=evidence.omitted
            # Keep completed source results even if a later source or CI job is interrupted.
            if a.report:
                report['passed']=False;report['complete']=False;write_report(a.report,report)
        rows=e.products();health=e.status(rows);cov=coverage(rows,health['sources'],e.config);report['coverage']={k:v for k,v in cov.items() if k!='merchants'}
        report['inventory_states']=health['inventory_states'];report['runtime']=e.diagnostics()
        report['source_health']=[{k:h[k] for k in ('name','status','last_success','failures','detail')} for h in health['sources'] if h['name'].split('.')[0] in ('stockping','kunai','ppflight','whmcs','official','details','akile','cubecloud','ovh','vmrack','buhuole')]
        report['merchants']=[{k:r[k] for k in ('id','name','products','fresh','fast_fresh','slow_fresh','direct_fresh','state','sources')} for r in cov['merchants']]
        report['missing_live_merchants']=[r['id'] for r in cov['merchants'] if r['target'] and not r['fast_fresh']]
        report['source_failures']=[r['name'] for r in report['sources'] if r['status']!='passed']
        if a.require_direct_merchant:
            row=next((r for r in report['merchants'] if r['id']==a.require_direct_merchant),None)
            report['merchant_acceptance']={'id':a.require_direct_merchant,'passed':bool(row and row['direct_fresh']>0 and any(r['status']=='passed' for r in report['sources']))}
            failures=not report['merchant_acceptance']['passed']
        if a.require_all_merchants and report['missing_live_merchants']:failures=True
        if a.telegram:
            try:
                if not app.TOKEN:raise ValueError('TG_BOT_TOKEN missing')
                me=app.tg('getMe',{});report['telegram']={'status':'authenticated','username':me.get('username','')}
            except Exception as ex:
                report['telegram']={'status':'failed','error':type(ex).__name__};failures=True
        report['completed_at']=int(time.time());report['passed']=not failures;report['complete']=True
        if a.report:write_report(a.report,report)
        print('\n'+json.dumps({'passed':report['passed'],'coverage':report['coverage'],'missing_live_merchants':report['missing_live_merchants'],'source_failures':report['source_failures'],'merchant_acceptance':report.get('merchant_acceptance')},ensure_ascii=False,indent=2))
    return int(failures)

if __name__=='__main__':sys.exit(main())
