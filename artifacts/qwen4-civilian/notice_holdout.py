"""Independent, fixed-notice holdout for the proven Ultra and Balanced rungs."""

import argparse
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import time

from compare_notice_budget import _BACKOFF, _PLACEMENT, append_event, bounded_read, number
from compare_ring_at_boundary import CONDITIONS, gpu_count, load_source, project_start, verify_pins
from compare_stock_tiers import (
    ArtifactSnapshot, DATA, ENGINE, HOST, OUT, PLE, Prompt, StackLifecycle,
    final_ssd_report, host_facts, require_memory, require_stopped, run_stress_tier, sample,
)
from local_stack.civilian_tier_trial import _checkpoint, _reduce

ARM = 'notice-holdout'
ORDER = (('Ultra', 4096), ('Ultra', 2048), ('Balanced', 2048), ('Balanced', 4608))
_NOTICE = (
    'The community garden will hold its seed exchange on Sunday morning. Bring small envelopes '
    'and write the plant name on each one. The table beside the gate is reserved for herbs, '
    'and the table under the shelter is for vegetables and flowers. A volunteer will supply '
    'blank labels but cannot identify loose seeds. Please leave the paths clear and use the '
    'watering cans only at the demonstration beds. At noon, the organizers will bundle any '
    'remaining envelopes for the neighborhood school. Visitors who came by bicycle should '
    'leave through the west gate while the east gate is being repaired. If rain starts, '
    'the exchange will continue in the hall across from the playground. A printed map is '
    'available next to the visitor book.'
)
CASES = (
    ('ticket', 'The seed exchange pickup ticket says WREN-583. What exact code is printed? Reply with only the code.', 'WREN-583'),
    ('copy', 'Copy only the notice after the blank line. Preserve the wording and punctuation exactly.\n\n' + _NOTICE, _NOTICE),
)


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def fixture_ids():
    return [(case, digest(prompt), digest(expected)) for case, prompt, expected in CASES]


def measure(engine, sampler, emit, *, repeat):
    if repeat != 1 or engine.context != 8192 or engine.vision is not False:
        raise ValueError('Holdout requires the fixed 8K text configuration.')
    process, guard = engine.process, engine.guard
    for case, prompt, expected in CASES:
        template_input = len(engine.prompt.ids(prompt, thinking=False))
        if not 0 < template_input <= 8192-256-32:
            raise ValueError('Holdout does not fit the pinned token envelope.')
        before = _checkpoint(engine, sampler, process, guard)
        try:
            result = engine.infer(prompt, cap=256, timeout=180, thinking=False)
        finally:
            after = _checkpoint(engine, sampler, process, guard)
        if result.get('finish') not in ('stop', 'eos', 'length') or result.get('prompt_ids') != template_input:
            raise RuntimeError('Native holdout request did not settle with the expected tokenization.')
        emit(dict(_reduce(case, prompt, expected, result, 8192, before, after),
                  template_input=template_input, finish=result['finish']))


