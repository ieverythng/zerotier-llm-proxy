import threading
import unittest
import urllib.error

from local_stack.inkling_stream import KEEPALIVE, STREAM_ERROR, eligible, relay

FINISH = b'data: {"choices":[{"index":0,"finish_reason":"stop","delta":{}}]}\n\n'
DONE = b'data: [DONE]\n\n'


class FakeResponse:
    status = 200
    headers = {'Content-Type': 'text/event-stream; charset=utf-8'}
    length = 0

    def __init__(self, chunks):
        self.parts = iter(chunks)
        self.closed = False

    def read(self, _):
        return next(self.parts, b'')

    def isclosed(self):
        return True  # Simulates a response whose reads have already consumed the transport.

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True


class InklingRelayTests(unittest.TestCase):
    def test_only_exact_inkling_streams(self):
        for model in ('inkling2-mini-long', 'inkling2-mini-v31'):
            self.assertTrue(eligible(model, True))
            self.assertFalse(eligible(model, False))
            self.assertFalse(eligible(model, 1))
        for model in ('inkling2-mini', 'inkling2-mini-100k', 'qwen4-compact-stock', None):
            self.assertFalse(eligible(model, True))

    def test_headers_and_multiple_comments_before_upstream_open_finishes(self):
        progress = []
        unblock = threading.Event()
        response = FakeResponse([b'\xef\xbb\xbf'+FINISH+DONE])
        calls = []

        def open_upstream():
            calls.append(threading.get_ident())
            if not unblock.wait(1):
                raise TimeoutError
            return response

        def write(frame):
            progress.append(frame)
            if progress.count(KEEPALIVE) == 2:
                unblock.set()

        def settle(complete):
            self.assertTrue(response.closed)
            self.assertTrue(complete)
            self.assertNotEqual(calls, [threading.get_ident()])
            self.assertNotIn(DONE, progress)
            progress.append('settled')
            return True

        result = relay(open_upstream, lambda: progress.append('headers'), write, settle,
                       grace=.001, heartbeat=.01)
        self.assertEqual(len(calls), 1)
        self.assertTrue(result.completed)
        self.assertEqual(progress[:3], ['headers', KEEPALIVE, KEEPALIVE])
        self.assertEqual([x for x in progress[3:] if x != KEEPALIVE], [FINISH, 'settled', DONE])

    def test_fast_http_error_preserves_http_not_sse(self):
        writes, polls = [], []

        def refused():
            raise urllib.error.HTTPError('http://127.0.0.1/', 409, 'SECRET', {}, None)

        result = relay(refused, lambda: writes.append('headers'), writes.append, polls.append)
        self.assertEqual(polls, [False])
        self.assertEqual(writes, [])
        self.assertEqual((result.committed, result.error, result.http_status), (False, 'upstream_http', 502))

    def test_after_early_commit_timeout_is_error_frame_and_no_done(self):
        unblock = threading.Event()
        writes, polls = [], []

        def stalled():
            unblock.wait(1)
            raise urllib.error.URLError(TimeoutError('SECRET'))

        def write(frame):
            writes.append(frame)
            unblock.set()

        result = relay(stalled, lambda: writes.append('headers'), write, polls.append, grace=.001)
        self.assertEqual(writes, ['headers', KEEPALIVE, STREAM_ERROR])
        self.assertEqual(polls, [False])
        self.assertEqual((result.completed, result.error, result.http_status), (False, 'upstream_timeout', None))

    def test_client_drop_does_not_close_upstream_early_or_retry(self):
        dropped = threading.Event()
        closed = []
        opens = []

        def chunks():
            if not dropped.wait(1):
                raise TimeoutError
            yield FINISH
            yield DONE

        response = FakeResponse(chunks())

        def open_upstream():
            opens.append(1)
            return response

        def client_left(_):
            self.assertFalse(response.closed)
            dropped.set()
            raise BrokenPipeError

        def settle(complete):
            closed.append((response.closed, complete))
            return True

        result = relay(open_upstream, lambda: None, client_left, settle, heartbeat=.01)
        self.assertEqual(opens, [1])
        self.assertEqual(closed, [(True, True)])
        self.assertTrue(result.disconnected)
        self.assertTrue(result.completed)

    def test_upstream_error_or_bad_end_never_sends_done(self):
        for chunks in ((b'data: {"error":{"message":"SECRET"}}\n\n'+DONE,), (FINISH,), (DONE,),
                       (FINISH+DONE+b'data: {}\n\n',)):
            with self.subTest(chunks=chunks):
                response = FakeResponse(chunks)
                writes, polls = [], []
                result = relay(lambda: response, lambda: None, writes.append, polls.append)
                self.assertEqual(polls, [False])
                self.assertEqual(writes[-1], STREAM_ERROR)
                self.assertNotIn(DONE, writes)
                self.assertFalse(any(b'SECRET' in frame for frame in writes))
                self.assertFalse(result.completed)

    def test_missing_native_final_proof_fails_after_valid_sse(self):
        response = FakeResponse([FINISH+DONE])
        writes, polls = [], []
        result = relay(lambda: response, lambda: None, writes.append, polls.append)
        self.assertEqual(polls, [True])
        self.assertEqual(writes, [FINISH, STREAM_ERROR])
        self.assertFalse(result.completed)

    def test_client_lost_at_header_commit_still_drains(self):
        response = FakeResponse([FINISH+DONE])
        polls = []

        def client_left():
            raise ConnectionResetError

        result = relay(lambda: response, client_left, self.fail, lambda complete: polls.append(complete) or True)
        self.assertTrue(response.closed)
        self.assertEqual(polls, [True])
        self.assertTrue(result.disconnected)
        self.assertTrue(result.completed)
