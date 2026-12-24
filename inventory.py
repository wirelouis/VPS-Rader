import sqlite3
"""Read-only inventory adapters and source-isolated, fail-closed stock engine.
No third-party packages. Public API contracts and provisional parsers are documented.
"""
import datetime as dt
import hashlib
import json
import logging
import os
import socket
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path
import features
import radar_time as rt
import radar_config as policy
import radar_contract as contract
import radar_db
from contextlib import nullcontext
from scheduler import Scheduler
import catalog_quality
from registry import REGISTRY, RETIRED, hosts_for, AGGREGATE_STOCK_ONLY, AGGREGATE_METADATA_ONLY, DIRECT_STOCK_SOURCES

LOG = logging.getLogger('radar.inventory')
from version import VERSION
UA = f'VPS-Radar/{VERSION} (self-hosted public stock monitor)'
MAX_BODY = 24 * 1024 * 1024
PRIORITY=policy.PRIORITY
LABELS=policy.LABELS
HOSTS={k:hosts_for(k) for k,v in REGISTRY.items() if v['adapter']=='whmcs'}

# Reviewed checkout evidence is a short-lived purchase-availability fallback,
# never a synthetic inventory observation or an event. A healthy live source wins.
try:
    REVIEWED_UNAVAILABLE=json.loads((Path(__file__).resolve().parent/'data'/'reviewed-unavailable.json').read_text(encoding='utf-8'))['records']
except (OSError,ValueError,KeyError,TypeError):
    REVIEWED_UNAVAILABLE={}

def model_name(value):
    return re.sub(r'[^a-z0-9\u4e00-\u9fff]+','',str(value or '').casefold())

def matching_review(row):
    review=REVIEWED_UNAVAILABLE.get(row.get('id'))
    if not review or row.get('merchant')!=review.get('merchant') or str(row.get('pid') or '')!=review.get('pid'):return None
    if model_name(row.get('name'))!=model_name(review.get('name')):return None
    from discovery import product_link
    hosts=hosts_for(row['merchant'])
    link=product_link(row.get('url') or '',row['merchant'],hosts)
    expected=product_link(review['url'],row['merchant'],hosts)
    return review if link and expected and link[0]==expected[0] and link[0]==row['id'] else None

def alternate_model(row,other,review=None):
    if row.get('merchant')!=other.get('merchant') or row.get('id')==other.get('id'):return False
    name=str(row.get('name') or '')
    other_name=str(other.get('name') or '')
    if row.get('merchant')=='ppflight':
        name=re.sub(r'^US\.LAX02\s+','',name,flags=re.I)
        other_name=re.sub(r'^US\.LAX02\s+','',other_name,flags=re.I)
    names={model_name(name),*(model_name(n) for n in (review or {}).get('aliases',[]))}
    # A separately known PID or a source-bound model can still be orderable.
    # Do not treat a similarly named PRO/new generation as the same model.
    return bool(model_name(other_name) and model_name(other_name) in names or str(other.get('pid') or '') in (review or {}).get('alternate_pids',[]))

def reviewed_unavailable(row,observations,checks,now,alternatives):
    review=matching_review(row)
    if not review or alternatives:return '',0,''
    try:
        start=int(dt.datetime.fromisoformat(review['reviewed_on']).replace(tzinfo=dt.timezone.utc).timestamp())
        end=int(dt.datetime.fromisoformat(review['expires_on']).replace(tzinfo=dt.timezone.utc).timestamp())
    except (ValueError,KeyError,TypeError):return '',0,''
    # A subsequent positive observation or successful product-page check
    # invalidates a manual review, even after that observation expires.
    if any(o['status']=='in' and o['observed']>=start for o in observations):return '',0,''
    if review['kind']=='unlisted':
        # The same precise old PID can be rechecked continuously. The
        # resulting evidence expires; an HTTP error never renews it.
        times=[c['attempted'] for c in checks if c['source'] in ('whmcs','gap') and c['reason']=='confirmed_unlisted' and c['attempted']<=now+5]
        if times and not any(o['status']=='in' and o['observed']>=max(times) for o in observations):
            expiry=max(times)+86400
            if now<expiry:return 'confirmed_unlisted',expiry,review['catalog_url']
    if start<=now<end:
        return ('reviewed_unlisted' if review['kind']=='unlisted' else 'reviewed_out'),end,review['url']
    return '',0,''

def reviewed_unlisted_checkout(row,html,final,requested):
    review=matching_review(row)
    if not review or review['kind']!='unlisted' or requested!=review['url']:return False
    u=urllib.parse.urlsplit(final)
    if u.scheme!='https' or u.hostname not in hosts_for('bwh') or u.path!='/cart.php' or u.query:return False
    from discovery import Tree,CHALLENGE
    root=Tree(html).root
    text=root.text()
    if CHALLENGE.search(text[:6000]) or not re.search(r'\bAll VPS Services\b',text,re.I):return False
    # Require several genuine independent catalogue items, not an empty
    # redirect, maintenance or login page. The reviewed exact aliases must
    # be absent from the complete returned page (including forms/links).
    if len(re.findall(r'\bTransfer\s*:',text,re.I))<3 or len(re.findall(r'\bRAM\s*:',text,re.I))<3:return False
    aliases=[review['name'],*review.get('aliases',[])]
    for name in aliases:
        if re.search(r'(?<![\w-])'+re.escape(name)+r'(?![\w-])',text,re.I):return False
    p=PageParser();p.feed(html)
    if any(a.get('name','').lower()=='pid' and a.get('value')==review['pid'] for a in p.inputs):return False
    if re.search(r'(?:[?&]|&amp;)pid='+re.escape(review['pid'])+r'(?!\d)',html,re.I):return False
    return True

def probe_snoozes(c, now):
    """Share backoff across PID and detail queues, never delay subscribed or previously verified items."""
    return {row[0] for row in c.execute("""SELECT product FROM probe_retries r WHERE retry_at>? AND attempted<=?
        AND NOT EXISTS(SELECT 1 FROM last_confirmed_stock l WHERE l.product=r.product)
        AND NOT EXISTS(SELECT 1 FROM subs s WHERE s.product=r.product)""",(now,now))}


