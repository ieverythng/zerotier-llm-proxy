"""Opt-in early SSE transport for admitted Inkling Chat Completions.

The gateway must authenticate, validate, acquire its one native lease and verify
model readiness before calling relay(). The caller owns that lease until
settle_native() runs in the handler thread, after the upstream reader exits.
No automatic retry, cancellation, load, or native admission is done here.
"""
from dataclasses import dataclass
import json
from queue import Empty, Full, Queue
import re
from threading import Event, Thread
import time
import urllib.error

from .sse_terminal import DRAIN_TIMEOUT_SECONDS, SseTerminalFence, tighten_drain_timeout

INKLING_MODELS = frozenset(('inkling2-mini-long', 'inkling2-mini-v31'))
KEEPALIVE = b': watson waiting for upstream\n\n'
STREAM_ERROR = (b'data: {"error":{"message":"Watson could not verify stream completion.",'
                b'"type":"local_stack_error","code":"stream_completion_unverified"}}\n\n')
_LINE_END = re.compile(rb'\r\n|\r|\n')


def eligible(model_id, stream):
    return stream is True and isinstance(model_id, str) and model_id in INKLING_MODELS


@dataclass(frozen=True)
class RelayResult:
    committed: bool
    disconnected: bool
    completed: bool
    error: str | None = None
    http_status: int | None = None


class _BadEvent(Exception):
    pass


def _data_record(frame):
    fields = [line[5:].removeprefix(b' ') for line in _LINE_END.split(frame.removeprefix(b'\xef\xbb\xbf'))
              if line.startswith(b'data:')]
    if not fields:
        return None
    obj = json.loads(b'\n'.join(fields))
    if not isinstance(obj, dict) or 'error' in obj or not isinstance(obj.get('choices'), list):
        raise _BadEvent
    if any(not isinstance(choice, dict) for choice in obj['choices']):
        raise _BadEvent
    return obj


def relay(open_upstream, commit_headers, write, settle_native, *, grace=1.0, heartbeat=15.0):
    """Relay exactly one attempt with early HTTP 200 SSE and comment keepalives.

    open_upstream() must return a bounded-timeout urllib response. commit_headers()
    writes/flushed SSE headers (200, no Content-Length, Connection: close);
    write(bytes) writes and flushes complete frames. Both must have bounded client
    write timeouts. OSError from either detaches the client, not the native work.

    settle_native(protocol_complete) runs exactly once, with the original lease
    still owned by the caller and the upstream closed. Return literal True only
    after exact-generation completion/idle verification and releasing admission;
    otherwise keep/close admission safely before returning or raising. In
    particular an HTTP close or instantaneous idle metric alone is NOT proof
    that a proxied failed request cannot still start. Never release unverified
    work as open admission. Callers must uphold this rule even on tap failure.

    If the upstream fails before commitment, result.http_status is safe to send.
    After commitment the relay sends one sanitized data error and no [DONE].
    Set the outer handler's committed flag *inside* commit_headers before I/O.
    """
    if not (0 <= grace <= 30 and 0 < heartbeat <= 60):
        raise ValueError('Invalid SSE grace or heartbeat.')
    mailbox = Queue(maxsize=8)
    detached = Event()
    final = Event()
    state = {'terminal': None, 'error': None}

    def enqueue(tag, value=None):
        while not detached.is_set():
            try:
                mailbox.put((tag, value), timeout=.1)
                return
            except Full:
                pass

    def produce():
        try:
            with open_upstream() as upstream:
                if upstream.status != 200 or upstream.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'text/event-stream':
                    state['error'] = 'upstream_http'
                    return
                enqueue('ready')
                fence = SseTerminalFence()
                read = getattr(upstream, 'read1', upstream.read)
                deadline = None
                finished = False
                bad_event = False
                first_frame = True
                while True:
                    if deadline is not None:
                        tighten_drain_timeout(upstream, deadline)
                    chunk = read(16384)
                    if not chunk:
                        break
                    for frame in fence.feed(chunk):
                        if first_frame:
                            frame = frame.removeprefix(b'\xef\xbb\xbf')
                            first_frame = False
                        try:
                            data = _data_record(frame)
                        except (ValueError, RecursionError, _BadEvent):
                            # Continue draining transport, but suppress all following events.
                            bad_event = True
                        else:
                            if not bad_event:
                                if data is not None:
                                    finished |= any(isinstance(c.get('finish_reason'), str) and bool(c['finish_reason'])
                                                    for c in data['choices'])
                                enqueue('frame', frame)
                    if deadline is None and fence.terminal is not None:
                        deadline = time.monotonic() + DRAIN_TIMEOUT_SECONDS
                tail = fence.finish(upstream)
                if bad_event or not finished:
                    raise _BadEvent
            state['terminal'] = tail
        except urllib.error.HTTPError as error:
            state['error'] = 'upstream_http'
            error.close()
        except (TimeoutError, urllib.error.URLError) as error:
            state['error'] = 'upstream_timeout' if isinstance(error, TimeoutError) or isinstance(getattr(error, 'reason', None), TimeoutError) else 'upstream_unverified'
        except Exception:
            state['error'] = 'upstream_unverified'
        finally:
            final.set()
            enqueue('final')

    reader = Thread(target=produce, name='watson-inkling-upstream')
    committed = False
    reader.start()
    next_beat = time.monotonic() + grace

    def commit():
        nonlocal committed, next_beat
        if not committed:
            committed = True
            commit_headers()
            next_beat = time.monotonic() + heartbeat

    verified = False
    try:
        while not detached.is_set():
            try:
                tag, frame = mailbox.get(timeout=max(0, next_beat - time.monotonic()))
                if tag == 'final':
                    break
                if tag == 'ready':
                    commit()
                elif tag == 'frame':
                    write(frame)
                    next_beat = time.monotonic() + heartbeat
            except Empty:
                if final.is_set() and mailbox.empty():
                    # No data can be enqueued after final except its notification.
                    break
                try:
                    commit()
                    write(KEEPALIVE)
                    next_beat = time.monotonic() + heartbeat
                except OSError:
                    detached.set()
            except OSError:
                detached.set()
    finally:
        # Avoid blocking the producer's bounded mailbox if this handler exited.
        detached_before_drain = detached.is_set()
        detached.set()
        reader.join()
        terminal = state['terminal']
        try:
            verified = settle_native(terminal is not None) is True
        except Exception:
            verified = False

    error = state['error']
    complete = terminal is not None and verified
    if not complete and error is None:
        error = 'upstream_unverified'
    disconnected = detached_before_drain
    if committed and not disconnected:
        try:
            write(terminal if complete else STREAM_ERROR)
        except OSError:
            disconnected = True
    status = None if committed or complete else 504 if error == 'upstream_timeout' else 502
    return RelayResult(committed, disconnected, complete, error, status)
