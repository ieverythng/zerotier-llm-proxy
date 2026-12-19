"""Authenticated gateway controls for user-confirmed, non-forcing handoffs."""
import hashlib
import json
from .registry import StackError
from .runtime import listener_process


def current_source(server):
    owner, _, _ = server._stop_owner()
    r = server.runtime
    with r.state_lock:
        row, child = r.record, r.child
        if row is None:
            if child is not None or r._listener_present():
                raise StackError('The native slot has an unverified owner.',409)
            model = context = stamp = None
        else:
            pid = row['pid']
            info = {'pid':pid, 'identity':row['identity']}
            if (child is None or child.pid != pid or child.poll() is not None or row.get('ready') is not True
                    or r.identify(pid) != row['identity'] or listener_process(r.backend_port) != info):
                raise StackError('The native resident does not match the owned listener.',409)
            model,context = row['model'],row['context']
            stamp = hashlib.sha256(json.dumps(info,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        return {'generation':owner['generation'],'model':model,'context':context,'instance':stamp,'direct':server.direct}


def stop_source(server, expected):
    if not isinstance(expected,dict) or set(expected) != {'generation','model','context','instance','direct'}:
        raise StackError('A previously reviewed source is required.',400)
    def compare():
        if current_source(server) != expected:
            raise StackError('The reviewed resident changed. No stop was requested.',409)
    return server.stop_stack(expected['generation'],before_stop=compare)


def load_fresh(server, body):
    if set(body) != {'expected_generation','model','context'} or type(body['context']) is not int:
        raise StackError('Exact destination generation, model and context are required.',400)
    def compare():
        source = current_source(server)
        if source['generation'] != body['expected_generation'] or source['model'] is not None:
            raise StackError('The verified empty destination changed. No model was loaded.',409)
    return server.runtime.load(body['model'],body['context'],before_load=compare)
