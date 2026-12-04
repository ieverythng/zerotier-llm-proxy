"""Opt-in, short live Watson smoke. Existing owned Inkling only; no model switches."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import sys
import time

from local_stack.lifecycle import StackLifecycle

BUSY = 'A model operation or inference is already active; retry after it finishes.'
MODEL = 'inkling2-mini-long'


def verify_result(generation, flow, initial, matched):
    if not generation or flow.get('generation') != generation:
        raise RuntimeError('Gateway generation unavailable or changed during run')
    delta = {key: flow['counters'][key] - initial[key] for key in initial}
    print(json.dumps({'counter_delta': delta, 'exact_answers': sum(matched), 'answer_checks': len(matched)}), flush=True)
    if delta != {'ingress': 13, 'accepted': 11, 'active': 0, 'completed': 11, 'failed': 0, 'rejected': 2, 'cancelled': 0}:
        raise RuntimeError('Unexpected or nonexclusive traffic during canary')
    if len(matched) != 9 or not all(matched):
        raise RuntimeError('Exact-answer qualification failed; transport success alone is not a pass')


def run(root):
    lifecycle = StackLifecycle(state_dir=root / '.runtime' / 'local-stack', registry_path=root / 'config' / 'models.json')
    client = lifecycle.client
    status = lifecycle.status()
    gateway = status.get('gateway_status', {})
    flow = gateway.get('request_flow', {})
    backend = flow.get('backend', {})
    if (status.get('owned') is not True or status.get('state') != 'running' or status.get('busy')
            or gateway.get('active_model') != MODEL or gateway.get('context') != 150016
            or flow.get('route') != 'headroom_litellm'
            or backend.get('stale') is not False or backend.get('state') != 'idle'):
        raise SystemExit('Use idle, owned Inkling Long on the canonical routed stack; nothing sent.')
    generation = flow.get('generation')
    initial = flow['counters']
    key = client._token(False)

    def send(messages, *, stream=False, max_tokens=64):
        start = time.monotonic()
        connection = http.client.HTTPConnection('127.0.0.1', 4141, timeout=30)
        content, terminal, usage, ttft = [], False, None, None
        try:
            request = {'model': MODEL, 'messages': messages, 'temperature': 0, 'max_tokens': max_tokens, 'stream': stream}
            if stream:
                request['stream_options'] = {'include_usage': True}
            connection.request('POST', '/v1/chat/completions', json.dumps(request),
                               {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
            response = connection.getresponse()
            if response.status != 200:
                err = json.loads(response.read(65536)).get('error', {})
                return {'status': response.status, 'exact_busy': err.get('message') == BUSY}
            if not stream:
                reply = json.loads(response.read(1024 * 1024))
                return {'status': 200, 'text': reply['choices'][0]['message']['content'],
                        'seconds': round(time.monotonic() - start, 3), 'usage': reply.get('usage')}
            for line in response:
                if not line.startswith(b'data:'):
                    continue
                data = line[5:].strip()
                if data == b'[DONE]':
                    terminal = True
                    continue
                event = json.loads(data)
                if event.get('error'):
                    raise RuntimeError('Terminal SSE error')
                usage = event.get('usage') or usage
                choices = event.get('choices') or [{}]
                delta = (choices[0].get('delta') or {}).get('content')
                if isinstance(delta, str) and delta:
                    if ttft is None:
                        ttft = round(time.monotonic() - start, 3)
                    content.append(delta)
            return {'status': 200, 'text': ''.join(content), 'terminal': terminal, 'ttft': ttft,
                    'seconds': round(time.monotonic() - start, 3), 'usage': usage}
        finally:
            connection.close()

    def user(text):
        return {'role': 'user', 'content': text}

    def expect(case, reply, literal=None):
        if reply.get('status') != 200 or not reply.get('terminal', True):
            raise RuntimeError(f'{case}: request failed or had no terminal event')
        match = None if literal is None else (reply.get('text') or '').strip() == literal
        print(json.dumps({'case': case, 'expected_text_match': match, **{
            k: reply[k] for k in ('status', 'ttft', 'seconds', 'usage') if k in reply}}), flush=True)
        return match

    matched = []
    for i in range(3):
        marker = f'ORCHARD-{i+1}'
        matched.append(expect(f'single-{i+1}', send([user(f'Reply exactly {marker}.')], stream=bool(i % 2)), marker))
    for i in range(2):
        marker = ('PINE', 'WILLOW')[i]
        msgs = [user(f'Remember this label: {marker}. Reply exactly OK.')]
        first = send(msgs, stream=True)
        matched.append(expect(f'turn-{i+1}.1', first, 'OK'))
        msgs.extend([{'role': 'assistant', 'content': first['text']}, user('Reply with just the label from my first message.')])
        matched.append(expect(f'turn-{i+1}.2-after-full-sse', send(msgs, max_tokens=96), marker))
    for i in range(2):
        accepted = client.status()['request_flow']['counters']['accepted']
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(send, [user('List integers from 1 to 60 separated by commas. No introduction.')],
                               stream=True, max_tokens=192)
            deadline = time.monotonic() + 4
            while not task.done() and time.monotonic() < deadline:
                current = client.status()['request_flow']['counters']
                if current['accepted'] == accepted + 1 and current['active'] == 1:
                    break
                time.sleep(.025)
            else:
                raise RuntimeError('No verified overlap window; not counted as contention.')
            reply = send([user('Reply exactly PLUM.')])
            if reply['status'] != 409 or not reply['exact_busy']:
                raise RuntimeError(f'Overlap did not reproduce exact busy: {reply["status"]}')
            print(json.dumps({'case': f'overlap-{i+1}', **reply}), flush=True)
            expect(f'overlap-{i+1}-first', task.result(timeout=30))
        matched.append(expect(f'overlap-{i+1}-recovery', send([user('Reply exactly PLUM.')], stream=True), 'PLUM'))
    flow = lifecycle.status().get('gateway_status', {}).get('request_flow', {})
    verify_result(generation, flow, initial, matched)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python -m tests.watson_synthetic_route_smoke CANONICAL_REPO_ROOT')
    run(Path(sys.argv[1]).resolve())
