"""Bounded, value-minimizing HTTP diagnostics for public inventory adapters.

Never save headers wholesale, cookies, tokens, raw response bodies or URL query
values. A successful HTTP response is not a validated inventory observation.
"""
import json
import re
import socket
import time
import urllib.error
import urllib.parse
from collections import Counter

from inventory import Client, FetchError

SIGNALS = frozenset(('status', 'state', 'stock_status', 'stockStatus', 'stock',
    'in_stock', 'inStock', 'available', 'online', 'is_online', 'isOnline',
    'healthy', 'health', 'observed_at', 'observedAt', 'checked_at', 'checkedAt',
    'last_success', 'lastSuccess', 'last_success_at', 'lastSuccessAt',
    'last_checked_at', 'lastCheckedAt', 'stock_updated_at', 'stockUpdatedAt',
    'timestamp', 'ts', 'has_more', 'hasMore', 'total', 'total_count'))
WRAPPERS = ('data', 'products', 'merchants', 'items', 'results', 'events',
            'pagination', 'meta', 'stock', 'availability')
SAFE_VALUE = re.compile(r'^[a-zA-Z0-9_.:+\- TtZz]{1,64}$')
MAX_RECORDS = 500


def safe_url(url):
    u = urllib.parse.urlsplit(url)
    # Only include the host and first-level path; arbitrary redirect paths and
    # query values can contain sensitive values even on an anonymous site.
    parts = [p for p in u.path.split('/') if p]
    # Recognize fixed API/commerce paths, not arbitrary tokenized paths.
    known = {'api','public','v1','v2','products','merchants','events','stream',
             'stock','cart.php','store','pricing','zh-CN','en','availability',
             'dedicated','server','availability'}
    path = '/' + '/'.join(p if p in known else '<path>' for p in parts[:5])
    return (u.scheme or 'https') + '://' + (u.hostname or '<unknown>') + path


def kind(value):
    if value is None: return 'null'
    if isinstance(value, bool): return 'boolean'
    if isinstance(value, (int, float)): return 'number'
    if isinstance(value, str): return 'string'
    if isinstance(value, list): return 'array'
    return 'object'


def signal(value):
    if value is None or isinstance(value, (bool,int,float)): return value
    if isinstance(value,str) and SAFE_VALUE.fullmatch(value): return value
    return '<redacted>'


def summarize(value, depth=0):
    """Describe wrapper/row shapes and a tiny bounded sample of stock/time fields."""
    result = {'type':kind(value)}
    if depth >= 4: return result
    if isinstance(value,list):
        result['length']=len(value)
        rows=[r for r in value[:100] if isinstance(r,dict)]
        result['sampled_objects']=len(rows)
        counts={}
        for row in rows:
            for k,v in list(row.items())[:80]:
                # Never log arbitrary long or unusual keys.
                if isinstance(k,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,63}',k):
                    counts.setdefault(k,Counter())[kind(v)]+=1
        result['row_fields']={k:dict(counts[k]) for k in sorted(counts)[:100]}
        result['stock_time_examples']=[{k:signal(r[k]) for k in sorted(SIGNALS & r.keys())} for r in rows[:3]]
        if not rows: result['element_types']=dict(Counter(kind(x) for x in value[:100]))
    elif isinstance(value,dict):
        result['length']=len(value)
        result['fields']={k:kind(v) for k,v in list(value.items())[:80] if isinstance(k,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,63}',k)}
        result['wrappers']={k:summarize(value[k],depth+1) for k in WRAPPERS if k in value and isinstance(value[k],(list,dict))}
        result['signals']={k:signal(value[k]) for k in sorted(SIGNALS & value.keys())}
        if value and not result['wrappers'] and all(isinstance(v,dict) for v in value.values()):
            from itertools import islice
            result['keyed_objects']=summarize(list(islice(value.values(),100)),depth+1)
    return result


def error_class(ex):
    if isinstance(ex,FetchError):
        if str(ex).startswith('HTTP '): return 'http_error'
        return 'fetch_policy_or_rate_limit'
    if isinstance(ex,urllib.error.URLError):
        reason=ex.reason
        if isinstance(reason,socket.gaierror): return 'dns'
        if isinstance(reason,(TimeoutError,socket.timeout)): return 'timeout'
        return 'network_or_tls'
    if isinstance(ex,(TimeoutError,socket.timeout)): return 'timeout'
    if isinstance(ex,json.JSONDecodeError): return 'json_decode'
    if isinstance(ex,ValueError): return 'invalid_response'
    return 'unexpected_error'


class EvidenceClient(Client):
    def __init__(self):
        self.entries=[];self.omitted=0;self.label=''

    def record(self,entry):
        if len(self.entries)<MAX_RECORDS: self.entries.append({'source':self.label,**entry})
        else: self.omitted+=1

    def get(self,url,headers=None,timeout=20,allowed_hosts=None):
        start=time.monotonic();entry={'url':safe_url(url),'request':'GET'}
        try:
            code,h,body,final=super().get(url,headers,timeout,allowed_hosts)
            entry.update(http_status=code,content_type=h.get('Content-Type','').split(';')[0][:80],bytes=len(body),final_url=safe_url(final))
            # Date/Age are public cache/clock hints, not stock observations.
            try:
                from email.utils import parsedate_to_datetime
                if h.get('Date'):entry['http_date_delta_s']=int(time.time()-parsedate_to_datetime(h['Date']).timestamp())
                if h.get('Age') is not None:entry['http_age_s']=int(h['Age'])
            except (ValueError,TypeError,OverflowError):pass
            if body.lstrip()[:1] in (b'{',b'['):
                try: entry['json_shape']=summarize(json.loads(body))
                except (ValueError,RecursionError): entry['json_shape_error']='invalid JSON or excessive nesting'
            elif body: entry['body_kind']='non_json'
            return code,h,body,final
        except Exception as ex:
            entry['error_class']=error_class(ex)
            if isinstance(ex,FetchError):
                entry['retry_after_seconds']=ex.retry
                if str(ex).startswith('HTTP '): entry['http_status']=int(str(ex).split()[1])
            raise
        finally:
            entry['elapsed_seconds']=round(time.monotonic()-start,3);self.record(entry)

    def open(self,url,headers=None,timeout=20,allowed_hosts=None):
        if not headers or headers.get('Accept')!='text/event-stream':
            return super().open(url,headers,timeout,allowed_hosts)
        entry={'url':safe_url(url),'request':'SSE handshake'};start=time.monotonic()
        try:
            response=super().open(url,headers,timeout,allowed_hosts)
            entry.update(http_status=response.getcode(),content_type=response.headers.get('Content-Type','').split(';')[0][:80])
            return response
        except Exception as ex:
            entry['error_class']=error_class(ex);raise
        finally:
            entry['elapsed_seconds']=round(time.monotonic()-start,3);self.record(entry)
