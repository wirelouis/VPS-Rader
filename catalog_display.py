"""Presentation only: preserve original identity, stock, raw text and prices."""
import re,unicodedata,urllib.parse,json
from pathlib import Path
import registry
import radar_contract as contract
import network_profiles
from functools import lru_cache

NUM=r'(\d+(?:\.\d+)?)'
SIZE=NUM+r'\s*(TiB|GiB|MiB|TB|GB|MB|T|G|M)'
COMPACT=re.compile(r'(?<![A-Za-z0-9])(\d{1,3})\s*C\s*(?:[/,·]\s*)?'+SIZE+r'\s*(?:[/,·]\s*)?'+SIZE+r'(?![A-Za-z0-9])',re.I)
SLASH=re.compile(r'(?<![\w.])(\d{1,3})\s*(?:vCPUs?(?:\s*cores?)?|CPU(?:\s*cores?)?|核)\s*/\s*'+SIZE+r'\s*/\s*'+SIZE+r'(?![A-Za-z0-9])',re.I)
CPU=re.compile(r'(?<![\w.])(\d{1,3})\s*(?:vCPUs?(?:\s*(?:cores?|vcores?))?|CPU\s*(?:vcores?|cores?)|vCores?|cores?|核(?:\s*CPU)?)(?![A-Za-z0-9])',re.I)
PAIR=re.compile(r'(?<!\d)(\d{1,3})\s*(?:C|核)\s*(?:[/·]\s*)?(\d+(?:\.\d+)?)\s*(GiB|MiB|GB|MB|G|M)(?![A-Za-z0-9])',re.I)
RAM=re.compile(SIZE+r'\s*(?:(?:DDR[345]|dedicated|ECC)\s*){0,3}(?:RAM|memory|内存|內存)(?![A-Za-z])',re.I)
RAM_FIRST=re.compile(r'(?:RAM|memory|内存|內存)\s*[:：]\s*'+SIZE+r'(?![A-Za-z0-9])',re.I)
DISK=re.compile(SIZE+r'\s*(?:(?:NVMe|SSD|HDD|SATA|pure|dedicated|高性能|固态|固態)\s*){0,5}(?:disk|storage|drive|硬盘|硬碟|NVMe|SSD|HDD)(?![A-Za-z])',re.I)
DISK_FIRST=re.compile(r'(?:disk|storage|硬盘|硬碟)\s*[:：]\s*'+SIZE+r'(?![A-Za-z0-9])',re.I)
BW=re.compile(r'(?<![\d.])'+NUM+r'\s*(Gbps|Mbps|Gbp/s|Mbp/s|Gb/s|Mb/s|Gbit(?:/s)?|Mbit(?:/s)?)(?![A-Za-z])',re.I)
TRAFFIC=re.compile(SIZE+r'\s*(?:/\s*(?:mo(?:nth)?|月)|每月|月流量|流量|(?:monthly\s+)?(?:data\s+)?transfer|(?:monthly\s+)?bandwidth)(?![A-Za-z])',re.I)
TRAFFIC_FIRST=re.compile(r'(?:流量|transfer|monthly\s+traffic|monthly\s+bandwidth)\s*[:：]\s*'+SIZE+r'(?![A-Za-z0-9])',re.I)
AFTER_AT=re.compile(r'@\s*'+SIZE+r'(?![A-Za-z0-9]|/\s*s\b)',re.I)
UNLIMITED=re.compile(r'不限\s*(?:月)?\s*流量|无限\s*流量|無限\s*流量|unmetered\s*(?:monthly\s+)?(?:bandwidth|bw|transfer|traffic)|unlimited\s*(?:monthly\s+)?(?:bandwidth|bw|transfer|traffic)|(?:bandwidth|traffic|transfer)\s*[:：]?\s*(?:unmetered|unlimited)|@\s*不限',re.I)
TYPE=re.compile(r'\b(?:NVMe|SSD|HDD)\b|固态|固態',re.I)

def clean(x):return re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))','',unicodedata.normalize('NFKC',str(x or ''))[:16000]).strip()
def num(x,maximum=1024**4):
    try:
        n=float(x);return n if 0<n<=maximum else None
    except (ValueError,TypeError,OverflowError):return None
def mb(n,u):
    n=num(n);return n*{'M':1,'G':1024,'T':1024**2}[u[0].upper()] if n is not None else None
def unique(values):
    values={round(float(v),4) for v in values if v is not None and v>0}
    if len(values)!=1:return None
    n=values.pop();return int(n) if n.is_integer() else n
def sizes(p,t,div=1):return [v/div for m in p.finditer(t) if (v:=mb(*m.groups())) is not None]

@lru_cache(maxsize=16384)
def specs_for(name,specs,traffic):
    n,s,t=map(clean,(name,specs,traffic));cpus=[];rams=[];disks=[]
    for p in (COMPACT,SLASH):
        for m in p.finditer(s):
            c,a,au,b,bu=m.groups();cpus.append(num(c,1024));rams.append(mb(a,au))
            d=mb(b,bu);disks.append(d/1024 if d is not None else None)
    # Explicit label-first and common merchant resource descriptions.
    cpus += [num(m.group(1),1024) for m in re.finditer(r'(?<![\w.])(?:vCPUs?(?:\s+cores?)?|CPU(?:\s+cores?)?|vCores?|核心数|CPU核数|处理器|處理器)\s*[:：]\s*(\d{1,3})(?![\d.])',s,re.I)]
    cpus += [num(m.group(1),1024) for m in CPU.finditer(s)]
    # RackNerd and other WHMCS stores put a CPU model between the count
    # and the core label (e.g. 2x AMD Ryzen 3900X CPU Cores).
    cpus += [num(m.group(1),1024) for m in re.finditer(r'(?<![\w.])(\d{1,3})\s*[x×]\s*(?:(?:AMD|Intel)\s+[^/;\n]{1,70}?\s+)?(?:v?CPU\s+)?cores?\b',s,re.I)]
    cpus += [num(m.group(1),1024) for m in re.finditer(r'(?<![\w.])(\d{1,3})\s*x\s*vCore\s+CPU\b',s,re.I)]
    rams += sizes(RAM,s)+sizes(RAM_FIRST,s)
    disks += sizes(re.compile(SIZE+r'\s+RAID[- ]?\s*(?:\d+\s*)?(?:(?:NVMe|SSD|HDD)\s*)*(?:storage|disk|drive|HDD|SSD)(?![A-Za-z])',re.I),s,1024)
    disks += sizes(DISK,s,1024)+sizes(DISK_FIRST,s,1024)
    disks += sizes(re.compile(SIZE+r'\s*(?:pure\s+)?(?:NVMe\s+)?(?:SSD|HDD|NVMe)\s*(?:RAID[- ]?\d+\s*)?(?:storage|disk|drive)?',re.I),s,1024)
    disks += sizes(re.compile(r'(?:^|[/;|·\n])\s*(?:System\s+Disk|系统盘|系統盤)\s*[:：]?\s*'+SIZE+r'(?![A-Za-z0-9])',re.I),s,1024)
    disks += sizes(re.compile(SIZE+r'\s*(?:System\s+Disk|系统盘|系統盤)(?![A-Za-z])',re.I),s,1024)
    rams += sizes(re.compile(r'(?:^|[/;|·\n])\s*(?:RAM|memory|内存|內存)\s*[:：]?\s*'+SIZE+r'(?![A-Za-z0-9])',re.I),s)
    disks += sizes(re.compile(r'(?:^|[/;|·\n])\s*(?:NVMe(?:\s+SSD)?|SSD|HDD|disk|storage|硬盘|硬碟)\s*[:：]?\s*'+SIZE+r'(?![A-Za-z0-9])',re.I),s,1024)
    rams += sizes(re.compile(SIZE+r'\s*(?:DDR[345](?:\s+ECC)?)(?![A-Za-z0-9])',re.I),s)
    # Only explicit C/G name suffixes supplement absent fields.
    pairs=list(PAIR.finditer(n))+list(PAIR.finditer(s))
    if not cpus:cpus=[num(m.group(1),1024) for m in pairs]
    if not rams:rams=[mb(m.group(2),m.group(3)) for m in pairs]
    def rates(text):return [v*(1000 if m.group(2)[0].lower()=='g' else 1) for m in BW.finditer(text) if (v:=num(m.group(1),1000000)) is not None]
    flow=sizes(TRAFFIC,s,1024)+sizes(TRAFFIC_FIRST,s,1024)+sizes(AFTER_AT,s,1024)
    flow+=sizes(re.compile(SIZE+r'\s*(?:monthly\s+(?:premium\s+)?(?:bandwidth|transfer|traffic)|data\s*/\s*mo(?:nth)?)(?![A-Za-z])',re.I),s,1024)
    flow+=sizes(re.compile(r'(?:^|[/;|·\n])\s*(?:monthly\s+transfer|traffic|data\s+transfer|月流量|流量)\s*[:：]?\s*'+SIZE+r'(?![A-Za-z0-9])',re.I),s,1024)
    ft=sizes(TRAFFIC,t,1024)+sizes(TRAFFIC_FIRST,t,1024)+sizes(AFTER_AT,t,1024)
    if not ft:
        for part in re.split(r'[·|,，]|\s+/\s+|/(?=\s*\d)',t):
            m=re.fullmatch(r'\s*'+SIZE+r'(?:\s*(?:双向|雙向|单向|單向|合计|合計|总计|總計|月).*)?\s*',part,re.I)
            if m and (v:=mb(*m.groups())) is not None:ft.append(v/1024)
    flow+=ft;combined=s+' / '+t
    unlimited=bool(UNLIMITED.search(combined) or re.fullmatch(r'(?:unlimited|unmetered|不限(?:流量)?|无限(?:流量)?)',t,re.I))
    quota=None if unlimited else unique(flow)
    if unlimited and flow:unlimited=False;quota=None
    types={('SSD' if m.group(0) in ('固态','固態') else m.group(0).upper()) for m in TYPE.finditer(s)}
    if 'NVME' in types:types.discard('SSD')
    disk_type=next(iter(types)) if len(types)==1 else ''
    return {'cpu':unique(cpus),'ram_mb':unique(rams),'disk_gb':unique(disks),'disk_type':'NVMe' if disk_type=='NVME' else disk_type,
        'traffic_gb':quota,'traffic_unlimited':unlimited,'bandwidth_mbps':unique(rates(s)+rates(t)),
        'traffic_period':'month' if re.search(r'(?:/\s*(?:mo(?:nth)?|月)|月流量|每月|monthly)',combined,re.I) else '',
        'traffic_direction':'both' if re.search(r'双向|雙向|bidirectional',combined,re.I) else 'one' if re.search(r'单向|單向|unidirectional',combined,re.I) else ''}

