"""Standalone Balanced text trial. Each input line is a separate request; /quit exits."""
import argparse
import os
from pathlib import Path
from queue import Empty, Queue
import sys
import tempfile
import threading
import time
import unicodedata

# -I ignores PYTHONPATH, the caller's directory and user-site packages.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench import DATA, ENGINE, HOST, OUT, PLE, Engine, Prompt, StackLifecycle, require_stock_ready, sample
from compare_notice_budget import bounded_read, placement
from compare_ring_at_boundary import gpu_count, load_source, project_start, verify_pins
from compare_stock_tiers import ArtifactSnapshot, host_facts, require_stopped

SOURCE = OUT / 'notice-run-20261206-053540Z'
_BASE = os.environ.get('WATSON_BALANCED_BASE_PYTHON')
BASE = Path(_BASE).resolve() if _BASE and Path(_BASE).is_absolute() else None
BUDGET, GROUP_SECONDS, MAX_LINE = 4608, 600, 32768


def paths():
    root = OUT.parents[1]
    return {'Balanced': DATA/'Qwen4-35B-A3B-Balanced.strata', 'engine': ENGINE, 'ple': PLE,
            'tokenizer': DATA/'tokenizer/tokenizer.json', 'template': DATA/'tokenizer/chat_template.jinja',
            'build': ENGINE.parent/'BUILD.json', 'workload': root/'local_stack/civilian_tier_trial.py',
            'admission': root/'local_stack/civilian_admission.py', **{p.name:p for p in ENGINE.parent.glob('*.dll')}}


def check_ready(worker, folder, source):
    require_stock_ready(worker.info, worker.ready, tier='Balanced', context=8192, chunk=512, vision=False)
    disk, backoff = placement(bounded_read(folder/'engine-8192-512-0.stderr.log'), BUDGET)
    if (backoff or disk != source['effective_ssd_experts'] or
            gpu_count({'info':worker.info}) != source['vram_experts']):
        raise ValueError('Native expert placement differs from the verified 4608 MiB rung.')


def terminal_io(fn, worker, deadline):
    """Never hold the reservation indefinitely on a blocked console/redirected pipe."""
    result = Queue(maxsize=1)
    def run():
        try: result.put((True, fn()))
        except Exception as exc: result.put((False, exc))
    thread = threading.Thread(target=run, daemon=True)
    while True:
        left = deadline - time.monotonic()
        if left <= 0: raise TimeoutError('Balanced session lifetime expired.')
        if worker.guard.reason or worker.process.poll() is not None:
            raise RuntimeError('Balanced engine or physical memory guard stopped.')
        if thread.ident is None: thread.start()
        try: ok, value = result.get(timeout=min(.25, left))
        except Empty: continue
        if not ok: raise value
        return value


def chat(worker, deadline, read, write):
    def say(text): terminal_io(lambda: write(text), worker, deadline)
    say('Balanced READY | public text only, one independent line per turn | 8192 context, 256 output | /quit exits')
    while True:
        if sys.stdin.isatty(): say('Balanced >')
        line = terminal_io(lambda: read(MAX_LINE+2), worker, deadline)
        if not line: return
        text = line.rstrip('\r\n')
        if len(text) > MAX_LINE: raise ValueError('Input line too long; closing session.')
        if text.strip() == '/quit': return
        if not text.strip(): continue
        if '<|' in text or any(unicodedata.category(c) in ('Cf','Cc') for c in text):
            say('Reserved or control text refused.'); continue
        result = worker.infer(text, cap=256, timeout=180)
        say(''.join(c for c in result['text'] if c in '\n\t' or unicodedata.category(c) not in ('Cf','Cc')) or '[no visible answer]')


def show_headroom():
    """No model load, file hashing, reservation or shared-stack mutation."""
    from math import ceil
    life = StackLifecycle(registry_path=HOST/'config/models.json', state_dir=HOST/'.runtime/local-stack', runtime_root=HOST)
    require_stopped(life.status())
    source, _, _ = load_source(SOURCE, 'Balanced', BUDGET)
    v = sample()
    needs = [ceil(max(floor, source['start_snapshot'][key] - source[low] + reserve)) for key, low, floor, reserve in (
        ('ram_mib','min_ram_mib',3500,1792), ('vram_mib','min_vram_mib',12500,1024))]
    print(f"Balanced free RAM / VRAM: {int(v['ram_mib']):,} / {int(v['vram_mib']):,} MiB; "
          f"target at startup: {needs[0]:,} / {needs[1]:,} MiB.", flush=True)
    project_start(source, v)
    print('Headroom check passed, not reserved. Placement will be checked on launch.', flush=True)


def launch():
    from importlib.metadata import version
    if Path(sys.executable).resolve() != BASE or (version('tokenizers'),version('jinja2')) != ('0.22.1','3.1.6'):
        raise ValueError('Set WATSON_BALANCED_BASE_PYTHON to the absolute verified staged Python and use the pinned tokenizer.')
    life = StackLifecycle(registry_path=HOST/'config/models.json', state_dir=HOST/'.runtime/local-stack', runtime_root=HOST)
    require_stopped(life.status())
    source, conditions, _ = load_source(SOURCE, 'Balanced', BUDGET)
    project_start(source, sample())
    files = ArtifactSnapshot(paths())
    host = host_facts()
    verify_pins(conditions, files.hashes(), host, 'Balanced')
    prompt = Prompt()
    def reserved(observed):
        project_start(source, observed)
        if host_facts() != host or paths() != files.paths:
            raise ValueError('Host identity or runtime files changed.')
        files.check()
        project_start(source, sample())
    deadline = time.monotonic() + GROUP_SECONDS
    with tempfile.TemporaryDirectory(prefix='watson-balanced-') as tmp:
        folder = Path(tmp)
        with Engine(folder, prompt, 8192, 512, False, tier='Balanced', stress_budget_mib=BUDGET,
                    notice_ring_slots=256, notice_preflight=reserved, stress_deadline=deadline) as worker:
            files.check()
            check_ready(worker, folder, source)
            chat(worker, deadline, sys.stdin.readline, lambda line: print(line, flush=True))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--check', action='store_true', help='Report RAM and VRAM headroom without loading a model.')
    args = cli.parse_args()
    try:
        if args.check: show_headroom()
        else: launch()
    except (KeyboardInterrupt, BrokenPipeError): raise SystemExit(1)
    except (RuntimeError, ValueError, OSError) as exc:
        # Do not echo native output, input fragments or file contents on errors.
        raise SystemExit(f'Balanced stopped ({type(exc).__name__}): check the stopped shared stack, staged files, placement and free memory.') from None
