import importlib
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock

with unittest.mock.patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    trial = importlib.import_module('balanced_warm_trial')


def profile(total=10240*512, mass=300.25):
    return struct.pack('<IIIQf',0x53553451,1,10240,total,mass)+struct.pack('<f', 1)*10240


class BalancedWarmTrialTests(unittest.TestCase):
    def test_profile_geometry_token_floor_and_histogram(self):
        total = trial.expert_bytes(b'q4lite tier: slab size classes (bytes: on the card / all): 512: 3000 / 10240;\n')
        self.assertEqual(trial.profile_mass(profile(),total),300.25)
        for raw in (profile()[:-1],profile(total+1),profile(mass=255),profile(mass=float('nan')),
                    profile()[:-4]+struct.pack('<f',-1)):
            with self.subTest(length=len(raw)):
                with self.assertRaises(ValueError):
                    trial.profile_mass(raw,total)

    def test_requires_native_candidate_path_and_same_tracked_mass(self):
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp).resolve()/'routing.usage'
            proof = lambda path,mass: f'q4lite tier: the placement starts from the usage profile {path} ({mass} tokens)\n'.encode()
            self.assertEqual(trial.profile_attestation(proof(clone,300),'warm',clone,300.25),300)
            for log in (b'',proof(clone,320),proof(clone.with_name('other'),300)):
                with self.assertRaises(ValueError):
                    trial.profile_attestation(log,'warm',clone,300.25)
            self.assertIsNone(trial.profile_attestation(b'ranked by STRP profile','stock',None))
            with self.assertRaises(ValueError):
                trial.profile_attestation(proof(clone,300)+b'ranked by STRP profile','stock',None)

    def test_private_profile_never_accepts_global_or_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            self.assertEqual(trial.private_profile(folder,None),'off')
            self.assertEqual(trial.private_profile(folder,folder/'routing.usage'),str(folder/'routing.usage'))
            for path in (Path('routing.usage'),folder.parent/'routing.usage',folder/'another.usage'):
                with self.assertRaises(ValueError):
                    trial.private_profile(folder,path)

    def test_native_placement_requires_fixed_budget_ring_and_no_backoff(self):
        log = b'q4lite tier: 3092 experts (30.2 %) stay in the model file (RAM budget 4608 MiB): read through a pinned ring of 256 slots when a layer selects them\n'
        self.assertEqual(trial.placement(log,'INFO vram_experts=4840')['ram_experts'],2308)
        for raw in (log.replace(b'256 slots',b'384 slots'),log+b'could not pin RAM',b''):
            with self.assertRaises(ValueError):
                trial.placement(raw,'INFO vram_experts=4840')

    def test_warm_reorder_can_change_slab_counts_but_not_allocated_capacity(self):
        def log(entries,chunks=4992):
            return (f'q4lite tier: slab size classes (bytes: on the card / all): {entries};\n'
                    f'tier: {chunks} of 9320 chunks of experts on the card (fixture); SSD tier: 0 layer calls, 0 reads\n').encode()
        original=log('512: 100 / 5000; 1024: 300 / 5240')
        mixed=log('512: 102 / 5000; 1024: 299 / 5240')
        source=dict(slabs=trial.slab_geometry(original),chunks=(4992,9320),effective_ssd_experts=3092)
        counts=dict(vram_experts=400,ssd_experts=3092)
        self.assertEqual(trial.bind_capacity(original,counts,source,'stock')['vram_body_bytes'],358400)
        self.assertEqual(trial.bind_capacity(mixed,counts|dict(vram_experts=401),source,'warm')['vram_body_bytes'],358400)
        for evidence,observed,arm in ((mixed,counts|dict(vram_experts=401),'stock'),(original,counts|dict(ssd_experts=3100),'calibrate'),
                                      (mixed,counts,'warm'),(original.replace(b'4992',b'4993'),counts,'warm')):
            with self.assertRaises(ValueError): trial.bind_capacity(evidence,observed,source,arm)

    def test_candidate_requires_exact_matched_sustained_output_but_never_promotes(self):
        def make(rate):
            return [dict(case=name, correct=True, answer_sha256=expected, expected_sha256=expected,
                         prompt_sha256=prompt, finish='stop', reused_input=0, fresh_input=200, actual_input=200,
                         template_input=200, actual_output=128, decode_tps=rate, decode_ms=round(127000/rate,1))
                    for name,prompt,expected in trial.fixture_ids()]
        a,b = make(18),make(21)
        result = trial.compare(a,b)
        self.assertTrue(result['candidate'])
        self.assertFalse(result['promoted'])
        b[1]['fresh_input'] = 199
        result = trial.compare(a,b)
        self.assertFalse(result['candidate'])
        self.assertIsNone(result['comparisons'][1]['delta_decode_tps'])

    def test_timing_does_not_count_prefill_or_round_up_a_target_crossing(self):
        row = dict(actual_output=136, decode_ms=6750.3, decode_tps=20.00)
        low, high = trial.rate_bounds(row)
        self.assertLess(high,20.0)  # 135 actual decode steps, not 136
        self.assertIsNone(trial.rate_bounds(row | dict(decode_tps=21.0)))
        self.assertIsNone(trial.rate_bounds(row | dict(decode_ms=float('nan'))))
        low,high = trial.rate_bounds(dict(actual_output=136, decode_ms=7239.4, decode_tps=18.65))
        self.assertLess(low,135000/7239.4)
        self.assertGreater(high,135000/7239.4)

    def test_copy_scoring_preserves_surrounding_whitespace(self):
        prompt=object.__new__(trial.VerbatimPrompt)
        prompt.tokenizer=Mock()
        prompt.tokenizer.decode.return_value=' extra\n'.replace('extra','words')
        self.assertEqual(prompt.text([1,2]),' words\n')
        prompt.tokenizer.decode.assert_called_once_with([1,2],skip_special_tokens=True)

    def test_candidate_profile_must_remain_frozen_through_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp).resolve()/'routing.usage'
            frozen = profile()
            clone.write_bytes(frozen)
            log=f'q4lite tier: the placement starts from the usage profile {clone} (300 tokens)\n'.encode()
            self.assertEqual(trial.profile_at_close(log,'warm',clone,frozen,10240*512)['sha256'],trial.sha(frozen))
            clone.write_bytes(profile(mass=400))
            with self.assertRaises(ValueError):
                trial.profile_at_close(log,'warm',clone,frozen,10240*512)
