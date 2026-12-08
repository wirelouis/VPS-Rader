import json
import unittest
from pathlib import Path
import catalog_quality as cq
import discovery
from registry import hosts_for

class ExpansionTests(unittest.TestCase):
    def test_seeds_exact_and_archives_separate(self):
        rows=json.loads((Path(__file__).parent/'data/promotion-catalog.json').read_text())
        self.assertEqual(len(rows),len({r['id'] for r in rows}))
        for r in rows:
            self.assertTrue(cq.is_special(cq.normalize(r)),r['id'])
            self.assertFalse(r.get('price'),r['id'])
            if r.get('url'):
                self.assertEqual(discovery.product_link(r['url'],r['merchant'],hosts_for(r['merchant']))[0],r['id'])
            else:
                self.assertEqual(r['kind'],'historical')
                self.assertFalse(r['pid'])
                self.assertTrue(r['promotion_offer']['conditions'])
    def test_campaign_no_stock_or_current_price(self):
        html='<div><h3>BF-26-STOR-VPS-1</h3><p>$39/year</p><a href="https://app.cloudcone.com/vps/548/create?token=bf-26-stor-vps-1">Buy Now</a></div>'
        rows=discovery.promotion_catalog(html,'https://hello.cloudcone.com/bf-2026-storage-vps-sale/','cloudcone',hosts_for('cloudcone'))
        self.assertEqual(len(rows),1)
        r,state=rows[0]
        self.assertEqual(state,'unknown')
        self.assertNotIn('price',r)
        self.assertEqual(r['promotion_offer']['published_price'],'$39/year')
        self.assertTrue(cq.is_special(r))
        self.assertFalse(discovery.promotion_catalog(html.replace('bf-26-stor-vps-1','regular').replace('BF-26-STOR-VPS-1','Regular'),'https://hello.cloudcone.com/bf-2026-storage-vps-sale/','cloudcone',hosts_for('cloudcone')))
    def test_rules_and_negative_evidence(self):
        self.assertTrue(cq.is_special(cq.normalize({'id':'panstar:1','merchant':'panstar','name':'DEPro Festival'})))
        self.assertFalse(cq.is_special(cq.normalize({'id':'panstar:2','merchant':'panstar','name':'DEPro'})))
        r=cq.normalize({'id':'bwh:999','merchant':'bwh','name':'SPECIAL 10G KVM PROMO V5 - US','category':'gd#8','kind':'special'})
        self.assertFalse(cq.is_special(r))
        r.pop('category')
        self.assertFalse(cq.is_special(cq.normalize(r)))

    def test_matrix_and_saltyfish_independent_models(self):
        for merchant,name in [('matrixidc','Q2 - LA - 活动款'),('saltyfish','FRA.E2.BF2023')]:
            self.assertTrue(cq.is_special(cq.normalize({'id':merchant+':sample','merchant':merchant,'name':name})))
        self.assertFalse(cq.is_special(cq.normalize({'id':'matrixidc:sample','merchant':'matrixidc','name':'Q2 - LA - 标准款'})))
        self.assertFalse(cq.is_special(cq.normalize({'id':'saltyfish:sample','merchant':'saltyfish','name':'FRA.E2.Nano'})))

    def test_saltyfish_exact_pids(self):
        for pid,name in [('114','SJC.E1.NANO'),('116','SJC.P1.NANO'),('117','FRA.P1.NANO'),('148','FRA.E2.BF2023'),('152','FRA.E2.NANO')]:
            self.assertTrue(cq.is_special(cq.normalize({'id':'saltyfish:'+pid,'pid':pid,'merchant':'saltyfish','name':name})))
        self.assertFalse(cq.is_special(cq.normalize({'id':'saltyfish:987','pid':'987','merchant':'saltyfish','name':'FRA.P1.NANO'})))

    def test_666_archive_only_merge_unique_annual_exact_quote(self):
        import app, tempfile, time
        from gap_review import reconcile_666_campaigns
        old=app.DB
        try:
            with tempfile.TemporaryDirectory() as d:
                app.DB=d+'/radar.db';app.init();e=app.ENGINE;now=int(time.time())
                archive='666clouds:archive:shop-233-annual'
                item={'id':'666clouds:upstream:fixture-233','merchant':'666clouds','name':'美国双向4837优化 - 年付特价 1核1G','pid':'','region':'US','price':'CNY 199/year','url':'https://666clouds.com/shop/233?planSubId=987654&cycle=annually'}
                upstream='666clouds:fixture-233'
                with app.db(write=True) as c:
                    e.ingest(c,'stockping',item,upstream,'out',now,now,record_quote=True)
                    c.execute('INSERT INTO subs VALUES(?,?)',(42,archive))
                    good=[({},item,upstream)]
                    seen={item['id']}
                    self.assertEqual(reconcile_666_campaigns(e,c,'stockping',[({},dict(item,price='CNY 299/year'),upstream)],seen,now),0)
                    self.assertEqual(reconcile_666_campaigns(e,c,'stockping',good+good,seen,now),0)
                    self.assertEqual(reconcile_666_campaigns(e,c,'stockping',good,seen,now),1)
                    self.assertIsNone(c.execute('SELECT id FROM products WHERE id=?',(archive,)).fetchone())
                    self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],item['id'])
                    self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)
        finally:app.DB=old

    def test_flawless_campaign_slug_metadata_only(self):
        url='https://panel.flawlessnode.com/products/LAX/2026-Summer-Plus-Special-1'
        self.assertEqual(discovery.product_link(url+'/checkout','flawlessnode',hosts_for('flawlessnode'))[0],'flawlessnode:official:lax:2026-summer-plus-special-1')
        html='<div><h3>Summer Plus Special 1</h3><p>$49/year</p><a href="'+url+'">Buy Now</a></div>'
        rows=discovery.promotion_catalog(html,'https://www.flawlessnode.com/summer-special-2026/','flawlessnode',hosts_for('flawlessnode'))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][1],'unknown')
        self.assertFalse(rows[0][0].get('price'))
        self.assertFalse(discovery.product_link('https://panel.flawlessnode.com/products/LAX','flawlessnode',hosts_for('flawlessnode')))

    def test_history_discovers_metadata_without_replaying_inventory(self):
        import app, tempfile, time
        from inventory import Aggregate
        old=app.DB
        try:
            with tempfile.TemporaryDirectory() as d:
                app.DB=d+'/radar.db';app.init();e=app.ENGINE;now=int(time.time())
                a=Aggregate(e,'stockping','https://example.invalid',60)
                event={'type':'restock','ts':now-86400,'product':{'id':'fixture-limited','merchant':'panstar','name':'Black Friday Special VPS','price':'USD 19/year','region':'DE'}}
                with app.db(write=True) as c:
                    self.assertTrue(a.safe_promotion_event(c,event,now))
                    self.assertFalse(a.safe_promotion_event(c,event,now))
                    self.assertFalse(a.safe_promotion_event(c,dict(event,product=dict(event['product'],id='fixture-regular',name='Regular VPS')),now))
                    self.assertFalse(a.safe_promotion_event(c,dict(event,ts=now+900,product=dict(event['product'],id='fixture-future')),now))
                    for table in ('observations','quotes','events','outbox'):
                        self.assertEqual(c.execute('SELECT count(*) FROM '+table).fetchone()[0],0,table)
                p=next(p for p in e.products() if p['id']=='panstar:upstream:fixture-limited')
                self.assertTrue(p['is_special']);self.assertFalse(p['stock_verified']);self.assertEqual(p['status'],'out')
                self.assertFalse(p.get('price'))
                self.assertEqual(p['promotion_offer']['published_price'],'USD 19/year')
        finally:app.DB=old

    def test_reviewed_vmrack_archives_upgrade_without_live_claims(self):
        import app,tempfile
        from radar_contract import resolve_alias
        old=app.DB
        try:
            with tempfile.TemporaryDirectory() as d:
                app.DB=d+'/radar.db';app.init()
                for origin,target in [('vmrack:archive:l3.vps.1c1g.base-($35/year)','vmrack:2028671814398201856'),('vmrack:archive:l3-community-49-year','vmrack:2028678192760225792')]:
                    with app.db(write=True) as c:
                        self.assertEqual(resolve_alias(c,origin),target)
                        self.assertIsNone(c.execute('SELECT id FROM products WHERE id=?',(origin,)).fetchone())
                        p=json.loads(c.execute('SELECT payload FROM products WHERE id=?',(target,)).fetchone()[0])
                        self.assertTrue(p['is_special']);self.assertFalse(p.get('price'))
                        self.assertTrue(p['promotion_offer']['published_price'])
                        self.assertIsNone(c.execute('SELECT product FROM observations WHERE product=?',(target,)).fetchone())
                self.assertEqual(len([p for p in app.ENGINE.products(merchant='vmrack') if p.get('pid') in ('2028671814398201856','2028678192760225792')]),2)
                app.init()
                with app.db() as c:self.assertEqual(c.execute("SELECT count(*) FROM products WHERE id IN ('vmrack:archive:l3.vps.1c1g.base-($35/year)','vmrack:archive:l3-community-49-year')").fetchone()[0],0)
        finally:app.DB=old


    def test_aggregate_first_reverse_labels(self):
        positives=[
            ('panstar','663','DE Pro DEPro Festival','p21'),
            ('panstar','760','HK Pro HKPro Festival','p34'),
            ('flawlessnode','12','Plus 特殊款 1','LAX'),
            ('flawlessnode','33','Basic 特殊款 1','LAX'),
            ('flawlessnode','34','Pro 特殊款 1 v2','LAX'),
            ('vps','231','Frankfurt Nano KVM Nano FRA BF2023','frankfurt-nano-kvm-vps'),
            ('vps','232','Amsterdam Nano KVM Nano AMS BF2023','amsterdam-nano-kvm-vps'),
            ('vps','256','Amsterdam Nano KVM Nano AMS BF2024','amsterdam-nano-kvm-vps'),
            ('vps','257','Frankfurt Nano KVM Nano FRA BF2024','frankfurt-nano-kvm-vps'),
            ('vps','278','Amsterdam Nano KVM Nano AMS BF2025','amsterdam-nano-kvm-vps'),
            ('vps','279','Frankfurt Nano KVM Nano FRA BF2025','frankfurt-nano-kvm-vps'),
            ('ppflight','','US.LAX02 边角料（集邮者套餐）','SCRAP'),
        ]
        for merchant,pid,name,category in positives:
            p={'id':merchant+':'+(pid or 'fixture'),'merchant':merchant,'pid':pid,'name':name,'category':category,'status':'out','stock_verified':True,'observed':123}
            q=cq.classify_promotion(p)
            self.assertTrue(q['is_special'],name)
            for k,v in p.items():self.assertEqual(q[k],v)
        for merchant,name,category in [('panstar','DE Pro DEPro Starter','p21'),('flawlessnode','流量型 Pro 2XS','LAX'),('vps','Tokyo EPYC Flash Gen 2','tokyo-performance-kvm-vps-gen-2'),('vps','Frankfurt Nano KVM Nano','frankfurt-nano-kvm-vps'),('novixlink','加拿大Beanfield家宽 YYZ-BF Lite 轻量版',''),('ppflight','US.LAX02 边角料套餐','SCRAP'),('zouter','JP BGP Global - Standard','日本 经典通用型')]:
            self.assertFalse(cq.is_special(cq.normalize({'id':merchant+':test','merchant':merchant,'name':name,'category':category})),name)

    def test_aggregate_first_policy(self):
        from registry import REGISTRY
        for merchant in ('akkocloud','gomami','greencloud','saltyfish','bytevirt','vps'):
            self.assertTrue(REGISTRY[merchant]['gap_disabled'])
        self.assertFalse(REGISTRY['bwh'].get('gap_disabled',False))
        self.assertFalse(REGISTRY['flawlessnode'].get('promotion_pages'))
        self.assertFalse(REGISTRY['flawlessnode']['pages'])
        self.assertTrue(REGISTRY['vps']['metadata_only'])
        self.assertTrue(REGISTRY['ppflight']['official_stock'])

    def test_reviewed_panstar_alias_uses_aggregate_only(self):
        import app,tempfile,time
        from gap_review import reconcile_reviewed_archives
        old_db=app.DB
        try:
            with tempfile.TemporaryDirectory() as d:
                app.DB=d+'/radar.db';app.init();e=app.ENGINE;now=int(time.time())
                archive='panstar:archive:depro-festival-2026'
                item={'id':'panstar:663','merchant':'panstar','pid':'663','name':'DE Pro DEPro Festival','category':'p21','region':'DE','price':'USD 47.88/year'}
                with app.db(write=True) as c:
                    e.ingest(c,'stockping',item,'panstar:663','out',now,now,notify=False)
                    target=c.execute("SELECT product FROM source_ids WHERE source='stockping' AND upstream='panstar:663'").fetchone()[0]
                    c.execute('INSERT INTO subs VALUES(?,?)',(42,archive))
                    c.execute('INSERT INTO account_favorites VALUES(?,?)',(42,archive))
                    wrong=dict(item,pid='664')
                    self.assertIsNone(cq.reviewed_archive_id(wrong))
                    self.assertEqual(reconcile_reviewed_archives(e,c,'stockping',[({},item,'panstar:663')]*2,{target},now),0)
                    before=tuple(c.execute('SELECT * FROM observations WHERE product=?',(target,)).fetchone())
                    good=[({},item,'panstar:663')]
                    self.assertEqual(reconcile_reviewed_archives(e,c,'stockping',good,{target},now),1)
                    self.assertEqual(reconcile_reviewed_archives(e,c,'stockping',good,{target},now),0)
                    self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],target)
                    self.assertEqual(c.execute('SELECT product FROM account_favorites WHERE chat=42').fetchone()[0],target)
                    self.assertEqual(tuple(c.execute('SELECT * FROM observations WHERE product=?',(target,)).fetchone()),before)
                    self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)
                    self.assertEqual(c.execute('SELECT count(*) FROM outbox').fetchone()[0],0)
                    self.assertFalse(c.execute('SELECT 1 FROM products WHERE id=?',(archive,)).fetchone())
                app.init()
                with app.db() as c:self.assertFalse(c.execute('SELECT 1 FROM products WHERE id=?',(archive,)).fetchone())
        finally:app.DB=old_db
