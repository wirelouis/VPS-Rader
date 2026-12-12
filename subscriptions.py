"""Private Telegram-linked web sessions. Tokens are never put in a URL or persisted in plaintext."""
import hashlib
import hmac
import json
import re
import secrets
import shlex
import time

import features
from registry import RETIRED

PAIR_TTL = 300
PAIR_ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
PAIR_FAILURE_LIMIT = 12
PAIR_RE = re.compile(r'[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{12}\Z')
SESSION_TTL = 90*86400
TEMP_TTL = 86400
DEVICE_LIMIT = 10
TOUCH_INTERVAL = 3600
TOKEN_RE = re.compile(r'[A-Za-z0-9_-]{32,64}\Z')


def init(c):
    from radar_db import statements
    statements(c,'''
    CREATE TABLE IF NOT EXISTS web_pairs(hash TEXT PRIMARY KEY, chat INTEGER NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS web_pair_attempts(peer TEXT PRIMARY KEY, window INTEGER NOT NULL, count INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS web_sessions(hash TEXT PRIMARY KEY, chat INTEGER NOT NULL, expires INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS web_sessions_chat ON web_sessions(chat);
    CREATE TABLE IF NOT EXISTS web_test_cooldown(chat INTEGER PRIMARY KEY, last_sent INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS web_session_meta(hash TEXT PRIMARY KEY REFERENCES web_sessions(hash), device TEXT NOT NULL UNIQUE, label TEXT NOT NULL, created INTEGER NOT NULL, used INTEGER NOT NULL, remember INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS web_pair_claims(hash TEXT PRIMARY KEY, proof_hash TEXT NOT NULL, session_hash TEXT NOT NULL, expires INTEGER NOT NULL, chat INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS account_favorites(chat INTEGER NOT NULL, product TEXT NOT NULL, PRIMARY KEY(chat,product));
    CREATE TABLE IF NOT EXISTS telegram_reauth(chat INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS telegram_delivery(chat INTEGER PRIMARY KEY, state TEXT NOT NULL, checked INTEGER NOT NULL);
    ''')
    # PPFlight aliases may predate account favorites. Resolve the whole chain
    # once, preserving ambiguous or missing destinations for later review.
    from radar_contract import resolve_alias
    for old, in c.execute("""SELECT DISTINCT f.product FROM account_favorites f
            JOIN product_aliases a ON a.old_id=f.product""").fetchall():
        try:
            target=resolve_alias(c,old)
        except ValueError:
            continue
        if target!=old and c.execute('SELECT 1 FROM products WHERE id=?',(target,)).fetchone():
            c.execute('INSERT OR IGNORE INTO account_favorites SELECT chat,? FROM account_favorites WHERE product=?',(target,old))
            c.execute('DELETE FROM account_favorites WHERE product=?',(old,))
    # Additive migration: preserve all existing token hashes and device IDs.
    if 'browser_key' not in {r['name'] for r in c.execute('PRAGMA table_info(web_session_meta)')}:
        c.execute("ALTER TABLE web_session_meta ADD COLUMN browser_key TEXT NOT NULL DEFAULT ''")
    c.execute('CREATE INDEX IF NOT EXISTS web_session_browser ON web_session_meta(browser_key)')
    now=int(time.time())
    for row in c.execute('SELECT hash,expires FROM web_sessions WHERE expires>? AND hash NOT IN (SELECT hash FROM web_session_meta)',(now,)).fetchall():
        c.execute('INSERT INTO web_session_meta(hash,device,label,created,used,remember) VALUES(?,?,?,?,?,?)',(row['hash'],secrets.token_hex(12),'旧版浏览器',now,now-TOUCH_INTERVAL,1))
    cleanup(c,now)
    cols = {r['name'] for r in c.execute('PRAGMA table_info(rules)')}
    if 'enabled' not in cols:
        c.execute('ALTER TABLE rules ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1')


