"""Read-only Compact owner verification and explicit, generation-bound controls."""
import json
from pathlib import Path
import subprocess
import time
import uuid

from .civilian_balanced_deck import _local_file, PORT
from .civilian_last_resort_ui import Target
from .civilian_profiles import COMPACT_MODEL, COMPACT_TOTAL, COMPACT_INPUT, COMPACT_OUTPUT
from .runtime import listener_process, process_identity

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / '.runtime/local-model-deps/tui-rich15.0.0/Scripts/python.exe'
SCRIPT = ROOT / 'artifacts/qwen4-civilian/compact_serve.py'
LIMITS = dict(context=COMPACT_TOTAL,max_input_tokens=COMPACT_INPUT,max_output_tokens=COMPACT_OUTPUT)


def generation_id(value):
    if not isinstance(value,str) or str(uuid.UUID(value)) != value:
        raise ValueError('Unverified Compact generation.')
    return value


def observation(root, *, include_override=False):
    """Never connect or read bearer credentials to render the status."""
    try:
        row = json.loads(_local_file(root/'.runtime/local-compact-owner/state.json',8192))
        pid, identity = row['pid'], row['identity']
        generation = generation_id(row['generation'])
        if (row['state'] != 'ready' or row['model'] != COMPACT_MODEL or row['port'] != PORT
                or row.get('route') != 'direct_native' or not isinstance(row.get('instance'),str) or not row['instance']
                or type(row.get('total_context')) is not int or row['total_context'] != COMPACT_TOTAL
                or any(type(row.get(k)) is not int or row[k] != LIMITS[k] for k in ('max_input_tokens','max_output_tokens'))
                or type(pid) is not int or pid <= 0 or not isinstance(identity,dict) or not identity
                or type(row.get('expires')) not in (int,float) or not 0 < row['expires']-time.time() <= 10800
                or process_identity(pid) != identity or listener_process(PORT) != dict(pid=pid,identity=identity)):
            return None
        result = dict(generation=generation, **LIMITS)
        if include_override:
            result['override'] = row.get('override')
        return result
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return None


def override_target(observed, action):
    info = observed.get('override') if isinstance(observed,dict) else None
    if not isinstance(info,dict) or info.get('available') is not True:
        return None
    if action=='abort' and info.get('abort_unloads_native') is not True:
        return None
    target = Target('compact', observed.get('generation'), action,
                    info.get('active_request_id') if action=='abort' else None)
    return target if target.valid() else None


def _command(args, timeout, *, allowed=(0,)):
    if not PYTHON.is_file() or not SCRIPT.is_file():
        raise RuntimeError('Compact owner executable or script is not staged.')
    result = subprocess.run([str(PYTHON),'-I','-B',str(SCRIPT),*args], cwd=SCRIPT.parents[2],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=timeout,check=False)
    if result.returncode not in allowed or len(result.stdout or b'')>16384:
        raise RuntimeError('Compact command did not verify; check status before any retry.')
    return result


def check_cold_admission():
    from math import isfinite
    from .registry import StackError
    raw = _command(['preflight'],15,allowed=(0,2))
    try:
        row = json.loads(raw.stdout)
        if row.get('advisory') is not True or row.get('context') != COMPACT_TOTAL or row.get('model_started') is not False:
            raise ValueError()
        keys = ('available_ram_mib','minimum_ram_mib','free_vram_mib','minimum_vram_mib')
        ram, min_ram, vram, min_vram = (row[k] for k in keys)
        if any(type(n) not in (int,float) or not isfinite(n) or not 0 <= n < 1e8 for n in (ram,min_ram,vram,min_vram)):
            raise ValueError()
    except (AttributeError,KeyError,TypeError,ValueError) as exc:
        raise StackError('Compact cold preflight was unverified; no launch was attempted.',503) from exc
    if raw.returncode == 0 and row.get('passed') is True and ram >= min_ram and vram >= min_vram:
        return
    if ram < min_ram or vram < min_vram:
        raise StackError(f'Compact cold preflight refused: RAM {ram:,.1f}/{min_ram:,.1f} MiB; VRAM {vram:,.0f}/{min_vram:,.0f} MiB available/required. No launch or retry.',503)
    raise StackError('Compact cold preflight could not verify exclusive ownership or qualification. No launch or retry.',503)


def override(lifecycle, target):
    if target.owner!='compact' or not target.valid() or override_target(
            observation(lifecycle.runtime_root, include_override=True),target.action)!=target:
        raise RuntimeError('Compact override target changed.')
    command='abort-inference' if target.action=='abort' else 'force-stop'
    args=[command,'--generation',target.generation]
    if target.request_id:
        args+=['--request-id',target.request_id]
    submitted=json.loads(_command(args,10).stdout)
    if submitted.get('status')!='submitted' or submitted.get('generation')!=target.generation:
        raise RuntimeError('Compact override submission is unverified.')
    nonce=generation_id(submitted.get('nonce'))
    deadline=time.monotonic()+35
    while time.monotonic()<deadline:
        status=json.loads(_command(['status'],5).stdout)
        if status.get('generation')!=target.generation:
            raise RuntimeError('Compact generation changed after submission.')
        receipt=status.get('override_result')
        if isinstance(receipt,dict) and receipt.get('nonce')==nonce:
            if receipt.get('status') in ('refused','uncertain'):
                raise RuntimeError('Compact override not verified.')
            if (receipt.get('generation')==target.generation and receipt.get('action')==command
                    and receipt.get('request_id')==target.request_id and receipt.get('status')==
                    ('aborted' if target.action=='abort' else 'stopped')
                    and receipt.get('native_closed') is True and receipt.get('stack_closed') is True
                    and status.get('owned') is False and status.get('state')=='stopped'):
                return receipt
        time.sleep(.4)
    raise RuntimeError('Compact override closure not verified; do not retry automatically.')


def control(lifecycle, action, *, generation=None):
    """Explicit actions only. The owner performs authoritative admission and locks."""
    if action == 'stop':
        expected = generation_id(generation)
        found = observation(lifecycle.runtime_root)
        if found is None or found['generation'] != expected:
            raise RuntimeError('Compact owner changed; no stop requested.')
        args = ['stop','--generation',expected]
    elif action == 'start' and generation is None:
        from .civilian_admission import require_stopped
        require_stopped(lifecycle.status())
        if listener_process(PORT) is not None or observation(lifecycle.runtime_root) is not None:
            raise RuntimeError('The public loopback port already has an owner.')
        args = ['start']
    else:
        raise ValueError('Unknown Compact control.')
    if not PYTHON.is_file() or not SCRIPT.is_file():
        raise RuntimeError('Compact owner executable or script is not staged.')
    result = subprocess.run([str(PYTHON),'-I','-B',str(SCRIPT),*args], cwd=SCRIPT.parents[2],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                            timeout=480,check=False)
    if result.returncode:
        raise RuntimeError('Compact command did not verify; check status before any retry.')
    if action == 'stop':
        return None  # The owner drains asynchronously; the receipt is not closure.
    raw = result.stdout
    if not raw or len(raw)>8192:
        raise RuntimeError('Compact startup receipt is unverified.')
    launched = generation_id(json.loads(raw)['generation'])
    observed = observation(lifecycle.runtime_root)
    if observed is None or observed['generation'] != launched:
        raise RuntimeError('Compact startup is not verified; check status before retrying.')
    return observed
