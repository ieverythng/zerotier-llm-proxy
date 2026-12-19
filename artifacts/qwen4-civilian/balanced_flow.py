"""Best-effort local UI telemetry: identifiers and aggregates only, never on a network port."""
from contextlib import contextmanager
import json, threading, time

class Activity:
    def __init__(self, directory, generation, instance):
        self.file=directory/'flow.json'; self.temp=directory/'flow.tmp'
        self.generation=generation; self.instance=instance; self.lock=threading.Lock()
        self.active=False; self.native_active=False; self.completed=0; self.last=None; self.enabled=False

    def _emit(self):
        if not self.enabled: return
        data=dict(generation=self.generation,instance=self.instance,observed_at=time.time(),active=self.active,
                  native_active=self.native_active,completed=self.completed,last_done_at=self.last)
        try:
            self.temp.write_text(json.dumps(data),encoding='utf-8');self.temp.replace(self.file)
        except OSError: pass  # unobservable, never fail a model request for a dashboard

    def start(self):
        with self.lock:
            self.enabled=True; self._emit()

    def heartbeat(self):
        with self.lock: self._emit()

    @contextmanager
    def operation(self, key):
        if not self.enabled: yield; return
        with self.lock:
            setattr(self,key,True); self._emit()
        ok=False
        try:
            yield; ok=True
        finally:
            with self.lock:
                setattr(self,key,False)
                if key=='active' and ok: self.completed+=1;self.last=time.time()
                self._emit()