def digest(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def valid(token):
    return isinstance(token, str) and bool(TOKEN_RE.fullmatch(token))


def normalize_pair(code):
    """Manual codes are case-insensitive; old in-flight tokens are not."""
    if not isinstance(code,str) or len(code)>128:return None
    code=code.strip()
    if valid(code):return code
    compact=re.sub(r'[\s-]','',code).upper()
    return compact if PAIR_RE.fullmatch(compact) else None


def pair_permitted(c,peer,now):
    row=c.execute('SELECT window,count FROM web_pair_attempts WHERE peer=?',(peer,)).fetchone()
    return not row or row['window']!=now//60 or row['count']<PAIR_FAILURE_LIMIT


def record_pair_failure(c,peer,now):
    window=now//60
    c.execute('DELETE FROM web_pair_attempts WHERE window<?',(window-1,))
    c.execute('INSERT INTO web_pair_attempts VALUES(?,?,1) ON CONFLICT(peer) DO UPDATE SET count=CASE WHEN window=excluded.window THEN count+1 ELSE 1 END,window=excluded.window',(peer,window))


def create_pair(c, chat, now=None):
    now = int(time.time()) if now is None else now
    c.execute('DELETE FROM web_pairs WHERE expires<=? OR chat=?', (now, chat))
    c.execute('DELETE FROM web_sessions WHERE expires<=?', (now,))
    for _ in range(8):
        code=''.join(secrets.choice(PAIR_ALPHABET) for _ in range(12))
        key=digest(code)
        if c.execute('SELECT 1 FROM web_pair_claims WHERE hash=? AND expires>?',(key,now)).fetchone():continue
        if c.execute('INSERT OR IGNORE INTO web_pairs VALUES(?,?,?)',(key,chat,now+PAIR_TTL)).rowcount:
            return '-'.join(code[i:i+4] for i in range(0,12,4))
    raise RuntimeError('Could not allocate a unique pairing code')


def cleanup(c,now):
    c.execute('DELETE FROM web_sessions WHERE expires<=?',(now,))
    c.execute('DELETE FROM web_session_meta WHERE hash NOT IN (SELECT hash FROM web_sessions)')
    c.execute('DELETE FROM web_pair_claims WHERE expires<=? OR session_hash NOT IN (SELECT hash FROM web_sessions)',(now,))

def device_label(ua):
    text=str(ua or '')[:500]
    osname=next((n for needle,n in [('Android','Android'),('iPhone','iOS'),('iPad','iPadOS'),('Windows','Windows'),('Macintosh','macOS'),('Linux','Linux')] if needle in text),'未知设备')
    browser=next((n for needle,n in [('Edg/','Edge'),('EdgiOS','Edge'),('OPR/','Opera'),('Firefox','Firefox'),('FxiOS','Firefox'),('CriOS','Chrome'),('Chrome','Chrome'),('Safari','Safari')] if needle in text),'浏览器')
    return osname+' · '+browser

def browser_key(value):
    # Non-authorizing, site-local random identifier, never a UA fingerprint.
    return digest(value) if isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) else ''


def associate_browser(c,token,key,now=None):
    if not key:return False
    row=session_info(c,token,now)
    if not row or row.get('browser_key'):return False
    # Passive authenticated validation must never invalidate another session.
    other=c.execute('SELECT 1 FROM web_session_meta m JOIN web_sessions s ON s.hash=m.hash WHERE s.chat=? AND s.hash<>? AND s.expires>? AND m.browser_key=?',
                    (row['chat'],row['hash'],int(time.time()) if now is None else now,key)).fetchone()
    if other:return False
    return bool(c.execute('UPDATE web_session_meta SET browser_key=? WHERE hash=?',(key,row['hash'])).rowcount)


def recovery_token(proof,kind,key):
    return hmac.new(proof.encode('ascii'),('radar-session-v2:'+kind+':'+key).encode('ascii'),hashlib.sha256).hexdigest()

def session_info(c,token,now=None):
    if not valid(token):return None
    now=int(time.time()) if now is None else now
    row=c.execute('SELECT s.*,m.device,m.label,m.created,m.used,m.remember,m.browser_key FROM web_sessions s LEFT JOIN web_session_meta m ON m.hash=s.hash WHERE s.hash=? AND s.expires>?',(digest(token),now)).fetchone()
    return dict(row) if row else None

