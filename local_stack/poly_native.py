"""Native pipe transport with owned Job, active resource guards and CPU-only reader."""

import contextlib, math, os, queue, re, threading, subprocess as sp, time, urllib.parse, uuid
from dataclasses import dataclass
from pathlib import Path
import psutil
from scripts.windows import local_model_supervisor as b
from .runtime import process_identity
from .poly_codec import need


@dataclass(frozen=True)
class NativeUsage:
    # One verified DONE, not deltas between requests or a tokenizer estimate.
    prompt: int
    reused: int
    generated: int
    prefill_ms: float
    decode_ms: float

    def __post_init__(self):
        need(0 <= self.reused <= self.prompt and self.generated > 0, "usage counters")
        need(all(math.isfinite(x) and x >= 0 for x in (self.prefill_ms, self.decode_ms)),
             "invalid native duration")

    def openai(self):
        return dict(prompt_tokens=self.prompt,
                    prompt_tokens_details={"cached_tokens": self.reused},
                    completion_tokens=self.generated,
                    total_tokens=self.prompt + self.generated)

    def completion_id(self):
        # pi-ai keeps the provider's opaque response ID on the committed message,
        # but not non-standard timings fields. Bind this worker's own durations to
        # that response, without a shared 'latest' lookup or recording any content.
        # Version 1 times are in microseconds. The random part is never reused.
        return (f"chatcmpl-wu1-{uuid.uuid4().hex}-{self.prompt}-{self.reused}-"
                f"{self.generated}-{round(self.prefill_ms * 1000)}-{round(self.decode_ms * 1000)}")

    def timings(self):
        # Prefill produces the first token. Never divide by the SSE flush interval.
        fresh = self.prompt - self.reused
        steps = self.generated - 1
        return dict(cache_n=self.reused, prompt_n=fresh, prompt_ms=self.prefill_ms,
                    predicted_n=steps, predicted_ms=self.decode_ms,
                    predicted_per_second=(steps * 1000 / self.decode_ms
                                          if steps and self.decode_ms else None))


