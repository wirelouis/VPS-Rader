import gzip,json,tempfile,threading,time,unittest,urllib.request
from unittest.mock import patch
import app
from dashboard_cache import DashboardCache
import catalog_display as d,features

class DashboardTests(unittest.TestCase):
    def test_single_flight_and_expiry(self):
        cache=DashboardCache(max_age=1.5);calls=[];results=[]
        def build():
            calls.append(1);time.sleep(.04)
            return {'products':[{'id':'x','stock_expires_at':time.time()+1}]}
        workers=[threading.Thread(target=lambda:results.append(cache.get('same',build))) for _ in range(8)]
        for w in workers:w.start()
        for w in workers:w.join(5);self.assertFalse(w.is_alive())
        self.assertEqual(len(calls),1);self.assertEqual(len(set(results)),1);self.assertEqual(cache.stats()['hits'],7)
        cache=DashboardCache()
        with patch('dashboard_cache.time.time',return_value=100),patch('dashboard_cache.time.monotonic',return_value=10):
            cache.get('x',lambda:{'products':[{'stock_expires_at':101}]})
        with patch('dashboard_cache.time.time',return_value=101),patch('dashboard_cache.time.monotonic',return_value=11):
            self.assertEqual(json.loads(cache.get('x',lambda:{'products':[]})),{'products':[]})
    def test_gzip_and_compact_contract(self):
        old=app.DB;old_engine=app.ENGINE
        with tempfile.TemporaryDirectory() as tmp:
            app.DB=tmp+'/data.db';app.init()
            server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                url='http://127.0.0.1:'+str(server.server_port)+'/api/dashboard'
                with urllib.request.urlopen(url,timeout=10) as r:full=json.load(r)
                req=urllib.request.Request(url+'?view=compact',headers={'Accept-Encoding':'gzip'})
                with urllib.request.urlopen(req,timeout=10) as r:
                    self.assertEqual(r.headers['Content-Encoding'],'gzip')
                    compact=json.loads(gzip.decompress(r.read()))
                self.assertEqual([p['id'] for p in compact['products']],[p['id'] for p in full['products']])
                self.assertTrue(all('sources' not in p and 'quotes' not in p and 'display' in p for p in compact['products']))
                self.assertTrue(all('sources' in p for p in full['products']))
                self.assertEqual(compact['coverage']['target_merchants'],51)
                self.assertGreater(compact['snapshot_at'],0)
                self.assertFalse(app.accepts_gzip('gzip;q=0, br'))
            finally:
                server.shutdown();server.server_close();app.DB=old;app.ENGINE=old_engine
    def test_region_scope(self):
        p={'merchant':'dmit','name':'LAX.Pro.WEE','region':'US-LAX'}
        self.assertTrue(features.match({'region':['us']},p));self.assertFalse(features.match({'region':['us-sjc']},p))
        self.assertTrue(features.match({'region':['洛杉矶']},p))
        self.assertEqual(d.decorate({'name':'DAL-Pulse 7'})['display']['location_code'],'US-DAL')
        self.assertTrue(features.match({'region':['eu']},{'region':'DE-FRA','name':'Frankfurt'}))
        self.assertTrue(features.match({'region':['other']},{'region':'MY','name':'Plan'}))
        self.assertTrue(features.match({'region':['unknown']},{'name':'Plan 1'}))
        self.assertFalse(features.match({'region':['jp']},{'name':'Plan 1'}))
        self.assertEqual(d.decorate({'name':'Plan LAX / Tokyo'})['display']['country'],'')
