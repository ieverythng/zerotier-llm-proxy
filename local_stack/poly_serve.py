"""Private authenticated bridge for the pinned, single-user PolyStrata worker."""

import base64
import concurrent.futures as cf
import http.server
import io
import json
import math
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import uuid

if __name__ == "__main__":
    # Launched using -I and the exact supervisor base interpreter, not a redirector.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image
from local_stack.gateway import GatewayHandler, prepare_chat, StackError
from local_stack.registry import atomic_json
from local_stack import poly_profile as p
from local_stack.poly_native import Worker, reader
from local_stack.poly_codec import Codec, need
from local_stack.poly_memory import Sampler, WddmProcessMemory


def plan():
    argv = [
        str(p.ENGINE / "strata-poly.exe"),
        "--serve",
        "--model",
        str(p.WEIGHT),
        "--max-context",
        str(p.CTX),
        "--kv",
        "q4_0",
        "--batch",
        "1",
        "--no-draft",
        "--tail-skip",
        "0",
        "--attn-requant",
        "off",
        "--dense-requant",
        "off",
        "--no-loop-bf16",
        "--loopcd-hidden",
        "0",
        "--skip-weight",
        "0",
        "--cache-bias",
        "0",
        "--no-prompt-int8",
    ]
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "SYSTEMDRIVE",
            "COMSPEC",
            "NUMBER_OF_PROCESSORS",
        }
    }
    env.update(
        PATH=str(p.CUDA) + ";" + str(Path(env["SYSTEMROOT"]) / "System32"),
        STRATA_ROUTE_TAIL_SKIP="0",
        STRATA_PREFILL_NVFP4="fp16",
        STRATA_PREFILL_MXFP4="fp16",
        STRATA_PF_I8MMA="0",
    )
    return argv, env


def parse(worker, body):
    if not isinstance(body, dict) or body.get("model") != p.MODEL:
        raise StackError("Wrong backend profile.", 404)
    req = prepare_chat(body, p.profile())
    limit = req.get("max_tokens", req.get("max_completion_tokens"))
    temperature = req["temperature"]
    seed = req.get("seed", 42)
    if (
        type(temperature) not in (int, float)
        or not math.isfinite(temperature)
        or not 0 <= temperature <= 2
        or type(seed) != int
        or not 0 <= seed <= 2147483647
    ):
        raise StackError("Invalid sampling parameters.")
    if any(
        req.get(k) is not None
        for k in (
            "stop",
            "logit_bias",
            "response_format",
            "top_k",
            "min_p",
            "repeat_penalty",
        )
    ):
        raise StackError("Sampling or formatting option is not supported.")
    if (
        req.get("top_p", 1) != 1
        or req.get("frequency_penalty", 0) != 0
        or req.get("presence_penalty", 0) != 0
    ):
        raise StackError("Unsupported sampling override.")
    if req.get("tool_choice") not in (None, "none", "auto"):
        raise StackError("Forced tool selection is not supported.")
    if req.get("tool_choice") == "none":
        req.pop("tools", None)
    tools = req.get("tools") or []
    if not all(
        t.get("type") == "function"
        and isinstance(t.get("function", {}).get("name"), str)
        for t in tools
    ):
        raise StackError("Function tools only.")
    if req.get("reasoning_effort"):
        req["chat_template_kwargs"] = {"reasoning_effort": req["reasoning_effort"]}
    images = []
    for msg in req["messages"]:
        if msg["role"] == "developer":
            msg["role"] = "system"
        if msg["role"] not in ("user", "tool", "system", "assistant"):
            raise StackError("Unsupported role.")
        msg.pop("reasoning_content", None)
        if isinstance(msg.get("content"), list):
            images.extend(
                part for part in msg["content"] if part["type"] == "image_url"
            )
    if len(images) > 1:
        raise StackError("PolyStrata accepts at most one inline image.")
    ids = worker.codec.render(req)
    if ids.count(200054) != len(images) or not 0 < len(ids) <= p.CTX - 10000:
        raise StackError("Invalid image or insufficient output reserve.")
    return req, ids, images, limit, temperature, seed


