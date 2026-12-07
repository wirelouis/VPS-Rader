"""Release gate for conservative CubeCloud identity/stock and offline backup restore."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import app
import cubecloud
from version import VERSION


def plan(pid, stock='有货', name='Example VPS'):
    return {'pid': pid, 'name': name, 'stock': stock, 'prices': {'monthly': {'price': '￥89', 'unit': '月'}, 'annually': {'price': '￥1,929', 'unit': '年'}}}


def page(plans):
    obj = {'regions': [{'label': 'Hong Kong', 'tiers': [{'label': 'HK Pro', 'plans': plans}]}]}
    return '<html><script type="application/json" id="cc-deploy">'+json.dumps(obj,ensure_ascii=True)+'</script></html>'


class CubeCloudReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.old=app.DB;self.old_engine=app.ENGINE
        app.DB=self.temp.name+'/test.db';app.init();self.e=app.ENGINE
    def tearDown(self):
        self.e.stop.set();app.DB=self.old;app.ENGINE=self.old_engine;self.temp.cleanup()
    def test_exact_stock_and_plan_identity(self):
        rows=cubecloud.parse_catalogue(page([plan(1,'已售罄'),plan(2,'剩余 2 台'),plan(3,'有货'),plan(4,'库存紧张'),plan(5,True)]))
        self.assertEqual([r[2] for r in rows],['out','in','in','unknown','unknown'])
        self.assertEqual([r[0]['id'] for r in rows],['cubecloud:'+str(i) for i in range(1,6)])
        self.assertTrue(all(r[0]['price']=='CNY 89 month' for r in rows))
        self.assertEqual(cubecloud.quote({'prices':{'annually':{'price':'￥1,929','unit':'年'}}}),'CNY 1929 year')
        self.assertEqual(cubecloud.quote({'prices':{'monthly':{'price':'$89','unit':'月'}}}),'')
    def test_script_is_data_not_code_and_reject_ambiguous_catalogue(self):
        for html in (page([plan(1),plan(1)]),page([plan(True)]),page([]),page([plan(1)])+page([plan(2)]),'<script id="cc-deploy">window.alert(1)</script>','<html>sold out</html>'):
            with self.subTest(html=html[:80]),self.assertRaises(ValueError):cubecloud.parse_catalogue(html)
    def test_disappearance_stale_and_restock(self):
        a=cubecloud.CubeCloud(self.e);now=int(time.time());key='cubecloud:92'
        def snapshot(plans,when,headers=None):
            with patch('cubecloud.time.time',return_value=when),patch.object(self.e,'merchant_get',return_value=(200,headers or {},page(plans).encode(),cubecloud.URL)):
                return a.snapshot()
        snapshot([plan(92,'已售罄'),plan(93)],now)
        app.add_sub(123,key)
        snapshot([plan(92,'有货')],now+1)
        rows={p['id']:p for p in self.e.products(now+1)}
        self.assertEqual(rows[key]['status'],'in');self.assertEqual(rows['cubecloud:93']['status'],'unknown')
        self.assertEqual(rows[key]['inventory_source'],'cubecloud')
        with app.db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM outbox').fetchone()[0],1)
        with self.assertRaises(ValueError):snapshot([plan(92,'已售罄')],now+2,{'Age':'99999'})
        self.assertEqual(next(p for p in self.e.products(now+2) if p['id']==key)['status'],'in')
    def test_backup_can_be_restored_into_isolated_database(self):
        app.add_sub(123,'dmit:186')
        spec=importlib.util.spec_from_file_location('radar_backup',Path(__file__).parent/'tools'/'backup-db.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        dest=Path(self.temp.name)/'restore.db';module.backup(app.DB,dest)
        app.DB=str(dest);app.init()
        with app.db() as c:
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM subs WHERE chat=123 AND product=?',('dmit:186',)).fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM products').fetchone()[0],88)
        self.assertRegex(VERSION,r'^\d+\.\d+\.\d+(?:-rc\.\d+)?$')
