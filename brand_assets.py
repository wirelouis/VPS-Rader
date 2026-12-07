"""Bundled public icons, served locally with no external browser traffic."""
import base64,json,hashlib
from pathlib import Path
from functools import lru_cache
ROOT=Path(__file__).resolve().parent
try:ASSETS=json.loads((ROOT/'web'/'brand-assets.json').read_text())
except (OSError,ValueError):ASSETS={}
@lru_cache(maxsize=256)
def icon(kind,key):
    if kind not in ('brands','flags'):return None
    x=ASSETS.get(kind,{}).get(key,{})
    try:
        data=base64.b64decode(x['png'],validate=True)
        if len(data)>65536 or not data.startswith(b'\x89PNG\r\n\x1a\n') or hashlib.sha256(data).hexdigest()!=x['sha256']:return None
        return data
    except (KeyError,TypeError,ValueError):return None
@lru_cache(maxsize=1)
def manifest():
    result={kind:sorted(k for k in ASSETS.get(kind,{}) if icon(kind,k) is not None) for kind in ('brands','flags')}
    result['reference_brands']=[k for k in result['brands'] if ASSETS['brands'][k].get('origin')=='reference']
    return result
