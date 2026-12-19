import importlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    trial = importlib.import_module('balanced_chunk_trial')


def rows(rate):
    result=[]
    for name,prompt,answer in trial.TASKS:
        count=1500 if name=='long-prefix' else 180
        output=6 if name=='long-prefix' else 120
        digest=trial.sha(answer.encode())
        result.append(dict(case=name,prompt_sha256=trial.sha(prompt.encode()),answer_sha256=digest,expected_sha256=digest,
                           correct=True,finish='stop',reused_input=0,actual_input=count,fresh_input=count,template_input=count,
                           actual_output=output,decode_tps=rate,prefill_tps=400,decode_ms=round(1000*(output-1)/rate,1)))
    return result


class ChunkTrialTests(unittest.TestCase):
    def test_exact_prefill_score_and_sustained_decode_stay_distinct(self):
        cohort=[dict(cases=rows(rate)) for rate in (18,21,19)]
        report=trial.compare(cohort)
        self.assertFalse(report['promoted'])
        self.assertTrue(report['comparisons'][2]['faster_than_both_controls'])
        prefix=report['comparisons'][-1]
        self.assertTrue(prefix['matched_exact_fresh'])
        self.assertFalse(prefix['faster_than_both_controls'])
        self.assertEqual(prefix['template_input'],[1500]*3)
        cohort[1]['cases'][-1]['reused_input']=1
        self.assertFalse(trial.compare(cohort)['comparisons'][-1]['matched_exact_fresh'])

    def test_workspace_placement_can_change_but_geometry_and_budget_cannot(self):
        def log(gpu,disk,chunks):
            return (f'q4lite tier: slab size classes (bytes: on the card / all): 512: {gpu} / 10240;\n'
                    f'q4lite tier: {disk} experts (30.0 %) stay in the model file (RAM budget 2816 MiB): '
                    f'read through a pinned ring of 256 slots when a layer selects them\n'
                    f'tier: {chunks} of 9320 chunks of experts on the card (40.0 % of the experts), '
                    '0 chunks given to the KV, 0 taken back; SSD tier: 0 layer calls, 0 ring hits\n').encode()
        original=[(512,4800,10240)]
        self.assertEqual(trial.placement(log(4800,3000,4900),'INFO vram_experts=4800',2816,original)['card_chunks'],4900)
        self.assertEqual(trial.placement(log(4900,2950,5010),'INFO vram_experts=4900',2816,original)['vram_experts'],4900)
        for raw,budget in ((log(4900,2950,5010)+b'could not pin RAM',2816),(log(4900,2950,5010),3072)):
            with self.assertRaises(ValueError):
                trial.placement(raw,'INFO vram_experts=4900',budget,original)

    def test_prefix_minimum_checked_before_constructing_native_engine(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(trial,'WorkspaceEngine') as engine:
            with self.assertRaises(ValueError):
                trial.run_cohort(Path(tmp),{'budget_mib':2816},[],alternate=128,budget=2816,
                                 prompt=SimpleNamespace(ids=Mock(return_value=[0]*1023)),life=None,files=None,host=None)
            engine.assert_not_called()
