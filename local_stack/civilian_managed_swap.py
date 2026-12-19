"""Verified shared shutdown and managed swaps; never start over uncertainty."""
from dataclasses import dataclass
import json
from pathlib import Path
from . import civilian_compact_deck as compact
from .civilian_profiles import COMPACT_BACKEND, COMPACT_MODEL, COMPACT_TOTAL, POLY_MODEL, POLY_CONTEXT
from .registry import StackError
from .runtime import listener_process, process_exit_verified

NATIVE_PORTS = (8080, 18441, 18481, 18482, 18483)


@dataclass(frozen=True)
class Source:
    owner: str
    generation: str
    model: str | None
    context: int | None
    instance: str | None = None
    direct: bool = False

    def gateway_body(self):
        return {'generation':self.generation,'model':self.model,'context':self.context,
                'instance':self.instance,'direct':self.direct}


@dataclass(frozen=True)
class Target:
    owner: str
    model: str
    context: int


@dataclass(frozen=True)
class SwapPlan:
    source: Source | None
    target: Target

    @property
    def already_serving(self):
        s, t = self.source, self.target
        return bool(s and (s.owner,s.model,s.context)==(t.owner,t.model,t.context) and not s.direct)

    def describe(self):
        s, t = self.source, self.target
        def label(model, n):
            name = {'inkling2-mini-long':'Inkling Classic','inkling2-mini-v31':'Inkling V3.1',COMPACT_MODEL:'Qwen4 Daily'}.get(model, model)
            return f'{name} ({n:,})' if model else 'idle Watson stack'
        return (label(s.model,s.context) if s else 'no model serving')+' → '+label(t.model,t.context)


def compact_status():
    try:
        row = json.loads(compact._command(['status'],5).stdout)
        if not isinstance(row,dict):
            raise ValueError()
        return row
    except (OSError,ValueError,RuntimeError) as exc:
        raise StackError('Compact owner status is unverified. No swap was started.',409) from exc


def _ports_clear(life, ports):
    return not any(life.port_probe(p) or listener_process(p) is not None for p in ports)


def _observe(life):
    s = life.status()
    known = compact.observation(life.runtime_root, include_override=True)
    if known is not None:
        if s.get('state') != 'stopped' or not _ports_clear(life,(8080,18481,18482,18483)):
            raise StackError('More than one or an unverified owner is present.',409)
        capability = known.get('override') or {}
        if capability.get('available') is not True or capability.get('active_request_id') is not None:
            raise StackError('Qwen4 Daily has an active request or cannot prove it is idle. No swap was started.',409)
        return Source('compact',known['generation'],COMPACT_MODEL,COMPACT_TOTAL)
    if compact_status().get('owned') is not False or not _ports_clear(life,NATIVE_PORTS):
        raise StackError('A starting, draining, or unverified native owner prevents the swap.',409)
    if s.get('state') == 'stopped' and s.get('owned') is False:
        return None
    if s.get('state') != 'running' or s.get('owned') is not True or s.get('busy') is not False:
        raise StackError('Watson has active work or its ownership changed. No swap was started.',409)
    d = life.client.managed_swap_source()
    if (d.get('generation') != s.get('generation') or not d.get('generation') or d.get('direct') is not s.get('direct') or
            d.get('model') != s.get('active_model') or d.get('context') != s.get('context') or
            (d.get('model') is not None and (not d.get('instance') or s.get('model_ready') is not True))):
        raise StackError('The source no longer matches the verified resident.',409)
    return Source('shared', d['generation'], d.get('model'), d.get('context'),d.get('instance'),d['direct'])


def observe(life, configuration):
    backend = configuration.get('backend_kind')
    m,n,cap = (configuration.get(k) for k in ('registered_model_ref','context_positions','output_ceiling'))
    if backend == COMPACT_BACKEND and (m,n,cap) == (COMPACT_MODEL,COMPACT_TOTAL,20000):
        t = Target('compact',m,n)
    elif backend == 'llama.cpp' and isinstance(m,str) and type(n) is int:
        from .runtime import ModelRuntime
        candidates = [r for r in life._offline_models() if r['id']==m]
        if len(candidates)!=1 or n!=ModelRuntime._context(candidates[0],n) or candidates[0]['max_output_tokens']!=cap:
            raise StackError('The selected shared model, context, or output ceiling is not registered.',409)
        t = Target('shared',m,n)
    else:
        raise StackError('This selection is not a managed swap destination.',409)
    if configuration.get('decoding') or configuration.get('runtime_settings'):
        raise StackError('Custom runtime/decoding overrides are not part of this swap.',409)
    return SwapPlan(_observe(life),t)


