"""Regression fixtures reconstructed from the public contract probe (2026-12-07)."""
import json, tempfile, time, unittest
from unittest.mock import patch
import app, inventory as inv, registry, features, discovery
from test_app import FakeClient

class LiveContract(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.old=app.DB; app.DB=self.tmp.name+'/radar.db'; app.init(); self.e=app.ENGINE; self.now=int(time.time())-5
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;self.tmp.cleanup()
    def product(self, merchant='akko', rid='166', name='Example LAX', **kw):
        return dict(id=merchant+':'+rid,merchant=merchant,name=name,in_stock=False,status='sold_out',last_checked=self.now,price={'amount':49,'currency':'USD','cycle':'year','text':'$49/年'},spec_text='2C2G25GB SSD',spec={'cpu':2,'ram_mb':2048,'disk_gb':25,'traffic_gb':2048,'port_mbps':100,'traffic_unlimited':False},line='lax-premium',**kw)
    def snapshot(self,source='stockping',rows=None,merchants=None):
        rows=rows or [self.product()];merchants=merchants or [{'id':'akko','online':True,'last_checked':self.now,'source_delay_s':0}]
        self.e.client=FakeClient([{'merchants':merchants},{'count':len(rows),'products':rows}]);a=inv.Aggregate(self.e,source,'https://example.com/v1',30);a.snapshot();return a
    def find(self,key):return next(r for r in self.e.products() if r['id']==key)
    def test_confirmed_aliases(self):
        aliases=['akko','blossom','bugpw','clouds666','flawless','highend','novix','salty','zoro']
        rows=[self.product(m,str(i+100)) for i,m in enumerate(aliases)]
        self.snapshot(rows=rows,merchants=[{'id':m,'online':True,'last_checked':self.now} for m in aliases])
        c=registry.coverage(self.e.products(),[],{})
        self.assertEqual(c['live_merchants'],9);self.assertTrue(all(app.merchant(m) in registry.REGISTRY for m in aliases))
    def test_price_spec_region(self):
        self.snapshot();p=self.find('akkocloud:166')
        self.assertEqual(p['price_filter'],{'currency':'USD','cycle':'year','amount':49.0})
        self.assertEqual(p['specs'],'2C2G25GB SSD');self.assertIn('2048 GB',p['traffic']);self.assertEqual(p['region'],'US-LAX');self.assertTrue(p['region_inferred']);self.assertEqual(p['route'],'lax-premium')
    def test_invalid_structured_price(self):
        for price in ({'amount':float('nan'),'currency':'USD','cycle':'year'}, {'amount':True,'currency':'USD','cycle':'year'}, {'amount':10,'currency':'USD','cycle':'unknown'}):
            self.assertEqual(app.aggregate_price({'price':price}),'')
    def test_product_timestamp_beats_healthy_merchant(self):
        a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30);a.read_merchants([{'id':'akko','online':True,'last_checked':self.now}],self.now)
        r=self.product();r['last_checked']=self.now-self.e.ttl-10;item,_=a.normalize(r)
        self.assertIsNone(a.observation_time(r,item,self.now))
    def test_shared_exact_nonnumeric_identity(self):
        rows=[self.product(rid='sku-x')];self.snapshot(rows=rows);self.snapshot('kunai',rows=rows)
        matched=[r for r in self.e.products() if r['merchant']=='akkocloud'];self.assertEqual(len(matched),1);self.assertEqual({o['source'] for o in matched[0]['sources']},{'stockping','kunai'})
    def test_shared_identity_different_name_stays_separate(self):
        self.snapshot(rows=[self.product(rid='sku-x')]);self.snapshot('kunai',rows=[self.product(rid='sku-x',name='Another')]);self.assertEqual(len([r for r in self.e.products() if r['merchant']=='akkocloud']),2)
    def test_alias_migration_preserves_subscriptions(self):
        old={'id':'akko:166','merchant':'akko','pid':'166','name':'Example LAX','price':'','kind':'unclassified'}
        with app.db() as c:
            c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(old['id'],json.dumps(old)));c.execute('INSERT INTO source_ids VALUES(?,?,?)',('stockping','akko:akko:166',old['id']));c.execute('INSERT INTO subs VALUES(?,?)',(42,old['id']))
        app.init();self.e=app.ENGINE;self.snapshot();self.assertEqual(self.find(old['id'])['merchant'],'akkocloud');self.assertEqual(len([r for r in self.e.products() if r['merchant']=='akkocloud']),1)
        with app.db() as c:self.assertEqual(c.execute('SELECT product FROM subs').fetchone()[0],old['id'])
    def test_source_delay_label(self):
        r=self.product('neburst','1');self.snapshot(rows=[r],merchants=[{'id':'neburst','online':True,'last_checked':self.now,'source_delay_s':300}]);self.assertEqual(self.find('neburst:1')['upstream_delay_s'],300)
    def test_ovh_real_model_filter_and_stock_string(self):
        codes=['vps-2027-model1','vps-2027-model1.LZ']+['vps-comfort-discount-'+str(i) for i in range(195)]
        models=[{'planCode':code,'datacenters':[{'datacenter':'GRA','code':'eu-west-gra','linuxStatus':'out-of-stock','windowsStatus':'available','remoteStorage':False}]} for code in codes[:2]]
        self.e.client=FakeClient([{'plans':[{'planCode':code} for code in codes]},{'models':models}]);discovery.OVH(self.e).snapshot();rows=[r for r in self.e.products() if r['merchant']=='ovh'];self.assertEqual(len(rows),4);self.assertEqual(sorted(r['status'] for r in rows),['in','in','out','out'])
    def test_direct_price_condition_uses_same_product_fresh_quote(self):
        r=app.normalize(self.product('ppf','63'));now=self.now
        with app.db() as c:
            features.add_rule(c,42,features.parse_rule('merchant=ppflight currency=USD cycle=year max_price=50',app.merchant));self.e.ingest(c,'stockping',r,'ppflight:ppf:63','out',now,now,record_quote=True);self.e.ingest(c,'ppflight',r,'63','out',now,now);self.e.ingest(c,'ppflight',r,'63','in',now+1,now+1)
            self.assertEqual(c.execute('SELECT chat FROM outbox').fetchone()[0],42)
    def test_slow_official_does_not_mask_fast_aggregate(self):
        r=app.normalize(self.product())
        with app.db() as c:
            self.e.ingest(c,'official',r,r['id'],'out',self.now,self.now,ttl=600);self.e.ingest(c,'stockping',r,'akkocloud:akko:166','in',self.now+1,self.now+1)
        self.assertEqual(self.find(r['id'])['status'],'in')
    def test_count_mismatch_fails_closed(self):
        self.e.client=FakeClient([{'merchants':[{'id':'akko','online':True,'last_checked':self.now}]},{'count':2,'products':[self.product()]}])
        with self.assertRaisesRegex(ValueError,'count mismatch'):inv.Aggregate(self.e,'stockping','https://example.com/v1',30).snapshot()
