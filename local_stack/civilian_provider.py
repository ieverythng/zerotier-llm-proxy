"""One fixed, read-only DSH transport check. No agent loop, shared route or persisted key."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import threading

from .civilian_admission import require_memory, require_compact_ready
from .civilian_measure import EXPECTED, QUESTION

MODEL = 'qwen4-compact-probe'
CAP = 32


def accepts(body):
    if not isinstance(body, dict):
        return False
    body = body.copy()
    cap = body.pop('max_tokens', None) if 'max_tokens' in body else body.pop('max_completion_tokens', None)
    opts = body.pop('stream_options', {})
    store = body.pop('store', False)
    temp = body.pop('temperature', None)
    content = [{'type': 'text', 'text': QUESTION}]
    return (type(cap) is int and cap == CAP and body.pop('stream', None) is True and
            type(temp) in (float, int) and temp == 0 and store is False and
            (opts == {} or isinstance(opts, dict) and list(opts) == ['include_usage'] and opts['include_usage'] is True) and
            any(body == {'model': MODEL, 'messages': [{'role': 'user', 'content': msg}]} for msg in (QUESTION, content)))


def frames(result):
    n, m, reused = (result[k] for k in ('prompt_actual', 'completion', 'reused'))
    if (any(type(v) is not int for v in (n, m, reused)) or not 0 <= reused <= n or n <= 0 or
            not 0 <= m <= CAP or result['finish'] not in ('stop', 'length') or not isinstance(result['text'], str)):
        raise ValueError('Invalid native completion.')
    base = dict(id='chatcmpl-civilian-probe', model=MODEL, object='chat.completion.chunk')
    choice = dict(index=0, delta={'role':'assistant','content':result['text']}, finish_reason=None)
    usage = dict(prompt_tokens=n, completion_tokens=m, total_tokens=n+m, prompt_tokens_details={'cached_tokens':reused})
    chunks = [dict(base, choices=[choice]), dict(base, choices=[dict(index=0, delta={}, finish_reason=result['finish'])]),
              dict(base, choices=[], usage=usage)]
    return (''.join('data: '+json.dumps(c)+'\n\n' for c in chunks)+'data: [DONE]\n\n').encode('ascii')


class PrivateLoopbackHandler(BaseHTTPRequestHandler):
    timeout = 2

    def handle(self):
        # An idle timeout alone can be extended forever by trickling one header byte.
        def close_reader():
            try:
                self.connection.shutdown(socket.SHUT_RD)
            except OSError:
                pass
        deadline = threading.Timer(3, close_reader)
        deadline.start()
        try:
            super().handle()
        finally:
            deadline.cancel()

    def log_message(self, *_):
        pass

    def reply(self, status, data=b'', kind='application/json'):
        self.send_response(status); self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)


class ProbeHandler(PrivateLoopbackHandler):
    def do_POST(self):
        s = self.server
        if self.headers.get_all('Host') != [f'127.0.0.1:{s.server_port}'] or 'Origin' in self.headers:
            return self.reply(403)
        keys = self.headers.get_all('Authorization') or []
        if len(keys) != 1 or not secrets.compare_digest(keys[0].encode('latin1'), ('Bearer '+s.key).encode()):
            return self.reply(401)
        if self.path != '/v1/chat/completions':
            return self.reply(404)
        lengths = self.headers.get_all('Content-Length') or []
        if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or len(lengths[0]) > 4 or
                not 0 < int(lengths[0]) <= 4096 or 'Transfer-Encoding' in self.headers or
                self.headers.get_content_type() != 'application/json'):
            return self.reply(400)
        try:
            valid = accepts(json.loads(self.rfile.read(int(lengths[0]))))
        except (ValueError, RecursionError):
            valid = False
        if not valid:
            return self.reply(400)
        if s.attempted:
            return self.reply(409)
        s.attempted = True  # HTTPServer is deliberately serial; no concurrent engine work.
        try:
            result = s.infer(QUESTION, cap=CAP, timeout=20)
            wire = frames(result)
            s.expected_usage = (result['prompt_actual']-result['reused'],result['completion'],result['prompt_actual']+result['completion'])
        except Exception:
            return self.reply(503)
        self.reply(200, wire, 'text/event-stream')


class LoopbackProbe(HTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


@contextmanager
def probe_endpoint(infer):
    with LoopbackProbe(('127.0.0.1', 0), ProbeHandler) as server:
        server.key = secrets.token_urlsafe(48); server.infer = infer
        server.attempted = False; server.expected_usage = None
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval':0.05})
        worker.start()
        try:
            yield server
        finally:
            server.shutdown(); worker.join()


def resident_guard(engine, sample):
    """Bind checks to this READY text instance, not to whichever engine is now registered."""
    instance, process, guard = engine.instance_id, engine.process, engine.guard
    def check():
        require_memory(sample())
        if (engine.vision or not instance or engine.instance_id != instance or engine.process is not process or
                engine.guard is not guard or process.poll() is not None or guard.reason):
            raise RuntimeError('Native owner or guard changed during provider probe.')
        require_compact_ready(engine.info, engine.ready, context=engine.context, chunk=engine.chunk, vision=False)
    return check


def check_resident(engine, cap, sample):
    """Use only the already-owned, verified text instance. Never start, attach, or switch here."""
    if engine.vision or cap < CAP:
        raise ValueError('This fixed probe requires a text preset with at least 32 output tokens.')
    check = resident_guard(engine,sample)
    def infer(*args, **kwargs):
        check()
        result = engine.infer(*args, **kwargs)
        check()
        return result
    check()
    result = desktop_probe(infer, engine.context)
    check()
    return result


def desktop_probe(infer, context):
    local_app_data = os.environ.get('LOCALAPPDATA')
    if not local_app_data:
        raise RuntimeError('Installed Desktop runtime unavailable; no probe run.')
    install = Path(local_app_data)/'Programs/DeepSeek Harness'
    executable = install/'DeepSeek Harness.exe'
    if not executable.is_file():
        raise RuntimeError('Installed Desktop runtime unavailable; no probe run.')
    client = Path(__file__).with_name('civilian_probe.cjs')
    env = {k:os.environ[k] for k in ('SystemRoot','TEMP','TMP') if k in os.environ}
    env['ELECTRON_RUN_AS_NODE'] = '1'
    with probe_endpoint(infer) as end:
        data = dict(port=end.server_port, token=end.key, question=QUESTION, model=MODEL, cap=CAP, context=context)
        # Never surface arbitrary SDK exceptions or subprocess output: they can include request data.
        try:
            proc = subprocess.run([str(executable),str(client)],input=json.dumps(data),env=env,capture_output=True,
                                  text=True,encoding='utf-8',timeout=40)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            raise RuntimeError('Desktop adapter did not complete this invocation; no retry or fallback.') from None
        if proc.returncode or end.expected_usage is None:
            raise RuntimeError('Desktop adapter did not verify this invocation; no retry or fallback.')
        try:
            result = json.loads(proc.stdout)
            if (not isinstance(result['version'], str) or not re.fullmatch(r'\d+\.\d+\.\d+(?:[-+][\w.+-]{1,60})?', result['version'], re.ASCII) or
                    result['model'] != MODEL or result['provider'] != 'watson-civilian-probe' or result['answer'].strip()!=EXPECTED or
                    result['finish']!='stop' or tuple(result['usage']) != end.expected_usage):
                raise ValueError('mismatch')
        except (AttributeError, KeyError, TypeError, ValueError):
            raise RuntimeError('Incorrect or incomplete Desktop response; no qualification recorded.') from None
        return {'adapter_version':result['version'],'model':MODEL,'fresh_input':end.expected_usage[0],
                'actual_output':end.expected_usage[1],'total_tokens':end.expected_usage[2]}
