#!/usr/bin/env python3
"""Isolated, read-only audit of current public source metadata. Never sends Telegram."""
import collections,json,pathlib,sys,tempfile,os,importlib.util
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import app,inventory,catalog_display
def main():
    with tempfile.TemporaryDirectory() as tmp:
        app.DB=tmp+'/audit.db';app.init()
        e=app.ENGINE
        for adapter in (inventory.Aggregate(e,'stockping',app.API,app.INTERVAL),inventory.PPFlight(e)):
            try:print(adapter.name,adapter.snapshot(),flush=True)
            except Exception as ex:print(adapter.name,type(ex).__name__,str(ex)[:160],flush=True)
        rows=app.products();baseline={}
        if len(sys.argv)>1:
            spec=importlib.util.spec_from_file_location('baseline_display',sys.argv[1]);old=importlib.util.module_from_spec(spec);spec.loader.exec_module(old)
            before=[old.decorate(p)['display'] for p in rows];baseline={'tri':sum('三网优化' in x['route_labels'] for x in before),'missing':sum(not x['country'] for x in before),'by_merchant':dict(collections.Counter(p['merchant'] for p,x in zip(rows,before) if '三网优化' in x['route_labels']))}
        tri=collections.Counter();separate=collections.Counter();rules=collections.Counter();selectable=0;missing=collections.defaultdict(list);other=collections.Counter();labels=collections.Counter()
        for p in rows:
            d=p['display'];labels.update(d['route_labels'])
            if '三网优化' in d['route_labels']:tri[p['merchant']]+=1
            if '三网各自优化' in d['route_labels']:separate[p['merchant']]+=1
            if d.get('route_scope')=='selectable':selectable+=1
            profile=catalog_display.route_profile(p)
            if profile:rules[profile['id']]+=1
            if not d['country']:missing[p['merchant']].append({k:p.get(k) for k in ('name','region','region_raw','route','route_raw','category','url','specs')})
            elif d['region_group']=='OTHER':other[d['country']]+=1
        print('CATALOG_AUDIT '+json.dumps({'total':len(rows),'baseline':baseline,'tri':dict(tri),'separate':dict(separate),'selectable':selectable,'profiles':dict(rules),'routes':dict(labels),'other':dict(other),'missing':{k:len(v) for k,v in missing.items()}},ensure_ascii=False),flush=True)
        # Group by actual merchant category/route and keep the family names visible.
        groups=collections.defaultdict(list)
        for p in rows:
            if p.get('merchant') not in ('bwh','dmit','vmiss','datawave','vmrack','panstar','gomami','zgovps','vps.taxi','hostdare','digitalvirt','akkocloud','saltyfish','novixlink','cubecloud','greencloud','lisahost','rfchost','zorocloud','pqs','lightlayer'):continue
            k=(p['merchant'],str(p.get('category') or ''),str(p.get('route_raw') or ''),str(p.get('route') or ''),str(p.get('display',{}).get('location_code') or ''))
            groups[k].append(p)
        for k,ps in sorted(groups.items()):
            print('ROUTE_GROUP '+json.dumps({'merchant':k[0],'category':k[1],'raw':k[2],'route':k[3],'region':k[4],'count':len(ps),'tri':sum('三网优化' in p['display']['route_labels'] for p in ps),'examples':[{'name':p['name'],'url':p.get('url',''),'specs':p.get('specs','')} for p in ps[:3]]},ensure_ascii=False),flush=True)
        for m,items in sorted(missing.items(),key=lambda x:-len(x[1])):
            print('MISSING '+json.dumps({'merchant':m,'count':len(items),'examples':items[:4]},ensure_ascii=False),flush=True)
if __name__=='__main__':main()
