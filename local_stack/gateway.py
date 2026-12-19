"""Loopback-only OpenAI chat gateway with request-lifetime model admission."""
from __future__ import annotations

from contextlib import ExitStack
import getpass
import hmac
import json
import os
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .registry import StackError, atomic_json
from .runtime import HTTP, ModelRuntime, process_identity, listener_process
from . import handoff_return, inkling_stream, inkling_wide_guard
from .handoff_source import HandoffSource
from .inkling_wait import InklingWait
from .inkling_wait_http import client_gone, retry_key
from .request_flow import ContentPresenceProbe, OwnedBackendMetrics, RequestFlow, unknown_backend
from .sse_terminal import DRAIN_TIMEOUT_SECONDS, SseTerminalFence, tighten_drain_timeout

MAX_BODY_BYTES = 32 * 1024 * 1024
# Long cold prefill can leave the upstream socket silent for several minutes.
# This bounds individual socket operations, not the total request duration.
UPSTREAM_SOCKET_TIMEOUT_SECONDS = 1200
# A finish_reason previously forwarded without this error can be treated as a
# normal EOF by the OpenAI SDK. Do not turn a failed drain into success.
SSE_TERMINATION_ERROR = b'\n\ndata: {"error":{"message":"Watson could not verify stream completion.","code":"stream_completion_unverified"}}\n\n'


