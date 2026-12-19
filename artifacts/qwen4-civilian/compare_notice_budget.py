"""Cold stock 8K ticket + 136-token notice comparator; ladder requires explicit confirmation."""
import argparse
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import time

from compare_stock_tiers import (ArtifactSnapshot, DATA, ENGINE, HOST, OUT, PINS, PLE,
                                 Prompt, StackLifecycle, host_facts, require_memory,
                                 require_stopped, run_stress_tier, run_tier, sample)
from local_stack.civilian_headroom_ladder import next_step

TIERS = ('Balanced', 'Ultra')
BUDGETS = range(2048, 8193, 256)
MAX_EVIDENCE_BYTES = 1024 * 1024
ARM = 'notice-ladder'
BOUNDARIES = frozenset({'next_start_admission_refused', 'pin_backoff', 'ssd_expert_plateau',
                        'budget_ceiling', 'projected_headroom_below_cushion'})
_PLACEMENT = re.compile(rb'^q4lite tier: (\d{1,5}) experts \([\d.]+ %\) stay in the model file '
                        rb'\(RAM budget (\d{1,5}) MiB\): read through a pinned ring of (\d{1,5}) slots '
                        rb'when a layer selects them\r?$', re.MULTILINE)
_ZERO = re.compile(rb'^drive reads of experts: 0 \(every expert was in VRAM or pinned RAM\)\r?$', re.MULTILINE)
_BACKOFF = re.compile(rb'pinning [\d.]+ MiB of RAM failed|RAM tier shrinks|could not pin RAM|pin[- ]backoff', re.IGNORECASE)


def measure(engine, sampler, emit, *, repeat):
    if repeat != 0:
        raise ValueError('This comparator has one fixed fixture.')
    for row in run_tier(engine, sampler)['cases']:
        emit(row)


def bounded_read(path):
    with path.open('rb') as stream:
        raw = stream.read(MAX_EVIDENCE_BYTES + 1)
    if not raw or len(raw) > MAX_EVIDENCE_BYTES:
        raise ValueError('Missing or oversized stage evidence.')
    return raw


def placement(log, budget):
    hits = _PLACEMENT.findall(log)
    zero = _ZERO.search(log) is not None
    if len(hits) == 1 and not zero:
        experts, reported_budget, slots = map(int, hits[0])
        if reported_budget != budget or slots != 256 or experts > 10240:
            raise ValueError('Placement does not match the rung budget and ring.')
    elif not hits and zero:
        experts = 0
    else:
        raise ValueError('Missing or ambiguous native placement.')
    return experts, bool(_BACKOFF.search(log))


def number(value, *, integer=False, minimum=0):
    return type(value) in ((int,) if integer else (int, float)) and minimum <= value <= 10**12


