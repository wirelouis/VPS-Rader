#!/usr/bin/env python3
"""Local HTTPS reverse proxy regression against the real Docker image.
A stale legacy query.js is deliberately cached by path, ignoring query strings.
No outbound requests, real credentials, production proxy or CA changes.
"""
import argparse
import http.client
import json
import pathlib
import ssl
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect

# Deliberately incompatible legacy resource, not used by the new page.
OLD_JS=b"globalThis.RadarQuery=Object.freeze({legacy:true});"
HOP={'connection','keep-alive','proxy-connection','transfer-encoding','upgrade','te','trailer','proxy-authenticate','proxy-authorization'}

def proxy_handler(upstream):
    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):self.forward()
        def do_POST(self):self.forward()
        def log_message(self,*args):pass
        def forward(self):
            if urlsplit(self.path).path=='/assets/query.js':
                self.send_response(200)
                self.send_header('Content-Type','text/javascript; charset=utf-8')
                self.send_header('Cache-Control','public, max-age=31536000')
                self.send_header('X-Test-Stale-Cache','hit')
                self.send_header('Content-Length',str(len(OLD_JS)))
                self.end_headers();self.wfile.write(OLD_JS);return
            body=self.rfile.read(int(self.headers.get('Content-Length','0')))
            headers={k:v for k,v in self.headers.items() if k.lower() not in HOP|{'content-length'}}
            headers['X-Forwarded-Proto']='https'
            headers['X-Forwarded-Host']=self.headers.get('Host','')
            conn=http.client.HTTPConnection(upstream.hostname,upstream.port or 80,timeout=30)
            try:
                conn.request(self.command,self.path,body=body if self.command=='POST' else None,headers=headers)
                r=conn.getresponse();data=r.read()
                self.send_response(r.status)
                for k,v in r.getheaders():
                    if k.lower() not in HOP|{'server','date','content-length'}:self.send_header(k,v)
                self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
            finally:conn.close()
    return Proxy

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--url',required=True);args=ap.parse_args()
    upstream=urlsplit(args.url)
    if upstream.scheme!='http' or upstream.hostname not in ('127.0.0.1','localhost'):raise SystemExit('Only a local HTTP test backend is supported')
    with tempfile.TemporaryDirectory() as d:
        cert=pathlib.Path(d)/'cert.pem';key=pathlib.Path(d)/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=localhost',
                        '-addext','subjectAltName=DNS:localhost,IP:127.0.0.1','-keyout',str(key),'-out',str(cert)],
                        check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        server=ThreadingHTTPServer(('127.0.0.1',0),proxy_handler(upstream))
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain(cert,key);server.socket=tls.wrap_socket(server.socket,server_side=True)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base='https://127.0.0.1:'+str(server.server_port)
        try:
            with sync_playwright() as pw:
                browser=pw.chromium.launch(headless=True)
                context=browser.new_context(ignore_https_errors=True,viewport={'width':1440,'height':900})
                for path in ('/assets/query.js','/assets/query.js?t=12345'):
                    response=context.request.get(base+path)
                    assert response.headers.get('x-test-stale-cache')=='hit' and response.body()==OLD_JS
                page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                resources=[]
                page.on('response',lambda r:resources.append((r.url,r.status,r.headers)))
                def check_brand():
                    logo=page.locator('.topbar .brand img.site-logo')
                    expect(logo).to_be_visible()
                    page.wait_for_function("document.querySelector('.site-logo').naturalWidth===64")
                    icon=page.locator('link[rel="icon"]')
                    assert icon.get_attribute('href')==logo.get_attribute('src')
                    assert icon.get_attribute('type')=='image/png'
                    assert icon.get_attribute('sizes')=='64x64'
                    href=icon.get_attribute('href')
                    assert href.startswith('/assets/') and href.endswith('/logo.png')
                    response=context.request.get(base+href)
                    assert response.ok and response.headers.get('content-type')=='image/png'
                    assert 'immutable' in response.headers.get('cache-control','')
                response=page.goto(base,wait_until='domcontentloaded')
                check_brand()
                assert 'no-store' in response.headers.get('cache-control','')
                expect(page.locator('#status')).to_have_attribute('data-state','connected',timeout=20000)
                assert page.evaluate("typeof RadarQuery.observationClass==='function' && typeof RadarQuery.promotionCounts==='function' && all.length>0")
                assert page.locator('#rows tr').count()>0
                assert page.evaluate("Array.from(document.scripts).filter(s=>s.src).every(s=>/\\/assets\\/[a-f0-9]{64}\\//.test(s.src))")
                assert not any(urlsplit(url).path=='/assets/query.js' for url,_,_ in resources)
                assert any(urlsplit(url).path.endswith('/query.js') and status==200 and 'immutable' in h.get('cache-control','') for url,status,h in resources)
                with page.expect_response(lambda r:'/api/dashboard?view=compact' in r.url and r.status==200,timeout=20000) as fetched:
                    page.locator('#refresh-now').click()
                r=fetched.value
                assert 'no-store' in r.headers.get('cache-control','')
                assert int(r.headers['x-radar-server-time-ms'])>0 and r.json()['products']
                expect(page.locator('#status')).to_have_attribute('data-state','connected')
                page.goto(base+'/subscriptions',wait_until='domcontentloaded')
                check_brand()
                assert page.evaluate("typeof RadarQuery.observationClass==='function' && typeof RadarAuth.refresh==='function'")
                assert not errors,errors
                context.close();browser.close()
                print('PASS: HTTPS proxy ignores query strings and serves stale legacy JS; versioned assets, fresh inventory and subscription page work.',flush=True)
        finally:
            server.shutdown();server.server_close();thread.join(timeout=5)
if __name__=='__main__':main()
