"""Pure Rich presentation for verified serving state and route intent."""

from dataclasses import dataclass
import re

from rich.cells import cell_len
from rich.console import Group
from rich.panel import Panel
from rich.text import Text
from .civilian_profiles import POLY_BACKEND, POLY_TITLE
from .resource_history import utc_timestamp

_GATEWAY, _LLAMA = 'Gateway', 'llama.cpp'
_SHARED = (_GATEWAY, 'Headroom', 'LiteLLM', _LLAMA)
_DIRECT = (_GATEWAY, _LLAMA)
_BALANCED = ('API', 'Headroom', 'LiteLLM', 'Strata')
_PRIVATE = ('Console', 'Strata')
_SHARED_ROUTES = {'headroom_litellm': _SHARED, 'direct': _DIRECT}
_NAMES = {'llama.cpp': 'Shared GGUF', 'balanced-loopback': 'Balanced', 'strata-native': 'Compact stdio', 'compact-loopback': 'Compact direct', POLY_BACKEND: POLY_TITLE}
_BASE = ('bold white on dark_blue', 'bold white on grey23', 'bold white on grey23', 'bold white on dark_blue')
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}")


def valid_model_id(model_id):
    return isinstance(model_id, str) and _MODEL_ID.fullmatch(model_id) is not None


@dataclass(frozen=True)
class ServedModel:
    """Display identity supplied by a fresh owner observation, never from the picker."""

    model_id: str
    backend: str
    context: int | None
    activity: str
    max_input: int | None = None
    max_output: int | None = None

    def matches(self, configuration):
        return (self.backend == configuration['backend_kind']
                and self.model_id == configuration['registered_model_ref']
                and self.context == configuration['context_positions'])


def render_served_models(models=(), *, headline="Unknown", detail="No fresh verified resident model",
                         gpu_hint=None, warning=None, terse=False):
    rows = []
    for resident in models:
        if not valid_model_id(resident.model_id):
            continue
        label = Text('● ', style='green', no_wrap=terse, overflow='ellipsis' if terse else 'fold')
        label.append(resident.model_id, style='bold green')
        capacity = (f"{resident.context:,} context" if type(resident.context) is int
                    and 0 < resident.context <= 1048576 else "context unknown")
        if terse and len(models) > 1:
            label.append(' · ' + capacity.replace(' context', ' ctx'), style='dim')
            rows.append(label)
            continue
        if resident.backend in _NAMES:
            label.append(' · ' + _NAMES[resident.backend], style='dim')
        if resident.max_input is not None and resident.max_output is not None:
            capacity = f"{resident.context:,} total / {resident.max_input:,} input / {resident.max_output:,} output"
        elif resident.max_output is not None:
            capacity = f"{resident.context:,} total tokens / {resident.max_output:,} output max"
        activity = ('slot ' if resident.backend in ('llama.cpp',POLY_BACKEND) and resident.activity in ('idle','busy') else '') + resident.activity
        detail_line = f"{capacity} · {activity}" if terse else f"Verified resident · {activity} · {capacity}"
        rows.extend((label, Text(detail_line, style='dim', no_wrap=terse, overflow='ellipsis' if terse else 'fold')))
    overflow = 'ellipsis' if terse else 'fold'
    if not rows:
        rows = [Text(headline, style='bold'), Text(detail, style='dim', no_wrap=terse, overflow=overflow)]
    for note in (warning, gpu_hint):
        if note:
            rows.append(Text(note, style='yellow', no_wrap=terse, overflow=overflow))
    return Panel(Group(*rows), title='Served model / current', title_align='left', padding=(0, 1),
                 border_style='green' if models else 'dim' if headline == 'Stopped' else 'yellow')


def render_served_model_banner(
    *, model_id: str | None = None, context: int | None = None,
    state: str = "unknown", fresh_verified: bool = False, busy: bool | None = None,
) -> Panel:
    """Compatibility view for callers with one independently verified owner."""
    if fresh_verified is True and state == 'stopped':
        return render_served_models(headline='Stopped', detail='No model served on this stack')
    if fresh_verified is True and state == 'running' and valid_model_id(model_id):
        activity = 'busy' if busy is True else 'idle' if busy is False else 'slot unknown'
        return render_served_models((ServedModel(model_id, '', context, activity),))
    return render_served_models()


