import json,tempfile,time,unittest
from unittest.mock import patch
import app,inventory,discovery

class StockDeadlineTests(unittest.TestCase):
    def test_deadline_schedule_before_expiry_and_backlog(self):
        now=1000;mono=300
        def row(key,source,expiry):
            return dict(id=key,status='out',stock_expires_at=expiry,inventory_source=source,
                        sources=[dict(source=source,status='out',observed=now-60,expires_at=expiry)])
        rows=[row('healthy','stockping',now+100),row('expiring','stockping',now+20),
              dict(id='unknown',status='unknown',sources=[]),row('direct','whmcs',now+85)]
        rank=inventory.stock_refresh_schedule(rows,now,mono,{},180,10,540)
        self.assertNotIn('healthy',rank)
        self.assertIn('expiring',rank)
        self.assertIn('unknown',rank)
        # A serial cohort must start its renewals earlier than a single plan.
        direct=row('direct','whmcs',now+120)
        self.assertNotIn('direct',inventory.stock_refresh_schedule([direct],now,mono,{},180,10,540))
        many=[dict(id=str(n),status='unknown',sources=[]) for n in range(12)]
        self.assertIn('direct',inventory.stock_refresh_schedule([direct,*many],now,mono,{},180,10,540))
        self.assertNotIn('unknown',inventory.stock_refresh_schedule(rows,now,mono,{'unknown':mono-5},180,10,540))
        # A still-valid backup covers a soon-expiring primary.
        p=row('covered','stockping',now+15)
        p['sources'].append(dict(source='whmcs',status='out',observed=now-30,expires_at=now+400))
        self.assertNotIn('covered',inventory.stock_refresh_schedule([p],now,mono,{},180,10,540))

    def test_reference_survives_unknown_and_does_not_generate_stock(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(app,'DB',tmp+'/radar.db'):
            app.init();e=app.ENGINE;now=int(time.time())-3
            p=dict(id='bwh:999991',merchant='bwh',pid='999991',name='Test',url='https://bandwagonhost.com/cart.php?a=add&pid=999991')
            with app.db(write=True) as c:
                e.ingest(c,'whmcs',p,p['id'],'out',now-1,now,ttl=500)
                e.ingest(c,'stockping',p,p['id'],'out',now,now,ttl=120)
            item=next(x for x in e.products(now,merchant='bwh') if x['id']==p['id'])
            self.assertEqual(item['inventory_source'],'stockping')
            self.assertEqual(item['stock_fallbacks'][0]['source'],'whmcs')
            self.assertEqual(next(x for x in e.products(now+121,merchant='bwh') if x['id']==p['id'])['inventory_source'],'whmcs')
            with app.db(write=True) as c:
                e.ingest(c,'stockping',p,p['id'],'unknown',now+1,now+1)
                e.ingest(c,'whmcs',p,p['id'],'unknown',now+1,now+1)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM events WHERE product=?',(p['id'],)).fetchone()[0],0)
            item=next(x for x in e.products(now+2,merchant='bwh') if x['id']==p['id'])
            self.assertEqual(item['status'],'unknown')
            self.assertEqual(item['last_known_stock']['status'],'out')
            self.assertEqual(item['last_known_stock']['observed'],now)
            self.assertEqual(item['stock_fallbacks'],[])
            e.init()
            item=next(x for x in e.products(now+2,merchant='bwh') if x['id']==p['id'])
            self.assertEqual(item['last_known_stock']['status'],'out')
            self.assertIn('last_known_stock',app.BROWSE_FIELDS)
            self.assertIn('stock_fallbacks',app.BROWSE_FIELDS)
