"""Civilian Relay Deck. Navigation changes the preview, never the running workload."""
import argparse
import json
import math
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue

from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .civilian_admission import compact_session, require_memory, require_stopped
from .civilian_profiles import (BALANCED_MODEL, BALANCED_PROFILE, CATALOG, CLASSIC_PRESET, COMPACT_BACKEND,
                                COMPACT_INPUT, COMPACT_MODEL, COMPACT_OUTPUT, COMPACT_TOTAL,
                                POLY_BACKEND, POLY_CONTEXT, POLY_MODEL, POLY_OUTPUT, POLY_PROFILE, POLY_TITLE,
                                editable_contexts, configuration, deck_catalog, digest, managed_compact_catalog, preview, read_catalog)
from .civilian_monitor import ruled_trace
from .resource_history import COLORS, ResourceHistory, utc_timestamp


from .civilian_route_view import ServedModel, render_route_view, render_served_models, valid_model_id
from .civilian_graph_signal import project_series


def fresh(stamp, now):
    return stamp is not None and 0 <= (now - stamp).total_seconds() <= 6


def count(n):
    return f'{n:,}' if type(n) is int and n >= 0 else 'unavailable'


def heading(title, body):
    return Panel(body, title=Text(title), title_align='left', border_style='cyan', padding=(0, 1))


