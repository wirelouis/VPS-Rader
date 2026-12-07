import time,tempfile,unittest,json
from unittest.mock import patch
import app,inventory,discovery,cubecloud,catalog_display
class GapRepairs(unittest.TestCase):
    def test_offline_reason_and_no_fabrication(self):
        with tempfile.TemporaryDirectory() as d,patch.object(app,'DB',d+'/test.db'):
            app.init();e=app.ENGINE;now=int(time.time())
            row=dict(id='datawave:upstream:sample',merchant='datawave',name='Test',kind='regular',specs='1 vCPU',pid='')
            with app.db(write=True) as c:
                e.ingest(c,'stockping',row,'sample','out',now-1,now)
                e.ingest(c,'stockping',row,'sample','unknown',None,now,check_reason='offline')
            p=next(p for p in app.products() if p['id']==row['id'])
            gap=app.product_gaps([p],e)
            self.assertEqual(gap['pending_total'],1)
            self.assertEqual(gap['pending_by_reason'],{'upstream_merchant_offline':1})
            self.assertEqual(p['status'],'unknown')
            self.assertEqual(gap['pending_products'][0]['source_bindings'][0]['upstream_id'],'sample')
            self.assertEqual(gap['missing_specs'][0]['raw_configuration']['specs'],'1 vCPU')
            with app.db(write=True) as c:e.ingest(c,'stockping',row,'sample','in',now,now+1)
            self.assertEqual(next(p for p in app.products() if p['id']==row['id'])['status'],'in')
    def test_explicit_resource_cells(self):
        typed=catalog_display.explicit_spec_fields([['vCPU','2 vCore'],['内存','1GB DDR4'],['系统盘','30GB NVMe'],['月流量','400GB'],['带宽','50Mbps']])
        self.assertEqual(typed,{'cpu':2,'ram_mb':1024,'disk_gb':30,'disk_type':'NVMe','traffic_gb':400,'port_mbps':50})
        typed=catalog_display.explicit_spec_fields([['带宽','300 Mbps（共享端口）'],['流量','600 GB / 月 双向，耗尽后限速 1 Mbps']])
        self.assertEqual((typed['port_mbps'],typed['traffic_gb']),(300,600))
    def test_cubecloud_live_shape(self):
        plan={'pid':92,'name':'香港CN2 GIA - 1G','stock':'有货','url':'https://www.cubecloud.net/store/hk-pro/1g','specs':[['vCPU','2 vCore'],['内存','1GB DDR4'],['系统盘','30GB NVMe'],['月流量','400GB'],['带宽','50Mbps']]}
        raw={'regions':[{'label':'香港','tiers':[{'label':'香港 Pro','plans':[plan]}]}]}
        rows=cubecloud.parse_catalogue('<script id="cc-deploy" type="application/json">'+json.dumps(raw,ensure_ascii=False)+'</script>')
        item,_,st=rows[0]
        self.assertEqual(st,'in');self.assertEqual(item['spec_structured']['ram_mb'],1024);self.assertEqual(item['spec_structured']['port_mbps'],50)
        self.assertTrue(item['url'].endswith('/hk-pro/1g'))
    def test_ovh_exact_plan_join(self):
        plan={'product':'model-x'}
        products={'model-x':{'blobs':{'technical':{'cpu':{'cores':2},'memory':{'size':4},'storage':{'disks':[{'capacity':40,'interface':'NVMe','technology':'SSD'}]},'bandwidth':{'level':500,'unlimited':True}}}}}
        self.assertEqual(discovery.ovh_plan_specs(plan,products,'gra'),{'cpu':2,'ram_mb':4096,'disk_gb':40,'port_mbps':500,'disk_type':'NVMe','traffic_unlimited':True})
        self.assertNotIn('traffic_unlimited',discovery.ovh_plan_specs(plan,products,'ap-southeast-sgp'))
        self.assertEqual(discovery.ovh_plan_specs({'product':'unknown'},products,'gra'),{})
    def test_archive_separate_but_not_deleted(self):
        row={'id':'ppflight:archive:lift-s3','merchant':'ppflight','name':'LIFT S3','kind':'regular','status':'unknown'}
        d=app.product_gaps([row]);self.assertEqual((d['pending_total'],d['pending_active'],d['pending_historical']),(1,0,1))

    def test_digitalvirt_single_pid_card(self):
        html='<div><div>JP-L1-1C1G</div><div>核心 1核（EPYC） 内存 1GB 系统盘 20G NVMe 峰值 1Gbps 流量包 1000G/月</div><a href="/cart.php?a=add&pid=42">立即订购</a></div>'
        rows,_=discovery.parse_catalog(html,'https://www.digitalvirt.com/store/jp-vps-lite','digitalvirt',{'www.digitalvirt.com'})
        item,state=rows[0]
        self.assertEqual(item['name'],'JP-L1-1C1G');self.assertEqual(state,'unknown')
        self.assertEqual(item['spec_structured']['disk_gb'],20)
        self.assertEqual(item['spec_structured']['port_mbps'],1000)
        self.assertEqual(item['spec_structured']['traffic_gb'],1000)
    def test_unlimited_monthly_transfer(self):
        self.assertTrue(catalog_display.product_specs({'specs':'Unlimited Monthly Transfer / 10Mbps Port Speed'})['traffic_unlimited'])

    def test_dedione_exact_configuration_redirect(self):
        u='https://dedione.com/store/special-vps-plans/20250927-kc-special-2099'
        key=discovery.product_link(u,'dedione',{'dedione.com'})[0]
        h='<h1>Configure</h1><h2>Special VPS Plans - 20250927-KC-Special-20.99</h2><h3>Configure Server</h3><h3>Configuration Summary</h3><form id="frmConfigureProduct"></form>'
        dest='https://dedione.com/cart.php?a=confproduct&i=0'
        self.assertEqual(discovery.detail_state(h,dest,'dedione',key,{'dedione.com'},u,'20250927-KC-Special-20.99'),'in')
        self.assertEqual(discovery.detail_state(h,dest,'dedione',key,{'dedione.com'},u,'Other VPS'),'unknown')
        self.assertEqual(discovery.detail_state(h.replace('<form id="frmConfigureProduct"></form>',''),dest,'dedione',key,{'dedione.com'},u,'20250927-KC-Special-20.99'),'unknown')

    def test_legacy_supplement_positional_specs(self):
        old={'id':'nosla:buhuole:legacy','merchant':'nosla','name':'Sample','specs':'1 vCPU · 1.5 GB · 15 GB NVMe','traffic':'300 Mbps / 600 GB/月（双向）','spec_structured':{'cpu':1,'disk_gb':15,'port_mbps':300,'traffic_gb':600,'disk_type':'NVMe'}}
        s=catalog_display.product_specs(old)
        self.assertEqual((s['cpu'],s['ram_mb'],s['disk_gb'],s['bandwidth_mbps'],s['traffic_gb']),(1,1536,15,300,600))
        old.update(id='vmrack:buhuole:legacy',merchant='vmrack',name='L3.VPS.DC2.2C2G.Base',specs='2 vCPU · 2 GB · 20 GB',traffic='500 Mbps / 1 TB/月',spec_structured={'cpu':2,'ram_mb':2048,'port_mbps':500,'traffic_gb':1024})
        s=catalog_display.product_specs(old)
        self.assertEqual((s['cpu'],s['ram_mb'],s['disk_gb']),(2,2048,20))
        old['specs']='2 vCPU · 2 GB · 20 GB · 1 TB'
        self.assertIsNone(catalog_display.product_specs(old)['disk_gb'])
        old.update(id='other:official:legacy',merchant='other',name='Sample',specs='2 vCPU · 2 GB · 20 GB',spec_structured={})
        self.assertIsNone(catalog_display.product_specs(old)['disk_gb'])


    def test_spartanhost_positional_spec_and_slash_speed(self):
        from catalog_display import product_specs
        s=product_specs({'merchant':'spartanhost','id':'spartanhost:317','specs':'1 vCPU · 1024MB · 25GB Raid NVMe SSD Storage','traffic':'10Gb/s / 2TB'})
        self.assertEqual(tuple(s[k] for k in ('cpu','ram_mb','disk_gb','bandwidth_mbps','traffic_gb')),(1,1024,25,10000,2048))

    def test_unmetered_monthly_transfer(self):
        from catalog_display import product_specs
        self.assertTrue(product_specs({'merchant':'dedione','specs':'Unmetered Monthly Transfer'})['traffic_unlimited'])

    def test_hostdare_reference_exact_identity_and_conflict(self):
        from catalog_display import product_specs
        p={'merchant':'hostdare','id':'hostdare:official:camd1','name':'CAMD1','url':'https://bill.hostdare.com/store/premium-china-optimized-amd-kvm-vps-usa/camd1'}
        s=product_specs(p)
        self.assertEqual(tuple(s[k] for k in ('cpu','ram_mb','disk_gb','bandwidth_mbps','traffic_gb')),(1,1024,25,50,500))
        self.assertIsNone(product_specs(dict(p,url='https://bill.hostdare.com/store/unrelated/camd1'))['cpu'])
        self.assertIsNone(product_specs(dict(p,specs='2 vCPU'))['ram_mb'])
        self.assertIsNone(product_specs(dict(p,pid='178'))['cpu'])

    def test_ovh_2027_regional_quota_only(self):
        from catalog_display import product_specs
        p={'merchant':'ovh','id':'ovh:official:example','region':'SG','specs':'vps-2027-model3'}
        self.assertEqual(product_specs(p)['traffic_gb'],1024)
        self.assertIsNone(product_specs(dict(p,specs='vps-2025-model3'))['traffic_gb'])
        self.assertIsNone(product_specs(dict(p,region='FR'))['traffic_gb'])


    def test_exact_marketing_metadata_does_not_touch_stock(self):
        html='<a href="https://vps.hosting/?action=add&amp;cmd=cart&amp;id=148">NRT Starter 2 CPU cores 1 GB memory 20 GB NVMe 1 TB transfer 1 Gbps port</a>'
        rows=discovery.official_metadata_rows(html,'https://v.ps/locations/tokyo/','vps',{'v.ps','vps.hosting'})
        self.assertEqual(rows,{'vps:148':dict(cpu=2,ram_mb=1024,disk_gb=20,port_mbps=1000,traffic_gb=1024)})
        with tempfile.TemporaryDirectory() as d,patch.object(app,'DB',d+'/test.db'):
            app.init();e=app.ENGINE;now=int(time.time())
            row=dict(id='vps:148',merchant='vps',name='NRT Starter',kind='regular',pid='148',specs='2C1G20GB',traffic='1TB')
            with app.db(write=True) as c:
                e.ingest(c,'stockping',row,'test-vps-148','out',now-1,now)
                self.assertEqual(discovery.apply_official_metadata(c,'vps',rows,'https://v.ps/locations/tokyo/',now),1)
                self.assertEqual(discovery.apply_official_metadata(c,'vps',{'vps:999999':rows['vps:148']},'https://v.ps/locations/tokyo/',now),0)
            p=next(p for p in app.products() if p['id']==row['id'])
            self.assertEqual(catalog_display.product_specs(p)['bandwidth_mbps'],1000)
            self.assertEqual(p['status'],'out')

    def test_spartan_marketing_row_metadata(self):
        html='<div><p>1024MB Memory / 25GB NVMe Disk Space / 2000GB Transfer @ 10Gb/s / 1 vCore Processor</p><a href="https://billing.spartanhost.net/cart.php?a=add&amp;pid=317">Dallas</a></div>'
        rows=discovery.official_metadata_rows(html,'https://spartanhost.org/vps','spartanhost',{'spartanhost.org','billing.spartanhost.net'})
        self.assertEqual(rows['spartanhost:317']['ram_mb'],1024)
        self.assertEqual(rows['spartanhost:317']['traffic_gb'],2000)
        self.assertEqual(rows['spartanhost:317']['port_mbps'],10000)

    def test_transfer_and_at_speed_distinguished(self):
        s=catalog_display.product_specs({'specs':'2000GB Transfer @ 10Gb/s'})
        self.assertEqual(s['traffic_gb'],2000)
        self.assertEqual(s['bandwidth_mbps'],10000)
        self.assertEqual(catalog_display.product_specs({'traffic':'@ 1TB/月'})['traffic_gb'],1024)

    def test_researched_exact_identity_reference_only(self):
        p=dict(id='bwh:154',merchant='bwh',pid='154',name='SAKURABOX',status='unknown')
        s=catalog_display.product_specs(p)
        self.assertEqual((s['ram_mb'],s['disk_gb'],s['bandwidth_mbps']),(1024,30,1000))
        self.assertIsNone(catalog_display.product_specs(p,include_reference=False)['bandwidth_mbps'])
        self.assertIsNone(catalog_display.product_specs(dict(p,pid='155'))['bandwidth_mbps'])
        self.assertIsNone(catalog_display.product_specs(dict(p,specs='2 vCPU'))['bandwidth_mbps'])
        self.assertEqual(p['status'],'unknown')
    def test_missing_limited_identity_policy_never_counts_as_live(self):
        with tempfile.TemporaryDirectory() as d,patch.object(app,'DB',d+'/test.db'):
            app.init();e=app.ENGINE;now=int(time.time())
            row=dict(id='ppflight:archive:policy-test',merchant='ppflight',name='Test limited',kind='historical',pid='',url='')
            direct=dict(row,id='bwh:987654',merchant='bwh',pid='987654',kind='special',url='https://bandwagonhost.com/cart.php?a=add&pid=987654')
            with app.db(write=True) as c:
                e.ingest(c,'catalog',row,row['id'],'unknown',None,now)
                e.ingest(c,'catalog',direct,direct['id'],'unknown',None,now)
            products={p['id']:p for p in e.products()}
            a,b=products[row['id']],products[direct['id']]
            self.assertEqual(a['availability_policy'],'assumed_out')
            self.assertEqual(a['status'],'unknown')
            self.assertEqual(b['availability_policy'],'')
            gaps=app.product_gaps([a,b],e)
            self.assertEqual((gaps['pending_total'],gaps['pending_actionable'],gaps['assumed_out_total']),(2,1,1))
            with app.db(write=True) as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM observations WHERE product=?',(row['id'],)).fetchone()[0],0)
    def test_access_denial_shared_cooldown(self):
        class Client:
            def __init__(self):self.calls=[]
            def get(self,url,*a,**kw):
                self.calls.append(url)
                if 'dmit.io' in url:raise inventory.FetchError('HTTP 403')
                return (200,{},b'OK',url)
        client=Client();e=inventory.Engine(app,client)
        for url in ('https://www.dmit.io/','https://www.dmit.io/cart.php?a=add&pid=179'):
            with self.assertRaisesRegex(inventory.FetchError,'HTTP 403'):
                e.merchant_get('dmit',url)
        self.assertEqual(e.merchant_get('bwh','https://bandwagonhost.com/')[0],200)
        self.assertEqual(len(client.calls),2)
