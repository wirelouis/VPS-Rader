"""Conservative repair of orphaned product identities and targeted stock gaps.

No catalogue expansion or synthetic inventory from this bounded supplemental
source. Products with fresh aggregate stock are never probed. Verified returns
to sale can trigger the same deduplicated notification as other sources.
"""
import json
import logging
import radar_time as rt
import radar_config as policy
import re
import time
import urllib.parse
from collections import defaultdict

from inventory import Adapter, fresh, env_bool, env_int, whmcs_state, reviewed_unlisted_checkout, fetch_error_detail
from registry import AGGREGATE_STOCK_ONLY, REGISTRY, hosts_for, RETIRED
from catalog_display import product_specs
from catalog_quality import region_value,classify_promotion,reviewed_archive_id,is_special
from features import price_fields

LOG = logging.getLogger(__name__)
INTERVAL = policy.GAP_INTERVAL
TTL = policy.GAP_TTL
BATCH = policy.GAP_BATCH


def name_key(row):
    return ' '.join(str(row.get('name') or '').split()).casefold()


def product_key(row):
    from discovery import product_link
    return product_link(row.get('url') or '', row['merchant'], hosts_for(row['merchant']))


def compatible(a, b, require_resources=False):
    """Exact identity evidence must also survive specification/price conflicts."""
    if a.get('merchant') != b.get('merchant'):
        return False
    if a.get('pid') and b.get('pid') and str(a['pid']) != str(b['pid']):
        return False
    ra, rb = region_value(a.get('region')), region_value(b.get('region'))
    if ra and rb and ra != rb:
        return False
    sa, sb = (product_specs(p, include_reference=False) for p in (a, b))
    fields = ('cpu', 'ram_mb', 'disk_gb', 'bandwidth_mbps', 'traffic_gb')
    for k in fields:
        if sa.get(k) is not None and sb.get(k) is not None and sa[k] != sb[k]:
            return False
    if (sa.get('traffic_unlimited') and sb.get('traffic_gb') is not None
            or sb.get('traffic_unlimited') and sa.get('traffic_gb') is not None):
        return False
    pa, pb = price_fields(a.get('price')), price_fields(b.get('price'))
    if pa and pb and pa != pb:
        return False
    if require_resources:
        if not all(sa.get(k) is not None and sa[k] == sb.get(k) for k in fields[:3]):
            return False
        # For a name-based GreenCloud match require further independent evidence.
        if not (pa and pa == pb or all(sa.get(k) is not None and sa[k] == sb.get(k) for k in fields[3:])):
            return False
    return True


