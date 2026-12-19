import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock

from local_stack import inkling_wide_guard as g
from local_stack.registry import StackError
from local_stack.runtime import ModelRuntime


def physical(ram=6500, vram=15500):
    return {'ram_gib':ram/1024, 'gpu_free_mib':vram}


def process(value=50, **more):
    return {'status':'available','identity_verified':True,'cached':False,'shared_mib':value,**more}


class WideGuardTests(unittest.TestCase):
    def setUp(self):
        self.now=Mock(return_value=100)
        self.trip=Mock()
        self.guard=g.WideGuard(None,None,None,self.trip,clock=self.now)

    def test_exact_rung_costs_and_disjoint_model_scope(self):
        self.assertFalse(g.guarded('inkling2-mini-v31',200192))
        self.assertFalse(g.guarded(g.MODEL,150016))
        self.assertTrue(g.guarded(g.MODEL,175104))
        g.cold_gate(physical(3990,15197),200192)
        with self.assertRaises(StackError):g.cold_gate(physical(3990,15196),200192)
        with self.assertRaises(StackError):g.cold_gate(physical(3989,15197),200192)

    def test_ready_requires_fresh_counter_and_extra_physical_cushion(self):
        with self.assertRaises(StackError):self.guard.arm()
        self.guard.ingest(physical(vram=767),process(),100)
        with self.assertRaises(StackError):self.guard.arm()
        self.guard.ingest(physical(vram=768),process(),100)
        self.guard.arm(); self.guard.check()
        self.now.return_value=105.1
        self.guard.ingest(physical(),process()|{'cached':True},105.1)
        with self.assertRaises(StackError):self.guard.check()

    def test_runtime_thresholds_and_shared_growth(self):
        self.guard.ingest(physical(),process(50),100); self.guard.arm()
        self.guard.ingest(physical(1280,512),process(306),100)
        self.guard.check()
        with self.assertRaises(StackError):self.guard.ingest(physical(),process(307),100)
        with self.assertRaises(StackError):self.guard.ingest(physical(1279,512),process(),100)
        with self.assertRaises(StackError):self.guard.ingest(physical(1280,511),process(),100)

    def test_trip_is_latched_and_never_terminates_replaced_identity(self):
        rt=ModelRuntime.__new__(ModelRuntime)
        import threading
        rt.state_lock=threading.RLock()
        rt.wide_fault=False
        child=Mock(pid=808); child.poll.return_value=None
        rt.child=child; entry={'identity':{'created':'1'},'ready':True}; rt.record=entry
        rt.identify=Mock(return_value={'created':'2'})
        rt._wide_trip(child,entry,'lost owner')
        child.terminate.assert_not_called(); self.assertTrue(rt.wide_fault); self.assertFalse(entry['ready'])
        rt.identify.return_value=entry['identity']
        rt._wide_trip(child,dict(entry),'stale slot')
        child.terminate.assert_not_called()
        rt._wide_trip(child,entry,'verified reserve breach')
        child.terminate.assert_called_once()

    def test_trace_capture_persists_only_startup_placement(self):
        import io
        import threading
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'placement.log'
            ready = threading.Event()
            raw = b'private trace string\nllama_kv_cache: CUDA0 KV buffer size = 1759.50 MiB\n'
            raw += b'llama_kv_cache: CUDA0 KV buffer size = 56.25 MiB\n'
            raw += b'I srv  server_on_li: listening on http://127.0.0.1:18081\n'
            raw += b'CPU KV buffer size = 1.00 MiB\nprivate reply\n'
            g.capture_placement(io.BytesIO(raw), path, ready)
            self.assertTrue(ready.is_set())
            self.assertEqual(path.read_bytes(), b'CUDA0 KV buffer size = 1759.50 MiB\nCUDA0 KV buffer size = 56.25 MiB\n')
            g.placement(path,200192)

    def test_cuda_kv_receipt_is_rung_specific(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'run.log'
            path.write_bytes(b'CUDA0 KV buffer size = 1815.75 MiB\n')
            g.placement(path,200192)
            with self.assertRaises(StackError):g.placement(path,175104)
            path.write_bytes(b'CUDA0 KV buffer size = 1815.75 MiB\nCPU KV buffer size = 0.01 MiB\n')
            with self.assertRaises(StackError):g.placement(path,200192)
