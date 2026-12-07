"""Conservative catalogue metadata normalization; never infer live stock."""
import re
import json
import unicodedata
import urllib.parse
from pathlib import Path

REGIONS={
    'US-LAX':('LAX','Los Angeles','洛杉矶','洛杉磯'),
    'US-SJC':('SJC','San Jose','圣何塞','聖荷西'),
    'US-SEA':('SEA','Seattle','西雅图','西雅圖'),
    'US-NYC':('NYC','New York','纽约','紐約'),
    'US-LAS':('LAS','Las Vegas','拉斯维加斯'),
    'HK':('HKG','Hong Kong','香港','中国香港','中國香港'),
    'JP':('JPN','Japan','日本','TYO','NRT','KIX','Tokyo','Osaka','东京','東京','大阪'),
    'SG':('SGP','SIN','Singapore','新加坡'),
    'TW':('TPE','Taiwan','台湾','臺灣','台灣','中国台湾','中國台灣'),
    'DE':('FRA','Germany','德国','德國','Frankfurt','法兰克福','法蘭克福','Duesseldorf','Düsseldorf'),
    'KR':('ICN','Korea','South Korea','韩国','韓國','首尔','首爾'),
    'UK':('GB','United Kingdom','英国','英國','London','伦敦','倫敦'),
    'AU':('Australia','SYD','Sydney','澳大利亚','澳洲','悉尼'),
    'NL':('AMS','Netherlands','荷兰','荷蘭','Amsterdam'),
    'US':('USA','United States','美国','美國'),
}
ALIAS={v.casefold():k for k,values in REGIONS.items() for v in (k,*values)}
# Match only named line technologies, not marketing words like Premium or Optimized.
NETWORK=re.compile(r'CN2\s*[- ]?\s*GIA(?:[- ]?E)?|CN2\s*[- ]?\s*GT|\bCN2\b|\bCMIN2\b|\bCUII\b|\bAS?9929\b|\b9929\b|\bAS?4837\b|\b4837\b|\bAS?4809\b|\bCTGNET\b|\bAS?10099\b|\bIPLC\b|\bIEPL\b|\bBGP\b|\bNetlab\b|三网优化|三網優化|移动直连|聯通直連|联通直连|电信直连',re.I)
CATEGORY_ID=re.compile(r'^(?:[pc]\d+|gd#\d+|stock|catalog)$',re.I)
# Strong title evidence only. Marketing labels, ordinary low-cost plans and
# coupon/renewal discounts alone are not distinct limited promotion SKUs.
SPECIAL_NAME=re.compile(r'\b(?:black[-_ ]?friday|cyber[-_ ]?monday|anniversary[-_ ](?:special|sale|deal|edition|offer)|birthday[-_ ](?:special|sale|deal|edition)|flash[-_ ](?:sale|deals?)|limited[-_ ](?:edition|offer)|special[-_ ](?:promos?|vps[-_ ]plans|offers?))\b|特价|特價|限量(?:特惠|优惠|優惠|发售|發售|款|版|套餐)|限时优惠|限時優惠|周年庆(?:特惠|限定|专属)|週年慶(?:特惠|限定|專屬)|黑五(?:特惠|限定|专属|專屬|套餐|活动|活動)|(?:年|季|月)付特惠套餐',re.I)
SPECIAL_GROUP=re.compile(r'^(?:(?:20\d{2}[-_ ]?)?(?:black[-_ ]?friday|cyber[-_ ]?monday)(?:[-_ ](?:20\d{2}|specials?|deals?|sale|offers?|vps))*|(?:\d{1,2}(?:st|nd|rd|th)[-_ ])?(?:birthday|anniversary)[-_ ](?:sale|specials?|deals?|offers?|flash[-_ ]sale)(?:[-_ ]20\d{2})?|limited[-_ ]edition(?:[-_ ]vps)?|flash[-_ ]deals?|flash[-_ ]sale|special[-_ ]offers?|special[-_ ]promos?|(?:黑五|周年庆|週年慶|限量)(?:特惠|限定|套餐|活动|活動|专属|專屬))

def region_value(value):
    s=str(value or '').strip()
    return ALIAS.get(s.casefold(),s)

def region_hint(name):
    # Boundaries prevent product-name substrings (e.g. "pro") becoming a location.
    text=str(name or '').replace('_',' ')
    hits=set()
    for key,values in REGIONS.items():
        for v in (key,*values):
            if len(v)<=2 and v.isascii():continue
            pattern=re.escape(v)
            if v.isascii():pattern=r'(?<![A-Za-z0-9])'+pattern+r'(?![A-Za-z0-9])'
            if re.search(pattern,text,re.I):hits.add(key);break
    if any(k.startswith('US-') for k in hits):hits.discard('US')
    return next(iter(hits)) if len(hits)==1 else ''

def group_from_url(url):
    try:
        p=urllib.parse.urlsplit(str(url or ''))
        q=dict(urllib.parse.parse_qsl(p.query))
        route=q.get('rp') or next((k for k in q if k.startswith('/cart/')),p.path)
        m=re.search(r'/(?:store|cart|order/main/packages)/([a-z0-9_-]+)(?:/|$)',route,re.I)
        return m.group(1) if m else ''
    except ValueError:return ''

def non_vps(p):
    # Confirmed pollution in the production export. Do not broadly delete
    # names containing "free" or "software": legitimate VPS may contain these.
    # LisaHost mixes VPS/VDS and explicitly labelled dedicated physical servers.
    # Do not infer product type from price or CPU model alone.
    if p.get('merchant')=='lisahost' and re.search(r'物理机|物理機|母鸡服务器|母雞伺服器|裸金属|bare[ -]metal|dedicated servers?',str(p.get('name') or '')+' '+str(p.get('category') or ''),re.I):
        return True
    # Reviewed official dedicated-server categories, 2026-12-07.
    # AkkoCloud groups 26, 28, 29; ZoroCloud Metal dedicated categories.
    # Exact merchant/PID/name pairs, not an inference from hardware size.
    if p.get('merchant') in ('akkocloud','zorocloud'):
        reviewed = {"akkocloud:133":"美国圣何塞CN2 GIA-E5 2697 V2 PLAN1","akkocloud:134":"美国圣何塞CN2 GIA-E5 2697 V2 PLAN2","akkocloud:135":"美国圣何塞9929-E5 2697 V2 PLAN1","akkocloud:136":"美国圣何塞9929-E5 2697 V2 PLAN2","akkocloud:170":"德国法兰克福CN2 GIA-5950X","akkocloud:171":"德国法兰克福9929-5950x","akkocloud:172":"英国伦敦CN2 GIA-E5 2650 V4","akkocloud:173":"英国伦敦CN2 GIA-Silver 4214","akkocloud:174":"英国伦敦CN2 GIA-AMD EPYC 7552（交付时间预计下单后两周）","zorocloud:10":"KR-Metal-Plus","zorocloud:11":"KR-Metal-Pro","zorocloud:12":"TH-Metal-Plus","zorocloud:120":"HK-Metal-MAX","zorocloud:14":"VN-Metal-Plus","zorocloud:15":"HK-Metal-Host","zorocloud:2":"HK-Metal-Plus","zorocloud:209":"TW-Metal-Plus","zorocloud:3":"HK-Metal-Glod","zorocloud:36":"JP-Metal-Host","zorocloud:4":"HK-Metal-Pro","zorocloud:5":"JP-Metal-Plus","zorocloud:6":"JP-Metal-Pro","zorocloud:7":"JP-Metal-MAX","zorocloud:8":"KH-Metal-Plus","zorocloud:9":"KR-Metal-Max"}
        key=str(p.get('id') or '')
        if key in reviewed and key.split(':',1)[0]==p.get('merchant') and str(p.get('name') or '').casefold()==reviewed[key].casefold():return True
    return p.get('merchant')=='buyvm' and (
        str(p.get('pid') or '')=='1444' and str(p.get('name') or '').casefold().startswith('free software')
        or str(p.get('name') or '').casefold().startswith('free software. powerful software'))
    
def is_special(p):
    flag=p.get('is_special')
    return flag if type(flag) is bool else p.get('kind')=='special'


def kind_matches(values,p):
    """Public legacy rule values remain compatible; historical is independent."""
    special=is_special(p)
    return ('special' in values and special or
            'historical' in values and p.get('kind')=='historical' or
            not special and p.get('kind') in values and p.get('kind')!='special')


def promotion_groups(p):
    # Category may be an opaque upstream ID. Only complete group matches count.
    values=(p.get('category'),group_from_url(p.get('url')),group_from_url(p.get('source')))
    return tuple(dict.fromkeys(unicodedata.normalize('NFKC',str(v)).strip() for v in values if v))


def promotion_evidence(rule, basis, value, url, decision=True):
    return {'rule':rule,'basis':basis,'value':str(value)[:240],'url':str(url or '')[:1200],'decision':bool(decision)}


def reviewed_promotion(p):
    if not p or not p.get('id') or not p.get('merchant'):return None
    name=unicodedata.normalize('NFKC',str(p.get('name') or '')).strip()
    groups=promotion_groups(p)
    try:path=urllib.parse.urlsplit(str(p.get('url') or '')).path
    except ValueError:path=''
    fields={'name_regex':(name,), 'category_regex':groups,'url_path_regex':(path,),
            'id_regex':(str(p['id']),),'pid_regex':(str(p.get('pid') or ''),)}
    for r,patterns in _COMPILED_RULES:
        if p['merchant']!=r['merchant'] or not patterns:continue
        if all(any(pattern.search(x) for x in fields.get(k,())) for k,pattern in patterns.items()):
            value=' / '.join(next(x for x in fields[k] if pattern.search(x)) for k,pattern in patterns.items())
            return promotion_evidence(r['id'],'reviewed_rule',value,r['source'],r['decision'])
    return None


def classify_promotion(p, incoming=None):
    """Metadata-only classification. No stock state, observation or identity is changed.

    Positive evidence persists through source omissions; reviewed negative rules
    may correct legacy classification. An incoming exact identity can contribute
    missing category/name evidence even when curated display metadata is retained.
    """
    rows=[r for r in (p,incoming) if isinstance(r,dict)]
    reviewed=[r for row in rows if (r:=reviewed_promotion(row))]
    decision=next((r for r in reviewed if not r['decision']),None)
    if decision is None:
        decision=next((r for r in reviewed if r['decision']),None)
    if decision is None:
        for row in rows:
            saved=row.get('promotion_evidence')
            if row.get('is_special') is True and isinstance(saved,dict) and saved.get('decision') is True:
                decision=dict(saved);break
    if decision is None:
        for row in rows:
            if row.get('kind')=='special':
                decision=promotion_evidence('legacy-reviewed-special','existing_catalogue',row.get('name'),row.get('source') or row.get('url'));break
    if decision is None:
        for row in rows:
            if not row.get('id') or not row.get('merchant') or non_vps(row):continue
            name=unicodedata.normalize('NFKC',str(row.get('name') or '')).strip()
            if not name or COUPON_ONLY.search(name):continue
            group=next((g for g in promotion_groups(row) if SPECIAL_GROUP.fullmatch(g)),None)
            if group:
                decision=promotion_evidence('explicit-promotion-group','product_group',group,row.get('url') or row.get('source'));break
            if SPECIAL_NAME.search(name):
                decision=promotion_evidence('explicit-promotion-title','product_title',name,row.get('url') or row.get('source'));break
    p=dict(p)
    p['is_special']=bool(decision and decision['decision'])
    if decision:p['promotion_evidence']=decision
    else:p.pop('promotion_evidence',None)
    return p


def normalize(p):
    p=dict(p)
    raw=str(p.get('region_raw') or p.get('region') or '').strip()
    region=region_value(raw) or region_hint(p.get('name'))
    if raw and raw!=region:p['region_raw']=raw
    if not raw and region:p['region_inferred']=True
    if region:p['region']=region
    route=str(p.get('route_raw') or p.get('route') or '').strip()
    group=group_from_url(p.get('url'))
    if group and not p.get('category'):p['category']=group
    if route and not NETWORK.search(route) and (CATEGORY_ID.fullmatch(route) or (group and route.casefold()==group.casefold())):
        p['route_raw']=route;p.setdefault('category',route);p['route']=''
    if not p.get('route'):
        # Only the explicitly named technology is extracted. No guessing from the merchant.
        found=list(dict.fromkeys(m.group(0).upper() for m in NETWORK.finditer(str(p.get('name') or ''))))
        if found:p['route']=' / '.join(found)
    return classify_promotion(p)

def region_matches(term,p):
    needle=region_value(term).casefold()
    return any(needle in str(p.get(k) or '').casefold() or str(term).casefold() in str(p.get(k) or '').casefold() for k in ('region','region_raw'))
,re.I)
COUPON_ONLY=re.compile(r'\bcoupon\b|\bpromo[-_ ]code\b|\bdiscount[-_ ]code\b|优惠码|優惠碼|折扣码|折扣碼|续费折扣|續費折扣',re.I)
_RULE_FILE=Path(__file__).resolve().parent/'data'/'promotion-rules.json'
_PROMOTION_RULES=tuple(json.loads(_RULE_FILE.read_text())['rules'])
_COMPILED_RULES=tuple((r,{k:re.compile(v,re.I) for k,v in r.items() if k.endswith('_regex')}) for r in _PROMOTION_RULES)


