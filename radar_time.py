"""Time contract: UTC epoch seconds, exclusive expiry, Beijing presentation.

Durations and scheduling use monotonic clocks; transport receipt never
renews an upstream observation. Legacy SQL stores integer seconds.
"""
import datetime as dt
import math
import time
import logging
from email.utils import parsedate_to_datetime

DISPLAY_ZONE = 'Asia/Shanghai'
BEIJING = dt.timezone(dt.timedelta(hours=8), 'UTC+8')
FUTURE_TOLERANCE_S = 5
DASHBOARD_INTERVAL_S = 12
BROWSER_REFRESH_S = 15
SNAPSHOT_STALE_S = 45
PRICE_TTL_S = 900
ARCHIVE_INTERVAL_S = 86400
STREAM_HEALTH_TTL_S = 180

def now_s():
    return int(time.time())

def parse_epoch(value):
    if value is None or isinstance(value,bool):
        return None
    try:
        n = float(value)
        if not math.isfinite(n):
            return None
        # Accept the two documented numeric formats, not arbitrary microseconds.
        if n >= 10**12:
            n /= 1000
        return int(n) if 0 < n < 253402300800 else None
    except (TypeError,ValueError,OverflowError):
        try:
            d=dt.datetime.fromisoformat(str(value).replace('Z','+00:00'))
            n=int(d.timestamp()) if d.tzinfo else 0
            return n if n>0 else None
        except (TypeError,ValueError,OverflowError,OSError):
            return None

def expiry(observed,ttl):
    # Preserve the previous inclusive integer-second TTL exactly.
    return observed+ttl+1 if observed is not None and observed>0 else None

def fresh(observed,now,ttl):
    end=expiry(observed,ttl)
    return end is not None and observed<=now+FUTURE_TOLERANCE_S and now<end

def direct_observation(headers,now,ttl):
    """A direct HTTP check is not an actual stock-change timestamp."""
    try:
        age=int(headers.get('Age','0'))
        if age<0:return None
        ts=now-age
        if headers.get('Date'):
            d=parsedate_to_datetime(headers['Date'])
            if d.tzinfo is None:return None
            origin=int(d.timestamp())
            if origin>now+FUTURE_TOLERANCE_S:return None
            ts=min(ts,origin)
        return ts if fresh(ts,now,ttl) else None
    except (ValueError,TypeError,OverflowError,OSError):
        return None

def absolute(ts,date_only=False):
    if ts is None or ts<=0:return '—'
    return dt.datetime.fromtimestamp(ts,BEIJING).strftime('%Y-%m-%d' if date_only else '%Y-%m-%d %H:%M:%S')

class BeijingFormatter(logging.Formatter):
    def formatTime(self,record,datefmt=None):
        return dt.datetime.fromtimestamp(record.created,BEIJING).strftime(datefmt or '%Y-%m-%d %H:%M:%S')+' UTC+8'

def contract():
    return {'version':1,'unit':'seconds','timezone':DISPLAY_ZONE,
            'future_tolerance_s':FUTURE_TOLERANCE_S,
            'dashboard_interval_s':DASHBOARD_INTERVAL_S,
            'browser_refresh_s':BROWSER_REFRESH_S,
            'snapshot_stale_s':SNAPSHOT_STALE_S}

def source_interval(name,stockping_interval=30):
    """Legacy/restart fallback only; running workers report actual configuration."""
    import os
    prefix=name.split('.')[0]
    configs={
        'stockping':('POLL_INTERVAL',stockping_interval,15),
        'kunai':('KUNAI_INTERVAL',60,30),
        'ppflight':('PPFLIGHT_INTERVAL',30,15),
        'akile':('AKILE_INTERVAL',60,30),
        'cubecloud':('CUBECLOUD_INTERVAL',180,120),
        'vmrack':('VMRACK_INTERVAL',120,60),
        'whmcs':('WHMCS_INTERVAL',180,60),
        'official':('DISCOVERY_INTERVAL',300,180),
        'details':('DETAIL_INTERVAL',180,120),
        'ovh':('OVH_INTERVAL',300,120),
        'buhuole':('BUHUOLE_INTERVAL',600,300),
        'spacevps':('SPACEVPS_INTERVAL',300,120),
    }
    if prefix=='gap':return 300
    key,default,minimum=configs.get(prefix,('',3600,1))
    try:interval=max(minimum,int(os.getenv(key,str(default))))
    except (TypeError,ValueError):interval=default
    if prefix=='official' and name in ('official.bwh','official.vps'):interval=max(interval,3600)
    return interval
