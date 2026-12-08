"""Historical promotion recovery, with no external requests."""
import json
import tempfile
import time
import unittest
from unittest.mock import patch
import app
import catalog_quality as cq
import inventory as inv
import radar_contract as contract
from gap_review import reconcile_dormant_archives, dormant_identity_keys
from test_app import FakeClient

class DormantPromotionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old=app.DB
        app.DB=self.tmp.name+'/radar.db'
        app.init()
        self.e=app.ENGINE
        self.now=int(time.time())-2
    def tearDown(self):
        self.e.stop.set()
        app.DB=self.old
        self.tmp.cleanup()
    def fixture(self,key,pid='',url=None,name='Black Friday Fixture',price='',region='US'):
        return cq.normalize(dict(id=key,merchant='hostdare',kind='historical',name=name,pid=pid,region=region,
            price=price,url=url or '',source='https://hostdare.com/blackfriday.html',
            promotion_offer={'published_price':'USD 19/year'}))
    def seed(self,c,p,chat=42):
        self.assertTrue(cq.is_special(p))
        c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(p['id'],json.dumps(p)))
        c.execute('INSERT INTO subs VALUES(?,?)',(chat,p['id']))
        c.execute('INSERT INTO account_favorites VALUES(?,?)',(chat,p['id']))
    def ingest(self,c,p,state,dt=0,source='stockping',notify=True,observed=None):
        t=self.now+dt
        return self.e.ingest(c,source,p,p['id'],state,t if observed is None else observed,t,notify=notify)
    def events(self,c):
        return [r[0] for r in c.execute('SELECT kind FROM events ORDER BY id')]
    def test_first_exact_positive_not_restock(self):
        key='saltyfish:114'
        app.add_sub(42,key)
        p=dict(id=key,merchant='saltyfish',pid='114',name='SJC.E1.NANO',region='US')
        with app.db(write=True) as c:
            self.assertTrue(self.ingest(c,p,'in'))
            self.ingest(c,p,'in',1)
            self.ingest(c,p,'in',1,source='kunai')
            self.assertEqual(self.events(c),['monitor_resumed'])
            rows=c.execute('SELECT chat,message FROM outbox').fetchall()
            self.assertEqual([r['chat'] for r in rows],[42])
            self.assertIn('恢复监控 · 当前有货',rows[0]['message'])
            self.assertNotIn('库存变化发现',rows[0]['message'])
        app.init()
        self.e=app.ENGINE
        with app.db(write=True) as c:
            self.ingest(c,p,'in',2)
            self.assertEqual(self.events(c),['monitor_resumed'])
    def test_first_negative_then_real_restock(self):
        key='saltyfish:114'
        app.add_sub(42,key)
        p=dict(id=key,merchant='saltyfish',pid='114',name='SJC.E1.NANO')
        with app.db(write=True) as c:
            self.ingest(c,p,'out')
            self.assertEqual(self.events(c),[])
            self.ingest(c,p,'in',1)
            self.assertEqual(self.events(c),['restock'])
    def test_no_replay_or_broad_rule_alert(self):
        with app.db(write=True) as c:
            p=self.fixture('hostdare:999980','999980')
            self.seed(c,p)
            self.ingest(c,p,'in',observed=self.now-86400)
            self.ingest(c,p,'unknown',1)
            self.assertEqual(self.events(c),[])
            self.ingest(c,p,'in',2,notify=False)
            self.ingest(c,p,'in',3)
            self.assertEqual(self.events(c),[])
            p2=self.fixture('hostdare:999981','999981')
            c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(p2['id'],json.dumps(p2)))
            import features
            features.add_rule(c,43,{'merchant':['hostdare']})
            self.ingest(c,p2,'in',4)
            self.assertEqual(self.events(c),[])
    def test_generic_exact_url_merge_preserves_subscription(self):
        url='https://bill.hostdare.com/cart.php?a=add&pid=999982'
        old=self.fixture('hostdare:archive:fixture',url=url)
        live=dict(id='hostdare:upstream:opaque',merchant='hostdare',name=old['name'],kind='unclassified',region='US',pid='',url=url)
        with app.db(write=True) as c:
            self.seed(c,old)
            self.ingest(c,live,'in')
            good=[({},live,live['id'])]
            self.assertEqual(reconcile_dormant_archives(self.e,c,'stockping',good,{live['id']},self.now),1)
            self.assertEqual(reconcile_dormant_archives(self.e,c,'stockping',good,{live['id']},self.now),0)
            self.assertEqual(contract.resolve_alias(c,old['id']),live['id'])
            self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],live['id'])
            self.assertEqual(c.execute('SELECT product FROM account_favorites WHERE chat=42').fetchone()[0],live['id'])
            self.assertEqual(self.events(c),['monitor_resumed'])
            self.assertEqual(c.execute('SELECT count(*) FROM outbox').fetchone()[0],1)
            saved=json.loads(c.execute('SELECT payload FROM products WHERE id=?',(live['id'],)).fetchone()[0])
            self.assertTrue(cq.is_special(saved))
            self.assertFalse(saved.get('price'))
            self.assertEqual(saved['promotion_offer']['published_price'],'USD 19/year')
    def test_same_name_or_variant_or_ambiguous_not_merged(self):
        url='https://bill.hostdare.com/cart.php?a=add&pid=999983&billingcycle=annually'
        old=self.fixture('hostdare:archive:variant',url=url)
        live=dict(id='hostdare:upstream:other',merchant='hostdare',name=old['name'],kind='unclassified',region='US',pid='',url=url.replace('annually','monthly'))
        with app.db(write=True) as c:
            self.seed(c,old)
            self.ingest(c,live,'in')
            self.assertEqual(reconcile_dormant_archives(self.e,c,'stockping',[({},live,live['id'])],{live['id']},self.now),0)
            identical=dict(live,url=url)
            self.assertEqual(reconcile_dormant_archives(self.e,c,'stockping',[({},identical,live['id']),({},identical,'other-upstream')],{live['id']},self.now),0)
            self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],old['id'])
            self.assertEqual(self.events(c),[])
    def test_aggregate_new_sku_triggers_existing_snapshot_recovery(self):
        url='https://bill.hostdare.com/cart.php?a=add&pid=999984'
        old=self.fixture('hostdare:archive:new',url=url)
        with app.db(write=True) as c:self.seed(c,old)
        ts=int(time.time())
        self.e.client=FakeClient([{'merchants':[{'id':'hostdare','online':True,'last_success':ts}]},
            {'products':[{'id':'new-opaque','merchant':'hostdare','name':old['name'],'url':url,'region':'US','in_stock':True}]}])
        a=inv.Aggregate(self.e,'stockping','https://example.com/v1',30)
        a._last_gap_reconcile=time.monotonic()
        a.snapshot()
        self.assertEqual(len(self.e.client.calls),2)
        with app.db() as c:
            target=contract.resolve_alias(c,old['id'])
            self.assertNotEqual(target,old['id'])
            self.assertEqual(self.events(c),['monitor_resumed'])
            self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],target)
