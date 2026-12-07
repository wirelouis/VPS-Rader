"""Two-state inventory, persistent special PID coverage and renderer regressions."""
import tempfile
import time
import unittest
import app
import inventory as inv
import registry
import radar_contract
import vmrack_render
from dmit_special import DmitSpecial,parse,SPECIAL

class V21(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.DB
        app.DB=self.tmp.name+'/radar.db';app.init();self.e=app.ENGINE;self.now=int(time.time())
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;self.tmp.cleanup()

    def test_all_twelve_seed_pids_and_persistence(self):
        rows=list(DmitSpecial(self.e,'dmitea').candidates().values())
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
        self.assertEqual(len(DmitSpecial(app.ENGINE,'dmitea').candidates()),15)

    def test_direct_pid_overrides_aggregate_and_alert_once(self):
        p=DmitSpecial(self.e,'dmitea').candidates()['231']
        app.add_sub(42,p['id'])
        with app.db(write=True) as c:
            self.e.ingest(c,'stockping',p,p['id'],'out',self.now,self.now,ttl=300)
            self.e.ingest(c,'dmitea',p,'dmit:'+p['pid'],'in',self.now+1,self.now+1,ttl=300)
            self.e.ingest(c,'stockping',p,p['id'],'in',self.now+2,self.now+2,ttl=300)
            self.e.ingest(c,'dmitea',p,'dmit:'+p['pid'],'in',self.now+3,self.now+3,ttl=300)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE product=? AND kind='restock'",(p['id'],)).fetchone()[0],1)
        p=next(r for r in self.e.products(now=self.now+3) if r['id']==p['id'])
        self.assertEqual((p['status'],p['inventory_source']),('in','dmitea'))

    def test_withdrawal_history_is_not_third_classification(self):
        p=next(p for p in self.e.products() if p['id']=='dmit:186')
        with app.db(write=True) as c:self.e.archive_product(c,p['id'],'reviewed_unlisted',p['url'],self.now)
        row=next(x for x in self.e.products(now=self.now+1) if x['id']==p['id'])
        self.assertEqual(row['status'],'out');self.assertFalse(row['stock_verified'])
        with app.db(write=True) as c:self.e.ingest(c,'dmitea',p,'dmit:186','in',self.now+2,self.now+2,ttl=300)
        row=next(x for x in self.e.products(now=self.now+2) if x['id']==p['id'])
        self.assertEqual(row['status'],'in')
        counts=radar_contract.stock_counts(self.e.products(now=self.now+2))
        self.assertEqual(counts['total'],counts['in']+counts['out'])
        self.assertNotIn('archived',counts)
        with app.db() as c:
            self.assertEqual({r['kind'] for r in c.execute('SELECT kind FROM sales_lifecycle_history WHERE product=?',(p['id'],))},{'withdrawn','reopened'})

    def test_vmrack_stable_price_identity_and_strict_status(self):
        worker=inv.VMRack(self.e)
        def html(price,label):
            return f'<table><tr><td>{label} L3.VPS.DC2.2C2G.Base</td><td>洛杉矶</td><td>2 vCPUs</td><td>2GB</td><td>系统盘20GB</td><td>1</td><td>1TB/月500Mbps</td><td>&#36;{price}/月</td><td>立即购买</td></tr></table>'
        ctx={'mode':'流量计费','dc':'LAX-DC2','route':'三网精品'}
        p,k,st=worker.parse(html('9.99','已售罄'),ctx)[0]
        q,j,s=worker.parse(html('12.99',''),ctx)[0]
        self.assertEqual(k,j);self.assertEqual(p['id'],q['id']);self.assertEqual((st,s),('out','unknown'))
        self.assertEqual(worker.parse(html('12.99','库存紧张'),ctx)[0][2],'in')
        other=worker.parse(html('12.99','已售罄'),{**ctx,'mode':'固定带宽'})[0][0]
        self.assertNotEqual(other['id'],p['id'])

    def test_renderer_public_reads_only(self):
        self.assertTrue(vmrack_render.allowed_request('https://www.vmrack.net/zh-CN/pricing','GET'))
        self.assertTrue(vmrack_render.allowed_request('https://api.vmrack.net/v1/product/price/instance','POST'))
        self.assertFalse(vmrack_render.allowed_request('https://api.vmrack.net/v1/product/set/compute/search','POST'))
        self.assertFalse(vmrack_render.allowed_request('https://www.vmrack.net/cart/checkout','GET'))
        self.assertFalse(vmrack_render.allowed_request('http://api.vmrack.net/v1/product/price/instance','POST'))
        self.assertFalse(vmrack_render.allowed_request('https://example.org/','GET'))

    def test_operation_and_coverage_are_independent(self):
        cov=registry.coverage(self.e.products(),[{'name':'dmitea.snapshot','status':'error'}],self.e.config)
        d=next(r for r in cov['merchants'] if r['id']=='dmit')
        self.assertEqual(d['operation_state'],'error')
        self.assertEqual(d['products'],d['in_stock']+d['out_of_stock'])
        self.assertEqual(d['inventory_coverage'],0)

    def test_third_party_exact_time_and_no_official_requests(self):
        html='<table><tr><td>洛杉矶 Pro Wee-$39.9 PID: 587bce30</td><td>❌ 无货</td><td>10分钟</td><td>2026-12-08 04:45:07</td><td>购买</td></tr></table>'
        rows=parse('dmitea',html)
        self.assertEqual(rows[0][:3],('183','587bce30','out'))
        self.assertEqual(len(parse('dmitea',html.replace('Pro Wee','Pro MINI'))),0)
        with self.assertRaises(inv.FetchError):self.e.merchant_get('dmit','https://www.dmit.io/cart.php?a=add&pid=183')

    def test_ding_complete_timestamp_only(self):
        html='<p>现收录 1 款套餐，约每 2 分钟检查一次</p><p>数据更新于 2026-12-08 04:54（北京时间）</p><table><tr><td>LAX.Pro.MALIBU</td><td>缺货</td><td><a href="https://www.dmit.io/aff.php?aff=5&amp;pid=186">官网查看</a></td></tr></table>'
        result=parse('dmitding',html)
        self.assertEqual(result[0][:3],('186','186','out'))
        self.assertIsInstance(result[0][3],int)
        self.assertIsNone(parse('dmitding',html.replace('1 款套餐','2 款套餐'))[0][3])
        self.assertIsNone(parse('dmitqixi',html)[0][3])
