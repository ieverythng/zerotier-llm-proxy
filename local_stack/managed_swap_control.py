"""Authenticated gateway controls for user-confirmed, non-forcing handoffs."""
import hashlib
import json
from pathlib import Path
from . import poly_profile as poly, runtime
from .registry import StackError, resource_limits
from .runtime import listener_process

CLASSIC = 'inkling2-mini-long'


def _gone(r, entry):
    return (isinstance(entry, dict) and runtime.process_exit_verified(entry, allow_reuse=False)
            and r.identify(entry['pid']) is None)


def _vacant(r):
    return not r._listener_present() and runtime.listener_pids(r.backend_port, include_wildcard=True) == []


def _exited_poly(server, owner, row, child):
    """The Windows child handle, PID and both port probes must agree on exit."""
    r = server.runtime
    return (row.get('model') == poly.MODEL and row.get('context') == poly.CTX and row.get('ready') is True
            and server.direct is False and r.backend_port == 18081 and owner.get('generation')
            and r.supervisor_generation == owner['generation'] and child is not None
            and child.pid == row['pid'] and child.poll() is not None
            and row.get('profile') == poly.profile() and _gone(r, row) and _gone(r, row.get('native_worker'))
            and _vacant(r))


def current_source(server):
    owner, _, _ = server._stop_owner()
    r = server.runtime
    with r.state_lock:
        row, child = r.record, r.child
        if row is None:
            if child is not None or r._listener_present():
                raise StackError('The native slot has an unverified owner.',409)
            model = context = stamp = None
        elif _exited_poly(server, owner, row, child):
            # Not an ordinary empty slot. Only the exact recovery POST can retire
            # this record; GET, fresh-load and shared stop cannot do so.
            model = context = None
            stamp = 'exited:' + hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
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
        if current_source(server) != expected or (expected['model'] is None and expected['instance'] is not None):
            raise StackError('The reviewed resident changed. No stop was requested.',409)
        _require_idle_traffic(server)
    return server.stop_stack(expected['generation'],before_stop=compare,defer_invalidation=True)


def load_fresh(server, body):
    if set(body) != {'expected_generation','model','context'} or type(body['context']) is not int:
        raise StackError('Exact destination generation, model and context are required.',400)
    def compare():
        source = current_source(server)
        if source['generation'] != body['expected_generation'] or source['model'] is not None or source['instance'] is not None:
            raise StackError('The verified empty destination changed. No model was loaded.',409)
    return server.runtime.load(body['model'],body['context'],before_load=compare)


def _exclusive(server, generation):
    r = server.runtime
    owner, _, _ = server._stop_owner()
    if (server.server_address != ('127.0.0.1',4141) or server.direct is not False
            or server.upstream != 'http://127.0.0.1:18083/v1' or r.backend_port != 18081
            or not generation or generation != r.supervisor_generation or generation != owner['generation']
            or r.registry_path != poly.ROOT/'config/models.json' or r.state_dir != poly.ROOT/'.runtime/local-stack'
            or r.admission_state != 'open' or r.wide_guard is not None or r.wide_fault
            or any(runtime.listener_pids(p,include_wildcard=True) != [] for p in (8080,18441,18481,18482,18483))):
        raise StackError('An exclusive managed Watson gateway could not be verified.',409)
    _require_idle_traffic(server)


def _require_idle_traffic(server):
    c = server.request_flow.snapshot()['counters']
    if c['active'] or c['ingress'] != sum(c[k] for k in ('completed','cancelled','failed','rejected')):
        raise StackError('Gateway traffic is pending. Wait until it finishes.',409)


def _profiles(r):
    pinned, classic = r.find_model(poly.MODEL), r.find_model(CLASSIC)
    if (pinned != poly.profile() or classic not in r.base_registry['models']
            or classic.get('context') != poly.CTX or classic.get('max_output_tokens') != 10000
            or classic.get('context_verified') is not True or Path(classic['engine']).name.lower() != 'llama-server.exe'):
        raise StackError('This switch needs both stock Inkling profiles at 150,016.',409)
    return {CLASSIC:classic, poly.MODEL:pinned}


def _preflight(r, target, recovering):
    if any(not Path(target[k]).is_file() for k in ('engine','path','mmproj') if target.get(k)):
        raise StackError('Destination files are unavailable. No action taken.',503)
    if target['id'] == poly.MODEL:
        poly.launch_args(target,poly.CTX,r.backend_port,r.supervisor_generation)
        poly.verify()
    if recovering:
        r._telemetry_gate(target,startup=True)
        return
    # Do not require two models to fit at once. The normal cold gate runs
    # again after verified exit. Reject obvious pressure before release.
    snapshot = r._telemetry_gate(target)
    util = snapshot.get('gpu_utilization_percent')
    if type(util) not in (int,float) or not 0 <= util <= r.base_registry.get('resources',{}).get('maximum_startup_gpu_utilization_percent',92):
        raise StackError('GPU busy or telemetry unavailable. Current model preserved.',409)
    _project_release(r,target,snapshot)


