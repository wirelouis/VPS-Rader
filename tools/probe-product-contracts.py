#!/usr/bin/env python3
"""Bounded one-shot public contract investigation; counts and field shapes only."""
import collections,json,pathlib,re,sys,time,urllib.parse,concurrent.futures
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from inventory import Client,payload_rows
from registry import REGISTRY,hosts_for
from discovery import Tree,parse_catalog,detail_state
from cubecloud import CatalogueScript,URL as CUBE_URL
def js(url):
    c,h,x=Client().json(url,{'Cache-Control':'no-cache'},timeout=20)
    if c!=200:raise ValueError('HTTP '+str(c))
    return x
def html(url,hosts):
    c,h,b,f=Client().get(url,{'Accept':'text/html','Cache-Control':'no-cache'},timeout=20,allowed_hosts=hosts)
    if c!=200:raise ValueError('HTTP '+str(c))
    return b.decode('utf-8',errors='replace')
def aggregate():
    base='https://stockping.meowvps.com/v1'
    m=payload_rows(js(base+'/merchants'),('merchants','data','items','results'))
    p=payload_rows(js(base+'/products'),('products','data','items','results'))
    def merchant(x):
        v=x.get('merchant') or x.get('slug') or x.get('merchant_id') or x.get('provider')
        return v.get('id') if isinstance(v,dict) else v
    d=[r for r in p if merchant(r)=='datawave']
    selected={}
    for key in ('datawave','ppflight','akkocloud','vps','backwaves','bwh'):
        rows=[r for r in p if merchant(r)==key]
        selected[key]={'count':len(rows),'sample':[{k:r[k] for k in ('id','name','spec','specs','spec_text','traffic','bandwidth','status','in_stock','stock','state') if k in r} for r in rows[:2]],'spec_keys':dict(collections.Counter(k for r in rows if isinstance(r.get('spec'),dict) for k in r['spec']))}
    return {'datawave_merchant':[{k:r[k] for k in ('slug','id','name','online','status','last_success','last_success_at','last_checked_at','poll_interval_s') if k in r} for r in m if merchant(r)=='datawave' or r.get('id')=='datawave'], 'datawave_statuses':dict(collections.Counter(str(r.get('status',r.get('in_stock',r.get('stock')))) for r in d)),'selected':selected}
def ovh():
    raw=js('https://api.eu.ovhcloud.com/v1/order/catalog/public/vps?ovhSubsidiary=FR')
    plans=[p for p in raw.get('plans',[]) if re.fullmatch(r'vps-\d{4}-model\d+(?:\.LZ)?',str(p.get('planCode','')))]
    p=plans[0] if plans else {}
    return {'root_keys':list(raw),'plan_count':len(plans),'plan_codes':[x.get('planCode') for x in plans],'plan':{k:p[k] for k in p if k not in ('pricings','addons','configurations')},'products_sample':[x for x in raw.get('products',[]) if x.get('name')==p.get('product')][:1],'blobs_sample':str(raw.get('blobs',{}))[:5500]}
def cube():
    parser=CatalogueScript();parser.feed(html(CUBE_URL,hosts_for('cubecloud')))
    raw=json.loads(''.join(parser.blocks))
    return {'root_keys':list(raw),'sample':[{'region':r.get('label'),'tier':t.get('label'),'plan':t.get('plans',[{}])[0]} for r in raw.get('regions',[])[:3] for t in r.get('tiers',[])[:2] if t.get('plans')]}
def page(m,url):
    s=html(url,hosts_for(m));root=Tree(s)
    # A couple of card snippets, not full pages.
    candidates=[]
    for n in root.root.walk():
        if n.tag not in ('div','li','tr','article','section'):continue
        t=n.text()
        if not 45<=len(t)<=1000:continue
        if not re.search(r'(?i)\b(?:vCPU|CPU|RAM|SSD|NVMe|bandwidth|traffic)\b|内存|流量|硬盘',t):continue
        if not re.search(r'(?i)(?:order now|configure|sold out|out of stock|库存|订购|购买|USD|CNY|\$)',t):continue
        candidates.append(t[:900])
    rows,_=parse_catalog(s,url,m,hosts_for(m),allow_stock=True)
    from catalog_display import product_specs
    examples=[{'id':r['id'],'name':r['name'],'url':r['url'],'pid':r.get('pid'),'specs':r.get('specs'),'parsed':product_specs(r),'stock':st} for r,st in rows[:5]]
    return {'bytes':len(s),'samples':sorted(set(candidates),key=len)[:3],'parsed_examples':examples,'parsed_counts':dict(collections.Counter(st for _,st in rows)),'complete_hardware':sum(all(product_specs(r).get(k) is not None for k in ('cpu','ram_mb','disk_gb','bandwidth_mbps')) for r,_ in rows)}
def main():
    tasks={'aggregate':aggregate,'ovh':ovh,'cubecloud':cube,'hostdare':lambda:page('hostdare',REGISTRY['hostdare']['pages'][0]),'dedione':lambda:page('dedione',REGISTRY['dedione']['pages'][0]),'digitalvirt':lambda:page('digitalvirt','https://www.digitalvirt.com/store/jp-vps-lite'),'nosla':lambda:page('nosla',REGISTRY['nosla']['pages'][1])}
    out={}
    def run(key,fn):
        try:return key,fn()
        except Exception as e:return key,{'error':type(e).__name__+': '+str(e)[:250]}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for f in concurrent.futures.as_completed([pool.submit(run,k,v) for k,v in tasks.items()]):
            k,v=f.result();out[k]=v;print('PROBE '+k+' '+json.dumps(v,ensure_ascii=False,default=str),flush=True)
    p=pathlib.Path('verification/product-contracts.json');p.parent.mkdir(exist_ok=True);p.write_text(json.dumps(out,ensure_ascii=False,indent=2,default=str))
if __name__=='__main__':main()
