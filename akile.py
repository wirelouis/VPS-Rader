"""Akile public VPS catalogue. Stock comes from documented per-plan stock, not a buy button."""
import json,time
from decimal import Decimal
from features import price_fields
from inventory import Adapter,env_int
from discovery import direct_time,digest

API='https://api.akile.io/api/v1/api/storeApi/GetVpsStore'
DOC='https://api.akile.io/swagger/ui/index.html'
HOSTS={'api.akile.io','api.akile.ai'}


def checked_id(value):
    if isinstance(value,int) and not isinstance(value,bool) and value>0:return str(value)
    raise ValueError('invalid Akile area, node or plan ID')


def text(value,limit=200):
    return ' '.join(value.split())[:limit] if isinstance(value,str) else ''


def quote(plan):
    # Verified against the public shop: integer CNY cents, cycle 1/month and 12/year.
    # One source quote per plan: prefer monthly, then annual; ambiguous values are not used.
    rates=plan.get('price_datas');amounts={1:set(),12:set()}
    if not isinstance(rates,list):return ''
    for rate in rates:
        if not isinstance(rate,dict):continue
        cycle=rate.get('cycle');price=rate.get('price')
        if type(cycle) is int and cycle in amounts and type(price) is int and 0<price<=1000000000:
            amounts[cycle].add(price)
    for cycle,label in ((1,'month'),(12,'year')):
        if len(amounts[cycle])==1:return f'CNY {Decimal(next(iter(amounts[cycle])))/100:.2f} {label}'
    return ''


def specs_and_traffic(plan):
    parts=[]
    for field,unit in (('cpu','vCPU'),('memory','MB RAM'),('disk','GB disk'),('bandwidth','Mbps')):
        v=plan.get(field)
        if type(v) is int and v>0:parts.append(f'{v} {unit}')
    flow=plan.get('flow');traffic=f'{flow} GB/month' if type(flow) is int and flow>0 else 'Unlimited' if type(flow) is int and flow==0 else ''
    return ' / '.join(parts),traffic


def parse_store(raw):
    if not isinstance(raw,dict) or type(raw.get('status_code')) is not int or raw['status_code']!=0:raise ValueError('Akile store did not report success')
    data=raw.get('data');areas=data.get('areas') if isinstance(data,dict) else None
    if not isinstance(areas,list) or not areas or len(areas)>200:raise ValueError('invalid Akile area list')
    rows=[];seen=set()
    for area in areas:
        if not isinstance(area,dict):raise ValueError('invalid Akile area')
        aid=checked_id(area.get('id'));region=text(area.get('area_name'));nodes=area.get('nodes')
        if not region or not isinstance(nodes,list) or len(nodes)>500:raise ValueError('invalid Akile node list')
        for node in nodes:
            if not isinstance(node,dict):raise ValueError('invalid Akile node')
            nid=checked_id(node.get('id'));group=text(node.get('group_name'));plans=node.get('plans')
            if not group or 'plans' not in node:raise ValueError('invalid Akile plan list')
            if plans is None:continue # Observed empty node groups; never infer sold-out stock.
            if not isinstance(plans,list) or len(plans)>1000:raise ValueError('invalid Akile plan list')
            for plan in plans:
                if not isinstance(plan,dict):raise ValueError('invalid Akile plan')
                pid=checked_id(plan.get('id'));name=text(plan.get('plan_name'))
                uid=':'.join((aid,nid,pid));key='akile:official:'+digest(uid)
                if not name or key in seen:raise ValueError('missing or duplicate Akile plan identity')
                seen.add(key)
                if len(seen)>10000:raise ValueError('too many Akile plans')
                stock=plan.get('stock');pre=plan.get('is_pre_sale')
                state='out' if pre is True else ('in' if stock>0 else 'out') if type(stock) is int and stock>=0 and pre is False else 'unknown'
                specs,traffic=specs_and_traffic(plan)
                item=dict(id=key,merchant='akile',pid='',name=name if name.casefold().startswith(group.casefold()) else group+' · '+name,region=region,route='',price=quote(plan),specs=specs,traffic=traffic,kind='unclassified',url='https://akile.ai/zh-cn/shop/server',source=DOC,note='Akile 官方商店；库存按地区、节点和套餐隔离；预售不推送；报价优先月付，其次年付。')
                rows.append((item,uid,state))
    if not rows:raise ValueError('empty Akile plan list')
    return rows


class Akile(Adapter):
    def __init__(self,e):super().__init__(e,'akile',env_int('AKILE_INTERVAL',60,30))
    def snapshot(self):
        requested=int(time.time())
        code,h,body,final=self.e.merchant_get('akile',API,{'Accept':'application/json','Cache-Control':'no-cache'},timeout=20,allowed_hosts=HOSTS)
        if code!=200:raise ValueError('Akile store HTTP '+str(code))
        rows=parse_store(json.loads(body));now=int(time.time());ttl=max(self.e.ttl,self.interval*3);ts=direct_time(h,now,ttl);seen=set();valid=0
        with self.e.core.db(write=True) as c:
            for item,uid,state in rows:
                key=self.e.identity(c,self.name,item,uid);seen.add(key)
                if ts is not None and (state=='unknown' or not price_fields(item['price'])):
                    c.execute('DELETE FROM quotes WHERE product=? AND source=? AND last_seen<=?',(key,self.name,ts))
                self.e.ingest(c,self.name,item,uid,state if ts is not None else 'unknown',ts,now,ttl=ttl,record_quote=state in ('in','out'))
                if ts is not None and state in ('in','out'):
                    from gap_review import reconcile_akile
                    reconcile_akile(self.e,c,item,uid,now)
                valid+=int(ts is not None and state in ('in','out'))
            if ts is not None:self.e.reconcile_snapshot(c,self.name,seen,requested)
        if not valid:raise ValueError(f'{len(rows)} Akile plans, no valid current stock')
        return f'{valid}/{len(rows)} 个 Akile 套餐有明确库存（官方商店）'
