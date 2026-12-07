#!/usr/bin/env python3
"""Optional public-page browser probe for JS-rendered stores. No login or purchase.
Playwright is a test-only dependency. Captures visible DOM and sanitized request metadata.
Inspect output locally before sharing. This tool does not update production stock.
"""
import argparse,json,pathlib,sys,urllib.parse,re
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from registry import REGISTRY,hosts_for
from http_evidence import summarize
from playwright.sync_api import sync_playwright

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('merchants',nargs='+',choices=sorted(k for k,v in REGISTRY.items() if v['pages'] and v['hosts']));p.add_argument('--output',type=pathlib.Path,required=True);p.add_argument('--executable');a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
 report=[]
 with sync_playwright() as pw:
  browser=pw.chromium.launch(headless=True,executable_path=a.executable,args=['--no-sandbox','--disable-dev-shm-usage'],timeout=15000)
  for m in a.merchants:
   hosts=hosts_for(m);context=browser.new_context();page=context.new_page();requests=[]
   def allowed(host):
    return host in hosts or (m=='panstar' and bool(host) and host.endswith('.panstar.ai'))
   def route(r):
    u=urllib.parse.urlsplit(r.request.url)
    if u.scheme=='https' and allowed(u.hostname) and r.request.method in ('GET','HEAD','OPTIONS') and not re.search(r'/(?:checkout|purchase|order|cart)(?:/|$)',u.path,re.I):r.continue_()
    else:r.abort()
   def response(r):
    if len(requests)>=300:return
    u=urllib.parse.urlsplit(r.url)
    if allowed(u.hostname) and r.request.resource_type in ('xhr','fetch','document'):
     path='/'.join('<redacted>' if len(seg)>64 or not re.fullmatch(r'[A-Za-z0-9_.-]*',seg) else seg for seg in u.path.split('/'))
     entry={'host':u.hostname,'path':path,'query_keys':sorted({k for k,_ in urllib.parse.parse_qsl(u.query) if re.fullmatch(r'[A-Za-z0-9_-]{1,64}',k)}),'status':r.status,'type':r.request.resource_type,'content_type':r.headers.get('content-type','').split(';')[0]}
     if r.request.resource_type in ('xhr','fetch') and 'json' in entry['content_type'].lower():
      try:
       if int(r.headers.get('content-length','0') or 0)<=2*1024*1024:
        body=r.body()
        if len(body)<=2*1024*1024:entry['json_shape']=summarize(json.loads(body))
      except Exception:entry['json_shape_error']='unavailable'
     requests.append(entry)
   page.route('**/*',route);page.on('response',response)
   entry={'merchant':m,'pages':[]}
   for i,url in enumerate(REGISTRY[m]['pages'][:3]):
    requests.clear();result={'page_index':i}
    try:
     page.goto(url,wait_until='domcontentloaded',timeout=20000);page.wait_for_timeout(4000)
     if not allowed(urllib.parse.urlsplit(page.url).hostname):raise ValueError('redirect outside official hosts')
     # Save visible text, not hidden inputs, cookie headers or request bodies.
     visible=page.locator('body').inner_text(timeout=5000)[:300000];file=f'{m}-{i}.txt';(a.output/file).write_text(visible)
     result.update(status='captured',text_file=file,requests=list(requests))
    except Exception as ex:result.update(status='failed',error=type(ex).__name__,requests=list(requests))
    entry['pages'].append(result)
   context.close();report.append(entry);print(m,entry['pages'],flush=True)
  browser.close()
 (a.output/'manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');return int(any(x['status']=='failed' for m in report for x in m['pages']))
if __name__=='__main__':sys.exit(main())
