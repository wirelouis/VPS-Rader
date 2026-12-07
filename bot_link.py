"""Private, one-time Telegram-to-browser linking. No public account registration.
The link token authorizes a Telegram confirmation, not a browser session.
The independent browser proof is never included in Telegram URLs or messages.
"""
import hashlib,hmac,re,secrets,time
from subscriptions import digest,valid

TTL=300
WEB_TTL=7*86400
LIMIT=1000
LINK_RE=re.compile(r'[A-Za-z0-9_-]{32}\Z')

def init(c):
    from radar_db import statements
    statements(c,'''
    CREATE TABLE IF NOT EXISTS bot_links(
      hash TEXT PRIMARY KEY, proof_hash TEXT NOT NULL, created INTEGER NOT NULL,
      expires INTEGER NOT NULL, chat INTEGER, approved INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS bot_links_expiry ON bot_links(expires);
    CREATE TABLE IF NOT EXISTS bot_link_limits(peer TEXT PRIMARY KEY, window INTEGER NOT NULL, count INTEGER NOT NULL);
    ''')

def key_valid(key):
    return isinstance(key,str) and bool(LINK_RE.fullmatch(key))
def challenge(key):
    return str(int(hashlib.sha256(key.encode('ascii')).hexdigest()[:10],16)%1000000).zfill(6)

def create(c,peer,now=None):
    now=int(time.time()) if now is None else now
    c.execute('DELETE FROM bot_links WHERE expires<=?',(now,))
    c.execute('DELETE FROM bot_link_limits WHERE window<?',(now//60-1,))
    window=now//60
    row=c.execute('SELECT window,count FROM bot_link_limits WHERE peer=?',(peer,)).fetchone()
    if (row and row['window']==window and row['count']>=60) or c.execute('SELECT count(*) FROM bot_links').fetchone()[0]>=LIMIT:
        return None
    c.execute('INSERT INTO bot_link_limits VALUES(?,?,1) ON CONFLICT(peer) DO UPDATE SET count=CASE WHEN window=excluded.window THEN count+1 ELSE 1 END,window=excluded.window',(peer,window))
    key=secrets.token_urlsafe(24);proof=secrets.token_urlsafe(32)
    c.execute('INSERT INTO bot_links(hash,proof_hash,created,expires) VALUES(?,?,?,?)',(digest(key),digest(proof),now,now+TTL))
    return {'request':key,'proof':proof,'code':challenge(key),'expires_in':TTL}

def pending(c,key,now=None):
    now=int(time.time()) if now is None else now
    if not key_valid(key):return False
    return bool(c.execute('SELECT 1 FROM bot_links WHERE hash=? AND expires>? AND approved=0',(digest(key),now)).fetchone())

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
    c.execute('DELETE FROM bot_links WHERE hash=?',(digest(key),))
    c.execute('DELETE FROM web_sessions WHERE expires<=?',(now,))
    # Bound new browser sessions without revoking unrelated signed-in devices.
    c.execute('DELETE FROM web_sessions WHERE chat=? AND hash NOT IN (SELECT hash FROM web_sessions WHERE chat=? ORDER BY expires DESC LIMIT 9)',(row['chat'],row['chat']))
    token=secrets.token_urlsafe(32)
    c.execute('INSERT INTO web_sessions VALUES(?,?,?)',(digest(token),row['chat'],now+WEB_TTL))
    return {'state':'connected','token':token,'expires_in':WEB_TTL}

def cancel(c,key,proof):
    if not key_valid(key) or not valid(proof):return
    c.execute('DELETE FROM bot_links WHERE hash=? AND proof_hash=?',(digest(key),digest(proof)))
