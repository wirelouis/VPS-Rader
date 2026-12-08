"""Session persistence, precise device reuse, and credential isolation."""
import http.cookiejar
import json
import os
import pathlib
import secrets
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
import app
import subscriptions as sub
import bot_link
import radar_db

class DevicePersistence(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old=app.DB,app.TOKEN,app.BOT,app.ENGINE
        self.env=patch.dict(os.environ,{'TG_MODE':'public','TG_ALLOWED_CHAT_IDS':'','RADAR_PUBLIC_URL':''})
        self.env.start()
        app.DB=self.tmp.name+'/radar.db';app.TOKEN='123:test';app.BOT='RadarTestBot';app.init()
        with app.db(write=True) as c:sub.verified_bot(c,123)
        self.server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)
        self.browser=secrets.token_hex(32)

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        app.ENGINE.stop.set()
        app.DB,app.TOKEN,app.BOT,app.ENGINE=self.old
        self.env.stop();self.tmp.cleanup()

    def post(self,path,obj,token='',browser=None):
        headers={'Content-Type':'application/json','X-Radar-Device':self.browser if browser is None else browser}
        if token:headers['Cookie']='radar_session='+token
        req=urllib.request.Request(self.url+path,json.dumps(obj).encode(),headers)
        try:r=urllib.request.urlopen(req,timeout=8)
        except urllib.error.HTTPError as ex:r=ex
        with r:return r.status,json.load(r),r.headers

    def pair(self,chat=42,token='',browser=None,remember=True):
        with app.db(write=True) as c:code=sub.create_pair(c,chat)
        status,d,h=self.post('/api/session',{'code':code,'remember':remember},token,browser)
        self.assertEqual(status,200,d)
        return h['Set-Cookie'].split(';',1)[0].split('=',1)[1]

    def session(self,token='',**kw):
        return self.post('/api/subscriptions',{'action':'session',**kw},token)

    def test_same_browser_reauth_missing_cookie_and_qr(self):
        a=self.pair()
        device=self.session(a)[1]['device']
        self.assertEqual(self.session()[1]['state'],'disconnected') # ID alone is not auth
        b=self.pair()
        self.assertNotEqual(a,b)
        self.assertEqual(self.session(a)[1]['state'],'expired')
        self.assertIsNone(self.session(a)[2].get('Set-Cookie'))
        self.assertEqual(self.session(b)[1]['device'],device)
        with app.db(write=True) as c:
            link=bot_link.create(c,'peer',browser=sub.browser_key(self.browser))
            self.assertTrue(bot_link.approve(c,link['request'],42))
        status,d,h=self.post('/api/connect',{'action':'status','request':link['request'],'proof':link['proof']})
        self.assertEqual((status,d['state']),(200,'connected'))
        token=h['Set-Cookie'].split(';',1)[0].split('=',1)[1]
        self.assertEqual(self.session(token)[1]['device'],device)
        with app.db() as c:
            self.assertEqual(len(sub.devices(c,42)),1)
            self.assertIsNone(sub.session_info(c,b))
            self.assertNotEqual(sub.session_info(c,token)['browser_key'],self.browser)

    def test_passive_binding_does_not_reassign_identified_device(self):
        token=self.pair()
        other_browser=secrets.token_hex(32)
        self.assertEqual(self.post('/api/subscriptions',{'action':'session'},token,other_browser)[1]['state'],'connected')
        with app.db() as c:self.assertEqual(sub.session_info(c,token)['browser_key'],sub.browser_key(self.browser))

    def test_distinct_browsers_and_accounts_not_merged(self):
        a=self.pair()
        b=self.pair(browser=secrets.token_hex(32))
        other=self.pair(chat=43)
        self.assertEqual(self.session(a)[1]['state'],'connected')
        self.assertEqual(self.session(other)[1]['state'],'connected')
        self.assertNotEqual(self.session(a)[1]['device'],self.session(other)[1]['device'])
        with app.db() as c:
            self.assertEqual(len(sub.devices(c,42)),2)
            self.assertEqual(len(sub.devices(c,43)),1)
        code,_,_=self.post('/api/subscriptions',{'action':'favorite','product':'dmit:186','expected_device':self.session(a)[1]['device']},other)
        self.assertEqual(code,409)
        self.assertEqual(self.post('/api/subscriptions',{'action':'list'},other)[1]['favorites'],[])

    def test_migrate_and_reopen_same_database_and_bot(self):
        # A session issued by the old version has no browser binding.
        token=self.pair(browser='')
        before=self.session(token)[1]
        with app.db(write=True) as c:
            c.execute('DROP INDEX web_session_browser')
            c.execute('ALTER TABLE web_session_meta DROP COLUMN browser_key')
            c.execute('ALTER TABLE bot_link_options DROP COLUMN browser_key')
            c.execute('PRAGMA user_version=5')
        old_engine=app.ENGINE;old_engine.stop.set();app.init()
        with app.db(write=True) as c:sub.verified_bot(c,123)
        self.assertTrue(pathlib.Path(app.DB+'.before-schema-6.bak').exists())
        after=self.session(token)[1]
        self.assertEqual((after['state'],after['device'],after['expires_at']),(before['state'],before['device'],before['expires_at']))
        with app.db() as c:
            self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0],6)
            self.assertEqual(sub.session_info(c,token)['browser_key'],sub.browser_key(self.browser))
        self.assertEqual(self.session(self.pair())[1]['device'],before['device'])

    def test_transient_identity_check_and_foreground_renew(self):
        token=self.pair()
        with app.db(write=True) as c:
            c.execute('UPDATE web_session_meta SET used=?',(int(time.time())-3700,))
        before=self.session(token)[1]['expires_at']
        self.assertIsNone(self.session(token)[2].get('Set-Cookie'))
        with patch.object(app,'bot_identity_ready',return_value=False):
            status,d,h=self.session(token,active=True)
            self.assertEqual(status,503);self.assertIsNone(h.get('Set-Cookie'))
        status,d,h=self.session(token,active=True)
        self.assertEqual((status,d['state']),(200,'connected'))
        self.assertIn('Max-Age=',h['Set-Cookie'])
        self.assertGreaterEqual(d['expires_at'],before)
        self.assertIsNone(self.session(token,active=True)[2].get('Set-Cookie'))
        temp=self.pair(chat=43,remember=False)
        with app.db(write=True) as c:c.execute('UPDATE web_session_meta SET used=? WHERE hash=?',(int(time.time())-3700,sub.digest(temp)))
        expiry=self.session(temp)[1]['expires_at']
        status,d,h=self.session(temp,active=True)
        self.assertEqual(d['expires_at'],expiry);self.assertNotIn('Max-Age',h['Set-Cookie'])
        with app.db(write=True) as c:sub.verified_bot(c,456)
        self.assertEqual(self.session(token)[1]['state'],'expired')
