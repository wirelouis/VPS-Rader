"""Special identity is independent of inventory and historical lifecycle."""
import json
import tempfile
import time
import unittest
from unittest.mock import patch
import app
import catalog_quality as cq
import features

class PromotionTests(unittest.TestCase):
    def item(self,merchant,name,category='',kind='unclassified',**kw):
        return dict(id=merchant+':999997',merchant=merchant,name=name,category=category,kind=kind,url='https://example.com/',**kw)
    def test_reviewed_and_explicit(self):
        for merchant,name,category in [
            ('datawave','HK BF-A',''),('akkocloud','香港 年付特惠套餐',''),
            ('highendnetwork','HK 1C1G','promotion'),('zgovps','Specials HK','special-offer'),
            ('greencloud','1313 JP (IIJ)',''),('cloudcone','BF-26-SSD-VPS-1',''),
            ('ppflight','LIFT S Founder',''),('nosla','Winter plan','lax-winter26'),
            ('other','VPS 1GB','2026-black-friday')]:
            p=cq.classify_promotion(self.item(merchant,name,category))
            self.assertTrue(cq.is_special(p),(merchant,name))
            self.assertTrue(p['promotion_evidence']['url'])
    def test_negative_and_history(self):
        for merchant,name,category in [('bwh','SPECIAL 40G KVM PROMO V5 - US','gd#9'),
            ('greencloud','Budget KVM','budget-kvm-sale'),('vps','Tokyo EPYC Flash Gen 2',''),
            ('other','Black Friday coupon',''),('other','Cheap VPS','')]:
            self.assertFalse(cq.is_special(cq.classify_promotion(self.item(merchant,name,category))))
        p=cq.classify_promotion(self.item('ppflight','LIFT S Founder',kind='historical'))
        self.assertEqual(p['kind'],'historical')
        self.assertTrue(cq.kind_matches(['special'],p))
        self.assertTrue(cq.kind_matches(['historical'],p))
        self.assertFalse(cq.kind_matches(['regular'],p))
        self.assertTrue(features.match({'kind':['special']},p))
        corrected=cq.classify_promotion(self.item('bwh','SPECIAL 40G KVM PROMO V5 - US','gd#9','special'))
        self.assertFalse(cq.is_special(corrected))
    def test_evidence_survives_source_omission(self):
        p=self.item('highendnetwork','HK plan')
        q=cq.classify_promotion(p,dict(p,category='promotion'))
        self.assertTrue(cq.is_special(q))
        self.assertEqual(cq.classify_promotion(q,p),q)
    def test_database_metadata_migration_no_events(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(app,'DB',tmp+'/radar.db'):
            app.init()
            p=self.item('datawave','HK BF-A')
            with app.db(write=True) as c:
                c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(p['id'],json.dumps(p)))
                c.execute('INSERT INTO subs VALUES(?,?)',(42,p['id']))
                app.ENGINE.migrate_promotions(c)
                first=json.loads(c.execute('SELECT payload FROM products WHERE id=?',(p['id'],)).fetchone()[0])
                self.assertTrue(cq.is_special(first))
                self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)
                self.assertEqual(c.execute('SELECT count(*) FROM outbox').fetchone()[0],0)
            app.init()
            with app.db() as c:
                self.assertEqual(json.loads(c.execute('SELECT payload FROM products WHERE id=?',(p['id'],)).fetchone()[0]),first)
                self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],p['id'])
if __name__=='__main__':unittest.main()
