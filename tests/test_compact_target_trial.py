import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ART = Path(__file__).resolve().parents[1] / 'artifacts/qwen4-civilian'
spec = importlib.util.spec_from_file_location('compact_target_trial', ART/'compact_target_trial.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def require_local(test):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all((ART/name).is_file() for name in runner.PINS):
        test.skipTest('Local-only: opt in and stage the original pinned Compact target evidence.')


class CompactTargetTests(unittest.TestCase):
    def test_pinned_closed_receipt_has_real_95k_reference(self):
        require_local(self)
        provenance, raw, receipt = runner.read_pins(ART)
        self.assertIn('Compact', provenance['sha256'])
        self.assertEqual(receipt['context'], 100352)
        self.assertEqual(sum(int(event[2]) for event in runner.GROWTH.findall(raw)), 56)

    def test_gate_requires_both_pools_and_no_prediction_credit(self):
        gate = Mock()
        size = runner.memory_gate(gate,dict(ram_mib=5000,vram_mib=14000))
        self.assertEqual(size,1040)
        gate.assert_called_once_with(dict(ram_mib=5000,vram_mib=14000),startup=True)
        native = dict(remaining_per_pool_mib=1450)
        self.assertEqual(runner.memory_gate(gate,dict(ram_mib=4000,vram_mib=3000),native=native),1706)
        for sample in (dict(ram_mib=3500,vram_mib=3000),dict(ram_mib=4000,vram_mib=2500)):
            with self.assertRaises(RuntimeError): runner.memory_gate(gate,sample,native=native)

    def test_geometry_rejects_bad_map_or_placement(self):
        require_local(self)
        _, old, _ = runner.read_pins(ART)
        new = old.replace(b'0.12 of 1.02',b'0.12 of 1.53')
        slabs = Mock(return_value=[(720896,10240,10240)])
        self.assertGreater(runner.native_geometry(new,old,slabs)['remaining_per_pool_mib'],1400)
        for bad in (old,new.replace(b'4095 of 4095',b'4094 of 4095'),new+b'\ncould not pin RAM'):
            with self.assertRaises(ValueError): runner.native_geometry(bad,old,slabs)

    def test_score_keeps_measured_failure_without_plain_output(self):
        data=dict(prompt_ids=150000,prompt_actual=150000,reused=0,completion=128,finish='stop',text='wrong')
        check=Mock(return_value=(9,10))
        row=runner.score_result(check,data,'expected',150000)
        self.assertFalse(row['passed_fixture'])
        self.assertNotIn('wrong',str(row))
        self.assertEqual((row['fresh_input'],row['actual_output']),(150000,128))
        self.assertTrue(runner.score_result(check,dict(data,text='expected'),'expected',150000)['passed_fixture'])

    def test_expired_pipe_deadline_never_dispatches(self):
        worker=SimpleNamespace(process=Mock(),_stress_write_failed=False)
        with self.assertRaises(TimeoutError): runner.bounded_send(worker,'GEN synthetic',0)
        self.assertTrue(worker._stress_write_failed)
        worker.process.stdin.write.assert_not_called()