NETWORKS=[
 ('CN2 GIA',r'CN2[\s._-]*GIA(?:[\s._-]*E(?=\b|\d))?'),('CN2 GT',r'CN2[\s._-]*GT'),
 ('CMIN2',r'CMI(?:N)?[\s._-]*2'),('9929',r'(?:AS[\s._-]*)?9929'),('4837',r'(?:AS[\s._-]*)?4837'),
 ('CUGVIP',r'CUGVIP'),('CUII',r'CUII'),('CTGNet',r'CTG[\s._-]*NET'),
 ('AS4809',r'AS[\s._-]*4809'),('AS10099',r'AS[\s._-]*10099'),('AS4134',r'AS[\s._-]*4134'),('AS58453',r'AS[\s._-]*58453'),('AS58807',r'AS[\s._-]*58807'),
 ('CMI',r'CMI(?!N|[\s._-]*2)'),('IIJ',r'IIJ'),('SoftBank',r'SOFT[\s._-]*BANK|软银|軟銀'),('NTT',r'NTT'),('PCCW',r'PCCW'),('HGC',r'HGC'),('HKT',r'HKT'),('HKBN',r'HKBN'),
 ('HiNet',r'HI[\s._-]*NET'),('APOL',r'APOL'),('GTT',r'GTT'),('Cogent',r'COGENT'),('NetLab',r'NET[\s._-]*LAB'),
 ('IPLC',r'IPLC'),('IEPL',r'IEPL'),('BGP',r'BGP'),('三网优化',r'三[网網]\s*(?:(?:各自|分别|分別|双[程向]|雙[程向]|回程|去程|直[连連])?\s*[优優]化|精品|(?:回程|统一|統一|同走|均走|全走)?\s*(?:CN2(?:[\s._-]*GIA)?|9929|CMIN?2|CMI|SoftBank|IIJ))|[电電][联聯]移\s*(?:全)?[优優]化|三大[运营營商]+\s*[优優]化|three[- ](?:carrier|network)[- ](?:optimized|optimization)'),('三网各自优化',r'三[网網]\s*(?:各自|分别|分別)\s*[优優]化'),('三网直连',r'三[网網]\s*直[连連]'),
 ('电信直连',r'电信直[连連]|電信直連'),('联通直连',r'[联聯]通直[连連]'),('移动直连',r'移动直[连連]|移動直連'),
 ('双ISP',r'[双雙]\s*ISP|DUAL[\s._-]*ISP'),('家宽',r'家[宽寬]|住宅\s*(?:IP|线路|線路)?|RESIDENTIAL'),
 ('国际线路',r'(?<![A-Za-z])(?:GLOBAL|INTL|INTERNATIONAL)(?![A-Za-z])|国际线路|國際線路'),('普通线路',r'普通[线線]路'),('CN2',r'CN2(?![\s._-]*(?:GIA|GT))')]
def bound(p):
    if p.startswith(('(?:AS','AS')):return r'(?<!\d)'+p+r'(?!\d)'
    if p.startswith('CN2'):return r'(?<![A-Za-z0-9])'+p+r'(?=$|[^A-Za-z0-9]|(?:AS)?9929|CMI(?:N)?2)'
    return r'(?<![A-Za-z])'+p+r'(?![A-Za-z])' if p.isascii() else p
PATTERNS=[(k,re.compile(bound(p),re.I)) for k,p in NETWORKS]
@lru_cache(maxsize=16384)
def route_labels(name,route,raw):
    text=' / '.join(map(clean,(route,raw,name)));result=[k for k,p in PATTERNS if p.search(text)]
    if 'CN2 GIA' in result or 'CN2 GT' in result:result=[k for k in result if k!='CN2']
    return tuple(result)