def time_ruler(cols, seconds=None):
    ruler = '└'+''.join('┴' if i % max(8, cols//4) == 0 else '─' for i in range(cols))
    if seconds is None:
        return ruler
    left = f'−{seconds:g}s'
    return left + ruler[len(left):-4] + 'now' if len(ruler) >= len(left)+5 else ruler


def _chart_label(deck, metric, now):
    label = deck.history.label(metric, now)
    measure = getattr(deck, 'gpu_measure', None)
    if metric == 'gpu' and measure and label != 'unavailable':
        label = f'{label} {measure}'
    return label


def _verified_backend_metric(flow, now):
    metric = flow.get('backend')
    if (isinstance(metric, dict) and metric.get('epoch') and metric.get('source') == 'authenticated_metrics'
            and metric.get('stale') is False and fresh(utc_timestamp(metric.get('observed_at')), now)):
        return metric
    return {}


_COMPACT_FAILURE_PHASES = {'preflight': 'during preflight', 'model': 'during model startup', 'ready': 'while serving'}
_COMPACT_FAILURE_RECENCY = 600


def _recent_compact_failure(root, now):
    """Historical receipt only. Never accept arbitrary reason text or infer a cause."""
    from .civilian_balanced_deck import PORT, _local_file
    from .civilian_compact_deck import generation_id

    path = root / '.runtime/local-compact-owner/state.json'
    try:
        stamp = path.lstat()
        when = stamp.st_mtime
        if not 0 <= now.timestamp() - when <= _COMPACT_FAILURE_RECENCY:
            return None
        row = json.loads(_local_file(path, 8192))
        after = path.lstat()
        if (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size) != (after.st_ino, after.st_mtime_ns, after.st_size):
            return None
        generation_id(row['generation'])
        if (row['state'] == 'failed' and row['model'] == COMPACT_MODEL and row['port'] == PORT
                and row.get('route') == 'direct_native' and row.get('total_context') == COMPACT_TOTAL
                and row.get('max_input_tokens') == COMPACT_INPUT and row.get('max_output_tokens') == COMPACT_OUTPUT
                and type(row.get('pid')) is int and row['pid'] > 0 and isinstance(row.get('identity'), dict)
                and row['identity'] and row.get('phase') in _COMPACT_FAILURE_PHASES):
            return row['phase'], when
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


@dataclass(frozen=True)
class _ServingView:
    models: tuple[ServedModel, ...] = ()
    shared_flow: dict | None = None
    balanced_flow: dict | None = None
    gateway: bool = False
    headline: str = 'Unknown'
    detail: str = 'No fresh verified owner'
    warning: str | None = None


def last_resort_target(status, action):
    from .civilian_last_resort_ui import Target
    from .civilian_compact_deck import override_target
    if status.get('balanced_ready') is True or status.get('direct_listener_unverified'):
        return None
    compact = status.get('compact_owner')
    if compact is not None:
        try:
            require_stopped(status)
        except RuntimeError:
            return None  # Two positive owners, or a shared state we cannot independently verify.
        return override_target(compact, action)
    if status.get('owned') is not True or status.get('running') is not True or status.get('state') != 'running':
        return None
    gw = status.get('gateway_status')
    if not isinstance(gw, dict):
        return None
    info = gw.get('override')
    generation = status.get('generation')
    if not isinstance(info,dict) or info.get('available') is not True or gw.get('supervisor_generation') != generation:
        return None
    if action=='abort' and (info.get('abort_unloads_native') is not True or not valid_model_id(gw.get('active_model'))
            or gw.get('model_ready') is not True or gw.get('busy') is not True or status.get('busy') is not True):
        return None
    request = info.get('active_request_id') if action=='abort' else None
    epoch = None
    if gw.get('active_model') == POLY_MODEL:
        # A bridge-level override alone does not identify a PolyStrata request.
        # Match the admitted inference, not a loading slot, benchmark or preview.
        epoch = gw.get('resident_epoch')
        flow = gw.get('request_flow')
        if (action!='abort' or not epoch or _poly_gateway(status) is None
                or gw.get('context')!=POLY_CONTEXT or gw.get('operation')!='inference'
                or not isinstance(flow,dict) or flow.get('generation')!=generation or flow.get('route')!='headroom_litellm'):
            return None
        active = flow.get('active')
        if (not isinstance(active,list) or len(active)!=1 or not isinstance(active[0],dict)
                or active[0].get('kind')!='inference' or active[0].get('id')!=request
                or active[0].get('model')!=POLY_MODEL or active[0].get('worker_epoch')!=epoch):
            return None
    target = Target('shared',generation,action,request,epoch)
    return target if target.valid() else None


def dispatch_last_resort(lifecycle, target):
    if target.owner == 'compact':
        from .civilian_compact_deck import override
        override(lifecycle,target)
        return 'Compact native worker and dedicated frontend verified closed. No restart.'
    if target.action == 'abort':
        from .civilian_managed_swap import poly_processes, verify_poly_exit
        processes = poly_processes(lifecycle,target.poly_epoch) if target.poly_epoch else None
        receipt = lifecycle.abort_inference(target.generation,target.request_id)
        if (receipt.get('status')=='aborted' and receipt.get('generation')==target.generation
                and receipt.get('request_id')==target.request_id and receipt.get('native_closed') is True
                and receipt.get('proxy_cancel_confirmed') is False):
            if processes:
                verify_poly_exit(lifecycle,processes)
            return 'Worker closed. S stop stack when idle. New work blocked; proxy cancellation not confirmed.'
    else:
        receipt = lifecycle.force_stop(target.generation)
        if receipt.get('status')=='stopped' and receipt.get('state')=='stopped' and receipt.get('running') is False:
            return 'Selected Watson generation verified stopped. No restart.'
    raise RuntimeError('No verified override receipt.')


@dataclass(frozen=True)
class _StopTarget:
    generation: str
    model: str | None
    context: int | None
    epoch: str | None


def _stop_target(status):
    """An idle, authenticated managed stack, independent of the picker."""
    gw = status.get('gateway_status')
    generation = status.get('generation')
    if (status.get('state')!='running' or status.get('owned') is not True or status.get('running') is not True
            or status.get('direct') is not False or status.get('compact_owner') is not None
            or status.get('balanced_ready') or status.get('direct_listener_unverified')
            or not isinstance(generation,str) or not re.fullmatch('[0-9a-f]{48}',generation)
            or not isinstance(gw,dict) or gw.get('supervisor_generation')!=generation
            or gw.get('admission_state') not in ('open','aborted') or gw.get('operation') is not None
            or status.get('busy') is not False or gw.get('busy') is not False):
        return None
    flow = gw.get('request_flow')
    if (not isinstance(flow,dict) or flow.get('generation')!=generation or flow.get('route')!='headroom_litellm'
            or flow.get('active')!=[]):
        return None
    counters = flow.get('counters')
    terminal = ('completed','cancelled','failed','rejected')
    if (not isinstance(counters,dict) or any(type(counters.get(k)) is not int or counters[k]<0
            for k in ('ingress','active',*terminal)) or counters['active']
            or counters['ingress']!=sum(counters[k] for k in terminal)):
        return None
    model,context,epoch = gw.get('active_model'),gw.get('context'),gw.get('resident_epoch')
    if model is None:
        if 'active_model' not in gw or gw.get('model_ready') is not False or context is not None or epoch is not None:
            return None
    elif (gw.get('admission_state')!='open' or not valid_model_id(model) or gw.get('model_ready') is not True
          or type(context) is not int or context<=0 or not isinstance(epoch,str) or not re.fullmatch('[0-9a-f]{16}',epoch)
          or model==POLY_MODEL and (_poly_gateway(status) is None or context!=POLY_CONTEXT)):
        return None
    return _StopTarget(generation,model,context,epoch)


def _review_stop(lifecycle, target):
    # Stopping Watson does not require the separate Compact CLI to be installed.
    from .civilian_managed_swap import NATIVE_PORTS, Source, _ports_clear
    status,stamp,_ = poll(lifecycle,sample_memory=False)
    if (not target or _stop_target(status)!=target or not _ports_clear(lifecycle,NATIVE_PORTS)
            or lifecycle.client.base_url!='http://127.0.0.1:4141'
            or lifecycle.state_dir!=lifecycle.runtime_root/'.runtime/local-stack'
            or lifecycle.registry_path!=lifecycle.runtime_root/'config/models.json'
            or Path(status['registry_path']).resolve()!=lifecycle.registry_path):
        raise RuntimeError('Stack changed or busy. No stop sent.')
    source = Source('shared',**lifecycle.client.managed_swap_source())
    if (source.generation!=target.generation or source.model!=target.model or source.context!=target.context
            or source.direct is not False or not fresh(stamp,datetime.now(timezone.utc))
            or (source.model is None and source.instance is not None)
            or (source.model is not None and (not isinstance(source.instance,str) or not re.fullmatch('[0-9a-f]{64}',source.instance)))):
        raise RuntimeError('Reviewed worker not verified. No stop sent.')
    return source


def _stop_stack(lifecycle, target, reviewed):
    from .civilian_managed_swap import _stop_shared, poly_processes, verify_poly_exit
    if _review_stop(lifecycle,target)!=reviewed:
        raise RuntimeError('Reviewed worker changed. No stop sent.')
    processes = poly_processes(lifecycle,target.epoch) if reviewed.model==POLY_MODEL else None
    # This endpoint compares the generation AND instance under the admission
    # lock. Never fall back to a plain stop, force-stop, or queued shutdown.
    _stop_shared(lifecycle,reviewed)
    if processes:
        verify_poly_exit(lifecycle,processes)
    return 'Watson stack stopped. Deck still open.'


def _poly_advertised(gateway):
    """Use only the authenticated gateway's catalog, never lifecycle offline rows."""
    models = gateway.get('models')
    if not isinstance(models, list):
        return False
    rows = [r for r in models if isinstance(r, dict) and r.get('id') == POLY_MODEL]
    if len(rows) != 1:
        return False
    row = rows[0]
    return (row.get('backend_kind') == POLY_BACKEND and type(row.get('context')) is int
            and row['context'] == POLY_CONTEXT and type(row.get('max_output_tokens')) is int
            and row['max_output_tokens'] == POLY_OUTPUT and row.get('input') == ['text', 'image'])


def _poly_gateway(status):
    gateway = status.get('gateway_status')
    generation = status.get('generation')
    if (status.get('state') != 'running' or status.get('owned') is not True or status.get('running') is not True
            or status.get('direct') is not False or status.get('compact_owner') is not None
            or status.get('balanced_ready') is True or status.get('direct_listener_unverified') is True
            or not isinstance(gateway, dict) or not isinstance(generation, str) or not generation
            or gateway.get('supervisor_generation') != generation or gateway.get('admission_state') != 'open'
            or not _poly_advertised(gateway)):
        return None
    return gateway


CLASSIC_MODEL = 'inkling2-mini-long'


def _switchable(gateway):
    if (not gateway or type(gateway.get('inkling_transition')) is not int
            or gateway.get('inkling_transition') != 1 or gateway.get('busy') is not False):
        return False
    rows = [r for r in gateway['models'] if isinstance(r,dict) and r.get('id')==CLASSIC_MODEL]
    return (len(rows)==1 and rows[0].get('context')==POLY_CONTEXT and rows[0].get('max_output_tokens')==POLY_OUTPUT
            and rows[0].get('context_verified') is True and rows[0].get('backend_kind','llama.cpp')=='llama.cpp'
            and gateway.get('active_model') in (CLASSIC_MODEL,POLY_MODEL)
            and gateway.get('context')==POLY_CONTEXT and gateway.get('model_ready') is True)


def _poly_source(lifecycle, *, switching=False):
    """Independent, read-only recheck for the exact existing canonical owner."""
    from .civilian_balanced_deck import PORT
    from .runtime import listener_process

    if lifecycle.client.base_url != 'http://127.0.0.1:4141' or (
            lifecycle.registry_path != lifecycle.runtime_root / 'config' / 'models.json') or (
            lifecycle.state_dir != lifecycle.runtime_root / '.runtime' / 'local-stack'):
        raise RuntimeError('PolyStrata requires the canonical managed gateway.')
    status = lifecycle.status()
    gateway = _poly_gateway(status)
    if (gateway is None or status.get('registry_path') is None or
            Path(status['registry_path']).resolve() != lifecycle.registry_path or
            lifecycle.port_probe(PORT) or listener_process(PORT) is not None):
        raise RuntimeError('No verified exclusive gateway advertising the pinned PolyStrata route.')
    source = lifecycle.client.managed_swap_source()
    if (not isinstance(source, dict) or set(source) != {'generation','model','context','instance','direct'}
            or source['generation'] != status['generation'] or source['direct'] is not False
            or 'active_model' not in gateway or source['model'] != gateway['active_model']
            or 'context' not in gateway or source['context'] != gateway['context']):
        raise RuntimeError('Gateway source changed; no action sent.')
    if switching and (status.get('busy') is not False or not _switchable(gateway)):
        raise RuntimeError('Wait for a verified idle 150,016 Inkling worker before switching.')
    if source['model'] == POLY_MODEL and source['context'] == POLY_CONTEXT and gateway.get('model_ready') is True and (
            isinstance(source['instance'], str) and source['instance']):
        return source
    if (_switchable(gateway) and source['model']==CLASSIC_MODEL and status.get('busy') is False
            and isinstance(source['instance'],str) and source['instance']):
        return source
    exited = (gateway.get('inkling_transition')==1 and isinstance(source['instance'],str)
              and source['instance'].startswith('exited:'))
    if (source['model'] is not None or source['context'] is not None or (source['instance'] is not None and not exited)
            or gateway.get('model_ready') is not False or status.get('busy') is not False or gateway.get('busy') is not False):
        raise RuntimeError('Use an idle empty gateway or stock Classic at 150,016. No action sent.')
    return source


def _poly_load(lifecycle, reviewed, target=POLY_MODEL):
    """Recheck a confirmed operation. Never use generic Load or restart a supervisor."""
    pairs = ((None,POLY_MODEL),(CLASSIC_MODEL,POLY_MODEL),(POLY_MODEL,CLASSIC_MODEL))
    if (reviewed['model'],target) not in pairs or _poly_source(lifecycle,switching=reviewed['model'] is not None) != reviewed:
        raise RuntimeError('Reviewed owner changed; no load sent.')
    if reviewed['instance'] is None:
        lifecycle.client.load_fresh(POLY_MODEL, POLY_CONTEXT, reviewed['generation'])
        receipt = None
    else:
        receipt = lifecycle.client.inkling_transition(reviewed,target)
    actual = _poly_source(lifecycle)
    if (actual['generation'] != reviewed['generation'] or actual['model'] != target
            or reviewed['instance'] is not None and receipt != actual):
        raise RuntimeError('Load not verified; check owner status before manually retrying.')
    title = POLY_TITLE if target==POLY_MODEL else 'Inkling Classic'
    return f'{title} ready · exact managed owner verified.'


class RelayDeck:
    def __init__(self, catalog, profile='watson', preset=None, repository=None, *, catalog_path=CATALOG, personal=None):
        self.personal = personal
        self.catalog_path = Path(catalog_path).resolve()
        self.catalog = catalog  # Raw catalog stays the source for personal saves.
        self.view_catalog = managed_compact_catalog(deck_catalog(catalog) if personal is not None else catalog)
        self.repository = repository
        self.choices = [p for p in self.view_catalog['profiles'] if p.get('repository_id') in (None, repository)]
        self.presets = {p['preset_id']: p for p in self.view_catalog['presets']}
        self.selection = preview(self.view_catalog, profile, preset, repository=repository)
        # Personal is a save mode, not a different backend. Cache the trusted
        # recipe, not an authorization decision, so redraws never read files.
        self._stock = {p['preset_id']:p for p in read_catalog(CATALOG)['presets'] if p['preset_id'] in (POLY_MODEL,CLASSIC_PRESET)}
        self._catalog_source_ok = self._trusted_catalog()
        self.status = {}
        self.poll_started = None
        self.history = ResourceHistory(max_points=256, window_seconds=20, fresh_seconds=2.5)
        self.gpu_measure = ''
        self.graph_focus = False
        self.graph_metric = None
        self.graph_mode = 'smooth'
        self.show_keys = False
        self.context_input = None
        self.pending = None
        self.notice = ''
        self.system_sample = None
        self.evidence_rows = None
        self.comparison = None

    @property
    def profile(self):
        return next(p for p in self.choices if p['profile_id'] == self.selection['profile_id'])

    def _trusted_catalog(self):
        from .civilian_personal import PersonalCatalog
        if self.catalog_path == CATALOG.resolve():
            return True
        if not isinstance(self.personal,PersonalCatalog) or self.personal.seed != CATALOG.resolve():
            return False
        current = self.personal.latest()
        return (not current.is_symlink() and current.resolve() == self.catalog_path
                and self.catalog_path.parent == self.personal.directory.resolve())

    def _stock_inkling(self, *, recheck=False):
        pid = self.selection['preset_id']
        stock = self._stock.get(pid)
        return (self._catalog_source_ok and (not recheck or self._trusted_catalog())
                and self.profile['profile_id'] == POLY_PROFILE and stock is not None and self.presets.get(pid)==stock
                and self.selection['requested_configuration'] == configuration(stock)
                and 'require' not in self.selection['preferences']['criteria'].values())

    def _contexts(self):
        pid = self.selection['preset_id']
        return editable_contexts(pid,self.presets[pid])

    def _edit_context(self,key):
        if key == 'escape' or (key == 'enter' and not self.context_input):
            self.context_input = None
            self.notice = 'Context unchanged.'
        elif key in ('\b','\x7f','backspace'):
            self.context_input = self.context_input[:-1]
        elif key == 'enter':
            raw, self.context_input = self.context_input, None
            if not re.fullmatch(r'[1-9][0-9]{5}|[1-9][0-9]{2},[0-9]{3}',raw):
                self.notice = 'Invalid number. C to edit again.'
                return
            value = int(raw.replace(',',''))
            if value not in self._contexts():
                self.notice = 'Unsupported size. C shows valid sizes.'
                return
            self.selection = preview(self.view_catalog,self.profile['profile_id'],self.selection['preset_id'],
                                     repository=self.repository,context=value)
            self.notice = f'{value:,} preview · Enter to review'
        elif key is not None:
            # Never silently truncate a mistyped size or reinterpret text as a shortcut.
            if len(self.context_input)<8:
                self.context_input += key if key in '0123456789,' else '!'

    def key(self, key, now=None):
        now = now or datetime.now(timezone.utc)
        if self.context_input is not None:
            self._edit_context(key)
            return
        if self.show_keys or key=='?':
            self.pending = None
            if key in ('?','escape'):
                self.show_keys = not self.show_keys
            return
        if key == 't':
            self.pending = None
            self.graph_mode = 'raw' if self.graph_mode=='smooth' else 'smooth'
            return
        if key == 'g':
            self.pending = None
            self.graph_focus = not self.graph_focus
            return
        if self.graph_focus:
            if key in ('0','1','2','3','4'):
                self.graph_metric = (None,'cpu','gpu','ram','vram')[int(key)]
            if key == 'z':
                spans = (20, 60, 120)
                self.history.window_seconds = spans[(spans.index(self.history.window_seconds)+1) % len(spans)]
            return
        if key == 'n' and self.pending is not None:
            self.pending = None
            self.notice = 'Cancelled. No model was started or sent to the background.'
            return
        if key in ('a','s') and self._shared_keys():
            self.pending = None
            if not fresh(self.poll_started,now):
                self.notice = 'Wait for fresh Watson status.'
                return
            if key == 'a':
                target = last_resort_target(self.status,'abort')
                if target and target.owner=='shared':
                    return 'last-resort-abort'
                self.notice = 'No verified request to abort.'
            elif _stop_target(self.status):
                return 'review-stack-stop'
            elif self._gateway().get('busy') is True:
                self.notice = 'Stack busy. Stop not queued.'
            else:
                self.notice = 'Stop needs a verified idle stack.'
            return
        if key in ('x','f'):
            self.pending = None
            action = 'abort' if key == 'x' else 'force-stop'
            if fresh(self.poll_started,now) and last_resort_target(self.status,action):
                return 'last-resort-'+action
            self.notice = 'Last resort unavailable: no verified served owner supports this action.'
            return
        if key == 'l':
            self._select_live(now)
            return
        if key == 'c':
            self.pending = self.comparison = self.evidence_rows = None
            if self._contexts():
                self.context_input = ''
                self.notice = ''
            elif self.selection['preset_id']==POLY_MODEL:
                self.notice = 'Unbound fixed at 150,016 · ↓ Classic + C'
            else:
                self.notice = 'No alternate context for this preset.'
            return
        if self.selection['requested_configuration']['backend_kind'] == POLY_BACKEND and key in ('enter','m','b','w','v','y'):
            self.pending = None
            if key != 'enter':
                self.notice = 'Use Enter to review Load or a stock Classic switch.'
                return
            if self.comparison is not None:
                return
            if not self._stock_inkling(recheck=True):
                self.notice = 'Use the unmodified Watson preset without required fit constraints. No action sent.'
                return
            if not fresh(self.poll_started,now) or _poly_gateway(self.status) is None:
                self.notice = 'PolyStrata offline or unverified · wait for an authenticated managed gateway to advertise it.'
                return
            gateway = self._gateway()
            if gateway.get('busy') is not False and gateway.get('active_model') != POLY_MODEL:
                self.notice = 'Gateway busy. Wait for the current operation to finish.'
                return
            if gateway.get('active_model') not in (None,POLY_MODEL) and not _switchable(gateway):
                self.notice = 'Switch requires idle stock Classic at 150,016 and an updated gateway.'
                return
            return 'poly-review-load'
        if self.selection['requested_configuration']['backend_kind'] == COMPACT_BACKEND and key in ('enter','s','m','a','b','w','v','y'):
            self.pending = None
            if key == 'enter':
                return 'compact-start'
            if key == 's':
                return 'compact-stop'
            self.notice = 'Use Enter to review start or S to review stop; no private-console shortcut.'
            return
        if self.selection['requested_configuration']['backend_kind'] == 'balanced-loopback' and key in ('enter','m','a','b','s','w','v','y'):
            self.pending = None
            self.notice = 'Balanced uses only the manually started owner. Enter opens one text test; no service starts here.'
            if key == 'enter':
                return 'balanced-query'
            return
        if key == 's':
            self.pending = self.comparison = self.evidence_rows = None
            try:
                compact_session(self.selection)
                if self._gateway().get('active_model') == POLY_MODEL:
                    raise RuntimeError('From Unbound, use Enter on Watson → Classic 150,016.')
                if not fresh(self.poll_started,now) or not self._gateway() or self.status.get('busy') is not False:
                    raise RuntimeError('No fresh idle shared source. Use Enter only if the stack is already stopped.')
                self.notice = 'Opening switch review; no release until you type SWITCH.'
                return digest('switch-preview',self.selection)
            except (RuntimeError,ValueError) as exc:
                self.notice = f'Switch review refused: {exc}'
                return
        if key == 'enter' and self.selection['requested_configuration']['backend_kind'] == 'llama.cpp':
            self.pending = None
            if self.comparison is not None:
                return
            cfg = self.selection['requested_configuration']
            if cfg['decoding'] or cfg['runtime_settings'] or any(v=='require' for v in self.selection['preferences']['criteria'].values()):
                self.notice = 'Original stack controls cannot bind custom settings or required fit. No action taken.'
                return
            if not fresh(self.poll_started,now):
                self.notice = 'Wait for a fresh registry poll before reviewing the managed switch.'
                return
            if self._gateway().get('active_model')==POLY_MODEL:
                if self._stock_inkling(recheck=True) and _switchable(_poly_gateway(self.status)):
                    return 'poly-review-classic'
                self.notice = 'From Unbound, select Watson → stock Classic 150,016 on an idle updated gateway.'
                return
            return 'open-shared-controls'  # Internal token for a shared destination, not an implicit launch.
        if key in ('enter', 'm', 'a', 'b', 'w', 'y'):
            if self.comparison is not None:
                return  # Historical comparison has no start/confirmation controls.
            if key == 'y' and self.pending is None:
                return
            old, self.pending = self.pending, None
            try:
                from .civilian_onboarding import approval, depth_plan
                from .civilian_measure import measurement_action
                action = old[2] if key == 'y' else {'m':measurement_action(self.selection),'enter':'confirmation','a':'fit','b':'exact','w':'background-check'}[key]
                onboarding = action in ('fit','exact')
                compact_session(self.selection,qualifying=onboarding or action=='measure-trays-v1')
                if action=='background-check' and self.selection['requested_configuration']['vision_mode']!='off':
                    raise ValueError('The detached DSH check requires stock Compact text.')
                stages = depth_plan(self.selection,action) if onboarding else []
                if not fresh(self.poll_started, now):
                    raise RuntimeError('No fresh host poll.')
                require_stopped(self.status)
                if not self.system_sample:
                    raise RuntimeError('No host memory observation.')
                stamp, values = self.system_sample
                ram = values.get('available_ram_gib')
                require_memory({'at':stamp.timestamp(),'ram_mib':ram*1024 if type(ram) in (int,float) else None,
                                'vram_mib':values.get('free_vram_mib')}, startup=True, now=now.timestamp())
                identity = approval(self.selection,action) if onboarding else digest(action,self.selection)
                if key == 'y':
                    if old[0] != identity or not 0 <= (now-old[1]).total_seconds() <= 20:
                        raise RuntimeError('Confirmation changed or expired.')
                    self.notice = 'Rechecking host reservation and physical memory.'
                    return identity
                self.pending = identity, now, action
                verb = 'Measure one synthetic text trial for' if action == 'measurement' else 'Start private console for'
                if action == 'background-check':
                    verb = 'Start detached 15-minute Compact owner for fixed DSH checks only:'
                if action == 'measure-trays-v1':
                    verb = f"Measure two cold CPU-image trials, {self.selection['requested_configuration']['output_ceiling']:,} output ceiling each for"
                if onboarding:
                    cap = self.selection['requested_configuration']['output_ceiling']
                    verb = f"{action}: cold text depths {stages}, {cap:,} output ceiling each for"
                self.notice = f"{verb} {self.selection['preset_id']}? Y confirm · N cancel"
            except (RuntimeError, ValueError) as exc:
                self.notice = f'Refused: {exc}'
            return
        self.pending = None
        self.notice = ''
        profile = self.profile
        preset_id = self.selection['preset_id']
        if key in ('left', 'right'):
            index = self.choices.index(profile) + (1 if key == 'right' else -1)
            profile = self.choices[index % len(self.choices)]
            preset_id = None
        elif key in ('up', 'down'):
            members = profile['preset_ids']
            index = members.index(preset_id) + (1 if key == 'down' else -1)
            preset_id = members[index % len(members)]
        else:
            return
        self.selection = preview(self.view_catalog, profile['profile_id'], preset_id, repository=self.repository)
        self.evidence_rows = None
        self.comparison = None

    def compare(self, store, host_probe, *, depth_trials=False):
        from .civilian_comparison import compare
        self.pending = None
        self.notice = ''
        self.evidence_rows = None
        if self.comparison is not None:
            self.comparison = None
            return
        self.comparison = compare(self.catalog,self.profile['profile_id'],host_probe(),store.native_rows,
                                  preset_id=self.selection['preset_id'],repository=self.repository,depth_trials=depth_trials)

    def check_handoff(self, lifecycle):
        from .registry import StackError
        self.pending = self.comparison = self.evidence_rows = None
        try:
            source = lifecycle.handoff_source()
            self.notice = (f"Source verified: {source['model']} at {source['context']:,} positions · {source['route']}. "
                           'Read-only check; no stop or launch requested.')
        except StackError as exc:
            self.notice = ('Guarded handoff unavailable on this gateway; no legacy stop attempted.' if exc.status in (404,501)
                           else f'Handoff preflight refused ({exc.status}); no stop or launch requested.')

    def show_history(self, store):
        self.pending = None
        self.notice = ''
        self.comparison = None
        try:
            self.evidence_rows = store.recent_native(self.selection) if self.evidence_rows is None else None
        except (KeyError, ValueError, OSError, TypeError):
            self.evidence_rows = None
            self.notice = 'Receipt could not be verified; history withheld.'

    def observe_host(self, sample, now):
        # Display only. Never refresh the control-plane timestamp or admission sample.
        self.gpu_measure = sample[1].get('gpu_measure','') if sample else ''
        self.history.observe({}, connected=False, system_sample=sample, now=now)

    def observe(self, status, poll_started, *, system_sample=None, now=None, graph=True):
        self.poll_started = poll_started
        self.status = status
        self.system_sample = system_sample
        gw = self._gateway()
        if graph:
            self.gpu_measure=(system_sample[1].get('gpu_measure','') if system_sample and not gw else '')
            self.history.observe(gw, connected=bool(gw), system_sample=system_sample, now=now or poll_started)

    def _gateway(self):
        s = self.status
        g = s.get('gateway_status')
        generation = s.get('generation')
        if (s.get('owned') is True and s.get('running') is True and s.get('state') == 'running'
                and isinstance(generation, str) and generation and isinstance(g, dict)
                and g.get('supervisor_generation') == generation):
            return g
        return {}

    def _balanced_flow(self, now):
        flow = self.status.get('balanced_flow')
        if not isinstance(flow, dict):
            return None
        stamp = flow.get('observed_at')
        if type(stamp) not in (int, float) or not 0 <= now.timestamp() - stamp <= 6:
            return None
        age = flow.get('last_done_s')
        if type(age) in (int, float):
            return {**flow, 'last_done_s': age + (now - self.poll_started).total_seconds()}
        return flow

    def _serving(self, now):
        """Return verified residents, route evidence and a no-resident explanation."""
        if not fresh(self.poll_started, now):
            detail = 'Owner poll stale · last model withheld' if self.poll_started else 'Awaiting first owner poll'
            return _ServingView(detail=detail)

        s = self.status
        gw = self._gateway()
        flow = gw.get('request_flow')
        if not (isinstance(flow, dict) and flow.get('generation') == gw['supervisor_generation']
                and fresh(utc_timestamp(flow.get('observed_at')), now)):
            flow = {}
        metric = flow.get('backend')
        if isinstance(metric,dict) and ('resident_epoch' in gw and metric.get('epoch') != gw['resident_epoch']):
            flow = {**flow, 'backend':{}}
        owners = []
        compact = s.get('compact_owner')
        compact_ready = (isinstance(compact, dict) and bool(compact.get('generation'))
                         and compact.get('context') == COMPACT_TOTAL
                         and compact.get('max_input_tokens') == COMPACT_INPUT
                         and compact.get('max_output_tokens') == COMPACT_OUTPUT)
        balanced_ready = s.get('balanced_ready') is True
        direct_conflict = compact_ready and balanced_ready  # Both use :18441; never guess across a handover.
        balanced_flow = self._balanced_flow(now) if balanced_ready and not direct_conflict else None
        if compact_ready and not direct_conflict:
            owners.append(ServedModel(COMPACT_MODEL, COMPACT_BACKEND, COMPACT_TOTAL, 'activity unobserved',
                                     COMPACT_INPUT, COMPACT_OUTPUT))
        if balanced_ready and not direct_conflict:
            active = balanced_flow.get('active') if balanced_flow else None
            activity = 'busy' if active is True else 'idle' if active is False else 'activity unobserved'
            owners.append(ServedModel(BALANCED_MODEL, 'balanced-loopback', 8192, activity, max_output=256))

        model, context = gw.get('active_model'), gw.get('context')
        # Old gateways may publish an identity before the backend is ready. A
        # metrics sample without model/context can prove a process, not this alias.
        metric = _verified_backend_metric(flow, now)
        legacy_ready = ('model_ready' not in gw and metric.get('model') == model
                        and metric.get('context') == context and bool(metric))
        if model == POLY_MODEL:
            if (_poly_advertised(gw) and s.get('direct') is False and gw.get('model_ready') is True
                    and context == POLY_CONTEXT and s.get('compact_owner') is None and not balanced_ready
                    and s.get('direct_listener_unverified') is not True):
                busy = gw.get('busy')
                activity = 'busy' if busy is True else 'idle' if busy is False else 'slot unknown'
                owners.append(ServedModel(POLY_MODEL, POLY_BACKEND, POLY_CONTEXT, activity, max_output=POLY_OUTPUT))
        elif valid_model_id(model) and (gw.get('model_ready') is True or legacy_ready):
            busy = gw.get('busy', s.get('busy'))
            activity = 'busy' if busy is True else 'idle' if busy is False else 'slot unknown'
            owners.append(ServedModel(model, 'llama.cpp', context, activity))

        headline, detail = 'Unknown', 'No fresh verified owner · do not assume the GPU is free'
        if direct_conflict:
            detail = 'Conflicting owner receipts on :18441 · Direct ownership unverified'
        elif s.get('direct_listener_unverified') is True:
            detail = 'Listener on :18441 · Direct ownership unverified'
        elif gw:
            if gw.get('admission_state')=='aborted' and model is None:
                headline = 'Aborted · new work blocked'
                detail = 'Wait for handler release' if gw.get('busy') else 'S stop stack before restarting'
            elif model is not None:
                detail = 'Shared gateway verified · model readiness unverified'
            else:
                headline, detail = 'No verified model', 'Shared gateway online · no ready resident reported'
        elif s.get('owned') is True and s.get('state') in ('starting', 'stopping'):
            detail = f"Shared stack {s['state']} · model readiness unverified"
        else:
            try:
                require_stopped(s)
            except RuntimeError:
                pass
            else:
                headline, detail = 'Stopped', 'Shared stack offline · no verified Direct owner'
        warning = detail if owners and (direct_conflict or s.get('direct_listener_unverified') is True) else None
        failure = s.get('compact_failure')
        if not compact_ready and isinstance(failure, tuple) and len(failure) == 2:
            phase, at = failure
            if (isinstance(phase, str) and phase in _COMPACT_FAILURE_PHASES and type(at) in (float, int)
                    and 0 <= now.timestamp() - at <= _COMPACT_FAILURE_RECENCY):
                warning = f'Last Compact attempt failed {_COMPACT_FAILURE_PHASES[phase]} · cause unverified'
        return _ServingView(tuple(owners), flow, balanced_flow, bool(gw), headline, detail, warning)

    def _gpu_hint(self, now):
        sample = self.history.latest(now)
        if sample is None:
            return None
        gpu, vram = sample.percentages['gpu'], sample.used_gib['vram']
        if gpu is not None and gpu > 0:
            return f'GPU {round(gpu, 1):g}% busy · host only; model owner unverified'
        if vram is not None and vram > 0:
            return f'{vram:.2f} GiB VRAM allocated · host only; model owner unverified'
        return None

    def _path(self, now, width, *, compact=False, serving=None):
        observed = serving or self._serving(now)
        flow = observed.shared_flow or {}
        selected = self.selection['requested_configuration']['backend_kind']
        actual = [r.backend for r in observed.models]
        shared = next((r for r in observed.models if r.backend in ('llama.cpp',POLY_BACKEND)),None)
        if observed.gateway and not any(r in actual for r in ('llama.cpp', POLY_BACKEND)):
            gateway = self._gateway()
            actual.append('shared-gateway' if gateway.get('active_model') == POLY_MODEL or _poly_advertised(gateway)
                          else 'llama.cpp')  # Legacy gateways can be online without a ready model.
        if not actual:
            actual = ['off' if observed.headline == 'Stopped' else None]
        preview = selected if selected not in actual else None
        routes = [render_route_view(preview if i == 0 else None, width=max(12, width-4), actual_backend=backend,
                                   balanced_ready=backend == 'balanced-loopback', compact_ready=backend == COMPACT_BACKEND,
                                   balanced_flow=observed.balanced_flow, observed_shared_route=flow.get('route'),
                                    shared_route_fresh_verified=bool(flow), shared_flow=flow,
                                    shared_model=shared.model_id if shared else None,
                                    shared_epoch=self._gateway().get('resident_epoch'),now=now,
                                   activity_phase=int(now.timestamp()*4), preview_hops=False)
                  for i, backend in enumerate(actual)]
        metric = _verified_backend_metric(flow, now)
        if metric and ('llama.cpp' in actual or POLY_BACKEND in actual) and not compact:
            engine = 'PolyStrata' if POLY_BACKEND in actual else 'llama.cpp'
            routes.append(Text(f"{engine} process · {metric.get('state','unknown')} · "
                               f"{count(metric.get('generated_tokens_total'))} tokens total", style='dim'))
        terse = compact and width < 68
        banner = render_served_models(observed.models, headline=observed.headline, detail=observed.detail,
                                      gpu_hint=self._gpu_hint(now) if not observed.models else None,
                                      warning=observed.warning, terse=terse)
        if compact and width < 62:
            if not observed.models and not observed.gateway:
                return Group(banner)  # No actual hops; the selected preset stays visible separately.
            brief = []
            for route in routes:
                lines = route.renderables
                if terse and len(routes)>1:
                    # Two owners at 40×16 leave one row each. Prefer gateway
                    # activity over the static route when we have both.
                    lines = lines[-1:] if flow and lines[0].plain.startswith('[Gateway') else lines[:1]
                for line in lines:
                    brief.append(Text(line.plain.replace('\n↳ ', ' → '), style=line.style,
                                      no_wrap=True, overflow='ellipsis'))
            return Group(banner, *brief)
        return Group(banner, heading('01 / REQUEST PATH', Group(*routes)))

    def _select_live(self, now):
        """Jump to the current model/context's catalog entry; never load or stop it."""
        self.pending = self.comparison = self.evidence_rows = None
        live = self._serving(now).models
        if not live:
            self.notice = 'No fresh verified model to select.'
            return
        if any(model.matches(self.selection['requested_configuration']) for model in live):
            self.notice = 'Selected model and context already match a verified resident.'
            return
        choices = [self.profile, *(profile for profile in self.choices if profile != self.profile)]
        for profile in choices:
            ids = [profile['default_preset_id'], *profile['preset_ids']]
            for preset_id in dict.fromkeys(ids):
                preset = self.presets[preset_id]
                choices = editable_contexts(preset_id,preset)
                for context in ([m.context for m in live if m.context in choices] if choices else (None,)):
                    cfg = preset if context is None else {**preset, 'context_positions': context}
                    if any(model.matches(cfg) for model in live):
                        self.selection = preview(self.view_catalog, profile['profile_id'], preset_id,
                                                 repository=self.repository, context=context)
                        self.notice = 'Selected live model and context for preview only. Nothing was changed.'
                        return
        self.notice = 'No catalog preset matches the live model and context. Selection unchanged.'

    def _selection_line(self, live, *, compact=False):
        selection = self.selection
        cfg = selection['requested_configuration']
        selected = Text('Selected preset: ', style='dim', no_wrap=compact, overflow='ellipsis')
        if any(model.matches(cfg) for model in live):
            selected.append('● LIVE ', style='bold green')
        selected.append(self.presets[selection['preset_id']]['title'], style='bold cyan')
        if not compact:
            selected.append(f" · {cfg['registered_model_ref']} · {cfg['context_positions']:,} ctx · preview only", style='dim')
        elif self._contexts():
            selected.append(f" · {cfg['context_positions']:,} ctx", style='dim')
        return selected

    def _shared_keys(self):
        return self.selection['requested_configuration']['backend_kind'] in ('llama.cpp',POLY_BACKEND)

    def _title(self,width,now):
        label = 'WATSON  /  RELAY DECK' + (' · PERSONAL' if self.personal else '')
        if not self._shared_keys():
            return Text(label,style='bold bright_cyan')
        # Notices replace the footer and small terminals truncate its tail.
        # Keep the two operator keys in one persistent row in both modes.
        if width < 68:
            label = 'PERSONAL' if self.personal else 'WATSON'
        title = Text(label,style='bold bright_cyan',no_wrap=True,overflow='ellipsis')
        current = fresh(self.poll_started,now)
        gw = self._gateway() if current else {}
        abort = last_resort_target(self.status,'abort') if gw else None
        stop = _stop_target(self.status) if gw else None
        idle = gw.get('busy') is False
        title.append('  A abort' + ('' if abort else ' (idle)' if idle else ' —'),style='bold yellow' if abort else 'dim')
        title.append('  S stop stack' if stop else '  S stop (busy)' if gw.get('busy') is True else '  S stop —',
                     style='bold white' if stop else 'dim')
        return title

    def _actions(self, serving, *, compact=False, now=None):
        backend = self.selection['requested_configuration']['backend_kind']
        live = serving.models
        ready = any(model.backend == backend for model in live)
        if self._gateway().get('active_model')==POLY_MODEL and backend in ('llama.cpp',COMPACT_BACKEND):
            selected = ('Enter review SWITCH to Classic' if now and fresh(self.poll_started,now)
                        and self._stock_inkling() and _switchable(_poly_gateway(self.status))
                        else 'From Unbound: idle Watson Classic 150,016 only')
        elif backend == COMPACT_BACKEND:
            selected = 'Enter review managed switch' + ('   S review graceful drain' if ready else '')
        elif backend == POLY_BACKEND:
            gateway = _poly_gateway(self.status) if now is not None and fresh(self.poll_started,now) else None
            if ready:
                selected = 'Already serving' + (' · select Classic to review SWITCH' if _switchable(gateway) else '')
            elif not self._stock_inkling():
                selected = 'Preview only · use the unmodified Watson preset without required fit constraints'
            elif _switchable(gateway):
                selected = 'Enter review SWITCH from Classic'
            elif gateway and gateway.get('active_model') is None and gateway.get('busy') is False:
                selected = 'Enter review Load · existing empty managed gateway only'
            else:
                selected = 'Offline, occupied or not verified for Load'
        elif backend == 'balanced-loopback':
            selected = 'Enter test (no startup)' if ready else 'Offline · start with -BalancedServe outside Deck'
        elif backend == 'llama.cpp':
            selected = 'Enter review managed switch'
        else:
            selected = 'Enter review console'
            if any(model.backend == 'llama.cpp' and model.activity == 'idle' for model in live):
                selected += '   S review switch'
        if now is not None and fresh(self.poll_started,now):
            for key, action in (('X','abort'),('F','force-stop')):
                if last_resort_target(self.status,action):
                    selected = f'{key} review {action}   ' + selected
        return selected

    def _legend(self,width):
        backend = self.selection['requested_configuration']['backend_kind']
        enter = 'Enter review' if backend!='balanced-loopback' else 'Enter test'
        first = f'←→ profile ↑↓ preset {enter}'
        context = 'C context' if self._contexts() else 'C context fixed'
        second = ('C context' if width<49 else context) + ' L live G graphs Q detach'
        if width<42:
            first = '←→ profile ↑↓ preset C context ? keys'
            second = f'{enter} L live G graphs Q detach'
        else:
            first += '  ? keys'
        if width >= 100:
            second += '  T mode'
            if self.personal and self.profile['profile_id']!=BALANCED_PROFILE and width>=112:
                second += '  P edit'
        legend = Text(no_wrap=True,overflow='ellipsis')
        for line in (first,second):
            if legend.plain:
                legend.append('   ' if width>=len(first)+len(second)+4 else '\n')
            for chunk in re.split(r'(←→|↑↓|Enter|\?|\b[A-Z]\b)',line):
                legend.append(chunk,style='bold bright_cyan' if chunk in ('←→','↑↓','Enter','?','C','L','G','Q','T','P') else 'white')
        return legend

    def _key_help(self):
        cfg = self.selection['requested_configuration']
        lines = ['← →  Change profile', '↑ ↓  Select a preset', 'L    Select the live model and context',
                 'Enter  Review the selected action', 'G    Host graphs / return', 'T    Switch chart mode']
        if self._shared_keys():
            lines += ['A/X  Abort active inference: ABORT', '     Unloads worker; blocks new work.',
                      'S    Stop idle Watson stack: STOP', '     Closes gateway for all clients.']
            if self._gateway().get('active_model')!=POLY_MODEL and last_resort_target(self.status,'force-stop'):
                lines.append('F    Emergency only: FORCE STOP')
        elif cfg['backend_kind']==COMPACT_BACKEND:
            lines += ['S    Review Compact drain', 'X/F  Abort / force if verified']
        elif cfg['backend_kind']=='strata-native':
            lines += ['A/B  Find fit / try exact', 'M/E  Measure / history', 'R/D  Rank / depth trials',
                      'H/S  Check handoff / review switch', 'W/V  Background / detached owner']
        lines.append('C    Type context · Enter previews' if self._contexts() else f"C    Fixed context: {cfg['context_positions']:,}")
        if self.personal and self.profile['profile_id']!=BALANCED_PROFILE:
            lines.append('P    Edit Personal profile')
        return Group(Text('RELAY DECK  /  KEYS',style='bold cyan'),*(Text(line,no_wrap=True) for line in lines),
                     Text('? / Esc return    Q detach',style='bold bright_cyan'))

    def _context_editor(self):
        choices = self._contexts()
        limits = (f'{choices[0]:,}–{choices[-1]:,} · step {choices.step}' if isinstance(choices,range)
                  else ' / '.join(f'{c:,}' for c in choices))
        cfg = self.selection['requested_configuration']
        return Group(Text('RELAY DECK  /  EDIT CONTEXT',style='bold bright_cyan'),
                     Text(self.presets[self.selection['preset_id']]['title'],style='bold'),
                     Text(f"Current preview: {cfg['context_positions']:,} total"),
                     Text(f"Output ceiling: {cfg['output_ceiling']:,}"),
                     Text('Allowed total positions:',style='dim'),Text(limits,style='bold cyan'),
                     Text(f'Context > {self.context_input}▏',style='bold yellow'),
                     Text('Enter preview  Esc cancel  ⌫ erase'),
                     Text('No load until separate review.',style='dim'))

    def _shelf(self, width, live):
        profile = self.profile
        listing = Table.grid(padding=(0,1)); listing.add_column(); listing.add_column(); listing.add_column(justify='right')
        for pid in profile['preset_ids']:
            p = self.presets[pid]
            active = any(model.matches(p) for model in live)
            tags = Text('● LIVE' if active else '', style='bold green')
            if pid == profile['default_preset_id']:
                tags.append(' · default' if active else 'default', style='dim')
            listing.add_row('›' if pid == self.selection['preset_id'] else '',
                            Text(p['title'], style='bold green' if active else ''), tags)
        catalog = heading('03 / ' + profile['name'], listing)
        selection = self.selection; cfg = selection['requested_configuration']
        preferences = selection['preferences']; modes = preferences['criteria']
        detail = heading('04 / PRESET · preview only', Group(Text(self.presets[selection['preset_id']]['title'], style='bold'),
                Text(f"{('PolyStrata' if cfg['backend_kind'] == POLY_BACKEND else cfg['backend_kind'])} · vision {cfg['vision_mode']}"),
            Text(f"Parameters: context {cfg['context_positions']:,} tokens · output cap {cfg['output_ceiling']:,}"),
            Text(' → '.join(f'{key}: {modes[key]}' for key in preferences['priority_order']), style='dim'),
            *([Text('195,584 total · 175,000 input · 20,000 output. Fixed allocation; no fallback.')] if cfg['backend_kind'] == COMPACT_BACKEND else []),
            Text('When ready: qwen4-stock-catalog:qwen4-compact-stock is standalone text. For an image, select watson-compact-agent:qwen4-compact-agent only if the vision bundle is mounted; attach one opaque 128×128 RGB PNG.' if cfg['backend_kind'] == COMPACT_BACKEND
                  else 'Enter: LOAD if empty · SWITCH from idle Classic 150,016 · no auto-start' if cfg['backend_kind'] == POLY_BACKEND
                 else 'Existing service only · no placement telemetry shown' if cfg['backend_kind'] == 'balanced-loopback'
                 else 'Local fit: unknown · no deployment binding', style='dim' if cfg['backend_kind'] in ('balanced-loopback', COMPACT_BACKEND) else 'yellow')))
        if width < 78:
            return Group(catalog, detail)
        shelf = Table.grid(expand=True); shelf.add_column(ratio=2); shelf.add_column(ratio=3); shelf.add_row(catalog, detail)
        return shelf

    def render(self, width, now, height=None):
        if self.show_keys:
            return self._key_help()
        if self.context_input is not None:
            return self._context_editor()
        if self.graph_focus:
            return self._focus_monitor(width, now, height or 32)
        poll_label = self.poll_started.strftime('%H:%M:%S UTC') if self.poll_started else 'awaiting first sample'
        poll_state = 'fresh' if fresh(self.poll_started, now) else 'stale / unavailable'
        if self.comparison is not None:
            report = self.comparison
            rows = []
            for row in report['rows']:
                m = row['metrics']; short = (row['deployment_key'] or 'untested')[-8:]
                why = '; '.join(row['reasons']) or 'eligible'
                value = lambda k: 'untested' if m[k] is None else str(m[k])
                rows.append(Text(f"{row['preset_id']} · {short} · {why}\n  fresh {value('input_context')} · decode {value('decode')} tok/s · prefill {value('prefill')} tok/s · TTFT {value('first_token_s')} s · vision {value('vision')}"))
            outcome = 'Measured leader: '+report['winner'] if report['winner'] else 'No single measured leader'
            return Group(Text('WATSON / PRESET COMPARISON',style='bold bright_cyan'),
                         heading('Historical on this host/GPU · no admission',Group(Text(f"{report['workload_id']} · {report['output_ceiling']:,} output ceiling"),*rows,Text(outcome,style='yellow'))),
                         Text('R return · ↑ ↓ change reference preset · no model loaded',style='dim'))
        extra = []
        if self.evidence_rows is not None:
            evidence = []
            for row in self.evidence_rows:
                src, dep = row['source'], row['deployment']
                decode = 'unavailable' if src['decode_tps'] is None else f"{src['decode_tps']:.1f} tok/s"
                ttft = 'unavailable' if src['first_token_s'] is None else f"{src['first_token_s']:.2f}s"
                evidence.append(Text(f"{src['ended_at'][:19]} UTC · GPU …{dep['gpu_id'][-8:]} · build {dep['engine_build']} · {src['workload_id']} {'pass' if src['correct'] else 'fail'}\n"
                                     f"{src['fresh_input']:,} fresh / {src['actual_input']:,} input · {src['actual_output']:,} / {src['requested_output']:,} output · "
                                     f"decode {decode} · TTFT {ttft} · minima {src['min_ram_mib']:.0f}/{src['min_vram_mib']:.0f} MiB RAM/VRAM"))
            extra.append(heading('MEASURED HISTORY · not current admission', Group(*(evidence or [Text('No native text receipts for this configuration.')]))))
        title = self._title(width,now)
        serving = self._serving(now)
        compact = height is not None and (height < 42 or width < 78) and not extra
        path = self._path(now, width, compact=compact, serving=serving)
        selection = self._selection_line(serving.models, compact=compact)
        hint = Text(self.notice or self._actions(serving, compact=compact, now=now), style='yellow' if self.notice else 'dim',
                    no_wrap=compact, overflow='ellipsis' if compact else 'fold')
        footer = Group(hint,self._legend(width))
        if compact:
            return Group(title, path, selection, self._monitor(width, now, min(height, 31)), footer)
        return Group(title, path, selection, self._monitor(width, now, height),
                     Text(f'Poll {poll_label} · {poll_state} · LIVE matches model + context, not deployment settings', style='dim'),
                     self._shelf(width, serving.models), *extra, footer)

    def _monitor(self, width, now, height):
        if width >= 108 and (height is None or height >= 32):
            return self._histograms(width, now,height or 32)
        label_width=min(32,max(12,width//3)); trace_width=max(4,width-15-label_width)
        table = Table.grid(expand=False, padding=(0,1)); table.add_column(width=5); table.add_column(width=label_width); table.add_column(width=trace_width)
        latest = self.history.latest(now)
        for metric in ('cpu','gpu','ram','vram'):
            label = _chart_label(self, metric, now)
            if metric in ('ram','vram') and latest and latest.total_gib[metric] is not None:
                free = latest.total_gib[metric] - latest.used_gib[metric]
                label = f'{free:.2f} GiB free · ' + label
            values = project_series(self.history,metric, 2*trace_width, now, mode=self.graph_mode, connect=True)
            table.add_row(metric.upper(), Text(label,no_wrap=True,overflow="ellipsis"), next(ruled_trace(values,1,COLORS[metric])))
        if height is not None and height<=21:
            return table
        return heading('02 / HOST · G expand', Group(table, self._graph_axis(now)))

    def _graph_axis(self, now):
        return Text(f'−{self.history.window_seconds:g}s → now · {self.history.status_label(now)} · T {self.graph_mode} · G expand/return',
                    style='dim', no_wrap=True, overflow='ellipsis')

    def _focus_monitor(self, width, now, height):
        # Four full-width lanes; each cell resolves two time buckets and four levels.
        metrics = (self.graph_metric,) if self.graph_metric else ('cpu','gpu','ram','vram')
        rows = max(1,min(80,(height-3)//len(metrics)-2))
        cols = max(4,width-5)
        content = [Text(f'G return Z zoom 1–4/0 T {self.graph_mode} ? keys' if width<72 else
                        'HOST MONITOR   G return   Z zoom   1–4 isolate   0 all   T '+self.graph_mode+'   ? keys',
                        style='bold cyan',no_wrap=True,overflow='ellipsis')]
        for metric in metrics:
            label = _chart_label(self,metric,now)
            content.append(Text(f'{metric.upper()}   {label}',style='bold '+COLORS[metric],no_wrap=True))
            values = project_series(self.history,metric,2*cols,now,mode=self.graph_mode,connect=True)
            for i, line in enumerate(ruled_trace(values,rows,COLORS[metric])):
                tick = '100' if i == 0 and rows > 1 else '  0' if i == rows-1 and rows > 1 else ' 50' if i == rows//2 and rows % 2 else '   '
                content.append(Text(tick+'│',style='dim')+line)
            content.append(Text('    '+time_ruler(cols,self.history.window_seconds),style='dim',no_wrap=True))
        content.append(Text('0–100% · grid only = no samples · host only',style='dim',no_wrap=True,overflow='ellipsis'))
        return Group(*content)

    def _histograms(self, width, now, height):
        from .resource_history import COLORS
        columns = max(8, width // 4 - 9)
        grid = Table.grid(expand=True)
        cards = []
        latest = self.history.latest(now)
        for metric in ('cpu', 'gpu', 'ram', 'vram'):
            grid.add_column(ratio=1)
            memory = metric in ('ram', 'vram')
            values = project_series(self.history,metric, 2*columns, now, mode=self.graph_mode, used_gib=memory, connect=True)
            if memory:
                peak = max((v for v in values if v is not None), default=0)
                capacity = next((s.total_gib[metric] for s in reversed(self.history.samples) if s.total_gib[metric] is not None), None)
                step = max(4, 4 * math.ceil(max(peak, capacity or 0) / 16))
                values = [None if v is None else v * 100 / (4 * step) for v in values]
                unit = f'{step} GiB/div'
                value = (f'{capacity-latest.used_gib[metric]:.2f} GiB free' if capacity is not None and latest and latest.used_gib[metric] is not None else 'unavailable')
            else:
                step, unit, value = 25, '25%/div', _chart_label(self, metric, now)
            body = Text(value + '\n', style=COLORS[metric], no_wrap=True, overflow='ellipsis')
            rows = 8 if height >= 40 else 4
            for i, row in enumerate(ruled_trace(values, rows, COLORS[metric])):
                tick = f'{(rows-i)*4*step//rows:3} ┤' if i % (rows//4)==0 else '    │'
                body.append(tick,style='dim'); body.append_text(row); body.append('\n')
            body.append('  0 '+time_ruler(columns,self.history.window_seconds)+'\n'+unit,style='dim')
            cards.append(Panel(body, title=metric.upper(), border_style=COLORS[metric], padding=0))
        grid.add_row(*cards)
        return heading('02 / HOST · not per request', Group(grid, self._graph_axis(now)))


def poll(lifecycle, *, sample_memory=True):
    from .registry import StackError
    from .runtime import listener_process, resource_snapshot

    started = datetime.now(timezone.utc)
    try:
        status = lifecycle.status()
    except (OSError, ValueError, StackError):
        status = {}
    sample = None
    if sample_memory and not status.get('gateway_status'):
        sampled_at = datetime.now(timezone.utc)
        try:
            sample = sampled_at, {**resource_snapshot(),'gpu_measure':'NVIDIA GPU busy'}
        except (OSError, ValueError, StackError):
            pass
    from .civilian_balanced_deck import PORT, observation
    from .civilian_compact_deck import observation as compact_observation
    ready, flow = observation()
    compact_owner = compact_observation(lifecycle.runtime_root, include_override=True)
    direct_listener_unverified = False
    if not ready and compact_owner is None:
        try:
            # Positive OS listener evidence only; no connection or adoption.
            direct_listener_unverified = listener_process(PORT) is not None
        except OSError:
            pass
    compact_failure = (_recent_compact_failure(lifecycle.runtime_root, datetime.now(timezone.utc))
                       if compact_owner is None else None)
    return {**status, 'balanced_ready': ready, 'balanced_flow': flow, 'compact_owner': compact_owner,
            'direct_listener_unverified': direct_listener_unverified, 'compact_failure': compact_failure}, started, sample


def show(deck, lifecycle, console, snapshot=False):
    from rich.live import Live
    from .tui import KeyReader

    def update(result, *, graph=True):
        status, started, sample = result
        deck.observe(status, started, system_sample=sample, now=datetime.now(timezone.utc), graph=graph)

    if snapshot or not (sys.stdin.isatty() and console.is_terminal):
        update(poll(lifecycle))
        console.print(deck.render(console.width, datetime.now(timezone.utc)))
        return

    from .civilian_evidence import EvidenceStore
    store = EvidenceStore(lifecycle.runtime_root/'.runtime/civilian-watson/evidence')
    results = Queue(maxsize=1)
    worker = None
    next_poll = 0
    compact_results=Queue(maxsize=1); compact_worker=None
    answer_queue=Queue(maxsize=1); waiting_answer=False
    def send_balanced(text,owner):
        from .civilian_balanced_deck import query, FAILURES
        try: answer_queue.put(query(text,expected_owner=owner))
        except FAILURES: answer_queue.put(None)
    launch = None
    launch_observation = Queue(maxsize=1)
    launch_worker = None
    next_launch_observation = 0
    from .civilian_telemetry import HostFeed
    with HostFeed() as feed, KeyReader() as keys, Live(console=console, screen=True, auto_refresh=False) as live:
        painted = 0
        size = None
        while True:
            dirty = False
            for sample in feed.drain():
                deck.observe_host(sample,datetime.now(timezone.utc))
                dirty = True
            key = keys.read()
            dirty = dirty or key is not None
            if (deck.show_keys or deck.context_input is not None or key=='?') and key not in (None,'q','quit'):
                deck.key(key)
                key = None  # The editor owns Enter/Esc, never pass them to a load or detach.
                painted = 0
            if key in ('q','escape','quit'):
                return
            if deck.graph_focus and key not in ('g','z','t','0','1','2','3','4'):
                key = None
            if key in ('r','d'):
                import subprocess
                from .civilian_measure import host_facts
                try:
                    deck.compare(store,host_facts,depth_trials=key=='d')
                except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
                    deck.notice = f'Comparison unavailable: {type(exc).__name__}; no result used.'
                key = None
            if key == 'p':
                deck.pending = deck.comparison = deck.evidence_rows = None
                if deck.selection['profile_id'] == BALANCED_PROFILE:
                    deck.notice = 'Balanced is a fixed stock route; personal defaults were not changed.'
                elif deck.personal is None:
                    deck.notice = 'Read-only catalog. Open Watson.cmd -RelayDeck -Personal to edit your own defaults.'
                else:
                    from .civilian_personal import edit_dialog
                    live.stop()
                    try:
                        with keys.cooked():
                            saved = edit_dialog(deck,deck.personal)
                        if saved:
                            path,catalog,preset = saved
                            deck = RelayDeck(catalog,deck.profile['profile_id'],preset,deck.repository,catalog_path=path,personal=deck.personal)
                            deck.notice = f'Saved personal revision {path.stem}. No model started.'
                        else:
                            deck.notice = 'No settings saved.'
                    except (EOFError,KeyboardInterrupt):
                        deck.notice = 'Edit cancelled.'
                    except (OSError,ValueError,TypeError) as exc:
                        deck.notice = f'Edit refused: {exc}'
                    finally:
                        deck.poll_started = None
                        live.start()
                key = None
            if key == 'h':
                deck.check_handoff(lifecycle)
                key = None
            if key == 'e':
                deck.show_history(store)
                key = None
            if key in ('enter','m','a','b','w','y') and deck.selection['requested_configuration']['backend_kind']=='strata-native':
                # Explicit control action: obtain its independent admission sample only when needed.
                update(poll(lifecycle),graph=False)
            confirmed = deck.key(key) if key else None
            if confirmed and compact_worker is not None:
                deck.notice = 'Owner control already pending; no second action sent.'
                confirmed = None
            if confirmed in ('poly-review-load','poly-review-classic'):
                target = CLASSIC_MODEL if confirmed=='poly-review-classic' else POLY_MODEL
                confirmed = None
                live.stop()
                try:
                    from .registry import StackError
                    reviewed = _poly_source(lifecycle)
                    title = POLY_TITLE if target==POLY_MODEL else 'Inkling Classic'
                    if reviewed['model'] == target:
                        deck.notice = f'Already serving: {title}. Nothing changed.'
                    elif reviewed['model'] != deck._gateway().get('active_model') or reviewed['generation'] != deck.status.get('generation'):
                        deck.notice = 'Source changed. Review the refreshed gateway before continuing.'
                    else:
                        verb = 'SWITCH' if reviewed['model'] else 'LOAD'
                        source = {CLASSIC_MODEL:'Inkling Classic', POLY_MODEL:POLY_TITLE,
                                  None:'Exited Unbound worker' if reviewed['instance'] else 'Empty managed gateway'}[reviewed['model']]
                        warning = 'Releases the idle model. Failed startup can leave the gateway empty.\n' if verb=='SWITCH' else ''
                        with keys.cooked():
                            approved = input(f'{source} → {title} (150,016).\n{warning}Type {verb}: ') == verb
                        if not approved:
                            deck.notice = 'Cancelled. No owner action sent.'
                        else:
                            def poly_action(reviewed=reviewed,target=target):
                                try:
                                    compact_results.put(_poly_load(lifecycle, reviewed,target))
                                except StackError as exc:
                                    compact_results.put(f'Watson: {exc}')
                                except Exception:
                                    compact_results.put('Load not verified. Check owner status before any manual retry.')
                            compact_worker = threading.Thread(target=poly_action, daemon=False)
                            compact_worker.start()
                            deck.notice = f'{verb} in progress · no force or automatic retry.'
                except (EOFError,KeyboardInterrupt):
                    deck.notice = 'Load cancelled. No owner action sent.'
                except RuntimeError as exc:
                    deck.notice = f'Watson review refused: {exc}'
                except Exception:
                    deck.notice = 'PolyStrata gateway verification failed; no load sent.'
                finally:
                    live.start()
                dirty = True
            if confirmed in ('compact-start','open-shared-controls'):
                from .civilian_managed_swap import execute, observe
                from .registry import StackError
                confirmed = None
                live.stop()
                try:
                    plan = observe(lifecycle, deck.selection['requested_configuration'])
                    if getattr(getattr(plan,'source',None),'model',None) == POLY_MODEL:
                        deck.notice = 'Re-select Watson → Classic 150,016 to review a switch from Unbound.'
                    elif plan.already_serving:
                        deck.notice = f'Already serving: {plan.describe()}. Nothing changed.'
                    else:
                        with keys.cooked():
                            approved = input(f'{plan.describe()}\nProceed with a normal idle switch (never force)? [y/N]: ').strip().lower() == 'y'
                        if not approved:
                            deck.notice = 'Switch cancelled. No owner action sent.'
                        else:
                            def managed_action(plan=plan):
                                try:
                                    compact_results.put(execute(lifecycle, plan))
                                except StackError as exc:
                                    compact_results.put(f'Managed switch: {exc}')
                                except Exception:
                                    compact_results.put('Managed switch not verified. Check owner status before any manual retry.')
                            # Detaching the Deck must not abandon a confirmed release mid-swap.
                            compact_worker = threading.Thread(target=managed_action, daemon=False)
                            compact_worker.start()
                            deck.notice = 'Managed switch in progress. Q detaches; no force or automatic retry.'
                except (EOFError, KeyboardInterrupt):
                    deck.notice = 'Switch cancelled. No owner action sent.'
                except StackError as exc:
                    deck.notice = f'Switch review refused: {exc}'
                except Exception:
                    deck.notice = 'Could not verify the switch plan. No owner action sent.'
                finally:
                    live.start()
                dirty = True
            if confirmed == 'review-stack-stop':
                confirmed = None
                live.stop()
                try:
                    target = _stop_target(deck.status)
                    source = _review_stop(lifecycle,target)
                    label = f'{source.model} ({source.context:,})' if source.model else 'empty gateway'
                    with keys.cooked():
                        approved = input(f'Stop Watson stack: {label} · generation {source.generation}.\n'
                                         'Closes the model and gateway for all clients. No restart.\n'
                                         'Type STOP to confirm (Enter cancels): ') == 'STOP'
                    if approved:
                        def stop_action(target=target,source=source):
                            try:
                                compact_results.put(_stop_stack(lifecycle,target,source))
                            except Exception:
                                compact_results.put('Stop not verified. Check status. No force or automatic retry.')
                        compact_worker = threading.Thread(target=stop_action,daemon=False)
                        compact_worker.start()
                        deck.notice = 'Checking idle stack before shutdown.'
                    else:
                        deck.notice = 'Cancelled. No stop sent.'
                except (KeyboardInterrupt,EOFError):
                    deck.notice = 'Cancelled. No stop sent.'
                except Exception:
                    deck.notice = 'Busy or unverified. No stop sent.'
                finally:
                    live.start()
                dirty = True
            if confirmed and confirmed.startswith('last-resort-'):
                from .civilian_last_resort_ui import review
                action = confirmed.removeprefix('last-resort-')
                confirmed = None
                if compact_worker is not None:
                    deck.notice = 'Owner control already pending; no second action sent.'
                else:
                    target = last_resort_target(deck.status,action)
                    def observe_target(action=action):
                        status, stamp, _ = poll(lifecycle,sample_memory=False)
                        return last_resort_target(status,action) if fresh(stamp,datetime.now(timezone.utc)) else None
                    live.stop()
                    try:
                        if target and target.owner == 'compact':
                            console.print('Compact abort closes the dedicated frontend as well as native inference.')
                        with keys.cooked():
                            accepted = review(target,observe_target,read=input,tell=console.print)
                        if accepted is None:
                            deck.notice = 'Cancelled or target changed; no override submitted.'
                        else:
                            def override_action(target=accepted, observe=observe_target):
                                try:
                                    if observe()!=target:
                                        raise RuntimeError('Override target changed.')
                                    compact_results.put(dispatch_last_resort(lifecycle,target))
                                except Exception:
                                    compact_results.put('Override not verified. Check owner status before any manual retry.')
                            compact_worker = threading.Thread(target=override_action,daemon=False)
                            compact_worker.start()
                            deck.notice = 'Last-resort operation pending; no closure verified yet.'
                    except Exception:
                        deck.notice = 'Could not verify target; no override submitted.'
                    finally:
                        live.start()
                dirty = True
            if confirmed == 'compact-stop':
                from .civilian_compact_deck import control, observation
                confirmed = None
                live.stop()
                try:
                    owner = observation(lifecycle.runtime_root)
                    if owner is None:
                        deck.notice = 'No verified Compact owner to stop.'
                    else:
                        with keys.cooked():
                            accepted = input('Type STOP to drain the managed Compact service: ') == 'STOP'
                        if accepted:
                            def compact_action(generation=owner['generation']):
                                try:
                                    control(lifecycle, 'stop', generation=generation)
                                    compact_results.put('Compact stop requested; admitted call drains normally.')
                                except Exception:
                                    compact_results.put('Compact action not verified; check status before retrying.')
                            compact_worker = threading.Thread(target=compact_action, daemon=True)
                            compact_worker.start()
                            deck.notice = 'Compact control pending · Q detaches.'
                        else:
                            deck.notice = 'Cancelled; no Compact action sent.'
                except (EOFError,KeyboardInterrupt):
                    deck.notice = 'Cancelled; no Compact action sent.'
                finally:
                    live.start()
                dirty = True
            if compact_worker is not None and not compact_results.empty():
                deck.notice = compact_results.get_nowait(); compact_worker = None
                deck.poll_started = None; next_poll = 0; dirty = True
            if confirmed == 'balanced-query':
                from .civilian_balanced_deck import _owner, _text, FAILURES
                confirmed=None
                if waiting_answer:
                    deck.notice='Request in progress · no second request sent.'
                else:
                    live.stop()
                    try:
                        owner=_owner()
                        with keys.cooked(): text=input('Balanced · one text prompt (Enter cancels): ')
                        if _text(text):
                            waiting_answer=True; threading.Thread(target=send_balanced,args=(text,owner),daemon=True).start()
                            deck.notice='Waiting for answer · route remains live'
                        else: deck.notice='Cancelled or invalid text; no request sent.'
                    except (EOFError,KeyboardInterrupt,*FAILURES): deck.notice='Balanced unavailable or input cancelled.'
                    finally: live.start()
                dirty=True
            if waiting_answer and not answer_queue.empty():
                result=answer_queue.get_nowait();waiting_answer=False;dirty=True
                if result is None: deck.notice='Answer not verified; no retry.'
                else:
                    live.stop()
                    try:
                        with keys.cooked():
                            print(result[0] or '[no visible answer]');input('Enter to return to the Deck: ')
                    except (EOFError,KeyboardInterrupt): pass
                    finally: live.start()
                    deck.notice='Balanced answer received · '+result[1]
            if confirmed and confirmed.startswith('watson.background-check:'):
                from .civilian_background import start_background
                try:
                    if launch is not None:raise ValueError('Another launch is awaiting proof.')
                    path = deck.personal.latest() if deck.personal else deck.catalog_path
                    launch = start_background(deck.selection,path,repository=deck.repository,expected_digest=confirmed)
                    next_launch_observation=0
                    deck.notice='Detached launch requested; awaiting authenticated READY. Q detaches.'
                except (ValueError,OSError) as exc:
                    deck.notice=f'Background start refused: {exc}'
                confirmed = None
            if key=='v':
                from .civilian_background_dialog import resident_dialog
                live.stop()
                try:
                    with keys.cooked():deck.notice=resident_dialog()
                except (EOFError,KeyboardInterrupt): deck.notice='Resident action cancelled.'
                finally:live.start()
            if confirmed:
                # Hand terminal input to the private console only after confirmation.
                import subprocess
                script = Path(__file__).resolve().parents[1] / 'artifacts/qwen4-civilian/tui.py'
                args = [sys._base_executable, '-B', str(script), '--profile', deck.selection['profile_id'], '--expected-preview', confirmed]
                args += ['--personal'] if deck.personal else ['--catalog',str(deck.catalog_path)]
                switching = confirmed.startswith('watson.switch-preview:')
                if switching:
                    args.extend(['--switch-root',str(lifecycle.runtime_root)])
                for mode in ('fit','exact'):
                    if confirmed.startswith(f'watson.onboard-{mode}:'):
                        args.extend(['--onboard',mode])
                if confirmed.startswith(('watson.measurement:','watson.measure-trays-v1:')):
                    args.append('--measure')
                if deck.selection['selection'] == 'explicit':
                    args.extend(['--preset', deck.selection['preset_id']])
                if deck.repository is not None:
                    args.extend(['--repository', deck.repository])
                live.stop()
                try:
                    with keys.cooked():
                        if switching:
                            # subprocess.run() kills its child on Ctrl+C; this child owns the return obligation.
                            child = subprocess.Popen(args)
                            while True:
                                try:
                                    code = child.wait()
                                    break
                                except KeyboardInterrupt:
                                    continue
                        else:
                            code = subprocess.run(args,check=False).returncode
                    if switching:
                        deck.notice = {0:'Shared resident restored and verified.',3:'Switch cancelled; no release requested.'}.get(code,
                                      'Switch refused or incomplete; check resident status and private logs before any retry.')
                    else:
                        deck.notice = ('Native session closed.' if code == 0 else
                                       'Native launch refused or ended with an error; check the console. No shared stop requested.')
                except OSError as exc:
                    deck.notice = f'Cannot open native console: {type(exc).__name__}.'
                finally:
                    deck.poll_started = None
                    live.start()
            try:
                result = results.get_nowait()
            except Empty:
                pass
            else:
                update(result,graph=False)
                dirty = True
                next_poll = time.monotonic() + 1
                worker = None
            if worker is None and time.monotonic() >= next_poll:
                worker = threading.Thread(target=lambda: results.put(poll(lifecycle,sample_memory=False)), daemon=True)
                worker.start()
            if launch is not None and launch_worker is None and time.monotonic()>=next_launch_observation:
                from .civilian_background import observe_launch
                launch_worker=threading.Thread(target=lambda pending: launch_observation.put(observe_launch(pending)),args=(launch,),daemon=True)
                launch_worker.start()
            try:
                observed=launch_observation.get_nowait()
            except Empty:
                pass
            else:
                launch_worker=None; next_launch_observation=time.monotonic()+1
                if observed['state']!='starting':
                    deck.notice=('Authenticated detached Compact ready. V inspect/check/stop; Q detaches.' if observed['state']=='ready' else observed['message'])
                    launch=None;dirty=True
            current_size = console.size
            bflow=deck.status.get('balanced_flow') or {}
            sflow=deck._gateway().get('request_flow') or {}
            moving=(bflow.get('active') is True or ((sflow.get('nodes') or {}).get('gateway') or {}).get('state')=='active') and not deck.graph_focus
            if size != current_size or (dirty and time.monotonic()-painted >= 0.12) or key or time.monotonic()-painted >= (0.25 if moving else 1):
                live.update(deck.render(current_size.width,datetime.now(timezone.utc),current_size.height), refresh=True)
                size, painted = current_size, time.monotonic()
            time.sleep(.035)


def main():
    from rich.console import Console
    from .lifecycle import StackLifecycle

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--runtime-root', type=Path, required=True)
    cli.add_argument('--profile', default='watson')
    source = cli.add_mutually_exclusive_group()
    source.add_argument('--catalog',type=Path)
    source.add_argument('--personal',action='store_true')
    cli.add_argument('--preset')
    cli.add_argument('--repository')
    cli.add_argument('--snapshot', action='store_true')
    cli.add_argument('--compare', action='store_true',help='Print historical comparison JSON; never start a model.')
    args = cli.parse_args()
    try:
        from .civilian_personal import PersonalCatalog
        personal = PersonalCatalog.for_runtime(args.runtime_root) if args.personal else None
        path = personal.latest() if personal else (args.catalog or CATALOG)
        deck = RelayDeck(read_catalog(path), args.profile, args.preset, args.repository, catalog_path=path,personal=personal)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        cli.exit(2, f'Invalid profile: {exc}\n')
    root = args.runtime_root
    if args.compare:
        import json
        import subprocess
        from .civilian_evidence import EvidenceStore
        from .civilian_measure import host_facts
        try:
            deck.compare(EvidenceStore(root/'.runtime/civilian-watson/evidence'),host_facts)
        except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
            cli.exit(2, f'Comparison unavailable: {type(exc).__name__}.\n')
        print(json.dumps(deck.comparison, indent=2, allow_nan=False))
        return
    lifecycle = StackLifecycle(runtime_root=root, registry_path=root/'config/models.json', state_dir=root/'.runtime/local-stack')
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ('utf-8','utf8') and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8')
    show(deck, lifecycle, Console(), args.snapshot)


if __name__ == '__main__':
    main()
