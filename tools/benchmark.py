#!/usr/bin/env python3
"""Synthetic SQLite event-to-committed-outbox benchmark; no live requests or Telegram messages."""
import argparse
import json
import math
from pathlib import Path
import sys
import tempfile
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


def run(products=2500, events=100):
    old_db, old_engine = app.DB, app.ENGINE
    try:
        with tempfile.TemporaryDirectory(prefix='radar-benchmark-') as d:
            app.DB=d+'/bench.db'; app.init(); engine=app.ENGINE; engine.risky=set()
            now=int(time.time())
            items=[dict(id=f'dmit:benchmark:{i}',merchant='dmit',pid='',name=f'Synthetic {i}',price='USD 20 year',region='US',route='',specs='',traffic='',kind='unclassified',url='',source='test fixture',note='') for i in range(products)]
            start=time.perf_counter()
            with app.db() as c:
                c.execute('BEGIN IMMEDIATE')
                for item in items:
                    engine.ingest(c,'stockping',item,item['id'],'out',now-2,now,notify=False,record_quote=True)
                c.executemany('INSERT OR IGNORE INTO subs VALUES(?,?)',((123,item['id']) for item in items[:events]))
            snapshot=time.perf_counter()-start
            timings=[]
            for item in items[:events]:
                start=time.perf_counter()
                with app.db() as c:
                    c.execute('BEGIN IMMEDIATE')
                    engine.ingest(c,'stockping',item,item['id'],'in',now-1,now,record_quote=True)
                timings.append(time.perf_counter()-start)
            # Duplicate input must not increase committed queue length.
            with app.db() as c:
                c.execute('BEGIN IMMEDIATE')
                for item in items[:events]:
                    engine.ingest(c,'stockping',item,item['id'],'in',now-1,now,record_quote=True)
                queued=c.execute('SELECT COUNT(*) FROM outbox WHERE sent=0').fetchone()[0]
                recorded=c.execute("SELECT COUNT(*) FROM events WHERE kind='restock'").fetchone()[0]
            start=time.perf_counter();rows=engine.products(now);render=time.perf_counter()-start
            p95=sorted(timings)[math.ceil(len(timings)*.95)-1]
            return {'mode':'synthetic_sqlite_no_network','synthetic_products':products,'catalogue_products':len(rows),'restock_events':recorded,'queued_messages':queued,'snapshot_seconds':round(snapshot,4),'event_to_committed_outbox_p95_seconds':round(p95,6),'catalogue_query_seconds':round(render,4),'p95_limit_seconds':1,'passed':queued==recorded==events and len(rows)>=products and p95<1}
    finally:
        if app.ENGINE is not None and app.ENGINE is not old_engine:app.ENGINE.stop.set()
        app.DB=old_db;app.ENGINE=old_engine


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--products',type=int,default=2500);p.add_argument('--events',type=int,default=100);p.add_argument('--report',type=Path);a=p.parse_args()
    if not 1<=a.events<=a.products<=10000:p.error('require 1 <= events <= products <= 10000')
    result=run(a.products,a.events);print(json.dumps(result,indent=2))
    if a.report:a.report.parent.mkdir(parents=True,exist_ok=True);a.report.write_text(json.dumps(result,indent=2)+'\n')
    return 0 if result['passed'] else 1
if __name__=='__main__':raise SystemExit(main())