def read_receipt(folder, tier, budget, weight_hash, prior):
    """Consume only a completed single-owner stage from this exact new rung directory."""
    journal = bounded_read(folder / 'stages.jsonl')
    log = bounded_read(folder / 'engine-8192-512-0.stderr.log')
    rows = [json.loads(line) for line in journal.splitlines()]
    if ([row.get('stage') for row in rows] != ['admitted', 'ready', 'case', 'case', 'final']
            or any(row.get('tier') != tier or row.get('arm') != ARM for row in rows)):
        raise ValueError('Ambiguous native closure or wrong stage identity.')
    admitted, ready, ticket, copy, final = rows
    if any(admitted.get(key) != expected for key, expected in
           dict(repeat=0, context=8192, output_ceiling=256, ram_budget_mib=budget,
                ring_slots=256, weights_sha256=weight_hash).items()):
        raise ValueError('Admitted conditions differ from the rung request.')
    instance = ready.get('instance_id')
    if not isinstance(instance, str) or not re.fullmatch('[a-f0-9]{32}', instance):
        raise ValueError('Missing native instance identity.')
    cases = [ticket.get('observation'), copy.get('observation')]
    if (not all(isinstance(row, dict) and type(row.get('correct')) is bool for row in cases)
            or [row.get('case') for row in cases] != ['ticket', 'copy']
            or cases[1]['correct'] is not True
            or any(type(cases[1].get(k)) is not int or cases[1][k] != v for k, v in
                   dict(fresh_input=190, actual_input=190, actual_output=136, reused_input=0).items())
            or not number(cases[1].get('decode_tps'), minimum=1e-9)):
        raise ValueError('Require a recorded ticket outcome and the exact cold 190-input/136-output notice.')
    counters = final.get('final_ssd')
    if (not isinstance(counters, dict)
            or not all(number(counters.get(k), integer=True) for k in ('layer_calls', 'ring_hits', 'reads'))
            or not all(number(counters.get(k)) for k in ('read_gib', 'wait_s'))
            or not number(final.get('guard_samples'), integer=True, minimum=1)
            or not all(number(final.get(k)) for k in ('min_ram_mib', 'min_vram_mib'))
            or final.get('guard_reason') is not None):
        raise ValueError('Missing or invalid final guard/SSD counters.')
    experts, backoff = placement(log, budget)
    start = admitted['start_snapshot']
    started_at, closed_at = admitted['started_at'], final['closed_at']
    if (not isinstance(start, dict) or not all(number(start.get(k)) for k in ('at', 'ram_mib', 'vram_mib'))
            or not number(started_at) or not number(closed_at) or not start['at'] <= started_at < closed_at):
        raise ValueError('Missing or invalid startup/closure evidence.')
    require_memory(start, startup=True, now=started_at)
    receipt = dict(tier=tier, budget_mib=budget, clean_closed=True, start_snapshot=start,
                   started_at=started_at, closed_at=closed_at, cases=cases, guard_reason=None,
                   guard_samples=final['guard_samples'], min_ram_mib=final['min_ram_mib'], min_vram_mib=final['min_vram_mib'],
                   final_ssd=counters, effective_ssd_experts=experts, pin_backoff=backoff,
                   instance_id=instance, weights_sha256=weight_hash,
                   source_sha256={'journal': hashlib.sha256(journal).hexdigest(), 'stderr': hashlib.sha256(log).hexdigest()})
    if prior is not None:
        receipt['prior_effective_ssd_experts'] = prior
    return receipt


def append_event(journal, **event):
    journal.write(json.dumps(event, allow_nan=False, sort_keys=True) + '\n')
    journal.flush()
    os.fsync(journal.fileno())