def stock_refresh_schedule(rows,now,mono,last_attempt,interval,gap,ttl,watched=(),waiting_since=None):
    """Plan real checks before the *last* valid observation expires.
    Healthy independent sources suppress redundant direct requests. A serial
    direct-only cohort gets an earlier lead proportional to its size. Retry
    spacing and oldest-due ordering prevent permanently unknown SKUs starving
    other rows; this never changes an observation timestamp or TTL.
    """
    lead=min(45,max(25,interval//4))
    retry=min(90,max(30,interval//2))
    def deadlines(row):
        sources=[o for o in row.get('sources',[]) if o.get('status') in ('in','out')
                 and 0<o.get('observed',0)<=now+5 and o.get('expires_at',0)>0]
        if not sources and row.get('status') in ('in','out') and row.get('stock_expires_at',0)>0:
            sources=[dict(source=row.get('inventory_source'),expires_at=row['stock_expires_at'])]
        primary=max((o['expires_at'] for o in sources if o['source'] not in ('whmcs','detail')),default=0)
        direct=max((o['expires_at'] for o in sources if o['source'] in ('whmcs','detail')),default=0)
        return primary,direct
    rows=[(r,*deadlines(r)) for r in rows]
    cohort=sum(primary<=now+lead for _,primary,_ in rows)
    direct_lead=max(lead,min(max(lead,ttl-retry),lead+cohort*gap))
    due=[]
    waiting_since={} if waiting_since is None else waiting_since
    for row,primary,direct in rows:
        key=row['id']
        if primary>now+lead:
            waiting_since.pop(key,None)
            continue
        end=max(primary,direct)
        if end:
            waiting_since.pop(key,None)
            due_at=end-(direct_lead if direct>=primary and direct else lead)
        else:
            # Freshly discovered unknowns do not preempt expiring inventory.
            # Their stable queue age nevertheless guarantees forward progress.
            due_at=now+waiting_since.setdefault(key,mono)-mono
        last=last_attempt.get(key)
        if last is not None:due_at=max(due_at,now+last+retry-mono)
        if due_at<=now:due.append((due_at,last if last is not None else -1,row['id'] not in watched,row['id']))
    return [x[3] for x in sorted(due)]


env_bool=policy.env_bool
env_int=policy.env_int


unix = rt.parse_epoch


def pick(row, *keys):
    return next((row[k] for k in keys if row.get(k) is not None and row[k] != ''), None)


def stamp(row, *keys):
    return unix(pick(row, *keys))


fresh = rt.fresh


def payload_rows(obj, keys):
    for _ in range(5):
        if isinstance(obj, list):
            if not all(isinstance(x, dict) for x in obj):
                raise ValueError('non-object record')
            return obj
        if not isinstance(obj, dict):
            break
        if obj.get('success') is False or obj.get('error'):
            raise ValueError('API returned error')
        child = next((obj[k] for k in keys if isinstance(obj.get(k), (list, dict))), None)
        if child is not None:
            obj = child
        elif obj and all(isinstance(v, dict) for v in obj.values()):
            return [dict(v, id=v.get('id', k)) for k, v in obj.items()]
        else:
            break
    raise ValueError('unrecognized response wrapper')


def check_complete(raw, rows):
    """Do not treat a partial page as a successful full catalog."""
    if not isinstance(raw, dict):
        return
    for obj in (raw, raw.get('pagination'), raw.get('meta'), raw.get('data')):
        if not isinstance(obj, dict):
            continue
        if obj.get('has_more') is True or obj.get('hasMore') is True or obj.get('next_page') or obj.get('nextPage') or obj.get('next') or obj.get('next_url') or (isinstance(obj.get('total_pages'),int) and obj['total_pages']>1):
            raise ValueError('paginated catalog: explicit pagination support required')
        total = obj.get('total') or obj.get('total_count')
        if isinstance(total, int) and not isinstance(total, bool) and total > len(rows):
            raise ValueError('incomplete catalog: total exceeds received rows')


# These merchants have repeatedly returned HTTP 403 in production. Prefer
# normal HTTP caching and a lower shared request rate, not browser impersonation.
SENSITIVE_STORES=frozenset(('dmit','gomami','greencloud','saltyfish'))

def denial_evidence(headers, body=b''):
    """Record bounded, enumerated evidence only; never save error bodies or cookies."""
    text=body[:32768].decode('utf-8','replace').casefold()
    cf=str(headers.get('Server','')).casefold()=='cloudflare' or bool(headers.get('CF-Ray')) or 'cloudflare' in text
    mitigated=str(headers.get('CF-Mitigated','')).strip().casefold()=='challenge'
    if mitigated or (cf and re.search(r'just a moment|checking your browser|verify you are human|cf-chl-',text)):
        reason='cloudflare_challenge'
    elif cf and re.search(r'(?:error(?: code)?\s*[:#]?\s*1015|you are being rate limited)',text):
        reason='cloudflare_rate_limited'
    elif cf and re.search(r'(?:error(?: code)?\s*[:#]?\s*1020|access denied.*1020)',text):
        reason='cloudflare_access_denied'
    elif cf:reason='cloudflare_edge_unconfirmed'
    elif re.search(r'\baccess denied\b|\bforbidden\b|not authorized to access',text):reason='server_access_denied'
    else:reason='forbidden_unclassified'
    return {'reason':reason,'cloudflare_edge':cf,'challenge_header':mitigated}

class FetchError(Exception):
    def __init__(self, message, retry=0, evidence=None, deferred=False):
        super().__init__(message)
        self.retry = retry
        self.evidence = dict(evidence or {})
        self.deferred = deferred

def fetch_error_detail(ex):
    message=f'{type(ex).__name__}: {ex}'
    if isinstance(ex,FetchError):
        reason=ex.evidence.get('reason')
        if reason:message+=f' · {reason}'
        if ex.deferred:message+=' · 共享冷却，本轮未请求'
        if ex.retry:message+=f' · {ex.retry}s 后重试'
    return message


class RestrictedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self,hosts):self.hosts=hosts
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urllib.parse.urlsplit(newurl)
        if u.scheme!='https' or u.hostname not in self.hosts or u.port not in (None,443) or u.username or u.password:
            raise FetchError('redirect outside approved public hosts')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

class Client:
    def open(self, url, headers=None, timeout=20, allowed_hosts=None):
        u = urllib.parse.urlsplit(url)
        if u.scheme != 'https' or not u.hostname or u.username or u.password:
            raise ValueError('public HTTPS URL required')
        try:
            request=urllib.request.Request(url, headers={'User-Agent': UA, **(headers or {})})
            if allowed_hosts is not None:
                if u.hostname not in allowed_hosts or u.port not in (None,443):raise ValueError('URL outside approved public hosts')
                return urllib.request.build_opener(RestrictedRedirect(allowed_hosts), urllib.request.HTTPCookieProcessor(__import__('http.cookiejar',fromlist=['CookieJar']).CookieJar())).open(request,timeout=timeout)
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return e
            retry = e.headers.get('Retry-After', '')
            try:
                delay = max(0, int(retry))
            except (ValueError, TypeError):
                try:
                    from email.utils import parsedate_to_datetime
                    delay = max(0, int(parsedate_to_datetime(retry).timestamp() - time.time()))
                except Exception:
                    delay = 0
            code = e.code
            evidence={}
            try:
                if code in (403,429,503):
                    try:body=e.read(32768)
                    except (OSError,ValueError):body=b''
                    evidence=denial_evidence(e.headers,body)
            finally:e.close()
            raise FetchError('HTTP ' + str(code), max(delay, 60 if code in (429, 503) else 0), evidence) from None

    def get(self, url, headers=None, timeout=20, allowed_hosts=None):
        with self.open(url, headers, timeout,allowed_hosts) as response:
            code = response.getcode()
            hdr = response.headers
            final = response.geturl()
            if code == 304:
                return code, hdr, b'', final
            body = response.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise ValueError('response exceeds body limit')
            return code, hdr, body, final

    def json(self, url, headers=None, timeout=20):
        host=urllib.parse.urlsplit(url).hostname
        code, hdr, body, final = self.get(url, {'Accept': 'application/json', **(headers or {})}, timeout, allowed_hosts={host})
        return code, hdr, json.loads(body) if code != 304 else None


class Engine:
    def __init__(self, core, client=None):
        self.core = core
        self.client = client or Client()
        self.ttl = core.TTL
        self.stop = threading.Event()
        self.scheduler = Scheduler()
        self.risky = {core.merchant(x) for x in os.getenv('CONFIRM_MERCHANTS', 'panstar').split(',') if x.strip()}
        self.confirm_gap = env_int('CONFIRM_GAP')
        self.cooldown = env_int('RESTOCK_COOLDOWN')
        self.config = self.read_config()
        self.adapters = []
        self.discovery_slots = threading.BoundedSemaphore(env_int('DISCOVERY_CONCURRENCY'))
        self._gate_lock = threading.Lock()
        self._merchant_locks = {}
        self._merchant_due = {}
        self._merchant_blocked = {}
        self._merchant_denials = {}
        self._stock_check_lock=threading.Lock()
        self._stock_check_inflight=set()
        self._stock_check_completed={}

    def claim_stock_check(self,key,planned_at):
        """A PID and a slug worker must not fetch the same stale plan twice."""
        with self._stock_check_lock:
            completed=self._stock_check_completed.get(key)
            if key in self._stock_check_inflight or (completed is not None and (completed>=planned_at or time.monotonic()-completed<env_int('DISCOVERY_GAP'))):
                return False
            self._stock_check_inflight.add(key)
            return True

    def release_stock_check(self,key):
        with self._stock_check_lock:
            self._stock_check_inflight.discard(key)
            self._stock_check_completed[key]=time.monotonic()

    def merchant_get(self, merchant, url, headers=None, timeout=20, allowed_hosts=None):
        """Serialize public page requests per merchant across all workers; honor Retry-After."""
        if merchant=='dmit' or urllib.parse.urlsplit(url).hostname in hosts_for('dmit'):
            raise FetchError('DMIT official collection disabled by policy')
        with self._gate_lock:
            lock = self._merchant_locks.setdefault(merchant, threading.Lock())
        with lock:
            blocked=self._merchant_blocked.get(merchant)
            if blocked and blocked[0]>time.monotonic():
                raise FetchError(blocked[1],max(1,int(blocked[0]-time.monotonic())),blocked[2],deferred=True)
            if self.stop.wait(max(0, self._merchant_due.get(merchant,0)-time.monotonic())):
                raise FetchError('monitor stopping')
            gap=max(env_int('DISCOVERY_GAP'),20 if merchant in SENSITIVE_STORES else 0)
            request_headers=dict(headers or {})
            if merchant in SENSITIVE_STORES and 'text/html' in request_headers.get('Accept',''):
                # Allow normal CDN caching. direct_time still enforces Age, Date and TTL.
                for key in list(request_headers):
                    if key.casefold()=='cache-control' and request_headers[key].casefold()=='no-cache':request_headers.pop(key)
            try:
                with self.discovery_slots:
                    result=self.client.get(url, request_headers, timeout=timeout, allowed_hosts=allowed_hosts)
                if result[0]==200:
                    self._merchant_denials.pop(merchant,None)
                    self._merchant_blocked.pop(merchant,None)
                return result
            except Exception as ex:
                retry=getattr(ex,'retry',0)
                if str(ex)=='HTTP 403':
                    n=min(self._merchant_denials.get(merchant,0)+1,6)
                    self._merchant_denials[merchant]=n
                    retry=max(900*2**(n-1),retry)
                if str(ex) in ('HTTP 403','HTTP 429','HTTP 503') or retry>60:
                    until=time.monotonic()+max(60,retry)
                    evidence=dict(getattr(ex,'evidence',{}))
                    self._merchant_due[merchant]=until
                    self._merchant_blocked[merchant]=(until,str(ex),evidence)
                    raise FetchError(str(ex),max(60,retry),evidence) from ex
                self._merchant_due[merchant] = time.monotonic()+max(gap,retry)
                raise
            finally:
                self._merchant_due[merchant] = max(self._merchant_due.get(merchant,0),time.monotonic()+gap)

    def reconcile_snapshot(self, c, source, seen, now):
        """A disappeared ID is unknown, not sold out. Do not erase newer SSE observations."""
        for row in c.execute('SELECT product,observed FROM observations WHERE source=?',(source,)).fetchall():
            if row['product'] not in seen and row['observed'] < now:
                self.check_product(c,row['product'],source,'missing_from_complete_snapshot',now,row['observed'])
                c.execute("UPDATE observations SET status='unknown',observed=?,received=? WHERE product=? AND source=?",(now,now,row['product'],source))
                c.execute('DELETE FROM pending WHERE product=? AND source=?',(row['product'],source))
                c.execute('DELETE FROM quotes WHERE product=? AND source=? AND last_seen<?',(row['product'],source,now))

    def read_config(self):
        p = Path(os.getenv('MONITOR_CONFIG', str(self.core.ROOT / 'data' / 'monitor.json')))
        if not p.exists():
            return {'bindings': {}, 'whmcs_merchants': ['buyvm','spartanhost','hostdare']}
        obj = json.loads(p.read_text())
        if not isinstance(obj, dict) or not isinstance(obj.get('bindings', {}), dict) or not isinstance(obj.get('custom_json',[]),list) or not isinstance(obj.get('disabled_merchants',[]),list):
            raise ValueError('invalid monitor config')
        obj['disabled_merchants']=[self.core.merchant(x) for x in obj.get('disabled_merchants',[])]
        obj['whmcs_merchants']=[m for m in obj.get('whmcs_merchants',['buyvm','spartanhost','hostdare']) if m not in AGGREGATE_STOCK_ONLY]
        return obj

    def init(self,connection=None):
        with (nullcontext(connection) if connection is not None else self.core.db(write=True)) as c:
            radar_db.statements(c,'''
            CREATE TABLE IF NOT EXISTS dmit_reference_stock(product TEXT NOT NULL,source TEXT NOT NULL,status TEXT NOT NULL,upstream_at INTEGER,received_at INTEGER NOT NULL,changed_at INTEGER NOT NULL,PRIMARY KEY(product,source));
            CREATE TABLE IF NOT EXISTS dmit_reference_alerts(product TEXT PRIMARY KEY,active INTEGER NOT NULL,changed_at INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS observations(
              product TEXT NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL,
              observed INTEGER NOT NULL, received INTEGER NOT NULL, ttl INTEGER NOT NULL,
              PRIMARY KEY(product,source));
            CREATE TABLE IF NOT EXISTS observation_clock(
              product TEXT NOT NULL, source TEXT NOT NULL, observed INTEGER NOT NULL,
              basis TEXT NOT NULL, PRIMARY KEY(product,source));
            CREATE TABLE IF NOT EXISTS last_confirmed_stock(
              product TEXT PRIMARY KEY, status TEXT NOT NULL,
              observed INTEGER NOT NULL, source TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS pending(
              product TEXT NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL,
              observed INTEGER NOT NULL, PRIMARY KEY(product,source));
            CREATE TABLE IF NOT EXISTS source_health(
              name TEXT PRIMARY KEY, status TEXT NOT NULL, updated INTEGER NOT NULL,
              last_success INTEGER DEFAULT 0, failures INTEGER DEFAULT 0, detail TEXT DEFAULT '');
            CREATE TABLE IF NOT EXISTS source_cursor(name TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_transport(
              name TEXT PRIMARY KEY, attempt_at INTEGER NOT NULL,
              last_http_success INTEGER NOT NULL DEFAULT 0, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_contract(
              name TEXT PRIMARY KEY, updated INTEGER NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_ids(source TEXT NOT NULL, upstream TEXT NOT NULL,
              product TEXT NOT NULL, PRIMARY KEY(source,upstream));
            CREATE TABLE IF NOT EXISTS probe_retries(
              product TEXT PRIMARY KEY, misses INTEGER NOT NULL, attempted INTEGER NOT NULL, retry_at INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS product_checks(
              product TEXT NOT NULL, source TEXT NOT NULL, reason TEXT NOT NULL,
              attempted INTEGER NOT NULL, observed INTEGER,
              PRIMARY KEY(product,source));
            CREATE TABLE IF NOT EXISTS product_aliases(old_id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, product TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS product_lifecycle(
              product TEXT PRIMARY KEY, reason TEXT NOT NULL, evidence TEXT NOT NULL,
              archived_at INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS lifecycle_restored(
              product TEXT PRIMARY KEY, restored_at INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS sales_lifecycle_history(
              product TEXT NOT NULL, kind TEXT NOT NULL, ts INTEGER NOT NULL,
              reason TEXT NOT NULL, evidence TEXT NOT NULL,
              PRIMARY KEY(product,kind,ts));
            CREATE TABLE IF NOT EXISTS seen_events(source TEXT NOT NULL, event TEXT NOT NULL,
              seen INTEGER NOT NULL, PRIMARY KEY(source,event));
            CREATE INDEX IF NOT EXISTS obs_product ON observations(product);
            CREATE INDEX IF NOT EXISTS event_product ON events(product,kind,ts);
            ''')
            cols = {r['name'] for r in c.execute('PRAGMA table_info(events)')}
            if 'source' not in cols:
                c.execute("ALTER TABLE events ADD COLUMN source TEXT DEFAULT 'legacy'")
            outcols={r['name'] for r in c.execute('PRAGMA table_info(outbox)')}
            if 'attempts' not in outcols:
                c.execute('ALTER TABLE outbox ADD COLUMN attempts INTEGER DEFAULT 0')
            if 'next_try' not in outcols:
                c.execute('ALTER TABLE outbox ADD COLUMN next_try INTEGER DEFAULT 0')
            features.init(c)
            c.execute("INSERT OR IGNORE INTO sales_lifecycle_history SELECT product,'withdrawn',archived_at,reason,evidence FROM product_lifecycle")
            c.execute("INSERT OR IGNORE INTO sales_lifecycle_history SELECT product,'reopened',restored_at,'legacy_restoration','' FROM lifecycle_restored")
            # v0.1 cached states had no verified upstream timestamp; never migrate them as live.
            if not c.execute("SELECT 1 FROM meta WHERE key='inventory_v2'").fetchone():
                c.execute("UPDATE products SET status='unknown', observed=0")
                c.execute("DELETE FROM outbox WHERE sent=0")
                c.execute("INSERT INTO meta VALUES('inventory_v2','1')")
            # Preserve IDs/deep links/subscriptions from v0.5; normalize the merchant
            # and the aggregate lookup prefix, rather than rewriting archived IDs.
            self.migrate_merchant_aliases(c)
            self.migrate_ppf_public(c)
            # Forum-only LIFT entries have no verified public identity. Keep
            # their own subscriptions and links instead of merging by name.
            c.execute("""UPDATE products SET payload=json_set(payload,'$.kind','historical')
                         WHERE id IN ('ppflight:archive:lift-l3','ppflight:archive:lift-m3',
                         'ppflight:archive:lift-s3','ppflight:archive:lift-s3+','ppflight:archive:lift-xl3')
                         AND json_extract(payload,'$.kind')='regular'
                         AND coalesce(json_extract(payload,'$.pid'),'')=''
                         AND coalesce(json_extract(payload,'$.url'),'')=''
                         AND NOT EXISTS(SELECT 1 FROM source_ids WHERE product=products.id AND source!='catalog')
                         AND NOT EXISTS(SELECT 1 FROM last_confirmed_stock WHERE product=products.id)""")
            c.execute("DELETE FROM probe_retries WHERE product NOT IN (SELECT id FROM products)")
            self.migrate_dmit_special(c)
            self.migrate_vmrack_promotions(c)
            # Retire only live direct DMIT claims; historical events and prices survive.
            for table in ('observations','pending','product_checks','observation_clock'):
                c.execute(f"DELETE FROM {table} WHERE source IN ('dmitpid','dmitea','official','detail','whmcs','gap','custom') AND product IN (SELECT id FROM products WHERE json_extract(payload,'$.merchant')='dmit')")
            c.execute("DELETE FROM source_health WHERE name IN ('dmitpid.snapshot','dmitea.snapshot','gap.dmit','official.dmit','details.dmit','whmcs.merchant.dmit')")
            from gap_review import reconcile_exact_catalogue
            reconcile_exact_catalogue(self,c,rt.now_s())
            self.migrate_lifecycle(c,rt.now_s())
            self.migrate_promotions(c)
            c.execute('DELETE FROM product_checks WHERE product NOT IN (SELECT id FROM products)')
            # Upgrade existing databases without treating old observations as fresh.
            c.execute("""INSERT OR IGNORE INTO last_confirmed_stock(product,status,observed,source)
                SELECT o.product,o.status,o.observed,o.source FROM observations o
                JOIN products p ON p.id=o.product WHERE o.status IN ('in','out')
                AND o.observed>0 AND o.observed<=? ORDER BY o.observed DESC,o.received DESC,o.source""",(int(time.time())+5,))

    def migrate_vmrack_promotions(self,c):
        """Only the two reviewed historical annual archives now have exact IDs."""
        from gap_review import merge_existing
        seeds=json.loads((self.core.ROOT/'data'/'promotion-catalog.json').read_text())
        for seed in seeds:
            reviewed=(seed.get('promotion_offer') or {}).get('reviewed_archive')
            if seed.get('merchant')!='vmrack' or not reviewed:continue
            old=reviewed['id'];target=seed['id']
            a=c.execute('SELECT payload FROM products WHERE id=?',(old,)).fetchone()
            b=c.execute('SELECT payload FROM products WHERE id=?',(target,)).fetchone()
            if not a or not b:continue
            p=json.loads(a[0]);q=json.loads(b[0])
            if p.get('merchant')!='vmrack' or q.get('merchant')!='vmrack' or str(q.get('pid'))!=seed['pid'] or q.get('name')!=seed['name']:continue
            if p.get('name')!=reviewed['name'] or features.price_fields(p.get('price'))!=features.price_fields(reviewed['price']) or p.get('pid'):continue
            if c.execute('SELECT 1 FROM observations WHERE product=?',(old,)).fetchone():continue
            # The reviewed historical quotation is already preserved in promotion_offer.
            # Do not copy it into current price/spec fields during alias migration.
            c.execute('SAVEPOINT vmrack_promotion_archive')
            p.update(price='',specs='',traffic='',spec_structured={},region=seed['region'])
            c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(p,ensure_ascii=False),old))
            if not merge_existing(self,c,old,target,rt.now_s(),{'catalog'}):
                c.execute('ROLLBACK TO vmrack_promotion_archive')
            c.execute('RELEASE vmrack_promotion_archive')

    def migrate_promotions(self,c):
        """Reclassify persisted metadata atomically, without inventory replay."""
        for row in c.execute('SELECT id,payload FROM products').fetchall():
            old=json.loads(row['payload']);new=catalog_quality.classify_promotion(old)
            if new!=old:c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(new,ensure_ascii=False),row['id']))

    def migrate_dmit_special(self,c):
        """Backfill reviewed seed PID addresses in persistent DB; preserve old IDs/aliases.
        No synthetic observations or prices. A conflict is never silently overwritten."""
        seeds=json.loads((self.core.ROOT/'data'/'seed.json').read_text())
        for seed in seeds:
            if seed.get('merchant')!='dmit' or seed.get('kind')!='special' or not seed.get('pid'):continue
            key=contract.resolve_alias(c,seed['id'])
            row=c.execute('SELECT payload FROM products WHERE id=?',(key,)).fetchone()
            if not row:continue
            p=json.loads(row[0])
            if p.get('merchant')!='dmit' or p.get('pid') not in (None,'',seed['pid']) or dmit_model(p.get('name'))!=dmit_model(seed['name']):continue
            p.update(pid=seed['pid'],url=seed['url'],kind='special')
            if seed.get('pid_reference'):p['pid_reference']=seed['pid_reference']
            c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(p,ensure_ascii=False),key))
            canonical='dmit:'+seed['pid']
            if seed['pid']=='209' and str(p.get('pid'))=='209':
                p['name_aliases']=sorted(set(p.get('name_aliases',[])+['HKG.EB.WEEv2','HKG.AS3.EB.WEE']))
                c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(p,ensure_ascii=False),key))
            if canonical==key:continue
            existing=c.execute('SELECT payload FROM products WHERE id=?',(canonical,)).fetchone()
            if existing:
                q=json.loads(existing[0])
                if q.get('merchant')!='dmit' or q.get('pid') not in (None,'',seed['pid']) or not (dmit_model(q.get('name'))==dmit_model(seed['name']) or seed['pid']=='209' and str(q.get('pid'))=='209' and dmit_model(q.get('name'))=='hkg.as3.eb.wee'):continue
                q.update(pid=seed['pid'],url=seed['url'],kind='special')
                c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(q,ensure_ascii=False),canonical))
                from gap_review import merge_existing
                allowed={r[0] for r in c.execute('SELECT source FROM source_ids WHERE product=?',(key,))}
                if not merge_existing(self,c,key,canonical,rt.now_s(),allowed,reviewed_pid=True):
                    LOG.warning('DMIT exact PID %s has conflicting identities; retained records',seed['pid'])
            else:
                # Keep the old stable identity; numeric upstream IDs resolve to it.
                c.execute('INSERT OR IGNORE INTO product_aliases VALUES(?,?,?)',(canonical,self.core.token_for(canonical),key))

    def archive_product(self,c,key,reason,evidence,now):
        """A durable sales-lifecycle decision, not an inventory observation."""
        inserted=c.execute('INSERT OR IGNORE INTO product_lifecycle VALUES(?,?,?,?)',(key,reason,evidence,now))
        if inserted.rowcount:c.execute('INSERT OR IGNORE INTO sales_lifecycle_history VALUES(?,?,?,?,?)',(key,'withdrawn',now,reason,evidence))
        c.execute('DELETE FROM pending WHERE product=?',(key,))
        c.execute("UPDATE outbox SET sent=1,delivery_state='cancelled',finished_at=? WHERE sent=0 AND event IN (SELECT id FROM events WHERE product=?)",(now,key))

    def migrate_lifecycle(self,c,now):
        """Migrate reviewed withdrawals and explicit legacy archives only.
        A missing response, unknown inventory or a generic redirect alone is
        never enough to declare a product permanently discontinued."""
        from discovery import product_link
        rows=[json.loads(r[0]) for r in c.execute('SELECT payload FROM products')]
        known=defaultdict(list)
        bound={r[0] for r in c.execute("SELECT DISTINCT product FROM source_ids WHERE source<>'catalog'")}
        restored={r[0] for r in c.execute('SELECT product FROM lifecycle_restored')}
        observed={r[0] for r in c.execute("SELECT DISTINCT product FROM observations WHERE status IN ('in','out')")}
        observed.update(r[0] for r in c.execute('SELECT product FROM last_confirmed_stock'))
        for p in rows:
            if p.get('pid') or p['id'] in bound:known[p['merchant']].append(p)
        retired_groups={'/order/main/packages/bf-lax':'57','/order/main/packages/bf-fra':'58','/order/main/packages/bf-sjc':'59','/order/main/packages/bf-tyo':'60','/order/main/packages/lax-promo':'61'}
        for p in rows:
            key=p['id'];m=p['merchant']
            if key in restored or m in RETIRED or c.execute('SELECT 1 FROM product_lifecycle WHERE product=?',(key,)).fetchone():continue
            review=matching_review(p)
            if not (review and review['kind']=='unlisted' or ':archive:' in key or m=='nosla'):continue
            if any(alternate_model(p,q,review) for q in known[m]):continue
            if review and review['kind']=='unlisted':
                # Reviewed exact original checkout and complete public catalogue.
                if c.execute("SELECT 1 FROM observations WHERE product=? AND status='in' AND observed+ttl>=?",(key,now)).fetchone():continue
                archived_at=int(dt.datetime.fromisoformat(review['reviewed_on']).replace(tzinfo=dt.timezone.utc).timestamp())
                self.archive_product(c,key,'reviewed_unlisted',review['url'],min(now,archived_at))
                continue
            if key in observed:continue
            u=urllib.parse.urlsplit(p.get('url') or '');q=dict(urllib.parse.parse_qsl(u.query))
            if m=='nosla' and u.hostname=='ccp.nosla.cloud' and retired_groups.get(u.path.rstrip('/'))==q.get('group_id') and q.get('group_id') and not q.get('package_id') and not q.get('pricing_id') and re.search(r'黑五|特惠',p.get('name','')):
                self.archive_product(c,key,'withdrawn_group',p['url'],now)
            elif ':archive:' in key and p.get('kind')=='historical' and not p.get('pid') and key not in bound and not product_link(p.get('url') or '',m,hosts_for(m)):
                self.archive_product(c,key,'historical_catalogue',p.get('source') or '',now)
        c.execute('DELETE FROM product_lifecycle WHERE product NOT IN (SELECT id FROM products)')
        c.execute('DELETE FROM lifecycle_restored WHERE product NOT IN (SELECT id FROM products)')

    def migrate_merchant_aliases(self,c):
        for r in c.execute('SELECT id,payload FROM products').fetchall():
            payload=json.loads(r['payload']);old=payload.get('merchant','');new=self.core.merchant(old)
            if old==new:continue
            payload['merchant']=new
            c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(payload,ensure_ascii=False),r['id']))
        for r in c.execute("SELECT * FROM source_ids WHERE source IN ('stockping','kunai')").fetchall():
            prefix,sep,tail=r['upstream'].partition(':');new=self.core.merchant(prefix)
            if not sep or new==prefix:continue
            key=new+':'+tail
            target=c.execute('SELECT product FROM source_ids WHERE source=? AND upstream=?',(r['source'],key)).fetchone()
            if target and target['product']!=r['product']:
                LOG.warning('Alias mapping conflict for %s; retained existing IDs',key);continue
            c.execute('INSERT OR IGNORE INTO source_ids VALUES(?,?,?)',(r['source'],key,r['product']))
            c.execute('DELETE FROM source_ids WHERE source=? AND upstream=?',(r['source'],r['upstream']))

    def migrate_ppf_public(self,c):
        """Merge reviewed live identities only; preserve archives, explicit bindings,
        old deep links, subscription targets and historical records. Re-baseline stock
        instead of fabricating a change during the migration."""
        bindings=self.config.get('bindings',{})
        for r in c.execute('SELECT id,payload FROM products WHERE id LIKE ? OR id LIKE ?',('ppflight:upstream:%','ppflight:kunai:%')).fetchall():
            old_id=r['id'];payload=json.loads(r['payload']);rid=old_id.split(':',2)[2]
            pid=self.core.ppf_public_pid(rid,payload.get('name',''))
            if not pid or payload.get('merchant')!='ppflight' or payload.get('pid') not in (None,'',pid):continue
            new_id='ppflight:'+pid
            mappings=c.execute('SELECT source,upstream FROM source_ids WHERE product=?',(old_id,)).fetchall()
            if not mappings or any(m['source'] not in ('stockping','kunai') or m['upstream']!='ppflight:'+rid or m['source']+':'+m['upstream'] in bindings for m in mappings):continue
            if 'ppflight:'+pid in bindings:continue
            dest=c.execute('SELECT payload FROM products WHERE id=?',(new_id,)).fetchone()
            if dest:
                canonical=json.loads(dest[0])
                if canonical.get('merchant')!='ppflight' or str(canonical.get('pid'))!=pid or canonical.get('name') not in (payload['name'],payload['name'].split(' ',1)[1]):continue
            else:canonical=dict(payload,id=new_id,pid=pid)
            for k,v in payload.items():
                if k not in ('id','pid') and v and not canonical.get(k):canonical[k]=v
            canonical.update(id=new_id,pid=pid)
            c.execute('INSERT INTO products(id,payload) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',(new_id,json.dumps(canonical,ensure_ascii=False)))
            c.execute('INSERT OR IGNORE INTO subs SELECT chat,? FROM subs WHERE product=?',(new_id,old_id));c.execute('DELETE FROM subs WHERE product=?',(old_id,))
            c.execute("UPDATE outbox SET sent=1,delivery_state='cancelled',finished_at=? WHERE sent=0 AND event IN (SELECT id FROM events WHERE product IN (?,?))",(int(time.time()),old_id,new_id))
            c.execute('UPDATE events SET product=? WHERE product=?',(new_id,old_id))
            c.execute('UPDATE price_history SET product=? WHERE product=?',(new_id,old_id))
            for q in c.execute('SELECT * FROM quotes WHERE product=?',(old_id,)).fetchall():
                current=c.execute('SELECT * FROM quotes WHERE product=? AND source=?',(new_id,q['source'])).fetchone()
                if not current or current['last_seen']<q['last_seen']:
                    c.execute('INSERT OR REPLACE INTO quotes VALUES(?,?,?,?,?)',(new_id,q['source'],q['price'],min(q['first_seen'],current['first_seen']) if current else q['first_seen'],q['last_seen']))
            c.execute('DELETE FROM quotes WHERE product=?',(old_id,))
            c.execute('UPDATE source_ids SET product=? WHERE product=?',(new_id,old_id))
            c.execute('UPDATE product_aliases SET product=? WHERE product=?',(new_id,old_id))
            c.execute('INSERT OR REPLACE INTO product_aliases VALUES(?,?,?)',(old_id,self.core.token_for(old_id),new_id))
            self.move_stock_reference(c,old_id,new_id)
            c.execute('DELETE FROM observations WHERE product IN (?,?)',(old_id,new_id))
            c.execute('DELETE FROM pending WHERE product IN (?,?)',(old_id,new_id))
            c.execute('DELETE FROM products WHERE id=?',(old_id,))

    def health(self, name, status, detail='', now=None):
        self.health_many([(name,status,detail)],now)
        if status=='error' and '.merchant.' not in name:LOG.warning('%s: %s',name,str(detail)[:240])

    def health_many(self, rows, now=None):
        now=int(time.time()) if now is None else now
        records=[(name,status,now,now if status=='ok' else 0,int(status=='error'),str(detail)[:240]) for name,status,detail in rows]
        if not records:return
        with self.core.db(write=True) as c:
            c.executemany('''INSERT INTO source_health(name,status,updated,last_success,failures,detail)
                         VALUES(?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET status=excluded.status,
                         updated=excluded.updated, last_success=CASE WHEN excluded.status='ok' THEN excluded.updated ELSE source_health.last_success END,
                         failures=CASE WHEN excluded.status='ok' THEN 0 WHEN excluded.status='error' THEN source_health.failures+1 ELSE source_health.failures END,
                         detail=excluded.detail''',records)

    def record_contract(self, name, payload):
        # Fixed adapter names, aggregate counts and epoch times only.
        with self.core.db(write=True) as c:
            c.execute('INSERT OR REPLACE INTO source_contract VALUES(?,?,?)',(name,int(time.time()),json.dumps(payload,ensure_ascii=False)))

    def probe_json(self, name, url, headers=None, timeout=20):
        """Capture bounded transport facts, not secrets, raw responses or URLs.
        HTTP Date is only diagnostic evidence; it never replaces inventory time."""
        start=time.monotonic();entry={'http_status':None,'http_date_delta_s':None,'http_age_s':None,'error_class':None}
        try:
            code,h,obj=self.client.json(url,headers,timeout)
            entry['http_status']=code
            try:
                from email.utils import parsedate_to_datetime
                if h.get('Date'):
                    d=parsedate_to_datetime(h['Date'])
                    if d.tzinfo:entry['http_date_delta_s']=int(time.time()-d.timestamp())
            except (TypeError,ValueError,OverflowError):pass
            try:
                if h.get('Age') is not None:entry['http_age_s']=max(0,int(h['Age']))
            except (TypeError,ValueError):pass
            return code,h,obj
        except Exception as ex:
            if isinstance(ex,FetchError):
                match=re.fullmatch(r'HTTP (\d{3})',str(ex))
                entry['error_class']='http_error' if match else 'fetch_policy'
                if match:entry['http_status']=int(match.group(1))
                entry['retry_after_s']=ex.retry
            elif isinstance(ex,urllib.error.URLError):
                entry['error_class']='dns' if isinstance(ex.reason,socket.gaierror) else 'timeout' if isinstance(ex.reason,TimeoutError) else 'network_or_tls'
            elif isinstance(ex,TimeoutError):entry['error_class']='timeout'
            elif isinstance(ex,json.JSONDecodeError):entry['error_class']='json_decode'
            elif isinstance(ex,ValueError):entry['error_class']='invalid_response'
            else:entry['error_class']='unexpected_error'
            raise
        finally:
            entry['elapsed_ms']=round((time.monotonic()-start)*1000)
            now=int(time.time());success=now if entry['http_status'] in (200,304) and not entry['error_class'] else 0
            try:
                with self.core.db(write=True) as c:
                    c.execute('''INSERT INTO source_transport VALUES(?,?,?,?)
                        ON CONFLICT(name) DO UPDATE SET attempt_at=excluded.attempt_at,
                        last_http_success=MAX(source_transport.last_http_success,excluded.last_http_success),
                        payload=excluded.payload''',(name,now,success,json.dumps(entry)))
            except Exception:
                LOG.exception('Could not persist public source transport diagnostics')

    def clock_status(self,now=None):
        now=int(time.time()) if now is None else now
        with self.core.db() as c:
            samples=[(r['name'].split('.')[0],json.loads(r['payload'])) for r in c.execute('SELECT * FROM source_transport WHERE attempt_at>=? AND attempt_at<=?',(now-300,now+5))]
        offsets={}
        for source,p in samples:
            delta=p.get('http_date_delta_s')
            if source in ('stockping','kunai','ppflight') and p.get('http_status') in (200,304) and isinstance(delta,int) and (p.get('http_age_s') or 0)<=5:
                offsets.setdefault(source,[]).append(delta)
        from statistics import median
        values={k:round(median(v)) for k,v in offsets.items()}
        skew=round(median(values.values())) if values else None
        coherent=len(values)>=2 and max(values.values())-min(values.values())<=10
        return {'offset_s':skew,'source_offsets_s':values,'suspected_skew':bool(coherent and abs(skew)>=10),'consistent_sources':coherent}

    def diagnostics(self):
        with self.core.db() as c:
            transport=[dict(json.loads(r['payload']),name=r['name'],attempt_at=r['attempt_at'],last_http_success=r['last_http_success']) for r in c.execute('SELECT * FROM source_transport ORDER BY name')]
            contracts=[dict(json.loads(r['payload']),name=r['name'],updated=r['updated']) for r in c.execute('SELECT * FROM source_contract ORDER BY name')]
        upstream_ids=set()
        for a in self.adapters:
            if isinstance(a,Aggregate):
                with a.lock:
                    upstream_ids.update(a.merchants.keys())
        drift={}
        if upstream_ids:
            drift={
                'upstream_merchants':len(upstream_ids),
                'unregistered':sorted(m for m in upstream_ids if m not in REGISTRY and m not in RETIRED),
                'retired_but_upstream':sorted(m for m in upstream_ids if m in RETIRED),
                'not_aggregate':sorted(m for m in upstream_ids if m in REGISTRY and not REGISTRY[m].get('aggregate')),
                'missing_from_upstream':sorted(m for m,v in REGISTRY.items() if v.get('aggregate') and m not in upstream_ids),
            }
        return {'transport':transport,'contracts':contracts,'upstream_drift':drift,
                'switches':{k:env_bool(k,default) for k,default in (
                    ('STOCKPING_ENABLED',True),('KUNAI_ENABLED',True),('SSE_ENABLED',True),('PPFLIGHT_ENABLED',True),
                    ('WHMCS_ENABLED',True),('DMITQIXI_ENABLED',True),('DMITDING_ENABLED',True),('VMRACK_ENABLED',True),('DISCOVERY_ENABLED',True),('OVH_ENABLED',True),('CUBECLOUD_ENABLED',True),('AKILE_ENABLED',True))},
                'observation_ttl_s':self.ttl,'poll_interval_s':self.core.INTERVAL}

    def get_cursor(self, name):
        with self.core.db() as c:
            row = c.execute('SELECT value FROM source_cursor WHERE name=?', (name,)).fetchone()
            return row[0] if row else None

    @staticmethod
    def cursor(c, name, value):
        c.execute('INSERT INTO source_cursor VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value', (name, str(value)))

    def winner(self, c, key, now):
        lifecycle=c.execute('SELECT archived_at FROM product_lifecycle WHERE product=?',(key,)).fetchone()
        rows = c.execute("SELECT * FROM observations WHERE product=? AND (status IN ('in','out') OR (source='ppflight' AND status='unknown')) AND observed<=? AND observed+ttl>=? AND observed>=?", (key, now+5, now,lifecycle[0] if lifecycle else 0)).fetchall()
        row=c.execute("SELECT json_extract(payload,'$.merchant'),json_extract(payload,'$.kind') FROM products WHERE id=?",(key,)).fetchone()
        newest=bool(row and ((row[0]=='dmit' and row[1]=='special') or row[0] in policy.OFFICIAL_DUAL_SOURCES))
        return next(iter(contract.valid_observations(rows,now,newest=newest)),None)

    @staticmethod
    def remember_stock(c,key,observation):
        if observation and observation['status'] in ('in','out') and observation['observed']>0:
            c.execute("""INSERT INTO last_confirmed_stock VALUES(?,?,?,?)
                ON CONFLICT(product) DO UPDATE SET status=excluded.status,observed=excluded.observed,source=excluded.source
                WHERE excluded.observed>last_confirmed_stock.observed""",
                (key,observation['status'],observation['observed'],observation['source']))

    @staticmethod
    def move_stock_reference(c,origin,target):
        c.execute('INSERT OR IGNORE INTO sales_lifecycle_history SELECT ?,kind,ts,reason,evidence FROM sales_lifecycle_history WHERE product=?',(target,origin))
        c.execute('DELETE FROM sales_lifecycle_history WHERE product=?',(origin,))
        for r in c.execute('SELECT * FROM dmit_reference_stock WHERE product=?',(origin,)).fetchall():
            c.execute('INSERT INTO dmit_reference_stock VALUES(?,?,?,?,?,?) ON CONFLICT(product,source) DO UPDATE SET status=excluded.status,upstream_at=excluded.upstream_at,received_at=excluded.received_at,changed_at=excluded.changed_at WHERE excluded.received_at>dmit_reference_stock.received_at',(target,r['source'],r['status'],r['upstream_at'],r['received_at'],r['changed_at']))
        c.execute('DELETE FROM dmit_reference_stock WHERE product=?',(origin,))
        for r in c.execute('SELECT * FROM dmit_reference_alerts WHERE product=?',(origin,)).fetchall():
            c.execute('INSERT INTO dmit_reference_alerts VALUES(?,?,?) ON CONFLICT(product) DO UPDATE SET active=MAX(active,excluded.active),changed_at=MAX(changed_at,excluded.changed_at)',(target,r['active'],r['changed_at']))
        c.execute('DELETE FROM dmit_reference_alerts WHERE product=?',(origin,))
        old=c.execute('SELECT * FROM last_confirmed_stock WHERE product=?',(origin,)).fetchone()
        Engine.remember_stock(c,target,old)
        c.execute('DELETE FROM last_confirmed_stock WHERE product=?',(origin,))
        # Transfer time provenance only for the observation that survived the merge.
        c.execute("""INSERT OR REPLACE INTO observation_clock(product,source,observed,basis)
            SELECT ?,a.source,a.observed,a.basis FROM observation_clock a
            JOIN observations o ON o.product=? AND o.source=a.source AND o.observed=a.observed
            WHERE a.product=? AND o.status IN ('in','out')""",(target,target,origin))
        c.execute('DELETE FROM observation_clock WHERE product=?',(origin,))

    def identity(self, c, source, row, upstream):
        # An explicit binding is a user-reviewed mapping, never a fuzzy name match.
        binding = self.config.get('bindings', {}).get(source + ':' + upstream)
        if binding:
            binding=contract.resolve_alias(c,binding)
            dest = c.execute('SELECT payload FROM products WHERE id=?', (binding,)).fetchone()
            if not dest or json.loads(dest[0])['merchant'] != row['merchant']:
                raise ValueError('binding references missing or different merchant')
            return binding
        mapped = c.execute('SELECT product FROM source_ids WHERE source=? AND upstream=?', (source, upstream)).fetchone()
        if mapped:
            existing = c.execute('SELECT payload FROM products WHERE id=?', (mapped[0],)).fetchone()
            if existing:
                old = json.loads(existing[0]); old_pid = old.get('pid')
                if old['merchant'] != row['merchant'] or (old_pid and row.get('pid') and old_pid != row['pid']):
                    raise ValueError('upstream identity conflict; review binding')
            return contract.resolve_alias(c,mapped[0])
        # The two public aggregates returned the same 1,784 IDs/names in the
        # 2026-12-07 contract probe. Do not merge on a similar name alone.
        if source in ('stockping','kunai'):
            other='kunai' if source=='stockping' else 'stockping'
            linked=c.execute('SELECT p.id,p.payload FROM source_ids s JOIN products p ON p.id=s.product WHERE s.source=? AND s.upstream=?',(other,upstream)).fetchone()
            if linked:
                old=json.loads(linked['payload'])
                if old['merchant']==row['merchant'] and (old.get('pid') and old.get('pid')==row.get('pid') or (not old.get('pid') and not row.get('pid') and old.get('name','').strip().casefold()==row.get('name','').strip().casefold())):
                    return linked['id']
            if row.get('merchant')=='akile' and str(row.get('pid') or '').isdigit():
                hits=c.execute("SELECT product FROM source_ids WHERE source='akile' AND upstream LIKE ?",('%:'+str(row['pid']),)).fetchall()
                if len(hits)==1:
                    return contract.resolve_alias(c,hits[0][0])
        # A unique exact official product URL may bind a newly discovered
        # slug to a known canonical PID. Never merge by a similar name, a
        # group link, or a historical archive; never rewrite prior mappings.
        if source in ('catalog','official') and not row.get('pid') and ':official:' in row['id'] and row.get('url'):
            from discovery import product_link
            merchant=row['merchant'];hosts=hosts_for(merchant)
            link=product_link(row['url'],merchant,hosts)
            if link and link[0]==row['id'] and not c.execute('SELECT 1 FROM products WHERE id=?',(row['id'],)).fetchone():
                matches=[]
                for candidate in c.execute("SELECT id,payload FROM products WHERE json_extract(payload,'$.merchant')=?",(merchant,)):
                    p=json.loads(candidate['payload']);pid=str(p.get('pid') or '')
                    if not pid.isdigit() or candidate['id']!=merchant+':'+pid or p.get('kind')=='historical' or not p.get('url'):continue
                    other=product_link(p['url'],merchant,hosts)
                    if other and other[0]==link[0]:matches.append(candidate['id'])
                if len(matches)==1:return matches[0]
        return contract.resolve_alias(c,row['id'])

    @staticmethod
    def check_product(c,key,source,reason,now,observed=None):
        """Bounded, privacy-safe diagnostics, never changes inventory by itself."""
        if not re.fullmatch(r'[a-z0-9_]{1,60}',reason):reason='check_failed'
        if reason=='ok':
            c.execute('DELETE FROM probe_retries WHERE product=? AND attempted<=?',(key,now))
            c.execute('DELETE FROM product_checks WHERE product=? AND source=? AND attempted<=?',(key,source,now))
        else:
            if (source in ('whmcs','detail') and key.startswith(('hostdare:','cloudcone:'))
                    and reason=='no_explicit_stock_signal'):
                old=c.execute('SELECT misses,attempted FROM probe_retries WHERE product=?',(key,)).fetchone()
                if not old or now>old['attempted']:
                    misses=min(8,old['misses']+1 if old else 1)
                    delay=0 if misses<3 else min(7200,300*2**(misses-3))
                    c.execute('INSERT OR REPLACE INTO probe_retries VALUES(?,?,?,?)',(key,misses,now,now+delay))
            c.execute("""INSERT INTO product_checks VALUES(?,?,?,?,?)
                ON CONFLICT(product,source) DO UPDATE SET reason=excluded.reason,
                attempted=excluded.attempted,observed=excluded.observed
                WHERE excluded.attempted>=product_checks.attempted""",(key,source,reason,now,observed))

    @staticmethod
    def reference_choice(rows,now):
        recent=[r for r in rows if 0<=now-r['received_at']<=1800]
        choices=recent or rows
        if not choices:return None
        # For current reference conflicts prefer the positive lead, but do not
        # present it as verified; preserve last received state on total failure.
        r=max(choices,key=lambda x:(int(bool(recent) and x['status']=='in'),x['changed_at'],x['received_at'],x['source']))
        return {'source':r['source'],'status':r['status'],'upstream_at':r['upstream_at'],'received_at':r['received_at'],'changed_at':r['changed_at'],'recent':bool(recent),'expires_at':rt.expiry(r['received_at'],1800),'conflict':len({x['status'] for x in recent})>1}

    def reference_stock(self,c,payload,source,state,upstream_at,now,verified=False):
        if 'dmit' in self.config.get('disabled_merchants',[]) or source not in policy.DMIT_SPECIAL_SOURCES or payload.get('merchant')!='dmit' or payload.get('kind')!='special' or str(payload.get('pid')) in ('209','220') or state not in ('in','out'):return False
        key=contract.resolve_alias(c,payload['id'])
        prior=c.execute('SELECT * FROM dmit_reference_stock WHERE product=? AND source=?',(key,source)).fetchone()
        if prior and (now<prior['received_at'] or upstream_at is not None and prior['upstream_at'] is not None and (upstream_at<prior['upstream_at'] or upstream_at==prior['upstream_at'] and state!=prior['status'])):return False
        transition=bool(prior and prior['status']!=state)
        c.execute('INSERT OR REPLACE INTO dmit_reference_stock VALUES(?,?,?,?,?,?)',(key,source,state,upstream_at,now,now if transition or not prior else prior['changed_at']))
        c.execute('INSERT OR REPLACE INTO source_ids VALUES(?,?,?)',(source,str(payload['pid']),key))
        winner=self.winner(c,key,now)
        refs=c.execute('SELECT * FROM dmit_reference_stock WHERE product=?',(key,)).fetchall()
        current=self.reference_choice(refs,now)
        if state=='out' and current and current['status']=='out' and not (winner and winner['status']=='in'):
            c.execute('INSERT INTO dmit_reference_alerts VALUES(?,0,?) ON CONFLICT(product) DO UPDATE SET active=0,changed_at=excluded.changed_at WHERE active=1',(key,now))
        if verified or not transition or state!='in' or winner:return False
        latch=c.execute('SELECT active FROM dmit_reference_alerts WHERE product=?',(key,)).fetchone()
        if latch and latch[0]:return False
        c.execute('INSERT OR REPLACE INTO dmit_reference_alerts VALUES(?,1,?)',(key,now))
        eid=c.execute('INSERT INTO events(product,kind,ts,source) VALUES(?,?,?,?)',(key,'reference_restock',now,source)).lastrowid
        payload=dict(payload,id=key)
        message=self.reference_message(c,payload,source,now,upstream_at)
        for chat in features.eligible_chats(c,payload,now,source):
            c.execute('INSERT OR IGNORE INTO outbox(event,chat,message,url,queued_at_ms) VALUES(?,?,?,?,?)',(eid,chat,message,payload.get('url',''),int(time.time()*1000)))
        return True

    def reference_message(self,c,payload,source,now,upstream_at=None):
        msg=self.alert_message(c,payload,now,source).replace('🟢 补货提醒','🟡 第三方补货提醒',1)
        return msg+'\n来源：'+LABELS.get(source,source)+'\n本地发现：'+rt.absolute(now)+' UTC+8\n上游观测：'+(rt.absolute(upstream_at)+' UTC+8' if upstream_at else '未提供')+'\n参考库存可能延迟或有误，请以购买页为准。'

    @staticmethod
    def dormant_promotion(c,payload):
        """A known historical special that has never had confirmed inventory.

        Do not treat a source outage, an expired observation, or an actual
        documented withdrawal as a first discovery. DMIT retains its own policy.
        """
        if not payload or payload.get('kind')!='historical' or payload.get('merchant')=='dmit' or not catalog_quality.is_special(payload):return False
        key=payload['id']
        lifecycle=c.execute('SELECT reason FROM product_lifecycle WHERE product=?',(key,)).fetchone()
        if lifecycle and lifecycle[0]!='historical_catalogue':return False
        return not (c.execute('SELECT 1 FROM last_confirmed_stock WHERE product=?',(key,)).fetchone()
                    or c.execute("SELECT 1 FROM observations WHERE product=? AND status IN ('in','out')",(key,)).fetchone()
                    or c.execute("SELECT 1 FROM events WHERE product=? AND kind IN ('restock','soldout','reference_restock','monitor_resumed')",(key,)).fetchone())

    def notify_dormant_available(self,c,payload,winner,now,chats=None):
        """Notify existing exact-product subscribers on first verified availability.
        This is a discovery of current stock, not a fabricated out-to-in event.
        No broad rule subscription is expanded on a first observation.
        """
        if (not winner or winner['status']!='in' or winner['source']=='catalog'
                or not fresh(winner['observed'],now,winner['ttl'])
                or not catalog_quality.is_special(payload)
                or payload['merchant'] in self.config.get('disabled_merchants',[])):return False
        key=payload['id']
        subscribed={r[0] for r in c.execute('SELECT chat FROM subs WHERE product=?',(key,))}
        if chats is not None:subscribed.intersection_update(chats)
        if not subscribed:return False
        # A normal restock in the same ingest/merge, or another alias of this
        # observation, must not give the same chat a second notification.
        recent={r[0] for r in c.execute("""SELECT DISTINCT o.chat FROM outbox o JOIN events e ON e.id=o.event
            WHERE e.product=? AND e.kind IN ('restock','reference_restock','monitor_resumed')
            AND e.ts>=? AND e.ts<=?""",(key,min(now,winner['observed'])-self.cooldown,now+rt.FUTURE_TOLERANCE_S))}
        subscribed.difference_update(recent)
        if not subscribed:return False
        # Local discovery time is appropriate for this separate event. The
        # message shows the real stock observation timestamp, never a fake change.
        eid=c.execute('INSERT INTO events(product,kind,ts,source) VALUES(?,?,?,?)',(key,'monitor_resumed',now,winner['source'])).lastrowid
        msg=self.resume_message(c,payload,now,winner)
        for chat in subscribed:
            c.execute('INSERT OR IGNORE INTO outbox(event,chat,message,url,queued_at_ms) VALUES(?,?,?,?,?)',(eid,chat,msg,payload.get('url',''),int(time.time()*1000)))
        return True

    def resume_message(self,c,payload,now,winner):
        return self.alert_message(c,payload,now,winner['source'],winner['observed']).replace('补货提醒','恢复监控 · 当前有货',1).replace('库存变化发现：','库存观测：',1)

    def ingest(self, c, source, row, upstream, state, observed, now, ttl=None, notify=True, record_quote=False, snapshot_cutoff=None, check_reason=None, time_basis=None):
        row = catalog_quality.normalize(row)
        if row.get('merchant')=='dmit' and source in ('dmitpid','dmitea','official','detail','whmcs','gap','custom'):return False
        if source in ('catalog','official','vmrack','detail','buhuole','cubecloud','ovh','stockping','kunai','ppflight','akile') and (row.get('specs') or row.get('traffic')):
            from catalog_display import product_specs
            parsed=product_specs(row,include_reference=False)
            typed=dict(row.get('spec_structured') or {})
            for k in ('cpu','ram_mb','disk_gb','disk_type','traffic_gb','bandwidth_mbps','traffic_unlimited'):
                v=parsed.get(k)
                if v not in (None,'',False):typed.setdefault('port_mbps' if k=='bandwidth_mbps' else k,v)
            if typed:row['spec_structured']=typed
        if row.get('merchant') in RETIRED or catalog_quality.non_vps(row):return False
        for k in ('display','normalized','field_evidence','stock_checked_at','stock_received_at','stock_changed_at','stock_time_basis','last_processed_at','price_checked_at','stock_verified','classification_reason','archived_at','archive_reason','archive_evidence','status','observed','last_observed','last_checked','inventory_reason','inventory_source','inventory_source_label','inventory_state','availability_policy','availability_reason','availability_reference','availability_expires_at','last_known_stock','stock_fallbacks','reference_stock','sources','subscribe_url','quote','quotes','price_filter','reference_price_filter'):
            row.pop(k,None)
        ttl = self.ttl if ttl is None else ttl
        key = self.identity(c, source, row, upstream)
        row['id'] = key
        if row['merchant'] in self.config.get('disabled_merchants',[]):
            state='unknown';notify=False;record_quote=False;check_reason='merchant_disabled'
        previous = self.winner(c, key, now)
        previous_confirmed=c.execute('SELECT * FROM last_confirmed_stock WHERE product=?',(key,)).fetchone()
        old = c.execute('SELECT payload FROM products WHERE id=?', (key,)).fetchone()
        dormant=False
        if old:
            payload = json.loads(old[0])
            original_metadata=json.loads(old[0])
            if notify and source!='catalog' and state=='in' and fresh(observed,now,ttl):
                dormant=self.dormant_promotion(c,original_metadata)
            # Preserve curated price/specification/name/source; only fill missing fields.
            if source=='official' and state in ('in','out') and row.get('name'):
                fallback='PID '+str(payload['pid']) if payload.get('pid') else '商品 '+key.rsplit(':',1)[-1][:8]
                if payload.get('name')==fallback:
                    payload['name']=row['name']
            for k, v in row.items():
                if k not in ('is_special','promotion_evidence') and v and not payload.get(k):
                    payload[k] = v
            if row.get('url') and not payload.get('url'):
                payload['url'] = row['url']
            # Fill individual structured fields missing in older persistent rows.
            # Do not replace curated values or change identity/stock.
            if row.get('spec_structured'):
                structured=dict(payload.get('spec_structured') or {})
                for k,v in row['spec_structured'].items():
                    if structured.get(k) is None:structured[k]=v
                payload['spec_structured']=structured
            if source=='cubecloud' and row.get('url') and row.get('pid')==payload.get('pid'):
                payload['url']=row['url']
            # Upgrade an old category link only when the new exact official
            # product link resolves to this same canonical identity.
            if source in ('catalog','official','detail') and row.get('url') and row.get('pid') and str(row['pid'])==str(payload.get('pid') or ''):
                from discovery import product_link
                merchant=row['merchant'];hosts=hosts_for(merchant)
                new_link=product_link(row['url'],merchant,hosts)
                old_link=product_link(payload.get('url') or '',merchant,hosts)
                if new_link and new_link[0]==key and (not old_link or old_link[0]!=key):
                    payload['url']=new_link[2]
            if source in ('stockping','kunai') and row.get('upstream_delay_s') is not None:
                payload['upstream_delay_s']=row['upstream_delay_s']
        else:
            payload = dict(row);original_metadata=None
        contract.record_field_evidence(payload,original_metadata,row,source,observed if fresh(observed,now,ttl) else None)
        payload=catalog_quality.classify_promotion(catalog_quality.normalize(payload),row)
        payload.pop('status', None)
        c.execute('INSERT INTO products(id,payload) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload WHERE products.payload<>excluded.payload', (key, json.dumps(payload, ensure_ascii=False)))
        c.execute('INSERT INTO source_ids VALUES(?,?,?) ON CONFLICT(source,upstream) DO UPDATE SET product=excluded.product WHERE source_ids.product<>excluded.product', (source, upstream, key))
        # The aggregate now has an exact mapping; a gap observation must never
        # masquerade as ongoing coverage after the upstream takes ownership.
        if source in ('stockping','kunai') and state in ('in','out') and fresh(observed,now,ttl):
            for table in ('observations','pending','product_checks'):
                c.execute('DELETE FROM '+table+' WHERE product=? AND source=?',(key,'gap'))
        if source=='catalog' and not old and (matching_review(payload) or ':archive:' in key or payload.get('merchant')=='nosla'):
            self.migrate_lifecycle(c,now)
        if record_quote and row.get('price'):
            if source=='catalog':features.record_quote(c,key,source,row['price'],now)
            elif fresh(observed,now,ttl):features.record_quote(c,key,source,row['price'],observed)
        last = c.execute('SELECT * FROM observations WHERE product=? AND source=?', (key, source)).fetchone()
        if (state not in ('in','out') and not (source=='ppflight' and state=='unknown')) or not fresh(observed, now, ttl):
            # An explicit unknown invalidates this source, not all others. Old/stale messages
            # cannot clobber a newer valid observation.
            if source!='catalog' and state == 'unknown' and (not last or observed is None or observed >= last['observed']) and (snapshot_cutoff is None or not last or last['observed']<=snapshot_cutoff):
                reason=check_reason or ('missing_observation_time' if observed is None else 'future_observation' if observed>now+5 else 'expired_observation' if not fresh(observed,now,ttl) else 'no_explicit_stock_signal')
                self.check_product(c,key,source,reason,now,observed)
                watermark=max(observed if observed is not None else 0,last['observed'] if last else 0)
                c.execute("INSERT OR REPLACE INTO observations VALUES(?,?,?,?,?,?)", (key,source,'unknown',watermark,now,ttl))
                c.execute('DELETE FROM pending WHERE product=? AND source=?', (key, source))
            return False
        if last and observed < last['observed']:
            return False
        if last and observed == last['observed']:
            if last['status'] == state and state in ('in','out'):
                self.check_product(c,key,source,'ok',now,observed)
            if last['status'] != state:
                self.check_product(c,key,source,'conflicting_same_timestamp',now,observed)
                c.execute("UPDATE observations SET status='unknown', received=? WHERE product=? AND source=?", (now,key,source))
                c.execute('DELETE FROM pending WHERE product=? AND source=?', (key, source))
            return False
        if row['merchant'] in self.risky and last and last['status'] != state and fresh(last['observed'], now, last['ttl']):
            pending = c.execute('SELECT * FROM pending WHERE product=? AND source=?', (key, source)).fetchone()
            if not pending or pending['status'] != state:
                self.check_product(c,key,source,'awaiting_confirmation',now,observed)
                c.execute('INSERT OR REPLACE INTO pending VALUES(?,?,?,?)', (key, source, state, observed))
                return False
            if observed - pending['observed'] < self.confirm_gap:
                return False
        c.execute('DELETE FROM pending WHERE product=? AND source=?', (key, source))
        self.check_product(c,key,source,'ok' if state in ('in','out') else 'sales_unavailable',now,observed)
        c.execute('INSERT OR REPLACE INTO observations VALUES(?,?,?,?,?,?)', (key, source, state, observed, now, ttl))
        if state in ('in','out'):
            basis=time_basis or ('direct_check' if source in ('official','detail','whmcs','gap','akile','cubecloud','ovh','vmrack') else 'source_snapshot' if source in ('ppflight','spacevps','buhuole','dmitqixi','dmitding') else 'legacy_unspecified')
            c.execute('INSERT OR REPLACE INTO observation_clock VALUES(?,?,?,?)',(key,source,observed,basis))
        archived=c.execute('SELECT archived_at FROM product_lifecycle WHERE product=?',(key,)).fetchone()
        winner = self.winner(c, key, now)
        # A newly observed exact positive is allowed to reopen a known withdrawn
        # SKU. Mere expiry, first discovery, replay or source switch is not an event.
        reopened=bool(archived and winner and winner['source']==source and state=='in' and observed>=archived['archived_at'])
        if reopened:
            c.execute('INSERT OR IGNORE INTO sales_lifecycle_history VALUES(?,?,?,?,?)',(key,'reopened',now,'verified_purchase',source))
            c.execute('DELETE FROM product_lifecycle WHERE product=?',(key,))
            c.execute('INSERT OR REPLACE INTO lifecycle_restored VALUES(?,?)',(key,now))
        is_dmit_special=bool(payload.get('merchant')=='dmit' and payload.get('kind')=='special')
        dual_merchant=payload.get('merchant')
        is_dual_fast=bool(dual_merchant in policy.OFFICIAL_DUAL_SOURCES and source in (dual_merchant,'stockping','kunai'))
        direct_restock=bool((source in ('gap','whmcs') or (source in policy.DMIT_SPECIAL_SOURCES and previous and previous['status']=='out')) and state=='in' and previous_confirmed and previous_confirmed['status']=='out' and observed>previous_confirmed['observed'] and (not previous or previous['status']=='out'))
        changed=bool(previous and (previous['source']==source or (is_dual_fast and previous['source'] in (dual_merchant,'stockping','kunai'))) and previous['status'] in ('in','out') and previous['status']!=state)
        if (is_dmit_special or is_dual_fast) and previous_confirmed and winner and winner['status']=='in' and previous_confirmed['status']=='in':
            # Replayed data or source replacement is not another restock.
            changed=False;direct_restock=False;reopened=False
        self.remember_stock(c,key,winner)
        if payload.get('merchant')=='dmit' and payload.get('kind')=='special' and winner and winner['source']==source and winner['status']=='out':
            c.execute('INSERT INTO dmit_reference_alerts VALUES(?,0,?) ON CONFLICT(product) DO UPDATE SET active=0,changed_at=excluded.changed_at WHERE active=1',(key,now))
        if dormant and winner and winner['source']==source and winner['status']=='in' and winner['observed']==observed:
            return self.notify_dormant_available(c,payload,winner,now)
        if not notify or not winner or winner['source']!=source or winner['status'] not in ('in','out') or not (changed or reopened or direct_restock):
            return False
        kind = 'restock' if winner['status'] == 'in' else 'soldout'
        prior_alert=False
        if payload.get('merchant')=='dmit' and payload.get('kind')=='special':
            latch=c.execute('SELECT active FROM dmit_reference_alerts WHERE product=?',(key,)).fetchone()
            prior_alert=bool(kind=='restock' and latch and latch[0])
            c.execute('INSERT OR REPLACE INTO dmit_reference_alerts VALUES(?,?,?)',(key,int(kind=='restock'),now))
        eid = c.execute('INSERT INTO events(product,kind,ts,source) VALUES(?,?,?,?)', (key, kind, observed, source)).lastrowid
        if kind == 'restock':
            if prior_alert:return True
            # Cool down successful deliveries, never an unsent event belonging
            # to another subscriber. Rebind pending work to the newest event
            # while carrying its retry deadline across rapid sell-outs.
            delivered = {r[0] for r in c.execute("""
                SELECT o.chat FROM events e JOIN outbox o ON e.id=o.event
                WHERE e.product=? AND e.kind='restock' AND o.delivery_state='delivered'
                AND o.finished_at>?""", (key,now-self.cooldown))} if self.cooldown else set()
            msg=self.alert_message(c,payload,now,source,observed)
            if reopened:msg=msg.replace('补货提醒','恢复销售提醒',1)
            waiting = {}
            for row in c.execute("""
                SELECT o.chat,o.event,o.next_try,o.attempts FROM outbox o JOIN events e ON e.id=o.event
                WHERE e.product=? AND e.kind='restock' AND o.sent=0 AND o.delivery_state='pending'
                ORDER BY o.event""",(key,)):
                waiting.setdefault(row['chat'],[]).append(row)
            for chat in features.eligible_chats(c,payload,now,source) - delivered:
                queued=int(time.time()*1000)
                old=waiting.get(chat,[])
                if old:
                    c.execute("""UPDATE outbox SET event=?,message=?,url=?,queued_at_ms=?,next_try=?,attempts=?
                        WHERE event=? AND chat=?""",(eid,msg,payload.get('url',''),queued,
                        max(x['next_try'] for x in old),max(x['attempts'] for x in old),old[-1]['event'],chat))
                    c.executemany("""UPDATE outbox SET sent=1,delivery_state='cancelled',
                        last_error='superseded',finished_at=? WHERE event=? AND chat=?""",
                        [(now,x['event'],chat) for x in old[:-1]])
                else:
                    c.execute('INSERT INTO outbox(event,chat,message,url,queued_at_ms) VALUES(?,?,?,?,?)',
                              (eid,chat,msg,payload.get('url',''),queued))
        return True

    def alert_message(self,c,payload,now,source,observed=None):
        payload=catalog_quality.normalize(payload)
        quote=features.alert_quote(c,payload['id'],now,source)
        import catalog_display
        d=catalog_display.decorate(payload)['display'];s=d['specs']
        def amount(v):return f'{v:g}'
        def gb(v):return amount(v/1024)+' TB' if v>=1024 else amount(v)+' GB'
        specs=[]
        if s['cpu'] is not None:specs.append(amount(s['cpu'])+' 核')
        if s['ram_mb'] is not None:specs.append(gb(s['ram_mb']/1024) if s['ram_mb']>=1024 else amount(s['ram_mb'])+' MB')
        if s['disk_gb'] is not None:specs.append(gb(s['disk_gb'])+(' '+s['disk_type'] if s['disk_type'] else ''))
        if s['traffic_unlimited']:specs.append('不限流量')
        elif s['traffic_gb'] is not None:specs.append(gb(s['traffic_gb'])+' 流量')
        if s['bandwidth_mbps'] is not None:specs.append(amount(s['bandwidth_mbps']/1000)+' Gbps' if s['bandwidth_mbps']>=1000 else amount(s['bandwidth_mbps'])+' Mbps')
        price_line=quote['price'] if quote else ('参考价：'+payload['price']) if payload.get('price') else ''
        return '\n'.join(x for x in ['🟢 补货提醒',REGISTRY.get(payload['merchant'],{}).get('name',payload['merchant'])+' · '+d['name'],d['location'],' · '.join(d['route_labels']),' / '.join(specs),price_line,('库存变化发现：'+rt.absolute(observed)+' UTC+8') if observed else ''] if x)

    def invalidate_merchant(self, source, merchant):
        with self.core.db(write=True) as c:
            ids = [r['id'] for r in c.execute('SELECT id,payload FROM products') if json.loads(r['payload']).get('merchant') == merchant]
            c.executemany("UPDATE observations SET status='unknown',received=? WHERE product=? AND source=?", ((int(time.time()),x,source) for x in ids))
            c.executemany('DELETE FROM pending WHERE product=? AND source=?', ((x,source) for x in ids))

    def products(self, now=None, merchant=None, *, product_id=None, summary=False):
        now = int(time.time()) if now is None else now
        with self.core.db() as c:
            # Capture all inputs from one WAL snapshot, then release the read
            # transaction before normalization, sorting and rendering.
            c.execute('BEGIN')
            if product_id is not None:
                rows=c.execute('SELECT id,payload FROM products WHERE id=?',(product_id,)).fetchall()
                where,params=' WHERE product=?',(product_id,)
            elif merchant is not None:
                rows=c.execute("SELECT id,payload FROM products WHERE json_extract(payload,'$.merchant')=? ORDER BY id",(merchant,)).fetchall()
                if not rows:return []
                where=' WHERE product IN ('+','.join('?' for _ in rows)+')'
                params=tuple(r['id'] for r in rows)
            else:
                rows=c.execute('SELECT id,payload FROM products ORDER BY id').fetchall()
                where,params='',()
            def records(table):
                return c.execute('SELECT * FROM '+table+where,params)
            observations=defaultdict(list)
            checks=defaultdict(list)
            for check in records('product_checks'):checks[check['product']].append(check)
            for o in records('observations'):observations[o['product']].append(o)
            remembered={r['product']:r for r in records('last_confirmed_stock')}
            references=defaultdict(list)
            for ref in records('dmit_reference_stock'):
                if ref['source'] in policy.DMIT_SPECIAL_SOURCES:references[ref['product']].append(ref)
            lifecycle={r['product']:r for r in records('product_lifecycle')}
            clocks={} if summary else {(r['product'],r['source'],r['observed']):r['basis'] for r in records('observation_clock')}
            events="SELECT product,MAX(ts) changed FROM events"+(where+' AND ' if where else ' WHERE ')+"""
                kind IN ('restock','soldout') AND ts<=? GROUP BY product"""
            changed={} if summary else {r['product']:r['changed'] for r in c.execute(events,(*params,now+rt.FUTURE_TOLERANCE_S))}
            quotes=[] if summary else c.execute('SELECT * FROM quotes'+where+' ORDER BY last_seen DESC,source',params).fetchall()
        result=[]
        for r in rows:
            p=catalog_quality.normalize(json.loads(r['payload']));p['id']=r['id']; obs=observations[r['id']]
            if p.get('merchant') in RETIRED or catalog_quality.non_vps(p):continue
            archived=lifecycle.get(r['id'])
            valid=contract.valid_observations([o for o in obs if not archived or o['observed']>=archived['archived_at']],now,newest=(p.get('merchant')=='dmit' and p.get('kind')=='special') or p.get('merchant') in policy.OFFICIAL_DUAL_SOURCES)
            w=valid[0] if valid else None
            latest=max(obs,key=lambda o:(o['received'],o['observed']),default=None)
            past=[o for o in obs if o['status'] in ('in','out') and 0<o['observed']<=now+5]
            saved=remembered.get(r['id'])
            if saved and 0<saved['observed']<=now+5:past.append(saved)
            last_known=w if w and w['status'] in ('in','out') else max(past,key=lambda o:(o['observed'],PRIORITY.get(o['source'],0)),default=None)
            stock_reference=dict(status=last_known['status'],observed=last_known['observed'],source=last_known['source']) if last_known else None
            fallbacks=[dict(status=o['status'],observed=o['observed'],source=o['source'],source_label=LABELS.get(o['source'],o['source']),expires_at=rt.expiry(o['observed'],o['ttl']),received_at=o['received'],time_basis=clocks.get((r['id'],o['source'],o['observed']),'legacy_unspecified')) for o in valid[1:] if o['status'] in ('in','out')] if w else []
            last_observed=max((o['observed'] for o in obs),default=0)
            last_attempt=max((c['attempted'] for c in checks[r['id']]),default=0)
            last_checked=max(last_attempt,latest['received'] if latest else 0)
            failed=bool(last_attempt and (not latest or last_attempt>=latest['received'])) or bool(latest and latest['status']=='unknown')
            inventory_state=('fresh' if w['status']!='unknown' else 'unavailable') if w else ('check_failed' if failed else 'stale' if latest or stock_reference else 'unverified')
            classification,verified=contract.classify(w,bool(archived))
            reference=self.reference_choice([x for x in references[r['id']] if env_bool(x['source'].upper()+'_ENABLED')],now) if 'dmit' not in self.config.get('disabled_merchants',[]) and p.get('merchant')=='dmit' and p.get('kind')=='special' and str(p.get('pid')) not in ('209','220') else None
            if reference and not verified:
                classification=reference['status']
                inventory_state='unverified'
            classification_reason='observed_stock' if verified else 'third_party_reference' if reference else archived['reason'] if archived else 'no_current_purchase_evidence'
            p.update(id=r['id'],status=classification,stock_verified=verified,
                     classification_reason=classification_reason,reference_stock=reference,
                     archived_at=archived['archived_at'] if archived else 0,
                     archive_reason=archived['reason'] if archived else '',
                     archive_evidence=archived['evidence'] if archived else '',
                     observed=w['observed'] if verified else 0,
                     stock_checked_at=w['observed'] if verified else None,
                     stock_received_at=w['received'] if verified else None,
                     stock_changed_at=changed.get(r['id']),
                     stock_time_basis=clocks.get((r['id'],w['source'],w['observed']),'legacy_unspecified') if verified else None,
                     last_processed_at=last_checked or None,
                     last_observed=last_observed,last_checked=last_checked,
                     stock_expires_at=rt.expiry(w['observed'],w['ttl']) if verified else 0,
                     last_known_stock=stock_reference,stock_fallbacks=fallbacks,
                     inventory_source=w['source'] if verified else '', inventory_source_label=LABELS.get(w['source'],w['source']) if verified else '',
                     inventory_state=inventory_state,inventory_reason={'fresh':'verified','unavailable':'source_unavailable','check_failed':'no_valid_signal','stale':'expired','unverified':'catalog_only'}[inventory_state],
                     sources=[{'source':o['source'],'status':o['status'],'observed':o['observed'],'expires_at':rt.expiry(o['observed'],o['ttl']),'received_at':o['received'],'time_basis':clocks.get((r['id'],o['source'],o['observed']),'legacy_unspecified') if o['status'] in ('in','out') else None,'fresh':o['status'] in ('in','out') and fresh(o['observed'],now,o['ttl'])} for o in obs])
            p['inventory_observation']=contract.observation_class(p)
            result.append(p)
        if not summary:features.attach_quotes(None,result,now,records=quotes)
        return result

    def status(self, rows=None, now=None):
        now=rt.now_s() if now is None else now
        schedules=self.scheduler.records()
        with self.core.db() as c:
            health=[dict(r) for r in c.execute('SELECT * FROM source_health ORDER BY name') if r['name'].rsplit('.',1)[-1] not in RETIRED and r['name'].split('.')[0] not in RETIRED]
            for h in health:
                name=h['name'];prefix=name.split('.')[0]
                schedule=schedules.get(name)
                if not schedule and '.merchant.' in name:
                    schedule=schedules.get(prefix+'.snapshot')
                interval=(schedule or {}).get('interval_s') or rt.source_interval(name,self.core.INTERVAL)
                mode=(schedule or {}).get('mode') or ('stream' if name.endswith('.stream') else 'long_poll' if name.endswith('.events') else 'poll')
                budget=rt.STREAM_HEALTH_TTL_S if mode in ('stream','long_poll') else max(self.ttl,interval*3)
                if h['status']=='ok' and h['updated'] and now-h['updated']>budget:h['status']='stale'
                h['reported_at']=h['updated'] or None
                h['last_success_at']=h['last_success'] or None
                if name=='whmcs.snapshot':
                    # Coordinator health is not a successful SKU check.
                    mode='coordinator';h['last_success_at']=None
                h['interval_s']=interval if mode=='poll' else None
                h['mode']=mode
                h['schedule']=schedule
                # Shared merchant snapshot timing is explicitly attributed.
                h['schedule_scope']='worker' if name in schedules else 'parent' if schedule else None
                if mode in ('stream','long_poll'):
                    h['last_transport_ok_at']=max(h['last_success'] or 0,(schedule or {}).get('last_success_at') or 0) or None
                    h['last_success_at']=None
            counts={r['source']:r['n'] for r in c.execute("SELECT source,COUNT(*) n FROM observations WHERE observed+ttl>=? AND observed<=? AND status IN ('in','out') AND NOT EXISTS (SELECT 1 FROM product_lifecycle l WHERE l.product=observations.product AND l.archived_at>observations.observed) GROUP BY source",(now,now+5))}
            mapping_count=c.execute('SELECT COUNT(*) FROM source_ids').fetchone()[0]
        rows=self.products(now,summary=True) if rows is None else rows
        stats=contract.stock_counts(rows)
        return {'sources':health,'stock_counts':stats,'coverage':counts,'total':len(rows),'fresh':stats['verified'],
                'classification':{k:stats[k] for k in ('in','out')},
                'inventory_states':{s:sum(r.get('inventory_state')==s for r in rows) for s in ('fresh','unavailable','check_failed','stale','unverified')},
                'mapping_count':mapping_count, 'last_success':max((h['last_success_at'] or 0 for h in health),default=0), 'as_of':now,
                'sync_status':'OK: 有有效观测' if any(r.get('stock_verified') for r in rows) else '尚无有效实时库存'}

    def clear_redundant_direct_stock(self):
        """Remove obsolete live claims/checks, never catalogue, history or subscriptions."""
        with self.core.db(write=True) as c:
            for merchant in sorted(AGGREGATE_STOCK_ONLY):
                ids=[r[0] for r in c.execute("SELECT id FROM products WHERE json_extract(payload,'$.merchant')=?",(merchant,))]
                for source in DIRECT_STOCK_SOURCES | ({'gap'} if REGISTRY[merchant].get('gap_disabled') else set()):
                    for table in ('observations','pending','product_checks'):
                        c.executemany(f'DELETE FROM {table} WHERE product=? AND source=?',((key,source) for key in ids))
                c.execute('DELETE FROM source_health WHERE name IN (?,?,?)',('official.'+merchant,'details.'+merchant,'whmcs.merchant.'+merchant))
                if REGISTRY[merchant].get('gap_disabled'):c.execute('DELETE FROM source_health WHERE name=?',('gap.merchant.'+merchant,))
    def start(self):
        from discovery import OfficialStore, OVH, ProductDetails, CustomJSON
        from akile import Akile
        from cubecloud import CubeCloud
        from gap_review import GapReview
        from dmit_special import DmitSpecial
        with self.core.db(write=True) as c:
            if not env_bool('DISCOVERY_ENABLED',True):c.execute("DELETE FROM observations WHERE source IN ('official','detail','gap')");c.execute("DELETE FROM pending WHERE source IN ('official','detail','gap')");c.execute("DELETE FROM source_health WHERE name LIKE 'gap.%'")
            # Custom mappings may change on restart: discard cached stock and establish a fresh baseline.
            c.execute("DELETE FROM observations WHERE source='custom'");c.execute("DELETE FROM pending WHERE source='custom'")
            # Clean up stale rows left by removed supplemental channels.
            for removed in ('buhuole','spacevps'):
                c.execute('DELETE FROM observations WHERE source=?',(removed,))
                c.execute('DELETE FROM pending WHERE source=?',(removed,))
                c.execute('DELETE FROM product_checks WHERE source=?',(removed,))
                c.execute('DELETE FROM source_health WHERE name LIKE ?',(removed+'.%',))
        self.clear_redundant_direct_stock()
        # Retain historical records and subscription identity; cancel retired monitoring.
        with self.core.db(write=True) as c:
            for m in RETIRED:
                ids=[r[0] for r in c.execute("SELECT id FROM products WHERE json_extract(payload,'$.merchant')=?",(m,))]
                for key in ids:
                    c.execute('DELETE FROM observations WHERE product=?',(key,));c.execute('DELETE FROM pending WHERE product=?',(key,))
                    c.execute("UPDATE outbox SET sent=1,delivery_state='cancelled',finished_at=? WHERE sent=0 AND event IN (SELECT id FROM events WHERE product=?)",(int(time.time()),key))
                c.execute('DELETE FROM source_health WHERE name LIKE ? OR name=?',('%.'+m,m+'.snapshot'))
        for merchant in self.config.get('disabled_merchants',[]):
            for source in PRIORITY:self.invalidate_merchant(source,merchant)
        self.adapters = [
            Aggregate(self,'stockping',policy.api_url('STOCKPING_API'),self.core.INTERVAL),
            Aggregate(self,'kunai',policy.api_url('KUNAI_API'),env_int('KUNAI_INTERVAL')),
            PPFlight(self), WHMCS(self), DmitSpecial(self,'dmitqixi'), DmitSpecial(self,'dmitding'), VMRack(self), OVH(self), Akile(self), CubeCloud(self)]
        for adapter in self.adapters:
            enabled = env_bool(adapter.name.upper()+'_ENABLED', True) and (adapter.name not in ('akile','cubecloud','ppflight','ovh','vmrack') or adapter.name not in self.config.get('disabled_merchants',[])) and (adapter.name not in policy.DMIT_SPECIAL_SOURCES or 'dmit' not in self.config.get('disabled_merchants',[]))
            if not enabled:
                self.health(adapter.name+'.snapshot','disabled','配置中未启用')
                if isinstance(adapter,Aggregate):
                    self.health(adapter.name+'.stream','disabled','数据源未启用')
                    self.health(adapter.name+'.events','disabled','数据源未启用')
                with self.core.db(write=True) as c:
                    c.execute('DELETE FROM observations WHERE source=?',(adapter.name,))
                    c.execute('DELETE FROM pending WHERE source=?',(adapter.name,))
                continue
            self.health(adapter.name+'.snapshot','starting','等待首次同步')
            if isinstance(adapter,Aggregate):
                self.health(adapter.name+'.stream','starting','等待商品快照')
                self.health(adapter.name+'.events','starting','等待商品快照')
            threading.Thread(target=adapter.loop,daemon=True,name=adapter.name+'-snapshot').start()
            if isinstance(adapter,Aggregate):
                threading.Thread(target=adapter.event_loop,daemon=True,name=adapter.name+'-events').start()
        # All registered merchant pages have independent workers and failures are isolated.
        for key,entry in REGISTRY.items():
            if key=='dmit':continue
            if key in AGGREGATE_STOCK_ONLY and key not in AGGREGATE_METADATA_ONLY and not entry.get('promotion_pages'):continue
            if key=='cubecloud':
                self.invalidate_merchant('official',key);self.invalidate_merchant('detail',key)
                continue
            if (entry['adapter'] not in ('whmcs','links','table') and key!='vps' and not entry.get('promotion_pages')) or not entry['pages']:continue
            adapter=OfficialStore(self,key);self.adapters.append(adapter)
            if not env_bool('DISCOVERY_ENABLED',True) or key in self.config.get('disabled_merchants',[]):
                self.health(adapter.health_name,'disabled','官方目录发现未启用');self.invalidate_merchant('official',key);self.invalidate_merchant('detail',key);continue
            self.health(adapter.health_name,'starting','等待官方公开目录');threading.Thread(target=adapter.loop,daemon=True,name=adapter.health_name).start()
            if entry.get('check_product_pages') and key not in AGGREGATE_STOCK_ONLY:
                detail=ProductDetails(self,key);self.adapters.append(detail)
                self.health(detail.health_name,'starting','等待已发现的具体商品');threading.Thread(target=detail.loop,daemon=True,name=detail.health_name).start()
        # Only unbound, already catalogued exact product addresses can enter
        # this low-frequency queue. No new full merchant discovery workers.
        if env_bool('DISCOVERY_ENABLED',True):
            for merchant in sorted(AGGREGATE_STOCK_ONLY-set(self.config.get('disabled_merchants',[]))-{'dmit'}):
                if REGISTRY[merchant].get('gap_disabled') or not hosts_for(merchant) or (REGISTRY[merchant]['adapter'] not in ('whmcs','links') and merchant!='vps'):continue
                gap=GapReview(self,merchant);self.adapters.append(gap)
                threading.Thread(target=gap.loop,daemon=True,name=gap.health_name).start()
        for config in self.config.get('custom_json',[]):
            if not isinstance(config,dict) or not config.get('enabled',False) or config.get('merchant') in RETIRED:continue
            try:
                custom=CustomJSON(self,config)
                if custom.merchant in self.config.get('disabled_merchants',[]) or custom.merchant in AGGREGATE_STOCK_ONLY:continue
                self.adapters.append(custom);self.health(custom.health_name,'starting','等待自定义公开接口');threading.Thread(target=custom.loop,daemon=True,name=custom.health_name).start()
            except (ValueError,TypeError) as ex:self.health('custom.config','error',str(ex))


