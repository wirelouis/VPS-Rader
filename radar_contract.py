"""Versioned product/query/diagnostic contract, shared across all consumers.

No adapter-specific decisions in query or statistics. Preserve legacy IDs
and fields; project normalized data without fabricating missing values.
"""
import unicodedata
import functools
from decimal import Decimal,InvalidOperation
import radar_config as policy
import radar_time as rt
import registry

VERSION=1
STOCK_LABELS={'in':'有货','out':'缺货','archived':'历史停售'}
KIND_LABELS={'special':'特价','historical':'历史款','regular':'常规','unclassified':'未分类'}
CYCLE_MONTHS={'month':1,'quarter':3,'halfyear':6,'year':12}
CYCLE_LABELS={'month':'月付','quarter':'季付','halfyear':'半年付','year':'年付'}
RESOURCE_FIELDS={'min_cpu':'cpu','min_ram':'ram_mb','min_disk':'disk_gb','min_traffic':'traffic_gb','min_bandwidth':'bandwidth_mbps'}
RULE_LABELS={'merchant':'商家','region':'地区','route':'线路','kind':'套餐类型',
             'keyword':'关键词 OR','keyword_all':'关键词 AND','currency':'币种','cycle':'账期',
             'max_price':'付款上限','min_cpu':'CPU 至少','min_ram':'内存至少（MiB）',
             'min_disk':'硬盘至少（兼容 GB）','min_traffic':'流量至少（兼容 GB）','min_bandwidth':'带宽至少（Mbps）'}
HEALTH_LABELS={'ok':'正常','error':'异常','disabled':'停用','starting':'连接中','standby':'待机','stale':'过期'}
MODULE_LABELS={'snapshot':'库存快照','stream':'实时事件流','events':'事件补偿','details':'商品详情'}
COVERAGE_LABELS={'live':'有效观测','low_frequency':'低频','catalogued':'仅目录','pending':'未接入','error':'异常','starting':'连接中','disabled':'停用'}
REASON_LABELS={'identity_conflict':'商品身份冲突','offline':'上游离线','health_stale':'上游过期',
    'stale':'库存过期','future':'时间偏差','missing_time':'缺少时间','health_unknown':'上游状态未知',
    'unknown_stock':'无有效库存信号','no_explicit_stock_signal':'无有效购买证据',
    'no_current_purchase_evidence':'当前无有效购买证据','transport_error':'网络连接失败',
    'expired_observation':'库存观测已过期','expired_http_response':'缓存响应已过期',
    'missing_observation_time':'缺少观测时间','future_observation':'观测时间异常',
    'conflicting_same_timestamp':'同时间戳库存冲突','missing_from_complete_snapshot':'完整快照未收录',
    'awaiting_confirmation':'防误报二次观测','merchant_disabled':'商家停用',
    'confirmed_unlisted':'已核实下架','sales_unavailable':'暂停销售','check_failed':'采集失败'}
TIME_BASIS_LABELS={'product_observation':'商品级观测','merchant_observation':'商家级观测',
    'direct_check':'直连检查','source_snapshot':'上游快照','upstream_event':'上游事件',
    'legacy_unspecified':'旧记录（未注明依据）'}

def fold(value):
    return unicodedata.normalize('NFKC',str(value or '')).casefold().strip()

def resolve_alias(c,key):
    """Follow reviewed durable aliases only; never fabricate an identity."""
    seen=set()
    while key not in seen:
        seen.add(key)
        row=c.execute('SELECT product FROM product_aliases WHERE old_id=?',(key,)).fetchone()
        if not row:return key
        key=row[0]
    raise ValueError('商品身份映射冲突。')

def observation_rank(o):
    return policy.PRIORITY.get(o['source'],0),o['observed'],o['source']

def valid_observations(rows,now):
    return sorted((o for o in rows if (o['status'] in ('in','out') or
        o['source']=='ppflight' and o['status']=='unknown') and rt.fresh(o['observed'],now,o['ttl'])),
        key=observation_rank,reverse=True)

def classify(winner,archived=False):
    verified=bool(not archived and winner and winner['status'] in ('in','out'))
    return ('archived' if archived else 'in' if verified and winner['status']=='in' else 'out',verified)

def verified(p):
    return p.get('status') in ('in','out') and bool(p.get('stock_verified',p.get('inventory_state')=='fresh'))

def stock_counts(rows):
    counts={'total':0,'in':0,'out':0,'archived':0,'verified':0,'fast':0,'slow':0,'fallback_out':0}
    for p in rows:
        state=p.get('status')
        if state not in STOCK_LABELS:
            # Legacy or incomplete input is conservative, not a new public state.
            state='out'
        counts['total']+=1;counts[state]+=1
        if verified(p):
            counts['verified']+=1
            counts['slow' if p.get('inventory_source') in policy.LOW_FREQUENCY else 'fast']+=1
        elif state=='out':counts['fallback_out']+=1
    counts['active']=counts['in']+counts['out']
    counts['coverage']=counts['verified']/counts['active'] if counts['active'] else None
    return counts

