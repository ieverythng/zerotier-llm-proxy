"""Direct physical telemetry for the isolated Compact qualification process only."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import time

PIN='7447343749c308bcb298d1b98d41356fca34f4fa8fc362be07add4cfec3d5105'
REL=Path('.runtime/inkling-qualification/bench_trial.py')


def load_pinned_sampler(root):
    p=root/REL
    with p.open('rb') as h:
        raw=h.read(256*1024+1)
    if len(raw)>256*1024 or hashlib.sha256(raw).hexdigest()!=PIN:
        raise RuntimeError('Pinned direct sampler unavailable.')
    ns={'__file__':str(p),'__name__':'compact_trial_nvml_pinned'}
    exec(compile(raw,str(p),'exec'),ns)
    return ns['Sampler']()


@contextmanager
def qualification_sampler(bench, console, root, *, factory=load_pinned_sampler):
    """Use exactly the existing sampling interval, units, freshness and reserve gates.

    Call only in the isolated trial process, never inside a production service.
    """
    native=factory(root)
    a,b=bench.sample,console.sample
    def read():
        start=time.time()
        values=native.sample()
        return {'at':start,'ram_mib':values['ram_gib']*1024,'vram_mib':int(values['gpu_free_mib'])}
    try:
        bench.sample=console.sample=read
        yield PIN
    finally:
        bench.sample,console.sample=a,b
        native.close()
