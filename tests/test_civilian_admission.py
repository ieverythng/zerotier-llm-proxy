import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.windows.local_model_supervisor import SupervisorLock


from local_stack.civilian_admission import compact_session, require_compact_ready, require_memory, reserve_native
from local_stack.civilian_profiles import CATALOG, preview, read_json


class MemoryPolicy(unittest.TestCase):
    def test_exact_limits_and_invalid_samples(self):
        for startup, (ram,vram) in [(True,(3500,12500)),(False,(1536,896))]:
            good = {'at':10, 'ram_mib':ram,'vram_mib':vram}
            require_memory(good, startup=startup, now=11)
            for k,v in [('at',8),('at',12),('ram_mib',ram-.01),('vram_mib',vram-1),('ram_mib',float('nan')),('vram_mib',True)]:
                with self.subTest(startup=startup,key=k,value=v), self.assertRaises(RuntimeError):
                    require_memory({**good,k:v},startup=startup,now=11)

    def test_readiness_checks_the_actual_stock_protocol_and_exact_flags(self):
        info = ('INFO engine=strata-q4-lite-serve-0 arch=qwen4exp_q4_lite backend=cuda '
                'model=Qwen4-35B-A3B-Compact.strata chunk=512 images=1 spec=off loop=0')
        def check(value, ready='READY 100352'):
            require_compact_ready(value,ready,context=100352,chunk=512,vision=True)
        check(info)
        for bad in [info.replace('images=1','images=10'),info + ' images=1',info.replace('Compact','Ultra'),info.replace('cuda','cpu')]:
            with self.assertRaises(RuntimeError):check(bad)
        with self.assertRaises(RuntimeError):check(info, 'READY 8192')

    def test_alternate_stock_pack_cannot_substitute_or_escalate_settings(self):
        from local_stack.civilian_admission import require_stock_ready
        info = ('INFO engine=strata-q4-lite-serve-0 arch=qwen4exp_q4_lite backend=cuda '
                'model=Qwen4-35B-A3B-Balanced.strata chunk=512 images=0 spec=off loop=0')
        cfg = dict(tier='Balanced',context=8192,chunk=512,vision=False)
        require_stock_ready(info,'READY 8192',**cfg)
        for change in (dict(tier='Ultra'),dict(context=100352),dict(tier='../external'),dict(vision=True),dict(chunk=256)):
            with self.subTest(change=change), self.assertRaises((ValueError,RuntimeError)):
                require_stock_ready(info,'READY 8192',**{**cfg,**change})

    def test_unsupported_requested_settings_do_not_fall_back_to_engine_defaults(self):
        c=read_json(CATALOG); selected=preview(c,'qwen4','qwen4-daily'); self.assertEqual(compact_session(selected),(100352,10000,False))
        selected['requested_configuration']['decoding']['temperature']=0.5
        with self.assertRaises(ValueError):compact_session(selected)
        with self.assertRaises(ValueError):compact_session(preview(c,'testing','qwen4-daily'))


class HostExclusion(unittest.TestCase):
    def test_second_process_refused_then_permitted_after_release(self):
        probe = ('from pathlib import Path\nfrom scripts.windows.local_model_supervisor import SupervisorLock\n'
                 'import sys\ntry:\n with SupervisorLock(Path(sys.argv[1])): pass\n'
                 'except RuntimeError: sys.exit(7)')
        with tempfile.TemporaryDirectory() as state:
            command = [sys.executable, '-B', '-c', probe, state]
            with SupervisorLock(Path(state)):
                self.assertEqual(subprocess.run(command, timeout=10).returncode, 7)
            self.assertEqual(subprocess.run(command, timeout=10).returncode, 0)
