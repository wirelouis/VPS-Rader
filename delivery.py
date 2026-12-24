"""Single-process Telegram dispatcher. No network I/O inside SQLite transactions."""
import json
import logging
import sqlite3
import time
import urllib.error
import uuid

import features
import radar_config as policy
import radar_time as rt
import subscriptions

LEASE_SECONDS = 90
log = logging.getLogger(__name__)


def validate(core, c, r, now, ttl):
    key, chat, source = r['product'], r['chat'], r['source']
    if not rt.fresh(r['ts'], now, ttl):
        return 'expired', None
    row = c.execute('SELECT payload FROM products WHERE id=?', (key,)).fetchone()
    if not row or not core.chat_allowed(chat) or subscriptions.notification_state(c, chat)=='reauthorize':
        return 'unavailable', None
    if c.execute("SELECT 1 FROM events WHERE product=? AND id>? AND kind='soldout'", (key,r['event'])).fetchone():
        return 'soldout', None
    if r['kind']=='restock' and core.ENGINE.cooldown and c.execute("""
            SELECT 1 FROM events e JOIN outbox o ON o.event=e.id
            WHERE e.product=? AND e.kind='restock' AND o.chat=? AND o.delivery_state='delivered'
            AND o.finished_at>?""",(key,chat,now-core.ENGINE.cooldown)).fetchone():
        return 'cooldown', None
    payload = json.loads(row[0])
    winner = core.ENGINE.winner(c,key,now)
    if r['kind']=='reference_restock':
        ref = c.execute("SELECT * FROM dmit_reference_stock WHERE product=? AND source=?",(key,source)).fetchone()
        if not (ref and ref['status']=='in' and ref['changed_at']==r['ts']
                and 0<=now-ref['received_at']<=1800 and (not winner or winner['status']=='in')):
            return 'reference_changed', None
        message = r['message']
    else:
        if not winner or winner['status']!='in' or now-r['ts']>winner['ttl']:
            return 'stock_unavailable', None
        merchant = payload.get('merchant')
        same_source = winner['source']==source or (
            merchant in policy.OFFICIAL_DUAL_SOURCES
            and source in (merchant,'stockping','kunai')
            and winner['source'] in (merchant,'stockping','kunai')
        )
        if not same_source:
            return 'source_changed', None
        if r['kind']=='monitor_resumed':
            if not c.execute('SELECT 1 FROM subs WHERE chat=? AND product=?',(chat,key)).fetchone():
                return 'unsubscribed', None
            message = core.ENGINE.resume_message(c,payload,now,winner)
        else:
            message = core.ENGINE.alert_message(c,payload,now,source,r['ts'])
    if chat not in features.eligible_chats(c,payload,now,source,recipient=chat):
        return 'no_longer_matches', None
    url = payload.get('url')
    return '', (chat,message,[[{'text':'查看商品','url':url}]] if url else None)


def claim(core, event, chat, ttl):
    # Validate the current row, not a stale snapshot of the batch.
    with core.db(write=True,priority=True) as c:
        now = int(time.time())
        if not core.bot_identity_ready(c):
            return
        row = c.execute("""SELECT o.*,e.product,e.kind,e.ts,e.source FROM outbox o JOIN events e ON e.id=o.event
            WHERE o.event=? AND o.chat=? AND o.sent=0 AND o.delivery_state='pending' AND o.next_try<=?""",
            (event,chat,now)).fetchone()
        if not row:
            return
        reason, args = validate(core,c,row,now,ttl)
        if reason:
            state = 'expired' if reason=='expired' else 'cancelled'
            c.execute("""UPDATE outbox SET sent=1,delivery_state=?,last_error=?,finished_at=?
                         WHERE event=? AND chat=?""",(state,reason,now,event,chat))
            return
        ticket = uuid.uuid4().hex
        c.execute("""UPDATE outbox SET delivery_state='sending',claim_id=?,lease_until=?,attempts=attempts+1
                     WHERE event=? AND chat=?""",(ticket,now+LEASE_SECONDS,event,chat))
        return ticket, args, row['attempts']+1


