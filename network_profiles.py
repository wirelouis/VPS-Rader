"""Evidence-backed coverage profiles, scoped to product family/datacenter.
Coverage describes advertised or independently observed China-routing intent, not
current stock, a speed guarantee, or a measurement by Radar. Never infer coverage
solely from the provider's name or a single upstream AS number.
"""
import re,urllib.parse
from functools import lru_cache

AS_OF='2026-12-07'
TRI='三网优化'
SEPARATE='三网各自优化'
DIRECT='三网直连'
# Every rule has a stable ID, exact provider scope, family expression, and sources.
# "community" / "directory" evidence is not an official carrier guarantee.
RULES=(
 ('dmit-pro','dmit',r'^(?:LAX|HKG|TYO)[.](?:(?:AN|AS)\d+[.])?PRO[.]', '', (TRI,'CN2 GIA'), 'official+community',
  ('https://www.dmit.io/pages/cloud-instance','https://www.dmit.io/pages/location/los-angeles','https://vpsduo.com/review/dmit-tyo-pro-tiny-review.html')),
 ('dmit-lax-eb','dmit',r'^LAX[.](?:(?:AN|AS)\d+[.])?EB[.]', '', (TRI,'9929','CMIN2'), 'official+community',
  ('https://www.dmit.io/pages/cloud-instance','https://vpsduo.com/review/dmit-lax-eb-corona-review.html')),
 ('vmiss-tri-dc2','vmiss',r'^US[. -]LA[. -]TRI[. -]DC2(?:[. -]|$)',r'(?<![\w])(?:us-los-angeles-tri-dc2|us-los-angeles-bgp)(?![\w-])',(TRI,), 'official',
  ('https://app.vmiss.com/store/us-los-angeles-bgp?language=chinese',)),
 ('vmiss-la-tri','vmiss',r'^US[. -]LA[. -]TRI(?:[. -]|$)',r'(?<![\w])us-los-angeles-tri(?![\w-])',(TRI,SEPARATE,'CN2 GIA','9929','CMIN2'), 'official+directory',
  ('https://app.vmiss.com/store/us-los-angeles-tri?language=chinese','https://stock.pickmyvps.com/store/vmiss/us-lax?c=xj9lszwqqt')),
 ('vmiss-jp-tri','vmiss',r'^JP[. -](?:TKY|TYO)[. -]TRI(?:[. -]|$)',r'(?<![\w])jp-tokyo-tri(?![\w-])',(TRI,), 'official',
  ('https://app.vmiss.com/store/jp-tokyo-tri?language=chinese',)),
 ('vmiss-la-9929','vmiss',r'^US[. -]LA[. -]9929(?:[. -]|$)',r'(?<![\w])us-los-angeles-9929(?![\w-])',(TRI,'9929','CMIN2'), 'community+directory',
  ('https://www.nodeseek.com/post-1104050-1','https://vpsding.com/vmiss/')),
 ('vmiss-la-cmin2','vmiss',r'^US[. -]LA[. -]CMIN2(?:[. -]|$)',r'(?<![\w])us-los-angeles-cmin2(?![\w-])',(TRI,'CMIN2'), 'directory',
  ('https://vpsding.com/vmiss/',)),
 ('vmiss-la-cn2','vmiss',r'^US[. -]LA[. -]CN2(?:[. -]|$)',r'(?<![\w])us-los-angeles-cn2(?![\w-])',(TRI,'CN2 GIA'), 'directory',
  ('https://vpsding.com/vmiss/',)),
 ('datawave-lax-premium','datawave',r'\bLAX\s+PREMIUM\b','',(TRI,'CN2 GIA','9929','CMIN2'), 'community+directory',
  ('https://www.nodeseek.com/post-909399-1','https://stock.pickmyvps.com/store/datawave/us-lax')),
 ('datawave-jp-pro','datawave',r'\bJP\s+PRO\b',r'(?<![\w])c51(?![\w])',('SoftBank',), 'directory',
  ('https://stock.pickmyvps.com/store/datawave/jp?c=tk0pbnpym4',)),
 ('ppflight-lift','ppflight',r'(?<![A-Za-z0-9])LIFT(?![A-Za-z0-9])','',(TRI,'CN2 GIA','CUGVIP','CMIN2'), 'official+community+directory',
  ('https://status.ppflight.com/','https://stock.pickmyvps.com/store/ppflight','https://idcflare.com/t/topic/150962')),
 ('ppflight-glide','ppflight',r'(?<![A-Za-z0-9])GLIDE(?![A-Za-z0-9])','',(TRI,'9929','CMIN2'), 'official+community+directory',
  ('https://status.ppflight.com/','https://stock.pickmyvps.com/store/ppflight')),
 ('ppflight-cn2','ppflight',r'^CN2(?:[ ._-]|$)','',(TRI,'CN2 GIA'), 'official',
  ('https://status.ppflight.com/',)),
 ('vmrack-l3','vmrack',r'^L3(?:[.]VPS[.]|\s+年付)','',(TRI,SEPARATE,'CN2 GIA','9929','CMIN2'), 'community+directory',
  ('https://vmrack.vpszdm.com/','https://iwanlab.com/vmrack-test/')),
 ('vmrack-l2','vmrack',r'^L2[.]VPS[.]','',(TRI,), 'directory',
  ('https://vmrack.vpszdm.com/',)),
 ('panstar-lax-premium','panstar',r'^LAX\s+PREMIUM(?:\s+DC2)?\s+LAXPRE(?:[.]DC2|[.]LC)?(?:\s|$)|^LAXPRE(?:[.]DC2|[.]LC)?(?:\s|$)',r'(?<![\w])(?:p15|p36)(?![\w])',(TRI,'CN2','9929','CMIN2'), 'community+directory',
  ('https://stock.pickmyvps.com/store/panstar/us-lax?c=7eg8g2nc2q','https://stock.pickmyvps.com/store/panstar/us-lax?c=giyiboak3i')),
 ('panstar-de-pro','panstar',r'^DE\s+PRO\b|^DEPRO(?:[.]LC)?(?:\s|$)',r'(?<![\w])p21(?![\w])',(TRI,'9929'), 'directory',
  ('https://vpsding.com/panstar/','https://stock.pickmyvps.com/browse?country=DE&m=panstar')),
 ('panstar-jp-plus','panstar',r'^JP\s+PLUS\b|^JPPLUS(?:[.]LC)?(?:\s|$)',r'(?<![\w])p20(?![\w])',(TRI,), 'directory',
  ('https://vpsding.com/sanwang/',)),
 ('zgo-la-optimised','zgovps',r'^LOS ANGELES AMD OPTIMI[ZS]ED VPS(?:\s|$)',r'(?<![\w])los-angeles-amd-optimised-vps(?![\w-])',(TRI,'CN2 GIA','9929','CMIN2'), 'directory',
  ('https://vpsding.com/sanwang/','https://la3.zgocloud.org/')),
 ('gomami-lax-pulse','gomami',r'^LAX[.]PULSE[.]',r'(?<![\w])lax-pulse(?![\w-])',(TRI,'CN2 GIA','9929','CMIN2'), 'directory',
  ('https://vpsding.com/gomami/',)),
 ('gomami-fra-pulse','gomami',r'^FRA[.]PULSE[.]',r'(?<![\w])fra-pulse(?![\w-])',(TRI,'CN2 GIA','9929','CMIN2'), 'directory',('https://stock.pickmyvps.com/store/gomami/de-fra?c=02q7bs1vrd',)),
 ('gomami-jpn-pulse','gomami',r'^JPN[.]PULSE[.]',r'(?<![\w])jpn-pulse(?![\w-])',(TRI,'CN2 GIA','9929','CMIN2'), 'official+community+directory',
  ('https://gomami.io/store/jpn-pulse','https://stock.pickmyvps.com/browse?line=9929&m=gomami','https://vpsding.com/gomami/','https://sites.google.com/view/xiaoyusuisuinian/%E4%B8%89%E7%BD%91%E4%BC%98%E5%8C%96%E6%97%A5%E6%9C%ACvpsjpn-pulse-%E4%BA%94%E6%A1%A3%E5%A5%97%E9%A4%90%E6%80%8E%E4%B9%88%E9%80%89%E4%B8%89%E7%BD%91%E5%9B%9E%E7%A8%8B%E8%A1%A8%E7%8E%B0%E4%B8%8E%E7%A7%BB%E5%8A%A8%E4%B8%8A%E8%A1%8C%E9%99%90%E5%88%B6%E5%85%88%E7%9C%8B%E6%B8%85%E6%A5%9A')),
)
COMPILED=tuple((rid,m,re.compile(n,re.I) if n else None,re.compile(g,re.I) if g else None,labels,basis,urls) for rid,m,n,g,labels,basis,urls in RULES)
BWH_OFFICIAL='https://bandwagonhost.com/cn2gia-vps.php'
BWH_DC='https://bwgzw.com/los-angeles-datacenters.html'
BWH_COMMUNITY='https://linux.do/t/topic/1541496'
BWH_BOX='https://zhichao.org/posts/bwh'
BWH_PLAN='https://www.bwghost.me/engine-room.html'

