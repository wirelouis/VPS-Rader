"""P2/P3: source-scoped quotes, structured filters, private condition subscriptions."""
import json,re,shlex,time
import radar_time as rt
import catalog_quality
import catalog_display
from decimal import Decimal,InvalidOperation
from registry import REGISTRY, RETIRED

RESOURCE_KEYS={'min_cpu','min_ram','min_disk','min_traffic','min_bandwidth'}
RULE_KEYS={'merchant','keyword','keyword_all','region','kind','route','currency','cycle','max_price'}|RESOURCE_KEYS
CYCLES={'month':'month','monthly':'month','mo':'month','月':'month','月付':'month','每月':'month','quarter':'quarter','quarterly':'quarter','季':'quarter','季付':'quarter','year':'year','yearly':'year','annual':'year','annually':'year','yr':'year','年':'year','年付':'year','每年':'year','半年':'halfyear','半年付':'halfyear','halfyear':'halfyear','semiannual':'halfyear','semiannually':'halfyear'}
CURRENCIES={'$':'USD','US$':'USD','USD':'USD','CNY':'CNY','RMB':'CNY','¥':'CNY','￥':'CNY','元':'CNY','EUR':'EUR','€':'EUR','GBP':'GBP','£':'GBP','HKD':'HKD','JPY':'JPY','TWD':'TWD','CAD':'CAD','AUD':'AUD','SGD':'SGD'}
# Bare symbols are interpreted as conventional catalogue display units; explicit currencies win.
# Avoid matching approximate, discounted, multi-price, or multiple-billing-period text.
PRICE_RE=re.compile(r'^\s*(?:(US\$|USD|CNY|RMB|HKD|JPY|TWD|CAD|AUD|SGD|EUR|GBP|[$¥￥€£])\s*)?(\d+(?:\.\d{1,4})?)\s*(USD|CNY|RMB|HKD|JPY|TWD|CAD|AUD|SGD|EUR|GBP|元)?\s*(?:/\s*|\s+)?(month(?:ly)?|mo|quarter(?:ly)?|year(?:ly)?|yr|annual(?:ly)?|halfyear|月付|每月|月|季付|季|半年付|半年|年付|每年|年)\s*$',re.I)

def price_fields(text):
    m=PRICE_RE.fullmatch(str(text or ''))
    if not m:return {}
    a,num,b,cycle=m.groups();ca=CURRENCIES.get((a or '').upper());cb=CURRENCIES.get((b or '').upper())
    if a and b and ca!=cb and a not in ('$','¥','￥'):return {}
    cur=cb or ca
    if not cur:return {}
    try:n=Decimal(num)
    except InvalidOperation:return {}
    if n<0 or n>10000000:return {}
    return {'currency':cur,'amount':float(n),'cycle':CYCLES[cycle.lower()]}

def init(c):
    c.executescript('''
    CREATE TABLE IF NOT EXISTS quotes(product TEXT NOT NULL, source TEXT NOT NULL, price TEXT NOT NULL,
      first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, PRIMARY KEY(product,source));
    CREATE TABLE IF NOT EXISTS price_history(id INTEGER PRIMARY KEY AUTOINCREMENT, product TEXT NOT NULL,
      source TEXT NOT NULL, price TEXT NOT NULL, seen INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS prices_product ON price_history(product,id);
    CREATE INDEX IF NOT EXISTS events_recent ON events(ts DESC,id DESC);
    CREATE TABLE IF NOT EXISTS rules(id INTEGER PRIMARY KEY AUTOINCREMENT, chat INTEGER NOT NULL,
      filters TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(chat,filters));
    CREATE INDEX IF NOT EXISTS rules_chat ON rules(chat);
    CREATE INDEX IF NOT EXISTS subs_product ON subs(product,chat);
    CREATE INDEX IF NOT EXISTS outbox_ready ON outbox(sent,next_try,event);
    ''')
    cols={r['name'] for r in c.execute('PRAGMA table_info(outbox)')}
    for name,definition in [('delivery_state',"TEXT DEFAULT 'pending'"),('finished_at','INTEGER DEFAULT 0'),('last_error',"TEXT DEFAULT ''"),('queued_at_ms','INTEGER DEFAULT 0'),('delivered_at_ms','INTEGER DEFAULT 0')]:
        if name not in cols:c.execute('ALTER TABLE outbox ADD COLUMN '+name+' '+definition)
    c.execute("UPDATE outbox SET delivery_state='closed_legacy' WHERE sent=1 AND delivery_state='pending'")
    if not c.execute("SELECT 1 FROM meta WHERE key='quotes_v3'").fetchone():
        # Reference archive prices are NOT copied into observed history.
        c.execute("INSERT INTO meta VALUES('quotes_v3','1')")