def merge_existing(e, c, origin, target, now, allowed_sources, reviewed_pid=False, reviewed_offer=False, resume_source=None):
    """Retain canonical live identity and timestamps; refuse disputed migrations."""
    if origin == target:
        return False
    bindings = e.config.get('bindings', {})
    if origin in bindings.values() or target in bindings.values():
        return False
    a = c.execute('SELECT payload FROM products WHERE id=?', (origin,)).fetchone()
    b = c.execute('SELECT payload FROM products WHERE id=?', (target,)).fetchone()
    if not a or not b:
        return False
    a, b = json.loads(a[0]), json.loads(b[0])
    if reviewed_offer:
        from inventory import VMRack
        reviewed_offer=bool(a.get('merchant')==b.get('merchant')=='vmrack' and VMRack.identity_key(a)==VMRack.identity_key(b))
    if not compatible(a, b) and not reviewed_offer and not (reviewed_pid and a.get('merchant')==b.get('merchant')=='dmit' and a.get('pid') and a.get('pid')==b.get('pid')):
        return False
    mappings = c.execute('SELECT source,upstream FROM source_ids WHERE product=?', (origin,)).fetchall()
    if any(m['source'] not in allowed_sources or m['source']+':'+m['upstream'] in bindings for m in mappings):
        return False
    # A second live identity in the same upstream must never silently collapse.
    for m in mappings:
        if m['source'] not in ('catalog', 'official', 'detail', 'whmcs', 'gap') and not (reviewed_offer and m['source']=='vmrack') and c.execute(
                'SELECT 1 FROM source_ids WHERE product=? AND source=? AND upstream<>?',
                (target, m['source'], m['upstream'])).fetchone():
            return False
    oldobs = c.execute('SELECT * FROM observations WHERE product=?', (origin,)).fetchall()
    for o in oldobs:
        dest = c.execute('SELECT * FROM observations WHERE product=? AND source=?', (target,o['source'])).fetchone()
        if dest and dest['status'] != o['status'] and (not reviewed_offer or dest['observed']==o['observed']):
            return False
    quotes = c.execute('SELECT * FROM quotes WHERE product=?', (origin,)).fetchall()
    for q in quotes:
        dest = c.execute('SELECT * FROM quotes WHERE product=? AND source=?', (target,q['source'])).fetchone()
        if dest and dest['price'] != q['price'] and (not reviewed_offer or dest['last_seen']==q['last_seen']):
            return False
    # Only a live reconciliation may send a resume notice; startup and
    # metadata migrations continue to be silent.
    resume_chats=set()
    dormant=bool(resume_source and e.dormant_promotion(c,a))
    if dormant:
        resume_chats={r[0] for r in c.execute('SELECT chat FROM subs WHERE product=?',(origin,))}
        if a.get('price'):
            offer=dict(a.get('promotion_offer') or {})
            offer.setdefault('published_price',a['price'])
            a['promotion_offer']=offer
    for k,v in a.items():
        if (not (dormant and k=='price') and k not in ('id','pid','url','name','source','kind','field_evidence','is_special','promotion_evidence')
                and v and not b.get(k)):
            b[k] = v
    field_evidence=dict(b.get('field_evidence') or {})
    for k,v in (a.get('field_evidence') or {}).items():
        av=(a.get('spec_structured') or {}).get(k[5:]) if k.startswith('spec.') else a.get(k)
        bv=(b.get('spec_structured') or {}).get(k[5:]) if k.startswith('spec.') else b.get(k)
        if av==bv and k not in field_evidence:field_evidence[k]=v
    if field_evidence:b['field_evidence']=field_evidence
    b=classify_promotion(b,a)
    c.execute('UPDATE products SET payload=? WHERE id=?', (json.dumps(b,ensure_ascii=False),target))
    c.execute('INSERT OR IGNORE INTO subs SELECT chat,? FROM subs WHERE product=?',(target,origin))
    c.execute('DELETE FROM subs WHERE product=?',(origin,))
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_favorites'").fetchone():
        c.execute('INSERT OR IGNORE INTO account_favorites SELECT chat,? FROM account_favorites WHERE product=?',(target,origin))
        c.execute('DELETE FROM account_favorites WHERE product=?',(origin,))
    c.execute("UPDATE outbox SET sent=1,delivery_state='cancelled',finished_at=? WHERE sent=0 AND event IN (SELECT id FROM events WHERE product=?)",(now,origin))
    c.execute('UPDATE events SET product=? WHERE product=?',(target,origin))
    c.execute('UPDATE price_history SET product=? WHERE product=?',(target,origin))
    for q in quotes:
        dest=c.execute('SELECT * FROM quotes WHERE product=? AND source=?',(target,q['source'])).fetchone()
        c.execute('INSERT OR REPLACE INTO quotes VALUES(?,?,?,?,?)',(target,q['source'],dest['price'] if dest and dest['last_seen']>q['last_seen'] else q['price'],min(q['first_seen'],dest['first_seen']) if dest else q['first_seen'],max(q['last_seen'],dest['last_seen']) if dest else q['last_seen']))
    c.execute('DELETE FROM quotes WHERE product=?',(origin,))
    for o in oldobs:
        dest=c.execute('SELECT * FROM observations WHERE product=? AND source=?',(target,o['source'])).fetchone()
        if not dest or (o['observed'],o['received'])>(dest['observed'],dest['received']):
            c.execute('INSERT OR REPLACE INTO observations VALUES(?,?,?,?,?,?)',(target,o['source'],o['status'],o['observed'],o['received'],o['ttl']))
    for p in c.execute('SELECT * FROM product_checks WHERE product=?',(origin,)).fetchall():
        dest=c.execute('SELECT attempted FROM product_checks WHERE product=? AND source=?',(target,p['source'])).fetchone()
        if not dest or p['attempted']>dest[0]:
            c.execute('INSERT OR REPLACE INTO product_checks VALUES(?,?,?,?,?)',(target,p['source'],p['reason'],p['attempted'],p['observed']))
    for table in ('observations','product_checks','pending'):
        c.execute('DELETE FROM '+table+' WHERE product=?',(origin,))
    c.execute('UPDATE source_ids SET product=? WHERE product=?',(target,origin))
    c.execute('UPDATE product_aliases SET product=? WHERE product=?',(target,origin))
    c.execute('INSERT OR REPLACE INTO product_aliases VALUES(?,?,?)',(origin,e.core.token_for(origin),target))
    e.move_stock_reference(c,origin,target)
    # Preserve the active canonical product, not a retired duplicate lifecycle.
    c.execute('DELETE FROM product_lifecycle WHERE product=?',(origin,))
    c.execute('DELETE FROM lifecycle_restored WHERE product=?',(origin,))
    c.execute('DELETE FROM products WHERE id=?',(origin,))
    if resume_chats:
        current=c.execute('SELECT * FROM observations WHERE product=? AND source=?',(target,resume_source)).fetchone()
        if current and current['status']=='in' and fresh(current['observed'],now,current['ttl']):
            e.notify_dormant_available(c,b,e.winner(c,target,now),now,resume_chats)
    return True


