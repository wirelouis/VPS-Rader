"""Live contract identity and upgrade regression."""
import json,tempfile,time,unittest
import app,inventory as inv,features
from test_app import FakeClient

class ReviewedIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.previous=app.DB;app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE;self.now=int(time.time())-3
    def tearDown(self):
        self.e.stop.set();app.DB=self.previous;self.tmp.cleanup()
    def row(self,price=None):
        return {'id':'ppf:US.LAX02 LIFT S3','name':'US.LAX02 LIFT S3','merchant':'ppf','status':'sold_out','price':price,'last_checked':self.now}
    def snapshot(self,row):
        self.e.client=FakeClient([{'merchants':[{'id':'ppf','online':True,'last_checked':self.now}]},{'products':[row]}]);a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30);a.snapshot()
    def test_exact_verified_pair_not_archive(self):
        self.assertEqual(app.normalize(self.row())['id'],'ppflight:73')
        for name in ('US.LAX01 LIFT S3','US.LAX02 LIFT S2','US.LAX02 LIFT S3 yearly'):
            r=self.row();r.update(id='ppf:'+name,name=name);self.assertFalse(app.normalize(r)['pid'])
        self.snapshot(self.row({'amount':6,'cycle':'month','currency':'USD'}))
        self.e.client=FakeClient([{'schema':'ppflight.public-stock.v1','updated_at':self.now,'sales_open':True,'data':[{'pid':73,'name':'LIFT S3','region':'US.LAX02','available':False,'state':'sold_out'}]}]);inv.PPFlight(self.e).snapshot()
        with app.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM source_ids WHERE product=?',('ppflight:73',)).fetchone()[0],2)
            self.assertTrue(c.execute('SELECT 1 FROM products WHERE id=?',('ppflight:archive:lift-s3',)).fetchone())
    def test_upgrade_preserves_old_token_subscription_and_history(self):
        raw=self.row();p=app.normalize(raw);old='ppflight:upstream:'+raw['id'];p.update(id=old,pid='')
        with app.db() as c:
            c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(old,json.dumps(p)))
            c.execute('INSERT INTO source_ids VALUES(?,?,?)',('stockping','ppflight:'+raw['id'],old))
            c.execute('INSERT INTO subs VALUES(?,?)',(42,old));c.execute('INSERT INTO events(product,kind,ts,source) VALUES(?,?,?,?)',(old,'restock',self.now,'stockping'));features.record_quote(c,old,'stockping','USD 6 month',self.now)
        app.init();self.e=app.ENGINE
        self.assertEqual(app.resolve(app.token_for(old))['id'],'ppflight:73')
        with app.db() as c:
            self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],'ppflight:73')
            self.assertEqual(c.execute('SELECT product FROM events').fetchone()[0],'ppflight:73')
            self.assertEqual(c.execute('SELECT product FROM price_history').fetchone()[0],'ppflight:73')
            self.assertFalse(c.execute('SELECT 1 FROM products WHERE id=?',(old,)).fetchone())
        app.init();self.e=app.ENGINE
        self.assertEqual(app.resolve(app.token_for(old))['id'],'ppflight:73')
    def test_explicit_mapping_not_overridden_on_upgrade(self):
        raw=self.row();p=app.normalize(raw);old='ppflight:upstream:'+raw['id'];p.update(id=old,pid='')
        with app.db() as c:
            c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(old,json.dumps(p)));c.execute('INSERT INTO source_ids VALUES(?,?,?)',('stockping','ppflight:'+raw['id'],old));self.e.config['bindings']={'stockping:ppflight:'+raw['id']:old};self.e.migrate_ppf_public(c)
            self.assertTrue(c.execute('SELECT 1 FROM products WHERE id=?',(old,)).fetchone())
    def test_explicit_null_quote_withdraws_without_losing_history(self):
        self.snapshot(self.row({'amount':6,'cycle':'month','currency':'USD'}));self.now+=1;self.snapshot(self.row())
        with app.db() as c:
            self.assertFalse(c.execute('SELECT 1 FROM quotes WHERE product=?',('ppflight:73',)).fetchone())
            self.assertTrue(c.execute('SELECT 1 FROM price_history WHERE product=?',('ppflight:73',)).fetchone())
    def test_new_ppflight_public_skus_and_migration(self):
        import catalog_display
        pairs=[
            ('US.LAX01 边角料 S','83'),('US.LAX01 边角料 M','84'),('US.LAX01 边角料 L','85'),
            ('SG.SG01 Global MAX','86'),('SG.SG01 Core S','88'),('SG.SG01 Core S （先行者套餐）','89'),
        ]
        for label,pid in pairs:
            r={'id':'ppf:'+label,'name':label,'merchant':'ppf','status':'sold_out','last_checked':self.now}
            norm=app.normalize(r)
            self.assertEqual(norm['id'],'ppflight:'+pid)
            self.assertEqual(norm['pid'],pid)
            self.assertEqual(catalog_display.decorate({'merchant':'ppflight','pid':pid})['display']['product_url'],'https://www.ppflight.com/?pid='+pid)
        # Wrong region prefix must never map to an existing PID.
        bad={'id':'ppf:US.LAX02 边角料 S','name':'US.LAX02 边角料 S','merchant':'ppf','status':'sold_out','last_checked':self.now}
        self.assertFalse(app.normalize(bad)['pid'])
        bad2={'id':'ppf:US.LAX01 LIFT S3','name':'US.LAX01 LIFT S3','merchant':'ppf','status':'sold_out','last_checked':self.now}
        self.assertFalse(app.normalize(bad2)['pid'])
        # Existing upstream row migrates cleanly without touching LAX archive global-max.
        raw={'id':'ppf:SG.SG01 Global MAX','name':'SG.SG01 Global MAX','merchant':'ppf','status':'sold_out','last_checked':self.now}
        p=app.normalize(raw);old='ppflight:upstream:'+raw['id'];p.update(id=old,pid='')
        with app.db() as c:
            c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(old,json.dumps(p)))
            c.execute('INSERT INTO source_ids VALUES(?,?,?)',('stockping','ppflight:'+raw['id'],old))
            c.execute('INSERT INTO subs VALUES(?,?)',(42,old))
        app.init();self.e=app.ENGINE
        with app.db() as c:
            self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],'ppflight:86')
            self.assertTrue(c.execute('SELECT 1 FROM products WHERE id=?',('ppflight:archive:global-max',)).fetchone())

if __name__=='__main__':unittest.main()