def _chain(hops, width, hot, phase, recent=False):
    row = Text(overflow='fold')
    used = 0
    for index, hop in enumerate(hops):
        active = hop in hot
        mark = (' ●' if phase % 2 else ' ○') if active else ''
        chip = f'[{hop}{mark}]'
        size = cell_len(chip)
        if index:
            if used + 3 + size > width:
                row.append('\n')
                used = 0
                if size + 2 <= width:
                    row.append('↳ ', style='cyan' if recent else 'dim')
                    used = 2
            else:
                row.append(' → ', style='cyan' if recent else 'dim')
                used += 3
        style = ('bold black on bright_green' if phase % 2 else 'bold black on green') if active else _BASE[index]
        row.append(chip, style=style)
        used += size
    return row


def _balanced_activity(flow):
    if not isinstance(flow, dict):
        return set(), 'Verified ready owner · no activity telemetry', False
    active, native = flow.get('active'), flow.get('native_active')
    done, age = flow.get('completed'), flow.get('last_done_s')
    if (type(active) is not bool or type(native) is not bool or (native and not active)
            or type(done) is not int or done < 0 or (age is not None and
            (type(age) not in (int, float) or not 0 <= age < float('inf'))) or (age is not None and not done)):
        return set(), 'Verified ready owner · no activity telemetry', False
    if active:
        return {'API', 'Strata'} if native else {'API'}, 'Active · native request' if native else 'Active · API request', False
    if done and age is not None and age <= 3:
        return set(), 'Idle · recent completed traversal', True
    return set(), 'Verified ready owner · idle', False


def _gateway_status(flow, *, active, now, model, epoch, width):
    """Display transport, never infer GPU work or task success from a request."""
    narrow = width < 58
    if active:
        rows = flow.get('active')
        row = rows[0] if isinstance(rows,list) and len(rows)==1 and isinstance(rows[0],dict) else {}
        stage = {'load_or_validate':'checking model', 'forward_wait':'waiting for response',
                 'response_headers':'headers received','first_content':'first text','streaming':'streaming',
                 'validated':'validated'}.get(row.get('stage')) if isinstance(row.get('stage'),str) else None
        label = 'benchmark' if row.get('kind')=='benchmark' else 'inference' if row.get('kind')=='inference' else 'request'
        return ('Active · ' if narrow else 'Active · gateway ') + label + (f' · {stage}' if stage and label=='inference' else ''), False
    label = 'Idle · gateway'
    latest = flow.get('recent')
    if now and model and epoch and isinstance(latest,list):
        for row in reversed(latest[-24:]):
            if (not isinstance(row,dict) or row.get('kind')!='inference' or row.get('admitted') is not True
                    or row.get('model')!=model or row.get('worker_epoch')!=epoch
                    or row.get('outcome') not in ('completed','failed','cancelled')):
                continue
            ended = utc_timestamp(row.get('ended_at'))
            age = (now-ended).total_seconds() if ended else None
            if age is not None and 0 <= age < 5:
                label = 'Idle' if narrow else label
                return f"{label} · request {row['outcome']} {int(age)}s ago", True
            break
    counters = flow.get('counters')
    if isinstance(counters,dict) and all(type(counters.get(k)) is int and counters[k]>=0 for k in ('ingress','completed','rejected','failed','cancelled')):
        label = f"Idle · {counters['ingress']:,} posts · {counters['completed']:,} completed" if narrow else (
            f"Idle · gateway {counters['ingress']:,} posts · {counters['completed']:,} completed · {counters['rejected']:,} rejected"
            f" · {counters['failed']:,} failed · {counters['cancelled']:,} cancelled")
    return label, False


