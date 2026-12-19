"""Run an explicit stock Qwen4 256/384/256 ring comparison at a closed ladder rung."""

import argparse
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import time

from compare_notice_budget import (
    ARM as LADDER_ARM, BUDGETS, TIERS, _BACKOFF, _PLACEMENT, append_event,
    bounded_read, measure, number, read_receipt,
)
from compare_stock_tiers import (
    ArtifactSnapshot, DATA, ENGINE, HOST, OUT, PINS, PLE, Prompt, StackLifecycle,
    final_ssd_report, host_facts, require_memory, require_stopped, run_stress_tier, sample,
)

ARM = 'notice-ring'
RINGS = (256, 384, 256)
TARGET = 20
CONDITIONS = dict(context=8192, output_ceiling=256, chunk=512, kv='int8', slots=1,
                  vision=False, temperature=0, seed=13, ssd_ring_slots=256, ple_io='direct',
                  ram_reserve_mib=3277, vram_reserve_mib=2048, workload='watson.civilian_stock_tier_text.v1')


def load_source(folder, tier, budget):
    if tier not in TIERS or type(budget) is not int or budget not in BUDGETS:
        raise ValueError('Choose an approved stock tier and ladder budget.')
    raw_conditions = bounded_read(folder / 'conditions.json')
    raw_ladder = bounded_read(folder / 'ladder.jsonl')
    conditions = json.loads(raw_conditions)
    if (any(type(conditions.get(k)) is not type(v) or conditions[k] != v for k, v in CONDITIONS.items())
            or tier not in conditions.get('tiers', ()) or budget not in conditions.get('expert_ram_budget_mib', ())):
        raise ValueError('Source conditions do not match the fixed notice ladder.')
    rows = [json.loads(line) for line in raw_ladder.splitlines()]
    trials = [row['trial'] for row in rows if row.get('stage') == 'closed'
              and row['trial'].get('tier') == tier and row['trial'].get('budget_mib') == budget]
    if len(trials) != 1:
        raise ValueError('Require exactly one closed source trial at the requested rung.')
    source = trials[0]
    rung = folder / f'{tier.lower()}-{budget}' / tier
    rebuilt = read_receipt(rung, tier, budget, PINS[tier], source.get('prior_effective_ssd_experts'))
    if source != rebuilt or source['pin_backoff'] or source['effective_ssd_experts'] <= 0:
        raise ValueError('Source does not bind to a clean observed 256-slot SSD trial.')
    if (final_ssd_report(rung / 'engine-8192-512-0.stderr.log') != source['final_ssd']
            or source['closed_at'] > time.time()):
        raise ValueError('Source final report or closure timestamp cannot be verified.')
    digests = {key: hashlib.sha256(raw).hexdigest() for key, raw in
               (('conditions', raw_conditions), ('ladder', raw_ladder))}
    ready_rows = [r for line in bounded_read(rung / 'stages.jsonl').splitlines() if (r:=json.loads(line)).get('stage')=='ready']
    if len(ready_rows)!=1: raise ValueError('Missing source GPU placement.')
    source = dict(source, vram_experts=gpu_count(ready_rows[0]))
    return source, conditions, digests


def gpu_count(ready):
    from re import findall
    values = findall(r'(?:^| )vram_experts=(\d+)(?= |$)',ready.get('info',''))
    if len(values)!=1 or not 0 < int(values[0]) <= 10240: raise ValueError('Missing native GPU expert count.')
    return int(values[0])


def project_start(source, observed):
    require_memory(observed, startup=True)
    if observed['at'] < source['closed_at']:
        raise ValueError('Startup snapshot predates source closure.')
    prior = source['start_snapshot']
    ram = source['min_ram_mib'] + min(0, observed['ram_mib'] - prior['ram_mib'])
    vram = source['min_vram_mib'] + min(0, observed['vram_mib'] - prior['vram_mib'])
    if ram < 1792 or vram < 1024:
        raise RuntimeError('Projected physical headroom is below the ring trial cushion.')
    return dict(projected_ram_mib=ram, projected_vram_mib=vram)


def verify_pins(source_conditions, hashes, host, tier):
    if host != source_conditions.get('host'):
        raise ValueError('Current host differs from the source receipt.')
    recorded = source_conditions['sha256']
    pinned = (tier, 'engine', 'ple', 'tokenizer', 'template')
    binaries = {key for key in hashes if key.lower().endswith('.dll')}
    if (binaries != {key for key in recorded if key.lower().endswith('.dll')}
            or any(hashes.get(k) != PINS[k] for k in pinned)
            or any(k not in hashes or hashes[k] != recorded.get(k)
                   for k in (*pinned, 'build', 'workload', 'admission', *binaries))):
        raise ValueError('Pinned runtime or workload differs from the ladder receipt.')


