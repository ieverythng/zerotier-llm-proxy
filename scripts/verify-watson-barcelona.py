"""Run in the approved ZeroTier peer's network namespace. No SSH tunnel."""
import getpass
import http.client
from ipaddress import IPv4Address
import json
import os
import sys

PORT = 44141
MODEL = 'inkling2-mini-long'


def relay_addresses(env):
    def address(name):
        value = env.get(name, '')
        try:
            ip = IPv4Address(value)
            if str(ip) == value and ip.packed[0] not in (0, 127) and ip.packed[0] < 224:
                return value
        except ValueError:
            pass
        sys.exit(f'{name} must be one explicit unicast overlay IPv4 address.')

    host = address('WATSON_RELAY_HOST_IPV4')
    peer = address('WATSON_RELAY_PEER_IPV4')
    if host == peer:
        sys.exit('Relay and peer addresses must differ.')
    return host, peer


def call(addresses, method, path, token=None, body=None):
    # Direct connection, no environmental proxies, no redirects or retries.
    host, peer = addresses
    conn = http.client.HTTPConnection(host, PORT, timeout=60, source_address=(peer, 0))
    headers = {'Content-Type': 'application/json'} if body else {}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    try:
        conn.request(method, path, body=json.dumps(body) if body else None, headers=headers)
        res = conn.getresponse()
        print(f'{method} {path}: HTTP {res.status}', flush=True)
        if res.status != 200:
            return res.status, None
        data = res.read(262145)
        if len(data) > 262144:
            raise ValueError('Response too large')
        return res.status, json.loads(data)
    finally:
        conn.close()


def main():
    addresses = relay_addresses(os.environ)
    status, _ = call(addresses, 'GET', '/v1/models')
    if status != 401:
        sys.exit('Stop before sending a credential. Expected 401; 403 means the relay rejected the source or request.')
    token = os.environ.get('WATSON_INFERENCE_TOKEN')
    if not token:
        if not sys.stdin.isatty():
            sys.exit('Inject WATSON_INFERENCE_TOKEN privately into this process or run in a private terminal.')
        token = getpass.getpass('Watson inference token: ')
    status, data = call(addresses, 'GET', '/v1/models', token)
    if status != 200:
        sys.exit('Authenticated listing failed; no chat sent.')
    found = any(item.get('id') == MODEL for item in data.get('data', []))
    print('Inkling listed:', found)
    if not found:
        sys.exit('Requested model not listed; no chat sent.')
    status, data = call(addresses, 'POST', '/v1/chat/completions', token, {
        'model': MODEL, 'messages': [{'role': 'user', 'content': 'Reply exactly BARCELONA-OK.'}],
        'temperature': 0, 'max_tokens': 96})
    if status != 200:
        sys.exit('Chat failed; no retry. A 409 means Watson is busy.')
    ok = (data['choices'][0]['message']['content'] or '').strip() == 'BARCELONA-OK'
    print('Exact BARCELONA-OK:', ok)
    return 0 if ok else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, IndexError, TypeError, http.client.HTTPException) as exc:
        sys.exit('Direct probe stopped: ' + type(exc).__name__)