def render_route_view(
    selected_backend: str | None,
    *,
    width: int,
    observed_shared_route: str | None = None,
    shared_route_fresh_verified: bool = False,
    gateway_active: bool = False,
    activity_phase: int = 0,
    balanced_ready: bool = False,
    actual_backend: str | None = None,
    balanced_flow: dict | None = None,
    shared_flow: dict | None = None,
    shared_model=None,
    shared_epoch=None,
    now=None,
    compact_ready: bool = False,
    preview_hops: bool = True,
) -> Group:
    """Render one route; the caller owns verification and redraw timing.

    ``actual_backend`` is a verified resident backend kind, independent of the
    picker, or ``'off'`` for verified stopped. When omitted, prefer verified
    Balanced readiness or a fresh shared route. ``balanced_ready`` must attest
    a fresh owner; ``balanced_flow`` is its verified generation-matched snapshot
    {active: bool, native_active: bool, completed: int, last_done_s: float|None},
    with age in seconds at redraw. Missing activity data is not idle.
    ``shared_flow`` may be the verified shared nodes mapping or the full snapshot;
    it is used only with a fresh shared route. Only observed gateway activity
    pulses. No proxy chip claims independently observed hop activity.
    """
    observed = _SHARED_ROUTES.get(observed_shared_route) if shared_route_fresh_verified is True else None
    ready = balanced_ready is True
    actual = actual_backend
    if actual is None:
        actual = 'compact-loopback' if compact_ready is True else 'balanced-loopback' if ready else 'llama.cpp' if observed else None
    hot, recent = set(), False
    intent = selected_backend if actual is None and preview_hops else None
    if actual == POLY_BACKEND:
        # A verified resident does not prove a direct hop. Only paint the
        # configured intermediate route with fresh matching owner evidence.
        managed = observed == _SHARED
        hops = (*_SHARED[:-1], 'PolyStrata') if managed else (_GATEWAY, 'PolyStrata')
        status = 'Verified resident · intermediate route unverified'
        if managed:
            status = 'Managed route · activity unobserved'
    elif intent == POLY_BACKEND or actual == 'shared-gateway':
        hops = (_GATEWAY,) if actual == 'shared-gateway' else ()
        status = 'Shared gateway · no verified native route' if hops else 'PolyStrata · offline / unverified'
    elif actual == 'compact-loopback' or intent == 'compact-loopback':
        hops = ('API :18441', 'Strata')
        status = 'Compact direct · verified ready · activity unobserved' if compact_ready is True else 'Compact direct · offline / unverified'
    elif actual == 'balanced-loopback' or intent == 'balanced-loopback':
        hops = _BALANCED
        status = 'Offline / owner not verified' if not ready else ''
        if ready:
            hot, status, recent = _balanced_activity(balanced_flow)
        status = 'Balanced · ' + status
    elif actual == 'llama.cpp' or intent == 'llama.cpp':
        hops = observed or (_LLAMA,)
        status = 'No activity telemetry' if observed else 'Shared GGUF route unverified'
    elif actual == 'strata-native' or intent == 'strata-native':
        hops, status = _PRIVATE, 'Stdio · route activity telemetry unsupported'
    else:
        hops = ()
        status = 'Off · no served route' if actual == 'off' else 'No verified served route'
    if observed and _GATEWAY in hops and (actual != POLY_BACKEND or observed == _SHARED):
        flow = shared_flow if isinstance(shared_flow,dict) else {}
        nodes = flow.get('nodes',flow)
        gateway = nodes.get('gateway') if isinstance(nodes,dict) else None
        state = gateway.get('state') if isinstance(gateway,dict) and gateway.get('source')=='observed' else None
        if gateway_active is True or state in ('active','idle'):
            active = gateway_active is True or state=='active'
            hot = {_GATEWAY} if active else set()
            status, recent = _gateway_status(flow,active=active,now=now,model=shared_model,epoch=shared_epoch,width=width)
    row = _chain(hops, width, hot, activity_phase, recent)
    status_line = Text(status, style='green' if hot else 'cyan' if recent else 'dim')
    if selected_backend in _NAMES and actual != selected_backend:
        status_line.append(f' · Selected route preview: {_NAMES[selected_backend]}', style='dim')
        if actual in (None, 'off') and not preview_hops and selected_backend in ('balanced-loopback', 'compact-loopback', POLY_BACKEND):
            status_line.append(' · Offline / owner not verified', style='dim')
    return Group(row, status_line) if hops else Group(status_line)
