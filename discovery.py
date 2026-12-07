"""P2: conservative read-only public catalogue discovery and official stock adapters.
Only configured HTTPS hosts, bounded traversal, no checkout / login / POST.
An enabled order control in a verified exact product card is stock evidence.
Explicit sold-out signals take precedence.
"""
import hashlib, json, re, time, urllib.parse
import catalog_quality
from collections import defaultdict, deque
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from inventory import Adapter, env_int, env_bool, FetchError, fresh, unix, stock_refresh_schedule, fetch_error_detail
from registry import REGISTRY, hosts_for, AGGREGATE_STOCK_ONLY, AGGREGATE_METADATA_ONLY

VOID={'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}
CHALLENGE=re.compile(r'just a moment|verify you are human|checking your browser|access denied|cloudflare ray id|captcha challenge|enable javascript and cookies|maintenance mode',re.I)
STOCK_OUT=re.compile(r'^(?:sold\s*out|out of stock|已售罄|售罄|缺货|無庫存|库存不足|暂时售罄|暂无库存|名额已满|售完|已售完|暫無庫存|名額已滿|0\s+available|0\s*(?:台|件)(?:可用|剩余)?|(?:剩余|库存)\s*[:：]?\s*0\s*(?:台|件)?)$',re.I)
STOCK_IN=re.compile(r'^(?:in stock|available|有货|有庫存|库存充足|[1-9]\d*\s+available|(?:剩余|库存)\s*[:：]?\s*[1-9]\d*\s*(?:台|件)?|stock\s*[:：]?\s*[1-9]\d*)$',re.I)
PRICE=re.compile(r'(?:US\$|USD\s*\$?|CNY\s*¥?|[$¥￥€£])\s*[\d,.]+(?:\s*(?:USD|CNY|EUR|GBP|/\s*(?:mo(?:nth)?|yr|year|月|年|季)|月付|年付|每月|每年))?',re.I)
ORDER_LABEL=re.compile(r'^(?:order(?: now| this package)?|buy(?: now)?|deploy(?: vps)?|purchase(?: plan)?|get started|立即(?:购买|订购|下单)|订购|购买|下单|查看|查看套餐|了解更多|配置|立即開通|立即訂購)(?:\s*[-–].*)?$',re.I)
VPS_GROUP=re.compile(r'vps|vds|kvm|virtual server|cloud server|cloud instance|cloud vm|cloud hosting|云服务器|雲主機|云主机|轻量|輕量|特价|特價|优惠|優惠|promo|special|black.friday|new.year|\bvm\b|虚拟主机|虛擬主機',re.I)
EXCLUDE_GROUP=re.compile(r'dedicated|bare.metal|colocation|domain|license|minecraft|shared hosting|web hosting|reseller|物理机|物理機|独立服务器|獨立服務器|域名|授权|授權|托管|託管|虚拟主机|虛擬主機',re.I)

def invisible(tag,attrs):
    return tag in ('script','style','template','noscript') or 'hidden' in attrs or attrs.get('aria-hidden')=='true' or bool(re.search(r'(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important)?\s*(?:;|$)',attrs.get('style') or '',re.I)) or bool({'d-none','hidden'} & set((attrs.get('class') or '').split()))

class Node:
    def __init__(self,tag='',attrs=None,parent=None):self.tag=tag;self.attrs=attrs or {};self.parent=parent;self.children=[]
    def walk(self):
        if invisible(self.tag,self.attrs):return
        yield self
        for c in self.children:
            if isinstance(c,Node):yield from c.walk()
    def text(self):
        if invisible(self.tag,self.attrs):return ''
        return ' '.join(' '.join(c.text() if isinstance(c,Node) else c for c in self.children).split())

class Tree(HTMLParser):
    def __init__(self,html):
        super().__init__(convert_charrefs=True);self.root=Node();self.current=self.root;self.nodes=0;self.feed(html)
    def handle_starttag(self,t,attrs):
        self.nodes+=1
        if self.nodes>90000:raise ValueError('too many HTML elements')
        n=Node(t,dict(attrs),self.current);self.current.children.append(n)
        if t not in VOID:self.current=n
    def handle_startendtag(self,t,attrs):
        self.handle_starttag(t,attrs)
        if t not in VOID:self.handle_endtag(t)
    def handle_endtag(self,t):
        n=self.current
        while n.parent:
            if n.tag==t:self.current=n.parent;return
            n=n.parent
    def handle_data(self,d):self.current.children.append(d)

# Product-scoped order controls, not generic navigation or disabled buttons.
PURCHASE_LABEL=re.compile(r'^(?:order(?: now| this package)?|buy(?: now)?|deploy(?: vps| now)?|purchase(?: plan| now)?|立即(?:购买|订购|下单|開通|開啟|訂購|購買)|订购|购买|下单|立即开通|立即申请|選購|select(?: plan)?)(?:\s*[-–].*)?return hashlib.sha256(s.encode()).hexdigest()[:24]

def allowed_url(url,hosts):
    try:
        p=urllib.parse.urlsplit(url)
        return p.scheme=='https' and p.hostname in hosts and not p.username and not p.password and p.port in (None,443)
    except ValueError:return False

def category_url(url, label, hosts):
    if not allowed_url(url,hosts) or not label or EXCLUDE_GROUP.search(label):return ''
    p=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(p.query,keep_blank_values=True));route=q.get('rp','') or p.path
    # HostBill's SEO cart path is a query key with an empty value, not a
    # conventional query parameter. Only public, named cloud categories.
    if p.hostname=='account.lightlayer.net' and not q.get('action') and not q.get('id'):
        paths=[k for k in q if re.fullmatch(r'/cart/(?:[0-9]+-)?(?:featured-picks|specialoffer|los-angeles|losangeles|san-jose|sanjose|hong-kong|hongkong|taiwan|singapore|tokyo|london|frankfurt|ashburn)/?',k,re.I)]
        if len(paths)==1:return urllib.parse.urlunsplit(('https',p.netloc,'/index.php',urllib.parse.urlencode({paths[0]:''}),''))
    if not VPS_GROUP.search(label) and not (p.hostname in ('my.rfchost.com','www.rfchost.com','rfchost.com') and re.search(r'China Optimization Network|International Optimization Network',label,re.I)):return ''
    if re.fullmatch(r'(?:/billing)?/store/[a-zA-Z0-9_/-]+/?',route):
        return urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'rp':route}),'') ) if q.get('rp') else urllib.parse.urlunsplit(('https',p.netloc,route,'',''))
    if p.hostname=='ccp.nosla.cloud' and re.fullmatch(r'/order/main/(?:packages|index)/[A-Za-z0-9_-]+/?',p.path) and not q.get('package_id') and not q.get('pricing_id'):
        if q.get('group_id') and not q['group_id'].isdigit():return ''
        return urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'group_id':q['group_id']}) if q.get('group_id') else '',''))
    if p.hostname=='account.lightlayer.net' and (q.get('cmd')=='cart' or any(k.startswith('/cart/') for k in q)) and not q.get('action') and not q.get('id'):
        return urllib.parse.urlunsplit(('https',p.netloc,p.path,p.query,''))
    if p.path.endswith('/cart.php') and q.get('gid','').isdigit() and 'pid' not in q and 'a' not in q:
        return urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'gid':q['gid']}),''))
    return ''

def product_link(url, m, hosts):
    if not allowed_url(url,hosts):return None
    p=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(p.query));pid=q.get('pid','')
    # WHMCS only. Never infer a product identity from a category, cart index, or order button.
    if pid.isdigit() and (p.path.endswith('/cart.php') and q.get('a')=='add' or p.path.endswith('/aff.php')):
        u=urllib.parse.urlunsplit(('https',p.netloc,p.path.rsplit('/',1)[0]+'/cart.php',urllib.parse.urlencode({'a':'add','pid':pid}),''))
        return m+':'+pid,pid,u
    # WHMCS SEO links are stable two-segment product routes, not category IDs.
    # Keep them source-local until a merchant-provided PID binding is verified.
    route=q.get('rp','') or p.path
    if REGISTRY.get(m,{}).get('adapter')=='whmcs' and m!='digitalvirt' and re.fullmatch(r'(?:/billing)?/store/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+/?',route):
        path=route.rstrip('/')
        if EXCLUDE_GROUP.search(path):return None
        u=urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'rp':path}),'') ) if q.get('rp') else urllib.parse.urlunsplit(('https',p.netloc,path,'',''))
        known=REGISTRY[m].get('product_aliases',{}).get(path)
        if known and ((m=='spartanhost' and p.hostname=='billing.spartanhost.net') or (m=='greencloud' and p.hostname in ('greencloudvps.com','www.greencloudvps.com','billing.greencloudvps.com'))):return m+':'+known,known,u
        return m+':official:'+digest(path),'',u
    if m=='aaitr' and p.hostname in ('aaitr.com','www.aaitr.com') and route.rstrip('/')=='/store/pr/static-verizon':
        return 'aaitr:11','11','https://www.aaitr.com/store/pr/static-verizon'
    if m=='nosla' and p.hostname=='ccp.nosla.cloud' and re.fullmatch(r'/order/main/packages/[A-Za-z0-9_-]+/?',p.path) and q.get('group_id','').isdigit() and q.get('package_id','').isdigit():
        pid=q['package_id'];u=urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'group_id':q['group_id'],'package_id':pid}),''))
        return m+':package:'+pid,'',u
    if m=='lightlayer' and p.hostname=='account.lightlayer.net' and q.get('cmd')=='cart' and q.get('action')=='add' and q.get('id','').isdigit():
        pid=q['id'];u='https://account.lightlayer.net/?'+urllib.parse.urlencode({'cmd':'cart','action':'add','id':pid})
        return m+':'+pid,pid,u
    if m=='digitalvirt' and re.fullmatch(r'/store/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+/?',p.path):
        # Official product slug, not a PID or group URL. Keep it distinct from historical PID archives.
        path=p.path.rstrip('/');u=urllib.parse.urlunsplit(('https',p.netloc,path,'',''))
        known=REGISTRY[m].get('product_aliases',{}).get(path)
        return (m+':'+known,known,u) if known else (m+':official:'+digest(path),'',u)
    if m=='akile' and q.get('planId','').isdigit() and '/shop/server' in p.path:
        stable={k:q[k] for k in ('type','areaId','nodeId','planId') if k in q}
        u=urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode(stable),''))
        return m+':official:'+digest(json.dumps(stable,sort_keys=True)),'',u
    if m=='cloudcone' and p.hostname in ('app.cloudcone.com','app.cloudcone.com.cn') and re.fullmatch(r'/vps/\d+/create/?',p.path):
        stable={k:q[k] for k in ('token',) if k in q};u=urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode(stable),''))
        return m+':official:'+digest(p.path+'?'+urllib.parse.urlencode(stable)),'',u
    if m=='shlii' and p.path in ('/market','/instances/create') and q.get('package','').isdigit() and q.get('plan','').isdigit():
        stable={k:q[k] for k in ('package','plan','source') if k in q};stable.setdefault('source','market')
        u=urllib.parse.urlunsplit(('https',p.netloc,'/instances/create',urllib.parse.urlencode(stable),''))
        return m+':official:'+digest(json.dumps(stable,sort_keys=True)),'',u
    return None

def stock_value(v,merchant=None):
    v=' '.join(str(v or '').split())
    # BuyVM's public WHMCS listing publishes negative quantities for sold-out plans.
    if merchant=='buyvm' and re.fullmatch(r'-[1-9]\d*\s+available(?: in stock)?',v,re.I):return 'out'
    count=re.fullmatch(r'(\d+)\s+(?:available(?: in stock)?|in stock|可用|可訂購|可订购|disponible(?:s)?|tilgjengelig(?:e)?)',v,re.I)
    if count:return 'in' if int(count.group(1)) else 'out'
    if STOCK_OUT.fullmatch(v) or re.fullmatch(r'0\s+(?:in stock|可用|可訂購|可订购|available in stock)',v,re.I):return 'out'
    if STOCK_IN.fullmatch(v) or re.fullmatch(r'[1-9]\d*\s+(?:in stock|可用|可訂購|可订购|available in stock)',v,re.I):return 'in'
    return 'unknown'

def direct_time(headers,now,ttl):
    """Direct GET receipt is not a merchant event timestamp. Respect explicit cache age/date."""
    try:age=int(headers.get('Age','0'));ts=now-max(age,0)
    except (ValueError,TypeError):return None
    if headers.get('Date'):
        try:ts=min(ts,int(parsedate_to_datetime(headers['Date']).timestamp()))
        except (ValueError,TypeError,OverflowError):return None
    return ts if fresh(ts,now,ttl) else None

def heading(node,merchant=None):
    for child in node.walk():
        if child.tag in ('h2','h3','h4','h5','h6') or re.search(r'product-name|product-title|plan-name|plan-title',child.attrs.get('class','') or '',re.I) or re.fullmatch(r'product\d+-name',child.attrs.get('id','') or '',re.I):
            text=child.text()
            if 1<len(text)<180 and not ORDER_LABEL.fullmatch(text) and stock_value(text,merchant)=='unknown':return text
    return ''

