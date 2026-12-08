#!/usr/bin/env python3
"""Select the live specialist probes affected by the *new* changes.
Shared classification, subscription and generic ingestion changes use offline
regression. A version/release change or an indeterminate diff fails safe to all.
"""
import ast
import json
import os
import subprocess
from pathlib import Path

TARGETS={'dmit','vmrack'}
DIRECT={'dmit_special.py':'dmit','tools/probe-dmit-pids.py':'dmit',
        'vmrack_nuxt.py':'vmrack','tools/probe-vmrack-nuxt.py':'vmrack'}
DATA={'data/seed.json','data/official-seed.json','data/archive-extra.json','data/promotion-catalog.json','data/merchants.json'}
RELEASE={'version.py','.github/workflows/release-2.1.yml'}
def section(source,target):
    tree=ast.parse(source)
    nodes=[]
    for n in tree.body:
        if target=='vmrack' and isinstance(n,ast.ClassDef) and n.name=='VMRack':nodes.append(n)
        elif target=='dmit' and isinstance(n,ast.FunctionDef) and n.name=='dmit_model':nodes.append(n)
        elif isinstance(n,ast.ClassDef) and n.name=='Engine':
            names={'migrate_vmrack_promotions'} if target=='vmrack' else {'migrate_dmit_special','reference_stock','reference_choice'}
            nodes.extend(m for m in n.body if isinstance(m,ast.FunctionDef) and m.name in names)
    return [ast.dump(n,include_attributes=False) for n in nodes]

def merchant_records(raw,target):
    def visit(x):
        if isinstance(x,list):
            for row in x:yield from visit(row)
        elif isinstance(x,dict):
            if x.get('merchant')==target or x.get('id')==target or str(x.get('id','')).startswith(target+':'):
                yield x
            else:
                for v in x.values():yield from visit(v)
    return sorted(json.dumps(x,sort_keys=True,ensure_ascii=False) for x in visit(json.loads(raw or '[]')))

def scope(changed,read,release=False):
    if release or set(changed)&RELEASE or 'radar_config.py' in changed:return set(TARGETS)
    selected={DIRECT[p] for p in changed if p in DIRECT}
    for p in changed:
        if p=='inventory.py':
            before,after=read(p)
            for target in TARGETS:
                if section(before,target)!=section(after,target):selected.add(target)
        elif p in DATA:
            before,after=read(p)
            for target in TARGETS:
                if merchant_records(before,target)!=merchant_records(after,target):selected.add(target)
    return selected

def git(*args):
    return subprocess.check_output(['git',*args],text=True,stderr=subprocess.DEVNULL)

def main():
    manual=os.environ.get('MANUAL_TARGET')
    event=json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    if manual:selected=set(TARGETS) if manual=='all' else {manual}
    else:
        pr=event.get('pull_request') or {}
        head=pr.get('head',{}).get('sha') or os.environ['GITHUB_SHA']
        base=event.get('before') if event.get('action')=='synchronize' or not pr else pr.get('base',{}).get('sha')
        try:
            if not base or base=='0'*40:raise ValueError('unknown previous commit')
            if pr and event.get('action')!='synchronize':base=git('merge-base',base,head).strip()
            changed=git('diff','--name-only',base,head).splitlines()
            def contents(ref,p):
                try:return git('show',ref+':'+p)
                except subprocess.CalledProcessError:
                    # A missing path is a legitimate addition/deletion, but
                    # a missing commit is not; the diff above must succeed.
                    return ''
            selected=scope(changed,lambda p:(contents(base,p),contents(head,p)))
        except (ValueError,subprocess.CalledProcessError,SyntaxError,TypeError) as exc:
            print('Unable to determine scope; running both:',type(exc).__name__)
            selected=set(TARGETS)
    print('Live adapter scope:',sorted(selected))
    with open(os.environ['GITHUB_OUTPUT'],'a') as output:
        for target in sorted(TARGETS):output.write(f'{target}={str(target in selected).lower()}\n')

if __name__=='__main__':main()