def reconcile_exact_catalogue(e,c,now):
    """Unify exact official links/PIDs across all merchants on startup.
    Retain identity conflicts rather than merge distinct offers. No stock event
    is synthesized; existing sources, histories and aliases are retained.
    """
    groups=defaultdict(list)
    bound=defaultdict(set)
    for row in c.execute('SELECT product,source FROM source_ids'):
        bound[row['product']].add(row['source'])
    for row in c.execute('SELECT id,payload FROM products').fetchall():
        p=json.loads(row['payload'])
        if p['merchant'] in RETIRED:continue
        link=product_key(p)
        if not link:continue
        pid=str(p.get('pid') or '')
        if pid and link[1] and pid!=link[1]:continue
        groups[(p['merchant'],link[0])].append(p)
    merged=0
    for (_,identity),rows in groups.items():
        if len(rows)<2:continue
        # Prefer established numeric/official ID, then existing aggregate binding.
        rows.sort(key=lambda p:(p['id']!=identity,not bool(bound[p['id']]&{'stockping','kunai'}),p['id']))
        target=rows[0]
        for old in rows[1:]:
            reviewed_pid=bool(old.get('merchant')==target.get('merchant')=='dmit' and str(old.get('pid'))==str(target.get('pid'))=='209' and {name_key(old),name_key(target)}<={'hkgebweev2','hkgas3ebwee','hkg.eb.weev2','hkg.as3.eb.wee'})
            if not reviewed_pid and (name_key(old)!=name_key(target) or not compatible(old,target)):continue
            # Two independent upstream SKU IDs from the same source remain distinct.
            if merge_existing(e,c,old['id'],target['id'],now,set(bound[old['id']]),reviewed_pid=reviewed_pid):
                merged+=1
    return merged