def issue_session(c,chat,remember=True,label='浏览器',now=None,token=None,replace_hash=None,browser=''):
    now=int(time.time()) if now is None else now
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    cleanup(c,now)
    # Only after successful Telegram authorization. Exact browser bindings
    # are account-scoped and never authenticate requests.
    browser=browser if isinstance(browser,str) and re.fullmatch(r'[0-9a-f]{64}',browser) else ''
    current=c.execute('SELECT s.hash,s.chat,m.device,m.created,m.browser_key FROM web_sessions s LEFT JOIN web_session_meta m ON m.hash=s.hash WHERE s.hash=?',(replace_hash,)).fetchone() if replace_hash else None
    if not browser and current and current['browser_key']:browser=current['browser_key']
    matches=c.execute('SELECT s.hash,s.chat,m.device,m.created,m.browser_key FROM web_sessions s JOIN web_session_meta m ON m.hash=s.hash WHERE s.chat=? AND m.browser_key=? ORDER BY m.used DESC,m.device',(chat,browser)).fetchall() if browser else []
    replacements={r['hash']:r for r in matches}
    if current:replacements[current['hash']]=current
    canonical=next((r for r in matches if current and r['hash']==current['hash']),None) or (matches[0] if matches else current if current and current['chat']==chat else None)
    count=c.execute('SELECT COUNT(*) FROM web_sessions WHERE chat=?',(chat,)).fetchone()[0]
    if count-sum(r['chat']==chat for r in replacements.values())>=DEVICE_LIMIT:return {'state':'limit'}
    token=token or secrets.token_urlsafe(32)
    device=canonical['device'] if canonical and canonical['device'] else secrets.token_hex(12)
    created=canonical['created'] if canonical and canonical['created'] else now
    for key in replacements:
        c.execute('DELETE FROM web_sessions WHERE hash=?',(key,))
        c.execute('DELETE FROM web_session_meta WHERE hash=?',(key,))
    expires=now+(SESSION_TTL if remember else TEMP_TTL)
    key=digest(token)
    c.execute('INSERT INTO web_sessions VALUES(?,?,?)',(key,chat,expires))
    c.execute('INSERT INTO web_session_meta(hash,device,label,created,used,remember,browser_key) VALUES(?,?,?,?,?,?,?)',(key,device,label,created,now,int(remember),browser))
    return {'state':'connected','token':token,'expires_in':expires-now,'remember':bool(remember)}


def renew(c,token,now=None,force_cookie=False):
    now=int(time.time()) if now is None else now
    row=session_info(c,token,now)
    if not row:return None
    remember=bool(row['remember'] if row['remember'] is not None else 1)
    if row['used'] is None:
        c.execute('INSERT OR IGNORE INTO web_session_meta(hash,device,label,created,used,remember) VALUES(?,?,?,?,?,?)',(row['hash'],secrets.token_hex(12),'旧版浏览器',now,now-TOUCH_INTERVAL,1))
    if now-(row['used'] or 0)>=TOUCH_INTERVAL:
        expires=now+SESSION_TTL if remember else row['expires']
        c.execute('UPDATE web_sessions SET expires=? WHERE hash=?',(expires,row['hash']))
        c.execute('UPDATE web_session_meta SET used=? WHERE hash=?',(now,row['hash']))
        return {'token':token,'remember':remember,'expires_in':expires-now}
    if force_cookie:return {'token':token,'remember':remember,'expires_in':row['expires']-now}
    return None

def exchange(c,code,now=None,remember=True,label='浏览器',proof=None,replace_hash=None,allowed=lambda chat:True,browser=''):
    now=int(time.time()) if now is None else now
    code=normalize_pair(code)
    if not code or proof is not None and not valid(proof):return None
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    key=digest(code)
    if proof:
        old=c.execute('SELECT * FROM web_pair_claims WHERE hash=? AND expires>?',(key,now)).fetchone()
        if old:
            if not hmac.compare_digest(old['proof_hash'],digest(proof)) or not allowed(old['chat']):return None
            token=recovery_token(proof,'code',code);info=session_info(c,token,now)
            if not info or info['hash']!=old['session_hash']:return None
            return {'state':'connected','token':token,'expires_in':info['expires']-now,'remember':bool(info['remember'])}
    row=c.execute('SELECT chat,expires FROM web_pairs WHERE hash=? AND expires>?',(key,now)).fetchone()
    if not row or not allowed(row['chat']):return None
    result=issue_session(c,row['chat'],remember,label,now,recovery_token(proof,'code',code) if proof else None,replace_hash,browser)
    if result['state']!='connected':return result
    c.execute('DELETE FROM web_pairs WHERE hash=?',(key,))
    if proof:c.execute('INSERT INTO web_pair_claims VALUES(?,?,?,?,?)',(key,digest(proof),digest(result['token']),row['expires'],row['chat']))
    return result

def session_chat(c,token,now=None):
    row=session_info(c,token,now)
    return row['chat'] if row else None

