"""Shared deadline accounting, without a global serial work queue.

Workers keep their own request gates, backoff and concurrency. Next execution
is a monotonic deadline projected into UTC only when exported for display.
"""
import threading
import time
from radar_time import now_s

class Scheduler:
    def __init__(self,wall=time.time,mono=time.monotonic):
        self.wall=wall;self.mono=mono;self.lock=threading.Lock();self.jobs={}

    def begin(self,name,interval,mode='poll'):
        with self.lock:
            prev=self.jobs.get(name,{})
            started=self.mono()
            self.jobs[name]={'interval_s':interval,'mode':mode,
                'last_attempt_at':int(self.wall()),'last_success_at':prev.get('last_success_at'),
                'last_completed_at':prev.get('last_completed_at'),'running':True,
                'started_mono':started,'next_mono':None,'duration_ms':prev.get('duration_ms'),
                'result':prev.get('result')}
            return started

    def finish(self,name,result,interval,delay=None,minimum=1,from_start=True):
        with self.lock:
            row=self.jobs[name];now=self.mono()
            # A successful normal cycle is start-to-start. Explicit failure
            # retry and queue gating are completion-relative.
            wait=max(minimum,interval-(now-row['started_mono'])) if delay is None and from_start else max(minimum,interval if delay is None else delay)
            row.update(running=False,last_completed_at=int(self.wall()),
                       result=result,next_mono=now+wait,
                       duration_ms=round((now-row['started_mono'])*1000))
            if result=='ok':row['last_success_at']=int(self.wall())
            return wait

    def records(self):
        with self.lock:
            wall=self.wall();mono=self.mono();out={}
            for name,r in self.jobs.items():
                row={k:v for k,v in r.items() if k not in ('started_mono','next_mono')}
                row['next_attempt_at']=int(wall+max(0,r['next_mono']-mono)+0.999) if r['next_mono'] is not None else None
                out[name]=row
            return out

    def wait(self,stop,name,result,interval,delay=None,minimum=1,from_start=True):
        return stop.wait(self.finish(name,result,interval,delay,minimum,from_start))
