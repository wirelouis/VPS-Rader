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
        # Inspect the public schema, never print credentials or full payload URLs.
        try:
            raw=app.http_json(app.API+'/products')
            source_rows=inventory.payload_rows(raw,('products','data','items','results'))
            shape=collections.Counter(k for r in source_rows for k in r)
            print('RAW_SHAPE '+json.dumps({'fields':dict(shape),'spec_fields':dict(collections.Counter(k for r in source_rows if isinstance(r.get('spec'),dict) for k in r['spec'])),'price_fields':dict(collections.Counter(k for r in source_rows if isinstance(r.get('price'),dict) for k in r['price']))},ensure_ascii=False),flush=True)
            seen=set()
            for r in source_rows:
                m=app.merchant(app.pick(r,'merchant','merchant_id','merchantId','provider','vendor','store'))
                p=app.normalize(r)
                if not p:continue
                key=(m,bool(p.get('specs')),bool(p.get('price')),bool(p.get('url')))
                if key in seen:continue
                seen.add(key)
                allowed=('name','spec','spec_text','specs','description','traffic','price','price_text','currency','billing_cycle','cycle','period','line','network','routing','route','category','region','location','pid')
                sample={k:r[k] for k in allowed if k in r}
                print('RAW_SAMPLE '+json.dumps({'merchant':m,'parsed':{k:p.get(k) for k in ('name','specs','traffic','price','route')},'raw':sample,'url_fields':[k for k in r if 'url' in k.lower() or 'link' in k.lower()]},ensure_ascii=False,default=str)[:2400],flush=True)
        except Exception as ex:print('RAW_AUDIT_FAILED '+type(ex).__name__+' '+str(ex)[:120],flush=True)
        rows=app.products();baseline={}
        quality=collections.Counter();per_merchant=collections.defaultdict(collections.Counter)
        for p in rows:
            d=p['display'];k=per_merchant[p['merchant']];k['total']+=1
            for key,ok in [('config',d.get('has_specs')),('price',bool(p.get('price') or (p.get('quote') or {}).get('price'))),('product_link',d.get('link_kind')=='product'),('any_link',bool(d.get('product_url') or d.get('merchant_url'))),('visible',d.get('browseable'))]:
                if ok:quality[key]+=1;k[key]+=1
            for route in ('cn2','cn2 gia','9929','cmin2'):
                if route in d.get('route_keys',[]):quality[route]+=1;k[route]+=1
        print('DISPLAY_QUALITY '+json.dumps({'total':len(rows),'quality':dict(quality),'merchants':{m:dict(k) for m,k in per_merchant.items()}},ensure_ascii=False),flush=True)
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
