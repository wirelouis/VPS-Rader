"""Time contract regression: clock, schedule, TTL, and persistent provenance."""
import json
import tempfile
import time
import unittest
from unittest.mock import patch

import app
import inventory
import radar_time as rt
from scheduler import Scheduler


class TimeContract(unittest.TestCase):
    def test_epoch_timezone_and_exclusive_deadline(self):
        stamp=1704067200
        self.assertEqual(rt.parse_epoch(stamp),stamp)
        self.assertEqual(rt.parse_epoch(stamp*1000),stamp)
        self.assertEqual(rt.parse_epoch('2024-01-01T08:00:00+08:00'),stamp)
        self.assertEqual(rt.absolute(stamp),'2024-01-01 08:00:00')
        for bad in (None,False,0,-1,'2024-01-01T00:00:00',float('inf'),float('nan')):
            self.assertIsNone(rt.parse_epoch(bad))
        self.assertEqual(rt.expiry(stamp,120),stamp+121)
        self.assertTrue(rt.fresh(stamp,stamp+120,120))
        self.assertFalse(rt.fresh(stamp,stamp+121,120))
        self.assertFalse(rt.fresh(stamp+6,stamp,120))
        self.assertFalse(rt.fresh(None,stamp,120))

    def test_http_cache_cannot_renew_stock(self):
        now=1704067200
        self.assertEqual(rt.direct_observation({'Age':'20'},now,120),now-20)
        self.assertIsNone(rt.direct_observation({'Age':'121'},now,120))
        self.assertIsNone(rt.direct_observation({'Age':'-1'},now,120))
        self.assertIsNone(rt.direct_observation({'Date':'Mon, 01 Jan 2024 00:00:06 GMT'},now,120))

    def test_scheduler_deadlines_and_clock_adjustment(self):
        wall=[10000.0];mono=[500.0]
        s=Scheduler(wall=lambda:wall[0],mono=lambda:mono[0])
        s.begin('worker',30)
        mono[0]+=4;wall[0]+=4
        self.assertEqual(s.finish('worker','ok',30),26)
        self.assertEqual(s.records()['worker']['next_attempt_at'],10030)
        self.assertEqual(s.records()['worker']['last_success_at'],10004)
        wall[0]+=3600
        self.assertEqual(s.records()['worker']['next_attempt_at'],13630)
        self.assertEqual(s.records()['worker']['duration_ms'],4000)
        mono[0]+=26;wall[0]+=26
        s.begin('worker',30)
        mono[0]+=2;wall[0]+=2
        self.assertEqual(s.finish('worker','error',30,delay=120),120)
        self.assertEqual(s.records()['worker']['last_success_at'],10004)
        self.assertEqual(s.records()['worker']['next_attempt_at'],13752)
        self.assertEqual(rt.source_interval('official.bwh'),max(3600,rt.source_interval('official.other')))

    def test_product_and_merchant_time_basis(self):
        self.assertEqual(inventory.Aggregate.time_basis({'checked_at':1704067200}),'product_observation')
        self.assertEqual(inventory.Aggregate.time_basis({'updated_at':1704067200}),'merchant_observation')
        self.assertEqual(inventory.Aggregate.time_basis({'timestamp':1704067200},True),'upstream_event')

    def test_provenance_expiry_and_history(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(app,'DB',tmp+'/radar.db'):
            app.init();e=app.ENGINE;now=int(time.time())-10
            p=dict(id='dmit:999993',merchant='dmit',pid='999993',name='Time test',price='$10/year')
            with app.db(write=True) as c:
                e.ingest(c,'stockping',p,p['id'],'out',now-3,now,ttl=20,record_quote=True,time_basis='merchant_observation')
                e.ingest(c,'stockping',p,p['id'],'out',now-3,now+1,ttl=20,record_quote=True,time_basis='product_observation')
                e.ingest(c,'kunai',p,p['id'],'out',now-1,now+1,ttl=120,time_basis='product_observation')
            def row(at):
                return next(x for x in e.products(at,'dmit') if x['id']==p['id'])
            r=row(now+2)
            self.assertEqual(r['stock_checked_at'],now-3)
            self.assertEqual(r['stock_received_at'],now)
            self.assertEqual(r['stock_time_basis'],'merchant_observation')
            self.assertEqual(r['price_checked_at'],now-3)
            self.assertIsNone(r['stock_changed_at'])
            self.assertEqual(r['stock_expires_at'],now+18)
            r=row(now+18)
            self.assertEqual((r['inventory_source'],r['stock_checked_at'],r['stock_time_basis']),('kunai',now-1,'product_observation'))
            r=row(now+121)
            self.assertEqual(r['status'],'out')
            self.assertFalse(r['stock_verified'])
            self.assertIsNone(r['stock_checked_at'])
            self.assertIsNone(r['stock_received_at'])
            self.assertIsNone(r['stock_changed_at'])
            e.init()
            self.assertEqual(row(now+2)['stock_time_basis'],'merchant_observation')
            compact=app.dashboard_result(True)
            self.assertEqual(compact['snapshot_at'],compact['health']['as_of'])
            self.assertEqual(compact['time_contract']['timezone'],'Asia/Shanghai')
            self.assertTrue({'stock_checked_at','stock_received_at','stock_changed_at','stock_time_basis','price_checked_at'}.issubset(app.BROWSE_FIELDS))

if __name__=='__main__':
    unittest.main()
