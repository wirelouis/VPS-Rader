#!/usr/bin/env python3
"""Offline build-time acquisition of public official icons. Never run in a user's browser.
Uses explicit host allowlists only; stores bounded raster PNG and provenance, no external URLs at runtime.
"""
import base64,collections,concurrent.futures,hashlib,io,json,pathlib,re,socket,ipaddress,urllib.request,urllib.parse,urllib.error
from html.parser import HTMLParser
from PIL import Image
from defusedxml import ElementTree
import cairosvg
ROOT=pathlib.Path(__file__).resolve().parents[1]
DOMAINS=json.loads((ROOT/'data/brand-domains.json').read_text())
REFERENCES=json.loads((ROOT/'data/brand-reference-icons.json').read_text())['images']
REFERENCE_PAGES=json.loads((ROOT/'data/brand-reference-pages.json').read_text())
Image.MAX_IMAGE_PIXELS=2000000
LIMIT=1000000
FLAG_REF='5667d75be0c0396f29fdc73e2b2e341d0e702843'
FLAGS='us hk jp sg tw de kr gb au nl ca fr pl it be ch at cz es ie se bg in vn mo th my tr cn fi no dk ro pt nz ae id ph br mx za il is'.split()
class Links(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.urls=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='link' and a.get('href') and ('icon' in str(a.get('rel','')).lower()):
            self.urls.append(a['href'])
        elif tag=='img' and a.get('src') and re.search(r'(?:^|[\s_-])(?:brand|logo|wordmark)(?:$|[\s_-])',' '.join(str(a.get(k,'')) for k in ('alt','class','id')),re.I):
            self.urls.append(a['src'])
        elif tag=='meta' and a.get('property') in ('og:image','og:image:secure_url') and re.search(r'(?:logo|favicon|brand|icon)',str(a.get('content','')),re.I):
            self.urls.append(a['content'])
def validate(url,hosts):
    p=urllib.parse.urlsplit(url)
    if p.scheme!='https' or p.hostname not in hosts or p.username or p.password or p.port not in (None,443):raise ValueError('outside approved HTTPS host')
    for addr in socket.getaddrinfo(p.hostname,443,type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(addr[4][0]).is_global:raise ValueError('non-public address')
class Redirect(urllib.request.HTTPRedirectHandler):
    def __init__(self,hosts):self.hosts=hosts
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        validate(newurl,self.hosts);return super().redirect_request(req,fp,code,msg,headers,newurl)
def fetch(url,hosts):
    validate(url,hosts)
    op=urllib.request.build_opener(Redirect(hosts))
    with op.open(urllib.request.Request(url,headers={'User-Agent':'VPS-Radar public brand icon collector','Accept':'image/*,text/html;q=0.9,*/*;q=0.1'}),timeout=5) as r:
        final=r.geturl();validate(final,hosts);data=r.read(LIMIT+1)
        if len(data)>LIMIT:raise ValueError('asset too large')
        return data,final,r.headers.get('Content-Type','')
def raster(data,flag=False):
    if data.lstrip().startswith((b'<svg',b'<?xml')) or b'<svg' in data[:500]:
        if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():raise ValueError('unsafe SVG')
        root=ElementTree.fromstring(data)
        if root.tag.split('}')[-1]!='svg':raise ValueError('not an SVG')
        for el in root.iter():
            if el.tag.split('}')[-1] in ('script','foreignObject','iframe','image'):raise ValueError('unsupported SVG element')
            for k,v in el.attrib.items():
                if k.split('}')[-1]=='href' and not v.startswith('#'):raise ValueError('external SVG href')
                if any(not x.strip().strip("'\"").startswith('#') for x in re.findall(r'url\(([^)]+)\)',v,re.I)):raise ValueError('external SVG URL')
            if el.tag.split('}')[-1]=='style' and ('@import' in (el.text or '').lower() or re.search(r'url\((?!\s*[\'"]?#)',el.text or '',re.I)):raise ValueError('external style')
        data=cairosvg.svg2png(bytestring=data,output_width=64,output_height=48 if flag else 64,unsafe=False)
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        if not im.width or not im.height or im.width*im.height>2000000:raise ValueError('invalid dimensions')
        im=im.convert('RGBA')
        if flag:im.thumbnail((48,36),Image.Resampling.LANCZOS);result=im
        else:
            bbox=im.getbbox()
            if bbox:im=im.crop(bbox)
            im.thumbnail((48,48),Image.Resampling.LANCZOS)
            result=Image.new('RGBA',(48,48));result.alpha_composite(im,((48-im.width)//2,(48-im.height)//2))
        if result.getbbox() is None:raise ValueError('empty image')
        out=io.BytesIO();result.save(out,format='PNG',optimize=True)
        return out.getvalue()
def entry(data,url,flag=False):
    png=raster(data,flag)
    return {'source':url,'sha256':hashlib.sha256(png).hexdigest(),'png':base64.b64encode(png).decode('ascii')}
class NamedImages(HTMLParser):
    def __init__(self,names,telegram=False):
        super().__init__(convert_charrefs=True)
        self.names={re.sub(r'[\W_]+','',x.casefold()) for x in names}
        self.telegram=telegram;self.urls=[];self.stack=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs);labels=[a.get('alt',''),a.get('aria-label',''),a.get('title','')]
        def exact(s):
            q=re.sub(r'[\W_]+','',str(s).casefold())
            return any(q in (n,n+'logo',n+'brandicon',n+'icon') for n in self.names)
        if tag=='img' and (any(exact(x) for x in labels) or any(self.stack[-3:])):
            if a.get('src'):self.urls.append(a['src'])
        if self.telegram and tag=='meta' and a.get('property')=='og:image' and a.get('content'):self.urls.append(a['content'])
        if tag not in ('area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'):
            self.stack.append(any(exact(x) for x in labels))
    def handle_endtag(self,tag):
        if tag not in ('area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr') and self.stack:self.stack.pop()
def reference_icon(page):
    url=page['url'];host=urllib.parse.urlsplit(url).hostname
    data,final,_=fetch(url,{host})
    parser=NamedImages(page['names'],page.get('telegram',False));parser.feed(data.decode('utf-8','replace'))
    for raw in list(dict.fromkeys(parser.urls))[:6]:
        try:
            asset=urllib.parse.urljoin(final,raw);p=urllib.parse.urlsplit(asset)
            # Explicitly known image hosts, never arbitrary destinations from HTML.
            allowed={host,'img.pickmyvps.com','www.gemvps.com','gemvps.com','cdn.brandfetch.io'}
            if page.get('telegram') and p.hostname and re.fullmatch(r'(?:cdn\d+|telesco)\.(?:telesco\.pe|telegram-cdn\.org)',p.hostname):allowed.add(p.hostname)
            raw,actual,_=fetch(asset,allowed)
            result=entry(raw,actual);result.update(origin='reference',reference_page=final)
            return result
        except Exception:continue
    return None
def collect(item):
    key,domains=item;hosts=set(domains)
    # www variants are the same explicitly identified site's public host, not arbitrary third parties.
    hosts|={'www.'+h for h in domains if not h.startswith('www.') and h.count('.')<=2}
    errors=[]
    # Public official announcement channels verified by their website links.
    for page in REFERENCE_PAGES.get(key,[]):
        if not page.get('telegram'):continue
        try:
            found=reference_icon(page)
            if found:return key,found
        except Exception as ex:errors.append(type(ex).__name__)
    for domain in domains[:3]:
        base='https://'+domain;urls=[]
        try:
            html,final,ctype=fetch(base+'/',hosts)
            parser=Links();parser.feed(html.decode('utf-8','replace'))
            urls.extend(urllib.parse.urljoin(final,u) for u in parser.urls[:8])
        except Exception as ex:errors.append(type(ex).__name__)
        urls.extend((base+'/favicon.ico',base+'/favicon.png',base+'/favicon.svg'))
        # Small bounded set of conventional public branding resources. No auth,
        # no protection bypass, and no generic default control-panel icons.
        urls.extend(base+x for x in ('/assets/img/logo.png','/assets/images/logo.png','/images/logo.png','/static/logo.svg','/logo.svg','/templates/lagom2/assets/img/logo.svg'))
        for url in list(dict.fromkeys(urls))[:17]:
            try:
                data,final,_=fetch(url,hosts);return key,dict(entry(data,final),origin='official')
            except Exception as ex:errors.append(type(ex).__name__)
    # Exact public provider-directory references, only after official candidates fail.
    for page in REFERENCE_PAGES.get(key,[]):
        try:
            found=reference_icon(page)
            if found:return key,found
        except Exception as ex:errors.append(type(ex).__name__)
    if key in REFERENCES:
        try:
            raw,final,_=fetch(REFERENCES[key],{'img.pickmyvps.com'})
            return key,dict(entry(raw,final),origin='reference')
        except Exception as ex:errors.append(type(ex).__name__)
    return key,{'error':','.join(sorted(set(errors))) or 'no supported icon'}
def flag(code):
    url=f'https://raw.githubusercontent.com/lipis/flag-icons/{FLAG_REF}/flags/4x3/{code}.svg'
    try:return code.upper(),entry(fetch(url,{'raw.githubusercontent.com'})[0],url,True)
    except Exception as ex:return code.upper(),{'error':type(ex).__name__}
def main():
    previous=json.loads((ROOT/'web'/'brand-assets.json').read_text())
    brands=dict(previous.get('brands',{}));flags=dict(previous.get('flags',{}))
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        brands.update(dict(ex.map(collect,[(k,v) for k,v in DOMAINS.items() if not brands.get(k,{}).get('png')])))
        flags.update(dict(ex.map(flag,[v for v in FLAGS if not flags.get(v.upper(),{}).get('png')])))
    # Shared/default hosting-control-panel icons are not distinct branding.
    hashes=collections.Counter(v.get('sha256') for v in brands.values() if v.get('png'))
    for k,v in list(brands.items()):
        if v.get('sha256') and hashes[v['sha256']]>1:brands[k]={'error':'duplicate generic icon'}
    for kind,values in [('brands',brands),('flags',flags)]:
        for key,value in sorted(values.items()):
            print('RADAR_ASSET '+json.dumps({'kind':kind,'key':key,'value':value},ensure_ascii=True,separators=(',',':')),flush=True)
    result={'brands':brands,'flags':flags}
    out=ROOT/'verification'/'brand-assets.json';out.parent.mkdir(exist_ok=True);out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print('ASSET_SUMMARY '+json.dumps({kind:{'actual':sum('png' in v for v in group.values()),'total':len(group)} for kind,group in result.items()}),flush=True)
if __name__=='__main__':main()
