"""Immutable frontend assets, dependency fingerprints and HTTP cache policy."""
import gzip
import hashlib
import json
import pathlib
import re
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import app
import web_assets

ROOT=pathlib.Path(__file__).resolve().parent
REFS=re.compile(rb'/(?:assets)/([0-9a-f]{64})/([A-Za-z0-9.]+)')

class AssetBundleTests(unittest.TestCase):
    def test_content_fingerprint_and_dependencies(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d)/'web';shutil.copytree(ROOT/'web',root)
            first=web_assets.build_bundle(root,b'globalThis.RadarContract={};')
            self.assertEqual(set(first.assets),set(web_assets.TYPES))
            for name,a in first.assets.items():
                self.assertEqual(a.digest,hashlib.sha256(a.body).hexdigest())
                self.assertEqual(first.resolve(a.path),(a,True))
                self.assertEqual(first.resolve('/assets/'+name),(a,False))
            for page in first.pages.values():
                refs=REFS.findall(page)
                self.assertEqual({name.decode() for _,name in refs},set(web_assets.TYPES)-{'InterVariable.woff2'})
                self.assertEqual(page.count(first.assets['logo.png'].path.encode()),2)
                self.assertIn(b'rel="icon" type="image/png" sizes="64x64"',page)
                self.assertIn(b'class="site-logo"',page)
                self.assertIn(first.assets['query.js'].path.encode(),page)
                self.assertNotIn(b'"/assets/query.js"',page)
            self.assertIn(first.assets['InterVariable.woff2'].path.encode(),first.assets['ui.css'].body)
            p=root/'query.js';p.write_bytes(p.read_bytes()+b'\n// new deployment\n')
            second=web_assets.build_bundle(root,b'globalThis.RadarContract={};')
            self.assertNotEqual(second.assets['query.js'].path,first.assets['query.js'].path)
            self.assertEqual(second.assets['ui.css'].path,first.assets['ui.css'].path)
            self.assertEqual(second.resolve(first.assets['query.js'].path),(None,False))
            for page in second.pages.values():self.assertIn(second.assets['query.js'].path.encode(),page)
            p=root/'InterVariable.woff2';p.write_bytes(p.read_bytes()+b'changed-font')
            third=web_assets.build_bundle(root,b'globalThis.RadarContract={"version":2};')
            for name in ('contract.js','InterVariable.woff2','ui.css'):
                self.assertNotEqual(second.assets[name].path,third.assets[name].path)
            self.assertEqual(second.assets['query.js'].path,third.assets['query.js'].path)
            self.assertIn(third.assets['InterVariable.woff2'].path.encode(),third.assets['ui.css'].body)
            self.assertEqual(third.resolve('/assets/'+'0'*64+'/query.js'),(None,False))
            self.assertEqual(third.resolve('/assets/../app.py'),(None,False))

class AssetHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory();cls.old_db=app.DB;cls.old_engine=app.ENGINE
        app.DB=cls.tmp.name+'/radar.db';app.init()
        cls.server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.url='http://127.0.0.1:'+str(cls.server.server_port)
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join(timeout=5)
        app.ENGINE.stop.set();app.DB=cls.old_db;app.ENGINE=cls.old_engine;cls.tmp.cleanup()

    def get(self,path,encoding='identity'):
        request=urllib.request.Request(self.url+path,headers={'Accept-Encoding':encoding})
        try:response=urllib.request.urlopen(request,timeout=15)
        except urllib.error.HTTPError as exc:response=exc
        with response:
            body=response.read()
            if response.headers.get('Content-Encoding')=='gzip':body=gzip.decompress(body)
            return response.status,response.headers,body

    def assert_no_cache(self,headers):
        self.assertIn('no-store',headers.get('Cache-Control',''))
        self.assertNotIn('immutable',headers.get('Cache-Control',''))
        self.assertEqual(headers.get('CDN-Cache-Control'),'no-store')

    def test_http_pages_and_asset_digest(self):
        for path in ('/','/subscriptions'):
            code,h,html=self.get(path)
            self.assertEqual(code,200);self.assert_no_cache(h)
            refs=REFS.findall(html);self.assertEqual(len(refs),9)
            for digest,name in refs:
                asset_path='/assets/'+digest.decode()+'/'+name.decode()
                code,h,body=self.get(asset_path,'gzip')
                self.assertEqual(code,200);self.assertIn('immutable',h['Cache-Control'])
                self.assertIn('max-age=31536000',h['Cache-Control'])
                self.assertEqual(hashlib.sha256(body).hexdigest(),digest.decode())
                self.assertEqual(h.get('Vary'),'Accept-Encoding')
                code,h2,body2=self.get('/assets/'+name.decode()+'?legacy=1')
                self.assertEqual(code,200);self.assertEqual(body,body2);self.assert_no_cache(h2)
                if name==b'logo.png':
                    self.assertEqual(h['Content-Type'],'image/png')
                    self.assertEqual(body[:8],b'\x89PNG\r\n\x1a\n')
                    self.assertEqual(int.from_bytes(body[16:20],'big'),64)
                    self.assertEqual(int.from_bytes(body[20:24],'big'),64)
                if name==b'ui.css':
                    font=REFS.findall(body);self.assertEqual(len(font),1)
                    fd,fn=font[0];code,fh,fb=self.get('/assets/'+fd.decode()+'/'+fn.decode())
                    self.assertEqual(code,200);self.assertIn('immutable',fh['Cache-Control'])
                    self.assertEqual(hashlib.sha256(fb).hexdigest(),fd.decode())
        code,h,_=self.get('/assets/'+'0'*64+'/query.js')
        self.assertEqual(code,404);self.assert_no_cache(h)
        code,h,_=self.get('/assets/'+('0'*64)+'/../app.py')
        self.assertEqual(code,404);self.assert_no_cache(h)

    def test_favicon_compatibility(self):
        status,headers,body=self.get('/favicon.ico')
        self.assertEqual(status,200)
        self.assertEqual(headers['Content-Type'],'image/png')
        self.assert_no_cache(headers)
        self.assertEqual(body,(ROOT/'web'/'logo.png').read_bytes())

    def test_live_api_not_cached(self):
        for path in ('/api/dashboard?view=compact','/api/products','/api/summary'):
            code,h,body=self.get(path,'gzip')
            self.assertEqual(code,200);self.assert_no_cache(h)
            self.assertGreater(int(h.get('X-Radar-Server-Time-Ms')),0)
            self.assertTrue(json.loads(body))
