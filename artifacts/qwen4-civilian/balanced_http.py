"""Loopback-only OpenAI subset for one already-owned stock Balanced worker.

Caller owns the worker, its deadline, and server shutdown. Do not share the
worker with another caller. This module never starts or stops a model.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import secrets
import socket
import threading
import time
import unicodedata

MODEL = 'qwen4-balanced-stock'
CAP = 256
MAX_BODY = 32768
MAX_TEXT = 8192
READ_SECONDS = 5
WRITE_SECONDS = 5
INFER_SECONDS = 180
_TOKEN = re.compile(r'[A-Za-z0-9._~+/-]{32,128}={0,2}', re.ASCII)


class InvalidRequest(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class ContextRefusal(ValueError):
    """The request was rejected before native dispatch."""


FAULT_CODES = frozenset({
    'native_guard', 'native_exited', 'native_timeout', 'native_request', 'native_completion',
    'proxy_ownership', 'proxy_timeout', 'proxy_transport', 'proxy_status', 'proxy_envelope',
    'proxy_traversal', 'proxy_token_accounting', 'backend_server', 'frontend_server',
})


class RuntimeFault(RuntimeError):
    def __init__(self, code, http_status=None):
        self.code = code if code in FAULT_CODES else 'native_request'
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        super().__init__(self.code)


def _pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate key')
    return result


def _constant(_):
    raise ValueError('non-JSON constant')


def _parse(raw):
    try:
        body = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, RecursionError):
        raise InvalidRequest(400, 'Expected valid UTF-8 JSON with unique keys.') from None
    if not isinstance(body, dict) or set(body) - {'model', 'messages', 'stream', 'max_tokens', 'max_completion_tokens', 'temperature'}:
        raise InvalidRequest(400, 'Unsupported request options; use the fixed single-user text contract.')
    if body.get('model') != MODEL:
        raise InvalidRequest(404, 'Unknown model. Select qwen4-balanced-stock.')
    if body.get('stream', False) is not False:
        raise InvalidRequest(400, 'Streaming is not supported.')
    if 'max_tokens' in body and 'max_completion_tokens' in body:
        raise InvalidRequest(400, 'Specify only one output ceiling.')
    cap = body.get('max_tokens', body.get('max_completion_tokens', CAP))
    if type(cap) is not int or not 1 <= cap <= CAP:
        raise InvalidRequest(400, 'max_tokens must be an integer from 1 to 256.')
    if cap != CAP:
        raise InvalidRequest(400, 'This backend supports only max_tokens=256; smaller limits are not implemented.')
    temperature = body.get('temperature', 0)
    if type(temperature) not in (int, float) or temperature != 0:
        raise InvalidRequest(400, 'Only temperature=0 is supported.')
    messages = body.get('messages')
    if (not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict)
            or set(messages[0]) != {'role', 'content'} or messages[0]['role'] != 'user'):
        raise InvalidRequest(400, 'Exactly one user message is required; no system, assistant, or tool turns.')
    text = messages[0]['content']
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise InvalidRequest(400, 'Expected nonempty plain text of at most 8192 characters.')
    if ('<|' in text or any(char not in '\n\t' and unicodedata.category(char) in {'Cc', 'Cf', 'Cs'} for char in text)):
        raise InvalidRequest(400, 'Reserved or control text is not supported.')
    return text


def _completion(result):
    prompt, output, cached = (result.get(k) for k in ('prompt_actual', 'completion', 'reused'))
    finish, text = result.get('finish'), result.get('text')
    if (any(type(n) is not int for n in (prompt, output, cached))
            or not 0 <= cached <= prompt <= 8192 or prompt == 0 or not 0 <= output <= CAP
            or finish not in ('stop', 'length') or (finish == 'length' and output != CAP)
            or not isinstance(text, str) or len(text) > MAX_BODY):
        raise RuntimeFault('native_completion')
    return {
        'id': 'chatcmpl-' + secrets.token_hex(16), 'object': 'chat.completion', 'created': int(time.time()),
        'model': MODEL, 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': text},
                                    'finish_reason': finish}],
        'usage': {'prompt_tokens': prompt, 'completion_tokens': output, 'total_tokens': prompt + output,
                  'prompt_tokens_details': {'cached_tokens': cached}},
    }


class _Backend(HTTPServer):
    allow_reuse_address = False
    request_queue_size = 1
    worker_failed = False

    def handle_error(self, request, client_address):
        # Default handler logs tracebacks; never print request/worker-derived data.
        pass

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    timeout = READ_SECONDS
    server_version = 'WatsonBalanced'
    sys_version = ''

    def log_message(self, *_):
        pass

    def handle(self):
        # Absolute budget across request-line parsing, headers and body. A socket
        # inactivity timeout alone can be extended by a trickle of bytes.
        def interrupt_read():
            try:
                self.connection.shutdown(socket.SHUT_RD)
            except OSError:
                pass
        self._read_deadline = time.monotonic() + READ_SECONDS
        self._read_timer = threading.Timer(READ_SECONDS, interrupt_read)
        self._read_timer.daemon = True
        self._read_timer.start()
        try:
            super().handle()
        finally:
            self._read_timer.cancel()

    def send_error(self, code, message=None, explain=None):
        self._reply(code, error='Unsupported or malformed HTTP request.')

    def _reply(self, status, payload=None, *, error=None):
        self.close_connection = True
        self.connection.settimeout(WRITE_SECONDS)
        if error is not None:
            kind = 'authentication_error' if status == 401 else 'server_error' if status >= 500 else 'invalid_request_error'
            payload = {'error': {'message': error, 'type': kind}}
        body = json.dumps(payload, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode('ascii')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        if status == 401:
            self.send_header('WWW-Authenticate', 'Bearer')
        self.end_headers()
        self.wfile.write(body)

    def _check(self, route):
        port = self.server.server_port
        hosts = self.headers.get_all('Host') or []
        if (len(hosts) != 1 or hosts[0].lower() not in {f'127.0.0.1:{port}', f'localhost:{port}'}
                or 'Origin' in self.headers):
            raise InvalidRequest(403, 'Only the fixed local tunnel destination is accepted.')
        auth = self.headers.get_all('Authorization') or []
        if len(auth) != 1 or not secrets.compare_digest(auth[0].encode('latin-1'), self.server.bearer):
            raise InvalidRequest(401, 'Valid local bearer authorization required.')
        if self.path != route:
            raise InvalidRequest(404, 'Unknown route.')
        if 'Transfer-Encoding' in self.headers or 'Content-Encoding' in self.headers or 'Expect' in self.headers:
            raise InvalidRequest(400, 'Transfer encoding, compressed requests, and Expect are not supported.')

    def do_GET(self):
        try:
            self._check('/v1/models')
            if self.headers.get_all('Content-Length') not in (None, ['0']):
                raise InvalidRequest(400, 'GET does not accept a request body.')
        except InvalidRequest as exc:
            return self._reply(exc.status, error=str(exc))
        return self._reply(200, {'object': 'list', 'data': [
            {'id': MODEL, 'object': 'model', 'created': 0, 'owned_by': 'watson-local'},
        ]})

    def do_POST(self):
        try:
            self._check('/v1/chat/completions')
            lengths = self.headers.get_all('Content-Length') or []
            if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,10}', lengths[0]):
                raise InvalidRequest(411, 'One valid Content-Length header is required.')
            length = int(lengths[0])
            if not 0 < length <= MAX_BODY:
                raise InvalidRequest(413, 'Request body length is outside the supported bound.')
            if len(self.headers.get_all('Content-Type') or []) != 1 or self.headers.get_content_type() != 'application/json':
                raise InvalidRequest(415, 'Content-Type must be application/json.')
            raw = self.rfile.read(length)
            if len(raw) != length or time.monotonic() >= self._read_deadline:
                raise InvalidRequest(408, 'Request body did not arrive within its deadline.')
            prompt = _parse(raw)
        except InvalidRequest as exc:
            return self._reply(exc.status, error=str(exc))
        except TimeoutError:
            return self._reply(408, error='Request body did not arrive within its deadline.')
        finally:
            self._read_timer.cancel()
        if time.monotonic() >= self._read_deadline:
            return self._reply(408, error='Request was not admitted before its deadline.')
        if self.server.worker_failed:
            return self._reply(503, error='Native owner is no longer verified. No automatic retry or fallback.')
        try:
            result = self.server.worker.infer(prompt, cap=CAP, thinking=False, timeout=INFER_SECONDS)
            response = _completion(result)
        except Exception as exc:
            # This exact Engine check occurs before GEN; a client input error
            # cannot invalidate the native stream. Never echo exception text.
            if isinstance(exc, ContextRefusal) or (type(exc) is ValueError and exc.args == ('prompt and output budget exceed verified context',)):
                return self._reply(400, error='Prompt plus output budget exceeds the verified context.')
            fault = exc if isinstance(exc, RuntimeFault) else RuntimeFault('native_timeout' if isinstance(exc, TimeoutError) else 'native_request')
            self.server.fault_code, self.server.fault_http_status = fault.code, fault.http_status
            self.server.worker_failed = True
            return self._reply(504 if fault.code in ('native_timeout', 'proxy_timeout') else 503,
                               error='Native request failed. Owner disabled; no retry or fallback.')
        return self._reply(200, response)


def create_backend(worker, bearer, port=18481):
    """Return a bound, unstarted serial HTTPServer; caller owns its lifetime.

    `worker.infer` must honor the native deadline. `bearer` is a private
    caller-supplied token (32+ ASCII token characters), never persisted or logged.
    Tunnel callers must use the backend's port in their local Host header.
    """
    if not isinstance(bearer, str) or not _TOKEN.fullmatch(bearer):
        raise ValueError('A valid private bearer token is required.')
    if not callable(getattr(worker, 'infer', None)):
        raise TypeError('Expected an already-owned Balanced worker.')
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('Invalid local port.')
    server = _Backend(('127.0.0.1', port), _Handler)
    server.worker = worker
    server.bearer = ('Bearer ' + bearer).encode('ascii')
    return server