def parse_catalog(html,base,merchant,hosts,allow_stock=True):
    tree=Tree(html);nodes=list(tree.root.walk());text=tree.root.text()[:6000]
    if CHALLENGE.search(text):raise ValueError('challenge or maintenance page')
    links={};groups=set();anchors={}
    for n in nodes:
        href=n.attrs.get('href') if n.tag=='a' else (n.attrs.get('data-href') or n.attrs.get('data-url')) if n.tag=='button' else n.attrs.get('action') if n.tag=='form' else ''
        if n.tag=='form' and REGISTRY.get(merchant,{}).get('adapter')=='whmcs':
            hidden={x.attrs.get('name'):x.attrs.get('value') for x in n.walk() if x.tag=='input' and x.attrs.get('type','').lower()=='hidden'}
            target=urllib.parse.urlsplit(urllib.parse.urljoin(base,href or ''))
            query=dict(urllib.parse.parse_qsl(target.query))
            # A form may publish an explicit PID even if its order link is absent.
            # Do not submit it, and do not infer PID from the ordinal DOM id.
            pid=hidden.get('pid','')
            if isinstance(pid,str) and pid.isdigit() and target.path.endswith('/cart.php') and (query.get('a') or hidden.get('a'))=='add' and not (query.get('pid') and query['pid']!=pid):
                href=urllib.parse.urlunsplit((target.scheme,target.netloc,target.path,urllib.parse.urlencode({'a':'add','pid':pid}),''))

        # Some stores expose a literal URL on a button instead of an anchor.
        # Parse only a quoted navigation target; never execute JavaScript.
        if not href and n.tag in ('a','button'):
            action=n.attrs.get('onclick') or ''
            hit=re.fullmatch(r"\s*(?:window\.)?location(?:\.href)?\s*=\s*(['\"])([^'\"]+)\1\s*;?\s*",action)
            if hit:href=hit.group(2)
        if not href:continue
        url=urllib.parse.urljoin(base,href);link=product_link(url,merchant,hosts)
        if link:anchors[n]=link
        g=category_url(url,n.text(),hosts) if not link else ''
        if g:groups.add(g)
    # Process only a product-specific card containing exactly one logical product.
    for n,link in anchors.items():
        key,pid,url=link;name=n.text() if not ORDER_LABEL.fullmatch(n.text()) else '';name=name if 1<len(name)<160 and stock_value(name)=='unknown' else ''
        card=None;parent=n if n.tag=='form' else n.parent
        for _ in range(9):
            if not parent or parent.tag in ('body','html',''):break
            children=list(parent.walk())
            ids={anchors[a][0] for a in children if a in anchors}
            if len(ids)>1:break
            if merchant=='dedione' and (len(parent.text())>3000 or len([x for x in children if x.tag in ('h2','h3','h4','h5','h6') and x.text() and stock_value(x.text())=='unknown'])>1):break
            h=heading(parent,merchant)
            if h:
                if card and h!=name:break
                # Do not stop at the title-only wrapper; quantity and resource
                # description often live in sibling containers of the same card.
                product_titles={x.text() for x in children if re.search(r'product-name|product-title|plan-name|plan-title',x.attrs.get('class','') or '',re.I) or re.fullmatch(r'product\d+-name',x.attrs.get('id','') or '',re.I)}
                if len(product_titles)>1:break
                card=parent;name=h
                if re.search(r'\b(?:CPU|vCPU|RAM|memory|storage|SSD|NVMe|HDD)\b|内存|硬盘',parent.text(),re.I) and len(parent.text())<3000 and merchant!='dedione':
                    if merchant not in ('buyvm','greencloud') or any(stock_value(x.text(),merchant)!='unknown' for x in children) or re.search(r'\s+\d+\s+(?:available|in stock)\s*$',h,re.I):break
            parent=parent.parent
        # DigitalVirt's public Tokyo storefront uses custom div titles rather
        # than h2/h3. Identify the card by its one exact PID, title and fields.
        # A visible CTA alone remains catalog evidence, never positive stock.
        if merchant=='digitalvirt' and pid:
            parent=n.parent
            for _ in range(8):
                if not parent or parent.tag in ('body','html',''):break
                text_card=parent.text()
                ids={anchors[a][0] for a in parent.walk() if a in anchors}
                if ids!={key} or len(text_card)>1800:break
                titles=set(re.findall(r'\b(?:JP-L\d+|Z\d+)-\d+C\d+G\b',text_card,re.I))
                if len(titles)==1 and all(x in text_card for x in ('内存','系统盘','流量包')):
                    name=next(iter(titles));card=parent;break
                parent=parent.parent
        title_stock='unknown'
        # WHMCS can render quantity inline with the product title rather than
        # as a separate label. Match the explicit numeric suffix only.
        hit=re.search(r'\s+(-?\d+\s+(?:available(?: in stock)?|in stock|可用|可訂購|可订购))\s*$',name,re.I)
        if hit:
            title_stock=stock_value(hit.group(1),merchant)
            if title_stock!='unknown':name=name[:hit.start()].strip()
        if not name:name='PID '+pid if pid else '商品 '+key.rsplit(':',1)[-1][:8]
        # Mixed promotion pages also advertise non-VPS products. Do not index these as VPS.
        if re.match(r'^(?:DEDICATED|SHARED|RESELLER|COLOCATION|DOMAIN|LICENSE|MINECRAFT)\s*(?:[-:–]|$)',name,re.I):continue
        st='unknown';price='';specs=''
        if card:
            lines=[c.text() for c in card.walk() if c.tag not in ('script','style') and len(c.text())<240]
            signals={stock_value(x,merchant) for x in lines if x.casefold()!='available'}
            signals.add(title_stock);signals.discard('unknown')
            # Exact stock labels only; generic order buttons and location availability are not signals.
            if allow_stock:
                can_order=any(enabled_order(a) and anchors.get(a,(None,))[0]==key for a in card.walk())
                st='out' if title_stock=='out' else card_stock(card,merchant,can_order)
                if st=='unknown' and title_stock=='in':st='in'
            prices=list(dict.fromkeys(PRICE.findall(card.text())))
            if len(prices)==1:price=prices[0]
            elif prices and len(set(prices))==1:price=prices[0]
            spec=[x.text() for x in card.walk() if x.tag=='li' and 0<len(x.text())<180]
            # Explicit spec lines in custom WHMCS themes use paragraphs/divs.
            # Select short leaf nodes, not aggregate page text.
            for x in card.walk():
                if x.tag not in ('p','div','span','td','dd') or any(isinstance(y,Node) for y in x.children):continue
                value=x.text()
                if 0<len(value)<180 and re.search(r'\b(?:vCPU|CPU|RAM|memory|storage|disk|NVMe|SSD|HDD|transfer|bandwidth|Gbps|Mbps)\b|内存|內存|硬盘|硬碟|月流量|带宽|帶寬|\d+\s*核',value,re.I):spec.append(value)
            if merchant=='digitalvirt':
                desc=card.text()
                for pat,label in ((r'核心\s*(\d+\s*核)','核心'),(r'内存\s*(\d+(?:\.\d+)?\s*(?:GB|MB|G|M))','内存'),(r'系统盘\s*(\d+(?:\.\d+)?\s*(?:GB|TB|G|T)\s*(?:NVMe|SSD|HDD)?)','系统盘'),(r'峰值\s*(\d+(?:\.\d+)?\s*(?:Gbps|Mbps))','峰值'),(r'流量包\s*(\d+(?:\.\d+)?\s*(?:GB|TB|G|T)\s*/\s*月)','流量包')):
                    matches=set(re.findall(pat,desc,re.I))
                    if len(matches)==1:spec.append(label+': '+next(iter(matches)))
            if merchant=='hostdare':
                # Actual HostDare theme places specs in a product description
                # with nested markup. Match the bounded card, not the whole page.
                desc=card.text()
                resource_patterns=(r'\d+\s+v?CPU\s+Cores?',r'\d+(?:\.\d+)?\s*(?:GB|TB)\s+(?:NVMe\s+)?(?:SSD|HDD)(?:\s+Storage)?',r'\d+(?:\.\d+)?\s*(?:GB|TB)\s+RAID[- ]?\d+\s*(?:HDD\s+)?Storage',r'\d+(?:\.\d+)?\s*(?:GB|MB)\s+RAM',r'\d+(?:\.\d+)?\s*(?:GB|TB)\s+Bandwidth\s*/\s*month',r'\d+(?:\.\d+)?\s*(?:Mbps|Gbps)(?:\s+[^ ]+\s+Network)?')
                for pat in resource_patterns:
                    spec.extend(m.group(0) for m in re.finditer(pat,desc,re.I))
            specs=' / '.join(dict.fromkeys(spec))[:1600]
            if not price:
                # LisaHost publishes amount and billing cycle in separate nodes.
                amount=re.search(r'(?<![\d.])(\d+(?:\.\d{1,2})?)\s*元',card.text())
                cycle=re.search(r'每月|每季|每半年|每年|月付|季付|半年付|年付',card.text())
                if amount and cycle:price='CNY '+amount.group(1)+' '+cycle.group(0)
        item={'id':key,'merchant':merchant,'pid':pid,'name':name,'region':'','price':price,'specs':specs,'traffic':'','url':url,'source':base,'kind':'unclassified','note':'Official public catalogue; no cross-location availability inferred.'}
        if merchant=='digitalvirt' and card:
            from catalog_display import explicit_spec_fields
            item['spec_structured']=explicit_spec_fields([x.split(': ',1) for x in spec if ': ' in x])
        if catalog_quality.non_vps(item):continue
        old=links.get(key)
        if old:
            if old[1]!=st:st='unknown'
            if old[0]['name']!=name and not old[0]['name'].startswith('PID '):item=old[0]
        links[key]=(item,st)
    # RackNerd's sold-out WHMCS products can have no actionable link.
    # A group-local product title plus an explicit quantity is a valid identity
    # only within the exact category, never a guessed PID or a cart index.
    if merchant=='racknerd':
        u=urllib.parse.urlsplit(base);q=dict(urllib.parse.parse_qsl(u.query));group=(q.get('rp') or u.path).rstrip('/')
        if re.fullmatch(r'/store/[a-z0-9_-]+',group,re.I) and VPS_GROUP.search(group) and not EXCLUDE_GROUP.search(group):
            known={re.sub(r'\s+',' ',x[0]['name']).strip().casefold() for x in links.values()}
            found={};ambiguous=set()
            for n in nodes:
                if not (n.tag in ('h2','h3','h4','h5','h6') or re.fullmatch(r'product\d+-name',n.attrs.get('id','') or '',re.I) or re.search(r'product-name|product-title',n.attrs.get('class','') or '',re.I)):continue
                hit=re.fullmatch(r'(.{3,160}?)\s+(\d+\s+(?:available(?: in stock)?|in stock|可用|disponibles?|tilgjengelige?))',n.text(),re.I)
                if not hit:continue
                name=hit.group(1).strip();norm=name.casefold()
                if norm in known or not re.search(r'\b(?:VPS|KVM|Ryzen)\b',name,re.I) or EXCLUDE_GROUP.search(name):continue
                card=n.parent
                for _ in range(6):
                    if not card or card.tag in ('body','html',''):break
                    desc=' / '.join(x.text() for x in card.walk() if x.text() and not any(isinstance(c,Node) for c in x.children))
                    from catalog_display import specs_for
                    spec=specs_for(name,desc,'')
                    if all(spec[k] is not None for k in ('cpu','ram_mb','disk_gb')) and len(desc)<2500:
                        key='racknerd:group:'+digest(group.casefold()+'|'+norm)
                        if key in found and found[key][0]['specs']!=desc:ambiguous.add(key)
                        found[key]=({'id':key,'merchant':merchant,'pid':'','name':name,'region':'','price':'','specs':desc,'traffic':'','url':base,'source':base,'kind':'special' if 'special' in group or 'black-friday' in group else 'regular','category':group,'note':'Exact official category and product title; no PID inferred.'},stock_value(hit.group(2)))
                        break
                    card=card.parent
            for key,item in found.items():
                if key not in ambiguous:links.setdefault(key,item if allow_stock else (item[0],'unknown'))
    return list(links.values()),sorted(groups)

def table_cells(table):
    return [[x.text() for x in tr.children if isinstance(x,Node) and x.tag in ('td','th')] for tr in table.walk() if tr.tag=='tr']

def evoxt_rows(html,base):
    """The official pricing table publishes three series, not live availability."""
    tree=Tree(html)
    if CHALLENGE.search(tree.root.text()[:6000]):raise ValueError('challenge')
    section='';result=[];seen=set()
    # The official pricing page explicitly states that all regions have a
    # 1 Gigabit port. Apply this only when the statement is actually present.
    port=1000 if re.search(r'All regions are on a 1 Gigabit port',tree.root.text(),re.I) else None
    tiers={'standard':'Standard','premium network':'Premium Network','premium plus network':'Premium Plus Network'}
    for n in tree.root.walk():
        if n.tag in ('h2','h3','h4'):
            title=n.text().strip().casefold()
            if title in tiers:section=tiers[title]
        if n.tag!='table' or not section:continue
        rows=table_cells(n)
        if not rows or len(rows[0])<6:continue
        header=[x.casefold() for x in rows[0]]
        if header[:4]!=['plan','cpu','ram','storage'] or 'transfer' not in header[4] or 'price' not in header:continue
        pi=header.index('price')
        for row in rows[1:]:
            if len(row)<=pi or not re.fullmatch(r'(?:EV)?VM-\d+(?:\.\d+)?',row[0],re.I) or not PRICE.search(row[pi]):continue
            name=section+' '+row[0];key='evoxt:official:'+digest(section+'|'+row[0].upper())
            if key in seen:raise ValueError('duplicate EVOXT plan/tier')
            seen.add(key)
            item=dict(id=key,merchant='evoxt',pid='',name=name,region='',price=row[pi],
                      specs=' / '.join([row[1],row[2]+' RAM',row[3]+' storage']),traffic=row[4]+' / month',
                      route='',kind='regular',source=base,url=base,note='Official pricing only; region-specific capacity is not published here.')
            if port:item['spec_structured']={'port_mbps':port}
            result.append((item,'unknown'))
    return result

def nosla_rows(html,base,hosts):
    """Read Blesta package groups; exact package IDs where present, otherwise
    a unique product name scoped to its published group. Never submit forms."""
    tree=Tree(html);nodes=list(tree.root.walk())
    if CHALLENGE.search(tree.root.text()[:6000]):raise ValueError('challenge')
    u=urllib.parse.urlsplit(base);q=dict(urllib.parse.parse_qsl(u.query));groups=set()
    for n in nodes:
        if n.tag!='a' or not n.attrs.get('href'):continue
        url=urllib.parse.urljoin(base,n.attrs['href']);v=urllib.parse.urlsplit(url);pq=dict(urllib.parse.parse_qsl(v.query))
        if allowed_url(url,hosts) and re.fullmatch(r'/order/main/(?:packages|index)/[A-Za-z0-9_-]+/?',v.path) and not pq.get('package_id') and not pq.get('pricing_id'):
            if not pq.get('group_id') or pq['group_id'].isdigit():
                groups.add(urllib.parse.urlunsplit(('https',v.netloc,v.path,urllib.parse.urlencode({'group_id':pq['group_id']}) if pq.get('group_id') else '','')))
    if not re.fullmatch(r'/order/main/packages/[A-Za-z0-9_-]+/?',u.path) or not q.get('group_id','').isdigit():return [],sorted(groups)
    rows={};conflicts=set()
    for n in nodes:
        if n.tag not in ('h2','h3','h4','h5'):continue
        name=n.text().strip()
        if not name or len(name)>160:continue
        card=n.parent;selected=None
        for _ in range(7):
            if not card or card.tag in ('body','html',''):break
            headings=[x for x in card.walk() if x.tag==n.tag and x.text()]
            if len(headings)>1:break
            tables=[x for x in card.walk() if x.tag=='table']
            fields=[]
            for table in tables:
                for r in table_cells(table):
                    if len(r)==2 and r[0] in ('处理器','處理器','CPU','内存','內存','硬盘','硬碟','带宽','頻寬','流量','位置','地区','地區'):fields.append(r)
            keys={r[0] for r in fields}
            if keys.intersection(('处理器','處理器','CPU')) and keys.intersection(('内存','內存')) and keys.intersection(('硬盘','硬碟')):
                selected=(card,fields);break
            card=card.parent
        if not selected:continue
        card,fields=selected
        # A package's stock marker may be below the hardware-table wrapper.
        # Only expand while the same single hardware table and package heading
        # remain in scope; a neighbouring package's stock must never leak.
        resource_tables={x for x in card.walk() if x.tag=='table'}
        for _ in range(3):
            parent=card.parent
            if not parent or parent.tag in ('body','html','') or len(parent.text())>6500:break
            descendants=list(parent.walk())
            headings=[x for x in descendants if x.tag==n.tag and x.text()]
            if headings!=[n] or {x for x in descendants if x.tag=='table'}!=resource_tables:break
            card=parent
        package_ids=set()
        for x in card.walk():
            a=x.attrs
            if str(a.get('data-package-id') or '').isdigit():package_ids.add(a['data-package-id'])
            if x.tag=='input' and a.get('name')=='package_id' and str(a.get('value') or '').isdigit():package_ids.add(a['value'])
            if x.tag=='a' and a.get('href'):
                link=product_link(urllib.parse.urljoin(base,a['href']),'nosla',hosts)
                if link:package_ids.add(link[0].rsplit(':',1)[-1])
        if len(package_ids)>1:continue
        pkg=next(iter(package_ids),'')
        # A source-local name is scoped to this exact group and never merged
        # with another group or an archive. Only one unique name may exist.
        key='nosla:package:'+pkg if pkg else 'nosla:official:'+digest(u.path.rstrip('/')+'|'+q['group_id']+'|'+name)
        if key in rows:conflicts.add(key);continue
        st=card_stock(card,'nosla',any(enabled_order(x) for x in card.walk()))
        from catalog_display import explicit_spec_fields
        vals=dict(fields)
        typed=explicit_spec_fields(fields)
        specs=' / '.join(k+': '+v for k,v in fields if k not in ('位置','地区','地區','流量','带宽','頻寬'))
        traffic=' / '.join(k+': '+v for k,v in fields if k in ('流量','带宽','頻寬'))
        url=urllib.parse.urlunsplit(('https',u.netloc,u.path,urllib.parse.urlencode({'group_id':q['group_id'],**({'package_id':pkg} if pkg else {})}),''))
        # Billing option prices are not a single canonical price when several cycles exist.
        item=dict(id=key,merchant='nosla',pid='',name=name,region=vals.get('位置') or vals.get('地区') or vals.get('地區') or '',price='',specs=specs,traffic=traffic,spec_structured=typed,kind='unclassified',source=base,url=url,note='Official Blesta package group; explicit package-level stock signal only.')
        rows[key]=(item,st)
    return [v for k,v in rows.items() if k not in conflicts],sorted(groups)

