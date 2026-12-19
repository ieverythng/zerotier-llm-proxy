"""Fail-closed physical memory gates for the isolated stock Compact backend (MiB)."""
import math
import time
from contextlib import contextmanager

from scripts.windows.local_model_supervisor import SupervisorLock


# Measured Compact startup requirements and conservative early-abort margins.
# Neither an admission check nor polling can guarantee a minimum between samples.
FLOORS = (1024, 512)
EARLY_ABORT = (1536, 896)
COMPACT_START = (3500, 12500)


def require_memory(sample, *, startup=False, now=None):
    if not isinstance(sample, dict):
        raise RuntimeError('No physical memory sample; refusing to advance.')
    at, ram, vram = (sample.get(key) for key in ('at', 'ram_mib', 'vram_mib'))
    if any(type(n) not in (int, float) or not math.isfinite(n) or n < 0 for n in (at, ram, vram)):
        raise RuntimeError('Incomplete physical memory sample; refusing to advance.')
    if not 0 <= (time.time() if now is None else now) - at <= 2:
        raise RuntimeError('Stale physical memory sample; refusing to advance.')
    minimum_ram, minimum_vram = COMPACT_START if startup else EARLY_ABORT
    if ram < minimum_ram or vram < minimum_vram:
        raise RuntimeError(f'Free RAM/VRAM {ram:g}/{vram:g} MiB; minimum {minimum_ram}/{minimum_vram} MiB.')


def require_stopped(status):
    if (status.get('state') != 'stopped' or status.get('running') is not False
            or status.get('owned') is not False or status.get('busy') is not False
            or status.get('occupied_ports') != []):
        raise RuntimeError('Shared stack is not verified stopped; native startup refused.')


def compact_session(selection, *, qualifying=False):
    """Return the supported stock invocation only; never translate arbitrary flags."""
    cfg = selection['requested_configuration']
    if cfg['backend_kind'] != 'strata-native' or cfg['registered_model_ref'] != 'stock-qwen4-compact':
        raise ValueError('This private session supports only stock Strata Compact.')
    if cfg['decoding'] != {'temperature':0, 'seed':13, 'thinking':False} or cfg['runtime_settings'] != {
        'kv':'int8','chunk':512,'slots':1,'ple_io':'direct','mtp':False,'loop':False}:
        raise ValueError('Native adapter cannot reproduce these settings; nothing was loaded.')
    vision = cfg['vision_mode'] == 'cpu'
    if cfg['vision_mode'] not in ('off','cpu') or (not vision and selection['preferences']['criteria']['vision'] == 'require'):
        raise ValueError('Native session cannot meet this vision requirement.')
    context, cap = cfg['context_positions'], cfg['output_ceiling']
    if context not in (8192, 100352) or type(cap) is not int or not 1 <= cap <= min(20000, context-32):
        raise ValueError('Native context or output ceiling outside verified launcher limits.')
    if not qualifying and any(selection['preferences']['criteria'][m]=='require' for m in ('input_context','decode','prefill')):
        raise ValueError('Required performance is not bound to a verified local trial.')
    return context, cap, vision


def require_compact_ready(info, ready, *, context, chunk, vision):
    return require_stock_ready(info,ready,tier='Compact',context=context,chunk=chunk,vision=vision)


def require_stock_ready(info, ready, *, tier, context, chunk, vision):
    if tier not in ('Compact','Balanced','Ultra') or (tier != 'Compact' and (vision or context != 8192 or chunk != 512)):
        raise ValueError('Only the bounded 8K stock text comparison supports alternate packs.')
    if not info or not info.startswith('INFO ') or ready.split()[:2] != ['READY',str(context)]:
        raise RuntimeError('Missing or mismatched native readiness.')
    pairs = [part.partition('=') for part in info.split()[1:]]
    data = {k:v for k,sep,v in pairs if sep}
    expected = {'engine':'strata-q4-lite-serve-0','arch':'qwen4exp_q4_lite','backend':'cuda',
                'model':f'Qwen4-35B-A3B-{tier}.strata','chunk':str(chunk),'images':str(int(vision)),
                'spec':'off','loop':'0'}
    if len(data) != len(pairs) or any(data.get(k) != v for k,v in expected.items()):
        raise RuntimeError('Native engine reported a different model, backend or effective settings.')


@contextmanager
def reserve_native(lifecycle, sample):
    # The canonical Windows supervisor locks byte 0 of this exact state file for
    # its whole lifetime. A separate civilian-only lock would not exclude it.
    with SupervisorLock(lifecycle.state_dir):
        require_stopped(lifecycle.status())
        require_memory(sample(), startup=True)
        yield
