#!/usr/bin/env python3
"""Bounded one-shot public contract investigation; counts and field shapes only."""
import collections,json,pathlib,re,sys,time,urllib.parse,concurrent.futures
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from inventory import Client,payload_rows
from registry import REGISTRY,hosts_for
from discovery import Tree,parse_catalog,detail_state,nosla_rows,product_link,ovh_plan_specs
from catalog_display import product_specs
import app,supplement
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
        v=x.get('merchant') or x.get('slug') or x.get('merchant_id') or x.get('provider') or str(x.get('id','')).split(':',1)[0]
        return app.merchant(v)
    d=[r for r in p if merchant(r)=='datawave']
    selected={}
    for key in ('datawave','ppflight','akkocloud','vps','backwaves','bwh'):
        rows=[r for r in p if merchant(r)==key]
        selected[key]={'count':len(rows),'sample':[{k:r[k] for k in ('id','name','spec','specs','spec_text','traffic','bandwidth','status','in_stock','stock','state') if k in r} for r in rows[:2]],'spec_keys':dict(collections.Counter(k for r in rows if isinstance(r.get('spec'),dict) for k in r['spec'])),'missing_by_field':dict(collections.Counter(f for r in rows for f in ('cpu','ram_mb','disk_gb','port_mbps','traffic_gb') if isinstance(r.get('spec'),dict) and r['spec'].get(f) is None and not (f=='traffic_gb' and r['spec'].get('traffic_unlimited') is True)))}
    return {'datawave_merchant':[{k:r[k] for k in ('slug','id','name','online','status','last_success','last_success_at','last_checked_at','poll_interval_s') if k in r} for r in m if merchant(r)=='datawave' or r.get('id')=='datawave'], 'datawave_statuses':dict(collections.Counter(str(r.get('status',r.get('in_stock',r.get('stock')))) for r in d)),'selected':selected}
def ovh():
    raw=js('https://api.eu.ovhcloud.com/v1/order/catalog/public/vps?ovhSubsidiary=FR')
    plans=[p for p in raw.get('plans',[]) if re.fullmatch(r'vps-\d{4}-model\d+(?:\.LZ)?',str(p.get('planCode','')))]
    products={p['name']:p for p in raw.get('products',[]) if isinstance(p,dict) and isinstance(p.get('name'),str)}
    return {'plan_count':len(plans),'parsed_specs':{p['planCode']:ovh_plan_specs(p,products,'gra') for p in plans}}
def cube():
    parser=CatalogueScript();parser.feed(html(CUBE_URL,hosts_for('cubecloud')))
    raw=json.loads(''.join(parser.blocks))
    from cubecloud import parse_catalogue
    rows=parse_catalogue('<script id="cc-deploy" type="application/json">'+json.dumps(raw,ensure_ascii=False)+'</script>')
    return {'count':len(rows),'complete_specs':sum(all(product_specs(r)[k] is not None for k in ('cpu','ram_mb','disk_gb','bandwidth_mbps','traffic_gb')) for r,_,_ in rows),'sample':[{k:r[k] for k in ('id','name','spec_structured')} for r,_,_ in rows[:2]]}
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
    rows,_=nosla_rows(s,url,hosts_for(m)) if m=='nosla' else parse_catalog(s,url,m,hosts_for(m),allow_stock=True)
    from catalog_display import product_specs
    examples=[{'id':r['id'],'name':r['name'],'url':r['url'],'pid':r.get('pid'),'specs':r.get('specs'),'parsed':product_specs(r),'stock':st} for r,st in rows[:5]]
    return {'bytes':len(s),'samples':sorted(set(candidates),key=len)[:3],'parsed_examples':examples,'parsed_counts':dict(collections.Counter(st for _,st in rows)),'complete_hardware':sum(all(product_specs(r).get(k) is not None for k in ('cpu','ram_mb','disk_gb','bandwidth_mbps')) for r,_ in rows)}
def details(m,url,expected_name,expected_key):
    c,h,b,final=Client().get(url,{'Accept':'text/html','Cache-Control':'no-cache'},timeout=20,allowed_hosts=hosts_for(m))
    s=b.decode('utf-8',errors='replace');root=Tree(s);u=urllib.parse.urlsplit(final);q=dict(urllib.parse.parse_qsl(u.query))
    from inventory import PageParser
    p=PageParser();p.feed(s)
    fields={a.get('name'):a.get('value') for a in p.inputs if a.get('name') in ('a','pid') and re.fullmatch(r'[A-Za-z0-9_-]{1,40}',a.get('value') or '')}
    labels=[n.text()[:180] for n in root.root.walk() if n.tag in ('h1','h2','h3','h4','h5','h6') and n.text()]
    text=root.root.text()
    signals=[x for x in ('out of stock','sold out','库存不足','售罄','configure product','product configuration','configure your','配置产品','配置您的','available in stock') if x.casefold() in text.casefold()]
    return {'http':c,'final_path':u.path,'final_action':q.get('a'),'fields':fields,'headings':labels[:8],'signals':signals,'form_identifiers':[{'id':str(a.get('id') or '')[:100],'action_path':urllib.parse.urlsplit(a.get('action') or '').path[:100],'action_type':dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(a.get('action') or '').query)).get('a')} for a in p.forms[:10]],'state':detail_state(s,final,m,expected_key,hosts_for(m),url,expected_name)}
def bhl():
    raw=js(supplement.CATALOG);stock=js(supplement.SNAPSHOT);rows=supplement.parse(raw,stock,int(time.time()),app,{'nosla','vmrack','spartanhost'})
    out={}
    for m in ('nosla','vmrack','spartanhost'):
        rr=[(r,k,s,t) for r,k,s,t in rows if r['merchant']==m]
        out[m]={'counts':dict(collections.Counter(s for _,_,s,_ in rr)),'examples':[{'name':r['name'],'key':k,'region':r['region'],'url':r['url'],'price':r['price'],'specs':r['specs'],'traffic':r['traffic'],'state':s} for r,k,s,t in rr[:3]]}
    return out
def main():
    tasks={'aggregate':aggregate,'ovh':ovh,'cubecloud':cube,'hostdare':lambda:page('hostdare',REGISTRY['hostdare']['pages'][0]),'dedione':lambda:page('dedione',REGISTRY['dedione']['pages'][0]),'digitalvirt':lambda:page('digitalvirt','https://www.digitalvirt.com/store/jp-vps-lite'),'nosla':lambda:page('nosla',REGISTRY['nosla']['pages'][1]),'buhuole':bhl,'digitalvirt_detail':lambda:details('digitalvirt','https://www.digitalvirt.com/cart.php?a=add&pid=42','JP-L1-1C1G','digitalvirt:42'),'dedione_detail':lambda:details('dedione','https://dedione.com/store/special-vps-plans/20250927-kc-special-2099','20250927-KC-Special-20.99','dedione:official:6c56fd1cee2feda3a82aeb0e')}
    out={}
    def run(key,fn):
        try:return key,fn()
        except Exception as e:return key,{'error':type(e).__name__+': '+str(e)[:250]}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for f in concurrent.futures.as_completed([pool.submit(run,k,v) for k,v in tasks.items()]):
            k,v=f.result();out[k]=v;print('PROBE '+k+' '+json.dumps(v,ensure_ascii=False,default=str),flush=True)
    p=pathlib.Path('verification/product-contracts.json');p.parent.mkdir(exist_ok=True);p.write_text(json.dumps(out,ensure_ascii=False,indent=2,default=str))
if __name__=='__main__':main()