def result(rid,labels,basis,urls,scope='fixed',suppress=False):
    return {'id':rid,'labels':tuple(labels),'basis':basis,'sources':tuple(urls),'scope':scope,'suppress_family_line':suppress}

def bwh(name,group,url,region):
    # Explicit provider facility IDs / fixed SKUs outrank a broad family title.
    # A migratable E-Commerce plan can appear as multiple selectable variants;
    # do not equate an inherited plan name with each selected physical route.
    if re.search(r'\b(?:FREMONT|DUBAI|USCA_FMT\w*|AEDXB_1)\b',name,re.I) or re.fullmatch(r'(?:MINICHICKEN|THE CHICKEN)',name,re.I):
        return result('bwh-nonoptimized-location',(), 'community',(BWH_PLAN,),suppress=True)
    gia=bool(re.search(r'CN2[\s._-]*GIA|ECOMMERCE\s+SLA',name+' '+group,re.I))
    if re.search(r'\bUSCA_5\b|ECOMMERCE\s+SLA\s+LOS ANGELES',name,re.I):
        return result('bwh-sla',(TRI,'CN2 GIA'),'community',(BWH_DC,))
    if re.search(r'\bUSCA_9\b|^THE DC9 PLAN$',name,re.I) or gia and re.search(r'\bCORESITE\s+LA2\b',name,re.I):
        return result('bwh-dc9',(TRI,SEPARATE,'CN2 GIA','AS10099','CMIN2'),'official',(BWH_OFFICIAL,BWH_DC))
    if re.search(r'\bUSCA_6\b|^THE DC6 PLAN$',name,re.I) or gia and re.search(r'\bLAX10\b',name,re.I):
        return result('bwh-dc6',(TRI,'CN2 GIA'),'official+community',(BWH_OFFICIAL,BWH_DC))
    if re.fullmatch(r'(?:BIGGERBOX-PRO|MEGABOX(?:-PRO)?)',name,re.I) or re.search(r'\bUSCA_1\b',name,re.I):
        return result('bwh-box-pro',(TRI,SEPARATE,'CN2 GIA','CMIN2'),'community',(BWH_BOX,BWH_COMMUNITY))
    if re.fullmatch(r'(?:MINIBOX|BIGGERBOX|POWERBOX)',name,re.I) or re.search(r'\bUSCA_99\b',name,re.I):
        return result('bwh-box-dc99',(TRI,'CN2 GIA'),'community',(BWH_BOX,'https://dc99.bwg.net/'))
    if re.fullmatch(r'(?:SAKURABOX|THE TOKYO PLAN(?: V2)?)',name,re.I) or re.search(r'\bJPTYO_39\b',name,re.I):
        return result('bwh-tokyo-cmi',(TRI,'CMI'),'community',(BWH_BOX,BWH_COMMUNITY))
    if re.fullmatch(r'THE AMSTERDAM PLAN',name,re.I) or re.search(r'\bEUNL_1\b',name,re.I):
        return result('bwh-amsterdam-dc1',(TRI,SEPARATE,'CN2 GIA','9929','CMIN2'),'community',(BWH_COMMUNITY,))
    if re.search(r'\b(?:USCA_SJC5|USNY_8|CABC_6|HKHK_8|JPTYO_8|JPOS_6|SG_1)\b',name,re.I):
        return result('bwh-known-optimized-dc',(TRI,'CN2 GIA'),'community',(BWH_COMMUNITY,BWH_PLAN))
    if gia and re.search(r'\b(?:HONG KONG|TOKYO|OSAKA|SINGAPORE)\s+CN2[\s._-]*GIA\b|\bSAN JOSE\s+EQUINIX\s+SV10\b',name,re.I):
        return result('bwh-fixed-gia',(TRI,'CN2 GIA'),'official+community',(BWH_OFFICIAL,BWH_COMMUNITY,'https://www.bandwagonhost.net/16475.html'))
    # Generic GIA-E family and THE PLAN may select an optimized DC. A selection
    # whose actual network is ambiguous must not be labeled as that DC.
    try:selected=any(k.lower().startswith('configoption[') for k in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query))
    except ValueError:selected=False
    if not selected and (re.fullmatch(r'CN2[\s._-]*GIA[\s._-]*E\s+\d+[GT]',name,re.I) or re.fullmatch(r'THE PLAN(?: V2| 2024)?',name,re.I)):
        return result('bwh-selectable-optimized',(TRI,'CN2 GIA'),'official+community',(BWH_OFFICIAL,BWH_PLAN),'selectable')
    if selected and gia:
        return result('bwh-unresolved-selected-location',(),'unresolved',(BWH_OFFICIAL,),suppress=True)
    return None

@lru_cache(maxsize=32768)
def resolve(merchant,name,group,url,region):
    if merchant=='bwh':return bwh(name,group,url,region)
    for rid,m,n,g,labels,basis,urls in COMPILED:
        if merchant==m and ((n and n.search(name)) or (g and g.search(group))):
            return result(rid,labels,basis,urls)
    return None