def matrix_rows(html,base):
    tree=Tree(html);result=[];section=''
    if CHALLENGE.search(tree.root.text()[:6000]):raise ValueError('challenge')
    for n in tree.root.walk():
        if n.tag in ('h2','h3'):section=n.text()
        if n.tag!='table':continue
        rows=[[x.text() for x in tr.children if isinstance(x,Node) and x.tag in ('td','th')] for tr in n.walk() if tr.tag=='tr']
        if not rows or len(rows[0])!=6 or rows[0][0]!='套餐' or rows[0][-1]!='库存' or not section:continue
        for row in rows[1:]:
            if len(row)!=6 or not row[0] or not PRICE.search(row[4]):continue
            key='matrixidc:official:'+digest(section+'|'+row[0]);item=dict(id=key,merchant='matrixidc',pid='',name=row[0],region=section,price=row[4],specs=' / '.join(row[1:3]),traffic=row[3],kind='unclassified',source=base,url=base,note='Exact row of official comparison table; identity scoped to section and label, not merged by name.')
            result.append((item,stock_value(row[5])))
    if len({x[0]['id'] for x in result})!=len(result):raise ValueError('ambiguous MatrixIDC rows')
    return result


def official_metadata_rows(html,base,merchant,hosts):
    from catalog_display import product_specs,structured_spec
    tree=Tree(html)
    found={};conflicts=set()
    fields=('cpu','ram_mb','disk_gb','bandwidth_mbps','traffic_gb')
    for a in tree.root.walk():
        if a.tag!='a' or not a.attrs.get('href'):continue
        url=urllib.parse.urljoin(base,a.attrs['href'])
        if not allowed_url(url,hosts):continue
        if merchant=='vps':
            u=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(u.query))
            if u.hostname!='vps.hosting' or u.path not in ('/','/index.php') or q.get('action')!='add' or q.get('cmd')!='cart' or not q.get('id','').isdigit():continue
            key='vps:'+q['id']
            raw=a.text()
            if len(raw)>800 or not all(re.search(x,raw,re.I) for x in (r'\bCPU cores?\b',r'\bmemory\b',r'\btransfer\b',r'\bport\b')):continue
            s=product_specs({'specs':raw})
        elif merchant=='spartanhost':
            link=product_link(url,merchant,hosts)
            if not link:continue
            key=link[0];s=None;node=a.parent
            for _ in range(7):
                if not node or node.tag in ('body','html',''):break
                raw=node.text()
                if len(raw)>1800:break
                if all(re.search(x,raw,re.I) for x in (r'\b(?:RAM|Memory)\b',r'\b(?:Disk|HDD|SSD|NVMe)\b',r'\bTransfer\b',r'\bvCores?\b')):
                    candidate=product_specs({'specs':raw})
                    if all(candidate.get(k) is not None for k in fields):
                        s=candidate;break
                node=node.parent
            if s is None:continue
        else:continue
        if any(s.get(k) is None for k in fields):continue
        spec=structured_spec(dict(cpu=s['cpu'],ram_mb=s['ram_mb'],disk_gb=s['disk_gb'],port_mbps=s['bandwidth_mbps'],traffic_gb=s['traffic_gb']))
        if key in found and found[key]!=spec:conflicts.add(key)
        found[key]=spec
    return {key:spec for key,spec in found.items() if key not in conflicts}

def apply_official_metadata(c,merchant,rows,source,now):
    from catalog_display import product_specs,structured_spec,specs_for
    count=0
    for key,fields in rows.items():
        old=c.execute('SELECT payload FROM products WHERE id=?',(key,)).fetchone()
        if not old:continue
        p=json.loads(old[0])
        if p.get('merchant')!=merchant or p.get('kind')=='historical' or ':archive:' in key:continue
        typed=structured_spec(p.get('spec_structured'))
        raw=specs_for(str(p.get('name') or ''),str(p.get('specs') or ''),str(p.get('traffic') or ''))
        known=product_specs(p,include_reference=False)
        if known.get('traffic_unlimited') or raw.get('traffic_unlimited'):continue
        if any(typed.get(k) not in (None,'',v) or raw.get('bandwidth_mbps' if k=='port_mbps' else k) not in (None,'',v) or known.get('bandwidth_mbps' if k=='port_mbps' else k) not in (None,'',v) for k,v in fields.items()):continue
        updates={k:v for k,v in fields.items() if known.get('bandwidth_mbps' if k=='port_mbps' else k) in (None,'') and typed.get(k) in (None,'')}
        if not updates:continue
        p['spec_structured']={**(p.get('spec_structured') or {}),**updates}
        meta=dict(p.get('spec_metadata') or {})
        meta.update({k:{'source':source,'checked_at':now} for k in updates})
        p['spec_metadata']=meta
        c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(p,ensure_ascii=False),key));count+=1
    return count

def bwh_catalog_metadata(raw):
    from catalog_display import structured_spec
    if not isinstance(raw,dict) or raw.get('schema_version')!=1 or not isinstance(raw.get('offers'),list):raise ValueError('unrecognized BWH catalog schema')
    offers=raw['offers']
    if not offers or len(offers)>10000:raise ValueError('invalid BWH offer count')
    groups=defaultdict(list)
    for row in offers:
        if not isinstance(row,dict) or type(row.get('product_id')) is not int or row['product_id']<=0 or not isinstance(row.get('specifications'),dict):raise ValueError('invalid BWH offer identity')
        s=row['specifications'];link=product_link(row.get('cart_url',''),'bwh',hosts_for('bwh'))
        if not link or link[1]!=str(row['product_id']):raise ValueError('BWH cart PID disagreement')
        spec=structured_spec({'cpu':s.get('vcpu_count'),'ram_mb':s.get('ram_mb'),'disk_gb':s.get('storage_gb'),'port_mbps':s.get('port_speed_mbps'),'traffic_gb':s.get('transfer_gb_per_month')})
        if len(spec)==5:groups[link[0]].append(spec)
    # Identical hardware across every observed offer for a product, never
    # combine region-specific or term-specific inventory into a global claim.
    return {key:rows[0] for key,rows in groups.items() if all(x==rows[0] for x in rows)}