LOCATIONS={
 'US-LAX':('US','洛杉矶','LAX','Los Angeles','洛杉矶','洛杉磯'),'US-SJC':('US','圣何塞','SJC','San Jose','圣何塞','聖荷西'),'US-SEA':('US','西雅图','SEA','Seattle','西雅图','西雅圖'),
 'US-NYC':('US','纽约','NYC','New York','纽约','紐約'),'US-LAS':('US','拉斯维加斯','LAS','Las Vegas','拉斯维加斯'),'US-DAL':('US','达拉斯','DAL','Dallas','达拉斯'),'US-CHI':('US','芝加哥','CHI','Chicago','芝加哥'),'US-BUF':('US','布法罗','BUF','Buffalo','布法罗'),'US-SLC':('US','盐湖城','SLC','Salt Lake City'),
 'US':('US','美国','US','USA','United States','美国','美國','美西','美东','美國西部','美國東部'),'HK':('HK','香港','HK','HKG','Hong Kong','HongKong','香港','中国香港','中國香港'),
 'JP-TYO':('JP','东京','TYO','TKY','NRT','Tokyo','东京','東京'),'JP-OSA':('JP','大阪','OSA','KIX','Osaka','大阪'),'JP':('JP','日本','JP','JPN','Japan','日本'),
 'SG':('SG','新加坡','SG','SGP','SIN','Singapore','新加坡'),'TW':('TW','台湾','TW','TPE','Taiwan','台湾','臺灣','台灣','中国台湾','中國台湾','中國台灣'),
 'DE-FRA':('DE','法兰克福','FRA','Frankfurt','法兰克福','法蘭克福'),'DE':('DE','德国','DE','Germany','德国','德國'),
 'KR-SEL':('KR','首尔','SEL','ICN','Seoul','首尔','首爾'),'KR':('KR','韩国','KR','Korea','South Korea','韩国','韓國'),
 'UK-LON':('GB','伦敦','LON','London','伦敦','倫敦'),'UK':('GB','英国','UK','GB','United Kingdom','英国','英國'),
 'AU-SYD':('AU','悉尼','SYD','Sydney','悉尼'),'AU':('AU','澳大利亚','AU','Australia','澳大利亚','澳洲'),
 'NL-AMS':('NL','阿姆斯特丹','AMS','Amsterdam','EU-WEST-LZ-AMS','阿姆斯特丹'),'NL':('NL','荷兰','NL','Netherlands','荷兰','荷蘭'),
 'CA-BHS':('CA','博阿尔诺阿','BHS'),'CA':('CA','加拿大','CA','Canada','加拿大'),
 'FR-GRA':('FR','格拉沃利讷','GRA'),'FR-RBX':('FR','鲁贝','RBX','EU-WEST-RBX'),'FR-SBG':('FR','斯特拉斯堡','SBG'),'FR-MRS':('FR','马赛','EU-WEST-LZ-MRS','Marseille'),'FR':('FR','法国','FR','France','法国'),
 'PL-WAW':('PL','华沙','WAW','Warsaw'),'PL':('PL','波兰','PL','Poland','波兰'),'IT-MIL':('IT','米兰','MIL','EU-SOUTH-MIL','Milan','米兰'),'IT':('IT','意大利','IT','Italy','意大利'),
 'BE-BRU':('BE','布鲁塞尔','EU-WEST-LZ-BRU','Brussels'),'CH-ZRH':('CH','苏黎世','EU-WEST-LZ-ZRH','Zurich'),'AT-VIE':('AT','维也纳','EU-WEST-LZ-VIE','Vienna'),'CZ-PRG':('CZ','布拉格','EU-CENTRAL-LZ-PRG','Prague'),
 'ES-MAD':('ES','马德里','EU-SOUTH-LZ-MAD','Madrid'),'IE-DLN':('IE','都柏林','EU-WEST-LZ-DLN','Dublin'),'SE-STO':('SE','斯德哥尔摩','EU-NORTH-LZ-STO','Stockholm'),'BG-SOF':('BG','索菲亚','EU-CENTRAL-LZ-SOF','Sofia'),
 'IN':('IN','印度','IN','India','印度','YNM'),'VN':('VN','越南','VN','Vietnam','越南'),'MO':('MO','澳门','MO','Macau','Macao','澳门','澳門','中国澳门')}
LOCATIONS.update({
 'LU':('LU','卢森堡','LUX','Luxembourg','卢森堡','Roost'),
 'EE-TLL':('EE','塔林','Tallinn','TLL','塔林'),'EE':('EE','爱沙尼亚','Estonia','爱沙尼亚'),
 'DE-FSN':('DE','法尔肯施泰因','Falkenstein','FSN','法尔肯施泰因'),
 'US-NJ':('US','新泽西','New Jersey','New-Jersey','Piscataway','新泽西'),
 'US-FMT':('US','弗里蒙特','Fremont','FMT2','FMT8','弗里蒙特'),
 'AE-DXB':('AE','迪拜','Dubai','DXB','迪拜'),
 'US-OGD':('US','奥格登','Ogden','奥格登'),'US-NY-STATE':('US','纽约州','New York State','纽约州'),'UK-COV':('GB','考文垂','Coventry','考文垂'),'VN-HAN':('VN','河内','Hanoi','HAN','河内'),'VN-SGN':('VN','胡志明市','Ho Chi Minh','HCM','胡志明市'),
 'US-KC':('US','堪萨斯城','Kansas City','KC','堪萨斯城'),
 'US-IAD':('US','阿什本','Ashburn','IAD','阿什本'),
 'US-WDC':('US','华盛顿','Washington, DC','Washington DC','华盛顿'),
 'US-IRV':('US','尔湾','Irvine','尔湾'),
 'US-ODESSA':('US','敖德萨','Odessa, TX','敖德萨'),
 'US-JAX':('US','杰克逊维尔','JAX','Jacksonville','杰克逊维尔'),
 'US-MIA':('US','迈阿密','MIA','Miami','迈阿密'),
 'US-ATL':('US','亚特兰大','ATL','Atlanta','亚特兰大'),
 'US-PHX':('US','凤凰城','PHX','Phoenix','凤凰城'),
 'US-DEN':('US','丹佛','DEN','Denver','丹佛'),
 'US-SFO':('US','旧金山','SFO','San Francisco','旧金山'),
 'US-PDX':('US','波特兰','PDX','Portland','波特兰'),
 'US-MANASSAS':('US','马纳萨斯','Manassas','马纳萨斯'),
 'US-VA':('US','弗吉尼亚','Virginia','弗吉尼亚'),
 'US-TX':('US','得克萨斯','Texas','德克萨斯','得克萨斯'),
 'JP-YOK':('JP','横滨','Yokohama','横滨','橫濱'),
 'JP-NGO':('JP','名古屋','Nagoya','NGO','名古屋'),
 'DE-DUS':('DE','杜塞尔多夫','Duesseldorf','Düsseldorf','DUS','杜塞尔多夫'),
 'CA-YVR':('CA','温哥华','Vancouver','YVR','温哥华'),
 'CA-YTO':('CA','多伦多','Toronto','YYZ','多伦多'),
 'TW-TPE':('TW','台北','Taipei','台北','臺北'),
 'TW-CHA':('TW','彰化','Changhua','彰化'),
 'IN-MUM':('IN','孟买','YNM','Mumbai','MUM','孟买'),
 'TH':('TH','泰国','TH','Thailand','泰国','泰國'),
 'MY':('MY','马来西亚','MY','MYS','Malaysia','马来西亚','馬來西亞'),
 'TR':('TR','土耳其','TR','Turkey','Türkiye','土耳其'),
 'TR-IST':('TR','伊斯坦布尔','IST','Istanbul','伊斯坦布尔'),
 'CN':('CN','中国大陆','CN','中国大陆','中國大陸','Mainland China'),
 'FI':('FI','芬兰','FI','Finland','芬兰'),'NO':('NO','挪威','NO','Norway','挪威'),
 'DK':('DK','丹麦','DK','Denmark','丹麦'),'RO':('RO','罗马尼亚','RO','Romania','罗马尼亚'),
 'PT':('PT','葡萄牙','PT','Portugal','葡萄牙'),'NZ':('NZ','新西兰','NZ','New Zealand','新西兰'),
 'AE':('AE','阿联酋','AE','UAE','United Arab Emirates','阿联酋'),
 'ID':('ID','印度尼西亚','ID','Indonesia','印度尼西亚','印尼'),
 'PH':('PH','菲律宾','PH','Philippines','菲律宾'),'BR':('BR','巴西','BR','Brazil','巴西'),
 'MX':('MX','墨西哥','MX','Mexico','墨西哥'),'ZA':('ZA','南非','ZA','South Africa','南非'),
 'IL':('IL','以色列','IL','Israel','以色列'),'IS':('IS','冰岛','IS','Iceland','冰岛')
})
ALIASES={clean(v).casefold():k for k,vals in LOCATIONS.items() for v in (k,*vals[2:])}
# Prefer city-specific identifiers where a generic location originally consumed them.
ALIASES.update({'tpe':'TW-TPE','ynm':'IN-MUM','eu-west-lz-ams':'NL-AMS','hongkong':'HK',
                '美西':'US','美东':'US','美國西部':'US','美国西部':'US','美国东部':'US',
                '洛杉矶':'US-LAX','圣何塞':'US-SJC','la':'US-LAX','lv':'US-LAS'})
