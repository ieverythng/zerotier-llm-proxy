import os
"""Exercise the runner's failure boundary with the real retained pin-failure diagnostic."""
import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'


def require_local(test, *paths):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all(p.is_file() for p in paths):
        test.skipTest('Local-only: opt in with WATSON_TEST_LOCAL_EVIDENCE=1 and stage the original private inputs.')


class NvmePair(unittest.TestCase):
    def run_pair(self, directory, *, guard_fault=None, still_alive=False, diag=None):
        bench=ModuleType('bench')
        for k in ('DATA','OUT','HOST','ENGINE','PLE'):setattr(bench,k,directory)
        status=dict(state='stopped',running=False,owned=False,busy=False,occupied_ports=[])
        bench.StackLifecycle=Mock(return_value=SimpleNamespace(status=lambda:status));bench.sample=Mock();bench.Prompt=Mock()
        bench.Engine=Mock()
        spec=importlib.util.spec_from_file_location('fixture_tier_launcher',ROOT/'compare_stock_tiers.py')
        mod=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{'bench':bench}):spec.loader.exec_module(mod)
        if diag is None:
            require_local(self, ROOT/'tier-run-20261206-043802Z/Balanced/engine-8192-512-0.stderr.log')
        trace=(ROOT/'tier-run-20261206-043802Z/Balanced/engine-8192-512-0.stderr.log').read_bytes() if diag is None else diag
        self.attempts=[]
        class Refusal:
            def __init__(_,folder,prompt,context,chunk,vision,*,tier,nvme_trial):
                self.assertEqual((context,chunk,vision,nvme_trial),(8192,512,False,True))
                self.attempts.append(tier)
                (folder/'engine-8192-512-0.stderr.log').write_bytes(trace)
                _.guard=SimpleNamespace(summary=lambda:(4,5100,2800,guard_fault));_.process=SimpleNamespace(poll=lambda:None if still_alive else 1)
            def __enter__(_):raise RuntimeError('native engine stopped: EOF')
            def __exit__(_, *args):pass
        with patch.object(mod,'Engine',Refusal),patch.object(mod,'ArtifactSnapshot') as snapshot,patch.object(mod,'require_memory'),patch.object(mod,'host_facts',return_value={}),patch.object(sys,'argv',['runner','--confirmed-nvme-pair']),contextlib.redirect_stdout(io.StringIO()):
            snapshot.return_value.hashes.return_value=mod.PINS
            mod.main()

    def test_explicit_pair_attempts_both_when_only_pin_allocation_failed(self):
        with tempfile.TemporaryDirectory() as d:self.run_pair(Path(d))
        self.assertEqual(self.attempts,['Balanced','Ultra'])

    def test_guard_fault_live_process_or_unexplained_exit_never_skipped(self):
        for opts in ({'guard_fault':'low physical RAM'},{'still_alive':True},{'diag':b'unknown fault'}):
            with self.subTest(opts=opts):
                with tempfile.TemporaryDirectory() as d,self.assertRaises(RuntimeError):
                    self.run_pair(Path(d),**opts)
                self.assertEqual(self.attempts,['Balanced'])
