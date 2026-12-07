"""Private Telegram-linked web sessions. Tokens are never put in a URL or persisted in plaintext."""
import hashlib
import json
import re
import secrets
import shlex
import time

import features
from registry import RETIRED

PAIR_TTL = 300
SESSION_TTL = 86400
TOKEN_RE = re.compile(r'[A-Za-z0-9_-]{32,64}\Z')


def init(c):
    from radar_db import statements
    statements(c,'''
    CREATE TABLE IF NOT EXISTS web_pairs(hash TEXT PRIMARY KEY, chat INTEGER NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS web_sessions(hash TEXT PRIMARY KEY, chat INTEGER NOT NULL, expires INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS web_sessions_chat ON web_sessions(chat);
    CREATE TABLE IF NOT EXISTS web_test_cooldown(chat INTEGER PRIMARY KEY, last_sent INTEGER NOT NULL);
    ''')
    cols = {r['name'] for r in c.execute('PRAGMA table_info(rules)')}
    if 'enabled' not in cols:
        c.execute('ALTER TABLE rules ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1')


def digest(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def valid(token):
    return isinstance(token, str) and bool(TOKEN_RE.fullmatch(token))


def create_pair(c, chat, now=None):
    now = int(time.time()) if now is None else now
    code = secrets.token_urlsafe(32)
    c.execute('DELETE FROM web_pairs WHERE expires<=? OR chat=?', (now, chat))
    c.execute('DELETE FROM web_sessions WHERE expires<=?', (now,))
    c.execute('INSERT INTO web_pairs VALUES(?,?,?)', (digest(code), chat, now+PAIR_TTL))
    return code


def exchange(c, code, now=None):
    now = int(time.time()) if now is None else now
    if not valid(code):
        return None
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    row = c.execute('SELECT chat FROM web_pairs WHERE hash=? AND expires>?', (digest(code), now)).fetchone()
    if not row:
        return None
    c.execute('DELETE FROM web_pairs WHERE hash=?', (digest(code),))
    c.execute('DELETE FROM web_sessions WHERE chat=? OR expires<=?', (row['chat'], now))
    token = secrets.token_urlsafe(32)
    c.execute('INSERT INTO web_sessions VALUES(?,?,?)', (digest(token), row['chat'], now+SESSION_TTL))
    return {'token': token, 'expires_in': SESSION_TTL}


def session_chat(c, token, now=None):
    if not valid(token):
        return None
    now = int(time.time()) if now is None else now
    row = c.execute('SELECT chat FROM web_sessions WHERE hash=? AND expires>?', (digest(token), now)).fetchone()
    return row['chat'] if row else None


def revoke(c, chat):
    c.execute('DELETE FROM web_pairs WHERE chat=?', (chat,))
    c.execute('DELETE FROM web_sessions WHERE chat=?', (chat,))


def list_for(c, chat):
    rules = [dict(id=r['id'], filters=json.loads(r['filters']), enabled=bool(r['enabled']))
             for r in c.execute('SELECT id,filters,enabled FROM rules WHERE chat=? ORDER BY id DESC', (chat,))]
    items = []
    for r in c.execute('SELECT p.id,p.payload FROM subs s JOIN products p ON p.id=s.product WHERE s.chat=? ORDER BY p.id', (chat,)):
        p = json.loads(r['payload'])
        items.append({'id': r['id'], 'name': p.get('name', r['id']), 'merchant': p.get('merchant', ''), 'retired':p.get('merchant') in RETIRED})
    return {'rules': rules, 'items': items}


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
    for p in rows:
        # Use exactly the same pricing logic as the notification engine.
        q = features.alert_quote(c, p['id'], now, p.get('inventory_source'))
        if features.match(rule, dict(p, price_filter=features.price_fields(q['price']) if q else {})):
            matches.append({'id': p['id'], 'name': p.get('name'), 'merchant': p.get('merchant'), 'status': p.get('status'), 'price': q['price'] if q else ''})
    return {'count': len(matches), 'items': matches[:20]}


def reserve_test(c, chat, now=None):
    now = int(time.time()) if now is None else now
    if not c.in_transaction:c.execute('BEGIN IMMEDIATE')
    row = c.execute('SELECT last_sent FROM web_test_cooldown WHERE chat=?', (chat,)).fetchone()
    if row and now-row[0]<60:
        return False
    c.execute('INSERT INTO web_test_cooldown VALUES(?,?) ON CONFLICT(chat) DO UPDATE SET last_sent=excluded.last_sent', (chat, now))
    return True
