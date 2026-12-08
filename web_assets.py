"""Immutable, content-addressed UI assets for each application process.

A path (not a query parameter) changes when its served bytes change. The
deployment is immutable until the process restarts; no mutable stock/session
data is part of this bundle.
"""
import hashlib
import json
from functools import lru_cache
from typing import NamedTuple
from types import MappingProxyType
import radar_contract

TYPES={
    'theme.js':'text/javascript; charset=utf-8',
    'time.js':'text/javascript; charset=utf-8',
    'contract.js':'text/javascript; charset=utf-8',
    'query.js':'text/javascript; charset=utf-8',
    'auth.js':'text/javascript; charset=utf-8',
    'ui.css':'text/css; charset=utf-8',
    'workspace.css':'text/css; charset=utf-8',
    'InterVariable.woff2':'font/woff2',
    'logo.png':'image/png',
}
PAGES={'/':'index.html','/subscriptions':'subscriptions.html'}
IMMUTABLE_CACHE='public, max-age=31536000, immutable, no-transform'
NO_CACHE='no-store, private, max-age=0, must-revalidate, no-transform'

class Asset(NamedTuple):
    name: str
    body: bytes
    content_type: str
    digest: str

    @property
    def path(self):
        return '/assets/'+self.digest+'/'+self.name

class Bundle(NamedTuple):
    assets: object
    pages: object

    def resolve(self,path):
        """Only the explicitly allowed names and their exact current digest.

        Legacy names remain compatible but never receive immutable caching.
        Reject old/incorrect fingerprints instead of serving new bytes under
        an immutable address belonging to a different release.
        """
        parts=path.split('/')
        if len(parts)==3 and parts[:2]==['','assets']:
            asset=self.assets.get(parts[2])
            return (asset,False) if asset else (None,False)
        if len(parts)==4 and parts[:2]==['','assets']:
            asset=self.assets.get(parts[3])
            return (asset,True) if asset and parts[2]==asset.digest else (None,False)
        return None,False

def build_bundle(web_root,contract_js):
    assets={}
    def add(name,body):
        assets[name]=Asset(name,body,TYPES[name],hashlib.sha256(body).hexdigest())
    # Fingerprint CSS after substituting its dependent font address. A changed
    # font therefore also changes the referencing CSS digest automatically.
    for name in TYPES:
        if name in ('ui.css','workspace.css'):continue
        add(name,contract_js if name=='contract.js' else (web_root/name).read_bytes())
    for name in ('ui.css','workspace.css'):
        body=(web_root/name).read_bytes()
        for dependency,asset in assets.items():
            body=body.replace(('/assets/'+dependency).encode(),asset.path.encode())
        add(name,body)
    pages={}
    for path,filename in PAGES.items():
        body=(web_root/filename).read_bytes()
        for name,asset in assets.items():
            body=body.replace(('/assets/'+name).encode(),asset.path.encode())
        pages[path]=body
    return Bundle(MappingProxyType(assets),MappingProxyType(pages))

@lru_cache(maxsize=1)
def bundle(web_root):
    # The contract includes deployment settings, so hash its actual generated
    # JavaScript rather than the Python source or application version number.
    contract_js=('globalThis.RadarContract='+json.dumps(
        radar_contract.public_contract(),ensure_ascii=True,separators=(',',':'))+';').encode()
    return build_bundle(web_root,contract_js)