def reconcile_666_campaigns(e,c,source,good,seen,now):
    if source!='stockping':return 0
    def family(url,require_variant=False):
        try:
            u=urllib.parse.urlsplit(str(url or ''));q=urllib.parse.parse_qs(u.query)
            m=re.fullmatch(r'/shop/(\d+)/?',u.path)
            if u.scheme!='https' or u.hostname not in ('666clouds.com','www.666clouds.com') or u.username or u.password or u.port not in (None,443) or not m:return None
            if require_variant and (len(q.get('planSubId',[]))!=1 or not q['planSubId'][0].isdigit() or q.get('cycle') not in (['annually'],['year'],['yearly'])):return None
            return m[1]
        except ValueError:return None
    families=defaultdict(list)
    for _,item,upstream in good:
        if item['merchant']=='666clouds':
            key=family(item.get('url'),True)
            if key:families[key].append((item,upstream))
    merged=0
    for r in c.execute("SELECT id,payload FROM products WHERE id LIKE '666clouds:archive:shop-%-annual'").fetchall():
        p=json.loads(r['payload']);offer=p.get('promotion_offer') or {};key=family(offer.get('family_url'))
        candidates=families.get(key,[])
        if len(candidates)!=1:continue
        item,upstream=candidates[0];name=name_key(p);variant=str(offer.get('variant_name') or '').casefold().strip()
        accepted={name}
        if variant:accepted.update(name+sep+variant for sep in (' ',' · ',' - '))
        if name_key(item) not in accepted:continue
        historical=price_fields(offer.get('published_price'));current=price_fields(item.get('price'))
        if not historical or historical.get('cycle')!='year' or current!=historical:continue
        mapping=c.execute('SELECT product FROM source_ids WHERE source=? AND upstream=?',(source,upstream)).fetchone()
        if not mapping or mapping[0] not in seen or mapping[0]==r['id']:continue
        target=mapping[0];o=c.execute('SELECT * FROM observations WHERE product=? AND source=?',(target,source)).fetchone()
        if not o or o['status'] not in ('in','out') or not fresh(o['observed'],now,o['ttl']):continue
        if merge_existing(e,c,r['id'],target,now,{'catalog'},resume_source=source):merged+=1
    return merged


def reconcile_aggregate(e,c,source,good,seen,now,allow_name=True):
    """Resolve previously persisted official slugs only against a complete snapshot."""
    by_name,by_link=defaultdict(list),defaultdict(list)
    for _,item,upstream in good:
        m=item['merchant']
        by_name[(m,name_key(item))].append((item,upstream))
        link=product_key(item)
        if link:by_link[(m,link[0])].append((item,upstream))
    oldrows=c.execute("""SELECT p.id,p.payload FROM products p
        WHERE p.id LIKE '%:official:%' AND NOT EXISTS(
        SELECT 1 FROM source_ids s WHERE s.product=p.id AND s.source IN ('stockping','kunai'))""").fetchall()
    old_names=defaultdict(int)
    for r in oldrows:
        p=json.loads(r['payload']);old_names[(p['merchant'],name_key(p))]+=1
    merged=0
    for r in oldrows:
        p=json.loads(r['payload']);m=p['merchant'];link=product_key(p)
        if m not in AGGREGATE_STOCK_ONLY or m in e.config.get('disabled_merchants',[]) or not link or link[0]!=r['id'] or p.get('pid'):
            continue
        candidates=by_link.get((m,link[0]),[])
        resources=False
        if not candidates and allow_name and m=='greencloud' and old_names[(m,name_key(p))]==1:
            candidates=by_name.get((m,name_key(p)),[])
            resources=True
        if len(candidates)!=1:continue
        item,upstream=candidates[0]
        # Exact provider-controlled FlawlessNode slug is stronger than localized headings.
        exact_flawless=(m=='flawlessnode' and not resources and product_key(item)
                        and product_key(item)[0]==link[0] and classify_promotion(item).get('is_special'))
        if (name_key(p)!=name_key(item) and not exact_flawless) or not compatible(p,item,resources):continue
        if resources:
            candidate_link=product_key(item)
            if not str(item.get('pid') or '').isdigit() or not candidate_link or candidate_link[1]!=str(item['pid']):continue
        mapping=c.execute('SELECT product FROM source_ids WHERE source=? AND upstream=?',(source,upstream)).fetchone()
        if not mapping or mapping[0] not in seen or mapping[0]==r['id']:continue
        target=mapping[0]
        o=c.execute('SELECT * FROM observations WHERE product=? AND source=?',(target,source)).fetchone()
        if not o or o['status'] not in ('in','out') or not fresh(o['observed'],now,o['ttl']):continue
        if resources:
            # A second already-known numeric PID with the same name may
            # represent a historical price or location variant.
            peers=c.execute("SELECT id,payload FROM products WHERE json_extract(payload,'$.merchant')=? AND id<>? AND id<>?",(m,r['id'],target))
            if any(name_key(json.loads(x['payload']))==name_key(p) and json.loads(x['payload']).get('pid') for x in peers):continue
        if merge_existing(e,c,r['id'],target,now,{'catalog','official','detail','whmcs','gap'},resume_source=source):merged+=1
    return (merged+reconcile_reviewed_archives(e,c,source,good,seen,now)
            +reconcile_666_campaigns(e,c,source,good,seen,now)
            +(reconcile_named_promotions(e,c,source,good,seen,now)+reconcile_dormant_archives(e,c,source,good,seen,now) if allow_name else 0))


