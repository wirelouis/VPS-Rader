"""Production regression: retired provider, writer admission, clock, and expiry."""
import json,threading,time,tempfile,unittest,sqlite3
from unittest.mock import patch
from email.utils import formatdate
import app,inventory as inv,registry,features,subscriptions
from db_gate import WriteGate
from test_app import FakeClient
class UIStability(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.DB;self.gate=app.WRITE_GATE
        app.DB=self.tmp.name+'/radar.db';app.WRITE_GATE=WriteGate();app.init();self.e=app.ENGINE;self.now=int(time.time())-2
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;app.WRITE_GATE=self.gate;self.tmp.cleanup()
    def test_retired_merchant_remains_hidden_even_after_upgrade(self):
        key='shlii:legacy:1';p=dict(id=key,merchant='shlii',name='Legacy plan')
        with app.db() as c:
            c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(key,json.dumps(p)))
            c.execute('INSERT INTO subs VALUES(?,?)',(1,key))
            self.assertFalse(self.e.ingest(c,'official',p,key,'in',self.now,self.now))
            self.assertFalse(features.eligible_chats(c,p,self.now))
            self.assertTrue(subscriptions.list_for(c,1)['items'][0]['retired'])
        self.assertNotIn('shlii',registry.REGISTRY)
        self.assertFalse(any(r['merchant']=='shlii' for r in self.e.products()))
        self.assertEqual(registry.coverage(self.e.products(),[],{})['target_merchants'],50)
    def test_dedione_retirement_keeps_history_and_subscription(self):
        key='dedione:legacy:1';p=dict(id=key,merchant='dedione',name='Legacy DediOne')
        with app.db(write=True) as c:
            c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(key,json.dumps(p)))
            c.execute('INSERT INTO subs VALUES(?,?)',(1,key))
            c.execute('INSERT INTO events(product,kind,ts,source) VALUES(?,?,?,?)',(key,'soldout',self.now,'official'))
            self.assertFalse(self.e.ingest(c,'official',p,key,'in',self.now+1,self.now+1))
            self.assertFalse(features.eligible_chats(c,p,self.now))
            self.assertTrue(subscriptions.list_for(c,1)['items'][0]['retired'])
            self.assertEqual(c.execute('SELECT count(*) FROM events WHERE product=?',(key,)).fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM products WHERE id=?',(key,)).fetchone()[0],1)
        self.assertIn('dedione',registry.RETIRED)
        self.assertNotIn('dedione',registry.REGISTRY)
        self.assertFalse(any(r['merchant']=='dedione' for r in self.e.products()))
        self.assertFalse(any(r['id']=='dedione' for r in registry.coverage(self.e.products(),[],{})['merchants']))
    def test_concurrent_writes_and_priority(self):
        order=[];errors=[];go=threading.Event()
        def worker(name,priority=False):
            try:
                go.wait()
                with app.db(write=True,priority=priority) as c:
                    order.append(name)
                    for i in range(25):
                        c.execute('INSERT INTO meta VALUES(?,?)',(name+str(i),'1'))
                    time.sleep(.01)
            except Exception as ex:errors.append(ex)
        with app.db(write=True):
            workers=[threading.Thread(target=worker,args=(str(i),i==5)) for i in range(6)]
            for t in workers:t.start()
            go.set()
            deadline=time.monotonic()+3
            while app.WRITE_GATE.stats()['pending']<6 and time.monotonic()<deadline:time.sleep(.01)
            self.assertEqual(app.WRITE_GATE.stats()['pending'],6)
        for t in workers:t.join(5);self.assertFalse(t.is_alive())
        self.assertEqual(errors,[]);self.assertEqual(order[0],'5')
        with app.db() as c:self.assertEqual(c.execute("SELECT COUNT(*) FROM meta WHERE key GLOB '[0-5][0-9]*'").fetchone()[0],150)
        self.assertEqual(app.WRITE_GATE.stats()['lock_errors'],0)
    def test_clock_warning_uses_recent_coherent_sources(self):
        self.e.client=FakeClient([(200,{'Date':formatdate(self.now+86,usegmt=True)},{})]*3)
        for name in ('stockping.products','kunai.products','ppflight.stock'):
            self.e.probe_json(name,'https://example.com/stock')
        report=self.e.clock_status()
        self.assertTrue(report['suspected_skew']);self.assertLessEqual(report['offset_s'],-80)
        self.assertFalse(self.e.clock_status(now=int(time.time())+301)['suspected_skew'])
    def test_ppflight_near_expiry_forces_get_and_does_not_extend(self):
        a=inv.PPFlight(self.e);now=int(time.time())
        a.etag='old';a.updated=now-self.e.ttl+10
        self.e.client=FakeClient([(304,{},None)])
        with self.assertRaisesRegex(ValueError,'304 without fresh conditional'):a.snapshot()
        self.assertEqual(self.e.client.calls[0][1],{'Cache-Control':'no-cache'})
        self.assertIsNone(a.etag)
    def test_health_batch(self):
        self.e.health_many([('stockping.merchant.bwh','ok','1'),('stockping.merchant.dmit','error','0')],self.now)
        self.e.health_many([('stockping.merchant.dmit','ok','1')],self.now+1)
        with app.db() as c:
            self.assertEqual(c.execute("SELECT failures FROM source_health WHERE name='stockping.merchant.dmit'").fetchone()[0],0)
if __name__=='__main__':unittest.main()