class CoverageIncomplete(ValueError):
    """Partial authoritative sweep: report degraded coverage, keep normal cadence."""


class Adapter:
    def __init__(self, engine, name, interval):
        self.e=engine;self.name=name;self.interval=interval

    def begin_cycle(self,name=None,mode='poll'):
        return self.e.scheduler.begin(name or self.name+'.snapshot',self.interval,mode)

    def finish_cycle(self,result,delay=None,name=None,minimum=1):
        return self.e.scheduler.wait(self.e.stop,name or self.name+'.snapshot',result,self.interval,delay,minimum)

    def loop(self):
        delay=self.interval
        while not self.e.stop.is_set():
            self.begin_cycle()
            try:
                detail=self.snapshot()
                self.e.health(self.name+'.snapshot','ok',detail)
                delay=self.interval;result='ok'
            except Exception as ex:
                self.e.health(self.name+'.snapshot','error',fetch_error_detail(ex))
                locked=isinstance(ex,sqlite3.OperationalError) and ('locked' in str(ex).lower() or 'busy' in str(ex).lower())
                delay=3 if locked else self.interval if isinstance(ex,CoverageIncomplete) else max(self.interval,min(delay*2,120 if isinstance(self,(Aggregate,PPFlight)) else 900),getattr(ex,'retry',0));result='error'
            self.finish_cycle(result,delay if result=='error' else None)


