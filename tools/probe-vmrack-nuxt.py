#!/usr/bin/env python3
"""Acceptance exercises the actual production adapter in a disposable database."""
import json
import pathlib
import sys
import tempfile
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app
from inventory import VMRack

def main():
    with tempfile.TemporaryDirectory(prefix='radar-vmrack-') as d:
        app.DB=d+'/probe.db';app.TOKEN='';app.init()
        worker=VMRack(app.ENGINE);error=None
        try:detail=worker.snapshot()
        except Exception as exc:detail='';error=f'{type(exc).__name__}: {exc}'
        rows=[x for x in app.ENGINE.products() if x['merchant']=='vmrack']
        verified=[{'id':p['id'],'pid':p.get('pid'),'name':p['name'],'state':p['status'],'source':p['inventory_source']} for p in rows if p['stock_verified'] and p['inventory_source']=='vmrack']
        report={**worker.last_report,'detail':detail,'error':error,'catalogue_products':len(rows),'verified':verified}
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
        raw=report.get('regular',[])
        return int(bool(error) or len(raw)<18 or report.get('regular_verified')!=len(raw) or len({x['id'] for x in raw})!=len(raw) or len(verified)<len(raw))
if __name__=='__main__':sys.exit(main())
