import unittest,catalog_display as d,features
class PresentationTests(unittest.TestCase):
    def check(self,spec,traffic='',**expect):
        p=d.decorate({'id':'keep:1','name':'Plan A','specs':spec,'traffic':traffic,'status':'out','route':'p15'})
        self.assertEqual(p['id'],'keep:1');self.assertEqual(p['status'],'out');self.assertEqual(p['specs'],spec)
        for k,v in expect.items():self.assertEqual(p['display']['specs'][k],v,(k,spec,p['display']['specs']))
        self.assertEqual(p['display']['route_labels'],[])
    def test_compact(self):
        self.check('1C1G15GB 1Gbps@1TB/月','1000 Mbps · 1024 GB/月',cpu=1,ram_mb=1024,disk_gb=15,traffic_gb=1024,bandwidth_mbps=1000)
        self.check('1C / 512MB / 10GB','500GB',cpu=1,ram_mb=512,disk_gb=10,traffic_gb=500)
        self.check('12C64G1.25TB 10Gbps@15TB/月','10000 Mbps · 15360 GB/月',cpu=12,ram_mb=65536,disk_gb=1280,traffic_gb=15360,bandwidth_mbps=10000)
    def test_long_descriptions(self):
        self.check('4 vCPU / 8192 MB RAM / 20 GB disk / 1000 Mbps','Unlimited',cpu=4,ram_mb=8192,disk_gb=20,bandwidth_mbps=1000,traffic_unlimited=True)
        self.check('2GB DDR4 RAM / 1 CPU Core @ 3.9Ghz+ / 40GB NVME Storage / 1 IPv4 / 1000Mbit Unmetered BW','',cpu=1,ram_mb=2048,disk_gb=40,disk_type='NVMe',bandwidth_mbps=1000,traffic_unlimited=True)
        self.check('8 CPU vCores / 16GB RAM / 160GB SSD Storage / 200Mbps Unmetered Bandwidth','',cpu=8,ram_mb=16384,disk_gb=160,bandwidth_mbps=200,traffic_unlimited=True)
        self.check('4核 CPU / 4G 内存 / 40G 高性能NVMe固态 硬盘 / 1000Mbps 带宽 / 20000GB 月流量','',cpu=4,ram_mb=4096,disk_gb=40,traffic_gb=20000,bandwidth_mbps=1000)
        self.check('6 vCPU / 10 GiB / 100 GiB SSD / 1 个 IPv4','60Mbps / 3000GB 双向合计',cpu=6,ram_mb=10240,disk_gb=100,traffic_gb=3000,bandwidth_mbps=60,traffic_direction='both')
    def test_dedirock_reference(self):
        # DediRock public format and reference-page fixture; not an inventory adapter.
        self.check('10 GB SSD Storage / 1 GB RAM Memory / 1 vCPU Core / 1 TB Bandwidth / 1 Gbp/s Connection / 1 IPv4 Address','',cpu=1,ram_mb=1024,disk_gb=10,disk_type='SSD',traffic_gb=1024,bandwidth_mbps=1000)
        self.check('1 GB RAM / 1x vCore CPU / 20 GB SSD / 750 GB Bandwidth / 1 Gbp/s connection','',cpu=1,ram_mb=1024,disk_gb=20,traffic_gb=750,bandwidth_mbps=1000)
    def test_unknown_conflict(self):
        self.check('vps-2027-model1','',cpu=None,ram_mb=None,disk_gb=None,traffic_gb=None,traffic_unlimited=False)
        self.check('2C2G20GB 1Gbps@1TB/月','500 Mbps · 2048 GB/月',cpu=2,traffic_gb=None,bandwidth_mbps=None)
        self.check('E3-1230 16G1024GB HDD 20Mbps','20 Mbps',cpu=None,ram_mb=None,traffic_gb=None,bandwidth_mbps=20)
    def test_merchant_specific_metadata(self):
        raw='SPECIAL 1280G KVM PROMO V5 - CN2 GIA ECOMMERCE HIBW 15T Los Angeles Digital Realty LAX10'
        p=d.decorate({'merchant':'bwh','name':raw,'region':'US-LAX'})
        self.assertEqual(p['name'],raw)
        self.assertEqual(p['display']['name'],'SPECIAL 1280G · V5 · CN2 GIA ECOMMERCE HIBW 15T LAX10')
        p=d.decorate({'merchant':'saltyfish','name':'fra.p1.mini','route':'fra-premium'})
        self.assertEqual(p['display']['route_labels'],['CN2 GIA'])
        self.assertEqual(d.decorate({'merchant':'other','name':'Premium','route':'fra-premium'})['display']['route_labels'],[])
    def test_network_region(self):
        p=d.decorate({'merchant':'ppflight','name':'US.LAX02 LIFT S3','route':'CN2-GIA/CUGVIP/CMIN2','region':'US-LAX'})
        self.assertEqual(p['display']['route_labels'],['CN2 GIA','CMIN2','CUGVIP','三网优化'])
        self.assertEqual(p['display']['country'],'US')
        self.assertTrue(features.match({'route':['cn2 gia']},p))
        self.assertEqual(d.route_labels('Standard','premium-kvm-sale','gd#8'),())
        self.assertEqual(d.route_labels('US.LA.9929.Pro','AS9929',''),('9929',))
        self.assertEqual(d.route_labels('CN2-GT','CN2 GT',''),('CN2 GT',))
        self.assertEqual(d.location_for('JP','TYO','Plan'),('JP','东京','JP-TYO'))
        self.assertEqual(d.location_for('EU-WEST-LZ-BRU','','Plan'),('BE','布鲁塞尔','BE-BRU'))
        self.assertEqual(d.location_for('','','Plan'),('','',''))

