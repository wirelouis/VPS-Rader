#!/usr/bin/env python3
"""Probe the public documented contract without republishing its catalogue."""
import json,pathlib,sys,collections
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from inventory import Client
from spacevps import TARGETS,fetch_rows
def main():
    result={}
    for merchant in TARGETS:
        try:
            rows=fetch_rows(Client(),merchant)
            count=collections.Counter(r[2] for r in rows)
            result[merchant]={'products':len(rows),'in':count['in'],'out':count['out'],'unknown':count['unknown'],'exact_pid':sum(bool(x[0]['pid']) for x in rows),'complete_hardware':sum(all(x[0]['spec_structured'].get(k) is not None for k in ('cpu','ram_mb','disk_gb')) for x in rows)}
        except Exception as ex:result[merchant]={'error':f'{type(ex).__name__}: {ex}'}
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return 1 if all('error' in v for v in result.values()) else 0
if __name__=='__main__':sys.exit(main())
