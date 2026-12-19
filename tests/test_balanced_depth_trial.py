import hashlib
import importlib.util
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

path = Path(__file__).resolve().parents[1] / 'artifacts/qwen4-civilian/balanced_depth_trial.py'
spec = importlib.util.spec_from_file_location('balanced_depth_trial', path)
depth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(depth)


class DepthTests(unittest.TestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(RAM=2048, VRAM=1280, require_memory=Mock(),
                                   project_start=Mock(return_value=dict(projected_ram_mib=3550, projected_vram_mib=2500)),
                                   sha=lambda data: hashlib.sha256(data).hexdigest())
        self.worker = SimpleNamespace(info='unused', ready='READY 100352', process=SimpleNamespace(
            args=['engine','--max-ctx','100352','--vram-budget','8.0','--ram-budget-mib','2048']))
        self.prior = dict(geometry=([(1048576,4833,10240)],(4985,9320),4685,4833),
                          argv=['engine','--max-ctx','16384','--ram-budget-mib','2048'])
        self.kv = SimpleNamespace(geometry=Mock(return_value=([(1048576,3777,10240)],(4096,9320),5500,3777)),
                                  KV=re.compile(rb'kv: ([\d.]+) of ([\d.]+) GiB'))

    def test_prestart_debits_host_and_can_defer_only_expansion(self):
        self.assertFalse(depth.prestart(self.ctx,self.prior,{},100352)['projected_full_kv'])
        self.assertTrue(depth.prestart(self.ctx,self.prior,{},16384)['projected_full_kv'])
        self.ctx.project_start.return_value['projected_ram_mib'] = 2303
        with self.assertRaises(RuntimeError): depth.prestart(self.ctx,self.prior,{},100352)

    def test_ready_reserves_rounded_full_remaining_kv_in_both_pools(self):
        result = depth.placement(self.kv,self.worker,b'kv: 0.12 of 1.03 GiB',100352,self.prior)
        charge = result['remaining_kv_per_pool_mib'] + 256
        self.assertEqual(charge,1199)
        sample = dict(ram_mib=2048+charge,vram_mib=1280+charge)
        self.assertEqual(depth.ready_budget(self.ctx,sample,result),charge)
        for field in sample:
            with self.assertRaises(RuntimeError): depth.ready_budget(self.ctx,sample|{field:sample[field]-1},result)

    def test_bad_geometry_or_untrusted_argv_refuses(self):
        for log in (b'kv: 0.12 of 0.25 GiB', b'kv: 0.20 of 1.03 GiB', b'kv: 0.12 of 5.01 GiB'):
            with self.assertRaises(ValueError): depth.placement(self.kv,self.worker,log,100352,self.prior)
        self.worker.process.args[4]='9.0'
        with self.assertRaises(ValueError): depth.placement(self.kv,self.worker,b'kv: 0.12 of 1.03 GiB',100352,self.prior)
        self.worker.process.args[4]='8.0'
        for slab, chunks, claimed in ((3777,4097,3777),(3776,4096,3777)):
            self.kv.geometry.return_value=([(1048576,slab,10240)],(chunks,9320),5500,claimed)
            with self.assertRaises(ValueError): depth.placement(self.kv,self.worker,b'kv: 0.12 of 1.03 GiB',100352,self.prior)

    def test_near_limit_fixture_contract_uses_depth_labels(self):
        prompt=SimpleNamespace(ids=Mock(return_value=range(100000)))
        fixture=('text','answer',100000,{'A':10000,'B':50000,'C':90000})
        self.assertEqual(depth.fixture_bounds(prompt,fixture,100352),fixture)
        with self.assertRaises(ValueError): depth.fixture_bounds(prompt,(*fixture[:3],{'A':0,'B':50000,'C':90000}),100352)

    def test_wrong_output_is_measured_but_not_qualified_or_logged_plain(self):
        result=dict(prompt_ids=100000,prompt_actual=100000,completion=125,reused=0,decode_ms=6200,decode_tps=20,
                    finish='stop',text='wrong')
        rate=lambda r: (19.9,20.1)
        row=depth.observation(self.ctx,rate,result,'expected',100000)
        self.assertEqual((row['fresh_input'],row['actual_output'],row['decode_tps']),(100000,125,20))
        self.assertFalse(row['passed_fixture'])
        self.assertNotIn('wrong',str(row))
        self.assertTrue(depth.observation(self.ctx,rate,result|{'text':'expected'},'expected',100000)['passed_fixture'])
        self.assertFalse(depth.observation(self.ctx,rate,result|{'text':'expected','completion':100},'expected',100000)['passed_fixture'])