def read_ring_receipt(folder, source, slots):
    journal = bounded_read(folder / 'stages.jsonl')
    log_path = folder / 'engine-8192-512-0.stderr.log'
    log = bounded_read(log_path)
    tier, budget = source['tier'], source['budget_mib']
    rows = [json.loads(line) for line in journal.splitlines()]
    if ([row.get('stage') for row in rows] != ['admitted', 'ready', 'case', 'case', 'final']
            or any(row.get('tier') != tier or row.get('arm') != ARM for row in rows)):
        raise ValueError('Ring stage is not closed or does not bind to this arm.')
    admitted, ready, ticket, copy, final = rows
    if any(admitted.get(k) != v for k, v in dict(repeat=0, context=8192, output_ceiling=256,
           ram_budget_mib=budget, ring_slots=slots, weights_sha256=source['weights_sha256']).items()):
        raise ValueError('Unexpected admitted ring configuration.')
    placements = _PLACEMENT.findall(log)
    if len(placements) != 1 or _BACKOFF.search(log):
        raise ValueError('Native placement missing, ambiguous, or backed off.')
    experts, actual_budget, actual_slots = map(int, placements[0])
    if ((actual_budget,actual_slots)!=(budget,slots) or gpu_count(ready)!=source['vram_experts']
            or not source['effective_ssd_experts'] <= experts <= 10240-source['vram_experts']
            or (slots==256 and experts!=source['effective_ssd_experts'])):
        raise ValueError('Native ring, budget, or GPU placement did not match.')
    # A larger ring consumes part of this SAME expert budget: a larger disk
    # expert count is an expected consequence, not another requested knob.
    cases = [ticket['observation'], copy['observation']]
    for row, expected in zip(cases, source['cases']):
        if (type(row.get('correct')) is not bool or any(row.get(k) != expected.get(k)
                for k in ('case', 'prompt_sha256', 'expected_sha256', 'output_ceiling'))):
            raise ValueError('Ring trial did not use both exact source prompts.')
    notice = cases[1]
    if (notice['correct'] is not True or notice.get('answer_sha256') != source['cases'][1]['answer_sha256']
            or any(type(notice.get(k)) is not int or notice[k] != v for k, v in
                   dict(fresh_input=190, actual_input=190, actual_output=136, reused_input=0).items())
            or not number(notice.get('decode_tps'), minimum=1e-9)):
        raise ValueError('Ring trial lacks exact 190-input/136-output notice evidence.')
    ssd = final_ssd_report(log_path)
    if (ssd is None or ssd != final.get('final_ssd') or 'guard_reason' not in final or final['guard_reason'] is not None
            or not number(final.get('guard_samples'), integer=True, minimum=1)
            or not number(final.get('min_ram_mib'), minimum=1792) or not number(final.get('min_vram_mib'), minimum=1024)):
        raise ValueError('Incomplete final SSD/guard readouts or cushion breached.')
    closed, started, start = final.get('closed_at'), admitted.get('started_at'), admitted.get('start_snapshot')
    if not (number(started) and number(closed) and source['closed_at'] <= started < closed <= time.time()):
        raise ValueError('Ring closure is not time-bound to the source.')
    require_memory(start, startup=True, now=started)
    instance = ready.get('instance_id')
    if not (isinstance(instance, str) and len(instance) == 32 and all(ch in '0123456789abcdef' for ch in instance)
            and number(ready.get('readiness_s'))):
        raise ValueError('Missing cold readiness receipt.')
    return dict(instance_id=instance, ring_slots=actual_slots, ram_budget_mib=budget,
                effective_ssd_experts=experts, pin_backoff=False, notice_decode_tps=notice['decode_tps'],
                ticket_correct=cases[0]['correct'], readiness_s=ready['readiness_s'],
                min_ram_mib=final['min_ram_mib'], min_vram_mib=final['min_vram_mib'],
                guard_samples=final['guard_samples'], final_ssd=ssd, start_snapshot=start, closed_at=closed,
                source_sha256={'journal': hashlib.sha256(journal).hexdigest(), 'stderr': hashlib.sha256(log).hexdigest()})


def verdict(receipts):
    if [r['ring_slots'] for r in receipts] != list(RINGS):
        raise ValueError('The complete serial triplet is required.')
    first, test, last = (r['notice_decode_tps'] for r in receipts)
    crossed = first < TARGET <= test and last < TARGET
    return dict(target_decode_tps=TARGET, first_crossing_candidate=crossed,
                independent_validation_required=True, promoted=False)