def devices(c,chat,current_hash='',now=None):
    now=int(time.time()) if now is None else now
    return [dict(id=r['device'],label=r['label'],created_at=r['created'],last_used_at=r['used'],expires_at=r['expires'],remember=bool(r['remember']),current=r['hash']==current_hash)
            for r in c.execute('SELECT s.hash,s.expires,m.* FROM web_sessions s JOIN web_session_meta m ON m.hash=s.hash WHERE s.chat=? AND s.expires>? ORDER BY (s.hash=?) DESC,m.used DESC,m.device',(chat,now,current_hash))]

def revoke_device(c,chat,device):
    if not isinstance(device,str) or not re.fullmatch(r'[0-9a-f]{24}',device):return False
    row=c.execute('SELECT s.hash FROM web_sessions s JOIN web_session_meta m ON m.hash=s.hash WHERE s.chat=? AND m.device=?',(chat,device)).fetchone()
    if not row:return False
    c.execute('DELETE FROM web_sessions WHERE hash=?',(row[0],))
    c.execute('DELETE FROM web_session_meta WHERE hash=?',(row[0],))
    return True

def revoke(c,chat):
    c.execute('DELETE FROM web_pairs WHERE chat=?',(chat,))
    c.execute('DELETE FROM web_pair_claims WHERE chat=?',(chat,))
    c.execute('DELETE FROM web_sessions WHERE chat=?',(chat,))
    c.execute('DELETE FROM web_session_meta WHERE hash NOT IN (SELECT hash FROM web_sessions)')
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_links'").fetchone():
        c.execute('DELETE FROM bot_links WHERE chat=?',(chat,))
        c.execute('DELETE FROM bot_link_options WHERE hash NOT IN (SELECT hash FROM bot_links)')

def favorites(c,chat):
    from radar_contract import resolve_alias
    return sorted({resolve_alias(c,r[0]) for r in c.execute('SELECT product FROM account_favorites WHERE chat=?',(chat,))})

def set_favorites(c,chat,items,remove=False):
    from radar_contract import resolve_alias
    if not isinstance(items,list) or len(items)>1000 or not all(isinstance(x,str) and 0<len(x)<=500 for x in items):raise ValueError('收藏格式无效。')
    keys={resolve_alias(c,x) for x in items}
    if remove:
        c.executemany('DELETE FROM account_favorites WHERE chat=? AND product=?',((chat,x) for x in keys));return
    if len(set(favorites(c,chat))|keys)>1000:raise ValueError('收藏最多 1000 条。')
    for key in keys:
        if c.execute('SELECT 1 FROM products WHERE id=?',(key,)).fetchone():c.execute('INSERT OR IGNORE INTO account_favorites VALUES(?,?)',(chat,key))