def reconcile_reviewed_archives(e,c,source,good,seen,now):
    """Link curated historical aliases to exact existing aggregate SKU, without stock replay.

    A known stable PID plus reviewed full title and group is independent identity
    evidence, even when the stock observation is stale. Never use a guessed PID,
    historical price, category alone or fuzzy name to merge an archive.
    """
    if source not in ('stockping','kunai'):return 0
    candidates=defaultdict(list)
    for _,item,upstream in good:
        origin=reviewed_archive_id(item)
        if origin:candidates[origin].append((item,upstream))
    merged=0
    for origin,choices in candidates.items():
        if len(choices)!=1:continue
        item,upstream=choices[0]
        if item['merchant'] in e.config.get('disabled_merchants',[]):continue
        a=c.execute('SELECT payload FROM products WHERE id=?',(origin,)).fetchone()
        mapping=c.execute('SELECT product FROM source_ids WHERE source=? AND upstream=?',(source,upstream)).fetchone()
        if not a or not mapping or mapping[0] not in seen or mapping[0]==origin:continue
        target=mapping[0]
        b=c.execute('SELECT payload FROM products WHERE id=?',(target,)).fetchone()
        if not b:continue
        old,new=json.loads(a[0]),json.loads(b[0])
        if old.get('merchant')!=item['merchant'] or old.get('kind')!='historical' or old.get('pid') or not is_special(old):continue
        if new.get('merchant')!=item['merchant'] or str(new.get('pid') or '')!=str(item['pid']) or not is_special(classify_promotion(new,item)):continue
        if c.execute('SELECT 1 FROM observations WHERE product=?',(origin,)).fetchone() or c.execute('SELECT 1 FROM quotes WHERE product=?',(origin,)).fetchone():continue
        if not compatible(old,new):continue
        if merge_existing(e,c,origin,target,now,{'catalog'},resume_source=source):merged+=1
    return merged


def reconcile_named_promotions(e,c,source,good,seen,now):
    """Only a unique independently named live product at the reviewed billing price can absorb an archive."""
    if source not in ('stockping','kunai'):return 0
    merged=0
    for r in c.execute("SELECT id,payload FROM products WHERE id LIKE '%:archive:%' AND json_type(payload,'$.promotion_offer.match')='object'").fetchall():
        p=json.loads(r['payload']);m=p['merchant'];match=p['promotion_offer']['match']
        if m in e.config.get('disabled_merchants',[]) or not match.get('name') or not match.get('region'):continue
        expected=price_fields(match.get('price'))
        if not expected:continue
        candidates=[]
        for _,item,upstream in good:
            if item.get('merchant')!=m or name_key(item)!=name_key({'name':match['name']}) or region_value(item.get('region'))!=region_value(match['region']):continue
            if match.get('category') and item.get('category')!=match['category']:continue
            if price_fields(item.get('price'))!=expected or not classify_promotion(item).get('is_special') or not compatible(p,item):continue
            candidates.append((item,upstream))
        if len(candidates)!=1:continue
        _,upstream=candidates[0]
        mapping=c.execute('SELECT product FROM source_ids WHERE source=? AND upstream=?',(source,upstream)).fetchone()
        if not mapping or mapping[0] not in seen or mapping[0]==r['id']:continue
        target=mapping[0]
        o=c.execute('SELECT * FROM observations WHERE product=? AND source=?',(target,source)).fetchone()
        if not o or o['status'] not in ('in','out') or not fresh(o['observed'],now,o['ttl']):continue
        if merge_existing(e,c,r['id'],target,now,{'catalog'},resume_source=source):merged+=1
    return merged


