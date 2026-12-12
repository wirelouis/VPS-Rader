#!/usr/bin/env python3
"""Production-sized, synthetic dashboard load benchmark. Does not use user data or upstream APIs."""
import argparse,concurrent.futures,gzip,json,pathlib,sys,tempfile,threading,time,urllib.request
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app
from dashboard_cache import DashboardCache
def main():
    p=argparse.ArgumentParser();p.add_argument('--products',type=int,default=2800);p.add_argument('--report',type=pathlib.Path);a=p.parse_args()
    assert 100<=a.products<=20000
    with tempfile.TemporaryDirectory() as d:
        app.DB=d+'/bench.db';app.init();app.DASHBOARD_CACHE=DashboardCache();now=int(time.time())
        merchants=list(app.registry.REGISTRY);regions=['US-LAX','US-SJC','JP','SG','HK','DE','UK','AU','NL','TW']
        with app.db(write=True) as c:
            c.execute('DELETE FROM products')
            rows=[];observations=[];quotes=[]
            for i in range(a.products):
                m=merchants[i%len(merchants)];key=m+':bench:'+str(i)
                product={'id':key,'merchant':m,'name':'Benchmark plan '+str(i),'region':regions[i%len(regions)],'kind':'regular','route':'CN2 GIA' if i%4==0 else '9929','price':'$49/year','specs':'2C4G40GB 1Gbps@2TB/月' if i%2 else '4 vCPU / 8192 MB RAM / 80GB NVMe Storage / 1000Mbps / 1024GB Transfer / 1 IPv4','traffic':'1000 Mbps · 2048 GB/月' if i%2 else '1024GB','url':'https://example.com/plan/'+str(i),'note':'Synthetic sample '+('reference metadata '*10)}
                rows.append((key,json.dumps(product,ensure_ascii=False)))
                if i%7:
                    status='in' if i%3==0 else 'out'
                    for source in ('stockping','kunai'):
                        observations.append((key,source,status,now,now,300));quotes.append((key,source,'$49/year',now,now))
            c.executemany('INSERT INTO products(id,payload) VALUES(?,?)',rows)
            c.executemany('INSERT INTO observations VALUES(?,?,?,?,?,?)',observations)
            c.executemany('INSERT INTO quotes VALUES(?,?,?,?,?)',quotes)
        server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
        url='http://127.0.0.1:'+str(server.server_port)+'/api/dashboard'
        def request(compact,compress,snapshot=False):
            start=time.monotonic();req=urllib.request.Request(url+('?view=compact' if compact else ''),headers={'X-Radar-Snapshot':'1' if snapshot else '0','Accept-Encoding':'gzip' if compress else 'identity'})
            with urllib.request.urlopen(req,timeout=20) as r:raw=r.read();encoding=r.headers.get('Content-Encoding')
            content=gzip.decompress(raw) if encoding=='gzip' else raw;x=json.loads(content)
            assert len(x['products'])==a.products and x['health']['fresh']==len(observations)//2
            return {'ms':round((time.monotonic()-start)*1000,1),'wire_bytes':len(raw),'json_bytes':len(content)}
        try:
            full=request(False,False);compact=request(True,False);zipped=request(True,True)
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as e:burst=list(e.map(lambda _:request(True,True),range(8)))
            app.DASHBOARD_SNAPSHOT.publish(app.dashboard_result(True))
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as e:
                steady=list(e.map(lambda _:request(True,True,True),range(30)))
            assert len({x['wire_bytes'] for x in steady})==1
            def median_ms(fn):
                import statistics
                samples=[]
                for _ in range(5):
                    start=time.monotonic()
                    fn()
                    samples.append((time.monotonic()-start)*1000)
                return round(statistics.median(samples),2)
            summary=median_ms(lambda:app.ENGINE.products(summary=True))
            decorated=median_ms(app.products)
            detail=median_ms(lambda:app.ENGINE.products(product_id=rows[0][0]))
            report={'summary_rows_ms':summary,'decorated_rows_ms':decorated,'detail_ms':detail,'snapshot_samples':len(steady),'snapshot_p95_ms':sorted(x['ms'] for x in steady)[28],'products':a.products,'full_json':full,'compact_json':compact,'compact_gzip':zipped,'eight_clients_ms':[x['ms'] for x in burst],'cache':app.DASHBOARD_CACHE.stats(),'synthetic':True}
            assert zipped['wire_bytes']<compact['wire_bytes']<full['wire_bytes']
            assert report['cache']['hits']>=1
            print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
            if a.report:a.report.parent.mkdir(parents=True,exist_ok=True);a.report.write_text(json.dumps(report,indent=2)+'\n')
        finally:server.shutdown();server.server_close()
if __name__=='__main__':main()