class Worker:
    def __init__(self, argv, env, folder, helpers, codec):
        self.args = argv
        self.env = env
        self.folder = folder
        self.h = helpers
        self.codec = codec
        self.buf = queue.Queue(4096)
        self.halt = threading.Event()
        self.info = []
        self.i = 0
        self.guard_fail = None
        self.limit = float("inf")
        self.ref = None
        self.valid = None
        self.shared = 0
        self.ram = 1e8
        self.free = 1e8
        self.last = None
        self.tmax = 0
        self.prompt_total = 0
        self.output_total = 0
        self.reused_total = 0
        self.last_usage = None

    def owned(self):
        need(
            not self.guard_fail
            and time.monotonic() < self.limit
            and self.child.poll() is None
            and self.job.contains(self.entry)
            and process_identity(self.child.pid) == self.entry["identity"],
            "exited or owner changed",
        )

    def read(self):
        while not self.halt.is_set():
            raw = self.child.stdout.readline(8193)
            if not raw or len(raw) > 8192:
                break
            self.buf.put(raw.decode("utf-8", errors="replace").strip())
        self.buf.put(None)

    def line(self, deadline):
        try:
            line = self.buf.get(
                timeout=max(0.01, min(self.limit, deadline) - time.monotonic())
            )
        except queue.Empty:
            raise TimeoutError("no bounded response")
        if line is None:
            raise RuntimeError(
                "worker exited "
                + str(self.child.poll())
                + " guard "
                + str(self.guard_fail)
            )
        if line.startswith(("ERR", "ERROR", "FATAL")):
            raise RuntimeError("native protocol error")
        return line

    def watch(self):
        monitor = None
        try:
            monitor = self.h[1](
                self.child.pid,
                identity_check=lambda: (
                    process_identity(self.child.pid) == self.entry["identity"]
                ),
            )
            while not self.halt.is_set() and self.child.poll() is None:
                self.owned()
                m = self.sampler.sample()
                self.ram = min(self.ram, m["ram_gib"] * 1024)
                self.free = min(self.free, m["gpu_free_mib"])
                s = monitor.sample()
                val = s.get("shared_mib")
                if (
                    s.get("status") == "available"
                    and s.get("identity_verified") is True
                    and not s.get("cached")
                    and type(val) in (int, float)
                    and 0 <= val < 10**8
                ):
                    self.valid = time.monotonic()
                    self.last = val
                    self.shared = max(self.shared, val)
                need(self.ram >= 1280 and self.free >= 512, "memory floor")
                if self.ref is not None:
                    need(
                        time.monotonic() - self.valid < 5
                        and self.last <= min(512, self.ref + 256),
                        "shared floor",
                    )
                self.halt.wait(0.2)
        except Exception as e:
            self.guard_fail = type(e).__name__
            if self.child.poll() is None:
                self.child.terminate()
        finally:
            if monitor is not None:
                monitor.close()

    @contextlib.contextmanager
    def open(self, ctx):
        self.job = b.WindowsJob()
        self.sampler = self.h[0]()
        self.child = None
        threads = []
        with open(os.devnull, "wb") as err:
            try:
                self.child = sp.Popen(
                    self.args,
                    cwd=Path(self.args[0]).parent,
                    env=self.env,
                    stdin=sp.PIPE,
                    stdout=sp.PIPE,
                    stderr=err,
                    creationflags=sp.CREATE_NO_WINDOW | 4,
                )
                self.job.assign(self.child)
                pid = self.child.pid
                ident = process_identity(pid)
                need(ident, "identity")
                self.entry = dict(pid=pid, identity=ident)
                self.owned()
                b.resume_windows_process(pid)
                for fn in (self.watch, self.read):
                    th = threading.Thread(target=fn, daemon=True)
                    th.start()
                    threads.append(th)
                deadline = time.monotonic() + 210
                while True:
                    line = self.line(deadline)
                    if not line:
                        continue
                    need(len(self.info) < 160, "excessive startup")
                    self.info.append(line[:650])
                    if line.startswith("READY "):
                        break
                need(int(line.split()[1]) == ctx, "context reduced: " + line[:65])
                self.owned()
                end = time.monotonic() + 5
                while (
                    self.valid is None
                    and time.monotonic() < end
                    and not self.guard_fail
                ):
                    self.halt.wait(0.15)
                need(
                    self.valid is not None
                    and time.monotonic() - self.valid < 3
                    and self.last <= 512,
                    "shared READY",
                )
                self.ref = self.last
                mem = self.sampler.sample()
                need(
                    mem["ram_gib"] * 1024 >= 1536 and mem["gpu_free_mib"] >= 768,
                    "READY cushion",
                )
                mapped = {
                    Path(m.path).name.lower(): Path(m.path)
                    for m in psutil.Process(pid).memory_maps()
                    if m.path.lower().endswith(".dll")
                }
                for dll in ("cublas64_13.dll", "cublasLt64_13.dll"):
                    need(
                        mapped.get(dll.lower())
                        == Path(self.env["PATH"].split(";")[0]) / dll,
                        "mismatched loaded DLL",
                    )
                yield self
                self.owned()
                self.halt.set()
                self.child.stdin.write(b"QUIT\n")
                self.child.stdin.flush()
                need(self.child.wait(timeout=15) == 0, "quit")
            finally:
                self.halt.set()
                try:
                    if self.child is not None and self.child.poll() is None:
                        self.child.terminate()
                finally:
                    self.job.close()
                    if self.child is not None:
                        self.child.wait(timeout=10)
                    for th in threads:
                        th.join(6)
                    self.sampler.close()
        need(
            not self.guard_fail and not any(th.is_alive() for th in threads),
            "monitor fault",
        )

    def gen(self, ids, limit, temp, *, cold=False, picture=None):
        # After a partial pipe read a later caller must never consume the remainder.
        try:
            return self._generate(ids, limit, temp, cold=cold, picture=picture)
        except Exception:
            self.guard_fail = "native generation failed"
            if self.child.poll() is None:
                self.child.terminate()
            raise

    def _generate(self, ids, limit, temp, *, cold=False, picture=None):
        self.owned()
        need(
            1 <= limit <= 10000
            and 0 < len(ids) <= 140016
            and all(type(t) == int and 0 <= t < 200058 for t in ids),
            "invalid input",
        )
        self.i += 1
        params = (
            "temperature=" + str(temp) + " seed=" + str(getattr(self, "seed", 42)) + " "
        )
        cmd = "GEN "
        if picture:
            need(
                picture.parent == self.folder
                and picture.is_file()
                and not picture.is_symlink()
                and not re.search(r"\s", str(picture)),
                "image path",
            )
            if picture.suffix == ".bin":
                cmd = "GENI "
                params += "image_pad=200054 " + str(picture) + " "
            else:
                params += "image=" + urllib.parse.quote(str(picture), safe="") + " "
        packet = (
            cmd + str(limit) + " " + params + ",".join(map(str, ids)) + "\n"
        ).encode("ascii")
        need(len(packet) < 1500000, "gen packet")
        end = time.monotonic() + (1100)
        self.child.stdin.write(packet)
        self.child.stdin.flush()
        out = []
        first = None
        resume = None
        while True:
            line = self.line(end)
            fields = line.split()
            if not fields:
                continue
            if fields[0] == "RESUME":
                need(len(fields) == 2 and resume is None and not out, "invalid resume")
                resume = int(fields[1])
                need(
                    0 <= resume <= len(ids) and (not cold or resume == 0),
                    "unexpected cached prefix",
                )
                continue
            if fields[0] == "PP":
                continue
            if fields[0] == "T":
                if not first:
                    first = time.perf_counter()
                need(
                    len(fields) == 2
                    and len(out) < limit
                    and 0 <= int(fields[1]) < 200058,
                    "invalid token",
                )
                out.append(int(fields[1]))
                continue
            if fields[0] == "DONE":
                break
            if fields[0] in ("INFO", "STAT", "CACHE"):
                continue
            raise RuntimeError("unexpected protocol")
        self.owned()
        need(first and len(fields) >= 9, "incomplete response")
        n, prompt, ms, dm, finish, accepted, offered, reuse = fields[1:9]
        n = int(n)
        prompt = int(prompt)
        reuse = int(reuse)
        fresh = prompt - reuse
        need(
            n == len(out)
            and (
                prompt == len(ids)
                or picture
                and picture.suffix == ".png"
                and len(ids) < prompt <= len(ids) + 1024
            )
            and finish in ("stop", "length")
            and 0 <= reuse <= prompt
            and int(accepted) == int(offered) == 0
            and resume in (None, reuse),
            "accounting " + str([fields[:9], len(out), len(ids)]),
        )
        need(not cold or reuse == 0, "cache hit")
        usage = NativeUsage(prompt, reuse, n, float(ms), float(dm))
        self.prompt_total += fresh
        self.output_total += n
        self.reused_total += reuse
        self.last_usage = usage
        return finish, out, usage