class Aggregate(Adapter):
    """StockPing-compatible public API. No synthetic freshness from local receipt time."""
    def __init__(self, engine, name, base, interval):
        super().__init__(engine,name,interval)
        self.base=base.rstrip('/')
        self.merchants={}
        self.merchant_delay={}
        self.merchant_received=0
        self.merchant_poll={}
        self.lock=threading.Lock()
        self.ready=threading.Event()
        self._standby_cached=(0,False)
        self._last_gap_reconcile=-1e12
        self.ttl=max(engine.ttl,interval*3)

    def read_merchants(self, raw, now):
        rows=payload_rows(raw,('merchants','data','items','results'))
        if not rows:
            raise ValueError('empty merchants response')
        check_complete(raw,rows)
        result={};delays={};polls={}
        for r in rows:
            m=self.e.core.merchant(pick(r,'slug','merchant','merchant_id','id','name'))
            if not m:
                continue
            s=pick(r,'online','is_online','isOnline','healthy','status','health')
            online=s is True or str(s).lower() in ('online','ok','healthy','up','active','true')
            offline=s is False or str(s).lower() in ('offline','error','down','unavailable','false','failed')
            ts=stamp(r,'last_success','lastSuccess','last_success_at','lastSuccessAt','last_ok_at','lastOkAt','last_ok','lastOk')
            if ts is None and online:
                ts=stamp(r,'last_checked_at','lastCheckedAt','last_fetch_at','lastFetchAt','last_scrape_at','lastScrapeAt','last_checked','lastChecked','last_poll_at','lastPollAt')
            # Require explicit freshness (not a catalog's generic updated_at).
            result[m]=(online,offline,ts)
            delay=r.get('source_delay_s');delays[m]=int(delay) if isinstance(delay,(int,float)) and not isinstance(delay,bool) and 0<=delay<=86400 else None
            poll=r.get('poll_interval_s');polls[m]=float(poll) if isinstance(poll,(int,float)) and not isinstance(poll,bool) and 0<poll<=300 else None
        if not result:
            raise ValueError('no merchant identities recognized')
        with self.lock:
            self.merchants=result
            self.merchant_delay=delays
            self.merchant_poll=polls
            self.merchant_received=now
        for m,(_,offline,_) in result.items():
            if offline:
                self.e.invalidate_merchant(self.name,m)
        return result

    def normalize(self, r):
        item=self.e.core.normalize(r)
        if not item or item.get('merchant') in RETIRED or catalog_quality.non_vps(item):
            return None
        item['source']=self.base+'/products'
        with self.lock:item['upstream_delay_s']=self.merchant_delay.get(item['merchant'])
        item['note']='第三方库存档案；实际库存以商家结算页为准。'
        upstream=self.e.core.scalar(pick(r,'id','key','product_id','productId','pid'))
        if not upstream:
            return None
        # Source-local IDs are scoped; only explicit merchant PID may cross sources.
        if not item.get('pid'):
            item['id']=item['merchant']+':'+self.name+':'+upstream
            # v0.1 used :upstream: for StockPing; retain existing subscription identities.
            if self.name=='stockping':
                item['id']=item['merchant']+':upstream:'+upstream
        if self.name=='kunai':
            # KunAI documents AFF links. Never expose them as direct links.
            item['url']=''
            hosts=HOSTS.get(item['merchant'])
            if hosts and item.get('pid') and item['merchant'] in ('bwh','dmit','greencloud'):
                host={'bwh':'bandwagonhost.com','dmit':'www.dmit.io','greencloud':'www.greencloudvps.com'}[item['merchant']]
                path='/billing/cart.php' if item['merchant']=='greencloud' else '/cart.php'
                item['url']='https://'+host+path+'?a=add&pid='+item['pid']
        return item,item['merchant']+':'+upstream

    def merchant_ttl(self, merchant):
        with self.lock:
            poll=self.merchant_poll.get(merchant)
        return max(self.ttl, min(900, int(poll*3))) if poll else self.ttl

    @staticmethod
    def time_basis(r,event=False):
        if event and stamp(r,'ts','timestamp','created_at','createdAt','occurred_at','occurredAt','event_time','time'):return 'upstream_event'
        if stamp(r,'observed_at','observedAt','checked_at','checkedAt','last_checked_at','lastCheckedAt','last_checked','lastChecked','last_success','lastSuccess','stock_updated_at','stockUpdatedAt','stock_checked_at','stockCheckedAt','last_seen_at','lastSeenAt'):return 'product_observation'
        return 'merchant_observation'

    def observation_check(self, r, item, now, event=False):
        merchant=item['merchant'];ttl=self.merchant_ttl(merchant)
        with self.lock:
            online,offline,merchant_ts=self.merchants.get(merchant,(False,False,None))
            health_received=self.merchant_received
        if offline:return None,'offline'
        if not fresh(health_received,now,self.ttl):return None,'health_stale'
        if merchant_ts is not None and not fresh(merchant_ts,now,ttl):
            return None,'future' if merchant_ts>now+5 else 'health_stale'
        ts=stamp(r,'observed_at','observedAt','checked_at','checkedAt','last_checked_at','lastCheckedAt','last_checked','lastChecked','last_success','lastSuccess','stock_updated_at','stockUpdatedAt','stock_checked_at','stockCheckedAt','last_seen_at','lastSeenAt')
        if event:
            ts=stamp(r,'ts','timestamp','created_at','createdAt','occurred_at','occurredAt','event_time','time') or ts
        elif ts is None:
            ts=merchant_ts
        if ts is None:return None,'missing_time'
        if ts>now+5:return None,'future'
        if not fresh(ts,now,ttl):return None,'stale'
        if not (online or fresh(merchant_ts,now,ttl)):return None,'health_unknown'
        return ts,'ok'

    def observation_time(self, r, item, now, event=False):
        return self.observation_check(r,item,now,event)[0]

    def snapshot(self):
        requested=int(time.time())
        _,_,merchants=self.e.probe_json(self.name+'.merchants',self.base+'/merchants',{'Cache-Control':'no-cache'})
        self.read_merchants(merchants,int(time.time()))
        _,_,raw=self.e.probe_json(self.name+'.products',self.base+'/products',{'Cache-Control':'no-cache'})
        now=int(time.time())
        rows=payload_rows(raw,('products','data','items','results'))
        check_complete(raw,rows)
        if isinstance(raw,dict) and isinstance(raw.get('count'),int) and raw['count']!=len(rows):raise ValueError('product snapshot count mismatch')
        good=[];stats=defaultdict(lambda:defaultdict(int));unrecognized=0
        for r in rows:
            n=self.normalize(r)
            if n:good.append((r,*n));stats[n[0]['merchant']]['total']+=1
            else:unrecognized+=1
        if not good or len(good)<len(rows)*.8:
            raise ValueError(f'only {len(good)}/{len(rows)} products recognized')
        # Quarantine ambiguous identities, not unrelated products. A repeated ID
        # cannot provide an authoritative observation for either conflicting row.
        from collections import Counter
        ids=Counter(item['id'] for _,item,_ in good)
        upstreams=Counter(upstream for _,_,upstream in good)
        count=0;skipped=0;seen=set();incomplete=bool(unrecognized)
        with self.e.core.db(write=True) as c:
            # Trigger identity reconciliation on a newly verified source SKU,
            # not a new HTTP worker or an independent archive polling task.
            known_live={r[0] for r in c.execute("""SELECT s.upstream FROM source_ids s
                JOIN observations o ON o.product=s.product AND o.source=s.source
                WHERE s.source=? AND o.status IN ('in','out')""",(self.name,))}
            new_live=False
            for rawrow,item,upstream in good:
                m=item['merchant'];info=stats[m];ttl=self.merchant_ttl(m)
                if ids[item['id']]>1 or upstreams[upstream]>1:
                    info['identity_conflict']+=1;skipped+=1;incomplete=True
                    # Quarantine a disputed old identity without erasing newer SSE.
                    mapped=c.execute('SELECT product FROM source_ids WHERE source=? AND upstream=?',(self.name,upstream)).fetchone()
                    if mapped:
                        key=mapped[0]
                        changed=c.execute("UPDATE observations SET status='unknown',received=? WHERE product=? AND source=? AND observed<=?",(now,key,self.name,requested)).rowcount
                        if changed:
                            self.e.check_product(c,key,self.name,'identity_conflict',now)
                            c.execute('DELETE FROM pending WHERE product=? AND source=? AND observed<=?',(key,self.name,requested))
                            c.execute('DELETE FROM quotes WHERE product=? AND source=? AND last_seen<=?',(key,self.name,requested))
                    continue
                ts,reason=self.observation_check(rawrow,item,now)
                state=item['status']
                if state not in ('in','out') and reason=='ok':reason='unknown_stock'
                if reason!='ok':state='unknown'
                # A stale/missing observation never advances the last verified
                # watermark to the local request time. Keep the catalogue entry.
                c.execute('SAVEPOINT aggregate_item')
                try:
                    key=self.e.identity(c,self.name,item,upstream)
                    if state=='unknown' or not features.price_fields(item.get('price')):
                        c.execute('DELETE FROM quotes WHERE product=? AND source=? AND last_seen<=?',(key,self.name,min(ts,requested) if ts is not None else requested))
                    self.e.ingest(c,self.name,item,upstream,state,ts,now,ttl=ttl,record_quote=(state!='unknown'),snapshot_cutoff=requested,check_reason=reason,time_basis=self.time_basis(rawrow))
                    c.execute('RELEASE aggregate_item')
                except ValueError:
                    c.execute('ROLLBACK TO aggregate_item');c.execute('RELEASE aggregate_item')
                    info['identity_conflict']+=1;skipped+=1;incomplete=True
                    continue
                if upstream not in known_live and state in ('in','out') and reason=='ok':
                    accepted=c.execute("SELECT 1 FROM observations WHERE product=? AND source=? AND status=? AND observed=?",(key,self.name,state,ts)).fetchone()
                    if accepted:new_live=True
                seen.add(key)
                info[reason]+=1
                if reason=='ok':count+=1
            # A malformed row must not cause unrelated archived identities to be
            # treated as disappeared. Their genuine observations expire normally.
            if not incomplete:self.e.reconcile_snapshot(c,self.name,seen,requested)
            if count and (new_live or time.monotonic()-self._last_gap_reconcile>=900):
                from gap_review import reconcile_aggregate
                unique=[(rawrow,item,upstream) for rawrow,item,upstream in good if ids[item['id']]==1 and upstreams[upstream]==1]
                reconcile_aggregate(self.e,c,self.name,unique,seen,now,allow_name=not incomplete)
                self._last_gap_reconcile=time.monotonic()
        # Report merchant-specific causes even if every record is unverified.
        # Use a separate namespace; ordinary health cards show only source totals.
        checks=[]
        for m in set(self.merchants)|set(stats):
            info=stats[m];valid=info.get('ok',0);total=info.get('total',0)
            reasons=','.join(f'{k}={v}' for k,v in sorted(info.items()) if k not in ('ok','total') and v)
            checks.append((self.name+'.merchant.'+m,'ok' if valid else 'error' if total else 'standby',f'{valid}/{total}'+(' '+reasons if reasons else '')))
        self.e.health_many(checks)
        # Persist reason counts even when every upstream product is invalid.
        from collections import Counter
        reason_totals=Counter()
        for info in stats.values():
            reason_totals.update({k:v for k,v in info.items() if k!='total'})
        with self.lock:health_times=[ts for _,_,ts in self.merchants.values() if ts is not None]
        self.e.record_contract(self.name,{
            'received_products':len(rows),'recognized_products':len(good),'fresh_products':count,
            'unrecognized_products':unrecognized,'reason_counts':dict(reason_totals),
            'merchant_health_time_min':min(health_times,default=None),'merchant_health_time_max':max(health_times,default=None),
            'merchants_with_health_time':len(health_times),'merchants_reported':len(self.merchants),
            'merchant_results':{m:dict(info) for m,info in sorted(stats.items())}
        })
        if count==0:
            raise ValueError(f'{len(good)} catalog records; no valid inventory (see merchant checks)')
        self.ready.set()
        return f'{count}/{len(good)} 套餐'+(f'，{skipped} 条身份冲突' if skipped else '')

    def promotion_event_metadata(self,c,event,now):
        """Recover explicit limited-offer identities; never replay stock or prices."""
        if self.name!='stockping' or not isinstance(event,dict):return False
        kind=str(pick(event,'type','event','kind','event_type') or '').lower().replace('-','_')
        if kind not in ('restock','soldout','sold_out','out_of_stock'):return False
        ts=stamp(event,'ts','timestamp','created_at','createdAt','occurred_at','occurredAt','event_time','time')
        if ts is None or ts<=0 or ts>now+5:return False
        product=event.get('product') or event.get('item') or event.get('data')
        if not isinstance(product,dict):
            product={k:v for k,v in event.items() if k not in ('id','event_id','eventId','type','event','kind','ts','timestamp')}
            rid=pick(event,'product_id','productId','key','pid')
            if rid is not None:product['id']=rid
        else:product=dict(product)
        if not pick(product,'merchant','merchant_id','merchantId','provider','vendor','store'):
            product['merchant']=pick(event,'merchant','merchant_id','merchantId','provider','vendor')
        n=self.normalize(product)
        if not n:return False
        item,upstream=n
        if item['merchant'] not in REGISTRY or item['merchant'] in self.e.config.get('disabled_merchants',[]):return False
        item['source']=self.base+'/events'
        item=catalog_quality.classify_promotion(catalog_quality.normalize(item))
        if not catalog_quality.is_special(item):return False
        key=self.e.identity(c,self.name,item,upstream)
        old=c.execute('SELECT payload FROM products WHERE id=?',(key,)).fetchone()
        if old:
            p=json.loads(old[0])
            if p['merchant']!=item['merchant'] or (p.get('pid') and item.get('pid') and p['pid']!=item['pid']):return False
            if ' '.join(p.get('name','').casefold().split())!=' '.join(item.get('name','').casefold().split()):return False
            r1=catalog_quality.region_value(p.get('region'));r2=catalog_quality.region_value(item.get('region'))
            if r1 and r2 and r1!=r2:return False
            if catalog_quality.is_special(p):return False
            updated=catalog_quality.classify_promotion(p,item)
            if not catalog_quality.is_special(updated):return False
            c.execute('UPDATE products SET payload=? WHERE id=?',(json.dumps(updated,ensure_ascii=False),key))
            return True
        # Existing DMIT special-monitoring identities are curated separately.
        if item['merchant']=='dmit':return False
        item['id']=key;item['kind']='historical'
        price=item.pop('price','');specs=item.pop('specs','')
        for field in ('spec_structured','traffic','status','upstream_delay_s'):item.pop(field,None)
        item['promotion_offer']={'published_price':price,'published_specs':specs,'conditions':'StockPing 历史事件中的活动身份和历史信息；不是现价、现货或已验证库存。'}
        item['note']='公开历史事件档案；不重放补货，不生成历史报价或库存观测。'
        self.e.ingest(c,'catalog',item,key,'unknown',None,now,notify=False,record_quote=False)
        return bool(c.execute('SELECT 1 FROM products WHERE id=?',(key,)).fetchone())

    def safe_promotion_event(self,c,event,now):
        c.execute('SAVEPOINT promotion_event')
        try:
            result=self.promotion_event_metadata(c,event,now)
            c.execute('RELEASE promotion_event')
            return result
        except (ValueError,TypeError,KeyError,OverflowError):
            c.execute('ROLLBACK TO promotion_event');c.execute('RELEASE promotion_event')
            return False

    def promotion_history_batch(self,max_pages=8):
        """One bounded public history page, independent of the live notification cursor."""
        if self.name!='stockping':return 0,0,'disabled'
        prefix=self.name+'.promotion_history'
        done=self.e.get_cursor(prefix+'.done')
        if done:return 0,0,done
        cursor=self.e.get_cursor(prefix+'.cursor') or '0'
        pages=int(self.e.get_cursor(prefix+'.pages') or '0')
        if pages>=max_pages:
            with self.e.core.db(write=True) as c:self.e.cursor(c,prefix+'.done','limit')
            return 0,0,'limit'
        params=urllib.parse.urlencode({'since':cursor,'limit':200})
        _,_,raw=self.e.probe_json(prefix,self.base+'/events?'+params,timeout=20)
        if not isinstance(raw,dict):raise ValueError('promotion history response missing cursor')
        wrapper=raw.get('data') if isinstance(raw.get('data'),dict) else raw
        nxt=pick(wrapper,'next','next_cursor','nextCursor')
        if nxt is None:raise ValueError('promotion history response missing next cursor')
        rows=payload_rows(raw,('events','data','items','results'))
        if len(rows)>200 or (rows and str(nxt)==str(cursor)) or (str(nxt).isdigit() and str(cursor).isdigit() and int(nxt)<int(cursor)):raise ValueError('invalid promotion history cursor')
        now=int(time.time());pages+=1
        with self.e.core.db(write=True) as c:
            handled=sum(bool(self.safe_promotion_event(c,ev,now)) for ev in rows)
            self.e.cursor(c,prefix+'.cursor',nxt);self.e.cursor(c,prefix+'.pages',pages)
            done='complete' if not rows else 'limit' if pages>=max_pages else ''
            if done:self.e.cursor(c,prefix+'.done',done)
        return len(rows),handled,done

    def event_record(self, c, event, now, notify, sse_id=None, event_name=None):
        kind=str(pick(event,'type','event','kind','event_type') or event_name or '').lower().replace('-','_')
        if kind not in ('restock','soldout','sold_out','out_of_stock'):
            return False
        product=event.get('product') or event.get('item') or event.get('data')
        if not isinstance(product,dict):
            product={k:v for k,v in event.items() if k not in ('id','event_id','eventId','type','event','kind','ts','timestamp')}
            pid=pick(event,'product_id','productId','key','pid')
            if pid is not None:
                product['id']=pid
        else:
            product=dict(product)
        if not pick(product,'merchant','merchant_id','merchantId','provider','vendor','store'):
            product['merchant']=pick(event,'merchant','merchant_id','merchantId','provider','vendor')
        # Resolve event-only IDs through a previously mapped snapshot; do not invent names.
        n=self.normalize(product)
        event_has_quote=bool(n and n[0].get('price'))
        if not n:
            m=self.e.core.merchant(pick(product,'merchant','merchant_id','merchantId','provider','vendor','store'))
            rid=self.e.core.scalar(pick(product,'id','key','product_id','productId','pid'))
            if not m and ':' in rid:
                m=self.e.core.merchant(rid.split(':',1)[0])
            upstream=m+':'+rid
            dbrow=c.execute('SELECT p.payload FROM source_ids s JOIN products p ON p.id=s.product WHERE s.source=? AND s.upstream=?',(self.name,upstream)).fetchone()
            if not dbrow:
                return False
            item=json.loads(dbrow[0]);n=(item,upstream)
        item,upstream=n
        ts=self.observation_time(event,item,now,event=True)
        eid=pick(event,'event_id','eventId','id') or sse_id
        # Hash stable semantic content so SSE and long-poll duplicate deliveries converge.
        ttl=self.merchant_ttl(item['merchant'])
        if not fresh(ts,now,ttl):
            return False
        state='in' if kind=='restock' else 'out'
        digest=hashlib.sha256(f'{upstream}|{state}|{ts}'.encode()).hexdigest()
        if c.execute('INSERT OR IGNORE INTO seen_events VALUES(?,?,?)',(self.name,digest,now)).rowcount==0:
            return True
        known=c.execute("""SELECT 1 FROM source_ids s JOIN observations o ON o.product=s.product AND o.source=s.source
            WHERE s.source=? AND s.upstream=? AND o.status IN ('in','out')""",(self.name,upstream)).fetchone()
        self.e.ingest(c,self.name,item,upstream,state,ts,now,ttl=ttl,notify=notify,record_quote=event_has_quote,time_basis=self.time_basis(event,True))
        if notify and not known:
            accepted=c.execute("""SELECT 1 FROM source_ids s JOIN observations o ON o.product=s.product AND o.source=s.source
                WHERE s.source=? AND s.upstream=? AND o.status=? AND o.observed=?""",(self.name,upstream,state,ts)).fetchone()
            # Wait for the next normal complete snapshot to resolve any aliases.
            if accepted:self._last_gap_reconcile=-1e12
        return True

    def safe_event_record(self,c,event,now,notify,sse_id=None,event_name=None):
        # A bad binding or malformed product must not wedge a shared cursor or
        # roll back legitimate later merchant events. Roll back all writes for
        # only the invalid event, including its deduplication marker.
        c.execute('SAVEPOINT live_event')
        try:
            result=self.event_record(c,event,now,notify,sse_id,event_name)
            c.execute('RELEASE live_event')
            return result
        except (ValueError,TypeError,KeyError,OverflowError):
            c.execute('ROLLBACK TO live_event')
            c.execute('RELEASE live_event')
            LOG.warning('%s: skipped one invalid inventory event',self.name)
            return False

    def poll_events(self, wait=0):
        cursor=self.e.get_cursor(self.name+'.poll')
        # Cold boot: drain history without alerting; live observation comes from snapshot.
        initial=cursor is None or self.e.get_cursor(self.name+'.bootstrapped')!='1'
        params={'since':cursor or '0','limit':200}
        if wait:
            params['wait']=wait
        _,_,raw=self.e.probe_json(self.name+'.events',self.base+'/events?'+urllib.parse.urlencode(params),timeout=max(20,wait+15))
        if not isinstance(raw,dict):
            raise ValueError('events response missing cursor')
        wrapper=raw.get('data') if isinstance(raw.get('data'),dict) else raw
        nxt=pick(wrapper,'next','next_cursor','nextCursor')
        if nxt is None:
            raise ValueError('events response missing next cursor')
        rows=payload_rows(raw,('events','data','items','results'))
        now=int(time.time())
        handled=0
        if cursor is not None and str(cursor).isdigit() and str(nxt).isdigit() and int(nxt)<int(cursor):
            with self.e.core.db(write=True,priority=True) as c:
                c.execute('DELETE FROM source_cursor WHERE name IN (?,?,?)',(self.name+'.poll',self.name+'.sse',self.name+'.bootstrapped'))
                # Preserve recent semantic event fingerprints across reset.
            raise ValueError('upstream cursor reset; re-bootstrap without replay alerts')
        with self.e.core.db(write=True,priority=True) as c:
            # History can establish catalogue identity, never stock or notifications.
            if initial and self.name=='stockping':
                for ev in rows:self.safe_promotion_event(c,ev,now)
                if not rows:self.e.cursor(c,self.name+'.promotion_history.done','complete')
            if not initial:
                for ev in rows:
                    handled+=self.safe_event_record(c,ev,now,True)
            self.e.cursor(c,self.name+'.poll',nxt)
            if initial and not rows:
                self.e.cursor(c,self.name+'.bootstrapped','1')
            elif initial and str(nxt)==str(cursor or '0'):
                raise ValueError('history cursor did not advance')
            elif not initial and rows and str(nxt)==str(cursor):
                raise ValueError('live cursor did not advance')
            c.execute('DELETE FROM seen_events WHERE seen<?',(now-7*86400,))
        return len(rows),handled,initial

    def stream(self):
        headers={'Accept':'text/event-stream','Cache-Control':'no-cache'}
        previous=self.e.get_cursor(self.name+'.sse')
        if previous:
            headers['Last-Event-ID']=previous
        with self.e.client.open(self.base+'/stream',headers,timeout=45,allowed_hosts={urllib.parse.urlsplit(self.base).hostname}) as r:
            if 'text/event-stream' not in r.headers.get('Content-Type','').lower():
                raise ValueError('not an SSE response')
            self.e.health(self.name+'.stream','ok','SSE 已连接，等待事件')
            start=time.monotonic()
            for frame in sse_frames(r):
                if self.e.stop.is_set() or self._is_standby():
                    return
                if frame.get('heartbeat'):
                    self.e.health(self.name+'.stream','ok','SSE 心跳正常')
                if frame.get('data'):
                    try:
                        event=json.loads(frame['data'])
                    except ValueError:
                        self.e.health(self.name+'.stream','error','无法识别 SSE JSON')
                        raise
                    if isinstance(event,dict):
                        with self.e.core.db(write=True,priority=True) as c:
                            handled=self.safe_event_record(c,event,int(time.time()),True,frame.get('id'),frame.get('event'))
                            if frame.get('id'):
                                self.e.cursor(c,self.name+'.sse',frame['id'])
                    self.e.health(self.name+'.stream','ok' if isinstance(event,dict) and handled else 'standby','SSE 收到有效事件' if isinstance(event,dict) and handled else 'SSE 帧不是有效库存事件；等待快照校验')
                # Periodically reconnect to reconcile the durable long-poll cursor.
                if time.monotonic()-start>300:
                    return

    def _is_standby(self):
        if self.name != 'kunai':
            return False
        # A globally green snapshot is insufficient: the primary can be healthy
        # for one merchant while its stream or another merchant is broken.
        # Cache the SQL result briefly for high-frequency SSE frames.
        tick=time.monotonic()
        if tick-self._standby_cached[0]<5:return self._standby_cached[1]
        now=int(time.time());standby=False
        with self.e.core.db() as c:
            primary=c.execute("SELECT * FROM source_health WHERE name='stockping.snapshot'").fetchone()
            transport=c.execute("SELECT 1 FROM source_health WHERE name IN ('stockping.stream','stockping.events') AND status='ok' AND updated>=?",(now-180,)).fetchone()
            if primary and primary['status']=='ok' and now-primary['last_success']<self.e.ttl and transport:
                # Any live backup product lacking a fresh primary observation
                # keeps its event transport active. Source-priority dedup still applies.
                gap=c.execute("""SELECT 1 FROM observations b
                    WHERE b.source='kunai' AND b.status IN ('in','out')
                    AND b.observed<=? AND b.observed+b.ttl>=?
                    AND NOT EXISTS(SELECT 1 FROM observations p WHERE p.product=b.product
                    AND p.source='stockping' AND p.status IN ('in','out')
                    AND p.observed<=? AND p.observed+p.ttl>=?) LIMIT 1""",(now+5,now,now+5,now)).fetchone()
                standby=not bool(gap)
        self._standby_cached=(tick,standby)
        return standby

    def stream_loop(self):
        """Independent SSE worker: history backfill must not block new events."""
        delay=3
        while not self.e.stop.is_set():
            if self._is_standby():
                self.e.health(self.name+'.stream','standby','主源事件通道及备用商品覆盖正常；保留备用快照')
                self.e.stop.wait(15);continue
            self.begin_cycle(self.name+'.stream','stream')
            try:
                self.stream()
                result='standby';delay=3
                self.e.health(self.name+'.stream','standby','事件流断开，正在重连')
            except Exception as ex:
                self.e.health(self.name+'.stream','error',f'{type(ex).__name__}: {ex}')
                delay=max(min(delay*2,120),getattr(ex,'retry',0));result='error'
            self.finish_cycle(result,delay,self.name+'.stream')

    def promotion_history_loop(self):
        """One-time, low-frequency catalogue backfill cannot delay long polling."""
        prefix=self.name+'.promotion_history'
        while not self.e.stop.is_set():
            if self.e.get_cursor(prefix+'.done'):return
            if self.e.get_cursor(self.name+'.bootstrapped')!='1':
                if self.e.stop.wait(5):return
                continue
            delay=60
            try:
                _,_,done=self.promotion_history_batch()
                with self.e.core.db(write=True) as c:self.e.cursor(c,prefix+'.failures',0)
                if done:return
            except Exception as ex:
                failures=int(self.e.get_cursor(prefix+'.failures') or '0')+1
                with self.e.core.db(write=True) as c:
                    self.e.cursor(c,prefix+'.failures',failures)
                    if failures>=3:self.e.cursor(c,prefix+'.done','unavailable')
                LOG.warning('promotion history unavailable: %s',type(ex).__name__)
                if failures>=3:return
                delay=max(300,getattr(ex,'retry',0))
            if self.e.stop.wait(delay):return

    def event_loop(self):
        while not self.ready.wait(1):
            if self.e.stop.is_set():return
        if env_bool('SSE_ENABLED',True):
            threading.Thread(target=self.stream_loop,daemon=True,name=self.name+'-stream').start()
        else:
            self.e.health(self.name+'.stream','disabled','SSE 未启用；使用长轮询')
        if self.name=='stockping' and not self.e.get_cursor(self.name+'.promotion_history.done'):
            threading.Thread(target=self.promotion_history_loop,daemon=True,name='stockping-promotion-history').start()
        delay=3
        while not self.e.stop.is_set():
            if self._is_standby():
                self.e.health(self.name+'.events','standby','主源事件通道及备用商品覆盖正常；保留备用快照')
                self.e.stop.wait(15);continue
            self.begin_cycle(self.name+'.events','long_poll')
            try:
                n,h,initial=self.poll_events(0 if self.e.get_cursor(self.name+'.bootstrapped')!='1' else 30)
                self.e.health(self.name+'.events','standby' if initial or (n and not h) else 'ok',f'事件补偿：识别 {h}/{n}'+('；初始化历史游标' if initial else ''))
                delay=3
                # Don't hammer an endpoint that returns an empty response immediately.
                self.finish_cycle('ok',1 if n else 3,self.name+'.events')
            except Exception as ex:
                self.e.health(self.name+'.events','error',f'{type(ex).__name__}: {ex}')
                delay=max(min(delay*2,120),getattr(ex,'retry',0));self.finish_cycle('error',delay,self.name+'.events')


