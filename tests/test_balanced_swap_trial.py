import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    trial = importlib.import_module('balanced_swap_trial')


def fixture(rate):
    rows = []
    for name,prompt,answer in trial.ids():
        output = 120 if name != 'arithmetic' else 2
        rows.append(dict(case=name,prompt_sha256=prompt,expected_sha256=answer,answer_sha256=answer,
                         correct=True,finish='stop',reused_input=0,fresh_input=200,actual_input=200,
                         template_input=200,actual_output=output,decode_tps=rate,
                         decode_ms=round(1000*(output-1)/rate,1)))
    return rows


class StaticSwapTests(unittest.TestCase):
    def test_native_tracking_proof_and_static_absence(self):
        report = b'usage tracking: 6 rounds, 384 swaps, 83.9 % of the routed experts were on the card\n'
        self.assertEqual(trial.tracker(report,64)['swaps'],384)
        self.assertIsNone(trial.tracker(b'',0)['swaps'])
        for data,mode in ((report,0),(b'',64),(report.replace(b'384',b'385'),64),
                          (report.replace(b'384',b'0'),64)):
            with self.assertRaises(ValueError):
                trial.tracker(data,mode)

    def test_fixed_three_way_match_no_promotion(self):
        results = dict(zip((key for key,_ in trial.ORDER),(fixture(18),fixture(21),fixture(19))))
        report = trial.compare(results)
        self.assertTrue(report['candidate'])
        self.assertFalse(report['promoted'])
        self.assertTrue(report['comparisons'][2]['matched'])
        self.assertFalse(report['comparisons'][2]['static_target_verified'])
        results['normal-post'][1]['fresh_input'] = 199
        self.assertFalse(trial.compare(results)['candidate'])

    def test_requires_both_controls_and_exact_arithmetic(self):
        results = dict(zip((key for key,_ in trial.ORDER),(fixture(18),fixture(21),fixture(22))))
        self.assertFalse(trial.compare(results)['candidate'])
        results['normal-post'] = fixture(19)
        results['static'][2]['correct'] = False
        self.assertFalse(trial.compare(results)['candidate'])
        with self.assertRaises(ValueError):
            trial.compare(dict(list(results.items())[:2]))

    def test_arithmetic_expected_does_not_depend_on_model(self):
        self.assertEqual(trial.TASKS[-1][2],str(17*19-76))
        self.assertEqual(trial.TASKS[:2],trial.CASES)
        self.assertEqual(trial.StaticEngine.usage_swaps_arg(None),0)
