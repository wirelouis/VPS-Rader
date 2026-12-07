#!/usr/bin/env python3
"""Read-only acceptance of the production DMIT special PID worker in a disposable database."""
import json
import pathlib
import sys
import tempfile
import time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app
from inventory import DmitPID

EXPECTED={'178','179','181','182','183','186','188','209','218','219','220','231'}

def main():
    with tempfile.TemporaryDirectory(prefix='radar-dmit-probe-') as tmp:
        app.DB=str(pathlib.Path(tmp)/'radar.db')
        app.init()
        worker=DmitPID(app.ENGINE)
        candidates=worker.candidates()
        start=time.monotonic()
        error=None
        try:
            detail=worker.snapshot()
        except Exception as exc:
            detail=''
            error=str(exc)[:300]
        with app.db() as c:
            rows=[]
            for p in candidates:
                o=c.execute("SELECT status,observed FROM observations WHERE product=? AND source='dmitpid'",(p['id'],)).fetchone()
                check=c.execute("SELECT reason,attempted FROM product_checks WHERE product=? AND source='dmitpid'",(p['id'],)).fetchone()
                rows.append({'pid':p['pid'],'name':p['name'],'state':o['status'] if o else None,'observed':o['observed'] if o else None,'check':dict(check) if check else None})
        verified=sum(p['state'] in ('in','out') for p in rows)
        report={'merchant':'dmit','elapsed_s':round(time.monotonic()-start,1),'expected':len(EXPECTED),'candidates':len(rows),'verified_stock':verified,'detail':detail,'error':error,'products':rows}
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
        return int(bool(error) or {p['pid'] for p in rows}!=EXPECTED or verified!=len(EXPECTED))

if __name__=='__main__':sys.exit(main())
