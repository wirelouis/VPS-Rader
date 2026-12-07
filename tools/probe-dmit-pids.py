#!/usr/bin/env python3
"""Acceptance of third-party public sources in a disposable database."""
import json,pathlib,sys,tempfile,time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app
from dmit_special import DmitSpecial,SOURCES
def main():
    with tempfile.TemporaryDirectory(prefix='radar-dmit-probe-') as tmp:
        app.DB=str(pathlib.Path(tmp)/'radar.db');app.init()
        checks=[]
        for name in SOURCES:
            start=time.monotonic()
            try:detail=DmitSpecial(app.ENGINE,name).snapshot();error=None
            except Exception as e:detail='';error=str(e)[:300]
            checks.append({'source':name,'detail':detail,'error':error,'elapsed_s':round(time.monotonic()-start,1)})
        rows=app.ENGINE.products(merchant='dmit')
        special=[p for p in rows if p.get('kind')=='special']
        report={'merchant':'dmit','checks':checks,'special':len(special),'verified':sum(p['stock_verified'] for p in special),'products':[{'pid':p.get('pid'),'name':p['name'],'stock_verified':p['stock_verified'],'source':p['inventory_source'],'observed':p['stock_checked_at']} for p in special]}
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
        return int(report['special']<15 or report['verified']<13)
if __name__=='__main__':sys.exit(main())
