"""One explicitly submitted text test against an existing owned Balanced endpoint."""
import http.client
import json
from pathlib import Path
import re
import stat
import socket
import threading
import time
import unicodedata

from .civilian_profiles import BALANCED_MODEL
from .runtime import listener_process, process_identity

ROOT = Path(__file__).resolve().parents[1]
HOST, PORT = '127.0.0.1', 18441
REQUEST_SECONDS = 195
FAILURES = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError, http.client.HTTPException)


def _local_file(path, limit):
    for node in (path, *path.parents):
        if getattr(node.lstat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('Unverified canonical file path.')
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ValueError('Unverified canonical file.')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError('Unverified file size.')
    return raw


def _owner():
    row = json.loads(_local_file(ROOT / '.runtime/local-balanced-owner/state.json', 8192))
    generation, pid, identity = row.get('generation'), row.get('pid'), row.get('identity')
    instance = row.get('instance')
    if (row.get('state') != 'ready' or row.get('model') != BALANCED_MODEL or row.get('port') != PORT
            or not isinstance(generation, str) or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', generation)
            or not isinstance(instance, str) or not re.fullmatch(r'[0-9a-f]{32}', instance)
            or type(pid) is not int or pid <= 0 or not isinstance(identity, dict) or not identity
            or type(row.get('expires')) not in (int, float) or not 0 < row['expires'] - time.time() <= 8 * 3600
            or process_identity(pid) != identity or listener_process(PORT) != {'pid': pid, 'identity': identity}):
        raise ValueError('Balanced owner not verified.')
    return generation, pid, identity, row.get('instance')


def observation():
    """No inference or credential access. Old owners can be ready without flow telemetry."""
    try:
        generation,_,_,instance=_owner()
    except FAILURES:
        return False,None
    try:
        row=json.loads(_local_file(ROOT/'.runtime/local-balanced-owner/flow.json',2048));now=time.time()
        if (row.get('generation')!=generation or row.get('instance')!=instance
                or type(row.get('observed_at')) not in (int,float) or not 0<=now-row['observed_at']<=6
                or type(row.get('active')) is not bool or type(row.get('native_active')) is not bool
                or type(row.get('completed')) is not int or row['completed']<0): return True,None
        done=row['last_done_at']
        if done is not None and (type(done) not in (int,float) or not 0<=done<=row['observed_at']):return True,None
        return True,dict(active=row['active'],native_active=row['native_active'],completed=row['completed'],
                         last_done_s=None if done is None else now-done,observed_at=row['observed_at'])
    except FAILURES:
        return True,None


def readiness():
    """No HTTP, credential read or placement claim during view refresh."""
    try:
        _owner()
    except FAILURES:
        return False
    return True


def _text(text):
    return (isinstance(text, str) and 0 < len(text) <= 8192 and text.strip() and '<|' not in text
            and all(c in '\t\n' or unicodedata.category(c) not in {'Cc','Cf','Cs'} for c in text))


def query(text, *, expected_owner):
    if not _text(text):
        raise ValueError('Expected one bounded plain text prompt.')
    if _owner() != expected_owner:
        raise ValueError('Balanced owner changed after review.')
    payload = json.dumps({'model': BALANCED_MODEL, 'messages': [{'role':'user','content':text}],
                          'max_tokens':256, 'temperature':0, 'stream':False}, ensure_ascii=False).encode('utf-8')
    if len(payload) > 32768:
        raise ValueError('Prompt exceeds HTTP input bound.')
    conn = http.client.HTTPConnection(HOST, PORT, timeout=3)
    timer = None
    try:
        conn.connect()  # No credentials on an unverified connection.
        conn.auto_open = False  # Never send authorization on a replacement socket.
        if _owner() != expected_owner:
            raise ValueError('Balanced listener changed during connect.')
        bearer = _local_file(ROOT / '.runtime/local-stack/inference.token', 512).decode('ascii').strip()
        if not re.fullmatch(r'[A-Za-z0-9._~+/-]{32,128}={0,2}', bearer):
            raise ValueError('Invalid canonical inference bearer.')
        if _owner() != expected_owner:
            raise ValueError('Balanced listener changed before authorization.')
        sock = conn.sock
        sock.settimeout(REQUEST_SECONDS)
        def interrupt():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(REQUEST_SECONDS, interrupt)
        timer.daemon = True
        timer.start()
        conn.request('POST','/v1/chat/completions',payload, {'Host': f'{HOST}:{PORT}',
                     'Content-Type':'application/json','Authorization':'Bearer '+bearer})
        reply = conn.getresponse()
        if reply.status != 200:
            raise RuntimeError('Balanced request refused.')
        raw = reply.read(131073)
        if len(raw) > 131072 or _owner() != expected_owner:
            raise ValueError('Incomplete result or changed owner.')
        body = json.loads(raw)
        choices = body['choices']
        if (body.get('model') != BALANCED_MODEL or len(choices) != 1 or choices[0]['finish_reason'] not in ('stop','length')
                or choices[0]['message']['role'] != 'assistant' or not isinstance(choices[0]['message']['content'], str)):
            raise ValueError('Invalid Balanced response.')
        text = choices[0]['message']['content']
        safe = ''.join(c for c in text if c in '\n\t' or unicodedata.category(c) not in {'Cc','Cf','Cs'})
        return (safe.replace(bearer, '[redacted]'), choices[0]['finish_reason'])
    finally:
        if timer is not None:
            timer.cancel()
        conn.close()


def balanced_dialog(*, read=input, show=print):
    """Exactly one operator-supplied prompt; blank cancels. No startup or retries."""
    try:
        owner = _owner()
    except FAILURES:
        return 'Balanced offline / owner not verified. Start explicitly with -BalancedServe outside this Deck.'
    try:
        text = read('Verified Balanced · one public text prompt (Enter cancels): ')
        if not text.strip():
            return 'Balanced test cancelled. No request sent.'
        answer, finish = query(text, expected_owner=owner)
    except (EOFError, KeyboardInterrupt):
        return 'Balanced test interrupted; no retry. A submitted request may still be settling.'
    except FAILURES:
        return 'Balanced test refused or not verified; no retry, fallback, or service change.'
    show(answer or '[no visible answer]')
    try:
        read('Press Enter to return to the Deck: ')
    except (EOFError, KeyboardInterrupt):
        pass
    return f'Balanced test completed · finish {finish}. No settings changed.'
