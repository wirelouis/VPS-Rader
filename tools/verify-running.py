#!/usr/bin/env python3
"""Strict acceptance against a running VPS Radar, without sending notifications.
Success requires the requested number of target merchants with current fresh stock.
"""
import argparse,json,pathlib,sys,time,urllib.request,urllib.error

def write_report(path,report):
 path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');tmp.replace(path)

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--url',default='http://127.0.0.1:8080');p.add_argument('--require-merchants',type=int,default=58);p.add_argument('--require-merchant-ids',default='',help='Comma-separated required merchant IDs, in addition to numeric threshold');p.add_argument('--wait',type=int,default=0,help='Maximum seconds to allow workers to establish live coverage');p.add_argument('--report',type=pathlib.Path);a=p.parse_args()
 if a.require_merchants<1 or a.wait<0:p.error('invalid threshold')
 required=set(filter(None,a.require_merchant_ids.split(',')));deadline=time.monotonic()+a.wait;last={};best=None;attempts=0
 while True:
  try:
   with urllib.request.urlopen(a.url.rstrip('/')+'/api/dashboard',timeout=10) as r:data=json.load(r)
   c=data['coverage'];h=data['health'];missing=[x['id'] for x in c['merchants'] if x['target'] and not x.get('fast_fresh',x['fresh'])]
   missing_required=sorted(required-{x['id'] for x in c['merchants'] if x['target'] and x.get('fast_fresh',x['fresh'])});passed=c['live_merchants']>=a.require_merchants and not missing_required
   last={'mode':'running_service','checked_at':int(time.time()),'passed':passed,'required_live_merchants':a.require_merchants,'coverage':{k:v for k,v in c.items() if k!='merchants'},'missing_live_merchants':missing,'missing_required_merchants':missing_required,'fresh_products':h['fresh'],'sources':h['sources']}
   last['merchants']=[{k:x[k] for k in ('id','name','target','products','fresh','fast_fresh','slow_fresh','direct_fresh','state','sources')} for x in c['merchants']]
   if best is None or c['live_merchants']>best['live_merchants']:best={'live_merchants':c['live_merchants'],'direct_live_merchants':c['direct_live_merchants'],'checked_at':last['checked_at'],'missing_live_merchants':missing}
   print(f"{c['live_merchants']}/{c['target_merchants']} merchants, {h['fresh']} fresh products; threshold {a.require_merchants}",flush=True)
  except Exception as e:
   last={'mode':'running_service','checked_at':int(time.time()),'passed':False,'error':f'{type(e).__name__}: {e}'};print(last['error'],flush=True)
  attempts+=1;last['attempts']=attempts;last['best_observed_coverage']=best;last['complete']=False
  if a.report:write_report(a.report,last)
  if last.get('passed') or time.monotonic()>=deadline:break
  time.sleep(min(15,max(0,deadline-time.monotonic())))
 last['complete']=True
 if a.report:write_report(a.report,last)
 print(json.dumps(last,ensure_ascii=False,indent=2));return 0 if last.get('passed') else 1
if __name__=='__main__':sys.exit(main())
