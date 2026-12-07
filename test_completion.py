"""Regression fixtures for the public contracts observed on 2026-12-07."""
import json, tempfile, time, unittest
from unittest.mock import patch
import app, akile, discovery, registry


def store(plans):
    return {'status_code':0,'data':{'areas':[{'id':14,'area_name':'Macau','nodes':[{'id':7,'group_name':'Standard','plans':plans}]}]}}


def plan(id=1,stock=3,pre=False):
    return {'id':id,'plan_name':'Example','stock':stock,'is_pre_sale':pre,'cpu':1,'price_datas':[{'cycle':1,'price':999}]}


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.old=app.DB;app.DB=self.temp.name+'/test.db';app.init();self.e=app.ENGINE
    def tearDown(self):self.e.stop.set();app.DB=self.old;self.temp.cleanup()
    def test_akile_quantity_preorder_and_price(self):
        rows=akile.parse_store(store([plan(1,3),plan(2,0),plan(3,1,True),plan(4,-1),plan(5,True),plan(6,'3'),plan(7,2,None)]))
        self.assertEqual([r[2] for r in rows],['in','out','unknown','unknown','unknown','unknown','unknown']);self.assertEqual(len({r[0]['id'] for r in rows}),7)
        self.assertTrue(all(r[0]['price']=='CNY 9.99 month' and not r[0]['pid'] for r in rows))
    def test_akile_null_groups_and_public_price_units(self):
        raw=store([dict(plan(),memory=1024,disk=10,bandwidth=1000,flow=2500,price_datas=[{'cycle':1,'price':2499},{'cycle':12,'price':24990}])]);nodes=raw['data']['areas'][0]['nodes'];nodes.append({'id':8,'group_name':'Empty','plans':None})
        rows=akile.parse_store(raw);self.assertEqual(len(rows),1);self.assertEqual(rows[0][0]['price'],'CNY 24.99 month');self.assertIn('1024 MB RAM',rows[0][0]['specs']);self.assertEqual(rows[0][0]['traffic'],'2500 GB/month');self.assertEqual(rows[0][0]['route'],'')
        self.assertEqual(akile.quote({'price_datas':[{'cycle':12,'price':24990}]}),'CNY 249.90 year')
        self.assertEqual(akile.quote({'price_datas':[{'cycle':99,'price':5},{'cycle':True,'price':2}]}),'')
        self.assertEqual(akile.quote({'price_datas':[{'cycle':1,'price':999},{'cycle':1,'price':1000}]}),'')
        del nodes[1]['plans']
        with self.assertRaises(ValueError):akile.parse_store(raw)
    def test_akile_invalid_duplicate(self):
        for raw in (store([plan(),plan()]),{'status_code':1,'data':{'areas':[]}},store([plan(True)]),store([])):
            with self.subTest(raw=raw),self.assertRaises(ValueError):akile.parse_store(raw)
    def test_akile_observation_and_disappearance(self):
        a=akile.Akile(self.e);now=int(time.time())
        def snapshot(plans,when):
            with patch('akile.time.time',return_value=when),patch.object(self.e,'merchant_get',return_value=(200,{},json.dumps(store(plans)).encode(),akile.API)):
                a.snapshot()
        snapshot([plan(1,0),plan(2,2)],now)
        keys={p[0]['id'] for p in akile.parse_store(store([plan(1),plan(2)]))}
        rows={p['id']:p for p in self.e.products(now) if p['id'] in keys};self.assertEqual(sorted(r['status'] for r in rows.values()),['in','out'])
        first=akile.parse_store(store([plan(1)]))[0][0]['id'];app.add_sub(123,first)
        snapshot([plan(1,4)],now+1)
        rows={p['id']:p for p in self.e.products(now+1) if p['id'] in keys}
        self.assertEqual(rows[first]['status'],'in');self.assertEqual(sorted(r['status'] for r in rows.values()),['in','unknown'])
        with app.db() as c:self.assertEqual(c.execute('SELECT count(*) FROM outbox').fetchone()[0],1);self.assertEqual(c.execute('SELECT count(*) FROM quotes').fetchone()[0],1)
    def test_whmcs_standard_product_id_name_and_qty(self):
        html='''<div class="product"><header><span id="product1-name">JSSD0</span><span class="qty">0 Available</span></header><div><ul><li>1 vCPU Core</li></ul></div><footer><a id="product1-order-button" href="/cart.php?a=add&amp;pid=129">Order Now</a></footer></div><div class="product"><header><span id="product2-name">JSSD1</span><span class="qty">3 Available</span><span style="display: none">Sold Out</span></header><footer><a href="/cart.php?a=add&amp;pid=130">Order Now</a></footer></div><div class="product"><header><span id="product3-name">DEDICATED - Server</span><span class="qty">3 Available</span></header><a href="/cart.php?a=add&amp;pid=131">Order Now</a></div>'''
        rows,_=discovery.parse_catalog(html,'https://bill.hostdare.com/store/example','hostdare',registry.hosts_for('hostdare'))
        self.assertEqual([(r['pid'],r['name'],s) for r,s in rows],[('129','JSSD0','out'),('130','JSSD1','in')])
    def test_whmcs_preserves_rp_query(self):
        url='https://bill.hostdare.com/index.php?rp=%2Fstore%2Fpremium-japan-kvm-vps'
        self.assertEqual(discovery.category_url(url,'Japan VPS',registry.hosts_for('hostdare')),url)
