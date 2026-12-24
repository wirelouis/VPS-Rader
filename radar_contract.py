"""Versioned product/query/diagnostic contract, shared across all consumers.

No adapter-specific decisions in query or statistics. Preserve legacy IDs
and fields; project normalized data without fabricating missing values.
"""
import unicodedata
import functools
from decimal import Decimal,InvalidOperation
import math
import radar_config as policy
import radar_time as rt
import registry

VERSION=2
STOCK_LABELS={'in':'有货','out':'缺货'}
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
OPERATION_LABELS={'ok':'正常','degraded':'部分异常','error':'异常','starting':'连接中','idle':'未运行','disabled':'停用'}
COVERAGE_LABELS={'live':'有效观测','low_frequency':'低频','catalogued':'仅目录','pending':'未接入','error':'异常','starting':'连接中','disabled':'停用'}
REASON_LABELS={'identity_conflict':'商品身份冲突','offline':'上游离线','health_stale':'上游过期',
    'stale':'库存过期','future':'时间偏差','missing_time':'缺少时间','health_unknown':'上游状态未知',
    'unknown_stock':'无有效库存信号','no_explicit_stock_signal':'无有效购买证据',
    'no_current_purchase_evidence':'当前无有效购买证据','transport_error':'网络连接失败',
    'expired_observation':'库存观测已过期','expired_http_response':'缓存响应已过期',
    'missing_observation_time':'缺少观测时间','future_observation':'观测时间异常',
    'conflicting_same_timestamp':'同时间戳库存冲突','missing_from_complete_snapshot':'完整快照未收录',
    'awaiting_confirmation':'防误报二次观测','merchant_disabled':'商家停用',
    'confirmed_unlisted':'已核实下架','sales_unavailable':'暂停销售','check_failed':'采集失败','reference_stock':'第三方参考库存'}
TIME_BASIS_LABELS={'product_observation':'商品级观测','merchant_observation':'商家级观测',
    'direct_check':'直连检查','source_snapshot':'上游快照','upstream_event':'上游事件',
    'legacy_unspecified':'旧记录（未注明依据）'}

def fold(value):
    return unicodedata.normalize('NFKC',str(value if value is not None else '')).casefold().strip()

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

def valid_observations(rows,now,newest=False):
    fresh_rows=[o for o in rows if (o['status'] in ('in','out') or
        o['source']=='ppflight' and o['status']=='unknown') and rt.fresh(o['observed'],now,o['ttl'])]
    # Specialized DMIT evidence and dual-source official/aggregate merchants
    # compete on observation time; the normal primary/backup aggregate priority
    # remains unchanged when they are absent.
    newest=bool(newest and any(o['source'] in policy.DMIT_SPECIAL_SOURCES or o['source'] in policy.OFFICIAL_DUAL_SOURCES for o in fresh_rows))
    valid=sorted(fresh_rows,key=(lambda o:(o['observed'],*observation_rank(o))) if newest else observation_rank,reverse=True)
    if newest and valid:
        # Conflicting evidence at the newest identical observation time is not
        # proof of availability. Never fall through to an older positive.
        latest=valid[0]['observed']
        if len({o['status'] for o in valid if o['observed']==latest})>1:return []
        # Older observations are not allowed to resurrect a newer known out.
        return [o for o in valid if o['status']==valid[0]['status']]
    return valid

def classify(winner,archived=False):
    # Lifecycle is evidence provenance, not a third stock classification.
    verified=bool(winner and winner['status'] in ('in','out'))
    return ('in' if verified and winner['status']=='in' else 'out',verified)

def verified(p):
    return p.get('status') in ('in','out') and bool(p.get('stock_verified',p.get('inventory_state')=='fresh'))

def observation_class(p):
    """Evidence type, independent of public two-state inventory."""
    if verified(p):return 'verified'
    if p.get('reference_stock'):return 'reference'
    if (p.get('kind')=='historical' or p.get('archived_at')) and not p.get('last_known_stock'):return 'archive_only'
    return 'unobserved'

def promotion_counts(rows):
    from catalog_quality import is_special
    counts={'total':0,'verified':0,'reference':0,'archive_only':0,'unobserved':0}
    merchants=set()
    for p in rows:
        if not is_special(p):continue
        counts['total']+=1;counts[observation_class(p)]+=1;merchants.add(p.get('merchant'))
    counts['merchants']=len(merchants-{None})
    counts['coverage']=counts['verified']/counts['total'] if counts['total'] else None
    return counts

def stock_counts(rows):
    counts={'total':0,'in':0,'out':0,'verified':0,'fast':0,'slow':0,'fallback_out':0}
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
    raw=[p.get(k) for k in ('id','merchant','name','specs','traffic','route','route_raw','category')]+list(p.get('name_aliases') or [])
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
    if code in ('EU','OTHER','UNKNOWN'):return (d.get('region_group') or 'UNKNOWN')==code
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
    from catalog_quality import kind_matches
    if 'merchant' in rule and p.get('merchant') not in rule['merchant']:return False
    if 'kind' in rule and not kind_matches(rule['kind'],p):return False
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
            'coverage_labels':COVERAGE_LABELS,'operation_labels':OPERATION_LABELS,'reason_labels':REASON_LABELS,
            'time_basis_labels':TIME_BASIS_LABELS,'sources':policy.public_sources(),
            'merchants':registry.public_merchants(),'countries':countries,'europe':sorted(cd.EUROPE),
            'region_aliases':region_dictionary(),'route_aliases':cd.ROUTE_ALIASES,
            'route_keys':sorted(cd.ROUTE_KEYS),'folds':folds}