def poly_processes(life, epoch):
    """The gateway owns the bridge handle. Also identify the native job child.

    These identities are for observation only. The Deck never signals a PID.
    """
    from .civilian_balanced_deck import _local_file
    from .request_flow import OwnedBackendMetrics
    marker = life.state_dir/'owned-model.json'
    if (life.state_dir != life.runtime_root/'.runtime/local-stack'
            or life.client.base_url != 'http://127.0.0.1:4141'):
        raise StackError('Unverified local Watson stack.',409)
    row = json.loads(_local_file(marker,65536))
    bridge = {'pid':row['pid'],'identity':row['identity']}
    native = row.get('native_worker')
    if (row.get('model') != POLY_MODEL or row.get('context') != POLY_CONTEXT or not epoch
            or OwnedBackendMetrics.resident_epoch(row) != epoch or not life._alive(bridge)
            or listener_process(18081) != bridge or not life._alive(native)
            or life.parent_of(native['pid']) != bridge['pid']
            or Path(native['identity']['executable']).name.lower() != 'strata-poly.exe'):
        raise StackError('Unbound worker changed. No action sent.',409)
    return bridge, native


def verify_poly_exit(life, processes):
    # Closing the bridge also closes its Windows Job. A response about the
    # bridge alone is not evidence that the actual GPU worker is gone.
    deadline = life.clock()+5
    while not all(process_exit_verified(entry) for entry in processes):
        if life.clock() >= deadline:
            raise StackError('Unbound worker exit unverified. Do not retry automatically.',503)
        life.sleep(.1)
    if not _ports_clear(life,(18081,)):
        raise StackError('Backend listener still present. No further action taken.',503)


def _stop_shared(life, source):
    recorded = life._record()
    if not recorded or recorded.get('generation') != source.generation or not life._alive(recorded):
        raise StackError('The reviewed Watson supervisor changed. No stop was requested.',409)
    authorized = [recorded,*recorded.get('children',[])]
    reply = None
    try:
        reply = life.client.stop_managed_source(source.gateway_body())
    except StackError as exc:
        if exc.status != 503:  # Lost response can follow success; check closure, never retry.
            raise
    if reply is not None and (reply.get('generation') != source.generation or reply.get('status') != 'stopping'):
        raise StackError('No matching Watson stop receipt; no destination was started.',409)
    deadline = life.clock()+life.stop_timeout
    while life.clock()<deadline:
        latest = life._record()
        if latest and latest.get('generation') != source.generation:
            raise StackError('Another Watson generation appeared; no destination was started.',409)
        if all(process_exit_verified(entry) for entry in authorized) and life.status().get('state')=='stopped':
            return
        life.sleep(.2)
    raise StackError('Watson shutdown could not be verified; no destination was started.',503)


def _stop_compact(life, source):
    # The generation-bound owner marker drains an exactly admitted request if it wins the race.
    compact.control(life,'stop',generation=source.generation)
    deadline=life.clock()+120
    while life.clock()<deadline:
        row=compact_status()
        if row.get('generation')!=source.generation:
            raise StackError('Compact owner generation changed; no destination was started.',409)
        if row.get('owned') is False and row.get('state')=='stopped' and process_exit_verified(row) and _ports_clear(life,(18441,)):
            return
        life.sleep(.4)
    raise StackError('Compact is still draining or its exit is unverified; no destination was started.',503)


def execute(life, plan):
    if not isinstance(plan,SwapPlan) or _observe(life)!=plan.source:
        raise StackError('The confirmed source changed. No stop was requested.',409)
    if plan.already_serving:
        return 'The selected model and context are already serving.'
    if plan.source is not None:
        (_stop_shared if plan.source.owner=='shared' else _stop_compact)(life,plan.source)
    if _observe(life) is not None:
        raise StackError('The GPU handoff is not exclusive; no destination was started.',409)
    t=plan.target
    try:
        if t.owner=='compact':
            compact.check_cold_admission()
            result=compact.control(life,'start')
            generation=result['generation']
        else:
            result=life.start_fresh(t.model,t.context,direct=False)
            generation=result['generation']
        now=_observe(life)
        if (not now or now.generation!=generation or (now.owner,now.model,now.context)!=(t.owner,t.model,t.context) or now.direct):
            raise StackError('The new model/context is not verified; check Served model before retrying.',503)
    except (OSError,KeyError,ValueError,RuntimeError) as e:
        if isinstance(e,StackError):
            raise
        raise StackError('Destination did not verify; check Served model and leave unknown owners untouched.',503) from e
    return f'Now serving {plan.describe().split(" → ",1)[1]}. Verified ready; no fallback.'
