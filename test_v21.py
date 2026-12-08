"""Two-state inventory, persistent special PID coverage and renderer regressions."""
import tempfile
import time
import unittest
from unittest.mock import patch
import app
import inventory as inv
import registry
import radar_contract
import vmrack_nuxt
import json
from dmit_special import DmitSpecial,parse,SOURCES

class V21(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.DB
        app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE;self.now=int(time.time())
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;self.tmp.cleanup()

    def test_all_fifteen_seed_pids_and_persistence(self):
        rows=list(DmitSpecial(self.e,'dmitqixi').candidates().values())
        self.assertEqual({p['pid'] for p in rows},{'178','179','181','182','183','186','187','188','209','217','218','219','220','231','233'})
        self.assertEqual(len(rows),15)
        self.assertTrue(all(p['kind']=='special' and 'pid='+p['pid'] in p['url'] for p in rows))
        self.assertTrue(all(p['status']=='out' and not p['stock_verified'] for p in rows))
        p=next(p for p in rows if p['pid']=='231')
        app.add_sub(42,p['id'])
        app.init()
        with app.db() as c:
            self.assertEqual(radar_contract.resolve_alias(c,'dmit:231'),p['id'])
            self.assertTrue(c.execute('SELECT 1 FROM subs WHERE chat=42 AND product=?',(p['id'],)).fetchone())
        self.assertEqual(len(DmitSpecial(app.ENGINE,'dmitqixi').candidates()),15)

    def test_direct_pid_overrides_aggregate_and_alert_once(self):
        p=DmitSpecial(self.e,'dmitqixi').candidates()['231']
        app.add_sub(42,p['id'])
        with app.db(write=True) as c:
            self.e.ingest(c,'stockping',p,p['id'],'out',self.now,self.now,ttl=300)
            self.e.ingest(c,'dmitqixi',p,'dmit:'+p['pid'],'in',self.now+1,self.now+1,ttl=300)
            self.e.ingest(c,'stockping',p,p['id'],'in',self.now+2,self.now+2,ttl=300)
            self.e.ingest(c,'dmitqixi',p,'dmit:'+p['pid'],'in',self.now+3,self.now+3,ttl=300)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE product=? AND kind='restock'",(p['id'],)).fetchone()[0],1)
        p=next(r for r in self.e.products(now=self.now+3) if r['id']==p['id'])
        self.assertEqual((p['status'],p['inventory_source']),('in','dmitqixi'))

    def test_withdrawal_history_is_not_third_classification(self):
        p=next(p for p in self.e.products() if p['id']=='dmit:186')
        with app.db(write=True) as c:self.e.archive_product(c,p['id'],'reviewed_unlisted',p['url'],self.now)
        row=next(x for x in self.e.products(now=self.now+1) if x['id']==p['id'])
        self.assertEqual(row['status'],'out');self.assertFalse(row['stock_verified'])
        with app.db(write=True) as c:self.e.ingest(c,'dmitqixi',p,'dmit:186','in',self.now+2,self.now+2,ttl=300)
        row=next(x for x in self.e.products(now=self.now+2) if x['id']==p['id'])
        self.assertEqual(row['status'],'in')
        counts=radar_contract.stock_counts(self.e.products(now=self.now+2))
        self.assertEqual(counts['total'],counts['in']+counts['out'])
        self.assertNotIn('archived',counts)
        with app.db() as c:
            self.assertEqual({r['kind'] for r in c.execute('SELECT kind FROM sales_lifecycle_history WHERE product=?',(p['id'],))},{'withdrawn','reopened'})

    def test_vmrack_nuxt_stable_identity_and_strict_status(self):
        def html(price='139900',status=3,pid='2034558596044783616'):
            row={'id':pid,'region_id':'1813093271790948352','product_id':'1949661827408781312','name':'L3.VPS.2C2G.Base','product':'{"en":"LAX-DC1"}','region_name':'{"en":"Los Angeles"}','price':price,'stock_status':status,'num':0}
            graph=[{}]
            for k,v in row.items():
                graph[0][k]=len(graph);graph.append(v)
            return '<script id="__NUXT_DATA__" type="application/json">'+json.dumps(graph)+'</script>'
        worker=inv.VMRack(self.e)
        p,k,st=worker.parse(html())[0]
        q,j,other=worker.parse(html('199900',2))[0]
        self.assertEqual((p['id'],k,st),('vmrack:2034558596044783616','2034558596044783616','out'))
        self.assertEqual((p['id'],k),(q['id'],j));self.assertEqual(other,'in')
        for enum in (0,1,4,True,'2'):
            self.assertEqual(worker.parse(html(status=enum))[0][2],'unknown')
        self.assertEqual(p['spec_structured'],{'cpu':2,'ram_mb':2048})
        self.assertEqual(p['datacenter'],'DC1')
        for malformed in ('<table>Sold out</table>',html()+html(),html().replace('2034558596044783616','1949661827408781312')):
            with self.assertRaises(ValueError):worker.parse(malformed)
        special='2032397092393959424'
        url='https://www.vmrack.net/vps/flash-deals/'+special+'/'
        self.assertEqual(vmrack_nuxt.parse(html(pid=special,status=0),url,special)[0][2],'unknown')
        self.assertEqual(vmrack_nuxt.parse(html(),url,special),[])
        activation='https://www.vmrack.net/zh-CN/deploy-new-instance/vps-activation-deals?id='+special
        self.assertEqual(vmrack_nuxt.offer_identity(activation),special)
        self.assertEqual(vmrack_nuxt.parse(html(pid=special,status=3),activation,special)[0][2],'out')
        self.assertEqual(vmrack_nuxt.parse(html(),activation,special),[])
        with self.assertRaises(ValueError):vmrack_nuxt.parse(html(pid=special),activation.replace(special,'2028671814398201856'),special)
        self.assertFalse(vmrack_nuxt.offer_identity(activation+'&id=2028671814398201856'))
        with self.assertRaises(ValueError):vmrack_nuxt.parse(html(),'https://example.org/pricing')

    def test_operation_and_coverage_are_independent(self):
        cov=registry.coverage(self.e.products(),[{'name':'dmitqixi.snapshot','status':'error'}],self.e.config)
        d=next(r for r in cov['merchants'] if r['id']=='dmit')
        self.assertEqual(d['operation_state'],'error')
        self.assertEqual(d['products'],d['in_stock']+d['out_of_stock'])
        self.assertEqual(d['inventory_coverage'],0)

    def test_third_party_exact_time_and_no_official_requests(self):
        html='<table><tr><td>LAX.Pro.WEE</td><td>无货</td><td><a href="https://www.dmit.io/cart.php?a=add&amp;pid=183">购买</a></td></tr></table>'
        rows=parse('dmitqixi',html)
        self.assertEqual(rows[0],('183','183','out',None))
        self.assertEqual(parse('dmitqixi',html.replace('Pro.WEE','Pro.MINI')),[])
        self.assertEqual(set(SOURCES),{'dmitqixi','dmitding'})
        with self.assertRaises(inv.FetchError):self.e.merchant_get('dmit','https://www.dmit.io/cart.php?a=add&pid=183')

    def test_reference_baseline_transition_dedup_and_restart(self):
        p=DmitSpecial(self.e,'dmitqixi').candidates()['183'];n=self.now
        app.add_sub(42,p['id'])
        with app.db(write=True) as c:
            self.assertFalse(self.e.reference_stock(c,p,'dmitqixi','in',None,n))
            self.assertFalse(self.e.reference_stock(c,p,'dmitqixi','out',None,n+1))
            self.assertFalse(self.e.reference_stock(c,p,'dmitding','out',None,n+1))
            self.assertTrue(self.e.reference_stock(c,p,'dmitqixi','in',None,n+2))
            self.assertFalse(self.e.reference_stock(c,p,'dmitding','in',None,n+3))
            self.assertEqual(c.execute("SELECT count(*) FROM events WHERE kind='reference_restock'").fetchone()[0],1)
            self.assertEqual(c.execute("SELECT count(*) FROM observations WHERE product=?",(p['id'],)).fetchone()[0],0)
            self.assertEqual(c.execute("SELECT count(*) FROM outbox").fetchone()[0],1)
        app.init();self.e=app.ENGINE
        with app.db(write=True) as c:self.assertFalse(self.e.reference_stock(c,p,'dmitqixi','in',None,n+4))
        row=next(r for r in self.e.products(now=n+4) if r['id']==p['id'])
        self.assertEqual(row['status'],'in');self.assertFalse(row['stock_verified'])
        self.assertIsNone(row['stock_checked_at'])
        self.assertIsNone(row['reference_stock']['upstream_at'])
        # The selected source is the one with the newest actual transition,
        # not the one most recently polled. Refreshing Qixi does not move its
        # change time past VPSding's later positive transition.
        self.assertEqual(row['reference_stock']['source'],'dmitding')
        self.assertEqual(row['reference_stock']['received_at'],n+3)
        self.assertEqual(row['reference_stock']['changed_at'],n+3)
        with app.db() as c:
            saved=c.execute("SELECT received_at,changed_at FROM dmit_reference_stock WHERE product=? AND source='dmitqixi'",(p['id'],)).fetchone()
            self.assertEqual(tuple(saved),(n+4,n+2))
        with patch('app.time.time',return_value=n+4),patch.object(app,'chat_allowed',return_value=True),patch.object(app,'send') as send:
            app.outbox_once();send.assert_called_once()
            self.assertIn('第三方补货提醒',send.call_args.args[1])
        with app.db(write=True) as c:
            self.e.reference_stock(c,p,'dmitqixi','out',None,n+5)
            self.e.reference_stock(c,p,'dmitding','out',None,n+6)
            self.assertTrue(self.e.reference_stock(c,p,'dmitding','in',None,n+7))
            self.assertEqual(c.execute("SELECT count(*) FROM events WHERE kind='reference_restock'").fetchone()[0],2)

    def test_fresh_timestamp_wins_and_missing_source_does_not_change_state(self):
        p=DmitSpecial(self.e,'dmitqixi').candidates()['183'];n=self.now
        with app.db(write=True) as c:
            self.e.reference_stock(c,p,'dmitqixi','out',None,n)
            self.e.ingest(c,'dmitding',p,p['pid'],'out',n,n,ttl=100,notify=False)
            self.assertFalse(self.e.reference_stock(c,p,'dmitqixi','in',None,n+1))
        row=next(r for r in self.e.products(now=n+2) if r['id']==p['id'])
        self.assertTrue(row['stock_verified']);self.assertEqual(row['status'],'out')
        row=next(r for r in self.e.products(now=n+4000) if r['id']==p['id'])
        self.assertFalse(row['stock_verified']);self.assertEqual(row['status'],'in')
        self.assertFalse(row['reference_stock']['recent'])
        with app.db() as c:self.assertEqual(c.execute("SELECT count(*) FROM events WHERE kind='reference_restock'").fetchone()[0],0)

    def test_pid209_new_name_uses_original_special(self):
        p=DmitSpecial(self.e,'dmitqixi').candidates()['209'];n=self.now
        app.add_sub(42,p['id'])
        with app.db(write=True) as c:
            row={**p,'id':'dmit:209','name':'HKG.AS3.EB.WEE','kind':'regular'}
            self.e.ingest(c,'stockping',row,'dmit:209','out',n,n,ttl=100,notify=False)
        rows=[r for r in self.e.products(now=n) if r.get('merchant')=='dmit' and r.get('pid')=='209']
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['id'],p['id']);self.assertEqual(rows[0]['kind'],'special')
        self.assertTrue(rows[0]['stock_verified'])

    def test_robots_rejects_unknown_and_respects_rate(self):
        worker=DmitSpecial(self.e,'dmitqixi')
        with patch.object(self.e.client,'get',return_value=(200,{},b'<html>Maintenance</html>',worker.url)):
            with self.assertRaisesRegex(inv.FetchError,'unrecognized'):worker.robots()
        with patch.object(self.e.client,'get',return_value=(200,{},b'User-agent: *\nDisallow: /\n',worker.url)):
            with self.assertRaisesRegex(inv.FetchError,'disallows'):worker.robots()
        with patch.object(self.e.client,'get',return_value=(200,{},b'User-agent: *\nAllow: /\nRequest-rate: 1/900\n',worker.url)):
            worker.robots()
        self.assertGreaterEqual(worker.interval,900)

    def test_ding_complete_timestamp_only(self):
        html='<p>现收录 1 款套餐，约每 2 分钟检查一次</p><p>数据更新于 2026-12-08 04:54（北京时间）</p><table><tr><td>LAX.Pro.MALIBU</td><td>缺货</td><td><a href="https://www.dmit.io/aff.php?aff=5&amp;pid=186">官网查看</a></td></tr></table>'
        result=parse('dmitding',html)
        self.assertEqual(result[0][:3],('186','186','out'))
        self.assertIsInstance(result[0][3],int)
        self.assertIsNone(parse('dmitding',html.replace('1 款套餐','2 款套餐'))[0][3])
        self.assertIsNone(parse('dmitqixi',html)[0][3])
