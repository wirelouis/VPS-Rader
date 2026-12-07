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
    def test_detail_error_isolated(self):
        urls=['https://app.cloudcone.com/vps/551/create','https://app.cloudcone.com/vps/552/create']
        for u in urls:
            key=discovery.product_link(u,'cloudcone',registry.hosts_for('cloudcone'))[0]
            with app.db() as c:self.e.ingest(c,'catalog',{'id':key,'merchant':'cloudcone','name':key,'url':u},key,'unknown',None,self.now)
        adapter=discovery.ProductDetails(self.e,'cloudcone');adapter.gap=0
        # Limit fixture to these two products.
        rows=[r for r in self.e.products() if r.get('url') in urls]
        with patch.object(self.e,'products',return_value=rows),patch.object(self.e,'merchant_get',side_effect=[FetchError('HTTP 403'),(200,{},b'<p>Only 4 available in stock</p>',rows[1]['url'])]):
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
