"""Public VMRack Nuxt SKU catalogue, derived from the verified diagnostic.
No JavaScript execution, authentication, or purchase requests.
Evidence: actions/runs/47920080705; PR #14 comment 7496315399.
"""
import json
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit,parse_qs

URL='https://www.vmrack.net/pricing'
FALLBACK='https://www.vmrack.net/zh-CN/pricing'
HOSTS={'www.vmrack.net','vmrack.net'}
FLASH_IDS=('2032397092393959424','2082383856451452928')
SKU=re.compile(r'L[123]\.(?:B?VPS)[A-Z0-9]*(?:\.[A-Z0-9]+)+\Z',re.I)
ID=re.compile(r'\d{16,22}\Z')
FIELDS=('id','region_id','product_id','name','region_name','product','cpu','mem','sys_disk_capacity','data_disk','ip_num','bandwidth','tenancy','price','renewal_price','original_price','traffic','traffic_type','bandwidth_type_id','num','stock_status','official_web_show','price_web_show','region_country','set_prices')
# Cross-checked with the public stock list in the 2026-12-08 diagnostic.
# 2: limited/available, 3: exhausted. All other enums fail closed,
# particularly 0 on historical flash deals. No quantity is inferred.
STOCK={2:'in',3:'out'}

class Page(HTMLParser):
    def __init__(self,html):
        if len(html)>8*1024*1024:raise ValueError('VMRack HTML too large')
        super().__init__(convert_charrefs=False)
        self.payloads=[];self.assets=[];self.current=None;self.feed(html)
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='script':
            if a.get('src'):self.assets.append(a['src'])
            self.current=[] if a.get('id')=='__NUXT_DATA__' and a.get('type')=='application/json' else None
        if tag=='link' and a.get('rel')=='modulepreload' and a.get('href'):self.assets.append(a['href'])
    def handle_data(self,data):
        if self.current is not None:self.current.append(data)
    def handle_endtag(self,tag):
        if tag=='script' and self.current is not None:
            self.payloads.append(''.join(self.current));self.current=None

def decode(graph,ref,trail=(),depth=0):
    """Resolve bounded devalue references, rejecting cyclic/unsupported objects."""
    if type(ref) is not int or not 0<=ref<len(graph) or ref in trail or depth>12:return None
    node=graph[ref]
    if type(node) in (str,int,float,bool,type(None)):return node
    if isinstance(node,dict) and len(node)<=128:
        return {k:decode(graph,v,trail+(ref,),depth+1) for k,v in node.items()}
    if isinstance(node,list) and len(node)<=128:
        if node and isinstance(node[0],str):return None
        return [decode(graph,v,trail+(ref,),depth+1) for v in node]
    return None

def localized(value):
    if isinstance(value,dict):return str(value.get('en') or value.get('zh-CN') or '')
    if not isinstance(value,str):return ''
    if value.startswith('{'):
        try:return localized(json.loads(value))
        except ValueError:return ''
    return value

def raw_rows(html,expected_pid=None):
    page=Page(html)
    if len(page.payloads)!=1:raise ValueError('VMRack requires one public Nuxt payload')
    try:graph=json.loads(page.payloads[0])
    except ValueError as ex:raise ValueError('VMRack Nuxt payload is not JSON') from ex
    if not isinstance(graph,list) or not graph or len(graph)>50000:raise ValueError('VMRack unexpected Nuxt graph')
    out={}
    for node in graph:
        if not isinstance(node,dict) or not {'id','name','product_id','region_id','stock_status'}<=node.keys():continue
        name=localized(decode(graph,node['name']))
        if not SKU.fullmatch(name):continue
        row={k:decode(graph,node.get(k)) for k in FIELDS}
        pid=row['id']
        if not isinstance(pid,str) or not ID.fullmatch(pid) or not all(isinstance(row[k],str) and ID.fullmatch(row[k]) for k in ('product_id','region_id')):raise ValueError('VMRack SKU identity malformed')
        if pid==row['product_id']:raise ValueError('VMRack package confused with product group')
        row['name']=name
        if expected_pid is not None and pid!=expected_pid:continue
        if pid in out and out[pid]!=row:raise ValueError('VMRack contradictory package identity')
        out[pid]=row
    if not out and expected_pid is None:raise ValueError('VMRack Nuxt graph has no identified VPS SKU')
    return list(out.values())

def stock(row):
    status=row.get('stock_status')
    return STOCK.get(status,'unknown') if type(status) is int else 'unknown'

def positive_int(value):
    if type(value) not in (int,str):return None
    if not re.fullmatch(r'\d{1,12}',str(value)):return None
    n=int(value)
    return n if n>0 else None

def parse_row(row,url=URL,special=False):
    pid=row['id'];name=row['name'];dc=localized(row['product']);region=localized(row['region_name'])
    typed={}
    size=re.search(r'\.(\d+)C(\d+)G(?:\.|$)',name,re.I)
    if size:typed={'cpu':int(size[1]),'ram_mb':int(size[2])*1024}
    # Retain raw schema fields for later unit verification; don't misrepresent
    # encoded prices, disks or traffic as dollars/GB without documented units.
    item={'id':'vmrack:'+pid,'merchant':'vmrack','pid':pid,'name':name,'kind':'special' if special else 'regular',
          'region':region or ('Los Angeles' if dc.startswith('LAX-') else ''),
          'source':url,'url':url,'spec_structured':typed,
          'vmrack_raw_fields':{k:row[k] for k in FIELDS if k not in ('id','name') and row.get(k) is not None},
          'note':'Official public Nuxt SKU; unspecified field units are not inferred.'}
    if re.fullmatch(r'LAX-DC[12]',dc):item['datacenter']=dc.removeprefix('LAX-')
    return item,pid,stock(row)

def offer_identity(url):
    """Recognize exact public flash or activation routes, never a cart/session index."""
    try:u=urlsplit(url)
    except (ValueError,TypeError):return ''
    try:
        if u.scheme!='https' or u.hostname not in HOSTS or u.username or u.password or u.port not in (None,443):return ''
    except ValueError:return ''
    path=u.path.rstrip('/')
    m=re.fullmatch(r'/(?:zh-CN/|en/)?vps/flash-deals/(\d{16,22})',path)
    if m:return m[1]
    if path in ('/deploy-new-instance/vps-activation-deals','/zh-CN/deploy-new-instance/vps-activation-deals','/en/deploy-new-instance/vps-activation-deals'):
        ids=parse_qs(u.query).get('id',[])
        if len(ids)==1 and ID.fullmatch(ids[0]):return ids[0]
    return ''


def parse(html,url=URL,expected_pid=None):
    u=urlsplit(url)
    if u.scheme!='https' or u.hostname not in HOSTS or u.username or u.password:raise ValueError('VMRack untrusted catalogue URL')
    if expected_pid is None and u.path.rstrip('/') not in ('/pricing','/zh-CN/pricing'):raise ValueError('VMRack not pricing page')
    if expected_pid is not None and offer_identity(url)!=expected_pid:raise ValueError('VMRack offer identity mismatch')
    return [parse_row(r,url,expected_pid is not None) for r in raw_rows(html,expected_pid)]
