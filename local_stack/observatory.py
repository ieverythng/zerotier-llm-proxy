"""Opt-in, read-only browser view of authenticated Watson Local status."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import io
import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request

from .client import StackClient
from .lifecycle import StackLifecycle
from .request_flow import ERROR_KINDS, KINDS, OUTCOMES, STAGES
from .runtime import NoRedirect

LOOPBACK = '127.0.0.1'
VIEW_HEADER = 'X-Watson-View-Key'
VIEW_KEY = re.compile(r'wo_[0-9a-f]{64}')
MODEL_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}')
UTC = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:\+00:00|Z)')
MAX_STATUS_BYTES = 512 * 1024
MAX_NUMBER = 2 ** 53 - 1
COUNTS = ('ingress', 'accepted', 'active', 'completed', 'failed', 'rejected', 'cancelled')
RESOURCES = ('cpu_utilization_percent', 'cpu_interval_seconds', 'gpu_utilization_percent',
             'available_ram_gib', 'total_ram_gib', 'free_vram_mib', 'total_vram_mib')


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _rows(value, limit, *, tail=False):
    if not isinstance(value, list):
        return []
    return [row for row in (value[-limit:] if tail else value[:limit]) if isinstance(row, dict)]


def _enum(value, options):
    return value if isinstance(value, str) and value in options else None


def _integer(value):
    return value if type(value) is int and 0 <= value <= MAX_NUMBER else None


def _number(value, maximum=MAX_NUMBER):
    return value if type(value) in (int, float) and 0 <= value <= maximum else None


def _boolean(value):
    return value if type(value) is bool else None


def _model_id(value):
    return value if isinstance(value, str) and MODEL_ID.fullmatch(value) else None


def _timestamp(value):
    if isinstance(value, str) and UTC.fullmatch(value):
        try:
            datetime.fromisoformat(value)
            return value
        except ValueError:
            pass
    return None


def _request(row):
    return {
        'kind': _enum(row.get('kind'), KINDS),
        'model': _model_id(row.get('model')),
        'stage': _enum(row.get('stage'), STAGES),
        'last_stage': _enum(row.get('last_stage'), STAGES),
        'outcome': _enum(row.get('outcome'), OUTCOMES),
        'error_kind': _enum(row.get('error_kind'), ERROR_KINDS),
        'admitted': _boolean(row.get('admitted')),
        'streaming': _boolean(row.get('streaming')),
        'ended_at': _timestamp(row.get('ended_at')),
        'elapsed_ms': _number(row.get('elapsed_ms')),
        'duration_ms': _number(row.get('duration_ms')),
        'first_content_ms': _number(row.get('first_content_ms')),
    }


def _node(raw, pairs):
    row = _mapping(raw)
    state, source = row.get('state'), row.get('source')
    if isinstance(state, str) and isinstance(source, str) and (state, source) in pairs:
        return {'state': state, 'source': source}
    return {'state': 'unknown', 'source': 'unknown'}


def _flow(raw):
    row = _mapping(raw)
    if type(row.get('version')) is not int or row['version'] != 1:
        return None
    nodes = _mapping(row.get('nodes'))
    counters = _mapping(row.get('counters'))
    backend = _mapping(row.get('backend'))
    backend_time = _timestamp(backend.get('observed_at'))
    backend_stale = backend.get('stale') is not False or backend_time is None
    return {
        'route': _enum(row.get('route'), {'direct', 'headroom_litellm'}),
        'observed_at': _timestamp(row.get('observed_at')),
        'counters': {key: _integer(counters.get(key)) for key in COUNTS},
        'active': [_request(item) for item in _rows(row.get('active'), 64)],
        'recent': [_request(item) for item in _rows(row.get('recent'), 24, tail=True)],
        'nodes': {
            'gateway': _node(nodes.get('gateway'), {('active', 'observed'), ('idle', 'observed')}),
            **{name: _node(nodes.get(name), {('bypassed', 'configured'), ('in_flight', 'inferred')})
               for name in ('headroom', 'litellm')},
        },
        'backend': {
            'state': 'unknown' if backend_stale else _enum(backend.get('state'), {'processing', 'idle', 'unknown'}),
            'observed_at': backend_time,
            'stale': backend_stale,
            'processing': _number(backend.get('processing')),
        },
    }


def _snapshot(status):
    if not isinstance(status, dict):
        raise ValueError('Invalid status')
    resources = _mapping(status.get('resources'))
    sampled = _timestamp(status.get('resources_sampled_at'))
    return {
        'active_model': _model_id(status.get('active_model')),
        'context': _integer(status.get('context')),
        'busy': _boolean(status.get('busy')),
        'operation': _enum(status.get('operation'), {'inference', 'benchmark', 'configure', 'register', 'load', 'stop', 'stop-stack'}),
        'admission_state': _enum(status.get('admission_state'), {'open', 'stopping'}),
        'models': [
            {'id': _model_id(row['id']), 'context': _integer(row.get('context')),
             'context_verified': _boolean(row.get('context_verified'))}
            for row in _rows(status.get('models'), 128) if _model_id(row.get('id'))
        ],
        'resources': {key: _number(resources.get(key), 100 if key.endswith('_percent') else MAX_NUMBER)
                      for key in RESOURCES},
        'resources_sampled_at': sampled,
        'resources_stale': status.get('resources_stale') is not False or sampled is None,
        'request_flow': _flow(status.get('request_flow')),
    }


class BoundedStatusOpener:
    """Keep StackClient authentication while bounding bytes before JSON decoding."""

    def __init__(self):
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def open(self, request, *, timeout):
        try:
            with self.opener.open(request, timeout=timeout) as upstream:
                payload = upstream.read(MAX_STATUS_BYTES + 1)
        except urllib.error.HTTPError as error:
            # StackClient normally parses HTTP error bodies; do not read them here.
            error.close()
            raise ValueError('Status unavailable') from None
        if len(payload) > MAX_STATUS_BYTES:
            raise ValueError('Status unavailable')
        return io.BytesIO(payload)


class OwnedStatus:
    """Export only the authenticated status of the verified supervisor generation."""

    def __init__(self, lifecycle):
        self._lifecycle = lifecycle

    def status(self):
        view = self._lifecycle.status()
        status = view.get('gateway_status')
        if view.get('owned') is not True or not isinstance(status, dict):
            raise ValueError('Status unavailable')
        return status


def _page_policy(page):
    def hashes(tag):
        bodies = re.findall(rb'<' + tag + rb'>(.*?)</' + tag + rb'>', page, re.S)
        return ' '.join("'sha256-" + base64.b64encode(hashlib.sha256(body).digest()).decode('ascii') + "'"
                        for body in bodies) or "'none'"

    return ("default-src 'none'; script-src " + hashes(b'script') + '; style-src ' + hashes(b'style')
            + "; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")


class ObservatoryServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, client, *, view_key):
        if address[0] != LOOPBACK:
            raise ValueError('Observatory requires IPv4 loopback')
        if not isinstance(view_key, str) or not VIEW_KEY.fullmatch(view_key):
            raise ValueError('A dedicated observatory view key is required')
        self._view_key = view_key
        self._client = client
        self._condition = threading.Condition()
        self._slots = threading.BoundedSemaphore(8)
        self._pending = False
        self._next_refresh = 0.0
        self._cached = (503, {'status': 'unavailable'})
        # Browsers normalize CRLF before checking CSP inline hashes; serve LF bytes.
        self.page = Path(__file__).with_name('observatory_ui.html').read_text(encoding='utf-8').encode('utf-8')
        self.content_security_policy = _page_policy(self.page)
        super().__init__(address, ObservatoryHandler)
        self.authority = f'{LOOPBACK}:{self.server_port}' if self.server_port != 80 else LOOPBACK
        self.origin = 'http://' + self.authority

    def authorized(self, values):
        return (len(values) == 1 and VIEW_KEY.fullmatch(values[0]) is not None
                and hmac.compare_digest(values[0], self._view_key))

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def _refresh(self):
        try:
            result = (200, _snapshot(self._client.status()))
        except Exception:
            result = (503, {'status': 'unavailable'})
        with self._condition:
            self._cached = result
            self._next_refresh = time.monotonic() + 1.0
            self._pending = False
            self._condition.notify_all()

    def snapshot(self):
        # At most one source worker regardless of tab count. A pathological
        # upstream cannot keep a viewer handler waiting past its own deadline.
        with self._condition:
            if not self._pending and time.monotonic() >= self._next_refresh:
                self._pending = True
                threading.Thread(target=self._refresh, name='observatory-status', daemon=True).start()
            if not self._condition.wait_for(lambda: not self._pending, timeout=2.5):
                return (503, {'status': 'unavailable'})
            return self._cached


class ObservatoryHandler(BaseHTTPRequestHandler):
    server_version = 'WatsonObservatory'
    sys_version = ''
    timeout = 5

    def log_message(self, *_):
        return

    def _send(self, status, body, content_type):
        self.close_connection = True
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', self.server.content_security_policy)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Cross-Origin-Opener-Policy', 'same-origin')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Connection', 'close')
        if status == 405:
            self.send_header('Allow', 'GET')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, status, body):
        self._send(status, json.dumps(body, separators=(',', ':'), allow_nan=False).encode(),
                   'application/json; charset=utf-8')

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler may supply raw request text in parsing errors.
        self._json(code, {'status': 'request denied'})

    def do_GET(self):
        # A browser cannot forge Host; exact numeric authority prevents DNS rebinding.
        # Never trust a forwarded Host, and reject ambiguous duplicate headers.
        if (self.headers.get_all('Host') != [self.server.authority]
                or self.headers.get_all('Origin') not in (None, [self.server.origin])
                or self.headers.get_all('Transfer-Encoding') is not None
                or self.headers.get_all('Content-Length') not in (None, ['0'])):
            self.send_error(403)
            return
        raw_path = self.requestline.split()[1]
        site = self.headers.get_all('Sec-Fetch-Site')
        if site not in (None, ['same-origin'], ['none']) or raw_path == '/snapshot' and site == ['none']:
            self.send_error(403)
        elif raw_path == '/':
            self._send(200, self.server.page, 'text/html; charset=utf-8')
        elif raw_path == '/snapshot':
            if not self.server.authorized(self.headers.get_all(VIEW_HEADER, [])):
                self.send_error(401)
                return
            self._json(*self.server.snapshot())
        else:
            self.send_error(404)

    def _method_denied(self):
        self.send_error(405)

    do_HEAD = do_OPTIONS = do_POST = do_PUT = do_PATCH = do_DELETE = do_CONNECT = do_TRACE = _method_denied


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=4142, help='Viewer loopback port (default: 4142)')
    parser.add_argument('--state-dir', type=Path, help='Existing canonical supervisor state directory')
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or args.port == 4141:
        parser.error('Choose a viewer port in 1–65535 other than 4141.')
    if not all(stream is not None and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        parser.error('Launch in a private interactive terminal without redirection to receive the view key.')
    if args.state_dir is None and (Path(__file__).resolve().parents[1] / '.git').is_file():
        parser.error('From a linked worktree, pass --state-dir pointing to the existing supervisor’s .runtime/local-stack directory.')
    view_key = 'wo_' + secrets.token_hex(32)
    client = StackClient(state_dir=args.state_dir, opener=BoundedStatusOpener())
    source = OwnedStatus(StackLifecycle(client=client, state_dir=client.state_dir))
    try:
        with ObservatoryServer((LOOPBACK, args.port), source, view_key=view_key) as server:
            print(f'Watson Observatory: {server.origin}/ (Ctrl+C to close viewer only)')
            print('Paste this view key in that page. It expires when this viewer stops:', view_key, flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except OSError:
        parser.error('Could not start the local observatory listener.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
