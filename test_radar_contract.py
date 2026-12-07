"""Regression of the common data contract, migration and registry."""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import catalog_display as cd
import features
import radar_config as policy
import radar_contract as contract
import radar_db
import registry

class ContractTests(unittest.TestCase):
    def test_registry_and_config(self):
        self.assertEqual(len(registry.REGISTRY),50)
        self.assertEqual(len(registry.RETIRED),8)
        self.assertEqual(sum(bool(x['aggregate']) for x in registry.REGISTRY.values()),39)
        self.assertEqual(registry.canonical_merchant('搬瓦工'),'bwh')
        self.assertEqual(registry.canonical_merchant('BandwagonHost'),'bwh')
        self.assertEqual(registry.canonical_merchant('v.ps'),'vps')
        self.assertEqual(set(policy.LOW_FREQUENCY),{'gap','buhuole','spacevps'})
        with patch.dict(os.environ,{'POLL_INTERVAL':'1','OBSERVATION_TTL':'120','DISCOVERY_INTERVAL':'300'}):
            self.assertEqual(policy.env_int('POLL_INTERVAL'),15)
            self.assertEqual(policy.observation_ttl(),120)
            self.assertEqual(policy.source_interval('official.bwh'),3600)
        with patch.dict(os.environ,{'POLL_INTERVAL':'bad'}):
            with self.assertRaises(ValueError):policy.env_int('POLL_INTERVAL')
        with patch.dict(os.environ,{'STOCKPING_ENABLED':'bad'}):
            with self.assertRaises(ValueError):policy.env_bool('STOCKPING_ENABLED')
        public=contract.public_contract()
        self.assertEqual(public['stock_labels'],{'in':'有货','out':'缺货'})
        self.assertNotIn('TG_BOT_TOKEN',json.dumps(public))
        self.assertEqual(public['sources']['gap']['cadence'],'slow')

    def test_query_contract_and_exact_units(self):
        p=cd.decorate(dict(id='dmit:999900',merchant='dmit',name='SAMPLE LIFT',
             kind='special',region='Los Angeles',specs='2 vCPU / 2 GiB RAM / 40 GB SSD',
             traffic='1 TB monthly transfer / 1 Gbps',route='CN2 GIA',
             status='out',stock_verified=False,price='$49/year',
             price_filter={'currency':'USD','cycle':'year','amount':49}))
        cases=[({'merchant':['dmit'],'region':['la'],'keyword_all':['sample','lift'],'min_ram':2048},True),
               ({'region':['JP']},False),({'keyword':['missing','lift']},True),
               ({'keyword_all':['missing','lift']},False),({'min_ram':2049},False),
               ({'currency':'USD','cycle':'year','max_price':49},True),
               ({'currency':'EUR','cycle':'year','max_price':49},False)]
        for rule,want in cases:
            self.assertEqual(contract.matches(rule,p),want,rule)
            self.assertEqual(features.match(rule,p),want,rule)
        n=contract.normalized_product(p)
        self.assertEqual(n['resources']['memory']['stated']['standard_bytes'],2*1024**3)
        self.assertEqual(n['resources']['disk']['stated']['standard_bytes'],40*1000**3)
        self.assertEqual(n['pricing']['current']['amount'],'49')
        self.assertIsNone(n['pricing']['renewal'])
        self.assertIsNone(n['network']['directions'])

    def test_stock_partition(self):
        rows=[dict(status='in',stock_verified=True,inventory_source='stockping'),
              dict(status='out',stock_verified=True,inventory_source='gap'),
              dict(status='out',stock_verified=False),dict(status='out',stock_verified=False,archived_at=100)]
        s=contract.stock_counts(rows)
        self.assertEqual((s['total'],s['in'],s['out'],s['verified'],s['fast'],s['slow'],s['fallback_out']),(4,1,3,2,1,1,2))
        self.assertAlmostEqual(s['coverage'],2/4)

    def test_metadata_replay_does_not_change_provenance(self):
        payload={'name':'A','spec_structured':{'cpu':2}}
        contract.record_field_evidence(payload,None,dict(payload),'stockping',100)
        previous=json.loads(json.dumps(payload))
        contract.record_field_evidence(payload,previous,{'name':'A','spec_structured':{'cpu':2}},'stockping',200)
        self.assertEqual(payload,previous)

class MigrationTests(unittest.TestCase):
    def test_upgrade_is_atomic_and_backed_up(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(app,'DB',tmp+'/radar.db'):
            with sqlite3.connect(app.DB) as c:
                c.execute("CREATE TABLE products(id TEXT PRIMARY KEY,payload TEXT NOT NULL,status TEXT DEFAULT 'unknown',observed INTEGER DEFAULT 0)")
                c.execute("INSERT INTO products(id,payload) VALUES(?,?)",('dmit:999901',json.dumps({'id':'dmit:999901','merchant':'dmit','name':'Old'})))
            with patch('bot_link.init',side_effect=RuntimeError('simulated failure')):
                with self.assertRaises(RuntimeError):app.init()
            with sqlite3.connect(app.DB) as c:
                self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0],0)
                self.assertEqual(c.execute('SELECT count(*) FROM products').fetchone()[0],1)
                self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='observations'").fetchone())
            self.assertTrue(Path(app.DB+'.before-schema-'+str(radar_db.SCHEMA_VERSION)+'.bak').is_file())
            app.init()
            with app.db() as c:
                self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0],radar_db.SCHEMA_VERSION)
                self.assertEqual(c.execute('PRAGMA quick_check').fetchone()[0],'ok')
            app.init()
            with app.db() as c:
                self.assertEqual(c.execute('SELECT count(*) FROM products WHERE id=?',('dmit:999901',)).fetchone()[0],1)

    def test_exact_alias_and_subscription_are_migrated(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(app,'DB',tmp+'/radar.db'):
            app.init();e=app.ENGINE
            p=dict(id='dmit:999902',merchant='dmit',pid='999902',name='Exact test',
                   region='US-LAX',url='https://www.dmit.io/cart.php?a=add&pid=999902',price='$10/year')
            old=dict(p,id='dmit:legacy-test-999902')
            with app.db(write=True) as c:
                for row in (p,old):c.execute('INSERT INTO products(id,payload) VALUES(?,?)',(row['id'],json.dumps(row)))
                c.execute('INSERT INTO subs VALUES(?,?)',(42,old['id']))
            e.init()
            with app.db() as c:
                self.assertEqual(contract.resolve_alias(c,old['id']),p['id'])
                self.assertEqual(c.execute('SELECT product FROM subs WHERE chat=42').fetchone()[0],p['id'])
                self.assertFalse(c.execute('SELECT 1 FROM products WHERE id=?',(old['id'],)).fetchone())
                self.assertEqual(e.identity(c,'catalog',old,old['id']),p['id'])

if __name__=='__main__':unittest.main()