class OfficialStore(Adapter):
    """One independent worker per merchant. Catalogue and live coverage reported separately."""
    def __init__(self,e,merchant):
        super().__init__(e,'official',env_int('DISCOVERY_INTERVAL',300,180));self.merchant=merchant;self.entry=REGISTRY[merchant];self.hosts=hosts_for(merchant);self.gap=env_int('DISCOVERY_GAP',10,6);self.limit=max(env_int('DISCOVERY_MAX_PAGES',12,1),24 if merchant in ('lisahost','racknerd','rfchost','lightlayer','nosla') else 12);self.health_name='official.'+merchant
        self.category_queue=deque();self.category_seen=set();self.last_valid=0
        if merchant in AGGREGATE_METADATA_ONLY:self.interval=max(self.interval,3600);self.limit=max(self.limit,len(self.entry['pages']))
    def loop(self):
        delay=self.interval
        while not self.e.stop.is_set():
            started=time.monotonic()
            try:
                detail=self.snapshot();self.e.health(self.health_name,'ok' if self.last_valid else 'standby',detail);delay=self.interval
                self.e.stop.wait(max(0,delay-(time.monotonic()-started)))
            except Exception as ex:
                self.e.health(self.health_name,'error',fetch_error_detail(ex));delay=max(self.interval,min(delay*2,3600),getattr(ex,'retry',0))
                self.e.stop.wait(delay)
    def snapshot(self):
        if self.merchant in AGGREGATE_STOCK_ONLY and self.merchant not in AGGREGATE_METADATA_ONLY:
            self.last_valid=0
            return '库存由 StockPing / KunAI 提供，不重复直连'
        if self.merchant=='bwh':
            url='https://bandwagonhost.com/order/catalog.json'
            code,headers,body,final=self.e.merchant_get('bwh',url,{'Accept':'application/json','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
            if code!=200 or not allowed_url(final,self.hosts):raise ValueError('BWH catalog unavailable')
            rows=bwh_catalog_metadata(json.loads(body))
            if not rows:raise ValueError('BWH catalog has no unambiguous hardware')
            with self.e.core.db(write=True) as c:
                changed=apply_official_metadata(c,'bwh',rows,url,int(time.time()))
            self.last_valid=0
            return f'{len(rows)} 个官方目录 PID；{changed} 个配置补全；限量库存仍由精确商品页监控'
        seeds=list(self.entry['pages']);pages=deque(seeds)
        # Rotate discovered categories over sweeps instead of scanning hundreds of URLs at once.
        for _ in range(min(len(self.category_queue),max(0,self.limit-len(seeds)))):
            p=self.category_queue.popleft();pages.append(p);self.category_queue.append(p)
        seen=set();total=0;valid=0;errors=[];last_error=None;last_request=False;success=0
        observed_keys=set()
        pending_unknown={};denied_hosts=set()
        while pages and len(seen)<self.limit and not self.e.stop.is_set():
            url=pages.popleft()
            if url in seen or not allowed_url(url,self.hosts) or urllib.parse.urlsplit(url).hostname in denied_hosts:continue
            seen.add(url)
            if last_request and self.e.stop.wait(self.gap):break
            last_request=True
            try:
                code,headers,body,final=self.e.merchant_get(self.merchant,url,{'Accept':'text/html','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
                if code!=200 or not allowed_url(final,self.hosts):raise ValueError('unexpected response or redirect')
                if headers.get('Content-Type') and 'html' not in headers['Content-Type'].lower():raise ValueError('not HTML')
                html=body.decode('utf-8',errors='replace')
                if self.merchant=='vps' or (self.merchant=='spartanhost' and urllib.parse.urlsplit(final).hostname in ('spartanhost.org','www.spartanhost.org')):
                    metadata=official_metadata_rows(html,final,self.merchant,self.hosts)
                    with self.e.core.db(write=True) as c:
                        apply_official_metadata(c,self.merchant,metadata,final,int(time.time()))
                    total+=len(metadata);success+=1;continue
                if self.entry['adapter']=='table':rows=matrix_rows(html,final);groups=[]
                elif self.merchant=='evoxt':rows=evoxt_rows(html,final);groups=[]
                elif self.merchant=='nosla':rows,groups=nosla_rows(html,final,self.hosts)
                else:rows,groups=parse_catalog(html,final,self.merchant,self.hosts,allow_stock=self.entry['adapter'] in ('whmcs','links'))
                for g in groups:
                    if g not in self.category_seen and len(self.category_seen)<500:
                        self.category_seen.add(g);self.category_queue.append(g)
                        if g not in seen:pages.append(g)
                now=int(time.time());ttl=max(self.e.ttl,self.interval*2);ts=direct_time(headers,now,ttl)
                with self.e.core.db(write=True) as c:
                    for item,state in rows:
                        total+=1
                        # A stale or absent stock signal only updates the catalogue. It never alerts.
                        if state=='unknown' or ts is None:
                            self.e.ingest(c,'catalog',item,item['id'],'unknown',None,now,notify=False,record_quote=True)
                            if ts is not None and (self.entry['adapter'] in ('whmcs','table') or self.merchant in ('nosla','lightlayer')):
                                key=item['id']
                                if key not in pending_unknown or ts>=pending_unknown[key][1]:
                                    pending_unknown[key]=(item,ts)
                        else:
                            valid+=1
                            self.e.ingest(c,self.name,item,item['id'],state,ts,now,ttl=ttl,record_quote=True)
                            observed_keys.add(item['id'])
                success+=1
            except Exception as ex:
                errors.append(f'{type(ex).__name__}: {ex}');last_error=ex
                if str(ex)=='HTTP 403':denied_hosts.add(urllib.parse.urlsplit(url).hostname)
                if getattr(ex,'retry',0):raise
        if not success:
            if last_error is not None:raise last_error
            raise ValueError('no successful official pages')
        if not total:raise ValueError(f'{success} pages read, no stable product identity recognized; needs API or sample')
        # A generic listing can repeat a product without its stock label.
        # Keep the product-specific observation from the same sweep.
        missing=pending_unknown.keys()-observed_keys
        if missing and not self.e.stop.is_set():
            now=int(time.time())
            with self.e.core.db(write=True) as c:
                for key in sorted(missing):
                    item,ts=pending_unknown[key]
                    self.e.ingest(c,self.name,item,key,'unknown',ts,now,ttl=ttl,notify=False)
        self.last_valid=valid
        return f'{success}/{len(seen)} 页，{total} 条商品记录，{valid} 条明确库存观测；{len(errors)} 页失败'

def ovh_plan_specs(plan,products,region,remote_storage=False):
    from catalog_display import structured_spec
    product=products.get(plan.get('product'))
    if not isinstance(product,dict):return {}
    blobs=product.get('blobs') or {};technical=blobs.get('technical') or {}
    cpu=technical.get('cpu') or {};memory=technical.get('memory') or {}
    storage=technical.get('storage') or {};bandwidth=technical.get('bandwidth') or {}
    ram=memory.get('size');disks=storage.get('disks');disk=disks[0] if isinstance(disks,list) and len(disks)==1 and isinstance(disks[0],dict) else {}
    # APAC has explicit quotas depending on location/model; global plan-level
    # unlimited metadata is not sufficient for an APAC combination.
    loc=str(region).lower()
    apac=bool(re.search(r'(?:^|[-_])(?:asia|apac|ap|sg|sgp|sin|syd|au|mum|ynm|in)(?:[-_]|$)|singapore|sydney|mumbai',loc))
    disk_type='NVMe' if str(disk.get('interface')).casefold()=='nvme' else disk.get('technology')
    if remote_storage:disk_type=''
    return structured_spec({'cpu':cpu.get('cores'),'ram_mb':ram*1024 if type(ram) in (int,float) else None,'disk_gb':disk.get('capacity'),'disk_type':disk_type,'port_mbps':bandwidth.get('level'),'traffic_unlimited':bandwidth.get('unlimited') is True and not apac})

class OVH(Adapter):
    """Documented unauthenticated OVHcloud catalog and aggregate datacenter rule API."""
    BASE='https://api.eu.ovhcloud.com/v1'
    DOC='https://developers.us.ovhcloud.com/reference/bare-metal-cloud/vps/catalog/'
    def __init__(self,e):
        super().__init__(e,'ovh',env_int('OVH_INTERVAL',300,120));self.subsidiary='FR';self.base=self.BASE
    def snapshot(self):
        _,headers,catalog=self.e.client.json(self.base+'/order/catalog/public/vps?ovhSubsidiary='+self.subsidiary)
        if not isinstance(catalog,dict) or not isinstance(catalog.get('plans'),list):raise ValueError('invalid OVH catalog')
        plans={p['planCode']:p for p in catalog['plans'] if isinstance(p,dict) and isinstance(p.get('planCode'),str) and re.fullmatch(r'vps-\d{4}-model\d+(?:\.LZ)?',p['planCode'])}
        if not plans or len(plans)>100:raise ValueError('unexpected OVH VPS plan count')
        products={p['name']:p for p in catalog.get('products',[]) if isinstance(p,dict) and isinstance(p.get('name'),str)}
        now=int(time.time());requested=now;ttl=max(self.e.ttl,self.interval*2);count=0;total=0;all_seen=set()
        for i in range(0,len(plans),20):
            if i and self.e.stop.wait(2):break
            codes=list(plans)[i:i+20];q=urllib.parse.urlencode({'ovhSubsidiary':self.subsidiary,'planCodes':','.join(codes)})
            _,h,raw=self.e.client.json(self.base+'/vps/order/rule/datacenter/aggregated?'+q)
            if not isinstance(raw,dict) or not isinstance(raw.get('models'),list):raise ValueError('invalid OVH datacenter response')
            now=int(time.time());ts=direct_time(h,now,ttl);items=[];seen=set()
            for model in raw['models']:
                if not isinstance(model,dict) or model.get('planCode') not in codes or not isinstance(model.get('datacenters'),list):raise ValueError('unexpected OVH model schema')
                code=model['planCode'];plan=plans[code];name=plan.get('invoiceName') or code
                for dc in model['datacenters']:
                    if not isinstance(dc,dict):raise ValueError('bad datacenter')
                    region=dc.get('datacenter');dc_code=dc.get('code') or region
                    if not isinstance(region,str) or not isinstance(dc_code,str) or not region:continue
                    for osname in ('linux','windows'):
                        status=dc.get(osname+'Status');st={'available':'in','unavailable':'out','outOfStock':'out','out-of-stock':'out','soldOut':'out','out_of_stock':'out','sold_out':'out'}.get(status,'unknown')
                        # Include remote storage variant; never merge Linux, Windows or regions.
                        uid='|'.join((self.subsidiary,code,dc_code,region,osname,str(dc.get('remoteStorage',''))));key='ovh:official:'+digest(uid)
                        if key in seen:raise ValueError('duplicate OVH plan/location/OS variant')
                        seen.add(key);item=dict(id=key,merchant='ovh',name=f'{name} · {osname.title()}',pid='',region=region,price='',specs=code,traffic='',spec_structured=ovh_plan_specs(plan,products,region,dc.get('remoteStorage') is True),kind='regular',source=self.DOC,url='https://www.ovhcloud.com/en/vps/',note='OVH France subsidiary; stock is OS/location-specific; no price inferred.')
                        items.append((item,uid,st))
            with self.e.core.db(write=True) as c:
                for item,uid,st in items:
                    total+=1;count+=int(st!='unknown' and ts is not None)
                    self.e.ingest(c,self.name,item,uid,st if ts is not None else 'unknown',ts,now,ttl=ttl,record_quote=True)
                    all_seen.add(self.e.identity(c,self.name,item,uid))
        if not self.e.stop.is_set():
            with self.e.core.db(write=True) as c:self.e.reconcile_snapshot(c,self.name,all_seen,requested)
        if not count:raise ValueError(f'{total} OVH variants imported, no recognized fresh stock')
        return f'{count}/{total} 型号 × 机房 × 系统组合具备有效库存（法国站）'

def detail_state(html,url,merchant,expected_key,hosts,requested_url=None,expected_name=None):
    if not allowed_url(url,hosts):return 'unknown'
    link=product_link(url,merchant,hosts)
    original=product_link(requested_url,merchant,hosts) if requested_url else None
    if original and original[0]==expected_key and original[1] and (REGISTRY.get(merchant,{}).get('adapter')=='whmcs' or merchant=='digitalvirt') and urllib.parse.urlsplit(requested_url).path.endswith('/cart.php'):
        from inventory import whmcs_state
        return whmcs_state(html,url,original[1],hosts,requested_url,expected_name)
    # DediOne's public product slug can redirect to a WHMCS configuration
    # page. Require the exact requested identity, same host, configuration
    # action, unique full product heading and explicit configuration UI.
    if merchant=='dedione' and original and original[0]==expected_key and expected_name and not expected_name.startswith(('PID ','商品 ')):
        u=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(u.query));start=urllib.parse.urlsplit(requested_url)
        if u.hostname==start.hostname and u.path.endswith('/cart.php') and q.get('a')=='confproduct':
            root=Tree(html);text=root.root.text()
            if CHALLENGE.search(text[:6000]):return 'unknown'
            from inventory import PageParser
            p=PageParser();p.feed(html)
            headings=[n.text() for n in root.root.walk() if n.tag in ('h1','h2','h3','h4','h5','h6')]
            expected=' '.join(expected_name.split()).casefold()
            exact=[v for v in headings if v.casefold()==expected or v.casefold().endswith(' - '+expected)]
            if len(exact)==1:
                if re.search(r'(?i)(?:this product|the product you (?:selected|have selected)).{0,140}(?:out of stock|sold out)|该产品已售罄|此产品已售罄',text):return 'out'
                if any(v.casefold()=='configure server' for v in headings) and any(v.casefold()=='configuration summary' for v in headings) and any(re.search(r'configureproduct|confproduct',str(a.get('id',''))+' '+str(a.get('action','')),re.I) for a in p.forms):
                    return 'in'
    if not link or link[0]!=expected_key:return 'unknown'
    root=Tree(html).root
    text=root.text()
    if CHALLENGE.search(text[:6000]):return 'unknown'
    if REGISTRY.get(merchant,{}).get('adapter')=='whmcs' and merchant!='digitalvirt':
        if link[1]:
            from inventory import whmcs_state
            return whmcs_state(html,url,link[1],hosts)
        # Exact slug identity was checked above. A product-specific sold-out
        # message is sufficient; absence of it never implies stock.
        if re.search(r'\bwe are currently out of stock on this (?:plan|item|product)\b',text,re.I):return 'out'
        if re.search(r'\b(?:the (?:plan|product) you (?:selected|have selected)|this (?:product|plan)) (?:is|has been) (?:currently |temporarily )?(?:out of stock|sold out)\b|该产品已售罄|此产品已售罄',text,re.I):return 'out'
        rows,_=parse_catalog(html,url,merchant,hosts,allow_stock=True)
        return next((st for p,st in rows if p['id']==expected_key),'unknown')
    if merchant=='lightlayer':
        # Explicit SKU-specific message only. A cart form or marketing CTA
        # alone is not proof of stock for HostBill.
        if re.search(r'(?:this (?:product|package)|selected (?:product|package)) (?:is )?(?:currently )?(?:out of stock|sold out)|此产品已售罄|该产品已售罄',text,re.I):return 'out'
        return 'unknown'
    if merchant=='cloudcone':
        out=bool(re.search(r'\bthis plan is out of stock\b',text,re.I))
        count=re.findall(r'\b(?:only\s+)?(\d+)\s+available in stock\b',text,re.I)
        sig=set(['out'] if out else [])|{('in' if int(n)>0 else 'out') for n in count}
        return next(iter(sig)) if len(sig)==1 else 'unknown'
    if merchant=='digitalvirt':
        # Official product page has a product-specific sold-out message. Configuration pages
        # redirect to a cart index and cannot be attributed to the slug without further evidence.
        if re.search(r'目前该项目已暂时售罄|该产品已售罄|此产品已售罄|this product is (?:currently )?out of stock',text,re.I):return 'out'
    if merchant=='shlii':
        # Package-level sold-out message is meaningful for a specific linked package.
        if re.search(r'the linked package is sold out|所选套餐已售罄|链接的套餐已售罄',text,re.I):return 'out'
    return 'unknown'

class ProductDetails(Adapter):
    """Read public product configuration pages for providers with documented explicit messages."""
    def __init__(self,e,merchant):
        super().__init__(e,'detail',env_int('DETAIL_INTERVAL',180,120));self.merchant=merchant;self.hosts=hosts_for(merchant);self.health_name='details.'+merchant;self.gap=env_int('DISCOVERY_GAP',10,6);self.index=0;self.last_valid=0;self.last_attempt={};self.backlog=False;self.waiting_since={}
    def loop(self):
        delay=self.interval
        while not self.e.stop.is_set():
            started=time.monotonic()
            try:
                detail=self.snapshot();self.e.health(self.health_name,'ok' if self.last_valid else 'standby',detail);delay=self.interval
                # Observe expiring upstream signals before they disappear; keep
                # checking due queues while preserving the shared HTTP gate.
                target=self.gap if self.backlog else min(20,self.interval)
                self.e.stop.wait(max(self.gap,target-(time.monotonic()-started)))
            except Exception as ex:
                self.e.health(self.health_name,'error',fetch_error_detail(ex))
                # The per-product retry window prevents repeated bad pages
                # monopolizing the queue; explicit HTTP cooldown still wins.
                delay=max(min(30,self.interval),getattr(ex,'retry',0))
                self.e.stop.wait(delay)
    def snapshot(self):
        if self.merchant in AGGREGATE_STOCK_ONLY:
            self.last_valid=0
            return '库存由 StockPing / KunAI 提供，不重复直连'
        by_link=defaultdict(list)
        for r in self.e.products(merchant=self.merchant):
            if r['merchant']!=self.merchant or not r.get('url') or r.get('kind')=='historical':continue
            link=product_link(r['url'],self.merchant,self.hosts)
            if not link:continue
            pid=str(r.get('pid') or '')
            # A source-local slug is an exact public product identity. If the
            # catalogue already knows its numeric PID, keep that local ID.
            if link[0]==r['id'] or (not link[1] and pid.isdigit() and r['id']==self.merchant+':'+pid):
                by_link[link[0]].append((r,link[2],link[0]))
        candidates=[items[0] for items in by_link.values() if len(items)==1]
        conflicts=sum(len(items)>1 for items in by_link.values())
        self.backlog=False
        if not candidates:
            self.last_valid=0
            return f'等待唯一官方商品地址；{conflicts} 个身份冲突'
        with self.e.core.db() as c:watched={r[0] for r in c.execute('SELECT DISTINCT product FROM subs')}
        indexed={x[0]['id']:x for x in candidates}
        mono=time.monotonic()
        order=stock_refresh_schedule([x[0] for x in candidates],int(time.time()),mono,self.last_attempt,self.interval,self.gap,max(self.e.ttl,self.interval*2),watched,self.waiting_since)
        n=env_int('DETAIL_MAX_PRODUCTS',12,1)
        selected=[indexed[k] for k in order[:n]]
        self.backlog=len(order)>n
        if not selected:
            self.last_valid=sum(x[0]['status'] in ('in','out') for x in candidates)
            return f'{len(candidates)} 个商品详情等待下次到期补测；{conflicts} 个身份冲突'
        valid=0;attempted=0;errors=[]
        for r,url,expected_key in selected:
            if attempted and self.e.stop.wait(self.gap):break
            if not self.e.claim_stock_check(r['id'],mono):continue
            attempted+=1;self.last_attempt[r['id']]=time.monotonic()
            try:
                code,h,body,final=self.e.merchant_get(self.merchant,url,{'Accept':'text/html','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
                st=detail_state(body.decode('utf-8',errors='replace'),final,self.merchant,expected_key,self.hosts,url,r.get('name')) if code==200 else 'unknown'
                now=int(time.time());ttl=max(self.e.ttl,self.interval*2);ts=direct_time(h,now,ttl)
                with self.e.core.db(write=True) as c:
                    reason='expired_http_response' if ts is None else 'no_explicit_stock_signal'
                    if st=='unknown' and ts is not None:
                        match=product_link(final,self.merchant,self.hosts)
                        if not match or match[0]!=expected_key:reason='redirect_or_identity_unconfirmed'
                    if st=='unknown' or ts is None:
                        # Inconclusive HTTP reads are not explicit stock changes. Keep
                        # the previous observation only until its original expiry.
                        self.e.check_product(c,r['id'],self.name,reason,now,ts)
                    else:
                        self.e.ingest(c,self.name,r,r['id'],st,ts,now,ttl=ttl)
                valid+=int(st!='unknown' and ts is not None)
            except Exception as ex:
                errors.append(ex)
                match=re.fullmatch(r'HTTP (\d{3})',str(ex))
                reason='http_'+match.group(1) if match else 'transport_'+('timeout' if isinstance(ex,TimeoutError) else 'error')
                if not getattr(ex,'deferred',False):
                    with self.e.core.db(write=True) as c:self.e.check_product(c,r['id'],self.name,reason,int(time.time()))
                if getattr(ex,'retry',0):raise
            finally:
                self.e.release_stock_check(r['id'])
        self.last_valid=valid
        if not attempted:return '商品已由其他直连队列检查，等待重新评估'
        if not valid:
            if errors and len(errors)==attempted:raise errors[-1]
            return f'{attempted-len(errors)}/{attempted} 页已读取，但未提供明确库存；{len(errors)} 页请求失败；库存仍待确认'
        return f'{valid}/{attempted} 商品详情有明确库存；{len(candidates)} 个候选；{conflicts} 个身份冲突；{len(errors)} 页异常'


def get_field(obj,path):
    if not isinstance(path,str) or not path or len(path)>160:return None
    for k in path.split('.'):
        if not isinstance(obj,dict):return None
        obj=obj.get(k)
    return obj

class CustomJSON(Adapter):
    """Opt-in mapping for a documented public JSON catalogue; never use unreviewed guessed fields."""
    def __init__(self,e,cfg):
        self.cfg=cfg;self.merchant=cfg.get('merchant','');self.url=cfg.get('url','');self.hosts=hosts_for(self.merchant)
        if not self.hosts or not allowed_url(self.url,self.hosts):raise ValueError('custom JSON needs a registered merchant and allowlisted HTTPS URL')
        self.rule_id=cfg.get('id','')
        if not re.fullmatch(r'[a-z0-9_-]{1,32}',self.rule_id):raise ValueError('custom JSON rule id invalid')
        super().__init__(e,'custom',max(60,int(cfg.get('interval',300))));self.health_name='custom-'+self.rule_id+'.'+self.merchant
        self.status_map=cfg.get('states',{})
        if not isinstance(self.status_map,dict) or not self.status_map or not set(self.status_map.values())<={'in','out','unknown'}:raise ValueError('explicit JSON status mapping required')
        for k in ('id_field','name_field','state_field'):
            if not cfg.get(k):raise ValueError('missing '+k)
    def loop(self):
        delay=self.interval
        while not self.e.stop.is_set():
            try:self.e.health(self.health_name,'ok',self.snapshot());delay=self.interval
            except Exception as ex:self.e.health(self.health_name,'error',fetch_error_detail(ex));delay=max(self.interval,min(delay*2,3600),getattr(ex,'retry',0))
            self.e.stop.wait(delay)
    def snapshot(self):
        code,h,body,final=self.e.merchant_get(self.merchant,self.url,{'Accept':'application/json','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
        if code!=200 or not allowed_url(final,self.hosts):raise ValueError('unexpected JSON response')
        raw=json.loads(body);rows=get_field(raw,self.cfg['rows_path']) if self.cfg.get('rows_path') else raw
        if not isinstance(rows,list) or not rows or len(rows)>10000:raise ValueError('custom JSON requires a bounded product array')
        from inventory import check_complete
        check_complete(raw,rows)
        now=int(time.time());ttl=max(self.e.ttl,self.interval*2);direct=direct_time(h,now,ttl);items=[];seen=set()
        for r in rows:
            rid=get_field(r,self.cfg['id_field']);name=get_field(r,self.cfg['name_field']);state=get_field(r,self.cfg['state_field'])
            if not isinstance(rid,(str,int)) or isinstance(rid,bool) or not str(rid).strip() or not isinstance(name,str) or not name.strip():raise ValueError('invalid product identity in custom JSON')
            uid=self.rule_id+':'+str(rid);key=self.merchant+':custom:'+digest(uid)
            if key in seen:raise ValueError('duplicate custom product ID')
            seen.add(key);state_key=str(state).lower() if isinstance(state,(str,bool,int)) else ''
            st=self.status_map.get(state_key,'unknown')
            ts=unix(get_field(r,self.cfg['timestamp_field'])) if self.cfg.get('timestamp_field') else direct if self.cfg.get('direct_freshness') is True else None
            if not fresh(ts,now,ttl):st='unknown'
            def field(k):
                v=get_field(r,self.cfg.get(k+'_field',''));return str(v)[:800] if isinstance(v,(str,int,float)) and not isinstance(v,bool) else ''
            url=field('url');url=self.e.core.clean_url(url) if allowed_url(url,self.hosts) else ''
            item=dict(id=key,merchant=self.merchant,pid='',name=name[:200],region=field('region'),price=field('price'),specs=field('specs'),traffic=field('traffic'),route=field('route'),kind='unclassified',source=self.url,url=url,note='Operator-reviewed public JSON mapping; separate source identity.')
            items.append((item,uid,st,ts))
        with self.e.core.db(write=True) as c:
            for item,uid,st,ts in items:self.e.ingest(c,self.name,item,self.merchant+':'+uid,st,ts,now,ttl=ttl,record_quote=True)
        valid=sum(st!='unknown' for _,_,st,_ in items)
        if not valid:raise ValueError(f'{len(items)} catalogue rows; no validated stock timestamps or states')
        return f'{valid}/{len(items)} 个有效库存'
,re.I)
OUT_MARKER=re.compile(r'(?:\b(?:out of stock|sold\s*out|not available|0\s+(?:available|in stock|orders?))\b|已售罄|暂时售罄|暫時售罄|库存不足|暂无库存|暫無庫存|名额已满|名額已滿|缺货|缺貨|已售完|无货|無貨|(?:库存|庫存|剩余|剩餘)\s*(?:为|為|[:：])?\s*0(?:\s|$))',re.I)

def enabled_order(n):
    a=n.attrs;classes=set((a.get('class') or '').casefold().split())
    if n.tag not in ('a','button','input') or 'disabled' in a or a.get('aria-disabled')=='true' or classes.intersection({'disabled','sold-out','out-of-stock'}):return False
    if not PURCHASE_LABEL.fullmatch(n.text() or a.get('value') or a.get('aria-label') or ''):return False
    if n.tag=='a':
        href=(a.get('href') or '').strip()
        return bool(href and not href.startswith(('#','javascript:')) or a.get('data-href') or a.get('data-url') or a.get('onclick'))
    return n.tag=='button' or a.get('type','').lower() in ('submit','button')

def card_stock(card,merchant,can_order):
    # A quantity of zero / a sold-out label overrides a still visible order button.
    nodes=list(card.walk())
    values={stock_value(n.text(),merchant) for n in nodes if n.tag not in ('table','tr','td') and len(n.text())<240 and n.text().casefold()!='available'}
    if 'out' in values or any(OUT_MARKER.search(n.text()) for n in nodes if len(n.text())<160 and not any(isinstance(c,Node) for c in n.children)):return 'out'
    if 'in' in values:return 'in'
    return 'in' if can_order else 'unknown'

def digest(s):return hashlib.sha256(s.encode()).hexdigest()[:24]

def allowed_url(url,hosts):
    try:
        p=urllib.parse.urlsplit(url)
        return p.scheme=='https' and p.hostname in hosts and not p.username and not p.password and p.port in (None,443)
    except ValueError:return False

def category_url(url, label, hosts):
    if not allowed_url(url,hosts) or not label or EXCLUDE_GROUP.search(label):return ''
    p=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(p.query,keep_blank_values=True));route=q.get('rp','') or p.path
    # HostBill's SEO cart path is a query key with an empty value, not a
    # conventional query parameter. Only public, named cloud categories.
    if p.hostname=='account.lightlayer.net' and not q.get('action') and not q.get('id'):
        paths=[k for k in q if re.fullmatch(r'/cart/(?:[0-9]+-)?(?:featured-picks|specialoffer|los-angeles|losangeles|san-jose|sanjose|hong-kong|hongkong|taiwan|singapore|tokyo|london|frankfurt|ashburn)/?',k,re.I)]
        if len(paths)==1:return urllib.parse.urlunsplit(('https',p.netloc,'/index.php',urllib.parse.urlencode({paths[0]:''}),''))
    if not VPS_GROUP.search(label) and not (p.hostname in ('my.rfchost.com','www.rfchost.com','rfchost.com') and re.search(r'China Optimization Network|International Optimization Network',label,re.I)):return ''
    if re.fullmatch(r'(?:/billing)?/store/[a-zA-Z0-9_/-]+/?',route):
        return urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'rp':route}),'') ) if q.get('rp') else urllib.parse.urlunsplit(('https',p.netloc,route,'',''))
    if p.hostname=='ccp.nosla.cloud' and re.fullmatch(r'/order/main/(?:packages|index)/[A-Za-z0-9_-]+/?',p.path) and not q.get('package_id') and not q.get('pricing_id'):
        if q.get('group_id') and not q['group_id'].isdigit():return ''
        return urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'group_id':q['group_id']}) if q.get('group_id') else '',''))
    if p.hostname=='account.lightlayer.net' and (q.get('cmd')=='cart' or any(k.startswith('/cart/') for k in q)) and not q.get('action') and not q.get('id'):
        return urllib.parse.urlunsplit(('https',p.netloc,p.path,p.query,''))
    if p.path.endswith('/cart.php') and q.get('gid','').isdigit() and 'pid' not in q and 'a' not in q:
        return urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'gid':q['gid']}),''))
    return ''

