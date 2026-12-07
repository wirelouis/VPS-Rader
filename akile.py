"""Akile public VPS catalogue. Stock comes from documented per-plan stock, not a buy button."""
import json,time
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
            if not group or not isinstance(plans,list) or len(plans)>1000:raise ValueError('invalid Akile plan list')
            for plan in plans:
                if not isinstance(plan,dict):raise ValueError('invalid Akile plan')
                pid=checked_id(plan.get('id'));name=text(plan.get('plan_name'))
                uid=':'.join((aid,nid,pid));key='akile:official:'+digest(uid)
                if not name or key in seen:raise ValueError('missing or duplicate Akile plan identity')
                seen.add(key)
                if len(seen)>10000:raise ValueError('too many Akile plans')
                stock=plan.get('stock');pre=plan.get('is_pre_sale')
                state=('in' if stock>0 else 'out') if type(stock) is int and stock>=0 and pre is False else 'unknown'
                # Public schema documents the integer quantity and preorder flag, but not price units
                # or billing cycle enums. Do not guess currency/price from integer amounts.
                cpu=plan.get('cpu');specs=f'{cpu} vCPU' if type(cpu) is int and cpu>0 else ''
                item=dict(id=key,merchant='akile',pid='',name=group+' · '+name,region=region,route=text(plan.get('tag')),price='',specs=specs,traffic='',kind='unclassified',url='https://akile.ai/zh-cn/shop/server',source=DOC,note='Akile 官方商店；库存按地区、节点和套餐隔离，预售或不明状态不推送；价格单位尚未验证。')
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
        with self.e.core.db() as c:
            c.execute('BEGIN IMMEDIATE')
            for item,uid,state in rows:
                key=self.e.identity(c,self.name,item,uid);seen.add(key)
                self.e.ingest(c,self.name,item,uid,state if ts is not None else 'unknown',ts,now,ttl=ttl,record_quote=False)
                valid+=int(ts is not None and state in ('in','out'))
            if ts is not None:self.e.reconcile_snapshot(c,self.name,seen,requested)
        if not valid:raise ValueError(f'{len(rows)} Akile plans, no valid current stock')
        return f'{valid}/{len(rows)} 个 Akile 套餐有明确库存（官方商店）'