def sse_frames(stream):
    frame={};data=[]
    while True:
        line=stream.readline(65537)
        if not line:
            return
        if len(line)>65536:
            raise ValueError('SSE line too large')
        text=line.decode('utf-8').rstrip('\r\n')
        if not text:
            if data:
                frame['data']='\n'.join(data)
            if frame:
                yield frame
            frame={};data=[]
        elif text.startswith(':'):
            # Heartbeat does not refresh product timestamps.
            yield {'heartbeat':True}
        else:
            field,_,value=text.partition(':')
            if value.startswith(' '):
                value=value[1:]
            if field=='data':
                data.append(value)
                if sum(map(len,data))>1024*1024:
                    raise ValueError('SSE frame too large')
            elif field in ('event','id') and '\x00' not in value:
                frame[field]=value


class PPFlight(Adapter):
    URL='https://www.ppflight.com/api/public/v1/stock'
    def __init__(self,e):
        super().__init__(e,'ppflight',env_int('PPFLIGHT_INTERVAL'))
        self.etag=None
        self.updated=None

    def snapshot(self):
        now=int(time.time())
        # Refresh before expiry without inventing a new stock timestamp from HTTP 304.
        remaining=self.updated+self.e.ttl-now if self.updated is not None else 0
        headers={'If-None-Match':self.etag} if self.etag and fresh(self.updated,now,self.e.ttl) and remaining>self.interval+5 else {'Cache-Control':'no-cache'}
        code,h,raw=self.e.probe_json('ppflight.stock',self.URL,headers)
        now=int(time.time())
        if code==304:
            if not headers.get('If-None-Match') or not fresh(self.updated,now,self.e.ttl):
                self.etag=None;self.updated=None
                raise ValueError('304 without fresh conditional snapshot')
            return '304 未变化；保留原始快照时间'
        if not isinstance(raw,dict) or raw.get('schema')!='ppflight.public-stock.v1' or not isinstance(raw.get('sales_open'),bool) or not isinstance(raw.get('data'),list):
            raise ValueError('PPFlight schema mismatch')
        ts=unix(raw.get('updated_at'))
        if not fresh(ts,now,self.e.ttl):
            self.etag=None;self.updated=None
            self.e.record_contract('ppflight',{'updated_at':ts,'fresh_products':0,'reason_counts':{'missing_time' if ts is None else 'future' if ts>now+5 else 'stale':1}})
            raise ValueError('PPFlight snapshot timestamp missing or stale')
        rows=raw['data']; good=[]
        for r in rows:
            if not isinstance(r,dict) or not str(r.get('pid','')).isdigit() or int(r['pid'])<=0 or not isinstance(r.get('name'),str) or not r['name'].strip():
                raise ValueError('invalid PPFlight public plan')
            pid=str(r['pid']);state='unknown' if raw['sales_open'] else 'out'
            if raw['sales_open']:
                if r.get('state')=='available' and r.get('available') is True:
                    state='in'
                elif r.get('state')=='sold_out' and r.get('available') is False:
                    state='out'
            item={'id':'ppflight:'+pid,'merchant':'ppflight','pid':pid,'name':r['name'],'region':str(r.get('region') or ''),'kind':'unclassified','source':self.URL,'url':'','note':'官方公开 PID；非公开历史款不会自动映射。'}
            good.append((item,pid,state))
        if not good:
            raise ValueError('PPFlight returned no public plans')
        if len({pid for _,pid,_ in good})!=len(good):
            raise ValueError('duplicate PPFlight PID')
        with self.e.core.db(write=True) as c:
            for item,pid,state in good:
                self.e.ingest(c,self.name,item,pid,state,ts,now,record_quote=True,notify=raw['sales_open'])
            self.e.reconcile_snapshot(c,self.name,{self.e.identity(c,self.name,item,pid) for item,pid,_ in good},ts)
        self.etag=h.get('ETag');self.updated=ts
        count=sum(s in ('in','out') for _,_,s in good)
        self.e.record_contract('ppflight',{'updated_at':ts,'received_products':len(good),'fresh_products':count,'sales_open':raw['sales_open'],'reason_counts':{'ok':count,'unknown_stock':len(good)-count}})
        return f'{len(good)} 个公开 PID；{count} 个明确库存状态'


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text=[];self.forms=[];self.inputs=[];self.rows=[];self.row=None;self.cell=None;self.skip=0
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag in ('script','style'):
            self.skip+=1
        if self.skip:
            return
        if tag=='form': self.forms.append(a)
        if tag=='input': self.inputs.append(a)
        if tag=='tr': self.row=[]
        if tag in ('td','th') and self.row is not None: self.cell=[]
    def handle_endtag(self,tag):
        if tag in ('script','style') and self.skip:
            self.skip-=1
            return
        if self.skip:
            return
        if tag in ('td','th') and self.cell is not None:
            self.row.append(' '.join(' '.join(self.cell).split()));self.cell=None
        if tag=='tr' and self.row is not None:
            self.rows.append(self.row);self.row=None;self.cell=None
    def handle_data(self,text):
        if self.skip:
            return
        self.text.append(text)
        if self.cell is not None: self.cell.append(text)