def product_link(url, m, hosts):
    if not allowed_url(url,hosts):return None
    p=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(p.query));pid=q.get('pid','')
    # WHMCS only. Never infer a product identity from a category, cart index, or order button.
    if pid.isdigit() and (p.path.endswith('/cart.php') and q.get('a')=='add' or p.path.endswith('/aff.php')):
        u=urllib.parse.urlunsplit(('https',p.netloc,p.path.rsplit('/',1)[0]+'/cart.php',urllib.parse.urlencode({'a':'add','pid':pid}),''))
        return m+':'+pid,pid,u
    # WHMCS SEO links are stable two-segment product routes, not category IDs.
    # Keep them source-local until a merchant-provided PID binding is verified.
    route=q.get('rp','') or p.path
    if REGISTRY.get(m,{}).get('adapter')=='whmcs' and m!='digitalvirt' and re.fullmatch(r'(?:/billing)?/store/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+/?',route):
        path=route.rstrip('/')
        if EXCLUDE_GROUP.search(path):return None
        u=urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'rp':path}),'') ) if q.get('rp') else urllib.parse.urlunsplit(('https',p.netloc,path,'',''))
        known=REGISTRY[m].get('product_aliases',{}).get(path)
        if known and ((m=='spartanhost' and p.hostname=='billing.spartanhost.net') or (m=='greencloud' and p.hostname in ('greencloudvps.com','www.greencloudvps.com','billing.greencloudvps.com'))):return m+':'+known,known,u
        return m+':official:'+digest(path),'',u
    if m=='nosla' and p.hostname=='ccp.nosla.cloud' and re.fullmatch(r'/order/main/packages/[A-Za-z0-9_-]+/?',p.path) and q.get('group_id','').isdigit() and q.get('package_id','').isdigit():
        pid=q['package_id'];u=urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode({'group_id':q['group_id'],'package_id':pid}),''))
        return m+':package:'+pid,'',u
    if m=='lightlayer' and p.hostname=='account.lightlayer.net' and q.get('cmd')=='cart' and q.get('action')=='add' and q.get('id','').isdigit():
        pid=q['id'];u='https://account.lightlayer.net/?'+urllib.parse.urlencode({'cmd':'cart','action':'add','id':pid})
        return m+':'+pid,pid,u
    if m=='digitalvirt' and re.fullmatch(r'/store/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+/?',p.path):
        # Official product slug, not a PID or group URL. Keep it distinct from historical PID archives.
        path=p.path.rstrip('/');u=urllib.parse.urlunsplit(('https',p.netloc,path,'',''))
        known=REGISTRY[m].get('product_aliases',{}).get(path)
        return (m+':'+known,known,u) if known else (m+':official:'+digest(path),'',u)
    if m=='akile' and q.get('planId','').isdigit() and '/shop/server' in p.path:
        stable={k:q[k] for k in ('type','areaId','nodeId','planId') if k in q}
        u=urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode(stable),''))
        return m+':official:'+digest(json.dumps(stable,sort_keys=True)),'',u
    if m=='cloudcone' and p.hostname in ('app.cloudcone.com','app.cloudcone.com.cn') and re.fullmatch(r'/vps/\d+/create/?',p.path):
        stable={k:q[k] for k in ('token',) if k in q};u=urllib.parse.urlunsplit(('https',p.netloc,p.path,urllib.parse.urlencode(stable),''))
        return m+':official:'+digest(p.path+'?'+urllib.parse.urlencode(stable)),'',u
    if m=='shlii' and p.path in ('/market','/instances/create') and q.get('package','').isdigit() and q.get('plan','').isdigit():
        stable={k:q[k] for k in ('package','plan','source') if k in q};stable.setdefault('source','market')
        u=urllib.parse.urlunsplit(('https',p.netloc,'/instances/create',urllib.parse.urlencode(stable),''))
        return m+':official:'+digest(json.dumps(stable,sort_keys=True)),'',u
    return None

def stock_value(v,merchant=None):
    v=' '.join(str(v or '').split())
    # BuyVM's public WHMCS listing publishes negative quantities for sold-out plans.
    if merchant=='buyvm' and re.fullmatch(r'-[1-9]\d*\s+available(?: in stock)?',v,re.I):return 'out'
    count=re.fullmatch(r'(\d+)\s+(?:available(?: in stock)?|in stock|可用|可訂購|可订购|disponible(?:s)?|tilgjengelig(?:e)?)',v,re.I)
    if count:return 'in' if int(count.group(1)) else 'out'
    if STOCK_OUT.fullmatch(v) or re.fullmatch(r'0\s+(?:in stock|可用|可訂購|可订购|available in stock)',v,re.I):return 'out'
    if STOCK_IN.fullmatch(v) or re.fullmatch(r'[1-9]\d*\s+(?:in stock|可用|可訂購|可订购|available in stock)',v,re.I):return 'in'
    return 'unknown'

def direct_time(headers,now,ttl):
    """Direct GET receipt is not a merchant event timestamp. Respect explicit cache age/date."""
    try:age=int(headers.get('Age','0'));ts=now-max(age,0)
    except (ValueError,TypeError):return None
    if headers.get('Date'):
        try:ts=min(ts,int(parsedate_to_datetime(headers['Date']).timestamp()))
        except (ValueError,TypeError,OverflowError):return None
    return ts if fresh(ts,now,ttl) else None

def heading(node,merchant=None):
    for child in node.walk():
        if child.tag in ('h2','h3','h4','h5','h6') or re.search(r'product-name|product-title|plan-name|plan-title',child.attrs.get('class','') or '',re.I) or re.fullmatch(r'product\d+-name',child.attrs.get('id','') or '',re.I):
            text=child.text()
            if 1<len(text)<180 and not ORDER_LABEL.fullmatch(text) and stock_value(text,merchant)=='unknown':return text
    return ''

