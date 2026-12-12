"""Offline tests of CI selection and full audit scheduling policy."""
import importlib.util
import json
import pathlib
import unittest
from unittest.mock import Mock
from contextlib import nullcontext
import time

ROOT=pathlib.Path(__file__).resolve().parent
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,ROOT/path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
audit=load('audit_promotions_test','tools/audit-promotions.py')
ci=load('ci_live_scope_test','tools/ci-live-scope.py')

class CILiveScopeTests(unittest.TestCase):
    def test_shared_ingest_not_specialized(self):
        old='class Engine:\n def ingest(self):return 1\nclass VMRack:\n def snapshot(self):return 2'
        self.assertEqual(ci.scope(['inventory.py'],lambda p:(old,old.replace('return 1','return 3'))),set())
        self.assertEqual(ci.scope(['inventory.py'],lambda p:(old,old.replace('return 2','return 3'))),{'vmrack'})
    def test_direct_and_release(self):
        self.assertEqual(ci.scope(['dmit_special.py'],lambda p:None),{'dmit'})
        self.assertEqual(ci.scope(['version.py'],lambda p:None),{'dmit','vmrack'})
    def test_catalogue_merchant_scope(self):
        old=json.dumps([{'id':'dmit:123','merchant':'dmit','name':'A'},{'id':'vmrack:123','merchant':'vmrack','name':'B'}])
        self.assertEqual(ci.scope(['data/promotion-catalog.json'],lambda p:(old,old.replace('"B"','"C"'))),{'vmrack'})

class AuditPlannerTests(unittest.TestCase):
    def row(self,**kw):
        return dict({'id':'bwh:9999','merchant':'bwh','pid':'9999','name':'Black Friday Fixture','url':'https://bandwagonhost.com/cart.php?a=add&pid=9999','is_special':True,'kind':'special','region':'US'},**kw)
    def plan(self,old,initial=()):
        return audit.ProbePlan({'merchants':[{'merchant':'bwh','products':old}]},initial)
    def test_prior_failure_not_stock(self):
        p=self.row();old=self.row(inventory_reason='no_valid_signal',last_checked=123)
        plan=self.plan([old])
        self.assertFalse(plan.allows(p))
        self.assertEqual(plan.report()['counts'],{'previously_inconclusive_special':1})
        self.assertNotIn('stock_verified',p)
        self.assertTrue(plan.allows(dict(p,id='bwh:9998',pid='9998',url='https://bandwagonhost.com/cart.php?a=add&pid=9998')))
    def test_limited_rechecks_respect_aggregate_and_archives(self):
        for m in ('cloudcone','hostdare'):
            rows=[self.row(id=f'{m}:{i}',merchant=m,pid=str(i),inventory_reason='no_valid_signal',
                           last_checked=123) for i in range(6)]
            rows[0]['kind']='historical'
            initial=[dict(rows[1],stock_verified=True,inventory_source='stockping')]
            plan=audit.ProbePlan({'merchants':[{'merchant':m,'products':rows}]},initial)
            for _ in range(2):
                self.assertEqual([p['id'] for p in rows if plan.allows(p)],[f'{m}:{i}' for i in (2,3,4)])
            self.assertEqual(len(plan.report()['revisit_candidates']),3)

    def test_preserve_verified_and_new_nonarchive(self):
        p=self.row()
        self.assertTrue(self.plan([self.row(stock_verified=True,inventory_source='gap')]).allows(p))
        self.assertFalse(self.plan([]).allows(dict(p,kind='historical')))
        self.assertTrue(self.plan([]).allows(p))
        self.assertTrue(self.plan([]).allows(dict(p,kind='historical',last_known_stock={'status':'out'})))
    def test_initial_aggregate_not_reprobed(self):
        p=self.row()
        self.assertFalse(self.plan([],[dict(p,stock_verified=True,inventory_source='stockping')]).allows(p))
    def test_expiry_reuse(self):
        c=Mock();e=Mock();e.core.db.return_value=nullcontext(c)
        n=int(time.time())
        c.execute.return_value.fetchall.return_value=[{'observed':n-10,'ttl':120}]
        self.assertTrue(audit.source_fresh(e,'stockping'))
        c.execute.return_value.fetchall.return_value=[{'observed':n-110,'ttl':120}]
        self.assertFalse(audit.source_fresh(e,'stockping'))
        c.execute.return_value.fetchall.return_value=[]
        self.assertFalse(audit.source_fresh(e,'stockping'))
    def test_pipeline_same_merchant_order(self):
        calls=[];result={'sources':[]}
        audit.run_pipelines(result,[[('official.a',lambda:calls.append('a1')),('details.a',lambda:calls.append('a2'))],[('official.b',lambda:calls.append('b1'))]])
        self.assertLess(calls.index('a1'),calls.index('a2'))
        self.assertTrue(all('elapsed_s' in x for x in result['sources']))

class ReleasePolicyTests(unittest.TestCase):
    def test_baseline_possible_and_explicit(self):
        import registry
        cfg=json.loads((ROOT/'data/acceptance.json').read_text())
        self.assertEqual(len(set(cfg['required'])),cfg['minimum'])
        self.assertTrue(set(cfg['required'])<=set(registry.REGISTRY))
        self.assertTrue(set(cfg['continuous'])<=set(cfg['required']))
        self.assertIn('lowendrack',cfg['required'])
        self.assertGreaterEqual(cfg['minimum'],46)

    def test_candidate_does_not_automatically_promote(self):
        stable=(ROOT/'.github/workflows/release-2.1.yml').read_text()
        self.assertIn('Candidate builds cannot be promoted',stable)
        self.assertIn('V2.2 promotion catalogue evidence',stable)
        self.assertNotIn('"$IMAGE:latest"',stable)
        self.assertIn('"$IMAGE:stable"',stable)
        self.assertIn('steps.baseline.outcome', (ROOT/'.github/workflows/live-acceptance.yml').read_text())
