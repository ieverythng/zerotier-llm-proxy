"""Opt-in synthetic qualification: no model load, setting change, or automatic replay."""
import http.client
import json
from pathlib import Path
import sys
import time

from local_stack.lifecycle import StackLifecycle


def run(root):
    owner = StackLifecycle(state_dir=root / '.runtime/local-stack', registry_path=root / 'config/models.json')
    generation = None
    success = True
    for n, label in ((64, 'PLUM'), (256, 'BIRCH'), (768, 'FERN')):
        until = time.monotonic() + 6
        while True:
            view = owner.status()
            g = view.get('gateway_status', {})
            flow = g.get('request_flow', {})
            backend = flow.get('backend', {})
            if not (view.get('owned') and not view.get('busy') and g.get('active_model') == 'inkling2-mini-long'
                    and g.get('context') == 150016 and flow.get('route') == 'headroom_litellm'
                    and flow.get('generation') and generation in (None, flow['generation'])):
                raise SystemExit('Not idle on the verified resident route; no request sent.')
            if backend.get('stale') is False and backend.get('state') == 'idle':
                break
            if time.monotonic() >= until:
                raise SystemExit('No fresh idle backend sample; no request sent.')
            time.sleep(.5)
        generation = flow['generation']
        rows = [f'Bed {i:04d} in garden {n}: water on day {(i*3+n)%7+1}.' for i in range(n)]
        rows.insert(n // 3, 'Special label: ' + label)
        text = 'Read this garden ledger.\n' + '\n'.join(rows) + '\nReply with only the special label.'
        request = {'model': g['active_model'], 'messages': [{'role': 'user', 'content': text}],
                   'temperature': 0, 'max_tokens': 512, 'stream': True, 'stream_options': {'include_usage': True}}
        connection = http.client.HTTPConnection('127.0.0.1', 4141, timeout=100)
        start = time.perf_counter()
        first = finish = None
        answer, usage, done = [], {}, False
        try:
            connection.request('POST', '/v1/chat/completions', json.dumps(request), {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + owner.client._token(False)})
            response = connection.getresponse()
            if response.status != 200:
                raise SystemExit(f'HTTP {response.status}; stopping without retry.')
            for line in response:
                if not line.startswith(b'data:'):
                    continue
                data = line[5:].strip()
                if data == b'[DONE]':
                    done = True
                    continue
                event = json.loads(data)
                if event.get('error'):
                    raise SystemExit('Upstream stream error; no retry.')
                choice = (event.get('choices') or [{}])[0]
                finish = choice.get('finish_reason') or finish
                word = (choice.get('delta') or {}).get('content')
                if word:
                    if first is None:
                        first = round(time.perf_counter() - start, 2)
                    answer.append(word)
                usage = event.get('usage') or usage
        finally:
            connection.close()
        exact = ''.join(answer).strip() == label
        print(json.dumps({'garden_rows': n, 'prompt_tokens': usage.get('prompt_tokens'), 'cached': (usage.get('prompt_tokens_details') or {}).get('cached_tokens'),
                          'completion_tokens': usage.get('completion_tokens'), 'terminal': done, 'finish': finish,
                          'first_answer_s': first, 'seconds': round(time.perf_counter()-start, 2), 'exact': exact}), flush=True)
        if not done:
            raise SystemExit('Incomplete terminal; stopping.')
        success = success and exact
    return 0 if success else 1


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Pass the canonical repository root.')
    sys.exit(run(Path(sys.argv[1]).resolve()))
