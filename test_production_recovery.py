"""Regression fixtures for production source recovery; no network or Telegram."""
import json,socket,tempfile,time,unittest,urllib.error
from email.utils import formatdate
import app,inventory as inv
from test_app import FakeClient

class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.DB
        app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE
        self.now=int(time.time())-3
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;self.tmp.cleanup()
    def product(self,pid='99001'):
        return dict(id='dmit:'+pid,merchant='dmit',name='VPS '+pid,pid=pid,in_stock=False,last_checked=self.now)
    def adapter(self,name='stockping'):
        return inv.Aggregate(self.e,name,'https://example.com/v1',30)
    def test_transport_and_clock_metadata(self):
        self.e.client=FakeClient([(200,{'Date':formatdate(self.now,usegmt=True),'Age':'2'},{'ok':True}),urllib.error.URLError(socket.gaierror(-3,'private-value'))])
        self.e.probe_json('stockping.products','https://example.com/v1/products?secret=hidden')
        with self.assertRaises(urllib.error.URLError):
            self.e.probe_json('stockping.products','https://example.com/v1/products?secret=hidden')
        entry=self.e.diagnostics()['transport'][0]
        self.assertEqual(entry['error_class'],'dns');self.assertGreater(entry['last_http_success'],0)
        self.assertNotIn('hidden',json.dumps(entry));self.assertNotIn('private-value',json.dumps(entry))
    def test_snapshot_reason_report_without_inventing_time(self):
        a=self.adapter()
        self.e.client=FakeClient([{'merchants':[{'id':'dmit','online':True}]},{'products':[dict(self.product(),last_checked=None)]}])
        with self.assertRaises(ValueError):a.snapshot()
        d=self.e.diagnostics();c=d['contracts'][0]
        self.assertEqual(c['fresh_products'],0);self.assertEqual(c['reason_counts'],{'missing_time':1})
        self.assertEqual(c['merchant_results']['dmit']['total'],1)
        self.assertFalse(a.ready.is_set())
    def observe(self,source,pid):
        item=app.normalize(self.product(pid))
        with app.db() as c:self.e.ingest(c,source,item,item['id'],'out',self.now,self.now)
    def test_backup_wakes_on_primary_partial_coverage_or_stream_failure(self):
        a=self.adapter('kunai')
        self.observe('stockping','99001');self.observe('kunai','99001')
        self.e.health('stockping.snapshot','ok','1')
        self.assertFalse(a._is_standby())
        self.e.health('stockping.events','ok','1');a._standby_cached=(0,False)
        self.assertTrue(a._is_standby())
        self.observe('kunai','99002');a._standby_cached=(0,False)
        self.assertFalse(a._is_standby())
        self.observe('stockping','99002');a._standby_cached=(0,False)
        self.assertTrue(a._is_standby())
        self.e.health('stockping.events','error','network');a._standby_cached=(0,False)
        self.assertFalse(a._is_standby())
    def test_malformed_event_does_not_wedge_cursor(self):
        a=self.adapter()
        a.read_merchants([{'id':'dmit','online':True,'last_checked':self.now}],self.now)
        bad=self.product('99001');good=self.product('99002')
        a.e.config['bindings']={'stockping:dmit:dmit:99001':'bwh:missing'}
        with app.db() as c:
            self.e.cursor(c,'stockping.poll',10);self.e.cursor(c,'stockping.bootstrapped','1')
            item=app.normalize(good)
            self.e.ingest(c,'stockping',item,'dmit:dmit:99002','out',self.now,self.now)
        events=[{'id':11,'type':'restock','ts':self.now+1,'product':bad},{'id':12,'type':'restock','ts':self.now+1,'product':good}]
        self.e.client=FakeClient([{'next':12,'events':events}])
        n,h,initial=a.poll_events()
        self.assertEqual((n,h,initial),(2,1,False));self.assertEqual(self.e.get_cursor('stockping.poll'),'12')
        with app.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM seen_events').fetchone()[0],1)
    def test_unknown_snapshot_cannot_erase_newer_stream(self):
        p=app.normalize(self.product())
        with app.db() as c:
            self.e.ingest(c,'stockping',p,'dmit:dmit:99001','in',self.now+1,self.now+1)
            self.e.ingest(c,'stockping',p,'dmit:dmit:99001','unknown',None,self.now+2,snapshot_cutoff=self.now)
            self.assertEqual(c.execute('SELECT status FROM observations WHERE product=? AND source=?',(p['id'],'stockping')).fetchone()[0],'in')
            self.e.ingest(c,'stockping',p,'dmit:dmit:99001','unknown',None,self.now+3,snapshot_cutoff=self.now+2)
            self.assertEqual(c.execute('SELECT status FROM observations WHERE product=? AND source=?',(p['id'],'stockping')).fetchone()[0],'unknown')
    def test_duplicate_snapshot_quarantines_previous_identity_only(self):
        a=self.adapter()
        p=self.product();other=self.product('99002')
        self.e.client=FakeClient([{'merchants':[{'id':'dmit','online':True,'last_checked':self.now}]},{'products':[p,other]}])
        a.snapshot()
        self.e.client=FakeClient([{'merchants':[{'id':'dmit','online':True,'last_checked':self.now}]},{'products':[p,dict(p,name='Conflict'),other]}])
        a.snapshot()
        rows={x['id']:x for x in self.e.products()}
        self.assertEqual(rows['dmit:99001']['status'],'unknown')
        self.assertEqual(rows['dmit:99002']['status'],'out')
    def test_ppflight_stale_contract_reports_reason(self):
        self.e.client=FakeClient([{'schema':'ppflight.public-stock.v1','sales_open':True,'updated_at':self.now-10000,'data':[]}])
        with self.assertRaises(ValueError):inv.PPFlight(self.e).snapshot()
        self.assertEqual(self.e.diagnostics()['contracts'][0]['reason_counts'],{'stale':1})

if __name__=='__main__':unittest.main()
