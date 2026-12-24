"""Exercise shared-bot identity, HTTP one-time binding and per-user isolation."""
import http.cookiejar,json,os,tempfile,threading,time,unittest,urllib.request,urllib.error
from unittest.mock import patch
import app,bot_link,features

class PublicBotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=(app.DB,app.TOKEN,app.BOT,app.ENGINE)
        app.DB=self.tmp.name+'/test.db';app.TOKEN='test-only';app.BOT='RadarTestBot';app.init()
        self.server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)
        self.env=patch.dict(os.environ,{'TG_MODE':'public','TG_ALLOWED_CHAT_IDS':'','RADAR_PUBLIC_URL':''});self.env.start()
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();app.ENGINE.stop.set()
        app.DB,app.TOKEN,app.BOT,app.ENGINE=self.old;self.env.stop();self.tmp.cleanup()
    def client(self):
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    def post(self,c,path,obj):
        req=urllib.request.Request(self.url+path,json.dumps(obj).encode(),{'Content-Type':'application/json'})
        try:r=c.open(req,timeout=6)
        except urllib.error.HTTPError as e:r=e
        with r:return r.status,json.load(r),r.headers
    def create(self,c):
        status,d,_=self.post(c,'/api/connect',{'action':'create'})
        self.assertEqual(status,200);self.assertTrue(d['url'].endswith('link_'+d['request']));self.assertNotIn(d['proof'],d['url']);return d
    def status(self,c,d):
        return self.post(c,'/api/connect',{'action':'status','request':d['request'],'proof':d['proof']})
    def callback(self,cid,data,typ='private'):
        return {'callback_query':{'id':'cb','from':{'id':cid},'message':{'chat':{'id':cid,'type':typ}},'data':data}}
    def connect(self,c,cid):
        d=self.create(c)
        self.assertEqual(self.status(c,d)[1]['state'],'pending')
        with patch.object(app,'send') as send,patch.object(app,'tg'):
            app.handle({'message':{'chat':{'id':cid,'type':'private'},'text':'/start link_'+d['request']}})
            self.assertIn('授权后',send.call_args.args[1]);self.assertNotIn('code',d);self.assertIn('设备：',send.call_args.args[1])
            app.handle(self.callback(cid,'link:'+d['request']))
        status,result,h=self.status(c,d);self.assertEqual(status,200);self.assertEqual(result['state'],'connected')
        self.assertNotIn('token',result);self.assertIn('HttpOnly',h['Set-Cookie']);self.assertIn('SameSite=Lax',h['Set-Cookie'])
        self.assertEqual(self.status(c,d)[1]['state'],'connected') # safe retry of same approved request
        self.assertEqual(self.post(c,'/api/connect',dict(action='cancel',request=d['request'],proof=d['proof']))[1]['state'],'claimed')
        return d
    def test_two_users_and_replay(self):
        a,b=self.client(),self.client()
        d=self.connect(a,42);self.connect(b,43)
        self.assertEqual(self.status(b,dict(d,proof='x'*43))[1]['state'],'expired')
        self.assertEqual(self.post(a,'/api/subscriptions',{'action':'follow','product':'dmit:186'})[0],200)
        self.assertEqual(self.post(b,'/api/subscriptions',{'action':'list'})[1]['items'],[])
        self.assertEqual(self.post(a,'/api/subscriptions',{'action':'list'})[1]['items'][0]['id'],'dmit:186')
        self.assertEqual(self.post(a,'/api/subscriptions',{'action':'logout'})[0],200)
        self.assertEqual(self.post(a,'/api/subscriptions',{'action':'list'})[0],401)
        self.assertEqual(self.post(b,'/api/subscriptions',{'action':'list'})[0],200)
    def test_wrong_proof_expired_cancel_private_policy(self):
        a,b=self.client(),self.client();d=self.create(a)
        with patch.object(app,'send'),patch.object(app,'tg'):
            app.handle(self.callback(42,'link:'+d['request'],'group'))
            self.assertEqual(self.status(a,d)[1]['state'],'pending')
            app.handle(self.callback(42,'link:'+d['request']))
        self.assertEqual(self.status(b,dict(d,proof='x'*43))[1]['state'],'expired')
        with patch.dict(os.environ,{'TG_MODE':'private','TG_ALLOWED_CHAT_IDS':'43'}):
            self.assertEqual(self.status(a,d)[1]['state'],'expired')
        d=self.create(a);self.post(a,'/api/connect',dict(action='cancel',request=d['request'],proof=d['proof']))
        self.assertEqual(self.status(a,d)[1]['state'],'expired')
        d=self.create(a)
        with app.db(write=True) as c:c.execute('UPDATE bot_links SET expires=?',(int(time.time())-1,))
        self.assertEqual(self.status(a,d)[1]['state'],'expired')
    def test_merchant_button_scoped_and_resource_match(self):
        with patch.object(app,'send'),patch.object(app,'tg'):
            app.handle(self.callback(42,'merchant:ppflight'));app.handle(self.callback(43,'merchant:vmiss'));app.handle(self.callback(42,'merchant:ppflight'))
        with app.db() as c:
            self.assertEqual([tuple(x) for x in c.execute('SELECT chat,enabled FROM rules ORDER BY chat')],[(42,0),(43,1)])
        rule=features.parse_rule('merchant=ppflight keyword_all=LIFT|S2 min_cpu=2 min_ram=2048 route=三网优化')
        p={'merchant':'ppflight','name':'LIFT S2','specs':'2C2G20GB'}
        self.assertTrue(features.match(rule,p))
        self.assertFalse(features.match(rule,dict(p,specs='1C1G20GB')))
        self.assertFalse(features.match(rule,dict(p,name='LIFT S3')))
        self.assertFalse(features.match(rule,dict(p,specs='')))

    def test_remember_devices_and_favorites(self):
        a,b,other=self.client(),self.client(),self.client()
        self.connect(a,42);self.connect(b,42);self.connect(other,43)
        status,d,_=self.post(a,'/api/subscriptions',{'action':'session'})
        self.assertEqual((status,d['state'],d['remember']),(200,'connected',True))
        self.assertGreater(d['expires_at'],int(time.time())+89*86400)
        self.assertEqual(self.post(a,'/api/subscriptions',{'action':'favorite','product':'dmit:186'})[1]['favorites'],['dmit:186'])
        self.assertEqual(self.post(b,'/api/subscriptions',{'action':'list'})[1]['favorites'],['dmit:186'])
        self.assertEqual(self.post(other,'/api/subscriptions',{'action':'list'})[1]['favorites'],[])
        devices=self.post(a,'/api/subscriptions',{'action':'devices'})[1]['devices']
        self.assertEqual(len(devices),2)
        target=next(x for x in devices if not x['current'])['id']
        self.assertEqual(self.post(other,'/api/subscriptions',{'action':'revoke_device','id':target})[0],400)
        self.assertEqual(self.post(a,'/api/subscriptions',{'action':'revoke_device','id':target})[0],200)
        self.assertEqual(self.post(b,'/api/subscriptions',{'action':'list'})[0],401)
        self.assertEqual(self.post(a,'/api/subscriptions',{'action':'logout_all'})[0],200)
        self.assertEqual(self.post(a,'/api/subscriptions',{'action':'list'})[0],401)
        self.assertEqual(self.post(other,'/api/subscriptions',{'action':'list'})[0],200)
    def test_temporary_cookie_and_retry_revocation(self):
        a=self.client()
        status,d,_=self.post(a,'/api/connect',{'action':'create','remember':False})
        self.assertEqual(status,200)
        with app.db(write=True) as c:self.assertTrue(bot_link.approve(c,d['request'],42))
        status,result,h=self.status(a,d)
        self.assertEqual(result['expires_in'],86400)
        self.assertNotIn('Max-Age',h['Set-Cookie'])
        self.assertEqual(self.status(a,d)[1]['state'],'connected')
        self.post(a,'/api/subscriptions',{'action':'logout'})
        self.assertEqual(self.status(a,d)[1]['state'],'expired')

    def test_watch_price_mismatch_hint_and_ppflight_interval_bound(self):
        import radar_config
        now=int(time.time())-5
        item=app.normalize({'id':'ppf:US.LAX02 LIFT S3','name':'US.LAX02 LIFT S3','merchant':'ppf','status':'sold_out','price':{'amount':6,'currency':'USD','cycle':'month'},'last_checked':now})
        with app.db(write=True) as c:
            app.ENGINE.ingest(c,'stockping',item,'ppflight:ppf:US.LAX02 LIFT S3','out',now,now,record_quote=True)
        with patch.object(app,'send') as send,patch.object(app,'tg'):
            app.handle({'message':{'chat':{'id':42,'type':'private'},'text':'/watch merchant=ppflight keyword_all=LIFT|S3 currency=USD cycle=year max_price=50'}})
            msg=send.call_args.args[1]
            self.assertIn('已添加条件订阅',msg)
            self.assertIn('USD/month',msg)
            app.handle({'message':{'chat':{'id':42,'type':'private'},'text':'/watch merchant=ppflight keyword_all=LIFT|S3 currency=USD cycle=month max_price=10'}})
            self.assertNotIn('提示：',send.call_args.args[1])
        with patch.dict(os.environ,{'PPFLIGHT_INTERVAL':'5'}):
            self.assertEqual(radar_config.env_int('PPFLIGHT_INTERVAL'),10)
        with patch.dict(os.environ,{'PPFLIGHT_INTERVAL':'10'}):
            self.assertEqual(radar_config.env_int('PPFLIGHT_INTERVAL'),10)

