"""Short-lived observation of one supervised resident. Never a lease or permission to launch."""
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import time

from .registry import StackError


def encoded(data):
    return json.dumps(data,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')


class HandoffSource:
    lifetime_ns = 20_000_000_000

    def __init__(self, clock=time.monotonic_ns):
        self.clock = clock
        self._key = secrets.token_bytes(32)  # Restart invalidates every observation from this gateway.

    def observe(self, runtime, owner, gateway, direct):
        with runtime.state_lock:
            record = runtime.record
            if (owner.get('generation') != runtime.supervisor_generation or not runtime.supervisor_generation or
                    owner.get('direct') is not direct or not owner.get('registry_path') or
                    Path(owner['registry_path']).resolve() != runtime.registry_path or
                    not record or record.get('ready') is not True or not record.get('identity') or
                    not record.get('profile') or record['model'] != record['profile'].get('id') or
                    not record['identity'].get('created') or not record['identity'].get('executable') or
                    runtime.identify(record['pid']) != record['identity']):
                raise StackError('Owned ready resident and supervisor route could not be verified.',409)
            # Bind the complete loaded profile, not a catalog alias or a polled metrics epoch.
            fingerprint = hashlib.sha256(encoded([owner['pid'],owner['identity'],gateway,owner['registry_path'],record])).hexdigest()
            return {'protocol':'watson.handoff_source/v2','generation':runtime.supervisor_generation,
                    'model':record['model'],'context':record['context'],'instance':fingerprint,
                    'route':'direct' if direct else 'headroom_litellm'}

    def issue(self, observed):
        fields = {**observed,'issued_ns':self.clock()}
        return {**fields,'seal':hmac.digest(self._key,encoded(fields),'sha256').hex()}

    def verify(self, source, current):
        # Reconstruct the expected receipt from bounded trusted fields; never sign a client-supplied payload.
        issued = source.get('issued_ns') if isinstance(source,dict) else None
        if type(issued) is not int or not 0 <= self.clock()-issued <= self.lifetime_ns:
            raise StackError('Handoff observation is missing or expired; nothing was stopped.',409)
        fields = {**current,'issued_ns':issued}
        seal = source.get('seal')
        if (set(source) != set(fields)|{'seal'} or not isinstance(seal,str) or not seal.isascii() or len(seal)!=64 or
                any(type(source[k]) is not type(v) or source[k]!=v for k,v in fields.items()) or
                not hmac.compare_digest(seal,hmac.digest(self._key,encoded(fields),'sha256').hex())):
            raise StackError('Confirmed handoff source no longer matches; nothing was stopped.',409)
