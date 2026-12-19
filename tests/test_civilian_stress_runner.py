import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

_MODULES = Path(__file__).resolve().parents[1] / 'artifacts' / 'qwen4-civilian'
with patch.object(sys, 'path', [str(_MODULES), *sys.path]):
    runner = importlib.import_module('compare_stock_tiers')
    bench = importlib.import_module('bench')

_STARTUP = b'SSD tier: 0 layer calls, 0 ring hits, 0 reads (0.00 GiB), 0.00 s waiting\n'
_FINAL = b'SSD tier: 8160 layer calls, 8069 ring hits, 15708 reads (33.80 GiB), 56.90 s waiting\n'


class StressRunnerTests(unittest.TestCase):
    def test_matched_schedule_and_holdout(self):
        pair = ('Balanced', 'Ultra')
        self.assertEqual(runner.stress_plan('baseline'), (pair, 1536, 0))
        self.assertEqual(runner.stress_plan('challenger'), (pair, 2048, 0))
        self.assertEqual(runner.stress_plan('holdout'), (pair[::-1], 1536, 1))
        self.assertEqual(runner.stress_plan('holdout', 2048), (pair[::-1], 2048, 1))
        with self.assertRaises(ValueError):
            runner.stress_plan('baseline', 2048)

    def test_startup_is_not_a_final_ssd_total(self):
        with tempfile.TemporaryDirectory() as tmp:
            logpath = Path(tmp) / 'stderr.log'
            logpath.write_bytes(_STARTUP)
            self.assertIsNone(runner.final_ssd_report(logpath))
            logpath.write_bytes(_STARTUP + _FINAL)
            self.assertEqual(runner.final_ssd_report(logpath), dict(layer_calls=8160, ring_hits=8069,
                             reads=15708, read_gib=33.80, wait_s=56.90))

    def test_quality_miss_journaled_and_owned_close_precedes_final_report(self):
        self.exercise(hard_fault=False)

    def test_hard_fault_preserves_evidence_and_propagates_stop(self):
        self.exercise(hard_fault=True)

    def exercise(self, *, hard_fault):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / 'Balanced' / 'stages.jsonl'
            read = lambda: [json.loads(line) for line in path.read_text().splitlines()]
            engine = SimpleNamespace(guard=SimpleNamespace(summary=lambda: (4, 3900, 1200, None)),
                                     process=SimpleNamespace(poll=Mock(return_value=None)),
                                     instance_id='cold', info='INFO fixture', ready='READY fixture')

            @contextmanager
            def owned(folder, prompt, context, chunk, vision, **knobs):
                self.assertEqual((context, chunk, vision), (8192, 512, False))
                self.assertEqual(knobs['stress_budget_mib'], 2048)
                self.assertEqual(read()[0]['stage'], 'admitted')
                try:
                    yield engine
                finally:
                    (folder / 'engine-8192-512-0.stderr.log').write_bytes(_STARTUP + _FINAL)
                    engine.process.poll.return_value = 0

            def workload(worker, sample, emit, *, repeat):
                self.assertIs(worker, engine)
                self.assertEqual(repeat, 0)
                self.assertEqual(read()[-1]['stage'], 'ready')
                emit({'case': 'short', 'passed': False})
                self.assertEqual(read()[-1]['observation'], {'case': 'short', 'passed': False})
                if hard_fault:
                    raise RuntimeError('mock guard fault')
                emit({'case': 'copy', 'passed': True})

            with patch.multiple(runner, Engine=owned, require_stopped=Mock(), require_memory=Mock(),
                                sample=Mock(), host_facts=lambda: 'host'), redirect_stdout(StringIO()):
                def launch():
                    runner.run_stress_tier(directory, 'Balanced', arm='challenger', budget=2048, repeat=0,
                                           prompt=None, life=Mock(), files=Mock(), hashes={'Balanced': 'pin'},
                                           host='host', workload=workload)
                if hard_fault:
                    with self.assertRaisesRegex(RuntimeError, 'mock guard fault'):
                        launch()
                    self.assertEqual([row['stage'] for row in read()], ['admitted', 'ready', 'case', 'stopped'])
                else:
                    launch()
                    self.assertEqual([row['stage'] for row in read()], ['admitted', 'ready', 'case', 'case', 'final'])
                    self.assertEqual(read()[-1]['final_ssd']['reads'], 15708)

    def test_tier_deadline_stops_receive_and_request_before_native_io(self):
        engine = bench.Engine(Path('.'), None, 8192, 512, False, tier='Balanced',
                              stress_budget_mib=1536, stress_deadline=0)
        with self.assertRaises(TimeoutError):
            engine._recv(float('inf'))
        with self.assertRaises(TimeoutError):
            engine.infer('synthetic', cap=256, timeout=180, thinking=False)
        with self.assertRaises(ValueError):
            engine.infer('synthetic', cap=256, timeout=181, thinking=False)