def generate(worker, parsed):
    req, ids, images, limit, temp, seed = parsed
    worker.seed = seed
    picture = None
    if images:
        url = images[0]["image_url"]
        if isinstance(url, dict):
            url = url["url"]
        raw = base64.b64decode(url.split(",", 1)[1], validate=True)
        need(0 < len(raw) < 12 * 1024**2, "image size")
        png = worker.folder / ("inline-" + uuid.uuid4().hex + ".png")
        picture = png.with_suffix(".bin")
        try:
            with Image.open(io.BytesIO(raw)) as im:
                need(
                    im.width * im.height < 16000000
                    and im.format in {"PNG", "JPEG", "WEBP", "GIF"},
                    "image dimensions",
                )
                with png.open("xb") as f:
                    im.convert("RGB").save(f, format="PNG")
            with reader(worker, {path.name: path for path in p.PINS}) as encode:
                rows, result = encode(png)
            need(
                result == picture and len(ids) + rows - 1 <= p.CTX - 10000,
                "image reserve",
            )
            i = ids.index(200054)
            ids[i : i + 1] = [200054] * rows
            finish, output, usage = worker.gen(ids, limit, temp, picture=picture)
        finally:
            for path in (png, picture):
                need(
                    path.parent == worker.folder
                    and path.resolve() == path
                    and path.stem == png.stem,
                    "scratch identity",
                )
                path.unlink(missing_ok=True)
    else:
        finish, output, usage = worker.gen(ids, limit, temp)
    need(usage.prompt == len(ids) and usage.generated == len(output), "usage mismatch")
    choice = worker.codec.answer(output, finish, uuid.uuid4().hex[:12])["choices"][0]
    calls = choice["message"].get("tool_calls", [])
    allowed = {t["function"]["name"] for t in req.get("tools") or []}
    need(all(c["function"]["name"] in allowed for c in calls), "unadvertised tool")
    need(
        req.get("parallel_tool_calls", True) or len(calls) <= 1,
        "parallel calls disabled",
    )
    choice["index"] = 0
    return choice, usage.openai()