class LocationFamilyTests(unittest.TestCase):
    def test_greencloud_codes_are_merchant_scoped(self):
        import catalog_display as d,features
        for name,code in [('BudgetKVMTX-2','US-DAL'),('EPYCVDSSGDC2-1','SG'),('EPYCIL2-2','US-CHI'),('RyzenKVMJP-5 (Softbank)','JP-TYO'),('BudgetKVMCUK-2','UK-COV'),('EPYCVDSCA-2','')]:
            self.assertEqual(d.decorate({'merchant':'greencloud','name':name})['display']['location_code'],code)
        self.assertEqual(d.decorate({'merchant':'other','name':'BudgetKVMTX-2'})['display']['location_code'],'')
        self.assertEqual(d.decorate({'merchant':'greencloud','name':'BudgetKVMTX-2','region':'HK'})['display']['location_code'],'HK')
        self.assertTrue(features.match({'region':['us-dal']},{'merchant':'greencloud','name':'BudgetKVMTX-2'}))

class BundledAssetsTests(unittest.TestCase):
    def test_local_assets(self):
        import brand_assets,registry
        m=brand_assets.manifest()
        self.assertGreaterEqual(len(set(m['brands']) & set(registry.REGISTRY)),len(registry.REGISTRY)-2)
        self.assertEqual(len(m['flags']),43)
        for key in ('bwh','dmit','greencloud','saltyfish','ppflight','vmiss'):
            self.assertTrue(brand_assets.icon('brands',key).startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertIsNone(brand_assets.icon('brands','../app.py'))
        self.assertTrue(brand_assets.icon('flags','HK'))

class RouteAndLocationCoverageTests(unittest.TestCase):
    def test_tri_families(self):
        for p in ({'merchant':'vmiss','name':'JP.TKY.TRI.Basic'}, {'merchant':'vmiss','name':'US.LA.TRI.Core'}, {'merchant':'vmiss','name':'Basic','category':'us-los-angeles-tri-dc2'}, {'merchant':'ppflight','name':'LIFT S2'}, {'merchant':'ppflight','name':'GLIDE S Founder'}, {'merchant':'other','name':'Plan','route':'CN2-GIA / AS9929 / CMIN2'}, {'merchant':'other','name':'Plan','route':'三网精品'}):
            self.assertIn('三网优化',d.decorate(p)['display']['route_labels'],p)
            self.assertTrue(features.match({'route':['三网优化']},p),p)
        for p in ({'merchant':'other','name':'TRI.Basic'}, {'merchant':'other','name':'LIFT S2'}, {'merchant':'ppflight','name':'GLOBAL S1'}, {'merchant':'other','name':'Plan','route':'CN2 GIA / 9929'}, {'merchant':'dmit','name':'LAX.AS3.T1.TINY'}):
            self.assertFalse(features.match({'route':['三网优化']},p),p)
        self.assertFalse(features.match({'route':['cmi']},{'merchant':'other','route':'CMIN2'}))
        self.assertTrue(features.match({'route':['cn2-gia']},{'merchant':'dmit','name':'LAX.Pro.WEE'}))
    def test_location_fallback(self):
        for p,code in [({'merchant':'vmiss','name':'JP.TKY.TRI.Basic','region':'unknown'},'JP-TYO'),({'merchant':'ppflight','name':'LIFT S2','region':'其他'},'US-LAX'),({'merchant':'greencloud','name':'BudgetKVMTX-2','region':'N/A'},'US-DAL'),({'merchant':'buyvm','name':'LUX RYZEN KVM 1GB'},'LU'),({'merchant':'akile','name':'DE9929-Lite'},'DE'),({'merchant':'other','name':'Plan','url':'https://example.com/store/jp-tokyo-tri/plan'},'JP-TYO')]:
            self.assertEqual(d.decorate(p)['display']['location_code'],code,p)
        self.assertEqual(d.decorate({'merchant':'other','name':'Generic','region':'unknown'})['display']['location'],'')
        self.assertEqual(d.decorate({'merchant':'other','name':'LAX / Tokyo'})['display']['country'],'')

    def test_actual_audit_samples(self):
        samples=[
            ({'merchant':'bytevirt','name':'VPS-512-KVM-TR','route_raw':'vps-tr-kvm'},'TR-IST'),
            ({'merchant':'bytevirt','name':'NAT-4096-KVM-DYNAMICIP','url':'https://bytevirt.com/store/nat-dynamicip-kvm/nat-4096-kvm-tw'},'TW-TPE'),
            ({'merchant':'greencloud','name':'BudgetKVMCA-2'},'CA-YTO'),
            ({'merchant':'vps','name':'Tallinn Cloud KVM Starter'},'EE-TLL'),
            ({'merchant':'aethercloud','name':'New-Jersey Apex'},'US-NJ'),
            ({'merchant':'zgovps','name':'HongKong AMD VPS Starter'},'HK'),
            ({'merchant':'highendnetwork','name':'Seednet.Matcha','url':'https://billing.highendnetwork.com/store/promotion/tpe-seednet-matcha'},'TW-TPE'),
            ({'merchant':'panstar','name':'FR Lite FRL Mini'},'FR'),
            ({'merchant':'zorocloud','name':'ID-BGP-Pro','route':'印尼 BGP'},'ID'),
            ({'merchant':'666clouds','name':'美西原生IP双ISP /CU4837/G口'},'US')]
        for p,code in samples:self.assertEqual(d.decorate(p)['display']['location_code'],code,p)
        self.assertEqual(d.decorate({'merchant':'bwh','name':'THE PLAN'})['display']['location'],'')

class CoverageProfileTests(unittest.TestCase):
    def test_evidence_scoped_families(self):
        examples=[
          ('bwh','The DC9 Plan','',True),
          ('bwh','The DC6 Plan','',False),
          ('bwh','MEGABOX-PRO','',True),
          ('bwh','MINIBOX','',False),
          ('bwh','The Amsterdam Plan','',True),
          ('bwh','The Tokyo Plan v2','',False),
          ('bwh','SPECIAL 40G KVM PROMO V5 - CN2 GIA ECOMMERCE Los Angeles Coresite LA2','',True),
          ('bwh','SPECIAL 40G KVM PROMO V5 - HONG KONG CN2 GIA Hong Kong Equinix HK2','',False),
          ('dmit','LAX.AN5.Pro.MINI','',False),
          ('dmit','LAX.EB.CORONA','',False),
          ('dmit','HKG.AS3.Pro.STARTER','',False),
          ('dmit','TYO.AS3.Pro.TINY','',False),
          ('vmiss','US.LA.TRI.Basic','',True),
          ('vmiss','US.LA.TRI.DC2.Basic','',False),
          ('vmiss','US.LA.9929.Basic','',False),
          ('vmiss','US.LA.CMIN2.Basic','',False),
          ('vmiss','US.LA.CN2.Basic','',False),
          ('datawave','美国 A1 LAX Premium 4T','c57',False),
          ('vmrack','L3.VPS.2C2G.Base','',True),
          ('vmrack','L2.VPS.2C4G.Base','',False),
          ('panstar','DE Pro DEPro.LC Mini','p21',False),
          ('panstar','LAX Premium DC2 LAXPre.DC2 Nano','p36',False),
          ('zgovps','Los Angeles AMD Optimised VPS - Specials - Starter','special-offer',False),
          ('gomami','LAX.Pulse.Nano','lax-pulse',False)]
        for m,n,g,separate in examples:
            p={'merchant':m,'name':n,'category':g}
            labels=d.decorate(p)['display']['route_labels']
            self.assertIn('三网优化',labels,p)
            self.assertEqual('三网各自优化' in labels,separate,p)
            self.assertTrue(features.match({'route':['三网优化']},p),p)
            self.assertEqual(features.match({'route':['三网各自优化']},p),separate,p)
            profile=d.route_profile(p)
            self.assertTrue(profile and profile['sources'],p)
    def test_shared_optimized_not_necessarily_separate(self):
        for text in ('三网CN2 GIA','三网回程9929','三网CMIN2','三网回程优化','电联移优化'):
            p={'merchant':'other','name':'Plan','route':text}
            self.assertTrue(d.route_match('三网优化',p),text)
            self.assertFalse(d.route_match('三网各自优化',p),text)
        p={'merchant':'other','name':'Plan','route':'CN2 GIA / 9929 / CMI2'}
        self.assertTrue(d.route_match('三网优化',p))
        self.assertFalse(d.route_match('三网各自优化',p))
        self.assertTrue(d.route_match('三网各自优化',dict(p,route='电信 CN2 GIA / 联通 9929 / 移动 CMIN2')))
        self.assertTrue(d.route_match('cmin2',p))
        self.assertFalse(d.route_match('cmi',p))
    def test_negative_and_migratable(self):
        for p in [
          {'merchant':'dmit','name':'LAX.AN5.T1.V2C2G'},
          {'merchant':'dmit','name':'HKG.AS3.EB.STARTERv2'},
          {'merchant':'datawave','name':'香港 A1 HK STD 1T'},
          {'merchant':'other','name':'LAX Premium'},
          {'merchant':'other','name':'MegaBox-Pro'},
          {'merchant':'bwh','name':'MINICHICKEN'},
          {'merchant':'bwh','name':'THE CHICKEN'},
          {'merchant':'vmiss','name':'CN.HK.BGP.Basic'},
          {'merchant':'vmiss','name':'JP.OSA.IIJ.Basic'},
          {'merchant':'panstar','name':'LAX Lite LAXLite Mini','category':'p40'},
          {'merchant':'vmrack','name':'L1.VPS.2C2G.Base'},
          {'merchant':'other','name':'Plan','route':'CN2 GIA'},
          {'merchant':'other','name':'Plan','route':'9929'},
          {'merchant':'other','name':'Plan','route':'CN2 GT / 9929 / CMIN2'},
          {'merchant':'other','name':'Plan','route':'CN2 GIA or 9929 or CMIN2'},
          {'merchant':'other','name':'Plan','route':'不保证三网优化'},
          {'merchant':'other','name':'Plan','route':'三网直连'},
          {'merchant':'bwh','name':'SPECIAL 1280G KVM PROMO V5 - CN2 GIA ECOMMERCE HIBW 15T Dubai Equinix DX1','route':'CN2 GIA E','url':'https://bandwagonhost.com/cart.php?a=add&pid=160&configoption%5B17%5D=149'},
          {'merchant':'bwh','name':'SPECIAL 40G KVM PROMO V5 - CN2 GIA ECOMMERCE New York Coresite NY1','route':'CN2 GIA E','url':'https://bandwagonhost.com/cart.php?a=add&pid=160&configoption%5B17%5D=145'}]:
            self.assertFalse(d.route_match('三网优化',p),p)
        p={'merchant':'bwh','name':'CN2 GIA-E 10G'}
        self.assertTrue(d.route_match('三网优化',p))
        self.assertEqual(d.decorate(p)['display']['route_scope'],'selectable')
        p={'merchant':'other','route':'三网直连'}
        self.assertTrue(d.route_match('三网直连',p))
        self.assertFalse(d.route_match('三网优化',p))

    def test_fixed_bwh_plan_location_and_sla_scope(self):
        for name,code in [('MEGABOX-PRO','US-LAX'),('MINIBOX','US-LAX'),('MINICHICKEN','US-FMT'),('SAKURABOX','JP-TYO'),('40G KVM - PROMO Fremont Hurricane fmt2','US-FMT'),('SPECIAL 40G KVM PROMO V5 - CN2 GIA ECOMMERCE Dubai Equinix DX1','AE-DXB')]:
            self.assertEqual(d.decorate({'merchant':'bwh','name':name})['display']['location_code'],code,name)
        p={'merchant':'bwh','name':'40G KVM - ECOMMERCE SLA LOS ANGELES Los Angeles Coresite LA2'}
        self.assertEqual(d.route_profile(p)['id'],'bwh-sla')
        self.assertTrue(d.route_match('三网优化',p))
        self.assertFalse(d.route_match('三网各自优化',p))

class MetadataAndRouteFacetTests(unittest.TestCase):
    def test_structured_and_price_fallback(self):
        import app
        raw={'id':'aaitr:demo','merchant':'aaitr','name':'Plan','line':'CUII','spec':{'cpu':2,'ram_mb':2048,'disk_gb':40,'port_mbps':1000,'traffic_gb':1024},'price':{'amount':2.2,'currency':'USD','cycle':None,'text':'$2.2'}}
        p=app.normalize(raw);s=d.decorate(p)['display']['specs']
        self.assertEqual(p['price'],'$2.2');self.assertEqual((s['cpu'],s['ram_mb'],s['disk_gb'],s['bandwidth_mbps'],s['traffic_gb']),(2,2048,40,1000,1024))
        self.assertTrue(features.match({'min_cpu':2,'min_ram':2048},p))
        self.assertFalse(features.match({'min_cpu':4},p))
        self.assertTrue(features.match({'route':['9929']},p))
    def test_family_specific_lines(self):
        for m,n,expected,excluded in [
            ('ppflight','US.LAX02 LIFT S3',{'cn2','cn2 gia','9929','cmin2'},set()),
            ('ppflight','US.LAX02 GLIDE S3',{'9929','cmin2'},{'cn2','cn2 gia'}),
            ('datawave','美国 A1 LAX Premium 4T',{'cn2','cn2 gia','9929','cmin2'},set()),
            ('vmiss','US.LA.TRI.Basic',{'cn2','cn2 gia','9929','cmin2'},set()),
            ('gomami','FRA.Pulse.Nano',{'cn2','cn2 gia','9929','cmin2'},set()),
            ('gomami','JPN.Pulse.Mini',{'cn2','cn2 gia','9929','cmin2'},set()),
            ('panstar','LAX Premium LAXPre.LC Mini',{'cn2','9929','cmin2'},set()),
            ('other','Plan',set(),{'cn2','9929','cmin2'})]:
            p={'merchant':m,'name':n};keys=set(d.decorate(p)['display']['route_keys'])
            self.assertTrue(expected<=keys,(p,keys));self.assertFalse(excluded&keys,(p,keys))
            for term in expected:self.assertTrue(features.match({'route':[term]},p),(p,term))
        for raw,term in [('CUII','9929'),('AS10099','9929'),('CUGVIP','9929'),('AS58807','cmin2'),('CMI2','cmin2'),('CN2GIA9929CMIN2','cn2 gia'),('AS4809','cn2')]:
            self.assertTrue(d.route_match(term,{'route':raw}),(raw,term))
        self.assertFalse(d.route_match('cn2 gia',{'route':'AS4809'}))
        self.assertFalse(d.route_match('cmin2',{'route':'CMI'}))
    def test_links_and_sparse_catalogue(self):
        p={'merchant':'bwh','url':'https://bandwagonhost.com/cart.php?a=add&pid=160&aff=55&configoption%5B17%5D=140','status':'unknown'}
        a=d.decorate(p)['display'];self.assertEqual(a['link_kind'],'product');self.assertIn('configoption%5B17%5D=140',a['product_url']);self.assertNotIn('aff=',a['product_url'])
        p={'merchant':'datawave','name':'Empty','status':'unknown'};a=d.decorate(p)['display']
        self.assertFalse(a['browseable']);self.assertEqual(a['merchant_url'],'https://datawave.sh/console/product/createServer')
        self.assertEqual(d.product_specs({'merchant':'datawave','name':'美国 A1 LAX Premium 4T'})['traffic_gb'],4096)
        self.assertIsNone(d.product_specs({'merchant':'datawave','name':'美国 A1 LAX Premium BF'})['traffic_gb'])
        self.assertTrue(d.decorate(dict(p,status='out'))['display']['browseable'])
        self.assertEqual(d.clean_product_url('https://unrelated.example/?pid=5','bwh'),'')
        self.assertEqual(d.decorate({'merchant':'ppflight','pid':'73'})['display']['product_url'],'https://www.ppflight.com/?pid=73')