def record_quote(c,key,source,price,seen):
    if not isinstance(price,str) or not price.strip() or len(price)>250:return
    price=' '.join(price.split());old=c.execute('SELECT * FROM quotes WHERE product=? AND source=?',(key,source)).fetchone()
    if old and seen<old['last_seen']:return
    if not old or old['price']!=price:
        if old and seen==old['last_seen']:return
        c.execute('INSERT INTO price_history(product,source,price,seen) VALUES(?,?,?,?)',(key,source,price,seen))
    c.execute('''INSERT INTO quotes(product,source,price,first_seen,last_seen) VALUES(?,?,?,?,?)
      ON CONFLICT(product,source) DO UPDATE SET price=excluded.price,last_seen=excluded.last_seen''',(key,source,price,seen,seen))

def attach_quotes(c,rows,now,ttl=rt.PRICE_TTL_S):
    all_quotes={}
    for r in c.execute('SELECT * FROM quotes ORDER BY last_seen DESC,source'):
        all_quotes.setdefault(r['product'],[]).append(dict(r))
    for p in rows:
        quotes=all_quotes.get(p['id'],[]);p['quotes']=quotes
        fresh=[q for q in quotes if rt.fresh(q['last_seen'],now,ttl)]
        # Use recent quote from winning stock source if available; otherwise label observed quote source.
        q=next((q for q in fresh if q['source']==p.get('inventory_source') and price_fields(q['price'])),None)
        if q is None:q=next((q for q in fresh if q['source']!='catalog' and price_fields(q['price'])),None)
        if q is None:q=fresh[0] if fresh else None
        p['quote']=q or None
        p['quote_expires_at']=rt.expiry(q['last_seen'],ttl) if q else 0
        p['price_checked_at']=q['last_seen'] if q and q['source']!='catalog' else None
        p['price_filter']=price_fields(q['price']) if q and q['source']!='catalog' else {}
        p['reference_price_filter']=price_fields(p.get('price'))

def parse_rule(text,canonical=lambda x:x.lower()):
    parts=shlex.split(text)
    if not parts or len(parts)>len(RULE_KEYS):raise ValueError('请填写有效订阅条件。')
    obj={}
    for part in parts:
        k,sep,v=part.partition('=');k=k.lower();v=v.strip()
        if not sep or k not in RULE_KEYS or not v or len(v)>150 or k in obj:raise ValueError('条件格式为 merchant=dmit或 keyword=MALIBU|CORONA；含空格的值请用引号。')
        if k=='merchant':
            vals=sorted(set(canonical(x.strip()) for x in v.split('|') if x.strip()))
            if not vals or any(x not in REGISTRY for x in vals):raise ValueError('商家未收录；请使用 /merchants 查看商家标识。')
            obj[k]=vals
        elif k in ('keyword','keyword_all','region','route'):
            vals=sorted(set(x.strip().casefold() for x in v.split('|') if x.strip()))
            if not vals or len(vals)>10:raise ValueError('每项最多 10 个候选值。')
            obj[k]=vals
        elif k=='kind':
            vals=sorted(set(x.strip().lower() for x in v.split('|')))
            if not vals or any(x not in ('special','historical','regular','unclassified') for x in vals):raise ValueError('类型使用 special、historical、regular 或 unclassified。')
            obj[k]=vals
        elif k=='currency':
            cur=v.upper()
            if cur not in set(CURRENCIES.values()):raise ValueError('不支持的币种。')
            obj[k]=cur
        elif k=='cycle':
            if v.lower() not in CYCLES:raise ValueError('账期使用 month、quarter、year 或 halfyear。')
            obj[k]=CYCLES[v.lower()]
        elif k in RESOURCE_KEYS:
            try:n=Decimal(v)
            except InvalidOperation:raise ValueError('配置下限必须为数字。') from None
            if not n.is_finite() or n<=0 or n>100000000:raise ValueError('配置下限超出范围。')
            obj[k]=float(n)
        elif k=='max_price':
            try:n=Decimal(v)
            except InvalidOperation:raise ValueError('价格必须为数字。') from None
            if not n.is_finite() or n<0 or n>10000000:raise ValueError('价格超出范围。')
            obj[k]=float(n)
    if 'max_price' in obj and not {'currency','cycle'}<=obj.keys():raise ValueError('价格上限必须同时指定币种 currency 和账期 cycle。')
    return obj

