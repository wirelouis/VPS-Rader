"""Optional, attributed private-reading adapter for Buhuole's documented GET APIs.
Hourly snapshots are not real-time restock events; this adapter never sends alerts.
No third-party catalogue is bundled with the software. Enable only for permitted use.
"""
import hashlib
import json
import re
import time
import urllib.parse

from inventory import Adapter, env_int, fresh, unix
from collections import Counter, defaultdict
from registry import REGISTRY, RETIRED, hosts_for

CATALOG='https://www.buhuole.com/vps-catalog.json'
SNAPSHOT='https://vps.buhuole.com/api/vps-stock'
DOC='https://www.buhuole.com/api-docs'
DEFAULT_TARGETS=('vmrack','nosla','spartanhost')
PROVIDERS={'VMRack':'vmrack','Akile':'akile','BuyVM':'buyvm','Nosla':'nosla','SpartanHost（斯巴达）':'spartanhost'}
TTL=5400


def read_text(x,limit=800):
    return ' '.join(x.split())[:limit] if isinstance(x,str) else ''


def catalog_url(value):
    if isinstance(value,str):
        u=urllib.parse.urlsplit(value)
        if u.scheme=='https' and u.hostname in ('www.buhuole.com','buhuole.com') and u.path.startswith('/vps/') and not u.username and not u.password and u.port in (None,443):
            return value
    return CATALOG


def parse(catalog, snapshot, now, core, selected):
    if not isinstance(catalog,dict) or catalog.get('version')!=1 or not isinstance(catalog.get('products'),list):
        raise ValueError('unsupported supplemental catalogue version')
    if not isinstance(snapshot,dict) or snapshot.get('version')!=1 or not isinstance(snapshot.get('products'),dict):
        raise ValueError('unsupported supplemental stock contract')
    snap=unix(snapshot.get('snapshotAt'));pub=unix(snapshot.get('publishedAt'))
    if not fresh(snap,now,7200) or not fresh(pub,now,7200) or pub<snap-300:
        raise ValueError('supplemental snapshot expired or invalid')
    records=catalog['products'];observations=snapshot['products']
    if not records or len(records)>10000 or len(observations)>10000:
        raise ValueError('unexpected supplemental catalogue size')
    seen=set();out=[]
    for r in records:
        if not isinstance(r,dict):raise ValueError('invalid catalogue record')
        provider=read_text(r.get('provider'),120);merchant=PROVIDERS.get(provider,core.merchant(provider))
        if merchant not in selected or merchant not in REGISTRY:continue
        key=r.get('key');name=read_text(r.get('model'),200)
        if not isinstance(key,str) or not key.strip() or len(key)>300 or not name or key in seen:raise ValueError('missing or duplicate supplemental product key')
        seen.add(key);o=observations.get(key)
        # Buhuole's public contract already incorporates source health and identity
        # validation into stock/unknown. Do not infer sourceId from colon-separated keys.
        # Independently validate the published timestamp and the row's observedAt.
        state='unknown';ts=None
        if isinstance(o,dict) and o.get('stock') in ('in','out') and not o.get('archived') and not o.get('unknownReason'):
            observed=unix(o.get('observedAt'))
            if fresh(observed,now,TTL) and observed<=snap+5:
                state=o['stock'];ts=observed
        url=core.clean_url(r.get('url'),merchant)
        if url and urllib.parse.urlsplit(url).hostname not in hosts_for(merchant):url=''
        if url and merchant=='nosla':
            u=urllib.parse.urlsplit(url)
            url=urllib.parse.urlunsplit(('https',u.netloc,u.path,urllib.parse.urlencode([(k,v) for k,v in urllib.parse.parse_qsl(u.query) if k in ('group_id','package_id','pricing_id') and v.isdigit()]),''))
        item=dict(id=merchant+':buhuole:'+hashlib.sha256(key.encode()).hexdigest()[:24],merchant=merchant,pid='',name=name,region=read_text(r.get('city'),120) or read_text(r.get('region'),80),price=read_text(r.get('price'),200),specs=read_text(r.get('specs')),traffic=' / '.join(x for x in (read_text(r.get('bandwidth'),120),read_text(r.get('traffic'),160)) if x),route=read_text(r.get('route'),200),kind='unclassified',url=url,source=catalog_url(r.get('catalogUrl')),supplement_key=key,note='补货了 · 小时级快照；价格为收录资料，不是即时成交报价；不产生实时补货通知。')
        out.append((item,key,state,ts))
    if not out:raise ValueError('no selected supplemental products found')
    return out