def verified_bot(c,bot_id):
    row=c.execute("SELECT value FROM meta WHERE key='telegram_bot_id'").fetchone()
    if row and row[0]!=str(bot_id):
        c.execute('INSERT OR IGNORE INTO telegram_reauth SELECT chat FROM subs UNION SELECT chat FROM rules UNION SELECT chat FROM web_sessions')
        for table in ('web_sessions','web_session_meta','web_pairs','web_pair_claims','bot_links','bot_link_options','telegram_delivery'):
            c.execute('DELETE FROM '+table)
        c.execute("UPDATE outbox SET sent=1,delivery_state='cancelled',finished_at=? WHERE sent=0",(int(time.time()),))
        c.execute("DELETE FROM meta WHERE key='tg_offset'")
    c.execute("INSERT INTO meta VALUES('telegram_bot_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(bot_id),))
    return bool(row and row[0]!=str(bot_id))

def delivery(c,chat,state,now=None):
    c.execute('INSERT INTO telegram_delivery VALUES(?,?,?) ON CONFLICT(chat) DO UPDATE SET state=excluded.state,checked=excluded.checked',(chat,state,int(time.time()) if now is None else now))

def notification_state(c,chat):
    if c.execute('SELECT 1 FROM telegram_reauth WHERE chat=?',(chat,)).fetchone():return 'reauthorize'
    row=c.execute('SELECT state FROM telegram_delivery WHERE chat=?',(chat,)).fetchone()
    return row[0] if row else 'unknown'

def list_for(c, chat):
    rules = [dict(id=r['id'], filters=json.loads(r['filters']), enabled=bool(r['enabled']))
             for r in c.execute('SELECT id,filters,enabled FROM rules WHERE chat=? ORDER BY id DESC', (chat,))]
    items = []
    # Do not expose addresses, Telegram identifiers or exception payloads.
    latest={}
    for r in c.execute("""SELECT e.product,o.delivery_state,o.last_error FROM outbox o
            JOIN events e ON e.id=o.event JOIN subs s ON s.chat=o.chat AND s.product=e.product
            WHERE o.chat=? ORDER BY o.event DESC""",(chat,)):
        if r['product'] in latest:continue
        state=r['delivery_state']
        reason=r['last_error'] if state=='cancelled' and r['last_error'] in (
            'superseded','cooldown','source_changed','soldout','stock_unavailable',
            'no_longer_matches','reference_changed','unavailable','unsubscribed') else ''
        latest[r['product']]=reason or state
    for r in c.execute('SELECT p.id,p.payload FROM subs s JOIN products p ON p.id=s.product WHERE s.chat=? ORDER BY p.id', (chat,)):
        p = json.loads(r['payload'])
        items.append({'id': r['id'], 'last_delivery':latest.get(r['id']), 'name': p.get('name', r['id']), 'merchant': p.get('merchant', ''), 'retired':p.get('merchant') in RETIRED})
    return {'rules': rules, 'items': items, 'favorites':favorites(c,chat)}


def parse_fields(values, canonical):
    if not isinstance(values, dict) or not values or set(values)-features.RULE_KEYS:
        raise ValueError('请至少填写一个有效条件。')
    parts = []
    for k, v in values.items():
        if isinstance(v, list) and k in ('merchant', 'keyword', 'keyword_all', 'region', 'route', 'kind') and all(isinstance(x, str) for x in v):
            v = '|'.join(v)
        if not isinstance(v, (str, int, float)) or isinstance(v, bool):
            raise ValueError('条件格式无效。')
        if str(v).strip():
            parts.append(k+'='+shlex.quote(str(v).strip()))
    return features.parse_rule(' '.join(parts), canonical)


def rule_id(obj):
    v = obj.get('id')
    if type(v) is not int or v<1 or v>2**63-1:
        raise ValueError('订阅编号无效。')
    return v


def save_rule(c, chat, rule, obj):
    if 'id' not in obj:
        return features.add_rule(c, chat, rule)
    rid = rule_id(obj)
    encoded = json.dumps(rule, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if not c.execute('SELECT 1 FROM rules WHERE id=? AND chat=?', (rid, chat)).fetchone():
        raise ValueError('未找到该订阅。')
    if c.execute('SELECT 1 FROM rules WHERE chat=? AND filters=? AND id<>?', (chat, encoded, rid)).fetchone():
        raise ValueError('已存在相同条件的订阅。')
    c.execute('UPDATE rules SET filters=? WHERE id=? AND chat=?', (encoded, rid, chat))
    return rid


def preview(c, rows, rule, now=None):
    now = int(time.time()) if now is None else now
    matches = []
    verified = references = price_excluded = 0
    for p in rows:
        # Engine.products supplies all quotes in descending observation order.
        # Keep the SQL fallback for callers passing only compact records.
        source=p.get('inventory_source')
        q=features.select_alert_quote(p['quotes'],now,source) if 'quotes' in p else features.alert_quote(c,p['id'],now,source)
        price=features.price_fields(q['price']) if q else {}
        if not features.match(rule,dict(p,price_filter=price)):
            if not price and p.get('price_filter') and features.match(rule,p):
                price_excluded+=1
            continue
        verified+=int(bool(p.get('stock_verified')))
        ref=p.get('reference_stock') or {}
        references+=int(not p.get('stock_verified') and bool(ref.get('recent')))
        status='out' if ref and not ref.get('recent') and not p.get('stock_verified') else p.get('status')
        matches.append({'id':p['id'],'name':p.get('name'),'merchant':p.get('merchant'),'status':status,'price':q['price'] if q else ''})
    return {'count':len(matches),'items':matches[:20],'verified':verified,'reference':references,'price_excluded':price_excluded}


def reserve_test(c, chat, now=None):
    now = int(time.time()) if now is None else now
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    row = c.execute('SELECT last_sent FROM web_test_cooldown WHERE chat=?', (chat,)).fetchone()
    if row and now-row[0]<60:
        return False
    c.execute('INSERT INTO web_test_cooldown VALUES(?,?) ON CONFLICT(chat) DO UPDATE SET last_sent=excluded.last_sent', (chat, now))
    return True