EUROPE=frozenset('GB DE FR NL PL IT BE CH AT CZ ES IE SE BG FI NO DK RO PT IS LU EE'.split())
PRIMARY=frozenset('US HK JP SG TW KR'.split())
COUNTRY_CODES={v[0] for v in LOCATIONS.values()}
def country_group(country):
    return 'EU' if country in EUROPE else country if country in PRIMARY else 'OTHER' if country else 'UNKNOWN'
# Compile once; only unmistakable city/country names and 3+ character
# abbreviations can supplement missing upstream location. Two-letter US/IN/LA
# tokens are not inferred from arbitrary names.
NAME_LOCATIONS=[]
for k,vals in LOCATIONS.items():
    for alias in vals[2:]:
        if alias.isascii() and len(alias)<3:continue
        if alias in ('IND','VIP','USA','UAE') and len(alias)<3:continue
        pattern=re.escape(alias)
        if alias.isascii():pattern=r'(?<![A-Za-z0-9])'+pattern+r'(?![A-Za-z0-9])'
        NAME_LOCATIONS.append((k,re.compile(pattern,re.I)))
def location_hints(name):
    text=clean(name);return {k for k,p in NAME_LOCATIONS if p.search(text)}

def infer_location(name):
    hits=location_hints(name)
    countries={LOCATIONS[k][0] for k in hits}
    if len(countries)!=1:return ''
    cities={k for k in hits if '-' in k}
    if len(cities)==1:return next(iter(cities))
    country=next(iter(countries))
    return next((k for k,v in LOCATIONS.items() if '-' not in k and v[0]==country),'')

@lru_cache(maxsize=16384)
def location_for(region,raw,name):
    r=clean(raw or region);k=ALIASES.get(r.casefold()) or ALIASES.get(clean(region).casefold())
    if not k:k=ALIASES.get(re.split(r'\s*[·|/]\s*',r)[0].casefold())
    if not k:k=infer_location(r) or infer_location(name)
    if not k:return ('','','')
    country,city,*_=LOCATIONS[k]
    if '-' not in k and k not in ('HK','SG','MO'):
        hits=set()
        for code,vals in LOCATIONS.items():
            if '-' not in code or vals[0]!=country:continue
            for alias in vals[2:]:
                if len(alias)<3:continue
                p=re.escape(alias)
                if alias.isascii():p=r'(?<![A-Za-z0-9])'+p+r'(?![A-Za-z0-9])'
                if re.search(p,clean(name),re.I):hits.add(code);break
        if len(hits)==1:k=next(iter(hits));country,city,*_=LOCATIONS[k]
    return country,city,k

# Explicit product category mapping from the merchant's public catalogue.
# https://portal.saltyfish.io/ (2026-12-07): premium CN2 GIA, elite AS10099 (9929),
# standard San Jose AS4837. No generic inference from "premium" at other providers.
SALTYFISH_ROUTES={'fra-premium':('CN2 GIA',),'sjc-premium':('CN2 GIA',),'ams-premium':('CN2 GIA',),
    'fra-elite':('9929','AS10099'),'sjc-elite':('9929','AS10099'),'sjc-standard':('4837',)}
def product_group(p):
    # Only URL path/category, never infer a datacenter from a provider domain.
    try:
        u=urllib.parse.urlsplit(str(p.get('url') or ''))
        q=urllib.parse.parse_qs(u.query)
        path=q.get('rp',[u.path])[0]
        hit=re.search(r'/stores?/([^/?#]+)',path,re.I)
        slug=urllib.parse.unquote(hit.group(1)) if hit else ''
        # Include the product slug as evidence; WHMCS paths may encode the
        # region in the product rather than the generic category.
        leaf=urllib.parse.unquote(path.rstrip('/').rsplit('/',1)[-1]) if hit else ''
    except (TypeError,ValueError):slug=leaf=''
    return ' / '.join(str(x) for x in (p.get('category'),p.get('route_raw'),p.get('route'),slug,leaf) if x)

def route_profile(p):
    return network_profiles.resolve(str(p.get('merchant') or ''),clean(p.get('name')),product_group(p),str(p.get('url') or ''),str(p.get('region_raw') or p.get('region') or ''))

def networks_for(p):
    labels=list(route_labels(str(p.get('name') or ''),str(p.get('route') or ''),str(p.get('route_raw') or '')))
    m=p.get('merchant');n=clean(p.get('name'));group=product_group(p)
    # Include actual provider category descriptions without promoting bare IDs.
    for x in route_labels('',str(p.get('category') or ''),product_group(p)):
        if x not in labels:labels.append(x)
    if m=='ppflight' and re.search(r'(?<![A-Za-z0-9])GLOBAL(?![A-Za-z0-9])',n,re.I):
        labels.append('国际线路')
    if m=='dmit' and re.search(r'^(?:LAX|HKG|TYO)[.](?:(?:AN|AS)\d+[.])?T1[.]',n,re.I):
        labels.append('国际线路')
    if m=='bytevirt':
        if re.search(r'\bla9929\b',group,re.I):labels.append('9929')
        if re.search(r'\bla4837\b',group,re.I):labels.append('4837')
    if m=='cloudsilk':
        if 'bgp9929' in group.casefold():labels.extend(('BGP','9929'))
        if 'bgp4837' in group.casefold():labels.extend(('BGP','4837'))
    if m=='saltyfish':
        category=str(p.get('category') or p.get('route_raw') or p.get('route') or '').casefold()
        mapped=SALTYFISH_ROUTES.get(category,())
        if not labels or all(x in mapped for x in labels):labels=list(dict.fromkeys([*labels,*mapped]))
    # Only extract explicit network claims from specs, not feature advertisements.
    s=clean(p.get('specs'))
    if re.search(r'China\s+(?:Direct\s+)?Optimized|大陆优化|大陸優化|线路[:：]|線路[:：]|三[网網]',s,re.I):
        for v in route_labels('',s,''):
            if v in ('CN2 GIA','CN2 GT','CMIN2','CMI','9929','4837','AS4809','AS10099','AS4134','AS58453','AS58807','CUII','CUGVIP','三网优化','三网各自优化','三网直连') and v not in labels:labels.append(v)
    profile=route_profile(p)
    if profile:
        if profile['suppress_family_line']:
            labels=[x for x in labels if x not in ('CN2','CN2 GIA','CN2 GT','三网优化','三网各自优化','三网直连')]
        labels.extend(profile['labels'])
    # A coverage claim and a carrier technology are different dimensions.
    # Three distinct named premium backbones in ONE non-alternative route
    # description establish a China-optimized combination, not its exact
    # per-carrier allocation. Require explicit assignments or a sourced
    # family claim for the stronger separate-carrier label.
    claim=' / '.join(map(clean,(p.get('route'),p.get('route_raw'),p.get('category'),n)))
    for desc in (p.get('route'),p.get('route_raw'),p.get('category')):
        text=clean(desc)
        if re.search(r'\bor\b|可选|可選|任选|任選|或者|不[是含]|无[优優]化|無[优優]化',text,re.I):continue
        direct=set(route_labels('',text,''))
        if {'CN2 GIA','CTGNet'} & direct and {'9929','CUII','CUGVIP','AS10099'} & direct and {'CMIN2','AS58807'} & direct:
            labels.append('三网优化')
            pairs=(r'(?:电信|電信|China Telecom)\s*(?:回程|去程|走|采用|[:：])*\s*(?:CN2[\s._-]*GIA|CTGNet)',r'(?:联通|聯通|China Unicom)\s*(?:回程|去程|走|采用|[:：])*\s*(?:AS)?(?:9929|CUII|CUGVIP|10099)',r'(?:移动|移動|China Mobile)\s*(?:回程|去程|走|采用|[:：])*\s*(?:CMI(?:N)?2|AS58807)')
            if all(re.search(pattern,text,re.I) for pattern in pairs):labels.append('三网各自优化')
            break
    if '三网各自优化' in labels:labels.append('三网优化')
    if re.search(r'(?:非|不保证|不保證|不支持|无|無)\s*三[网網](?:各自|回程|双程)?\s*[优優]化|三[网網]\s*(?:无|無|不)[优優]化',claim,re.I):
        labels=[x for x in labels if x not in ('三网优化','三网各自优化')]
    # Ordinary direct connectivity is not automatically a premium/optimized claim.
    if 'CN2 GIA' in labels or 'CN2 GT' in labels:labels=[x for x in labels if x!='CN2']
    return list(dict.fromkeys(labels))