def bind_exact_product_links(rows,c):
    """Bind only unique, exact official product identities. Never split opaque
    supplement keys or infer identity from a common name, group, or checkout price.
    Existing bindings remain stable; conflicting variants stay source-local.
    """
    from discovery import product_link
    from features import price_fields
    from catalog_quality import region_value
    from discovery import digest
    from catalog_display import product_specs
    candidates=[]
    for item,key,state,ts in rows:
        link=product_link(item['url'],item['merchant'],hosts_for(item['merchant'])) if item.get('url') else None
        # NoSLA exposes unique package names within an exact published
        # group. Reuse only a currently recorded exact group/name identity;
        # never merge by a similar model, unknown opaque key, or billing term.
        if not link and item['merchant']=='nosla' and item.get('url'):
            u=urllib.parse.urlsplit(item['url']);q=dict(urllib.parse.parse_qsl(u.query))
            if u.hostname=='ccp.nosla.cloud' and re.fullmatch(r'/order/main/packages/[A-Za-z0-9_-]+/?',u.path) and q.get('group_id','').isdigit():
                # A Blesta group URL in the supplement can correspond to an
                # official package-ID row, not just the older name-hash row.
                # Match one exact group/name and compatible complete resources.
                matches=[]
                incoming=product_specs(item,include_reference=False)
                for candidate in c.execute("SELECT id,payload FROM products WHERE json_extract(payload,'$.merchant')='nosla'"):
                    if not candidate['id'].startswith(('nosla:official:','nosla:package:')):continue
                    old=json.loads(candidate['payload'])
                    if old.get('name')!=item['name'] or old.get('kind')=='historical':continue
                    target=urllib.parse.urlsplit(old.get('url') or '')
                    target_q=dict(urllib.parse.parse_qsl(target.query))
                    if target.scheme!='https' or target.hostname!='ccp.nosla.cloud' or target.path.rstrip('/')!=u.path.rstrip('/') or target_q.get('group_id')!=q['group_id']:continue
                    p=product_specs(old,include_reference=False)
                    if not all(p[k] is not None and incoming[k] is not None and p[k]==incoming[k] for k in ('cpu','ram_mb','disk_gb')):continue
                    if any(p.get(k) is not None and incoming.get(k) is not None and p[k]!=incoming[k] for k in ('bandwidth_mbps','traffic_gb')):continue
                    matches.append((candidate['id'],'',old['url']))
                if len(matches)==1:link=matches[0]
        candidates.append(link)
    counts=Counter(link[0] for link in candidates if link)
    result=[]
    for (item,key,state,ts),link in zip(rows,candidates):
        if link and counts[link[0]]==1:
            existing=c.execute('SELECT payload FROM products WHERE id=?',(link[0],)).fetchone()
            conflict=False
            if existing:
                old=json.loads(existing[0])
                a,b=price_fields(old.get('price')),price_fields(item.get('price'))
                r1,r2=region_value(old.get('region')),region_value(item.get('region'))
                conflict=(old.get('merchant')!=item['merchant'] or old.get('kind')=='historical' or bool(a and b and a!=b) or bool(r1 and r2 and r1!=r2))
            if not conflict:
                item=dict(item,id=link[0],pid=link[1],url=link[2])
        result.append((item,key,state,ts))
    return result


