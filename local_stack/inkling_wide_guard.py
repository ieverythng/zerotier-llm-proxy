"""Fail-closed process/physical guard for the measured Original Inkling rungs only."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import re
import threading
import time

from .registry import StackError

MODEL = 'inkling2-mini-long'
BASE = 150016
RAM, VRAM, SCRATCH = 1280, 512, 256
MAX_AGE = 5
# Peak free-memory losses rounded up from closed, pinned qualification receipts.
# Other contexts have no basis for an interpolated admission.
COSTS = {175104: (2173, 14055), 200192: (2454, 14429)}
PINS = {
    'engine': 'afacc8866e5a0dd10de8be7515ddef8eade001712574c13b3ad6054cf68dc888',
    'path': '6a32c10cbd009fcbb0e727655f7418299fc03336a92cd5a2dc6d28aa9e88d7ff',
    'mmproj': '233287272ec5ac39b4168677aba54a4c024f202410f5629fac1830e1059f8abb',
    'bench_trial.py': '7447343749c308bcb298d1b98d41356fca34f4fa8fc362be07add4cfec3d5105',
    'wddm_memory.py': 'fe1a15caaec3c474a7b2c99cb9bfb102ec5b581af014c6998e20a9163ac15f61',
}
DLL_PIN = '425b62714442d6a606eb12d4726bc1a5f37f84691da7b4549a9ab61a94900693'
KV = re.compile(rb'\b([A-Za-z0-9_-]+)\s+KV buffer size\s*=\s*([0-9.]+)\s*MiB')


def guarded(model_id, context):
    return model_id == MODEL and type(context) is int and context > BASE


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def recipe(model, context):
    expected = dict(kv_cache='q4_0',gpu_layers='auto',batch_size=128,ubatch_size=32,mmproj_gpu=False,
                    load_mode='dio',image_min_tokens=0,reasoning='auto',reasoning_effort='low',reasoning_budget=128)
    if (context not in COSTS or model.get('id')!=MODEL or any(model.get(k)!=v for k,v in expected.items())
            or model.get('flash_attention','on')!='on' or model.get('extra_args')!=['--no-op-offload','--no-context-shift']
            or model.get('input')!=['text','image'] or model.get('max_output_tokens')!=10000):
        raise StackError('Unqualified widened Original Inkling recipe.',503)
    # Keep the canonical 150K fallback recipe independent of this fit override.
    return {**model,'fit_target_mib':768}


def enroll(root, model):
    qualified = root/'.runtime/inkling-qualification'
    helpers = {name: qualified/name for name in ('bench_trial.py','wddm_memory.py')}
    paths = {k:Path(model[k]) for k in ('engine','path','mmproj')}
    return verify_artifacts(paths,helpers)


def verify_artifacts(paths, helpers):
    def fingerprint(path):
        s=path.stat(); return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
    def inventory():
        return {p.name:p for p in paths['engine'].parent.iterdir() if p.suffix.lower()=='.dll'}
    dlls=inventory(); watched={**paths,**dlls,**helpers}
    before={name:fingerprint(path) for name,path in watched.items()}
    source={name:path.read_bytes() for name,path in helpers.items()}
    if (any(file_hash(paths[k])!=PINS[k] for k in paths)
            or any(digest(raw)!=PINS[k] for k,raw in source.items())
            or digest(json.dumps({k:file_hash(v) for k,v in dlls.items()},sort_keys=True,separators=(',',':')).encode())!=DLL_PIN):
        raise StackError('Widened Inkling artifact verification failed.',503)
    def verify():
        if inventory()!=dlls or before!={name:fingerprint(path) for name,path in watched.items()}:
            raise StackError('Widened Inkling artifacts changed.',503)
    verify()
    # Execute only the exact pinned bytes, never a cached or re-opened module.
    namespaces={}
    for name,raw in source.items():
        ns={'__file__':str(helpers[name]),'__name__':'inkling_wide_'+name.removesuffix('.py')}
        exec(compile(raw,str(helpers[name]),'exec'),ns)
        namespaces[name]=ns
    return verify, namespaces['bench_trial.py']['Sampler'], namespaces['wddm_memory.py']['WddmProcessMemory']


def physical(sample, ram, vram):
    values=(sample.get('ram_gib'),sample.get('gpu_free_mib'))
    if (any(type(x) not in (int,float) or not 0<=x<10**8 for x in values)
            or values[0]*1024<ram or values[1]<vram):
        raise StackError('Widened Inkling physical reserve refused.',503)


def cold_gate(sample, context):
    ram,vram=COSTS[context]
    physical(sample,max(3072,ram+RAM+SCRATCH),max(13000,vram+VRAM+SCRATCH))


def placement(log, context):
    # Caller passes a unique fresh startup log. Do not mix entries from past runs.
    with log.open('rb') as stream: raw=stream.read(2*1024**2+1)
    entries=KV.findall(raw); minimum={175104:1595.25,200192:1815.75}[context]
    if (len(raw)>2*1024**2 or not entries or any(re.fullmatch(rb'CUDA0',dev) is None for dev,_ in entries)
            or abs(sum(float(n) for _,n in entries)-minimum)>.05):
        raise StackError('Unverified or changed GPU-only KV placement.',503)


def capture_placement(stream, log, complete):
    """Drain trace output; persist only numeric startup placement evidence."""
    ready = b'srv  server_on_li: listening on '
    with stream, log.open('xb') as receipt:
        partial = False
        while line := stream.readline(4096):
            end = line.endswith(b'\n')
            if end and not partial and not complete.is_set():
                match = KV.search(line)
                if match and len(match[1]) <= 64 and len(match[2]) <= 24:
                    receipt.write(match[1]+b' KV buffer size = '+match[2]+b' MiB\n')
                if ready in line:
                    receipt.flush()
                    complete.set()
            partial = not end


class WideGuard:
    """One monitor per freshly spawned owner; stale reads cannot extend a lease."""
    def __init__(self, measure, wddm, owned, trip, *, clock=time.monotonic):
        self.measure,self.wddm,self.owned,self.trip=measure,wddm,owned,trip
        self.clock=clock
        self.lock=threading.Lock()
        self.halt=threading.Event()
        self.fault=None
        self.reference=None
        self.last_physical=self.last_wddm=None
        self.shared=None
        self.latest_physical=None
        self.started=clock()
        self.threads=[]

    def start(self):
        for target in (self._collect,self._watch):
            thread=threading.Thread(target=target,daemon=True)
            thread.start(); self.threads.append(thread)

    def stop(self):
        self.halt.set()

    def _fail(self, reason):
        with self.lock:
            if self.halt.is_set() or self.fault is not None: return
            self.fault=reason
        self.halt.set()
        self.trip(reason)

    def ingest(self, sample, wddm, sampled_at):
        physical(sample,RAM,VRAM)
        value=wddm.get('shared_mib')
        with self.lock:
            self.last_physical=sampled_at
            self.latest_physical=dict(sample)
            if (wddm.get('status')=='available' and wddm.get('identity_verified') is True
                    and wddm.get('cached') is False and type(value) in (int,float) and 0<=value<10**8):
                self.last_wddm=sampled_at; self.shared=value
                if self.reference is not None and (value>512 or value-self.reference>256):
                    raise StackError('Widened Inkling shared GPU memory exceeded its limit.',503)

    def _collect(self):
        try:
            with ExitStack() as stack:
                sampler=self.measure(); stack.callback(sampler.close)
                process=self.wddm(); stack.callback(process.close)
                while not self.halt.is_set():
                    if not self.owned():
                        raise StackError('Widened Inkling process identity changed.',503)
                    before=self.clock(); sample=sampler.sample(); stats=process.sample()
                    self.ingest(sample,stats,before)
                    self.halt.wait(.2)
        except Exception:
            self._fail('Physical reserve, ownership, or WDDM evidence failed.')

    def _watch(self):
        while not self.halt.wait(.2):
            with self.lock:
                now=self.clock()
                r=self.last_physical if self.last_physical is not None else self.started
                stale=now-r>MAX_AGE or (self.reference is not None and now-self.last_wddm>MAX_AGE)
            if stale:
                self._fail('Widened Inkling guard telemetry became stale.'); return

    def arm(self):
        with self.lock:
            now=self.clock()
            if (self.fault or self.halt.is_set() or self.last_wddm is None or self.last_physical is None
                    or not 0<=now-self.last_wddm<=3 or not 0<=now-self.last_physical<=3 or self.shared>512):
                raise StackError('Widened Inkling READY lacks fresh verified WDDM evidence.',503)
            physical(self.latest_physical,RAM+SCRATCH,VRAM+SCRATCH)
            self.reference=self.shared

    def check(self):
        with self.lock:
            now=self.clock()
            if (self.halt.is_set() or self.fault or self.reference is None
                    or not 0<=now-self.last_wddm<=MAX_AGE or not 0<=now-self.last_physical<=MAX_AGE
                    or self.shared>512 or self.shared-self.reference>256):
                raise StackError('Widened Inkling guard is not verified; no inference admitted.',503)