@contextlib.contextmanager
def reader(w, files):
    argv = [
        str(files["strata-vision.exe"]),
        "--mmproj",
        str(files["mmproj-F16.gguf"]),
        "--model",
        w.args[w.args.index("--model") + 1],
        "--threads",
        "4",
        "--max-tokens",
        "768",
    ]
    env = w.env.copy()
    env["CUDA_VISIBLE_DEVICES"] = "-1"
    with open(os.devnull, "wb") as err:
        w.owned()
        child = sp.Popen(
            argv,
            cwd=w.folder,
            env=env,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=err,
            creationflags=sp.CREATE_NO_WINDOW | 4,
        )
        th = None
        try:
            w.job.assign(child)
            entry = dict(pid=child.pid, identity=process_identity(child.pid))
            buf = queue.Queue(12)

            def own():
                w.owned()
                need(
                    entry["identity"]
                    and w.job.contains(entry)
                    and child.poll() is None
                    and process_identity(child.pid) == entry["identity"],
                    "unverified reader",
                )

            def read():
                for _ in range(10):
                    line = child.stdout.readline(1025)
                    buf.put(line)
                    if not line or len(line) > 1024:
                        break

            def result(status, limit):
                until = time.monotonic() + limit
                while time.monotonic() < until:
                    own()
                    try:
                        line = buf.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    need(
                        0 < len(line) <= 1024 and line.split()[0] == status,
                        "vision protocol: " + str(line[:80]),
                    )
                    return line.split()
                raise TimeoutError("no vision response")

            own()
            b.resume_windows_process(child.pid)
            th = threading.Thread(target=read, daemon=True)
            th.start()
            start = result(b"READY", 120)
            dim = int(start[1])
            need(dim == 2304 and start[2] == b"own", "reader width")

            def encode(p):
                own()
                out = p.with_suffix(".bin")
                need(
                    not out.exists()
                    and not out.is_symlink()
                    and p.parent == w.folder
                    and p.suffix == ".png",
                    "unexpected output",
                )
                child.stdin.write(("ENC " + p.name + " " + out.name + "\n").encode())
                child.stdin.flush()
                n = int(result(b"OK", 80)[1])
                own()
                need(
                    1 <= n <= 768
                    and out.is_file()
                    and not out.is_symlink()
                    and n * dim * 2 <= out.stat().st_size <= n * dim * 4 + 65536,
                    "encoded size "
                    + str((n, dim, out.stat().st_size if out.exists() else None)),
                )
                return n, out

            yield encode
            own()
            child.stdin.write(b"QUIT\n")
            child.stdin.flush()
            need(child.wait(timeout=12) == 0, "reader shutdown")
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)
            if th:
                th.join(4)
                need(not th.is_alive(), "vision thread")
