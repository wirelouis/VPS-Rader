import tempfile,time,unittest,os
from unittest.mock import patch
import app,registry,supplement

class SupplementalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.previous=app.DB
        app.DB=self.tmp.name+'/test.db';app.init();self.e=app.ENGINE;self.now=int(time.time());self.key='plan:opaque  key'
        self.cat={'version':1,'products':[{'key':self.key,'provider':'VMRack','model':'L3 sample','price':'USD 49/year','url':'https://vmrack.net/'}]}
        self.snap={'version':1,'snapshotAt':self.now*1000,'publishedAt':self.now*1000,'products':{self.key:{'stock':'out','observedAt':(self.now-20)*1000,'archived':False}}}
    def tearDown(self):
        self.e.stop.set();app.DB=self.previous;self.tmp.cleanup()
    def parse(self):return supplement.parse(self.cat,self.snap,self.now,app,{'vmrack'})
    def test_preserve_opaque_identity_and_freshness(self):
        row,key,state,ts=self.parse()[0];self.assertEqual(key,self.key);self.assertEqual(state,'out');self.assertEqual(ts,self.now-20)
        self.snap['products'][key]['observedAt']=(self.now-5401)*1000
        self.assertEqual(self.parse()[0][2],'unknown')
        self.snap['snapshotAt']=(self.now-7201)*1000
        with self.assertRaises(ValueError):self.parse()
    def test_unknown_and_no_notification_or_price_quote(self):
        row,key,state,ts=self.parse()[0]
        with app.db() as c:
            c.execute('INSERT INTO subs(chat,product) VALUES(?,?)',(1,row['id']))
            self.e.ingest(c,'buhuole',row,key,state,ts,self.now,ttl=5400,notify=False,record_quote=False)
            self.e.ingest(c,'buhuole',row,key,'in',self.now-10,self.now,ttl=5400,notify=False,record_quote=False)
            self.assertEqual(c.execute('SELECT count(*) FROM outbox').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM quotes').fetchone()[0],0)
        coverage=registry.coverage(self.e.products(),[],self.e.config)
        self.assertEqual(coverage['live_merchants'],0);self.assertEqual(coverage['observed_merchants'],1);self.assertEqual(coverage['low_frequency_merchants'],1)
        self.snap['products'][key]['archived']=True;self.assertEqual(self.parse()[0][2],'unknown')
    def test_exact_official_url_binding(self):
        # Same exact direct PID, not same name or shared category.
        item={'id':'nosla:buhuole:example','merchant':'nosla','pid':'','name':'Test','url':'https://ccp.nosla.cloud/order/main/packages/test/?group_id=1&package_id=123'}
        with app.db() as c:
            bound=supplement.bind_exact_product_links([(item,'opaque','in',self.now)],c)
            self.assertEqual(bound[0][0]['id'],'nosla:package:123')
            self.assertEqual(bound[0][1],'opaque')
            doubled=supplement.bind_exact_product_links([(item,'a','in',self.now),(dict(item,id='nosla:buhuole:other'),'b','in',self.now)],c)
            self.assertEqual(doubled[0][0]['id'],item['id'])
    def test_archive_reference_is_not_observed_quote(self):
        rows=app.products();archive=[r for r in rows if r['id'] in ('vmrack:2028678192760225792','saltyfish:archive:p1-nano-community-40-year')];self.assertEqual(len(archive),2)
        for row in archive:self.assertEqual(row['status'],'out');self.assertFalse(row['price_filter'])
        migrated=next(r for r in archive if r['merchant']=='vmrack')
        self.assertEqual(migrated['promotion_offer']['published_price'],'USD 49/year')

    def test_nosla_group_and_exact_name_hardware_binding(self):
        from discovery import digest
        url='https://ccp.nosla.cloud/order/main/packages/fra-pre-nor/?group_id=30'
        name='法兰克福精品优化-S'
        key='nosla:official:'+digest('/order/main/packages/fra-pre-nor|30|'+name)
        old=dict(id=key,merchant='nosla',name=name,pid='',kind='regular',url=url,region='法兰克福',specs='1 vCPU / 1GB RAM / 20GB NVMe')
        with app.db(write=True) as c:
            self.e.ingest(c,'catalog',old,key,'unknown',None,self.now)
            row=dict(old,id='nosla:buhuole:sample')
            self.assertEqual(supplement.bind_exact_product_links([(row,'opaque','in',self.now)],c)[0][0]['id'],key)
            row['specs']='2 vCPU / 1GB RAM / 20GB NVMe'
            self.assertEqual(supplement.bind_exact_product_links([(row,'opaque','in',self.now)],c)[0][0]['id'],row['id'])

    def test_exact_group_with_supplement_positional_hardware(self):
        from discovery import digest
        url='https://ccp.nosla.cloud/order/main/packages/fra-pre-nor/?group_id=30'
        name='法兰克福精品优化-S'
        key='nosla:official:'+digest('/order/main/packages/fra-pre-nor|30|'+name)
        row=dict(id=key,merchant='nosla',name=name,pid='',kind='regular',url=url,region='法兰克福',specs='1 vCPU / 1GB RAM / 20GB NVMe')
        with app.db(write=True) as c:
            self.e.ingest(c,'catalog',row,key,'unknown',None,self.now)
            incoming=dict(row,id='nosla:buhuole:legacy',supplement_key='opaque',specs='1 vCPU · 1GB · 20GB NVMe')
            self.assertEqual(supplement.bind_exact_product_links([(incoming,'opaque','in',self.now)],c)[0][0]['id'],key)
            incoming['specs']='1 vCPU · 2GB · 20GB NVMe'
            self.assertEqual(supplement.bind_exact_product_links([(incoming,'opaque','in',self.now)],c)[0][0]['id'],incoming['id'])

    def test_buhuole_http_403_disables_gracefully(self):
        import inventory
        from unittest.mock import patch
        w=supplement.Buhuole(self.e)
        def fail_403(url):
            if url==supplement.CATALOG:return (200,{},self.cat)
            raise inventory.FetchError('HTTP 403')
        self.e.client=type('C',(),{'json':lambda _,u:fail_403(u)})()
        delays=[]
        def stop_after_one(result,delay=None,name=None,minimum=1):
            delays.append((result,delay));self.e.stop.set()
        with patch.object(w,'finish_cycle',side_effect=stop_after_one):
            w.loop()
        self.assertEqual(delays,[('disabled',3600)])
        with app.db() as c:
            snap=c.execute("SELECT status,detail FROM source_health WHERE name='buhuole.snapshot'").fetchone()
            self.assertEqual(snap['status'],'disabled')
            self.assertIn('403',snap['detail'])
            merch=c.execute("SELECT status FROM source_health WHERE name='buhuole.merchant.vmrack'").fetchone()
            self.assertEqual(merch['status'],'standby')

