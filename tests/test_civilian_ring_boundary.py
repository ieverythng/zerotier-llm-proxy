import importlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

_MODULES = Path(__file__).resolve().parents[1] / 'artifacts' / 'qwen4-civilian'
with patch.object(sys, 'path', [str(_MODULES), *sys.path]):
    ring = importlib.import_module('compare_ring_at_boundary')


def physical():
    return dict(at=time.time(), ram_mib=7500, vram_mib=15000)


def source():
    return dict(instance_id='source', tier='Balanced', budget_mib=4608, closed_at=time.time()-5,
                start_snapshot=physical(), min_ram_mib=2200, min_vram_mib=1700)


class RingBoundaryTests(unittest.TestCase):
    def test_projection_only_debits_negative_host_change(self):
        previous = source()
        self.assertEqual(ring.project_start(previous, physical() | dict(ram_mib=7800))['projected_ram_mib'], 2200)
        self.assertEqual(ring.project_start(previous, physical() | dict(ram_mib=7092))['projected_ram_mib'], 1792)
        with self.assertRaises(RuntimeError):
            ring.project_start(previous, physical() | dict(ram_mib=7091))
        with self.assertRaises(RuntimeError):
            ring.project_start(previous, physical() | dict(at=time.time()+2))

    def test_serial_order_and_no_promotion(self):
        self.exercise(False)

    def test_projected_refusal_stops_before_challenger_or_last_control(self):
        self.exercise(True)

    def exercise(self, refuse):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            baseline = source()
            calls, starts = [], []

            def run(directory, tier, *, budget, notice_ring_slots, notice_preflight, **_):
                self.assertEqual((tier, budget), ('Balanced', 4608))
                calls.append(notice_ring_slots)
                preflight = physical()
                if refuse and notice_ring_slots == 384:
                    preflight['ram_mib'] = 5500
                notice_preflight(preflight)
                starts.append(preflight)

            def read(folder, source, slots):
                index = len(calls)
                return dict(instance_id=str(index), ring_slots=slots, start_snapshot=starts[-1],
                            notice_decode_tps=(18, 20.1, 19)[index-1], closed_at=time.time())

            with patch.multiple(ring, sample=physical, host_facts=lambda: 'host', require_stopped=Mock(),
                                read_ring_receipt=read, run_stress_tier=run):
                def launch():
                    return ring.run_triplet(folder, baseline, prompt=None, life=Mock(), files=Mock(), hashes={}, host='host')
                if refuse:
                    with self.assertRaises(RuntimeError):
                        launch()
                    self.assertEqual(calls, [256, 384])
                    self.assertEqual(len(starts), 1)
                    self.assertEqual(json.loads((folder/'ring.jsonl').read_text().splitlines()[-1])['stage'], 'stopped')
                else:
                    result = launch()
                    self.assertEqual(calls, [256, 384, 256])
                    self.assertTrue(result['first_crossing_candidate'])
                    self.assertTrue(result['independent_validation_required'])
                    self.assertFalse(result['promoted'])

    def test_requires_exact_triplet_and_does_not_attribute_a_baseline_crossing(self):
        def receipts(rates):
            return [dict(ring_slots=slots, notice_decode_tps=rate) for slots, rate in zip((256, 384, 256), rates)]
        with self.assertRaises(ValueError):
            ring.verdict(receipts((18, 21)))
        self.assertFalse(ring.verdict(receipts((18, 19.9, 18)))['first_crossing_candidate'])
        self.assertFalse(ring.verdict(receipts((20, 21, 18)))['first_crossing_candidate'])

    def test_pin_mismatch_blocks(self):
        from copy import deepcopy
        hashes = {k: ring.PINS[k] for k in ('Balanced', 'engine', 'ple', 'tokenizer', 'template')}
        hashes.update(build='build', workload='workload', admission='admission', dllfile='ignored')
        conditions = dict(host='host', sha256=deepcopy(hashes))
        ring.verify_pins(conditions, hashes, 'host', 'Balanced')
        with self.assertRaises(ValueError):
            ring.verify_pins(conditions, hashes | dict(template='wrong'), 'host', 'Balanced')
        with self.assertRaises(ValueError):
            ring.verify_pins(conditions, hashes, 'another-host', 'Balanced')