def parse_catalog(html,base,merchant,hosts,allow_stock=True):
    tree=Tree(html);nodes=list(tree.root.walk());text=tree.root.text()[:6000]
    if CHALLENGE.search(text):raise ValueError('challenge or maintenance page')
    links={};groups=set();anchors={}
    for n in nodes:
        href=n.attrs.get('href') if n.tag=='a' else (n.attrs.get('data-href') or n.attrs.get('data-url')) if n.tag=='button' else n.attrs.get('action') if n.tag=='form' else ''
        if n.tag=='form' and REGISTRY.get(merchant,{}).get('adapter')=='whmcs':
            hidden={x.attrs.get('name'):x.attrs.get('value') for x in n.walk() if x.tag=='input' and x.attrs.get('type','').lower()=='hidden'}
            target=urllib.parse.urlsplit(urllib.parse.urljoin(base,href or ''))
            query=dict(urllib.parse.parse_qsl(target.query))
            # A form may publish an explicit PID even if its order link is absent.
            # Do not submit it, and do not infer PID from the ordinal DOM id.
            pid=hidden.get('pid','')
            if isinstance(pid,str) and pid.isdigit() and target.path.endswith('/cart.php') and (query.get('a') or hidden.get('a'))=='add' and not (query.get('pid') and query['pid']!=pid):
                href=urllib.parse.urlunsplit((target.scheme,target.netloc,target.path,urllib.parse.urlencode({'a':'add','pid':pid}),''))

        # Some stores expose a literal URL on a button instead of an anchor.
        # Parse only a quoted navigation target; never execute JavaScript.
        if not href and n.tag in ('a','button'):
            action=n.attrs.get('onclick') or ''
            hit=re.fullmatch(r"\s*(?:window\.)?location(?:\.href)?\s*=\s*(['\"])([^'\"]+)\1\s*;?\s*",action)
            if hit:href=hit.group(2)
        if not href:continue
        url=urllib.parse.urljoin(base,href);link=product_link(url,merchant,hosts)
        if link:anchors[n]=link
        g=category_url(url,n.text(),hosts) if not link else ''
        if g:groups.add(g)
    # Process only a product-specific card containing exactly one logical product.
    for n,link in anchors.items():
        key,pid,url=link;name=n.text() if not ORDER_LABEL.fullmatch(n.text()) else '';name=name if 1<len(name)<160 and stock_value(name)=='unknown' else ''
        card=None;parent=n if n.tag=='form' else n.parent
        for _ in range(9):
            if not parent or parent.tag in ('body','html',''):break
            children=list(parent.walk())
            ids={anchors[a][0] for a in children if a in anchors}
            if len(ids)>1:break
            if merchant=='dedione' and (len(parent.text())>3000 or len([x for x in children if x.tag in ('h2','h3','h4','h5','h6') and x.text() and stock_value(x.text())=='unknown'])>1):break
            h=heading(parent,merchant)
            if h:
                if card and h!=name:break
                # Do not stop at the title-only wrapper; quantity and resource
                # description often live in sibling containers of the same card.
                product_titles={x.text() for x in children if re.search(r'product-name|product-title|plan-name|plan-title',x.attrs.get('class','') or '',re.I) or re.fullmatch(r'product\d+-name',x.attrs.get('id','') or '',re.I)}
                if len(product_titles)>1:break
                card=parent;name=h
                if re.search(r'\b(?:CPU|vCPU|RAM|memory|storage|SSD|NVMe|HDD)\b|内存|硬盘',parent.text(),re.I) and len(parent.text())<3000 and merchant!='dedione':
                    if merchant not in ('buyvm','greencloud') or any(stock_value(x.text(),merchant)!='unknown' for x in children) or re.search(r'\s+\d+\s+(?:available|in stock)\s*$',h,re.I):break
            parent=parent.parent
        # DigitalVirt's public Tokyo storefront uses custom div titles rather
        # than h2/h3. Identify the card by its one exact PID, title and fields.
        # A visible CTA alone remains catalog evidence, never positive stock.
        if merchant=='digitalvirt' and pid:
            parent=n.parent
            for _ in range(8):
                if not parent or parent.tag in ('body','html',''):break
                text_card=parent.text()
                ids={anchors[a][0] for a in parent.walk() if a in anchors}
                if ids!={key} or len(text_card)>1800:break
                titles=set(re.findall(r'\b(?:JP-L\d+|Z\d+)-\d+C\d+G\b',text_card,re.I))
                if len(titles)==1 and all(x in text_card for x in ('内存','系统盘','流量包')):
                    name=next(iter(titles));card=parent;break
                parent=parent.parent
        title_stock='unknown'
        # WHMCS can render quantity inline with the product title rather than
        # as a separate label. Match the explicit numeric suffix only.
        hit=re.search(r'\s+(-?\d+\s+(?:available(?: in stock)?|in stock|可用|可訂購|可订购))\s*$',name,re.I)
        if hit:
            title_stock=stock_value(hit.group(1),merchant)
            if title_stock!='unknown':name=name[:hit.start()].strip()
        if not name:name='PID '+pid if pid else '商品 '+key.rsplit(':',1)[-1][:8]
        # Mixed promotion pages also advertise non-VPS products. Do not index these as VPS.
        if re.match(r'^(?:DEDICATED|SHARED|RESELLER|COLOCATION|DOMAIN|LICENSE|MINECRAFT)\s*(?:[-:–]|$)',name,re.I):continue
        st='unknown';price='';specs=''
        if card:
            lines=[c.text() for c in card.walk() if c.tag not in ('script','style') and len(c.text())<240]
            signals={stock_value(x,merchant) for x in lines if x.casefold()!='available'}
            signals.add(title_stock);signals.discard('unknown')
            # Exact stock labels only; generic order buttons and location availability are not signals.
            if allow_stock and len(signals)==1:st=next(iter(signals))
            prices=list(dict.fromkeys(PRICE.findall(card.text())))
            if len(prices)==1:price=prices[0]
            elif prices and len(set(prices))==1:price=prices[0]
            spec=[x.text() for x in card.walk() if x.tag=='li' and 0<len(x.text())<180]
            # Explicit spec lines in custom WHMCS themes use paragraphs/divs.
            # Select short leaf nodes, not aggregate page text.
            for x in card.walk():
                if x.tag not in ('p','div','span','td','dd') or any(isinstance(y,Node) for y in x.children):continue
                value=x.text()
                if 0<len(value)<180 and re.search(r'\b(?:vCPU|CPU|RAM|memory|storage|disk|NVMe|SSD|HDD|transfer|bandwidth|Gbps|Mbps)\b|内存|內存|硬盘|硬碟|月流量|带宽|帶寬|\d+\s*核',value,re.I):spec.append(value)
            if merchant=='digitalvirt':
                desc=card.text()
                for pat,label in ((r'核心\s*(\d+\s*核)','核心'),(r'内存\s*(\d+(?:\.\d+)?\s*(?:GB|MB|G|M))','内存'),(r'系统盘\s*(\d+(?:\.\d+)?\s*(?:GB|TB|G|T)\s*(?:NVMe|SSD|HDD)?)','系统盘'),(r'峰值\s*(\d+(?:\.\d+)?\s*(?:Gbps|Mbps))','峰值'),(r'流量包\s*(\d+(?:\.\d+)?\s*(?:GB|TB|G|T)\s*/\s*月)','流量包')):
                    matches=set(re.findall(pat,desc,re.I))
                    if len(matches)==1:spec.append(label+': '+next(iter(matches)))
            if merchant=='hostdare':
                # Actual HostDare theme places specs in a product description
                # with nested markup. Match the bounded card, not the whole page.
                desc=card.text()
                resource_patterns=(r'\d+\s+v?CPU\s+Cores?',r'\d+(?:\.\d+)?\s*(?:GB|TB)\s+(?:NVMe\s+)?(?:SSD|HDD)(?:\s+Storage)?',r'\d+(?:\.\d+)?\s*(?:GB|TB)\s+RAID[- ]?\d+\s*(?:HDD\s+)?Storage',r'\d+(?:\.\d+)?\s*(?:GB|MB)\s+RAM',r'\d+(?:\.\d+)?\s*(?:GB|TB)\s+Bandwidth\s*/\s*month',r'\d+(?:\.\d+)?\s*(?:Mbps|Gbps)(?:\s+[^ ]+\s+Network)?')
                for pat in resource_patterns:
                    spec.extend(m.group(0) for m in re.finditer(pat,desc,re.I))
            specs=' / '.join(dict.fromkeys(spec))[:1600]
            if not price:
                # LisaHost publishes amount and billing cycle in separate nodes.
                amount=re.search(r'(?<![\d.])(\d+(?:\.\d{1,2})?)\s*元',card.text())
                cycle=re.search(r'每月|每季|每半年|每年|月付|季付|半年付|年付',card.text())
                if amount and cycle:price='CNY '+amount.group(1)+' '+cycle.group(0)
        item={'id':key,'merchant':merchant,'pid':pid,'name':name,'region':'','price':price,'specs':specs,'traffic':'','url':url,'source':base,'kind':'unclassified','note':'Official public catalogue; no cross-location availability inferred.'}
        if merchant=='digitalvirt' and card:
            from catalog_display import explicit_spec_fields
            item['spec_structured']=explicit_spec_fields([x.split(': ',1) for x in spec if ': ' in x])
        if catalog_quality.non_vps(item):continue
        old=links.get(key)
        if old:
            if old[1]!=st:st='unknown'
            if old[0]['name']!=name and not old[0]['name'].startswith('PID '):item=old[0]
        links[key]=(item,st)
    # RackNerd's sold-out WHMCS products can have no actionable link.
    # A group-local product title plus an explicit quantity is a valid identity
    # only within the exact category, never a guessed PID or a cart index.
    if merchant=='racknerd':
        u=urllib.parse.urlsplit(base);q=dict(urllib.parse.parse_qsl(u.query));group=(q.get('rp') or u.path).rstrip('/')
        if re.fullmatch(r'/store/[a-z0-9_-]+',group,re.I) and VPS_GROUP.search(group) and not EXCLUDE_GROUP.search(group):
            known={re.sub(r'\s+',' ',x[0]['name']).strip().casefold() for x in links.values()}
            found={};ambiguous=set()
            for n in nodes:
                if not (n.tag in ('h2','h3','h4','h5','h6') or re.fullmatch(r'product\d+-name',n.attrs.get('id','') or '',re.I) or re.search(r'product-name|product-title',n.attrs.get('class','') or '',re.I)):continue
                hit=re.fullmatch(r'(.{3,160}?)\s+(\d+\s+(?:available(?: in stock)?|in stock|可用|disponibles?|tilgjengelige?))',n.text(),re.I)
                if not hit:continue
                name=hit.group(1).strip();norm=name.casefold()
                if norm in known or not re.search(r'\b(?:VPS|KVM|Ryzen)\b',name,re.I) or EXCLUDE_GROUP.search(name):continue
                card=n.parent
                for _ in range(6):
                    if not card or card.tag in ('body','html',''):break
                    desc=' / '.join(x.text() for x in card.walk() if x.text() and not any(isinstance(c,Node) for c in x.children))
                    from catalog_display import specs_for
                    spec=specs_for(name,desc,'')
                    if all(spec[k] is not None for k in ('cpu','ram_mb','disk_gb')) and len(desc)<2500:
                        key='racknerd:group:'+digest(group.casefold()+'|'+norm)
                        if key in found and found[key][0]['specs']!=desc:ambiguous.add(key)
                        found[key]=({'id':key,'merchant':merchant,'pid':'','name':name,'region':'','price':'','specs':desc,'traffic':'','url':base,'source':base,'kind':'special' if 'special' in group or 'black-friday' in group else 'regular','category':group,'note':'Exact official category and product title; no PID inferred.'},stock_value(hit.group(2)))
                        break
                    card=card.parent
            for key,item in found.items():
                if key not in ambiguous:links.setdefault(key,item if allow_stock else (item[0],'unknown'))
    return list(links.values()),sorted(groups)

def table_cells(table):
    return [[x.text() for x in tr.children if isinstance(x,Node) and x.tag in ('td','th')] for tr in table.walk() if tr.tag=='tr']

def evoxt_rows(html,base):
    """The official pricing table publishes three series, not live availability."""
    tree=Tree(html)
    if CHALLENGE.search(tree.root.text()[:6000]):raise ValueError('challenge')
    section='';result=[];seen=set()
    # The official pricing page explicitly states that all regions have a
    # 1 Gigabit port. Apply this only when the statement is actually present.
    port=1000 if re.search(r'All regions are on a 1 Gigabit port',tree.root.text(),re.I) else None
    tiers={'standard':'Standard','premium network':'Premium Network','premium plus network':'Premium Plus Network'}
    for n in tree.root.walk():
        if n.tag in ('h2','h3','h4'):
            title=n.text().strip().casefold()
            if title in tiers:section=tiers[title]
        if n.tag!='table' or not section:continue
        rows=table_cells(n)
        if not rows or len(rows[0])<6:continue
        header=[x.casefold() for x in rows[0]]
        if header[:4]!=['plan','cpu','ram','storage'] or 'transfer' not in header[4] or 'price' not in header:continue
        pi=header.index('price')
        for row in rows[1:]:
            if len(row)<=pi or not re.fullmatch(r'(?:EV)?VM-\d+(?:\.\d+)?',row[0],re.I) or not PRICE.search(row[pi]):continue
            name=section+' '+row[0];key='evoxt:official:'+digest(section+'|'+row[0].upper())
            if key in seen:raise ValueError('duplicate EVOXT plan/tier')
            seen.add(key)
            item=dict(id=key,merchant='evoxt',pid='',name=name,region='',price=row[pi],
                      specs=' / '.join([row[1],row[2]+' RAM',row[3]+' storage']),traffic=row[4]+' / month',
                      route='',kind='regular',source=base,url=base,note='Official pricing only; region-specific capacity is not published here.')
            if port:item['spec_structured']={'port_mbps':port}
            result.append((item,'unknown'))
    return result

def nosla_rows(html,base,hosts):
    """Read Blesta package groups; exact package IDs where present, otherwise
    a unique product name scoped to its published group. Never submit forms."""
    tree=Tree(html);nodes=list(tree.root.walk())
    if CHALLENGE.search(tree.root.text()[:6000]):raise ValueError('challenge')
    u=urllib.parse.urlsplit(base);q=dict(urllib.parse.parse_qsl(u.query));groups=set()
    for n in nodes:
        if n.tag!='a' or not n.attrs.get('href'):continue
        url=urllib.parse.urljoin(base,n.attrs['href']);v=urllib.parse.urlsplit(url);pq=dict(urllib.parse.parse_qsl(v.query))
        if allowed_url(url,hosts) and re.fullmatch(r'/order/main/(?:packages|index)/[A-Za-z0-9_-]+/?',v.path) and not pq.get('package_id') and not pq.get('pricing_id'):
            if not pq.get('group_id') or pq['group_id'].isdigit():
                groups.add(urllib.parse.urlunsplit(('https',v.netloc,v.path,urllib.parse.urlencode({'group_id':pq['group_id']}) if pq.get('group_id') else '','')))
    if not re.fullmatch(r'/order/main/packages/[A-Za-z0-9_-]+/?',u.path) or not q.get('group_id','').isdigit():return [],sorted(groups)
    rows={};conflicts=set()
    for n in nodes:
        if n.tag not in ('h2','h3','h4','h5'):continue
        name=n.text().strip()
        if not name or len(name)>160:continue
        card=n.parent;selected=None
        for _ in range(7):
            if not card or card.tag in ('body','html',''):break
            headings=[x for x in card.walk() if x.tag==n.tag and x.text()]
            if len(headings)>1:break
            tables=[x for x in card.walk() if x.tag=='table']
            fields=[]
            for table in tables:
                for r in table_cells(table):
                    if len(r)==2 and r[0] in ('处理器','處理器','CPU','内存','內存','硬盘','硬碟','带宽','頻寬','流量','位置','地区','地區'):fields.append(r)
            keys={r[0] for r in fields}
            if keys.intersection(('处理器','處理器','CPU')) and keys.intersection(('内存','內存')) and keys.intersection(('硬盘','硬碟')):
                selected=(card,fields);break
            card=card.parent
        if not selected:continue
        card,fields=selected
        # A package's stock marker may be below the hardware-table wrapper.
        # Only expand while the same single hardware table and package heading
        # remain in scope; a neighbouring package's stock must never leak.
        resource_tables={x for x in card.walk() if x.tag=='table'}
        for _ in range(3):
            parent=card.parent
            if not parent or parent.tag in ('body','html','') or len(parent.text())>6500:break
            descendants=list(parent.walk())
            headings=[x for x in descendants if x.tag==n.tag and x.text()]
            if headings!=[n] or {x for x in descendants if x.tag=='table'}!=resource_tables:break
            card=parent
        package_ids=set()
        for x in card.walk():
            a=x.attrs
            if str(a.get('data-package-id') or '').isdigit():package_ids.add(a['data-package-id'])
            if x.tag=='input' and a.get('name')=='package_id' and str(a.get('value') or '').isdigit():package_ids.add(a['value'])
            if x.tag=='a' and a.get('href'):
                link=product_link(urllib.parse.urljoin(base,a['href']),'nosla',hosts)
                if link:package_ids.add(link[0].rsplit(':',1)[-1])
        if len(package_ids)>1:continue
        pkg=next(iter(package_ids),'')
        # A source-local name is scoped to this exact group and never merged
        # with another group or an archive. Only one unique name may exist.
        key='nosla:package:'+pkg if pkg else 'nosla:official:'+digest(u.path.rstrip('/')+'|'+q['group_id']+'|'+name)
        if key in rows:conflicts.add(key);continue
        signals={stock_value(x.text()) for x in card.walk() if x.tag not in ('table','tr','td') and x.text().casefold()!='available'}
        signals.discard('unknown')
        st=next(iter(signals)) if len(signals)==1 else 'unknown'
        from catalog_display import explicit_spec_fields
        vals=dict(fields)
        typed=explicit_spec_fields(fields)
        specs=' / '.join(k+': '+v for k,v in fields if k not in ('位置','地区','地區','流量','带宽','頻寬'))
        traffic=' / '.join(k+': '+v for k,v in fields if k in ('流量','带宽','頻寬'))
        url=urllib.parse.urlunsplit(('https',u.netloc,u.path,urllib.parse.urlencode({'group_id':q['group_id'],**({'package_id':pkg} if pkg else {})}),''))
        # Billing option prices are not a single canonical price when several cycles exist.
        item=dict(id=key,merchant='nosla',pid='',name=name,region=vals.get('位置') or vals.get('地区') or vals.get('地區') or '',price='',specs=specs,traffic=traffic,spec_structured=typed,kind='unclassified',source=base,url=url,note='Official Blesta package group; explicit package-level stock signal only.')
        rows[key]=(item,st)
    return [v for k,v in rows.items() if k not in conflicts],sorted(groups)

def matrix_rows(html,base):
    tree=Tree(html);result=[];section=''
    if CHALLENGE.search(tree.root.text()[:6000]):raise ValueError('challenge')
    for n in tree.root.walk():
        if n.tag in ('h2','h3'):section=n.text()
        if n.tag!='table':continue
        rows=[[x.text() for x in tr.children if isinstance(x,Node) and x.tag in ('td','th')] for tr in n.walk() if tr.tag=='tr']
        if not rows or len(rows[0])!=6 or rows[0][0]!='套餐' or rows[0][-1]!='库存' or not section:continue
        for row in rows[1:]:
            if len(row)!=6 or not row[0] or not PRICE.search(row[4]):continue
            key='matrixidc:official:'+digest(section+'|'+row[0]);item=dict(id=key,merchant='matrixidc',pid='',name=row[0],region=section,price=row[4],specs=' / '.join(row[1:3]),traffic=row[3],kind='unclassified',source=base,url=base,note='Exact row of official comparison table; identity scoped to section and label, not merged by name.')
            result.append((item,stock_value(row[5])))
    if len({x[0]['id'] for x in result})!=len(result):raise ValueError('ambiguous MatrixIDC rows')
    return result