def compact_name(p):
    n=re.sub(r'\s+',' ',clean(p.get('name')))
    n=re.sub(r'\s*[（(]论坛档案[）)]$','',n)
    if p.get('merchant')=='bwh':
        # The long BandwagonHost listing names repeat the exact same product
        # family wording and facility name; retain size, V-version, network
        # family, HIBW traffic variant, and explicit datacenter suffix.
        n=re.sub(r'^SPECIAL (\d+[GT]) KVM PROMO (V\d+) - ',r'SPECIAL \1 · \2 · ',n,flags=re.I)
        n=re.sub(r'\b(?:Los Angeles|Tokyo|Osaka|Amsterdam|Vancouver|San Jose)\s+(?:Digital Realty|Coresite|Equinix|Iron Mountain|Cologix)\s+([A-Z]{2,5}\d{1,3})\b',r'\1',n,flags=re.I)
    return n

# GreenCloud's location naming and product families correspond to its public
# https://greencloudvps.com/budget-kvm-vps.php and product catalogues.
# Ambiguous CA/O/RO codes and non-specific promo/resource names stay unknown.
GREEN_CODES={'TX':'US-DAL','VA':'US-IAD','ASH':'US-IAD','IL':'US-CHI','IL2':'US-CHI',
 'SJC':'US-SJC','SJCVF':'US-SJC','LA':'US-LAX','UT':'US-OGD','AZ':'US-PHX','JAX':'US-JAX',
 'MO':'US-KC','NY':'US-NY-STATE','NYC':'US-NYC','UK':'UK','CUK':'UK-COV','CUKVF':'UK-COV',
 'NL':'NL-AMS','NLVF':'NL-AMS','DE':'DE-FRA','DEVF':'DE-FRA',
 'SG':'SG','SG1':'SG','SG2':'SG','SGDC1':'SG','SGDC2':'SG',
 'HK':'HK','HK1':'HK','HK2':'HK','HKDC1':'HK','HKDC2':'HK',
 'JP':'JP-TYO','JPVF':'JP-TYO','JPSB':'JP-TYO','HN':'VN-HAN','HNVF':'VN-HAN','HCM':'VN-SGN'}
GREEN_FAMILY=re.compile(r'^(?:BudgetKVM|EPYCVDS|EPYC|RyzenKVM|Ryzen|KVM)([A-Z0-9]+)-\d+(?:\s|$)',re.I)
def product_location(p):
    raw=str(p.get('region_raw') or '');region=str(p.get('region') or '');name=str(p.get('name') or '');m=p.get('merchant')
    # Placeholder/unknown/other is not an actual location. Try the structured
    # country/city, then product/category evidence. Explicit location wins.
    explicit=location_for(region,raw,'')
    if explicit[0]:
        return location_for(region,raw,name)
    if m=='greencloud':
        # Verified exact BudgetKVMCA catalogue (Toronto, ON), not other CA families.
        if re.match(r'^BudgetKVMCA-[23](?:\s|$)',name,re.I):return ('CA','多伦多','CA-YTO')
        hit=GREEN_FAMILY.search(clean(name))
        if hit and (code:=GREEN_CODES.get(hit.group(1).upper())):
            return (LOCATIONS[code][0],LOCATIONS[code][1],code)
        hit=re.match(r'^(JP|SG|IL|UT|NY)10Gbps?Storage',clean(name),re.I)
        if hit and (code:=GREEN_CODES.get(hit.group(1).upper())):
            return (LOCATIONS[code][0],LOCATIONS[code][1],code)
    if m=='buyvm':
        hit=re.match(r'^(LV|NY|LUX|MIA)\s+RYZEN\s+KVM\b',clean(name),re.I)
        if hit:
            code={'LV':'US-LAS','NY':'US-NYC','MIA':'US-MIA','LUX':'LU'}.get(hit.group(1).upper())
            if code:return (LOCATIONS[code][0],LOCATIONS[code][1],code)
    # Public merchant family identifiers and exact regional prefix aliases.
    # Do not assume every SKU of a multinational merchant is in its HQ country.
    if m=='vmiss':
        hit=re.match(r'^(US[.]LA|JP[.](?:TKY|TYO)|JP[.]OSA|HK|KR[.]SEL)(?:[.]|$)',clean(name),re.I)
        if hit:
            code={'US.LA':'US-LAX','JP.TKY':'JP-TYO','JP.TYO':'JP-TYO','JP.OSA':'JP-OSA','HK':'HK','KR.SEL':'KR-SEL'}[hit.group(1).upper()]
            return LOCATIONS[code][0],LOCATIONS[code][1],code
    if m=='ppflight' and re.search(r'(?<![A-Za-z0-9])(?:LIFT|GLIDE|GLOBAL)(?![A-Za-z0-9])',name,re.I):
        return ('US','洛杉矶','US-LAX')
    if m=='bytevirt':
        # Official categories /store/vps-tr-kvm, /store/vps-jp-kvm,
        # /store/tw-isp-vps and merchant-specific location suffixes.
        text=clean(name+' / '+product_group(p));codes=set()
        mapping={'TR':'TR-IST','JP':'JP-TYO','TW':'TW-TPE','HK':'HK','SG':'SG','LA':'US-LAX','DE':'DE','US':'US'}
        for token in re.findall(r'(?<![A-Za-z0-9])(TR|JP|TW|HK|SG|LA|DE|US)(?![A-Za-z0-9])',text,re.I):codes.add(mapping[token.upper()])
        if len({LOCATIONS[x][0] for x in codes})==1:
            cities={x for x in codes if '-' in x};code=next(iter(cities)) if len(cities)==1 else sorted(codes)[0]
            return LOCATIONS[code][0],LOCATIONS[code][1],code
    if m=='vps.taxi' and re.match(r'^LA ISP\b',name,re.I):return ('US','洛杉矶','US-LAX')
    if m=='cloudsilk' and 'mei-guo-sheng-he-sai' in product_group(p).casefold():return ('US','圣何塞','US-SJC')
    if m=='bwh':
        if re.match(r'^HK85 LE\b',name,re.I):return ('HK','香港','HK')
        if re.fullmatch(r'(?:MINIBOX|BIGGERBOX(?:-PRO)?|MEGABOX(?:-PRO)?|POWERBOX)',name,re.I):return ('US','洛杉矶','US-LAX')
        if re.fullmatch(r'(?:MINICHICKEN|THE CHICKEN)',name,re.I):return ('US','弗里蒙特','US-FMT')
        if re.fullmatch(r'SAKURABOX',name,re.I):return ('JP','东京','JP-TYO')
        # DC6/DC9 are Los Angeles; only fixed named plans here. Multi-location
        # KVM promos and migratable BOX plans are not assigned a single city.
        if re.fullmatch(r'The DC[69] Plan',clean(name),re.I):return ('US','洛杉矶','US-LAX')
    # Structured region embedded in merchant category/store slug or product
    # prefix. Require unambiguous location across the available hints.
    group=product_group(p)
    hints=location_hints(name)|location_hints(group)
    # Reject contradictory evidence, including multi-location product titles.
    if len({LOCATIONS[x][0] for x in hints})>1:return ('','','')
    prefixes={'HKG':'HK','HK':'HK','JPN':'JP','JP':'JP','TYO':'JP-TYO','TKY':'JP-TYO','NRT':'JP-TYO','OSA':'JP-OSA','KIX':'JP-OSA','SG':'SG','SGP':'SG','SIN':'SG','TW':'TW','TPE':'TW-TPE','KR':'KR','ICN':'KR-SEL','DE':'DE','FRA':'DE-FRA','NL':'NL','AMS':'NL-AMS','UK':'UK','GB':'UK','AU':'AU','US':'US','USA':'US','LAX':'US-LAX','SJC':'US-SJC','SEA':'US-SEA','DAL':'US-DAL','NYC':'US-NYC','LAS':'US-LAS','LUX':'LU','FR':'FR','TH':'TH','VN':'VN','ID':'ID','MY':'MY','PH':'PH','CA':'CA','TR':'TR'}
    for field in (name,*group.split(' / ')):
        # A standalone region prefix followed by a separator or digit and
        # network identifier, not a substring of arbitrary words.
        hit=re.match(r'^([A-Z]{2,3})(?:[._ -]|(?=9929|4837|CN2|CMIN2))',clean(field),re.I)
        if hit and hit.group(1).upper() in prefixes:hints.add(prefixes[hit.group(1).upper()])
    # Explicit location labels in specifications, excluding sales copy.
    for match in re.finditer(r'(?:datacenter|data center|server location|机房|機房|地区|地區|位置)\s*[:：]\s*([^/\n;；|]{1,80})',clean(p.get('specs')),re.I):
        v=match.group(1);code=ALIASES.get(v.casefold()) or infer_location(v)
        if code:hints.add(code)
    countries={LOCATIONS[k][0] for k in hints}
    if len(countries)==1:
        country=next(iter(countries));cities={k for k in hints if '-' in k}
        code=next(iter(cities)) if len(cities)==1 else next((k for k,v in LOCATIONS.items() if '-' not in k and v[0]==country),'')
        if code:return LOCATIONS[code][0],LOCATIONS[code][1],code
    return ('','','')

