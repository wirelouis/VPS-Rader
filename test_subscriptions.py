import json, os, tempfile, threading, time, unittest, urllib.request, urllib.error
from unittest.mock import patch
import app, features, subscriptions, discovery, registry

class SubscriptionWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old_db=app.DB;self.old_token=app.TOKEN
        app.DB=self.tmp.name+'/test.db';app.TOKEN='test-only';app.init();self.e=app.ENGINE
        self.server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base='http://127.0.0.1:'+str(self.server.server_port)
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.e.stop.set();app.DB=self.old_db;app.TOKEN=self.old_token;self.tmp.cleanup()
    def post(self,path,obj,token='',headers=None):
        h={'Content-Type':'application/json',**(headers or {})}
        if token:h['Authorization']='Bearer '+token
        req=urllib.request.Request(self.base+path,json.dumps(obj).encode(),h)
        try:r=urllib.request.urlopen(req,timeout=5)
        except urllib.error.HTTPError as e:r=e
        with r:
            data=json.load(r)
            if path=='/api/session' and r.code==200:
                data['token']=r.headers['Set-Cookie'].split(';',1)[0].split('=',1)[1]
            return r.code,data
    def pair(self,chat):
        with app.db() as c:code=subscriptions.create_pair(c,chat)
        status,data=self.post('/api/session',{'code':code});self.assertEqual(status,200)
        return code,data['token']
    def action(self,token,action,**obj):return self.post('/api/subscriptions',dict(action=action,**obj),token)
    def test_short_code_normalization_and_rate_limit(self):
        with app.db(write=True) as c:code=subscriptions.create_pair(c,1)
        self.assertRegex(code,r'^[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}(-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}){2}
        code,token=self.pair(1)
        self.assertEqual(self.post('/api/session',{'code':code})[0],401)
        with app.db() as c:
            self.assertEqual(c.execute('SELECT hash FROM web_sessions').fetchone()[0],subscriptions.digest(token))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM web_pairs').fetchone()[0],0)
        self.assertEqual(self.action(token,'logout')[0],200)
        self.assertEqual(self.action(token,'list')[0],401)
    def test_expired_pair_session_and_rebinding(self):
        with app.db() as c:code=subscriptions.create_pair(c,1,int(time.time())-301)
        self.assertEqual(self.post('/api/session',{'code':code})[0],401)
        _,old=self.pair(1);_,new=self.pair(1)
        self.assertEqual(self.action(old,'list')[0],200)
        with app.db() as c:c.execute('UPDATE web_sessions SET expires=?',(int(time.time())-1,))
        self.assertEqual(self.action(new,'list')[0],401)
    def test_rule_privacy_edit_toggle_preview_and_follow(self):
        _,a=self.pair(1);_,b=self.pair(2)
        code,d=self.action(a,'save',filters={'merchant':'dmit','keyword':'MALIBU|CORONA','kind':['special','historical']});self.assertEqual(code,200)
        rid=d['rules'][0]['id'];self.assertEqual(self.action(b,'list')[1]['rules'],[])
        self.assertEqual(self.action(b,'toggle',id=rid,enabled=False)[0],400)
        self.assertEqual(self.action(b,'remove',id=rid)[0],400)
        self.assertEqual(self.action(b,'save',id=rid,filters={'merchant':'dmit'})[0],400)
        self.assertEqual(self.action(a,'save',id=rid,filters={'merchant':'dmit','keyword':'MALIBU'})[0],200)
        self.assertGreaterEqual(self.action(a,'preview',filters={'merchant':'dmit','keyword':'MALIBU'})[1]['count'],1)
        self.assertEqual(self.action(a,'toggle',id=rid,enabled=False)[1]['rules'][0]['enabled'],False)
        with app.db() as c:self.assertNotIn(1,features.eligible_chats(c,{'id':'dmit:186','name':'MALIBU','merchant':'dmit'},int(time.time())))
        self.assertEqual(self.action(a,'follow',product='dmit:186')[1]['items'][0]['id'],'dmit:186')
        self.assertEqual(self.action(b,'list')[1]['items'],[])
        self.assertEqual(self.action(a,'unfollow',product='dmit:186')[1]['items'],[])
    def test_test_notification_uses_bound_chat_and_cooldown(self):
        _,token=self.pair(42)
        with patch.object(app,'http_json',return_value={'ok':True,'result':{'message_id':123,'chat':{'id':42}}}) as call:
            code,result=self.action(token,'test',chat=999);self.assertEqual(code,200);self.assertEqual(result['mode'],'test_transport_only');self.assertGreaterEqual(result['transport_ms'],0)
            self.assertEqual(self.action(token,'test')[0],429)
            call.assert_called_once();self.assertTrue(call.call_args.args[0].endswith('/sendMessage'))
            self.assertEqual(call.call_args.args[1]['chat_id'],42);self.assertIn('不是实际补货',call.call_args.args[1]['text'])
    def test_web_endpoint_and_cross_origin(self):
        self.assertEqual(self.action('','list')[0],401)
        with urllib.request.urlopen(self.base+'/subscriptions') as r:
            self.assertIn('frame-ancestors',r.headers['Content-Security-Policy']);self.assertIn('配对码',r.read().decode())
        self.assertEqual(self.post('/api/session',{'code':'x'*43},headers={'Origin':'https://other.example'})[0],403)
    def test_allowlist(self):
        _,token=self.pair(42)
        with patch.dict(os.environ,{'TG_ALLOWED_CHAT_IDS':'43'}):self.assertEqual(self.action(token,'list')[0],401)
    def test_paused_rule_does_not_queue_alert(self):
        _,token=self.pair(42);r=self.action(token,'save',filters={'merchant':'dmit'})[1]['rules'][0];self.action(token,'toggle',id=r['id'],enabled=False)
        p=app.normalize({'id':'dmit:186','merchant':'dmit','name':'MALIBU'});now=int(time.time())-2
        with app.db() as c:
            self.e.ingest(c,'stockping',p,p['id'],'out',now,now)
            self.e.ingest(c,'stockping',p,p['id'],'in',now+1,now+1)
            self.assertEqual(c.execute('SELECT count(*) FROM outbox').fetchone()[0],0)

    def test_persistent_renewal_and_device_limit(self):
        now=int(time.time())
        with app.db(write=True) as c:
            issued=subscriptions.issue_session(c,1,True,'测试',now)
            token=issued['token']
            self.assertEqual(issued['expires_in'],90*86400)
            self.assertIsNone(subscriptions.renew(c,token,now+1))
            self.assertEqual(subscriptions.renew(c,token,now+3601)['expires_in'],90*86400)
            temp=subscriptions.issue_session(c,2,False,'临时设备',now)
            self.assertEqual(subscriptions.renew(c,temp['token'],now+3601)['expires_in'],86400-3601)
            for _ in range(9):self.assertEqual(subscriptions.issue_session(c,1,now=now)['state'],'connected')
            self.assertEqual(subscriptions.issue_session(c,1,now=now)['state'],'limit')
            self.assertIsNotNone(subscriptions.session_info(c,token,now))
            subscriptions.verified_bot(c,123)
            subscriptions.verified_bot(c,123)
            self.assertIsNotNone(subscriptions.session_info(c,token,now))
            app_chat=3
            c.execute('INSERT OR IGNORE INTO subs(chat,product) VALUES(?,?)',(app_chat,'dmit:186'))
            self.assertTrue(subscriptions.verified_bot(c,456))
            self.assertIsNone(subscriptions.session_info(c,token,now))
            self.assertEqual(subscriptions.notification_state(c,app_chat),'reauthorize')
            self.assertTrue(c.execute('SELECT 1 FROM subs WHERE chat=?',(app_chat,)).fetchone())
    def test_pair_code_response_recovery(self):
        with app.db(write=True) as c:
            code=subscriptions.create_pair(c,1)
            a=subscriptions.exchange(c,code,proof='x'*43)
            b=subscriptions.exchange(c,code,proof='x'*43)
            self.assertEqual(a['token'],b['token'])
            self.assertIsNone(subscriptions.exchange(c,code,proof='y'*43))
            subscriptions.revoke(c,1)
            self.assertIsNone(subscriptions.exchange(c,code,proof='x'*43))

class WHMCSIdentityTests(unittest.TestCase):
    def test_seo_identity_and_stock(self):
        host=registry.hosts_for('dmit');u='https://www.dmit.io/index.php?rp=%2Fstore%2Fblack-friday-2024%2F1-gb-kvm-vps-black-friday-2024';key,pid,canonical=discovery.product_link(u,'dmit',host)
        self.assertEqual(pid,'');self.assertEqual(discovery.product_link(canonical,'dmit',host)[0],key)
        self.assertEqual(discovery.detail_state('<p>The plan you selected is out of stock and not available for ordering at this time.</p>',u,'dmit',key,host),'out')
        self.assertEqual(discovery.detail_state('<p>Order now</p>',u,'dmit',key,host),'unknown')
        self.assertIsNone(discovery.product_link('https://www.dmit.io/store/black-friday-2024','dmit',host))
    def test_card_stock_by_exact_slug(self):
        base='https://my.frantech.ca/cart.php';host=registry.hosts_for('buyvm')
        html='<div><h3>LV RYZEN KVM 512MB</h3><a href="/store/las-vegas/512mb">Order Now</a><span>0 Available</span></div><div><h3>LV RYZEN KVM 1GB</h3><a href="/store/las-vegas/1gb">Order Now</a><span>2 Available</span></div>'
        rows,_=discovery.parse_catalog(html,base,'buyvm',host)
        self.assertEqual({p['name']:s for p,s in rows},{'LV RYZEN KVM 512MB':'out','LV RYZEN KVM 1GB':'in'})
if __name__=='__main__':unittest.main()
)
        normalized=code.lower().replace('-',' ')
        self.assertEqual(self.post('/api/session',{'code':normalized})[0],200)
        with app.db(write=True) as c:
            now=int(time.time())
            for _ in range(subscriptions.PAIR_FAILURE_LIMIT):subscriptions.record_pair_failure(c,'test-peer',now)
            self.assertFalse(subscriptions.pair_permitted(c,'test-peer',now))
            self.assertTrue(subscriptions.pair_permitted(c,'test-peer',now+60))
            old='x'*43
            c.execute('INSERT INTO web_pairs VALUES(?,?,?)',(subscriptions.digest(old),2,now+300))
            self.assertIsNotNone(subscriptions.exchange(c,old,now=now))
    def test_one_time_pair_and_revoke(self):
        code,token=self.pair(1)
        self.assertEqual(self.post('/api/session',{'code':code})[0],401)
        with app.db() as c:
            self.assertEqual(c.execute('SELECT hash FROM web_sessions').fetchone()[0],subscriptions.digest(token))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM web_pairs').fetchone()[0],0)
        self.assertEqual(self.action(token,'logout')[0],200)
        self.assertEqual(self.action(token,'list')[0],401)
    def test_expired_pair_session_and_rebinding(self):
        with app.db() as c:code=subscriptions.create_pair(c,1,int(time.time())-301)
        self.assertEqual(self.post('/api/session',{'code':code})[0],401)
        _,old=self.pair(1);_,new=self.pair(1)
        self.assertEqual(self.action(old,'list')[0],200)
        with app.db() as c:c.execute('UPDATE web_sessions SET expires=?',(int(time.time())-1,))
        self.assertEqual(self.action(new,'list')[0],401)
    def test_rule_privacy_edit_toggle_preview_and_follow(self):
        _,a=self.pair(1);_,b=self.pair(2)
        code,d=self.action(a,'save',filters={'merchant':'dmit','keyword':'MALIBU|CORONA','kind':['special','historical']});self.assertEqual(code,200)
        rid=d['rules'][0]['id'];self.assertEqual(self.action(b,'list')[1]['rules'],[])
        self.assertEqual(self.action(b,'toggle',id=rid,enabled=False)[0],400)
        self.assertEqual(self.action(b,'remove',id=rid)[0],400)
        self.assertEqual(self.action(b,'save',id=rid,filters={'merchant':'dmit'})[0],400)
        self.assertEqual(self.action(a,'save',id=rid,filters={'merchant':'dmit','keyword':'MALIBU'})[0],200)
        self.assertGreaterEqual(self.action(a,'preview',filters={'merchant':'dmit','keyword':'MALIBU'})[1]['count'],1)
        self.assertEqual(self.action(a,'toggle',id=rid,enabled=False)[1]['rules'][0]['enabled'],False)
        with app.db() as c:self.assertNotIn(1,features.eligible_chats(c,{'id':'dmit:186','name':'MALIBU','merchant':'dmit'},int(time.time())))
        self.assertEqual(self.action(a,'follow',product='dmit:186')[1]['items'][0]['id'],'dmit:186')
        self.assertEqual(self.action(b,'list')[1]['items'],[])
        self.assertEqual(self.action(a,'unfollow',product='dmit:186')[1]['items'],[])
    def test_test_notification_uses_bound_chat_and_cooldown(self):
        _,token=self.pair(42)
        with patch.object(app,'http_json',return_value={'ok':True,'result':{'message_id':123,'chat':{'id':42}}}) as call:
            code,result=self.action(token,'test',chat=999);self.assertEqual(code,200);self.assertEqual(result['mode'],'test_transport_only');self.assertGreaterEqual(result['transport_ms'],0)
            self.assertEqual(self.action(token,'test')[0],429)
            call.assert_called_once();self.assertTrue(call.call_args.args[0].endswith('/sendMessage'))
            self.assertEqual(call.call_args.args[1]['chat_id'],42);self.assertIn('不是实际补货',call.call_args.args[1]['text'])
    def test_web_endpoint_and_cross_origin(self):
        self.assertEqual(self.action('','list')[0],401)
        with urllib.request.urlopen(self.base+'/subscriptions') as r:
            self.assertIn('frame-ancestors',r.headers['Content-Security-Policy']);self.assertIn('配对码',r.read().decode())
        self.assertEqual(self.post('/api/session',{'code':'x'*43},headers={'Origin':'https://other.example'})[0],403)
    def test_allowlist(self):
        _,token=self.pair(42)
        with patch.dict(os.environ,{'TG_ALLOWED_CHAT_IDS':'43'}):self.assertEqual(self.action(token,'list')[0],401)
    def test_paused_rule_does_not_queue_alert(self):
        _,token=self.pair(42);r=self.action(token,'save',filters={'merchant':'dmit'})[1]['rules'][0];self.action(token,'toggle',id=r['id'],enabled=False)
        p=app.normalize({'id':'dmit:186','merchant':'dmit','name':'MALIBU'});now=int(time.time())-2
        with app.db() as c:
            self.e.ingest(c,'stockping',p,p['id'],'out',now,now)
            self.e.ingest(c,'stockping',p,p['id'],'in',now+1,now+1)
            self.assertEqual(c.execute('SELECT count(*) FROM outbox').fetchone()[0],0)

    def test_persistent_renewal_and_device_limit(self):
        now=int(time.time())
        with app.db(write=True) as c:
            issued=subscriptions.issue_session(c,1,True,'测试',now)
            token=issued['token']
            self.assertEqual(issued['expires_in'],90*86400)
            self.assertIsNone(subscriptions.renew(c,token,now+1))
            self.assertEqual(subscriptions.renew(c,token,now+3601)['expires_in'],90*86400)
            temp=subscriptions.issue_session(c,2,False,'临时设备',now)
            self.assertEqual(subscriptions.renew(c,temp['token'],now+3601)['expires_in'],86400-3601)
            for _ in range(9):self.assertEqual(subscriptions.issue_session(c,1,now=now)['state'],'connected')
            self.assertEqual(subscriptions.issue_session(c,1,now=now)['state'],'limit')
            self.assertIsNotNone(subscriptions.session_info(c,token,now))
            subscriptions.verified_bot(c,123)
            subscriptions.verified_bot(c,123)
            self.assertIsNotNone(subscriptions.session_info(c,token,now))
            app_chat=3
            c.execute('INSERT OR IGNORE INTO subs(chat,product) VALUES(?,?)',(app_chat,'dmit:186'))
            self.assertTrue(subscriptions.verified_bot(c,456))
            self.assertIsNone(subscriptions.session_info(c,token,now))
            self.assertEqual(subscriptions.notification_state(c,app_chat),'reauthorize')
            self.assertTrue(c.execute('SELECT 1 FROM subs WHERE chat=?',(app_chat,)).fetchone())
    def test_pair_code_response_recovery(self):
        with app.db(write=True) as c:
            code=subscriptions.create_pair(c,1)
            a=subscriptions.exchange(c,code,proof='x'*43)
            b=subscriptions.exchange(c,code,proof='x'*43)
            self.assertEqual(a['token'],b['token'])
            self.assertIsNone(subscriptions.exchange(c,code,proof='y'*43))
            subscriptions.revoke(c,1)
            self.assertIsNone(subscriptions.exchange(c,code,proof='x'*43))