def run_triplet(directory, source, *, prompt, life, files, hashes, host):
    receipts = []
    seen = {source['instance_id']}
    with (directory / 'ring.jsonl').open('x', encoding='utf-8', newline='\n') as journal:
        for index, slots in enumerate(RINGS, 1):
            observations = []

            def preflight(observed):
                projection = project_start(source, observed)
                if receipts and observed['at'] < receipts[-1]['closed_at']:
                    raise RuntimeError('Ring startup sample predates the preceding closure.')
                observations.append({k: observed[k] for k in ('at', 'ram_mib', 'vram_mib')})
                append_event(journal, stage='preflight', index=index, ring_slots=slots,
                             sample=observations[-1], **projection)
            try:
                require_stopped(life.status())
                files.check()
                if host_facts() != host:
                    raise RuntimeError('Host identity changed before ring startup.')
                project_start(source, sample())
                folder = directory / f'{index}-{slots}'
                folder.mkdir()
                run_stress_tier(folder, source['tier'], arm=ARM, budget=source['budget_mib'], repeat=0,
                                prompt=prompt, life=life, files=files, hashes=hashes, host=host, workload=measure,
                                notice_ring_slots=slots, notice_preflight=preflight)
                receipt = read_ring_receipt(folder / source['tier'], source, slots)
                recorded = {k: receipt['start_snapshot'][k] for k in ('at', 'ram_mib', 'vram_mib')}
                if recorded not in observations:
                    raise ValueError('Recorded startup sample was not preflighted.')
                if receipt['instance_id'] in seen:
                    raise ValueError('Native instance was reused.')
                seen.add(receipt['instance_id'])
                receipts.append(receipt)
                append_event(journal, stage='closed', index=index, receipt=receipt)
            except BaseException as exc:
                append_event(journal, stage='stopped', index=index, ring_slots=slots, error_type=type(exc).__name__)
                raise
        result = verdict(receipts)
        append_event(journal, stage='verdict', **result)
        return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--confirmed-ring-boundary', required=True, action='store_true')
    cli.add_argument('--source-dir', required=True, type=Path)
    cli.add_argument('--tier', required=True, choices=TIERS)
    cli.add_argument('--ram-budget-mib', required=True, type=int, choices=BUDGETS)
    args = cli.parse_args()
    if not {'notice_ring_slots', 'notice_preflight'} <= inspect.signature(run_stress_tier).parameters.keys():
        cli.error('Runner has not enabled the bounded ring startup contract.')
    folder = args.source_dir.resolve(strict=True)
    if folder.parent != OUT.resolve():
        cli.error('--source-dir must be a specific ladder run directory directly under the benchmark directory.')
    source, conditions, evidence = load_source(folder, args.tier, args.ram_budget_mib)
    life = StackLifecycle(registry_path=HOST/'config/models.json', state_dir=HOST/'.runtime/local-stack', runtime_root=HOST)
    require_stopped(life.status())
    project_start(source, sample())
    host = host_facts()
    tier = args.tier
    root = Path(__file__).resolve().parents[2]
    paths = {tier: DATA/f'Qwen4-35B-A3B-{tier}.strata', 'engine': ENGINE, 'ple': PLE,
             'tokenizer': DATA/'tokenizer/tokenizer.json', 'template': DATA/'tokenizer/chat_template.jinja',
             'build': ENGINE.parent/'BUILD.json', 'workload': root/'local_stack/civilian_tier_trial.py',
             'admission': root/'local_stack/civilian_admission.py', 'bench': OUT/'bench.py',
             'runner': OUT/'compare_stock_tiers.py', 'driver': Path(__file__), 'notice_driver': OUT/'compare_notice_budget.py'}
    paths.update({p.name: p for p in ENGINE.parent.glob('*.dll')})
    if any(not p.is_absolute() for p in paths.values()):
        raise ValueError('Every artifact pin must have an absolute file path.')
    files = ArtifactSnapshot(paths)
    hashes = files.hashes()
    verify_pins(conditions, hashes, host, tier)
    out = OUT / datetime.now(timezone.utc).strftime('ring-run-%Y%m%d-%H%M%SZ')
    out.mkdir()
    with (out / 'conditions.json').open('x', encoding='utf-8') as receipt:
        json.dump(dict(source_dir=folder.name, source_hashes=evidence, source=source, host=host,
                       sha256=hashes, order=RINGS, conditions=CONDITIONS), receipt, allow_nan=False, indent=2)
    print(run_triplet(out, source, prompt=Prompt(), life=life, files=files, hashes=hashes, host=host), flush=True)


if __name__ == '__main__':
    main()
