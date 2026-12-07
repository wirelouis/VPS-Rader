"""Single runtime policy registry. Only public numeric/boolean settings are exported.

Existing environment names and bounds remain compatible. No private URL or
credential is exposed by the public contract.
"""
import os
from types import MappingProxyType

# default, minimum. All consumers use these same values.
INTEGER_SETTINGS = {
    'POLL_INTERVAL': (30, 15), 'OBSERVATION_TTL': (120, 1),
    'KUNAI_INTERVAL': (60, 30), 'PPFLIGHT_INTERVAL': (30, 30),
    'DMITEA_INTERVAL': (120,120), 'DMITQIXI_INTERVAL': (120,120), 'DMITDING_INTERVAL': (180,180), 'WHMCS_INTERVAL': (180, 60), 'WHMCS_REQUEST_GAP': (6, 6),
    'WHMCS_MAX_PER_MERCHANT': (4, 1), 'VMRACK_INTERVAL': (120, 60),
    'CONFIRM_GAP': (20, 3), 'RESTOCK_COOLDOWN': (20, 0),
    'DISCOVERY_INTERVAL': (300, 180), 'DISCOVERY_GAP': (10, 6),
    'DISCOVERY_CONCURRENCY': (4, 1), 'DISCOVERY_MAX_PAGES': (12, 1),
    'DETAIL_INTERVAL': (180, 120), 'DETAIL_MAX_PRODUCTS': (12, 1),
    'OVH_INTERVAL': (300, 120), 'NOTIFICATION_TTL': (120, 30),
    'BUHUOLE_INTERVAL': (600, 300), 'SPACEVPS_INTERVAL': (300, 120),
    'AKILE_INTERVAL': (60, 30), 'CUBECLOUD_INTERVAL': (180, 120),
}
BOOLEAN_SETTINGS = {k+'_ENABLED': k not in ('BUHUOLE','SPACEVPS')
                    for k in ('STOCKPING','KUNAI','SSE','PPFLIGHT','WHMCS','DMITEA','DMITQIXI','DMITDING',
                              'VMRACK','VMRACK_RENDER','DISCOVERY','OVH','BUHUOLE','SPACEVPS',
                              'AKILE','CUBECLOUD')}
API_DEFAULTS = {
    'STOCKPING_API': 'https://stockping.meowvps.com/v1',
    'KUNAI_API': 'https://ai.ikunl.net/v1',
}
GAP_INTERVAL = 300
GAP_TTL = 3600
GAP_BATCH = 6
METADATA_INTERVAL = 3600

# id -> (short label, detailed label, priority, interval setting, cadence)
# Discovery/catalogue-only records never count as valid stock observations.
SOURCE_ROWS = (
    ('dmitea','DMITea','DMITea · 特价观测',350,'DMITEA_INTERVAL','fast'),
    ('dmitqixi','大鸟库存','大鸟库存 · 特价观测',340,'DMITQIXI_INTERVAL','fast'),
    ('dmitding','VPS叮','VPS叮 · 特价观测',330,'DMITDING_INTERVAL','fast'),
    ('stockping','StockPing','StockPing',300,'POLL_INTERVAL','fast'),
    ('kunai','KunAI','KunAI',200,'KUNAI_INTERVAL','fast'),
    ('ppflight','PPFlight','PPFlight 官方 API',400,'PPFLIGHT_INTERVAL','fast'),
    ('akile','Akile','Akile 官方商店',400,'AKILE_INTERVAL','fast'),
    ('cubecloud','CubeCloud','CubeCloud 官方配置页',400,'CUBECLOUD_INTERVAL','fast'),
    ('vmrack','VMRack','VMRack 官方定价页',400,'VMRACK_INTERVAL','fast'),
    ('ovh','OVH','OVH 官方 API',400,'OVH_INTERVAL','fast'),
    ('whmcs','商品页','商家商品页',100,'WHMCS_INTERVAL','fast'),
    ('official','官网','官方公开目录',150,'DISCOVERY_INTERVAL','fast'),
    ('detail','详情页','官方商品详情',160,'DETAIL_INTERVAL','fast'),
    ('custom','自定义','自定义公开接口',340,None,'fast'),
    ('gap','官方定向补测','官方定向补测 · 低频',80,None,'slow'),
    ('buhuole','补货了','补货了 · 小时快照',50,'BUHUOLE_INTERVAL','slow'),
    ('spacevps','星空 VPS','星空 VPS · 上游快照',45,'SPACEVPS_INTERVAL','slow'),
    ('catalog','商品发现','商品发现',0,None,'metadata'),
)
SOURCES = {key: {'id':key,'name':short,'label':label,'priority':priority,
                 'interval_setting':setting,'cadence':cadence,
                 'role':('primary' if key=='stockping' else 'backup' if key=='kunai' else
                         'metadata' if key=='catalog' else 'supplement' if cadence=='slow' else 'direct')}
           for key,short,label,priority,setting,cadence in SOURCE_ROWS}
PRIORITY = {k:v['priority'] for k,v in SOURCES.items() if v['cadence']!='metadata'}
LABELS = {k:v['label'] for k,v in SOURCES.items()}
LOW_FREQUENCY = frozenset(k for k,v in SOURCES.items() if v['cadence']=='slow')
AGGREGATES = frozenset(('stockping','kunai'))
DMIT_SPECIAL_SOURCES=frozenset(('dmitea','dmitqixi','dmitding'))
DIRECT_STOCK_SOURCES = frozenset(('official','detail','whmcs','custom'))
PUBLIC_SOURCES = frozenset(SOURCES)-{'custom'}
PUBLIC_HEALTH_PREFIXES = PUBLIC_SOURCES-{'catalog','detail'}|{'details'}

def env_int(name, default=None, minimum=None):
    if name in INTEGER_SETTINGS:
        default,minimum=INTEGER_SETTINGS[name]
    if default is None or minimum is None:
        raise KeyError('unregistered numeric setting: '+name)
    try:
        return max(minimum,int(os.getenv(name,str(default))))
    except (TypeError,ValueError) as e:
        raise ValueError('invalid integer setting: '+name) from e

def env_bool(name, default=True):
    default=BOOLEAN_SETTINGS.get(name,default)
    raw=os.getenv(name,'1' if default else '0').strip().lower()
    if raw in ('1','true','yes','on'):return True
    if raw in ('0','false','no','off'):return False
    raise ValueError('invalid boolean setting: '+name)

def api_url(name):
    return os.getenv(name,API_DEFAULTS[name]).rstrip('/')

def observation_ttl():
    return max(env_int('POLL_INTERVAL')*3,env_int('OBSERVATION_TTL'))

def source_interval(name,stockping_interval=None):
    prefix=name.split('.')[0]
    prefix={'details':'detail'}.get(prefix,prefix)
    if prefix=='gap':return GAP_INTERVAL
    if prefix=='stockping' and stockping_interval is not None:
        return stockping_interval
    setting=SOURCES.get(prefix,{}).get('interval_setting')
    interval=env_int(setting) if setting else METADATA_INTERVAL
    if name in ('official.bwh','official.vps'):interval=max(interval,METADATA_INTERVAL)
    return interval

def public_settings():
    settings={k:env_int(k) for k in INTEGER_SETTINGS}
    settings['OBSERVATION_TTL']=observation_ttl()
    settings.update({k:env_bool(k) for k in BOOLEAN_SETTINGS})
    return settings

def public_sources():
    return {k:{**v,'interval_s':source_interval(k+'.snapshot') if v['interval_setting'] or k=='gap' else None}
            for k,v in SOURCES.items()}
