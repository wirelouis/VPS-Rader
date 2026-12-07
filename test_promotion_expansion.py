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
