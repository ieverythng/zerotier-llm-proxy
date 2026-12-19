import importlib
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    holdout = importlib.import_module('notice_holdout')


def physical():
    return dict(at=time.time(), ram_mib=7500, vram_mib=15000)


def cases(rate):
    return [dict(case=name, correct=True, answer_sha256=expected, expected_sha256=expected,
                 finish='stop', fresh_input=215, actual_input=215, template_input=215,
                 reused_input=0, actual_output=152, decode_tps=rate)
            for name,_,expected in holdout.fixture_ids()]


class NoticeHoldoutTests(unittest.TestCase):
    def test_matched_notice_excludes_quality_miss_or_reuse(self):
        results = [dict(tier=t, budget_mib=b, cases=cases(i+15)) for i,(t,b) in enumerate(holdout.ORDER)]
        result = holdout.compare(results)
        self.assertFalse(result['promoted'])
        self.assertEqual(result['comparisons']['Ultra']['delta_decode_tps'], -1)
        self.assertEqual(result['comparisons']['Balanced']['delta_decode_tps'], 1)
        results[1]['cases'][1]['correct'] = False
        results[3]['cases'][1]['reused_input'] = 1
        result = holdout.compare(results)
        self.assertIsNone(result['comparisons']['Ultra']['delta_decode_tps'])
        self.assertIsNone(result['comparisons']['Balanced']['delta_decode_tps'])

    def test_fixed_measurement_continues_after_ticket_miss(self):
        def infer(prompt, **kwargs):
            self.assertEqual(kwargs, dict(cap=256, timeout=180, thinking=False))
            return dict(text='incorrect' if '\n\n' not in prompt else prompt.split('\n\n',1)[1],
                        prompt_ids=210, prompt_actual=210, reused=0, completion=150, finish='stop',
                        wall_s=1, prefill_ms=100, decode_ms=900, decode_tps=15)
        engine = SimpleNamespace(vision=False, context=8192, prompt=SimpleNamespace(ids=lambda *a, **k: [0]*210),
                                 process=SimpleNamespace(poll=lambda: None), infer=Mock(side_effect=infer),
                                 guard=SimpleNamespace(summary=lambda: (4, 3100, 1700, None)))
        rows = []
        holdout.measure(engine, physical, rows.append, repeat=1)
        self.assertEqual([r['correct'] for r in rows], [False, True])
        self.assertEqual([c.args[0] for c in engine.infer.call_args_list], [c[1] for c in holdout.CASES])
        self.assertNotIn('text', rows[1])

    def exercise(self, fail):
        sources = {(t,b): dict(instance_id=f'old-{i}', tier=t, budget_mib=b, closed_at=time.time()-5,
                              start_snapshot=physical(), min_ram_mib=2200, min_vram_mib=1600)
                   for i,(t,b) in enumerate(holdout.ORDER)}
        calls = []

        def run(folder,tier,*,budget,notice_ring_slots,notice_preflight,repeat,arm,**_):
            self.assertEqual((notice_ring_slots,repeat,arm), (256,1,'notice-holdout'))
            calls.append((tier,budget))
            obs = physical()
            if fail and len(calls)==2:
                obs['ram_mib'] = 6000
            notice_preflight(obs)

        def read(folder,source,observations):
            self.assertEqual(len(observations),1)
            return dict(tier=source['tier'], budget_mib=source['budget_mib'], instance_id=f'new-{len(calls)}',
                        closed_at=time.time(), cases=cases(19))

        with tempfile.TemporaryDirectory() as tmp, patch.multiple(holdout, sample=physical,
                require_stopped=Mock(), host_facts=lambda: 'host', run_stress_tier=run, read_result=read):
            def launch():
                return holdout.run_holdout(Path(tmp),sources,prompt=None,life=Mock(),files=Mock(),hashes={},host='host')
            if fail:
                with self.assertRaises(RuntimeError):
                    launch()
                self.assertEqual(calls, list(holdout.ORDER[:2]))
            else:
                self.assertFalse(launch()['promoted'])
                self.assertEqual(calls, list(holdout.ORDER))

    def test_holdout_uses_serial_fixed_conditions(self):
        self.exercise(False)

    def test_hardware_refusal_stops_all_later_conditions(self):
        self.exercise(True)
