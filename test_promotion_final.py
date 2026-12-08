import unittest
import catalog_quality as cq
import radar_contract as contract
import registry

class PromotionFinalTests(unittest.TestCase):
    def test_revision_and_correction(self):
        p={'id':'panstar:663','merchant':'panstar','pid':'663','name':'DE Pro DEPro Festival','category':'p21','status':'out','stock_verified':True}
        q=cq.classify_promotion(p)
        self.assertTrue(q['is_special'])
        self.assertTrue(q['promotion_evidence']['rule_revision'])
        q.pop('category')
        self.assertTrue(cq.classify_promotion(q)['is_special'])
        q['name']='ordinary plan';q['promotion_evidence']['rule_revision']='obsolete'
        self.assertFalse(cq.classify_promotion(q)['is_special'])
        q['kind']='special'
        self.assertFalse(cq.classify_promotion(q)['is_special'])
    def test_leads_are_not_labels(self):
        p={'id':'other:1','merchant':'other','name':'VPS Founder 2026','status':'out','stock_verified':True}
        q=cq.classify_promotion(p)
        self.assertFalse(cq.is_special(q))
        self.assertIsNotNone(cq.promotion_lead(q))
        self.assertEqual(q['status'],'out')
        self.assertIsNone(cq.promotion_lead(dict(q,name='Black Friday coupon')))
    def test_coverage_partition(self):
        base={'merchant':'vmrack','is_special':True,'status':'out'}
        rows=[dict(base,stock_verified=True),dict(base,reference_stock={'status':'out','source':'fixture'}),dict(base,kind='historical'),dict(base,kind='historical',last_known_stock={'status':'out'}),dict(base,is_special=False)]
        self.assertEqual([contract.observation_class(p) for p in rows[:4]],['verified','reference','archive_only','unobserved'])
        c=contract.promotion_counts(rows)
        self.assertEqual([c[k] for k in ('total','verified','reference','archive_only','unobserved','merchants')],[4,1,1,1,1,1])
        self.assertEqual(registry.coverage(rows,[],{})['promotion_counts'],c)
    def test_spartan_exact_distinct_pid(self):
        p={'id':'spartanhost:494','merchant':'spartanhost','pid':'494','name':'2048MB DALKVM'}
        self.assertTrue(cq.is_special(cq.classify_promotion(p)))
        self.assertFalse(cq.is_special(cq.classify_promotion(dict(p,id='spartanhost:495',pid='495'))))