def private_token(path: Path) -> str:
    """Create a per-install token; protect its file before returning it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise StackError("Refusing a symbolic-link token file.", 503)
    try:
        descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        descriptor = None
    if descriptor is not None:
        with os.fdopen(descriptor, "w", encoding="ascii") as output:
            output.write(secrets.token_urlsafe(48) + "\n")
    if os.name == "nt":
        account = os.environ.get("USERDOMAIN", ".") + "\\" + getpass.getuser()
        result = subprocess.run(["icacls.exe", str(path), "/inheritance:r", "/grant:r", account + ":(F)", "/grant:r", "SYSTEM:(F)"], capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise StackError("Cannot secure the local control-token file; refusing to serve controls.", 503)
    else:
        path.chmod(0o600)
    token = path.read_text(encoding="ascii").strip()
    if len(token) < 32:
        raise StackError("Existing local token is too short; replace it explicitly before serving.", 503)
    return token


def model_catalog(runtime: ModelRuntime) -> dict:
    models = []
    for model in runtime.all_models():
        models.append({"id": model["id"], "object": "model", "owned_by": "watson-local", "name": model["name"], "context_window": model["context"], "contextWindow": model["context"], "max_output_tokens": model["max_output_tokens"], "maxTokens": model["max_output_tokens"], "input": model["input"], "context_presets": model["context_presets"], "validation": model["validation"], "context_verified": bool(model.get("context_verified") or (runtime.record and runtime.record.get("ready") and runtime.record.get("model") == model["id"] and runtime.record.get("context") == model["context"] and runtime.identify(runtime.record["pid"]) == runtime.record["identity"]))})
        if policy := model.get("experimental_resources"):
            models[-1]["experimental_resources"] = {key: policy[key] for key in ("minimum_free_vram_mib", "minimum_available_ram_gib") if key in policy}
    return {"object": "list", "data": models}


def prepare_chat(body: dict, model: dict) -> dict:
    """Apply bounded defaults without accepting inference-time launch overrides."""
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        raise StackError("Chat requests require a messages array.")
    allowed = {"model", "messages", "temperature", "top_p", "top_k", "min_p", "max_tokens", "max_completion_tokens", "tools", "tool_choice", "parallel_tool_calls", "stream", "stream_options", "frequency_penalty", "presence_penalty", "response_format", "seed", "logit_bias", "stop", "n", "reasoning_effort", "chat_template_kwargs", "repeat_penalty", "store"}
    if set(body) - allowed:
        raise StackError("Unsupported inference fields; routing, credentials and runtime overrides are not accepted.")
    if body.get("store", False) is not False:
        raise StackError("Request storage is not supported; omit store or use false.")
    for message in body["messages"]:
        if not isinstance(message, dict):
            raise StackError("Each message must be an object.")
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    raise StackError("Message content parts must be objects.")
                if part.get("type") == "image_url":
                    if "image" not in model["input"]:
                        raise StackError("This model profile does not support images.")
                    value = part.get("image_url", {})
                    url = value.get("url") if isinstance(value, dict) else value
                    if not isinstance(url, str) or not url.startswith(("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,", "data:image/gif;base64,")):
                        raise StackError("Only inline image data URLs are accepted; remote fetches are disabled.")
                elif part.get("type") != "text":
                    raise StackError("Only text and inline image content parts are supported.")
    result = dict(body)
    # pi-ai sends store=false for custom OpenAI-compatible URLs. It is a
    # no-op here; do not pass a storage directive to the downstream proxies.
    result.pop("store", None)
    output_keys = [key for key in ("max_tokens", "max_completion_tokens") if key in result]
    if len(output_keys) > 1:
        raise StackError("Specify max_tokens or max_completion_tokens, not both.")
    key = output_keys[0] if output_keys else "max_tokens"
    requested = result.get(key, model.get("default_output_tokens", model["max_output_tokens"]))
    if isinstance(requested, bool) or not isinstance(requested, int) or not 1 <= requested <= model["max_output_tokens"]:
        raise StackError(f"Output must be between 1 and {model['max_output_tokens']} tokens for this profile.")
    result[key] = requested
    if result.get("n", 1) != 1:
        raise StackError("This single-slot launcher supports n=1 only.")
    if "stream" in result and not isinstance(result["stream"], bool):
        raise StackError("stream must be boolean.")
    if model.get("reasoning_effort"):
        result.setdefault("temperature", 1.0)
        kwargs = result.get("chat_template_kwargs", {})
        if not isinstance(kwargs, dict) or set(kwargs) - {"reasoning_effort"}:
            raise StackError("Only reasoning_effort may be overridden in chat_template_kwargs.")
        if kwargs.get("reasoning_effort", model["reasoning_effort"]) not in {"none", "minimal", "low", "medium", "high", "xhigh", "max"}:
            raise StackError("Unsupported reasoning effort.")
        result["chat_template_kwargs"] = {"reasoning_effort": model["reasoning_effort"], **kwargs}
    return result


class GatewayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, runtime, *, inference_key=None, control_key=None, upstream="http://127.0.0.1:18083/v1", opener=HTTP):
        if address[0] != "127.0.0.1":
            raise StackError("Gateway must bind IPv4 loopback only.")
        key = inference_key or os.environ.get("LOCAL_STACK_API_KEY")
        if not key or len(key) < 32:
            raise StackError("A dedicated LOCAL_STACK_API_KEY of at least 32 characters is required.", 503)
        parsed = urllib.parse.urlsplit(upstream)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise StackError("Upstream must be an uncredentialed HTTP URL on IPv4 loopback.")
        self.runtime = runtime
        self.inkling_wait = InklingWait(runtime)
        self.inference_key = key
        self.control_key = control_key or private_token(runtime.state_dir / "control.token")
        self.upstream = upstream.rstrip("/")
        self.opener = opener
        self.direct = parsed.port == runtime.backend_port
        self.request_flow = RequestFlow(getattr(runtime, 'supervisor_generation', None), direct=self.direct)
        self.backend_metrics = OwnedBackendMetrics(runtime)
        self.handoff = HandoffSource()
        super().__init__(address, GatewayHandler)

    def flow_status(self):
        # Sampling never blocks the status request or runtime admission.
        try:
            self.backend_metrics.maybe_refresh()
            backend = self.backend_metrics.snapshot()
        except Exception:
            backend = unknown_backend()
        return self.request_flow.snapshot(backend)

    def _stop_owner(self):
        generation = os.environ.get("LOCAL_STACK_GENERATION")
        key = os.environ.get("LOCAL_STACK_STOP_KEY")
        if not generation or not key:
            raise StackError("This gateway has no verified full-stack supervisor; model-only unload remains available.", 501)
        try:
            record = json.loads((self.runtime.state_dir / "supervisor.json").read_text(encoding="utf-8"))
            gateway = next(entry for entry in record.get("children", []) if entry.get("name") == "gateway")
            valid = record.get("generation") == generation and record.get("stop_protocol") == 1 and record.get("status") == "ready" and process_identity(record["pid"]) == record["identity"] and gateway["pid"] == os.getpid() and process_identity(gateway["pid"]) == gateway["identity"]
        except (OSError, ValueError, KeyError, StopIteration, TypeError):
            valid = False
        if not valid:
            raise StackError("Supervisor/gateway generation or identity cannot be verified; nothing was stopped.", 409)
        return record, gateway, key

    @staticmethod
    def _handoff_llama(model):
        # Return probes the llama.cpp runtime contract. A native adapter needs
        # independent proof and must never be treated as that backend.
        if (model.get('backend_kind', 'llama.cpp') != 'llama.cpp'
                or Path(model.get('engine', '')).name.lower() not in {'llama-server', 'llama-server.exe'}):
            raise StackError('This backend does not support guarded handoff return.',409)

    def _handoff_resident(self):
        owner, gateway, _ = self._stop_owner()
        if owner.get('handoff_return_protocol') != 1:
            raise StackError('The running supervisor does not support guarded return.',501)
        r = self.runtime
        with r.state_lock:
            source = self.handoff.observe(r,owner,gateway,self.direct)
            profile = r.record['profile']
            current = r.find_model(source['model'])
            self._handoff_llama(profile)
            self._handoff_llama(current)
            child, pid, identity = r.child, r.record['pid'], r.record['identity']
            if (child is None or child.pid != pid or child.poll() is not None
                    or listener_process(r.backend_port) != {'pid':pid,'identity':identity}):
                raise StackError('The guarded handoff resident does not own its listener.',409)
            stamp = handoff_return.configuration_stamp(r,profile,source['context'])
            if stamp != handoff_return.configuration_stamp(r,current,source['context']):
                raise StackError('The registry no longer describes the loaded model; handoff refused.',409)
            return {**source,'configuration_stamp':stamp}

    def handoff_source(self):
        if self.runtime.lock.locked() or self.runtime.admission_state != 'open':
            raise StackError('Handoff requires an idle source; nothing was stopped.',409)
        return self.handoff.issue(self._handoff_resident())

    def stop_handoff_source(self, source):
        if not isinstance(source, dict):
            raise StackError('A bound handoff source is required.',400)
        self.handoff.verify(source,self._handoff_resident())
        ack = self.stop_stack(source.get('generation'),
                              before_stop=lambda: self.handoff.verify(source,self._handoff_resident()),
                              defer_invalidation=True)
        return {**ack,'released_instance':source['instance'],'return_ticket':handoff_return.make_ticket(source,self.control_key)}

    def restore_handoff(self, ticket, generation):
        handoff_return.verify_ticket(ticket,self.control_key)
        r = self.runtime
        r.acquire('handoff-return')
        try:
            def require_owner():
                owner,_,_ = self._stop_owner()
                if (owner.get('handoff_return_protocol') != 1 or owner.get('return_id') != ticket['return_id']
                        or owner.get('released_generation') != ticket['generation'] or owner['generation'] != generation
                        or generation != r.supervisor_generation or generation == ticket['generation']
                        or ('direct' if self.direct else 'headroom_litellm') != ticket['route'] or owner.get('direct') is not self.direct
                        or not owner.get('registry_path') or Path(owner['registry_path']).resolve() != r.registry_path):
                    raise StackError('Not the expected new return supervisor, registry or route.',409)
            require_owner()
            if r.record is not None or r._listener_present():
                raise StackError('Return requires an empty backend; no resident was displaced.',409)
            model = r.find_model(ticket['model']); context = r._context(model,ticket['context'])
            self._handoff_llama(model)
            if handoff_return.configuration_stamp(r,model,context) != ticket['configuration_stamp']:
                raise StackError('Return configuration or local artifact changed.',409)
            handoff_return.consume(r.state_dir,ticket['return_id'])
            r._start(model,context,return_guard=True)
            pid,identity = r.record['pid'],r.record['identity']
            try:
                require_owner(); r._check_health(model,context); r._backend_idle()
                restored = self._handoff_resident()
                if any(restored[k]!=ticket[k] for k in ('model','context','configuration_stamp','route')) or restored['instance']==ticket['instance']:
                    raise StackError('Return readiness or settings could not be verified.',409)
            except Exception:
                if (r.record and r.record['pid']==pid and r.record['identity']==identity
                        and r.child is not None and r.child.pid==pid and r.identify(pid)==identity):
                    r._stop_current()
                raise
            return {**restored,'status':'restored','return_id':ticket['return_id']}
        finally:
            r.release()

    def abort_inference(self, expected_generation, expected_request_id):
        if not isinstance(expected_request_id,str) or not re.fullmatch(r'req-[0-9]{1,20}',expected_request_id):
            raise StackError('Select the exact active inference request.',400)
        return self.stop_stack(expected_generation, override='abort', request_id=expected_request_id)

    def stop_stack(self, expected_generation, *, before_stop=None, override=None, request_id=None, defer_invalidation=False):
        if not isinstance(expected_generation, str) or not expected_generation:
            raise StackError("Stop Stack requires an expected supervisor generation.", 400)
        record, gateway, key = self._stop_owner()
        # The loopback listener may have been replaced since the client's preflight.
        if expected_generation != record["generation"]:
            raise StackError("Supervisor generation changed; nothing was stopped.", 409)
        # A guarded stop must match the reviewed worker under exclusive
        # admission before invalidating anyone else's pending request.
        if defer_invalidation:
            if before_stop is None or override is not None:
                raise StackError('No guarded handoff comparison supplied.',400)
            compare = before_stop
            def before_stop():
                compare()
                self.inkling_wait.invalidate()
        elif override!='abort':
            self.inkling_wait.invalidate()
        def submit():
            # Revalidate after model unload; supervisor ownership may have changed.
            current, current_gateway, current_key = self._stop_owner()
            if current["generation"] != record["generation"] or current_gateway != gateway:
                raise StackError("Supervisor generation changed during shutdown.", 409)
            payload = {"version": 1, "generation": record["generation"], "supervisor_pid": record["pid"], "supervisor_identity": record["identity"], "gateway_pid": gateway["pid"], "gateway_identity": gateway["identity"]}
            encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
            signature = hmac.new(current_key.encode("ascii"), encoded, "sha256").hexdigest()
            atomic_json(self.runtime.state_dir / "stop-intent.json", {"payload": payload, "mac": signature})
            return {"status": "stopping", "generation": record["generation"]}
        if override is not None:
            def verify_owner():
                current, actual, _ = self._stop_owner()
                if current != record or actual != gateway or any(
                    not e.get('identity') or process_identity(e['pid']) != e['identity'] for e in record.get('children', [])):
                    raise StackError('Recorded supervisor children changed; override refused.',409)
            result = self.runtime.force_override(expected_generation, verify_owner, request_id=request_id,
                                                 submit_stop=submit if override=='force' else None)
            # Only after the exact request lease succeeded and the state lock
            # was released. A stale same-generation abort must leave waiters alone.
            if override=='abort':
                self.inkling_wait.invalidate()
            return result
        if before_stop is not None:
            return self.runtime.shutdown_stack(submit,before_stop=before_stop)
        return self.runtime.shutdown_stack(submit)

    def upstream_headers(self):
        key = os.environ.get("LLAMA_CPP_API_KEY") if self.direct else os.environ.get("LITELLM_MASTER_KEY")
        if not key:
            raise StackError("The downstream authentication environment is not configured.", 503)
        headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
        if not self.direct:
            mapping = {"HEADROOM_PROXY_TOKEN": "x-headroom-proxy-token", "HEADROOM_PROJECT_ID": "x-headroom-project-id", "HEADROOM_USER_ID": "x-headroom-user-id"}
            for variable, header in mapping.items():
                if os.environ.get(variable):
                    headers[header] = os.environ[variable]
        return headers


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "WatsonLocal/0.1"

    def log_message(self, format, *args):
        # No request bodies, authorization headers, URL queries or command lines in logs.
        return

    def _json(self, status, body):
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def _validate_request(self, control=False, public=False):
        expected = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if self.headers.get("Host", "").lower() not in expected:
            raise StackError("Invalid local Host header.", 403)
        if self.headers.get("Origin") is not None:
            raise StackError("Browser-origin requests are not accepted by this terminal launcher.", 403)
        if urllib.parse.urlsplit(self.path).query:
            raise StackError("Query strings are not accepted.")
        if public:
            return
        key = self.server.control_key if control else self.server.inference_key
        supplied = self.headers.get("Authorization", "")
        if not hmac.compare_digest(supplied, "Bearer " + key):
            raise StackError("A valid local authorization token is required.", 401)

    def _body(self):
        if self.headers.get("Transfer-Encoding"):
            raise StackError("Chunked request bodies are not supported.", 411)
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            raise StackError("Invalid Content-Length.", 411)
        if not 0 < length <= MAX_BODY_BYTES:
            raise StackError("Request body is missing or exceeds the 32 MiB limit.", 413)
        if self.headers.get_content_type() != "application/json":
            raise StackError("Content-Type must be application/json.", 415)
        self.connection.settimeout(30)
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise StackError("Incomplete request body.")
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise StackError("Request is not valid UTF-8 JSON.") from exc
        if not isinstance(body, dict):
            raise StackError("Request body must be an object.")
        return body

    def _error(self, exc):
        self.close_connection = True
        if isinstance(exc, StackError):
            self._json(exc.status, {"error": {"message": str(exc), "type": "local_stack_error"}})
        else:
            self._json(503, {"error": {"message": "Local stack operation failed; inspect its local status and logs.", "type": "local_stack_error"}})

    def do_OPTIONS(self):
        self._json(403, {"error": {"message": "Browser access is disabled."}})

    def do_GET(self):
        try:
            if self.path == "/health":
                self._validate_request(public=True)
                ready = self.server.runtime.status(sample_resources=False).get('model_ready') is True
                self._json(200, {"status": "ok", "gateway": "watson-local", "model_ready": ready})
            elif self.path == "/v1/models":
                self._validate_request()
                self._json(200, model_catalog(self.server.runtime))
            elif self.path == '/control/managed-swap-source':
                self._validate_request(control=True)
                from .managed_swap_control import current_source
                self._json(200,current_source(self.server))
            elif self.path == '/control/handoff-source':
                self._validate_request(control=True)
                self._json(200,self.server.handoff_source())
            elif self.path == "/control/status":
                self._validate_request(control=True)
                self._json(200, {**self.server.runtime.status(), 'inkling_transition': 1, 'gateway_process': {'pid': os.getpid(), 'identity': process_identity(os.getpid())}, 'request_flow': self.server.flow_status(), 'override': self.server.runtime.override_status()})
            else:
                raise StackError("Unknown route.", 404)
        except Exception as exc:
            self._error(exc)

    def do_POST(self):
        headers_sent = False
        admission = False
        wait_scope = ExitStack()
        lease = None
        def release_admission():
            nonlocal admission
            if admission:
                admission = False
                if lease is None:
                    self.server.runtime.release()
                else:
                    wait_scope.close()
        accepted = False  # Historical admission; the lease may be released before writing the terminal result.
        flow = self.server.request_flow
        tracked = flow.begin('inference' if self.path == '/v1/chat/completions' else 'benchmark') if self.path in {'/v1/chat/completions', '/control/benchmark'} else None
        outcome, error_kind = 'completed', None
        io_phase = 'client_body'
        probe = None
        fence = None
        try:
            control = self.path.startswith("/control/")
            self._validate_request(control=control)
            body = self._body()
            io_phase = 'handler'
            runtime = self.server.runtime
            if self.path in {'/control/load','/control/configure','/control/stop','/control/managed-swap-load'}:
                self.server.inkling_wait.invalidate()
            if self.path == "/control/load":
                self._json(200, runtime.load(body.get("model"), body.get("context")))
            elif self.path == "/control/configure":
                self._json(200, runtime.configure(body.get("model"), body.get("context")))
            elif self.path == "/control/register":
                self._json(200, runtime.register(body.get("model")))
            elif self.path == "/control/stop":
                self._json(200, runtime.stop())
            elif self.path == '/control/handoff-return':
                if set(body) != {'ticket','generation'} or not isinstance(body['generation'],str) or not body['generation']:
                    raise StackError('An exact return ticket and destination generation are required.',400)
                self._json(200,self.server.restore_handoff(body['ticket'],body['generation']))
            elif self.path == '/control/handoff-stop':
                if set(body) != {'source'}:
                    raise StackError('An exact reviewed handoff source is required.',400)
                self._json(200,self.server.stop_handoff_source(body['source']))
            elif self.path == "/control/stop-stack":
                self._json(200, self.server.stop_stack(body.get("expected_generation")))
            elif self.path == '/control/managed-swap-stop':
                from .managed_swap_control import stop_source
                self._json(200,stop_source(self.server,body.get('source')))
            elif self.path == '/control/managed-swap-load':
                from .managed_swap_control import load_fresh
                self._json(200,load_fresh(self.server,body))
            elif self.path == '/control/inkling-transition':
                from .managed_swap_control import inkling_transition
                self._json(200,inkling_transition(self.server,body))
            elif self.path == '/control/abort-inference':
                if set(body)!={'expected_generation','expected_request_id'}:
                    raise StackError('Exact generation and request ID required.',400)
                self._json(200,self.server.abort_inference(body['expected_generation'],body['expected_request_id']))
            elif self.path == '/control/force-stop-stack':
                if set(body)!={'expected_generation'}:
                    raise StackError('Exact generation required.',400)
                self._json(200,self.server.stop_stack(body['expected_generation'],override='force'))
            elif self.path == "/control/benchmark":
                from .benchmark import BENCHMARK_PROFILES, run_benchmark
                if set(body) - {"model", "context", "profile"} or not isinstance(body.get("profile", "quick"), str) or body.get("profile", "quick") not in BENCHMARK_PROFILES:
                    raise StackError("Only known bounded benchmark profiles are accepted.")
                model = runtime.find_model(body.get("model"))
                context = body.get("context")
                if context is not None:
                    context = runtime._context(model, context)
                self.server.inkling_wait.invalidate()
                flow.describe(tracked, model['id'])
                runtime.acquire("benchmark")
                admission = accepted = True
                flow.accept(tracked)
                flow.stage(tracked, 'benchmark')
                result = run_benchmark(runtime, model["id"], context=context, profile=body.get("profile", "quick"))
                # The completed benchmark has no more worker operations. A
                # length-framed result can complete before this handler returns.
                runtime.release()
                admission = False
                io_phase = 'client_write'
                # Once the response writer starts it may have committed some
                # headers or body bytes. Never append a second HTTP response.
                headers_sent = True
                self._json(200, result)
            elif self.path == "/v1/chat/completions":
                model = runtime.find_model(body.get("model"))
                prepared = prepare_chat(body, model)
                flow.describe(tracked, model['id'], prepared.get('stream', False))
                classic = model['id']=='inkling2-mini-long' and inkling_stream.eligible(model['id'],prepared.get('stream'))
                key = retry_key(self.headers)
                if key is not None and not classic:
                    raise StackError('Retry-key waiting is only supported for Classic Long streaming.',400)
                if key is not None:
                    lease = wait_scope.enter_context(self.server.inkling_wait.admit(
                        model['id'],stream=True,retry_key=key,cancelled=lambda:client_gone(self.connection)))
                else:
                    runtime.acquire('inference')
                admission = accepted = True
                flow.accept(tracked)
                flow.stage(tracked, 'load_or_validate')
                if lease is None:
                    runtime.ensure_loaded(model['id'])
                else:
                    # No ensure_loaded here: its fallback may load or replace a worker.
                    lease.verify()
                    guarded = inkling_wide_guard.guarded(model['id'],lease.context)
                    guard = runtime.wide_guard if guarded else None
                    if guarded and (runtime.wide_fault or guard is None):
                        raise StackError('Widened Inkling guard is not verified.',503)
                    if guard is not None: guard.check()
                    runtime._check_health(model,lease.context)
                    runtime._backend_idle()
                    runtime._telemetry_gate(model)
                    if guard is not None: guard.check()
                    lease.verify()
                runtime.bind_override_request(tracked['id'])
                flow.bind_worker(tracked, OwnedBackendMetrics.resident_epoch(runtime.record))
                request = urllib.request.Request(self.server.upstream + "/chat/completions", data=json.dumps(prepared).encode("utf-8"), headers=self.server.upstream_headers(), method="POST")
                flow.stage(tracked, 'forward_wait')
                if classic:
                    generation, record, child = runtime.supervisor_generation, runtime.record, runtime.child
                    probe = ContentPresenceProbe(True)

                    def current_owner():
                        return bool(generation and runtime.supervisor_generation == generation
                                    and record and runtime.record is record and child is not None and runtime.child is child
                                    and runtime.admission_state == 'open' and runtime.operation == 'inference'
                                    and record.get('ready') is True and record.get('model') == model['id']
                                    and child.pid == record['pid'] and child.poll() is None
                                    and runtime.identify(child.pid) == record['identity']
                                    and listener_process(runtime.backend_port) == {'pid': child.pid, 'identity': record['identity']})

                    attempted_upstream = False
                    def open_inkling():
                        nonlocal attempted_upstream
                        if lease is not None: lease.verify()
                        with runtime.state_lock:
                            if not current_owner():
                                raise StackError('Inkling worker ownership is not verified.', 503)
                        attempted_upstream = True
                        return self.server.opener.open(request, timeout=UPSTREAM_SOCKET_TIMEOUT_SECONDS)

                    def commit_inkling():
                        nonlocal headers_sent
                        self.connection.settimeout(15)
                        self.close_connection = headers_sent = True
                        flow.stage(tracked, 'response_headers')
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/event-stream')
                        self.send_header('Cache-Control', 'no-store')
                        self.send_header('Connection', 'close')
                        self.send_header('X-Content-Type-Options', 'nosniff')
                        self.send_header('X-Watson-Request-ID', tracked['id'])
                        self.end_headers()
                        self.wfile.flush()

                    def write_inkling(frame):
                        self.wfile.write(frame)
                        self.wfile.flush()
                        flow.forwarded(tracked, len(frame))
                        if frame not in (inkling_stream.KEEPALIVE, inkling_stream.STREAM_ERROR) and probe.feed(frame):
                            flow.first_content(tracked)

                    def settle_inkling(protocol_complete):
                        try:
                            with runtime.state_lock:
                                verified = False
                                try:
                                    if protocol_complete and current_owner():
                                        runtime._backend_idle()
                                        verified = current_owner()
                                finally:
                                    if attempted_upstream and not verified and runtime.admission_state == 'open':
                                        runtime.admission_state = 'aborted'
                                return verified
                        finally:
                            release_admission()

                    result = inkling_stream.relay(open_inkling, commit_inkling, write_inkling, settle_inkling)
                    if not result.completed:
                        outcome, error_kind = 'failed', {'upstream_http':'upstream_http', 'upstream_timeout':'upstream_io'}.get(result.error,'operation_error')
                    elif result.disconnected:
                        outcome, error_kind = 'cancelled', 'local_disconnect'
                    if result.http_status is not None and not result.disconnected:
                        headers_sent = True
                        self._json(result.http_status, {'error': {'message': 'Watson could not verify the Inkling request.',
                                                                  'type': 'local_stack_error', 'code': result.error}})
                    return
                try:
                    upstream = self.server.opener.open(request, timeout=UPSTREAM_SOCKET_TIMEOUT_SECONDS)
                except urllib.error.HTTPError as exc:
                    # Upstream error bodies can contain prompts, credentials or internal paths.
                    raise StackError(f"The model/proxy rejected the request (HTTP {exc.code}); inspect local service logs.", 502) from exc
                with upstream:
                    flow.stage(tracked, 'response_headers')
                    streaming_sse = bool(prepared.get('stream')) and 'text/event-stream' in upstream.headers.get('Content-Type', '').lower()
                    probe = ContentPresenceProbe(streaming_sse)
                    fence = SseTerminalFence() if streaming_sse else None
                    io_phase = 'client_write'
                    self.send_response(upstream.status)
                    self.send_header("Content-Type", upstream.headers.get("Content-Type", "application/json"))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header('X-Watson-Request-ID', tracked['id'])
                    self.end_headers()
                    headers_sent = True
                    self.close_connection = True
                    read = getattr(upstream, "read1", upstream.read)
                    drain_deadline = None
                    while True:
                        io_phase = 'upstream_read'
                        if drain_deadline is not None:
                            tighten_drain_timeout(upstream, drain_deadline)
                        chunk = read(16384)
                        if not chunk:
                            break
                        frames = fence.feed(chunk) if fence is not None else (chunk,)
                        for frame in frames:
                            io_phase = 'client_write'
                            self.wfile.write(frame)
                            self.wfile.flush()
                            flow.forwarded(tracked, len(frame))
                            if probe.feed(frame):
                                flow.first_content(tracked)
                            io_phase = 'upstream_read'
                        if fence is not None and fence.terminal is not None and drain_deadline is None:
                            drain_deadline = time.monotonic() + DRAIN_TIMEOUT_SECONDS
                    if probe.finish():
                        flow.first_content(tracked)
                    terminal = fence.finish(upstream) if fence is not None else None
                if terminal is not None:
                    # The client can immediately submit its next step on DONE.
                    # Do not advertise completion until the response is closed
                    # and the owned backend is verified idle under admission.
                    io_phase = 'terminal_check'
                    runtime._backend_idle()
                    runtime.release()
                    admission = False
                    io_phase = 'client_write'
                    self.wfile.write(terminal)
                    self.wfile.flush()
                    flow.forwarded(tracked, len(terminal))
            elif self.path == "/v1/responses":
                raise StackError("This gateway supports Chat Completions. Responses transport is not yet validated through Headroom.", 501)
            else:
                raise StackError("Unknown route.", 404)
        except (BrokenPipeError, ConnectionResetError):
            if io_phase in {'client_body', 'client_write'}:
                outcome, error_kind = 'cancelled', 'local_disconnect'
            else:
                outcome, error_kind = ('failed' if accepted else 'rejected'), 'upstream_io'
            self.close_connection = True
        except Exception as exc:
            if isinstance(exc, ConnectionAbortedError) and io_phase in {'client_body', 'client_write'}:
                outcome, error_kind = 'cancelled', 'local_disconnect'
                self.close_connection = True
                return  # finally still releases admission and settles the request
            outcome = 'failed' if accepted else 'rejected'
            if isinstance(exc, StackError):
                error_kind = 'upstream_http' if exc.status == 502 else 'busy' if exc.status == 409 else 'authorization' if exc.status in {401, 403} else 'stopping_or_unavailable' if exc.status == 503 and not accepted else 'validation' if not accepted else 'operation_error'
            elif accepted and isinstance(exc, OSError):
                error_kind = 'client_write_io' if io_phase == 'client_write' else 'upstream_io'
            else:
                error_kind = 'internal'
            if headers_sent:
                self.close_connection = True
            else:
                # The upstream context has unwound. A client seeing this final
                # HTTP error may immediately submit another independent request.
                release_admission()
                self._error(exc)
        finally:
            try:
                if fence is not None and headers_sent and outcome == 'failed' and io_phase in {'upstream_read', 'terminal_check'}:
                    # The upstream context is already unwound; a failed fence
                    # never forwards DONE. Future admissions still check actual
                    # backend idleness before loading or dispatching inference.
                    release_admission()
                    try:
                        self.wfile.write(SSE_TERMINATION_ERROR)
                        self.wfile.flush()
                        flow.forwarded(tracked, len(SSE_TERMINATION_ERROR))
                    except OSError:
                        self.close_connection = True
                if probe is not None:
                    probe.close()
                if tracked is not None:
                    flow.finish(tracked, outcome, error_kind)
            finally:
                # This executes only after upstream is closed, including client cancellation.
                release_admission()
