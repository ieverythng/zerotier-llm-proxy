import importlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    trial = importlib.import_module('balanced_30_trial')


def observations(rate):
    return [dict(case=name, correct=True, prompt_sha256=trial.sha(text.encode()),
                 answer_sha256=trial.sha(answer.encode()), expected_sha256=trial.sha(answer.encode()),
                 actual_input=210, fresh_input=210, template_input=210, reused_input=0,
                 actual_output=125, finish='stop', decode_tps=rate,
                 decode_ms=round(124000/rate,1)) for name,text,answer in trial.TASKS]


class BalancedThirtyTests(unittest.TestCase):
    def test_scoring_independent_transform_and_composition(self):
        _,prompt,answer=trial.TRANSFORM
        words=prompt.split('\n\n')[1].split()
        lines=answer.splitlines()
        self.assertEqual(len(lines),24)
        self.assertEqual(lines,[f'Item {i:02}: {word}.' for i,word in enumerate(sorted(words),1)])
        self.assertEqual(trial.TASKS[:2],trial.CASES)
        self.assertNotIn(answer,trial.COMPOSITION)
        got=trial.summarize(observations(31),{'actual_output':99})
        self.assertTrue(got['candidate'])
        self.assertFalse(got['composition_sustained'])
        self.assertFalse(got['promoted'])
        wrong=observations(31)
        wrong[2]['answer_sha256']='bad'
        self.assertFalse(trial.summarize(wrong,{'actual_output':120})['candidate'])
        self.assertFalse(trial.summarize(observations(30),{'actual_output':120})['candidate'])

    def test_argv_attestation_distinguishes_native_mmap_confirmation(self):
        exe=Path('fixture.exe'); pack=Path('fixture.strata')
        args=[str(exe),'--ple-io','mmap','--model',str(pack),'--ple-gguf',str(trial.PLE),
              '--max-ctx','8192','--ram-budget-mib','4608','--ring-slots','256','--parallel','1',
              '--kv','int8','--chunk','512','--usage-profile','off','--ram-reserve-mib','3277','--vram-reserve','2048']
        worker=SimpleNamespace(pack=pack,process=SimpleNamespace(args=args))
        self.assertEqual(trial.native_receipt(worker,exe,'mmap',b'')['ple_evidence'],'exact owned launch argv only')
        self.assertEqual(trial.native_receipt(worker,exe,'mmap',b'PLE table: mapped in RAM')['ple_evidence'],'native mmap diagnostic')
        for mode, log in (('stock',b''),('mmap',b'PLE table: the lock in RAM failed')):
            with self.assertRaises(ValueError):
                trial.native_receipt(worker,exe,mode,log)
        args.extend(('--ple-io','mmap'))
        with self.assertRaises(ValueError):
            trial.native_receipt(worker,exe,'mmap',b'')

    def test_only_selected_child_gets_nv_opt_in(self):
        import os
        with patch.dict(os.environ, {'strata_other':'1','STRATA_NV8211':'0','KEEP':'yes'}, clear=True):
            for arm in ('stock','mmap','upgrade','nv8211'):
                env=trial.ArmEngine.trial_environment(SimpleNamespace(arm=arm))
                self.assertEqual(env,{'KEEP':'yes'} | ({'STRATA_NV8211':'1'} if arm=='nv8211' else {}))
            self.assertEqual(os.environ['STRATA_NV8211'],'0')

    def test_upgrade_requires_exact_complete_external_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            manifest=folder/'manifest.json'
            contents={name:name.encode() for name in ('BUILD.json','strata-q4-lite.exe','runtime.dll')}
            for name,raw in contents.items():
                (folder/name).write_bytes(raw)
            pins={name:trial.sha(raw) for name,raw in contents.items()}
            raw=json.dumps(dict(version='0.1.76',sha256=pins)).encode()
            manifest.write_bytes(raw)
            paths,expected=trial.upgrade_pins(manifest,trial.sha(raw),folder)
            self.assertEqual(set(paths),set(expected))
            self.assertEqual(expected['upgrade/runtime.dll'],pins['runtime.dll'])
            with self.assertRaises(ValueError):
                trial.upgrade_pins(manifest,'0'*64,folder)
            (folder/'uncovered.dll').write_bytes(b'uncovered')
            with self.assertRaises(ValueError):
                trial.upgrade_pins(manifest,trial.sha(raw),folder)
