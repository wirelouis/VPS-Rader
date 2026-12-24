import time,unittest,tempfile
from unittest.mock import patch
import app,registry,spacevps
class SpaceVPSTests(unittest.TestCase):
    def setUp(self):
        self.now=int(time.time())
        self.row=dict(provider='vmrack',line='JP VPS',name='Sample',region='jp',cpuCores=1,ramGb=1,diskGb=20,trafficGb=1000,bandwidthMbps=100,price=10,currency='USD',cycle='Monthly',stock='in')
    def parsed(self,stock='in',stamp=None):
        return spacevps.parse({'stockUpdatedAt':self.now if stamp is None else stamp,'items':[dict(self.row,stock=stock)]},'vmrack',self.now)
    def test_stock_requires_source_time(self):
        item,key,state,ts=self.parsed()[0]
        self.assertEqual(state,'in')
        self.assertEqual(item['spec_structured']['ram_mb'],1024)
        self.assertEqual(self.parsed(None)[0][2],'unknown')
        self.assertEqual(self.parsed('out',self.now-901)[0][2],'unknown')
        self.assertEqual(self.parsed('in','')[0][2],'unknown')
    def test_metadata_does_not_create_pending_rows(self):
        with tempfile.TemporaryDirectory() as d,patch.object(app,'DB',d+'/test.db'):
            app.init();e=app.ENGINE
            rows=self.parsed(None)
            with app.db(write=True) as c:
                n,k,seen=spacevps.apply_rows(e,c,rows,self.now)
                self.assertEqual((n,k),(0,0))
                n,k,seen=spacevps.apply_rows(e,c,self.parsed(),self.now)
                self.assertEqual((n,k),(1,1))
            coverage=registry.coverage(e.products(),[],e.config)
            self.assertEqual(coverage['live_merchants'],0)
            self.assertEqual(coverage['observed_merchants'],1)
            self.assertEqual(coverage['low_frequency_merchants'],1)
    def test_retired_source_scope(self):
        for merchant in ('lisahost','lightlayer','evoxt'):
            self.assertNotIn(merchant,spacevps.TARGETS)
            with self.assertRaises(ValueError):
                spacevps.parse({'stockUpdatedAt':self.now,'items':[]},merchant,self.now)
    def test_old_config_retired_supplement_targets(self):
        from supplement import Buhuole
        from types import SimpleNamespace
        w=Buhuole(SimpleNamespace(config={'buhuole_merchants':['nosla','racknerd','rfchost','pqs','lisahost','evoxt','lightlayer']}))
        self.assertEqual(w.selected,{'nosla','racknerd','lisahost'})
