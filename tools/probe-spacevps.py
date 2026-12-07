#!/usr/bin/env python3
"""Probe the public documented contract without republishing its catalogue."""
import json,pathlib,sys,collections
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from inventory import Client,whmcs_state
from registry import hosts_for
from discovery import direct_time
import time,urllib.parse
from spacevps import TARGETS,fetch_rows
def main():
    result={}
    for merchant in TARGETS:
        try:
            rows=fetch_rows(Client(),merchant)
            count=collections.Counter(r[2] for r in rows)
            result[merchant]={'products':len(rows),'in':count['in'],'out':count['out'],'unknown':count['unknown'],'exact_pid':sum(bool(x[0]['pid']) for x in rows),'complete_hardware':sum(all(x[0]['spec_structured'].get(k) is not None for k in ('cpu','ram_mb','disk_gb')) for x in rows)}
        except Exception as ex:result[merchant]={'error':f'{type(ex).__name__}: {ex}'}
        if merchant=='lisahost' and 'error' not in result[merchant]:
            # Only three diverse exact official product links, not enumeration.
            samples=[x[0] for x in rows if x[0].get('pid') and x[0].get('url')]
            checked=[]
            for item in ([samples[i] for i in sorted({0,len(samples)//2,len(samples)-1})] if samples else []):
                try:
                    code,headers,body,final=Client().get(item['url'],{'Accept':'text/html','Cache-Control':'no-cache'},timeout=15,allowed_hosts=hosts_for('lisahost'))
                    st=whmcs_state(body.decode('utf-8',errors='replace'),final,item['pid'],hosts_for('lisahost'),item['url'],item['name'])
                    checked.append({'pid':item['pid'],'http':code,'state':st,'fresh':direct_time(headers,int(time.time()),600) is not None,'path':urllib.parse.urlsplit(final).path})
                except Exception as ex:checked.append({'pid':item['pid'],'error':str(ex)})
                time.sleep(6)
            result[merchant]['official_samples']=checked
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return 1 if all('error' in v for v in result.values()) else 0
if __name__=='__main__':sys.exit(main())
