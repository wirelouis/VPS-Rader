"""Fair single-process admission of WAL writes; reads and network I/O stay independent."""
import threading,time
from collections import deque
from contextlib import contextmanager
class WriteGate:
    def __init__(self):
        self.condition=threading.Condition();self.high=deque();self.normal=deque()
        self.active=False;self.burst=0;self.completed=0;self.lock_errors=0;self.waits=deque(maxlen=200)
    @contextmanager
    def enter(self,priority=False):
        token=object();start=time.monotonic()
        with self.condition:
            queue=self.high if priority else self.normal;queue.append(token)
            try:
                while True:
                    selected=self.high if self.high and (self.burst<8 or not self.normal) else self.normal
                    if not self.active and selected and selected[0] is token:break
                    self.condition.wait()
                queue.popleft();self.active=True;self.burst=self.burst+1 if priority else 0
                self.waits.append(round((time.monotonic()-start)*1000))
            except BaseException:
                queue.remove(token);self.condition.notify_all();raise
        try:yield
        finally:
            with self.condition:
                self.completed+=1;self.active=False;self.condition.notify_all()
    def failed(self):
        with self.condition:self.lock_errors+=1
    def stats(self):
        with self.condition:
            waits=sorted(self.waits)
            return dict(active=self.active,pending=len(self.normal)+len(self.high),priority_pending=len(self.high),
                        completed=self.completed,lock_errors=self.lock_errors,samples=len(waits),
                        wait_p95_ms=waits[(95*len(waits)+99)//100-1] if waits else None)
