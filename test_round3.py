import importlib.util,pathlib,unittest
spec=importlib.util.spec_from_file_location('soak',pathlib.Path(__file__).parent/'tools/soak.py');soak=importlib.util.module_from_spec(spec);spec.loader.exec_module(soak)
class SoakTests(unittest.TestCase):
    def test_incomplete_cannot_pass(self):
        self.assertFalse(soak.summarize([{'elapsed':0,'ok':True,'merchants':58}],10,72,10,58,.99)['passed'])
    def test_coverage_and_sampling(self):
        rows=[{'elapsed':i,'ok':True,'merchants':58} for i in range(0,100,10)]
        self.assertTrue(soak.summarize(rows,100,100,10,58,.99)['passed'])
        rows[3]['merchants']=57
        self.assertFalse(soak.summarize(rows,100,100,10,58,.99)['passed'])
        self.assertFalse(soak.summarize(rows[:2]+rows[7:],100,100,10,58,.5)['passed'])
    def test_named_merchant_gap(self):
        rows=[{'elapsed':i,'ok':True,'merchants':58,'missing_required':[]} for i in range(0,100,10)]
        self.assertTrue(soak.summarize(rows,100,100,10,58,.99)['passed'])
        rows[3]['missing_required']=['akile']
        self.assertFalse(soak.summarize(rows,100,100,10,58,.99)['passed'])