def whmcs_state(html,url,pid,hosts,requested_url=None,expected_name=None):
    u=urllib.parse.urlsplit(url)
    if u.scheme!='https' or u.hostname not in hosts:return 'unknown'
    if not u.path.endswith('/cart.php'):
        # Only a merchant-reviewed exact slug/PID alias may identify a
        # redirected WHMCS error page. Never accept a generic category redirect.
        from discovery import product_link
        merchant=next((m for m in ('spartanhost','buyvm','bwh','dmit','greencloud','hostdare') if u.hostname in hosts_for(m)),None)
        if not merchant or not requested_url:return 'unknown'
        link=product_link(url,merchant,hosts)
        start=product_link(requested_url,merchant,hosts)
        if not link or not start or link[1]!=pid or start[1]!=pid or link[0]!=start[0]:return 'unknown'
        parser=PageParser();parser.feed(html)
        text=' '.join(' '.join(parser.text).split()).lower()
        if re.search(r'captcha|verify you are human|checking your browser|just a moment|access denied|cloudflare ray id|invalid product|product not found|no such product',text):return 'unknown'
        if re.search(r"\bwe are currently out of stock on this (?:plan|item|product)\b",text):return 'out'
        return 'unknown'
    p=PageParser();p.feed(html)
    query=dict(urllib.parse.parse_qsl(u.query))
    inputs={a.get('name'):a.get('value') for a in p.inputs if a.get('type','').lower()=='hidden'}
    if (query.get('pid') and query['pid']!=pid) or (inputs.get('pid') and inputs['pid']!=pid):return 'unknown'
    identified=query.get('pid')==pid or inputs.get('pid')==pid
    if not identified and requested_url and expected_name:
        start=urllib.parse.urlsplit(requested_url);sq=dict(urllib.parse.parse_qsl(start.query))
        if start.scheme=='https' and start.hostname==u.hostname and start.path.endswith('/cart.php') and sq.get('a')=='add' and sq.get('pid')==pid and query.get('a') in ('confproduct','configureproduct'):
            from discovery import Tree
            root=Tree(html)
            name=' '.join(str(expected_name).split()).casefold()
            identified=any(' '.join(n.text().split()).casefold()==name for n in root.root.walk() if n.tag in ('h1','h2','h3','h4','h5','strong','label'))
    if not identified:return 'unknown'
    text=' '.join(' '.join(p.text).split()).lower()
    if re.search(r'captcha|verify you are human|checking your browser|just a moment|access denied|cloudflare ray id|temporarily unavailable|maintenance mode|invalid product|product not found|no such product',text):
        return 'unknown'
    # Explicit product-specific stock messages, not incidental footer text.
    if re.search(r'\bwe are currently out of stock on this (?:plan|item|product)\b',text):return 'out'
    if re.search(r'(?:this (?:product|item)|the product you (?:selected|have selected|are trying to order)).{0,140}(?:out of stock|sold out|currently unavailable)|(?:out of stock|sold out).{0,90}(?:this product|try again later)|库存不足|此产品已售罄|该产品已售罄|目前该项目已暂时售罄',text):
        return 'out'
    # A product configuration page with matching PID and explicit configure action.
    query=dict(urllib.parse.parse_qsl(u.query))
    inputs={a.get('name'):a.get('value') for a in p.inputs if a.get('type','').lower()=='hidden'}
    form_config=any(re.search(r'configureproduct|(?:[?&])a=confproduct', (a.get('action') or '').lower()) for a in p.forms) or inputs.get('a')=='confproduct' or inputs.get('a')=='configureproduct'
    if identified and form_config and re.search(r'configure (?:product|your server)|product configuration|配置产品|配置您的',text):
        return 'in'
    return 'unknown'


