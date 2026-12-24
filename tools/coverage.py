#!/usr/bin/env python3
"""Inspect a database without migrating or writing it. Fresh means valid in/out at read time."""
import argparse,json,sqlite3,time,sys,pathlib
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from registry import coverage
import radar_config as policy
import radar_contract as contract
p=argparse.ArgumentParser(description=__doc__);p.add_argument('database');a=p.parse_args()
path=pathlib.Path(a.database).resolve()
with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as c:
 c.row_factory=sqlite3.Row;now=int(time.time());products=[]
 for r in c.execute('SELECT id,payload FROM products'):
  row=json.loads(r['payload']);row['id']=r['id'];row['sources']=[];row['status']='unknown';row['inventory_source']=''
  if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observations'").fetchone():
   obs=[dict(o) for o in c.execute('SELECT * FROM observations WHERE product=?',(r['id'],))];row['sources']=[dict(o,fresh=o['observed']<=now+5 and o['observed']+o['ttl']>=now) for o in obs];newest=(row.get('merchant')=='dmit' and row.get('kind')=='special') or row.get('merchant') in policy.OFFICIAL_DUAL_SOURCES;valid=contract.valid_observations(row['sources'],now,newest=newest);w=valid[0] if valid else None
   if w:
    status,is_verified=contract.classify(w)
    row.update(status=status,inventory_source=w['source'],stock_verified=is_verified)
  products.append(row)
 health=[dict(r) for r in c.execute('SELECT * FROM source_health')] if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_health'").fetchone() else []
 print(json.dumps(coverage(products,health,{}),ensure_ascii=False,indent=2))