def region_match(term,p):
    """Canonical country/city/group filters; None means custom raw search."""
    q=clean(term).casefold()
    country,city,code=product_location(p)
    if q in ('eu','europe','欧洲'):return country in EUROPE
    if q in ('other','其他地区'):return country_group(country)=='OTHER'
    if q in ('unknown','地区未标注','未知地区'):return not country
    if q.upper() in COUNTRY_CODES:return country==q.upper()
    key=ALIASES.get(q)
    if key:
        if '-' in key:return code==key
        return country==LOCATIONS[key][0]
    return None

# A normalized search key is not a claim about an individual AS path.
# Preserve literal display labels while matching well-known carrier-family
# aliases. AS4809 does not imply the higher CN2 GIA tier.
ROUTE_ALIASES={'as9929':'9929','as4837':'4837','cn2-gia':'cn2 gia','cn2gia':'cn2 gia','cn2-gia-e':'cn2 gia','cn2 gia-e':'cn2 gia','cn2giae':'cn2 gia','cn2-gt':'cn2 gt','cn2gt':'cn2 gt','三網優化':'三网优化','三網各自優化':'三网各自优化','三網直連':'三网直连','cmi2':'cmin2','as58807':'as58807','软银':'softbank','軟銀':'softbank'}
ROUTE_KEYS=frozenset(k.casefold() for k,_ in NETWORKS)
def route_filter_keys(labels):
    keys={x.casefold() for x in labels}
    if keys & {'cn2 gia','cn2 gt','cn2','as4809'}:keys.add('cn2')
    if keys & {'9929','cuii','cugvip','as10099'}:keys.add('9929')
    if keys & {'cmin2','as58807'}:keys.add('cmin2')
    return sorted(keys)

def explicit_spec_fields(pairs):
    """Parse only exact labelled resource cells from official catalogues."""
    if not isinstance(pairs,list):return {}
    values={}
    for row in pairs:
        if not isinstance(row,(list,tuple)) or len(row)!=2 or not all(isinstance(v,str) for v in row):continue
        key=clean(row[0]).casefold();value=clean(row[1])
        field={'vcpu':'cpu','vcpus':'cpu','cpu':'cpu','处理器':'cpu','核心':'cpu','核心数':'cpu','内存':'ram_mb','ram':'ram_mb','memory':'ram_mb','系统盘':'disk_gb','硬盘':'disk_gb','storage':'disk_gb','disk':'disk_gb','月流量':'traffic_gb','流量':'traffic_gb','流量包':'traffic_gb','monthly transfer':'traffic_gb','transfer':'traffic_gb','带宽':'port_mbps','頻寬':'port_mbps','峰值':'port_mbps','bandwidth':'port_mbps'}.get(key)
        if field is None:continue
        parsed=None
        if field=='cpu':
            m=re.match(r'^\s*(\d{1,3})\s*(?:vcpus?|vcores?|cores?|核|$)',value,re.I)
            if m:parsed=num(m.group(1),1024)
        elif field=='port_mbps':
            m=BW.match(value)
            if m:
                v=num(m.group(1),1000000)
                if v is not None:parsed=v*(1000 if m.group(2).lower().startswith('g') else 1)
        else:
            m=re.match(r'^\s*'+SIZE+r'(?![A-Za-z0-9])',value,re.I)
            if m:
                v=mb(*m.groups());parsed=v if field=='ram_mb' else v/1024 if v is not None else None
            elif field=='traffic_gb' and re.fullmatch(r'(?:unmetered|unlimited|不限(?:流量)?|无限(?:流量)?)',value,re.I):
                values.setdefault('traffic_unlimited',set()).add(True)
        if parsed is not None:values.setdefault(field,set()).add(parsed)
        if field=='disk_gb':
            m=TYPE.search(value)
            if m:values.setdefault('disk_type',set()).add(m.group(0))
    out={k:next(iter(v)) for k,v in values.items() if len(v)==1}
    if 'traffic_gb' in out:out.pop('traffic_unlimited',None)
    return structured_spec(out)

def structured_spec(raw):
    if not isinstance(raw,dict):return {}
    out={}
    for k,maximum in (('cpu',1024),('ram_mb',1024**3),('disk_gb',1024**4),('port_mbps',1000000),('bandwidth_in_mbps',1000000),('bandwidth_out_mbps',1000000),('traffic_gb',1024**4)):
        v=raw.get(k)
        if not isinstance(v,(int,float)) or isinstance(v,bool):continue
        v=num(v,maximum)
        if v is not None and (k!='cpu' or v.is_integer()):out[k]=int(v) if v.is_integer() else v
    typ=str(raw.get('disk_type') or '').upper()
    if typ in ('SSD','HDD','NVME'):out['disk_type']='NVMe' if typ=='NVME' else typ
    if raw.get('traffic_unlimited') is True:out['traffic_unlimited']=True
    return out


# First-party catalogue references checked 2026-12-07. These are configuration
# reference values, not stock observations. Never overwrite conflicting values.
_HOSTDARE_REFERENCE={"HDD1":["los-angeles-kvm-vps",140,1,1024,50,500,1000],"HDD2":["los-angeles-kvm-vps",141,2,2048,100,500,2000],"HDD3":["los-angeles-kvm-vps",142,3,4096,200,500,3000],"HDD4":["los-angeles-kvm-vps",143,4,8192,400,500,5000],"HDD5":["los-angeles-kvm-vps",144,5,16384,800,500,10000],"HDD6":["los-angeles-kvm-vps",145,1,1024,200,500,2000],"HDD7":["los-angeles-kvm-vps",146,2,2048,400,500,4000],"HDD8":["los-angeles-kvm-vps",147,3,4096,900,500,8000],"CKVM1":["premium-china-optimized-kvm-vps",74,1,756,35,50,500],"CKVM2":["premium-china-optimized-kvm-vps",75,2,1536,75,60,1000],"CKVM3":["premium-china-optimized-kvm-vps",76,3,4096,150,80,1500],"CKVM4":["premium-china-optimized-kvm-vps",83,4,8192,300,100,2500],"CKVM5":["premium-china-optimized-kvm-vps",84,5,16384,600,100,3500],"CKVM6":["premium-china-optimized-kvm-vps",93,1,756,150,50,500],"CKVM7":["premium-china-optimized-kvm-vps",92,2,1536,300,60,1000],"CKVM8":["premium-china-optimized-kvm-vps",91,3,4096,450,80,1500],"CAMD1":["premium-china-optimized-amd-kvm-vps-usa",177,1,1024,25,50,500],"CAMD2":["premium-china-optimized-amd-kvm-vps-usa",178,2,2048,50,60,1000],"CAMD3":["premium-china-optimized-amd-kvm-vps-usa",179,3,4096,100,80,1500],"CAMD4":["premium-china-optimized-amd-kvm-vps-usa",180,4,8192,200,100,2500],"CAMD5":["premium-china-optimized-amd-kvm-vps-usa",181,5,16384,400,100,3500],"CAMD6":["premium-china-optimized-amd-kvm-vps-usa",182,6,32768,800,100,5500]}

