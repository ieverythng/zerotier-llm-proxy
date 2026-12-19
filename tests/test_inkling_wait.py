"""Offline gateway-like admission tests; actual runtime lease methods, no native work."""
import threading
import time
import unittest
from unittest.mock import Mock

from local_stack.inkling_wait import InklingWait
from local_stack.registry import StackError
from local_stack.runtime import ModelRuntime

MODEL='inkling2-mini'


def key(n):
    return f'synthetic-retry-{n:04d}'


def runtime():
    rt=ModelRuntime.__new__(ModelRuntime)
    rt.state_lock=threading.RLock()
    rt.lock=threading.Lock()
    rt.admission_state='open'
    rt.operation=None
    rt.override_request=None
    rt.supervisor_generation='g-current'
    rt.record=dict(model=MODEL,ready=True,pid=123,identity={'created':'fixture'},context=16384)
    rt.identify=Mock(return_value=rt.record['identity'])
    return rt


class InklingWaitTests(unittest.TestCase):
    def setUp(self):
        self.rt=runtime()
        self.queue=InklingWait(self.rt,probe_interval=.01)

    def admit(self,n,**overrides):
        return self.queue.admit(MODEL,**({'stream':True,'retry_key':key(n),'cancelled':lambda:False}|overrides))

    def spawn(self,n,order,**overrides):
        started=threading.Event()
        results=[]
        count=0
        probe=overrides.pop('cancelled',lambda:False)
        def cancelled():
            nonlocal count
            count+=1
            if count==2: started.set()  # First loop probe, after ticket registration.
            return probe()
        def handler():
            try:
                with self.admit(n,cancelled=cancelled,**overrides):
                    if not self.rt.lock.locked() or self.rt.operation!='inference':
                        raise AssertionError('missing runtime ownership')
                    order.append(n)
            except BaseException as exc: results.append(exc)
        thread=threading.Thread(target=handler,daemon=True)
        thread.start()
        self.assertTrue(started.wait(1),'handler did not register a ticket')
        return thread,results

    def settled(self,thread):
        t,results=thread
        t.join(2)
        self.assertFalse(t.is_alive(),'handler failed to settle within test deadline')
        return results

    def test_fifo_and_exactly_once_release_at_stream_terminal(self):
        order=[]
        with self.admit(0) as active:
            self.assertTrue(self.rt.lock.locked())
            a=self.spawn(1,order); b=self.spawn(2,order)
            self.assertEqual(order,[])
            with self.assertRaisesRegex(StackError,'Duplicate'):
                with self.admit(1): self.fail('duplicate admission')
            active.release()  # Gateway's native-idle/SSE terminal seam.
            active.release()
            self.assertEqual(self.settled(a),[])
            self.assertEqual(self.settled(b),[])
        self.assertEqual(order,[1,2])
        self.assertFalse(self.rt.lock.locked())
        with self.assertRaisesRegex(StackError,'Duplicate'):
            with self.admit(2): self.fail('terminal key replayed')

    def test_cancellation_and_deadline_do_not_publish_or_replay(self):
        order=[]; closed=threading.Event()
        with self.admit(0):
            a=self.spawn(1,order,cancelled=closed.is_set)
            b=self.spawn(2,order,deadline=time.monotonic()+.2)
            closed.set()
            self.assertIn('disconnected',str(self.settled(a)[0]))
            self.assertEqual(self.settled(b)[0].status,408)
            self.assertEqual(order,[])
            for i in (1,2):
                with self.assertRaisesRegex(StackError,'Duplicate'):
                    with self.admit(i): self.fail('retired request replayed')
        with self.admit(3): self.assertTrue(self.rt.lock.locked())

    def test_stop_or_swap_cancels_waiter_even_when_model_stays_the_same(self):
        for change in ('invalidate','record','generation','stop'):
            with self.subTest(change=change), self.admit(10+('invalidate','record','generation','stop').index(change)):
                order=[]
                a=self.spawn(20+('invalidate','record','generation','stop').index(change),order)
                with self.rt.state_lock:
                    old=self.rt.record,self.rt.supervisor_generation,self.rt.admission_state
                    if change=='record': self.rt.record=dict(self.rt.record)
                    elif change=='generation': self.rt.supervisor_generation='g-replaced'
                    elif change=='stop': self.rt.admission_state='stopping'
                if change=='invalidate': self.queue.invalidate()
                try:
                    self.assertEqual(self.settled(a)[0].status,409)
                    self.assertEqual(order,[])
                finally:
                    with self.rt.state_lock:
                        self.rt.record,self.rt.supervisor_generation,self.rt.admission_state=old

    def test_identity_change_at_actual_acquire_fails_and_releases(self):
        acquire=self.rt.acquire
        def changed(operation):
            acquire(operation)
            self.rt.identify.return_value={'created':'different'}
        self.rt.acquire=changed
        with self.assertRaisesRegex(StackError,'identity'):
            with self.admit(1): self.fail('replaced process admitted')
        self.assertFalse(self.rt.lock.locked())

    def test_no_key_nonstream_and_unmanaged_admission_fail_closed(self):
        for bad in ({'retry_key':None},{'retry_key':'bad key'},{'stream':False}):
            with self.assertRaises(StackError):
                with self.admit(1,**bad): self.fail('unsupported caller admitted')
        self.rt.acquire('inference')
        try:
            with self.assertRaises(StackError):
                with self.admit(2): self.fail('unmanaged inference admitted')
        finally: self.rt.release()
        with self.assertRaisesRegex(StackError,'Duplicate'):
            with self.admit(2): self.fail('ambiguous key replayed')

    def test_queue_and_retry_ledger_capacity_are_bounded(self):
        self.queue=InklingWait(self.rt,max_waiters=1,max_keys=2,probe_interval=.01)
        order=[]
        with self.admit(0):
            a=self.spawn(1,order)
            with self.assertRaisesRegex(StackError,'capacity'):
                with self.admit(2): self.fail('overflow admitted')
        self.assertEqual(self.settled(a),[])
        self.assertEqual(order,[1])
        with self.assertRaisesRegex(StackError,'capacity'):
            with self.admit(3): self.fail('tombstone evicted')