def dormant_identity_keys(row):
    """Only provider-recognized order links or explicit canonical PIDs.
    Keep variant/billing parameters in the link key; a category is never a SKU.
    """
    from catalog_display import clean_product_url
    m=row['merchant'];pid=str(row.get('pid') or '');link=product_key(row)
    if pid and link and link[1] and pid!=str(link[1]):return set()
    keys=set()
    if pid.isdigit() and (row['id']==m+':'+pid or link and str(link[1])==pid):
        keys.add((m,'pid',pid))
    if link:
        clean=clean_product_url(row.get('url'),m)
        if clean:
            u=urllib.parse.urlsplit(clean);q=urllib.parse.parse_qsl(u.query,keep_blank_values=True)
            if len({k for k,v in q})==len(q):
                keys.add((m,'url',u.hostname,u.path.rstrip('/'),tuple(sorted(q))))
    return keys


def reconcile_dormant_archives(e,c,source,good,seen,now):
    """Generic recovery from an existing complete aggregate snapshot.

    Use unique exact identities only. No guessed PID, name-only match, new
    merchant request, or background archive task. Existing reviewed special
    mappings take precedence. Reuse the full alias/subscription merge contract.
    """
    if source not in ('stockping','kunai'):return 0
    by_key=defaultdict(list)
    for _,item,upstream in good:
        for key in dormant_identity_keys(item):by_key[key].append((item,upstream))
    proposed=defaultdict(list)
    for r in c.execute("SELECT id,payload FROM products WHERE json_extract(payload,'$.kind')='historical' AND json_extract(payload,'$.is_special')=1").fetchall():
        p=json.loads(r['payload'])
        if p['merchant'] in e.config.get('disabled_merchants',[]) or not e.dormant_promotion(c,p):continue
        keys=dormant_identity_keys(p)
        hits={upstream:item for key in keys for item,upstream in by_key.get(key,())}
        if len(hits)!=1:continue
        upstream,item=next(iter(hits.items()))
        common=keys&dormant_identity_keys(item)
        # Even matching numeric PIDs may carry distinct configurable options.
        # If both sides have addresses, require an exact variant-preserving URL.
        if p.get('url') and item.get('url') and not any(k[1]=='url' for k in common):continue
        if name_key(p)!=name_key(item) or not compatible(p,item):continue
        mapping=c.execute('SELECT product FROM source_ids WHERE source=? AND upstream=?',(source,upstream)).fetchone()
        if not mapping or mapping[0] not in seen or mapping[0]==r['id']:continue
        target=mapping[0]
        current=c.execute('SELECT * FROM observations WHERE product=? AND source=?',(target,source)).fetchone()
        if not current or current['status'] not in ('in','out') or not fresh(current['observed'],now,current['ttl']):continue
        dest=c.execute('SELECT payload FROM products WHERE id=?',(target,)).fetchone()
        if not dest or not compatible(p,json.loads(dest[0])):continue
        proposed[target].append(r['id'])
    merged=0
    for target,origins in proposed.items():
        if len(origins)!=1:continue
        if merge_existing(e,c,origins[0],target,now,{'catalog','official','detail','whmcs','gap'},resume_source=source):merged+=1
    return merged


