#!/usr/bin/env python3
"""Measure running service coverage over real elapsed time. Does not send Telegram messages."""
import argparse,json,math,pathlib,time,urllib.request

def summarize(samples,elapsed,duration,interval,minimum,ratio):
    total=len(samples);good=sum(s.get('ok',False) and s.get('merchants',0)>=minimum and not s.get('missing_required',[]) for s in samples)
    gaps=[b['elapsed']-a['elapsed'] for a,b in zip(samples,samples[1:])]
    max_gap=max(gaps+[samples[0]['elapsed'],elapsed-samples[-1]['elapsed']]) if samples else elapsed
    complete=elapsed>=duration and total>=math.ceil(duration/interval)
    return {'complete':complete,'passed':complete and bool(total) and good/total>=ratio and max_gap<=interval*2.5,'elapsed_seconds':round(elapsed,2),'required_duration_seconds':duration,'samples':total,'passing_samples':good,'passing_fraction':good/total if total else 0,'required_fraction':ratio,'minimum_merchants':minimum,'maximum_sample_gap_seconds':round(max_gap,2),'minimum_observed_merchants':min((s.get('merchants',0) for s in samples),default=0)}

def sample(url,elapsed,required=()):
    try:
        with urllib.request.urlopen(url.rstrip('/')+'/api/summary',timeout=15) as r: d=json.load(r)
        c=d['coverage'];h=d['health'];missing=sorted(set(required)-{r['id'] for r in c['merchants'] if r['target'] and r.get('fast_fresh',r['fresh'])})
        return {'elapsed':elapsed,'ts':int(time.time()),'ok':True,'merchants':int(c['live_merchants']),'target':int(c['target_merchants']),'fresh':int(h['fresh']),'direct':int(c['direct_live_merchants']),'missing_required':missing,'delivery':h.get('delivery',{}).get('counts',{})}
    except Exception as exc:return {'elapsed':elapsed,'ts':int(time.time()),'ok':False,'merchants':0,'error':type(exc).__name__}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--url',default='http://127.0.0.1:8080');p.add_argument('--hours',type=float,default=72);p.add_argument('--interval',type=int,default=60);p.add_argument('--minimum-merchants',type=int,default=None);p.add_argument('--require-merchant-ids',default='',help='Comma-separated mandatory merchant IDs');p.add_argument('--fraction',type=float,default=.99);p.add_argument('--report',type=pathlib.Path,required=True);p.add_argument('--baseline',action='store_true');a=p.parse_args()
    config=json.loads((pathlib.Path(__file__).resolve().parents[1]/'data/acceptance.json').read_text())
    if a.minimum_merchants is None:a.minimum_merchants=config['minimum']
    if a.baseline:
        a.require_merchant_ids=','.join(config['continuous']);a.fraction=config['fraction']
    if not math.isfinite(a.hours) or a.hours<=0 or a.interval<10 or a.minimum_merchants<1 or not 0<a.fraction<=1:p.error('invalid soak parameters')
    required=set(filter(None,(v.strip() for v in a.require_merchant_ids.split(','))));duration=a.hours*3600;start=time.monotonic();samples=[];a.report.parent.mkdir(parents=True,exist_ok=True)
    # New report only; an interrupted test cannot be accidentally counted as a fresh full run.
    with a.report.open('x',encoding='utf-8') as f:
        while True:
            elapsed=time.monotonic()-start;s=sample(a.url,elapsed,required);samples.append(s)
            if s.get('ok') and a.minimum_merchants>s['target']:
                p.error("minimum-merchants exceeds registered target")
            result=summarize(samples,time.monotonic()-start,duration,a.interval,a.minimum_merchants,a.fraction)
            f.write(json.dumps({'sample':s,'summary':result},ensure_ascii=False)+'\n');f.flush();print(json.dumps(result),flush=True)
            if time.monotonic()-start>=duration:return 0 if result['passed'] else 1
            time.sleep(min(a.interval,max(0,duration-(time.monotonic()-start))))
if __name__=='__main__':raise SystemExit(main())