def _project_release(r, target, snapshot):
    """Estimate one released worker. Actual startup always resamples after exit."""
    from .poly_memory import WddmProcessMemory
    row = r.record.get('native_worker') if r.record['model']==poly.MODEL else r.record
    if not row:
        raise StackError('Native worker is unverified. Current model preserved.',409)
    with WddmProcessMemory(row['pid'],identity_check=lambda:r.identify(row['pid'])==row['identity']) as meter:
        sample = meter.sample()
    reclaim = sample.get('dedicated_mib')
    if (sample.get('identity_verified') is not True or sample.get('status')!='available'
            or type(reclaim) not in (int,float) or not 0 < reclaim <= 100000):
        raise StackError('Cannot estimate the current GPU allocation. Current model preserved.',409)
    limits = resource_limits(r.base_registry['resources'],target,startup=True)
    ram = limits['minimum_available_ram_gib'] * 1024
    vram = limits['minimum_free_vram_mib'] + target['estimated_vram_mib']
    if target['id']==poly.MODEL:
        ram = max(ram,poly.COLD_RAM_MIB)
        vram = max(vram,poly.COLD_VRAM_MIB)
    # Do not count file cache, shared pages, pagefile commit or other PIDs.
    projected_ram = snapshot['available_ram_gib'] * 1024 + runtime.private_resident_mib(row)
    projected_vram = snapshot['free_vram_mib'] + reclaim
    if projected_ram < ram or projected_vram < vram:
        raise StackError(f'After release: RAM ~{projected_ram:,.0f}/{ram:,.0f}, VRAM ~{projected_vram:,.0f}/{vram:,.0f} MiB. Current model preserved.',409)


def inkling_transition(server, body):
    """One reviewed switch or exited-worker recovery. Never restart the gateway or persist overrides."""
    expected = body.get('source') if isinstance(body,dict) else None
    if (not isinstance(expected,dict) or set(body) != {'model','source'}
            or set(expected) != {'generation','model','context','instance','direct'}
            or expected['direct'] is not False or not isinstance(expected['instance'],str)
            or (expected['model'],body['model']) not in ((None,poly.MODEL),(CLASSIC,poly.MODEL),(poly.MODEL,CLASSIC))):
        raise StackError('Review an exact Classic/Unbound transition first.',400)
    recovering = expected['model'] is None
    if (recovering and (not expected['instance'].startswith('exited:') or expected['context'] is not None)
            or not recovering and (type(expected['context']) is not int or expected['context'] != poly.CTX)):
        raise StackError('Unsupported Inkling source or context.',409)
    r = server.runtime
    generation = expected['generation']
    r.acquire('load')
    try:
        _exclusive(server,generation)
        if current_source(server) != expected:
            raise StackError('Reviewed worker changed. No switch made.',409)
        profiles = _profiles(r)
        target = profiles[body['model']]
        old, child = r.record, r.child
        if old.get('profile') != profiles[expected['model'] or poly.MODEL]:
            raise StackError('The original recipe no longer matches.',409)
        if not recovering:
            r._check_health(old['profile'],poly.CTX)
            r._backend_idle()
        _preflight(r,target,recovering)
        with r.state_lock:
            _exclusive(server,generation)
            if (r.record is not old or r.child is not child or current_source(server)!=expected
                    or r._read_state('owned-model.json',None) != old):
                raise StackError('The worker or owner marker changed. No action taken.',409)
            if recovering:
                (r.state_dir/'owned-model.json').unlink()
                r.record = r.child = None
            else:
                r._stop_current()
        if (child.poll() is None or not _gone(r,old) or not _vacant(r)
                or old['model']==poly.MODEL and not _gone(r,old.get('native_worker'))):
            raise StackError('Previous worker closure not verified. No new model started.',503)
        _exclusive(server,generation)
        # A failed cold gate must not silently launch another model or retry.
        r._start(target,poly.CTX,require_listener=True)
        actual = current_source(server)
        if actual['generation'] != generation or actual['model'] != target['id'] or actual['context'] != poly.CTX:
            raise StackError('New resident not verified; inspect gateway before retrying.',503)
        r.last_error = None
        return actual
    finally:
        r.release()