def region_value(value):
    s=str(value or '').strip()
    return ALIAS.get(s.casefold(),s)

def region_hint(name):
    # Boundaries prevent product-name substrings (e.g. "pro") becoming a location.
    text=str(name or '').replace('_',' ')
    hits=set()
    for key,values in REGIONS.items():
        for v in (key,*values):
            if len(v)<=2 and v.isascii():continue
            pattern=re.escape(v)
            if v.isascii():pattern=r'(?<![A-Za-z0-9])'+pattern+r'(?![A-Za-z0-9])'
            if re.search(pattern,text,re.I):hits.add(key);break
    if any(k.startswith('US-') for k in hits):hits.discard('US')
    return next(iter(hits)) if len(hits)==1 else ''

def group_from_url(url):
    try:
        p=urllib.parse.urlsplit(str(url or ''))
        q=dict(urllib.parse.parse_qsl(p.query))
        route=q.get('rp') or p.path
        m=re.search(r'/store/([a-z0-9_-]+)(?:/|$)',route,re.I)
        return m.group(1) if m else ''
    except ValueError:return ''

def non_vps(p):
    # Confirmed pollution in the production export. Do not broadly delete
    # names containing "free" or "software": legitimate VPS may contain these.
    # LisaHost mixes VPS/VDS and explicitly labelled dedicated physical servers.
    # Do not infer product type from price or CPU model alone.
    if p.get('merchant')=='lisahost' and re.search(r'物理机|物理機|母鸡服务器|母雞伺服器|裸金属|bare[ -]metal|dedicated servers?',str(p.get('name') or '')+' '+str(p.get('category') or ''),re.I):
        return True
    # Reviewed official dedicated-server categories, 2026-12-07.
    # AkkoCloud groups 26, 28, 29; ZoroCloud Metal dedicated categories.
    # Exact merchant/PID/name pairs, not an inference from hardware size.
    if p.get('merchant') in ('akkocloud','zorocloud'):
        reviewed = {"akkocloud:133":"美国圣何塞CN2 GIA-E5 2697 V2 PLAN1","akkocloud:134":"美国圣何塞CN2 GIA-E5 2697 V2 PLAN2","akkocloud:135":"美国圣何塞9929-E5 2697 V2 PLAN1","akkocloud:136":"美国圣何塞9929-E5 2697 V2 PLAN2","akkocloud:170":"德国法兰克福CN2 GIA-5950X","akkocloud:171":"德国法兰克福9929-5950x","akkocloud:172":"英国伦敦CN2 GIA-E5 2650 V4","akkocloud:173":"英国伦敦CN2 GIA-Silver 4214","akkocloud:174":"英国伦敦CN2 GIA-AMD EPYC 7552（交付时间预计下单后两周）","zorocloud:10":"KR-Metal-Plus","zorocloud:11":"KR-Metal-Pro","zorocloud:12":"TH-Metal-Plus","zorocloud:120":"HK-Metal-MAX","zorocloud:14":"VN-Metal-Plus","zorocloud:15":"HK-Metal-Host","zorocloud:2":"HK-Metal-Plus","zorocloud:209":"TW-Metal-Plus","zorocloud:3":"HK-Metal-Glod","zorocloud:36":"JP-Metal-Host","zorocloud:4":"HK-Metal-Pro","zorocloud:5":"JP-Metal-Plus","zorocloud:6":"JP-Metal-Pro","zorocloud:7":"JP-Metal-MAX","zorocloud:8":"KH-Metal-Plus","zorocloud:9":"KR-Metal-Max"}
        key=str(p.get('id') or '')
        if key in reviewed and key.split(':',1)[0]==p.get('merchant') and str(p.get('name') or '').casefold()==reviewed[key].casefold():return True
    return p.get('merchant')=='buyvm' and (
        str(p.get('pid') or '')=='1444' and str(p.get('name') or '').casefold().startswith('free software')
        or str(p.get('name') or '').casefold().startswith('free software. powerful software'))
    
