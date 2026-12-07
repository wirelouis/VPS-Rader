"""Offline fixtures, not captured live merchant responses."""
import unittest,tempfile,time,json,threading,urllib.request,os
from unittest.mock import patch
import app,features,registry,discovery,inventory as inv
from test_app import FakeClient

class Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.old=app.DB;app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE;self.now=int(time.time())-4
 def tearDown(self):self.e.stop.set();app.DB=self.old;self.tmp.cleanup()
 def count(self,table):
  with app.db() as c:return c.execute('SELECT count(*) FROM '+table).fetchone()[0]
 def row(self):return app.normalize({'id':'dmit:186','merchant':'dmit','name':'MALIBU','pid':'186','price_text':'USD 49/year'})
 def observe(self,source,st,dt=0,quote=True):
  with app.db() as c:self.e.ingest(c,source,self.row(),'dmit:186',st,self.now+dt,self.now+dt,record_quote=quote)
 def add_rule(self,text,chat=1):
  with app.db() as c:return features.add_rule(c,chat,features.parse_rule(text,app.merchant))
 def test_registry(self):
  self.assertEqual(len(registry.REGISTRY),50);self.assertNotIn('hostmaid',registry.REGISTRY);self.assertEqual(sum(r['aggregate'] for r in registry.REGISTRY.values()),39)
  x=registry.coverage(self.e.products(),[],{});self.assertEqual(x['catalogued_merchants'],12);self.assertEqual(x['live_merchants'],0);self.assertEqual(len(x['merchants']),50)
 def test_coverage_after_observation(self):
  p=app.normalize({'id':'buyvm:99999','merchant':'buyvm','name':'Fixture VPS','pid':'99999'})
  with app.db() as c:self.e.ingest(c,'official',p,p['id'],'in',self.now,self.now)
  x=registry.coverage(self.e.products(),[],{});self.assertEqual(x['direct_live_merchants'],1);self.assertEqual(x['live_merchants'],1)
 def test_public_product_card(self):
  html='<div><h3>Plan 1</h3><span>3 Available</span><span>$49/year</span><a href="/cart.php?a=add&amp;pid=8">Order Now</a></div><div><h3>Plan 2</h3><span>Sold Out</span><a href="/cart.php?a=add&amp;pid=9">Order Now</a></div><div><h3>Plan 3</h3><a href="/cart.php?a=add&amp;pid=10">Buy Now</a></div>'
  rows,_=discovery.parse_catalog(html,'https://www.dmit.io/store/specials','dmit',registry.hosts_for('dmit'));self.assertEqual({p['pid']:s for p,s in rows},{'8':'in','9':'out','10':'in'})
 def test_conflicting_signals(self):
  h='<div><h3>Plan 1</h3><span>3 Available</span><span>Sold Out</span><a href="/cart.php?a=add&amp;pid=8">Order Now</a></div>'
  self.assertEqual(discovery.parse_catalog(h,'https://www.dmit.io/','dmit',registry.hosts_for('dmit'))[0][0][1],'out')
 def test_catalog_no_stock_by_default(self):
  h='<div><h3>Plan 1</h3><span>3 Available</span><a href="/cart.php?a=add&amp;pid=8">Order Now</a></div>'
  self.assertEqual(discovery.parse_catalog(h,'https://www.dmit.io/','dmit',registry.hosts_for('dmit'),False)[0][0][1],'unknown')
 def test_category_and_url(self):
  hosts=registry.hosts_for('dmit');self.assertFalse(discovery.category_url('https://www.dmit.io/store/dedicated','Dedicated VPS',hosts));self.assertFalse(discovery.allowed_url('https://www.dmit.io.evil.example/',hosts));self.assertFalse(discovery.allowed_url('https://www.dmit.io:8080/',hosts));self.assertTrue(discovery.category_url('https://www.dmit.io/store/specials','VPS Specials',hosts));self.assertIsNone(discovery.product_link('https://www.dmit.io/cart.php?a=confproduct&i=0','dmit',hosts))
 def test_cache_age(self):self.assertIsNone(discovery.direct_time({'Age':'900'},self.now,600));self.assertEqual(discovery.direct_time({'Age':'12'},self.now,600),self.now-12)
 def test_cloudcone_detail(self):
  u='https://app.cloudcone.com/vps/3/create?token=vps-3';hosts=registry.hosts_for('cloudcone');key=discovery.product_link(u,'cloudcone',hosts)[0]
  self.assertEqual(discovery.detail_state('<p>Only 4 available in stock</p>',u,'cloudcone',key,hosts),'in');self.assertEqual(discovery.detail_state('<p>This plan is out of stock</p>',u,'cloudcone',key,hosts),'out');self.assertEqual(discovery.detail_state('<p>Buy Now</p>',u,'cloudcone',key,hosts),'unknown');self.assertEqual(discovery.detail_state('<p>Only 4 available in stock</p>',u,'cloudcone','different',hosts),'unknown')
 def test_ovh_variants(self):
  self.e.client=FakeClient([{'plans':[{'planCode':'vps-2025-model1','invoiceName':'Example'}]},{'models':[{'planCode':'vps-2025-model1','datacenters':[{'code':'gra','datacenter':'gra','linuxStatus':'available','windowsStatus':'unknown','remoteStorage':False},{'code':'rbx','datacenter':'rbx','linuxStatus':'unavailable','windowsStatus':'available','remoteStorage':False}]}]}]);discovery.OVH(self.e).snapshot();rows=[r for r in self.e.products() if r['merchant']=='ovh'];self.assertEqual(len(rows),4);self.assertEqual(sorted(r['status'] for r in rows),['in','in','out','out']);self.assertEqual(self.count('events'),0)
 def test_custom_json(self):
  cfg=dict(id='demo',merchant='akile',url='https://akile.io/public-demo',id_field='id',name_field='name',state_field='stock',timestamp_field='meta.ts',rows_path='items',states={'yes':'in','no':'out'})
  class Client:
   def get(self,url,*args,**kwargs):return 200,{},json.dumps({'items':[{'id':'a','name':'Example','stock':'yes','meta':{'ts':int(time.time())}}]}).encode(),url
  self.e.client=Client();discovery.CustomJSON(self.e,cfg).snapshot();self.assertTrue(any(r['merchant']=='akile' and r['status']=='in' for r in self.e.products()))
 def test_price_parsing(self):
  self.assertEqual(features.price_fields('USD 49/year'),{'currency':'USD','amount':49.0,'cycle':'year'});self.assertFalse(features.price_fields('$49'));self.assertFalse(features.price_fields('$49/year + setup'));self.assertFalse(features.price_fields('USD 49/month CNY'))
 def test_price_history(self):
  self.observe('stockping','out');self.observe('stockping','out',1);self.assertEqual(self.count('price_history'),1)
  with app.db() as c:features.record_quote(c,'dmit:186','stockping','USD 45/year',self.now+2)
  self.assertEqual(self.count('price_history'),2)
 def test_rule_validation(self):
  for s in ('max_price=50','merchant=missing','keyword=a keyword=b','currency=USD cycle=year max_price=NaN'):
   with self.assertRaises(ValueError):features.parse_rule(s,app.merchant)
  r=features.parse_rule('merchant=dmit keyword=MALIBU|CORONA currency=USD cycle=year max_price=50');self.assertTrue(features.match(r,dict(self.row(),price_filter=features.price_fields('USD 49/year'))));self.assertFalse(features.match(r,dict(self.row(),price_filter=features.price_fields('USD 49/month'))))
 def test_combined_subscription_no_duplicate(self):
  app.add_sub(1,'dmit:186');self.add_rule('merchant=dmit keyword=MALIBU|CORONA');self.add_rule('currency=USD cycle=year max_price=50',2);self.observe('stockping','out');self.observe('stockping','in',1);self.assertEqual(self.count('outbox'),2)
 def test_rule_no_reference_or_other_source_quote(self):
  self.add_rule('currency=USD cycle=year max_price=50');self.observe('catalog','unknown');self.observe('stockping','out',1,False);self.observe('stockping','in',2,False);self.assertEqual(self.count('outbox'),0)
 def test_delivery_cancel_unwatch(self):
  self.add_rule('merchant=dmit keyword=MALIBU');self.observe('stockping','out');self.observe('stockping','in',1)
  with app.db() as c:c.execute('DELETE FROM rules')
  with patch.object(app,'send') as send:app.outbox_once();send.assert_not_called()
  self.assertEqual(app.delivery_status()['counts'].get('cancelled'),1)
 def test_delivery_rate_limit(self):
  self.add_rule('merchant=dmit');self.observe('stockping','out');self.observe('stockping','in',1)
  with patch.object(app,'send',side_effect=app.TelegramError(429,60)):app.outbox_once()
  self.assertEqual(app.delivery_status()['counts'].get('pending'),1)
  with app.db() as c:self.assertGreaterEqual(c.execute('SELECT next_try FROM outbox').fetchone()[0],int(time.time())+58)
 def test_delivery_success(self):
  self.add_rule('merchant=dmit');self.observe('stockping','out');self.observe('stockping','in',1)
  with patch.object(app,'send') as send:app.outbox_once();send.assert_called_once()
  self.assertEqual(app.delivery_status()['counts'].get('delivered'),1)
 def test_upgrade_idempotent(self):
  app.add_sub(11,'dmit:186');self.add_rule('merchant=dmit',11);app.init();self.assertEqual(self.count('subs'),1);self.assertEqual(self.count('rules'),1);self.assertEqual(self.count('products'),126)
 def test_http_new_apis(self):
  server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
  try:
   base='http://127.0.0.1:'+str(server.server_port);self.assertEqual(json.load(urllib.request.urlopen(base+'/api/merchants'))['target_merchants'],50);self.assertEqual(json.load(urllib.request.urlopen(base+'/api/history?id=dmit%3A186')),{'stock':[],'prices':[],'sales_lifecycle':[]});self.assertIn('delivery',json.load(urllib.request.urlopen(base+'/api/status')))
  finally:server.shutdown();server.server_close();t.join()
