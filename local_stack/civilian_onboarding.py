"""Bounded stock Compact text onboarding. No discovery, launch, fallback or persistent preference edits."""
from dataclasses import dataclass
import hashlib

from .civilian_admission import EARLY_ABORT, compact_session
from .civilian_profiles import digest, number, resolved_thresholds

DEPTH_WORKLOAD = 'bakery-ledger-recall-v1'
MAX_DEPTH = 100352


def depth_plan(selection, mode):
    if mode not in ('fit','exact'):
        raise ValueError('Choose find fit or try exact.')
    context, cap, vision = compact_session(selection,qualifying=True)
    if vision:
        raise ValueError('This depth observer measures text only; CPU vision will not be disabled or reported as tested.')
    ceiling = context - cap - 32  # Same template/engine margin as the native request path.
    requested = resolved_thresholds(selection['preferences'])['minimum_input_tokens']
    target = ceiling if requested is None else requested
    if not 128 <= target <= ceiling:
        raise ValueError('Input target and unchanged output allowance do not fit the selected allocation.')
    start = [512,2048,8192,16384,32768,49152,65536] if mode == 'fit' else []
    return [depth for depth in start if depth < target] + [target]


def approval(selection, mode):
    return digest('onboard-'+mode, {'selection':selection,'depths':depth_plan(selection,mode),'workload_id':DEPTH_WORKLOAD})


@dataclass(frozen=True)
class Probe:
    depth: int
    words: int
    text: str
    expected: str


def fixture(depth, words):
    number(depth,128,MAX_DEPTH,integer=True); number(words,0,MAX_DEPTH,integer=True)
    # The answer occurs once in the middle, not in the final instruction. Each stage has a distinct ticket.
    ticket = 'LOT-' + hashlib.sha256(f'bakery-depth-v1:{depth}'.encode()).hexdigest()[:8].upper()
    suffix = f'\nThe requested ticket is {ticket}.\n'
    text = (f'Bakery ledger {depth}. Read to the end.\n' + ' oat'*(words//2) + suffix + ' flour'*(words-words//2)
            + '\nCopy the requested ticket only.')
    return Probe(depth,words,text,ticket)


def make_probe(depth, count):
    """Use the real chat template/tokenizer. Refuse rather than round or silently shrink a trial."""
    words = depth
    for _ in range(10):
        probe = fixture(depth,words)
        size = count(probe.text)
        if size == depth:
            return probe
        words += depth - size
        if not 0 <= words <= MAX_DEPTH:
            break
    raise ValueError('Tokenizer could not produce the exact requested input depth.')


def run_stages(selection, mode, run_trial, record):
    stages = depth_plan(selection,mode)
    prefs = selection['preferences']; limits = resolved_thresholds(prefs)
    best = None
    for depth in stages:
        try:
            source = run_trial(depth)
            if (source['fresh_input'] != depth or source['reused_input'] != 0 or source['actual_input'] != depth or
                    source['requested_output'] != selection['requested_configuration']['output_ceiling']):
                reason = 'actual fresh depth or output allowance mismatch'
            elif not source['correct'] or source['actual_output'] <= 0 or source['stop_reason'] not in ('stop','eos'):
                reason = 'recall incorrect, truncated or incomplete'
            elif not (source['min_ram_mib'] >= EARLY_ABORT[0] and source['min_vram_mib'] >= EARLY_ABORT[1]):
                reason = 'sampled free memory below the early-abort threshold'
            else:
                if prefs['criteria']['decode']=='require' and (source['decode_tps'] is None or source['decode_tps']<limits['minimum_decode_tps']):
                    reason = 'required decode floor missed'
                elif prefs['criteria']['prefill']=='require' and (source['first_token_s'] is None or source['first_token_s']>limits['maximum_first_token_s']):
                    reason = 'required first-token limit missed'
                else:
                    reason = None
        except (ValueError,RuntimeError,OSError) as exc:
            record({'depth':depth,'status':'stopped','reason':str(exc),'maximum_verified_input':best})
            return best
        if reason is None:
            best = depth
        record({'depth':depth,'status':'stopped' if reason else 'passed','reason':reason,'invocation_id':source['invocation_id'],
                'actual_input':source['actual_input'],'actual_output':source['actual_output'],'requested_output':source['requested_output'],
                'min_ram_mib':source['min_ram_mib'],'min_vram_mib':source['min_vram_mib'],'maximum_verified_input':best})
        if reason:
            break
    return best
