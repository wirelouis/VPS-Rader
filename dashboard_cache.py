"""Bounded single-flight JSON snapshot cache for concurrent dashboard readers.
No persistent cache and no extension of stock/quote validity.
"""
import gzip,json,threading,time
from collections import Counter
import radar_time as rt

class Busy(RuntimeError):pass
class DashboardCache:
    def __init__(self,max_age=1.5):
        self.lock=threading.Lock();self.stats_lock=threading.Lock()
        self.entries={};self.max_age=max_age;self.counts=Counter();self.last={}
    def get(self,key,build):
        started=time.monotonic()
        if not self.lock.acquire(timeout=8):
            with self.stats_lock:self.counts['busy']+=1
            raise Busy('dashboard build busy')
        try:
            now=time.time();mono=time.monotonic()
            cached=self.entries.get(key)
            if cached and mono<cached[0] and cached[1]<=now<cached[2]:
                with self.stats_lock:self.counts['hits']+=1
                return cached[3]
            result=build()
            raw=json.dumps(result,ensure_ascii=False,separators=(',',':')).encode('utf-8')
            # Inclusive source TTL is represented by the exclusive expiration
            # timestamp. Do not reuse a response once any included live stock
            # or quote can have expired, nor after a wall-clock adjustment.
            end=time.time()
            expiries=[x for p in result.get('products',[]) for x in (p.get('stock_expires_at'),p.get('quote_expires_at'),p.get('availability_expires_at')) if isinstance(x,(int,float)) and x>0]
            deadline=min([now+self.max_age,*expiries])
            if mono+self.max_age>time.monotonic() and deadline>end:
                if len(self.entries)>=4:self.entries.clear()
                self.entries[key]=(mono+self.max_age,now,deadline,raw)
            else:self.entries.pop(key,None)
            with self.stats_lock:
                self.counts['builds']+=1
                self.last={'build_ms':round((time.monotonic()-started)*1000),'json_bytes':len(raw),'at':int(end)}
            return raw
        finally:self.lock.release()
    def stats(self):
        with self.stats_lock:return dict(self.last,hits=self.counts['hits'],builds=self.counts['builds'],busy=self.counts['busy'])

class DashboardSnapshot:
    """Last complete public dashboard; a failed rebuild never clears it.
    Consumers must use snapshot_at and per-product expiry, not treat it as live.
    Process restart clears this in-memory copy.
    """
    def __init__(self):
        self.lock=threading.Lock();self.raw=None;self.snapshot_at=None;self.published_mono=None
    def publish(self,result):
        if not isinstance(result.get('products'),list) or not isinstance(result.get('snapshot_at'),(int,float)):
            raise ValueError('invalid dashboard snapshot')
        raw=json.dumps(result,ensure_ascii=False,separators=(',',':')).encode('utf-8')
        packed=gzip.compress(raw,compresslevel=3,mtime=0)
        with self.lock:self.raw=raw;self.packed=packed;self.snapshot_at=result['snapshot_at'];self.published_mono=time.monotonic()
        return raw
    def get(self,compressed=False):
        with self.lock:
            if self.raw is None:return None
            # A cached response keeps the original as-of timestamp. Reject
            # a stale/future generation rather than laundering it as live.
            now=time.time()
            if not self.snapshot_at-rt.FUTURE_TOLERANCE_S<=now<=self.snapshot_at+rt.SNAPSHOT_STALE_S or time.monotonic()-self.published_mono>rt.SNAPSHOT_STALE_S:return None
            return self.packed if compressed else self.raw
