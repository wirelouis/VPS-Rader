#!/usr/bin/env python3
"""Bounded public HTML audit, not a production scraper or inventory feed.
No login, checkout, guessed endpoints, or bypass. Print structure and a few
public official product references, never the third-party stock catalogue.
"""
import argparse, collections, datetime, json, pathlib, re, sys, time
import urllib.parse, urllib.robotparser
from html.parser import HTMLParser
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from inventory import Client, FetchError

BASE='https://vpsdan.com'
HOSTS={'vpsdan.com','www.vpsdan.com'}
UA='VPSRadarPublicEvidenceAudit/1.0'
OFFICIAL={
 'lisahost':{'lisahost.com','www.lisahost.com'},
 'lightlayer':{'account.lightlayer.net','lightlayer.net','www.lightlayer.net'},
 'racknerd':{'my.racknerd.com','racknerd.com','www.racknerd.com'},
 'rfchost':{'my.rfchost.com','rfchost.com','www.rfchost.com'}
}
TIMENAME=re.compile(r'(?i)(checked|observed|confirmed|verified|updated|synced|snapshot|fresh|last.?check|stock.?time)')
TIMEVALUE=re.compile(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}')
API_PATH=re.compile(r'["\x27](/(?:api|v[1-9])/[A-Za-z0-9_./{}:-]{2,100})["\x27]')
MAX_TEXT=2_000_000

def safe_link(url,hosts):
    try:
        u=urllib.parse.urlsplit(url)
        return u.scheme=='https' and u.hostname in hosts and not u.username and not u.password and u.port in (None,443)
    except ValueError:return False

def product_ref(url,merchant):
    if not safe_link(url,OFFICIAL[merchant]):return None
    u=urllib.parse.urlsplit(url)
    q=dict(urllib.parse.parse_qsl(u.query,keep_blank_values=True))
    keys=('pid','a','id','cmd','action','rp','gid','package_id','pricing_id')
    public={k:v for k,v in q.items() if k in keys and len(v)<=120 and re.fullmatch(r'[A-Za-z0-9_/.-]+',v)}
    if not public and not re.search(r'/store/[^/]+/[^/]+|/cart/[^/]+/[^/]+',u.path):return None
    return urllib.parse.urlunsplit(('https',u.netloc,u.path,urllib.parse.urlencode(public),''))

class Page(HTMLParser):
    def __init__(self,body):
        super().__init__(convert_charrefs=True);self.scripts=[];self.inline=[];self.links=[];self.attrs=collections.Counter();self.words=[];self.current=None
        self.feed(body);self.close()
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        for k in a:
            if k.startswith('data-'):self.attrs[k]+=1
        if tag=='script':
            self.current=(a,[])
            if a.get('src'):self.scripts.append(a['src'])
        if tag=='link' and a.get('rel')=='modulepreload' and a.get('href'):self.scripts.append(a['href'])
        if tag=='a' and a.get('href'):self.links.append(a['href'])
    def handle_data(self,data):
        if self.current is not None:self.current[1].append(data)
        elif len(self.words)<12000:self.words.append(data.strip())
    def handle_endtag(self,tag):
        if tag=='script' and self.current is not None:
            a,parts=self.current;self.inline.append((a,''.join(parts)));self.current=None

def shape(obj):
    fields=collections.Counter();timestamps=collections.defaultdict(list);visited=0
    def walk(v,depth=0):
        nonlocal visited
        visited+=1
        if depth>14 or visited>50000:return
        if isinstance(v,dict):
            for k,val in v.items():
                if not isinstance(k,str) or len(k)>70:continue
                fields[k]+=1
                if TIMENAME.search(k) and len(timestamps[k])<4:
                    if isinstance(val,str) and TIMEVALUE.match(val):timestamps[k].append(val[:32])
                    elif type(val) in (int,float) and 1_500_000_000<=val<=3_000_000_000_000:timestamps[k].append(val)
                if isinstance(val,(dict,list)):walk(val,depth+1)
        elif isinstance(v,list):
            for a in v[:80]:walk(a,depth+1)
    walk(obj)
    return {'timestamp_fields':{k:list(dict.fromkeys(v)) for k,v in timestamps.items() if v},'fields':[k for k,_ in fields.most_common(80)]}

