import time, tempfile, unittest
from unittest.mock import patch
import app, inventory, discovery, catalog_display

class ReviewedAvailabilityTests(unittest.TestCase):
    def test_reviewed_delisted_guard(self):
        r=dict(id='bwh:151',merchant='bwh',pid='151',name='MINIBOX',url='https://bandwagonhost.com/cart.php?a=add&pid=151')
        final='https://bandwagonhost.com/cart.php'
        html='<h1>All VPS Services</h1>'+'<p>RAM: 1 GB Transfer: 1 TB</p>'*4
        self.assertTrue(inventory.reviewed_unlisted_checkout(r,html,final,r['url']))
        self.assertFalse(inventory.reviewed_unlisted_checkout(r,html+'<p>MINIBOX</p>',final,r['url']))
        self.assertFalse(inventory.reviewed_unlisted_checkout(r,html+'<input name="pid" value="151">',final,r['url']))
        self.assertFalse(inventory.reviewed_unlisted_checkout(r,html+'<p>Verify you are human</p>',final,r['url']))
        self.assertFalse(inventory.reviewed_unlisted_checkout(r,html,'https://bandwagonhost.com/clientarea.php',r['url']))
        self.assertFalse(inventory.reviewed_unlisted_checkout(r,'<h1>All VPS Services</h1>',final,r['url']))
        self.assertFalse(inventory.reviewed_unlisted_checkout(dict(r,name='Other'),html,final,r['url']))
        self.assertTrue(inventory.alternate_model(r,dict(r,id='bwh:999',pid='999',name='MINIBOX-10-512'),inventory.matching_review(r)))
        self.assertFalse(inventory.alternate_model(r,dict(r,id='bwh:999',pid='999',name='MINIBOX-PRO'),inventory.matching_review(r)))

    def test_review_never_invents_observations(self):
        import datetime as dt
        now=int(dt.datetime(2026,12,8,tzinfo=dt.timezone.utc).timestamp())
        r=dict(id='bwh:151',merchant='bwh',pid='151',name='MINIBOX',kind='special',url='https://bandwagonhost.com/cart.php?a=add&pid=151')
        reason,expiry,_=inventory.reviewed_unavailable(r,[],[],now,False)
        self.assertEqual(reason,'reviewed_unlisted')
        self.assertGreater(expiry,now)
        self.assertEqual(inventory.reviewed_unavailable(r,[],[],expiry,False)[0],'')
        self.assertEqual(inventory.reviewed_unavailable(r,[],[],now,True)[0],'')
        self.assertEqual(inventory.reviewed_unavailable(r,[{'status':'in','observed':now}],[],now,False)[0],'')
        self.assertEqual(inventory.reviewed_unavailable(r,[],[{'source':'whmcs','reason':'confirmed_unlisted','attempted':expiry}],expiry,False)[0],'confirmed_unlisted')
        with tempfile.TemporaryDirectory() as d,patch.object(app,'DB',d+'/test.db'):
            app.init();e=app.ENGINE
            with app.db(write=True) as c:e.ingest(c,'catalog',r,r['id'],'unknown',None,now)
            p=next(p for p in e.products(now) if p['id']==r['id'])
            self.assertEqual((p['status'],p['availability_policy']),('unknown','assumed_out'))
            with app.db(write=True) as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM observations WHERE product=?',(r['id'],)).fetchone()[0],0)
                e.ingest(c,'whmcs',r,'bwh:151','in',now+1,now+1)
            p=next(p for p in e.products(now+1) if p['id']==r['id'])
            self.assertEqual((p['status'],p['availability_policy']),('in',''))
        self.assertIn('availability_policy',app.BROWSE_FIELDS)
        self.assertIn('availability_expires_at',app.BROWSE_FIELDS)

    def test_spartan_explicit_sold_out_exact_slug(self):
        u='https://billing.spartanhost.net/store/ddos-protected-ssd-premium-kvm-vps-seattle/24576mb-seakvm-1'
        hosts={'billing.spartanhost.net'}
        key=discovery.product_link(u,'spartanhost',hosts)[0]
        html='<h1>Out of Stock</h1><p>We are currently out of stock on this item so orders for it have been suspended.</p>'
        self.assertEqual(discovery.detail_state(html,u,'spartanhost',key,hosts,u,'24576MB SEAKVM'),'out')
        self.assertEqual(discovery.detail_state(html,u,'spartanhost','different',hosts,u,'24576MB SEAKVM'),'unknown')

    def test_spartan_and_datawave_exact_metadata(self):
        p=dict(id='spartanhost:official:e657c05d8d7bb1712ec65171',merchant='spartanhost',name='20480MB SEAKVM',url='https://billing.spartanhost.net/store/ddos-protected-ssd-premium-kvm-vps-seattle/24576mb-seakvm')
        s=catalog_display.product_specs(p)
        self.assertEqual((s['cpu'],s['ram_mb'],s['disk_gb'],s['bandwidth_mbps'],s['traffic_gb']),(6,20480,500,10000,21504))
        self.assertIsNone(catalog_display.product_specs(dict(p,url=p['url']+'-1'))['cpu'])
        q=dict(id='datawave:upstream:datawave:59:111',merchant='datawave',name='香港 A2 HK STD 1T')
        s=catalog_display.product_specs(q)
        self.assertEqual((s['cpu'],s['ram_mb'],s['disk_gb'],s['bandwidth_mbps'],s['traffic_gb']),(1,512,10,2000,1024))
        self.assertIsNone(catalog_display.product_specs(dict(q,name='香港 A1 HK STD 1T'))['cpu'])

    def test_exact_historical_monitor_configuration(self):
        v=dict(id='vps:207',merchant='vps',pid='207',name='Tokyo Cloud KVM Ultra',specs='8C16G160GB 1TB/月',traffic='1024 GB/月')
        self.assertEqual(catalog_display.product_specs(v)['bandwidth_mbps'],1000)
        self.assertIsNone(catalog_display.product_specs(dict(v,specs='16C16G160GB 1TB/月'))['bandwidth_mbps'])
        name='洛杉矶C.Std.B - Pro'
        y=dict(id='yunyoo:upstream:yunyoo:33:'+name,merchant='yunyoo',name=name,specs='4C4G30GB 20Mbps')
        self.assertTrue(catalog_display.product_specs(y)['traffic_unlimited'])
        self.assertFalse(catalog_display.product_specs(dict(y,name='洛杉矶C.Std.T - Pro'))['traffic_unlimited'])
