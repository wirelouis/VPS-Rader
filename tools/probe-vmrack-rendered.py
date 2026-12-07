#!/usr/bin/env python3
"""Real, read-only acceptance for the same VMRack renderer used in production."""
import json
import pathlib
import sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from inventory import VMRack

def main():
    worker=VMRack.__new__(VMRack)
    rows,groups,errors=worker.rendered_rows()
    report={'merchant':'vmrack','groups':[{k:v for k,v in g.items() if k!='html'} for g in groups],
            'errors':errors,'products':[{'name':p['name'],'mode':p.get('bandwidth_mode'),'dc':p.get('datacenter'),'state':st} for p,_,st,_ in rows],
            'catalogue_rows':len(rows),'verified_stock':sum(st in ('in','out') for _,_,st,_ in rows),
            'in':sum(st=='in' for _,_,st,_ in rows),'out':sum(st=='out' for _,_,st,_ in rows)}
    print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
    return int(not rows or bool(errors) or report['verified_stock']!=len(rows))

if __name__=='__main__':sys.exit(main())