def describe_link(value,merchant):
    if not isinstance(value,str) or not value:return None
    u=urllib.parse.urlsplit(urllib.parse.urljoin(BASE,value))
    if u.scheme!='https' or u.username or u.password or u.port not in (None,443):return None
    if u.hostname in OFFICIAL[merchant]:
        q=dict(urllib.parse.parse_qsl(u.query,keep_blank_values=True))
        public={k:v for k,v in q.items() if k in ('pid','a','id','cmd','action','rp','gid','package_id','pricing_id') and len(v)<=120 and re.fullmatch(r'[A-Za-z0-9_/.-]+',v)}
        for k in q:
            if re.fullmatch(r'/cart/[A-Za-z0-9_-]+/?',k):public[k]=''
        return urllib.parse.urlunsplit(('https',u.netloc,u.path,urllib.parse.urlencode(public),''))
    return {'host':u.hostname,'path':u.path} if u.hostname in HOSTS else {'host':u.hostname}

def sample_evidence(obj,merchant):
    candidates=[];visited=0
    def walk(v,depth=0):
        nonlocal visited
        visited+=1
        if depth>18 or visited>60000:return
        if isinstance(v,dict):
            m=v.get('merchant')
            if isinstance(m,dict):m=m.get('id') or m.get('slug') or m.get('key')
            if isinstance(m,str) and m.lower()==merchant and isinstance(v.get('name'),str) and ('stock' in v or 'stock_quantity' in v):
                stock=v.get('stock')
                evidence={}
                if isinstance(stock,dict):
                    evidence={k:x for k,x in stock.items() if k in ('checked_at','observed_at','status','state','in_stock','quantity','stock_quantity','stale','available','value') and isinstance(x,(str,int,float,bool,type(None)))}
                elif isinstance(stock,(str,int,float,bool,type(None))):evidence={'value':stock}
                for k in ('checked_at','stock_quantity','stale','changed_at'):
                    if k in v and isinstance(v[k],(str,int,float,bool,type(None))):evidence[k]=v[k]
                stamp=evidence.get('checked_at') or evidence.get('observed_at')
                try:
                    if isinstance(stamp,(int,float)):
                        epoch=stamp/1000 if stamp>1e12 else stamp
                        evidence['checked_at_utc']=datetime.datetime.fromtimestamp(epoch,datetime.timezone.utc).isoformat()
                        evidence['age_seconds']=round(time.time()-epoch)
                except (ValueError,OverflowError,OSError):pass
                candidates.append({'name':v['name'][:160],'source_url':describe_link(v.get('source_url'),merchant),'purchase_url':describe_link(v.get('purchase_url'),merchant),'stock_evidence':evidence})
            for x in v.values():
                if isinstance(x,(dict,list)):walk(x,depth+1)
        elif isinstance(v,list):
            for x in v[:100]:walk(x,depth+1)
    walk(obj)
    # Sample at most three displayed products, with different states if present.
    def variant(row):
        s=row['stock_evidence']
        return str(s.get('status',s.get('state',s.get('in_stock',s.get('available',s.get('value',s.get('stock_quantity')))))))
    chosen=[];seen=set()
    for row in candidates:
        key=variant(row)
        if key not in seen:chosen.append(row);seen.add(key)
        if len(chosen)==3:break
    for row in candidates:
        if len(chosen)==3:break
        if row not in chosen:chosen.append(row)
    return {'sampled_product_rows':len(candidates),'examples':chosen}

def inspect_page(html,url,merchant):
    p=Page(html);refs=[];assets=[];shapes=[];routes=set();samples={}
    for a in p.links:
        ref=product_ref(urllib.parse.urljoin(url,a),merchant)
        if ref and ref not in refs:refs.append(ref)
    for a in p.scripts:
        u=urllib.parse.urljoin(url,a)
        if safe_link(u,HOSTS) and u not in assets:assets.append(u)
    decoder=json.JSONDecoder()
    for attrs,body in p.inline[:80]:
        routes.update(API_PATH.findall(body))
        if len(body)>MAX_TEXT:continue
        typ=attrs.get('type','').lower()
        if typ in ('application/json','application/ld+json') or attrs.get('id')=='__NEXT_DATA__':
            try:
                value=json.loads(body)
                shapes.append({'id':attrs.get('id',''),'type':typ,**shape(value)})
                if attrs.get('id')=='catalog-initial':samples=sample_evidence(value,merchant)
            except (ValueError,RecursionError):pass
        else:
            for match in re.finditer(r'(?:window\.)?(__INITIAL_STATE__|__PRELOADED_STATE__|__NUXT__|__APP_DATA__)\s*=\s*',body):
                try:
                    value,_=decoder.raw_decode(body[match.end():].lstrip());shapes.append({'id':match.group(1),**shape(value)})
                except (ValueError,RecursionError):pass
    display=' '.join(w for w in p.words if w)
    snippets=[m.group(0) for m in re.finditer(r'(?:最近同步|最后确认|待更新|Last sync|last confirmation)[^。|\n]{0,65}',display,re.I)]
    return {'official_product_refs_count':len(refs),'official_product_examples':refs[:3],'inline_json_shapes':shapes[:4],'public_asset_paths':[urllib.parse.urlsplit(a).path for a in assets[:8]],'data_attribute_names':list(p.attrs),'literal_api_paths':sorted(routes)[:20],'freshness_labels':snippets[:5],'product_evidence':samples},assets