def run_ladder(directory, tiers, *, prompt, life, files, hashes, host):
    """All starts are serial; an exception or an invalid gate result ends the whole run."""
    if not tiers or any(tier not in TIERS for tier in tiers) or len(tiers) != len(set(tiers)):
        raise ValueError('Invalid ladder tiers.')
    if 'notice_ladder' not in inspect.signature(run_stress_tier).parameters:
        raise RuntimeError('Installed runner has not enabled the explicit ladder contract.')
    seen_instances = set()
    with (directory / 'ladder.jsonl').open('x', encoding='utf-8', newline='\n') as journal:
        for tier in tiers:
            prior = None
            for budget in BUDGETS:
                rung = directory / f'{tier.lower()}-{budget}'
                try:
                    require_stopped(life.status())
                    files.check()
                    if host_facts() != host:
                        raise RuntimeError('Deployment changed before ladder startup.')
                    # Rung 2048 is always a new cold startup; no earlier receipt is reusable.
                    if prior is None:
                        require_memory(sample(), startup=True)
                    rung.mkdir()
                    append_event(journal, stage='attempt', tier=tier, budget_mib=budget)
                    run_stress_tier(rung, tier, arm=ARM, budget=budget, repeat=0, prompt=prompt,
                                    life=life, files=files, hashes=hashes, host=host, workload=measure,
                                    notice_ladder=True)
                    trial = read_receipt(rung / tier, tier, budget, hashes[tier], prior)
                    if trial['instance_id'] in seen_instances:
                        raise ValueError('Native instance was reused; refusing further starts.')
                    seen_instances.add(trial['instance_id'])
                    append_event(journal, stage='closed', trial=trial)
                    require_stopped(life.status())
                    files.check()
                    if host_facts() != host:
                        raise RuntimeError('Deployment changed after ladder closure.')
                    next_start = sample()
                    if (not isinstance(next_start, dict) or not number(next_start.get('at'))
                            or not trial['closed_at'] <= next_start['at'] <= time.time()
                            or time.time() - next_start['at'] > 2):
                        raise ValueError('Post-closure sample is stale or unbound.')
                    decision = next_step(budget, trial, next_start, trial['start_snapshot'], tier=tier)
                    append_event(journal, stage='decision', tier=tier, budget_mib=budget,
                                 next_start_snapshot=next_start, decision=decision)
                    if (decision['ruling'] == 'stop' and decision.get('next_budget_mib') is None
                            and decision['reason'] in BOUNDARIES):
                        break
                    if (decision['ruling'] != 'advance' or budget == BUDGETS[-1]
                            or type(decision.get('next_budget_mib')) is not int
                            or decision['next_budget_mib'] != budget + BUDGETS.step):
                        raise ValueError('Invalid placement/safety receipt or nonadjacent ladder ruling.')
                    prior = trial['effective_ssd_experts']
                except BaseException as exc:
                    append_event(journal, stage='fault', tier=tier, budget_mib=budget, error_type=type(exc).__name__)
                    raise


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--tier', choices=TIERS, help='One tier (required in single-rung mode; ladder defaults to both).')
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument('--ram-budget-mib', type=int, choices=(1536, 2048), help='Original independent comparator.')
    mode.add_argument('--confirmed-ladder', action='store_true', help='Cold serial rungs from 2048 through at most 8192 MiB per tier.')
    args = cli.parse_args()
    if not args.confirmed_ladder and args.tier is None:
        cli.error('--tier is required with --ram-budget-mib')
    if args.confirmed_ladder and 'notice_ladder' not in inspect.signature(run_stress_tier).parameters:
        cli.error('Runner has not enabled the explicit ladder contract.')
    tiers = (args.tier,) if args.tier else TIERS
    root = Path(__file__).resolve().parents[2]
    life = StackLifecycle(registry_path=HOST/'config/models.json', state_dir=HOST/'.runtime/local-stack', runtime_root=HOST)
    require_stopped(life.status()); require_memory(sample(), startup=True)
    host = host_facts()
    paths = {tier: DATA/f'Qwen4-35B-A3B-{tier}.strata' for tier in tiers}
    paths.update(engine=ENGINE, ple=PLE, tokenizer=DATA/'tokenizer/tokenizer.json', template=DATA/'tokenizer/chat_template.jinja',
                 build=ENGINE.parent/'BUILD.json', bench=OUT/'bench.py', runner=OUT/'compare_stock_tiers.py',
                 driver=Path(__file__), workload=root/'local_stack/civilian_tier_trial.py', admission=root/'local_stack/civilian_admission.py')
    if args.confirmed_ladder:
        paths['gate'] = root/'local_stack/civilian_headroom_ladder.py'
    paths.update({p.name:p for p in ENGINE.parent.glob('*.dll')})
    files = ArtifactSnapshot(paths); hashes = files.hashes()
    for key in (*tiers, 'engine','ple','tokenizer','template'):
        if hashes[key] != PINS[key]: raise ValueError('Pinned artifact mismatch before startup.')
    folder = OUT/datetime.now(timezone.utc).strftime('notice-run-%Y%m%d-%H%M%SZ'); folder.mkdir()
    conditions = dict(host=host, sha256=hashes, tier=args.tier, context=8192, output_ceiling=256,
                      chunk=512, kv='int8', slots=1, vision=False, temperature=0, seed=13,
                      expert_ram_budget_mib=args.ram_budget_mib, ssd_ring_slots=256, ple_io='direct',
                      ram_reserve_mib=3277, vram_reserve_mib=2048, workload='watson.civilian_stock_tier_text.v1')
    if args.confirmed_ladder:
        conditions.update(tiers=tiers, expert_ram_budget_mib=list(BUDGETS), maximum_cold_starts_per_tier=len(BUDGETS))
    with (folder/'conditions.json').open('x', encoding='utf-8') as out:
        json.dump(conditions,out,allow_nan=False,indent=2)
        out.flush(); os.fsync(out.fileno())
    if args.confirmed_ladder:
        run_ladder(folder, tiers, prompt=Prompt(), life=life, files=files, hashes=hashes, host=host)
    else:
        run_stress_tier(folder,args.tier,arm='notice-only',budget=args.ram_budget_mib,repeat=0,
                        prompt=Prompt(),life=life,files=files,hashes=hashes,host=host,workload=measure)


if __name__ == '__main__': main()
