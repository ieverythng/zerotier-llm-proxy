import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    import compact_vision_frontier as frontier
    from compact_ram_nvml import qualification_sampler


from managed_compact_ram import EVIDENCE as managed_evidence


def require_local(test, *paths):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all(p.is_file() for p in paths):
        test.skipTest('Local-only: opt in with WATSON_TEST_LOCAL_EVIDENCE=1 and stage the original private inputs.')


class CompactRamTrialTests(unittest.TestCase):
    prior = dict(ram_mib=6013.6, vram_mib=14962)
    end = dict(min_ram=2375.5, min_vram=1192)
    context = 195584

    def sample(self, ram=7200, vram=14962, age=0):
        return dict(ram_mib=ram, vram_mib=vram, at=time.time()-age)

    def test_only_isolated_candidate_accepts_the_lower_ram_window(self):
        policy = frontier.startup_requirements(self.prior,self.end,self.context)
        self.assertAlmostEqual(policy['minimum_ram_mib'],7547.6)
        self.assertEqual(policy['minimum_vram_mib'],14962)
        with self.assertRaises(RuntimeError):
            frontier.startup_gate(self.sample(),self.prior,self.end,self.context)
        trial=frontier.lower_ram_trial_gate(self.sample(),self.prior,self.end,self.context)
        self.assertGreater(trial['modelled_ram_floor_mib'],2000)
        self.assertGreater(trial['modelled_vram_floor_mib'],896)

    def test_managed_floor_applies_only_to_attested_host_and_context(self):
        require_local(self, managed_evidence)
        import json
        from managed_compact_ram import EVIDENCE
        host=json.loads(EVIDENCE.read_bytes())['host']
        policy=frontier.startup_requirements(self.prior,self.end,self.context,managed_host=host)
        self.assertEqual((policy['minimum_ram_mib'],policy['minimum_vram_mib']),(7464,14962))
        for r,v in ((7463.9,14962),(7464,14961)):
            with self.assertRaises(RuntimeError):
                frontier.startup_gate(self.sample(r,v),self.prior,self.end,self.context,managed_host=host)
        frontier.startup_gate(self.sample(7464,14962),self.prior,self.end,self.context,managed_host=host)
        for context, identity in ((170496,host),(self.context,{**host,'driver':'unmatched'})):
            self.assertAlmostEqual(frontier.startup_requirements(self.prior,self.end,context,managed_host=identity)['minimum_ram_mib'],7547.6)
        with patch('managed_compact_ram.EVIDENCE',Path('not-present.json')):
            self.assertAlmostEqual(frontier.startup_requirements(self.prior,self.end,self.context,managed_host=host)['minimum_ram_mib'],7547.6)

    def test_trial_refuses_below_candidate_or_outside_evidence_band(self):
        for observed in (self.sample(7199.9),self.sample(7350.1),self.sample(vram=14961),self.sample(age=5)):
            with self.subTest(observed=observed),self.assertRaises(RuntimeError):
                frontier.lower_ram_trial_gate(observed,self.prior,self.end,self.context)
        with self.assertRaises(ValueError):
            frontier.lower_ram_trial_gate(self.sample(),self.prior,self.end,170496)

    def test_trial_preserves_modelled_reserve_constraints(self):
        with self.assertRaises(RuntimeError):
            frontier.lower_ram_trial_gate(self.sample(),self.prior,{**self.end,'min_ram':1800},self.context)
        with self.assertRaises(RuntimeError):
            frontier.lower_ram_trial_gate(self.sample(),self.prior,{**self.end,'min_vram':600},self.context)

    def test_isolated_direct_sampler_restores_both_call_sites_on_failure(self):
        from unittest.mock import Mock
        old_a, old_b=Mock(),Mock()
        bench=SimpleNamespace(sample=old_a); console=SimpleNamespace(sample=old_b)
        native=SimpleNamespace(sample=lambda:{'ram_gib':7.25,'gpu_free_mib':15000.75},close=Mock())
        with self.assertRaisesRegex(RuntimeError,'fixture'):
            with qualification_sampler(bench,console,Path('.'),factory=lambda _:native):
                self.assertIs(bench.sample,console.sample)
                reading=bench.sample()
                self.assertEqual((reading['ram_mib'],reading['vram_mib']),(7424,15000))
                self.assertLessEqual(time.time()-reading['at'],2)
                raise RuntimeError('fixture')
        self.assertIs(bench.sample,old_a)
        self.assertIs(console.sample,old_b)
        native.close.assert_called_once()

    def test_requested_20k_does_not_count_as_measured_20k(self):
        def fit(prompt, target, expansion, *, pressure=False):
            return frontier.parts('pressure' if pressure else 'depth'), 'SEAL', target-expansion
        def count(content, **unused):
            return range(174985 if content[1]['text'] in ('pressure','depth') else 42)
        for pressure_tokens, pressure_finish, passed in ((139,'stop',False),(20000,'length',True)):
            with self.subTest(tokens=pressure_tokens), tempfile.TemporaryDirectory() as tmp:
                def infer(content, *, image, cap, **unused):
                    message=content[1]['text']; tokens=len(count(content))
                    output=pressure_tokens if message=='pressure' else 139 if message=='depth' else 2
                    finish=pressure_finish if message=='pressure' else 'stop'
                    text={'depth':'SEAL\nBLUE\n\n'+frontier.NOTICE,'pressure':'1. Example.'}.get(message,image.stem.upper())
                    return dict(prompt_ids=tokens,prompt_actual=tokens+15,completion=output,reused=0,finish=finish,text=text,
                                prefill_ms=1,decode_ms=1,prefill_tps=1,decode_tps=1,first_token_s=1,wall_s=1)
                engine=SimpleNamespace(context=self.context,prompt=SimpleNamespace(ids=count),infer=infer,
                    process=SimpleNamespace(poll=lambda:None),guard=SimpleNamespace(summary=lambda:(5,3000,2000,None)))
                with patch.object(frontier,'long_prompt',fit):
                    result=frontier.quality_suite(engine,Path(tmp),lambda *a,**kw:None,target=175000,
                        deadline=time.monotonic()+10,sampler=self.sample,pressure=True)
                self.assertTrue(result['qualified'])
                self.assertEqual(result['cap_exhaustion_tested'],passed)