def last_timings(worker, completion_id, started_ms):
    """Update a single, local, content-free sample under the worker's request slot."""
    sample = worker.last_usage
    timings = sample.timings()
    receipt = dict(model=p.MODEL, id=completion_id, start=started_ms,
                   end=time.time_ns() // 1_000_000, usage=sample.openai(), timings=timings)
    try:
        atomic_json(p.ROOT / ".runtime/local-stack/unbound-last-usage.json", receipt)
    except OSError:
        # A telemetry reader or full disk must never break the inference stream.
        pass
    return timings


class Handler(GatewayHandler):
    def valid(self):
        self.close_connection = True
        self._validate_request()
        if (
            len(self.headers.get_all("Authorization", [])) != 1
            or len(self.headers.get_all("Host", [])) != 1
        ):
            raise StackError("Ambiguous headers.")
        self.server.worker.owned()
        self.server.unchanged()

    def do_GET(self):
        try:
            self.valid()
        except Exception as exc:
            self._json(
                exc.status if isinstance(exc, StackError) else 503,
                {"error": "unavailable"},
            )
            return
        w = self.server.worker
        if self.path == "/v1/models":
            meta = dict(
                n_ctx=p.CTX,
                backend=p.KIND,
                generation=os.environ["LOCAL_STACK_GENERATION"],
                pid=os.getpid(),
                worker_pid=w.child.pid,
                weight=p.PINS[p.WEIGHT],
            )
            self._json(
                200,
                dict(object="list", data=[dict(id=p.MODEL, object="model", meta=meta)]),
            )
        elif self.path == "/metrics":
            payload = (
                f"polystrata:requests_processing {int(self.server.slot.locked())}\n"
                f"polystrata:prompt_tokens_total {w.prompt_total}\n"
                f"polystrata:cached_tokens_total {w.reused_total}\n"
                f"polystrata:tokens_predicted_total {w.output_total}\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self._json(404, {})

    def do_POST(self):
        held = False
        started = False
        try:
            self.valid()
            if self.path != "/v1/chat/completions":
                raise StackError("Unsupported route.", 404)
            if len(self.headers.get_all("Content-Length", [])) != 1:
                raise StackError("Invalid length.")
            body = self._body()
            held = self.server.slot.acquire(False)
            if not held:
                raise StackError("Worker busy.", 409)
            started_ms = time.time_ns() // 1_000_000
            parsed = parse(self.server.worker, body)
            envelope = dict(
                model=p.MODEL,
                created=int(time.time()),
            )
            if not body.get("stream"):
                choice, usage = generate(self.server.worker, parsed)
                envelope["id"] = self.server.worker.last_usage.completion_id()
                timings = last_timings(self.server.worker, envelope["id"], started_ms)
                started = True
                self._json(
                    200,
                    dict(
                        **envelope,
                        object="chat.completion",
                        choices=[choice],
                        usage=usage,
                        timings=timings,
                    ),
                )
                return
            started = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()

            def frame(delta, finish=None, usage=None):
                row = dict(
                    **envelope,
                    object="chat.completion.chunk",
                    choices=[dict(index=0, delta=delta, finish_reason=finish)],
                )
                if usage:
                    row["usage"] = usage
                    row["timings"] = timings
                self.wfile.write(
                    b"data: " + json.dumps(row, ensure_ascii=False).encode() + b"\n\n"
                )
                self.wfile.flush()

            # Start transport immediately, but do not assign an ID until DONE.
            # Every JSON frame, including the first, has one identical response ID.
            self.wfile.write(b": prefill\n\n")
            self.wfile.flush()
            # Context-manager shutdown waits for DONE on disconnect: never let
            # a different request read a stale pipe or displace a busy worker.
            with cf.ThreadPoolExecutor(1) as pool:
                future = pool.submit(generate, self.server.worker, parsed)
                while not future.done():
                    cf.wait([future], timeout=4)
                    if not future.done():
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                choice, usage = future.result()
            envelope["id"] = self.server.worker.last_usage.completion_id()
            timings = last_timings(self.server.worker, envelope["id"], started_ms)
            frame({"role": "assistant", "content": ""})
            msg = choice["message"]
            text = msg.get("content") or ""
            for i in range(0, len(text), 512):
                frame(dict(content=text[i : i + 512]))
            for i, call in enumerate(msg.get("tool_calls", [])):
                frame(dict(tool_calls=[dict(index=i, **call)]))
            frame({}, choice["finish_reason"], usage)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception as exc:
            # Log only the failure category, not prompts, private arguments or tokens.
            print("backend rejected", type(exc).__name__, file=sys.stderr, flush=True)
            if not started:
                self._json(
                    exc.status if isinstance(exc, StackError) else 502,
                    {"error": {"message": "Native request rejected."}},
                )
        finally:
            if held:
                self.server.slot.release()


class Local(http.server.ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = False

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        sock, peer = super().get_request()
        sock.settimeout(15)
        return sock, peer

    def handle_error(self, *args):
        pass


def main():
    key = os.environ.pop("LLAMA_CPP_API_KEY")
    need(
        os.environ.get("LOCAL_STACK_GENERATION") and key and os.name == "nt",
        "supervisor required",
    )
    check = p.verify()
    helpers = (Sampler, WddmProcessMemory)
    codec = Codec()
    args, env = plan()
    sampler = helpers[0]()
    try:
        mem = sampler.sample()
        need(
            mem["ram_gib"] * 1024 >= p.COLD_RAM_MIB and mem["gpu_free_mib"] >= p.COLD_VRAM_MIB,
            "physical startup reserve",
        )
    finally:
        sampler.close()
    state = p.ROOT / ".runtime/local-stack"
    with tempfile.TemporaryDirectory(prefix="poly-", dir=state) as scratch:
        w = Worker(args, env, Path(scratch).resolve(), helpers, codec)
        check()
        with w.open(p.CTX):
            check()
            with Local(("127.0.0.1", 18081), Handler) as server:
                server.worker = w
                server.unchanged = check
                server.inference_key = key
                server.slot = threading.Lock()
                server.timeout = 0.5
                while True:
                    w.owned()
                    server.handle_request()


if __name__ == "__main__":
    main()