def query_projection(p,display):
    """One backend-authored search index; never infer routing in JavaScript."""
    from catalog_display import LOCATIONS
    merchant=registry.ALL_MERCHANTS.get(p.get('merchant'),{})
    aliases=merchant.get('aliases',[])
    country=display.get('country') or '';code=display.get('location_code') or ''
    loc=LOCATIONS.get(code,())
    region=' '.join(str(v) for v in (p.get('region'),p.get('region_raw'),country,
             display.get('location'),code,*loc) if v)
    route=' '.join(display.get('route_labels',[]))
    raw=[p.get(k) for k in ('id','merchant','name','specs','traffic','route','route_raw','category')]
    return {'search_text':fold(' '.join(str(v) for v in (*raw,merchant.get('name'),merchant.get('display_name'),
                 *aliases,display.get('name'),region,route,*display.get('route_keys',[])) if v)),
            'region_search':fold(region),'route_search':fold(route)}

@functools.lru_cache(maxsize=1)
def region_dictionary():
    import catalog_display as cd
    mapping={}
    for alias,key in cd.ALIASES.items():
        row=cd.LOCATIONS[key]
        mapping[fold(alias)]=key if '-' in key else row[0]
    for code in cd.COUNTRY_CODES:mapping[fold(code)]=code
    for code,row in cd.LOCATIONS.items():
        mapping[fold(row[1])]=code if '-' in code else row[0]
    mapping.update({'eu':'EU','europe':'EU','欧洲':'EU','other':'OTHER','其他地区':'OTHER',
                    'unknown':'UNKNOWN','地区未标注':'UNKNOWN','未知地区':'UNKNOWN'})
    return mapping

def region_matches(term,p):
    d=p.get('display') or {};q=fold(term);code=region_dictionary().get(q)
    if not q:return True
    if code in ('EU','OTHER','UNKNOWN'):return d.get('region_group','UNKNOWN')==code
    if code:return code in (d.get('country'),d.get('location_code'))
    return q in d.get('region_search','')

def route_matches(term,p):
    import catalog_display as cd
    q=fold(term)
    if not q:return True
    q=cd.ROUTE_ALIASES.get(q,q);d=p.get('display') or {}
    if q in cd.ROUTE_KEYS:return q in d.get('route_keys',[])
    return q in d.get('route_search','')

def matches(rule,p):
    """Catalogue criteria only; event/price freshness remains an alert gate."""
    if p.get('merchant') in registry.RETIRED:return False
    d=p.get('display') or {}
    for k in ('merchant','kind'):
        if k in rule and p.get(k) not in rule[k]:return False
    if 'region' in rule and not any(region_matches(x,p) for x in rule['region']):return False
    if 'route' in rule and not any(route_matches(x,p) for x in rule['route']):return False
    search=d.get('search_text','')
    if 'keyword' in rule and not any(fold(x) in search for x in rule['keyword']):return False
    if 'keyword_all' in rule and not all(fold(x) in search for x in rule['keyword_all']):return False
    specs=d.get('specs') or {}
    for k,field in RESOURCE_FIELDS.items():
        if k not in rule:continue
        if k=='min_traffic' and specs.get('traffic_unlimited') is True:continue
        value=specs.get(field)
        if value is None or value<rule[k]:return False
    price=p.get('price_filter') or {}
    if {'currency','cycle','max_price'} & rule.keys():
        if not price:return False
        if 'currency' in rule and rule['currency']!=price.get('currency'):return False
        if 'cycle' in rule and rule['cycle']!=price.get('cycle'):return False
        if 'max_price' in rule:
            if not {'currency','cycle'}<=rule.keys():return False
            if price.get('amount') is None or Decimal(str(price['amount']))>Decimal(str(rule['max_price'])):return False
    return True

@functools.lru_cache(maxsize=1)
def public_contract():
    import catalog_display as cd
    # Unicode full case-folding differences are small; JS uses the same
    # dictionary so user keywords are not matched differently by the browser.
    folds={chr(i):chr(i).casefold() for i in range(0x110000) if chr(i).casefold()!=chr(i).lower()}
    countries={row[0]:row[1] for code,row in cd.LOCATIONS.items() if '-' not in code}
    # Some locations have only city entries: preserve country names, not a city as a country.
    countries.update({'BE':'比利时','CH':'瑞士','AT':'奥地利','CZ':'捷克','ES':'西班牙',
                      'IE':'爱尔兰','SE':'瑞典','BG':'保加利亚'})
    return {'version':VERSION,'stock_labels':STOCK_LABELS,'kind_labels':KIND_LABELS,
            'cycle_months':CYCLE_MONTHS,'cycle_labels':CYCLE_LABELS,'resource_fields':RESOURCE_FIELDS,
            'rule_labels':RULE_LABELS,'health_labels':HEALTH_LABELS,'module_labels':MODULE_LABELS,
            'coverage_labels':COVERAGE_LABELS,'reason_labels':REASON_LABELS,
            'time_basis_labels':TIME_BASIS_LABELS,'sources':policy.public_sources(),
            'merchants':registry.public_merchants(),'countries':countries,'europe':sorted(cd.EUROPE),
            'region_aliases':region_dictionary(),'route_aliases':cd.ROUTE_ALIASES,
            'route_keys':sorted(cd.ROUTE_KEYS),'folds':folds}
