"""Observed, identity-checked lifecycle for the complete supervised local stack.

Start/attach and stop are explicit actions. Constructing this module or observing
status never starts services, and closing a terminal never stops its stack.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

from .client import StackClient
from .registry import StackError, load_registry, validate_model
from .runtime import ModelRuntime, process_exit_verified, process_identity, process_parent_pid, verified_descendant

ROOT = Path(__file__).resolve().parents[1]
PORTS = (4141, 18081, 18082, 18083)


def port_open(port):
    with socket.socket() as connection:
        connection.settimeout(0.15)
        return connection.connect_ex(("127.0.0.1", port)) == 0


class StackLifecycle:
    def __init__(self, client=None, registry_path=None, base_url="http://127.0.0.1:4141", state_dir=None, direct=False, *, identify=process_identity, port_probe=port_open, spawn=subprocess.Popen, clock=time.monotonic, sleep=time.sleep, start_timeout=390, stop_timeout=30, runtime_root=None, parent_of=process_parent_pid):
        self.runtime_root = Path(runtime_root or ROOT).resolve()
        self.registry_path = Path(registry_path or ROOT / "config" / "models.json").resolve()
        self.state_dir = Path(state_dir or ROOT / ".runtime" / "local-stack").resolve()
        self.client = client or StackClient(base_url, state_dir=self.state_dir)
        self.direct = direct
        self.identify, self.port_probe, self.spawn = identify, port_probe, spawn
        self.parent_of = parent_of
        self.clock, self.sleep = clock, sleep
        self.start_timeout, self.stop_timeout = start_timeout, stop_timeout
        self.action_lock = threading.Lock()

    def _record(self):
        try:
            value = json.loads((self.state_dir / "supervisor.json").read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            return None

    def _alive(self, entry):
        return bool(isinstance(entry, dict) and type(entry.get("pid")) is int and entry["pid"] > 0 and entry.get("identity") and self.identify(entry["pid"]) == entry["identity"])

    def _occupied(self):
        return [port for port in PORTS if self.port_probe(port)]

    def _offline_models(self):
        """Read-only catalog merge: opening the selector does not create runtime state."""
        try:
            registry = load_registry(self.registry_path)
            models = registry['models']
            path = self.state_dir / 'overrides.json'
            if not path.exists():
                return models
            overrides = json.loads(path.read_text(encoding='utf-8'))
            trusted = {os.path.normcase(str(Path(model['engine']).resolve())) for model in models}
            registered = [validate_model(model, trusted_engines=trusted) for model in overrides.get('registered', [])]
            ids = [model['id'] for model in models + registered]
            if len(ids) != len(set(ids)):
                raise StackError('Duplicate offline registrations.')
            models += registered
            for model in models:
                if model['id'] in overrides.get('models', {}):
                    context = ModelRuntime._context(model, overrides['models'][model['id']])
                    if context != model['context']:
                        model.update(context_verified=False, validation='provisional context override')
                    model['context'] = context
            return models
        except (StackError, OSError, ValueError, TypeError, KeyError):
            return []

    def status(self):
        models = self._offline_models()
        record = self._record()
        if not record or not self._alive(record):
            occupied = self._occupied()
            return {"state": "unknown" if occupied else "stopped", "running": False, "owned": False, "busy": False, "message": "Unverified listeners occupy stack ports; nothing will be adopted." if occupied else "Stack stopped. Select a profile, then Start / Attach.", "occupied_ports": occupied, "models": models}
        if not record.get("generation") or record.get("stop_protocol") != 1:
            return {"state": "unknown", "running": False, "owned": False, "busy": False, "message": "A legacy supervisor is running without the verified lifecycle protocol; no process will be adopted or stopped."}
        state = record.get("status", "unknown")
        if state not in {'starting', 'ready', 'stopping', 'stopped'}:
            state = 'unknown'
        base = {"state": "running" if state == "ready" else state, "running": state == "ready", "owned": True, "busy": state in {"starting", "stopping"}, "generation": record["generation"], "direct": record.get("direct", False), "registry_path": record.get("registry_path"), "message": "Stack " + state + ".", "models": models}
        if state != "ready":
            return base
        children = record.get("children", [])
        if not isinstance(children, list) or not all(isinstance(entry, dict) for entry in children):
            return {**base, 'state': 'unknown', 'running': False, 'message': 'Supervisor child identities are malformed.'}
        gateway = next((entry for entry in children if entry.get("name") == "gateway"), None)
        if not gateway or not all(self._alive(entry) for entry in children):
            return {**base, "state": "unknown", "running": False, "message": "A supervised process identity is missing or changed."}
        try:
            observed = self.client.status()
            if observed.get("supervisor_generation") != record["generation"]:
                raise StackError("Gateway generation does not match supervisor ownership.", 409)
            sealed = observed.get('admission_state') == 'stopping'
            return {**observed, **base, "models": observed.get('models', models), "state": 'stopping' if sealed else base['state'], "running": not sealed, "busy": sealed or observed.get("busy", False), "gateway_status": observed}
        except StackError:
            return {**base, "state": "unknown", "running": False, "message": "Owned supervisor is present but its authenticated gateway could not be verified."}

    def start(self, model=None, context=None, direct=None):
        return self._start_stack(model,context,direct)

    def start_fresh(self, model, context, direct=False):
        """Launch and load only this newly spawned supervisor, never attach."""
        return self._start_stack(model, context, direct, fresh=True)

    def restore_handoff(self, ticket):
        from .handoff_return import verify_ticket
        verify_ticket(ticket,(self.state_dir/'control.token').read_text(encoding='ascii').strip())
        return self._start_stack(None,None,ticket['route']=='direct',ticket=ticket)

    def _fresh_supervisor(self, child, launcher, generation, previous, *, ready=False):
        record = self._record() or {}
        current = (record.get('generation'), record.get('pid'), record.get('identity'))
        # On Windows the venv redirector can be the Popen process, while the
        # interpreter it started is the supervisor that publishes the record.
        if (not isinstance(generation, str) or not generation or current[0] != generation or
                (previous is not None and current != previous) or
                (ready and record.get('status') != 'ready') or not self._alive(record) or
                not verified_descendant(record, launcher, identify=self.identify, parent_of=self.parent_of) or
                child.poll() is not None):
            raise StackError('Fresh startup no longer matches the launched supervisor; nothing was loaded or stopped.', 409)
        return current

    def _start_stack(self, model, context, direct, *, ticket=None, fresh=False):
        if not self.action_lock.acquire(blocking=False):
            raise StackError("A lifecycle action is already running.", 409)
        try:
            mode = self.direct if direct is None else direct
            prove_spawn = fresh or ticket is not None
            if not isinstance(mode, bool):
                raise StackError('Route mode must be boolean.')
            observed = self.status()
            if fresh and (observed['state'] != 'stopped' or observed.get('occupied_ports') != []):
                raise StackError('Fresh startup will not attach to an existing or uncertain destination.', 409)
            if ticket is not None:
                from .handoff_return import require_predecessor
                if observed['state'] != 'stopped' or observed.get('occupied_ports') != []:
                    raise StackError('Return will not attach to an existing or uncertain destination.',409)
                require_predecessor(self._record() or {},ticket['return_id'],ticket['generation'],mode,self.registry_path)
            attached = observed["state"] == "running"
            if attached:
                if observed.get("direct", False) != mode:
                    raise StackError("The running stack has a different route mode; stop it explicitly before changing modes.", 409)
                if observed.get("registry_path") and Path(observed["registry_path"]).resolve() != self.registry_path:
                    raise StackError("The running stack uses a different model registry; nothing was replaced.", 409)
            elif observed["state"] not in {"stopped", "starting"}:
                raise StackError(observed.get("message", "Stack ownership could not be verified."), 409)
            child = launcher = fresh_supervisor = None
            if observed["state"] == "stopped":
                python = self.runtime_root / ".runtime" / "local-model-deps" / "tui-rich15.0.0" / "Scripts" / "python.exe"
                script = self.runtime_root / "scripts" / "windows" / "local_model_supervisor.py"
                if not python.is_file() or not script.is_file() or not self.registry_path.is_file():
                    raise StackError("Staged launcher runtime or registry is missing. Run Install-LocalModelRuntime.ps1 first.", 503)
                self.state_dir.mkdir(parents=True, exist_ok=True)
                command = [str(python), "-B", str(script), "--serve", "--registry", str(self.registry_path), "--state-dir", str(self.state_dir)]
                if ticket is not None:
                    command += ['--return-id',ticket['return_id'],'--released-generation',ticket['generation']]
                if mode:
                    command.append("--direct")
                flags = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) if os.name == "nt" else 0
                with (self.state_dir / "supervisor.stdout.log").open("ab") as stdout, (self.state_dir / "supervisor.stderr.log").open("ab") as stderr:
                    child = self.spawn(command, cwd=self.runtime_root, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, creationflags=flags, start_new_session=os.name != "nt")
                if prove_spawn:
                    identity = self.identify(child.pid)
                    if not identity or child.poll() is not None:
                        raise StackError('Fresh startup could not establish the launched supervisor identity; nothing was loaded or stopped.', 409)
                    launcher = {'pid': child.pid, 'identity': identity}
            if not attached:
                deadline = self.clock() + self.start_timeout
                while self.clock() < deadline:
                    observed = self.status()
                    if prove_spawn and observed.get('owned'):
                        fresh_supervisor = self._fresh_supervisor(child, launcher, observed.get('generation'), fresh_supervisor)
                    if observed["state"] == "running":
                        if observed.get("direct", False) != mode:
                            raise StackError("Another supervisor started with a different route mode; nothing was replaced.", 409)
                        break
                    if child is not None and child.poll() is not None:
                        if prove_spawn:
                            raise StackError('Fresh supervisor startup exited; no other stack was loaded or stopped.', 503)
                        # A concurrent Start might have won the supervisor lock. Attach only if verified.
                        observed = self.status()
                        if observed["state"] == "starting" and observed.get('owned'):
                            child = None
                            attached = True
                            self.sleep(0.2)
                            continue
                        if observed["state"] != "running":
                            raise StackError("Supervisor startup exited; inspect its private local logs.", 503)
                        attached = True
                        break
                    self.sleep(0.2)
                else:
                    return {"status": "uncertain", "state": "unknown", "running": False, "message": "Startup readiness timed out. No process was force-stopped; observe status before retrying."}
            if observed.get('direct', False) != mode or (observed.get('registry_path') and Path(observed['registry_path']).resolve() != self.registry_path):
                raise StackError('The verified stack uses a different registry or route mode; nothing was replaced.', 409)
            result = {"status": "attached" if attached else "started", "state": "running", "running": True, "owned": True, "generation": observed.get("generation")}
            if prove_spawn:
                self._fresh_supervisor(child, launcher, result['generation'], fresh_supervisor, ready=True)
            if ticket is not None:
                record = self._record() or {}
                if (record.get('return_id')!=ticket['return_id'] or record.get('released_generation')!=ticket['generation'] or
                        record.get('generation')!=result['generation'] or not self._alive(record)):
                    raise StackError('Another supervisor won startup. It was not loaded or stopped.',409)
                ack = self.client.restore_handoff(ticket,result['generation'])
                verified = self.handoff_source()
                if (not isinstance(ack,dict) or ack.get('status')!='restored' or ack.get('return_id')!=ticket['return_id'] or
                        ack.get('instance')!=verified['instance'] or verified['generation']!=result['generation'] or
                        any(verified.get(k)!=ticket[k] for k in ('model','context','configuration_stamp','route'))):
                    raise StackError('Return acknowledgement and observed resident do not match. Do not retry.',503)
                return ack
            if fresh:
                result['model'] = self.client.load_fresh(model, context, result['generation'])
            elif model is not None:
                result["model"] = self.client.load(model, context)
            return result
        finally:
            self.action_lock.release()

    def handoff_source(self):
        """Read-only preflight; never substitute ordinary stop for an unsupported guarded protocol."""
        observed = self.status()
        if observed.get('state') != 'running' or observed.get('busy') is not False or observed.get('owned') is not True:
            raise StackError('Handoff requires a verified idle running stack.',409)
        source = self.client.handoff_source()
        self._match_handoff(source,observed,self._record())
        return source

    def _match_handoff(self, source, observed, record):
        gw = observed.get('gateway_status',{})
        gateway = next((e for e in (record or {}).get('children',[]) if e.get('name')=='gateway'),{})
        peer = gw.get('gateway_process') or {}
        if (not isinstance(source,dict) or source.get('protocol') != 'watson.handoff_source/v2' or not source.get('configuration_stamp') or
                not record or not self._alive(record) or not self._alive(gateway) or
                not source.get('instance') or not source.get('seal') or not source.get('model') or
                observed.get('state') != 'running' or observed.get('owned') is not True or observed.get('busy') is not False or
                not record.get('registry_path') or Path(record['registry_path']).resolve() != self.registry_path or
                source.get('generation') != observed.get('generation') or source.get('generation') != record['generation'] or
                peer.get('pid') != gateway.get('pid') or peer.get('identity') != gateway.get('identity') or
                source.get('route') != ('direct' if record.get('direct') else 'headroom_litellm') or
                gw.get('model_ready') is not True or source['model'] != gw.get('active_model') or
                type(source.get('context')) is not int or source['context'] != gw.get('context')):
            raise StackError('Handoff source does not match the owned gateway and resident.',409)

    def stop_handoff_source(self, confirmed_source):
        if not isinstance(confirmed_source,dict):
            raise StackError('A previously confirmed source is required.',400)
        return self._stop(confirmed_source)

    def stop(self):
        return self._stop(None)

    def abort_inference(self, expected_generation, expected_request_id):
        if not expected_generation or not expected_request_id:
            raise StackError('Select the exact generation and active request.',400)
        if not self.action_lock.acquire(blocking=False):
            raise StackError('A lifecycle action is already running.',409)
        try:
            observed = self.status()
            if not observed.get('owned') or observed.get('generation')!=expected_generation:
                raise StackError('Selected stack generation is no longer owned.',409)
            result = self.client.abort_inference(expected_generation,expected_request_id)
            if (result.get('generation')!=expected_generation or result.get('request_id')!=expected_request_id
                    or result.get('status')!='aborted' or result.get('native_closed') is not True):
                raise StackError('No verified abort acknowledgement. Do not retry automatically.',503)
            return result
        finally:
            self.action_lock.release()

    def force_stop(self, expected_generation):
        if not isinstance(expected_generation,str) or not expected_generation:
            raise StackError('Select the exact generation to force stop.',400)
        return self._stop(None, force_generation=expected_generation)

    def _stop(self, source, *, force_generation=None):
        if not self.action_lock.acquire(blocking=False):
            raise StackError("A lifecycle action is already running.", 409)
        try:
            observed = self.status()
            if source is not None:
                self._match_handoff(source,observed,self._record())
            if force_generation is not None and observed.get('generation')!=force_generation:
                raise StackError('Selected stack generation is no longer owned.',409)
            if observed["state"] == "stopped":
                return {"status": "already_stopped", "state": "stopped", "running": False, "message": "Stack is already stopped."}
            if not observed.get("owned") or observed["state"] not in {"running", "stopping"}:
                raise StackError("Stack ownership/readiness is uncertain; nothing was stopped.", 409)
            if force_generation is None and observed.get("busy") and observed["state"] != "stopping":
                raise StackError("The stack is busy; Stop Stack refuses active work rather than queueing.", 409)
            record = self._record()
            if not record or record.get("generation") != observed.get("generation") or not self._alive(record):
                raise StackError("Supervisor generation changed; nothing was stopped.", 409)
            if observed["state"] != "stopping":
                try:
                    if force_generation is not None:
                        accepted = self.client.force_stop_stack(force_generation)
                    else:
                        accepted = (self.client.stop_handoff_source(source) if source is not None else
                                    self.client.stop_stack(observed['generation']))
                except StackError as exc:
                    if exc.status in {400, 401, 403, 404, 409, 501}:
                        raise
                    # The supervisor can close the gateway before its acknowledgement
                    # reaches us. Observe the captured generation instead of retry-killing.
                    accepted = None
                if source is not None and (not isinstance(accepted,dict) or accepted.get('released_instance') != source['instance']):
                    return {'status':'uncertain','state':'unknown','running':None,'message':'No matched instance-release acknowledgement. Do not retry or start a replacement.'}
                if accepted is not None and (accepted.get("generation") != record["generation"] or accepted.get("status") != "stopping"):
                    return {"status": "uncertain", "state": "unknown", "running": None, "message": "Stop acknowledgement could not be matched to this supervisor."}
            deadline = self.clock() + self.stop_timeout
            entries = [record] + record.get("children", [])
            while self.clock() < deadline:
                newer = self._record()
                if newer and newer.get("generation") != record["generation"]:
                    return {"status": "uncertain", "state": "unknown", "running": None, "message": "A new supervisor generation appeared during shutdown; it was not stopped."}
                exited = (all(process_exit_verified(entry) for entry in entries) if force_generation is not None or source is not None
                           else not any(self._alive(entry) for entry in entries))
                if exited:
                    occupied = self._occupied()
                    if not occupied:
                        stopped = {"status": "stopped", "state": "stopped", "running": False, "message": "All verified supervisor processes and stack listeners are stopped."}
                        if source is not None:
                            ticket = accepted.get('return_ticket')
                            if not isinstance(ticket,dict) or any(ticket.get(k)!=source.get(k) for k in ('generation','instance','model','context','configuration_stamp','route')):
                                return {'status':'uncertain','state':'stopped','message':'Released, but no matching return ticket; do not start a replacement.'}
                            from .handoff_return import require_predecessor, verify_ticket
                            try:
                                verify_ticket(ticket,(self.state_dir/'control.token').read_text(encoding='ascii').strip())
                                require_predecessor(newer or {},ticket['return_id'],ticket['generation'],record.get('direct'),self.registry_path)
                            except (OSError, StackError):
                                return {'status':'uncertain','state':'stopped','message':'Released, but planned predecessor or return ticket did not verify; do not start a replacement.'}
                            stopped['return_ticket'] = ticket
                        return stopped
                    return {"status": "uncertain", "state": "unknown", "running": None, "message": "Owned processes stopped, but stack ports are now occupied by unverified listeners; they were not touched.", "occupied_ports": occupied}
                self.sleep(0.1)
            return {"status": "uncertain", "state": "stopping", "running": None, "message": "Complete process/listener exit was not confirmed before the deadline. No force-stop was attempted."}
        finally:
            self.action_lock.release()
