#!/usr/bin/env python3
"""Probe one merchant using real public HTTP on an isolated database."""
import argparse,json,os,pathlib,sys,tempfile
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app
from discovery import OfficialStore,ProductDetails
from inventory import VMRack
from registry import REGISTRY

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('merchant',choices=sorted(REGISTRY));p.add_argument('--report',type=pathlib.Path)
    a=p.parse_args();errors=[];details=[]
    os.environ['DETAIL_MAX_PRODUCTS']='3'
    with tempfile.TemporaryDirectory() as d:
        app.DB=d+'/probe.db';app.TOKEN='';app.init()
        e=app.ENGINE
        adapter=VMRack(e) if a.merchant=='vmrack' else OfficialStore(e,a.merchant)
        if isinstance(adapter,OfficialStore):adapter.limit=min(adapter.limit,6)
        for worker in [adapter]+([ProductDetails(e,a.merchant)] if REGISTRY[a.merchant].get('check_product_pages') else []):
            try:details.append({'source':worker.name,'result':worker.snapshot()})
            except Exception as ex:errors.append({'source':worker.name,'error':f'{type(ex).__name__}: {ex}'})
            rows=[x for x in e.products() if x['merchant']==a.merchant]
            if any(x['status'] in ('in','out') for x in rows):break
        rows=[x for x in e.products() if x['merchant']==a.merchant]
        observed=[{'id':r['id'],'name':r.get('name'),'state':r['status'],'source':r['inventory_source']} for r in rows if r['status'] in ('in','out')]
        result={'merchant':a.merchant,'products':len(rows),'verified_stock':len(observed),'observations':observed,'details':details,'errors':errors,'product_gaps':app.product_gaps(rows)}
    if a.report:a.report.parent.mkdir(parents=True,exist_ok=True);a.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ('product_gaps','observations')},ensure_ascii=False),flush=True)
    return 0 if observed else 1
if __name__=='__main__':sys.exit(main())
