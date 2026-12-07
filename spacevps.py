"""Documented, attributed SpaceVPS public API, scoped to unresolved merchants.
Never infer inventory from a catalog entry or the local receipt time.
"""
import collections, hashlib, json, re, time, urllib.parse
from inventory import Adapter, env_int, fresh, unix
from registry import REGISTRY, hosts_for
from catalog_quality import region_value, non_vps
from catalog_display import structured_spec, product_specs
from features import price_fields
from discovery import product_link

BASE='https://spacevps.cc/api/machines.json'
DOC='https://spacevps.cc/api'
TARGETS=('evoxt','lightlayer','lisahost','vmrack')
TTL=900

def text(v):
    return ' '.join(v.split())[:500] if isinstance(v,str) else ''

def signature(row):
    # Exact name + region + original currency/price/cycle; no fuzzy model match.
    p=price_fields(row.get('price'))
    region=region_value(row.get('region'))
    name=text(row.get('name')).casefold()
    if not (name and region and p):return None
    return (row['merchant'],name,region.casefold(),p['currency'],p['amount'],p['cycle'])

def parse(raw, merchant, now):
    if merchant not in TARGETS or merchant not in REGISTRY:raise ValueError('unsupported SpaceVPS target')
    if not isinstance(raw,dict) or not isinstance(raw.get('items'),list):raise ValueError('invalid SpaceVPS response')
    stamp=unix(raw.get('stockUpdatedAt'))
    rows=[]
    for r in raw['items']:
        if not isinstance(r,dict) or r.get('provider')!=merchant:raise ValueError('unexpected provider')
        name=text(r.get('name'));region=text(r.get('region'));line=text(r.get('line'))
        if not name or not region or not line or non_vps({'merchant':merchant,'name':name,'category':line}):continue
        amount=r.get('price')
        price=f"{text(r.get('currency'))} {amount} {text(r.get('cycle'))}" if isinstance(amount,(int,float)) and not isinstance(amount,bool) else ''
        spec=structured_spec({'cpu':r.get('cpuCores'),'ram_mb':r['ramGb']*1024 if isinstance(r.get('ramGb'),(int,float)) and not isinstance(r.get('ramGb'),bool) else None,'disk_gb':r.get('diskGb'),'port_mbps':r.get('bandwidthMbps'),'traffic_gb':r.get('trafficGb'),'traffic_unlimited':r.get('trafficUnlimited') is True})
        desc=' / '.join(text(r.get(k)) for k in ('cpu','ram','disk') if text(r.get(k)))
        traffic=' / '.join(text(r.get(k)) for k in ('traffic','bandwidth') if text(r.get(k)))
        source='https://spacevps.cc/review/'+merchant
        # Use a merchant-owned exact URL only if one is actually present.
        link=None
        for k in ('url','buyUrl','purchaseUrl','orderUrl'):
            if isinstance(r.get(k),str):
                link=product_link(r[k],merchant,hosts_for(merchant))
                if link:break
        key='|'.join([merchant,line,name,region,text(r.get('currency')),text(r.get('cycle'))])
        uid=hashlib.sha256(key.encode()).hexdigest()[:24]
        item={'id':link[0] if link else merchant+':spacevps:'+uid,'merchant':merchant,'pid':link[1] if link else '', 'name':name,'region':region_value(region),'price':price,'kind':'unclassified','specs':desc,'traffic':traffic,'spec_structured':spec,'url':link[2] if link else '', 'source':source,'spacevps_key':uid,'category':line,'note':'星空 VPS 公开目录；库存为上游快照，不代表即时直连。'}
        st=r.get('stock') if r.get('stock') in ('in','out') and fresh(stamp,now,TTL) else 'unknown'
        rows.append((item,uid,st,stamp if st!='unknown' else None))
    return rows

def fetch_rows(client, merchant, now=None):
    rows=[];offset=0;stamp=None;total=None
    for _ in range(12):
        url=BASE+'?'+urllib.parse.urlencode({'provider':merchant,'limit':200,'offset':offset})
        code,_,raw=client.json(url,timeout=18)
        if code!=200 or not isinstance(raw,dict):raise ValueError('SpaceVPS unavailable')
        batch=raw.get('items');count=raw.get('total')
        if not isinstance(batch,list) or type(count) is not int or count<0 or count>2400 or raw.get('offset')!=offset:raise ValueError('invalid pagination')
        current=raw.get('stockUpdatedAt')
        if total is None:total=count;stamp=current
        elif total!=count or stamp!=current:raise ValueError('snapshot changed while paging')
        rows.extend(parse(raw,merchant,int(time.time()) if now is None else now))
        offset+=len(batch)
        if offset==total:break
        if not batch or offset>total:raise ValueError('incomplete snapshot')
    else:raise ValueError('pagination limit exceeded')
    counts=collections.Counter(x[1] for x in rows)
    ids=collections.Counter(x[0]['id'] for x in rows)
    return [x for x in rows if counts[x[1]]==1 and ids[x[0]['id']]==1]

