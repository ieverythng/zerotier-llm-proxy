import importlib.util
from contextlib import contextmanager
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from local_stack import civilian_background as bg
from local_stack.civilian_discovery import Contact
from local_stack.civilian_resident_control import control_endpoint, request

script = Path(__file__).resolve().parents[1] / 'artifacts/qwen4-civilian/background_owner.py'
spec = importlib.util.spec_from_file_location('civilian_background_owner_test', script)
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)


class BackgroundTests(unittest.TestCase):
    def test_exact_nonce_and_authenticated_digest(self):
        wanted = bg.Launch('a'*32, 'digest', time.monotonic() + 10)
        with tempfile.TemporaryDirectory() as d, patch.object(bg, 'resident_directory', return_value=Path(d)), \
                patch.object(bg, 'discover', return_value=Contact('b'*32, 1234, 'c'*64)) as discover, \
                patch.object(bg, 'request', return_value=('idle', 'different')) as ask:
            self.assertEqual(bg.observe_launch(wanted), {'state':'starting'})
            ask.assert_not_called()
            discover.return_value = Contact(wanted.nonce, 1234, 'c'*64)
            self.assertEqual(bg.observe_launch(wanted), {'state':'starting'})
            ask.return_value = ('idle', wanted.digest)
            self.assertEqual(bg.observe_launch(wanted), {'state':'ready','activity':'idle'})
            bg.error_path(wanted.nonce).write_text('admission', encoding='ascii')
            self.assertEqual(bg.observe_launch(wanted)['state'], 'refused')

    def test_selection_digest_is_action_bound(self):
        selection = {'profile_id':'test','preset_id':'compact'}
        with patch.object(bg, 'read_catalog'), patch.object(bg, 'preview', return_value=selection), \
                patch.object(bg, 'compact_session', return_value=(8192, 32, False)) as compact:
            with self.assertRaises(ValueError):
                bg.select('ignored', 'test', 'compact', None, bg.digest('wrong', selection))
            compact.assert_not_called()
            self.assertEqual(bg.select('ignored','test','compact',None,bg.digest('background-check',selection)), (8192,32))

    def test_deadline_prevents_native_admission(self):
        args = SimpleNamespace(catalog='fixture', profile='test', preset=None, repository=None, digest='digest')
        engine_factory = Mock()
        with patch.object(owner,'select',return_value=(8192,32)), self.assertRaises(TimeoutError):
            owner.serve(args, None, engine_factory=engine_factory, sample=Mock(), startup=0, expires=60)
        engine_factory.assert_not_called()

    def test_publication_requires_ready_guard(self):
        args = SimpleNamespace(catalog='fixture', profile='test', preset=None, repository=None, digest='digest', nonce='a'*32)
        @contextmanager
        def engine(*_):
            yield object()
        @contextmanager
        def endpoint(**kwargs):
            self.assertEqual((kwargs['launch_nonce'], kwargs['launch_digest']), (args.nonce, args.digest))
            state = SimpleNamespace(contact=object(), stop_requested=threading.Event())
            state.stop_requested.set()
            yield state
        with tempfile.TemporaryDirectory() as d, patch.object(owner,'select',return_value=(8192,32)), \
                patch.object(owner,'control_endpoint',side_effect=endpoint), patch.object(owner,'publish') as publish, \
                patch.object(owner,'resident_guard',return_value=Mock(side_effect=RuntimeError('not ready'))) as guard:
            limit=time.monotonic()+60
            with self.assertRaises(RuntimeError):
                owner.serve(args, d, engine_factory=engine, sample=Mock(), startup=limit, expires=limit)
            publish.assert_not_called()
            guard.return_value = Mock()
            owner.serve(args, d, engine_factory=engine, sample=Mock(), startup=limit, expires=limit)
            publish.assert_called_once()

    def test_control_remains_independent_during_fixed_check(self):
        entered, release = threading.Event(), threading.Event()
        results = []
        def check():
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            return {'synthetic':True}
        with control_endpoint(check=check, launch_nonce='a'*32, launch_digest='fixture') as state:
            c = state.contact
            self.assertEqual(request(c,'launch-proof'), ('idle','fixture'))
            _, old_stop = request(c)
            _, ticket = request(c,'prepare-check')
            t = threading.Thread(target=lambda:results.append(request(c,'dsh-check',ticket)))
            t.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(request(c), ('busy',None))
                with self.assertRaises(ValueError):request(c,'stop',old_stop)
                self.assertFalse(state.stop_requested.is_set())
            finally:
                release.set(); t.join(5)
            self.assertEqual(results, [('verified',{'synthetic':True})])
            _, ticket = request(c)
            self.assertEqual(request(c,'stop',ticket), ('stopping',None))


if __name__ == '__main__':
    unittest.main()
