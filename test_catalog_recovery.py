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
