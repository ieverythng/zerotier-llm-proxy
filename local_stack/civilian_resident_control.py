"""Authenticated observation / idle-stop intent. No spawn, PID adoption, inference or shared stop."""
from contextlib import contextmanager
from socketserver import ThreadingMixIn
import hashlib
import hmac
import http.client
import json
import re
import secrets
import socket
import threading
import time

from .civilian_discovery import Contact, publish
from .civilian_provider import LoopbackProbe, PrivateLoopbackHandler, resident_guard


def _wire(data):
    return json.dumps(data, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')


def _signature(contact, domain, body):
    return hmac.new(bytes.fromhex(contact.key), domain + b'\0' + body, hashlib.sha256).hexdigest()


class ResidentState:
    """One exclusive invocation; changing activity invalidates all prior idle observations."""
    def __init__(self, contact, *, clock=time.monotonic, verify=None):
        self.contact, self.clock, self.verify = contact, clock, verify
        self._lock = threading.Lock()
        self._state, self._epoch = 'idle', 0
        self.stop_requested = threading.Event()

    def _verify_locked(self):
        if self.verify is not None and self._state != 'stopping':
            try:
                self.verify()
            except Exception:
                self._state = 'stopping'; self._epoch += 1
                self.stop_requested.set()
                raise ValueError('Resident ownership or memory guard no longer verified.') from None

    @contextmanager
    def invocation(self):
        with self._lock:
            self._verify_locked()
            if self._state != 'idle':
                raise RuntimeError('Resident not idle; nothing queued.')
            self._state = 'busy'; self._epoch += 1
        try:
            yield
        finally:
            with self._lock:
                self._verify_locked()
                if self._state != 'stopping':
                    self._state = 'idle'; self._epoch += 1

    def _ticket(self, deadline, purpose=b'idle-stop'):
        payload = _wire([self.contact.owner, self._epoch, deadline])
        return [deadline, _signature(self.contact, purpose, payload)]

    def _require_ticket(self, ticket, now, purpose):
        if (self._state != 'idle' or not isinstance(ticket, list) or len(ticket) != 2 or
                type(ticket[0]) is not int or not now < ticket[0] <= now + 15000 or
                not isinstance(ticket[1], str) or not re.fullmatch('[a-f0-9]{64}', ticket[1]) or
                not hmac.compare_digest(self._ticket(ticket[0], purpose)[1], ticket[1])):
            raise ValueError('Idle observation changed or expired; action refused.')

    def run_check(self, ticket, check):
        with self._lock:
            self._verify_locked()
            self._require_ticket(ticket, int(self.clock()*1000), b'fixed-check')
            self._state = 'busy'; self._epoch += 1
        try:
            result = check()
            with self._lock:
                self._verify_locked()
                if self._state != 'busy':raise ValueError('Owner changed during fixed check.')
                self._state = 'idle'; self._epoch += 1
            return ['verified',result]
        except Exception:
            # Never reuse a possibly desynchronized native token stream after a failed call.
            with self._lock:
                self._state = 'stopping'; self.stop_requested.set()
            raise ValueError('Fixed DSH check failed; owner closing without retry.') from None

    def apply(self, action, ticket):
        with self._lock:
            self._verify_locked()
            now = int(self.clock() * 1000)
            if action == 'stop':
                self._require_ticket(ticket, now, b'idle-stop')
                self._state = 'stopping'; self._epoch += 1
                self.stop_requested.set()
            elif action == 'prepare-check' and ticket is None and self._state == 'idle':
                return ['idle', self._ticket(now+15000,b'fixed-check')]
            elif action != 'status' or ticket is not None:
                raise ValueError('Unknown resident operation.')
            return [self._state, self._ticket(now+15000) if self._state == 'idle' else None]


class _Handler(PrivateLoopbackHandler):
    def do_POST(self):
        s = self.server
        if (self.path != '/private/resident-control/v1' or self.headers.get_all('Host') != [f'127.0.0.1:{s.server_port}']
                or 'Origin' in self.headers or 'Transfer-Encoding' in self.headers):
            return self.reply(403)
        sizes = self.headers.get_all('Content-Length') or []
        if len(sizes) != 1 or not re.fullmatch('[1-9][0-9]{0,3}', sizes[0]) or int(sizes[0]) > 1024:
            return self.reply(400)
        body = self.rfile.read(int(sizes[0])); contact = s.control.contact
        mac = self.headers.get_all('X-Watson-Proof') or []
        if len(mac) != 1 or not re.fullmatch('[a-f0-9]{64}', mac[0]) or not hmac.compare_digest(mac[0], _signature(contact, b'request', body)):
            return self.reply(403)
        try:
            owner, nonce, action, ticket = json.loads(body)
            if owner != contact.owner or not isinstance(nonce, str) or not re.fullmatch('[a-f0-9]{32}', nonce):
                raise ValueError()
            if action == 'dsh-check':
                if s.check is None:raise ValueError('No verified native check configured.')
                result = s.control.run_check(ticket, s.check)
            elif action == 'launch-proof' and ticket is None and s.launch_digest is not None:
                phase, _ = s.control.apply('status', None)
                result = [phase, s.launch_digest]
            else:
                result = s.control.apply(action, ticket)
        except (ValueError, TypeError, RecursionError):
            return self.reply(409)
        payload = [owner, nonce, action, result]
        self.reply(200, _wire([payload, _signature(contact, b'response', _wire(payload))]))


class _ConcurrentControl(ThreadingMixIn, LoopbackProbe):
    # Keep status/idle-stop responsive during a fixed check; bound idle readers.
    _slots = None

    def process_request(self, sock, address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(sock)
            return
        try:
            super().process_request(sock, address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, sock, address):
        try:
            super().process_request_thread(sock, address)
        finally:
            self._slots.release()


@contextmanager
def control_endpoint(*, verify=None, check=None, launch_nonce=None, launch_digest=None):
    """Owner creates this only after real READY. Exiting closes the listener, not the engine."""
    if (launch_nonce is None) != (launch_digest is None):
        raise ValueError('Launch nonce and digest must be supplied together.')
    with _ConcurrentControl(('127.0.0.1', 0), _Handler) as server:
        contact = Contact.new(server.server_port)
        if launch_nonce is not None:
            contact = Contact(launch_nonce, contact.port, contact.key)
        state = ResidentState(contact, verify=verify); server.control = state
        server._slots = threading.BoundedSemaphore(4)
        server.check = check
        server.launch_digest = launch_digest
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval':0.05})
        worker.start()
        try:
            yield state
        finally:
            server.shutdown(); worker.join()


@contextmanager
def owned_control(directory, engine, sample):
    """Publish only after a fresh check inside the caller-owned native engine context."""
    verify = resident_guard(engine, sample)
    verify()
    with control_endpoint(verify=verify) as state:
        verify()
        publish(directory, state.contact)
        yield state


def request(contact, action='status', ticket=None):
    nonce = secrets.token_hex(16)
    body = _wire([contact.owner, nonce, action, ticket]); proof = _signature(contact, b'request', body)
    # Never use proxies, redirects, file-supplied hostnames or clear bearer keys.
    check = action == 'dsh-check'
    conn = http.client.HTTPConnection('127.0.0.1', contact.port, timeout=2)
    try:
        conn.connect()
        sock = conn.sock
        if check:
            sock.settimeout(52)
    except BaseException:
        conn.close()
        raise
    def interrupt():
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    deadline = threading.Timer(52 if check else 3, interrupt)
    deadline.start()
    try:
        conn.request('POST', '/private/resident-control/v1', body, {'X-Watson-Proof':proof})
        rsp = conn.getresponse(); wire = rsp.read(1025)
        if rsp.status != 200 or len(wire) > 1024:
            raise ValueError('No verified resident reply; no action retried.')
        payload, sig = json.loads(wire)
        if (not isinstance(payload, list) or len(payload) != 4 or payload[:3] != [contact.owner, nonce, action]
                or not isinstance(sig,str) or not re.fullmatch('[a-f0-9]{64}',sig)
                or not hmac.compare_digest(_signature(contact, b'response', _wire(payload)), sig)):
            raise ValueError('Unverified resident identity or reply.')
        return tuple(payload[3])
    finally:
        deadline.cancel()
        conn.close()