try:
    RESEARCHED_SPECS=json.loads((Path(__file__).resolve().parent/'data'/'researched-specs.json').read_text())['records']
except (OSError,ValueError,KeyError,TypeError):
    RESEARCHED_SPECS={}

def spec_reference(p):
    merchant=p.get('merchant')
    key=str(p.get('id') or '')
    ref=RESEARCHED_SPECS.get(key)
    if ref and key.split(':',1)[0]==merchant and clean(p.get('name')).casefold()==clean(ref.get('name')).casefold():
        pid=str(p.get('pid') or '')
        required=ref.get('required_url')
        exact_url=not required or (clean_product_url(str(p.get('url') or p.get('product_url') or ''),merchant).rstrip('/')==required.rstrip('/'))
        if exact_url and (not re.fullmatch(r'[^:]+:\d+',key) or pid in ('',key.split(':',1)[1])):
            return structured_spec(ref.get('fields')),ref.get('source','')
    if p.get('kind')=='historical' or ':archive:' in str(p.get('id') or ''):
        return {},''
    if merchant=='ovh' and str(p.get('id') or '').startswith('ovh:official:'):
        match=re.fullmatch(r'vps-2027-model([1-4])',clean(p.get('specs')))
        region=str(p.get('region') or '').upper()
        if match and region in ('SG','AU','YNM'):
            # Full-speed monthly quota (thereafter rate-limited), not a hard cap.
            site={'SG':'en-sg','AU':'en-au','YNM':'en-in'}[region]
            return {'traffic_gb':(500,1024,1024,3072)[int(match[1])-1]},f'https://www.ovhcloud.com/{site}/vps/'
        # The retired six-model 2026 range has a different APAC fair-use
        # allowance; match its exact catalogue code, never the current range.
        legacy=re.fullmatch(r'vps-2025-model([1-6])',clean(p.get('specs')))
        if legacy and region in ('SG','AU','YNM'):
            return {'traffic_gb':(1024,1024,3072,3072,4096,4096)[int(legacy[1])-1]},'https://www.ovhcloud.com/asia/vps/unmetered-vps/'
    if merchant!='hostdare':
        return {},''
    name=clean(p.get('name')).upper()
    reference=_HOSTDARE_REFERENCE.get(name)
    if not reference:
        return {},''
    from urllib.parse import urlsplit,parse_qs
    u=urlsplit(str(p.get('url') or p.get('product_url') or ''))
    group,pid,cpu,ram,disk,port,traffic=reference
    q=parse_qs(u.query)
    exact=(u.path.rstrip('/')==f'/store/{group}/{name.lower()}' or
           (u.path=='/cart.php' and q.get('a')==['add'] and q.get('pid')==[str(pid)]))
    if u.scheme!='https' or u.hostname!='bill.hostdare.com' or u.username or u.password or not exact:
        return {},''
    if p.get('pid') not in (None,'') and str(p['pid'])!=str(pid):
        return {},''
    return dict(cpu=cpu,ram_mb=ram,disk_gb=disk,port_mbps=port,traffic_gb=traffic),f'https://bill.hostdare.com/store/{group}'

def product_specs(p, *, include_reference=True):
    result=dict(specs_for(str(p.get('name') or ''),str(p.get('specs') or ''),str(p.get('traffic') or '')))
    typed=structured_spec(p.get('spec_structured'))
    # Exact, reviewed inconsistent upstream snapshots only. Keep original
    # source text and typed payload intact; correct the presentation projection.
    correction,correction_url={},''
    if include_reference:
        ref=RESEARCHED_SPECS.get(str(p.get('id') or ''),{})
        signature=ref.get('repair_signature')
        reference,source=spec_reference(p) if signature else ({},'')
        if (reference and clean(p.get('specs'))==clean(signature.get('specs'))
                and clean(p.get('traffic'))==clean(signature.get('traffic'))
                and typed==signature.get('typed')):
            correction={k:v for k,v in reference.items() if k in ('traffic_gb','port_mbps') and typed.get(k)!=v}
            typed={**typed,**correction}
            correction_url=source
    # Existing Buhuole NoSLA / VMRack records use exactly three cells:
    # "1 vCPU · 1.5 GB · 15 GB NVMe" (CPU / memory / disk).
    # Restrict positional interpretation to that source and complete shape.
    # Re-read legacy payloads as well as new imports; never infer missing sizes.
    if (p.get('merchant') in ('nosla','vmrack') and (p.get('supplement_key') or ':buhuole:' in str(p.get('id') or ''))) or (p.get('merchant')=='spartanhost' and re.fullmatch(r'spartanhost:\d+',str(p.get('id') or ''))):
        m=re.fullmatch(r'\s*(\d{1,3})\s*vCPU\s*·\s*'+SIZE+r'\s*·\s*'+SIZE+r'(?:\s+(?:RAID[- ]?\s*(?:\d+\s*)?)?(?:NVMe|SSD|HDD)(?:\s+SSD)?(?:\s+Storage)?)?\s*',clean(p.get('specs')),re.I)
        if m:
            c,r,ru,d,du=m.groups()
            ram=mb(r,ru);disk=mb(d,du)
            positional={'cpu':num(c,1024),'ram_mb':ram,'disk_gb':disk/1024 if disk is not None else None}
            for k,v in positional.items():
                if v is not None and result[k] is None and (k not in typed or typed[k]==v):
                    result[k]=v

    # SpartanHost cards include DDoS capacity and post-quota throttling.
    # Select the explicitly advertised transfer port, not other speed tokens.
    if p.get('merchant')=='spartanhost' and result['bandwidth_mbps'] is None:
        primary=re.compile(SIZE+r'\s+(?:bandwidth|transfer)\s*@\s*'+BW.pattern,re.I)
        rates=[]
        for hit in primary.finditer(clean(p.get('specs'))):
            rate=num(hit[3],1000000)
            if rate is not None:rates.append(rate*(1000 if hit[4][0].lower()=='g' else 1))
        port=unique(rates)
        if port is not None:
            result['bandwidth_mbps']=port

    for k in ('cpu','ram_mb','disk_gb','traffic_gb','disk_type','bandwidth_mbps'):
        v=typed.get('port_mbps' if k=='bandwidth_mbps' else k)
        if v is None:continue
        if result[k] is None or result[k]=='':result[k]=v
        elif result[k]!=v:
            # DMIT AS3 legacy catalog represents whole TB as decimal GB,
            # while the typed source uses binary GB. Only reconcile exact
            # equivalent whole-TB values for the known AS3 product family.
            if (k=='traffic_gb' and p.get('merchant')=='dmit'
                and re.fullmatch(r'TYO\.AS3\.(?:T1|Pro)\.[A-Z]+',str(p.get('name') or ''),re.I)
                and re.fullmatch(r'\d+\s*GB',clean(p.get('traffic')),re.I)
                and result[k]%1000==0 and v==result[k]/1000*1024):
                result[k]=v
            else:result[k]=None if k!='disk_type' else ''
    if typed.get('traffic_unlimited') and not result['traffic_gb']:
        result['traffic_unlimited']=True
    elif typed.get('traffic_gb') and result['traffic_unlimited']:
        result['traffic_unlimited']=False;result['traffic_gb']=None
    reference,reference_url=spec_reference(p) if include_reference else ({},'')
    if reference:
        raw=specs_for(str(p.get('name') or ''),str(p.get('specs') or ''),str(p.get('traffic') or ''))
        # A null display may conceal a disagreement between typed and raw data.
        # Check both representations before filling any field.
        unlimited=reference.get('traffic_unlimited') is True
        compatible=not (unlimited and any(x.get('traffic_gb') for x in (typed,raw,result))) and not (reference.get('traffic_gb') and result.get('traffic_unlimited'))
        if compatible and all(typed.get(k) in (None,'',v) and raw.get('bandwidth_mbps' if k=='port_mbps' else k) in (None,'',v)
               and result.get('bandwidth_mbps' if k=='port_mbps' else k) in (None,'',v)
               for k,v in reference.items() if k!='traffic_unlimited'):
            if unlimited and not result.get('traffic_unlimited'):
                result['traffic_unlimited']=True
                result['reference_url']=reference_url
                result.setdefault('reference_fields',[]).append('traffic_gb')
            for k,v in reference.items():
                if k=='traffic_unlimited':continue
                key='bandwidth_mbps' if k=='port_mbps' else k
                if result.get(key) in (None,''):
                    result[key]=v
                    result['reference_url']=reference_url
                    result.setdefault('reference_fields',[]).append(key)
    if correction:
        fields=['bandwidth_mbps' if k=='port_mbps' else k for k in correction]
        confirmed=[k for k in fields if result.get(k)==correction.get('port_mbps' if k=='bandwidth_mbps' else k)]
        if confirmed:
            result['reference_url']=correction_url
            result['reference_fields']=list(dict.fromkeys(result.get('reference_fields',[])+confirmed))
    # DataWave plan names explicitly encode the transfer allowance, e.g. 4T.
    # Do not extrapolate other hardware or infer a value from the BF code.
    if p.get('merchant')=='datawave' and result['traffic_gb'] is None and not result['traffic_unlimited'] and not p.get('traffic') and not typed.get('traffic_gb'):
        match=re.search(r'(?<![\w.])([0-9]+(?:\.[0-9]+)?)\s*(T|TB|G|GB)\s*$',clean(p.get('name')),re.I)
        if match:
            result['traffic_gb']=num(float(match.group(1))*(1024 if match.group(2).upper().startswith('T') else 1),1024**4)
    # These named product families explicitly advertise Unlimited transfer.
    # Do not interpret a generic Unlimited label for arbitrary merchants.
    name=clean(p.get('name'))
    explicit_unlimited=(p.get('merchant')=='backwaves' and re.fullmatch(r'(?:HKG|LAX|SG)\s*\|\s*(?:BGP|SIN)\s*\|\s*(?:Global|9929) Unlimited',name,re.I)) or (p.get('merchant')=='radonet' and name.casefold()=='ucom unlimited')
    if explicit_unlimited and not result['traffic_gb'] and not typed.get('traffic_gb'):
        # A conflict can produce a null display: only accept a pure port
        # specification and no explicit transfer quota in the raw text.
        raw_traffic=clean(p.get('traffic'))
        raw_specs=clean(p.get('specs'))
        if BW.fullmatch(raw_traffic) and not any(pattern.search(raw_specs) for pattern in (TRAFFIC,TRAFFIC_FIRST,AFTER_AT)):
            result['traffic_unlimited']=True
    for key in ('bandwidth_in_mbps','bandwidth_out_mbps'):
        if key in typed:result[key]=typed[key]
    if result.get('bandwidth_in_mbps') is not None and result.get('bandwidth_out_mbps') is not None:
        if result['bandwidth_in_mbps']!=result['bandwidth_out_mbps']:
            result['bandwidth_mbps']=None
    return result

