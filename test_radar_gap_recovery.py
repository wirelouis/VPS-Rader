"""Regression tests for recovery of genuine merchant observations and dashboard state."""
import json
import unittest
from unittest.mock import patch
import radar_time as rt
from dashboard_cache import DashboardSnapshot
from inventory import whmcs_state
from discovery import parse_catalog, stock_value, detail_state, nosla_rows, evoxt_rows
from catalog_display import product_specs
from app import product_gaps

class GapRecoveryTests(unittest.TestCase):
    def test_explicit_inventory_only(self):
        for value, expected in [('46 Available','in'),('0 Available','out'),('0 可用','out'),('12 可订购','in'),('Order Now','unknown'),('特价限售20台','unknown')]:
            self.assertEqual(stock_value(value),expected,value)
        base='https://www.dmit.io/cart.php'
        html='<div><h3>1GB KVM VPS</h3><span>46 Available</span><p>1 vCPU</p><p>1 GB RAM</p><p>20 GB SSD</p><a href="/cart.php?a=add&pid=952">Order Now</a></div>'
        rows,_=parse_catalog(html,base,'dmit',{'www.dmit.io'})
        self.assertEqual(len(rows),1)
        item,state=rows[0]
        self.assertEqual(state,'in')
        self.assertEqual(item['pid'],'952')
        self.assertEqual(product_specs(item)['ram_mb'],1024)
        rows,_=parse_catalog(html.replace('46 Available','Limited offer'),base,'dmit',{'www.dmit.io'})
        self.assertEqual(rows[0][1],'in')

    def test_whmcs_identity_on_redirect(self):
        h={'www.dmit.io'}
        requested='https://www.dmit.io/cart.php?a=add&pid=952'
        final='https://www.dmit.io/cart.php?a=confproduct&i=0'
        html='<h1>Configure Product</h1><h2>1GB KVM VPS</h2><form action="/cart.php?a=confproduct"></form>'
        self.assertEqual(whmcs_state(html,final,'952',h,requested,'1GB KVM VPS'),'in')
        self.assertEqual(whmcs_state(html,final,'952',h,requested,'Different VPS'),'unknown')
        self.assertEqual(whmcs_state(html,final,'952',h),'unknown')
        self.assertEqual(whmcs_state(html.replace('1GB KVM VPS','Captcha'),final,'952',h,requested,'Captcha'),'unknown')
        self.assertEqual(detail_state(html,final,'dmit','dmit:952',h,requested,'1GB KVM VPS'),'in')

    def test_evoxt_catalog_only(self):
        table='<table><tr><th>Plan</th><th>CPU</th><th>RAM</th><th>Storage</th><th>Transfer</th><th>Price</th></tr><tr><td>VM-1</td><td>1 vCPU</td><td>1 GB</td><td>20 GB</td><td>1 TB</td><td>$5/mo</td></tr></table>'
        rows=evoxt_rows('<h2>Standard</h2>'+table+'<h2>Premium Network</h2>'+table,'https://evoxt.com/pricing/')
        self.assertEqual(len(rows),2)
        self.assertNotEqual(rows[0][0]['id'],rows[1][0]['id'])
        self.assertTrue(all(state=='unknown' for _,state in rows))

    def test_nosla_group(self):
        html='<div><h3>Starter VPS</h3><input name="package_id" value="123"><table><tr><td>CPU</td><td>2 vCPU</td></tr><tr><td>内存</td><td>2 GB</td></tr><tr><td>硬盘</td><td>40 GB</td></tr><tr><td>流量</td><td>1 TB</td></tr></table><span>已售罄</span></div>'
        rows,_=nosla_rows(html,'https://ccp.nosla.cloud/order/main/packages/vps/?group_id=1',{'ccp.nosla.cloud'})
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][0]['id'],'nosla:package:123')
        self.assertEqual(rows[0][1],'out')
        self.assertEqual(product_specs(rows[0][0])['ram_mb'],2048)

    def test_spec_labels(self):
        p={'specs':'CPU: 2 / 内存: 4 GB / 硬盘: 50 GB / 1 Gbps / 流量: 2,000 GB'}
        s=product_specs(p)
        self.assertEqual((s['cpu'],s['ram_mb'],s['disk_gb'],s['traffic_gb'],s['bandwidth_mbps']),(2,4096,50,2000,1000))

    def test_model_specific_spec_fields(self):
        s=product_specs({'specs':'2x AMD Ryzen 3900X CPU Cores / 4 GB DDR4 RAM / 60 GB PURE SSD RAID-10 Storage / 10,000GB Monthly Premium Bandwidth / 1Gbps Public Network Port'})
        self.assertEqual((s['cpu'],s['ram_mb'],s['disk_gb'],s['traffic_gb'],s['bandwidth_mbps']),(2,4096,60,10000,1000))
        self.assertEqual(product_specs({'specs':'2 vCPU / 2GB 内存 / 20GB 系统盘'})['disk_gb'],20)

    def test_hostbill_public_categories(self):
        from discovery import category_url
        u='https://account.lightlayer.net/index.php?%2Fcart%2Fsingapore%2F='
        self.assertEqual(category_url(u,'SINGAPORE',{'account.lightlayer.net'}),u)
        self.assertEqual(category_url('https://account.lightlayer.net/index.php?%2Fcart%2Fgpu%2F=','GPU SERVER',{'account.lightlayer.net'}),'')

    def test_vmrack_public_card(self):
        from inventory import VMRack
        html='<article><h3>L3.VPS.2C2G.Base</h3><p>$13.99/月</p><p>洛杉矶</p><p>2 vCPU</p><p>2GB 内存</p><p>40GB 系统盘</p><p>500Mbps</p><p>1500GB/月</p><button>已售罄</button></article>'
        worker=VMRack.__new__(VMRack)
        rows=worker.parse(html)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][2],'out')
        self.assertEqual(product_specs(rows[0][0])['disk_gb'],40)
        self.assertEqual(worker.parse(html.replace('已售罄','立即购买'))[0][2],'unknown')
        self.assertEqual(worker.parse(html.replace('已售罄','库存紧张'))[0][2],'in')

    def test_retired_merchants_removed_from_active_scope(self):
        import registry
        for merchant in ('racknerd','rfchost','pqs','lisahost','evoxt','lightlayer','dedione'):
            self.assertIn(merchant,registry.RETIRED)
            self.assertNotIn(merchant,registry.REGISTRY)
        self.assertEqual(len(registry.REGISTRY),50)
        rows=[{'id':m+':1','merchant':m,'status':'in'} for m in ('racknerd','rfchost','pqs','lisahost','evoxt','lightlayer','dedione')]
        c=registry.coverage(rows,[],{})
        self.assertEqual(c['target_merchants'],50)
        self.assertEqual(c['live_merchants'],0)

    def test_snapshot_and_strict_diagnostics(self):
        cache=DashboardSnapshot()
        self.assertIsNone(cache.get())
        now=1704067200
        payload={'products':[{'id':'a'}],'snapshot_at':now}
        with patch('dashboard_cache.time.time',return_value=now), patch('dashboard_cache.time.monotonic',return_value=100):
            cache.publish(payload)
            with self.assertRaises(ValueError):cache.publish({'products':None})
            self.assertEqual(json.loads(cache.get()),payload)
        # A cached snapshot cannot become fresh merely by being re-read.
        with patch('dashboard_cache.time.time',return_value=now+rt.SNAPSHOT_STALE_S+1), patch('dashboard_cache.time.monotonic',return_value=101):
            self.assertIsNone(cache.get())
        # Monotonic age also bounds the lifetime when the wall clock stops.
        with patch('dashboard_cache.time.time',return_value=now), patch('dashboard_cache.time.monotonic',return_value=100+rt.SNAPSHOT_STALE_S+1):
            self.assertIsNone(cache.get())
        # A backward wall-clock jump cannot make a future snapshot valid.
        with patch('dashboard_cache.time.time',return_value=now-rt.FUTURE_TOLERANCE_S-1), patch('dashboard_cache.time.monotonic',return_value=101):
            self.assertIsNone(cache.get())
        rows=[{'id':'old','status':'out','kind':'historical','archived_at':100},{'id':'new','status':'out','kind':'regular'}]
        gaps=product_gaps(rows)
        self.assertEqual((gaps['classified_total'],gaps['fallback_out_total'],gaps['archived_total'],gaps['missing_specs_total']),(2,2,1,2))

if __name__=='__main__':unittest.main()
