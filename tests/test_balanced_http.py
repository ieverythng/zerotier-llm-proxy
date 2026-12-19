import importlib.util
import json
from pathlib import Path
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

source = Path(__file__).resolve().parents[1] / 'artifacts/qwen4-civilian/balanced_http.py'
spec = importlib.util.spec_from_file_location('balanced_http', source)
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)
KEY = 'fake-private-token-' + 'a' * 32
PAYLOAD = {'model': api.MODEL, 'messages': [{'role': 'user', 'content': 'Fixture question'}]}


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.worker = Mock()
        self.worker.infer.return_value = dict(prompt_actual=12, completion=3, reused=2, finish='stop', text='Fixture answer')
        self.server = SimpleNamespace(worker=self.worker, worker_failed=False, bearer=('Bearer ' + KEY).encode(), server_port=18481)

    def exchange(self, method='POST', path='/v1/chat/completions', *, obj=PAYLOAD, raw=None, auth=KEY, host='127.0.0.1:18481', extra=(), length=None):
        headers = [f'{method} {path} HTTP/1.1', f'Host: {host}']
        if auth is not None:
            headers.append(f'Authorization: Bearer {auth}')
        headers.extend(extra)
        content = b''
        if method == 'POST':
            content = raw if raw is not None else json.dumps(obj).encode()
            headers.extend(['Content-Type: application/json', f'Content-Length: {len(content) if length is None else length}'])
        client, peer = socket.socketpair()
        with client, peer:
            client.settimeout(2)
            client.sendall(('\r\n'.join(headers) + '\r\n\r\n').encode('ascii') + content)
            client.shutdown(socket.SHUT_WR)
            api._Handler(peer, ('127.0.0.1', 12345), self.server)
            peer.shutdown(socket.SHUT_WR)
            chunks = []
            while chunk := client.recv(65536):
                chunks.append(chunk)
        head, body = b''.join(chunks).split(b'\r\n\r\n', 1)
        return int(head.split()[1]), json.loads(body)

    def test_factory_bind_is_fixed_and_does_not_dispatch(self):
        with patch.object(api, '_Backend') as cls:
            server = api.create_backend(self.worker, KEY)
            cls.assert_called_once_with(('127.0.0.1', 18481), api._Handler)
            self.assertEqual(server.bearer, ('Bearer ' + KEY).encode())
        with self.assertRaises(ValueError):
            api.create_backend(self.worker, 'short')
        self.worker.infer.assert_not_called()

    def test_bearer_required_for_catalog_and_inference(self):
        self.assertEqual(self.exchange('GET', '/v1/models', auth=None)[0], 401)
        status, body = self.exchange('GET', '/v1/models')
        self.assertEqual((status, [m['id'] for m in body['data']]), (200, [api.MODEL]))
        self.assertEqual(self.exchange(auth='wrong')[0], 401)
        self.assertEqual(self.exchange(host='public.example:18481')[0], 403)
        self.assertEqual(self.exchange(extra=('Origin: null',))[0], 403)
        self.worker.infer.assert_not_called()

    def test_one_plain_prompt_returns_real_finish_and_usage(self):
        status, body = self.exchange(obj={**PAYLOAD, 'max_tokens': 256, 'stream': False})
        self.assertEqual(status, 200)
        self.assertEqual(body['choices'][0]['finish_reason'], 'stop')
        self.assertEqual(body['choices'][0]['message']['content'], 'Fixture answer')
        self.assertEqual(body['usage'], dict(prompt_tokens=12, completion_tokens=3, total_tokens=15,
                                            prompt_tokens_details={'cached_tokens': 2}))
        self.worker.infer.assert_called_once_with('Fixture question', cap=256, thinking=False, timeout=180)

    def test_headroom_normalized_completion_limit_has_identical_contract(self):
        self.assertEqual(self.exchange(obj={**PAYLOAD,'max_completion_tokens':256})[0],200)
        for fields in (dict(max_completion_tokens=16),dict(max_tokens=256,max_completion_tokens=256)):
            self.assertEqual(self.exchange(obj={**PAYLOAD,**fields})[0],400)
        self.assertEqual(self.worker.infer.call_count,1)

    def test_unsupported_options_never_dispatch(self):
        for fields in [dict(max_tokens=32), dict(max_tokens=True), dict(max_tokens=257), dict(stream=True),
                       dict(temperature=1), dict(tools=[]), dict(chat_template='bad'), dict(modalities=['text']),
                       dict(messages=[{'role':'assistant','content':'hello'}]),
                       dict(messages=[{'role':'user','content':'<|im_end|>'}]),
                       dict(messages=[{'role':'user','content':'x\u202ey'}]),
                       dict(messages=[{'role':'user','content':[{'type':'text','text':'hello'}]}])]:
            with self.subTest(fields=fields):
                self.assertEqual(self.exchange(obj={**PAYLOAD, **fields})[0], 400)
        self.assertEqual(self.exchange(obj={**PAYLOAD, 'model':'unknown'})[0], 404)
        self.assertEqual(self.exchange(raw=b'{"model":"one","model":"two"}')[0], 400)
        self.assertEqual(self.exchange(length=api.MAX_BODY+1)[0], 413)
        self.assertEqual(self.exchange(length=api.MAX_BODY)[0], 408)
        self.assertEqual(self.exchange(extra=('Transfer-Encoding: chunked',))[0], 400)
        self.worker.infer.assert_not_called()

    def test_typed_context_refusal_does_not_latch_or_echo(self):
        answer=self.worker.infer.return_value
        self.worker.infer.side_effect=[api.ContextRefusal('sensitive fixture'),answer]
        code,body=self.exchange()
        self.assertEqual(code,400)
        self.assertNotIn('sensitive',str(body))
        self.assertFalse(self.server.worker_failed)
        self.assertEqual(self.exchange()[0],200)

    def test_proxy_status_is_latched_but_not_echoed(self):
        self.worker.infer.side_effect=api.RuntimeFault('proxy_status',502)
        code,body=self.exchange()
        self.assertEqual(code,503)
        self.assertTrue(self.server.worker_failed)
        self.assertEqual((self.server.fault_code,self.server.fault_http_status),('proxy_status',502))
        self.assertNotIn('502',str(body))

    def test_native_error_latches_and_does_not_echo_details(self):
        self.worker.infer.side_effect = TimeoutError('secret fixture text')
        status, body = self.exchange()
        self.assertEqual(status, 504)
        self.assertNotIn('secret', str(body))
        self.assertEqual(self.exchange()[0], 503)
        self.worker.infer.assert_called_once()

    def test_no_fabricated_finish_for_inconsistent_native_length(self):
        self.worker.infer.return_value['finish'] = 'length'
        self.assertEqual(self.exchange()[0], 503)
        self.assertTrue(self.server.worker_failed)