class WHMCSIdentityTests(unittest.TestCase):
    def test_seo_identity_and_stock(self):
        host=registry.hosts_for('dmit');u='https://www.dmit.io/index.php?rp=%2Fstore%2Fblack-friday-2024%2F1-gb-kvm-vps-black-friday-2024';key,pid,canonical=discovery.product_link(u,'dmit',host)
        self.assertEqual(pid,'');self.assertEqual(discovery.product_link(canonical,'dmit',host)[0],key)
        self.assertEqual(discovery.detail_state('<p>The plan you selected is out of stock and not available for ordering at this time.</p>',u,'dmit',key,host),'out')
        self.assertEqual(discovery.detail_state('<p>Order now</p>',u,'dmit',key,host),'unknown')
        self.assertIsNone(discovery.product_link('https://www.dmit.io/store/black-friday-2024','dmit',host))
    def test_card_stock_by_exact_slug(self):
        base='https://my.frantech.ca/cart.php';host=registry.hosts_for('buyvm')
        html='<div><h3>LV RYZEN KVM 512MB</h3><a href="/store/las-vegas/512mb">Order Now</a><span>0 Available</span></div><div><h3>LV RYZEN KVM 1GB</h3><a href="/store/las-vegas/1gb">Order Now</a><span>2 Available</span></div>'
        rows,_=discovery.parse_catalog(html,base,'buyvm',host)
        self.assertEqual({p['name']:s for p,s in rows},{'LV RYZEN KVM 512MB':'out','LV RYZEN KVM 1GB':'in'})
if __name__=='__main__':unittest.main()
