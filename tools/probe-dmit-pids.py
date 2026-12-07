#!/usr/bin/env python3
"""Real third-party monitoring acceptance: report strict and reference separately."""
import json,pathlib,sys,tempfile,time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app
from dmit_special import DmitSpecial,SOURCES
def main():
    with tempfile.TemporaryDirectory(prefix='radar-dmit-probe-') as tmp:
        app.DB=str(pathlib.Path(tmp)/'radar.db');app.init()
        checks=[]
        for name in SOURCES:
            start=time.monotonic();worker=DmitSpecial(app.ENGINE,name)
            try:detail=worker.snapshot();error=None
            except Exception as e:detail='';error=str(e)[:300]
            checks.append({'source':name,'detail':detail,'error':error,'elapsed_s':round(time.monotonic()-start,1),**worker.last_report})
        rows=app.ENGINE.products(merchant='dmit')
        special=[p for p in rows if p.get('kind')=='special']
        with app.db() as c:
            events=c.execute("SELECT count(*) FROM events WHERE kind='reference_restock'").fetchone()[0]
        report={'merchant':'dmit','checks':checks,'special':len(special),'verified':sum(p['stock_verified'] for p in special),'reference':sum(bool(p.get('reference_stock')) and not p['stock_verified'] for p in special),'first_snapshot_reference_alerts':events,'products':[{'pid':p.get('pid'),'name':p['name'],'status':p['status'],'stock_verified':p['stock_verified'],'source':p['inventory_source'],'observed':p['stock_checked_at'],'reference':p.get('reference_stock')} for p in special]}
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
        return int(len(special)!=15 or events!=0 or any(x['error'] or not x.get('pids') for x in checks))
if __name__=='__main__':sys.exit(main())
