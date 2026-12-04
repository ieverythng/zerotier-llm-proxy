"""Synthetic viewer tests; no Watson listener, models, GPU or real credentials."""
import base64
import hashlib
import http.client
import io
import json
import re
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from local_stack import observatory

from local_stack.client import StackClient
from local_stack.observatory import BoundedStatusOpener, MAX_STATUS_BYTES, ObservatoryServer, OwnedStatus


VIEW_KEY = 'wo_' + '0decaf01' * 8


class ObservatoryTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.status.return_value = {
            'active_model': 'synthetic-model', 'context': 32768, 'busy': True,
            'last_error': 'PRIVATE_RAW_ERROR',
            'models': [{'id': 'synthetic-model', 'context': 32768,
                        'name': 'PRIVATE_NAME', 'path': 'PRIVATE_PATH'}],
            'resources': {'gpu_utilization_percent': 17.5, 'token': 'PRIVATE_TOKEN'},
            'request_flow': {
                'version': 1, 'generation': 'PRIVATE_GENERATION', 'route': 'headroom_litellm',
                'nodes': {'headroom': {'state': 'in_flight', 'source': 'inferred'}},
                'recent': [{'kind': 'inference', 'outcome': 'rejected', 'admitted': False,
                            'error_kind': 'busy', 'prompt': 'PRIVATE_PROMPT', 'id': 'req-8'}],
            },
        }
        self.server = ObservatoryServer(('127.0.0.1', 0), self.client, view_key=VIEW_KEY)
        self.port = self.server.server_port
        self.host = f'127.0.0.1:{self.port}'
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)

    def fetch(self, path='/snapshot', method='GET', headers=None):
        supplied = {'Host': self.host, 'X-Watson-View-Key': VIEW_KEY}
        supplied.update(headers or {})
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=2)
        try:
            connection.request(method, path, headers=supplied)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_authenticated_snapshot_contains_only_allowlisted_metadata(self):
        status, headers, body = self.fetch()
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertNotIn(b'PRIVATE_', body)
        self.assertNotIn(b'req-8', body)
        self.assertNotIn(VIEW_KEY.encode(), body)
        payload = json.loads(body)
        self.assertEqual(payload['models'][0]['id'], 'synthetic-model')
        self.assertEqual(payload['resources']['gpu_utilization_percent'], 17.5)
        flow = payload['request_flow']
        self.assertEqual(flow['nodes']['headroom']['source'], 'inferred')
        self.assertEqual(flow['recent'][0]['error_kind'], 'busy')
        self.assertIs(flow['recent'][0]['admitted'], False)
        self.client.status.assert_called_once_with()

    def test_denied_requests_never_touch_status(self):
        cases = [
            ('GET', '/snapshot', {'X-Watson-View-Key': ''}, 401),
            ('GET', '/snapshot', {'X-Watson-View-Key': 'wo_' + 'f' * 64}, 401),
            ('GET', '/snapshot', {'Host': f'rebound.example:{self.port}'}, 403),
            ('GET', '/snapshot', {'Host': f'localhost:{self.port}'}, 403),
            ('GET', '/snapshot', {'Origin': 'http://127.0.0.1:4141'}, 403),
            ('GET', '/snapshot', {'Origin': 'null'}, 403),
            ('GET', '/snapshot', {'Sec-Fetch-Site': 'same-site'}, 403),
            ('GET', '/snapshot', {'Sec-Fetch-Site': 'none'}, 403),
            ('GET', '/snapshot', {'Content-Length': '32'}, 403),
            ('GET', '/snapshot?anything=private', {}, 404),
            ('GET', '//', {}, 404),
            ('GET', '/control/status', {}, 404),
            ('POST', '/snapshot', {}, 405),
            ('OPTIONS', '/snapshot', {'Origin': 'https://other.invalid'}, 405),
        ]
        for method, path, headers, expected in cases:
            with self.subTest(method=method, path=path, headers=headers):
                status, response_headers, body = self.fetch(path, method, headers)
                self.assertEqual(status, expected)
                self.assertNotIn(VIEW_KEY.encode(), body)
                self.assertNotIn(b'private', body)
                self.assertNotIn('Access-Control-Allow-Origin', response_headers)
        self.client.status.assert_not_called()

    def test_page_contains_no_snapshot_and_has_hashed_script_and_style(self):
        status, headers, body = self.fetch('/', headers={'X-Watson-View-Key': '', 'Sec-Fetch-Site': 'none'})
        self.assertEqual(status, 200)
        self.assertIn(b'Watson Observatory', body)
        self.assertNotIn(VIEW_KEY.encode(), body)
        self.assertNotIn(b'synthetic-model', body)
        policy = headers['Content-Security-Policy']
        for tag in (b'script', b'style'):
            [inline] = re.findall(rb'<' + tag + rb'>(.*?)</' + tag + rb'>', body, re.S)
            digest = base64.b64encode(hashlib.sha256(inline).digest()).decode()
            self.assertIn(f"{tag.decode()}-src 'sha256-{digest}'", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertIn("connect-src 'self'", policy)
        self.assertNotIn('unsafe-inline', policy)
        self.assertEqual(headers['Cross-Origin-Resource-Policy'], 'same-origin')
        self.client.status.assert_not_called()

    def test_same_origin_tabs_share_one_status_fetch(self):
        for _ in range(3):
            status, _, _ = self.fetch(headers={'Origin': f'http://{self.host}', 'Sec-Fetch-Site': 'same-origin'})
            self.assertEqual(status, 200)
        self.client.status.assert_called_once_with()

    def test_failure_is_generic_and_throttled(self):
        self.client.status.side_effect = RuntimeError('PRIVATE_ERROR synthetic bearer AUTHENTICATED_ONLY')
        for _ in range(2):
            code, headers, body = self.fetch()
            self.assertEqual((code, json.loads(body)), (503, {'status': 'unavailable'}))
            self.assertEqual(headers['Cache-Control'], 'no-store')
        self.client.status.assert_called_once_with()

    def test_invalid_freshness_and_values_are_not_relayed(self):
        self.client.status.return_value.update({
            'context': True, 'active_model': '<script>private</script>',
            'resources_sampled_at': 'invalid PRIVATE_TIME', 'resources_stale': False,
            'resources': {'cpu_utilization_percent': float('nan'), 'gpu_utilization_percent': 150},
            'request_flow': {'version': 1, 'backend': {'observed_at': '2026-02-31T00:00:00Z',
                                                       'stale': False, 'state': 'processing'}},
        })
        code, _, body = self.fetch()
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertIsNone(payload['context'])
        self.assertIsNone(payload['active_model'])
        self.assertTrue(payload['resources_stale'])
        self.assertIsNone(payload['resources']['cpu_utilization_percent'])
        self.assertIsNone(payload['resources']['gpu_utilization_percent'])
        self.assertEqual(payload['request_flow']['backend']['state'], 'unknown')


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.out.isatty = self.err.isatty = lambda: True
        self.stdin = Mock()
        self.stdin.isatty.return_value = True
        self.enterContext(patch.multiple(observatory.sys, stdin=self.stdin, stdout=self.out, stderr=self.err))
        self.server = self.enterContext(patch.object(observatory, 'ObservatoryServer'))
        self.listener = self.server.return_value.__enter__.return_value
        self.listener.origin = 'http://127.0.0.1:4142'
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.args = ['--state-dir', str(self.state)]

    def test_interactive_launch_generates_new_console_only_key_after_bind(self):
        with patch.object(observatory, 'StackLifecycle', wraps=observatory.StackLifecycle) as lifecycle:
            keys = []
            for _ in range(2):
                self.assertEqual(observatory.main(self.args), 0)
                key = self.server.call_args.kwargs['view_key']
                self.assertRegex(key, r'^wo_[0-9a-f]{64}$')
                keys.append(key)
                self.assertEqual(self.out.getvalue().count(key), 1)
                self.assertNotIn(key, self.out.getvalue().splitlines()[-2])  # URL line
                self.assertNotIn(key, self.err.getvalue())
                self.assertEqual(lifecycle.call_args.kwargs['client'].state_dir, self.state)
                self.assertEqual(lifecycle.call_args.kwargs['state_dir'], self.state)
                self.assertIsInstance(self.server.call_args.args[1], OwnedStatus)
            self.assertNotEqual(*keys)
            self.assertEqual(self.listener.serve_forever.call_count, 2)

    def test_redirected_streams_refuse_launch_before_key_generation(self):
        with patch.object(observatory.secrets, 'token_hex') as generate:
            for stream in (self.stdin, self.out, self.err):
                with self.subTest(stream=stream), patch.object(stream, 'isatty', return_value=False):
                    with self.assertRaises(SystemExit):
                        observatory.main(self.args)
            generate.assert_not_called()
        self.assertEqual(self.out.getvalue(), '')
        self.server.assert_not_called()

    def test_failed_bind_never_displays_key(self):
        self.server.side_effect = OSError('synthetic bind failure')
        with self.assertRaises(SystemExit):
            observatory.main(self.args)
        self.assertEqual(self.out.getvalue(), '')
        self.assertNotIn(self.server.call_args.kwargs['view_key'], self.err.getvalue())

    def test_linked_worktree_requires_explicit_state_directory(self):
        (self.state / '.git').touch()
        with patch.object(observatory, '__file__', str(self.state / 'local_stack' / 'observatory.py')):
            with self.assertRaises(SystemExit):
                observatory.main([])
        self.assertIn('--state-dir', self.err.getvalue())
        self.server.assert_not_called()


class SourceTests(unittest.TestCase):
    def test_only_verified_gateway_status_reaches_projection(self):
        lifecycle = Mock()
        status = {'active_model': 'synthetic-model'}
        source = OwnedStatus(lifecycle)
        for view in ({'owned': False, 'gateway_status': status}, {'owned': True, 'state': 'unknown'}):
            lifecycle.status.return_value = view
            with self.assertRaisesRegex(ValueError, 'Status unavailable'):
                source.status()
        lifecycle.status.return_value = {'owned': True, 'gateway_status': status}
        self.assertIs(source.status(), status)

    def test_stack_client_authenticates_only_status_and_caps_before_parsing(self):
        transport = BoundedStatusOpener()
        transport.opener = MagicMock()
        source = Mock(wraps=io.BytesIO(b'{"busy":true}'))
        transport.opener.open.return_value.__enter__.return_value = source
        with tempfile.TemporaryDirectory() as state:
            Path(state, 'control.token').write_text('SYNTHETIC_CONTROL_ONLY', encoding='ascii')
            client = StackClient('http://127.0.0.1:4141', state_dir=state, opener=transport)
            self.assertEqual(client.status(), {'busy': True})
            (request,), kwargs = transport.opener.open.call_args
            self.assertEqual(request.full_url, 'http://127.0.0.1:4141/control/status')
            self.assertEqual(request.get_method(), 'GET')
            self.assertEqual(request.get_header('Authorization'), 'Bearer SYNTHETIC_CONTROL_ONLY')
            self.assertEqual(kwargs, {'timeout': 2})
            source.read.assert_called_once_with(MAX_STATUS_BYTES + 1)

    def test_bounded_transport_rejects_oversize_and_never_reads_error_body(self):
        transport = BoundedStatusOpener()
        transport.opener = MagicMock()
        request = Mock()
        transport.opener.open.return_value.__enter__.return_value = io.BytesIO(b'x' * (MAX_STATUS_BYTES + 2))
        with self.assertRaisesRegex(ValueError, 'Status unavailable'):
            transport.open(request, timeout=2)
        body = Mock()
        transport.opener.open.side_effect = urllib.error.HTTPError('http://synthetic.invalid', 302, 'forbidden', {}, body)
        with self.assertRaisesRegex(ValueError, 'Status unavailable'):
            transport.open(request, timeout=2)
        body.read.assert_not_called()


if __name__ == '__main__':
    unittest.main()