def rule_text(rule):
    return ' · '.join(k+'='+('|'.join(v) if isinstance(v,list) else str(v)) for k,v in sorted(rule.items()))

def match(rule,p):
    p=catalog_quality.normalize(p)
    if p.get('merchant') in RETIRED or catalog_quality.non_vps(p):return False
    if 'region' in rule and not any(result if (result:=catalog_display.region_match(term,p)) is not None else catalog_quality.region_matches(term,p) for term in rule['region']):return False
    for k in ('merchant','kind'):
        if k in rule and p.get(k) not in rule[k]:return False
    searchable=' '.join(str(p.get(x,'') or '') for x in ('name','id','merchant','region','specs','traffic','route')).casefold()
    if 'keyword' in rule and not any(term in searchable for term in rule['keyword']):return False
    if 'keyword_all' in rule and not all(term in searchable for term in rule['keyword_all']):return False
    if 'route' in rule and not any(catalog_display.route_match(term,p) for term in rule['route']):return False
    if RESOURCE_KEYS & rule.keys():
        specs=catalog_display.product_specs(p)
        for k,field in [('min_cpu','cpu'),('min_ram','ram_mb'),('min_disk','disk_gb'),('min_traffic','traffic_gb'),('min_bandwidth','bandwidth_mbps')]:
            if k not in rule:continue
            if k=='min_traffic' and specs['traffic_unlimited']:continue
            value=specs[field]
            if value is None or value<rule[k]:return False
    if {'currency','cycle','max_price'} & rule.keys():
        price=p.get('price_filter') or {}
        if not price:return False
        if 'currency' in rule and rule['currency']!=price['currency']:return False
        if 'cycle' in rule and rule['cycle']!=price['cycle']:return False
        if 'max_price' in rule and price['amount']>rule['max_price']:return False
    return True

def current_quote(c,key,now,source=None):
    # Same canonical product only, observed within 15 minutes. A direct inventory
    # API can omit price (PPFlight); a recent labelled aggregate quote is usable.
    # Directory-only quotes are excluded from alert matching.
    rows=c.execute("SELECT * FROM quotes WHERE product=? AND source NOT IN ('catalog') AND last_seen>=? AND last_seen<=? ORDER BY (source=?) DESC,last_seen DESC,source",(key,now-900,now+5,source or '')).fetchall()
    return next((r for r in rows if price_fields(r['price'])),None)

def alert_quote(c,key,now,source):
    # Match alerts against the same quote displayed in the sent message.
    if source in ('ppflight','ovh','vmrack','official','detail','whmcs','custom'):
        return current_quote(c,key,now,source)
    if not source:return None
    row=c.execute('SELECT * FROM quotes WHERE product=? AND source=? AND last_seen>=? AND last_seen<=?',(key,source,now-900,now+5)).fetchone()
    return row if row and price_fields(row['price']) else None

def eligible_chats(c,p,now,source=None):
    if p.get('merchant') in RETIRED or catalog_quality.non_vps(p):return set()
    chats={r['chat'] for r in c.execute('SELECT chat FROM subs WHERE product=?',(p['id'],))}
    # Conditions are only checked against actual recently observed quotes, not historic reference prices.
    p=dict(p);q=alert_quote(c,p['id'],now,source)
    p['price_filter']=price_fields(q['price']) if q and q['source']!='catalog' else {}
    for r in c.execute('SELECT chat,filters FROM rules WHERE enabled=1'):
        try:
            if match(json.loads(r['filters']),p):chats.add(r['chat'])
        except (ValueError,KeyError,TypeError):continue
    return chats

def add_rule(c,chat,rule):
    encoded=json.dumps(rule,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    old=c.execute('SELECT id FROM rules WHERE chat=? AND filters=?',(chat,encoded)).fetchone()
    if old:return old[0]
    if c.execute('SELECT count(*) FROM rules WHERE chat=?',(chat,)).fetchone()[0]>=100:raise ValueError('最多保存 100 条条件订阅。')
    return c.execute('INSERT INTO rules(chat,filters,created) VALUES(?,?,?)',(chat,encoded,int(time.time()))).lastrowid

def history(c,key):
    return {'stock':[dict(r) for r in c.execute('SELECT kind,ts,source FROM events WHERE product=? ORDER BY id DESC LIMIT 100',(key,))],
            'prices':[dict(r) for r in c.execute('SELECT source,price,seen FROM price_history WHERE product=? ORDER BY id DESC LIMIT 100',(key,))]}