def read_result(folder, source, samples):
    journal = bounded_read(folder/'stages.jsonl')
    log_path = folder/'engine-8192-512-0.stderr.log'
    log = bounded_read(log_path)
    rows = [json.loads(line) for line in journal.splitlines()]
    tier, budget = source['tier'], source['budget_mib']
    if ([r.get('stage') for r in rows] != ['admitted','ready','case','case','final']
            or any(r.get('tier') != tier or r.get('arm') != ARM for r in rows)):
        raise ValueError('No unambiguous clean holdout closure.')
    admitted, ready, ticket, copy, final = rows
    if any(admitted.get(k) != v for k,v in dict(repeat=1, context=8192, output_ceiling=256,
           ram_budget_mib=budget, ring_slots=256, weights_sha256=source['weights_sha256']).items()):
        raise ValueError('Holdout admitted settings differ from source.')
    actual = _PLACEMENT.findall(log)
    if (len(actual) != 1 or tuple(map(int, actual[0])) != (source['effective_ssd_experts'],budget,256)
            or gpu_count(ready) != source['vram_experts'] or _BACKOFF.search(log)):
        raise ValueError('Native placement changed, is unverified, or backed off.')
    ssd = final_ssd_report(log_path)
    if (ssd is None or ssd != final.get('final_ssd') or 'guard_reason' not in final or final['guard_reason'] is not None
            or not number(final.get('guard_samples'), integer=True, minimum=1)
            or not number(final.get('min_ram_mib'), minimum=1792) or not number(final.get('min_vram_mib'), minimum=1024)):
        raise ValueError('Final readouts missing or headroom fell below cushion.')
    start, begun, closed = admitted.get('start_snapshot'), admitted.get('started_at'), final.get('closed_at')
    if not (start in samples and number(begun) and number(closed) and source['closed_at'] <= begun < closed <= time.time()):
        raise ValueError('Receipt does not bind to a preflighted sample and clean closure.')
    require_memory(start, startup=True, now=begun)
    instance = ready.get('instance_id')
    if not (isinstance(instance, str) and len(instance) == 32 and all(ch in '0123456789abcdef' for ch in instance)
            and number(ready.get('readiness_s'))):
        raise ValueError('Cold startup evidence unavailable.')
    cases = [ticket['observation'], copy['observation']]
    if [(r.get('case'),r.get('prompt_sha256'),r.get('expected_sha256')) for r in cases] != fixture_ids():
        raise ValueError('Holdout fixture changed.')
    return dict(tier=tier, budget_mib=budget, instance_id=instance, closed_at=closed, start_snapshot=start,
                readiness_s=ready['readiness_s'], ring_slots=256, pin_backoff=False, vram_experts=source['vram_experts'],
                effective_ssd_experts=source['effective_ssd_experts'], min_ram_mib=final['min_ram_mib'],
                min_vram_mib=final['min_vram_mib'], guard_samples=final['guard_samples'], final_ssd=ssd, cases=cases,
                sha256=dict(journal=hashlib.sha256(journal).hexdigest(), stderr=hashlib.sha256(log).hexdigest()))


def compare(results):
    if [(r['tier'],r['budget_mib']) for r in results] != list(ORDER):
        raise ValueError('All four fixed conditions are required.')
    comparisons = {}
    for tier, low, high in (('Ultra', results[1], results[0]), ('Balanced', results[2], results[3])):
        a, b = low['cases'][1], high['cases'][1]
        matched = all(r['correct'] is True and r['answer_sha256'] == r['expected_sha256'] and r['finish'] != 'length'
                      and r['fresh_input'] == r['actual_input'] == r['template_input'] and r['reused_input'] == 0
                      and r['actual_output'] > 0 and number(r['decode_tps'], minimum=1e-9) for r in (a,b))
        matched = matched and all(a[k] == b[k] for k in ('answer_sha256','fresh_input','actual_output'))
        comparisons[tier] = dict(comparator_mib=low['budget_mib'], selected_mib=high['budget_mib'],
                                 matched_exact_notice=matched, comparator_decode_tps=a['decode_tps'],
                                 selected_decode_tps=b['decode_tps'], delta_decode_tps=b['decode_tps']-a['decode_tps'] if matched else None,
                                 comparator_ticket_correct=low['cases'][0]['correct'], selected_ticket_correct=high['cases'][0]['correct'])
    return dict(comparisons=comparisons, promoted=False)