def finish(core, event, chat, ticket, state, error='', delay=0, message_id=None, rate_limited=False):
    """Retry the local receipt only. A lost acknowledgement never requeues a known send."""
    ms = int(time.time()*1000)
    now = ms//1000
    for attempt in range(3):
        try:
            with core.db(write=True,priority=True) as c:
                changed = c.execute("""UPDATE outbox SET delivery_state=?,sent=?,last_error=?,next_try=?,
                    finished_at=?,delivered_at_ms=?,message_id=?,lease_until=0,claim_id=''
                    WHERE event=? AND chat=? AND delivery_state='sending' AND claim_id=?""",
                    (state,int(state!='pending'),error,now+delay,0 if state=='pending' else now,
                     ms if state=='delivered' else 0,message_id,event,chat,ticket)).rowcount
                if rate_limited:
                    c.execute('UPDATE outbox SET next_try=MAX(next_try,?) WHERE sent=0',(now+delay,))
                    c.execute("INSERT OR REPLACE INTO meta VALUES('tg_retry_until',?)",(str(now+delay),))
            break
        except sqlite3.OperationalError:
            if attempt==2:
                raise
            time.sleep(.05*(attempt+1))
    if not changed:
        return
    try:
        with core.db(write=True) as c:
            c.execute("INSERT OR REPLACE INTO meta VALUES('tg_delivery_status',?)",(error or 'ok',))
            if state in ('delivered','permanent_error'):
                subscriptions.delivery(c,chat,'ok' if state=='delivered' else 'unreachable')
    except sqlite3.Error as ex:
        log.warning('Delivery recorded but summary write failed: %s',type(ex).__name__)


def dispatch(core):
    ttl = policy.env_int('NOTIFICATION_TTL')
    with core.db(write=True,priority=True) as c:
        now = int(time.time())
        c.execute("""UPDATE outbox SET delivery_state='unknown',sent=1,last_error='receipt_missing',finished_at=?
                     WHERE sent=0 AND delivery_state='sending' AND lease_until<=?""",(now,now))
        c.execute("""UPDATE outbox SET sent=1,delivery_state='expired',finished_at=?
                     WHERE sent=0 AND delivery_state='pending' AND event IN (SELECT id FROM events WHERE ts<?)""",(now,now-ttl))
        pause = c.execute("SELECT value FROM meta WHERE key='tg_retry_until'").fetchone()
        if (pause and int(pause[0])>now) or not core.bot_identity_ready(c):
            return
        rows = c.execute("""SELECT event,chat FROM outbox WHERE sent=0 AND delivery_state='pending'
                            AND next_try<=? ORDER BY event,chat LIMIT 30""",(now,)).fetchall()
    for event,chat in rows:
        job = claim(core,event,chat,ttl)
        if not job:
            continue
        ticket,args,attempts = job
        try:
            receipt = core.send(*args)
        except core.TelegramError as exc:
            permanent = exc.code in (400,403,404)
            delay = max(min(2**min(attempts,6),60),exc.retry)
            finish(core,event,chat,ticket,'permanent_error' if permanent else 'pending',
                   'HTTP '+str(exc.code),delay,rate_limited=exc.code==429)
            if exc.code==429:
                return
        except Exception as exc:
            # A refused connection or DNS error preceded the request. A read
            # timeout may mean Telegram accepted it but its reply was lost.
            cause = exc.reason if isinstance(exc,urllib.error.URLError) else exc
            import socket
            retry = isinstance(cause,(ConnectionRefusedError,socket.gaierror))
            finish(core,event,chat,ticket,'pending' if retry else 'unknown',
                   type(exc).__name__,min(2**min(attempts,6),60) if retry else 0)
        else:
            mid = receipt.get('message_id') if isinstance(receipt,dict) else None
            finish(core,event,chat,ticket,'delivered',message_id=mid if type(mid) is int else None)