def normalize(p):
    p=dict(p)
    raw=str(p.get('region_raw') or p.get('region') or '').strip()
    region=region_value(raw) or region_hint(p.get('name'))
    if raw and raw!=region:p['region_raw']=raw
    if not raw and region:p['region_inferred']=True
    if region:p['region']=region
    route=str(p.get('route_raw') or p.get('route') or '').strip()
    group=group_from_url(p.get('url'))
    if group and not p.get('category'):p['category']=group
    if route and not NETWORK.search(route) and (CATEGORY_ID.fullmatch(route) or (group and route.casefold()==group.casefold())):
        p['route_raw']=route;p.setdefault('category',route);p['route']=''
    if not p.get('route'):
        # Only the explicitly named technology is extracted. No guessing from the merchant.
        found=list(dict.fromkeys(m.group(0).upper() for m in NETWORK.finditer(str(p.get('name') or ''))))
        if found:p['route']=' / '.join(found)
    if p.get('kind','unclassified')=='unclassified' and SPECIAL.search(str(p.get('name') or '')+' '+group):
        p['kind']='special'
    return p

def region_matches(term,p):
    needle=region_value(term).casefold()
    return any(needle in str(p.get(k) or '').casefold() or str(term).casefold() in str(p.get(k) or '').casefold() for k in ('region','region_raw'))
