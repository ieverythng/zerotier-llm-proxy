import io
import threading
import unittest
import urllib.error
from email.message import Message
from types import SimpleNamespace
from unittest.mock import Mock, patch

from local_stack import gateway, inkling_stream
from local_stack.registry import StackError
from tests.test_inkling_stream import FakeResponse, FINISH, DONE


class Runtime:
    def __init__(self):
        self.state_lock = threading.RLock()
        self.lock = threading.Lock()
        self.admission_state = 'open'
        self.operation = None
        self.supervisor_generation = 'fixture'
        self.child = SimpleNamespace(pid=99, poll=lambda: None)
        self.record = dict(model='inkling2-mini-long', pid=99, identity='fixture', ready=True)
        self.backend_port = 12345
        self.ensure_loaded = Mock()
        self.bind_override_request = Mock()
        self._backend_idle = Mock()

    def acquire(self, operation):
        with self.state_lock:
            if not self.lock.acquire(False):
                raise StackError('Busy.', 409)
            if self.admission_state != 'open':
                self.lock.release()
                raise StackError('Closed.', 503)
            self.operation = operation

    def release(self):
        self.operation = None
        self.lock.release()

    def identify(self, pid):
        return self.record['identity']

    def find_model(self, model):
        return dict(id=model, max_output_tokens=10000, input=['text'])


class InklingIntegration(unittest.TestCase):
    def setUp(self):
        self.runtime = Runtime()
        self.opener = Mock()
        self.flow = Mock()
        self.flow.begin.return_value = {'id': 'req-1'}

    def run_handler(self, *, model='inkling2-mini-long', stream=True, writer=None):
        handler = object.__new__(gateway.GatewayHandler)
        handler.path = '/v1/chat/completions'
        handler.server = SimpleNamespace(runtime=self.runtime, request_flow=self.flow, opener=self.opener,
                                         upstream='http://127.0.0.1:4142/v1', upstream_headers=dict)
        handler.headers = Message()
        handler.connection = Mock()
        handler.wfile = writer or io.BytesIO()
        handler._body = lambda: dict(model=model, stream=stream, messages=[])
        handler._validate_request = Mock()
        handler._json = Mock()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        with patch.object(gateway, 'listener_process', return_value={'pid': 99, 'identity': 'fixture'}):
            handler.do_POST()
        return handler

    def test_cold_headers_hold_admission_through_fence_then_release_before_done(self):
        go = threading.Event()
        response = FakeResponse([FINISH+DONE])
        writes = []

        def open_response(*args, **kwargs):
            if not go.wait(4):
                raise TimeoutError
            return response

        def write(frame):
            writes.append(frame)
            if frame == inkling_stream.KEEPALIVE:
                self.assertTrue(self.runtime.lock.locked())
                go.set()
            if frame == DONE:
                self.assertFalse(self.runtime.lock.locked())
                self.assertTrue(response.closed)

        self.opener.open.side_effect = open_response
        h = self.run_handler(writer=SimpleNamespace(write=write, flush=lambda: None))
        h.send_response.assert_called_once_with(200)
        self.assertEqual(writes, [inkling_stream.KEEPALIVE, FINISH, DONE])
        self.runtime._backend_idle.assert_called_once_with()
        self.opener.open.assert_called_once()

    def test_fast_upstream_error_is_http_and_seals_without_retry(self):
        self.opener.open.side_effect = urllib.error.HTTPError('http://127.0.0.1/', 409, 'SECRET', {}, None)
        h = self.run_handler()
        h._json.assert_called_once()
        self.assertEqual(h._json.call_args.args[0], 502)
        self.assertNotIn('SECRET', repr(h._json.call_args))
        h.send_response.assert_not_called()
        self.assertFalse(self.runtime.lock.locked())
        self.assertEqual(self.runtime.admission_state, 'aborted')
        h = self.run_handler()
        self.assertEqual(h._json.call_args.args[0], 503)
        self.opener.open.assert_called_once()

    def test_lost_generation_is_structured_error_without_done(self):
        self.opener.open.return_value = FakeResponse([FINISH+DONE])
        self.runtime._backend_idle.side_effect = lambda: setattr(self.runtime, 'supervisor_generation', 'changed')
        h = self.run_handler()
        self.assertEqual(h.wfile.getvalue(), FINISH+inkling_stream.STREAM_ERROR)
        self.assertEqual(self.runtime.admission_state, 'aborted')
        self.assertFalse(self.runtime.lock.locked())
        self.opener.open.assert_called_once()

    def test_busy_rejects_before_open_and_unrelated_routes_stay_on_original_path(self):
        self.runtime.acquire('inference')
        h = self.run_handler()
        self.assertEqual(h._json.call_args.args[0], 409)
        self.opener.open.assert_not_called()
        self.runtime.release()
        for model, stream in (('saluki27b', True), ('inkling2-mini-v31', True), ('inkling2-mini-long', False)):
            response = FakeResponse([b'{"choices":[]}'])
            response.headers = {'Content-Type': 'application/json'}
            self.opener.open.return_value = response
            with patch.object(inkling_stream, 'relay', side_effect=AssertionError('unexpected early relay')):
                h = self.run_handler(model=model, stream=stream)
            h.send_response.assert_called_once_with(200)
            self.assertEqual(h.wfile.getvalue(), b'{"choices":[]}')
