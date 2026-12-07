"""Regression cases for failures found during P4 audit. All fixtures synthetic."""
import io,json,os,tempfile,time,threading,unittest,urllib.request,urllib.error
from unittest.mock import patch
import app,inventory as inv,discovery,registry
from test_app import FakeClient

class Hardening(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.DB;app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE;self.n=int(time.time())-30
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;self.tmp.cleanup()
    def row(self,key='dmit:186'):
        return next(p for p in self.e.products() if p['id']==key)
    def observe(self,state,ts,source='stockping',key='dmit:186'):
        with app.db() as c:return self.e.ingest(c,source,self.row(key),key,state,ts,self.n+10)
    def test_conflict_tombstone(self):
        self.observe('out',self.n);self.observe('in',self.n);self.observe('in',self.n)
        self.assertEqual(self.row()['status'],'out')
        self.observe('in',self.n+1);self.assertEqual(self.row()['status'],'in')
        with app.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)
    def test_unknown_prevents_old_replay(self):
        self.observe('in',self.n);self.observe('unknown',self.n+5);self.observe('in',self.n+2)
        self.assertEqual(self.row()['status'],'out')
    def test_disappeared_snapshot_preserves_archive(self):
        self.observe('in',self.n)
        with app.db() as c:self.e.reconcile_snapshot(c,'stockping',set(),self.n+1)
        self.assertEqual(self.row()['status'],'out');self.assertEqual(len(self.e.products()),138)
    def test_newer_sse_survives_snapshot_cutoff(self):
        self.observe('in',self.n+4)
        with app.db() as c:self.e.reconcile_snapshot(c,'stockping',set(),self.n+1)
        self.assertEqual(self.row()['status'],'in')
    def test_snapshot_invalid_only_does_not_open_stream(self):
        a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30)
        self.e.client=FakeClient([[{'id':'dmit','online':True}],[{'id':'dmit:186','merchant':'dmit','name':'Plan','in_stock':True}]])
        with self.assertRaises(ValueError):a.snapshot()
        self.assertFalse(a.ready.is_set())
    def test_slow_backup_ttl(self):
        a=inv.Aggregate(self.e,'kunai','https://example.com/v1',60)
        self.assertGreaterEqual(a.ttl,180)
    def test_cursor_reset(self):
        a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30)
        with app.db() as c:
            self.e.cursor(c,'stockping.poll',100);self.e.cursor(c,'stockping.bootstrapped','1');self.e.cursor(c,'stockping.sse','100')
        self.e.client=FakeClient([{'events':[],'next':2}])
        with self.assertRaisesRegex(ValueError,'cursor reset'):a.poll_events()
        self.assertIsNone(self.e.get_cursor('stockping.poll'));self.assertIsNone(self.e.get_cursor('stockping.sse'))
    def test_disabled_merchant_cannot_create_live_stock(self):
        self.e.config['disabled_merchants']=['dmit'];self.observe('in',self.n)
        self.assertEqual(self.row()['status'],'out')
    def test_hidden_stock_does_not_count(self):
        html='<div><h3>Plan</h3><span hidden>In stock</span><template><span>In stock</span></template><a aria-disabled="true" href="/cart.php?a=add&amp;pid=8">Order Now</a></div>'
        rows,_=discovery.parse_catalog(html,'https://www.dmit.io/','dmit',registry.hosts_for('dmit'))
        self.assertEqual(rows[0][1],'unknown')
    def test_direct_detail_survives_catalog_unknown(self):
        p=app.normalize({'id':'buyvm:99999','merchant':'buyvm','name':'Fixture VPS','pid':'99999'})
        with app.db() as c:
            self.e.ingest(c,'detail',p,p['id'],'in',self.n,self.n)
            self.e.ingest(c,'official',p,p['id'],'unknown',self.n+1,self.n+1)
        self.assertEqual(self.row(p['id'])['inventory_source'],'detail')
    def test_detail_identity_is_exact(self):
        url='https://www.digitalvirt.com/store/la-vps-4837/z1-1c1g';hosts=registry.hosts_for('digitalvirt')
        self.assertEqual(discovery.product_link(url,'digitalvirt',hosts)[0],'digitalvirt:34')
        self.assertEqual(discovery.detail_state('<p>目前该项目已暂时售罄</p>',url,'digitalvirt','digitalvirt:34',hosts),'out')
        self.assertEqual(discovery.detail_state('<p>目前该项目已暂时售罄</p>',url,'digitalvirt','digitalvirt:35',hosts),'unknown')
        self.assertEqual(discovery.detail_state('<p>立即订购</p>',url,'digitalvirt','digitalvirt:34',hosts),'unknown')
    def test_whmcs_redirect_cannot_assume_pid(self):
        self.assertEqual(inv.whmcs_state('<p>This product is out of stock</p>','https://www.dmit.io/cart.php?a=add&pid=187','186',{'www.dmit.io'}),'unknown')
    def test_direct_coverage_includes_nonwinning_source(self):
        p=app.normalize({'id':'buyvm:99999','merchant':'buyvm','name':'Fixture VPS','pid':'99999'})
        with app.db() as c:
            self.e.ingest(c,'whmcs',p,p['id'],'out',self.n,self.n)
            self.e.ingest(c,'stockping',p,p['id'],'out',self.n+1,self.n+1)
        c=registry.coverage(self.e.products(),[],self.e.config)
        self.assertEqual(c['direct_live_merchants'],1)
    def test_rate_gate_shared_retry_after(self):
        class C:
            def get(self,*a,**kw):raise inv.FetchError('HTTP 429',90)
        self.e.client=C()
        with self.assertRaises(inv.FetchError):self.e.merchant_get('buyvm','https://my.frantech.ca/',allowed_hosts={'my.frantech.ca'})
        self.assertGreaterEqual(self.e._merchant_due['buyvm']-time.monotonic(),89)
    def test_readiness_distinguishes_liveness(self):
        server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            url='http://127.0.0.1:'+str(server.server_port)
            self.assertTrue(json.load(urllib.request.urlopen(url+'/healthz'))['ok'])
            with self.assertRaises(urllib.error.HTTPError) as ex:urllib.request.urlopen(url+'/readyz')
            self.assertEqual(ex.exception.code,503);ex.exception.close()
            self.observe('in',self.n);self.assertTrue(json.load(urllib.request.urlopen(url+'/readyz'))['ready'])
        finally:server.shutdown();server.server_close();t.join()
    def test_stop_cancels_queue_with_audit_record(self):
        app.add_sub(42,'dmit:186');self.observe('out',self.n);self.observe('in',self.n+1)
        with patch.object(app,'send'):app.handle({'message':{'chat':{'id':42,'type':'private'},'text':'/stop'}})
        with app.db() as c:self.assertEqual(c.execute('SELECT delivery_state FROM outbox').fetchone()[0],'cancelled')
        with patch.object(app,'send') as send:app.outbox_once();send.assert_not_called()
