import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


class RingEnvelope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'
        with patch.object(sys, 'path', [str(path), *sys.path]):
            cls.bench = importlib.import_module('bench')

    def engine(self, slots, preflight=lambda value: None, **settings):
        return self.bench.Engine(Path('.'),None,8192,512,False,tier='Balanced',
                                 stress_budget_mib=4608,stress_deadline=150,
                                 notice_ring_slots=slots,notice_preflight=preflight,**settings)

    def test_ring_mode_allows_only_matched_slots_and_requires_physical_check(self):
        for slots in (0,128,255,257,512,True,384.0):
            with self.subTest(slots=slots),self.assertRaises(ValueError): self.engine(slots)
        with self.assertRaises(ValueError): self.engine(384,None)
        with self.assertRaises(ValueError): self.engine(384,notice_ladder=True)
        self.assertEqual(self.engine(384).ring_slots,384)
        self.assertEqual(self.engine(256).ring_slots,256)

    def test_projection_runs_under_reservation_before_native_launch(self):
        events=[]
        from contextlib import contextmanager
        @contextmanager
        def reservation(*_):
            events.append('acquire')
            try:yield
            finally:events.append('release')
        def reject(value):
            self.assertEqual(value,{'fixture':True});events.append('gate');raise RuntimeError('refused')
        engine=self.engine(384,reject)
        with patch.multiple(self.bench,reserve_native=reservation,sample=lambda:{'fixture':True},StackLifecycle=lambda **k:None), patch.object(engine,'_start',side_effect=AssertionError('no launch')):
            with self.assertRaisesRegex(RuntimeError,'refused'): engine.__enter__()
        self.assertEqual(events,['acquire','gate','release'])