def official_metadata_rows(html,base,merchant,hosts):
    from catalog_display import product_specs,structured_spec
    tree=Tree(html)
    found={};conflicts=set()
    fields=('cpu','ram_mb','disk_gb','bandwidth_mbps','traffic_gb')
    for a in tree.root.walk():
        if a.tag!='a' or not a.attrs.get('href'):continue
        url=urllib.parse.urljoin(base,a.attrs['href'])
        if not allowed_url(url,hosts):continue
        if merchant=='vps':
            u=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(u.query))
            if u.hostname!='vps.hosting' or u.path not in ('/','/index.php') or q.get('action')!='add' or q.get('cmd')!='cart' or not q.get('id','').isdigit():continue
            key='vps:'+q['id']
            raw=a.text()
            if len(raw)>800 or not all(re.search(x,raw,re.I) for x in (r'\bCPU cores?\b',r'\bmemory\b',r'\btransfer\b',r'\bport\b')):continue
            s=product_specs({'specs':raw})
        elif merchant=='spartanhost':
            link=product_link(url,merchant,hosts)
            if not link:continue
            key=link[0];s=None;node=a.parent
            for _ in range(7):
                if not node or node.tag in ('body','html',''):break
                raw=node.text()
                if len(raw)>1800:break
                if all(re.search(x,raw,re.I) for x in (r'\b(?:RAM|Memory)\b',r'\b(?:Disk|HDD|SSD|NVMe)\b',r'\bTransfer\b',r'\bvCores?\b')):
                    candidate=product_specs({'specs':raw})
                    if all(candidate.get(k) is not None for k in fields):
                        s=candidate;break
                node=node.parent
            if s is None:continue
        else:continue
        if any(s.get(k) is None for k in fields):continue
        spec=structured_spec(dict(cpu=s['cpu'],ram_mb=s['ram_mb'],disk_gb=s['disk_gb'],port_mbps=s['bandwidth_mbps'],traffic_gb=s['traffic_gb']))
        if key in found and found[key]!=spec:conflicts.add(key)
        found[key]=spec
    return {key:spec for key,spec in found.items() if key not in conflicts}

def apply_official_metadata(c,merchant,rows,source,now):
    from catalog_display import product_specs,structured_spec,specs_for
    count=0
    for key,fields in rows.items():
        old=c.execute('SELECT payload FROM products WHERE id=?',(key,)).fetchone()
        if not old:continue
        p=json.loads(old[0])
        if p.get('merchant')!=merchant or p.get('kind')=='historical' or ':archive:' in key:continue
        typed=structured_spec(p.get('spec_structured'))
        raw=specs_for(str(p.get('name') or ''),str(p.get('specs') or ''),str(p.get('traffic') or ''))
        known=product_specs(p,include_reference=False)
        if known.get('traffic_unlimited') or raw.get('traffic_unlimited'):continue
        if any(typed.get(k) not in (None,'',v) or raw.get('bandwidth_mbps' if k=='port_mbps' else k) not in (None,'',v) or known.get('bandwidth_mbps' if k=='port_mbps' else k) not in (None,'',v) for k,v in fields.items()):continue
        updates={k:v for k,v in fields.items() if known.get('bandwidth_mbps' if k=='port_mbps' else k) in (None,'') and typed.get(k) in (None,'')}
        if not updates:continue
        p['spec_structured']={**(p.get('spec_structured') or {}),**updates}
        meta=dict(p.get('spec_metadata') or {})
        meta.update({k:{'source':source,'checked_at':now} for k in updates})
        p['spec_metadata']=meta
        c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(p,ensure_ascii=False),key));count+=1
    return count

def bwh_catalog_metadata(raw):
    from catalog_display import structured_spec
    if not isinstance(raw,dict) or raw.get('schema_version')!=1 or not isinstance(raw.get('offers'),list):raise ValueError('unrecognized BWH catalog schema')
    offers=raw['offers']
    if not offers or len(offers)>10000:raise ValueError('invalid BWH offer count')
    groups=defaultdict(list)
    for row in offers:
        if not isinstance(row,dict) or type(row.get('product_id')) is not int or row['product_id']<=0 or not isinstance(row.get('specifications'),dict):raise ValueError('invalid BWH offer identity')
        s=row['specifications'];link=product_link(row.get('cart_url',''),'bwh',hosts_for('bwh'))
        if not link or link[1]!=str(row['product_id']):raise ValueError('BWH cart PID disagreement')
        spec=structured_spec({'cpu':s.get('vcpu_count'),'ram_mb':s.get('ram_mb'),'disk_gb':s.get('storage_gb'),'port_mbps':s.get('port_speed_mbps'),'traffic_gb':s.get('transfer_gb_per_month')})
        if len(spec)==5:groups[link[0]].append(spec)
    # Identical hardware across every observed offer for a product, never
    # combine region-specific or term-specific inventory into a global claim.
    return {key:rows[0] for key,rows in groups.items() if all(x==rows[0] for x in rows)}