def merge_nosla_exact(e,c,item,upstream,now):
    """Safe migration for a previously imported duplicate. The normal binding
    function has already matched a unique group/name/hardware identity.
    Preserve events, subscriptions, aliases and source observation timestamps.
    """
    from catalog_display import product_specs
    from features import price_fields
    target=item.get('id','')
    if item.get('merchant')!='nosla' or not target.startswith(('nosla:official:','nosla:package:')):return False
    old=c.execute("SELECT product FROM source_ids WHERE source='buhuole' AND upstream=?",(upstream,)).fetchone()
    if not old or old[0]==target or not old[0].startswith('nosla:buhuole:'):return False
    origin=old[0]
    a=c.execute('SELECT payload FROM products WHERE id=?',(origin,)).fetchone()
    b=c.execute('SELECT payload FROM products WHERE id=?',(target,)).fetchone()
    if not a or not b:return False
    a=json.loads(a[0]);b=json.loads(b[0])
    def group(p):
        u=urllib.parse.urlsplit(p.get('url') or '');q=dict(urllib.parse.parse_qsl(u.query))
        if u.scheme!='https' or u.hostname!='ccp.nosla.cloud' or not q.get('group_id','').isdigit():return None
        return u.path.rstrip('/'),q['group_id']
    if a.get('merchant')!='nosla' or b.get('merchant')!='nosla' or a.get('name')!=b.get('name') or a.get('name')!=item.get('name') or not group(a) or group(a)!=group(b):return False
    specs=[product_specs(p,include_reference=False) for p in (a,b,item)]
    for field in ('cpu','ram_mb','disk_gb','bandwidth_mbps','traffic_gb'):
        if any(s.get(field) is None for s in specs) or len({s[field] for s in specs})!=1:return False
    prices=[price_fields(p.get('price')) for p in (a,b,item) if price_fields(p.get('price'))]
    if prices and any(x!=prices[0] for x in prices):return False
    mappings=c.execute('SELECT source,upstream FROM source_ids WHERE product=?',(origin,)).fetchall()
    bindings=e.config.get('bindings',{})
    if any(m['source'] not in ('catalog','buhuole') or m['source']+':'+m['upstream'] in bindings for m in mappings) or origin in bindings.values() or target in bindings.values():return False
    if c.execute("SELECT 1 FROM source_ids WHERE product=? AND source='buhuole' AND upstream<>?",(target,upstream)).fetchone():return False
    # Do not arbitrate conflicting observations from a shared source.
    for o in c.execute('SELECT * FROM observations WHERE product=?',(origin,)).fetchall():
        dest=c.execute('SELECT * FROM observations WHERE product=? AND source=?',(target,o['source'])).fetchone()
        if dest and (dest['status']!=o['status'] or dest['observed']!=o['observed']):return False
    # Quotes are source-specific, and an existing collision is ambiguous.
    if c.execute('SELECT 1 FROM quotes a JOIN quotes b ON a.source=b.source WHERE a.product=? AND b.product=?',(origin,target)).fetchone():return False
    for k,v in a.items():
        if k not in ('id','url','pid') and v and not b.get(k):b[k]=v
    c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(b,ensure_ascii=False),target))
    c.execute('INSERT OR IGNORE INTO subs SELECT chat,? FROM subs WHERE product=?',(target,origin))
    c.execute('DELETE FROM subs WHERE product=?',(origin,))
    c.execute('UPDATE events SET product=? WHERE product=?',(target,origin))
    c.execute('UPDATE price_history SET product=? WHERE product=?',(target,origin))
    c.execute('UPDATE quotes SET product=? WHERE product=?',(target,origin))
    c.execute('UPDATE source_ids SET product=? WHERE product=?',(target,origin))
    for table in ('observations','product_checks'):
        c.execute(f'UPDATE OR IGNORE {table} SET product=? WHERE product=?',(target,origin))
        c.execute(f'DELETE FROM {table} WHERE product=?',(origin,))
    c.execute('DELETE FROM pending WHERE product=?',(origin,))
    c.execute('UPDATE product_aliases SET product=? WHERE product=?',(target,origin))
    c.execute('INSERT OR REPLACE INTO product_aliases VALUES(?,?,?)',(origin,e.core.token_for(origin),target))
    e.move_stock_reference(c,origin,target)
    c.execute('DELETE FROM products WHERE id=?',(origin,))
    return True

class Buhuole(Adapter):
    def __init__(self,e):
        super().__init__(e,'buhuole',env_int('BUHUOLE_INTERVAL',600,300))
        selected=e.config.get('buhuole_merchants',list(DEFAULT_TARGETS))
        if isinstance(selected,list):selected=[x for x in selected if not isinstance(x,str) or x not in RETIRED]
        if not isinstance(selected,list) or not all(isinstance(x,str) and x in REGISTRY for x in selected):
            raise ValueError('buhuole_merchants must contain registered merchant IDs')
        self.selected=set(selected)
        self.catalog=None;self.catalog_at=0
    def snapshot(self):
        now=int(time.time())
        if self.catalog is None or now-self.catalog_at>=3600:
            code,_,catalog=self.e.client.json(CATALOG)
            if code!=200:raise ValueError('supplemental catalogue unavailable')
            self.catalog=catalog;self.catalog_at=now
        code,_,snapshot=self.e.client.json(SNAPSHOT)
        if code!=200:raise ValueError('supplemental snapshot unavailable')
        now=int(time.time());rows=parse(self.catalog,snapshot,now,self.e.core,self.selected);valid=0;seen=set()
        per=defaultdict(Counter)
        with self.e.core.db(write=True) as c:
            rows=bind_exact_product_links(rows,c)
            for item,key,state,ts in rows:
                merge_nosla_exact(self.e,c,item,key,now)
                canonical=self.e.identity(c,self.name,item,key);seen.add(canonical)
                # Do not inflate pending inventory with supplemental-only unknown rows.
                if state=='unknown' and not c.execute('SELECT 1 FROM products WHERE id=?',(canonical,)).fetchone():
                    per[item['merchant']]['products']+=1
                    continue
                self.e.ingest(c,self.name,item,key,state,ts,now,ttl=TTL,notify=False,record_quote=False,check_reason='supplement_unverified' if state=='unknown' else 'ok')
                valid+=int(state in ('in','out'))
                per[item['merchant']]['products']+=1
                per[item['merchant']]['verified']+=int(state in ('in','out'))
            # Disappeared records are unknown, never inferred sold out.
            self.e.reconcile_snapshot(c,self.name,seen,now)
        for merchant in sorted(self.selected):
            stats=per[merchant]
            self.e.health('buhuole.merchant.'+merchant,'ok' if stats['verified'] else 'standby',f"{stats['verified']}/{stats['products']} 条有效小时级库存")
        if not valid:raise ValueError('no recent supplemental inventory')
        return f'{valid}/{len(rows)} 条有效小时级库存；不参与实时补货推送'