def apply_rows(engine,c,rows,now):
    merchant=rows[0][0]['merchant'] if rows else None
    existing=[json.loads(r[0]) for r in c.execute("SELECT payload FROM products WHERE json_extract(payload,'$.merchant')=?",(merchant,))]
    by_id={p['id']:p for p in existing}
    by_sig=collections.defaultdict(list)
    for p in existing:
        sig=signature(p)
        if sig and p.get('kind')!='historical':by_sig[sig].append(p)
    counts=collections.Counter(signature(x[0]) for x in rows)
    verified=updated=0;seen=set()
    for item,uid,state,ts in rows:
        sig=signature(item)
        matches=by_sig.get(sig,[]) if sig and counts[sig]==1 else []
        exact=by_id.get(item['id'])
        old=exact or (matches[0] if len(matches)==1 else None)
        if old and old.get('kind')=='historical':continue
        if old and exact and sig and signature(old) and signature(old)!=sig and not item.get('pid'):continue
        if old:
            # Explicit PID identity wins only when billing/location do not conflict.
            if item.get('pid') and old.get('pid') and str(item['pid'])!=str(old['pid']):continue
            if item.get('pid') and old.get('region') and region_value(old['region']).casefold()!=item['region'].casefold():continue
            if item.get('pid') and price_fields(old.get('price')) and price_fields(item.get('price')) and price_fields(old['price'])!=price_fields(item['price']):continue
            item=dict(item,id=old['id'],pid=old.get('pid',''))
        elif state=='unknown' and not (item['merchant']=='lisahost' and item.get('pid') and item.get('url')):
            continue
        elif not sig and not (item.get('pid') and item.get('url')):
            continue
        # Catalogue-only rows enrich existing products. Exact LisaHost PIDs also
        # seed official probes; importing their metadata does not prove stock.
        # The low-priority observation is never eligible for instant alerts.
        source='catalog' if state=='unknown' else 'spacevps'
        upstream='spacevps:'+uid if source=='catalog' else uid
        key=engine.identity(c,source,item,upstream)
        if old and key!=old['id']:continue
        engine.ingest(c,source,item,upstream,state,ts,now,ttl=TTL,notify=False,record_quote=False)
        if state!='unknown':seen.add(key)
        updated+=1
        verified+=int(state!='unknown')
    return verified,updated,seen

class SpaceVPS(Adapter):
    def __init__(self,e):
        super().__init__(e,'spacevps',env_int('SPACEVPS_INTERVAL',300,120))
        self.targets=[m for m in TARGETS if m in REGISTRY and m not in e.config.get('disabled_merchants',[])]
    def snapshot(self):
        valid=total=0;failures=0
        for m in self.targets:
            if self.e.stop.is_set():break
            try:
                rows=fetch_rows(self.e.client,m);now=int(time.time())
                with self.e.core.db(write=True) as c:
                    n,k,seen=apply_rows(self.e,c,rows,now)
                    # Reconcile only this merchant after a successful complete response.
                    for r in c.execute("SELECT o.product,o.observed FROM observations o JOIN products p ON p.id=o.product WHERE o.source='spacevps' AND json_extract(p.payload,'$.merchant')=?",(m,)).fetchall():
                        if r['product'] not in seen and r['observed']<now:
                            c.execute("UPDATE observations SET status='unknown',received=? WHERE product=? AND source='spacevps'",(now,r['product']))
                total+=k;valid+=n
                self.e.health('spacevps.merchant.'+m,'ok' if n else 'standby',f'{n} 条明确库存 / {len(rows)} 条目录；{k} 条绑定或更新')
            except Exception as ex:
                failures+=1
                self.e.health('spacevps.merchant.'+m,'error',f'{type(ex).__name__}: {ex}')
            if self.e.stop.wait(1):break
        if failures==len(self.targets) and self.targets:raise ValueError('all SpaceVPS requests failed')
        return f'{valid} 条有效上游快照，{total} 条匹配或补充，{failures} 个来源失败'