class OfficialStore(Adapter):
    """One independent worker per merchant. Catalogue and live coverage reported separately."""
    def __init__(self,e,merchant):
        super().__init__(e,'official',env_int('DISCOVERY_INTERVAL',300,180));self.merchant=merchant;self.entry=REGISTRY[merchant];self.hosts=hosts_for(merchant);self.gap=env_int('DISCOVERY_GAP',10,6);self.limit=max(env_int('DISCOVERY_MAX_PAGES',12,1),24 if merchant in ('lisahost','racknerd','rfchost','lightlayer','nosla') else 12);self.health_name='official.'+merchant
        self.category_queue=deque();self.category_seen=set();self.last_valid=0
        if merchant in AGGREGATE_METADATA_ONLY:self.interval=max(self.interval,3600);self.limit=max(self.limit,len(self.entry['pages']))
    def loop(self):
        delay=self.interval
        while not self.e.stop.is_set():
            started=time.monotonic()
            try:
                detail=self.snapshot();self.e.health(self.health_name,'ok' if self.last_valid else 'standby',detail);delay=self.interval
                self.e.stop.wait(max(0,delay-(time.monotonic()-started)))
            except Exception as ex:
                self.e.health(self.health_name,'error',fetch_error_detail(ex));delay=max(self.interval,min(delay*2,3600),getattr(ex,'retry',0))
                self.e.stop.wait(delay)
    def snapshot(self):
        if self.merchant in AGGREGATE_STOCK_ONLY and self.merchant not in AGGREGATE_METADATA_ONLY:
            self.last_valid=0
            return '库存由 StockPing / KunAI 提供，不重复直连'
        if self.merchant=='bwh':
            url='https://bandwagonhost.com/order/catalog.json'
            code,headers,body,final=self.e.merchant_get('bwh',url,{'Accept':'application/json','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
            if code!=200 or not allowed_url(final,self.hosts):raise ValueError('BWH catalog unavailable')
            rows=bwh_catalog_metadata(json.loads(body))
            if not rows:raise ValueError('BWH catalog has no unambiguous hardware')
            with self.e.core.db(write=True) as c:
                changed=apply_official_metadata(c,'bwh',rows,url,int(time.time()))
            self.last_valid=0
            return f'{len(rows)} 个官方目录 PID；{changed} 个配置补全；限量库存仍由精确商品页监控'
        seeds=list(self.entry['pages']);pages=deque(seeds)
        # Rotate discovered categories over sweeps instead of scanning hundreds of URLs at once.
        for _ in range(min(len(self.category_queue),max(0,self.limit-len(seeds)))):
            p=self.category_queue.popleft();pages.append(p);self.category_queue.append(p)
        seen=set();total=0;valid=0;errors=[];last_error=None;last_request=False;success=0
        observed_keys=set()
        pending_unknown={};denied_hosts=set()
        while pages and len(seen)<self.limit and not self.e.stop.is_set():
            url=pages.popleft()
            if url in seen or not allowed_url(url,self.hosts) or urllib.parse.urlsplit(url).hostname in denied_hosts:continue
            seen.add(url)
            if last_request and self.e.stop.wait(self.gap):break
            last_request=True
            try:
                code,headers,body,final=self.e.merchant_get(self.merchant,url,{'Accept':'text/html','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
                if code!=200 or not allowed_url(final,self.hosts):raise ValueError('unexpected response or redirect')
                if headers.get('Content-Type') and 'html' not in headers['Content-Type'].lower():raise ValueError('not HTML')
                html=body.decode('utf-8',errors='replace')
                if self.merchant=='vps' or (self.merchant=='spartanhost' and urllib.parse.urlsplit(final).hostname in ('spartanhost.org','www.spartanhost.org')):
                    metadata=official_metadata_rows(html,final,self.merchant,self.hosts)
                    with self.e.core.db(write=True) as c:
                        apply_official_metadata(c,self.merchant,metadata,final,int(time.time()))
                    total+=len(metadata);success+=1;continue
                if self.entry['adapter']=='table':rows=matrix_rows(html,final);groups=[]
                elif self.merchant=='evoxt':rows=evoxt_rows(html,final);groups=[]
                elif self.merchant=='nosla':rows,groups=nosla_rows(html,final,self.hosts)
                else:rows,groups=parse_catalog(html,final,self.merchant,self.hosts,allow_stock=self.entry['adapter']=='whmcs' or self.merchant in ('digitalvirt','lightlayer'))
                for g in groups:
                    if g not in self.category_seen and len(self.category_seen)<500:
                        self.category_seen.add(g);self.category_queue.append(g)
                        if g not in seen:pages.append(g)
                now=int(time.time());ttl=max(self.e.ttl,self.interval*2);ts=direct_time(headers,now,ttl)
                with self.e.core.db(write=True) as c:
                    for item,state in rows:
                        total+=1
                        # A stale or absent stock signal only updates the catalogue. It never alerts.
                        if state=='unknown' or ts is None:
                            self.e.ingest(c,'catalog',item,item['id'],'unknown',None,now,notify=False,record_quote=True)
                            if ts is not None and (self.entry['adapter'] in ('whmcs','table') or self.merchant in ('nosla','lightlayer')):
                                key=item['id']
                                if key not in pending_unknown or ts>=pending_unknown[key][1]:
                                    pending_unknown[key]=(item,ts)
                        else:
                            valid+=1
                            self.e.ingest(c,self.name,item,item['id'],state,ts,now,ttl=ttl,record_quote=True)
                            observed_keys.add(item['id'])
                success+=1
            except Exception as ex:
                errors.append(f'{type(ex).__name__}: {ex}');last_error=ex
                if str(ex)=='HTTP 403':denied_hosts.add(urllib.parse.urlsplit(url).hostname)
                if getattr(ex,'retry',0):raise
        if not success:
            if last_error is not None:raise last_error
            raise ValueError('no successful official pages')
        if not total:raise ValueError(f'{success} pages read, no stable product identity recognized; needs API or sample')
        # A generic listing can repeat a product without its stock label.
        # Keep the product-specific observation from the same sweep.
        missing=pending_unknown.keys()-observed_keys
        if missing and not self.e.stop.is_set():
            now=int(time.time())
            with self.e.core.db(write=True) as c:
                for key in sorted(missing):
                    item,ts=pending_unknown[key]
                    self.e.ingest(c,self.name,item,key,'unknown',ts,now,ttl=ttl,notify=False)
        self.last_valid=valid
        return f'{success}/{len(seen)} 页，{total} 条商品记录，{valid} 条明确库存观测；{len(errors)} 页失败'

def ovh_plan_specs(plan,products,region,remote_storage=False):
    from catalog_display import structured_spec
    product=products.get(plan.get('product'))
    if not isinstance(product,dict):return {}
    blobs=product.get('blobs') or {};technical=blobs.get('technical') or {}
    cpu=technical.get('cpu') or {};memory=technical.get('memory') or {}
    storage=technical.get('storage') or {};bandwidth=technical.get('bandwidth') or {}
    ram=memory.get('size');disks=storage.get('disks');disk=disks[0] if isinstance(disks,list) and len(disks)==1 and isinstance(disks[0],dict) else {}
    # APAC has explicit quotas depending on location/model; global plan-level
    # unlimited metadata is not sufficient for an APAC combination.
    loc=str(region).lower()
    apac=bool(re.search(r'(?:^|[-_])(?:asia|apac|ap|sg|sgp|sin|syd|au|mum|ynm|in)(?:[-_]|$)|singapore|sydney|mumbai',loc))
    disk_type='NVMe' if str(disk.get('interface')).casefold()=='nvme' else disk.get('technology')
    if remote_storage:disk_type=''
    return structured_spec({'cpu':cpu.get('cores'),'ram_mb':ram*1024 if type(ram) in (int,float) else None,'disk_gb':disk.get('capacity'),'disk_type':disk_type,'port_mbps':bandwidth.get('level'),'traffic_unlimited':bandwidth.get('unlimited') is True and not apac})

class OVH(Adapter):
    """Documented unauthenticated OVHcloud catalog and aggregate datacenter rule API."""
    BASE='https://api.eu.ovhcloud.com/v1'
    DOC='https://developers.us.ovhcloud.com/reference/bare-metal-cloud/vps/catalog/'
    def __init__(self,e):
        super().__init__(e,'ovh',env_int('OVH_INTERVAL',300,120));self.subsidiary='FR';self.base=self.BASE
    def snapshot(self):
        _,headers,catalog=self.e.client.json(self.base+'/order/catalog/public/vps?ovhSubsidiary='+self.subsidiary)
        if not isinstance(catalog,dict) or not isinstance(catalog.get('plans'),list):raise ValueError('invalid OVH catalog')
        plans={p['planCode']:p for p in catalog['plans'] if isinstance(p,dict) and isinstance(p.get('planCode'),str) and re.fullmatch(r'vps-\d{4}-model\d+(?:\.LZ)?',p['planCode'])}
        if not plans or len(plans)>100:raise ValueError('unexpected OVH VPS plan count')
        products={p['name']:p for p in catalog.get('products',[]) if isinstance(p,dict) and isinstance(p.get('name'),str)}
        now=int(time.time());requested=now;ttl=max(self.e.ttl,self.interval*2);count=0;total=0;all_seen=set()
        for i in range(0,len(plans),20):
            if i and self.e.stop.wait(2):break
            codes=list(plans)[i:i+20];q=urllib.parse.urlencode({'ovhSubsidiary':self.subsidiary,'planCodes':','.join(codes)})
            _,h,raw=self.e.client.json(self.base+'/vps/order/rule/datacenter/aggregated?'+q)
            if not isinstance(raw,dict) or not isinstance(raw.get('models'),list):raise ValueError('invalid OVH datacenter response')
            now=int(time.time());ts=direct_time(h,now,ttl);items=[];seen=set()
            for model in raw['models']:
                if not isinstance(model,dict) or model.get('planCode') not in codes or not isinstance(model.get('datacenters'),list):raise ValueError('unexpected OVH model schema')
                code=model['planCode'];plan=plans[code];name=plan.get('invoiceName') or code
                for dc in model['datacenters']:
                    if not isinstance(dc,dict):raise ValueError('bad datacenter')
                    region=dc.get('datacenter');dc_code=dc.get('code') or region
                    if not isinstance(region,str) or not isinstance(dc_code,str) or not region:continue
                    for osname in ('linux','windows'):
                        status=dc.get(osname+'Status');st={'available':'in','unavailable':'out','outOfStock':'out','out-of-stock':'out','soldOut':'out','out_of_stock':'out','sold_out':'out'}.get(status,'unknown')
                        # Include remote storage variant; never merge Linux, Windows or regions.
                        uid='|'.join((self.subsidiary,code,dc_code,region,osname,str(dc.get('remoteStorage',''))));key='ovh:official:'+digest(uid)
                        if key in seen:raise ValueError('duplicate OVH plan/location/OS variant')
                        seen.add(key);item=dict(id=key,merchant='ovh',name=f'{name} · {osname.title()}',pid='',region=region,price='',specs=code,traffic='',spec_structured=ovh_plan_specs(plan,products,region,dc.get('remoteStorage') is True),kind='regular',source=self.DOC,url='https://www.ovhcloud.com/en/vps/',note='OVH France subsidiary; stock is OS/location-specific; no price inferred.')
                        items.append((item,uid,st))
            with self.e.core.db(write=True) as c:
                for item,uid,st in items:
                    total+=1;count+=int(st!='unknown' and ts is not None)
                    self.e.ingest(c,self.name,item,uid,st if ts is not None else 'unknown',ts,now,ttl=ttl,record_quote=True)
                    all_seen.add(self.e.identity(c,self.name,item,uid))
        if not self.e.stop.is_set():
            with self.e.core.db(write=True) as c:self.e.reconcile_snapshot(c,self.name,all_seen,requested)
        if not count:raise ValueError(f'{total} OVH variants imported, no recognized fresh stock')
        return f'{count}/{total} 型号 × 机房 × 系统组合具备有效库存（法国站）'

def detail_state(html,url,merchant,expected_key,hosts,requested_url=None,expected_name=None):
    if not allowed_url(url,hosts):return 'unknown'
    link=product_link(url,merchant,hosts)
    original=product_link(requested_url,merchant,hosts) if requested_url else None
    if original and original[0]==expected_key and original[1] and (REGISTRY.get(merchant,{}).get('adapter')=='whmcs' or merchant=='digitalvirt') and urllib.parse.urlsplit(requested_url).path.endswith('/cart.php'):
        from inventory import whmcs_state
        return whmcs_state(html,url,original[1],hosts,requested_url,expected_name)
    # DediOne's public product slug can redirect to a WHMCS configuration
    # page. Require the exact requested identity, same host, configuration
    # action, unique full product heading and explicit configuration UI.
    if merchant=='dedione' and original and original[0]==expected_key and expected_name and not expected_name.startswith(('PID ','商品 ')):
        u=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(u.query));start=urllib.parse.urlsplit(requested_url)
        if u.hostname==start.hostname and u.path.endswith('/cart.php') and q.get('a')=='confproduct':
            root=Tree(html);text=root.root.text()
            if CHALLENGE.search(text[:6000]):return 'unknown'
            from inventory import PageParser
            p=PageParser();p.feed(html)
            headings=[n.text() for n in root.root.walk() if n.tag in ('h1','h2','h3','h4','h5','h6')]
            expected=' '.join(expected_name.split()).casefold()
            exact=[v for v in headings if v.casefold()==expected or v.casefold().endswith(' - '+expected)]
            if len(exact)==1:
                if re.search(r'(?i)(?:this product|the product you (?:selected|have selected)).{0,140}(?:out of stock|sold out)|该产品已售罄|此产品已售罄',text):return 'out'
                if any(v.casefold()=='configure server' for v in headings) and any(v.casefold()=='configuration summary' for v in headings) and any(re.search(r'configureproduct|confproduct',str(a.get('id',''))+' '+str(a.get('action','')),re.I) for a in p.forms):
                    return 'in'
    if not link or link[0]!=expected_key:return 'unknown'
    text=Tree(html).root.text()
    if CHALLENGE.search(text[:6000]):return 'unknown'
    if REGISTRY.get(merchant,{}).get('adapter')=='whmcs' and merchant!='digitalvirt':
        if link[1]:
            from inventory import whmcs_state
            return whmcs_state(html,url,link[1],hosts)
        # Exact slug identity was checked above. A product-specific sold-out
        # message is sufficient; absence of it never implies stock.
        if re.search(r'\bwe are currently out of stock on this (?:plan|item|product)\b',text,re.I):return 'out'
        if re.search(r'\b(?:the (?:plan|product) you (?:selected|have selected)|this (?:product|plan)) (?:is|has been) (?:currently |temporarily )?(?:out of stock|sold out)\b|该产品已售罄|此产品已售罄',text,re.I):return 'out'
        return 'unknown'
    if merchant=='lightlayer':
        # Explicit SKU-specific message only. A cart form or marketing CTA
        # alone is not proof of stock for HostBill.
        if re.search(r'(?:this (?:product|package)|selected (?:product|package)) (?:is )?(?:currently )?(?:out of stock|sold out)|此产品已售罄|该产品已售罄',text,re.I):return 'out'
        return 'unknown'
    if merchant=='cloudcone':
        out=bool(re.search(r'\bthis plan is out of stock\b',text,re.I))
        count=re.findall(r'\b(?:only\s+)?(\d+)\s+available in stock\b',text,re.I)
        sig=set(['out'] if out else [])|{('in' if int(n)>0 else 'out') for n in count}
        return next(iter(sig)) if len(sig)==1 else 'unknown'
    if merchant=='digitalvirt':
        # Official product page has a product-specific sold-out message. Configuration pages
        # redirect to a cart index and cannot be attributed to the slug without further evidence.
        if re.search(r'目前该项目已暂时售罄|该产品已售罄|此产品已售罄|this product is (?:currently )?out of stock',text,re.I):return 'out'
    if merchant=='shlii':
        # Package-level sold-out message is meaningful for a specific linked package.
        if re.search(r'the linked package is sold out|所选套餐已售罄|链接的套餐已售罄',text,re.I):return 'out'
    return 'unknown'

class ProductDetails(Adapter):
    """Read public product configuration pages for providers with documented explicit messages."""
    def __init__(self,e,merchant):
        super().__init__(e,'detail',env_int('DETAIL_INTERVAL',180,120));self.merchant=merchant;self.hosts=hosts_for(merchant);self.health_name='details.'+merchant;self.gap=env_int('DISCOVERY_GAP',10,6);self.index=0;self.last_valid=0;self.last_attempt={};self.backlog=False;self.waiting_since={}
    def loop(self):
        delay=self.interval
        while not self.e.stop.is_set():
            started=time.monotonic()
            try:
                detail=self.snapshot();self.e.health(self.health_name,'ok' if self.last_valid else 'standby',detail);delay=self.interval
                # Observe expiring upstream signals before they disappear; keep
                # checking due queues while preserving the shared HTTP gate.
                target=self.gap if self.backlog else min(20,self.interval)
                self.e.stop.wait(max(self.gap,target-(time.monotonic()-started)))
            except Exception as ex:
                self.e.health(self.health_name,'error',fetch_error_detail(ex))
                # The per-product retry window prevents repeated bad pages
                # monopolizing the queue; explicit HTTP cooldown still wins.
                delay=max(min(30,self.interval),getattr(ex,'retry',0))
                self.e.stop.wait(delay)
    def snapshot(self):
        if self.merchant in AGGREGATE_STOCK_ONLY:
            self.last_valid=0
            return '库存由 StockPing / KunAI 提供，不重复直连'
        by_link=defaultdict(list)
        for r in self.e.products(merchant=self.merchant):
            if r['merchant']!=self.merchant or not r.get('url') or r.get('kind')=='historical':continue
            link=product_link(r['url'],self.merchant,self.hosts)
            if not link:continue
            pid=str(r.get('pid') or '')
            # A source-local slug is an exact public product identity. If the
            # catalogue already knows its numeric PID, keep that local ID.
            if link[0]==r['id'] or (not link[1] and pid.isdigit() and r['id']==self.merchant+':'+pid):
                by_link[link[0]].append((r,link[2],link[0]))
        candidates=[items[0] for items in by_link.values() if len(items)==1]
        conflicts=sum(len(items)>1 for items in by_link.values())
        self.backlog=False
        if not candidates:
            self.last_valid=0
            return f'等待唯一官方商品地址；{conflicts} 个身份冲突'
        with self.e.core.db() as c:watched={r[0] for r in c.execute('SELECT DISTINCT product FROM subs')}
        indexed={x[0]['id']:x for x in candidates}
        mono=time.monotonic()
        order=stock_refresh_schedule([x[0] for x in candidates],int(time.time()),mono,self.last_attempt,self.interval,self.gap,max(self.e.ttl,self.interval*2),watched,self.waiting_since)
        n=env_int('DETAIL_MAX_PRODUCTS',12,1)
        selected=[indexed[k] for k in order[:n]]
        self.backlog=len(order)>n
        if not selected:
            self.last_valid=sum(x[0]['status'] in ('in','out') for x in candidates)
            return f'{len(candidates)} 个商品详情等待下次到期补测；{conflicts} 个身份冲突'
        valid=0;attempted=0;errors=[]
        for r,url,expected_key in selected:
            if attempted and self.e.stop.wait(self.gap):break
            if not self.e.claim_stock_check(r['id'],mono):continue
            attempted+=1;self.last_attempt[r['id']]=time.monotonic()
            try:
                code,h,body,final=self.e.merchant_get(self.merchant,url,{'Accept':'text/html','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
                st=detail_state(body.decode('utf-8',errors='replace'),final,self.merchant,expected_key,self.hosts,url,r.get('name')) if code==200 else 'unknown'
                now=int(time.time());ttl=max(self.e.ttl,self.interval*2);ts=direct_time(h,now,ttl)
                with self.e.core.db(write=True) as c:
                    reason='expired_http_response' if ts is None else 'no_explicit_stock_signal'
                    if st=='unknown' and ts is not None:
                        match=product_link(final,self.merchant,self.hosts)
                        if not match or match[0]!=expected_key:reason='redirect_or_identity_unconfirmed'
                    if st=='unknown' or ts is None:
                        # Inconclusive HTTP reads are not explicit stock changes. Keep
                        # the previous observation only until its original expiry.
                        self.e.check_product(c,r['id'],self.name,reason,now,ts)
                    else:
                        self.e.ingest(c,self.name,r,r['id'],st,ts,now,ttl=ttl)
                valid+=int(st!='unknown' and ts is not None)
            except Exception as ex:
                errors.append(ex)
                match=re.fullmatch(r'HTTP (\d{3})',str(ex))
                reason='http_'+match.group(1) if match else 'transport_'+('timeout' if isinstance(ex,TimeoutError) else 'error')
                if not getattr(ex,'deferred',False):
                    with self.e.core.db(write=True) as c:self.e.check_product(c,r['id'],self.name,reason,int(time.time()))
                if getattr(ex,'retry',0):raise
            finally:
                self.e.release_stock_check(r['id'])
        self.last_valid=valid
        if not attempted:return '商品已由其他直连队列检查，等待重新评估'
        if not valid:
            if errors and len(errors)==attempted:raise errors[-1]
            return f'{attempted-len(errors)}/{attempted} 页已读取，但未提供明确库存；{len(errors)} 页请求失败；库存仍待确认'
        return f'{valid}/{attempted} 商品详情有明确库存；{len(candidates)} 个候选；{conflicts} 个身份冲突；{len(errors)} 页异常'


def get_field(obj,path):
    if not isinstance(path,str) or not path or len(path)>160:return None
    for k in path.split('.'):
        if not isinstance(obj,dict):return None
        obj=obj.get(k)
    return obj

class CustomJSON(Adapter):
    """Opt-in mapping for a documented public JSON catalogue; never use unreviewed guessed fields."""
    def __init__(self,e,cfg):
        self.cfg=cfg;self.merchant=cfg.get('merchant','');self.url=cfg.get('url','');self.hosts=hosts_for(self.merchant)
        if not self.hosts or not allowed_url(self.url,self.hosts):raise ValueError('custom JSON needs a registered merchant and allowlisted HTTPS URL')
        self.rule_id=cfg.get('id','')
        if not re.fullmatch(r'[a-z0-9_-]{1,32}',self.rule_id):raise ValueError('custom JSON rule id invalid')
        super().__init__(e,'custom',max(60,int(cfg.get('interval',300))));self.health_name='custom-'+self.rule_id+'.'+self.merchant
        self.status_map=cfg.get('states',{})
        if not isinstance(self.status_map,dict) or not self.status_map or not set(self.status_map.values())<={'in','out','unknown'}:raise ValueError('explicit JSON status mapping required')
        for k in ('id_field','name_field','state_field'):
            if not cfg.get(k):raise ValueError('missing '+k)
    def loop(self):
        delay=self.interval
        while not self.e.stop.is_set():
            try:self.e.health(self.health_name,'ok',self.snapshot());delay=self.interval
            except Exception as ex:self.e.health(self.health_name,'error',fetch_error_detail(ex));delay=max(self.interval,min(delay*2,3600),getattr(ex,'retry',0))
            self.e.stop.wait(delay)
    def snapshot(self):
        code,h,body,final=self.e.merchant_get(self.merchant,self.url,{'Accept':'application/json','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
        if code!=200 or not allowed_url(final,self.hosts):raise ValueError('unexpected JSON response')
        raw=json.loads(body);rows=get_field(raw,self.cfg['rows_path']) if self.cfg.get('rows_path') else raw
        if not isinstance(rows,list) or not rows or len(rows)>10000:raise ValueError('custom JSON requires a bounded product array')
        from inventory import check_complete
        check_complete(raw,rows)
        now=int(time.time());ttl=max(self.e.ttl,self.interval*2);direct=direct_time(h,now,ttl);items=[];seen=set()
        for r in rows:
            rid=get_field(r,self.cfg['id_field']);name=get_field(r,self.cfg['name_field']);state=get_field(r,self.cfg['state_field'])
            if not isinstance(rid,(str,int)) or isinstance(rid,bool) or not str(rid).strip() or not isinstance(name,str) or not name.strip():raise ValueError('invalid product identity in custom JSON')
            uid=self.rule_id+':'+str(rid);key=self.merchant+':custom:'+digest(uid)
            if key in seen:raise ValueError('duplicate custom product ID')
            seen.add(key);state_key=str(state).lower() if isinstance(state,(str,bool,int)) else ''
            st=self.status_map.get(state_key,'unknown')
            ts=unix(get_field(r,self.cfg['timestamp_field'])) if self.cfg.get('timestamp_field') else direct if self.cfg.get('direct_freshness') is True else None
            if not fresh(ts,now,ttl):st='unknown'
            def field(k):
                v=get_field(r,self.cfg.get(k+'_field',''));return str(v)[:800] if isinstance(v,(str,int,float)) and not isinstance(v,bool) else ''
            url=field('url');url=self.e.core.clean_url(url) if allowed_url(url,self.hosts) else ''
            item=dict(id=key,merchant=self.merchant,pid='',name=name[:200],region=field('region'),price=field('price'),specs=field('specs'),traffic=field('traffic'),route=field('route'),kind='unclassified',source=self.url,url=url,note='Operator-reviewed public JSON mapping; separate source identity.')
            items.append((item,uid,st,ts))
        with self.e.core.db(write=True) as c:
            for item,uid,st,ts in items:self.e.ingest(c,self.name,item,self.merchant+':'+uid,st,ts,now,ttl=ttl,record_quote=True)
        valid=sum(st!='unknown' for _,_,st,_ in items)
        if not valid:raise ValueError(f'{len(items)} catalogue rows; no validated stock timestamps or states')
        return f'{valid}/{len(items)} 个有效库存'
