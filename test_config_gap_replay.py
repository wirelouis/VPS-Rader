import unittest
from tools.replay_config_gaps import replay

class ConfigurationReplayTests(unittest.TestCase):
    def test_complete_partial_excluded_unknown_and_strict_count(self):
        common={'merchant':'bwh','kind':'special','pid':'155','name':'The Tokyo Plan v2',
                'fields':['bandwidth_mbps'],'raw_configuration':{'specs':'2C2G40GB','traffic':'1TB','structured':{}}}
        rows=[dict(common,id='bwh:155'),
              dict(common,id='bwh:99999',pid='99999',name='Unreviewed'),
              dict(common,id='ppflight:archive:example',merchant='ppflight',name='Unknown',fields=['cpu','ram_mb'],raw_configuration={}),
              dict(common,id='akkocloud:133',merchant='akkocloud',name='美国圣何塞CN2 GIA-E5 2697 V2 PLAN1')]
        r=replay({'product_gaps':{'missing_specs_total':4,'missing_specs':rows}})
        self.assertEqual(r['baseline'],4)
        self.assertEqual(r['summary'],{'complete':1,'still_missing':2,'unchanged':1,'redacted':1,'excluded_non_vps':1})
        with self.assertRaises(ValueError):
            replay({'missing_specs_total':5,'missing_specs':rows})
