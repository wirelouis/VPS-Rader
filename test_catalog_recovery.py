import json
import unittest
import app
import features
import subscriptions
import test_round1
import test_app


class CatalogRecovery(unittest.TestCase):
    def fixture(self,cls):
        t=cls()
        self.addCleanup(setattr,app,'ENGINE',app.ENGINE)
        t.setUp()
        self.addCleanup(t.tearDown)
        return t

    def test_migrated_favorite_removable_across_restarts(self):
        t=self.fixture(test_round1.ReviewedIdentity)
        raw=t.row()
        old='ppflight:upstream:'+raw['id']
        p=dict(app.normalize(raw),id=old,pid='')
        with app.db(write=True) as c:
            c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(old,json.dumps(p)))
            c.execute('INSERT INTO source_ids VALUES(?,?,?)',('stockping','ppflight:'+raw['id'],old))
            for chat in (42,43):
                subscriptions.set_favorites(c,chat,[old])
            c.execute("INSERT INTO account_favorites VALUES(42,'ppflight:73')")
        app.init()
        app.init()
        with app.db(write=True) as c:
            self.assertEqual(subscriptions.favorites(c,42),['ppflight:73'])
            subscriptions.set_favorites(c,42,[old],remove=True)
            self.assertEqual(subscriptions.favorites(c,42),[])
            self.assertEqual(subscriptions.favorites(c,43),['ppflight:73'])

    def test_preview_reports_cross_source_price(self):
        t=self.fixture(test_app.TestRadar)
        t.obs('stockping','out')
        with app.db(write=True) as c:
            features.record_quote(c,'dmit:186','kunai','$49/year',t.n)
        p=t.prod()
        rule={'currency':'USD','cycle':'year','max_price':50}
        self.assertTrue(features.match(rule,p))
        self.assertFalse(p['quote_alert_eligible'])
        with app.db() as c:
            preview=subscriptions.preview(c,[p],rule)
            self.assertEqual((preview['count'],preview['price_excluded']),(0,1))

    def test_reference_expiry(self):
        t=self.fixture(test_app.TestRadar)
        r=dict(status='in',source='dmitding',received_at=t.n,upstream_at=None,changed_at=t.n)
        self.assertTrue(t.e.reference_choice([r],t.n+1800)['recent'])
        old=t.e.reference_choice([r],t.n+1801)
        self.assertEqual(old['expires_at'],t.n+1801)
        self.assertFalse(old['recent'])

    def test_summary_and_single_product_match_full(self):
        t=self.fixture(test_app.TestRadar)
        t.obs('stockping','in')
        now=t.n+1
        rows=t.e.products(now)
        self.assertEqual(t.e.products(now,product_id='dmit:186'),[r for r in rows if r['id']=='dmit:186'])
        def coverage(items):
            return app.registry.coverage(items,[],t.e.config)
        self.assertEqual(coverage(rows),coverage(t.e.products(now,summary=True)))

    def test_one_compression_per_snapshot(self):
        from dashboard_cache import DashboardSnapshot
        import gzip,time
        from unittest.mock import patch
        cache=DashboardSnapshot()
        with patch('dashboard_cache.gzip.compress',wraps=gzip.compress) as compress:
            raw=cache.publish({'products':[],'snapshot_at':int(time.time())})
            for _ in range(8):
                self.assertEqual(gzip.decompress(cache.get(True)),raw)
            compress.assert_called_once()

    def test_probe_backoff_survives_restart_but_never_hides_subscriptions(self):
        import inventory
        t=self.fixture(test_app.TestRadar)
        key='hostdare:123'
        with app.db(write=True) as c:
            c.execute('INSERT OR IGNORE INTO products(id,payload) VALUES(?,?)',
                      (key,json.dumps(dict(id=key,merchant='hostdare',name='Promo',pid='123'))))
            for delta in (0,90,180):
                t.e.check_product(c,key,'whmcs','no_explicit_stock_signal',t.n+delta)
        app.init()
        with app.db(write=True) as c:
            self.assertIn(key,inventory.probe_snoozes(c,t.n+181))
            self.assertNotIn(key,inventory.probe_snoozes(c,t.n+480))
            c.execute('INSERT INTO subs VALUES(42,?)',(key,))
            self.assertNotIn(key,inventory.probe_snoozes(c,t.n+181))
            t.e.check_product(c,key,'whmcs','ok',t.n+182)
            self.assertIsNone(c.execute('SELECT 1 FROM probe_retries WHERE product=?',(key,)).fetchone())

    def test_promotion_detail_requires_consistent_identity(self):
        import inventory,discovery,registry
        url='https://app.cloudcone.com/vps/551/create?token=bf-26-stor-vps-4'
        hosts=registry.hosts_for('cloudcone')
        key=discovery.product_link(url,'cloudcone',hosts)[0]
        def stock(text):
            return discovery.detail_state(text,url,'cloudcone',key,hosts)
        self.assertEqual(stock('Only 3 units left in stock'),'in')
        self.assertEqual(stock('This plan is sold out'),'out')
        self.assertEqual(stock('This plan is sold out. Only 3 available in stock'),'unknown')
        self.assertEqual(stock('Only 3 available in stock <a href="/vps/4/create">Other</a>'),'unknown')
        self.assertEqual(stock('Buy now'),'unknown')
        link='https://bill.hostdare.com/store/los-angeles-ssd-kvm/768mbpromo'
        cart='https://bill.hostdare.com/cart.php?a=add&pid=123'
        for pid,expected in [('123','out'),('124','unknown')]:
            self.assertEqual(inventory.whmcs_state('We are currently out of stock on this product',link,pid,registry.hosts_for('hostdare'),cart),expected)

    def test_unbound_lift_archives_remain_separate(self):
        t=self.fixture(test_app.TestRadar)
        rows=t.e.products(merchant='ppflight')
        archived=[r for r in rows if r['id'].split(':')[-1] in ('lift-l3','lift-m3','lift-s3','lift-s3+','lift-xl3')]
        self.assertEqual(len(archived),5)
        self.assertTrue(all(r['kind']=='historical' and not r['stock_verified'] for r in archived))
