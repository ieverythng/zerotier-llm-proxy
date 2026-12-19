import importlib
import json
from pathlib import Path
import tempfile
import time
import sys
import unittest
from unittest.mock import Mock, patch


class NoticeBudgetTests(unittest.TestCase):
    def setUp(self):
        bench = Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'
        with patch.object(sys, 'path', [str(bench), *sys.path]):
            self.driver = importlib.import_module('compare_notice_budget')

    def test_driver_reuses_both_original_cases_in_order(self):
        driver = self.driver
        calls = [{'case':'ticket'}, {'case':'copy','actual_output':136}]
        out = []
        with patch.object(driver, 'run_tier', return_value={'cases':calls}) as work:
            driver.measure('owner','sample',out.append,repeat=0)
            with self.assertRaises(ValueError):
                driver.measure('owner','sample',out.append,repeat=1)
        work.assert_called_once_with('owner','sample'); self.assertEqual(out,calls)

    def fake_ladder(self, counts, *, fail_at=None, stale=False, duplicate=False):
        d = self.driver
        calls = []
        def fake(rung, tier, *, arm, budget, notice_ladder, **kwargs):
            self.assertTrue(notice_ladder)
            self.assertEqual(arm, d.ARM)
            calls.append((tier, budget))
            if calls[-1] == fail_at:
                raise RuntimeError('synthetic runner fault')
            folder = rung / tier
            folder.mkdir()
            t = time.time() - 0.1
            ram, vram = 8000, 13000
            rows = [dict(stage='admitted', repeat=0, context=8192, output_ceiling=256,
                         ram_budget_mib=budget, ring_slots=256, weights_sha256=tier,
                         start_snapshot=dict(at=t-3 if stale else t, ram_mib=ram, vram_mib=vram), started_at=t+0.01),
                    dict(stage='ready', instance_id=f'{1 if duplicate else len(calls):032x}'),
                    dict(stage='case', observation=dict(case='ticket', correct=False)),
                    dict(stage='case', observation=dict(case='copy', correct=True, fresh_input=190,
                                                        actual_input=190, actual_output=136, reused_input=0, decode_tps=5.0)),
                    dict(stage='final', guard_samples=5, min_ram_mib=4000, min_vram_mib=1500, closed_at=t+0.02,
                         final_ssd=dict(layer_calls=0, ring_hits=0, reads=0, read_gib=0, wait_s=0))]
            (folder/'stages.jsonl').write_text('\n'.join(json.dumps(dict(tier=tier,arm=arm,**row)) for row in rows),encoding='utf-8')
            count = counts[tier, budget]
            log = f'q4lite tier: {count} experts (45.2 %) stay in the model file (RAM budget {budget} MiB): read through a pinned ring of 256 slots when a layer selects them\n'
            (folder/'engine-8192-512-0.stderr.log').write_text(log,encoding='ascii')
        with tempfile.TemporaryDirectory() as output, patch.object(d,'run_stress_tier',fake), \
                patch.object(d,'sample',side_effect=lambda: dict(at=time.time(),ram_mib=8000,vram_mib=13000)), \
                patch.object(d,'require_stopped'), patch.object(d,'host_facts',return_value='host'):
            params = dict(prompt=None, life=Mock(), files=Mock(), hashes={tier:tier for tier in d.TIERS}, host='host')
            if fail_at or stale or duplicate:
                with self.assertRaises((RuntimeError, ValueError)):
                    d.run_ladder(Path(output),d.TIERS,**params)
            else:
                d.run_ladder(Path(output),d.TIERS,**params)
            with (Path(output)/'ladder.jsonl').open(encoding='utf-8') as file:
                events = [json.loads(row) for row in file]
        return calls, events

    def test_serial_progress_and_unchanged_placement_stops_only_its_tier(self):
        calls, events = self.fake_ladder({('Balanced',2048):100,('Balanced',2304):100,
                                         ('Ultra',2048):100,('Ultra',2304):50,('Ultra',2560):0})
        self.assertEqual(calls,[('Balanced',2048),('Balanced',2304),('Ultra',2048),('Ultra',2304),('Ultra',2560)])
        closed = [e['trial'] for e in events if e['stage']=='closed']
        self.assertEqual(len(closed),len(calls))
        self.assertEqual(closed[1]['prior_effective_ssd_experts'],100)
        self.assertNotIn('prior_effective_ssd_experts',closed[2])
        self.assertTrue(all(trial['cases'][0]['correct'] is False for trial in closed))
        self.assertTrue(all(len(e['source_sha256']['journal'])==64 for e in closed))

    def test_runner_fault_does_not_repeat_or_admit_second_tier(self):
        calls, events = self.fake_ladder({}, fail_at=('Balanced',2048))
        self.assertEqual(calls,[('Balanced',2048)])
        self.assertEqual([e['stage'] for e in events],['attempt','fault'])

    def test_stale_admission_sample_and_reused_instance_fail_closed(self):
        counts = {('Balanced',2048):100,('Balanced',2304):90}
        calls, _ = self.fake_ladder(counts, stale=True)
        self.assertEqual(calls,[('Balanced',2048)])
        calls, _ = self.fake_ladder(counts, duplicate=True)
        self.assertEqual(calls,[('Balanced',2048),('Balanced',2304)])

    def test_pin_backoff_and_explicit_zero_placement_are_not_guesses(self):
        d = self.driver
        self.assertEqual(d.placement(b'drive reads of experts: 0 (every expert was in VRAM or pinned RAM)\n',2048),(0,False))
        example = b'q4lite tier: 4631 experts (45.2 %) stay in the model file (RAM budget 2048 MiB): read through a pinned ring of 256 slots when a layer selects them\r\n'
        self.assertEqual(d.placement(example+b'q4lite tier: pinning 1200 MiB of RAM failed for the RAM tier\n',2048),(4631,True))
        with self.assertRaises(ValueError):d.placement(example,2304)
        with self.assertRaises(ValueError):d.placement(example*2,2048)
        self.assertEqual((len(d.BUDGETS),d.BUDGETS[-1]),(25,8192))
