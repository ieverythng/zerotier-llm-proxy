import os
import importlib
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

OUT = Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'
with patch.object(sys, 'path', [str(OUT), *sys.path]):
    trial = importlib.import_module('balanced_context_trial')


def physical():
    return dict(at=time.time(), ram_mib=7000, vram_mib=15000)


def require_local(test, *paths):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all(p.is_file() for p in paths):
        test.skipTest('Local-only: opt in with WATSON_TEST_LOCAL_EVIDENCE=1 and stage the original private inputs.')


class ContextTests(unittest.TestCase):
    def test_only_dedicated_16k_with_verified_2048_and_bounded_timer(self):
        def make(cls=trial.ContextEngine,context=16384,budget=2048,seconds=1780):
            return cls(None,None,context,512,False,tier='Balanced',notice_ring_slots=256,
                       notice_preflight=lambda s:None,stress_budget_mib=budget,stress_deadline=time.monotonic()+seconds)
        make()
        for args in (dict(cls=trial.Engine),dict(context=32768),dict(budget=4608),dict(seconds=1900)):
            with self.assertRaises(ValueError): make(**args)

    def test_no_credit_for_elastic_eviction_or_extra_free_vram(self):
        start = physical(); prior = dict(start_snapshot=start,min_ram_mib=3600,min_vram_mib=1751,closed_at=start['at']-2)
        self.assertEqual(trial.projection(prior,physical()|{'vram_mib':15800})['after_debit_vram_mib'],1367)
        with self.assertRaises(RuntimeError): trial.projection(prior,physical()|{'vram_mib':14912})

    def test_portable_evidence_locator_requires_exact_directory_identity(self):
        key = 'WATSON_SYNTHETIC_CONTEXT_EVIDENCE'
        with tempfile.TemporaryDirectory() as tmp:
            expected = Path(tmp)/('private-context-'+'a'*32)
            unexpected = Path(tmp)/('private-context-'+'b'*32)
            expected.mkdir(); unexpected.mkdir()
            digest = trial.sha(expected.name.encode())
            with patch.dict(os.environ, {key:str(expected)}):
                self.assertEqual(trial.private_run_directory(key,digest),expected.resolve())
            with patch.dict(os.environ, {key:str(unexpected)}),self.assertRaises(ValueError):
                trial.private_run_directory(key,digest)
            with patch.dict(os.environ, {key:''}),self.assertRaises(FileNotFoundError):
                trial.private_run_directory(key,digest)

    def test_private_16k_calibration_does_not_relabel_8k_placement(self):
        require_local(self)
        import json
        try:
            d=trial.reference_16k_folder()
        except FileNotFoundError:
            self.skipTest("Original private 16K run is not staged.")
        require_local(self, d/'stages.jsonl', d/'engine-16384-512-0.stderr.log')
        first=json.loads((d/'stages.jsonl').read_text().splitlines()[0]); obs=(d/'engine-16384-512-0.stderr.log').read_bytes()
        base={'budget_mib':2048,'vram_experts':4840,'effective_ssd_experts':4631}
        cold=trial.reference_16k(base,first['host'],first['sha256']); self.assertEqual(base['vram_experts'],4840)
        w=Mock(info='INFO vram_experts=4833')
        with patch.object(trial,'sample',physical):
            self.assertEqual(trial.ready_evidence(w,obs,cold)['disk'],4685)
            for drift in [obs.replace(b'4985 of 9320',b'4986 of 9320'),obs.replace(b'0.12 of 0.20',b'0.12 of 0.19'),obs.replace(b'2149 / 4320',b'2150 / 4320')]:
                with self.assertRaises(ValueError): trial.ready_evidence(w,drift,cold)
        with self.assertRaises(ValueError): trial.reference_16k(base,{},first['sha256'])

    def test_depths_and_exact_fresh_counters(self):
        # Fake token lengths: no staged files or native process.
        text,expected,n,pos = trial.fixture(lambda s:range(len(s)//3),'independent-seals')
        self.assertGreaterEqual(n,14000)
        self.assertEqual(len(pos),3)
        for code in expected.split(): self.assertEqual(text.count(code),1)
        result = dict(text=expected,finish='stop',completion=18,reused=0,prompt_ids=n,prompt_actual=n)
        self.assertTrue(trial.score(result,expected,n))
        for fault in ({'reused':1},{'prompt_actual':8192},{'text':expected+' '},{'finish':'length'}):
            self.assertFalse(trial.score(result|fault,expected,n))

    def test_ready_refuses_kv_placement_and_headroom_mismatch(self):
        log = (b'q4lite tier: 4631 experts (45.2 %) stay in the model file (RAM budget 2048 MiB): read through a pinned ring of 256 slots when a layer selects them\n'
               b'ranked by STRP profile\nkv: 0.12 of 0.19 GiB mapped under 40 pools (virtual, grows with the context)\n')
        w = Mock(info='INFO vram_experts=4840'); source = dict(vram_experts=4840,effective_ssd_experts=4631)
        with patch.object(trial,'sample',physical):
            trial.ready_evidence(w,log,source)
            for bad in (log+b'pin-backoff',log.replace(b'4631',b'4632'),log.replace(b'0.19',b'0.99')):
                with self.assertRaises(ValueError): trial.ready_evidence(w,bad,source)
        with patch.object(trial,'sample',lambda:physical()|dict(vram_mib=1500)):
            with self.assertRaises(RuntimeError): trial.ready_evidence(w,log,source)