def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--report',type=pathlib.Path,required=True);a=ap.parse_args()
    out={'site':BASE,'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'scope':'public HTML only; no stock import','pages':{},'frontend_assets':[]}
    client=Client();robots=urllib.robotparser.RobotFileParser();robots.set_url(BASE+'/robots.txt')
    def get(u,accept):
        if not safe_link(u,HOSTS):raise ValueError('non-public host')
        code,h,raw,final=client.get(u,{'User-Agent':UA,'Accept':accept},timeout=12,allowed_hosts=HOSTS)
        if not safe_link(final,HOSTS):raise ValueError('redirect left approved host')
        if len(raw)>MAX_TEXT:raise ValueError('audit size limit')
        return code,h,raw.decode('utf-8',errors='replace'),final
    try:
        try:
            code,_,body,_=get(BASE+'/robots.txt','text/plain')
            if code!=200:raise ValueError('robots policy unavailable')
            robots.parse(body.splitlines())
        except FetchError as ex:
            if str(ex)=='HTTP 404':robots.parse([])
            else:raise
        out['robots']='checked'
        assets=[]
        for m in OFFICIAL:
            u=BASE+'/cn/vps-catalog/merchant/'+m+'/'
            if not robots.can_fetch(UA,u):
                out['pages'][m]={'status':'robots_disallow'};continue
            time.sleep(1)
            try:
                code,h,html,final=get(u,'text/html')
                if code!=200:raise ValueError('HTTP '+str(code))
                if re.search(r'<title[^>]*>\s*(?:Just a moment|Access Denied|Attention Required)',html,re.I):raise ValueError('challenge or access-denied page')
                result,links=inspect_page(html,final,m);result['http']=code;result['cache_headers']={k:h.get(k) for k in ('Date','Age','Cache-Control') if h.get(k)}
                out['pages'][m]=result
                assets.extend(x for x in links if x not in assets)
            except Exception as ex:
                out['pages'][m]={'error':str(ex)}
                if '403' in str(ex) or '429' in str(ex) or 'challenge' in str(ex).lower():break
        if not any('error' in v for v in out['pages'].values()):
            for u in assets[:3]:
                if not robots.can_fetch(UA,u):continue
                time.sleep(1)
                try:
                    code,_,js,_=get(u,'application/javascript,text/javascript,*/*;q=0.1')
                    if code!=200:continue
                    out['frontend_assets'].append({'path':urllib.parse.urlsplit(u).path,'literal_api_paths':sorted(set(API_PATH.findall(js)))[:30],'public_fetch_path_literals':sorted(set(re.findall(r'["\x27](/vps-catalog/[A-Za-z0-9_./-]+)["\x27]',js)))[:35],'inventory_field_names':sorted(set(re.findall(r'(?i)\b(?:lastCheckedAt|lastConfirmedAt|lastVerifiedAt|stockUpdatedAt|observedAt|checkedAt|updatedAt|syncedAt|last_checked_at|last_confirmed_at|observed_at|stock_updated_at|stockStatus|stock_status)\b',js)))[:30]})
                except Exception as ex:
                    out['frontend_assets'].append({'path':urllib.parse.urlsplit(u).path,'error':str(ex)})
                    if '403' in str(ex) or '429' in str(ex):break
    except Exception as ex:out['error']=str(ex)
    a.report.parent.mkdir(parents=True,exist_ok=True);a.report.write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(out,ensure_ascii=False),flush=True)
    return 0
if __name__=='__main__':sys.exit(main())