class WHMCS(Adapter):
    def __init__(self,e):
        super().__init__(e,'whmcs',env_int('WHMCS_INTERVAL'))
        self.gap=env_int('WHMCS_REQUEST_GAP')
        self.next_due={};self.last_attempt={};self.backlog={};self.waiting_since={}
    def loop(self):
        # Independent merchant queues eliminate cross-merchant head-of-line
        # blocking; the shared merchant gate and global semaphore still bound
        # HTTP concurrency and respect Retry-After.
        merchants=sorted((set(self.e.config.get('whmcs_merchants',['buyvm','spartanhost','hostdare'])) & set(HOSTS) & set(REGISTRY)) - AGGREGATE_STOCK_ONLY - set(self.e.config.get('disabled_merchants',[])))
        reports={};lock=threading.Lock()
        def work(m):
            while not self.e.stop.is_set():
                job='whmcs.merchant.'+m;started=self.begin_cycle(job)
                try:
                    detail=self.snapshot(m);status='ok'
                except Exception as ex:
                    detail=fetch_error_detail(ex);status='error'
                with lock:reports[m]=(status,detail)
                delay=self.gap if self.backlog.get(m) else min(20,self.interval)
                current=time.monotonic()
                self.finish_cycle(status,max(self.gap,delay-(current-started),self.next_due.get(m,0)-current),job)
        for m in merchants:
            threading.Thread(target=work,args=(m,),name='whmcs-'+m,daemon=True).start()
        while not self.e.stop.is_set():
            with lock:current=list(reports.values())
            valid=sum(st=='ok' for st,_ in current)
            self.e.health(self.name+'.snapshot','ok' if valid else 'standby' if not merchants else 'error' if current else 'starting',f'{valid}/{len(merchants)} 个商家补测队列正常；独立截止时间调度')
            self.e.stop.wait(15)
    def snapshot(self,only_merchant=None,candidate_filter=None):
        rows=self.e.products(merchant=only_merchant); merchants=set(self.e.config.get('whmcs_merchants',['buyvm','spartanhost','hostdare']))-AGGREGATE_STOCK_ONLY
        candidates=[];seen=set()
        for r in rows:
            if candidate_filter is not None and not candidate_filter(r):continue
            m=r['merchant'];pid=r.get('pid');url=r.get('url')
            if m in self.e.config.get('disabled_merchants',[]) or m not in merchants or m not in HOSTS or not pid or not str(pid).isdigit() or not url:
                continue
            if m=='greencloud':
                from discovery import product_link
                link=product_link(url,m,HOSTS[m])
                # Old aggregate root-cart URLs, official billing URLs and
                # individually reviewed slug aliases all retain the same PID.
                if not link or link[1]!=pid or link[0]!=r['id']:continue
                url='https://www.greencloudvps.com/billing/cart.php?a=add&pid='+pid
            u=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(u.query))
            if u.scheme!='https' or u.hostname not in HOSTS[m] or not u.path.endswith('/cart.php') or q.get('pid')!=pid or q.get('a')!='add':
                continue
            if (m,pid) in seen:
                continue
            seen.add((m,pid))
            candidates.append((m,pid,r,u))
        if not candidates:
            if only_merchant:self.backlog[only_merchant]=False
            return '没有需要补测的已知官方 PID'
        count=0;attempted=0;errors=[]
        queues=defaultdict(list);stats=defaultdict(lambda:defaultdict(int))
        for row in candidates:queues[row[0]].append(row)
        # Bounded, deadline-aware batches. Keep the original request gap and
        # per-sweep cap; a backlog causes an earlier *next* sweep.
        with self.e.core.db() as c:
            watched={r[0] for r in c.execute('SELECT DISTINCT product FROM subs')}
            paused=probe_snoozes(c,int(time.time()))
        limit=env_int('WHMCS_MAX_PER_MERCHANT')
        now=int(time.time());mono=time.monotonic()
        for m,items in list(queues.items()):
            indexed={x[2]['id']:x for x in items}
            order=stock_refresh_schedule([x[2] for x in items],now,mono,self.last_attempt,self.interval,max(self.gap,env_int('DISCOVERY_GAP')),max(self.e.ttl,self.interval*3),watched,self.waiting_since)
            stats[m]['paused']=sum(k in paused for k in order)
            order=[k for k in order if k not in paused]
            self.backlog[m]=len(order)>limit
            stats[m]['candidates']=len(items)
            if self.next_due.get(m,0)-mono>self.gap:
                queues.pop(m,None);stats[m]['cooldown']=1;continue
            if not order:
                queues.pop(m,None);continue
            queues[m]=[indexed[k] for k in order[:limit]]
        # Round robin across merchants; a 429/503 skips that merchant for this sweep.
        while queues and not self.e.stop.is_set():
            eligible=[m for m in queues if time.monotonic()>=self.next_due.get(m,0)]
            if not eligible:
                wait=min(self.next_due.get(m,0) for m in queues)-time.monotonic()
                if self.e.stop.wait(max(.1,wait)):break
                continue
            for m in eligible:
                _,pid,r,u=queues[m].pop(0)
                if not queues[m]:del queues[m]
                if not self.e.claim_stock_check(r['id'],mono):continue
                self.next_due[m]=time.monotonic()+self.gap
                attempted+=1;stats[m]['attempted']+=1;self.last_attempt[r['id']]=time.monotonic()
                url=urllib.parse.urlunsplit(('https',u.netloc,u.path,urllib.parse.urlencode({'a':'add','pid':pid}),''))
                try:
                    code,h,body,final=self.e.merchant_get(m,url,{'Accept':'text/html','Cache-Control':'no-cache'},timeout=15,allowed_hosts=HOSTS[m])
                    html=body.decode('utf-8',errors='replace')
                    st=whmcs_state(html,final,pid,HOSTS[m],url,r.get('name')) if code==200 else 'unknown'
                    unlisted=code==200 and st=='unknown' and m=='bwh' and reviewed_unlisted_checkout(r,html,final,url)
                    now=int(time.time())
                    from discovery import direct_time
                    ttl=max(self.e.ttl,self.interval*3);ts=direct_time(h,now,ttl)
                    if ts is None:st='unknown'
                    with self.e.core.db(write=True) as c:
                        if st=='unknown' and not unlisted:
                            reason='expired_http_response' if ts is None else 'no_explicit_stock_signal'
                            if reason=='no_explicit_stock_signal' and m=='hostdare' and final!=url:
                                from discovery import product_link
                                target=product_link(final,m,HOSTS[m])
                                if not target or target[1]!=pid:reason='redirect_or_identity_unconfirmed'
                            self.e.check_product(c,r['id'],self.name,reason,now,ts)
                        else:
                            self.e.ingest(c,self.name,r,m+':'+pid,st,ts,now,ttl=ttl,check_reason='confirmed_unlisted' if unlisted else None)
                    count+=st!='unknown';stats[m]['valid']+=int(st!='unknown')
                except Exception as ex:
                    stats[m]['errors']+=int(not getattr(ex,'deferred',False));stats[m]['deferred']+=int(getattr(ex,'deferred',False));errors.append(fetch_error_detail(ex));self.next_due[m]=time.monotonic()+max(self.gap,getattr(ex,'retry',60))
                    match=re.fullmatch(r'HTTP (\d{3})',str(ex))
                    reason='http_'+match.group(1) if match else 'transport_error'
                    if not getattr(ex,'deferred',False):
                        with self.e.core.db(write=True) as c:self.e.check_product(c,r['id'],self.name,reason,int(time.time()))
                    queues.pop(m,None)
                finally:
                    self.e.release_stock_check(r['id'])

        for m,s in stats.items():
            if s['cooldown']:continue
            self.e.health('whmcs.merchant.'+m,'ok' if s['valid'] else 'error' if s['attempted'] else 'standby',f"{s['valid']}/{s['attempted']} 明确库存，{s['candidates']} 候选，{s['paused']} 延后，{s['errors']} 请求失败，{s['deferred']} 冷却跳过")
        if attempted and not count:
            raise ValueError(f'{attempted} 个商品页未取得明确库存；'+('; '.join(errors)[:100] if errors else '页面规则待真实样本验证'))
        return f'{count}/{attempted} 个本轮有效商品页观测；{len(candidates)} 个待补测 PID'