def reconcile_akile(e,c,item,uid,now):
    """An old browser order link and the official API share the exact 3 IDs."""
    if item.get('merchant')!='akile':return 0
    aid,nid,pid=uid.split(':')
    for r in c.execute("SELECT id,payload FROM products WHERE id LIKE 'akile:official:%' AND id<>?",(item['id'],)).fetchall():
        p=json.loads(r['payload'])
        u=urllib.parse.urlsplit(p.get('url') or '');q=dict(urllib.parse.parse_qsl(u.query))
        if u.scheme!='https' or u.hostname not in hosts_for('akile') or not u.path.endswith('/shop/server'):continue
        if (q.get('areaId'),q.get('nodeId'),q.get('planId'))!=(aid,nid,pid):continue
        if name_key(p) not in (name_key(item),name_key(item).rsplit(' · ',1)[-1]):continue
        if merge_existing(e,c,r['id'],item['id'],now,{'catalog','official'},resume_source='akile'):return 1
    agg_id='akile:'+pid
    if agg_id!=item['id'] and c.execute('SELECT 1 FROM products WHERE id=?',(agg_id,)).fetchone():
        if merge_existing(e,c,agg_id,item['id'],now,{'catalog','stockping','kunai'},resume_source='akile'):return 1
    return 0


class GapReview(Adapter):
    """Use existing merchant pacing/cooldowns, only on previously known gaps."""
    def __init__(self,e,merchant):
        super().__init__(e,'gap',INTERVAL)
        self.merchant=merchant
        self.health_name='gap.merchant.'+merchant
        self.hosts=hosts_for(merchant)
        self.last={};self.detail_next=set();self.backlog=False
    def loop(self):
        while not self.e.stop.is_set():
            self.begin_cycle(self.health_name)
            try:
                count,detail=self.snapshot()
                result='ok' if count else 'standby';self.e.health(self.health_name,result,detail)
                delay=env_int('DISCOVERY_GAP') if self.backlog else self.interval
            except Exception as ex:
                self.e.health(self.health_name,'error',fetch_error_detail(ex))
                result='error';delay=max(self.interval,getattr(ex,'retry',0))
            self.finish_cycle(result,delay if result=='error' or self.backlog else None,self.health_name)
    def candidates(self):
        from discovery import product_link
        now=int(time.time())
        with self.e.core.db() as c:
            enabled=[s for s in ('stockping','kunai') if env_bool(s.upper()+'_ENABLED',True)]
            # A source outage must not fan out direct requests to all merchants.
            if not enabled:return []
            # An unhealthy aggregate must not block bounded official fallback.
            bound={r[0] for r in c.execute("SELECT DISTINCT product FROM observations WHERE source IN ('stockping','kunai') AND status IN ('in','out') AND observed<=? AND observed+ttl>=?",(now+5,now))}
        result=[]
        for p in self.e.products(merchant=self.merchant):
            if p['merchant']=='dmit':continue
            if p['id'] in bound or p.get('inventory_source') not in ('','gap'):continue
            link=product_link(p.get('url') or '',self.merchant,self.hosts)
            if not link:continue
            if link[0]!=p['id']:
                from radar_contract import resolve_alias
                with self.e.core.db() as c:
                    if resolve_alias(c,link[0])!=p['id']:continue
            if link[1] and not env_bool('WHMCS_ENABLED',True):continue
            url=link[2]
            if self.merchant=='greencloud' and link[1]:
                url='https://www.greencloudvps.com/billing/cart.php?a=add&pid='+link[1]
            group=''
            path=urllib.parse.urlsplit(url).path
            if self.merchant=='greencloud' and not link[1] and re.fullmatch(r'/billing/store/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+',path):
                group=urllib.parse.urlunsplit(('https',urllib.parse.urlsplit(url).netloc,path.rsplit('/',1)[0],'',''))
            if p.get('archived_at') or p['id'] in self.detail_next:group=''
            result.append((p,link,url,group))
        return result
    def snapshot(self):
        from discovery import parse_catalog, detail_state, direct_time, allowed_url
        if REGISTRY.get(self.merchant,{}).get('gap_disabled') or self.merchant in self.e.config.get('disabled_merchants',[]) or not env_bool('DISCOVERY_ENABLED',True):return 0,'定向补测未启用'
        candidates=self.candidates()
        groups=defaultdict(list)
        for p,link,url,group in candidates:groups[group or url].append((p,link,url,group))
        now=int(time.time());mono=time.monotonic();valid=0;attempted=0
        due=sorted((url for url in groups if mono-self.last.get(url,-1e10)>=self.interval),key=lambda u:self.last.get(u,-1e10))
        self.backlog=len(due)>BATCH
        for request in due[:BATCH]:
            if self.e.stop.is_set():break
            self.last[request]=time.monotonic();attempted+=1
            items=groups[request]
            try:
                code,h,body,final=self.e.merchant_get(self.merchant,request,{'Accept':'text/html','Cache-Control':'no-cache'},timeout=20,allowed_hosts=self.hosts)
                html=body.decode('utf-8',errors='replace')
                now=int(time.time());ts=direct_time(h,now,TTL)
                if code!=200 or not ts or not allowed_url(final,self.hosts):continue
                results={}
                if items[0][3]:
                    # A single category request can cover many orphan slugs.
                    # Only exact product cards, never missing-card inference.
                    if not allowed_url(final,self.hosts):continue
                    rows,_=parse_catalog(html,final,self.merchant,self.hosts,allow_stock=True)
                    results={p['id']:(p,st) for p,st in rows}
                for p,link,url,group in items:
                    if group:
                        entry=results.get(p['id'])
                        state=entry[1] if entry and name_key(entry[0])==name_key(p) and compatible(p,entry[0]) else 'unknown'
                        if state=='unknown':
                            # On the next bounded rotation, probe the exact old SKU.
                            self.detail_next.add(p['id'])
                    elif link[1]:
                        state=whmcs_state(html,final,link[1],self.hosts,url,p.get('name'))
                    else:
                        state=detail_state(html,final,self.merchant,link[0],self.hosts,url,p.get('name'))
                    unlisted=self.merchant=='bwh' and state=='unknown' and reviewed_unlisted_checkout(p,html,final,url)
                    with self.e.core.db(write=True) as c:
                        if not c.execute('SELECT 1 FROM products WHERE id=?',(p['id'],)).fetchone() or (c.execute("SELECT 1 FROM observations WHERE product=? AND source IN ('stockping','kunai') AND status IN ('in','out') AND observed<=? AND observed+ttl>=?",(p['id'],now+5,now)).fetchone()):continue
                        if unlisted:
                            from inventory import alternate_model,matching_review
                            peers=[json.loads(r[0]) for r in c.execute("SELECT payload FROM products WHERE json_extract(payload,'$.merchant')=? AND id<>?",(self.merchant,p['id']))]
                            if not any(alternate_model(p,q,matching_review(p)) for q in peers):
                                self.e.check_product(c,p['id'],self.name,'confirmed_unlisted',now,ts)
                                self.e.archive_product(c,p['id'],'reviewed_unlisted',url,now)
                        elif state in ('in','out'):
                            self.detail_next.discard(p['id'])
                            self.e.ingest(c,self.name,p,p['id'],state,ts,now,ttl=TTL,notify=True)
                            valid+=1
                        else:self.e.check_product(c,p['id'],self.name,'no_explicit_stock_signal',now,ts)
            except Exception as ex:
                if not getattr(ex,'deferred',False):
                    match=re.fullmatch(r'HTTP (\d{3})',str(ex))
                    with self.e.core.db(write=True) as c:
                        for p,_,_,_ in items:
                            if c.execute('SELECT 1 FROM products WHERE id=?',(p['id'],)).fetchone():
                                self.e.check_product(c,p['id'],self.name,'http_'+match.group(1) if match else 'transport_error',int(time.time()))
                if getattr(ex,'retry',0):raise
                LOG.warning('gap %s: %s',self.merchant,type(ex).__name__)
        active=sum(p.get('inventory_source')=='gap' for p,_,_,_ in candidates)
        return valid or active,f'{valid} 本轮明确库存；{len(candidates)} 个聚合源未绑定商品；{attempted}/{len(groups)} 个页面；定向补测'
