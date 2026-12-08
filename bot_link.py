"""Private, one-time Telegram-to-browser linking. No public account registration.
The link token authorizes a Telegram confirmation, not a browser session.
The independent browser proof is never included in Telegram URLs or messages.
"""
import hashlib,hmac,re,secrets,time
import subscriptions
from subscriptions import digest,valid

TTL=300
WEB_TTL=subscriptions.SESSION_TTL
LIMIT=1000
LINK_RE=re.compile(r'[A-Za-z0-9_-]{32}\Z')

def init(c):
    from radar_db import statements
    statements(c,'''
    CREATE TABLE IF NOT EXISTS bot_links(
      hash TEXT PRIMARY KEY, proof_hash TEXT NOT NULL, created INTEGER NOT NULL,
      expires INTEGER NOT NULL, chat INTEGER, approved INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS bot_links_expiry ON bot_links(expires);
    CREATE TABLE IF NOT EXISTS bot_link_options(hash TEXT PRIMARY KEY, remember INTEGER NOT NULL, label TEXT NOT NULL, replace_hash TEXT, claimed_hash TEXT);
    CREATE TABLE IF NOT EXISTS bot_link_limits(peer TEXT PRIMARY KEY, window INTEGER NOT NULL, count INTEGER NOT NULL);
    ''')
    if 'browser_key' not in {r['name'] for r in c.execute('PRAGMA table_info(bot_link_options)')}:
        c.execute("ALTER TABLE bot_link_options ADD COLUMN browser_key TEXT NOT NULL DEFAULT ''")

def key_valid(key):
    return isinstance(key,str) and bool(LINK_RE.fullmatch(key))

def create(c,peer,now=None,remember=True,label='浏览器',replace_hash=None,browser=''):
    now=int(time.time()) if now is None else now
    c.execute('DELETE FROM bot_links WHERE expires<=?',(now,))
    c.execute('DELETE FROM bot_link_options WHERE hash NOT IN (SELECT hash FROM bot_links)')
    c.execute('DELETE FROM bot_link_limits WHERE window<?',(now//60-1,))
    window=now//60
    row=c.execute('SELECT window,count FROM bot_link_limits WHERE peer=?',(peer,)).fetchone()
    if (row and row['window']==window and row['count']>=60) or c.execute('SELECT count(*) FROM bot_links').fetchone()[0]>=LIMIT:
        return None
    c.execute('INSERT INTO bot_link_limits VALUES(?,?,1) ON CONFLICT(peer) DO UPDATE SET count=CASE WHEN window=excluded.window THEN count+1 ELSE 1 END,window=excluded.window',(peer,window))
    key=secrets.token_urlsafe(24);proof=secrets.token_urlsafe(32)
    c.execute('INSERT INTO bot_links(hash,proof_hash,created,expires) VALUES(?,?,?,?)',(digest(key),digest(proof),now,now+TTL))
    c.execute('INSERT INTO bot_link_options(hash,remember,label,replace_hash,claimed_hash,browser_key) VALUES(?,?,?,?,NULL,?)',(digest(key),int(remember),label,replace_hash,browser))
    return {'request':key,'proof':proof,'expires_in':TTL}

def pending(c,key,now=None):
    now=int(time.time()) if now is None else now
    if not key_valid(key):return False
    return bool(c.execute('SELECT 1 FROM bot_links WHERE hash=? AND expires>? AND approved=0',(digest(key),now)).fetchone())

def request_details(c,key,now=None):
    now=int(time.time()) if now is None else now
    if not key_valid(key):return None
    row=c.execute('SELECT o.label,o.remember,l.expires FROM bot_links l LEFT JOIN bot_link_options o ON o.hash=l.hash WHERE l.hash=? AND l.expires>? AND l.approved=0',(digest(key),now)).fetchone()
    return dict(row) if row else None


def reject(c,key,now=None):
    now=int(time.time()) if now is None else now
    if not key_valid(key):return False
    result=c.execute('DELETE FROM bot_links WHERE hash=? AND expires>? AND approved=0',(digest(key),now))
    c.execute('DELETE FROM bot_link_options WHERE hash NOT IN (SELECT hash FROM bot_links)')
    return bool(result.rowcount)


def approve(c,key,chat,now=None):
    now=int(time.time()) if now is None else now
    if not key_valid(key) or type(chat) is not int or chat<=0:return False
    return bool(c.execute('UPDATE bot_links SET chat=?,approved=1 WHERE hash=? AND expires>? AND approved=0',(chat,digest(key),now)).rowcount)

def claim(c,key,proof,allowed,now=None):
    now=int(time.time()) if now is None else now
    if not key_valid(key) or not valid(proof):return {'state':'expired'}
    row=c.execute('SELECT * FROM bot_links WHERE hash=? AND expires>?',(digest(key),now)).fetchone()
    if not row or not hmac.compare_digest(row['proof_hash'],digest(proof)):return {'state':'expired'}
    if not row['approved']:return {'state':'pending'}
    if not allowed(row['chat']):
        c.execute('DELETE FROM bot_links WHERE hash=?',(digest(key),));return {'state':'expired'}
    opts=c.execute('SELECT * FROM bot_link_options WHERE hash=?',(digest(key),)).fetchone()
    token=subscriptions.recovery_token(proof,'link',key)
    if opts and opts['claimed_hash']:
        info=subscriptions.session_info(c,token,now)
        if not info or info['hash']!=opts['claimed_hash']:return {'state':'expired'}
        return {'state':'connected','token':token,'expires_in':info['expires']-now,'remember':bool(info['remember'])}
    result=subscriptions.issue_session(c,row['chat'],bool(opts['remember']) if opts else True,opts['label'] if opts else '旧版浏览器',now,token,opts['replace_hash'] if opts else None,opts['browser_key'] if opts else '')
    if result['state']=='connected':
        c.execute('INSERT OR IGNORE INTO bot_link_options(hash,remember,label,replace_hash,claimed_hash) VALUES(?,?,?,NULL,NULL)',(digest(key),1,'旧版浏览器'))
        c.execute('UPDATE bot_link_options SET claimed_hash=? WHERE hash=?',(digest(token),digest(key)))
    return result


def cancel(c,key,proof):
    if not key_valid(key) or not valid(proof):return 'expired'
    row=c.execute('SELECT l.proof_hash,o.claimed_hash FROM bot_links l LEFT JOIN bot_link_options o ON o.hash=l.hash WHERE l.hash=?',(digest(key),)).fetchone()
    if not row or not hmac.compare_digest(row['proof_hash'],digest(proof)):return 'expired'
    if row['claimed_hash']:return 'claimed'
    c.execute('DELETE FROM bot_links WHERE hash=?',(digest(key),))
    c.execute('DELETE FROM bot_link_options WHERE hash=?',(digest(key),))
    return 'cancelled'