# The historical numeric *_gb and ram_mb fields remain compatibility fields
# for existing saved rules. Exact stated units are preserved independently.
UNIT_BYTES={'B':1,'KB':1000,'MB':1000**2,'GB':1000**3,'TB':1000**4,
            'KIB':1024,'MIB':1024**2,'GIB':1024**3,'TIB':1024**4}

def stated_quantity(patterns,text,legacy):
    if legacy is None:return None
    values={}
    for pattern in patterns:
        for m in pattern.finditer(text):
            amount,unit=m.groups()[:2]
            scale=UNIT_BYTES.get(unit.upper())
            if scale is None:continue # M/G/T shorthand does not identify SI vs IEC
            try:
                number=Decimal(amount);size=number*scale
                if not number.is_finite() or number<=0 or size!=size.to_integral_value():continue
            except (InvalidOperation,ValueError,OverflowError):continue
            values[int(size)]={'amount':format(number,'f'),'unit':unit,'standard_bytes':int(size)}
    return next(iter(values.values())) if len(values)==1 else None

def normalized_product(p):
    """Lossless, nullable structured detail; no inferred renewal/route direction."""
    import catalog_display as cd
    import features
    d=p.get('display') or {};sp=d.get('specs') or cd.product_specs(p)
    text=cd.clean(' '.join(str(p.get(k) or '') for k in ('specs','traffic')))
    ref=set(sp.get('reference_fields',[]))
    provenance=p.get('field_evidence') or {}
    def basis(field,raw_field):
        if field in ref:return {'basis':'reviewed_reference','source':sp.get('reference_url') or None}
        return provenance.get('spec.'+field) or provenance.get(raw_field) or {'basis':'legacy_or_parsed','source':p.get('source') or None}
    def quantity(field,patterns,raw_field,legacy_unit):
        value=sp.get(field)
        if value is None:return None
        return {'legacy_value':value,'legacy_unit':legacy_unit,
                'stated':stated_quantity(patterns,text,value) if field not in ref else None,
                'evidence':basis(field,raw_field)}
    def offer(q,source=None,checked_at=None):
        if not q or q.get('amount') is None:return None
        return {'amount':format(Decimal(str(q['amount'])),'f'),'currency':q['currency'],
                'cycle':q['cycle'],'months':CYCLE_MONTHS.get(q['cycle']),
                'source':source,'checked_at':checked_at}
    current=offer(p.get('price_filter'),(p.get('quote') or {}).get('source'),p.get('price_checked_at'))
    reference=offer(features.price_fields(p.get('price')),p.get('source'))
    country=d.get('country') or None
    code=d.get('location_code') or None
    return {'version':VERSION,'id':p['id'],'merchant':registry.canonical_merchant(p.get('merchant')),
        'external_pid':p.get('pid') or None,'kind':p.get('kind','unclassified'),'is_special':p.get('is_special',p.get('kind')=='special'),'promotion_evidence':p.get('promotion_evidence'),'inventory_observation':observation_class(p),
        'location':{'country':country,'city_code':code if code and '-' in code else None,
                    'datacenter':p.get('datacenter') or None,'original':p.get('region_raw') or p.get('region') or None},
        'resources':{'vcpu':sp.get('cpu'),'memory':quantity('ram_mb',(cd.RAM,cd.RAM_FIRST),'specs','legacy_mib'),
                     'disk':quantity('disk_gb',(cd.DISK,cd.DISK_FIRST),'specs','legacy_gb'),
                     'disk_type':sp.get('disk_type') or None,
                     'traffic':quantity('traffic_gb',(cd.TRAFFIC,cd.TRAFFIC_FIRST),'traffic','legacy_gb'),
                     'traffic_unlimited':True if sp.get('traffic_unlimited') else False if sp.get('traffic_gb') is not None else None,
                     'traffic_reset':p.get('traffic_reset') or None,
                     'bandwidth_mbps':sp.get('bandwidth_mbps'),
                     'bandwidth_in_mbps':sp.get('bandwidth_in_mbps'),
                     'bandwidth_out_mbps':sp.get('bandwidth_out_mbps')},
        'network':{'labels':d.get('route_labels',[]),'scope':d.get('route_scope'),
                   'original':p.get('route_raw') or p.get('route') or None,
                   'directions':None},
        'pricing':{'current':current,'reference':reference,'initial':None,'renewal':None,
                   'original':(p.get('quote') or {}).get('price') or p.get('price') or None},
        'inventory':{'status':p.get('status'),'verified':verified(p),'source':p.get('inventory_source') or None,
                     'checked_at':p.get('stock_checked_at'),'received_at':p.get('stock_received_at'),
                     'changed_at':p.get('stock_changed_at'),'expires_at':p.get('stock_expires_at') or None,
                     'archived_at':p.get('archived_at') or None},
        'field_evidence':provenance}

def record_field_evidence(payload,previous,incoming,source,observed):
    """Persist provenance only when an actual field is adopted; replay does not
    advance metadata or stock timestamps. Keep conflict candidates bounded.
    """
    old=previous or {}
    evidence=dict(old.get('field_evidence') or {})
    for k in ('name','region','route','category','specs','traffic','price','url'):
        value=payload.get(k)
        if value not in (None,'') and value==incoming.get(k) and (not old or old.get(k)!=value):
            evidence[k]={'basis':'accepted_source','source':source,'observed_at':observed or None}
    typed=payload.get('spec_structured') or {};prior=old.get('spec_structured') or {}
    offered=incoming.get('spec_structured') or {}
    for k,value in typed.items():
        if k in offered and value==offered[k] and (not old or prior.get(k)!=value):
            evidence['spec.'+k]={'basis':'accepted_source','source':source,'observed_at':observed or None}
    if evidence:payload['field_evidence']=evidence
