"""Bounded, opt-in wait for a ready Inkling streaming inference slot.

One instance per gateway/runtime lifetime. Call after auth/validation, before
response headers, and use the context manager's lease (never release the
runtime directly). Only pass a client-supplied retry key kept stable across
attempts of the same logical operation. Unkeyed traffic stays outside this
queue; never fall back to another admission path after a queue refusal.

The caller supplies a nonblocking, non-consuming cancellation probe and
calls invalidate() before stop/swap attempts, outside runtime.state_lock.
No request content, raw key, callback or response is retained by the queue.
"""
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import math
import re
import threading
import time

from .registry import StackError

INKLING_MODELS = frozenset({'inkling2-mini', 'inkling2-mini-long', 'inkling2-mini-100k'})
_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9._~-]{15,127}', re.ASCII)


class InferenceLease:
    """Owned by the admitting handler; release early only after native idle verification."""
    def __init__(self, release, verify, context):
        self._release,self._verify,self.context = release,verify,context

    def verify(self):
        if self._release is None:
            raise StackError('Inkling inference lease was released.',409)
        self._verify()

    def release(self):
        if self._release is not None:
            release, self._release = self._release, None
            release()


class InklingWait:
    def __init__(self, runtime, *, max_waiters=4, max_keys=65536, max_wait=240.0,
                 probe_interval=0.1, clock=time.monotonic):
        if (type(max_waiters) is not int or not 1<=max_waiters<=8 or
                type(max_keys) is not int or not max_waiters<=max_keys<=65536 or
                not 0<max_wait<=240 or not 0.01<=probe_interval<=0.25):
            raise ValueError('Invalid Inkling wait bounds.')
        self.runtime=runtime
        self.max_waiters,self.max_keys,self.max_wait=max_waiters,max_keys,max_wait
        self.probe_interval,self.clock=probe_interval,clock
        self._cv=threading.Condition()
        self._queue=deque()
        self._seen=set()
        self._active=None
        self._epoch=0

    def invalidate(self):
        """Cancel waiting attempts; no cancellation or retry of already leased work."""
        with self._cv:
            self._epoch+=1
            self._cv.notify_all()

    def _resident(self, model):
        r=self.runtime
        with r.state_lock:
            entry=r.record
            if (r.admission_state!='open' or not r.supervisor_generation or not entry or
                    entry.get('model')!=model or entry.get('ready') is not True or
                    type(entry.get('pid')) is not int or entry['pid']<=0 or not entry.get('identity') or
                    r.operation not in (None,'inference')):
                raise StackError('Inkling resident or admission state is no longer eligible.',409)
            return entry,(r.supervisor_generation,entry['pid'],deepcopy(entry['identity']),entry.get('context'))

    def _same(self, model, original, snapshot, *, process=False):
        entry,facts=self._resident(model)
        if entry is not original or facts!=snapshot:
            raise StackError('Inkling resident changed; queued request was not dispatched.',409)
        if process and self.runtime.identify(facts[1])!=facts[2]:
            raise StackError('Inkling resident process identity is unverified.',409)

    @staticmethod
    def _client(cancelled):
        try: closed=cancelled()
        except Exception: closed=True
        if closed is not False:
            raise StackError('Waiting client disconnected or could not be verified.',409)

    @contextmanager
    def admit(self, model, *, stream, retry_key, cancelled, deadline=None):
        """Yield the actual runtime lease once or raise StackError without replay.

        Duplicate tombstones are never evicted (even after cancellation). At
        capacity refuse all new keyed attempts until gateway restart. This is
        not idempotency across restart, across scopes, or for a changed key.
        An unmanaged inference is never waited on: its retry identity is unknown.
        """
        if not isinstance(model,str) or model not in INKLING_MODELS or stream is not True:
            raise StackError('Waiting is only available for resident Inkling streaming requests.',409)
        if not isinstance(retry_key,str) or not _KEY.fullmatch(retry_key):
            raise StackError('Waiting requires a valid stable client retry key.',409)
        if not callable(cancelled): raise StackError('Waiting requires a client cancellation probe.',409)
        if deadline is not None and (type(deadline) not in (float,int) or not math.isfinite(deadline)):
            raise StackError('Invalid Inkling wait deadline.',400)
        expiry=self.clock()+self.max_wait
        if deadline is not None: expiry=min(expiry,deadline)
        ticket=object(); key=hashlib.sha256(retry_key.encode('ascii')).digest(); acquired=False
        with self._cv:
            epoch=self._epoch
        self._client(cancelled)
        entry,snapshot=self._resident(model)
        self._same(model,entry,snapshot,process=True)
        with self._cv:
            if epoch!=self._epoch:
                raise StackError('Inkling wait invalidated by a lifecycle transition.',409)
            if key in self._seen:
                raise StackError('Duplicate retry key; prior attempt is not replayed.',409)
            if len(self._queue)>=self.max_waiters or len(self._seen)>=self.max_keys:
                raise StackError('Inkling wait capacity reached; request was not dispatched.',503)
            if self.clock()>=expiry:
                raise StackError('Inkling wait deadline expired; request was not dispatched.',408)
            self._seen.add(key)
            self._queue.append(ticket)
        def release():
            self.runtime.release()
            with self._cv:
                self._active=None
                self._cv.notify_all()
        def verify():
            self._client(cancelled)
            self._same(model,entry,snapshot,process=True)
            with self._cv:
                if epoch!=self._epoch or self._active is not ticket:
                    raise StackError('Inkling lease invalidated before dispatch.',409)
                if self.clock()>=expiry:
                    raise StackError('Inkling wait deadline expired; request was not dispatched.',408)
        lease=InferenceLease(release,verify,snapshot[3])
        try:
            while True:
                self._client(cancelled)
                self._same(model,entry,snapshot)
                with self._cv:
                    left=expiry-self.clock()
                    if epoch!=self._epoch:
                        raise StackError('Inkling wait invalidated by a lifecycle transition.',409)
                    if left<=0:
                        raise StackError('Inkling wait deadline expired; request was not dispatched.',408)
                    if self._queue[0] is not ticket or self._active is not None:
                        self._cv.wait(min(left,self.probe_interval))
                        continue
                # The head alone may try acquire. No queue/state lock is held.
                # Busy here means other (unmanaged) admission; never wait/retry it.
                self.runtime.acquire('inference')
                acquired=True
                self._same(model,entry,snapshot,process=True)
                self._client(cancelled)
                with self._cv:
                    if epoch!=self._epoch or self.clock()>=expiry:
                        raise StackError('Inkling wait expired or was invalidated; request was not dispatched.',409)
                    if self._queue.popleft() is not ticket:
                        raise RuntimeError('Inkling wait order changed during admission.')
                    self._active=ticket
                    self._cv.notify_all()
                break
            yield lease
        finally:
            if acquired: lease.release()
            with self._cv:
                if ticket in self._queue: self._queue.remove(ticket)
                self._cv.notify_all()
