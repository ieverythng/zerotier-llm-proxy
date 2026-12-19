"""Conservative, read-only gate for the stock two-tier headroom ladder."""

import time

from .civilian_admission import EARLY_ABORT, require_memory

STEP_MIB = 256
MAX_MIB = 8192
RAM_REQUIRED = EARLY_ABORT[0] + 256
VRAM_REQUIRED = EARLY_ABORT[1] + 128
_SNAPSHOT_FIELDS = ('at', 'ram_mib', 'vram_mib')


def _budget(value):
    return type(value) is int and 2048 <= value <= MAX_MIB and value % STEP_MIB == 0


def _number(value, *, integer=False, floor=0):
    return type(value) in ((int,) if integer else (int, float)) and floor <= value <= 10**12


def _snapshot(value):
    return isinstance(value, dict) and all(_number(value.get(k)) for k in _SNAPSHOT_FIELDS)


def _closed_trial(trial, previous_budget, previous_start, next_start, tier):
    if not isinstance(trial, dict) or trial.get('tier') != tier or type(trial.get('budget_mib')) is not int:
        return False
    if trial['budget_mib'] != previous_budget or trial.get('clean_closed') is not True:
        return False
    started, closed = trial.get('started_at'), trial.get('closed_at')
    if not (_number(started) and _number(closed) and previous_start['at'] <= started < closed <= next_start['at']):
        return False
    bound = trial.get('start_snapshot')
    if not _snapshot(bound) or any(bound[k] != previous_start[k] for k in _SNAPSHOT_FIELDS):
        return False
    try:
        require_memory(previous_start, startup=True, now=started)
    except RuntimeError:
        return False
    cases = trial.get('cases')
    return (isinstance(cases, (list, tuple)) and len(cases) == 2
            and all(isinstance(row, dict) and type(row.get('correct')) is bool for row in cases)
            and [row.get('case') for row in cases] == ['ticket', 'copy']
            # This is a memory/throughput diagnostic, not a quality promotion. Keep the
            # ticket failure visible; require the identical, sustained, exact notice.
            and cases[1]['correct'] and cases[1].get('fresh_input')==190
            and cases[1].get('actual_input')==190 and cases[1].get('reused_input')==0
            and cases[1].get('actual_output')==136 and _number(cases[1].get('decode_tps'), floor=1e-9))


def _complete_measurements(trial):
    final = trial.get('final_ssd')
    return (trial.get('guard_reason', False) is None
            and _number(trial.get('guard_samples'), integer=True, floor=1)
            and all(_number(trial.get(k)) for k in ('min_ram_mib', 'min_vram_mib'))
            and isinstance(final, dict)
            and all(_number(final.get(k), integer=True) for k in ('layer_calls', 'ring_hits', 'reads'))
            and all(_number(final.get(k)) for k in ('read_gib', 'wait_s'))
            and _number(trial.get('effective_ssd_experts'), integer=True)
            and type(trial.get('pin_backoff')) is bool
            and ('prior_effective_ssd_experts' not in trial
                 or _number(trial['prior_effective_ssd_experts'], integer=True)))


def next_step(previous_budget, trial, next_start_snapshot, previous_start_snapshot, *, tier):
    """Return a JSON-safe stop/advance ruling; never launch or change reserves.

    The launcher supplies trusted evidence, including Unix seconds for started_at
    and closed_at, and its actual historical startup sample in start_snapshot.
    Caller must bind any optional prior effective SSD count to the immediately
    lower rung for this same tier. See the field checks above for the receipt shape.
    A later launch must repeat startup admission; a ruling isn't an admission lease.
    """
    def rule(reason, *, advance=False, **evidence):
        return dict(ruling='advance' if advance else 'stop', reason=reason,
                    next_budget_mib=previous_budget + STEP_MIB if advance else None, **evidence)

    if tier not in ('Balanced', 'Ultra') or not _budget(previous_budget):
        return rule('invalid_tier_or_budget')
    if not _snapshot(next_start_snapshot) or not _snapshot(previous_start_snapshot):
        return rule('invalid_start_snapshot')
    try:
        require_memory(next_start_snapshot, startup=True, now=time.time())
    except RuntimeError:
        return rule('next_start_admission_refused')
    if not _closed_trial(trial, previous_budget, previous_start_snapshot, next_start_snapshot, tier):
        return rule('trial_not_bound_or_unsuccessful')
    if not _complete_measurements(trial):
        return rule('invalid_guard_or_placement_evidence')
    if trial['pin_backoff']:
        return rule('pin_backoff')
    effective = trial['effective_ssd_experts']
    prior = trial.get('prior_effective_ssd_experts')
    if effective == 0 or (prior is not None and effective >= prior):
        return rule('ssd_expert_plateau')
    if previous_budget >= MAX_MIB:
        return rule('budget_ceiling')

    ram_delta = next_start_snapshot['ram_mib'] - previous_start_snapshot['ram_mib']
    vram_delta = next_start_snapshot['vram_mib'] - previous_start_snapshot['vram_mib']
    ram = trial['min_ram_mib'] - STEP_MIB + min(0, ram_delta)
    vram = trial['min_vram_mib'] + min(0, vram_delta)
    evidence = dict(projected_ram_mib=ram, projected_vram_mib=vram,
                    required_ram_mib=RAM_REQUIRED, required_vram_mib=VRAM_REQUIRED)
    if ram < RAM_REQUIRED or vram < VRAM_REQUIRED:
        return rule('projected_headroom_below_cushion', **evidence)
    return rule('projected_headroom_meets_cushion', advance=True, **evidence)