def dmit_model(name):
    text=re.sub(r'[^a-z0-9.]','',str(name or '').casefold())
    text=text.removeprefix('pvm.').replace('shinawaga','shinagawa')
    return text


class VMRack(Adapter):
    URL='https://www.vmrack.net/pricing'
    PAGES=(URL,'https://www.vmrack.net/zh-CN/pricing')
    def __init__(self,e):
        super().__init__(e,'vmrack',env_int('VMRACK_INTERVAL'))
        self.flash_due=0
        self.last_report={}

    @staticmethod
    def mode(item):
        if item.get('bandwidth_mode'):return item['bandwidth_mode']
        t=' '.join(str(item.get(k) or '') for k in ('specs','traffic'))
        if re.search(r'不限流量|无限流量|unlimited|unmetered',t,re.I):return '无限流量'
        if re.search(r'(?:GB|TB|G|T)\s*/\s*(?:月|month|mo)',t,re.I):return '流量计费'
        if re.search(r'固定带宽|fixed bandwidth',t,re.I):return '固定带宽'
        return ''

    @classmethod
    def identity_key(cls,item):
        from features import price_fields
        cycle=(price_fields(item.get('price')) or {}).get('cycle','')
        name=str(item.get('name') or '').strip().upper()
        region='LAX' if re.search(r'LAX|洛杉矶|洛杉磯|Los Angeles',str(item.get('region')),re.I) else str(item.get('region') or '').strip().casefold()
        dc=item.get('datacenter') or next(iter(re.findall(r'DC[12]',name)),'')
        return '|'.join((name,region,str(dc).replace('LAX-',''),cls.mode(item),cycle))

    def parse(self,html):
        from vmrack_nuxt import parse
        return parse(html)

    def reconcile_nuxt(self,c,item,pid,unique_name):
        # Existing exact official IDs and aliases always win. Never merge
        # name-only archived/flash offers into regular packages.
        canonical=item['id'];resolved=contract.resolve_alias(c,canonical)
        if c.execute('SELECT 1 FROM products WHERE id=?',(resolved,)).fetchone():
            item['id']=resolved;return
        candidates=[]
        for row in c.execute("SELECT id,payload FROM products WHERE json_extract(payload,'$.merchant')='vmrack'"):
            p=json.loads(row['payload'])
            if str(p.get('pid') or '')==pid or str(p.get('url') or '').rstrip('/').endswith('/flash-deals/'+pid):
                candidates.append(row['id'])
        if len(candidates)!=1:return
        target=candidates[0]
        c.execute('INSERT OR IGNORE INTO product_aliases VALUES(?,?,?)',(canonical,self.e.core.token_for(canonical),target))
        item['id']=target

    def get_page(self,url,expected_pid=None):
        from vmrack_nuxt import HOSTS,parse,raw_rows
        from discovery import direct_time
        code,h,body,final=self.e.merchant_get('vmrack',url,{'Accept':'text/html','Cache-Control':'no-cache'},allowed_hosts=HOSTS)
        if code!=200:raise ValueError('unexpected VMRack response')
        now=int(time.time());ttl=max(self.e.ttl,self.interval*3)
        ts=direct_time(h,now,ttl)
        if ts is None:raise ValueError('VMRack cached snapshot expired')
        html=body.decode('utf-8',errors='replace')
        return parse(html,final,expected_pid),raw_rows(html,expected_pid),ts

    def snapshot(self):
        from vmrack_nuxt import URL,FALLBACK,FLASH_IDS,offer_identity
        errors=[];rows=[];raw=[];ts=None
        for url in (URL,FALLBACK):
            try:rows,raw,ts=self.get_page(url);break
            except FetchError:raise
            except ValueError as ex:errors.append(str(ex))
        if not rows:raise ValueError('VMRack Nuxt: '+'; '.join(errors))
        now=int(time.time());ttl=max(self.e.ttl,self.interval*3)
        valid=0;flash=[]
        with self.e.core.db(write=True) as c:
            first=not c.execute("SELECT 1 FROM meta WHERE key='vmrack_nuxt_v1'").fetchone()
            if first:
                c.execute("DELETE FROM observations WHERE source='vmrack'")
                c.execute("DELETE FROM pending WHERE source='vmrack'")
                c.execute("INSERT INTO meta VALUES('vmrack_nuxt_v1','1')")
            for item,pid,st in rows:
                self.reconcile_nuxt(c,item,pid,False)
                self.e.ingest(c,self.name,item,pid,st,ts if st in ('in','out') else None,now,ttl=ttl,notify=not first,record_quote=bool(item.get('price')),check_reason=None if st in ('in','out') else 'unverified_stock_enum')
                valid+=st in ('in','out')
        # Flash detail pages are separate exact identities, not aliases of
        # a similarly named regular package. A missing record is not sold out.
        if time.monotonic()>=self.flash_due:
            self.flash_due=time.monotonic()+max(600,self.interval)
            urls={pid:'https://www.vmrack.net/vps/flash-deals/'+pid+'/' for pid in FLASH_IDS}
            for p in self.e.products(merchant='vmrack'):
                url=p.get('url') or '';pid=offer_identity(url)
                if pid:urls[pid]=url
            for pid,url in sorted(urls.items())[:12]:
                try:
                    offers,fields,observed=self.get_page(url,pid)
                    with self.e.core.db(write=True) as c:
                        for item,key,st in offers:
                            self.reconcile_nuxt(c,item,key,False)
                            self.e.ingest(c,self.name,item,key,st,observed if st in ('in','out') else None,int(time.time()),ttl=max(ttl,1800),notify=not first,record_quote=bool(item.get('price')),check_reason=None if st in ('in','out') else 'unverified_stock_enum')
                    flash.append({'id':pid,'rows':fields,'matched':len(offers)})
                except Exception as ex:
                    flash.append({'id':pid,'error':str(ex)[:160]})
                    if getattr(ex,'retry',0):break
        self.last_report={'regular':raw,'regular_observed':ts,'regular_verified':valid,'flash':flash}
        detail=f'{valid}/{len(rows)} 个常规 SKU 明确库存；{len(flash)} 个独立活动页检查'
        if valid!=len(rows):raise (CoverageIncomplete if valid else ValueError)(detail)
        return detail
