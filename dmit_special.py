"""Bounded public third-party DMIT snapshots; never fetch merchant checkout URLs."""
import datetime as dt
import re
import time
import urllib.parse
import urllib.robotparser
from inventory import Adapter, FetchError, env_int, fresh
from discovery import Tree, CHALLENGE
from radar_contract import resolve_alias

SOURCES={
    'dmitea':('https://stock.dmitea.com/',900),
    'dmitqixi':('https://stock.qixi.me/?region=special',900),
    'dmitding':('https://vpsding.com/dmit/',360),
}
# Public labels are separately pinned to reviewed official identity. Hashes are
# DMITea identifiers, not merchant PIDs. Never bind a similar-looking new SKU.
SPECIAL={
 '587bce30':('183','洛杉矶 Pro Wee'),
 '55cda562':('186','洛杉矶 Pro Malibu'),
 'c7705eb8':('182','洛杉矶 Pro PalmSpring'),
 'c82a043c':('181','洛杉矶 Pro Irvine'),
 'f2312182':('217','香港 Pro 旺角'),
 '0f8c3567':('233','香港 Pro 荃湾'),
 '6e4276bb':('178','香港 Pro 维多利亚'),
 '73b3893d':('187','香港 Pro 落马洲'),
 'e5d0d409':('179','日本 Pro 品川'),
 '3314d516':('231','洛杉矶 EB Intro'),
 '73372a5d':('188','洛杉矶 EB Wee'),
 '9ca69fff':('218','洛杉矶 EB Corona'),
 'a20d0092':('219','洛杉矶 EB Fontana'),
}
NAMES={'183':'LAX.Pro.WEE','186':'LAX.Pro.MALIBU','182':'LAX.Pro.PalmSpring',
 '181':'LAX.Pro.Irvine','217':'HKG.Pro.MongKok','233':'HKG.Pro.Tsuenwan',
 '178':'HKG.Pro.Victoria','187':'HKG.Pro.Lokmachau','179':'TYO.Pro.Shinagawa',
 '231':'LAX.EB.INTRO','188':'LAX.EB.WEE','218':'LAX.EB.CORONA','219':'LAX.EB.FONTANA'}
CST=dt.timezone(dt.timedelta(hours=8))
DATE=re.compile(r'\b20\d\d-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?\b')
def model(s):
    return re.sub(r'[^a-z0-9.]','',str(s).casefold()).replace('shinawaga','shinagawa')
def stamp(s):
    m=DATE.fullmatch(s.strip())
    if not m:return None
    try:
        v=dt.datetime.fromisoformat(m.group().replace('Z','+00:00'))
        return int((v if v.tzinfo else v.replace(tzinfo=CST)).timestamp())
    except ValueError:return None
def state(s):
    s=re.sub(r'^[^\w\u4e00-\u9fff]+','',s.strip())
    return {'有货':'in','库存充足':'in','in stock':'in','缺货':'out','无货':'out','售罄':'out','已售罄':'out','out of stock':'out','sold out':'out'}.get(s.casefold(),'unknown')
def rows(html):
    root=Tree(html).root
    if CHALLENGE.search(root.text()[:6000]):raise ValueError('source challenge')
    for row in root.walk():
        if row.tag!='tr':continue
        cells=[n for n in row.walk() if n.tag=='td']
        if cells:yield row,cells,[c.text() for c in cells]
def official_pid(row):
    found=set()
    for a in row.walk():
        if a.tag!='a':continue
        try:
            u=urllib.parse.urlsplit(a.attrs.get('href') or '')
            if u.scheme!='https' or u.hostname not in ('dmit.io','www.dmit.io') or u.username or u.password or u.port not in (None,443) or u.path not in ('/aff.php','/cart.php'):continue
            q=urllib.parse.parse_qs(u.query);pid=q.get('pid',[])
            if len(pid)==1 and pid[0].isdigit():found.add(pid[0])
        except ValueError:continue
    return next(iter(found)) if len(found)==1 else None

def ding_snapshot_time(html,entries):
    # VPSding explicitly reports a Beijing-time catalogue update and describes
    # a batch inventory poll. Accept that timestamp only for a complete snapshot
    # with a matching reported count and a unique official PID per product.
    text=Tree(html).root.text()
    update=re.findall(r'数据更新于\s*(20\d\d-\d\d-\d\d\s+\d\d:\d\d(?::\d\d)?)\s*[（(]北京时间[）)]',text)
    counts=re.findall(r'现收录\s*(\d+)\s*款套餐',text)
    pids=[official_pid(row) for row,_,_ in entries]
    if len(update)!=1 or len(counts)!=1 or not re.search(r'约每\s*2\s*分钟检查一次',text):return None
    if int(counts[0])!=len(pids) or None in pids or len(set(pids))!=len(pids):return None
    return stamp(update[0])