def run_holdout(out, sources, *, prompt, life, files, hashes, host):
    receipts = []
    seen = {source['instance_id'] for source in sources.values()}
    with (out/'holdout.jsonl').open('x', encoding='utf-8', newline='\n') as journal:
        for tier,budget in ORDER:
            source, observations = sources[tier,budget], []

            def preflight(observed):
                projection = project_start(source, observed)
                if receipts and observed['at'] < receipts[-1]['closed_at']:
                    raise RuntimeError('Startup sample predates previous closure.')
                observations.append(dict(observed))
                append_event(journal, stage='preflight', tier=tier, budget_mib=budget, sample=observed, **projection)
            try:
                require_stopped(life.status())
                files.check()
                if host_facts() != host:
                    raise RuntimeError('Host identity changed before holdout startup.')
                project_start(source, sample())
                folder = out/f'{tier.lower()}-{budget}'
                folder.mkdir()
                run_stress_tier(folder,tier,arm=ARM,budget=budget,repeat=1,prompt=prompt,life=life,files=files,
                                hashes=hashes,host=host,workload=measure,notice_ring_slots=256,notice_preflight=preflight)
                row = read_result(folder/tier,source,observations)
                if row['instance_id'] in seen:
                    raise ValueError('Cold native instance was reused.')
                seen.add(row['instance_id'])
                receipts.append(row)
                append_event(journal, stage='closed', receipt=row)
            except BaseException as exc:
                append_event(journal, stage='stopped', tier=tier, budget_mib=budget, error_type=type(exc).__name__)
                raise
        final = compare(receipts)
        append_event(journal, stage='verdict', **final)
        return final


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--confirmed-notice-holdout', action='store_true', required=True)
    cli.add_argument('--ultra-source-dir', type=Path, required=True)
    cli.add_argument('--balanced-source-dir', type=Path, required=True)
    args = cli.parse_args()
    if not {'notice_ring_slots','notice_preflight'} <= inspect.signature(run_stress_tier).parameters.keys():
        cli.error('Runner has not exposed the reserved startup callback.')
    folders = {tier: getattr(args,f'{tier.lower()}_source_dir').resolve(strict=True) for tier in ('Ultra','Balanced')}
    if any(p.parent != OUT.resolve() for p in folders.values()):
        cli.error('Source directories must be specific ladder runs directly under the benchmark directory.')
    life = StackLifecycle(registry_path=HOST/'config/models.json', state_dir=HOST/'.runtime/local-stack', runtime_root=HOST)
    require_stopped(life.status()); require_memory(sample(), startup=True)
    host = host_facts()
    root = Path(__file__).resolve().parents[2]
    paths = {tier: DATA/f'Qwen4-35B-A3B-{tier}.strata' for tier in folders}
    paths.update(engine=ENGINE, ple=PLE, tokenizer=DATA/'tokenizer/tokenizer.json', template=DATA/'tokenizer/chat_template.jinja',
                 build=ENGINE.parent/'BUILD.json', workload=root/'local_stack/civilian_tier_trial.py',
                 admission=root/'local_stack/civilian_admission.py', driver=Path(__file__).resolve(), bench=OUT/'bench.py',
                 runner=OUT/'compare_stock_tiers.py', ring_helper=OUT/'compare_ring_at_boundary.py', notice_helper=OUT/'compare_notice_budget.py')
    paths.update({p.name: p for p in ENGINE.parent.glob('*.dll')})
    if any(not p.is_absolute() for p in paths.values()):
        raise ValueError('Every artifact pin must refer to an absolute path.')
    files = ArtifactSnapshot(paths); hashes = files.hashes()
    sources, evidence = {}, []
    for tier,budget in ORDER:
        source, conditions, digests = load_source(folders[tier],tier,budget)
        verify_pins(conditions,hashes,host,tier)
        project_start(source,sample())
        if {c['expected_sha256'] for c in source['cases']} & {case[2] for case in fixture_ids()}:
            raise ValueError('Holdout repeats a source answer.')
        sources[tier,budget] = source
        evidence.append(dict(directory=folders[tier].name,tier=tier,budget_mib=budget,hashes=digests,
                             native_hashes=source['source_sha256'],instance_id=source['instance_id']))
    out = OUT/datetime.now(timezone.utc).strftime('holdout-run-%Y%m%d-%H%M%SZ')
    out.mkdir()
    with (out/'conditions.jsonl').open('x', encoding='utf-8', newline='\n') as manifest:
        append_event(manifest, conditions=dict(CONDITIONS,workload=ARM,repeat=1,max_call_seconds=180),
                     order=ORDER,sources=evidence,host=host,sha256=hashes,fixtures=fixture_ids())
    print(run_holdout(out,sources,prompt=Prompt(),life=life,files=files,hashes=hashes,host=host),flush=True)


if __name__ == '__main__':
    main()
