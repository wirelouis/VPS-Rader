"""Offline regression suite. Mock payloads are fixtures, not captured live responses."""
import tempfile, unittest, os, time, json, io, threading, urllib.request
from unittest.mock import patch
import app
import inventory as inv

class FakeClient:
    def __init__(self, responses):self.responses=list(responses);self.calls=[]
    def json(self,url,headers=None,timeout=20):
        self.calls.append((url,headers or {},timeout))
        item=self.responses.pop(0)
        if isinstance(item,Exception):raise item
        return item if isinstance(item,tuple) else (200,{},item)

class TestRadar(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old_db=app.DB;app.DB=os.path.join(self.tmp.name,'test.db');app.init();self.e=app.ENGINE;self.n=int(time.time())-30
    def tearDown(self):
        self.e.stop.set();app.DB=self.old_db;self.tmp.cleanup()
    def item(self,m='dmit',pid='186'):
        return app.normalize({'id':m+':'+pid,'merchant':m,'name':'Test Plan','pid':pid,'in_stock':False})
    def obs(self,source,state,ts=None,now=None,item=None,upstream=None,**kw):
        item=item or self.item();ts=self.n if ts is None else ts;now=ts if now is None else now
        with app.db() as c:
            c.execute('BEGIN IMMEDIATE')
            return self.e.ingest(c,source,item,upstream or item['id'],state,ts,now,**kw)
    def count(self,table):
        with app.db() as c:return c.execute('SELECT count(*) FROM '+table).fetchone()[0]
    def prod(self,key='dmit:186',now=None):return next(x for x in self.e.products(now) if x['id']==key)
    def test_seed(self):
        self.assertEqual(len(app.products()),172);self.assertEqual(sum(bool(x['pid']) for x in app.products()),98);self.assertTrue(all(x['status']=='out' and not x['stock_verified'] for x in app.products()))
    def test_no_default_subscription(self):self.assertEqual(self.count('subs'),0)
    def test_restock_preserves_seed_and_deduplicates(self):
        app.add_sub(42,'dmit:186');self.obs('stockping','out');self.obs('stockping','in',self.n+1);self.obs('stockping','in',self.n+2);self.obs('stockping','in',self.n+2)
        self.assertEqual(self.count('events'),1);self.assertEqual(self.count('outbox'),1)
        p=self.prod();self.assertEqual(p['kind'],'special');self.assertIn('nodeseek',p['source']);self.assertEqual(p['name'],'LAX.Pro.MALIBU');self.assertEqual(p['inventory_source'],'stockping')
    def test_stale_no_restock(self):
        self.obs('stockping','out');self.assertEqual(self.prod(now=self.n+app.TTL+1)['status'],'out');self.obs('stockping','in',self.n+app.TTL+1);self.assertEqual(self.count('events'),0)
    def test_first_observation_is_baseline(self):
        app.add_sub(42,'dmit:186');self.obs('stockping','in');self.assertEqual(self.count('events'),0);self.assertEqual(self.count('outbox'),0)
    def test_old_event_cannot_regress_state(self):
        self.obs('stockping','out',self.n+5);self.obs('stockping','in',self.n+2,self.n+6);self.assertEqual(self.prod()['status'],'out');self.assertEqual(self.count('events'),0)
    def test_same_timestamp_conflict_unknown(self):
        self.obs('stockping','out');self.obs('stockping','in');self.assertEqual(self.prod()['status'],'out');self.assertEqual(self.count('events'),0)
    def test_unknown_only_invalidates_its_source(self):
        self.obs('stockping','in');self.obs('kunai','out');self.obs('stockping','unknown',self.n+1);self.assertEqual(self.prod()['inventory_source'],'kunai');self.assertEqual(self.prod()['status'],'out');self.assertEqual(self.count('events'),0)
    def test_fallback_source_switch_no_fake_restock(self):
        self.obs('stockping','out');self.obs('kunai','in',self.n+1);self.assertEqual(self.prod()['status'],'out');self.e.invalidate_merchant('stockping','dmit');self.assertEqual(self.prod()['status'],'in');self.assertEqual(self.count('events'),0)
        self.obs('kunai','out',self.n+2);self.obs('kunai','in',self.n+3);self.assertEqual(self.count('events'),2)
    def test_primary_recovers_without_fake_event(self):
        self.obs('kunai','out');self.obs('stockping','in',self.n+1);self.assertEqual(self.prod()['status'],'in');self.assertEqual(self.count('events'),0)
    def test_fresh_ppflight_unknown_blocks_backup(self):
        item=self.item('ppflight','63');self.obs('stockping','in',item=item);self.obs('ppflight','unknown',self.n+1,item=item);self.assertEqual(self.prod('ppflight:63')['status'],'out');self.assertEqual(self.count('events'),0)
    def test_ppflight_newest_observation_cross_source_alerts(self):
        item=self.item('ppflight','73');app.add_sub(42,'ppflight:73')
        # Official out, then faster StockPing in -> immediate restock alert
        self.obs('ppflight','out',self.n,item=item)
        self.obs('stockping','in',self.n+1,item=item)
        self.assertEqual(self.prod('ppflight:73')['status'],'in')
        self.assertEqual(self.prod('ppflight:73')['inventory_source'],'stockping')
        self.assertEqual(self.count('events'),1);self.assertEqual(self.count('outbox'),1)
        # Official catches up with in -> no duplicate alert
        self.obs('ppflight','in',self.n+2,item=item)
        self.assertEqual(self.prod('ppflight:73')['inventory_source'],'ppflight')
        self.assertEqual(self.count('events'),1);self.assertEqual(self.count('outbox'),1)
        # StockPing sees sold out, then official sees restock -> tracks both transitions
        self.obs('stockping','out',self.n+3,item=item)
        self.assertEqual(self.prod('ppflight:73')['status'],'out')
        self.assertEqual(self.count('events'),2)
        self.obs('ppflight','in',self.n+4,item=item)
        self.assertEqual(self.prod('ppflight:73')['status'],'in')
        self.assertEqual(self.count('events'),3)
        # Stale out-of-order aggregate observation does not override newer official state
        self.obs('kunai','out',self.n+2,item=item)
        self.assertEqual(self.prod('ppflight:73')['status'],'in')
        self.assertEqual(self.prod('ppflight:73')['inventory_source'],'ppflight')
        self.assertEqual(self.count('events'),3)
    def test_ppflight_flash_restock_and_same_timestamp_conflict(self):
        item=self.item('ppflight','73');app.add_sub(42,'ppflight:73')
        self.obs('ppflight','out',self.n,item=item)
        self.obs('stockping','in',self.n+1,item=item)
        self.obs('stockping','out',self.n+2,item=item)
        self.obs('ppflight','out',self.n+30,item=item)
        self.assertEqual(self.prod('ppflight:73')['status'],'out')
        self.assertEqual(self.count('events'),2);self.assertEqual(self.count('outbox'),1)
        # Same-timestamp conflict stays conservative (out/unverified) and emits no alert
        conflict=self.item('ppflight','74')
        self.obs('ppflight','out',self.n,item=conflict)
        self.obs('stockping','in',self.n,item=conflict)
        self.assertEqual(self.prod('ppflight:74')['status'],'out')
        self.assertFalse(self.prod('ppflight:74')['stock_verified'])
    def test_ppflight_older_unknown_does_not_block_newer_stockping(self):
        item=self.item('ppflight','73')
        self.obs('ppflight','unknown',self.n,item=item)
        self.obs('stockping','in',self.n+1,item=item)
        self.assertEqual(self.prod('ppflight:73')['status'],'in')
        self.assertEqual(self.prod('ppflight:73')['inventory_source'],'stockping')
    def test_ppflight_without_official_keeps_aggregate_priority(self):
        item=self.item('ppflight','73')
        self.obs('stockping','out',self.n,item=item)
        self.obs('kunai','in',self.n+1,item=item)
        self.assertEqual(self.prod('ppflight:73')['status'],'out')
        self.assertEqual(self.prod('ppflight:73')['inventory_source'],'stockping')
        self.assertEqual(self.count('events'),0)
    def test_akile_dual_source_binding_and_newest_alert(self):
        from gap_review import reconcile_akile
        from unittest.mock import patch
        official_id='akile:official:deadbeefdeadbeefdeadbeef'
        official=dict(id=official_id,merchant='akile',pid='',name='MOLite · Mini',kind='unclassified',url='https://akile.ai/zh-cn/shop/server',source='test')
        agg=self.item('akile','1017')
        # Case 1: Official exists first -> StockPing binds onto same canonical ID and triggers alert
        with app.db(write=True) as c:
            self.e.ingest(c,'akile',official,'1:2:1017','out',self.n,self.n)
            c.execute('INSERT OR IGNORE INTO subs VALUES(?,?)',(42,official_id))
            self.e.ingest(c,'stockping',agg,'akile:1017','in',self.n+1,self.n+1)
        p=self.prod(official_id)
        self.assertEqual(p['status'],'in')
        self.assertEqual(p['inventory_source'],'stockping')
        self.assertFalse(any(x['id']=='akile:1017' for x in self.e.products()))
        # Official catches up -> delivery still goes out (not cancelled as source_changed)
        with app.db(write=True) as c:
            self.e.ingest(c,'akile',official,'1:2:1017','in',self.n+2,self.n+2)
        with patch.object(app,'send',return_value={'message_id':7}) as send:
            app.outbox_once()
            send.assert_called_once()
        # Case 2: Aggregate exists first -> reconcile_akile merges akile:1018 into official row
        agg2=self.item('akile','1018')
        official2_id='akile:official:cafebabecafebabecafebabe'
        official2=dict(id=official2_id,merchant='akile',pid='',name='MOLite · Pro',kind='unclassified',url='https://akile.ai/zh-cn/shop/server',source='test')
        with app.db(write=True) as c:
            self.e.ingest(c,'stockping',agg2,'akile:1018','out',self.n,self.n)
            self.e.ingest(c,'akile',official2,'1:2:1018','out',self.n+1,self.n+1)
            reconcile_akile(self.e,c,official2,'1:2:1018',self.n+1)
        self.assertFalse(any(x['id']=='akile:1018' for x in self.e.products()))
        self.assertTrue(any(x['id']==official2_id for x in self.e.products()))
    def test_diagnostics_upstream_drift(self):
        a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30)
        a.merchants={'bwh':(True,False,self.n),'brandnew':(True,False,self.n),'rfchost':(True,False,self.n),'ovh':(True,False,self.n)}
        self.e.adapters=[a]
        drift=self.e.diagnostics()['upstream_drift']
        self.assertEqual(drift['upstream_merchants'],4)
        self.assertEqual(drift['unregistered'],['brandnew'])
        self.assertEqual(drift['retired_but_upstream'],['rfchost'])
        self.assertEqual(drift['not_aggregate'],['ovh'])
        self.assertIn('dmit',drift['missing_from_upstream'])
    def test_risky_flap_filter(self):
        item=self.item('panstar','680');self.obs('stockping','in',item=item);self.obs('stockping','out',self.n+1,item=item);self.obs('stockping','out',self.n+7,item=item);self.obs('stockping','in',self.n+14,item=item);self.assertEqual(self.count('events'),0)
    def test_risky_confirmed_transition(self):
        item=self.item('panstar','680');self.obs('stockping','out',item=item);self.obs('stockping','in',self.n+1,item=item);self.obs('stockping','in',self.n+1+self.e.confirm_gap,item=item);self.assertEqual(self.count('events'),1)
    def test_cooldown(self):
        app.add_sub(42,'dmit:186');self.obs('stockping','out');self.obs('stockping','in',self.n+1);self.obs('stockping','out',self.n+2);self.obs('stockping','in',self.n+3);self.assertEqual(self.count('events'),3);self.assertEqual(self.count('outbox'),1)
    def test_schema_and_url(self):
        with self.assertRaises(ValueError):inv.payload_rows({'message':'error'},('products','data'))
        with self.assertRaises(ValueError):inv.check_complete({'total':3},[{}])
        self.assertEqual(app.state({'status':'error'}),'unknown');self.assertEqual(app.state({'in_stock':False}),'out');self.assertEqual(app.state({'in_stock':False,'status':'available'}),'unknown');self.assertEqual(app.state({'status':'unavailable'}),'unknown');self.assertEqual(app.state({'status':'soldout'}),'out')
        self.assertEqual(app.clean_url('https://www.dmit.io/aff.php?aff=8971&pid=186'),'https://www.dmit.io/cart.php?a=add&pid=186');self.assertEqual(app.clean_url('https://vmrack.net/?ref_code=abc'),'')
    def test_merchant_freshness_and_offline(self):
        a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30);r={'id':'dmit:186','merchant':'dmit','name':'Plan','in_stock':False};item,_=a.normalize(r)
        a.read_merchants({'merchants':[{'id':'dmit','online':True,'last_success':self.n}]},self.n);self.assertEqual(a.observation_time(r,item,self.n),self.n)
        self.assertIsNone(a.observation_time(r,item,self.n+self.e.ttl+1));a.read_merchants({'merchants':[{'id':'dmit','online':False,'last_success':self.n}]},self.n+1);self.assertIsNone(a.observation_time(r,item,self.n+1))
    def test_unverified_aggregate_imports_only_catalog(self):
        self.e.client=FakeClient([{'merchants':[{'id':'dmit','online':True}]},{'products':[{'id':'dmit:186','merchant':'dmit','name':'Plan','in_stock':True}]}]);a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30)
        with self.assertRaises(ValueError):a.snapshot()
        self.assertEqual(self.prod()['status'],'out');self.assertEqual(self.count('events'),0)
    def test_aggregate_snapshot(self):
        self.e.client=FakeClient([{'merchants':[{'id':'dmit','online':True,'last_success':self.n}]},{'products':[{'id':'dmit:186','merchant':'dmit','name':'Plan','in_stock':False}]}]);a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30);a.snapshot();self.assertEqual(self.prod()['status'],'out')
    def test_event_cursor_bootstrap_and_replay(self):
        a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30);a.read_merchants([{'id':'dmit','online':True,'last_success':self.n}],self.n);item=self.item();self.obs('stockping','out',upstream='dmit:dmit:186')
        ev={'id':1,'type':'restock','product_id':'dmit:186','ts':self.n+1}
        self.e.client=FakeClient([{'events':[ev],'next':1},{'events':[],'next':1},{'events':[ev],'next':2}]);a.poll_events();a.poll_events();self.assertEqual(self.count('events'),0);a.poll_events();self.assertEqual(self.count('events'),1);self.assertEqual(self.e.get_cursor('stockping.poll'),'2')
        with app.db() as c:a.event_record(c,ev,int(time.time()),True,'abc','restock')
        self.assertEqual(self.count('events'),1);self.assertEqual(self.count('seen_events'),1)
    def test_sse_multiline_heartbeat(self):
        data=b': keepalive\r\nid: 9\r\nevent: restock\r\ndata: {"a":\r\ndata: 1}\r\n\r\n';frames=list(inv.sse_frames(io.BytesIO(data)));self.assertTrue(frames[0]['heartbeat']);self.assertEqual(frames[1]['id'],'9');self.assertEqual(json.loads(frames[1]['data']),{'a':1})
    def test_ppflight_schema_etag_and_pause(self):
        def raw(ts,sales=True,available=True,state='available'):
            return {'schema':'ppflight.public-stock.v1','updated_at':ts,'sales_open':sales,'data':[{'pid':63,'name':'LIFT S2','region':'us','available':available,'state':state}]}
        self.e.client=FakeClient([(200,{'ETag':'abc'},raw(self.n,True,False,'sold_out')),(304,{},None),(200,{'ETag':'def'},raw(self.n+1)),(200,{},raw(self.n+2,False,False,'sold_out'))]);a=inv.PPFlight(self.e)
        a.snapshot();self.assertEqual(self.prod('ppflight:63')['status'],'out');a.snapshot();self.assertEqual(self.e.client.calls[1][1],{'If-None-Match':'abc'});self.assertEqual(self.prod('ppflight:63')['observed'],self.n);a.snapshot();self.assertEqual(self.count('events'),1);a.snapshot();self.assertEqual(self.prod('ppflight:63')['status'],'out');self.assertEqual(self.count('events'),1);self.assertEqual(self.prod('ppflight:archive:lift-s2')['status'],'out')
    def test_ppflight_invalid_snapshot(self):
        self.e.client=FakeClient([{'schema':'wrong','data':[]}]);a=inv.PPFlight(self.e)
        with self.assertRaises(ValueError):a.snapshot()
        self.assertEqual(len(app.products()),172)
    def test_explicit_archive_binding(self):
        self.e.config['bindings']={'ppflight:63':'ppflight:archive:lift-s2'};self.obs('ppflight','out',item=self.item('ppflight','63'),upstream='63');self.assertEqual(self.prod('ppflight:archive:lift-s2')['status'],'out');self.assertEqual(len(app.products()),172)
    def test_whmcs_positive_negative_unknown(self):
        url='https://www.dmit.io/cart.php?a=add&pid=186';hosts={'www.dmit.io'}
        self.assertEqual(inv.whmcs_state('<p>This product is currently out of stock.</p>',url,'186',hosts),'out')
        self.assertEqual(inv.whmcs_state('<h2>Configure Product</h2><form action="cart.php?a=configureproduct"></form>',url,'186',hosts),'in')
        self.assertEqual(inv.whmcs_state('<h2>Just a moment</h2><p>This product is out of stock</p>',url,'186',hosts),'unknown')
        self.assertEqual(inv.whmcs_state('<p>Out of stock</p>',url,'186',hosts),'unknown')
        self.assertEqual(inv.whmcs_state('<p>This product is out of stock</p>','https://example.org/cart.php','186',hosts),'unknown')
    def test_vmrack_rejects_table_without_public_nuxt(self):
        with self.assertRaises(ValueError):
            inv.VMRack(self.e).parse('<table><tr><td>Sold out L3.VPS.2C2G.Base</td></tr></table>')
    def test_legacy_migration(self):
        with app.db() as c:
            c.execute("DELETE FROM meta WHERE key='inventory_v2'");c.execute("UPDATE products SET status='in',observed=? WHERE id='dmit:186'",(self.n,));c.execute("INSERT INTO subs VALUES(42,'dmit:186')")
        app.init();self.e=app.ENGINE;self.assertEqual(self.prod()['status'],'out');self.assertEqual(self.count('subs'),1)
    def test_http_integration(self):
        server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            base='http://127.0.0.1:'+str(server.server_port);self.assertEqual(len(json.load(urllib.request.urlopen(base+'/api/products'))),172);self.assertIn('sources',json.load(urllib.request.urlopen(base+'/api/status')));self.assertIn('VPS',urllib.request.urlopen(base+'/').read().decode());self.assertIn(b'inventory_source',urllib.request.urlopen(base+'/api/export.csv').read())
        finally:server.shutdown();server.server_close();t.join()
    def test_outbox_filters_soldout_and_expired(self):
        app.add_sub(42,'dmit:186');self.obs('stockping','out');self.obs('stockping','in',self.n+1);self.obs('stockping','out',self.n+2)
        with patch.object(app,'send') as send:app.outbox_once();send.assert_not_called()
        with app.db() as c:self.assertEqual(c.execute('SELECT sent FROM outbox').fetchone()[0],1)

if __name__=='__main__':unittest.main()
