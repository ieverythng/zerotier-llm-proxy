"""One-use return to the released llama.cpp configuration, not a deployment or fit attestation."""
import hashlib
import hmac
import re
import secrets
import time
from pathlib import Path

from .handoff_source import encoded
from .registry import StackError


def return_id(value):
    return isinstance(value,str) and re.fullmatch('[a-f0-9]{32}',value) is not None


def configuration_stamp(runtime, model, context):
    # Compare registered settings plus local file identities. No arbitrary paths or flags travel on the wire.
    # Configure/load can change the catalog's default context and its display-only validation annotations.
    effective = {k:v for k,v in model.items() if k not in ('context','context_verified','validation')}
    files = {}
    for key in ('engine','path','mmproj'):
        if model.get(key):
            path = Path(model[key]); st = path.stat()
            if not path.is_file(): raise StackError('Source artifact is not a regular file.',409)
            files[key] = [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns]
    return hashlib.sha256(encoded([str(runtime.registry_path),effective,context,files,runtime.base_registry.get('resources',{})])).hexdigest()


def make_ticket(source, key):
    data = {k:source[k] for k in ('generation','instance','model','context','route','configuration_stamp')}
    data.update(protocol='watson.handoff_return/v1',return_id=secrets.token_hex(16),issued_ns=time.monotonic_ns())
    return {**data,'seal':hmac.digest(key.encode(),encoded(data),'sha256').hex()}


def verify_ticket(ticket, key):
    keys={'protocol','return_id','issued_ns','generation','instance','model','context','route','configuration_stamp','seal'}
    if not isinstance(ticket,dict) or set(ticket)!=keys or not return_id(ticket['return_id']):
        raise StackError('Malformed handoff return ticket.',400)
    data={k:v for k,v in ticket.items() if k!='seal'}
    if (ticket['protocol']!='watson.handoff_return/v1' or type(ticket['issued_ns']) is not int or
            not 0 <= time.monotonic_ns()-ticket['issued_ns'] <= 12*3600*10**9 or
            not isinstance(ticket['seal'],str) or not re.fullmatch('[a-f0-9]{64}',ticket['seal']) or
            not hmac.compare_digest(ticket['seal'],hmac.digest(key.encode(),encoded(data),'sha256').hex())):
        raise StackError('Return ticket does not match this installation or has expired.',409)


def require_predecessor(record, transaction, generation, direct, registry):
    if (not return_id(transaction) or not isinstance(generation,str) or not generation or
            record.get('status')!='stopped' or record.get('planned_stop') is not True or
            record.get('generation')!=generation or record.get('direct') is not direct or
            not record.get('registry_path') or not registry or Path(record['registry_path']).resolve()!=Path(registry).resolve()):
        raise StackError('The released supervisor is no longer the immediate, fully stopped predecessor.',409)


def consume(state_dir, transaction):
    if not return_id(transaction): raise StackError('Invalid return transaction.',400)
    folder=state_dir/'handoff-returns'; folder.mkdir(exist_ok=True)
    try:
        with (folder/transaction).open('xb'):
            pass  # One-way claim: a timeout or crash is uncertain, never an invitation to retry.
    except FileExistsError as exc:
        raise StackError('This return ticket has already been attempted.',409) from exc
