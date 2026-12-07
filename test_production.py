"""Regression coverage for a deployed aggregate failure and operator view."""
import json,time,tempfile,unittest
import app,inventory as inv,registry
from test_app import FakeClient

class ProductionRegression(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.DB;app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE;self.now=int(time.time())-5
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;self.tmp.cleanup()
    def product(self,m,pid='7001',name='VPS',ts=None):
        return {'merchant':m,'id':m+':'+pid,'name':name,'in_stock':True,'last_checked':self.now if ts is None else ts}
    def snapshot(self,rows,merchants):
        self.e.client=FakeClient([{'merchants':merchants},{'count':len(rows),'products':rows}]);a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30);a.snapshot();return a
    def merchant(self,m,**kw):return {'id':m,'online':True,'last_checked':self.now,**kw}
    def test_one_duplicate_does_not_roll_back_other_merchants(self):
        a=self.snapshot([self.product('dmit',name='A'),self.product('dmit',name='B'),self.product('bwh')],[self.merchant('dmit'),self.merchant('bwh')]);rows=self.e.products();cov=registry.coverage(rows,self.e.status(rows)['sources'],self.e.config)
        self.assertEqual(cov['live_merchants'],1)
        self.assertEqual(next(x for x in cov['merchants'] if x['id']=='dmit')['monitor_state'],'error')
        self.assertTrue(any('identity_conflict=2' in h['detail'] for h in self.e.status()['sources']))
        self.assertTrue(a.ready.is_set())
    def test_bad_legacy_binding_isolated(self):
        self.e.config['bindings']={'stockping:dmit:dmit:7001':'bwh:missing'}
        self.snapshot([self.product('dmit'),self.product('bwh')],[self.merchant('dmit'),self.merchant('bwh')]);self.assertTrue(any(x['merchant']=='bwh' and x['status']=='in' for x in self.e.products()))
    def test_upstream_poll_cadence_is_bounded(self):
        a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30);a.read_merchants([self.merchant('dmit',poll_interval_s=60)],self.now);r=self.product('dmit',ts=self.now-150);item,_=a.normalize(r)
        self.assertEqual(a.merchant_ttl('dmit'),180);self.assertEqual(a.observation_time(r,item,self.now),self.now-150)
        self.assertIsNone(a.observation_time(dict(r,last_checked=self.now-181),item,self.now))
    def test_missing_timestamp_does_not_poison_watermark(self):
        p=app.normalize(self.product('dmit'))
        with app.db() as c:
            self.e.ingest(c,'stockping',p,'dmit:dmit:7001','out',self.now-3,self.now)
            self.e.ingest(c,'stockping',p,'dmit:dmit:7001','unknown',None,self.now)
            self.e.ingest(c,'stockping',p,'dmit:dmit:7001','in',self.now-1,self.now)
            self.assertEqual(c.execute('SELECT status FROM observations WHERE product=? AND source=?',(p['id'],'stockping')).fetchone()[0],'in')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM events').fetchone()[0],0)
    def test_global_aggregate_failure_has_merchant_reason(self):
        self.e.health('stockping.snapshot','error','HTTP 403');self.e.health('kunai.snapshot','error','DNS failure');cov=registry.coverage(self.e.products(),self.e.status()['sources'],{})
        d=next(x for x in cov['merchants'] if x['id']=='dmit');self.assertEqual(d['monitor_state'],'error');self.assertEqual({x['name'] for x in d['checks']},{'stockping.snapshot','kunai.snapshot'})
        self.assertEqual(next(x for x in cov['merchants'] if x['id']=='ovh')['monitor_state'],'pending')
    def test_offline_does_not_advance_upstream_watermark(self):
        p=app.normalize(self.product('dmit'))
        with app.db() as c:self.e.ingest(c,'stockping',p,'dmit:dmit:7001','out',self.now-3,self.now)
        self.e.invalidate_merchant('stockping','dmit')
        with app.db() as c:
            self.e.ingest(c,'stockping',p,'dmit:dmit:7001','in',self.now-1,self.now)
            self.assertEqual(c.execute('SELECT status FROM observations WHERE product=? AND source=?',(p['id'],'stockping')).fetchone()[0],'in')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM events').fetchone()[0],0)
    def test_diagnostic_response_has_no_private_state(self):
        import threading,urllib.request
        from unittest.mock import patch
        self.e.health('stockping.snapshot','error','HTTP 403')
        self.e.health('custom.secret','error','private_url')
        app.add_sub(123456789,'dmit:186')
        srv=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);threading.Thread(target=srv.serve_forever,daemon=True).start()
        try:
            with patch.object(app,'TOKEN','token-that-must-not-appear'):
                with urllib.request.urlopen('http://127.0.0.1:'+str(srv.server_port)+'/api/diagnostics') as r:raw=r.read().decode()
            data=json.loads(raw);self.assertEqual(data['version'],app.VERSION);self.assertIn('HTTP 403',raw)
            for value in ('123456789','token-that-must-not-appear','private_url','custom.secret'):self.assertNotIn(value,raw)
        finally:srv.shutdown();srv.server_close()
