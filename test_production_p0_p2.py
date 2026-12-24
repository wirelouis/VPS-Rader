"""Production CSV regressions: offline fixtures, not merchant live proof."""
import tempfile,time,unittest
from unittest.mock import patch
import app,inventory as inv,discovery,catalog_quality,features,registry

class ProductionP0P2(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.DB
        app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE;self.now=int(time.time())-3
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;self.tmp.cleanup()
    def item(self):
        return {'id':'dmit:98001','merchant':'dmit','pid':'98001','name':'LAX CN2 GIA','region':'洛杉矶','route':'p15','kind':'unclassified','url':'https://www.dmit.io/cart.php?a=add&pid=98001'}
    def get(self,key):
        return next(p for p in self.e.products(self.now+2) if p['id']==key)
    def test_unknown_not_stale_and_old_replay_guard(self):
        p=self.item()
        with app.db() as c:self.e.ingest(c,'stockping',p,p['id'],'unknown',None,self.now)
        self.assertEqual(self.get(p['id'])['inventory_state'],'check_failed')
        with app.db() as c:self.e.ingest(c,'stockping',p,p['id'],'out',self.now,self.now)
        self.assertEqual(self.get(p['id'])['inventory_state'],'fresh')
        self.assertEqual(next(x for x in self.e.products(self.now+self.e.ttl+1) if x['id']==p['id'])['inventory_state'],'stale')
    def test_catalogue_and_pollution(self):
        p=self.item();p.update(id='dmit:98002',pid='98002')
        with app.db() as c:self.e.ingest(c,'catalog',p,p['id'],'unknown',None,self.now)
        self.assertEqual(self.get(p['id'])['inventory_state'],'unverified')
        bad={'id':'buyvm:1444','merchant':'buyvm','pid':'1444','name':'Free Software. Powerful software to make your life easier. For Free.'}
        with app.db() as c:self.assertFalse(self.e.ingest(c,'official',bad,bad['id'],'in',self.now,self.now))
        self.assertFalse(any(x['id']==bad['id'] for x in self.e.products()))
    def test_region_route_and_special(self):
        p=catalog_quality.normalize(self.item())
        self.assertEqual(p['region'],'US-LAX');self.assertEqual(p['region_raw'],'洛杉矶')
        self.assertEqual(p['route'],'CN2 GIA');self.assertEqual(p['route_raw'],'p15')
        self.assertTrue(features.match({'region':['洛杉矶']},p))
        self.assertFalse(features.match({'route':['p15']},p))
        x=catalog_quality.normalize({'name':'Budget KVM','route':'budget-kvm-sale','url':'https://greencloudvps.com/billing/store/budget-kvm-sale/example'})
        self.assertEqual(x['route'],'');self.assertEqual(x['category'],'budget-kvm-sale')
        p=catalog_quality.normalize({'id':'sample:1','merchant':'sample','name':'Black Friday VPS','kind':'unclassified','url':'https://example.com/'})
        self.assertEqual(p['kind'],'unclassified')
        self.assertTrue(catalog_quality.is_special(p))
        self.assertEqual(p['promotion_evidence']['basis'],'product_title')
    def test_exact_slug_identity_not_name_or_archive(self):
        m='greencloud';url='https://greencloudvps.com/billing/store/budget-kvm-sale/example'
        hosts=registry.hosts_for(m);key,_,_=discovery.product_link(url,m,hosts)
        p=dict(id=m+':98003',merchant=m,pid='98003',name='Example',url=url,kind='regular')
        official=dict(p,id=key,pid='')
        with app.db() as c:
            self.e.ingest(c,'stockping',p,p['id'],'unknown',None,self.now)
            self.e.ingest(c,'official',official,key,'out',self.now,self.now)
        self.assertEqual(self.get(p['id'])['status'],'out')
        self.assertFalse(any(x['id']==key for x in self.e.products()))
        self.assertEqual(discovery.detail_state('<p>This product is sold out</p>',url,m,key,hosts),'out')
        self.assertEqual(discovery.detail_state('<p>Buy now</p>',url,m,key,hosts),'unknown')
        rp='https://portal.saltyfish.io/index.php?rp=%2Fstore%2Ffra-premium%2Ffrap1mini'
        self.assertIsNotNone(discovery.product_link(rp,'saltyfish',registry.hosts_for('saltyfish')))
    def test_delivery_latency_measured_only_on_success(self):
        p=self.item()
        app.add_sub(42,p['id'])
        with app.db() as c:
            self.e.ingest(c,'stockping',p,p['id'],'out',self.now,self.now)
            self.e.ingest(c,'stockping',p,p['id'],'in',self.now+1,self.now+1)
        self.assertEqual(app.delivery_status()['latency']['queue_to_delivery']['samples'],0)
        with patch.object(app,'chat_allowed',return_value=True),patch.object(app,'send'):
            app.outbox_once()
        self.assertEqual(app.delivery_status()['latency']['queue_to_delivery']['samples'],1)
        self.assertGreaterEqual(app.delivery_status()['latency']['queue_to_delivery']['p95_ms'],0)
    def test_whmcs_bounded_rotation(self):
        for pid in ('98011','98012','98013'):
            p=dict(self.item(),merchant='buyvm',id='buyvm:'+pid,pid=pid,url='https://my.frantech.ca/cart.php?a=add&pid='+pid)
            with app.db() as c:self.e.ingest(c,'catalog',p,p['id'],'unknown',None,self.now)
        self.e.config['whmcs_merchants']=['buyvm']
        self.e.config['disabled_merchants']=[]
        adapter=inv.WHMCS(self.e)
        calls=[]
        def request(m,url,*args,**kwargs):
            calls.append(url)
            return 200,{},b'<p>This product is out of stock.</p>',url
        with patch.dict('os.environ',{'WHMCS_MAX_PER_MERCHANT':'1'}),patch.object(inv,'AGGREGATE_STOCK_ONLY',inv.AGGREGATE_STOCK_ONLY-{'buyvm'}),patch.object(self.e,'merchant_get',side_effect=request):
            adapter.snapshot();adapter.next_due.clear();adapter.snapshot()
        self.assertEqual(len(calls),2);self.assertNotEqual(calls[0],calls[1])

if __name__=='__main__':unittest.main()
