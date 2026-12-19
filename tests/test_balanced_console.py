import importlib
import io
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

OUT = Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'
with patch.object(sys, 'path', [str(OUT), *sys.path]):
    console = importlib.import_module('balanced_console')


def worker():
    w = MagicMock()
    w.info = ('INFO engine=strata-q4-lite-serve-0 arch=qwen4exp_q4_lite backend=cuda '
              'model=Qwen4-35B-A3B-Balanced.strata chunk=512 images=0 spec=off loop=0 vram_experts=4840')
    w.ready = 'READY 8192 stop'
    w.process.poll.return_value = w.guard.reason = None
    w.infer.return_value = {'text':'ok'}
    return w


class BalancedConsoleTests(unittest.TestCase):
    def test_requires_exact_budget_ring_gpu_disk_clean_log_and_ready(self):
        source = {'effective_ssd_experts':3092, 'vram_experts':4840}
        good = ('q4lite tier: 3092 experts (30.2 %) stay in the model file (RAM budget 4608 MiB): '
                'read through a pinned ring of 256 slots when a layer selects them\n')
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            log = folder/'engine-8192-512-0.stderr.log'
            w = worker()
            log.write_text(good)
            console.check_ready(w, folder, source)
            for bad in (good+'RAM tier shrinks', good.replace('4608','4352'), good.replace('256','384'),
                        good.replace('3092','3093'),good+good):
                log.write_text(bad)
                with self.assertRaises(ValueError): console.check_ready(w, folder, source)
            log.write_text(good)
            w.info = w.info.replace('4840','4841')
            with self.assertRaises(ValueError): console.check_ready(w, folder, source)
            w.ready = 'READY 4000'
            with self.assertRaises(RuntimeError): console.check_ready(w, folder, source)

    def test_check_reports_needed_ram_without_starting_or_hashing(self):
        source = {'start_snapshot':{'ram_mib':8200,'vram_mib':15200}, 'min_ram_mib':2400,'min_vram_mib':1800}
        with patch.multiple(console, StackLifecycle=Mock(), require_stopped=Mock(), load_source=Mock(return_value=(source,{},{})),
                sample=Mock(return_value={'ram_mib':2000,'vram_mib':14200}), project_start=Mock(side_effect=RuntimeError('refused')),
                Engine=Mock(side_effect=AssertionError), ArtifactSnapshot=Mock(side_effect=AssertionError)), patch('builtins.print') as report:
            with self.assertRaises(RuntimeError): console.show_headroom()
            self.assertIn('7,592 / 14,424', report.call_args.args[0])

    def test_only_text_and_trailing_quit(self):
        w = worker()
        console.chat(w, time.monotonic()+3, io.StringIO('public question\n/quit\nignored\n').readline, Mock())
        w.infer.assert_called_once_with('public question', cap=256, timeout=180)

    def test_disconnect_and_idle_expiration(self):
        w = worker()
        console.chat(w, time.monotonic()+3, io.StringIO('').readline, Mock())
        w.infer.assert_not_called()
        gate = threading.Event()
        try:
            with self.assertRaises(TimeoutError):
                console.terminal_io(gate.wait,w,time.monotonic()+.03)
        finally: gate.set()
        with self.assertRaises(BrokenPipeError):
            console.chat(w, time.monotonic()+3, Mock(), Mock(side_effect=BrokenPipeError))

    def test_busy_shared_stack_refused_without_loading_or_stopping(self):
        life, engine = Mock(), Mock()
        life.status.return_value = {'state':'running'}
        with patch.object(console,'BASE',Path(sys.executable).resolve()), patch('importlib.metadata.version',side_effect=['0.22.1','3.1.6']), patch.multiple(
                console, StackLifecycle=Mock(return_value=life), Engine=engine):
            with self.assertRaises(RuntimeError): console.launch()
        engine.assert_not_called()
        self.assertEqual([call[0] for call in life.method_calls], ['status'])

    def test_reserved_projection_and_ready_gate_unwind_before_chat(self):
        w, engine = worker(), MagicMock()
        snap = Mock(paths={})
        observed, fresh = object(), object()
        source, verify, project, chat = {}, Mock(), Mock(), Mock()
        def construct(folder, prompt, context, chunk, vision, **kw):
            self.assertEqual((context,chunk,vision,kw['tier'],kw['stress_budget_mib'],kw['notice_ring_slots']),
                             (8192,512,False,'Balanced',4608,256))
            def enter():
                kw['notice_preflight'](observed)
                return w
            engine.__enter__.side_effect = enter
            return engine
        life = Mock()
        with patch.object(console,'BASE',Path(sys.executable).resolve()), patch('importlib.metadata.version',side_effect=['0.22.1','3.1.6']), patch.multiple(
                console, StackLifecycle=Mock(return_value=life), require_stopped=Mock(), load_source=Mock(return_value=(source,{},{})),
                project_start=project, sample=Mock(return_value=fresh), ArtifactSnapshot=Mock(return_value=snap), paths=Mock(return_value={}),
                host_facts=Mock(return_value='host'), verify_pins=verify, Prompt=Mock(), Engine=construct,
                check_ready=Mock(side_effect=ValueError), chat=chat):
            with self.assertRaises(ValueError): console.launch()
        project.assert_any_call(source,observed)
        verify.assert_called_once_with({},snap.hashes.return_value,'host','Balanced')
        engine.__exit__.assert_called_once()
        chat.assert_not_called()