try:BRAND_DOMAINS=json.loads((Path(__file__).resolve().parent/'data'/'brand-domains.json').read_text())
except (ValueError,OSError):BRAND_DOMAINS={}
def merchant_hosts(merchant):
    return registry.link_hosts_for(merchant)

def clean_product_url(url,merchant):
    if not isinstance(url,str) or not url:return ''
    try:
        u=urllib.parse.urlsplit(url)
        if u.scheme!='https' or not u.hostname or u.username or u.password or u.port not in (None,443):return ''
        if u.hostname not in merchant_hosts(merchant):return ''
        q=urllib.parse.parse_qsl(u.query,keep_blank_values=True)
        tracking={'aff','affid','ref','affiliate','referral','refid','ref_code','refcode','affiliate_id','aff_id','referral_code','invite','invite_code'}
        clean=[(k,v) for k,v in q if k.lower() not in tracking and not k.lower().startswith('utm_')]
        if len(clean)!=len(q):
            pid=next((v for k,v in clean if k=='pid' and v.isdigit()),None)
            if u.path.endswith('/aff.php'):
                if not pid:return ''
                return urllib.parse.urlunsplit(('https',u.netloc,u.path[:-7]+'cart.php',urllib.parse.urlencode({'a':'add','pid':pid}),''))
            if not clean and u.path in ('','/'):return ''
        return urllib.parse.urlunsplit(('https',u.netloc,u.path,urllib.parse.urlencode(clean),''))
    except (ValueError,TypeError):return ''

def product_link_info(p):
    m=str(p.get('merchant') or '')
    url=clean_product_url(p.get('url'),m)
    if not url and m=='ppflight' and str(p.get('pid') or '') in {'56','57','58','59','60','61','70','71','72','73','74','75','76','77','83','84','85','86','88','89'}:
        # Public SKU IDs; official landing-page PID, no referral code.
        url='https://www.ppflight.com/?pid='+str(p['pid'])
    official=registry.ALL_MERCHANTS.get(m,{}).get('link_hosts',[])
    home='https://'+official[0]+'/' if official else ''
    if m=='datawave' and 'datawave.sh' in merchant_hosts(m):home='https://datawave.sh/console/product/createServer'
    if not home:
        hosts=sorted(registry.hosts_for(m))
        if hosts:home='https://'+hosts[0]+'/'
    # A generic provider page is useful, but must not be sold as a SKU order link.
    if not url:return '',home,'merchant' if home else ''
    u=urllib.parse.urlsplit(url);q=dict(urllib.parse.parse_qsl(u.query))
    path=q.get('rp',u.path).rstrip('/')
    exact=bool((q.get('pid','').isdigit() and (q.get('a')=='add' or m=='ppflight')) or q.get('planId','').isdigit() or re.search(r'/stores?/[^/]+/[^/]+$',path,re.I) or re.search(r'/order/[^/]+/[^/]+$',path,re.I))
    if m in ('vmrack','flawlessnode'):
        from discovery import product_link
        exact=exact or bool(product_link(url,m,registry.hosts_for(m)))
    return url,home,'product' if exact else 'merchant'

def decorate(row):
    p=dict(row);n,s,t=map(str,(p.get('name') or '',p.get('specs') or '',p.get('traffic') or ''))
    country,city,code=product_location(p)
    labels=networks_for(p);specs=product_specs(p);url,home,link_kind=product_link_info(p)
    has_specs=any(specs.get(k) is not None for k in ('cpu','ram_mb','disk_gb','traffic_gb','bandwidth_mbps')) or specs['traffic_unlimited']
    has_price=bool((p.get('quote') or {}).get('price') or p.get('price'))
    # Keep every identity, subscription and observation; thin, unverified rows
    # are opt-in in the browser. An actual observation always stays visible.
    browseable=bool(p.get('status') in ('in','out') or has_specs or has_price or link_kind=='product')
    p['display']={'name':compact_name(p),'specs':specs,'route_labels':list(labels),'route_keys':route_filter_keys(labels),'product_url':url,'merchant_url':home,'link_kind':link_kind,'has_specs':has_specs,'browseable':browseable,'route_scope':(route_profile(p) or {}).get('scope','fixed'),'country':country,'location':city,'location_code':code,'region_group':country_group(country)}
    p['display'].update(contract.query_projection(p,p['display']))
    return p
def route_match(term,p):
    q=clean(term).casefold();q=ROUTE_ALIASES.get(q,q)
    keys=route_filter_keys(networks_for(p))
    if q in ROUTE_KEYS:return q in keys
    return q in route_search(p)
def route_search(p):
    return (' '.join(networks_for(p))).casefold()
