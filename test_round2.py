import importlib.util, json, pathlib, sqlite3, tempfile, time, unittest
from unittest.mock import patch
import app, discovery, features, registry
from inventory import FetchError

class RoundTwo(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.DB;app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE;self.now=int(time.time())-4
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;self.tmp.cleanup()
    def test_detail_whmcs_requires_exact_pid(self):
        u='https://billing.spartanhost.net/cart.php?a=add&pid=99';h=registry.hosts_for('spartanhost')
        self.assertEqual(discovery.detail_state('<p>This product is out of stock</p>',u,'spartanhost','spartanhost:99',h),'out')
        self.assertEqual(discovery.detail_state('<p>This product is out of stock</p>',u,'spartanhost','spartanhost:98',h),'unknown')
    def test_spartanhost_category_stock_preserves_existing_product_identity(self):
        category='https://billing.spartanhost.net/store/cmin2-premium-kvm-vps-seattle'
        path='/store/cmin2-premium-kvm-vps-seattle/4096mb-seakvm-cmin2'
        with patch.object(discovery,'AGGREGATE_STOCK_ONLY',discovery.AGGREGATE_STOCK_ONLY-{'spartanhost'}):
            adapter=discovery.OfficialStore(self.e,'spartanhost');adapter.gap=0
            self.assertIn(category,adapter.entry['pages'])
            previous=f'<a href="{category}/4096mb-seakvm-cmin2">Order Now</a>'
            [(old,state)],_=discovery.parse_catalog(previous,'https://spartanhost.org/vps','spartanhost',adapter.hosts)
            self.assertEqual(state,'unknown')
            with app.db() as c:self.e.ingest(c,'catalog',old,old['id'],state,None,self.now)
            html=f'''<div id="product426" class="product clearfix">
                <header><span id="product426-name">4096MB SEAKVM</span><span class="qty">0 Available</span></header>
                <a href="{path}">Order Now</a></div>
                <div id="product427" class="product clearfix">
                <header><span id="product427-name">6144MB SEAKVM</span><span class="qty">3 Available</span></header>
                <a href="/store/cmin2-premium-kvm-vps-seattle/6144mb-seakvm-cmin2">Order Now</a></div>'''
            with patch.object(self.e,'merchant_get',side_effect=lambda merchant,url,*args,**kw:
                    (200,{},(html if url==category else previous).encode(),url)):
                self.assertIn('2 条明确库存观测',adapter.snapshot())
        rows={row['id']:row for row in self.e.products() if row['merchant']=='spartanhost'}
        self.assertEqual(rows[old['id']]['status'],'out')
        self.assertEqual(rows[old['id']]['name'],'4096MB SEAKVM')
        self.assertTrue(any(row['status']=='in' and row['url'].endswith('6144mb-seakvm-cmin2') for row in rows.values()))
        storage='https://billing.spartanhost.net/store/storage-kvm-vps-dallas'
        self.assertEqual(discovery.product_link(storage+'/1000gb-kvm','spartanhost',adapter.hosts)[:2],('spartanhost:88','88'))
        self.assertNotEqual(discovery.product_link(storage+'/1000gb-kvm-ssd','spartanhost',adapter.hosts)[0],'spartanhost:88')
    def test_detail_error_isolated(self):
        urls=['https://app.cloudcone.com/vps/551/create','https://app.cloudcone.com/vps/552/create']
        for u in urls:
            key=discovery.product_link(u,'cloudcone',registry.hosts_for('cloudcone'))[0]
            with app.db() as c:self.e.ingest(c,'catalog',{'id':key,'merchant':'cloudcone','name':key,'url':u},key,'unknown',None,self.now)
        adapter=discovery.ProductDetails(self.e,'cloudcone');adapter.gap=0
        # Limit fixture to these two products.
        rows=[r for r in self.e.products() if r.get('url') in urls]
        with patch.object(discovery,'AGGREGATE_STOCK_ONLY',discovery.AGGREGATE_STOCK_ONLY-{'cloudcone'}),patch.object(self.e,'products',return_value=rows),patch.object(self.e,'merchant_get',side_effect=[FetchError('HTTP 403'),(200,{},b'<p>Only 4 available in stock</p>',rows[1]['url'])]):
            self.assertIn('1/2',adapter.snapshot())
    def test_alert_does_not_show_other_aggregate_quote(self):
        p=app.normalize({'id':'dmit:186','merchant':'dmit','name':'MALIBU'})
        with app.db() as c:
            features.record_quote(c,p['id'],'kunai','USD 49/year',self.now)
            self.assertIsNone(features.alert_quote(c,p['id'],self.now,'stockping'))
            self.assertNotIn('报价：USD 49/year',self.e.alert_message(c,p,self.now,'stockping'))
    def test_delivery_refreshes_quote(self):
        p=app.normalize({'id':'dmit:186','merchant':'dmit','name':'MALIBU','price':'USD 49/year'})
        app.add_sub(42,p['id'])
        with app.db() as c:
            self.e.ingest(c,'stockping',p,p['id'],'out',self.now,self.now,record_quote=True)
            self.e.ingest(c,'stockping',p,p['id'],'in',self.now+1,self.now+1,record_quote=True)
            features.record_quote(c,p['id'],'stockping','USD 55/year',self.now+2)
        with patch.object(app,'send') as send:
            app.outbox_once();send.assert_called_once();self.assertIn('USD 55/year',send.call_args.args[1])
    def test_backup_preserves_wal_and_never_overwrites(self):
        spec=importlib.util.spec_from_file_location('backup',pathlib.Path(__file__).parent/'tools/backup-db.py');mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
        c=sqlite3.connect(app.DB);c.execute('INSERT INTO subs VALUES(?,?)',(123,'dmit:186'));c.commit()
        try:
            dst=pathlib.Path(self.tmp.name)/'backup.db';mod.backup(app.DB,dst)
            with sqlite3.connect(dst) as saved:self.assertEqual(saved.execute('SELECT chat FROM subs').fetchone()[0],123)
            self.assertEqual(dst.stat().st_mode&0o777,0o600)
            with self.assertRaises(FileExistsError):mod.backup(app.DB,dst)
        finally:c.close()
