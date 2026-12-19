import importlib
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

OUT=Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'
with patch.object(sys,'path',[str(OUT),*sys.path]):
    kv=importlib.import_module('balanced_kv_trial')


class KVTests(unittest.TestCase):
    def test_requires_closed_success_before_touching_native_logs(self):
        for last in ('ready','refused'):
            with patch.object(kv,'calibration_folder',return_value=Path('fixture')), \
                 patch.object(kv.ctx,'bounded_read',return_value=('{'+'"stage":"'+last+'"}').encode()) as read:
                with self.assertRaises(ValueError): kv.calibration(None,None,None,None,None)
            self.assertEqual(read.call_count,1)

    def test_full_mapping_charged_at_start_without_credit_for_eviction(self):
        now=dict(at=time.time(),ram_mib=7500,vram_mib=15500)
        prior=dict(start_snapshot=now,closed_at=now['at']-3,min_ram_mib=3000,min_vram_mib=1350)
        kv.project(prior,now,8192)
        with self.assertRaises(RuntimeError): kv.project(prior,now|{'vram_mib':16500},16384)

    def test_full_and_elastic_report_and_geometry_mandatory(self):
        prior=dict(geometry='g',argv=['engine','--serve'])
        for cells,mapped in ((8192,b'0.12'),(16384,b'0.20')):
            w=Mock(); w.process.args=['engine','--serve','--kv-init-cells',str(cells)]
            raw=b'kv: '+mapped+b' of 0.20 GiB mapped under 40 pools (virtual)\n'
            with patch.object(kv,'geometry',return_value='g'):
                kv.attest(w,raw,prior,cells)
                with self.assertRaises(ValueError): kv.attest(w,raw+raw,prior,cells)
            with patch.object(kv,'geometry',return_value='other'):
                with self.assertRaises(ValueError): kv.attest(w,raw,prior,cells)

    def test_copy_requires_exact_fresh_sustained_output(self):
        r=dict(text='reply',finish='stop',reused=0,prompt_ids=190,prompt_actual=190,completion=101,decode_ms=10000,decode_tps=10)
        self.assertEqual(kv.measure(r,'reply',190)['actual_output'],101)
        for bad in ({'text':'reply '},{'completion':99},{'reused':1},{'prompt_actual':189},{'decode_tps':110}):
            with self.assertRaises(ValueError): kv.measure(r|bad,'reply',190)