def parse(source,html):
    out={};conflicts=set()
    entries=list(rows(html))
    snapshot=ding_snapshot_time(html,entries) if source=='dmitding' else None
    for row,cells,values in entries:
        if source=='dmitea':
            if len(values)<4:continue
            m=re.search(r'\bPID\s*[:：]\s*([a-zA-Z0-9_-]+)',values[0])
            if not m or m.group(1) not in SPECIAL:continue
            uid=m.group(1);pid,label=SPECIAL[uid]
            if not values[0].casefold().startswith(label.casefold()+'-') and not values[0].casefold().startswith(label.casefold()+' '):continue
            st=state(values[1]);ts=stamp(values[3])
        else:
            pid=official_pid(row)
            if pid not in NAMES:continue
            uid=pid
            # Match an exact model cell or its first line, not substring.
            if not any(re.search(r'(?<![\w.])'+re.escape(NAMES[pid])+r'(?![\w.])',v,re.I) for v in values):continue
            states={state(v) for v in values}-{'unknown'}
            st=next(iter(states)) if len(states)==1 else 'unknown'
            # Neither a page footer nor relative "just now" is an item clock.
            # Use only an explicit product-cell time. Otherwise catalogue only.
            ts=next((t for t in (stamp(v) for v in values) if t),None) or snapshot
        item=(pid,uid,st,ts)
        if pid in out and out[pid]!=item:conflicts.add(pid)
        out[pid]=item
    return [x for k,x in sorted(out.items()) if k not in conflicts]

class DmitSpecial(Adapter):
    def __init__(self,e,name):
        super().__init__(e,name,env_int({'dmitea':'DMITEA_INTERVAL','dmitqixi':'DMITQIXI_INTERVAL','dmitding':'DMITDING_INTERVAL'}[name]))
        self.url,self.ttl=SOURCES[name];self.host=urllib.parse.urlsplit(self.url).hostname
        self.robots_until=0
    def robots(self):
        if time.monotonic()<self.robots_until:return
        from inventory import UA
        try:
            code,h,body,final=self.e.client.get('https://'+self.host+'/robots.txt',{'Accept':'text/plain'},allowed_hosts={self.host},timeout=15)
        except FetchError as ex:
            if str(ex) not in ('HTTP 404','HTTP 410'):raise
            code=404
        if code==200:
            parser=urllib.robotparser.RobotFileParser();parser.parse(body.decode('utf-8','replace').splitlines())
            if not parser.can_fetch(UA,self.url):raise FetchError('source robots policy disallows polling',3600)
            delay=parser.crawl_delay(UA) or parser.crawl_delay('*') or 0
            if delay>self.interval:self.interval=delay
        elif code not in (404,410):raise FetchError('source robots policy unavailable',900)
        self.robots_until=time.monotonic()+86400
    def candidates(self):
        out={}
        for p in self.e.products(merchant='dmit'):
            if p.get('kind')!='special' or not str(p.get('pid','')).isdigit():continue
            pid=str(p['pid'])
            if pid not in out:out[pid]=p
            else:out[pid]=None  # ambiguous identities must not be guessed
        return {k:v for k,v in out.items() if v is not None}
    def snapshot(self):
        self.robots()
        code,h,body,final=self.e.client.get(self.url,{'Accept':'text/html'},allowed_hosts={self.host},timeout=20)
        if code!=200:raise ValueError('unexpected source response')
        parsed=parse(self.name,body.decode('utf-8','replace'))
        if not parsed:raise ValueError('no exact special product rows')
        candidates=self.candidates();now=int(time.time());matched=valid=0
        with self.e.core.db(write=True) as c:
            for pid,uid,st,ts in parsed:
                p=candidates.get(pid)
                if not p or model(p['name'])!=model(NAMES[pid]):continue
                matched+=1
                if st not in ('in','out') or not fresh(ts,now,self.ttl):
                    self.e.check_product(c,p['id'],self.name,'missing_observation_time' if ts is None else 'expired_observation' if st in ('in','out') else 'no_explicit_stock_signal',now,ts)
                    continue
                self.e.ingest(c,self.name,p,uid,st,ts,now,ttl=self.ttl,record_quote=False,time_basis='source_snapshot' if self.name=='dmitding' else 'product_observation')
                valid+=1
        if not matched:raise ValueError('no matching special product identity')
        if not valid:raise ValueError(f'{matched} 个匹配，缺少有效库存时间或库存信号')
        return f'{matched} 个匹配；{valid} 个有效库存；{matched-valid} 个仅目录或过期（非实时）'
